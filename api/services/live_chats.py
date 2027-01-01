"""Read-only view of today's Claude, Codex, and Gemini chats (→3287).

Each AI app keeps its own history on this computer. This module finds chats
touched in the last day and turns any of the four file formats into the same
simple messages:

- Claude Code: ``~/.claude/projects/<folder>/<id>.jsonl``
- Codex: ``~/.codex/sessions/Y/M/D/rollout-*-<id>.jsonl``
- Antigravity (Gemini): ``~/.gemini/antigravity[-cli]/brain/<id>/.system_generated/logs/transcript.jsonl``
- Gemini CLI: ``~/.gemini/tmp/<project>/chats/session-*.jsonl`` or ``.json``

Kept apart from ``runtime_sessions`` on purpose: that list feeds the seat
counts on the Dashboard, and a day of chats must not inflate them.

Rules:
- Never writes. Never leaves an app's own chat folder (ids are checked and
  resolved paths must stay inside it).
- Only what a person would see in the app: their messages, the AI's replies,
  and plain step names. Hidden instructions, private reasoning, command text,
  and command output are left out.
- Everything here is blocking file work. Call it through ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import unquote

logger = logging.getLogger(__name__)

SOURCES = ("claude", "codex", "antigravity", "gemini-cli")
_PROVIDER = {"claude": "claude", "codex": "codex", "antigravity": "gemini", "gemini-cli": "gemini"}
_APP = {
    "claude": "Claude Code",
    "codex": "Codex",
    "antigravity": "Antigravity",
    "gemini-cli": "Gemini CLI",
}

WINDOW_SECONDS = 24 * 3600
OPEN_SECONDS = 30 * 60
WORKING_SECONDS = 60
# A turn that says it is running but has not written anything for this long
# was most likely closed mid-way.
RUNNING_STALE_SECONDS = 15 * 60

LIST_TTL_SECONDS = 4.0
HEAD_BYTES = 512 * 1024
TAIL_BYTES = 128 * 1024
CHUNK_BYTES = 512 * 1024
MAX_READ_BYTES = 6 * 1024 * 1024
MAX_JSON_DOC_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 20_000
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_PAGE_MESSAGES = 400

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,79}$")
_UUID_TAIL_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")


class ChatNotFound(Exception):
    """No readable chat matches this source and id."""


def _home() -> Path:
    """Home folder that holds every AI app's history. Tests point this at a temp folder."""
    return Path.home()


# ---------------------------------------------------------------------------
# Small file helpers
# ---------------------------------------------------------------------------


def _loads(raw: bytes | str) -> Optional[dict]:
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _inside(root: Path, path: Path) -> Optional[Path]:
    """Return the real path when it is a file inside *root*, else None."""
    try:
        real, real_root = path.resolve(strict=True), root.resolve(strict=True)
    except OSError:
        return None
    return real if real.is_file() and real.is_relative_to(real_root) else None


def _head_records(path: Path, max_bytes: int = HEAD_BYTES) -> list[dict]:
    try:
        with open(path, "rb") as fh:
            data = fh.read(max_bytes)
    except OSError:
        return []
    return [r for r in (_loads(ln) for ln in data.splitlines()) if r]


def _tail_records(path: Path, max_bytes: int = TAIL_BYTES) -> list[dict]:
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(0, size - max_bytes)
            fh.seek(start)
            data = fh.read(size - start)
    except OSError:
        return []
    lines = data.splitlines()
    return [r for r in (_loads(ln) for ln in (lines[1:] if start else lines)) if r]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _one_line(text: str, limit: int = 90) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _scandir(path: Path) -> list[os.DirEntry]:
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


# ---------------------------------------------------------------------------
# One record -> one message, per app. Returns None for anything not shown.
# ---------------------------------------------------------------------------

_HIDDEN_BLOCK_RE = re.compile(
    r"<(system-reminder|task-notification|local-command-caveat|local-command-stdout|"
    r"local-command-stderr|command-message|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|"
    r"session_context)\b[^>]*>.*?</\1>",
    re.DOTALL,
)
_COMMAND_NAME_RE = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.DOTALL)
_COMMAND_ARGS_RE = re.compile(r"<command-args>\s*(.*?)\s*</command-args>", re.DOTALL)
_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)

