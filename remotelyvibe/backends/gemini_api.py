from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import platform
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from google import genai

from remotelyvibe.auth_manager import AuthManager
from remotelyvibe.backends.base import AIBackend, StatusCallback, TaskResult
from remotelyvibe.config import Config
from remotelyvibe.state import ChatState
from remotelyvibe.utils import resolve_path, run_shell_command

MAX_TOOL_ITERATIONS = 15

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "run_shell",
        "description": "Execute a shell command on the user's computer in the specified or current working directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run."},
                "cwd": {"type": "string", "description": "Optional directory path to execute in."},
            },
            "required": ["command"],
        },
    },
    {
        "type": "function",
        "name": "read_file",
        "description": "Read a text file from disk, optionally specifying 1-based line range.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path (relative to cwd or absolute)."},
                "start_line": {"type": "integer", "description": "Optional 1-based start line."},
                "end_line": {"type": "integer", "description": "Optional 1-based end line."},
            },
            "required": ["path"],
        },
    },
    {
        "type": "function",
        "name": "write_file",
        "description": "Write or overwrite a text file on disk (creates parent directories automatically).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Destination file path."},
                "content": {"type": "string", "description": "Full text content to write."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "type": "function",
        "name": "list_dir",
        "description": "List files and folders inside a directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (defaults to current working directory)."},
            },
        },
    },
    {
        "type": "function",
        "name": "search_files",
        "description": "Search for files matching a glob pattern inside a directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern such as '*.py' or '**/*test*'."},
                "path": {"type": "string", "description": "Root directory to search (defaults to cwd)."},
            },
            "required": ["pattern"],
        },
    },
    {
        "type": "function",
        "name": "send_image_to_user",
        "description": "Attach a local image file so it is sent back to the user on Telegram.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the local image file."},
                "caption": {"type": "string", "description": "Optional caption."},
            },
            "required": ["path"],
        },
    },
]


def _guess_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "image/jpeg"


def _extension_for_mime(mime: str) -> str:
    ext = mimetypes.guess_extension(mime) or ".png"
    if ext == ".jpe":
        return ".jpg"
    return ext


