"""Integration tests for Plans project selection, evidence, handoffs and workflow starts."""

import asyncio
import os
import subprocess
from unittest.mock import AsyncMock

import pytest

from routers import agents, projects, specs
from services import ostk, ostk_handoff, run_limits, workflows
from services.repo_identity import compute_project_id
from services.task_source_store import TaskSourceStore
from tests.test_cross_session_spec_sync import isolated_sync_env, _init_git_repo, _write_spec_file


pytestmark = pytest.mark.asyncio
BASE = "/api/specs/by-id/S031"


@pytest.fixture
def plan(isolated_sync_env, monkeypatch):
    env = isolated_sync_env
    repo = env["repo_b"]
    path = _write_spec_file(env["specs_dir"] / "focus.md", spec_id="S031",
                            repo_path=str(repo), project_id=compute_project_id(repo),
                            target_branch="develop", spec_revision=3,
                            extra_fm={"allowed_files": "README.md", "created_at": "2024-01-01T00:00:00Z"})
    monkeypatch.setattr(projects, "list_git_repos", AsyncMock(return_value=env["discovered_payload"]))
    monkeypatch.setattr(workflows, "WORKFLOWS_FILE", env["home"] / "workflows.json")
    monkeypatch.setattr(specs, "task_source_store", TaskSourceStore(env["home"] / "task_source.json"))
    monkeypatch.setattr(specs, "_task_assignments", {})
    monkeypatch.setattr(agents, "agent_metadata", {})
    monkeypatch.setattr(agents, "spawn_agent", AsyncMock(return_value={}))
    monkeypatch.setattr(ostk.ostk, "spec_build", AsyncMock(return_value={"agents": []}))
    monkeypatch.setattr(ostk.ostk, "doc_decompose", AsyncMock(return_value={}))
    monkeypatch.setattr(specs, "_build_fallback_from_acceptance_criteria", AsyncMock(return_value=[]))
    return path, repo


async def test_creation_rejects_unknown_project(client, plan, tmp_path):
    rogue = _init_git_repo(tmp_path / "rogue")
    response = await client.post("/api/specs/from-plan", json={"repo_path": str(rogue), "markdown_content": "# Hello"})
    assert response.status_code == 400


async def test_stale_build_refused_before_decompose(client, plan):
    path, _ = plan
    response = await client.post(f"/api/specs/{path}/build", json={"expected_revision": 1})
    assert response.status_code == 409
    assert response.json()["current_revision"] == 3
    ostk.ostk.doc_decompose.assert_not_called()


async def test_build_and_finish_stay_in_linked_project_and_retry_is_safe(client, plan, monkeypatch):
    path, repo = plan
    calls = []
    async def build(_):
        calls.append(ostk.get_effective_root())
        return {"agents": [{"name": "focused", "task_id": "42", "prompt": "Edit README"}]}
    async def spawn(body):
        assert "Delete task" not in body.prompt
        assert body.repo_path == str(repo)
        assert body.provider == "gemini"
        return {"agent": body.name}
    async def close(tid, **kw):
        calls.append((ostk.get_effective_root(), tid))
    monkeypatch.setattr(ostk.ostk, "spec_build", build)
    monkeypatch.setattr(ostk.ostk, "close_task", close)
    monkeypatch.setattr(agents, "spawn_agent", spawn)
    monkeypatch.setattr(ostk.ostk, "list_tasks", AsyncMock(return_value=[{"id":"42","status":"open"}]))
    for _ in range(2):
        response = await client.post(f"/api/specs/{path}/build?model=gemini",
                                     json={"expected_revision": 3, "request_id": "one-click"})
        assert response.json()["agents"] == ["focused"], response.text
    await specs.close_spec_builder_task("focused")
    assert calls == [repo, (repo, "42")]


async def test_delivery_counts_links_and_reported_tests(client, plan):
    path, repo = plan
    for tid in ("42", "43"):
        specs.task_source_store.set_task_origin_plan(tid, "S031", repo_path=repo)
    store = repo / ".ostk"
    store.mkdir()
    (store / "issues.jsonl").write_text('{"id":"42","title":"Add page","status":"open"}\n')
    (repo / "outside.txt").write_text("unfinished")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    before = path.read_bytes()
    data = (await client.get(BASE + "/receipts")).json()
    assert data["task_counts"]["label"] == "1 of 2"
    assert data["next_step"]["row"] == 7
    assert data["outside_work"]["unlinked_commits"][0]["sha"] == sha
    assert data["outside_work"]["uncommitted_changes"]["count"] > 0
    assert data["delivery_report"]["checks"][0]["text"] == "Record structured delivery receipts"
    assert str(repo) not in data["delivery_report"]["markdown"]
    assert path.read_bytes() == before
    wrong = await client.post(BASE + "/commits/link", json={"commit_sha":"a"*40})
    assert wrong.status_code in (404, 409, 422)
    link = await client.post(BASE + "/commits/link", json={"commit_sha":sha})
    assert link.status_code == 200, link.text
    note = await client.post(BASE + "/reported-tests", json={"note":"All passed"})
    assert note.status_code == 200
    data = (await client.get(BASE + "/receipts")).json()
    assert not data["outside_work"]["unlinked_commits"]
    assert data["outside_work"]["reported_tests"][0]["verified"] is False
    assert data["receipts"][0]["delivery_event"] == "commit_linked"
    assert not data["receipts"][0]["verified"]
    assert (await client.post(BASE + "/commits/unlink", json={"commit_sha":sha})).status_code == 200
    assert (await client.get(BASE + "/receipts")).json()["outside_work"]["unlinked_commits"]


