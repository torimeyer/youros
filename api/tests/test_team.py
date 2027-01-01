"""Tests for team mode backend: federated sync, visibility model, search/feed."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.enterprise
from fastapi.testclient import TestClient

import main

client = TestClient(main.app)


# ---------------------------------------------------------------------------
# test_configure_and_load
# ---------------------------------------------------------------------------

def test_configure_and_load(tmp_path, monkeypatch):
    config_path = tmp_path / "team.json"
    monkeypatch.setattr("services.team_sync.TEAM_CONFIG_PATH", config_path)
    monkeypatch.setattr("services.team_sync.TEAM_CACHE_PATH", tmp_path / "team_cache.json")

    payload = {
        "team_repo": str(tmp_path / "repo"),
        "member_id": "alice@example.com",
        "display_name": "Alice",
        "category_defaults": {"decisions": "shared", "knowledge": "private"},
        "auto_sync": False,
    }
    resp = client.post("/api/team/configure", json=payload)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    assert config_path.exists()
    saved = json.loads(config_path.read_text())
    assert saved["member_id"] == "alice@example.com"
    assert saved["display_name"] == "Alice"

    resp2 = client.get("/api/team")
    assert resp2.status_code == 200
    body = resp2.json()
    assert body["configured"] is True
    assert body["config"]["member_id"] == "alice@example.com"


# ---------------------------------------------------------------------------
# test_sync_outbound_respects_visibility_and_project_namespacing
# ---------------------------------------------------------------------------

def test_sync_outbound_respects_visibility(tmp_path, monkeypatch):
    from models.team_schemas import TeamConfig
    from services import decisions_store, team_sync

    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))

    team_repo = tmp_path / "team_repo"
    team_repo.mkdir(exist_ok=True)

    project_a = tmp_path / "project_a"
    project_b = tmp_path / "project_b"
    (project_a / ".ostk").mkdir(parents=True)
    (project_b / ".ostk").mkdir(parents=True)

    cfg = TeamConfig(
        team_repo=str(team_repo),
        member_id="alice@example.com",
        display_name="Alice",
        category_defaults={"decisions": "shared", "knowledge": "private"},
        auto_sync=False,
    )

    from datetime import datetime, timedelta, timezone

    decisions_store.record_decision(
        "theme",
        "dark",
        "readability",
        visibility="shared",
        session_id="sess-local-123",
        repo_root=project_a,
    )
    decisions_store.record_decision("secret", "yes", "private stuff", visibility="private", repo_root=project_a)
    # Simulate a terminal `ostk decide` update on the private topic (no visibility field):
    # read-time inheritance must keep it private and never leak it on sync_outbound!
    newer_ts = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    with open(project_a / ".ostk" / "decisions.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"key": "secret", "value": "still-secret", "ts": newer_ts}) + "\n")

    decisions_store.record_decision("runtime", "python313", "fast", visibility="shared", repo_root=project_b)

    monkeypatch.setattr(team_sync, "_local_knowledge", lambda: [])
    monkeypatch.setattr(team_sync, "_local_needles", lambda: [])

    with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 1
        res_a = team_sync.sync_outbound(cfg, repo_root=project_a)
        res_b = team_sync.sync_outbound(cfg, repo_root=project_b)

    assert res_a["pushed"] == 1
    assert res_b["pushed"] == 1

    out_a = team_repo / "alice@example.com" / f"decisions-{decisions_store.repo_slug(project_a)}.jsonl"
    out_b = team_repo / "alice@example.com" / f"decisions-{decisions_store.repo_slug(project_b)}.jsonl"
    assert out_a.exists()
    assert out_b.exists()

    lines_a = [json.loads(l) for l in out_a.read_text().splitlines() if l.strip()]
    assert len(lines_a) == 1
    assert lines_a[0]["key"] == "theme"
    assert lines_a[0]["visibility"] == "shared"
    assert "repo_root" not in lines_a[0]
    assert "session_id" not in lines_a[0]
    assert lines_a[0]["repo_slug"] == decisions_store.repo_slug(project_a)

    lines_b = [json.loads(l) for l in out_b.read_text().splitlines() if l.strip()]
    assert len(lines_b) == 1
    assert lines_b[0]["key"] == "runtime"


# ---------------------------------------------------------------------------
# test_sync_inbound_discovers_all_decision_files_and_filters_retired
# ---------------------------------------------------------------------------

def test_sync_inbound_discovers_all_decision_files_and_filters_retired(tmp_path, monkeypatch):
    from models.team_schemas import TeamConfig
    from services import decisions_store, team_sync

    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    monkeypatch.setattr(team_sync, "TEAM_CACHE_PATH", tmp_path / "team_cache.json")

    team_repo = tmp_path / "team_repo"
    alice_dir = team_repo / "alice@example.com"
    alice_dir.mkdir(parents=True)

    # Legacy decisions.jsonl + per-project decisions-<slug>.jsonl
    # Retiring `legacy-retired` in decisions-<slug>.jsonl must suppress it from legacy decisions.jsonl!
    (alice_dir / "decisions.jsonl").write_text(
        "\n".join([
            json.dumps({"key": "legacy-db", "value": "sqlite", "ts": "2026-01-01T00:00:00Z"}),
            json.dumps({"key": "legacy-retired", "value": "mysql", "ts": "2026-01-01T00:00:00Z"}),
        ]) + "\n",
        encoding="utf-8",
    )
    proj_slug = "proj-12345678"
    (alice_dir / f"decisions-{proj_slug}.jsonl").write_text(
        "\n".join([
            json.dumps({"key": "framework", "value": "flask", "ts": "2026-01-01T00:00:00Z"}),
            json.dumps({"key": "framework", "value": "fastapi", "ts": "2026-01-02T00:00:00Z"}),
            json.dumps({"key": "old-cache", "value": "memcached", "ts": "2026-01-01T00:00:00Z"}),
            json.dumps({"key": "old-cache", "value": "", "status": "retired", "ts": "2026-01-03T00:00:00Z"}),
            json.dumps({"key": "legacy-retired", "value": "", "status": "retired", "ts": "2026-01-04T00:00:00Z"}),
        ]) + "\n",
        encoding="utf-8",
    )

    bob_cfg = TeamConfig(
        team_repo=str(team_repo),
        member_id="bob@example.com",
        display_name="Bob",
        auto_sync=False,
    )

    with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        team_sync.sync_inbound(bob_cfg)

    search_fw = team_sync.search_team("fastapi", "decisions", bob_cfg)
    assert len(search_fw) == 1
    assert team_sync.search_team("flask", "decisions", bob_cfg) == []
    assert team_sync.search_team("memcached", "decisions", bob_cfg) == []
    assert team_sync.search_team("mysql", "decisions", bob_cfg) == []
    assert len(team_sync.search_team("sqlite", "decisions", bob_cfg)) == 1

    feed = team_sync.get_feed(bob_cfg)
    feed_keys = {r["item"]["key"] for r in feed}
    assert "framework" in feed_keys
    assert "legacy-db" in feed_keys
    assert "old-cache" not in feed_keys

    ctx = team_sync.get_context_for_task("choose fastapi framework or memcached cache", bob_cfg)
    assert any(r["item"]["value"] == "fastapi" for r in ctx)
    assert all(r["item"].get("status") != "retired" for r in ctx)


# ---------------------------------------------------------------------------
# test_search_team
# ---------------------------------------------------------------------------

def test_search_team(tmp_path, monkeypatch):
    from services import team_sync

    cache = {
        "bob@example.com": {
            "display_name": "Bob",
            "decisions": [
                {"key": "framework", "value": "fastapi", "reason": "async support", "ts": "2026-01-10T00:00:00Z"},
                {"key": "retired-item", "value": "fastapi-old", "status": "retired", "ts": "2026-01-11T00:00:00Z"},
            ],
            "knowledge": [],
            "needles": [],
        },
        "carol@example.com": {
            "display_name": "Carol",
            "decisions": [
                {"key": "database", "value": "postgres", "reason": "reliable", "ts": "2026-01-05T00:00:00Z"},
            ],
            "knowledge": [],
            "needles": [],
        },
    }

    cache_path = tmp_path / "team_cache.json"
    cache_path.write_text(json.dumps(cache))
    monkeypatch.setattr("services.team_sync.TEAM_CACHE_PATH", cache_path)
    monkeypatch.setattr("services.team_sync.TEAM_CONFIG_PATH", tmp_path / "team.json")

    config_path = tmp_path / "team.json"
    config_path.write_text(json.dumps({
        "team_repo": str(tmp_path / "repo"),
        "member_id": "alice@example.com",
        "display_name": "Alice",
        "auto_sync": False,
    }))

    resp = client.get("/api/team/search?q=fastapi")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert body["results"][0]["item"]["value"] == "fastapi"
    assert all(r["item"]["value"] != "postgres" for r in body["results"])
    assert all(r["item"].get("status") != "retired" for r in body["results"])


# ---------------------------------------------------------------------------
# test_decision_visibility_persisted
# ---------------------------------------------------------------------------

def test_decision_visibility_persisted(tmp_path, monkeypatch):
    from services import decisions_store

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros"))
    repo = tmp_path / "repo"
    (repo / ".ostk").mkdir(parents=True)
    monkeypatch.setattr("services.decisions_store.resolve_repo_root", lambda repo_root=None: repo.resolve())
    monkeypatch.setattr("routers.decisions.team_sync.load_config", lambda: None)

    resp = client.post(
        "/api/decisions",
        json={"key": "auth", "value": "jwt", "reason": "stateless", "visibility": "private"},
    )
    assert resp.status_code == 200

    decisions_jsonl = repo / ".ostk" / "decisions.jsonl"
    assert decisions_jsonl.exists()
    entry = json.loads(decisions_jsonl.read_text().strip())
    assert entry["visibility"] == "private"


def test_cross_project_isolation_and_legacy_cleanup_on_shared_to_private(tmp_path, monkeypatch):
    from models.team_schemas import TeamConfig
    from services import decisions_store, team_sync

    youros_dir = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    monkeypatch.setattr(team_sync, "TEAM_CACHE_PATH", tmp_path / "team_cache.json")

    team_repo = tmp_path / "team_repo"
    alice_dir = team_repo / "alice@example.com"
    alice_dir.mkdir(parents=True)

    # 1. Cross-project inbound isolation: Project A has DB=Postgres, Project B retires DB.
    # Project A's DB=Postgres must stay active with its repo_slug!
    (alice_dir / "decisions-projA-11111111.jsonl").write_text(
        json.dumps({"key": "DB", "value": "Postgres", "ts": "2026-01-01T00:00:00Z"}) + "\n",
        encoding="utf-8",
    )
    (alice_dir / "decisions-projB-22222222.jsonl").write_text(
        "\n".join([
            json.dumps({"key": "DB", "value": "SQLite", "ts": "2026-01-01T00:00:00Z"}),
            json.dumps({"key": "DB", "value": "", "status": "retired", "ts": "2026-01-05T00:00:00Z"}),
        ]) + "\n",
        encoding="utf-8",
    )

    bob_cfg = TeamConfig(
        team_repo=str(team_repo),
        member_id="bob@example.com",
        display_name="Bob",
        auto_sync=False,
    )
    with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        team_sync.sync_inbound(bob_cfg)

    db_hits = team_sync.search_team("Postgres", "decisions", bob_cfg)
    assert len(db_hits) == 1
    assert db_hits[0]["item"]["repo_slug"] == "projA-11111111"
    assert team_sync.search_team("SQLite", "decisions", bob_cfg) == []

    # 2. Shared -> private outbound sync deletes own legacy decisions.jsonl so it cannot reappear
    project_c = tmp_path / "project_c"
    project_c.mkdir()
    decisions_store.record_decision("secret-key", "public-v1", visibility="shared", repo_root=project_c)
    legacy_file = alice_dir / "decisions.jsonl"
    legacy_file.write_text(
        json.dumps({"key": "secret-key", "value": "public-v1", "ts": "2026-01-01T00:00:00Z"}) + "\n",
        encoding="utf-8",
    )

    decisions_store.record_decision("secret-key", "now-private", visibility="private", repo_root=project_c)
    alice_cfg = TeamConfig(
        team_repo=str(team_repo),
        member_id="alice@example.com",
        display_name="Alice",
        auto_sync=False,
    )
    monkeypatch.setattr(team_sync, "_local_knowledge", lambda: [])
    monkeypatch.setattr(team_sync, "_local_needles", lambda: [])
    with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 1
        team_sync.sync_outbound(alice_cfg, repo_root=project_c)

    assert not legacy_file.exists()

    with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        team_sync.sync_inbound(bob_cfg)
    assert team_sync.search_team("public-v1", "decisions", bob_cfg) == []
