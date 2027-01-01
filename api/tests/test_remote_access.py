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
    SESSION_TTL_DAYS,
    WS_TICKET_TTL_SECONDS,
    ListenerTagMiddleware,
    RemoteDeviceAuthMiddleware,
    REMOTE_REQUEST_CTX,
    is_remote_request,
    register_remote_sse,
    register_remote_ws,
    remote_access_service,
    remote_device_id,
    remote_device_label,
    remote_permission,
    remote_tools_allowed,
    unregister_remote_sse,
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
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    clock = FakeClock()
    monkeypatch.setattr(remote_access_service, "_clock", clock)
    # Prevent live tailscale and network interface subprocess calls in unit tests by default.
    monkeypatch.setattr(
        remote_access_router,
        "detect_tailscale_status",
        lambda: {"detected_tailscale_host": "", "funnel_enabled": False},
    )
    monkeypatch.setattr(
        remote_access_router,
        "get_wake_on_lan_info",
        lambda: {"wake_mac": None, "wake_broadcast": None, "ip": None},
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
                "device_label": remote_device_label(),
                "permission": remote_permission(),
                "tools_allowed": remote_tools_allowed(),
            }

    @app.get("/api/events")
    async def _events_probe():
        return {
            "channel": "sse",
            "is_remote": is_remote_request(),
            "device_id": remote_device_id(),
            "device_label": remote_device_label(),
            "permission": remote_permission(),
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
    @app.post("/api/push/unsubscribe")
    @app.post("/api/push/register-apns")
    @app.post("/api/push/unregister-apns")
    @app.delete("/api/push/subscribe")
    async def _push_sub():
        return {"ok": True}

    @app.delete("/api/settings/data")
    async def _settings_delete_data():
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

    # Plan progress, linked tasks, repos, and Release 1E / 3E workflow routes
    for plan_get_path in (
        "/api/specs/by-id/spec-1/receipts",
        "/api/specs/by-id/spec-1/report",
        "/api/specs/by-id/spec-1/tasks",
        "/api/specs/user/my-plan.md/tasks",
        "/api/workflows",
        "/api/workflows/plan-templates",
        "/api/workflows/wf-1",
        "/api/workflows/wf-1/status",
        "/api/workflows/wf-1/runs",
        "/api/workflows/runs/run-1",
        "/api/projects/repos",
    ):
        @app.get(plan_get_path)
        async def _plan_or_wf_get(p=plan_get_path):
            return {"ok": True, "path": p, "permission": remote_permission()}

    for wf_interact_post in (
        "/api/workflows/wf-1/pause",
        "/api/workflows/wf-1/stop",
        "/api/workflows/runs/run-1/pause",
        "/api/workflows/runs/run-1/stop",
    ):
        @app.post(wf_interact_post)
        async def _wf_pause_stop(p=wf_interact_post):
            return {"ok": True, "path": p, "permission": remote_permission()}

    for wf_control_post in (
        "/api/workflows/wf-1/run",
        "/api/specs/user/my-plan.md/build",
        "/api/workflows/wf-1/raise-limit-request",
        "/api/workflows/runs/run-1/raise-limit-request",
        "/api/specs/by-id/spec-1/report",
        "/api/specs/by-id/spec-1/handoff-token",
        "/api/specs/user/my-plan.md/link-commit",
    ):
        @app.post(wf_control_post)
        async def _wf_control_action(p=wf_control_post):
            return {"ok": True, "path": p, "permission": remote_permission()}

    # Strict Mac-only internal/engine and approval routes
    @app.get("/api/engine/identity")
    @app.post("/api/engine/adopt-check")
    @app.post("/api/internal/reload-state")
    @app.post("/api/internal/promote-standby")
    @app.post("/api/workflows/wf-1/approve-limit-raise")
    @app.post("/api/workflows/runs/run-1/approve-limit-raise")
    @app.post("/api/workflows/wf-1/approve-final")
    @app.post("/api/workflows/runs/run-1/approve-final")
    @app.post("/api/agents/worker-1/merge-and-reap")
    @app.post("/api/agents/worker-1/review/override")
    @app.post("/api/agents/worker-1/review/confirm-requirement")
    @app.post("/api/damaged-files/start-fresh")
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
                "device_label": remote_device_label(),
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
    from services import native_approval

    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)
    resp = remote_client.get("/api/remote-access/session")
    assert resp.status_code == 200
    assert resp.json() == {
        "enabled": True,
        "authenticated": False,
        "paired": False,
        "is_remote": True,
        "remote": True,
        "native_protocol_version": 1,
        "device_id": None,
        "label": None,
        "permission": None,
        **native_approval.platform_metadata(),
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
# 3. Pairing codes, default "interact", persistence (0o600, SHA-256), rate limit
# ---------------------------------------------------------------------------


def test_pairing_code_defaults_to_interact_single_use_and_storage_security(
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
    # New devices have limited permissions.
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
        ("POST", "/api/push/unsubscribe"),
        ("POST", "/api/push/register-apns"),
        ("POST", "/api/push/unregister-apns"),
        ("DELETE", "/api/push/subscribe"),
        ("DELETE", "/api/settings/data"),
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
        ("POST", "/api/push/unsubscribe"),
        ("POST", "/api/push/register-apns"),
        ("POST", "/api/push/unregister-apns"),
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
        ("DELETE", "/api/settings/data"),
        ("DELETE", "/api/push/subscribe"),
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
        ("POST", "/api/secrets"),
        ("DELETE", "/api/secrets/key"),
        ("POST", "/api/secrets/trust-sign"),
        ("POST", "/api/secrets/approval/grant"),
        ("POST", "/api/agents/a/review/override"),
        ("POST", "/api/agents/a/review/confirm-requirement/"),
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
        ("DELETE", "/api/settings/data"),
        ("GET", "/api/secret-proxy/rules"),
        ("POST", "/api/secret-proxy/request"),
        ("GET", "/api/webhooks"),
        ("POST", "/api/webhooks"),
        ("POST", "/api/webhooks/wh_demo/test"),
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


# ---------------------------------------------------------------------------
# 10. Track A: Native Bearer auth, WS/SSE tickets, SSE revocation/filtering,
#     capabilities, compact JSON QR payload, device_label, and log redaction
# ---------------------------------------------------------------------------


def test_native_vs_browser_pairing_and_strict_bearer_auth(isolated_remote_access):
    _tmp_path, clock = isolated_remote_access
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client, tailscale_host="mymac.tail123.ts.net")

    # 1. Browser default never returns session_token and sets HttpOnly cookie
    browser_code = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "Safari iPad", "permission": "interact"},
    ).json()["code"]
    browser_pair = remote_client.post(
        "/api/remote-access/pair",
        json={"code": browser_code},
    )
    assert browser_pair.status_code == 200
    browser_data = browser_pair.json()
    assert "session_token" not in browser_data
    assert browser_data["expires_at"]
    browser_cookie = browser_pair.cookies.get(SESSION_COOKIE_NAME)
    assert browser_cookie

    # 2. Native pairing returns session_token + expires_at and sets no cookie
    native_client = TestClient(_build_test_app(remote_listener=True))
    native_code = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "Tori iPhone 16", "permission": "control"},
    ).json()["code"]
    native_pair = native_client.post(
        "/api/remote-access/pair",
        json={"code": native_code, "client_type": "native"},
    )
    assert native_pair.status_code == 200
    native_data = native_pair.json()
    assert native_data["authenticated"] is True
    assert native_data["label"] == "Tori iPhone 16"
    assert native_data["permission"] == "control"
    assert native_data["csrf_token"]
    assert native_data["expires_at"]
    raw_bearer = native_data["session_token"]
    assert isinstance(raw_bearer, str) and len(raw_bearer) >= 20
    assert native_pair.cookies.get(SESSION_COOKIE_NAME) is None

    # 3. Valid Bearer (case-insensitive prefix) authenticates HTTP and populates device_label
    dash = native_client.get(
        "/api/dashboard",
        headers={"Authorization": f"bearer {raw_bearer}"},
    )
    assert dash.status_code == 200
    dash_json = dash.json()
    assert dash_json["is_remote"] is True
    assert dash_json["device_id"] == native_data["device_id"]
    assert dash_json["device_label"] == "Tori iPhone 16"
    assert dash_json["permission"] == "control"

    # GET /api/remote-access/session with valid Bearer includes expires_at & protocol fields
    sess = native_client.get(
        "/api/remote-access/session",
        headers={"Authorization": f"Bearer {raw_bearer}"},
    )
    assert sess.status_code == 200
    sess_json = sess.json()
    assert sess_json["authenticated"] is True
    assert sess_json["paired"] is True
    assert sess_json["remote"] is True
    assert sess_json["native_protocol_version"] == 1
    assert sess_json["expires_at"] == native_data["expires_at"]
    assert sess_json["device_id"] == native_data["device_id"]

    # 4. CRITICAL: invalid Bearer MUST return 401 with code+header and ZERO cookie fallback!
    for bad_auth in ("Bearer invalid-token", "bearer wrong", "Bearer "):
        bad_resp = remote_client.get(
            "/api/dashboard",
            headers={"Authorization": bad_auth},
        )
        assert bad_resp.status_code == 401
        assert bad_resp.json()["code"] == "remote_session_invalid"
        assert bad_resp.headers.get("x-youros-remote-auth-error") == "invalid_session"

    # 5. Stale/invalid Bearer on GET /api/remote-access/session returns HTTP 200 paired=False
    #    (NEVER 401 and ZERO fallback to the browser cookie stored on remote_client!)
    stale_sess = remote_client.get(
        "/api/remote-access/session",
        headers={"Authorization": "Bearer stale-expired-token"},
    )
    assert stale_sess.status_code == 200
    stale_json = stale_sess.json()
    assert stale_json["authenticated"] is False
    assert stale_json["paired"] is False
    assert stale_json["is_remote"] is True
    assert stale_json["remote"] is True
    assert stale_json["native_protocol_version"] == 1
    assert stale_json["device_id"] is None

    # 6. Stale/expired Bearer on POST /api/remote-access/pair is IGNORED so re-pairing works!
    repair_code = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "Re-paired iPhone", "permission": "interact"},
    ).json()["code"]
    repair_resp = native_client.post(
        "/api/remote-access/pair",
        json={"code": repair_code, "client_type": "native"},
        headers={"Authorization": "Bearer expired-old-token"},
    )
    assert repair_resp.status_code == 200
    assert repair_resp.json()["label"] == "Re-paired iPhone"
    assert repair_resp.json()["session_token"]

    # 7. Fixed 30-day expiry: advancing past 30 days invalidates Bearer with 401 + code + header
    clock.advance(SESSION_TTL_DAYS * 86400 + 5)
    expired_resp = native_client.get(
        "/api/dashboard",
        headers={"Authorization": f"Bearer {raw_bearer}"},
    )
    assert expired_resp.status_code == 401
    assert expired_resp.json()["code"] == "remote_session_invalid"
    assert expired_resp.headers.get("x-youros-remote-auth-error") == "invalid_session"

    # Expired Bearer on /session still returns 200 paired=False (not trapped)
    expired_sess = native_client.get(
        "/api/remote-access/session",
        headers={"Authorization": f"Bearer {raw_bearer}"},
    )
    assert expired_sess.status_code == 200
    assert expired_sess.json()["paired"] is False
    assert expired_sess.json()["authenticated"] is False


