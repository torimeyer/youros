"""Focus Timer session service.

Manages timed Focus Timer sessions stored at ``<youros_home()>/focus_session.json``.
This service is explicitly distinct from ``adhd_mode.focus_mode`` and
``dashboard_layout``: it controls timed notification/reminder quieting and
builds an end-of-session digest of held items and background activity.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.youros_paths import youros_home

DEFAULT_DURATION_MINUTES = 30
MIN_DURATION_MINUTES = 1
MAX_DURATION_MINUTES = 240
DEFAULT_LABEL = "Focus Timer"
MAX_LABEL_LENGTH = 120
MAX_SUPPRESSED_ITEMS = 100

_LOCK = threading.RLock()
_COMPLETED_TASK_STATUSES = frozenset({"closed", "done", "completed"})


def focus_session_path() -> Path:
    """Return the active focus session file path under ``youros_home()``."""
    return youros_home() / "focus_session.json"


def _normalize_now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace(" ", "+"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _default_state() -> dict:
    return {
        "active": False,
        "started_at": None,
        "ends_at": None,
        "duration_minutes": 0,
        "label": DEFAULT_LABEL,
        "suppressed_items": [],
        "last_digest": None,
        "pending_digest": False,
    }


def _load_state() -> dict:
    path = focus_session_path()
    if not path.exists():
        return _default_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
    except (json.JSONDecodeError, OSError):
        return _default_state()

    state = _default_state()
    state["active"] = bool(raw.get("active", False))
    state["started_at"] = raw.get("started_at") if isinstance(raw.get("started_at"), str) else None
    state["ends_at"] = raw.get("ends_at") if isinstance(raw.get("ends_at"), str) else None
    try:
        state["duration_minutes"] = int(raw.get("duration_minutes") or 0)
    except (TypeError, ValueError):
        state["duration_minutes"] = 0
    label = raw.get("label")
    state["label"] = label if isinstance(label, str) and label.strip() else DEFAULT_LABEL
    items = raw.get("suppressed_items")
    state["suppressed_items"] = [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
    digest = raw.get("last_digest")
    state["last_digest"] = digest if isinstance(digest, dict) else None
    state["pending_digest"] = bool(raw.get("pending_digest", False))
    return state


def _save_state(state: dict) -> None:
    atomic_write_json(focus_session_path(), state, mode=SECRET_FILE_MODE)


def _status_from_state(state: dict, current_now: datetime) -> dict:
    active = bool(state.get("active", False))
    ends_dt = _parse_iso(state.get("ends_at")) if active else None
    if active and ends_dt is not None:
        remaining_seconds = max(0, int((ends_dt - current_now).total_seconds()))
    else:
        remaining_seconds = 0
    return {
        "active": active,
        "started_at": state.get("started_at") if active else None,
        "ends_at": state.get("ends_at") if active else None,
        "duration_minutes": int(state.get("duration_minutes") or 0) if active else 0,
        "remaining_seconds": remaining_seconds,
        "suppressed_count": len(state.get("suppressed_items") or []) if active else 0,
        "label": state.get("label") or DEFAULT_LABEL,
        "pending_digest": bool(state.get("pending_digest", False)),
    }


def _get_completed_tasks_since(since_dt: Optional[datetime]) -> list[dict]:
    """Read completed tasks from the active ostk issues store since ``since_dt``.

    Fails open to an empty list on any error or missing file.
    """
    try:
        from services.ostk import ostk

        issues_path = Path(ostk.cwd) / ".ostk" / "needles" / "issues.jsonl"
        if not issues_path.is_file():
            return []

        latest_by_id: dict[str, dict] = {}
        for raw_line in issues_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                row = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            raw_id = row.get("id")
            if raw_id is None or raw_id == "":
                continue
            latest_by_id[str(raw_id)] = row

        results: list[dict] = []
        for task_id, row in latest_by_id.items():
            status = str(row.get("status") or "").strip().lower()
            if status not in _COMPLETED_TASK_STATUSES:
                continue
            ts_str = row.get("closed_at") or row.get("updated_at") or row.get("completed_at")
            ts_dt = _parse_iso(ts_str) if isinstance(ts_str, str) else None
            if since_dt is not None and (ts_dt is None or ts_dt <= since_dt):
                continue
            results.append(
                {
                    "id": task_id,
                    "title": str(row.get("title") or ""),
                    "status": status,
                    "closed_at": ts_str or "",
                }
            )
        results.sort(key=lambda t: t["closed_at"], reverse=True)
        return results
    except Exception:
        return []


def _format_count(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _build_plain_summary(
    suppressed_items: list[dict],
    completed_agents: list[dict],
    completed_tasks: list[dict],
    artifacts_created: list[dict],
) -> str:
    parts: list[str] = []
    if suppressed_items:
        reminders_count = sum(1 for item in suppressed_items if item.get("kind") == "reminder")
        notif_count = len(suppressed_items) - reminders_count
        if notif_count and reminders_count:
            parts.append(
                f"{_format_count(notif_count, 'notification', 'notifications')} and "
                f"{_format_count(reminders_count, 'reminder', 'reminders')} were held"
            )
        elif reminders_count:
            verb = "was" if reminders_count == 1 else "were"
            parts.append(f"{_format_count(reminders_count, 'reminder', 'reminders')} {verb} held")
        else:
            verb = "was" if notif_count == 1 else "were"
            parts.append(f"{_format_count(notif_count, 'notification', 'notifications')} {verb} held")

    if completed_agents:
        parts.append(f"{_format_count(len(completed_agents), 'agent', 'agents')} finished")

    if completed_tasks:
        verb = "was" if len(completed_tasks) == 1 else "were"
        parts.append(f"{_format_count(len(completed_tasks), 'task', 'tasks')} {verb} completed")

    if artifacts_created:
        verb = "was" if len(artifacts_created) == 1 else "were"
        parts.append(f"{_format_count(len(artifacts_created), 'file', 'files')} {verb} created")

    if not parts:
        return "All quiet while you focused. Nothing needed your attention."

    if len(parts) == 1:
        body = parts[0]
    elif len(parts) == 2:
        body = f"{parts[0]} and {parts[1]}"
    else:
        body = ", ".join(parts[:-1]) + f", and {parts[-1]}"
    return f"While you focused, {body}."


def build_digest(
    started_at: Optional[str],
    suppressed_items: list[dict],
    *,
    ended_at: Optional[str] = None,
    ended_early: bool = False,
    label: str = DEFAULT_LABEL,
    duration_minutes: int = 0,
) -> dict:
    """Build a calm end-of-focus digest combining held items and background activity."""
    since_dt = _parse_iso(started_at)

    completed_agents: list[dict] = []
    try:
        from routers.since_you_last_looked import _get_completed_agents

        completed_agents = _get_completed_agents(since_dt) or []
    except Exception:
        completed_agents = []

    artifacts_created: list[dict] = []
    try:
        from routers.since_you_last_looked import _get_artifacts

        artifacts_created = _get_artifacts(since_dt) or []
    except Exception:
        artifacts_created = []

    completed_tasks = _get_completed_tasks_since(since_dt)
    held = [dict(item) for item in (suppressed_items or []) if isinstance(item, dict)]

    summary = _build_plain_summary(
        held,
        completed_agents,
        completed_tasks,
        artifacts_created,
    )

    return {
        "started_at": started_at,
        "ended_at": ended_at or datetime.now(timezone.utc).isoformat(),
        "ended_early": bool(ended_early),
        "label": label or DEFAULT_LABEL,
        "duration_minutes": int(duration_minutes or 0),
        "suppressed_items": held,
        "suppressed_count": len(held),
        "completed_agents": completed_agents,
        "completed_tasks": completed_tasks,
        "artifacts_created": artifacts_created,
        "summary": summary,
    }


def _transition_if_expired(state: dict, current_now: datetime) -> bool:
    """If an active focus session has reached ends_at, finalize it in place.

    Returns True if state changed and was persisted.
    """
    if not state.get("active"):
        return False
    ends_dt = _parse_iso(state.get("ends_at"))
    if ends_dt is not None and current_now < ends_dt:
        return False

    ended_at_iso = ends_dt.isoformat() if ends_dt is not None else current_now.isoformat()
    digest = build_digest(
        state.get("started_at"),
        list(state.get("suppressed_items") or []),
        ended_at=ended_at_iso,
        ended_early=False,
        label=state.get("label") or DEFAULT_LABEL,
        duration_minutes=int(state.get("duration_minutes") or 0),
    )
    state["active"] = False
    state["started_at"] = None
    state["ends_at"] = None
    state["duration_minutes"] = 0
    state["suppressed_items"] = []
    state["last_digest"] = digest
    state["pending_digest"] = True
    _save_state(state)
    return True


def is_focus_active(now: Optional[datetime] = None) -> bool:
    """Lightweight read-only check returning True only during a non-expired Focus Timer."""
    with _LOCK:
        state = _load_state()
        if not state.get("active"):
            return False
        ends_dt = _parse_iso(state.get("ends_at"))
        if ends_dt is None:
            return False
        return _normalize_now(now) < ends_dt


def get_status(now: Optional[datetime] = None) -> dict:
    """Return current Focus Timer status, automatically finalizing expired sessions."""
    with _LOCK:
        current_now = _normalize_now(now)
        state = _load_state()
        _transition_if_expired(state, current_now)
        return _status_from_state(state, current_now)


def start_focus(
    duration_minutes: int = DEFAULT_DURATION_MINUTES,
    label: str = DEFAULT_LABEL,
    now: Optional[datetime] = None,
) -> dict:
    """Start a Focus Timer for ``duration_minutes`` (1 to 240 inclusive)."""
    if (
        isinstance(duration_minutes, bool)
        or not isinstance(duration_minutes, int)
        or not (MIN_DURATION_MINUTES <= duration_minutes <= MAX_DURATION_MINUTES)
    ):
        raise ValueError(
            f"duration_minutes must be an integer between {MIN_DURATION_MINUTES} and {MAX_DURATION_MINUTES}"
        )

    clean_label = (label or "").strip()[:MAX_LABEL_LENGTH] or DEFAULT_LABEL

    with _LOCK:
        current_now = _normalize_now(now)
        ends_dt = current_now + timedelta(minutes=duration_minutes)
        prev = _load_state()
        state = {
            "active": True,
            "started_at": current_now.isoformat(),
            "ends_at": ends_dt.isoformat(),
            "duration_minutes": duration_minutes,
            "label": clean_label,
            "suppressed_items": [],
            "last_digest": prev.get("last_digest"),
            "pending_digest": False,
        }
        _save_state(state)
        return _status_from_state(state, current_now)


def record_suppressed(
    kind: str,
    title: str,
    body: str = "",
    item_id: str = "",
    now: Optional[datetime] = None,
) -> None:
    """Record a non-urgent item held during an active Focus Timer."""
    with _LOCK:
        current_now = _normalize_now(now)
        state = _load_state()
        if not state.get("active"):
            return
        ends_dt = _parse_iso(state.get("ends_at"))
        if ends_dt is None or current_now >= ends_dt:
            return

        items = list(state.get("suppressed_items") or [])
        clean_id = (item_id or "").strip()
        if clean_id and any(existing.get("id") == clean_id for existing in items):
            return

        items.append(
            {
                "id": clean_id or str(uuid.uuid4()),
                "kind": (kind or "notification").strip() or "notification",
                "title": str(title or ""),
                "body": str(body or ""),
                "created_at": current_now.isoformat(),
            }
        )
        if len(items) > MAX_SUPPRESSED_ITEMS:
            items = items[-MAX_SUPPRESSED_ITEMS:]
        state["suppressed_items"] = items
        _save_state(state)


def stop_focus(now: Optional[datetime] = None) -> dict:
    """End an active Focus Timer early, persist its digest, and return summary payload."""
    with _LOCK:
        current_now = _normalize_now(now)
        state = _load_state()
        if not state.get("active"):
            return {
                "ended": False,
                "digest": state.get("last_digest"),
                "status": _status_from_state(state, current_now),
            }

        ends_dt = _parse_iso(state.get("ends_at"))
        ended_early = bool(ends_dt is not None and current_now < ends_dt)
        digest = build_digest(
            state.get("started_at"),
            list(state.get("suppressed_items") or []),
            ended_at=current_now.isoformat(),
            ended_early=ended_early,
            label=state.get("label") or DEFAULT_LABEL,
            duration_minutes=int(state.get("duration_minutes") or 0),
        )
        state["active"] = False
        state["started_at"] = None
        state["ends_at"] = None
        state["duration_minutes"] = 0
        state["suppressed_items"] = []
        state["last_digest"] = digest
        state["pending_digest"] = True
        _save_state(state)

        return {
            "ended": True,
            "digest": digest,
            "status": _status_from_state(state, current_now),
        }


def get_latest_digest(
    mark_seen: bool = False,
    now: Optional[datetime] = None,
) -> dict:
    """Return the latest saved focus digest, clearing ``pending_digest`` when ``mark_seen=True``."""
    with _LOCK:
        current_now = _normalize_now(now)
        state = _load_state()
        _transition_if_expired(state, current_now)

        pending = bool(state.get("pending_digest", False))
        if mark_seen and pending:
            state["pending_digest"] = False
            _save_state(state)
            pending = False

        return {
            "digest": state.get("last_digest"),
            "pending_digest": pending,
        }
