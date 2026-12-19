"""Tests for pure-ASGI LoopbackGuardMiddleware covering HTTP and WebSocket scopes."""

from __future__ import annotations

import pytest
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from services.loopback_guard import LoopbackGuardMiddleware


async def _run_asgi(middleware, scope, incoming=None):
    """Drive an ASGI callable directly and collect all sent ASGI messages."""
    sent: list[dict] = []
    queue = list(incoming or [{"type": "websocket.connect"}])

    async def receive():
        if queue:
            return queue.pop(0)
        return {"type": "websocket.disconnect", "code": 1000}

    async def send(message: dict):
        sent.append(message)

    await middleware(scope, receive, send)
    return sent


def test_loopback_guard_is_pure_asgi_middleware():
    """LoopbackGuardMiddleware must be pure ASGI so WebSockets are inspected."""
    assert not issubclass(LoopbackGuardMiddleware, BaseHTTPMiddleware)
    assert callable(getattr(LoopbackGuardMiddleware, "__call__", None))


@pytest.mark.asyncio
async def test_ws_non_loopback_rejected_before_accept(monkeypatch):
    monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
    called = False

    async def inner(scope, receive, send):
        nonlocal called
        called = True

    mw = LoopbackGuardMiddleware(inner)
    scope = {
        "type": "websocket",
        "path": "/ws/chat",
        "headers": [],
        "client": ("203.0.113.10", 54321),
    }
    sent = await _run_asgi(mw, scope)

    assert not called
    assert sent == [
        {
            "type": "websocket.close",
            "code": 1008,
            "reason": "Loopback access only",
        }
    ]


@pytest.mark.asyncio
async def test_ws_non_loopback_not_exempt_on_health_path(monkeypatch):
    """Health path exemption applies to HTTP probes only, not WebSockets."""
    monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
    called = False

    async def inner(scope, receive, send):
        nonlocal called
        called = True

    mw = LoopbackGuardMiddleware(inner)
    scope = {
        "type": "websocket",
        "path": "/api/health",
        "headers": [],
        "client": ("10.0.0.5", 54321),
    }
    sent = await _run_asgi(mw, scope)

    assert not called
    assert len(sent) == 1
    assert sent[0]["type"] == "websocket.close"
    assert sent[0]["code"] == 1008
    assert sent[0]["reason"] == "Loopback access only"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"],
)
async def test_ws_loopback_hosts_allowed(monkeypatch, host):
    monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
    called = False

    async def inner(scope, receive, send):
        nonlocal called
        called = True
        await send({"type": "websocket.accept"})

    mw = LoopbackGuardMiddleware(inner)
    scope = {
        "type": "websocket",
        "path": "/ws/chat",
        "headers": [],
        "client": (host, 54321),
    }
    sent = await _run_asgi(mw, scope)

    assert called
    assert sent == [{"type": "websocket.accept"}]


@pytest.mark.asyncio
async def test_ws_non_loopback_allowed_when_env_opt_in(monkeypatch):
    monkeypatch.setenv("ALLOW_NON_LOOPBACK", "1")
    called = False

    async def inner(scope, receive, send):
        nonlocal called
        called = True
        await send({"type": "websocket.accept"})

    mw = LoopbackGuardMiddleware(inner)
    scope = {
        "type": "websocket",
        "path": "/ws/chat",
        "headers": [],
        "client": ("10.0.0.5", 54321),
    }
    sent = await _run_asgi(mw, scope)

    assert called
    assert sent == [{"type": "websocket.accept"}]


@pytest.mark.asyncio
async def test_ws_testclient_allowed_under_pytest_and_rejected_outside(monkeypatch):
    monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
    called = 0

    async def inner(scope, receive, send):
        nonlocal called
        called += 1
        await send({"type": "websocket.accept"})

    mw = LoopbackGuardMiddleware(inner)
    scope = {
        "type": "websocket",
        "path": "/ws/chat",
        "headers": [],
        "client": ("testclient", 50000),
    }

    # Under pytest (PYTEST_CURRENT_TEST is set), testclient is accepted.
    sent_under_pytest = await _run_asgi(mw, scope)
    assert called == 1
    assert sent_under_pytest == [{"type": "websocket.accept"}]

    # Outside pytest, literal "testclient" must be rejected.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    sent_outside = await _run_asgi(mw, scope)
    assert called == 1
    assert sent_outside == [
        {
            "type": "websocket.close",
            "code": 1008,
            "reason": "Loopback access only",
        }
    ]


@pytest.mark.asyncio
async def test_ws_main_app_rejects_non_loopback_before_accept(monkeypatch):
    """Real main.app middleware stack must close non-loopback /ws/chat with 1008."""
    monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
    from main import app

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": "/ws/chat",
        "raw_path": b"/ws/chat",
        "query_string": b"",
        "headers": [],
        "client": ("198.51.100.7", 40000),
        "server": ("127.0.0.1", 8000),
        "subprotocols": [],
    }
    sent = await _run_asgi(app, scope)

    assert len(sent) == 1
    assert sent[0]["type"] == "websocket.close"
    assert sent[0]["code"] == 1008
    assert sent[0]["reason"] == "Loopback access only"


def test_ws_main_app_allows_loopback_testclient(monkeypatch):
    monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
    from main import app

    client = TestClient(app)
    with client.websocket_connect("/ws/chat") as ws:
        assert ws is not None


@pytest.mark.asyncio
async def test_lifespan_scope_passes_through():
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    mw = LoopbackGuardMiddleware(inner)
    await _run_asgi(mw, {"type": "lifespan"}, incoming=[])
    assert seen == ["lifespan"]
