"""Workflow service -- multi-agent pipelines.

Workflows let you chain agents together. Each step can run in parallel (when
it has no dependencies) or wait for earlier steps to finish first.

Data is stored in ~/.youros/workflows.json, never in the repo.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from services import start_records
from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import load_json
from services.workflow_events import bus as _wf_bus
from services.youros_paths import youros_home

MYOS_DIR = youros_home()
WORKFLOWS_FILE = MYOS_DIR / "workflows.json"

# Valid step statuses
STEP_PENDING = "pending"
STEP_RUNNING = "running"
STEP_DONE = "done"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"
STEP_INTERRUPTED = "interrupted"  # ran, but nobody can say how it ended

# Valid workflow statuses
WF_PENDING = "pending"
WF_RUNNING = "running"
WF_DONE = "done"
WF_FAILED = "failed"
WF_INTERRUPTED = "interrupted"


# ---------------------------------------------------------------------------
# Low-level persistence
# ---------------------------------------------------------------------------


# Every change is one short read, change and save under this lock, so two
# changes at once both survive. The file lock covers a second copy of yourOS
# during an update. Never ``await`` while holding it.
_LOCK = threading.RLock()


def _check_saved(data: dict[str, Any]) -> None:
    if not all(isinstance(w, dict) and isinstance(w.get("steps"), list) for w in data.values()):
        raise ValueError("a workflow is not in the expected shape")


def _load() -> dict[str, Any]:
    """Read every workflow. Raises DamagedFileError rather than losing them."""
    return load_json(WORKFLOWS_FILE, {}, check=_check_saved)


def _save(data: dict[str, Any]) -> None:
    atomic_write_json(WORKFLOWS_FILE, data)


@contextmanager
def _changing() -> Iterator[dict[str, Any]]:
    MYOS_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK, exclusive_file_lock(WORKFLOWS_FILE.with_name(f".{WORKFLOWS_FILE.name}.lock")):
        data = _load()
        yield data
        _save(data)


async def _persist_workflow(workflow_id: str, wf: dict[str, Any]) -> None:
    """Save one workflow's progress without touching the others."""
    with _changing() as data:
        if workflow_id in data:
            data[workflow_id] = wf


# ---------------------------------------------------------------------------
# Checking the steps
# ---------------------------------------------------------------------------


class WorkflowPlanError(ValueError):
    """The steps can never all run. The message names the ones involved."""


class WorkflowBusyError(RuntimeError):
    """This workflow is running, or nobody can say that its last run ended."""


class _OutcomeUnknown(RuntimeError):
    """A step's agent is gone and left no result."""


def normalise_steps(steps: list[dict]) -> list[dict]:
    """Fill in defaults and give every step an id."""
    return [
        {
            "id": step.get("id") or f"step-{i + 1}",
            "agent_name": step.get("agent_name", f"agent-{i + 1}"),
            "prompt": step.get("prompt", ""),
            "model": step.get("model", "sonnet"),
            "budget": float(step.get("budget", 2.0)),
            "depends_on": step.get("depends_on") or [],
            "status": STEP_PENDING,
        }
        for i, step in enumerate(steps)
    ]


def check_steps(steps: list[dict]) -> None:
    """Raise WorkflowPlanError unless every step could eventually run."""
    if not steps:
        raise WorkflowPlanError("This workflow has no steps.")
    ids = [s["id"] for s in steps]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise WorkflowPlanError(f"More than one step is called {', '.join(repeated)}.")
    waiting = {s["id"]: set(s.get("depends_on") or []) for s in steps}
    for step_id, parents in waiting.items():
        unknown = sorted(parents - waiting.keys())
        if unknown:
            raise WorkflowPlanError(
                f"Step {step_id} waits for {', '.join(unknown)}, which is not in this workflow."
            )
    # Take away steps that could run until none are left. Then take away steps
    # nothing else waits for, so only the loop itself is named.
    while free := {i for i, parents in waiting.items() if not parents & waiting.keys()}:
        for i in free:
            del waiting[i]
    while waiting and (ends := waiting.keys() - set().union(*waiting.values())):
        for i in ends:
            del waiting[i]
    if waiting:
        raise WorkflowPlanError(f"These steps wait for each other: {', '.join(sorted(waiting))}.")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def create_workflow(name: str, steps: list[dict]) -> dict:
    """Create a new workflow and persist it.

    Each step should have:
      - agent_name (str)
      - prompt (str)
      - model (str, optional, default "sonnet")
      - budget (float, optional, default 2.0)
      - depends_on (list[str], optional) -- list of step IDs that must finish first

    Returns the saved workflow dict.
    """
    wf_id = str(uuid.uuid4())[:8]
    now = datetime.now(timezone.utc).isoformat()

    normalised_steps = normalise_steps(steps)
    check_steps(normalised_steps)

    workflow = {
        "id": wf_id,
        "name": name,
        "steps": normalised_steps,
        "status": WF_PENDING,
        "created_at": now,
        "completed_at": None,
    }

    with _changing() as data:
        data[wf_id] = workflow
    return workflow


