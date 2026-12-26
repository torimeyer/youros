"""Loopback-bind guard middleware.

Defense in depth for gap G5 of `.ostk/plans/security-privacy-review.md`.

Today the backend binds to `127.0.0.1` only, so every unauthenticated
`/api/*` route and `/ws/*` websocket is safe-by-posture. The moment someone
runs uvicorn with `HOST=0.0.0.0` (cloud, container, tunneled dev env) every
endpoint is open to the internet with no auth. This pure-ASGI middleware
rejects any HTTP request or WebSocket handshake whose client is not on a
loopback address, unless the operator has explicitly set
``ALLOW_NON_LOOPBACK=1`` to opt in.

Exceptions:
* HTTP ``/api/health`` is always allowed so load balancers / probes work.
* ``ALLOW_NON_LOOPBACK`` truthy value (``1``, ``true``, ``yes``, ``on``) opts
  out of the check entirely.

# TODO: when auth is added, let valid auth bypass this check.
"""

from __future__ import annotations

import json
import os
from typing import Any


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
# FastAPI's TestClient (used across the unit test suite) sets
# ``client = ("testclient", ...)``. We accept that sentinel as
# loopback ONLY when pytest is actively running, detected via the
# ``PYTEST_CURRENT_TEST`` env var pytest injects per test. This keeps
# the production guard intact while unblocking TestClient based
# tests. See needle →909.
_PYTEST_TESTCLIENT_HOST = "testclient"
_TRUTHY = {"1", "true", "yes", "on"}
_HEALTH_PATHS = {"/api/health"}
_POLICY_VIOLATION = 1008
_WS_REJECT_REASON = "Loopback access only"
_UNAUTHORIZED_BODY = json.dumps(
    {
        "error": (
            "non-loopback requests require ALLOW_NON_LOOPBACK=1 "
            "or an auth token"
        )
    }
).encode("utf-8")


def _is_truthy(val: str | None) -> bool:
    return bool(val) and val.strip().lower() in _TRUTHY


def _running_under_pytest() -> bool:
    """True when a pytest test is currently executing.

    ``PYTEST_CURRENT_TEST`` is set by pytest at the start of each test
    and unset at the end, so this is a reliable, self-configuring
    signal that does not require any conftest changes. It is NEVER
    present in a real deployed process.
    """
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _is_loopback_host(host: str | None) -> bool:
    if host is None:
        # No client info (in-process ASGI test transport, lifespan).
        # Treat as loopback: ASGITransport does not set a remote peer.
        return True
    cleaned = host.strip()
    if not cleaned:
        return True
    if cleaned in _LOOPBACK_HOSTS:
        return True
    # IPv4-mapped loopback (e.g. ::ffff:127.0.0.1).
    if cleaned.startswith("::ffff:127."):
        return True
    # FastAPI TestClient sentinel. Accepted only under pytest so the
    # guard still blocks any real client literally named "testclient"
    # in production.
    if cleaned == _PYTEST_TESTCLIENT_HOST and _running_under_pytest():
        return True
    return False


def _is_loopback_scope(scope: dict[str, Any]) -> bool:
    client = scope.get("client")
    if client is None:
        return True
    if isinstance(client, (tuple, list)) and len(client) >= 1:
        host = client[0]
        return _is_loopback_host(host if isinstance(host, str) else str(host))
    return True


class LoopbackGuardMiddleware:
    """Pure ASGI middleware rejecting non-loopback HTTP and WebSocket traffic."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        # Health endpoint is always reachable over HTTP for probes.
        if kind == "http" and scope.get("path", "") in _HEALTH_PATHS:
            await self.app(scope, receive, send)
            return

        # Remote listener (:8010) delegates auth to RemoteDeviceAuthMiddleware.
        if scope.get("youros_listener") == "remote":
            await self.app(scope, receive, send)
            return

        # Explicit opt-out for intentional non-loopback exposure.
        if _is_truthy(os.environ.get("ALLOW_NON_LOOPBACK")):
            await self.app(scope, receive, send)
            return

        # TODO: when auth is added, let valid auth bypass this check.

        if _is_loopback_scope(scope):
            await self.app(scope, receive, send)
            return

        if kind == "websocket":
            # Consume the connect event, then close before accepting.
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
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(_UNAUTHORIZED_BODY)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": _UNAUTHORIZED_BODY})
