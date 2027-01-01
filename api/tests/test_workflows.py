"""Tests for the workflow CRUD and status tracking endpoints."""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock

import pytest
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import app


@pytest.fixture
def tmp_workflows_file(tmp_path):
    """Patch WORKFLOWS_FILE to a temp location so tests don't touch ~/.youros."""
    wf_file = tmp_path / "workflows.json"
    with patch("services.workflows.WORKFLOWS_FILE", wf_file), \
         patch("services.workflows.MYOS_DIR", tmp_path), \
         patch.dict("os.environ", {"YOUROS_HOME": str(tmp_path)}):
        yield wf_file


@pytest.fixture
def client(tmp_workflows_file):
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _finish_background_runs():
    """Wait for runs started through the API."""
    import asyncio
    from routers.workflows import _BACKGROUND_TASKS

    await asyncio.gather(*_BACKGROUND_TASKS)


# ---------------------------------------------------------------------------
# CRUD tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_workflows_empty(client, tmp_workflows_file):
    async with client as c:
        r = await c.get("/api/workflows")
    assert r.status_code == 200
    assert r.json()["workflows"] == []


@pytest.mark.asyncio
async def test_create_workflow(client, tmp_workflows_file):
    payload = {
        "name": "My Pipeline",
        "steps": [
            {"agent_name": "researcher", "prompt": "Research topic X", "model": "sonnet", "budget": 1.0, "depends_on": []},
            {"agent_name": "writer", "prompt": "Write report on topic X", "model": "sonnet", "budget": 2.0, "depends_on": ["step-1"]},
        ],
    }
    async with client as c:
        r = await c.post("/api/workflows", json=payload)
    assert r.status_code == 200
    wf = r.json()["workflow"]
    assert wf["name"] == "My Pipeline"
    assert len(wf["steps"]) == 2
    assert wf["status"] == "pending"
    assert wf["id"]


@pytest.mark.asyncio
async def test_list_workflows_after_create(client, tmp_workflows_file):
    payload = {"name": "Pipeline A", "steps": [{"agent_name": "agent1", "prompt": "do X"}]}
    async with client as c:
        await c.post("/api/workflows", json=payload)
        r = await c.get("/api/workflows")
    assert r.status_code == 200
    workflows = r.json()["workflows"]
    assert len(workflows) == 1
    assert workflows[0]["name"] == "Pipeline A"


@pytest.mark.asyncio
async def test_get_workflow_status(client, tmp_workflows_file):
    payload = {
        "name": "Status Check Pipeline",
        "steps": [{"agent_name": "alpha", "prompt": "step one"}],
    }
    async with client as c:
        create_r = await c.post("/api/workflows", json=payload)
        wf_id = create_r.json()["workflow"]["id"]
        r = await c.get(f"/api/workflows/{wf_id}/status")
    assert r.status_code == 200
    body = r.json()["workflow"]
    assert body["id"] == wf_id
    assert body["status"] == "pending"
    assert len(body["steps"]) == 1
    assert body["steps"][0]["status"] == "pending"


@pytest.mark.asyncio
async def test_get_workflow_status_not_found(client, tmp_workflows_file):
    async with client as c:
        r = await c.get("/api/workflows/nonexistent/status")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_delete_workflow(client, tmp_workflows_file):
    payload = {"name": "Delete Me", "steps": [{"agent_name": "a", "prompt": "p"}]}
    async with client as c:
        create_r = await c.post("/api/workflows", json=payload)
        wf_id = create_r.json()["workflow"]["id"]
        del_r = await c.delete(f"/api/workflows/{wf_id}")
        assert del_r.status_code == 200
        list_r = await c.get("/api/workflows")
    assert list_r.json()["workflows"] == []


@pytest.mark.asyncio
async def test_delete_workflow_not_found(client, tmp_workflows_file):
    async with client as c:
        r = await c.delete("/api/workflows/doesnotexist")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Service-level unit tests
# ---------------------------------------------------------------------------


def test_create_workflow_assigns_step_ids(tmp_workflows_file):
    from services.workflows import create_workflow, get_workflow
    wf = create_workflow("Test", [
        {"agent_name": "a1", "prompt": "do A"},
        {"agent_name": "a2", "prompt": "do B", "depends_on": ["step-1"]},
    ])
    assert wf["steps"][0]["id"] == "step-1"
    assert wf["steps"][1]["id"] == "step-2"
    assert wf["steps"][1]["depends_on"] == ["step-1"]


def test_create_workflow_persists(tmp_workflows_file):
    from services.workflows import create_workflow, list_workflows
    create_workflow("Persist Test", [{"agent_name": "x", "prompt": "go"}])
    workflows = list_workflows()
    assert len(workflows) == 1
    assert workflows[0]["name"] == "Persist Test"


def test_delete_workflow_returns_false_for_missing(tmp_workflows_file):
    from services.workflows import delete_workflow
    assert delete_workflow("no-such-id") is False


def test_get_workflow_status_returns_none_for_missing(tmp_workflows_file):
    from services.workflows import get_workflow_status
    assert get_workflow_status("phantom") is None


def test_step_defaults(tmp_workflows_file):
    from services.workflows import create_workflow
    wf = create_workflow("Defaults", [{"agent_name": "bot", "prompt": "hi"}])
    step = wf["steps"][0]
    assert step["model"] == "sonnet"
    assert step["budget"] == 2.0
    assert step["depends_on"] == []
    assert step["status"] == "pending"


# ---------------------------------------------------------------------------
# run_workflow unit test (mocked spawning)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_workflow_marks_done(tmp_workflows_file):
    """run_workflow should mark steps done when agents exit cleanly."""
    from services.workflows import create_workflow, run_workflow, get_workflow_status

    wf = create_workflow("Run Test", [
        {"agent_name": "step-agent-1", "prompt": "do step 1"},
    ])

    # Mock spawn_agent and the resulting process
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.wait = AsyncMock(return_value=0)

    with patch("services.workflows.run_workflow", wraps=None) as _, \
         patch("routers.agents.spawn_agent", new_callable=AsyncMock) as mock_spawn, \
         patch("routers.agents.active_agents", {}) as mock_active:

        async def fake_spawn(body):
            mock_active[body.name] = mock_proc
            return {"result": "ok"}

        mock_spawn.side_effect = fake_spawn

        result = await run_workflow(wf["id"])

    assert result["status"] == "done"
    assert result["steps"][0]["status"] == "done"


@pytest.mark.asyncio
async def test_run_workflow_not_found(tmp_workflows_file):
    from services.workflows import run_workflow
    with pytest.raises(ValueError, match="not found"):
        await run_workflow("bad-id")


# ---------------------------------------------------------------------------
# PUT /api/workflows/{id} -- update existing workflow
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_workflow(client, tmp_workflows_file):
    """PUT replaces name and steps on an existing workflow."""
    payload = {"name": "Old Name", "steps": [{"agent_name": "a", "prompt": "original"}]}
    async with client as c:
        create_r = await c.post("/api/workflows", json=payload)
        wf_id = create_r.json()["workflow"]["id"]

        update_payload = {
            "name": "New Name",
            "steps": [
                {"agent_name": "a", "prompt": "updated prompt"},
                {"agent_name": "b", "prompt": "second step"},
            ],
        }
        put_r = await c.put(f"/api/workflows/{wf_id}", json=update_payload)
        assert put_r.status_code == 200
        updated = put_r.json()["workflow"]
        assert updated["name"] == "New Name"
        assert len(updated["steps"]) == 2
        assert updated["steps"][0]["prompt"] == "updated prompt"

        # Confirm persisted
        status_r = await c.get(f"/api/workflows/{wf_id}/status")
    assert status_r.json()["workflow"]["name"] == "New Name"


@pytest.mark.asyncio
async def test_update_workflow_not_found(client, tmp_workflows_file):
    """PUT on a missing workflow returns 404."""
    async with client as c:
        r = await c.put("/api/workflows/ghost", json={"name": "X", "steps": []})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# GET /api/workflows/{id}/runs -- run history
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runs_endpoint_empty_before_any_run(client, tmp_workflows_file):
    """A newly created workflow has no run history."""
    payload = {"name": "Fresh Pipeline", "steps": [{"agent_name": "bot", "prompt": "go"}]}
    async with client as c:
        create_r = await c.post("/api/workflows", json=payload)
        wf_id = create_r.json()["workflow"]["id"]
        runs_r = await c.get(f"/api/workflows/{wf_id}/runs")
    assert runs_r.status_code == 200
    assert runs_r.json()["runs"] == []


@pytest.mark.asyncio
async def test_runs_endpoint_not_found(client, tmp_workflows_file):
    """GET /runs on a missing workflow returns 404."""
    async with client as c:
        r = await c.get("/api/workflows/ghost/runs")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_runs_endpoint_records_run_result(client, tmp_workflows_file):
    """After a workflow completes, GET /runs shows one entry with the right data."""
    from unittest.mock import patch, AsyncMock, MagicMock

    payload = {
        "name": "Run History Test",
        "steps": [{"agent_name": "runner-bot", "prompt": "do the work"}],
    }
    async with client as c:
        create_r = await c.post("/api/workflows", json=payload)
        wf_id = create_r.json()["workflow"]["id"]

        # Simulate a clean agent execution
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.wait = AsyncMock(return_value=0)

        with patch("routers.agents.spawn_agent", new_callable=AsyncMock) as mock_spawn, \
             patch("routers.agents.active_agents", {}) as mock_active:

            async def fake_spawn(body):
                mock_active[body.name] = mock_proc
                return {"result": "ok"}

            mock_spawn.side_effect = fake_spawn

            # Trigger the run and wait for it to complete synchronously
            from services.workflows import run_workflow
            await run_workflow(wf_id)

        # Now the runs endpoint must show one completed run
        runs_r = await c.get(f"/api/workflows/{wf_id}/runs")

    assert runs_r.status_code == 200
    runs = runs_r.json()["runs"]
    assert len(runs) == 1

    run = runs[0]
    assert run["status"] == "done"
    assert run["run_id"]
    assert run["completed_at"]
    # Duration must be recorded (may be 0.0 on fast machines)
    assert "duration_seconds" in run
    # Per-step data must be present
    assert len(run["steps"]) == 1
    assert run["steps"][0]["agent_name"] == "runner-bot"
    assert run["steps"][0]["status"] == "done"


# ---------------------------------------------------------------------------
# GET /api/workflows/templates -- built-in automation templates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_automation_templates(client, tmp_workflows_file):
    """GET /workflows/templates returns the built-in automation templates."""
    async with client as c:
        r = await c.get("/api/workflows/templates")
    assert r.status_code == 200
    body = r.json()
    assert "templates" in body
    templates = body["templates"]
    assert len(templates) == 10
    ids = {t["id"] for t in templates}
    assert ids == {
        "builtin-daily-standup",
        "builtin-weekly-review",
        "builtin-meeting-prep",
        "builtin-inbox-triage",
        "builtin-eod-recap",
        "builtin-stale-tasks",
        "builtin-project-status",
        "builtin-email-followup",
        "builtin-pre-release",
        "builtin-sprint-planning",
    }
    # Each template must have the fields the frontend relies on
    for tpl in templates:
        assert tpl["name"]
        assert tpl["description"]
        assert tpl["icon"]
        assert isinstance(tpl["steps"], list)
        assert len(tpl["steps"]) >= 1
        for step in tpl["steps"]:
            assert step["name"]
            assert step["prompt"]


# ---------------------------------------------------------------------------
# Workflow step-agent cleanup tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_step_agents_cancelled_when_workflow_completes(tmp_workflows_file):
    """When a workflow with 3 steps completes, all step agents are cancelled."""
    from unittest.mock import patch, AsyncMock, MagicMock
    from services.workflows import create_workflow, run_workflow

    wf = create_workflow("Cleanup Test", [
        {"agent_name": "step-agent-a", "prompt": "do A"},
        {"agent_name": "step-agent-b", "prompt": "do B"},
        {"agent_name": "step-agent-c", "prompt": "do C"},
    ])

    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.wait = AsyncMock(return_value=0)

    # Inject fake running metadata so _cancel_step_agents has something to cancel
    from routers.agents import agent_metadata, _save_agent_state
    from datetime import datetime, timezone
    now_iso = datetime.now(timezone.utc).isoformat()
    for name in ("step-agent-a", "step-agent-b", "step-agent-c"):
        agent_metadata[name] = {
            "status": "running",
            "spawned_at": now_iso,
            "last_heartbeat_at": now_iso,
            "budget": "2.0",
            "model": "sonnet",
            "source": "api",
        }
    _save_agent_state()

    with patch("routers.agents.spawn_agent", new_callable=AsyncMock) as mock_spawn, \
         patch("routers.agents.active_agents", {}) as mock_active:

        async def fake_spawn(body):
            mock_active[body.name] = mock_proc
            # Record workflow_run_id as it would be in real registration
            if body.workflow_run_id and body.name in agent_metadata:
                agent_metadata[body.name]["workflow_run_id"] = body.workflow_run_id
            return {"result": "ok"}

        mock_spawn.side_effect = fake_spawn

        result = await run_workflow(wf["id"])

    assert result["status"] == "done"

    # All three step agents must be cancelled (not running)
    terminal_statuses = {"cancelled", "completed", "failed"}
    for name in ("step-agent-a", "step-agent-b", "step-agent-c"):
        meta = agent_metadata.get(name, {})
        assert meta.get("status") in terminal_statuses, (
            f"Agent '{name}' is still '{meta.get('status')}' after workflow finished"
        )
        if meta.get("status") == "cancelled":
            assert meta.get("terminated_reason") == "workflow ended"


@pytest.mark.asyncio
async def test_step_agents_cancelled_when_workflow_fails(tmp_workflows_file):
    """When a workflow step fails, remaining agents are also cancelled."""
    from unittest.mock import patch, AsyncMock, MagicMock
    from services.workflows import create_workflow, run_workflow

    wf = create_workflow("Fail Cleanup Test", [
        {"agent_name": "fail-agent-x", "prompt": "fail here"},
    ])

    from routers.agents import agent_metadata, _save_agent_state
    from datetime import datetime, timezone
    now_iso = datetime.now(timezone.utc).isoformat()
    agent_metadata["fail-agent-x"] = {
        "status": "running",
        "spawned_at": now_iso,
        "last_heartbeat_at": now_iso,
        "budget": "2.0",
        "model": "sonnet",
        "source": "api",
    }
    _save_agent_state()

    mock_proc = MagicMock()
    mock_proc.returncode = 1  # non-zero exit = failure
    mock_proc.wait = AsyncMock(return_value=1)

    with patch("routers.agents.spawn_agent", new_callable=AsyncMock) as mock_spawn, \
         patch("routers.agents.active_agents", {}) as mock_active:

        async def fake_spawn(body):
            mock_active[body.name] = mock_proc
            return {"result": "ok"}

        mock_spawn.side_effect = fake_spawn

        result = await run_workflow(wf["id"])

    assert result["status"] == "failed"
    meta = agent_metadata.get("fail-agent-x", {})
    # After failure the direct-cancel runs; running agents are cancelled
    assert meta.get("status") in {"cancelled", "failed", "completed"}


@pytest.mark.asyncio
async def test_reconcile_cancels_orphaned_step_agent(tmp_workflows_file):
    """An agent whose workflow is already terminal (>2 min ago) gets auto-cancelled by the reconcile pass."""
    from routers.agents import (
        agent_metadata,
        _save_agent_state,
        _reconcile_workflow_step_agents,
    )
    from datetime import datetime, timezone, timedelta

    # Create a workflow and mark it done more than 2 minutes ago
    from services.workflows import create_workflow, _load, _save, WF_DONE
    wf = create_workflow("Orphan Test", [{"agent_name": "orphan-step-bot", "prompt": "work"}])
    data = _load()
    data[wf["id"]]["status"] = WF_DONE
    data[wf["id"]]["completed_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=5)
    ).isoformat()
    _save(data)

    # Register a step agent pointing at that workflow (already terminal)
    now_iso = datetime.now(timezone.utc).isoformat()
    agent_metadata["orphan-step-bot"] = {
        "status": "running",
        "spawned_at": now_iso,
        "last_heartbeat_at": now_iso,
        "budget": "2.0",
        "model": "sonnet",
        "source": "api",
        "workflow_run_id": wf["id"],
    }
    _save_agent_state()

    changed = _reconcile_workflow_step_agents()

    assert changed is True
    meta = agent_metadata["orphan-step-bot"]
    assert meta["status"] == "cancelled"
    assert meta["terminated_reason"] == "workflow ended"


def test_reconcile_does_not_cancel_user_spawned_agent(tmp_workflows_file):
    """An agent with no workflow_run_id must never be touched by the reconcile pass."""
    from routers.agents import (
        agent_metadata,
        _save_agent_state,
        _reconcile_workflow_step_agents,
    )
    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).isoformat()
    agent_metadata["plain-user-agent"] = {
        "status": "running",
        "spawned_at": now_iso,
        "last_heartbeat_at": now_iso,
        "budget": "2.0",
        "model": "sonnet",
        "source": "api",
        # No workflow_run_id
    }
    _save_agent_state()

    changed = _reconcile_workflow_step_agents()

    assert changed is False
    assert agent_metadata["plain-user-agent"]["status"] == "running"


@pytest.mark.asyncio
async def test_reconcile_does_not_cancel_agent_within_grace_window(tmp_workflows_file):
    """An orphaned step agent is not cancelled within the 2-minute grace window."""
    from routers.agents import (
        agent_metadata,
        _save_agent_state,
        _reconcile_workflow_step_agents,
    )
    from datetime import datetime, timezone, timedelta
    from services.workflows import create_workflow, _load, _save, WF_DONE

    wf = create_workflow("Grace Test", [{"agent_name": "grace-step-bot", "prompt": "go"}])
    data = _load()
    # Mark done only 30 seconds ago - within grace window
    data[wf["id"]]["status"] = WF_DONE
    data[wf["id"]]["completed_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=30)
    ).isoformat()
    _save(data)

    now_iso = datetime.now(timezone.utc).isoformat()
    agent_metadata["grace-step-bot"] = {
        "status": "running",
        "spawned_at": now_iso,
        "last_heartbeat_at": now_iso,
        "budget": "2.0",
        "model": "sonnet",
        "source": "api",
        "workflow_run_id": wf["id"],
    }
    _save_agent_state()

    changed = _reconcile_workflow_step_agents()

    assert changed is False
    assert agent_metadata["grace-step-bot"]["status"] == "running"


# ---------------------------------------------------------------------------
# Weekly review template runnable end-to-end
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_weekly_review_workflow_runs_end_to_end(client, tmp_workflows_file):
    """POST /workflows/weekly-review/run materialises the template and runs it.

    This proves the live demo flow: the user asks to run "weekly-review" by
    its short alias and the API resolves it to the built-in template, saves
    it as a runnable workflow, and kicks off all three step agents.
    """
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.wait = AsyncMock(return_value=0)

    active: dict = {}

    async def fake_spawn(body):
        active[body.name] = mock_proc

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active):
        async with client as c:
            r = await c.post("/api/workflows/weekly-review/run")
            assert r.status_code == 200
            body = r.json()
            assert body["workflow"]["id"] == "builtin-weekly-review"
            assert body["workflow"]["name"] == "Weekly review"

            await _finish_background_runs()

            status_r = await c.get("/api/workflows/builtin-weekly-review/status")
            assert status_r.status_code == 200
            wf = status_r.json()["workflow"]
            assert wf["status"] == "done"
            assert all(s["status"] == "done" for s in wf["steps"])


@pytest.mark.asyncio
async def test_weekly_review_step_agents_all_resolve(client, tmp_workflows_file):
    """All three step agents (closed-this-week, still-open, write-the-review)
    are resolvable from the template and run in dependency order."""
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.wait = AsyncMock(return_value=0)

    active: dict = {}

    async def fake_spawn(body):
        active[body.name] = mock_proc

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active):
        async with client as c:
            # Use the full template id this time
            r = await c.post("/api/workflows/builtin-weekly-review/run")
            assert r.status_code == 200
            steps = r.json()["workflow"]["steps"]
            agent_names = [s["agent_name"] for s in steps]
            assert agent_names == ["closed-this-week", "still-open", "write-the-review"]
            # Steps must depend on the previous one so they run in order
            assert steps[0]["depends_on"] == []
            assert steps[1]["depends_on"] == ["step-1"]
            assert steps[2]["depends_on"] == ["step-2"]

            await _finish_background_runs()

            status_r = await c.get("/api/workflows/builtin-weekly-review/status")
            wf = status_r.json()["workflow"]
            for step in wf["steps"]:
                assert step["status"] == "done", f"{step['agent_name']} did not resolve"


