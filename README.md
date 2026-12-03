# RemotelyVibe

Nhắn tin nhanh trên Telegram để giao việc cho AI (Gemini CLI, Codex CLI, Gemini API) thao tác trực tiếp trên máy tính của bạn (macOS & Windows), nhận phản hồi văn bản, log, file và ảnh mà không cần mở giao diện đồ họa — kèm gửi link đăng nhập để đổi tài khoản từ xa.

---

## 1. Tính năng chính

- **Đa nền tảng AI trên cùng 1 bot Telegram:**
  - `gemini_cli` (`@google/gemini-cli` chạy headless `-p`, `--yolo`)
  - `codex_cli` (`codex exec` / `codex exec resume --last` giữ ngữ cảnh hội thoại)
  - `gemini_api` (`google-genai` Interactions API, mặc định `gemini-4-hydrogen`, tích hợp tool đọc/ghi file, chạy lệnh shell, tìm file, gửi ảnh về Telegram)
- **Toàn quyền điều khiển máy từ xa (chỉ cho phép `ALLOWED_TELEGRAM_USER_IDS`):**
  - Điều hướng thư mục bất kỳ (`/cd`, `/pwd`, `/ls`, `/bookmark`)
  - Chạy lệnh shell trực tiếp (`/sh`)
  - Gửi ảnh chụp màn hình (`/screen`), tải file/ảnh từ máy về Telegram (`/get`)
  - Gửi ảnh/file từ điện thoại lên Telegram để AI phân tích hoặc xử lý
  - Tự động phát hiện ảnh mới tạo/chỉnh sửa trong thư mục dự án và gửi lại Telegram
- **Gửi link đăng nhập & chuyển đổi tài khoản từ xa:**
  - `/login codex_cli`: tự đăng xuất acc cũ (nếu có) và gửi link + device code (`codex login --device-auth`) để đăng nhập bằng điện thoại
  - `/login gemini_cli`: chạy `NO_BROWSER=true gemini`, gửi link Google OAuth và hỗ trợ `/auth_code <mã_hoặc_url_localhost>` (tự replay callback `http://localhost:...` về máy)
  - `/login gemini_api`: gửi link AI Studio + lưu nhiều key qua `/account add`
  - `/account save <tên>` & `/account switch <tên>`: lưu snapshot đăng nhập nhiều tài khoản và chuyển qua lại tức thì

---

## 2. Chuẩn bị Telegram Bot & User ID

1. Mở Telegram, chat với **@BotFather** -> gõ `/newbot` -> lấy **Bot Token**.
2. Lấy **Telegram User ID** của bạn:
   - Cách nhanh: điền `TELEGRAM_BOT_TOKEN` vào `.env`, chạy bot lên rồi nhắn `/myid` cho bot — bot sẽ trả về User ID của bạn (và từ chối mọi lệnh khác cho tới khi bạn điền ID vào `.env`).

---

## 3. Cài đặt & chạy ngầm trên macOS

> Yêu cầu **Python 3.11+** (trên macOS, script `setup.sh` sẽ tự cài Python 3.12 vào `.venv` thông qua `uv` nếu Python hệ thống cũ hơn).

```bash
cd /Users/lethienkhang/Documents/AIVIAL/RemotelyVibe
./scripts/macos/setup.sh
```

Mở `.env` điền `TELEGRAM_BOT_TOKEN` và `ALLOWED_TELEGRAM_USER_IDS` (và `GEMINI_API_KEY` nếu dùng `gemini_api`).

- **Chạy thử trực tiếp:**
  ```bash
  ./scripts/macos/start.sh
  ```
- **Cài chạy ngầm tự động (LaunchAgent — tự bật khi mở máy, tự restart nếu lỗi):**
  ```bash
  ./scripts/macos/install_launchagent.sh
  ```
- **Xem log / Dừng / Gỡ LaunchAgent:**
  ```bash
  ./scripts/macos/logs.sh
  ./scripts/macos/stop.sh
  ./scripts/macos/uninstall_launchagent.sh
  ```

### Cài thêm Gemini CLI (tuỳ chọn)
Máy có sẵn Codex CLI thì bot dùng được ngay `codex_cli`. Nếu muốn dùng thêm `gemini_cli`:
```bash
npm install -g @google/gemini-cli
```

