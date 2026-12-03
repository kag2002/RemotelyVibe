from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Optional

from remotelyvibe.backends.base import AIBackend, StatusCallback, TaskResult
from remotelyvibe.config import Config
from remotelyvibe.state import ChatState
from remotelyvibe.utils import strip_ansi, subprocess_session_kwargs, terminate_process_tree


def build_gemini_command(
    gemini_bin: str,
    prompt: str,
    model: str,
    extra_args: list[str],
    image_paths: list[Path],
) -> list[str]:
    """Build non-interactive Gemini CLI invocation."""
    effective_prompt = prompt
    if image_paths:
        paths_block = "\n".join(f"- {p}" for p in image_paths)
        effective_prompt = (
            f"[Người dùng đính kèm các file ảnh local sau, bạn có thể đọc trực tiếp:]\n"
            f"{paths_block}\n\n{prompt}"
        )

    cmd = [gemini_bin, *extra_args]
    if model.strip():
        cmd.extend(["-m", model.strip()])
    cmd.extend(["-p", effective_prompt])
    return cmd


class GeminiCliBackend(AIBackend):
    name = "gemini_cli"

    def __init__(self, config: Config) -> None:
        self.config = config
        self._active_procs: dict[int, asyncio.subprocess.Process] = {}
        self._cancelled: set[int] = set()

    def is_available(self) -> bool:
        return bool(self.config.gemini_cli_bin)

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
        if not self.config.gemini_cli_bin:
            raise RuntimeError(
                "Không tìm thấy Gemini CLI (`gemini`). Hãy cài bằng `npm install -g @google/gemini-cli`."
            )

        self._cancelled.discard(chat_id)
        effective_model = model.strip() or self.config.gemini_cli_model
        cmd = build_gemini_command(
            gemini_bin=self.config.gemini_cli_bin,
            prompt=prompt,
            model=effective_model,
            extra_args=self.config.gemini_cli_extra_args,
            image_paths=image_paths,
        )

        start = time.monotonic()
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
            return TaskResult(
                text=f"⏱ Gemini CLI vượt quá thời gian chờ ({timeout}s).",
                exit_code=-1,
                backend=self.name,
                model=effective_model or "(mặc định)",
                duration_sec=time.monotonic() - start,
            )
        finally:
            if self._active_procs.get(chat_id) is proc:
                self._active_procs.pop(chat_id, None)

        duration = time.monotonic() - start
        raw_log = strip_ansi(stdout_bytes.decode("utf-8", errors="replace")).strip()

        if chat_id in self._cancelled:
            self._cancelled.discard(chat_id)
            return TaskResult(
                text="🛑 Đã hủy tác vụ Gemini CLI.",
                exit_code=-2,
                backend=self.name,
                model=effective_model or "(mặc định)",
                duration_sec=duration,
                raw_log=raw_log,
            )

        rc = proc.returncode or 0
        text = raw_log or f"(Gemini CLI kết thúc với mã {rc}, không có output.)"
        return TaskResult(
            text=text,
            exit_code=rc,
            backend=self.name,
            model=effective_model or "(mặc định)",
            duration_sec=duration,
            raw_log=raw_log,
        )

    async def cancel(self, chat_id: int) -> bool:
        proc = self._active_procs.get(chat_id)
        if not proc:
            return False
        self._cancelled.add(chat_id)
        await terminate_process_tree(proc)
        return True
