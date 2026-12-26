"""Tests for Track 2B-BE: Proactive Smart Nudges Backend.

Covers:
- POST /api/task-suggestions/{id}/apply and /dismiss (including 404 on unknown ID)
- patterns.py cluster grouping by (kind, topic_key) without mega-collapse
- pattern_watcher.py extraction of workflow:repeat and blocker:recurring bullets
- Unified nudges router: aggregation, 3-item cap, snooze (with 0o600 atomic state),
  dismiss (with task_suggestions delegation), apply, and fail-open behavior
"""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import routers.patterns as patterns_router
from services import agent_patterns as agent_patterns_service
from services import pattern_watcher
from services import task_suggestions


def _ts(days_ago: int) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(days=days_ago)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def _task(
    task_id: str,
    *,
    title: str = "Sample task",
    priority: str = "P1",
    status: str = "open",
    created_days_ago: int = 1,
    description: str = "",
    tags: Optional[list[str]] = None,
    blocks: Optional[list[str]] = None,
    depends_on: Optional[list[str]] = None,
) -> dict:
    out: dict = {
        "id": task_id,
        "title": title,
        "priority": priority,
        "status": status,
        "created_at": _ts(created_days_ago),
        "description": description,
        "tags": tags or [],
    }
    if blocks:
        out["blocks"] = blocks
    if depends_on:
        out["depends_on"] = depends_on
    return out


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch):
    """Isolate YOUROS_HOME, observations, task suggestions, and agent patterns."""
    youros_dir = tmp_path / "youros_home"
    youros_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    obs_dir = tmp_path / "observations"
    obs_dir.mkdir(parents=True, exist_ok=True)
    tiers_file = obs_dir / ".tiers.json"

    monkeypatch.setattr(patterns_router, "_OBS_DIR", obs_dir)
    monkeypatch.setattr(
        patterns_router,
        "load_tiers",
        lambda: pattern_watcher.load_tiers(tiers_path=tiers_file),
    )
    monkeypatch.setattr(
        patterns_router,
        "store_tier",
        lambda cid, t, **kw: pattern_watcher.store_tier(
            cid, t, tiers_path=tiers_file, **kw
        ),
    )
    monkeypatch.setattr(patterns_router, "promote_tier", lambda cid, tier: True)

    fake_audit = tmp_path / "audit.jsonl"
    fake_dismissed = tmp_path / "dismissed_suggestions.json"
    monkeypatch.setattr(task_suggestions, "AUDIT_PATH", fake_audit)
    monkeypatch.setattr(task_suggestions, "DISMISSED_PATH", fake_dismissed)
    task_suggestions.invalidate_cache()

    proven_path = tmp_path / "proven_templates.json"
    proven_path.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(agent_patterns_service, "PROVEN_TEMPLATES_PATH", proven_path)

    yield {
        "youros_dir": youros_dir,
        "obs_dir": obs_dir,
        "tiers_file": tiers_file,
        "audit": fake_audit,
        "dismissed": fake_dismissed,
        "proven": proven_path,
    }

    task_suggestions.invalidate_cache()


def _build_nudges_app() -> FastAPI:
    from routers import nudges as nudges_router

    test_app = FastAPI()
    test_app.include_router(nudges_router.router, prefix="/api")
    return test_app


# ---------------------------------------------------------------------------
# 1. Task suggestions apply / dismiss endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_suggestions_apply_endpoint_applies_and_returns_200(
    client, isolated_env
):
    tasks = [
        _task("->020", priority="P2", description="x", blocks=["->021", "->022", "->023"]),
        _task("->021"),
        _task("->022"),
        _task("->023"),
    ]
    fake_update = AsyncMock(return_value="updated ->020 priority to P0")

    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=tasks),
    ), patch(
        "services.task_suggestions.ostk.update_task_priority",
        new=fake_update,
    ):
        list_resp = await client.get("/api/task-suggestions")
        assert list_resp.status_code == 200
        items = list_resp.json()["suggestions"]
        bottleneck = next(s for s in items if s["type"] == "hidden_bottleneck")

        apply_resp = await client.post(
            f"/api/task-suggestions/{bottleneck['id']}/apply"
        )

    assert apply_resp.status_code == 200
    body = apply_resp.json()
    assert body["ok"] is True
    fake_update.assert_called_once_with("->020", "P0")


