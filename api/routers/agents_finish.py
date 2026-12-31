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
    from services.review_gate import (
        canonical_repo_path,
        check_merge_allowed,
        compute_requirements_hash,
        extract_requirements_for_review,
        load_record,
        mark_record_merged,
    )
    from services.settings_store import is_review_gate_enabled
    from services.spawn_pipeline import (
        BranchNotFoundError,
        MergeBlockedError,
        MergeConflictError,
        _determine_target_branch,
        merge_and_reap_worktree,
        resolve_target_repo,
    )

    gate_on = is_review_gate_enabled()
    canonical = core._resolve_agent_name(name)
    meta = core.agent_metadata.get(canonical)
    if meta is None:
        if gate_on or body is None or not body.branch_name:
            raise HTTPException(status_code=404, detail=f"Agent {name!r} not found")

    # Merging removes the agent's folder, so it must not be working in it.
    if meta is not None and core._agent_is_still_working(meta):
        raise HTTPException(
            status_code=409,
            detail=f"Agent '{canonical}' is still working. Stop it or wait for it to finish, then merge.",
        )

    if gate_on and meta is not None:
        # Trust server-recorded git locations when the review gate is on and reject caller mismatches.
        recorded_repo = meta.get("repo_path")
        repo_root = resolve_target_repo(recorded_repo)
        if body and body.repo_path and canonical_repo_path(body.repo_path) != canonical_repo_path(repo_root):
            raise HTTPException(
                status_code=409,
                detail="Requested repository path does not match the agent's recorded repository.",
            )
        branch_name = meta.get("branch_name") or meta.get("worktree_branch")
        if body and body.branch_name and branch_name and body.branch_name.strip() != branch_name.strip():
            raise HTTPException(
                status_code=409,
                detail="Requested branch does not match the agent's recorded branch.",
            )
        wt_raw = meta.get("worktree_path")
        if body and body.worktree_path and wt_raw and canonical_repo_path(body.worktree_path) != canonical_repo_path(wt_raw):
            raise HTTPException(
                status_code=409,
                detail="Requested worktree path does not match the agent's recorded worktree.",
            )
        wt_path = Path(wt_raw) if wt_raw else None
        target_branch = meta.get("target_branch") or None
        if body and body.target_branch and target_branch and body.target_branch.strip() != target_branch.strip():
            raise HTTPException(
                status_code=409,
                detail="Requested target branch does not match the agent's recorded target branch.",
            )
    else:
        explicit_repo = (body.repo_path if body else None) or (meta or {}).get("repo_path")
        repo_root = resolve_target_repo(explicit_repo)
        branch_name = (
            (body.branch_name if body else None)
            or (meta or {}).get("branch_name")
            or (meta or {}).get("worktree_branch")
        )
        wt_raw = (body.worktree_path if body else None) or (meta or {}).get("worktree_path")
        wt_path = Path(wt_raw) if wt_raw else None
        target_branch = body.target_branch if body else None

    if not branch_name:
        raise HTTPException(
            status_code=400,
            detail=f"Agent {name!r} has no worktree branch recorded to merge",
        )

    expected_sha: Optional[str] = None
    gate_record: Optional[dict] = None
    if gate_on:
        resolved_target = _determine_target_branch(repo_root, branch_name, target_branch)
        rec = load_record(repo_root, branch_name)
        task_id = (meta or {}).get("needle_id") or (rec or {}).get("task_id")
        spec_path = (meta or {}).get("spec_path") or (rec or {}).get("spec_path")
        current_req_hash: Optional[str] = None
        if spec_path or task_id:
            reqs = extract_requirements_for_review(
                spec_path=spec_path,
                task_id=str(task_id) if task_id else None,
                task_title=(meta or {}).get("task"),
                task_description=(meta or {}).get("task_description"),
                repo_root=repo_root,
            )
            if reqs:
                current_req_hash = compute_requirements_hash(reqs)

        decision = await asyncio.to_thread(
            check_merge_allowed,
            repo_root=repo_root,
            branch_name=branch_name,
            worktree_path=wt_path,
            task_id=str(task_id) if task_id else None,
            base_sha=(meta or {}).get("base_sha"),
            target_branch=resolved_target,
            current_requirements_hash=current_req_hash,
            gate_enabled=True,
        )
        if not decision.allowed:
            raise HTTPException(status_code=409, detail=decision.reason)
        expected_sha = decision.expected_sha
        gate_record = decision.record

    try:
        result = await asyncio.to_thread(
            merge_and_reap_worktree,
            repo_root=repo_root,
            branch_name=branch_name,
            worktree_path=wt_path,
            target_branch=target_branch,
            expected_sha=expected_sha,
        )
    except MergeBlockedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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

    if gate_on:
        mark_record_merged(repo_root, branch_name, str(result.get("merged_sha") or ""))

    # Tasks wait for the merge whether or not review is on, so close them here.
    task_ids_to_close: list[str] = []
    if meta:
        if meta.get("needle_id"):
            task_ids_to_close.append(str(meta["needle_id"]))
        for extra_nid in meta.get("needle_ids") or []:
            if str(extra_nid) not in task_ids_to_close:
                task_ids_to_close.append(str(extra_nid))
    if gate_record and gate_record.get("task_id"):
        rec_tid = str(gate_record["task_id"])
        if rec_tid not in task_ids_to_close:
            task_ids_to_close.append(rec_tid)
    for tid in task_ids_to_close:
        try:
            await core.ostk.close_task(f"→{tid.lstrip('→')}", closed_reason="completed")
        except Exception:
            pass
    try:
        from routers.specs import close_spec_builder_task
        await close_spec_builder_task(canonical, task_id=task_ids_to_close[0] if task_ids_to_close else None)
    except Exception:
        pass

    return {"agent": canonical, "merged_at": merged_at, **result}


