"""Tests for Phone Phase B Core: remote_access service, middleware, and router."""

from __future__ import annotations

import json
import os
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
    remote_access_service.reset_runtime_state()
    yield tmp_path, clock
    remote_access_service.reset_runtime_state()


def _build_test_app(*, remote_listener: bool = False):
    """Build a minimal FastAPI app with representative routes + remote_access router."""
    app = FastAPI()
    app.include_router(remote_access_router.router, prefix="/api")

    # Public static / pairing assets
    for static_path in (
        "/",
        "/index.html",
        "/pair",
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

    # View routes
    for get_path in (
        "/api/health",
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

    # Interact routes
    @app.post("/api/chat")
    @app.post("/api/chat/stream")
    @app.post("/api/chat/send")
    async def _chat_post():
        return {
            "ok": True,
            "is_remote": is_remote_request(),
            "permission": remote_permission(),
            "tools_allowed": remote_tools_allowed(),
        }

    @app.post("/api/tasks")
    @app.patch("/api/tasks/t1")
    @app.put("/api/tasks/t1")
    async def _tasks_write():
        return {"ok": True}

    @app.post("/api/push/subscribe")
    @app.delete("/api/push/subscribe")
    async def _push_sub():
        return {"ok": True}

    @app.post("/api/notifications/n1/read")
    async def _notif_read():
        return {"ok": True}

    # Control routes
    @app.post("/api/chat/tool-approvals/a1/approve")
    @app.post("/api/chat/tool-approvals/a1/deny")
    async def _tool_approval():
        return {
            "ok": True,
            "tools_allowed": remote_tools_allowed(),
        }

    # Local-only / forbidden-on-remote routes
    @app.get("/api/settings")
    @app.put("/api/settings")
    async def _settings():
        return {"ok": True, "is_remote": is_remote_request(), "tools_allowed": remote_tools_allowed()}

    @app.post("/api/files/write")
    async def _files_write():
        return {"ok": True}

    @app.post("/api/git/push")
    async def _git_push():
        return {"ok": True}

    @app.post("/api/terminal/exec")
    async def _terminal_exec():
        return {"ok": True}

    # WebSockets
    @app.websocket("/ws/events")
    async def _ws_events(ws: WebSocket):
        await ws.accept()
        await ws.send_json(
            {
                "channel": "events",
                "is_remote": is_remote_request(),
                "device_id": remote_device_id(),
                "permission": remote_permission(),
            }
        )
        await ws.close()

    @app.websocket("/ws/notifications")
    async def _ws_notifications(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"channel": "notifications"})
        await ws.close()

    @app.websocket("/ws/terminal")
    async def _ws_terminal(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"channel": "terminal"})
        await ws.close()

    @app.websocket("/ws/chat")
    async def _ws_chat(ws: WebSocket):
        await ws.accept()
        await ws.send_json({"channel": "chat"})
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
    permission: str = "interact",
    https_proto: bool = False,
) -> dict[str, Any]:
    code_resp = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": label, "permission": permission},
    )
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
    assert resp.json() == {"ok": True, "is_remote": False, "tools_allowed": True}

    assert local_client.put("/api/settings").status_code == 200
    assert local_client.post("/api/terminal/exec").status_code == 200
    assert local_client.post("/api/git/push").status_code == 200

    with local_client.websocket_connect("/ws/terminal") as ws:
        assert ws.receive_json() == {"channel": "terminal"}


# ---------------------------------------------------------------------------
# 2. Minimal unauthenticated pairing surface on :8010
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/index.html",
        "/pair",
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
    remote_client = TestClient(_build_test_app(remote_listener=True))
    resp = remote_client.get(path)
    assert resp.status_code == 200


def test_remote_unauthenticated_session_returns_false():
    remote_client = TestClient(_build_test_app(remote_listener=True))
    resp = remote_client.get("/api/remote-access/session")
    assert resp.status_code == 200
    assert resp.json() == {
        "authenticated": False,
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
        ("POST", "/api/chat"),
        ("POST", "/api/terminal/exec"),
    ],
)
def test_remote_unauthenticated_other_routes_return_401(method, path):
    remote_client = TestClient(_build_test_app(remote_listener=True))
    resp = remote_client.request(method, path)
    assert resp.status_code == 401


