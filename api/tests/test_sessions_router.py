"""Tests for GET /api/sessions/coordination."""

import asyncio
import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, AsyncMock

import pytest


@pytest.fixture(autouse=True)
def _reset_coord_cache(monkeypatch):
    """Reset the module-level coordination snapshot cache and inject a no-op
    external session discoverer between tests so unit tests never spawn
    `claude agents --json` or leak cached snapshots across tests.
    """
    import routers.sessions as _sm
    _sm.reset_session_caches()
    _sm._coord_refresh_lock = asyncio.Lock()
    monkeypatch.setattr(
        _sm,
        "discover_external_runtime_sessions",
        AsyncMock(return_value=[]),
    )
    yield
    _sm.reset_session_caches()


def _make_event(ts_iso, tool="shell", kind="tool_call", seq=1):
    return {
        "seq": seq,
        "ts": ts_iso,
        "type": "event",
        "kind": kind,
        "data": {"tool": tool, "success": True, "summary": "exit:0"},
    }


def _write_session(sessions_dir, session_name, ts_iso):
    d = sessions_dir / session_name
    d.mkdir(parents=True, exist_ok=True)
    (d / "events.jsonl").write_text(json.dumps(_make_event(ts_iso)) + "\n")


@pytest.mark.asyncio
async def test_coordination_returns_expected_shape(client, tmp_path):
    """Response must include sessions, locks, and events keys."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "agent-test-abc", recent)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    assert resp.status_code == 200
    data = resp.json()
    assert "sessions" in data
    assert "locks" in data
    assert "events" in data
    assert isinstance(data["sessions"], list)
    assert isinstance(data["locks"], list)
    assert isinstance(data["events"], list)


@pytest.mark.asyncio
async def test_coordination_session_has_required_fields(client, tmp_path):
    """Each session entry must have id, name, type, last_active_at, status."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "claude-code-xyz789", recent)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    assert len(data["sessions"]) >= 1
    session = next((s for s in data["sessions"] if s["id"] == "claude-code-xyz789"), None)
    assert session is not None, f"'claude-code-xyz789' not in sessions: {data['sessions']}"
    assert session["id"] == "claude-code-xyz789"
    assert session["type"] == "claude-code"
    assert session["status"] == "active"
    assert "last_active_at" in session
    assert "name" in session


@pytest.mark.asyncio
async def test_coordination_no_sessions(client, tmp_path):
    """When no sessions directory exists, sessions list is empty."""
    sessions_dir = tmp_path / "no-sessions"

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    assert resp.status_code == 200
    data = resp.json()
    assert data["sessions"] == []
    assert data["locks"] == []
    assert data["events"] == []


@pytest.mark.asyncio
async def test_coordination_events_from_nudge_history(client, tmp_path):
    """Nudges in nudge_history appear in the events list."""
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    ts = now.isoformat()

    fake_nudges = {
        "agent-worker-1": [
            {
                "message": "please fix the tests",
                "timestamp": ts,
                "kind": "user_message",
            }
        ]
    }

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", fake_nudges):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    assert len(data["events"]) == 1
    ev = data["events"][0]
    assert ev["to_session"] == "agent-worker-1"
    assert ev["message"] == "please fix the tests"
    assert ev["kind"] == "user_message"
    assert ev["from_session"] == "user"


@pytest.mark.asyncio
async def test_coordination_events_capped_at_20(client, tmp_path):
    """events list never exceeds 20 items."""
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)

    nudges_by_agent: dict = {}
    for i in range(30):
        ts = (now - timedelta(seconds=i)).isoformat()
        nudges_by_agent[f"agent-{i}"] = [
            {"message": f"msg {i}", "timestamp": ts, "kind": "user_message"}
        ]

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", nudges_by_agent):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    assert len(data["events"]) == 20


