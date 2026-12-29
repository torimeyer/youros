"""Persistent notification service.

Notifications are stored in ~/.youros/notifications.json so they survive
app restarts and git pulls without ever touching the repo.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from services.atomic_io import atomic_write_json, locked_json_load
from services.youros_paths import youros_home

_captured_loop: Optional[asyncio.AbstractEventLoop] = None

MYOS_DIR = youros_home()
NOTIFICATIONS_FILE = MYOS_DIR / "notifications.json"
_active_event_loop: Optional[asyncio.AbstractEventLoop] = None


def _capture_running_loop() -> Optional[asyncio.AbstractEventLoop]:
    """Record and return the currently running asyncio loop when present."""
    global _active_event_loop, _captured_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    if not loop.is_closed():
        _active_event_loop = loop
        _captured_loop = loop
    return loop

# Hard cap on the persistent notification store. When we hit the cap we
# drop the oldest entries so the bell never shows hundreds of unread items
# and the JSON file stays small.
MAX_NOTIFICATIONS = 100

# Types that represent a single user-facing event which must never fan out
# to multiple rows per underlying completion, even if the caller fires
# ``add()`` from several code paths with different ``target`` values. For
# these types a recent unread row of the same type collapses the new
# call into the existing entry (timestamp refresh + count bump) no matter
# what the target looks like. This is the backstop for upstream callers
# like ``_save_agent_output_to_files`` that can legitimately run multiple
# times per agent completion (once per retry / file write).
_SINGLETON_EVENT_TYPES: frozenset = frozenset({"roadmap_ready"})

# How long after the last unread row of a singleton-event type we still
# treat an incoming duplicate as "the same event" and collapse it. Long
# enough to swallow a burst of near-simultaneous saves, short enough that
# a legitimately new roadmap run an hour later still surfaces a fresh
# toast.
_SINGLETON_EVENT_WINDOW = timedelta(seconds=60)

# Maps incoming notification types to the 4 canonical Settings notification
# toggle categories. Types outside this map (e.g. info, reminder, briefing,
# roadmap_ready, spec_complete, upgrade, sync) are unaffected by the 4 switches.
_NOTIFICATION_TYPE_TO_TOGGLE: dict[str, str] = {
    "agent": "agent_complete",
    "agent_complete": "agent_complete",
    "agent_completed": "agent_complete",
    "agent_done": "agent_complete",
    "agent_failed": "agent_failed",
    "agent_error": "agent_failed",
    "agent_needs_input": "agent_needs_input",
    "needs_input": "agent_needs_input",
    "input_needed": "agent_needs_input",
    "waiting_for_input": "agent_needs_input",
    "agent_input": "agent_needs_input",
    "agent_question": "agent_needs_input",
    "agent_attention": "agent_needs_input",
    "approval_needed": "approval_needed",
    "approval_required": "approval_needed",
}

# For each canonical toggle category, check both the snake_case schema key and
# the Title Case UI label written by Settings.tsx, plus any legacy top-level
# notify_* aliases.
_NOTIFICATION_TOGGLE_NESTED_KEYS: dict[str, tuple[str, ...]] = {
    "agent_complete": ("agent_complete", "Agent Complete"),
    "agent_failed": ("agent_failed", "Agent Failed"),
    "agent_needs_input": ("agent_needs_input", "Agent Needs Input", "needs_input"),
    "approval_needed": ("approval_needed", "Approval Needed"),
}

_NOTIFICATION_TOGGLE_TOP_LEVEL_KEYS: dict[str, tuple[str, ...]] = {
    "agent_complete": ("notify_agent_complete",),
    "agent_failed": ("notify_agent_failed",),
    "agent_needs_input": ("notify_agent_needs_input", "notify_needs_input"),
    "approval_needed": ("notify_approval_needed",),
}

# Toggle categories whose in-app record must NEVER be dropped even when the
# user turns off alerts in Settings (external push / desktop alerts are still
# suppressed, while the mandatory in-app approval state remains accessible).
_MANDATORY_IN_APP_TOGGLE_KEYS: frozenset[str] = frozenset({"approval_needed"})


def _resolve_notification_toggle_key(notification_type: str) -> Optional[str]:
    """Return the canonical Settings toggle category for ``notification_type``."""
    normalized = (notification_type or "").strip().lower()
    if normalized.startswith("approval:") or normalized.startswith("tool_approval"):
        return "approval_needed"
    return _NOTIFICATION_TYPE_TO_TOGGLE.get(normalized)


def is_notification_type_enabled(
    notification_type: str,
    settings: Optional[dict] = None,
) -> bool:
    """Return whether Settings allows alert delivery for ``notification_type``.

    Defaults to ``True`` when the type is not one of the 4 toggleable
    categories, when the setting key is absent, or if settings cannot be loaded.
    Checks both snake_case schema keys and Title Case labels saved by the
    Settings UI inside ``settings["notifications"]`` so toggling a switch off
    in either format takes effect immediately.
    """
    toggle_key = _resolve_notification_toggle_key(notification_type)
    if toggle_key is None:
        return True

    if settings is None:
        try:
            from services.settings_store import settings_store

            loaded = settings_store.load()
        except Exception:
            return True
    else:
        loaded = settings

    if not isinstance(loaded, dict):
        return True

    notif_prefs = loaded.get("notifications")
    if isinstance(notif_prefs, dict):
        for key in _NOTIFICATION_TOGGLE_NESTED_KEYS.get(toggle_key, ()):
            if key in notif_prefs and notif_prefs[key] is not None:
                if not bool(notif_prefs[key]):
                    return False

    for top_key in _NOTIFICATION_TOGGLE_TOP_LEVEL_KEYS.get(toggle_key, ()):
        if top_key in loaded and loaded[top_key] is not None:
            if not bool(loaded[top_key]):
                return False

    return True


class Notification:
    def __init__(
        self,
        *,
        id: str,
        type: str,
        title: str,
        body: str,
        action_label: Optional[str] = None,
        action_url: Optional[str] = None,
        read: bool = False,
        created_at: str,
        metadata: Optional[dict] = None,
    ):
        self.id = id
        self.type = type
        self.title = title
        self.body = body
        self.action_label = action_label
        self.action_url = action_url
        self.read = read
        self.created_at = created_at
        self.metadata = metadata or {}

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "title": self.title,
            "body": self.body,
            "action_label": self.action_label,
            "action_url": self.action_url,
            "read": self.read,
            "created_at": self.created_at,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Notification":
        return cls(
            id=data.get("id", str(uuid.uuid4())),
            type=data.get("type", "info"),
            title=data.get("title", ""),
            body=data.get("body", ""),
            action_label=data.get("action_label"),
            action_url=data.get("action_url"),
            read=data.get("read", False),
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
            metadata=data.get("metadata", {}),
        )


class NotificationsService:
    def __init__(self) -> None:
        self._lock = threading.RLock()

    def _capture_running_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        return _capture_running_loop()

    def _publish_bus_events(self, events: list[tuple[str, dict]]) -> None:
        """Best-effort non-blocking ordered publish onto the notifications WS bus."""
        if not events:
            return
        try:
            from services.notifications_events import bus

            async def _emit() -> None:
                for event_type, payload in events:
                    try:
                        await bus.publish(event_type, payload)
                    except Exception:
                        pass

            running_loop = self._capture_running_loop()
            if running_loop is not None:
                running_loop.create_task(_emit())
                return
            target_loop = _active_event_loop or _captured_loop
            if (
                target_loop is not None
                and not target_loop.is_closed()
                and target_loop.is_running()
            ):
                asyncio.run_coroutine_threadsafe(_emit(), target_loop)
        except Exception:
            pass

    def _publish_snapshot(self, notifications: Optional[list[Notification]] = None) -> None:
        """Best-effort broadcast of the latest notification snapshot onto the WS bus."""
        items = notifications if notifications is not None else self.list_all()
        payload = {"notifications": [n.to_dict() for n in items]}
        self._publish_bus_events([("snapshot", payload)])

    def _load(self) -> list[Notification]:
        self._capture_running_loop()
        with self._lock:
            MYOS_DIR.mkdir(parents=True, exist_ok=True)
            if not NOTIFICATIONS_FILE.exists():
                return []
            raw = locked_json_load(
                NOTIFICATIONS_FILE,
                list,
                lock=self._lock,
                quarantine_corrupt=True,
            )
            notifications = [
                Notification.from_dict(d) for d in raw if isinstance(d, dict)
            ]
            # One-time trim for users whose store was built before the cap
            # existed. Writes the trimmed version back immediately so the
            # unread badge drops on the very next poll.
            if len(notifications) > MAX_NOTIFICATIONS:
                notifications = notifications[:MAX_NOTIFICATIONS]
                try:
                    atomic_write_json(
                        NOTIFICATIONS_FILE,
                        [n.to_dict() for n in notifications],
                    )
                except OSError:
                    pass

            # Prune stale roadmap_ready entries whose roadmap file no longer
            # exists on disk. These can accumulate when test runs write to the
            # real notification store before the conftest isolation fixture is
            # applied, or when a user deletes their roadmap.md. Without this
            # guard the badge stays lit forever even though no roadmap exists.
            pruned = [
                n for n in notifications
                if not (
                    n.type == "roadmap_ready"
                    and n.metadata.get("roadmap_path")
                    and not Path(n.metadata["roadmap_path"]).exists()
                )
            ]
            if len(pruned) < len(notifications):
                try:
                    atomic_write_json(
                        NOTIFICATIONS_FILE,
                        [n.to_dict() for n in pruned],
                    )
                except OSError:
                    pass
                notifications = pruned

            return notifications

    def _save(self, notifications: list[Notification]) -> None:
        with self._lock:
            MYOS_DIR.mkdir(parents=True, exist_ok=True)
            # Enforce the cap on every save so the store can never grow past
            # MAX_NOTIFICATIONS even if an older version of this service wrote
            # more entries before the cap existed.
            if len(notifications) > MAX_NOTIFICATIONS:
                notifications = notifications[:MAX_NOTIFICATIONS]
            atomic_write_json(
                NOTIFICATIONS_FILE,
                [n.to_dict() for n in notifications],
            )

    def _target_key(self, n: Notification) -> Optional[str]:
        """Return a stable identity for dedup on (type, target).

        Prefers an explicit `target` in metadata, then falls back to common
        identity fields the different callers already put in metadata
        (agent_name, task_id, etc). If nothing is available we return None
        and dedup is skipped, so unrelated generic notifications still show.
        """
        md = n.metadata or {}
        for key in ("target", "agent_name", "task_id", "id"):
            val = md.get(key)
            if val:
                return str(val)
        return None

    def add(
        self,
        *,
        type: str,
        title: str,
        body: str,
        action_label: Optional[str] = None,
        action_url: Optional[str] = None,
        metadata: Optional[dict] = None,
        target: Optional[str] = None,
    ) -> Optional[Notification]:
        toggle_key = _resolve_notification_toggle_key(type)
        alerts_enabled = is_notification_type_enabled(type)
        if not alerts_enabled and toggle_key not in _MANDATORY_IN_APP_TOGGLE_KEYS:
            return None

        with self._lock:
            notifications = self._load()
            now_iso = datetime.now(timezone.utc).isoformat()

            # Build merged metadata so the target lives alongside the caller's
            # own fields and gets persisted.
            merged_metadata = dict(metadata or {})
            if target is not None and "target" not in merged_metadata:
                merged_metadata["target"] = target

            n = Notification(
                id=str(uuid.uuid4()),
                type=type,
                title=title,
                body=body,
                action_label=action_label,
                action_url=action_url,
                read=False,
                created_at=now_iso,
                metadata=merged_metadata,
            )

            # Singleton-event dedup: for types that represent a single
            # user-facing event (e.g. ``roadmap_ready``), collapse any
            # recent unread row of the same type into the incoming one no
            # matter what target it carries. Upstream callers can legitimately
            # fire these from multiple code paths per completion, and users
            # must see at most one toast per burst.
            if type in _SINGLETON_EVENT_TYPES:
                now_dt = datetime.now(timezone.utc)
                for existing in notifications:
                    if existing.type != type or existing.read:
                        continue
                    try:
                        existing_dt = datetime.fromisoformat(existing.created_at)
                    except (TypeError, ValueError):
                        continue
                    if now_dt - existing_dt > _SINGLETON_EVENT_WINDOW:
                        continue
                    existing.created_at = now_iso
                    existing.title = title
                    existing.body = body
                    existing.action_label = action_label
                    existing.action_url = action_url
                    prev_count = int(existing.metadata.get("count", 1) or 1)
                    existing.metadata = {
                        **existing.metadata,
                        **merged_metadata,
                        "count": prev_count + 1,
                    }
                    self._save(notifications)
                    self._publish_live_and_snapshot(
                        "notification_updated", existing, notifications
                    )
                    return existing

            # Dedup: if a notification with the same (type, target) already
            # exists, refresh its timestamp and bump a count instead of inserting
            # a new row. For one-shot types like spec_complete the dedup applies
            # even after the user has read it: a spec that shipped once never
            # needs to announce itself again. For other types the dedup only
            # applies while unread, so re-triggerable events (agent completion,
            # etc.) still show up after the user clears the tray.
            _PERMANENT_DEDUP_TYPES = {"spec_complete"}
            new_target = self._target_key(n)
            if new_target is not None:
                for existing in notifications:
                    if (
                        existing.type == type
                        and (existing.type in _PERMANENT_DEDUP_TYPES or not existing.read)
                        and self._target_key(existing) == new_target
                    ):
                        if existing.type in _PERMANENT_DEDUP_TYPES:
                            return existing  # already announced; never refresh timestamp
                        existing.created_at = now_iso
                        existing.title = title
                        existing.body = body
                        existing.action_label = action_label
                        existing.action_url = action_url
                        prev_count = int(existing.metadata.get("count", 1) or 1)
                        existing.metadata = {
                            **existing.metadata,
                            **merged_metadata,
                            "count": prev_count + 1,
                        }
                        self._save(notifications)
                        if alerts_enabled:
                            self._publish_live_and_snapshot(
                                "notification_updated", existing, notifications
                            )
                        else:
                            self._publish_snapshot(notifications)
                        return existing

            notifications.insert(0, n)

            # Cap the store. Drop the oldest entries once we exceed the limit
            # so the bell can never show hundreds of stale unread items.
            if len(notifications) > MAX_NOTIFICATIONS:
                notifications = notifications[:MAX_NOTIFICATIONS]

            self._save(notifications)
            snapshot_items = list(notifications)

        if alerts_enabled:
            # Fire a web push notification so the user sees it even when
            # the browser tab is in the background or closed.
            self._send_push(n)
            # Emit the single-item live event before the full snapshot so native
            # Mac NotificationBridge evaluates deduplication and alerts first, then
            # reconciles unreadCount from the snapshot (and Web applies snapshot).
            self._publish_live_and_snapshot("notification_added", n, snapshot_items)
        else:
            # Mandatory in-app notification (e.g. approval_needed) with alerts
            # switched off in Settings: keep the in-app record and reconcile
            # snapshot state without firing external push or desktop alerts.
            self._publish_snapshot(snapshot_items)

        return n

    def _publish_live_and_snapshot(
        self,
        event_type: str,
        notification: "Notification",
        notifications: list["Notification"],
    ) -> None:
        """Publish a live single-item event followed deterministically by a snapshot."""
        self._publish_bus_events(
            [
                (event_type, {"notification": notification.to_dict()}),
                ("snapshot", {"notifications": [item.to_dict() for item in notifications]}),
            ]
        )

    def _publish_live_event(self, event_type: str, notification: "Notification") -> None:
        """Best-effort non-blocking publish to the live notifications WebSocket bus."""
        self._publish_bus_events([(event_type, {"notification": notification.to_dict()})])

    _URGENT_NOTIFICATION_TYPES = frozenset({
        "approval_needed",
        "approval_required",
        "agent_failed",
        "agent_needs_input",
        "error",
    })

    def _send_push(self, n: "Notification") -> None:
        """Best-effort non-blocking web push delivery. Never raises."""
        if not is_notification_type_enabled(n.type):
            return
        try:
            from services.push import push_service

            meta = n.metadata or {}
            urgent = bool(
                meta.get("urgent", False)
                or (n.type or "").strip().lower() in self._URGENT_NOTIFICATION_TYPES
            )
            push_service.dispatch_to_all(
                title=n.title,
                body=n.body,
                url=n.action_url or "/",
                tag=n.type or "yourOS",
                urgent=urgent,
            )
        except Exception:
            pass

    def list_all(self) -> list[Notification]:
        self._capture_running_loop()
        return self._load()

    def list_unread(self) -> list[Notification]:
        self._capture_running_loop()
        return [n for n in self._load() if not n.read]

    def mark_read(self, notification_id: str) -> bool:
        with self._lock:
            notifications = self._load()
            found = False
            for n in notifications:
                if n.id == notification_id:
                    n.read = True
                    found = True
            if found:
                self._save(notifications)
                self._publish_snapshot()
            return found

    def mark_all_read(self) -> None:
        with self._lock:
            notifications = self._load()
            for n in notifications:
                n.read = True
            self._save(notifications)
            self._publish_snapshot()

    def delete(self, notification_id: str) -> bool:
        with self._lock:
            notifications = self._load()
            original_count = len(notifications)
            notifications = [n for n in notifications if n.id != notification_id]
            if len(notifications) < original_count:
                self._save(notifications)
                self._publish_snapshot()
                return True
            return False

    def clear(self) -> None:
        with self._lock:
            self._save([])
            self._publish_snapshot()

    def has_unread_of_type(self, type: str) -> bool:
        return any(n.type == type and not n.read for n in self._load())


notifications_service = NotificationsService()