def test_bearer_logout_revokes_device_and_cleans_up_apns(tmp_path, monkeypatch):
    from services import push as push_mod

    local_client = TestClient(_build_test_app(remote_listener=False))
    native_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)

    code = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "Logout Phone", "permission": "control"},
    ).json()["code"]
    pair_data = native_client.post(
        "/api/remote-access/pair",
        json={"code": code, "client_type": "native"},
    ).json()
    token = pair_data["session_token"]
    csrf = pair_data["csrf_token"]
    device_id = pair_data["device_id"]

    # Register an APNs token for this device in an isolated push_subscriptions.json
    monkeypatch.setattr(push_mod, "SUBSCRIPTIONS_FILE", tmp_path / "push_subscriptions.json")
    monkeypatch.setattr(push_mod, "MYOS_DIR", tmp_path)
    push_mod.push_service.register_apns(
        "a" * 64,
        "relay-secret-1",
        environment="production",
        device_id=device_id,
    )
    assert len(push_mod.push_service.list_apns_subscriptions()) == 1

    # Logout via Bearer token revokes device AND removes its APNs registration
    logout_resp = native_client.post(
        "/api/remote-access/logout",
        headers={
            "Authorization": f"Bearer {token}",
            CSRF_HEADER_NAME: csrf,
        },
    )
    assert logout_resp.status_code == 200
    assert logout_resp.json() == {"ok": True, "logged_out": True}
    assert push_mod.push_service.list_apns_subscriptions() == []

    # Subsequent call with revoked Bearer gets 401 + code + header
    after = native_client.get(
        "/api/dashboard",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert after.status_code == 401
    assert after.json()["code"] == "remote_session_invalid"
    assert after.headers.get("x-youros-remote-auth-error") == "invalid_session"


def test_capabilities_endpoint_and_compact_json_qr_payload(monkeypatch):
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))

    # Capabilities works unauthenticated on :8010 even while disabled
    cap_off = remote_client.get("/api/remote-access/capabilities")
    assert cap_off.status_code == 200
    cap_off_data = cap_off.json()
    assert cap_off_data["remote_access_enabled"] is False
    assert cap_off_data["native_protocol_version"] == 1
    assert cap_off_data["min_ios_version"] == "1.0.0"
    assert isinstance(cap_off_data["mac_version"], str) and cap_off_data["mac_version"]

    # Without tailscale_host configured, qr_payload is None and funnel_public is False
    no_ts = local_client.post("/api/remote-access/pairing-code", json={}).json()
    assert no_ts["qr_payload"] is None
    assert no_ts["funnel_public"] is False

    # Configure tailscale_host (even with :8010 port) and enable remote access
    _enable_remote_access(local_client, tailscale_host="mymac.tail123.ts.net:8010")
    cap_on = remote_client.get("/api/remote-access/capabilities")
    assert cap_on.status_code == 200
    assert cap_on.json()["remote_access_enabled"] is True

    monkeypatch.setattr(
        remote_access_router,
        "detect_tailscale_status",
        lambda: {"detected_tailscale_host": "mymac.tail123.ts.net", "funnel_enabled": True},
    )
    with_ts = local_client.post("/api/remote-access/pairing-code", json={}).json()
    assert with_ts["funnel_public"] is True
    qr_raw = with_ts["qr_payload"]
    assert isinstance(qr_raw, str)
    # Compact JSON only, NO youros:// URL scheme, NO :8010 port
    assert not qr_raw.startswith("youros://")
    assert ":8010" not in qr_raw
    qr_obj = json.loads(qr_raw)
    assert qr_obj == {
        "v": 1,
        "type": "youros-pair",
        "origin": "https://mymac.tail123.ts.net",
        "code": with_ts["code"],
        "mac": "mymac.tail123.ts.net",
    }


