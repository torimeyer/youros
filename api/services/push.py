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
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit
from services.atomic_io import (
    SECRET_FILE_MODE,
    atomic_write_json,
    atomic_write_text,
    exclusive_file_lock,
    locked_json_load,
)
from services.youros_paths import data_path, youros_home

MYOS_DIR = youros_home()
VAPID_KEYS_FILE = MYOS_DIR / "vapid_keys.json"
SUBSCRIPTIONS_FILE = MYOS_DIR / "push_subscriptions.json"

DEFAULT_VAPID_SUBJECT = "mailto:hi@getyouros.com"
DEFAULT_APNS_RELAY_URL = "https://push.getyouros.com"
APNS_ALLOWED_EVENT_TYPES = frozenset(
    {
        "approval_needed",
        "agent_done",
        "agent_error",
        "agent_attention",
        "test",
    }
)
APNS_ALLOWED_ENVIRONMENTS = frozenset({"sandbox", "production"})
_APNS_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{32,256}$")
PUSH_HTTP_TIMEOUT_S = 10
PUSH_DEDUP_WINDOW_S = 5.0
_PUSH_DEDUP_MAX_ENTRIES = 256
_PUSH_EXECUTOR_MAX_WORKERS = 2
DECISION_ALERTS_MAX_ENTRIES = 1000

logger = logging.getLogger(__name__)

_PUSH_EXECUTOR_LOCK = threading.Lock()
_PUSH_EXECUTOR: Optional[ThreadPoolExecutor] = None
_DECISION_ALERTS_LOCK = threading.Lock()


def record_decision_alert_once(decision_id: str) -> bool:
    """Atomically record ``decision_id`` in ``decision_alerts.json`` once.

    Returns ``True`` the first time ``decision_id`` is seen and ``False`` on all
    subsequent calls (even across reconnects and process restarts) while still
    within the bounded history cap.
    """
    clean_id = (decision_id or "").strip() if isinstance(decision_id, str) else ""
    if not clean_id:
        return False
    store_path = data_path("decision_alerts.json")
    lock_path = data_path("decision_alerts.json.lock")
    cap = max(1, int(DECISION_ALERTS_MAX_ENTRIES))

    with _DECISION_ALERTS_LOCK:
        with exclusive_file_lock(lock_path):
            raw = locked_json_load(store_path, lambda: {"decisions": []})
            raw_list = raw.get("decisions") if isinstance(raw, dict) else []
            if not isinstance(raw_list, list):
                raw_list = []

            entries: list[dict[str, str]] = []
            seen_ids: set[str] = set()
            for item in raw_list:
                if isinstance(item, dict):
                    did = str(item.get("decision_id") or "").strip()
                    ts = str(item.get("recorded_at") or "").strip()
                elif isinstance(item, str):
                    did = item.strip()
                    ts = ""
                else:
                    continue
                if did and did not in seen_ids:
                    seen_ids.add(did)
                    entries.append({"decision_id": did, "recorded_at": ts})

            if clean_id in seen_ids:
                return False

            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            entries.append({"decision_id": clean_id, "recorded_at": now_iso})
            if len(entries) > cap:
                entries = entries[-cap:]

            atomic_write_json(store_path, {"decisions": entries}, mode=SECRET_FILE_MODE)
            return True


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


def validate_apns_token(raw_token: str) -> str:
    """Validate and normalize an APNs hex device token (32 to 256 hex chars)."""
    if not isinstance(raw_token, str):
        raise ValueError("Invalid apns_token: must be a hex string (32 to 256 characters)")
    cleaned = raw_token.strip()
    if not _APNS_TOKEN_RE.match(cleaned):
        raise ValueError("Invalid apns_token: must be 32 to 256 hexadecimal characters")
    return cleaned.lower()


