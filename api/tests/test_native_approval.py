"""Exercise the API with the native authentication boundary substituted."""
import pytest
from fastapi import HTTPException
from unittest.mock import AsyncMock


@pytest.mark.asyncio
async def test_no_header_can_authorize_proxy_or_trust(client, monkeypatch, tmp_path):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.setattr("services.provider_detection.sign_ostk_humanfile", AsyncMock(return_value={}))
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    headers = {"X-YourOS-Confirm": "1"}
    for path, fields in [
        ("secrets/trust-sign", {}),
        ("secret-proxy/rules", {"name": "demo", "secret_name": "KEY", "allowed_hosts": ["example.org"]}),
        ("webhooks", {"name": "demo"}),
    ]:
        result = await client.post("/api/" + path, headers=headers, json={"confirm": True, **fields})
        assert result.status_code == 403
    assert (await client.get("/api/secret-proxy/rules")).json()["rules"] == []


@pytest.mark.asyncio
async def test_exception_is_scoped_single_use_and_revocable(monkeypatch):
    from services import native_approval as a
    a.revoke()
    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    await a.grant("review.override")
    monkeypatch.setattr(a, "_authenticate", lambda reason: False)
    with pytest.raises(HTTPException):
        await a.grant("review.override")
    with pytest.raises(HTTPException):
        await a.authorize("trust.sign", "file")
    assert await a.authorize("review.override", "branch") == "One-time exception"
    with pytest.raises(HTTPException):
        await a.authorize("review.override", "branch")
    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    await a.grant("review.override")
    a.revoke()
    assert a.status()["action"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("clock", ["time", "monotonic"])
async def test_expiry_and_remote_denial(monkeypatch, clock):
    from services import native_approval as a
    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    await a.grant("review.override")
    with monkeypatch.context() as m:
        m.setattr(a, "is_remote_request", lambda: True)
        with pytest.raises(HTTPException):
            await a.authorize("review.override", "branch")
    monkeypatch.setattr(a, clock, lambda: 1e12)
    assert a.status()["action"] is None


@pytest.mark.asyncio
async def test_denied_secret_write(client, monkeypatch):
    from routers.secrets import ostk
    monkeypatch.setattr(ostk, "secret_set", AsyncMock())
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    response = await client.post("/api/secrets", json={"key": "KEY", "value": "test"})
    assert response.status_code == 403
    ostk.secret_set.assert_not_called()


@pytest.fixture(autouse=True)
def mac_approval(monkeypatch, tmp_path):
    target = tmp_path / "HUMANFILE"
    target.write_text("test trust")
    monkeypatch.setattr("services.provider_detection._resolve_humanfile_path", lambda *a, **kw: target)
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "PATCH"])
async def test_phone_cannot_change_settings_credentials(client, monkeypatch, method):
    from services.remote_access import REMOTE_REQUEST_CTX
    from services.settings_store import settings_store
    monkeypatch.setattr(settings_store, "update", lambda body: None)
    token = REMOTE_REQUEST_CTX.set({"is_remote": True, "permission": "control"})
    try:
        result = await client.request(method, "/api/settings", json={"gemini_api_key": "dummy"})
        assert result.status_code == 403
    finally:
        REMOTE_REQUEST_CTX.reset(token)


@pytest.mark.asyncio
async def test_grant_http_boundary_and_revoke(client):
    url = "/api/secrets/approval/grant"
    payload = {"action": "review.override"}
    header = {"X-YourOS-Confirm": "1"}
    for headers in ({}, {**header, "Sec-Fetch-Site": "same-site"}, {**header, "X-Real-IP": "192.0.2.1"}, {**header, "Sec-Fetch-Site": "cross-site"}, {**header, "Authorization": "Bearer paired"}):
        assert (await client.post(url, headers=headers, json=payload)).status_code == 403
    response = await client.post(url, headers=header, json=payload)
    assert response.status_code == 200
    assert response.json()["action"] == payload["action"]
    assert (await client.post("/api/secrets/approval/revoke")).json()["action"] is None


@pytest.mark.asyncio
async def test_revocation_cancels_pending_grant(monkeypatch):
    from services import native_approval as a
    def revoke_during_prompt(reason):
        a.revoke()
        return True
    monkeypatch.setattr(a, "_authenticate", revoke_during_prompt)
    with pytest.raises(HTTPException) as error:
        await a.grant("trust.sign")
    assert error.value.status_code == 409
    assert a.status()["action"] is None


@pytest.mark.asyncio
async def test_changed_humanfile_prevents_signing(client, monkeypatch, tmp_path):
    signer = AsyncMock(return_value={})
    monkeypatch.setattr("services.provider_detection.sign_ostk_humanfile", signer)
    def change(reason):
        (tmp_path / "HUMANFILE").write_text("changed")
        return True
    monkeypatch.setattr("services.native_approval._authenticate", change)
    response = await client.post("/api/secrets/trust-sign", headers={"X-YourOS-Confirm": "1"}, json={"confirm": True})
    assert response.status_code == 409
    signer.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_authentication_fails_closed(monkeypatch):
    from services import native_approval as a
    def missing(reason):
        raise ImportError()
    monkeypatch.setattr(a, "_authenticate", missing)
    with pytest.raises(HTTPException) as error:
        await a.authorize("secret.save", "example")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_local_settings_key_needs_approval(client, monkeypatch):
    from services.settings_store import settings_store
    monkeypatch.setattr(settings_store, "update", lambda body: None)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    result = await client.patch("/api/settings", json={"gemini_api_key": "dummy"})
    assert result.status_code == 403


