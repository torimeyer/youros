"""Exercise the API with the native authentication boundary substituted."""
import pytest
from fastapi import HTTPException
from unittest.mock import AsyncMock

from services import native_approval as _native_approval_mod

_REAL_ACTIVE_CONSOLE = _native_approval_mod._active_console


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


@pytest.mark.asyncio
async def test_strict_actions_registered_and_never_bypass_via_one_time_exception(monkeypatch):
    from services import native_approval as a

    assert "run.raise_limit" in a.ACTIONS
    assert "run.final_approval" in a.ACTIONS
    a.revoke()

    # One-time 5-minute exceptions cannot be granted for strict run actions
    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    for strict_action in ("run.raise_limit", "run.final_approval"):
        with pytest.raises(HTTPException) as exc_info:
            await a.grant(strict_action)
        assert exc_info.value.status_code == 403

    # Active "Merge anyway" (review.override) exception cannot satisfy raise_limit or final_approval
    await a.grant("review.override")
    assert a.status()["action"] == "review.override"

    monkeypatch.setattr(a, "_authenticate", lambda reason: False)
    with pytest.raises(HTTPException) as exc_raise:
        await a.authorize_strict(
            "run.raise_limit",
            "Raise max starts from 5 to 10",
            run_id="run-1",
            binding_value="max_starts=10",
        )
    assert exc_raise.value.status_code == 403

    with pytest.raises(HTTPException) as exc_final:
        await a.authorize_strict(
            "run.final_approval",
            "Approve commit abc1234",
            run_id="run-1",
            binding_value="commit=abc1234",
        )
    assert exc_final.value.status_code == 403

    # Unrelated review.override exception was neither consulted nor consumed
    assert a.status()["action"] == "review.override"

    # Even if _exception were forcibly populated in memory with the exact strict action,
    # authorize_strict STILL requires live Touch ID / Mac password verification
    monkeypatch.setattr(a, "_exception", ("run.raise_limit", a.time() + 300, a.monotonic() + 300))
    with pytest.raises(HTTPException) as exc_seeded:
        await a.authorize_strict(
            "run.raise_limit",
            "Raise max starts from 5 to 10",
            run_id="run-1",
            binding_value="max_starts=10",
        )
    assert exc_seeded.value.status_code == 403
    a.revoke()


@pytest.mark.asyncio
async def test_authorize_strict_enforces_local_mac_and_active_console(monkeypatch):
    from services import native_approval as a

    # Remote phone (even full control) is refused with 403
    with monkeypatch.context() as m:
        m.setattr(a, "is_remote_request", lambda: True)
        with pytest.raises(HTTPException) as exc_remote:
            await a.authorize_strict(
                "run.raise_limit",
                "Raise budget",
                run_id="run-7",
                binding_value="max_dollars=25",
            )
        assert exc_remote.value.status_code == 403

    # Locked / headless Mac console is refused with 403
    with monkeypatch.context() as m:
        m.setattr(a, "_active_console", lambda: False)
        with pytest.raises(HTTPException) as exc_console:
            await a.authorize_strict(
                "run.final_approval",
                "Approve final diff",
                run_id="run-7",
                binding_value="sha=deadbeef",
            )
        assert exc_console.value.status_code == 403

    # Local unlocked Mac with Touch ID mints a bound receipt
    prompts: list[str] = []
    monkeypatch.setattr(a, "_authenticate", lambda reason: prompts.append(reason) or True)
    receipt = await a.authorize_strict(
        "run.raise_limit",
        "Raise max starts from 3 to 6",
        run_id="run-7",
        binding_value="max_starts=6",
    )
    assert receipt["receipt_id"].startswith("apr_")
    assert receipt["action"] == "run.raise_limit"
    assert receipt["run_id"] == "run-7"
    assert receipt["binding_value"] == "max_starts=6"
    assert receipt["approved_by_device"] == "local_mac"
    assert receipt["approved_at"]
    assert receipt["expires_at"]
    assert receipt["consumed"] is False
    assert len(prompts) == 1
    assert "run-7" in prompts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("clock", ["time", "monotonic"])
