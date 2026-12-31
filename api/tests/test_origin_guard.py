"""Origin check for HTTP requests and websocket handshakes (→3190 A1).

A web page open in the user's browser could otherwise drive the local
backend: open /ws/chat and run prompts, or fire body-less POSTs such as
/api/agents/cancel-all (no CORS preflight for those). The guard rejects
any request whose Origin header is present and not on the allowed list.
Requests with no Origin header (curl, agents, scripts) keep working.

These tests run against the real ``main.app`` so they prove the guard is
registered centrally and covers every websocket route, not just one.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FOREIGN = "https://evil.example.com"
APP_ORIGIN = "https://localhost:3010"


@pytest.fixture
def client():
    from main import app

    # No context manager: skip lifespan so no background loops start.
    return TestClient(app)


def _ws_paths() -> list[str]:
    from main import app

    paths: list[str] = []

    def _walk(routes, prefix: str = "") -> None:
        for route in routes:
            if hasattr(route, "effective_route_contexts"):
                for ctx in route.effective_route_contexts():
                    orig = getattr(ctx, "original_route", None)
                    star = getattr(ctx, "starlette_route", None)
                    if isinstance(orig, WebSocketRoute) or isinstance(star, WebSocketRoute):
                        full = getattr(ctx, "path", "") or getattr(star, "path", "") or getattr(orig, "path", "")
                        if full:
                            paths.append(re.sub(r"\{[^}]+\}", "x", full))
                continue
            if isinstance(route, WebSocketRoute):
                full = (
                    (prefix.rstrip("/") + "/" + route.path.lstrip("/"))
                    if prefix and route.path
                    else (prefix or route.path)
                )
                paths.append(re.sub(r"\{[^}]+\}", "x", full))
            elif getattr(route, "routes", None):
                sub_path = getattr(route, "path", "") or ""
                sub_prefix = (
                    (prefix.rstrip("/") + "/" + sub_path.lstrip("/"))
                    if prefix and sub_path
                    else (prefix or sub_path)
                )
                _walk(route.routes, sub_prefix)

    _walk(app.routes)
    return paths


def test_app_has_websocket_routes():
    # Guard against the parametrized test below silently checking nothing.
    assert "/ws/chat" in _ws_paths()
    # 9 since →3192 deleted the never-called /ws/agent/{name} and
    # /ws/workflows/state routes (11 before that).
    assert len(_ws_paths()) >= 9


def test_foreign_origin_websocket_refused(client):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/chat", headers={"origin": FOREIGN}):
            pass
    assert exc.value.code == 1008


@pytest.mark.parametrize("path", _ws_paths())
def test_every_websocket_route_refuses_foreign_origin(client, path):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(path, headers={"origin": FOREIGN}):
            pass
    assert exc.value.code == 1008


def test_null_origin_websocket_refused(client):
    # Sandboxed iframes and file:// pages send "Origin: null".
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/chat", headers={"origin": "null"}):
            pass
    assert exc.value.code == 1008


def test_same_origin_websocket_accepted(client):
    with client.websocket_connect("/ws/chat", headers={"origin": APP_ORIGIN}) as ws:
        # Accepted: the handshake completed and the socket is usable.
        assert ws is not None


def test_no_origin_websocket_accepted(client):
    with client.websocket_connect("/ws/chat") as ws:
        assert ws is not None


def test_foreign_origin_post_refused_with_403(client):
    # Body-less POST: a browser sends it with no CORS preflight.
    resp = client.post("/api/agents/cancel-all", headers={"origin": FOREIGN})
    assert resp.status_code == 403


def test_foreign_origin_get_refused_with_403(client):
    resp = client.get("/api/health", headers={"origin": FOREIGN})
    assert resp.status_code == 403


def test_no_origin_post_still_works(client):
    resp = client.post("/api/agents/cancel-all")
    assert resp.status_code == 200


def test_allowed_origin_post_works(client):
    resp = client.post("/api/agents/cancel-all", headers={"origin": APP_ORIGIN})
    assert resp.status_code == 200


def test_backend_served_app_origin_allowed(client):
    # The built app served by the backend itself (app/dist on :8000).
    resp = client.get("/api/health", headers={"origin": "https://127.0.0.1:8000"})
    assert resp.status_code == 200


def test_extension_origin_allowed_only_for_gemini_capture(client):
    ext = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
    # The yourOS Gemini Capture extension (extension/background.js) posts
    # here from its service worker, which carries its chrome-extension://
    # origin. The route has its own bearer token check, so with no token
    # the guard lets it through and the route answers 401, not 403.
    capture = client.post(
        "/api/gemini-capture",
        headers={"origin": ext},
        json={
            "conversation_id": "c1",
            "role": "user",
            "text": "hi",
            "timestamp": "2026-12-06T00:00:00Z",
            "turn_index": 0,
        },
    )
    assert capture.status_code == 401
    # Any other route stays closed to extension origins.
    other = client.post("/api/agents/cancel-all", headers={"origin": ext})
    assert other.status_code == 403


def test_backend_served_app_origin_allowed_on_configured_port(monkeypatch):
    """The backend serving its own web app on a non-default port (the Mac app's
    isolated dev profile uses 18765) must accept its own origin, while foreign
    origins and other loopback ports stay blocked."""
    from config import build_local_allowed_origins

    monkeypatch.setenv("PORT", "18765")
    monkeypatch.delenv("YOUROS_PORT", raising=False)
    monkeypatch.delenv("UVICORN_PORT", raising=False)
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    origins = build_local_allowed_origins()
    for origin in (
        "http://127.0.0.1:18765",
        "http://localhost:18765",
        "https://127.0.0.1:18765",
        "https://localhost:18765",
    ):
        assert origin in origins
    assert "https://localhost:3010" in origins
    assert "http://127.0.0.1:8000" in origins
    assert "http://127.0.0.1:18766" not in origins
    assert FOREIGN not in origins

    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", " https://team.example.com ,")
    assert "https://team.example.com" in build_local_allowed_origins()


def test_capacitor_origin_blocked_on_local_8000(client):
    """Local :8000 must NEVER allow capacitor://localhost on HTTP, CORS preflight, or WS."""
    cap_origin = "capacitor://localhost"

    # Normal HTTP request refused with 403 by OriginGuard
    resp = client.get("/api/health", headers={"origin": cap_origin})
    assert resp.status_code == 403
    assert resp.headers.get("access-control-allow-origin") is None

    # CORS preflight refused by local CORSMiddleware
    preflight = client.options(
        "/api/tasks",
        headers={
            "origin": cap_origin,
            "access-control-request-method": "POST",
            "access-control-request-headers": "Authorization, Content-Type, X-YourOS-CSRF",
        },
    )
    assert preflight.status_code == 400
    assert preflight.headers.get("access-control-allow-origin") is None

    # WebSocket refused with 1008
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/chat", headers={"origin": cap_origin}):
            pass
    assert exc.value.code == 1008


