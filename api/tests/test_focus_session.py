"""TDD tests for Focus Timer backend service, router, push, and reminders wiring."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI


@pytest.fixture
def isolated_focus_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate YOUROS_HOME to a per-test temporary directory."""
    home = tmp_path / "youros_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("YOUROS_HOME", str(home))
    return home


def _make_isolated_push_service(tmp_path: Path):
    """Build a PushService isolated to tmp_path for disk reads and writes."""
    from services.push import PushService

    class IsolatedPushService(PushService):
        def _ensure_dir(self) -> None:
            tmp_path.mkdir(parents=True, exist_ok=True)

        def get_vapid_keys(self) -> dict:
            return {"public": "test-pub-key", "private": "test-priv-key"}

        def _load_subscriptions(self) -> list[dict]:
            f = tmp_path / "push_subscriptions.json"
            if not f.exists():
                return []
            try:
                data = json.loads(f.read_text())
                return data if isinstance(data, list) else []
            except (json.JSONDecodeError, OSError):
                return []

        def _save_subscriptions(self, subs: list[dict]) -> None:
            tmp_path.mkdir(parents=True, exist_ok=True)
            (tmp_path / "push_subscriptions.json").write_text(json.dumps(subs, indent=2))

    return IsolatedPushService()


# ---------------------------------------------------------------------------
# Service lifecycle, persistence, countdown, stop early, natural expiration
# ---------------------------------------------------------------------------


def test_default_status_when_no_session_exists(isolated_focus_home: Path):
    """When no focus session file exists, status is cleanly inactive."""
    from services import focus_session

    status = focus_session.get_status()
    assert status["active"] is False
    assert status["started_at"] is None
    assert status["ends_at"] is None
    assert status["duration_minutes"] == 0
    assert status["remaining_seconds"] == 0
    assert status["suppressed_count"] == 0
    assert status["label"] == "Focus Timer"
    assert status["pending_digest"] is False
    assert focus_session.is_focus_active() is False


def test_start_focus_persists_atomically_with_0600_mode_and_countdown(
    isolated_focus_home: Path,
):
    """Starting a Focus Timer persists state with 0o600 permissions and tracks countdown."""
    from services import focus_session

    t0 = datetime(2026, 6, 1, 14, 0, 0, tzinfo=timezone.utc)
    started = focus_session.start_focus(duration_minutes=30, label="Deep writing", now=t0)

    assert started["active"] is True
    assert started["started_at"] == t0.isoformat()
    assert started["ends_at"] == (t0 + timedelta(minutes=30)).isoformat()
    assert started["duration_minutes"] == 30
    assert started["remaining_seconds"] == 1800
    assert started["suppressed_count"] == 0
    assert started["label"] == "Deep writing"
    assert started["pending_digest"] is False

    state_file = isolated_focus_home / "focus_session.json"
    assert state_file.exists()
    mode = stat.S_IMODE(os.stat(state_file).st_mode)
    assert mode == 0o600

    # Status 10 minutes later shows 20 minutes remaining.
    t1 = t0 + timedelta(minutes=10)
    mid = focus_session.get_status(now=t1)
    assert mid["active"] is True
    assert mid["remaining_seconds"] == 1200
    assert focus_session.is_focus_active(now=t1) is True


def test_start_focus_validates_duration_bounds(isolated_focus_home: Path):
    """Duration outside [1, 240] or boolean values raise ValueError."""
    from services import focus_session

    for bad in (0, -10, 241, 500, True, False):
        with pytest.raises(ValueError):
            focus_session.start_focus(duration_minutes=bad)


