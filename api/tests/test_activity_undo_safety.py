"""TDD safety and integration tests for Track 1C-BE:
- Dynamic repo resolution and recorded commit lookup in agent_undo
- Dirty working tree guard, merge commit guard, and conflict auto-abort
- Bounded, secret-redacted diff_preview and repo_name on agent undo endpoints
- GET /api/turn_audit/recent endpoint
- Enriched metadata on GET /api/activity timeline rows
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from main import app
import routers.agent_undo as undo_module
from routers import agents as agents_module
from services.turn_audit_store import TurnAuditStore


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
    )
    return proc


def _init_repo(repo_dir: Path, author_name: str = "safe-agent") -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    assert _git(["init", "-b", "main"], repo_dir).returncode == 0
    assert _git(["config", "user.email", "agent@example.com"], repo_dir).returncode == 0
    assert _git(["config", "user.name", author_name], repo_dir).returncode == 0

    readme = repo_dir / "README.md"
    readme.write_text("base line\n", encoding="utf-8")
    assert _git(["add", "README.md"], repo_dir).returncode == 0
    assert _git(["commit", "-m", "chore: initial base commit"], repo_dir).returncode == 0
    return repo_dir


def _head_sha(repo_dir: Path) -> str:
    proc = _git(["rev-parse", "HEAD"], repo_dir)
    assert proc.returncode == 0
    return proc.stdout.strip()


def _seed_turn_audit(audit_dir: Path, filename: str, before: str, after: str) -> str:
    target = audit_dir / filename
    target.write_text(before, encoding="utf-8")

    store = TurnAuditStore(data_dir=audit_dir)
    turn_id = store.begin_turn(tab_id="tab-1", repo_root=audit_dir)
    store._snapshot_file(turn_id, str(target), before)

    target.write_text(after, encoding="utf-8")
    gen_table = audit_dir / ".ostk" / "gen_table.jsonl"
    gen_table.parent.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with gen_table.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "path": str(target),
                    "generation": 1,
                    "writer": "claude-code-42",
                    "timestamp": ts,
                    "mtime": None,
                }
            )
            + "\n"
        )
    store.end_turn(turn_id, gen_table_path=gen_table, repo_root=audit_dir)
    return turn_id


# ---------------------------------------------------------------------------
# 1. Dynamic repo resolution, recorded commit lookup, and diff_preview
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_agent_repo_root_uses_metadata_and_returns_preview(tmp_path: Path):
    repo = _init_repo(tmp_path / "my-project-repo", author_name="builder-bot")
    (repo / "feature.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    assert _git(["add", "feature.py"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: add greeting"], repo).returncode == 0
    agent_sha = _head_sha(repo)

    agents_module.agent_metadata["builder-bot"] = {
        "name": "builder-bot",
        "repo_path": str(repo),
        "commit_sha": agent_sha,
    }

    assert undo_module._resolve_agent_repo_root("builder-bot") == repo.resolve()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/agents/builder-bot/last-change")

    assert resp.status_code == 200
    body = resp.json()
    assert body["commit_sha"] == agent_sha
    assert body["repo_name"] == "my-project-repo"
    assert "diff_preview" in body
    assert "feature.py" in body["diff_preview"]
    assert "+def greet():" in body["diff_preview"]


@pytest.mark.asyncio
async def test_last_change_prefers_recorded_sha_and_redacts_and_caps_diff_preview(tmp_path: Path):
    repo = _init_repo(tmp_path / "secret-repo", author_name="other-person")
    # Build a high-entropy token string dynamically so static scanners do not flag test source.
    fake_secret = "ghp_" + "9xK2mP7qR4vW8zN3bC6fH1jL5tY0dS2aE8uI"
    big_padding = "\n".join(f"line_{i:04d} = {i}" for i in range(900))
    (repo / "config.py").write_text(
        f"TOKEN = '{fake_secret}'\n{big_padding}\n",
        encoding="utf-8",
    )
    assert _git(["add", "config.py"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: recorded commit"], repo).returncode == 0
    recorded_sha = _head_sha(repo)

    # Add a later commit authored by the agent name to prove recorded SHA wins.
    assert _git(["config", "user.name", "receipt-bot"], repo).returncode == 0
    (repo / "later.txt").write_text("later\n", encoding="utf-8")
    assert _git(["add", "later.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "chore: later commit"], repo).returncode == 0

    agents_module.agent_metadata["receipt-bot"] = {
        "name": "receipt-bot",
        "project_path": str(repo),
        "receipt": {"commit_sha": recorded_sha},
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/agents/receipt-bot/last-change")

    assert resp.status_code == 200
    body = resp.json()
    assert body["commit_sha"] == recorded_sha
    assert body["repo_name"] == "secret-repo"
    assert len(body["diff_preview"]) <= 12_000
    assert fake_secret not in body["diff_preview"]
    assert "[REDACTED:github_token]" in body["diff_preview"]
    assert fake_secret not in body["diff"]


# ---------------------------------------------------------------------------
# 2. Clean undo, dirty guard, merge guard, and conflict auto-abort
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_clean_undo_succeeds_and_returns_revert_sha_and_diff_preview(tmp_path: Path):
    repo = _init_repo(tmp_path / "clean-undo-repo", author_name="clean-bot")
    (repo / "notes.txt").write_text("added by clean-bot\n", encoding="utf-8")
    assert _git(["add", "notes.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: add notes"], repo).returncode == 0
    agent_sha = _head_sha(repo)

    agents_module.agent_metadata["clean-bot"] = {
        "name": "clean-bot",
        "repo_path": str(repo),
        "commit_sha": agent_sha,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agents/clean-bot/undo",
            json={"commit_sha": agent_sha, "confirm": True},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["reverted"] == agent_sha
    assert len(body["revert_commit"]) == 40
    assert body["revert_commit"] != agent_sha
    assert body["repo_name"] == "clean-undo-repo"
    assert isinstance(body["diff_preview"], str)
    assert "notes.txt" in body["diff_preview"]
    assert not (repo / "notes.txt").exists()
    assert _git(["status", "--porcelain"], repo).stdout.strip() == ""


@pytest.mark.asyncio
async def test_undo_refuses_dirty_working_tree_with_409(tmp_path: Path):
    repo = _init_repo(tmp_path / "dirty-repo", author_name="dirty-bot")
    (repo / "app.txt").write_text("v1\n", encoding="utf-8")
    assert _git(["add", "app.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: add app.txt"], repo).returncode == 0
    agent_sha = _head_sha(repo)

    # Leave uncommitted edits in the working tree.
    (repo / "README.md").write_text("uncommitted user edit\n", encoding="utf-8")

    agents_module.agent_metadata["dirty-bot"] = {
        "name": "dirty-bot",
        "repo_path": str(repo),
        "commit_sha": agent_sha,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agents/dirty-bot/undo",
            json={"commit_sha": agent_sha, "confirm": True},
        )

    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        "Cannot undo right now because this folder has uncommitted changes. "
        "Commit or stash your edits first so nothing gets overwritten."
    )
    assert _head_sha(repo) == agent_sha
    assert (repo / "README.md").read_text(encoding="utf-8") == "uncommitted user edit\n"


@pytest.mark.asyncio
async def test_undo_refuses_merge_commit_with_409(tmp_path: Path):
    repo = _init_repo(tmp_path / "merge-repo", author_name="merge-bot")
    assert _git(["checkout", "-b", "feature-branch"], repo).returncode == 0
    (repo / "branch_file.txt").write_text("from branch\n", encoding="utf-8")
    assert _git(["add", "branch_file.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: branch work"], repo).returncode == 0

    assert _git(["checkout", "main"], repo).returncode == 0
    (repo / "main_file.txt").write_text("from main\n", encoding="utf-8")
    assert _git(["add", "main_file.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "chore: main work"], repo).returncode == 0

    assert _git(["merge", "--no-ff", "feature-branch", "-m", "Merge feature-branch"], repo).returncode == 0
    merge_sha = _head_sha(repo)

    agents_module.agent_metadata["merge-bot"] = {
        "name": "merge-bot",
        "repo_path": str(repo),
        "commit_sha": merge_sha,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agents/merge-bot/undo",
            json={"commit_sha": merge_sha, "confirm": True},
        )

    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        "This change is a merge commit and cannot be safely undone with one click."
    )
    assert _head_sha(repo) == merge_sha
    assert _git(["status", "--porcelain"], repo).stdout.strip() == ""


@pytest.mark.asyncio
async def test_undo_conflict_automatically_aborts_and_keeps_tree_clean(tmp_path: Path):
    repo = _init_repo(tmp_path / "conflict-repo", author_name="conflict-bot")
    shared = repo / "shared.txt"
    shared.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    assert _git(["add", "shared.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "chore: add shared.txt"], repo).returncode == 0

    # Agent edits line 2.
    shared.write_text("alpha\nbeta edited by agent\ngamma\n", encoding="utf-8")
    assert _git(["add", "shared.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: agent edits shared.txt"], repo).returncode == 0
    agent_sha = _head_sha(repo)

    # Later commit rewrites the same line so reverting agent_sha conflicts.
    shared.write_text("alpha\nbeta rewritten later\ngamma\n", encoding="utf-8")
    assert _git(["add", "shared.txt"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: later rewrite"], repo).returncode == 0
    head_before = _head_sha(repo)

    agents_module.agent_metadata["conflict-bot"] = {
        "name": "conflict-bot",
        "repo_path": str(repo),
        "commit_sha": agent_sha,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agents/conflict-bot/undo",
            json={"commit_sha": agent_sha, "confirm": True},
        )

    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "conflict" in detail.lower()
    assert "\u2014" not in detail
    # Automatic git revert --abort must leave the repository completely clean.
    assert _git(["status", "--porcelain"], repo).stdout.strip() == ""
    assert not (repo / ".git" / "REVERT_HEAD").exists()
    assert _head_sha(repo) == head_before
    assert shared.read_text(encoding="utf-8") == "alpha\nbeta rewritten later\ngamma\n"


# ---------------------------------------------------------------------------
# 3. GET /api/turn_audit/recent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_audit_recent_fails_open_when_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MYOS_TURN_AUDIT_DIR", str(tmp_path / "empty_audit"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/turn_audit/recent")

    assert resp.status_code == 200
    assert resp.json() == {"turns": []}


@pytest.mark.asyncio
async def test_turn_audit_recent_returns_turns_clamps_limit_and_tracks_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    audit_dir = tmp_path / "audit_store"
    audit_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MYOS_TURN_AUDIT_DIR", str(audit_dir))

    # Also create an empty turn with no file edits; it must not appear in recent file-edit turns.
    empty_store = TurnAuditStore(data_dir=audit_dir)
    empty_turn = empty_store.begin_turn(tab_id="tab-empty", repo_root=audit_dir)
    empty_store.end_turn(empty_turn, gen_table_path=audit_dir / ".ostk" / "gen_table.jsonl", repo_root=audit_dir)

    turn_a = _seed_turn_audit(audit_dir, "first.py", "a = 1\n", "a = 2\n")
    time.sleep(0.02)
    turn_b = _seed_turn_audit(audit_dir, "second.py", "b = 1\n", "b = 2\n")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp_all = await client.get("/api/turn_audit/recent?limit=30")
        assert resp_all.status_code == 200
        turns = resp_all.json()["turns"]
        assert [t["turn_id"] for t in turns] == [turn_b, turn_a]

        latest = turns[0]
        assert latest["created_at"]
        assert "second.py" in latest["summary"]
        assert str(audit_dir / "second.py") in latest["files"]
        assert "+b = 2" in latest["diff_preview"]
        assert latest["undoable"] is True
        assert latest["undone"] is False

        # Clamping: limit=0 clamps to 1; limit=500 clamps to 100 without 422.
        resp_low = await client.get("/api/turn_audit/recent?limit=0")
        assert resp_low.status_code == 200
        assert len(resp_low.json()["turns"]) == 1

        resp_high = await client.get("/api/turn_audit/recent?limit=500")
        assert resp_high.status_code == 200
        assert len(resp_high.json()["turns"]) == 2

        # Undo turn_b via turn-only POST /api/turn_audit/undo and verify undone=True / undoable=False.
        undo_resp = await client.post("/api/turn_audit/undo", json={"turn_id": turn_b})
        assert undo_resp.status_code == 200
        assert (audit_dir / "second.py").read_text(encoding="utf-8") == "b = 1\n"

        resp_after = await client.get("/api/turn_audit/recent?limit=30")
        after_b = next(t for t in resp_after.json()["turns"] if t["turn_id"] == turn_b)
        assert after_b["undone"] is True
        assert after_b["undoable"] is False

        # External edit on turn_a must refuse turn-wide undo with 409.
        (audit_dir / "first.py").write_text("a = 999\n", encoding="utf-8")
        conflict_resp = await client.post("/api/turn_audit/undo", json={"turn_id": turn_a})
        assert conflict_resp.status_code == 409
        assert (audit_dir / "first.py").read_text(encoding="utf-8") == "a = 999\n"


# ---------------------------------------------------------------------------
# 4. GET /api/activity metadata enrichment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_activity_enriches_agent_and_turn_audit_rows_without_breaking_legacy_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _init_repo(tmp_path / "timeline-repo", author_name="timeline-bot")
    (repo / "widget.py").write_text("VALUE = 42\n", encoding="utf-8")
    assert _git(["add", "widget.py"], repo).returncode == 0
    assert _git(["commit", "-m", "feat: add widget"], repo).returncode == 0
    agent_sha = _head_sha(repo)

    agents_module.agent_metadata["timeline-bot"] = {
        "name": "timeline-bot",
        "repo_path": str(repo),
        "commit_sha": agent_sha,
    }

    audit_dir = tmp_path / "activity_turn_audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MYOS_TURN_AUDIT_DIR", str(audit_dir))
    turn_id = _seed_turn_audit(audit_dir, "draft.md", "old text\n", "new text\n")

    history_rows = [
        {
            "timestamp": "2026-06-10T12:00:00Z",
            "event": "task.added",
            "detail": "->100 Plain task row",
        },
        {
            "timestamp": "2026-06-10T12:05:00Z",
            "event": "agent.completed",
            "detail": 'name="timeline-bot"',
        },
    ]

    with patch("routers.activity.ostk") as mock_ostk:
        mock_ostk.get_history = AsyncMock(return_value=history_rows)
        mock_ostk.list_tasks = AsyncMock(return_value=[])
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/activity?last=50")

    assert resp.status_code == 200
    payload = resp.json()
    events = payload["events"]
    assert payload["count"] == len(events)

    # Every event preserves legacy shape.
    for ev in events:
        for field in ("timestamp", "event", "label", "category", "detail"):
            assert field in ev

    agent_row = next(e for e in events if e["event"] == "agent.completed")
    assert agent_row["agent_name"] == "timeline-bot"
    assert agent_row["repo_name"] == "timeline-repo"
    assert agent_row["commit_sha"] == agent_sha
    assert agent_row["undoable"] is True
    assert "widget.py" in agent_row["diff_preview"]

    turn_row = next(e for e in events if e.get("turn_id") == turn_id)
    assert turn_row["undoable"] is True
    assert "draft.md" in turn_row["detail"]
    assert "+new text" in turn_row["diff_preview"]

    task_row = next(e for e in events if e["event"] == "task.added")
    assert task_row["label"] == "Task created"
    assert task_row["category"] == "task"
    assert "turn_id" not in task_row
    assert "commit_sha" not in task_row