@pytest.mark.asyncio
async def test_coordination_session_has_enriched_fields(client, tmp_path):
    """Each session row must carry label, activity, recent_files, and stuck."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "claude-code-xyz", recent)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    assert len(data["sessions"]) >= 1
    s = next((x for x in data["sessions"] if x["id"] == "claude-code-xyz"), None)
    assert s is not None
    assert "label" in s
    assert "activity" in s
    assert "recent_files" in s
    assert "stuck" in s
    assert isinstance(s["recent_files"], list)
    assert isinstance(s["stuck"], bool)


@pytest.mark.asyncio
async def test_coordination_stuck_flag_set_for_recently_quiet_session(client, tmp_path):
    """A session quiet for 2-9 min (between thresholds) gets stuck=True."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    quiet_ts = (now - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "agent-quiet-abc", quiet_ts)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    s = next((x for x in data["sessions"] if x["id"] == "agent-quiet-abc"), None)
    assert s is not None
    assert s["stuck"] is True


@pytest.mark.asyncio
async def test_coordination_stuck_flag_not_set_for_active_session(client, tmp_path):
    """A session active in the last 90 seconds is NOT stuck."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "agent-active-xyz", recent)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    s = next((x for x in data["sessions"] if x["id"] == "agent-active-xyz"), None)
    assert s is not None
    assert s["stuck"] is False


@pytest.mark.asyncio
async def test_coordination_stuck_flag_not_set_for_old_idle_session(client, tmp_path):
    """A session idle for >10 min is not stuck (just idle, not mid-work)."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "agent-old-xyz", old_ts)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    s = next((x for x in data["sessions"] if x["id"] == "agent-old-xyz"), None)
    assert s is not None
    assert s["stuck"] is False


@pytest.mark.asyncio
async def test_coordination_activity_from_session_events(client, tmp_path):
    """Activity field reflects the most recent tool call in the session events."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    d = sessions_dir / "agent-worker-1"
    d.mkdir(parents=True)
    import json as _json
    events = [
        {"seq": 1, "ts": recent, "type": "event", "kind": "tool_call",
         "data": {"tool": "bash", "input": "pytest api/tests/ -x", "summary": "exit:0", "success": True}},
    ]
    (d / "events.jsonl").write_text("\n".join(_json.dumps(e) for e in events) + "\n")

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    s = next((x for x in data["sessions"] if x["id"] == "agent-worker-1"), None)
    assert s is not None
    assert s["activity"] != ""


@pytest.mark.asyncio
async def test_coordination_recent_files_from_write_events(client, tmp_path):
    """recent_files lists paths from fs_ops/write tool calls in session events."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    d = sessions_dir / "agent-writer-1"
    d.mkdir(parents=True)
    import json as _json
    events = [
        {"seq": 1, "ts": recent, "type": "event", "kind": "tool_call",
         "data": {"tool": "fs_ops", "input": '{"path": "app/src/pages/Sessions.tsx", "new_str": "..."}',
                  "summary": "ok", "success": True}},
        {"seq": 2, "ts": recent, "type": "event", "kind": "tool_call",
         "data": {"tool": "fs_ops", "input": '{"path": "api/routers/sessions.py", "old_str": "x", "new_str": "y"}',
                  "summary": "ok", "success": True}},
    ]
    (d / "events.jsonl").write_text("\n".join(_json.dumps(e) for e in events) + "\n")

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    s = next((x for x in data["sessions"] if x["id"] == "agent-writer-1"), None)
    assert s is not None
    assert len(s["recent_files"]) >= 1
    assert any("Sessions.tsx" in f or "sessions.py" in f for f in s["recent_files"])


