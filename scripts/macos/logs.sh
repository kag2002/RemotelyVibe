#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
mkdir -p "${REPO_DIR}/logs"
touch "${REPO_DIR}/logs/bot.stdout.log" "${REPO_DIR}/logs/bot.stderr.log" "${REPO_DIR}/logs/activity.log"

LOG_FILES=("${REPO_DIR}/logs/activity.log" "${REPO_DIR}/logs/bot.stdout.log" "${REPO_DIR}/logs/bot.stderr.log")
LA_LOG_DIR="${HOME}/Library/Logs/RemotelyVibe"
if [[ -f "${LA_LOG_DIR}/bot.stderr.log" ]]; then
  LOG_FILES+=("${LA_LOG_DIR}/bot.stdout.log" "${LA_LOG_DIR}/bot.stderr.log")
fi

tail -n 50 -f "${LOG_FILES[@]}"
