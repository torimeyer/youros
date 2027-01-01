"""Ready-made workflow templates and strict validation for Plans.

Kept separate from ``services.automation_templates`` so the legacy list of ten
built-in automations never changes. Every plan workflow runs one stage at a
time by default and distinguishes file-editing, task-creating, verification,
review, and human-approval rules per stage.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Optional

from services.workflows import WorkflowPlanError, check_steps

EXECUTION_MODE_ONE_STAGE_AT_A_TIME = "one_stage_at_a_time"

ALLOWED_EXECUTION_MODES: frozenset[str] = frozenset({
    EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
})

ALLOWED_STEP_ROLES: frozenset[str] = frozenset({
    "researcher",
    "planner",
    "implementer",
    "tester",
    "reviewer",
    "auditor",
    "triage",
    "approver",
})

ALLOWED_CHECK_TYPES: frozenset[str] = frozenset({
    "none",
    "implementation",
    "test_pass",
    "failing_reproduction",
    "root_cause_identified",
    "regression_test_pass",
    "scope_approved",
    "verification_pass",
    "independent_review",
    "blind_peer_review",
    "findings_triage",
    "verified_repair",
    "sources_cited",
    "claims_verified",
    "document_delivered",
    "audit_complete",
    "human_approval",
})

ALLOWED_APPROVAL_KINDS: frozenset[str] = frozenset({
    "plan",
    "sensitive_action",
    "final_result",
})

ALLOWED_WORKFLOW_FIELDS: frozenset[str] = frozenset({
    "id",
    "name",
    "description",
    "icon",
    "version",
    "release_phase",
    "execution_mode",
    "requires_human_approval",
    "outcome_summary",
    "base_template_id",
    "max_rounds",
    "on_max_rounds_reached",
    "blind_parallel_reviews",
    "deploys",
    "custom_instructions",
    "required_project_inputs",
    "project_inputs",
    "steps",
})

ALLOWED_STEP_FIELDS: frozenset[str] = frozenset({
    "id",
    "name",
    "agent_name",
    "prompt",
    "template_prompt",
    "role",
    "check_type",
    "depends_on",
    "model",
    "provider",
    "budget",
    "status",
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
})

_NON_ENGINEERING_TEMPLATE_IDS: frozenset[str] = frozenset({
    "product-launch",
    "research-decision",
})

_NON_ENGINEERING_KINDS: frozenset[str] = frozenset({
    "document",
    "artifact",
    "marketing",
    "launch",
    "writing",
    "notes",
    "non_engineering",
    "non-engineering",
    "ops",
    "content",
})

_EXISTING_SPEC_STATUSES: frozenset[str] = frozenset({
    "ready",
    "spec",
    "in-progress",
    "in_progress",
    "building",
    "done",
    "shipped",
    "complete",
    "completed",
    "archived",
})


class PlanWorkflowValidationError(WorkflowPlanError):
    """Raised when a plan workflow payload breaks schema, DAG, or approval rules."""


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return cleaned or "stage"


_CANONICAL_PLAN_WORKFLOW_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "quick_change",
        "name": "Quick change",
        "description": "Make a focused change, run tests to prove it works, and pass independent review.",
        "outcome_summary": "Change made, test passes, review accepts it.",
        "icon": "bolt",
        "version": 1,
        "release_phase": 2,
        "execution_mode": EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
        "requires_human_approval": False,
        "deploys": False,
        "steps": [
            {
                "id": "implement",
                "name": "Implement",
                "agent_name": "quick-change-implement",
                "prompt": "Make the agreed focused change within the approved file list.",
                "role": "implementer",
                "check_type": "implementation",
                "depends_on": [],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": True,
                "creates_task": True,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "test",
                "name": "Test",
                "agent_name": "quick-change-test",
                "prompt": "Add or update focused tests for the change and verify every test passes.",
                "role": "tester",
                "check_type": "test_pass",
                "depends_on": ["implement"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": True,
                "creates_task": True,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "review",
                "name": "Review",
                "agent_name": "quick-change-review",
                "prompt": "Inspect the finished diff and test output independently against the plan.",
                "role": "reviewer",
                "check_type": "independent_review",
                "depends_on": ["test"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
            },
        ],
    },
    {
        "id": "fix_a_bug",
        "name": "Fix a bug",
        "description": "Reproduce the failure, find the root cause, fix it, pass a regression test, and review.",
        "outcome_summary": "A test that failed before now passes, and review accepts it.",
        "icon": "bug_report",
        "version": 1,
        "release_phase": 2,
        "execution_mode": EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
        "requires_human_approval": False,
        "deploys": False,
        "steps": [
            {
                "id": "reproduce",
                "name": "Reproduce",
                "agent_name": "fix-a-bug-reproduce",
                "prompt": "Trigger the reported failure reliably and record exact reproduction evidence.",
                "role": "researcher",
                "check_type": "failing_reproduction",
                "depends_on": [],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "diagnose",
                "name": "Diagnose",
                "agent_name": "fix-a-bug-diagnose",
                "prompt": "Trace the failure to its root cause and inspect related call sites.",
                "role": "researcher",
                "check_type": "root_cause_identified",
                "depends_on": ["reproduce"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "fix",
                "name": "Fix",
                "agent_name": "fix-a-bug-fix",
                "prompt": "Apply the minimal root-cause fix within the approved files without workarounds.",
                "role": "implementer",
                "check_type": "implementation",
                "depends_on": ["diagnose"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": True,
                "creates_task": True,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "regression_test",
                "name": "Regression test",
                "agent_name": "fix-a-bug-regression-test",
                "prompt": "Add a regression test that failed before the fix and confirm the suite passes now.",
                "role": "tester",
                "check_type": "regression_test_pass",
                "depends_on": ["fix"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": True,
                "creates_task": True,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "review",
                "name": "Review",
                "agent_name": "fix-a-bug-review",
                "prompt": "Review the root-cause explanation, fix, and regression test independently.",
                "role": "reviewer",
                "check_type": "independent_review",
                "depends_on": ["regression_test"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
            },
        ],
    },
    {
        "id": "feature_development",
        "name": "Feature development",
        "description": "Research the codebase, confirm scope, implement, verify checks, and pass independent review.",
        "outcome_summary": "Approved scope, passing checks, independent review.",
        "icon": "construction",
        "version": 1,
        "release_phase": 2,
        "execution_mode": EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
        "requires_human_approval": True,
        "deploys": False,
        "steps": [
            {
                "id": "research",
                "name": "Research",
                "agent_name": "feature-development-research",
                "prompt": "Inspect existing files, helpers, call sites, and tests affected by this plan.",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "plan",
                "name": "Plan",
                "agent_name": "feature-development-plan",
                "prompt": "Present the concrete implementation scope, touched files, and test plan for approval.",
                "role": "planner",
                "check_type": "scope_approved",
                "depends_on": ["research"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": True,
                "approval_kind": "plan",
            },
            {
                "id": "implement",
                "name": "Implement",
                "agent_name": "feature-development-implement",
                "prompt": "Implement the approved scope inside the declared files and add unit tests.",
                "role": "implementer",
                "check_type": "implementation",
                "depends_on": ["plan"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": True,
                "creates_task": True,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "verify",
                "name": "Verify",
                "agent_name": "feature-development-verify",
                "prompt": "Run the required test and build checks against the latest changes and confirm they pass.",
                "role": "tester",
                "check_type": "verification_pass",
                "depends_on": ["implement"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": True,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "review",
                "name": "Review",
                "agent_name": "feature-development-review",
                "prompt": "Perform an independent review of the verified changes against every plan requirement.",
                "role": "reviewer",
                "check_type": "independent_review",
                "depends_on": ["verify"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
            },
        ],
    },
    {
        "id": "research",
        "name": "Research",
        "description": "Investigate a question, compare realistic options, validate claims, and deliver a recommendation.",
        "outcome_summary": "Sources listed, claims checked, document delivered.",
        "icon": "science",
        "version": 1,
        "release_phase": 2,
        "execution_mode": EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
        "requires_human_approval": False,
        "deploys": False,
        "steps": [
            {
                "id": "investigate",
                "name": "Investigate",
                "agent_name": "research-investigate",
                "prompt": "Gather primary evidence and list exact files, docs, and sources inspected.",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "compare",
                "name": "Compare",
                "agent_name": "research-compare",
                "prompt": "Compare candidate options and tradeoffs against the same practical criteria.",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": ["investigate"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "validate",
                "name": "Validate",
                "agent_name": "research-validate",
                "prompt": "Cross-check technical claims, assumptions, and failure modes against live evidence.",
                "role": "researcher",
                "check_type": "claims_verified",
                "depends_on": ["compare"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "recommend",
                "name": "Recommend",
                "agent_name": "research-recommend",
                "prompt": "Summarize the clear recommended choice, risks, and concrete next step in plain language.",
                "role": "researcher",
                "check_type": "document_delivered",
                "depends_on": ["validate"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    },
    {
        "id": "release_readiness",
        "name": "Release readiness",
        "description": "Audit release health, run tests, verify checks, and wait for human approval. Nothing is deployed.",
        "outcome_summary": "Checks pass and a person approves. Nothing is deployed.",
        "icon": "verified",
        "version": 1,
        "release_phase": 2,
        "execution_mode": EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
        "requires_human_approval": True,
        "deploys": False,
        "steps": [
            {
                "id": "audit",
                "name": "Audit",
                "agent_name": "release-readiness-audit",
                "prompt": "Audit open risks, uncommitted changes, migrations, and configuration readiness.",
                "role": "auditor",
                "check_type": "audit_complete",
                "depends_on": [],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "test",
                "name": "Test",
                "agent_name": "release-readiness-test",
                "prompt": "Run the automated test suites for the release candidate and report exact results.",
                "role": "tester",
                "check_type": "test_pass",
                "depends_on": ["audit"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": True,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "verify",
                "name": "Verify",
                "agent_name": "release-readiness-verify",
                "prompt": "Verify build cleanliness, acceptance criteria, and rollback readiness without deploying.",
                "role": "tester",
                "check_type": "verification_pass",
                "depends_on": ["test"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": True,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "approve",
                "name": "Approve",
                "agent_name": "release-readiness-approve",
                "prompt": "Present the verified release summary for a person to approve. Nothing is deployed.",
                "role": "approver",
                "check_type": "human_approval",
                "depends_on": ["verify"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": True,
                "approval_kind": "final_result",
            },
        ],
    },
    {
        "id": "friends_review",
        "name": "Friends review",
        "description": (
            "Two AIs review the same saved version separately in blind parallel steps, "
            "sort findings against the code, and repair confirmed problems for up to three rounds."
        ),
        "outcome_summary": (
            "Two blind independent reviews sorted against the code and confirmed problems repaired, "
            "stopping after three rounds to ask you if anything blocking remains."
        ),
        "icon": "diversity_3",
        "version": 1,
        "release_phase": 3,
        "execution_mode": EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
        "requires_human_approval": False,
        "blind_parallel_reviews": True,
        "max_rounds": 3,
        "on_max_rounds_reached": "ask_human",
        "deploys": False,
        "steps": [
            {
                "id": "review_a",
                "name": "First blind review",
                "agent_name": "friends-review-reviewer-a",
                "prompt": (
                    "Review the saved version independently in read-only mode without seeing "
                    "any other reviewer's findings."
                ),
                "role": "reviewer",
                "check_type": "blind_peer_review",
                "depends_on": [],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
                "blind_review": True,
                "peer_step_ids": ["review_b"],
                "distinct_provider_group": "blind_reviewers",
            },
            {
                "id": "review_b",
                "name": "Second blind review",
                "agent_name": "friends-review-reviewer-b",
                "prompt": (
                    "Review the exact same saved version separately in read-only mode without seeing "
                    "any other reviewer's findings."
                ),
                "role": "reviewer",
                "check_type": "blind_peer_review",
                "depends_on": [],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
                "blind_review": True,
                "peer_step_ids": ["review_a"],
                "distinct_provider_group": "blind_reviewers",
            },
            {
                "id": "sort_findings",
                "name": "Sort findings",
                "agent_name": "friends-review-sort-findings",
                "prompt": (
                    "Check every finding from both blind reviews against the live code and classify each "
                    "as confirmed problem, not proven, preference, or rejected with reason."
                ),
                "role": "triage",
                "check_type": "findings_triage",
                "depends_on": ["review_a", "review_b"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": False,
                "creates_task": False,
                "requires_verification": True,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "repair_confirmed",
                "name": "Repair confirmed problems",
                "agent_name": "friends-review-repair-confirmed",
                "prompt": (
                    "Repair every confirmed blocking problem within the approved files and rerun checks. "
                    "Stop after three rounds and ask the person if blocking findings remain."
                ),
                "role": "implementer",
                "check_type": "verified_repair",
                "depends_on": ["sort_findings"],
                "model": "sonnet",
                "budget": 2.0,
                "edits_files": True,
                "creates_task": True,
                "requires_verification": True,
                "requires_review": True,
                "requires_human_approval": False,
            },
        ],
    },
)


def list_plan_workflow_templates(
    *,
    include_friends_review: bool = True,
    max_release_phase: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Return fresh deep-copied plan workflow templates matching the requested release filter."""
    results: list[dict[str, Any]] = []
    for tpl in _CANONICAL_PLAN_WORKFLOW_TEMPLATES:
        if not include_friends_review and tpl["id"] == "friends_review":
            continue
        if max_release_phase is not None and int(tpl.get("release_phase", 2)) > max_release_phase:
            continue
        results.append(copy.deepcopy(tpl))
    return results


