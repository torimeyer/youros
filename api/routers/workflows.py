"""Workflow router - multi-agent pipeline, plan stage, run-limits, and approval endpoints."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict

from services import native_approval, push, recent_deletes, run_limits
from services.automation_templates import BUILTIN_AUTOMATION_TEMPLATES
from services.plan_workflow_templates import (
    PlanWorkflowValidationError,
    list_plan_workflow_templates,
    get_plan_workflow_template,
)
from services.remote_access import (
    is_remote_request,
    redact_plan_payload_for_remote,
    remote_permission,
)
from services.workflow_portability import (
    SensitiveWorkflowDataError,
    export_reusable_workflow,
    instantiate_reusable_workflow_for_project,
)
from services.workflows import (
    ActiveRunVersionChangeConfirmationError,
    STEP_PENDING,
    STEP_WAITING_FOR_APPROVAL,
    STEP_WAITING_FOR_REVIEW,
    StaleWorkflowRevisionError,
    WF_PAUSED,
    WF_RUNNING,
    WF_WAITING_FOR_APPROVAL,
    WorkflowBusyError,
    WorkflowPlanError,
    _is_step_truly_done,
    approve_workflow_run_stage,
    archive_workflow,
    build_workflow_limits_summary,
    check_steps,
    claim_run,
    create_plan_workflow,
    create_workflow,
    delete_workflow,
    duplicate_workflow,
    execute_prepared_plan_run,
    get_workflow,
    get_workflow_run,
    get_workflow_runs,
    get_workflow_status,
    list_active_workflow_runs,
    list_workflows,
    pause_workflow_run,
    prepare_plan_workflow_run,
    plan_template_view,
    record_run_final_approval,
    resume_workflow_run,
    run_workflow,
    save_template,
    stop_workflow_run,
    sync_pending_run_steps_from_workflow,
    update_definition,
    upgrade_active_run_version,
)

router = APIRouter(tags=["workflows"])

# Keep strong references to running workflow tasks until they finish so the
# garbage collector cannot destroy an in-flight task mid-run.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()
_ACTIVE_RUN_TASKS: dict[str, asyncio.Task[Any]] = {}

_AGENT_HEADER_NAMES: tuple[str, ...] = (
    "x-youros-agent",
    "x-agent-name",
    "x-ostk-agent",
    "x-claude-session",
)
_FORBIDDEN_ACTORS = frozenset({"agent", "ai", "workflow", "script"})


def _track_bg_task(coro: Any, *, run_id: Optional[str] = None) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    if run_id:
        _ACTIVE_RUN_TASKS[run_id] = task

    def _cleanup(done_task: asyncio.Task[Any]) -> None:
        _BACKGROUND_TASKS.discard(done_task)
        if run_id and _ACTIVE_RUN_TASKS.get(run_id) is done_task:
            _ACTIVE_RUN_TASKS.pop(run_id, None)

    task.add_done_callback(_cleanup)
    return task


def _schedule_plan_run_continuation(run_id: str) -> bool:
    """Launch execute_prepared_plan_run for a resumed run if no runner task is active for it."""
    rid = str(run_id or "").strip()
    if not rid:
        return False
    existing_task = _ACTIVE_RUN_TASKS.get(rid)
    if existing_task is not None and not existing_task.done():
        return False

    wf_run = get_workflow_run(rid)
    if wf_run is None or wf_run.get("stop_requested") or wf_run.get("status") != WF_RUNNING:
        return False

    wf_id = str(wf_run.get("workflow_id") or "").strip()
    if not wf_id:
        return False

    steps = wf_run.get("steps") or []
    by_id = {s["id"]: s for s in steps if isinstance(s, dict) and s.get("id")}
    mode = wf_run.get("execution_mode")
    if mode == "until_done":
        has_work = any(
            s.get("status") in (STEP_PENDING, STEP_WAITING_FOR_REVIEW)
            and all(_is_step_truly_done(by_id[d]) for d in (s.get("depends_on") or []) if d in by_id)
            for s in steps
        ) or (
            bool(steps) and all(_is_step_truly_done(s) for s in steps) and not wf_run.get("completed_at")
        )
    else:
        target_id = wf_run.get("current_approved_stage_id")
        target_step = by_id.get(target_id) if target_id else None
        has_work = (
            target_step is not None
            and target_step.get("status") in (STEP_PENDING, STEP_WAITING_FOR_REVIEW)
            and all(_is_step_truly_done(by_id[d]) for d in (target_step.get("depends_on") or []) if d in by_id)
        )

    if not has_work:
        return False

    try:
        claim = claim_run(wf_id, run_id=rid)
    except WorkflowBusyError:
        return False
    if claim.start is None:
        return False

    _track_bg_task(execute_prepared_plan_run(wf_id, wf_run, claim.start), run_id=rid)
    return True


def _reject_ai_or_agent_caller(request: Request, explicit_actor: Optional[str] = None) -> None:
    """Refuse limit raises, resumes, or approvals initiated by an AI agent, workflow, or script."""
    for hname in _AGENT_HEADER_NAMES:
        val = (request.headers.get(hname) or "").strip()
        if val:
            raise HTTPException(
                status_code=403,
                detail="Only a person can perform this run supervision action; AI agents are not allowed.",
            )
    actor_hdr = (request.headers.get("x-youros-actor") or "").strip().lower()
    if actor_hdr in _FORBIDDEN_ACTORS:
        raise HTTPException(
            status_code=403,
            detail="Only a person can perform this run supervision action.",
        )
    auth_hdr = (request.headers.get("authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer yh_"):
        raise HTTPException(
            status_code=403,
            detail="Agent handoff tokens cannot change run limits or approve results.",
        )
    if explicit_actor and explicit_actor.strip().lower() in _FORBIDDEN_ACTORS:
        raise HTTPException(
            status_code=403,
            detail=f"Only a person on {native_approval.local_host_phrase()} or a paired full-control phone can perform this action.",
        )


def _resolve_human_controller(request: Request, explicit_actor: Optional[str] = None) -> str:
    _reject_ai_or_agent_caller(request, explicit_actor=explicit_actor)
    if is_remote_request():
        if remote_permission() != "control":
            raise HTTPException(
                status_code=403,
                detail=f"This action requires a paired phone with full control permission or {native_approval.local_host_phrase()}.",
            )
        return "paired_phone_control"
    return native_approval.local_device_id()


def _normalize_limit_field(raw_field: str) -> str:
    cleaned = (raw_field or "").strip()
    if cleaned == "max_repair_rounds":
        return "max_repair_rounds_per_finding"
    return cleaned


def _iso_to_epoch(iso_str: str) -> float:
    cleaned = (iso_str or "").strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    return datetime.fromisoformat(cleaned).astimezone(timezone.utc).timestamp()


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class WorkflowStep(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    agent_name: str = ""
    name: Optional[str] = None
    prompt: str = ""
    model: str = "sonnet"
    budget: float = 2.0
    depends_on: list[str] = []


class WorkflowCreate(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    steps: list[WorkflowStep]
    expected_revision: Optional[int] = None
    apply_to_active_run: bool = False
    confirm_active_change: bool = False


class WorkflowRunStartBody(BaseModel):
    run_id: Optional[str] = None
    execution_mode: Optional[str] = None
    approved_stage_id: Optional[str] = None
    existing_task_ids: Optional[dict[str, str] | list[str]] = None
    spec_id: Optional[str] = None
    spec_title: Optional[str] = None
    spec_revision: str = ""
    repo_path: Optional[str] = None
    worktree_path: Optional[str] = None
    branch_name: Optional[str] = None
    base_sha: Optional[str] = None
    files_by_step: Optional[dict[str, list[str]]] = None
    agreed_summary_digest: Optional[str] = None
    step_providers: Optional[dict[str, Any] | list[dict[str, Any]]] = None
    max_starts: int = 10
    max_repair_rounds_per_finding: Optional[int] = None
    max_active_minutes: int | float = 60
    billing_mode: str = "subscription"
    allow_paid_key: bool = False
    max_spend_usd: Optional[float] = None
    can_bound_cost: Optional[bool | dict[str, bool]] = None


class UpgradeRunVersionBody(BaseModel):
    confirm_active_change: bool = False


class DuplicateWorkflowBody(BaseModel):
    name: Optional[str] = None


class PauseRunBody(BaseModel):
    reason: str = "user_paused"


class RaiseLimitRequestBody(BaseModel):
    field: str
    old_value: Optional[int | float] = None
    new_value: int | float
    likely_extra_cost: str = "unknown"
    requested_by: Optional[str] = None


class ApproveLimitRaiseBody(BaseModel):
    request_id: Optional[str] = None
    field: Optional[str] = None
    old_value: Optional[int | float] = None
    new_value: Optional[int | float] = None
    receipt_id: Optional[str] = None


class ApproveFinalRunBody(BaseModel):
    head_sha: Optional[str] = None
    receipt_id: Optional[str] = None


class ApproveStageBody(BaseModel):
    stage_id: Optional[str] = None
    resume: bool = True


# ---------------------------------------------------------------------------
# Fixed-prefix endpoints (registered BEFORE /workflows/{workflow_id})
# ---------------------------------------------------------------------------


@router.get("/workflows")
async def list_all_workflows(include_archived: bool = False) -> dict[str, Any]:
    """Return saved workflows, newest first."""
    return redact_plan_payload_for_remote(
        {"workflows": list_workflows(include_archived=include_archived)}
    )


@router.get("/workflows/templates")
async def list_automation_templates() -> dict[str, Any]:
    """Return the 10 built-in automation templates shown on the Automations page."""
    return {"templates": BUILTIN_AUTOMATION_TEMPLATES}


@router.get("/workflows/plan-templates")
async def get_plan_workflow_templates(
    include_friends_review: bool = True,
    max_release_phase: Optional[int] = Query(default=None),
) -> dict[str, Any]:
    """Return ready-made workflow templates for Plans (separate from legacy automations)."""
    items = list_plan_workflow_templates(
        include_friends_review=include_friends_review,
        max_release_phase=max_release_phase,
    )
    reusable = [
        w for w in list_workflows()
        if w.get("is_plan_workflow") and w.get("required_project_inputs") and not w.get("project_inputs")
    ]
    return redact_plan_payload_for_remote(
        {
            "templates": items,
            "workflows": [plan_template_view(w) for w in [*items, *reusable]],
        }
    )


@router.post("/workflows/plan-templates")
async def save_plan_template(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Save only the reusable definition. Project files and results never carry over."""
    stages = payload.get("stages")
    if not isinstance(stages, list) or not stages or not all(isinstance(s, dict) for s in stages):
        raise HTTPException(422, "Select at least one workflow stage.")
    base_id = str(payload.get("base_template_id") or "")
    base = get_plan_workflow_template(base_id) or (get_workflow(base_id) if base_id else None)
    if base_id and not base:
        raise HTTPException(422, "The original workflow was not found.")
    original = {s["id"]: s for s in (base or {}).get("steps", [])}
    steps = []
    for stage in stages:
        sid = str(stage.get("id") or "")
        step = dict(original.get(sid, stage))
        if not original:
            step["requires_human_approval"] = bool(
                stage.get("required_human_approval") or stage.get("requires_human_approval")
            )
            step.setdefault("depends_on", [steps[-1]["id"]] if steps else [])
        steps.append(step)
    try:
        portable = export_reusable_workflow(
            {**(base or {}), "steps": steps, "name": payload.get("name"),
             "custom_instructions": payload.get("custom_instructions", "")},
            acknowledged_warnings=payload.get("acknowledged_warnings") is True,
        )
        for step, stage in zip(portable["steps"], stages):
            provider = stage.get("provider")
            if provider in ("claude", "gemini", "codex"):
                step["provider"] = provider
        saved = create_plan_workflow(portable, base_template=base)
    except SensitiveWorkflowDataError as exc:
        raise HTTPException(422, {"message": str(exc), "warnings": exc.warnings}) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return plan_template_view(saved)


