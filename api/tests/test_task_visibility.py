"""Tests for the shared task visibility helper.

Every user-facing task list (Dashboard focus, briefing action items,
Tasks page default view) must agree on which tasks to show. The
``services.task_visibility`` module owns that decision.

Regression case: on 2026-04-15 Today's Focus surfaced an e2e smoke
leftover titled ``E2e-crud-1776277919`` because the /api/dashboard
endpoint did not apply the same e2e-prefix filter as the /api/tasks
endpoint. These tests lock the helper's behavior so the Dashboard and
the briefing stay in sync with the Tasks page.
"""

from unittest.mock import AsyncMock, patch

import pytest

from services.task_visibility import (
    is_e2e_task,
    is_session_task,
    is_closed_or_shelved,
    is_visible_task,
)


def _task(**kw):
    base = {"id": "t-1", "title": "Real task", "status": "open", "priority": "P1"}
    base.update(kw)
    return base


# ---------- is_e2e_task ----------


def test_is_e2e_task_lowercase_prefix():
    assert is_e2e_task(_task(title="e2e-smoke-task")) is True


def test_is_e2e_task_case_insensitive():
    # The live leftover had title "E2e-crud-..." (capital E, lowercase 2e).
    assert is_e2e_task(_task(title="E2e-crud-1776277919")) is True
    assert is_e2e_task(_task(title="E2E-FOO")) is True


def test_is_e2e_task_rejects_non_prefix():
    assert is_e2e_task(_task(title="real feature")) is False
    assert is_e2e_task(_task(title="test e2e stuff")) is False


def test_is_e2e_task_handles_missing_title():
    assert is_e2e_task({}) is False
    assert is_e2e_task({"title": None}) is False


# ---------- is_session_task ----------


def test_is_session_task_description_prefix():
    assert is_session_task(_task(description="session-task: claude-xyz")) is True


def test_is_session_task_auto_filed_marker():
    assert is_session_task(_task(description="Auto-filed by SessionStart hook")) is True


def test_is_session_task_old_hook_title():
    assert (
        is_session_task(_task(title="Claude Code session claude-code-abc123")) is True
    )


def test_is_session_task_rejects_normal_task():
    assert is_session_task(_task(title="Fix a bug", description="do it")) is False


# ---------- is_closed_or_shelved ----------


def test_is_closed_or_shelved():
    assert is_closed_or_shelved(_task(status="closed")) is True
    assert is_closed_or_shelved(_task(status="shelved")) is True
    assert is_closed_or_shelved(_task(status="open")) is False
    assert is_closed_or_shelved(_task(status="in_progress")) is False


# ---------- is_visible_task (the aggregate rule) ----------


def test_visible_task_normal_open_is_visible():
    assert is_visible_task(_task(title="Build widget", status="open")) is True


def test_visible_task_hides_e2e_leftover():
    assert (
        is_visible_task(_task(title="E2e-crud-1776277919", status="open")) is False
    )


def test_visible_task_hides_session_task():
    assert (
        is_visible_task(_task(description="session-task: claude-xyz", status="open"))
        is False
    )


def test_visible_task_hides_closed():
    assert is_visible_task(_task(status="closed")) is False


def test_visible_task_hides_shelved():
    assert is_visible_task(_task(status="shelved")) is False


# ---------- dashboard integration: Focus hides e2e leftovers ----------


def _make_task(id, title, priority="P1", status="open", description=""):
    return {
        "id": id,
        "title": title,
        "priority": priority,
        "status": status,
        "description": description,
    }