@pytest.mark.parametrize("ws_path", ["/ws/events", "/ws/notifications", "/ws/terminal"])
def test_remote_unauthenticated_websockets_closed_1008(ws_path):
    remote_client = TestClient(_build_test_app(remote_listener=True))
    with pytest.raises(WebSocketDisconnect) as exc:
        with remote_client.websocket_connect(ws_path):
            pass
    assert exc.value.code == 1008


@pytest.mark.asyncio
async def test_remote_path_traversal_rejected():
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
# 3. Pairing codes, persistence (0o600, SHA-256), cookies, rate limiting
# ---------------------------------------------------------------------------


def test_pairing_code_single_use_and_storage_security(isolated_remote_access):
    tmp_path, _clock = isolated_remote_access
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))

    code_resp = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "Tori iPhone"},
    )
    assert code_resp.status_code == 200
    body = code_resp.json()
    code = body["code"]
    assert len(code) == 6 and code.isdigit()
    # Default permission is "interact"
    assert body["permission"] == "interact"

    # Redeem once -> 200 + HttpOnly SameSite=Lax cookie
    pair_resp = remote_client.post(
        "/api/remote-access/pair",
        json={"code": code},
        headers={"x-forwarded-proto": "https"},
    )
    assert pair_resp.status_code == 200
    pair_data = pair_resp.json()
    assert pair_data["authenticated"] is True
    assert pair_data["permission"] == "interact"
    assert pair_data["label"] == "Tori iPhone"
    assert pair_data["csrf_token"]

    set_cookie = pair_resp.headers.get("set-cookie", "")
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie or "SameSite=Lax" in set_cookie
    assert "Path=/" in set_cookie
    assert "Secure" in set_cookie

    raw_cookie = pair_resp.cookies.get(SESSION_COOKIE_NAME)
    assert raw_cookie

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

    code = local_client.post("/api/remote-access/pairing-code", json={}).json()["code"]
    clock.advance(PAIRING_CODE_TTL_SECONDS + 1)

    resp = remote_client.post("/api/remote-access/pair", json={"code": code})
    assert resp.status_code == 401


def test_pairing_rate_limit_429_and_window_reset(isolated_remote_access):
    _tmp_path, clock = isolated_remote_access
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))

    valid_code = local_client.post("/api/remote-access/pairing-code", json={}).json()["code"]

    for _ in range(PAIRING_MAX_FAILURES):
        r = remote_client.post("/api/remote-access/pair", json={"code": "000000"})
        assert r.status_code == 401

    # Next attempt is rate-limited even with a valid code
    blocked = remote_client.post("/api/remote-access/pair", json={"code": valid_code})
    assert blocked.status_code == 429
    assert int(blocked.headers.get("retry-after", "0")) >= 1

    # After the 5-minute window, a fresh code succeeds
    clock.advance(PAIRING_RATE_WINDOW_SECONDS + 1)
    fresh_code = local_client.post("/api/remote-access/pairing-code", json={}).json()["code"]
    ok = remote_client.post("/api/remote-access/pair", json={"code": fresh_code})
    assert ok.status_code == 200


# ---------------------------------------------------------------------------
# 4. CSRF & Origin checks on state-changing remote requests
# ---------------------------------------------------------------------------


