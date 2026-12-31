"""Tests for source and source_ref fields on tasks.

Covers:
- POST /tasks persists source and source_ref
- GET /tasks includes source/source_ref (null when not set)
- GET /tasks?source=slack filters correctly
- Back-compat: tasks without source entries read as null
"""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _make_task(id="t-1", title="Test task", priority="P1", status="open", tags=None):
    return {
        "id": id,
        "title": title,
        "priority": priority,
        "status": status,
        "tags": tags or [],
    }


def _patch_stack(**ostk_attrs):
    """Patch ostk, task_labels_store, and task_source_store together."""
    ostk_patch = patch("routers.tasks.ostk")
    tls_patch = patch("routers.tasks.task_labels_store")
    tss_patch = patch("routers.tasks.task_source_store")

    class _Ctx:
        def __enter__(self):
            self.mock_ostk = ostk_patch.__enter__()
            self.mock_tls = tls_patch.__enter__()
            self.mock_tss = tss_patch.__enter__()
            self.mock_tls.get_all_assignments = MagicMock(return_value={})
            self.mock_tls.get_labels_for_task = MagicMock(return_value=[])
            self.mock_tls.get_auto_applied = MagicMock(return_value=[])
            self.mock_tss.get_source = MagicMock(return_value={"source": None, "source_ref": None})
            self.mock_tss.get_all = MagicMock(return_value={})
            self.mock_tss.set_source = MagicMock()
            self.mock_tss.remove_task = MagicMock()
            for attr, val in ostk_attrs.items():
                setattr(self.mock_ostk, attr, val)
            return self

        def __exit__(self, *args):
            tss_patch.__exit__(*args)
            tls_patch.__exit__(*args)
            ostk_patch.__exit__(*args)

    return _Ctx()


# ---------------------------------------------------------------------------
# GET /api/tasks -- source fields present in every response row
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_tasks_includes_source_null_by_default(client):
    mock_tasks = [_make_task(id="t-1")]
    with _patch_stack(list_tasks=AsyncMock(return_value=mock_tasks)):
        resp = await client.get("/api/tasks")

    assert resp.status_code == 200
    task = resp.json()["tasks"][0]
    assert "source" in task
    assert "source_ref" in task
    assert task["source"] is None
    assert task["source_ref"] is None


@pytest.mark.asyncio
async def test_list_tasks_returns_source_when_set(client):
    mock_tasks = [_make_task(id="t-slack")]
    with _patch_stack(list_tasks=AsyncMock(return_value=mock_tasks)) as ctx:
        # →2985: the list path reads the store once via get_all.
        ctx.mock_tss.get_all = MagicMock(return_value={
            "t-slack": {"source": "slack", "source_ref": "slack:C123/1709123456.0001"}
        })
        resp = await client.get("/api/tasks")

    assert resp.status_code == 200
    task = resp.json()["tasks"][0]
    assert task["source"] == "slack"
    assert task["source_ref"] == "slack:C123/1709123456.0001"