@pytest.mark.asyncio
async def test_locked_console_clears_exception_and_blocks_approval(monkeypatch):
    from services import native_approval as a
    await a.grant("trust.sign")
    monkeypatch.setattr(a, "_active_console", lambda: False)
    with pytest.raises(HTTPException) as error:
        await a.authorize("trust.sign", "file")
    assert error.value.status_code == 403
    assert a.status()["action"] is None


@pytest.mark.asyncio
async def test_overlap_rejected_before_second_prompt(monkeypatch):
    import asyncio
    import threading
    from services import native_approval as a
    waiting, finish = threading.Event(), threading.Event()

    def pending(reason):
        waiting.set()
        return finish.wait(5)

    monkeypatch.setattr(a, "_authenticate", pending)
    first = asyncio.create_task(a.authorize("secret.save", "key"))
    try:
        assert await asyncio.to_thread(waiting.wait, 2)
        with pytest.raises(HTTPException) as error:
            await a.authorize("secret.delete", "key")
        assert error.value.status_code == 409
    finally:
        finish.set()
        await first


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"review_gate_reviewer": "gemini"},
    {"review_gate_max_revisions": 0},
    {"mcp_servers": [{"name": "demo", "url": "https://example.org/mcp"}]},
])
async def test_protected_settings_denied(client, monkeypatch, change):
    from services.settings_store import settings_store
    monkeypatch.setattr(settings_store, "load", lambda: {"review_gate_enabled": True, "review_gate_reviewer": "claude"})
    monkeypatch.setattr(settings_store, "update", lambda body: None)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: False)
    assert (await client.patch("/api/settings", json=change)).status_code == 403


@pytest.mark.asyncio
async def test_settings_conflict(client, monkeypatch):
    from services.settings_store import settings_store
    current = {"review_gate_enabled": True, "review_gate_reviewer": "claude"}
    monkeypatch.setattr(settings_store, "load", lambda: dict(current))
    monkeypatch.setattr(settings_store, "update", lambda body: None)
    def change(reason):
        current["review_gate_reviewer"] = "codex"
        return True
    monkeypatch.setattr("services.native_approval._authenticate", change)
    assert (await client.patch("/api/settings", json={"review_gate_enabled": False})).status_code == 409


@pytest.mark.asyncio
async def test_explicit_approved_trust_path(client, tmp_path, monkeypatch):
    import subprocess
    from unittest.mock import Mock
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr("services.provider_detection.detect_ostk_trust", AsyncMock(return_value={"humanfile_valid":True}))
    monkeypatch.setattr("services.provider_detection.subprocess.run", run)
    response = await client.post("/api/secrets/trust-sign", headers={"X-YourOS-Confirm":"1"}, json={"confirm":True})
    assert response.status_code == 200
    assert run.call_args.args[0] == ["ostk", "trust", "sign", str(tmp_path / "HUMANFILE")]


@pytest.mark.asyncio
async def test_long_target_is_bound_to_prompt(monkeypatch):
    from services import native_approval as a
    reasons = []
    monkeypatch.setattr(a, "_authenticate", lambda reason: reasons.append(reason) or True)
    for suffix in ("a", "b"):
        await a.authorize("review.override", "branch " + "x" * 400 + suffix)
    assert reasons[0] != reasons[1]
    assert max(map(len, reasons)) <= 350


@pytest.mark.asyncio
async def test_unsupported_host_reports_unavailable(client, monkeypatch):
    from services import native_approval as a
    monkeypatch.setattr(a, "platform", "win32", raising=False)
    status = await client.get("/api/secrets/approval/status")
    assert status.json()["supported"] is False
    with pytest.raises(HTTPException) as error:
        await a.authorize("trust.sign", "file")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_webhook_prompt_describes_config_change(client, monkeypatch, tmp_path):
    from services import webhooks
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    rule = webhooks.create_webhook(name="demo")
    reasons = []
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: reasons.append(reason) or False)
    result = await client.patch("/api/webhooks/" + rule["id"], headers={"X-YourOS-Confirm": "1"},
                                json={"enabled": False, "event_filter": "push", "confirm": True})
    assert result.status_code == 403
    assert "enabled" in reasons[0] and "push" in reasons[0] and rule["secret"] not in reasons[0]


@pytest.mark.asyncio
async def test_start_fresh_names_the_file_in_the_mac_prompt(monkeypatch):
    from services import native_approval as a
    asked = []
    monkeypatch.setattr(a, "_authenticate", lambda reason: asked.append(reason) or True)
    await a.authorize("storage.fresh", "start_records.json")
    assert asked == ["Start fresh without a damaged file: start_records.json"]
