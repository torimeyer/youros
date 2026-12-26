"""HTTP surface for the chat-turn audit / undo trail (->1400).

Endpoints:
  GET  /api/turn_audit/recent?limit=30           list recent chat file-edit turns
  GET  /api/turn_audit/file_changes?turn_id=X    list files changed in turn X
  POST /api/turn_audit/undo                      undo one file
  POST /api/turn_audit/redo                      redo one file
  POST /api/turn_audit/undo_all                  undo all files in a turn
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from services.secret_scanner import redact_secrets
from services.turn_audit_store import ConflictError, TurnAuditStore, _UNDO_STACKS

router = APIRouter(tags=["turn_audit"])

_MAX_DIFF_PREVIEW_CHARS = 12_000
_TRUNCATION_SUFFIX = "\n... (diff truncated)"


def _store() -> TurnAuditStore:
    """Return a TurnAuditStore that honours MYOS_TURN_AUDIT_DIR at call-time.

    Tests monkeypatch the env var before each call, so instantiating here
    (instead of at import time) makes the store pick up the test directory.
    In production the env var is empty and the default ~/.youros/ is used.
    """
    return TurnAuditStore()


def _cap_preview(text: str, max_chars: int = _MAX_DIFF_PREVIEW_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    cutoff = max(0, max_chars - len(_TRUNCATION_SUFFIX))
    return text[:cutoff] + _TRUNCATION_SUFFIX


def _build_turn_summary(record: dict[str, Any], file_paths: list[str]) -> str:
    existing = record.get("summary")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    names = [Path(p).name for p in file_paths if p]
    if not names:
        return "Edited files in chat"
    if len(names) == 1:
        return f"Edited {names[0]}"
    if len(names) <= 3:
        return f"Edited {len(names)} files: {', '.join(names)}"
    return f"Edited {len(names)} files: {', '.join(names[:3])} (+{len(names) - 3} more)"


def _format_created_at(record: dict[str, Any], fallback_mtime: float) -> str:
    start_ts = record.get("start_ts")
    if isinstance(start_ts, str) and start_ts.strip():
        return start_ts.strip()
    ts_val = record.get("end_time") or record.get("start_time") or fallback_mtime
    try:
        return datetime.fromtimestamp(float(ts_val), tz=timezone.utc).isoformat()
    except (ValueError, TypeError, OSError):
        return datetime.now(timezone.utc).isoformat()


def _evaluate_turn_undo_state(turn_id: str, file_changes: list[dict[str, Any]]) -> tuple[bool, bool]:
    """Return (undoable, undone) for a recorded turn's file changes."""
    if not file_changes:
        return False, False

    undo_stack = _UNDO_STACKS.get(turn_id, {})
    undone_count = 0
    undoable_count = 0

    for fc in file_changes:
        path_str = fc.get("path", "")
        if not path_str:
            continue
        if path_str in undo_stack:
            undone_count += 1
            continue

        if fc.get("is_binary"):
            if fc.get("content_before_bytes") is not None:
                undoable_count += 1
            continue

        content_before = fc.get("content_before")
        content_after = fc.get("content_after")
        if content_before is None:
            continue

        try:
            current = Path(path_str).read_text(errors="replace")
        except OSError:
            continue

        if content_after is not None and current == content_after:
            if content_before != content_after:
                undoable_count += 1
        elif content_after is not None and content_before != content_after and current == content_before:
            undone_count += 1

    total = len([fc for fc in file_changes if fc.get("path")])
    undone = total > 0 and undone_count == total
    undoable = not undone and undoable_count > 0
    return undoable, undone