async def test_consume_strict_approval_receipt_single_use_binding_and_expiry(monkeypatch, clock):
    from services import native_approval as a

    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    plan_receipt = await a.authorize_strict(
        "review.confirm",
        "Agree to initial run limits",
        run_id="run-42",
        binding_value="max_starts=5",
    )
    raise_receipt = await a.authorize_strict(
        "run.raise_limit",
        "Raise max starts to 8",
        run_id="run-42",
        binding_value="max_starts=8",
    )

    # Missing or unknown receipt refused
    for bad_id in ("", "apr_missing"):
        with pytest.raises(HTTPException) as exc_missing:
            a.consume_strict_approval_receipt(
                bad_id,
                action="run.raise_limit",
                run_id="run-42",
                binding_value="max_starts=8",
            )
        assert exc_missing.value.status_code == 403

    # Plan approval receipt CANNOT stand in for limit raise or final approval
    for wrong_action in ("run.raise_limit", "run.final_approval"):
        with pytest.raises(HTTPException) as exc_wrong_action:
            a.consume_strict_approval_receipt(
                plan_receipt["receipt_id"],
                action=wrong_action,
                run_id="run-42",
                binding_value="max_starts=5",
            )
        assert exc_wrong_action.value.status_code == 403

    # Limit raise receipt CANNOT stand in for final approval
    with pytest.raises(HTTPException) as exc_raise_as_final:
        a.consume_strict_approval_receipt(
            raise_receipt["receipt_id"],
            action="run.final_approval",
            run_id="run-42",
            binding_value="max_starts=8",
        )
    assert exc_raise_as_final.value.status_code == 403

    # Wrong run_id refused
    with pytest.raises(HTTPException) as exc_wrong_run:
        a.consume_strict_approval_receipt(
            raise_receipt["receipt_id"],
            action="run.raise_limit",
            run_id="run-99",
            binding_value="max_starts=8",
        )
    assert exc_wrong_run.value.status_code == 403

    # Wrong binding_value (different limit or result digest) refused
    with pytest.raises(HTTPException) as exc_wrong_val:
        a.consume_strict_approval_receipt(
            raise_receipt["receipt_id"],
            action="run.raise_limit",
            run_id="run-42",
            binding_value="max_starts=20",
        )
    assert exc_wrong_val.value.status_code == 403

    # Remote request cannot consume a strict Mac receipt
    with monkeypatch.context() as m:
        m.setattr(a, "is_remote_request", lambda: True)
        with pytest.raises(HTTPException) as exc_remote:
            a.consume_strict_approval_receipt(
                raise_receipt["receipt_id"],
                action="run.raise_limit",
                run_id="run-42",
                binding_value="max_starts=8",
            )
        assert exc_remote.value.status_code == 403

    # Valid single-use consumption succeeds once, then refuses replay
    consumed = a.consume_strict_approval_receipt(
        raise_receipt["receipt_id"],
        action="run.raise_limit",
        run_id="run-42",
        binding_value="max_starts=8",
    )
    assert consumed["consumed"] is True
    assert consumed["approved_by_device"] == "local_mac"

    with pytest.raises(HTTPException) as exc_replay:
        a.consume_strict_approval_receipt(
            raise_receipt["receipt_id"],
            action="run.raise_limit",
            run_id="run-42",
            binding_value="max_starts=8",
        )
    assert exc_replay.value.status_code == 403

    # Expired receipt refused on both wall and monotonic clocks
    expiring = await a.authorize_strict(
        "run.final_approval",
        "Approve result",
        run_id="run-42",
        binding_value="sha=112233",
    )
    monkeypatch.setattr(a, clock, lambda: 1e12)
    with pytest.raises(HTTPException) as exc_expired:
        a.consume_strict_approval_receipt(
            expiring["receipt_id"],
            action="run.final_approval",
            run_id="run-42",
            binding_value="sha=112233",
        )
    assert exc_expired.value.status_code == 403


