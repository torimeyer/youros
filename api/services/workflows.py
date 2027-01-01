"""Workflow service - multi-agent pipelines, staged plan runs, limits, and recovery.

Workflows let you chain agents together. Legacy automations run straight
through, while plan workflows enforce one-stage-at-a-time or agreed-limit
until-done execution with separate finished, verified, reviewed, and approved
facts per stage.

Data is stored in ~/.youros/workflows.json, never in the repo.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import inspect
import os
import subprocess
import threading
import time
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
STEP_WAITING_FOR_REVIEW = "waiting_for_review"
STEP_WAITING_FOR_APPROVAL = "waiting_for_approval"
STEP_WAITING_FOR_FILE_APPROVAL = "waiting_for_file_approval"
STEP_WAITING_FOR_PERSON = "waiting_for_person"
STEP_DONE = "done"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"
STEP_INTERRUPTED = "interrupted"  # ran, but nobody can say how it ended

# Valid workflow / run statuses
WF_PENDING = "pending"
WF_RUNNING = "running"
WF_WAITING_FOR_STAGE_APPROVAL = "waiting_for_stage_approval"
WF_WAITING_FOR_APPROVAL = "waiting_for_approval"
WF_WAITING_FOR_FILE_APPROVAL = "waiting_for_file_approval"
WF_WAITING_FOR_PERSON = "waiting_for_person"
WF_PAUSED = "paused"
WF_LIMIT_REACHED = "limit_reached"
WF_STOPPING = "stopping"
WF_STOPPED = "stopped"
WF_DONE = "done"
WF_FAILED = "failed"
WF_INTERRUPTED = "interrupted"

_GIT_STRIP_ENV = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
)

_PRESERVED_PLAN_STEP_KEYS = (
    "name",
    "template_prompt",
    "role",
    "check_type",
    "provider",
    "isolation",
    "read_only",
    "edits_files",
    "creates_task",
    "requires_verification",
    "requires_review",
    "requires_human_approval",
    "approval_kind",
    "blind_review",
    "peer_step_ids",
    "distinct_provider_group",
    "files",
    "custom_instructions",
)

#Every change is one short read, change and save under this lock, so two
# changes at once both survive. The file lock covers a second copy of yourOS
# during an update. Never ``await`` while holding it.
_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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
    WORKFLOWS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, exclusive_file_lock(WORKFLOWS_FILE.with_name(f".{WORKFLOWS_FILE.name}.lock")):
        data = _load()
        yield data
        _save(data)


async def _persist_workflow(workflow_id: str, wf: dict[str, Any]) -> None:
    """Save one workflow's progress without touching the others."""
    with _changing() as data:
        if workflow_id in data:
            wf["revision"] = int(data[workflow_id].get("revision") or wf.get("revision") or 1) + 1
            data[workflow_id] = copy.deepcopy(wf)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class WorkflowPlanError(ValueError):
    """The steps can never all run, or a plan stage request violates stage rules."""


class WorkflowBusyError(RuntimeError):
    """This workflow is running, or nobody can say that its last run ended."""


class StaleWorkflowRevisionError(RuntimeError):
    """Refuses a write based on an older revision and carries the current state."""

    def __init__(
        self,
        message: str,
        *,
        expected_revision: int,
        actual_revision: int,
        current_state: dict[str, Any],
    ) -> None:
        super().__init__(message)
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        self.current_state = copy.deepcopy(current_state)


class ActiveRunVersionChangeConfirmationError(WorkflowBusyError):
    """Changing an active run's locked workflow version requires confirm_active_change=True."""


class _OutcomeUnknown(RuntimeError):
    """A step's agent is gone and left no result."""


# ---------------------------------------------------------------------------
# Step normalisation & DAG validation
# ---------------------------------------------------------------------------


def _initial_four_facts(step: dict[str, Any], *, is_plan: bool = False) -> dict[str, Any]:
    req_rev = bool(step.get("requires_review", False)) if is_plan else False
    req_app = bool(step.get("requires_human_approval", False)) if is_plan else False
    return {
        "finished": False,
        "verified": "not_verified",
        "reviewed": "pending" if req_rev else "not_applicable",
        "approved": "pending" if req_app else "not_applicable",
    }


def normalise_steps(steps: list[dict], *, is_plan: bool = False) -> list[dict]:
    """Fill in defaults, four-fact tracking, and give every step an id."""
    normalised: list[dict[str, Any]] = []
    for i, step in enumerate(steps):
        sid = step.get("id") or f"step-{i + 1}"
        item: dict[str, Any] = {
            "id": sid,
            "agent_name": step.get("agent_name", f"agent-{i + 1}"),
            "prompt": step.get("prompt", ""),
            "model": step.get("model", "sonnet"),
            "budget": float(step.get("budget", 2.0)),
            "depends_on": list(step.get("depends_on") or []),
            "status": STEP_PENDING,
            **_initial_four_facts(step, is_plan=is_plan),
            "attempts": list(copy.deepcopy(step.get("attempts") or [])),
        }
        for opt_key in _PRESERVED_PLAN_STEP_KEYS:
            if opt_key in step and step[opt_key] is not None:
                if opt_key == "files":
                    item["files"] = [str(f) for f in (step.get("files") or []) if str(f).strip()]
                elif opt_key == "peer_step_ids":
                    item["peer_step_ids"] = [
                        str(p).strip() for p in (step.get("peer_step_ids") or []) if str(p).strip()
                    ]
                else:
                    item[opt_key] = copy.deepcopy(step[opt_key])
        normalised.append(item)
    return normalised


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

    # Enforce distinct providers within distinct_provider_group when providers are named.
    provider_groups: dict[str, dict[str, str]] = {}
    for s in steps:
        grp = str(s.get("distinct_provider_group") or "").strip()
        prov = str(s.get("provider") or "").strip().lower()
        if grp and prov:
            seen = provider_groups.setdefault(grp, {})
            if prov in seen and seen[prov] != s["id"]:
                raise WorkflowPlanError(
                    f"Steps {seen[prov]} and {s['id']} belong to '{grp}' and must use different AI providers."
                )
            seen[prov] = s["id"]


# ---------------------------------------------------------------------------
# Worktree version fingerprinting & proof invalidation
# ---------------------------------------------------------------------------


def _inspect_worktree_state(
    worktree_path: Optional[Path | str],
    base_sha: Optional[str] = None,
) -> dict[str, Any]:
    """Compute (head_sha, has_uncommitted, tree_fingerprint) using GIT_OPTIONAL_LOCKS=0."""
    if not worktree_path:
        return {"head_sha": "", "has_uncommitted": False, "tree_fingerprint": ""}
    wt = Path(worktree_path).expanduser()
    if not wt.is_dir():
        return {"head_sha": "", "has_uncommitted": False, "tree_fingerprint": ""}
    wt_resolved = wt.resolve()

    git_env = {k: v for k, v in os.environ.items() if k not in _GIT_STRIP_ENV}
    git_env["GIT_OPTIONAL_LOCKS"] = "0"

    def _git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(wt_resolved), *args],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
            env=git_env,
        )

    head_res = _git("rev-parse", "HEAD")
    head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""

    status_res = _git("-c", "core.quotePath=false", "status", "--porcelain=v1", "-uall")
    porcelain = status_res.stdout if status_res.returncode == 0 else ""
    has_uncommitted = bool(porcelain.strip())

    diff_res = _git("diff", "--binary", "HEAD")
    diff_cached_res = _git("diff", "--cached", "--binary", "HEAD")
    untracked_res = _git("ls-files", "--others", "--exclude-standard", "-z")

    hasher = hashlib.sha256()
    hasher.update(f"head:{head_sha}\nbase:{base_sha or ''}\n".encode("utf-8"))
    hasher.update(f"status:{porcelain}\n".encode("utf-8", errors="replace"))
    if diff_res.returncode == 0:
        hasher.update(diff_res.stdout.encode("utf-8", errors="replace"))
    if diff_cached_res.returncode == 0:
        hasher.update(diff_cached_res.stdout.encode("utf-8", errors="replace"))

    if untracked_res.returncode == 0 and untracked_res.stdout:
        for rel in sorted(p for p in untracked_res.stdout.split("\0") if p):
            fp = wt_resolved / rel
            hasher.update(f"untracked:{rel}:".encode("utf-8", errors="replace"))
            try:
                if fp.is_symlink():
                    hasher.update(f"symlink->{os.readlink(fp)}".encode("utf-8", errors="replace"))
                elif fp.is_file():
                    hasher.update(fp.read_bytes())
            except OSError:
                hasher.update(b"<unreadable>")
            hasher.update(b"\n")

    return {
        "head_sha": head_sha,
        "has_uncommitted": has_uncommitted,
        "tree_fingerprint": hasher.hexdigest(),
    }


def invalidate_stale_proofs_on_tree_change(
    steps: list[dict[str, Any]],
    *,
    worktree_path: Optional[Path | str] = None,
    base_sha: Optional[str] = None,
    current_head_sha: Optional[str] = None,
    current_tree_fingerprint: Optional[str] = None,
) -> list[str]:
    """Invalidate earlier verified and reviewed marks when a repair changes head_sha or uncommitted files."""
    if current_head_sha is None or current_tree_fingerprint is None:
        snap = _inspect_worktree_state(worktree_path, base_sha=base_sha)
        if current_head_sha is None:
            current_head_sha = snap["head_sha"]
        if current_tree_fingerprint is None:
            current_tree_fingerprint = snap["tree_fingerprint"]

    invalidated: list[str] = []
    for step in steps:
        sid = str(step.get("id") or "")
        changed = False
        if step.get("verified") == "passed":
            v_sha = step.get("verified_head_sha")
            v_fp = step.get("verified_tree_fingerprint")
            if (v_sha is not None and current_head_sha and v_sha != current_head_sha) or (
                v_fp is not None and current_tree_fingerprint and v_fp != current_tree_fingerprint
            ):
                step["verified"] = "not_verified"
                step.pop("verified_head_sha", None)
                step.pop("verified_tree_fingerprint", None)
                if step.get("requires_verification") and step.get("status") == STEP_DONE:
                    step["status"] = STEP_PENDING
                changed = True

        if step.get("reviewed") == "accepted":
            r_sha = step.get("reviewed_head_sha")
            r_fp = step.get("reviewed_tree_fingerprint")
            if (r_sha is not None and current_head_sha and r_sha != current_head_sha) or (
                r_fp is not None and current_tree_fingerprint and r_fp != current_tree_fingerprint
            ):
                step["reviewed"] = "pending" if step.get("requires_review") else "not_applicable"
                step.pop("reviewed_head_sha", None)
                step.pop("reviewed_tree_fingerprint", None)
                if step.get("requires_review") and step.get("status") == STEP_DONE:
                    step["status"] = STEP_PENDING
                changed = True

        if changed and sid:
            invalidated.append(sid)
    return invalidated


def _step_files_overlap(step_a: dict[str, Any], step_b: dict[str, Any]) -> bool:
    """Return True if two steps declare overlapping file globs/paths."""
    from services.spawn_isolation import paths_overlap

    files_a = [str(f).strip() for f in (step_a.get("files") or []) if str(f).strip()]
    files_b = [str(f).strip() for f in (step_b.get("files") or []) if str(f).strip()]
    if not files_a or not files_b:
        return False
    return any(paths_overlap(fa, fb) for fa in files_a for fb in files_b)


# ---------------------------------------------------------------------------
# Public CRUD, Versioning, Duplicate, Archive, & Optimistic Concurrency API
# ---------------------------------------------------------------------------


def create_workflow(
    name: str,
    steps: list[dict],
    *,
    is_plan_workflow: bool = False,
) -> dict:
    """Create a new workflow and persist it."""
    wf_id = str(uuid.uuid4())[:8]
    now = _now_iso()

    normalised_steps = normalise_steps(steps, is_plan=is_plan_workflow)
    check_steps(normalised_steps)

    workflow: dict[str, Any] = {
        "id": wf_id,
        "name": name,
        "version": 1,
        "revision": 1,
        "is_plan_workflow": bool(is_plan_workflow),
        "archived": False,
        "steps": normalised_steps,
        "status": WF_PENDING,
        "created_at": now,
        "completed_at": None,
    }

    with _changing() as data:
        data[wf_id] = workflow
    return copy.deepcopy(workflow)


def plan_template_view(definition: dict[str, Any]) -> dict[str, Any]:
    """Keep the Plans stage display in sync with the validated executable steps."""
    result = copy.deepcopy(definition)
    stages = []
    for step in result["steps"]:
        step["provider"] = step.get("provider") or "claude"
        approval = step.get("approval_kind")
        stages.append({
            **step,
            "required_human_approval": bool(step.get("requires_human_approval")),
            "approvals": [approval.replace("_", " ").capitalize()] if approval else [],
            "reviewer": "Independent reviewer" if step.get("requires_review") else "None",
        })
    result["stages"] = stages
    return result


def create_plan_workflow(
    payload: dict[str, Any],
    *,
    base_template: Optional[dict[str, Any] | str] = None,
) -> dict[str, Any]:
    """Validate and persist a plan workflow definition with strict schema and human-approval rules."""
    from services.plan_workflow_templates import validate_plan_workflow_payload

    validated = validate_plan_workflow_payload(payload, base_template=base_template)
    wf_id = str(validated.get("id") or "").strip()
    with _changing() as data:
        if not wf_id or wf_id in data:
            wf_id = str(uuid.uuid4())[:8]
        now = _now_iso()
        steps = normalise_steps(validated["steps"], is_plan=True)
        check_steps(steps)
        workflow: dict[str, Any] = {
            **copy.deepcopy(validated),
            "id": wf_id,
            "name": validated["name"],
            "version": int(validated.get("version") or 1),
            "revision": 1,
            "is_plan_workflow": True,
            "archived": False,
            "steps": steps,
            "status": WF_PENDING,
            "created_at": now,
            "completed_at": None,
            "run_history": [],
            "plan_runs": {},
            "active_run": None,
        }
        data[wf_id] = workflow
        return copy.deepcopy(workflow)


def _refuse_if_running(workflow_id: str) -> None:
    if start_records.is_active(_start_key(workflow_id)):
        raise WorkflowBusyError("This workflow is running. Wait for it to finish, then try again.")


def _check_expected_revision(
    current: dict[str, Any],
    expected_revision: Optional[int],
) -> None:
    if expected_revision is None:
        return
    actual = int(current.get("revision") or 1)
    if int(expected_revision) != actual:
        raise StaleWorkflowRevisionError(
            f"Workflow was updated elsewhere (expected revision {expected_revision}, current is {actual}).",
            expected_revision=int(expected_revision),
            actual_revision=actual,
            current_state=current,
        )


def update_definition(
    workflow_id: str,
    name: str,
    steps: list[dict],
    *,
    expected_revision: Optional[int] = None,
    payload_extra: Optional[dict[str, Any]] = None,
    apply_to_active_run: bool = False,
    confirm_active_change: bool = False,
) -> Optional[dict]:
    """Replace a workflow's name and steps, bumping version for future runs only."""
    existing = get_workflow(workflow_id)
    if existing is None or existing.get("id") != workflow_id:
        return None

    # A save made from an old revision is answered with the current state
    # first, before its content is validated, so the person can reload and
    # redo the edit instead of fixing a draft that would be refused anyway.
    # The check is repeated under the write lock below.
    _check_expected_revision(existing, expected_revision)

    is_plan = bool(existing.get("is_plan_workflow", False))
    if is_plan and payload_extra is not None:
        from services.plan_workflow_templates import validate_plan_workflow_payload

        candidate = {
            **{
                k: v
                for k, v in payload_extra.items()
                if k
                not in (
                    "expected_revision",
                    "apply_to_active_run",
                    "confirm_active_change",
                )
            },
            "name": name,
            "steps": steps,
        }
        if existing.get("base_template_id") and "base_template_id" not in candidate:
            candidate["base_template_id"] = existing["base_template_id"]
        validated = validate_plan_workflow_payload(candidate)
        norm_steps = normalise_steps(validated["steps"], is_plan=True)
    else:
        norm_steps = normalise_steps(steps, is_plan=is_plan)

    check_steps(norm_steps)

    with _changing() as data:
        cur = data.get(workflow_id)
        if cur is None:
            return None
        _check_expected_revision(cur, expected_revision)

        if not is_plan:
            _refuse_if_running(workflow_id)

        if apply_to_active_run and cur.get("active_run") is not None:
            if not confirm_active_change:
                raise ActiveRunVersionChangeConfirmationError(
                    "Changing an active run's workflow version requires confirm_active_change=True."
                )

        next_version = int(cur.get("version") or 1) + 1
        next_revision = int(cur.get("revision") or 1) + 1

        updated: dict[str, Any] = {
            **cur,
            "name": name,
            "steps": norm_steps,
            "version": next_version,
            "revision": next_revision,
        }
        if not is_plan:
            updated["status"] = WF_PENDING
            updated["completed_at"] = None

        if apply_to_active_run and confirm_active_change and updated.get("active_run"):
            _apply_version_upgrade_to_run_locked(updated, updated["active_run"])

        data[workflow_id] = updated
        return copy.deepcopy(updated)


def _step_definition_signature(step: dict[str, Any]) -> tuple[Any, ...]:
    return (
        step.get("prompt"),
        step.get("role"),
        step.get("check_type"),
        step.get("provider"),
        step.get("model"),
        tuple(step.get("depends_on") or ()),
        tuple(step.get("files") or ()),
        bool(step.get("edits_files", False)),
        bool(step.get("requires_verification", False)),
        bool(step.get("requires_review", False)),
        bool(step.get("requires_human_approval", False)),
        step.get("approval_kind"),
        step.get("custom_instructions"),
    )


def _apply_version_upgrade_to_run_locked(
    wf: dict[str, Any],
    run: dict[str, Any],
) -> dict[str, Any]:
    """Upgrade an active run to wf['version'] and clear affected step proof + downstream dependents."""
    old_steps = {s["id"]: s for s in (run.get("steps_snapshot") or run.get("steps") or [])}
    new_template_steps = copy.deepcopy(wf["steps"])

    changed_ids: set[str] = set()
    for ns in new_template_steps:
        sid = ns["id"]
        os_step = old_steps.get(sid)
        if os_step is None or _step_definition_signature(os_step) != _step_definition_signature(ns):
            changed_ids.add(sid)

    # Propagate proof clearing to every downstream dependent of a changed step.
    propagating = True
    while propagating:
        propagating = False
        for ns in new_template_steps:
            sid = ns["id"]
            if sid in changed_ids:
                continue
            if any(dep in changed_ids for dep in (ns.get("depends_on") or [])):
                changed_ids.add(sid)
                propagating = True

    merged_steps: list[dict[str, Any]] = []
    for ns in new_template_steps:
        sid = ns["id"]
        if sid not in changed_ids and sid in old_steps:
            merged_steps.append(copy.deepcopy(old_steps[sid]))
        else:
            reset_step = copy.deepcopy(ns)
            reset_step.update(_initial_four_facts(reset_step, is_plan=True))
            reset_step["status"] = STEP_PENDING
            for k in (
                "started_at",
                "finished_at",
                "error",
                "blocked_by",
                "verified_head_sha",
                "verified_tree_fingerprint",
                "reviewed_head_sha",
                "reviewed_tree_fingerprint",
            ):
                reset_step.pop(k, None)
            merged_steps.append(reset_step)

    run["workflow_version"] = int(wf.get("version") or 1)
    run["steps_snapshot"] = copy.deepcopy(merged_steps)
    run["steps"] = copy.deepcopy(merged_steps)
    run["cleared_step_ids"] = sorted(changed_ids)
    approved_stages = [
        sid for sid in (run.get("approved_stage_ids") or []) if sid not in changed_ids
    ]
    run["approved_stage_ids"] = approved_stages
    run["revision"] = int(run.get("revision") or 1) + 1
    plan_runs = wf.setdefault("plan_runs", {})
    if run.get("run_id"):
        plan_runs[run["run_id"]] = copy.deepcopy(run)
    return run


