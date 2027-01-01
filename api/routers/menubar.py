"""Lightweight menu-bar summary and engine lifecycle check endpoints.

Designed for the native Mac menu-bar app to poll every few seconds without
heavy disk I/O or failing when an individual subsystem is unavailable.
Mounted under prefix '/api' in api/main.py.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import native_approval
from services.engine_lifecycle import (
    check_safe_to_restart_or_stop,
    enter_maintenance_mode,
    get_maintenance_mode_status,
    leave_maintenance_mode,
)

router = APIRouter(tags=["menubar"])

_ACTIVE_AGENT_STATUSES = frozenset({"running", "spawned", "starting", "stalled"})
_APPROVAL_NOTIFICATION_TYPES = frozenset({"approval_needed", "approval_required"})
_TASKS_TIMEOUT_S = 2.0


def _is_local_today(ts_str: str, today_str: str) -> bool:
    if not ts_str:
        return False
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d") == today_str
    except (ValueError, TypeError):
        return ts_str[:10] == today_str


def _count_running_agents() -> int:
    """Count active user-spawned agents; raises on unexpected store/IO failures."""
    from routers.agents import _load_deleted_agents, agent_metadata
    from services.agent_filters import is_user_spawned_agent, is_ws_ghost

    deleted_names = _load_deleted_agents()
    count = 0
    for name, meta in list(agent_metadata.items()):
        if name in deleted_names or not isinstance(meta, dict):
            continue
        row = {"name": name, **meta}
        if is_user_spawned_agent(row) and meta.get("status") in _ACTIVE_AGENT_STATUSES:
            if is_ws_ghost(meta):
                continue
            count += 1
    return count


def _count_pending_approvals() -> int:
    """Count pending tool approvals plus unread approval notifications; fails closed on error."""
    from services import tool_approvals
    from services.notifications import notifications_service

    total = 0

    now = time.time()
    ttl = getattr(tool_approvals, "APPROVAL_TTL_SECONDS", 15 * 60)
    lock = getattr(tool_approvals, "_lock", None)
    if lock is None:
        raise RuntimeError("tool_approvals lock unavailable")
    with lock:
        pending_map = getattr(tool_approvals, "_pending", None)
        if not isinstance(pending_map, dict):
            raise RuntimeError("tool_approvals pending store unavailable")
        for entry in pending_map.values():
            if not isinstance(entry, dict):
                continue
            if entry.get("approved"):
                continue
            created = float(entry.get("created", 0) or 0)
            if now - created <= ttl:
                total += 1

    unread = notifications_service.list_unread()
    for item in unread:
        ntype = (getattr(item, "type", "") or "").strip().lower()
        if ntype in _APPROVAL_NOTIFICATION_TYPES:
            total += 1

    return total


async def _count_tasks_completed_today() -> int:
    """Count visible user tasks closed today in local time, failing safely to 0."""
    try:
        from services.ostk import ostk
        from services.task_visibility import is_e2e_task, is_session_task

        today_str = datetime.now().strftime("%Y-%m-%d")
        all_tasks = await asyncio.wait_for(ostk.list_tasks(), timeout=_TASKS_TIMEOUT_S)
        count = 0
        for task in all_tasks:
            if not isinstance(task, dict):
                continue
            if task.get("status") != "closed":
                continue
            if is_session_task(task) or is_e2e_task(task):
                continue
            if _is_local_today(str(task.get("closed_at") or ""), today_str):
                count += 1
        return count
    except Exception:
        return 0


def _build_summary_line(
    running_agents: int,
    pending_approvals: int,
) -> str:
    parts: list[str] = []
    if running_agents > 0:
        noun = "agent" if running_agents == 1 else "agents"
        parts.append(f"{running_agents} {noun} running")
    if pending_approvals > 0:
        noun = "approval" if pending_approvals == 1 else "approvals"
        parts.append(f"{pending_approvals} {noun} waiting")
    if not parts:
        return "All quiet"
    return ", ".join(parts)


@router.get("/menubar/summary")
async def get_menubar_summary() -> dict[str, Any]:
    """Return a fast, resilient status summary for the Mac menu-bar app."""
    try:
        running_agents = _count_running_agents()
    except Exception:
        running_agents = 0
    try:
        pending_approvals = _count_pending_approvals()
    except Exception:
        pending_approvals = 0
    tasks_completed_today = await _count_tasks_completed_today()

    if pending_approvals > 0:
        badge_kind = "approval"
        badge_count = pending_approvals
    elif running_agents > 0:
        badge_kind = "running"
        badge_count = running_agents
    else:
        badge_kind = "idle"
        badge_count = 0

    return {
        "engine_status": "running",
        "running_agents": running_agents,
        "pending_approvals": pending_approvals,
        "tasks_completed_today": tasks_completed_today,
        "badge_count": badge_count,
        "badge_kind": badge_kind,
        "summary_line": _build_summary_line(running_agents, pending_approvals),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/menubar/lifecycle-check")
async def get_menubar_lifecycle_check() -> dict[str, Any]:
    """Return whether stopping or restarting the engine requires user confirmation."""
    try:
        running_agents = _count_running_agents()
        pending_approvals = _count_pending_approvals()
    except Exception:
        return {
            "safe": False,
            "requires_confirmation": True,
            "running_agents": 0,
            "pending_approvals": 0,
            "status_unavailable": True,
            "warning": (
                "Could not verify whether agents or approvals are active. "
                "Stopping or restarting now may interrupt active work."
            ),
        }
    return check_safe_to_restart_or_stop(
        running_agents=running_agents,
        pending_approvals=pending_approvals,
    )


class MaintenanceEnterRequest(BaseModel):
    operation_id: str
    owner_pid: Optional[int] = None
    reason: str = ""


class MaintenanceLeaveRequest(BaseModel):
    operation_id: Optional[str] = None


@router.post("/menubar/maintenance/enter")
async def post_menubar_maintenance_enter(body: MaintenanceEnterRequest) -> dict[str, Any]:
    """Atomically enter local-only maintenance mode if no work is in flight."""
    native_approval._local()
    try:
        return enter_maintenance_mode(
            body.operation_id,
            owner_pid=body.owner_pid,
            reason=body.reason,
            busy_check=lambda: (_count_running_agents(), _count_pending_approvals()),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/menubar/maintenance/leave")
async def post_menubar_maintenance_leave(
    body: Optional[MaintenanceLeaveRequest] = None,
) -> dict[str, Any]:
    """Idempotently leave local-only maintenance mode."""
    native_approval._local()
    op_id = body.operation_id if body is not None else None
    return leave_maintenance_mode(op_id)


@router.get("/menubar/maintenance/status")
async def get_menubar_maintenance_status() -> dict[str, Any]:
    """Return current local-only maintenance mode state."""
    native_approval._local()
    return get_maintenance_mode_status()
