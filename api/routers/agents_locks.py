"""Path locks and permission requests for agents.

Part of ``routers.agents``, which includes this router. Import that module, not
this one, so every route is registered in the right order.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
import asyncio
import fnmatch as _fnmatch
import services.locks_events as _locks_events_mod
import time

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from models.schemas import GrantApprove, GrantDeny
from services.ostk import OstkError, OstkLockUnavailableError, ostk

from routers import agents as core

router = APIRouter()


def _normalize_grants(raw_grants: list) -> list[dict]:
    normalized: list[dict] = []
    for g in raw_grants:
        agent = g.get("agent_alias") or g.get("agent") or ""
        if not agent or agent == "unknown":
            continue
        normalized.append({
            "id": g.get("id", ""),
            "agent": agent,
            "type": g.get("request_type") or g.get("type") or "other",
            "target": g.get("target", ""),
            "status": g.get("status", "pending"),
            "detail": g.get("reason") or g.get("detail") or "",
            "requested_at": g.get("timestamp") or g.get("requested_at") or "",
        })
    return normalized


async def _publish_grants_state() -> None:
    try:
        raw_grants = await ostk.list_grants("pending")
        normalized = _normalize_grants(raw_grants)
        await core._grants_bus.publish("snapshot", {"grants": normalized})
    except Exception:
        core.logger.exception("_publish_grants_state failed")


async def _publish_locks_state() -> None:
    try:
        locks = await ostk.list_locks()
        await _locks_events_mod.bus.publish(locks)
    except Exception:
        core.logger.exception("_publish_locks_state failed")


@router.get("/agents/grants")
async def list_grants(status: str = "pending"):
    """List agent permission requests, filtered by status (default: pending).

    Normalizes the ostk shape (agent_alias/request_type/timestamp) to the
    friendlier names the frontend expects (agent/type/requested_at). Also
    filters out grants from "unknown" agents, those are almost always
    stale secret-lookup stubs from a missing key, not real agent requests.
    """
    try:
        raw_grants = await ostk.list_grants(status)
    except OstkError as e:
        raise HTTPException(status_code=500, detail=str(e))

    normalized = _normalize_grants(raw_grants)
    return {"grants": normalized, "status_filter": status}


@router.post("/agents/grants/{grant_id}/approve")
async def approve_grant(grant_id: str, body: Optional[GrantApprove] = None):
    """Approve a pending permission request."""
    ttl = body.ttl if body else 0
    scope = body.scope if body else None
    try:
        result = await ostk.approve_grant(grant_id, ttl=ttl, scope=scope)
        asyncio.create_task(_publish_grants_state())
        return {"result": result, "grant_id": grant_id, "action": "approved"}
    except OstkError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/agents/grants/{grant_id}/deny")
async def deny_grant(grant_id: str, body: Optional[GrantDeny] = None):
    """Deny a pending permission request."""
    reason = body.reason if body else "not permitted"
    try:
        result = await ostk.deny_grant(grant_id, reason=reason)
        asyncio.create_task(_publish_grants_state())
        return {"result": result, "grant_id": grant_id, "action": "denied"}
    except OstkError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/agents/locks")
async def list_locks():
    """List all active coordination locks."""
    locks = await ostk.list_locks()
    return {"locks": locks}


class LockAcquire(BaseModel):
    name: str


@router.post("/agents/locks")
async def acquire_lock(body: LockAcquire):
    """Take a coordination lock by name (the fleet strip's "Acquire Lock").

    Returns 409 with the kernel's reason when the lock cannot be taken, so
    the UI can show the failure instead of pretending it worked (→3191).
    Returns 503 when the kernel daemon, the one lock table, cannot be
    reached (→3200): nothing was locked.
    """
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Lock name cannot be empty")
    from services.spawn_isolation import compute_path_conflicts

    held = compute_path_conflicts([name])
    if held:
        _, spawn_id, path = held[0]
        raise HTTPException(
            status_code=409,
            detail=f"Agent {spawn_id} is working on {path}. Wait for it to finish, then try again.",
        )
    try:
        result = await ostk.create_lock(name)
    except OstkLockUnavailableError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except OstkError as e:
        raise HTTPException(status_code=409, detail=str(e))
    asyncio.create_task(_publish_locks_state())
    return {"result": result, "lock": name, "action": "acquired"}


@router.get("/agents/spawn-locks")
async def get_spawn_locks(paths: Optional[str] = Query(default=None)):
    """List active spawn path-locks, optionally filtered to entries overlapping given paths.

    Query param ``paths`` is a comma-separated list of path strings. When provided,
    only locks whose recorded glob overlaps (prefix, exact, or fnmatch) at least one
    of the given paths are returned.
    """
    from services.spawn_isolation import _spawn_lock_holders, _spawn_lock_mutex

    with _spawn_lock_mutex:
        snapshot = list(_spawn_lock_holders.items())

    now = time.time()
    path_list = [p.strip() for p in paths.split(",")] if paths else None

    locks = []
    for _key, entry in snapshot:
        spawn_id, raw_glob, acquired_epoch = entry
        if path_list is not None:
            matched = any(
                raw_glob == p
                or raw_glob.startswith(p)
                or p.startswith(raw_glob)
                or _fnmatch.fnmatch(p, raw_glob)
                or _fnmatch.fnmatch(raw_glob, p)
                for p in path_list
            )
            if not matched:
                continue
        age = int(now - acquired_epoch)
        acquired_at = datetime.fromtimestamp(acquired_epoch, tz=timezone.utc).isoformat()
        locks.append({
            "spawn": spawn_id,
            "path": raw_glob,
            "acquired_at": acquired_at,
            "age_seconds": age,
        })

    return {"locks": locks}


@router.get("/agents/spawn-preflight")
async def spawn_preflight(paths: Optional[str] = Query(default=None)):
    """Check whether the given paths can be locked without conflict.

    Query param ``paths`` is a comma-separated list of path globs.
    Always returns HTTP 200; a non-empty ``conflicts`` list means the
    spawn would get a 409. Shape matches the lock_conflict 409 body so
    the frontend can reuse its conflict-display code.
    """
    from services.spawn_isolation import compute_path_conflicts, manual_lock_conflicts

    path_list = [p.strip() for p in paths.split(",")] if paths else []
    raw_conflicts = compute_path_conflicts(path_list) + await manual_lock_conflicts(path_list)
    return {
        "conflicts": [
            {"requested": req, "held_by_spawn": holder_id, "held_path": holder_glob}
            for req, holder_id, holder_glob in raw_conflicts
        ]
    }


@router.delete("/agents/locks/{lock_name:path}")
async def release_lock(lock_name: str):
    """Force release a coordination lock by name.

    ``:path`` because lock names are usually file paths: the UI sends
    ``encodeURIComponent(name)`` and the router sees the decoded slashes.
    """
    try:
        result = await ostk.release_lock(lock_name)
    except OstkLockUnavailableError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except OstkError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"result": result, "lock": lock_name, "action": "released"}
