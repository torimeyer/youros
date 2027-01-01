"""Tests for ready-made plan workflow templates and cross-project workflow portability."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.automation_templates import BUILTIN_AUTOMATION_TEMPLATES, list_templates
from services.plan_workflow_templates import (
    ALLOWED_CHECK_TYPES,
    ALLOWED_STEP_ROLES,
    PlanWorkflowValidationError,
    get_plan_workflow_template,
    list_plan_workflow_templates,
    suggest_workflow_for_spec,
    validate_plan_workflow_payload,
)
from services.workflow_portability import (
    REQUIRED_PROJECT_INPUTS,
    SensitiveWorkflowDataError,
    export_reusable_workflow,
    instantiate_reusable_workflow_for_project,
    scan_custom_instructions_for_sensitive_data,
)
from services.workflows import WorkflowPlanError, check_steps, create_workflow, run_workflow


# ---------------------------------------------------------------------------
# 1. Separation from legacy automations and ready-made catalog checks
# ---------------------------------------------------------------------------


def test_legacy_automation_templates_stay_at_ten() -> None:
    """Plan workflows live apart so the legacy automations list stays at 10."""
    assert len(BUILTIN_AUTOMATION_TEMPLATES) == 10
    assert len(list_templates()) == 10
    legacy_ids = {t["id"] for t in list_templates()}
    plan_ids = {t["id"] for t in list_plan_workflow_templates()}
    assert legacy_ids.isdisjoint(plan_ids)


def test_all_ready_made_workflows_load_and_pass_foundation_checks() -> None:
    """All 5 Release 2 workflows plus Friends review load and pass DAG and schema checks."""
    all_templates = list_plan_workflow_templates()
    assert [t["id"] for t in all_templates] == [
        "quick_change",
        "fix_a_bug",
        "feature_development",
        "research",
        "release_readiness",
        "friends_review",
    ]

    r2_only = list_plan_workflow_templates(include_friends_review=False)
    assert [t["id"] for t in r2_only] == [
        "quick_change",
        "fix_a_bug",
        "feature_development",
        "research",
        "release_readiness",
    ]
    assert [t["id"] for t in list_plan_workflow_templates(max_release_phase=2)] == [
        "quick_change",
        "fix_a_bug",
        "feature_development",
        "research",
        "release_readiness",
    ]

    for tpl in all_templates:
        assert tpl["version"] == 1
        assert tpl["execution_mode"] == "one_stage_at_a_time"
        assert isinstance(tpl["requires_human_approval"], bool)
        assert "\u2014" not in json.dumps(tpl, ensure_ascii=False)

        # Every template must pass Foundation's step graph check and strict payload validation.
        check_steps(tpl["steps"])
        validated = validate_plan_workflow_payload(tpl)
        assert validated["id"] == tpl["id"]

        for step in tpl["steps"]:
            assert step["role"] in ALLOWED_STEP_ROLES
            assert step["check_type"] in ALLOWED_CHECK_TYPES
            for flag in (
                "edits_files",
                "creates_task",
                "requires_verification",
                "requires_review",
                "requires_human_approval",
            ):
                assert isinstance(step[flag], bool), f"{tpl['id']}.{step['id']} missing bool {flag}"


def test_ready_made_stage_orders_and_task_creation_rules() -> None:
    """Each workflow defines the exact stage order, dependencies, and task rules."""
    quick = get_plan_workflow_template("quick_change")
    assert quick is not None
    assert quick["name"] == "Quick change"
    assert [s["name"] for s in quick["steps"]] == ["Implement", "Test", "Review"]
    assert [s["creates_task"] for s in quick["steps"]] == [True, True, False]
    assert [s["edits_files"] for s in quick["steps"]] == [True, True, False]
    assert quick["steps"][2]["requires_review"] is True

    bug = get_plan_workflow_template("fix_a_bug")
    assert bug is not None
    assert bug["name"] == "Fix a bug"
    assert [s["name"] for s in bug["steps"]] == [
        "Reproduce",
        "Diagnose",
        "Fix",
        "Regression test",
        "Review",
    ]
    assert [s["creates_task"] for s in bug["steps"]] == [False, False, True, True, False]
    assert bug["steps"][2]["edits_files"] is True
    assert bug["steps"][3]["requires_verification"] is True
    assert bug["steps"][4]["requires_review"] is True

    feat = get_plan_workflow_template("feature_development")
    assert feat is not None
    assert feat["name"] == "Feature development"
    assert [s["name"] for s in feat["steps"]] == [
        "Research",
        "Plan",
        "Implement",
        "Verify",
        "Review",
    ]
    assert [s["creates_task"] for s in feat["steps"]] == [False, False, True, True, False]
    assert feat["steps"][1]["requires_human_approval"] is True
    assert feat["steps"][1]["approval_kind"] == "plan"

    res = get_plan_workflow_template("research")
    assert res is not None
    assert res["name"] == "Research"
    assert [s["name"] for s in res["steps"]] == [
        "Investigate",
        "Compare",
        "Validate",
        "Recommend",
    ]
    assert all(s["edits_files"] is False for s in res["steps"])
    assert all(s["creates_task"] is False for s in res["steps"])

    rel = get_plan_workflow_template("release_readiness")
    assert rel is not None
    assert rel["name"] == "Release readiness"
    assert [s["name"] for s in rel["steps"]] == ["Audit", "Test", "Verify", "Approve"]
    assert [s["creates_task"] for s in rel["steps"]] == [False, True, True, False]
    assert rel["requires_human_approval"] is True
    assert rel["deploys"] is False
    assert rel["steps"][3]["requires_human_approval"] is True
    assert rel["steps"][3]["approval_kind"] == "final_result"
    assert "deploy" in rel["description"].lower()


def test_friends_review_uses_blind_parallel_reviewers_and_three_round_cap() -> None:
    """Friends review runs two blind parallel reviews before sorting and repairing (max 3 rounds)."""
    friends = get_plan_workflow_template("friends_review")
    assert friends is not None
    assert friends["name"] == "Friends review"
    assert friends["release_phase"] == 3
    assert friends["max_rounds"] == 3
    assert friends["on_max_rounds_reached"] == "ask_human"
    assert friends["blind_parallel_reviews"] is True

    by_id = {s["id"]: s for s in friends["steps"]}
    assert {"review_a", "review_b", "sort_findings", "repair_confirmed"} == set(by_id)

    # Neither reviewer depends on the other, and both run blind with no task or file edits.
    for rid, peer in (("review_a", "review_b"), ("review_b", "review_a")):
        step = by_id[rid]
        assert step["depends_on"] == []
        assert step["blind_review"] is True
        assert peer in step["peer_step_ids"]
        assert step["edits_files"] is False
        assert step["creates_task"] is False
        assert step["requires_review"] is True

    assert set(by_id["sort_findings"]["depends_on"]) == {"review_a", "review_b"}
    assert by_id["sort_findings"]["edits_files"] is False
    assert by_id["sort_findings"]["creates_task"] is False

    assert by_id["repair_confirmed"]["depends_on"] == ["sort_findings"]
    assert by_id["repair_confirmed"]["edits_files"] is True
    assert by_id["repair_confirmed"]["creates_task"] is True

    assert get_plan_workflow_template("friends_review", include_friends_review=False) is None


def test_templates_return_clean_immutable_copies() -> None:
    """Mutating a returned workflow dict or step list never alters built-in definitions."""
    first = get_plan_workflow_template("quick_change")
    assert first is not None
    first["name"] = "Tampered"
    first["steps"][0]["prompt"] = "Tampered prompt"
    first["steps"][0]["depends_on"].append("review")
    first["steps"].clear()

    second = get_plan_workflow_template("quick_change")
    assert second is not None
    assert second["name"] == "Quick change"
    assert len(second["steps"]) == 3
    assert second["steps"][0]["depends_on"] == []
    assert second["steps"][0]["prompt"] != "Tampered prompt"


# ---------------------------------------------------------------------------
# 2. Strict payload validation and human approval preservation
# ---------------------------------------------------------------------------


def test_validator_refuses_unknown_fields_roles_and_check_types() -> None:
    base = get_plan_workflow_template("quick_change")
    assert base is not None

    with_extra_top = {**base, "surprise_field": True}
    with pytest.raises(PlanWorkflowValidationError, match="surprise_field"):
        validate_plan_workflow_payload(with_extra_top)

    bad_step_field = get_plan_workflow_template("quick_change")
    assert bad_step_field is not None
    bad_step_field["steps"][0]["unexpected_step_key"] = "nope"
    with pytest.raises(PlanWorkflowValidationError, match="unexpected_step_key"):
        validate_plan_workflow_payload(bad_step_field)

    bad_role = get_plan_workflow_template("quick_change")
    assert bad_role is not None
    bad_role["steps"][0]["role"] = "wizard"
    with pytest.raises(PlanWorkflowValidationError, match="wizard"):
        validate_plan_workflow_payload(bad_role)

    bad_check = get_plan_workflow_template("quick_change")
    assert bad_check is not None
    bad_check["steps"][1]["check_type"] = "vibes_only"
    with pytest.raises(PlanWorkflowValidationError, match="vibes_only"):
        validate_plan_workflow_payload(bad_check)

    bad_mode = {**base, "execution_mode": "all_at_once"}
    with pytest.raises(PlanWorkflowValidationError, match="execution_mode"):
        validate_plan_workflow_payload(bad_mode)


@pytest.mark.parametrize(
    "mutator,expected_fragments",
    [
        (lambda wf: wf["steps"].clear(), ["no steps"]),
        (
            lambda wf: wf["steps"][0].update({"depends_on": ["implement"]}),
            ["implement"],
        ),
        (
            lambda wf: wf["steps"][0].update({"depends_on": ["missing_step"]}),
            ["implement", "missing_step"],
        ),
        (
            lambda wf: (
                wf["steps"][0].update({"depends_on": ["review"]}),
            ),
            ["implement", "review", "test"],
        ),
        (
            lambda wf: wf["steps"][1].update({"id": "implement"}),
            ["implement"],
        ),
    ],
)
def test_validator_refuses_impossible_graphs_using_foundation_checks(
    mutator, expected_fragments
) -> None:
    candidate = get_plan_workflow_template("quick_change")
    assert candidate is not None
    mutator(candidate)
    with pytest.raises(WorkflowPlanError) as exc_info:
        validate_plan_workflow_payload(candidate)
    msg = str(exc_info.value).lower()
    for fragment in expected_fragments:
        assert fragment.lower() in msg


def test_validator_refuses_non_blind_dependency_between_blind_reviewers() -> None:
    """Blind reviewers cannot depend on each other or one would see the other's findings."""
    friends = get_plan_workflow_template("friends_review")
    assert friends is not None
    for step in friends["steps"]:
        if step["id"] == "review_b":
            step["depends_on"] = ["review_a"]
    with pytest.raises(PlanWorkflowValidationError, match="blind"):
        validate_plan_workflow_payload(friends)


