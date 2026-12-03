#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
VENV_PY="${REPO_DIR}/.venv/bin/python"
RUN_PY="${REPO_DIR}/run.py"
LOG_DIR="${HOME}/Library/Logs/RemotelyVibe"
PLIST_DIR="${HOME}/Library/LaunchAgents"
PLIST_PATH="${PLIST_DIR}/com.remotelyvibe.bot.plist"

if [[ ! -x "$VENV_PY" ]]; then
  echo "❌ Chưa có .venv. Hãy chạy ./scripts/macos/setup.sh trước."
  exit 1
fi

mkdir -p "$LOG_DIR" "$PLIST_DIR"

NVM_BINS=""
if [[ -d "${HOME}/.nvm/versions/node" ]]; then
  for d in "${HOME}/.nvm/versions/node"/*/bin; do
    if [[ -d "$d" ]]; then
      NVM_BINS="${d}:${NVM_BINS}"
    fi
  done
fi

FULL_PATH="${NVM_BINS}/opt/homebrew/bin:/usr/local/bin:/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin:${HOME}/.gemini/bin:${HOME}/.gemini/antigravity/bin:${HOME}/.npm-global/bin:${HOME}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.remotelyvibe.bot</string>
  <key>ProgramArguments</key>
  <array>
    <string>${VENV_PY}</string>
    <string>-u</string>
    <string>${RUN_PY}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${FULL_PATH}</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/bot.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/bot.stderr.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/com.remotelyvibe.bot" 2>/dev/null || launchctl unload "$PLIST_PATH" 2>/dev/null || true
if ! launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null; then
  launchctl load -w "$PLIST_PATH"
fi

sleep 2
STATUS_LINE="$(launchctl list | grep "com.remotelyvibe.bot" || true)"
if echo "$STATUS_LINE" | grep -qE "^-\s+78\s+"; then
  echo "⚠️  LaunchAgent gặp lỗi quyền truy cập macOS TCC (exit 78) do thư mục dự án nằm trong ~/Documents."
  echo "   Cách khắc phục để tự chạy ngầm khi khởi động:"
  echo "   1) Di chuyển thư mục dự án ra ngoài ~/Documents (vd: ~/RemotelyVibe), hoặc cấp Full Disk Access trong System Settings > Privacy & Security."
  echo "   2) Hoặc chạy ngầm ngay từ terminal bằng: ./scripts/macos/start.sh --bg"
  exit 1
fi

echo "✅ Đã cài đặt và khởi chạy LaunchAgent: ${PLIST_PATH}"
echo "   Bot sẽ tự chạy ngầm khi đăng nhập macOS và tự khởi động lại nếu gặp lỗi."
echo "   Xem log: ./scripts/macos/logs.sh"
