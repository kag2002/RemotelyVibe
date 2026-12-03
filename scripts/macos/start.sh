#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "$REPO_DIR"

if [[ ! -x .venv/bin/python ]]; then
  echo "❌ Chưa có .venv. Hãy chạy ./scripts/macos/setup.sh trước."
  exit 1
fi

mkdir -p logs
export PATH="/opt/homebrew/bin:/usr/local/bin:/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin:${HOME}/.gemini/bin:${HOME}/.gemini/antigravity/bin:${HOME}/.npm-global/bin:${HOME}/.local/bin:${PATH}"

if [[ "${1:-}" == "--bg" ]]; then
  nohup .venv/bin/python -u run.py >> logs/bot.stdout.log 2>> logs/bot.stderr.log &
  echo $! > logs/bot.pid
  echo "✅ RemotelyVibe đang chạy ngầm (PID: $(cat logs/bot.pid))"
  echo "   Xem log: ./scripts/macos/logs.sh"
else
  exec .venv/bin/python -u run.py
fi
