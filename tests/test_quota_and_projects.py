from pathlib import Path

from remotelyvibe.projects import (
    ProjectItem,
    _parse_lsof_cwds,
    _parse_lsof_listeners,
    format_projects_html,
    merge_project_list,
)
from remotelyvibe.quota import format_quota_html, parse_agy_usage, render_progress_bar
from remotelyvibe.state import StateStore
from remotelyvibe.ui import build_projects_keyboard, build_quota_keyboard

SAMPLE_AGY_USAGE = """\r⠋ Fetching usage...\rQuota:
Gemini Models          Weekly Limit Remaining     49%       2026-12-09 12:50 +07
Gemini Models          Five Hour Limit Remaining  8%        2026-12-03 20:47 +07
Claude and GPT models  Weekly Limit Remaining     0%        2026-12-07 09:38 +07
Claude and GPT models  Five Hour Limit Remaining  disabled  
"""


def test_parse_agy_usage():
    entries = parse_agy_usage(SAMPLE_AGY_USAGE)
    assert len(entries) == 4
    assert entries[0].group == "Gemini Models"
    assert entries[0].percent == 49
    assert entries[0].reset_at == "2026-12-09 12:50 +07"
    assert entries[1].percent == 8
    assert entries[2].percent == 0
    assert entries[3].percent is None
    assert entries[3].raw_value == "disabled"


def test_render_progress_bar_and_html():
    icon_hi, bar_hi = render_progress_bar(80)
    assert icon_hi == "🟢"
    assert len(bar_hi) == 10

    icon_mid, _ = render_progress_bar(49)
    assert icon_mid == "🟡"

    icon_low, _ = render_progress_bar(8)
    assert icon_low == "🔴"

    icon_off, _ = render_progress_bar(None)
    assert icon_off == "⚫"

    entries = parse_agy_usage(SAMPLE_AGY_USAGE)
    html_text = format_quota_html(entries)
    assert "Gemini Models" in html_text
    assert "Khung 5 giờ" in html_text
    assert "Hạn mức tuần" in html_text
    assert "<b>8%</b>" in html_text
    assert "<i>disabled</i>" in html_text

    kb = build_quota_keyboard()
    cb_data = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert "quota:refresh" in cb_data
    assert "menu:home" in cb_data


def test_parse_lsof_helpers():
    raw_listeners = "p61270\ncnode\nn[::1]:5173\np3884\ncPython\nn*:8080\n"
    listeners = _parse_lsof_listeners(raw_listeners)
    assert listeners[61270] == ("node", [5173])
    assert listeners[3884] == ("Python", [8080])

    raw_cwds = "p61270\nn/tmp/dreamerize\np3884\nn/tmp/remotelyvibe\n"
    cwds = _parse_lsof_cwds(raw_cwds)
    assert cwds[61270] == "/tmp/dreamerize"
    assert cwds[3884] == "/tmp/remotelyvibe"


def test_merge_projects_and_keyboard(tmp_path: Path):
    proj_a = tmp_path / "Dreamerize"
    proj_b = tmp_path / "RemotelyVibe"
    proj_c = tmp_path / "OmniProxy"
    proj_a.mkdir()
    proj_b.mkdir()
    proj_c.mkdir()

    running = [ProjectItem(path=str(proj_a), name="Dreamerize", ports=[5173], is_running=True)]
    items = merge_project_list(
        running=running,
        bookmarks={"vibe": str(proj_b)},
        recent_cwds=[str(proj_c)],
        current_cwd=str(proj_b),
    )
    assert len(items) == 3
    assert items[0].name == "Dreamerize"
    assert items[0].is_running is True

    text = format_projects_html(items, str(proj_b))
    assert "Dreamerize" in text
    assert ":5173" in text

    kb = build_projects_keyboard(items, str(proj_b))
    cb_data = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert "proj:sw:0" in cb_data
    assert "proj:refresh" in cb_data
    assert "proj:pin" in cb_data


def test_state_record_cwd(tmp_path: Path):
    d1 = tmp_path / "p1"
    d2 = tmp_path / "p2"
    d1.mkdir()
    d2.mkdir()

    store = StateStore(tmp_path / "state", default_cwd=d1, default_backend="antigravity_cli")
    store.record_cwd(123, str(d1))
    store.record_cwd(123, str(d2))
    store.record_cwd(123, str(d1))

    state = store.get_chat(123)
    assert state.cwd == str(d1.resolve())
    assert state.recent_cwds == [str(d1.resolve()), str(d2.resolve())]
