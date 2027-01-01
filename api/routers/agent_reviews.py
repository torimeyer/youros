"""API endpoints and background orchestrator for independent pre-merge review.

Provides:
- ``GET /api/review-gate/status``: lightweight gate status check for hooks and UI
- ``GET /api/agents/{name}/review``: current review record for an agent's branch, or null
- ``POST /api/agents/{name}/review``: run or rerun independent review for an agent
- ``POST /api/agents/{name}/review/override``: record a Merge anyway override for the current commit
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, Header, HTTPException, Query, Response
from pydantic import BaseModel

from services.event_bus import AGENT_COMPLETED, bus as event_bus
from services.native_approval import authorize
from services.review_gate import (
    canonical_repo_path,
    carry_forward_confirmations,
    compute_requirements_hash,
    confirm_requirement,
    create_or_load_record,
    extract_requirements_for_review,
    load_record,
    record_override,
    recover_interrupted_reviews,
    review_key,
    save_record,
    worktree_has_uncommitted_changes,
)
from services.settings_store import (
    get_review_gate_config,
    get_review_gate_max_revisions,
    get_review_gate_reviewer,
    is_review_gate_enabled,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_MAX_CONCURRENT_REVIEWS = 2
_REVIEW_SEMAPHORE: Optional[asyncio.Semaphore] = None
_ACTIVE_REVIEW_TASKS: dict[str, asyncio.Task] = {}
_ACTIVE_REVIEW_FINGERPRINTS: dict[str, tuple[str, str]] = {}
_LISTENER_TASK: Optional[asyncio.Task] = None
_SWEEP_TASK: Optional[asyncio.Task] = None

AGENT_REVIEW_UPDATED = "agent.review_updated"


class _ReviewRunRequest(BaseModel):
    force: bool = True


class _ReviewOverrideRequest(BaseModel):
    reason: str


class _ConfirmRequirementRequest(BaseModel):
    requirement_id: str
    note: str
    head_sha: str
    requirements_hash: str
    round_index: int
    confirm: bool = False


def _get_review_semaphore() -> asyncio.Semaphore:
    global _REVIEW_SEMAPHORE
    if _REVIEW_SEMAPHORE is None:
        _REVIEW_SEMAPHORE = asyncio.Semaphore(_MAX_CONCURRENT_REVIEWS)
    return _REVIEW_SEMAPHORE


def _git_stdout(cwd: Path, *args: str) -> Optional[str]:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return None
    if res.returncode != 0:
        return None
    return res.stdout.strip()


def _detect_builder_runtime(meta: dict[str, Any]) -> str:
    runtime = str(meta.get("runtime") or "").strip().lower()
    if runtime in {"codex", "gemini", "claude"}:
        return runtime
    model = str(meta.get("model") or "").strip().lower()
    if "codex" in model or "gpt" in model:
        return "codex"
    if "gemini" in model:
        return "gemini"
    return "claude"


def _resolve_agent_branch_context(name: str) -> tuple[str, dict[str, Any], Path, str, Optional[Path]]:
    from routers import agents as core
    from services.spawn_pipeline import resolve_target_repo

    canonical = core._resolve_agent_name(name)
    meta = core.agent_metadata.get(canonical)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"Agent {name!r} not found")

    branch_name = (meta.get("branch_name") or meta.get("worktree_branch") or "").strip()
    if not branch_name:
        raise HTTPException(
            status_code=400,
            detail=f"Agent {name!r} has no worktree branch to review.",
        )
    repo_root = resolve_target_repo(meta.get("repo_path"))
    wt_raw = meta.get("worktree_path")
    wt_path = Path(wt_raw) if wt_raw else None
    return canonical, meta, repo_root, branch_name, wt_path


def _resolve_spec_and_task(
    canonical: str,
    meta: dict[str, Any],
    existing_rec: Optional[dict] = None,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    task_id = meta.get("needle_id") or meta.get("task_id") or (existing_rec or {}).get("task_id")
    spec_path = meta.get("spec_path") or (existing_rec or {}).get("spec_path")
    task_title = meta.get("task")
    task_description = meta.get("task_description")

    if not spec_path and task_id:
        try:
            from routers import specs as specs_mod
            norm_tid = str(task_id).strip().lstrip("\u2192")
            spec_path = specs_mod._spec_task_origin.get(norm_tid)
        except Exception:
            pass
    if not task_id:
        try:
            from routers import specs as specs_mod
            for tid, aname in specs_mod._task_assignments.items():
                if aname == canonical:
                    task_id = tid
                    if not spec_path:
                        spec_path = specs_mod._spec_task_origin.get(tid)
                    break
        except Exception:
            pass

    return (
        str(task_id) if task_id else None,
        str(spec_path) if spec_path else None,
        str(task_title) if task_title else None,
        str(task_description) if task_description else None,
    )


async def _publish_review_event(agent_name: str, rec: dict) -> None:
    try:
        await event_bus.publish(
            AGENT_REVIEW_UPDATED,
            {
                "agent": agent_name,
                "branch_name": rec.get("branch_name"),
                "state": rec.get("state"),
                "reviewer_runtime": rec.get("reviewer_runtime"),
                "reason": rec.get("reason"),
            },
        )
    except Exception:
        pass


def _format_findings_transition_note(
    requirements: list[dict],
    findings: list[dict],
    revision_num: int,
    max_revisions: int,
) -> str:
    lines = [
        f"Independent review requested changes (revision {revision_num} of {max_revisions}).",
        "Fix every unmet requirement and blocking finding below, run tests, and commit on this same worktree branch.",
        "",
    ]
    unmet = [r for r in requirements if r.get("result") != "met"]
    if unmet:
        lines.append("Requirements needing work:")
        for r in unmet:
            ev = f" ({r['evidence']})" if r.get("evidence") else ""
            lines.append(f"- [{r['id']}] ({r.get('result')}) {r.get('text')}{ev}")
        lines.append("")
    blocking = [f for f in findings if f.get("blocking")]
    if blocking:
        lines.append("Blocking findings:")
        for f in blocking:
            loc = f"{f.get('file')}:{f.get('line')}" if f.get("file") and f.get("line") else (f.get("file") or "general")
            lines.append(f"- {loc}: {f.get('message')}")
        lines.append("")
    return "\n".join(lines).strip()


async def run_review_for_agent(
    agent_name: str,
    *,
    force: bool = False,
) -> Optional[dict]:
    """Execute one independent review round for ``agent_name`` and handle revision handoff."""
    from routers import agents as core
    from services.git_receipts import verify_task_receipt
    from services.review_runner import run_independent_review
    from services import chatgpt_sign_in, run_limits
    from services.spawn_pipeline import _determine_target_branch, resolve_target_repo

    canonical = core._resolve_agent_name(agent_name)
    meta = core.agent_metadata.get(canonical)
    if meta is None:
        return None
    if meta.get("status") != "completed" and not force:
        return None

    branch_name = (meta.get("branch_name") or meta.get("worktree_branch") or "").strip()
    if not branch_name:
        return None

    repo_root = resolve_target_repo(meta.get("repo_path"))
    wt_raw = meta.get("worktree_path")
    wt_path = Path(wt_raw) if wt_raw else None

    existing_rec = load_record(repo_root, branch_name)
    task_id, spec_path, task_title, task_description = _resolve_spec_and_task(
        canonical, meta, existing_rec
    )
    reviewer_runtime = get_review_gate_reviewer()
    builder_runtime = _detect_builder_runtime(meta)

    rec = create_or_load_record(
        repo_path=repo_root,
        branch_name=branch_name,
        task_id=task_id,
        spec_path=spec_path,
        reviewer_runtime=reviewer_runtime,
        builder_runtime=builder_runtime,
    )
    rec["max_revisions"] = get_review_gate_max_revisions()
    rec["latest_agent"] = canonical

    if not reviewer_runtime:
        rec["state"] = "needs_you"
        rec["reason"] = "No reviewer is chosen in Settings yet."
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    head_sha = await asyncio.to_thread(
        _git_stdout, repo_root, "rev-parse", "--verify", f"refs/heads/{branch_name}"
    )
    if not head_sha:
        rec["state"] = "needs_you"
        rec["reason"] = f"Branch '{branch_name}' was not found."
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    if await asyncio.to_thread(worktree_has_uncommitted_changes, wt_path):
        rec["state"] = "needs_you"
        rec["reason"] = "Worktree has uncommitted changes. Commit or clean them before review."
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    # Step 2: Check verified receipt before spending a reviewer run.
    receipt = await asyncio.to_thread(
        verify_task_receipt,
        repo_root=repo_root,
        worktree_path=wt_path,
        branch_name=branch_name,
        base_sha=meta.get("base_sha"),
        task_id=task_id,
    )
    if not receipt.verified:
        missing = "; ".join(receipt.missing_reasons) if receipt.missing_reasons else "Receipt is not verified."
        rec["state"] = "needs_you"
        rec["reason"] = f"Receipt is not verified: {missing}"
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    # Resolve requirements and hash.
    requirements = extract_requirements_for_review(
        spec_path=spec_path,
        task_id=task_id,
        task_title=task_title,
        task_description=task_description,
        repo_root=repo_root,
    )
    if not requirements:
        rec["state"] = "needs_you"
        rec["reason"] = "No requirements were found on the linked spec or task."
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    req_hash = compute_requirements_hash(requirements)
    key = review_key(repo_root, branch_name)
    fingerprint = (head_sha, req_hash)

    # Deduplicate: skip if we already reviewed this exact commit + requirements hash (unless force rerun).
    if not force:
        if _ACTIVE_REVIEW_FINGERPRINTS.get(key) == fingerprint:
            return rec
        rounds = rec.get("rounds") or []
        if rounds:
            last = rounds[-1]
            if last.get("head_sha") == head_sha and last.get("requirements_hash") == req_hash:
                if rec.get("state") in {"approved", "needs_you", "revising", "merged"}:
                    return rec

    target_branch = _determine_target_branch(repo_root, branch_name, meta.get("target_branch"))
    merge_base_sha = (
        await asyncio.to_thread(_git_stdout, repo_root, "merge-base", target_branch, head_sha)
        or meta.get("base_sha")
        or ""
    )
    if not merge_base_sha:
        rec["state"] = "needs_you"
        rec["reason"] = f"Could not determine merge base between '{target_branch}' and '{branch_name}'."
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    prior_findings: Optional[list[dict]] = None
    if rec.get("rounds"):
        prev_findings = rec["rounds"][-1].get("findings")
        if isinstance(prev_findings, list) and prev_findings:
            prior_findings = prev_findings

    run_id = str(meta.get("workflow_run_id") or meta.get("run_id") or "")
    limited_run = run_limits.get_run(run_id) if run_id else None
    review_reservation = None
    _ACTIVE_REVIEW_FINGERPRINTS[key] = fingerprint
    rec["state"] = "reviewing"
    rec["reason"] = None
    save_record(rec)
    await _publish_review_event(canonical, rec)

    try:
        async with _get_review_semaphore():
            reviewer_auth = {}
            if reviewer_runtime == "codex" and chatgpt_sign_in.status()["state"] in ("ready", "plan_off"):
                reviewer_auth["codex_access_token"] = await chatgpt_sign_in.access_token()
                reviewer_auth["codex_account_email"] = chatgpt_sign_in.status().get("email")
            if limited_run:
                gate = run_limits.may_i_start_agent(
                    run_id,
                    caller_kind="review",
                    agent_name=f"{canonical}-review",
                    provider=reviewer_runtime,
                    codex_account_email=reviewer_auth.get("codex_account_email"),
                )
                if not gate["allowed"]:
                    rec.update(state="needs_you", reason=gate["message"])
                    save_record(rec)
                    await _publish_review_event(canonical, rec)
                    return rec
                review_reservation = gate["reservation_id"]
            run_result = await asyncio.to_thread(
                run_independent_review,
                repo_root=repo_root,
                head_sha=head_sha,
                merge_base_sha=merge_base_sha,
                reviewer_runtime=reviewer_runtime,
                requirements=requirements,
                test_runs=receipt.test_runs,
                prior_findings=prior_findings,
                **reviewer_auth,
            )
    except asyncio.CancelledError:
        rec = load_record(repo_root, branch_name) or rec
        if rec.get("state") == "reviewing":
            rec["state"] = "needs_you"
            rec["reason"] = "Review was cancelled."
            save_record(rec)
        raise
    except Exception as exc:
        logger.exception("Independent review failed unexpectedly for %s", canonical)
        rec = load_record(repo_root, branch_name) or rec
        rec["state"] = "needs_you"
        rec["reason"] = f"Review could not complete: {exc}"
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec
    finally:
        if review_reservation:
            run_limits.mark_agent_ended(run_id, reservation_id=review_reservation)
        if _ACTIVE_REVIEW_FINGERPRINTS.get(key) == fingerprint:
            _ACTIVE_REVIEW_FINGERPRINTS.pop(key, None)

    rec = load_record(repo_root, branch_name) or rec
    # If the branch was merged or overridden while reviewing, respect that state.
    if rec.get("state") == "merged":
        return rec

    carried_reqs = carry_forward_confirmations(
        rec.get("rounds") or [],
        list(run_result.requirements),
        head_sha,
        req_hash,
    )
    effective_outcome = run_result.outcome
    effective_reason = run_result.reason
    if (
        effective_outcome == "needs_you"
        and carried_reqs
        and not any(f.get("blocking") for f in run_result.findings)
        and all(
            r.get("result") == "met"
            or (
                r.get("result") == "cannot_tell"
                and isinstance(r.get("human_confirmation"), dict)
                and r["human_confirmation"].get("head_sha") == head_sha
            )
            for r in carried_reqs
        )
    ):
        effective_outcome = "approved"
        effective_reason = None

    previews: list[dict] = []
    preview_status: Optional[str] = None
    rg_cfg = get_review_gate_config()
    if rg_cfg.get("visual_preview_enabled"):
        try:
            from services.review_preview import capture_review_previews

            changed_raw = await asyncio.to_thread(
                _git_stdout, repo_root, "diff", "--name-only", f"{merge_base_sha}..{head_sha}"
            )
            changed_list = [c.strip() for c in (changed_raw or "").splitlines() if c.strip()]
            previews, preview_status = await asyncio.to_thread(
                capture_review_previews,
                repo_path=repo_root,
                branch_name=branch_name,
                head_sha=head_sha,
                worktree_path=wt_path,
                preview_url=str(rg_cfg.get("preview_url") or ""),
                changed_files=changed_list,
            )
        except Exception as exc:
            logger.warning("review_gate.preview_capture_error err=%s", exc)
            preview_status = "failed"

    round_entry = {
        "head_sha": head_sha,
        "merge_base_sha": merge_base_sha,
        "builder_agent": canonical,
        "reviewer_runtime": reviewer_runtime,
        "requirements_hash": req_hash,
        "requirements": carried_reqs,
        "findings": run_result.findings,
        "outcome": effective_outcome,
        "reason": effective_reason,
        "previews": previews,
        "preview_status": preview_status,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    rec.setdefault("rounds", []).append(round_entry)

    if effective_outcome == "approved":
        rec["state"] = "approved"
        rec["reason"] = None
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    if effective_outcome == "changes_needed":
        max_rev = get_review_gate_max_revisions()
        if limited_run:
            max_rev = run_limits.require_run(run_id)["limits"]["max_repair_rounds_per_finding"]
        used = int(rec.get("revisions_used") or 0)
        if used < max_rev:
            if wt_path is None or not wt_path.exists():
                rec["state"] = "needs_you"
                rec["reason"] = "Changes are needed, but the original worktree no longer exists for automatic revision."
                save_record(rec)
                await _publish_review_event(canonical, rec)
                return rec

            repair_reservation = None
            if limited_run:
                gate = run_limits.may_i_start_agent(
                    run_id,
                    caller_kind="repair",
                    agent_name=f"{canonical}-repair",
                    provider=builder_runtime,
                    finding_id=f"{key}:{req_hash}",
                    repair_note=effective_reason,
                )
                if not gate["allowed"]:
                    rec.update(state="needs_you", reason=gate["message"])
                    save_record(rec)
                    await _publish_review_event(canonical, rec)
                    return rec
                repair_reservation = gate["reservation_id"]
            next_rev = used + 1
            rec["revisions_used"] = next_rev
            rec["state"] = "revising"
            rec["reason"] = f"Changes needed. Sending back to builder (revision {next_rev} of {max_rev})."
            save_record(rec)
            await _publish_review_event(canonical, rec)

            transition_note = _format_findings_transition_note(
                run_result.requirements,
                run_result.findings,
                next_rev,
                max_rev,
            )
            try:
                from services.ostk_handoff import execute_runtime_handoff

                handoff_res = await execute_runtime_handoff(
                    target_runtime=builder_runtime,
                    agent_name=canonical,
                    target_model=meta.get("model"),
                    task_id=task_id,
                    transition_note=transition_note,
                    repo_path=str(repo_root),
                    worktree_path=str(wt_path),
                    branch_name=branch_name,
                    base_sha=meta.get("base_sha") or merge_base_sha,
                    locks=meta.get("locks"),
                    workflow_run_id=run_id or None,
                    run_limit_reserved=bool(repair_reservation),
                )
                new_agent = handoff_res.get("to_agent") or handoff_res.get("agent_name")
                if not new_agent or handoff_res.get("ok") is False:
                    if repair_reservation:
                        run_limits.release_unused_reservation(run_id, repair_reservation)
                    raise RuntimeError("The builder could not restart in its original folder.")
                if new_agent:
                    if repair_reservation and handoff_res.get("pid"):
                        run_limits.attach_agent_pid(
                            run_id, repair_reservation, pid=handoff_res["pid"], agent_name=new_agent
                        )
                    new_meta = core.agent_metadata.get(new_agent)
                    if new_meta is not None:
                        if repair_reservation:
                            new_meta["run_limits_reservation_id"] = repair_reservation
                            new_meta["workflow_run_id"] = run_id
                        if spec_path:
                            new_meta["spec_path"] = spec_path
                        if task_title and not new_meta.get("task"):
                            new_meta["task"] = task_title
                        if task_description and not new_meta.get("task_description"):
                            new_meta["task_description"] = task_description
                    rec["latest_agent"] = new_agent
                    save_record(rec)
                    if task_id:
                        try:
                            from routers import specs as specs_mod
                            norm_tid = str(task_id).strip().lstrip("\u2192")
                            if norm_tid in specs_mod._task_assignments:
                                specs_mod._task_assignments[norm_tid] = new_agent
                                specs_mod._save_assignments()
                        except Exception:
                            pass
            except Exception as exc:
                logger.exception("Revision handoff failed for %s", canonical)
                rec["state"] = "needs_you"
                rec["reason"] = f"Changes needed, but sending work back to the builder failed: {exc}"
                save_record(rec)
                await _publish_review_event(canonical, rec)
            return rec

        rec["state"] = "needs_you"
        rec["reason"] = (
            f"Revision limit reached ({max_rev}). Review findings still need your decision."
        )
        save_record(rec)
        await _publish_review_event(canonical, rec)
        return rec

    rec["state"] = "needs_you"
    rec["reason"] = run_result.reason or "Reviewer could not approve this commit."
    save_record(rec)
    await _publish_review_event(canonical, rec)
    return rec


def schedule_review_for_agent(agent_name: str, *, force: bool = False) -> Optional[asyncio.Task]:
    """Schedule an independent review task if the review gate is enabled (deduplicated)."""
    if not is_review_gate_enabled() and not force:
        return None
    from routers import agents as core
    from services.spawn_pipeline import resolve_target_repo

    canonical = core._resolve_agent_name(agent_name)
    meta = core.agent_metadata.get(canonical)
    if meta is None:
        return None
    if meta.get("status") != "completed" and not force:
        return None
    branch_name = (meta.get("branch_name") or meta.get("worktree_branch") or "").strip()
    if not branch_name:
        return None

    repo_root = resolve_target_repo(meta.get("repo_path"))
    key = review_key(repo_root, branch_name)
    existing_task = _ACTIVE_REVIEW_TASKS.get(key)
    if existing_task is not None and not existing_task.done():
        if not force:
            return existing_task
        existing_task.cancel()

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    task = loop.create_task(run_review_for_agent(canonical, force=force))
    _ACTIVE_REVIEW_TASKS[key] = task

    def _cleanup(_t: asyncio.Task) -> None:
        if _ACTIVE_REVIEW_TASKS.get(key) is _t:
            _ACTIVE_REVIEW_TASKS.pop(key, None)

    task.add_done_callback(_cleanup)
    return task


async def start_review_gate_background() -> None:
    """Recover interrupted reviews and start the completion listener + fallback sweep."""
    global _LISTENER_TASK, _SWEEP_TASK
    recovered = await asyncio.to_thread(recover_interrupted_reviews)
    if recovered:
        logger.info("review_gate.startup_recovered count=%d", recovered)

    if _LISTENER_TASK is None or _LISTENER_TASK.done():
        _LISTENER_TASK = asyncio.create_task(_event_bus_review_listener())
    if _SWEEP_TASK is None or _SWEEP_TASK.done():
        _SWEEP_TASK = asyncio.create_task(_missed_completion_sweep_loop())


async def _event_bus_review_listener() -> None:
    async with event_bus.subscribe() as queue:
        while True:
            event = await queue.get()
            ev_type = event.type if hasattr(event, "type") else (event.get("type") if isinstance(event, dict) else None)
            if ev_type != AGENT_COMPLETED:
                continue
            if not is_review_gate_enabled():
                continue
            data = event.payload if hasattr(event, "payload") else (event.get("data") or event.get("payload") or {})
            status = str(data.get("status") or "").strip().lower()
            name = str(data.get("name") or data.get("agent") or "").strip()
            if not name:
                continue
            if status and status != "completed":
                continue
            schedule_review_for_agent(name, force=False)


async def _missed_completion_sweep_loop() -> None:
    """Safety net for EventBus queue drops: check completed worktree agents every 30s."""
    while True:
        await asyncio.sleep(30)
        if not is_review_gate_enabled():
            continue
        try:
            from routers import agents as core
            from services.spawn_pipeline import resolve_target_repo

            for name, meta in list(core.agent_metadata.items()):
                if not isinstance(meta, dict):
                    continue
                if meta.get("status") != "completed" or meta.get("merged_at"):
                    continue
                branch = (meta.get("branch_name") or meta.get("worktree_branch") or "").strip()
                if not branch:
                    continue
                repo_root = resolve_target_repo(meta.get("repo_path"))
                rec = load_record(repo_root, branch)
                if rec is None:
                    schedule_review_for_agent(name, force=False)
        except Exception:
            logger.debug("review_gate.sweep_error", exc_info=True)


@router.get("/review-gate/status")
async def get_review_gate_status_endpoint():
    from services.review_preview import is_playwright_available

    cfg = get_review_gate_config()
    cfg["playwright_available"] = is_playwright_available()
    return cfg


@router.get("/agents/{name}/review")
async def get_agent_review_endpoint(name: str):
    from routers import agents as core
    from services.spawn_pipeline import resolve_target_repo

    canonical = core._resolve_agent_name(name)
    meta = core.agent_metadata.get(canonical)
    if meta is None:
        return None
    branch_name = (meta.get("branch_name") or meta.get("worktree_branch") or "").strip()
    if not branch_name:
        return None
    repo_root = resolve_target_repo(meta.get("repo_path"))
    return load_record(repo_root, branch_name)


@router.get("/agents/{name}/review/diff")
async def get_agent_review_diff_endpoint(
    name: str,
    file: Optional[str] = Query(default=None),
    line: Optional[int] = Query(default=None, ge=1),
):
    from services.review_runner import get_clean_diff_hunks
    from services.spawn_pipeline import _determine_target_branch

    canonical, meta, repo_root, branch_name, _wt_path = _resolve_agent_branch_context(name)
    rec = load_record(repo_root, branch_name)
    rounds = (rec or {}).get("rounds") or []
    if rounds:
        latest = rounds[-1]
        head_sha = str(latest.get("head_sha") or "")
        merge_base_sha = str(latest.get("merge_base_sha") or "")
    else:
        head_sha = await asyncio.to_thread(
            _git_stdout, repo_root, "rev-parse", "--verify", f"refs/heads/{branch_name}"
        ) or ""
        target_branch = _determine_target_branch(repo_root, branch_name, meta.get("target_branch"))
        merge_base_sha = (
            await asyncio.to_thread(_git_stdout, repo_root, "merge-base", target_branch, head_sha)
            or str(meta.get("base_sha") or "")
        )

    if not head_sha or not merge_base_sha:
        raise HTTPException(
            status_code=404,
            detail="Could not resolve commits for this branch diff.",
        )

    return await asyncio.to_thread(
        get_clean_diff_hunks,
        repo_root=repo_root,
        merge_base_sha=merge_base_sha,
        head_sha=head_sha,
        file_path=file,
        target_line=line,
    )


async def _check_approved_head(repo_root: Path, branch: str, expected: str):
    current = await asyncio.to_thread(_git_stdout, repo_root, "rev-parse", "--verify", f"refs/heads/{branch}")
    if not current or current != expected:
        raise HTTPException(409, "The branch changed. Review its current commit first.")


@router.post("/agents/{name}/review/confirm-requirement")
async def confirm_agent_review_requirement_endpoint(
    name: str,
    body: _ConfirmRequirementRequest,
    x_youros_confirm: Optional[str] = Header(default=None, alias="X-YourOS-Confirm"),
):
    if x_youros_confirm != "1" or not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation (X-YourOS-Confirm: 1 and confirm=true) is required.",
        )
    canonical, _meta, repo_root, branch_name, _wt_path = _resolve_agent_branch_context(name)

    await _check_approved_head(repo_root, branch_name, body.head_sha)
    actor = await authorize(
        "review.confirm", f"{branch_name} at {body.head_sha}, requirement {body.requirement_id}, round {body.round_index}"
    )
    await _check_approved_head(repo_root, branch_name, body.head_sha)

    try:
        updated = await asyncio.to_thread(
            confirm_requirement,
            repo_path=repo_root,
            branch_name=branch_name,
            head_sha=body.head_sha,
            requirements_hash=body.requirements_hash,
            round_index=body.round_index,
            requirement_id=body.requirement_id,
            note=body.note,
            actor=actor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    await _publish_review_event(canonical, updated)
    return updated


@router.get("/agents/{name}/review/screenshots/{commit_prefix}/{filename}")
async def get_agent_review_screenshot_endpoint(
    name: str,
    commit_prefix: str,
    filename: str,
):
    from services.review_preview import resolve_registered_screenshot_path

    _canonical, _meta, repo_root, branch_name, _wt_path = _resolve_agent_branch_context(name)
    rec = load_record(repo_root, branch_name)
    if rec is None:
        raise HTTPException(status_code=404, detail="Review record not found.")

    resolved = resolve_registered_screenshot_path(
        record=rec,
        commit_prefix=commit_prefix,
        filename=filename,
    )
    if resolved is None:
        raise HTTPException(status_code=404, detail="Preview screenshot not found.")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(resolved), flags)
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(10 * 1024 * 1024)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Preview screenshot could not be read.") from exc

    return Response(
        content=data,
        media_type="image/png",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/agents/{name}/review")
async def trigger_agent_review_endpoint(
    name: str,
    body: Optional[_ReviewRunRequest] = Body(default=None),
):
    canonical, meta, repo_root, branch_name, _wt_path = _resolve_agent_branch_context(name)
    force = body.force if body is not None else True
    existing = load_record(repo_root, branch_name)
    task_id, spec_path, _, _ = _resolve_spec_and_task(canonical, meta, existing)
    rec = create_or_load_record(
        repo_path=repo_root,
        branch_name=branch_name,
        task_id=task_id,
        spec_path=spec_path,
        reviewer_runtime=get_review_gate_reviewer(),
        builder_runtime=_detect_builder_runtime(meta),
    )
    schedule_review_for_agent(canonical, force=force)
    return load_record(repo_root, branch_name) or rec


@router.post("/agents/{name}/review/override")
async def override_agent_review_endpoint(
    name: str,
    body: _ReviewOverrideRequest,
):
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(
            status_code=400,
            detail="Please enter a reason before using Merge anyway.",
        )

    canonical, meta, repo_root, branch_name, _wt_path = _resolve_agent_branch_context(name)
    head_sha = await asyncio.to_thread(
        _git_stdout, repo_root, "rev-parse", "--verify", f"refs/heads/{branch_name}"
    )
    if not head_sha:
        raise HTTPException(
            status_code=404,
            detail=f"Branch '{branch_name}' was not found in {repo_root}.",
        )

    from services.workflows import check_agent_run_final_approval

    allowed, refusal = check_agent_run_final_approval(meta, head_sha)
    if not allowed:
        raise HTTPException(status_code=403, detail=refusal)
    actor = await authorize("review.override", f"{branch_name} at {head_sha} in {repo_root}")
    await _check_approved_head(repo_root, branch_name, head_sha)

    # Cancel any in-flight review task on this branch so it does not overwrite state unexpectedly.
    key = review_key(repo_root, branch_name)
    active = _ACTIVE_REVIEW_TASKS.get(key)
    if active is not None and not active.done():
        active.cancel()

    existing = load_record(repo_root, branch_name)
    task_id, spec_path, _, _ = _resolve_spec_and_task(canonical, meta, existing)
    updated = record_override(
        repo_path=repo_root,
        branch_name=branch_name,
        head_sha=head_sha,
        reason=reason,
        actor=actor,
        task_id=task_id,
        spec_path=spec_path,
    )
    await _publish_review_event(canonical, updated)
    return updated