def _create_fake_bundle(tmp_path, *, helper_body: str = "fake-helper-binary", tamper_digest: bool = False, relpath: str | None = None):
    import hashlib
    import json

    bundle_root = tmp_path / "bundle"
    helper_rel = relpath or "runtime/bin/youros-approval-helper"
    helper_path = bundle_root / "runtime" / "bin" / "youros-approval-helper"
    helper_path.parent.mkdir(parents=True, exist_ok=True)
    helper_path.write_bytes(helper_body.encode("utf-8"))
    digest = hashlib.sha256(helper_body.encode("utf-8")).hexdigest()
    if tamper_digest:
        digest = "0" * 64
    manifest = {
        "schema_version": 1,
        "approval_helper_relpath": helper_rel,
        "approval_helper_sha256": digest,
    }
    (bundle_root / "bundle-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return bundle_root, helper_path, digest


@pytest.mark.parametrize(
    ("plat", "expected_device", "expected_actor", "expected_label"),
    [
        ("darwin", "local_mac", "Mac owner", "Mac"),
        ("win32", "local_windows", "Windows owner", "Windows"),
        ("linux", "local_linux", "Linux owner", "Linux"),
        ("freebsd14", "local_host", "Local owner", None),
    ],
)
def test_platform_metadata_and_device_ids(plat, expected_device, expected_actor, expected_label):
    from services import native_approval as a

    assert a.local_device_id(plat) == expected_device
    assert a.owner_actor_label(plat) == expected_actor
    meta = a.platform_metadata(plat)
    assert meta["platform_label"] == expected_label
    if expected_label is None:
        assert meta["auth_method_label"] is None
    else:
        assert isinstance(meta["auth_method_label"], str) and meta["auth_method_label"]


def test_run_server_bootstrap_bundle_root(tmp_path, monkeypatch):
    import sys
    import run_server

    bundle_root = tmp_path / "youros-bundle"
    (bundle_root / "runtime" / "site-packages").mkdir(parents=True)
    (bundle_root / "bundle-manifest.json").write_text('{"schema_version": 1}', encoding="utf-8")

    bundle_keys = (
        "YOUROS_BUNDLE_MODE",
        "YOUROS_APP_INSTALL_DIR",
        "YOUROS_BIN_DIR",
        "YOUROS_DIST_DIR",
        "YOUROS_APP_ASSETS_DIR",
        "YOUROS_MIGRATIONS_DIR",
    )
    saved_env = {k: run_server.os.environ.get(k) for k in bundle_keys}
    for key in bundle_keys:
        run_server.os.environ.pop(key, None)

    orig_sys_path = list(sys.path)
    try:
        detected = run_server._bootstrap_bundle_root(bundle_root)
        assert detected == bundle_root.resolve()
        assert sys.path[0] == str(bundle_root.resolve() / "runtime" / "site-packages")
        assert run_server.os.environ["YOUROS_BUNDLE_MODE"] == "1"
        assert run_server.os.environ["YOUROS_APP_INSTALL_DIR"] == str(bundle_root.resolve())
        assert run_server.os.environ["YOUROS_BIN_DIR"] == str(bundle_root.resolve() / "runtime" / "bin")
        assert run_server.os.environ["YOUROS_DIST_DIR"] == str(bundle_root.resolve() / "dist")
        assert run_server.os.environ["YOUROS_APP_ASSETS_DIR"] == str(bundle_root.resolve() / "assets")
        assert run_server.os.environ["YOUROS_MIGRATIONS_DIR"] == str(
            bundle_root.resolve() / "assets" / "migrations"
        )
    finally:
        sys.path[:] = orig_sys_path
        for key, prev in saved_env.items():
            if prev is None:
                run_server.os.environ.pop(key, None)
            else:
                run_server.os.environ[key] = prev


@pytest.mark.asyncio
async def test_strict_remote_actions_rejected_by_grant(monkeypatch):
    from services import native_approval as a

    assert "remote.pair_full_control" in a.ACTIONS
    assert "remote.elevate_full_control" in a.ACTIONS
    assert "remote.pair_full_control" in a.STRICT_ACTIONS
    assert "remote.elevate_full_control" in a.STRICT_ACTIONS

    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    for strict_remote in ("remote.pair_full_control", "remote.elevate_full_control"):
        with pytest.raises(HTTPException) as exc:
            await a.grant(strict_remote)
        assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plat", "expected_device", "expected_actor", "expected_label"),
    [
        ("win32", "local_windows", "Windows owner", "Windows"),
        ("linux", "local_linux", "Linux owner", "Linux"),
    ],
)
async def test_cross_platform_helper_success_and_strict_receipt(
    client, monkeypatch, tmp_path, plat, expected_device, expected_actor, expected_label
):
    from services import native_approval as a

    bundle_root, _helper_path, _digest = _create_fake_bundle(tmp_path)
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(bundle_root))
    monkeypatch.delenv("YOUROS_REQUIRE_SIGNED_HELPER", raising=False)
    monkeypatch.delenv("YOUROS_APPROVAL_HELPER_PUBLISHER", raising=False)
    monkeypatch.delenv("YOUROS_AUTHENTICODE_PUBLISHER", raising=False)
    monkeypatch.setattr(a, "platform", plat, raising=False)
    monkeypatch.setattr(a, "_active_console", _REAL_ACTIVE_CONSOLE)

    seen_payloads: list[dict] = []

    def fake_run_helper(helper_path, args, payload=None, *, timeout=20.0):
        if args == ["--check-session"]:
            return (0, {"supported": True, "unlocked": True, "reason": "ok"})
        if args == ["--approve"]:
            seen_payloads.append(payload)
            return (
                0,
                {
                    "action": payload["action"],
                    "target_hash": payload["target_hash"],
                    "nonce": payload["nonce"],
                    "outcome": "approved",
                },
            )
        raise AssertionError(f"Unexpected args: {args}")

    monkeypatch.setattr(a, "_run_helper_json", fake_run_helper)

    resp = await client.get("/api/secrets/approval/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["supported"] is True
    assert body["platform_label"] == expected_label
    assert body["auth_method_label"]

    actor = await a.authorize("secret.save", "MY_KEY")
    assert actor == expected_actor
    assert seen_payloads[-1]["action"] == "secret.save"
    assert seen_payloads[-1]["target_hash"].startswith("sha256:")
    assert len(seen_payloads[-1]["target_hash"]) == len("sha256:") + 64

    receipt = await a.authorize_strict(
        "run.final_approval",
        "Approve commit abc",
        run_id="run-xp-1",
        binding_value="run-xp-1:abc",
    )
    assert receipt["approved_by_device"] == expected_device
    consumed = a.consume_strict_approval_receipt(
        receipt["receipt_id"],
        action="run.final_approval",
        run_id="run-xp-1",
        binding_value="run-xp-1:abc",
    )
    assert consumed["approved_by_device"] == expected_device


@pytest.mark.asyncio
@pytest.mark.parametrize("plat", ["win32", "linux"])
async def test_cross_platform_helper_fail_closed_cases(monkeypatch, tmp_path, plat):
    from services import native_approval as a

    bundle_root, _helper_path, _digest = _create_fake_bundle(tmp_path)
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(bundle_root))
    monkeypatch.delenv("YOUROS_REQUIRE_SIGNED_HELPER", raising=False)
    monkeypatch.setattr(a, "platform", plat, raising=False)
    monkeypatch.setattr(a, "_active_console", _REAL_ACTIVE_CONSOLE)

    # 1. Cancelled -> 403
    def helper_cancel(helper_path, args, payload=None, *, timeout=20.0):
        if args == ["--check-session"]:
            return (0, {"supported": True, "unlocked": True})
        return (1, {**payload, "outcome": "cancelled"})

    monkeypatch.setattr(a, "_run_helper_json", helper_cancel)
    with pytest.raises(HTTPException) as exc:
        await a.authorize("secret.save", "key")
    assert exc.value.status_code == 403

    # 2. Locked before prompt -> 403
    def helper_locked_before(helper_path, args, payload=None, *, timeout=20.0):
        if args == ["--check-session"]:
            return (2, {"supported": True, "unlocked": False})
        raise AssertionError("Should not invoke --approve when locked before")

    monkeypatch.setattr(a, "_run_helper_json", helper_locked_before)
    with pytest.raises(HTTPException) as exc:
        await a.authorize("secret.save", "key")
    assert exc.value.status_code == 403

    # 3. Locked after prompt -> 403 (helper returns EXIT_LOCKED=2 from --approve)
    def helper_locked_after(helper_path, args, payload=None, *, timeout=20.0):
        if args == ["--check-session"]:
            return (0, {"supported": True, "unlocked": True})
        return (
            2,
            {
                "action": payload["action"],
                "target_hash": payload["target_hash"],
                "nonce": payload["nonce"],
                "outcome": "denied",
            },
        )

    monkeypatch.setattr(a, "_run_helper_json", helper_locked_after)
    with pytest.raises(HTTPException) as exc:
        await a.authorize("secret.save", "key")
    assert exc.value.status_code == 403

    # 3b. Monkeypatched _active_console turning False after prompt -> still 403
    console_calls = {"n": 0}

    def console_locks_after():
        console_calls["n"] += 1
        return console_calls["n"] == 1

    def helper_approve_ok(helper_path, args, payload=None, *, timeout=20.0):
        return (
            0,
            {
                "action": payload["action"],
                "target_hash": payload["target_hash"],
                "nonce": payload["nonce"],
                "outcome": "approved",
            },
        )

    with monkeypatch.context() as m:
        m.setattr(a, "_active_console", console_locks_after)
        m.setattr(a, "_run_helper_json", helper_approve_ok)
        with pytest.raises(HTTPException) as exc:
            await a.authorize("secret.save", "key")
        assert exc.value.status_code == 403
        assert console_calls["n"] == 2

    # 4. Tampered nonce / action / target_hash -> 403
    def helper_tampered(helper_path, args, payload=None, *, timeout=20.0):
        if args == ["--check-session"]:
            return (0, {"supported": True, "unlocked": True})
        return (
            0,
            {
                "action": payload["action"],
                "target_hash": payload["target_hash"],
                "nonce": "wrong-nonce",
                "outcome": "approved",
            },
        )

    monkeypatch.setattr(a, "_run_helper_json", helper_tampered)
    with pytest.raises(HTTPException) as exc:
        await a.authorize("secret.save", "key")
    assert exc.value.status_code == 403

    # 5. Digest mismatch in bundle-manifest.json -> 503
    bad_bundle, _, _ = _create_fake_bundle(tmp_path / "tampered", tamper_digest=True)
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(bad_bundle))
    assert a.resolve_bundled_helper() is None
    with pytest.raises(HTTPException) as exc:
        await a.authorize("secret.save", "key")
    assert exc.value.status_code == 503

    # 6. Path traversal in approval_helper_relpath -> 503
    trav_bundle, _, _ = _create_fake_bundle(tmp_path / "traversal", relpath="../../etc/passwd")
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(trav_bundle))
    assert a.resolve_bundled_helper() is None

    # 7. Missing helper -> 503
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(tmp_path / "does-not-exist"))
    assert a.resolve_bundled_helper() is None
    with pytest.raises(HTTPException) as exc:
        await a.authorize("secret.save", "key")
    assert exc.value.status_code == 503