def test_ws_and_sse_single_use_tickets_expiry_scope_and_invalidation(isolated_remote_access):
    _tmp_path, clock = isolated_remote_access
    local_client = TestClient(_build_test_app(remote_listener=False))
    native_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client, tailscale_host="mymac.tail123.ts.net")

    # Pair a view-permission native device
    code = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "View iPhone", "permission": "view"},
    ).json()["code"]
    paired = native_client.post(
        "/api/remote-access/pair",
        json={"code": code, "client_type": "native"},
    ).json()
    headers = {
        "Authorization": f"Bearer {paired['session_token']}",
        CSRF_HEADER_NAME: paired["csrf_token"],
        "Origin": "capacitor://localhost",
    }

    # 1. Mint a 30s single-use ticket (allowed for view)
    t_resp = native_client.post("/api/remote-access/ws-ticket", headers=headers)
    assert t_resp.status_code == 200
    t_data = t_resp.json()
    assert t_data["expires_in"] == WS_TICKET_TTL_SECONDS
    ticket1 = t_data["ticket"]
    assert ticket1

    # 2. Ticket authenticates allowed WS with capacitor://localhost or missing Origin, populates device_label
    with native_client.websocket_connect(
        f"/api/ws/notifications?ticket={ticket1}",
        headers={"Origin": "capacitor://localhost"},
    ) as ws:
        msg = ws.receive_json()
        assert msg["channel"] == "notifications"
        assert msg["device_id"] == paired["device_id"]
        assert msg["device_label"] == "View iPhone"
        assert msg["permission"] == "view"

    # 3. Single-use: reusing ticket1 is rejected with 1008
    with pytest.raises(WebSocketDisconnect) as exc_reuse:
        with native_client.websocket_connect(
            f"/api/ws/notifications?ticket={ticket1}",
            headers={"Origin": "capacitor://localhost"},
        ):
            pass
    assert exc_reuse.value.code == 1008

    # 4. Ticket enforces permission scope: view ticket cannot open /ws/chat
    ticket2 = native_client.post("/api/remote-access/ws-ticket", headers=headers).json()["ticket"]
    with pytest.raises(WebSocketDisconnect) as exc_scope:
        with native_client.websocket_connect(f"/ws/chat?ticket={ticket2}"):
            pass
    assert exc_scope.value.code == 1008

    # 5. Ticket authenticates GET /api/events SSE (single-use) and NOT arbitrary HTTP routes
    ticket3 = native_client.post("/api/remote-access/ws-ticket", headers=headers).json()["ticket"]
    assert native_client.get(f"/api/tasks?ticket={ticket3}").status_code == 401
    sse_ok = native_client.get(f"/api/events?ticket={ticket3}")
    assert sse_ok.status_code == 200
    assert sse_ok.json()["device_id"] == paired["device_id"]
    assert sse_ok.json()["device_label"] == "View iPhone"
    # Reusing SSE ticket fails with 401 + auth error header
    sse_reuse = native_client.get(f"/api/events?ticket={ticket3}")
    assert sse_reuse.status_code == 401
    assert sse_reuse.headers.get("x-youros-remote-auth-error") == "invalid_session"

    # 6. Ticket expires after 30s
    ticket_exp = native_client.post("/api/remote-access/ws-ticket", headers=headers).json()["ticket"]
    clock.advance(WS_TICKET_TTL_SECONDS + 1)
    assert native_client.get(f"/api/events?ticket={ticket_exp}").status_code == 401

    # 7. Permission change invalidates outstanding tickets for that device
    ticket_perm = native_client.post("/api/remote-access/ws-ticket", headers=headers).json()["ticket"]
    assert (
        local_client.patch(
            f"/api/remote-access/devices/{paired['device_id']}/permission",
            json={"permission": "interact"},
        ).status_code
        == 200
    )
    assert native_client.get(f"/api/events?ticket={ticket_perm}").status_code == 401

    # 8. Disable remote access invalidates all outstanding tickets
    ticket_dis = native_client.post("/api/remote-access/ws-ticket", headers=headers).json()["ticket"]
    assert local_client.put("/api/remote-access/config", json={"enabled": False}).status_code == 200
    assert local_client.put("/api/remote-access/config", json={"enabled": True}).status_code == 200
    assert native_client.get(f"/api/events?ticket={ticket_dis}").status_code == 401

    # 9. Device revoke invalidates all outstanding tickets
    ticket_rev = native_client.post("/api/remote-access/ws-ticket", headers=headers).json()["ticket"]
    assert (
        local_client.post(f"/api/remote-access/devices/{paired['device_id']}/revoke").status_code
        == 200
    )
    assert native_client.get(f"/api/events?ticket={ticket_rev}").status_code == 401


@pytest.mark.asyncio
async def test_remote_sse_view_filtering_and_instant_revocation():
    from routers import events as events_router
    from services.event_bus import bus

    remote_access_service.update_config(enabled=True)
    code = remote_access_service.generate_pairing_code(
        label="View Phone", permission="view"
    )["code"]
    session_info, _raw = remote_access_service.pair_device(code)
    device_id = session_info["device_id"]

    class _FakeSSERequest:
        def __init__(self) -> None:
            self._disconnected = False

        async def is_disconnected(self) -> bool:
            return self._disconnected

    req = _FakeSSERequest()
    ctx = {
        "is_remote": True,
        "device_id": device_id,
        "device_label": "View Phone",
        "permission": "view",
    }
    gen = events_router._event_stream(req, remote_ctx=ctx)

    # Start waiting for the next SSE frame
    next_task = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.05)
    assert remote_access_service.get_active_remote_sse_count(device_id) == 1

    # Publish disallowed internal/approval/channel events: view MUST drop them
    await bus.publish("tool_approval.requested", {"approval_secret": "s3cr3t", "command": "rm -rf"})
    await bus.publish("internal.debug", {"token": "abc"})
    await bus.publish("channel.message_received", {"body": "private DM"})

    # Publish an allowed status event carrying sensitive keys: view gets safe fields only
    await bus.publish(
        "agent.delta",
        {
            "name": "worker-1",
            "status": "running",
            "terminal": False,
            "terminal_output": "SECRET_ENV_VALUE",
            "stdout": "private stdout",
            "approval_secret": "top-secret",
        },
    )
    frame = await asyncio.wait_for(next_task, timeout=2.0)
    payload = json.loads(frame[len("data:") :].strip())
    assert payload["type"] == "agent.delta"
    assert payload["payload"] == {"name": "worker-1", "status": "running", "terminal": False}

    # Waiting on next frame -> revoking device closes SSE immediately (no 15s wait)
    wait_close = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.05)
    assert await remote_access_service.revoke_device(device_id) is True
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(wait_close, timeout=2.0)
    assert remote_access_service.get_active_remote_sse_count(device_id) == 0


