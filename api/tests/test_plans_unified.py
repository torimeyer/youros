"""Tests for unified plan listing on GET /api/specs/plans."""
from __future__ import annotations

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
    assert set(data.keys()) == {"plans", "task_plans"}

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
    assert len(alpha_item["body"]) == 20_000

    beta_item = plans_by_path[str(other_plan.resolve())]
    assert beta_item["plan_type"] == "repo_plan"
    assert beta_item["repo_name"] == "beta-repo"
    assert beta_item["title"] == "Beta Repo Plan"
    assert "Beta body." in beta_item["body"]

    # Non-orphan task plan returned with full disk body capped at 20,000 chars.
    assert len(data["task_plans"]) == 1
    tp = data["task_plans"][0]
    assert tp["plan_type"] == "task_plan"
    assert tp["filename"] == "plan-3285.md"
    assert tp["path"] == "transcripts/plan-3285.md"
    assert tp["title"] == "Ship Unified Plans"
    assert tp["task_id"] == "3285"
    assert tp["modified_at"].endswith("Z")
    assert len(tp["body"]) == 20_000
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