async def test_preview_and_resume_share_folder_and_start_only_once(client, plan, monkeypatch):
    path, repo = plan
    specs.task_source_store.set_task_origin_plan("42", "S031", repo_path=repo)
    agents.agent_metadata["previous"] = {"repo_path":str(repo),"worktree_path":str(repo),
                                          "task_id":"42","runtime":"claude","status":"completed"}
    (repo / "outside.txt").write_text("unfinished")
    preview = await client.get(BASE + "/resume-preview?target_runtime=codex")
    assert preview.status_code == 200, preview.text
    assert preview.json()["spec_revision"] == 3
    assert preview.json()["uncommitted_files"][0]["path"] == "outside.txt"
    starts = []
    async def handoff(**kwargs):
        starts.append((kwargs["agent_name"], kwargs["repo_path"], kwargs["spec_revision"]))
        return {"started":True, "to_agent":"continued", "pid":os.getpid()}
    monkeypatch.setattr(ostk_handoff, "execute_runtime_handoff", handoff)
    payload = {"target_runtime":"codex","approved_new_ai_context":True,"request_id":"resume-1"}
    for _ in range(2):
        response = await client.post(BASE + "/resume", json=payload)
        assert response.status_code == 200, response.text
    assert starts == [("previous", str(repo), "3")]
    assert (repo / "outside.txt").read_text() == "unfinished"


@pytest.mark.parametrize("mode", ["one_stage_at_a_time", "until_done"])
async def test_workflow_dispatch_matches_preview_and_limits(client, plan, mode, monkeypatch):
    path, repo = plan
    selection = {"workflow_id":"quick_change","run_mode":mode}
    saved = await client.patch(BASE + "/workflow", json=selection)
    assert saved.status_code == 200, saved.text
    payload = {**selection, "expected_revision":saved.json()["spec_revision"], "request_id":"start-one"}
    url = f"/api/specs/{path}/build"
    preview = await client.post(url + "?preview=true", json=payload)
    assert preview.status_code == 200, preview.text
    assert preview.json()["stage"]["id"] == "implement"
    assert preview.json()["stage"]["files"] == ["README.md"]
    assert not agents.spawn_agent.called
    if mode == "until_done":
        assert (await client.post(url, json=payload)).status_code in (409, 422)
        payload["agreed_summary_digest"] = preview.json()["limits_summary"]["summary_digest"]
        assert (await client.post(url, json={**payload, "limits":{"max_agent_starts":11}})).status_code in (409, 422)
    else:
        payload["stage_id"] = "implement"
    runs = []
    async def execute(workflow_id, run, start, **kwargs):
        runs.append(run)
        start.finish()
    monkeypatch.setattr(workflows, "execute_prepared_plan_run", execute)
    for _ in range(2):
        started = await client.post(url, json=payload)
        assert started.status_code == 200, started.text
        await asyncio.sleep(0)
    assert len(runs) == 1
    assert runs[0]["repo_path"] == str(repo)
    assert runs[0]["execution_mode"] == mode
    assert str(path) in runs[0]["steps"][0]["prompt"]
    if mode == "until_done":
        assert run_limits.get_run(runs[0]["run_id"])["limits"]["max_starts"] == 10


