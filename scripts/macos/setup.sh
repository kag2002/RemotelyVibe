#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "$REPO_DIR"

pick_python311() {
  for bin in python3.13 python3.12 python3.11 python3; do
    if command -v "$bin" >/dev/null 2>&1; then
      if "$bin" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
        command -v "$bin"
        return 0
      fi
    fi
  done
  return 1
}

PY_BIN="$(pick_python311 || true)"

if [[ -n "$PY_BIN" ]]; then
  echo "==> Using Python >= 3.11: ${PY_BIN} ($("$PY_BIN" --version))"
  "$PY_BIN" -m venv .venv
  echo "==> Upgrading pip and installing dependencies"
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
else
  echo "==> System Python < 3.11; provisioning Python 3.12 via uv..."
  UV_BIN=""
  if command -v uv >/dev/null 2>&1; then
    UV_BIN="$(command -v uv)"
  elif [[ -x "${HOME}/.local/bin/uv" ]]; then
    UV_BIN="${HOME}/.local/bin/uv"
  else
    echo "==> Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    UV_BIN="${HOME}/.local/bin/uv"
  fi

  if [[ ! -x "$UV_BIN" ]]; then
    echo "❌ Không tìm thấy uv sau khi cài đặt."
    exit 1
  fi

  "$UV_BIN" venv --python 3.12 --seed .venv
  "$UV_BIN" pip install --python .venv/bin/python -r requirements.txt
fi

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "==> Created .env from .env.example"
  echo "    Hãy mở .env để điền TELEGRAM_BOT_TOKEN và ALLOWED_TELEGRAM_USER_IDS!"
else
  echo "==> .env already exists, keeping existing file."
fi

mkdir -p logs

if ! command -v gemini >/dev/null 2>&1; then
  echo ""
  echo "💡 Gợi ý (tuỳ chọn): chưa thấy Gemini CLI trên PATH."
  echo "   Nếu muốn dùng backend gemini_cli, cài bằng:"
  echo "   npm install -g @google/gemini-cli"
fi

echo ""
echo "✅ Setup macOS hoàn tất!"
echo "   • Chạy thử: ./scripts/macos/start.sh"
echo "   • Cài chạy ngầm tự động: ./scripts/macos/install_launchagent.sh"