@pytest.mark.asyncio
async def test_remote_sse_closed_on_permission_downgrade_and_disable():
    from routers import events as events_router

    remote_access_service.update_config(enabled=True)
    code1 = remote_access_service.generate_pairing_code(permission="control")["code"]
    dev1, _ = remote_access_service.pair_device(code1)

    class _FakeReq:
        async def is_disconnected(self) -> bool:
            return False

    gen1 = events_router._event_stream(
        _FakeReq(),
        remote_ctx={"is_remote": True, "device_id": dev1["device_id"], "permission": "control"},
    )
    t1 = asyncio.ensure_future(gen1.__anext__())
    await asyncio.sleep(0.05)
    assert remote_access_service.get_active_remote_sse_count(dev1["device_id"]) == 1

    # Permission downgrade closes SSE stream immediately
    await remote_access_service.update_device_permission(dev1["device_id"], "view")
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(t1, timeout=2.0)
    assert remote_access_service.get_active_remote_sse_count(dev1["device_id"]) == 0

    # Open another stream, then disable remote access -> closes all SSE streams immediately
    gen2 = events_router._event_stream(
        _FakeReq(),
        remote_ctx={"is_remote": True, "device_id": dev1["device_id"], "permission": "view"},
    )
    t2 = asyncio.ensure_future(gen2.__anext__())
    await asyncio.sleep(0.05)
    assert remote_access_service.get_active_remote_sse_count() == 1

    remote_access_service.update_config(enabled=False)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(t2, timeout=2.0)
    assert remote_access_service.get_active_remote_sse_count() == 0


def test_normalize_origin_capacitor_and_ticket_log_redaction():
    import logging
    from main import _TicketQueryRedactionFilter, redact_ticket_query

    # _normalize_origin rejects capacitor://localhost by default, allows only with allow_capacitor=True
    assert ra_svc._normalize_origin("capacitor://localhost") is None
    assert (
        ra_svc._normalize_origin("capacitor://localhost", allow_capacitor=True)
        == "capacitor://localhost"
    )
    assert (
        ra_svc._normalize_origin("CAPACITOR://LOCALHOST", allow_capacitor=True)
        == "capacitor://localhost"
    )
    assert ra_svc._normalize_origin("capacitor://evil", allow_capacitor=True) is None
    assert ra_svc._normalize_origin("capacitor://localhost:8080", allow_capacitor=True) is None

    # Ticket redaction helper strips raw ticket values in both ?ticket= and &ticket= forms
    assert (
        redact_ticket_query("GET /api/events?ticket=supersecret123&foo=bar HTTP/1.1")
        == "GET /api/events?ticket=[REDACTED]&foo=bar HTTP/1.1"
    )
    assert (
        redact_ticket_query("GET /ws/chat?foo=1&ticket=tok_xyz HTTP/1.1")
        == "GET /ws/chat?foo=1&ticket=[REDACTED] HTTP/1.1"
    )

    # Filter installed on uvicorn.access redacts record.msg and record.args
    access_logger = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, _TicketQueryRedactionFilter) for f in access_logger.filters)

    flt = _TicketQueryRedactionFilter()
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:1234", "GET", "/api/events?ticket=my_raw_ticket_999", "1.1", 200),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    formatted = rec.getMessage()
    assert "my_raw_ticket_999" not in formatted
    assert "ticket=[REDACTED]" in formatted


def test_downgrade_to_view_immediately_removes_push_subscriptions(tmp_path, monkeypatch):
    """Downgrading a paired device to view immediately removes its Web Push and APNs registrations."""
    from services import push as push_mod

    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    dev1 = _pair_new_device(local_client, remote_client, label="Phone 1", permission="control")
    dev2 = _pair_new_device(
        local_client,
        TestClient(_build_test_app(remote_listener=True)),
        label="Phone 2",
        permission="control",
        enable_remote=False,
    )

    monkeypatch.setattr(push_mod, "SUBSCRIPTIONS_FILE", tmp_path / "push_subscriptions.json")
    monkeypatch.setattr(push_mod, "MYOS_DIR", tmp_path)

    push_mod.push_service.add_subscription(
        {"endpoint": "https://push.example.com/dev1", "keys": {}, "device_id": dev1["device_id"]}
    )
    push_mod.push_service.add_subscription(
        {"endpoint": "https://push.example.com/dev2", "keys": {}, "device_id": dev2["device_id"]}
    )
    push_mod.push_service.register_apns("aa" * 32, "rt-1", device_id=dev1["device_id"])
    push_mod.push_service.register_apns("bb" * 32, "rt-2", device_id=dev2["device_id"])

    # Downgrade to interact keeps push subscriptions intact
    resp_interact = local_client.patch(
        f"/api/remote-access/devices/{dev1['device_id']}/permission",
        json={"permission": "interact"},
    )
    assert resp_interact.status_code == 200
    assert len(push_mod.push_service.list_subscriptions()) == 2
    assert len(push_mod.push_service.list_apns_subscriptions()) == 2

    # Downgrade to view immediately removes BOTH Web Push and APNs subscriptions for dev1 only
    resp_view = local_client.patch(
        f"/api/remote-access/devices/{dev1['device_id']}/permission",
        json={"permission": "view"},
    )
    assert resp_view.status_code == 200
    assert [s["device_id"] for s in push_mod.push_service.list_subscriptions()] == [dev2["device_id"]]
    assert [s["device_id"] for s in push_mod.push_service.list_apns_subscriptions()] == [dev2["device_id"]]


