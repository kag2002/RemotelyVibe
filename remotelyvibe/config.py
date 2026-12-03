from __future__ import annotations

import os
import shlex
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VALID_BACKENDS = ("antigravity_cli", "gemini_cli", "codex_cli", "gemini_api")


def _check_executable(candidate: str) -> Optional[str]:
    if not candidate:
        return None
    expanded = os.path.expanduser(os.path.expandvars(candidate.strip()))
    found = shutil.which(expanded)
    if found:
        return found
    path = Path(expanded)
    if path.is_file():
        return str(path)
    return None


def find_codex_bin(override: Optional[str] = None) -> Optional[str]:
    """Locate the Codex CLI binary across macOS, Linux, and Windows."""
    if override:
        hit = _check_executable(override)
        if hit:
            return hit

    which_hit = shutil.which("codex")
    if which_hit:
        return which_hit

    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates.extend(
            [
                "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
                "/opt/homebrew/bin/codex",
                "/usr/local/bin/codex",
                "~/.npm-global/bin/codex",
                "~/.local/bin/codex",
            ]
        )
    elif sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        if appdata:
            candidates.extend(
                [
                    os.path.join(appdata, "npm", "codex.cmd"),
                    os.path.join(appdata, "npm", "codex.exe"),
                ]
            )
        if localappdata:
            candidates.append(os.path.join(localappdata, "Programs", "codex", "codex.exe"))
    else:
        candidates.extend(
            [
                "/usr/local/bin/codex",
                "~/.npm-global/bin/codex",
                "~/.local/bin/codex",
            ]
        )

    for cand in candidates:
        hit = _check_executable(cand)
        if hit:
            return hit
    return None


def find_gemini_bin(override: Optional[str] = None) -> Optional[str]:
    """Locate the Gemini CLI binary across macOS, Linux, and Windows."""
    if override:
        hit = _check_executable(override)
        if hit:
            return hit

    which_hit = shutil.which("gemini")
    if which_hit:
        return which_hit

    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates.extend(
            [
                "/opt/homebrew/bin/gemini",
                "/usr/local/bin/gemini",
                "~/.npm-global/bin/gemini",
                "~/.local/bin/gemini",
            ]
        )
    elif sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        if appdata:
            candidates.extend(
                [
                    os.path.join(appdata, "npm", "gemini.cmd"),
                    os.path.join(appdata, "npm", "gemini.ps1"),
                ]
            )
        if localappdata:
            candidates.append(os.path.join(localappdata, "npm", "gemini.cmd"))
    else:
        candidates.extend(
            [
                "/usr/local/bin/gemini",
                "~/.npm-global/bin/gemini",
                "~/.local/bin/gemini",
            ]
        )

    nvm_root = Path.home() / ".nvm" / "versions" / "node"
    if nvm_root.is_dir():
        for node_ver in sorted(nvm_root.iterdir(), reverse=True):
            candidates.append(str(node_ver / "bin" / "gemini"))

    for cand in candidates:
        hit = _check_executable(cand)
        if hit:
            return hit
    return None


def _parse_allowed_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            ids.add(int(cleaned))
        except ValueError:
            continue
    return ids


def find_agy_bin(override: Optional[str] = None) -> Optional[str]:
    """Locate the Antigravity CLI (`agy`) binary across macOS, Linux, and Windows."""
    if override:
        hit = _check_executable(override)
        if hit:
            return hit

    which_hit = shutil.which("agy")
    if which_hit:
        return which_hit

    candidates: list[str] = []
    if sys.platform.startswith("win"):
        userprofile = os.environ.get("USERPROFILE", "")
        if userprofile:
            candidates.extend(
                [
                    os.path.join(userprofile, ".gemini", "bin", "agy.exe"),
                    os.path.join(userprofile, ".gemini", "antigravity", "bin", "agy.exe"),
                ]
            )
    else:
        candidates.extend(
            [
                "~/.gemini/bin/agy",
                "~/.gemini/antigravity/bin/agy",
                "/opt/homebrew/bin/agy",
                "/usr/local/bin/agy",
                "~/.local/bin/agy",
            ]
        )

    for cand in candidates:
        hit = _check_executable(cand)
        if hit:
            return hit
    return None


def resolve_default_backend(
    configured: str,
    gemini_bin: Optional[str],
    codex_bin: Optional[str],
    agy_bin: Optional[str] = None,
) -> str:
    norm = configured.strip().lower()
    if norm in VALID_BACKENDS:
        return norm
    if agy_bin:
        return "antigravity_cli"
    if gemini_bin:
        return "gemini_cli"
    if codex_bin:
        return "codex_cli"
    return "gemini_api"


