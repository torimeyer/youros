"""Strict Host-header allowlist middleware for HTTP and WebSocket scopes.

Defense against DNS rebinding and Host-header spoofing. A malicious website
whose domain temporarily resolves to 127.0.0.1 can make the user's browser
send requests to the local backend with ``Host: evil.com:8000``; because the
TCP peer is still 127.0.0.1, ``LoopbackGuardMiddleware`` alone cannot stop it.

This pure ASGI middleware checks the ``Host`` header on every HTTP request
and WebSocket handshake before any route code runs:

* Loopback hostnames (``localhost``, ``127.0.0.1``, ``::1``) are allowed on
  any valid numeric port (1..65535) or with no explicit port.
* Additional hostnames are extracted from ``allowed_origins`` (such as
  ``_CORS_ORIGINS`` / ``CORS_ALLOWED_ORIGINS``), optional ``allowed_hosts``,
  and the ``YOUROS_ALLOWED_HOSTS`` comma-separated environment variable.
* ``Host: testserver`` is allowed for genuine in-process
  ``httpx.ASGITransport`` calls (used in production by ``routers/chat.py``)
  and during pytest runs, while real TCP clients sending ``Host: testserver``
  outside pytest are rejected.
* ``Host: testclient`` and ``Host: test`` are allowed only while pytest is
  running (detected via ``PYTEST_CURRENT_TEST``).
* Unrecognized, missing, duplicate, or malformed ``Host`` headers are
  rejected with HTTP 403 JSON ``{"detail":"Host not allowed"}`` or WebSocket
  close code 1008 with reason ``"Host not allowed"``.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
from typing import Any, Iterable
from urllib.parse import urlsplit

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_TESTSERVER_HOST = "testserver"
_PYTEST_ONLY_HOSTS = frozenset({"testclient", "test"})
_ALLOWED_ORIGIN_SCHEMES = frozenset({"http", "https", "ws", "wss"})
_ALLOWED_HOSTS_ENV = "YOUROS_ALLOWED_HOSTS"

_FORBIDDEN_BODY = b'{"detail":"Host not allowed"}'
_POLICY_VIOLATION = 1008
_WS_REJECT_REASON = "Host not allowed"

_FORBIDDEN_HOST_CHARS = frozenset("@/\\?#%,")
_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)


def _running_under_pytest() -> bool:
    """Return True while a pytest test is actively executing."""
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or (
        ("pytest" in sys.modules) and ("PATH" not in os.environ)
    )


def _host_headers(scope: dict[str, Any]) -> list[str]:
    """Return all Host header values decoded as Latin-1."""
    values: list[str] = []
    for key, value in scope.get("headers") or ():
        if key.lower() == b"host":
            values.append(value.decode("latin-1"))
    return values


def _parse_port(port_str: str) -> int | None:
    """Parse a strict TCP port string (1..65535, ASCII digits, no leading zero)."""
    if not port_str or not port_str.isascii() or not port_str.isdigit():
        return None
    if port_str.startswith("0"):
        return None
    port = int(port_str)
    if 1 <= port <= 65535:
        return port
    return None


def parse_host_header(raw_host: str | None) -> tuple[str, int | None] | None:
    """Parse and validate an HTTP Host header into ``(hostname, port)``.

    Returns ``None`` for empty, whitespace-containing, credential-smuggling,
    path-smuggling, malformed IPv6, or out-of-range port values. IPv6 literals
    must be bracketed (for example ``[::1]:8000`` or ``[::1]``) and are
    returned in normalized unbracketed form (``"::1"``).
    """
    if raw_host is None or not raw_host:
        return None

    for ch in raw_host:
        if ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch in _FORBIDDEN_HOST_CHARS:
            return None

    if raw_host.startswith("["):
        close_idx = raw_host.find("]")
        if close_idx == -1:
            return None
        ip_text = raw_host[1:close_idx]
        if not ip_text or "[" in ip_text or "]" in ip_text:
            return None
        try:
            normalized_ip = str(ipaddress.IPv6Address(ip_text))
        except ValueError:
            return None
        rest = raw_host[close_idx + 1 :]
        if not rest:
            return (normalized_ip, None)
        if rest.startswith(":"):
            port = _parse_port(rest[1:])
            if port is None:
                return None
            return (normalized_ip, port)
        return None

    if "[" in raw_host or "]" in raw_host:
        return None

    colon_count = raw_host.count(":")
    if colon_count > 1:
        return None
    if colon_count == 1:
        host_part, port_str = raw_host.split(":", 1)
        port = _parse_port(port_str)
        if port is None:
            return None
    else:
        host_part = raw_host
        port = None

    hostname = host_part.lower()
    if not hostname or len(hostname) > 253 or not _HOSTNAME_RE.match(hostname):
        return None
    return (hostname, port)


def _extract_host_from_origin(origin: str) -> str | None:
    """Extract a normalized hostname from an HTTP/WebSocket origin string."""
    cleaned = origin.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    if parsed.scheme.lower() not in _ALLOWED_ORIGIN_SCHEMES:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    hostname = parsed.hostname
    if not hostname:
        return None
    if ":" in hostname:
        try:
            return str(ipaddress.IPv6Address(hostname))
        except ValueError:
            return None
    lowered = hostname.lower()
    if len(lowered) > 253 or not _HOSTNAME_RE.match(lowered):
        return None
    return lowered


def _normalize_configured_host(entry: str) -> str | None:
    """Normalize a hostname entry from ``allowed_hosts`` or ``YOUROS_ALLOWED_HOSTS``."""
    cleaned = entry.strip()
    if not cleaned:
        return None
    if "://" in cleaned:
        return _extract_host_from_origin(cleaned)
    parsed = parse_host_header(cleaned)
    if parsed is not None:
        return parsed[0]
    try:
        return str(ipaddress.IPv6Address(cleaned))
    except ValueError:
        return None


def _is_in_process_asgi_testserver(scope: dict[str, Any]) -> bool:
    """Return True only for genuine in-process ASGI calls targeting testserver.

    Real TCP servers (such as uvicorn) populate ``scope["server"]`` from the
    bound local socket address (for example ``("127.0.0.1", 8000)``) and
    ``scope["client"]`` from the peer TCP address. ``httpx.ASGITransport``
    defaults ``client`` to ``("127.0.0.1", 123)`` (or ``None``) and sets
    ``scope["server"]`` from the request URL host (``("testserver", port)``).
    """
    client = scope.get("client")
    server = scope.get("server")
    server_host = (
        server[0].lower()
        if isinstance(server, (tuple, list))
        and len(server) >= 1
        and isinstance(server[0], str)
        else None
    )
    if client is None:
        return server is None or server_host == _TESTSERVER_HOST
    if (
        isinstance(client, (tuple, list))
        and len(client) == 2
        and client[0] == "127.0.0.1"
        and client[1] == 123
        and server_host == _TESTSERVER_HOST
    ):
        return True
    return False


class HostGuardMiddleware:
    """Pure ASGI middleware enforcing a strict Host-header allowlist."""

    def __init__(
        self,
        app,
        allowed_origins: Iterable[str] = (),
        allowed_hosts: Iterable[str] = (),
    ):
        self.app = app
        static_hosts = set(_LOOPBACK_HOSTS)
        for origin in allowed_origins:
            extracted = _extract_host_from_origin(origin)
            if extracted:
                static_hosts.add(extracted)
        for host_entry in allowed_hosts:
            normalized = _normalize_configured_host(host_entry)
            if normalized:
                static_hosts.add(normalized)
        self._static_allowed = frozenset(static_hosts)
        self._cached_env_raw = ""
        self._cached_env_hosts: frozenset[str] = frozenset()

    def _env_allowed_hosts(self) -> frozenset[str]:
        raw = os.environ.get(_ALLOWED_HOSTS_ENV, "")
        if raw == self._cached_env_raw:
            return self._cached_env_hosts
        parsed_hosts = set()
        for entry in raw.split(","):
            normalized = _normalize_configured_host(entry)
            if normalized:
                parsed_hosts.add(normalized)
        self._cached_env_raw = raw
        self._cached_env_hosts = frozenset(parsed_hosts)
        return self._cached_env_hosts

    def _remote_tailscale_host(self) -> str | None:
        try:
            from services.remote_access import remote_access_service

            cfg = remote_access_service.get_config()
            raw = str(cfg.get("tailscale_host") or "").strip()
        except Exception:
            return None
        if not raw:
            return None
        return _normalize_configured_host(raw)

    def is_allowed_scope(self, scope: dict[str, Any]) -> bool:
        """Return True if the ASGI scope carries an allowed Host header."""
        host_values = _host_headers(scope)
        if len(host_values) != 1:
            return False
        parsed = parse_host_header(host_values[0])
        if parsed is None:
            return False
        hostname, _port = parsed
        if hostname in self._static_allowed:
            return True
        if hostname in self._env_allowed_hosts():
            return True
        if scope.get("youros_listener") == "remote":
            remote_host = self._remote_tailscale_host()
            if remote_host and hostname == remote_host:
                return True
        if hostname == _TESTSERVER_HOST:
            return _running_under_pytest() or _is_in_process_asgi_testserver(scope)
        if hostname in _PYTEST_ONLY_HOSTS:
            return _running_under_pytest()
        return False

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        if self.is_allowed_scope(scope):
            await self.app(scope, receive, send)
            return

        if kind == "websocket":
            # Consume the connect event, then refuse the handshake.
            await receive()
            await send(
                {
                    "type": "websocket.close",
                    "code": _POLICY_VIOLATION,
                    "reason": _WS_REJECT_REASON,
                }
            )
            return

        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(_FORBIDDEN_BODY)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": _FORBIDDEN_BODY})
