"""Tests for the /decisions router backed by services.decisions_store."""
from __future__ import annotations

from fastapi.testclient import TestClient

import main

client = TestClient(main.app)


def test_list_decisions_returns_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())

    resp_create = client.post(
        "/api/decisions",
        json={"key": "theme", "value": "dark", "reason": "readability"},
    )
    assert resp_create.status_code == 200

    resp = client.get("/api/decisions")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert len(body["decisions"]) == 1
    assert body["decisions"][0]["key"] == "theme"
    assert body["decisions"][0]["value"] == "dark"
    assert body["decisions"][0]["reason"] == "readability"


def test_list_decisions_handles_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())

    resp = client.get("/api/decisions")
    assert resp.status_code == 200
    assert resp.json() == {"decisions": [], "count": 0}


def test_create_decision_supersedes_and_validates_key(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())
    monkeypatch.setattr("routers.decisions.team_sync.load_config", lambda: None)

    bad = client.post("/api/decisions", json={"key": "!!!", "value": "dark"})
    assert bad.status_code == 422

    bad_prefix = client.post("/api/decisions", json={"key": "pattern:tier:1", "value": "x"})
    assert bad_prefix.status_code == 422

    bad_vis = client.post("/api/decisions", json={"key": "theme", "value": "dark", "visibility": "team"})
    assert bad_vis.status_code == 422

    r1 = client.post(
        "/api/decisions",
        json={"key": "theme", "value": "light", "reason": "initial"},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["ok"] is True
    assert "result" in b1
    assert b1["decision"]["value"] == "light"
    assert b1["superseded_previous"] is False
    assert b1["previous_value"] is None

    r2 = client.post(
        "/api/decisions",
        json={"key": "theme", "value": "dark", "reason": "readability"},
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["ok"] is True
    assert b2["superseded_previous"] is True
    assert b2["previous_value"] == "light"


def test_ledger_pin_and_retire_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())
    monkeypatch.setattr("routers.decisions.team_sync.load_config", lambda: None)

    # Key containing slash must work via JSON body
    client.post(
        "/api/decisions",
        json={"key": "API/Auth", "value": "JWT", "reason": "stateless"},
    )

    pin_resp = client.post("/api/decisions/pin", json={"key": "API/Auth", "pinned": True})
    assert pin_resp.status_code == 200
    assert pin_resp.json()["ok"] is True
    assert pin_resp.json()["active"][0]["pinned"] is True

    ledger_resp = client.get("/api/decisions/ledger")
    assert ledger_resp.status_code == 200
    ledger = ledger_resp.json()
    assert ledger["active_count"] == 1
    assert ledger["superseded_count"] == 1
    assert ledger["retired_count"] == 0
    assert ledger["history_count"] == 1
    assert ledger["mirror_path"]

    retire_resp = client.post("/api/decisions/retire", json={"key": "API/Auth"})
    assert retire_resp.status_code == 200
    retire_body = retire_resp.json()
    assert retire_body["ok"] is True
    assert retire_body["retired_key"] == "api-auth"
    assert retire_body["active_count"] == 0
    assert retire_body["history_count"] == 3


def test_shared_to_private_update_and_pin_trigger_outbound_sync(tmp_path, monkeypatch):
    import asyncio
    from models.team_schemas import TeamConfig

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())

    cfg = TeamConfig(
        team_repo=str(tmp_path / "team_repo"),
        member_id="alice@example.com",
        display_name="Alice",
        category_defaults={"decisions": "shared", "knowledge": "private"},
        auto_sync=True,
    )
    monkeypatch.setattr("routers.decisions.team_sync.load_config", lambda: cfg)

    synced: list[tuple] = []

    def fake_sync(c, r=None):
        synced.append((c.member_id, r))
        return {"pushed": 1}

    # Deterministically execute scheduled syncs inline instead of racing background tasks
    async def immediate_to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def run_coro_sync(coro):
        loop = asyncio.get_event_loop()
        return loop.create_task(coro)

    monkeypatch.setattr("routers.decisions.team_sync.sync_outbound", fake_sync)
    monkeypatch.setattr("routers.decisions.asyncio.to_thread", immediate_to_thread)
    monkeypatch.setattr("routers.decisions.asyncio.ensure_future", run_coro_sync)

    r1 = client.post("/api/decisions", json={"key": "secret-topic", "value": "public-v1", "visibility": "shared"})
    assert r1.status_code == 200
    assert len(synced) == 1
    assert synced[-1][1] == repo.resolve()

    # Pinning a shared decision triggers outbound sync
    r_pin = client.post("/api/decisions/pin", json={"key": "secret-topic", "pinned": True})
    assert r_pin.status_code == 200
    assert len(synced) == 2

    # Changing from shared -> private must STILL sync outbound to remove old shared entry
    r2 = client.post("/api/decisions", json={"key": "secret-topic", "value": "now-private", "visibility": "private"})
    assert r2.status_code == 200
    assert len(synced) == 3

    # Retiring a reserved internal prefix returns 422
    bad_retire = client.post("/api/decisions/retire", json={"key": "pattern:tier:1"})
    assert bad_retire.status_code == 422


def test_undo_and_conflict_409_guards(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    repo_a.mkdir()
    repo_b.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo_a.resolve())
    monkeypatch.setattr("routers.decisions.team_sync.load_config", lambda: None)

    r1 = client.post("/api/decisions", json={"key": "DB", "value": "Postgres", "reason": "v1"})
    assert r1.status_code == 200
    d1 = r1.json()["decision"]

    # Wrong expected_repo_root -> HTTP 409
    r_wrong_repo = client.post(
        "/api/decisions",
        json={"key": "DB", "value": "SQLite", "expected_repo_root": str(repo_b.resolve())},
    )
    assert r_wrong_repo.status_code == 409

    # Wrong expected_current_id -> HTTP 409
    r_wrong_id = client.post(
        "/api/decisions",
        json={"key": "DB", "value": "SQLite", "expected_current_id": "stale-id"},
    )
    assert r_wrong_id.status_code == 409

    # Valid supersede with expected_current_id + expected_repo_root
    r2 = client.post(
        "/api/decisions",
        json={
            "key": "DB",
            "value": "SQLite",
            "expected_current_id": d1["id"],
            "expected_repo_root": str(repo_a.resolve()),
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    d2 = b2["decision"]
    assert b2["previous_entry"]["value"] == "Postgres"

    # Undo with stale id -> 409
    u_stale = client.post(
        "/api/decisions/undo",
        json={"key": "DB", "expected_current_id": d1["id"], "previous_entry": b2["previous_entry"]},
    )
    assert u_stale.status_code == 409

    # Valid undo -> restores Postgres
    u_ok = client.post(
        "/api/decisions/undo",
        json={
            "key": "DB",
            "expected_current_id": d2["id"],
            "previous_entry": b2["previous_entry"],
            "expected_repo_root": str(repo_a.resolve()),
        },
    )
    assert u_ok.status_code == 200
    assert u_ok.json()["restored"] is True
    assert client.get("/api/decisions").json()["decisions"][0]["value"] == "Postgres"
