"""Tests for webhook and event trigger service and router."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import stat
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from services import recent_deletes


def _build_app() -> FastAPI:
    from routers.webhooks import router as webhooks_router

    app = FastAPI()
    app.include_router(webhooks_router, prefix="/api")
    return app


def _sign_github(secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _sign_generic(secret: str, raw_body: bytes, timestamp: str | None = None) -> str:
    payload = f"{timestamp}.".encode("utf-8") + raw_body if timestamp else raw_body
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _generic_headers(secret, raw):
    ts = str(int(time.time()))
    return {"x-youros-timestamp": ts, "x-youros-signature-256": _sign_generic(secret, raw, ts)}


@pytest.fixture
def webhooks_env(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    recent_deletes.clear()
    app = _build_app()
    client = TestClient(app)
    return client, tmp_path


# ---------------------------------------------------------------------------
# CRUD & confirmation guardrails
# ---------------------------------------------------------------------------


def test_create_webhook_requires_confirm_header_and_body(webhooks_env):
    client, _tmp = webhooks_env
    payload = {
        "name": "CI Failure Watcher",
        "source": "github",
        "event_filter": "workflow_run",
        "conclusion_filter": "failure",
        "action": "create_task",
    }

    r_no_both = client.post("/api/webhooks", json=payload)
    assert r_no_both.status_code == 400

    r_no_body_confirm = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json=payload,
    )
    assert r_no_body_confirm.status_code == 400

    r_no_header = client.post(
        "/api/webhooks",
        json={**payload, "confirm": True},
    )
    assert r_no_header.status_code == 400


def test_create_get_patch_delete_webhook_masks_secret_and_records_delete(webhooks_env):
    client, tmp_path = webhooks_env
    create_resp = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "CI Failure Watcher",
            "source": "github",
            "event_filter": "workflow_run",
            "conclusion_filter": "failure",
            "action": "create_task",
            "max_per_hour": 12,
            "confirm": True,
        },
    )
    assert create_resp.status_code == 200
    created = create_resp.json()
    wh_id = created["id"]
    raw_secret = created["secret"]

    assert wh_id.startswith("wh_")
    assert len(raw_secret) == 64
    assert created["secret_configured"] is True
    assert created["secret_prefix"] == raw_secret[:6] + "..."

    store_file = tmp_path / "webhooks.json"
    assert store_file.exists()
    assert stat.S_IMODE(os.stat(store_file).st_mode) == 0o600

    # GET list never exposes raw secret
    list_resp = client.get("/api/webhooks")
    assert list_resp.status_code == 200
    rules = list_resp.json()["webhooks"]
    assert len(rules) == 1
    assert "secret" not in rules[0]
    assert rules[0]["secret_configured"] is True
    assert rules[0]["secret_prefix"] == raw_secret[:6] + "..."

    # GET single never exposes raw secret
    get_resp = client.get(f"/api/webhooks/{wh_id}")
    assert get_resp.status_code == 200
    single = get_resp.json()
    assert "secret" not in single
    assert single["secret_configured"] is True

    # PATCH requires confirmation
    bad_patch = client.patch(f"/api/webhooks/{wh_id}", json={"enabled": False})
    assert bad_patch.status_code == 400

    patch_resp = client.patch(
        f"/api/webhooks/{wh_id}",
        headers={"X-YourOS-Confirm": "1"},
        json={"name": "Renamed Watcher", "enabled": False, "confirm": True},
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()
    assert updated["name"] == "Renamed Watcher"
    assert updated["enabled"] is False
    assert "secret" not in updated

    # DELETE requires confirmation header and records recent_deletes
    bad_del = client.delete(f"/api/webhooks/{wh_id}")
    assert bad_del.status_code == 400

    del_resp = client.delete(
        f"/api/webhooks/{wh_id}",
        headers={"X-YourOS-Confirm": "1"},
    )
    assert del_resp.status_code == 200
    assert recent_deletes.is_id_recent(wh_id) is True

    assert client.get(f"/api/webhooks/{wh_id}").status_code == 404


def test_create_task_and_spawn_requires_non_empty_allowed_authors(webhooks_env):
    client, _tmp = webhooks_env
    resp = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "Auto Fix CI",
            "source": "github",
            "event_filter": "workflow_run",
            "action": "create_task_and_spawn",
            "allowed_authors": [],
            "confirm": True,
        },
    )
    assert resp.status_code == 400

    # Create as create_task, then try PATCH to create_task_and_spawn without allowed_authors
    ok_resp = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "Safe Task Rule",
            "source": "github",
            "action": "create_task",
            "confirm": True,
        },
    )
    assert ok_resp.status_code == 200
    wh_id = ok_resp.json()["id"]

    bad_patch = client.patch(
        f"/api/webhooks/{wh_id}",
        headers={"X-YourOS-Confirm": "1"},
        json={"action": "create_task_and_spawn", "confirm": True},
    )
    assert bad_patch.status_code == 400


def test_create_webhook_validates_bounds(webhooks_env):
    client, _tmp = webhooks_env
    for bad_fields in [
        {"name": "   "},
        {"source": "gitlab"},
        {"action": "run_shell"},
        {"max_per_hour": 0},
        {"max_per_hour": 61},
    ]:
        body = {
            "name": "Rule",
            "source": "github",
            "action": "create_task",
            "max_per_hour": 10,
            "confirm": True,
            **bad_fields,
        }
        r = client.post("/api/webhooks", headers={"X-YourOS-Confirm": "1"}, json=body)
        assert r.status_code == 400, f"Expected 400 for {bad_fields}, got {r.status_code}"


# ---------------------------------------------------------------------------
# Ingest: HMAC, size limit, ping, filters, dedupe, rate limit, dispatch
# ---------------------------------------------------------------------------


def test_ingest_rejects_oversized_payload_413(webhooks_env):
    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={"name": "Big Check", "source": "generic", "confirm": True},
    ).json()
    wh_id = created["id"]
    big_body = b"{" + b'"x":"' + (b"a" * (256 * 1024 + 100)) + b'"}'
    resp = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=big_body,
        headers={
            "Content-Type": "application/json",
            "X-YourOS-Signature-256": _sign_generic(created["secret"], big_body),
        },
    )
    assert resp.status_code == 413


def test_ingest_github_hmac_and_ping(webhooks_env):
    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={"name": "GH Ping", "source": "github", "confirm": True},
    ).json()
    wh_id = created["id"]
    secret = created["secret"]
    raw = json.dumps({"zen": "Keep it simple."}).encode("utf-8")

    # Missing signature -> 401
    assert client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw,
        headers={"X-GitHub-Event": "ping"},
    ).status_code == 401

    # Wrong signature -> 401
    assert client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw,
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": "sha256=" + ("0" * 64),
        },
    ).status_code == 401

    # Valid signature on ping -> 200 pong
    resp = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw,
        headers={
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": _sign_github(secret, raw),
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "event": "ping", "action": "pong"}


def test_ingest_generic_timestamp_window_and_signatures(webhooks_env, monkeypatch):
    from services import webhooks as webhooks_svc

    create_mock = AsyncMock(return_value="task_101")
    monkeypatch.setattr(webhooks_svc, "_create_webhook_task", create_mock)

    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={"name": "Generic Hook", "source": "generic", "event_filter": "*", "confirm": True},
    ).json()
    wh_id = created["id"]
    secret = created["secret"]

    raw_stale = json.dumps({"event": "deploy", "summary": "old"}).encode("utf-8")
    stale_ts = str(int(time.time()) - 400)
    r_stale = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw_stale,
        headers={
            "X-YourOS-Timestamp": stale_ts,
            "X-YourOS-Signature-256": _sign_generic(secret, raw_stale, stale_ts),
        },
    )
    assert r_stale.status_code == 401

    raw_fresh = json.dumps({"event": "deploy", "summary": "fresh ts-prefixed"}).encode("utf-8")
    fresh_ts = str(int(time.time()))
    r_fresh = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw_fresh,
        headers={
            "X-YourOS-Timestamp": fresh_ts,
            "X-YourOS-Signature-256": _sign_generic(secret, raw_fresh, fresh_ts),
        },
    )
    assert r_fresh.status_code == 200
    assert r_fresh.json()["task_id"] == "task_101"

    raw_plain = json.dumps({"event": "deploy", "summary": "raw body signed with ts header"}).encode("utf-8")
    r_plain = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw_plain,
        headers={
            "X-YourOS-Timestamp": fresh_ts,
            "X-YourOS-Signature-256": _sign_generic(secret, raw_plain, None),
        },
    )
    assert r_plain.status_code == 401
    for stamp in (None, "nan", "inf", "123.5", str(int(time.time()) + 400)):
        headers = {"X-YourOS-Signature-256": _sign_generic(secret, raw_plain, stamp)}
        if stamp:
            headers["X-YourOS-Timestamp"] = stamp
        assert client.post(f"/api/webhooks/ingest/{wh_id}", content=raw_plain, headers=headers).status_code == 401
    assert create_mock.await_count == 1


def test_ingest_filters_and_untrusted_payload_markers(webhooks_env, monkeypatch):
    from services import webhooks as webhooks_svc

    captured_calls: list[dict] = []

    async def fake_create_task(title: str, description: str, repo_path: str | None = None) -> str:
        captured_calls.append({"title": title, "description": description, "repo_path": repo_path})
        return "task_202"

    monkeypatch.setattr(webhooks_svc, "_create_webhook_task", fake_create_task)

    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "CI Failures",
            "source": "github",
            "event_filter": "workflow_run",
            "conclusion_filter": "failure",
            "action": "create_task",
            "repo_path": "/tmp/example-repo",
            "confirm": True,
        },
    ).json()
    wh_id = created["id"]
    secret = created["secret"]

    # Wrong event -> ignored
    raw_issue = json.dumps({"issue": {"title": "Hi"}}).encode("utf-8")
    r1 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw_issue,
        headers={
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "del-1",
            "X-Hub-Signature-256": _sign_github(secret, raw_issue),
        },
    )
    assert r1.status_code == 200
    assert r1.json() == {"ok": True, "ignored": True}
    assert len(captured_calls) == 0

    # Right event, wrong conclusion -> ignored
    raw_ok = json.dumps({"workflow_run": {"name": "CI", "conclusion": "success"}}).encode("utf-8")
    r2 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw_ok,
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": "del-2",
            "X-Hub-Signature-256": _sign_github(secret, raw_ok),
        },
    )
    assert r2.status_code == 200
    assert r2.json() == {"ok": True, "ignored": True}
    assert len(captured_calls) == 0

    # Right event, right conclusion -> creates task with untrusted markers
    raw_fail = json.dumps(
        {
            "workflow_run": {"name": "Build & Test", "conclusion": "failure"},
            "sender": {"login": "octocat"},
        }
    ).encode("utf-8")
    r3 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw_fail,
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": "del-3",
            "X-Hub-Signature-256": _sign_github(secret, raw_fail),
        },
    )
    assert r3.status_code == 200
    assert r3.json()["task_id"] == "task_202"
    assert len(captured_calls) == 1
    assert "<<<UNTRUSTED_WEBHOOK_PAYLOAD>>>" in captured_calls[0]["description"]
    assert "<<<END_UNTRUSTED_WEBHOOK_PAYLOAD>>>" in captured_calls[0]["description"]
    assert captured_calls[0]["repo_path"] == "/tmp/example-repo"


def test_ingest_replay_dedupe_blocks_mutated_delivery_header(webhooks_env, monkeypatch):
    from services import webhooks as webhooks_svc

    create_mock = AsyncMock(return_value="task_303")
    monkeypatch.setattr(webhooks_svc, "_create_webhook_task", create_mock)

    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={"name": "Dedupe Rule", "source": "github", "event_filter": "issues", "confirm": True},
    ).json()
    wh_id = created["id"]
    secret = created["secret"]

    raw = json.dumps({"issue": {"title": "Fix bug"}, "sender": {"login": "dev1"}}).encode("utf-8")
    sig = _sign_github(secret, raw)

    r1 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw,
        headers={
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "delivery-aaa",
            "X-Hub-Signature-256": sig,
        },
    )
    assert r1.status_code == 200
    assert r1.json().get("deduplicated") is not True
    assert create_mock.await_count == 1

    from types import SimpleNamespace
    later = time.time() + 23 * 3600
    monkeypatch.setattr(webhooks_svc, "time", SimpleNamespace(time=lambda: later))
    client = TestClient(_build_app())
    # Replay same body with mutated unsigned delivery header -> MUST be deduplicated
    r2 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw,
        headers={
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "delivery-bbb-mutated",
            "X-Hub-Signature-256": sig,
        },
    )
    assert r2.status_code == 200
    assert r2.json() == {"ok": True, "deduplicated": True}
    assert create_mock.await_count == 1

    # Replay different body with same delivery header -> ALSO deduplicated
    raw2 = json.dumps({"issue": {"title": "Another bug"}, "sender": {"login": "dev1"}}).encode("utf-8")
    r3 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw2,
        headers={
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "delivery-aaa",
            "X-Hub-Signature-256": _sign_github(secret, raw2),
        },
    )
    assert r3.status_code == 200
    assert r3.json() == {"ok": True, "deduplicated": True}
    assert create_mock.await_count == 1


def test_ingest_rate_limit_enforces_max_per_hour_and_caps_deliveries_ring(webhooks_env, monkeypatch):
    from services import webhooks as webhooks_svc

    counter = 0

    async def fake_create(title: str, description: str, repo_path: str | None = None) -> str:
        nonlocal counter
        counter += 1
        return f"task_{counter}"

    monkeypatch.setattr(webhooks_svc, "_create_webhook_task", fake_create)

    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "Rate Limited",
            "source": "generic",
            "event_filter": "*",
            "max_per_hour": 2,
            "confirm": True,
        },
    ).json()
    wh_id = created["id"]
    secret = created["secret"]

    for idx in range(2):
        raw = json.dumps({"event": "alert", "summary": f"item {idx}"}).encode("utf-8")
        r = client.post(
            f"/api/webhooks/ingest/{wh_id}",
            content=raw,
            headers=_generic_headers(secret, raw),
        )
        assert r.status_code == 200

    raw3 = json.dumps({"event": "alert", "summary": "item 3 over limit"}).encode("utf-8")
    r3 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw3,
        headers=_generic_headers(secret, raw3),
    )
    assert r3.status_code == 429
    assert counter == 2

    # Ring buffer stays capped at 20 even after many test dry runs
    for idx in range(25):
        rt = client.post(
            f"/api/webhooks/{wh_id}/test",
            json={"dry_run": True, "event": "alert", "payload": {"summary": f"dry {idx}"}},
        )
        assert rt.status_code == 200
    rule = client.get(f"/api/webhooks/{wh_id}").json()
    assert len(rule["recent_deliveries"]) == 20


def test_ingest_concurrent_burst_respects_rate_limit_atomically(tmp_path, monkeypatch):
    from services import webhooks as webhooks_svc

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    async def slow_create(title: str, description: str, repo_path: str | None = None) -> str:
        await asyncio.sleep(0.02)
        return "task_burst"

    monkeypatch.setattr(webhooks_svc, "_create_webhook_task", slow_create)

    rule = webhooks_svc.create_webhook(
        name="Burst Rule",
        source="generic",
        event_filter="*",
        max_per_hour=2,
    )
    wh_id = rule["id"]
    secret = rule["secret"]

    async def run_burst():
        tasks = []
        for idx in range(5):
            raw = json.dumps({"event": "burst", "summary": f"msg-{idx}"}).encode("utf-8")
            headers = _generic_headers(secret, raw)
            tasks.append(webhooks_svc.ingest_webhook(wh_id, raw, headers))
        return await asyncio.gather(*tasks, return_exceptions=True)

    results = asyncio.run(run_burst())
    ok_count = sum(1 for r in results if isinstance(r, dict) and r.get("ok"))
    rate_limited = sum(1 for r in results if isinstance(r, webhooks_svc.WebhookRateLimitError))
    assert ok_count == 2
    assert rate_limited == 3


def test_create_task_and_spawn_downgrades_unless_review_gate_and_allowed_author(webhooks_env, monkeypatch):
    from services import webhooks as webhooks_svc

    create_mock = AsyncMock(return_value="task_spawn_1")
    spawn_mock = AsyncMock(return_value={"pid": 4242, "isolation": "worktree"})
    monkeypatch.setattr(webhooks_svc, "_create_webhook_task", create_mock)
    monkeypatch.setattr(webhooks_svc, "_spawn_webhook_agent", spawn_mock)

    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "Auto CI Fixer",
            "source": "github",
            "event_filter": "check_run",
            "conclusion_filter": "timed_out",
            "action": "create_task_and_spawn",
            "allowed_authors": ["trusted-maintainer"],
            "confirm": True,
        },
    ).json()
    wh_id = created["id"]
    secret = created["secret"]

    # Case 1: review gate OFF -> downgrade to task
    monkeypatch.setattr(webhooks_svc, "is_review_gate_enabled", lambda: False)
    raw1 = json.dumps(
        {
            "check_run": {"name": "Tests", "conclusion": "timed_out"},
            "sender": {"login": "trusted-maintainer"},
        }
    ).encode("utf-8")
    r1 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw1,
        headers={
            "X-GitHub-Event": "check_run",
            "X-GitHub-Delivery": "sp-1",
            "X-Hub-Signature-256": _sign_github(secret, raw1),
        },
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "downgraded_to_task"
    assert spawn_mock.await_count == 0

    # Case 2: review gate ON, untrusted author -> downgrade to task
    monkeypatch.setattr(webhooks_svc, "is_review_gate_enabled", lambda: True)
    raw2 = json.dumps(
        {
            "check_run": {"name": "Tests", "conclusion": "timed_out"},
            "sender": {"login": "random-external-user"},
        }
    ).encode("utf-8")
    r2 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw2,
        headers={
            "X-GitHub-Event": "check_run",
            "X-GitHub-Delivery": "sp-2",
            "X-Hub-Signature-256": _sign_github(secret, raw2),
        },
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "downgraded_to_task"
    assert spawn_mock.await_count == 0

    # Case 3: review gate ON + allowed author -> spawns with isolation="worktree"
    raw3 = json.dumps(
        {
            "check_run": {"name": "Tests 3", "conclusion": "timed_out"},
            "sender": {"login": "trusted-maintainer"},
        }
    ).encode("utf-8")
    r3 = client.post(
        f"/api/webhooks/ingest/{wh_id}",
        content=raw3,
        headers={
            "X-GitHub-Event": "check_run",
            "X-GitHub-Delivery": "sp-3",
            "X-Hub-Signature-256": _sign_github(secret, raw3),
        },
    )
    assert r3.status_code == 200
    assert r3.json()["status"] == "spawned"
    assert spawn_mock.await_count == 1
    call_kwargs = spawn_mock.await_args.kwargs
    assert call_kwargs["isolation"] == "worktree"


def test_webhook_test_endpoint_dry_run_default_never_creates_or_spawns(webhooks_env, monkeypatch):
    from services import webhooks as webhooks_svc

    create_mock = AsyncMock(return_value="task_nope")
    spawn_mock = AsyncMock(return_value={"pid": 9999})
    monkeypatch.setattr(webhooks_svc, "_create_webhook_task", create_mock)
    monkeypatch.setattr(webhooks_svc, "_spawn_webhook_agent", spawn_mock)
    monkeypatch.setattr(webhooks_svc, "is_review_gate_enabled", lambda: True)

    client, _tmp = webhooks_env
    created = client.post(
        "/api/webhooks",
        headers={"X-YourOS-Confirm": "1"},
        json={
            "name": "Dry Run Check",
            "source": "github",
            "event_filter": "workflow_run",
            "conclusion_filter": "failure",
            "action": "create_task_and_spawn",
            "allowed_authors": ["owner"],
            "confirm": True,
        },
    ).json()
    wh_id = created["id"]

    resp = client.post(f"/api/webhooks/{wh_id}/test", json={})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["dry_run"] is True
    assert data["matched"] is True
    assert "workflow_run" in data["preview_title"]
    assert "<<<UNTRUSTED_WEBHOOK_PAYLOAD>>>" in data["preview_description"]
    assert "<<<END_UNTRUSTED_WEBHOOK_PAYLOAD>>>" in data["preview_description"]
    assert create_mock.await_count == 0
    assert spawn_mock.await_count == 0


@pytest.fixture(autouse=True)
def mac_approval(monkeypatch):
    monkeypatch.setattr("services.native_approval.platform", "darwin")
    monkeypatch.setattr("services.native_approval._active_console", lambda: True)
    monkeypatch.setattr("services.native_approval._authenticate", lambda reason: True)


@pytest.mark.asyncio
async def test_concurrent_duplicate_reserved_before_dispatch(tmp_path, monkeypatch):
    from services import webhooks as service
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    rule = service.create_webhook(name="Concurrency", source="github")
    raw = b'{"action":"opened"}'
    headers = {"x-hub-signature-256": _sign_github(rule["secret"], raw), "x-github-event": "issues"}

    async def create(*args, **kwargs):
        await asyncio.sleep(0.01)
        return "task_1"

    monkeypatch.setattr(service, "_create_webhook_task", create)
    results = await asyncio.gather(*(service.ingest_webhook(rule["id"], raw, headers) for _ in range(4)))
    assert sum(bool(r.get("deduplicated")) for r in results) == 3
    assert sum(r.get("task_id") == "task_1" for r in results) == 1
