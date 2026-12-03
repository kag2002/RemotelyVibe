from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path
from typing import Optional

from remotelyvibe.backends.base import AIBackend, StatusCallback, TaskResult
from remotelyvibe.config import Config
from remotelyvibe.state import ChatState
from remotelyvibe.utils import strip_ansi, subprocess_session_kwargs, terminate_process_tree


def build_codex_command(
    codex_bin: str,
    prompt: str,
    model: str,
    image_paths: list[Path],
    output_file: Path,
    resume: bool = False,
) -> list[str]:
    """Build codex exec / codex exec resume command.

    Note: `codex exec resume` does NOT accept `-C` or `--color`, so working directory
    is passed via subprocess `cwd=...` instead.
    """
    if resume:
        cmd = [
            codex_bin,
            "exec",
            "resume",
            "--last",
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "-o",
            str(output_file),
        ]
    else:
        cmd = [
            codex_bin,
            "exec",
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "--color",
            "never",
            "-o",
            str(output_file),
        ]

    if model.strip():
        cmd.extend(["-m", model.strip()])

    for img in image_paths:
        cmd.extend(["-i", str(img)])

    cmd.append(prompt)
    return cmd


class CodexCliBackend(AIBackend):
    name = "codex_cli"

    def __init__(self, config: Config) -> None:
        self.config = config
        self._active_procs: dict[int, asyncio.subprocess.Process] = {}
        self._cancelled: set[int] = set()

    def is_available(self) -> bool:
        return bool(self.config.codex_cli_bin)

    async def _invoke_once(
        self,
        chat_id: int,
        prompt: str,
        cwd: Path,
        model: str,
        image_paths: list[Path],
        resume: bool,
        timeout: int,
    ) -> tuple[int, str, str]:
        assert self.config.codex_cli_bin is not None
        fd, tmp_name = tempfile.mkstemp(prefix="remotelyvibe_codex_", suffix=".txt")
        os.close(fd)
        output_file = Path(tmp_name)

        cmd = build_codex_command(
            codex_bin=self.config.codex_cli_bin,
            prompt=prompt,
            model=model,
            image_paths=image_paths,
            output_file=output_file,
            resume=resume,
        )

        try:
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
                return -1, "", f"⏱ Codex CLI vượt quá thời gian chờ ({timeout}s)."
            finally:
                if self._active_procs.get(chat_id) is proc:
                    self._active_procs.pop(chat_id, None)

            raw_log = strip_ansi(stdout_bytes.decode("utf-8", errors="replace")).strip()
            last_msg = ""
            if output_file.is_file():
                last_msg = strip_ansi(output_file.read_text(encoding="utf-8", errors="replace")).strip()
            return proc.returncode or 0, last_msg, raw_log
        finally:
            try:
                output_file.unlink(missing_ok=True)
            except OSError:
                pass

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
        if not self.config.codex_cli_bin:
            raise RuntimeError("Codex CLI chưa được tìm thấy trên máy.")

        self._cancelled.discard(chat_id)
        effective_model = model.strip() or self.config.codex_cli_model
        start = time.monotonic()

        use_resume = bool(chat_state.codex_has_session)
        rc, last_msg, raw_log = await self._invoke_once(
            chat_id=chat_id,
            prompt=prompt,
            cwd=cwd,
            model=effective_model,
            image_paths=image_paths,
            resume=use_resume,
            timeout=timeout,
        )

        if (
            use_resume
            and rc != 0
            and chat_id not in self._cancelled
            and any(
                hint in raw_log.lower()
                for hint in ("no recorded session", "session", "not found", "no previous")
            )
        ):
            if on_status:
                await on_status("⏳ Phiên Codex cũ không khả dụng, đang tạo phiên mới...")
            rc, last_msg, raw_log = await self._invoke_once(
                chat_id=chat_id,
                prompt=prompt,
                cwd=cwd,
                model=effective_model,
                image_paths=image_paths,
                resume=False,
                timeout=timeout,
            )

        duration = time.monotonic() - start
        if chat_id in self._cancelled:
            self._cancelled.discard(chat_id)
            return TaskResult(
                text="🛑 Đã hủy tác vụ Codex CLI.",
                exit_code=-2,
                backend=self.name,
                model=effective_model or "(mặc định)",
                duration_sec=duration,
                raw_log=raw_log,
            )

        if rc == 0:
            chat_state.codex_has_session = True

        text = last_msg or raw_log or f"(Codex CLI kết thúc với mã {rc}, không có output.)"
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
