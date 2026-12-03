from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import parse_qs, urlparse

import httpx

from remotelyvibe.config import Config
from remotelyvibe.state import atomic_write_json
from remotelyvibe.utils import strip_ansi, subprocess_session_kwargs, terminate_process_tree

_URL_RE = re.compile(r"https://[^\s<>\"'`\)\]]+")
_DEVICE_CODE_RE = re.compile(r"\b([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\b")
_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

CompletionCallback = Callable[[bool, str], Awaitable[None]]


@dataclass
class LoginChallenge:
    backend: str
    url: Optional[str]
    code: Optional[str]
    localhost_port: Optional[int]
    instructions: str
    raw_output: str
    needs_code_submission: bool = False


@dataclass
class PendingLogin:
    backend: str
    process: Any
    master_fd: Optional[int] = None
    localhost_port: Optional[int] = None
    watcher_task: Optional[asyncio.Task[Any]] = None
    output_chunks: Optional[list[str]] = None


def parse_codex_device_auth(text: str) -> tuple[Optional[str], Optional[str]]:
    """Extract login URL and one-time device code from Codex CLI output."""
    cleaned = strip_ansi(text)
    urls = _URL_RE.findall(cleaned)
    url: Optional[str] = None
    for candidate in urls:
        if "openai.com" in candidate or "auth" in candidate or "device" in candidate:
            url = candidate.rstrip(".,;:")
            break
    if url is None and urls:
        url = urls[0].rstrip(".,;:")

    code_match = _DEVICE_CODE_RE.search(cleaned)
    code = code_match.group(1) if code_match else None
    return url, code


def parse_gemini_oauth_info(text: str) -> tuple[Optional[str], Optional[int]]:
    """Extract Google OAuth URL and optional localhost redirect port from Gemini CLI output."""
    cleaned = strip_ansi(text)
    urls = _URL_RE.findall(cleaned)
    url: Optional[str] = None
    for candidate in urls:
        if "accounts.google.com" in candidate or "oauth2" in candidate:
            url = candidate.rstrip(".,;:")
            break
    if url is None and urls:
        url = urls[0].rstrip(".,;:")

    localhost_port: Optional[int] = None
    if url:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        redirect_vals = qs.get("redirect_uri") or []
        for redir in redirect_vals:
            rp = urlparse(redir)
            if rp.scheme == "http" and rp.hostname in ("localhost", "127.0.0.1") and rp.port:
                localhost_port = rp.port
                break

    if localhost_port is None:
        m = re.search(r"http://(?:localhost|127\.0\.0\.1):(\d{2,5})", cleaned)
        if m:
            port_val = int(m.group(1))
            if 1 <= port_val <= 65535:
                localhost_port = port_val

    return url, localhost_port


def validate_local_callback_url(url: str, expected_port: Optional[int] = None) -> str:
    """Strictly validate an OAuth callback URL so it can only target local loopback."""
    parsed = urlparse(url.strip())
    if parsed.scheme != "http":
        raise ValueError("Callback URL phải dùng giao thức http://localhost hoặc http://127.0.0.1.")
    if parsed.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError("Chỉ cho phép callback về localhost / 127.0.0.1.")
    if not parsed.port or not (1 <= parsed.port <= 65535):
        raise ValueError("Callback URL thiếu port hợp lệ.")
    if expected_port is not None and parsed.port != expected_port:
        raise ValueError(
            f"Port callback ({parsed.port}) không khớp với port đang chờ ({expected_port})."
        )
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"http://127.0.0.1:{parsed.port}{path}{query}"


def mask_secret(secret: str) -> str:
    if not secret:
        return "(trống)"
    if len(secret) <= 10:
        return "*" * len(secret)
    return f"{secret[:4]}...{secret[-4:]}"


def _validate_profile_name(name: str) -> str:
    cleaned = name.strip()
    if not _PROFILE_NAME_RE.match(cleaned):
        raise ValueError("Tên tài khoản chỉ được gồm chữ, số, '.', '_', '-' (tối đa 64 ký tự).")
    return cleaned


