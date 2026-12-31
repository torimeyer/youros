"""Workflow router -- multi-agent pipeline endpoints."""

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import recent_deletes
from services.automation_templates import BUILTIN_AUTOMATION_TEMPLATES
from services.workflows import (
    WorkflowBusyError,
    WorkflowPlanError,
    check_steps,
    claim_run,
    create_workflow,
    delete_workflow,
    get_workflow_runs,
    get_workflow_status,
    list_workflows,
    run_workflow,
    save_template,
    update_definition,
)

router = APIRouter(tags=["workflows"])

# Keep strong references to running workflow tasks until they finish so the
# garbage collector cannot destroy an in-flight task mid-run.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class WorkflowStep(BaseModel):
    id: str = ""
    agent_name: str
    prompt: str
    model: str = "sonnet"
    budget: float = 2.0
    depends_on: list[str] = []


class WorkflowCreate(BaseModel):
    name: str
    steps: list[WorkflowStep]


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/workflows")
async def list_all_workflows() -> dict[str, Any]:
    """Return all saved workflows, newest first."""
    return {"workflows": list_workflows()}


@router.get("/workflows/templates")
async def list_automation_templates() -> dict[str, Any]:
    """Return the built-in automation templates shown on the Automations page."""
    return {"templates": BUILTIN_AUTOMATION_TEMPLATES}


@router.post("/workflows")
async def create_new_workflow(body: WorkflowCreate) -> dict[str, Any]:
    """Save a new workflow definition."""
    steps = [s.model_dump() for s in body.steps]
    try:
        wf = create_workflow(body.name, steps)
    except WorkflowPlanError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"workflow": wf}


@router.post("/workflows/{workflow_id}/run")
async def start_workflow(
    workflow_id: str, start_again: bool = False, request_id: Optional[str] = None
) -> dict[str, Any]:
    """Start executing a workflow, unless it is already running (409).

    ``start_again`` is a person saying to go ahead when yourOS cannot tell how
    the last run ended. It never overrides a run that is still working.
    ``request_id`` marks one press, so repeating it returns the first answer.

    Steps run in parallel when they have no dependencies. Steps with
    dependencies wait for those to finish first. This endpoint fires
    the run in the background and returns immediately with the initial state.

    If the workflow_id matches a built-in template (either by exact id like
    ``builtin-weekly-review`` or short alias like ``weekly-review``), the
    template is materialised into a saved workflow on first run so the user
    can kick it off without manually opening the builder first.
    """
    wf = get_workflow_status(workflow_id)
    template = _builtin_template(workflow_id)
    if wf is None and template is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    if template is not None:
        workflow_id = template["id"]
    try:
        claim = claim_run(workflow_id, request_id=request_id, start_again=start_again)
    except WorkflowBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if claim.answer is not None:
        return claim.answer
    start = claim.start
    try:
        # Built-in templates are saved again on every run, so any updates to
        # the template (model, prompts) land on the next launch. Workflows a
        # person saved keep their own shape.
        if template is not None:
            _save_builtin(template)
        wf = get_workflow_status(workflow_id)
        if wf is None:
            raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
        check_steps(wf["steps"])
    except WorkflowPlanError as exc:
        start.finish()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BaseException:
        start.finish()
        raise

    answer = {"result": f"Workflow '{workflow_id}' started", "workflow": wf}
    start.remember(answer)
    # Track the background task so it is never garbage-collected mid-run.
    task = asyncio.create_task(run_workflow(workflow_id, start))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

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
            # Named after the step so a run is readable on the Agents page.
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
    return {"workflow": status}


@router.get("/workflows/{workflow_id}/runs")
async def workflow_runs(workflow_id: str) -> dict[str, Any]:
    """Return the run history for a workflow, newest first.

    Each entry contains status, started_at, completed_at, duration_seconds,
    and a per-step breakdown with agent_name, status, and any error.
    """
    runs = get_workflow_runs(workflow_id)
    if runs is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_id}' not found")
    return {"runs": runs}


@router.put("/workflows/{workflow_id}")
async def update_workflow(workflow_id: str, body: WorkflowCreate) -> dict[str, Any]:
    """Replace an existing workflow's name and steps."""
    try:
        wf = update_definition(workflow_id, body.name, [s.model_dump() for s in body.steps])
    except WorkflowPlanError as exc:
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

