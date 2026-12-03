from __future__ import annotations

import asyncio
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .ui import code, h

# Processes that typically represent user dev servers / project runtimes
_DEV_PROC_KEYWORDS = (
    "node",
    "vite",
    "next",
    "bun",
    "deno",
    "python",
    "uvicorn",
    "gunicorn",
    "flask",
    "django",
    "go",
    "cargo",
    "ruby",
    "rails",
    "php",
    "java",
    "dotnet",
    "nginx",
    "caddy",
    "hugo",
    "astro",
    "esbuild",
    "webpack",
    "tsx",
    "ts-node",
)

# Directories that are clearly not user projects
_IGNORED_DIRS = {
    "/",
    "/tmp",
    "/var",
    "/usr",
    "/etc",
    "/System",
    "/Library",
    "/Applications",
}

_PORT_RE = re.compile(r":(\d+)$")


@dataclass
class ProjectItem:
    path: str
    name: str
    ports: list[int] = field(default_factory=list)
    processes: list[str] = field(default_factory=list)
    is_running: bool = False
    is_bookmarked: bool = False
    bookmark_name: str = ""
    is_recent: bool = False


def _is_valid_project_dir(path_str: str) -> bool:
    if not path_str:
        return False
    p = Path(path_str)
    if str(p) in _IGNORED_DIRS:
        return False
    home = Path.home().resolve()
    try:
        resolved = p.resolve()
    except OSError:
        return False
    if resolved == home:
        return False
    # Ignore hidden cache/config directories under home (e.g. ~/.cache, ~/.gemini)
    try:
        rel = resolved.relative_to(home)
        if rel.parts and rel.parts[0].startswith("."):
            return False
    except ValueError:
        pass
    return resolved.is_dir()


async def _run_cmd_stdout(cmd: list[str], timeout: float = 4.0) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return stdout.decode("utf-8", errors="replace")
    except (asyncio.TimeoutError, OSError):
        return ""


def _parse_lsof_listeners(raw: str) -> dict[int, tuple[str, list[int]]]:
    """Parse `lsof -iTCP -sTCP:LISTEN -n -P -F pcn` into {pid: (cmd_name, [ports])}."""
    result: dict[int, tuple[str, list[int]]] = {}
    cur_pid: Optional[int] = None
    cur_cmd = ""
    for line in raw.splitlines():
        if not line:
            continue
        tag, val = line[0], line[1:]
        if tag == "p":
            try:
                cur_pid = int(val)
            except ValueError:
                cur_pid = None
            cur_cmd = ""
        elif tag == "c" and cur_pid is not None:
            cur_cmd = val
        elif tag == "n" and cur_pid is not None:
            m = _PORT_RE.search(val)
            if m:
                port = int(m.group(1))
                existing_cmd, ports = result.get(cur_pid, (cur_cmd, []))
                if port not in ports:
                    ports.append(port)
                result[cur_pid] = (existing_cmd or cur_cmd, ports)
    return result


def _parse_lsof_cwds(raw: str) -> dict[int, str]:
    """Parse `lsof -a -d cwd -p ... -Fn` into {pid: cwd_path}."""
    cwds: dict[int, str] = {}
    cur_pid: Optional[int] = None
    for line in raw.splitlines():
        if not line:
            continue
        tag, val = line[0], line[1:]
        if tag == "p":
            try:
                cur_pid = int(val)
            except ValueError:
                cur_pid = None
        elif tag == "n" and cur_pid is not None:
            cwds[cur_pid] = val
    return cwds