async def test_saved_reusable_workflow_preview_and_build_succeeds(client, plan, monkeypatch):
    path, repo = plan
    saved_resp = await client.post(
        "/api/workflows/plan-templates",
        json={
            "name": "Reusable Quick Flow",
            "base_template_id": "quick_change",
            "custom_instructions": "Keep changes small and run focused checks.",
            "stages": [
                {"id": "implement", "provider": "claude"},
                {"id": "test", "provider": "claude"},
                {"id": "review", "provider": "gemini"},
            ],
        },
    )
    assert saved_resp.status_code == 200, saved_resp.text
    saved_wf_id = saved_resp.json()["id"]

    # Confirm the persisted reusable workflow has runtime step fields that previously triggered 500.
    stored_reusable = workflows.get_workflow(saved_wf_id)
    assert stored_reusable is not None
    assert "finished" in stored_reusable["steps"][0]

    selection = {"workflow_id": saved_wf_id, "run_mode": "one_stage_at_a_time"}
    patched = await client.patch(BASE + "/workflow", json=selection)
    assert patched.status_code == 200, patched.text

    url = f"/api/specs/{path}/build"
    base_payload = {
        **selection,
        "expected_revision": patched.json()["spec_revision"],
        "request_id": "reusable-build-1",
    }
    preview = await client.post(url + "?preview=true", json=base_payload)
    assert preview.status_code == 200, preview.text
    assert preview.json()["stage"]["id"] == "implement"

    runs = []

    async def execute(workflow_id, run, start, **kwargs):
        runs.append(run)
        if run_limits.get_run(run["run_id"]) is not None:
            run_limits.begin_stop_run(run["run_id"])
            run_limits.finalize_stop_run(run["run_id"], confirmed_dead=[], unconfirmed_agents=[])
        start.finish()

    monkeypatch.setattr(workflows, "execute_prepared_plan_run", execute)
    started = await client.post(url, json={**base_payload, "stage_id": "implement"})
    assert started.status_code == 200, started.text
    await asyncio.sleep(0)

    assert len(runs) == 1
    assert runs[0]["repo_path"] == str(repo)
    plan_wf_id = started.json()["workflow_id"]
    materialized = workflows.get_workflow(plan_wf_id)
    assert materialized is not None
    assert materialized.get("custom_instructions") == "Keep changes small and run focused checks."
    assert not materialized.get("required_project_inputs")

    templates_resp = await client.get("/api/workflows/plan-templates")
    assert templates_resp.status_code == 200, templates_resp.text
    reusable_ids = [w["id"] for w in templates_resp.json()["workflows"]]
    assert saved_wf_id in reusable_ids
    assert plan_wf_id not in reusable_ids


async def test_ai_or_agent_caller_refused_on_plan_workflow_build(client, plan, monkeypatch):
    path, _ = plan
    selection = {"workflow_id": "quick_change", "run_mode": "until_done"}
    saved = await client.patch(BASE + "/workflow", json=selection)
    assert saved.status_code == 200, saved.text

    url = f"/api/specs/{path}/build"
    preview_payload = {**selection, "expected_revision": saved.json()["spec_revision"]}
    preview = await client.post(url + "?preview=true", json=preview_payload)
    assert preview.status_code == 200, preview.text
    digest = preview.json()["limits_summary"]["summary_digest"]

    paid_limits = {"billing_mode": "paid_key", "allow_paid_key": True, "max_spend_usd": 5.0}
    paid_preview = await client.post(
        url + "?preview=true",
        json={**preview_payload, "limits": paid_limits},
    )
    assert paid_preview.status_code == 200, paid_preview.text
    paid_digest = paid_preview.json()["limits_summary"]["summary_digest"]

    runs = []

    async def execute(workflow_id, run, start, **kwargs):
        runs.append(run)
        if run_limits.get_run(run["run_id"]) is not None:
            run_limits.begin_stop_run(run["run_id"])
            run_limits.finalize_stop_run(run["run_id"], confirmed_dead=[], unconfirmed_agents=[])
        start.finish()

    monkeypatch.setattr(workflows, "execute_prepared_plan_run", execute)

    agent_cases = [
        ({"X-YourOS-Agent": "builder-bot"}, {**preview_payload, "agreed_summary_digest": digest, "request_id": "ai-1"}),
        ({"X-Agent-Name": "sneaky-agent"}, {**preview_payload, "agreed_summary_digest": digest, "request_id": "ai-2"}),
        ({"X-OSTK-Agent": "ostk-runner"}, {**preview_payload, "agreed_summary_digest": digest, "request_id": "ai-3"}),
        ({"X-Claude-Session": "sess-123"}, {**preview_payload, "agreed_summary_digest": digest, "request_id": "ai-4"}),
        ({"X-YourOS-Actor": "agent"}, {**preview_payload, "agreed_summary_digest": digest, "request_id": "ai-5"}),
        ({"Authorization": "Bearer yh_handoff_token_example"}, {**preview_payload, "agreed_summary_digest": digest, "request_id": "ai-6"}),
        (
            {"X-YourOS-Agent": "paid-sneak"},
            {**preview_payload, "limits": paid_limits, "agreed_summary_digest": paid_digest, "request_id": "ai-7"},
        ),
    ]
    for headers, body in agent_cases:
        resp = await client.post(url, headers=headers, json=body)
        assert resp.status_code == 403, f"Expected 403 for {headers}, got {resp.status_code}: {resp.text}"

    assert runs == []

    # A human caller on the local Mac still succeeds.
    human = await client.post(
        url,
        json={**preview_payload, "agreed_summary_digest": digest, "request_id": "human-1"},
    )
    assert human.status_code == 200, human.text
    await asyncio.sleep(0)
    assert len(runs) == 1
    lim_record = run_limits.get_run(runs[0]["run_id"])
    assert lim_record is not None
    assert lim_record["agreed_by"] == "local_mac"