@router.post("/workflows/plan")
async def create_plan_workflow_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Strictly validate and persist a plan workflow definition."""
    try:
        wf = create_plan_workflow(payload)
    except (PlanWorkflowValidationError, WorkflowPlanError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"workflow": wf}


@router.post("/workflows/export-reusable")
async def export_reusable_workflow_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Export portable workflow structure without project paths, keys, results, or approvals."""
    acknowledged = bool(payload.get("acknowledged_warnings", False))
    target: Optional[dict[str, Any]] = None
    if isinstance(payload.get("workflow"), dict):
        target = payload["workflow"]
    elif isinstance(payload.get("workflow_id"), str) and payload["workflow_id"].strip():
        target = get_workflow(payload["workflow_id"].strip())
        if target is None:
            raise HTTPException(status_code=404, detail=f"Workflow '{payload['workflow_id']}' not found")
    else:
        candidate = {k: v for k, v in payload.items() if k != "acknowledged_warnings"}
        target = candidate

    try:
        reusable = export_reusable_workflow(target, acknowledged_warnings=acknowledged)
    except SensitiveWorkflowDataError as exc:
        raise HTTPException(
            status_code=422,
            detail={"message": str(exc), "warnings": exc.warnings},
        ) from exc
    except (ValueError, WorkflowPlanError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"reusable_workflow": reusable}


