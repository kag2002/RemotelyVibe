from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from telegram.constants import ParseMode
from telegram.error import TelegramError

# Quick Reply Keyboard labels
BTN_STATUS = "📊 Trạng thái"
BTN_BROWSE = "📂 Thư mục"
BTN_PROJECTS = "🚀 Dự án"
BTN_QUOTA = "⚡ Quota"
BTN_BACKEND = "🤖 Đổi AI"
BTN_ACCOUNT = "🔐 Tài khoản"
BTN_SCREEN = "🖥 Màn hình"
BTN_SHELL = "💻 Lệnh Shell"
BTN_NEW = "🆕 Phiên mới"
BTN_CANCEL = "🛑 Dừng"
BTN_MENU = "⚙️ Menu"

QUICK_BUTTONS = {
    BTN_STATUS,
    BTN_BROWSE,
    BTN_PROJECTS,
    BTN_QUOTA,
    BTN_BACKEND,
    BTN_ACCOUNT,
    BTN_SCREEN,
    BTN_SHELL,
    BTN_NEW,
    BTN_CANCEL,
    BTN_MENU,
}

MODEL_PRESETS: dict[str, list[tuple[str, str]]] = {
    "antigravity_cli": [
        ("default", "Mặc định (agy)"),
        ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
        ("gemini-4-neon-low", "Gemini 4 Neon (Low)"),
        ("gemini-4-carbon-high", "Gemini 4 Carbon (High)"),
        ("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)"),
        ("claude-sonnet-5-5-high", "Claude Sonnet 5.5 (High)"),
        ("claude-opus-5-5-high", "Claude Opus 5.5 (High)"),
    ],
    "gemini_api": [
        ("gemini-4-hydrogen", "Hydrogen (nhanh, mặc định)"),
        ("gemini-4-neon", "Neon (mạnh & nhanh)"),
        ("gemini-4-carbon", "Carbon (suy luận sâu)"),
        ("gemini-4-argon", "Argon (coding nhanh)"),
        ("gemini-3.5-flash-lite", "3.5 Flash-Lite (siêu nhẹ)"),
        ("gemini-nano-banana-2.1", "Nano Banana 2.1 (tạo ảnh)"),
    ],
    "gemini_cli": [
        ("default", "Mặc định (CLI)"),
        ("gemini-4-hydrogen", "gemini-4-hydrogen"),
        ("gemini-4-neon", "gemini-4-neon"),
        ("gemini-4-carbon", "gemini-4-carbon"),
    ],
    "codex_cli": [
        ("default", "Mặc định (CLI)"),
        ("o3", "o3"),
        ("gpt-5.4", "gpt-5.4"),
    ],
}

_FENCE_RE = re.compile(r"```(?:[a-zA-Z0-9_+-]+)?\n(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^\n*]+?)\*\*")


def h(text: object) -> str:
    """Escape text for Telegram HTML parse mode."""
    return html.escape(str(text), quote=False)


def code(text: object) -> str:
    return f"<code>{h(text)}</code>"


def pre(text: object) -> str:
    return f"<pre><code>{h(text)}</code></pre>"


def _render_plain_segment_to_html(segment: str) -> str:
    """Render inline code and bold inside a non-fenced text segment safely."""
    placeholders: dict[str, str] = {}

    def _replace_inline_code(match: re.Match[str]) -> str:
        token = f"\x00CODE{len(placeholders)}\x00"
        placeholders[token] = code(match.group(1))
        return token

    with_code_tokens = _INLINE_CODE_RE.sub(_replace_inline_code, segment)

    def _replace_bold(match: re.Match[str]) -> str:
        token = f"\x00BOLD{len(placeholders)}\x00"
        inner = match.group(1)
        # Restore any inline code tokens inside bold
        escaped_inner = h(inner)
        for tok, replacement in placeholders.items():
            escaped_inner = escaped_inner.replace(tok, replacement)
        placeholders[token] = f"<b>{escaped_inner}</b>"
        return token

    with_tokens = _BOLD_RE.sub(_replace_bold, with_code_tokens)
    escaped = h(with_tokens)
    for token, replacement in placeholders.items():
        escaped = escaped.replace(token, replacement)
    return escaped


def render_markdown_to_html(text: str) -> str:
    """Convert common Markdown (code fences, inline code, **bold**) into safe Telegram HTML."""
    if not text:
        return ""

    parts: list[str] = []
    last_idx = 0
    for match in _FENCE_RE.finditer(text):
        before = text[last_idx : match.start()]
        if before:
            parts.append(_render_plain_segment_to_html(before))
        code_body = match.group(1).strip("\n")
        parts.append(pre(code_body))
        last_idx = match.end()

    tail = text[last_idx:]
    if tail:
        parts.append(_render_plain_segment_to_html(tail))

    return "".join(parts)