# ---------------------------------------------------------------------------
# A failed step stops everything that needs it
# ---------------------------------------------------------------------------


def _graph(**parents):
    return [
        {"id": k, "agent_name": k, "prompt": "go", "depends_on": list(v)} for k, v in parents.items()
    ]


async def _run_graph(steps, *, fail=(), missing=(), rename=None, ended=None):
    """Run steps with fake agents. Returns (started names, finished workflow)."""
    from datetime import datetime, timezone
    from services.workflows import create_workflow, run_workflow

    started: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        step = body.name
        started.append(step)
        body.name = (rename or {}).get(step, step)
        if step in (ended or {}):
            metadata[body.name] = {
                "status": ended[step],
                "spawned_at": datetime.now(timezone.utc).isoformat(),
            }
        elif step not in missing:
            active[body.name] = MagicMock(wait=AsyncMock(), returncode=int(step in fail))
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        wf = await run_workflow(create_workflow("Graph", steps)["id"])
    return started, wf


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps,expected_started,blocked",
    [
        (_graph(A="", B="A", C="B"), ["A"], {"B": "A", "C": "A"}),
        # C must not start just because an unrelated branch keeps the run going.
        (_graph(A="", B="A", C="B", X="", Y="X"), ["A", "X", "Y"], {"B": "A", "C": "A"}),
        # One good parent is not enough.
        (_graph(A="", X="", J="AX", K="J"), ["A", "X"], {"J": "A", "K": "A"}),
    ],
)
async def test_failed_step_blocks_everything_that_needs_it(
    tmp_workflows_file, steps, expected_started, blocked
):
    started, wf = await _run_graph(steps, fail={"A"})
    assert started == expected_started
    assert wf["status"] == "failed"
    by_id = {s["id"]: s for s in wf["steps"]}
    assert {k: by_id[k].get("blocked_by") for k in blocked} == blocked
    assert all(by_id[k]["status"] == "skipped" for k in blocked)
    assert all(by_id[k]["status"] == "done" for k in expected_started if k != "A")
    assert {s["id"]: s["blocked_by"] for s in wf["run_history"][-1]["steps"] if s["blocked_by"]} == blocked


@pytest.mark.asyncio
async def test_step_with_no_agent_to_be_found_is_unknown_not_done_or_failed(tmp_workflows_file):
    started, wf = await _run_graph(_graph(M="", N="M"), missing={"M"})
    assert started == ["M"]
    assert [s["status"] for s in wf["steps"]] == ["interrupted", "skipped"]
    assert wf["status"] == "interrupted"
    assert "could not confirm" in wf["steps"][0]["error"].lower()


@pytest.mark.asyncio
async def test_an_unknown_result_next_to_a_failure_still_needs_a_check(tmp_workflows_file):
    """Something may still be working, so the sweep must not call it cancelled."""
    _, wf = await _run_graph(_graph(M="", A=""), missing={"M"}, fail={"A"})
    assert wf["status"] == "interrupted"
    assert [s["status"] for s in wf["steps"]] == ["interrupted", "failed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status,result", [("completed", "done"), ("failed", "failed"), ("cancelled", "failed")])
async def test_step_that_ended_before_we_looked_uses_its_recorded_result(tmp_workflows_file, status, result):
    _, wf = await _run_graph(_graph(M=""), ended={"M": status})
    assert wf["status"] == result


@pytest.mark.asyncio
async def test_result_from_an_earlier_agent_with_the_same_name_does_not_count(tmp_workflows_file):
    from services.workflows import create_workflow, run_workflow

    old = {"M": {"status": "completed", "spawned_at": "2026-01-01T00:00:00+00:00"}}
    with patch("routers.agents.spawn_agent", new=AsyncMock()), \
         patch("routers.agents.active_agents", {}), \
         patch("routers.agents.agent_metadata", old):
        wf = await run_workflow(create_workflow("Old", _graph(M=""))["id"])
    assert wf["status"] == "interrupted"


@pytest.mark.asyncio
async def test_step_is_followed_under_the_name_it_was_started_with(tmp_workflows_file):
    _, wf = await _run_graph(_graph(A="", B="A"), fail={"A"}, rename={"A": "A-rx9z"})
    assert [s["status"] for s in wf["steps"]] == ["failed", "skipped"]
    assert "exited" in wf["steps"][0]["error"]


BAD_GRAPHS = {
    "empty": ([], []),
    "duplicate": ([{"id": "A", "agent_name": "a", "prompt": ""}, {"id": "A", "agent_name": "b", "prompt": ""}], ["A"]),
    "unknown": (_graph(A="", B="Z"), ["B", "Z"]),
    "self": (_graph(A="A"), ["A"]),
    "circular": (_graph(S="", U="V", V="U", W="V"), ["U", "V"]),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", BAD_GRAPHS)
async def test_impossible_plans_are_refused_and_name_the_steps(client, tmp_workflows_file, kind):
    steps, named = BAD_GRAPHS[kind]
    async with client as c:
        created = await c.post("/api/workflows", json={"name": "Bad", "steps": steps})
        assert created.status_code == 422, created.text
        assert all(name in created.json()["detail"] for name in named)
        assert not tmp_workflows_file.exists()

        good = (await c.post("/api/workflows", json={"name": "Good", "steps": _graph(A="")})).json()["workflow"]
        before = tmp_workflows_file.read_bytes()
        updated = await c.put(f"/api/workflows/{good['id']}", json={"name": "Bad", "steps": steps})
        assert updated.status_code == 422
        assert tmp_workflows_file.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", BAD_GRAPHS)
async def test_impossible_plan_saved_earlier_is_refused_without_rewriting_it(client, tmp_workflows_file, kind):
    steps, _ = BAD_GRAPHS[kind]
    tmp_workflows_file.write_text(json.dumps({"old": {
        "id": "old", "name": "Old", "steps": steps, "status": "pending",
        "created_at": "2026-01-01T00:00:00+00:00", "completed_at": None,
    }}))
    before = tmp_workflows_file.read_bytes()
    with patch("routers.agents.spawn_agent", new_callable=AsyncMock) as spawn:
        async with client as c:
            r = await c.post("/api/workflows/old/run")
    assert r.status_code == 422, r.text
    spawn.assert_not_awaited()
    assert tmp_workflows_file.read_bytes() == before


# ---------------------------------------------------------------------------
# One run at a time, and no lost or damaged workflows
# ---------------------------------------------------------------------------


@pytest.fixture
def held_agent():
    """A fake agent that keeps working until released."""
    import asyncio

    release = asyncio.Event()
    started: list[str] = []
    active: dict = {}

    async def fake_spawn(body):
        started.append(body.name)
        active[body.name] = MagicMock(wait=release.wait, returncode=0)
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), patch("routers.agents.active_agents", active):
        yield started, release


@pytest.mark.asyncio
async def test_a_running_workflow_cannot_be_started_changed_or_deleted(client, tmp_workflows_file, held_agent):
    import asyncio

    started, release = held_agent
    async with client as c:
        wf = (await c.post("/api/workflows", json={"name": "One", "steps": _graph(A="", B="A")})).json()["workflow"]
        url = f"/api/workflows/{wf['id']}"
        first, second = await asyncio.gather(c.post(f"{url}/run"), c.post(f"{url}/run"))
        assert sorted([first.status_code, second.status_code]) == [200, 409]
        await asyncio.sleep(0.02)
        assert (await c.put(url, json={"name": "New", "steps": _graph(Z="")})).status_code == 409
        assert (await c.delete(url)).status_code == 409
        assert (await c.post(f"{url}/run?start_again=true")).status_code == 409
        assert started == ["A"]

        release.set()
        await _finish_background_runs()
        assert started == ["A", "B"]
        assert (await c.get(f"{url}/status")).json()["workflow"]["status"] == "done"
        assert (await c.post(f"{url}/run")).status_code == 200
        await _finish_background_runs()
        assert started == ["A", "B", "A", "B"]
        assert len((await c.get(f"{url}/runs")).json()["runs"]) == 2
        assert (await c.delete(url)).status_code == 200


@pytest.mark.asyncio
async def test_a_template_keeps_its_past_runs(client, tmp_workflows_file, held_agent):
    _, release = held_agent
    release.set()
    async with client as c:
        for _ in range(2):
            assert (await c.post("/api/workflows/daily-standup/run")).status_code == 200
            await _finish_background_runs()
        assert len((await c.get("/api/workflows/builtin-daily-standup/runs")).json()["runs"]) == 2


def test_two_saves_at_once_both_survive(tmp_workflows_file):
    from concurrent.futures import ThreadPoolExecutor
    from services.workflows import create_workflow, list_workflows

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: create_workflow(f"W{i}", _graph(A="")), range(40)))
    assert len(list_workflows()) == 40


@pytest.mark.asyncio
async def test_damaged_workflows_are_kept_and_nothing_runs(tmp_workflows_file):
    from services.damaged_files import DamagedFileError, start_fresh
    from services.workflows import create_workflow, list_workflows, run_workflow

    tmp_workflows_file.write_text('{"mine": {"id": "mi')
    for attempt in (list_workflows, lambda: create_workflow("New", _graph(A=""))):
        with pytest.raises(DamagedFileError):
            attempt()
    with patch("routers.agents.spawn_agent", new_callable=AsyncMock) as spawn:
        with pytest.raises(DamagedFileError):
            await run_workflow("builtin-daily-standup")
    spawn.assert_not_awaited()
    kept = list(tmp_workflows_file.parent.glob("workflows.json.corrupt.*"))
    assert [k.read_text() for k in kept] == ['{"mine": {"id": "mi']

    from routers.agents import _reconcile_workflow_step_agents, agent_metadata
    with patch.dict(agent_metadata, {"s": {"status": "running", "workflow_run_id": "mine"}}, clear=True):
        assert _reconcile_workflow_step_agents() is False
        assert agent_metadata["s"]["status"] == "running"

    assert start_fresh("workflows.json")
    assert list_workflows() == []


@pytest.mark.asyncio
async def test_a_run_with_an_unknown_ending_asks_before_running_again(client, tmp_workflows_file):
    """Both a missing agent and a launch that timed out."""
    for error in (None, TimeoutError()):
        with patch("routers.agents.spawn_agent", new=AsyncMock(side_effect=error)), \
             patch("routers.agents.active_agents", {}), patch("routers.agents.agent_metadata", {}):
            c = client if error is None else httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )
            async with c:
                wf = (await c.post("/api/workflows", json={"name": "U", "steps": _graph(A="")})).json()["workflow"]
                url = f"/api/workflows/{wf['id']}"
                assert (await c.post(f"{url}/run")).status_code == 200
                await _finish_background_runs()
                assert (await c.get(f"{url}/status")).json()["workflow"]["status"] == "interrupted"
                asked = await c.post(f"{url}/run")
                assert asked.status_code == 409 and "Agents tab" in asked.json()["detail"]
                assert (await c.post(f"{url}/run?start_again=true")).status_code == 200
                await _finish_background_runs()


@pytest.mark.asyncio
async def test_a_leftover_process_from_an_earlier_run_does_not_finish_a_step(tmp_workflows_file):
    from services.workflows import create_workflow, run_workflow

    old = MagicMock(wait=AsyncMock(), returncode=0)
    with patch("routers.agents.spawn_agent", new=AsyncMock()), \
         patch("routers.agents.active_agents", {"A": old}), patch("routers.agents.agent_metadata", {}):
        wf = await run_workflow(create_workflow("Old", _graph(A="", B="A"))["id"])
    assert [s["status"] for s in wf["steps"]] == ["interrupted", "skipped"]


@pytest.mark.asyncio
async def test_repeating_a_run_request_does_not_run_it_twice(client, tmp_workflows_file, held_agent):
    started, release = held_agent
    release.set()
    async with client as c:
        wf = (await c.post("/api/workflows", json={"name": "R", "steps": _graph(A="")})).json()["workflow"]
        url = f"/api/workflows/{wf['id']}/run?request_id=press-1"
        first = (await c.post(url)).json()
        await _finish_background_runs()
        assert (await c.post(url)).json() == first
        await _finish_background_runs()
    assert started == ["A"]


# ---------------------------------------------------------------------------
# Wave 3A: Release 2B, 2C, 2E, 3A, 3B, 3C, 3D, 3E tests
# ---------------------------------------------------------------------------


def _init_git_repo_with_worktree(tmp_path: Path) -> tuple[Path, Path, str, str]:
    import subprocess

    def _git(cwd: Path, *args: str) -> str:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    repo = tmp_path / "sample_repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    base_sha = _git(repo, "rev-parse", "HEAD")

    branch = "worktree-plan-run"
    wt = tmp_path / "wt_run"
    _git(repo, "worktree", "add", "-b", branch, str(wt), base_sha)
    return repo, wt, branch, base_sha


@pytest.mark.asyncio
async def test_four_facts_old_automation_vs_plan_verification_gating(tmp_workflows_file):
    from services.workflows import (
        create_plan_workflow,
        create_workflow,
        run_plan_workflow,
        run_workflow,
    )

    mock_proc = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        active[body.name] = mock_proc
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
        }
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        legacy = create_workflow("Legacy Standup", [{"agent_name": "standup-bot", "prompt": "summarize"}])
        legacy_done = await run_workflow(legacy["id"])
        step0 = legacy_done["steps"][0]
        assert legacy_done["status"] == "done"
        assert step0["status"] == "done"
        assert step0["finished"] is True
        assert step0["verified"] == "not_verified"
        assert step0["reviewed"] == "not_applicable"
        assert step0["approved"] == "not_applicable"

        # Plan workflow step whose agent exits 0 but fails verification must block downstream steps.
        plan_wf = create_plan_workflow(
            {
                "name": "Verified Plan",
                "execution_mode": "one_stage_at_a_time",
                "steps": [
                    {
                        "id": "verify_step",
                        "name": "Verify",
                        "agent_name": "plan-verify",
                        "prompt": "run tests",
                        "role": "tester",
                        "check_type": "test_pass",
                        "depends_on": [],
                        "edits_files": False,
                        "creates_task": False,
                        "requires_verification": True,
                        "requires_review": False,
                        "requires_human_approval": False,
                    },
                    {
                        "id": "next_step",
                        "name": "Summarize",
                        "agent_name": "plan-next",
                        "prompt": "summarize verified work",
                        "role": "researcher",
                        "check_type": "sources_cited",
                        "depends_on": ["verify_step"],
                        "edits_files": False,
                        "creates_task": False,
                        "requires_verification": False,
                        "requires_review": False,
                        "requires_human_approval": False,
                    },
                ],
            }
        )

        failed_run = await run_plan_workflow(
            plan_wf["id"],
            approved_stage_id="verify_step",
            verify_fn=lambda step, meta, ctx: (False, "pytest exited 1"),
        )
        by_id = {s["id"]: s for s in failed_run["steps"]}
        assert by_id["verify_step"]["finished"] is True
        assert by_id["verify_step"]["verified"] == "failed"
        assert by_id["verify_step"]["status"] == "failed"
        assert by_id["next_step"]["status"] in ("pending", "skipped")

        # Attempting to advance to next_step when verify_step failed must be refused.
        from services.workflows import WorkflowPlanError
        with pytest.raises(WorkflowPlanError):
            await run_plan_workflow(
                plan_wf["id"],
                run_id=failed_run["run_id"],
                approved_stage_id="next_step",
            )


@pytest.mark.asyncio
async def test_shared_worktree_out_of_scope_files_and_proof_invalidation(tmp_workflows_file, tmp_path):
    import subprocess
    from services.workflows import (
        create_plan_workflow,
        invalidate_stale_proofs_on_tree_change,
        run_plan_workflow,
    )

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path)
    mock_proc = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
    active: dict = {}
    metadata: dict = {}
    seen_spawns: list = []

    plan_wf = create_plan_workflow(
        {
            "name": "Scoped Feature",
            "execution_mode": "one_stage_at_a_time",
            "steps": [
                {
                    "id": "implement",
                    "name": "Implement",
                    "agent_name": "scoped-impl",
                    "prompt": "edit src/app.py",
                    "role": "implementer",
                    "check_type": "implementation",
                    "depends_on": [],
                    "edits_files": True,
                    "creates_task": False,
                    "requires_verification": False,
                    "requires_review": False,
                    "requires_human_approval": False,
                    "files": ["src/app.py"],
                },
                {
                    "id": "verify",
                    "name": "Verify",
                    "agent_name": "scoped-verify",
                    "prompt": "check src/app.py",
                    "role": "tester",
                    "check_type": "verification_pass",
                    "depends_on": ["implement"],
                    "edits_files": False,
                    "creates_task": False,
                    "requires_verification": True,
                    "requires_review": False,
                    "requires_human_approval": False,
                },
            ],
        }
    )

    verify_saw_uncommitted = {"saw": False}

    async def fake_spawn_in_scope(body):
        seen_spawns.append(body)
        active[body.name] = mock_proc
        if body.workflow_step_id == "implement":
            # Leave an uncommitted edit in src/app.py so Verify sees exact worktree contents.
            (wt / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        elif body.workflow_step_id == "verify":
            wt_to_read = Path(body.reuse_worktree_path)
            verify_saw_uncommitted["saw"] = (
                (wt_to_read / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
            )
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "base_sha": base_sha,
            "locks": list(body.locks or []),
        }
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn_in_scope), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        r1 = await run_plan_workflow(
            plan_wf["id"],
            approved_stage_id="implement",
            repo_path=str(repo),
            worktree_path=str(wt),
            branch_name=branch,
            base_sha=base_sha,
        )
        assert r1["status"] == "waiting_for_stage_approval"
        assert seen_spawns[0].keep_worktree is True
        assert seen_spawns[0].locks == ["src/app.py"]

        r2 = await run_plan_workflow(
            plan_wf["id"],
            run_id=r1["run_id"],
            approved_stage_id="verify",
            verify_fn=lambda step, meta, ctx: True,
        )
        assert verify_saw_uncommitted["saw"] is True
        assert seen_spawns[1].reuse_worktree_path == str(wt)
        by_id = {s["id"]: s for s in r2["steps"]}
        assert by_id["verify"]["verified"] == "passed"

    # Proof invalidation when a repair alters uncommitted files or head_sha.
    (wt / "src" / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
    invalidated = invalidate_stale_proofs_on_tree_change(r2["steps"], worktree_path=wt, base_sha=base_sha)
    assert "verify" in invalidated
    by_id_after = {s["id"]: s for s in r2["steps"]}
    assert by_id_after["verify"]["verified"] == "not_verified"

    # Out-of-scope edits (modified, added, deleted, renamed, symlink escaping worktree) pause for approval.
    outside_target = tmp_path / "outside_secret.txt"
    outside_target.write_text("secret\n", encoding="utf-8")

    async def fake_spawn_out_of_scope(body):
        active[body.name] = mock_proc
        (wt / "src" / "other.py").write_text("OTHER = 99\n", encoding="utf-8")
        (wt / "src" / "added_unlisted.py").write_text("NEW = 1\n", encoding="utf-8")
        (wt / "tests" / "test_app.py").unlink()
        (wt / "src" / "escape_link").symlink_to(outside_target)
        subprocess.run(["git", "-C", str(wt), "mv", "src/app.py", "src/renamed_app.py"], check=True)
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "base_sha": base_sha,
            "locks": list(body.locks or []),
        }
        return {"result": "ok"}

    plan_wf2 = create_plan_workflow(
        {
            "name": "Out of Scope Check",
            "execution_mode": "one_stage_at_a_time",
            "steps": [
                {
                    "id": "implement",
                    "name": "Implement",
                    "agent_name": "oos-impl",
                    "prompt": "edit src/app.py",
                    "role": "implementer",
                    "check_type": "implementation",
                    "depends_on": [],
                    "edits_files": True,
                    "creates_task": False,
                    "requires_verification": False,
                    "requires_review": False,
                    "requires_human_approval": False,
                    "files": ["src/app.py"],
                }
            ],
        }
    )

    with patch("routers.agents.spawn_agent", new=fake_spawn_out_of_scope), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        oos_run = await run_plan_workflow(
            plan_wf2["id"],
            approved_stage_id="implement",
            repo_path=str(repo),
            worktree_path=str(wt),
            branch_name=branch,
            base_sha=base_sha,
        )

    step_impl = oos_run["steps"][0]
    assert step_impl["status"] == "waiting_for_file_approval"
    assert oos_run["status"] in ("waiting_for_file_approval", "waiting_for_approval")
    flagged_paths = {item["path"] for item in step_impl["out_of_scope_files"]}
    assert "src/other.py" in flagged_paths
    assert "src/added_unlisted.py" in flagged_paths
    assert "tests/test_app.py" in flagged_paths
    assert "src/renamed_app.py" in flagged_paths
    assert "src/escape_link" in flagged_paths


