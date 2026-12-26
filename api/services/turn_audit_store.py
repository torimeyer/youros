"""Per-turn file change audit store for the chat audit / undo trail (->1400).

Lifecycle:
  turn_id = store.begin_turn(tab_id, repo_root)
      -> snapshot dirty files; record start time and repo_root
  ... chat turn runs; model edits files ...
  store.end_turn(turn_id, gen_table_path, repo_root)
      -> scan gen_table + direct tool writes; build diffs; persist; prune old records
  store.get_file_changes(turn_id) -> list[dict]
  store.undo_file(turn_id, path)   -> raises ConflictError if externally modified
  store.redo_file(turn_id, path)   -> raises ConflictError if externally modified after undo
  store.undo_all(turn_id)

Persistence: each turn's record is written atomically to
  <data_dir>/turn_audit/<turn_id>.json
so records survive a tab refresh or backend restart.

The data_dir defaults to ~/.youros/; tests override via MYOS_TURN_AUDIT_DIR env var
or by passing data_dir= directly.
"""

from __future__ import annotations

import contextvars
import difflib
import json
import mimetypes
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services.atomic_io import atomic_write_text
from services.youros_paths import youros_home

_DEFAULT_DATA_DIR = youros_home()
DATA_DIR = _DEFAULT_DATA_DIR

# Patterns for writers that indicate a model wrote the file during a chat turn.
_WRITER_PREFIXES = ("claude-code-", "myos-api-", "youros-api-")

_TURN_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$")

RETENTION_MAX_AGE_SECONDS = 14 * 24 * 3600
RETENTION_MAX_COMPLETED_TURNS = 200

# In-memory undo stack: turn_id -> {path -> post-turn content_after}.
_UNDO_STACKS: dict[str, dict[str, str]] = {}

# Per-task contextvar tracking the active (TurnAuditStore, turn_id) during a chat turn.
_ACTIVE_TURN_CTX: contextvars.ContextVar[Optional[tuple["TurnAuditStore", str]]] = (
    contextvars.ContextVar("youros_active_turn", default=None)
)


class ConflictError(Exception):
    """Raised when a file was externally modified after the turn or undo that changed it."""


def validate_turn_id(turn_id: str) -> str:
    """Validate turn_id against path traversal and invalid characters."""
    if (
        not isinstance(turn_id, str)
        or ".." in turn_id
        or not _TURN_ID_RE.match(turn_id)
    ):
        raise ValueError(f"Invalid turn_id: {turn_id!r}")
    return turn_id


def record_active_write(
    path: str | Path,
    content_before: Optional[str],
    content_after: str,
) -> bool:
    """Record a direct file write into whichever turn is active in this async context."""
    active = _ACTIVE_TURN_CTX.get()
    if active is None:
        return False
    store, turn_id = active
    store.record_direct_write(turn_id, path, content_before, content_after)
    return True