# ---------------------------------------------------------------------------
# GET /api/tasks?source=slack -- filter by source
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_tasks_source_filter_returns_matching_tasks(client):
    mock_tasks = [
        _make_task(id="t-slack", title="From Slack"),
        _make_task(id="t-manual", title="Manual task"),
    ]

    # →2985: the list path reads the store once via get_all.
    source_map = {"t-slack": {"source": "slack", "source_ref": "slack:C123/1709.0001"}}

    with _patch_stack(list_tasks=AsyncMock(return_value=mock_tasks)) as ctx:
        ctx.mock_tss.get_all = MagicMock(return_value=source_map)
        resp = await client.get("/api/tasks?source=slack")

    assert resp.status_code == 200
    tasks = resp.json()["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["id"] == "t-slack"


@pytest.mark.asyncio
async def test_list_tasks_source_filter_empty_when_no_match(client):
    mock_tasks = [_make_task(id="t-1", title="Manual task")]
    with _patch_stack(list_tasks=AsyncMock(return_value=mock_tasks)):
        resp = await client.get("/api/tasks?source=email")

    assert resp.status_code == 200
    assert resp.json()["tasks"] == []


# ---------------------------------------------------------------------------
# POST /api/tasks -- source + source_ref saved on create
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_create_task_persists_source(client):
    with _patch_stack(
        add_task=AsyncMock(return_value="added →99: Slack follow-up [P1]"),
        list_tasks=AsyncMock(return_value=[]),
    ) as ctx:
        resp = await client.post("/api/tasks", json={
            "title": "Slack follow-up",
            "priority": "P1",
            "source": "slack",
            "source_ref": "slack:C456/1709999999.0002",
        })

    assert resp.status_code == 200
    ctx.mock_tss.set_source.assert_called_once()
    call_args = ctx.mock_tss.set_source.call_args
    assert call_args[0][1] == "slack"
    assert call_args[0][2] == "slack:C456/1709999999.0002"


@pytest.mark.asyncio
async def test_create_task_no_source_does_not_call_set_source(client):
    with _patch_stack(
        add_task=AsyncMock(return_value="added →100: Manual task no source [P2]"),
        list_tasks=AsyncMock(return_value=[]),
    ) as ctx:
        resp = await client.post("/api/tasks", json={
            "title": "Manual task no source",
            "priority": "P2",
        })

    assert resp.status_code == 200
    ctx.mock_tss.set_source.assert_not_called()


# ---------------------------------------------------------------------------
# Back-compat: existing tasks (no source entry) read as null
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_legacy_tasks_without_source_read_as_null(client):
    mock_tasks = [_make_task(id="t-legacy", title="Old task")]
    # get_source returns None fields (default mock behavior already does this)
    with _patch_stack(list_tasks=AsyncMock(return_value=mock_tasks)):
        resp = await client.get("/api/tasks")

    assert resp.status_code == 200
    task = resp.json()["tasks"][0]
    assert task["source"] is None
    assert task["source_ref"] is None
    assert task["origin_plan_id"] is None


# ---------------------------------------------------------------------------
# Project-scoped durable origin_plan_id storage
# ---------------------------------------------------------------------------

def test_origin_plan_id_isolated_across_projects_and_restarts(tmp_path):
    """Two projects with the same task ID (42) keep independent origin_plan_id values across restart."""
    from services.task_source_store import TaskSourceStore

    store_path = tmp_path / "task_source.json"
    proj_a = tmp_path / "project-alpha"
    proj_b = tmp_path / "project-beta"
    proj_a.mkdir()
    proj_b.mkdir()

    store = TaskSourceStore(path=store_path)
    store.set_source("→42", "manual", "ref-42")
    store.set_task_origin_plan("→42", "S010", repo_path=proj_a)
    store.set_task_origin_plan("42", "S099", repo_path=proj_b)

    # Simulate process restart by instantiating a brand new store from the same file.
    reloaded = TaskSourceStore(path=store_path)
    assert reloaded.get_task_origin_plan("42", repo_path=proj_a) == "S010"
    assert reloaded.get_task_origin_plan("→42", repo_path=proj_a) == "S010"
    assert reloaded.get_task_origin_plan("→42", repo_path=proj_b) == "S099"
    assert reloaded.get_task_origin_plan("42", repo_path=proj_b) == "S099"

    # Existing source and source_ref remain intact.
    assert reloaded.get_source("→42") == {"source": "manual", "source_ref": "ref-42"}

    # Deleting task 42 in project A does not erase project B's origin_plan_id.
    reloaded.remove_task("→42", repo_path=proj_a)
    reloaded_after_delete = TaskSourceStore(path=store_path)
    assert reloaded_after_delete.get_task_origin_plan("42", repo_path=proj_a) is None
    assert reloaded_after_delete.get_task_origin_plan("42", repo_path=proj_b) == "S099"


def test_legacy_task_source_records_load_cleanly_with_none_origin_plan_id(tmp_path):
    """Legacy task_source.json files without origin_plan_id load as None without losing source fields."""
    import json
    from services.task_source_store import TaskSourceStore

    store_path = tmp_path / "task_source.json"
    store_path.write_text(
        json.dumps({"→7": {"source": "slack", "source_ref": "slack:C1/ts1"}}),
        encoding="utf-8",
    )
    proj = tmp_path / "repo"
    proj.mkdir()

    store = TaskSourceStore(path=store_path)
    assert store.get_source("→7") == {"source": "slack", "source_ref": "slack:C1/ts1"}
    assert store.get_task_origin_plan("→7", repo_path=proj) is None
    assert store.get_task_origin_plan("7", repo_path=proj) is None


@pytest.mark.asyncio
async def test_origin_plan_id_returned_in_task_list_and_detail_per_project(client, tmp_path):
    """GET /api/tasks and GET /api/tasks/{id} return project-scoped origin_plan_id and preserve plan_path."""
    from services.task_source_store import TaskSourceStore

    proj_a = tmp_path / "proj-a"
    proj_b = tmp_path / "proj-b"
    (proj_a / "transcripts").mkdir(parents=True)
    (proj_a / "transcripts" / "plan-42.md").write_text("# Task 42 own plan\n", encoding="utf-8")
    proj_b.mkdir(parents=True)

    real_store = TaskSourceStore(path=tmp_path / "task_source.json")
    real_store.set_source("→42", "manual", "manual:42")
    real_store.set_task_origin_plan("42", "S101", repo_path=proj_a)
    real_store.set_task_origin_plan("42", "S202", repo_path=proj_b)

    mock_tasks = [_make_task(id="→42", title="Shared numeric id")]

    with (
        patch("routers.tasks.ostk") as mock_ostk,
        patch("routers.tasks.task_labels_store") as mock_tls,
        patch("routers.tasks.task_source_store", real_store),
    ):
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        mock_tls.get_all_assignments = MagicMock(return_value={})
        mock_tls.get_labels_for_task = MagicMock(return_value=[])
        mock_tls.get_auto_applied = MagicMock(return_value=[])

        mock_ostk.cwd = str(proj_a)
        list_a = await client.get("/api/tasks")
        detail_a = await client.get("/api/tasks/42")

        mock_ostk.cwd = str(proj_b)
        list_b = await client.get("/api/tasks")
        detail_b = await client.get("/api/tasks/42")

    assert list_a.status_code == 200
    assert detail_a.status_code == 200
    assert list_a.json()["tasks"][0]["origin_plan_id"] == "S101"
    assert list_a.json()["tasks"][0]["plan_path"] == "transcripts/plan-42.md"
    assert list_a.json()["tasks"][0]["source"] == "manual"
    assert detail_a.json()["origin_plan_id"] == "S101"
    assert detail_a.json()["plan_path"] == "transcripts/plan-42.md"

    assert list_b.status_code == 200
    assert detail_b.status_code == 200
    assert list_b.json()["tasks"][0]["origin_plan_id"] == "S202"
    assert list_b.json()["tasks"][0]["plan_path"] is None
    assert detail_b.json()["origin_plan_id"] == "S202"


@pytest.mark.asyncio
async def test_create_task_persists_origin_plan_id(client, tmp_path):
    """POST /api/tasks persists origin_plan_id scoped to the target project."""
    from services.task_source_store import TaskSourceStore

    proj = tmp_path / "proj"
    proj.mkdir()
    real_store = TaskSourceStore(path=tmp_path / "task_source.json")

    with (
        patch("routers.tasks.ostk") as mock_ostk,
        patch("routers.tasks.task_labels_store") as mock_tls,
        patch("routers.tasks.task_source_store", real_store),
    ):
        mock_ostk.cwd = str(proj)
        mock_ostk.add_task = AsyncMock(return_value="added →55: From plan [P1]")
        mock_ostk.list_tasks = AsyncMock(return_value=[])
        mock_tls.get_all_assignments = MagicMock(return_value={})
        mock_tls.get_labels_for_task = MagicMock(return_value=[])
        mock_tls.get_auto_applied = MagicMock(return_value=[])

        resp = await client.post(
            "/api/tasks",
            json={
                "title": "From plan",
                "priority": "P1",
                "origin_plan_id": "S042",
            },
        )

    assert resp.status_code == 200
    assert resp.json()["origin_plan_id"] == "S042"
    assert real_store.get_task_origin_plan("55", repo_path=proj) == "S042"


@pytest.mark.asyncio
async def test_spec_ac_fallback_records_origin_plan_id(tmp_path):
    """Tasks created from a spec's acceptance criteria record the spec's stable spec_id."""
    from routers import specs as specs_router
    from services.task_source_store import TaskSourceStore

    proj = tmp_path / "spec-proj"
    spec_file = proj / "docs" / "spec" / "demo-plan.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text(
        "---\n"
        "title: Demo Plan\n"
        "status: spec\n"
        "spec_id: S077\n"
        "---\n\n"
        "## Acceptance criteria\n"
        "- [ ] First deliverable\n"
        "- [ ] Second deliverable\n",
        encoding="utf-8",
    )
    real_store = TaskSourceStore(path=tmp_path / "task_source.json")

    with (
        patch.object(specs_router, "_effective_repo_root", return_value=proj),
        patch.object(specs_router, "task_source_store", real_store),
        patch.object(specs_router, "ostk") as mock_ostk,
    ):
        mock_ostk.cwd = str(proj)
        mock_ostk.add_task = AsyncMock(
            side_effect=[
                "added →101: First deliverable [P1]",
                "added →102: Second deliverable [P1]",
            ]
        )
        mock_ostk._write_tasks_to_frontmatter = MagicMock()

        configs = await specs_router._build_fallback_from_acceptance_criteria(
            "docs/spec/demo-plan.md"
        )

    assert [c["task_id"] for c in configs] == ["101", "102"]
    assert real_store.get_task_origin_plan("101", repo_path=proj) == "S077"
    assert real_store.get_task_origin_plan("102", repo_path=proj) == "S077"