def test_capacitor_origin_cors_and_guard_allowed_only_on_remote_8010(tmp_path, monkeypatch):
    """Remote :8010 allows capacitor://localhost with explicit CORS methods/headers and no credentials."""
    from main import app
    from services.remote_access import ListenerTagMiddleware, remote_access_service

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    remote_access_service.reset_runtime_state()
    remote_access_service.update_config(enabled=True, tailscale_host="mymac.tail123.ts.net")

    remote_client = TestClient(ListenerTagMiddleware(app, listener="remote"))
    cap_origin = "capacitor://localhost"

    # Preflight OPTIONS with allowed method and headers succeeds with explicit policy
    preflight = remote_client.options(
        "/api/tasks",
        headers={
            "host": "mymac.tail123.ts.net",
            "origin": cap_origin,
            "access-control-request-method": "POST",
            "access-control-request-headers": "Authorization, Content-Type, X-YourOS-CSRF, X-YourOS-Confirm",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == cap_origin
    assert preflight.headers.get("access-control-allow-credentials") is None
    allowed_methods = {
        m.strip().upper()
        for m in (preflight.headers.get("access-control-allow-methods") or "").split(",")
        if m.strip()
    }
    assert allowed_methods == {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}

    # Disallowed header in preflight is rejected on :8010
    bad_hdr = remote_client.options(
        "/api/tasks",
        headers={
            "host": "mymac.tail123.ts.net",
            "origin": cap_origin,
            "access-control-request-method": "POST",
            "access-control-request-headers": "X-Disallowed-Header",
        },
    )
    assert bad_hdr.status_code == 400

    # Actual GET /api/health returns 200 with CORS allow-origin and expose-headers
    health = remote_client.get(
        "/api/health",
        headers={"host": "mymac.tail123.ts.net", "origin": cap_origin},
    )
    assert health.status_code == 200
    assert health.headers.get("access-control-allow-origin") == cap_origin
    assert health.headers.get("access-control-allow-credentials") is None
    exposed = {
        h.strip().lower()
        for h in (health.headers.get("access-control-expose-headers") or "").split(",")
        if h.strip()
    }
    assert "x-youros-restarting" in exposed
    assert "retry-after" in exposed
    assert "x-youros-remote-auth-error" in exposed

    # Non-exact capacitor origins are still rejected even on :8010
    for bad_cap in ("capacitor://evil.example", "capacitor://localhost:8080"):
        bad = remote_client.get(
            "/api/health",
            headers={"host": "mymac.tail123.ts.net", "origin": bad_cap},
        )
        assert bad.status_code == 403
        assert bad.headers.get("access-control-allow-origin") is None


def test_port_3000_origins_are_not_trusted(client):
    """Other local dev apps on port 3000 must not be trusted by OriginGuard or CORS."""
    from config import build_local_allowed_origins

    origins = build_local_allowed_origins()
    for untrusted in ("http://localhost:3000", "http://127.0.0.1:3000"):
        assert untrusted not in origins
        resp = client.get("/api/health", headers={"origin": untrusted})
        assert resp.status_code == 403
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws/chat", headers={"origin": untrusted}):
                pass
        assert exc.value.code == 1008