def _refuse_if_running(workflow_id: str) -> None:
    if start_records.is_active(_start_key(workflow_id)):
        raise WorkflowBusyError("This workflow is running. Wait for it to finish, then try again.")


def update_definition(workflow_id: str, name: str, steps: list[dict]) -> Optional[dict]:
    """Replace a workflow's name and steps. None when it does not exist."""
    if get_workflow(workflow_id) is None:
        return None
    steps = normalise_steps(steps)
    check_steps(steps)
    with _changing() as data:
        if workflow_id not in data:
            return None
        _refuse_if_running(workflow_id)
        data[workflow_id] = {
            **data[workflow_id],
            "name": name,
            "steps": steps,
            "status": WF_PENDING,
            "completed_at": None,
        }
        return data[workflow_id]


def save_template(template_id: str, name: str, steps: list[dict]) -> dict:
    """Save a built-in automation so it can run, keeping its past runs."""
    steps = normalise_steps(steps)
    check_steps(steps)
    with _changing() as data:
        data[template_id] = {
            "id": template_id,
            "name": name,
            "steps": steps,
            "status": WF_PENDING,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "completed_at": None,
            "run_history": data.get(template_id, {}).get("run_history", []),
        }
        return data[template_id]


def list_workflows() -> list[dict]:
    """Return all workflows, sorted newest-first."""
    data = _load()
    workflows = list(data.values())
    workflows.sort(key=lambda w: w.get("created_at", ""), reverse=True)
    return workflows


def get_workflow(workflow_id: str) -> Optional[dict]:
    """Return a single workflow or None if not found."""
    return _load().get(workflow_id)


def delete_workflow(workflow_id: str) -> bool:
    """Delete a workflow. Returns True if it existed."""
    with _changing() as data:
        _refuse_if_running(workflow_id)
        return data.pop(workflow_id, None) is not None


def get_workflow_status(workflow_id: str) -> Optional[dict]:
    """Return workflow with per-step status detail."""
    wf = get_workflow(workflow_id)
    if wf is None:
        return None
    return {
        "id": wf["id"],
        "name": wf["name"],
        "status": wf["status"],
        "created_at": wf["created_at"],
        "completed_at": wf["completed_at"],
        "steps": wf["steps"],
    }


def get_workflow_runs(workflow_id: str) -> Optional[list[dict]]:
    """Return the run history for a workflow, newest first.

    Each entry is a snapshot of the workflow at the moment it finished,
    containing status, started_at, completed_at, duration_seconds, and
    a per-step breakdown.
    """
    wf = get_workflow(workflow_id)
    if wf is None:
        return None
    runs = wf.get("run_history", [])
    return list(reversed(runs))


# ---------------------------------------------------------------------------
# Execution engine
# ---------------------------------------------------------------------------


def _cancel_step_agents(agent_names: list[str]) -> None:
    """Mark every named step agent that is still running as cancelled.

    Called by ``run_workflow`` immediately after the workflow reaches a
    terminal state (done or failed). This fires before the reconcile sweep
    at GET /agents so the Agents page reflects the correct status on the
    very next poll.

    Only agents that are still ``running`` are touched. Agents that already
    called ``/complete`` on their own are left alone.
    """
    if not agent_names:
        return
    try:
        from routers.agents import agent_metadata, _save_agent_state, _now_iso
    except ImportError:
        return

    now_iso = _now_iso()
    changed = False
    for name in agent_names:
        meta = agent_metadata.get(name)
        if meta is None:
            continue
        if meta.get("status") != "running":
            continue
        meta["status"] = "cancelled"
        meta["terminated_at"] = now_iso
        meta["terminated_reason"] = "workflow ended"
        changed = True

    if changed:
        _save_agent_state()