@pytest.mark.asyncio
async def test_interact_device_cannot_trigger_reminders_pr_reviews_or_memory_writes(monkeypatch):
    """Interact devices cannot trigger reminders, PR reviews, or memory writes, while tasks stay allowed."""
    from routers import chat as chat_router
    from services import pr_review as pr_review_svc
    from services import reminders as reminders_svc

    remind_created: list[dict[str, Any]] = []
    pr_reviewed: list[tuple[str, str, int]] = []
    memory_calls: list[str] = []
    task_added: list[str] = []
    task_listed: list[bool] = []
    model_calls: list[dict[str, Any]] = []

    def _spy_create_reminder(**kwargs):
        remind_created.append(kwargs)
        return {"text": kwargs.get("text", ""), "channel": "default"}

    async def _spy_review_pr(owner: str, repo: str, pr_number: int):
        pr_reviewed.append((owner, repo, pr_number))
        return {"summary": "ok"}

    async def _spy_memory_trigger(text: str, websocket):
        memory_calls.append(text)

    async def _spy_add_task(text: str, websocket) -> bool:
        if text.lower().startswith("add task:"):
            task_added.append(text)
            await websocket.send_json({"type": "token", "data": "Added task"})
            await websocket.send_json({"type": "done"})
            return True
        return False

    async def _spy_list_tasks(text: str, websocket) -> bool:
        if "show my tasks" in text.lower():
            task_listed.append(True)
            await websocket.send_json({"type": "token", "data": "Open tasks"})
            await websocket.send_json({"type": "done"})
            return True
        return False

    async def _fake_call_model(model_key, messages, ws, **kwargs):
        model_calls.append({"model_key": model_key, "messages": messages, "kwargs": kwargs})
        await ws.send_json({"type": "token", "data": "text-only reply"})
        await ws.send_json({"type": "done"})
        return "text-only reply"

    monkeypatch.setattr(reminders_svc, "create_reminder", _spy_create_reminder)
    monkeypatch.setattr(pr_review_svc, "review_pr", _spy_review_pr)
    monkeypatch.setattr(chat_router, "_handle_memory_trigger", _spy_memory_trigger)
    monkeypatch.setattr(chat_router, "_handle_add_task", _spy_add_task)
    monkeypatch.setattr(chat_router, "_handle_list_tasks", _spy_list_tasks)
    monkeypatch.setattr(chat_router, "call_model", _fake_call_model)

    class _FakeWebSocket:
        def __init__(self, payloads: list[dict[str, Any]]) -> None:
            self._payloads = list(payloads)
            self.sent: list[dict[str, Any]] = []
            self.client_state = None

        async def accept(self) -> None:
            from starlette.websockets import WebSocketState

            self.client_state = WebSocketState.CONNECTED

        async def receive_json(self) -> dict[str, Any]:
            if not self._payloads:
                raise WebSocketDisconnect(code=1000)
            return self._payloads.pop(0)

        async def send_json(self, payload: dict[str, Any]) -> None:
            self.sent.append(payload)

    # 1. Direct helper checks under interact permission
    tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_interact", "permission": "interact"}
    )
    try:
        direct_ws = _FakeWebSocket([])
        assert (
            await chat_router._handle_remind_me("remind me to buy milk at 5pm", direct_ws)
            is False
        )
        assert (
            await chat_router._handle_pr_review(
                "review https://github.com/acme/repo/pull/42", direct_ws
            )
            is False
        )
        assert remind_created == []
        assert pr_reviewed == []

        # 2. End-to-end chat_websocket turn under interact permission
        ws = _FakeWebSocket(
            [
                {
                    "messages": [{"role": "user", "content": "remind me to buy milk at 5pm"}],
                    "fallback_model": "claude",
                    "tools": True,
                    "plan_mode": True,
                },
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": "please check https://github.com/acme/repo/pull/42",
                        }
                    ],
                    "fallback_model": "claude",
                    "tools": True,
                },
                {
                    "messages": [
                        {"role": "user", "content": "remember I always prefer dark mode"}
                    ],
                    "fallback_model": "claude",
                    "tools": True,
                },
                {
                    "messages": [{"role": "user", "content": "add task: call mom"}],
                    "fallback_model": "claude",
                },
                {
                    "messages": [{"role": "user", "content": "show my tasks"}],
                    "fallback_model": "claude",
                },
            ]
        )
        await chat_router.chat_websocket(ws)

        # Reminders, PR reviews, and memory mutations NEVER ran for interact
        assert remind_created == []
        assert pr_reviewed == []
        assert memory_calls == []
        # All 3 blocked triggers fell through to strictly text-only model calls
        assert len(model_calls) == 3
        assert all(call["kwargs"].get("use_tools") is False for call in model_calls)
        assert all(call["kwargs"].get("plan_mode") is False for call in model_calls)
        # Task add/list remained allowed for interact
        assert task_added == ["add task: call mom"]
        assert task_listed == [True]
    finally:
        REMOTE_REQUEST_CTX.reset(tok)

    # 3. Verify control permission still allows reminders, PR reviews, and memory triggers
    tok_ctrl = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_ctrl", "permission": "control"}
    )
    try:
        ctrl_ws = _FakeWebSocket(
            [
                {
                    "messages": [{"role": "user", "content": "remind me to buy milk at 5pm"}],
                    "fallback_model": "claude",
                },
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": "review https://github.com/acme/repo/pull/42",
                        }
                    ],
                    "fallback_model": "claude",
                },
                {
                    "messages": [
                        {"role": "user", "content": "remember I always prefer dark mode"}
                    ],
                    "fallback_model": "claude",
                },
            ]
        )
        await chat_router.chat_websocket(ctrl_ws)
        assert len(remind_created) == 1
        assert pr_reviewed == [("acme", "repo", 42)]
        assert memory_calls == ["remember I always prefer dark mode"]
    finally:
        REMOTE_REQUEST_CTX.reset(tok_ctrl)


def test_remote_cors_exposes_content_disposition_for_native_exports():
    """Remote :8010 CORS exposes Content-Disposition so native exports can read filenames."""
    from main import app as main_app

    remote_access_service.update_config(enabled=True, tailscale_host="mymac.tail123.ts.net")
    remote_client = TestClient(ListenerTagMiddleware(main_app, listener="remote"))

    resp = remote_client.get(
        "/api/health",
        headers={
            "host": "mymac.tail123.ts.net",
            "origin": "capacitor://localhost",
        },
    )
    assert resp.status_code == 200
    exposed = {
        h.strip().lower()
        for h in (resp.headers.get("access-control-expose-headers") or "").split(",")
        if h.strip()
    }
    assert "content-disposition" in exposed


# ---------------------------------------------------------------------------
# Wake-on-LAN interface parsing and authenticated session exposure
# ---------------------------------------------------------------------------


def test_wol_parse_default_interface_and_ifconfig():
    from services.wol_info import parse_default_interface, parse_ifconfig_output

    route_sample = """
   route to: default
destination: default
       mask: default
    gateway: 192.168.1.1
  interface: en0
      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>
"""
    assert parse_default_interface(route_sample) == "en0"
    assert parse_default_interface("route: writing to routing socket: not in table") is None

    ifconfig_explicit = """
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\toptions=6460<TSO4,TSO6,CHANNEL_IO,PARTIAL_CSUM,ZEROINVERT_CSUM>
\tether A4:83:E7:12:34:56
\tinet6 fe80::1%en0 prefixlen 64 secured scopeid 0x6
\tinet 192.168.1.42 netmask 0xffffff00 broadcast 192.168.1.255
\tstatus: active
"""
    assert parse_ifconfig_output(ifconfig_explicit) == {
        "wake_mac": "a4:83:e7:12:34:56",
        "wake_broadcast": "192.168.1.255",
        "ip": "192.168.1.42",
    }

    ifconfig_computed = """
en1: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 10:20:30:40:50:60
\tinet 10.0.4.18 netmask 0xfffffc00
\tstatus: active
"""
    assert parse_ifconfig_output(ifconfig_computed) == {
        "wake_mac": "10:20:30:40:50:60",
        "wake_broadcast": "10.0.7.255",
        "ip": "10.0.4.18",
    }

    # Skip Tailscale CGNAT and invalid zero MACs.
    ifconfig_tailscale = """
utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tether 00:00:00:00:00:00
\tinet 100.88.12.34 netmask 0xffffffff
"""
    assert parse_ifconfig_output(ifconfig_tailscale) == {
        "wake_mac": None,
        "wake_broadcast": None,
        "ip": None,
    }


def test_wol_detect_falls_back_from_vpn_tunnel_and_handles_errors(monkeypatch):
    from services import wol_info

    wol_info.clear_wake_on_lan_cache()
    monkeypatch.setattr(wol_info.sys, "platform", "darwin")

    def fake_run(args: list[str]) -> str:
        cmd = " ".join(args)
        if "route" in cmd:
            return "  interface: utun4\n"
        if cmd.endswith("utun4"):
            return "utun4: flags=8051\n\tinet 100.100.1.2 netmask 0xffffffff\n"
        if cmd.endswith("en0"):
            return (
                "en0: flags=8863\n"
                "\tether aa:bb:cc:dd:ee:ff\n"
                "\tinet 192.168.50.10 netmask 0xffffff00 broadcast 192.168.50.255\n"
                "\tstatus: active\n"
            )
        return ""

    monkeypatch.setattr(wol_info, "_run_command", fake_run)
    result = wol_info.get_wake_on_lan_info()
    assert result == {
        "wake_mac": "aa:bb:cc:dd:ee:ff",
        "wake_broadcast": "192.168.50.255",
        "ip": "192.168.50.10",
    }

    # Failure in detection returns None values without raising.
    wol_info.clear_wake_on_lan_cache()
    monkeypatch.setattr(wol_info, "_run_command", lambda _args: "")
    assert wol_info.get_wake_on_lan_info() == {
        "wake_mac": None,
        "wake_broadcast": None,
        "ip": None,
    }
    wol_info.clear_wake_on_lan_cache()