class TurnAuditStore:
    RETENTION_MAX_AGE_SECONDS = RETENTION_MAX_AGE_SECONDS
    RETENTION_MAX_COMPLETED_TURNS = RETENTION_MAX_COMPLETED_TURNS

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        env_dir = os.environ.get("MYOS_TURN_AUDIT_DIR")
        if data_dir is None and env_dir:
            data_dir = Path(env_dir)
        self._base = data_dir or _DEFAULT_DATA_DIR
        self._dir = self._base / "turn_audit"
        self._dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def begin_turn(self, tab_id: str, repo_root: Optional[Path] = None) -> str:
        """Start tracking a new turn. Returns the new turn_id (UUID)."""
        turn_id = str(uuid.uuid4())
        resolved_root = str(Path(repo_root).resolve()) if repo_root else None
        record: dict[str, Any] = {
            "turn_id": turn_id,
            "tab_id": tab_id,
            "repo_root": resolved_root,
            "start_time": time.time(),
            "start_ts": datetime.now(timezone.utc).isoformat(),
            "end_time": None,
            "before_snapshots": {},
            "direct_writes": {},
            "file_changes": [],
        }
        self._save(turn_id, record)

        if repo_root and (Path(repo_root) / ".git").exists():
            self._snapshot_dirty_files(turn_id, Path(repo_root), record)

        _ACTIVE_TURN_CTX.set((self, turn_id))
        return turn_id

    def record_direct_write(
        self,
        turn_id: str,
        path: str | Path,
        content_before: Optional[str],
        content_after: str,
        repo_root: Optional[Path] = None,
    ) -> None:
        """Record a direct write from tool_executor into an active turn record."""
        record = self._load(turn_id)
        if record is None:
            return
        path_str = str(Path(path))
        before_snapshots = record.setdefault("before_snapshots", {})
        direct_writes = record.setdefault("direct_writes", {})

        if path_str not in direct_writes:
            initial_before = before_snapshots.get(
                path_str, content_before if content_before is not None else ""
            )
            direct_writes[path_str] = {
                "content_before": initial_before,
                "content_after": content_after,
            }
            before_snapshots.setdefault(path_str, initial_before)
        else:
            direct_writes[path_str]["content_after"] = content_after

        if repo_root and not record.get("repo_root"):
            record["repo_root"] = str(Path(repo_root).resolve())

        self._save(turn_id, record)

    def record_active_write(
        self,
        path: str | Path,
        content_before: Optional[str],
        content_after: str,
    ) -> bool:
        """Convenience wrapper around module-level record_active_write."""
        return record_active_write(path, content_before, content_after)

    def _snapshot_dirty_files(
        self, turn_id: str, repo_root: Path, record: dict
    ) -> None:
        """Read and store the content of all uncommitted modified files."""
        import subprocess

        result = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(repo_root),
        )
        for line in result.stdout.splitlines():
            status = line[:2].strip()
            if status in ("M", "MM", "AM") and len(line) > 3:
                rel = line[3:].strip()
                abs_path = str(Path(repo_root) / rel)
                try:
                    content = Path(abs_path).read_text(errors="replace")
                    record["before_snapshots"][abs_path] = content
                except OSError:
                    pass
        self._save(turn_id, record)

    def _snapshot_file(self, turn_id: str, path: str, content: str) -> None:
        """Manually add a before-snapshot for a specific file. Used in tests."""
        record = self._load(turn_id)
        if record is None:
            return
        record["before_snapshots"][path] = content
        self._save(turn_id, record)

    def end_turn(
        self,
        turn_id: str,
        gen_table_path: Optional[Path] = None,
        repo_root: Optional[Path] = None,
    ) -> None:
        """Scan gen_table and recorded direct writes for files changed during this turn."""
        active = _ACTIVE_TURN_CTX.get()
        if active is not None and active[1] == turn_id:
            _ACTIVE_TURN_CTX.set(None)

        record = self._load(turn_id)
        if record is None:
            return

        recorded_root_str = record.get("repo_root")
        effective_repo_root: Optional[Path] = (
            Path(repo_root)
            if repo_root is not None
            else (Path(recorded_root_str) if recorded_root_str else None)
        )

        if gen_table_path is None:
            base_for_gen = effective_repo_root if effective_repo_root is not None else self._base
            gen_table_path = base_for_gen / ".ostk" / "gen_table.jsonl"

        start_time = record["start_time"]
        before_snapshots: dict[str, str] = record.get("before_snapshots", {})
        direct_writes: dict[str, dict[str, Any]] = record.get("direct_writes") or {}

        changed_paths = self._scan_gen_table(gen_table_path, start_time)
        seen_paths = set(changed_paths)
        for direct_path in direct_writes:
            if direct_path not in seen_paths:
                changed_paths.append(direct_path)
                seen_paths.add(direct_path)

        file_changes = []
        for path in changed_paths:
            fc = self._build_file_change(
                path,
                before_snapshots,
                effective_repo_root,
                direct_entry=direct_writes.get(path),
            )
            if fc:
                file_changes.append(fc)

        record["end_time"] = time.time()
        record["file_changes"] = file_changes
        self._save(turn_id, record)
        self._prune_completed_turns()

    def get_file_changes(self, turn_id: str) -> list[dict]:
        record = self._load(turn_id)
        if record is None:
            return []
        return record.get("file_changes", [])

    def get_record(self, turn_id: str) -> Optional[dict]:
        return self._load(turn_id)

    def undo_file(self, turn_id: str, path: str) -> None:
        """Restore file to its before-turn content.

        Raises ConflictError if the file was externally modified after the
        turn ended (i.e. current content != content_after stored in the record).
        Raises ValueError if path escapes recorded repo_root or is a secret path.
        """
        record = self._load(turn_id)
        if record is None:
            raise KeyError(f"Turn {turn_id!r} not found")
        self._validate_target_path(record, path)

        fc = self._find_change_in_record(record, path)
        if fc is None:
            raise KeyError(f"No file change record for path {path!r} in turn {turn_id}")

        current_content: Optional[str] = None
        if not fc["is_binary"]:
            try:
                current_content = Path(path).read_text(errors="replace")
            except OSError:
                current_content = None

        content_after = fc.get("content_after")
        if (
            not fc["is_binary"]
            and content_after is not None
            and current_content is not None
            and current_content != content_after
        ):
            raise ConflictError(
                f"File {path!r} was modified after the turn ended. "
                "Undo aborted to avoid overwriting external changes."
            )

        if turn_id not in _UNDO_STACKS:
            _UNDO_STACKS[turn_id] = {}

        if fc["is_binary"]:
            content_before_bytes = fc.get("content_before_bytes")
            if content_before_bytes is not None:
                Path(path).write_bytes(bytes(content_before_bytes))
        else:
            content_before = fc.get("content_before", "")
            _UNDO_STACKS[turn_id][path] = content_after or ""
            atomic_write_text(path, content_before)

    def redo_file(self, turn_id: str, path: str) -> None:
        """Re-apply the change after an undo.

        Raises ValueError if path escapes recorded repo_root or is a secret path.
        Raises ConflictError if the file was modified externally after undo.
        """
        record = self._load(turn_id)
        if record is None:
            raise KeyError(f"Turn {turn_id!r} not found")
        self._validate_target_path(record, path)

        stack = _UNDO_STACKS.get(turn_id, {})
        if path not in stack:
            raise KeyError(f"No undo history for path {path!r} in turn {turn_id}")

        fc = self._find_change_in_record(record, path)
        if fc is not None and not fc.get("is_binary"):
            expected_before = fc.get("content_before")
            try:
                current_content: Optional[str] = Path(path).read_text(errors="replace")
            except OSError:
                current_content = None
            if (
                expected_before is not None
                and current_content is not None
                and current_content != expected_before
            ):
                raise ConflictError(
                    f"File {path!r} was modified after undo. "
                    "Redo aborted to avoid overwriting external changes."
                )

        atomic_write_text(path, stack.pop(path))

    def undo_all(self, turn_id: str) -> None:
        """Undo every file change in this turn. Conflict errors are skipped."""
        for fc in self.get_file_changes(turn_id):
            try:
                self.undo_file(turn_id, fc["path"])
            except ConflictError:
                pass

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _validate_target_path(self, record: dict, path: str) -> Path:
        from services.tool_executor import _is_secret_path

        raw_p = Path(path)
        resolved_p = raw_p.resolve()
        for candidate in (raw_p, resolved_p):
            if any(part.lower() == ".git" for part in candidate.parts):
                raise ValueError(f"Refusing to modify .git path: {path!r}")
            if _is_secret_path(candidate):
                raise ValueError(f"Refusing to modify sensitive or secret path: {path!r}")

        recorded_root = record.get("repo_root")
        if recorded_root:
            root_resolved = Path(recorded_root).resolve()
            if not resolved_p.is_relative_to(root_resolved):
                raise ValueError(
                    f"Path {path!r} is outside recorded turn workspace {recorded_root!r}"
                )
        return resolved_p

    def _prune_completed_turns(self, now: Optional[float] = None) -> None:
        """Remove completed turn JSON files older than 14 days or beyond 200 completed turns."""
        now_ts = time.time() if now is None else now
        cutoff = now_ts - self.RETENTION_MAX_AGE_SECONDS
        completed_entries: list[tuple[float, Path, str]] = []

        try:
            candidates = list(self._dir.glob("*.json"))
        except OSError:
            return

        for json_path in candidates:
            try:
                raw = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            end_time = raw.get("end_time")
            if end_time is None:
                # Never prune active in-flight turns.
                continue
            try:
                end_ts = float(end_time)
            except (TypeError, ValueError):
                continue
            tid = str(raw.get("turn_id") or json_path.stem)
            if end_ts < cutoff:
                try:
                    json_path.unlink(missing_ok=True)
                except OSError:
                    pass
                _UNDO_STACKS.pop(tid, None)
            else:
                completed_entries.append((end_ts, json_path, tid))

        if len(completed_entries) > self.RETENTION_MAX_COMPLETED_TURNS:
            completed_entries.sort(key=lambda item: item[0], reverse=True)
            for _, stale_path, stale_tid in completed_entries[self.RETENTION_MAX_COMPLETED_TURNS:]:
                try:
                    stale_path.unlink(missing_ok=True)
                except OSError:
                    pass
                _UNDO_STACKS.pop(stale_tid, None)

    def _scan_gen_table(self, gen_table_path: Path, start_time: float) -> list[str]:
        """Return unique file paths written after start_time by a model writer."""
        if not gen_table_path.exists():
            return []

        seen: dict[str, bool] = {}
        try:
            for line in gen_table_path.read_text().splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                writer = entry.get("writer", "")
                if not any(writer.startswith(p) for p in _WRITER_PREFIXES):
                    continue
                ts_str = entry.get("timestamp", "")
                if ts_str:
                    try:
                        ts = _parse_ts(ts_str)
                        if ts < int(start_time):
                            continue
                    except Exception:
                        continue
                path = entry.get("path", "")
                if path:
                    seen[path] = True
        except OSError:
            pass

        return list(seen.keys())

    def _build_file_change(
        self,
        path: str,
        before_snapshots: dict[str, str],
        repo_root: Optional[Path],
        direct_entry: Optional[dict[str, Any]] = None,
    ) -> Optional[dict]:
        """Build a FileChange dict for the given path."""
        p = Path(path)

        mime_type, _ = mimetypes.guess_type(path)
        is_binary = _is_binary_file(p)

        if is_binary:
            size = p.stat().st_size if p.exists() else 0
            return {
                "path": path,
                "diff": "",
                "content_before": None,
                "content_after": None,
                "is_binary": True,
                "size_bytes": size,
                "mime_type": mime_type or "application/octet-stream",
            }

        try:
            content_after = p.read_text(errors="replace")
        except OSError:
            if direct_entry and isinstance(direct_entry.get("content_after"), str):
                content_after = direct_entry["content_after"]
            else:
                content_after = ""

        content_before: str
        if direct_entry and isinstance(direct_entry.get("content_before"), str):
            content_before = direct_entry["content_before"]
        elif path in before_snapshots:
            content_before = before_snapshots[path]
        else:
            git_before = _git_show_head(path, repo_root)
            content_before = git_before if git_before is not None else content_after

        diff_lines = list(
            difflib.unified_diff(
                content_before.splitlines(keepends=True),
                content_after.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
            )
        )
        diff = "".join(diff_lines)

        return {
            "path": path,
            "diff": diff,
            "content_before": content_before,
            "content_after": content_after,
            "is_binary": False,
            "size_bytes": len(content_after.encode()),
            "mime_type": mime_type or "text/plain",
        }

    def _find_change_in_record(self, record: dict, path: str) -> Optional[dict]:
        for fc in record.get("file_changes", []):
            if fc["path"] == path:
                return fc
        return None

    def _find_change(self, turn_id: str, path: str) -> Optional[dict]:
        record = self._load(turn_id)
        if record is None:
            return None
        return self._find_change_in_record(record, path)

    def _save(self, turn_id: str, record: dict) -> None:
        validate_turn_id(turn_id)
        path = self._dir / f"{turn_id}.json"
        atomic_write_text(path, json.dumps(record, default=str))

    def _load(self, turn_id: str) -> Optional[dict]:
        validate_turn_id(turn_id)
        path = self._dir / f"{turn_id}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_ts(ts_str: str) -> float:
    """Parse an ISO-8601 timestamp string to a Unix epoch float."""
    ts_str = ts_str.replace("Z", "+00:00")
    dt = datetime.fromisoformat(ts_str)
    return dt.timestamp()


def _is_binary_file(path: Path) -> bool:
    """Heuristic: read first 8K bytes and check for null bytes."""
    if not path.exists():
        return False
    try:
        chunk = path.read_bytes()[:8192]
        return b"\x00" in chunk
    except OSError:
        return False


def _git_show_head(path: str, repo_root: Optional[Path]) -> Optional[str]:
    """Return the content of *path* at HEAD via git show.

    Returns None if git is not available or the file is not tracked.
    """
    if repo_root is None:
        return None
    import subprocess

    p = Path(path)
    try:
        rel = p.relative_to(repo_root)
    except ValueError:
        return None
    try:
        result = subprocess.run(
            ["git", "show", f"HEAD:{rel}"],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(repo_root),
        )
        if result.returncode == 0:
            return result.stdout
    except Exception:
        pass
    return None


# Module-level singleton (tests can create their own TurnAuditStore instances).
turn_audit_store = TurnAuditStore()