def validate_apns_relay_url(raw_url: Optional[str] = None) -> str:
    """Validate an HTTPS APNs relay base URL, defaulting to YOUROS_APNS_RELAY_URL."""
    candidate = (raw_url or "").strip() if isinstance(raw_url, str) else ""
    if not candidate:
        candidate = (
            os.environ.get("YOUROS_APNS_RELAY_URL", DEFAULT_APNS_RELAY_URL).strip()
            or DEFAULT_APNS_RELAY_URL
        )
    if any(ch.isspace() for ch in candidate):
        raise ValueError("Invalid relay_url: must be a valid https:// URL")
    parsed = urlsplit(candidate)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Invalid relay_url: must use https:// with a valid host")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Invalid relay_url: credentials, query, and fragments are not allowed")
    return candidate.rstrip("/")


def get_apns_relay_url() -> str:
    """Return the Mac's trusted configured APNs relay base URL."""
    return validate_apns_relay_url(None)


def map_to_apns_event_type(tag: Optional[str], *, urgent: bool = False) -> str:
    """Map notification tag/category and urgency to a strict fixed APNs event_type.

    Never passes free-form text, titles, bodies, or URLs to the APNs relay.
    Reserves ``agent_done`` for completed agent notifications; reminders,
    briefings, Jira/Confluence, app updates, and general notifications map to
    ``agent_attention``.
    """
    norm = (tag or "").strip().lower()
    if norm == "test":
        return "test"
    if (
        norm in ("approval", "approval_needed", "approval_required")
        or norm.startswith("approval:")
        or norm.startswith("tool_approval")
    ):
        return "approval_needed"
    if norm in ("agent_error", "agent_failed", "error") or "failed" in norm or "error" in norm:
        return "agent_error"
    if norm in (
        "agent_attention",
        "agent_question",
        "agent_input",
        "agent_needs_input",
        "question",
        "attention",
        "needs_input",
        "urgent",
        "reminder",
        "briefing",
        "jira_update",
        "confluence_update",
        "upgrade",
        "sync",
        "task_overdue",
    ):
        return "agent_attention"
    if (
        norm
        in (
            "agent",
            "agent_done",
            "agent_complete",
            "agent_completed",
            "agent_finished",
            "spec_complete",
        )
        or "complete" in norm
        or "done" in norm
        or "finished" in norm
    ):
        return "agent_done"
    return "agent_attention"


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


