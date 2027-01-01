"""Unified extractor for native AI task checklists, changed files, artifacts, and background tasks.

Reads on-disk session logs and task checklists across:
- Antigravity: ``brain/<session_id>/task.md``, ``*.metadata.json``, user-facing artifacts,
  and ``.system_generated/logs/transcript.jsonl``
- Claude Code: ``~/.claude/projects/<slug>/<session_id>.jsonl``
- Codex: ``~/.codex/sessions/Y/M/D/rollout-*-<session_id>.jsonl``
- yourOS Chat: ``~/.youros/plans/chat/<sha256>/task.md``

Results are cached by ``(file_path, mtime_ns, size)`` plus sibling ``task.md``
``(mtime_ns, size)`` and artifact stat signatures so repeated polls stay sub-millisecond
and never serve stale data.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import unquote

from services import live_chats

logger = logging.getLogger(__name__)

SUPPORTED_SOURCES = ("antigravity", "claude", "codex", "youros")

_APP_LABELS: dict[str, str] = {
    "antigravity": "Antigravity",
    "claude": "Claude Code",
    "codex": "Codex",
    "youros": "yourOS Chat",
}

_DEFAULT_PROVIDERS: dict[str, str] = {
    "antigravity": "gemini",
    "claude": "claude",
    "codex": "codex",
    "youros": "claude",
}

_DOCUMENT_EXTS = frozenset({".md", ".txt", ".pdf"})
_MEDIA_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".webm"})
_EXCLUDED_BRAIN_DIRS = frozenset({".system_generated", ".user_uploaded", "scratch"})

_MAX_TASK_MD_BYTES = 1024 * 1024
_MAX_TRANSCRIPT_BYTES = 32 * 1024 * 1024
_CACHE_MAX_ENTRIES = 256

_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_WORKTREE_SUFFIX_RE = re.compile(r"/\.(?:claude|codex)/worktrees/[^/]+(?:/.*)?$")

# Checkbox formats:
#   - [x] 1. Foo (~2m)
#   - [x] Foo (~2m)
#   * [/] 2) Bar (`~3m`)
#   1. [ ] Baz (~1m)
_CHECKBOX_BULLET_RE = re.compile(r"^\s*[-*]\s*\[([ xX/])\]\s+(?:(\d+)[.)]\s+)?(.+?)\s*$")
_CHECKBOX_NUMBER_FIRST_RE = re.compile(r"^\s*(\d+)[.)]\s*\[([ xX/])\]\s+(.+?)\s*$")
_SUMMARY_LINE_RE = re.compile(
    r"^\s*(?:>\s*)?\*{0,2}(?:Summary|Progress)\*{0,2}\s*:\s*\*{0,2}(.+?)\s*$",
    re.IGNORECASE,
)
_TIME_TAG_RE = re.compile(r"\s*\(?`?~(\d+)m`?\)?\s*$")
_INLINE_TIME_TAG_RE = re.compile(r"\s*\(`?~(\d+)m`?\)")

_MARK_TO_STATUS: dict[str, str] = {
    " ": "pending",
    "/": "in_progress",
    "x": "completed",
    "X": "completed",
}
_STATUS_TO_MARK: dict[str, str] = {
    "pending": " ",
    "in_progress": "/",
    "completed": "x",
}

# Antigravity transcript regexes
_AG_BG_START_RE = re.compile(r"Tool is running as a background task with task id:\s*([^\s\r\n]+)")
_AG_BG_DESC_RE = re.compile(r"Task Description:\s*(.+)")
_AG_BG_LOG_RE = re.compile(r"Task logs are available at:\s*([^\s\r\n]+)")
_AG_BG_DONE_RE = re.compile(
    r"Task id\s+[\"']?([^\s\"']+)[\"']?\s+(?:finished|was cancel+ed) with result:",
    re.IGNORECASE,
)
_AG_CMD_CWD_RE = re.compile(r"Command Working Directory:\s*(/[^\n\r<\"']+)")
_AG_ACTIVE_WS_RE = re.compile(r"Active Workspaces:\s*\n-\s*(/[^\n\r<\"']+)")
_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)

# Claude background task regexes
_CLAUDE_BG_ID_RE = re.compile(r"Command running in background with ID:\s*([A-Za-z0-9_.-]+)")
_CLAUDE_NOTIF_BLOCK_RE = re.compile(r"<task-notification>(.*?)</task-notification>", re.DOTALL)
_CLAUDE_NOTIF_TASK_ID_RE = re.compile(r"<task-id>\s*(.*?)\s*</task-id>", re.DOTALL)
_CLAUDE_NOTIF_TOOL_ID_RE = re.compile(r"<tool-use-id>\s*(.*?)\s*</tool-use-id>", re.DOTALL)

_cache_lock = threading.Lock()
_session_cache: OrderedDict[tuple[str, str], tuple[tuple[Any, ...], dict[str, Any]]] = OrderedDict()


def reset_cache() -> None:
    """Clear all cached native AI task extractions."""
    with _cache_lock:
        _session_cache.clear()


def _home() -> Path:
    """Delegate home lookup through live_chats._home() so test fixtures stay isolated."""
    return live_chats._home()


def _default_youros_home() -> Path:
    """Resolve yourOS data directory without leaking into real Path.home() during unit tests."""
    env = os.environ.get("YOUROS_HOME") or os.environ.get("MYOS_DIR")
    if env:
        return Path(env).expanduser()
    return _home() / ".youros"


def _iso_from_mtime(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _file_sig(path: Optional[Path]) -> Optional[tuple[str, int, int]]:
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    if not os.path.isfile(path):
        return None
    return (str(path), st.st_mtime_ns, st.st_size)


def _one_line(text: str, limit: int = 120) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: limit - 3].rstrip() + "..."


def _clean_title(text: Any) -> str:
    plain = re.sub(r"</?[A-Za-z_-]+>", " ", str(text or "")).strip()
    plain = re.sub(r"^/plan\s+", "", plain).strip()
    return _one_line(plain, limit=90)


def _loads_dict(raw: str | bytes) -> Optional[dict[str, Any]]:
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def _normalize_status(raw: Any) -> str:
    val = str(raw or "pending").strip()
    low = val.lower().replace("-", "_")
    if val == "inProgress" or low in ("in_progress", "inprogress", "running", "active", "working"):
        return "in_progress"
    if low in ("completed", "complete", "done", "finished"):
        return "completed"
    if low in ("deleted", "removed", "canceled", "cancelled"):
        return "deleted"
    return "pending"


def _parse_subject_and_minutes(raw_subject: str) -> tuple[str, int]:
    cleaned = " ".join((raw_subject or "").split())[:600]
    m = _TIME_TAG_RE.search(cleaned)
    if m:
        minutes = max(1, int(m.group(1)))
        subj = cleaned[: m.start()].strip()
        return (subj or cleaned, minutes)
    m_inline = _INLINE_TIME_TAG_RE.search(cleaned)
    if m_inline:
        minutes = max(1, int(m_inline.group(1)))
        subj = (cleaned[: m_inline.start()] + cleaned[m_inline.end() :]).strip()
        subj = " ".join(subj.split())
        return (subj or cleaned, minutes)
    return (cleaned, 2)


def _line_count(text: Optional[str]) -> int:
    if not text:
        return 0
    return len(text.splitlines())


def _diff_line_counts(old_text: Optional[str], new_text: Optional[str]) -> tuple[int, int]:
    """Compute (+additions, -deletions) between two strings, ignoring unchanged context lines."""
    old_lines = (old_text or "").splitlines()
    new_lines = (new_text or "").splitlines()
    if not old_lines:
        return (len(new_lines), 0)
    if not new_lines:
        return (0, len(old_lines))
    if old_lines == new_lines:
        return (0, 0)
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    additions = 0
    deletions = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            additions += j2 - j1
        elif tag == "delete":
            deletions += i2 - i1
        elif tag == "replace":
            deletions += i2 - i1
            additions += j2 - j1
    return (additions, deletions)


def _unified_diff_counts(diff_text: Optional[str]) -> tuple[int, int]:
    if not diff_text:
        return (0, 0)
    additions = 0
    deletions = 0
    for line in diff_text.splitlines():
        if line.startswith(("+++ ", "--- ", "@@", "diff --git", "index ", "\\ No newline")):
            continue
        if line in ("+++", "---"):
            continue
        if line.startswith("+"):
            additions += 1
        elif line.startswith("-"):
            deletions += 1
    return (additions, deletions)


class _ChangedFilesTracker:
    """Accumulates per-file additions, deletions, and lifecycle status in order of first touch."""

    def __init__(self) -> None:
        self._by_path: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def record(self, path: Optional[str], status: str, additions: int, deletions: int) -> None:
        cleaned = (path or "").strip()
        if not cleaned:
            return
        add = max(0, int(additions))
        rem = max(0, int(deletions))
        existing = self._by_path.get(cleaned)
        if existing is None:
            self._by_path[cleaned] = {
                "path": cleaned,
                "status": status,
                "additions": add,
                "deletions": rem,
            }
            return
        existing["additions"] += add
        existing["deletions"] += rem
        if status == "deleted":
            existing["status"] = "deleted"
        elif existing["status"] == "deleted" and status in ("created", "modified"):
            existing["status"] = "modified"

    def to_summary(self) -> dict[str, Any]:
        files = list(self._by_path.values())
        return {
            "count": len(files),
            "additions": sum(f["additions"] for f in files),
            "deletions": sum(f["deletions"] for f in files),
            "files": files,
        }


def _record_fs_ops_changes(args: Any, tracker: _ChangedFilesTracker) -> None:
    """Extract file changes from an ostk fs_ops input payload (single operation or batch ops)."""
    if isinstance(args, str):
        args = _loads_dict(args)
    if not isinstance(args, dict):
        return

    ops_raw = args.get("ops")
    items: list[dict[str, Any]] = []
    if isinstance(ops_raw, list):
        items.extend(op for op in ops_raw if isinstance(op, dict))
    if isinstance(args.get("path"), str):
        items.append(args)

    for op_item in items:
        path = op_item.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        kind = str(op_item.get("op") or op_item.get("method") or "").strip().lower()
        if kind in ("mkdir", "dir.mkdir", "read", "file.read", "stat", "list"):
            continue
        if kind in ("rm", "delete", "remove", "file.delete", "file.rm", "unlink"):
            tracker.record(path, "deleted", 0, 0)
            continue

        has_old = "old_str" in op_item and op_item.get("old_str") is not None
        if has_old or kind in ("str_replace", "file.str_replace", "replace", "edit"):
            old_s = op_item.get("old_str") if isinstance(op_item.get("old_str"), str) else ""
            new_s = op_item.get("new_str") if isinstance(op_item.get("new_str"), str) else ""
            add, rem = _diff_line_counts(old_s, new_s)
            tracker.record(path, "modified", add, rem)
        elif "new_str" in op_item or "content" in op_item or kind in ("write", "file.write", "create"):
            body = op_item.get("new_str")
            if not isinstance(body, str):
                body = op_item.get("content") if isinstance(op_item.get("content"), str) else ""
            tracker.record(path, "created", _line_count(body), 0)


def _repo_root_from_git_marker(folder: Path) -> Path:
    git_marker = folder / ".git"
    if git_marker.is_file():
        try:
            txt = git_marker.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return folder
        if txt.startswith("gitdir:"):
            git_dir = Path(txt[len("gitdir:") :].strip())
            if git_dir.parent.name == "worktrees" and git_dir.parent.parent.name == ".git":
                return git_dir.parent.parent.parent
    return folder


def _canonicalize_repo_path(cwd: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Return ``(project_basename, canonical_repo_path)`` for a working directory hint."""
    raw = (cwd or "").strip().strip('"').strip("'")
    if not raw:
        return (None, None)
    if raw.startswith("file://"):
        raw = raw[len("file://") :]
    norm = raw.replace("\\", "/")
    norm = _WORKTREE_SUFFIX_RE.sub("", norm).rstrip("/")
    if not norm or norm == "/":
        return (None, None)
    if any(mark in f"{norm}/" for mark in ("/.youros/", "/antigravity-chat/", "/.gemini/antigravity")):
        return (None, None)

    home = _home()
    candidate = Path(norm)
    try:
        resolved = candidate.resolve() if candidate.exists() else candidate
    except OSError:
        resolved = candidate

    if resolved == home:
        return (None, None)

    # Walk up parents to find a git root if on disk, stopping before home or filesystem root.
    try:
        cur = resolved if (not resolved.exists() or resolved.is_dir()) else resolved.parent
        for anc in (cur, *cur.parents):
            if anc == home or anc == anc.parent:
                break
            if (anc / ".git").exists():
                git_root = _repo_root_from_git_marker(anc)
                try:
                    git_root = git_root.resolve()
                except OSError:
                    pass
                name = git_root.name or None
                return (name, str(git_root) if name else None)
    except OSError:
        pass

    target = resolved
    if target.exists() and target.is_file():
        target = target.parent
    name = target.name or None
    if not name or name.startswith("."):
        return (None, None)
    return (name, str(target))


