"""Tests for multi-repo task targeting (POST /api/tasks + capture + ostk.add_task)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_create_task_with_approved_repo_path_targets_repo_without_flipping_active(
    client, tmp_path: Path
):
    active_repo = tmp_path / "torios"
    target_repo = tmp_path / "pepper-runway"
    active_repo.mkdir()
    target_repo.mkdir()

    fake_repos = {
        "repos": [
            {"name": "torios", "path": str(active_repo), "is_active": True},
            {"name": "pepper-runway", "path": str(target_repo), "is_active": False},
        ],
        "active_repo_path": str(active_repo),
    }

    mock_add = AsyncMock(return_value="added →5001: Fix sticker placement on iPad [P1]")
    with (
        patch("routers.projects.list_git_repos", AsyncMock(return_value=fake_repos)),
        patch("routers.tasks.ostk.add_task", mock_add),
        patch("routers.tasks.schedule_auto_labels"),
    ):
        resp = await client.post(
            "/api/tasks",
            json={
                "title": "Fix sticker placement on iPad",
                "priority": "P1",
                "repo_path": str(target_repo),
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["task_id"] == "→5001"
    assert body["repo_path"] == str(target_repo.resolve())
    mock_add.assert_awaited_once_with(
        "Fix sticker placement on iPad",
        "P1",
        description="",
        repo_path=str(target_repo.resolve()),
    )


@pytest.mark.asyncio
async def test_create_task_rejects_unapproved_repo_path(client, tmp_path: Path):
    approved_repo = tmp_path / "torios"
    unknown_dir = tmp_path / "not-a-repo"
    approved_repo.mkdir()
    unknown_dir.mkdir()

    fake_repos = {
        "repos": [{"name": "torios", "path": str(approved_repo), "is_active": True}],
        "active_repo_path": str(approved_repo),
    }

    mock_add = AsyncMock(return_value="Created →5002")
    with (
        patch("routers.projects.list_git_repos", AsyncMock(return_value=fake_repos)),
        patch("routers.tasks.ostk.add_task", mock_add),
    ):
        resp = await client.post(
            "/api/tasks",
            json={
                "title": "Should not write outside discovered repos",
                "priority": "P2",
                "repo_path": str(unknown_dir),
            },
        )

    assert resp.status_code == 400
    assert "discovered project repositories" in resp.json()["detail"]
    mock_add.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_task_without_repo_path_preserves_legacy_add_task_signature(client):
    mock_add = AsyncMock(return_value="Created →5003")
    with (
        patch("routers.tasks.ostk.add_task", mock_add),
        patch("routers.tasks.schedule_auto_labels"),
    ):
        resp = await client.post(
            "/api/tasks",
            json={"title": "Regular active repo task", "priority": "P2"},
        )

    assert resp.status_code == 200
    assert "repo_path" not in resp.json()
    mock_add.assert_awaited_once_with("Regular active repo task", "P2", description="")


@pytest.mark.asyncio
async def test_ostk_add_task_foreign_repo_skips_active_socket_and_uses_target_cwd(tmp_path: Path):
    from services.ostk import OstkService

    active_repo = tmp_path / "active-repo"
    other_repo = tmp_path / "other-repo"
    active_repo.mkdir()
    other_repo.mkdir()

    svc = OstkService(cwd=str(active_repo))
    mock_socket = AsyncMock(return_value="SHOULD_NOT_USE_ACTIVE_SOCKET")
    mock_proc = MagicMock(returncode=0, stdout="Created →5004\n", stderr="")

    with (
        patch.object(svc, "_try_socket", mock_socket),
        patch("subprocess.run", return_value=mock_proc) as mock_run,
    ):
        out = await svc.add_task(
            "Add tests in other repo",
            priority="P1",
            description="Target another repo",
            repo_path=str(other_repo),
        )

    assert out == "Created →5004"
    mock_socket.assert_not_awaited()
    assert mock_run.called
    assert mock_run.call_args.kwargs["cwd"] == str(other_repo.resolve())


@pytest.mark.asyncio
async def test_capture_context_auto_commit_forwards_repo_path_to_ostk_add_task(
    client, tmp_path: Path
):
    repo_a = tmp_path / "torios"
    repo_b = tmp_path / "pepper-runway"
    repo_a.mkdir()
    repo_b.mkdir()

    fake_repos = [
        {"name": "torios", "path": str(repo_a), "is_active": True},
        {"name": "pepper-runway", "path": str(repo_b), "is_active": False},
    ]

    mock_add = AsyncMock(return_value="Created →5005")
    with (
        patch("routers.capture._discover_repos", AsyncMock(return_value=fake_repos)),
        patch("routers.capture.ostk.add_task", mock_add),
        patch("routers.capture.task_source_store.set_source"),
        patch("routers.capture.schedule_auto_labels"),
    ):
        resp = await client.post(
            "/api/capture/context",
            json={
                "text": "Fix bedroom wallpaper zoom in pepper-runway",
                "app_name": "Safari",
                "auto_commit": True,
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["committed"] is True
    assert body["repo_name"] == "pepper-runway"
    assert mock_add.call_args.kwargs.get("repo_path") == str(repo_b)
