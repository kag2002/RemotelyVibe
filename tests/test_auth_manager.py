from __future__ import annotations

from pathlib import Path

import pytest

from remotelyvibe.auth_manager import (
    AuthManager,
    parse_codex_device_auth,
    parse_gemini_oauth_info,
    validate_local_callback_url,
)
from remotelyvibe.config import Config


def _make_config(state_dir: Path, workdir: Path) -> Config:
    return Config(
        telegram_bot_token="123:ABC",
        allowed_user_ids={1},
        default_backend="gemini_api",
        configured_default_backend="gemini_api",
        default_workdir=workdir,
        gemini_api_key="env-key",
        gemini_api_model="gemini-4-hydrogen",
        gemini_cli_bin=None,
        gemini_cli_model="",
        gemini_cli_extra_args=["--yolo"],
        codex_cli_bin=None,
        codex_cli_model="",
        task_timeout_seconds=60,
        max_auto_images=5,
        state_dir=state_dir,
    )


def test_parse_codex_device_auth() -> None:
    sample = (
        "\x1b[1mOpen this URL:\x1b[0m https://auth.openai.com/codex/device\n"
        "Enter one-time code: \x1b[36mABCD-12345\x1b[0m\n"
    )
    url, code = parse_codex_device_auth(sample)
    assert url == "https://auth.openai.com/codex/device"
    assert code == "ABCD-12345"


def test_parse_gemini_oauth_info() -> None:
    sample = (
        "Please visit the following URL to authorize the application:\n"
        "https://accounts.google.com/o/oauth2/v2/auth?client_id=xyz&redirect_uri=http%3A%2F%2Flocalhost%3A45678%2Foauth2callback&response_type=code\n"
    )
    url, port = parse_gemini_oauth_info(sample)
    assert url is not None and url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert port == 45678


def test_validate_local_callback_url_ssrf_guard() -> None:
    ok_url = validate_local_callback_url(
        "http://localhost:45678/oauth2callback?code=4/0A&state=123",
        expected_port=45678,
    )
    assert ok_url == "http://127.0.0.1:45678/oauth2callback?code=4/0A&state=123"

    with pytest.raises(ValueError):
        validate_local_callback_url("http://evil.com:45678/oauth2callback?code=1", expected_port=45678)

    with pytest.raises(ValueError):
        validate_local_callback_url("https://localhost:45678/oauth2callback?code=1", expected_port=45678)

    with pytest.raises(ValueError):
        validate_local_callback_url("http://localhost:9999/oauth2callback?code=1", expected_port=45678)


def test_api_key_management(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path / "state", tmp_path)
    mgr = AuthManager(cfg)

    label, val = mgr.get_active_api_key(cfg.gemini_api_key)
    assert label == ".env"
    assert val == "env-key"

    mgr.add_api_key("personal", "AIzaSyPersonalKey1234")
    mgr.add_api_key("work", "AIzaSyWorkKey5678")
    active, masked = mgr.list_api_keys()
    assert active == "work"
    assert "personal" in masked and "work" in masked
    assert masked["work"].startswith("AIza")

    mgr.switch_api_key("personal")
    label, val = mgr.get_active_api_key(cfg.gemini_api_key)
    assert label == "personal"
    assert val == "AIzaSyPersonalKey1234"

    assert mgr.delete_api_key("personal") is True
    label, val = mgr.get_active_api_key(cfg.gemini_api_key)
    assert label == "work"
    assert val == "AIzaSyWorkKey5678"


def test_cli_profile_save_and_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    cfg = _make_config(tmp_path / "state", tmp_path)
    mgr = AuthManager(cfg)

    codex_auth = fake_home / ".codex" / "auth.json"
    codex_auth.parent.mkdir(parents=True)
    codex_auth.write_text('{"account":"acc1"}', encoding="utf-8")
    mgr.save_profile("codex_cli", "acc1")

    codex_auth.write_text('{"account":"acc2"}', encoding="utf-8")
    mgr.save_profile("codex_cli", "acc2")

    assert mgr.list_profiles("codex_cli") == ["acc1", "acc2"]

    mgr.switch_profile("codex_cli", "acc1")
    assert codex_auth.read_text(encoding="utf-8") == '{"account":"acc1"}'

    assert mgr.delete_profile("codex_cli", "acc2") is True
    assert mgr.list_profiles("codex_cli") == ["acc1"]