@pytest.mark.asyncio
async def test_task_suggestions_apply_unknown_id_returns_404(client, isolated_env):
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=[]),
    ):
        resp = await client.post("/api/task-suggestions/nonexistent-id/apply")

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_task_suggestions_dismiss_endpoint_hides_suggestion(client, isolated_env):
    tasks = [_task("->010", priority="P0", created_days_ago=20)]
    isolated_env["audit"].write_text(
        json.dumps({"event": "task.added", "id": "->010", "timestamp": _ts(20)}) + "\n",
        encoding="utf-8",
    )

    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=tasks),
    ):
        list_resp = await client.get("/api/task-suggestions")
        assert list_resp.status_code == 200
        stale = next(
            s for s in list_resp.json()["suggestions"] if s["type"] == "stale_p0"
        )

        dismiss_resp = await client.post(
            f"/api/task-suggestions/{stale['id']}/dismiss"
        )
        assert dismiss_resp.status_code == 200
        assert dismiss_resp.json()["ok"] is True

        after_resp = await client.get("/api/task-suggestions")
        remaining_ids = [s["id"] for s in after_resp.json()["suggestions"]]
        assert stale["id"] not in remaining_ids


@pytest.mark.asyncio
async def test_task_suggestions_dismiss_unknown_id_returns_404(client, isolated_env):
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=[]),
    ):
        resp = await client.post("/api/task-suggestions/unknown-id/dismiss")

    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 2. patterns.py cluster-collapse fix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_patterns_keeps_distinct_topics_in_separate_clusters(client, isolated_env):
    obs_dir = isolated_env["obs_dir"]
    (obs_dir / "vocab.md").write_text(
        '- 2026-06-01T09:00:00Z vocab:new token="saa" surrounding="saa 273"\n'
        '- 2026-06-01T09:05:00Z vocab:new token="elit" surrounding="say elit"\n'
        '- 2026-06-01T09:10:00Z vocab:new token="saa" surrounding="saa the task"\n',
        encoding="utf-8",
    )
    (obs_dir / "workflows.md").write_text(
        '- 2026-06-01T10:00:00Z workflow:repeat topic="deploy-checks" phrase="every time I deploy I run pytest then tsc"\n'
        '- 2026-06-01T10:05:00Z workflow:repeat topic="deploy-checks" phrase="every time I deploy I run pytest and tsc"\n'
        '- 2026-06-01T10:10:00Z workflow:repeat topic="weekly-metrics" phrase="every week I copy revenue numbers into slides"\n',
        encoding="utf-8",
    )
    (obs_dir / "blockers.md").write_text(
        '- 2026-06-01T11:00:00Z blocker:recurring topic="oauth-refresh" phrase="blocked again on oauth refresh token expiry"\n'
        '- 2026-06-01T11:05:00Z blocker:recurring topic="docker-cache" phrase="keeps failing on docker layer cache"\n',
        encoding="utf-8",
    )

    resp = await client.get("/api/patterns/clusters")
    assert resp.status_code == 200
    clusters = resp.json()["clusters"]

    # Previously collapsed to max 1 cluster per kind. Now distinct topics stay separate.
    vocab_clusters = [c for c in clusters if c["kind"] == "vocab:new"]
    assert len(vocab_clusters) == 2
    saa_cluster = next(c for c in vocab_clusters if "saa" in c["label"])
    elit_cluster = next(c for c in vocab_clusters if "elit" in c["label"])
    assert saa_cluster["count"] == 2
    assert elit_cluster["count"] == 1

    wf_clusters = [c for c in clusters if c["kind"] == "workflow:repeat"]
    assert len(wf_clusters) == 2
    assert sorted(c["count"] for c in wf_clusters) == [1, 2]

    blocker_clusters = [c for c in clusters if c["kind"] == "blocker:recurring"]
    assert len(blocker_clusters) == 2
    assert len(clusters) == 6
    assert len({c["id"] for c in clusters}) == 6