def test_csrf_and_origin_enforcement_on_remote_mutations():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))

    local_client.put(
        "/api/remote-access/config",
        json={"enabled": True, "tailscale_host": "mymac.tail123.ts.net"},
    )
    paired = _pair_new_device(local_client, remote_client, permission="interact")

    # Missing CSRF -> 403
    r_no_csrf = remote_client.post("/api/tasks", json={"title": "Test"})
    assert r_no_csrf.status_code == 403

    # Wrong CSRF -> 403
    r_bad_csrf = remote_client.post(
        "/api/tasks",
        json={"title": "Test"},
        headers={CSRF_HEADER_NAME: "wrong-token"},
    )
    assert r_bad_csrf.status_code == 403

    # Valid CSRF + no Origin -> 200
    r_ok = remote_client.post(
        "/api/tasks",
        json={"title": "Test"},
        headers={CSRF_HEADER_NAME: paired["csrf_token"]},
    )
    assert r_ok.status_code == 200

    # Valid CSRF + exact matching Tailscale Origin -> 200
    r_ts_origin = remote_client.post(
        "/api/tasks",
        json={"title": "Test"},
        headers={
            CSRF_HEADER_NAME: paired["csrf_token"],
            "Origin": "https://mymac.tail123.ts.net",
        },
    )
    assert r_ts_origin.status_code == 200

    # Valid CSRF + foreign Origin -> 403
    r_bad_origin = remote_client.post(
        "/api/tasks",
        json={"title": "Test"},
        headers={
            CSRF_HEADER_NAME: paired["csrf_token"],
            "Origin": "https://evil.example.com",
        },
    )
    assert r_bad_origin.status_code == 403


# ---------------------------------------------------------------------------
# 5. Three permission levels (view / interact / control) & strict allowlist
# ---------------------------------------------------------------------------


