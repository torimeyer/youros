"""Tests for unified plan listing on GET /api/specs/plans."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from routers import projects as projects_router
from routers import specs as specs_router
from services import ostk as ostk_module


@pytest.mark.asyncio
async def test_list_plans_default_preserves_backward_compatibility(
    client, tmp_path, monkeypatch
):
    """GET /api/specs/plans without include_all returns only saved plans in the original shape."""
    fake_home = tmp_path / "youros_home"
    saved_dir = fake_home / "plans"
    saved_dir.mkdir(parents=True)
    saved_file = saved_dir / "2026-12-28-saved.md"
    saved_file.write_text("# Saved Plan\n\nBody text here.\n", encoding="utf-8")

    active_repo = tmp_path / "active-repo"
    (active_repo / "plans").mkdir(parents=True)
    (active_repo / "plans" / "2026-12-28-repo.md").write_text(
        "# Repo Plan\n\nShould not appear in default mode.\n", encoding="utf-8"
    )

    monkeypatch.setattr(specs_router, "youros_home", lambda: fake_home)
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: active_repo)

    resp = await client.get("/api/specs/plans")
    assert resp.status_code == 200
    data = resp.json()

    assert set(data.keys()) == {"plans"}
    assert len(data["plans"]) == 1
    item = data["plans"][0]
    assert set(item.keys()) == {
        "filename",
        "path",
        "title",
        "modified_at",
        "already_tracked_spec_id",
    }
    assert item["filename"] == "2026-12-28-saved.md"
    assert item["path"] == str(saved_file.resolve())
    assert item["title"] == "Saved Plan"
    assert item["already_tracked_spec_id"] is None


@pytest.mark.asyncio
async def test_list_plans_include_all_returns_saved_repo_and_task_plans_deduped(
    client, tmp_path, monkeypatch
):
    """GET /api/specs/plans?include_all=true returns saved, repo, and task plans with dedup and body caps."""
    fake_home = tmp_path / "youros_home"
    saved_dir = fake_home / "plans"
    saved_dir.mkdir(parents=True)
    saved_file = saved_dir / "2026-12-28-saved.md"
    saved_file.write_text("# Saved Local Plan\n\nSaved body content.\n", encoding="utf-8")

    active_repo = tmp_path / "alpha-repo"
    (active_repo / "plans").mkdir(parents=True)
    active_plan = active_repo / "plans" / "2026-12-28-alpha.md"
    long_repo_body = "# Alpha Repo Plan\n\n" + ("A" * 25_000)
    active_plan.write_text(long_repo_body, encoding="utf-8")

    other_repo = tmp_path / "beta-repo"
    (other_repo / "plans").mkdir(parents=True)
    other_plan = other_repo / "plans" / "2026-12-28-beta.md"
    other_plan.write_text("# Beta Repo Plan\n\nBeta body.\n", encoding="utf-8")

    # Symlink to active_plan inside other_repo/plans to verify resolved-path deduplication.
    symlink_plan = other_repo / "plans" / "2026-12-28-alpha-link.md"
    symlink_plan.symlink_to(active_plan)

    # Task plans under ostk.cwd / transcripts
    transcripts_dir = tmp_path / "ostk_cwd" / "transcripts"
    transcripts_dir.mkdir(parents=True)
    full_task_body = "# Ship Unified Plans\n\n" + ("T" * 25_000)
    (transcripts_dir / "plan-3285.md").write_text(full_task_body, encoding="utf-8")
    # Orphan plan that ostk.list_docs() filters out
    (transcripts_dir / "plan-3286.md").write_text(
        "No plan needed, work is already done.", encoding="utf-8"
    )

    monkeypatch.setattr(specs_router, "youros_home", lambda: fake_home)
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: active_repo)
    monkeypatch.setattr(
        projects_router,
        "list_git_repos",
        AsyncMock(
            return_value={
                "repos": [
                    {
                        "name": "alpha-repo",
                        "path": str(active_repo),
                        "canonical_repo_path": str(active_repo),
                    },
                    {
                        "name": "beta-repo",
                        "path": str(other_repo),
                        "canonical_repo_path": str(other_repo),
                    },
                ]
            }
        ),
    )
    monkeypatch.setattr(ostk_module.ostk, "cwd", str(tmp_path / "ostk_cwd"))
    monkeypatch.setattr(ostk_module.ostk, "list_tasks", AsyncMock(return_value=[]))

    resp = await client.get("/api/specs/plans?include_all=true")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) == {
        "plans",
        "task_plans",
        "total_plans",
        "total_local_plans",
        "truncated",
        "truncated_count",
    }
    assert data["total_plans"] == 3
    assert data["total_local_plans"] == 3
    assert data["truncated"] is False
    assert data["truncated_count"] == 0

    plans_by_path = {p["path"]: p for p in data["plans"]}
    # Exactly 3 unique plan files (saved + alpha + beta; duplicate repo entry and symlink deduped).
    assert len(data["plans"]) == 3
    assert set(plans_by_path.keys()) == {
        str(saved_file.resolve()),
        str(active_plan.resolve()),
        str(other_plan.resolve()),
    }

    saved_item = plans_by_path[str(saved_file.resolve())]
    assert saved_item["plan_type"] == "saved_plan"
    assert saved_item["repo_name"] is None
    assert saved_item["title"] == "Saved Local Plan"
    assert "Saved body content." in saved_item["body"]

    alpha_item = plans_by_path[str(active_plan.resolve())]
    assert alpha_item["plan_type"] == "repo_plan"
    assert alpha_item["repo_name"] == "alpha-repo"
    assert alpha_item["title"] == "Alpha Repo Plan"
    assert len(alpha_item["body"]) == 4_000

    beta_item = plans_by_path[str(other_plan.resolve())]
    assert beta_item["plan_type"] == "repo_plan"
    assert beta_item["repo_name"] == "beta-repo"
    assert beta_item["title"] == "Beta Repo Plan"
    assert "Beta body." in beta_item["body"]

    # Non-orphan task plan returned with full disk body capped at 4,000 chars.
    assert len(data["task_plans"]) == 1
    tp = data["task_plans"][0]
    assert tp["plan_type"] == "task_plan"
    assert tp["filename"] == "plan-3285.md"
    assert tp["path"] == "transcripts/plan-3285.md"
    assert tp["title"] == "Ship Unified Plans"
    assert tp["task_id"] == "3285"
    assert tp["modified_at"].endswith("Z")
    assert len(tp["body"]) == 4_000
    assert tp["body"].startswith("# Ship Unified Plans")


@pytest.mark.asyncio
async def test_include_all_works_when_saved_plans_dir_missing_and_from_plan_accepts_active_repo_plan(
    client, tmp_path, monkeypatch
):
    """include_all=true still returns repo plans when ~/.youros/plans is absent, and from-plan accepts them."""
    fake_home = tmp_path / "empty_home"
    active_repo = tmp_path / "solo-repo"
    (active_repo / "plans").mkdir(parents=True)
    repo_plan = active_repo / "plans" / "2026-12-28-solo.md"
    repo_plan.write_text("# Solo Plan\n\n- [ ] Build feature\n", encoding="utf-8")

    specs_dir = tmp_path / "specs"
    specs_dir.mkdir(parents=True)

    monkeypatch.setattr(specs_router, "youros_home", lambda: fake_home)
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: active_repo)
    monkeypatch.setattr(
        projects_router, "list_git_repos", AsyncMock(return_value={"repos": []})
    )
    monkeypatch.setattr(ostk_module, "USER_SPECS_DIR", specs_dir)
    monkeypatch.setattr(ostk_module.ostk, "cwd", str(active_repo))
    monkeypatch.setattr(ostk_module.ostk, "list_tasks", AsyncMock(return_value=[]))

    resp = await client.get("/api/specs/plans?include_all=true")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["plans"]) == 1
    plan_entry = data["plans"][0]
    assert plan_entry["plan_type"] == "repo_plan"
    assert plan_entry["repo_name"] == "solo-repo"
    assert plan_entry["already_tracked_spec_id"] is None

    # Promote the active repo plan via POST /api/specs/from-plan.
    promote_resp = await client.post(
        "/api/specs/from-plan",
        json={"plan_path": plan_entry["path"]},
    )
    assert promote_resp.status_code == 200
    promoted = promote_resp.json()
    assert promoted["ok"] is True
    assert promoted["created"] is True
    spec_id = promoted["spec_id"]

    # Re-listing with include_all=true now links already_tracked_spec_id.
    resp2 = await client.get("/api/specs/plans?include_all=true")
    assert resp2.status_code == 200
    assert resp2.json()["plans"][0]["already_tracked_spec_id"] == spec_id


@pytest.mark.asyncio
async def test_list_plans_skips_outside_symlinks_and_symlinked_plans_dir(
    client, tmp_path, monkeypatch
):
    """Outside-pointing file symlinks and symlinked plans/ folders are skipped."""
    fake_home = tmp_path / "youros_home"
    saved_dir = fake_home / "plans"
    saved_dir.mkdir(parents=True)

    outside_secret = tmp_path / "secret_notes.md"
    outside_secret.write_text("# Top Secret\n\nCredentials here.\n", encoding="utf-8")

    # Symlink inside ~/.youros/plans pointing outside
    (saved_dir / "escape.md").symlink_to(outside_secret)
    legit_saved = saved_dir / "legit.md"
    legit_saved.write_text("# Legit Saved Plan\n\nSafe body.\n", encoding="utf-8")

    # Repo with a symlinked plans/ folder pointing outside the repo
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leaked.md").write_text("# Leaked\n\nOutside repo.\n", encoding="utf-8")

    evil_repo = tmp_path / "evil-repo"
    evil_repo.mkdir()
    (evil_repo / "plans").symlink_to(outside_dir)

    # Repo with a normal plans/ folder containing an outside symlink + a legit plan
    good_repo = tmp_path / "good-repo"
    (good_repo / "plans").mkdir(parents=True)
    good_plan = good_repo / "plans" / "good.md"
    good_plan.write_text("# Good Repo Plan\n\nOK.\n", encoding="utf-8")
    (good_repo / "plans" / "escape-repo.md").symlink_to(outside_secret)

    monkeypatch.setattr(specs_router, "youros_home", lambda: fake_home)
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: good_repo)
    monkeypatch.setattr(
        projects_router,
        "list_git_repos",
        AsyncMock(
            return_value={
                "repos": [
                    {"name": "good-repo", "path": str(good_repo), "canonical_repo_path": str(good_repo)},
                    {"name": "evil-repo", "path": str(evil_repo), "canonical_repo_path": str(evil_repo)},
                ]
            }
        ),
    )
    monkeypatch.setattr(ostk_module.ostk, "list_docs", AsyncMock(return_value=[]))

    resp = await client.get("/api/specs/plans?include_all=true")
    assert resp.status_code == 200
    data = resp.json()
    returned_paths = {p["path"] for p in data["plans"]}
    assert returned_paths == {str(legit_saved.resolve()), str(good_plan.resolve())}
    assert str(outside_secret.resolve()) not in returned_paths
    assert str((outside_dir / "leaked.md").resolve()) not in returned_paths


@pytest.mark.asyncio
async def test_from_plan_rejects_traversal_and_outside_symlinks_with_403(
    client, tmp_path, monkeypatch
):
    """POST /api/specs/from-plan rejects ../ traversal and outside symlinks with HTTP 403."""
    fake_home = tmp_path / "youros_home"
    saved_dir = fake_home / "plans"
    saved_dir.mkdir(parents=True)

    outside_file = tmp_path / "outside.md"
    outside_file.write_text("# Outside\n\nDo not promote.\n", encoding="utf-8")

    # Symlink inside saved_dir pointing outside
    escape_link = saved_dir / "escape.md"
    escape_link.symlink_to(outside_file)

    # Repo whose plans/ folder is a symlink pointing outside the repo
    outside_plans = tmp_path / "outside_plans"
    outside_plans.mkdir()
    outside_repo_plan = outside_plans / "evil.md"
    outside_repo_plan.write_text("# Evil\n\nEscaped.\n", encoding="utf-8")
    evil_repo = tmp_path / "evil-repo"
    evil_repo.mkdir()
    (evil_repo / "plans").symlink_to(outside_plans)

    monkeypatch.setattr(specs_router, "youros_home", lambda: fake_home)
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: evil_repo)
    monkeypatch.setattr(
        projects_router,
        "list_git_repos",
        AsyncMock(
            return_value={
                "repos": [
                    {"name": "evil-repo", "path": str(evil_repo), "canonical_repo_path": str(evil_repo)},
                ]
            }
        ),
    )

    # 1. Explicit ../ traversal
    traversal_path = f"{saved_dir}/../outside.md"
    r1 = await client.post("/api/specs/from-plan", json={"plan_path": traversal_path})
    assert r1.status_code == 403

    # 2. Outside-pointing file symlink inside ~/.youros/plans
    r2 = await client.post("/api/specs/from-plan", json={"plan_path": str(escape_link)})
    assert r2.status_code == 403

    # 3. File inside a symlinked repo plans/ folder pointing outside repo
    r3 = await client.post(
        "/api/specs/from-plan", json={"plan_path": str(evil_repo / "plans" / "evil.md")}
    )
    assert r3.status_code == 403


def test_view_only_phone_cannot_read_specs_plans():
    """View-only paired phones are denied /api/specs/plans while keeping /api/specs read routes."""
    from services.remote_access import is_remote_http_route_allowed

    assert is_remote_http_route_allowed("GET", "/api/specs/plans", "view") is False
    assert is_remote_http_route_allowed("GET", "/api/specs/plans/", "view") is False
    assert is_remote_http_route_allowed("GET", "/api/specs/plans", "interact") is False
    assert is_remote_http_route_allowed("GET", "/api/specs/plans", "control") is True

    # Existing view-only spec routes continue working
    assert is_remote_http_route_allowed("GET", "/api/specs", "view") is True
    assert is_remote_http_route_allowed("GET", "/api/specs/counts", "view") is True
    assert is_remote_http_route_allowed("GET", "/api/specs/recent", "view") is True


def test_review_gate_requires_explicit_read_only_flag(monkeypatch):
    """plan-<id> name alone no longer bypasses Review Gate; only read_only=True skips upgrade."""
    from routers.agents import _build_claude_print_spawn_cmd
    from services import settings_store
    from services.spawn_isolation import (
        ISOLATION_NONE,
        ISOLATION_WORKTREE,
        decide_isolation,
    )

    monkeypatch.setattr(settings_store, "is_review_gate_enabled", lambda: True)

    # Without read_only=True, even agent_name="plan-123" is upgraded to worktree.
    assert (
        decide_isolation(
            agent_name="plan-123",
            prompt="Fix login",
            explicit="none",
            read_only=False,
        )
        == ISOLATION_WORKTREE
    )

    # With read_only=True, explicit="none" stays "none".
    assert (
        decide_isolation(
            agent_name="plan-123",
            prompt="Fix login",
            explicit="none",
            read_only=True,
        )
        == ISOLATION_NONE
    )

    # Read-only spawns enforce plan permission mode and disallow edit tools in Claude CLI argv.
    ro_cmd = _build_claude_print_spawn_cmd(
        model="claude-sonnet-5-5",
        perm_mode="bypassPermissions",
        read_only=True,
    )
    pm_idx = ro_cmd.index("--permission-mode")
    assert ro_cmd[pm_idx + 1] == "plan"
    dt_idx = ro_cmd.index("--disallowedTools")
    assert ro_cmd[dt_idx + 1] == "Edit,Write,NotebookEdit"


@pytest.mark.asyncio
async def test_list_plans_include_all_returns_over_200_plans_and_honors_limit(
    client, tmp_path, monkeypatch
):
    """GET /api/specs/plans?include_all=true returns all 215 local plans without a silent 200 cap."""
    fake_home = tmp_path / "youros_home"
    saved_dir = fake_home / "plans"
    saved_dir.mkdir(parents=True)

    base_ts = 1700000000
    for idx in range(215):
        plan_file = saved_dir / f"2026-12-28-plan-{idx:03d}.md"
        plan_file.write_text(f"# Plan Number {idx:03d}\n\nDetails for {idx}.\n", encoding="utf-8")
        ts = base_ts + idx * 10
        os.utime(plan_file, (ts, ts))

    monkeypatch.setattr(specs_router, "youros_home", lambda: fake_home)
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: None)
    monkeypatch.setattr(
        projects_router, "list_git_repos", AsyncMock(return_value={"repos": []})
    )
    monkeypatch.setattr(ostk_module.ostk, "list_docs", AsyncMock(return_value=[]))

    resp = await client.get("/api/specs/plans?include_all=true")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["plans"]) == 215
    assert data["total_plans"] == 215
    assert data["total_local_plans"] == 215
    assert data["truncated"] is False
    assert data["truncated_count"] == 0
    # Sorted newest-first by mtime
    assert data["plans"][0]["filename"] == "2026-12-28-plan-214.md"
    assert data["plans"][-1]["filename"] == "2026-12-28-plan-000.md"

    # Explicit limit returns top-N newest plans and reports true total and truncation
    limited_resp = await client.get("/api/specs/plans?include_all=true&limit=25")
    assert limited_resp.status_code == 200
    limited = limited_resp.json()
    assert len(limited["plans"]) == 25
    assert limited["total_plans"] == 215
    assert limited["total_local_plans"] == 215
    assert limited["truncated"] is True
    assert limited["truncated_count"] == 190
    assert limited["plans"][0]["filename"] == "2026-12-28-plan-214.md"
    assert limited["plans"][-1]["filename"] == "2026-12-28-plan-190.md"


@pytest.mark.asyncio
async def test_list_plans_include_all_query_searches_all_local_and_task_plans(
    client, tmp_path, monkeypatch
):
    """GET /api/specs/plans?include_all=true&q=... searches across all plans before applying limits."""
    fake_home = tmp_path / "youros_home"
    saved_dir = fake_home / "plans"
    saved_dir.mkdir(parents=True)

    # Create 210 filler plans with newer mtimes so the target plan is older than position 200.
    base_ts = 1700000000
    oldest_target = saved_dir / "2026-01-01-archive-entry.md"
    oldest_target.write_text(
        "# Dragonfruit Migration Checklist\n\nLegacy plan body.\n", encoding="utf-8"
    )
    os.utime(oldest_target, (base_ts, base_ts))

    for idx in range(210):
        filler = saved_dir / f"2026-12-28-filler-{idx:03d}.md"
        filler.write_text(f"# Filler Plan {idx:03d}\n\nRoutine notes.\n", encoding="utf-8")
        ts = base_ts + (idx + 1) * 10
        os.utime(filler, (ts, ts))

    repo_dir = tmp_path / "starlight-repo"
    (repo_dir / "plans").mkdir(parents=True)
    repo_plan = repo_dir / "plans" / "2026-12-28-roadmap.md"
    repo_plan.write_text("# Quarterly Roadmap\n\nRepo body.\n", encoding="utf-8")
    os.utime(repo_plan, (base_ts + 5000, base_ts + 5000))

    transcripts_dir = tmp_path / "ostk_cwd" / "transcripts"
    transcripts_dir.mkdir(parents=True)
    (transcripts_dir / "plan-9001.md").write_text(
        "# Dragonfruit Task Plan\n\nTask body.\n", encoding="utf-8"
    )
    (transcripts_dir / "plan-9002.md").write_text(
        "# Unrelated Task Plan\n\nOther task body.\n", encoding="utf-8"
    )

    monkeypatch.setattr(specs_router, "youros_home", lambda: fake_home)
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: repo_dir)
    monkeypatch.setattr(
        projects_router,
        "list_git_repos",
        AsyncMock(
            return_value={
                "repos": [
                    {
                        "name": "starlight-repo",
                        "path": str(repo_dir),
                        "canonical_repo_path": str(repo_dir),
                    }
                ]
            }
        ),
    )
    monkeypatch.setattr(ostk_module.ostk, "cwd", str(tmp_path / "ostk_cwd"))
    monkeypatch.setattr(ostk_module.ostk, "list_tasks", AsyncMock(return_value=[]))

    # Search by title matches the oldest local plan (past index 200) and matching task plan, even with limit=5.
    resp = await client.get("/api/specs/plans?include_all=true&q=dragonfruit&limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["plans"]) == 1
    assert data["plans"][0]["filename"] == "2026-01-01-archive-entry.md"
    assert data["plans"][0]["title"] == "Dragonfruit Migration Checklist"
    assert data["total_plans"] == 1
    assert data["truncated"] is False
    assert data["truncated_count"] == 0
    assert len(data["task_plans"]) == 1
    assert data["task_plans"][0]["task_id"] == "9001"

    # Search by repo name matches only the repo plan.
    repo_resp = await client.get("/api/specs/plans?include_all=true&q=starlight-repo")
    assert repo_resp.status_code == 200
    repo_data = repo_resp.json()
    assert len(repo_data["plans"]) == 1
    assert repo_data["plans"][0]["repo_name"] == "starlight-repo"
    assert repo_data["total_plans"] == 1
    assert repo_data["task_plans"] == []