def test_remote_session_exposes_wol_only_when_authenticated(monkeypatch):
    monkeypatch.setattr(
        remote_access_router,
        "get_wake_on_lan_info",
        lambda: {
            "wake_mac": "aa:bb:cc:dd:ee:ff",
            "wake_broadcast": "192.168.1.255",
            "ip": "192.168.1.42",
        },
    )
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    _enable_remote_access(local_client)

    # Unauthenticated caller must NEVER receive wake_mac, wake_broadcast, or wake_ip.
    unauth_resp = remote_client.get("/api/remote-access/session")
    assert unauth_resp.status_code == 200
    unauth_body = unauth_resp.json()
    assert unauth_body["authenticated"] is False
    assert "wake_mac" not in unauth_body
    assert "wake_broadcast" not in unauth_body
    assert "wake_ip" not in unauth_body

    # Invalid Bearer caller must also NEVER receive wake_mac, wake_broadcast, or wake_ip.
    bad_bearer_resp = remote_client.get(
        "/api/remote-access/session",
        headers={"Authorization": "Bearer invalid-token"},
    )
    assert bad_bearer_resp.status_code == 200
    bad_bearer_body = bad_bearer_resp.json()
    assert bad_bearer_body["authenticated"] is False
    assert "wake_mac" not in bad_bearer_body
    assert "wake_broadcast" not in bad_bearer_body
    assert "wake_ip" not in bad_bearer_body

    # Authenticated caller receives wake_mac, wake_broadcast, and wake_ip.
    _pair_new_device(local_client, remote_client, enable_remote=False)
    auth_resp = remote_client.get("/api/remote-access/session")
    assert auth_resp.status_code == 200
    auth_body = auth_resp.json()
    assert auth_body["authenticated"] is True
    assert auth_body["wake_mac"] == "aa:bb:cc:dd:ee:ff"
    assert auth_body["wake_broadcast"] == "192.168.1.255"
    assert auth_body["wake_ip"] == "192.168.1.42"


# ---------------------------------------------------------------------------
# Item 10: Touch ID for full control & phones can never add tools
# ---------------------------------------------------------------------------


def test_pairing_code_control_requires_touch_id(monkeypatch):
    local_client = TestClient(_build_test_app(remote_listener=False))
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)

    # Denied Touch ID blocks full-control pairing code
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    denied = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "iPhone", "permission": "control"},
    )
    assert denied.status_code == 403

    # Lower permissions do NOT require Touch ID
    interact = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "iPhone", "permission": "interact"},
    )
    assert interact.status_code == 200

    # Approved Touch ID allows full-control pairing code
    reasons: list[str] = []
    monkeypatch.setattr(
        "services.native_approval._authenticate",
        lambda reason: reasons.append(reason) or True,
    )
    approved = local_client.post(
        "/api/remote-access/pairing-code",
        json={"label": "iPhone", "permission": "control"},
    )
    assert approved.status_code == 200
    assert approved.json()["permission"] == "control"
    assert len(reasons) == 1
    assert "full control" in reasons[0].lower()


def test_raising_phone_to_control_requires_touch_id(monkeypatch):
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="interact")
    device_id = paired["device_id"]

    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)

    # Denied Touch ID prevents upgrading to full control
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    denied = local_client.patch(
        f"/api/remote-access/devices/{device_id}/permission",
        json={"permission": "control"},
    )
    assert denied.status_code == 403
    devices = local_client.get("/api/remote-access/devices").json()["devices"]
    assert next(d for d in devices if d["device_id"] == device_id)["permission"] == "interact"

    # Approved Touch ID allows upgrading to full control
    reasons: list[str] = []
    monkeypatch.setattr(
        "services.native_approval._authenticate",
        lambda reason: reasons.append(reason) or True,
    )
    approved = local_client.patch(
        f"/api/remote-access/devices/{device_id}/permission",
        json={"permission": "control"},
    )
    assert approved.status_code == 200
    assert approved.json()["permission"] == "control"
    assert len(reasons) == 1

    # Lowering from control back to view does NOT require Touch ID
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    downgraded = local_client.patch(
        f"/api/remote-access/devices/{device_id}/permission",
        json={"permission": "view"},
    )
    assert downgraded.status_code == 200
    assert downgraded.json()["permission"] == "view"


def test_remote_control_device_cannot_call_mcp_install(monkeypatch):
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)

    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))
    paired = _pair_new_device(local_client, remote_client, permission="control")
    csrf = {CSRF_HEADER_NAME: paired["csrf_token"]}

    resp = remote_client.post("/api/mcp/install", headers=csrf, json={"name": "Playwright"})
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Release 1E & 3E: Phone access matrix, payload redaction, Tailscale states,
# and one-alert-per-decision persistence
# ---------------------------------------------------------------------------


def test_phone_access_matrix_release_1e_and_3e():
    local_client = TestClient(_build_test_app(remote_listener=False))
    view_client = TestClient(_build_test_app(remote_listener=True))
    interact_client = TestClient(_build_test_app(remote_listener=True))
    control_client = TestClient(_build_test_app(remote_listener=True))

    view_dev = _pair_new_device(local_client, view_client, label="View Phone", permission="view")
    interact_dev = _pair_new_device(
        local_client, interact_client, label="Interact Phone", permission="interact", enable_remote=False
    )
    control_dev = _pair_new_device(
        local_client, control_client, label="Control Phone", permission="control", enable_remote=False
    )

    clients = {
        "view": (view_client, {CSRF_HEADER_NAME: view_dev["csrf_token"]}),
        "interact": (interact_client, {CSRF_HEADER_NAME: interact_dev["csrf_token"]}),
        "control": (control_client, {CSRF_HEADER_NAME: control_dev["csrf_token"]}),
    }

    # 1. See progress & workflow read-only status: Yes for view, interact, and control
    progress_gets = (
        "/api/specs/by-id/spec-1/receipts",
        "/api/specs/by-id/spec-1/report",
        "/api/specs/by-id/spec-1/tasks",
        "/api/specs/user/my-plan.md/tasks",
        "/api/workflows",
        "/api/workflows/plan-templates",
        "/api/workflows/wf-1",
        "/api/workflows/wf-1/status",
        "/api/workflows/wf-1/runs",
        "/api/workflows/runs/run-1",
    )
    for perm, (client, _csrf) in clients.items():
        for path in progress_gets:
            resp = client.get(path)
            assert resp.status_code == 200, f"{perm} should allow GET {path}"

    # Repo listing remains blocked for view and interact
    assert view_client.get("/api/projects/repos").status_code == 403
    assert interact_client.get("/api/projects/repos").status_code == 403
    assert control_client.get("/api/projects/repos").status_code == 200

    # 2. Pause or stop: No for view, Yes for interact and control
    pause_stop_posts = (
        "/api/workflows/wf-1/pause",
        "/api/workflows/wf-1/stop",
        "/api/workflows/runs/run-1/pause",
        "/api/workflows/runs/run-1/stop",
    )
    for path in pause_stop_posts:
        assert view_client.post(path, headers=clients["view"][1]).status_code == 403
        assert interact_client.post(path, headers=clients["interact"][1]).status_code == 200
        assert control_client.post(path, headers=clients["control"][1]).status_code == 200

    # 3. Start a run / build & request limit raise: No for view and interact, Yes for control
    control_only_posts = (
        "/api/workflows/wf-1/run",
        "/api/specs/user/my-plan.md/build",
        "/api/workflows/wf-1/raise-limit-request",
        "/api/workflows/runs/run-1/raise-limit-request",
        "/api/agents/spawn",
    )
    for path in control_only_posts:
        assert view_client.post(path, headers=clients["view"][1]).status_code == 403
        assert interact_client.post(path, headers=clients["interact"][1]).status_code == 403
        assert control_client.post(path, headers=clients["control"][1]).status_code == 200

    # Outside commit linking / handoff tokens blocked for view and interact
    for path in (
        "/api/specs/by-id/spec-1/report",
        "/api/specs/by-id/spec-1/handoff-token",
        "/api/specs/user/my-plan.md/link-commit",
    ):
        assert view_client.post(path, headers=clients["view"][1]).status_code == 403
        assert interact_client.post(path, headers=clients["interact"][1]).status_code == 403

    # 4. Mac-only approvals (approve limit raise, final approval, review overrides, start fresh):
    #    No for ALL phones (including control), Yes on local Mac
    mac_only_posts = (
        "/api/workflows/wf-1/approve-limit-raise",
        "/api/workflows/runs/run-1/approve-limit-raise",
        "/api/workflows/wf-1/approve-final",
        "/api/workflows/runs/run-1/approve-final",
        "/api/agents/worker-1/merge-and-reap",
        "/api/agents/worker-1/review/override",
        "/api/agents/worker-1/review/confirm-requirement",
        "/api/damaged-files/start-fresh",
    )
    for path in mac_only_posts:
        for perm, (client, csrf) in clients.items():
            resp = client.post(path, headers=csrf)
            assert resp.status_code == 403, f"{perm} phone must be blocked from Mac-only {path}"
        assert local_client.post(path).status_code == 200, f"local Mac must reach {path}"