def test_custom_workflow_cannot_remove_or_bypass_required_human_approval() -> None:
    """Customizing release_readiness or feature_development cannot strip or route around approvals."""
    # 1. Flipping step requires_human_approval to False on release_readiness
    edited_release = get_plan_workflow_template("release_readiness")
    assert edited_release is not None
    edited_release["steps"][3]["requires_human_approval"] = False
    with pytest.raises(PlanWorkflowValidationError, match="human approval"):
        validate_plan_workflow_payload(edited_release, base_template="release_readiness")

    # 2. Deleting the approve step altogether from release_readiness
    deleted_approve = get_plan_workflow_template("release_readiness")
    assert deleted_approve is not None
    deleted_approve["steps"] = [s for s in deleted_approve["steps"] if s["id"] != "approve"]
    with pytest.raises(PlanWorkflowValidationError, match="approve"):
        validate_plan_workflow_payload(deleted_approve, base_template="release_readiness")

    # 3. Flipping top-level requires_human_approval to False
    top_disabled = get_plan_workflow_template("release_readiness")
    assert top_disabled is not None
    top_disabled["requires_human_approval"] = False
    with pytest.raises(PlanWorkflowValidationError, match="human approval"):
        validate_plan_workflow_payload(top_disabled, base_template="release_readiness")

    # 4. Bypassing the plan approval step in feature_development so implement runs before plan
    bypassed_plan = get_plan_workflow_template("feature_development")
    assert bypassed_plan is not None
    for step in bypassed_plan["steps"]:
        if step["id"] == "implement":
            step["depends_on"] = ["research"]
    with pytest.raises(PlanWorkflowValidationError, match="plan"):
        validate_plan_workflow_payload(bypassed_plan, base_template="feature_development")

    # 5. Downgrading final_result approval_kind to plan approval
    swapped_kind = get_plan_workflow_template("release_readiness")
    assert swapped_kind is not None
    swapped_kind["steps"][3]["approval_kind"] = "plan"
    with pytest.raises(PlanWorkflowValidationError, match="approval"):
        validate_plan_workflow_payload(swapped_kind, base_template="release_readiness")

    # 6. Benign customization preserving the approval gate succeeds
    valid_custom = get_plan_workflow_template("release_readiness")
    assert valid_custom is not None
    valid_custom["name"] = "My release checklist"
    valid_custom["custom_instructions"] = "Check mobile layouts at 390x844 and 844x390."
    checked = validate_plan_workflow_payload(valid_custom, base_template="release_readiness")
    assert checked["requires_human_approval"] is True