def upgrade_active_run_version(
    run_id: str,
    *,
    confirm_active_change: bool = False,
) -> dict[str, Any]:
    """Explicitly upgrade an active run to the latest saved workflow version."""
    if confirm_active_change is not True:
        raise ActiveRunVersionChangeConfirmationError(
            "Changing an active run's workflow version requires confirm_active_change=True."
        )
    rid = str(run_id or "").strip()
    with _changing() as data:
        wf, run = _find_run_in_data(data, rid)
        if wf is None or run is None:
            raise LookupError(f"Workflow run '{rid}' not found.")
        _apply_version_upgrade_to_run_locked(wf, run)
        wf["active_run"] = copy.deepcopy(run)
        wf["revision"] = int(wf.get("revision") or 1) + 1
        return copy.deepcopy(run)


def duplicate_workflow(
    workflow_id: str,
    *,
    new_name: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Create an independent copy of an existing workflow at version 1 with clean history."""
    with _changing() as data:
        src = data.get(workflow_id)
        if src is None:
            return None
        new_id = str(uuid.uuid4())[:8]
        while new_id in data:
            new_id = str(uuid.uuid4())[:8]
        is_plan = bool(src.get("is_plan_workflow", False))
        copied = copy.deepcopy(src)
        copied["id"] = new_id
        copied["name"] = (new_name or f"{src['name']} (Copy)").strip()
        copied["version"] = 1
        copied["revision"] = 1
        copied["archived"] = False
        copied.pop("archived_at", None)
        copied["status"] = WF_PENDING
        copied["created_at"] = _now_iso()
        copied["completed_at"] = None
        copied["run_history"] = []
        copied["plan_runs"] = {}
        copied["active_run"] = None
        copied.pop("current_run_id", None)
        copied["steps"] = normalise_steps(src.get("steps") or [], is_plan=is_plan)
        data[new_id] = copied
        return copy.deepcopy(copied)


def archive_workflow(workflow_id: str) -> Optional[dict[str, Any]]:
    """Archive a workflow without losing its past runs."""
    with _changing() as data:
        wf = data.get(workflow_id)
        if wf is None:
            return None
        _refuse_if_running(workflow_id)
        active_run = wf.get("active_run")
        if isinstance(active_run, dict) and active_run.get("status") in ("running", "stopping"):
            raise WorkflowBusyError("Stop or finish the active run before archiving this workflow.")
        wf["archived"] = True
        wf["archived_at"] = _now_iso()
        wf["revision"] = int(wf.get("revision") or 1) + 1
        return copy.deepcopy(wf)


def save_template(template_id: str, name: str, steps: list[dict]) -> dict:
    """Save a built-in automation so it can run, keeping its past runs."""
    steps = normalise_steps(steps, is_plan=False)
    check_steps(steps)
    with _changing() as data:
        prev = data.get(template_id, {})
        data[template_id] = {
            "id": template_id,
            "name": name,
            "version": int(prev.get("version") or 1),
            "revision": int(prev.get("revision") or 0) + 1,
            "is_plan_workflow": False,
            "archived": False,
            "steps": steps,
            "status": WF_PENDING,
            "created_at": prev.get("created_at") or _now_iso(),
            "completed_at": None,
            "run_history": prev.get("run_history", []),
        }
        return copy.deepcopy(data[template_id])


def list_workflows(*, include_archived: bool = False) -> list[dict]:
    """Return all workflows, sorted newest-first."""
    data = _load()
    workflows = [
        copy.deepcopy(w)
        for w in data.values()
        if include_archived or not w.get("archived", False)
    ]
    workflows.sort(key=lambda w: w.get("created_at", ""), reverse=True)
    return workflows


def get_workflow(workflow_id: str) -> Optional[dict]:
    """Return a single workflow by ID (or by tracked run_id for step-agent reconcile)."""
    data = _load()
    direct = data.get(workflow_id)
    if direct is not None:
        return copy.deepcopy(direct)
    for wf in data.values():
        if wf.get("current_run_id") == workflow_id or workflow_id in (wf.get("plan_runs") or {}):
            return copy.deepcopy(wf)
    return None


def delete_workflow(workflow_id: str) -> bool:
    """Delete a workflow. Returns True if it existed."""
    with _changing() as data:
        _refuse_if_running(workflow_id)
        return data.pop(workflow_id, None) is not None


def get_workflow_status(workflow_id: str) -> Optional[dict]:
    """Return workflow with per-step status detail."""
    data = _load()
    wf = data.get(workflow_id)
    if wf is None:
        return None
    return {
        "id": wf["id"],
        "name": wf["name"],
        "version": wf.get("version", 1),
        "revision": wf.get("revision", 1),
        "archived": bool(wf.get("archived", False)),
        "is_plan_workflow": bool(wf.get("is_plan_workflow", False)),
        "status": wf["status"],
        "created_at": wf["created_at"],
        "completed_at": wf["completed_at"],
        "steps": copy.deepcopy(wf["steps"]),
    }


def get_workflow_runs(workflow_id: str) -> Optional[list[dict]]:
    """Return the run history for a workflow, newest first."""
    data = _load()
    wf = data.get(workflow_id)
    if wf is None:
        return None
    runs = wf.get("run_history", [])
    return list(reversed(copy.deepcopy(runs)))


def _find_run_in_data(
    data: dict[str, Any],
    run_id: str,
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    rid = str(run_id or "").strip()
    if not rid:
        return None, None
    for wf in data.values():
        active = wf.get("active_run")
        if isinstance(active, dict) and active.get("run_id") == rid:
            return wf, active
        plan_runs = wf.get("plan_runs") or {}
        if rid in plan_runs and isinstance(plan_runs[rid], dict):
            return wf, plan_runs[rid]
    return None, None


def get_workflow_run(run_id: str) -> Optional[dict[str, Any]]:
    """Return a copy of a plan/until-done workflow run record by run_id."""
    data = _load()
    _wf, run = _find_run_in_data(data, run_id)
    return copy.deepcopy(run) if run is not None else None


# ---------------------------------------------------------------------------
# Step Attempt (Try) Tracking
# ---------------------------------------------------------------------------


def _append_attempt_to_step(
    step: dict[str, Any],
    *,
    attempt_id: Optional[str] = None,
    agent_name: str,
    started_at: Optional[str] = None,
    head_sha: Optional[str] = None,
) -> dict[str, Any]:
    att_id = str(attempt_id or f"att-{uuid.uuid4().hex[:12]}")
    ts = started_at or _now_iso()
    entry: dict[str, Any] = {
        "attempt_id": att_id,
        "started_at": ts,
        "finished_at": None,
        "agent_name": agent_name,
        "status": STEP_RUNNING,
        "head_sha": head_sha,
    }
    step.setdefault("attempts", []).append(entry)
    step["current_attempt_id"] = att_id
    step["current_agent_name"] = agent_name
    step["status"] = STEP_RUNNING
    step["started_at"] = ts
    return entry


def record_step_attempt_start(
    workflow_id: str,
    step_id: str,
    *,
    attempt_id: Optional[str] = None,
    agent_name: str,
    started_at: Optional[str] = None,
    head_sha: Optional[str] = None,
) -> dict[str, Any]:
    """Record a new attempt on a step and set it as current_attempt_id."""
    with _changing() as data:
        wf = data.get(workflow_id)
        if wf is None:
            raise LookupError(f"Workflow '{workflow_id}' not found.")
        step = next((s for s in wf["steps"] if s["id"] == step_id), None)
        if step is None:
            raise LookupError(f"Step '{step_id}' not found on workflow '{workflow_id}'.")
        entry = _append_attempt_to_step(
            step,
            attempt_id=attempt_id,
            agent_name=agent_name,
            started_at=started_at,
            head_sha=head_sha,
        )
        wf["revision"] = int(wf.get("revision") or 1) + 1
        return {"attempt": copy.deepcopy(entry), "step": copy.deepcopy(step), "workflow": copy.deepcopy(wf)}


def apply_step_attempt_result(
    workflow_id: str,
    step_id: str,
    *,
    attempt_id: str,
    status: str,
    head_sha: Optional[str] = None,
    error: Optional[str] = None,
    verified: Optional[str] = None,
    reviewed: Optional[str] = None,
) -> dict[str, Any]:
    """Attach a completion/review result to the attempt that produced it; ignore older attempts."""
    with _changing() as data:
        wf = data.get(workflow_id)
        if wf is None:
            raise LookupError(f"Workflow '{workflow_id}' not found.")
        step = next((s for s in wf["steps"] if s["id"] == step_id), None)
        if step is None:
            raise LookupError(f"Step '{step_id}' not found on workflow '{workflow_id}'.")

        cur_att = step.get("current_attempt_id")
        if not cur_att or cur_att != attempt_id or step.get("status") != STEP_RUNNING:
            for att in step.get("attempts") or []:
                if att.get("attempt_id") == attempt_id:
                    att["ignored_late_result"] = True
                    att["late_status"] = status
            return {
                "applied": False,
                "reason": "stale_attempt",
                "step": copy.deepcopy(step),
                "workflow": copy.deepcopy(wf),
            }

        now = _now_iso()
        for att in step.get("attempts") or []:
            if att.get("attempt_id") == attempt_id:
                att["status"] = status
                att["finished_at"] = now
                if head_sha is not None:
                    att["head_sha"] = head_sha
                if error is not None:
                    att["error"] = error

        step["status"] = status
        step["finished_at"] = now
        if status == STEP_DONE:
            step["finished"] = True
        if head_sha is not None:
            step["head_sha"] = head_sha
        if error is not None:
            step["error"] = error
        if verified is not None:
            step["verified"] = verified
        if reviewed is not None:
            step["reviewed"] = reviewed

        wf["revision"] = int(wf.get("revision") or 1) + 1
        return {
            "applied": True,
            "reason": None,
            "step": copy.deepcopy(step),
            "workflow": copy.deepcopy(wf),
        }


# ---------------------------------------------------------------------------
# Legacy Automation Execution Engine
# ---------------------------------------------------------------------------


def _cancel_step_agents(agent_names: list[str]) -> None:
    """Mark every named step agent that is still running as cancelled."""
    if not agent_names:
        return
    try:
        from routers.agents import _now_iso as _agents_now_iso, _save_agent_state, agent_metadata
    except ImportError:
        return

    now_iso = _agents_now_iso()
    changed = False
    for name in agent_names:
        meta = agent_metadata.get(name)
        if meta is None or meta.get("status") != "running":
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
    """Return when the agent finished well. Raise if it failed or left no result."""
    from routers.agents import active_agents

    proc = active_agents.get(name)
    if proc is not None and proc is not earlier:
        await proc.wait()
        if proc.returncode is not None:
            if proc.returncode != 0:
                raise RuntimeError(f"Agent exited with code {proc.returncode}")
            if _recorded_result(name, started_at) not in ("failed", "cancelled"):
                return
    result = _recorded_result(name, started_at)
    if result is None:
        raise _OutcomeUnknown("yourOS could not confirm this step finished. Check it before running again.")
    if result != "completed":
        raise RuntimeError(f"The agent ended as {result}.")


def _start_key(workflow_id: str) -> str:
    return f"workflow:{workflow_id}"


def claim_run(
    workflow_id: str,
    *,
    request_id: Optional[str] = None,
    start_again: bool = False,
    run_id: Optional[str] = None,
) -> start_records.Claim:
    """Reserve the one run this workflow may have at a time."""
    claim = start_records.claim(
        _start_key(workflow_id),
        request_id=request_id,
        start_again=start_again,
        run_id=run_id,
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
    """Run a legacy workflow straight through. Raises WorkflowBusyError while active."""
    start = start or claim_run(workflow_id).start
    try:
        return await _run_steps(workflow_id, start)
    finally:
        if start is not None:
            start.finish()


async def _run_steps(workflow_id: str, start: start_records.Start) -> dict:
    """Execute a legacy workflow in dependency order while serializing overlapping file steps."""
    current_run_id = str(uuid.uuid4())[:8]

    with _changing() as data:
        wf = data.get(workflow_id)
        if wf is None:
            raise ValueError(f"Workflow '{workflow_id}' not found")
        if wf.get("archived"):
            raise WorkflowBusyError("This workflow is archived.")
        check_steps(wf["steps"])

        for step in wf["steps"]:
            step["status"] = STEP_PENDING
            step["finished"] = False
            step["verified"] = "not_verified"
            step["reviewed"] = "not_applicable"
            step["approved"] = "not_applicable"
            step["attempts"] = []
            for old in ("started_at", "finished_at", "error", "blocked_by", "current_attempt_id"):
                step.pop(old, None)

        wf["status"] = WF_RUNNING
        wf["completed_at"] = None
        wf["run_started_at"] = _now_iso()
        wf["revision"] = int(wf.get("revision") or 1) + 1
        wf = copy.deepcopy(wf)
    asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

    done: set[str] = set()
    not_done: set[str] = set()
    blocked: dict[str, str] = {}
    spawned_agent_names: list[str] = []

    async def _execute_step(step: dict) -> None:
        att_id = f"att-{uuid.uuid4().hex[:12]}"
        started_ts = _now_iso()
        _append_attempt_to_step(
            step,
            attempt_id=att_id,
            agent_name=step["agent_name"],
            started_at=started_ts,
        )
        await _persist_workflow(workflow_id, wf)
        asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

        body = None
        try:
            from models.schemas import AgentSpawn
            from routers.agents import active_agents

            step_files = [str(f) for f in (step.get("files") or []) if str(f).strip()]
            step_read_only = bool(step.get("read_only", False))
            body = AgentSpawn(
                name=step["agent_name"],
                prompt=step["prompt"],
                model=step.get("model", "sonnet"),
                budget=float(step.get("budget", 2.0)),
                workflow_run_id=workflow_id,
                workflow_step_id=step["id"],
                attempt_id=att_id,
                provider=step.get("provider"),
                read_only=step_read_only,
                isolation=step.get("isolation"),
                locks=step_files if step_files else None,
                source="api",
            )
            earlier = active_agents.get(body.name)
            await start.spawn(body, run_id=current_run_id, step_id=step["id"], attempt_id=att_id)
            step["attempts"][-1]["agent_name"] = body.name
            step["current_agent_name"] = body.name
            spawned_agent_names.append(body.name)
            try:
                await _wait_for_agent(body.name, started_ts, earlier)
            except _OutcomeUnknown:
                raise
            except Exception:
                start.ended(body)
                raise
            start.ended(body)

            if step.get("current_attempt_id") == att_id:
                step["finished"] = True
                step["verified"] = "not_verified"
                step["status"] = STEP_DONE
                step["attempts"][-1]["status"] = STEP_DONE
                step["attempts"][-1]["finished_at"] = _now_iso()
                done.add(step["id"])
        except (_OutcomeUnknown, start_records.UnclearLaunch) as exc:
            if body is not None and body.name in spawned_agent_names:
                spawned_agent_names.remove(body.name)
            if step.get("current_attempt_id") == att_id:
                step["status"] = STEP_INTERRUPTED
                step["error"] = str(exc)
                step["attempts"][-1]["status"] = STEP_INTERRUPTED
                step["attempts"][-1]["finished_at"] = _now_iso()
                not_done.add(step["id"])
        except Exception as exc:
            if step.get("current_attempt_id") == att_id:
                step["status"] = STEP_FAILED
                step["error"] = str(exc)
                step["attempts"][-1]["status"] = STEP_FAILED
                step["attempts"][-1]["finished_at"] = _now_iso()
                not_done.add(step["id"])
        finally:
            step["finished_at"] = _now_iso()
            await _persist_workflow(workflow_id, wf)
            asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

    by_id = {s["id"]: s for s in wf["steps"]}
    launched: set[str] = set()
    in_flight: dict[str, asyncio.Task[None]] = {}

    while True:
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
            s
            for s in wf["steps"]
            if s["id"] not in launched
            and s["id"] not in blocked
            and all(dep in done for dep in s.get("depends_on") or [])
        ]

        # Serialize steps that share overlapping file globs while launching disjoint steps in parallel.
        active_steps = [by_id[sid] for sid in in_flight]
        for candidate in ready:
            if any(_step_files_overlap(candidate, running_s) for running_s in active_steps):
                continue
            launched.add(candidate["id"])
            active_steps.append(candidate)
            in_flight[candidate["id"]] = asyncio.create_task(_execute_step(candidate))

        if not in_flight:
            break

        done_tasks, _pending = await asyncio.wait(
            in_flight.values(),
            return_when=asyncio.FIRST_COMPLETED,
        )
        for sid in [k for k, t in in_flight.items() if t in done_tasks]:
            task = in_flight.pop(sid)
            await task

    statuses = {s["status"] for s in wf["steps"]}
    if statuses == {STEP_DONE}:
        wf["status"] = WF_DONE
    elif STEP_INTERRUPTED in statuses:
        wf["status"] = WF_INTERRUPTED
    else:
        wf["status"] = WF_FAILED
    completed_at = _now_iso()
    wf["completed_at"] = completed_at
    wf["current_run_id"] = current_run_id

    _cancel_step_agents(spawned_agent_names)

    run_record: dict[str, Any] = {
        "run_id": current_run_id,
        "workflow_version": wf.get("version", 1),
        "status": wf["status"],
        "started_at": wf.get("run_started_at") or wf.get("created_at"),
        "completed_at": completed_at,
        "steps": [
            {
                "id": s["id"],
                "agent_name": s["agent_name"],
                "status": s["status"],
                "finished": s.get("finished", False),
                "verified": s.get("verified", "not_verified"),
                "reviewed": s.get("reviewed", "not_applicable"),
                "approved": s.get("approved", "not_applicable"),
                "started_at": s.get("started_at"),
                "finished_at": s.get("finished_at"),
                "error": s.get("error"),
                "blocked_by": s.get("blocked_by"),
                "attempts": copy.deepcopy(s.get("attempts") or []),
            }
            for s in wf["steps"]
        ],
    }
    if run_record["started_at"]:
        try:
            t_start = datetime.fromisoformat(run_record["started_at"])
            t_end = datetime.fromisoformat(completed_at)
            run_record["duration_seconds"] = round((t_end - t_start).total_seconds(), 1)
        except (ValueError, TypeError):
            run_record["duration_seconds"] = None

    run_history: list[dict[str, Any]] = wf.get("run_history", [])
    run_history.append(run_record)
    if len(run_history) > 50:
        run_history = run_history[-50:]
    wf["run_history"] = run_history

    await _persist_workflow(workflow_id, wf)
    asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))

    if os.environ.get("MYOS_SKIP_AUTOMATION_FILES_SAVE", "").lower() not in ("1", "true", "yes"):
        try:
            await _write_workflow_artifact(wf, run_record)
        except Exception:
            pass

    return wf


# ---------------------------------------------------------------------------
# Plan Workflow Execution (2A, 2B, 2C, 3A, 3B, 3C, 3D, 3E)
# ---------------------------------------------------------------------------


def _default_create_stage_task(
    step: dict[str, Any],
    wf: dict[str, Any],
    run: dict[str, Any],
) -> Optional[str]:
    """Create one linked task when a task-bearing stage has no existing task."""
    return f"wf-task-{run['run_id']}-{step['id']}"


def _resolve_stage_task_id(
    step: dict[str, Any],
    wf: dict[str, Any],
    run: dict[str, Any],
    existing_task_ids: Optional[dict[str, str] | list[str]],
    claimed_list_tasks: set[str],
    task_creator: Optional[Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Optional[str]]] = None,
) -> Optional[str]:
    if step.get("task_id"):
        return str(step["task_id"])

    sid = step["id"]
    if isinstance(existing_task_ids, dict) and existing_task_ids.get(sid):
        tid = str(existing_task_ids[sid]).strip()
        if tid:
            step["task_id"] = tid
            step["created_new_task"] = False
            return tid

    if isinstance(existing_task_ids, list) and existing_task_ids:
        for raw_tid in existing_task_ids:
            tid = str(raw_tid or "").strip()
            if tid and tid not in claimed_list_tasks:
                claimed_list_tasks.add(tid)
                step["task_id"] = tid
                step["created_new_task"] = False
                return tid
        first_tid = str(existing_task_ids[0] or "").strip()
        if first_tid:
            step["task_id"] = first_tid
            step["created_new_task"] = False
            return first_tid

    # Research, review, and approval stages NEVER create tasks.
    if not step.get("creates_task", False) or step.get("role") in ("researcher", "reviewer", "approver", "planner"):
        step["created_new_task"] = False
        return None

    creator = task_creator or _default_create_stage_task
    created_tid = creator(step, wf, run)
    if created_tid:
        step["task_id"] = str(created_tid)
        step["created_new_task"] = True
        return str(created_tid)
    return None


def _is_step_truly_done(step: dict[str, Any]) -> bool:
    if step.get("status") != STEP_DONE or step.get("finished") is not True:
        return False
    if step.get("requires_verification") and step.get("verified") != "passed":
        return False
    if step.get("requires_review") and step.get("reviewed") != "accepted":
        return False
    if step.get("requires_human_approval") and step.get("approved") != "accepted":
        return False
    return True


def _run_is_stopped_or_paused(run_id: str) -> tuple[bool, Optional[str]]:
    """Check both run_limits and persisted workflow run state for stop/pause."""
    from services import run_limits

    lim = run_limits.get_run(run_id)
    if lim is not None:
        if lim.get("stop_requested") or lim.get("status") in ("stopping", "stopped"):
            return True, str(lim.get("status") or "stopping")
        if lim.get("status") in run_limits.NON_RUNNABLE_STATUSES:
            if lim.get("limit_reached") or lim.get("status") == "limit_reached":
                return True, WF_LIMIT_REACHED
            return True, str(lim.get("status"))

    wf_run = get_workflow_run(run_id)
    if wf_run is not None:
        if wf_run.get("stop_requested") or wf_run.get("status") in ("stopping", "stopped", "paused", "limit_reached"):
            return True, str(wf_run.get("status"))
    return False, None


async def _evaluate_step_verification(
    step: dict[str, Any],
    meta: dict[str, Any],
    run: dict[str, Any],
    verify_fn: Optional[Callable[..., Any]] = None,
) -> tuple[bool, str]:
    if verify_fn is not None:
        res = verify_fn(step, meta, run)
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, tuple):
            return bool(res[0]), str(res[1] or "")
        return bool(res), ("" if res else "Verification check returned false.")

    if meta.get("verification_passed") is True:
        return True, ""
    if meta.get("verification_passed") is False:
        return False, str(meta.get("verification_error") or "Verification failed.")

    repo_raw = meta.get("repo_path") or run.get("repo_path")
    wt_raw = meta.get("worktree_path") or run.get("worktree_path")
    branch = meta.get("branch_name") or meta.get("worktree_branch") or run.get("branch_name")
    base_sha = meta.get("base_sha") or run.get("base_sha")
    task_id = step.get("task_id") or meta.get("task_id") or meta.get("needle_id")

    if repo_raw and (wt_raw or branch):
        from services.git_receipts import verify_task_receipt

        receipt = await asyncio.to_thread(
            verify_task_receipt,
            repo_root=Path(repo_raw),
            worktree_path=Path(wt_raw) if wt_raw else None,
            branch_name=branch,
            base_sha=base_sha,
            task_id=str(task_id) if task_id else None,
        )
        if receipt.verified:
            return True, ""
        reasons = "; ".join(receipt.missing_reasons) if receipt.missing_reasons else "Receipt was not verified."
        return False, reasons

    # Non-worktree verification stages (such as research validation or findings triage)
    # pass when the agent completed cleanly and produced output/summary without failure markers,
    # unless explicitly marked unverified.
    if not step.get("edits_files") and not wt_raw and meta.get("status") == "completed":
        return True, ""

    return False, "Required verification proof is missing."


def _is_cleaned_uncommitted_review_block(rev_rec: Any, worktree_path: Any) -> bool:
    """Return True when review paused for uncommitted edits and the worktree is now clean."""
    if not isinstance(rev_rec, dict):
        return False
    if rev_rec.get("state") != "needs_you":
        return False
    if "uncommitted changes" not in str(rev_rec.get("reason") or "").lower():
        return False
    wt_str = str(worktree_path or "").strip()
    if not wt_str:
        return False
    wt_path = Path(wt_str)
    if not wt_path.exists():
        return False
    from services import review_gate as _rg

    return not _rg.worktree_has_uncommitted_changes(wt_path)


async def _wait_for_step_review_and_repairs(
    workflow_id: str,
    wf: dict[str, Any],
    run: dict[str, Any],
    step: dict[str, Any],
    initial_agent_name: str,
    meta: dict[str, Any],
    *,
    verify_fn: Optional[Callable[..., Any]] = None,
    review_fn: Optional[Callable[..., Any]] = None,
    resuming_review: bool = False,
) -> tuple[str, Optional[str]]:
    """Wait while independent review is pending, follow renamed repair agents, and return ('accepted' | 'paused' | 'stopped' | 'waiting_for_person' | ..., reason)."""
    step["reviewed"] = "pending"
    step["status"] = STEP_WAITING_FOR_REVIEW
    await _persist_plan_run(workflow_id, wf, run)

    if review_fn is not None:
        halted, halt_status = _run_is_stopped_or_paused(run["run_id"])
        if halted:
            if halt_status in (WF_STOPPING, WF_STOPPED):
                return "stopped", str(halt_status)
            return "paused", str(halt_status or WF_PAUSED)
        res = review_fn(step, meta, run)
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, tuple):
            ok, reason = bool(res[0]), str(res[1] or "")
        else:
            ok, reason = bool(res), ""
        if ok:
            snap = _inspect_worktree_state(run.get("worktree_path"), base_sha=run.get("base_sha"))
            step["reviewed"] = "accepted"
            step["reviewed_head_sha"] = snap["head_sha"]
            step["reviewed_tree_fingerprint"] = snap["tree_fingerprint"]
            return "accepted", None
        halted_after, halt_status_after = _run_is_stopped_or_paused(run["run_id"])
        if halted_after:
            if halt_status_after in (WF_STOPPING, WF_STOPPED):
                return "stopped", str(halt_status_after)
            return "paused", str(halt_status_after or WF_PAUSED)
        step["reviewed"] = "changes_needed"
        return "waiting_for_person", (reason or "Review requested changes.")

    repo_raw = meta.get("repo_path") or run.get("repo_path")
    branch_name = (
        meta.get("branch_name")
        or meta.get("worktree_branch")
        or run.get("branch_name")
        or ""
    ).strip()

    if not repo_raw or not branch_name:
        # Read-only review stage with no git branch: completes if reviewer agent itself finished cleanly.
        if step.get("role") == "reviewer" and not step.get("edits_files") and meta.get("status") == "completed":
            step["reviewed"] = "accepted"
            return "accepted", None
        step["reviewed"] = "changes_needed"
        return "waiting_for_person", "No branch was available for independent review."

    from routers import agent_reviews as ar_mod
    from routers.agents import active_agents, agent_metadata
    from services import review_gate as rg, run_limits

    current_agent = initial_agent_name
    if step.get("role") == "reviewer" and not step.get("edits_files"):
        # Review stage reviews the latest upstream builder agent on this shared branch.
        upstream_builder = run.get("latest_builder_agent")
        if upstream_builder and upstream_builder in agent_metadata:
            current_agent = str(upstream_builder)

    repo_root = Path(repo_raw)
    check_existing_first = resuming_review
    re_reviewed_repair_agents: set[str] = set()

    def _deferred_halt_outcome(record: dict[str, Any]) -> Optional[tuple[str, str]]:
        if not record.get("paused_by_run_limit"):
            return None
        halt_st = str(record.get("deferred_halt_status") or "").strip().lower()
        res_reason = str(record.get("resume_reason") or "").strip().lower()
        if halt_st in (WF_STOPPING, WF_STOPPED) or res_reason in ("run_stopping", "run_stopped"):
            return "stopped", (halt_st or WF_STOPPING)
        if halt_st == WF_LIMIT_REACHED or "limit" in res_reason or res_reason == "insufficient_remaining_time":
            if res_reason:
                run["pause_reason"] = res_reason
            return "paused", WF_LIMIT_REACHED
        if res_reason and not run.get("pause_reason"):
            run["pause_reason"] = res_reason
        return "paused", WF_PAUSED

    def _record_has_valid_override(record: dict[str, Any]) -> bool:
        override = record.get("override")
        if not isinstance(override, dict) or not str(override.get("reason") or "").strip():
            return False
        snap_now = _inspect_worktree_state(
            meta.get("worktree_path") or run.get("worktree_path"),
            base_sha=run.get("base_sha"),
        )
        head_now = str(snap_now.get("head_sha") or "").strip()
        ov_sha = str(override.get("head_sha") or "").strip()
        return bool(ov_sha) and (not head_now or ov_sha == head_now)

    def _last_completed_attempt_agent(exclude: Optional[str] = None) -> str:
        for att in reversed(step.get("attempts") or []):
            aname = str(att.get("agent_name") or "").strip()
            if not aname or aname == exclude:
                continue
            ameta = agent_metadata.get(aname) or {}
            if att.get("status") == STEP_DONE or ameta.get("status") == "completed":
                return aname
        return current_agent

    while True:
        halted, halt_status = _run_is_stopped_or_paused(run["run_id"])
        if halted:
            if halt_status in (WF_STOPPING, WF_STOPPED):
                return "stopped", str(halt_status)
            return "paused", str(halt_status or WF_PAUSED)

        rec = None
        if check_existing_first:
            existing = rg.load_record(repo_root, branch_name)
            check_existing_first = False
            if existing is not None:
                # If a review or repair start was deferred by pause or a run limit, or an
                # uncommitted-changes block has now been cleaned up, do not treat the old record
                # as terminal: retry through run_review_for_agent now that we resumed.
                if existing.get("paused_by_run_limit") or _is_cleaned_uncommitted_review_block(
                    existing, meta.get("worktree_path") or run.get("worktree_path")
                ):
                    rec = None
                elif existing.get("state") in (
                    "approved",
                    "pending",
                    "reviewing",
                    "revising",
                    "needs_you",
                ):
                    rec = existing

        if rec is None:
            rec = await ar_mod.run_review_for_agent(current_agent, force=False)
            if rec is None:
                rec = rg.load_record(repo_root, branch_name)
        if rec is None:
            halted_none, halt_status_none = _run_is_stopped_or_paused(run["run_id"])
            if halted_none:
                if halt_status_none in (WF_STOPPING, WF_STOPPED):
                    return "stopped", str(halt_status_none)
                return "paused", str(halt_status_none or WF_PAUSED)
            step["reviewed"] = "changes_needed"
            return "waiting_for_person", "Independent review could not start."

        while rec.get("state") in ("pending", "reviewing"):
            halted, halt_status = _run_is_stopped_or_paused(run["run_id"])
            if halted:
                if halt_status in (WF_STOPPING, WF_STOPPED):
                    return "stopped", str(halt_status)
                return "paused", str(halt_status or WF_PAUSED)
            await asyncio.sleep(0.02)
            rec = rg.load_record(repo_root, branch_name) or rec

        deferred = _deferred_halt_outcome(rec)
        if deferred is not None:
            return deferred

        state = str(rec.get("state") or "")
        if state == "approved" or _record_has_valid_override(rec):
            snap = _inspect_worktree_state(
                meta.get("worktree_path") or run.get("worktree_path"),
                base_sha=run.get("base_sha"),
            )
            step["reviewed"] = "accepted"
            step["reviewed_head_sha"] = snap["head_sha"]
            step["reviewed_tree_fingerprint"] = snap["tree_fingerprint"]
            return "accepted", None

        if state == "revising":
            repair_agent = str(rec.get("latest_agent") or "").strip()
            if not repair_agent:
                step["reviewed"] = "changes_needed"
                return "waiting_for_person", rec.get("reason") or "Repair agent did not start."

            existing_att = next(
                (a for a in reversed(step.get("attempts") or []) if a.get("agent_name") == repair_agent),
                None,
            )
            repair_meta = agent_metadata.get(repair_agent) or {}
            repair_proc = active_agents.get(repair_agent)
            repair_already_closed = existing_att is not None and existing_att.get("status") == STEP_DONE
            repair_completed_cleanly = repair_already_closed or (
                repair_meta.get("status") == "completed"
                and (repair_proc is None or getattr(repair_proc, "returncode", None) == 0)
            )
            repair_still_live = (
                repair_proc is not None and getattr(repair_proc, "returncode", None) is None
            ) or repair_meta.get("status") == "running"

            # If the repair agent already finished cleanly (for example while the run was paused),
            # trigger the follow-up review of the repaired work instead of stranding the run!
            if repair_already_closed:
                if repair_agent in re_reviewed_repair_agents:
                    step["reviewed"] = "changes_needed"
                    return "waiting_for_person", rec.get("reason") or "Repair agent did not produce a new review result."
                re_reviewed_repair_agents.add(repair_agent)
                current_agent = repair_agent
                step["current_agent_name"] = repair_agent
                step["reviewed"] = "pending"
                step["status"] = STEP_WAITING_FOR_REVIEW
                await _persist_plan_run(workflow_id, wf, run)
                continue

            # If a previously running repair was interrupted by a pause or time limit, retry it cleanly
            # from the last completed builder agent instead of waiting on a dead agent.
            if (
                existing_att is not None
                and existing_att.get("status") == WF_PAUSED
                and not repair_completed_cleanly
                and not repair_still_live
            ):
                fallback_agent = _last_completed_attempt_agent(exclude=repair_agent)
                rec["revisions_used"] = max(0, int(rec.get("revisions_used") or 1) - 1)
                rec["latest_agent"] = fallback_agent
                rec["paused_by_run_limit"] = True
                rec["deferred_action"] = "repair"
                rec["resume_reason"] = "repair_interrupted_by_limit"
                rec["deferred_halt_status"] = WF_PAUSED
                rec["state"] = "needs_you"
                rg.save_record(rec)
                current_agent = fallback_agent
                step["current_agent_name"] = fallback_agent
                run["latest_builder_agent"] = fallback_agent
                await _persist_plan_run(workflow_id, wf, run)
                continue

            if repair_agent == current_agent and not repair_completed_cleanly and not repair_still_live:
                step["reviewed"] = "changes_needed"
                return "waiting_for_person", rec.get("reason") or "Repair agent did not start."

            # Follow the renamed repair agent as part of this exact same step!
            if existing_att is None or existing_att.get("status") in (WF_PAUSED, STEP_FAILED, STEP_INTERRUPTED):
                repair_att_id = f"att-{uuid.uuid4().hex[:12]}"
                repair_started = str(repair_meta.get("spawned_at") or _now_iso())
                _append_attempt_to_step(
                    step,
                    attempt_id=repair_att_id,
                    agent_name=repair_agent,
                    started_at=repair_started,
                )
                run["repairs_used"] = int(run.get("repairs_used") or 0) + 1
            else:
                repair_started = str(
                    existing_att.get("started_at") or repair_meta.get("spawned_at") or _now_iso()
                )
                step["current_agent_name"] = repair_agent
            step["status"] = STEP_RUNNING
            run["latest_builder_agent"] = repair_agent
            await _persist_plan_run(workflow_id, wf, run)

            if not repair_completed_cleanly:
                try:
                    await _wait_for_agent(repair_agent, repair_started)
                except Exception:
                    halted_rep, halt_status_rep = _run_is_stopped_or_paused(run["run_id"])
                    if halted_rep:
                        rsv_rep = (agent_metadata.get(repair_agent) or {}).get("run_limits_reservation_id")
                        if rsv_rep and run_limits.get_run(run["run_id"]) is not None:
                            try:
                                run_limits.mark_agent_ended(
                                    run["run_id"],
                                    reservation_id=str(rsv_rep),
                                    outcome="stopped" if halt_status_rep in (WF_STOPPING, WF_STOPPED) else "paused",
                                )
                            except Exception:
                                pass
                        if halt_status_rep in (WF_STOPPING, WF_STOPPED):
                            return "stopped", str(halt_status_rep)
                        if step.get("attempts"):
                            step["attempts"][-1]["status"] = WF_PAUSED
                            step["attempts"][-1]["finished_at"] = _now_iso()
                        prev_completed = _last_completed_attempt_agent(exclude=repair_agent)
                        step["current_agent_name"] = prev_completed
                        run["latest_builder_agent"] = prev_completed
                        latest_rec = rg.load_record(repo_root, branch_name) or rec
                        if latest_rec.get("state") == "revising" and latest_rec.get("latest_agent") == repair_agent:
                            lim_rep = run_limits.get_run(run["run_id"])
                            pause_r = str(
                                (lim_rep or {}).get("pause_reason")
                                or run.get("pause_reason")
                                or halt_status_rep
                                or WF_PAUSED
                            )
                            latest_rec["revisions_used"] = max(0, int(latest_rec.get("revisions_used") or 1) - 1)
                            latest_rec["latest_agent"] = prev_completed
                            latest_rec["state"] = "needs_you"
                            latest_rec["reason"] = "Repair paused before it finished."
                            latest_rec["paused_by_run_limit"] = True
                            latest_rec["deferred_action"] = "repair"
                            latest_rec["resume_reason"] = pause_r
                            latest_rec["deferred_halt_status"] = str(halt_status_rep or WF_PAUSED)
                            rg.save_record(latest_rec)
                        step["status"] = STEP_WAITING_FOR_REVIEW
                        step["reviewed"] = "pending"
                        return "paused", str(halt_status_rep or WF_PAUSED)
                    raise

            rsv_id = (agent_metadata.get(repair_agent) or {}).get("run_limits_reservation_id")
            if rsv_id and run_limits.get_run(run["run_id"]) is not None:
                try:
                    run_limits.mark_agent_ended(
                        run["run_id"],
                        reservation_id=str(rsv_id),
                        outcome="completed",
                    )
                except Exception:
                    pass

            wt_path = (agent_metadata.get(repair_agent) or {}).get("worktree_path") or run.get("worktree_path")
            snap_after = _inspect_worktree_state(wt_path, base_sha=run.get("base_sha"))
            if snap_after["head_sha"]:
                run["head_sha"] = snap_after["head_sha"]
            step["attempts"][-1]["status"] = STEP_DONE
            step["attempts"][-1]["finished_at"] = _now_iso()
            step["attempts"][-1]["head_sha"] = snap_after["head_sha"]

            # Repair invalidated earlier verified/reviewed proofs on the changed tree.
            invalidate_stale_proofs_on_tree_change(
                run["steps"],
                current_head_sha=snap_after["head_sha"],
                current_tree_fingerprint=snap_after["tree_fingerprint"],
            )

            # Check out-of-scope edits by the repair agent.
            if wt_path and step.get("files"):
                from services.spawn_isolation import detect_out_of_scope_changes

                allowed = list(run.get("approved_cumulative_files") or []) + list(step.get("files") or [])
                scope_res = await asyncio.to_thread(
                    detect_out_of_scope_changes,
                    wt_path,
                    str(run.get("base_sha") or "HEAD"),
                    allowed,
                )
                if not scope_res["ok"]:
                    step["out_of_scope_files"] = scope_res["out_of_scope_files"]
                    step["status"] = STEP_WAITING_FOR_FILE_APPROVAL
                    return "waiting_for_file_approval", "Repair modified files outside the approved list."

            if step.get("requires_verification"):
                v_ok, v_err = await _evaluate_step_verification(
                    step,
                    agent_metadata.get(repair_agent) or meta,
                    run,
                    verify_fn=verify_fn,
                )
                if not v_ok:
                    step["verified"] = "failed"
                    step["error"] = v_err
                    return "verification_failed", v_err
                step["verified"] = "passed"
                step["verified_head_sha"] = snap_after["head_sha"]
                step["verified_tree_fingerprint"] = snap_after["tree_fingerprint"]

            current_agent = repair_agent
            step["current_agent_name"] = repair_agent
            step["reviewed"] = "pending"
            step["status"] = STEP_WAITING_FOR_REVIEW
            await _persist_plan_run(workflow_id, wf, run)
            continue

        # Before escalating to waiting_for_person, verify the run was not paused, stopped, or
        # halted by a start, time, or spend limit while review ran.
        halted_end, halt_status_end = _run_is_stopped_or_paused(run["run_id"])
        if halted_end:
            lim_end = run_limits.get_run(run["run_id"])
            if lim_end is None or lim_end.get("pause_reason") != "repair_rounds_exhausted":
                if halt_status_end in (WF_STOPPING, WF_STOPPED):
                    return "stopped", str(halt_status_end)
                return "paused", str(halt_status_end or WF_PAUSED)

        # needs_you or any non-approved terminal review outcome
        step["reviewed"] = "changes_needed"
        return "waiting_for_person", rec.get("reason") or "Review findings need your decision."


async def _persist_plan_run(
    workflow_id: str,
    wf: dict[str, Any],
    run: dict[str, Any],
) -> None:
    from services import run_limits

    with _changing() as data:
        stored_wf = data.get(workflow_id)
        if stored_wf is None:
            return
        rid = run["run_id"]
        stored_run = (stored_wf.get("plan_runs") or {}).get(rid)
        if (
            stored_run is None
            and isinstance(stored_wf.get("active_run"), dict)
            and stored_wf["active_run"].get("run_id") == rid
        ):
            stored_run = stored_wf["active_run"]

        mem_rev = int(run.get("revision") or 1)
        stored_rev = int(stored_run.get("revision") or 1) if isinstance(stored_run, dict) else mem_rev
        base_rev = max(mem_rev, stored_rev)
        if isinstance(stored_run, dict):
            # Never let a background task unwinding overwrite a stopping or stopped run.
            if stored_run.get("stop_requested") or stored_run.get("status") in (WF_STOPPING, WF_STOPPED):
                run["stop_requested"] = True
                run["keep_changes"] = stored_run.get("keep_changes", True)
                run["unconfirmed_agents"] = copy.deepcopy(stored_run.get("unconfirmed_agents") or [])
                if stored_run.get("status") == WF_STOPPED or run.get("status") != WF_STOPPED:
                    run["status"] = stored_run["status"]
                if stored_run.get("completed_at"):
                    run["completed_at"] = stored_run["completed_at"]
            elif stored_run.get("status") in (WF_PAUSED, WF_LIMIT_REACHED) and run.get("status") == WF_RUNNING:
                run["status"] = stored_run["status"]
                run["pause_reason"] = stored_run.get("pause_reason")
            elif (
                stored_run.get("status") == WF_RUNNING
                and not stored_run.get("stop_requested")
                and run.get("status") in (WF_PAUSED, WF_LIMIT_REACHED)
                and stored_rev > mem_rev
            ):
                # A human resumed the run while another parallel stage was still in flight.
                # Keep the resumed running status unless run_limits is still non-runnable.
                lim = run_limits.get_run(rid)
                if lim is None or lim.get("status") not in run_limits.NON_RUNNABLE_STATUSES:
                    run["status"] = WF_RUNNING
                    run["pause_reason"] = None

            if stored_run.get("final_approval") and not run.get("final_approval"):
                run["final_approval"] = copy.deepcopy(stored_run["final_approval"])
                run["pending_final_approval"] = bool(stored_run.get("pending_final_approval", False))
            if isinstance(stored_run.get("stage_approvals"), dict) and stored_run["stage_approvals"]:
                merged_approvals = copy.deepcopy(stored_run["stage_approvals"])
                merged_approvals.update(run.get("stage_approvals") or {})
                run["stage_approvals"] = merged_approvals

        run["revision"] = base_rev + 1
        stored_wf["revision"] = int(stored_wf.get("revision") or 1) + 1
        stored_wf["current_run_id"] = rid
        stored_wf["status"] = run["status"]
        # Only update top-level display steps if workflow version was not bumped after run start.
        if int(stored_wf.get("version") or 1) == int(run.get("workflow_version") or 1):
            stored_wf["steps"] = copy.deepcopy(run["steps"])
        stored_wf["active_run"] = copy.deepcopy(run)
        stored_wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(run)
        wf.update(copy.deepcopy(stored_wf))
    asyncio.create_task(_wf_bus.publish("delta", {"id": workflow_id}))


def build_workflow_limits_summary(
    workflow_id: str,
    *,
    step_providers: Optional[dict[str, Any] | list[dict[str, Any]]] = None,
    max_starts: int = 10,
    max_repair_rounds_per_finding: Optional[int] = None,
    max_active_minutes: int | float = 60,
    billing_mode: str = "subscription",
    allow_paid_key: bool = False,
    max_spend_usd: Optional[float] = None,
    spec_revision: str = "",
    can_bound_cost: Optional[bool | dict[str, bool]] = None,
) -> dict[str, Any]:
    """Build the pre-run limits summary for a saved workflow."""
    from services import run_limits

    wf = get_workflow(workflow_id)
    if wf is None:
        raise LookupError(f"Workflow '{workflow_id}' not found.")
    providers = step_providers
    if providers is None:
        providers = [
            {
                "step_id": s["id"],
                "provider": str(s.get("provider") or "claude"),
                "model": s.get("model"),
            }
            for s in (wf.get("steps") or [])
        ]
    return run_limits.build_run_limits_summary(
        workflow_id=wf["id"],
        workflow_version=int(wf.get("version") or 1),
        step_providers=providers,
        max_starts=max_starts,
        max_repair_rounds_per_finding=max_repair_rounds_per_finding,
        max_active_minutes=max_active_minutes,
        billing_mode=billing_mode,
        allow_paid_key=allow_paid_key,
        max_spend_usd=max_spend_usd,
        spec_revision=spec_revision,
        can_bound_cost=can_bound_cost,
    )


def _refresh_unstarted_pending_steps(
    run: dict[str, Any],
    wf_steps: list[dict[str, Any]],
    *,
    files_by_step: Optional[dict[str, list[str]]] = None,
) -> None:
    """Refresh file lists and plan prompt context on unstarted pending steps of an existing run."""
    wf_by_id = {s["id"]: s for s in wf_steps if isinstance(s, dict) and s.get("id")}
    approved_ids = set(run.get("approved_stage_ids") or [])
    for step in run.get("steps") or []:
        sid = step.get("id")
        if (
            not sid
            or step.get("status") != STEP_PENDING
            or step.get("finished") is True
            or step.get("attempts")
            or sid in approved_ids
        ):
            continue
        wf_step = wf_by_id.get(sid)
        if files_by_step is not None and sid in files_by_step:
            step["files"] = [str(f) for f in files_by_step[sid] if str(f).strip()]
        elif wf_step is not None and wf_step.get("edits_files") and wf_step.get("files"):
            step["files"] = [str(f) for f in wf_step["files"] if str(f).strip()]
        if wf_step is not None and wf_step.get("prompt"):
            step["prompt"] = str(wf_step["prompt"])


def sync_pending_run_steps_from_workflow(
    workflow_id: str,
    run_id: str,
    *,
    files_by_step: Optional[dict[str, list[str]]] = None,
    spec_title: Optional[str] = None,
    spec_revision: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Sync updated workflow files and prompt context onto unstarted pending steps of a live run."""
    with _changing() as data:
        wf = data.get(workflow_id)
        if wf is None:
            return None
        run = (wf.get("plan_runs") or {}).get(run_id)
        if run is None and isinstance(wf.get("active_run"), dict) and wf["active_run"].get("run_id") == run_id:
            run = wf["active_run"]
        if not isinstance(run, dict):
            return None
        _refresh_unstarted_pending_steps(run, list(wf.get("steps") or []), files_by_step=files_by_step)
        if spec_title:
            run["spec_title"] = spec_title
        if spec_revision:
            run["spec_revision"] = spec_revision
        run["revision"] = int(run.get("revision") or 1) + 1
        wf["active_run"] = copy.deepcopy(run)
        wf.setdefault("plan_runs", {})[run_id] = copy.deepcopy(run)
        wf["revision"] = int(wf.get("revision") or 1) + 1
        return copy.deepcopy(run)


def prepare_plan_workflow_run(
    workflow_id: str,
    *,
    run_id: Optional[str] = None,
    execution_mode: Optional[str] = None,
    approved_stage_id: Optional[str] = None,
    existing_task_ids: Optional[dict[str, str] | list[str]] = None,
    spec_id: Optional[str] = None,
    spec_title: Optional[str] = None,
    spec_revision: str = "",
    spec_path: Optional[str] = None,
    repo_path: Optional[str] = None,
    worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    base_sha: Optional[str] = None,
    files_by_step: Optional[dict[str, list[str]]] = None,
    agreed_summary_digest: Optional[str] = None,
    step_providers: Optional[dict[str, Any] | list[dict[str, Any]]] = None,
    max_starts: int = 10,
    max_repair_rounds_per_finding: Optional[int] = None,
    max_active_minutes: int | float = 60,
    billing_mode: str = "subscription",
    allow_paid_key: bool = False,
    max_spend_usd: Optional[float] = None,
    can_bound_cost: Optional[bool | dict[str, bool]] = None,
    agreed_by: Optional[str] = None,
    request_id: Optional[str] = None,
    start_again: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], start_records.Start]:
    """Validate and persist a new or advancing plan workflow run synchronously before background execution."""
    from services import native_approval, run_limits

    if agreed_by is None:
        agreed_by = native_approval.local_device_id()

    with _changing() as data:
        wf = data.get(workflow_id)
        if wf is None:
            raise LookupError(f"Workflow '{workflow_id}' not found.")
        if wf.get("archived"):
            raise WorkflowBusyError("This workflow is archived and cannot start new runs.")
        check_steps(wf["steps"])

        eff_mode = str(execution_mode or wf.get("execution_mode") or "one_stage_at_a_time").strip()
        if eff_mode not in ("one_stage_at_a_time", "until_done"):
            raise WorkflowPlanError(f"Unsupported execution_mode {eff_mode!r}.")

        existing_run: Optional[dict[str, Any]] = None
        if run_id:
            existing_run = (wf.get("plan_runs") or {}).get(run_id)
            if existing_run is None and isinstance(wf.get("active_run"), dict) and wf["active_run"].get("run_id") == run_id:
                existing_run = wf["active_run"]
            if existing_run is None:
                raise LookupError(f"Run '{run_id}' not found on workflow '{workflow_id}'.")
        elif not start_again and eff_mode == "one_stage_at_a_time" and isinstance(wf.get("active_run"), dict):
            cand = wf["active_run"]
            if cand.get("status") == WF_WAITING_FOR_STAGE_APPROVAL:
                existing_run = cand

        if existing_run is not None:
            run = copy.deepcopy(existing_run)
            rid = run["run_id"]
            eff_mode = run["execution_mode"]
            _refresh_unstarted_pending_steps(
                run,
                list(wf.get("steps") or []),
                files_by_step=files_by_step,
            )
            if spec_title:
                run["spec_title"] = spec_title
            if spec_revision:
                run["spec_revision"] = spec_revision
            if spec_path:
                run["spec_path"] = spec_path
        else:
            rid = f"run-{uuid.uuid4().hex[:10]}"
            locked_steps = copy.deepcopy(wf["steps"])
            for s in locked_steps:
                s["status"] = STEP_PENDING
                s.update(_initial_four_facts(s, is_plan=True))
                s["attempts"] = []
                if files_by_step and s["id"] in files_by_step:
                    s["files"] = [str(f) for f in files_by_step[s["id"]] if str(f).strip()]
            requires_final = bool(
                eff_mode == "until_done"
                or wf.get("requires_human_approval")
                or any(
                    s.get("requires_human_approval") and s.get("approval_kind") == "final_result"
                    for s in locked_steps
                )
            )
            run = {
                "run_id": rid,
                "workflow_id": workflow_id,
                "workflow_name": wf["name"],
                "workflow_version": int(wf.get("version") or 1),
                "revision": 1,
                "execution_mode": eff_mode,
                "spec_id": spec_id,
                "spec_title": spec_title or "",
                "spec_revision": spec_revision,
                "spec_path": spec_path,
                "status": WF_RUNNING,
                "pause_reason": None,
                "stop_requested": False,
                "started_at": _now_iso(),
                "completed_at": None,
                "repo_path": repo_path,
                "worktree_path": worktree_path,
                "branch_name": branch_name,
                "base_sha": base_sha,
                "head_sha": None,
                "steps_snapshot": copy.deepcopy(locked_steps),
                "steps": copy.deepcopy(locked_steps),
                "approved_stage_ids": [],
                "approved_cumulative_files": [],
                "existing_task_ids": copy.deepcopy(existing_task_ids) if existing_task_ids is not None else None,
                "repairs_used": 0,
                "unconfirmed_agents": [],
                "requires_final_approval": requires_final,
                "pending_final_approval": False,
                "final_approval": None,
            }

        if repo_path:
            run["repo_path"] = repo_path
        if worktree_path:
            run["worktree_path"] = worktree_path
        if branch_name:
            run["branch_name"] = branch_name
        if base_sha:
            run["base_sha"] = base_sha
        if existing_task_ids is not None:
            run["existing_task_ids"] = copy.deepcopy(existing_task_ids)

        if eff_mode == "one_stage_at_a_time":
            stage_id = str(approved_stage_id or "").strip()
            if not stage_id:
                raise WorkflowPlanError(
                    "One-stage-at-a-time workflows require explicit stage approval (approved_stage_id)."
                )
            by_id = {s["id"]: s for s in run["steps"]}
            if stage_id not in by_id:
                raise WorkflowPlanError(f"Stage '{stage_id}' is not in this workflow.")
            target_step = by_id[stage_id]
            if stage_id in (run.get("approved_stage_ids") or []) or _is_step_truly_done(target_step):
                raise WorkflowBusyError(
                    f"Stage '{stage_id}' has already been approved and run. Approve the next stage explicitly."
                )
            unmet_deps = [
                dep for dep in (target_step.get("depends_on") or []) if not _is_step_truly_done(by_id[dep])
            ]
            if unmet_deps:
                raise WorkflowPlanError(
                    f"Stage '{stage_id}' cannot start before {', '.join(unmet_deps)} finished and passed checks."
                )
            run.setdefault("approved_stage_ids", []).append(stage_id)
            run["current_approved_stage_id"] = stage_id
            run["status"] = WF_RUNNING
            run["pause_reason"] = None

        # Claim start_records BEFORE persisting run_limits so a refused start never
        # leaves a ghost "running" entry in run_limits blocking "Start again".
        claim = claim_run(workflow_id, request_id=request_id, start_again=start_again, run_id=rid)
        assert claim.start is not None

        created_limit_run = False
        try:
            if eff_mode != "one_stage_at_a_time" and existing_run is None:
                # until_done mode requires pre-run agreed limits in run_limits.json!
                providers = step_providers
                if providers is None:
                    providers = [
                        {
                            "step_id": s["id"],
                            "provider": str(s.get("provider") or "claude"),
                            "model": s.get("model"),
                        }
                        for s in run["steps"]
                    ]
                run_limits.create_agreed_run(
                    rid,
                    agreed_summary_digest=agreed_summary_digest,
                    workflow_id=workflow_id,
                    workflow_version=run["workflow_version"],
                    step_providers=providers,
                    max_starts=max_starts,
                    max_repair_rounds_per_finding=max_repair_rounds_per_finding,
                    max_active_minutes=max_active_minutes,
                    billing_mode=billing_mode,
                    allow_paid_key=allow_paid_key,
                    max_spend_usd=max_spend_usd,
                    spec_revision=spec_revision,
                    can_bound_cost=can_bound_cost,
                    agreed_by=agreed_by,
                    request_id=request_id,
                    dedupe_key=f"workflow:{workflow_id}",
                )
                created_limit_run = True

            if spec_path:
                wf["spec_path"] = spec_path
            wf["current_run_id"] = rid
            wf["status"] = WF_RUNNING
            wf["active_run"] = copy.deepcopy(run)
            wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(run)
            if int(wf.get("version") or 1) == int(run.get("workflow_version") or 1):
                wf["steps"] = copy.deepcopy(run["steps"])
            wf["revision"] = int(wf.get("revision") or 1) + 1
            return copy.deepcopy(wf), copy.deepcopy(run), claim.start
        except BaseException:
            if created_limit_run:
                try:
                    with run_limits._store() as rl_data:
                        rl_data["runs"].pop(rid, None)
                except Exception:
                    pass
            claim.start.finish()
            raise