@pytest.mark.asyncio
async def test_overlapping_file_steps_serialize_instead_of_running_simultaneously(tmp_workflows_file):
    import asyncio
    from services.workflows import create_workflow, run_workflow

    wf = create_workflow(
        "Overlap Serialization",
        [
            {"id": "s1", "agent_name": "a1", "prompt": "edit shared", "files": ["src/shared.py"]},
            {"id": "s2", "agent_name": "a2", "prompt": "edit wildcard", "files": ["src/*.py"]},
            {"id": "s3", "agent_name": "a3", "prompt": "edit docs", "files": ["docs/guide.md"]},
        ],
    )

    running_overlap = 0
    max_overlap = 0
    parallel_with_docs = False
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        nonlocal running_overlap, max_overlap, parallel_with_docs
        is_src = body.name in ("a1", "a2")
        if is_src:
            running_overlap += 1
            max_overlap = max(max_overlap, running_overlap)
        if body.name == "a3" and running_overlap >= 1:
            parallel_with_docs = True

        async def _wait():
            nonlocal running_overlap
            await asyncio.sleep(0.03)
            if body.name == "a3" and running_overlap >= 1:
                nonlocal parallel_with_docs
                parallel_with_docs = True
            if is_src:
                running_overlap -= 1
            return 0

        active[body.name] = MagicMock(returncode=0, wait=_wait)
        metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        done = await run_workflow(wf["id"])

    assert done["status"] == "done"
    assert max_overlap == 1
    assert parallel_with_docs is True


@pytest.mark.asyncio
async def test_step_waits_for_review_and_follows_renamed_repair_agent(tmp_workflows_file, tmp_path):
    import asyncio
    import services.review_gate as rg
    from services.workflows import create_plan_workflow, get_workflow_run, run_plan_workflow

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path)
    reviews_dir = tmp_path / "reviews"

    plan_wf = create_plan_workflow(
        {
            "name": "Reviewed Feature",
            "execution_mode": "one_stage_at_a_time",
            "steps": [
                {
                    "id": "implement",
                    "name": "Implement",
                    "agent_name": "rev-builder",
                    "prompt": "implement change",
                    "role": "implementer",
                    "check_type": "implementation",
                    "depends_on": [],
                    "edits_files": True,
                    "creates_task": False,
                    "requires_verification": False,
                    "requires_review": True,
                    "requires_human_approval": False,
                    "files": ["src/app.py"],
                }
            ],
        }
    )

    active: dict = {}
    metadata: dict = {}
    review_started = asyncio.Event()
    repair_started = asyncio.Event()
    review_gate_event = asyncio.Event()
    repair_done_event = asyncio.Event()

    async def fake_spawn(body):
        active[body.name] = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "locks": ["src/app.py"],
        }
        return {"result": "ok"}

    review_calls: list[str] = []

    async def fake_run_review(agent_name: str, *, force: bool = False):
        review_calls.append(agent_name)
        rec = rg.create_or_load_record(repo_path=repo, branch_name=branch)
        if len(review_calls) == 1:
            rec["state"] = "reviewing"
            rg.save_record(rec)
            review_started.set()
            await review_gate_event.wait()
            # Transition to revising under a new repair agent name!
            repair_name = "rev-builder-to-claude"
            active[repair_name] = MagicMock(returncode=0, wait=repair_done_event.wait)
            metadata[repair_name] = {
                "status": "running",
                "spawned_at": "2099-01-01T00:00:01+00:00",
                "repo_path": str(repo),
                "worktree_path": str(wt),
                "branch_name": branch,
                "worktree_branch": branch,
                "base_sha": base_sha,
                "locks": ["src/app.py"],
            }
            rec["state"] = "revising"
            rec["revisions_used"] = 1
            rec["latest_agent"] = repair_name
            repair_started.set()
            rg.save_record(rec)
            return rec
        rec["state"] = "approved"
        rec["latest_agent"] = agent_name
        rg.save_record(rec)
        return rec

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("routers.agent_reviews.run_review_for_agent", new=fake_run_review):
        task = asyncio.create_task(
            run_plan_workflow(
                plan_wf["id"],
                approved_stage_id="implement",
                repo_path=str(repo),
                worktree_path=str(wt),
                branch_name=branch,
                base_sha=base_sha,
            )
        )
        await asyncio.wait_for(review_started.wait(), 5)
        # Builder finished, review is pending -> step MUST still be waiting, not done!
        assert not task.done()
        review_gate_event.set()
        await asyncio.wait_for(repair_started.wait(), 5)
        # Repair agent is still running -> step MUST still be waiting!
        assert not task.done()
        metadata["rev-builder-to-claude"]["status"] = "completed"
        repair_done_event.set()
        finished_run = await task

    assert review_calls == ["rev-builder", "rev-builder-to-claude"]
    step = finished_run["steps"][0]
    assert step["status"] == "done"
    assert step["finished"] is True
    assert step["reviewed"] == "accepted"
    attempt_agents = [a["agent_name"] for a in step["attempts"]]
    assert attempt_agents == ["rev-builder", "rev-builder-to-claude"]

    # Exhausted repairs -> step transitions to waiting_for_person!
    plan_wf_exhaust = create_plan_workflow(
        {
            "name": "Exhausted Repairs",
            "execution_mode": "one_stage_at_a_time",
            "steps": [
                {
                    "id": "implement",
                    "name": "Implement",
                    "agent_name": "exhaust-builder",
                    "prompt": "implement",
                    "role": "implementer",
                    "check_type": "implementation",
                    "depends_on": [],
                    "edits_files": True,
                    "creates_task": False,
                    "requires_verification": False,
                    "requires_review": True,
                    "requires_human_approval": False,
                    "files": ["src/app.py"],
                }
            ],
        }
    )

    async def fake_exhausted_review(agent_name: str, *, force: bool = False):
        rec = rg.create_or_load_record(repo_path=repo, branch_name=branch)
        rec["state"] = "needs_you"
        rec["reason"] = "Revision limit reached (2)."
        rg.save_record(rec)
        return rec

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("routers.agent_reviews.run_review_for_agent", new=fake_exhausted_review):
        exhaust_res = await run_plan_workflow(
            plan_wf_exhaust["id"],
            approved_stage_id="implement",
            repo_path=str(repo),
            worktree_path=str(wt),
            branch_name=branch,
            base_sha=base_sha,
        )

    assert exhaust_res["steps"][0]["status"] == "waiting_for_person"
    assert exhaust_res["steps"][0]["reviewed"] == "changes_needed"
    assert exhaust_res["status"] in ("waiting_for_person", "waiting_for_approval")
    assert get_workflow_run(exhaust_res["run_id"]) is not None


@pytest.mark.asyncio
async def test_friends_review_blind_parallel_same_head_and_three_round_cap(tmp_workflows_file, tmp_path):
    import asyncio
    from services.plan_workflow_templates import get_plan_workflow_template
    from services.workflows import create_plan_workflow, run_friends_review_workflow

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path)
    tpl = get_plan_workflow_template("friends_review")
    assert tpl is not None
    tpl["steps"][0]["provider"] = "claude"
    tpl["steps"][1]["provider"] = "gemini"
    tpl["steps"][3]["files"] = ["src/app.py"]
    wf = create_plan_workflow(tpl)

    prompts_by_step: list[tuple[str, str]] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        step_id = body.workflow_step_id or ""
        prompts_by_step.append((step_id, body.prompt))
        if step_id == "review_b":
            # Delay review_b slightly so review_a finishes first; review_b must STILL not see review_a's findings.
            await asyncio.sleep(0.02)
        summary = (
            "FINDING_FROM_REVIEWER_A: null check missing"
            if step_id == "review_a"
            else "FINDING_FROM_REVIEWER_B: edge case missing"
            if step_id == "review_b"
            else "CONFIRMED_BLOCKING: 1 issue remains"
        )
        active[body.name] = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "summary": summary,
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "base_sha": base_sha,
            "locks": list(body.locks or []),
        }
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        result = await run_friends_review_workflow(
            wf["id"],
            repo_path=str(repo),
            worktree_path=str(wt),
            branch_name=branch,
            base_sha=base_sha,
            triage_has_blocking_fn=lambda round_num, meta_map: True,
            verify_fn=lambda step, meta, ctx: True,
            review_fn=lambda step, meta, ctx: True,
        )

    # Neither blind reviewer prompt may contain the other's findings!
    for sid, prompt_text in prompts_by_step:
        if sid == "review_a":
            assert "FINDING_FROM_REVIEWER_B" not in prompt_text
        elif sid == "review_b":
            assert "FINDING_FROM_REVIEWER_A" not in prompt_text
        elif sid == "sort_findings":
            assert "FINDING_FROM_REVIEWER_A" in prompt_text
            assert "FINDING_FROM_REVIEWER_B" in prompt_text

    # Must stop after 3 rounds and pause for the person!
    assert result["rounds_completed"] == 3
    assert result["status"] in ("waiting_for_person", "waiting_for_approval")
    assert result["pause_reason"] == "max_rounds_reached"


@pytest.mark.asyncio
async def test_start_records_try_ids_late_attempt_ignored_and_optimistic_concurrency_409(
    client, tmp_workflows_file, tmp_path
):
    from types import SimpleNamespace
    from services import start_records as sr
    from services.workflows import (
        StaleWorkflowRevisionError,
        apply_step_attempt_result,
        create_plan_workflow,
        record_step_attempt_start,
        update_definition,
    )

    found_agents: dict = {}
    with patch("routers.agents.agent_metadata", found_agents), \
         patch("routers.agents.active_agents", {}):
        claim = sr.claim("workflow:try-test", run_id="run-111")
        assert claim.kind == "new"
        start = claim.start

        async def fake_spawn_dead_no_result(body):
            found_agents[body.name] = {
                "status": "running",
                "pid": 2**22 + 7,
                "spawned_at": sr._now().isoformat(),
            }
            return {}

        with patch("routers.agents.spawn_agent", new=fake_spawn_dead_no_result):
            await start.spawn(
                SimpleNamespace(name="step-worker"),
                run_id="run-111",
                step_id="implement",
                attempt_id="att-1",
            )

        # Read-only inspect_start_key creates no new lock file and distinguishes "interrupted"
        lock_file = sr.path().with_name(f".{sr.path().name}.lock")
        if lock_file.exists():
            lock_file.unlink()
        inspected = sr.inspect_start_key("workflow:try-test", pid_alive_fn=lambda pid: False)
        assert not lock_file.exists()
        assert inspected["state"] == "interrupted"
        assert inspected["interrupted_agents"] == ["step-worker"]
        assert inspected["agents"][0]["run_id"] == "run-111"
        assert inspected["agents"][0]["step_id"] == "implement"
        assert inspected["agents"][0]["attempt_id"] == "att-1"

        # Once agent_metadata has a confirmed terminal result, inspect_start_key reports "finished".
        found_agents["step-worker"]["status"] = "completed"
        inspected_done = sr.inspect_start_key("workflow:try-test", pid_alive_fn=lambda pid: False)
        assert inspected_done["state"] == "finished"
        start.finish()

    # Late result from an older attempt_id is ignored.
    wf = create_plan_workflow(
        {
            "name": "Try Isolation",
            "execution_mode": "one_stage_at_a_time",
            "steps": [
                {
                    "id": "implement",
                    "name": "Implement",
                    "agent_name": "try-agent",
                    "prompt": "do work",
                    "role": "implementer",
                    "check_type": "implementation",
                    "depends_on": [],
                    "edits_files": True,
                    "creates_task": False,
                    "requires_verification": False,
                    "requires_review": False,
                    "requires_human_approval": False,
                    "files": ["src/a.py"],
                }
            ],
        }
    )
    record_step_attempt_start(wf["id"], "implement", attempt_id="att-old", agent_name="try-agent-1")
    record_step_attempt_start(wf["id"], "implement", attempt_id="att-new", agent_name="try-agent-2")
    ignored = apply_step_attempt_result(
        wf["id"],
        "implement",
        attempt_id="att-old",
        status="failed",
        error="late failure from att-old",
    )
    assert ignored["applied"] is False
    assert ignored["step"]["current_attempt_id"] == "att-new"
    assert ignored["step"]["status"] == "running"

    applied = apply_step_attempt_result(
        wf["id"],
        "implement",
        attempt_id="att-new",
        status="done",
        head_sha="abc1234",
    )
    assert applied["applied"] is True
    assert applied["step"]["status"] == "done"
    assert len(applied["step"]["attempts"]) == 2

    # Optimistic concurrency revision check refuses stale writes with HTTP 409 + current state.
    current_rev = applied["workflow"]["revision"]
    with pytest.raises(StaleWorkflowRevisionError):
        update_definition(wf["id"], "Renamed", wf["steps"], expected_revision=current_rev - 1)

    async with client as c:
        stale_r = await c.put(
            f"/api/workflows/{wf['id']}",
            json={
                "name": "Stale Save",
                "steps": [{"agent_name": "a", "prompt": "p"}],
                "expected_revision": current_rev - 1,
            },
        )
        assert stale_r.status_code == 409
        assert stale_r.json()["detail"]["current"]["revision"] == current_rev


@pytest.mark.asyncio
async def test_startup_recovery_single_engine_lock_interrupted_vs_live_reattach(tmp_workflows_file, tmp_path):
    import fcntl
    import os
    from services import run_limits
    from services.workflows import (
        _changing,
        create_plan_workflow,
        get_workflow,
        recover_workflows_on_startup,
    )

    # 1. Pre-launch, dead-PID, and pre-result-save workflows become "interrupted" and never auto-restart.
    wf_dead = create_plan_workflow(
        {
            "name": "Interrupted On Crash",
            "execution_mode": "one_stage_at_a_time",
            "steps": [
                {
                    "id": "implement",
                    "name": "Implement",
                    "agent_name": "dead-pid-agent",
                    "prompt": "edit",
                    "role": "implementer",
                    "check_type": "implementation",
                    "depends_on": [],
                    "edits_files": True,
                    "creates_task": False,
                    "requires_verification": True,
                    "requires_review": False,
                    "requires_human_approval": False,
                    "files": ["src/a.py"],
                }
            ],
        }
    )
    with _changing() as data:
        data[wf_dead["id"]]["status"] = "running"
        data[wf_dead["id"]]["steps"][0]["status"] = "running"
        data[wf_dead["id"]]["steps"][0]["current_agent_name"] = "dead-pid-agent"

    # 2. Live-PID workflow reattaches the running agent and starts NOTHING new.
    wf_live = create_plan_workflow(
        {
            "name": "Still Working Across Restart",
            "execution_mode": "one_stage_at_a_time",
            "steps": [
                {
                    "id": "implement",
                    "name": "Implement",
                    "agent_name": "live-pid-agent",
                    "prompt": "edit",
                    "role": "implementer",
                    "check_type": "implementation",
                    "depends_on": [],
                    "edits_files": True,
                    "creates_task": False,
                    "requires_verification": False,
                    "requires_review": False,
                    "requires_human_approval": False,
                    "files": ["src/b.py"],
                },
                {
                    "id": "verify",
                    "name": "Verify",
                    "agent_name": "verify-should-not-start",
                    "prompt": "verify",
                    "role": "tester",
                    "check_type": "verification_pass",
                    "depends_on": ["implement"],
                    "edits_files": False,
                    "creates_task": False,
                    "requires_verification": True,
                    "requires_review": False,
                    "requires_human_approval": False,
                },
            ],
        }
    )
    summary = run_limits.build_run_limits_summary(workflow_id=wf_live["id"], workflow_version=1)
    run_limits.create_agreed_run(
        "run-live-1",
        agreed_summary_digest=summary["summary_digest"],
        workflow_id=wf_live["id"],
        workflow_version=1,
    )
    rsv = run_limits.may_i_start_agent(
        "run-live-1",
        caller_kind="workflow_step",
        agent_name="live-pid-agent",
        provider="claude",
        pid=os.getpid(),
    )
    assert rsv["allowed"] is True
    with _changing() as data:
        data[wf_live["id"]]["status"] = "running"
        data[wf_live["id"]]["current_run_id"] = "run-live-1"
        data[wf_live["id"]]["steps"][0]["status"] = "running"
        data[wf_live["id"]]["steps"][0]["current_agent_name"] = "live-pid-agent"
        data[wf_live["id"]]["active_run"] = {
            "run_id": "run-live-1",
            "workflow_id": wf_live["id"],
            "workflow_version": 1,
            "status": "running",
            "execution_mode": "until_done",
            "steps_snapshot": data[wf_live["id"]]["steps"],
        }

    # Simulate overlapping engine holding background_work.lock in another process.
    lock_path = tmp_path / "background_work.lock"
    spawn_mock = AsyncMock()
    with patch("routers.agents.spawn_agent", new=spawn_mock):
        with patch("services.workflows._is_background_lock_held_by_other_process", return_value=True):
            skipped = await recover_workflows_on_startup()
            assert skipped["skipped"] is True

        def fake_is_live(name: str) -> bool:
            return name == "live-pid-agent"

        with patch("services.spawn_isolation._agent_process_is_live", side_effect=fake_is_live):
            rec_res = await recover_workflows_on_startup()

    spawn_mock.assert_not_awaited()
    assert rec_res["skipped"] is False
    dead_after = get_workflow(wf_dead["id"])
    assert dead_after["status"] == "interrupted"
    assert dead_after["steps"][0]["status"] == "interrupted"

    live_after = get_workflow(wf_live["id"])
    assert live_after["steps"][0]["status"] == "running"
    assert live_after["steps"][0]["reattached_after_restart"] is True
    assert live_after["steps"][1]["status"] == "pending"
    lim_after = run_limits.get_run("run-live-1")
    assert lim_after["status"] == "paused_after_restart_working"
    assert [w["name"] for w in lim_after["working_agents"]] == ["live-pid-agent"]
    _ = lock_path
    _ = fcntl