@router.post("/workflows/instantiate-reusable")
async def instantiate_reusable_workflow_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Bind a saved reusable workflow to fresh target project details."""
    saved_wf = payload.get("saved_workflow") or payload.get("reusable_workflow")
    project_inputs = payload.get("project_inputs")
    save_flag = bool(payload.get("save", True))
    if not isinstance(saved_wf, dict) or not isinstance(project_inputs, dict):
        raise HTTPException(
            status_code=422,
            detail="Both saved_workflow and project_inputs dictionaries are required.",
        )
    try:
        bound = instantiate_reusable_workflow_for_project(saved_wf, project_inputs)
        wf = create_plan_workflow(bound) if save_flag else bound
    except (ValueError, PlanWorkflowValidationError, WorkflowPlanError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"workflow": wf}


@router.get("/workflows/active-runs")
async def get_active_workflow_runs_endpoint() -> dict[str, Any]:
    """Return active, paused, stopping, and waiting workflow runs for Mac and Phone supervision."""
    payload = {"runs": list_active_workflow_runs()}
    return redact_plan_payload_for_remote(payload)


@router.get("/workflows/runs/{run_id}")
async def get_single_workflow_run_endpoint(run_id: str) -> dict[str, Any]:
    """Return detailed state for one workflow run."""
    wf_run = get_workflow_run(run_id)
    lim_run = run_limits.get_run(run_id)
    if wf_run is None and lim_run is None:
        raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found")
    merged = wf_run or lim_run or {}
    if wf_run is not None and lim_run is not None:
        merged = {**lim_run, **wf_run, "limits": lim_run.get("limits")}
    return redact_plan_payload_for_remote({"run": merged})


@router.post("/workflows/runs/{run_id}/upgrade-version")
async def upgrade_run_workflow_version_endpoint(
    run_id: str,
    body: UpgradeRunVersionBody,
) -> dict[str, Any]:
    """Explicitly move an active run onto the latest workflow version, clearing affected proof."""
    try:
        updated = upgrade_active_run_version(
            run_id,
            confirm_active_change=body.confirm_active_change,
        )
    except ActiveRunVersionChangeConfirmationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"run": updated}


@router.post("/workflows/runs/{run_id}/pause")
async def pause_workflow_run_endpoint(
    run_id: str,
    request: Request,
    body: Optional[PauseRunBody] = Body(default=None),
) -> dict[str, Any]:
    """Pause an active run so current agents finish while nothing new starts."""
    _reject_ai_or_agent_caller(request)
    reason = body.reason if body is not None else "user_paused"
    try:
        paused = pause_workflow_run(run_id, reason=reason)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except run_limits.RunStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"run": paused}


@router.post("/workflows/runs/{run_id}/resume")
async def resume_workflow_run_endpoint(
    run_id: str,
    request: Request,
) -> dict[str, Any]:
    """Resume a paused run after checking limits and agent state, and restart remaining stages."""
    from services import engine_lifecycle

    engine_lifecycle.assert_not_in_maintenance_mode()
    actor = _resolve_human_controller(request)
    try:
        resumed = resume_workflow_run(run_id, resumed_by=actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except run_limits.UnauthorizedLimitRaiseError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except run_limits.RunStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if resumed.get("status") == WF_RUNNING:
        _schedule_plan_run_continuation(run_id)
    return {"run": resumed}


def _extract_linked_plan_spec_path(wf_run: dict[str, Any], wf: Optional[dict[str, Any]]) -> Optional[str]:
    """Find the linked plan file path stored on a run, its workflow, or step plan context."""
    for source in (wf_run, wf or {}):
        for key in ("spec_path", "plan_spec_path"):
            raw = str(source.get(key) or "").strip()
            if raw:
                return raw

    for steps in (wf_run.get("steps") or [], (wf or {}).get("steps") or []):
        for step in steps:
            prompt = str((step or {}).get("prompt") or "")
            for line in prompt.splitlines():
                stripped = line.strip()
                if stripped.startswith("- Plan file:"):
                    cand = stripped[len("- Plan file:"):].strip()
                    if cand:
                        return cand
    return None


def _refresh_pending_run_files_from_linked_plan(run_id: str) -> None:
    """Re-read current allowed_files from a linked plan spec and sync pending run steps."""
    wf_run = get_workflow_run(run_id)
    if not isinstance(wf_run, dict):
        return
    wf_id = str(wf_run.get("workflow_id") or "").strip()
    if not wf_id:
        return
    wf = get_workflow(wf_id)
    raw_spec_path = _extract_linked_plan_spec_path(wf_run, wf)
    if not raw_spec_path:
        return

    from routers import specs as specs_router

    expanded = Path(os.path.expanduser(raw_spec_path))
    if expanded.is_absolute():
        full_spec_path = expanded
    else:
        candidates = [specs_router._effective_repo_root() / expanded]
        run_repo = str(wf_run.get("repo_path") or "").strip()
        if run_repo:
            candidates.append(Path(os.path.expanduser(run_repo)) / expanded)
        full_spec_path = next((p for p in candidates if p.is_file()), candidates[0])

    if not full_spec_path.is_file():
        return

    spec_text = full_spec_path.read_text(encoding="utf-8", errors="replace")
    allowed_files = specs_router._parse_allowed_files(spec_text)
    if not allowed_files:
        return

    steps = list(wf_run.get("steps") or ((wf or {}).get("steps") or []))
    files_by_step = {
        str(s["id"]): list(allowed_files)
        for s in steps
        if isinstance(s, dict) and s.get("id") and s.get("edits_files")
    }
    if not files_by_step:
        return

    spec_rev = specs_router.read_spec_revision(spec_text)
    spec_title = specs_router._extract_markdown_title(spec_text, full_spec_path.stem)
    sync_pending_run_steps_from_workflow(
        wf_id,
        run_id,
        files_by_step=files_by_step,
        spec_title=spec_title,
        spec_revision=str(spec_rev),
    )


@router.post("/workflows/runs/{run_id}/approve-stage")
async def approve_workflow_stage_endpoint(
    run_id: str,
    request: Request,
    body: Optional[ApproveStageBody] = Body(default=None),
) -> dict[str, Any]:
    """Approve a waiting non-final stage (such as Plan in Feature development)."""
    actor = _resolve_human_controller(request)
    stage_id = body.stage_id if body is not None else None
    should_resume = True if body is None else bool(body.resume)
    from services import engine_lifecycle

    if should_resume:
        engine_lifecycle.assert_not_in_maintenance_mode()
    try:
        updated = approve_workflow_run_stage(
            run_id,
            stage_id=stage_id,
            approved_by=actor,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (WorkflowBusyError, run_limits.RunStateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (WorkflowPlanError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Re-read the linked plan file's latest allowed_files before resuming downstream stages.
    _refresh_pending_run_files_from_linked_plan(run_id)
    updated = get_workflow_run(run_id) or updated

    if (
        should_resume
        and updated.get("execution_mode") == "until_done"
        and updated.get("status") == WF_PAUSED
    ):
        engine_lifecycle.assert_not_in_maintenance_mode()
        try:
            resumed_view = resume_workflow_run(run_id, resumed_by=actor)
        except run_limits.RunStateError:
            resumed_view = None
        if resumed_view is not None and resumed_view.get("status") == WF_RUNNING:
            _schedule_plan_run_continuation(run_id)
            updated = get_workflow_run(run_id) or updated

    return {"run": updated}


@router.post("/workflows/runs/{run_id}/stop")
async def stop_workflow_run_endpoint(
    run_id: str,
    request: Request,
    poll_timeout_seconds: float = Query(default=1.5, ge=0.0, le=10.0),
) -> dict[str, Any]:
    """Persist stopping first, terminate OS process trees, and report stopping until every PID is gone."""
    _reject_ai_or_agent_caller(request)
    try:
        stopped = await stop_workflow_run(run_id, poll_timeout_seconds=poll_timeout_seconds)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"run": stopped}


@router.post("/workflows/runs/{run_id}/raise-limit-request")
async def request_run_limit_raise_endpoint(
    run_id: str,
    request: Request,
    body: RaiseLimitRequestBody,
) -> dict[str, Any]:
    """Request a limit raise from the local Mac or a paired full-control phone."""
    actor = _resolve_human_controller(request, explicit_actor=body.requested_by)
    norm_field = _normalize_limit_field(body.field)
    try:
        req_rec = run_limits.request_limit_raise(
            run_id,
            field=norm_field,
            new_value=body.new_value,
            requested_by=actor,
            likely_extra_cost=body.likely_extra_cost,
        )
    except run_limits.RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except run_limits.UnauthorizedLimitRaiseError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except run_limits.InvalidLimitRaiseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except run_limits.RunStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    alert_recorded = push.record_decision_alert_once(
        f"limit_raise:{run_id}:{req_rec['request_id']}"
    )
    return {"request": req_rec, "alert_recorded": alert_recorded}


@router.post("/workflows/runs/{run_id}/approve-limit-raise")
async def approve_run_limit_raise_endpoint(
    run_id: str,
    request: Request,
    body: ApproveLimitRaiseBody,
) -> dict[str, Any]:
    """Approve a pending limit raise strictly on the local Mac via Touch ID or password."""
    _reject_ai_or_agent_caller(request)
    if is_remote_request():
        raise HTTPException(
            status_code=403,
            detail=f"Limit raises can only be approved on {native_approval.your_host_phrase()}.",
        )

    req_id = (body.request_id or "").strip() if body.request_id else ""
    if not req_id:
        if not body.field or body.new_value is None:
            raise HTTPException(
                status_code=422,
                detail="Provide request_id or both field and new_value to raise a limit.",
            )
        norm_field = _normalize_limit_field(body.field)
        try:
            created_req = run_limits.request_limit_raise(
                run_id,
                field=norm_field,
                new_value=body.new_value,
                requested_by=native_approval.local_device_id(),
            )
        except run_limits.RunNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except run_limits.InvalidLimitRaiseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except run_limits.RunStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        req_id = created_req["request_id"]

    req_rec = run_limits.get_raise_request(req_id)
    if req_rec is None or req_rec.get("run_id") != run_id:
        raise HTTPException(status_code=404, detail=f"Raise request '{req_id}' not found for run '{run_id}'.")

    if body.field:
        expected_f = _normalize_limit_field(body.field)
        if expected_f != req_rec["field"]:
            raise HTTPException(status_code=409, detail="Requested field does not match the pending raise request.")
    if body.new_value is not None and float(body.new_value) != float(req_rec["new_value"]):
        raise HTTPException(status_code=409, detail="Requested new_value does not match the pending raise request.")

    binding_value = f"{req_rec['request_id']}:{req_rec['field']}:{req_rec['new_value']}"

    if body.receipt_id:
        consumed = native_approval.consume_strict_approval_receipt(
            body.receipt_id,
            action="run.raise_limit",
            run_id=run_id,
            binding_value=binding_value,
        )
    else:
        minted = await native_approval.authorize_strict(
            "run.raise_limit",
            f"Raise {req_rec['field']} from {req_rec['old_value']} to {req_rec['new_value']}",
            run_id=run_id,
            binding_value=binding_value,
        )
        consumed = native_approval.consume_strict_approval_receipt(
            minted["receipt_id"],
            action="run.raise_limit",
            run_id=run_id,
            binding_value=binding_value,
        )

    verified_receipt = {
        "verified": True,
        "strict": True,
        "source": "native_approval",
        "receipt_id": consumed["receipt_id"],
        "action": consumed["action"],
        "run_id": consumed["run_id"],
        "binding_value": consumed["binding_value"],
        "approved_by_device": consumed["approved_by_device"],
        "expires_at": _iso_to_epoch(consumed["expires_at"]),
        "consumed": False,
    }

    try:
        updated_run = run_limits.apply_approved_limit_raise(
            run_id,
            request_id=req_id,
            approval_receipt=verified_receipt,
        )
    except run_limits.RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (run_limits.ExpiredLimitRaiseError, run_limits.InvalidLimitRaiseApprovalError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except run_limits.InvalidLimitRaiseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except run_limits.RunStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"run": updated_run, "receipt": consumed}


def _resolve_live_run_head_sha(wf_run: Optional[dict[str, Any]], explicit_sha: Optional[str]) -> str:
    live_sha = ""
    if wf_run is not None:
        wt_raw = wf_run.get("worktree_path")
        repo_raw = wf_run.get("repo_path")
        branch = wf_run.get("branch_name")
        if wt_raw and Path(str(wt_raw)).is_dir():
            proc = subprocess.run(
                ["git", "-C", str(wt_raw), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                live_sha = proc.stdout.strip()
        elif repo_raw and branch and Path(str(repo_raw)).is_dir():
            proc = subprocess.run(
                ["git", "-C", str(repo_raw), "rev-parse", "--verify", f"refs/heads/{branch}"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                live_sha = proc.stdout.strip()

    provided = (explicit_sha or "").strip()
    if provided and live_sha and provided != live_sha:
        raise HTTPException(
            status_code=409,
            detail="The run's branch commit changed. Review the latest commit before final approval.",
        )
    resolved = provided or live_sha or str((wf_run or {}).get("head_sha") or "").strip()
    if not resolved:
        raise HTTPException(
            status_code=400,
            detail="A commit head_sha is required to approve the final run result.",
        )
    return resolved


@router.post("/workflows/runs/{run_id}/approve-final")
async def approve_final_run_result_endpoint(
    run_id: str,
    request: Request,
    body: Optional[ApproveFinalRunBody] = Body(default=None),
) -> dict[str, Any]:
    """Approve a run's final result strictly on the local Mac, bound to run_id and head_sha."""
    _reject_ai_or_agent_caller(request)
    if is_remote_request():
        raise HTTPException(
            status_code=403,
            detail=f"Final approval requires {native_approval.local_host_phrase()}.",
        )

    wf_run = get_workflow_run(run_id)
    lim_run = run_limits.get_run(run_id)
    if wf_run is None and lim_run is None:
        raise HTTPException(status_code=404, detail=f"Workflow run '{run_id}' not found")

    head_sha = _resolve_live_run_head_sha(wf_run, body.head_sha if body else None)
    binding_value = f"{run_id}:{head_sha}"

    if body and body.receipt_id:
        consumed = native_approval.consume_strict_approval_receipt(
            body.receipt_id,
            action="run.final_approval",
            run_id=run_id,
            binding_value=binding_value,
        )
    else:
        minted = await native_approval.authorize_strict(
            "run.final_approval",
            f"Final result at {head_sha[:12]}",
            run_id=run_id,
            binding_value=binding_value,
        )
        consumed = native_approval.consume_strict_approval_receipt(
            minted["receipt_id"],
            action="run.final_approval",
            run_id=run_id,
            binding_value=binding_value,
        )

    updated = record_run_final_approval(run_id, head_sha=head_sha, receipt=consumed)
    return {"run": updated, "receipt": consumed}


