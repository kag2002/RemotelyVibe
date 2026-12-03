from __future__ import annotations

from pathlib import Path

from remotelyvibe.ui import (
    BrowserSession,
    build_account_keyboard,
    build_backend_keyboard,
    build_bookmarks_keyboard,
    build_browser_keyboard,
    build_cancel_input_keyboard,
    build_dashboard_keyboard,
    build_login_challenge_keyboard,
    build_login_keyboard,
    build_model_keyboard,
    build_reply_keyboard,
    build_result_keyboard,
    build_running_keyboard,
    render_markdown_to_html,
)


def _assert_all_callbacks_under_64_bytes(markup) -> None:
    for row in markup.inline_keyboard:
        for btn in row:
            if btn.callback_data is not None:
                raw = btn.callback_data.encode("utf-8")
                assert len(raw) <= 64, f"callback_data too long ({len(raw)} bytes): {btn.callback_data}"


def test_render_markdown_to_html_escapes_and_formats() -> None:
    src = (
        "Kiểm tra `my_var_name` và **chữ đậm <quan trọng>** & ký tự:\n"
        "```python\n"
        "def foo_bar(a, b):\n"
        "    return a < b and a & b\n"
        "```\n"
        "Xong."
    )
    out = render_markdown_to_html(src)
    assert "<code>my_var_name</code>" in out
    assert "<b>chữ đậm &lt;quan trọng&gt;</b>" in out
    assert "<pre><code>def foo_bar(a, b):\n    return a &lt; b and a &amp; b</code></pre>" in out
    assert "&amp;" in out


def test_all_keyboards_stay_within_64_byte_callback_limit() -> None:
    _assert_all_callbacks_under_64_bytes(build_dashboard_keyboard())
    _assert_all_callbacks_under_64_bytes(
        build_backend_keyboard("gemini_cli", {"gemini_cli": True, "codex_cli": True, "gemini_api": False})
    )
    _assert_all_callbacks_under_64_bytes(build_model_keyboard("gemini_api", "gemini-4-hydrogen"))
    _assert_all_callbacks_under_64_bytes(build_login_keyboard())
    _assert_all_callbacks_under_64_bytes(build_login_challenge_keyboard("https://example.com/auth", True))
    _assert_all_callbacks_under_64_bytes(
        build_account_keyboard("gemini_api", "work", ["personal", "work", "extra_very_long_profile_name_12345"])
    )
    _assert_all_callbacks_under_64_bytes(
        build_account_keyboard("codex_cli", "acc1", ["acc1", "acc2"], delete_mode=True)
    )
    _assert_all_callbacks_under_64_bytes(build_bookmarks_keyboard(["proj_a", "proj_b"]))
    _assert_all_callbacks_under_64_bytes(build_bookmarks_keyboard(["proj_a"], delete_mode=True))
    _assert_all_callbacks_under_64_bytes(
        build_browser_keyboard(
            dirs=[(0, "thư_mục_rất_dài_có_tiếng_việt_và_ký_tự_đặc_biệt_1234567890")],
            files=[(0, "tập_tin_báo_cáo_cuối_cùng_phiên_bản_rất_dài_2026.pdf")],
            page=1,
            total_pages=3,
            has_parent=True,
        )
    )
    _assert_all_callbacks_under_64_bytes(build_running_keyboard())
    _assert_all_callbacks_under_64_bytes(build_result_keyboard())
    _assert_all_callbacks_under_64_bytes(build_cancel_input_keyboard())

    rk = build_reply_keyboard()
    assert len(rk.keyboard) == 3


def test_browser_session_sorting_and_pagination(tmp_path: Path) -> None:
    for i in range(5):
        (tmp_path / f"dir_{i:02d}").mkdir()
    for i in range(5):
        (tmp_path / f"file_{i:02d}.txt").write_text("hi", encoding="utf-8")

    session_p0 = BrowserSession.load_directory(tmp_path, page=0, page_size=6)
    assert len(session_p0.dirs) == 5
    assert len(session_p0.files) == 5
    dirs0, files0, total_pages = session_p0.page_slice()
    assert total_pages == 2
    assert len(dirs0) == 5
    assert len(files0) == 1
    assert files0[0] == (0, "file_00.txt")

    session_p1 = BrowserSession.load_directory(tmp_path, page=1, page_size=6)
    dirs1, files1, _ = session_p1.page_slice()
    assert dirs1 == []
    assert [idx for idx, _ in files1] == [1, 2, 3, 4]
