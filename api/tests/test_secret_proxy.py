"""Tests for scoped blind-use secret proxy service, router, and tool executor."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import stat
import sys
import urllib.parse
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from services import recent_deletes


def _make_synthetic_gh_token() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX389"
    return "".join(["gh", "p_", body])


def _make_synthetic_other_token() -> str:
    body = "8nBvCxZlKjHgFdSaPmKrTyUiOp4928374651zQxW"
    return "".join(["sk", "-proj-", body])


def _build_app() -> FastAPI:
    from routers.secret_proxy import router as secret_proxy_router

    app = FastAPI()
    app.include_router(secret_proxy_router, prefix="/api")
    return app


@pytest.fixture
def proxy_env(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    recent_deletes.clear()
    app = _build_app()
    client = TestClient(app)
    return client, tmp_path


class _FakeStreamResponse:
    def __init__(self, status_code: int, chunks: list[bytes], headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._chunks = chunks
        self.headers = httpx.Headers(headers or {"content-type": "application/json"})

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeAsyncClient:
    def __init__(self, *, response: _FakeStreamResponse | None = None, exc: Exception | None = None, capture: list | None = None):
        self._response = response
        self._exc = exc
        self._capture = capture if capture is not None else []
        self.init_kwargs: dict = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, *, headers=None, content=None, extensions=None):
        self._capture.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "content": content,
                "extensions": dict(extensions or {}),
                "init_kwargs": dict(self.init_kwargs),
            }
        )
        if self._exc is not None:
            raise self._exc
        return self._response


# ---------------------------------------------------------------------------
# Rule CRUD, validation, confirmation, and recent_deletes
# ---------------------------------------------------------------------------


def test_crud_requires_confirmation_and_records_recent_deletes(proxy_env):
    client, tmp_path = proxy_env
    payload = {
        "name": "github-read",
        "secret_name": "GITHUB_TOKEN",
        "allowed_hosts": ["api.github.com"],
        "allowed_path_prefixes": ["/repos/acme/"],
        "allowed_methods": ["GET"],
    }

    assert client.post("/api/secret-proxy/rules", json=payload).status_code == 400
    assert (
        client.post(
            "/api/secret-proxy/rules",
            headers={"X-YourOS-Confirm": "1"},
            json=payload,
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/secret-proxy/rules",
            json={**payload, "confirm": True},
        ).status_code
        == 400
    )

    created_resp = client.post(
        "/api/secret-proxy/rules",
        headers={"X-YourOS-Confirm": "1"},
        json={**payload, "confirm": True},
    )
    assert created_resp.status_code == 200
    rule = created_resp.json()
    rule_id = rule["id"]
    assert rule_id.startswith("sp_")
    assert rule["name"] == "github-read"
    assert rule["inject_header"] == "Authorization"
    assert rule["inject_prefix"] == "Bearer "

    store_file = tmp_path / "secret_proxy_rules.json"
    assert store_file.exists()
    assert stat.S_IMODE(os.stat(store_file).st_mode) == 0o600

    # Duplicate name rejected
    dup = client.post(
        "/api/secret-proxy/rules",
        headers={"X-YourOS-Confirm": "1"},
        json={**payload, "confirm": True},
    )
    assert dup.status_code == 400

    # PATCH requires confirmation
    assert client.patch(f"/api/secret-proxy/rules/{rule_id}", json={"enabled": False}).status_code == 400
    patched = client.patch(
        f"/api/secret-proxy/rules/{rule_id}",
        headers={"X-YourOS-Confirm": "1"},
        json={"enabled": False, "confirm": True},
    )
    assert patched.status_code == 200
    assert patched.json()["enabled"] is False

    # DELETE requires header and records recent_deletes
    assert client.delete(f"/api/secret-proxy/rules/{rule_id}").status_code == 400
    deleted = client.delete(
        f"/api/secret-proxy/rules/{rule_id}",
        headers={"X-YourOS-Confirm": "1"},
    )
    assert deleted.status_code == 200
    assert recent_deletes.is_id_recent(rule_id) is True


@pytest.mark.parametrize(
    "bad_fields",
    [
        {"allowed_hosts": []},
        {"allowed_hosts": ["*"]},
        {"allowed_hosts": ["*.github.com"]},
        {"allowed_hosts": ["api.github.com:443"]},
        {"allowed_hosts": ["https://api.github.com"]},
        {"allowed_hosts": ["localhost"]},
        {"allowed_hosts": ["127.0.0.1"]},
        {"allowed_hosts": ["10.0.0.5"]},
        {"allowed_hosts": ["169.254.169.254"]},
        {"allowed_path_prefixes": ["repos/acme"]},
        {"allowed_path_prefixes": ["/repos/../secret"]},
        {"allowed_methods": ["TRACE"]},
        {"inject_header": "Host"},
        {"inject_header": "Content-Length"},
        {"inject_header": "Transfer-Encoding"},
    ],
)
def test_rule_validation_rejects_unsafe_configs(proxy_env, bad_fields):
    client, _tmp = proxy_env
    base = {
        "name": "strict-rule",
        "secret_name": "GITHUB_TOKEN",
        "allowed_hosts": ["api.github.com"],
        "allowed_path_prefixes": ["/"],
        "allowed_methods": ["GET"],
        "confirm": True,
    }
    base.update(bad_fields)
    r = client.post("/api/secret-proxy/rules", headers={"X-YourOS-Confirm": "1"}, json=base)
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Proxy execution: strict URL/method/SSRF/headers/scrubbing/audit
# ---------------------------------------------------------------------------


def test_proxy_request_blocks_scheme_userinfo_port_host_path_method(proxy_env, monkeypatch):
    from services import secret_proxy

    client, _tmp = proxy_env
    rule = client.post(
        "/api/secret-proxy/rules",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "gh-issues",
            "secret_name": "GITHUB_TOKEN",
            "allowed_hosts": ["api.github.com"],
            "allowed_path_prefixes": ["/repos/acme/app"],
            "allowed_methods": ["GET"],
            "confirm": True,
        },
    ).json()

    monkeypatch.setattr(secret_proxy.ostk, "secret_get", AsyncMock(return_value=_make_synthetic_gh_token()))

    bad_cases = [
        ("GET", "http://api.github.com/repos/acme/app/issues"),
        ("GET", "file:///etc/passwd"),
        ("GET", "https://user:pass@api.github.com/repos/acme/app/issues"),
        ("GET", "https://api.github.com:8443/repos/acme/app/issues"),
        ("GET", "https://evil.example.com/repos/acme/app/issues"),
        ("GET", "https://api.github.com/repos/other/app/issues"),
        ("GET", "https://api.github.com/repos/acme/app-other/issues"),
        ("GET", "https://api.github.com/repos/acme/app/../../admin"),
        ("GET", "https://api.github.com/repos/acme/app/%2e%2e/secret"),
        ("DELETE", "https://api.github.com/repos/acme/app/issues/1"),
    ]
    for method, url in bad_cases:
        resp = client.post(
            "/api/secret-proxy/request",
            json={"rule_id": rule["id"], "method": method, "url": url},
        )
        assert resp.status_code in (400, 403), f"Expected 400/403 for {method} {url}, got {resp.status_code}"


def test_proxy_request_missing_keychain_secret_returns_409(proxy_env, monkeypatch):
    from services import secret_proxy

    client, _tmp = proxy_env
    client.post(
        "/api/secret-proxy/rules",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "missing-key-rule",
            "secret_name": "UNSET_KEY",
            "allowed_hosts": ["api.github.com"],
            "allowed_path_prefixes": ["/"],
            "allowed_methods": ["GET"],
            "confirm": True,
        },
    )
    monkeypatch.setattr(
        secret_proxy,
        "_resolve_fetch_target",
        AsyncMock(return_value=("https://api.github.com/user", "140.82.112.6")),
    )
    monkeypatch.setattr(secret_proxy.ostk, "secret_get", AsyncMock(return_value=""))

    resp = client.post(
        "/api/secret-proxy/request",
        json={
            "rule_name": "missing-key-rule",
            "method": "GET",
            "url": "https://api.github.com/user",
        },
    )
    assert resp.status_code == 409
    assert "UNSET_KEY" in resp.json()["detail"]


def test_proxy_request_pins_dns_filters_headers_scrubs_secrets_and_audits(proxy_env, monkeypatch):
    from services import secret_proxy

    client, tmp_path = proxy_env
    raw_secret = _make_synthetic_gh_token()
    other_secret = _make_synthetic_other_token()
    url_encoded = urllib.parse.quote(raw_secret, safe="")
    b64_encoded = base64.b64encode(raw_secret.encode("utf-8")).decode("ascii")

    client.post(
        "/api/secret-proxy/rules",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "github-read",
            "secret_name": "GITHUB_TOKEN",
            "allowed_hosts": ["api.github.com"],
            "allowed_path_prefixes": ["/repos/acme/"],
            "allowed_methods": ["GET"],
            "confirm": True,
        },
    )

    monkeypatch.setattr(
        secret_proxy,
        "_resolve_fetch_target",
        AsyncMock(return_value=("https://api.github.com/repos/acme/demo", "140.82.112.6")),
    )
    monkeypatch.setattr(secret_proxy.ostk, "secret_get", AsyncMock(return_value=raw_secret))

    echoed_body = json.dumps(
        {
            "raw": raw_secret,
            "quoted": url_encoded,
            "b64": b64_encoded,
            "other": other_secret,
            "ok": True,
        }
    ).encode("utf-8")
    fake_resp = _FakeStreamResponse(
        200,
        [echoed_body],
        headers={
            "content-type": "application/json",
            "x-echo-token": f"Bearer {raw_secret}",
        },
    )
    captured: list[dict] = []

    def fake_async_client(**kwargs):
        fc = _FakeAsyncClient(response=fake_resp, capture=captured)
        fc.init_kwargs = kwargs
        return fc

    monkeypatch.setattr(secret_proxy.httpx, "AsyncClient", fake_async_client)

    resp = client.post(
        "/api/secret-proxy/request",
        json={
            "rule_name": "github-read",
            "method": "GET",
            "url": "https://api.github.com/repos/acme/demo",
            "headers": {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Authorization": "Bearer attacker-override",
                "Host": "evil.example.com",
                "Cookie": "session=hijack",
                "Proxy-Authorization": "Basic abc",
                "X-Custom-Drop": "drop-me",
            },
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status_code"] == 200
    assert data["truncated"] is False

    # Verify DNS pinning + TLS SNI + httpx hardening + header allowlist
    assert len(captured) == 1
    req = captured[0]
    assert req["init_kwargs"]["follow_redirects"] is False
    assert req["init_kwargs"]["trust_env"] is False
    assert req["url"] == "https://140.82.112.6/repos/acme/demo"
    assert req["extensions"]["sni_hostname"] == "api.github.com"

    sent_lower = {k.lower(): v for k, v in req["headers"].items()}
    assert sent_lower["host"] == "api.github.com"
    assert sent_lower["authorization"] == f"Bearer {raw_secret}"
    assert sent_lower["accept"] == "application/vnd.github+json"
    assert sent_lower["x-github-api-version"] == "2022-11-28"
    assert "cookie" not in sent_lower
    assert "proxy-authorization" not in sent_lower
    assert "x-custom-drop" not in sent_lower

    # Verify every secret form is scrubbed from body and headers
    assert raw_secret not in data["body"]
    assert url_encoded not in data["body"]
    assert b64_encoded not in data["body"]
    assert other_secret not in data["body"]
    assert raw_secret not in json.dumps(data["headers"])

    # Verify audit log contains metadata and NEVER raw secret or headers
    audit_path = tmp_path / "logs" / "secret-proxy.jsonl"
    assert audit_path.exists()
    raw_audit = audit_path.read_text(encoding="utf-8")
    assert raw_secret not in raw_audit
    assert "attacker-override" not in raw_audit
    entry = json.loads(raw_audit.strip().splitlines()[-1])
    assert entry["rule_name"] == "github-read"
    assert entry["host"] == "api.github.com"
    assert entry["method"] == "GET"
    assert entry["status_code"] == 200
    assert "timestamp" in entry


def test_proxy_request_blocks_ssrf_dns_resolution(proxy_env, monkeypatch):
    from services import secret_proxy

    client, _tmp = proxy_env
    client.post(
        "/api/secret-proxy/rules",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "rebind-test",
            "secret_name": "GITHUB_TOKEN",
            "allowed_hosts": ["rebind.example.com"],
            "allowed_path_prefixes": ["/"],
            "allowed_methods": ["GET"],
            "confirm": True,
        },
    )
    monkeypatch.setattr(
        secret_proxy,
        "_resolve_fetch_target",
        AsyncMock(side_effect=ValueError("Blocked private, loopback, or link-local IP address (127.0.0.1)")),
    )

    resp = client.post(
        "/api/secret-proxy/request",
        json={
            "rule_name": "rebind-test",
            "method": "GET",
            "url": "https://rebind.example.com/data",
        },
    )
    assert resp.status_code == 403


def test_proxy_request_scrubs_error_messages_and_enforces_512kb_cap(proxy_env, monkeypatch):
    from services import secret_proxy

    client, _tmp = proxy_env
    raw_secret = _make_synthetic_gh_token()
    client.post(
        "/api/secret-proxy/rules",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "cap-test",
            "secret_name": "GITHUB_TOKEN",
            "allowed_hosts": ["api.github.com"],
            "allowed_path_prefixes": ["/"],
            "allowed_methods": ["GET"],
            "confirm": True,
        },
    )
    monkeypatch.setattr(
        secret_proxy,
        "_resolve_fetch_target",
        AsyncMock(return_value=("https://api.github.com/big", "140.82.112.6")),
    )
    monkeypatch.setattr(secret_proxy.ostk, "secret_get", AsyncMock(return_value=raw_secret))

    # 1. Error string containing raw secret must be scrubbed
    def failing_client(**kwargs):
        return _FakeAsyncClient(exc=httpx.ConnectError(f"Upstream rejected token {raw_secret}"))

    monkeypatch.setattr(secret_proxy.httpx, "AsyncClient", failing_client)
    err_resp = client.post(
        "/api/secret-proxy/request",
        json={"rule_name": "cap-test", "method": "GET", "url": "https://api.github.com/big"},
    )
    assert err_resp.status_code == 502
    assert raw_secret not in err_resp.json()["detail"]

    # 2. Stream > 512 KB triggers truncation and scrubs before truncating
    chunk_size = 64 * 1024
    chunks = [f"secret={raw_secret} ".encode("utf-8") + (b"x" * chunk_size)] + [b"y" * chunk_size for _ in range(9)]
    fake_big = _FakeStreamResponse(200, chunks)

    def big_client(**kwargs):
        return _FakeAsyncClient(response=fake_big)

    monkeypatch.setattr(secret_proxy.httpx, "AsyncClient", big_client)
    ok_resp = client.post(
        "/api/secret-proxy/request",
        json={"rule_name": "cap-test", "method": "GET", "url": "https://api.github.com/big"},
    )
    assert ok_resp.status_code == 200
    body_data = ok_resp.json()
    assert body_data["truncated"] is True
    assert raw_secret not in body_data["body"]
    assert len(body_data["body"].encode("utf-8")) <= 512 * 1024


# ---------------------------------------------------------------------------
# Tool executor integration
# ---------------------------------------------------------------------------


def test_tool_executor_registers_and_executes_secret_proxy_request(tmp_path, monkeypatch):
    from services import secret_proxy, tool_executor

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    by_name = {t["name"]: t for t in tool_executor.TOOL_DEFINITIONS}
    assert "secret_proxy_request" in by_name
    schema_props = by_name["secret_proxy_request"]["input_schema"]["properties"]
    for expected_prop in ("rule_name", "rule_id", "method", "url", "headers", "body"):
        assert expected_prop in schema_props

    # Confirm secret store files are protected from read_file
    assert tool_executor._is_secret_path(tmp_path / "webhooks.json") is True
    assert tool_executor._is_secret_path(tmp_path / "secret_proxy_rules.json") is True

    raw_secret = _make_synthetic_gh_token()
    secret_proxy.create_rule(
        name="tool-gh",
        secret_name="GITHUB_TOKEN",
        allowed_hosts=["api.github.com"],
        allowed_path_prefixes=["/repos/acme/"],
        allowed_methods=["GET"],
    )
    monkeypatch.setattr(
        secret_proxy,
        "_resolve_fetch_target",
        AsyncMock(return_value=("https://api.github.com/repos/acme/x", "140.82.112.6")),
    )
    monkeypatch.setattr(secret_proxy.ostk, "secret_get", AsyncMock(return_value=raw_secret))
    fake_resp = _FakeStreamResponse(200, [f'{{"ok": true, "leak": "{raw_secret}"}}'.encode("utf-8")])
    monkeypatch.setattr(
        secret_proxy.httpx,
        "AsyncClient",
        lambda **kwargs: _FakeAsyncClient(response=fake_resp),
    )

    result_str = asyncio.run(
        tool_executor.execute_tool(
            "secret_proxy_request",
            {
                "rule_name": "tool-gh",
                "method": "GET",
                "url": "https://api.github.com/repos/acme/x",
            },
        )
    )
    parsed = json.loads(result_str)
    assert parsed["status_code"] == 200
    assert raw_secret not in result_str


@pytest.fixture(autouse=True)
def mac_approval(monkeypatch):
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)