@router.post("/agents/{name}/reset-save-point")
async def reset_agent_save_point_endpoint(
    name: str,
    body: Optional[_AgentResetSavePointRequest] = Body(default=None),
):
    from services.review_gate import canonical_repo_path
    from services.settings_store import is_review_gate_enabled
    from services.spawn_pipeline import reset_to_save_point

    gate_on = is_review_gate_enabled()
    canonical = core._resolve_agent_name(name)
    meta = core.agent_metadata.get(canonical)
    if meta is None:
        if gate_on or body is None or not (body.worktree_path and body.base_sha):
            raise HTTPException(status_code=404, detail=f"Agent {name!r} not found")

    if gate_on and meta is not None:
        wt_raw = meta.get("worktree_path")
        if body and body.worktree_path and wt_raw and canonical_repo_path(body.worktree_path) != canonical_repo_path(wt_raw):
            raise HTTPException(
                status_code=409,
                detail="Reset is restricted to the agent's recorded worktree.",
            )
        base_sha = meta.get("base_sha") or (body.base_sha if body else None)
        repo_raw = meta.get("repo_path")
    else:
        wt_raw = (body.worktree_path if body else None) or (meta or {}).get("worktree_path")
        base_sha = (body.base_sha if body else None) or (meta or {}).get("base_sha")
        repo_raw = (body.repo_path if body else None) or (meta or {}).get("repo_path")

    if not wt_raw:
        raise HTTPException(
            status_code=400,
            detail=f"Agent {name!r} has no worktree_path recorded",
        )
    if not base_sha:
        raise HTTPException(
            status_code=400,
            detail=f"Agent {name!r} has no base_sha save point recorded",
        )

    repo_root = Path(repo_raw) if repo_raw else None
    if gate_on and repo_root is not None and canonical_repo_path(wt_raw) == canonical_repo_path(repo_root):
        raise HTTPException(
            status_code=409,
            detail="Cannot reset the main repository checkout via the agent save-point endpoint.",
        )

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