def test_record_suppressed_deduplicates_and_caps_at_100(isolated_focus_home: Path):
    """Suppressed items dedup by item_id, ignore inactive sessions, and cap at 100."""
    from services import focus_session

    t0 = datetime(2026, 6, 1, 14, 0, 0, tzinfo=timezone.utc)

    # Inactive session ignores record_suppressed.
    focus_session.record_suppressed("notification", "Ignored", "Not active", item_id="n0", now=t0)
    assert focus_session.get_status(now=t0)["suppressed_count"] == 0

    focus_session.start_focus(duration_minutes=45, label="Sprint", now=t0)
    focus_session.record_suppressed("notification", "First", "Body 1", item_id="id-1", now=t0 + timedelta(minutes=1))
    focus_session.record_suppressed("notification", "First dup", "Body 1", item_id="id-1", now=t0 + timedelta(minutes=2))
    assert focus_session.get_status(now=t0 + timedelta(minutes=2))["suppressed_count"] == 1

    # Add 105 distinct items; cap must keep the most recent 100.
    for idx in range(105):
        focus_session.record_suppressed(
            "notification",
            f"Item {idx}",
            f"Body {idx}",
            item_id=f"bulk-{idx}",
            now=t0 + timedelta(minutes=3),
        )

    status = focus_session.get_status(now=t0 + timedelta(minutes=4))
    assert status["suppressed_count"] == 100

    stopped = focus_session.stop_focus(now=t0 + timedelta(minutes=5))
    assert len(stopped["digest"]["suppressed_items"]) == 100
    assert stopped["digest"]["suppressed_items"][-1]["id"] == "bulk-104"
    assert stopped["digest"]["suppressed_items"][0]["id"] == "bulk-5"


def test_stop_focus_early_returns_digest_and_clears_active(isolated_focus_home: Path):
    """Stopping early transitions to inactive and returns digest with held items and agents."""
    from routers import agents as agents_mod
    from services import focus_session

    t0 = datetime(2026, 6, 1, 15, 0, 0, tzinfo=timezone.utc)
    focus_session.start_focus(duration_minutes=60, label="Architecture", now=t0)
    focus_session.record_suppressed(
        "notification",
        "Build finished",
        "All checks green",
        item_id="notif-1",
        now=t0 + timedelta(minutes=5),
    )

    # Seed one completed agent before focus started (excluded) and one during focus (included).
    agents_mod.agent_metadata["old-agent"] = {
        "status": "completed",
        "summary": "Earlier job",
        "completed_at": (t0 - timedelta(minutes=10)).isoformat(),
    }
    agents_mod.agent_metadata["focus-agent"] = {
        "status": "completed",
        "summary": "Drafted weekly update",
        "completed_at": (t0 + timedelta(minutes=8)).isoformat(),
    }

    result = focus_session.stop_focus(now=t0 + timedelta(minutes=12))
    assert result["ended"] is True
    assert result["status"]["active"] is False
    assert result["status"]["remaining_seconds"] == 0
    assert result["status"]["suppressed_count"] == 0

    digest = result["digest"]
    assert digest["ended_early"] is True
    assert digest["label"] == "Architecture"
    assert len(digest["suppressed_items"]) == 1
    assert digest["suppressed_items"][0]["title"] == "Build finished"
    assert len(digest["completed_agents"]) == 1
    assert digest["completed_agents"][0]["name"] == "focus-agent"
    assert isinstance(digest["summary"], str) and len(digest["summary"]) > 0
    assert "\u2014" not in digest["summary"]

    # Stopping again when already inactive is a safe no-op.
    second_stop = focus_session.stop_focus(now=t0 + timedelta(minutes=13))
    assert second_stop["ended"] is False
    assert second_stop["status"]["active"] is False