@pytest.mark.asyncio
async def test_plan_templates_versioning_duplicate_archive_and_portability_endpoints(
    client, tmp_workflows_file
):
    async with client as c:
        # Legacy automations stay at exact 10.
        legacy_r = await c.get("/api/workflows/templates")
        assert legacy_r.status_code == 200
        assert len(legacy_r.json()["templates"]) == 10

        # Plan templates live at their own endpoint.
        plan_tpl_r = await c.get("/api/workflows/plan-templates")
        assert plan_tpl_r.status_code == 200
        tpls = plan_tpl_r.json()["templates"]
        tpl_ids = {t["id"] for t in tpls}
        assert {
            "quick_change",
            "fix_a_bug",
            "feature_development",
            "research",
            "release_readiness",
            "friends_review",
        } <= tpl_ids

        # Unknown fields or removing base human approval are refused with 422.
        bad_field_r = await c.post(
            "/api/workflows/plan",
            json={"name": "Bad", "unknown_extra": True, "steps": []},
        )
        assert bad_field_r.status_code == 422

        feat_tpl = next(t for t in tpls if t["id"] == "feature_development")
        stripped_approval = json.loads(json.dumps(feat_tpl))
        stripped_approval["base_template_id"] = "feature_development"
        for s in stripped_approval["steps"]:
            s["requires_human_approval"] = False
            s.pop("approval_kind", None)
        stripped_approval["requires_human_approval"] = False
        bad_approval_r = await c.post("/api/workflows/plan", json=stripped_approval)
        assert bad_approval_r.status_code == 422

        # Create valid Quick change plan workflow.
        qc_tpl = json.loads(json.dumps(next(t for t in tpls if t["id"] == "quick_change")))
        qc_tpl["steps"][0]["files"] = ["src/app.py"]
        qc_tpl["steps"][1]["files"] = ["tests/test_app.py"]
        created_r = await c.post("/api/workflows/plan", json=qc_tpl)
        assert created_r.status_code == 200
        wf = created_r.json()["workflow"]
        assert wf["version"] == 1

        # Start stage 1 so an active run locks version 1.
        mock_proc = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
        active: dict = {}
        metadata: dict = {}

        async def fake_spawn(body):
            active[body.name] = mock_proc
            metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
            return {"result": "ok"}

        with patch("routers.agents.spawn_agent", new=fake_spawn), \
             patch("routers.agents.active_agents", active), \
             patch("routers.agents.agent_metadata", metadata):
            run_r = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={"approved_stage_id": "implement"},
            )
            assert run_r.status_code == 200
            await _finish_background_runs()

        run_id = run_r.json()["run"]["run_id"]
        run_state = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
        assert run_state["workflow_version"] == 1
        assert run_state["steps"][0]["status"] == "done"

        # Editing the workflow bumps version to 2 for future runs without mutating the active run!
        edited_payload = json.loads(json.dumps(qc_tpl))
        edited_payload["steps"][0]["prompt"] = "Updated prompt for version 2"
        put_r = await c.put(f"/api/workflows/{wf['id']}", json=edited_payload)
        assert put_r.status_code == 200
        assert put_r.json()["workflow"]["version"] == 2

        still_v1 = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
        assert still_v1["workflow_version"] == 1
        assert still_v1["steps_snapshot"][0]["prompt"] != "Updated prompt for version 2"

        # Upgrading active run without confirm_active_change=True is refused (409).
        no_confirm_r = await c.post(
            f"/api/workflows/runs/{run_id}/upgrade-version",
            json={"confirm_active_change": False},
        )
        assert no_confirm_r.status_code == 409

        # With confirm_active_change=True, active run upgrades to v2 and clears affected step proof!
        yes_confirm_r = await c.post(
            f"/api/workflows/runs/{run_id}/upgrade-version",
            json={"confirm_active_change": True},
        )
        assert yes_confirm_r.status_code == 200
        upgraded_run = yes_confirm_r.json()["run"]
        assert upgraded_run["workflow_version"] == 2
        assert upgraded_run["steps"][0]["status"] == "pending"
        assert upgraded_run["steps"][0]["finished"] is False

        # Duplicate creates an independent copy at version 1 with empty run_history.
        dup_r = await c.post(f"/api/workflows/{wf['id']}/duplicate")
        assert dup_r.status_code == 200
        dup_wf = dup_r.json()["workflow"]
        assert dup_wf["id"] != wf["id"]
        assert dup_wf["version"] == 1
        assert dup_wf.get("run_history", []) == []

        # Archive keeps past runs accessible while blocking new runs.
        arch_r = await c.post(f"/api/workflows/{dup_wf['id']}/archive")
        assert arch_r.status_code == 200
        assert arch_r.json()["workflow"]["archived"] is True
        runs_after_arch = await c.get(f"/api/workflows/{dup_wf['id']}/runs")
        assert runs_after_arch.status_code == 200

        # Export reusable flags sensitive paths until acknowledged, then instantiates cleanly.
        dirty_wf = json.loads(json.dumps(qc_tpl))
        dirty_wf["custom_instructions"] = "Always check /Users/alice/secret-repo first"
        exp_blocked = await c.post(
            "/api/workflows/export-reusable",
            json={"workflow": dirty_wf, "acknowledged_warnings": False},
        )
        assert exp_blocked.status_code == 422
        assert exp_blocked.json()["detail"]["warnings"]

        exp_ok = await c.post(
            "/api/workflows/export-reusable",
            json={"workflow": dirty_wf, "acknowledged_warnings": True},
        )
        assert exp_ok.status_code == 200
        exported = exp_ok.json()["reusable_workflow"]
        assert "files" not in exported["steps"][0]

        inst_r = await c.post(
            "/api/workflows/instantiate-reusable",
            json={
                "saved_workflow": exported,
                "project_inputs": {
                    "test_command": "pytest -q",
                    "app_folder": "api",
                    "target_branch": "main",
                    "pass_criteria": "0 failures",
                },
            },
        )
        assert inst_r.status_code == 200
        assert inst_r.json()["workflow"]["project_inputs"]["app_folder"] == "api"


@pytest.mark.asyncio
async def test_one_stage_at_a_time_server_enforced_and_reuses_existing_task(client, tmp_workflows_file):
    from services.plan_workflow_templates import get_plan_workflow_template

    tpl = get_plan_workflow_template("quick_change")
    assert tpl is not None
    tpl["steps"][0]["files"] = ["src/app.py"]
    tpl["steps"][1]["files"] = ["tests/test_app.py"]

    spawned_steps: list[tuple[str, Optional[str]]] = []
    created_tasks: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned_steps.append((body.workflow_step_id, body.task_id))
        active[body.name] = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        return {"result": "ok"}

    def fake_task_creator(step, wf, run):
        tid = f"created-task-{step['id']}"
        created_tasks.append(tid)
        return tid

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("services.workflows._default_create_stage_task", side_effect=fake_task_creator):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=tpl)).json()["workflow"]

            # Direct start without approved_stage_id is refused.
            no_approval = await c.post(f"/api/workflows/{wf['id']}/run", json={})
            assert no_approval.status_code in (409, 422)
            assert spawned_steps == []

            # Stage 1 runs with existing linked task "task-existing-42" and creates ZERO duplicate tasks!
            r1 = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "approved_stage_id": "implement",
                    "existing_task_ids": {"implement": "task-existing-42"},
                },
            )
            assert r1.status_code == 200
            run_id = r1.json()["run"]["run_id"]
            await _finish_background_runs()

            assert spawned_steps == [("implement", "task-existing-42")]
            assert created_tasks == []

            run_after_s1 = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert run_after_s1["status"] == "waiting_for_stage_approval"
            assert run_after_s1["steps"][0]["status"] == "done"
            assert run_after_s1["steps"][1]["status"] == "pending"

            # Direct second call without a new stage approval (or replaying stage 1) CANNOT start stage 2!
            replay_s1 = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={"run_id": run_id, "approved_stage_id": "implement"},
            )
            assert replay_s1.status_code == 409
            no_s2 = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={"run_id": run_id},
            )
            assert no_s2.status_code in (409, 422)
            assert len(spawned_steps) == 1


@pytest.mark.asyncio
async def test_until_done_limits_60m_hard_stop_confirmed_stop_approvals_and_merge_block(
    client, tmp_workflows_file, tmp_path, monkeypatch
):
    import asyncio
    import routers.agents as agents_mod
    import services.native_approval as na_mod
    from services import run_limits
    from services.remote_access import REMOTE_REQUEST_CTX
    from services.workflows import check_and_enforce_run_clock

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path)
    (wt / "src" / "app.py").write_text("VALUE = 10\n", encoding="utf-8")
    import subprocess
    subprocess.run(["git", "-C", str(wt), "add", "src/app.py"], check=True)
    subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat: update value"], check=True)
    head_sha = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    plan_payload = {
        "name": "Until Done Feature",
        "execution_mode": "one_stage_at_a_time",
        "requires_human_approval": True,
        "steps": [
            {
                "id": "implement",
                "name": "Implement",
                "agent_name": "ud-builder",
                "prompt": "implement feature",
                "role": "implementer",
                "check_type": "implementation",
                "depends_on": [],
                "provider": "claude",
                "edits_files": True,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
                "files": ["src/app.py"],
            }
        ],
    }

    hold_builder = asyncio.Event()
    active: dict = {}

    async def fake_spawn(body):
        proc = MagicMock(pid=424242, returncode=None, wait=hold_builder.wait)
        active[body.name] = proc
        agents_mod.agent_metadata[body.name] = {
            "name": body.name,
            "status": "running",
            "pid": 424242,
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "isolation": "worktree",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "workflow_run_id": body.workflow_run_id,
            "locks": ["src/app.py"],
        }
        return {"result": "ok", "pid": 424242}

    try:
        with patch("routers.agents.spawn_agent", new=fake_spawn), \
             patch("routers.agents.active_agents", active):
            async with client as c:
                wf = (await c.post("/api/workflows/plan", json=plan_payload)).json()["workflow"]

                # Missing agreed_summary_digest is refused!
                no_digest = await c.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={"execution_mode": "until_done"},
                )
                assert no_digest.status_code == 409

                sum_r = await c.get(f"/api/workflows/{wf['id']}/limits-summary")
                assert sum_r.status_code == 200
                summary = sum_r.json()["summary"]

                # Two Start clicks begin only ONE run.
                s1, s2 = await asyncio.gather(
                    c.post(
                        f"/api/workflows/{wf['id']}/run",
                        json={
                            "execution_mode": "until_done",
                            "agreed_summary_digest": summary["summary_digest"],
                            "repo_path": str(repo),
                            "worktree_path": str(wt),
                            "branch_name": branch,
                            "base_sha": base_sha,
                        },
                    ),
                    c.post(
                        f"/api/workflows/{wf['id']}/run",
                        json={
                            "execution_mode": "until_done",
                            "agreed_summary_digest": summary["summary_digest"],
                            "repo_path": str(repo),
                            "worktree_path": str(wt),
                            "branch_name": branch,
                            "base_sha": base_sha,
                        },
                    ),
                )
                assert sorted([s1.status_code, s2.status_code]) == [200, 409]
                winner = s1 if s1.status_code == 200 else s2
                run_id = winner.json()["run"]["run_id"]
                await asyncio.sleep(0.05)

                # GET /api/workflows/active-runs returns ActiveWorkflowRun shape.
                ar_r = await c.get("/api/workflows/active-runs")
                assert ar_r.status_code == 200
                active_runs = ar_r.json()["runs"]
                assert any(r["run_id"] == run_id for r in active_runs)
                ar_entry = next(r for r in active_runs if r["run_id"] == run_id)
                for required_key in (
                    "run_id",
                    "workflow_id",
                    "workflow_name",
                    "status",
                    "current_step_name",
                    "current_provider",
                    "active_elapsed_seconds",
                    "max_active_minutes",
                    "starts_used",
                    "max_starts",
                    "repairs_used",
                    "max_repair_rounds",
                    "billing_mode",
                    "max_spend_usd",
                    "unconfirmed_agents",
                    "pending_final_approval",
                ):
                    assert required_key in ar_entry

                # Pause and Resume endpoints work and freeze active clock while paused.
                pause_r = await c.post(f"/api/workflows/runs/{run_id}/pause", json={})
                assert pause_r.status_code == 200
                assert pause_r.json()["run"]["status"] == "paused"

                resume_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
                assert resume_r.status_code == 200
                assert resume_r.json()["run"]["status"] == "running"

                # AI/agent header cannot request a limit raise (403).
                ai_raise = await c.post(
                    f"/api/workflows/runs/{run_id}/raise-limit-request",
                    headers={"X-YourOS-Agent": " sneaky-bot "},
                    json={"field": "max_starts", "new_value": 15},
                )
                assert ai_raise.status_code == 403

                # Control phone can request a limit raise and fires one deduplicated alert.
                tok = REMOTE_REQUEST_CTX.set(
                    {
                        "is_remote": True,
                        "device_id": "dev-phone-1",
                        "device_label": "Tori iPhone",
                        "permission": "control",
                    }
                )
                try:
                    phone_raise = await c.post(
                        f"/api/workflows/runs/{run_id}/raise-limit-request",
                        json={"field": "max_starts", "new_value": 15},
                    )
                    assert phone_raise.status_code == 200
                    raise_req = phone_raise.json()["request"]

                    # Control phone CANNOT approve the limit raise (Mac-only -> 403)!
                    phone_approve = await c.post(
                        f"/api/workflows/runs/{run_id}/approve-limit-raise",
                        json={
                            "request_id": raise_req["request_id"],
                            "field": "max_starts",
                            "new_value": 15,
                        },
                    )
                    assert phone_approve.status_code == 403
                finally:
                    REMOTE_REQUEST_CTX.reset(tok)

                # Local Mac approves the limit raise using strict native approval (never 5m exception).
                na_mod._exception = ("review.override", 9999999999.0, 9999999999.0)
                auth_calls: list[str] = []
                monkeypatch.setattr(
                    na_mod,
                    "_authenticate",
                    lambda reason: (auth_calls.append(reason) or True),
                )
                mac_approve = await c.post(
                    f"/api/workflows/runs/{run_id}/approve-limit-raise",
                    json={
                        "request_id": raise_req["request_id"],
                        "field": "max_starts",
                        "new_value": 15,
                    },
                )
                assert mac_approve.status_code == 200
                assert len(auth_calls) == 1
                assert run_limits.get_run(run_id)["limits"]["max_starts"] == 15

                # Let builder finish so the run awaits final approval at head_sha.
                resume_after_raise = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
                assert resume_after_raise.status_code == 200
                agents_mod.agent_metadata["ud-builder"]["status"] = "completed"
                active["ud-builder"].returncode = 0
                hold_builder.set()
                await _finish_background_runs()

                # Merge-and-reap MUST be refused with HTTP 403 before final approval!
                merge_blocked = await c.post(
                    "/api/agents/ud-builder/merge-and-reap",
                    json={
                        "repo_path": str(repo),
                        "branch_name": branch,
                        "worktree_path": str(wt),
                        "target_branch": "main",
                    },
                )
                assert merge_blocked.status_code == 403

                # Plan approval receipt cannot stand in for final approval (403)!
                plan_receipt = await na_mod.authorize_strict(
                    "plan.approve",
                    "Approve plan",
                    run_id=run_id,
                    binding_value=f"{run_id}:{head_sha}",
                )
                wrong_action_r = await c.post(
                    f"/api/workflows/runs/{run_id}/approve-final",
                    json={"head_sha": head_sha, "receipt_id": plan_receipt["receipt_id"]},
                )
                assert wrong_action_r.status_code == 403

                # Valid Mac-only strict final approval tied to run_id:head_sha succeeds!
                final_ok = await c.post(
                    f"/api/workflows/runs/{run_id}/approve-final",
                    json={"head_sha": head_sha},
                )
                assert final_ok.status_code == 200
                assert final_ok.json()["run"]["final_approval"]["head_sha"] == head_sha

        # Test 60m hard stop & confirmed stop keeping "stopping" while PID is still alive!
        wf2 = None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c2:
            wf2 = (await c2.post("/api/workflows/plan", json=plan_payload)).json()["workflow"]
            sum2 = (await c2.get(f"/api/workflows/{wf2['id']}/limits-summary")).json()["summary"]
            hold2 = asyncio.Event()

            async def fake_spawn_2(body):
                active[body.name] = MagicMock(pid=515151, returncode=None, wait=hold2.wait)
                agents_mod.agent_metadata[body.name] = {
                    "name": body.name,
                    "status": "running",
                    "pid": 515151,
                    "spawned_at": "2099-01-01T00:00:00+00:00",
                    "workflow_run_id": body.workflow_run_id,
                }
                return {"result": "ok", "pid": 515151}

            terminated_calls: list[int] = []

            async def fake_term_proc(proc):
                terminated_calls.append(getattr(proc, "pid", 0))
                return True

            with patch("routers.agents.spawn_agent", new=fake_spawn_2), \
                 patch("routers.agents.active_agents", active), \
                 patch("routers.agents_stopping._terminate_with_sigkill_fallback", new=fake_term_proc):
                start2 = await c2.post(
                    f"/api/workflows/{wf2['id']}/run",
                    json={
                        "execution_mode": "until_done",
                        "agreed_summary_digest": sum2["summary_digest"],
                    },
                )
                assert start2.status_code == 200
                run2_id = start2.json()["run"]["run_id"]
                await asyncio.sleep(0.05)

                # Advance clock to 58 minutes -> warning alert emitted once; at 60m -> hard stop terminates active agent!
                base_now = run_limits.get_run(run2_id)["started_at"]
                warn_res = await check_and_enforce_run_clock(run2_id, now=base_now + 58 * 60)
                assert warn_res["warning_due"] is True
                hard_res = await check_and_enforce_run_clock(run2_id, now=base_now + 60 * 60 + 1)
                assert hard_res["hard_stop_due"] is True
                assert 515151 in terminated_calls
                # Worktree file changes are preserved untouched!
                assert (wt / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 10\n"

                # Confirmed stop: while _is_pid_alive returns True, status MUST stay "stopping" naming unconfirmed_agents!
                with patch("routers.agents._is_pid_alive", return_value=True):
                    stop_alive = await c2.post(
                        f"/api/workflows/runs/{run2_id}/stop?poll_timeout_seconds=0.05",
                        json={},
                    )
                    assert stop_alive.status_code == 200
                    assert stop_alive.json()["run"]["status"] == "stopping"
                    assert "ud-builder" in stop_alive.json()["run"]["unconfirmed_agents"]

                # Once _is_pid_alive confirms PID is gone, status transitions to "stopped"!
                with patch("routers.agents._is_pid_alive", return_value=False):
                    stop_dead = await c2.post(
                        f"/api/workflows/runs/{run2_id}/stop?poll_timeout_seconds=0.05",
                        json={},
                    )
                    assert stop_dead.status_code == 200
                    assert stop_dead.json()["run"]["status"] == "stopped"
                    assert stop_dead.json()["run"]["unconfirmed_agents"] == []
                hold2.set()
    finally:
        agents_mod.agent_metadata.pop("ud-builder", None)
        na_mod._exception = None


def test_wave3a_owned_files_have_zero_em_dashes():
    api_dir = Path(__file__).resolve().parent.parent
    for rel in (
        "services/workflows.py",
        "routers/workflows.py",
        "services/start_records.py",
        "routers/agent_reviews.py",
        "routers/agents_finish.py",
        "main.py",
        "tests/test_workflows.py",
        "tests/test_agent_reviews.py",
    ):
        text = (api_dir / rel).read_text(encoding="utf-8")
        assert "\u2014" not in text, f"Found forbidden em-dash in {rel}"


@pytest.mark.asyncio
async def test_feature_development_plan_stage_approval_one_stage_and_until_done(
    client, tmp_workflows_file, tmp_path, monkeypatch
):
    """BLOCKER 2: Non-final Plan stage approval unblocks Implement in one-stage and until-done modes, while final_result stays Mac-only."""
    import services.native_approval as na_mod
    from services.plan_workflow_templates import get_plan_workflow_template

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)

    feat_tpl = get_plan_workflow_template("feature_development")
    assert feat_tpl is not None
    feat_tpl["steps"][2]["files"] = ["src/app.py"]

    spawned: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned.append(str(body.workflow_step_id))
        active[body.name] = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "verification_passed": True,
        }
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        async with client as c:
            # --- Mode A: one_stage_at_a_time ---
            wf = (await c.post("/api/workflows/plan", json=feat_tpl)).json()["workflow"]

            r_res = await c.post(f"/api/workflows/{wf['id']}/run", json={"approved_stage_id": "research"})
            assert r_res.status_code == 200
            run_id = r_res.json()["run"]["run_id"]
            await _finish_background_runs()

            r_plan = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={"run_id": run_id, "approved_stage_id": "plan"},
            )
            assert r_plan.status_code == 200
            await _finish_background_runs()

            run_waiting = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            plan_step = next(s for s in run_waiting["steps"] if s["id"] == "plan")
            assert plan_step["status"] == "waiting_for_approval"
            assert plan_step["approved"] == "pending"

            # Implement cannot start before Plan is approved.
            blocked_impl = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={"run_id": run_id, "approved_stage_id": "implement"},
            )
            assert blocked_impl.status_code == 422

            # AI agent callers cannot approve the Plan stage.
            ai_approve = await c.post(
                f"/api/workflows/runs/{run_id}/approve-stage",
                headers={"X-YourOS-Agent": "sneaky-bot"},
                json={"stage_id": "plan"},
            )
            assert ai_approve.status_code == 403

            # Human approves the Plan stage cleanly via /approve-stage.
            app_res = await c.post(
                f"/api/workflows/runs/{run_id}/approve-stage",
                json={"stage_id": "plan"},
            )
            assert app_res.status_code == 200, app_res.text
            run_after_approve = app_res.json()["run"]
            plan_after = next(s for s in run_after_approve["steps"] if s["id"] == "plan")
            assert plan_after["approved"] == "accepted"
            assert plan_after["status"] == "done"
            assert run_after_approve["status"] == "waiting_for_stage_approval"
            assert "implement" in (run_after_approve.get("next_ready_stage_ids") or [])

            # Implement now proceeds cleanly.
            r_impl = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={"run_id": run_id, "approved_stage_id": "implement"},
            )
            assert r_impl.status_code == 200, r_impl.text
            await _finish_background_runs()
            assert spawned == ["research", "plan", "implement"]

            # Also test approving waiting Plan stage via /run with approved_stage_id="plan"
            # (instead of returning 409).
            spawned.clear()
            wf_reapprove = (await c.post("/api/workflows/plan", json=feat_tpl)).json()["workflow"]
            r1 = await c.post(f"/api/workflows/{wf_reapprove['id']}/run", json={"approved_stage_id": "research"})
            assert r1.status_code == 200
            rid2 = r1.json()["run"]["run_id"]
            await _finish_background_runs()
            r2 = await c.post(
                f"/api/workflows/{wf_reapprove['id']}/run",
                json={"run_id": rid2, "approved_stage_id": "plan"},
            )
            assert r2.status_code == 200
            await _finish_background_runs()
            r2_approve = await c.post(
                f"/api/workflows/{wf_reapprove['id']}/run",
                json={"run_id": rid2, "approved_stage_id": "plan"},
            )
            assert r2_approve.status_code == 200, r2_approve.text
            assert spawned == ["research", "plan"]
            r3 = await c.post(
                f"/api/workflows/{wf_reapprove['id']}/run",
                json={"run_id": rid2, "approved_stage_id": "implement"},
            )
            assert r3.status_code == 200, r3.text
            await _finish_background_runs()
            assert spawned == ["research", "plan", "implement"]

            # --- Mode B: until_done ---
            spawned.clear()
            wf_ud = (await c.post("/api/workflows/plan", json=feat_tpl)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf_ud['id']}/limits-summary")).json()["summary"]
            ud_start = await c.post(
                f"/api/workflows/{wf_ud['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                },
            )
            assert ud_start.status_code == 200
            ud_run_id = ud_start.json()["run"]["run_id"]
            await _finish_background_runs()

            # Stops at Plan for approval; Implement has not run yet.
            assert spawned == ["research", "plan"]
            ud_waiting = (await c.get(f"/api/workflows/runs/{ud_run_id}")).json()["run"]
            assert ud_waiting["status"] == "waiting_for_approval"

            # Approving Plan in until_done mode continues straight through Implement, Verify, Review.
            ud_approve = await c.post(
                f"/api/workflows/runs/{ud_run_id}/approve-stage",
                json={"stage_id": "plan"},
            )
            assert ud_approve.status_code == 200, ud_approve.text
            await _finish_background_runs()
            assert spawned == ["research", "plan", "implement", "verify", "review"]

            ud_final_wait = (await c.get(f"/api/workflows/runs/{ud_run_id}")).json()["run"]
            assert ud_final_wait["pending_final_approval"] is True
            assert ud_final_wait["status"] == "waiting_for_approval"

            # --- Mode C: final_result approval CANNOT be approved via /approve-stage ---
            rel_tpl = get_plan_workflow_template("release_readiness")
            assert rel_tpl is not None
            wf_rel = (await c.post("/api/workflows/plan", json=rel_tpl)).json()["workflow"]
            rel_summary = (await c.get(f"/api/workflows/{wf_rel['id']}/limits-summary")).json()["summary"]
            rel_start = await c.post(
                f"/api/workflows/{wf_rel['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "agreed_summary_digest": rel_summary["summary_digest"],
                },
            )
            assert rel_start.status_code == 200
            rel_run_id = rel_start.json()["run"]["run_id"]
            await _finish_background_runs()
            bad_final_stage = await c.post(
                f"/api/workflows/runs/{rel_run_id}/approve-stage",
                json={"stage_id": "approve"},
            )
            assert bad_final_stage.status_code in (403, 409)