class AuthManager:
    """Manage remote login links, OAuth callback replay, API keys, and saved CLI profiles."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.accounts_file = config.state_dir / "accounts.json"
        self.profiles_dir = config.state_dir / "profiles"
        self._pending: dict[int, PendingLogin] = {}
        self._accounts_data = self._load_accounts()

    def _load_accounts(self) -> dict[str, Any]:
        if not self.accounts_file.is_file():
            return {"api_keys": {}, "active_api_key": ""}
        try:
            data = json.loads(self.accounts_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"api_keys": {}, "active_api_key": ""}
        if not isinstance(data, dict):
            return {"api_keys": {}, "active_api_key": ""}
        api_keys = data.get("api_keys")
        if not isinstance(api_keys, dict):
            api_keys = {}
        active = str(data.get("active_api_key") or "")
        return {"api_keys": {str(k): str(v) for k, v in api_keys.items()}, "active_api_key": active}

    def _save_accounts(self) -> None:
        atomic_write_json(self.accounts_file, self._accounts_data, mode=0o600)

    # ------------------------------------------------------------------
    # Gemini API keys
    # ------------------------------------------------------------------
    def add_api_key(self, name: str, key: str) -> None:
        clean_name = _validate_profile_name(name)
        clean_key = key.strip()
        if not clean_key:
            raise ValueError("API key không được để trống.")
        self._accounts_data["api_keys"][clean_name] = clean_key
        self._accounts_data["active_api_key"] = clean_name
        self._save_accounts()

    def switch_api_key(self, name: str) -> str:
        clean_name = _validate_profile_name(name)
        if clean_name not in self._accounts_data["api_keys"]:
            raise KeyError(f"Không tìm thấy Gemini API key tên '{clean_name}'.")
        self._accounts_data["active_api_key"] = clean_name
        self._save_accounts()
        return clean_name

    def delete_api_key(self, name: str) -> bool:
        clean_name = _validate_profile_name(name)
        existed = clean_name in self._accounts_data["api_keys"]
        if existed:
            del self._accounts_data["api_keys"][clean_name]
            if self._accounts_data.get("active_api_key") == clean_name:
                remaining = list(self._accounts_data["api_keys"].keys())
                self._accounts_data["active_api_key"] = remaining[0] if remaining else ""
            self._save_accounts()
        return existed

    def list_api_keys(self) -> tuple[str, dict[str, str]]:
        active = str(self._accounts_data.get("active_api_key") or "")
        masked = {k: mask_secret(v) for k, v in self._accounts_data["api_keys"].items()}
        return active, masked

    def get_active_api_key(self, fallback_env_key: str = "") -> tuple[str, str]:
        active = str(self._accounts_data.get("active_api_key") or "")
        keys: dict[str, str] = self._accounts_data.get("api_keys", {})
        if active and active in keys and keys[active]:
            return active, keys[active]
        if fallback_env_key:
            return ".env", fallback_env_key
        return "", ""

    # ------------------------------------------------------------------
    # Named CLI credential profiles
    # ------------------------------------------------------------------
    def _cli_credential_files(self, backend: str) -> list[tuple[str, Path]]:
        home = Path.home()
        if backend == "codex_cli":
            return [("auth.json", home / ".codex" / "auth.json")]
        if backend == "gemini_cli":
            return [
                ("oauth_creds.json", home / ".gemini" / "oauth_creds.json"),
                ("google_accounts.json", home / ".gemini" / "google_accounts.json"),
            ]
        raise ValueError(f"Backend '{backend}' không hỗ trợ profile CLI.")

    def save_profile(self, backend: str, name: str) -> Path:
        clean_name = _validate_profile_name(name)
        files = self._cli_credential_files(backend)
        dest_dir = self.profiles_dir / backend / clean_name
        copied = 0
        temp_files: list[tuple[str, Path]] = []
        for rel_name, src in files:
            if src.is_file():
                temp_files.append((rel_name, src))
        if not temp_files:
            raise FileNotFoundError(
                f"Chưa có thông tin đăng nhập hiện tại cho {backend} để lưu profile '{clean_name}'."
            )
        dest_dir.mkdir(parents=True, exist_ok=True)
        for rel_name, src in temp_files:
            dst = dest_dir / rel_name
            shutil.copy2(src, dst)
            if os.name != "nt":
                os.chmod(dst, 0o600)
            copied += 1
        if copied == 0:
            raise FileNotFoundError(f"Không tìm thấy file credential cho {backend}.")
        return dest_dir

    def switch_profile(self, backend: str, name: str) -> str:
        clean_name = _validate_profile_name(name)
        src_dir = self.profiles_dir / backend / clean_name
        if not src_dir.is_dir():
            raise KeyError(f"Không tìm thấy profile '{clean_name}' cho {backend}.")
        files = self._cli_credential_files(backend)
        restored = 0
        for rel_name, target in files:
            saved = src_dir / rel_name
            if saved.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(saved, target)
                if os.name != "nt":
                    os.chmod(target, 0o600)
                restored += 1
            elif target.is_file():
                target.unlink()
        if restored == 0:
            raise FileNotFoundError(f"Profile '{clean_name}' của {backend} bị trống.")
        return clean_name

    def delete_profile(self, backend: str, name: str) -> bool:
        clean_name = _validate_profile_name(name)
        target_dir = self.profiles_dir / backend / clean_name
        if target_dir.is_dir():
            shutil.rmtree(target_dir)
            return True
        return False

    def list_profiles(self, backend: str) -> list[str]:
        root = self.profiles_dir / backend
        if not root.is_dir():
            return []
        return sorted(
            p.name
            for p in root.iterdir()
            if p.is_dir() and not p.name.startswith("_")
        )

    # ------------------------------------------------------------------
    # Pending login lifecycle
    # ------------------------------------------------------------------
    def has_pending_login(self, chat_id: int) -> bool:
        return chat_id in self._pending

    async def cancel_pending_login(self, chat_id: int) -> bool:
        pending = self._pending.pop(chat_id, None)
        if not pending:
            return False

        if pending.watcher_task and not pending.watcher_task.done():
            pending.watcher_task.cancel()

        if pending.master_fd is not None:
            try:
                os.close(pending.master_fd)
            except OSError:
                pass
            pending.master_fd = None

        proc = pending.process
        if proc is not None:
            if isinstance(proc, asyncio.subprocess.Process):
                await terminate_process_tree(proc)
            elif isinstance(proc, subprocess.Popen):
                if proc.poll() is None:
                    try:
                        if os.name != "nt":
                            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                        else:
                            proc.terminate()
                    except OSError:
                        pass
        return True

    # ------------------------------------------------------------------
    # Codex CLI login / status
    # ------------------------------------------------------------------
    async def get_codex_status(self) -> str:
        if not self.config.codex_cli_bin:
            return "❌ Không tìm thấy Codex CLI trên máy."
        proc = await asyncio.create_subprocess_exec(
            self.config.codex_cli_bin,
            "login",
            "status",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **subprocess_session_kwargs(),
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        except asyncio.TimeoutError:
            await terminate_process_tree(proc)
            return "⏱ Kiểm tra trạng thái Codex bị timeout."
        return strip_ansi(stdout.decode("utf-8", errors="replace")).strip() or "(không có output)"

    async def start_codex_login(
        self,
        chat_id: int,
        switch_account: bool = True,
        on_complete: Optional[CompletionCallback] = None,
    ) -> LoginChallenge:
        if not self.config.codex_cli_bin:
            raise RuntimeError("Không tìm thấy Codex CLI trên máy.")

        await self.cancel_pending_login(chat_id)

        if switch_account:
            logout_proc = await asyncio.create_subprocess_exec(
                self.config.codex_cli_bin,
                "logout",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                **subprocess_session_kwargs(),
            )
            try:
                await asyncio.wait_for(logout_proc.communicate(), timeout=15)
            except asyncio.TimeoutError:
                await terminate_process_tree(logout_proc)

        proc = await asyncio.create_subprocess_exec(
            self.config.codex_cli_bin,
            "login",
            "--device-auth",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **subprocess_session_kwargs(),
        )

        collected: list[str] = []
        pending = PendingLogin(backend="codex_cli", process=proc, output_chunks=collected)
        self._pending[chat_id] = pending

        async def _read_initial() -> None:
            assert proc.stdout is not None
            while True:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break
                line = strip_ansi(line_bytes.decode("utf-8", errors="replace"))
                collected.append(line)
                joined = "".join(collected)
                url, code = parse_codex_device_auth(joined)
                if url and code:
                    break

        try:
            await asyncio.wait_for(_read_initial(), timeout=12)
        except asyncio.TimeoutError:
            pass

        initial_text = "".join(collected).strip()
        url, code = parse_codex_device_auth(initial_text)

        async def _watch_completion() -> None:
            try:
                if proc.stdout is not None:
                    while True:
                        chunk = await proc.stdout.read(1024)
                        if not chunk:
                            break
                        collected.append(strip_ansi(chunk.decode("utf-8", errors="replace")))
                rc = await asyncio.wait_for(proc.wait(), timeout=600)
                full_out = "".join(collected).strip()
                if self._pending.get(chat_id) is pending:
                    self._pending.pop(chat_id, None)
                if on_complete:
                    await on_complete(rc == 0, full_out)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                await terminate_process_tree(proc)
                if self._pending.get(chat_id) is pending:
                    self._pending.pop(chat_id, None)
                if on_complete:
                    await on_complete(False, "⏱ Hết thời gian chờ đăng nhập Codex (10 phút).")
            except Exception as exc:
                if self._pending.get(chat_id) is pending:
                    self._pending.pop(chat_id, None)
                if on_complete:
                    await on_complete(False, f"Lỗi khi theo dõi đăng nhập Codex: {exc}")

        pending.watcher_task = asyncio.create_task(_watch_completion())

        if url and code:
            instructions = (
                f"Mở link sau trên điện thoại/trình duyệt để đăng nhập hoặc đổi tài khoản Codex:\n"
                f"{url}\n\n"
                f"Mã xác nhận (Device Code): {code}\n\n"
                f"Sau khi xác nhận xong trên trình duyệt, bot sẽ tự thông báo khi đăng nhập hoàn tất."
            )
        elif url:
            instructions = (
                f"Mở link đăng nhập Codex sau:\n{url}\n\n"
                f"Log:\n{initial_text}"
            )
        else:
            instructions = (
                "Đã chạy `codex login --device-auth` nhưng chưa bắt được link rõ ràng.\n"
                f"Output:\n{initial_text or '(chưa có output)'}"
            )

        return LoginChallenge(
            backend="codex_cli",
            url=url,
            code=code,
            localhost_port=None,
            instructions=instructions,
            raw_output=initial_text,
            needs_code_submission=False,
        )

    # ------------------------------------------------------------------
    # Gemini CLI login / OAuth code & callback replay
    # ------------------------------------------------------------------
    def _backup_and_clear_gemini_creds(self) -> None:
        gemini_dir = Path.home() / ".gemini"
        backup_dir = self.profiles_dir / "gemini_cli" / "_last_backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("oauth_creds.json", "google_accounts.json"):
            src = gemini_dir / fname
            if src.is_file():
                shutil.copy2(src, backup_dir / fname)
                src.unlink()

    async def start_gemini_cli_login(
        self,
        chat_id: int,
        switch_account: bool = True,
        on_complete: Optional[CompletionCallback] = None,
    ) -> LoginChallenge:
        if not self.config.gemini_cli_bin:
            raise RuntimeError(
                "Không tìm thấy Gemini CLI (`gemini`) trên máy. Cài bằng `npm install -g @google/gemini-cli`."
            )

        await self.cancel_pending_login(chat_id)
        if switch_account:
            self._backup_and_clear_gemini_creds()

        env = os.environ.copy()
        env["NO_BROWSER"] = "true"
        env["TERM"] = "dumb"

        collected: list[str] = []

        if sys.platform.startswith("win"):
            proc = await asyncio.create_subprocess_exec(
                self.config.gemini_cli_bin,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                **subprocess_session_kwargs(),
            )
            pending = PendingLogin(
                backend="gemini_cli",
                process=proc,
                output_chunks=collected,
            )
            self._pending[chat_id] = pending

            async def _read_win() -> None:
                assert proc.stdout is not None
                while True:
                    chunk = await proc.stdout.read(512)
                    if not chunk:
                        break
                    collected.append(strip_ansi(chunk.decode("utf-8", errors="replace")))
                    url, _ = parse_gemini_oauth_info("".join(collected))
                    if url:
                        await asyncio.sleep(0.5)
                        break

            try:
                await asyncio.wait_for(_read_win(), timeout=15)
            except asyncio.TimeoutError:
                pass

            initial_text = "".join(collected).strip()
            url, port = parse_gemini_oauth_info(initial_text)
            pending.localhost_port = port

            async def _watch_win() -> None:
                try:
                    if proc.stdout is not None:
                        while True:
                            chunk = await proc.stdout.read(1024)
                            if not chunk:
                                break
                            collected.append(strip_ansi(chunk.decode("utf-8", errors="replace")))
                    rc = await asyncio.wait_for(proc.wait(), timeout=600)
                    full_out = "".join(collected).strip()
                    if self._pending.get(chat_id) is pending:
                        self._pending.pop(chat_id, None)
                    if on_complete:
                        await on_complete(rc == 0, full_out)
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    await terminate_process_tree(proc)
                    if self._pending.get(chat_id) is pending:
                        self._pending.pop(chat_id, None)
                    if on_complete:
                        await on_complete(False, "⏱ Hết thời gian chờ đăng nhập Gemini CLI (10 phút).")

            pending.watcher_task = asyncio.create_task(_watch_win())
        else:
            import pty
            import select

            master_fd, slave_fd = pty.openpty()
            popen_proc = subprocess.Popen(
                [self.config.gemini_cli_bin],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
            os.close(slave_fd)

            pending = PendingLogin(
                backend="gemini_cli",
                process=popen_proc,
                master_fd=master_fd,
                output_chunks=collected,
            )
            self._pending[chat_id] = pending

            loop = asyncio.get_running_loop()

            def _read_available_pty() -> str:
                buf: list[str] = []
                while True:
                    rlist, _, _ = select.select([master_fd], [], [], 0.2)
                    if not rlist:
                        break
                    try:
                        data = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not data:
                        break
                    buf.append(strip_ansi(data.decode("utf-8", errors="replace")))
                    if len("".join(buf)) > 8192:
                        break
                return "".join(buf)

            deadline = loop.time() + 15.0
            while loop.time() < deadline:
                chunk_str = await asyncio.to_thread(_read_available_pty)
                if chunk_str:
                    collected.append(chunk_str)
                    url_now, _ = parse_gemini_oauth_info("".join(collected))
                    if url_now:
                        await asyncio.sleep(0.5)
                        extra = await asyncio.to_thread(_read_available_pty)
                        if extra:
                            collected.append(extra)
                        break
                if popen_proc.poll() is not None:
                    break

            initial_text = "".join(collected).strip()
            url, port = parse_gemini_oauth_info(initial_text)
            pending.localhost_port = port

            async def _watch_posix() -> None:
                try:
                    start_t = loop.time()
                    while popen_proc.poll() is None:
                        if loop.time() - start_t > 600:
                            raise asyncio.TimeoutError()
                        chunk_str = await asyncio.to_thread(_read_available_pty)
                        if chunk_str:
                            collected.append(chunk_str)
                        creds_file = Path.home() / ".gemini" / "oauth_creds.json"
                        if creds_file.is_file() and creds_file.stat().st_size > 20:
                            await asyncio.sleep(1.0)
                            break
                        await asyncio.sleep(0.5)

                    rc = popen_proc.poll()
                    if rc is None:
                        try:
                            os.killpg(os.getpgid(popen_proc.pid), signal.SIGTERM)
                        except OSError:
                            pass
                        rc = 0
                    if pending.master_fd is not None:
                        try:
                            os.close(pending.master_fd)
                        except OSError:
                            pass
                        pending.master_fd = None
                    if self._pending.get(chat_id) is pending:
                        self._pending.pop(chat_id, None)
                    creds_ok = (Path.home() / ".gemini" / "oauth_creds.json").is_file()
                    if on_complete:
                        await on_complete(rc == 0 or creds_ok, "".join(collected).strip())
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    await self.cancel_pending_login(chat_id)
                    if on_complete:
                        await on_complete(False, "⏱ Hết thời gian chờ đăng nhập Gemini CLI (10 phút).")

            pending.watcher_task = asyncio.create_task(_watch_posix())

        if url:
            instructions = (
                f"Mở link đăng nhập Google cho Gemini CLI:\n{url}\n\n"
                "Sau khi đăng nhập xong trên điện thoại:\n"
                "• Nếu Google hiển thị mã Authorization Code: gửi `/auth_code <MÃ_CODE>`.\n"
                "• Nếu trình duyệt chuyển sang trang `http://localhost:...` báo lỗi không kết nối được, "
                "hãy copy toàn bộ URL đó trên thanh địa chỉ và gửi `/auth_code <URL_LOCALHOST>` để bot hoàn tất đăng nhập từ xa!"
            )
        else:
            instructions = (
                "Đã khởi chạy Gemini CLI với `NO_BROWSER=true` nhưng chưa bắt được URL OAuth tự động.\n"
                f"Output:\n{initial_text or '(chưa có output)'}\n\n"
                "Nếu bạn thấy mã hoặc yêu cầu nhập lựa chọn, dùng `/auth_code <nội_dung>`."
            )

        return LoginChallenge(
            backend="gemini_cli",
            url=url,
            code=None,
            localhost_port=port,
            instructions=instructions,
            raw_output=initial_text,
            needs_code_submission=True,
        )

    async def submit_auth_code(self, chat_id: int, value: str) -> tuple[bool, str]:
        """Submit OAuth authorization code or replay localhost callback URL for pending Gemini CLI login."""
        pending = self._pending.get(chat_id)
        if not pending:
            return False, "Hiện không có phiên đăng nhập nào đang chờ. Hãy chạy `/login gemini_cli` trước."

        cleaned = value.strip()
        if not cleaned:
            return False, "Giá trị rỗng. Hãy truyền mã code hoặc URL callback `http://localhost:...`."

        if cleaned.lower().startswith(("http://", "https://")):
            target_url = validate_local_callback_url(cleaned, expected_port=pending.localhost_port)
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.get(target_url)
            return (
                resp.status_code < 400,
                f"Đã chuyển tiếp callback tới máy local (HTTP {resp.status_code}). Đang chờ hoàn tất lưu token...",
            )

        payload = (cleaned + "\n").encode("utf-8")
        if pending.master_fd is not None:
            os.write(pending.master_fd, payload)
            return True, "Đã gửi mã xác nhận tới Gemini CLI. Đang chờ hoàn tất..."

        proc = pending.process
        if isinstance(proc, asyncio.subprocess.Process) and proc.stdin is not None:
            proc.stdin.write(payload)
            await proc.stdin.drain()
            return True, "Đã gửi mã xác nhận tới Gemini CLI. Đang chờ hoàn tất..."

        return False, "Không thể ghi vào stdin/PTY của tiến trình đăng nhập đang chạy."
