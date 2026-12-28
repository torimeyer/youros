"""Router tests for api/routers/agent_reviews.py endpoints."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

API_DIR = Path(__file__).resolve().parents[1]
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _make_repo(tmp_path: Path) -> tuple[Path, Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "file.txt").write_text("v1\n")
    _git(repo, "add", "file.txt")
    _git(repo, "commit", "-m", "init")
    base_sha = _git(repo, "rev-parse", "HEAD")

    branch = "worktree-agent-router-test"
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", branch, str(wt), base_sha)
    (wt / "file.txt").write_text("v2\n")
    _git(wt, "add", "file.txt")
    _git(wt, "commit", "-m", "update")
    head_sha = _git(wt, "rev-parse", "HEAD")
    return repo, wt, branch, head_sha


def test_agent_reviews_endpoints_status_get_post_and_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import routers.agents as agents_mod
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from main import app

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")

    client = TestClient(app)

    # 1. GET /api/review-gate/status reflects defaults
    status_res = client.get("/api/review-gate/status")
    assert status_res.status_code == 200
    status_data = status_res.json()
    assert status_data["enabled"] is False
    assert status_data["reviewer"] is None
    assert status_data["max_revisions"] == 2
    assert status_data["visual_preview_enabled"] is False
    assert status_data["preview_url"] == ""
    assert isinstance(status_data["playwright_available"], bool)

    # 2. Unknown agent returns null on GET /agents/{name}/review
    empty_res = client.get("/api/agents/does-not-exist/review")
    assert empty_res.status_code == 200
    assert empty_res.json() is None

    repo, wt, branch, head_sha = _make_repo(tmp_path)
    agent_name = "router-review-agent"
    agents_mod.agent_metadata[agent_name] = {
        "name": agent_name,
        "status": "completed",
        "isolation": "worktree",
        "repo_path": str(repo),
        "worktree_path": str(wt),
        "branch_name": branch,
        "worktree_branch": branch,
    }
    try:
        # 3. POST /api/agents/{name}/review creates/schedules record
        with patch("routers.agent_reviews.schedule_review_for_agent") as mock_sched:
            run_res = client.post(f"/api/agents/{agent_name}/review", json={"force": True})
            assert run_res.status_code == 200
            payload = run_res.json()
            assert payload["branch_name"] == branch
            mock_sched.assert_called_once_with(agent_name, force=True)

        # 4. POST /api/agents/{name}/review/override rejects empty reason
        bad_ov = client.post(
            f"/api/agents/{agent_name}/review/override",
            json={"reason": "   "},
        )
        assert bad_ov.status_code == 400

        with patch("services.native_approval._authenticate", return_value=False):
            denied = client.post(f"/api/agents/{agent_name}/review/override", json={"reason": "manual"})
            assert denied.status_code == 403

        # 5. Valid override records exact head_sha and actor
        ok_ov = client.post(
            f"/api/agents/{agent_name}/review/override",
            json={"reason": "Checked manually"},
        )
        assert ok_ov.status_code == 200
        ov_data = ok_ov.json()
        assert ov_data["override"]["head_sha"] == head_sha
        assert ov_data["override"]["reason"] == "Checked manually"
        assert ov_data["override"]["actor"] == "Mac owner"

        # 6. GET /api/agents/{name}/review returns the persisted record
        got = client.get(f"/api/agents/{agent_name}/review")
        assert got.status_code == 200
        assert got.json()["override"]["head_sha"] == head_sha
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)


def test_inline_diff_endpoint_hunks_and_secret_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import routers.agents as agents_mod
    import services.review_gate as rg
    from main import app

    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")
    repo, wt, branch, head_sha = _make_repo(tmp_path)
    (wt / "ui.tsx").write_text("export const A = 1;\nexport const B = 2;\n")
    _git(wt, "add", "ui.tsx")
    _git(wt, "commit", "-m", "feat: add ui")

    agent_name = "router-diff-agent"
    agents_mod.agent_metadata[agent_name] = {
        "name": agent_name,
        "status": "completed",
        "isolation": "worktree",
        "repo_path": str(repo),
        "worktree_path": str(wt),
        "branch_name": branch,
        "worktree_branch": branch,
    }
    try:
        client = TestClient(app)
        res = client.get(f"/api/agents/{agent_name}/review/diff")
        assert res.status_code == 200
        data = res.json()
        assert data["blocked_secret_files"] == []
        paths = [f["path"] for f in data["files"]]
        assert "file.txt" in paths
        assert "ui.tsx" in paths

        # Filter to specific file and line
        res_file = client.get(f"/api/agents/{agent_name}/review/diff?file=ui.tsx&line=2")
        assert res_file.status_code == 200
        fdata = res_file.json()
        assert [f["path"] for f in fdata["files"]] == ["ui.tsx"]
        assert "export const B = 2;" in fdata["files"][0]["hunks"][0]["diff"]

        # Secret committed on branch blocks inline diff before splitting
        tok = "ghp_" + "Z9xM4vK2pR7nQ3wL8cF5jH1bT6dY0sA4eU8m"
        (wt / "leak.py").write_text(f"TOKEN = '{tok}'\n")
        _git(wt, "add", "leak.py")
        _git(wt, "commit", "-m", "leak")
        res_secret = client.get(f"/api/agents/{agent_name}/review/diff")
        assert res_secret.status_code == 200
        sdata = res_secret.json()
        assert sdata["blocked_secret_files"] == ["change.diff"]
        assert sdata["files"] == []
        assert tok not in res_secret.text
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)


def test_confirm_requirement_round_pinned_and_promotes_to_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import routers.agents as agents_mod
    import services.review_gate as rg
    from main import app

    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")
    repo, wt, branch, head_sha = _make_repo(tmp_path)
    base_sha = _git(repo, "rev-parse", "main")
    req_hash = rg.compute_requirements_hash(
        [{"id": "R1", "text": "Logic works"}, {"id": "R2", "text": "Visual card aligns"}]
    )

    rec = rg.create_or_load_record(repo_path=str(repo), branch_name=branch)
    rec["state"] = "needs_you"
    rec["reason"] = "Reviewer could not confirm every requirement from code alone."
    rec["rounds"].append(
        {
            "head_sha": head_sha,
            "merge_base_sha": base_sha,
            "builder_agent": "confirm-agent",
            "reviewer_runtime": "codex",
            "requirements_hash": req_hash,
            "requirements": [
                {"id": "R1", "text": "Logic works", "result": "met", "evidence": "file.txt:1"},
                {"id": "R2", "text": "Visual card aligns", "result": "cannot_tell", "evidence": "file.txt:1"},
            ],
            "findings": [],
            "outcome": "needs_you",
            "reason": "Visual check needed",
        }
    )
    rg.save_record(rec)

    agent_name = "confirm-agent"
    agents_mod.agent_metadata[agent_name] = {
        "name": agent_name,
        "status": "completed",
        "isolation": "worktree",
        "repo_path": str(repo),
        "worktree_path": str(wt),
        "branch_name": branch,
        "worktree_branch": branch,
    }
    try:
        client = TestClient(app)

        # Missing X-YourOS-Confirm header -> 400
        no_hdr = client.post(
            f"/api/agents/{agent_name}/review/confirm-requirement",
            json={
                "requirement_id": "R2",
                "note": "Checked visually",
                "head_sha": head_sha,
                "requirements_hash": req_hash,
                "round_index": 0,
                "confirm": True,
            },
        )
        assert no_hdr.status_code == 400

        # Wrong round_index -> 409
        bad_round = client.post(
            f"/api/agents/{agent_name}/review/confirm-requirement",
            headers={"X-YourOS-Confirm": "1"},
            json={
                "requirement_id": "R2",
                "note": "Checked visually",
                "head_sha": head_sha,
                "requirements_hash": req_hash,
                "round_index": 3,
                "confirm": True,
            },
        )
        assert bad_round.status_code == 409

        # Valid confirmation promotes round + record to approved!
        ok = client.post(
            f"/api/agents/{agent_name}/review/confirm-requirement",
            headers={"X-YourOS-Confirm": "1"},
            json={
                "requirement_id": "R2",
                "note": "Checked desktop and mobile previews",
                "head_sha": head_sha,
                "requirements_hash": req_hash,
                "round_index": 0,
                "confirm": True,
            },
        )
        assert ok.status_code == 200
        updated = ok.json()
        assert updated["state"] == "approved"
        assert updated["rounds"][0]["outcome"] == "approved"
        hc = updated["rounds"][0]["requirements"][1]["human_confirmation"]
        assert hc["note"] == "Checked desktop and mobile previews"
        assert hc["head_sha"] == head_sha
        assert hc["confirmed_by"] == "Mac owner"
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)


def test_screenshot_serving_registered_only_and_rejects_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import routers.agents as agents_mod
    import services.review_gate as rg
    import services.review_preview as rp
    from main import app

    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")
    monkeypatch.setattr(rp, "reviews_dir", lambda: tmp_path / "reviews")

    repo, wt, branch, head_sha = _make_repo(tmp_path)
    sha12 = head_sha[:12]
    key = rg.review_key(repo, branch)
    shots_dir = tmp_path / "reviews" / key / sha12 / "screenshots"
    shots_dir.mkdir(parents=True)
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-body"
    (shots_dir / "desktop-1280x800.png").write_bytes(png_bytes)
    (shots_dir / "unregistered.png").write_bytes(png_bytes)
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"SECRET")
    (shots_dir / "escape.png").symlink_to(outside)

    rec = rg.create_or_load_record(repo_path=str(repo), branch_name=branch)
    rec["rounds"].append(
        {
            "head_sha": head_sha,
            "merge_base_sha": head_sha,
            "builder_agent": "shot-agent",
            "reviewer_runtime": "codex",
            "requirements_hash": "abc",
            "requirements": [],
            "findings": [],
            "outcome": "needs_you",
            "previews": [
                {"filename": "desktop-1280x800.png", "viewport": "Desktop 1280x800", "commit_sha": head_sha},
                {"filename": "escape.png", "viewport": "Symlink", "commit_sha": head_sha},
            ],
        }
    )
    rg.save_record(rec)

    agent_name = "shot-agent"
    agents_mod.agent_metadata[agent_name] = {
        "name": agent_name,
        "status": "completed",
        "isolation": "worktree",
        "repo_path": str(repo),
        "worktree_path": str(wt),
        "branch_name": branch,
        "worktree_branch": branch,
    }
    try:
        client = TestClient(app)
        # Registered PNG serves with strict headers
        ok = client.get(f"/api/agents/{agent_name}/review/screenshots/{sha12}/desktop-1280x800.png")
        assert ok.status_code == 200
        assert ok.content == png_bytes
        assert ok.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in ok.headers["content-security-policy"]

        # Unregistered PNG -> 404
        unreg = client.get(f"/api/agents/{agent_name}/review/screenshots/{sha12}/unregistered.png")
        assert unreg.status_code == 404

        # Symlink PNG -> 404
        sym = client.get(f"/api/agents/{agent_name}/review/screenshots/{sha12}/escape.png")
        assert sym.status_code == 404
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)


def test_preview_url_settings_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import services.settings_store as ss_mod
    from main import app

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings.json")
    client = TestClient(app)

    # External host rejected
    assert client.patch("/api/settings", json={"review_gate_preview_url": "https://example.com:443"}).status_code == 400
    # yourOS API ports rejected
    assert client.patch("/api/settings", json={"review_gate_preview_url": "http://127.0.0.1:8000"}).status_code == 400
    assert client.patch("/api/settings", json={"review_gate_preview_url": "http://localhost:8010"}).status_code == 400
    # Valid local preview URL accepted
    ok = client.patch(
        "/api/settings",
        json={
            "review_gate_visual_preview_enabled": True,
            "review_gate_preview_url": "http://127.0.0.1:4173",
        },
    )
    assert ok.status_code == 200
    status = client.get("/api/review-gate/status").json()
    assert status["visual_preview_enabled"] is True
    assert status["preview_url"] == "http://127.0.0.1:4173"
    assert isinstance(status["playwright_available"], bool)


@pytest.fixture(autouse=True)
def mac_approval(monkeypatch):
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)