def _strip_html_tags(text: str) -> str:
    plain = re.sub(r"</?(?:b|i|u|s|code|pre|a)(?:\s+[^>]*)?>", "", text)
    return html.unescape(plain)


async def safe_reply_html(
    msg: Any,
    text: str,
    reply_markup: Any = None,
    disable_web_page_preview: bool = True,
) -> Any:
    """Send HTML reply, falling back to plain text if Telegram rejects HTML entities."""
    try:
        return await msg.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )
    except TelegramError:
        return await msg.reply_text(
            _strip_html_tags(text),
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )


async def safe_edit_html(
    msg: Any,
    text: str,
    reply_markup: Any = None,
    disable_web_page_preview: bool = True,
) -> Any:
    """Edit message with HTML, falling back to plain text if Telegram rejects HTML."""
    try:
        return await msg.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )
    except TelegramError as exc:
        if "message is not modified" in str(exc).lower():
            return msg
        try:
            return await msg.edit_text(
                _strip_html_tags(text),
                reply_markup=reply_markup,
                disable_web_page_preview=disable_web_page_preview,
            )
        except TelegramError:
            return msg


def _truncate_label(text: str, max_chars: int = 34) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"


# ----------------------------------------------------------------------
# Keyboards
# ----------------------------------------------------------------------
def build_reply_keyboard() -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(BTN_PROJECTS), KeyboardButton(BTN_QUOTA), KeyboardButton(BTN_BACKEND)],
        [KeyboardButton(BTN_BROWSE), KeyboardButton(BTN_SCREEN), KeyboardButton(BTN_SHELL)],
        [KeyboardButton(BTN_ACCOUNT), KeyboardButton(BTN_CANCEL), KeyboardButton(BTN_MENU)],
    ]
    return ReplyKeyboardMarkup(
        rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Nhắn việc cho AI hoặc bấm nút nhanh...",
    )


def build_dashboard_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🚀 Dự án đang chạy", callback_data="menu:projects"),
                InlineKeyboardButton("⚡ Xem Quota", callback_data="quick:quota"),
            ],
            [
                InlineKeyboardButton("📊 Trạng thái", callback_data="quick:status"),
                InlineKeyboardButton("📂 Duyệt thư mục", callback_data="quick:browse"),
            ],
            [
                InlineKeyboardButton("🤖 Đổi AI", callback_data="menu:backend"),
                InlineKeyboardButton("🧠 Đổi Model", callback_data="menu:model"),
            ],
            [
                InlineKeyboardButton("🔐 Đăng nhập / Đổi Acc", callback_data="menu:login"),
                InlineKeyboardButton("👤 Quản lý Acc", callback_data="menu:account"),
            ],
            [
                InlineKeyboardButton("📌 Bookmarks", callback_data="menu:bookmarks"),
                InlineKeyboardButton("🖥 Chụp màn hình", callback_data="quick:screen"),
            ],
            [
                InlineKeyboardButton("💻 Chạy lệnh Shell", callback_data="quick:shell"),
                InlineKeyboardButton("🆕 Phiên mới", callback_data="quick:new"),
            ],
        ]
    )


def build_quota_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔄 Làm mới", callback_data="quota:refresh"),
                InlineKeyboardButton("🤖 Đổi AI", callback_data="menu:backend"),
                InlineKeyboardButton("🧠 Đổi Model", callback_data="menu:model"),
            ],
            [InlineKeyboardButton("⬅️ Menu", callback_data="menu:home")],
        ]
    )


