"""Tells each chat which app it is in and which project folder to use.

Without this, an assistant asked about "the app" searched the installed copy,
found nothing, asked the person for the folder again and again, and blamed
other companies' apps for problems in this one.
"""
from __future__ import annotations

import json
from contextvars import ContextVar
from pathlib import Path
from typing import Optional

current_tab: ContextVar[str] = ContextVar("chat_place_current_tab", default="")

_TAIL_BYTES = 256 * 1024


def _claude_projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def _project_root(folder: Path) -> Path:
    """The project a folder belongs to: the nearest parent with a git marker."""
    return next((p for p in (folder, *folder.parents) if (p / ".git").exists()), folder)


def _last_folder_of_claude_session(session_id: str) -> Optional[Path]:
    """The folder a Claude Code session was last working in, if it still exists."""
    if not session_id or any(c in session_id for c in "/\\*?[]"):
        return None
    for path in _claude_projects_dir().glob(f"*/{session_id}.jsonl"):
        try:
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - _TAIL_BYTES))
                lines = f.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                folder = json.loads(line).get("cwd")
            except (ValueError, AttributeError):
                continue
            if isinstance(folder, str) and Path(folder).is_dir():
                return _project_root(Path(folder))
    return None


def continued_project_folder(tab_id: str) -> Optional[Path]:
    """The project folder of the outside chat this tab was continued from."""
    if not tab_id:
        return None
    try:
        from services.chat_history_store import chat_history_store

        tab = next((t for t in chat_history_store.load().get("tabs", []) if t.get("id") == tab_id), None)
        source = (tab or {}).get("continued_from") or {}
        return _last_folder_of_claude_session(str(source.get("id") or ""))
    except Exception:
        return None


def is_youros_source(folder: Path) -> bool:
    return (folder / "api" / "services" / "chat_providers.py").is_file() and (folder / "app" / "src").is_dir()


def where_you_are() -> str:
    """A short block for the system prompt: this app, and the folders that matter."""
    lines = [
        "WHERE YOU ARE: You are running inside yourOS, the person's own app on their computer. "
        "The chat screen, the phone app, the approval box, the steps panel and the choice of "
        "AI account are all part of yourOS. When the person reports a problem with this app or "
        "sends a picture of it, it is a yourOS problem. Read its code before naming a cause, "
        "say plainly what you have not checked, and never blame another company's app by guessing.",
    ]
    try:
        import config

        active = Path(config.get_active_repo_path())
    except Exception:
        return lines[0]
    earlier = continued_project_folder(current_tab.get())
    if earlier and earlier != active:
        lines.append(f"This chat's project folder: {earlier} (where it was being worked on before).")
        lines.append(f"Active project folder in yourOS: {active}")
    else:
        lines.append(f"Project folder: {active}")
    source = next((f for f in (active, earlier) if f and is_youros_source(f)), None)
    if source:
        lines.append(f"yourOS's own source code: {source}")
    lines.append("Use these folders. Do not ask the person for a path you have been given here.")
    return "\n".join(lines)
