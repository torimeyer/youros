"""TDD tests for Daily Wrap-Up generation, wrap-up routes, and scheduled briefings.

Covers:
- generate_wrapup() aggregation of closed tasks, carry-over P0/P1 tasks,
  today's agent runs, tomorrow's first calendar event, and remaining reminders
- Graceful degradation when calendar, ostk, reminders, or agents fail
- GET /api/briefing/wrapup (with short cache and ?force=true bypass)
- POST /api/briefing/wrapup/dismiss round-trip persistence for today
- check_and_fire_scheduled_briefings() time-of-day gating, same-day idempotency,
  disabled settings, custom times, and next-day re-firing
- start_briefing_scheduler() skipping under pytest and YOUROS_STANDBY=1
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest


# ---------------------------------------------------------------------------
# generate_wrapup() aggregation & degradation tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_wrapup_aggregates_all_sources(tmp_path, monkeypatch):
    """generate_wrapup aggregates tasks, agent runs, tomorrow's first event,
    and remaining reminders into a clean plain-English payload.
    """
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    import services.briefing as bf
    import services.ostk as ostk_module
    import routers.agents as agents_router

    now_local = datetime.now().astimezone()
    today_str = now_local.strftime("%Y-%m-%d")
    yesterday_str = (now_local - timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow_dt = now_local + timedelta(days=1)
    tomorrow_str = tomorrow_dt.strftime("%Y-%m-%d")
    now_utc = datetime.now(timezone.utc)

    # 2 valid closed today, 1 closed yesterday, 1 closed throwaway today
    # 10 open/in_progress P0/P1 (should cap at 8, P0 before P1), 1 open P2
    tasks = [
        {
            "id": "t-closed-1",
            "title": "Finish quarterly budget",
            "priority": "P1",
            "status": "closed",
            "closed_at": f"{today_str}T11:00:00",
        },
        {
            "id": "t-closed-2",
            "title": "Send launch notes",
            "priority": "P0",
            "status": "closed",
            "closed_at": f"{today_str}T14:30:00",
        },
        {
            "id": "t-closed-yest",
            "title": "Yesterday task",
            "priority": "P1",
            "status": "closed",
            "closed_at": f"{yesterday_str}T16:00:00",
        },
        {
            "id": "t-closed-throwaway",
            "title": "DIAGNOSE_TEST scratch item",
            "priority": "P1",
            "status": "closed",
            "closed_at": f"{today_str}T12:00:00",
        },
        {
            "id": "t-open-p2",
            "title": "Low priority cleanup",
            "priority": "P2",
            "status": "open",
            "created_at": "2026-04-01T10:00:00+00:00",
        },
    ]
    # Add 2 P0 and 8 P1 active tasks (10 total -> cap at 8)
    for i in range(2):
        tasks.append({
            "id": f"t-p0-{i}",
            "title": f"Critical item {i}",
            "priority": "P0",
            "status": "in_progress" if i == 0 else "open",
            "created_at": f"2026-04-0{i + 1}T09:00:00+00:00",
        })
    for i in range(8):
        tasks.append({
            "id": f"t-p1-{i}",
            "title": f"High item {i}",
            "priority": "P1",
            "status": "open",
            "created_at": f"2026-04-1{i}T09:00:00+00:00",
        })

    # Agent metadata: 1 completed today, 1 failed today, 1 completed yesterday, 1 running
    today_run_ts = now_local.replace(hour=max(now_local.hour, 1), minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    yesterday_run_ts = (now_local - timedelta(days=1)).astimezone(timezone.utc).isoformat()
    fake_agent_metadata = {
        "research-agent": {
            "status": "completed",
            "summary": "Compiled vendor shortlist",
            "completed_at": today_run_ts,
            "output_path": "/tmp/out.md",
        },
        "broken-agent": {
            "status": "failed",
            "summary": "Timed out fetching feed",
            "completed_at": today_run_ts,
            "output_path": None,
        },
        "old-agent": {
            "status": "completed",
            "summary": "Old work",
            "completed_at": yesterday_run_ts,
            "output_path": None,
        },
        "active-agent": {
            "status": "running",
            "summary": "Still working",
            "completed_at": None,
            "output_path": None,
        },
    }

    # Calendar events across today + tomorrow (out of order to test picking earliest tomorrow)
    tomorrow_late = tomorrow_dt.replace(hour=14, minute=0, second=0, microsecond=0).isoformat()
    tomorrow_early = tomorrow_dt.replace(hour=9, minute=30, second=0, microsecond=0).isoformat()
    today_event = now_local.replace(hour=10, minute=0, second=0, microsecond=0).isoformat()
    fake_events = [
        {"id": "e-today", "summary": "Today Standup", "start": {"dateTime": today_event}},
        {"id": "e-tom-2", "summary": "Design Review", "start": {"dateTime": tomorrow_late}, "htmlLink": "https://cal/2"},
        {"id": "e-tom-1", "summary": "Morning Sync", "start": {"dateTime": tomorrow_early}, "htmlLink": "https://cal/1"},
    ]

    # Reminders: 1 remaining today (20 min from now, clamped to same day), 1 past, 1 tomorrow
    end_of_today_local = now_local.replace(hour=23, minute=59, second=0, microsecond=0)
    later_today_utc = min(
        now_utc + timedelta(minutes=20),
        end_of_today_local.astimezone(timezone.utc),
    )
    past_today_utc = now_utc - timedelta(hours=1)
    tomorrow_rem_utc = (now_local + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    fake_reminders = [
        {"id": "r1", "text": "Submit expense report", "fire_at_utc": later_today_utc.isoformat(), "status": "scheduled"},
        {"id": "r2", "text": "Already passed", "fire_at_utc": past_today_utc.isoformat(), "status": "scheduled"},
        {"id": "r3", "text": "Tomorrow reminder", "fire_at_utc": tomorrow_rem_utc.isoformat(), "status": "scheduled"},
    ]

    mock_get_upcoming = AsyncMock(return_value=fake_events)

    with (
        patch.object(ostk_module.ostk, "list_tasks", new=AsyncMock(return_value=tasks)),
        patch.object(agents_router, "agent_metadata", fake_agent_metadata),
        patch("services.google_auth.is_authenticated", return_value=True),
        patch("services.calendar.get_upcoming_events", new=mock_get_upcoming),
        patch("services.reminders.list_upcoming", return_value=fake_reminders),
    ):
        wrapup = await bf.generate_wrapup()

    mock_get_upcoming.assert_awaited_once_with(days=2)

    assert wrapup["date"] == today_str
    assert wrapup["dismissed"] is False
    assert isinstance(wrapup["generated_at"], str) and "T" in wrapup["generated_at"]

    # closed_today: exact 2 valid closed tasks with id, title, priority
    closed_ids = {t["id"] for t in wrapup["closed_today"]}
    assert closed_ids == {"t-closed-1", "t-closed-2"}
    for item in wrapup["closed_today"]:
        assert set(item.keys()) >= {"id", "title", "priority"}

    # carry_over_tasks: capped at 8, P0 first, excludes P2
    assert len(wrapup["carry_over_tasks"]) == 8
    assert wrapup["carry_over_tasks"][0]["priority"] == "P0"
    assert wrapup["carry_over_tasks"][1]["priority"] == "P0"
    assert all(t["priority"] in ("P0", "P1") for t in wrapup["carry_over_tasks"])

    # agent_runs_today: completed user-spawned background agents from today only (excludes failed)
    agent_names = {a["name"] for a in wrapup["agent_runs_today"]}
    assert agent_names == {"research-agent"}
    assert "commits_today" in wrapup and isinstance(wrapup["commits_today"], list)

    # tomorrow_first_event: picks earliest tomorrow event
    assert wrapup["tomorrow_first_event"] is not None
    assert wrapup["tomorrow_first_event"]["title"] == "Morning Sync"

    # reminders_remaining: includes today's future reminder (if not at 23:59 edge), excludes past and tomorrow
    rem_ids = {r["id"] for r in wrapup["reminders_remaining"]}
    assert "r2" not in rem_ids
    assert "r3" not in rem_ids
    if later_today_utc > now_utc:
        assert "r1" in rem_ids

    # summary: concise plain English, no em-dashes
    assert isinstance(wrapup["summary"], str) and len(wrapup["summary"]) > 0
    assert "\u2014" not in wrapup["summary"]
    assert "2 tasks wrapped up today" in wrapup["summary"]
    assert "8 high-priority items carrying over" in wrapup["summary"]


@pytest.mark.asyncio
async def test_generate_wrapup_degrades_gracefully_on_failures(tmp_path, monkeypatch):
    """When ostk, calendar, reminders, and agents all fail, generate_wrapup
    still returns a valid payload with empty collections and None event.
    """
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    import services.briefing as bf
    import services.ostk as ostk_module
    from services.ostk import OstkError

    with (
        patch.object(ostk_module.ostk, "list_tasks", new=AsyncMock(side_effect=OstkError("ostk offline"))),
        patch("services.google_auth.is_authenticated", return_value=True),
        patch("services.calendar.get_upcoming_events", new=AsyncMock(side_effect=RuntimeError("calendar boom"))),
        patch("services.reminders.list_upcoming", side_effect=RuntimeError("reminders boom")),
        patch("routers.since_you_last_looked._get_completed_agents", side_effect=RuntimeError("agents boom")),
    ):
        wrapup = await bf.generate_wrapup()

    assert wrapup["closed_today"] == []
    assert wrapup["carry_over_tasks"] == []
    assert wrapup["agent_runs_today"] == []
    assert wrapup["tomorrow_first_event"] is None
    assert wrapup["reminders_remaining"] == []
    assert wrapup["dismissed"] is False
    assert isinstance(wrapup["summary"], str) and wrapup["summary"]
    assert "\u2014" not in wrapup["summary"]
    assert isinstance(wrapup["generated_at"], str)
    assert isinstance(wrapup["date"], str)


# ---------------------------------------------------------------------------
# Router endpoint tests: GET /api/briefing/wrapup & POST /api/briefing/wrapup/dismiss
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wrapup_endpoints_round_trip_and_force_refresh(client, tmp_path, monkeypatch):
    """GET /api/briefing/wrapup caches briefly, ?force=true bypasses cache,
    and POST /api/briefing/wrapup/dismiss persists dismissed=True for today.
    """
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    import services.briefing as bf
    import services.ostk as ostk_module

    today_str = datetime.now().strftime("%Y-%m-%d")

    list_tasks_mock = AsyncMock(return_value=[
        {
            "id": "w1",
            "title": "Close sprint retro",
            "priority": "P1",
            "status": "closed",
            "closed_at": f"{today_str}T15:00:00",
        }
    ])

    with (
        patch.object(ostk_module.ostk, "list_tasks", new=list_tasks_mock),
        patch("services.google_auth.is_authenticated", return_value=False),
        patch("services.reminders.list_upcoming", return_value=[]),
        patch("routers.since_you_last_looked._get_completed_agents", return_value=[]),
    ):
        # 1. Cold GET generates fresh wrap-up
        resp1 = await client.get("/api/briefing/wrapup")
        assert resp1.status_code == 200
        body1 = resp1.json()
        assert body1["date"] == today_str
        assert body1["dismissed"] is False
        assert len(body1["closed_today"]) == 1
        assert list_tasks_mock.await_count == 1

        # 2. Second GET without force hits short cache
        resp2 = await client.get("/api/briefing/wrapup")
        assert resp2.status_code == 200
        assert resp2.json()["generated_at"] == body1["generated_at"]
        assert list_tasks_mock.await_count == 1

        # 3. GET with ?force=true bypasses cache
        resp3 = await client.get("/api/briefing/wrapup?force=true")
        assert resp3.status_code == 200
        assert list_tasks_mock.await_count == 2

        # 4. POST /api/briefing/wrapup/dismiss persists dismissal for today
        dismiss_resp = await client.post("/api/briefing/wrapup/dismiss")
        assert dismiss_resp.status_code == 200
        dismiss_body = dismiss_resp.json()
        assert dismiss_body == {"dismissed": True, "date": today_str}

        # Confirm persisted atomically in schedule state file
        state_file = tmp_path / "briefing_schedule_state.json"
        assert state_file.exists()
        saved = json.loads(state_file.read_text())
        assert saved.get("wrapup_dismissed_date") == today_str

        # 5. Subsequent GET reflects dismissed=True immediately
        resp4 = await client.get("/api/briefing/wrapup")
        assert resp4.status_code == 200
        assert resp4.json()["dismissed"] is True


# ---------------------------------------------------------------------------
# Time-of-day scheduler tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scheduler_fires_once_per_slot_per_day_and_repeats_next_day(tmp_path, monkeypatch):
    """check_and_fire_scheduled_briefings fires morning and evening notifications
    at most once per calendar day after configured times, and fires again next day.
    """
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    import services.briefing as bf
    from services.notifications import notifications_service

    settings_values = {
        "briefing_enabled": True,
        "briefing_wrapup_enabled": True,
        "briefing_morning_time": "08:30",
        "briefing_evening_time": "17:30",
    }

    def fake_get(key, default=None):
        return settings_values.get(key, default)

    with (
        patch.object(bf.settings_store, "get", side_effect=fake_get),
        patch.object(notifications_service, "add", wraps=notifications_service.add) as mock_add,
    ):
        # Before morning time (08:00): nothing fires
        fired_early = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 8, 0)
        )
        assert fired_early == []
        assert mock_add.call_count == 0

        # At/past morning time (08:30): morning fires once
        fired_morning = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 8, 30)
        )
        assert fired_morning == ["morning"]
        assert mock_add.call_count == 1
        call_kw = mock_add.call_args.kwargs
        assert call_kw["type"] == "briefing"
        assert call_kw["title"] == "Morning Briefing ready"
        assert "\u2014" not in call_kw["body"]

        # Second call same morning (10:15): idempotent, does not fire again
        fired_morning_again = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 10, 15)
        )
        assert fired_morning_again == []
        assert mock_add.call_count == 1

        # At/past evening time (17:45): evening fires once
        fired_evening = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 17, 45)
        )
        assert fired_evening == ["evening"]
        assert mock_add.call_count == 2
        ev_kw = mock_add.call_args.kwargs
        assert ev_kw["type"] == "briefing"
        assert ev_kw["title"] == "Daily Wrap-Up ready"
        assert "\u2014" not in ev_kw["body"]

        # Second call same evening (20:00): idempotent
        fired_evening_again = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 20, 0)
        )
        assert fired_evening_again == []
        assert mock_add.call_count == 2

        # State file records both slots for 2026-04-08
        state = json.loads((tmp_path / "briefing_schedule_state.json").read_text())
        assert state["morning_last_date"] == "2026-04-08"
        assert state["evening_last_date"] == "2026-04-08"

        # Next day morning (2026-04-09 08:45): morning fires again
        fired_next_morning = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 9, 8, 45)
        )
        assert fired_next_morning == ["morning"]
        assert mock_add.call_count == 3

        # Next day evening (2026-04-09 18:00): evening fires again
        fired_next_evening = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 9, 18, 0)
        )
        assert fired_next_evening == ["evening"]
        assert mock_add.call_count == 4

        state_next = json.loads((tmp_path / "briefing_schedule_state.json").read_text())
        assert state_next["morning_last_date"] == "2026-04-09"
        assert state_next["evening_last_date"] == "2026-04-09"


@pytest.mark.asyncio
async def test_scheduler_skips_when_disabled(tmp_path, monkeypatch):
    """When briefing_enabled or briefing_wrapup_enabled is False, the
    corresponding slot must not fire.
    """
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    import services.briefing as bf
    from services.notifications import notifications_service

    settings_values = {
        "briefing_enabled": False,
        "briefing_wrapup_enabled": False,
        "briefing_morning_time": "08:30",
        "briefing_evening_time": "17:30",
    }

    with (
        patch.object(bf.settings_store, "get", side_effect=lambda k, d=None: settings_values.get(k, d)),
        patch.object(notifications_service, "add") as mock_add,
    ):
        fired = await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 19, 0)
        )

    assert fired == []
    mock_add.assert_not_called()


@pytest.mark.asyncio
async def test_scheduler_respects_custom_times_and_independent_toggles(tmp_path, monkeypatch):
    """Custom morning/evening times and independent toggles work as expected."""
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    import services.briefing as bf
    from services.notifications import notifications_service

    settings_values = {
        "briefing_enabled": True,
        "briefing_wrapup_enabled": False,
        "briefing_morning_time": "07:15",
        "briefing_evening_time": "18:45",
    }

    with (
        patch.object(bf.settings_store, "get", side_effect=lambda k, d=None: settings_values.get(k, d)),
        patch.object(notifications_service, "add") as mock_add,
    ):
        # 07:14 is before custom 07:15
        assert await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 7, 14)
        ) == []

        # 07:15 fires morning only; evening is disabled even at 19:00
        assert await bf.check_and_fire_scheduled_briefings(
            now_local=datetime(2026, 4, 8, 19, 0)
        ) == ["morning"]
        assert mock_add.call_count == 1
        assert mock_add.call_args.kwargs["title"] == "Morning Briefing ready"


@pytest.mark.asyncio
async def test_start_briefing_scheduler_skips_under_pytest_and_standby(monkeypatch):
    """start_briefing_scheduler returns None cleanly under pytest and standby mode."""
    import services.briefing as bf

    # Under pytest, PYTEST_CURRENT_TEST is set
    task_under_pytest = await bf.start_briefing_scheduler()
    assert task_under_pytest is None

    # Under YOUROS_STANDBY=1 (even if PYTEST_CURRENT_TEST is cleared)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("YOUROS_STANDBY", "1")
    task_under_standby = await bf.start_briefing_scheduler()
    assert task_under_standby is None


# ---------------------------------------------------------------------------
# Agent filtering & commits_today tests
# ---------------------------------------------------------------------------


def test_fetch_wrapup_agent_runs_filters_chat_sessions_and_failed(monkeypatch):
    """_fetch_wrapup_agent_runs_today keeps only real completed user-spawned
    background agents and drops chat turns, interactive sessions, internal
    sources, and failed runs.
    """
    import routers.agents as agents_router
    import services.briefing as bf

    now_local = datetime.now().astimezone()
    today_run_ts = now_local.replace(
        hour=max(now_local.hour, 1), minute=0, second=0, microsecond=0
    ).astimezone(timezone.utc).isoformat()

    fake_agent_metadata = {
        "research-brief-agent": {
            "status": "completed",
            "source": "api",
            "summary": "Summarized Q2 customer notes",
            "completed_at": today_run_ts,
        },
        "failed-bg-agent": {
            "status": "failed",
            "source": "api",
            "summary": "Network timeout",
            "completed_at": today_run_ts,
        },
        "chat-default": {
            "status": "completed",
            "source": "chat",
            "summary": "Chat reply",
            "completed_at": today_run_ts,
        },
        "chat-switch-abc": {
            "status": "completed",
            "summary": "Switched thread",
            "completed_at": today_run_ts,
        },
        "chat-live-123": {
            "status": "completed",
            "summary": "Live chat turn",
            "completed_at": today_run_ts,
        },
        "chat-dbg-99": {
            "status": "completed",
            "summary": "Debug chat turn",
            "completed_at": today_run_ts,
        },
        "claude-code-a1b2c3": {
            "status": "completed",
            "summary": "Interactive session",
            "completed_at": today_run_ts,
        },
        "gemini-cli-mcp-client-1234": {
            "status": "completed",
            "summary": "Gemini CLI session",
            "completed_at": today_run_ts,
        },
        "antigravity-client-xyz": {
            "status": "completed",
            "summary": "IDE client session",
            "completed_at": today_run_ts,
        },
        "myos-api-helper": {
            "status": "completed",
            "summary": "Internal API worker",
            "completed_at": today_run_ts,
        },
        "audit-watcher": {
            "status": "completed",
            "source": "audit",
            "summary": "Audit entry",
            "completed_at": today_run_ts,
        },
        "hook-runner": {
            "status": "completed",
            "source": "hook",
            "summary": "Hook entry",
            "completed_at": today_run_ts,
        },
        "daemon-sync": {
            "status": "completed",
            "source": "daemon",
            "summary": "Daemon entry",
            "completed_at": today_run_ts,
        },
        "custom-claude-tab": {
            "status": "completed",
            "summary": "Claude Code session in repo",
            "completed_at": today_run_ts,
        },
        "custom-gemini-tab": {
            "status": "completed",
            "summary": "Gemini session in repo",
            "completed_at": today_run_ts,
        },
    }

    with patch.object(agents_router, "agent_metadata", fake_agent_metadata):
        runs = bf._fetch_wrapup_agent_runs_today(now_local)

    assert [r["name"] for r in runs] == ["research-brief-agent"]
    assert runs[0]["status"] == "completed"


@pytest.mark.asyncio
async def test_generate_wrapup_includes_commits_today_and_updates_summary(tmp_path, monkeypatch):
    """When no tasks were closed today but git commits landed, generate_wrapup
    returns commits_today and summarizes the shipped commits in plain English.
    """
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    import services.briefing as bf
    import services.ostk as ostk_module

    fake_tasks = [
        {
            "id": "p0-1",
            "title": "Tighten onboarding copy",
            "priority": "P0",
            "status": "open",
            "created_at": "2026-04-01T09:00:00+00:00",
        },
        {
            "id": "p1-1",
            "title": "Polish sidebar spacing",
            "priority": "P1",
            "status": "open",
            "created_at": "2026-04-02T09:00:00+00:00",
        },
    ]
    fake_commits = [
        {"sha": "a1b2c3d", "message": "Fix daily wrap-up agent filtering"},
        {"sha": "e4f5g6h", "message": "Add real task titles to smart nudges"},
        {"sha": "1122334", "message": "Include shipped commits in wrap-up"},
        {"sha": "5566778", "message": "Add regression tests for home cleanup"},
    ]

    with (
        patch.object(ostk_module.ostk, "list_tasks", new=AsyncMock(return_value=fake_tasks)),
        patch.object(bf, "_fetch_wrapup_commits_today", return_value=fake_commits),
        patch("services.google_auth.is_authenticated", return_value=False),
        patch("services.reminders.list_upcoming", return_value=[]),
        patch("routers.since_you_last_looked._get_completed_agents", return_value=[]),
    ):
        wrapup = await bf.generate_wrapup()

    assert wrapup["closed_today"] == []
    assert wrapup["commits_today"] == fake_commits
    assert wrapup["summary"] == "Shipped 4 commits today, 2 high-priority items carrying over."
    assert "\u2014" not in wrapup["summary"]

    # Also verify 2-argument default callers still get the original phrasing
    assert bf._build_wrapup_summary(0, 2) == "No tasks wrapped up today, 2 high-priority items carrying over."
    assert bf._build_wrapup_summary(0, 0, 1) == "Shipped 1 commit today, with no high-priority items carrying over."


def test_fetch_wrapup_commits_today_parses_git_output_and_fails_open(tmp_path):
    """_fetch_wrapup_commits_today parses git log output and returns [] outside git repos."""
    import subprocess
    import services.briefing as bf
    import services.ostk as ostk_module

    now_local = datetime.now().astimezone()

    # Non-git directory fails open to []
    with patch.object(ostk_module.ostk, "cwd", str(tmp_path)):
        assert bf._fetch_wrapup_commits_today(now_local) == []

    # Fake git repo dir with mocked subprocess output
    (tmp_path / ".git").mkdir()
    fake_proc = subprocess.CompletedProcess(
        args=["git", "log"],
        returncode=0,
        stdout="abc1234\x1fShip wrap-up commits\ndef5678\x1fRefine nudge titles\n",
        stderr="",
    )
    with (
        patch.object(ostk_module.ostk, "cwd", str(tmp_path)),
        patch("subprocess.run", return_value=fake_proc) as mock_run,
    ):
        commits = bf._fetch_wrapup_commits_today(now_local)

    assert commits == [
        {"sha": "abc1234", "message": "Ship wrap-up commits"},
        {"sha": "def5678", "message": "Refine nudge titles"},
    ]
    assert mock_run.called
    assert mock_run.call_args.kwargs.get("timeout") == 3