def test_redact_plan_payload_for_remote_strips_tokens_and_private_paths():
    sample = {
        "spec_id": "spec-42",
        "repo_path": "/Users/alex/workspace/app",
        "worktree_path": "/Users/alex/workspace/app/.worktrees/agent-7",
        "token": "raw-handoff-secret-1",
        "handoff_token": "yh_secret_token_2",
        "bearer": "Bearer secret-bearer-3",
        "active_tokens": [
            {"token_id": "tok-1", "role": "implement", "expires_at": "2027-01-01T00:00:00Z"}
        ],
        "receipts": [
            {
                "receipt_id": "rcpt-1",
                "repo_path": "/Users/alex/workspace/app",
                "summary": "Tested /Users/alex/workspace/app/api/routers/specs.py with Bearer secret-inline-4",
                "token": "nested-token-5",
                "criteria_reported": [
                    {
                        "text": "Check output",
                        "evidence": "Log saved at /Users/alex/private-logs/run.log",
                    }
                ],
            }
        ],
    }

    for perm in ("view", "interact"):
        redacted = ra_svc.redact_plan_payload_for_remote(sample, perm)
        serialized = json.dumps(redacted)
        assert "token" not in redacted
        assert "handoff_token" not in redacted
        assert "active_tokens" not in redacted
        assert "bearer" not in redacted
        assert "token" not in redacted["receipts"][0]
        for secret in (
            "raw-handoff-secret-1",
            "yh_secret_token_2",
            "secret-bearer-3",
            "tok-1",
            "secret-inline-4",
            "nested-token-5",
        ):
            assert secret not in serialized
        assert "/Users/" not in serialized
        assert redacted["repo_path"] == "app"
        assert redacted["worktree_path"] == "agent-7"
        assert redacted["receipts"][0]["repo_path"] == "app"
        assert "api/routers/specs.py" in redacted["receipts"][0]["summary"]

    # Caller's original dict was not mutated
    assert sample["repo_path"] == "/Users/alex/workspace/app"
    assert "active_tokens" in sample

    # Local Mac (permission=None, not remote) and control keep repo_path
    local_copy = ra_svc.redact_plan_payload_for_remote(sample, None)
    assert local_copy["repo_path"] == "/Users/alex/workspace/app"
    ctrl_copy = ra_svc.redact_plan_payload_for_remote(sample, "control")
    assert ctrl_copy["repo_path"] == "/Users/alex/workspace/app"

    # When called with permission=None inside an active view/interact remote request, it redacts
    ctx_tok = REMOTE_REQUEST_CTX.set(
        {"is_remote": True, "device_id": "dev_v", "permission": "view"}
    )
    try:
        auto_redacted = ra_svc.redact_plan_payload_for_remote(sample, None)
        assert auto_redacted["repo_path"] == "app"
        assert "active_tokens" not in auto_redacted
    finally:
        REMOTE_REQUEST_CTX.reset(ctx_tok)


def test_detect_tailscale_status_distinguishes_states_without_network_changes(monkeypatch):
    import subprocess as sp

    commands_ran: list[list[str]] = []

    def _run_unavailable(cmd, **kwargs):
        commands_ran.append(list(cmd))
        raise FileNotFoundError("No such file or directory: 'tailscale'")

    monkeypatch.setattr(ra_svc.subprocess, "run", _run_unavailable)
    res_unavail = ra_svc.detect_tailscale_status()
    assert res_unavail["tailscale_state"] == "unavailable"
    assert res_unavail["detected_tailscale_host"] == ""
    assert res_unavail["funnel_enabled"] is False

    def _run_stopped(cmd, **kwargs):
        commands_ran.append(list(cmd))
        return sp.CompletedProcess(
            cmd,
            0,
            json.dumps({"BackendState": "Stopped", "Self": {"DNSName": "old.tail.ts.net."}}),
            "",
        )

    monkeypatch.setattr(ra_svc.subprocess, "run", _run_stopped)
    res_stopped = ra_svc.detect_tailscale_status()
    assert res_stopped["tailscale_state"] == "stopped"
    assert res_stopped["detected_tailscale_host"] == ""
    assert res_stopped["funnel_enabled"] is False

    def _run_signed_out(cmd, **kwargs):
        commands_ran.append(list(cmd))
        return sp.CompletedProcess(
            cmd,
            0,
            json.dumps({"BackendState": "NeedsLogin", "AuthURL": "https://login.tailscale.com/a/123"}),
            "",
        )

    monkeypatch.setattr(ra_svc.subprocess, "run", _run_signed_out)
    res_signed_out = ra_svc.detect_tailscale_status()
    assert res_signed_out["tailscale_state"] == "signed_out"
    assert res_signed_out["detected_tailscale_host"] == ""

    def _run_unknown(cmd, **kwargs):
        commands_ran.append(list(cmd))
        return sp.CompletedProcess(cmd, 1, "not-json", "unexpected probe failure")

    monkeypatch.setattr(ra_svc.subprocess, "run", _run_unknown)
    res_unknown = ra_svc.detect_tailscale_status()
    assert res_unknown["tailscale_state"] == "unknown"
    assert res_unknown["detected_tailscale_host"] == ""

    def _run_running(cmd, **kwargs):
        commands_ran.append(list(cmd))
        if cmd[:2] == ["tailscale", "status"]:
            return sp.CompletedProcess(
                cmd,
                0,
                json.dumps({"BackendState": "Running", "Self": {"DNSName": "mac.tail99.ts.net."}}),
                "",
            )
        return sp.CompletedProcess(cmd, 0, "Funnel on\nhttps://mac.tail99.ts.net", "")

    monkeypatch.setattr(ra_svc.subprocess, "run", _run_running)
    res_running = ra_svc.detect_tailscale_status()
    assert res_running == {
        "detected_tailscale_host": "mac.tail99.ts.net",
        "funnel_enabled": True,
        "tailscale_state": "running",
    }

    # Never changes network settings automatically
    for cmd in commands_ran:
        assert cmd in (
            ["tailscale", "status", "--json"],
            ["tailscale", "funnel", "status"],
        )


