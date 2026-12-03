from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import Awaitable, Callable, Optional

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".remotelyvibe_inbox",
    ".next",
    "dist",
    "build",
}

_ANSI_RE = re.compile(
    r"(?:\x1B\][^\x07\x1B]*(?:\x07|\x1B\\)|\x1B\[[0-?]*[ -/]*[@-~]|\x1B[@-Z\\-_])"
)
_IMAGE_PATH_RE = re.compile(
    r"""(?:["'`])?([^\s"'`<>|*?]+\.(?:png|jpg|jpeg|webp|gif))(?:["'`])?""",
    re.IGNORECASE,
)


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and normalize carriage returns."""
    cleaned = _ANSI_RE.sub("", text)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned


def chunk_text(text: str, max_len: int = 3900) -> list[str]:
    """Split text into chunks of at most max_len characters, preferring line/space boundaries."""
    if not text:
        return [""]
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    remaining = text
    while len(remaining) > max_len:
        window = remaining[:max_len]
        split_at = window.rfind("\n")
        if split_at < max_len // 2:
            split_at = window.rfind(" ")
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def resolve_path(raw_path: str, cwd: Path) -> Path:
    """Resolve user-supplied path against cwd with ~ and env var expansion."""
    cleaned = raw_path.strip()
    if (cleaned.startswith('"') and cleaned.endswith('"')) or (
        cleaned.startswith("'") and cleaned.endswith("'")
    ):
        cleaned = cleaned[1:-1]
    expanded = Path(os.path.expandvars(cleaned)).expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    return (cwd / expanded).resolve()


def snapshot_images(directory: Path, max_depth: int = 3) -> dict[Path, float]:
    """Record image file modification timestamps under directory up to max_depth."""
    result: dict[Path, float] = {}
    if not directory.is_dir():
        return result

    root = directory.resolve()
    root_depth = len(root.parts)

    for current_root, dirnames, filenames in os.walk(root):
        current_path = Path(current_root)
        depth = len(current_path.parts) - root_depth
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if depth >= max_depth:
            dirnames[:] = []

        for fname in filenames:
            ext = Path(fname).suffix.lower()
            if ext in IMAGE_EXTENSIONS:
                fpath = current_path / fname
                try:
                    result[fpath] = fpath.stat().st_mtime
                except OSError:
                    continue
    return result


def find_new_or_modified_images(
    before: dict[Path, float],
    directory: Path,
    max_depth: int = 3,
    limit: int = 5,
) -> list[Path]:
    """Return image files created or modified since before snapshot, newest first."""
    if limit <= 0:
        return []
    after = snapshot_images(directory, max_depth=max_depth)
    changed: list[tuple[float, Path]] = []
    for path, mtime in after.items():
        prev_mtime = before.get(path)
        if prev_mtime is None or mtime > prev_mtime + 1e-6:
            changed.append((mtime, path))
    changed.sort(key=lambda item: item[0], reverse=True)
    return [p for _, p in changed[:limit]]


def extract_image_paths_from_text(text: str, cwd: Path) -> list[Path]:
    """Find existing image file paths mentioned in text."""
    found: list[Path] = []
    seen: set[Path] = set()
    for match in _IMAGE_PATH_RE.finditer(text):
        raw = match.group(1).strip(".,;:!?()[]{}")
        if raw.lower().startswith(("http://", "https://")):
            continue
        try:
            candidate = resolve_path(raw, cwd)
        except OSError:
            continue
        if candidate.is_file() and candidate.suffix.lower() in IMAGE_EXTENSIONS and candidate not in seen:
            seen.add(candidate)
            found.append(candidate)
    return found


async def terminate_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Gracefully terminate, then force-kill a subprocess and its process group/tree."""
    if proc.returncode is not None:
        return

    if sys.platform.startswith("win"):
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=5)
        except Exception:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        return

    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except ProcessLookupError:
            return

    try:
        await asyncio.wait_for(proc.wait(), timeout=3)
    except asyncio.TimeoutError:
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass


def subprocess_session_kwargs() -> dict[str, object]:
    """Return platform-appropriate kwargs to isolate child process group."""
    if sys.platform.startswith("win"):
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": creationflags}
    return {"start_new_session": True}


async def take_screenshot(output_path: Path) -> Path:
    """Capture desktop screenshot cross-platform on macOS and Windows."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        proc = await asyncio.create_subprocess_exec(
            "screencapture",
            "-x",
            str(output_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
        if proc.returncode != 0 or not output_path.is_file():
            err = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"screencapture thất bại (exit {proc.returncode}): {err}")
        return output_path

    if sys.platform.startswith("win"):
        escaped = str(output_path).replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height; "
            "$graphics = [System.Drawing.Graphics]::FromImage($bmp); "
            "$graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size); "
            f"$bmp.Save('{escaped}', [System.Drawing.Imaging.ImageFormat]::Png); "
            "$graphics.Dispose(); $bmp.Dispose();"
        )
        proc = await asyncio.create_subprocess_exec(
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            ps_script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
        if proc.returncode != 0 or not output_path.is_file():
            err = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Chụp màn hình Windows thất bại: {err}")
        return output_path

    raise RuntimeError(f"Chưa hỗ trợ chụp màn hình tự động trên hệ điều hành: {sys.platform}")


async def run_shell_command(
    command: str,
    cwd: Path,
    timeout: int = 300,
    on_proc: Optional[Callable[[asyncio.subprocess.Process], Awaitable[None] | None]] = None,
) -> tuple[int, str]:
    """Execute a shell command asynchronously in cwd and return (exit_code, cleaned_output)."""
    if sys.platform.startswith("win"):
        cmd_args = ["powershell", "-NoProfile", "-Command", command]
    else:
        shell_bin = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/bash"
        cmd_args = [shell_bin, "-lc", command]

    proc = await asyncio.create_subprocess_exec(
        *cmd_args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        **subprocess_session_kwargs(),
    )
    if on_proc is not None:
        maybe_coro = on_proc(proc)
        if asyncio.iscoroutine(maybe_coro):
            await maybe_coro

    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await terminate_process_tree(proc)
        return -1, f"⏱ Lệnh bị ngắt sau {timeout}s timeout."

    output = strip_ansi(stdout.decode("utf-8", errors="replace")).strip()
    return proc.returncode or 0, output
