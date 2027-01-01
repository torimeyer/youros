"""Tests for the Phase 2A active repository seam and repo discovery endpoints.

Covers:
1. Default fallback to PROJECT_ROOT when active_repo_path is unset/None.
2. OSTK_PROJECT_ROOT / OSTK_ROOT environment variable precedence.
3. POST /api/projects/active-repo validation (rejects missing or non-git dirs with 400).
4. POST /api/projects/active-repo acceptance of both standard .git directories and
   worktree .git files, updating settings, get_active_repo_path(), get_effective_root(),
   and OstkService.cwd, plus resetting back to None / PROJECT_ROOT.
5. GET /api/projects/repos local git repository discovery, deduplication, active flag,
   and fast in-memory .git/HEAD branch parsing.
6. Read-only file preview (_resolve_readable_path / GET /api/files/read) inside the
   selected active external repository.
7. Repo-scoped routing in specs.py and sessions.py when active_repo_path points to an
   external repository.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest


def _clean_root_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k not in ("OSTK_PROJECT_ROOT", "OSTK_ROOT")
    }


def test_default_settings_and_fallback_to_project_root():
    """active_repo_path defaults to None and falls back to PROJECT_ROOT."""
    import config
    from models.schemas import Settings, SettingsResponse, SettingsUpdate
    from services import settings_store as ss_mod
    from services.ostk import get_effective_root

    repo_root = Path(__file__).resolve().parent.parent.parent
    default_json = json.loads((repo_root / "settings.default.json").read_text())
    assert "active_repo_path" in default_json
    assert default_json["active_repo_path"] is None

    assert Settings().active_repo_path is None
    assert SettingsResponse().active_repo_path is None
    upd = SettingsUpdate(active_repo_path="/tmp/demo-repo")
    assert upd.active_repo_path == "/tmp/demo-repo"

    loaded = ss_mod.load_settings()
    assert loaded["active_repo_path"] is None

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        assert config.get_active_repo_path() == Path(config.PROJECT_ROOT)
        assert get_effective_root() == Path(config.PROJECT_ROOT)


def test_env_var_takes_priority_over_saved_active_repo_path(tmp_path):
    """OSTK_PROJECT_ROOT and OSTK_ROOT override saved active_repo_path."""
    import config
    from services import settings_store as ss_mod
    from services.ostk import get_effective_root

    ext_repo = tmp_path / "ext-repo"
    (ext_repo / ".git").mkdir(parents=True)
    ss_mod.save_settings({"active_repo_path": str(ext_repo)})

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        assert config.get_active_repo_path() == ext_repo.resolve()
        assert get_effective_root() == ext_repo.resolve()

    worktree_override = tmp_path / "spawn-worktree"
    worktree_override.mkdir()
    env_with_override = {**_clean_root_env(), "OSTK_PROJECT_ROOT": str(worktree_override)}
    with patch.dict(os.environ, env_with_override, clear=True):
        assert config.get_active_repo_path() == worktree_override
        assert get_effective_root() == worktree_override


@pytest.mark.asyncio
async def test_post_active_repo_rejects_missing_or_non_git_dir(client, tmp_path):
    """POST /api/projects/active-repo returns 400 for missing, file, or non-git paths."""
    missing = tmp_path / "does-not-exist"
    resp_missing = await client.post(
        "/api/projects/active-repo",
        json={"path": str(missing)},
    )
    assert resp_missing.status_code == 400

    plain_dir = tmp_path / "plain-folder"
    plain_dir.mkdir()
    resp_plain = await client.post(
        "/api/projects/active-repo",
        json={"path": str(plain_dir)},
    )
    assert resp_plain.status_code == 400

    regular_file = tmp_path / "notes.txt"
    regular_file.write_text("hello")
    resp_file = await client.post(
        "/api/projects/active-repo",
        json={"path": str(regular_file)},
    )
    assert resp_file.status_code == 400


@pytest.mark.asyncio
async def test_post_active_repo_switches_effective_root_and_resets(client, tmp_path):
    """POST /api/projects/active-repo accepts .git dir and worktree .git file, and resets on None/empty."""
    import config
    from services import settings_store as ss_mod
    from services.ostk import get_effective_root, ostk

    ext_repo = tmp_path / "ext-repo"
    (ext_repo / ".git").mkdir(parents=True)
    (ext_repo / ".git" / "HEAD").write_text("ref: refs/heads/feat/seam-test\n")

    ss_mod.save_settings({"instance_name": "CustomOS"})

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        resp = await client.post(
            "/api/projects/active-repo",
            json={"path": str(ext_repo)},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["active_repo_path"] == str(ext_repo.resolve())
        assert payload["name"] == "ext-repo"

        assert config.get_active_repo_path() == ext_repo.resolve()
        assert get_effective_root() == ext_repo.resolve()
        assert ostk.cwd == str(ext_repo.resolve())

        saved = ss_mod.load_settings()
        assert saved["active_repo_path"] == str(ext_repo.resolve())
        assert saved["instance_name"] == "CustomOS"

        # Verify git worktree (.git file pointing at gitdir) is also accepted.
        wt_gitdir = tmp_path / "gitdirs" / "wt-1"
        wt_gitdir.mkdir(parents=True)
        (wt_gitdir / "HEAD").write_text("ref: refs/heads/feat/worktree-branch\n")
        wt_repo = tmp_path / "wt-repo"
        wt_repo.mkdir()
        (wt_repo / ".git").write_text(f"gitdir: {wt_gitdir}\n")

        resp_wt = await client.post(
            "/api/projects/active-repo",
            json={"path": str(wt_repo)},
        )
        assert resp_wt.status_code == 200
        assert resp_wt.json()["active_repo_path"] == str(wt_repo.resolve())
        assert get_effective_root() == wt_repo.resolve()

        # Reset with None
        resp_reset = await client.post(
            "/api/projects/active-repo",
            json={"path": None},
        )
        assert resp_reset.status_code == 200
        assert resp_reset.json()["active_repo_path"] == str(Path(config.PROJECT_ROOT))
        assert ss_mod.load_settings()["active_repo_path"] is None
        assert get_effective_root() == Path(config.PROJECT_ROOT)

        # Activate again and reset with empty string ""
        await client.post("/api/projects/active-repo", json={"path": str(ext_repo)})
        resp_empty = await client.post("/api/projects/active-repo", json={"path": ""})
        assert resp_empty.status_code == 200
        assert ss_mod.load_settings()["active_repo_path"] is None
        assert get_effective_root() == Path(config.PROJECT_ROOT)


@pytest.mark.asyncio
async def test_get_projects_repos_discovers_repos_and_parses_branch(client, tmp_path, monkeypatch):
    """GET /api/projects/repos lists discovered git repos, active status, and .git/HEAD branch."""
    import routers.projects as projects_mod

    fake_home = tmp_path / "fake-home"
    fake_youros = tmp_path / "fake-youros"
    claude_dir = fake_home / "claude"
    sibling_repo = claude_dir / "sibling-service"
    (sibling_repo / ".git").mkdir(parents=True)
    (sibling_repo / ".git" / "HEAD").write_text("a1b2c3d4e5f60718293a4b5c6d7e8f9012345678\n")

    non_git_dir = claude_dir / "notes-only"
    non_git_dir.mkdir(parents=True)

    ext_repo = tmp_path / "outside-active-repo"
    (ext_repo / ".git").mkdir(parents=True)
    (ext_repo / ".git" / "HEAD").write_text("ref: refs/heads/feat/active-branch\n")

    torios_repo = tmp_path / "torios-main"
    (torios_repo / ".git").mkdir(parents=True)
    (torios_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

    monkeypatch.setattr(projects_mod, "TORIOS_DIR", torios_repo)
    monkeypatch.setattr(projects_mod, "youros_home", lambda: fake_youros)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        post_resp = await client.post(
            "/api/projects/active-repo",
            json={"path": str(ext_repo)},
        )
        assert post_resp.status_code == 200

        resp = await client.get("/api/projects/repos")
        assert resp.status_code == 200
        data = resp.json()

        assert data["active_repo_path"] == str(ext_repo.resolve())
        repos = data["repos"]
        paths = [r["path"] for r in repos]
        # Must be deduplicated
        assert len(paths) == len(set(paths))

        by_name = {r["name"]: r for r in repos}
        assert "outside-active-repo" in by_name
        assert by_name["outside-active-repo"]["is_active"] is True
        assert by_name["outside-active-repo"]["branch"] == "feat/active-branch"

        assert "torios-main" in by_name
        assert by_name["torios-main"]["is_active"] is False
        assert by_name["torios-main"]["branch"] == "main"

        assert "sibling-service" in by_name
        assert by_name["sibling-service"]["is_active"] is False
        assert by_name["sibling-service"]["branch"] == "a1b2c3d"

        assert "notes-only" not in by_name


@pytest.mark.asyncio
async def test_files_read_allows_active_external_repo(client, tmp_path, monkeypatch):
    """GET /api/files/read permits reading files inside the active external repository."""
    main_repo = tmp_path / "main-workspace"
    (main_repo / ".git").mkdir(parents=True)
    monkeypatch.setattr("config.PROJECT_ROOT", main_repo)
    monkeypatch.setattr("routers.projects.TORIOS_DIR", main_repo)

    ext_repo = tmp_path / "ext-readable"
    (ext_repo / ".git").mkdir(parents=True)
    readme = ext_repo / "README.md"
    readme.write_text("# External Repo\nHello world.\n")

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        # Before activating, a sibling external path outside workspace/myos is 403.
        denied = await client.get("/api/files/read", params={"path": str(readme)})
        assert denied.status_code == 403

        activate = await client.post(
            "/api/projects/active-repo",
            json={"path": str(ext_repo)},
        )
        assert activate.status_code == 200

        allowed = await client.get("/api/files/read", params={"path": str(readme)})
        assert allowed.status_code == 200
        assert "Hello world." in allowed.json()["content"]


@pytest.mark.asyncio
async def test_specs_and_sessions_route_to_active_repo(client, tmp_path):
    """Switching active_repo_path routes repo-relative specs and .ostk sessions to that repo."""
    ext_repo = tmp_path / "ext-routed"
    (ext_repo / ".git").mkdir(parents=True)

    # 1. Seed a repo-relative spec in ext_repo
    spec_file = ext_repo / "docs" / "spec" / "ext-feature.md"
    spec_file.parent.mkdir(parents=True, exist_ok=True)
    spec_file.write_text(
        "---\ntitle: External Feature\nstatus: spec\n---\nOld body content.\n",
        encoding="utf-8",
    )

    # 2. Seed an active ostk session in ext_repo/.ostk/sessions/
    sess_dir = ext_repo / ".ostk" / "sessions" / "ext-session-42"
    sess_dir.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    (sess_dir / "events.jsonl").write_text(
        json.dumps({"ts": now_iso, "kind": "tool_call", "data": {"tool": "read"}}) + "\n",
        encoding="utf-8",
    )

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        activate = await client.post(
            "/api/projects/active-repo",
            json={"path": str(ext_repo)},
        )
        assert activate.status_code == 200

        # Spec patch routes to ext_repo/docs/spec/ext-feature.md
        patch_resp = await client.patch(
            "/api/specs/docs/spec/ext-feature.md/body",
            json={"body": "Updated body in external repo.\n"},
        )
        assert patch_resp.status_code == 200
        updated_text = spec_file.read_text(encoding="utf-8")
        assert "title: External Feature" in updated_text
        assert "Updated body in external repo." in updated_text

        # Sessions endpoint reads from ext_repo/.ostk/sessions/
        sess_resp = await client.get("/api/sessions/active")
        assert sess_resp.status_code == 200
        session_ids = [s["session_id"] for s in sess_resp.json()["sessions"]]
        assert "ext-session-42" in session_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["close", "delete", "reopen"])
async def test_switching_projects_mid_change_never_touches_the_other_project(tmp_path, monkeypatch, change):
    """Both projects have a task 12. Only the one we started in may change."""
    from services import ostk as ostk_module
    from services.ostk import OstkService

    a, b = tmp_path / "a", tmp_path / "b"
    for repo, status in ((a, "closed" if change == "reopen" else "open"), (b, "closed")):
        store = repo / ".ostk" / "needles"
        store.mkdir(parents=True)
        (store / "issues.jsonl").write_text(
            json.dumps({"id": "\u219212", "title": repo.name, "status": status}) + "\n"
        )
    b_store = b / ".ostk" / "needles" / "issues.jsonl"
    if change != "reopen":
        b_store.write_text(json.dumps({"id": "\u219212", "title": "b", "status": "open"}) + "\n")
    before = b_store.read_text()
    active = {"repo": a}
    monkeypatch.setattr(ostk_module, "get_effective_root", lambda: active["repo"])
    service = OstkService()

    async def switch_while_running(*args, **kwargs):
        active["repo"] = b
        return "ok"

    monkeypatch.setattr(service, "_run", switch_while_running)
    if change == "close":
        await service.close_task("\u219212", "completed")
    elif change == "delete":
        await service.delete_task("\u219212")
    else:
        async with ostk_module._get_close_task_lock():  # wait in line, then switch
            waiting = __import__("asyncio").create_task(service.reopen_task("\u219212"))
            await __import__("asyncio").sleep(0.01)
            active["repo"] = b
        await waiting

    assert b_store.read_text() == before
    a_rows = [json.loads(r) for r in (a / ".ostk/needles/issues.jsonl").read_text().splitlines() if r]
    if change == "delete":
        assert a_rows == []
    elif change == "close":
        assert a_rows[0]["closed_reason"] == "completed"
    else:
        assert a_rows[0]["status"] == "open"
    assert service.cwd == str(b)


@pytest.mark.asyncio
async def test_cleanup_after_a_delete_stays_in_the_same_project(tmp_path, monkeypatch):
    """The task's saved plan link is removed from the project it was in."""
    from unittest.mock import AsyncMock

    from routers import tasks as tasks_mod
    from services import ostk as ostk_module

    active = {"repo": tmp_path / "a"}
    monkeypatch.setattr(ostk_module, "get_effective_root", lambda: active["repo"])
    cleaned = []

    async def switch(_task_id):
        active["repo"] = tmp_path / "b"
        return "ok"

    monkeypatch.setattr(tasks_mod.ostk, "list_tasks", AsyncMock(return_value=[]))
    monkeypatch.setattr(tasks_mod.ostk, "delete_task", switch)
    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)
    monkeypatch.setattr(
        tasks_mod.task_source_store, "remove_task", lambda tid, repo_path=None: cleaned.append(repo_path)
    )
    await tasks_mod.delete_task("990012")
    assert cleaned == [str(tmp_path / "a")]