def _recorded_result(name: str, started_at: str) -> Optional[str]:
    """How an agent that already ended finished, if this run started it."""
    from routers.agents import agent_metadata

    meta = agent_metadata.get(name) or {}
    try:
        ours = datetime.fromisoformat(str(meta.get("spawned_at"))) >= datetime.fromisoformat(started_at)
    except (ValueError, TypeError):
        return None
    status = meta.get("status")
    return status if ours and status in ("completed", "failed", "cancelled") else None


async def _wait_for_agent(name: str, started_at: str, earlier: Any = None) -> None:
    """Return when the agent finished well. Raise if it failed or left no result.

    ``earlier`` is the process that had this name before, which says nothing
    about this step.
    """
    from routers.agents import active_agents

    proc = active_agents.get(name)
    if proc is not None and proc is not earlier:
        await proc.wait()
        if proc.returncode is not None:
            if proc.returncode != 0:
                raise RuntimeError(f"Agent exited with code {proc.returncode}")
            if _recorded_result(name, started_at) not in ("failed", "cancelled"):
                return
    # It ended before we looked. Trust only a result saved by this run.
    result = _recorded_result(name, started_at)
    if result is None:
        raise _OutcomeUnknown("yourOS could not confirm this step finished. Check it before running again.")
    if result != "completed":
        raise RuntimeError(f"The agent ended as {result}.")


def _start_key(workflow_id: str) -> str:
    return f"workflow:{workflow_id}"


def claim_run(
    workflow_id: str, *, request_id: Optional[str] = None, start_again: bool = False
) -> start_records.Claim:
    """Reserve the one run this workflow may have at a time."""
    claim = start_records.claim(
        _start_key(workflow_id), request_id=request_id, start_again=start_again
    )
    if claim.kind in ("active", "unclear"):
        raise WorkflowBusyError(
            "This workflow is already running."
            if claim.kind == "active"
            else "yourOS cannot tell whether the last run is still working. "
            "Check the Agents tab before starting it again."
        )
    return claim


async def run_workflow(workflow_id: str, start: Optional[start_records.Start] = None) -> dict:
    """Run a workflow once. Raises WorkflowBusyError while a run is active."""
    start = start or claim_run(workflow_id).start
    try:
        return await _run_steps(workflow_id, start)
    finally:
        start.finish()