# ---------------------------------------------------------------------------
# 3. Default workflow suggestion for specs/plans
# ---------------------------------------------------------------------------


def test_suggest_workflow_for_spec_only_suggests_for_new_engineering_plans(tmp_path) -> None:
    """New engineering plans suggest feature_development and start nothing; existing plans return None."""
    wf_file = tmp_path / "workflows.json"
    with patch("services.workflows.WORKFLOWS_FILE", wf_file):
        new_eng = {"title": "Add offline queue", "is_new": True, "template_id": "new-feature"}
        snapshot = dict(new_eng)
        assert suggest_workflow_for_spec(new_eng) == "feature_development"
        assert new_eng == snapshot
        assert not wf_file.exists()

        # Unsaved engineering draft without persistence fields also suggests feature_development
        assert suggest_workflow_for_spec({"title": "Fix race condition", "kind": "engineering"}) == "feature_development"

        # Existing saved plans with no workflow chosen return None so Build works as today
        assert suggest_workflow_for_spec(
            {
                "spec_id": "S042",
                "path": "~/.youros/specs/existing.md",
                "title": "Existing spec",
                "status": "ready",
            }
        ) is None
        assert suggest_workflow_for_spec(
            {
                "path": "~/.youros/drafts/existing-draft.md",
                "title": "Existing draft",
                "status": "draft",
                "created_at": "2026-12-30T10:00:00Z",
            }
        ) is None
        assert suggest_workflow_for_spec({"title": "Old plan", "is_new": False}) is None

        # Non-engineering plans return None
        assert suggest_workflow_for_spec(
            {"title": "Q1 launch messaging", "is_new": True, "template_id": "product-launch"}
        ) is None
        assert suggest_workflow_for_spec(
            {"title": "Board deck", "is_new": True, "artifact_template": "slides"}
        ) is None
        assert suggest_workflow_for_spec(
            {"title": "Decision memo", "is_new": True, "kind": "document"}
        ) is None

        # Explicit removal or already-chosen workflow returns None
        assert suggest_workflow_for_spec(
            {"title": "Add search", "is_new": True, "workflow_removed": True}
        ) is None
        assert suggest_workflow_for_spec(
            {"title": "Add search", "is_new": True, "workflow_id": "quick_change"}
        ) is None


