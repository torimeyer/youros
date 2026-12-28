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
    assert status_res.json() == {
        "enabled": False,
        "reviewer": None,
        "max_revisions": 2,
    }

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

        # 5. Valid override records exact head_sha and actor
        ok_ov = client.post(
            f"/api/agents/{agent_name}/review/override",
            json={"reason": "Checked manually"},
        )
        assert ok_ov.status_code == 200
        ov_data = ok_ov.json()
        assert ov_data["override"]["head_sha"] == head_sha
        assert ov_data["override"]["reason"] == "Checked manually"
        assert ov_data["override"]["actor"] == "local request"

        # 6. GET /api/agents/{name}/review returns the persisted record
        got = client.get(f"/api/agents/{agent_name}/review")
        assert got.status_code == 200
        assert got.json()["override"]["head_sha"] == head_sha
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)
