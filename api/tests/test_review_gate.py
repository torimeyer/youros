"""TDD tests for Independent Review Before Merge (Phase 1 & Phase 3 gate logic).

Covers:
- Settings validation (review_gate_enabled, review_gate_reviewer, review_gate_max_revisions)
- Review record atomic storage keyed by (repo_path, branch_name)
- Server-side outcome calculation (ignoring model top-level verdict)
- Citation verification, missing requirements, unreadable output
- check_merge_allowed() across receipt, approval, commit SHA, requirements hash,
  uncommitted changes, overlapping main edits, and Merge anyway override
- merge_and_reap_worktree expected_sha enforcement & late-commit preservation
- Delayed task closing & startup interrupted-review recovery
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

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


def _init_repo_with_worktree(tmp_path: Path) -> tuple[Path, Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "app.py").write_text("def greet():\n    return 'hi'\n")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "chore: init")
    base_sha = _git(repo, "rev-parse", "HEAD")

    branch = "worktree-agent-builder-1"
    wt = tmp_path / "wt-builder-1"
    _git(repo, "worktree", "add", "-b", branch, str(wt), base_sha)
    (wt / "app.py").write_text("def greet():\n    return 'hello world'\n")
    _git(wt, "add", "app.py")
    _git(wt, "commit", "-m", "feat: update greeting")
    head_sha = _git(wt, "rev-parse", "HEAD")
    return repo, wt, branch, head_sha


def test_settings_defaults_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from fastapi.testclient import TestClient
    import services.settings_store as ss_mod
    from main import app

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings.json")
    client = TestClient(app)

    res = client.get("/api/settings")
    assert res.status_code == 200
    data = res.json()
    assert data["review_gate_enabled"] is False
    assert data["review_gate_reviewer"] is None
    assert data["review_gate_max_revisions"] == 2

    # Enabling gate without picking a reviewer must return 400
    bad_enable = client.patch("/api/settings", json={"review_gate_enabled": True})
    assert bad_enable.status_code == 400

    # Invalid reviewer name must return 400
    bad_rev = client.patch("/api/settings", json={"review_gate_reviewer": "llama"})
    assert bad_rev.status_code == 400

    # Out-of-range max revisions must return 400
    bad_max = client.patch("/api/settings", json={"review_gate_max_revisions": 6})
    assert bad_max.status_code == 400
    bad_min = client.patch("/api/settings", json={"review_gate_max_revisions": -1})
    assert bad_min.status_code == 400

    # Valid reviewer + enable + revisions succeeds
    ok = client.patch(
        "/api/settings",
        json={
            "review_gate_reviewer": "codex",
            "review_gate_enabled": True,
            "review_gate_max_revisions": 3,
        },
    )
    assert ok.status_code == 200
    updated = client.get("/api/settings").json()
    assert updated["review_gate_enabled"] is True
    assert updated["review_gate_reviewer"] == "codex"
    assert updated["review_gate_max_revisions"] == 3
    for method in ("PUT", "PATCH"):
        with monkeypatch.context() as m:
            m.setattr("services.native_approval._authenticate", lambda reason: False)
            assert client.request(method, "/api/settings", json={"review_gate_enabled": False}).status_code == 403
    assert client.get("/api/settings").json()["review_gate_enabled"] is True


def test_server_outcome_ignores_model_approved_claim():
    from services.review_gate import evaluate_review_output

    reqs = [
        {"id": "R1", "text": "Return hello world"},
        {"id": "R2", "text": "Preserve greet signature"},
    ]
    # Model tries to claim "approved": true while marking R1 not_met
    model_output = {
        "approved": True,
        "outcome": "approved",
        "requirements": [
            {"id": "R1", "result": "not_met", "evidence": "app.py:2"},
            {"id": "R2", "result": "met", "evidence": "app.py:1"},
        ],
        "findings": [],
    }
    outcome, reason, norm_reqs, norm_findings = evaluate_review_output(
        model_output, reqs
    )
    assert outcome == "changes_needed"
    assert norm_reqs[0]["result"] == "not_met"

    # Any blocking finding -> changes_needed even if all requirements met
    blocking_output = {
        "requirements": [
            {"id": "R1", "result": "met", "evidence": "app.py:2"},
            {"id": "R2", "result": "met", "evidence": "app.py:1"},
        ],
        "findings": [
            {"blocking": True, "file": "app.py", "line": 2, "message": "Breaks caller"}
        ],
    }
    outcome2, _, _, _ = evaluate_review_output(blocking_output, reqs)
    assert outcome2 == "changes_needed"

    # Any cannot_tell with no not_met/blocking -> needs_you
    unsure_output = {
        "requirements": [
            {"id": "R1", "result": "cannot_tell", "evidence": "app.py:2"},
            {"id": "R2", "result": "met", "evidence": "app.py:1"},
        ],
        "findings": [],
    }
    outcome3, _, _, _ = evaluate_review_output(unsure_output, reqs)
    assert outcome3 == "needs_you"

    # Missing requirement -> needs_you
    missing_req = {
        "requirements": [
            {"id": "R1", "result": "met", "evidence": "app.py:2"},
        ],
        "findings": [],
    }
    outcome4, reason4, _, _ = evaluate_review_output(missing_req, reqs)
    assert outcome4 == "needs_you"
    assert "missing" in (reason4 or "").lower()

    # All met + non-blocking style note -> approved
    good_output = {
        "requirements": [
            {"id": "R1", "result": "met", "evidence": "app.py:2"},
            {"id": "R2", "result": "met", "evidence": "app.py:1"},
        ],
        "findings": [
            {"blocking": False, "file": "app.py", "line": 1, "message": "Nit: docstring"}
        ],
    }
    outcome5, _, _, _ = evaluate_review_output(good_output, reqs)
    assert outcome5 == "approved"


def test_review_record_persistence_and_sha_requirements_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import review_gate as rg

    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")
    repo, wt, branch, head_sha = _init_repo_with_worktree(tmp_path)
    base_sha = _git(repo, "rev-parse", "main")

    # Add a passing journal test run so receipt verifies
    journal_dir = wt / ".ostk"
    journal_dir.mkdir(parents=True, exist_ok=True)
    (journal_dir / "journal.jsonl").write_text(
        json.dumps({"event": "tool.bash", "cmd": "pytest api/tests/test_app.py", "exit_code": 0})
        + "\n"
    )

    rec = rg.create_or_load_record(
        repo_path=str(repo),
        branch_name=branch,
        task_id=None,
        spec_path=None,
    )
    req_hash = rg.compute_requirements_hash([{"id": "R1", "text": "Say hello world"}])
    rec["state"] = "approved"
    rec["rounds"].append(
        {
            "head_sha": head_sha,
            "merge_base_sha": base_sha,
            "builder_agent": "builder-1",
            "reviewer_runtime": "codex",
            "requirements_hash": req_hash,
            "requirements": [
                {"id": "R1", "text": "Say hello world", "result": "met", "evidence": "app.py:2"}
            ],
            "findings": [],
            "outcome": "approved",
            "reason": None,
        }
    )
    rg.save_record(rec)

    # Matching commit + requirements hash + verified receipt -> allowed
    chk = rg.check_merge_allowed(
        repo_root=repo,
        branch_name=branch,
        worktree_path=wt,
        task_id=None,
        current_requirements_hash=req_hash,
        gate_enabled=True,
    )
    assert chk.allowed is True
    assert chk.expected_sha == head_sha

    # Changing requirements invalidates approval
    new_req_hash = rg.compute_requirements_hash([{"id": "R1", "text": "Say goodbye"}])
    chk_req = rg.check_merge_allowed(
        repo_root=repo,
        branch_name=branch,
        worktree_path=wt,
        task_id=None,
        current_requirements_hash=new_req_hash,
        gate_enabled=True,
    )
    assert chk_req.allowed is False
    assert "requirements" in chk_req.reason.lower()

    # Uncommitted file in worktree blocks merge
    (wt / "untracked.txt").write_text("wip")
    chk_dirty = rg.check_merge_allowed(
        repo_root=repo,
        branch_name=branch,
        worktree_path=wt,
        task_id=None,
        current_requirements_hash=req_hash,
        gate_enabled=True,
    )
    assert chk_dirty.allowed is False
    assert "uncommitted" in chk_dirty.reason.lower()
    (wt / "untracked.txt").unlink()

    # New commit on branch invalidates approval
    (wt / "app.py").write_text("def greet():\n    return 'changed'\n")
    _git(wt, "add", "app.py")
    _git(wt, "commit", "-m", "feat: late commit")
    new_sha = _git(wt, "rev-parse", "HEAD")
    chk_new = rg.check_merge_allowed(
        repo_root=repo,
        branch_name=branch,
        worktree_path=wt,
        task_id=None,
        current_requirements_hash=req_hash,
        gate_enabled=True,
    )
    assert chk_new.allowed is False
    assert "commit" in chk_new.reason.lower()

    # Override applies only to exact commit
    rg.record_override(
        repo_path=str(repo),
        branch_name=branch,
        head_sha=new_sha,
        reason="Verified manually",
        actor="local request",
    )
    chk_ov = rg.check_merge_allowed(
        repo_root=repo,
        branch_name=branch,
        worktree_path=wt,
        task_id=None,
        current_requirements_hash=req_hash,
        gate_enabled=True,
    )
    assert chk_ov.allowed is True
    assert chk_ov.expected_sha == new_sha

    # Another commit cancels the override
    (wt / "app.py").write_text("def greet():\n    return 'changed again'\n")
    _git(wt, "add", "app.py")
    _git(wt, "commit", "-m", "feat: post override commit")
    chk_ov_stale = rg.check_merge_allowed(
        repo_root=repo,
        branch_name=branch,
        worktree_path=wt,
        task_id=None,
        current_requirements_hash=req_hash,
        gate_enabled=True,
    )
    assert chk_ov_stale.allowed is False


def test_merge_and_reap_expected_sha_blocks_and_preserves_late_commit(tmp_path: Path):
    from services.spawn_pipeline import MergeBlockedError, merge_and_reap_worktree

    repo, wt, branch, approved_sha = _init_repo_with_worktree(tmp_path)

    # A late commit lands after approval check
    (wt / "extra.py").write_text("x = 1\n")
    _git(wt, "add", "extra.py")
    _git(wt, "commit", "-m", "feat: late commit after approval")
    late_sha = _git(wt, "rev-parse", "HEAD")

    with pytest.raises(MergeBlockedError):
        merge_and_reap_worktree(
            repo_root=repo,
            branch_name=branch,
            worktree_path=wt,
            expected_sha=approved_sha,
            require_clean_worktree=True,
        )

    # Late commit must NOT be on main, and branch + worktree must still survive!
    main_head = _git(repo, "rev-parse", "main")
    assert main_head != late_sha
    assert main_head != approved_sha
    assert wt.exists()
    assert _git(wt, "rev-parse", "HEAD") == late_sha


def test_startup_recovery_marks_interrupted_reviews_needs_you(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from services import review_gate as rg

    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")
    rec = rg.create_or_load_record(
        repo_path=str(tmp_path / "repo"),
        branch_name="worktree-agent-mid-flight",
        task_id="101",
        spec_path=None,
    )
    rec["state"] = "reviewing"
    rg.save_record(rec)

    recovered = rg.recover_interrupted_reviews()
    assert recovered == 1

    reloaded = rg.load_record(str(tmp_path / "repo"), "worktree-agent-mid-flight")
    assert reloaded is not None
    assert reloaded["state"] == "needs_you"
    assert reloaded["reason"] == "Review was interrupted"


def test_merge_endpoint_returns_409_for_unverified_receipt_and_mismatch_when_gate_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from fastapi.testclient import TestClient
    import routers.agents as agents_mod
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from main import app

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")

    repo, wt, branch, head_sha = _init_repo_with_worktree(tmp_path)
    # No .ostk/journal.jsonl or audit.jsonl -> unverified receipt!

    agent_name = "test-gate-unverified-builder"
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
        assert client.patch(
            "/api/settings",
            json={"review_gate_reviewer": "codex", "review_gate_enabled": True},
        ).status_code == 200

        # Direct call with unverified receipt must return 409
        res = client.post(f"/api/agents/{agent_name}/merge-and-reap", json={})
        assert res.status_code == 409
        assert "receipt" in res.json()["detail"].lower()

        # Caller trying to spoof another branch must return 409
        spoof = client.post(
            f"/api/agents/{agent_name}/merge-and-reap",
            json={"branch_name": "other-branch"},
        )
        assert spoof.status_code == 409
        assert "does not match" in spoof.json()["detail"].lower()

        # Override requires non-empty reason
        bad_ov = client.post(
            f"/api/agents/{agent_name}/review/override",
            json={"reason": "   "},
        )
        assert bad_ov.status_code == 400
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)


def test_gate_on_delays_auto_merge_and_task_closing_until_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from unittest.mock import AsyncMock
    from fastapi.testclient import TestClient
    import routers.agents as agents_mod
    import routers.specs as specs_mod
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from main import app

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")
    ss_mod.settings_store.update({"review_gate_reviewer": "codex", "review_gate_enabled": True})

    repo, wt, branch, head_sha = _init_repo_with_worktree(tmp_path)
    main_before = _git(repo, "rev-parse", "main")

    agent_name = "test-gate-delayed-close"
    agents_mod.agent_metadata[agent_name] = {
        "name": agent_name,
        "status": "running",
        "source": "task-bridge",
        "isolation": "worktree",
        "repo_path": str(repo),
        "worktree_path": str(wt),
        "branch_name": branch,
        "worktree_branch": branch,
        "needle_id": "999",
    }
    close_mock = AsyncMock()
    spec_close_mock = AsyncMock()
    sched_mock = patch("routers.agent_reviews.schedule_review_for_agent")

    try:
        client = TestClient(app)
        with (
            patch.object(agents_mod.ostk, "close_task", close_mock),
            patch.object(specs_mod, "close_spec_builder_task", spec_close_mock),
            patch.object(agents_mod, "_save_agent_state_async", AsyncMock()),
            patch.object(agents_mod, "_fire_unlock_worktree"),
            sched_mock as mocked_sched,
        ):
            resp = client.post(
                f"/api/agents/{agent_name}/complete",
                json={"summary": "done"},
            )
            assert resp.status_code == 200

        # Main must NOT have been merged
        assert _git(repo, "rev-parse", "main") == main_before
        # Neither task nor spec builder task was closed
        close_mock.assert_not_awaited()
        spec_close_mock.assert_not_awaited()
        # Independent review was scheduled
        mocked_sched.assert_called_once_with(agent_name)
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)


def test_revision_cap_and_dedupe_single_review_per_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import asyncio
    from unittest.mock import AsyncMock
    import routers.agents as agents_mod
    import routers.agent_reviews as ar_mod
    import services.review_gate as rg
    import services.settings_store as ss_mod
    from services.review_runner import ReviewRunResult

    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(rg, "reviews_dir", lambda: tmp_path / "reviews")
    ss_mod.settings_store.update(
        {
            "review_gate_reviewer": "codex",
            "review_gate_enabled": True,
            "review_gate_max_revisions": 2,
        }
    )

    repo, wt, branch, head_sha = _init_repo_with_worktree(tmp_path)
    base_sha = _git(repo, "rev-parse", "main")
    (wt / ".ostk").mkdir(parents=True, exist_ok=True)
    (wt / ".ostk" / "journal.jsonl").write_text(
        json.dumps({"event": "tool.bash", "cmd": "pytest", "exit_code": 0}) + "\n"
    )

    agent_name = "test-gate-rev-cap"
    agents_mod.agent_metadata[agent_name] = {
        "name": agent_name,
        "status": "completed",
        "isolation": "worktree",
        "runtime": "claude",
        "model": "sonnet",
        "task": "Return hello world",
        "repo_path": str(repo),
        "worktree_path": str(wt),
        "branch_name": branch,
        "worktree_branch": branch,
        "base_sha": base_sha,
    }

    calls = 0

    def _fake_runner(**kwargs):
        nonlocal calls
        calls += 1
        return ReviewRunResult(
            outcome="changes_needed",
            reason=None,
            requirements=[
                {"id": "R1", "text": "Return hello world", "result": "not_met", "evidence": "app.py:2"}
            ],
            findings=[{"blocking": True, "file": "app.py", "line": 2, "message": "Wrong string"}],
            merge_base_sha=base_sha,
            head_sha=kwargs["head_sha"],
            diff_chars=42,
            secret_files=[],
        )

    handoff_mock = AsyncMock(return_value={"ok": True, "to_agent": "test-gate-rev-cap-r2"})
    try:
        with (
            patch("services.review_runner.run_independent_review", side_effect=_fake_runner),
            patch("services.ostk_handoff.execute_runtime_handoff", handoff_mock),
        ):
            # Round 1 on commit 1 -> revision 1 triggered
            r1 = asyncio.run(ar_mod.run_review_for_agent(agent_name, force=False))
            assert r1 is not None
            assert r1["revisions_used"] == 1
            assert r1["state"] == "revising"
            assert calls == 1

            # Duplicate completion signal for exact same commit -> must NOT run a second review!
            r1_dup = asyncio.run(ar_mod.run_review_for_agent(agent_name, force=False))
            assert calls == 1
            assert r1_dup["revisions_used"] == 1

            # Commit 2 -> revision 2 triggered
            (wt / "app.py").write_text("def greet():\n    return 'almost'\n")
            _git(wt, "add", "app.py")
            _git(wt, "commit", "-m", "fix: attempt 1")
            r2 = asyncio.run(ar_mod.run_review_for_agent(agent_name, force=False))
            assert r2["revisions_used"] == 2
            assert r2["state"] == "revising"
            assert calls == 2
            assert handoff_mock.await_count == 2

            # Commit 3 -> fails again -> limit reached (2), NO 3rd revision, state = needs_you!
            (wt / "app.py").write_text("def greet():\n    return 'still wrong'\n")
            _git(wt, "add", "app.py")
            _git(wt, "commit", "-m", "fix: attempt 2")
            r3 = asyncio.run(ar_mod.run_review_for_agent(agent_name, force=False))
            assert r3["revisions_used"] == 2
            assert r3["state"] == "needs_you"
            assert "limit" in (r3["reason"] or "").lower()
            assert handoff_mock.await_count == 2
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)


def test_hooks_fail_closed_when_server_unreachable_or_gate_enabled(tmp_path: Path):
    hook_stop = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "ostk-agent-stop.sh"
    repo, wt, branch, head_sha = _init_repo_with_worktree(tmp_path)
    main_before = _git(repo, "rev-parse", "main")

    # Fake bin with curl failing (server unreachable)
    fake_bin = tmp_path / "bin_fail"
    fake_bin.mkdir()
    (fake_bin / "curl").write_text("#!/bin/bash\nexit 7\n")
    (fake_bin / "curl").chmod(0o755)
    (fake_bin / "ostk").write_text("#!/bin/bash\nexit 0\n")
    (fake_bin / "ostk").chmod(0o755)

    homed = tmp_path / "home"
    (homed / ".youros" / "subagents").mkdir(parents=True)
    (homed / ".youros" / "subagents" / "last.name").write_text("builder-1")

    env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin:/opt/homebrew/bin",
        "HOME": str(homed),
        "AGENT_AUTO_MERGE_ENABLED": "1",
    }
    res = subprocess.run(
        ["bash", str(hook_stop)],
        cwd=str(wt),
        input='{"session_id":"s1"}',
        text=True,
        capture_output=True,
        env=env,
    )
    assert res.returncode == 0
    # Unreachable server must leave main unchanged!
    assert _git(repo, "rev-parse", "main") == main_before
    assert "SKIP auto-merge" in res.stderr

    # Now mock curl returning {"enabled": true} -> still must NOT merge!
    (fake_bin / "curl").write_text(
        '#!/bin/bash\nif [[ "$*" == *"/api/review-gate/status"* ]]; then echo \'{"enabled": true}\'; fi\nexit 0\n'
    )
    (fake_bin / "curl").chmod(0o755)
    res_on = subprocess.run(
        ["bash", str(hook_stop)],
        cwd=str(wt),
        input='{"session_id":"s1"}',
        text=True,
        capture_output=True,
        env=env,
    )
    assert res_on.returncode == 0
    assert _git(repo, "rev-parse", "main") == main_before


@pytest.fixture(autouse=True)
def mac_approval(monkeypatch):
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)