@pytest.mark.asyncio
async def test_resume_actually_restarts_paused_and_limit_raised_workflow_runs(
    client, tmp_workflows_file, monkeypatch
):
    """BLOCKER 4: Resume actually launches remaining stages after pause or limit raise, without double-starting."""
    import asyncio
    import services.native_approval as na_mod

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)

    two_step_payload = {
        "name": "Two Stage Resume Test",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "step_one",
                "name": "Step One",
                "agent_name": "resume-step-one",
                "prompt": "first stage",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "step_two",
                "name": "Step Two",
                "agent_name": "resume-step-two",
                "prompt": "second stage",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": ["step_one"],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    }

    step1_started = asyncio.Event()
    release_step1 = asyncio.Event()
    step2_started = asyncio.Event()
    release_step2 = asyncio.Event()
    spawn_counts: dict[str, int] = {}
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        sid = str(body.workflow_step_id)
        spawn_counts[sid] = spawn_counts.get(sid, 0) + 1
        if sid == "step_one":
            step1_started.set()
            async def _w1():
                await release_step1.wait()
                return 0
            active[body.name] = MagicMock(pid=None, returncode=0, wait=_w1)
            metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        else:
            step2_started.set()
            async def _w2():
                await release_step2.wait()
                return 0
            active[body.name] = MagicMock(pid=None, returncode=0, wait=_w2)
            metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        async with client as c:
            # --- Scenario A: Pause during step 1, step 1 finishes & task exits, then Resume starts step 2 ---
            wf = (await c.post("/api/workflows/plan", json=two_step_payload)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary")).json()["summary"]
            r_start = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                },
            )
            assert r_start.status_code == 200
            run_id = r_start.json()["run"]["run_id"]
            await asyncio.wait_for(step1_started.wait(), 5)

            pause_r = await c.post(f"/api/workflows/runs/{run_id}/pause", json={})
            assert pause_r.status_code == 200
            release_step1.set()
            await _finish_background_runs()

            paused_view = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert paused_view["status"] == "paused"
            assert spawn_counts.get("step_one") == 1
            assert spawn_counts.get("step_two", 0) == 0

            # Resume twice rapidly: step_two must start and only start ONCE.
            res1, res2 = await asyncio.gather(
                c.post(f"/api/workflows/runs/{run_id}/resume", json={}),
                c.post(f"/api/workflows/runs/{run_id}/resume", json={}),
            )
            assert res1.status_code == 200
            assert res2.status_code == 200
            await asyncio.wait_for(step2_started.wait(), 5)
            release_step2.set()
            await _finish_background_runs()

            assert spawn_counts.get("step_two") == 1
            after_resume = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            s2 = next(s for s in after_resume["steps"] if s["id"] == "step_two")
            assert s2["status"] == "done"

            # --- Scenario B: Hit max_starts=1, raise limit on Mac, Resume launches step 2 ---
            spawn_counts.clear()
            step1_started.clear()
            step2_started.clear()
            release_step1.set()
            release_step2.set()

            wf2 = (await c.post("/api/workflows/plan", json=two_step_payload)).json()["workflow"]
            sum2 = (
                await c.get(f"/api/workflows/{wf2['id']}/limits-summary?max_starts=1")
            ).json()["summary"]
            r_start2 = await c.post(
                f"/api/workflows/{wf2['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "max_starts": 1,
                    "agreed_summary_digest": sum2["summary_digest"],
                },
            )
            assert r_start2.status_code == 200
            run_id2 = r_start2.json()["run"]["run_id"]
            await _finish_background_runs()

            assert spawn_counts.get("step_one") == 1
            assert spawn_counts.get("step_two", 0) == 0

            raise_r = await c.post(
                f"/api/workflows/runs/{run_id2}/approve-limit-raise",
                json={"field": "max_starts", "new_value": 3},
            )
            assert raise_r.status_code == 200

            res_after_raise = await c.post(f"/api/workflows/runs/{run_id2}/resume", json={})
            assert res_after_raise.status_code == 200
            await asyncio.wait_for(step2_started.wait(), 5)
            await _finish_background_runs()
            assert spawn_counts.get("step_two") == 1


@pytest.mark.asyncio
async def test_stop_not_overwritten_in_one_stage_mode(client, tmp_workflows_file):
    """BLOCKER 5: Stopping a default one-stage run must stay stopped after background task unwinds."""
    import asyncio
    import routers.agents as agents_mod

    one_stage_payload = {
        "name": "One Stage Stop Safety",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "research",
                "name": "Research",
                "agent_name": "stop-one-stage-agent",
                "prompt": "inspect code",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            }
        ],
    }

    agent_started = asyncio.Event()
    agent_terminated = asyncio.Event()
    active: dict = {}

    async def fake_spawn(body):
        async def _wait_killed():
            await agent_terminated.wait()
            return -15

        proc = MagicMock(pid=626262, returncode=None, wait=_wait_killed)
        active[body.name] = proc
        agents_mod.agent_metadata[body.name] = {
            "name": body.name,
            "status": "running",
            "pid": 626262,
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "workflow_run_id": body.workflow_run_id,
        }
        agent_started.set()
        return {"result": "ok", "pid": 626262}

    async def fake_terminate(proc):
        proc.returncode = -15
        agent_terminated.set()
        return True

    try:
        with patch("routers.agents.spawn_agent", new=fake_spawn), \
             patch("routers.agents.active_agents", active), \
             patch("routers.agents_stopping._terminate_with_sigkill_fallback", new=fake_terminate), \
             patch("routers.agents._is_pid_alive", return_value=False):
            async with client as c:
                wf = (await c.post("/api/workflows/plan", json=one_stage_payload)).json()["workflow"]
                r_start = await c.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={"approved_stage_id": "research"},
                )
                assert r_start.status_code == 200
                run_id = r_start.json()["run"]["run_id"]
                await asyncio.wait_for(agent_started.wait(), 5)

                stop_r = await c.post(
                    f"/api/workflows/runs/{run_id}/stop?poll_timeout_seconds=0.1",
                    json={},
                )
                assert stop_r.status_code == 200
                assert stop_r.json()["run"]["status"] == "stopped"

                # Wait for the background task to unwind completely.
                await _finish_background_runs()

                persisted_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
                assert persisted_run["status"] == "stopped"
                assert persisted_run["stop_requested"] is True

                persisted_wf = (await c.get(f"/api/workflows/{wf['id']}")).json()["workflow"]
                assert persisted_wf["status"] == "stopped"
                assert persisted_wf["active_run"]["status"] == "stopped"
                assert persisted_wf["active_run"]["stop_requested"] is True
    finally:
        agents_mod.agent_metadata.pop("stop-one-stage-agent", None)


@pytest.mark.asyncio
async def test_remote_phone_workflows_list_and_detail_scrub_private_paths(client, tmp_workflows_file):
    """SHOULD 2: GET /api/workflows and GET /api/workflows/{id} scrub private Mac folder paths for view and interact phones."""
    from services.remote_access import REMOTE_REQUEST_CTX
    from services.workflows import _changing

    plan_payload = {
        "name": "Private Path Workflow",
        "execution_mode": "one_stage_at_a_time",
        "custom_instructions": "Check /Users/alice/secret-project/notes.md before editing.",
        "project_inputs": {
            "app_folder": "/Users/alice/secret-project/api",
        },
        "steps": [
            {
                "id": "research",
                "name": "Research",
                "agent_name": "path-research",
                "prompt": "Read /Users/alice/secret-project/README.md",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            }
        ],
    }

    async with client as c:
        wf = (await c.post("/api/workflows/plan", json=plan_payload)).json()["workflow"]
        with _changing() as data:
            data[wf["id"]]["active_run"] = {
                "run_id": "run-secret-1",
                "workflow_id": wf["id"],
                "status": "paused",
                "repo_path": "/Users/alice/secret-project",
                "worktree_path": "/Users/alice/.youros/worktrees/run-secret-1",
                "steps": data[wf["id"]]["steps"],
            }

        # Local Mac still receives full paths.
        local_list = await c.get("/api/workflows")
        assert "/Users/alice/secret-project" in json.dumps(local_list.json())
        local_one = await c.get(f"/api/workflows/{wf['id']}")
        assert "/Users/alice/secret-project" in json.dumps(local_one.json())

        # Remote view and interact phones NEVER see /Users/alice paths.
        for perm in ("view", "interact"):
            tok = REMOTE_REQUEST_CTX.set(
                {
                    "is_remote": True,
                    "device_id": f"dev-{perm}",
                    "device_label": "Tori iPhone",
                    "permission": perm,
                }
            )
            try:
                list_r = await c.get("/api/workflows")
                assert list_r.status_code == 200
                assert "/Users/alice" not in json.dumps(list_r.json())

                detail_r = await c.get(f"/api/workflows/{wf['id']}")
                assert detail_r.status_code == 200
                assert "/Users/alice" not in json.dumps(detail_r.json())
            finally:
                REMOTE_REQUEST_CTX.reset(tok)


@pytest.mark.asyncio
async def test_refused_until_done_start_leaves_no_ghost_run_in_run_limits(client, tmp_workflows_file):
    """SHOULD 6: A refused start must never leave a ghost running record in run_limits blocking Start again."""
    from services import run_limits, start_records as sr

    payload = {
        "name": "Ghost Limit Check",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "research",
                "name": "Research",
                "agent_name": "ghost-check-agent",
                "prompt": "inspect",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            }
        ],
    }

    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        active[body.name] = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=payload)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary")).json()["summary"]

            # Seed an unclear start_records entry so the first start without start_again is refused.
            with sr._records() as data:
                data["active"][f"workflow:{wf['id']}"] = {
                    "id": "stale-start-id",
                    "started_at": sr._now().isoformat(),
                    "owner": "previous-process",
                    "owner_pid": 99999999,
                    "owner_began": "",
                    "phase": "started",
                    "agents": {
                        "launch-1": {
                            "name": "ghost-check-agent",
                            "state": "launching",
                            "at": sr._now().isoformat(),
                        }
                    },
                }

            refused = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                },
            )
            assert refused.status_code == 409

            # run_limits must NOT contain any ghost running record for this workflow!
            ghost_runs = [
                r for r in run_limits.list_runs() if r.get("workflow_id") == wf["id"]
            ]
            assert ghost_runs == []

            # Clicking "Start again" (start_again=true) must now succeed cleanly!
            retry_ok = await c.post(
                f"/api/workflows/{wf['id']}/run?start_again=true",
                json={
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                },
            )
            assert retry_ok.status_code == 200, retry_ok.text
            await _finish_background_runs()


@pytest.mark.asyncio
async def test_resume_after_time_limit_runs_interrupted_step_and_downstream_stages(
    client, tmp_workflows_file, monkeypatch
):
    """R2 BLOCKER 2a: Hitting time limit resets the interrupted step to pending so Resume runs it and downstream steps."""
    import asyncio
    import time as time_mod
    import routers.agents as agents_mod
    import services.native_approval as na_mod
    from services.workflows import check_and_enforce_run_clock

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)

    two_step = {
        "name": "Time Limit Resume Pipeline",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "step_one",
                "name": "Step One",
                "agent_name": "tl-step-one",
                "prompt": "first stage",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "step_two",
                "name": "Step Two",
                "agent_name": "tl-step-two",
                "prompt": "second stage",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": ["step_one"],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    }

    step1_started = asyncio.Event()
    step1_killed = asyncio.Event()
    spawn_counts: dict[str, int] = {}
    active: dict = {}

    async def fake_spawn(body):
        sid = str(body.workflow_step_id)
        spawn_counts[sid] = spawn_counts.get(sid, 0) + 1
        if sid == "step_one" and spawn_counts[sid] == 1:
            async def _wait_killed():
                await step1_killed.wait()
                return -15
            proc = MagicMock(pid=717171, returncode=None, wait=_wait_killed)
            active[body.name] = proc
            agents_mod.agent_metadata[body.name] = {
                "name": body.name,
                "status": "running",
                "pid": 717171,
                "spawned_at": "2099-01-01T00:00:00+00:00",
                "workflow_run_id": body.workflow_run_id,
            }
            step1_started.set()
            return {"result": "ok", "pid": 717171}

        active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        agents_mod.agent_metadata[body.name] = {
            "name": body.name,
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "workflow_run_id": body.workflow_run_id,
        }
        return {"result": "ok"}

    async def fake_terminate(proc):
        proc.returncode = -15
        step1_killed.set()
        return True

    try:
        with patch("routers.agents.spawn_agent", new=fake_spawn), \
             patch("routers.agents.active_agents", active), \
             patch("routers.agents_stopping._terminate_with_sigkill_fallback", new=fake_terminate):
            async with client as c:
                wf = (await c.post("/api/workflows/plan", json=two_step)).json()["workflow"]
                summary = (
                    await c.get(f"/api/workflows/{wf['id']}/limits-summary?max_active_minutes=5")
                ).json()["summary"]
                start_r = await c.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={
                        "execution_mode": "until_done",
                        "max_active_minutes": 5,
                        "agreed_summary_digest": summary["summary_digest"],
                    },
                )
                assert start_r.status_code == 200
                run_id = start_r.json()["run"]["run_id"]
                await asyncio.wait_for(step1_started.wait(), 5)

                # Trigger the 5-minute time limit hard stop while step_one is active.
                clock = await check_and_enforce_run_clock(run_id, now=time_mod.time() + 400.0)
                assert clock["hard_stop_due"] is True
                await _finish_background_runs()

                paused_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
                assert paused_run["status"] == "limit_reached"
                s1 = next(s for s in paused_run["steps"] if s["id"] == "step_one")
                s2 = next(s for s in paused_run["steps"] if s["id"] == "step_two")
                assert s1["status"] == "pending"
                assert s2["status"] == "pending"

                # Raise the time limit on Mac and click Resume.
                raise_r = await c.post(
                    f"/api/workflows/runs/{run_id}/approve-limit-raise",
                    json={"field": "max_active_minutes", "new_value": 30},
                )
                assert raise_r.status_code == 200, raise_r.text

                resume_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
                assert resume_r.status_code == 200, resume_r.text
                await _finish_background_runs()

                final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
                assert spawn_counts.get("step_one") == 2
                assert spawn_counts.get("step_two") == 1
                assert next(s for s in final_run["steps"] if s["id"] == "step_one")["status"] == "done"
                assert next(s for s in final_run["steps"] if s["id"] == "step_two")["status"] == "done"
    finally:
        for name in ("tl-step-one", "tl-step-two"):
            agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_pause_and_resume_while_waiting_for_approval_restores_waiting_status(
    client, tmp_workflows_file
):
    """R2 BLOCKER 2b: Pausing and resuming a run waiting for human approval restores waiting status and unblocks next action."""
    from services import run_limits
    from services.plan_workflow_templates import get_plan_workflow_template

    feat_tpl = get_plan_workflow_template("feature_development")
    assert feat_tpl is not None
    feat_tpl["steps"][2]["files"] = ["src/app.py"]

    spawned: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned.append(str(body.workflow_step_id))
        active[body.name] = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "verification_passed": True,
        }
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        async with client as c:
            # Case A: one_stage_at_a_time waiting between stage 1 (research) and stage 2 (plan).
            wf1 = (await c.post("/api/workflows/plan", json=feat_tpl)).json()["workflow"]
            r1 = await c.post(f"/api/workflows/{wf1['id']}/run", json={"approved_stage_id": "research"})
            assert r1.status_code == 200
            rid1 = r1.json()["run"]["run_id"]
            await _finish_background_runs()

            p1 = await c.post(f"/api/workflows/runs/{rid1}/pause", json={})
            assert p1.status_code == 200
            assert p1.json()["run"]["status"] == "paused"

            res1 = await c.post(f"/api/workflows/runs/{rid1}/resume", json={})
            assert res1.status_code == 200, res1.text
            assert res1.json()["run"]["status"] == "waiting_for_approval"
            stored1 = (await c.get(f"/api/workflows/runs/{rid1}")).json()["run"]
            assert stored1["status"] == "waiting_for_stage_approval"

            # Starting the next stage ('plan') works without 422.
            r2 = await c.post(
                f"/api/workflows/{wf1['id']}/run",
                json={"approved_stage_id": "plan"},
            )
            assert r2.status_code == 200, r2.text
            assert r2.json()["run"]["run_id"] == rid1
            await _finish_background_runs()

            # Case B: Pausing while 'plan' is waiting for human approval, then resuming.
            p2 = await c.post(f"/api/workflows/runs/{rid1}/pause", json={})
            assert p2.status_code == 200
            assert p2.json()["run"]["status"] == "paused"

            res2 = await c.post(f"/api/workflows/runs/{rid1}/resume", json={})
            assert res2.status_code == 200, res2.text
            assert res2.json()["run"]["status"] == "waiting_for_approval"
            stored2 = (await c.get(f"/api/workflows/runs/{rid1}")).json()["run"]
            assert stored2["status"] == "waiting_for_approval"

            # Approving 'plan' and starting 'implement' works cleanly afterward.
            app2 = await c.post(f"/api/workflows/runs/{rid1}/approve-stage", json={"stage_id": "plan"})
            assert app2.status_code == 200, app2.text
            r3 = await c.post(
                f"/api/workflows/{wf1['id']}/run",
                json={"approved_stage_id": "implement"},
            )
            assert r3.status_code == 200, r3.text
            await _finish_background_runs()
            assert spawned == ["research", "plan", "implement"]

            # Case C: until_done paused while 'plan' is waiting for human approval.
            spawned.clear()
            wf2 = (await c.post("/api/workflows/plan", json=feat_tpl)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf2['id']}/limits-summary")).json()["summary"]
            ud = await c.post(
                f"/api/workflows/{wf2['id']}/run",
                json={"execution_mode": "until_done", "agreed_summary_digest": summary["summary_digest"]},
            )
            assert ud.status_code == 200
            rid2 = ud.json()["run"]["run_id"]
            await _finish_background_runs()
            assert spawned == ["research", "plan"]

            await c.post(f"/api/workflows/runs/{rid2}/pause", json={})
            res_ud = await c.post(f"/api/workflows/runs/{rid2}/resume", json={})
            assert res_ud.status_code == 200, res_ud.text
            assert res_ud.json()["run"]["status"] == "waiting_for_approval"
            stored_ud = (await c.get(f"/api/workflows/runs/{rid2}")).json()["run"]
            assert stored_ud["status"] == "waiting_for_approval"
            assert run_limits.get_run(rid2)["status"] == "waiting_for_approval"

            app_ud = await c.post(f"/api/workflows/runs/{rid2}/approve-stage", json={"stage_id": "plan"})
            assert app_ud.status_code == 200, app_ud.text
            await _finish_background_runs()
            assert spawned == ["research", "plan", "implement", "verify", "review"]


