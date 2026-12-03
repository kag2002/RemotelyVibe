#!/usr/bin/env bash
set -euo pipefail

PLIST_PATH="${HOME}/Library/LaunchAgents/com.remotelyvibe.bot.plist"

launchctl bootout "gui/$(id -u)/com.remotelyvibe.bot" 2>/dev/null || launchctl unload "$PLIST_PATH" 2>/dev/null || true
if [[ -f "$PLIST_PATH" ]]; then
  rm -f "$PLIST_PATH"
  echo "✅ Đã gỡ LaunchAgent: ${PLIST_PATH}"
else
  echo "ℹ️ LaunchAgent chưa được cài đặt."
fi