def test_natural_expiration_transitions_to_inactive_with_pending_digest(
    isolated_focus_home: Path,
):
    """Once now >= ends_at, get_status transitions to inactive and marks pending_digest=True."""
    from services import focus_session

    t0 = datetime(2026, 6, 1, 16, 0, 0, tzinfo=timezone.utc)
    focus_session.start_focus(duration_minutes=25, label="Design review", now=t0)
    focus_session.record_suppressed(
        "notification",
        "Slack mention",
        "Hey quick question",
        item_id="msg-1",
        now=t0 + timedelta(minutes=10),
    )

    # At exact expiry boundary, timer is no longer active.
    t_end = t0 + timedelta(minutes=25)
    assert focus_session.is_focus_active(now=t_end) is False

    status = focus_session.get_status(now=t_end)
    assert status["active"] is False
    assert status["remaining_seconds"] == 0
    assert status["pending_digest"] is True

    # Reading digest without mark_seen keeps pending_digest=True.
    peek = focus_session.get_latest_digest(mark_seen=False)
    assert peek["pending_digest"] is True
    assert peek["digest"] is not None
    assert len(peek["digest"]["suppressed_items"]) == 1
    assert peek["digest"]["ended_early"] is False

    # Reading digest with mark_seen=True clears pending_digest.
    seen = focus_session.get_latest_digest(mark_seen=True)
    assert seen["pending_digest"] is False
    assert seen["digest"] is not None
    assert focus_session.get_status(now=t_end + timedelta(minutes=1))["pending_digest"] is False


# ---------------------------------------------------------------------------
# Push quiet hours wiring and urgent bypass
# ---------------------------------------------------------------------------


def test_push_quiet_hours_active_during_focus_and_false_after_stop_or_expiry(
    isolated_focus_home: Path,
):
    """push.is_in_quiet_hours returns True during Focus Timer and False after stop/expiry."""
    from services import focus_session, push

    disabled_cfg = {
        "quiet_hours_enabled": False,
        "quiet_hours_start": "22:00",
        "quiet_hours_end": "07:00",
    }
    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)

    assert push.is_in_quiet_hours(now=t0, settings=disabled_cfg) is False

    focus_session.start_focus(duration_minutes=20, label="Heads down", now=t0)
    assert push.is_in_quiet_hours(now=t0 + timedelta(minutes=5), settings=disabled_cfg) is True

    # After natural expiry (without even calling stop), quiet hours returns False.
    assert push.is_in_quiet_hours(now=t0 + timedelta(minutes=20), settings=disabled_cfg) is False

    # Start again and stop early -> returns False immediately.
    focus_session.start_focus(duration_minutes=20, label="Heads down 2", now=t0)
    assert push.is_in_quiet_hours(now=t0 + timedelta(minutes=2), settings=disabled_cfg) is True
    focus_session.stop_focus(now=t0 + timedelta(minutes=3))
    assert push.is_in_quiet_hours(now=t0 + timedelta(minutes=4), settings=disabled_cfg) is False