@pytest.mark.asyncio
async def test_parallel_stages_pause_one_finishes_resume_while_other_running_starts_downstream(
    client, tmp_workflows_file
):
    """R2 BLOCKER 2c: Resuming while one parallel stage already finished paused and the other is still running starts downstream."""
    import asyncio

    parallel_payload = {
        "name": "Parallel Pause Resume Test",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "branch_a",
                "name": "Branch A",
                "agent_name": "par-branch-a",
                "prompt": "parallel branch A",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "branch_b",
                "name": "Branch B",
                "agent_name": "par-branch-b",
                "prompt": "parallel branch B",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "merge_step",
                "name": "Merge Step",
                "agent_name": "par-merge-step",
                "prompt": "combine branch A and branch B",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": ["branch_a", "branch_b"],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    }

    a_started = asyncio.Event()
    b_started = asyncio.Event()
    release_a = asyncio.Event()
    release_b = asyncio.Event()
    merge_started = asyncio.Event()
    spawn_counts: dict[str, int] = {}
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        sid = str(body.workflow_step_id)
        spawn_counts[sid] = spawn_counts.get(sid, 0) + 1
        if sid == "branch_a":
            a_started.set()
            async def _wa():
                await release_a.wait()
                return 0
            active[body.name] = MagicMock(pid=None, returncode=0, wait=_wa)
            metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        elif sid == "branch_b":
            b_started.set()
            async def _wb():
                await release_b.wait()
                return 0
            active[body.name] = MagicMock(pid=None, returncode=0, wait=_wb)
            metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        else:
            merge_started.set()
            active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
            metadata[body.name] = {"status": "completed", "spawned_at": "2099-01-01T00:00:00+00:00"}
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=parallel_payload)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary")).json()["summary"]
            start_r = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={"execution_mode": "until_done", "agreed_summary_digest": summary["summary_digest"]},
            )
            assert start_r.status_code == 200
            run_id = start_r.json()["run"]["run_id"]

            await asyncio.wait_for(a_started.wait(), 5)
            await asyncio.wait_for(b_started.wait(), 5)

            # 1. Pause while both parallel stages are running.
            pause_r = await c.post(f"/api/workflows/runs/{run_id}/pause", json={})
            assert pause_r.status_code == 200

            # 2. branch_a finishes while paused (persisting paused status into the runner task).
            release_a.set()
            for _ in range(50):
                cur = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
                sa = next(s for s in cur["steps"] if s["id"] == "branch_a")
                if sa["status"] == "done":
                    break
                await asyncio.sleep(0.02)
            assert sa["status"] == "done"

            # 3. Resume while branch_b is STILL running.
            resume_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert resume_r.status_code == 200
            assert resume_r.json()["run"]["status"] == "running"

            # 4. Now branch_b finishes. Status must NOT flip back to paused, and merge_step must run!
            release_b.set()
            await asyncio.wait_for(merge_started.wait(), 5)
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert final_run["status"] != "paused"
            assert spawn_counts.get("merge_step") == 1
            assert next(s for s in final_run["steps"] if s["id"] == "merge_step")["status"] == "done"


@pytest.mark.asyncio
async def test_pause_during_review_and_resume_advances_after_review_approved(
    client, tmp_workflows_file, tmp_path
):
    """R3 BLOCKER 1a: Pausing during a review keeps the step resumable and advances when resumed."""
    import asyncio
    from services import review_gate as rg

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path)
    reviews_dir = tmp_path / "reviews-pause-rev"

    wf_payload = {
        "name": "Pause During Review Test",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "implement",
                "name": "Implement",
                "agent_name": "pause-rev-builder",
                "prompt": "implement feature",
                "role": "implementer",
                "check_type": "implementation",
                "depends_on": [],
                "provider": "claude",
                "edits_files": True,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
                "files": ["src/app.py"],
            },
            {
                "id": "verify",
                "name": "Verify",
                "agent_name": "pause-rev-verifier",
                "prompt": "verify feature",
                "role": "tester",
                "check_type": "test_pass",
                "depends_on": ["implement"],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    }

    review_entered = asyncio.Event()
    spawned: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned.append(str(body.workflow_step_id))
        active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
        }
        return {"result": "ok"}

    async def fake_run_review(agent_name: str, *, force: bool = False):
        rec = rg.create_or_load_record(repo_path=repo, branch_name=branch)
        if rec.get("state") != "approved":
            rec["state"] = "reviewing"
            rec["latest_agent"] = agent_name
            rg.save_record(rec)
        review_entered.set()
        return rec

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("routers.agent_reviews.run_review_for_agent", new=fake_run_review):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary")).json()["summary"]
            start_r = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                },
            )
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run"]["run_id"]

            await asyncio.wait_for(review_entered.wait(), 5)

            # Pause while review is actively in progress.
            pause_r = await c.post(f"/api/workflows/runs/{run_id}/pause", json={})
            assert pause_r.status_code == 200, pause_r.text
            await _finish_background_runs()

            paused_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            impl_step = next(s for s in paused_run["steps"] if s["id"] == "implement")
            assert paused_run["status"] == "paused"
            assert impl_step["status"] == "waiting_for_review"
            assert impl_step["reviewed"] == "pending"

            # Resume while review is STILL pending: must stay running and wait cleanly.
            res1 = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res1.status_code == 200, res1.text
            assert res1.json()["run"]["status"] == "running"

            # Pause a second time, then approve the review while paused.
            pause_r2 = await c.post(f"/api/workflows/runs/{run_id}/pause", json={})
            assert pause_r2.status_code == 200, pause_r2.text
            await _finish_background_runs()

            rec = rg.load_record(repo, branch)
            assert rec is not None
            rec["state"] = "approved"
            rg.save_record(rec)

            # Resume after review was approved: implement finishes and downstream verify runs!
            res2 = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res2.status_code == 200, res2.text
            assert res2.json()["run"]["status"] == "running"
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            final_impl = next(s for s in final_run["steps"] if s["id"] == "implement")
            final_verify = next(s for s in final_run["steps"] if s["id"] == "verify")
            assert final_impl["status"] == "done"
            assert final_impl["reviewed"] == "accepted"
            assert final_verify["status"] == "done"
            assert spawned == ["implement", "verify"]
            assert final_run["status"] in ("done", "waiting_for_approval")

            # Also verify one_stage_at_a_time pause during review -> approve -> resume completes stage cleanly.
            spawned.clear()
            review_entered.clear()
            rec_reset = rg.create_or_load_record(repo_path=repo, branch_name=branch)
            rec_reset["state"] = "reviewing"
            rg.save_record(rec_reset)

            wf_one = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
            s1 = await c.post(
                f"/api/workflows/{wf_one['id']}/run",
                json={
                    "execution_mode": "one_stage_at_a_time",
                    "approved_stage_id": "implement",
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                },
            )
            assert s1.status_code == 200, s1.text
            rid_one = s1.json()["run"]["run_id"]
            await asyncio.wait_for(review_entered.wait(), 5)

            p_one = await c.post(f"/api/workflows/runs/{rid_one}/pause", json={})
            assert p_one.status_code == 200, p_one.text
            await _finish_background_runs()

            paused_one = (await c.get(f"/api/workflows/runs/{rid_one}")).json()["run"]
            assert paused_one["status"] == "paused"
            assert next(s for s in paused_one["steps"] if s["id"] == "implement")["status"] == "waiting_for_review"

            rec_ok = rg.load_record(repo, branch)
            assert rec_ok is not None
            rec_ok["state"] = "approved"
            rg.save_record(rec_ok)

            res_one = await c.post(f"/api/workflows/runs/{rid_one}/resume", json={})
            assert res_one.status_code == 200, res_one.text
            assert res_one.json()["run"]["status"] == "running"
            await _finish_background_runs()

            done_one = (await c.get(f"/api/workflows/runs/{rid_one}")).json()["run"]
            impl_one = next(s for s in done_one["steps"] if s["id"] == "implement")
            assert impl_one["status"] == "done"
            assert impl_one["reviewed"] == "accepted"
            assert done_one["status"] == "waiting_for_stage_approval"
            assert "verify" in (done_one.get("next_ready_stage_ids") or [])
            assert spawned == ["implement"]


@pytest.mark.asyncio
async def test_time_limit_during_review_and_resume_after_raise_advances(
    client, tmp_workflows_file, tmp_path, monkeypatch
):
    """R3 BLOCKER 1b: Hitting time limit during a review keeps the step resumable after raising limit."""
    import asyncio
    import services.native_approval as na_mod
    from services import review_gate as rg, run_limits
    from services.workflows import check_and_enforce_run_clock

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path)
    reviews_dir = tmp_path / "reviews-tlimit-rev"

    wf_payload = {
        "name": "Time Limit Review Test",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "implement",
                "name": "Implement",
                "agent_name": "tl-rev-builder",
                "prompt": "implement feature",
                "role": "implementer",
                "check_type": "implementation",
                "depends_on": [],
                "provider": "claude",
                "edits_files": True,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
                "files": ["src/app.py"],
            },
            {
                "id": "verify",
                "name": "Verify",
                "agent_name": "tl-rev-verifier",
                "prompt": "verify feature",
                "role": "tester",
                "check_type": "test_pass",
                "depends_on": ["implement"],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    }

    review_entered = asyncio.Event()
    spawned: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned.append(str(body.workflow_step_id))
        active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
        }
        return {"result": "ok"}

    async def fake_run_review(agent_name: str, *, force: bool = False):
        rec = rg.create_or_load_record(repo_path=repo, branch_name=branch)
        if rec.get("state") != "approved":
            rec["state"] = "reviewing"
            rec["latest_agent"] = agent_name
            rg.save_record(rec)
        review_entered.set()
        return rec

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("routers.agent_reviews.run_review_for_agent", new=fake_run_review):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
            summary = (
                await c.get(f"/api/workflows/{wf['id']}/limits-summary?max_active_minutes=10")
            ).json()["summary"]
            start_r = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "max_active_minutes": 10,
                    "agreed_summary_digest": summary["summary_digest"],
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                },
            )
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run"]["run_id"]

            await asyncio.wait_for(review_entered.wait(), 5)

            # Hit the 10-minute time limit while review is in progress.
            import time

            rl_rec = run_limits.get_run(run_id)
            assert rl_rec is not None
            clock_res = await check_and_enforce_run_clock(
                run_id, now=time.time() + 700.0
            )
            assert clock_res["hard_stop_due"] is True
            await _finish_background_runs()

            limited_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            impl_step = next(s for s in limited_run["steps"] if s["id"] == "implement")
            assert limited_run["status"] == "limit_reached"
            assert impl_step["status"] == "waiting_for_review"
            assert impl_step["reviewed"] == "pending"

            # Review approves while stopped at limit.
            rec = rg.load_record(repo, branch)
            assert rec is not None
            rec["state"] = "approved"
            rg.save_record(rec)

            # Raise time limit and resume.
            raise_r = await c.post(
                f"/api/workflows/runs/{run_id}/approve-limit-raise",
                json={"field": "max_active_minutes", "new_value": 20},
            )
            assert raise_r.status_code == 200, raise_r.text

            res_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res_r.status_code == 200, res_r.text
            assert res_r.json()["run"]["status"] == "running"
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            final_impl = next(s for s in final_run["steps"] if s["id"] == "implement")
            final_verify = next(s for s in final_run["steps"] if s["id"] == "verify")
            assert final_impl["status"] == "done"
            assert final_impl["reviewed"] == "accepted"
            assert final_verify["status"] == "done"
            assert spawned == ["implement", "verify"]


@pytest.mark.asyncio
async def test_parallel_stages_start_limit_one_raise_and_resume_starts_second_stage(
    client, tmp_workflows_file, monkeypatch
):
    """R3 SHOULD 1: Refused parallel stage must not stay in launched set so raising limit and resuming starts it."""
    import asyncio
    import services.native_approval as na_mod

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)

    parallel_payload = {
        "name": "Parallel Start Limit 1 Test",
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "branch_a",
                "name": "Branch A",
                "agent_name": "plim-branch-a",
                "prompt": "parallel branch A",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
            {
                "id": "branch_b",
                "name": "Branch B",
                "agent_name": "plim-branch-b",
                "prompt": "parallel branch B",
                "role": "researcher",
                "check_type": "sources_cited",
                "depends_on": [],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    }

    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = asyncio.Event()
    spawned: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        sid = str(body.workflow_step_id)
        spawned.append(sid)
        if len(spawned) == 1:
            first_started.set()

            async def _wait_first():
                await release_first.wait()
                return 0

            active[body.name] = MagicMock(pid=None, returncode=0, wait=_wait_first)
        else:
            second_started.set()
            active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
        }
        return {"result": "ok"}

    with patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=parallel_payload)).json()["workflow"]
            summary = (
                await c.get(f"/api/workflows/{wf['id']}/limits-summary?max_starts=1")
            ).json()["summary"]
            start_r = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "max_starts": 1,
                    "agreed_summary_digest": summary["summary_digest"],
                },
            )
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run"]["run_id"]

            await asyncio.wait_for(first_started.wait(), 5)
            # Wait for the second parallel stage to be refused by start limit 1.
            for _ in range(50):
                cur = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
                if cur["status"] == "limit_reached":
                    break
                await asyncio.sleep(0.02)
            assert cur["status"] == "limit_reached"
            assert len(spawned) == 1

            # Raise start limit to 2 and resume WHILE the first stage is still running.
            raise_r = await c.post(
                f"/api/workflows/runs/{run_id}/approve-limit-raise",
                json={"field": "max_starts", "new_value": 2},
            )
            assert raise_r.status_code == 200, raise_r.text

            resume_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert resume_r.status_code == 200, resume_r.text
            assert resume_r.json()["run"]["status"] == "running"

            # Release the first stage; the second parallel stage MUST also run and finish.
            release_first.set()
            await asyncio.wait_for(second_started.wait(), 5)
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert sorted(spawned) == ["branch_a", "branch_b"]
            assert all(s["status"] == "done" for s in final_run["steps"])
            assert final_run["status"] in ("done", "waiting_for_approval")


def _commit_worktree_file(wt: Path, rel_path: str, content: str, msg: str) -> str:
    import subprocess

    target = wt / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", rel_path], cwd=str(wt), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=str(wt), check=True, capture_output=True)
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(wt), check=True, capture_output=True, text=True
    )
    return res.stdout.strip()