@pytest.mark.asyncio
async def test_coordination_label_uses_agent_task(client, tmp_path):
    """label uses agent task description when registered."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "agent-foo-bar123", recent)

    fake_meta = {
        "agent-foo-bar123": {
            "status": "running",
            "task": "build the phase B feature",
            "spawned_at": recent,
            "last_heartbeat_at": recent,
        }
    }

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("routers.agents.agent_metadata", fake_meta):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    s = next((x for x in data["sessions"] if x["id"] == "agent-foo-bar123"), None)
    assert s is not None
    assert s["label"] == "build the phase B feature"


@pytest.mark.asyncio
async def test_coordination_has_conflicts_field(client, tmp_path):
    """Coordination snapshot always includes a 'conflicts' key (even when empty)."""
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    assert resp.status_code == 200
    data = resp.json()
    assert "conflicts" in data
    assert isinstance(data["conflicts"], list)


@pytest.mark.asyncio
async def test_coordination_detects_cross_session_conflict(client, tmp_path):
    """When two sessions write the same file, conflicts list is non-empty."""
    import json as _json
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    ts = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    for sid in ("session-a", "session-b"):
        d = sessions_dir / sid
        d.mkdir(parents=True, exist_ok=True)
        event = {
            "seq": 1, "ts": ts, "type": "event", "kind": "tool_call",
            "data": {
                "tool": "fs_ops",
                "input": _json.dumps({"path": "src/app.py", "new_str": "x"}),
                "success": True,
                "summary": "ok",
            },
        }
        (d / "events.jsonl").write_text(_json.dumps(event) + "\n")

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    assert len(data["conflicts"]) == 1
    c = data["conflicts"][0]
    assert c["path"] == "src/app.py"
    assert set(c["session_ids"]) == {"session-a", "session-b"}
    assert "session-a" in c["last_write_times"]
    assert "session-b" in c["last_write_times"]


@pytest.mark.asyncio
async def test_coordination_locks_from_ostk(client, tmp_path):
    """Lock data from ostk.list_locks is passed through."""
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)

    fake_lock = {
        "name": "agent-builder",
        "holder": "agent-builder-abc",
        "created_at": "2026-04-27T12:00:00Z",
        "paths": ["app/src/pages/Sessions.tsx"],
    }

    mock_list_locks = AsyncMock(return_value=[fake_lock])

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("services.ostk.ostk.list_locks", mock_list_locks):  # patch singleton attr (robust if an earlier test leaked the ostk singleton as a mock)
        resp = await client.get("/api/sessions/coordination")

    data = resp.json()
    assert len(data["locks"]) == 1
    lk = data["locks"][0]
    assert lk["lock_name"] == "agent-builder"
    assert lk["held_by_session"] == "agent-builder-abc"
    assert lk["paths"] == ["app/src/pages/Sessions.tsx"]


# ---------------------------------------------------------------------------
# GET /api/sessions/digest endpoint tests (phase D)
# ---------------------------------------------------------------------------

def _make_today_ts():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_digest_session(sessions_dir, session_name, n_events=3):
    """Write a session with n_events from today."""
    ts = _make_today_ts()
    events = [
        json.dumps({"seq": i, "ts": ts, "kind": "tool_call", "data": {"tool": "shell"}})
        for i in range(n_events)
    ]
    d = sessions_dir / session_name
    d.mkdir(parents=True, exist_ok=True)
    (d / "events.jsonl").write_text("\n".join(events) + "\n")


@pytest.mark.asyncio
async def test_digest_endpoint_shape(client, tmp_path):
    """GET /api/sessions/digest returns the expected top-level keys."""
    import routers.sessions as _sm
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    _write_digest_session(sessions_dir, "agent-d-test")

    _sm._digest_cache = None
    _sm._digest_cache_ts = 0.0
    _sm._digest_refresh_lock = asyncio.Lock()

    from unittest.mock import AsyncMock, patch
    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.sessions._get_closed_tasks_today", new_callable=AsyncMock, return_value=[]):
        resp = await client.get("/api/sessions/digest")

    assert resp.status_code == 200
    data = resp.json()
    assert "sessions" in data
    assert "closed_tasks_today" in data
    assert "generated_at" in data


@pytest.mark.asyncio
async def test_digest_endpoint_session_fields(client, tmp_path):
    """Each session in digest has activity_count, files_touched, label, recent_activity."""
    import routers.sessions as _sm
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    _write_digest_session(sessions_dir, "agent-fields-test", n_events=4)

    _sm._digest_cache = None
    _sm._digest_cache_ts = 0.0
    _sm._digest_refresh_lock = asyncio.Lock()

    from unittest.mock import AsyncMock, patch
    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.sessions._get_closed_tasks_today", new_callable=AsyncMock, return_value=[]):
        resp = await client.get("/api/sessions/digest")

    data = resp.json()
    assert len(data["sessions"]) == 1
    s = data["sessions"][0]
    assert s["session_id"] == "agent-fields-test"
    assert "activity_count" in s
    assert "files_touched" in s
    assert "label" in s
    assert "recent_activity" in s
    assert s["activity_count"] == 4


# ---------------------------------------------------------------------------
# GET /api/sessions ground-truth runtime merge & deduplication tests (->3121)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_sessions_isolated_when_sessions_dir_patched(client, tmp_path):
    """When SESSIONS_DIR is patched without include_external=true, host runtime discovery is skipped."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "claude-code-local-1", recent)
    _write_session(sessions_dir, "gemini-worker-2", recent)
    _write_session(sessions_dir, "ostk-seat-3", recent)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}):
        resp = await client.get("/api/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert "sessions" in data
    assert "conflicts" in data
    assert len(data["sessions"]) == 3

    by_id = {s["id"]: s for s in data["sessions"]}
    assert by_id["claude-code-local-1"]["runtime"] == "claude"
    assert by_id["gemini-worker-2"]["runtime"] == "gemini"
    assert by_id["ostk-seat-3"]["runtime"] == "ostk"
    assert all(s.get("external") is False for s in data["sessions"])


@pytest.mark.asyncio
async def test_get_sessions_merges_external_claude_and_gemini_when_include_external_true(client, tmp_path):
    """GET /api/sessions?include_external=true merges external Claude & Gemini runtime sessions."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "ostk-supervised-1", recent)

    fake_external = [
        {
            "id": "ext-claude-interactive",
            "session_id": "ext-claude-interactive",
            "name": "torios-17",
            "label": "torios-17",
            "status": "idle",
            "last_event_at": recent,
            "age_seconds": 20,
            "activity": "",
            "recent_files": [],
            "runtime": "claude",
            "kind": "interactive",
            "pid": 14165,
            "cwd": "/Users/torimeyer/claude/torios",
            "external": True,
        },
        {
            "id": "ext-claude-bg",
            "session_id": "ext-claude-bg",
            "name": "claude-bg-daemon",
            "label": "claude-bg-daemon",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 10,
            "activity": "Background task",
            "recent_files": [],
            "runtime": "claude",
            "kind": "background",
            "pid": 24100,
            "cwd": "/Users/torimeyer/claude/torios",
            "external": True,
        },
        {
            "id": "ext-gemini-cli",
            "session_id": "ext-gemini-cli",
            "name": "ext-gemini-cli",
            "label": "ext-gemini-cli",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 15,
            "activity": "Auditing routes",
            "recent_files": [],
            "runtime": "gemini",
            "kind": "interactive",
            "pid": None,
            "cwd": "/Users/torimeyer/work/youros-core",
            "project_slug": "youros-core",
            "external": True,
        },
    ]

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("routers.sessions.discover_external_runtime_sessions", new=AsyncMock(return_value=fake_external)):
        resp = await client.get("/api/sessions?include_external=true")

    assert resp.status_code == 200
    data = resp.json()
    by_id = {s["id"]: s for s in data["sessions"]}
    assert set(by_id.keys()) == {
        "ostk-supervised-1",
        "ext-claude-interactive",
        "ext-claude-bg",
        "ext-gemini-cli",
    }
    assert by_id["ext-claude-interactive"]["external"] is True
    assert by_id["ext-claude-interactive"]["kind"] == "interactive"
    assert by_id["ext-claude-interactive"]["pid"] == 14165
    assert by_id["ext-claude-bg"]["kind"] == "background"
    assert by_id["ext-claude-bg"]["external"] is True
    assert by_id["ext-gemini-cli"]["runtime"] == "gemini"
    assert by_id["ext-gemini-cli"]["external"] is True


@pytest.mark.asyncio
async def test_get_sessions_deduplicates_and_enriches_matching_ostk_sessions(client, tmp_path):
    """Matching id, pid (claude-code-p<pid>), or name enriches existing .ostk row instead of duplicating."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=25)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1. Matches by PID suffix (-p14165)
    _write_session(sessions_dir, "claude-code-p14165", recent)
    # 2. Matches by exact session ID
    _write_session(sessions_dir, "shared-uuid-1234", recent)
    # 3. Matches by session name
    _write_session(sessions_dir, "named-worker-7", recent)

    fake_external = [
        {
            "id": "6b60ca12-6edc-46a2-9529-1edf91b1a73b",
            "session_id": "6b60ca12-6edc-46a2-9529-1edf91b1a73b",
            "name": "torios-17",
            "status": "idle",
            "last_event_at": recent,
            "age_seconds": 25,
            "activity": "",
            "recent_files": [],
            "runtime": "claude",
            "kind": "interactive",
            "pid": 14165,
            "cwd": "/Users/torimeyer/claude/torios",
            "external": True,
        },
        {
            "id": "shared-uuid-1234",
            "session_id": "shared-uuid-1234",
            "name": "bg-runner",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 25,
            "activity": "",
            "recent_files": [],
            "runtime": "claude",
            "kind": "background",
            "pid": 55100,
            "cwd": "/Users/torimeyer/claude/torios",
            "external": True,
        },
        {
            "id": "other-uuid-9999",
            "session_id": "other-uuid-9999",
            "name": "named-worker-7",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 25,
            "activity": "",
            "recent_files": [],
            "runtime": "gemini",
            "kind": "interactive",
            "pid": 77200,
            "cwd": "/Users/torimeyer/work/repo",
            "external": True,
        },
    ]

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("routers.sessions.discover_external_runtime_sessions", new=AsyncMock(return_value=fake_external)):
        resp = await client.get("/api/sessions?include_external=true")

    assert resp.status_code == 200
    data = resp.json()
    # Zero duplicate rows emitted: still exactly 3 sessions
    assert len(data["sessions"]) == 3
    by_id = {s["id"]: s for s in data["sessions"]}

    assert by_id["claude-code-p14165"]["pid"] == 14165
    assert by_id["claude-code-p14165"]["runtime"] == "claude"
    assert by_id["claude-code-p14165"]["kind"] == "interactive"
    assert by_id["claude-code-p14165"]["external"] is False

    assert by_id["shared-uuid-1234"]["pid"] == 55100
    assert by_id["shared-uuid-1234"]["runtime"] == "claude"
    assert by_id["shared-uuid-1234"]["kind"] == "background"
    assert by_id["shared-uuid-1234"]["external"] is False

    assert by_id["named-worker-7"]["pid"] == 77200
    assert by_id["named-worker-7"]["runtime"] == "gemini"
    assert by_id["named-worker-7"]["kind"] == "interactive"
    assert by_id["named-worker-7"]["external"] is False


@pytest.mark.asyncio
async def test_active_and_coordination_merge_external_when_patched_or_requested(client, tmp_path):
    """Patched discover_external_runtime_sessions merges into /sessions, /sessions/active, and /sessions/coordination."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "ostk-local-a", recent)

    fake_external = [
        {
            "id": "ext-gem-77",
            "session_id": "ext-gem-77",
            "name": "ext-gem-77",
            "status": "idle",
            "last_event_at": recent,
            "age_seconds": 15,
            "activity": "Reading specs",
            "recent_files": [],
            "runtime": "gemini",
            "kind": "interactive",
            "pid": None,
            "cwd": "/Users/torimeyer/claude/torios",
            "external": True,
        }
    ]

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("routers.sessions.discover_external_runtime_sessions", new=AsyncMock(return_value=fake_external)):
        # Without query param: patched discover callable still triggers merge
        s_resp = await client.get("/api/sessions")
        a_resp = await client.get("/api/sessions/active")
        c_resp = await client.get("/api/sessions/coordination?include_external=true")

    assert s_resp.status_code == 200
    assert s_resp.json()["count"] == 2
    assert s_resp.json()["external_count"] == 1

    assert a_resp.status_code == 200
    assert a_resp.json()["count"] == 2
    assert a_resp.json()["active_count"] == 1
    assert a_resp.json()["idle_count"] == 1

    assert c_resp.status_code == 200
    coord_ids = {row["id"] for row in c_resp.json()["sessions"]}
    assert coord_ids == {"ostk-local-a", "ext-gem-77"}


# ---------------------------------------------------------------------------
# Item 3 (->3121 / ->3145): sessions cache sharing, Claude worktree encoding,
# and active Gemini helper deduplication
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_sessions_and_active_share_coordination_snapshot_cache(client, tmp_path):
    """GET /api/sessions and GET /api/sessions/active reuse _coordination_snapshot() within TTL."""
    import routers.sessions as sessions_mod

    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "claude-code-cached-1", recent)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("services.ostk.ostk.list_locks", new=AsyncMock(return_value=[])), \
         patch(
             "routers.sessions._gather_sessions_and_events_sync",
             wraps=sessions_mod._gather_sessions_and_events_sync,
         ) as gather_spy:
        r_sessions = await client.get("/api/sessions")
        r_active = await client.get("/api/sessions/active")
        r_coord = await client.get("/api/sessions/coordination")

    assert r_sessions.status_code == 200
    assert r_active.status_code == 200
    assert r_coord.status_code == 200

    # All three endpoints hit the shared coordination snapshot cache (single disk gather).
    assert gather_spy.call_count == 1, (
        f"Expected 1 gather shared across /sessions, /sessions/active, and /sessions/coordination; "
        f"got {gather_spy.call_count}"
    )

    s_data = r_sessions.json()
    assert s_data["count"] == 1
    assert s_data["active_count"] == 1
    assert s_data["external_count"] == 0
    assert "conflicts" in s_data

    a_data = r_active.json()
    assert a_data["count"] == 1
    assert a_data["active_count"] == 1
    assert a_data["sessions"][0]["session_id"] == "claude-code-cached-1"
    assert len(a_data["sessions"][0]["recent_events"]) == 1


@pytest.mark.asyncio
async def test_coord_cache_keyed_on_sessions_dir_and_external_discovery_flag(client, tmp_path):
    """Swapping SESSIONS_DIR or toggling external discovery misses the cache without manual reset."""
    import routers.sessions as sessions_mod

    dir_a = tmp_path / "sessions_a"
    dir_b = tmp_path / "sessions_b"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(dir_a, "seat-alpha", recent)
    _write_session(dir_b, "seat-beta", recent)

    fake_external = [
        {
            "id": "ext-claude-live",
            "session_id": "ext-claude-live",
            "name": "ext-claude-live",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 15,
            "activity": "",
            "recent_files": [],
            "runtime": "claude",
            "kind": "interactive",
            "pid": 42424,
            "cwd": "/Users/torimeyer/claude/torios",
            "external": True,
        }
    ]

    with patch("routers.agents.nudge_history", {}), \
         patch("services.ostk.ostk.list_locks", new=AsyncMock(return_value=[])):
        with patch("routers.sessions.SESSIONS_DIR", dir_a):
            resp_a = await client.get("/api/sessions/coordination")
        assert [s["session_id"] for s in resp_a.json()["sessions"]] == ["seat-alpha"]

        # Without clearing _coord_cache, switching SESSIONS_DIR must miss cache.
        with patch("routers.sessions.SESSIONS_DIR", dir_b):
            resp_b_coord = await client.get("/api/sessions/coordination")
            resp_b = await client.get("/api/sessions")
        assert [s["session_id"] for s in resp_b_coord.json()["sessions"]] == ["seat-beta"]
        assert [s["session_id"] for s in resp_b.json()["sessions"]] == ["seat-beta"]

        # Without clearing _coord_cache, enabling external discovery on dir_b must miss cache.
        with patch("routers.sessions.SESSIONS_DIR", dir_b), \
             patch("routers.sessions.discover_external_runtime_sessions", new=AsyncMock(return_value=fake_external)):
            resp_b_ext = await client.get("/api/sessions/active")
        assert {s["session_id"] for s in resp_b_ext.json()["sessions"]} == {"seat-beta", "ext-claude-live"}

        # reset_session_caches() clears the keyed cache so a fresh scan runs on the same key.
        sessions_mod.reset_session_caches()
        _write_session(dir_b, "seat-gamma", recent)
        with patch("routers.sessions.SESSIONS_DIR", dir_b):
            resp_b_after_reset = await client.get("/api/sessions")
        assert {s["session_id"] for s in resp_b_after_reset.json()["sessions"]} == {"seat-beta", "seat-gamma"}


def test_claude_code_transcript_sessions_encodes_dots_for_worktree_paths(tmp_path):
    """_claude_code_transcript_sessions sanitizes non-alnum chars (including '.') like Claude Code."""
    import os
    from pathlib import Path
    import routers.sessions as sessions_mod

    fake_home = tmp_path / "home"
    worktree_root = Path("/Users/torimeyer/claude/torios/.claude/worktrees/agent-v4.1-fix")
    # Claude Code replaces '/', '.', etc. with '-' -> '--claude-worktrees-agent-v4-1-fix'
    sanitized_dir = (
        fake_home
        / ".claude"
        / "projects"
        / "-Users-torimeyer-claude-torios--claude-worktrees-agent-v4-1-fix"
    )
    sanitized_dir.mkdir(parents=True)
    transcript = sanitized_dir / "abcdef1234567890.jsonl"
    transcript.write_text('{"type":"event"}\n', encoding="utf-8")
    recent_mtime = (datetime.now(timezone.utc) - timedelta(seconds=30)).timestamp()
    os.utime(transcript, (recent_mtime, recent_mtime))

    # Bypass conftest's autouse mock on routers.sessions._claude_code_transcript_sessions
    real_fn = getattr(
        sessions_mod,
        "_ORIG_CLAUDE_CODE_TRANSCRIPT_SESSIONS",
        sessions_mod._claude_code_transcript_sessions,
    )
    with patch("pathlib.Path.home", return_value=fake_home), \
         patch("routers.sessions.get_effective_root", return_value=worktree_root):
        found = real_fn()

    assert len(found) == 1
    assert found[0]["session_id"] == "claude-code-abcdef1234"
    assert found[0]["status"] == "active"


@pytest.mark.asyncio
async def test_merge_external_sessions_suppresses_duplicate_active_gemini_agent_by_cwd(client, tmp_path):
    """External Gemini entry matching a running agent_metadata Gemini helper's cwd does not duplicate."""
    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent_z = (now - timedelta(seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = (now - timedelta(seconds=20)).isoformat()
    _write_session(sessions_dir, "gemini-helper-1", recent_z)

    fake_meta = {
        "gemini-helper-1": {
            "status": "running",
            "runtime": "gemini",
            "repo_path": "/Users/torimeyer/claude/torios",
            "worktree_path": None,
            "spawned_at": recent,
            "last_heartbeat_at": recent,
            "task": "Review PR",
        }
    }

    fake_external = [
        {
            "id": "gem-dup-uuid-111",
            "session_id": "gem-dup-uuid-111",
            "name": "gem-dup-uuid-111",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 20,
            "activity": "Reading files",
            "recent_files": [],
            "runtime": "gemini",
            "kind": "interactive",
            "pid": None,
            "cwd": "/Users/torimeyer/claude/torios",
            "project_slug": "torios",
            "external": True,
        },
        {
            "id": "gem-human-cli-222",
            "session_id": "gem-human-cli-222",
            "name": "gem-human-cli-222",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 10,
            "activity": "Interactive chat",
            "recent_files": [],
            "runtime": "gemini",
            "kind": "interactive",
            "pid": None,
            "cwd": "/Users/torimeyer/claude/pepper-runway",
            "project_slug": "pepper-runway",
            "external": True,
        },
    ]

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("routers.agents.agent_metadata", fake_meta), \
         patch("services.ostk.ostk.list_locks", new=AsyncMock(return_value=[])), \
         patch("routers.sessions.discover_external_runtime_sessions", new=AsyncMock(return_value=fake_external)):
        resp = await client.get("/api/sessions?include_external=true")

    assert resp.status_code == 200
    data = resp.json()
    ids = {s["id"] for s in data["sessions"]}
    assert "gemini-helper-1" in ids
    assert "gem-human-cli-222" in ids
    assert "gem-dup-uuid-111" not in ids
    by_id = {s["id"]: s for s in data["sessions"]}
    assert by_id["gemini-helper-1"]["external"] is False
    assert by_id["gem-human-cli-222"]["external"] is True


@pytest.mark.asyncio
async def test_build_coordination_data_accepts_injected_discover_fn_without_test_checks(tmp_path):
    """_build_coordination_data and _coordination_snapshot use injected discover_fn directly."""
    import routers.sessions as sessions_mod

    # Production code must not contain mock-detection helpers.
    assert not hasattr(sessions_mod, "_should_discover_external")
    assert not hasattr(sessions_mod, "_ORIG_GET_SESSIONS")

    sessions_dir = tmp_path / "sessions"
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_session(sessions_dir, "local-seat-1", recent)

    injected_external = [
        {
            "id": "injected-ext-1",
            "session_id": "injected-ext-1",
            "name": "injected-ext-1",
            "status": "active",
            "last_event_at": recent,
            "age_seconds": 10,
            "activity": "Injected",
            "recent_files": [],
            "runtime": "claude",
            "kind": "interactive",
            "pid": 12345,
            "cwd": str(tmp_path),
            "external": True,
        }
    ]
    discover_mock = AsyncMock(return_value=injected_external)

    with patch("routers.sessions.SESSIONS_DIR", sessions_dir), \
         patch("routers.agents.nudge_history", {}), \
         patch("services.ostk.ostk.list_locks", new=AsyncMock(return_value=[])):
        data = await sessions_mod._build_coordination_data(discover_fn=discover_mock)
        assert discover_mock.await_count == 1
        assert {s["id"] for s in data["sessions"]} == {"local-seat-1", "injected-ext-1"}

        # Passing include_external=False skips calling discover_fn.
        data_no_ext = await sessions_mod._build_coordination_data(
            include_external=False, discover_fn=discover_mock
        )
        assert discover_mock.await_count == 1
        assert {s["id"] for s in data_no_ext["sessions"]} == {"local-seat-1"}

        # _coordination_snapshot also accepts discover_fn directly.
        snap = await sessions_mod._coordination_snapshot(discover_fn=discover_mock)
        assert discover_mock.await_count == 2
        assert {s["id"] for s in snap["sessions"]} == {"local-seat-1", "injected-ext-1"}