def test_push_holds_non_urgent_in_focus_digest_while_urgent_bypasses(
    isolated_focus_home: Path,
    tmp_path: Path,
):
    """Non-urgent pushes are held and recorded for focus digest; urgent pushes still deliver."""
    from services import focus_session, push as push_mod
    from services.notifications import NotificationsService

    svc = _make_isolated_push_service(tmp_path)
    svc.add_subscription({"endpoint": "https://push.example.com/focus-sub", "keys": {}})

    mock_webpush = MagicMock()
    fake_pywebpush = MagicMock(webpush=mock_webpush, WebPushException=Exception)
    disabled_cfg = {"quiet_hours_enabled": False}
    t0 = datetime(2026, 6, 1, 11, 0, 0, tzinfo=timezone.utc)

    focus_session.start_focus(duration_minutes=30, label="Deep work", now=t0)

    with patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        # Non-urgent dispatch_to_all is held and recorded.
        fut_non_urgent = svc.dispatch_to_all(
            title="Routine update",
            body="Agent finished report",
            tag="agent_complete",
            urgent=False,
            now=t0 + timedelta(minutes=5),
            settings=disabled_cfg,
        )
        assert fut_non_urgent is None
        assert mock_webpush.call_count == 0

        # Non-urgent send_to_all with respect_quiet_hours=True is held and recorded.
        delivered_non_urgent = svc.send_to_all(
            title="Weekly summary",
            body="Ready to read",
            tag="info",
            urgent=False,
            respect_quiet_hours=True,
            now=t0 + timedelta(minutes=6),
            settings=disabled_cfg,
        )
        assert delivered_non_urgent == 0
        assert mock_webpush.call_count == 0

        # Urgent push bypasses Focus Timer and delivers immediately.
        fut_urgent = svc.dispatch_to_all(
            title="Approval needed",
            body="Deploy confirmation required",
            tag="approval_needed",
            urgent=True,
            now=t0 + timedelta(minutes=7),
            settings=disabled_cfg,
        )
        assert fut_urgent is not None
        assert fut_urgent.result(timeout=2.0) == 1
        assert mock_webpush.call_count == 1

    # Verify NotificationsService urgent types still bypass active Focus Timer.
    real_now = datetime.now(timezone.utc)
    focus_session.start_focus(duration_minutes=30, label="Live focus", now=real_now)
    notif_svc = NotificationsService()
    with (
        patch.object(push_mod, "push_service", svc),
        patch.dict("sys.modules", {"pywebpush": fake_pywebpush}),
        patch("services.settings_store.settings_store.load", return_value=disabled_cfg),
    ):
        notif_svc.add(type="approval_needed", title="Approve PR", body="Needs sign-off")
        notif_svc.add(type="agent_failed", title="Agent crashed", body="Exit 1")
        notif_svc.add(type="agent_complete", title="Routine done", body="All good")
        # Wait briefly for background push executor to deliver the 2 urgent ones.
        push_mod._get_push_executor().submit(lambda: None).result(timeout=2.0)

    # 1 earlier urgent + 2 urgent from NotificationsService = 3 delivered pushes.
    assert mock_webpush.call_count == 3

    stopped = focus_session.stop_focus(now=real_now + timedelta(minutes=2))
    titles = [item["title"] for item in stopped["digest"]["suppressed_items"]]
    assert "Routine done" in titles
    assert "Approve PR" not in titles
    assert "Agent crashed" not in titles