def list_recent_turns(limit: int = 30, store: Optional[TurnAuditStore] = None) -> list[dict[str, Any]]:
    """Return recent chat file-edit turns from turn_audit_store, newest first.

    Fails open to an empty list if the audit directory is absent or unreadable.
    """
    effective_limit = max(1, min(int(limit), 100))
    try:
        active_store = store or _store()
        audit_dir = getattr(active_store, "_dir", None)
        if audit_dir is None or not Path(audit_dir).exists():
            return []

        rows: list[tuple[float, dict[str, Any]]] = []
        for path in Path(audit_dir).glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue

            file_changes = raw.get("file_changes")
            if not isinstance(file_changes, list) or not file_changes:
                continue

            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0

            sort_ts = float(raw.get("end_time") or raw.get("start_time") or mtime)
            turn_id = str(raw.get("turn_id") or path.stem)
            file_paths = [str(fc["path"]) for fc in file_changes if isinstance(fc, dict) and fc.get("path")]

            diff_parts = [
                str(fc.get("diff", "")).strip()
                for fc in file_changes
                if isinstance(fc, dict) and fc.get("diff")
            ]
            combined_diff = "\n\n".join(diff_parts)
            diff_preview = _cap_preview(redact_secrets(combined_diff)) if combined_diff else ""

            undoable, undone = _evaluate_turn_undo_state(turn_id, file_changes)

            rows.append(
                (
                    sort_ts,
                    {
                        "turn_id": turn_id,
                        "created_at": _format_created_at(raw, mtime),
                        "summary": _build_turn_summary(raw, file_paths),
                        "files": file_paths,
                        "diff_preview": diff_preview,
                        "undoable": undoable,
                        "undone": undone,
                    },
                )
            )

        rows.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in rows[:effective_limit]]
    except Exception:
        return []


class FileOpBody(BaseModel):
    turn_id: str
    path: Optional[str] = None


class TurnOpBody(BaseModel):
    turn_id: str


@router.get("/turn_audit/recent")
async def get_recent_turns(limit: int = Query(default=30)):
    """Return recent recorded chat file-edit turns, clamped to 1..100."""
    effective_limit = max(1, min(limit, 100))
    return {"turns": list_recent_turns(limit=effective_limit)}


@router.get("/turn_audit/file_changes")
async def get_file_changes(turn_id: str):
    """Return the list of files changed during *turn_id*."""
    store = _store()
    try:
        record = store.get_record(turn_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if record is None:
        raise HTTPException(status_code=404, detail="Turn not found")
    changes = record.get("file_changes", [])
    # Strip large content fields from the HTTP response; keep diff + metadata.
    files = [
        {
            "path": fc["path"],
            "diff": fc.get("diff", ""),
            "is_binary": fc.get("is_binary", False),
            "size_bytes": fc.get("size_bytes", 0),
            "mime_type": fc.get("mime_type", ""),
        }
        for fc in changes
    ]
    return {
        "turn_id": turn_id,
        "tab_id": record.get("tab_id"),
        "files": files,
    }


@router.post("/turn_audit/undo")
async def undo_file(body: FileOpBody):
    """Revert *path* (or every file in *turn_id* when path is omitted) to its pre-turn state."""
    store = _store()
    try:
        record = store.get_record(body.turn_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if record is None:
        raise HTTPException(status_code=404, detail="Turn not found")

    if body.path is None:
        changes = record.get("file_changes", [])
        # Pre-check every file for external modifications so multi-file turns never half-undo.
        for fc in changes:
            if not fc.get("is_binary") and fc.get("content_after") is not None:
                try:
                    current = Path(fc["path"]).read_text(errors="replace")
                except OSError:
                    current = None
                if current is not None and current != fc.get("content_after"):
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"File {Path(fc['path']).name} was modified after this chat turn ended. "
                            "Undo cancelled so your newer edits are not overwritten."
                        ),
                    )
        try:
            for fc in changes:
                store.undo_file(body.turn_id, fc["path"])
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return {
            "ok": True,
            "turn_id": body.turn_id,
            "message": "Chat file edits have been undone.",
        }

    try:
        store.undo_file(body.turn_id, body.path)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "path": body.path, "turn_id": body.turn_id}


@router.post("/turn_audit/redo")
async def redo_file(body: FileOpBody):
    """Re-apply *path*'s change after an undo."""
    if not body.path:
        raise HTTPException(status_code=400, detail="path is required for redo")
    store = _store()
    try:
        record = store.get_record(body.turn_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if record is None:
        raise HTTPException(status_code=404, detail="Turn not found")
    try:
        store.redo_file(body.turn_id, body.path)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "path": body.path, "turn_id": body.turn_id}


@router.post("/turn_audit/undo_all")
async def undo_all(body: TurnOpBody):
    """Revert every file changed in *turn_id*."""
    store = _store()
    try:
        record = store.get_record(body.turn_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if record is None:
        raise HTTPException(status_code=404, detail="Turn not found")
    try:
        store.undo_all(body.turn_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "turn_id": body.turn_id}