async def _run_steps(workflow_id: str, start: start_records.Start) -> dict:
    """Execute a workflow, running steps in dependency order.

    Steps with no unresolved deps run in parallel. Steps that depend on
    earlier steps wait for them to finish. If a step fails, or nobody can say
    how it ended, every step that needs it is skipped, directly or further
    down. Unrelated steps carry on. The workflow is only done when every step
    is done.

    Returns the updated workflow dict.
    """
    # Generate a stable run ID upfront. This ID is stamped on every step
    # agent's metadata as ``workflow_run_id`` so the reconcile pass can find
    # them. It also ends up in the run_history record.
    current_run_id = str(uuid.uuid4())[:8]

    # Read and mark as running in one step, so an edit lands before or not at all.
    with _changing() as data:
        wf = data.get(workflow_id)
        if wf is None:
            raise ValueError(f"Workflow '{workflow_id}' not found")
        check_steps(wf["steps"])

        # Reset step statuses so we can re-run
        for step in wf["steps"]:
            step["status"] = STEP_PENDING
            for old in ("started_at", "finished_at", "error", "blocked_by"):
                step.pop(old, None)

        wf["status"] = WF_RUNNING
        wf["completed_at"] = None
        wf["run_started_at"] = datetime.now(timezone.utc).isoformat()
    asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

    # Kept apart on purpose: a blocked step must never count as a finished one.
    done: set[str] = set()
    not_done: set[str] = set()  # failed or interrupted
    blocked: dict[str, str] = {}  # step id -> the step that caused it

    # Track agent names spawned in this run so we can cancel leftovers.
    spawned_agent_names: list[str] = []

    async def _execute_step(step: dict) -> None:
        """Spawn the agent for one step and wait for it to finish."""
        step["status"] = STEP_RUNNING
        step["started_at"] = datetime.now(timezone.utc).isoformat()
        await _persist_workflow(workflow_id, wf)
        asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

        try:
            from models.schemas import AgentSpawn

            body = AgentSpawn(
                name=step["agent_name"],
                prompt=step["prompt"],
                model=step.get("model", "sonnet"),
                budget=float(step.get("budget", 2.0)),
                # Link this step agent back to the parent workflow. Stored as
                # the workflow's own ID (not the run ID) so the reconcile
                # pass can call get_workflow(workflow_run_id) to check status.
                workflow_run_id=workflow_id,
                source="api",
            )
            from routers.agents import active_agents
            earlier = active_agents.get(body.name)
            await start.spawn(body)
            # Starting can add a suffix to the name, so follow the one it got.
            spawned_agent_names.append(body.name)
            try:
                await _wait_for_agent(body.name, step["started_at"], earlier)
            except _OutcomeUnknown:
                raise
            except Exception:
                start.ended(body)
                raise
            start.ended(body)

            step["status"] = STEP_DONE
            done.add(step["id"])
        except (_OutcomeUnknown, start_records.UnclearLaunch) as exc:
            # It may still be running, so do not label it as cancelled.
            if body.name in spawned_agent_names:
                spawned_agent_names.remove(body.name)
            step["status"] = STEP_INTERRUPTED
            step["error"] = str(exc)
            not_done.add(step["id"])
        except Exception as exc:
            step["status"] = STEP_FAILED
            step["error"] = str(exc)
            not_done.add(step["id"])
        finally:
            step["finished_at"] = datetime.now(timezone.utc).isoformat()
            await _persist_workflow(workflow_id, wf)
            asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

    launched: set[str] = set()
    while True:
        # Pass a problem down to every step that needs it, however far away.
        spreading = True
        while spreading:
            spreading = False
            for s in wf["steps"]:
                if s["id"] in launched or s["id"] in blocked:
                    continue
                cause = next((d for d in s.get("depends_on") or [] if d in not_done or d in blocked), None)
                if cause is not None:
                    blocked[s["id"]] = blocked.get(cause, cause)
                    s["status"] = STEP_SKIPPED
                    s["blocked_by"] = blocked[s["id"]]
                    spreading = True

        ready = [
            s for s in wf["steps"]
            if s["id"] not in launched
            and s["id"] not in blocked
            and all(dep in done for dep in s.get("depends_on") or [])
        ]
        if not ready:
            break

        # Launch all ready steps in parallel
        launched.update(s["id"] for s in ready)
        await asyncio.gather(*(_execute_step(s) for s in ready))

    statuses = {s["status"] for s in wf["steps"]}
    if statuses == {STEP_DONE}:
        wf["status"] = WF_DONE
    elif STEP_INTERRUPTED in statuses:
        # Even next to a failure: something may still be working.
        wf["status"] = WF_INTERRUPTED
    else:
        wf["status"] = WF_FAILED
    completed_at = datetime.now(timezone.utc).isoformat()
    wf["completed_at"] = completed_at
    # Store the run ID on the workflow so external readers (e.g. the reconcile
    # pass at GET /agents) can confirm which run_id just completed.
    wf["current_run_id"] = current_run_id

    # Direct-cancel pass: immediately mark any step agent that is still
    # "running" as cancelled. This fires before the reconcile sweep so the
    # Agents page reflects the correct state on the very next poll.
    _cancel_step_agents(spawned_agent_names)

    # Record this run in history so the user can see past results
    run_record: dict[str, Any] = {
        "run_id": current_run_id,
        "status": wf["status"],
        "started_at": wf.get("run_started_at") or wf.get("created_at"),
        "completed_at": completed_at,
        "steps": [
            {
                "id": s["id"],
                "agent_name": s["agent_name"],
                "status": s["status"],
                "started_at": s.get("started_at"),
                "finished_at": s.get("finished_at"),
                "error": s.get("error"),
                "blocked_by": s.get("blocked_by"),
            }
            for s in wf["steps"]
        ],
    }
    # Compute duration in seconds if we have a start time
    if run_record["started_at"]:
        try:
            t_start = datetime.fromisoformat(run_record["started_at"])
            t_end = datetime.fromisoformat(completed_at)
            run_record["duration_seconds"] = round((t_end - t_start).total_seconds(), 1)
        except (ValueError, TypeError):
            run_record["duration_seconds"] = None

    run_history: list[dict[str, Any]] = wf.get("run_history", [])
    run_history.append(run_record)
    # Keep at most 50 runs to avoid unbounded growth
    if len(run_history) > 50:
        run_history = run_history[-50:]
    wf["run_history"] = run_history

    await _persist_workflow(workflow_id, wf)
    asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

    # Files tab artifact + follow-up tasks. Every workflow run writes a
    # rollup markdown file to ~/.youros/files/ so the run shows up on
    # Recent Documents, and any next-step bullets in the output become
    # actual tasks via the shared automation_outputs hook. Best-effort:
    # a filesystem or ostk failure here must never block the workflow's
    # return value, otherwise a broken Files hook would kill the whole
    # automation.
    #
    # Skippable under MYOS_SKIP_AUTOMATION_FILES_SAVE so test suites
    # that exercise workflow lifecycle without stubbing the files path
    # do not pollute the real ``~/.youros/files/`` directory. conftest.py
    # sets this flag automatically during pytest runs.
    import os as _os
    if _os.environ.get("MYOS_SKIP_AUTOMATION_FILES_SAVE", "").lower() not in ("1", "true", "yes"):
        try:
            await _write_workflow_artifact(wf, run_record)
        except Exception:
            pass

    return wf


