from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

from remotelyvibe.auth_manager import AuthManager
from remotelyvibe.backends.antigravity_cli import build_agy_command
from remotelyvibe.backends.codex_cli import build_codex_command
from remotelyvibe.backends.gemini_api import GeminiApiBackend
from remotelyvibe.backends.gemini_cli import build_gemini_command
from remotelyvibe.config import Config
from remotelyvibe.state import ChatState


def _make_config(tmp_path: Path) -> Config:
    return Config(
        telegram_bot_token="123:ABC",
        allowed_user_ids={1},
        default_backend="gemini_api",
        configured_default_backend="gemini_api",
        default_workdir=tmp_path,
        gemini_api_key="test-key",
        gemini_api_model="gemini-4-hydrogen",
        gemini_cli_bin="/usr/local/bin/gemini",
        gemini_cli_model="",
        gemini_cli_extra_args=["--yolo"],
        codex_cli_bin="/usr/local/bin/codex",
        codex_cli_model="",
        task_timeout_seconds=60,
        max_auto_images=5,
        state_dir=tmp_path / "state",
    )


def test_build_codex_command_fresh_and_resume(tmp_path: Path) -> None:
    out_file = tmp_path / "out.txt"
    img = tmp_path / "img.png"

    fresh = build_codex_command(
        codex_bin="codex",
        prompt="Fix bug",
        model="o3",
        image_paths=[img],
        output_file=out_file,
        resume=False,
    )
    assert fresh[:3] == ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox"]
    assert "--color" in fresh
    assert "-m" in fresh and "o3" in fresh
    assert "-i" in fresh and str(img) in fresh
    assert fresh[-1] == "Fix bug"

    resumed = build_codex_command(
        codex_bin="codex",
        prompt="Continue",
        model="",
        image_paths=[],
        output_file=out_file,
        resume=True,
    )
    assert resumed[:4] == ["codex", "exec", "resume", "--last"]
    assert "-C" not in resumed
    assert "--color" not in resumed
    assert resumed[-1] == "Continue"


def test_build_gemini_command(tmp_path: Path) -> None:
    img = tmp_path / "pic.jpg"
    cmd = build_gemini_command(
        gemini_bin="gemini",
        prompt="Explain code",
        model="gemini-4-neon",
        extra_args=["--yolo"],
        image_paths=[img],
    )
    assert cmd[0] == "gemini"
    assert "--yolo" in cmd
    assert "-m" in cmd and "gemini-4-neon" in cmd
    assert "-p" in cmd
    assert str(img) in cmd[-1]
    assert "Explain code" in cmd[-1]


def test_build_agy_command(tmp_path: Path) -> None:
    img = tmp_path / "screen.png"
    cmd = build_agy_command(
        agy_bin="/Users/test/.gemini/bin/agy",
        prompt="Kiểm tra repo",
        model="gemini-4-neon-high",
        image_paths=[img],
        continue_session=True,
    )
    assert cmd[0] == "/Users/test/.gemini/bin/agy"
    assert "--dangerously-skip-permissions" in cmd
    assert "--continue" in cmd
    assert "--model" in cmd and "gemini-4-neon-high" in cmd
    assert "-p" in cmd
    assert str(img) in cmd[-1]
    assert "Kiểm tra repo" in cmd[-1]


@pytest.mark.asyncio
async def test_gemini_api_tool_loop_and_image_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_config(tmp_path)
    auth = AuthManager(cfg)
    backend = GeminiApiBackend(cfg, auth)
    state = ChatState(cwd=str(tmp_path), backend="gemini_api")

    plot_path = tmp_path / "plot.png"
    plot_path.write_bytes(b"PNGDATA")

    calls: list[dict] = []

    class FakeInteractions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return SimpleNamespace(
                    id="int_turn_1",
                    output_text=None,
                    output_image=None,
                    steps=[
                        SimpleNamespace(
                            type="function_call",
                            id="fc_1",
                            name="write_file",
                            arguments={"path": "hello.txt", "content": "xin chao"},
                        ),
                        SimpleNamespace(
                            type="function_call",
                            id="fc_2",
                            name="send_image_to_user",
                            arguments={"path": "plot.png"},
                        ),
                    ],
                )
            return SimpleNamespace(
                id="int_turn_2",
                output_text="Đã tạo hello.txt và đính kèm plot.png.",
                output_image=SimpleNamespace(
                    data=base64.b64encode(b"GENERATED").decode("ascii"),
                    mime_type="image/png",
                ),
                steps=[],
            )

    class FakeClient:
        def __init__(self, api_key: str) -> None:
            assert api_key == "test-key"
            self.interactions = FakeInteractions()

    monkeypatch.setattr("remotelyvibe.backends.gemini_api.genai.Client", FakeClient)

    result = await backend.run(
        chat_id=99,
        prompt="Tạo hello.txt và gửi plot.png",
        cwd=tmp_path,
        model="",
        image_paths=[],
        chat_state=state,
        timeout=30,
    )

    assert len(calls) == 2
    assert calls[1]["previous_interaction_id"] == "int_turn_1"
    assert calls[1]["input"][0]["type"] == "function_result"
    assert calls[1]["input"][0]["call_id"] == "fc_1"
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "xin chao"
    assert state.gemini_api_interaction_id == "int_turn_2"
    assert "hello.txt" in result.text
    assert plot_path in result.images
    assert len(result.images) == 2

    # Clean up temp generated image created during test
    for img in result.images:
        if img != plot_path:
            img.unlink(missing_ok=True)