# ---------------------------------------------------------------------------
# Per-workflow CRUD & execution endpoints
# ---------------------------------------------------------------------------


@router.post("/workflows")
async def create_new_workflow(body: WorkflowCreate) -> dict[str, Any]:
    """Save a new legacy workflow definition."""
    steps = [s.model_dump() for s in body.steps]
    try:
        wf = create_workflow(body.name, steps)
    except WorkflowPlanError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"workflow": wf}


@router.get("/workflows/{workflow_id}")
async def get_one_workflow_endpoint(workflow_id: str) -> dict[str, Any]:
    """Return a single saved workflow definition."""
    wf = get_workflow(workflow_id)
    if wf is None or wf.get("id") != workflow_id:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    return redact_plan_payload_for_remote({"workflow": wf})


@router.get("/workflows/{workflow_id}/limits-summary")
async def get_workflow_limits_summary_endpoint(
    workflow_id: str,
    max_starts: int = Query(default=10, ge=1),
    max_repair_rounds_per_finding: Optional[int] = Query(default=None, ge=0),
    max_active_minutes: float = Query(default=60.0, gt=0.0),
    billing_mode: str = Query(default="subscription"),
    allow_paid_key: bool = Query(default=False),
    max_spend_usd: Optional[float] = Query(default=None),
    spec_revision: str = Query(default=""),
) -> dict[str, Any]:
    """Build and return the pre-run limits summary and canonical digest for a workflow."""
    try:
        summary = build_workflow_limits_summary(
            workflow_id,
            max_starts=max_starts,
            max_repair_rounds_per_finding=max_repair_rounds_per_finding,
            max_active_minutes=int(max_active_minutes) if float(max_active_minutes).is_integer() else max_active_minutes,
            billing_mode=billing_mode,
            allow_paid_key=allow_paid_key,
            max_spend_usd=max_spend_usd,
            spec_revision=spec_revision,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except run_limits.RunLimitsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"summary": summary}