def _two_stage_reviewed_workflow_payload(name: str, builder_name: str, verifier_name: str) -> dict:
    return {
        "name": name,
        "execution_mode": "one_stage_at_a_time",
        "steps": [
            {
                "id": "implement",
                "name": "Implement",
                "agent_name": builder_name,
                "prompt": "implement feature",
                "role": "implementer",
                "check_type": "implementation",
                "depends_on": [],
                "provider": "claude",
                "edits_files": True,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": True,
                "requires_human_approval": False,
                "files": ["src/app.py"],
            },
            {
                "id": "verify",
                "name": "Verify",
                "agent_name": verifier_name,
                "prompt": "verify feature",
                "role": "tester",
                "check_type": "test_pass",
                "depends_on": ["implement"],
                "provider": "claude",
                "edits_files": False,
                "creates_task": False,
                "requires_verification": False,
                "requires_review": False,
                "requires_human_approval": False,
            },
        ],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("execution_mode", ["until_done", "one_stage_at_a_time"])
async def test_pause_during_review_asking_for_changes_resumes_into_repair_both_modes(
    client, tmp_workflows_file, tmp_path, monkeypatch, execution_mode
):
    """R4 BLOCKER 1 (Case 1): Paused during review that asks for changes -> Resume triggers repair -> approves -> advances."""
    import asyncio
    import threading
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from services.git_receipts import GitReceiptResult
    from services.review_runner import ReviewRunResult

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / f"settings-{execution_mode}.json")
    ss_mod.settings_store.update(
        {
            "review_gate_enabled": True,
            "review_gate_reviewer": "claude",
            "review_gate_max_revisions": 2,
        }
    )

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path / execution_mode)
    reviews_dir = tmp_path / f"reviews-case1-{execution_mode}"
    spec_file = tmp_path / f"plan-case1-{execution_mode}.md"
    spec_file.write_text("# Plan\n\n- [ ] R1: Update VALUE to 2\n", encoding="utf-8")

    wf_payload = _two_stage_reviewed_workflow_payload(
        f"Pause Review Changes {execution_mode}",
        f"c1-builder-{execution_mode}",
        f"c1-verifier-{execution_mode}",
    )

    review_started = threading.Event()
    release_first_review = threading.Event()
    review_calls: list[str] = []
    handoff_calls: list[str] = []
    spawned_steps: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned_steps.append(str(body.workflow_step_id))
        if body.workflow_step_id == "implement":
            _commit_worktree_file(wt, "src/app.py", "VALUE = 1_bad\n", "initial draft")
        active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "name": body.name,
            "status": "completed",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "spec_path": str(spec_file),
            "task": "Update VALUE",
            "workflow_run_id": body.workflow_run_id,
            "locks": ["src/app.py"],
        }
        return {"result": "ok"}

    def fake_verify_receipt(**kwargs):
        return GitReceiptResult(
            verified=True,
            commits=[{"sha": "abc", "subject": "change", "timestamp": "2026-12-31T00:00:00Z"}],
            diff_stat="1 file changed",
            changed_files=["src/app.py"],
            trace_linked=True,
            test_runs=[{"cmd": "pytest -q", "exit_code": 0}],
            missing_reasons=[],
            repo_root=str(repo),
            worktree_path=str(wt),
            branch_name=branch,
            base_sha=base_sha,
        )

    def fake_independent_review(**kwargs):
        review_calls.append(str(kwargs["head_sha"]))
        if len(review_calls) == 1:
            review_started.set()
            assert release_first_review.wait(timeout=5), "timed out waiting for pause during review"
            return ReviewRunResult(
                outcome="changes_needed",
                reason="VALUE must be 2",
                requirements=[{"id": "R1", "result": "not_met", "evidence": "src/app.py:1"}],
                findings=[{"blocking": True, "file": "src/app.py", "line": 1, "message": "Set VALUE = 2"}],
                merge_base_sha=kwargs["merge_base_sha"],
                head_sha=kwargs["head_sha"],
                diff_chars=25,
                secret_files=[],
            )
        return ReviewRunResult(
            outcome="approved",
            reason=None,
            requirements=[{"id": "R1", "result": "met", "evidence": "src/app.py:1"}],
            findings=[],
            merge_base_sha=kwargs["merge_base_sha"],
            head_sha=kwargs["head_sha"],
            diff_chars=25,
            secret_files=[],
        )

    async def fake_handoff(**kwargs):
        repair_name = f"{kwargs['agent_name']}-to-claude"
        handoff_calls.append(repair_name)
        _commit_worktree_file(wt, "src/app.py", "VALUE = 2\n", "fix VALUE to 2")
        active[repair_name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        metadata[repair_name] = {
            "name": repair_name,
            "status": "completed",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:05+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "spec_path": str(spec_file),
            "task": "Update VALUE",
            "workflow_run_id": kwargs.get("workflow_run_id"),
            "locks": ["src/app.py"],
        }
        return {"ok": True, "to_agent": repair_name}

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("services.git_receipts.verify_task_receipt", side_effect=fake_verify_receipt), \
         patch("services.review_runner.run_independent_review", side_effect=fake_independent_review), \
         patch("services.ostk_handoff.execute_runtime_handoff", new=fake_handoff):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
            if execution_mode == "until_done":
                summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary")).json()["summary"]
                run_body = {
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                }
            else:
                run_body = {
                    "execution_mode": "one_stage_at_a_time",
                    "approved_stage_id": "implement",
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                }

            start_r = await c.post(f"/api/workflows/{wf['id']}/run", json=run_body)
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run"]["run_id"]

            for _ in range(100):
                if review_started.is_set():
                    break
                await asyncio.sleep(0.02)
            assert review_started.is_set()

            # Pause while review is actively running, then let the review return changes_needed.
            pause_r = await c.post(f"/api/workflows/runs/{run_id}/pause", json={})
            assert pause_r.status_code == 200, pause_r.text
            release_first_review.set()
            await _finish_background_runs()

            paused_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            impl_paused = next(s for s in paused_run["steps"] if s["id"] == "implement")
            assert paused_run["status"] == "paused", paused_run
            assert impl_paused["status"] == "waiting_for_review", impl_paused
            assert handoff_calls == []

            # Resume: deferred repair must start, finish, be re-reviewed, approve, and advance!
            res_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res_r.status_code == 200, res_r.text
            assert res_r.json()["run"]["status"] == "running"
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            final_impl = next(s for s in final_run["steps"] if s["id"] == "implement")
            assert final_impl["status"] == "done", final_run
            assert final_impl["reviewed"] == "accepted"
            assert len(handoff_calls) == 1
            assert len(review_calls) == 2

            if execution_mode == "until_done":
                final_verify = next(s for s in final_run["steps"] if s["id"] == "verify")
                assert final_verify["status"] == "done"
                assert spawned_steps == ["implement", "verify"]
                assert final_run["status"] in ("done", "waiting_for_approval")
            else:
                assert final_run["status"] == "waiting_for_stage_approval"
                assert "verify" in (final_run.get("next_ready_stage_ids") or [])
                assert spawned_steps == ["implement"]


@pytest.mark.asyncio
@pytest.mark.parametrize("execution_mode", ["until_done", "one_stage_at_a_time"])
async def test_pause_while_repair_running_and_finishes_resumes_into_rereview_both_modes(
    client, tmp_workflows_file, tmp_path, monkeypatch, execution_mode
):
    """R4 BLOCKER 1 (Case 2): Paused while repair runs -> repair finishes while paused -> Resume re-reviews & advances."""
    import asyncio
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from services.git_receipts import GitReceiptResult
    from services.review_runner import ReviewRunResult

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / f"settings-c2-{execution_mode}.json")
    ss_mod.settings_store.update(
        {
            "review_gate_enabled": True,
            "review_gate_reviewer": "claude",
            "review_gate_max_revisions": 2,
        }
    )

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path / f"c2-{execution_mode}")
    reviews_dir = tmp_path / f"reviews-case2-{execution_mode}"
    spec_file = tmp_path / f"plan-case2-{execution_mode}.md"
    spec_file.write_text("# Plan\n\n- [ ] R1: Update VALUE to 2\n", encoding="utf-8")

    wf_payload = _two_stage_reviewed_workflow_payload(
        f"Pause During Repair {execution_mode}",
        f"c2-builder-{execution_mode}",
        f"c2-verifier-{execution_mode}",
    )

    repair_started = asyncio.Event()
    release_repair = asyncio.Event()
    review_calls: list[str] = []
    spawned_steps: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned_steps.append(str(body.workflow_step_id))
        if body.workflow_step_id == "implement":
            _commit_worktree_file(wt, "src/app.py", "VALUE = 1_bad\n", "initial draft")
        active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "name": body.name,
            "status": "completed",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "spec_path": str(spec_file),
            "task": "Update VALUE",
            "workflow_run_id": body.workflow_run_id,
            "locks": ["src/app.py"],
        }
        return {"result": "ok"}

    def fake_verify_receipt(**kwargs):
        return GitReceiptResult(
            verified=True,
            commits=[{"sha": "abc", "subject": "change", "timestamp": "2026-12-31T00:00:00Z"}],
            diff_stat="1 file changed",
            changed_files=["src/app.py"],
            trace_linked=True,
            test_runs=[{"cmd": "pytest -q", "exit_code": 0}],
            missing_reasons=[],
            repo_root=str(repo),
            worktree_path=str(wt),
            branch_name=branch,
            base_sha=base_sha,
        )

    def fake_independent_review(**kwargs):
        review_calls.append(str(kwargs["head_sha"]))
        if len(review_calls) == 1:
            return ReviewRunResult(
                outcome="changes_needed",
                reason="VALUE must be 2",
                requirements=[{"id": "R1", "result": "not_met", "evidence": "src/app.py:1"}],
                findings=[{"blocking": True, "file": "src/app.py", "line": 1, "message": "Set VALUE = 2"}],
                merge_base_sha=kwargs["merge_base_sha"],
                head_sha=kwargs["head_sha"],
                diff_chars=25,
                secret_files=[],
            )
        return ReviewRunResult(
            outcome="approved",
            reason=None,
            requirements=[{"id": "R1", "result": "met", "evidence": "src/app.py:1"}],
            findings=[],
            merge_base_sha=kwargs["merge_base_sha"],
            head_sha=kwargs["head_sha"],
            diff_chars=25,
            secret_files=[],
        )

    async def fake_handoff(**kwargs):
        repair_name = f"{kwargs['agent_name']}-to-claude"
        proc = MagicMock(pid=None, returncode=None)

        async def _wait_repair():
            repair_started.set()
            await release_repair.wait()
            _commit_worktree_file(wt, "src/app.py", "VALUE = 2\n", "fix VALUE to 2")
            metadata[repair_name]["status"] = "completed"
            proc.returncode = 0
            return 0

        proc.wait = _wait_repair
        active[repair_name] = proc
        metadata[repair_name] = {
            "name": repair_name,
            "status": "running",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:05+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "spec_path": str(spec_file),
            "task": "Update VALUE",
            "workflow_run_id": kwargs.get("workflow_run_id"),
            "locks": ["src/app.py"],
        }
        return {"ok": True, "to_agent": repair_name}

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("services.git_receipts.verify_task_receipt", side_effect=fake_verify_receipt), \
         patch("services.review_runner.run_independent_review", side_effect=fake_independent_review), \
         patch("services.ostk_handoff.execute_runtime_handoff", new=fake_handoff):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
            if execution_mode == "until_done":
                summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary")).json()["summary"]
                run_body = {
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                }
            else:
                run_body = {
                    "execution_mode": "one_stage_at_a_time",
                    "approved_stage_id": "implement",
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                }

            start_r = await c.post(f"/api/workflows/{wf['id']}/run", json=run_body)
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run"]["run_id"]

            await asyncio.wait_for(repair_started.wait(), 5)

            # Pause while repair agent is running, then let the repair agent finish cleanly.
            pause_r = await c.post(f"/api/workflows/runs/{run_id}/pause", json={})
            assert pause_r.status_code == 200, pause_r.text
            release_repair.set()
            await _finish_background_runs()

            paused_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            impl_paused = next(s for s in paused_run["steps"] if s["id"] == "implement")
            assert paused_run["status"] == "paused", paused_run
            assert impl_paused["status"] == "waiting_for_review", impl_paused
            assert len(review_calls) == 1

            # Resume: must trigger follow-up review of the completed repair agent (NOT strand on waiting_for_person)!
            res_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res_r.status_code == 200, res_r.text
            assert res_r.json()["run"]["status"] == "running"
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            final_impl = next(s for s in final_run["steps"] if s["id"] == "implement")
            assert final_impl["status"] == "done", final_run
            assert final_impl["reviewed"] == "accepted"
            assert len(review_calls) == 2

            if execution_mode == "until_done":
                final_verify = next(s for s in final_run["steps"] if s["id"] == "verify")
                assert final_verify["status"] == "done"
                assert spawned_steps == ["implement", "verify"]
                assert final_run["status"] in ("done", "waiting_for_approval")
            else:
                assert final_run["status"] == "waiting_for_stage_approval"
                assert "verify" in (final_run.get("next_ready_stage_ids") or [])
                assert spawned_steps == ["implement"]


@pytest.mark.asyncio
async def test_time_limit_during_review_or_repair_raise_and_resume_completes(
    client, tmp_workflows_file, tmp_path, monkeypatch
):
    """R4 BLOCKER 1 (Case 3): Time limit hit during review asking for changes OR during repair -> raise -> Resume completes."""
    import asyncio
    import threading
    import time
    import services.native_approval as na_mod
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from services.git_receipts import GitReceiptResult
    from services.review_runner import ReviewRunResult
    from services.workflows import check_and_enforce_run_clock

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)
    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings-c3.json")
    ss_mod.settings_store.update(
        {
            "review_gate_enabled": True,
            "review_gate_reviewer": "claude",
            "review_gate_max_revisions": 2,
        }
    )

    # Sub-case 3A: Time limit reached during review that then asks for changes.
    repo_a, wt_a, branch_a, base_a = _init_git_repo_with_worktree(tmp_path / "c3a")
    reviews_a = tmp_path / "reviews-c3a"
    spec_a = tmp_path / "plan-c3a.md"
    spec_a.write_text("# Plan\n\n- [ ] R1: Update VALUE to 2\n", encoding="utf-8")

    review_entered = threading.Event()
    release_review = threading.Event()
    rev_calls_a: list[str] = []
    spawned_a: list[str] = []
    active_a: dict = {}
    meta_a: dict = {}

    async def fake_spawn_a(body):
        spawned_a.append(str(body.workflow_step_id))
        if body.workflow_step_id == "implement":
            _commit_worktree_file(wt_a, "src/app.py", "VALUE = 1_bad\n", "draft")
        active_a[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        meta_a[body.name] = {
            "name": body.name,
            "status": "completed",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo_a),
            "worktree_path": str(wt_a),
            "branch_name": branch_a,
            "worktree_branch": branch_a,
            "base_sha": base_a,
            "spec_path": str(spec_a),
            "task": "Update VALUE",
            "workflow_run_id": body.workflow_run_id,
            "locks": ["src/app.py"],
        }
        return {"result": "ok"}

    def fake_receipt_a(**kwargs):
        return GitReceiptResult(
            verified=True,
            commits=[{"sha": "abc", "subject": "change", "timestamp": "2026-12-31T00:00:00Z"}],
            diff_stat="1 file changed",
            changed_files=["src/app.py"],
            trace_linked=True,
            test_runs=[{"cmd": "pytest -q", "exit_code": 0}],
            missing_reasons=[],
            repo_root=str(repo_a),
            worktree_path=str(wt_a),
            branch_name=branch_a,
            base_sha=base_a,
        )

    def fake_review_a(**kwargs):
        rev_calls_a.append(str(kwargs["head_sha"]))
        if len(rev_calls_a) == 1:
            review_entered.set()
            assert release_review.wait(timeout=5)
            return ReviewRunResult(
                outcome="changes_needed",
                reason="VALUE must be 2",
                requirements=[{"id": "R1", "result": "not_met", "evidence": "src/app.py:1"}],
                findings=[{"blocking": True, "file": "src/app.py", "line": 1, "message": "Set VALUE = 2"}],
                merge_base_sha=kwargs["merge_base_sha"],
                head_sha=kwargs["head_sha"],
                diff_chars=25,
                secret_files=[],
            )
        return ReviewRunResult(
            outcome="approved",
            reason=None,
            requirements=[{"id": "R1", "result": "met", "evidence": "src/app.py:1"}],
            findings=[],
            merge_base_sha=kwargs["merge_base_sha"],
            head_sha=kwargs["head_sha"],
            diff_chars=25,
            secret_files=[],
        )

    async def fake_handoff_a(**kwargs):
        repair_name = f"{kwargs['agent_name']}-to-claude"
        _commit_worktree_file(wt_a, "src/app.py", "VALUE = 2\n", "fix VALUE")
        active_a[repair_name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        meta_a[repair_name] = {
            "name": repair_name,
            "status": "completed",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:05+00:00",
            "repo_path": str(repo_a),
            "worktree_path": str(wt_a),
            "branch_name": branch_a,
            "worktree_branch": branch_a,
            "base_sha": base_a,
            "spec_path": str(spec_a),
            "task": "Update VALUE",
            "workflow_run_id": kwargs.get("workflow_run_id"),
            "locks": ["src/app.py"],
        }
        return {"ok": True, "to_agent": repair_name}

    async with client as c:
        wf_a_payload = _two_stage_reviewed_workflow_payload("Time Limit Review Changes", "c3a-b", "c3a-v")
        with patch.object(rg, "reviews_dir", lambda: reviews_a), \
             patch("routers.agents.spawn_agent", new=fake_spawn_a), \
             patch("routers.agents.active_agents", active_a), \
             patch("routers.agents.agent_metadata", meta_a), \
             patch("services.git_receipts.verify_task_receipt", side_effect=fake_receipt_a), \
             patch("services.review_runner.run_independent_review", side_effect=fake_review_a), \
             patch("services.ostk_handoff.execute_runtime_handoff", new=fake_handoff_a):
            wf_a = (await c.post("/api/workflows/plan", json=wf_a_payload)).json()["workflow"]
            sum_a = (await c.get(f"/api/workflows/{wf_a['id']}/limits-summary?max_active_minutes=10")).json()["summary"]
            r_a = await c.post(
                f"/api/workflows/{wf_a['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "max_active_minutes": 10,
                    "agreed_summary_digest": sum_a["summary_digest"],
                    "repo_path": str(repo_a),
                    "worktree_path": str(wt_a),
                    "branch_name": branch_a,
                    "base_sha": base_a,
                },
            )
            assert r_a.status_code == 200, r_a.text
            run_id_a = r_a.json()["run"]["run_id"]

            for _ in range(100):
                if review_entered.is_set():
                    break
                await asyncio.sleep(0.02)
            assert review_entered.is_set()

            clock_res = await check_and_enforce_run_clock(run_id_a, now=time.time() + 700.0)
            assert clock_res["hard_stop_due"] is True
            release_review.set()
            await _finish_background_runs()

            lim_a = (await c.get(f"/api/workflows/runs/{run_id_a}")).json()["run"]
            assert lim_a["status"] == "limit_reached", lim_a
            assert next(s for s in lim_a["steps"] if s["id"] == "implement")["status"] == "waiting_for_review"

            raise_a = await c.post(
                f"/api/workflows/runs/{run_id_a}/approve-limit-raise",
                json={"field": "max_active_minutes", "new_value": 25},
            )
            assert raise_a.status_code == 200, raise_a.text
            res_a = await c.post(f"/api/workflows/runs/{run_id_a}/resume", json={})
            assert res_a.status_code == 200, res_a.text
            assert res_a.json()["run"]["status"] == "running"
            await _finish_background_runs()

            done_a = (await c.get(f"/api/workflows/runs/{run_id_a}")).json()["run"]
            assert next(s for s in done_a["steps"] if s["id"] == "implement")["status"] == "done"
            assert next(s for s in done_a["steps"] if s["id"] == "verify")["status"] == "done"
            assert spawned_a == ["implement", "verify"]

        # Sub-case 3B: Time limit reached WHILE repair agent is running (repair agent is terminated).
        repo_b, wt_b, branch_b, base_b = _init_git_repo_with_worktree(tmp_path / "c3b")
        reviews_b = tmp_path / "reviews-c3b"
        spec_b = tmp_path / "plan-c3b.md"
        spec_b.write_text("# Plan\n\n- [ ] R1: Update VALUE to 2\n", encoding="utf-8")

        repair_running_b = asyncio.Event()
        repair_killed_b = asyncio.Event()
        handoff_count_b = 0
        rev_calls_b: list[str] = []
        spawned_b: list[str] = []
        active_b: dict = {}
        meta_b: dict = {}

        async def fake_spawn_b(body):
            spawned_b.append(str(body.workflow_step_id))
            if body.workflow_step_id == "implement":
                _commit_worktree_file(wt_b, "src/app.py", "VALUE = 1_bad\n", "draft")
            active_b[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
            meta_b[body.name] = {
                "name": body.name,
                "status": "completed",
                "runtime": "claude",
                "model": "sonnet",
                "spawned_at": "2099-01-01T00:00:00+00:00",
                "repo_path": str(repo_b),
                "worktree_path": str(wt_b),
                "branch_name": branch_b,
                "worktree_branch": branch_b,
                "base_sha": base_b,
                "spec_path": str(spec_b),
                "task": "Update VALUE",
                "workflow_run_id": body.workflow_run_id,
                "locks": ["src/app.py"],
            }
            return {"result": "ok"}

        def fake_receipt_b(**kwargs):
            return GitReceiptResult(
                verified=True,
                commits=[{"sha": "abc", "subject": "change", "timestamp": "2026-12-31T00:00:00Z"}],
                diff_stat="1 file changed",
                changed_files=["src/app.py"],
                trace_linked=True,
                test_runs=[{"cmd": "pytest -q", "exit_code": 0}],
                missing_reasons=[],
                repo_root=str(repo_b),
                worktree_path=str(wt_b),
                branch_name=branch_b,
                base_sha=base_b,
            )

        def fake_review_b(**kwargs):
            rev_calls_b.append(str(kwargs["head_sha"]))
            if len(rev_calls_b) == 1:
                return ReviewRunResult(
                    outcome="changes_needed",
                    reason="VALUE must be 2",
                    requirements=[{"id": "R1", "result": "not_met", "evidence": "src/app.py:1"}],
                    findings=[{"blocking": True, "file": "src/app.py", "line": 1, "message": "Set VALUE = 2"}],
                    merge_base_sha=kwargs["merge_base_sha"],
                    head_sha=kwargs["head_sha"],
                    diff_chars=25,
                    secret_files=[],
                )
            return ReviewRunResult(
                outcome="approved",
                reason=None,
                requirements=[{"id": "R1", "result": "met", "evidence": "src/app.py:1"}],
                findings=[],
                merge_base_sha=kwargs["merge_base_sha"],
                head_sha=kwargs["head_sha"],
                diff_chars=25,
                secret_files=[],
            )

        async def fake_terminate_b(proc):
            proc.returncode = -15
            repair_killed_b.set()

        async def fake_handoff_b(**kwargs):
            nonlocal handoff_count_b
            handoff_count_b += 1
            repair_name = f"{kwargs['agent_name']}-repair-{handoff_count_b}"
            if handoff_count_b == 1:
                proc = MagicMock(pid=None, returncode=None)

                async def _wait_killed():
                    # Leave realistic partial uncommitted edits behind when cut off by the time limit.
                    (wt_b / "src" / "app.py").write_text("VALUE = 999  # partial edit before time limit\n", encoding="utf-8")
                    repair_running_b.set()
                    await repair_killed_b.wait()
                    meta_b[repair_name]["status"] = "failed"
                    return -15

                proc.wait = _wait_killed
                active_b[repair_name] = proc
                meta_b[repair_name] = {
                    "name": repair_name,
                    "status": "running",
                    "runtime": "claude",
                    "model": "sonnet",
                    "spawned_at": "2099-01-01T00:00:05+00:00",
                    "repo_path": str(repo_b),
                    "worktree_path": str(wt_b),
                    "branch_name": branch_b,
                    "worktree_branch": branch_b,
                    "base_sha": base_b,
                    "spec_path": str(spec_b),
                    "task": "Update VALUE",
                    "workflow_run_id": kwargs.get("workflow_run_id"),
                    "locks": ["src/app.py"],
                }
                return {"ok": True, "to_agent": repair_name}

            _commit_worktree_file(wt_b, "src/app.py", "VALUE = 2\n", "fix VALUE retry")
            active_b[repair_name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
            meta_b[repair_name] = {
                "name": repair_name,
                "status": "completed",
                "runtime": "claude",
                "model": "sonnet",
                "spawned_at": "2099-01-01T00:00:10+00:00",
                "repo_path": str(repo_b),
                "worktree_path": str(wt_b),
                "branch_name": branch_b,
                "worktree_branch": branch_b,
                "base_sha": base_b,
                "spec_path": str(spec_b),
                "task": "Update VALUE",
                "workflow_run_id": kwargs.get("workflow_run_id"),
                "locks": ["src/app.py"],
            }
            return {"ok": True, "to_agent": repair_name}

        wf_b_payload = _two_stage_reviewed_workflow_payload("Time Limit During Repair", "c3b-b", "c3b-v")
        with patch.object(rg, "reviews_dir", lambda: reviews_b), \
             patch("routers.agents.spawn_agent", new=fake_spawn_b), \
             patch("routers.agents.active_agents", active_b), \
             patch("routers.agents.agent_metadata", meta_b), \
             patch("routers.agents_stopping._terminate_with_sigkill_fallback", new=fake_terminate_b), \
             patch("services.git_receipts.verify_task_receipt", side_effect=fake_receipt_b), \
             patch("services.review_runner.run_independent_review", side_effect=fake_review_b), \
             patch("services.ostk_handoff.execute_runtime_handoff", new=fake_handoff_b):
            wf_b = (await c.post("/api/workflows/plan", json=wf_b_payload)).json()["workflow"]
            sum_b = (await c.get(f"/api/workflows/{wf_b['id']}/limits-summary?max_active_minutes=10")).json()["summary"]
            r_b = await c.post(
                f"/api/workflows/{wf_b['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "max_active_minutes": 10,
                    "agreed_summary_digest": sum_b["summary_digest"],
                    "repo_path": str(repo_b),
                    "worktree_path": str(wt_b),
                    "branch_name": branch_b,
                    "base_sha": base_b,
                },
            )
            assert r_b.status_code == 200, r_b.text
            run_id_b = r_b.json()["run"]["run_id"]

            await asyncio.wait_for(repair_running_b.wait(), 5)

            clock_res_b = await check_and_enforce_run_clock(run_id_b, now=time.time() + 700.0)
            assert clock_res_b["hard_stop_due"] is True
            await _finish_background_runs()

            lim_b = (await c.get(f"/api/workflows/runs/{run_id_b}")).json()["run"]
            assert lim_b["status"] == "limit_reached", lim_b
            assert next(s for s in lim_b["steps"] if s["id"] == "implement")["status"] == "waiting_for_review"
            assert rg.worktree_has_uncommitted_changes(wt_b) is True

            raise_b = await c.post(
                f"/api/workflows/runs/{run_id_b}/approve-limit-raise",
                json={"field": "max_active_minutes", "new_value": 25},
            )
            assert raise_b.status_code == 200, raise_b.text
            res_b = await c.post(f"/api/workflows/runs/{run_id_b}/resume", json={})
            assert res_b.status_code == 200, res_b.text
            assert res_b.json()["run"]["status"] == "running"
            await _finish_background_runs()

            done_b = (await c.get(f"/api/workflows/runs/{run_id_b}")).json()["run"]
            assert next(s for s in done_b["steps"] if s["id"] == "implement")["status"] == "done"
            assert next(s for s in done_b["steps"] if s["id"] == "verify")["status"] == "done"
            assert handoff_count_b == 2
            assert spawned_b == ["implement", "verify"]


@pytest.mark.asyncio
async def test_start_limit_when_review_or_repair_due_raise_and_resume_completes(
    client, tmp_workflows_file, tmp_path, monkeypatch
):
    """R4 BLOCKER 1 (Case 4): Start limit reached when review or repair is due -> raise start limit -> Resume completes."""
    import services.native_approval as na_mod
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from services import run_limits
    from services.git_receipts import GitReceiptResult
    from services.review_runner import ReviewRunResult

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)
    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings-c4.json")
    ss_mod.settings_store.update(
        {
            "review_gate_enabled": True,
            "review_gate_reviewer": "claude",
            "review_gate_max_revisions": 2,
        }
    )

    async with client as c:
        for label, initial_max_starts in (("review_due", 1), ("repair_due", 2)):
            repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path / f"c4-{label}")
            reviews_dir = tmp_path / f"reviews-c4-{label}"
            spec_file = tmp_path / f"plan-c4-{label}.md"
            spec_file.write_text("# Plan\n\n- [ ] R1: Update VALUE to 2\n", encoding="utf-8")

            rev_calls: list[str] = []
            handoffs: list[str] = []
            spawned: list[str] = []
            active: dict = {}
            metadata: dict = {}

            async def fake_spawn(body, _wt=wt, _repo=repo, _branch=branch, _base=base_sha, _spec=spec_file, _spawned=spawned, _active=active, _meta=metadata):
                _spawned.append(str(body.workflow_step_id))
                if body.workflow_step_id == "implement":
                    _commit_worktree_file(_wt, "src/app.py", "VALUE = 1_bad\n", "initial draft")
                _active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
                _meta[body.name] = {
                    "name": body.name,
                    "status": "completed",
                    "runtime": "claude",
                    "model": "sonnet",
                    "spawned_at": "2099-01-01T00:00:00+00:00",
                    "repo_path": str(_repo),
                    "worktree_path": str(_wt),
                    "branch_name": _branch,
                    "worktree_branch": _branch,
                    "base_sha": _base,
                    "spec_path": str(_spec),
                    "task": "Update VALUE",
                    "workflow_run_id": body.workflow_run_id,
                    "locks": ["src/app.py"],
                }
                return {"result": "ok"}

            def fake_receipt(_repo=repo, _wt=wt, _branch=branch, _base=base_sha, **kwargs):
                return GitReceiptResult(
                    verified=True,
                    commits=[{"sha": "abc", "subject": "change", "timestamp": "2026-12-31T00:00:00Z"}],
                    diff_stat="1 file changed",
                    changed_files=["src/app.py"],
                    trace_linked=True,
                    test_runs=[{"cmd": "pytest -q", "exit_code": 0}],
                    missing_reasons=[],
                    repo_root=str(_repo),
                    worktree_path=str(_wt),
                    branch_name=_branch,
                    base_sha=_base,
                )

            def fake_review(_rev_calls=rev_calls, **kwargs):
                _rev_calls.append(str(kwargs["head_sha"]))
                if len(_rev_calls) == 1:
                    return ReviewRunResult(
                        outcome="changes_needed",
                        reason="VALUE must be 2",
                        requirements=[{"id": "R1", "result": "not_met", "evidence": "src/app.py:1"}],
                        findings=[{"blocking": True, "file": "src/app.py", "line": 1, "message": "Set VALUE = 2"}],
                        merge_base_sha=kwargs["merge_base_sha"],
                        head_sha=kwargs["head_sha"],
                        diff_chars=25,
                        secret_files=[],
                    )
                return ReviewRunResult(
                    outcome="approved",
                    reason=None,
                    requirements=[{"id": "R1", "result": "met", "evidence": "src/app.py:1"}],
                    findings=[],
                    merge_base_sha=kwargs["merge_base_sha"],
                    head_sha=kwargs["head_sha"],
                    diff_chars=25,
                    secret_files=[],
                )

            async def fake_handoff(_wt=wt, _repo=repo, _branch=branch, _base=base_sha, _spec=spec_file, _handoffs=handoffs, _active=active, _meta=metadata, **kwargs):
                repair_name = f"{kwargs['agent_name']}-to-claude"
                _handoffs.append(repair_name)
                _commit_worktree_file(_wt, "src/app.py", "VALUE = 2\n", "fix VALUE to 2")
                _active[repair_name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
                _meta[repair_name] = {
                    "name": repair_name,
                    "status": "completed",
                    "runtime": "claude",
                    "model": "sonnet",
                    "spawned_at": "2099-01-01T00:00:05+00:00",
                    "repo_path": str(_repo),
                    "worktree_path": str(_wt),
                    "branch_name": _branch,
                    "worktree_branch": _branch,
                    "base_sha": _base,
                    "spec_path": str(_spec),
                    "task": "Update VALUE",
                    "workflow_run_id": kwargs.get("workflow_run_id"),
                    "locks": ["src/app.py"],
                }
                return {"ok": True, "to_agent": repair_name}

            wf_payload = _two_stage_reviewed_workflow_payload(
                f"Start Limit {label}", f"c4-b-{label}", f"c4-v-{label}"
            )
            with patch.object(rg, "reviews_dir", lambda _d=reviews_dir: _d), \
                 patch("routers.agents.spawn_agent", new=fake_spawn), \
                 patch("routers.agents.active_agents", active), \
                 patch("routers.agents.agent_metadata", metadata), \
                 patch("services.git_receipts.verify_task_receipt", side_effect=fake_receipt), \
                 patch("services.review_runner.run_independent_review", side_effect=fake_review), \
                 patch("services.ostk_handoff.execute_runtime_handoff", new=fake_handoff):
                wf = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
                summary = (
                    await c.get(f"/api/workflows/{wf['id']}/limits-summary?max_starts={initial_max_starts}")
                ).json()["summary"]
                start_r = await c.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={
                        "execution_mode": "until_done",
                        "max_starts": initial_max_starts,
                        "agreed_summary_digest": summary["summary_digest"],
                        "repo_path": str(repo),
                        "worktree_path": str(wt),
                        "branch_name": branch,
                        "base_sha": base_sha,
                    },
                )
                assert start_r.status_code == 200, start_r.text
                run_id = start_r.json()["run"]["run_id"]
                await _finish_background_runs()

                limited = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
                impl_lim = next(s for s in limited["steps"] if s["id"] == "implement")
                assert limited["status"] == "limit_reached", (label, limited)
                assert limited["pause_reason"] == "start_limit_reached", (label, limited)
                assert impl_lim["status"] == "waiting_for_review", (label, impl_lim)
                assert len(handoffs) == 0

                # Raise max_starts to 5 (builder + rev1 + repair + rev2 + verify = 5 starts) and resume!
                raise_r = await c.post(
                    f"/api/workflows/runs/{run_id}/approve-limit-raise",
                    json={"field": "max_starts", "new_value": 5},
                )
                assert raise_r.status_code == 200, raise_r.text

                res_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
                assert res_r.status_code == 200, res_r.text
                assert res_r.json()["run"]["status"] == "running"
                await _finish_background_runs()

                final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
                assert next(s for s in final_run["steps"] if s["id"] == "implement")["status"] == "done"
                assert next(s for s in final_run["steps"] if s["id"] == "verify")["status"] == "done"
                assert len(handoffs) == 1
                assert len(rev_calls) == 2
                assert run_limits.get_run(run_id)["starts_used"] == 5
                assert spawned == ["implement", "verify"]
                assert final_run["status"] in ("done", "waiting_for_approval")