def get_plan_workflow_template(
    template_id: str,
    *,
    include_friends_review: bool = True,
) -> Optional[dict[str, Any]]:
    """Return a fresh deep copy of a ready-made plan workflow by ID, or None if not found."""
    wanted = (template_id or "").strip()
    if not wanted:
        return None
    for tpl in _CANONICAL_PLAN_WORKFLOW_TEMPLATES:
        if tpl["id"] == wanted:
            if not include_friends_review and tpl["id"] == "friends_review":
                return None
            return copy.deepcopy(tpl)
    return None


def _compute_ancestors(steps: list[dict[str, Any]]) -> dict[str, set[str]]:
    """Compute transitive dependency ancestors for every step in a validated DAG."""
    direct = {s["id"]: set(s.get("depends_on") or []) for s in steps}
    ancestors: dict[str, set[str]] = {}

    def _resolve(step_id: str) -> set[str]:
        if step_id in ancestors:
            return ancestors[step_id]
        acc: set[str] = set()
        for parent in direct.get(step_id, ()):
            acc.add(parent)
            acc.update(_resolve(parent))
        ancestors[step_id] = acc
        return acc

    for sid in direct:
        _resolve(sid)
    return ancestors


def _resolve_base_template(
    payload: dict[str, Any],
    base_template: Optional[dict[str, Any] | str],
) -> Optional[dict[str, Any]]:
    if isinstance(base_template, dict):
        return copy.deepcopy(base_template)
    if isinstance(base_template, str):
        found = get_plan_workflow_template(base_template)
        if found is None:
            raise PlanWorkflowValidationError(
                f"Unknown base workflow template: {base_template!r}."
            )
        return found
    if base_template is not None:
        raise PlanWorkflowValidationError("base_template must be a workflow dict, template ID, or None.")

    base_id = payload.get("base_template_id")
    if isinstance(base_id, str) and base_id.strip():
        return get_plan_workflow_template(base_id.strip())
    return None


