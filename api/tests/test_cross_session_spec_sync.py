"""Tests for Phase 1 cross-session spec sync endpoints and settings."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from main import app
from routers import projects as projects_router
from routers import specs as specs_router
from services import ostk as ostk_module
from services import settings_store as ss_module
from services.repo_identity import compute_project_id, resolve_repo_identity
from services.spec_mutations import read_frontmatter_value, read_spec_revision
from services.spec_receipts import list_receipts
from services.spec_report_tokens import list_active_tokens, mint_handoff_token


def _init_git_repo(repo_dir: Path, *, branch: str = "main") -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "initial commit", "--no-verify"],
        cwd=repo_dir,
        check=True,
    )
    return repo_dir


def _write_spec_file(
    path: Path,
    *,
    spec_id: str = "S001",
    title: str = "Cross Session Spec",
    status: str = "spec",
    spec_revision: int = 1,
    project_id: str | None = None,
    repo_path: str | None = None,
    target_branch: str | None = None,
    extra_fm: dict[str, str] | None = None,
    criteria: list[tuple[bool, str]] | None = None,
) -> Path:
    fm = [
        "---",
        f"title: {title}",
        f"status: {status}",
        f"spec_id: {spec_id}",
        f"spec_revision: {spec_revision}",
    ]
    if project_id:
        fm.append(f"project_id: {project_id}")
    if repo_path:
        fm.append(f"repo_path: {repo_path}")
    if target_branch:
        fm.append(f"target_branch: {target_branch}")
    for key, val in (extra_fm or {}).items():
        fm.append(f"{key}: {val}")
    fm.append("---")
    fm.append("")
    fm.append(f"# {title}")
    fm.append("")
    fm.append("## Problem")
    fm.append("Keep specs synced across parallel coding sessions.")
    fm.append("")
    fm.append("## Acceptance criteria")
    for checked, text in (
        criteria
        if criteria is not None
        else [
            (False, "Record structured delivery receipts"),
            (False, "Verify canonical repository identity"),
        ]
    ):
        mark = "x" if checked else " "
        fm.append(f"- [{mark}] {text}")
    fm.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(fm), encoding="utf-8")
    return path


@pytest.fixture
def isolated_sync_env(tmp_path: Path, monkeypatch):
    """Isolate YOUROS_HOME, USER_SPECS_DIR, USER_DRAFTS_DIR, claims, and git repos."""
    home = tmp_path / "youros_home"
    specs_dir = home / "specs"
    drafts_dir = home / "drafts"
    plans_dir = home / "plans"
    specs_dir.mkdir(parents=True, exist_ok=True)
    drafts_dir.mkdir(parents=True, exist_ok=True)
    plans_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("YOUROS_HOME", str(home))
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ostk_module, "USER_SPECS_DIR", specs_dir)
    monkeypatch.setattr(ostk_module, "USER_DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(specs_router, "SPEC_ASSIGNMENTS_PATH", home / "spec_assignments.json")
    monkeypatch.setattr(specs_router, "_spec_claims", {})
    monkeypatch.setattr(specs_router, "_spec_task_origin", {})

    repo_a = _init_git_repo(tmp_path / "repos" / "alpha", branch="main")
    repo_b = _init_git_repo(tmp_path / "repos" / "beta", branch="develop")
    worktree_a = tmp_path / "repos" / "alpha-wt"
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "feat/sync", str(worktree_a)],
        cwd=repo_a,
        check=True,
    )

    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: repo_a)

    discovered_payload = {
        "repos": [
            {
                "name": repo_a.name,
                "path": str(repo_a.resolve()),
                "is_active": True,
                "branch": "main",
            },
            {
                "name": repo_b.name,
                "path": str(repo_b.resolve()),
                "is_active": False,
                "branch": "develop",
            },
        ],
        "active_repo_path": str(repo_a.resolve()),
    }

    return {
        "home": home,
        "specs_dir": specs_dir,
        "drafts_dir": drafts_dir,
        "plans_dir": plans_dir,
        "repo_a": repo_a,
        "repo_b": repo_b,
        "worktree_a": worktree_a,
        "discovered_payload": discovered_payload,
    }


# ---------------------------------------------------------------------------
# 1. Settings: auto_create_spec_from_plans
# ---------------------------------------------------------------------------


def test_auto_create_spec_from_plans_default_and_coercion():
    loaded = ss_module.load_settings()
    assert loaded["auto_create_spec_from_plans"] is True
    assert ss_module.is_auto_create_spec_from_plans_enabled() is True

    ss_module.save_settings({"auto_create_spec_from_plans": False})
    assert ss_module.load_settings()["auto_create_spec_from_plans"] is False
    assert ss_module.is_auto_create_spec_from_plans_enabled() is False

    ss_module.save_settings({"auto_create_spec_from_plans": "true"})
    assert ss_module.load_settings()["auto_create_spec_from_plans"] is True

    ss_module.save_settings({"auto_create_spec_from_plans": "false"})
    assert ss_module.load_settings()["auto_create_spec_from_plans"] is False

    assert ss_module.is_auto_create_spec_from_plans_enabled({"auto_create_spec_from_plans": 1}) is True
    assert ss_module.is_auto_create_spec_from_plans_enabled({"auto_create_spec_from_plans": 0}) is False
    assert ss_module.is_auto_create_spec_from_plans_enabled({"auto_create_spec_from_plans": "no"}) is False
    assert ss_module.is_auto_create_spec_from_plans_enabled({}) is True


# ---------------------------------------------------------------------------
# 2. Creation stamping and GET /api/specs metadata enrichment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_draft_stamps_explicit_worktree_as_canonical_repo(
    client, isolated_sync_env
):
    wt = isolated_sync_env["worktree_a"]
    expected_identity = resolve_repo_identity(wt)

    resp = await client.post(
        "/api/specs/draft",
        json={
            "title": "Sync Worktree Draft",
            "kind": "spec",
            "fallback_ac": True,
            "repo_path": str(wt),
        },
    )
    assert resp.status_code == 200
    draft_path = Path(resp.json()["result"])
    text = draft_path.read_text(encoding="utf-8")

    assert read_frontmatter_value(text, "project_id") == expected_identity.project_id
    assert read_frontmatter_value(text, "repo_path") == expected_identity.canonical_repo_path
    assert read_frontmatter_value(text, "target_branch") == expected_identity.target_branch
    assert read_spec_revision(text) == 1


@pytest.mark.asyncio
async def test_create_draft_falls_back_to_active_repo_when_git_and_skips_when_not_git(
    client, isolated_sync_env, tmp_path, monkeypatch
):
    repo_a = isolated_sync_env["repo_a"]
    expected_identity = resolve_repo_identity(repo_a)

    resp = await client.post(
        "/api/specs/draft",
        json={"title": "Default Active Repo Draft", "kind": "spec", "fallback_ac": True},
    )
    assert resp.status_code == 200
    text = Path(resp.json()["result"]).read_text(encoding="utf-8")
    assert read_frontmatter_value(text, "project_id") == expected_identity.project_id
    assert read_frontmatter_value(text, "repo_path") == expected_identity.canonical_repo_path
    assert read_frontmatter_value(text, "target_branch") == "main"
    assert read_spec_revision(text) == 1

    # Non-git active repo should not stamp repo keys, only spec_revision: 1
    non_git_dir = tmp_path / "plain-folder"
    non_git_dir.mkdir()
    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: non_git_dir)

    resp2 = await client.post(
        "/api/specs/draft",
        json={"title": "No Git Active Draft", "kind": "spec", "fallback_ac": True},
    )
    assert resp2.status_code == 200
    text2 = Path(resp2.json()["result"]).read_text(encoding="utf-8")
    assert read_frontmatter_value(text2, "project_id") == ""
    assert read_frontmatter_value(text2, "repo_path") == ""
    assert read_spec_revision(text2) == 1


@pytest.mark.asyncio
async def test_create_from_template_stamps_repo_identity_and_revision(
    client, isolated_sync_env, monkeypatch
):
    repo_b = isolated_sync_env["repo_b"]
    expected_identity = resolve_repo_identity(repo_b)

    async def fake_list_git_repos():
        return isolated_sync_env["discovered_payload"]

    monkeypatch.setattr(projects_router, "list_git_repos", fake_list_git_repos)

    templates_resp = await client.get("/api/specs/templates")
    assert templates_resp.status_code == 200
    template_id = templates_resp.json()["templates"][0]["id"]

    resp = await client.post(
        "/api/specs/from-template",
        json={
            "template_id": template_id,
            "title": "Template Sync Feature",
            "kind": "spec",
            "repo_path": str(repo_b),
        },
    )
    assert resp.status_code == 200
    created_path = Path(resp.json()["result"])
    text = created_path.read_text(encoding="utf-8")
    assert read_frontmatter_value(text, "project_id") == expected_identity.project_id
    assert read_frontmatter_value(text, "repo_path") == expected_identity.canonical_repo_path
    assert read_frontmatter_value(text, "target_branch") == "develop"
    assert read_spec_revision(text) == 1


@pytest.mark.asyncio
async def test_list_specs_enriches_delivery_and_repo_metadata(
    client, isolated_sync_env
):
    repo_a = isolated_sync_env["repo_a"]
    ident = resolve_repo_identity(repo_a)
    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "enriched-feature.md",
        spec_id="S010",
        title="Enriched Feature",
        status="spec",
        spec_revision=3,
        project_id=ident.project_id,
        repo_path=ident.canonical_repo_path,
        target_branch=ident.target_branch,
    )

    token_resp = await client.post(
        "/api/specs/by-id/S010/handoff-token",
        json={"role": "implement", "session_id": "sess-enrich"},
    )
    assert token_resp.status_code == 200
    token = token_resp.json()["token"]

    report_resp = await client.post(
        "/api/specs/by-id/S010/report",
        headers={"Authorization": f"Bearer {token}"},
        json={"status": "ready-for-review", "summary": "PR opened"},
    )
    assert report_resp.status_code == 200

    list_resp = await client.get("/api/specs")
    assert list_resp.status_code == 200
    docs = list_resp.json()["docs"]
    matched = [d for d in docs if d.get("spec_id") == "S010"]
    assert len(matched) == 1
    item = matched[0]
    assert item["project_id"] == ident.project_id
    assert item["repo_path"] == ident.canonical_repo_path
    assert item["target_branch"] == ident.target_branch
    assert item["spec_revision"] >= 3
    assert item["delivery_state"] == "ready_for_review"
    assert item["receipt_count"] == 1
    assert item["active_handoff_tokens_count"] == 1
    assert spec_file.exists()


# ---------------------------------------------------------------------------
# 3. Spec ID validation, duplicate 409, archive protection, PATCH /repo
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_spec_id_validation_and_duplicate_conflict_returns_409(
    client, isolated_sync_env
):
    bad = await client.get("/api/specs/by-id/not-valid/receipts")
    assert bad.status_code == 400

    _write_spec_file(isolated_sync_env["specs_dir"] / "first-dup.md", spec_id="S077")
    _write_spec_file(isolated_sync_env["specs_dir"] / "second-dup.md", spec_id="S077")

    dup = await client.get("/api/specs/by-id/s077/receipts")
    assert dup.status_code == 409
    detail = dup.json()["detail"]
    assert "first-dup.md" in detail
    assert "second-dup.md" in detail


@pytest.mark.asyncio
async def test_patch_spec_repo_overwrites_existing_and_rejects_unauthorized(
    client, isolated_sync_env, tmp_path
):
    repo_a = isolated_sync_env["repo_a"]
    repo_b = isolated_sync_env["repo_b"]
    ident_a = resolve_repo_identity(repo_a)
    ident_b = resolve_repo_identity(repo_b)

    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "relinkable.md",
        spec_id="S021",
        project_id=ident_a.project_id,
        repo_path=ident_a.canonical_repo_path,
        target_branch="main",
    )

    rogue_repo = _init_git_repo(tmp_path / "rogue-repo")

    with patch(
        "routers.projects.list_git_repos",
        AsyncMock(return_value=isolated_sync_env["discovered_payload"]),
    ):
        # Reject unlisted git repo
        bad_resp = await client.patch(
            "/api/specs/by-id/S021/repo",
            json={"repo_path": str(rogue_repo)},
        )
        assert bad_resp.status_code == 400

        # Overwrite existing repo_a -> repo_b with explicit target_branch
        ok_resp = await client.patch(
            "/api/specs/by-id/s021/repo",
            json={"repo_path": str(repo_b), "target_branch": "release/v2"},
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["ok"] is True
        assert body["spec_id"] == "S021"
        assert body["project_id"] == ident_b.project_id
        assert body["repo_path"] == ident_b.canonical_repo_path
        assert body["target_branch"] == "release/v2"
        assert body["spec_revision"] == 2

    disk_text = spec_file.read_text(encoding="utf-8")
    assert read_frontmatter_value(disk_text, "project_id") == ident_b.project_id
    assert read_frontmatter_value(disk_text, "repo_path") == ident_b.canonical_repo_path
    assert read_frontmatter_value(disk_text, "target_branch") == "release/v2"
    assert read_spec_revision(disk_text) == 2

    # Archived spec must never be mutated
    archived = _write_spec_file(
        isolated_sync_env["specs_dir"] / "archive" / "20260101T000000Z-old.md",
        spec_id="S099",
        status="complete",
    )
    original_archived = archived.read_text(encoding="utf-8")
    with patch(
        "routers.projects.list_git_repos",
        AsyncMock(return_value=isolated_sync_env["discovered_payload"]),
    ):
        arch_resp = await client.patch(
            "/api/specs/by-id/S099/repo",
            json={"repo_path": str(repo_a)},
        )
        assert arch_resp.status_code == 409
    assert archived.read_text(encoding="utf-8") == original_archived


# ---------------------------------------------------------------------------
# 4. Handoff token mint / revoke + draft & archive guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handoff_token_mint_returns_context_and_revoke_works(
    client, isolated_sync_env
):
    repo_a = isolated_sync_env["repo_a"]
    ident_a = resolve_repo_identity(repo_a)

    _write_spec_file(
        isolated_sync_env["specs_dir"] / "token-spec.md",
        spec_id="S030",
        status="spec",
        spec_revision=4,
        project_id=ident_a.project_id,
        repo_path=ident_a.canonical_repo_path,
        target_branch="main",
    )
    _write_spec_file(
        isolated_sync_env["specs_dir"] / "other-spec.md",
        spec_id="S031",
        status="spec",
    )
    # A draft file carrying status: draft must be rejected (400)
    _write_spec_file(
        isolated_sync_env["specs_dir"] / "still-draft.md",
        spec_id="S032",
        status="draft",
    )
    # An archived spec must be rejected (409)
    _write_spec_file(
        isolated_sync_env["specs_dir"] / "archive" / "20260101T000000Z-archived.md",
        spec_id="S033",
        status="complete",
    )

    draft_resp = await client.post("/api/specs/by-id/S032/handoff-token", json={})
    assert draft_resp.status_code == 400

    arch_resp = await client.post("/api/specs/by-id/S033/handoff-token", json={})
    assert arch_resp.status_code == 409

    missing_resp = await client.post("/api/specs/by-id/S999/handoff-token", json={})
    assert missing_resp.status_code == 404

    t1 = await client.post(
        "/api/specs/by-id/S030/handoff-token",
        json={"role": "implement", "session_id": "sess-1"},
    )
    assert t1.status_code == 200
    d1 = t1.json()
    assert d1["token"].startswith("yos_spec_")
    assert d1["spec_id"] == "S030"
    assert d1["role"] == "implement"
    assert d1["session_id"] == "sess-1"
    assert d1["spec_revision"] == 4
    assert d1["project_id"] == ident_a.project_id
    assert d1["repo_path"] == ident_a.canonical_repo_path
    assert d1["target_branch"] == "main"
    assert len(d1["criteria"]) == 2
    assert d1["criteria"][0]["criterion_id"] == "ac_1"

    t2 = await client.post(
        "/api/specs/by-id/S030/handoff-token",
        json={"role": "review", "session_id": "sess-2"},
    )
    assert t2.status_code == 200
    t_other = await client.post(
        "/api/specs/by-id/S031/handoff-token",
        json={"role": "implement", "session_id": "sess-other"},
    )
    assert t_other.status_code == 200

    # Revoke single token on S030
    del_one = await client.delete(
        f"/api/specs/by-id/S030/handoff-token/{d1['token_id']}"
    )
    assert del_one.status_code == 200
    assert del_one.json()["revoked"] == 1
    assert len(list_active_tokens("S030")) == 1

    # Revoke all remaining tokens on S030 without affecting S031
    del_all = await client.delete("/api/specs/by-id/S030/handoff-tokens")
    assert del_all.status_code == 200
    assert del_all.json()["revoked"] == 1
    assert len(list_active_tokens("S030")) == 0
    assert len(list_active_tokens("S031")) == 1


# ---------------------------------------------------------------------------
# 5. Report security: strict loopback, bearer auth, extra="forbid"
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_report_enforces_strict_loopback_and_bearer_auth(
    client, isolated_sync_env, monkeypatch
):
    _write_spec_file(isolated_sync_env["specs_dir"] / "sec.md", spec_id="S040")
    _write_spec_file(isolated_sync_env["specs_dir"] / "sec-other.md", spec_id="S041")

    tok_40 = mint_handoff_token("S040", role="implement", session_id="s40")
    tok_41 = mint_handoff_token("S041", role="implement", session_id="s41")
    tok_revoked = mint_handoff_token("S040", role="implement", session_id="s40-rev")
    await client.delete(f"/api/specs/by-id/S040/handoff-token/{tok_revoked['token_id']}")

    # Expired token directly in token store
    tok_expired = mint_handoff_token("S040", role="implement", session_id="s40-exp")
    store_file = isolated_sync_env["home"] / "spec_report_tokens.json"
    raw_store = json.loads(store_file.read_text(encoding="utf-8"))
    past_iso = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    for rec in raw_store["tokens"]:
        if rec["token_id"] == tok_expired["token_id"]:
            rec["expires_at"] = past_iso
    store_file.write_text(json.dumps(raw_store), encoding="utf-8")

    # Missing header -> 401
    r_missing = await client.post("/api/specs/by-id/S040/report", json={"summary": "hi"})
    assert r_missing.status_code == 401

    # Unknown bogus token -> 401
    r_bogus = await client.post(
        "/api/specs/by-id/S040/report",
        headers={"Authorization": "Bearer yos_spec_completely_unknown"},
        json={"summary": "hi"},
    )
    assert r_bogus.status_code == 401

    # Token scoped to another spec -> 403
    r_wrong_spec = await client.post(
        "/api/specs/by-id/S040/report",
        headers={"Authorization": f"Bearer {tok_41['token']}"},
        json={"summary": "hi"},
    )
    assert r_wrong_spec.status_code == 403

    # Revoked token -> 403
    r_revoked = await client.post(
        "/api/specs/by-id/S040/report",
        headers={"Authorization": f"Bearer {tok_revoked['token']}"},
        json={"summary": "hi"},
    )
    assert r_revoked.status_code == 403

    # Expired token -> 403
    r_expired = await client.post(
        "/api/specs/by-id/S040/report",
        headers={"Authorization": f"Bearer {tok_expired['token']}"},
        json={"summary": "hi"},
    )
    assert r_expired.status_code == 403

    # Non-loopback X-Forwarded-For -> 403
    r_xff = await client.post(
        "/api/specs/by-id/S040/report",
        headers={
            "Authorization": f"Bearer {tok_40['token']}",
            "X-Forwarded-For": "100.64.12.34",
        },
        json={"summary": "tailscale hop"},
    )
    assert r_xff.status_code == 403

    # Non-loopback X-Real-IP -> 403
    r_xri = await client.post(
        "/api/specs/by-id/S040/report",
        headers={
            "Authorization": f"Bearer {tok_40['token']}",
            "X-Real-IP": "192.168.1.44",
        },
        json={"summary": "lan proxy"},
    )
    assert r_xri.status_code == 403

    # Non-loopback remote peer (even when ALLOW_NON_LOOPBACK=1 bypasses middleware) -> 403
    monkeypatch.setenv("ALLOW_NON_LOOPBACK", "1")
    transport = httpx.ASGITransport(app=app, client=("100.64.0.10", 54321))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as remote_client:
        r_remote = await remote_client.post(
            "/api/specs/by-id/S040/report",
            headers={"Authorization": f"Bearer {tok_40['token']}"},
            json={"summary": "remote client"},
        )
        assert r_remote.status_code == 403

    # Extra field check_all is forbidden -> 422
    r_check_all = await client.post(
        "/api/specs/by-id/S040/report",
        headers={"Authorization": f"Bearer {tok_40['token']}"},
        json={"summary": "bulk check attempt", "check_all": True},
    )
    assert r_check_all.status_code == 422


# ---------------------------------------------------------------------------
# 6. Report behavior: orphan, repo verification, revision conflict, criteria,
#    completion policies, claims, and non-blocking notifications
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_report_against_archived_or_deleted_spec_records_orphan_without_mutating(
    client, isolated_sync_env
):
    archived_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "archive" / "20260101T000000Z-done.md",
        spec_id="S050",
        status="complete",
    )
    original_archived = archived_file.read_text(encoding="utf-8")
    tok_50 = mint_handoff_token("S050", role="implement", session_id="s50")

    resp = await client.post(
        "/api/specs/by-id/S050/report",
        headers={"Authorization": f"Bearer {tok_50['token']}"},
        json={"status": "complete", "summary": "late report after archive"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["archived_or_missing"] is True
    assert data["receipt"]["delivery_event"] == "orphan"
    assert archived_file.read_text(encoding="utf-8") == original_archived
    assert not any(
        read_frontmatter_value(p.read_text(encoding="utf-8"), "spec_id") == "S050"
        for p in isolated_sync_env["specs_dir"].glob("*.md")
    )

    # Deleted spec (never existed on disk)
    tok_51 = mint_handoff_token("S051", role="implement", session_id="s51")
    resp_del = await client.post(
        "/api/specs/by-id/S051/report",
        headers={"Authorization": f"Bearer {tok_51['token']}"},
        json={"summary": "report for deleted spec"},
    )
    assert resp_del.status_code == 200
    assert resp_del.json()["archived_or_missing"] is True
    assert resp_del.json()["receipt"]["delivery_event"] == "orphan"
    assert len(list_receipts("S051")) == 1


@pytest.mark.asyncio
async def test_report_canonical_repo_verification(client, isolated_sync_env):
    repo_a = isolated_sync_env["repo_a"]
    repo_b = isolated_sync_env["repo_b"]
    wt_a = isolated_sync_env["worktree_a"]
    ident_a = resolve_repo_identity(repo_a)
    ident_b = resolve_repo_identity(repo_b)

    _write_spec_file(
        isolated_sync_env["specs_dir"] / "repo-bound.md",
        spec_id="S055",
        project_id=ident_a.project_id,
        repo_path=ident_a.canonical_repo_path,
        target_branch="main",
    )
    tok = mint_handoff_token("S055", role="implement", session_id="s55")
    headers = {"Authorization": f"Bearer {tok['token']}"}

    # Wrong repo_path -> 409
    r_wrong_repo = await client.post(
        "/api/specs/by-id/S055/report",
        headers=headers,
        json={"repo_path": str(repo_b), "commit_sha": "abcdef1234", "summary": "wrong repo"},
    )
    assert r_wrong_repo.status_code == 409

    # Wrong project_id -> 409
    r_wrong_pid = await client.post(
        "/api/specs/by-id/S055/report",
        headers=headers,
        json={"project_id": ident_b.project_id, "summary": "wrong project id"},
    )
    assert r_wrong_pid.status_code == 409

    # commit_sha without repo_path or project_id on repo-linked spec -> 409
    r_unproven_sha = await client.post(
        "/api/specs/by-id/S055/report",
        headers=headers,
        json={"commit_sha": "abcdef1234", "summary": "missing repo identity"},
    )
    assert r_unproven_sha.status_code == 409

    # Worktree of repo_a resolves to canonical ident_a -> 200!
    r_wt_ok = await client.post(
        "/api/specs/by-id/S055/report",
        headers=headers,
        json={
            "repo_path": str(wt_a),
            "commit_sha": "deadbeef1234",
            "branch": "feat/sync",
            "summary": "commit from sibling worktree",
        },
    )
    assert r_wt_ok.status_code == 200
    assert r_wt_ok.json()["receipt"]["project_id"] == ident_a.project_id


@pytest.mark.asyncio
async def test_report_revision_conflict_and_honest_criteria_updates(
    client, isolated_sync_env
):
    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "criteria-spec.md",
        spec_id="S060",
        spec_revision=2,
        criteria=[
            (False, "First exact criterion"),
            (False, "Second exact criterion."),
            (False, "Third untouched criterion"),
        ],
    )
    tok = mint_handoff_token("S060", role="implement", session_id="s60")
    headers = {"Authorization": f"Bearer {tok['token']}"}

    # Stale expected_revision -> 409 with current_revision, expected_revision, criteria
    r_stale = await client.post(
        "/api/specs/by-id/S060/report",
        headers=headers,
        json={
            "expected_revision": 1,
            "summary": "stale update",
            "criteria_results": [
                {"criterion_id": "ac_1", "passed": True, "evidence": "pytest passed"}
            ],
        },
    )
    assert r_stale.status_code == 409
    stale_body = r_stale.json()
    assert stale_body["current_revision"] == 2
    assert stale_body["expected_revision"] == 1
    assert isinstance(stale_body["criteria"], list) and len(stale_body["criteria"]) == 3
    assert "- [ ] First exact criterion" in spec_file.read_text(encoding="utf-8")

    # Matching expected_revision with mix of valid and invalid criteria_results
    r_ok = await client.post(
        "/api/specs/by-id/S060/report",
        headers=headers,
        json={
            "expected_revision": 2,
            "status": "in-progress",
            "summary": "verified two criteria",
            "criteria_results": [
                {"criterion_id": "ac_1", "passed": True, "evidence": "test_one passed"},
                {
                    "exact_text": "second exact criterion",
                    "passed": True,
                    "evidence": "test_two passed",
                },
                # Missing evidence -> rejected
                {"criterion_id": "ac_3", "passed": True, "evidence": "   "},
                # Substring text -> rejected
                {"exact_text": "Third untouched", "passed": True, "evidence": "partial"},
            ],
        },
    )
    assert r_ok.status_code == 200
    ok_body = r_ok.json()
    assert ok_body["spec_revision"] == 3
    assert len(ok_body["criteria_applied"]) == 2
    assert len(ok_body["criteria_rejected"]) == 2

    disk = spec_file.read_text(encoding="utf-8")
    assert "- [x] First exact criterion" in disk
    assert "- [x] Second exact criterion." in disk
    assert "- [ ] Third untouched criterion" in disk


@pytest.mark.asyncio
async def test_report_completion_policies_and_non_blocking_notification(
    client, isolated_sync_env
):
    # Policy 1: default complete_on_merge keeps spec active on status="complete"
    spec_merge = _write_spec_file(
        isolated_sync_env["specs_dir"] / "policy-merge.md",
        spec_id="S061",
        status="building",
    )
    tok_merge = mint_handoff_token("S061", role="implement", session_id="s61")
    notif_calls: list[str] = []

    def fake_notify(path_str: str) -> None:
        notif_calls.append(path_str)

    with patch.object(specs_router, "_fire_spec_complete_notification", side_effect=fake_notify):
        r1 = await client.post(
            "/api/specs/by-id/S061/report",
            headers={"Authorization": f"Bearer {tok_merge['token']}"},
            json={"status": "complete", "summary": "implemented"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["status"] != "complete"
        assert read_frontmatter_value(spec_merge.read_text(encoding="utf-8"), "status") != "complete"
        assert d1["receipt"]["delivery_event"] == "implementation_reported"
        assert d1["delivery_state"] == "ready_for_review"
        assert d1["transitioned_to_complete"] is False
        await asyncio.sleep(0.05)
        assert notif_calls == []

    # A follow-up review report keeps delivery_state at ready_for_review
    tok_review = mint_handoff_token("S061", role="review", session_id="s61-rev")
    r_rev = await client.post(
        "/api/specs/by-id/S061/report",
        headers={"Authorization": f"Bearer {tok_review['token']}"},
        json={"summary": "reviewed and looks good"},
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["receipt"]["delivery_event"] == "review"
    assert r_rev.json()["delivery_state"] == "ready_for_review"

    # Policy 2: require_review also keeps spec active
    ss_module.save_settings({"spec_completion_policy": "require_review"})
    spec_req = _write_spec_file(
        isolated_sync_env["specs_dir"] / "policy-review.md",
        spec_id="S062",
        status="building",
    )
    tok_req = mint_handoff_token("S062", role="implement", session_id="s62")
    with patch.object(specs_router, "_fire_spec_complete_notification", side_effect=fake_notify):
        r2 = await client.post(
            "/api/specs/by-id/S062/report",
            headers={"Authorization": f"Bearer {tok_req['token']}"},
            json={"status": "complete", "summary": "awaiting review"},
        )
        assert r2.status_code == 200
        assert read_frontmatter_value(spec_req.read_text(encoding="utf-8"), "status") != "complete"
        assert r2.json()["receipt"]["delivery_event"] == "implementation_reported"
        assert r2.json()["transitioned_to_complete"] is False
        await asyncio.sleep(0.05)
        assert notif_calls == []

    # Policy 3: complete_on_report flips status to complete, stamps closed_at,
    # fires notification in background (non-blocking), and dedupes on repeat receipt_id
    ss_module.save_settings({"spec_completion_policy": "complete_on_report"})
    spec_rep = _write_spec_file(
        isolated_sync_env["specs_dir"] / "policy-report.md",
        spec_id="S063",
        status="building",
    )
    tok_rep = mint_handoff_token("S063", role="implement", session_id="s63")

    slow_notif_started = asyncio.Event()
    slow_notif_called: list[str] = []

    def slow_notify(path_str: str) -> None:
        time.sleep(0.15)
        slow_notif_called.append(path_str)

    with patch.object(specs_router, "_fire_spec_complete_notification", side_effect=slow_notify):
        t0 = time.monotonic()
        r3 = await client.post(
            "/api/specs/by-id/S063/report",
            headers={"Authorization": f"Bearer {tok_rep['token']}"},
            json={
                "status": "complete",
                "receipt_id": "rcpt_unique_complete_063",
                "summary": "all done",
            },
        )
        elapsed = time.monotonic() - t0
        assert r3.status_code == 200
        # Non-blocking: HTTP response returns before the 0.15s background notification finishes
        assert elapsed < 0.12
        d3 = r3.json()
        assert d3["status"] == "complete"
        assert d3["delivery_state"] == "complete"
        assert d3["receipt"]["delivery_event"] == "complete"
        assert d3["transitioned_to_complete"] is True
        disk3 = spec_rep.read_text(encoding="utf-8")
        assert read_frontmatter_value(disk3, "status") == "complete"
        assert read_frontmatter_value(disk3, "closed_at") != ""

        await asyncio.sleep(0.25)
        assert len(slow_notif_called) == 1

        # Re-sending identical receipt_id must be idempotent and NOT re-fire notification
        r3_dup = await client.post(
            "/api/specs/by-id/S063/report",
            headers={"Authorization": f"Bearer {tok_rep['token']}"},
            json={
                "status": "complete",
                "receipt_id": "rcpt_unique_complete_063",
                "summary": "all done",
            },
        )
        assert r3_dup.status_code == 200
        assert r3_dup.json()["receipt_created"] is False
        await asyncio.sleep(0.2)
        assert len(slow_notif_called) == 1
        assert len(list_receipts("S063")) == 1


@pytest.mark.asyncio
async def test_session_scoped_claims_do_not_clobber_other_sessions(
    client, isolated_sync_env
):
    _write_spec_file(
        isolated_sync_env["specs_dir"] / "multi-session.md",
        spec_id="S070",
        status="spec",
    )
    tok_impl = mint_handoff_token("S070", role="implement", session_id="session-impl")
    tok_rev = mint_handoff_token("S070", role="review", session_id="session-rev")

    # Session 1 starts implementing
    r1 = await client.post(
        "/api/specs/by-id/S070/report",
        headers={"Authorization": f"Bearer {tok_impl['token']}"},
        json={"status": "in-progress", "agent": "builder-a", "summary": "coding"},
    )
    assert r1.status_code == 200

    # Session 2 starts reviewing concurrently
    r2 = await client.post(
        "/api/specs/by-id/S070/report",
        headers={"Authorization": f"Bearer {tok_rev['token']}"},
        json={"status": "in-progress", "agent": "reviewer-b", "summary": "reviewing"},
    )
    assert r2.status_code == 200

    receipts_before = await client.get("/api/specs/by-id/S070/receipts")
    assert receipts_before.status_code == 200
    body_before = receipts_before.json()
    assert len(body_before["claims"]) == 2
    assert {c["session_id"] for c in body_before["claims"]} == {"session-impl", "session-rev"}

    # Session 1 finishes (ready-for-review): only session-impl claim is released
    r3 = await client.post(
        "/api/specs/by-id/S070/report",
        headers={"Authorization": f"Bearer {tok_impl['token']}"},
        json={"status": "ready-for-review", "agent": "builder-a", "summary": "ready"},
    )
    assert r3.status_code == 200

    receipts_after = await client.get("/api/specs/by-id/S070/receipts")
    assert receipts_after.status_code == 200
    body_after = receipts_after.json()
    assert len(body_after["claims"]) == 1
    assert body_after["claims"][0]["session_id"] == "session-rev"
    assert body_after["claims"][0]["role"] == "review"
    assert body_after["completion_policy"] == "complete_on_merge"
    assert len(body_after["receipts"]) == 3
    assert len(body_after["active_tokens"]) == 2


# ---------------------------------------------------------------------------
# 7. Create Spec from Plan: GET /api/specs/plans & POST /api/specs/from-plan
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_plans_and_create_spec_from_plan_idempotent_and_archive_aware(
    client, isolated_sync_env, tmp_path
):
    plans_dir = isolated_sync_env["plans_dir"]
    specs_dir = isolated_sync_env["specs_dir"]
    repo_a = isolated_sync_env["repo_a"]
    ident_a = resolve_repo_identity(repo_a)

    # Seed an archived spec S005 so _next_spec_id must skip it and assign S006
    _write_spec_file(
        specs_dir / "archive" / "20260101T000000Z-old.md",
        spec_id="S005",
        status="complete",
    )

    plan_old = plans_dir / "2026-01-01-older-plan.md"
    plan_old.write_text("# Older Plan\n\n- [ ] Step one\n", encoding="utf-8")
    os.utime(plan_old, (1700000000, 1700000000))

    plan_new = plans_dir / "2026-01-02-sync-plan.md"
    plan_new.write_text(
        "# Cross-Session Sync Plan\n\n## Acceptance criteria\n- [ ] Ship report endpoint\n",
        encoding="utf-8",
    )
    os.utime(plan_new, (1700005000, 1700005000))

    list_resp = await client.get("/api/specs/plans")
    assert list_resp.status_code == 200
    plans = list_resp.json()["plans"]
    assert len(plans) == 2
    assert plans[0]["filename"] == "2026-01-02-sync-plan.md"
    assert plans[0]["title"] == "Cross-Session Sync Plan"
    assert plans[0]["already_tracked_spec_id"] is None
    assert plans[1]["filename"] == "2026-01-01-older-plan.md"

    with patch(
        "routers.projects.list_git_repos",
        AsyncMock(return_value=isolated_sync_env["discovered_payload"]),
    ):
        # Create spec from plan_new
        c1 = await client.post(
            "/api/specs/from-plan",
            json={"plan_path": str(plan_new)},
        )
        assert c1.status_code == 200
        d1 = c1.json()
        assert d1["ok"] is True
        assert d1["created"] is True
        assert d1["spec_id"] == "S006"
        assert d1["project_id"] == ident_a.project_id
        assert d1["repo_path"] == ident_a.canonical_repo_path
        assert d1["target_branch"] == "main"
        created_path = Path(d1["path"])
        assert created_path.exists()
        text = created_path.read_text(encoding="utf-8")
        assert read_frontmatter_value(text, "status") == "spec"
        assert read_frontmatter_value(text, "spec_id") == "S006"
        assert read_frontmatter_value(text, "promoted_at") != ""
        assert read_spec_revision(text) == 1
        assert read_frontmatter_value(text, "source_plan_path") == str(plan_new.resolve())

        # Repeat call is idempotent -> created: False, same spec_id, no duplicate file
        c2 = await client.post(
            "/api/specs/from-plan",
            json={"plan_path": str(plan_new)},
        )
        assert c2.status_code == 200
        d2 = c2.json()
        assert d2["ok"] is True
        assert d2["created"] is False
        assert d2["spec_id"] == "S006"
        assert d2["path"] == d1["path"]

        # GET /api/specs/plans now reports already_tracked_spec_id == "S006"
        list_resp2 = await client.get("/api/specs/plans")
        plans2 = list_resp2.json()["plans"]
        assert plans2[0]["already_tracked_spec_id"] == "S006"

        # Plan inside an authorized git repo's plans/ dir is accepted
        repo_plan_dir = repo_a / "plans"
        repo_plan_dir.mkdir(exist_ok=True)
        repo_plan = repo_plan_dir / "2026-02-01-repo-plan.md"
        repo_plan.write_text("# Repo Scoped Plan\n\n- [ ] Build it\n", encoding="utf-8")
        c_repo = await client.post(
            "/api/specs/from-plan",
            json={"plan_path": str(repo_plan)},
        )
        assert c_repo.status_code == 200
        assert c_repo.json()["created"] is True
        assert c_repo.json()["spec_id"] == "S007"

        # Plan outside allowed dirs is rejected with 403
        outside_plan = tmp_path / "secret.md"
        outside_plan.write_text("# Not a plan\n", encoding="utf-8")
        c_outside = await client.post(
            "/api/specs/from-plan",
            json={"plan_path": str(outside_plan)},
        )
        assert c_outside.status_code == 403

        # Inline markdown_content creates promoted specs with slug collision guard
        c_md1 = await client.post(
            "/api/specs/from-plan",
            json={
                "title": "Inline Plan Feature",
                "markdown_content": "## Problem\nNeed sync\n\n## Acceptance criteria\n- [ ] Works\n",
            },
        )
        assert c_md1.status_code == 200
        assert c_md1.json()["created"] is True
        c_md2 = await client.post(
            "/api/specs/from-plan",
            json={
                "title": "Inline Plan Feature",
                "markdown_content": "## Problem\nSecond copy\n\n## Acceptance criteria\n- [ ] Works too\n",
            },
        )
        assert c_md2.status_code == 200
        assert c_md2.json()["created"] is True
        assert c_md2.json()["path"] != c_md1.json()["path"]
        assert Path(c_md2.json()["path"]).name.endswith("-2.md")


# ---------------------------------------------------------------------------
# 8. Edits made inside the app share the same lock and revision as reports
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "suffix, payload",
    [
        ("criteria", {"text": "Record structured delivery receipts", "checked": True}),
        ("body", {"body": "# New body\n\n## Acceptance criteria\n- [ ] Brand new first item\n"}),
        ("title", {"title": "Renamed spec"}),
        ("status", {"status": "building"}),
        ("no-ac-needed", {"no_ac_needed": True}),
        ("clarity", {"check": "is_unblocked", "fix": "Nothing is blocking this."}),
        ("github-pr", {"github_pr": "owner/repo#12"}),
    ],
)
async def test_in_app_edits_bump_revision_so_stale_reports_conflict(
    client, isolated_sync_env, suffix, payload
):
    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "in-app-edit.md", spec_id="S080", spec_revision=4
    )
    tok = mint_handoff_token("S080", session_id="s80")

    edited = await client.patch(f"/api/specs/{spec_file}/{suffix}", json=payload)
    assert edited.status_code == 200, edited.text
    after_edit = spec_file.read_text(encoding="utf-8")
    assert read_spec_revision(after_edit) == 5

    stale = await client.post(
        "/api/specs/by-id/S080/report",
        headers={"Authorization": f"Bearer {tok['token']}"},
        json={
            "expected_revision": 4,
            "criteria_results": [
                {"criterion_id": "ac_1", "passed": True, "evidence": "ran the old check"}
            ],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["current_revision"] == 5
    assert spec_file.read_text(encoding="utf-8") == after_edit


def test_status_writers_wait_for_the_spec_lock(isolated_sync_env):
    """A status flip racing another writer must not erase that writer's checkbox."""
    import threading

    from services.spec_mutations import mutate_spec_locked

    writers = {
        "router": lambda p: specs_router._set_spec_status(str(p), "building"),
        "service": lambda p: ostk_module.ostk._write_status_to_frontmatter(p, "building"),
        "notes": lambda p: ostk_module.ostk._write_release_notes_to_frontmatter(p, ["Shipped"]),
        "tasks": lambda p: ostk_module.ostk._write_tasks_to_frontmatter(str(p), ["901"]),
    }
    for name, writer in writers.items():
        spec_file = _write_spec_file(
            isolated_sync_env["specs_dir"] / f"race-{name}.md", spec_id="S081"
        )
        inside = threading.Event()

        def slow_check(text: str, _rev: int):
            inside.set()
            time.sleep(0.2)
            return text.replace("- [ ] Record", "- [x] Record"), None

        holder = threading.Thread(target=mutate_spec_locked, args=(spec_file, slow_check))
        holder.start()
        assert inside.wait(5)
        writer(spec_file)
        holder.join(5)

        final = spec_file.read_text(encoding="utf-8")
        assert "- [x] Record structured delivery receipts" in final, name
        expected = {"notes": "release_notes:", "tasks": '- "901"'}.get(name, "status: building")
        assert expected in final, name