def build_projects_keyboard(items: Sequence[Any], current_cwd: str) -> InlineKeyboardMarkup:
    cur_norm = str(Path(current_cwd).resolve()) if Path(current_cwd).exists() else current_cwd
    rows: list[list[InlineKeyboardButton]] = []
    for idx, item in enumerate(items):
        is_active = item.path == cur_norm
        prefix = "✓ " if is_active else ""
        if item.is_running:
            port_badge = f" :{item.ports[0]}" if item.ports else ""
            label = f"{prefix}🟢 {item.name}{port_badge}"
        elif item.is_bookmarked:
            label = f"{prefix}📌 {item.name}"
        else:
            label = f"{prefix}🕒 {item.name}"
        rows.append([InlineKeyboardButton(_truncate_label(label, 38), callback_data=f"proj:sw:{idx}")])

    rows.append(
        [
            InlineKeyboardButton("🔄 Quét lại", callback_data="proj:refresh"),
            InlineKeyboardButton("⭐ Lưu hiện tại", callback_data="proj:pin"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton("📂 Duyệt thư mục", callback_data="quick:browse"),
            InlineKeyboardButton("⬅️ Menu", callback_data="menu:home"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def build_backend_keyboard(current: str, availability: dict[str, bool]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for bname in ("antigravity_cli", "codex_cli", "gemini_cli", "gemini_api"):
        ok = "✅" if availability.get(bname, False) else "❌"
        prefix = "• " if bname == current else ""
        rows.append([InlineKeyboardButton(f"{prefix}{ok} {bname}", callback_data=f"backend:{bname}")])
    rows.append([InlineKeyboardButton("⬅️ Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def build_model_keyboard(backend: str, current_model: str) -> InlineKeyboardMarkup:
    presets = MODEL_PRESETS.get(backend, [])
    rows: list[list[InlineKeyboardButton]] = []
    for idx, (model_id, label) in enumerate(presets):
        active = "✓ " if current_model == model_id or (model_id == "default" and current_model == "(mặc định)") else ""
        rows.append([InlineKeyboardButton(f"{active}{label}", callback_data=f"mdl:idx:{idx}")])
    rows.append([InlineKeyboardButton("✏️ Nhập tên model khác", callback_data="mdl:custom")])
    rows.append([InlineKeyboardButton("⬅️ Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def build_login_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔐 Codex CLI (link + device code)", callback_data="login:codex_cli")],
            [InlineKeyboardButton("🔐 Gemini CLI (link Google OAuth)", callback_data="login:gemini_cli")],
            [InlineKeyboardButton("🔑 Gemini API Key (link AI Studio)", callback_data="login:gemini_api")],
            [
                InlineKeyboardButton("👤 Acc đã lưu", callback_data="menu:account"),
                InlineKeyboardButton("⬅️ Menu", callback_data="menu:home"),
            ],
        ]
    )


def build_login_challenge_keyboard(url: Optional[str], needs_code: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if url:
        rows.append([InlineKeyboardButton("🌐 Mở trang đăng nhập", url=url)])
    if needs_code:
        rows.append([InlineKeyboardButton("📋 Dán mã / URL vào ô chat bên dưới", callback_data="noop")])
    rows.append([InlineKeyboardButton("❌ Hủy đăng nhập", callback_data="login:cancel")])
    return InlineKeyboardMarkup(rows)


def build_account_keyboard(
    backend: str,
    active_name: str,
    items: list[str],
    delete_mode: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if delete_mode:
        for idx, name in enumerate(items):
            rows.append([InlineKeyboardButton(f"🗑 Xóa {name}", callback_data=f"acc:rm:{idx}")])
        rows.append([InlineKeyboardButton("⬅️ Quay lại", callback_data="menu:account")])
        return InlineKeyboardMarkup(rows)

    for idx, name in enumerate(items):
        mark = "✓ " if name == active_name else ""
        rows.append([InlineKeyboardButton(f"{mark}👤 {name}", callback_data=f"acc:sw:{idx}")])

    action_row: list[InlineKeyboardButton] = []
    if backend == "gemini_api":
        action_row.append(InlineKeyboardButton("➕ Thêm API Key", callback_data="acc:add"))
    else:
        action_row.append(InlineKeyboardButton("💾 Lưu acc hiện tại", callback_data="acc:save"))
    action_row.append(InlineKeyboardButton("🔐 Link acc mới", callback_data=f"login:{backend}"))
    rows.append(action_row)

    footer: list[InlineKeyboardButton] = []
    if items:
        footer.append(InlineKeyboardButton("🗑 Xóa acc", callback_data="acc:delmode"))
    footer.append(InlineKeyboardButton("⬅️ Menu", callback_data="menu:home"))
    rows.append(footer)
    return InlineKeyboardMarkup(rows)


def build_bookmarks_keyboard(names: list[str], delete_mode: bool = False) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if delete_mode:
        for idx, name in enumerate(names):
            rows.append([InlineKeyboardButton(f"🗑 Xóa {name}", callback_data=f"bm:rm:{idx}")])
        rows.append([InlineKeyboardButton("⬅️ Quay lại", callback_data="menu:bookmarks")])
        return InlineKeyboardMarkup(rows)

    for idx, name in enumerate(names):
        rows.append([InlineKeyboardButton(f"📌 {name}", callback_data=f"bm:go:{idx}")])

    row_actions = [InlineKeyboardButton("➕ Lưu CWD hiện tại", callback_data="bm:add_cwd")]
    if names:
        row_actions.append(InlineKeyboardButton("🗑 Xóa bookmark", callback_data="bm:delmode"))
    rows.append(row_actions)
    rows.append([InlineKeyboardButton("⬅️ Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def _normalize_indexed(items: Sequence[Union[str, tuple[int, str]]]) -> list[tuple[int, str]]:
    result: list[tuple[int, str]] = []
    for i, item in enumerate(items):
        if isinstance(item, tuple):
            result.append((int(item[0]), str(item[1])))
        else:
            result.append((i, str(item)))
    return result


def build_browser_keyboard(
    dirs: Sequence[Union[str, tuple[int, str]]],
    files: Sequence[Union[str, tuple[int, str]]],
    page: int,
    total_pages: int,
    has_parent: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    nav_row: list[InlineKeyboardButton] = []
    if has_parent:
        nav_row.append(InlineKeyboardButton("⬆️ Lên 1 cấp", callback_data="fs:up"))
    nav_row.append(InlineKeyboardButton("🏠 Home", callback_data="fs:home"))
    nav_row.append(InlineKeyboardButton("✅ Chọn làm CWD", callback_data="fs:cwd"))
    rows.append(nav_row)

    for idx, name in _normalize_indexed(dirs):
        rows.append([InlineKeyboardButton(f"📁 {_truncate_label(name)}", callback_data=f"fs:dir:{idx}")])

    for idx, name in _normalize_indexed(files):
        rows.append([InlineKeyboardButton(f"📄 {_truncate_label(name)}", callback_data=f"fs:file:{idx}")])

    if total_pages > 1:
        pag_row: list[InlineKeyboardButton] = []
        if page > 0:
            pag_row.append(InlineKeyboardButton("◀️ Trước", callback_data=f"fs:page:{page - 1}"))
        pag_row.append(InlineKeyboardButton(f"Trang {page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            pag_row.append(InlineKeyboardButton("Sau ▶️", callback_data=f"fs:page:{page + 1}"))
        rows.append(pag_row)

    rows.append(
        [
            InlineKeyboardButton("⭐ Lưu Bookmark", callback_data="fs:bm"),
            InlineKeyboardButton("📌 Bookmarks", callback_data="menu:bookmarks"),
            InlineKeyboardButton("✖️ Đóng", callback_data="fs:close"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def build_running_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🛑 Dừng ngay", callback_data="task:cancel")]])


def build_result_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔄 Chạy lại", callback_data="task:retry"),
                InlineKeyboardButton("🚀 Dự án", callback_data="menu:projects"),
                InlineKeyboardButton("⚡ Quota", callback_data="quick:quota"),
            ],
            [
                InlineKeyboardButton("🖥 Màn hình", callback_data="quick:screen"),
                InlineKeyboardButton("📂 Thư mục", callback_data="quick:browse"),
                InlineKeyboardButton("🆕 Phiên mới", callback_data="quick:new"),
            ],
        ]
    )


def build_cancel_input_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Hủy nhập", callback_data="input:cancel")]])


# ----------------------------------------------------------------------
# Directory Browser session state
# ----------------------------------------------------------------------
@dataclass
class BrowserSession:
    path: Path
    dirs: list[Path]
    files: list[Path]
    page: int = 0
    page_size: int = 6

    @classmethod
    def load_directory(cls, path: Path, page: int = 0, page_size: int = 6) -> "BrowserSession":
        resolved = path.resolve()
        dirs: list[Path] = []
        files: list[Path] = []
        try:
            entries = sorted(resolved.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            entries = []

        for entry in entries:
            if entry.is_dir():
                dirs.append(entry)
            elif entry.is_file():
                files.append(entry)

        total_items = len(dirs) + len(files)
        total_pages = max(1, math.ceil(total_items / max(1, page_size)))
        clamped_page = max(0, min(page, total_pages - 1))
        return cls(
            path=resolved,
            dirs=dirs,
            files=files,
            page=clamped_page,
            page_size=page_size,
        )

    def page_slice(self) -> tuple[list[tuple[int, str]], list[tuple[int, str]], int]:
        combined: list[tuple[str, int, str]] = [
            ("dir", i, d.name) for i, d in enumerate(self.dirs)
        ] + [
            ("file", i, f.name) for i, f in enumerate(self.files)
        ]
        total_pages = max(1, math.ceil(len(combined) / max(1, self.page_size)))
        clamped = max(0, min(self.page, total_pages - 1))
        self.page = clamped
        start = clamped * self.page_size
        chunk = combined[start : start + self.page_size]
        page_dirs = [(idx, name) for kind, idx, name in chunk if kind == "dir"]
        page_files = [(idx, name) for kind, idx, name in chunk if kind == "file"]
        return page_dirs, page_files, total_pages