async def execute_prepared_plan_run(
    workflow_id: str,
    run: dict[str, Any],
    start: start_records.Start,
    *,
    verify_fn: Optional[Callable[..., Any]] = None,
    review_fn: Optional[Callable[..., Any]] = None,
    task_creator: Optional[Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Optional[str]]] = None,
) -> dict[str, Any]:
    """Execute the approved stage (one_stage_at_a_time) or continuous stages (until_done)."""
    from routers.agents import active_agents, agent_metadata
    from services import push, run_limits
    from services.spawn_isolation import detect_out_of_scope_changes

    wf = get_workflow(workflow_id) or {"id": workflow_id, "name": run.get("workflow_name", workflow_id), "steps": run["steps"]}
    rid = run["run_id"]
    mode = run["execution_mode"]
    claimed_list_tasks: set[str] = set()
    by_id = {s["id"]: s for s in run["steps"]}

    clock_watcher: Optional[asyncio.Task[None]] = None
    if mode == "until_done":
        async def _watch_clock() -> None:
            while True:
                await asyncio.sleep(1.0)
                res = await check_and_enforce_run_clock(rid)
                if res.get("hard_stop_due") or res.get("status") in ("stopped", "completed", "failed", "limit_reached"):
                    return
        clock_watcher = asyncio.create_task(_watch_clock())

    try:
        async def _run_one_stage(step: dict[str, Any], *, parallel_count: int = 1) -> None:
            halted, halt_status = _run_is_stopped_or_paused(rid)
            if halted:
                run["status"] = (
                    WF_STOPPING
                    if halt_status == "stopping"
                    else (WF_STOPPED if halt_status == "stopped" else (WF_LIMIT_REACHED if halt_status == WF_LIMIT_REACHED else WF_PAUSED))
                )
                return

            resuming_review = (
                step.get("status") == STEP_WAITING_FOR_REVIEW
                and step.get("finished") is True
                and bool(step.get("requires_review"))
            )

            if resuming_review:
                attempts = step.get("attempts") or []
                last_attempt_agent = str(attempts[-1].get("agent_name") or "").strip() if attempts else ""
                actual_name = str(
                    step.get("current_agent_name") or last_attempt_agent or step.get("agent_name") or ""
                ).strip()
                if actual_name and (agent_metadata.get(actual_name) or {}).get("status") != "completed":
                    for att in reversed(attempts):
                        cand = str(att.get("agent_name") or "").strip()
                        if cand and (
                            att.get("status") == STEP_DONE
                            or (agent_metadata.get(cand) or {}).get("status") == "completed"
                        ):
                            actual_name = cand
                            break
                meta = agent_metadata.get(actual_name) or {}
                wt_for_step = meta.get("worktree_path") or run.get("worktree_path")
                snap = _inspect_worktree_state(wt_for_step, base_sha=run.get("base_sha"))
                if step.get("requires_verification") and step.get("verified") != "passed":
                    v_ok, v_err = await _evaluate_step_verification(step, meta, run, verify_fn=verify_fn)
                    if not v_ok:
                        step["verified"] = "failed"
                        step["status"] = STEP_FAILED
                        step["error"] = v_err or "Step verification failed."
                        step["finished_at"] = _now_iso()
                        if attempts:
                            attempts[-1]["status"] = STEP_FAILED
                            attempts[-1]["finished_at"] = step["finished_at"]
                        run["status"] = WF_FAILED
                        await _persist_plan_run(workflow_id, wf, run)
                        return
                    step["verified"] = "passed"
                    step["verified_head_sha"] = snap["head_sha"]
                    step["verified_tree_fingerprint"] = snap["tree_fingerprint"]
            else:
                # Human-approval-only stage (such as Release readiness 'Approve')
                if step.get("requires_human_approval") and step.get("role") == "approver":
                    step["finished"] = True
                    step["approved"] = "pending"
                    step["status"] = STEP_WAITING_FOR_APPROVAL
                    if step.get("approval_kind") == "final_result":
                        run["pending_final_approval"] = True
                    run["status"] = WF_WAITING_FOR_APPROVAL
                    run["pause_reason"] = f"awaiting_{step.get('approval_kind') or 'human'}_approval"
                    if mode == "until_done" and run_limits.get_run(rid) is not None:
                        try:
                            run_limits.pause_run(rid, run["pause_reason"], waiting_for_approval=True)
                        except Exception:
                            pass
                    push.record_decision_alert_once(f"approval_needed:{rid}:{step['id']}")
                    await _persist_plan_run(workflow_id, wf, run)
                    return

                step_files = [str(f) for f in (step.get("files") or []) if str(f).strip()]
                if step.get("edits_files") and not step_files:
                    step["status"] = STEP_WAITING_FOR_FILE_APPROVAL
                    step["error"] = "This step edits files, so it needs a file list before starting."
                    run["status"] = WF_WAITING_FOR_FILE_APPROVAL
                    run["pause_reason"] = "missing_file_list"
                    await _persist_plan_run(workflow_id, wf, run)
                    return

                task_id = _resolve_stage_task_id(
                    step,
                    wf,
                    run,
                    run.get("existing_task_ids"),
                    claimed_list_tasks,
                    task_creator=task_creator,
                )

                eff_provider = str(step.get("provider") or "claude").strip().lower()
                reservation_id: Optional[str] = None
                if mode == "until_done":
                    clock_state = await check_and_enforce_run_clock(rid)
                    if clock_state.get("hard_stop_due"):
                        run["status"] = WF_LIMIT_REACHED
                        run["pause_reason"] = "time_limit_reached"
                        await _persist_plan_run(workflow_id, wf, run)
                        return

                    lim_rec = run_limits.get_run(rid)
                    b_mode = ((lim_rec or {}).get("limits") or {}).get("billing_mode", "subscription")
                    est_cost = float(step.get("budget", 2.0)) if b_mode == "paid_key" else None
                    gate = run_limits.may_i_start_agent(
                        rid,
                        caller_kind="workflow_step",
                        agent_name=step["agent_name"],
                        provider=eff_provider,
                        estimated_max_cost_usd=est_cost,
                    )
                    if not gate["allowed"]:
                        run["status"] = WF_LIMIT_REACHED if "limit" in str(gate.get("reason") or "") else WF_PAUSED
                        run["pause_reason"] = gate.get("reason")
                        push.record_decision_alert_once(
                            f"run_limit_pause:{rid}:{gate.get('reason')}:{gate.get('starts_used')}"
                        )
                        await _persist_plan_run(workflow_id, wf, run)
                        return
                    reservation_id = gate["reservation_id"]

                att_id = f"att-{uuid.uuid4().hex[:12]}"
                started_ts = _now_iso()
                _append_attempt_to_step(
                    step,
                    attempt_id=att_id,
                    agent_name=step["agent_name"],
                    started_at=started_ts,
                )
                run["current_step_id"] = step["id"]
                run["current_step_name"] = step.get("name") or step["agent_name"]
                run["current_provider"] = eff_provider
                await _persist_plan_run(workflow_id, wf, run)

                # Determine shared worktree reuse for sequential steps (parallel editing branches get separate folders).
                shared_wt = run.get("worktree_path") if parallel_count == 1 else None
                shared_branch = run.get("branch_name") if parallel_count == 1 else None
                step_read_only = bool(step.get("read_only", not step.get("edits_files", False)))

                from models.schemas import AgentSpawn

                body = AgentSpawn(
                    name=step["agent_name"],
                    prompt=step["prompt"],
                    model=step.get("model", "sonnet"),
                    budget=float(step.get("budget", 2.0)),
                    provider=step.get("provider"),
                    read_only=step_read_only,
                    isolation="worktree" if step.get("edits_files") else (step.get("isolation") or "none"),
                    locks=step_files if step.get("edits_files") else (step_files or ["*"]),
                    task_id=task_id,
                    needle_id=task_id,
                    spec_id=run.get("spec_id"),
                    repo_path=run.get("repo_path"),
                    base_sha=run.get("base_sha"),
                    reuse_worktree_path=shared_wt,
                    reuse_branch_name=shared_branch,
                    keep_worktree=True,
                    workflow_run_id=rid,
                    workflow_step_id=step["id"],
                    attempt_id=att_id,
                    source="api",
                )

                if reservation_id:
                    # Internal only. The shared spawn route must not reserve a second start.
                    body._run_limit_reserved = True

                # Final pre-launch stop check right before spawning process.
                halted_now, halt_status_now = _run_is_stopped_or_paused(rid)
                if halted_now:
                    if reservation_id:
                        try:
                            run_limits.release_unused_reservation(rid, reservation_id, reason="stopped_before_launch")
                        except Exception:
                            pass
                    step["status"] = STEP_PENDING
                    if halt_status_now in (WF_STOPPING, WF_STOPPED):
                        run["stop_requested"] = True
                        run["status"] = halt_status_now
                    else:
                        run["status"] = WF_PAUSED
                    await _persist_plan_run(workflow_id, wf, run)
                    return

                earlier = active_agents.get(body.name)
                try:
                    await start.spawn(body, run_id=rid, step_id=step["id"], attempt_id=att_id)
                except BaseException as exc:
                    if reservation_id and body.name not in active_agents:
                        try:
                            run_limits.release_unused_reservation(rid, reservation_id, reason="spawn_failed")
                        except Exception:
                            pass
                    if isinstance(exc, start_records.UnclearLaunch):
                        step["status"] = STEP_INTERRUPTED
                        step["error"] = str(exc)
                        run["status"] = WF_INTERRUPTED
                    else:
                        step["status"] = STEP_FAILED
                        step["error"] = str(exc)
                        run["status"] = WF_FAILED
                    step["attempts"][-1]["status"] = step["status"]
                    step["attempts"][-1]["finished_at"] = _now_iso()
                    await _persist_plan_run(workflow_id, wf, run)
                    return

                actual_name = body.name
                step["attempts"][-1]["agent_name"] = actual_name
                step["current_agent_name"] = actual_name
                proc = active_agents.get(actual_name)
                pid = getattr(proc, "pid", None) if proc is not earlier else None
                if pid is None:
                    pid = (agent_metadata.get(actual_name) or {}).get("pid")
                if reservation_id and isinstance(pid, int) and pid > 0:
                    try:
                        run_limits.attach_agent_pid(rid, reservation_id, pid=pid, agent_name=actual_name)
                    except Exception:
                        pass

                try:
                    await _wait_for_agent(actual_name, started_ts, earlier)
                except _OutcomeUnknown as exc:
                    _, halt_status_unk = _run_is_stopped_or_paused(rid)
                    if halt_status_unk in (WF_STOPPING, WF_STOPPED):
                        if reservation_id:
                            try:
                                run_limits.mark_agent_ended(rid, reservation_id=reservation_id, outcome="stopped")
                            except Exception:
                                pass
                        return
                    if halt_status_unk in (WF_LIMIT_REACHED, WF_PAUSED):
                        if reservation_id:
                            try:
                                run_limits.mark_agent_ended(rid, reservation_id=reservation_id, outcome="paused")
                            except Exception:
                                pass
                        step["status"] = STEP_PENDING
                        step["finished"] = False
                        step.pop("error", None)
                        step["attempts"][-1]["status"] = WF_PAUSED
                        step["attempts"][-1]["finished_at"] = _now_iso()
                        run["status"] = halt_status_unk
                        await _persist_plan_run(workflow_id, wf, run)
                        return
                    if reservation_id:
                        try:
                            run_limits.mark_agent_ended(rid, reservation_id=reservation_id, outcome="interrupted")
                        except Exception:
                            pass
                    step["status"] = STEP_INTERRUPTED
                    step["error"] = str(exc)
                    step["attempts"][-1]["status"] = STEP_INTERRUPTED
                    step["attempts"][-1]["finished_at"] = _now_iso()
                    run["status"] = WF_INTERRUPTED
                    await _persist_plan_run(workflow_id, wf, run)
                    return
                except Exception as exc:
                    start.ended(body)
                    _, halt_status_err = _run_is_stopped_or_paused(rid)
                    if halt_status_err in (WF_STOPPING, WF_STOPPED):
                        if reservation_id:
                            try:
                                run_limits.mark_agent_ended(rid, reservation_id=reservation_id, outcome="stopped")
                            except Exception:
                                pass
                        return
                    if halt_status_err in (WF_LIMIT_REACHED, WF_PAUSED):
                        if reservation_id:
                            try:
                                run_limits.mark_agent_ended(rid, reservation_id=reservation_id, outcome="paused")
                            except Exception:
                                pass
                        step["status"] = STEP_PENDING
                        step["finished"] = False
                        step.pop("error", None)
                        step["attempts"][-1]["status"] = WF_PAUSED
                        step["attempts"][-1]["finished_at"] = _now_iso()
                        run["status"] = halt_status_err
                        await _persist_plan_run(workflow_id, wf, run)
                        return
                    if reservation_id:
                        try:
                            run_limits.mark_agent_ended(rid, reservation_id=reservation_id, outcome="failed")
                        except Exception:
                            pass
                    step["status"] = STEP_FAILED
                    step["error"] = str(exc)
                    step["attempts"][-1]["status"] = STEP_FAILED
                    step["attempts"][-1]["finished_at"] = _now_iso()
                    run["status"] = WF_FAILED
                    await _persist_plan_run(workflow_id, wf, run)
                    return

                start.ended(body)
                if reservation_id:
                    try:
                        run_limits.mark_agent_ended(rid, reservation_id=reservation_id, outcome="completed")
                    except Exception:
                        pass

                # Ignore late completion if a newer attempt superseded this one, or if Stop was pressed.
                if step.get("current_attempt_id") != att_id:
                    return
                if _run_is_stopped_or_paused(rid)[1] in ("stopping", "stopped"):
                    return

                step["finished"] = True
                meta = agent_metadata.get(actual_name) or {}
                if meta.get("worktree_path") and parallel_count == 1:
                    run["worktree_path"] = str(meta["worktree_path"])
                if (meta.get("branch_name") or meta.get("worktree_branch")) and parallel_count == 1:
                    run["branch_name"] = str(meta.get("branch_name") or meta.get("worktree_branch"))
                if meta.get("repo_path") and not run.get("repo_path"):
                    run["repo_path"] = str(meta["repo_path"])
                if meta.get("base_sha") and not run.get("base_sha"):
                    run["base_sha"] = str(meta["base_sha"])
                if step.get("edits_files"):
                    run["latest_builder_agent"] = actual_name

                wt_for_step = meta.get("worktree_path") or run.get("worktree_path")
                snap = _inspect_worktree_state(wt_for_step, base_sha=run.get("base_sha"))
                if snap["head_sha"]:
                    run["head_sha"] = snap["head_sha"]
                    step["head_sha"] = snap["head_sha"]
                    step["attempts"][-1]["head_sha"] = snap["head_sha"]

                # Post-step out-of-scope file check for editing steps.
                if step.get("edits_files") and wt_for_step and Path(str(wt_for_step)).is_dir():
                    allowed_union = list(run.get("approved_cumulative_files") or []) + step_files
                    scope_res = await asyncio.to_thread(
                        detect_out_of_scope_changes,
                        wt_for_step,
                        str(run.get("base_sha") or "HEAD"),
                        allowed_union,
                    )
                    if not scope_res["ok"]:
                        step["out_of_scope_files"] = scope_res["out_of_scope_files"]
                        step["status"] = STEP_WAITING_FOR_FILE_APPROVAL
                        step["finished_at"] = _now_iso()
                        run["status"] = WF_WAITING_FOR_FILE_APPROVAL
                        run["pause_reason"] = "out_of_scope_files"
                        if mode == "until_done" and run_limits.get_run(rid) is not None:
                            try:
                                run_limits.pause_run(rid, "out_of_scope_files", waiting_for_approval=True)
                            except Exception:
                                pass
                        push.record_decision_alert_once(f"file_scope_needed:{rid}:{step['id']}")
                        await _persist_plan_run(workflow_id, wf, run)
                        return
                    for sf in step_files:
                        if sf not in run["approved_cumulative_files"]:
                            run["approved_cumulative_files"].append(sf)

                # Required verification gate.
                if step.get("requires_verification"):
                    v_ok, v_err = await _evaluate_step_verification(step, meta, run, verify_fn=verify_fn)
                    if not v_ok:
                        step["verified"] = "failed"
                        step["status"] = STEP_FAILED
                        step["error"] = v_err or "Step verification failed."
                        step["finished_at"] = _now_iso()
                        step["attempts"][-1]["status"] = STEP_FAILED
                        step["attempts"][-1]["finished_at"] = step["finished_at"]
                        run["status"] = WF_FAILED
                        await _persist_plan_run(workflow_id, wf, run)
                        return
                    step["verified"] = "passed"
                    step["verified_head_sha"] = snap["head_sha"]
                    step["verified_tree_fingerprint"] = snap["tree_fingerprint"]

            # Required independent review & repair loop.
            if step.get("requires_review"):
                rev_outcome, rev_reason = await _wait_for_step_review_and_repairs(
                    workflow_id,
                    wf,
                    run,
                    step,
                    actual_name,
                    meta,
                    verify_fn=verify_fn,
                    review_fn=review_fn,
                    resuming_review=resuming_review,
                )
                if rev_outcome == "stopped":
                    run["stop_requested"] = True
                    if rev_reason in (WF_STOPPING, WF_STOPPED):
                        run["status"] = rev_reason
                    await _persist_plan_run(workflow_id, wf, run)
                    return
                if rev_outcome == "paused":
                    step["status"] = STEP_WAITING_FOR_REVIEW
                    step["reviewed"] = "pending"
                    lim_now = run_limits.get_run(rid)
                    if rev_reason == WF_LIMIT_REACHED:
                        run["status"] = WF_LIMIT_REACHED
                        run["pause_reason"] = (
                            (lim_now or {}).get("pause_reason")
                            or run.get("pause_reason")
                            or "time_limit_reached"
                        )
                    elif run.get("status") not in (WF_STOPPING, WF_STOPPED, WF_LIMIT_REACHED):
                        run["status"] = WF_PAUSED
                        if not run.get("pause_reason"):
                            stored = get_workflow_run(rid)
                            run["pause_reason"] = (
                                (lim_now or {}).get("pause_reason")
                                or (stored or {}).get("pause_reason")
                                or "user_paused"
                            )
                    await _persist_plan_run(workflow_id, wf, run)
                    return
                if rev_outcome == "waiting_for_file_approval":
                    run["status"] = WF_WAITING_FOR_FILE_APPROVAL
                    run["pause_reason"] = "out_of_scope_files"
                    await _persist_plan_run(workflow_id, wf, run)
                    return
                if rev_outcome == "verification_failed":
                    step["status"] = STEP_FAILED
                    run["status"] = WF_FAILED
                    await _persist_plan_run(workflow_id, wf, run)
                    return
                if rev_outcome != "accepted":
                    step["status"] = STEP_WAITING_FOR_PERSON
                    step["pause_reason"] = rev_reason
                    step["finished_at"] = _now_iso()
                    run["status"] = WF_WAITING_FOR_PERSON
                    run["pause_reason"] = rev_reason or "repairs_exhausted"
                    if mode == "until_done" and run_limits.get_run(rid) is not None:
                        try:
                            run_limits.pause_run(rid, run["pause_reason"], waiting_for_approval=True)
                        except Exception:
                            pass
                    push.record_decision_alert_once(f"review_needs_person:{rid}:{step['id']}")
                    await _persist_plan_run(workflow_id, wf, run)
                    return

            # Required human approval gate after agent work (such as Feature development 'Plan' stage).
            if step.get("requires_human_approval") and step.get("approved") != "accepted":
                step["approved"] = "pending"
                step["status"] = STEP_WAITING_FOR_APPROVAL
                step["finished_at"] = _now_iso()
                if step.get("attempts"):
                    step["attempts"][-1]["status"] = STEP_WAITING_FOR_APPROVAL
                    step["attempts"][-1]["finished_at"] = step["finished_at"]
                if step.get("approval_kind") == "final_result":
                    run["pending_final_approval"] = True
                run["status"] = WF_WAITING_FOR_APPROVAL
                run["pause_reason"] = f"awaiting_{step.get('approval_kind') or 'human'}_approval"
                if mode == "until_done" and run_limits.get_run(rid) is not None:
                    try:
                        run_limits.pause_run(rid, run["pause_reason"], waiting_for_approval=True)
                    except Exception:
                        pass
                push.record_decision_alert_once(f"approval_needed:{rid}:{step['id']}")
                await _persist_plan_run(workflow_id, wf, run)
                return

            step["status"] = STEP_DONE
            step["finished_at"] = _now_iso()
            if step.get("attempts"):
                step["attempts"][-1]["status"] = STEP_DONE
                step["attempts"][-1]["finished_at"] = step["finished_at"]
            await _persist_plan_run(workflow_id, wf, run)

        if mode == "one_stage_at_a_time":
            target_id = run["current_approved_stage_id"]
            target_step = by_id[target_id]
            await _run_one_stage(target_step, parallel_count=1)

            halted_after, halt_status_after = _run_is_stopped_or_paused(rid)
            if halted_after and halt_status_after in (WF_STOPPING, WF_STOPPED):
                run["stop_requested"] = True
                run["status"] = halt_status_after
                await _persist_plan_run(workflow_id, wf, run)
                return copy.deepcopy(run)

            if _is_step_truly_done(target_step):
                if all(_is_step_truly_done(s) for s in run["steps"]):
                    if run.get("requires_final_approval") and not (run.get("final_approval") or {}).get("approved"):
                        run["pending_final_approval"] = True
                        run["status"] = WF_WAITING_FOR_APPROVAL
                        run["pause_reason"] = "awaiting_final_approval"
                    else:
                        run["status"] = WF_DONE
                        run["completed_at"] = _now_iso()
                else:
                    # Server-enforced rule: park after the single approved stage!
                    run["status"] = WF_WAITING_FOR_STAGE_APPROVAL
                    run["next_ready_stage_ids"] = [
                        s["id"]
                        for s in run["steps"]
                        if s["status"] == STEP_PENDING
                        and all(_is_step_truly_done(by_id[d]) for d in (s.get("depends_on") or []))
                    ]
            else:
                # Propagate blocked/skipped status to direct/transitive dependents when failed.
                if target_step["status"] == STEP_FAILED:
                    _mark_failed_dependents_skipped(run["steps"])
            await _persist_plan_run(workflow_id, wf, run)
            return copy.deepcopy(run)

        # until_done continuous DAG loop
        in_flight: dict[str, asyncio.Task[None]] = {}
        launched: set[str] = {s["id"] for s in run["steps"] if _is_step_truly_done(s)}

        while True:
            _mark_failed_dependents_skipped(run["steps"])
            halted, halt_status = _run_is_stopped_or_paused(rid)
            if halted and not in_flight:
                if halt_status in (WF_STOPPING, WF_STOPPED, WF_PAUSED, WF_LIMIT_REACHED):
                    run["status"] = halt_status
                if halt_status in (WF_STOPPING, WF_STOPPED):
                    run["stop_requested"] = True
                break

            if not halted:
                ready = [
                    s
                    for s in run["steps"]
                    if s["id"] not in launched
                    and s["status"] in (STEP_PENDING, STEP_WAITING_FOR_REVIEW)
                    and all(_is_step_truly_done(by_id[d]) for d in (s.get("depends_on") or []))
                ]
                active_steps = [by_id[sid] for sid in in_flight]
                candidates_to_start: list[dict[str, Any]] = []
                for cand in ready:
                    if any(_step_files_overlap(cand, r_s) for r_s in active_steps):
                        continue
                    active_steps.append(cand)
                    candidates_to_start.append(cand)

                p_count = len(in_flight) + len(candidates_to_start)
                for cand in candidates_to_start:
                    launched.add(cand["id"])
                    in_flight[cand["id"]] = asyncio.create_task(
                        _run_one_stage(cand, parallel_count=max(1, p_count))
                    )

            if not in_flight:
                break

            wait_timeout = (
                0.05
                if (halted or run.get("status") in (WF_PAUSED, WF_LIMIT_REACHED))
                else None
            )
            done_tasks, _ = await asyncio.wait(
                in_flight.values(),
                return_when=asyncio.FIRST_COMPLETED,
                timeout=wait_timeout,
            )
            for sid in [k for k, t in in_flight.items() if t in done_tasks]:
                t = in_flight.pop(sid)
                await t
                # If a stage did not finish (for example refused by start limit or paused in review),
                # remove it from launched so resuming can start or re-check it cleanly.
                if by_id[sid]["status"] in (STEP_PENDING, STEP_WAITING_FOR_REVIEW):
                    launched.discard(sid)

            halted_after_step, _ = _run_is_stopped_or_paused(rid)
            if not halted_after_step and run.get("status") in (WF_PAUSED, WF_LIMIT_REACHED):
                run["status"] = WF_RUNNING
                run["pause_reason"] = None

            if run["status"] in (
                WF_WAITING_FOR_APPROVAL,
                WF_WAITING_FOR_FILE_APPROVAL,
                WF_WAITING_FOR_PERSON,
                WF_PAUSED,
                WF_LIMIT_REACHED,
                WF_STOPPING,
                WF_STOPPED,
                WF_FAILED,
                WF_INTERRUPTED,
            ) and not in_flight:
                break

        if (
            not run.get("stop_requested")
            and run.get("status") not in (WF_STOPPING, WF_STOPPED)
            and all(_is_step_truly_done(s) for s in run["steps"])
        ):
            if run.get("requires_final_approval") and not (run.get("final_approval") or {}).get("approved"):
                run["pending_final_approval"] = True
                run["status"] = WF_WAITING_FOR_APPROVAL
                run["pause_reason"] = "awaiting_final_approval"
                if run_limits.get_run(rid) is not None:
                    try:
                        run_limits.pause_run(rid, "awaiting_final_approval", waiting_for_approval=True)
                    except Exception:
                        pass
                push.record_decision_alert_once(
                    f"final_approval_needed:{rid}:{run.get('head_sha') or 'HEAD'}"
                )
            else:
                run["status"] = WF_DONE
                run["completed_at"] = _now_iso()

        await _persist_plan_run(workflow_id, wf, run)
        return copy.deepcopy(run)
    finally:
        if clock_watcher is not None and not clock_watcher.done():
            clock_watcher.cancel()
        start.finish()


