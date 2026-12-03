from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Optional

from remotelyvibe.backends.base import AIBackend, StatusCallback, TaskResult
from remotelyvibe.config import Config
from remotelyvibe.state import ChatState
from remotelyvibe.utils import strip_ansi, subprocess_session_kwargs, terminate_process_tree


def build_agy_command(
    agy_bin: str,
    prompt: str,
    model: str,
    image_paths: list[Path],
    continue_session: bool = False,
) -> list[str]:
    """Build non-interactive Antigravity CLI (`agy`) command."""
    effective_prompt = prompt
    if image_paths:
        paths_block = "\n".join(f"- {p}" for p in image_paths)
        effective_prompt = (
            f"[Người dùng đính kèm các file ảnh local sau, bạn có thể đọc trực tiếp:]\n"
            f"{paths_block}\n\n{prompt}"
        )

    cmd = [
        agy_bin,
        "--dangerously-skip-permissions",
        "--output-format",
        "text",
    ]
    if continue_session:
        cmd.append("--continue")
    if model.strip():
        cmd.extend(["--model", model.strip()])
    cmd.extend(["-p", effective_prompt])
    return cmd


class AntigravityCliBackend(AIBackend):
    name = "antigravity_cli"

    def __init__(self, config: Config) -> None:
        self.config = config
        self._active_procs: dict[int, asyncio.subprocess.Process] = {}
        self._cancelled: set[int] = set()

    def is_available(self) -> bool:
        return bool(self.config.agy_cli_bin)

    async def _invoke_once(
        self,
        chat_id: int,
        prompt: str,
        cwd: Path,
        model: str,
        image_paths: list[Path],
        continue_session: bool,
        timeout: int,
    ) -> tuple[int, str]:
        assert self.config.agy_cli_bin is not None
        cmd = build_agy_command(
            agy_bin=self.config.agy_cli_bin,
            prompt=prompt,
            model=model,
            image_paths=image_paths,
            continue_session=continue_session,
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **subprocess_session_kwargs(),
        )
        self._active_procs[chat_id] = proc
        try:
            stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            await terminate_process_tree(proc)
            return -1, f"⏱ Antigravity CLI vượt quá thời gian chờ ({timeout}s)."
        finally:
            if self._active_procs.get(chat_id) is proc:
                self._active_procs.pop(chat_id, None)

        output = strip_ansi(stdout_bytes.decode("utf-8", errors="replace")).strip()
        return proc.returncode or 0, output

    async def run(
        self,
        chat_id: int,
        prompt: str,
        cwd: Path,
        model: str,
        image_paths: list[Path],
        chat_state: ChatState,
        timeout: int,
        on_status: Optional[StatusCallback] = None,
    ) -> TaskResult:
        if not self.config.agy_cli_bin:
            raise RuntimeError("Không tìm thấy Antigravity CLI (`agy`) trên máy.")

        self._cancelled.discard(chat_id)
        effective_model = model.strip() or self.config.agy_cli_model
        start = time.monotonic()

        use_continue = bool(chat_state.agy_has_session)
        rc, output = await self._invoke_once(
            chat_id=chat_id,
            prompt=prompt,
            cwd=cwd,
            model=effective_model,
            image_paths=image_paths,
            continue_session=use_continue,
            timeout=timeout,
        )

        if use_continue and rc != 0 and chat_id not in self._cancelled:
            if on_status:
                await on_status("⏳ Đang tạo phiên Antigravity mới...")
            rc, output = await self._invoke_once(
                chat_id=chat_id,
                prompt=prompt,
                cwd=cwd,
                model=effective_model,
                image_paths=image_paths,
                continue_session=False,
                timeout=timeout,
            )

        duration = time.monotonic() - start
        if chat_id in self._cancelled:
            self._cancelled.discard(chat_id)
            return TaskResult(
                text="🛑 Đã hủy tác vụ Antigravity CLI.",
                exit_code=-2,
                backend=self.name,
                model=effective_model or "(mặc định)",
                duration_sec=duration,
                raw_log=output,
            )

        if rc == 0:
            chat_state.agy_has_session = True

        text = output or f"(Antigravity CLI kết thúc với mã {rc}, không có output.)"
        return TaskResult(
            text=text,
            exit_code=rc,
            backend=self.name,
            model=effective_model or "(mặc định)",
            duration_sec=duration,
            raw_log=output,
        )

    async def cancel(self, chat_id: int) -> bool:
        proc = self._active_procs.get(chat_id)
        if not proc:
            return False
        self._cancelled.add(chat_id)
        await terminate_process_tree(proc)
        return True
