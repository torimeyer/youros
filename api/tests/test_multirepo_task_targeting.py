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
    target_repo = tmp_path / "demo-web-app"
    active_repo.mkdir()
    target_repo.mkdir()

    fake_repos = {
        "repos": [
            {"name": "torios", "path": str(active_repo), "is_active": True},
            {"name": "demo-web-app", "path": str(target_repo), "is_active": False},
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
    repo_b = tmp_path / "demo-web-app"
    repo_a.mkdir()
    repo_b.mkdir()

    fake_repos = [
        {"name": "torios", "path": str(repo_a), "is_active": True},
        {"name": "demo-web-app", "path": str(repo_b), "is_active": False},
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
                "text": "Fix bedroom wallpaper zoom in demo-web-app",
                "app_name": "Safari",
                "auto_commit": True,
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["committed"] is True
    assert body["repo_name"] == "demo-web-app"
    assert mock_add.call_args.kwargs.get("repo_path") == str(repo_b)


def _init_project_with_task(repo: Path, task_id: str = "→12", status: str = "open") -> Path:
    import json

    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    needles = repo / ".ostk" / "needles"
    needles.mkdir(parents=True, exist_ok=True)
    issues = needles / "issues.jsonl"
    issues.write_text(
        json.dumps(
            {
                "id": task_id,
                "title": f"Task in {repo.name}",
                "priority": "P1",
                "status": status,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return issues


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["query", "body"])
async def test_closing_task_from_screen_showing_a_after_switching_to_b_changes_nothing_in_b(
    client, tmp_path: Path, monkeypatch, via: str
):
    """Section 1.0: closing task 12 from a screen showing A, after switching to B, refuses 409 and leaves B untouched."""
    import os
    from routers import tasks as tasks_mod
    from services import settings_store as ss_mod

    repo_a = tmp_path / "project-a"
    repo_b = tmp_path / "project-b"
    _init_project_with_task(repo_a, "→12", status="open")
    b_issues = _init_project_with_task(repo_b, "→12", status="open")
    b_before = b_issues.read_text(encoding="utf-8")

    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)
    tasks_mod._recent_closes.clear()
    clean_env = {
        k: v for k, v in os.environ.items() if k not in ("OSTK_PROJECT_ROOT", "OSTK_ROOT")
    }

    with patch.dict(os.environ, clean_env, clear=True):
        # User switched active project from A to B.
        ss_mod.save_settings({"active_repo_path": str(repo_b)})
        mock_close = AsyncMock(return_value="closed")
        with patch.object(tasks_mod.ostk, "close_task", mock_close):
            if via == "query":
                resp = await client.post(
                    "/api/tasks/12/close",
                    params={"source": "user", "repo_path": str(repo_a)},
                    json={"reason": "completed"},
                )
            else:
                resp = await client.post(
                    "/api/tasks/12/close",
                    params={"source": "user"},
                    json={"reason": "completed", "repo_path": str(repo_a)},
                )

    assert resp.status_code == 409
    assert resp.json()["detail"] == "You switched projects. Refresh and try again."
    mock_close.assert_not_awaited()
    assert b_issues.read_text(encoding="utf-8") == b_before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path,params,json_body",
    [
        ("POST", "/api/tasks", {"repo_path": "__REPO_A__"}, {"title": "Add stale task", "priority": "P1"}),
        ("POST", "/api/tasks/12/reopen", {"repo_path": "__REPO_A__"}, None),
        ("POST", "/api/tasks/12/shelve", None, {"repo_path": "__REPO_A__"}),
        ("POST", "/api/tasks/12/unshelve", {"repo_path": "__REPO_A__"}, None),
        ("DELETE", "/api/tasks/12", {"source": "user", "repo_path": "__REPO_A__"}, None),
        ("PATCH", "/api/tasks/12", None, {"title": "Renamed in wrong project", "repo_path": "__REPO_A__"}),
        ("POST", "/api/tasks/reorder", None, {"task_id": "→12", "new_priority": "P0", "position": 0, "repo_path": "__REPO_A__"}),
        ("POST", "/api/tasks/delete-all", None, {"status": "open", "repo_path": "__REPO_A__"}),
        ("POST", "/api/tasks/12/labels/lbl-1", {"repo_path": "__REPO_A__"}, None),
        ("DELETE", "/api/tasks/12/labels/lbl-1", {"repo_path": "__REPO_A__"}, None),
        ("POST", "/api/tasks/12/labels/auto", {"repo_path": "__REPO_A__"}, None),
        ("POST", "/api/tasks/backfill-labels", {"repo_path": "__REPO_A__"}, None),
        ("POST", "/api/tasks/12/commit", None, {"message": "wrong project save", "repo_path": "__REPO_A__"}),
        ("POST", "/api/tasks/12/link", None, {"target": "→13", "relation": "blocks", "repo_path": "__REPO_A__"}),
        ("DELETE", "/api/tasks/12/link", {"target": "→13", "relation": "blocks", "repo_path": "__REPO_A__"}, None),
        ("POST", "/api/tasks/cleanup-session-duplicates", {"repo_path": "__REPO_A__"}, None),
        ("POST", "/api/tasks/cleanup-test-artifacts", {"repo_path": "__REPO_A__"}, None),
        ("POST", "/api/tasks/12/complete-verified", None, {"repo_path": "__REPO_A__"}),
        ("POST", "/api/tasks/12/handoff-runtime", None, {"target_runtime": "claude", "repo_path": "__REPO_A__"}),
    ],
)
async def test_task_mutations_refuse_project_mismatch_before_touching_project_b(
    client, tmp_path: Path, monkeypatch, method: str, path: str, params, json_body
):
    """Every task mutation refuses with 409 when repo_path names Project A while Project B is active."""
    import os
    from routers import agents as agents_mod
    from routers import tasks as tasks_mod
    from services import settings_store as ss_mod

    repo_a = tmp_path / "project-a"
    repo_b = tmp_path / "project-b"
    _init_project_with_task(repo_a, "→12")
    b_issues = _init_project_with_task(repo_b, "→12")
    b_before = b_issues.read_text(encoding="utf-8")

    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)
    monkeypatch.setattr(agents_mod, "agent_metadata", {})
    clean_env = {
        k: v for k, v in os.environ.items() if k not in ("OSTK_PROJECT_ROOT", "OSTK_ROOT")
    }

    resolved_params = (
        {k: (str(repo_a) if v == "__REPO_A__" else v) for k, v in params.items()}
        if params
        else None
    )
    resolved_json = (
        {k: (str(repo_a) if v == "__REPO_A__" else v) for k, v in json_body.items()}
        if json_body
        else None
    )

    with patch.dict(os.environ, clean_env, clear=True):
        ss_mod.save_settings({"active_repo_path": str(repo_b)})
        resp = await client.request(method, path, params=resolved_params, json=resolved_json)

    assert resp.status_code == 409, f"{method} {path} returned {resp.status_code}: {resp.text}"
    assert resp.json()["detail"] == "You switched projects. Refresh and try again."
    assert b_issues.read_text(encoding="utf-8") == b_before


@pytest.mark.asyncio
async def test_task_mutation_accepts_canonical_worktree_of_active_project(
    client, tmp_path: Path, monkeypatch
):
    """A worktree path of the active repository canonicalizes to the same project and is accepted."""
    import os
    from routers import tasks as tasks_mod
    from services import settings_store as ss_mod

    repo_b = tmp_path / "project-b"
    _init_project_with_task(repo_b, "→12")
    wt_gitdir = repo_b / ".git" / "worktrees" / "wt-1"
    wt_gitdir.mkdir(parents=True)
    (wt_gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    wt_dir = tmp_path / "project-b-wt-1"
    wt_dir.mkdir()
    (wt_dir / ".git").write_text(f"gitdir: {wt_gitdir}\n", encoding="utf-8")

    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)
    tasks_mod._recent_closes.clear()
    clean_env = {
        k: v for k, v in os.environ.items() if k not in ("OSTK_PROJECT_ROOT", "OSTK_ROOT")
    }

    mock_close = AsyncMock(return_value="closed →12")
    with patch.dict(os.environ, clean_env, clear=True):
        ss_mod.save_settings({"active_repo_path": str(repo_b)})
        with patch.object(tasks_mod.ostk, "close_task", mock_close):
            resp = await client.post(
                "/api/tasks/12/close",
                params={"source": "user", "repo_path": str(wt_dir)},
                json={"reason": "completed"},
            )

    assert resp.status_code == 200
    mock_close.assert_awaited_once_with("→12", closed_reason="completed")


@pytest.mark.asyncio
async def test_complete_verified_force_requires_local_mac_owner_approval(
    client, tmp_path: Path
):
    """Force-completing an unverified task requires local Mac owner approval and refuses 403 when denied or remote."""
    from fastapi import HTTPException
    from services.git_receipts import GitReceiptResult

    repo = tmp_path / "repo"
    _init_project_with_task(repo, "→42")
    unverified_receipt = GitReceiptResult(
        verified=False,
        commits=[],
        diff_stat="",
        changed_files=[],
        trace_linked=False,
        test_runs=[],
        missing_reasons=["No commits linked to task 42"],
        repo_root=str(repo),
    )

    with (
        patch("routers.tasks.ostk") as mock_ostk,
        patch("services.git_receipts.verify_task_receipt", return_value=unverified_receipt),
        patch(
            "services.native_approval.authorize",
            AsyncMock(side_effect=HTTPException(status_code=403, detail="This action requires the local Mac.")),
        ) as mock_deny,
    ):
        mock_ostk.cwd = str(repo)
        mock_ostk.close_task = AsyncMock(return_value="closed")
        mock_ostk.list_tasks = AsyncMock(return_value=[])

        denied_resp = await client.post(
            "/api/tasks/42/complete-verified",
            json={"repo_path": str(repo), "force": True, "auto_spawn": False},
        )

    assert denied_resp.status_code == 403
    mock_deny.assert_awaited_once_with("review.override", "force-complete task 42")
    mock_ostk.close_task.assert_not_awaited()

    with (
        patch("routers.tasks.ostk") as mock_ostk_ok,
        patch("services.git_receipts.verify_task_receipt", return_value=unverified_receipt),
        patch(
            "services.native_approval.authorize",
            AsyncMock(return_value="Mac owner"),
        ) as mock_approve,
    ):
        mock_ostk_ok.cwd = str(repo)
        mock_ostk_ok.close_task = AsyncMock(return_value="closed")
        mock_ostk_ok.list_tasks = AsyncMock(return_value=[])

        ok_resp = await client.post(
            "/api/tasks/42/complete-verified",
            json={"repo_path": str(repo), "force": True, "auto_spawn": False},
        )

    assert ok_resp.status_code == 200, ok_resp.text
    mock_approve.assert_awaited_once_with("review.override", "force-complete task 42")
    mock_ostk_ok.close_task.assert_awaited_once_with("→42", closed_reason="completed")
    assert ok_resp.json()["closed"] is True
    assert ok_resp.json()["receipt"]["approved_by"] == "Mac owner"