def test_one_alert_per_decision_persists_across_restarts_and_urgent_calls(tmp_path, monkeypatch):
    from unittest.mock import MagicMock, patch
    from services import push as push_mod

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.delenv("YOUROS_DISABLE_EXTERNAL_DISPATCH", raising=False)

    assert push_mod.record_decision_alert_once("dec-1") is True
    assert push_mod.record_decision_alert_once("dec-1") is False
    alerts_file = tmp_path / "decision_alerts.json"
    assert alerts_file.exists()

    # Bounded history cap evicts oldest decision IDs
    monkeypatch.setattr(push_mod, "DECISION_ALERTS_MAX_ENTRIES", 5)
    for idx in range(7):
        assert push_mod.record_decision_alert_once(f"cap-{idx}") is True
    stored = json.loads(alerts_file.read_text(encoding="utf-8"))
    assert len(stored["decisions"]) == 5
    assert push_mod.record_decision_alert_once("cap-6") is False
    assert push_mod.record_decision_alert_once("cap-0") is True

    # PushService send_notification and notify_approval_required honor decision_id across restarts
    class IsolatedPush(push_mod.PushService):
        def _ensure_dir(self) -> None:
            tmp_path.mkdir(parents=True, exist_ok=True)

        def get_vapid_keys(self) -> dict:
            return {"public": "pub-key", "private": "priv-key"}

        def _subscriptions_path(self) -> Path:
            return tmp_path / "push_subscriptions.json"

    svc1 = IsolatedPush()
    svc1.add_subscription(
        {"endpoint": "https://push.example.com/phone-1", "keys": {"p256dh": "k", "auth": "a"}}
    )

    mock_webpush = MagicMock()
    fake_pywebpush = MagicMock(webpush=mock_webpush, WebPushException=Exception)

    with patch.dict("sys.modules", {"pywebpush": fake_pywebpush}):
        # Urgent send_notification with decision_id sends once, then blocks reconnect/restart repeats
        assert (
            svc1.send_notification(
                title="Run paused at limit",
                body="Approve extra budget on Mac",
                urgent=True,
                decision_id="decision-pause-99",
            )
            == 1
        )
        assert (
            svc1.send_notification(
                title="Run paused at limit",
                body="Approve extra budget on Mac",
                urgent=True,
                decision_id="decision-pause-99",
            )
            == 0
        )

        # Fresh service instance after server restart still suppresses same decision_id
        svc2 = IsolatedPush()
        fut_dup = svc2.notify_approval_required(
            "Approve extra budget on Mac",
            "appr-99",
            decision_id="decision-pause-99",
        )
        assert fut_dup is None
        assert mock_webpush.call_count == 1

        # Distinct decision_id delivers once
        fut_new = svc2.notify_approval_required(
            "Final approval needed",
            "appr-100",
            decision_id="decision-final-100",
        )
        assert fut_new is not None
        assert fut_new.result(timeout=5) == 1
        assert mock_webpush.call_count == 2


def test_view_only_remote_device_cannot_write_or_undo_decisions(tmp_path, monkeypatch):
    """View-only remote devices (tools_allowed=False) cannot mutate decisions via REST or chat."""
    from routers import decisions as decisions_router

    app = FastAPI()
    app.include_router(remote_access_router.router, prefix="/api")
    app.include_router(decisions_router.router, prefix="/api")
    app.add_middleware(RemoteDeviceAuthMiddleware)
    app.add_middleware(ListenerTagMiddleware, listener="remote")

    # Pair a view-only remote device directly in the service
    repo = tmp_path / "proj"
    repo.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())
    monkeypatch.setattr("routers.decisions.team_sync.load_config", lambda: None)

    remote_access_service.update_config(enabled=True)
    code = remote_access_service.generate_pairing_code(label="Viewer Phone", permission="view")["code"]
    session_info, token = remote_access_service.pair_device(code)
    csrf = session_info["csrf_token"]

    remote_client = TestClient(app)
    remote_client.cookies.set(SESSION_COOKIE_NAME, token)

    # POST /api/decisions, /api/decisions/retire, and /api/decisions/undo are blocked with 403 for view-only
    r_post = remote_client.post(
        "/api/decisions",
        json={"key": "DB", "value": "SQLite"},
        headers={CSRF_HEADER_NAME: csrf},
    )
    assert r_post.status_code == 403

    r_retire = remote_client.post(
        "/api/decisions/retire",
        json={"key": "DB"},
        headers={CSRF_HEADER_NAME: csrf},
    )
    assert r_retire.status_code == 403

    r_undo = remote_client.post(
        "/api/decisions/undo",
        json={"key": "DB", "expected_current_id": "id-1"},
        headers={CSRF_HEADER_NAME: csrf},
    )
    assert r_undo.status_code == 403

    # Also verify chat router skips _handle_decision_trigger when tools_allowed is False
    from routers import chat as chat_router
    decision_called: list[str] = []

    async def _spy_decision_trigger(text: str, ws: Any, **kwargs: Any):
        decision_called.append(text)
        return False, text

    monkeypatch.setattr(chat_router, "_handle_decision_trigger", _spy_decision_trigger)
    assert decision_called == []
    assert remote_tools_allowed() is True  # local default outside remote context
    tok = REMOTE_REQUEST_CTX.set({
        "is_remote": True,
        "permission": "view",
        "device_id": session_info["device_id"],
        "label": "Viewer Phone",
    })
    try:
        assert remote_tools_allowed() is False
    finally:
        REMOTE_REQUEST_CTX.reset(tok)


def test_remote_session_includes_platform_metadata(monkeypatch):
    monkeypatch.setattr("services.native_approval.platform", "win32", raising=False)
    local_client = TestClient(_build_test_app(remote_listener=False))
    remote_client = TestClient(_build_test_app(remote_listener=True))

    # Remote session when remote access is disabled still reports host platform_label.
    disabled_resp = remote_client.get("/api/remote-access/session")
    assert disabled_resp.status_code == 200
    disabled_body = disabled_resp.json()
    assert disabled_body["platform_label"] == "Windows"
    assert disabled_body["auth_method_label"] == "Windows Hello or your Windows password"

    _enable_remote_access(local_client)

    # Unauthenticated remote session reports host platform_label.
    unauth_resp = remote_client.get("/api/remote-access/session")
    assert unauth_resp.status_code == 200
    unauth_body = unauth_resp.json()
    assert unauth_body["platform_label"] == "Windows"
    assert unauth_body["auth_method_label"] == "Windows Hello or your Windows password"

    # Authenticated remote session reports host platform_label.
    _pair_new_device(local_client, remote_client, enable_remote=False)
    auth_resp = remote_client.get("/api/remote-access/session")
    assert auth_resp.status_code == 200
    auth_body = auth_resp.json()
    assert auth_body["authenticated"] is True
    assert auth_body["platform_label"] == "Windows"
    assert auth_body["auth_method_label"] == "Windows Hello or your Windows password"


