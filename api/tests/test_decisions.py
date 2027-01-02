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


def test_cli_links_endpoints_lifecycle_symlink_and_portability_guards(tmp_path, monkeypatch):
    youros_dir = tmp_path / "youros"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    repo = tmp_path / "repo_a"
    other_repo = tmp_path / "repo_b"
    repo.mkdir()
    other_repo.mkdir()
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())

    # 1. GET /api/decisions/cli-links on non-ostk repo reports fallback display path + portability warning
    r_get = client.get("/api/decisions/cli-links")
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["is_portable"] is False
    assert body["display_mirror_path"].startswith("~/.youros/decisions/")
    assert body["portability_warning"]
    assert [p["filename"] for p in body["providers"]] == ["CLAUDE.md", "AGENTS.md", "GEMINI.md"]
    assert all(p["linked"] is False and p["managed_linked"] is False for p in body["providers"])

    # 2. Invalid target rejected with 422
    r_bad_target = client.post(
        "/api/decisions/cli-links",
        json={"target": "README.md", "action": "link"},
    )
    assert r_bad_target.status_code == 422

    # 3. Wrong expected_repo_root rejected with 409
    r_wrong_repo = client.post(
        "/api/decisions/cli-links",
        json={"target": "CLAUDE.md", "action": "link", "expected_repo_root": str(other_repo.resolve())},
    )
    assert r_wrong_repo.status_code == 409

    # 4. Link CLAUDE.md succeeds and writes portable instructions (never leaking home path or slug)
    r_link = client.post(
        "/api/decisions/cli-links",
        json={"target": "CLAUDE.md", "action": "link", "expected_repo_root": str(repo.resolve())},
    )
    assert r_link.status_code == 200
    link_body = r_link.json()
    assert link_body["ok"] is True
    assert link_body["already_linked"] is False
    claude_content = (repo / "CLAUDE.md").read_text(encoding="utf-8")
    assert ".ostk/DECISIONS.md when present" in claude_content
    assert str(tmp_path) not in claude_content
    assert str(youros_dir) not in claude_content

    # 5. Linking again is an idempotent no-op
    r_link_again = client.post(
        "/api/decisions/cli-links",
        json={"target": "CLAUDE.md", "action": "link"},
    )
    assert r_link_again.status_code == 200
    assert r_link_again.json()["already_linked"] is True

    # 6. Unlink removes managed block
    r_unlink = client.post(
        "/api/decisions/cli-links",
        json={"target": "CLAUDE.md", "action": "unlink"},
    )
    assert r_unlink.status_code == 200
    assert r_unlink.json()["removed"] is True
    claude_provider = next(p for p in r_unlink.json()["providers"] if p["filename"] == "CLAUDE.md")
    assert claude_provider["linked"] is False
    assert claude_provider["managed_linked"] is False

    # 7. Symlink escape outside repo returns HTTP 400
    outside = tmp_path / "outside.md"
    outside.write_text("secret\n", encoding="utf-8")
    (repo / "GEMINI.md").symlink_to(outside)
    r_escape = client.post(
        "/api/decisions/cli-links",
        json={"target": "GEMINI.md", "action": "link"},
    )
    assert r_escape.status_code == 400
    assert outside.read_text(encoding="utf-8") == "secret\n"
