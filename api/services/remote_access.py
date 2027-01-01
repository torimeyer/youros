"""Remote access service, paired-device store, and pure-ASGI auth middleware.

Implements Phone Phase B Core:
- Listener tagging (`ListenerTagMiddleware`) so remote auth activates ONLY on
  the dedicated remote listener (`scope["youros_listener"] == "remote"`), never
  by client IP heuristics.
- Minimal unauthenticated pairing surface on the remote listener.
- 6-digit single-use pairing codes (5-minute TTL, rate-limited).
- Paired device persistence in ``youros_home() / "remote_devices.json"`` with
  ``SECRET_FILE_MODE`` (0o600), storing SHA-256 hashes of session secrets.
- Three server-side permission levels (``view``, ``interact``, ``control``)
  enforced via an explicit remote route allowlist.
- CSRF token + exact Origin checks on state-changing remote requests.
- Active remote WebSocket registry with instant close on device revocation.
- ``REMOTE_REQUEST_CTX`` ContextVar for downstream chat/tool gating.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from services.atomic_io import SECRET_FILE_MODE, atomic_write_json, locked_json_load
from services.host_guard import parse_host_header
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_REMOTE_PORT = 8010
SESSION_COOKIE_NAME = "youros_remote_session"
CSRF_HEADER_NAME = "X-YourOS-CSRF"
REMOTE_NATIVE_ORIGIN = "capacitor://localhost"
NATIVE_PROTOCOL_VERSION = 1
MIN_IOS_VERSION = "1.0.0"

VALID_PERMISSIONS = ("view", "interact", "control")
DEFAULT_PERMISSION = "interact"

PAIRING_CODE_TTL_SECONDS = 300  # 5 minutes
PAIRING_MAX_FAILURES = 5
PAIRING_RATE_WINDOW_SECONDS = 300  # 5 minutes
SESSION_TTL_DAYS = 30
WS_TICKET_TTL_SECONDS = 30
_LAST_SEEN_PERSIST_INTERVAL_S = 60.0

_POLICY_VIOLATION = 1008
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_UNAUTH_BODY = b'{"detail":"Authentication required","code":"remote_session_invalid"}'
_REMOTE_AUTH_ERROR_HEADER = (b"x-youros-remote-auth-error", b"invalid_session")
_FORBIDDEN_BODY = b'{"detail":"Forbidden for remote device"}'
_NOT_FOUND_BODY = b'{"detail":"Not Found"}'
_CSRF_BODY = b'{"detail":"Invalid or missing CSRF token"}'
_ORIGIN_BODY = b'{"detail":"Origin not allowed"}'
_DISABLED_BODY = b'{"detail":"Phone access is turned off"}'

# ---------------------------------------------------------------------------
# ContextVar for downstream consumers (chat providers, tool executor)
# ---------------------------------------------------------------------------

_DEFAULT_REMOTE_CTX: dict[str, Any] = {
    "is_remote": False,
    "device_id": None,
    "device_label": None,
    "permission": None,
}

REMOTE_REQUEST_CTX: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "youros_remote_request_ctx",
    default=_DEFAULT_REMOTE_CTX,
)


def get_remote_request_context() -> dict[str, Any]:
    """Return a copy of the current remote request context."""
    return dict(REMOTE_REQUEST_CTX.get())


def is_remote_request() -> bool:
    """Return True if the current request arrived via the remote listener."""
    return bool(REMOTE_REQUEST_CTX.get().get("is_remote"))


def remote_device_id() -> str | None:
    """Return the authenticated remote device_id, or None for local/unauth."""
    val = REMOTE_REQUEST_CTX.get().get("device_id")
    return str(val) if val else None


def remote_device_label() -> str | None:
    """Return the authenticated remote device label, or None for local/unauth."""
    val = REMOTE_REQUEST_CTX.get().get("device_label")
    return str(val) if val else None


def remote_permission() -> str | None:
    """Return the authenticated remote device permission, or None."""
    val = REMOTE_REQUEST_CTX.get().get("permission")
    return str(val) if val else None


def remote_tools_allowed() -> bool:
    """Return True when Mac tool execution is permitted for this request.

    Local Mac requests always return True. Remote requests return True ONLY
    when the paired device has ``control`` permission; ``view`` and ``interact``
    are text-only with Mac tools disabled.
    """
    ctx = REMOTE_REQUEST_CTX.get()
    if not ctx.get("is_remote"):
        return True
    return ctx.get("permission") == "control"


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class RemoteAccessError(Exception):
    """Base error for remote access operations."""


class PairingRateLimitError(RemoteAccessError):
    """Raised when too many failed pairing attempts occur in the window."""

    def __init__(self, retry_after_seconds: int = PAIRING_RATE_WINDOW_SECONDS):
        super().__init__("Too many failed pairing attempts. Please try again later.")
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class InvalidPairingCodeError(RemoteAccessError):
    """Raised when a pairing code is missing, unknown, used, or expired."""


class InvalidPermissionError(RemoteAccessError):
    """Raised when a permission value is not in VALID_PERMISSIONS."""


# ---------------------------------------------------------------------------
# Route Allowlists & Path Safety
# ---------------------------------------------------------------------------

_UNAUTH_EXACT_GET_PATHS = frozenset(
    {
        "/",
        "/index.html",
        "/pair",
        "/manifest.webmanifest",
        "/sw.js",
        "/favicon.svg",
        "/api/health",
        "/api/remote-access/session",
        "/api/remote-access/capabilities",
    }
)

# Strict Mac-only blocklist: NEVER reachable from the remote listener even with
# "control" permission. Prevents a stolen phone from toggling remote access,
# pairing additional devices, changing permissions, or touching internal
# loopback-only engine/control endpoints.
_MAC_ONLY_PATH_PATTERNS = (
    re.compile(r"^/api/remote-access/status/?$"),
    re.compile(r"^/api/remote-access/config/?$"),
    re.compile(r"^/api/remote-access/pairing-code/?$"),
    re.compile(r"^/api/remote-access/devices(?:/.*)?$"),
    re.compile(r"^/api/settings/data/?$"),
    re.compile(r"^/api/engine(?:/.*)?$"),
    re.compile(r"^/api/menubar/maintenance(?:/|$)"),
    re.compile(r"^/api/internal(?:/.*)?$"),
    re.compile(r"^/api/secrets(?:/.*)?$"),
    re.compile(r"^/api/agents/[^/]+/review/(?:override|confirm-requirement)/?$"),
    re.compile(r"^/api/agents/[^/]+/merge-and-reap/?$"),
    re.compile(r"^/api/workflows/(?:runs/)?[^/]+/approve-limit-raise/?$"),
    re.compile(r"^/api/workflows/(?:runs/)?[^/]+/approve-final/?$"),
    re.compile(r"^/api/specs/(?:by-id/)?.+/approve-final/?$"),
    re.compile(r"^/api/damaged-files/start-fresh/?$"),
    re.compile(r"^/api/secret-proxy(?:/.*)?$"),
    re.compile(r"^/api/webhooks(?:/(?!ingest/)[^/]+(?:/test)?)?/?$"),
    re.compile(r"^/api/mcp/install/?$"),
)

_WEBHOOK_INGEST_PATH_RE = re.compile(r"^/api/webhooks/ingest/[A-Za-z0-9_-]+/?$")

_VIEW_GET_PATTERNS = (
    re.compile(r"^/api/health/?$"),
    re.compile(r"^/api/settings/?$"),
    re.compile(r"^/api/events/?$"),
    re.compile(r"^/api/dashboard(?:/.*)?$"),
    re.compile(r"^/api/tasks(?:/[^/]+)?/?$"),
    re.compile(r"^/api/agents(?:/[^/]+)?/?$"),
    re.compile(r"^/api/specs(?:/(?!plans/?$)[^/]+)?/?$"),
    re.compile(r"^/api/specs/by-id/[^/]+/receipts/?$"),
    re.compile(r"^/api/specs/by-id/[^/]+/report/?$"),
    re.compile(r"^/api/specs/by-id/[^/]+/tasks/?$"),
    re.compile(r"^/api/specs/.+/tasks/?$"),
    re.compile(r"^/api/workflows/?$"),
    re.compile(r"^/api/workflows/plan-templates/?$"),
    re.compile(r"^/api/workflows/[^/]+/?$"),
    re.compile(r"^/api/workflows/[^/]+/(?:status|runs)/?$"),
    re.compile(r"^/api/workflows/runs/[^/]+/?$"),
    re.compile(r"^/api/chat/history(?:/.*)?$"),
    re.compile(r"^/api/chat/models/?$"),
    re.compile(r"^/api/notifications/?$"),
    re.compile(r"^/api/notifications/unread/count/?$"),
    re.compile(r"^/api/remote-access/session/?$"),
    re.compile(r"^/api/chat/tool-approvals/pending/?$"),
)

_VIEW_POST_PATTERNS = (
    re.compile(r"^/api/remote-access/logout/?$"),
    re.compile(r"^/api/remote-access/ws-ticket/?$"),
)

_INTERACT_POST_PATTERNS = (
    re.compile(r"^/api/tasks/?$"),
    re.compile(r"^/api/tasks/reorder/?$"),
    re.compile(r"^/api/tasks/[^/]+/close/?$"),
    re.compile(r"^/api/tasks/[^/]+/reopen/?$"),
    re.compile(r"^/api/tasks/[^/]+/shelve/?$"),
    re.compile(r"^/api/tasks/[^/]+/unshelve/?$"),
    re.compile(r"^/api/workflows/[^/]+/(?:pause|stop)/?$"),
    re.compile(r"^/api/workflows/runs/[^/]+/(?:pause|stop)/?$"),
    re.compile(r"^/api/push/subscribe/?$"),
    re.compile(r"^/api/push/unsubscribe/?$"),
    re.compile(r"^/api/push/register-apns/?$"),
    re.compile(r"^/api/push/unregister-apns/?$"),
    re.compile(r"^/api/remote-access/logout/?$"),
    re.compile(r"^/api/remote-access/ws-ticket/?$"),
    re.compile(r"^/api/notifications/[^/]+/read/?$"),
)

_INTERACT_PATCH_PUT_PATTERNS = (
    re.compile(r"^/api/tasks/[^/]+/?$"),
    re.compile(r"^/api/chat/history/?$"),
)

_INTERACT_DELETE_PATTERNS: tuple[re.Pattern[str], ...] = ()

_INTERACT_GET_PATTERNS = (
    re.compile(r"^/api/push/vapid-public-key/?$"),
)

_VIEW_REMOTE_WS_PATHS = frozenset(
    {
        "/api/ws/notifications",
        "/api/ws/dashboard/data",
        "/api/ws/grants/state",
        "/api/ws/locks/state",
    }
)

_INTERACT_REMOTE_WS_PATHS = _VIEW_REMOTE_WS_PATHS | frozenset({"/ws/chat"})

_ALLOWED_REMOTE_WS_PATHS = _INTERACT_REMOTE_WS_PATHS


def _is_safe_path(path: str) -> bool:
    """Reject path traversal or null-byte smuggling."""
    if not path or not path.startswith("/"):
        return False
    if "\x00" in path or "\\" in path or "//" in path:
        return False
    decoded = unquote(path)
    if "\x00" in decoded or "\\" in decoded:
        return False
    segments = decoded.split("/")
    return ".." not in segments and "." not in segments


_REMOTE_BLOCKED_DOC_PATHS = frozenset(
    {
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
    }
)


def is_remote_blocked_doc_path(path: str) -> bool:
    """Return True for FastAPI API-schema/docs paths hidden on the remote listener."""
    normalized = path.rstrip("/") or "/"
    return normalized in _REMOTE_BLOCKED_DOC_PATHS


def _is_spa_or_static_path(path: str) -> bool:
    """Return True for non-/api/ and non-/ws/ frontend SPA page and static asset paths."""
    if is_remote_blocked_doc_path(path):
        return False
    return not (
        path == "/api"
        or path.startswith("/api/")
        or path == "/ws"
        or path.startswith("/ws/")
    )


def is_mac_only_remote_path(path: str) -> bool:
    """Return True if ``path`` is strictly Mac-only and blocked for ALL remote levels."""
    return any(p.match(path) for p in _MAC_ONLY_PATH_PATTERNS)


def is_unauthenticated_remote_route(method: str, path: str) -> bool:
    """Return True ONLY for the unauthenticated pairing/static/SPA shell surface."""
    if not _is_safe_path(path):
        return False
    upper = method.upper()
    if upper == "POST" and path == "/api/remote-access/pair":
        return True
    if upper == "POST" and _WEBHOOK_INGEST_PATH_RE.match(path):
        return True
    if upper != "GET":
        return False
    if path in _UNAUTH_EXACT_GET_PATHS:
        return True
    if _is_spa_or_static_path(path):
        return True
    return False


def is_remote_http_route_allowed(method: str, path: str, permission: str) -> bool:
    """Return True if ``(method, path)`` is allowed for ``permission``."""
    if permission not in VALID_PERMISSIONS:
        return False
    if not _is_safe_path(path):
        return False
    if is_remote_blocked_doc_path(path):
        return False
    if is_mac_only_remote_path(path):
        return False
    upper = method.upper()

    # Public static/SPA GET routes remain accessible when authenticated.
    if upper == "GET" and is_unauthenticated_remote_route("GET", path):
        return True

    # Level 1: view
    if upper == "GET" and any(p.match(path) for p in _VIEW_GET_PATTERNS):
        return True
    if upper == "POST" and any(p.match(path) for p in _VIEW_POST_PATTERNS):
        return True
    if permission == "view":
        return False

    # Level 2: interact
    if upper == "GET" and any(p.match(path) for p in _INTERACT_GET_PATTERNS):
        return True
    if upper == "POST" and any(p.match(path) for p in _INTERACT_POST_PATTERNS):
        return True
    if upper in ("PATCH", "PUT") and any(
        p.match(path) for p in _INTERACT_PATCH_PUT_PATTERNS
    ):
        return True
    if upper == "DELETE" and any(p.match(path) for p in _INTERACT_DELETE_PATTERNS):
        return True
    if permission == "interact":
        return False

    # Level 3: control (Full control): allow all app routes except Mac-only blocklist.
    return True


def is_remote_ws_route_allowed(path: str, permission: str) -> bool:
    """Return True if a remote WebSocket path is allowed for ``permission``."""
    if permission not in VALID_PERMISSIONS:
        return False
    if not _is_safe_path(path):
        return False
    if is_remote_blocked_doc_path(path):
        return False
    if is_mac_only_remote_path(path):
        return False
    if permission == "view":
        return path in _VIEW_REMOTE_WS_PATHS
    if permission == "interact":
        return path in _INTERACT_REMOTE_WS_PATHS
    # Level 3: control: allow all /ws/* and /api/ws/* app WebSockets.
    return path.startswith("/ws/") or path.startswith("/api/ws/")


_REDACTED_PLAN_TOKEN_KEYS = frozenset(
    {
        "token",
        "handoff_token",
        "handoff_tokens",
        "active_tokens",
        "active_handoff_tokens",
        "bearer",
        "bearer_token",
        "token_hash",
        "raw_token",
        "handoff_key",
        "handoff_keys",
        "authorization",
        "token_id",
    }
)

_FOLDER_BASENAME_KEYS = frozenset(
    {
        "repo_path",
        "canonical_repo_path",
        "active_repo_path",
        "worktree_path",
        "worktree_dir",
        "cwd",
        "project_path",
        "root_path",
    }
)

_INLINE_BEARER_RE = re.compile(r"(?i)\bBearer\s+\S+")
_INLINE_HANDOFF_TOKEN_RE = re.compile(r"\byh_[A-Za-z0-9_-]{8,}\b")
_POSIX_HOME_PREFIX_RE = re.compile(r"/(?:Users|home)/[^/\s\"'`:]+/")
_POSIX_BARE_HOME_RE = re.compile(r"/(?:Users|home)/[^/\s\"'`:]+")
_WIN_HOME_PREFIX_RE = re.compile(r"(?i)[A-Za-z]:\\Users\\[^\\\s\"']+\\")
_WIN_BARE_HOME_RE = re.compile(r"(?i)[A-Za-z]:\\Users\\[^\\\s\"']+")
_TILDE_HOME_PREFIX_RE = re.compile(r"(?:^|(?<=[\s\"'=(]))~[\\/]")
_MAC_TEMP_PREFIX_RE = re.compile(r"/(?:private/)?var/folders/[^/\s\"']+/[^/\s\"']+/T/")


def _is_host_folder_path(raw: str) -> bool:
    s = raw.strip()
    if not s:
        return False
    return (
        s.startswith(("/", "~/", "~\\"))
        or s == "~"
        or bool(re.match(r"^[A-Za-z]:[\\/]", s))
    )


def _folder_basename(raw: str) -> str:
    norm = raw.strip().replace("\\", "/").rstrip("/")
    if not norm:
        return ""
    if _is_host_folder_path(raw):
        return norm.rsplit("/", 1)[-1] or norm
    return raw


def _collect_host_roots(node: Any, collected: dict[str, str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            key_low = str(k).strip().lower()
            if key_low in _FOLDER_BASENAME_KEYS and isinstance(v, str) and _is_host_folder_path(v):
                clean_root = v.strip().replace("\\", "/").rstrip("/")
                if clean_root and clean_root != "/":
                    collected[clean_root] = _folder_basename(v)
            elif isinstance(v, (dict, list, tuple)):
                _collect_host_roots(v, collected)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _collect_host_roots(item, collected)


def _scrub_plan_string(text: str, roots: list[tuple[str, str]]) -> str:
    out = _INLINE_BEARER_RE.sub("[REDACTED]", text)
    out = _INLINE_HANDOFF_TOKEN_RE.sub("[REDACTED]", out)
    for root, base in roots:
        if root in out:
            out = out.replace(root + "/", "")
            out = out.replace(root, base)
    out = _MAC_TEMP_PREFIX_RE.sub("", out)
    out = _POSIX_HOME_PREFIX_RE.sub("", out)
    out = _POSIX_BARE_HOME_RE.sub("~", out)
    out = _WIN_HOME_PREFIX_RE.sub("", out)
    out = _WIN_BARE_HOME_RE.sub("~", out)
    out = _TILDE_HOME_PREFIX_RE.sub("", out)
    return out


def _redact_plan_node(node: Any, roots: list[tuple[str, str]]) -> Any:
    if isinstance(node, dict):
        cleaned: dict[str, Any] = {}
        for k, v in node.items():
            key_str = str(k)
            key_low = key_str.strip().lower()
            if key_low in _REDACTED_PLAN_TOKEN_KEYS:
                continue
            if key_low in _FOLDER_BASENAME_KEYS and isinstance(v, str):
                cleaned[key_str] = _scrub_plan_string(_folder_basename(v), roots)
            else:
                cleaned[key_str] = _redact_plan_node(v, roots)
        return cleaned
    if isinstance(node, list):
        return [_redact_plan_node(item, roots) for item in node]
    if isinstance(node, tuple):
        return [_redact_plan_node(item, roots) for item in node]
    if isinstance(node, str):
        return _scrub_plan_string(node, roots)
    return copy.deepcopy(node)


def redact_plan_payload_for_remote(
    payload: dict[str, Any], permission: str | None = None
) -> dict[str, Any]:
    """Strip handoff tokens and scrub private host folder paths for view/interact phones."""
    if not isinstance(payload, dict):
        return copy.deepcopy(payload)
    effective_perm = (
        permission
        if permission is not None
        else (remote_permission() if is_remote_request() else None)
    )
    should_redact = effective_perm in ("view", "interact") or (
        effective_perm is None and is_remote_request()
    )
    if not should_redact:
        return copy.deepcopy(payload)

    roots_map: dict[str, str] = {}
    _collect_host_roots(payload, roots_map)
    ordered_roots = sorted(roots_map.items(), key=lambda pair: len(pair[0]), reverse=True)
    return _redact_plan_node(payload, ordered_roots)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_utc(value: str | None) -> float | None:
    if not value or not isinstance(value, str):
        return None
    try:
        cleaned = value.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        return datetime.fromisoformat(cleaned).timestamp()
    except ValueError:
        return None


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _header(scope: dict[str, Any], name: bytes) -> str | None:
    for key, value in scope.get("headers") or ():
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def parse_bearer_authorization(auth_header: str | None) -> tuple[bool, str | None]:
    """Parse an Authorization header for a Bearer token.

    Returns ``(is_bearer, raw_token)``. When ``is_bearer`` is True (any header
    starting with ``Bearer `` case-insensitively), callers must authenticate
    strictly against ``raw_token`` with zero fallback to session cookies.
    """
    if not auth_header or not isinstance(auth_header, str):
        return False, None
    if len(auth_header) >= 7 and auth_header[:7].lower() == "bearer ":
        token = auth_header[7:].strip()
        return True, (token or None)
    return False, None


def _extract_query_param(scope: dict[str, Any], name: str) -> tuple[bool, str | None]:
    """Return ``(present, value)`` for query parameter ``name`` on an ASGI scope."""
    raw_qs = scope.get("query_string") or b""
    if isinstance(raw_qs, bytes):
        qs = raw_qs.decode("latin-1")
    else:
        qs = str(raw_qs)
    if not qs:
        return False, None
    parsed = parse_qs(qs, keep_blank_values=True)
    if name not in parsed:
        return False, None
    values = parsed[name]
    first = (values[0] if values else "").strip()
    return True, (first or None)


def _is_sse_events_path(path: str) -> bool:
    """Return True when ``path`` targets the SSE events endpoint."""
    return (path.rstrip("/") or "/") == "/api/events"


def _extract_cookie(scope: dict[str, Any], cookie_name: str) -> str | None:
    raw_cookie = _header(scope, b"cookie")
    if not raw_cookie:
        return None
    jar = SimpleCookie()
    try:
        jar.load(raw_cookie)
    except Exception:
        return None
    morsel = jar.get(cookie_name)
    if morsel is None:
        return None
    val = morsel.value.strip()
    return val or None


def _normalize_origin(origin: str, *, allow_capacitor: bool = False) -> str | None:
    cleaned = origin.strip()
    if not cleaned:
        return None
    if allow_capacitor and cleaned.lower() == REMOTE_NATIVE_ORIGIN:
        return REMOTE_NATIVE_ORIGIN
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    host = parsed.hostname
    if not host:
        return None
    host_lower = host.lower()
    port = parsed.port
    default_port = 443 if scheme == "https" else 80
    if ":" in host_lower:
        host_fmt = f"[{host_lower}]"
    else:
        host_fmt = host_lower
    if port is None or port == default_port:
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


def _expected_origins_for_scope(
    scope: dict[str, Any], tailscale_host: str = ""
) -> set[str]:
    """Compute exact allowed Origin values for a remote request scope."""
    expected: set[str] = set()

    forwarded_proto = _header(scope, b"x-forwarded-proto")
    if forwarded_proto:
        proto = forwarded_proto.split(",")[0].strip().lower()
    else:
        raw_scheme = (scope.get("scheme") or "http").lower()
        proto = "https" if raw_scheme in ("https", "wss") else "http"
    if proto not in ("http", "https"):
        proto = "http"

    raw_host = _header(scope, b"host")
    if raw_host:
        parsed_host = parse_host_header(raw_host)
        if parsed_host is not None:
            hostname, port = parsed_host
            host_fmt = f"[{hostname}]" if ":" in hostname else hostname
            candidate = (
                f"{proto}://{host_fmt}:{port}" if port is not None else f"{proto}://{host_fmt}"
            )
            norm = _normalize_origin(candidate)
            if norm:
                expected.add(norm)

    if tailscale_host:
        parsed_ts = parse_host_header(tailscale_host.strip())
        if parsed_ts is not None:
            ts_host, ts_port = parsed_ts
            ts_fmt = f"[{ts_host}]" if ":" in ts_host else ts_host
            ts_origin = (
                f"https://{ts_fmt}:{ts_port}" if ts_port is not None else f"https://{ts_fmt}"
            )
            norm_ts = _normalize_origin(ts_origin)
            if norm_ts:
                expected.add(norm_ts)

    return expected


def _public_device_view(record: dict[str, Any]) -> dict[str, Any]:
    """Return a device dict safe for local management APIs (no secrets)."""
    return {
        "device_id": record.get("device_id", ""),
        "label": record.get("label", ""),
        "permission": record.get("permission", DEFAULT_PERMISSION),
        "created_at": record.get("created_at", ""),
        "last_seen_at": record.get("last_seen_at", ""),
        "expires_at": record.get("expires_at", ""),
        "revoked": bool(record.get("revoked", False)),
    }


def detect_tailscale_status(*, timeout_s: float = 2.0) -> dict[str, Any]:
    """Read-only, fail-safe detection of Tailscale connection state, MagicDNS host, and Funnel.

    Distinguishes ``running``, ``stopped``, ``signed_out``, ``unavailable`` (CLI not installed),
    and ``unknown`` without ever modifying network or Tailscale settings.
    """
    detected_host = ""
    funnel_enabled = False
    tailscale_state = "unknown"

    try:
        proc = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        raw_out = (proc.stdout or "").strip()
        raw_err = (proc.stderr or "").strip()
        combined_low = f"{raw_out}\n{raw_err}".lower()

        parsed_json: dict[str, Any] | None = None
        if raw_out.startswith("{"):
            try:
                loaded = json.loads(raw_out)
                if isinstance(loaded, dict):
                    parsed_json = loaded
            except json.JSONDecodeError:
                parsed_json = None

        if parsed_json is not None:
            backend_state = str(parsed_json.get("BackendState") or "").strip()
            self_node = parsed_json.get("Self")
            dns_name = (
                self_node.get("DNSName") if isinstance(self_node, dict) else ""
            )
            clean_dns = (
                dns_name.strip().rstrip(".")
                if isinstance(dns_name, str) and dns_name.strip()
                else ""
            )

            if backend_state == "Running":
                tailscale_state = "running"
                detected_host = clean_dns
            elif backend_state == "Stopped":
                tailscale_state = "stopped"
            elif backend_state in ("NeedsLogin", "NeedsMachineAuth"):
                tailscale_state = "signed_out"
            elif not backend_state and proc.returncode == 0 and clean_dns:
                tailscale_state = "running"
                detected_host = clean_dns
            elif parsed_json.get("AuthURL") or "logged out" in combined_low or "not logged in" in combined_low:
                tailscale_state = "signed_out"
            elif "stopped" in combined_low or "not running" in combined_low:
                tailscale_state = "stopped"
            else:
                tailscale_state = "unknown"
        else:
            if "logged out" in combined_low or "not logged in" in combined_low or "needslogin" in combined_low:
                tailscale_state = "signed_out"
            elif (
                "tailscaled" in combined_low
                or "is stopped" in combined_low
                or "not running" in combined_low
                or "failed to connect" in combined_low
            ):
                tailscale_state = "stopped"
            else:
                tailscale_state = "unknown"
    except FileNotFoundError:
        tailscale_state = "unavailable"
    except Exception as exc:
        logger.debug("Tailscale status detection skipped: %s", exc)
        tailscale_state = "unknown"

    if tailscale_state == "running":
        try:
            fproc = subprocess.run(
                ["tailscale", "funnel", "status"],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            combined = f"{fproc.stdout or ''}\n{fproc.stderr or ''}".lower()
            if fproc.returncode == 0 and "funnel on" in combined:
                funnel_enabled = True
        except Exception as exc:
            logger.debug("Tailscale funnel status detection skipped: %s", exc)

    return {
        "detected_tailscale_host": detected_host,
        "funnel_enabled": funnel_enabled,
        "tailscale_state": tailscale_state,
    }


def _default_store() -> dict[str, Any]:
    return {
        "config": {
            "enabled": False,
            "port": DEFAULT_REMOTE_PORT,
            "tailscale_host": "",
        },
        "devices": [],
    }


# ---------------------------------------------------------------------------
# RemoteAccessService
# ---------------------------------------------------------------------------


class RemoteAccessService:
    """Manages remote-access config, pairing codes, paired devices, and WS registry."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._lock = threading.RLock()
        self._ws_lock = threading.Lock()
        self._sse_lock = threading.Lock()
        self._clock: Callable[[], float] = clock or time.time
        # Pending single-use pairing codes: code -> metadata dict
        self._pending_codes: dict[str, dict[str, Any]] = {}
        # Single-use short-lived WS/SSE tickets: ticket -> metadata dict
        self._ws_tickets: dict[str, dict[str, Any]] = {}
        # Failed pairing attempt timestamps (epoch floats)
        self._failed_pair_attempts: list[float] = []
        # Active remote WebSockets keyed by device_id
        self._active_ws: dict[str, set[Any]] = {}
        # Active remote SSE cancellation events keyed by device_id -> {event: loop}
        self._active_sse: dict[str, dict[asyncio.Event, asyncio.AbstractEventLoop | None]] = {}
        # Throttle last_seen_at disk writes per device_id
        self._last_seen_persisted: dict[str, float] = {}

    def _now(self) -> float:
        return float(self._clock())

    def _store_path(self) -> Path:
        return youros_home() / "remote_devices.json"

    def _load_store(self) -> dict[str, Any]:
        raw = locked_json_load(self._store_path(), _default_store, lock=self._lock)
        if not isinstance(raw, dict):
            return _default_store()
        cfg = raw.get("config")
        if not isinstance(cfg, dict):
            cfg = {}
        merged_cfg = {
            "enabled": bool(cfg.get("enabled", False)),
            "port": int(cfg.get("port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT),
            "tailscale_host": str(cfg.get("tailscale_host", "") or "").strip(),
        }
        devices = raw.get("devices")
        if not isinstance(devices, list):
            devices = []
        return {"config": merged_cfg, "devices": devices}

    def _save_store(self, data: dict[str, Any]) -> None:
        atomic_write_json(self._store_path(), data, mode=SECRET_FILE_MODE)

    # ------------------------------------------------------------------
    # Config & status
    # ------------------------------------------------------------------

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._load_store()["config"])

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            store = self._load_store()
            now = self._now()
            active_count = 0
            for d in store["devices"]:
                if d.get("revoked"):
                    continue
                exp = _parse_iso_utc(d.get("expires_at"))
                if exp is not None and exp <= now:
                    continue
                active_count += 1
            cfg = store["config"]
            return {
                "enabled": bool(cfg["enabled"]),
                "port": int(cfg["port"]),
                "tailscale_host": cfg["tailscale_host"],
                "device_count": active_count,
            }

    def update_config(
        self,
        *,
        enabled: bool | None = None,
        tailscale_host: str | None = None,
        port: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            store = self._load_store()
            cfg = store["config"]
            if enabled is not None:
                cfg["enabled"] = bool(enabled)
            if tailscale_host is not None:
                cleaned = tailscale_host.strip()
                if cleaned:
                    parsed = parse_host_header(cleaned)
                    if parsed is None:
                        raise ValueError("Invalid tailscale_host value")
                    host_only, host_port = parsed
                    cfg["tailscale_host"] = (
                        f"{host_only}:{host_port}" if host_port is not None else host_only
                    )
                else:
                    cfg["tailscale_host"] = ""
            if port is not None:
                if not (1024 <= int(port) <= 65535):
                    raise ValueError("Port must be between 1024 and 65535")
                cfg["port"] = int(port)
            self._save_store(store)
            status = self.get_status()
        if enabled is False:
            self.revoke_all_tickets()
            self.close_all_sse_streams()
        return status

    # ------------------------------------------------------------------
    # Pairing codes & rate limiting
    # ------------------------------------------------------------------

    def _prune_expired_codes_locked(self, now: float) -> None:
        expired = [
            code
            for code, meta in self._pending_codes.items()
            if meta["expires_at"] <= now
        ]
        for code in expired:
            self._pending_codes.pop(code, None)

    def _prune_failures_locked(self, now: float) -> None:
        cutoff = now - PAIRING_RATE_WINDOW_SECONDS
        self._failed_pair_attempts = [
            ts for ts in self._failed_pair_attempts if ts > cutoff
        ]

    def generate_pairing_code(
        self,
        *,
        label: str = "Phone",
        permission: str = DEFAULT_PERMISSION,
    ) -> dict[str, Any]:
        """Generate a single-use 6-digit numeric pairing code (5-minute TTL)."""
        if permission not in VALID_PERMISSIONS:
            raise InvalidPermissionError(
                f"Invalid permission '{permission}'. Must be one of {VALID_PERMISSIONS}."
            )
        clean_label = (label or "Phone").strip()[:64] or "Phone"
        with self._lock:
            now = self._now()
            self._prune_expired_codes_locked(now)
            # Generate a unique 6-digit numeric code.
            code = f"{secrets.randbelow(1_000_000):06d}"
            while code in self._pending_codes:
                code = f"{secrets.randbelow(1_000_000):06d}"
            expires_at = now + PAIRING_CODE_TTL_SECONDS
            self._pending_codes[code] = {
                "label": clean_label,
                "permission": permission,
                "created_at": now,
                "expires_at": expires_at,
            }
            return {
                "code": code,
                "label": clean_label,
                "permission": permission,
                "created_at": _iso_utc(now),
                "expires_at": _iso_utc(expires_at),
                "ttl_seconds": PAIRING_CODE_TTL_SECONDS,
            }

    def pair_device(
        self,
        code: str,
        *,
        label_override: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Redeem a 6-digit pairing code and create a paired device session.

        Returns ``(device_session_info, raw_session_token)``.
        Raises ``PairingRateLimitError`` (HTTP 429) or ``InvalidPairingCodeError`` (HTTP 401).
        """
        candidate = (code or "").strip()
        with self._lock:
            now = self._now()
            self._prune_failures_locked(now)
            if len(self._failed_pair_attempts) >= PAIRING_MAX_FAILURES:
                oldest = self._failed_pair_attempts[0]
                retry_after = int(max(1, (oldest + PAIRING_RATE_WINDOW_SECONDS) - now))
                raise PairingRateLimitError(retry_after_seconds=retry_after)

            self._prune_expired_codes_locked(now)

            matched_code: str | None = None
            if len(candidate) == 6 and candidate.isascii() and candidate.isdigit():
                for pending_code in list(self._pending_codes.keys()):
                    if hmac.compare_digest(pending_code, candidate):
                        matched_code = pending_code
                        break

            if matched_code is None:
                self._failed_pair_attempts.append(now)
                raise InvalidPairingCodeError("Invalid or expired pairing code")

            meta = self._pending_codes.pop(matched_code)
            raw_token = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(32)
            device_id = f"dev_{secrets.token_hex(8)}"

            final_label = (
                (label_override or "").strip()[:64]
                or meta["label"]
                or "Phone"
            )
            now_iso = _iso_utc(now)
            expires_iso = _iso_utc(now + SESSION_TTL_DAYS * 86400)

            record = {
                "device_id": device_id,
                "label": final_label,
                "permission": meta["permission"],
                "token_hash": _hash_token(raw_token),
                "csrf_token": csrf_token,
                "created_at": now_iso,
                "last_seen_at": now_iso,
                "expires_at": expires_iso,
                "revoked": False,
            }

            store = self._load_store()
            store["devices"].append(record)
            self._save_store(store)
            self._last_seen_persisted[device_id] = now

            session_info = {
                "device_id": device_id,
                "label": final_label,
                "permission": record["permission"],
                "csrf_token": csrf_token,
                "created_at": now_iso,
                "expires_at": expires_iso,
            }
            return session_info, raw_token

    # ------------------------------------------------------------------
    # Session authentication & device management
    # ------------------------------------------------------------------

    def authenticate_session_token(self, raw_token: str | None) -> dict[str, Any] | None:
        """Validate a session cookie token and return internal device session info."""
        if not raw_token or not isinstance(raw_token, str):
            return None
        candidate_hash = _hash_token(raw_token)
        with self._lock:
            store = self._load_store()
            now = self._now()
            matched: dict[str, Any] | None = None
            for record in store["devices"]:
                stored_hash = record.get("token_hash") or ""
                if not stored_hash or record.get("revoked"):
                    continue
                if hmac.compare_digest(stored_hash, candidate_hash):
                    matched = record
                    break
            if matched is None:
                return None

            exp_ts = _parse_iso_utc(matched.get("expires_at"))
            if exp_ts is not None and exp_ts <= now:
                return None

            device_id = matched["device_id"]
            last_persisted = self._last_seen_persisted.get(device_id, 0.0)
            if now - last_persisted >= _LAST_SEEN_PERSIST_INTERVAL_S:
                matched["last_seen_at"] = _iso_utc(now)
                self._save_store(store)
                self._last_seen_persisted[device_id] = now

            return {
                "device_id": device_id,
                "label": matched.get("label", ""),
                "permission": matched.get("permission", DEFAULT_PERMISSION),
                "csrf_token": matched.get("csrf_token", ""),
                "created_at": matched.get("created_at", ""),
                "last_seen_at": matched.get("last_seen_at", ""),
                "expires_at": matched.get("expires_at", ""),
            }

    def list_devices(self) -> list[dict[str, Any]]:
        """List all paired devices without secrets."""
        with self._lock:
            store = self._load_store()
            return [_public_device_view(d) for d in store["devices"]]

    def is_device_push_eligible(self, device_id: str) -> bool:
        """Return True if ``device_id`` exists, is not revoked/expired, and has interact or control permission."""
        target = (device_id or "").strip()
        if not target:
            return False
        with self._lock:
            store = self._load_store()
            now = self._now()
            for record in store["devices"]:
                if record.get("device_id") == target:
                    if record.get("revoked"):
                        return False
                    exp_ts = _parse_iso_utc(record.get("expires_at"))
                    if exp_ts is not None and exp_ts <= now:
                        return False
                    return record.get("permission") in ("interact", "control")
            return False

    async def update_device_permission(
        self, device_id: str, permission: str
    ) -> dict[str, Any] | None:
        """Update a paired device's permission level (view/interact/control) and close live WS."""
        if permission not in VALID_PERMISSIONS:
            raise InvalidPermissionError(
                f"Invalid permission '{permission}'. Must be one of {VALID_PERMISSIONS}."
            )
        updated: dict[str, Any] | None = None
        with self._lock:
            store = self._load_store()
            for record in store["devices"]:
                if record.get("device_id") == device_id:
                    if record.get("revoked"):
                        return None
                    record["permission"] = permission
                    self._save_store(store)
                    updated = _public_device_view(record)
                    break
        if updated is None:
            return None
        self.revoke_tickets_for_device(device_id)
        self.close_device_sse_streams(device_id)
        await self._close_device_websockets(
            device_id, code=_POLICY_VIOLATION, reason="Permission updated"
        )
        if permission == "view":
            self._remove_push_subscriptions_fail_safe(device_id)
        return updated

    # ------------------------------------------------------------------
    # Permission-scoped single-use WS/SSE tickets (30s TTL)
    # ------------------------------------------------------------------

    def _prune_expired_tickets_locked(self, now: float) -> None:
        expired = [
            tok
            for tok, meta in self._ws_tickets.items()
            if meta["expires_at"] <= now
        ]
        for tok in expired:
            self._ws_tickets.pop(tok, None)

    def issue_ws_ticket(
        self,
        *,
        device_id: str,
        permission: str,
        label: str = "",
    ) -> dict[str, Any]:
        """Mint a 30-second single-use ticket scoped to ``(device_id, permission)``."""
        if permission not in VALID_PERMISSIONS:
            raise InvalidPermissionError(
                f"Invalid permission '{permission}'. Must be one of {VALID_PERMISSIONS}."
            )
        with self._lock:
            now = self._now()
            self._prune_expired_tickets_locked(now)
            ticket = secrets.token_urlsafe(32)
            self._ws_tickets[ticket] = {
                "device_id": device_id,
                "permission": permission,
                "label": label,
                "expires_at": now + WS_TICKET_TTL_SECONDS,
            }
            return {
                "ticket": ticket,
                "expires_in": WS_TICKET_TTL_SECONDS,
            }

    def consume_ws_ticket(self, ticket: str | None) -> dict[str, Any] | None:
        """Atomically consume a single-use WS/SSE ticket and return device info."""
        if not ticket or not isinstance(ticket, str):
            return None
        with self._lock:
            now = self._now()
            self._prune_expired_tickets_locked(now)
            meta = self._ws_tickets.pop(ticket, None)
            if meta is None:
                return None
            if meta["expires_at"] <= now:
                return None
            device_id = meta["device_id"]
            # Defense in depth: verify the device still exists, is active, and not expired.
            store = self._load_store()
            matched: dict[str, Any] | None = None
            for record in store["devices"]:
                if record.get("device_id") == device_id:
                    matched = record
                    break
            if matched is None or matched.get("revoked"):
                return None
            exp_ts = _parse_iso_utc(matched.get("expires_at"))
            if exp_ts is not None and exp_ts <= now:
                return None
            return {
                "device_id": device_id,
                "label": meta.get("label") or matched.get("label", ""),
                "permission": meta["permission"],
            }

    def revoke_tickets_for_device(self, device_id: str) -> int:
        """Invalidate all outstanding WS/SSE tickets belonging to ``device_id``."""
        with self._lock:
            to_remove = [
                tok
                for tok, meta in self._ws_tickets.items()
                if meta.get("device_id") == device_id
            ]
            for tok in to_remove:
                self._ws_tickets.pop(tok, None)
            return len(to_remove)

    def revoke_all_tickets(self) -> int:
        """Invalidate all outstanding WS/SSE tickets across all devices."""
        with self._lock:
            count = len(self._ws_tickets)
            self._ws_tickets.clear()
            return count

    # ------------------------------------------------------------------
    # Active SSE stream registry & instant revocation
    # ------------------------------------------------------------------

    def register_remote_sse(
        self, device_id: str, cancel_event: asyncio.Event
    ) -> None:
        """Track an active remote SSE cancellation event for ``device_id``."""
        if not device_id or cancel_event is None:
            return
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._sse_lock:
            bucket = self._active_sse.setdefault(device_id, {})
            bucket[cancel_event] = loop

    def unregister_remote_sse(
        self, device_id: str, cancel_event: asyncio.Event
    ) -> None:
        """Stop tracking a remote SSE cancellation event."""
        if not device_id or cancel_event is None:
            return
        with self._sse_lock:
            bucket = self._active_sse.get(device_id)
            if bucket is not None:
                bucket.pop(cancel_event, None)
                if not bucket:
                    self._active_sse.pop(device_id, None)

    def get_active_remote_sse_count(self, device_id: str | None = None) -> int:
        """Return active remote SSE stream count (for one device or all)."""
        with self._sse_lock:
            if device_id is not None:
                return len(self._active_sse.get(device_id, ()))
            return sum(len(bucket) for bucket in self._active_sse.values())

    @staticmethod
    def _signal_sse_event(
        ev: asyncio.Event, loop: asyncio.AbstractEventLoop | None
    ) -> None:
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                ev.set()
            else:
                loop.call_soon_threadsafe(ev.set)
        else:
            ev.set()

    def close_device_sse_streams(self, device_id: str) -> int:
        """Signal all active SSE streams for ``device_id`` to close immediately."""
        with self._sse_lock:
            entries = list((self._active_sse.pop(device_id, {})).items())
        for ev, loop in entries:
            try:
                self._signal_sse_event(ev, loop)
            except Exception as exc:
                logger.debug("Error closing remote SSE for %s: %s", device_id, exc)
        return len(entries)

    def close_all_sse_streams(self) -> int:
        """Signal all active remote SSE streams across all devices to close."""
        with self._sse_lock:
            entries = [
                item
                for bucket in self._active_sse.values()
                for item in bucket.items()
            ]
            self._active_sse.clear()
        for ev, loop in entries:
            try:
                self._signal_sse_event(ev, loop)
            except Exception as exc:
                logger.debug("Error closing remote SSE stream: %s", exc)
        return len(entries)

    # ------------------------------------------------------------------
    # Active WebSocket registry & instant revocation
    # ------------------------------------------------------------------

    def register_remote_ws(self, device_id: str, ws: Any) -> None:
        """Track an active remote WebSocket connection for ``device_id``."""
        if not device_id or ws is None:
            return
        with self._ws_lock:
            bucket = self._active_ws.setdefault(device_id, set())
            bucket.add(ws)

    def unregister_remote_ws(self, device_id: str, ws: Any) -> None:
        """Stop tracking a remote WebSocket connection."""
        if not device_id or ws is None:
            return
        with self._ws_lock:
            bucket = self._active_ws.get(device_id)
            if bucket is not None:
                bucket.discard(ws)
                if not bucket:
                    self._active_ws.pop(device_id, None)

    def get_active_remote_ws_count(self, device_id: str | None = None) -> int:
        """Return active remote WebSocket count (for one device or all)."""
        with self._ws_lock:
            if device_id is not None:
                return len(self._active_ws.get(device_id, ()))
            return sum(len(s) for s in self._active_ws.values())

    async def _close_device_websockets(
        self, device_id: str, *, code: int = _POLICY_VIOLATION, reason: str = "Device revoked"
    ) -> int:
        with self._ws_lock:
            sockets = list(self._active_ws.pop(device_id, set()))
        closed = 0
        for ws in sockets:
            try:
                await ws.close(code=code, reason=reason)
                closed += 1
            except Exception as exc:
                logger.debug("Error closing revoked WS for %s: %s", device_id, exc)
        return closed

    async def close_all_websockets(
        self, *, code: int = _POLICY_VIOLATION, reason: str = "Phone access turned off"
    ) -> int:
        """Immediately close all active remote WebSocket connections across all devices."""
        with self._ws_lock:
            all_sockets = [
                ws for bucket in self._active_ws.values() for ws in bucket
            ]
            self._active_ws.clear()
        closed = 0
        for ws in all_sockets:
            try:
                await ws.close(code=code, reason=reason)
                closed += 1
            except Exception as exc:
                logger.debug("Error closing remote WS: %s", exc)
        return closed

    def _remove_push_subscriptions_fail_safe(self, device_id: str) -> None:
        try:
            from services.push import push_service

            remover = getattr(push_service, "remove_subscriptions_for_device", None)
            if callable(remover):
                remover(device_id)
        except Exception as exc:
            logger.debug(
                "Fail-safe skip removing push subscriptions for %s: %s",
                device_id,
                exc,
            )

    async def revoke_device(self, device_id: str) -> bool:
        """Revoke a paired device, drop its session, close all WS, and remove push subs."""
        found = False
        with self._lock:
            store = self._load_store()
            for record in store["devices"]:
                if record.get("device_id") == device_id:
                    record["revoked"] = True
                    record["token_hash"] = ""
                    record["csrf_token"] = ""
                    found = True
                    break
            if found:
                self._save_store(store)
                self._last_seen_persisted.pop(device_id, None)

        if not found:
            return False

        self.revoke_tickets_for_device(device_id)
        self.close_device_sse_streams(device_id)
        await self._close_device_websockets(
            device_id, code=_POLICY_VIOLATION, reason="Device revoked"
        )
        self._remove_push_subscriptions_fail_safe(device_id)
        return True

    async def logout_token(self, raw_token: str | None) -> bool:
        """Invalidate the session associated with ``raw_token``."""
        session = self.authenticate_session_token(raw_token)
        if session is None:
            return False
        return await self.revoke_device(session["device_id"])

    def reset_runtime_state(self) -> None:
        """Clear in-memory pairing codes, tickets, rate limits, WS, and SSE registries (for tests)."""
        with self._lock:
            self._pending_codes.clear()
            self._ws_tickets.clear()
            self._failed_pair_attempts.clear()
            self._last_seen_persisted.clear()
        with self._ws_lock:
            self._active_ws.clear()
        with self._sse_lock:
            self._active_sse.clear()


# Singleton instance used by middleware and router
remote_access_service = RemoteAccessService()


def register_remote_ws(device_id: str, ws: Any) -> None:
    """Module-level convenience wrapper for ``remote_access_service.register_remote_ws``."""
    remote_access_service.register_remote_ws(device_id, ws)


def unregister_remote_ws(device_id: str, ws: Any) -> None:
    """Module-level convenience wrapper for ``remote_access_service.unregister_remote_ws``."""
    remote_access_service.unregister_remote_ws(device_id, ws)


def register_remote_sse(device_id: str, cancel_event: asyncio.Event) -> None:
    """Module-level convenience wrapper for ``remote_access_service.register_remote_sse``."""
    remote_access_service.register_remote_sse(device_id, cancel_event)


def unregister_remote_sse(device_id: str, cancel_event: asyncio.Event) -> None:
    """Module-level convenience wrapper for ``remote_access_service.unregister_remote_sse``."""
    remote_access_service.unregister_remote_sse(device_id, cancel_event)


# ---------------------------------------------------------------------------
# Pure-ASGI Middlewares
# ---------------------------------------------------------------------------


class ListenerTagMiddleware:
    """Pure ASGI wrapper that tags every scope with ``scope['youros_listener']``."""

    def __init__(self, app, listener: str = "remote") -> None:
        self.app = app
        self.listener = listener

    async def __call__(self, scope, receive, send) -> None:
        tagged = dict(scope)
        tagged["youros_listener"] = self.listener
        await self.app(tagged, receive, send)


async def _send_json_error(
    send,
    status: int,
    body: bytes,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _reject_websocket(receive, send, reason: str) -> None:
    await receive()
    await send(
        {
            "type": "websocket.close",
            "code": _POLICY_VIOLATION,
            "reason": reason,
        }
    )


class _RemoteWSHandle:
    """Live close handle registered for each authenticated remote WebSocket."""

    def __init__(self, send) -> None:
        self._send = send
        self._task: asyncio.Task[Any] | None = None
        self._closed = False
        self._close_code = _POLICY_VIOLATION
        self._close_event = asyncio.Event()

    def attach_task(self, task: asyncio.Task[Any]) -> None:
        self._task = task

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def close_code(self) -> int:
        return self._close_code

    async def wait_closed(self) -> None:
        await self._close_event.wait()

    async def close(
        self, code: int = _POLICY_VIOLATION, reason: str = "Device revoked"
    ) -> None:
        if self._closed:
            return
        self._closed = True
        self._close_code = code
        self._close_event.set()
        try:
            await self._send(
                {
                    "type": "websocket.close",
                    "code": code,
                    "reason": reason,
                }
            )
        except Exception:
            pass
        if self._task is not None and not self._task.done():
            self._task.cancel()


class RemoteDeviceAuthMiddleware:
    """Pure ASGI auth, allowlist, CSRF, and Origin guard for the remote listener.

    Activates ONLY when ``scope.get("youros_listener") == "remote"``.
    Requests on the local ``:8000`` listener pass straight through untouched.
    """

    def __init__(
        self,
        app,
        service: RemoteAccessService | None = None,
    ) -> None:
        self.app = app
        self.service = service or remote_access_service

    def _is_origin_valid(
        self, scope: dict[str, Any], *, require_origin: bool = False
    ) -> bool:
        raw_origin = _header(scope, b"origin")
        if raw_origin is None:
            return not require_origin
        allow_cap = scope.get("youros_listener") == "remote"
        norm_origin = _normalize_origin(raw_origin, allow_capacitor=allow_cap)
        if norm_origin is None:
            return False
        if allow_cap and norm_origin == REMOTE_NATIVE_ORIGIN:
            return True
        cfg = self.service.get_config()
        expected = _expected_origins_for_scope(
            scope, tailscale_host=cfg.get("tailscale_host", "")
        )
        return norm_origin in expected

    async def __call__(self, scope, receive, send) -> None:
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        # Listener-based gating: local :8000 passes straight through untouched.
        if scope.get("youros_listener") != "remote":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or ""
        if kind == "http" and is_remote_blocked_doc_path(path):
            await _send_json_error(send, 404, _NOT_FOUND_BODY)
            return

        enabled = bool(self.service.get_config().get("enabled", False))

        if not enabled:
            if kind == "websocket":
                await _reject_websocket(receive, send, "Phone access is turned off")
                return
            method = (scope.get("method") or "GET").upper()
            if not _is_safe_path(path):
                await _send_json_error(send, 403, _FORBIDDEN_BODY)
                return
            if method == "GET" and (
                path in ("/api/remote-access/session", "/api/remote-access/capabilities")
                or _is_spa_or_static_path(path)
            ):
                ctx_token = REMOTE_REQUEST_CTX.set(
                    {
                        "is_remote": True,
                        "device_id": None,
                        "device_label": None,
                        "permission": None,
                    }
                )
                try:
                    await self.app(scope, receive, send)
                finally:
                    REMOTE_REQUEST_CTX.reset(ctx_token)
                return
            await _send_json_error(send, 503, _DISABLED_BODY)
            return

        is_bearer, bearer_token = parse_bearer_authorization(
            _header(scope, b"authorization")
        )

        if kind == "websocket":
            has_ticket, ticket_val = _extract_query_param(scope, "ticket")
            if has_ticket:
                device = self.service.consume_ws_ticket(ticket_val)
                auth_mode = "ticket"
            elif is_bearer:
                device = self.service.authenticate_session_token(bearer_token)
                auth_mode = "bearer"
            else:
                raw_cookie = _extract_cookie(scope, SESSION_COOKIE_NAME)
                device = self.service.authenticate_session_token(raw_cookie)
                auth_mode = "cookie"

            if device is None:
                await _reject_websocket(receive, send, "Authentication required")
                return
            if not self._is_origin_valid(
                scope, require_origin=(auth_mode == "cookie")
            ):
                await _reject_websocket(receive, send, "Origin not allowed")
                return
            if not is_remote_ws_route_allowed(path, device["permission"]):
                await _reject_websocket(receive, send, "Forbidden")
                return

            ws_handle = _RemoteWSHandle(send)

            async def guarded_receive():
                if ws_handle.closed:
                    return {
                        "type": "websocket.disconnect",
                        "code": ws_handle.close_code,
                    }
                recv_task = asyncio.create_task(receive())
                close_task = asyncio.create_task(ws_handle.wait_closed())
                _done, pending = await asyncio.wait(
                    {recv_task, close_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                    try:
                        await p
                    except BaseException:
                        pass
                if ws_handle.closed:
                    return {
                        "type": "websocket.disconnect",
                        "code": ws_handle.close_code,
                    }
                return recv_task.result()

            async def guarded_send(message):
                if ws_handle.closed and message.get("type") != "websocket.close":
                    return
                await send(message)

            ctx_token = REMOTE_REQUEST_CTX.set(
                {
                    "is_remote": True,
                    "device_id": device["device_id"],
                    "device_label": device.get("label") or None,
                    "permission": device["permission"],
                }
            )
            self.service.register_remote_ws(device["device_id"], ws_handle)
            app_task = asyncio.create_task(
                self.app(scope, guarded_receive, guarded_send)
            )
            ws_handle.attach_task(app_task)
            try:
                await app_task
            except asyncio.CancelledError:
                if not ws_handle.closed:
                    raise
            finally:
                self.service.unregister_remote_ws(device["device_id"], ws_handle)
                REMOTE_REQUEST_CTX.reset(ctx_token)
            return

        # HTTP scope on remote listener
        method = (scope.get("method") or "GET").upper()

        if not _is_safe_path(path):
            await _send_json_error(send, 403, _FORBIDDEN_BODY)
            return

        # Unauthenticated pairing / session / capabilities / static / SPA shell surface.
        # Checked BEFORE rejecting stale/expired Bearer headers so expired devices can
        # always query /session (returns 200 paired=False), /capabilities, or re-pair
        # via POST /pair without being trapped by an old Authorization header.
        if is_unauthenticated_remote_route(method, path):
            if method in _STATE_CHANGING_METHODS and not self._is_origin_valid(scope):
                await _send_json_error(send, 403, _ORIGIN_BODY)
                return
            if is_bearer:
                # Strict: never fall back to cookie when Bearer header is present.
                device = self.service.authenticate_session_token(bearer_token)
            else:
                raw_cookie = _extract_cookie(scope, SESSION_COOKIE_NAME)
                device = self.service.authenticate_session_token(raw_cookie)
            ctx_val = (
                {
                    "is_remote": True,
                    "device_id": device["device_id"],
                    "device_label": device.get("label") or None,
                    "permission": device["permission"],
                }
                if device is not None
                else {
                    "is_remote": True,
                    "device_id": None,
                    "device_label": None,
                    "permission": None,
                }
            )
            ctx_token = REMOTE_REQUEST_CTX.set(ctx_val)
            try:
                await self.app(scope, receive, send)
            finally:
                REMOTE_REQUEST_CTX.reset(ctx_token)
            return

        # Authenticate protected HTTP request: SSE ticket (GET /api/events only),
        # strict Bearer (zero cookie fallback), or session cookie.
        has_sse_ticket = False
        if method == "GET" and _is_sse_events_path(path):
            has_sse_ticket, sse_ticket_val = _extract_query_param(scope, "ticket")
            if has_sse_ticket:
                device = self.service.consume_ws_ticket(sse_ticket_val)
                if device is None:
                    await _send_json_error(
                        send, 401, _UNAUTH_BODY, [_REMOTE_AUTH_ERROR_HEADER]
                    )
                    return

        if not has_sse_ticket:
            if is_bearer:
                device = self.service.authenticate_session_token(bearer_token)
                if device is None:
                    # Strict rejection: invalid/expired/revoked Bearer NEVER falls back to cookies.
                    await _send_json_error(
                        send, 401, _UNAUTH_BODY, [_REMOTE_AUTH_ERROR_HEADER]
                    )
                    return
            else:
                raw_cookie = _extract_cookie(scope, SESSION_COOKIE_NAME)
                device = self.service.authenticate_session_token(raw_cookie)

        # Everything outside the unauthenticated surface requires a valid session
        if device is None:
            await _send_json_error(
                send, 401, _UNAUTH_BODY, [_REMOTE_AUTH_ERROR_HEADER]
            )
            return

        # Permission-level allowlist / Mac-only blocklist
        if not is_remote_http_route_allowed(method, path, device["permission"]):
            await _send_json_error(send, 403, _FORBIDDEN_BODY)
            return

        # State-changing remote requests require exact Origin (when present) + CSRF header
        if method in _STATE_CHANGING_METHODS:
            if not self._is_origin_valid(scope):
                await _send_json_error(send, 403, _ORIGIN_BODY)
                return
            csrf_header = _header(scope, b"x-youros-csrf") or ""
            expected_csrf = device.get("csrf_token") or ""
            if not expected_csrf or not hmac.compare_digest(csrf_header, expected_csrf):
                await _send_json_error(send, 403, _CSRF_BODY)
                return

        ctx_token = REMOTE_REQUEST_CTX.set(
            {
                "is_remote": True,
                "device_id": device["device_id"],
                "device_label": device.get("label") or None,
                "permission": device["permission"],
            }
        )
        try:
            await self.app(scope, receive, send)
        finally:
            REMOTE_REQUEST_CTX.reset(ctx_token)
