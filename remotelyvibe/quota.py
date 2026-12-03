from __future__ import annotations

import asyncio
import re
import shutil
from dataclasses import dataclass
from typing import Optional

from .ui import code, h

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_QUOTA_ROW_RE = re.compile(
    r"^(?P<group>.+?)\s{2,}(?P<limit>(?:Five Hour|Weekly|Daily|Monthly|Hourly|Rate)[^0-9]*?Limit(?:\s+Remaining)?)\s{2,}(?P<value>\d+%|disabled)\s*(?P<reset>.*)$",
    re.IGNORECASE,
)


@dataclass
class QuotaEntry:
    group: str
    limit_label: str
    percent: Optional[int]  # None when disabled
    raw_value: str
    reset_at: str = ""


def strip_ansi_and_spinners(raw: str) -> str:
    """Remove ANSI escape sequences and carriage-return spinner frames."""
    cleaned = _ANSI_RE.sub("", raw)
    lines: list[str] = []
    for line in cleaned.splitlines():
        if "\r" in line:
            line = line.split("\r")[-1]
        lines.append(line.rstrip())
    return "\n".join(lines)


def parse_agy_usage(raw_output: str) -> list[QuotaEntry]:
    """Parse `agy usage` stdout into structured QuotaEntry items."""
    text = strip_ansi_and_spinners(raw_output)
    entries: list[QuotaEntry] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower() == "quota:" or "fetching usage" in stripped.lower():
            continue
        match = _QUOTA_ROW_RE.match(stripped)
        if not match:
            continue
        group = match.group("group").strip()
        limit_label = match.group("limit").strip()
        raw_val = match.group("value").strip()
        reset_at = match.group("reset").strip()
        pct: Optional[int] = None
        if raw_val.endswith("%"):
            try:
                pct = max(0, min(100, int(raw_val[:-1])))
            except ValueError:
                pct = None
        entries.append(
            QuotaEntry(
                group=group,
                limit_label=limit_label,
                percent=pct,
                raw_value=raw_val,
                reset_at=reset_at,
            )
        )
    return entries


def render_progress_bar(percent: Optional[int], width: int = 10) -> tuple[str, str]:
    """Return (status_emoji, bar_string) for a quota percentage."""
    if percent is None:
        return "⚫", "─" * width
    clamped = max(0, min(100, percent))
    filled = round(clamped / 100 * width)
    bar = "█" * filled + "░" * (width - filled)
    if clamped >= 50:
        icon = "🟢"
    elif clamped >= 20:
        icon = "🟡"
    else:
        icon = "🔴"
    return icon, bar


def _short_limit_label(label: str) -> str:
    low = label.lower()
    if "five hour" in low:
        return "Khung 5 giờ"
    if "weekly" in low:
        return "Hạn mức tuần"
    if "daily" in low:
        return "Hạn mức ngày"
    return label


def format_quota_html(entries: list[QuotaEntry], raw_fallback: str = "", error: str = "") -> str:
    """Format quota entries into a clean, visual Telegram HTML card."""
    if error:
        return f"⚡ <b>Quota tài khoản (Antigravity)</b>\n\n❌ {h(error)}"

    if not entries:
        snippet = strip_ansi_and_spinners(raw_fallback).strip()
        if snippet:
            return f"⚡ <b>Quota tài khoản (Antigravity)</b>\n\n<pre><code>{h(snippet[:1500])}</code></pre>"
        return "⚡ <b>Quota tài khoản (Antigravity)</b>\n\nℹ️ Không có dữ liệu quota."

    grouped: dict[str, list[QuotaEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry.group, []).append(entry)

    lines: list[str] = ["⚡ <b>Quota tài khoản (Antigravity)</b>"]
    for group_name, items in grouped.items():
        lines.append("")
        lines.append(f"<b>🔹 {h(group_name)}</b>")
        for item in items:
            icon, bar = render_progress_bar(item.percent)
            short_lbl = _short_limit_label(item.limit_label)
            val_str = f"<b>{item.percent}%</b>" if item.percent is not None else "<i>disabled</i>"
            lines.append(f"{icon} {h(short_lbl)}: {code(bar)} {val_str}")
            if item.reset_at:
                lines.append(f"    ↻ Reset: {code(item.reset_at)}")

    lines.append("")
    lines.append("<i>🟢 ≥50%  •  🟡 20–49%  •  🔴 &lt;20%  •  ⚫ tắt</i>")
    return "\n".join(lines)


async def fetch_agy_quota(timeout: float = 15.0) -> tuple[list[QuotaEntry], str, str]:
    """Run `agy usage` and return (entries, raw_output, error_message)."""
    agy_bin = shutil.which("agy")
    if not agy_bin:
        return [], "", "Không tìm thấy lệnh `agy` trên máy. Hãy cài Antigravity CLI trước."

    try:
        proc = await asyncio.create_subprocess_exec(
            agy_bin,
            "usage",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        return [], "", f"Quá thời gian chờ ({int(timeout)}s) khi lấy quota từ `agy usage`."
    except OSError as exc:
        return [], "", f"Không thể chạy `agy usage`: {exc}"

    out_text = stdout.decode("utf-8", errors="replace")
    err_text = stderr.decode("utf-8", errors="replace")
    combined = out_text if out_text.strip() else err_text

    if proc.returncode != 0 and not out_text.strip():
        return [], combined, f"`agy usage` trả về mã lỗi {proc.returncode}: {strip_ansi_and_spinners(err_text).strip()[:300]}"

    entries = parse_agy_usage(combined)
    return entries, combined, ""