def test_view_permission_allowlist_and_blocks():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="view")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}

    for path in (
        "/api/health",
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

    # Read-only WebSockets allowed
    with remote_client.websocket_connect("/ws/events") as ws:
        msg = ws.receive_json()
        assert msg["is_remote"] is True
        assert msg["permission"] == "view"
    with remote_client.websocket_connect("/ws/notifications") as ws:
        assert ws.receive_json()["channel"] == "notifications"

    # Interact & control routes denied (403)
    for method, path in (
        ("POST", "/api/chat"),
        ("POST", "/api/chat/stream"),
        ("POST", "/api/chat/send"),
        ("POST", "/api/tasks"),
        ("PATCH", "/api/tasks/t1"),
        ("PUT", "/api/tasks/t1"),
        ("POST", "/api/push/subscribe"),
        ("DELETE", "/api/push/subscribe"),
        ("POST", "/api/notifications/n1/read"),
        ("POST", "/api/chat/tool-approvals/a1/approve"),
        ("POST", "/api/chat/tool-approvals/a1/deny"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 403, f"view must deny {method} {path}"


def test_interact_permission_allowlist_and_tools_disabled():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="interact")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}

    chat_resp = remote_client.post("/api/chat", headers=csrf)
    assert chat_resp.status_code == 200
    assert chat_resp.json()["is_remote"] is True
    assert chat_resp.json()["permission"] == "interact"
    assert chat_resp.json()["tools_allowed"] is False

    for method, path in (
        ("POST", "/api/chat/stream"),
        ("POST", "/api/chat/send"),
        ("POST", "/api/tasks"),
        ("PATCH", "/api/tasks/t1"),
        ("PUT", "/api/tasks/t1"),
        ("POST", "/api/push/subscribe"),
        ("DELETE", "/api/push/subscribe"),
        ("POST", "/api/notifications/n1/read"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 200, f"interact should allow {method} {path}"

    # Control-only routes denied
    assert remote_client.post("/api/chat/tool-approvals/a1/approve", headers=csrf).status_code == 403
    assert remote_client.post("/api/chat/tool-approvals/a1/deny", headers=csrf).status_code == 403


def test_control_permission_allows_tool_approvals_but_blocks_local_only_routes():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="control")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}

    approve_resp = remote_client.post("/api/chat/tool-approvals/a1/approve", headers=csrf)
    assert approve_resp.status_code == 200
    assert approve_resp.json()["tools_allowed"] is True

    deny_resp = remote_client.post("/api/chat/tool-approvals/a1/deny", headers=csrf)
    assert deny_resp.status_code == 200

    # Local-only management, settings, filesystem, git, terminal routes MUST stay 403
    for method, path in (
        ("GET", "/api/settings"),
        ("PUT", "/api/settings"),
        ("GET", "/api/remote-access/status"),
        ("PUT", "/api/remote-access/config"),
        ("POST", "/api/remote-access/pairing-code"),
        ("GET", "/api/remote-access/devices"),
        ("PATCH", f"/api/remote-access/devices/{paired['device_id']}/permission"),
        ("POST", f"/api/remote-access/devices/{paired['device_id']}/revoke"),
        ("POST", "/api/files/write"),
        ("POST", "/api/git/push"),
        ("POST", "/api/terminal/exec"),
    ):
        resp = remote_client.request(method, path, headers=csrf)
        assert resp.status_code == 403, f"control must still deny {method} {path}"

    # Non-allowlisted WebSockets closed with 1008
    for ws_path in ("/ws/terminal", "/ws/chat"):
        with pytest.raises(WebSocketDisconnect) as exc:
            with remote_client.websocket_connect(ws_path):
                pass
        assert exc.value.code == 1008


def test_live_permission_upgrade_from_local_settings():
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="view")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}

    assert remote_client.post("/api/chat", headers=csrf).status_code == 403

    patch_resp = local_client.patch(
        f"/api/remote-access/devices/{paired['device_id']}/permission",
        json={"permission": "control"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["permission"] == "control"

    chat_resp = remote_client.post("/api/chat", headers=csrf)
    assert chat_resp.status_code == 200
    assert chat_resp.json()["tools_allowed"] is True


# ---------------------------------------------------------------------------
# 6. Active WebSocket registry, instant revocation, push cleanup, & logout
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

    ws1 = DummyWS()
    ws2 = DummyWS()
    register_remote_ws(device_id, ws1)
    register_remote_ws(device_id, ws2)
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

    # All active WebSockets were closed with 1008 + "Device revoked"
    assert len(closed_calls) == 2
    assert all(code == 1008 and reason == "Device revoked" for code, reason in closed_calls)
    assert remote_access_service.get_active_remote_ws_count(device_id) == 0

    # Push subscription cleanup was invoked for device_id
    assert removed_push_for == [device_id]

    # Existing cookie is immediately invalid (401)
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

    # Active device count is 1 before logout
    assert local_client.get("/api/remote-access/status").json()["device_count"] == 1

    logout_resp = remote_client.post(
        "/api/remote-access/logout",
        headers={CSRF_HEADER_NAME: paired["csrf_token"]},
    )
    assert logout_resp.status_code == 200
    assert logout_resp.json() == {"ok": True, "logged_out": True}

    # Device count drops to 0 and old cookie no longer authenticates
    assert local_client.get("/api/remote-access/status").json()["device_count"] == 0
    assert remote_client.get("/api/dashboard").status_code == 401


# ---------------------------------------------------------------------------
# 7. Local config management validation
# ---------------------------------------------------------------------------


def test_local_status_and_config_management():
    local_client = TestClient(_build_test_app(remote_listener=False))

    initial = local_client.get("/api/remote-access/status")
    assert initial.status_code == 200
    assert initial.json() == {
        "enabled": False,
        "port": 8010,
        "tailscale_host": "",
        "device_count": 0,
    }

    updated = local_client.put(
        "/api/remote-access/config",
        json={"enabled": True, "tailscale_host": "macbook.tail99.ts.net"},
    )
    assert updated.status_code == 200
    assert updated.json() == {
        "enabled": True,
        "port": 8010,
        "tailscale_host": "macbook.tail99.ts.net",
        "device_count": 0,
    }

    # Invalid host rejected
    bad_host = local_client.put(
        "/api/remote-access/config",
        json={"tailscale_host": "bad host/path"},
    )
    assert bad_host.status_code == 400

    # Invalid permission rejected
    bad_perm = local_client.post(
        "/api/remote-access/pairing-code",
        json={"permission": "root"},
    )
    assert bad_perm.status_code == 400

    # Unknown device revoke / permission update -> 404
    assert local_client.post("/api/remote-access/devices/dev_missing/revoke").status_code == 404
    assert (
        local_client.patch(
            "/api/remote-access/devices/dev_missing/permission",
            json={"permission": "view"},
        ).status_code
        == 404
    )
