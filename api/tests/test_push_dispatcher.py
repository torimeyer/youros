"""TDD tests for async push dispatcher, timeouts, dedup, and quiet hours."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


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
# Pre-Flight #2: VAPID subject, timeout, non-blocking dispatch, pruning, dedup
# ---------------------------------------------------------------------------


def test_default_vapid_subject_and_timeout_passed_to_webpush(tmp_path, monkeypatch):
    """VAPID subject defaults to mailto:hi@getyouros.com and webpush gets timeout=10."""
    import services.push as push_mod

    monkeypatch.delenv("YOUROS_VAPID_SUBJECT", raising=False)
    assert push_mod.DEFAULT_VAPID_SUBJECT == "mailto:hi@getyouros.com"
    assert "localhost" not in push_mod.DEFAULT_VAPID_SUBJECT
    assert push_mod.PUSH_HTTP_TIMEOUT_S == 10

    svc = _make_isolated_push_service(tmp_path)
    sub = {"endpoint": "https://push.example.com/sub-1", "keys": {"p256dh": "a", "auth": "b"}}
    svc.add_subscription(sub)

    mock_webpush = MagicMock()
    fake_pywebpush = MagicMock(webpush=mock_webpush, WebPushException=Exception)

    with patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        delivered = svc.send_to_all(title="Hello", body="World")

    assert delivered == 1
    mock_webpush.assert_called_once()
    kwargs = mock_webpush.call_args.kwargs
    assert kwargs["vapid_claims"] == {"sub": "mailto:hi@getyouros.com"}
    assert kwargs["timeout"] == 10
    payload = json.loads(kwargs["data"])
    assert payload["tag"] == "yourOS"
    assert payload["url"] == "/"


def test_vapid_subject_env_override(tmp_path, monkeypatch):
    """YOUROS_VAPID_SUBJECT overrides the default VAPID subject claim."""
    monkeypatch.setenv("YOUROS_VAPID_SUBJECT", "mailto:ops@example.com")

    svc = _make_isolated_push_service(tmp_path)
    svc.add_subscription({"endpoint": "https://push.example.com/sub-env", "keys": {}})

    mock_webpush = MagicMock()
    fake_pywebpush = MagicMock(webpush=mock_webpush, WebPushException=Exception)

    with patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        delivered = svc.send_to_all(title="Env", body="Override")

    assert delivered == 1
    assert mock_webpush.call_args.kwargs["vapid_claims"] == {"sub": "mailto:ops@example.com"}


def test_notifications_add_returns_immediately_when_webpush_blocks(tmp_path):
    """NotificationsService.add must return in <100ms even if webpush blocks for 2s."""
    import services.notifications as notif_mod
    import services.push as push_mod

    svc = _make_isolated_push_service(tmp_path)
    svc.add_subscription({"endpoint": "https://push.example.com/slow", "keys": {}})

    started = threading.Event()
    release = threading.Event()

    def slow_webpush(*args, **kwargs):
        started.set()
        release.wait(timeout=2.0)

    fake_pywebpush = MagicMock(webpush=slow_webpush, WebPushException=Exception)
    notif_svc = notif_mod.NotificationsService()

    try:
        with patch.object(push_mod, "push_service", svc), \
             patch.object(push_mod, "is_in_quiet_hours", return_value=False), \
             patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
            t0 = time.monotonic()
            n = notif_svc.add(type="agent", title="Slow Push", body="Must not block")
            elapsed = time.monotonic() - t0

            assert n.title == "Slow Push"
            assert elapsed < 0.1, f"NotificationsService.add blocked for {elapsed:.3f}s"
            assert started.wait(timeout=1.0), "Background push worker never started"
    finally:
        release.set()


def test_notifications_add_survives_webpush_timeout_and_errors(tmp_path):
    """A failing or timed-out webpush call must never break NotificationsService.add."""
    import services.notifications as notif_mod
    import services.push as push_mod

    svc = _make_isolated_push_service(tmp_path)
    svc.add_subscription({"endpoint": "https://push.example.com/fail", "keys": {}})

    called = threading.Event()

    def failing_webpush(*args, **kwargs):
        called.set()
        raise TimeoutError("APNs timed out")

    fake_pywebpush = MagicMock(webpush=failing_webpush, WebPushException=Exception)
    notif_svc = notif_mod.NotificationsService()

    with patch.object(push_mod, "push_service", svc), \
         patch.object(push_mod, "is_in_quiet_hours", return_value=False), \
         patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        n = notif_svc.add(type="agent", title="Resilient", body="Still saved")
        assert called.wait(timeout=1.0)

    saved = notif_svc.list_all()
    assert len(saved) == 1
    assert saved[0].id == n.id


def test_send_to_all_prunes_404_and_410_but_keeps_500_and_healthy(tmp_path):
    """404 and 410 responses remove stale endpoints; 500 errors keep the subscription."""
    svc = _make_isolated_push_service(tmp_path)
    svc.add_subscription({"endpoint": "https://push.example.com/gone-404", "keys": {}})
    svc.add_subscription({"endpoint": "https://push.example.com/gone-410", "keys": {}})
    svc.add_subscription({"endpoint": "https://push.example.com/temp-500", "keys": {}})
    svc.add_subscription({"endpoint": "https://push.example.com/healthy", "keys": {}})

    class FakeWebPushException(Exception):
        def __init__(self, status_code: int):
            super().__init__(f"HTTP {status_code}")
            self.response = MagicMock(status_code=status_code)

    def fake_webpush(subscription_info, **kwargs):
        ep = subscription_info["endpoint"]
        if ep.endswith("gone-404"):
            raise FakeWebPushException(404)
        if ep.endswith("gone-410"):
            raise FakeWebPushException(410)
        if ep.endswith("temp-500"):
            raise FakeWebPushException(500)

    fake_pywebpush = MagicMock(webpush=fake_webpush, WebPushException=FakeWebPushException)

    with patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        delivered = svc.send_to_all(title="Prune", body="Test")

    assert delivered == 1
    remaining = [s["endpoint"] for s in svc.list_subscriptions()]
    assert remaining == [
        "https://push.example.com/temp-500",
        "https://push.example.com/healthy",
    ]


def test_dispatch_to_all_deduplicates_burst_and_allows_urgent(tmp_path):
    """Identical non-urgent pushes within the burst window are skipped; urgent pushes bypass."""
    import services.push as push_mod

    svc = _make_isolated_push_service(tmp_path)
    svc.add_subscription({"endpoint": "https://push.example.com/sub", "keys": {}})

    mock_webpush = MagicMock()
    fake_pywebpush = MagicMock(webpush=mock_webpush, WebPushException=Exception)

    with patch.object(push_mod, "is_in_quiet_hours", return_value=False), \
         patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        fut1 = svc.dispatch_to_all(title="Done", body="Task finished", tag="agent")
        assert fut1 is not None
        assert fut1.result(timeout=2.0) == 1

        # Immediate duplicate non-urgent push is skipped.
        fut2 = svc.dispatch_to_all(title="Done", body="Task finished", tag="agent")
        assert fut2 is None

        # Different body is delivered.
        fut3 = svc.dispatch_to_all(title="Done", body="Another task", tag="agent")
        assert fut3 is not None
        assert fut3.result(timeout=2.0) == 1

        # Urgent push with identical content bypasses burst deduplication.
        fut4 = svc.dispatch_to_all(
            title="Done", body="Task finished", tag="agent", urgent=True
        )
        assert fut4 is not None
        assert fut4.result(timeout=2.0) == 1

        # Once the dedup window expires, an identical non-urgent push delivers again.
        svc._dedup_window_s = 0.0
        fut5 = svc.dispatch_to_all(title="Done", body="Task finished", tag="agent")
        assert fut5 is not None
        assert fut5.result(timeout=2.0) == 1

    assert mock_webpush.call_count == 4


# ---------------------------------------------------------------------------
# Pre-Flight #3: Quiet hours schedule checks and enforcement
# ---------------------------------------------------------------------------


def test_is_in_quiet_hours_overnight_wraparound():
    """Overnight 22:00 to 07:00 blocks at 22:00, 23:30, 06:59 and allows at 07:00, 14:00."""
    from services.push import is_in_quiet_hours

    cfg = {
        "quiet_hours_enabled": True,
        "quiet_hours_start": "22:00",
        "quiet_hours_end": "07:00",
    }
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 21, 59), settings=cfg) is False
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 22, 0), settings=cfg) is True
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 23, 30), settings=cfg) is True
    assert is_in_quiet_hours(now=datetime(2026, 5, 2, 0, 0), settings=cfg) is True
    assert is_in_quiet_hours(now=datetime(2026, 5, 2, 6, 59), settings=cfg) is True
    assert is_in_quiet_hours(now=datetime(2026, 5, 2, 7, 0), settings=cfg) is False
    assert is_in_quiet_hours(now=datetime(2026, 5, 2, 14, 0), settings=cfg) is False


def test_is_in_quiet_hours_daytime_range():
    """Daytime 09:00 to 17:00 blocks inside [09:00, 17:00) and allows outside."""
    from services.push import is_in_quiet_hours

    cfg = {
        "quiet_hours_enabled": True,
        "quiet_hours_start": "09:00",
        "quiet_hours_end": "17:00",
    }
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 8, 59), settings=cfg) is False
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 9, 0), settings=cfg) is True
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 13, 15), settings=cfg) is True
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 16, 59), settings=cfg) is True
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 17, 0), settings=cfg) is False


def test_is_in_quiet_hours_disabled_and_invalid_values():
    """Disabled quiet hours or invalid/empty ranges always return False."""
    from services.push import is_in_quiet_hours

    disabled_cfg = {
        "quiet_hours_enabled": False,
        "quiet_hours_start": "22:00",
        "quiet_hours_end": "07:00",
    }
    assert is_in_quiet_hours(now=datetime(2026, 5, 1, 23, 30), settings=disabled_cfg) is False
    assert is_in_quiet_hours(now=datetime(2026, 5, 2, 3, 0), settings=disabled_cfg) is False

    for bad_start, bad_end in [
        ("", "07:00"),
        ("22:00", ""),
        ("25:00", "07:00"),
        ("22:00", "07:60"),
        ("nope", "07:00"),
        (None, "07:00"),
        ("22:00", "22:00"),
    ]:
        bad_cfg = {
            "quiet_hours_enabled": True,
            "quiet_hours_start": bad_start,
            "quiet_hours_end": bad_end,
        }
        assert is_in_quiet_hours(now=datetime(2026, 5, 1, 23, 30), settings=bad_cfg) is False


def test_quiet_hours_suppresses_non_urgent_and_allows_urgent_and_manual_test(tmp_path):
    """Quiet hours suppress non-urgent dispatches while urgent=True and manual test push deliver."""
    svc = _make_isolated_push_service(tmp_path)
    svc.add_subscription({"endpoint": "https://push.example.com/qh", "keys": {}})

    mock_webpush = MagicMock()
    fake_pywebpush = MagicMock(webpush=mock_webpush, WebPushException=Exception)
    qh_settings = {
        "quiet_hours_enabled": True,
        "quiet_hours_start": "22:00",
        "quiet_hours_end": "07:00",
    }
    late_night = datetime(2026, 5, 1, 23, 30)

    with patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        # Non-urgent dispatch during quiet hours is suppressed.
        fut_suppressed = svc.dispatch_to_all(
            title="Routine",
            body="Can wait",
            tag="info",
            urgent=False,
            now=late_night,
            settings=qh_settings,
        )
        assert fut_suppressed is None
        assert mock_webpush.call_count == 0

        # Non-urgent send_to_all with respect_quiet_hours=True is also suppressed.
        assert (
            svc.send_to_all(
                title="Routine",
                body="Can wait",
                respect_quiet_hours=True,
                urgent=False,
                now=late_night,
                settings=qh_settings,
            )
            == 0
        )
        assert mock_webpush.call_count == 0

        # Urgent dispatch bypasses quiet hours.
        fut_urgent = svc.dispatch_to_all(
            title="Approval needed",
            body="Action required",
            tag="approval",
            urgent=True,
            now=late_night,
            settings=qh_settings,
        )
        assert fut_urgent is not None
        assert fut_urgent.result(timeout=2.0) == 1
        assert mock_webpush.call_count == 1

        # Manual test push (send_to_all default) still delivers during quiet hours.
        delivered = svc.send_to_all(title="Test", body="Manual check", tag="test")
        assert delivered == 1
        assert mock_webpush.call_count == 2


# ---------------------------------------------------------------------------
# Pre-Flight #3: settings_store quiet_hours migration and update reconciliation
# ---------------------------------------------------------------------------


def test_settings_store_migrates_legacy_quiet_hours_on_load(tmp_path):
    """Legacy quiet_hours: False migrates into quiet_hours_enabled: False with no stale key."""
    from services.settings_store import SettingsStore

    sf = tmp_path / "settings.json"
    sf.write_text(
        json.dumps(
            {
                "os_name": "yourOS",
                "quiet_hours": False,
                "quiet_hours_enabled": True,
                "quiet_hours_start": "22:00",
                "quiet_hours_end": "07:00",
            }
        )
    )

    with patch("services.settings_store.SETTINGS_PATH", sf):
        loaded = SettingsStore().load()

    assert loaded["quiet_hours_enabled"] is False
    assert "quiet_hours" not in loaded

    on_disk = json.loads(sf.read_text())
    assert on_disk["quiet_hours_enabled"] is False
    assert "quiet_hours" not in on_disk


def test_settings_store_migrates_legacy_quiet_hours_when_canonical_absent(tmp_path):
    """Legacy quiet_hours without quiet_hours_enabled migrates cleanly to quiet_hours_enabled."""
    from services.settings_store import SettingsStore

    sf = tmp_path / "settings.json"
    sf.write_text(json.dumps({"os_name": "yourOS", "quiet_hours": False}))

    with patch("services.settings_store.SETTINGS_PATH", sf):
        loaded = SettingsStore().load()

    assert loaded["quiet_hours_enabled"] is False
    assert "quiet_hours" not in loaded
    on_disk = json.loads(sf.read_text())
    assert on_disk["quiet_hours_enabled"] is False
    assert "quiet_hours" not in on_disk


def test_settings_store_update_reconciles_legacy_and_canonical_quiet_hours(tmp_path):
    """Patching quiet_hours maps to quiet_hours_enabled; patching canonical drops legacy key."""
    from services.settings_store import SettingsStore

    sf = tmp_path / "settings.json"
    sf.write_text(json.dumps({"os_name": "yourOS", "quiet_hours_enabled": True}))

    with patch("services.settings_store.SETTINGS_PATH", sf):
        store = SettingsStore()
        # Legacy caller patches quiet_hours=False
        store.update({"quiet_hours": False})
        after_legacy = store.load()
        assert after_legacy["quiet_hours_enabled"] is False
        assert "quiet_hours" not in after_legacy

        disk_after_legacy = json.loads(sf.read_text())
        assert disk_after_legacy["quiet_hours_enabled"] is False
        assert "quiet_hours" not in disk_after_legacy

        # Canonical caller patches quiet_hours_enabled=True alongside stale legacy key
        store.update({"quiet_hours": False, "quiet_hours_enabled": True})
        after_canonical = store.load()
        assert after_canonical["quiet_hours_enabled"] is True
        assert "quiet_hours" not in after_canonical

        disk_after_canonical = json.loads(sf.read_text())
        assert disk_after_canonical["quiet_hours_enabled"] is True
        assert "quiet_hours" not in disk_after_canonical


@pytest.mark.asyncio
async def test_patch_settings_http_reconciles_legacy_quiet_hours(client, tmp_path):
    """PATCH /api/settings with legacy quiet_hours maps cleanly to quiet_hours_enabled."""
    sf = tmp_path / "settings.json"
    sf.write_text(json.dumps({"os_name": "yourOS", "quiet_hours_enabled": True}))

    with patch("services.settings_store.SETTINGS_PATH", sf):
        resp = await client.patch("/api/settings", json={"quiet_hours": False})
        assert resp.status_code == 200
        get_resp = await client.get("/api/settings")

    assert get_resp.status_code == 200
    data = get_resp.json()
    assert data["quiet_hours_enabled"] is False
    assert "quiet_hours" not in data


def test_urgent_notification_types_mark_push_urgent_during_quiet_hours(tmp_path):
    """approval_needed and agent_failed bypass quiet hours, while routine agent_complete does not."""
    from services.notifications import NotificationsService

    svc = NotificationsService()
    calls: list[dict] = []

    def _capture_dispatch(**kwargs):
        calls.append(kwargs)
        return True

    with (
        patch("services.notifications.NOTIFICATIONS_FILE", tmp_path / "notifs.json"),
        patch("services.push.push_service.dispatch_to_all", side_effect=_capture_dispatch),
    ):
        svc.add(type="approval_needed", title="Approve command", body="npm test")
        svc.add(type="agent_failed", title="Agent failed", body="exit code 1")
        svc.add(type="agent_complete", title="Done", body="Finished")

    by_tag = {c["tag"]: c["urgent"] for c in calls}
    assert by_tag["approval_needed"] is True
    assert by_tag["agent_failed"] is True
    assert by_tag["agent_complete"] is False


