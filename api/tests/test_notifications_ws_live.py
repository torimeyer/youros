"""Live WebSocket delivery tests for /api/ws/notifications."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


def _make_ws_app() -> FastAPI:
    from routers import notifications as notifications_router

    ws_app = FastAPI()
    ws_app.include_router(notifications_router.router, prefix="/api")
    return ws_app


def test_notifications_ws_receives_snapshot_and_live_added_and_updated_events(
    tmp_path: Path, monkeypatch
) -> None:
    import services.notifications as notif_mod

    notif_file = tmp_path / "notifications.json"
    monkeypatch.setattr(notif_mod, "MYOS_DIR", tmp_path)
    monkeypatch.setattr(notif_mod, "NOTIFICATIONS_FILE", notif_file)

    with patch.object(notif_mod.NotificationsService, "_send_push", return_value=None):
        seeded = notif_mod.notifications_service.add(
            type="info",
            title="Existing notice",
            body="Already stored before connect",
        )

        client = TestClient(_make_ws_app())
        with client.websocket_connect("/api/ws/notifications") as ws:
            initial = ws.receive_json()
            assert initial["type"] == "snapshot"
            assert len(initial["notifications"]) == 1
            assert initial["notifications"][0]["id"] == seeded.id

            added = notif_mod.notifications_service.add(
                type="agent",
                title="Agent finished",
                body="Completed build check",
                action_url="/agents",
                metadata={"agent_name": "builder-1"},
            )
            live_added = ws.receive_json()
            assert live_added["type"] == "notification_added"
            assert live_added["notification"]["id"] == added.id
            assert live_added["notification"]["title"] == "Agent finished"
            assert live_added["notification"]["action_url"] == "/agents"
            snap_after_add = ws.receive_json()
            assert snap_after_add["type"] == "snapshot"
            assert snap_after_add["notifications"][0]["id"] == added.id

            # Target dedup update emits notification_updated with bumped count, then snapshot
            updated = notif_mod.notifications_service.add(
                type="agent",
                title="Agent finished again",
                body="Second completion",
                action_url="/agents",
                metadata={"agent_name": "builder-1"},
            )
            assert updated.id == added.id
            live_updated = ws.receive_json()
            assert live_updated["type"] == "notification_updated"
            assert live_updated["notification"]["id"] == added.id
            assert live_updated["notification"]["metadata"]["count"] == 2
            snap_after_update = ws.receive_json()
            assert snap_after_update["type"] == "snapshot"
            assert snap_after_update["notifications"][0]["metadata"]["count"] == 2

            # Singleton roadmap_ready dedup also emits notification_updated, then snapshot
            first_rm = notif_mod.notifications_service.add(
                type="roadmap_ready",
                title="Roadmap ready",
                body="First write",
                target="roadmap:one",
            )
            rm_added_frame = ws.receive_json()
            assert rm_added_frame["type"] == "notification_added"
            assert rm_added_frame["notification"]["id"] == first_rm.id
            rm_added_snap = ws.receive_json()
            assert rm_added_snap["type"] == "snapshot"
            assert rm_added_snap["notifications"][0]["id"] == first_rm.id

            second_rm = notif_mod.notifications_service.add(
                type="roadmap_ready",
                title="Roadmap ready",
                body="Second write",
                target="roadmap:two",
            )
            assert second_rm.id == first_rm.id
            rm_updated_frame = ws.receive_json()
            assert rm_updated_frame["type"] == "notification_updated"
            assert rm_updated_frame["notification"]["id"] == first_rm.id
            assert rm_updated_frame["notification"]["metadata"]["count"] == 2
            rm_updated_snap = ws.receive_json()
            assert rm_updated_snap["type"] == "snapshot"
            assert rm_updated_snap["notifications"][0]["metadata"]["count"] == 2


def test_notifications_ws_live_publish_from_worker_thread_and_safe_without_loop(
    tmp_path: Path, monkeypatch
) -> None:
    import services.notifications as notif_mod

    notif_file = tmp_path / "notifications.json"
    monkeypatch.setattr(notif_mod, "MYOS_DIR", tmp_path)
    monkeypatch.setattr(notif_mod, "NOTIFICATIONS_FILE", notif_file)

    with patch.object(notif_mod.NotificationsService, "_send_push", return_value=None):
        # Calling add() with no running loop and no connected WS must never raise
        offline = notif_mod.notifications_service.add(
            type="info",
            title="Offline add",
            body="No active websocket loop",
        )
        assert offline.id

        client = TestClient(_make_ws_app())
        with client.websocket_connect("/api/ws/notifications") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"

            created_holder: list[notif_mod.Notification] = []

            def _worker() -> None:
                item = notif_mod.notifications_service.add(
                    type="approval_needed",
                    title="Approval waiting",
                    body="Please review tool call",
                    action_url="/agents",
                )
                created_holder.append(item)

            worker = threading.Thread(target=_worker)
            worker.start()
            worker.join(timeout=5.0)
            assert len(created_holder) == 1

            frame = ws.receive_json()
            assert frame["type"] == "notification_added"
            assert frame["notification"]["id"] == created_holder[0].id
            assert frame["notification"]["type"] == "approval_needed"

            snap_after_worker = ws.receive_json()
            assert snap_after_worker["type"] == "snapshot"
            assert snap_after_worker["notifications"][0]["id"] == created_holder[0].id
