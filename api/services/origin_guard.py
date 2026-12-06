"""Origin check for every HTTP request and websocket handshake (→3190).

The backend has no login, and a web page open in the user's own browser
counts as a loopback client, so ``LoopbackGuardMiddleware`` does not stop
it. CORS only limits what a page can READ; it does not stop a page from
firing a "simple" request (a body-less POST such as /api/agents/cancel-all
needs no preflight), and it does not apply to websockets at all, so any
page could open /ws/chat and send prompts that run tools.

Browsers always attach an ``Origin`` header to those requests and pages
cannot forge it. This middleware rejects any request whose Origin header
is present and not on the allowed list: HTTP gets a 403, a websocket
handshake is closed with code 1008 before any route code runs.

Requests with no Origin header (curl, agents, hooks, scripts, browser
address-bar navigation and OAuth redirects) are let through unchanged.

One narrow exception: the yourOS Gemini Capture browser extension
(extension/background.js) posts from its own ``chrome-extension://``
origin to /api/gemini-capture, which checks its own bearer token. Extension
origins are allowed on that path only.
"""

from __future__ import annotations

from typing import Iterable

_FORBIDDEN_BODY = b'{"detail":"Origin not allowed"}'
_EXTENSION_PREFIX = "chrome-extension://"
_EXTENSION_PATHS = frozenset({"/api/gemini-capture"})
_POLICY_VIOLATION = 1008


def _header(scope, name: bytes) -> str | None:
    for key, value in scope.get("headers") or ():
        if key.lower() == name:
            return value.decode("latin-1")
    return None


class OriginGuardMiddleware:
    """Pure ASGI middleware so it sees websocket handshakes as well as HTTP."""

    def __init__(self, app, allowed_origins: Iterable[str]):
        self.app = app
        self.allowed = frozenset(allowed_origins)

    def is_allowed(self, origin: str | None, path: str) -> bool:
        if origin is None:
            return True
        if origin in self.allowed:
            return True
        if origin.startswith(_EXTENSION_PREFIX) and path in _EXTENSION_PATHS:
            return True
        return False

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if self.is_allowed(_header(scope, b"origin"), scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        if kind == "websocket":
            # Consume the connect event, then refuse the handshake.
            await receive()
            await send({"type": "websocket.close", "code": _POLICY_VIOLATION})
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