@pytest.mark.asyncio
async def test_patterns_separates_unrelated_task_defer_topics(client, isolated_env):
    obs_dir = isolated_env["obs_dir"]
    (obs_dir / "tasks.md").write_text(
        '- 2026-06-01T09:00:00Z task:defer reason=tori said "defer the billing invoice audit"\n'
        '- 2026-06-01T10:00:00Z task:defer reason=tori said "hold off on the billing invoice cleanup"\n'
        '- 2026-06-01T11:00:00Z task:defer reason=tori said "park the database schema migration later"\n',
        encoding="utf-8",
    )

    resp = await client.get("/api/patterns/clusters")
    assert resp.status_code == 200
    defer_clusters = [c for c in resp.json()["clusters"] if c["kind"] == "task:defer"]
    assert len(defer_clusters) == 2
    assert sorted(c["count"] for c in defer_clusters) == [1, 2]


# ---------------------------------------------------------------------------
# 3. pattern_watcher.py workflow:repeat and blocker:recurring extraction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "Every time I deploy I have to run pytest then tsc",
        "I always run lint then build before pushing",
        "I keep having to clear the cache and restart the simulator",
    ],
)
def test_pattern_watcher_extracts_workflow_repeat(tmp_path: Path, message: str):
    tasks_file = tmp_path / "tasks.md"
    vocab_file = tmp_path / "vocab.md"
    workflows_file = tmp_path / "workflows.md"
    blockers_file = tmp_path / "blockers.md"

    pattern_watcher.observe_turn(
        user_message=message,
        assistant_reply="Got it.",
        tasks_path=tasks_file,
        vocab_path=vocab_file,
        workflows_path=workflows_file,
        blockers_path=blockers_file,
    )

    assert workflows_file.exists(), f"workflows.md not written for: {message}"
    content = workflows_file.read_text(encoding="utf-8")
    assert "workflow:repeat" in content
    assert "topic=" in content


@pytest.mark.parametrize(
    "message",
    [
        "I am blocked again on the OAuth refresh token",
        "The Playwright login suite keeps failing in CI",
        "Stuck on the same database migration lock",
    ],
)
def test_pattern_watcher_extracts_blocker_recurring(tmp_path: Path, message: str):
    tasks_file = tmp_path / "tasks.md"
    vocab_file = tmp_path / "vocab.md"
    workflows_file = tmp_path / "workflows.md"
    blockers_file = tmp_path / "blockers.md"

    pattern_watcher.observe_turn(
        user_message=message,
        assistant_reply="Let us look into it.",
        tasks_path=tasks_file,
        vocab_path=vocab_file,
        workflows_path=workflows_file,
        blockers_path=blockers_file,
    )

    assert blockers_file.exists(), f"blockers.md not written for: {message}"
    content = blockers_file.read_text(encoding="utf-8")
    assert "blocker:recurring" in content
    assert "topic=" in content


def test_pattern_watcher_ignores_neutral_messages_for_workflow_and_blocker(tmp_path: Path):
    tasks_file = tmp_path / "tasks.md"
    vocab_file = tmp_path / "vocab.md"
    workflows_file = tmp_path / "workflows.md"
    blockers_file = tmp_path / "blockers.md"

    pattern_watcher.observe_turn(
        user_message="Please summarize the meeting notes from today.",
        assistant_reply="Here is the summary.",
        tasks_path=tasks_file,
        vocab_path=vocab_file,
        workflows_path=workflows_file,
        blockers_path=blockers_file,
    )

    assert not workflows_file.exists()
    assert not blockers_file.exists()


