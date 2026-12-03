#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PID_FILE="${REPO_DIR}/logs/bot.pid"
PLIST="${HOME}/Library/LaunchAgents/com.remotelyvibe.bot.plist"

if [[ -f "$PLIST" ]] && launchctl list 2>/dev/null | grep -q "com.remotelyvibe.bot"; then
  echo "==> Stopping LaunchAgent com.remotelyvibe.bot..."
  launchctl bootout "gui/$(id -u)/com.remotelyvibe.bot" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
fi

if [[ -f "$PID_FILE" ]]; then
  PID="$(cat "$PID_FILE")"
  if [[ -n "$PID" ]] && kill -0 "$PID" 2>/dev/null; then
    kill "$PID" 2>/dev/null || true
    echo "==> Stopped PID $PID"
  fi
  rm -f "$PID_FILE"
fi

pkill -f "${REPO_DIR}/run.py" 2>/dev/null || true
echo "✅ Đã dừng RemotelyVibe."
