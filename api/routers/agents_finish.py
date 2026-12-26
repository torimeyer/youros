"""Finishing touches on an agent's work: merge, undo, pin a decision, hand off.

Part of ``routers.agents``, which includes this router. Import that module, not
this one, so every route is registered in the right order.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import asyncio

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from routers import agents as core

router = APIRouter()


class _AgentMergeAndReapRequest(BaseModel):
    repo_path: Optional[str] = None
    branch_name: Optional[str] = None
    worktree_path: Optional[str] = None
    target_branch: Optional[str] = None


class _AgentResetSavePointRequest(BaseModel):
    worktree_path: Optional[str] = None
    base_sha: Optional[str] = None
    repo_path: Optional[str] = None


class _AgentPinDecisionRequest(BaseModel):
    key: str
    value: str
    reason: Optional[str] = None
    repo_path: Optional[str] = None


@router.post("/agents/{name}/merge-and-reap")
async def merge_and_reap_agent_endpoint(
    name: str,
    body: Optional[_AgentMergeAndReapRequest] = Body(default=None),
):
    from services.spawn_pipeline import (
        BranchNotFoundError,
        MergeConflictError,
        merge_and_reap_worktree,
        resolve_target_repo,
    )

    canonical = core._resolve_agent_name(name)
    meta = core.agent_metadata.get(canonical)
    if meta is None and (body is None or not body.branch_name):
        raise HTTPException(status_code=404, detail=f"Agent {name!r} not found")

    explicit_repo = (body.repo_path if body else None) or (meta or {}).get("repo_path")
    repo_root = resolve_target_repo(explicit_repo)

    branch_name = (
        (body.branch_name if body else None)
        or (meta or {}).get("branch_name")
        or (meta or {}).get("worktree_branch")
    )
    if not branch_name:
        raise HTTPException(
            status_code=400,
            detail=f"Agent {name!r} has no worktree branch recorded to merge",
        )

    wt_raw = (body.worktree_path if body else None) or (meta or {}).get("worktree_path")
    wt_path = Path(wt_raw) if wt_raw else None
    target_branch = body.target_branch if body else None

    try:
        result = await asyncio.to_thread(
            merge_and_reap_worktree,
            repo_root=repo_root,
            branch_name=branch_name,
            worktree_path=wt_path,
            target_branch=target_branch,
        )
    except MergeConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except BranchNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    merged_at = datetime.now(timezone.utc).isoformat()
    if meta is not None:
        meta["merged_at"] = merged_at
        meta["merged_sha"] = result.get("merged_sha")
        await core._save_agent_state_async()

    return {"agent": canonical, "merged_at": merged_at, **result}


@router.post("/agents/{name}/reset-save-point")
async def reset_agent_save_point_endpoint(
    name: str,
    body: Optional[_AgentResetSavePointRequest] = Body(default=None),
):
    from services.spawn_pipeline import reset_to_save_point

    canonical = core._resolve_agent_name(name)
    meta = core.agent_metadata.get(canonical)
    if meta is None and (body is None or not (body.worktree_path and body.base_sha)):
        raise HTTPException(status_code=404, detail=f"Agent {name!r} not found")

    wt_raw = (body.worktree_path if body else None) or (meta or {}).get("worktree_path")
    if not wt_raw:
        raise HTTPException(
            status_code=400,
            detail=f"Agent {name!r} has no worktree_path recorded",
        )

    base_sha = (body.base_sha if body else None) or (meta or {}).get("base_sha")
    if not base_sha:
        raise HTTPException(
            status_code=400,
            detail=f"Agent {name!r} has no base_sha save point recorded",
        )

    repo_raw = (body.repo_path if body else None) or (meta or {}).get("repo_path")
    repo_root = Path(repo_raw) if repo_raw else None

    try:
        result = await asyncio.to_thread(
            reset_to_save_point,
            worktree_path=Path(wt_raw),
            base_sha=base_sha,
            repo_root=repo_root,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if meta is not None:
        meta["last_reset_at"] = datetime.now(timezone.utc).isoformat()
        await core._save_agent_state_async()

    return {"agent": canonical, **result}


@router.post("/agents/{name}/pin-decision")
async def pin_agent_decision_endpoint(
    name: str,
    body: _AgentPinDecisionRequest,
):
    from services.spawn_pipeline import pin_decision, resolve_target_repo

    canonical = core._resolve_agent_name(name)
    meta = core.agent_metadata.get(canonical)
    explicit_repo = body.repo_path or (meta or {}).get("repo_path")
    repo_root = resolve_target_repo(explicit_repo)

    try:
        result = await asyncio.to_thread(
            pin_decision,
            repo_root=repo_root,
            key=body.key,
            value=body.value,
            reason=body.reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"agent": canonical, **result}


class _AgentRuntimeHandoffRequest(BaseModel):
    target_runtime: str
    target_model: Optional[str] = None
    task_id: Optional[str] = None
    transition_note: Optional[str] = None
    repo_path: Optional[str] = None
    context_pages: Optional[list[str]] = None


@router.post("/agents/{name}/handoff-runtime")
async def handoff_agent_runtime_endpoint(
    name: str,
    body: _AgentRuntimeHandoffRequest,
):
    """Hand off an agent's worktree and task context across runtimes via ostk handoff (->3095)."""
    from services.ostk_handoff import execute_runtime_handoff
    from services.runtime_provider import SpawnNotSupportedError

    try:
        return await execute_runtime_handoff(
            target_runtime=body.target_runtime,
            agent_name=name,
            target_model=body.target_model,
            task_id=body.task_id,
            transition_note=body.transition_note,
            repo_path=body.repo_path,
            context_pages=body.context_pages,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SpawnNotSupportedError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
