import os
from pathlib import Path
from unittest.mock import patch

import pytest

from services import recent_deletes


@pytest.fixture
def isolated_workspace(tmp_path):
    """Provide an isolated projects root and Trash directory for delete tests."""
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    trash_dir = tmp_path / "trash"
    trash_dir.mkdir(parents=True, exist_ok=True)
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True, exist_ok=True)
    fake_youros_home = tmp_path / "youros_home"
    fake_youros_home.mkdir(parents=True, exist_ok=True)

    recent_deletes.clear()
    with (
        patch("routers.projects.Path.home", return_value=fake_home),
        patch("routers.projects.TORIOS_DIR", workspace),
        patch.dict(
            os.environ,
            {
                "YOUROS_HOME": str(fake_youros_home),
                "YOUROS_TRASH_DIR": str(trash_dir),
            },
        ),
    ):
        yield {
            "workspace": workspace,
            "trash": trash_dir,
            "home": fake_home,
            "tmp_path": tmp_path,
        }
    recent_deletes.clear()


@pytest.mark.asyncio
async def test_delete_project_requires_confirm(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    proj = workspace / "demo-project"
    proj.mkdir()
    (proj / "README.md").write_text("# Demo")

    resp_missing = await client.delete("/api/projects/demo-project")
    assert resp_missing.status_code == 400
    assert "confirm=true" in resp_missing.json()["detail"]
    assert proj.exists()

    resp_false = await client.delete("/api/projects/demo-project?confirm=false")
    assert resp_false.status_code == 400
    assert proj.exists()


@pytest.mark.asyncio
async def test_bulk_delete_requires_confirm_and_non_empty_names(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    proj = workspace / "demo-bulk"
    proj.mkdir()

    resp_no_confirm = await client.post(
        "/api/projects/bulk-delete",
        json={"names": ["demo-bulk"], "confirm": False},
    )
    assert resp_no_confirm.status_code == 400
    assert "confirm=true" in resp_no_confirm.json()["detail"]
    assert proj.exists()

    resp_empty = await client.post(
        "/api/projects/bulk-delete",
        json={"names": [], "confirm": True},
    )
    assert resp_empty.status_code == 400
    assert "Select at least one folder" in resp_empty.json()["detail"]


@pytest.mark.asyncio
async def test_delete_project_moves_to_trash_and_records_tombstone(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    trash_dir = isolated_workspace["trash"]

    proj = workspace / "alpha-app"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "main.py").write_text("print('hello')")
    resolved_before = proj.resolve()

    resp = await client.delete("/api/projects/alpha-app?confirm=true")
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["deleted"] is True
    assert data["name"] == "alpha-app"
    assert data["original_path"] == str(resolved_before)
    trash_path = Path(data["trash_path"])
    assert trash_path.parent == trash_dir
    assert not proj.exists()
    assert trash_path.is_dir()
    assert (trash_path / "src" / "main.py").read_text() == "print('hello')"
    assert recent_deletes.is_id_recent(f"project:{resolved_before}")


@pytest.mark.asyncio
async def test_delete_project_handles_trash_name_collision_safely(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    trash_dir = isolated_workspace["trash"]

    # Existing folder with the same name already in Trash.
    existing_in_trash = trash_dir / "notes"
    existing_in_trash.mkdir()
    (existing_in_trash / "old.txt").write_text("do not overwrite")

    proj = workspace / "notes"
    proj.mkdir()
    (proj / "fresh.txt").write_text("newly trashed")

    resp = await client.delete("/api/projects/notes?confirm=true")
    assert resp.status_code == 200, resp.text
    data = resp.json()

    moved_path = Path(data["trash_path"])
    assert moved_path != existing_in_trash
    assert moved_path.name.startswith("notes-")
    assert (existing_in_trash / "old.txt").read_text() == "do not overwrite"
    assert (moved_path / "fresh.txt").read_text() == "newly trashed"
    assert not proj.exists()


@pytest.mark.asyncio
async def test_delete_project_rejects_traversal_hidden_and_skipped(client, isolated_workspace):
    from fastapi import HTTPException
    from routers.projects import _move_project_to_trash

    workspace = isolated_workspace["workspace"]
    outside = isolated_workspace["tmp_path"] / "outside-secret"
    outside.mkdir()
    (workspace / ".hidden-dir").mkdir()
    (workspace / "node_modules").mkdir()

    for bad_name in ("", ".", "..", "../outside-secret", "sub/dir", "sub\\dir", "a\x00b", ".hidden-dir", "node_modules"):
        with pytest.raises(HTTPException) as exc_info:
            _move_project_to_trash(bad_name)
        assert exc_info.value.status_code == 400, f"Expected 400 for {bad_name!r}, got {exc_info.value.status_code}"

    # Verify via HTTP as well.
    resp_hidden = await client.delete("/api/projects/.hidden-dir?confirm=true")
    assert resp_hidden.status_code == 400
    assert (workspace / ".hidden-dir").exists()

    resp_skip = await client.delete("/api/projects/node_modules?confirm=true")
    assert resp_skip.status_code == 400
    assert (workspace / "node_modules").exists()

    resp_bulk_traversal = await client.post(
        "/api/projects/bulk-delete",
        json={"names": ["../outside-secret", "..", ".hidden-dir"], "confirm": True},
    )
    assert resp_bulk_traversal.status_code == 200
    body = resp_bulk_traversal.json()
    assert body["deleted_count"] == 0
    assert body["failed_count"] == 3
    assert outside.exists()


@pytest.mark.asyncio
async def test_delete_project_rejects_symlink(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    outside = isolated_workspace["tmp_path"] / "real-target"
    outside.mkdir()
    (outside / "keep.txt").write_text("important")

    link = workspace / "linked-project"
    link.symlink_to(outside)

    resp = await client.delete("/api/projects/linked-project?confirm=true")
    assert resp.status_code == 400
    assert link.is_symlink()
    assert (outside / "keep.txt").exists()


@pytest.mark.asyncio
async def test_delete_project_returns_404_for_missing_or_file(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    plain_file = workspace / "just-a-file.txt"
    plain_file.write_text("not a folder")

    resp_missing = await client.delete("/api/projects/does-not-exist?confirm=true")
    assert resp_missing.status_code == 404
    assert "Project folder not found" in resp_missing.json()["detail"]

    resp_file = await client.delete("/api/projects/just-a-file.txt?confirm=true")
    assert resp_file.status_code == 404
    assert "Project folder not found" in resp_file.json()["detail"]
    assert plain_file.exists()


@pytest.mark.asyncio
async def test_delete_project_refuses_active_repo_and_core_app_dirs(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    active_proj = workspace / "active-repo"
    active_proj.mkdir()

    with patch("routers.projects.get_active_repo_path", return_value=active_proj):
        resp_active = await client.delete("/api/projects/active-repo?confirm=true")
    assert resp_active.status_code == 409
    assert "active repository" in resp_active.json()["detail"].lower()
    assert active_proj.exists()

    # Refuses deleting PROJECT_ROOT itself.
    app_root_proj = workspace / "youros-app"
    app_root_proj.mkdir()
    with patch("routers.projects.PROJECT_ROOT", app_root_proj):
        resp_root = await client.delete("/api/projects/youros-app?confirm=true")
    assert resp_root.status_code == 409
    assert app_root_proj.exists()

    # Refuses deleting core app directories when projects root is PROJECT_ROOT.
    core_api = workspace / "api"
    core_api.mkdir()
    core_app = workspace / "app"
    core_app.mkdir()
    with patch("routers.projects.PROJECT_ROOT", workspace):
        resp_api = await client.delete("/api/projects/api?confirm=true")
        resp_app = await client.delete("/api/projects/app?confirm=true")
    assert resp_api.status_code == 409
    assert "core yourOS application folder" in resp_api.json()["detail"]
    assert resp_app.status_code == 409
    assert core_api.exists()
    assert core_app.exists()


@pytest.mark.asyncio
async def test_bulk_delete_moves_multiple_and_reports_partial_failures(client, isolated_workspace):
    workspace = isolated_workspace["workspace"]
    trash_dir = isolated_workspace["trash"]

    proj_a = workspace / "proj-a"
    proj_a.mkdir()
    (proj_a / "a.txt").write_text("a")

    proj_b = workspace / "proj-b"
    proj_b.mkdir()
    (proj_b / "b.txt").write_text("b")

    active_proj = workspace / "active-proj"
    active_proj.mkdir()

    with patch("routers.projects.get_active_repo_path", return_value=active_proj):
        resp = await client.post(
            "/api/projects/bulk-delete",
            json={
                "names": ["proj-a", "proj-b", "proj-a", "active-proj", "missing-proj"],
                "confirm": True,
            },
        )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["deleted_count"] == 2
    assert data["failed_count"] == 2

    deleted_names = [item["name"] for item in data["deleted"]]
    assert deleted_names == ["proj-a", "proj-b"]
    assert not proj_a.exists()
    assert not proj_b.exists()
    assert (trash_dir / "proj-a" / "a.txt").read_text() == "a"
    assert (trash_dir / "proj-b" / "b.txt").read_text() == "b"

    failed_by_name = {item["name"]: item["reason"] for item in data["failed"]}
    assert set(failed_by_name.keys()) == {"active-proj", "missing-proj"}
    assert "active repository" in failed_by_name["active-proj"].lower()
    assert active_proj.exists()


def test_trash_dir_defaults_by_platform(tmp_path):
    from routers.projects import _trash_dir

    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()

    env_without_override = {k: v for k, v in os.environ.items() if k != "YOUROS_TRASH_DIR"}
    with (
        patch.dict(os.environ, env_without_override, clear=True),
        patch("routers.projects.Path.home", return_value=fake_home),
        patch("routers.projects.sys.platform", "darwin"),
    ):
        darwin_trash = _trash_dir()
        assert darwin_trash == fake_home / ".Trash"
        assert darwin_trash.is_dir()

    with (
        patch.dict(os.environ, env_without_override, clear=True),
        patch("routers.projects.Path.home", return_value=fake_home),
        patch("routers.projects.sys.platform", "linux"),
    ):
        linux_trash = _trash_dir()
        assert linux_trash == fake_home / ".local" / "share" / "Trash" / "files"
        assert linux_trash.is_dir()