def validate_plan_workflow_payload(
    payload: dict[str, Any],
    base_template: Optional[dict[str, Any] | str] = None,
) -> dict[str, Any]:
    """Strictly validate a plan workflow payload and enforce base human-approval gates.

    Refuses unknown top-level or step fields, unknown roles or check types,
    invalid execution modes, impossible dependency graphs (via Foundation's
    ``check_steps``), non-parallel blind review dependencies, and any custom
    edit that removes or routes around a required human approval gate from
    ``base_template``.
    """
    if not isinstance(payload, dict):
        raise PlanWorkflowValidationError("Workflow payload must be an object.")

    unknown_top = sorted(set(payload.keys()) - ALLOWED_WORKFLOW_FIELDS)
    if unknown_top:
        raise PlanWorkflowValidationError(
            f"Unknown workflow field(s): {', '.join(unknown_top)}."
        )

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise PlanWorkflowValidationError("Workflow name must be a non-empty string.")

    version = payload.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise PlanWorkflowValidationError("Workflow version must be a positive integer.")

    execution_mode = payload.get("execution_mode", EXECUTION_MODE_ONE_STAGE_AT_A_TIME)
    if execution_mode not in ALLOWED_EXECUTION_MODES:
        raise PlanWorkflowValidationError(
            f"Invalid execution_mode {execution_mode!r}. Expected {EXECUTION_MODE_ONE_STAGE_AT_A_TIME!r}."
        )

    release_phase = payload.get("release_phase")
    if release_phase is not None and (
        isinstance(release_phase, bool) or release_phase not in (2, 3)
    ):
        raise PlanWorkflowValidationError("release_phase must be 2 or 3 when provided.")

    max_rounds = payload.get("max_rounds")
    if max_rounds is not None and (
        isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1
    ):
        raise PlanWorkflowValidationError("max_rounds must be a positive integer when provided.")

    deploys = payload.get("deploys", False)
    if not isinstance(deploys, bool) or deploys is True:
        raise PlanWorkflowValidationError("Plan workflows cannot deploy automatically.")

    if "requires_human_approval" in payload and not isinstance(
        payload["requires_human_approval"], bool
    ):
        raise PlanWorkflowValidationError("requires_human_approval must be a boolean.")

    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list):
        raise PlanWorkflowValidationError("Workflow steps must be a list.")

    normalised_steps: list[dict[str, Any]] = []
    for index, raw_step in enumerate(raw_steps):
        if not isinstance(raw_step, dict):
            raise PlanWorkflowValidationError(f"Step {index + 1} must be an object.")

        unknown_step = sorted(set(raw_step.keys()) - ALLOWED_STEP_FIELDS)
        if unknown_step:
            raise PlanWorkflowValidationError(
                f"Unknown step field(s) on step {index + 1}: {', '.join(unknown_step)}."
            )

        step_id = raw_step.get("id")
        if not isinstance(step_id, str) or not step_id.strip():
            raise PlanWorkflowValidationError(f"Step {index + 1} must have a non-empty string id.")
        step_id = step_id.strip()

        step_name = raw_step.get("name") or raw_step.get("agent_name")
        if not isinstance(step_name, str) or not step_name.strip():
            raise PlanWorkflowValidationError(f"Step '{step_id}' must have a non-empty name.")
        step_name = step_name.strip()

        agent_name = raw_step.get("agent_name")
        if agent_name is None or (isinstance(agent_name, str) and not agent_name.strip()):
            agent_name = _slugify(f"{name}-{step_id}")
        elif not isinstance(agent_name, str):
            raise PlanWorkflowValidationError(f"Step '{step_id}' agent_name must be a string.")
        else:
            agent_name = agent_name.strip()

        prompt = raw_step.get("prompt", "")
        if not isinstance(prompt, str):
            raise PlanWorkflowValidationError(f"Step '{step_id}' prompt must be a string.")

        role = raw_step.get("role")
        if not isinstance(role, str) or role not in ALLOWED_STEP_ROLES:
            raise PlanWorkflowValidationError(
                f"Unknown role {role!r} on step '{step_id}'."
            )

        check_type = raw_step.get("check_type")
        if not isinstance(check_type, str) or check_type not in ALLOWED_CHECK_TYPES:
            raise PlanWorkflowValidationError(
                f"Unknown check_type {check_type!r} on step '{step_id}'."
            )

        depends_on = raw_step.get("depends_on", [])
        if not isinstance(depends_on, list) or not all(
            isinstance(dep, str) and dep.strip() for dep in depends_on
        ):
            raise PlanWorkflowValidationError(
                f"Step '{step_id}' depends_on must be a list of non-empty step IDs."
            )

        bool_flags: dict[str, bool] = {}
        for flag in (
            "edits_files",
            "creates_task",
            "requires_verification",
            "requires_review",
            "requires_human_approval",
        ):
            val = raw_step.get(flag, False)
            if not isinstance(val, bool):
                raise PlanWorkflowValidationError(
                    f"Step '{step_id}' field '{flag}' must be a boolean."
                )
            bool_flags[flag] = val

        approval_kind = raw_step.get("approval_kind")
        if approval_kind is not None:
            if not isinstance(approval_kind, str) or approval_kind not in ALLOWED_APPROVAL_KINDS:
                raise PlanWorkflowValidationError(
                    f"Unknown approval_kind {approval_kind!r} on step '{step_id}'."
                )

        blind_review = raw_step.get("blind_review", False)
        if not isinstance(blind_review, bool):
            raise PlanWorkflowValidationError(f"Step '{step_id}' blind_review must be a boolean.")

        peer_step_ids = raw_step.get("peer_step_ids", [])
        if not isinstance(peer_step_ids, list) or not all(
            isinstance(p, str) and p.strip() for p in peer_step_ids
        ):
            raise PlanWorkflowValidationError(
                f"Step '{step_id}' peer_step_ids must be a list of step IDs."
            )

        budget = raw_step.get("budget", 2.0)
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or float(budget) < 0:
            raise PlanWorkflowValidationError(f"Step '{step_id}' budget must be a non-negative number.")

        clean_step: dict[str, Any] = {
            **copy.deepcopy(raw_step),
            "id": step_id,
            "name": step_name,
            "agent_name": agent_name,
            "prompt": prompt,
            "role": role,
            "check_type": check_type,
            "depends_on": [dep.strip() for dep in depends_on],
            "model": str(raw_step.get("model") or "sonnet"),
            "budget": float(budget),
            **bool_flags,
        }
        if blind_review:
            clean_step["blind_review"] = True
            clean_step["peer_step_ids"] = [p.strip() for p in peer_step_ids]
        normalised_steps.append(clean_step)

    try:
        check_steps(normalised_steps)
    except WorkflowPlanError as exc:
        raise PlanWorkflowValidationError(str(exc)) from exc

    ancestors = _compute_ancestors(normalised_steps)
    by_id = {s["id"]: s for s in normalised_steps}

    # Enforce blind parallel review independence so neither reviewer sees the other's output first.
    blind_ids = [s["id"] for s in normalised_steps if s.get("blind_review") is True]
    for sid in blind_ids:
        step = by_id[sid]
        peers = set(step.get("peer_step_ids") or []) | (set(blind_ids) - {sid})
        for peer_id in peers:
            if peer_id not in by_id:
                raise PlanWorkflowValidationError(
                    f"Step '{sid}' is a blind review step and references missing peer step '{peer_id}'."
                )
            if peer_id in ancestors[sid] or sid in ancestors[peer_id]:
                raise PlanWorkflowValidationError(
                    f"Steps '{sid}' and '{peer_id}' are blind review steps and must run in parallel without depending on each other."
                )

    resolved_base = _resolve_base_template(payload, base_template)
    if resolved_base is not None:
        _enforce_base_human_approvals(
            payload=payload,
            normalised_steps=normalised_steps,
            by_id=by_id,
            ancestors=ancestors,
            base_template=resolved_base,
        )

    for s in normalised_steps:
        if s.get("approval_kind") is not None and not s.get("requires_human_approval"):
            raise PlanWorkflowValidationError(
                f"Step '{s['id']}' sets an approval kind without requiring human approval."
            )

    any_step_approval = any(s["requires_human_approval"] for s in normalised_steps)
    if "requires_human_approval" in payload and payload["requires_human_approval"] is False and any_step_approval:
        raise PlanWorkflowValidationError(
            "Workflow cannot set requires_human_approval=False when a stage requires human approval."
        )

    validated: dict[str, Any] = {
        **copy.deepcopy(payload),
        "name": name.strip(),
        "version": version,
        "execution_mode": execution_mode,
        "requires_human_approval": bool(payload.get("requires_human_approval", False) or any_step_approval),
        "deploys": False,
        "steps": normalised_steps,
    }
    return validated