def test_many_changes_at_once_lose_nothing(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from services.task_source_store import TaskSourceStore

    store = TaskSourceStore(tmp_path / "source.json")

    def change(n):
        store.set_source(f"s{n}", "slack", f"ref-{n}")
        store.set_task_origin_plan(f"p{n}", f"plan-{n}", repo_path=tmp_path)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(change, range(60)))
    assert [store.get_source(f"s{n}")["source_ref"] for n in range(60)] == [f"ref-{n}" for n in range(60)]
    assert [store.get_task_origin_plan(f"p{n}", repo_path=tmp_path) for n in range(60)] == [f"plan-{n}" for n in range(60)]


async def _create_with_source(client, store):
    with (
        patch("routers.tasks.ostk") as mock_ostk,
        patch("routers.tasks.task_labels_store") as mock_tls,
        patch("routers.tasks.task_source_store", store),
    ):
        mock_ostk.cwd = "/tmp"
        mock_ostk.add_task = AsyncMock(return_value="added →55: From Slack [P1]")
        mock_ostk.list_tasks = AsyncMock(return_value=[])
        mock_tls.get_all_assignments = MagicMock(return_value={})
        mock_tls.get_labels_for_task = MagicMock(return_value=[])
        mock_tls.get_auto_applied = MagicMock(return_value=[])
        return await client.post(
            "/api/tasks",
            json={"title": "From Slack", "priority": "P1", "source": "slack", "origin_plan_id": "S1"},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ['{"1": {"source": "sla', "[]"])
async def test_damaged_task_links_are_kept_and_creating_a_task_still_works(client, tmp_path, raw):
    from services.damaged_files import damage_notice
    from services.task_source_store import TaskSourceStore

    path = tmp_path / "task_source.json"
    path.write_text(raw)
    store = TaskSourceStore(path=path)
    resp = await _create_with_source(client, store)
    assert resp.status_code == 200
    assert "slack" in [v.get("source") for v in store.get_all().values()]
    assert [k.read_text() for k in tmp_path.glob("task_source.json.corrupt.*")] == [raw]
    assert damage_notice(path)["file"] == "task_source.json"


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file permissions")
async def test_unreadable_task_links_are_never_overwritten(client, tmp_path):
    from services.task_source_store import TaskSourceStore

    path = tmp_path / "task_source.json"
    raw = '{"1": {"source": "gmail"}}'
    path.write_text(raw)
    store = TaskSourceStore(path=path)
    path.chmod(0)
    try:
        resp = await _create_with_source(client, store)
        store.remove_task("1")
        assert store.get_all() == {}
    finally:
        path.chmod(0o600)
    assert resp.status_code == 200
    assert path.read_text() == raw
    assert store.get_source("1")["source"] == "gmail"
