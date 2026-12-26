"""Tests for the labels API endpoints (CRUD and task-label assignments)."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest


# --- Helpers ---

def _make_task(id="t-1", title="Test task", priority="P1", status="open", tags=None):
    return {
        "id": id,
        "title": title,
        "priority": priority,
        "status": status,
        "tags": tags or [],
    }


@pytest.fixture(autouse=True)
def _clean_labels(tmp_path):
    """Use temporary files for labels and task-label assignments during tests."""
    labels_file = tmp_path / "labels.json"
    task_labels_file = tmp_path / "task_labels.json"
    labels_file.write_text("[]")
    task_labels_file.write_text("{}")

    with patch("routers.tasks.labels_store") as mock_ls, \
         patch("routers.tasks.task_labels_store") as mock_tls:

        # Wire up a real LabelsStore backed by tmp files
        from services.labels_store import LabelsStore
        from services.task_labels_store import TaskLabelsStore

        real_ls = LabelsStore(path=labels_file)
        real_tls = TaskLabelsStore(path=task_labels_file)

        # Forward all method calls to real instances
        mock_ls.list_labels = real_ls.list_labels
        mock_ls.get_label = real_ls.get_label
        mock_ls.create_label = real_ls.create_label
        mock_ls.delete_label = real_ls.delete_label
        mock_ls.bulk_delete = real_ls.bulk_delete
        mock_ls.reset_to_starter_labels = real_ls.reset_to_starter_labels
        mock_ls.update_label = real_ls.update_label

        mock_tls.get_labels_for_task = real_tls.get_labels_for_task
        mock_tls.get_all_assignments = real_tls.get_all_assignments
        mock_tls.assign_label = real_tls.assign_label
        mock_tls.remove_label = real_tls.remove_label
        mock_tls.remove_label_from_all_tasks = real_tls.remove_label_from_all_tasks
        mock_tls.remove_labels_from_all_tasks = real_tls.remove_labels_from_all_tasks
        mock_tls.merge_label = real_tls.merge_label
        mock_tls.get_tasks_for_label = real_tls.get_tasks_for_label
        mock_tls.is_auto_applied = real_tls.is_auto_applied
        mock_tls.get_auto_applied = real_tls.get_auto_applied
        mock_tls.get_rejected = real_tls.get_rejected

        yield


# ---------------------------------------------------------------------------
# GET /api/labels
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_list_labels_empty(client):
    resp = await client.get("/api/labels")
    assert resp.status_code == 200
    data = resp.json()
    assert data["labels"] == []


@pytest.mark.asyncio
async def test_list_labels_returns_created_labels(client):
    # Create two labels
    await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    await client.post("/api/labels", json={"name": "Feature", "color": "#22c55e"})

    resp = await client.get("/api/labels")
    assert resp.status_code == 200
    labels = resp.json()["labels"]
    assert len(labels) == 2
    names = [l["name"] for l in labels]
    assert "Bug" in names
    assert "Feature" in names


# ---------------------------------------------------------------------------
# GET /api/labels/colors
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_label_colors_returns_palette(client):
    resp = await client.get("/api/labels/colors")
    assert resp.status_code == 200
    colors = resp.json()["colors"]
    assert isinstance(colors, list)
    assert len(colors) >= 8
    # Each color should be a hex string
    for c in colors:
        assert c.startswith("#")


# ---------------------------------------------------------------------------
# POST /api/labels
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_create_label(client):
    resp = await client.post("/api/labels", json={"name": "Urgent", "color": "#ef4444"})
    assert resp.status_code == 200
    label = resp.json()["label"]
    assert label["name"] == "Urgent"
    assert label["color"] == "#ef4444"
    assert "id" in label
    assert label["task_count"] == 0


@pytest.mark.asyncio
async def test_create_label_missing_name(client):
    resp = await client.post("/api/labels", json={"name": "", "color": "#ef4444"})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_create_label_missing_color(client):
    resp = await client.post("/api/labels", json={"name": "Bug", "color": ""})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_create_label_duplicate_name(client):
    await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    resp = await client.post("/api/labels", json={"name": "Bug", "color": "#3b82f6"})
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_create_label_duplicate_name_case_insensitive(client):
    await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    resp = await client.post("/api/labels", json={"name": "bug", "color": "#3b82f6"})
    assert resp.status_code == 409


# ---------------------------------------------------------------------------
# DELETE /api/labels/{id}
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_delete_label(client):
    create_resp = await client.post("/api/labels", json={"name": "Temp", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    resp = await client.delete(f"/api/labels/{label_id}")
    assert resp.status_code == 200
    assert resp.json()["result"] == "deleted"

    # Verify it is gone
    list_resp = await client.get("/api/labels")
    assert len(list_resp.json()["labels"]) == 0


@pytest.mark.asyncio
async def test_delete_label_not_found(client):
    resp = await client.delete("/api/labels/nonexistent")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_label_removes_from_tasks(client):
    # Create label and assign to a task
    create_resp = await client.post("/api/labels", json={"name": "Remove Me", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    with patch("routers.tasks.labels_store") as mock_ls:
        # Re-patch get_label for the assign endpoint
        mock_ls.get_label = lambda lid: {"id": lid, "name": "Remove Me", "color": "#ef4444"} if lid == label_id else None
        await client.post(f"/api/tasks/t-1/labels/{label_id}")

    # Delete the label
    await client.delete(f"/api/labels/{label_id}")

    # The label should be gone from the labels list
    list_resp = await client.get("/api/labels")
    assert len(list_resp.json()["labels"]) == 0


# ---------------------------------------------------------------------------
# PATCH /api/labels/{id}
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_update_label_name(client):
    create_resp = await client.post("/api/labels", json={"name": "Old Name", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    resp = await client.patch(f"/api/labels/{label_id}", json={"name": "New Name"})
    assert resp.status_code == 200
    assert resp.json()["label"]["name"] == "New Name"
    assert resp.json()["label"]["color"] == "#ef4444"  # color unchanged


@pytest.mark.asyncio
async def test_update_label_color(client):
    create_resp = await client.post("/api/labels", json={"name": "ColorTest", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    resp = await client.patch(f"/api/labels/{label_id}", json={"color": "#3b82f6"})
    assert resp.status_code == 200
    assert resp.json()["label"]["color"] == "#3b82f6"
    assert resp.json()["label"]["name"] == "ColorTest"  # name unchanged


@pytest.mark.asyncio
async def test_update_label_not_found(client):
    resp = await client.patch("/api/labels/nonexistent", json={"name": "Nope"})
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_update_label_duplicate_name(client):
    await client.post("/api/labels", json={"name": "A", "color": "#ef4444"})
    create_resp = await client.post("/api/labels", json={"name": "B", "color": "#3b82f6"})
    label_id = create_resp.json()["label"]["id"]

    resp = await client.patch(f"/api/labels/{label_id}", json={"name": "A"})
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_update_label_empty_name(client):
    create_resp = await client.post("/api/labels", json={"name": "X", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    resp = await client.patch(f"/api/labels/{label_id}", json={"name": ""})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# POST /api/tasks/{id}/labels/{label_id} (assign)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_assign_label_to_task(client):
    create_resp = await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    resp = await client.post(f"/api/tasks/t-1/labels/{label_id}")
    assert resp.status_code == 200
    assert label_id in resp.json()["label_ids"]


@pytest.mark.asyncio
async def test_assign_label_nonexistent_label(client):
    resp = await client.post("/api/tasks/t-1/labels/nonexistent")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_assign_label_idempotent(client):
    create_resp = await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    await client.post(f"/api/tasks/t-1/labels/{label_id}")
    resp = await client.post(f"/api/tasks/t-1/labels/{label_id}")
    assert resp.status_code == 200
    # Should only appear once
    assert resp.json()["label_ids"].count(label_id) == 1


# ---------------------------------------------------------------------------
# DELETE /api/tasks/{id}/labels/{label_id} (remove)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_remove_label_from_task(client):
    create_resp = await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]

    await client.post(f"/api/tasks/t-1/labels/{label_id}")
    resp = await client.delete(f"/api/tasks/t-1/labels/{label_id}")
    assert resp.status_code == 200
    assert label_id not in resp.json()["label_ids"]


@pytest.mark.asyncio
async def test_remove_label_not_assigned(client):
    resp = await client.delete("/api/tasks/t-1/labels/nonexistent")
    assert resp.status_code == 200
    assert resp.json()["label_ids"] == []


# ---------------------------------------------------------------------------
# Task enrichment includes label_ids
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tasks_include_label_ids(client):
    create_resp = await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]
    await client.post(f"/api/tasks/t-1/labels/{label_id}")

    mock_tasks = [_make_task(id="t-1", title="Test")]
    with patch("routers.tasks.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        resp = await client.get("/api/tasks")

    assert resp.status_code == 200
    task = resp.json()["tasks"][0]
    assert label_id in task["label_ids"]


@pytest.mark.asyncio
async def test_label_task_count(client):
    create_resp = await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    label_id = create_resp.json()["label"]["id"]
    await client.post(f"/api/tasks/t-1/labels/{label_id}")
    await client.post(f"/api/tasks/t-2/labels/{label_id}")

    resp = await client.get("/api/labels")
    labels = resp.json()["labels"]
    bug_label = next(l for l in labels if l["name"] == "Bug")
    assert bug_label["task_count"] == 2


@pytest.mark.asyncio
async def test_multiple_labels_per_task(client):
    resp1 = await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    resp2 = await client.post("/api/labels", json={"name": "Urgent", "color": "#f97316"})
    id1 = resp1.json()["label"]["id"]
    id2 = resp2.json()["label"]["id"]

    await client.post(f"/api/tasks/t-1/labels/{id1}")
    await client.post(f"/api/tasks/t-1/labels/{id2}")

    mock_tasks = [_make_task(id="t-1", title="Test")]
    with patch("routers.tasks.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        resp = await client.get("/api/tasks")

    task = resp.json()["tasks"][0]
    assert id1 in task["label_ids"]
    assert id2 in task["label_ids"]


# ---------------------------------------------------------------------------
# Starter labels seeding on brand-new workspace
# ---------------------------------------------------------------------------

def test_fresh_workspace_seeds_six_starter_labels(tmp_path):
    """When labels.json does not exist yet, LabelsStore seeds the 6 starter labels."""
    from services.labels_store import LabelsStore, STARTER_LABELS

    fresh_path = tmp_path / "new_workspace" / "labels.json"
    assert not fresh_path.exists()

    store = LabelsStore(path=fresh_path)
    seeded = store.list_labels()

    assert len(seeded) == 6
    assert [l["name"] for l in seeded] == [s["name"] for s in STARTER_LABELS]
    assert [l["color"] for l in seeded] == [s["color"] for s in STARTER_LABELS]
    assert all(isinstance(l["id"], str) and len(l["id"]) == 8 for l in seeded)
    assert len({l["id"] for l in seeded}) == 6


def test_existing_empty_labels_file_is_not_reseeded(tmp_path):
    """When labels.json already exists as [], LabelsStore must NOT re-seed it."""
    from services.labels_store import LabelsStore

    existing_path = tmp_path / "labels.json"
    existing_path.write_text("[]")

    store = LabelsStore(path=existing_path)
    assert store.list_labels() == []


# ---------------------------------------------------------------------------
# POST /api/labels/merge
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_merge_labels_moves_tasks_without_duplicates_and_deletes_source(client):
    src_resp = await client.post("/api/labels", json={"name": "Defect", "color": "#ef4444"})
    tgt_resp = await client.post("/api/labels", json={"name": "Bug", "color": "#f97316"})
    other_resp = await client.post("/api/labels", json={"name": "Docs", "color": "#22c55e"})
    source_id = src_resp.json()["label"]["id"]
    target_id = tgt_resp.json()["label"]["id"]
    other_id = other_resp.json()["label"]["id"]

    # t-1 has only source; t-2 has both source and target; t-3 has only other.
    await client.post(f"/api/tasks/t-1/labels/{source_id}")
    await client.post(f"/api/tasks/t-2/labels/{source_id}")
    await client.post(f"/api/tasks/t-2/labels/{target_id}")
    await client.post(f"/api/tasks/t-3/labels/{other_id}")

    resp = await client.post(
        "/api/labels/merge",
        json={"source_id": source_id, "target_id": target_id},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "result": "merged",
        "source_id": source_id,
        "target_id": target_id,
        "tasks_updated": 2,
    }

    # Source label should be deleted; target should now have 2 tasks (t-1 and t-2).
    list_resp = await client.get("/api/labels")
    labels_by_id = {l["id"]: l for l in list_resp.json()["labels"]}
    assert source_id not in labels_by_id
    assert target_id in labels_by_id
    assert labels_by_id[target_id]["task_count"] == 2

    # Verify task assignments directly: no duplicates on t-2, t-3 untouched.
    mock_tasks = [
        _make_task(id="t-1", title="One"),
        _make_task(id="t-2", title="Two"),
        _make_task(id="t-3", title="Three"),
    ]
    with patch("routers.tasks.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        tasks_resp = await client.get("/api/tasks")

    tasks_by_id = {t["id"]: t for t in tasks_resp.json()["tasks"]}
    assert tasks_by_id["t-1"]["label_ids"] == [target_id]
    assert tasks_by_id["t-2"]["label_ids"] == [target_id]
    assert tasks_by_id["t-3"]["label_ids"] == [other_id]


def test_task_labels_store_merge_updates_auto_applied_and_clears_rejected(tmp_path):
    """merge_label moves auto_applied without duplicates and drops source from rejected."""
    from services.task_labels_store import TaskLabelsStore

    tls = TaskLabelsStore(path=tmp_path / "task_labels.json")
    tls.assign_label("t-1", "src", auto=True)
    tls.assign_label("t-2", "src", auto=True)
    tls.assign_label("t-2", "tgt", auto=True)
    tls.assign_label("t-3", "src", auto=True)
    tls.remove_label("t-3", "src", mark_rejected=True)
    assert "src" in tls.get_rejected("t-3")

    moved = tls.merge_label("src", "tgt")
    assert moved == 2
    assert tls.get_labels_for_task("t-1") == ["tgt"]
    assert tls.get_auto_applied("t-1") == ["tgt"]
    assert tls.get_labels_for_task("t-2") == ["tgt"]
    assert tls.get_auto_applied("t-2") == ["tgt"]
    assert tls.get_rejected("t-3") == []


@pytest.mark.asyncio
async def test_merge_labels_validation_errors(client):
    r1 = await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})
    label_id = r1.json()["label"]["id"]

    # Merging into self -> 400
    same_resp = await client.post(
        "/api/labels/merge",
        json={"source_id": label_id, "target_id": label_id},
    )
    assert same_resp.status_code == 400

    # Missing source -> 404
    missing_src = await client.post(
        "/api/labels/merge",
        json={"source_id": "missing", "target_id": label_id},
    )
    assert missing_src.status_code == 404

    # Missing target -> 404
    missing_tgt = await client.post(
        "/api/labels/merge",
        json={"source_id": label_id, "target_id": "missing"},
    )
    assert missing_tgt.status_code == 404


# ---------------------------------------------------------------------------
# POST /api/labels/bulk-delete
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_delete_labels(client):
    r1 = await client.post("/api/labels", json={"name": "One", "color": "#ef4444"})
    r2 = await client.post("/api/labels", json={"name": "Two", "color": "#3b82f6"})
    r3 = await client.post("/api/labels", json={"name": "Keep", "color": "#22c55e"})
    id1 = r1.json()["label"]["id"]
    id2 = r2.json()["label"]["id"]
    id3 = r3.json()["label"]["id"]

    await client.post(f"/api/tasks/t-1/labels/{id1}")
    await client.post(f"/api/tasks/t-1/labels/{id2}")
    await client.post(f"/api/tasks/t-1/labels/{id3}")

    resp = await client.post(
        "/api/labels/bulk-delete",
        json={"label_ids": [id1, id2, "does-not-exist"]},
    )
    assert resp.status_code == 200
    assert resp.json() == {"result": "deleted", "deleted_count": 2}

    list_resp = await client.get("/api/labels")
    remaining = list_resp.json()["labels"]
    assert [l["id"] for l in remaining] == [id3]

    mock_tasks = [_make_task(id="t-1", title="Test")]
    with patch("routers.tasks.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        tasks_resp = await client.get("/api/tasks")

    assert tasks_resp.json()["tasks"][0]["label_ids"] == [id3]


@pytest.mark.asyncio
async def test_bulk_delete_empty_list_returns_400(client):
    resp = await client.post("/api/labels/bulk-delete", json={"label_ids": []})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# POST /api/labels/reset-defaults
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reset_defaults_additive_preserves_existing_and_deduplicates(client):
    # Create one starter label (different case) and one custom label.
    r_bug = await client.post("/api/labels", json={"name": "bug", "color": "#111111"})
    r_custom = await client.post("/api/labels", json={"name": "Custom", "color": "#ec4899"})
    bug_id = r_bug.json()["label"]["id"]
    custom_id = r_custom.json()["label"]["id"]
    await client.post(f"/api/tasks/t-1/labels/{custom_id}")

    # Default (replace=False) adds the 5 missing starter labels and preserves existing ones.
    resp = await client.post("/api/labels/reset-defaults", json={"replace": False})
    assert resp.status_code == 200
    labels = resp.json()["labels"]
    names = [l["name"] for l in labels]
    assert len(labels) == 7
    assert "bug" in names
    assert "Bug" not in names
    assert "Custom" in names
    for expected in ("Feature", "UI & UX", "Cleanup", "Docs", "Research"):
        assert expected in names

    # Existing custom color and id preserved.
    by_id = {l["id"]: l for l in labels}
    assert by_id[bug_id]["color"] == "#111111"
    assert custom_id in by_id

    # Task assignment for custom label is untouched.
    mock_tasks = [_make_task(id="t-1", title="Test")]
    with patch("routers.tasks.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        tasks_resp = await client.get("/api/tasks")
    assert tasks_resp.json()["tasks"][0]["label_ids"] == [custom_id]


@pytest.mark.asyncio
async def test_reset_defaults_empty_body_defaults_to_additive(client):
    await client.post("/api/labels", json={"name": "Custom", "color": "#ec4899"})
    resp = await client.post("/api/labels/reset-defaults")
    assert resp.status_code == 200
    names = [l["name"] for l in resp.json()["labels"]]
    assert "Custom" in names
    assert len(names) == 7


@pytest.mark.asyncio
async def test_reset_defaults_replace_clears_old_labels_and_assignments(client):
    r_old = await client.post("/api/labels", json={"name": "OldTag", "color": "#ec4899"})
    old_id = r_old.json()["label"]["id"]
    await client.post(f"/api/tasks/t-1/labels/{old_id}")

    resp = await client.post("/api/labels/reset-defaults", json={"replace": True})
    assert resp.status_code == 200
    labels = resp.json()["labels"]
    assert len(labels) == 6
    assert {l["name"] for l in labels} == {
        "Bug", "Feature", "UI & UX", "Cleanup", "Docs", "Research"
    }
    assert all(l["id"] != old_id for l in labels)

    # Old task assignment was cleared.
    mock_tasks = [_make_task(id="t-1", title="Test")]
    with patch("routers.tasks.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        tasks_resp = await client.get("/api/tasks")
    assert tasks_resp.json()["tasks"][0]["label_ids"] == []


@pytest.mark.asyncio
async def test_label_open_count_only_counts_tasks_the_page_can_show(client):
    """Closed tasks and hidden spec rows drop out of the live list, so a label
    must not report them as open work."""
    label_id = (await client.post("/api/labels", json={"name": "Bug", "color": "#ef4444"})).json()["label"]["id"]
    for task_id in ("t-1", "t-gone"):
        await client.post(f"/api/tasks/{task_id}/labels/{label_id}")

    with patch("routers.tasks.ostk.list_tasks", new=AsyncMock(return_value=[_make_task(id="t-1")])):
        label = (await client.get("/api/labels")).json()["labels"][0]

    assert label["open_count"] == 1
    assert label["task_count"] == 2