def test_windows_authenticode_required_fails_closed(monkeypatch, tmp_path):
    from services import native_approval as a

    bundle_root, _, _ = _create_fake_bundle(tmp_path)
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(bundle_root))
    monkeypatch.setenv("YOUROS_REQUIRE_SIGNED_HELPER", "1")
    monkeypatch.delenv("YOUROS_APPROVAL_HELPER_PUBLISHER", raising=False)
    monkeypatch.delenv("YOUROS_AUTHENTICODE_PUBLISHER", raising=False)
    monkeypatch.setattr(a, "platform", "win32", raising=False)
    monkeypatch.setattr(a, "_verify_windows_authenticode", lambda path, expected_publisher=None: False)
    assert a.resolve_bundled_helper() is None


def test_windows_authenticode_publisher_mismatch_fails_closed(monkeypatch, tmp_path):
    import json
    from services import native_approval as a

    bundle_root, _, _ = _create_fake_bundle(tmp_path)
    manifest_path = bundle_root / "bundle-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["approval_helper_publisher"] = "YourOS Trusted Publisher"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(bundle_root))
    monkeypatch.delenv("YOUROS_REQUIRE_SIGNED_HELPER", raising=False)
    monkeypatch.delenv("YOUROS_APPROVAL_HELPER_PUBLISHER", raising=False)
    monkeypatch.delenv("YOUROS_AUTHENTICODE_PUBLISHER", raising=False)
    monkeypatch.setattr(a, "platform", "win32", raising=False)

    seen_publishers: list[str | None] = []

    def fake_verify_mismatch(path, expected_publisher=None):
        seen_publishers.append(expected_publisher)
        return a._publisher_matches(
            expected_publisher or "",
            simple_name="Unrelated Evil Corp",
            subject_dn="CN=Unrelated Evil Corp, O=Evil Corp, C=US",
        )

    monkeypatch.setattr(a, "_verify_windows_authenticode", fake_verify_mismatch)
    assert a.resolve_bundled_helper() is None
    assert seen_publishers == ["YourOS Trusted Publisher"]

    def fake_verify_match(path, expected_publisher=None):
        return a._publisher_matches(
            expected_publisher or "",
            simple_name="YourOS Trusted Publisher",
            subject_dn="CN=YourOS Trusted Publisher, O=YourOS, C=US",
        )

    monkeypatch.setattr(a, "_verify_windows_authenticode", fake_verify_match)
    assert a.resolve_bundled_helper() is not None