def _enforce_base_human_approvals(
    *,
    payload: dict[str, Any],
    normalised_steps: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    ancestors: dict[str, set[str]],
    base_template: dict[str, Any],
) -> None:
    """Refuse any custom edit that deletes, disables, downgrades, or bypasses a base human approval."""
    base_steps = base_template.get("steps") or []
    base_approval_steps = [s for s in base_steps if s.get("requires_human_approval") is True]
    base_requires_approval = bool(base_template.get("requires_human_approval")) or bool(base_approval_steps)

    if base_requires_approval and payload.get("requires_human_approval") is False:
        raise PlanWorkflowValidationError(
            "Custom workflow cannot remove required human approval from its base workflow."
        )

    if not base_approval_steps:
        return

    base_ancestors = _compute_ancestors(base_steps)

    for bstep in base_approval_steps:
        bid = bstep["id"]
        if bid not in by_id:
            raise PlanWorkflowValidationError(
                f"Custom workflow cannot remove required human approval step '{bid}'."
            )
        cstep = by_id[bid]
        if cstep.get("requires_human_approval") is not True:
            raise PlanWorkflowValidationError(
                f"Custom workflow cannot remove required human approval on step '{bid}'."
            )
        base_kind = bstep.get("approval_kind")
        if base_kind and cstep.get("approval_kind") != base_kind:
            raise PlanWorkflowValidationError(
                f"Custom workflow cannot change required human approval kind on step '{bid}'."
            )

        # Every base step that waited for this approval must still wait for it.
        for other_base in base_steps:
            oid = other_base["id"]
            if oid in by_id and bid in base_ancestors.get(oid, set()):
                if bid not in ancestors[oid]:
                    raise PlanWorkflowValidationError(
                        f"Step '{oid}' cannot bypass required human approval step '{bid}'."
                    )

        # Every base check that preceded this approval must still precede it.
        for upstream_id in base_ancestors.get(bid, set()):
            if upstream_id in by_id and upstream_id not in ancestors[bid]:
                raise PlanWorkflowValidationError(
                    f"Required human approval step '{bid}' must still wait for '{upstream_id}'."
                )

        # A plan approval must gate every file-editing step, including newly added ones.
        if base_kind == "plan":
            for s in normalised_steps:
                if s["id"] != bid and s.get("edits_files") is True and bid not in ancestors[s["id"]]:
                    raise PlanWorkflowValidationError(
                        f"File-editing step '{s['id']}' must wait for required plan approval step '{bid}'."
                    )

        # A final-result approval must remain after all verification, review, and file-editing steps.
        if base_kind == "final_result":
            for s in normalised_steps:
                if s["id"] == bid:
                    continue
                if (
                    s.get("edits_files")
                    or s.get("requires_verification")
                    or s.get("requires_review")
                ) and s["id"] not in ancestors[bid]:
                    raise PlanWorkflowValidationError(
                        f"Final human approval step '{bid}' must wait for '{s['id']}'."
                    )