# ---------------------------------------------------------------------------
# 4. Sensitive data scanning, export scrubbing, and second-project reuse (2E)
# ---------------------------------------------------------------------------


def test_scan_custom_instructions_flags_paths_addresses_emails_and_secrets() -> None:
    fake_ant = "sk-" + "ant-api03-secret987654321"
    fake_google = "AI" + "zaSyFakeGoogleKey12345"
    fake_ghp = "gh" + "p_githubToken123456789"
    fake_slack = "xo" + "xb-11111-22222-slacktoken"
    sample = (
        "Run checks in /Users/alice/private-app and ~/secrets/config.json or C:\\Users\\alice\\repo. "
        "Ping https://staging.internal.acme.com/health, 192.168.1.50:8080, and db.prod.acme.io. "
        f"Email alerts@acme.com with {fake_ant}, {fake_google}, "
        f"{fake_ghp}, {fake_slack}, Bearer myJwtSecretToken1234, "
        "and API_KEY=superSecretValue98765."
    )
    findings = scan_custom_instructions_for_sensitive_data(sample)
    categories = {f["category"] for f in findings}
    kinds = {f["kind"] for f in findings}

    assert {"folder_path", "address", "email", "secret"} <= categories
    assert "unix_path" in kinds
    assert "home_path" in kinds
    assert "windows_path" in kinds
    assert "url" in kinds
    assert "ip_address" in kinds
    assert "hostname" in kinds
    assert "email" in kinds
    assert "bearer_token" in kinds
    assert "secret_assignment" in kinds
    assert "api_key" in kinds

    # Clean generic instructions with ordinary file extensions and slash words must not false-positive.
    clean = (
        "Keep functions small, verify pass/fail outcomes, check keyboard navigation at 390x844, "
        "and review error handling in main.py and Specs.tsx."
    )
    assert scan_custom_instructions_for_sensitive_data(clean) == []