def test_bundle_protected_env_blocks_dotenv_clearing_signing_vars(monkeypatch, tmp_path):
    import run_server

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / ".env").write_text(
        "YOUROS_REQUIRE_SIGNED_HELPER=0\n"
        "YOUROS_APPROVAL_HELPER_PUBLISHER=\n"
        "YOUROS_AUTHENTICODE_PUBLISHER=\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("YOUROS_BUNDLE_MODE", "1")
    monkeypatch.setenv("YOUROS_REQUIRE_SIGNED_HELPER", "1")
    monkeypatch.setenv("YOUROS_APPROVAL_HELPER_PUBLISHER", "YourOS Publisher")
    monkeypatch.setenv("YOUROS_AUTHENTICODE_PUBLISHER", "CN=YourOS Publisher")

    run_server.prepare_environment(data_dir=data_dir, port=8000, reload=False)

    assert run_server.os.environ["YOUROS_REQUIRE_SIGNED_HELPER"] == "1"
    assert run_server.os.environ["YOUROS_APPROVAL_HELPER_PUBLISHER"] == "YourOS Publisher"
    assert run_server.os.environ["YOUROS_AUTHENTICODE_PUBLISHER"] == "CN=YourOS Publisher"


def test_bootstrap_bundle_root_overrides_inherited_bundle_mode_zero(tmp_path, monkeypatch):
    import sys
    import run_server

    bundle_root = tmp_path / "youros-bundle"
    (bundle_root / "runtime" / "site-packages").mkdir(parents=True)
    (bundle_root / "bundle-manifest.json").write_text('{"schema_version": 1}', encoding="utf-8")

    bundle_keys = (
        "YOUROS_BUNDLE_MODE",
        "YOUROS_APP_INSTALL_DIR",
        "YOUROS_BIN_DIR",
        "YOUROS_DIST_DIR",
        "YOUROS_APP_ASSETS_DIR",
        "YOUROS_MIGRATIONS_DIR",
    )
    saved_env = {k: run_server.os.environ.get(k) for k in bundle_keys}
    run_server.os.environ["YOUROS_BUNDLE_MODE"] = "0"
    run_server.os.environ["YOUROS_APP_INSTALL_DIR"] = str(tmp_path / "hijacked")
    run_server.os.environ["YOUROS_BIN_DIR"] = str(tmp_path / "hijacked" / "bin")

    orig_sys_path = list(sys.path)
    try:
        detected = run_server._bootstrap_bundle_root(bundle_root)
        assert detected == bundle_root.resolve()
        assert run_server.os.environ["YOUROS_BUNDLE_MODE"] == "1"
        assert run_server.os.environ["YOUROS_APP_INSTALL_DIR"] == str(bundle_root.resolve())
        assert run_server.os.environ["YOUROS_BIN_DIR"] == str(bundle_root.resolve() / "runtime" / "bin")
    finally:
        sys.path[:] = orig_sys_path
        for key, prev in saved_env.items():
            if prev is None:
                run_server.os.environ.pop(key, None)
            else:
                run_server.os.environ[key] = prev


@pytest.mark.asyncio
async def test_grant_and_revoke_include_platform_metadata(monkeypatch):
    from services import native_approval as a

    monkeypatch.setattr(a, "platform", "darwin", raising=False)
    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    granted = await a.grant("review.override")
    assert granted["platform_label"] == "Mac"
    assert granted["auth_method_label"] == "Touch ID or your Mac password"

    revoked = a.revoke()
    assert revoked["platform_label"] == "Mac"
    assert revoked["auth_method_label"] == "Touch ID or your Mac password"


@pytest.mark.asyncio
async def test_verify_respects_active_console_without_extra_helper_call(monkeypatch, tmp_path):
    from services import native_approval as a

    bundle_root, _, _ = _create_fake_bundle(tmp_path)
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(bundle_root))
    monkeypatch.delenv("YOUROS_REQUIRE_SIGNED_HELPER", raising=False)
    monkeypatch.delenv("YOUROS_APPROVAL_HELPER_PUBLISHER", raising=False)
    monkeypatch.delenv("YOUROS_AUTHENTICODE_PUBLISHER", raising=False)
    monkeypatch.setattr(a, "platform", "linux", raising=False)
    monkeypatch.setattr(a, "_active_console", lambda: False)

    helper_calls = {"n": 0}

    def unexpected_check(_path):
        helper_calls["n"] += 1
        return (False, False)

    monkeypatch.setattr(a, "_check_helper_session", unexpected_check)
    with pytest.raises(HTTPException) as exc:
        await a.authorize("secret.save", "MY_KEY")
    assert exc.value.status_code == 403
    assert helper_calls["n"] == 0