def _synthesize_plan_markdown(title: str, todos: list[dict[str, Any]]) -> str:
    heading = title or "Task Plan"
    lines = [f"# Task: {heading}", ""]
    group = ""
    for idx, item in enumerate(todos, 1):
        item_group = str(item.get("group") or "")
        if item_group and item_group != group:
            group = item_group
            lines.append(f"## {group}")
        mark = _STATUS_TO_MARK.get(str(item.get("status") or "pending"), " ")
        lines.append(f"- [{mark}] {idx}. {item['subject']}")
    return "\n".join(lines) + "\n"


def _build_task_plan_dict(
    *,
    title: str,
    summary: Optional[str],
    todos: list[dict[str, Any]],
    markdown: str,
    path: Optional[str],
    updated_at: Optional[str],
) -> Optional[dict[str, Any]]:
    if not todos:
        return None
    total = len(todos)
    completed = sum(1 for t in todos if t["status"] == "completed")
    in_progress = sum(1 for t in todos if t["status"] == "in_progress")
    pending = total - completed - in_progress

    current_step: Optional[str] = None
    first_active = next((t for t in todos if t["status"] == "in_progress"), None)
    if first_active is not None:
        current_step = str(first_active.get("activeForm") or first_active["subject"])
    else:
        first_pending = next((t for t in todos if t["status"] == "pending"), None)
        if first_pending is not None:
            current_step = str(first_pending["subject"])

    return {
        "title": title or "Task Plan",
        "summary": summary,
        "total": total,
        "completed": completed,
        "in_progress": in_progress,
        "pending": pending,
        "current_step": current_step,
        "todos": todos,
        "markdown": markdown,
        "path": path,
        "updated_at": updated_at,
    }