def test_export_reusable_workflow_strips_all_project_and_run_residue() -> None:
    """Saved reusable workflows carry zero paths, keys, run results, receipts, agents, tasks, or approvals."""
    base = get_plan_workflow_template("release_readiness")
    assert base is not None

    dirty_run = {
        **base,
        "id": "wf-proj1-99",
        "status": "done",
        "created_at": "2026-12-31T01:00:00Z",
        "completed_at": "2026-12-31T01:25:00Z",
        "current_run_id": "run-abc123",
        "repo_path": "/Users/alice/project-one",
        "worktree_path": "/Users/alice/project-one/.claude/worktrees/agent-7",
        "project_id": "proj-one-uuid",
        "api_key": "sk-proj1-topsecretkey999",
        "handoff_token": "tok_live_secret_12345",
        "task_ids": ["1042", "1043"],
        "receipts": [{"receipt_id": "rcpt_111", "commit_sha": "deadbeef"}],
        "approvals": [{"approved_by": "Alice MacBook", "approved_at": "2026-12-31T01:24:00Z"}],
        "run_history": [{"run_id": "run-abc123", "status": "done"}],
        "custom_instructions": "Run the smoke check before asking for sign-off.",
        "steps": [
            {
                **step,
                "agent_name": f"project-one-agent-{idx}",
                "status": "done",
                "started_at": "2026-12-31T01:01:00Z",
                "finished_at": "2026-12-31T01:05:00Z",
                "files": [f"/Users/alice/project-one/src/module_{idx}.py"],
                "locks": ["src/**"],
                "task_id": f"104{idx}",
                "needle_id": f"104{idx}",
                "workflow_run_id": "wf-proj1-99",
                "summary": "Passed in /Users/alice/project-one",
                "test_results": {"passed": 42},
                "approved_by": "Alice MacBook",
                "approved_at": "2026-12-31T01:24:00Z",
            }
            for idx, step in enumerate(base["steps"])
        ],
    }

    exported = export_reusable_workflow(dirty_run)
    serialized = json.dumps(exported)

    for forbidden in (
        "/Users/alice",
        "project-one",
        "proj-one-uuid",
        "sk-proj1",
        "tok_live_secret",
        "1042",
        "1043",
        "rcpt_111",
        "deadbeef",
        "Alice MacBook",
        "run-abc123",
        "wf-proj1-99",
        "project-one-agent",
        "module_0.py",
    ):
        assert forbidden not in serialized, f"Leaked {forbidden!r} into exported workflow"

    assert exported["required_project_inputs"] == list(REQUIRED_PROJECT_INPUTS)
    assert list(REQUIRED_PROJECT_INPUTS) == [
        "test_command",
        "app_folder",
        "target_branch",
        "pass_criteria",
    ]
    assert exported["requires_human_approval"] is True
    assert exported["custom_instructions"] == "Run the smoke check before asking for sign-off."
    for step in exported["steps"]:
        assert "agent_name" not in step
        assert "files" not in step
        assert "task_id" not in step
        assert "status" not in step


