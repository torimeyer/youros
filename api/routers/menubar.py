"""Lightweight menu-bar summary and engine lifecycle check endpoints.

Designed for the native Mac menu-bar app to poll every few seconds without
heavy disk I/O or failing when an individual subsystem is unavailable.
Mounted under prefix '/api' in api/main.py.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter

from services.engine_lifecycle import check_safe_to_restart_or_stop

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
    """Count active user-spawned agents, failing safely to 0."""
    try:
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
    except Exception:
        return 0


def _count_pending_approvals() -> int:
    """Count pending tool approvals plus unread approval notifications, failing safely to 0."""
    total = 0

    try:
        from services import tool_approvals

        now = time.time()
        ttl = getattr(tool_approvals, "APPROVAL_TTL_SECONDS", 15 * 60)
        lock = getattr(tool_approvals, "_lock", None)
        if lock is not None:
            with lock:
                pending_map = getattr(tool_approvals, "_pending", None)
                if isinstance(pending_map, dict):
                    for entry in pending_map.values():
                        if not isinstance(entry, dict):
                            continue
                        if entry.get("approved"):
                            continue
                        created = float(entry.get("created", 0) or 0)
                        if now - created <= ttl:
                            total += 1
    except Exception:
        pass

    try:
        from services.notifications import notifications_service

        unread = notifications_service.list_unread()
        for item in unread:
            ntype = (getattr(item, "type", "") or "").strip().lower()
            if ntype in _APPROVAL_NOTIFICATION_TYPES:
                total += 1
    except Exception:
        pass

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
    running_agents = _count_running_agents()
    pending_approvals = _count_pending_approvals()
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
    running_agents = _count_running_agents()
    pending_approvals = _count_pending_approvals()
    return check_safe_to_restart_or_stop(
        running_agents=running_agents,
        pending_approvals=pending_approvals,
    )