def suggest_workflow_for_spec(spec_dict: Optional[dict[str, Any]]) -> Optional[str]:
    """Suggest ``'feature_development'`` for new engineering plans without starting anything.

    Returns ``None`` for existing saved plans with no workflow chosen (so Build
    behaves just as it does today), for non-engineering plans, and for plans
    where a workflow was already chosen or explicitly removed.
    """
    if not isinstance(spec_dict, dict) or not spec_dict:
        return None

    if spec_dict.get("workflow_removed") is True:
        return None

    existing_choice = spec_dict.get("workflow_id") or spec_dict.get("workflow")
    if isinstance(existing_choice, str) and existing_choice.strip():
        return None

    # Explicit new vs existing flags win when provided.
    if spec_dict.get("is_new") is False or spec_dict.get("existing") is True:
        return None

    is_explicitly_new = bool(
        spec_dict.get("is_new") is True or spec_dict.get("new_plan") is True
    )
    if not is_explicitly_new:
        status = str(spec_dict.get("status") or "").strip().lower()
        has_persistence_markers = bool(
            spec_dict.get("spec_id")
            or spec_dict.get("path")
            or spec_dict.get("created_at")
            or spec_dict.get("promoted_at")
            or spec_dict.get("updated_at")
            or spec_dict.get("spec_revision")
            or spec_dict.get("task_ids")
            or spec_dict.get("receipt_count")
            or spec_dict.get("delivery_state")
            or status in _EXISTING_SPEC_STATUSES
        )
        if has_persistence_markers:
            return None

    # Exclude document/artifact and non-engineering plans.
    artifact_template = spec_dict.get("artifact_template")
    if isinstance(artifact_template, str) and artifact_template.strip():
        return None

    template_id = (
        str(spec_dict.get("template_id") or spec_dict.get("template") or "")
        .strip()
        .lower()
    )
    if template_id in _NON_ENGINEERING_TEMPLATE_IDS:
        return None

    for kind_field in ("kind", "plan_kind", "plan_type", "category"):
        raw_kind = str(spec_dict.get(kind_field) or "").strip().lower()
        if raw_kind in _NON_ENGINEERING_KINDS:
            return None

    return "feature_development"