async def _write_workflow_artifact(
    wf: dict[str, Any],
    run_record: dict[str, Any],
) -> None:
    """Write a workflow rollup .md file and auto-create follow-up tasks.

    Pulls each step's agent summary (when the agent called /complete)
    from the agent_metadata store so the workflow artifact doubles as a
    single-page view of what every step produced. Next-step bullets
    inside any step's summary become tasks so actionable follow-ups
    show up on the Tasks list automatically.
    """
    try:
        from services import automation_outputs
    except Exception:
        return
    try:
        from routers.agents import agent_metadata
    except Exception:
        agent_metadata = {}  # type: ignore[assignment]

    name = wf.get("name") or wf.get("id") or "workflow"
    status = wf.get("status", "")
    duration = run_record.get("duration_seconds")

    body_lines: list[str] = [
        f"Workflow '{name}' finished with status: {status}.",
        "",
    ]
    if duration is not None:
        body_lines.append(f"Total duration: {duration} seconds.")
        body_lines.append("")

    body_lines.append("## Steps")
    body_lines.append("")
    aggregated_next_steps: list[str] = []
    for step in wf.get("steps", []):
        agent_name = step.get("agent_name", step.get("id", "step"))
        step_status = step.get("status", "")
        body_lines.append(f"### {agent_name}")
        body_lines.append("")
        body_lines.append(f"- Status: {step_status}")
        error = step.get("error")
        if error:
            body_lines.append(f"- Error: {error}")
        started = step.get("started_at")
        finished = step.get("finished_at")
        if started:
            body_lines.append(f"- Started: {started}")
        if finished:
            body_lines.append(f"- Finished: {finished}")

        # Pull agent summary if available so the rollup includes the
        # actual output the step produced.
        summary = ""
        meta = agent_metadata.get(agent_name, {}) if isinstance(agent_metadata, dict) else {}
        if isinstance(meta, dict):
            summary = str(meta.get("summary") or "").strip()
        if summary and len(summary) >= 20:
            body_lines.append("")
            body_lines.append("Summary:")
            body_lines.append("")
            body_lines.append(summary)
            aggregated_next_steps.extend(
                automation_outputs.parse_next_steps(summary)
            )
        body_lines.append("")

    content = "\n".join(body_lines).strip() + "\n"

    # Deduplicate aggregated next steps (parse_next_steps dedupes within
    # a single summary, but across summaries we could see repeats).
    deduped: list[str] = []
    seen: set[str] = set()
    for item in aggregated_next_steps:
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    automation_outputs.write_output(
        automation_kind="workflow",
        name=str(name),
        content=content,
        next_steps=deduped,
        metadata={
            "workflow_id": wf.get("id", ""),
            "status": status,
            "run_id": run_record.get("run_id", ""),
        },
    )

    if deduped:
        try:
            await automation_outputs.auto_create_tasks(
                deduped,
                source_name=str(name),
                automation_kind="workflow",
            )
        except Exception:
            pass