class GeminiApiBackend(AIBackend):
    name = "gemini_api"

    def __init__(self, config: Config, auth_manager: AuthManager) -> None:
        self.config = config
        self.auth_manager = auth_manager
        self._cancel_flags: dict[int, bool] = {}
        self._active_procs: dict[int, asyncio.subprocess.Process] = {}

    def is_available(self) -> bool:
        _, key = self.auth_manager.get_active_api_key(self.config.gemini_api_key)
        return bool(key)

    def _build_system_instruction(self, cwd: Path) -> str:
        return (
            "You are RemotelyVibe, an autonomous coding & system assistant operating on the user's computer "
            f"({platform.system()} {platform.release()}). Current working directory: {cwd}.\n"
            "You have full access to the filesystem and shell via the provided tools (`run_shell`, `read_file`, "
            "`write_file`, `list_dir`, `search_files`, `send_image_to_user`).\n"
            "Inspect files and run commands directly when helpful, report exact observed results concisely, "
            "and respond in the same language as the user (usually Vietnamese)."
        )

    async def _execute_tool(
        self,
        chat_id: int,
        name: str,
        arguments: dict[str, Any],
        cwd: Path,
        collected_images: list[Path],
        timeout: int,
    ) -> dict[str, Any]:
        if name == "run_shell":
            command = str(arguments.get("command") or "")
            raw_cwd = arguments.get("cwd")
            target_cwd = resolve_path(str(raw_cwd), cwd) if raw_cwd else cwd
            if not target_cwd.is_dir():
                return {"error": f"Directory not found: {target_cwd}"}

            def _on_proc(proc: asyncio.subprocess.Process) -> None:
                self._active_procs[chat_id] = proc

            try:
                rc, output = await run_shell_command(
                    command=command,
                    cwd=target_cwd,
                    timeout=min(timeout, 300),
                    on_proc=_on_proc,
                )
            finally:
                self._active_procs.pop(chat_id, None)

            if len(output) > 15000:
                output = output[:7500] + "\n...[truncated]...\n" + output[-7500:]
            return {"exit_code": rc, "output": output}

        if name == "read_file":
            raw_path = str(arguments.get("path") or "")
            target = resolve_path(raw_path, cwd)
            if not target.is_file():
                return {"error": f"File not found: {target}"}
            try:
                lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError as exc:
                return {"error": str(exc)}
            start_line = max(1, int(arguments.get("start_line") or 1))
            end_line = int(arguments.get("end_line") or min(len(lines), start_line + 299))
            sliced = lines[start_line - 1 : end_line]
            numbered = "\n".join(f"{start_line + idx}: {line}" for idx, line in enumerate(sliced))
            if len(numbered) > 20000:
                numbered = numbered[:20000] + "\n...[truncated]"
            return {
                "path": str(target),
                "total_lines": len(lines),
                "start_line": start_line,
                "end_line": min(end_line, len(lines)),
                "content": numbered,
            }

        if name == "write_file":
            raw_path = str(arguments.get("path") or "")
            content = str(arguments.get("content") or "")
            target = resolve_path(raw_path, cwd)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}
            except OSError as exc:
                return {"error": str(exc)}

        if name == "list_dir":
            raw_path = str(arguments.get("path") or "")
            target = resolve_path(raw_path, cwd) if raw_path else cwd
            if not target.is_dir():
                return {"error": f"Directory not found: {target}"}
            entries: list[str] = []
            try:
                for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:200]:
                    suffix = "/" if item.is_dir() else ""
                    entries.append(f"{item.name}{suffix}")
                return {"path": str(target), "entries": entries}
            except OSError as exc:
                return {"error": str(exc)}

        if name == "search_files":
            pattern = str(arguments.get("pattern") or "*")
            raw_path = str(arguments.get("path") or "")
            target = resolve_path(raw_path, cwd) if raw_path else cwd
            if not target.is_dir():
                return {"error": f"Directory not found: {target}"}
            matches: list[str] = []
            try:
                for p in target.glob(pattern):
                    matches.append(str(p))
                    if len(matches) >= 100:
                        break
                return {"root": str(target), "matches": matches}
            except OSError as exc:
                return {"error": str(exc)}

        if name == "send_image_to_user":
            raw_path = str(arguments.get("path") or "")
            target = resolve_path(raw_path, cwd)
            if not target.is_file():
                return {"error": f"Image not found: {target}"}
            if target not in collected_images:
                collected_images.append(target)
            return {"ok": True, "attached": str(target)}

        return {"error": f"Unknown tool: {name}"}

    def _build_initial_input(self, prompt: str, image_paths: list[Path]) -> Any:
        if not image_paths:
            return prompt
        blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img_path in image_paths:
            try:
                data_b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            except OSError:
                continue
            blocks.append(
                {
                    "type": "image",
                    "data": data_b64,
                    "mime_type": _guess_mime(img_path),
                }
            )
        return blocks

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
        _, api_key = self.auth_manager.get_active_api_key(self.config.gemini_api_key)
        if not api_key:
            raise RuntimeError(
                "Chưa có Gemini API Key. Hãy đặt `GEMINI_API_KEY` trong `.env` hoặc dùng `/account add <tên> <api_key>`."
            )

        self._cancel_flags[chat_id] = False
        effective_model = model.strip() or self.config.gemini_api_model
        start = time.monotonic()

        client = genai.Client(api_key=api_key)
        system_instruction = self._build_system_instruction(cwd)
        current_input: Any = self._build_initial_input(prompt, image_paths)
        prev_id: Optional[str] = chat_state.gemini_api_interaction_id
        collected_images: list[Path] = []
        last_text = ""

        try:
            for iteration in range(MAX_TOOL_ITERATIONS):
                if self._cancel_flags.get(chat_id):
                    return TaskResult(
                        text="🛑 Đã hủy tác vụ Gemini API.",
                        images=collected_images,
                        exit_code=-2,
                        backend=self.name,
                        model=effective_model,
                        duration_sec=time.monotonic() - start,
                    )

                kwargs: dict[str, Any] = {
                    "model": effective_model,
                    "input": current_input,
                    "system_instruction": system_instruction,
                    "tools": TOOL_DECLARATIONS,
                }
                if prev_id:
                    kwargs["previous_interaction_id"] = prev_id

                interaction = await asyncio.wait_for(
                    asyncio.to_thread(client.interactions.create, **kwargs),
                    timeout=timeout,
                )

                prev_id = getattr(interaction, "id", None) or prev_id
                chat_state.gemini_api_interaction_id = prev_id

                out_img = getattr(interaction, "output_image", None)
                if out_img and getattr(out_img, "data", None):
                    mime = getattr(out_img, "mime_type", None) or "image/png"
                    ext = _extension_for_mime(mime)
                    fd, img_tmp = tempfile.mkstemp(prefix="remotelyvibe_genai_", suffix=ext)
                    with open(fd, "wb") as fh:
                        fh.write(base64.b64decode(out_img.data))
                    collected_images.append(Path(img_tmp))

                steps = getattr(interaction, "steps", None) or []
                function_calls = [s for s in steps if getattr(s, "type", None) == "function_call"]

                if not function_calls:
                    last_text = getattr(interaction, "output_text", None) or ""
                    break

                if on_status:
                    tool_names = ", ".join(getattr(fc, "name", "tool") for fc in function_calls)
                    await on_status(f"⚙️ Gemini API đang chạy tool ({iteration + 1}): {tool_names}")

                function_results: list[dict[str, Any]] = []
                for fc in function_calls:
                    if self._cancel_flags.get(chat_id):
                        break
                    fc_name = getattr(fc, "name", "")
                    fc_id = getattr(fc, "id", "")
                    fc_args = getattr(fc, "arguments", None) or {}
                    if not isinstance(fc_args, dict):
                        fc_args = {}
                    result_obj = await self._execute_tool(
                        chat_id=chat_id,
                        name=fc_name,
                        arguments=fc_args,
                        cwd=cwd,
                        collected_images=collected_images,
                        timeout=timeout,
                    )
                    function_results.append(
                        {
                            "type": "function_result",
                            "name": fc_name,
                            "call_id": fc_id,
                            "result": [
                                {
                                    "type": "text",
                                    "text": json.dumps(result_obj, ensure_ascii=False),
                                }
                            ],
                        }
                    )

                current_input = function_results
            else:
                last_text = (
                    "⚠️ Đã đạt giới hạn số vòng gọi tool liên tiếp. "
                    "Hãy gửi tin nhắn tiếp theo để AI làm tiếp."
                )
        finally:
            self._cancel_flags.pop(chat_id, None)

        return TaskResult(
            text=last_text or "(Gemini API không trả về văn bản.)",
            images=collected_images,
            exit_code=0,
            backend=self.name,
            model=effective_model,
            duration_sec=time.monotonic() - start,
        )

    async def cancel(self, chat_id: int) -> bool:
        was_running = chat_id in self._cancel_flags
        self._cancel_flags[chat_id] = True
        proc = self._active_procs.get(chat_id)
        if proc:
            from remotelyvibe.utils import terminate_process_tree

            await terminate_process_tree(proc)
            return True
        return was_running
