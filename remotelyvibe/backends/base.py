from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

from remotelyvibe.state import ChatState

StatusCallback = Callable[[str], Awaitable[None]]


@dataclass
class TaskResult:
    text: str
    images: list[Path] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    exit_code: int = 0
    backend: str = ""
    model: str = ""
    duration_sec: float = 0.0
    raw_log: str = ""


class AIBackend(ABC):
    name: str = ""

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this backend is configured/installed and ready to run."""

    @abstractmethod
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
        """Execute an AI task and return TaskResult."""

    @abstractmethod
    async def cancel(self, chat_id: int) -> bool:
        """Cancel an in-flight task for chat_id if running."""