---

## 4. Cài đặt & chạy ngầm trên Windows

> Yêu cầu **Python 3.11+** (hoặc cài sẵn `uv` để tự động tải Python 3.12).

Mở PowerShell tại thư mục dự án:

```powershell
.\scripts\windows\setup.ps1
```

Mở file `.env` để điền `TELEGRAM_BOT_TOKEN` và `ALLOWED_TELEGRAM_USER_IDS`.

- **Chạy thử:**
  ```powershell
  .\scripts\windows\start.ps1
  ```
- **Cài chạy ngầm không cửa sổ console (Task Scheduler / Startup):**
  ```powershell
  .\scripts\windows\install_autostart.ps1
  ```
- **Dừng / Gỡ tự khởi động:**
  ```powershell
  .\scripts\windows\stop.ps1
  .\scripts\windows\uninstall_autostart.ps1
  ```

---

## 5. Trải nghiệm UX/UI trên Telegram

- **Menu `/` gốc của Telegram** + **Bàn phím nút nhanh** dưới khung chat (bật/tắt bằng `/kb`).
- **`/menu` (Bảng điều khiển):** quản lý trạng thái, đổi AI, đổi model, tài khoản, bookmark, chụp màn hình bằng nút bấm.
- **`/browse` (Trình duyệt thư mục & file):** chạm để đi vào thư mục con, `⬆️ Lên 1 cấp`, phân trang, bấm `✅ Chọn làm CWD` hoặc chạm file để tải về Telegram.
- **Đăng nhập & đổi acc 1 chạm:** nút mở link trực tiếp, mã code chạm-để-copy, dán thẳng mã OAuth hoặc URL `http://localhost:...` vào chat không cần gõ `/auth_code`, và chuyển đổi giữa các acc đã lưu bằng 1 chạm.
- **Nút tác vụ trực tiếp:** nút `🛑 Dừng ngay` khi AI đang chạy, và thanh `🔄 Chạy lại` / `🖥 Màn hình` / `📂 Thư mục` / `🆕 Phiên mới` sau khi xong.

## 6. Danh sách lệnh trên Telegram

| Lệnh | Công dụng |
|---|---|
| `/start`, `/help` | Xem hướng dẫn & bật bàn phím nút nhanh |
| `/menu` | Mở bảng điều khiển nhanh (Dashboard) |
| `/kb` | Bật / tắt bàn phím nút nhanh dưới khung chat |
| `/myid` | Xem Telegram User ID & Chat ID của bạn |
| `/status` | Xem máy, CWD, backend, model, tài khoản, trạng thái CLI |
| `/browse [path]`, `/ls` | Trình duyệt thư mục & tải file bằng nút bấm |
| `/cd <path>`, `/pwd` | Chuyển / xem nhanh thư mục hiện tại |
| `/backend [tên]` | Chuyển giữa `gemini_cli`, `codex_cli`, `gemini_api` |
| `/model [tên\|default]` | Chọn model preset hoặc nhập tên model cho backend |
| `/bookmark [add\|go\|rm\|list]` | Lưu lối tắt các thư mục dự án hay dùng |
| `/sh [lệnh]` | Chạy lệnh shell trực tiếp trong CWD |
| `/get <path>` | Tải file hoặc ảnh từ máy về Telegram |
| `/screen` | Chụp ảnh màn hình máy tính gửi về Telegram |
| `/new` (hoặc `/reset`) | Bắt đầu phiên hội thoại AI mới |
| `/cancel` | Dừng tác vụ AI, lệnh shell hoặc phiên login đang chạy |
| `/login [backend]` | Gửi link đăng nhập để đăng nhập hoặc đổi tài khoản |
| `/auth_code <code\|url>` | Gửi mã OAuth hoặc URL `http://localhost:...` để hoàn tất login Gemini CLI |
| `/account [list\|save\|switch\|add\|rm]` | Quản lý & chuyển nhanh nhiều tài khoản / API key đã lưu |

Chỉ cần gửi **tin nhắn văn bản** hoặc **gửi ảnh / file** bất kỳ (không cần slash command), bot sẽ giao ngay cho AI đang chọn xử lý trong thư mục `CWD` hiện tại.