def test_engine_bookkeeping_does_not_invalidate_a_handoff(isolated_sync_env):
    """Linking tasks or saving release notes leaves the criteria, and so the revision, alone."""
    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "bookkeeping.md", spec_id="S082", spec_revision=3
    )
    ostk_module.ostk._write_tasks_to_frontmatter(str(spec_file), ["902"])
    ostk_module.ostk._write_release_notes_to_frontmatter(spec_file, ["Shipped"])
    assert read_spec_revision(spec_file.read_text(encoding="utf-8")) == 3


@pytest.mark.asyncio
async def test_retried_report_replays_without_touching_the_spec(client, isolated_sync_env):
    """A lost response is safe to retry: same receipt_id, same expected_revision, no 409."""
    ss_module.save_settings({"spec_completion_policy": "complete_on_report"})
    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "retry.md", spec_id="S083", status="building"
    )
    tok = mint_handoff_token("S083", session_id="s83")
    payload = {
        "status": "complete",
        "receipt_id": "rcpt_retry_083",
        "expected_revision": 1,
        "summary": "done",
    }
    headers = {"Authorization": f"Bearer {tok['token']}"}
    with patch.object(specs_router, "_fire_spec_complete_notification") as notify:
        first = await client.post("/api/specs/by-id/S083/report", headers=headers, json=payload)
        assert first.status_code == 200
        assert first.json()["receipt_created"] is True
        on_disk = spec_file.read_text(encoding="utf-8")

        retry = await client.post("/api/specs/by-id/S083/report", headers=headers, json=payload)
        assert retry.status_code == 200, retry.text
        assert retry.json()["receipt_created"] is False
        assert retry.json()["status"] == "complete"
        assert retry.json()["spec_revision"] == first.json()["spec_revision"]
        await asyncio.sleep(0.05)
        assert notify.call_count == 1
    assert spec_file.read_text(encoding="utf-8") == on_disk