# ---------------------------------------------------------------------------
# Reminders wiring during Focus Timer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_urgent_reminder_during_focus_is_recorded_for_digest_without_interrupting(
    isolated_focus_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Non-urgent due reminders during Focus Timer are held for digest and skip interrupting pings."""
    import services.notifications as notif
    import services.reminders as rem
    from services import focus_session

    monkeypatch.setattr(rem, "REMINDERS_PATH", tmp_path / "reminders.json")

    t0 = datetime(2026, 6, 1, 13, 0, 0, tzinfo=timezone.utc)
    focus_session.start_focus(duration_minutes=30, label="Writing", now=t0)

    r = rem.create_reminder(
        text="Stretch and drink water",
        fire_at_utc=t0 + timedelta(minutes=10),
        time_zone="UTC",
        channel="in_app",
    )

    notif_calls: list[dict] = []
    monkeypatch.setattr(
        notif.notifications_service,
        "add",
        lambda **kwargs: notif_calls.append(kwargs),
    )

    fired = await rem.fire_due_reminders(now=t0 + timedelta(minutes=11))
    assert len(fired) == 1
    assert fired[0]["id"] == r["id"]

    # No interrupting in-app toast or push notification was fired.
    assert notif_calls == []

    # Reminder is marked delivered so it never double-fires after focus ends.
    stored = [row for row in rem.list_all() if row["id"] == r["id"]][0]
    assert stored["status"] == "delivered"

    # Held reminder is present in suppressed_items and returned in end-of-session digest.
    status = focus_session.get_status(now=t0 + timedelta(minutes=12))
    assert status["suppressed_count"] == 1

    stopped = focus_session.stop_focus(now=t0 + timedelta(minutes=15))
    suppressed = stopped["digest"]["suppressed_items"]
    assert len(suppressed) == 1
    assert suppressed[0]["kind"] == "reminder"
    assert suppressed[0]["title"] == "Stretch and drink water"


@pytest.mark.asyncio
async def test_urgent_reminder_bypasses_focus_timer(
    isolated_focus_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """An explicitly urgent reminder still dispatches during an active Focus Timer."""
    import services.notifications as notif
    import services.reminders as rem
    from services import focus_session

    monkeypatch.setattr(rem, "REMINDERS_PATH", tmp_path / "reminders.json")

    t0 = datetime(2026, 6, 1, 13, 0, 0, tzinfo=timezone.utc)
    focus_session.start_focus(duration_minutes=30, label="Writing", now=t0)

    r = rem.create_reminder(
        text="Join board call now",
        fire_at_utc=t0 + timedelta(minutes=5),
        time_zone="UTC",
        channel="in_app",
    )
    rows = rem._load()
    rows[0]["urgent"] = True
    rem._save(rows)

    notif_calls: list[dict] = []
    monkeypatch.setattr(
        notif.notifications_service,
        "add",
        lambda **kwargs: notif_calls.append(kwargs),
    )

    await rem.fire_due_reminders(now=t0 + timedelta(minutes=6))
    assert len(notif_calls) == 1
    assert "Join board call now" in notif_calls[0]["title"]
    assert focus_session.get_status(now=t0 + timedelta(minutes=7))["suppressed_count"] == 0


# ---------------------------------------------------------------------------
# FastAPI router tests (/api/focus/*)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_focus_router_endpoints(isolated_focus_home: Path):
    """Test GET /status, POST /start (valid + invalid 422), POST /stop, and GET /digest."""
    from routers.focus import router as focus_router

    test_app = FastAPI()
    test_app.include_router(focus_router, prefix="/api")

    transport = httpx.ASGITransport(app=test_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Initial inactive status.
        resp = await client.get("/api/focus/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["active"] is False
        assert data["remaining_seconds"] == 0

        # Invalid durations return 422.
        for bad_minutes in (0, -5, 241, 500):
            bad_resp = await client.post(
                "/api/focus/start",
                json={"duration_minutes": bad_minutes},
            )
            assert bad_resp.status_code == 422

        # Valid start returns active status.
        start_resp = await client.post(
            "/api/focus/start",
            json={"duration_minutes": 45, "label": "Spec polish"},
        )
        assert start_resp.status_code == 200
        started = start_resp.json()
        assert started["active"] is True
        assert started["duration_minutes"] == 45
        assert started["label"] == "Spec polish"
        assert started["remaining_seconds"] > 0

        # Record a suppressed notification while active.
        from services import focus_session

        focus_session.record_suppressed("notification", "PR comment", "Looks good", item_id="pr-1")

        # Status reflects suppressed_count=1.
        mid_resp = await client.get("/api/focus/status")
        assert mid_resp.status_code == 200
        assert mid_resp.json()["suppressed_count"] == 1

        # Stop returns ended=True, digest, and inactive status.
        stop_resp = await client.post("/api/focus/stop")
        assert stop_resp.status_code == 200
        stopped = stop_resp.json()
        assert stopped["ended"] is True
        assert stopped["status"]["active"] is False
        assert len(stopped["digest"]["suppressed_items"]) == 1
        assert stopped["digest"]["suppressed_items"][0]["title"] == "PR comment"

        # GET /api/focus/digest without mark_seen keeps pending_digest=True.
        digest_resp = await client.get("/api/focus/digest")
        assert digest_resp.status_code == 200
        digest_body = digest_resp.json()
        assert digest_body["pending_digest"] is True
        assert digest_body["digest"]["label"] == "Spec polish"

        # GET /api/focus/digest?mark_seen=true clears pending_digest.
        seen_resp = await client.get("/api/focus/digest?mark_seen=true")
        assert seen_resp.status_code == 200
        assert seen_resp.json()["pending_digest"] is False

        # Subsequent status check confirms pending_digest is cleared.
        after_resp = await client.get("/api/focus/status")
        assert after_resp.status_code == 200
        assert after_resp.json()["pending_digest"] is False