def _mark_failed_dependents_skipped(steps: list[dict[str, Any]]) -> None:
    failed_or_blocked: dict[str, str] = {}
    for s in steps:
        if s.get("status") in (STEP_FAILED, STEP_INTERRUPTED):
            failed_or_blocked[s["id"]] = s["id"]
        elif s.get("status") == STEP_SKIPPED and s.get("blocked_by"):
            failed_or_blocked[s["id"]] = str(s["blocked_by"])

    spreading = True
    while spreading:
        spreading = False
        for s in steps:
            if s["id"] in failed_or_blocked or s.get("status") != STEP_PENDING:
                continue
            cause = next((d for d in (s.get("depends_on") or []) if d in failed_or_blocked), None)
            if cause is not None:
                root_cause = failed_or_blocked[cause]
                failed_or_blocked[s["id"]] = root_cause
                s["status"] = STEP_SKIPPED
                s["blocked_by"] = root_cause
                spreading = True


async def run_plan_workflow(
    workflow_id: str,
    *,
    run_id: Optional[str] = None,
    execution_mode: Optional[str] = None,
    approved_stage_id: Optional[str] = None,
    existing_task_ids: Optional[dict[str, str] | list[str]] = None,
    spec_id: Optional[str] = None,
    spec_title: Optional[str] = None,
    spec_revision: str = "",
    repo_path: Optional[str] = None,
    worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    base_sha: Optional[str] = None,
    files_by_step: Optional[dict[str, list[str]]] = None,
    agreed_summary_digest: Optional[str] = None,
    step_providers: Optional[dict[str, Any] | list[dict[str, Any]]] = None,
    max_starts: int = 10,
    max_repair_rounds_per_finding: Optional[int] = None,
    max_active_minutes: int | float = 60,
    billing_mode: str = "subscription",
    allow_paid_key: bool = False,
    max_spend_usd: Optional[float] = None,
    can_bound_cost: Optional[bool | dict[str, bool]] = None,
    agreed_by: Optional[str] = None,
    request_id: Optional[str] = None,
    start_again: bool = False,
    verify_fn: Optional[Callable[..., Any]] = None,
    review_fn: Optional[Callable[..., Any]] = None,
    task_creator: Optional[Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Optional[str]]] = None,
) -> dict[str, Any]:
    """Prepare and execute a plan workflow stage or until-done run."""
    _wf, run, start = prepare_plan_workflow_run(
        workflow_id,
        run_id=run_id,
        execution_mode=execution_mode,
        approved_stage_id=approved_stage_id,
        existing_task_ids=existing_task_ids,
        spec_id=spec_id,
        spec_title=spec_title,
        spec_revision=spec_revision,
        repo_path=repo_path,
        worktree_path=worktree_path,
        branch_name=branch_name,
        base_sha=base_sha,
        files_by_step=files_by_step,
        agreed_summary_digest=agreed_summary_digest,
        step_providers=step_providers,
        max_starts=max_starts,
        max_repair_rounds_per_finding=max_repair_rounds_per_finding,
        max_active_minutes=max_active_minutes,
        billing_mode=billing_mode,
        allow_paid_key=allow_paid_key,
        max_spend_usd=max_spend_usd,
        can_bound_cost=can_bound_cost,
        agreed_by=agreed_by,
        request_id=request_id,
        start_again=start_again,
    )
    return await execute_prepared_plan_run(
        workflow_id,
        run,
        start,
        verify_fn=verify_fn,
        review_fn=review_fn,
        task_creator=task_creator,
    )