@pytest.mark.parametrize("mode", ["one_stage_at_a_time", "until_done"])
async def test_rebuild_refreshes_allowed_files_and_plan_context_on_materialized_workflow(
    client, plan, mode, monkeypatch
):
    path, repo = plan
    selection = {"workflow_id": "quick_change", "run_mode": mode}
    saved = await client.patch(BASE + "/workflow", json=selection)
    assert saved.status_code == 200, saved.text
    url = f"/api/specs/{path}/build"

    runs = []

    async def execute(workflow_id, run, start, **kwargs):
        runs.append(run)
        if run_limits.get_run(run["run_id"]) is not None:
            run_limits.begin_stop_run(run["run_id"])
            run_limits.finalize_stop_run(run["run_id"], confirmed_dead=[], unconfirmed_agents=[])
        start.finish()

    monkeypatch.setattr(workflows, "execute_prepared_plan_run", execute)

    first_payload = {
        **selection,
        "expected_revision": saved.json()["spec_revision"],
        "request_id": f"build-1-{mode}",
    }
    preview1 = await client.post(url + "?preview=true", json=first_payload)
    assert preview1.status_code == 200, preview1.text
    assert preview1.json()["stage"]["files"] == ["README.md"]
    if mode == "until_done":
        first_payload["agreed_summary_digest"] = preview1.json()["limits_summary"]["summary_digest"]
    else:
        first_payload["stage_id"] = "implement"

    started1 = await client.post(url, json=first_payload)
    assert started1.status_code == 200, started1.text
    await asyncio.sleep(0)
    assert len(runs) == 1
    plan_wf_id = started1.json()["workflow_id"]
    assert runs[0]["steps"][0]["files"] == ["README.md"]

    # Update the plan's allowed_files and title before rebuilding.
    updated_text = path.read_text(encoding="utf-8")
    updated_text = updated_text.replace("allowed_files: README.md", "allowed_files: src/alpha.py, tests/test_alpha.py")
    updated_text = updated_text.replace("Cross Session Spec", "Updated Focus Title")
    path.write_text(updated_text, encoding="utf-8")

    second_payload = {
        **selection,
        "request_id": f"build-2-{mode}",
        "start_again": True,
    }
    preview2 = await client.post(url + "?preview=true", json=second_payload)
    assert preview2.status_code == 200, preview2.text
    assert preview2.json()["stage"]["files"] == ["src/alpha.py", "tests/test_alpha.py"]
    if mode == "until_done":
        second_payload["agreed_summary_digest"] = preview2.json()["limits_summary"]["summary_digest"]
    else:
        second_payload["stage_id"] = "implement"

    started2 = await client.post(url, json=second_payload)
    assert started2.status_code == 200, started2.text
    await asyncio.sleep(0)
    assert len(runs) == 2

    second_implement = next(s for s in runs[1]["steps"] if s["id"] == "implement")
    assert second_implement["files"] == ["src/alpha.py", "tests/test_alpha.py"]
    assert second_implement["prompt"].count("Plan context:") == 1
    assert "Updated Focus Title" in second_implement["prompt"]
    assert str(path) in second_implement["prompt"]

    persisted_wf = workflows.get_workflow(plan_wf_id)
    assert persisted_wf is not None
    persisted_implement = next(s for s in persisted_wf["steps"] if s["id"] == "implement")
    assert persisted_implement["files"] == ["src/alpha.py", "tests/test_alpha.py"]
    assert persisted_implement["prompt"].count("Plan context:") == 1
    assert "Updated Focus Title" in persisted_implement["prompt"]
    version_after_refresh = persisted_wf["version"]

    # Rebuilding again with no plan changes does not bump version unnecessarily and still succeeds.
    third_payload = {
        **selection,
        "request_id": f"build-3-{mode}",
        "start_again": True,
    }
    preview3 = await client.post(url + "?preview=true", json=third_payload)
    assert preview3.status_code == 200, preview3.text
    if mode == "until_done":
        third_payload["agreed_summary_digest"] = preview3.json()["limits_summary"]["summary_digest"]
    else:
        third_payload["stage_id"] = "implement"
    started3 = await client.post(url, json=third_payload)
    assert started3.status_code == 200, started3.text
    await asyncio.sleep(0)
    assert len(runs) == 3
    assert workflows.get_workflow(plan_wf_id)["version"] == version_after_refresh