# ---------------------------------------------------------------------------
# 4. Unified nudges router
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nudges_aggregates_all_sources_and_caps_at_3(isolated_env):
    # Seed 3 task suggestions
    tasks = [
        _task("->101", priority="P2", description="x", blocks=["->102", "->103", "->104"]),
        _task("->102", priority="P0", created_days_ago=40),
        _task("->103", priority="P0", created_days_ago=20),
        _task("->104", priority="P1", description=""),
    ]
    isolated_env["audit"].write_text(
        "\n".join([
            json.dumps({"event": "task.added", "id": "->102", "timestamp": _ts(40)}),
            json.dumps({"event": "task.added", "id": "->103", "timestamp": _ts(20)}),
        ]) + "\n",
        encoding="utf-8",
    )

    # Seed 2 high-signal patterns (workflow + blocker)
    obs_dir = isolated_env["obs_dir"]
    (obs_dir / "workflows.md").write_text(
        '- 2026-06-01T10:00:00Z workflow:repeat topic="deploy-checks" phrase="every time I deploy I run pytest then tsc"\n'
        '- 2026-06-02T10:00:00Z workflow:repeat topic="deploy-checks" phrase="every time I deploy I run pytest then tsc"\n',
        encoding="utf-8",
    )
    (obs_dir / "blockers.md").write_text(
        '- 2026-06-01T11:00:00Z blocker:recurring topic="oauth-refresh" phrase="blocked again on oauth refresh"\n'
        '- 2026-06-02T11:00:00Z blocker:recurring topic="oauth-refresh" phrase="blocked again on oauth refresh"\n',
        encoding="utf-8",
    )

    # Seed 2 proven agent templates
    isolated_env["proven"].write_text(
        json.dumps([
            {
                "template_name": "Code Reviewer",
                "template_id": "tmpl-review",
                "model": "sonnet",
                "budget": 2.0,
                "success_rate": 0.95,
                "spawn_count": 6,
                "promoted_at": "2026-06-01T00:00:00Z",
            },
            {
                "template_name": "Release Checker",
                "template_id": "tmpl-release",
                "model": "haiku",
                "budget": 1.0,
                "success_rate": 0.9,
                "spawn_count": 4,
                "promoted_at": "2026-06-01T00:00:00Z",
            },
        ]),
        encoding="utf-8",
    )

    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=tasks),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/nudges")

    assert resp.status_code == 200
    body = resp.json()
    assert "nudges" in body
    nudges = body["nudges"]
    assert len(nudges) == 3

    required_fields = {"id", "source", "title", "reason", "action_label", "payload"}
    for n in nudges:
        assert required_fields.issubset(n.keys())
        assert isinstance(n["title"], str) and n["title"]
        assert isinstance(n["reason"], str) and n["reason"]
        assert isinstance(n["action_label"], str) and n["action_label"]
        assert isinstance(n["payload"], dict)


