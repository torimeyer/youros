"""Cross-check workflow dispatch, startup and the Plans API contract."""
import asyncio

import pytest
from fastapi.testclient import TestClient

import main
from routers import agents
from services import workflows, run_limits


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.setattr(workflows, "WORKFLOWS_FILE", tmp_path / "workflows.json")
    monkeypatch.setattr(agents, "active_agents", {})
    monkeypatch.setattr(agents, "agent_metadata", {})


@pytest.mark.asyncio
async def test_startup_recovers_interrupted_work_before_agent_recovery(monkeypatch):
    wf = workflows.create_workflow("Interrupted", [{"id": "build"}])
    with workflows._changing() as data:
        item = data[wf["id"]]
        item["status"] = "running"
        item["steps"][0]["status"] = "running"

    class EndStartup(Exception):
        pass

    async def stop_here():
        raise EndStartup

    monkeypatch.setattr(main, "prune_stale_agent_state", lambda: asyncio.sleep(0))
    monkeypatch.setattr(agents, "schedule_startup_recovery", stop_here)
    with pytest.raises(EndStartup):
        await main._run_autonomous_background_loops()
    assert workflows.get_workflow(wf["id"])["status"] == "interrupted"


def test_plan_templates_round_trip_an_edited_definition_without_project_data():
    client = TestClient(main.app)
    endpoint = "/api/workflows/plan-templates"
    template = client.get(endpoint).json()["workflows"][0]
    assert [s["id"] for s in template["stages"]] == ["implement", "test", "review"]
    payload = {
        "base_template_id": template["id"],
        "name": "Reusable",
        "stages": [
            {"id": s["id"], "name": s["name"], "role": s["role"],
             "provider": "codex", "files": ["previous-project.py"]}
            for s in template["stages"]
        ],
        "require_project_details_each_run": True,
    }
    result = client.post(endpoint, json=payload)
    assert result.status_code == 200, result.text
    saved_id = result.json()["id"]
    saved = next(w for w in client.get(endpoint).json()["workflows"] if w["id"] == saved_id)
    assert saved["stages"][1]["provider"] == "codex"
    assert saved["steps"][1]["requires_verification"]
    assert saved["steps"][1]["depends_on"] == ["implement"]
    assert "previous-project.py" not in str(saved)
    assert "app_folder" in saved["required_project_inputs"]
    payload["custom_instructions"] = "Notify test@example.com"
    assert client.post(endpoint, json=payload).status_code == 422


@pytest.mark.asyncio
async def test_single_start_can_launch_one_real_spawn_gate(monkeypatch):
    from fastapi import HTTPException
    from services import spawn_throttle

    wf = workflows.create_plan_workflow({
        "name": "One start", "steps": [
            {"id": "test", "name": "Test", "role": "tester", "check_type": "none"},
        ]
    })
    summary = workflows.build_workflow_limits_summary(wf["id"], max_starts=1)

    async def halt_before_process(name):
        raise HTTPException(status_code=400, detail="Reached process boundary")

    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", halt_before_process)
    run = await workflows.run_plan_workflow(
        wf["id"], execution_mode="until_done", max_starts=1,
        agreed_summary_digest=summary["summary_digest"],
    )
    assert "Reached process boundary" in run["steps"][0]["error"]
    assert run_limits.get_run(run["run_id"])["starts_used"] == 0


def test_invalid_attempt_cannot_finish_an_unstarted_step():
    wf = workflows.create_workflow("Missing attempt", [{"id": "build"}])
    result = workflows.apply_step_attempt_result(
        wf["id"], "build", attempt_id="stale", status="done"
    )
    assert not result["applied"]
    assert workflows.get_workflow(wf["id"])["steps"][0]["status"] == "pending"


@pytest.mark.asyncio
async def test_auto_merge_also_waits_for_final_approval(tmp_path, monkeypatch):
    from services import settings_store
    from tests.test_agent_reviews import _make_repo, _git

    repo, wt, branch, _ = _make_repo(tmp_path)
    before = _git(repo, "rev-parse", "main")
    summary = run_limits.build_run_limits_summary(workflow_id="wf", workflow_version=1)
    run_limits.create_agreed_run(
        "limited", workflow_id="wf", workflow_version=1, agreed_summary_digest=summary["summary_digest"]
    )
    agents.agent_metadata["builder"] = {
        "status": "running", "isolation": "worktree", "repo_path": str(repo),
        "branch_name": branch, "worktree_path": str(wt), "workflow_run_id": "limited",
    }
    monkeypatch.setattr(settings_store, "is_review_gate_enabled", lambda: False)

    class StatusSaved(Exception):
        pass

    async def stop_at_save():
        raise StatusSaved

    monkeypatch.setattr(agents, "_set_agent_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(agents, "_save_agent_state_async", stop_at_save)
    with pytest.raises(StatusSaved):
        await agents.finish_agent("builder")
    assert _git(repo, "rev-parse", "main") == before
