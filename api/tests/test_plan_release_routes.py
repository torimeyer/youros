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
