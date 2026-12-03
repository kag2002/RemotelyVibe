from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class ChatState:
    cwd: str
    backend: str
    models: dict[str, str] = field(default_factory=dict)
    bookmarks: dict[str, str] = field(default_factory=dict)
    gemini_api_interaction_id: Optional[str] = None
    codex_has_session: bool = False
    agy_has_session: bool = False
    active_accounts: dict[str, str] = field(default_factory=dict)
    recent_cwds: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any], default_cwd: str, default_backend: str) -> "ChatState":
        return cls(
            cwd=str(data.get("cwd") or default_cwd),
            backend=str(data.get("backend") or default_backend),
            models=dict(data.get("models") or {}),
            bookmarks=dict(data.get("bookmarks") or {}),
            gemini_api_interaction_id=data.get("gemini_api_interaction_id"),
            codex_has_session=bool(data.get("codex_has_session", False)),
            agy_has_session=bool(data.get("agy_has_session", False)),
            active_accounts=dict(data.get("active_accounts") or {}),
            recent_cwds=[str(p) for p in (data.get("recent_cwds") or []) if p][:10],
        )


def atomic_write_json(path: Path, payload: dict[str, Any], mode: Optional[int] = None) -> None:
    """Atomically write JSON payload to disk using a temporary file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        if mode is not None and os.name != "nt":
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class StateStore:
    """Persistent per-chat state backed by JSON."""

    def __init__(self, state_dir: Path, default_cwd: Path, default_backend: str) -> None:
        self.state_dir = state_dir
        self.state_file = state_dir / "state.json"
        self.default_cwd = str(default_cwd)
        self.default_backend = default_backend
        self._chats: dict[str, ChatState] = {}
        self.load()

    def load(self) -> None:
        if not self.state_file.is_file():
            self._chats = {}
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._chats = {}
            return

        chats_raw = raw.get("chats", {}) if isinstance(raw, dict) else {}
        loaded: dict[str, ChatState] = {}
        if isinstance(chats_raw, dict):
            for key, value in chats_raw.items():
                if isinstance(value, dict):
                    loaded[str(key)] = ChatState.from_dict(
                        value,
                        default_cwd=self.default_cwd,
                        default_backend=self.default_backend,
                    )
        self._chats = loaded

    def save(self) -> None:
        payload = {
            "chats": {cid: asdict(state) for cid, state in self._chats.items()},
        }
        atomic_write_json(self.state_file, payload)

    def get_chat(self, chat_id: int) -> ChatState:
        key = str(chat_id)
        if key not in self._chats:
            self._chats[key] = ChatState(
                cwd=self.default_cwd,
                backend=self.default_backend,
            )
            self.save()
        return self._chats[key]

    def update_chat(self, chat_id: int, state: ChatState) -> None:
        self._chats[str(chat_id)] = state
        self.save()

    def reset_session(self, chat_id: int) -> ChatState:
        state = self.get_chat(chat_id)
        state.gemini_api_interaction_id = None
        state.codex_has_session = False
        state.agy_has_session = False
        self.save()
        return state

    def record_cwd(self, chat_id: int, path: str, max_items: int = 8) -> ChatState:
        state = self.get_chat(chat_id)
        norm = str(Path(path).resolve())
        state.cwd = norm
        recents = [p for p in state.recent_cwds if p != norm]
        recents.insert(0, norm)
        state.recent_cwds = recents[:max_items]
        self.save()
        return state