@pytest.mark.asyncio
async def test_nudges_snooze_persists_0600_and_hides_for_24h(isolated_env):
    isolated_env["proven"].write_text(
        json.dumps([
            {
                "template_name": "Summarizer",
                "template_id": "tmpl-sum",
                "model": "sonnet",
                "budget": 1.5,
                "success_rate": 1.0,
                "spawn_count": 5,
                "promoted_at": "2026-06-01T00:00:00Z",
            },
        ]),
        encoding="utf-8",
    )

    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=[]),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp1 = await client.get("/api/nudges")
            assert resp1.status_code == 200
            nudges1 = resp1.json()["nudges"]
            assert len(nudges1) == 1
            nudge_id = nudges1[0]["id"]

            # Snooze with default 24h
            snooze_resp = await client.post(
                f"/api/nudges/{nudge_id}/snooze", json={}
            )
            assert snooze_resp.status_code == 200
            assert snooze_resp.json()["ok"] is True
            assert snooze_resp.json()["hours"] == 24

            # Verify state file location under YOUROS_HOME and 0o600 permissions
            state_path = isolated_env["youros_dir"] / "nudges_state.json"
            assert state_path.exists()
            mode = stat.S_IMODE(os.stat(state_path).st_mode)
            assert mode == 0o600

            # Nudge should now be hidden
            resp2 = await client.get("/api/nudges")
            assert resp2.status_code == 200
            assert resp2.json()["nudges"] == []

            # Reject out-of-range snooze hours
            bad_low = await client.post(
                f"/api/nudges/{nudge_id}/snooze", json={"hours": 0}
            )
            bad_high = await client.post(
                f"/api/nudges/{nudge_id}/snooze", json={"hours": 200}
            )
            assert bad_low.status_code == 422
            assert bad_high.status_code == 422

            # Expire snooze in state file -> nudge reappears
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
            state_data["snoozed"][nudge_id] = (
                datetime.now(timezone.utc) - timedelta(hours=1)
            ).isoformat()
            state_path.write_text(json.dumps(state_data), encoding="utf-8")

            resp3 = await client.get("/api/nudges")
            assert len(resp3.json()["nudges"]) == 1
            assert resp3.json()["nudges"][0]["id"] == nudge_id


@pytest.mark.asyncio
async def test_nudges_dismiss_permanently_hides_and_delegates_task_suggestion(
    isolated_env,
):
    tasks = [_task("->201", priority="P0", created_days_ago=20)]
    isolated_env["audit"].write_text(
        json.dumps({"event": "task.added", "id": "->201", "timestamp": _ts(20)}) + "\n",
        encoding="utf-8",
    )

    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=tasks),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp1 = await client.get("/api/nudges")
            nudges1 = resp1.json()["nudges"]
            task_nudge = next(
                n for n in nudges1 if n["source"] == "task_suggestions"
            )
            raw_suggestion_id = task_nudge["payload"]["suggestion_id"]

            dismiss_resp = await client.post(
                f"/api/nudges/{task_nudge['id']}/dismiss"
            )
            assert dismiss_resp.status_code == 200
            assert dismiss_resp.json()["ok"] is True

            # Verify hidden from /api/nudges
            resp2 = await client.get("/api/nudges")
            assert all(n["id"] != task_nudge["id"] for n in resp2.json()["nudges"])

            # Verify delegated to task_suggestions dismissed store
            remaining = await task_suggestions.suggestions(force_refresh=True)
            assert all(s["id"] != raw_suggestion_id for s in remaining)


