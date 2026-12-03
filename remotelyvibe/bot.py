from __future__ import annotations

import asyncio
import hmac
import io
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import secrets
import socket
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from telegram import BotCommand, ReplyKeyboardRemove, Update
from telegram.constants import ChatAction
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from remotelyvibe.auth_manager import AuthManager
from remotelyvibe.backends import (
    AIBackend,
    AntigravityCliBackend,
    CodexCliBackend,
    GeminiApiBackend,
    GeminiCliBackend,
    TaskResult,
)
from remotelyvibe.config import PROJECT_ROOT, VALID_BACKENDS, Config, load_config, persist_allowed_user_id
from remotelyvibe.projects import (
    ProjectItem,
    detect_running_projects,
    format_projects_html,
    merge_project_list,
)
from remotelyvibe.quota import fetch_agy_quota, format_quota_html
from remotelyvibe.state import ChatState, StateStore
from remotelyvibe.ui import (
    BTN_ACCOUNT,
    BTN_BACKEND,
    BTN_BROWSE,
    BTN_CANCEL,
    BTN_MENU,
    BTN_NEW,
    BTN_PROJECTS,
    BTN_QUOTA,
    BTN_SCREEN,
    BTN_SHELL,
    BTN_STATUS,
    MODEL_PRESETS,
    QUICK_BUTTONS,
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
    build_projects_keyboard,
    build_quota_keyboard,
    build_reply_keyboard,
    build_result_keyboard,
    build_running_keyboard,
    code,
    h,
    render_markdown_to_html,
    safe_edit_html,
    safe_reply_html,
)
from remotelyvibe.utils import (
    IMAGE_EXTENSIONS,
    chunk_text,
    extract_image_paths_from_text,
    find_new_or_modified_images,
    resolve_path,
    run_shell_command,
    snapshot_images,
    take_screenshot,
    terminate_process_tree,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("remotelyvibe")
activity_logger = logging.getLogger("remotelyvibe.activity")

try:
    _activity_log_path = PROJECT_ROOT / "logs" / "activity.log"
    _activity_log_path.parent.mkdir(parents=True, exist_ok=True)
    if not any(isinstance(hnd, RotatingFileHandler) for hnd in activity_logger.handlers):
        _rfh = RotatingFileHandler(
            _activity_log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        _rfh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        activity_logger.addHandler(_rfh)
except OSError:
    pass

LONG_TEXT_FILE_THRESHOLD = 12000


@dataclass
class PendingInput:
    kind: str
    backend: str = ""
    target_path: Optional[Path] = None


class RemotelyVibeBot:
    """Telegram bot orchestrating local AI CLIs, Gemini API, shell, files, and account switching."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.state_store = StateStore(
            state_dir=config.state_dir,
            default_cwd=config.default_workdir,
            default_backend=config.default_backend,
        )
        self.auth_manager = AuthManager(config)
        self.backends: dict[str, AIBackend] = {
            "antigravity_cli": AntigravityCliBackend(config),
            "gemini_cli": GeminiCliBackend(config),
            "codex_cli": CodexCliBackend(config),
            "gemini_api": GeminiApiBackend(config, self.auth_manager),
        }
        self._chat_locks: dict[int, asyncio.Lock] = {}
        self._running_shell: dict[int, asyncio.subprocess.Process] = {}
        self._running_backend: dict[int, str] = {}

        # UX/UI interactive state per chat
        self._pending_input: dict[int, PendingInput] = {}
        self._browser_sessions: dict[int, BrowserSession] = {}
        self._account_cache: dict[int, list[str]] = {}
        self._bookmark_cache: dict[int, list[str]] = {}
        self._project_cache: dict[int, list[ProjectItem]] = {}
        self._last_prompt: dict[int, str] = {}
        self._reply_kb_enabled: dict[int, bool] = {}

        # One-time deep-link pairing when ALLOWED_TELEGRAM_USER_IDS is empty
        self._pairing_file = config.state_dir / "pairing_token"
        self._pairing_token: Optional[str] = None
        if not self.config.allowed_user_ids:
            if self._pairing_file.is_file():
                existing = self._pairing_file.read_text(encoding="utf-8").strip()
                if existing:
                    self._pairing_token = existing
            if not self._pairing_token:
                self._pairing_token = secrets.token_urlsafe(18)
                self._pairing_file.parent.mkdir(parents=True, exist_ok=True)
                self._pairing_file.write_text(self._pairing_token, encoding="utf-8")
                if os.name != "nt":
                    os.chmod(self._pairing_file, 0o600)
        elif self._pairing_file.is_file():
            try:
                self._pairing_file.unlink()
            except OSError:
                pass

    def _get_lock(self, chat_id: int) -> asyncio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_locks[chat_id] = lock
        return lock

    def _clear_pending_input(self, chat_id: int) -> None:
        self._pending_input.pop(chat_id, None)

    def _log_activity(self, chat_id: Any, user_id: Any, event: str, detail: str = "") -> None:
        compact = " ".join(detail.splitlines()).strip()
        if len(compact) > 160:
            compact = compact[:157] + "..."
        if compact:
            activity_logger.info("[ACTIVITY] chat=%s user=%s event=%s %s", chat_id, user_id, event, compact)
        else:
            activity_logger.info("[ACTIVITY] chat=%s user=%s event=%s", chat_id, user_id, event)

    async def _log_incoming_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = update.effective_chat.id if update.effective_chat else "-"
        user_id = update.effective_user.id if update.effective_user else "-"
        if update.callback_query:
            self._log_activity(chat_id, user_id, "callback", f"data={update.callback_query.data or ''}")
            return
        msg = update.effective_message
        if not msg:
            return
        if msg.photo:
            self._log_activity(chat_id, user_id, "photo_received", f"caption={msg.caption or ''}")
            return
        if msg.document:
            self._log_activity(chat_id, user_id, "doc_received", f"name={msg.document.file_name or ''}")
            return
        text = (msg.text or "").strip()
        if not text:
            return
        lower = text.lower()
        if lower.startswith("/account add") or lower.startswith("/auth_code"):
            cmd = text.split(None, 2)[:2]
            self._log_activity(chat_id, user_id, "command", f"{' '.join(cmd)} [REDACTED]")
            return
        if text.startswith("/"):
            self._log_activity(chat_id, user_id, "command", text)
            return
        if text in QUICK_BUTTONS:
            self._log_activity(chat_id, user_id, "quick_btn", text)
            return
        pending = self._pending_input.get(chat_id) if isinstance(chat_id, int) else None
        if pending and pending.kind in ("account_add_key", "auth_code"):
            self._log_activity(chat_id, user_id, f"pending:{pending.kind}", "[REDACTED]")
            return
        self._log_activity(chat_id, user_id, "text", text)

    def _is_authorized(self, update: Update) -> bool:
        user = update.effective_user
        if user is None:
            return False
        if not self.config.allowed_user_ids:
            return False
        return user.id in self.config.allowed_user_ids

    async def _reject_unauthorized(self, update: Update) -> None:
        user = update.effective_user
        uid = user.id if user else "unknown"
        if not self.config.allowed_user_ids:
            msg = (
                "⚠️ Bot chưa cấu hình <code>ALLOWED_TELEGRAM_USER_IDS</code>.\n"
                f"User ID của bạn là: {code(uid)}\n"
                f"Hãy thêm <code>ALLOWED_TELEGRAM_USER_IDS={h(uid)}</code> vào file <code>.env</code> rồi khởi động lại bot."
            )
        else:
            logger.warning("Blocked unauthorized Telegram access from user_id=%s", uid)
            msg = f"⛔ Không có quyền truy cập (User ID: {code(uid)})."
        if update.effective_message:
            await safe_reply_html(update.effective_message, msg)

    def _ensure_cwd(self, state: ChatState) -> Path:
        p = Path(state.cwd).expanduser()
        if p.is_dir():
            return p
        fallback = self.config.default_workdir if self.config.default_workdir.is_dir() else Path.home()
        state.cwd = str(fallback)
        self.state_store.save()
        return fallback

    def _active_model(self, state: ChatState, backend_name: str) -> str:
        custom = state.models.get(backend_name, "").strip()
        if custom:
            return custom
        if backend_name == "antigravity_cli":
            return self.config.agy_cli_model or "(mặc định)"
        if backend_name == "gemini_api":
            return self.config.gemini_api_model
        if backend_name == "gemini_cli":
            return self.config.gemini_cli_model or "(mặc định)"
        if backend_name == "codex_cli":
            return self.config.codex_cli_model or "(mặc định)"
        return "(mặc định)"

    def _active_account_label(self, state: ChatState, backend_name: str) -> str:
        if backend_name == "antigravity_cli":
            return self.config.agy_cli_model or "(mặc định)"
        if backend_name == "gemini_api":
            label, key = self.auth_manager.get_active_api_key(self.config.gemini_api_key)
            return label if key else "(chưa cấu hình key)"
        return state.active_accounts.get(backend_name, "(tài khoản CLI hiện tại)")

    def _availability_map(self) -> dict[str, bool]:
        return {b: self.backends[b].is_available() for b in VALID_BACKENDS}

    def _dashboard_text(self, chat_id: int) -> str:
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        return (
            "⚙️ <b>Bảng điều khiển RemotelyVibe</b>\n\n"
            f"🖥 Máy: {code(socket.gethostname())}\n"
            f"📂 CWD: {code(cwd)}\n"
            f"🤖 Backend: {code(state.backend)}\n"
            f"🧠 Model: {code(self._active_model(state, state.backend))}\n"
            f"👤 Tài khoản: {code(self._active_account_label(state, state.backend))}"
        )

    def _browser_view(self, chat_id: int, target: Path, page: int = 0) -> tuple[str, Any]:
        session = BrowserSession.load_directory(target, page=page, page_size=6)
        self._browser_sessions[chat_id] = session
        page_dirs, page_files, total_pages = session.page_slice()
        state = self.state_store.get_chat(chat_id)
        is_cwd = str(session.path) == str(Path(state.cwd).resolve())
        cwd_badge = " ✅ <i>(CWD hiện tại)</i>" if is_cwd else ""
        text = (
            f"📂 <b>Trình duyệt thư mục</b>{cwd_badge}\n"
            f"📍 {code(session.path)}\n"
            f"<i>{len(session.dirs)} thư mục • {len(session.files)} file</i>\n"
            "Chạm thư mục để mở, chạm file để tải về, hoặc bấm <b>✅ Chọn làm CWD</b>."
        )
        has_parent = session.path.parent != session.path
        kb = build_browser_keyboard(
            dirs=page_dirs,
            files=page_files,
            page=session.page,
            total_pages=total_pages,
            has_parent=has_parent,
        )
        return text, kb

    def _account_view(self, chat_id: int, delete_mode: bool = False) -> tuple[str, Any]:
        state = self.state_store.get_chat(chat_id)
        backend = state.backend
        if backend == "gemini_api":
            active_name, masked_keys = self.auth_manager.list_api_keys()
            names = list(masked_keys.keys())
            self._account_cache[chat_id] = names
            lines = [
                f"👤 <b>Tài khoản Gemini API</b> (đang dùng: {code(active_name or ('.env' if self.config.gemini_api_key else 'chưa có'))})"
            ]
            if masked_keys:
                for kname, mval in masked_keys.items():
                    mark = " ✅" if kname == active_name else ""
                    lines.append(f"• {code(kname)} ({h(mval)}){mark}")
            else:
                lines.append("<i>Chưa lưu API key nào trong bộ nhớ.</i>")
            kb = build_account_keyboard(
                backend=backend,
                active_name=active_name,
                items=names,
                delete_mode=delete_mode,
            )
            return "\n".join(lines), kb

        profiles = self.auth_manager.list_profiles(backend)
        self._account_cache[chat_id] = profiles
        active_name = state.active_accounts.get(backend, "")
        lines = [
            f"👤 <b>Tài khoản {h(backend)}</b> (đang dùng: {code(active_name or 'tài khoản CLI hiện tại')})"
        ]
        if profiles:
            for pname in profiles:
                mark = " ✅" if pname == active_name else ""
                lines.append(f"• {code(pname)}{mark}")
        else:
            lines.append("<i>Chưa có profile đã lưu. Bấm '💾 Lưu acc hiện tại' để lưu acc đang đăng nhập.</i>")
        kb = build_account_keyboard(
            backend=backend,
            active_name=active_name,
            items=profiles,
            delete_mode=delete_mode,
        )
        return "\n".join(lines), kb

    def _bookmarks_view(self, chat_id: int, delete_mode: bool = False) -> tuple[str, Any]:
        state = self.state_store.get_chat(chat_id)
        names = sorted(state.bookmarks.keys())
        self._bookmark_cache[chat_id] = names
        if names:
            lines = ["📌 <b>Bookmarks thư mục dự án:</b>"]
            for name in names:
                lines.append(f"• {code(name)} → {code(state.bookmarks[name])}")
        else:
            lines = ["📌 <b>Bookmarks</b>\n<i>Chưa có bookmark nào. Bấm nút bên dưới để lưu CWD hiện tại.</i>"]
        return "\n".join(lines), build_bookmarks_keyboard(names, delete_mode=delete_mode)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    async def cmd_myid(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        chat = update.effective_chat
        uid = user.id if user else "unknown"
        cid = chat.id if chat else "unknown"
        if update.effective_message:
            await safe_reply_html(
                update.effective_message,
                f"🪪 Telegram User ID: {code(uid)}\n"
                f"💬 Chat ID: {code(cid)}\n\n"
                f"Thêm vào <code>.env</code>: <code>ALLOWED_TELEGRAM_USER_IDS={h(uid)}</code>",
            )

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            user = update.effective_user
            args = context.args or []
            if (
                user is not None
                and not self.config.allowed_user_ids
                and self._pairing_token
                and args
                and args[0].startswith("pair_")
                and hmac.compare_digest(args[0][5:], self._pairing_token)
            ):
                self._pairing_token = None
                try:
                    self._pairing_file.unlink(missing_ok=True)
                except OSError:
                    pass
                self.config.allowed_user_ids.add(user.id)
                persist_allowed_user_id(self.config.env_file, user.id)
                self._log_activity(
                    update.effective_chat.id if update.effective_chat else "-",
                    user.id,
                    "pair_ok",
                    "saved_to_env",
                )
                if update.effective_message:
                    await safe_reply_html(
                        update.effective_message,
                        f"✅ Đã liên kết tài khoản chủ sở hữu ({code(user.id)}) và lưu vào <code>.env</code>.",
                    )
            else:
                await self._reject_unauthorized(update)
                return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        self._reply_kb_enabled.setdefault(chat_id, True)
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)

        text = (
            "🤖 <b>RemotelyVibe</b> đã sẵn sàng!\n\n"
            "Bạn chỉ cần <b>nhắn việc hoặc gửi ảnh/file</b> ngay tại đây để AI xử lý trực tiếp trên máy.\n\n"
            f"• Backend: {code(state.backend)}\n"
            f"• Model: {code(self._active_model(state, state.backend))}\n"
            f"• Thư mục: {code(cwd)}\n\n"
            "💡 Dùng <b>bàn phím nút nhanh</b> bên dưới hoặc gõ /menu để mở bảng điều khiển."
        )
        if update.effective_message:
            markup = build_reply_keyboard() if self._reply_kb_enabled.get(chat_id, True) else None
            await safe_reply_html(update.effective_message, text, reply_markup=markup)

    async def cmd_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        if update.effective_message:
            await safe_reply_html(
                update.effective_message,
                self._dashboard_text(chat_id),
                reply_markup=build_dashboard_keyboard(),
            )

    async def cmd_kb(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        current = self._reply_kb_enabled.get(chat_id, True)
        new_val = not current
        self._reply_kb_enabled[chat_id] = new_val
        if update.effective_message:
            if new_val:
                await safe_reply_html(
                    update.effective_message,
                    "⌨️ Đã <b>bật</b> bàn phím nút nhanh bên dưới.",
                    reply_markup=build_reply_keyboard(),
                )
            else:
                await safe_reply_html(
                    update.effective_message,
                    "⌨️ Đã <b>ẩn</b> bàn phím nút nhanh. Gõ /kb để bật lại.",
                    reply_markup=ReplyKeyboardRemove(),
                )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        if update.effective_message:
            await self._send_status(update.effective_message, chat_id)

    async def cmd_quota(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        if update.effective_message:
            await self._send_quota(update.effective_message, edit=False)

    async def _send_quota(self, msg: Any, edit: bool = False) -> None:
        loading_text = "⏳ Đang kiểm tra quota tài khoản..."
        target_msg = msg
        if edit:
            await safe_edit_html(msg, loading_text)
        else:
            target_msg = await safe_reply_html(msg, loading_text)
        entries, raw, err = await fetch_agy_quota()
        text = format_quota_html(entries, raw_fallback=raw, error=err)
        await safe_edit_html(target_msg, text, reply_markup=build_quota_keyboard())

    async def cmd_projects(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        if update.effective_message:
            await self._send_projects(update.effective_message, chat_id, edit=False)

    async def _projects_view(self, chat_id: int) -> tuple[str, Any]:
        state = self.state_store.get_chat(chat_id)
        cwd = str(self._ensure_cwd(state))
        running = await detect_running_projects()
        items = merge_project_list(
            running=running,
            bookmarks=state.bookmarks,
            recent_cwds=state.recent_cwds,
            current_cwd=cwd,
        )
        self._project_cache[chat_id] = items
        text = format_projects_html(items, cwd)
        kb = build_projects_keyboard(items, cwd)
        return text, kb

    async def _send_projects(self, msg: Any, chat_id: int, edit: bool = False) -> None:
        text, kb = await self._projects_view(chat_id)
        if edit:
            await safe_edit_html(msg, text, reply_markup=kb)
        else:
            await safe_reply_html(msg, text, reply_markup=kb)

    async def _send_status(self, msg: Any, chat_id: int) -> None:
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        lock = self._get_lock(chat_id)

        avail_lines = []
        for bname in VALID_BACKENDS:
            ok = self.backends[bname].is_available()
            mark = "✅" if ok else "❌"
            active_mark = " <i>(đang chọn)</i>" if state.backend == bname else ""
            avail_lines.append(f"  {mark} {code(bname)}{active_mark}")

        codex_auth = ""
        if self.backends["codex_cli"].is_available():
            codex_auth = await self.auth_manager.get_codex_status()

        text = (
            f"🖥 Máy: {code(socket.gethostname())} ({h(platform.system())} {h(platform.release())})\n"
            f"📂 CWD: {code(cwd)}\n"
            f"🤖 Backend: {code(state.backend)}\n"
            f"🧠 Model: {code(self._active_model(state, state.backend))}\n"
            f"👤 Tài khoản: {code(self._active_account_label(state, state.backend))}\n"
            f"⚙️ Trạng thái: {code('Đang chạy tác vụ' if lock.locked() else 'Rảnh')}\n\n"
            "📦 <b>Backends khả dụng:</b>\n" + "\n".join(avail_lines)
        )
        if codex_auth:
            text += f"\n\n🔐 Codex auth: {code(codex_auth)}"

        await safe_reply_html(msg, text, reply_markup=build_dashboard_keyboard())

    async def cmd_backend(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        state = self.state_store.get_chat(chat_id)
        args = context.args or []
        msg = update.effective_message
        assert msg is not None

        if not args:
            await safe_reply_html(
                msg,
                f"🤖 Backend hiện tại: {code(state.backend)}\nChọn AI bên dưới:",
                reply_markup=build_backend_keyboard(state.backend, self._availability_map()),
            )
            return

        target = args[0].strip().lower()
        if target not in VALID_BACKENDS:
            await safe_reply_html(
                msg,
                f"❌ Backend không hợp lệ. Chọn một trong: {', '.join(code(b) for b in VALID_BACKENDS)}",
            )
            return

        state.backend = target
        self.state_store.save()
        avail = "✅ sẵn sàng" if self.backends[target].is_available() else "⚠️ chưa cấu hình/chưa cài"
        await safe_reply_html(msg, f"✅ Đã chuyển sang {code(target)} ({h(avail)}).")

    async def cmd_model(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        state = self.state_store.get_chat(chat_id)
        args = context.args or []
        msg = update.effective_message
        assert msg is not None

        if not args:
            current = self._active_model(state, state.backend)
            await safe_reply_html(
                msg,
                f"🧠 Model cho {code(state.backend)}: {code(current)}\nChọn nhanh hoặc nhập tên model:",
                reply_markup=build_model_keyboard(state.backend, current),
            )
            return

        val = args[0].strip()
        if val.lower() in ("default", "reset", "none"):
            state.models.pop(state.backend, None)
            self.state_store.save()
            await safe_reply_html(
                msg,
                f"✅ Đã đặt lại model mặc định cho {code(state.backend)}: {code(self._active_model(state, state.backend))}",
            )
            return

        state.models[state.backend] = val
        self.state_store.save()
        await safe_reply_html(msg, f"✅ Đã đổi model {code(state.backend)} → {code(val)}")

    async def cmd_pwd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        await safe_reply_html(update.effective_message, f"📂 {code(cwd)}")

    async def cmd_cd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        msg = update.effective_message
        assert msg is not None

        raw_arg = (msg.text or "").partition(" ")[2].strip()
        target = Path.home() if not raw_arg else resolve_path(raw_arg, cwd)
        if not target.is_dir():
            await safe_reply_html(msg, f"❌ Thư mục không tồn tại: {code(target)}")
            return

        state.codex_has_session = False
        state.agy_has_session = False
        self.state_store.record_cwd(chat_id, str(target))
        await safe_reply_html(msg, f"📂 Đã chuyển CWD → {code(target)}")

    async def cmd_browse(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        msg = update.effective_message
        assert msg is not None

        raw_arg = (msg.text or "").partition(" ")[2].strip()
        target = resolve_path(raw_arg, cwd) if raw_arg else cwd
        if not target.is_dir():
            await safe_reply_html(msg, f"❌ Không phải thư mục: {code(target)}")
            return

        text, kb = self._browser_view(chat_id, target, page=0)
        await safe_reply_html(msg, text, reply_markup=kb)

    async def cmd_bookmark(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        args = context.args or []
        msg = update.effective_message
        assert msg is not None

        if not args or args[0].lower() == "list":
            text, kb = self._bookmarks_view(chat_id)
            await safe_reply_html(msg, text, reply_markup=kb)
            return

        sub = args[0].lower()
        if sub == "add" and len(args) >= 2:
            bname = args[1].strip()
            target = resolve_path(" ".join(args[2:]), cwd) if len(args) > 2 else cwd
            if not target.is_dir():
                await safe_reply_html(msg, f"❌ Không tìm thấy thư mục: {code(target)}")
                return
            state.bookmarks[bname] = str(target)
            self.state_store.save()
            await safe_reply_html(msg, f"✅ Đã lưu bookmark {code(bname)} → {code(target)}")
            return

        if sub in ("go", "use") and len(args) >= 2:
            bname = args[1].strip()
            if bname not in state.bookmarks:
                await safe_reply_html(msg, f"❌ Không có bookmark {code(bname)}.")
                return
            target = Path(state.bookmarks[bname])
            if not target.is_dir():
                await safe_reply_html(msg, f"❌ Thư mục bookmark không còn tồn tại: {code(target)}")
                return
            state.cwd = str(target)
            state.codex_has_session = False
            self.state_store.save()
            await safe_reply_html(msg, f"📂 Đã nhảy tới {code(bname)}: {code(target)}")
            return

        if sub in ("rm", "del", "delete") and len(args) >= 2:
            bname = args[1].strip()
            if state.bookmarks.pop(bname, None) is not None:
                self.state_store.save()
                await safe_reply_html(msg, f"🗑 Đã xóa bookmark {code(bname)}.")
            else:
                await safe_reply_html(msg, f"❌ Không tìm thấy bookmark {code(bname)}.")
            return

        await safe_reply_html(
            msg,
            "Cú pháp:\n"
            "• <code>/bookmark</code> (mở menu nút bấm)\n"
            "• <code>/bookmark add &lt;tên&gt; [path]</code>\n"
            "• <code>/bookmark go &lt;tên&gt;</code>\n"
            "• <code>/bookmark rm &lt;tên&gt;</code>",
        )

    async def _run_shell_text(self, msg: Any, chat_id: int, command: str) -> None:
        lock = self._get_lock(chat_id)
        if lock.locked():
            await safe_reply_html(msg, "⏳ Đang có tác vụ chạy. Bấm <b>🛑 Dừng</b> hoặc gõ /cancel trước.")
            return

        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)

        async with lock:
            status_msg = await safe_reply_html(
                msg,
                f"⏳ Đang chạy shell trong {code(cwd.name)}...",
                reply_markup=build_running_keyboard(),
            )
            before_imgs = snapshot_images(cwd)

            def _on_proc(proc: asyncio.subprocess.Process) -> None:
                self._running_shell[chat_id] = proc

            start = time.monotonic()
            self._log_activity(chat_id, "-", "sh_start", f"cwd={cwd} cmd={command}")
            try:
                rc, output = await run_shell_command(
                    command=command,
                    cwd=cwd,
                    timeout=self.config.task_timeout_seconds,
                    on_proc=_on_proc,
                )
            finally:
                self._running_shell.pop(chat_id, None)

            duration = time.monotonic() - start
            self._log_activity(chat_id, "-", "sh_done", f"exit={rc} dur={duration:.1f}s out_len={len(output)}")
            await safe_edit_html(
                status_msg,
                f"💻 Shell xong (exit={code(rc)}, {duration:.1f}s)",
            )

            await self._deliver_output(
                msg=msg,
                text=output or f"(Không có output, exit={rc})",
                explicit_images=[],
                before_imgs=before_imgs,
                cwd=cwd,
                filename_prefix="shell_output",
                render_html=False,
            )

    async def cmd_sh(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        msg = update.effective_message
        assert msg is not None
        command = (msg.text or "").partition(" ")[2].strip()
        if not command:
            self._pending_input[chat_id] = PendingInput(kind="shell_cmd")
            await safe_reply_html(
                msg,
                "💻 Nhập lệnh shell muốn chạy trong CWD hiện tại:",
                reply_markup=build_cancel_input_keyboard(),
            )
            return
        await self._run_shell_text(msg, chat_id, command)

    async def cmd_get(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        msg = update.effective_message
        assert msg is not None
        raw_path = (msg.text or "").partition(" ")[2].strip()
        if not raw_path:
            await safe_reply_html(msg, "Cú pháp: <code>/get &lt;đường_dẫn_file&gt;</code> hoặc dùng /browse.")
            return

        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        target = resolve_path(raw_path, cwd)
        if not target.is_file():
            await safe_reply_html(msg, f"❌ Không tìm thấy file: {code(target)}")
            return
        await self._send_local_file(msg, target)

    async def cmd_screen(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        if update.effective_message:
            await self._capture_and_send_screen(update.effective_message)

    async def _capture_and_send_screen(self, msg: Any) -> None:
        fd, tmp_name = tempfile.mkstemp(prefix="remotelyvibe_screen_", suffix=".png")
        os.close(fd)
        out_path = Path(tmp_name)
        try:
            await take_screenshot(out_path)
            with out_path.open("rb") as fh:
                await msg.reply_photo(photo=fh, caption=f"🖥 Màn hình {socket.gethostname()}")
        except Exception as exc:
            await safe_reply_html(msg, f"❌ Lỗi chụp màn hình: {h(exc)}")
        finally:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass

    async def cmd_new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        self.state_store.reset_session(chat_id)
        await safe_reply_html(update.effective_message, "🆕 Đã reset phiên hội thoại AI cho cuộc trò chuyện này.")

    async def cmd_cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        cancelled_any = await self._cancel_active(chat_id)
        if cancelled_any:
            await safe_reply_html(update.effective_message, "🛑 Đã dừng tác vụ / thao tác đang chờ.")
        else:
            await safe_reply_html(update.effective_message, "ℹ️ Hiện không có tác vụ nào đang chạy.")

    async def _cancel_active(self, chat_id: int) -> bool:
        cancelled_any = False
        if self._pending_input.pop(chat_id, None) is not None:
            cancelled_any = True
        if await self.auth_manager.cancel_pending_login(chat_id):
            cancelled_any = True
        proc = self._running_shell.get(chat_id)
        if proc:
            await terminate_process_tree(proc)
            cancelled_any = True
        bname = self._running_backend.get(chat_id)
        if bname and await self.backends[bname].cancel(chat_id):
            cancelled_any = True
        return cancelled_any

    async def _run_login_flow(
        self,
        chat_id: int,
        backend_name: str,
        reply_target: Any,
        bot_instance: Any,
    ) -> None:
        if backend_name == "antigravity_cli":
            return self.config.agy_cli_model or "(mặc định)"
        if backend_name == "gemini_api":
            self._pending_input[chat_id] = PendingInput(kind="account_add_key", backend="gemini_api")
            await safe_reply_html(
                reply_target,
                "🔑 <b>Đăng nhập / Đổi tài khoản Gemini API</b>\n\n"
                "1. Bấm nút bên dưới để lấy API Key từ Google AI Studio.\n"
                "2. Dán trực tiếp vào ô chat theo dạng:\n"
                f"   {code('tên_acc AIza...')} (hoặc dán nguyên API key).\n"
                "<i>Tin nhắn chứa key của bạn sẽ được xóa tự động ngay sau khi lưu.</i>",
                reply_markup=build_login_challenge_keyboard(
                    url="https://aistudio.google.com/apikey",
                    needs_code=False,
                ),
            )
            return

        async def _on_complete(success: bool, full_output: str) -> None:
            if self._pending_input.get(chat_id) and self._pending_input[chat_id].kind == "auth_code":
                self._pending_input.pop(chat_id, None)
            icon = "✅" if success else "❌"
            tail = full_output[-1200:] if full_output else "(không có output)"
            msg_text = (
                f"{icon} Đăng nhập {code(backend_name)} "
                f"{'thành công!' if success else 'thất bại / chưa hoàn tất.'}\n\n"
                f"Lưu acc để chuyển nhanh lần sau: {code('/account save <tên>')}\n\n"
                f"<pre><code>{h(tail)}</code></pre>"
            )
            try:
                await bot_instance.send_message(chat_id=chat_id, text=msg_text, parse_mode="HTML")
            except TelegramError:
                await bot_instance.send_message(chat_id=chat_id, text=f"{icon} {backend_name}: {tail}")

        wait_msg = await safe_reply_html(
            reply_target,
            f"⏳ Đang tạo link đăng nhập / đổi tài khoản cho {code(backend_name)}...",
        )
        try:
            if backend_name == "codex_cli":
                challenge = await self.auth_manager.start_codex_login(
                    chat_id=chat_id,
                    switch_account=True,
                    on_complete=_on_complete,
                )
            elif backend_name == "gemini_cli":
                challenge = await self.auth_manager.start_gemini_cli_login(
                    chat_id=chat_id,
                    switch_account=True,
                    on_complete=_on_complete,
                )
            else:
                await safe_edit_html(wait_msg, f"❌ Backend {code(backend_name)} không hỗ trợ /login.")
                return
        except Exception as exc:
            await safe_edit_html(wait_msg, f"❌ Lỗi khởi tạo đăng nhập {code(backend_name)}: {h(exc)}")
            return

        if challenge.backend == "codex_cli":
            lines = ["🔐 <b>Đăng nhập / Đổi tài khoản Codex CLI</b>\n"]
            if challenge.url:
                lines.append(f"🔗 Link: {h(challenge.url)}")
            if challenge.code:
                lines.append(f"🔢 Mã Device Code (chạm để copy): {code(challenge.code)}")
            if not challenge.url and not challenge.code:
                lines.append(f"<pre><code>{h(challenge.raw_output or '(chưa có output)')}</code></pre>")
            lines.append("\n<i>Sau khi xác nhận xong trên trình duyệt, bot sẽ tự báo kết quả.</i>")
            body = "\n".join(lines)
        else:
            self._pending_input[chat_id] = PendingInput(kind="auth_code", backend="gemini_cli")
            lines = ["🔐 <b>Đăng nhập / Đổi tài khoản Gemini CLI</b>\n"]
            if challenge.url:
                lines.append("1. Bấm nút <b>🌐 Mở trang đăng nhập</b> bên dưới và đăng nhập Google.")
                lines.append(
                    "2. Nếu thấy mã Code hoặc trình duyệt chuyển sang <code>http://localhost:...</code> "
                    "báo không kết nối được, <b>copy và dán thẳng vào ô chat này</b> (không cần gõ lệnh)."
                )
            else:
                lines.append(f"<pre><code>{h(challenge.raw_output or '(chưa có output)')}</code></pre>")
                lines.append("Dán mã hoặc URL callback trực tiếp vào ô chat.")
            body = "\n".join(lines)

        kb = build_login_challenge_keyboard(challenge.url, challenge.needs_code_submission)
        await safe_edit_html(wait_msg, body, reply_markup=kb)

    async def cmd_login(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        msg = update.effective_message
        assert msg is not None
        args = context.args or []
        if not args:
            await safe_reply_html(
                msg,
                "🔐 Chọn công cụ bạn muốn lấy link đăng nhập / đổi tài khoản:",
                reply_markup=build_login_keyboard(),
            )
            return

        target = args[0].strip().lower()
        if target not in VALID_BACKENDS:
            await safe_reply_html(msg, f"❌ Chọn một trong: {', '.join(code(b) for b in VALID_BACKENDS)}")
            return
        await self._run_login_flow(chat_id, target, msg, context.bot)

    async def cmd_auth_code(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        msg = update.effective_message
        assert msg is not None
        raw = (msg.text or "").partition(" ")[2].strip()
        if not raw:
            await safe_reply_html(
                msg,
                "Cú pháp: <code>/auth_code &lt;MÃ_CODE_HOẶC_URL_LOCALHOST&gt;</code>",
            )
            return
        await self._submit_auth_code_text(msg, chat_id, raw)

    async def _submit_auth_code_text(self, msg: Any, chat_id: int, raw: str) -> None:
        try:
            ok, feedback = await self.auth_manager.submit_auth_code(chat_id, raw)
            if ok and self._pending_input.get(chat_id) and self._pending_input[chat_id].kind == "auth_code":
                self._pending_input.pop(chat_id, None)
            icon = "✅" if ok else "⚠️"
            await safe_reply_html(msg, f"{icon} {h(feedback)}")
        except Exception as exc:
            await safe_reply_html(msg, f"❌ Lỗi xử lý mã đăng nhập: {h(exc)}")

    async def cmd_account(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        self._clear_pending_input(chat_id)
        msg = update.effective_message
        assert msg is not None
        state = self.state_store.get_chat(chat_id)
        backend = state.backend
        args = context.args or []

        if not args or args[0].lower() == "list":
            text, kb = self._account_view(chat_id)
            await safe_reply_html(msg, text, reply_markup=kb)
            return

        sub = args[0].lower()
        if sub == "add" and len(args) >= 3:
            name = args[1]
            key = " ".join(args[2:]).strip()
            try:
                await msg.delete()
            except TelegramError:
                pass
            try:
                self.auth_manager.add_api_key(name, key)
                state.active_accounts["gemini_api"] = name
                state.gemini_api_interaction_id = None
                self.state_store.save()
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=f"✅ Đã lưu và chuyển sang Gemini API key {code(name)} (đã xóa tin nhắn chứa key).",
                    parse_mode="HTML",
                )
            except Exception as exc:
                await context.bot.send_message(chat_id=chat_id, text=f"❌ Lỗi: {exc}")
            return

        if sub == "save" and len(args) >= 2:
            name = args[1]
            if backend == "gemini_api":
                await safe_reply_html(msg, "Với <code>gemini_api</code>, hãy dùng <code>/account add &lt;tên&gt; &lt;api_key&gt;</code>.")
                return
            try:
                dest = self.auth_manager.save_profile(backend, name)
                state.active_accounts[backend] = name
                self.state_store.save()
                await safe_reply_html(msg, f"✅ Đã lưu profile {code(name)} cho {code(backend)} ({code(dest)}).")
            except Exception as exc:
                await safe_reply_html(msg, f"❌ Không lưu được profile: {h(exc)}")
            return

        if sub in ("switch", "use") and len(args) >= 2:
            name = args[1]
            try:
                if backend == "gemini_api":
                    self.auth_manager.switch_api_key(name)
                    state.gemini_api_interaction_id = None
                else:
                    self.auth_manager.switch_profile(backend, name)
                    if backend == "codex_cli":
                        state.codex_has_session = False
                state.active_accounts[backend] = name
                self.state_store.save()
                await safe_reply_html(msg, f"✅ Đã chuyển tài khoản {code(backend)} → {code(name)}.")
            except Exception as exc:
                await safe_reply_html(msg, f"❌ Lỗi đổi tài khoản: {h(exc)}")
            return

        if sub in ("rm", "del", "delete") and len(args) >= 2:
            name = args[1]
            try:
                if backend == "gemini_api":
                    ok = self.auth_manager.delete_api_key(name)
                else:
                    ok = self.auth_manager.delete_profile(backend, name)
                if ok:
                    await safe_reply_html(msg, f"🗑 Đã xóa tài khoản {code(name)} khỏi {code(backend)}.")
                else:
                    await safe_reply_html(msg, f"❌ Không tìm thấy {code(name)} trong {code(backend)}.")
            except Exception as exc:
                await safe_reply_html(msg, f"❌ Lỗi: {h(exc)}")
            return

        await safe_reply_html(
            msg,
            "Cú pháp <code>/account</code>:\n"
            "• <code>/account</code> (mở menu nút bấm)\n"
            "• <code>/account add &lt;tên&gt; &lt;api_key&gt;</code>\n"
            "• <code>/account save &lt;tên&gt;</code>\n"
            "• <code>/account switch &lt;tên&gt;</code>\n"
            "• <code>/account rm &lt;tên&gt;</code>",
        )

    # ------------------------------------------------------------------
    # Inline button callbacks
    # ------------------------------------------------------------------
    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            if update.callback_query:
                await update.callback_query.answer("Không có quyền truy cập.", show_alert=True)
            return

        query = update.callback_query
        if not query or not query.data:
            return
        await query.answer()

        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        state = self.state_store.get_chat(chat_id)
        data = query.data
        qmsg = query.message

        if data == "noop":
            return

        if data == "input:cancel":
            self._clear_pending_input(chat_id)
            if qmsg:
                await safe_edit_html(qmsg, "❌ Đã hủy thao tác nhập.")
            return

        if data == "menu:home":
            if qmsg:
                await safe_edit_html(qmsg, self._dashboard_text(chat_id), reply_markup=build_dashboard_keyboard())
            return

        if data == "menu:backend":
            if qmsg:
                await safe_edit_html(
                    qmsg,
                    f"🤖 Backend hiện tại: {code(state.backend)}\nChọn AI bên dưới:",
                    reply_markup=build_backend_keyboard(state.backend, self._availability_map()),
                )
            return

        if data == "menu:model":
            if qmsg:
                current = self._active_model(state, state.backend)
                await safe_edit_html(
                    qmsg,
                    f"🧠 Model cho {code(state.backend)}: {code(current)}",
                    reply_markup=build_model_keyboard(state.backend, current),
                )
            return

        if data == "menu:login":
            if qmsg:
                await safe_edit_html(
                    qmsg,
                    "🔐 Chọn công cụ để gửi link đăng nhập / đổi tài khoản:",
                    reply_markup=build_login_keyboard(),
                )
            return

        if data == "menu:account":
            if qmsg:
                text, kb = self._account_view(chat_id)
                await safe_edit_html(qmsg, text, reply_markup=kb)
            return

        if data == "menu:bookmarks":
            if qmsg:
                text, kb = self._bookmarks_view(chat_id)
                await safe_edit_html(qmsg, text, reply_markup=kb)
            return

        if data in ("quick:quota", "quota:refresh"):
            if qmsg:
                await self._send_quota(qmsg, edit=True)
            return

        if data in ("menu:projects", "proj:refresh"):
            if qmsg:
                await self._send_projects(qmsg, chat_id, edit=True)
            return

        if data == "proj:pin":
            cwd = self._ensure_cwd(state)
            bm_name = cwd.name or "project"
            state.bookmarks[bm_name] = str(cwd)
            self.state_store.record_cwd(chat_id, str(cwd))
            if qmsg:
                await self._send_projects(qmsg, chat_id, edit=True)
            return

        if data.startswith("proj:sw:"):
            try:
                idx = int(data.split(":", 2)[2])
            except ValueError:
                return
            items = self._project_cache.get(chat_id, [])
            if 0 <= idx < len(items):
                chosen = items[idx]
                if Path(chosen.path).is_dir():
                    state.codex_has_session = False
                    state.agy_has_session = False
                    self.state_store.record_cwd(chat_id, chosen.path)
                    if qmsg:
                        await self._send_projects(qmsg, chat_id, edit=True)
                elif qmsg:
                    await safe_edit_html(qmsg, f"❌ Thư mục không còn tồn tại: {code(chosen.path)}")
            return

        if data.startswith("quick:"):
            action = data.split(":", 1)[1]
            if not qmsg:
                return
            if action == "status":
                await self._send_status(qmsg, chat_id)
            elif action == "browse":
                cwd = self._ensure_cwd(state)
                text, kb = self._browser_view(chat_id, cwd, page=0)
                await safe_reply_html(qmsg, text, reply_markup=kb)
            elif action == "screen":
                await self._capture_and_send_screen(qmsg)
            elif action == "shell":
                self._pending_input[chat_id] = PendingInput(kind="shell_cmd")
                await safe_reply_html(
                    qmsg,
                    "💻 Nhập lệnh shell muốn chạy trong CWD hiện tại:",
                    reply_markup=build_cancel_input_keyboard(),
                )
            elif action == "new":
                self.state_store.reset_session(chat_id)
                await safe_reply_html(qmsg, "🆕 Đã reset phiên hội thoại AI.")
            return

        if data.startswith("backend:"):
            target = data.split(":", 1)[1]
            if target in VALID_BACKENDS:
                state.backend = target
                self.state_store.save()
                avail = "✅ sẵn sàng" if self.backends[target].is_available() else "⚠️ chưa cấu hình/chưa cài"
                if qmsg:
                    await safe_edit_html(
                        qmsg,
                        f"✅ Đã chuyển sang {code(target)} ({h(avail)}).",
                        reply_markup=build_backend_keyboard(state.backend, self._availability_map()),
                    )
            return

        if data.startswith("mdl:"):
            sub = data.split(":", 1)[1]
            if sub == "custom":
                self._pending_input[chat_id] = PendingInput(kind="model_custom", backend=state.backend)
                if qmsg:
                    await safe_reply_html(
                        qmsg,
                        f"✏️ Nhập tên model cho {code(state.backend)} (hoặc gõ {code('default')}):",
                        reply_markup=build_cancel_input_keyboard(),
                    )
                return
            if sub.startswith("idx:"):
                try:
                    idx = int(sub.split(":", 1)[1])
                    presets = MODEL_PRESETS.get(state.backend, [])
                    model_id, _ = presets[idx]
                except (ValueError, IndexError):
                    return
                if model_id == "default":
                    state.models.pop(state.backend, None)
                else:
                    state.models[state.backend] = model_id
                self.state_store.save()
                current = self._active_model(state, state.backend)
                if qmsg:
                    await safe_edit_html(
                        qmsg,
                        f"✅ Model cho {code(state.backend)}: {code(current)}",
                        reply_markup=build_model_keyboard(state.backend, current),
                    )
            return

        if data.startswith("login:"):
            target = data.split(":", 1)[1]
            if target == "cancel":
                self._clear_pending_input(chat_id)
                await self.auth_manager.cancel_pending_login(chat_id)
                if qmsg:
                    await safe_edit_html(qmsg, "❌ Đã hủy phiên đăng nhập.")
                return
            if target in VALID_BACKENDS and qmsg:
                await self._run_login_flow(chat_id, target, qmsg, context.bot)
            return

        if data.startswith("acc:"):
            parts = data.split(":")
            action = parts[1] if len(parts) > 1 else ""
            if action == "delmode" and qmsg:
                text, kb = self._account_view(chat_id, delete_mode=True)
                await safe_edit_html(qmsg, text, reply_markup=kb)
                return
            if action == "save" and qmsg:
                if state.backend == "gemini_api":
                    self._pending_input[chat_id] = PendingInput(kind="account_add_key", backend="gemini_api")
                    await safe_reply_html(
                        qmsg,
                        f"🔑 Dán API key vào ô chat ({code('tên_acc AIza...')}):",
                        reply_markup=build_cancel_input_keyboard(),
                    )
                else:
                    self._pending_input[chat_id] = PendingInput(kind="account_save_name", backend=state.backend)
                    await safe_reply_html(
                        qmsg,
                        f"💾 Nhập tên để lưu tài khoản {code(state.backend)} đang đăng nhập (vd: {code('work')}):",
                        reply_markup=build_cancel_input_keyboard(),
                    )
                return
            if action == "add" and qmsg:
                self._pending_input[chat_id] = PendingInput(kind="account_add_key", backend="gemini_api")
                await safe_reply_html(
                    qmsg,
                    f"🔑 Dán vào ô chat dạng {code('tên_acc AIza...')} (hoặc dán mỗi key).\n"
                    "<i>Tin nhắn chứa key sẽ được xóa tự động.</i>",
                    reply_markup=build_cancel_input_keyboard(),
                )
                return
            if action in ("sw", "rm") and len(parts) == 3:
                try:
                    idx = int(parts[2])
                    names = self._account_cache.get(chat_id, [])
                    name = names[idx]
                except (ValueError, IndexError):
                    return
                if action == "sw":
                    try:
                        if state.backend == "gemini_api":
                            self.auth_manager.switch_api_key(name)
                            state.gemini_api_interaction_id = None
                        else:
                            self.auth_manager.switch_profile(state.backend, name)
                            if state.backend == "codex_cli":
                                state.codex_has_session = False
                        state.active_accounts[state.backend] = name
                        self.state_store.save()
                    except Exception as exc:
                        if qmsg:
                            await safe_reply_html(qmsg, f"❌ Lỗi đổi tài khoản: {h(exc)}")
                        return
                    if qmsg:
                        text, kb = self._account_view(chat_id)
                        await safe_edit_html(qmsg, text, reply_markup=kb)
                else:
                    if state.backend == "gemini_api":
                        self.auth_manager.delete_api_key(name)
                    else:
                        self.auth_manager.delete_profile(state.backend, name)
                    if qmsg:
                        text, kb = self._account_view(chat_id)
                        await safe_edit_html(qmsg, text, reply_markup=kb)
            return

        if data.startswith("bm:"):
            parts = data.split(":")
            action = parts[1] if len(parts) > 1 else ""
            if action == "delmode" and qmsg:
                text, kb = self._bookmarks_view(chat_id, delete_mode=True)
                await safe_edit_html(qmsg, text, reply_markup=kb)
                return
            if action == "add_cwd" and qmsg:
                cwd = self._ensure_cwd(state)
                self._pending_input[chat_id] = PendingInput(kind="bookmark_add_name", target_path=cwd)
                await safe_reply_html(
                    qmsg,
                    f"📌 Nhập tên bookmark cho {code(cwd)}:",
                    reply_markup=build_cancel_input_keyboard(),
                )
                return
            if action in ("go", "rm") and len(parts) == 3:
                try:
                    idx = int(parts[2])
                    names = self._bookmark_cache.get(chat_id, [])
                    bname = names[idx]
                except (ValueError, IndexError):
                    return
                if action == "go":
                    target = Path(state.bookmarks.get(bname, ""))
                    if not target.is_dir():
                        if qmsg:
                            await safe_reply_html(qmsg, f"❌ Thư mục bookmark không còn tồn tại: {code(target)}")
                        return
                    state.codex_has_session = False
                    state.agy_has_session = False
                    self.state_store.record_cwd(chat_id, str(target))
                    if qmsg:
                        text, kb = self._browser_view(chat_id, target, page=0)
                        await safe_edit_html(qmsg, text, reply_markup=kb)
                else:
                    state.bookmarks.pop(bname, None)
                    self.state_store.save()
                    if qmsg:
                        text, kb = self._bookmarks_view(chat_id)
                        await safe_edit_html(qmsg, text, reply_markup=kb)
            return

        if data.startswith("fs:"):
            parts = data.split(":")
            action = parts[1] if len(parts) > 1 else ""
            session = self._browser_sessions.get(chat_id) or BrowserSession.load_directory(self._ensure_cwd(state))
            if action == "close" and qmsg:
                await safe_edit_html(qmsg, f"📂 Đã đóng trình duyệt thư mục. CWD: {code(state.cwd)}")
                return
            if action == "up" and qmsg:
                text, kb = self._browser_view(chat_id, session.path.parent, page=0)
                await safe_edit_html(qmsg, text, reply_markup=kb)
                return
            if action == "home" and qmsg:
                text, kb = self._browser_view(chat_id, Path.home(), page=0)
                await safe_edit_html(qmsg, text, reply_markup=kb)
                return
            if action == "cwd" and qmsg:
                state.codex_has_session = False
                state.agy_has_session = False
                self.state_store.record_cwd(chat_id, str(session.path))
                text, kb = self._browser_view(chat_id, session.path, page=session.page)
                await safe_edit_html(qmsg, text, reply_markup=kb)
                return
            if action == "bm" and qmsg:
                self._pending_input[chat_id] = PendingInput(kind="bookmark_add_name", target_path=session.path)
                await safe_reply_html(
                    qmsg,
                    f"⭐ Nhập tên bookmark cho {code(session.path)}:",
                    reply_markup=build_cancel_input_keyboard(),
                )
                return
            if action == "page" and len(parts) == 3 and qmsg:
                try:
                    new_page = int(parts[2])
                except ValueError:
                    return
                text, kb = self._browser_view(chat_id, session.path, page=new_page)
                await safe_edit_html(qmsg, text, reply_markup=kb)
                return
            if action == "dir" and len(parts) == 3 and qmsg:
                try:
                    idx = int(parts[2])
                    target_dir = session.dirs[idx]
                except (ValueError, IndexError):
                    return
                if target_dir.is_dir():
                    text, kb = self._browser_view(chat_id, target_dir, page=0)
                    await safe_edit_html(qmsg, text, reply_markup=kb)
                return
            if action == "file" and len(parts) == 3 and qmsg:
                try:
                    idx = int(parts[2])
                    target_file = session.files[idx]
                except (ValueError, IndexError):
                    return
                if target_file.is_file():
                    await self._send_local_file(qmsg, target_file)
                return

        if data == "task:cancel":
            cancelled = await self._cancel_active(chat_id)
            if qmsg:
                await safe_reply_html(
                    qmsg,
                    "🛑 Đã gửi tín hiệu dừng tác vụ." if cancelled else "ℹ️ Tác vụ đã kết thúc.",
                )
            return

        if data == "task:retry":
            last = self._last_prompt.get(chat_id)
            if not last:
                if qmsg:
                    await safe_reply_html(qmsg, "ℹ️ Chưa có yêu cầu trước đó để chạy lại.")
                return
            if qmsg:
                await self._dispatch_ai_task_from_message(chat_id, qmsg, context, prompt=last, image_paths=[])
            return

    # ------------------------------------------------------------------
    # Message / Media dispatch + Quick Buttons + Pending Input
    # ------------------------------------------------------------------
    async def _handle_quick_button(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        text: str,
    ) -> bool:
        if text not in QUICK_BUTTONS:
            return False
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        msg = update.effective_message
        assert msg is not None
        self._clear_pending_input(chat_id)
        state = self.state_store.get_chat(chat_id)

        if text == BTN_STATUS:
            await self._send_status(msg, chat_id)
        elif text == BTN_PROJECTS:
            await self._send_projects(msg, chat_id, edit=False)
        elif text == BTN_QUOTA:
            await self._send_quota(msg, edit=False)
        elif text == BTN_BROWSE:
            cwd = self._ensure_cwd(state)
            view_text, kb = self._browser_view(chat_id, cwd, page=0)
            await safe_reply_html(msg, view_text, reply_markup=kb)
        elif text == BTN_BACKEND:
            await safe_reply_html(
                msg,
                f"🤖 Backend hiện tại: {code(state.backend)}\nChọn AI bên dưới:",
                reply_markup=build_backend_keyboard(state.backend, self._availability_map()),
            )
        elif text == BTN_ACCOUNT:
            view_text, kb = self._account_view(chat_id)
            await safe_reply_html(msg, view_text, reply_markup=kb)
        elif text == BTN_SCREEN:
            await self._capture_and_send_screen(msg)
        elif text == BTN_SHELL:
            self._pending_input[chat_id] = PendingInput(kind="shell_cmd")
            await safe_reply_html(
                msg,
                "💻 Nhập lệnh shell muốn chạy trong CWD hiện tại:",
                reply_markup=build_cancel_input_keyboard(),
            )
        elif text == BTN_NEW:
            self.state_store.reset_session(chat_id)
            await safe_reply_html(msg, "🆕 Đã reset phiên hội thoại AI.")
        elif text == BTN_CANCEL:
            cancelled = await self._cancel_active(chat_id)
            await safe_reply_html(
                msg,
                "🛑 Đã dừng tác vụ / thao tác đang chờ." if cancelled else "ℹ️ Hiện không có tác vụ nào đang chạy.",
            )
        elif text == BTN_MENU:
            await safe_reply_html(
                msg,
                self._dashboard_text(chat_id),
                reply_markup=build_dashboard_keyboard(),
            )
        return True

    async def _handle_pending_input(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        pending: PendingInput,
        text: str,
    ) -> None:
        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        msg = update.effective_message
        assert msg is not None
        state = self.state_store.get_chat(chat_id)

        if pending.kind == "auth_code":
            await self._submit_auth_code_text(msg, chat_id, text)
            return

        if pending.kind == "account_save_name":
            self._pending_input.pop(chat_id, None)
            target_backend = pending.backend or state.backend
            name = text.strip()
            try:
                dest = self.auth_manager.save_profile(target_backend, name)
                state.active_accounts[target_backend] = name
                self.state_store.save()
                await safe_reply_html(msg, f"✅ Đã lưu tài khoản {code(name)} cho {code(target_backend)} ({code(dest)}).")
            except Exception as exc:
                await safe_reply_html(msg, f"❌ Không lưu được tài khoản: {h(exc)}")
            return

        if pending.kind == "account_add_key":
            self._pending_input.pop(chat_id, None)
            parts = text.strip().split(None, 1)
            if len(parts) == 2:
                name, key = parts[0].strip(), parts[1].strip()
            else:
                _, existing = self.auth_manager.list_api_keys()
                name = f"key_{len(existing) + 1}"
                key = parts[0].strip()
            try:
                await msg.delete()
            except TelegramError:
                pass
            try:
                self.auth_manager.add_api_key(name, key)
                state.active_accounts["gemini_api"] = name
                state.gemini_api_interaction_id = None
                self.state_store.save()
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=f"✅ Đã lưu và kích hoạt Gemini API key {code(name)} (đã xóa tin nhắn chứa key).",
                    parse_mode="HTML",
                )
            except Exception as exc:
                await context.bot.send_message(chat_id=chat_id, text=f"❌ Lỗi lưu API key: {exc}")
            return

        if pending.kind == "model_custom":
            self._pending_input.pop(chat_id, None)
            target_backend = pending.backend or state.backend
            val = text.strip()
            if val.lower() in ("default", "reset", "none"):
                state.models.pop(target_backend, None)
            else:
                state.models[target_backend] = val
            self.state_store.save()
            await safe_reply_html(
                msg,
                f"✅ Model cho {code(target_backend)} → {code(self._active_model(state, target_backend))}",
            )
            return

        if pending.kind == "bookmark_add_name":
            self._pending_input.pop(chat_id, None)
            name = text.strip()
            target = pending.target_path or self._ensure_cwd(state)
            state.bookmarks[name] = str(target)
            self.state_store.save()
            await safe_reply_html(msg, f"✅ Đã lưu bookmark {code(name)} → {code(target)}")
            return

        if pending.kind == "shell_cmd":
            self._pending_input.pop(chat_id, None)
            await self._run_shell_text(msg, chat_id, text.strip())
            return

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        msg = update.effective_message
        if not msg or not msg.text:
            return
        text = msg.text.strip()
        if await self._handle_quick_button(update, context, text):
            return

        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        pending = self._pending_input.get(chat_id)
        if pending is not None:
            await self._handle_pending_input(update, context, pending, text)
            return

        await self._dispatch_ai_task_from_message(chat_id, msg, context, prompt=text, image_paths=[])

    async def handle_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        msg = update.effective_message
        if not msg or not msg.photo:
            return

        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        inbox = cwd / ".remotelyvibe_inbox"
        inbox.mkdir(parents=True, exist_ok=True)

        largest = msg.photo[-1]
        tg_file = await context.bot.get_file(largest.file_id)
        local_path = inbox / f"photo_{largest.file_unique_id}.jpg"
        await tg_file.download_to_drive(custom_path=str(local_path))

        caption = (msg.caption or "").strip() or "Hãy phân tích hình ảnh đính kèm và hỗ trợ yêu cầu của tôi."
        await self._dispatch_ai_task_from_message(chat_id, msg, context, prompt=caption, image_paths=[local_path])

    async def handle_document(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject_unauthorized(update)
            return
        msg = update.effective_message
        if not msg or not msg.document:
            return

        chat_id = update.effective_chat.id  # type: ignore[union-attr]
        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        inbox = cwd / ".remotelyvibe_inbox"
        inbox.mkdir(parents=True, exist_ok=True)

        doc = msg.document
        safe_name = Path(doc.file_name or f"file_{doc.file_unique_id}").name
        local_path = inbox / safe_name
        tg_file = await context.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(custom_path=str(local_path))

        caption = (msg.caption or "").strip()
        if local_path.suffix.lower() in IMAGE_EXTENSIONS:
            prompt = caption or "Hãy xem và phân tích hình ảnh đính kèm."
            await self._dispatch_ai_task_from_message(chat_id, msg, context, prompt=prompt, image_paths=[local_path])
        else:
            prompt = (
                f"Người dùng đã gửi file vào máy tại đường dẫn: `{local_path}`.\n"
                + (caption or "Hãy kiểm tra nội dung file này và tóm tắt / xử lý phù hợp.")
            )
            await self._dispatch_ai_task_from_message(chat_id, msg, context, prompt=prompt, image_paths=[])

    async def _dispatch_ai_task_from_message(
        self,
        chat_id: int,
        msg: Any,
        context: ContextTypes.DEFAULT_TYPE,
        prompt: str,
        image_paths: list[Path],
    ) -> None:
        lock = self._get_lock(chat_id)
        if lock.locked():
            await safe_reply_html(msg, "⏳ AI đang xử lý tác vụ trước đó. Bấm <b>🛑 Dừng</b> hoặc gõ /cancel.")
            return

        state = self.state_store.get_chat(chat_id)
        cwd = self._ensure_cwd(state)
        backend_name = state.backend
        backend = self.backends.get(backend_name)
        if not backend:
            await safe_reply_html(msg, f"❌ Backend không tồn tại: {code(backend_name)}")
            return

        if not backend.is_available():
            await safe_reply_html(
                msg,
                f"⚠️ Backend {code(backend_name)} chưa sẵn sàng trên máy.\n"
                "Hãy chọn AI khác hoặc đăng nhập ngay bên dưới:",
                reply_markup=build_backend_keyboard(state.backend, self._availability_map()),
            )
            return

        self._last_prompt[chat_id] = prompt

        async with lock:
            status_msg = await safe_reply_html(
                msg,
                f"⏳ Đang chạy {code(backend_name)} trong {code(cwd.name)}...",
                reply_markup=build_running_keyboard(),
            )
            before_imgs = snapshot_images(cwd)
            latest_note = f"Đang chạy {backend_name}"
            done_event = asyncio.Event()
            start_t = time.monotonic()

            async def _on_status(text: str) -> None:
                nonlocal latest_note
                latest_note = text

            async def _progress_loop() -> None:
                last_sent = ""
                while not done_event.is_set():
                    try:
                        await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
                    except TelegramError:
                        pass
                    elapsed = int(time.monotonic() - start_t)
                    if elapsed >= 6:
                        candidate = f"⏳ {h(latest_note)} ({elapsed}s)..."
                        if candidate != last_sent:
                            await safe_edit_html(status_msg, candidate, reply_markup=build_running_keyboard())
                            last_sent = candidate
                    try:
                        await asyncio.wait_for(done_event.wait(), timeout=5.0)
                    except asyncio.TimeoutError:
                        continue

            progress_task = asyncio.create_task(_progress_loop())
            self._running_backend[chat_id] = backend_name
            self._log_activity(
                chat_id,
                "-",
                "ai_start",
                f"backend={backend_name} model={self._active_model(state, backend_name)} cwd={cwd} prompt={prompt}",
            )
            try:
                result: TaskResult = await backend.run(
                    chat_id=chat_id,
                    prompt=prompt,
                    cwd=cwd,
                    model=state.models.get(backend_name, ""),
                    image_paths=image_paths,
                    chat_state=state,
                    timeout=self.config.task_timeout_seconds,
                    on_status=_on_status,
                )
            except Exception as exc:
                logger.exception("Error running backend %s", backend_name)
                result = TaskResult(
                    text=f"❌ Lỗi khi chạy `{backend_name}`: {exc}",
                    exit_code=1,
                    backend=backend_name,
                    model=self._active_model(state, backend_name),
                    duration_sec=time.monotonic() - start_t,
                )
            finally:
                self._running_backend.pop(chat_id, None)
                done_event.set()
                try:
                    await progress_task
                except Exception:
                    pass
                self.state_store.save()

            badge = "✅" if result.exit_code == 0 else ("🛑" if result.exit_code == -2 else "⚠️")
            self._log_activity(
                chat_id,
                "-",
                "ai_done",
                f"backend={result.backend} exit={result.exit_code} dur={result.duration_sec:.1f}s out_len={len(result.text)} images={len(result.images)}",
            )
            await safe_edit_html(
                status_msg,
                f"{badge} {code(result.backend)} ({code(result.model)}) • {result.duration_sec:.1f}s",
                reply_markup=build_result_keyboard(),
            )

            await self._deliver_output(
                msg=msg,
                text=result.text,
                explicit_images=result.images,
                before_imgs=before_imgs,
                cwd=cwd,
                filename_prefix=f"output_{result.backend}",
                render_html=True,
            )

    # ------------------------------------------------------------------
    # Output & Media delivery
    # ------------------------------------------------------------------
    async def _send_local_file(self, msg: Any, path: Path) -> None:
        size = path.stat().st_size
        if path.suffix.lower() in IMAGE_EXTENSIONS and size <= 10 * 1024 * 1024:
            try:
                with path.open("rb") as fh:
                    await msg.reply_photo(photo=fh, caption=path.name)
                return
            except TelegramError:
                pass
        with path.open("rb") as fh:
            await msg.reply_document(document=fh, filename=path.name)

    async def _deliver_output(
        self,
        msg: Any,
        text: str,
        explicit_images: list[Path],
        before_imgs: dict[Path, float],
        cwd: Path,
        filename_prefix: str,
        render_html: bool = True,
    ) -> None:
        cleaned = text.strip() or "(Không có nội dung trả về.)"
        if len(cleaned) > LONG_TEXT_FILE_THRESHOLD:
            preview = cleaned[-3000:]
            await safe_reply_html(
                msg,
                f"📄 Output dài ({len(cleaned)} ký tự). Phần cuối:\n\n<pre><code>{h(preview)}</code></pre>",
            )
            bio = io.BytesIO(cleaned.encode("utf-8"))
            bio.name = f"{filename_prefix}.txt"
            await msg.reply_document(document=bio, filename=bio.name)
        else:
            for chunk in chunk_text(cleaned, 3400):
                if render_html:
                    await safe_reply_html(msg, render_markdown_to_html(chunk))
                else:
                    await msg.reply_text(chunk)

        mentioned_images = extract_image_paths_from_text(cleaned, cwd)
        new_images = find_new_or_modified_images(
            before=before_imgs,
            directory=cwd,
            limit=self.config.max_auto_images,
        )

        ordered_images: list[Path] = []
        seen: set[Path] = set()
        for img in [*explicit_images, *mentioned_images, *new_images]:
            resolved = img.resolve()
            if resolved.is_file() and resolved not in seen:
                seen.add(resolved)
                ordered_images.append(resolved)

        cap = max(len(explicit_images), self.config.max_auto_images)
        for img_path in ordered_images[:cap]:
            try:
                await self._send_local_file(msg, img_path)
            except Exception as exc:
                logger.warning("Failed to send image %s: %s", img_path, exc)

    # ------------------------------------------------------------------
    # Application lifecycle & native Telegram commands
    # ------------------------------------------------------------------
    async def _post_init(self, app: Application) -> None:
        commands = [
            BotCommand("menu", "Bảng điều khiển nhanh"),
            BotCommand("projects", "Chuyển nhanh giữa các dự án đang chạy"),
            BotCommand("quota", "Xem quota tài khoản Antigravity"),
            BotCommand("status", "Trạng thái máy, AI & tài khoản"),
            BotCommand("browse", "Duyệt thư mục & tải file"),
            BotCommand("backend", "Đổi AI (Gemini CLI / Codex / API)"),
            BotCommand("model", "Chọn model cho AI hiện tại"),
            BotCommand("login", "Gửi link đăng nhập / đổi tài khoản"),
            BotCommand("account", "Quản lý & chuyển nhanh tài khoản"),
            BotCommand("bookmark", "Lối tắt thư mục dự án"),
            BotCommand("screen", "Chụp ảnh màn hình máy tính"),
            BotCommand("sh", "Chạy lệnh shell trực tiếp"),
            BotCommand("new", "Bắt đầu phiên hội thoại AI mới"),
            BotCommand("cancel", "Dừng tác vụ hoặc login đang chạy"),
            BotCommand("kb", "Bật / tắt bàn phím nút nhanh"),
            BotCommand("help", "Hướng dẫn sử dụng"),
            BotCommand("myid", "Xem Telegram User ID"),
        ]
        try:
            await app.bot.set_my_commands(commands)
        except TelegramError as exc:
            logger.warning("Failed to register Telegram BotCommands: %s", exc)

    def build_application(self) -> Application:
        if not self.config.telegram_bot_token:
            raise RuntimeError(
                "Thiếu TELEGRAM_BOT_TOKEN trong file .env. Hãy lấy token từ @BotFather và điền vào .env."
            )

        app = (
            ApplicationBuilder()
            .token(self.config.telegram_bot_token)
            .post_init(self._post_init)
            .build()
        )

        app.add_handler(TypeHandler(Update, self._log_incoming_update), group=-1)
        app.add_handler(CommandHandler("myid", self.cmd_myid))
        app.add_handler(CommandHandler(["start", "help"], self.cmd_start))
        app.add_handler(CommandHandler("menu", self.cmd_menu))
        app.add_handler(CommandHandler("kb", self.cmd_kb))
        app.add_handler(CommandHandler("status", self.cmd_status))
        app.add_handler(CommandHandler(["quota", "usage"], self.cmd_quota))
        app.add_handler(CommandHandler(["projects", "proj"], self.cmd_projects))
        app.add_handler(CommandHandler("backend", self.cmd_backend))
        app.add_handler(CommandHandler("model", self.cmd_model))
        app.add_handler(CommandHandler("cd", self.cmd_cd))
        app.add_handler(CommandHandler("pwd", self.cmd_pwd))
        app.add_handler(CommandHandler(["browse", "ls"], self.cmd_browse))
        app.add_handler(CommandHandler("bookmark", self.cmd_bookmark))
        app.add_handler(CommandHandler("sh", self.cmd_sh))
        app.add_handler(CommandHandler("get", self.cmd_get))
        app.add_handler(CommandHandler("screen", self.cmd_screen))
        app.add_handler(CommandHandler(["new", "reset"], self.cmd_new))
        app.add_handler(CommandHandler("cancel", self.cmd_cancel))
        app.add_handler(CommandHandler("login", self.cmd_login))
        app.add_handler(CommandHandler("auth_code", self.cmd_auth_code))
        app.add_handler(CommandHandler("account", self.cmd_account))

        app.add_handler(CallbackQueryHandler(self.handle_callback))
        app.add_handler(MessageHandler(filters.PHOTO, self.handle_photo))
        app.add_handler(MessageHandler(filters.Document.ALL, self.handle_document))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text))
        return app

    def run(self) -> None:
        app = self.build_application()
        logger.info(
            "Starting RemotelyVibe (backend=%s, cwd=%s, allowed_users=%s)",
            self.config.default_backend,
            self.config.default_workdir,
            sorted(self.config.allowed_user_ids),
        )
        app.run_polling(allowed_updates=Update.ALL_TYPES)


def main() -> None:
    config = load_config()
    bot = RemotelyVibeBot(config)
    bot.run()