@router.post("/workflows/{workflow_id}/duplicate")
async def duplicate_workflow_endpoint(
    workflow_id: str,
    body: Optional[DuplicateWorkflowBody] = Body(default=None),
) -> dict[str, Any]:
    """Create an independent copy of a workflow starting at version 1."""
    copied = duplicate_workflow(workflow_id, new_name=body.name if body else None)
    if copied is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    return {"workflow": copied}


@router.post("/workflows/{workflow_id}/archive")
async def archive_workflow_endpoint(workflow_id: str) -> dict[str, Any]:
    """Archive a workflow while preserving all past runs."""
    try:
        archived = archive_workflow(workflow_id)
    except WorkflowBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if archived is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    return {"workflow": archived}


@router.post("/workflows/{workflow_id}/run")
async def start_workflow(
    workflow_id: str,
    request: Request,
    start_again: bool = False,
    request_id: Optional[str] = None,
    body: Optional[WorkflowRunStartBody] = Body(default=None),
) -> dict[str, Any]:
    """Start executing a legacy automation or a plan workflow stage / until-done run."""
    from services import engine_lifecycle

    engine_lifecycle.assert_not_in_maintenance_mode()
    full_wf = get_workflow(workflow_id)
    if full_wf is not None and full_wf.get("id") != workflow_id:
        full_wf = None
    template = _builtin_template(workflow_id)
    if full_wf is None and template is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")

    is_plan_execution = bool(
        (full_wf and full_wf.get("is_plan_workflow"))
        or (
            body is not None
            and (
                body.execution_mode is not None
                or body.approved_stage_id is not None
                or body.agreed_summary_digest is not None
                or body.run_id is not None
            )
        )
    )

    if is_plan_execution and full_wf is not None:
        actor = _resolve_human_controller(request)
        b = body or WorkflowRunStartBody()

        # If one-stage mode targets a non-final stage that already finished and is
        # waiting for human approval (such as Plan in Feature development), record
        # that stage approval instead of rejecting as a duplicate run.
        if b.approved_stage_id:
            cand_run = None
            if b.run_id:
                cand_run = (full_wf.get("plan_runs") or {}).get(b.run_id)
                if (
                    cand_run is None
                    and isinstance(full_wf.get("active_run"), dict)
                    and full_wf["active_run"].get("run_id") == b.run_id
                ):
                    cand_run = full_wf["active_run"]
            elif isinstance(full_wf.get("active_run"), dict) and full_wf["active_run"].get("status") == WF_WAITING_FOR_APPROVAL:
                cand_run = full_wf["active_run"]
            if (
                isinstance(cand_run, dict)
                and cand_run.get("execution_mode") == "one_stage_at_a_time"
            ):
                waiting_step = next(
                    (
                        s
                        for s in (cand_run.get("steps") or [])
                        if s.get("id") == b.approved_stage_id
                        and s.get("status") == STEP_WAITING_FOR_APPROVAL
                        and s.get("finished") is True
                        and s.get("requires_human_approval")
                        and s.get("approval_kind") != "final_result"
                    ),
                    None,
                )
                if waiting_step is not None:
                    try:
                        approved_run = approve_workflow_run_stage(
                            cand_run["run_id"],
                            stage_id=b.approved_stage_id,
                            approved_by=actor,
                        )
                    except PermissionError as exc:
                        raise HTTPException(status_code=403, detail=str(exc)) from exc
                    except (WorkflowBusyError, run_limits.RunStateError) as exc:
                        raise HTTPException(status_code=409, detail=str(exc)) from exc
                    except (WorkflowPlanError, ValueError) as exc:
                        raise HTTPException(status_code=422, detail=str(exc)) from exc
                    return {
                        "result": f"Stage '{b.approved_stage_id}' approved",
                        "workflow": get_workflow(workflow_id) or full_wf,
                        "run": approved_run,
                    }

        try:
            wf_snap, run_snap, start = prepare_plan_workflow_run(
                workflow_id,
                run_id=b.run_id,
                execution_mode=b.execution_mode,
                approved_stage_id=b.approved_stage_id,
                existing_task_ids=b.existing_task_ids,
                spec_id=b.spec_id,
                spec_title=b.spec_title,
                spec_revision=b.spec_revision,
                repo_path=b.repo_path,
                worktree_path=b.worktree_path,
                branch_name=b.branch_name,
                base_sha=b.base_sha,
                files_by_step=b.files_by_step,
                agreed_summary_digest=b.agreed_summary_digest,
                step_providers=b.step_providers,
                max_starts=b.max_starts,
                max_repair_rounds_per_finding=b.max_repair_rounds_per_finding,
                max_active_minutes=b.max_active_minutes,
                billing_mode=b.billing_mode,
                allow_paid_key=b.allow_paid_key,
                max_spend_usd=b.max_spend_usd,
                can_bound_cost=b.can_bound_cost,
                agreed_by=actor,
                request_id=request_id,
                start_again=start_again,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except run_limits.SummaryAgreementRequiredError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": str(exc),
                    "reason": exc.reason,
                    "current_summary": exc.current_summary,
                },
            ) from exc
        except run_limits.UnauthorizedLimitRaiseError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except run_limits.UnboundedPaidRunError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (WorkflowBusyError, run_limits.RunAlreadyExistsError, run_limits.RunStateError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (WorkflowPlanError, run_limits.RunLimitsError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        answer = {
            "result": f"Workflow '{workflow_id}' started",
            "workflow": wf_snap,
            "run": run_snap,
        }
        start.remember(answer)
        _track_bg_task(
            execute_prepared_plan_run(workflow_id, run_snap, start),
            run_id=run_snap["run_id"],
        )
        return answer

    # Legacy automation / built-in template flow
    if template is not None:
        workflow_id = template["id"]
    try:
        claim = claim_run(workflow_id, request_id=request_id, start_again=start_again)
    except WorkflowBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if claim.answer is not None:
        return claim.answer
    start = claim.start
    assert start is not None
    try:
        if template is not None:
            _save_builtin(template)
        wf = get_workflow_status(workflow_id)
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
        if wf.get("archived"):
            raise HTTPException(status_code=409, detail="This workflow is archived.")
        check_steps(wf["steps"])
    except WorkflowPlanError as exc:
        start.finish()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BaseException:
        start.finish()
        raise

    answer = {"result": f"Workflow '{workflow_id}' started", "workflow": wf}
    start.remember(answer)
    _track_bg_task(run_workflow(workflow_id, start))
    return answer


def _builtin_template(workflow_id: str) -> Optional[dict[str, Any]]:
    """The built-in automation with this id, with or without ``builtin-``."""
    wanted = {workflow_id, f"builtin-{workflow_id.removeprefix('builtin-')}"}
    return next((t for t in BUILTIN_AUTOMATION_TEMPLATES if t["id"] in wanted), None)


def _save_builtin(template: dict[str, Any]) -> None:
    """Save a built-in automation as a runnable workflow, steps in order."""

    def _slug(text: str) -> str:
        return "".join(ch.lower() if ch.isalnum() else "-" for ch in text).strip("-") or "step"

    save_template(template["id"], template["name"], [
        {
            **step,
            "id": f"step-{i + 1}",
            "agent_name": _slug(step["name"]),
            "depends_on": [f"step-{i}"] if i > 0 else [],
        }
        for i, step in enumerate(template["steps"])
    ])


@router.get("/workflows/{workflow_id}/status")
async def workflow_status(workflow_id: str) -> dict[str, Any]:
    """Return current step-by-step status for a workflow."""
    status = get_workflow_status(workflow_id)
    if status is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    return redact_plan_payload_for_remote({"workflow": status})


@router.get("/workflows/{workflow_id}/runs")
async def workflow_runs(workflow_id: str) -> dict[str, Any]:
    """Return the run history for a workflow, newest first."""
    runs = get_workflow_runs(workflow_id)
    if runs is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    return redact_plan_payload_for_remote({"runs": runs})


@router.put("/workflows/{workflow_id}")
async def update_workflow(workflow_id: str, body: WorkflowCreate) -> dict[str, Any]:
    """Replace an existing workflow's name and steps, bumping version for future runs."""
    raw_extra = body.model_dump(exclude_none=True)
    steps_raw = [s.model_dump(exclude_none=True) for s in body.steps]
    try:
        wf = update_definition(
            workflow_id,
            body.name,
            steps_raw,
            expected_revision=body.expected_revision,
            payload_extra=raw_extra,
            apply_to_active_run=body.apply_to_active_run,
            confirm_active_change=body.confirm_active_change,
        )
    except StaleWorkflowRevisionError as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": str(exc), "current": exc.current_state},
        ) from exc
    except (PlanWorkflowValidationError, WorkflowPlanError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except WorkflowBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if wf is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    return {"workflow": wf}


@router.delete("/workflows/{workflow_id}")
async def delete_one_workflow(workflow_id: str) -> dict[str, Any]:
    """Delete a workflow by ID."""
    try:
        deleted = delete_workflow(workflow_id)
    except WorkflowBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    recent_deletes.record_id(f"workflow:{workflow_id}")
    return {"result": f"Workflow '{workflow_id}' deleted"}
