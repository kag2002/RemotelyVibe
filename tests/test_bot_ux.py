from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from remotelyvibe.bot import PendingInput, RemotelyVibeBot
from remotelyvibe.config import Config
from remotelyvibe.ui import BTN_BROWSE, BTN_NEW, BTN_STATUS, MODEL_PRESETS


def _make_config(tmp_path: Path) -> Config:
    return Config(
        telegram_bot_token="123:TEST",
        allowed_user_ids={42},
        default_backend="gemini_api",
        configured_default_backend="gemini_api",
        default_workdir=tmp_path,
        gemini_api_key="env-key",
        gemini_api_model="gemini-4-hydrogen",
        gemini_cli_bin=None,
        gemini_cli_model="",
        gemini_cli_extra_args=["--yolo"],
        codex_cli_bin=None,
        codex_cli_model="",
        task_timeout_seconds=60,
        max_auto_images=5,
        state_dir=tmp_path / "state",
    )


def _make_message(text: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        reply_text=AsyncMock(),
        edit_text=AsyncMock(),
        delete=AsyncMock(),
        reply_photo=AsyncMock(),
        reply_document=AsyncMock(),
    )


def _make_update(text: str = "", user_id: int = 42, chat_id: int = 42) -> tuple[SimpleNamespace, SimpleNamespace]:
    msg = _make_message(text)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=msg,
        callback_query=None,
    )
    context = SimpleNamespace(
        args=[],
        bot=SimpleNamespace(send_message=AsyncMock(), send_chat_action=AsyncMock()),
    )
    return update, context


@pytest.mark.asyncio
async def test_quick_buttons_do_not_call_ai_backend(tmp_path: Path) -> None:
    bot = RemotelyVibeBot(_make_config(tmp_path))
    bot._dispatch_ai_task_from_message = AsyncMock()  # type: ignore[method-assign]

    for btn in (BTN_STATUS, BTN_NEW, BTN_BROWSE):
        update, context = _make_update(text=btn)
        await bot.handle_text(update, context)  # type: ignore[arg-type]

    bot._dispatch_ai_task_from_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_pending_input_auth_code_model_and_api_key(tmp_path: Path) -> None:
    bot = RemotelyVibeBot(_make_config(tmp_path))
    bot._dispatch_ai_task_from_message = AsyncMock()  # type: ignore[method-assign]

    # 1) Pasting auth code directly without /auth_code
    bot.auth_manager.submit_auth_code = AsyncMock(return_value=(True, "OK replay"))  # type: ignore[method-assign]
    bot._pending_input[42] = PendingInput(kind="auth_code", backend="gemini_cli")
    update, context = _make_update(text="http://localhost:8080/oauth2callback?code=abc")
    await bot.handle_text(update, context)  # type: ignore[arg-type]
    bot.auth_manager.submit_auth_code.assert_awaited_once_with(42, "http://localhost:8080/oauth2callback?code=abc")
    assert 42 not in bot._pending_input

    # 2) Custom model input
    bot._pending_input[42] = PendingInput(kind="model_custom", backend="gemini_api")
    update2, context2 = _make_update(text="gemini-4-neon")
    await bot.handle_text(update2, context2)  # type: ignore[arg-type]
    assert bot.state_store.get_chat(42).models["gemini_api"] == "gemini-4-neon"
    assert 42 not in bot._pending_input

    # 3) Adding Gemini API key deletes user's secret message
    bot._pending_input[42] = PendingInput(kind="account_add_key", backend="gemini_api")
    update3, context3 = _make_update(text="work AIzaSySecretKey999")
    await bot.handle_text(update3, context3)  # type: ignore[arg-type]
    update3.effective_message.delete.assert_awaited_once()
    active, keys = bot.auth_manager.list_api_keys()
    assert active == "work"
    assert "work" in keys
    bot._dispatch_ai_task_from_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_callbacks_backend_model_browser_account_cancel(tmp_path: Path) -> None:
    sub = tmp_path / "my_project"
    sub.mkdir()
    bot = RemotelyVibeBot(_make_config(tmp_path))
    bot.auth_manager.add_api_key("acc_one", "AIzaOne111111")
    bot.auth_manager.add_api_key("acc_two", "AIzaTwo222222")

    async def _send_cb(cb_data: str):
        qmsg = _make_message()
        query = SimpleNamespace(
            data=cb_data,
            message=qmsg,
            answer=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=42),
            effective_chat=SimpleNamespace(id=42),
            effective_message=None,
            callback_query=query,
        )
        context = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        await bot.handle_callback(update, context)  # type: ignore[arg-type]
        return qmsg

    # Switch backend
    await _send_cb("backend:codex_cli")
    assert bot.state_store.get_chat(42).backend == "codex_cli"

    await _send_cb("backend:gemini_api")
    assert bot.state_store.get_chat(42).backend == "gemini_api"

    # Pick model preset index 1
    await _send_cb("mdl:idx:1")
    assert bot.state_store.get_chat(42).models["gemini_api"] == MODEL_PRESETS["gemini_api"][1][0]

    # Browser open directory and select CWD
    bot._browser_view(42, tmp_path, page=0)
    await _send_cb("fs:dir:0")
    assert bot._browser_sessions[42].path == sub.resolve()
    await _send_cb("fs:cwd")
    assert Path(bot.state_store.get_chat(42).cwd) == sub.resolve()

    # Account list & switch
    await _send_cb("menu:account")
    assert bot._account_cache[42] == ["acc_one", "acc_two"]
    await _send_cb("acc:sw:0")
    active, _ = bot.auth_manager.list_api_keys()
    assert active == "acc_one"

    # Task cancel clears pending input / calls backend cancel
    bot._pending_input[42] = PendingInput(kind="shell_cmd")
    await _send_cb("task:cancel")
    assert 42 not in bot._pending_input


@pytest.mark.asyncio
async def test_one_time_deep_link_pairing(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("TELEGRAM_BOT_TOKEN=123:TEST\nALLOWED_TELEGRAM_USER_IDS=\n", encoding="utf-8")

    cfg = _make_config(tmp_path)
    cfg.allowed_user_ids = set()
    cfg.env_file = env_file
    bot = RemotelyVibeBot(cfg)

    token = bot._pairing_token
    assert token is not None
    assert (cfg.state_dir / "pairing_token").is_file()

    # 1) Wrong pairing token rejected
    u_bad, c_bad = _make_update(text="/start", user_id=42, chat_id=42)
    c_bad.args = ["pair_wrong"]
    await bot.cmd_start(u_bad, c_bad)  # type: ignore[arg-type]
    assert bot.config.allowed_user_ids == set()

    # 2) Valid pairing token authorizes user and persists into .env
    u_ok, c_ok = _make_update(text="/start", user_id=42, chat_id=42)
    c_ok.args = [f"pair_{token}"]
    await bot.cmd_start(u_ok, c_ok)  # type: ignore[arg-type]
    assert bot.config.allowed_user_ids == {42}
    assert bot._pairing_token is None
    assert not (cfg.state_dir / "pairing_token").exists()
    assert "ALLOWED_TELEGRAM_USER_IDS=42" in env_file.read_text(encoding="utf-8")

    # 3) Second user reusing same token is rejected
    u_intruder, c_intruder = _make_update(text="/start", user_id=999, chat_id=999)
    c_intruder.args = [f"pair_{token}"]
    await bot.cmd_start(u_intruder, c_intruder)  # type: ignore[arg-type]
    assert bot.config.allowed_user_ids == {42}