_STEP_LABELS = {
    "bash": "Ran a command",
    "shell": "Ran a command",
    "exec": "Ran a command",
    "run_command": "Ran a command",
    "run_shell_command": "Ran a command",
    "read": "Read a file",
    "read_file": "Read a file",
    "view_file": "Read a file",
    "edit": "Edited a file",
    "edit_file": "Edited a file",
    "replace": "Edited a file",
    "write": "Wrote a file",
    "write_file": "Wrote a file",
    "write_to_file": "Wrote a file",
    "grep": "Searched files",
    "glob": "Searched files",
    "grep_search": "Searched files",
    "websearch": "Searched the web",
    "web_search": "Searched the web",
    "search_web": "Searched the web",
    "webfetch": "Read a web page",
    "agent": "Started a helper",
    "task": "Started a helper",
    "invoke_subagent": "Started a helper",
}


def _step(name: Any) -> str:
    raw = str(name or "").strip()
    label = _STEP_LABELS.get(raw.lower())
    if label:
        return label
    # Names only. Arguments and output can hold private data.
    clean = re.sub(r"[^A-Za-z0-9 _.:-]", "", raw.replace("mcp__", "").replace("__", ": "))[:60].strip()
    return f"Used {clean}" if clean else "Used a tool"


def _message(role: str, text: str, timestamp: Any, steps: Optional[list[str]] = None) -> Optional[dict]:
    body = (text or "").strip()
    if not body and not steps:
        return None
    cut = len(body) > MAX_TEXT_CHARS
    return {
        "role": role,
        "text": body[:MAX_TEXT_CHARS] if cut else body,
        "truncated": cut,
        "steps": steps or [],
        "timestamp": timestamp if isinstance(timestamp, str) else "",
    }


