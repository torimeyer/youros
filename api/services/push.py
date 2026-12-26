"""Web Push notification service.

Manages VAPID keys and push subscriptions stored in ~/.youros/ so they
survive app restarts and git pulls without touching the repo.

Uses pywebpush when available, falls back to the cryptography package
for VAPID key generation.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Optional
from services.atomic_io import SECRET_FILE_MODE, atomic_write_text
from services.youros_paths import youros_home

MYOS_DIR = youros_home()
VAPID_KEYS_FILE = MYOS_DIR / "vapid_keys.json"
SUBSCRIPTIONS_FILE = MYOS_DIR / "push_subscriptions.json"

DEFAULT_VAPID_SUBJECT = "mailto:hi@getyouros.com"
PUSH_HTTP_TIMEOUT_S = 10
PUSH_DEDUP_WINDOW_S = 5.0
_PUSH_DEDUP_MAX_ENTRIES = 256
_PUSH_EXECUTOR_MAX_WORKERS = 2

logger = logging.getLogger(__name__)

_PUSH_EXECUTOR_LOCK = threading.Lock()
_PUSH_EXECUTOR: Optional[ThreadPoolExecutor] = None


def _external_dispatch_disabled() -> bool:
    """Return True when isolated dev mode blocks outbound external pushes."""
    return os.environ.get("YOUROS_DISABLE_EXTERNAL_DISPATCH", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _get_vapid_subject() -> str:
    """Return the VAPID subject claim, overridable via YOUROS_VAPID_SUBJECT."""
    override = os.environ.get("YOUROS_VAPID_SUBJECT", "").strip()
    return override or DEFAULT_VAPID_SUBJECT


def _get_push_executor() -> ThreadPoolExecutor:
    """Return the shared bounded background executor for Web Push delivery."""
    global _PUSH_EXECUTOR
    with _PUSH_EXECUTOR_LOCK:
        if _PUSH_EXECUTOR is None:
            _PUSH_EXECUTOR = ThreadPoolExecutor(
                max_workers=_PUSH_EXECUTOR_MAX_WORKERS,
                thread_name_prefix="youros-push",
            )
        return _PUSH_EXECUTOR


def _parse_hhmm(value: object) -> Optional[int]:
    """Parse an HH:MM string into minutes since midnight, or None if invalid."""
    if not isinstance(value, str):
        return None
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    hour_str, minute_str = parts
    if not (hour_str.isdigit() and minute_str.isdigit()):
        return None
    hour = int(hour_str)
    minute = int(minute_str)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _get_remote_device_metadata() -> tuple[Optional[str], Optional[str]]:
    """Return (device_id, device_label) from REMOTE_REQUEST_CTX when remote.

    Fail-safe: returns (None, None) if remote_access is unavailable or the
    current request is local/unauthenticated.
    """
    try:
        from services.remote_access import REMOTE_REQUEST_CTX

        ctx = REMOTE_REQUEST_CTX.get()
        if not isinstance(ctx, dict) or not ctx.get("is_remote"):
            return None, None
        raw_id = ctx.get("device_id")
        device_id = str(raw_id).strip() if raw_id else None
        raw_label = ctx.get("device_label")
        device_label = str(raw_label).strip() if raw_label else None
        return (device_id or None), (device_label or None)
    except Exception:
        return None, None


def enrich_subscription_metadata(subscription: dict) -> dict:
    """Return a copy of ``subscription`` with normalized per-device metadata.

    Preserves ``endpoint``, ``keys``, and optional fields. When called inside
    an authenticated remote request, binds ``device_id`` (and ``device_label``
    if available) from ``REMOTE_REQUEST_CTX`` fail-safely.
    """
    sub = dict(subscription)

    raw_id = sub.get("device_id")
    if isinstance(raw_id, str) and raw_id.strip():
        sub["device_id"] = raw_id.strip()
    else:
        sub.pop("device_id", None)

    raw_label = sub.get("device_label")
    if isinstance(raw_label, str) and raw_label.strip():
        sub["device_label"] = raw_label.strip()
    else:
        sub.pop("device_label", None)

    remote_id, remote_label = _get_remote_device_metadata()
    if remote_id:
        sub["device_id"] = remote_id
    if remote_label and "device_label" not in sub:
        sub["device_label"] = remote_label

    return sub


def _resolve_generic_preview(
    generic_preview: Optional[bool] = None,
    settings: Optional[dict] = None,
) -> bool:
    """Return True when lock-screen notifications should use generic previews.

    Defaults to True so private task/command text is not leaked on a locked
    phone screen unless the user explicitly opts into detailed previews.
    """
    if generic_preview is not None:
        return bool(generic_preview)

    cfg = settings
    if cfg is None:
        try:
            from services.settings_store import settings_store

            cfg = settings_store.load()
        except Exception:
            cfg = None

    if isinstance(cfg, dict):
        if "push_generic_preview" in cfg:
            return bool(cfg.get("push_generic_preview"))
        if "generic_preview" in cfg:
            return bool(cfg.get("generic_preview"))
        mode = cfg.get("push_preview_mode") or cfg.get("preview_mode")
        if isinstance(mode, str) and mode.strip():
            return mode.strip().lower() != "detailed"

    return True


def _record_focus_suppressed_push(
    title: str,
    body: str,
    *,
    now: Optional[datetime] = None,
) -> None:
    """Record a non-urgent push held during an active Focus Timer (fail-open)."""
    try:
        from services import focus_session

        if focus_session.is_focus_active(now=now):
            focus_session.record_suppressed("notification", title, body, now=now)
    except Exception:
        pass


def is_in_quiet_hours(
    now: Optional[datetime] = None,
    settings: Optional[dict] = None,
) -> bool:
    """Return True when ``now`` falls inside the configured quiet hours window
    or an active Focus Timer session.

    Supports both daytime ranges (for example 09:00 to 17:00) and overnight
    wraparound ranges (for example 22:00 to 07:00) using a half-open [start, end)
    interval so notifications resume promptly at the end minute. Returns False
    when quiet hours are disabled or start/end values are invalid and no Focus
    Timer is active.
    """
    try:
        from services import focus_session

        if focus_session.is_focus_active(now=now):
            return True
    except Exception:
        pass

    if settings is None:
        try:
            from services.settings_store import settings_store

            settings = settings_store.load()
        except Exception:
            return False

    if not isinstance(settings, dict):
        return False

    if "quiet_hours_enabled" in settings:
        enabled = bool(settings.get("quiet_hours_enabled"))
    elif "quiet_hours" in settings:
        enabled = bool(settings.get("quiet_hours"))
    else:
        return False

    if not enabled:
        return False

    start_min = _parse_hhmm(settings.get("quiet_hours_start"))
    end_min = _parse_hhmm(settings.get("quiet_hours_end"))
    if start_min is None or end_min is None or start_min == end_min:
        return False

    current = now if now is not None else datetime.now()
    current_min = current.hour * 60 + current.minute

    if start_min < end_min:
        return start_min <= current_min < end_min
    return current_min >= start_min or current_min < end_min


class PushService:
    """Manages VAPID keys and push subscriptions for Web Push."""

    def __init__(self) -> None:
        self._dedup_lock = threading.Lock()
        self._recent_pushes: dict[tuple[str, str, str], float] = {}
        self._dedup_window_s: float = PUSH_DEDUP_WINDOW_S

    def _ensure_dir(self) -> None:
        MYOS_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # VAPID key management
    # ------------------------------------------------------------------

    def get_vapid_keys(self) -> dict:
        """Return the VAPID key pair, generating on first call."""
        self._ensure_dir()
        if VAPID_KEYS_FILE.exists():
            try:
                keys = json.loads(VAPID_KEYS_FILE.read_text())
                if keys.get("public") and keys.get("private"):
                    return keys
            except (json.JSONDecodeError, OSError):
                pass
        return self._generate_vapid_keys()

    def get_public_key(self) -> str:
        """Return just the public VAPID key for the browser."""
        return self.get_vapid_keys()["public"]

    def _generate_vapid_keys(self) -> dict:
        """Generate a new VAPID key pair and persist it."""
        try:
            from py_vapid import Vapid

            vapid = Vapid()
            vapid.generate_keys()
            raw_private = vapid.private_pem()
            raw_public = vapid.public_key
            # py_vapid stores keys in PEM, we need the URL-safe base64
            # applicationServerKey for the browser. Decode the public key
            # from the Vapid instance directly.
            import base64
            pub_raw = vapid.public_key.public_bytes(
                encoding=__import__("cryptography.hazmat.primitives.serialization", fromlist=["Encoding"]).Encoding.X962,
                format=__import__("cryptography.hazmat.primitives.serialization", fromlist=["PublicFormat"]).PublicFormat.UncompressedPoint,
            )
            public_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b"=").decode()
            private_b64 = base64.urlsafe_b64encode(
                vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
            ).rstrip(b"=").decode()
            keys = {"public": public_b64, "private": private_b64}
        except ImportError:
            # Fall back to cryptography package directly
            keys = self._generate_vapid_keys_crypto()

        self._ensure_dir()
        atomic_write_text(VAPID_KEYS_FILE, json.dumps(keys, indent=2), mode=SECRET_FILE_MODE)
        return keys

    def _generate_vapid_keys_crypto(self) -> dict:
        """Generate VAPID keys using the cryptography package."""
        import base64
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization

        private_key = ec.generate_private_key(ec.SECP256R1())

        # Public key in uncompressed point format (65 bytes)
        pub_bytes = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.X962,
            format=serialization.PublicFormat.UncompressedPoint,
        )
        public_b64 = base64.urlsafe_b64encode(pub_bytes).rstrip(b"=").decode()

        # Private key as raw 32-byte integer
        priv_numbers = private_key.private_numbers()
        priv_bytes = priv_numbers.private_value.to_bytes(32, "big")
        private_b64 = base64.urlsafe_b64encode(priv_bytes).rstrip(b"=").decode()

        return {"public": public_b64, "private": private_b64}

    # ------------------------------------------------------------------
    # Subscription management
    # ------------------------------------------------------------------

    def _load_subscriptions(self) -> list[dict]:
        self._ensure_dir()
        if not SUBSCRIPTIONS_FILE.exists():
            return []
        try:
            data = json.loads(SUBSCRIPTIONS_FILE.read_text())
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def _save_subscriptions(self, subs: list[dict]) -> None:
        self._ensure_dir()
        atomic_write_text(SUBSCRIPTIONS_FILE, json.dumps(subs, indent=2), mode=SECRET_FILE_MODE)

    def add_subscription(self, subscription: dict) -> None:
        """Save a push subscription, deduplicating by endpoint.

        Preserves optional ``device_id`` and ``device_label`` metadata and
        automatically attaches the paired remote device identity from
        ``REMOTE_REQUEST_CTX`` when called from a paired remote device.
        """
        enriched = enrich_subscription_metadata(subscription)
        subs = self._load_subscriptions()
        endpoint = enriched.get("endpoint", "")
        # Replace existing subscription with same endpoint
        subs = [s for s in subs if s.get("endpoint") != endpoint]
        subs.append(enriched)
        self._save_subscriptions(subs)

    def save_subscription(self, subscription: dict) -> None:
        """Backward-compatible alias for ``add_subscription``."""
        self.add_subscription(subscription)

    def remove_subscription(self, endpoint: str) -> bool:
        """Remove a subscription by endpoint. Returns True if found."""
        subs = self._load_subscriptions()
        original = len(subs)
        subs = [s for s in subs if s.get("endpoint") != endpoint]
        if len(subs) < original:
            self._save_subscriptions(subs)
            return True
        return False

    def remove_subscriptions_for_device(self, device_id: str) -> int:
        """Remove all push subscriptions belonging to ``device_id``.

        Returns the number of subscriptions removed.
        """
        target = (device_id or "").strip()
        if not target:
            return 0
        subs = self._load_subscriptions()
        remaining = [s for s in subs if (s.get("device_id") or "").strip() != target]
        removed = len(subs) - len(remaining)
        if removed > 0:
            self._save_subscriptions(remaining)
        return removed

    def list_subscriptions(self) -> list[dict]:
        """Return all stored subscriptions."""
        return self._load_subscriptions()

    # ------------------------------------------------------------------
    # Sending push notifications
    # ------------------------------------------------------------------

    def clear_dedup_cache(self) -> None:
        """Clear the short-window burst deduplication cache."""
        with self._dedup_lock:
            self._recent_pushes.clear()

    def _should_dedup(self, title: str, body: str, tag: str, urgent: bool) -> bool:
        """Return True if an identical non-urgent push was sent within the window."""
        if urgent:
            return False
        now_mono = time.monotonic()
        cutoff = now_mono - self._dedup_window_s
        key = (title, body, tag)
        with self._dedup_lock:
            expired = [k for k, ts in self._recent_pushes.items() if ts <= cutoff]
            for k in expired:
                self._recent_pushes.pop(k, None)
            if key in self._recent_pushes:
                return True
            if len(self._recent_pushes) >= _PUSH_DEDUP_MAX_ENTRIES:
                oldest_key = min(self._recent_pushes.items(), key=lambda item: item[1])[0]
                self._recent_pushes.pop(oldest_key, None)
            self._recent_pushes[key] = now_mono
            return False

    def send_to_all(
        self,
        title: str,
        body: str,
        url: Optional[str] = None,
        tag: Optional[str] = None,
        *,
        urgent: bool = False,
        respect_quiet_hours: bool = False,
        generic_preview: Optional[bool] = None,
        now: Optional[datetime] = None,
        settings: Optional[dict] = None,
    ) -> int:
        """Send a push notification to all subscriptions.

        Returns the number of successfully delivered pushes.
        Silently removes subscriptions that return 404/410 (unsubscribed).
        """
        if _external_dispatch_disabled():
            return 0

        if respect_quiet_hours and not urgent and is_in_quiet_hours(now=now, settings=settings):
            _record_focus_suppressed_push(title=title, body=body, now=now)
            return 0

        subs = self._load_subscriptions()
        if not subs:
            return 0

        keys = self.get_vapid_keys()
        resolved_generic_preview = _resolve_generic_preview(
            generic_preview=generic_preview,
            settings=settings,
        )
        payload = json.dumps({
            "title": title,
            "body": body,
            "url": url or "/",
            "tag": tag or "yourOS",
            "genericPreview": resolved_generic_preview,
        })

        delivered = 0
        stale_endpoints: list[str] = []

        try:
            from pywebpush import webpush, WebPushException
        except ImportError:
            logger.warning(
                "pywebpush not installed, cannot send push notifications. "
                "Install with: pip install pywebpush"
            )
            return 0

        vapid_subject = _get_vapid_subject()

        for sub in subs:
            webpush_sub = {
                k: v for k, v in sub.items()
                if k in ("endpoint", "keys", "expirationTime")
            }
            try:
                webpush(
                    subscription_info=webpush_sub,
                    data=payload,
                    vapid_private_key=keys["private"],
                    vapid_claims={"sub": vapid_subject},
                    timeout=PUSH_HTTP_TIMEOUT_S,
                )
                delivered += 1
            except WebPushException as e:
                # 404 or 410 means the subscription is gone
                if hasattr(e, "response") and e.response is not None:
                    status = getattr(e.response, "status_code", 0)
                    if status in (404, 410):
                        stale_endpoints.append(sub.get("endpoint", ""))
                        continue
                logger.debug("Push failed for %s: %s", sub.get("endpoint", "?"), e)
            except Exception as e:
                logger.debug("Push failed for %s: %s", sub.get("endpoint", "?"), e)

        # Clean up stale subscriptions
        if stale_endpoints:
            subs = [s for s in subs if s.get("endpoint") not in stale_endpoints]
            self._save_subscriptions(subs)

        return delivered

    def dispatch_to_all(
        self,
        title: str,
        body: str,
        url: Optional[str] = "/",
        tag: Optional[str] = "yourOS",
        urgent: bool = False,
        *,
        respect_quiet_hours: bool = True,
        generic_preview: Optional[bool] = None,
        now: Optional[datetime] = None,
        settings: Optional[dict] = None,
    ) -> Optional[Future]:
        """Queue a non-blocking background Web Push delivery.

        Enforces quiet hours (unless urgent=True or respect_quiet_hours=False)
        and skips identical non-urgent bursts within PUSH_DEDUP_WINDOW_S.
        Never raises and returns immediately so callers never stall the event loop.
        """
        try:
            if _external_dispatch_disabled():
                return None

            if respect_quiet_hours and not urgent and is_in_quiet_hours(now=now, settings=settings):
                _record_focus_suppressed_push(title=title, body=body, now=now)
                return None

            effective_tag = tag or "yourOS"
            if self._should_dedup(title, body, effective_tag, urgent):
                return None

            resolved_generic_preview = _resolve_generic_preview(
                generic_preview=generic_preview,
                settings=settings,
            )

            def _deliver() -> int:
                try:
                    return self.send_to_all(
                        title=title,
                        body=body,
                        url=url or "/",
                        tag=effective_tag,
                        urgent=urgent,
                        respect_quiet_hours=False,
                        generic_preview=resolved_generic_preview,
                    )
                except Exception as exc:
                    logger.debug("Background push dispatch failed: %s", exc)
                    return 0

            return _get_push_executor().submit(_deliver)
        except Exception as exc:
            logger.debug("Failed to enqueue push dispatch: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Balanced urgent vs. quiet-hours notification helpers
    # ------------------------------------------------------------------

    def notify_approval_required(
        self,
        summary: str,
        approval_id: str,
        *,
        respect_quiet_hours: bool = False,
        generic_preview: Optional[bool] = None,
        now: Optional[datetime] = None,
        settings: Optional[dict] = None,
    ) -> Optional[Future]:
        """Dispatch an approval-required push notification.

        Urgent and immediate by default; callers may opt into respecting quiet
        hours by passing ``respect_quiet_hours=True``.
        """
        title = "Approval needed"
        body = (summary or "").strip() or "An action is waiting for your approval."
        if respect_quiet_hours and is_in_quiet_hours(now=now, settings=settings):
            _record_focus_suppressed_push(title=title, body=body, now=now)
            return None
        clean_id = (approval_id or "").strip()
        url = f"/approvals/{clean_id}" if clean_id else "/approvals"
        tag = f"approval:{clean_id}" if clean_id else "approval_needed"
        return self.dispatch_to_all(
            title=title,
            body=body,
            url=url,
            tag=tag,
            urgent=True,
            respect_quiet_hours=respect_quiet_hours,
            generic_preview=generic_preview,
            now=now,
            settings=settings,
        )

    def notify_agent_question(
        self,
        agent_label: str,
        *,
        url: str = "/agents",
        generic_preview: Optional[bool] = None,
        now: Optional[datetime] = None,
        settings: Optional[dict] = None,
    ) -> Optional[Future]:
        """Dispatch an urgent push when an agent asks the user a question."""
        label = (agent_label or "").strip() or "An agent"
        return self.dispatch_to_all(
            title="Agent needs your input",
            body=f"{label} has a question for you.",
            url=url or "/agents",
            tag="agent_question",
            urgent=True,
            respect_quiet_hours=False,
            generic_preview=generic_preview,
            now=now,
            settings=settings,
        )

    def notify_agent_failed(
        self,
        agent_label: str,
        *,
        url: str = "/agents",
        generic_preview: Optional[bool] = None,
        now: Optional[datetime] = None,
        settings: Optional[dict] = None,
    ) -> Optional[Future]:
        """Dispatch an urgent push when an agent run fails."""
        label = (agent_label or "").strip() or "An agent"
        return self.dispatch_to_all(
            title="Agent run failed",
            body=f"{label} stopped with an error.",
            url=url or "/agents",
            tag="agent_failed",
            urgent=True,
            respect_quiet_hours=False,
            generic_preview=generic_preview,
            now=now,
            settings=settings,
        )

    def notify_agent_completed(
        self,
        agent_label: str,
        *,
        url: str = "/agents",
        generic_preview: Optional[bool] = None,
        now: Optional[datetime] = None,
        settings: Optional[dict] = None,
    ) -> Optional[Future]:
        """Dispatch a non-urgent push when an agent run completes.

        Always respects quiet hours so finished background runs do not wake
        users at night.
        """
        label = (agent_label or "").strip() or "An agent"
        return self.dispatch_to_all(
            title="Agent finished",
            body=f"{label} completed its run.",
            url=url or "/agents",
            tag="agent_completed",
            urgent=False,
            respect_quiet_hours=True,
            generic_preview=generic_preview,
            now=now,
            settings=settings,
        )


push_service = PushService()


def notify_approval_required(
    summary: str,
    approval_id: str,
    *,
    respect_quiet_hours: bool = False,
    generic_preview: Optional[bool] = None,
    now: Optional[datetime] = None,
    settings: Optional[dict] = None,
) -> Optional[Future]:
    """Module-level wrapper for ``push_service.notify_approval_required``."""
    return push_service.notify_approval_required(
        summary,
        approval_id,
        respect_quiet_hours=respect_quiet_hours,
        generic_preview=generic_preview,
        now=now,
        settings=settings,
    )


def notify_agent_question(
    agent_label: str,
    *,
    url: str = "/agents",
    generic_preview: Optional[bool] = None,
    now: Optional[datetime] = None,
    settings: Optional[dict] = None,
) -> Optional[Future]:
    """Module-level wrapper for ``push_service.notify_agent_question``."""
    return push_service.notify_agent_question(
        agent_label,
        url=url,
        generic_preview=generic_preview,
        now=now,
        settings=settings,
    )


def notify_agent_failed(
    agent_label: str,
    *,
    url: str = "/agents",
    generic_preview: Optional[bool] = None,
    now: Optional[datetime] = None,
    settings: Optional[dict] = None,
) -> Optional[Future]:
    """Module-level wrapper for ``push_service.notify_agent_failed``."""
    return push_service.notify_agent_failed(
        agent_label,
        url=url,
        generic_preview=generic_preview,
        now=now,
        settings=settings,
    )


def notify_agent_completed(
    agent_label: str,
    *,
    url: str = "/agents",
    generic_preview: Optional[bool] = None,
    now: Optional[datetime] = None,
    settings: Optional[dict] = None,
) -> Optional[Future]:
    """Module-level wrapper for ``push_service.notify_agent_completed``."""
    return push_service.notify_agent_completed(
        agent_label,
        url=url,
        generic_preview=generic_preview,
        now=now,
        settings=settings,
    )