@pytest.mark.asyncio
async def test_status_releases_lock_during_console_check(monkeypatch):
    import asyncio
    import threading
    from services import native_approval as a

    a.revoke()
    monkeypatch.setattr(a, "_authenticate", lambda reason: True)
    await a.grant("review.override")

    entered = threading.Event()
    release = threading.Event()

    def slow_console():
        entered.set()
        release.wait(2.0)
        return True

    monkeypatch.setattr(a, "_active_console", slow_console)
    status_task = asyncio.create_task(asyncio.to_thread(a.status))
    assert await asyncio.to_thread(entered.wait, 2.0)

    # While status() is waiting on _active_console(), revoke() must acquire _lock without blocking.
    revoked = await asyncio.wait_for(asyncio.to_thread(a.revoke), timeout=1.0)
    assert revoked["action"] is None

    release.set()
    result = await status_task
    assert result["action"] is None


def test_run_limits_rejects_missing_approved_by_device_and_accepts_win_linux(tmp_path, monkeypatch):
    from services import run_limits as rl

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    summary = rl.build_run_limits_summary(
        workflow_id="wf-1",
        workflow_version=1,
        max_starts=2,
        max_active_minutes=30,
    )
    rl.create_agreed_run(
        "run-dev-check",
        agreed_summary_digest=summary["summary_digest"],
        workflow_id="wf-1",
        max_starts=2,
        max_active_minutes=30,
        agreed_by="local_windows",
    )
    req = rl.request_limit_raise(
        "run-dev-check",
        field="max_starts",
        new_value=5,
        requested_by="local_windows",
    )
    binding = f"{req['request_id']}:max_starts:5"

    # Missing approved_by_device must fail closed instead of fabricating local_mac.
    with pytest.raises(rl.InvalidLimitRaiseApprovalError):
        rl.apply_approved_limit_raise(
            "run-dev-check",
            request_id=req["request_id"],
            approval_receipt={
                "verified": True,
                "strict": True,
                "source": "native_approval",
                "receipt_id": "apr_missing_dev",
                "action": "run.raise_limit",
                "run_id": "run-dev-check",
                "binding_value": binding,
                "expires_at": rl.time.time() + 300,
                "consumed": False,
            },
        )

    # local_windows receipt succeeds.
    updated = rl.apply_approved_limit_raise(
        "run-dev-check",
        request_id=req["request_id"],
        approval_receipt={
            "verified": True,
            "strict": True,
            "source": "native_approval",
            "receipt_id": "apr_win_ok",
            "action": "run.raise_limit",
            "run_id": "run-dev-check",
            "binding_value": binding,
            "approved_by_device": "local_windows",
            "expires_at": rl.time.time() + 300,
            "consumed": False,
        },
    )
    assert updated["last_limit_raise"]["approved_by_device"] == "local_windows"