def _join_text(content: Any) -> str:
    """Join visible text parts from a string or a list of ``{"text": ...}`` parts."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict) and isinstance(part.get("text"), str) and not part.get("thought"):
            parts.append(part["text"])
    return "\n".join(parts)


# Codex adds this line when it copies in a chat from another AI app.
_IMPORT_MARK = "<EXTERNAL SESSION IMPORTED>"


def _clean_user_text(text: str) -> str:
    command = _COMMAND_NAME_RE.search(text)
    if command:
        args = _COMMAND_ARGS_RE.search(text)
        return f"{command.group(1)} {args.group(1) if args else ''}".strip()
    return _HIDDEN_BLOCK_RE.sub("", text).strip()


def _claude_message(rec: dict) -> Optional[dict]:
    kind = rec.get("type")
    if kind not in ("user", "assistant") or rec.get("isSidechain") or rec.get("isMeta"):
        return None
    if rec.get("isCompactSummary"):
        return None
    msg = rec.get("message")
    if not isinstance(msg, dict):
        return None
    content = msg.get("content")
    if kind == "user":
        if isinstance(content, list):
            content = [p for p in content if isinstance(p, dict) and p.get("type") == "text"]
        text = _clean_user_text(_join_text(content))
        if text.startswith("[SYSTEM NOTIFICATION"):
            return None
        return _message("user", text, rec.get("timestamp"))
    if isinstance(content, str):
        return _message("assistant", content, rec.get("timestamp"))
    parts = [p for p in content if isinstance(p, dict)] if isinstance(content, list) else []
    text = _join_text([p for p in parts if p.get("type") == "text"])
    steps = [_step(p.get("name")) for p in parts if p.get("type") == "tool_use"]
    return _message("assistant", text, rec.get("timestamp"), steps)


def _codex_message(rec: dict) -> Optional[dict]:
    if rec.get("type") != "event_msg":
        return None
    payload = rec.get("payload")
    if not isinstance(payload, dict):
        return None
    ts, kind = rec.get("timestamp"), payload.get("type")
    # Older Codex versions wrote these two instead of item_completed.
    if kind == "user_message":
        return _message("user", str(payload.get("message") or ""), ts)
    if kind == "agent_message":
        text = str(payload.get("message") or "")
        return None if text.strip() == _IMPORT_MARK else _message("assistant", text, ts)
    if kind != "item_completed" or not isinstance(payload.get("item"), dict):
        return None
    item = payload["item"]
    what = item.get("type")
    if what == "UserMessage":
        return _message("user", _join_text(item.get("content")), ts)
    if what == "AgentMessage":
        return _message("assistant", _join_text(item.get("content")), ts)
    if what == "CommandExecution":
        return _message("assistant", "", ts, ["Ran a command"])
    if what == "FileChange":
        return _message("assistant", "", ts, ["Edited files"])
    if what == "WebSearch" or (what == "Extension" and "web" in str(item.get("kind"))):
        return _message("assistant", "", ts, ["Searched the web"])
    if what == "McpToolCall":
        return _message("assistant", "", ts, [_step(f"{item.get('server')}: {item.get('tool')}")])
    return None


def _antigravity_message(rec: dict) -> Optional[dict]:
    kind, ts = rec.get("type"), rec.get("created_at")
    content = rec.get("content") if isinstance(rec.get("content"), str) else ""
    if kind == "USER_INPUT":
        request = _USER_REQUEST_RE.search(content)
        return _message("user", request.group(1) if request else _clean_user_text(content), ts)
    if kind != "PLANNER_RESPONSE":
        return None
    calls = rec.get("tool_calls")
    steps = [_step(c.get("name")) for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []
    return _message("assistant", content, ts, steps)


def _gemini_cli_message(rec: dict) -> Optional[dict]:
    kind, ts = rec.get("type"), rec.get("timestamp")
    if kind == "user":
        return _message("user", _clean_user_text(_join_text(rec.get("content"))), ts)
    if kind != "gemini":
        return None
    calls = rec.get("toolCalls")
    steps = [_step(c.get("name")) for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []
    return _message("assistant", _join_text(rec.get("content")), ts, steps)


def _gemini_cli_records(rec: dict) -> Iterable[dict]:
    """Gemini CLI writes messages alone, in a list, or inside a ``$set`` update."""
    if rec.get("type") in ("user", "gemini"):
        yield rec
        return
    groups: list[Any] = [rec.get("messages")]
    if isinstance(rec.get("$set"), dict):
        groups.append(rec["$set"].get("messages"))
    for group in groups:
        if isinstance(group, list):
            yield from (m for m in group if isinstance(m, dict))


_PARSERS: dict[str, Callable[[dict], Optional[dict]]] = {
    "claude": _claude_message,
    "codex": _codex_message,
    "antigravity": _antigravity_message,
    "gemini-cli": _gemini_cli_message,
}


def _first_user_text(source: str, path: Path) -> str:
    parse = _PARSERS[source]
    for rec in _head_records(path):
        for sub in _gemini_cli_records(rec) if source == "gemini-cli" else (rec,):
            msg = parse(sub)
            if msg and msg["role"] == "user" and msg["text"]:
                return msg["text"]
    return ""


# ---------------------------------------------------------------------------
# Finding chats
# ---------------------------------------------------------------------------

# Facts that never change once written (first line, first message), by path.
_facts_cache: dict[str, dict] = {}
_FACTS_MAX = 500


def _facts(path: Path, build: Callable[[], dict]) -> dict:
    key = str(path)
    found = _facts_cache.get(key)
    if found is None:
        found = build()
        # A brand new chat may not have its first message yet, so ask again later.
        if found.get("title") or found.get("skip"):
            if len(_facts_cache) >= _FACTS_MAX:
                _facts_cache.clear()
            _facts_cache[key] = found
    return found


def _is_youros_folder(cwd: Optional[str]) -> bool:
    norm = f"{(cwd or '').replace(os.sep, '/').rstrip('/')}/"
    return any(mark in norm for mark in ("/.youros/", "/antigravity-chat/", "/.claude/worktrees/agent-"))


def _state(age: float, running: Optional[bool]) -> str:
    """working: writing now. open: used in the last 30 minutes. earlier: today."""
    if running is True and age <= RUNNING_STALE_SECONDS:
        return "working"
    if running is None and age <= WORKING_SECONDS:
        return "working"
    return "open" if age <= OPEN_SECONDS else "earlier"


def _title(text: Any) -> str:
    """Drop wrapper tags and a leading ``/plan`` so the title is what the person asked."""
    plain = re.sub(r"</?[A-Za-z_-]+>", " ", str(text or "")).strip()
    return _one_line(re.sub(r"^/plan\s+", "", plain))


def _reply_flags(source: str, store: Optional[str]) -> dict:
    """How yourOS can answer in this chat.

    resumable_in_place: the reply lands in the very same chat file.
    can_reply: yourOS can answer at all. Antigravity desktop chats are answered
    through a linked Antigravity CLI chat, because the desktop app owns its files.
    """
    if source in ("claude", "codex"):
        return {"resumable_in_place": True, "can_reply": True}
    if source == "antigravity":
        return {"resumable_in_place": store == "antigravity-cli", "can_reply": store in ("antigravity", "antigravity-cli")}
    return {"resumable_in_place": False, "can_reply": False}


def _row(
    source: str, chat_id: str, title: str, cwd: Optional[str], mtime: float, now: float,
    running: Optional[bool] = None, background: bool = False, store: Optional[str] = None,
) -> dict:
    age = max(0.0, now - mtime)
    ag_store = store if source == "antigravity" else None
    return {
        "key": f"{source}:{chat_id}",
        "source": source,
        "id": chat_id,
        "provider": _PROVIDER[source],
        "app": _APP[source],
        "title": _title(title),
        "project": Path(cwd).name if cwd else "",
        "cwd": cwd or "",
        "last_active_at": _iso(mtime),
        "age_seconds": int(age),
        "state": _state(age, running),
        "background": background,
        "antigravity_store": ag_store,
        "open_in_app": False,
        "owned_by_process": False,
        "running": running,
        **_reply_flags(source, ag_store),
    }


def _claude_root() -> Path:
    return _home() / ".claude" / "projects"


def _claude_build(path: Path, chat_id: str) -> dict:
    first = next((r for r in _head_records(path) if r.get("type") == "user" and r.get("cwd")), {})
    scripted = first.get("entrypoint") == "sdk-cli"
    return {
        "cwd": first.get("cwd"),
        "background": scripted,
        # yourOS gives its own Claude chats a version 5 id. Claude Code uses random ones.
        "skip": bool(first) and scripted and chat_id[14:15] == "5",
        "title": _first_user_text("claude", path),
    }


def _find_claude(now: float, window: float = WINDOW_SECONDS) -> list[dict]:
    rows = []
    for folder in _scandir(_claude_root()):
        if not folder.is_dir() or "-worktrees-agent-" in folder.name:
            continue
        for entry in _scandir(Path(folder.path)):
            chat_id, ext = os.path.splitext(entry.name)
            if ext != ".jsonl" or not _UUID_TAIL_RE.fullmatch(chat_id):
                continue
            mtime = entry.stat().st_mtime
            if now - mtime > window:
                continue
            path = Path(entry.path)
            facts = _facts(path, lambda path=path, chat_id=chat_id: _claude_build(path, chat_id))
            if facts.get("skip") or _is_youros_folder(facts.get("cwd")):
                continue
            tail = _tail_records(path)
            named = next(
                (r.get("customTitle") or r.get("aiTitle") for r in reversed(tail)
                 if r.get("type") in ("custom-title", "ai-title")), None,
            )
            rows.append(_row("claude", chat_id, named or facts.get("title", ""), facts.get("cwd"),
                             mtime, now, background=bool(facts.get("background"))))
    return rows


def _codex_root() -> Path:
    return _home() / ".codex" / "sessions"


def _codex_files() -> Iterable[os.DirEntry]:
    for year in _scandir(_codex_root()):
        for month in _scandir(Path(year.path)) if year.is_dir() else ():
            for day in _scandir(Path(month.path)) if month.is_dir() else ():
                for entry in _scandir(Path(day.path)) if day.is_dir() else ():
                    if entry.name.startswith("rollout-") and entry.name.endswith(".jsonl"):
                        yield entry


def _codex_titles() -> dict[str, str]:
    titles = {}
    for rec in _tail_records(_home() / ".codex" / "session_index.jsonl", 1024 * 1024):
        if isinstance(rec.get("id"), str) and isinstance(rec.get("thread_name"), str):
            titles[rec["id"]] = rec["thread_name"]
    return titles


def _codex_running(tail: list[dict]) -> Optional[bool]:
    for rec in reversed(tail):
        payload = rec.get("payload")
        kind = payload.get("type") if isinstance(payload, dict) else None
        if rec.get("type") == "event_msg" and kind in ("task_complete", "turn_aborted"):
            return False
        if rec.get("type") == "event_msg" and kind == "task_started":
            return True
    return None


def _codex_is_untouched_copy(tail: list[dict]) -> bool:
    """True for a chat Codex copied from another app that nobody has continued since."""
    for rec in reversed(tail):
        payload = rec.get("payload")
        if isinstance(payload, dict) and str(payload.get("message") or "").strip() == _IMPORT_MARK:
            return True
        if _codex_message(rec):
            return False
    return False


def _codex_build(path: Path) -> dict:
    meta = next((r.get("payload") for r in _head_records(path) if r.get("type") == "session_meta"), None)
    meta = meta if isinstance(meta, dict) else {}
    helper = isinstance(meta.get("source"), dict) or meta.get("thread_source") not in (None, "user")
    return {
        "cwd": meta.get("cwd"),
        "background": meta.get("source") == "exec" or meta.get("originator") == "codex_exec",
        "skip": helper,
        "title": _first_user_text("codex", path),
    }


def _find_codex(now: float, window: float = WINDOW_SECONDS) -> list[dict]:
    rows = []
    titles: Optional[dict[str, str]] = None
    for entry in _codex_files():
        mtime = entry.stat().st_mtime
        tail_id = _UUID_TAIL_RE.search(entry.name[: -len(".jsonl")])
        if now - mtime > window or not tail_id:
            continue
        path, chat_id = Path(entry.path), tail_id.group(1)
        facts = _facts(path, lambda path=path: _codex_build(path))
        if facts.get("skip") or _is_youros_folder(facts.get("cwd")):
            continue
        tail = _tail_records(path)
        if _codex_is_untouched_copy(tail):
            continue
        if titles is None:
            titles = _codex_titles()
        rows.append(_row("codex", chat_id, titles.get(chat_id) or facts.get("title", ""), facts.get("cwd"),
                         mtime, now, _codex_running(tail), bool(facts.get("background"))))
    return rows


def _antigravity_roots() -> list[Path]:
    return [_home() / ".gemini" / name for name in ("antigravity", "antigravity-cli")]


def _antigravity_log(root: Path, chat_id: str) -> Path:
    return root / "brain" / chat_id / ".system_generated" / "logs" / "transcript.jsonl"


def _antigravity_summaries(root: Path, now: float, window: float) -> list[tuple]:
    db = root / "conversation_summaries.db"
    if not db.is_file():
        return []
    cutoff = datetime.fromtimestamp(max(0.0, now - window), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=0.5)
    try:
        return conn.execute(
            "SELECT conversation_id, title, preview, workspace_uris, status FROM conversation_summaries "
            "WHERE last_modified_time >= ? AND parent_conversation_id = '' AND killed = 0 "
            "ORDER BY last_modified_time DESC LIMIT 2000",
            (cutoff,),
        ).fetchall()
    finally:
        conn.close()


def _antigravity_cwd(raw_uris: str, log: Path) -> Optional[str]:
    try:
        uris = json.loads(raw_uris) if raw_uris else []
    except ValueError:
        uris = []
    if isinstance(uris, list) and uris and isinstance(uris[0], str):
        return unquote(uris[0].removeprefix("file://")) or None
    from services.usage_adapters.antigravity import _sniff_best_effort_cwd

    return _sniff_best_effort_cwd(log)


def _find_antigravity(now: float, window: float = WINDOW_SECONDS) -> list[dict]:
    rows = []
    for root in _antigravity_roots():
        for chat_id, title, preview, uris, status in _antigravity_summaries(root, now, window):
            log = _antigravity_log(root, str(chat_id))
            if not _ID_RE.match(str(chat_id)) or _is_youros_folder(str(uris).strip('[]"')):
                continue
            if str(preview).startswith("System: You are yourOS"):
                continue
            try:
                mtime = log.stat().st_mtime
            except OSError:
                continue
            facts = _facts(log, lambda log=log, uris=uris: {
                "cwd": _antigravity_cwd(str(uris or ""), log), "title": _first_user_text("antigravity", log),
            })
            rows.append(_row("antigravity", chat_id, title or facts.get("title") or preview, facts.get("cwd"),
                             mtime, now, str(status).endswith("_RUNNING"), store=root.name))
    return rows


def _gemini_cli_root() -> Path:
    return _home() / ".gemini" / "tmp"


def _gemini_cli_files() -> Iterable[Path]:
    for project in _scandir(_gemini_cli_root()):
        if not project.is_dir():
            continue
        files = {Path(e.path) for e in _scandir(Path(project.path) / "chats") if e.name.startswith("session-")}
        for path in files:
            # Newer versions keep a .jsonl beside the old .json. Show that chat once.
            if path.suffix == ".jsonl" or (path.suffix == ".json" and path.with_suffix(".jsonl") not in files):
                yield path


def _gemini_cli_header(path: Path) -> dict:
    if path.suffix == ".json":
        try:
            if path.stat().st_size > MAX_JSON_DOC_BYTES:
                return {}
            return _loads(path.read_bytes()) or {}
        except OSError:
            return {}
    return next((r for r in _head_records(path) if r.get("sessionId")), {})


def _find_gemini_cli(now: float, window: float = WINDOW_SECONDS) -> list[dict]:
    from services.runtime_sessions import _is_supervised_gemini_worktree_or_api, _read_gemini_project_root

    rows = []
    for path in _gemini_cli_files():
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if now - mtime > window:
            continue

        def build(path: Path = path) -> dict:
            header, project = _gemini_cli_header(path), path.parent.parent
            cwd = _read_gemini_project_root(project)
            first = next((m for m in map(_gemini_cli_message, _gemini_cli_records(header)) if m and m["role"] == "user"), None)
            return {
                "id": header.get("sessionId"),
                "cwd": cwd,
                "skip": _is_supervised_gemini_worktree_or_api(cwd, project.name) or header.get("kind") == "subagent",
                "title": first["text"] if first else _first_user_text("gemini-cli", path),
            }

        facts = _facts(path, build)
        chat_id = facts.get("id")
        if facts.get("skip") or _is_youros_folder(facts.get("cwd")) or not _ID_RE.match(str(chat_id or "")):
            continue
        rows.append(_row("gemini-cli", chat_id, facts.get("title", ""), facts.get("cwd"), mtime, now))
    return rows


_FINDERS: dict[str, Callable[[float, float], list[dict]]] = {
    "claude": _find_claude,
    "codex": _find_codex,
    "antigravity": _find_antigravity,
    "gemini-cli": _find_gemini_cli,
}

_list_lock = threading.Lock()
_list_cache: Optional[tuple[float, Path, float, dict]] = None

_read_lock = threading.Lock()
_READ_CACHE_MAX = 64
_read_cache: OrderedDict[
    tuple[str, str, Optional[int], int],
    tuple[tuple[str, int, int], dict],
] = OrderedDict()


def reset_cache() -> None:
    global _list_cache
    with _list_lock:
        _list_cache = None
        _facts_cache.clear()
    with _read_lock:
        _read_cache.clear()


def list_chats(now: Optional[float] = None, window: float = WINDOW_SECONDS) -> dict:
    """Return the chats used within ``window`` seconds, newest first.

    One app failing never hides the others.
    """
    global _list_cache
    with _list_lock:
        home = _home()
        if now is None and _list_cache and _list_cache[1:3] == (home, window):
            if time.monotonic() - _list_cache[0] < LIST_TTL_SECONDS:
                return _list_cache[3]
        ref = time.time() if now is None else now
        chats: list[dict] = []
        unavailable: list[str] = []
        for source, find in _FINDERS.items():
            try:
                chats.extend(find(ref, window))
            except Exception:  # noqa: BLE001 - another company's format can change any day
                logger.warning("Could not list %s chats", _APP[source], exc_info=True)
                unavailable.append(_APP[source])
        # No title means no message a person would recognize yet.
        chats = [c for c in chats if c["title"]]
        chats = list({c["key"]: c for c in sorted(chats, key=lambda c: c["last_active_at"])}.values())
        order = {"working": 0, "open": 1, "earlier": 2}
        chats.sort(key=lambda c: (order[c["state"]], c["age_seconds"]))
        result = {"chats": chats, "unavailable": unavailable}
        # Only the everyday list is asked for again and again.
        if now is None and window == WINDOW_SECONDS:
            _list_cache = (time.monotonic(), home, window, result)
        return result


def live_claude_owners(sessions: Iterable[dict]) -> dict[str, dict]:
    return {
        str(s.get("session_id") or s.get("id")): s
        for s in sessions if s.get("runtime") == "claude" and s.get("pid")
    }


def apply_live_claude(chat: dict, owners: dict[str, dict]) -> dict:
    owner = owners.get(chat["id"]) if chat["source"] == "claude" else None
    if not owner:
        return chat
    busy = owner.get("status") != "idle"
    return {
        **chat,
        "state": "working" if busy else "open",
        "running": busy,
        "open_in_app": owner.get("kind") != "background",
        "owned_by_process": True,
    }


def with_live_claude(result: dict, sessions: Iterable[dict]) -> dict:
    """An idle or busy process is better evidence than the last write time."""
    owners = live_claude_owners(sessions)
    chats = [apply_live_claude(chat, owners) for chat in result["chats"]]
    order = {"working": 0, "open": 1, "earlier": 2}
    chats.sort(key=lambda c: (order[c["state"]], c["age_seconds"]))
    return {**result, "chats": chats}


# ---------------------------------------------------------------------------
# Reading one chat
# ---------------------------------------------------------------------------


def _locate(source: str, chat_id: str) -> Path:
    if source not in SOURCES or not _ID_RE.match(chat_id or ""):
        raise ChatNotFound
    candidates: list[tuple[Path, Path]] = []
    if source == "claude":
        root = _claude_root()
        candidates = [(root, Path(d.path) / f"{chat_id}.jsonl") for d in _scandir(root) if d.is_dir()]
    elif source == "codex":
        root = _codex_root()
        candidates = [(root, Path(e.path)) for e in _codex_files() if e.name.endswith(f"-{chat_id}.jsonl")]
    elif source == "antigravity":
        candidates = [(root / "brain", _antigravity_log(root, chat_id)) for root in _antigravity_roots()]
    else:
        root = _gemini_cli_root()
        candidates = [
            (root, p) for p in _gemini_cli_files()
            if chat_id[:8] in p.name and _gemini_cli_header(p).get("sessionId") == chat_id
        ]
    for root, path in candidates:
        real = _inside(root, path)
        if real:
            return real
    raise ChatNotFound


def _parse_line(source: str, raw: bytes, offset: int) -> list[dict]:
    rec = _loads(raw)
    if rec is None:
        return []
    out = []
    subs = _gemini_cli_records(rec) if source == "gemini-cli" else (rec,)
    for index, sub in enumerate(subs):
        try:
            msg = _PARSERS[source](sub)
        except Exception:  # noqa: BLE001 - skip one odd record, keep the chat
            logger.debug("Skipped an unreadable %s record", source, exc_info=True)
            continue
        if msg:
            own_id = sub.get("id") if source == "gemini-cli" else None
            out.append({"key": str(own_id or f"{offset}.{index}"), "at": offset, **msg})
    return out


def _page_start(messages: list[dict], limit: int) -> int:
    """Index where the last *limit* messages with words begin. Steps ride along for free."""
    words = 0
    for index in range(len(messages) - 1, -1, -1):
        words += bool(messages[index]["text"])
        if words >= limit or len(messages) - index >= MAX_PAGE_MESSAGES:
            return index
    return 0


def _page_full(messages: list[dict], limit: int) -> bool:
    return len(messages) >= MAX_PAGE_MESSAGES or sum(bool(m["text"]) for m in messages) >= limit


def _read_json_doc(path: Path, before: Optional[int], limit: int) -> tuple[list[dict], Optional[int]]:
    if path.stat().st_size > MAX_JSON_DOC_BYTES:
        raise ChatNotFound
    messages = _parse_line("gemini-cli", path.read_bytes(), 0)
    end = len(messages) if before is None else min(before, len(messages))
    start = max(0, end - limit)
    return messages[start:end], start or None


def _read_jsonl_back(source: str, path: Path, before: Optional[int], limit: int) -> tuple[list[dict], Optional[int]]:
    """Read whole lines backwards from *before* (a line start) until *limit* messages."""
    messages: list[dict] = []
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        end = size if before is None else min(max(before, 0), size)
        budget = MAX_READ_BYTES
        while end > 0 and budget > 0 and not _page_full(messages, limit):
            start = max(0, end - CHUNK_BYTES)
            fh.seek(start)
            data = fh.read(end - start)
            budget -= len(data)
            if start > 0:
                newline = data.find(b"\n")
                # One line longer than the chunk (often a pasted picture): widen until it fits.
                while (newline < 0 or newline == len(data) - 1) and start > 0 and budget > 0:
                    start = max(0, start - CHUNK_BYTES)
                    fh.seek(start)
                    data = fh.read(end - start)
                    budget -= CHUNK_BYTES
                    newline = data.find(b"\n")
                if start > 0:
                    if newline < 0 or newline == len(data) - 1:
                        end = start  # Too long to show. Step over this part of it.
                        continue
                    start += newline + 1
                    data = data[newline + 1:]
            found: list[dict] = []
            offset = start
            for raw in data.split(b"\n"):
                if raw.strip():
                    found.extend(_parse_line(source, raw, offset))
                offset += len(raw) + 1
            messages = found + messages
            end = start
    if _page_full(messages, limit):
        # Trim to the page size, but never split messages that share one line.
        cut = messages[_page_start(messages, limit)]["at"]
        messages = [m for m in messages if m["at"] >= cut]
        end = cut
    return messages, end or None


def _copy_chat_result(result: dict) -> dict:
    return {
        **result,
        "messages": [
            {**msg, "steps": list(msg["steps"])}
            for msg in result["messages"]
        ],
    }


def chat_context(source: str, chat_id: str, *, path: Optional[Path] = None) -> dict:
    """Recheck activity on each read, even when the messages themselves are cached."""
    path = path or _locate(source, chat_id)
    try:
        mtime = path.stat().st_mtime
    except OSError as exc:
        raise ChatNotFound from exc
    running = store = brain_dir = None
    facts = {}
    if source == "claude":
        facts = _facts(path, lambda: _claude_build(path, chat_id))
    elif source == "codex":
        facts = _facts(path, lambda: _codex_build(path))
        running = _codex_running(_tail_records(path))
    elif source == "antigravity":
        brain_dir = path.parents[2]
        root = brain_dir.parent.parent
        store = root.name
        db = root / "conversation_summaries.db"
        try:
            with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=0.5)) as conn:
                row = conn.execute(
                    "SELECT title, workspace_uris, status FROM conversation_summaries "
                    "WHERE conversation_id = ? AND parent_conversation_id = '' AND killed = 0",
                    (chat_id,),
                ).fetchone()
        except sqlite3.Error:
            row = None
        if row:
            title, uris, status = row
            # Resume only in a workspace named by the app, never a path
            # inferred from a user prompt or a model's tool arguments.
            facts = {"title": title, "cwd": _antigravity_cwd(uris, path) if "file://" in (uris or "") else None}
            if status in ("CASCADE_RUN_STATUS_IDLE", "CASCADE_RUN_STATUS_RUNNING"):
                running = status == "CASCADE_RUN_STATUS_RUNNING"
    result = _row(source, chat_id, facts.get("title"), facts.get("cwd"), mtime, time.time(),
                  running, bool(facts.get("background")), store)
    if brain_dir:
        result["brain_dir"] = str(brain_dir)
    if facts.get("skip") or _is_youros_folder(facts.get("cwd")):
        result["can_reply"] = False
    return result


def read_chat(source: str, chat_id: str, before: Optional[int] = None, limit: int = DEFAULT_LIMIT) -> dict:
    """Return the newest messages of one chat, or the page that ends at *before*."""
    path = _locate(source, chat_id)
    limit = max(1, min(limit, MAX_LIMIT))
    try:
        st = path.stat()
    except OSError as exc:
        raise ChatNotFound from exc
    context = chat_context(source, chat_id, path=path)
    signature = (str(path), st.st_mtime_ns, st.st_size)
    cache_key = (source, chat_id, before, limit)
    with _read_lock:
        cached = _read_cache.get(cache_key)
        if cached is not None and cached[0] == signature:
            _read_cache.move_to_end(cache_key)
            return {**context, **_copy_chat_result(cached[1])}
    try:
        if path.suffix == ".json":
            messages, earlier = _read_json_doc(path, before, limit)
        else:
            messages, earlier = _read_jsonl_back(source, path, before, limit)
    except OSError as exc:
        raise ChatNotFound from exc
    if source == "gemini-cli":
        # A "$set" update repeats earlier messages, so keep the last copy of each.
        messages = list({m["key"]: m for m in messages}.values())
    for msg in messages:
        msg.pop("at", None)
    result = {
        "source": source,
        "id": chat_id,
        "provider": _PROVIDER[source],
        "app": _APP[source],
        "messages": messages,
        "earlier": earlier,
    }
    with _read_lock:
        _read_cache[cache_key] = (signature, result)
        _read_cache.move_to_end(cache_key)
        while len(_read_cache) > _READ_CACHE_MAX:
            _read_cache.popitem(last=False)
    return {**context, **_copy_chat_result(result)}