def test_export_refuses_unacknowledged_sensitive_instructions_until_confirmed() -> None:
    base = get_plan_workflow_template("quick_change")
    assert base is not None
    base["custom_instructions"] = "Check logs in /Users/alice/app and ping https://internal.acme.com."

    with pytest.raises(SensitiveWorkflowDataError) as exc_info:
        export_reusable_workflow(base)
    assert len(exc_info.value.warnings) >= 2

    exported = export_reusable_workflow(base, acknowledged_warnings=True)
    assert exported["name"] == "Quick change"
    assert exported["required_project_inputs"] == list(REQUIRED_PROJECT_INPUTS)


@pytest.mark.asyncio
async def test_saved_workflow_instantiates_and_runs_cleanly_in_second_project(tmp_path) -> None:
    """A workflow exported from Project A requires all 4 inputs and runs cleanly in Project B."""
    project_a = get_plan_workflow_template("quick_change")
    assert project_a is not None
    project_a["repo_path"] = "/Users/alice/project-alpha"
    project_a["steps"][0]["agent_name"] = "alpha-builder-99"
    project_a["steps"][0]["files"] = ["/Users/alice/project-alpha/app.py"]

    saved = export_reusable_workflow(project_a)

    # Missing any of the 4 required project inputs must be refused.
    for missing_key in REQUIRED_PROJECT_INPUTS:
        incomplete = {
            "test_command": "pytest tests/ -q",
            "app_folder": "backend",
            "target_branch": "main",
            "pass_criteria": "All backend tests pass with zero errors",
        }
        incomplete[missing_key] = "   "
        with pytest.raises(ValueError, match=missing_key):
            instantiate_reusable_workflow_for_project(saved, incomplete)

    project_b_inputs = {
        "test_command": "npm run test:unit",
        "app_folder": "packages/web",
        "target_branch": "release/2.0",
        "pass_criteria": "All unit checks pass and bundle builds cleanly",
    }
    bound = instantiate_reusable_workflow_for_project(saved, project_b_inputs)
    validate_plan_workflow_payload(bound)

    bound_json = json.dumps(bound)
    assert "project-alpha" not in bound_json
    assert "alpha-builder-99" not in bound_json
    assert bound["project_inputs"] == project_b_inputs
    assert all("npm run test:unit" in s["prompt"] for s in bound["steps"])
    assert all("packages/web" in s["prompt"] for s in bound["steps"])

    # Execute through the workflow engine in an isolated temp store to prove runnable compatibility.
    wf_file = tmp_path / "workflows.json"
    mock_proc = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
    active: dict = {}
    spawned_prompts: list[str] = []

    async def fake_spawn(body):
        spawned_prompts.append(body.prompt)
        active[body.name] = mock_proc
        return {"result": "ok"}

    with patch("services.workflows.WORKFLOWS_FILE", wf_file), \
         patch("services.workflows.MYOS_DIR", tmp_path), \
         patch.dict("os.environ", {"YOUROS_HOME": str(tmp_path), "MYOS_SKIP_AUTOMATION_FILES_SAVE": "1"}), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", {}):
        created = create_workflow(bound["name"], bound["steps"])
        finished = await run_workflow(created["id"])

    assert finished["status"] == "done"
    assert len(spawned_prompts) == 3
    assert all("project-alpha" not in p for p in spawned_prompts)
    assert all("packages/web" in p for p in spawned_prompts)

    # Re-exporting the bound workflow strips Project B's bound details back to a clean template.
    re_exported = export_reusable_workflow(bound)
    assert "packages/web" not in json.dumps(re_exported)
    assert "npm run test:unit" not in json.dumps(re_exported)


def test_owned_modules_contain_zero_em_dashes() -> None:
    """Pre-commit and user rules forbid em-dashes in code, comments, docstrings, and messages."""
    api_dir = Path(__file__).resolve().parent.parent
    for rel in (
        "services/plan_workflow_templates.py",
        "services/workflow_portability.py",
        "tests/test_plan_workflow_templates.py",
    ):
        text = (api_dir / rel).read_text(encoding="utf-8")
        assert "\u2014" not in text, f"Found em-dash in {rel}"

