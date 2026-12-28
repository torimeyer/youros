"""Strict Host-header allowlist middleware tests (Pre-Flight #1).

Protects against DNS rebinding and Host-header spoofing on both HTTP and
WebSocket connections while keeping loopback ports, configured origins,
YOUROS_ALLOWED_HOSTS entries, and genuine in-process httpx.ASGITransport
calls working.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, WebSocket
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.host_guard import HostGuardMiddleware, parse_host_header


def _build_app(
    allowed_origins: tuple[str, ...] = (),
    allowed_hosts: tuple[str, ...] = (),
) -> FastAPI:
    app = FastAPI()
    app.state.inner_calls = 0

    @app.get("/api/ping")
    async def ping():
        app.state.inner_calls += 1
        return {"ok": True}

    @app.websocket("/ws/ping")
    async def ws_ping(ws: WebSocket):
        app.state.inner_calls += 1
        await ws.accept()
        await ws.send_text("pong")
        await ws.close()

    app.add_middleware(
        HostGuardMiddleware,
        allowed_origins=allowed_origins,
        allowed_hosts=allowed_hosts,
    )
    return app


async def _run_raw_http(
    middleware: HostGuardMiddleware,
    headers: list[tuple[bytes, bytes]],
    *,
    client: tuple[str, int] | None = ("127.0.0.1", 54321),
    server: tuple[str, int | None] | None = ("127.0.0.1", 8000),
    youros_listener: str | None = None,
) -> tuple[int, dict[bytes, bytes], bytes]:
    sent: list[dict[str, Any]] = []
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/ping",
        "raw_path": b"/api/ping",
        "query_string": b"",
        "headers": headers,
        "client": client,
    }
    if server is not None:
        scope["server"] = server
    if youros_listener is not None:
        scope["youros_listener"] = youros_listener

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]):
        sent.append(message)

    await middleware(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    resp_headers = {k.lower(): v for k, v in start.get("headers", [])}
    return start["status"], resp_headers, body


async def _run_raw_websocket(
    middleware: HostGuardMiddleware,
    headers: list[tuple[bytes, bytes]],
    *,
    client: tuple[str, int] | None = ("127.0.0.1", 54321),
    server: tuple[str, int | None] | None = ("127.0.0.1", 8000),
) -> tuple[list[dict[str, Any]], bool]:
    sent: list[dict[str, Any]] = []
    received_connect = False
    scope: dict[str, Any] = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": "/ws/ping",
        "raw_path": b"/ws/ping",
        "query_string": b"",
        "headers": headers,
        "client": client,
        "server": server,
    }

    async def receive():
        nonlocal received_connect
        received_connect = True
        return {"type": "websocket.connect"}

    async def send(message: dict[str, Any]):
        sent.append(message)

    await middleware(scope, receive, send)
    return sent, received_connect


def _make_raw_middleware(
    allowed_origins: tuple[str, ...] = (),
    allowed_hosts: tuple[str, ...] = (),
) -> tuple[HostGuardMiddleware, list[dict[str, Any]]]:
    inner_scopes: list[dict[str, Any]] = []

    async def inner_app(scope, receive, send):
        inner_scopes.append(scope)
        if scope["type"] == "http":
            body = b'{"ok":true}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
        elif scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": 1000})

    return (
        HostGuardMiddleware(
            inner_app,
            allowed_origins=allowed_origins,
            allowed_hosts=allowed_hosts,
        ),
        inner_scopes,
    )


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("localhost", ("localhost", None)),
        ("localhost:8000", ("localhost", 8000)),
        ("LOCALHOST:8000", ("localhost", 8000)),
        ("127.0.0.1", ("127.0.0.1", None)),
        ("127.0.0.1:8002", ("127.0.0.1", 8002)),
        ("[::1]", ("::1", None)),
        ("[::1]:8000", ("::1", 8000)),
        ("[0:0:0:0:0:0:0:1]:18002", ("::1", 18002)),
        ("localhost:1", ("localhost", 1)),
        ("localhost:65535", ("localhost", 65535)),
    ],
)
def test_parse_host_header_valid(raw, expected):
    assert parse_host_header(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "localhost:",
        "localhost:0",
        "localhost:08000",
        "localhost:65536",
        "localhost:99999",
        "localhost:abc",
        "localhost:-1",
        "localhost:+8000",
        "localhost:8000:8001",
        "foo@localhost:8000",
        "evil.com@localhost:8000",
        "user:pass@localhost:8000",
        "localhost/admin",
        "localhost\\admin",
        "localhost?x=1",
        "localhost#frag",
        "local host:8000",
        "localhost :8000",
        " localhost:8000",
        "localhost:8000 ",
        "localhost\r\nX-Injected: 1",
        "::1",
        "::1:8000",
        "[::1",
        "[::1]evil.com",
        "[localhost]:8000",
        "[::1]:99999",
        "localhost.",
        ".localhost",
        "foo..bar",
        "localhost,evil.com",
    ],
)
def test_parse_host_header_invalid(raw):
    assert parse_host_header(raw) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "localhost:8000",
        "localhost:8002",
        "localhost:3010",
        "localhost:3000",
        "localhost:18002",
        "127.0.0.1",
        "127.0.0.1:8000",
        "127.0.0.1:8002",
        "[::1]",
        "[::1]:8000",
        "[::1]:8002",
        "LOCALHOST:8000",
    ],
)
async def test_allowed_loopback_hosts(host):
    mw, inner_scopes = _make_raw_middleware()
    status, _headers, body = await _run_raw_http(mw, [(b"host", host.encode("latin-1"))])
    assert status == 200
    assert json.loads(body) == {"ok": True}
    assert len(inner_scopes) == 1


@pytest.mark.asyncio
async def test_host_header_lookup_is_case_insensitive():
    mw, inner_scopes = _make_raw_middleware()
    status, _headers, _body = await _run_raw_http(mw, [(b"Host", b"localhost:8000")])
    assert status == 200
    assert len(inner_scopes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host",
    [
        "evil.com",
        "evil.com:8000",
        "localhost.evil.com",
        "localhost.evil.com:8000",
        "127.0.0.1.evil.com",
        "127.0.0.1.evil.com:8000",
        "192.168.1.5:8000",
        "192.168.1.10:8000",
        "evil.com@localhost:8000",
        "foo@localhost:8000",
        "localhost:99999",
        "localhost:0",
        "localhost/foo",
        "local host",
        "",
        "   ",
        "::1",
        "[::1]evil.com",
    ],
)
async def test_rejected_foreign_and_malformed_hosts(host):
    mw, inner_scopes = _make_raw_middleware()
    status, resp_headers, body = await _run_raw_http(
        mw, [(b"host", host.encode("latin-1"))]
    )
    assert status == 403
    assert resp_headers[b"content-type"] == b"application/json"
    assert json.loads(body) == {"detail": "Host not allowed"}
    assert body == b'{"detail":"Host not allowed"}'
    assert len(inner_scopes) == 0


@pytest.mark.asyncio
async def test_missing_host_header_rejected():
    mw, inner_scopes = _make_raw_middleware()
    status, _headers, body = await _run_raw_http(mw, [])
    assert status == 403
    assert json.loads(body) == {"detail": "Host not allowed"}
    assert len(inner_scopes) == 0


@pytest.mark.asyncio
async def test_duplicate_host_headers_rejected():
    mw, inner_scopes = _make_raw_middleware()
    status, _headers, body = await _run_raw_http(
        mw,
        [(b"host", b"localhost:8000"), (b"host", b"evil.com")],
    )
    assert status == 403
    assert json.loads(body) == {"detail": "Host not allowed"}
    assert len(inner_scopes) == 0


@pytest.mark.asyncio
async def test_non_http_websocket_scope_passes_through():
    mw, inner_scopes = _make_raw_middleware()
    scope = {"type": "lifespan"}

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(_msg):
        pass

    await mw(scope, receive, send)
    assert inner_scopes == [scope]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host",
    ["evil.com", "evil.com:8000", "localhost.evil.com", "192.168.1.10:8000", ""],
)
async def test_websocket_foreign_host_closed_with_1008_and_reason(host):
    mw, inner_scopes = _make_raw_middleware()
    sent, received_connect = await _run_raw_websocket(
        mw, [(b"host", host.encode("latin-1"))]
    )
    assert received_connect is True
    assert sent == [
        {
            "type": "websocket.close",
            "code": 1008,
            "reason": "Host not allowed",
        }
    ]
    assert len(inner_scopes) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8002", "[::1]:8000"])
async def test_websocket_allowed_loopback_hosts(host):
    mw, inner_scopes = _make_raw_middleware()
    sent, _received_connect = await _run_raw_websocket(
        mw, [(b"host", host.encode("latin-1"))]
    )
    assert len(inner_scopes) == 1
    assert sent[0] == {"type": "websocket.accept"}


def test_websocket_via_testclient_rejects_foreign_and_allows_loopback():
    app = _build_app()
    client = TestClient(app)

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/ping", headers={"host": "evil.com"}):
            pass
    assert exc.value.code == 1008
    assert app.state.inner_calls == 0

    with client.websocket_connect("/ws/ping", headers={"host": "localhost:8000"}) as ws:
        assert ws.receive_text() == "pong"

    with client.websocket_connect("/ws/ping", headers={"host": "127.0.0.1:8002"}) as ws:
        assert ws.receive_text() == "pong"

    assert app.state.inner_calls == 2


@pytest.mark.asyncio
async def test_asgi_transport_testserver_allowed_outside_pytest(monkeypatch):
    """Production chat.py calls httpx.ASGITransport with base_url=http://testserver."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    app = _build_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/ping")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