async def detect_running_projects() -> list[ProjectItem]:
    """Detect locally running dev servers/projects and map them to their project directories."""
    if os.name == "nt" or not shutil.which("lsof"):
        return []

    raw_listeners = await _run_cmd_stdout(["lsof", "-iTCP", "-sTCP:LISTEN", "-n", "-P", "-F", "pcn"])
    if not raw_listeners:
        return []

    listeners = _parse_lsof_listeners(raw_listeners)
    # Filter to likely dev/project processes
    candidate_pids: list[int] = []
    for pid, (cmd_name, _ports) in listeners.items():
        low = cmd_name.lower()
        if any(kw in low for kw in _DEV_PROC_KEYWORDS):
            candidate_pids.append(pid)

    if not candidate_pids:
        return []

    pid_arg = ",".join(str(p) for p in candidate_pids[:60])
    raw_cwds = await _run_cmd_stdout(["lsof", "-a", "-d", "cwd", "-p", pid_arg, "-Fn"])
    cwds = _parse_lsof_cwds(raw_cwds)

    by_path: dict[str, ProjectItem] = {}
    for pid in candidate_pids:
        cwd = cwds.get(pid, "")
        if not _is_valid_project_dir(cwd):
            continue
        resolved = str(Path(cwd).resolve())
        cmd_name, ports = listeners[pid]
        item = by_path.get(resolved)
        if item is None:
            item = ProjectItem(
                path=resolved,
                name=Path(resolved).name,
                ports=sorted(set(ports)),
                processes=[cmd_name] if cmd_name else [],
                is_running=True,
            )
            by_path[resolved] = item
        else:
            item.ports = sorted(set(item.ports + ports))
            if cmd_name and cmd_name not in item.processes:
                item.processes.append(cmd_name)

    return sorted(by_path.values(), key=lambda x: x.name.lower())


def merge_project_list(
    running: list[ProjectItem],
    bookmarks: dict[str, str],
    recent_cwds: list[str],
    current_cwd: str,
) -> list[ProjectItem]:
    """Merge running projects, bookmarks, and recent CWDs into a deduplicated ordered list."""
    by_path: dict[str, ProjectItem] = {}

    def _norm(p: str) -> str:
        try:
            return str(Path(p).resolve())
        except OSError:
            return p

    for item in running:
        key = _norm(item.path)
        item.path = key
        by_path[key] = item

    for bm_name, bm_path in sorted(bookmarks.items(), key=lambda kv: kv[0].lower()):
        if not Path(bm_path).is_dir():
            continue
        key = _norm(bm_path)
        if key in by_path:
            by_path[key].is_bookmarked = True
            by_path[key].bookmark_name = bm_name
        else:
            by_path[key] = ProjectItem(
                path=key,
                name=bm_name or Path(key).name,
                is_bookmarked=True,
                bookmark_name=bm_name,
            )

    for rec_path in recent_cwds:
        if not Path(rec_path).is_dir():
            continue
        key = _norm(rec_path)
        if key in by_path:
            by_path[key].is_recent = True
        else:
            by_path[key] = ProjectItem(
                path=key,
                name=Path(key).name,
                is_recent=True,
            )

    # Sort: running first, then bookmarked, then recent (preserving current_cwd visibility)
    cur_norm = _norm(current_cwd)
    items = list(by_path.values())
    items.sort(
        key=lambda it: (
            0 if it.is_running else (1 if it.is_bookmarked else 2),
            0 if it.path == cur_norm else 1,
            it.name.lower(),
        )
    )
    return items[:12]


def format_projects_html(items: list[ProjectItem], current_cwd: str) -> str:
    """Format the project switcher message in Telegram HTML."""
    cur_path = Path(current_cwd)
    cur_norm = str(cur_path.resolve()) if cur_path.exists() else current_cwd

    lines = [
        "🚀 <b>Chuyển đổi nhanh dự án</b>",
        f"📍 Đang ở: <b>{h(cur_path.name)}</b>",
        f"📂 {code(cur_norm)}",
    ]

    running = [it for it in items if it.is_running]
    others = [it for it in items if not it.is_running]

    if running:
        lines.append("")
        lines.append("<b>🔥 Đang chạy (Dev Server):</b>")
        for it in running:
            mark = " ✓" if it.path == cur_norm else ""
            ports_str = ", ".join(f":{p}" for p in it.ports[:3])
            badge = f" ({ports_str})" if ports_str else ""
            lines.append(f"  🟢 <b>{h(it.name)}</b>{h(badge)}{mark}")

    if others:
        lines.append("")
        lines.append("<b>📌 Bookmarks &amp; Gần đây:</b>")
        for it in others:
            mark = " ✓" if it.path == cur_norm else ""
            icon = "📌" if it.is_bookmarked else "🕒"
            lines.append(f"  {icon} {h(it.name)}{mark}")

    if not items:
        lines.append("")
        lines.append("<i>Chưa phát hiện dự án nào đang chạy hoặc được lưu.</i>")

    lines.append("")
    lines.append("👇 <i>Chạm 1 nút bên dưới để chuyển ngay thư mục làm việc:</i>")
    return "\n".join(lines)