@pytest.mark.asyncio
async def test_dashboard_focus_hides_e2e_leftover(client):
    """Regression: Today's Focus must not show tasks with e2e- titles.

    Reproduces the 2026-04-15 bug where ``E2e-crud-1776277919`` appeared
    in Today's Focus even though the Tasks page hid it.
    """
    mock_tasks = [
        _make_task("t-1", "E2e-crud-1776277919", priority="P1"),
    ]
    mock_hay = {"clusters": [], "unclustered": []}

    with patch("routers.dashboard.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        mock_ostk.os_status = AsyncMock(return_value="ok")
        mock_ostk.list_hay = AsyncMock(return_value=mock_hay)
        resp = await client.get("/api/dashboard")

    data = resp.json()
    assert data["focus"] == [], (
        "Today's Focus must skip e2e- prefixed tasks. "
        "They belong only in the Tasks page ?include_test_data=true view."
    )
    assert data["counts"]["open"] == 0, (
        "Open count must not include e2e- leftovers so the Focus "
        "header agrees with the list."
    )


@pytest.mark.asyncio
async def test_dashboard_focus_hides_session_tasks(client):
    mock_tasks = [
        _make_task(
            "t-1",
            "Claude Code session claude-code-abc",
            priority="P0",
            description="session-task: claude-code-abc",
        ),
    ]
    mock_hay = {"clusters": [], "unclustered": []}

    with patch("routers.dashboard.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        mock_ostk.os_status = AsyncMock(return_value="ok")
        mock_ostk.list_hay = AsyncMock(return_value=mock_hay)
        resp = await client.get("/api/dashboard")

    assert resp.json()["focus"] == []


@pytest.mark.asyncio
async def test_dashboard_focus_includes_real_priority_tasks(client):
    """Real P0/P1 tasks still show up. The visibility filter is surgical."""
    mock_tasks = [
        _make_task("t-1", "Ship release", priority="P0"),
        _make_task("t-2", "E2e-leftover", priority="P0"),
        _make_task("t-3", "Important work", priority="P1"),
    ]
    mock_hay = {"clusters": [], "unclustered": []}

    with patch("routers.dashboard.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        mock_ostk.os_status = AsyncMock(return_value="ok")
        mock_ostk.list_hay = AsyncMock(return_value=mock_hay)
        resp = await client.get("/api/dashboard")

    data = resp.json()
    focus_ids = [f["id"] for f in data["focus"]]
    assert "t-1" in focus_ids
    assert "t-3" in focus_ids
    assert "t-2" not in focus_ids
    assert data["counts"]["open"] == 2


# ---------- Section 1A: Accurate plan task counting & visibility ----------


def test_count_plan_linked_tasks_three_linked_two_finished(tmp_path):
    """Section 1A: three linked tasks, two finished, shows '2 of 3'."""
    from services.task_source_store import TaskSourceStore
    from services.task_visibility import count_plan_linked_tasks

    repo_a = tmp_path / "project-a"
    (repo_a / ".git").mkdir(parents=True)
    store = TaskSourceStore(tmp_path / "task_source.json")

    for tid in ("→41", "→42", "→43"):
        store.set_task_origin_plan(tid, "S030", repo_path=repo_a, plan_uid="2026-12-31T10:00:00Z")

    tasks = [
        _make_task("→41", "Build backend store", priority="P1", status="closed"),
        _make_task("→42", "Build count helper", priority="P1", status="closed"),
        _make_task("→43", "Add phone progress view", priority="P1", status="open"),
    ]
    counts = count_plan_linked_tasks(
        repo_a,
        "S030",
        tasks,
        plan_uid="2026-12-31T10:00:00Z",
        source_store=store,
    )
    assert counts == {
        "total": 3,
        "completed": 2,
        "open": 1,
        "has_linked_tasks": True,
        "label": "2 of 3",
    }


@pytest.mark.asyncio
async def test_agent_deleted_task_still_counts_as_finished(client, tmp_path, monkeypatch):
    """Section 1A: when an agent deletes its task anyway (no source=user), the plan still counts it as finished."""
    from routers import tasks as tasks_mod
    from services.task_source_store import TaskSourceStore
    from services.task_visibility import count_plan_linked_tasks

    repo_a = tmp_path / "project-a"
    (repo_a / ".git").mkdir(parents=True)
    store = TaskSourceStore(tmp_path / "task_source.json")
    monkeypatch.setattr(tasks_mod, "task_source_store", store)
    monkeypatch.setattr("services.ostk.get_effective_root", lambda: repo_a)
    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)

    for tid in ("→41", "→42", "→43"):
        store.set_task_origin_plan(tid, "S030", repo_path=repo_a, plan_uid="2026-12-31T10:00:00Z")

    live_tasks = [
        _make_task("→41", "Step 1", priority="P1", status="closed"),
        _make_task("→42", "Step 2", priority="P1", status="open"),
        _make_task("→43", "Step 3", priority="P1", status="open"),
    ]

    with (
        patch.object(tasks_mod.ostk, "list_tasks", AsyncMock(return_value=list(live_tasks))),
        patch.object(tasks_mod.ostk, "delete_task", AsyncMock(return_value="deleted →42")),
    ):
        # Agent calls DELETE /api/tasks/→42 without source=user
        del_resp = await client.delete("/api/tasks/→42")
        assert del_resp.status_code == 200

    remaining_tasks = [t for t in live_tasks if t["id"] != "→42"]
    counts = count_plan_linked_tasks(
        repo_a,
        "S030",
        remaining_tasks,
        plan_uid="2026-12-31T10:00:00Z",
        source_store=store,
    )
    assert counts == {
        "total": 3,
        "completed": 2,
        "open": 1,
        "has_linked_tasks": True,
        "label": "2 of 3",
    }


@pytest.mark.asyncio
async def test_person_deleted_task_leaves_plan_count(client, tmp_path, monkeypatch):
    """Section 1A: a task deleted explicitly by a person (source=user) leaves the plan count."""
    from routers import tasks as tasks_mod
    from services.task_source_store import TaskSourceStore
    from services.task_visibility import count_plan_linked_tasks

    repo_a = tmp_path / "project-a"
    (repo_a / ".git").mkdir(parents=True)
    store = TaskSourceStore(tmp_path / "task_source.json")
    monkeypatch.setattr(tasks_mod, "task_source_store", store)
    monkeypatch.setattr("services.ostk.get_effective_root", lambda: repo_a)
    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)

    for tid in ("→41", "→42", "→43"):
        store.set_task_origin_plan(tid, "S030", repo_path=repo_a, plan_uid="2026-12-31T10:00:00Z")

    live_tasks = [
        _make_task("→41", "Step 1", priority="P1", status="closed"),
        _make_task("→42", "Step 2", priority="P1", status="open"),
        _make_task("→43", "Step 3", priority="P1", status="open"),
    ]

    with (
        patch.object(tasks_mod.ostk, "list_tasks", AsyncMock(return_value=list(live_tasks))),
        patch.object(tasks_mod.ostk, "delete_task", AsyncMock(return_value="deleted →42")),
    ):
        # Human clicks Delete task on the Tasks page (?source=user)
        del_resp = await client.delete("/api/tasks/→42", params={"source": "user"})
        assert del_resp.status_code == 200

    remaining_tasks = [t for t in live_tasks if t["id"] != "→42"]
    # Even if plan frontmatter still lists 41, 42, 43, person-deleted 42 leaves the count!
    counts = count_plan_linked_tasks(
        repo_a,
        "S030",
        remaining_tasks,
        plan_uid="2026-12-31T10:00:00Z",
        linked_task_ids=["41", "42", "43"],
        source_store=store,
    )
    assert counts == {
        "total": 2,
        "completed": 1,
        "open": 1,
        "has_linked_tasks": True,
        "label": "1 of 2",
    }


def test_two_projects_both_having_task_42_stay_separate(tmp_path):
    """Section 1A: two projects that both have task 42 never collide in links, tombstones, or counts."""
    from services.task_source_store import TaskSourceStore
    from services.task_visibility import count_plan_linked_tasks

    repo_a = tmp_path / "project-a"
    repo_b = tmp_path / "project-b"
    (repo_a / ".git").mkdir(parents=True)
    (repo_b / ".git").mkdir(parents=True)
    store = TaskSourceStore(tmp_path / "task_source.json")

    store.set_task_origin_plan("→42", "S030", repo_path=repo_a, plan_uid="uid-a")
    store.set_task_origin_plan("→42", "S030", repo_path=repo_b, plan_uid="uid-b")

    # Agent deletes task 42 in Project A while Project B's task 42 stays open.
    store.record_agent_deleted_task("→42", repo_path=repo_a)
    store.remove_task("→42", repo_path=repo_a)

    counts_a = count_plan_linked_tasks(
        repo_a,
        "S030",
        tasks=[],
        plan_uid="uid-a",
        source_store=store,
    )
    counts_b = count_plan_linked_tasks(
        repo_b,
        "S030",
        tasks=[_make_task("→42", "Project B task", priority="P1", status="open")],
        plan_uid="uid-b",
        source_store=store,
    )

    assert counts_a == {
        "total": 1,
        "completed": 1,
        "open": 0,
        "has_linked_tasks": True,
        "label": "1 of 1",
    }
    assert counts_b == {
        "total": 1,
        "completed": 0,
        "open": 1,
        "has_linked_tasks": True,
        "label": "0 of 1",
    }


@pytest.mark.asyncio
async def test_closed_build_tasks_stay_off_normal_tasks_page(client):
    """Section 1A: closed build tasks stay off the default open Tasks view and appear when status=closed."""
    all_rows = [
        _make_task("→101", "Open feature task", priority="P1", status="open"),
        _make_task("→102", "Closed plan build task", priority="P1", status="closed"),
    ]
    assert is_visible_task(all_rows[0]) is True
    assert is_visible_task(all_rows[1]) is False

    with patch("routers.tasks.ostk.list_tasks", AsyncMock(return_value=list(all_rows))):
        default_resp = await client.get("/api/tasks")
        closed_resp = await client.get("/api/tasks", params={"status": "closed"})

    assert default_resp.status_code == 200
    default_ids = [t["id"] for t in default_resp.json()["tasks"]]
    assert default_ids == ["→101"]

    assert closed_resp.status_code == 200
    closed_ids = [t["id"] for t in closed_resp.json()["tasks"]]
    assert "→102" in closed_ids


def test_hidden_checklist_rows_are_never_counted_as_tasks(tmp_path):
    """Section 1A: hidden AC checklist rows, session rows, and e2e rows are never visible or counted."""
    from services.task_source_store import TaskSourceStore
    from services.task_visibility import count_plan_linked_tasks

    repo_a = tmp_path / "project-a"
    (repo_a / ".git").mkdir(parents=True)
    store = TaskSourceStore(tmp_path / "task_source.json")

    ac_open = {"id": "→501", "title": "AC row 1", "priority": "", "spec_ref": "docs/spec/s030.md", "status": "open"}
    ac_closed = {"id": "→502", "title": "AC row 2", "spec_ref": "docs/spec/s030.md", "status": "closed"}
    sess_row = _make_task("→503", "Session in repo", priority="P1", status="open", description="session-task: abc")
    e2e_row = _make_task("→504", "e2e-smoke-leftover", priority="P1", status="closed")
    real_closed = _make_task("→505", "Real build task 1", priority="P1", status="closed")
    real_open = _make_task("→506", "Real build task 2", priority="P1", status="open")

    assert is_visible_task(ac_open) is False
    assert is_visible_task(ac_closed) is False

    for tid in ("→501", "→502", "→503", "→504", "→505", "→506"):
        store.set_task_origin_plan(tid, "S030", repo_path=repo_a, plan_uid="uid-s030")

    counts = count_plan_linked_tasks(
        repo_a,
        "S030",
        tasks=[ac_open, ac_closed, sess_row, e2e_row, real_closed, real_open],
        plan_uid="uid-s030",
        linked_task_ids=["501", "502", "503", "504", "505", "506"],
        source_store=store,
    )
    assert counts == {
        "total": 2,
        "completed": 1,
        "open": 1,
        "has_linked_tasks": True,
        "label": "1 of 2",
    }


def test_deleted_plan_old_progress_never_appears_under_new_plan_with_same_id(tmp_path):
    """Section 1A: a deleted plan's old progress never leaks onto a new plan that gets the same S0NN ID."""
    from services.task_source_store import TaskSourceStore
    from services.task_visibility import count_plan_linked_tasks, resolve_plan_linked_task_ids

    repo_a = tmp_path / "project-a"
    (repo_a / ".git").mkdir(parents=True)
    store = TaskSourceStore(tmp_path / "task_source.json")

    # Old S030 had two tasks (one closed, one agent-deleted).
    store.set_task_origin_plan("→61", "S030", repo_path=repo_a, plan_uid="2026-12-01T09:00:00Z")
    store.set_task_origin_plan("→62", "S030", repo_path=repo_a, plan_uid="2026-12-01T09:00:00Z")
    store.record_agent_deleted_task("→62", repo_path=repo_a)
    store.remove_task("→62", repo_path=repo_a)

    old_tasks = [_make_task("→61", "Old plan finished work", priority="P1", status="closed")]
    assert count_plan_linked_tasks(
        repo_a,
        "S030",
        old_tasks,
        plan_uid="2026-12-01T09:00:00Z",
        source_store=store,
    )["label"] == "2 of 2"
    assert set(
        resolve_plan_linked_task_ids(
            repo_a, "S030", plan_uid="2026-12-01T09:00:00Z", source_store=store
        )
    ) == {"61", "62"}

    # Old S030 was deleted and a brand-new plan receives ID S030 with a new created_at/plan_uid.
    new_counts = count_plan_linked_tasks(
        repo_a,
        "S030",
        old_tasks,
        plan_uid="2026-12-31T19:00:00Z",
        source_store=store,
    )
    assert new_counts == {
        "total": 0,
        "completed": 0,
        "open": 0,
        "has_linked_tasks": False,
        "label": "No linked tasks",
    }
    assert (
        resolve_plan_linked_task_ids(
            repo_a, "S030", plan_uid="2026-12-31T19:00:00Z", source_store=store
        )
        == []
    )