@pytest.mark.asyncio
async def test_switching_project_mid_close_task_advances_original_project_spec_only(
    client, tmp_path, monkeypatch
):
    """Switching active_repo_path during close_task still completes Project A's spec and leaves Project B untouched."""
    from routers import specs as specs_mod
    from routers import tasks as tasks_mod
    from services import settings_store as ss_mod

    a, b = tmp_path / "proj-a", tmp_path / "proj-b"
    rel_spec = "docs/spec/shared-plan.md"
    for repo in (a, b):
        (repo / ".git").mkdir(parents=True)
        needles = repo / ".ostk" / "needles"
        needles.mkdir(parents=True)
        (needles / "issues.jsonl").write_text(
            json.dumps({"id": "\u219277", "title": f"Task in {repo.name}", "status": "open"}) + "\n",
            encoding="utf-8",
        )
        spec_file = repo / rel_spec
        spec_file.parent.mkdir(parents=True)
        spec_file.write_text(
            f"---\ntitle: Shared Plan ({repo.name})\nstatus: building\n---\n\n- [x] Done\n",
            encoding="utf-8",
        )

    b_spec_before = (b / rel_spec).read_text(encoding="utf-8")
    b_issues_before = (b / ".ostk" / "needles" / "issues.jsonl").read_text(encoding="utf-8")

    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)
    monkeypatch.setitem(specs_mod._spec_task_origin, "77", rel_spec)
    tasks_mod._recent_closes.clear()

    async def fake_ostk_cli_with_switch(*args, **kwargs):
        store = Path(tasks_mod.ostk.cwd) / ".ostk" / "needles" / "issues.jsonl"
        if args[:2] == ("work", "close"):
            tid = args[2]
            with store.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"id": tid, "status": "closed"}) + "\n")
            ss_mod.save_settings({"active_repo_path": str(b)})
            return "ok"
        if args[:3] == ("work", "list", "--json"):
            rows = [
                json.loads(line)
                for line in store.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            return json.dumps(rows)
        raise AssertionError(f"unexpected ostk args: {args}")

    monkeypatch.setattr(tasks_mod.ostk, "_run", fake_ostk_cli_with_switch)

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        ss_mod.save_settings({"active_repo_path": str(a)})
        resp = await client.post("/api/tasks/77/close?source=user", json={"reason": "completed"})

    assert resp.status_code == 200, resp.text
    assert "status: complete" in (a / rel_spec).read_text(encoding="utf-8")
    assert (b / rel_spec).read_text(encoding="utf-8") == b_spec_before
    assert (b / ".ostk" / "needles" / "issues.jsonl").read_text(encoding="utf-8") == b_issues_before


@pytest.mark.asyncio
async def test_complete_verified_and_close_by_session_pin_project_and_reset_before_auto_spawn(
    client, tmp_path, monkeypatch
):
    """complete_task_verified and close_task_by_session pin _PROJECT_IN_USE across close+spec-advance, resetting before auto-spawn."""
    from routers import specs as specs_mod
    from routers import tasks as tasks_mod
    from services import ostk as ostk_module
    from services import session_task_map
    from services import settings_store as ss_mod
    from services.git_receipts import GitReceiptResult

    a, b = tmp_path / "proj-a", tmp_path / "proj-b"
    rel_spec = "docs/spec/verified-plan.md"
    for repo in (a, b):
        (repo / ".git").mkdir(parents=True)
        needles = repo / ".ostk" / "needles"
        needles.mkdir(parents=True)
        spec_file = repo / rel_spec
        spec_file.parent.mkdir(parents=True)
        spec_file.write_text(
            f"---\ntitle: Verified Plan ({repo.name})\nstatus: building\n---\n\n- [x] Done\n",
            encoding="utf-8",
        )

    (a / ".ostk" / "needles" / "issues.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"id": "\u219288", "title": "A primary", "status": "open"}),
                json.dumps({"id": "\u219289", "title": "A dependent", "status": "open", "blocked_by": ["88"]}),
                json.dumps({"id": "\u219291", "title": "A session task", "status": "open"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    b_issues_path = b / ".ostk" / "needles" / "issues.jsonl"
    b_issues_path.write_text(
        "\n".join(
            [
                json.dumps({"id": "\u219288", "title": "B primary", "status": "open"}),
                json.dumps({"id": "\u219291", "title": "B session task", "status": "open"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    b_spec_before = (b / rel_spec).read_text(encoding="utf-8")
    b_issues_before = b_issues_path.read_text(encoding="utf-8")

    monkeypatch.setitem(tasks_mod.ostk.__dict__, "cwd", None)
    monkeypatch.setitem(specs_mod._spec_task_origin, "88", rel_spec)

    fake_receipt = GitReceiptResult(
        verified=True,
        commits=[{"sha": "abcdef1234567", "subject": "done"}],
        diff_stat="1 file changed",
        changed_files=["a.py"],
        trace_linked=True,
        test_runs=[{"command": "pytest", "exit_code": 0}],
        missing_reasons=[],
        repo_root=str(a),
    )
    monkeypatch.setattr("services.git_receipts.verify_task_receipt", lambda **kw: fake_receipt)

    spawn_context_seen: list[object] = []

    async def fake_auto_spawn(utask: dict):
        spawn_context_seen.append(ostk_module._PROJECT_IN_USE.get())
        return "auto-task-89"

    monkeypatch.setattr(tasks_mod, "_AUTO_SPAWN_UNBLOCKED_FN", fake_auto_spawn)

    async def fake_ostk_cli_on_verified(*args, **kwargs):
        store = Path(tasks_mod.ostk.cwd) / ".ostk" / "needles" / "issues.jsonl"
        if args[:2] == ("work", "close"):
            tid = args[2]
            with store.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"id": tid, "status": "closed"}) + "\n")
            ss_mod.save_settings({"active_repo_path": str(b)})
            return "ok"
        if args[:3] == ("work", "list", "--json"):
            rows = [
                json.loads(line)
                for line in store.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            return json.dumps(rows)
        raise AssertionError(f"unexpected ostk args: {args}")

    monkeypatch.setattr(tasks_mod.ostk, "_run", fake_ostk_cli_on_verified)

    with patch.dict(os.environ, _clean_root_env(), clear=True):
        ss_mod.save_settings({"active_repo_path": str(a)})
        resp = await client.post(
            "/api/tasks/88/complete-verified",
            json={"auto_spawn": True},
        )
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["closed"] is True
        assert payload["unblocked_tasks"] == ["\u219289"]
        assert payload["spawned_agents"] == ["auto-task-89"]
        # _PROJECT_IN_USE must be reset before auto-spawn runs.
        assert spawn_context_seen == [None]
        assert "status: complete" in (a / rel_spec).read_text(encoding="utf-8")
        assert (b / rel_spec).read_text(encoding="utf-8") == b_spec_before
        assert b_issues_path.read_text(encoding="utf-8") == b_issues_before

        # Now verify close_task_by_session also stays pinned to Project A if switched mid-call.
        ss_mod.save_settings({"active_repo_path": str(a)})
        monkeypatch.setattr(
            session_task_map,
            "get_task_for_session",
            lambda sid: "\u219291" if sid == "sess-pin-91" else None,
        )
        orig_list_tasks = tasks_mod.ostk.list_tasks

        async def list_then_switch(*args, **kwargs):
            rows = await orig_list_tasks(*args, **kwargs)
            ss_mod.save_settings({"active_repo_path": str(b)})
            return rows

        monkeypatch.setattr(tasks_mod.ostk, "list_tasks", list_then_switch)
        sess_resp = await client.post("/api/tasks/close-by-session/sess-pin-91")
        assert sess_resp.status_code == 200, sess_resp.text
        assert sess_resp.json() == {"closed": True, "task_id": "\u219291"}

    a_rows = {
        json.loads(line)["id"]: json.loads(line)
        for line in (a / ".ostk" / "needles" / "issues.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert a_rows["\u219288"]["status"] == "closed"
    assert a_rows["\u219291"]["status"] == "closed"
    assert b_issues_path.read_text(encoding="utf-8") == b_issues_before