def _is_remote_device_eligible(device_id: Optional[str]) -> bool:
    """Return True for local subscriptions or active remote devices with interact/control permission."""
    cleaned = (device_id or "").strip()
    if not cleaned or cleaned == "local":
        return True
    try:
        from services.remote_access import remote_access_service

        return bool(remote_access_service.is_device_push_eligible(cleaned))
    except Exception:
        return False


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
        self._store_lock = threading.RLock()
        self._dedup_lock = threading.Lock()
        self._recent_pushes: dict[tuple[str, str, str], float] = {}
        self._dedup_window_s: float = PUSH_DEDUP_WINDOW_S

    def _ensure_dir(self) -> None:
        MYOS_DIR.mkdir(parents=True, exist_ok=True)

    def _subscriptions_path(self) -> Path:
        return SUBSCRIPTIONS_FILE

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
    # Subscription management (Web Push + separate APNs store)
    # ------------------------------------------------------------------

    def _load_store(self) -> dict[str, list[dict]]:
        self._ensure_dir()
        path = self._subscriptions_path()
        if not path.exists():
            return {"subscriptions": [], "apns_subscriptions": []}
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return {"subscriptions": [], "apns_subscriptions": []}
        if isinstance(data, list):
            return {"subscriptions": data, "apns_subscriptions": []}
        if isinstance(data, dict):
            subs = data.get("subscriptions")
            apns = data.get("apns_subscriptions")
            return {
                "subscriptions": subs if isinstance(subs, list) else [],
                "apns_subscriptions": apns if isinstance(apns, list) else [],
            }
        return {"subscriptions": [], "apns_subscriptions": []}

    def _save_store(self, store: dict[str, list[dict]]) -> None:
        self._ensure_dir()
        payload = {
            "subscriptions": store.get("subscriptions", []),
            "apns_subscriptions": store.get("apns_subscriptions", []),
        }
        atomic_write_text(
            self._subscriptions_path(),
            json.dumps(payload, indent=2),
            mode=SECRET_FILE_MODE,
        )

    def _load_subscriptions(self) -> list[dict]:
        with self._store_lock:
            return list(self._load_store()["subscriptions"])

    def _save_subscriptions(self, subs: list[dict]) -> None:
        with self._store_lock:
            store = self._load_store()
            store["subscriptions"] = list(subs)
            self._save_store(store)

    def _load_apns_subscriptions(self) -> list[dict]:
        if (
            type(self)._load_subscriptions is not PushService._load_subscriptions
            and type(self)._load_apns_subscriptions is PushService._load_apns_subscriptions
            and type(self)._subscriptions_path is PushService._subscriptions_path
        ):
            # Legacy test subclasses that override only _load_subscriptions must not
            # read the real ~/.youros/push_subscriptions.json on disk.
            return []
        with self._store_lock:
            return list(self._load_store()["apns_subscriptions"])

    def _save_apns_subscriptions(self, apns_subs: list[dict]) -> None:
        with self._store_lock:
            store = self._load_store()
            store["apns_subscriptions"] = list(apns_subs)
            self._save_store(store)

    def add_subscription(self, subscription: dict) -> None:
        """Save a push subscription, deduplicating by endpoint.

        Preserves optional ``device_id`` and ``device_label`` metadata and
        automatically attaches the paired remote device identity from
        ``REMOTE_REQUEST_CTX`` when called from a paired remote device.
        """
        enriched = enrich_subscription_metadata(subscription)
        with self._store_lock:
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
        with self._store_lock:
            subs = self._load_subscriptions()
            original = len(subs)
            subs = [s for s in subs if s.get("endpoint") != endpoint]
            if len(subs) < original:
                self._save_subscriptions(subs)
                return True
            return False

    def register_apns(
        self,
        apns_token: str,
        relay_token: str,
        *,
        environment: str = "production",
        device_id: Optional[str] = None,
        device_label: Optional[str] = None,
    ) -> dict:
        """Save or update an APNs relay registration, deduplicating by ``apns_token`` across devices."""
        norm_token = validate_apns_token(apns_token)
        clean_relay_token = (relay_token or "").strip() if isinstance(relay_token, str) else ""
        if not clean_relay_token:
            raise ValueError("Invalid relay_token: must be a non-empty string")
        clean_env = (environment or "production").strip().lower()
        if clean_env not in APNS_ALLOWED_ENVIRONMENTS:
            raise ValueError("Invalid environment: must be 'sandbox' or 'production'")
        norm_relay_url = get_apns_relay_url()

        remote_id, remote_label = _get_remote_device_metadata()
        if remote_id:
            resolved_device_id = remote_id
        else:
            resolved_device_id = (device_id or "").strip() or "local"

        resolved_label = (device_label or "").strip() or remote_label

        entry: dict = {
            "device_id": resolved_device_id,
            "apns_token": norm_token,
            "relay_token": clean_relay_token,
            "environment": clean_env,
            "relay_url": norm_relay_url,
        }
        if resolved_label:
            entry["device_label"] = resolved_label

        with self._store_lock:
            apns_subs = self._load_apns_subscriptions()
            # Deduplicate strictly by apns_token across all device_ids so re-pairing
            # one physical phone never leaves stale registrations that cause duplicate alerts.
            apns_subs = [
                s
                for s in apns_subs
                if (s.get("apns_token") or "").strip().lower() != norm_token
            ]
            apns_subs.append(entry)
            self._save_apns_subscriptions(apns_subs)
        return entry

    def unregister_apns(
        self,
        apns_token: str,
        *,
        device_id: Optional[str] = None,
    ) -> bool:
        """Remove a single APNs registration matching ``(device_id, apns_token)``."""
        norm_token = (apns_token or "").strip().lower() if isinstance(apns_token, str) else ""
        if not norm_token:
            return False
        remote_id, _remote_label = _get_remote_device_metadata()
        if remote_id:
            target_device_id = remote_id
        else:
            target_device_id = (device_id or "").strip() or "local"

        with self._store_lock:
            apns_subs = self._load_apns_subscriptions()
            remaining = [
                s
                for s in apns_subs
                if not (
                    (s.get("device_id") or "local").strip() == target_device_id
                    and (s.get("apns_token") or "").strip().lower() == norm_token
                )
            ]
            if len(remaining) < len(apns_subs):
                self._save_apns_subscriptions(remaining)
                return True
            return False

    def list_apns_subscriptions(self) -> list[dict]:
        """Return all stored APNs relay registrations."""
        return self._load_apns_subscriptions()

    def remove_subscriptions_for_device(self, device_id: str) -> int:
        """Remove all Web Push and APNs subscriptions belonging to ``device_id``.

        Returns the total number of subscriptions removed.
        """
        target = (device_id or "").strip()
        if not target:
            return 0
        removed = 0
        with self._store_lock:
            subs = self._load_subscriptions()
            remaining_subs = [s for s in subs if (s.get("device_id") or "").strip() != target]
            removed_web = len(subs) - len(remaining_subs)
            if removed_web > 0:
                self._save_subscriptions(remaining_subs)
                removed += removed_web

            apns_subs = self._load_apns_subscriptions()
            remaining_apns = [
                s for s in apns_subs if (s.get("device_id") or "").strip() != target
            ]
            removed_apns = len(apns_subs) - len(remaining_apns)
            if removed_apns > 0:
                self._save_apns_subscriptions(remaining_apns)
                removed += removed_apns
        return removed

    def remove_for_device(self, device_id: str) -> int:
        """Alias for ``remove_subscriptions_for_device`` removing both Web Push and APNs."""
        return self.remove_subscriptions_for_device(device_id)

    def list_subscriptions(self) -> list[dict]:
        """Return all stored Web Push subscriptions."""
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

    def _prune_web_endpoints(self, endpoints: set[str]) -> int:
        """Reload Web Push subscriptions under lock and remove only matching endpoints."""
        if not endpoints:
            return 0
        with self._store_lock:
            current = self._load_subscriptions()
            remaining = [s for s in current if s.get("endpoint") not in endpoints]
            removed = len(current) - len(remaining)
            if removed > 0:
                self._save_subscriptions(remaining)
            return removed

    def _prune_web_entries(self, entries: set[tuple[str, str]]) -> int:
        """Reload Web Push subscriptions under lock and remove only matching (endpoint, device_id) pairs."""
        if not entries:
            return 0
        with self._store_lock:
            current = self._load_subscriptions()
            remaining = [
                s
                for s in current
                if (s.get("endpoint") or "", (s.get("device_id") or "").strip()) not in entries
            ]
            removed = len(current) - len(remaining)
            if removed > 0:
                self._save_subscriptions(remaining)
            return removed

    def _prune_apns_keys(self, keys: set[tuple[str, str]]) -> int:
        """Reload APNs subscriptions under lock and remove only matching (device_id, apns_token) pairs."""
        if not keys:
            return 0
        with self._store_lock:
            current = self._load_apns_subscriptions()
            remaining = [
                s
                for s in current
                if (
                    (s.get("device_id") or "local").strip() or "local",
                    (s.get("apns_token") or "").strip().lower(),
                )
                not in keys
            ]
            removed = len(current) - len(remaining)
            if removed > 0:
                self._save_apns_subscriptions(remaining)
            return removed

    def _send_apns_to_all(
        self,
        apns_subs: list[dict],
        *,
        event_type: str,
    ) -> int:
        """Send a fixed-enum event notification to all APNs relay registrations.

        Independent of pywebpush/VAPID. Strips all private text: ONLY sends
        ``apns_token``, ``event_type``, and ``environment`` to the Mac's own
        configured relay URL. On HTTP 410, prunes ONLY that specific
        ``(device_id, apns_token)`` entry.
        """
        if not apns_subs:
            return 0
        if event_type not in APNS_ALLOWED_EVENT_TYPES:
            event_type = "agent_attention"

        try:
            relay_url = get_apns_relay_url()
        except ValueError as exc:
            logger.warning("Invalid APNs relay URL configuration: %s", exc)
            return 0

        try:
            import httpx
        except ImportError:
            logger.warning("httpx not installed, cannot send APNs notifications.")
            return 0

        delivered = 0
        stale_keys: set[tuple[str, str]] = set()

        with httpx.Client(timeout=PUSH_HTTP_TIMEOUT_S) as http_client:
            for entry in apns_subs:
                token = (entry.get("apns_token") or "").strip().lower()
                relay_token = (entry.get("relay_token") or "").strip()
                device_id = (entry.get("device_id") or "local").strip() or "local"
                env = (entry.get("environment") or "production").strip().lower()
                if env not in APNS_ALLOWED_ENVIRONMENTS:
                    env = "production"
                if not token or not relay_token:
                    continue

                payload = {
                    "apns_token": token,
                    "event_type": event_type,
                    "environment": env,
                }
                try:
                    resp = http_client.post(
                        f"{relay_url}/v1/push",
                        headers={"Authorization": f"Bearer {relay_token}"},
                        json=payload,
                    )
                    if 200 <= resp.status_code < 300:
                        delivered += 1
                    elif resp.status_code == 410:
                        stale_keys.add((device_id, token))
                    else:
                        logger.debug(
                            "APNs relay push returned HTTP %s for device %s",
                            resp.status_code,
                            device_id,
                        )
                except Exception as exc:
                    logger.debug("APNs relay push failed for device %s: %s", device_id, exc)

        if stale_keys:
            self._prune_apns_keys(stale_keys)

        return delivered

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
        decision_id: Optional[str] = None,
    ) -> int:
        """Send a push notification to all Web Push and APNs subscriptions.

        Returns the number of successfully delivered pushes.
        Silently removes subscriptions that return 404/410 (unsubscribed) and
        prunes subscriptions belonging to expired, revoked, or view-only remote
        devices before delivery. APNs dispatch runs independently of browser
        subscriptions and pywebpush.
        """
        if _external_dispatch_disabled():
            return 0

        if respect_quiet_hours and not urgent and is_in_quiet_hours(now=now, settings=settings):
            _record_focus_suppressed_push(title=title, body=body, now=now)
            return 0

        clean_decision_id = (decision_id or "").strip() if isinstance(decision_id, str) else ""
        if clean_decision_id and not record_decision_alert_once(clean_decision_id):
            return 0

        delivered = 0

        # Dispatch APNs registrations independently of Web Push / pywebpush / VAPID
        # so iPhone-only users with zero browser subscriptions still receive alerts.
        apns_subs = self._load_apns_subscriptions()
        if apns_subs:
            eligible_apns: list[dict] = []
            ineligible_apns_keys: set[tuple[str, str]] = set()
            for entry in apns_subs:
                dev_id = (entry.get("device_id") or "").strip()
                if _is_remote_device_eligible(dev_id):
                    eligible_apns.append(entry)
                else:
                    ineligible_apns_keys.add(
                        (
                            dev_id or "local",
                            (entry.get("apns_token") or "").strip().lower(),
                        )
                    )
            if ineligible_apns_keys:
                self._prune_apns_keys(ineligible_apns_keys)
            if eligible_apns:
                delivered += self._send_apns_to_all(
                    eligible_apns,
                    event_type=map_to_apns_event_type(tag, urgent=urgent),
                )

        subs = self._load_subscriptions()
        if not subs:
            return delivered

        eligible_subs: list[dict] = []
        ineligible_web_entries: set[tuple[str, str]] = set()
        for sub in subs:
            dev_id = (sub.get("device_id") or "").strip()
            if _is_remote_device_eligible(dev_id):
                eligible_subs.append(sub)
            else:
                ineligible_web_entries.add((sub.get("endpoint") or "", dev_id))
        if ineligible_web_entries:
            self._prune_web_entries(ineligible_web_entries)
        if not eligible_subs:
            return delivered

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

        stale_endpoints: list[str] = []

        try:
            from pywebpush import webpush, WebPushException
        except ImportError:
            logger.warning(
                "pywebpush not installed, cannot send push notifications. "
                "Install with: pip install pywebpush"
            )
            return delivered

        vapid_subject = _get_vapid_subject()

        for sub in eligible_subs:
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

        # Clean up stale subscriptions by reloading under lock so concurrent
        # revocations or new registrations are never overwritten.
        if stale_endpoints:
            self._prune_web_endpoints(set(stale_endpoints))

        return delivered

    def send_notification(
        self,
        title: str,
        body: str,
        url: Optional[str] = "/",
        tag: Optional[str] = "yourOS",
        *,
        urgent: bool = False,
        respect_quiet_hours: bool = False,
        generic_preview: Optional[bool] = None,
        now: Optional[datetime] = None,
        settings: Optional[dict] = None,
        decision_id: Optional[str] = None,
    ) -> int:
        """Send a notification across eligible devices, deduplicating per ``decision_id`` when provided."""
        return self.send_to_all(
            title=title,
            body=body,
            url=url,
            tag=tag,
            urgent=urgent,
            respect_quiet_hours=respect_quiet_hours,
            generic_preview=generic_preview,
            now=now,
            settings=settings,
            decision_id=decision_id,
        )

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
        decision_id: Optional[str] = None,
    ) -> Optional[Future]:
        """Queue a non-blocking background Web Push delivery.

        Enforces quiet hours (unless urgent=True or respect_quiet_hours=False),
        enforces one alert per persisted ``decision_id`` (even when urgent=True),
        and skips identical non-urgent bursts within PUSH_DEDUP_WINDOW_S.
        Never raises and returns immediately so callers never stall the event loop.
        """
        try:
            if _external_dispatch_disabled():
                return None

            if respect_quiet_hours and not urgent and is_in_quiet_hours(now=now, settings=settings):
                _record_focus_suppressed_push(title=title, body=body, now=now)
                return None

            clean_decision_id = (decision_id or "").strip() if isinstance(decision_id, str) else ""
            if clean_decision_id and not record_decision_alert_once(clean_decision_id):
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
        decision_id: Optional[str] = None,
    ) -> Optional[Future]:
        """Dispatch an approval-required push notification.

        Urgent and immediate by default; callers may opt into respecting quiet
        hours by passing ``respect_quiet_hours=True``. When ``decision_id`` is
        provided, sends at most one alert per unique decision across restarts.
        """
        title = "Approval needed"
        body = (summary or "").strip() or "An action is waiting for your approval."
        if respect_quiet_hours and is_in_quiet_hours(now=now, settings=settings):
            _record_focus_suppressed_push(title=title, body=body, now=now)
            return None
        clean_id = (approval_id or "").strip()
        url = "/"
        tag = f"approval:{clean_id}" if clean_id else "approval_needed"
        dispatch_kwargs: dict = {
            "title": title,
            "body": body,
            "url": url,
            "tag": tag,
            "urgent": True,
            "respect_quiet_hours": respect_quiet_hours,
            "generic_preview": generic_preview,
            "now": now,
            "settings": settings,
        }
        if decision_id is not None:
            dispatch_kwargs["decision_id"] = decision_id
        return self.dispatch_to_all(**dispatch_kwargs)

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
    decision_id: Optional[str] = None,
) -> Optional[Future]:
    """Module-level wrapper for ``push_service.notify_approval_required``."""
    kwargs: dict = {
        "respect_quiet_hours": respect_quiet_hours,
        "generic_preview": generic_preview,
        "now": now,
        "settings": settings,
    }
    if decision_id is not None:
        kwargs["decision_id"] = decision_id
    return push_service.notify_approval_required(summary, approval_id, **kwargs)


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