def parse_task_markdown(
    markdown: str,
    *,
    default_title: str = "",
    path: Optional[str] = None,
    meta_summary: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Parse an Antigravity or yourOS ``task.md`` checklist (numbered and unnumbered)."""
    if not markdown or not markdown.strip():
        return None
    title = ""
    inline_summary: Optional[str] = None
    group = ""
    fenced = False
    todos: list[dict[str, Any]] = []

    for raw_line in markdown.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or not stripped:
            continue

        if raw_line.startswith("# ") and not title:
            raw_heading = raw_line[2:].strip()
            for prefix in ("Task Checklist:", "Task:"):
                if raw_heading.lower().startswith(prefix.lower()):
                    raw_heading = raw_heading[len(prefix) :].strip()
                    break
            title = raw_heading
            continue

        if raw_line.startswith("## "):
            group = raw_line[3:].strip()
            continue
        if raw_line.startswith("### ") and not group:
            group = raw_line[4:].strip()
            continue

        sum_match = _SUMMARY_LINE_RE.match(stripped)
        if sum_match and inline_summary is None:
            cand_sum = sum_match.group(1).strip()
            # Clean bold wrappers like "**Progress: 8 of 8 done.** Plan only." -> "8 of 8 done. Plan only."
            cand_sum = cand_sum.replace("**", "").strip()
            if cand_sum:
                inline_summary = cand_sum
            continue

        m_bullet = _CHECKBOX_BULLET_RE.match(raw_line)
        if m_bullet:
            mark, explicit_num, raw_subj = m_bullet.group(1), m_bullet.group(2), m_bullet.group(3)
            subj, minutes = _parse_subject_and_minutes(raw_subj)
            todos.append(
                {
                    "id": str(explicit_num or (len(todos) + 1)),
                    "subject": subj,
                    "status": _MARK_TO_STATUS[mark],
                    "group": group,
                    "minutes": minutes,
                    "activeForm": None,
                }
            )
            continue

        m_num = _CHECKBOX_NUMBER_FIRST_RE.match(raw_line)
        if m_num:
            explicit_num, mark, raw_subj = m_num.group(1), m_num.group(2), m_num.group(3)
            subj, minutes = _parse_subject_and_minutes(raw_subj)
            todos.append(
                {
                    "id": str(explicit_num),
                    "subject": subj,
                    "status": _MARK_TO_STATUS[mark],
                    "group": group,
                    "minutes": minutes,
                    "activeForm": None,
                }
            )

    summary = inline_summary if inline_summary else (meta_summary.strip() if isinstance(meta_summary, str) and meta_summary.strip() else None)
    return _build_task_plan_dict(
        title=title or default_title or "Task Plan",
        summary=summary,
        todos=todos,
        markdown=markdown,
        path=path,
        updated_at=updated_at,
    )


def _iter_jsonl_records(path: Optional[Path]) -> Iterable[dict[str, Any]]:
    if path is None:
        return
    try:
        st = path.stat()
        if not os.path.isfile(path) or path.is_symlink():
            return
        with open(path, "rb") as fh:
            if st.st_size > _MAX_TRANSCRIPT_BYTES:
                # Keep recent activity visible in large, image-heavy sessions.
                fh.seek(st.st_size - _MAX_TRANSCRIPT_BYTES)
                fh.readline()
            for raw_line in fh:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                obj = _loads_dict(stripped)
                if obj is not None:
                    yield obj
    except OSError:
        return


# ---------------------------------------------------------------------------
# Antigravity extractor
# ---------------------------------------------------------------------------


def _resolve_antigravity_paths(
    session_id: str,
    transcript_path: Optional[Path],
    antigravity_roots: Optional[list[Path]],
) -> tuple[Optional[Path], Optional[Path], list[Path]]:
    roots = (
        list(antigravity_roots)
        if antigravity_roots is not None
        else [_home() / ".gemini" / name for name in ("antigravity", "antigravity-cli")]
    )
    brain_dir: Optional[Path] = None

    if transcript_path is not None:
        if (
            transcript_path.parent.name == "logs"
            and transcript_path.parent.parent.name == ".system_generated"
        ):
            brain_dir = transcript_path.parent.parent.parent

    if brain_dir is None:
        for r in roots:
            for cand in (r / "brain" / session_id, r / session_id):
                if cand.is_dir() and not cand.is_symlink():
                    brain_dir = cand
                    break
            if brain_dir is not None:
                break

    resolved_transcript = transcript_path
    if resolved_transcript is None and brain_dir is not None:
        cand_log = brain_dir / ".system_generated" / "logs" / "transcript.jsonl"
        if cand_log.is_file():
            resolved_transcript = cand_log

    return (brain_dir, resolved_transcript, roots)


def _read_antigravity_db_meta(roots: list[Path], session_id: str) -> tuple[Optional[str], Optional[str]]:
    """Return ``(title, workspace_cwd)`` from ``conversation_summaries.db`` when present."""
    for root in roots:
        db = root / "conversation_summaries.db"
        if not db.is_file():
            continue
        try:
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=0.5)
            try:
                row = conn.execute(
                    "SELECT title, workspace_uris FROM conversation_summaries WHERE conversation_id = ? LIMIT 1",
                    (session_id,),
                ).fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            continue
        if row:
            raw_title, raw_uris = row
            cwd: Optional[str] = None
            try:
                uris = json.loads(raw_uris) if raw_uris else []
            except (ValueError, TypeError):
                uris = []
            if isinstance(uris, list) and uris and isinstance(uris[0], str):
                cwd = unquote(uris[0].removeprefix("file://")) or None
            title = str(raw_title).strip() if raw_title else None
            return (title, cwd)
    return (None, None)


def _artifact_label(filename: str) -> str:
    stem = Path(filename).stem
    words = re.sub(r"[_-]+", " ", stem).strip()
    return words.title() if words else filename


def _read_artifact_metadata(artifact_path: Path) -> tuple[Optional[str], Optional[str], Optional[bool]]:
    meta_path = Path(f"{artifact_path}.metadata.json")
    try:
        if meta_path.is_symlink() or not meta_path.is_file() or meta_path.stat().st_size > 128_000:
            return (None, None, None)
        obj = _loads_dict(meta_path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return (None, None, None)
    if not obj:
        return (None, None, None)
    summary = obj.get("summary")
    updated = obj.get("updatedAt")
    user_facing = obj.get("userFacing")
    return (
        summary.strip() if isinstance(summary, str) and summary.strip() else None,
        updated.strip() if isinstance(updated, str) and updated.strip() else None,
        user_facing if isinstance(user_facing, bool) else None,
    )


def _brain_artifacts_signature(brain_dir: Optional[Path]) -> tuple[tuple[str, int, int], ...]:
    if brain_dir is None or not brain_dir.is_dir():
        return ()
    sigs: list[tuple[str, int, int]] = []
    for cur_root, dirs, files in os.walk(brain_dir):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in _EXCLUDED_BRAIN_DIRS
        )
        root_path = Path(cur_root)
        for fname in sorted(files):
            if fname.startswith(".") or ".resolved" in fname:
                continue
            ext = Path(fname).suffix.lower()
            is_meta = fname.endswith(".metadata.json")
            if not is_meta and ext not in _DOCUMENT_EXTS and ext not in _MEDIA_EXTS:
                continue
            fpath = root_path / fname
            try:
                st = fpath.stat()
            except OSError:
                continue
            rel = fpath.relative_to(brain_dir).as_posix()
            sigs.append((rel, st.st_mtime_ns, st.st_size))
    return tuple(sigs)


def discover_antigravity_artifacts(brain_dir: Optional[Path]) -> list[dict[str, Any]]:
    if brain_dir is None or not brain_dir.is_dir():
        return []
    artifacts: list[dict[str, Any]] = []
    for cur_root, dirs, files in os.walk(brain_dir):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in _EXCLUDED_BRAIN_DIRS
        )
        root_path = Path(cur_root)
        for fname in sorted(files):
            if fname.startswith(".") or fname.endswith(".metadata.json") or ".resolved" in fname:
                continue
            fpath = root_path / fname
            ext = fpath.suffix.lower()
            if ext in _DOCUMENT_EXTS:
                category = "document"
            elif ext in _MEDIA_EXTS:
                category = "media"
            else:
                continue
            try:
                if fpath.is_symlink() or not fpath.is_file():
                    continue
                mtime = fpath.stat().st_mtime
            except OSError:
                continue
            summary, updated_at, user_facing = _read_artifact_metadata(fpath)
            if user_facing is False:
                continue
            rel_name = fpath.relative_to(brain_dir).as_posix()
            artifacts.append(
                {
                    "name": rel_name,
                    "label": _artifact_label(fpath.name),
                    "path": str(fpath),
                    "category": category,
                    "summary": summary,
                    "updated_at": updated_at or _iso_from_mtime(mtime),
                }
            )
    return artifacts


def _is_antigravity_internal_path(
    file_path: str,
    session_id: str,
    brain_dir: Optional[Path],
    roots: list[Path],
) -> bool:
    norm = file_path.replace("\\", "/")
    if f"/brain/{session_id}/" in norm:
        return True
    if "/.gemini/antigravity/brain/" in norm or "/.gemini/antigravity-cli/brain/" in norm:
        return True
    if brain_dir is not None:
        brain_norm = str(brain_dir).replace("\\", "/").rstrip("/") + "/"
        if norm.startswith(brain_norm):
            return True
    for r in roots:
        r_brain = str(r / "brain").replace("\\", "/").rstrip("/") + "/"
        if norm.startswith(r_brain):
            return True
    return False


def _extract_antigravity(
    session_id: str,
    brain_dir: Optional[Path],
    transcript_path: Optional[Path],
    roots: list[Path],
) -> dict[str, Any]:
    db_title, db_cwd = _read_antigravity_db_meta(roots, session_id)
    sniffed_cwd: Optional[str] = db_cwd
    first_user_title = ""

    tracker = _ChangedFilesTracker()
    pending_commands: list[tuple[str, str]] = []  # [(command_line, tool_summary)]
    bg_tasks: OrderedDict[str, dict[str, Any]] = OrderedDict()

    for rec in _iter_jsonl_records(transcript_path):
        rec_type = rec.get("type")
        content = rec.get("content") if isinstance(rec.get("content"), str) else ""

        if rec_type == "USER_INPUT":
            if sniffed_cwd is None:
                for rx in (_AG_CMD_CWD_RE, _AG_ACTIVE_WS_RE):
                    m_cwd = rx.search(content)
                    if m_cwd:
                        sniffed_cwd = m_cwd.group(1).strip()
                        break
            if not first_user_title:
                m_req = _USER_REQUEST_RE.search(content)
                raw_u = m_req.group(1) if m_req else content
                first_user_title = _clean_title(raw_u)

        elif rec_type == "PLANNER_RESPONSE" and rec.get("status") != "ERROR":
            calls = rec.get("tool_calls")
            if not isinstance(calls, list):
                continue
            for tc in calls:
                if not isinstance(tc, dict):
                    continue
                name = str(tc.get("name") or "").strip()
                args = tc.get("args") if tc.get("args") is not None else tc.get("arguments")
                if isinstance(args, str):
                    args = _loads_dict(args)
                if not isinstance(args, dict):
                    continue

                if name == "run_command":
                    cmd_line = str(args.get("CommandLine") or "").strip()
                    summary = str(args.get("toolSummary") or "Background command").strip()
                    pending_commands.append((cmd_line, summary))

                elif name == "manage_task":
                    action = str(args.get("Action") or args.get("action") or "").strip().lower()
                    target_id = str(args.get("TaskId") or args.get("task_id") or "").strip()
                    if action == "kill" and target_id:
                        bg_tasks.pop(target_id, None)

                elif name in ("write_file", "write_to_file"):
                    fpath = str(args.get("Path") or args.get("TargetFile") or "").strip()
                    if not fpath or isinstance(args.get("ArtifactMetadata"), dict):
                        continue
                    if _is_antigravity_internal_path(fpath, session_id, brain_dir, roots):
                        continue
                    body = args.get("Content")
                    if not isinstance(body, str):
                        body = args.get("CodeContent") if isinstance(args.get("CodeContent"), str) else ""
                    is_append = args.get("Append") is True
                    tracker.record(fpath, "modified" if is_append else "created", _line_count(body), 0)
                    if sniffed_cwd is None:
                        sniffed_cwd = str(Path(fpath).parent)

                elif name in ("edit_file", "replace_file_content", "multi_replace_file_content"):
                    fpath = str(args.get("Path") or args.get("TargetFile") or "").strip()
                    if not fpath or isinstance(args.get("ArtifactMetadata"), dict):
                        continue
                    if _is_antigravity_internal_path(fpath, session_id, brain_dir, roots):
                        continue
                    if isinstance(args.get("ReplacementChunks"), list):
                        add_total, del_total = 0, 0
                        for chunk in args["ReplacementChunks"]:
                            if isinstance(chunk, dict):
                                t_str = chunk.get("TargetContent") if isinstance(chunk.get("TargetContent"), str) else ""
                                r_str = chunk.get("ReplacementContent") if isinstance(chunk.get("ReplacementContent"), str) else ""
                                a_c, d_c = _diff_line_counts(t_str, r_str)
                                add_total += a_c
                                del_total += d_c
                        tracker.record(fpath, "modified", add_total, del_total)
                    else:
                        t_str = args.get("Target") if isinstance(args.get("Target"), str) else (
                            args.get("TargetContent") if isinstance(args.get("TargetContent"), str) else ""
                        )
                        r_str = args.get("Replacement") if isinstance(args.get("Replacement"), str) else (
                            args.get("ReplacementContent") if isinstance(args.get("ReplacementContent"), str) else ""
                        )
                        add, rem = _diff_line_counts(t_str, r_str)
                        tracker.record(fpath, "modified", add, rem)
                    if sniffed_cwd is None:
                        sniffed_cwd = str(Path(fpath).parent)

        elif rec_type == "GENERIC" and rec.get("status") == "RUNNING":
            m_bg = _AG_BG_START_RE.search(content)
            if m_bg:
                tid = m_bg.group(1).strip()
                m_desc = _AG_BG_DESC_RE.search(content)
                desc_cmd = m_desc.group(1).strip() if m_desc else ""
                m_log = _AG_BG_LOG_RE.search(content)
                log_path: Optional[str] = None
                if m_log:
                    raw_log = m_log.group(1).strip()
                    log_path = raw_log.removeprefix("file://") if raw_log else None

                chosen_summary = ""
                if pending_commands:
                    match_idx = next(
                        (
                            idx
                            for idx, (cmd, _sum) in enumerate(pending_commands)
                            if cmd and desc_cmd and (cmd == desc_cmd or cmd.startswith(desc_cmd) or desc_cmd.startswith(cmd))
                        ),
                        None,
                    )
                    if match_idx is not None:
                        _, chosen_summary = pending_commands.pop(match_idx)
                    else:
                        _, chosen_summary = pending_commands.pop(0)
                if not chosen_summary:
                    chosen_summary = "Background command"

                bg_tasks[tid] = {
                    "task_id": tid,
                    "summary": chosen_summary,
                    "status": "running",
                    "log_path": log_path,
                }

        elif rec_type == "SYSTEM_MESSAGE":
            if "finished with result:" in content or "was canceled with result:" in content or "was cancelled with result:" in content:
                for m_done in _AG_BG_DONE_RE.finditer(content):
                    bg_tasks.pop(m_done.group(1).strip(), None)
                for tracked_id in list(bg_tasks.keys()):
                    if tracked_id in content:
                        bg_tasks.pop(tracked_id, None)

    task_plan: Optional[dict[str, Any]] = None
    if brain_dir is not None:
        task_md_path = brain_dir / "task.md"
        try:
            meta_sum, meta_updated, visible = _read_artifact_metadata(task_md_path)
            if (visible is not False and task_md_path.is_file() and not task_md_path.is_symlink()
                    and task_md_path.stat().st_size <= _MAX_TASK_MD_BYTES):
                raw_md = task_md_path.read_text(encoding="utf-8", errors="replace")
                updated_at = meta_updated or _iso_from_mtime(task_md_path.stat().st_mtime)
                task_plan = parse_task_markdown(
                    raw_md,
                    default_title=db_title or first_user_title or "Task Plan",
                    path=str(task_md_path),
                    meta_summary=meta_sum,
                    updated_at=updated_at,
                )
        except OSError:
            task_plan = None

    artifacts = discover_antigravity_artifacts(brain_dir)
    project, repo_path = _canonicalize_repo_path(sniffed_cwd)
    title = db_title or (task_plan["title"] if task_plan else "") or first_user_title or session_id

    return {
        "key": f"antigravity:{session_id}",
        "source": "antigravity",
        "session_id": session_id,
        "app_label": _APP_LABELS["antigravity"],
        "provider": _DEFAULT_PROVIDERS["antigravity"],
        "project": project,
        "repo_path": repo_path,
        "title": title,
        "task_plan": task_plan,
        "changed_files": tracker.to_summary(),
        "artifacts": artifacts,
        "background_tasks": list(bg_tasks.values()),
    }


# ---------------------------------------------------------------------------
# Claude Code extractor
# ---------------------------------------------------------------------------


def _locate_claude_transcript(session_id: str) -> Optional[Path]:
    root = _home() / ".claude" / "projects"
    if not root.is_dir():
        return None
    try:
        for entry in os.scandir(root):
            if not entry.is_dir() or "-worktrees-agent-" in entry.name:
                continue
            cand = Path(entry.path) / f"{session_id}.jsonl"
            if live_chats._inside(root, cand):
                return cand
    except OSError:
        return None
    return None


def _extract_claude(session_id: str, transcript_path: Optional[Path]) -> dict[str, Any]:
    session_cwd: Optional[str] = None
    first_user_title = ""
    custom_title: Optional[str] = None
    last_plan_ts: Optional[str] = None

    seen_tool_ids: set[str] = set()
    next_task_seq = 1
    tasks_by_id: OrderedDict[str, dict[str, Any]] = OrderedDict()

    tracker = _ChangedFilesTracker()

    # Background tasks tracked by internal handle; aliases map both tool_use_id and backgroundTaskId -> handle.
    bg_entries: OrderedDict[str, dict[str, Any]] = OrderedDict()
    bg_alias_to_handle: dict[str, str] = {}
    stop_tool_to_target: dict[str, str] = {}

    def _remove_bg_by_alias(alias: Optional[str]) -> None:
        if not alias:
            return
        handle = bg_alias_to_handle.get(alias)
        if handle and handle in bg_entries:
            bg_entries.pop(handle, None)
            return
        for h_key, entry in list(bg_entries.items()):
            if entry["task_id"] == alias:
                bg_entries.pop(h_key, None)

    for rec in _iter_jsonl_records(transcript_path):
        if rec.get("isSidechain"):
            continue

        if isinstance(rec.get("cwd"), str) and rec["cwd"].strip():
            session_cwd = rec["cwd"].strip()

        rec_type = rec.get("type")
        rec_ts = rec.get("timestamp") if isinstance(rec.get("timestamp"), str) else None

        if rec_type in ("custom-title", "ai-title"):
            named = rec.get("customTitle") or rec.get("aiTitle")
            if isinstance(named, str) and named.strip():
                custom_title = _clean_title(named)
            continue

        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        content = msg.get("content")

        if rec_type == "assistant":
            parts = content if isinstance(content, list) else []
            for idx, part in enumerate(parts):
                if not isinstance(part, dict) or part.get("type") != "tool_use":
                    continue
                tu_id = str(part.get("id") or "").strip()
                if tu_id:
                    if tu_id in seen_tool_ids:
                        continue
                    seen_tool_ids.add(tu_id)

                t_name = str(part.get("name") or "").strip()
                inp = part.get("input") if isinstance(part.get("input"), dict) else {}

                if t_name == "TaskCreate":
                    tid = str(next_task_seq)
                    next_task_seq += 1
                    subj, minutes = _parse_subject_and_minutes(str(inp.get("subject") or ""))
                    active_form = (
                        inp["activeForm"].strip()
                        if isinstance(inp.get("activeForm"), str) and inp["activeForm"].strip()
                        else None
                    )
                    desc = (
                        inp["description"].strip()
                        if isinstance(inp.get("description"), str) and inp["description"].strip()
                        else None
                    )
                    tasks_by_id[tid] = {
                        "id": tid,
                        "subject": subj,
                        "description": desc,
                        "status": _normalize_status(inp.get("status") or "pending"),
                        "activeForm": active_form,
                        "group": "",
                        "minutes": minutes,
                    }
                    last_plan_ts = rec_ts or last_plan_ts

                elif t_name == "TaskUpdate":
                    tid = str(inp.get("taskId") or inp.get("id") or "").strip()
                    if tid in tasks_by_id:
                        raw_status = inp.get("status")
                        norm_st = _normalize_status(raw_status) if raw_status is not None else None
                        if norm_st == "deleted":
                            tasks_by_id.pop(tid, None)
                        else:
                            item = tasks_by_id[tid]
                            if norm_st in ("pending", "in_progress", "completed"):
                                item["status"] = norm_st
                            if isinstance(inp.get("subject"), str) and inp["subject"].strip():
                                subj, minutes = _parse_subject_and_minutes(inp["subject"])
                                item["subject"] = subj
                                item["minutes"] = minutes
                            if "activeForm" in inp and isinstance(inp.get("activeForm"), str):
                                item["activeForm"] = inp["activeForm"].strip() or None
                            if "description" in inp and isinstance(inp.get("description"), str):
                                item["description"] = inp["description"].strip() or None
                        last_plan_ts = rec_ts or last_plan_ts

                elif t_name == "TodoWrite":
                    raw_todos = inp.get("todos")
                    if isinstance(raw_todos, list):
                        tasks_by_id.clear()
                        for t_idx, raw_t in enumerate(raw_todos, 1):
                            if not isinstance(raw_t, dict):
                                continue
                            norm_st = _normalize_status(raw_t.get("status"))
                            if norm_st == "deleted":
                                continue
                            raw_label = raw_t.get("subject") or raw_t.get("content") or ""
                            if not isinstance(raw_label, str) or not raw_label.strip():
                                continue
                            subj, minutes = _parse_subject_and_minutes(raw_label)
                            active_form = (
                                raw_t["activeForm"].strip()
                                if isinstance(raw_t.get("activeForm"), str) and raw_t["activeForm"].strip()
                                else None
                            )
                            tid = str(raw_t.get("id") or t_idx)
                            tasks_by_id[tid] = {
                                "id": tid,
                                "subject": subj,
                                "status": norm_st,
                                "activeForm": active_form,
                                "group": "",
                                "minutes": minutes,
                            }
                        last_plan_ts = rec_ts or last_plan_ts

                elif t_name == "mcp__ostk__fs_ops":
                    _record_fs_ops_changes(inp, tracker)

                elif t_name == "Bash" and inp.get("run_in_background") is True:
                    handle = tu_id or f"bash-{len(bg_entries) + 1}-{idx}"
                    summary = str(inp.get("description") or "Background command").strip()
                    initial_id = str(inp.get("task_id") or handle)
                    bg_entries[handle] = {
                        "task_id": initial_id,
                        "summary": _one_line(summary),
                        "status": "running",
                        "log_path": None,
                    }
                    bg_alias_to_handle[handle] = handle
                    bg_alias_to_handle[initial_id] = handle

                elif t_name in ("TaskStop", "KillShell"):
                    stop_target = str(
                        inp.get("task_id") or inp.get("shell_id") or inp.get("tool_use_id") or ""
                    ).strip()
                    if tu_id and stop_target:
                        stop_tool_to_target[tu_id] = stop_target
                    _remove_bg_by_alias(stop_target)

        elif rec_type == "user":
            # Extract first user message title when plain text.
            raw_text_chunks: list[str] = []
            if isinstance(content, str):
                raw_text_chunks.append(content)
            elif isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    ptype = part.get("type")
                    if ptype == "text" and isinstance(part.get("text"), str):
                        raw_text_chunks.append(part["text"])
                    elif ptype == "tool_result":
                        t_ref = str(part.get("tool_use_id") or "").strip()
                        if t_ref in stop_tool_to_target:
                            _remove_bg_by_alias(stop_tool_to_target[t_ref])
                        p_content = part.get("content")
                        p_str = p_content if isinstance(p_content, str) else json.dumps(p_content or "")
                        if p_str:
                            raw_text_chunks.append(p_str)
                        m_bg_id = _CLAUDE_BG_ID_RE.search(p_str)
                        if m_bg_id and t_ref in bg_alias_to_handle:
                            bg_id = m_bg_id.group(1).strip()
                            handle = bg_alias_to_handle[t_ref]
                            if handle in bg_entries:
                                bg_entries[handle]["task_id"] = bg_id
                                bg_alias_to_handle[bg_id] = handle

            joined_user_text = "\n".join(raw_text_chunks)
            if (
                not first_user_title
                and not rec.get("isMeta")
                and not rec.get("isCompactSummary")
                and isinstance(content, (str, list))
            ):
                if isinstance(content, str) and "<task-notification>" not in content:
                    cand_title = _clean_title(content)
                    if cand_title and not cand_title.startswith("[SYSTEM NOTIFICATION"):
                        first_user_title = cand_title
                elif isinstance(content, list):
                    only_text = "\n".join(
                        p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)
                    )
                    if only_text and "<task-notification>" not in only_text:
                        cand_title = _clean_title(only_text)
                        if cand_title and not cand_title.startswith("[SYSTEM NOTIFICATION"):
                            first_user_title = cand_title

            # Background task completion via <task-notification>.
            if "<task-notification>" in joined_user_text:
                for m_notif in _CLAUDE_NOTIF_BLOCK_RE.finditer(joined_user_text):
                    block = m_notif.group(1)
                    m_tid = _CLAUDE_NOTIF_TASK_ID_RE.search(block)
                    m_tuid = _CLAUDE_NOTIF_TOOL_ID_RE.search(block)
                    matched_tag = False
                    if m_tid:
                        _remove_bg_by_alias(m_tid.group(1).strip())
                        matched_tag = True
                    if m_tuid:
                        _remove_bg_by_alias(m_tuid.group(1).strip())
                        matched_tag = True
                    if not matched_tag:
                        for alias in list(bg_alias_to_handle.keys()):
                            if alias and alias in block:
                                _remove_bg_by_alias(alias)

            # Inspect toolUseResult for file changes and background task metadata.
            tur = rec.get("toolUseResult")
            if isinstance(tur, dict):
                bg_id = tur.get("backgroundTaskId")
                if isinstance(bg_id, str) and bg_id.strip():
                    bg_id_clean = bg_id.strip()
                    out_path = (
                        tur["backgroundOutputPath"].strip()
                        if isinstance(tur.get("backgroundOutputPath"), str) and tur["backgroundOutputPath"].strip()
                        else None
                    )
                    # Link to matching tool_result's tool_use_id if available, else latest unlinked handle.
                    matched_handle: Optional[str] = None
                    if isinstance(content, list):
                        for part in content:
                            if isinstance(part, dict) and part.get("type") == "tool_result":
                                t_ref = str(part.get("tool_use_id") or "").strip()
                                if t_ref in bg_alias_to_handle:
                                    matched_handle = bg_alias_to_handle[t_ref]
                                    break
                    if matched_handle is None and bg_id_clean in bg_alias_to_handle:
                        matched_handle = bg_alias_to_handle[bg_id_clean]
                    if matched_handle and matched_handle in bg_entries:
                        bg_entries[matched_handle]["task_id"] = bg_id_clean
                        if out_path:
                            bg_entries[matched_handle]["log_path"] = out_path
                        bg_alias_to_handle[bg_id_clean] = matched_handle

                tur_type = tur.get("type")
                file_path = tur.get("filePath")
                if tur_type in ("create", "update") and isinstance(file_path, str) and file_path.strip():
                    patches = tur.get("structuredPatch")
                    add_lines = 0
                    del_lines = 0
                    has_hunks = False
                    if isinstance(patches, list) and patches:
                        for hunk in patches:
                            if not isinstance(hunk, dict) or not isinstance(hunk.get("lines"), list):
                                continue
                            has_hunks = True
                            for hline in hunk["lines"]:
                                if not isinstance(hline, str):
                                    continue
                                if hline.startswith("+") and not hline.startswith("+++"):
                                    add_lines += 1
                                elif hline.startswith("-") and not hline.startswith("---"):
                                    del_lines += 1
                    if tur_type == "create":
                        if not has_hunks:
                            body = tur.get("content") if isinstance(tur.get("content"), str) else ""
                            add_lines = _line_count(body)
                        tracker.record(file_path, "created", add_lines, del_lines)
                    else:
                        if not has_hunks and isinstance(tur.get("originalFile"), str) and isinstance(tur.get("content"), str):
                            add_lines, del_lines = _diff_line_counts(tur["originalFile"], tur["content"])
                        tracker.record(file_path, "modified", add_lines, del_lines)

    project, repo_path = _canonicalize_repo_path(session_cwd)
    title = custom_title or first_user_title or session_id
    todos = list(tasks_by_id.values())

    updated_at = last_plan_ts
    if updated_at is None and transcript_path is not None:
        try:
            updated_at = _iso_from_mtime(transcript_path.stat().st_mtime)
        except OSError:
            updated_at = None

    task_plan = (
        _build_task_plan_dict(
            title=title,
            summary=None,
            todos=todos,
            markdown=_synthesize_plan_markdown(title, todos),
            path=None,
            updated_at=updated_at,
        )
        if todos
        else None
    )

    return {
        "key": f"claude:{session_id}",
        "source": "claude",
        "session_id": session_id,
        "app_label": _APP_LABELS["claude"],
        "provider": _DEFAULT_PROVIDERS["claude"],
        "project": project,
        "repo_path": repo_path,
        "title": title,
        "task_plan": task_plan,
        "changed_files": tracker.to_summary(),
        "artifacts": [],
        "background_tasks": list(bg_entries.values()),
    }


# ---------------------------------------------------------------------------
# Codex extractor
# ---------------------------------------------------------------------------


def _locate_codex_transcript(session_id: str) -> Optional[Path]:
    codex_dir = _home() / ".codex"
    suffix = f"-{session_id}.jsonl"
    for sub in ("sessions", "archived_sessions"):
        base = codex_dir / sub
        if not base.is_dir():
            continue
        try:
            for found in base.rglob(f"rollout-*{suffix}"):
                if live_chats._inside(base, found):
                    return found
        except OSError:
            continue
    return None


def _read_codex_index_title(session_id: str) -> Optional[str]:
    idx_path = _home() / ".codex" / "session_index.jsonl"
    if not idx_path.is_file():
        return None
    found_title: Optional[str] = None
    for rec in _iter_jsonl_records(idx_path):
        if rec.get("id") == session_id and isinstance(rec.get("thread_name"), str) and rec["thread_name"].strip():
            found_title = _clean_title(rec["thread_name"])
    return found_title


def _parse_codex_plan_items(raw_plan: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_plan, list):
        return []
    todos: list[dict[str, Any]] = []
    for idx, step_obj in enumerate(raw_plan, 1):
        if not isinstance(step_obj, dict):
            continue
        raw_step = step_obj.get("step") or step_obj.get("subject") or step_obj.get("content") or ""
        if not isinstance(raw_step, str) or not raw_step.strip():
            continue
        status = _normalize_status(step_obj.get("status"))
        if status == "deleted":
            continue
        subj, minutes = _parse_subject_and_minutes(raw_step)
        todos.append(
            {
                "id": str(idx),
                "subject": subj,
                "status": status,
                "group": "",
                "minutes": minutes,
                "activeForm": None,
            }
        )
    return todos


def _extract_codex(session_id: str, transcript_path: Optional[Path]) -> dict[str, Any]:
    session_cwd: Optional[str] = None
    first_user_title = ""
    todos: list[dict[str, Any]] = []
    plan_summary: Optional[str] = None
    last_plan_ts: Optional[str] = None
    tracker = _ChangedFilesTracker()

    for rec in _iter_jsonl_records(transcript_path):
        rec_type = rec.get("type")
        rec_ts = rec.get("timestamp") if isinstance(rec.get("timestamp"), str) else None
        payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}

        if rec_type in ("session_meta", "turn_context"):
            cwd = payload.get("cwd")
            if isinstance(cwd, str) and cwd.strip():
                session_cwd = cwd.strip()

        elif rec_type == "response_item":
            name = payload.get("name") or rec.get("name")
            raw_args = (
                payload.get("arguments")
                if "arguments" in payload
                else (payload.get("input") if "input" in payload else rec.get("arguments"))
            )
            if name == "update_plan":
                args = _loads_dict(raw_args) if isinstance(raw_args, str) else raw_args
                if isinstance(args, dict) and isinstance(args.get("plan"), list):
                    todos = _parse_codex_plan_items(args["plan"])
                    expl = args.get("explanation")
                    if isinstance(expl, str) and expl.strip():
                        plan_summary = expl.strip()
                    last_plan_ts = rec_ts or last_plan_ts
            elif name == "mcp__ostk__fs_ops":
                _record_fs_ops_changes(raw_args, tracker)

        elif rec_type == "event_msg":
            p_type = payload.get("type")
            if p_type == "user_message" and not first_user_title:
                first_user_title = _clean_title(payload.get("message") or "")

            elif p_type in ("plan_update", "turn_plan_updated", "turn/plan/updated"):
                raw_plan = payload.get("plan")
                if raw_plan is None and isinstance(payload.get("params"), dict):
                    raw_plan = payload["params"].get("plan")
                if isinstance(raw_plan, list):
                    todos = _parse_codex_plan_items(raw_plan)
                    expl = payload.get("explanation")
                    if isinstance(expl, str) and expl.strip():
                        plan_summary = expl.strip()
                    last_plan_ts = rec_ts or last_plan_ts

            elif p_type == "item_completed" and isinstance(payload.get("item"), dict):
                item = payload["item"]
                i_type = item.get("type")
                if i_type == "UserMessage" and not first_user_title:
                    parts = item.get("content") if isinstance(item.get("content"), list) else []
                    txt = "\n".join(
                        p["text"]
                        for p in parts
                        if isinstance(p, dict) and isinstance(p.get("text"), str)
                    )
                    first_user_title = _clean_title(txt)

                elif i_type == "FileChange":
                    changes = item.get("changes")
                    if isinstance(changes, list):
                        for chg in changes:
                            if not isinstance(chg, dict):
                                continue
                            fpath = chg.get("path") or chg.get("file_path") or chg.get("filePath")
                            if not isinstance(fpath, str) or not fpath.strip():
                                continue
                            raw_kind = chg.get("kind")
                            if isinstance(raw_kind, dict):
                                kind_str = str(raw_kind.get("type") or "update").lower()
                            else:
                                kind_str = str(raw_kind or "update").lower()
                            if kind_str in ("add", "added", "create", "created"):
                                st_label = "created"
                            elif kind_str in ("delete", "deleted", "remove", "removed"):
                                st_label = "deleted"
                            else:
                                st_label = "modified"
                            diff_txt = chg.get("diff") or chg.get("patch") or ""
                            add_c, del_c = _unified_diff_counts(
                                diff_txt if isinstance(diff_txt, str) else ""
                            )
                            if add_c == 0 and del_c == 0 and st_label == "created":
                                fallback_body = chg.get("content") or chg.get("new_content")
                                if isinstance(fallback_body, str):
                                    add_c = _line_count(fallback_body)
                            tracker.record(fpath, st_label, add_c, del_c)

                elif i_type == "McpToolCall":
                    if (
                        item.get("server") == "ostk"
                        and item.get("tool") == "fs_ops"
                        and item.get("status") not in ("failed", "error")
                    ):
                        _record_fs_ops_changes(item.get("arguments"), tracker)

    project, repo_path = _canonicalize_repo_path(session_cwd)
    idx_title = _read_codex_index_title(session_id)
    title = idx_title or first_user_title or session_id

    updated_at = last_plan_ts
    if updated_at is None and transcript_path is not None:
        try:
            updated_at = _iso_from_mtime(transcript_path.stat().st_mtime)
        except OSError:
            updated_at = None

    task_plan = (
        _build_task_plan_dict(
            title=title,
            summary=plan_summary,
            todos=todos,
            markdown=_synthesize_plan_markdown(title, todos),
            path=None,
            updated_at=updated_at,
        )
        if todos
        else None
    )

    return {
        "key": f"codex:{session_id}",
        "source": "codex",
        "session_id": session_id,
        "app_label": _APP_LABELS["codex"],
        "provider": _DEFAULT_PROVIDERS["codex"],
        "project": project,
        "repo_path": repo_path,
        "title": title,
        "task_plan": task_plan,
        "changed_files": tracker.to_summary(),
        "artifacts": [],
        "background_tasks": [],
    }


# ---------------------------------------------------------------------------
# yourOS Chat extractor
# ---------------------------------------------------------------------------


def _resolve_youros_task_md(
    session_id: str,
    transcript_path: Optional[Path],
    youros_plans_root: Optional[Path],
) -> Path:
    if transcript_path is not None and transcript_path.is_file():
        return transcript_path
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    base = youros_plans_root if youros_plans_root is not None else (_default_youros_home() / "plans")
    candidates = [
        base / "chat" / digest / "task.md",
        base / digest / "task.md",
        base / "plans" / "chat" / digest / "task.md",
    ]
    if _SHA256_HEX_RE.fullmatch(session_id):
        candidates.extend(
            [
                base / "chat" / session_id / "task.md",
                base / session_id / "task.md",
            ]
        )
    for cand in candidates:
        if cand.is_file():
            return cand
    if base.name == "chat":
        return base / digest / "task.md"
    return base / "chat" / digest / "task.md"


def _read_youros_tab_meta(
    session_id: str, youros_plans_root: Optional[Path]
) -> tuple[Optional[str], str, Optional[str], Optional[str]]:
    """Return ``(tab_title, provider, project, repo_path)`` from ``chat_history.json`` when present."""
    yhome = (
        youros_plans_root.parent
        if (youros_plans_root is not None and youros_plans_root.name == "plans")
        else _default_youros_home()
    )
    hist_path = yhome / "chat_history.json"
    if not hist_path.is_file():
        return (None, "claude", None, None)
    try:
        if hist_path.stat().st_size > 10 * 1024 * 1024:
            return (None, "claude", None, None)
        data = _loads_dict(hist_path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return (None, "claude", None, None)
    if not data or not isinstance(data.get("tabs"), list):
        return (None, "claude", None, None)

    for tab in data["tabs"]:
        if not isinstance(tab, dict):
            continue
        tab_id = str(tab.get("id") or "")
        if tab_id != session_id and hashlib.sha256(tab_id.encode("utf-8")).hexdigest() != session_id:
            continue
        tab_name = str(tab.get("name") or "").strip() or None
        proj_hint, repo_hint = _canonicalize_repo_path(
            tab.get("repo_path") if isinstance(tab.get("repo_path"), str) else (
                tab.get("cwd") if isinstance(tab.get("cwd"), str) else None
            )
        )
        if not proj_hint and isinstance(tab.get("project"), str) and tab["project"].strip():
            proj_hint = tab["project"].strip()
        provider = "claude"
        msgs = tab.get("messages")
        if isinstance(msgs, list):
            for m in reversed(msgs):
                if not isinstance(m, dict):
                    continue
                providers = m.get("execution_providers")
                if isinstance(providers, list):
                    for p in providers:
                        p_low = str(p or "").lower()
                        if "gemini" in p_low or "antigravity" in p_low:
                            return (tab_name, "gemini", proj_hint, repo_hint)
                        if "codex" in p_low or "openai" in p_low:
                            return (tab_name, "codex", proj_hint, repo_hint)
                        if "claude" in p_low:
                            return (tab_name, "claude", proj_hint, repo_hint)
                mid = str(m.get("model_id") or "").lower()
                if "gemini" in mid:
                    return (tab_name, "gemini", proj_hint, repo_hint)
                if "codex" in mid or "gpt" in mid:
                    return (tab_name, "codex", proj_hint, repo_hint)
                if "claude" in mid:
                    return (tab_name, "claude", proj_hint, repo_hint)
        return (tab_name, provider, proj_hint, repo_hint)
    return (None, "claude", None, None)


def _extract_youros(
    session_id: str,
    task_md_path: Path,
    youros_plans_root: Optional[Path],
) -> dict[str, Any]:
    tab_title, provider, project, repo_path = _read_youros_tab_meta(session_id, youros_plans_root)
    task_plan: Optional[dict[str, Any]] = None
    try:
        if task_md_path.is_file() and not task_md_path.is_symlink() and task_md_path.stat().st_size <= _MAX_TASK_MD_BYTES:
            raw_md = task_md_path.read_text(encoding="utf-8", errors="replace")
            updated_at = _iso_from_mtime(task_md_path.stat().st_mtime)
            task_plan = parse_task_markdown(
                raw_md,
                default_title=tab_title or "Task Plan",
                path=str(task_md_path),
                updated_at=updated_at,
            )
    except OSError:
        task_plan = None

    title = (task_plan["title"] if task_plan else "") or tab_title or session_id
    return {
        "key": f"youros:{session_id}",
        "source": "youros",
        "session_id": session_id,
        "app_label": _APP_LABELS["youros"],
        "provider": provider,
        "project": project,
        "repo_path": repo_path,
        "title": title,
        "task_plan": task_plan,
        "changed_files": {"count": 0, "additions": 0, "deletions": 0, "files": []},
        "artifacts": [],
        "background_tasks": [],
    }


# ---------------------------------------------------------------------------
# Public API: extract_session_artifacts_and_tasks & list_native_ai_task_sessions
# ---------------------------------------------------------------------------


def extract_session_artifacts_and_tasks(
    source: str,
    session_id: str,
    transcript_path: Path | None = None,
    *,
    antigravity_roots: list[Path] | None = None,
    youros_plans_root: Path | None = None,
) -> dict[str, Any]:
    """Extract unified native task checklist, changed files, artifacts, and background tasks."""
    src = (source or "").strip().lower()
    if src not in SUPPORTED_SOURCES:
        raise ValueError(f"Unsupported native AI task source: {source!r}")
    sid = (session_id or "").strip()
    if not sid or "/" in sid or "\\" in sid or ".." in sid or not _SAFE_SESSION_ID_RE.match(sid):
        raise ValueError(f"Invalid session_id: {session_id!r}")

    if src == "antigravity":
        brain_dir, resolved_log, roots = _resolve_antigravity_paths(sid, transcript_path, antigravity_roots)
        task_md_path = (brain_dir / "task.md") if brain_dir is not None else None
        task_meta_path = (brain_dir / "task.md.metadata.json") if brain_dir is not None else None
        signature: tuple[Any, ...] = (
            tuple(str(r) for r in roots),
            _file_sig(resolved_log),
            _file_sig(task_md_path),
            _file_sig(task_meta_path),
            _brain_artifacts_signature(brain_dir),
        )
    elif src == "claude":
        resolved_log = transcript_path if transcript_path is not None else _locate_claude_transcript(sid)
        signature = (str(resolved_log or ""), _file_sig(resolved_log), None)
    elif src == "codex":
        resolved_log = transcript_path if transcript_path is not None else _locate_codex_transcript(sid)
        signature = (str(resolved_log or ""), _file_sig(resolved_log), None)
    else:  # youros
        task_md_path = _resolve_youros_task_md(sid, transcript_path, youros_plans_root)
        yhome = (
            youros_plans_root.parent
            if (youros_plans_root is not None and youros_plans_root.name == "plans")
            else _default_youros_home()
        )
        signature = (str(task_md_path), _file_sig(task_md_path), _file_sig(yhome / "chat_history.json"))

    cache_key = (src, sid)
    with _cache_lock:
        cached = _session_cache.get(cache_key)
        if cached is not None and cached[0] == signature:
            _session_cache.move_to_end(cache_key)
            return copy.deepcopy(cached[1])

    if src == "antigravity":
        result = _extract_antigravity(sid, brain_dir, resolved_log, roots)
    elif src == "claude":
        result = _extract_claude(sid, resolved_log)
    elif src == "codex":
        result = _extract_codex(sid, resolved_log)
    else:
        result = _extract_youros(sid, task_md_path, youros_plans_root)

    with _cache_lock:
        _session_cache[cache_key] = (signature, result)
        _session_cache.move_to_end(cache_key)
        while len(_session_cache) > _CACHE_MAX_ENTRIES:
            _session_cache.popitem(last=False)

    return copy.deepcopy(result)


def _discover_youros_chat_sessions_on_disk(
    youros_plans_root: Optional[Path],
    seen_keys: set[str],
) -> list[dict[str, Any]]:
    """Discover active yourOS chat task.md plans on disk not already listed in *chats*."""
    plans_base = youros_plans_root if youros_plans_root is not None else (_default_youros_home() / "plans")
    chat_plans_dir = plans_base if plans_base.name == "chat" else (plans_base / "chat")
    if not chat_plans_dir.is_dir():
        return []

    yhome = (
        plans_base.parent
        if plans_base.name == "plans"
        else (plans_base.parent.parent if plans_base.name == "chat" else _default_youros_home())
    )
    digest_to_tab_id: dict[str, str] = {}
    hist_path = yhome / "chat_history.json"
    if hist_path.is_file():
        try:
            data = _loads_dict(hist_path.read_text(encoding="utf-8", errors="replace"))
            if data and isinstance(data.get("tabs"), list):
                for tab in data["tabs"]:
                    if isinstance(tab, dict) and not tab.get("archived") and isinstance(tab.get("id"), str):
                        tid = tab["id"].strip()
                        if tid:
                            digest_to_tab_id[hashlib.sha256(tid.encode("utf-8")).hexdigest()] = tid
        except OSError:
            pass

    discovered: list[dict[str, Any]] = []
    try:
        entries = sorted(os.scandir(chat_plans_dir), key=lambda e: e.name)
    except OSError:
        return []

    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        tfile = Path(entry.path) / "task.md"
        if not tfile.is_file():
            continue
        sid = digest_to_tab_id.get(entry.name, entry.name)
        if not _SAFE_SESSION_ID_RE.match(sid):
            continue
        key = f"youros:{sid}"
        if key in seen_keys:
            continue
        discovered.append({"source": "youros", "id": sid, "transcript_path": str(tfile)})
    return discovered


def _matches_project_filter(session: dict[str, Any], project_filter: Optional[str]) -> bool:
    if project_filter is None or not project_filter.strip():
        return True
    pf = project_filter.strip()
    is_path_filter = ("/" in pf) or ("\\" in pf) or Path(pf).is_absolute()
    s_project = (session.get("project") or "").strip()
    s_repo = (session.get("repo_path") or "").strip()

    if is_path_filter:
        pf_name, pf_repo = _canonicalize_repo_path(pf)
        target_repo = (pf_repo or pf).rstrip("/\\")
        if s_repo:
            return s_repo.rstrip("/\\") == target_repo
        if pf_name and s_project:
            return s_project.lower() == pf_name.lower()
        return False

    pf_low = pf.lower()
    if s_project and s_project.lower() == pf_low:
        return True
    if s_repo and Path(s_repo).name.lower() == pf_low:
        return True
    return False


def _is_session_completed(session: dict[str, Any]) -> bool:
    plan = session.get("task_plan")
    if not isinstance(plan, dict):
        return False
    total = int(plan.get("total") or 0)
    completed = int(plan.get("completed") or 0)
    if total <= 0 or completed < total:
        return False
    if session.get("background_tasks"):
        return False
    return True


def list_native_ai_task_sessions(
    chats: list[dict],
    *,
    project_filter: str | None = None,
    include_completed_sessions: bool = False,
) -> list[dict]:
    """Extract and cache active/recent native AI task sessions across all supported AI apps."""
    seen_keys: set[str] = set()
    candidates: list[dict[str, Any]] = []

    for chat in chats or []:
        if not isinstance(chat, dict):
            continue
        source = str(chat.get("source") or "").strip().lower()
        if source not in SUPPORTED_SOURCES:
            continue
        sid = str(chat.get("id") or chat.get("session_id") or "").strip()
        if not sid or not _SAFE_SESSION_ID_RE.match(sid):
            continue
        key = f"{source}:{sid}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        candidates.append(chat)

    for extra_youros in _discover_youros_chat_sessions_on_disk(None, seen_keys):
        seen_keys.add(f"youros:{extra_youros['id']}")
        candidates.append(extra_youros)

    results: list[dict[str, Any]] = []
    for chat in candidates:
        source = str(chat.get("source") or "").strip().lower()
        sid = str(chat.get("id") or chat.get("session_id") or "").strip()
        raw_tpath = chat.get("transcript_path") or chat.get("path")
        tpath = Path(raw_tpath) if isinstance(raw_tpath, (str, Path)) and str(raw_tpath).strip() else None

        try:
            session = extract_session_artifacts_and_tasks(source, sid, tpath)
        except Exception:  # noqa: BLE001 - one malformed chat must never hide other sessions
            logger.debug("Skipping unreadable native AI task session %s:%s", source, sid, exc_info=True)
            continue

        # Fill in chat-level title/project/provider hints when transcript lacked them.
        chat_title = str(chat.get("title") or "").strip()
        if chat_title and (not session["title"] or session["title"] == sid):
            session["title"] = chat_title

        if session["repo_path"] is None and isinstance(chat.get("repo_path") or chat.get("cwd"), str):
            proj_name, canon_repo = _canonicalize_repo_path(chat.get("repo_path") or chat.get("cwd"))
            if canon_repo:
                session["repo_path"] = canon_repo
            if proj_name and not session["project"]:
                session["project"] = proj_name

        chat_project = str(chat.get("project") or "").strip()
        if not session["project"] and chat_project:
            session["project"] = chat_project

        chat_provider = str(chat.get("provider") or "").strip().lower()
        if chat_provider in ("gemini", "claude", "codex") and source == "youros":
            session["provider"] = chat_provider

        if session.get("task_plan") is None:
            continue
        if not include_completed_sessions and _is_session_completed(session):
            continue
        if not _matches_project_filter(session, project_filter):
            continue

        results.append(session)

    return results