@pytest.mark.asyncio
async def test_asgi_transport_foreign_host_still_rejected(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    app = _build_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://evil.com",
    ) as client:
        resp = await client.get("/api/ping")
    assert resp.status_code == 403
    assert resp.json() == {"detail": "Host not allowed"}


@pytest.mark.asyncio
async def test_tcp_client_testserver_rejected_outside_pytest(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    mw, inner_scopes = _make_raw_middleware()
    status, _headers, body = await _run_raw_http(
        mw,
        [(b"host", b"testserver")],
        client=("127.0.0.1", 54321),
        server=("127.0.0.1", 8000),
    )
    assert status == 403
    assert json.loads(body) == {"detail": "Host not allowed"}
    assert len(inner_scopes) == 0


@pytest.mark.asyncio
async def test_tcp_client_testserver_without_server_key_rejected_outside_pytest(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    mw, inner_scopes = _make_raw_middleware()
    status, _headers, body = await _run_raw_http(
        mw,
        [(b"host", b"testserver")],
        client=("127.0.0.1", 54321),
        server=None,
    )
    assert status == 403
    assert json.loads(body) == {"detail": "Host not allowed"}
    assert len(inner_scopes) == 0


@pytest.mark.asyncio
async def test_tcp_client_spoofing_port_123_on_real_server_rejected_outside_pytest(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    mw, inner_scopes = _make_raw_middleware()
    status, _headers, body = await _run_raw_http(
        mw,
        [(b"host", b"testserver")],
        client=("127.0.0.1", 123),
        server=("127.0.0.1", 8000),
    )
    assert status == 403
    assert json.loads(body) == {"detail": "Host not allowed"}
    assert len(inner_scopes) == 0


@pytest.mark.asyncio
async def test_testclient_and_test_hosts_only_allowed_under_pytest(monkeypatch):
    mw, _inner = _make_raw_middleware()

    # Under pytest (PYTEST_CURRENT_TEST is set by pytest): both allowed.
    status_tc, _, _ = await _run_raw_http(mw, [(b"host", b"testclient")])
    status_t, _, _ = await _run_raw_http(mw, [(b"host", b"test")])
    assert status_tc == 200
    assert status_t == 200

    # Outside pytest: both rejected, even via ASGITransport.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    status_tc_prod, _, _ = await _run_raw_http(
        mw, [(b"host", b"testclient")], client=("127.0.0.1", 123), server=("testclient", None)
    )
    status_t_prod, _, _ = await _run_raw_http(
        mw, [(b"host", b"test")], client=("127.0.0.1", 123), server=("test", None)
    )
    assert status_tc_prod == 403
    assert status_t_prod == 403


@pytest.mark.asyncio
async def test_extra_hosts_from_allowed_origins():
    mw, _inner = _make_raw_middleware(
        allowed_origins=(
            "https://app.example.com:8443",
            "http://[2001:db8::1]:3010",
            "chrome-extension://abcdefghijklmnop",
            "*",
        )
    )
    for ok_host in (
        "app.example.com",
        "app.example.com:8443",
        "APP.EXAMPLE.COM:9000",
        "[2001:db8::1]:8000",
    ):
        status, _, _ = await _run_raw_http(mw, [(b"host", ok_host.encode("latin-1"))])
        assert status == 200, f"Expected 200 for {ok_host}"

    for bad_host in ("other.example.com", "app.example.com.evil.com", "abcdefghijklmnop"):
        status, _, _ = await _run_raw_http(mw, [(b"host", bad_host.encode("latin-1"))])
        assert status == 403, f"Expected 403 for {bad_host}"


@pytest.mark.asyncio
async def test_extra_hosts_from_youros_allowed_hosts_env(monkeypatch):
    mw, _inner = _make_raw_middleware()

    # Rejected before env var is set.
    status_before, _, _ = await _run_raw_http(mw, [(b"host", b"mybox.tailnet.ts.net:8000")])
    assert status_before == 403

    monkeypatch.setenv(
        "YOUROS_ALLOWED_HOSTS",
        "mybox.tailnet.ts.net, staging.internal:8443, [2001:db8::2], 2001:db8::3, *",
    )
    for ok_host in (
        "mybox.tailnet.ts.net",
        "mybox.tailnet.ts.net:8000",
        "staging.internal",
        "staging.internal:8443",
        "[2001:db8::2]:8000",
        "[2001:db8::3]:8000",
    ):
        status, _, _ = await _run_raw_http(mw, [(b"host", ok_host.encode("latin-1"))])
        assert status == 200, f"Expected 200 for {ok_host}"

    # Wildcard in env var is ignored and foreign host stays rejected.
    status_evil, _, _ = await _run_raw_http(mw, [(b"host", b"evil.com")])
    assert status_evil == 403

    # Removing the env var immediately revokes the dynamic hosts.
    monkeypatch.delenv("YOUROS_ALLOWED_HOSTS", raising=False)
    status_after, _, _ = await _run_raw_http(mw, [(b"host", b"mybox.tailnet.ts.net:8000")])
    assert status_after == 403


@pytest.mark.asyncio
async def test_tailscale_host_isolated_to_remote_listener(tmp_path, monkeypatch):
    """Configured tailscale_host is accepted ONLY on youros_listener='remote'."""
    from services.remote_access import remote_access_service

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.delenv("YOUROS_ALLOWED_HOSTS", raising=False)
    remote_access_service.update_config(
        enabled=True,
        tailscale_host="mymac.tail123.ts.net",
    )

    mw, inner_scopes = _make_raw_middleware()

    # Local :8000 (no youros_listener tag) MUST still reject tailscale_host with 403.
    local_status, _, local_body = await _run_raw_http(
        mw,
        [(b"host", b"mymac.tail123.ts.net")],
        server=("127.0.0.1", 8000),
    )
    assert local_status == 403
    assert json.loads(local_body) == {"detail": "Host not allowed"}
    assert len(inner_scopes) == 0

    # Remote :8010 (youros_listener='remote') accepts configured tailscale_host.
    remote_status, _, remote_body = await _run_raw_http(
        mw,
        [(b"host", b"mymac.tail123.ts.net")],
        server=("127.0.0.1", 8010),
        youros_listener="remote",
    )
    assert remote_status == 200
    assert json.loads(remote_body) == {"ok": True}
    assert len(inner_scopes) == 1

    # Remote :8010 still rejects unconfigured hosts with 403.
    bad_remote_status, _, bad_remote_body = await _run_raw_http(
        mw,
        [(b"host", b"evil.tail123.ts.net")],
        server=("127.0.0.1", 8010),
        youros_listener="remote",
    )
    assert bad_remote_status == 403
    assert json.loads(bad_remote_body) == {"detail": "Host not allowed"}
    assert len(inner_scopes) == 1