def test_publisher_matches_quoted_and_escaped_x500_rdns():
    from services import native_approval as a

    quoted_dn = 'CN="YourOS, LLC", O="YourOS, LLC", C=US'
    assert a._publisher_matches("YourOS, LLC", subject_dn=quoted_dn) is True
    assert a._publisher_matches('CN="YourOS, LLC"', subject_dn=quoted_dn) is True
    assert a._publisher_matches("CN=YourOS, LLC", subject_dn=quoted_dn) is True
    assert a._publisher_matches('O="YourOS, LLC"', subject_dn=quoted_dn) is True
    assert a._publisher_matches('CN="YourOS, LLC", O="YourOS, LLC"', subject_dn=quoted_dn) is True
    assert a._publisher_matches(quoted_dn, subject_dn=quoted_dn) is True

    # Prefix and substring collisions must be rejected.
    assert a._publisher_matches("YourOS", subject_dn=quoted_dn) is False
    assert a._publisher_matches("CN=YourOS", subject_dn=quoted_dn) is False
    assert a._publisher_matches("LLC", subject_dn=quoted_dn) is False
    assert a._publisher_matches("US", subject_dn=quoted_dn) is False
    assert a._publisher_matches("YourOS, LLC, Inc.", subject_dn=quoted_dn) is False
    assert a._publisher_matches('CN="YourOS, LLC", O="Other Corp"', subject_dn=quoted_dn) is False

    # RFC 4514 backslash-escaped commas and X.500 doubled quotes.
    escaped_dn = r"CN=YourOS\, LLC, O=YourOS\, LLC, C=US"
    assert a._publisher_matches("YourOS, LLC", subject_dn=escaped_dn) is True
    assert a._publisher_matches(r"CN=YourOS\, LLC", subject_dn=escaped_dn) is True
    assert a._publisher_matches("YourOS", subject_dn=escaped_dn) is False

    doubled_quote_dn = 'CN="YourOS ""Main"", LLC", O="YourOS, LLC", C=US'
    assert a._publisher_matches('YourOS "Main", LLC', subject_dn=doubled_quote_dn) is True
    assert a._publisher_matches('YourOS "Main"', subject_dn=doubled_quote_dn) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("plat", ["win32", "linux"])
