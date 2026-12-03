from __future__ import annotations

from pathlib import Path

from remotelyvibe.state import StateStore


def test_state_persistence_and_reset(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    default_cwd = tmp_path / "project"
    default_cwd.mkdir()

    store = StateStore(state_dir=state_dir, default_cwd=default_cwd, default_backend="codex_cli")
    chat = store.get_chat(12345)
    assert chat.cwd == str(default_cwd)
    assert chat.backend == "codex_cli"

    other_dir = tmp_path / "other"
    other_dir.mkdir()
    chat.cwd = str(other_dir)
    chat.backend = "gemini_api"
    chat.models["gemini_api"] = "gemini-4-neon"
    chat.bookmarks["proj"] = str(default_cwd)
    chat.gemini_api_interaction_id = "int_abc"
    chat.codex_has_session = True
    chat.active_accounts["gemini_api"] = "work"
    store.save()

    reloaded = StateStore(state_dir=state_dir, default_cwd=default_cwd, default_backend="codex_cli")
    chat2 = reloaded.get_chat(12345)
    assert chat2.cwd == str(other_dir)
    assert chat2.backend == "gemini_api"
    assert chat2.models["gemini_api"] == "gemini-4-neon"
    assert chat2.bookmarks["proj"] == str(default_cwd)
    assert chat2.gemini_api_interaction_id == "int_abc"
    assert chat2.codex_has_session is True
    assert chat2.active_accounts["gemini_api"] == "work"

    reloaded.reset_session(12345)
    chat3 = reloaded.get_chat(12345)
    assert chat3.gemini_api_interaction_id is None
    assert chat3.codex_has_session is False