@pytest.mark.asyncio
async def test_nudges_apply_executes_task_and_pattern_actions_and_resolves(
    isolated_env,
):
    tasks = [
        _task("->301", priority="P2", description="x", blocks=["->302", "->303", "->304"]),
        _task("->302"),
        _task("->303"),
        _task("->304"),
    ]
    obs_dir = isolated_env["obs_dir"]
    (obs_dir / "workflows.md").write_text(
        '- 2026-06-01T10:00:00Z workflow:repeat topic="deploy-checks" phrase="every time I deploy I run pytest then tsc"\n'
        '- 2026-06-02T10:00:00Z workflow:repeat topic="deploy-checks" phrase="every time I deploy I run pytest then tsc"\n',
        encoding="utf-8",
    )

    fake_update = AsyncMock(return_value="updated ->301 priority to P0")
    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=tasks),
    ), patch(
        "services.task_suggestions.ostk.update_task_priority",
        new=fake_update,
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp1 = await client.get("/api/nudges")
            nudges1 = resp1.json()["nudges"]
            task_nudge = next(
                n for n in nudges1 if n["source"] == "task_suggestions"
            )
            pattern_nudge = next(n for n in nudges1 if n["source"] == "patterns")

            # Apply task nudge
            apply_task = await client.post(f"/api/nudges/{task_nudge['id']}/apply")
            assert apply_task.status_code == 200
            assert apply_task.json()["ok"] is True
            fake_update.assert_called_once_with("->301", "P0")

            # Apply pattern nudge
            apply_pattern = await client.post(
                f"/api/nudges/{pattern_nudge['id']}/apply"
            )
            assert apply_pattern.status_code == 200
            assert apply_pattern.json()["ok"] is True

            # Neither applied nudge should reappear
            resp2 = await client.get("/api/nudges")
            remaining_ids = {n["id"] for n in resp2.json()["nudges"]}
            assert task_nudge["id"] not in remaining_ids
            assert pattern_nudge["id"] not in remaining_ids

            # Unknown nudge ID returns 404
            unknown = await client.post("/api/nudges/unknown:nope/apply")
            assert unknown.status_code == 404


@pytest.mark.asyncio
async def test_nudges_fails_open_when_subsystem_errors(isolated_env):
    isolated_env["proven"].write_text(
        json.dumps([
            {
                "template_name": "Reliable Helper",
                "template_id": "tmpl-rel",
                "model": "sonnet",
                "budget": 2.0,
                "success_rate": 0.92,
                "spawn_count": 3,
                "promoted_at": "2026-06-01T00:00:00Z",
            },
        ]),
        encoding="utf-8",
    )

    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.suggestions",
        new=AsyncMock(side_effect=RuntimeError("ostk offline")),
    ), patch(
        "routers.patterns.get_clusters",
        new=AsyncMock(side_effect=RuntimeError("obs dir unreadable")),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/nudges")

    assert resp.status_code == 200
    nudges = resp.json()["nudges"]
    assert len(nudges) == 1
    assert nudges[0]["source"] == "agent_patterns"
    assert "Reliable Helper" in nudges[0]["title"]


@pytest.mark.asyncio
async def test_nudges_resolves_distinct_task_titles_for_same_rule_type(isolated_env):
    """Two stale_p0 suggestions for different tasks must produce distinct titles
    containing each task's real title and include task_title in payload.
    """
    long_title = (
        "Refactor the entire billing reconciliation pipeline and verify every "
        "regional invoice export format"
    )
    tasks = [
        _task(
            "->501",
            title="Fix mobile OAuth callback timeout",
            priority="P0",
            created_days_ago=20,
            description="Investigate redirect timeout on mobile login.",
        ),
        _task(
            "->502",
            title=long_title,
            priority="P0",
            created_days_ago=18,
            description="Reconcile invoice exports.",
        ),
    ]
    isolated_env["audit"].write_text(
        "\n".join([
            json.dumps({"event": "task.added", "id": "->501", "timestamp": _ts(20)}),
            json.dumps({"event": "task.added", "id": "->502", "timestamp": _ts(18)}),
        ]) + "\n",
        encoding="utf-8",
    )

    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=tasks),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/nudges")

    assert resp.status_code == 200
    nudges = resp.json()["nudges"]
    stale_nudges = [
        n for n in nudges
        if n["source"] == "task_suggestions" and n["payload"].get("type") == "stale_p0"
    ]
    assert len(stale_nudges) == 2

    by_task_id = {n["payload"]["task_id"]: n for n in stale_nudges}
    n501 = by_task_id["->501"]
    n502 = by_task_id["->502"]

    assert n501["title"] != n502["title"]
    assert n501["title"] == "Quiet P0 task needs a check-in: Fix mobile OAuth callback timeout"
    assert n501["payload"]["task_title"] == "Fix mobile OAuth callback timeout"

    assert n502["title"] == f"Quiet P0 task needs a check-in: {long_title[:68]}..."
    assert n502["payload"]["task_title"] == long_title