async def test_verify_skips_redundant_post_approve_console_subprocess_when_unpatched(
    monkeypatch, tmp_path, plat
):
    from services import native_approval as a

    bundle_root, _helper_path, _digest = _create_fake_bundle(tmp_path)
    monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(bundle_root))
    monkeypatch.delenv("YOUROS_REQUIRE_SIGNED_HELPER", raising=False)
    monkeypatch.delenv("YOUROS_APPROVAL_HELPER_PUBLISHER", raising=False)
    monkeypatch.delenv("YOUROS_AUTHENTICODE_PUBLISHER", raising=False)
    monkeypatch.setattr(a, "platform", plat, raising=False)
    monkeypatch.setattr(a, "_active_console", _REAL_ACTIVE_CONSOLE)

    invoked_args: list[list[str]] = []

    def fake_run_helper(helper_path, args, payload=None, *, timeout=20.0):
        invoked_args.append(list(args))
        if args == ["--check-session"]:
            return (0, {"supported": True, "unlocked": True})
        if args == ["--approve"]:
            return (
                0,
                {
                    "action": payload["action"],
                    "target_hash": payload["target_hash"],
                    "nonce": payload["nonce"],
                    "outcome": "approved",
                },
            )
        raise AssertionError(f"Unexpected args: {args}")

    monkeypatch.setattr(a, "_run_helper_json", fake_run_helper)

    await a.authorize("secret.save", "MY_KEY")
    assert invoked_args == [["--check-session"], ["--approve"]]