@dataclass
class Config:
    telegram_bot_token: str
    allowed_user_ids: set[int]
    default_backend: str
    configured_default_backend: str
    default_workdir: Path
    gemini_api_key: str
    gemini_api_model: str
    gemini_cli_bin: Optional[str]
    gemini_cli_model: str
    gemini_cli_extra_args: list[str]
    codex_cli_bin: Optional[str]
    codex_cli_model: str
    task_timeout_seconds: int
    max_auto_images: int
    state_dir: Path
    env_file: Path = PROJECT_ROOT / ".env"
    agy_cli_bin: Optional[str] = None
    agy_cli_model: str = ""


def persist_allowed_user_id(env_path: Path, user_id: int) -> None:
    """Persist user_id into ALLOWED_TELEGRAM_USER_IDS inside env_path atomically."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    uid_str = str(user_id)
    updated = False
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("ALLOWED_TELEGRAM_USER_IDS="):
            existing_raw = stripped.split("=", 1)[1].strip()
            existing_parts = [p.strip() for p in existing_raw.split(",") if p.strip()]
            if uid_str not in existing_parts:
                existing_parts.append(uid_str)
            new_lines.append(f"ALLOWED_TELEGRAM_USER_IDS={','.join(existing_parts)}")
            updated = True
        else:
            new_lines.append(line)

    if not updated:
        new_lines.append(f"ALLOWED_TELEGRAM_USER_IDS={uid_str}")

    content = "\n".join(new_lines) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{env_path.name}.", dir=str(env_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        if os.name != "nt":
            os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, env_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_config(env_file: Optional[Path] = None) -> Config:
    """Load configuration from .env and environment variables."""
    target_env = env_file
    if target_env is None:
        env_override = os.environ.get("REMOTELYVIBE_ENV_FILE", "").strip()
        if env_override:
            target_env = Path(env_override).expanduser()
        else:
            target_env = PROJECT_ROOT / ".env"

    if target_env.is_file():
        load_dotenv(dotenv_path=target_env, override=False)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    allowed_ids = _parse_allowed_ids(os.environ.get("ALLOWED_TELEGRAM_USER_IDS", ""))

    raw_workdir = os.environ.get("DEFAULT_WORKDIR", "").strip()
    if raw_workdir:
        workdir = Path(os.path.expandvars(raw_workdir)).expanduser().resolve()
    else:
        workdir = PROJECT_ROOT if PROJECT_ROOT.is_dir() else Path.home()

    agy_cli_bin = find_agy_bin(os.environ.get("AGY_CLI_BIN", "").strip() or None)
    gemini_cli_bin = find_gemini_bin(os.environ.get("GEMINI_CLI_BIN", "").strip() or None)
    codex_cli_bin = find_codex_bin(os.environ.get("CODEX_CLI_BIN", "").strip() or None)

    configured_backend = os.environ.get("DEFAULT_BACKEND", "auto").strip() or "auto"
    default_backend = resolve_default_backend(
        configured_backend,
        gemini_cli_bin,
        codex_cli_bin,
        agy_bin=agy_cli_bin,
    )

    raw_extra = os.environ.get("GEMINI_CLI_EXTRA_ARGS", "--yolo").strip()
    gemini_extra_args = shlex.split(raw_extra) if raw_extra else []

    raw_timeout = os.environ.get("TASK_TIMEOUT_SECONDS", "600").strip()
    try:
        timeout = max(30, int(raw_timeout))
    except ValueError:
        timeout = 600

    raw_max_images = os.environ.get("MAX_AUTO_IMAGES", "5").strip()
    try:
        max_auto_images = max(0, int(raw_max_images))
    except ValueError:
        max_auto_images = 5

    raw_state_dir = os.environ.get("STATE_DIR", "").strip()
    if raw_state_dir:
        state_dir = Path(os.path.expandvars(raw_state_dir)).expanduser().resolve()
    else:
        state_dir = Path.home() / ".remotelyvibe"
    state_dir.mkdir(parents=True, exist_ok=True)

    return Config(
        telegram_bot_token=token,
        allowed_user_ids=allowed_ids,
        default_backend=default_backend,
        configured_default_backend=configured_backend,
        default_workdir=workdir,
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_api_model=os.environ.get("GEMINI_API_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen",
        gemini_cli_bin=gemini_cli_bin,
        gemini_cli_model=os.environ.get("GEMINI_CLI_MODEL", "").strip(),
        gemini_cli_extra_args=gemini_extra_args,
        codex_cli_bin=codex_cli_bin,
        codex_cli_model=os.environ.get("CODEX_CLI_MODEL", "").strip(),
        task_timeout_seconds=timeout,
        max_auto_images=max_auto_images,
        state_dir=state_dir,
        env_file=target_env,
        agy_cli_bin=agy_cli_bin,
        agy_cli_model=os.environ.get("AGY_CLI_MODEL", "").strip(),
    )