@pytest.mark.asyncio
async def test_second_completion_report_keeps_original_closed_at(client, isolated_sync_env):
    ss_module.save_settings({"spec_completion_policy": "complete_on_report"})
    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "closed-at.md",
        spec_id="S084",
        status="complete",
        extra_fm={"closed_at": "2026-12-01T00:00:00Z"},
    )
    tok = mint_handoff_token("S084", session_id="s84")
    resp = await client.post(
        "/api/specs/by-id/S084/report",
        headers={"Authorization": f"Bearer {tok['token']}"},
        json={"status": "complete", "summary": "also done"},
    )
    assert resp.status_code == 200
    text = spec_file.read_text(encoding="utf-8")
    assert read_frontmatter_value(text, "closed_at") == "2026-12-01T00:00:00Z"


@pytest.mark.asyncio
async def test_body_save_opened_before_a_report_cannot_erase_its_checkmarks(
    client, isolated_sync_env
):
    spec_file = _write_spec_file(
        isolated_sync_env["specs_dir"] / "body-race.md", spec_id="S085", spec_revision=1
    )
    tok = mint_handoff_token("S085", session_id="s85")
    report = await client.post(
        "/api/specs/by-id/S085/report",
        headers={"Authorization": f"Bearer {tok['token']}"},
        json={
            "criteria_results": [{"criterion_id": "ac_1", "passed": True, "evidence": "ran it"}]
        },
    )
    assert report.json()["spec_revision"] == 2

    stale = await client.patch(
        f"/api/specs/{spec_file}/body", json={"body": "old text", "expected_revision": 1}
    )
    assert stale.status_code == 409
    assert "- [x] Record structured delivery receipts" in spec_file.read_text(encoding="utf-8")

    fresh = await client.patch(
        f"/api/specs/{spec_file}/body", json={"body": "new text", "expected_revision": 2}
    )
    assert fresh.status_code == 200
    assert fresh.json()["spec_revision"] == 3


@pytest.mark.asyncio
async def test_repo_list_names_the_parent_and_leaves_out_worktree_copies(client, isolated_sync_env, monkeypatch):
    """Projects lists each project once. A worktree copy only shows while it is the active one."""
    repo_a = isolated_sync_env["repo_a"]
    monkeypatch.setattr(projects_router, "TORIOS_DIR", repo_a.parent)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: isolated_sync_env["home"]))

    resp = await client.get("/api/projects/repos")
    assert resp.status_code == 200
    by_path = {r["path"]: r for r in resp.json()["repos"]}
    parent = str(repo_a.resolve())
    worktree = str(isolated_sync_env["worktree_a"].resolve())
    beta = str(isolated_sync_env["repo_b"].resolve())
    assert by_path[parent]["canonical_repo_path"] == parent
    assert worktree not in by_path
    assert by_path[beta]["canonical_repo_path"] == beta
    assert by_path[beta]["target_branch"] == "develop"

    monkeypatch.setattr(projects_router, "get_active_repo_path", lambda: Path(worktree))
    resp = await client.get("/api/projects/repos")
    active = next(r for r in resp.json()["repos"] if r["path"] == worktree)
    assert active["canonical_repo_path"] == parent and active["target_branch"] == "main"