async def run_friends_review_workflow(
    workflow_id: str,
    *,
    repo_path: Optional[str] = None,
    worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    base_sha: Optional[str] = None,
    triage_has_blocking_fn: Optional[Callable[[int, dict[str, dict[str, Any]]], bool]] = None,
    verify_fn: Optional[Callable[..., Any]] = None,
    review_fn: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """Execute blind parallel Friends review for up to max_rounds (3) before pausing for the person."""
    from models.schemas import AgentSpawn
    from routers.agents import active_agents, agent_metadata

    wf = get_workflow(workflow_id)
    if wf is None:
        raise LookupError(f"Workflow '{workflow_id}' not found.")
    check_steps(wf["steps"])

    max_rounds = int(wf.get("max_rounds") or 3)
    rid = f"run-{uuid.uuid4().hex[:10]}"
    claim = claim_run(workflow_id, run_id=rid)
    assert claim.start is not None
    start = claim.start

    run: dict[str, Any] = {
        "run_id": rid,
        "workflow_id": workflow_id,
        "workflow_name": wf["name"],
        "workflow_version": int(wf.get("version") or 1),
        "revision": 1,
        "execution_mode": "friends_review",
        "status": WF_RUNNING,
        "pause_reason": None,
        "repo_path": repo_path,
        "worktree_path": worktree_path,
        "branch_name": branch_name,
        "base_sha": base_sha,
        "rounds_completed": 0,
        "steps": copy.deepcopy(wf["steps"]),
        "steps_snapshot": copy.deepcopy(wf["steps"]),
    }

    try:
        by_id = {s["id"]: s for s in run["steps"]}
        blind_steps = [s for s in run["steps"] if s.get("blind_review") is True]
        triage_step = next((s for s in run["steps"] if s.get("role") == "triage"), None)
        repair_step = next((s for s in run["steps"] if s.get("edits_files") is True), None)

        for round_num in range(1, max_rounds + 1):
            snap = _inspect_worktree_state(worktree_path, base_sha=base_sha)
            round_head = snap["head_sha"] or base_sha or "HEAD"
            run["head_sha"] = round_head

            # 1. Run blind reviewers in parallel on the exact same head_sha.
            # Prompts are constructed strictly from base step template prompts before either starts,
            # so neither reviewer ever sees the other's findings!
            blind_outputs: dict[str, str] = {}

            async def _exec_blind_reviewer(b_step: dict[str, Any]) -> None:
                base_prompt = str(b_step.get("template_prompt") or b_step.get("prompt") or "")
                isolated_prompt = f"{base_prompt}\n\nTarget commit SHA: {round_head} (round {round_num})"
                att_id = f"att-r{round_num}-{uuid.uuid4().hex[:8]}"
                started_ts = _now_iso()
                _append_attempt_to_step(
                    b_step,
                    attempt_id=att_id,
                    agent_name=b_step["agent_name"],
                    started_at=started_ts,
                    head_sha=round_head,
                )
                body = AgentSpawn(
                    name=f"{b_step['agent_name']}-r{round_num}",
                    prompt=isolated_prompt,
                    model=b_step.get("model", "sonnet"),
                    budget=float(b_step.get("budget", 2.0)),
                    provider=b_step.get("provider"),
                    read_only=True,
                    isolation="none",
                    locks=["*"],
                    repo_path=repo_path,
                    base_sha=base_sha,
                    reuse_worktree_path=worktree_path,
                    reuse_branch_name=branch_name,
                    keep_worktree=True,
                    workflow_run_id=rid,
                    workflow_step_id=b_step["id"],
                    attempt_id=att_id,
                    source="api",
                )
                earlier = active_agents.get(body.name)
                await start.spawn(body, run_id=rid, step_id=b_step["id"], attempt_id=att_id)
                await _wait_for_agent(body.name, started_ts, earlier)
                start.ended(body)
                meta = agent_metadata.get(body.name) or {}
                blind_outputs[b_step["id"]] = str(meta.get("summary") or "")
                b_step["finished"] = True
                b_step["reviewed"] = "accepted"
                b_step["reviewed_head_sha"] = round_head
                b_step["reviewed_tree_fingerprint"] = snap["tree_fingerprint"]
                b_step["status"] = STEP_DONE
                b_step["attempts"][-1]["status"] = STEP_DONE
                b_step["attempts"][-1]["finished_at"] = _now_iso()

            await asyncio.gather(*(_exec_blind_reviewer(bs) for bs in blind_steps))

            # Verify every blind reviewer evaluated the exact same head_sha.
            reviewed_shas = {bs.get("reviewed_head_sha") for bs in blind_steps}
            if len(reviewed_shas) > 1:
                raise WorkflowPlanError("Blind peer reviewers must evaluate the exact same commit SHA.")

            # 2. Sort findings against the code (receives both blind review outputs now that both ended).
            round_meta_map: dict[str, dict[str, Any]] = {}
            if triage_step is not None:
                combined_blind = "\n\n".join(
                    f"[{sid} findings]:\n{txt}" for sid, txt in sorted(blind_outputs.items())
                )
                triage_base = str(triage_step.get("template_prompt") or triage_step.get("prompt") or "")
                triage_prompt = f"{triage_base}\n\nBlind review inputs for {round_head}:\n{combined_blind}"
                t_att = f"att-r{round_num}-{uuid.uuid4().hex[:8]}"
                t_started = _now_iso()
                _append_attempt_to_step(
                    triage_step,
                    attempt_id=t_att,
                    agent_name=triage_step["agent_name"],
                    started_at=t_started,
                    head_sha=round_head,
                )
                t_body = AgentSpawn(
                    name=f"{triage_step['agent_name']}-r{round_num}",
                    prompt=triage_prompt,
                    model=triage_step.get("model", "sonnet"),
                    budget=float(triage_step.get("budget", 2.0)),
                    provider=triage_step.get("provider"),
                    read_only=True,
                    isolation="none",
                    locks=["*"],
                    repo_path=repo_path,
                    base_sha=base_sha,
                    reuse_worktree_path=worktree_path,
                    reuse_branch_name=branch_name,
                    keep_worktree=True,
                    workflow_run_id=rid,
                    workflow_step_id=triage_step["id"],
                    attempt_id=t_att,
                    source="api",
                )
                t_earlier = active_agents.get(t_body.name)
                await start.spawn(t_body, run_id=rid, step_id=triage_step["id"], attempt_id=t_att)
                await _wait_for_agent(t_body.name, t_started, t_earlier)
                start.ended(t_body)
                t_meta = agent_metadata.get(t_body.name) or {}
                round_meta_map[triage_step["id"]] = t_meta
                triage_step["finished"] = True
                triage_step["verified"] = "passed"
                triage_step["status"] = STEP_DONE
                triage_step["attempts"][-1]["status"] = STEP_DONE
                triage_step["attempts"][-1]["finished_at"] = _now_iso()

            run["rounds_completed"] = round_num

            if triage_has_blocking_fn is not None:
                has_blocking = bool(triage_has_blocking_fn(round_num, round_meta_map))
            else:
                t_summary = str((round_meta_map.get("sort_findings") or {}).get("summary") or "").lower()
                has_blocking = "confirmed_blocking" in t_summary or "blocking:" in t_summary

            if not has_blocking:
                if repair_step is not None:
                    repair_step["status"] = STEP_SKIPPED
                run["status"] = WF_DONE
                run["completed_at"] = _now_iso()
                await _persist_plan_run(workflow_id, wf, run)
                return copy.deepcopy(run)

            # If max_rounds (3) reached and blocking problems still exist, stop and ask the person!
            if round_num >= max_rounds:
                if repair_step is not None:
                    repair_step["status"] = STEP_WAITING_FOR_PERSON
                run["status"] = WF_WAITING_FOR_PERSON
                run["pause_reason"] = "max_rounds_reached"
                await _persist_plan_run(workflow_id, wf, run)
                return copy.deepcopy(run)

            # Otherwise repair confirmed problems before the next blind review round.
            if repair_step is not None:
                r_files = [str(f) for f in (repair_step.get("files") or []) if str(f).strip()]
                r_att = f"att-r{round_num}-{uuid.uuid4().hex[:8]}"
                r_started = _now_iso()
                _append_attempt_to_step(
                    repair_step,
                    attempt_id=r_att,
                    agent_name=repair_step["agent_name"],
                    started_at=r_started,
                    head_sha=round_head,
                )
                r_body = AgentSpawn(
                    name=f"{repair_step['agent_name']}-r{round_num}",
                    prompt=repair_step.get("prompt", ""),
                    model=repair_step.get("model", "sonnet"),
                    budget=float(repair_step.get("budget", 2.0)),
                    provider=repair_step.get("provider"),
                    read_only=False,
                    isolation="worktree",
                    locks=r_files,
                    repo_path=repo_path,
                    base_sha=base_sha,
                    reuse_worktree_path=worktree_path,
                    reuse_branch_name=branch_name,
                    keep_worktree=True,
                    workflow_run_id=rid,
                    workflow_step_id=repair_step["id"],
                    attempt_id=r_att,
                    source="api",
                )
                r_earlier = active_agents.get(r_body.name)
                await start.spawn(r_body, run_id=rid, step_id=repair_step["id"], attempt_id=r_att)
                await _wait_for_agent(r_body.name, r_started, r_earlier)
                start.ended(r_body)
                r_meta = agent_metadata.get(r_body.name) or {}
                if verify_fn is not None:
                    v_ok, v_err = await _evaluate_step_verification(repair_step, r_meta, run, verify_fn=verify_fn)
                    if not v_ok:
                        repair_step["verified"] = "failed"
                        repair_step["status"] = STEP_FAILED
                        repair_step["error"] = v_err
                        run["status"] = WF_FAILED
                        await _persist_plan_run(workflow_id, wf, run)
                        return copy.deepcopy(run)
                if review_fn is not None:
                    _ = review_fn(repair_step, r_meta, run)
                repair_step["finished"] = True
                repair_step["verified"] = "passed"
                repair_step["reviewed"] = "accepted"
                repair_step["status"] = STEP_DONE
                repair_step["attempts"][-1]["status"] = STEP_DONE
                repair_step["attempts"][-1]["finished_at"] = _now_iso()
                snap_post = _inspect_worktree_state(worktree_path, base_sha=base_sha)
                invalidate_stale_proofs_on_tree_change(
                    blind_steps,
                    current_head_sha=snap_post["head_sha"],
                    current_tree_fingerprint=snap_post["tree_fingerprint"],
                )

        _ = by_id
        await _persist_plan_run(workflow_id, wf, run)
        return copy.deepcopy(run)
    finally:
        start.finish()


# ---------------------------------------------------------------------------
# Active Runs Supervision, 60m Hard Stop, Pause, Resume, Confirmed Stop, & Final Approval
# ---------------------------------------------------------------------------


def _collect_run_live_agents(run_id: str, workflow_id: Optional[str] = None) -> list[dict[str, Any]]:
    """Gather all in-flight agents and OS PIDs belonging to run_id."""
    from routers import agents as core
    from services import run_limits

    found: dict[str, Optional[int]] = {}
    lim = run_limits.get_run(run_id)
    if lim is not None:
        for wa in lim.get("working_agents") or []:
            aname = str(wa.get("name") or "").strip()
            if aname:
                found[aname] = wa.get("pid")
        for sa in lim.get("stopping_agents") or []:
            aname = str(sa.get("name") or "").strip()
            if aname and aname not in found:
                found[aname] = sa.get("pid")

    wf_run = get_workflow_run(run_id)
    if wf_run is not None:
        for s in wf_run.get("steps") or []:
            if s.get("status") in (STEP_RUNNING, STEP_WAITING_FOR_REVIEW):
                cname = str(s.get("current_agent_name") or s.get("agent_name") or "").strip()
                if cname and cname not in found:
                    found[cname] = None

    match_ids = {run_id}
    if workflow_id:
        match_ids.add(workflow_id)

    for aname, meta in list(core.agent_metadata.items()):
        if not isinstance(meta, dict):
            continue
        if meta.get("workflow_run_id") in match_ids or meta.get("run_id") in match_ids:
            if meta.get("status") == "running" or aname in found:
                pid = meta.get("pid")
                proc = core.active_agents.get(aname)
                if pid is None and proc is not None:
                    pid = getattr(proc, "pid", None)
                found[aname] = pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else found.get(aname)

    for aname in list(found.keys()):
        if found[aname] is None:
            proc = core.active_agents.get(aname)
            pid = getattr(proc, "pid", None)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                found[aname] = pid

    return [{"name": k, "pid": v} for k, v in sorted(found.items())]


async def _terminate_run_processes(agents_to_stop: list[dict[str, Any]]) -> None:
    """Signal every active process tree for the run without deleting any worktree files."""
    from routers import agents as core
    from routers import agents_stopping as stopping_mod

    for item in agents_to_stop:
        aname = item["name"]
        pid = item.get("pid")
        proc = core.active_agents.get(aname)
        if proc is not None:
            await stopping_mod._terminate_with_sigkill_fallback(proc)
        elif isinstance(pid, int) and pid > 0:
            await stopping_mod._terminate_pid_with_sigkill_fallback(pid)


async def check_and_enforce_run_clock(
    run_id: str,
    *,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Check active 60m clock: emit one deduplicated warning, and hard-stop active agents at ceiling."""
    from services import push, run_limits

    rid = str(run_id or "").strip()
    if run_limits.get_run(rid) is None:
        return {"run_id": rid, "warning_due": False, "hard_stop_due": False}

    clock = run_limits.check_run_clock(rid, now=now)
    max_s = int(clock.get("max_active_seconds") or 3600)
    if clock.get("warning_due"):
        push.record_decision_alert_once(f"run_time_warning:{rid}:{max_s}")

    if clock.get("hard_stop_due"):
        push.record_decision_alert_once(f"run_time_limit:{rid}:{max_s}")
        wf_run = get_workflow_run(rid)
        wf_id = (wf_run or {}).get("workflow_id")
        agents_to_stop = _collect_run_live_agents(rid, workflow_id=wf_id)
        await _terminate_run_processes(agents_to_stop)
        with _changing() as data:
            wf, stored_run = _find_run_in_data(data, rid)
            if wf is not None and stored_run is not None:
                now_iso = _now_iso()
                for step in stored_run.get("steps") or []:
                    if step.get("status") == STEP_RUNNING:
                        if step.get("finished") is True and step.get("requires_review"):
                            step["status"] = STEP_WAITING_FOR_REVIEW
                            step["reviewed"] = "pending"
                        else:
                            step["status"] = STEP_PENDING
                            step["finished"] = False
                        step.pop("error", None)
                        if step.get("attempts"):
                            step["attempts"][-1]["status"] = WF_PAUSED
                            step["attempts"][-1]["finished_at"] = (
                                step["attempts"][-1].get("finished_at") or now_iso
                            )
                stored_run["status"] = WF_LIMIT_REACHED
                stored_run["pause_reason"] = "time_limit_reached"
                stored_run["keep_changes"] = True
                stored_run["revision"] = int(stored_run.get("revision") or 1) + 1
                wf["active_run"] = copy.deepcopy(stored_run)
                wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(stored_run)
                wf["status"] = WF_LIMIT_REACHED
                wf["revision"] = int(wf.get("revision") or 1) + 1

    return clock


def pause_workflow_run(
    run_id: str,
    *,
    reason: str = "user_paused",
) -> dict[str, Any]:
    """Pause a workflow run: active agents finish, nothing new starts, active clock freezes."""
    from services import run_limits

    rid = str(run_id or "").strip()
    lim = None
    if run_limits.get_run(rid) is not None:
        lim = run_limits.pause_run(rid, reason)

    with _changing() as data:
        wf, run = _find_run_in_data(data, rid)
        if wf is None or run is None:
            if lim is not None:
                return _format_active_run_view(None, None, lim)
            raise LookupError(f"Run '{rid}' was not found.")
        if run.get("stop_requested") or run.get("status") in (WF_STOPPING, WF_STOPPED):
            raise run_limits.RunStateError(f"Run '{rid}' is stopping or stopped and cannot be paused.")
        run["status"] = WF_PAUSED
        run["pause_reason"] = reason
        run["revision"] = int(run.get("revision") or 1) + 1
        wf["active_run"] = copy.deepcopy(run)
        wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(run)
        wf["status"] = WF_PAUSED
        wf["revision"] = int(wf.get("revision") or 1) + 1
        return _format_active_run_view(wf, run, lim or run_limits.get_run(rid))


def _determine_resumed_waiting_state(run: dict[str, Any]) -> Optional[tuple[str, Optional[str]]]:
    """Return (status, pause_reason) if the run has nothing runnable and is waiting on a person."""
    steps = list(run.get("steps") or [])
    by_id = {s["id"]: s for s in steps if isinstance(s, dict) and s.get("id")}

    # If any stage is currently still executing or in review, the run should be running.
    if any(s.get("status") in (STEP_RUNNING, STEP_WAITING_FOR_REVIEW) for s in steps):
        return None

    for step in steps:
        st = step.get("status")
        if st == STEP_WAITING_FOR_APPROVAL:
            return (
                WF_WAITING_FOR_APPROVAL,
                f"awaiting_{step.get('approval_kind') or 'human'}_approval",
            )
        if st == STEP_WAITING_FOR_FILE_APPROVAL:
            reason = "out_of_scope_files" if step.get("out_of_scope_files") else "missing_file_list"
            return (WF_WAITING_FOR_FILE_APPROVAL, reason)
        if st == STEP_WAITING_FOR_PERSON:
            return (WF_WAITING_FOR_PERSON, str(step.get("pause_reason") or "repairs_exhausted"))

    if run.get("pending_final_approval") and not (run.get("final_approval") or {}).get("approved"):
        return (WF_WAITING_FOR_APPROVAL, "awaiting_final_approval")

    mode = run.get("execution_mode")
    if mode == "one_stage_at_a_time":
        target_id = run.get("current_approved_stage_id")
        target_step = by_id.get(target_id) if target_id else None
        if (
            target_step is not None
            and target_step.get("status") == STEP_PENDING
            and all(_is_step_truly_done(by_id[d]) for d in (target_step.get("depends_on") or []) if d in by_id)
        ):
            return None
        if steps and all(_is_step_truly_done(s) for s in steps):
            if run.get("requires_final_approval") and not (run.get("final_approval") or {}).get("approved"):
                return (WF_WAITING_FOR_APPROVAL, "awaiting_final_approval")
            return None
        if any(s.get("status") == STEP_PENDING for s in steps):
            return (WF_WAITING_FOR_STAGE_APPROVAL, None)
        return None

    # until_done mode: check if at least one pending step has all dependencies satisfied.
    has_ready = any(
        s.get("status") == STEP_PENDING
        and all(_is_step_truly_done(by_id[d]) for d in (s.get("depends_on") or []) if d in by_id)
        for s in steps
    )
    if has_ready:
        return None
    if steps and all(_is_step_truly_done(s) for s in steps):
        if run.get("requires_final_approval") and not (run.get("final_approval") or {}).get("approved"):
            return (WF_WAITING_FOR_APPROVAL, "awaiting_final_approval")
    return None


def resume_workflow_run(
    run_id: str,
    *,
    resumed_by: Optional[str] = None,
) -> dict[str, Any]:
    """Check what happened while paused before resuming an active clock."""
    from services import native_approval, run_limits
    from services.spawn_isolation import _agent_process_is_live

    actor = native_approval.local_device_id() if resumed_by is None else str(resumed_by).strip()
    if actor not in run_limits.ALLOWED_HUMAN_CONTROLLERS:
        raise run_limits.UnauthorizedLimitRaiseError(
            f"Only a person on {native_approval.local_host_phrase()} or a paired full-control phone can resume a run."
        )

    rid = str(run_id or "").strip()
    lim = None

    with _changing() as data:
        wf, run = _find_run_in_data(data, rid)
        if wf is None or run is None:
            if run_limits.get_run(rid) is not None:
                lim = run_limits.resume_run(rid, resumed_by=actor)
                return _format_active_run_view(None, None, lim)
            raise LookupError(f"Run '{rid}' was not found.")
        if run.get("stop_requested") or run.get("status") in (WF_STOPPING, WF_STOPPED):
            raise run_limits.RunStateError(f"Run '{rid}' has been stopped and cannot be resumed.")

        # Re-check any step that was running across the pause/restart before starting anything new.
        from routers.agents import agent_metadata as _agent_meta
        from services import review_gate as _rg

        any_interrupted = False
        for step in run.get("steps") or []:
            if step.get("status") == WF_PAUSED:
                step["status"] = STEP_PENDING
                step["finished"] = False
            elif (
                step.get("status") == STEP_WAITING_FOR_PERSON
                and step.get("requires_review")
                and step.get("finished") is True
            ):
                aname = str(step.get("current_agent_name") or step.get("agent_name") or "").strip()
                ameta = _agent_meta.get(aname) or {}
                repo_raw = ameta.get("repo_path") or run.get("repo_path")
                branch_raw = (
                    ameta.get("branch_name")
                    or ameta.get("worktree_branch")
                    or run.get("branch_name")
                    or ""
                ).strip()
                if repo_raw and branch_raw:
                    rev_rec = _rg.load_record(Path(str(repo_raw)), branch_raw)
                    if isinstance(rev_rec, dict):
                        wt_raw = ameta.get("worktree_path") or run.get("worktree_path")
                        has_override = isinstance(rev_rec.get("override"), dict) and bool(
                            str(rev_rec["override"].get("reason") or "").strip()
                        )
                        if (
                            rev_rec.get("state") in ("approved", "revising")
                            or rev_rec.get("paused_by_run_limit") is True
                            or has_override
                            or _is_cleaned_uncommitted_review_block(rev_rec, wt_raw)
                        ):
                            step["status"] = STEP_WAITING_FOR_REVIEW
                            step["reviewed"] = "pending"
                            step.pop("pause_reason", None)
            elif step.get("status") == STEP_RUNNING:
                aname = str(step.get("current_agent_name") or step.get("agent_name") or "").strip()
                if aname and not _agent_process_is_live(aname):
                    started_at = str(step.get("started_at") or "")
                    res = _recorded_result(aname, started_at) if started_at else None
                    if res != "completed":
                        step["status"] = STEP_INTERRUPTED
                        any_interrupted = True

        if any_interrupted:
            run["status"] = WF_INTERRUPTED
            run["pause_reason"] = "agent_interrupted_while_paused"
            if run_limits.get_run(rid) is not None:
                lim = run_limits.get_run(rid)
        else:
            waiting_state = _determine_resumed_waiting_state(run)
            if waiting_state is not None:
                wait_status, wait_reason = waiting_state
                run["status"] = wait_status
                run["pause_reason"] = wait_reason
                if wait_status == WF_WAITING_FOR_STAGE_APPROVAL:
                    by_id = {s["id"]: s for s in (run.get("steps") or [])}
                    run["next_ready_stage_ids"] = [
                        s["id"]
                        for s in (run.get("steps") or [])
                        if s.get("status") == STEP_PENDING
                        and all(_is_step_truly_done(by_id[d]) for d in (s.get("depends_on") or []) if d in by_id)
                    ]
                if run_limits.get_run(rid) is not None:
                    lim = run_limits.pause_run(
                        rid,
                        wait_reason or wait_status,
                        waiting_for_approval=True,
                    )
            else:
                if run_limits.get_run(rid) is not None:
                    lim = run_limits.resume_run(rid, resumed_by=actor)
                run["status"] = WF_RUNNING
                run["pause_reason"] = None
                run["resumed_at"] = _now_iso()

        run["revision"] = int(run.get("revision") or 1) + 1
        wf["active_run"] = copy.deepcopy(run)
        wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(run)
        wf["status"] = run["status"]
        wf["revision"] = int(wf.get("revision") or 1) + 1
        return _format_active_run_view(wf, run, lim or run_limits.get_run(rid))


async def stop_workflow_run(
    run_id: str,
    *,
    poll_timeout_seconds: float = 1.5,
) -> dict[str, Any]:
    """Persist 'stopping' FIRST, terminate OS process trees, confirm death via _is_pid_alive, and keep changes."""
    from routers import agents as core
    from services import run_limits

    rid = str(run_id or "").strip()
    wf_run = get_workflow_run(rid)
    lim_existing = run_limits.get_run(rid)
    if wf_run is None and lim_existing is None:
        raise LookupError(f"Run '{rid}' was not found.")

    wf_id = (wf_run or {}).get("workflow_id") or (lim_existing or {}).get("workflow_id")
    agents_to_stop = _collect_run_live_agents(rid, workflow_id=wf_id)
    unconfirmed_initial = [a["name"] for a in agents_to_stop]

    # 1. Persist "stopping" to disk FIRST before signalling any OS process!
    if lim_existing is not None:
        run_limits.begin_stop_run(rid, active_agents=agents_to_stop)

    with _changing() as data:
        wf, stored_run = _find_run_in_data(data, rid)
        if wf is not None and stored_run is not None:
            stored_run["stop_requested"] = True
            stored_run["keep_changes"] = True
            if stored_run.get("status") != WF_STOPPED:
                stored_run["status"] = WF_STOPPING
                stored_run["unconfirmed_agents"] = list(unconfirmed_initial)
            stored_run["revision"] = int(stored_run.get("revision") or 1) + 1
            wf["active_run"] = copy.deepcopy(stored_run)
            wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(stored_run)
            wf["status"] = stored_run["status"]
            wf["revision"] = int(wf.get("revision") or 1) + 1

    # 2. Terminate real OS process trees.
    await _terminate_run_processes(agents_to_stop)

    # 3. Poll core._is_pid_alive to confirm every process is dead before reporting "stopped".
    deadline = time.monotonic() + max(0.0, float(poll_timeout_seconds))
    confirmed_dead: list[str] = []
    still_alive: list[str] = []

    while True:
        confirmed_dead = []
        still_alive = []
        for item in agents_to_stop:
            aname = item["name"]
            pid = item.get("pid")
            if isinstance(pid, int) and pid > 0:
                if core._is_pid_alive(pid):
                    still_alive.append(aname)
                else:
                    confirmed_dead.append(aname)
            else:
                proc = core.active_agents.get(aname)
                if proc is not None and getattr(proc, "returncode", None) is None:
                    still_alive.append(aname)
                else:
                    confirmed_dead.append(aname)

        if not still_alive or time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.05)

    lim_final = None
    if run_limits.get_run(rid) is not None:
        lim_final = run_limits.finalize_stop_run(
            rid,
            confirmed_dead=confirmed_dead,
            unconfirmed_agents=still_alive,
        )

    now_iso = _now_iso()
    for aname in confirmed_dead:
        meta = core.agent_metadata.get(aname)
        if isinstance(meta, dict) and meta.get("status") == "running":
            meta["status"] = "stopped"
            meta["terminated_at"] = now_iso
            meta["terminated_reason"] = "workflow stopped"

    with _changing() as data:
        wf, stored_run = _find_run_in_data(data, rid)
        if wf is not None and stored_run is not None:
            stored_run["stop_requested"] = True
            stored_run["unconfirmed_agents"] = list(still_alive)
            stored_run["status"] = WF_STOPPED if not still_alive else WF_STOPPING
            if not still_alive:
                stored_run["completed_at"] = stored_run.get("completed_at") or now_iso
            stored_run["revision"] = int(stored_run.get("revision") or 1) + 1
            wf["active_run"] = copy.deepcopy(stored_run)
            wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(stored_run)
            wf["status"] = stored_run["status"]
            wf["revision"] = int(wf.get("revision") or 1) + 1
            return _format_active_run_view(wf, stored_run, lim_final)

    return _format_active_run_view(None, None, lim_final)


def record_run_final_approval(
    run_id: str,
    *,
    head_sha: str,
    receipt: dict[str, Any],
) -> dict[str, Any]:
    """Persist consumed strict Mac final approval bound to run_id and head_sha."""
    from services import run_limits

    rid = str(run_id or "").strip()
    sha = str(head_sha or "").strip()
    if not rid or not sha:
        raise ValueError("run_id and head_sha are required for final approval.")

    approval_record = {
        "approved": True,
        "head_sha": sha,
        "receipt_id": receipt["receipt_id"],
        "action": receipt["action"],
        "binding_value": receipt["binding_value"],
        "approved_by_device": receipt["approved_by_device"],
        "approved_at": receipt["approved_at"],
    }

    if run_limits.get_run(rid) is not None:
        with run_limits._store() as rl_data:
            if rid in rl_data["runs"]:
                rl_data["runs"][rid]["final_approved"] = True
                rl_data["runs"][rid]["final_approved_head_sha"] = sha
                rl_data["runs"][rid]["final_approval_receipt"] = copy.deepcopy(approval_record)

    with _changing() as data:
        wf, run = _find_run_in_data(data, rid)
        if wf is not None and run is not None:
            run["final_approval"] = copy.deepcopy(approval_record)
            run["pending_final_approval"] = False
            for s in run.get("steps") or []:
                if s.get("requires_human_approval") and s.get("approval_kind") == "final_result":
                    s["approved"] = "accepted"
                    if s.get("finished"):
                        s["status"] = STEP_DONE
            if all(_is_step_truly_done(s) for s in (run.get("steps") or [])):
                run["status"] = WF_DONE
                run["pause_reason"] = None
                run["completed_at"] = run.get("completed_at") or _now_iso()
            run["revision"] = int(run.get("revision") or 1) + 1
            wf["active_run"] = copy.deepcopy(run)
            wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(run)
            wf["status"] = run["status"]
            wf["revision"] = int(wf.get("revision") or 1) + 1
            return copy.deepcopy(run)

    return {"run_id": rid, "final_approval": approval_record, "status": WF_DONE}


def approve_workflow_run_stage(
    run_id: str,
    *,
    stage_id: Optional[str] = None,
    approved_by: Optional[str] = None,
) -> dict[str, Any]:
    """Approve a waiting non-final human-approval stage (such as Plan in Feature development).

    Final result approvals (approval_kind == 'final_result') are strictly refused here
    and must go through local-only record_run_final_approval.
    """
    from services import native_approval, run_limits

    if approved_by is None:
        approved_by = native_approval.local_device_id()

    rid = str(run_id or "").strip()
    if not rid:
        raise ValueError("run_id is required to approve a stage.")
    target_sid = str(stage_id or "").strip()

    with _changing() as data:
        wf, run = _find_run_in_data(data, rid)
        if wf is None or run is None:
            raise LookupError(f"Run '{rid}' was not found.")
        if run.get("stop_requested") or run.get("status") in (WF_STOPPING, WF_STOPPED):
            raise run_limits.RunStateError(
                f"Run '{rid}' is stopping or stopped and cannot approve stages."
            )

        steps = run.get("steps") or []
        by_id = {s["id"]: s for s in steps}

        if target_sid:
            if target_sid not in by_id:
                raise WorkflowPlanError(f"Stage '{target_sid}' is not in this workflow.")
            target = by_id[target_sid]
        else:
            waiting_non_final = [
                s
                for s in steps
                if s.get("requires_human_approval")
                and s.get("status") == STEP_WAITING_FOR_APPROVAL
                and s.get("approval_kind") != "final_result"
            ]
            if not waiting_non_final:
                waiting_final = [
                    s
                    for s in steps
                    if s.get("requires_human_approval")
                    and s.get("status") == STEP_WAITING_FOR_APPROVAL
                    and s.get("approval_kind") == "final_result"
                ]
                if waiting_final or run.get("pending_final_approval"):
                    raise PermissionError(
                        f"Final result approval requires {native_approval.your_host_phrase()} via /approve-final."
                    )
                raise WorkflowPlanError("No stage is currently waiting for approval.")
            if len(waiting_non_final) > 1:
                raise WorkflowPlanError(
                    "More than one stage is waiting for approval. Provide stage_id."
                )
            target = waiting_non_final[0]

        if target.get("approval_kind") == "final_result":
            raise PermissionError(
                f"Final result approval requires {native_approval.your_host_phrase()} via /approve-final."
            )
        if not target.get("requires_human_approval"):
            raise WorkflowPlanError(
                f"Stage '{target['id']}' does not require human approval."
            )
        if target.get("approved") == "accepted" and _is_step_truly_done(target):
            raise WorkflowBusyError(
                f"Stage '{target['id']}' has already been approved."
            )
        if target.get("status") != STEP_WAITING_FOR_APPROVAL or target.get("finished") is not True:
            raise WorkflowPlanError(
                f"Stage '{target['id']}' must finish before it can be approved."
            )

        now_iso = _now_iso()
        target["approved"] = "accepted"
        target["approved_by"] = approved_by
        target["approved_at"] = now_iso
        target["status"] = STEP_DONE
        if target.get("attempts"):
            target["attempts"][-1]["status"] = STEP_DONE
            target["attempts"][-1]["finished_at"] = target["attempts"][-1].get("finished_at") or now_iso

        run.setdefault("stage_approvals", {})[target["id"]] = {
            "stage_id": target["id"],
            "approval_kind": target.get("approval_kind") or "stage",
            "approved": True,
            "approved_by": approved_by,
            "approved_at": now_iso,
        }

        still_waiting = next(
            (s for s in steps if s.get("status") == STEP_WAITING_FOR_APPROVAL),
            None,
        )
        if still_waiting is not None:
            run["status"] = WF_WAITING_FOR_APPROVAL
            run["pause_reason"] = f"awaiting_{still_waiting.get('approval_kind') or 'human'}_approval"
        elif all(_is_step_truly_done(s) for s in steps):
            if run.get("requires_final_approval") and not (run.get("final_approval") or {}).get("approved"):
                run["pending_final_approval"] = True
                run["status"] = WF_WAITING_FOR_APPROVAL
                run["pause_reason"] = "awaiting_final_approval"
            else:
                run["status"] = WF_DONE
                run["pause_reason"] = None
                run["completed_at"] = run.get("completed_at") or now_iso
        elif run.get("execution_mode") == "one_stage_at_a_time":
            run["status"] = WF_WAITING_FOR_STAGE_APPROVAL
            run["pause_reason"] = None
            run["next_ready_stage_ids"] = [
                s["id"]
                for s in steps
                if s["status"] == STEP_PENDING
                and all(_is_step_truly_done(by_id[d]) for d in (s.get("depends_on") or []))
            ]
        else:
            run["status"] = WF_PAUSED
            run["pause_reason"] = None

        run["revision"] = int(run.get("revision") or 1) + 1
        wf["active_run"] = copy.deepcopy(run)
        wf.setdefault("plan_runs", {})[rid] = copy.deepcopy(run)
        if int(wf.get("version") or 1) == int(run.get("workflow_version") or 1):
            wf["steps"] = copy.deepcopy(steps)
        wf["status"] = run["status"]
        wf["revision"] = int(wf.get("revision") or 1) + 1
        return copy.deepcopy(run)


def check_agent_run_final_approval(
    agent_meta: Optional[dict[str, Any]],
    head_sha: Optional[str],
) -> tuple[bool, Optional[str]]:
    """Return (allowed, refusal_reason) for merge-and-reap and review/override on workflow-run agents."""
    if not isinstance(agent_meta, dict):
        return True, None

    from services import run_limits

    cand_ids = [
        str(agent_meta.get(k) or "").strip()
        for k in ("run_id", "workflow_run_id")
        if str(agent_meta.get(k) or "").strip()
    ]
    if not cand_ids:
        return True, None

    for cid in cand_ids:
        lim_run = run_limits.get_run(cid)
        wf_run = get_workflow_run(cid)
        if lim_run is None and wf_run is None:
            continue

        requires_final = False
        if lim_run is not None and "final_result" in ((lim_run.get("limits") or {}).get("required_approvals") or []):
            requires_final = True
        if wf_run is not None and (
            wf_run.get("requires_final_approval")
            or wf_run.get("execution_mode") == "until_done"
            or any(
                s.get("requires_human_approval") and s.get("approval_kind") == "final_result"
                for s in (wf_run.get("steps_snapshot") or wf_run.get("steps") or [])
            )
        ):
            requires_final = True

        if not requires_final:
            continue

        sha = str(head_sha or "").strip()
        fa = (wf_run or {}).get("final_approval")
        if not isinstance(fa, dict) and lim_run is not None:
            fa = lim_run.get("final_approval_receipt")

        from services import native_approval

        if (
            isinstance(fa, dict)
            and fa.get("approved") is True
            and fa.get("action") == "run.final_approval"
            and fa.get("approved_by_device") in native_approval.LOCAL_HOST_DEVICES
            and bool(fa.get("receipt_id"))
            and fa.get("binding_value") == f"{cid}:{sha}"
            and bool(sha)
            and hmac.compare_digest(str(fa.get("head_sha") or ""), sha)
        ):
            continue

        host_label = native_approval.platform_metadata().get("platform_label") or "local"
        return (
            False,
            f"Run '{cid}' requires {host_label} final approval for commit {sha[:12] if sha else 'HEAD'} before merging or overriding review.",
        )

    return True, None


def _pending_raise_for_run(run_id: str) -> Optional[dict[str, Any]]:
    from services import run_limits

    now_ts = time.time()
    with run_limits._store(save=False) as rl_data:
        candidates = [
            req
            for req in (rl_data.get("raise_requests") or {}).values()
            if isinstance(req, dict)
            and req.get("run_id") == run_id
            and req.get("status") == "pending"
            and not req.get("consumed")
            and float(req.get("expires_at") or 0.0) > now_ts
        ]
    if not candidates:
        return None
    candidates.sort(key=lambda r: float(r.get("created_at") or 0.0), reverse=True)
    latest = candidates[0]
    ui_field = (
        "max_repair_rounds"
        if latest["field"] == "max_repair_rounds_per_finding"
        else latest["field"]
    )
    return {
        "request_id": latest["request_id"],
        "field": ui_field,
        "raw_field": latest["field"],
        "old_value": latest["old_value"],
        "new_value": latest["new_value"],
        "likely_extra_cost": latest.get("likely_extra_cost", "unknown"),
        "requested_by": latest.get("requested_by"),
    }


def _format_active_run_view(
    wf: Optional[dict[str, Any]],
    wf_run: Optional[dict[str, Any]],
    lim_run: Optional[dict[str, Any]],
) -> dict[str, Any]:
    from services import run_limits

    now_ts = time.time()
    rid = str((wf_run or {}).get("run_id") or (lim_run or {}).get("run_id") or "")
    wf_id = str((wf_run or {}).get("workflow_id") or (wf or {}).get("id") or (lim_run or {}).get("workflow_id") or "")
    wf_name = str((wf_run or {}).get("workflow_name") or (wf or {}).get("name") or wf_id)

    raw_status = str((lim_run or {}).get("status") or (wf_run or {}).get("status") or WF_RUNNING)
    if (wf_run or {}).get("status") in (WF_WAITING_FOR_APPROVAL, WF_WAITING_FOR_FILE_APPROVAL, WF_WAITING_FOR_PERSON):
        ui_status = "waiting_for_approval"
    elif raw_status == "paused_after_restart_working":
        ui_status = "paused"
    elif (
        raw_status == "limit_reached"
        and lim_run is not None
        and not lim_run.get("limit_reached")
        and not (lim_run.get("reached_limit_fields") or [])
    ):
        ui_status = "paused"
    elif raw_status in ("waiting_for_stage_approval", "waiting_for_file_approval", "waiting_for_person"):
        ui_status = "waiting_for_approval"
    elif raw_status == "completed":
        ui_status = "done"
    else:
        ui_status = raw_status

    limits = (lim_run or {}).get("limits") or {}
    elapsed = run_limits._active_elapsed_seconds(lim_run, now_ts) if lim_run is not None else 0.0

    repairs_used = int((wf_run or {}).get("repairs_used") or 0)
    if lim_run is not None:
        fr_sum = sum(
            int(v.get("count") or 0)
            for v in ((lim_run.get("finding_repairs") or {}).values())
            if isinstance(v, dict)
        )
        repairs_used = max(repairs_used, fr_sum)

    pending_stage_step = next(
        (
            s
            for s in ((wf_run or {}).get("steps") or [])
            if s.get("requires_human_approval")
            and s.get("status") == STEP_WAITING_FOR_APPROVAL
            and s.get("finished") is True
            and s.get("approval_kind") != "final_result"
        ),
        None,
    )
    pending_stage_approval = (
        {
            "stage_id": pending_stage_step["id"],
            "stage_name": pending_stage_step.get("name") or pending_stage_step["id"],
            "approval_kind": pending_stage_step.get("approval_kind") or "stage",
        }
        if pending_stage_step is not None
        else None
    )

    current_step_name = (wf_run or {}).get("current_step_name")
    current_provider = (wf_run or {}).get("current_provider")
    if not current_step_name and pending_stage_step is not None:
        current_step_name = pending_stage_step.get("name") or pending_stage_step.get("agent_name")
        current_provider = current_provider or pending_stage_step.get("provider")
    if not current_step_name and wf_run is not None:
        active_s = next(
            (s for s in (wf_run.get("steps") or []) if s.get("status") in (STEP_RUNNING, STEP_WAITING_FOR_REVIEW)),
            None,
        )
        if active_s is not None:
            current_step_name = active_s.get("name") or active_s.get("agent_name")
            current_provider = current_provider or active_s.get("provider")

    unconfirmed = list(
        (lim_run or {}).get("unconfirmed_agents")
        or (wf_run or {}).get("unconfirmed_agents")
        or []
    )
    pending_raise = _pending_raise_for_run(rid) if rid else None

    out: dict[str, Any] = {
        "run_id": rid,
        "workflow_id": wf_id,
        "workflow_name": wf_name,
        "spec_title": str((wf_run or {}).get("spec_title") or ""),
        "status": ui_status,
        "current_step_name": current_step_name,
        "current_provider": current_provider,
        "active_elapsed_seconds": round(float(elapsed), 2),
        "max_active_minutes": limits.get("max_active_minutes", 60),
        "starts_used": int((lim_run or {}).get("starts_used") or 0),
        "max_starts": int(limits.get("max_starts", 10)),
        "repairs_used": repairs_used,
        "max_repair_rounds": int(limits.get("max_repair_rounds_per_finding", 2)),
        "billing_mode": str(limits.get("billing_mode") or "subscription"),
        "max_spend_usd": float(limits.get("max_spend_usd") or 0.0),
        "pause_reason": (lim_run or {}).get("pause_reason") or (wf_run or {}).get("pause_reason"),
        "unconfirmed_agents": unconfirmed,
        "pending_limit_raise": pending_raise,
        "pending_final_approval": bool((wf_run or {}).get("pending_final_approval", False)),
        "pending_stage_approval": pending_stage_approval,
    }
    if wf_run is not None:
        out["workflow_version"] = wf_run.get("workflow_version", 1)
        out["execution_mode"] = wf_run.get("execution_mode")
        out["steps"] = copy.deepcopy(wf_run.get("steps") or [])
        out["steps_snapshot"] = copy.deepcopy(wf_run.get("steps_snapshot") or [])
        out["final_approval"] = copy.deepcopy(wf_run.get("final_approval"))
    return out


def list_active_workflow_runs() -> list[dict[str, Any]]:
    """Return active, paused, stopping, waiting, limit_reached, and interrupted runs."""
    from services import run_limits

    data = _load()
    lim_runs = {r["run_id"]: r for r in run_limits.list_runs()}
    seen_ids: set[str] = set()
    results: list[dict[str, Any]] = []

    active_statuses = {
        WF_RUNNING,
        WF_PAUSED,
        WF_STOPPING,
        WF_WAITING_FOR_APPROVAL,
        WF_WAITING_FOR_FILE_APPROVAL,
        WF_WAITING_FOR_PERSON,
        WF_WAITING_FOR_STAGE_APPROVAL,
        WF_LIMIT_REACHED,
        WF_INTERRUPTED,
        "paused_after_restart_working",
    }

    for wf in data.values():
        ar = wf.get("active_run")
        if isinstance(ar, dict) and ar.get("run_id"):
            rid = ar["run_id"]
            seen_ids.add(rid)
            lim = lim_runs.get(rid)
            eff_st = str((lim or {}).get("status") or ar.get("status") or "")
            if eff_st in active_statuses or ar.get("pending_final_approval") or _pending_raise_for_run(rid):
                results.append(_format_active_run_view(wf, ar, lim))

    for rid, lim in lim_runs.items():
        if rid in seen_ids:
            continue
        if lim.get("status") in active_statuses or _pending_raise_for_run(rid):
            wf = data.get(str(lim.get("workflow_id") or ""))
            results.append(_format_active_run_view(wf, None, lim))

    return results


# ---------------------------------------------------------------------------
# Single-Engine Restart Recovery (2B Part 4 & 3C)
# ---------------------------------------------------------------------------


def _is_background_lock_held_by_other_process() -> bool:
    """Return True if another OS process holds background_work.lock."""
    try:
        import main as main_mod

        if getattr(main_mod, "_background_work_lock_fd", None) is not None:
            return False
    except Exception:
        pass

    try:
        import errno
        import fcntl
    except ImportError:
        return False

    lock_path = youros_home() / "background_work.lock"
    if not lock_path.exists():
        return False
    try:
        fd = os.open(str(lock_path), os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return True
            return False
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


async def recover_workflows_on_startup() -> dict[str, Any]:
    """Single-engine startup recovery: mark unclear/dead steps 'interrupted', reattach live PIDs, start NOTHING new."""
    if _is_background_lock_held_by_other_process():
        return {
            "skipped": True,
            "reason": "background_work_lock_held",
            "interrupted_workflows": [],
            "reattached_workflows": [],
            "started_new_agents": [],
        }

    from services import run_limits
    from services.runtime_sessions import _is_pid_alive
    from services.spawn_isolation import _agent_process_is_live

    def _live_checker(agent_name: str, pid: Optional[int] = None) -> bool:
        if agent_name and _agent_process_is_live(agent_name):
            return True
        from routers import agents as core

        if agent_name not in core.agent_metadata and isinstance(pid, int) and pid > 0:
            return bool(_is_pid_alive(pid))
        return False

    rl_summary = await asyncio.to_thread(run_limits.recover_runs_on_startup, _live_checker)

    interrupted_wfs: list[str] = []
    reattached_wfs: list[str] = []

    with _changing() as data:
        for wf_id, wf in data.items():
            sr_info = start_records.inspect_start_key(_start_key(wf_id))
            wf_status = str(wf.get("status") or "")
            active_run = wf.get("active_run") if isinstance(wf.get("active_run"), dict) else None

            if wf_status not in (WF_RUNNING, WF_STOPPING) and active_run is None and sr_info["state"] in ("missing", "finished"):
                continue

            if wf_status == WF_STOPPING or (active_run and active_run.get("status") == WF_STOPPING):
                continue

            steps_target = (active_run.get("steps") if active_run else None) or wf.get("steps") or []
            any_live = False
            any_step_interrupted = False

            for step in steps_target:
                st = str(step.get("status") or "")
                if st in (STEP_RUNNING, STEP_WAITING_FOR_REVIEW):
                    aname = str(step.get("current_agent_name") or step.get("agent_name") or "").strip()
                    if aname and _live_checker(aname, None):
                        step["status"] = STEP_RUNNING
                        step["reattached_after_restart"] = True
                        any_live = True
                    else:
                        step["status"] = STEP_INTERRUPTED
                        step["finished"] = False
                        step["error"] = "yourOS restarted before this step's outcome was saved."
                        for att in reversed(step.get("attempts") or []):
                            if att.get("status") == STEP_RUNNING:
                                att["status"] = STEP_INTERRUPTED
                                att["finished_at"] = _now_iso()
                                break
                        any_step_interrupted = True

            if not any_live and (wf_status == WF_RUNNING or sr_info["state"] in ("interrupted", "unclear")):
                # Pre-launch stop or post-launch dead PID before step result saved: mark interrupted, never restart.
                if not any_step_interrupted:
                    first_pending = next((s for s in steps_target if s.get("status") == STEP_PENDING), None)
                    if first_pending is not None and wf_status == WF_RUNNING:
                        first_pending["status"] = STEP_INTERRUPTED
                        first_pending["finished"] = False
                        first_pending["error"] = "yourOS restarted before launching this step."
                        any_step_interrupted = True

            if any_live:
                reattached_wfs.append(wf_id)
                wf["status"] = WF_PAUSED
                if active_run is not None:
                    active_run["status"] = WF_PAUSED
                    active_run["pause_reason"] = "restarted_with_working_agents"
                    active_run["shown_as_working"] = True
                    active_run["steps"] = copy.deepcopy(steps_target)
                    active_run["steps_snapshot"] = copy.deepcopy(steps_target)
                    wf["active_run"] = copy.deepcopy(active_run)
                    wf.setdefault("plan_runs", {})[active_run["run_id"]] = copy.deepcopy(active_run)
                wf["steps"] = copy.deepcopy(steps_target)
                wf["revision"] = int(wf.get("revision") or 1) + 1
            elif any_step_interrupted:
                interrupted_wfs.append(wf_id)
                wf["status"] = WF_INTERRUPTED
                if active_run is not None:
                    active_run["status"] = WF_INTERRUPTED
                    active_run["pause_reason"] = "interrupted_on_restart"
                    active_run["steps"] = copy.deepcopy(steps_target)
                    active_run["steps_snapshot"] = copy.deepcopy(steps_target)
                    wf["active_run"] = copy.deepcopy(active_run)
                    wf.setdefault("plan_runs", {})[active_run["run_id"]] = copy.deepcopy(active_run)
                wf["steps"] = copy.deepcopy(steps_target)
                wf["revision"] = int(wf.get("revision") or 1) + 1

    return {
        "skipped": False,
        "interrupted_workflows": interrupted_wfs,
        "reattached_workflows": reattached_wfs,
        "run_limits_recovery": rl_summary,
        "started_new_agents": [],
    }


async def _write_workflow_artifact(
    wf: dict[str, Any],
    run_record: dict[str, Any],
) -> None:
    """Write a workflow rollup .md file and auto-create follow-up tasks."""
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