@pytest.mark.asyncio
async def test_nudges_orphaned_cluster_uses_tag_in_title(isolated_env):
    """Orphaned cluster suggestions include the shared tag in the display title."""
    tasks = [
        _task("->601", title="Audit signup funnel", priority="P2", description="a", tags=["growth"]),
        _task("->602", title="Add onboarding checklist", priority="P2", description="b", tags=["growth"]),
        _task("->603", title="Track activation rate", priority="P2", description="c", tags=["growth"]),
    ]

    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=tasks),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/nudges")

    assert resp.status_code == 200
    nudges = resp.json()["nudges"]
    cluster = next(n for n in nudges if n["payload"].get("type") == "orphaned_cluster")
    assert cluster["title"] == 'Link related tasks ("growth")'
    assert cluster["payload"]["task_title"] == "Audit signup funnel"


@pytest.mark.asyncio
async def test_patterns_has_no_personal_stopword_and_isolates_obs_dir_via_youros_home(
    tmp_path, monkeypatch
):
    import routers.patterns as patterns_router

    assert "tori" not in patterns_router._TOPIC_STOPWORDS

    # Reset _OBS_DIR to its default sentinel so YOUROS_HOME resolution runs
    monkeypatch.setattr(patterns_router, "_OBS_DIR", patterns_router._DEFAULT_LEGACY_OBS_DIR)
    isolated_home = tmp_path / "isolated-youros-home"
    isolated_obs = isolated_home / "observations"
    isolated_obs.mkdir(parents=True)
    (isolated_obs / "blockers.md").write_text(
        '- 2026-06-03T10:00:00Z blocker:recurring topic="redis-socket" phrase="redis socket disconnected"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("YOUROS_HOME", str(isolated_home))

    data = await patterns_router.get_clusters()
    clusters = data["clusters"]
    assert len(clusters) == 1
    assert clusters[0]["topic"] == "redis-socket" or "redis" in clusters[0]["topic"]


@pytest.mark.asyncio
async def test_nudges_apply_agent_returns_redirect_url_and_blocker_creates_p1_task(
    isolated_env,
):
    obs_dir = isolated_env["obs_dir"]
    (obs_dir / "blockers.md").write_text(
        '- 2026-06-01T10:00:00Z blocker:recurring topic="sqlite-lock" phrase="sqlite database locked during sync"\n'
        '- 2026-06-02T10:00:00Z blocker:recurring topic="sqlite-lock" phrase="sqlite database locked during sync"\n',
        encoding="utf-8",
    )
    isolated_env["proven"].write_text(
        json.dumps([
            {
                "template_name": "PR Reviewer",
                "template_id": "tmpl-pr-99",
                "model": "sonnet",
                "budget": 2.0,
                "success_rate": 0.95,
                "spawn_count": 4,
                "promoted_at": "2026-06-01T00:00:00Z",
            },
        ]),
        encoding="utf-8",
    )

    fake_add_task = AsyncMock(return_value="created task ->912")
    nudges_app = _build_nudges_app()
    transport = ASGITransport(app=nudges_app)
    with patch(
        "services.task_suggestions.ostk.list_tasks",
        new=AsyncMock(return_value=[]),
    ), patch(
        "routers.nudges.ostk.add_task",
        new=fake_add_task,
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/nudges")
            nudges = resp.json()["nudges"]
            blocker_nudge = next(n for n in nudges if n["source"] == "patterns")
            agent_nudge = next(n for n in nudges if n["source"] == "agent_patterns")

            agent_apply = await client.post(f"/api/nudges/{agent_nudge['id']}/apply")
            assert agent_apply.status_code == 200
            agent_body = agent_apply.json()
            assert agent_body["redirect_url"] == "/agents?template=tmpl-pr-99"

            blocker_apply = await client.post(f"/api/nudges/{blocker_nudge['id']}/apply")
            assert blocker_apply.status_code == 200
            blocker_body = blocker_apply.json()
            assert blocker_body["ok"] is True
            fake_add_task.assert_called_once()
            call_args, call_kwargs = fake_add_task.call_args
            assert "Recurring blocker" in call_args[0] or "sqlite" in call_args[0].lower()
            assert call_kwargs.get("priority") == "P1"