@pytest.mark.asyncio
async def test_approving_review_after_waiting_for_person_allows_resume_to_advance(
    client, tmp_workflows_file, tmp_path
):
    """R4 BLOCKER 1 (workflows.py:3171): Approving a review after waiting_for_person lets Resume advance."""
    import services.review_gate as rg

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path)
    reviews_dir = tmp_path / "reviews-approve-after-person"

    wf_payload = _two_stage_reviewed_workflow_payload("Approve After Person", "ap-builder", "ap-verifier")
    spawned: list[str] = []
    active: dict = {}
    metadata: dict = {}

    async def fake_spawn(body):
        spawned.append(str(body.workflow_step_id))
        active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        metadata[body.name] = {
            "name": body.name,
            "status": "completed",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
        }
        return {"result": "ok"}

    async def fake_needs_you(agent_name: str, *, force: bool = False):
        rec = rg.create_or_load_record(repo_path=repo, branch_name=branch)
        if rec.get("state") != "approved":
            rec["state"] = "needs_you"
            rec["reason"] = "Reviewer could not confirm every requirement from code alone."
            rg.save_record(rec)
        return rec

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", metadata), \
         patch("routers.agent_reviews.run_review_for_agent", new=fake_needs_you):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary")).json()["summary"]
            start_r = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "agreed_summary_digest": summary["summary_digest"],
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                },
            )
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run"]["run_id"]
            await _finish_background_runs()

            waiting = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert waiting["status"] == "waiting_for_person"
            assert next(s for s in waiting["steps"] if s["id"] == "implement")["status"] == "waiting_for_person"

            # Person confirms requirements -> review becomes approved, then clicks Resume!
            rec = rg.load_record(repo, branch)
            assert rec is not None
            rec["state"] = "approved"
            rec["reason"] = None
            rg.save_record(rec)

            res_r = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res_r.status_code == 200, res_r.text
            assert res_r.json()["run"]["status"] == "running"
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert next(s for s in final_run["steps"] if s["id"] == "implement")["status"] == "done"
            assert next(s for s in final_run["steps"] if s["id"] == "verify")["status"] == "done"
            assert spawned == ["implement", "verify"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_mode", ["commit", "discard"])
async def test_interrupted_repair_commit_plus_uncommitted_edits_resume_after_cleanup(
    client, tmp_workflows_file, tmp_path, monkeypatch, cleanup_mode
):
    """Repair commits a fix AND leaves extra unsaved edits before a time limit -> clean up -> Resume retries review."""
    import asyncio
    import subprocess
    import time
    import services.native_approval as na_mod
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from services.git_receipts import GitReceiptResult
    from services.review_runner import ReviewRunResult
    from services.workflows import check_and_enforce_run_clock

    monkeypatch.setattr(na_mod, "platform", "darwin")
    monkeypatch.setattr(na_mod, "_active_console", lambda: True)
    monkeypatch.setattr(na_mod, "_authenticate", lambda reason: True)
    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / f"settings-{cleanup_mode}.json")
    ss_mod.settings_store.update(
        {
            "review_gate_enabled": True,
            "review_gate_reviewer": "claude",
            "review_gate_max_revisions": 2,
        }
    )

    repo, wt, branch, base_sha = _init_git_repo_with_worktree(tmp_path / f"repo-{cleanup_mode}")
    reviews_dir = tmp_path / f"reviews-{cleanup_mode}"
    spec_path = tmp_path / f"plan-{cleanup_mode}.md"
    spec_path.write_text("# Plan\n\n- [ ] R1: Update VALUE to 2\n", encoding="utf-8")

    repair_running = asyncio.Event()
    repair_killed = asyncio.Event()
    rev_calls: list[str] = []
    spawned: list[str] = []
    active: dict = {}
    meta: dict = {}
    handoff_count = 0

    async def fake_spawn(body):
        spawned.append(str(body.workflow_step_id))
        if body.workflow_step_id == "implement":
            _commit_worktree_file(wt, "src/app.py", "VALUE = 1_bad\n", "initial draft")
        active[body.name] = MagicMock(pid=None, returncode=0, wait=AsyncMock(return_value=0))
        meta[body.name] = {
            "name": body.name,
            "status": "completed",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:00+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "spec_path": str(spec_path),
            "task": "Update VALUE",
            "workflow_run_id": body.workflow_run_id,
            "locks": ["src/app.py"],
        }
        return {"result": "ok"}

    def fake_receipt(**kwargs):
        return GitReceiptResult(
            verified=True,
            commits=[{"sha": "abc", "subject": "change", "timestamp": "2026-12-31T00:00:00Z"}],
            diff_stat="1 file changed",
            changed_files=["src/app.py"],
            trace_linked=True,
            test_runs=[{"cmd": "pytest -q", "exit_code": 0}],
            missing_reasons=[],
            repo_root=str(repo),
            worktree_path=str(wt),
            branch_name=branch,
            base_sha=base_sha,
        )

    def fake_review(**kwargs):
        rev_calls.append(str(kwargs["head_sha"]))
        if len(rev_calls) == 1:
            return ReviewRunResult(
                outcome="changes_needed",
                reason="VALUE must be 2",
                requirements=[{"id": "R1", "result": "not_met", "evidence": "src/app.py:1"}],
                findings=[{"blocking": True, "file": "src/app.py", "line": 1, "message": "Set VALUE = 2"}],
                merge_base_sha=kwargs["merge_base_sha"],
                head_sha=kwargs["head_sha"],
                diff_chars=25,
                secret_files=[],
            )
        return ReviewRunResult(
            outcome="approved",
            reason=None,
            requirements=[{"id": "R1", "result": "met", "evidence": "src/app.py:1"}],
            findings=[],
            merge_base_sha=kwargs["merge_base_sha"],
            head_sha=kwargs["head_sha"],
            diff_chars=25,
            secret_files=[],
        )

    async def fake_terminate(proc):
        proc.returncode = -15
        repair_killed.set()

    async def fake_handoff(**kwargs):
        nonlocal handoff_count
        handoff_count += 1
        repair_name = f"{kwargs['agent_name']}-repair-{handoff_count}"
        proc = MagicMock(pid=None, returncode=None)

        async def _wait_killed():
            # Repair commits a fix AND leaves extra unsaved edits before being cut off.
            _commit_worktree_file(wt, "src/app.py", "VALUE = 2\n", "repair fix")
            (wt / "src" / "app.py").write_text("VALUE = 2  # extra unsaved draft\n", encoding="utf-8")
            repair_running.set()
            await repair_killed.wait()
            meta[repair_name]["status"] = "failed"
            return -15

        proc.wait = _wait_killed
        active[repair_name] = proc
        meta[repair_name] = {
            "name": repair_name,
            "status": "running",
            "runtime": "claude",
            "model": "sonnet",
            "spawned_at": "2099-01-01T00:00:05+00:00",
            "repo_path": str(repo),
            "worktree_path": str(wt),
            "branch_name": branch,
            "worktree_branch": branch,
            "base_sha": base_sha,
            "spec_path": str(spec_path),
            "task": "Update VALUE",
            "workflow_run_id": kwargs.get("workflow_run_id"),
            "locks": ["src/app.py"],
        }
        return {"ok": True, "to_agent": repair_name}

    wf_payload = _two_stage_reviewed_workflow_payload(
        f"Dirty Repair Cleanup {cleanup_mode}", f"drc-b-{cleanup_mode}", f"drc-v-{cleanup_mode}"
    )

    with patch.object(rg, "reviews_dir", lambda: reviews_dir), \
         patch("routers.agents.spawn_agent", new=fake_spawn), \
         patch("routers.agents.active_agents", active), \
         patch("routers.agents.agent_metadata", meta), \
         patch("routers.agents_stopping._terminate_with_sigkill_fallback", new=fake_terminate), \
         patch("services.git_receipts.verify_task_receipt", side_effect=fake_receipt), \
         patch("services.review_runner.run_independent_review", side_effect=fake_review), \
         patch("services.ostk_handoff.execute_runtime_handoff", new=fake_handoff):
        async with client as c:
            wf = (await c.post("/api/workflows/plan", json=wf_payload)).json()["workflow"]
            summary = (await c.get(f"/api/workflows/{wf['id']}/limits-summary?max_active_minutes=10")).json()["summary"]
            start_r = await c.post(
                f"/api/workflows/{wf['id']}/run",
                json={
                    "execution_mode": "until_done",
                    "max_active_minutes": 10,
                    "agreed_summary_digest": summary["summary_digest"],
                    "repo_path": str(repo),
                    "worktree_path": str(wt),
                    "branch_name": branch,
                    "base_sha": base_sha,
                },
            )
            assert start_r.status_code == 200, start_r.text
            run_id = start_r.json()["run"]["run_id"]

            await asyncio.wait_for(repair_running.wait(), 5)

            clock_res = await check_and_enforce_run_clock(run_id, now=time.time() + 700.0)
            assert clock_res["hard_stop_due"] is True
            await _finish_background_runs()

            lim_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert lim_run["status"] == "limit_reached", lim_run
            assert rg.worktree_has_uncommitted_changes(wt) is True

            # Raise limit and press Resume -> pauses cleanly in waiting_for_person for uncommitted edits.
            raise_r = await c.post(
                f"/api/workflows/runs/{run_id}/approve-limit-raise",
                json={"field": "max_active_minutes", "new_value": 25},
            )
            assert raise_r.status_code == 200, raise_r.text
            res_first = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res_first.status_code == 200, res_first.text
            assert res_first.json()["run"]["status"] == "running"
            await _finish_background_runs()

            waiting = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert waiting["status"] == "waiting_for_person", waiting
            assert "uncommitted changes" in str(waiting.get("pause_reason") or "").lower(), waiting
            assert next(s for s in waiting["steps"] if s["id"] == "implement")["status"] == "waiting_for_person"

            # Verify active-runs supervision view preserves the real uncommitted changes reason.
            active_runs = (await c.get("/api/workflows/active-runs")).json()["runs"]
            active_view = next(r for r in active_runs if r["run_id"] == run_id)
            assert active_view["status"] == "waiting_for_approval"
            assert "uncommitted changes" in str(active_view.get("pause_reason") or "").lower(), active_view
            assert active_view["pending_final_approval"] is False
            assert active_view["pending_stage_approval"] is None

            # Pressing Resume while STILL dirty must keep the run in waiting_for_person without looping.
            res_still_dirty = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res_still_dirty.status_code == 200, res_still_dirty.text
            assert res_still_dirty.json()["run"]["status"] == "waiting_for_approval"
            assert "uncommitted changes" in str(res_still_dirty.json()["run"].get("pause_reason") or "").lower()
            await _finish_background_runs()
            still_waiting = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert still_waiting["status"] == "waiting_for_person"
            assert len(rev_calls) == 1

            # User cleans the worktree by either committing or discarding the leftover edits.
            if cleanup_mode == "commit":
                subprocess.run(["git", "add", "-A"], cwd=str(wt), check=True, capture_output=True)
                subprocess.run(
                    ["git", "commit", "-m", "commit leftover draft"],
                    cwd=str(wt),
                    check=True,
                    capture_output=True,
                )
            else:
                subprocess.run(["git", "checkout", "--", "."], cwd=str(wt), check=True, capture_output=True)
                assert (wt / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
            assert rg.worktree_has_uncommitted_changes(wt) is False

            # Pressing Resume now retries review automatically and completes the workflow.
            res_clean = await c.post(f"/api/workflows/runs/{run_id}/resume", json={})
            assert res_clean.status_code == 200, res_clean.text
            assert res_clean.json()["run"]["status"] == "running"
            await _finish_background_runs()

            final_run = (await c.get(f"/api/workflows/runs/{run_id}")).json()["run"]
            assert next(s for s in final_run["steps"] if s["id"] == "implement")["status"] == "done"
            assert next(s for s in final_run["steps"] if s["id"] == "verify")["status"] == "done"
            assert final_run["status"] in ("completed", "waiting_for_approval"), final_run
            if final_run["status"] == "waiting_for_approval":
                assert final_run.get("pending_final_approval") is True
            assert len(rev_calls) == 2
            assert rev_calls[1] != rev_calls[0]
            assert handoff_count == 1
            assert spawned == ["implement", "verify"]





