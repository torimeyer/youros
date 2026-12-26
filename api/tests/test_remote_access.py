"""Tests for Phone Companion remote_access service, middleware, and router."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, WebSocket
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from routers import remote_access as remote_access_router
from services import remote_access as ra_svc
from services.remote_access import (
    CSRF_HEADER_NAME,
    PAIRING_CODE_TTL_SECONDS,
    PAIRING_MAX_FAILURES,
    PAIRING_RATE_WINDOW_SECONDS,
    SESSION_COOKIE_NAME,
    ListenerTagMiddleware,
    RemoteDeviceAuthMiddleware,
    REMOTE_REQUEST_CTX,
    is_remote_request,
    register_remote_ws,
    remote_access_service,
    remote_device_id,
    remote_permission,
    remote_tools_allowed,
    unregister_remote_ws,
)


class FakeClock:
    def __init__(self, initial: float = 1_750_000_000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def isolated_remote_access(tmp_path, monkeypatch):
    """Redirect YOUROS_HOME to a temp dir and reset remote_access runtime state."""
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    clock = FakeClock()
    monkeypatch.setattr(remote_access_service, "_clock", clock)
    # Prevent live tailscale subprocess calls in unit tests by default.
    monkeypatch.setattr(
        remote_access_router,
        "detect_tailscale_status",
        lambda: {"detected_tailscale_host": "", "funnel_enabled": False},
    )
    remote_access_service.reset_runtime_state()
    yield tmp_path, clock
    remote_access_service.reset_runtime_state()


def _enable_remote_access(local_client: TestClient, tailscale_host: str = "") -> None:
    payload: dict[str, Any] = {"enabled": True}
    if tailscale_host:
        payload["tailscale_host"] = tailscale_host
    resp = local_client.put("/api/remote-access/config", json=payload)
    assert resp.status_code == 200


def _build_test_app(*, remote_listener: bool = False):
    """Build a minimal FastAPI app with representative routes + remote_access router."""
    app = FastAPI()
    app.include_router(remote_access_router.router, prefix="/api")

    # Public static / SPA page routes
    for static_path in (
        "/",
        "/index.html",
        "/pair",
        "/tasks",
        "/agents",
        "/specs",
        "/settings",
        "/manifest.webmanifest",
        "/sw.js",
        "/favicon.svg",
        "/icon-192.png",
        "/apple-touch-icon-180.png",
        "/assets/app.js",
        "/fonts/inter.woff2",
    ):
        @app.get(static_path)
        async def _static(p=static_path):
            return {"static": p, "is_remote": is_remote_request()}

    # View GET routes (including GET /api/settings)
    for get_path in (
        "/api/health",
        "/api/settings",
        "/api/dashboard",
        "/api/tasks",
        "/api/tasks/t1",
        "/api/agents",
        "/api/specs",
        "/api/chat/history",
        "/api/chat/models",
        "/api/notifications",
        "/api/notifications/unread/count",
        "/api/chat/tool-approvals/pending",
    ):
        @app.get(get_path)
        async def _view_get(p=get_path):
            return {
                "path": p,
                "is_remote": is_remote_request(),
                "device_id": remote_device_id(),
                "permission": remote_permission(),
                "tools_allowed": remote_tools_allowed(),
            }

    # Interact write routes
    @app.post("/api/tasks")
    @app.patch("/api/tasks/t1")
    @app.put("/api/tasks/t1")
    @app.post("/api/tasks/t1/close")
    @app.post("/api/tasks/t1/reopen")
    @app.post("/api/tasks/reorder")
    @app.put("/api/chat/history")
    async def _tasks_write():
        return {
            "ok": True,
            "is_remote": is_remote_request(),
            "permission": remote_permission(),
            "tools_allowed": remote_tools_allowed(),
        }

    # Dangerous task routes (blocked for view & interact, allowed for control)
    @app.post("/api/tasks/delete-all")
    @app.post("/api/tasks/t1/commit")
    @app.post("/api/tasks/t1/handoff-runtime")
    async def _tasks_dangerous():
        return {"ok": True}

    @app.post("/api/push/subscribe")
    @app.delete("/api/push/subscribe")
    async def _push_sub():
        return {"ok": True}

    @app.post("/api/notifications/n1/read")
    async def _notif_read():
        return {"ok": True}

    # Control routes (approvals, settings writes, agents spawn/kill, files, git)
    @app.post("/api/chat/tool-approvals/a1/approve")
    @app.post("/api/chat/tool-approvals/a1/deny")
    async def _tool_approval():
        return {
            "ok": True,
            "tools_allowed": remote_tools_allowed(),
        }

    @app.put("/api/settings")
    async def _settings_put():
        return {
            "ok": True,
            "is_remote": is_remote_request(),
            "tools_allowed": remote_tools_allowed(),
        }

    @app.post("/api/agents/spawn")
    @app.post("/api/agents/a1/kill")
    async def _agents_control():
        return {"ok": True, "tools_allowed": remote_tools_allowed()}

    @app.post("/api/files/write")
    async def _files_write():
        return {"ok": True}

    @app.post("/api/git/push")
    async def _git_push():
        return {"ok": True}

    # Strict Mac-only internal/engine routes
    @app.get("/api/engine/identity")
    @app.post("/api/engine/adopt-check")
    @app.post("/api/internal/reload-state")
    @app.post("/api/internal/promote-standby")
    async def _mac_only_internal():
        return {"ok": True}

    # Real app WebSockets
    @app.websocket("/api/ws/notifications")
    async def _ws_notifications(ws: WebSocket):
        await ws.accept()
        await ws.send_json(
            {
                "channel": "notifications",
                "is_remote": is_remote_request(),
                "device_id": remote_device_id(),
                "permission": remote_permission(),
            }
        )
        await ws.close()

    @app.websocket("/api/ws/dashboard/data")
    async def _ws_dashboard(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"channel": "dashboard"})
        await ws.close()

    @app.websocket("/api/ws/grants/state")
    async def _ws_grants(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"channel": "grants"})
        await ws.close()

    @app.websocket("/api/ws/locks/state")
    async def _ws_locks(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"channel": "locks"})
        await ws.close()

    @app.websocket("/ws/chat")
    async def _ws_chat(ws: WebSocket):
        await ws.accept()
        await ws.send_json(
            {
                "channel": "chat",
                "permission": remote_permission(),
                "tools_allowed": remote_tools_allowed(),
            }
        )
        await ws.close()

    @app.websocket("/api/ws/agents/state")
    async def _ws_agents_state(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"channel": "agents_state"})
        await ws.close()

    app.add_middleware(RemoteDeviceAuthMiddleware)
    if remote_listener:
        return ListenerTagMiddleware(app, listener="remote")
    return app


def _pair_new_device(
    local_client: TestClient,
    remote_client: TestClient,
    *,
    label: str = "My iPhone",
    permission: str | None = None,
    https_proto: bool = False,
    enable_remote: bool = True,
) -> dict[str, Any]:
    if enable_remote:
        _enable_remote_access(local_client)
    body: dict[str, Any] = {"label": label}
    if permission is not None:
        body["permission"] = permission
    code_resp = local_client.post("/api/remote-access/pairing-code", json=body)
    assert code_resp.status_code == 200
    code = code_resp.json()["code"]
    headers = {"x-forwarded-proto": "https"} if https_proto else {}
    pair_resp = remote_client.post(
        "/api/remote-access/pair",
        json={"code": code},
        headers=headers,
    )
    assert pair_resp.status_code == 200
    data = pair_resp.json()
    cookie_val = pair_resp.cookies.get(SESSION_COOKIE_NAME)
    assert cookie_val
    return {
        "device_id": data["device_id"],
        "label": data["label"],
        "permission": data["permission"],
        "csrf_token": data["csrf_token"],
        "cookie": cookie_val,
        "response": pair_resp,
    }


# ---------------------------------------------------------------------------
# 1. Listener tagging: local :8000 passes straight through untouched
# ---------------------------------------------------------------------------


def test_local_listener_passes_through_without_auth():
    local_client = TestClient(_build_test_app(remote_listener=False))

    resp = local_client.get("/api/settings")
    assert resp.status_code == 200
    assert resp.json()["is_remote"] is False
    assert resp.json()["tools_allowed"] is True

    assert local_client.put("/api/settings").status_code == 200
    assert local_client.post("/api/git/push").status_code == 200
    assert local_client.get("/api/engine/identity").status_code == 200

    session_resp = local_client.get("/api/remote-access/session")
    assert session_resp.status_code == 200
    assert session_resp.json()["is_remote"] is False

    with local_client.websocket_connect("/ws/chat") as ws:
        assert ws.receive_json()["channel"] == "chat"


# ---------------------------------------------------------------------------
# 2. Unauthenticated pairing / SPA surface on :8010
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/index.html",
        "/pair",
        "/tasks",
        "/agents",
        "/specs",
        "/settings",
        "/manifest.webmanifest",
        "/sw.js",
        "/favicon.svg",
        "/icon-192.png",
        "/apple-touch-icon-180.png",
        "/assets/app.js",
        "/fonts/inter.woff2",
        "/api/health",
    ],
)
def test_remote_unauthenticated_allowed_surface(path):
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)
    resp = remote_client.get(path)
    assert resp.status_code == 200


def test_remote_unauthenticated_session_returns_is_remote_and_false():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)
    resp = remote_client.get("/api/remote-access/session")
    assert resp.status_code == 200
    assert resp.json() == {
        "enabled": True,
        "authenticated": False,
        "is_remote": True,
        "device_id": None,
        "label": None,
        "permission": None,
    }


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/dashboard"),
        ("GET", "/api/tasks"),
        ("GET", "/api/agents"),
        ("GET", "/api/specs"),
        ("GET", "/api/settings"),
        ("GET", "/api/remote-access/status"),
        ("GET", "/api/remote-access/devices"),
        ("POST", "/api/remote-access/pairing-code"),
        ("POST", "/api/tasks"),
        ("POST", "/api/files/write"),
    ],
)
def test_remote_unauthenticated_other_routes_return_401(method, path):
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)
    resp = remote_client.request(method, path)
    assert resp.status_code == 401


@pytest.mark.parametrize(
    "ws_path",
    [
        "/ws/chat",
        "/api/ws/notifications",
        "/api/ws/dashboard/data",
        "/api/ws/grants/state",
        "/api/ws/locks/state",
    ],
)
def test_remote_unauthenticated_websockets_closed_1008(ws_path):
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)
    with pytest.raises(WebSocketDisconnect) as exc:
        with remote_client.websocket_connect(
            ws_path, headers={"Origin": "http://testserver"}
        ):
            pass
    assert exc.value.code == 1008


@pytest.mark.asyncio
async def test_remote_path_traversal_rejected():
    remote_access_service.update_config(enabled=True)
    mw = ListenerTagMiddleware(
        RemoteDeviceAuthMiddleware(lambda s, r, snd: None),
        listener="remote",
    )
    sent: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "path": "/assets/../api/settings",
        "headers": [(b"host", b"localhost:8010")],
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    await mw(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 403


# ---------------------------------------------------------------------------
# 3. Pairing codes, default "control", persistence (0o600, SHA-256), rate limit
# ---------------------------------------------------------------------------


def test_pairing_code_defaults_to_control_single_use_and_storage_security(
    isolated_remote_access,
):
    tmp_path, _clock = isolated_remote_access
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)

    code_resp = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "Tori iPhone"},
    )
    assert code_resp.status_code == 200
    body = code_resp.json()
    code = body["code"]
    assert len(code) == 6 and code.isdigit()
    # Default permission is now "control" (Full control)
    assert body["permission"] == "control"

    # Redeem once -> 200 + HttpOnly SameSite=Lax cookie
    pair_resp = remote_client.post(
        "/api/remote-access/pair",
        json={"code": code},
        headers={"x-forwarded-proto": "https"},
    )
    assert pair_resp.status_code == 200
    pair_data = pair_resp.json()
    assert pair_data["authenticated"] is True
    assert pair_data["permission"] == "control"
    assert pair_data["label"] == "Tori iPhone"
    assert pair_data["csrf_token"]

    raw_cookie = pair_resp.cookies.get(SESSION_COOKIE_NAME)
    assert raw_cookie

    # Session endpoint re-hydrates csrf_token and reports is_remote=True
    sess_resp = remote_client.get(
        "/api/remote-access/session",
        cookies={SESSION_COOKIE_NAME: raw_cookie},
    )
    assert sess_resp.status_code == 200
    sess_data = sess_resp.json()
    assert sess_data["authenticated"] is True
    assert sess_data["is_remote"] is True
    assert sess_data["csrf_token"] == pair_data["csrf_token"]

    set_cookie = pair_resp.headers.get("set-cookie", "")
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie or "SameSite=Lax" in set_cookie
    assert "Path=/" in set_cookie
    assert "Secure" in set_cookie

    # Verify remote_devices.json permissions (0o600) and no plaintext token
    store_file = tmp_path / "remote_devices.json"
    assert store_file.exists()
    mode = stat.S_IMODE(os.stat(store_file).st_mode)
    assert mode == 0o600
    raw_text = store_file.read_text(encoding="utf-8")
    assert raw_cookie not in raw_text
    stored = json.loads(raw_text)
    assert len(stored["devices"]) == 1
    assert stored["devices"][0]["token_hash"] == ra_svc._hash_token(raw_cookie)

    # Single-use: second attempt with same code fails with 401
    second = remote_client.post("/api/remote-access/pair", json={"code": code})
    assert second.status_code == 401

    # Local device listing never exposes secrets
    devices_resp = local_client.get("/api/remote-access/devices")
    assert devices_resp.status_code == 200
    devices = devices_resp.json()["devices"]
    assert len(devices) == 1
    assert "token_hash" not in devices[0]
    assert "csrf_token" not in devices[0]


def test_pairing_code_expires_after_5_minutes(isolated_remote_access):
    _tmp_path, clock = isolated_remote_access
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)

    code = local_client.post("/api/remote-access/pairing-code", json={}).json()["code"]
    clock.advance(PAIRING_CODE_TTL_SECONDS + 1)

    resp = remote_client.post("/api/remote-access/pair", json={"code": code})
    assert resp.status_code == 401


def test_pairing_rate_limit_429_and_window_reset(isolated_remote_access):
    _tmp_path, clock = isolated_remote_access
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)

    valid_code = local_client.post("/api/remote-access/pairing-code", json={}).json()["code"]

    for _ in range(PAIRING_MAX_FAILURES):
        r = remote_client.post("/api/remote-access/pair", json={"code": "000000"})
        assert r.status_code == 401

    blocked = remote_client.post("/api/remote-access/pair", json={"code": valid_code})
    assert blocked.status_code == 429
    assert int(blocked.headers.get("retry-after", "0")) >= 1

    clock.advance(PAIRING_RATE_WINDOW_SECONDS + 1)
    fresh_code = local_client.post("/api/remote-access/pairing-code", json={}).json()["code"]
    ok = remote_client.post("/api/remote-access/pair", json={"code": fresh_code})
    assert ok.status_code == 200


# ---------------------------------------------------------------------------
# 4. CSRF & Origin checks on remote HTTP mutations and WebSockets
# ---------------------------------------------------------------------------


def test_csrf_and_origin_enforcement_on_remote_mutations():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))

    _enable_remote_access(local_client, tailscale_host="mymac.tail123.ts.net")
    paired = _pair_new_device(
        local_client, remote_client, permission="interact", enable_remote=False
    )

    # Missing CSRF -> 403
    assert remote_client.post("/api/tasks", json={"title": "Test"}).status_code == 403

    # Wrong CSRF -> 403
    assert (
        remote_client.post(
            "/api/tasks",
            json={"title": "Test"},
            headers={CSRF_HEADER_NAME: "wrong-token"},
        ).status_code
        == 403
    )

    # Valid CSRF + no Origin -> 200
    assert (
        remote_client.post(
            "/api/tasks",
            json={"title": "Test"},
            headers={CSRF_HEADER_NAME: paired["csrf_token"]},
        ).status_code
        == 200
    )

    # Valid CSRF + exact matching Tailscale Origin -> 200
    assert (
        remote_client.post(
            "/api/tasks",
            json={"title": "Test"},
            headers={
                CSRF_HEADER_NAME: paired["csrf_token"],
                "Origin": "https://mymac.tail123.ts.net",
            },
        ).status_code
        == 200
    )

    # Valid CSRF + foreign Origin -> 403
    assert (
        remote_client.post(
            "/api/tasks",
            json={"title": "Test"},
            headers={
                CSRF_HEADER_NAME: paired["csrf_token"],
                "Origin": "https://evil.example.com",
            },
        ).status_code
        == 403
    )


def test_remote_websocket_rejects_missing_or_foreign_origin():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _pair_new_device(local_client, remote_client, permission="control")

    # Missing Origin on remote WebSocket MUST be rejected with 1008
    with pytest.raises(WebSocketDisconnect) as exc_missing:
        with remote_client.websocket_connect("/ws/chat"):
            pass
    assert exc_missing.value.code == 1008

    # Foreign Origin on remote WebSocket MUST be rejected with 1008
    with pytest.raises(WebSocketDisconnect) as exc_foreign:
        with remote_client.websocket_connect(
            "/ws/chat", headers={"Origin": "https://evil.example.com"}
        ):
            pass
    assert exc_foreign.value.code == 1008

    # Exact matching Origin succeeds
    with remote_client.websocket_connect(
        "/ws/chat", headers={"Origin": "http://testserver"}
    ) as ws:
        msg = ws.receive_json()
        assert msg["channel"] == "chat"
        assert msg["tools_allowed"] is True


# ---------------------------------------------------------------------------
# 5. Three permission levels (view / interact / control) & Mac-only blocklist
# ---------------------------------------------------------------------------


def test_view_permission_allowlist_and_blocks():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="view")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}
    origin = {"Origin": "http://testserver"}

    # SPA reloads and GET /api/settings work for view
    for path in (
        "/tasks",
        "/agents",
        "/settings",
        "/api/health",
        "/api/settings",
        "/api/dashboard",
        "/api/tasks",
        "/api/agents",
        "/api/specs",
        "/api/chat/history",
        "/api/chat/models",
        "/api/notifications",
        "/api/notifications/unread/count",
        "/api/remote-access/session",
        "/api/chat/tool-approvals/pending",
    ):
        resp = remote_client.get(path)
        assert resp.status_code == 200, f"view should allow GET {path}"
        if path == "/api/dashboard":
            body = resp.json()
            assert body["is_remote"] is True
            assert body["device_id"] == paired["device_id"]
            assert body["permission"] == "view"
            assert body["tools_allowed"] is False

    # Read-only real WebSockets allowed for view
    for ws_path in (
        "/api/ws/notifications",
        "/api/ws/dashboard/data",
        "/api/ws/grants/state",
        "/api/ws/locks/state",
    ):
        with remote_client.websocket_connect(ws_path, headers=origin) as ws:
            assert ws.receive_json()["channel"]

    # /ws/chat is blocked for view
    with pytest.raises(WebSocketDisconnect) as exc_chat:
        with remote_client.websocket_connect("/ws/chat", headers=origin):
            pass
    assert exc_chat.value.code == 1008

    # All write / control routes denied (403)
    for method, path in (
        ("POST", "/api/tasks"),
        ("PATCH", "/api/tasks/t1"),
        ("POST", "/api/tasks/delete-all"),
        ("POST", "/api/tasks/t1/commit"),
        ("POST", "/api/tasks/t1/handoff-runtime"),
        ("PUT", "/api/settings"),
        ("POST", "/api/agents/spawn"),
        ("POST", "/api/agents/a1/kill"),
        ("POST", "/api/push/subscribe"),
        ("DELETE", "/api/push/subscribe"),
        ("POST", "/api/notifications/n1/read"),
        ("POST", "/api/chat/tool-approvals/a1/approve"),
        ("POST", "/api/chat/tool-approvals/a1/deny"),
        ("POST", "/api/remote-access/pairing-code"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 403, f"view must deny {method} {path}"


def test_interact_permission_tightened_allowlist_and_tools_disabled():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="interact")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}
    origin = {"Origin": "http://testserver"}

    # GET /api/settings allowed
    assert remote_client.get("/api/settings").status_code == 200

    # Safe interact mutations allowed
    for method, path in (
        ("POST", "/api/tasks"),
        ("PATCH", "/api/tasks/t1"),
        ("PUT", "/api/tasks/t1"),
        ("POST", "/api/tasks/t1/close"),
        ("POST", "/api/tasks/t1/reopen"),
        ("POST", "/api/tasks/reorder"),
        ("PUT", "/api/chat/history"),
        ("POST", "/api/push/subscribe"),
        ("DELETE", "/api/push/subscribe"),
        ("POST", "/api/notifications/n1/read"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 200, f"interact should allow {method} {path}"

    # /ws/chat allowed for interact, but tools_allowed is False
    with remote_client.websocket_connect("/ws/chat", headers=origin) as ws:
        msg = ws.receive_json()
        assert msg["channel"] == "chat"
        assert msg["permission"] == "interact"
        assert msg["tools_allowed"] is False

    # Dangerous task actions, settings writes, agent control, approvals, and Mac-only routes MUST be 403
    for method, path in (
        ("POST", "/api/tasks/delete-all"),
        ("POST", "/api/tasks/t1/commit"),
        ("POST", "/api/tasks/t1/handoff-runtime"),
        ("PUT", "/api/settings"),
        ("POST", "/api/agents/spawn"),
        ("POST", "/api/agents/a1/kill"),
        ("POST", "/api/chat/tool-approvals/a1/approve"),
        ("POST", "/api/chat/tool-approvals/a1/deny"),
        ("POST", "/api/remote-access/pairing-code"),
        ("PUT", "/api/remote-access/config"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 403, f"interact must deny {method} {path}"


def test_control_permission_full_app_access_except_mac_only_blocklist():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="control")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}
    origin = {"Origin": "http://testserver"}

    # Full control can read/write settings, start/kill agents, write files, push git, approve tools
    for method, path in (
        ("GET", "/api/settings"),
        ("PUT", "/api/settings"),
        ("POST", "/api/agents/spawn"),
        ("POST", "/api/agents/a1/kill"),
        ("POST", "/api/files/write"),
        ("POST", "/api/git/push"),
        ("POST", "/api/chat/tool-approvals/a1/approve"),
        ("POST", "/api/chat/tool-approvals/a1/deny"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 200, f"control should allow {method} {path}"

    # All real app WebSockets allowed for control
    for ws_path in (
        "/ws/chat",
        "/api/ws/notifications",
        "/api/ws/dashboard/data",
        "/api/ws/grants/state",
        "/api/ws/locks/state",
        "/api/ws/agents/state",
    ):
        with remote_client.websocket_connect(ws_path, headers=origin) as ws:
            msg = ws.receive_json()
            assert msg["channel"]
            if ws_path == "/ws/chat":
                assert msg["tools_allowed"] is True

    # Strict Mac-only routes MUST stay 403 even for control
    for method, path in (
        ("GET", "/api/remote-access/status"),
        ("PUT", "/api/remote-access/config"),
        ("POST", "/api/remote-access/pairing-code"),
        ("GET", "/api/remote-access/devices"),
        ("PATCH", f"/api/remote-access/devices/{paired['device_id']}/permission"),
        ("POST", f"/api/remote-access/devices/{paired['device_id']}/revoke"),
        ("GET", "/api/engine/identity"),
        ("POST", "/api/engine/adopt-check"),
        ("POST", "/api/internal/reload-state"),
        ("POST", "/api/internal/promote-standby"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 403, f"control must still deny Mac-only {method} {path}"


@pytest.mark.asyncio
async def test_tool_execution_gated_by_remote_tools_allowed(monkeypatch):
    from services import chat_providers, tool_executor

    async def _fake_exec(name: str, args: dict[str, Any]) -> str:
        return f"ran:{name}"

    monkeypatch.setattr(chat_providers, "execute_tool", _fake_exec)

    # control -> allowed
    tok_ctrl = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_1", "permission": "control"}
    )
    try:
        assert remote_tools_allowed() is True
        res = await chat_providers._execute_tool_timed("read_file", {"path": "x"}, "op1", "tool")
        assert res == "ran:read_file"
    finally:
        REMOTE_REQUEST_CTX.reset(tok_ctrl)

    # interact -> blocked
    tok_int = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_2", "permission": "interact"}
    )
    try:
        assert remote_tools_allowed() is False
        with pytest.raises(PermissionError):
            await chat_providers._execute_tool_timed("read_file", {"path": "x"}, "op2", "tool")
        with pytest.raises(PermissionError):
            await tool_executor.execute_tool("read_file", {"path": "x"})
    finally:
        REMOTE_REQUEST_CTX.reset(tok_int)

    # view -> blocked
    tok_view = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_3", "permission": "view"}
    )
    try:
        assert remote_tools_allowed() is False
        with pytest.raises(PermissionError):
            await chat_providers._execute_tool_timed("read_file", {"path": "x"}, "op3", "tool")
    finally:
        REMOTE_REQUEST_CTX.reset(tok_view)


def test_live_permission_upgrade_from_local_settings():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="view")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}

    assert remote_client.put("/api/settings", headers=csrf).status_code == 403

    patch_resp = local_client.patch(
        f"/api/remote-access/devices/{paired['device_id']}/permission",
        json={"permission": "control"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["permission"] == "control"

    put_resp = remote_client.put("/api/settings", headers=csrf)
    assert put_resp.status_code == 200
    assert put_resp.json()["tools_allowed"] is True


# ---------------------------------------------------------------------------
# 6. Turning phone access off refuses paired devices & closes live WS
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disable_remote_access_immediately_refuses_and_closes_ws():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="control")
    device_id = paired["device_id"]

    # Confirm paired device works while enabled
    assert remote_client.get("/api/tasks").status_code == 200

    # Register an active WS handle to verify turning off closes it
    closed_calls: list[tuple[int, str]] = []

    class DummyWS:
        async def close(self, code: int = 1000, reason: str = "") -> None:
            closed_calls.append((code, reason))

    register_remote_ws(device_id, DummyWS())
    assert remote_access_service.get_active_remote_ws_count(device_id) == 1

    # Turn phone access off via local config endpoint
    off_resp = local_client.put("/api/remote-access/config", json={"enabled": False})
    assert off_resp.status_code == 200
    assert off_resp.json()["enabled"] is False

    # Active WS was closed immediately
    assert len(closed_calls) == 1
    assert closed_calls[0][0] == 1008
    assert remote_access_service.get_active_remote_ws_count() == 0

    # Paired device immediately gets 503 on API routes
    assert remote_client.get("/api/tasks").status_code == 503
    assert remote_client.get("/api/dashboard").status_code == 503

    # Session endpoint returns enabled=False, authenticated=False, is_remote=True
    sess = remote_client.get("/api/remote-access/session")
    assert sess.status_code == 200
    assert sess.json()["enabled"] is False
    assert sess.json()["authenticated"] is False
    assert sess.json()["is_remote"] is True

    # SPA shell still loads so UI can render "Phone access is turned off"
    assert remote_client.get("/").status_code == 200

    # WebSocket connections are refused with 1008
    with pytest.raises(WebSocketDisconnect) as exc:
        with remote_client.websocket_connect(
            "/ws/chat", headers={"Origin": "http://testserver"}
        ):
            pass
    assert exc.value.code == 1008


@pytest.mark.asyncio
async def test_middleware_auto_registers_ws_and_closes_on_revoke():
    """Verify RemoteDeviceAuthMiddleware registers live WS handles automatically."""
    remote_access_service.update_config(enabled=True)
    code = remote_access_service.generate_pairing_code(permission="control")["code"]
    session_info, raw_token = remote_access_service.pair_device(code)
    device_id = session_info["device_id"]

    ws_accepted = asyncio.Event()
    ws_disconnected = asyncio.Event()

    async def streaming_ws_app(scope, receive, send):
        await receive()  # websocket.connect
        await send({"type": "websocket.accept"})
        ws_accepted.set()
        # Simulate a long-lived /ws/chat connection waiting for client or revoke
        msg = await receive()
        if msg.get("type") == "websocket.disconnect":
            ws_disconnected.set()

    mw = ListenerTagMiddleware(RemoteDeviceAuthMiddleware(streaming_ws_app), listener="remote")

    sent_frames: list[dict[str, Any]] = []
    connect_sent = False

    async def receive():
        nonlocal connect_sent
        if not connect_sent:
            connect_sent = True
            return {"type": "websocket.connect"}
        # Block forever unless cancelled/closed by middleware
        await asyncio.Future()

    async def send(msg):
        sent_frames.append(msg)

    scope = {
        "type": "websocket",
        "scheme": "ws",
        "path": "/ws/chat",
        "headers": [
            (b"host", b"localhost:8010"),
            (b"origin", b"http://localhost:8010"),
            (b"cookie", f"{SESSION_COOKIE_NAME}={raw_token}".encode("latin-1")),
        ],
    }

    task = asyncio.create_task(mw(scope, receive, send))
    await asyncio.wait_for(ws_accepted.wait(), timeout=2.0)

    # Middleware automatically registered the live WebSocket!
    assert remote_access_service.get_active_remote_ws_count(device_id) == 1

    # Revoking the device immediately sends websocket.close(1008) and terminates task
    revoked = await remote_access_service.revoke_device(device_id)
    assert revoked is True
    await asyncio.wait_for(task, timeout=2.0)

    close_frames = [m for m in sent_frames if m.get("type") == "websocket.close"]
    assert len(close_frames) == 1
    assert close_frames[0]["code"] == 1008
    assert remote_access_service.get_active_remote_ws_count(device_id) == 0


# ---------------------------------------------------------------------------
# 7. Active WebSocket registry, instant revocation, push cleanup, & logout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revoke_device_closes_active_ws_and_calls_push_cleanup(monkeypatch):
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="interact")
    device_id = paired["device_id"]

    closed_calls: list[tuple[int, str]] = []

    class DummyWS:
        async def close(self, code: int = 1000, reason: str = "") -> None:
            closed_calls.append((code, reason))

    register_remote_ws(device_id, DummyWS())
    register_remote_ws(device_id, DummyWS())
    assert remote_access_service.get_active_remote_ws_count(device_id) == 2

    removed_push_for: list[str] = []
    from services import push as push_mod

    monkeypatch.setattr(
        push_mod.push_service,
        "remove_subscriptions_for_device",
        lambda did: removed_push_for.append(did),
        raising=False,
    )

    revoke_resp = local_client.post(f"/api/remote-access/devices/{device_id}/revoke")
    assert revoke_resp.status_code == 200
    assert revoke_resp.json() == {"revoked": True, "device_id": device_id}

    assert len(closed_calls) == 2
    assert all(code == 1008 and reason == "Device revoked" for code, reason in closed_calls)
    assert remote_access_service.get_active_remote_ws_count(device_id) == 0
    assert removed_push_for == [device_id]

    assert remote_client.get("/api/dashboard").status_code == 401
    assert remote_client.get("/api/remote-access/session").json()["authenticated"] is False


def test_unregister_remote_ws_and_logout_flow():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="interact")
    device_id = paired["device_id"]

    ws = object()
    register_remote_ws(device_id, ws)
    assert remote_access_service.get_active_remote_ws_count(device_id) == 1
    unregister_remote_ws(device_id, ws)
    assert remote_access_service.get_active_remote_ws_count(device_id) == 0

    assert local_client.get("/api/remote-access/status").json()["device_count"] == 1

    logout_resp = remote_client.post(
        "/api/remote-access/logout",
        headers={CSRF_HEADER_NAME: paired["csrf_token"]},
    )
    assert logout_resp.status_code == 200
    assert logout_resp.json() == {"ok": True, "logged_out": True}

    assert local_client.get("/api/remote-access/status").json()["device_count"] == 0
    assert remote_client.get("/api/dashboard").status_code == 401


# ---------------------------------------------------------------------------
# 8. Local config management, Tailscale auto-detect, and live listener hooks
# ---------------------------------------------------------------------------


def test_local_status_tailscale_autodetect_and_config_management(monkeypatch):
    monkeypatch.setattr(
        remote_access_router,
        "detect_tailscale_status",
        lambda: {
            "detected_tailscale_host": "macbook.tail99.ts.net",
            "funnel_enabled": True,
        },
    )
    started: list[Any] = []
    stopped: list[int] = []

    async def _fake_start(app):
        started.append(app)
        return True

    async def _fake_stop():
        stopped.append(1)

    monkeypatch.setattr(remote_access_router, "_start_listener_live", _fake_start)
    monkeypatch.setattr(remote_access_router, "_stop_listener_live", _fake_stop)

    local_client = TestClient(_build_test_app(remote_listener=False))

    initial = local_client.get("/api/remote-access/status")
    assert initial.status_code == 200
    assert initial.json() == {
        "enabled": False,
        "port": 8010,
        "tailscale_host": "",
        "device_count": 0,
        "detected_tailscale_host": "macbook.tail99.ts.net",
        "funnel_enabled": True,
        "listening": False,
        "listener_error": None,
    }

    # Enabling triggers live listener start
    updated = local_client.put(
        "/api/remote-access/config",
        json={"enabled": True, "tailscale_host": "macbook.tail99.ts.net"},
    )
    assert updated.status_code == 200
    assert updated.json()["enabled"] is True
    assert len(started) == 1

    # Disabling triggers live listener stop
    disabled = local_client.put(
        "/api/remote-access/config",
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False
    assert len(stopped) == 1

    # Invalid host rejected
    assert (
        local_client.put(
            "/api/remote-access/config",
            json={"tailscale_host": "bad host/path"},
        ).status_code
        == 400
    )

    # Invalid permission rejected
    assert (
        local_client.post(
            "/api/remote-access/pairing-code",
            json={"permission": "root"},
        ).status_code
        == 400
    )

    # Unknown device revoke / permission update -> 404
    assert local_client.post("/api/remote-access/devices/dev_missing/revoke").status_code == 404
    assert (
        local_client.patch(
            "/api/remote-access/devices/dev_missing/permission",
            json={"permission": "view"},
        ).status_code
        == 404
    )


def test_remote_listener_capture_signals_noop_preserves_sigterm():
    from contextlib import nullcontext
    import uvicorn

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    cfg = uvicorn.Config(FastAPI(), host="127.0.0.1", port=8010, lifespan="off")
    server = uvicorn.Server(cfg)
    server.capture_signals = lambda: nullcontext()
    with server.capture_signals():
        assert signal.getsignal(signal.SIGTERM) is prev_sigterm
    assert signal.getsignal(signal.SIGTERM) is prev_sigterm


# ---------------------------------------------------------------------------
# 9. Review #2 security & runtime fixes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_interact_device_cannot_run_mutating_slash_commands(monkeypatch):
    from routers import chat as chat_router

    commit_called = False

    async def _fail_commit(msg: str) -> str:
        nonlocal commit_called
        commit_called = True
        return f"committed:{msg}"

    monkeypatch.setattr(chat_router.ostk, "commit", _fail_commit)

    sent: list[dict[str, Any]] = []

    class DummyWS:
        async def send_json(self, payload: dict[str, Any]) -> None:
            sent.append(payload)

    tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_interact", "permission": "interact"}
    )
    try:
        for cmd in ("/commit test message", "/build-spec my-spec", "/saa 123", "/diagnose bug", "/fix issue"):
            sent.clear()
            handled = await chat_router._handle_slash_command(cmd, DummyWS())
            assert handled is True
            text_frames = [m["data"] for m in sent if m.get("type") == "text"]
            assert text_frames, f"expected response frame for {cmd}"
            assert "Full control" in text_frames[0]
            assert any(m.get("type") == "done" for m in sent)
        assert commit_called is False
    finally:
        REMOTE_REQUEST_CTX.reset(tok)


@pytest.mark.asyncio
async def test_interact_device_cannot_invoke_gemini_cli_or_antigravity(monkeypatch):
    from services import antigravity_provider, chat_providers, gemini_cli_provider
    from services import provider_detection

    cli_called = False
    ag_called = False

    async def _cli_avail() -> bool:
        return True

    async def _fail_cli(*args, **kwargs) -> str:
        nonlocal cli_called
        cli_called = True
        return "ran-cli"

    async def _ag_status() -> str:
        return "ready"

    async def _fail_ag(*args, **kwargs) -> str:
        nonlocal ag_called
        ag_called = True
        return "ran-ag"

    async def _no_key(_name: str) -> str:
        return ""

    async def _no_vertex() -> dict[str, Any]:
        return {"available": False}

    monkeypatch.setattr(gemini_cli_provider, "is_gemini_cli_available", _cli_avail)
    monkeypatch.setattr(gemini_cli_provider, "stream_chat", _fail_cli)
    monkeypatch.setattr(antigravity_provider, "status", _ag_status)
    monkeypatch.setattr(antigravity_provider, "stream_chat", _fail_ag)
    monkeypatch.setattr(chat_providers, "_resolve_api_key", _no_key)
    monkeypatch.setattr(provider_detection, "detect_vertex_gemini", _no_vertex)

    sent: list[dict[str, Any]] = []

    class DummyWS:
        async def send_json(self, payload: dict[str, Any]) -> None:
            sent.append(payload)

    svc = chat_providers.chat_service
    tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_interact", "permission": "interact"}
    )
    try:
        for pathway in ("gemini_cli", "antigravity", "auto"):
            sent.clear()
            out = await svc.stream_gemini(
                [{"role": "user", "content": "run ls"}],
                DummyWS(),
                system_instruction="sys",
                gemini_pathway=pathway,
            )
            assert out == ""
            assert any(
                m.get("type") == "error" and "Full control" in str(m.get("data", ""))
                for m in sent
            ), f"expected Full control error for pathway={pathway}, got {sent}"
        assert cli_called is False
        assert ag_called is False
    finally:
        REMOTE_REQUEST_CTX.reset(tok)


@pytest.mark.asyncio
async def test_update_device_permission_immediately_closes_active_websockets():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="control")
    device_id = paired["device_id"]

    closed_calls: list[tuple[int, str]] = []

    class DummyWS:
        async def close(self, code: int = 1000, reason: str = "") -> None:
            closed_calls.append((code, reason))

    register_remote_ws(device_id, DummyWS())
    register_remote_ws(device_id, DummyWS())
    assert remote_access_service.get_active_remote_ws_count(device_id) == 2

    resp = local_client.patch(
        f"/api/remote-access/devices/{device_id}/permission",
        json={"permission": "view"},
    )
    assert resp.status_code == 200
    assert resp.json()["permission"] == "view"

    assert len(closed_calls) == 2
    assert all(
        code == 1008 and reason == "Permission updated"
        for code, reason in closed_calls
    )
    assert remote_access_service.get_active_remote_ws_count(device_id) == 0


@pytest.mark.parametrize(
    "doc_path",
    [
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
    ],
)
def test_remote_listener_blocks_openapi_and_docs_with_404(doc_path):
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)

    # Unauthenticated on :8010 -> 404
    unauth_resp = remote_client.get(doc_path)
    assert unauth_resp.status_code == 404

    # Authenticated even with "control" on :8010 -> still 404
    _pair_new_device(local_client, remote_client, permission="control", enable_remote=False)
    auth_resp = remote_client.get(doc_path)
    assert auth_resp.status_code == 404

    # Local :8000 still serves /openapi.json, /docs, /redoc
    if doc_path != "/docs/oauth2-redirect":
        assert local_client.get(doc_path).status_code == 200


def test_remote_status_and_config_expose_listener_state(monkeypatch):
    monkeypatch.setattr(
        remote_access_router,
        "_get_listener_state_live",
        lambda: {
            "listening": False,
            "listener_error": "Could not bind port 8010 (already in use or unavailable)",
        },
    )
    local_client = TestClient(_build_test_app(remote_listener=False))

    status_resp = local_client.get("/api/remote-access/status")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["listening"] is False
    assert "8010" in status_data["listener_error"]

    cfg_resp = local_client.put("/api/remote-access/config", json={"enabled": True})
    assert cfg_resp.status_code == 200
    cfg_data = cfg_resp.json()
    assert cfg_data["listening"] is False
    assert "8010" in cfg_data["listener_error"]

    monkeypatch.setattr(
        remote_access_router,
        "_get_listener_state_live",
        lambda: {"listening": True, "listener_error": None},
    )
    ok_resp = local_client.get("/api/remote-access/status")
    assert ok_resp.status_code == 200
    assert ok_resp.json()["listening"] is True
    assert ok_resp.json()["listener_error"] is None
