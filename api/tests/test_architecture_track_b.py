"""TDD regression suite for Architecture Cleanup Stage 1 - Track B."""

from __future__ import annotations

import asyncio
import json
import os
import signal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from services import antigravity_provider as _agy_mod

_REAL_AGY_FIND_PROGRAM = _agy_mod.find_program


def _make_executable(path: Path, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho 1.0.0\n", encoding="utf-8")
    path.chmod(mode)
    return path


# ---------------------------------------------------------------------------
# 1. atomic_io.quarantine_corrupt_file & locked_json_load + notifications bus
# ---------------------------------------------------------------------------


def test_locked_json_load_quarantines_invalid_json_and_wrong_root_type(tmp_path):
    from services import atomic_io

    assert hasattr(atomic_io, "quarantine_corrupt_file")
    assert hasattr(atomic_io, "locked_json_load")

    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{unterminated", encoding="utf-8")

    val = atomic_io.locked_json_load(bad_json, dict)
    assert val == {}
    assert not bad_json.exists()
    quarantined = list(tmp_path.glob("broken.json.corrupt.*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "{unterminated"

    wrong_type = tmp_path / "wrong_root.json"
    wrong_type.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    val_list = atomic_io.locked_json_load(wrong_type, list)
    assert val_list == []
    assert not wrong_type.exists()
    assert len(list(tmp_path.glob("wrong_root.json.corrupt.*"))) == 1


def test_locked_json_load_never_quarantines_missing_or_transient_oserror(tmp_path, monkeypatch):
    from services import atomic_io

    missing = tmp_path / "missing.json"
    assert atomic_io.locked_json_load(missing, list) == []
    assert list(tmp_path.glob("*.corrupt.*")) == []

    protected = tmp_path / "protected.json"
    protected.write_text(json.dumps([{"id": "keep"}]), encoding="utf-8")

    orig_read_text = Path.read_text

    def _fail_read_text(self, *args, **kwargs):
        if self == protected:
            raise PermissionError("transient lock contention")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _fail_read_text)
    with pytest.raises(PermissionError):
        atomic_io.locked_json_load(protected, list)
    assert protected.exists()
    assert list(tmp_path.glob("*.corrupt.*")) == []


@pytest.mark.asyncio
async def test_notifications_mutations_publish_snapshots_and_quarantine_corrupt(tmp_path, monkeypatch):
    import services.notifications as notif_mod
    from services.notifications import NotificationsService
    from services.notifications_events import bus

    notif_file = tmp_path / "notifications.json"
    monkeypatch.setattr(notif_mod, "MYOS_DIR", tmp_path)
    monkeypatch.setattr(notif_mod, "NOTIFICATIONS_FILE", notif_file)

    # Corrupt file should be quarantined via locked_json_load
    notif_file.write_text("{corrupt", encoding="utf-8")
    svc = NotificationsService()
    assert svc.list_all() == []
    assert len(list(tmp_path.glob("notifications.json.corrupt.*"))) == 1

    async with bus.subscribe() as q:
        created = svc.add(type="info", title="Hello", body="World")
        ev_live = await asyncio.wait_for(q.get(), timeout=1.0)
        assert ev_live.type == "notification_added"
        assert ev_live.payload["notification"]["id"] == created.id
        ev_add = await asyncio.wait_for(q.get(), timeout=1.0)
        assert ev_add.type == "snapshot"
        assert isinstance(ev_add.payload["notifications"], list)
        assert len(ev_add.payload["notifications"]) == 1
        assert ev_add.payload["notifications"][0]["id"] == created.id
        assert ev_add.payload["notifications"][0]["read"] is False

        assert svc.mark_read(created.id) is True
        ev_read = await asyncio.wait_for(q.get(), timeout=1.0)
        assert ev_read.type == "snapshot"
        assert ev_read.payload["notifications"][0]["read"] is True

        second = svc.add(type="info", title="Two", body="Body")
        ev_second_live = await asyncio.wait_for(q.get(), timeout=1.0)
        assert ev_second_live.type == "notification_added"
        assert ev_second_live.payload["notification"]["id"] == second.id
        ev_second_snap = await asyncio.wait_for(q.get(), timeout=1.0)
        assert ev_second_snap.type == "snapshot"

        svc.mark_all_read()
        ev_all = await asyncio.wait_for(q.get(), timeout=1.0)
        assert ev_all.type == "snapshot"
        assert all(item["read"] is True for item in ev_all.payload["notifications"])

        assert svc.delete(second.id) is True
        ev_del = await asyncio.wait_for(q.get(), timeout=1.0)
        assert ev_del.type == "snapshot"
        assert [item["id"] for item in ev_del.payload["notifications"]] == [created.id]

    # Bus publish failure must never fail persistence
    with patch.object(bus, "publish", side_effect=RuntimeError("bus boom")):
        third = svc.add(type="info", title="Survives", body="Disk safe")
        assert any(n.id == third.id for n in svc.list_all())


# ---------------------------------------------------------------------------
# 2. cli_paths.resolve_cli_binary binary discovery consolidation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_providers_and_usage_route_through_resolve_cli_binary(tmp_path, monkeypatch):
    from routers import usage as usage_router
    from services import (
        antigravity_provider,
        claude_code_provider,
        codex_provider,
        gemini_cli_provider,
    )

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bundled = tmp_path / "bundled_bin"
    claude_bin = _make_executable(bundled / "claude")
    codex_bin = _make_executable(bundled / "codex")
    gemini_bin = _make_executable(bundled / "gemini")
    agy_bin = _make_executable(bundled / "agy")
    ostk_bin = _make_executable(bundled / "ostk")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bundled))
    for var in (
        "CLAUDE_CLI_PATH",
        "CODEX_CLI_PATH",
        "GEMINI_CLI_PATH",
        "ANTIGRAVITY_CLI_PATH",
        "MYOS_OSTK_BIN",
    ):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setattr(antigravity_provider, "find_program", _REAL_AGY_FIND_PROGRAM)

    assert claude_code_provider._find_claude_binary() == str(claude_bin)
    assert codex_provider.find_program() == str(codex_bin)
    assert gemini_cli_provider._find_gemini_binary() == str(gemini_bin)
    assert antigravity_provider.find_program() == str(agy_bin)

    # World-writable env override must be rejected via is_safe_executable
    unsafe_codex = _make_executable(tmp_path / "unsafe" / "codex", mode=0o777)
    monkeypatch.setenv("CODEX_CLI_PATH", str(unsafe_codex))
    assert codex_provider.find_program() == str(codex_bin)

    # usage._local_provider_states finds gemini via resolve_cli_binary even off PATH
    agy_bin.unlink()
    monkeypatch.setattr(antigravity_provider, "_status", "")
    states = usage_router._local_provider_states()
    assert states["gemini"]["connection_state"] == "ready"

    # usage._session_tokens resolves ostk via resolve_cli_binary
    usage_router.reset_session_tokens_cache()
    seen_argv: list[tuple] = []

    async def _fake_exec(*argv, **kwargs):
        seen_argv.append(argv)
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b'{"api_calls": 3}', b""))
        return proc

    with patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
        tok = await usage_router._session_tokens()

    assert tok == {"api_calls": 3}
    assert seen_argv and seen_argv[0][0] == str(ostk_bin)


# ---------------------------------------------------------------------------
# 3. oauth_state consolidation, TTL + max_entries=64, error encoding, gmail_reply
# ---------------------------------------------------------------------------


def test_oauth_state_consolidation_and_bounded_eviction(monkeypatch):
    from routers import atlassian, auth, drive, github
    from services import oauth_state

    assert hasattr(oauth_state, "frontend_url")
    assert hasattr(oauth_state, "validate_return_to")
    assert hasattr(oauth_state, "prune_oauth_states")
    assert hasattr(oauth_state, "record_oauth_state")

    monkeypatch.setenv("FRONTEND_URL", "https://custom.youros.test:9443/")
    fake_req = MagicMock()
    fake_req.base_url = "http://localhost:8000/"

    for fn in (
        oauth_state.frontend_url,
        drive._frontend_url,
        github._frontend_url,
        atlassian._frontend_url,
        auth._frontend_url,
    ):
        assert fn(fake_req) == "https://custom.youros.test:9443"

    assert (
        oauth_state.validate_return_to(
            "/settings?tab=auth", "https://custom.youros.test:9443/", fake_req
        )
        == "https://custom.youros.test:9443/settings?tab=auth"
    )
    assert (
        oauth_state.validate_return_to(
            "https://evil.example/phish", "https://custom.youros.test:9443/", fake_req
        )
        == "https://custom.youros.test:9443/"
    )

    store: dict = {}
    base_now = 1_000_000.0
    # Add an expired entry and 70 live entries; max_entries=64 must evict expired + oldest 6
    oauth_state.record_oauth_state(
        store, "expired-tok", {"return_to": "/a"}, now=base_now - 2000.0, ttl_seconds=900.0
    )
    for i in range(70):
        oauth_state.record_oauth_state(
            store,
            f"tok-{i:03d}",
            {"return_to": f"/{i}"},
            now=base_now + i,
            ttl_seconds=900.0,
            max_entries=64,
        )

    assert "expired-tok" not in store
    assert len(store) == 64
    for evicted_idx in range(6):
        assert f"tok-{evicted_idx:03d}" not in store
    for kept_idx in range(6, 70):
        assert f"tok-{kept_idx:03d}" in store


@pytest.mark.enterprise
@pytest.mark.asyncio
async def test_oauth_callbacks_url_encode_error_query_values(client):
    raw_err = "access denied&injected=1"
    for path in (
        "/api/atlassian/callback",
        "/api/auth/google/callback",
        "/api/auth/slack/callback",
    ):
        resp = await client.get(
            path,
            params={"error": raw_err},
            follow_redirects=False,
        )
        assert resp.status_code in (302, 307)
        loc = resp.headers["location"]
        assert "&injected=1" not in loc, f"Unencoded query injection in {path}: {loc}"
        assert "access%20denied%26injected%3D1" in loc


@pytest.mark.asyncio
async def test_gmail_send_capability_passes_request_without_type_error(client, tmp_path):
    from routers import gmail_reply as gmail_reply_router

    creds = tmp_path / "google_credentials.json"
    creds.write_text("{}", encoding="utf-8")
    expected_url = "https://accounts.google.com/o/oauth2/v2/auth?client_id=real&scope=gmail.send"

    with (
        patch("services.gmail_reply.has_send_scope", return_value=False),
        patch.object(gmail_reply_router, "CREDENTIALS_PATH", creds),
        patch("routers.drive.can_start_oauth", return_value=True),
        patch("routers.drive.get_auth_url", return_value=expected_url),
    ):
        resp = await client.get("/api/gmail/send_capability")

    assert resp.status_code == 200
    assert resp.json() == {"has_send_scope": False, "reauth_url": expected_url}


# ---------------------------------------------------------------------------
# 4. TERMINAL_AGENT_STATUSES & ghost_reaper._sweep_wallclock_exceeded
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_terminal_statuses_shared_and_wallclock_reaper_skips_completed_or_repidded(tmp_path):
    from datetime import datetime, timedelta, timezone
    from models.schemas import TERMINAL_AGENT_STATUSES
    from routers import agents as agents_router
    from routers import since_you_last_looked as syll_router
    from services import ghost_reaper

    assert "completed_timeout" in agents_router._LOCK_SWEEP_TERMINAL_STATUSES
    assert "timeout" in agents_router._LOCK_SWEEP_TERMINAL_STATUSES
    assert syll_router._TERMINAL_STATUSES == TERMINAL_AGENT_STATUSES
    assert getattr(ghost_reaper, "TERMINAL_AGENT_STATUSES", None) == TERMINAL_AGENT_STATUSES

    now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
    old_spawn = (now - timedelta(hours=8)).isoformat()

    agents_router.agent_metadata.clear()
    agents_router.agent_metadata.update(
        {
            "finished-during-grace": {
                "source": "claude-code",
                "status": "running",
                "pid": 41001,
                "spawned_at": old_spawn,
            },
            "respawned-during-grace": {
                "source": "claude-code",
                "status": "running",
                "pid": 41002,
                "spawned_at": old_spawn,
            },
            "deleted-during-grace": {
                "source": "claude-code",
                "status": "running",
                "pid": 41003,
                "spawned_at": old_spawn,
            },
            "still-stuck": {
                "source": "claude-code",
                "status": "running",
                "pid": 41004,
                "spawned_at": old_spawn,
            },
        }
    )

    signals_sent: list[tuple[int, int]] = []

    def _fake_kill(pid: int, sig: int):
        signals_sent.append((pid, sig))

    async def _grace_sleep(_seconds: float):
        agents_router.agent_metadata["finished-during-grace"]["status"] = "completed"
        agents_router.agent_metadata["respawned-during-grace"]["pid"] = 99999
        del agents_router.agent_metadata["deleted-during-grace"]

    with (
        patch("services.process_control.os.kill", side_effect=_fake_kill),
        patch("services.ghost_reaper.asyncio.sleep", side_effect=_grace_sleep),
        patch("routers.agents._save_agent_state"),
    ):
        killed_count = await ghost_reaper._sweep_wallclock_exceeded(tmp_path, _now=now)

    assert killed_count == 1
    assert agents_router.agent_metadata["finished-during-grace"]["status"] == "completed"
    assert agents_router.agent_metadata["respawned-during-grace"]["status"] == "running"
    assert "deleted-during-grace" not in agents_router.agent_metadata
    assert agents_router.agent_metadata["still-stuck"]["status"] == "killed"

    sigkills = [pid for pid, sig in signals_sent if sig == signal.SIGKILL]
    assert sigkills == [41004]


# ---------------------------------------------------------------------------
# 5. main.py, ostk.py, settings.py, dashboard.py, usage.py, chat.py, specs.py,
#    spec_critique.py, chat_providers.py
# ---------------------------------------------------------------------------


def test_strict_internal_loopback_ip_parsing_and_prod_fail_closed(monkeypatch):
    import main as main_mod

    assert main_mod._is_strict_internal_loopback("127.0.0.1") is True
    assert main_mod._is_strict_internal_loopback("::1") is True
    assert main_mod._is_strict_internal_loopback("::ffff:127.0.0.1") is True
    assert main_mod._is_strict_internal_loopback("127.0.0.1", "127.0.0.1, ::1, ::ffff:127.0.0.1") is True

    # Reject spoofed IPv4-mapped prefix, empty hops, and public IPs
    assert main_mod._is_strict_internal_loopback("::ffff:127.0.0.1.evil.com") is False
    assert main_mod._is_strict_internal_loopback("127.0.0.1", "127.0.0.1, ") is False
    assert main_mod._is_strict_internal_loopback("127.0.0.1", "203.0.113.10, 127.0.0.1") is False

    # Outside pytest, None/empty/testclient must fail closed
    monkeypatch.setattr(main_mod, "_running_under_pytest", lambda: False)
    assert main_mod._is_strict_internal_loopback(None) is False
    assert main_mod._is_strict_internal_loopback("") is False
    assert main_mod._is_strict_internal_loopback("testclient") is False

    # Under pytest, None/empty/testclient are allowed for ASGI test harnesses
    monkeypatch.setattr(main_mod, "_running_under_pytest", lambda: True)
    assert main_mod._is_strict_internal_loopback(None) is True
    assert main_mod._is_strict_internal_loopback("") is True
    assert main_mod._is_strict_internal_loopback("testclient") is True


@pytest.mark.asyncio
async def test_backfill_stuck_in_progress_tasks_last_occurrence_wins(tmp_path):
    import main as main_mod
    from services import ostk as ostk_mod

    needles_dir = tmp_path / ".ostk" / "needles"
    needles_dir.mkdir(parents=True, exist_ok=True)
    issues_path = needles_dir / "issues.jsonl"
    issues_path.write_text(
        "\n".join(
            [
                json.dumps({"id": "101", "status": "in_progress", "title": "Later closed"}),
                "{corrupt json line",
                "[1, 2, 3]",
                json.dumps({"id": "101", "status": "closed", "title": "Later closed"}),
                json.dumps({"id": "102", "status": "in_progress", "title": "Later open"}),
                json.dumps({"id": "102", "status": "open", "title": "Later open"}),
                json.dumps({"id": "103", "status": "in_progress", "title": "Truly stuck"}),
                json.dumps({"id": "104", "status": "in_progress", "title": "Has live agent"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    updated_calls: list[tuple[str, str]] = []

    class _FakeOstkService:
        def __init__(self):
            self.cwd = str(tmp_path)

        async def update_task_status(self, task_id: str, status: str):
            updated_calls.append((task_id, status))

    spawned_tasks: list[asyncio.Task] = []

    def _capture_keep(task: asyncio.Task):
        spawned_tasks.append(task)
        return task

    with (
        patch.object(ostk_mod, "OstkService", _FakeOstkService),
        patch("routers.agents.get_running_task_ids", return_value={"104"}),
        patch("asyncio.sleep", new=AsyncMock()),
        patch.object(main_mod, "_keep", side_effect=_capture_keep),
    ):
        await main_mod.backfill_stuck_in_progress_tasks()
        assert spawned_tasks
        await asyncio.gather(*spawned_tasks)

    assert updated_calls == [("103", "open")]


def test_probes_router_unmounted():
    import main as main_mod

    route_paths = [getattr(r, "path", "") for r in main_mod.app.router.routes]
    assert not any(p.startswith("/api/probes") for p in route_paths)


@pytest.mark.asyncio
async def test_ostk_verbs_youros_home_storage_and_idempotent_legacy_merge(
    client, tmp_path, monkeypatch
):
    import config
    import routers.ostk as ostk_router

    repo_root = Path(__file__).resolve().parents[2]
    assert not ostk_router._VERBS_FILE.resolve().is_relative_to(repo_root)

    fake_youros_home = tmp_path / "youros_home"
    fake_youros_home.mkdir()
    fake_repo = tmp_path / "repo"
    (fake_repo / "config").mkdir(parents=True)

    legacy_file = fake_repo / "config" / "custom_verbs.jsonl"
    legacy_content = (
        "\n".join(
            [
                json.dumps({"name": "legacy_only", "description": "from legacy"}),
                "{corrupt-legacy-line",
                json.dumps({"name": "shared_verb", "description": "old legacy desc"}),
            ]
        )
        + "\n"
    )
    legacy_file.write_text(legacy_content, encoding="utf-8")

    home_verbs_file = fake_youros_home / "custom_verbs.jsonl"
    home_verbs_file.write_text(
        "\n".join(
            [
                "{corrupt-home-line",
                json.dumps({"name": "shared_verb", "description": "home wins desc"}),
                json.dumps({"name": "home_only", "description": "from home"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("YOUROS_HOME", str(fake_youros_home))
    monkeypatch.setattr(config, "PROJECT_ROOT", fake_repo)
    if hasattr(ostk_router, "_migrated_verb_pairs"):
        ostk_router._migrated_verb_pairs.clear()

    resp1 = await client.get("/api/ostk/language/verbs")
    assert resp1.status_code == 200
    verbs1 = resp1.json()["verbs"]
    by_name = {v["name"]: v["description"] for v in verbs1}
    assert by_name == {
        "legacy_only": "from legacy",
        "shared_verb": "home wins desc",
        "home_only": "from home",
    }
    # Legacy file must remain completely untouched
    assert legacy_file.read_text(encoding="utf-8") == legacy_content

    # Simulate restart / second merge pass: must remain idempotent without duplicates
    if hasattr(ostk_router, "_migrated_verb_pairs"):
        ostk_router._migrated_verb_pairs.clear()
    resp2 = await client.get("/api/ostk/language/verbs")
    assert resp2.status_code == 200
    assert resp2.json()["verbs"] == verbs1


@pytest.mark.asyncio
async def test_settings_wipe_confirm_root_guard_and_symlink_safety(
    client, tmp_path, monkeypatch
):
    import config

    safe_data = tmp_path / "youros_data"
    safe_data.mkdir()
    (safe_data / "settings.json").write_text('{"os_name": "yourOS"}', encoding="utf-8")
    (safe_data / "cache_dir").mkdir()
    (safe_data / "cache_dir" / "a.txt").write_text("temp", encoding="utf-8")
    (safe_data / "notes.json").write_text("{}", encoding="utf-8")

    external_dir = tmp_path / "external_precious"
    external_dir.mkdir()
    precious_file = external_dir / "keep_me.txt"
    precious_file.write_text("do not delete", encoding="utf-8")
    (safe_data / "linked_dir").symlink_to(external_dir, target_is_directory=True)

    monkeypatch.setenv("YOUROS_HOME", str(safe_data))

    # 1. Missing confirm -> 400
    resp_no_confirm = await client.delete("/api/settings/data")
    assert resp_no_confirm.status_code == 400
    assert (safe_data / "notes.json").exists()

    # 2. Unsafe root (PROJECT_ROOT or HOME) -> 400
    monkeypatch.setenv("YOUROS_HOME", str(config.PROJECT_ROOT))
    resp_bad_root = await client.delete("/api/settings/data?confirm=true")
    assert resp_bad_root.status_code == 400

    # 3. Confirmed wipe unlinks directory symlink without traversing external_dir
    monkeypatch.setenv("YOUROS_HOME", str(safe_data))
    resp_ok = await client.delete("/api/settings/data?confirm=true")
    assert resp_ok.status_code == 200
    assert resp_ok.json() == {"ok": True}
    assert (safe_data / "settings.json").exists()
    assert not (safe_data / "notes.json").exists()
    assert not (safe_data / "cache_dir").exists()
    assert not (safe_data / "linked_dir").exists()
    assert precious_file.exists()
    assert precious_file.read_text(encoding="utf-8") == "do not delete"

    # 4. X-YourOS-Confirm: 1 header also works
    (safe_data / "again.json").write_text("{}", encoding="utf-8")
    resp_hdr = await client.delete("/api/settings/data", headers={"X-YourOS-Confirm": "1"})
    assert resp_hdr.status_code == 200
    assert not (safe_data / "again.json").exists()


@pytest.mark.asyncio
@patch("services.native_approval.platform", new="darwin")
@patch("services.native_approval._active_console", new=lambda: True)
@patch("services.native_approval._authenticate", new=lambda reason: True)
async def test_settings_chat_backend_status_force_and_secret_clearing(
    client, tmp_path, monkeypatch
):
    from services import antigravity_provider, claude_code_provider, gemini_cli_provider

    seen_claude_force: list[bool] = []

    async def _fake_claude(*, force: bool = False):
        seen_claude_force.append(force)
        return True

    monkeypatch.setattr(claude_code_provider, "is_claude_code_available", _fake_claude)
    monkeypatch.setattr(gemini_cli_provider, "is_gemini_cli_available", AsyncMock(return_value=False))
    monkeypatch.setattr(antigravity_provider, "status", AsyncMock(return_value="ready"))

    r1 = await client.get("/api/settings/chat-backend-status")
    assert r1.status_code == 200
    r2 = await client.get("/api/settings/chat-backend-status?force=true")
    assert r2.status_code == 200
    assert seen_claude_force == [False, True]

    # Top-level secret masks and empty strings preserve the stored secret,
    # while explicit None (null) or "__CLEAR__" clears the top-level secret.
    sf = tmp_path / "settings_secret_test.json"
    sf.write_text(json.dumps({"anthropic_api_key": "sk-ant-real-secret-9999"}), encoding="utf-8")
    with patch("services.settings_store.SETTINGS_PATH", sf):
        for untouched in ("", "***", "****9999", "\u2022\u2022\u2022\u2022"):
            rp = await client.patch("/api/settings", json={"anthropic_api_key": untouched})
            assert rp.status_code == 200
            assert json.loads(sf.read_text(encoding="utf-8"))["anthropic_api_key"] == "sk-ant-real-secret-9999"

        rc = await client.patch("/api/settings", json={"anthropic_api_key": None})
        assert rc.status_code == 200
        assert json.loads(sf.read_text(encoding="utf-8"))["anthropic_api_key"] == ""
        rg = await client.get("/api/settings")
        assert rg.json()["has_anthropic_api_key"] is False

        rs = await client.patch("/api/settings", json={"anthropic_api_key": "sk-ant-real-secret-8888"})
        assert rs.status_code == 200
        assert json.loads(sf.read_text(encoding="utf-8"))["anthropic_api_key"] == "sk-ant-real-secret-8888"

        rc_sentinel = await client.patch("/api/settings", json={"anthropic_api_key": "__CLEAR__"})
        assert rc_sentinel.status_code == 200
        assert json.loads(sf.read_text(encoding="utf-8"))["anthropic_api_key"] == ""
        rg2 = await client.get("/api/settings")
        assert rg2.json()["has_anthropic_api_key"] is False


@pytest.mark.asyncio
async def test_dashboard_excludes_hidden_and_ac_child_tasks(client):
    mock_tasks = [
        {"id": "1", "title": "Real open task", "priority": "P1", "status": "open"},
        {"id": "2", "title": "Shelved task", "priority": "P1", "status": "shelved"},
        {"id": "3", "title": "e2e-smoke-task", "priority": "P0", "status": "open"},
        {"id": "4", "title": "Claude Code session claude-code-1", "priority": "P2", "status": "open"},
        {"id": "5", "title": "AC child open", "priority": "", "spec_ref": "docs/spec/a.md", "status": "open"},
        {"id": "6", "title": "Real closed task", "priority": "P1", "status": "closed"},
        {"id": "7", "title": "e2e-closed", "priority": "P1", "status": "closed"},
        {"id": "8", "title": "AC child closed", "spec_ref": "docs/spec/a.md", "status": "closed"},
    ]
    with patch("routers.dashboard.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=mock_tasks)
        r_dash = await client.get("/api/dashboard")
        r_coord = await client.get("/api/coordination/dashboard")

    assert r_dash.status_code == 200
    assert r_dash.json()["counts"]["open"] == 1
    assert r_dash.json()["counts"]["closed"] == 1
    assert r_coord.status_code == 200
    assert r_coord.json()["tasks_count"] == 1


@pytest.mark.asyncio
async def test_usage_cached_false_and_timeout_kills_subprocess(monkeypatch):
    from routers import usage as usage_router
    from services import claude_code_provider

    monkeypatch.setattr(claude_code_provider, "_find_claude_binary", lambda: "/usr/local/bin/claude")
    monkeypatch.setitem(claude_code_provider._detection_cache, "result", False)
    states = usage_router._local_provider_states()
    assert states["claude"]["connection_state"] == "needs_sign_in"

    usage_router.reset_session_tokens_cache()
    fake_proc = MagicMock()
    fake_proc.returncode = None
    fake_proc.kill = MagicMock()
    fake_proc.wait = AsyncMock(return_value=-9)

    async def _hang_comm():
        await asyncio.sleep(60)
        return (b"{}", b"")

    fake_proc.communicate = _hang_comm

    async def _fast_timeout(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError

    with (
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)),
        patch("routers.usage.asyncio.wait_for", side_effect=_fast_timeout),
    ):
        res = await usage_router._session_tokens()

    assert res == {}
    fake_proc.kill.assert_called_once()
    fake_proc.wait.assert_awaited_once()


@pytest.mark.asyncio
async def test_chat_removes_validate_gif_url_and_forwards_disable_tools(monkeypatch):
    import routers.chat as chat_router

    assert not hasattr(chat_router, "_validate_gif_url")

    monkeypatch.delenv("YOUROS_MOCK_LLM", raising=False)
    captured_kwargs: dict = {}

    async def _fake_stream_anthropic(messages, websocket, **kwargs):
        captured_kwargs.update(kwargs)
        return "ok"

    ws = MagicMock()
    ws.send_json = AsyncMock()
    with (
        patch.object(chat_router.chat_service, "stream_anthropic", _fake_stream_anthropic),
        patch("routers.agents.register_chat_session", return_value="chat-test"),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
    ):
        out = await chat_router.call_model(
            "claude",
            [{"role": "user", "content": "hello"}],
            ws,
            tab_id="tab-1",
            use_tools=False,
        )

    assert out == "ok"
    assert captured_kwargs.get("disable_tools") is True


def test_specs_validate_doc_path_prefix_bypass_compat_removed_and_frontmatter_delegation(
    tmp_path, monkeypatch
):
    import routers.specs as specs_router
    import services.ostk as ostk_module
    from services import spec_mutations

    specs_root = tmp_path / "specs"
    drafts_root = tmp_path / "drafts"
    sibling_evil = tmp_path / "specs_evil"
    specs_root.mkdir()
    drafts_root.mkdir()
    sibling_evil.mkdir()

    monkeypatch.setattr(ostk_module, "USER_SPECS_DIR", specs_root)
    monkeypatch.setattr(ostk_module, "USER_DRAFTS_DIR", drafts_root)

    # Valid path inside USER_SPECS_DIR passes
    specs_router._validate_doc_path(str(specs_root / "legit.md"))

    # Sibling prefix bypass MUST fail with 400
    with pytest.raises(HTTPException) as exc_info:
        specs_router._validate_doc_path(str(sibling_evil / "escape.md"))
    assert exc_info.value.status_code == 400

    # Shadowed get_recent_docs_compat removed
    assert not hasattr(specs_router, "get_recent_docs_compat")
    compat_paths = [getattr(r, "path", "") for r in specs_router._compat.routes]
    assert "/docs/recent" not in compat_paths

    # Both frontmatter helpers delegate through spec_mutations.upsert_frontmatter_key
    calls: list[tuple[str, str]] = []
    real_upsert = spec_mutations.upsert_frontmatter_key

    def _spy_upsert(content: str, key: str, value: str) -> str:
        calls.append((key, value))
        return real_upsert(content, key, value)

    with patch("services.spec_mutations.upsert_frontmatter_key", side_effect=_spy_upsert):
        updated_a = specs_router._frontmatter_set_key("---\nstatus: draft\n---\nBody", "github_pr", "#12")
        updated_b = specs_router._inject_frontmatter_key("---\nstatus: draft\n---\nBody", "type", "feature")

    assert "github_pr: #12" in updated_a
    assert "type: feature" in updated_b
    assert ("github_pr", "#12") in calls
    assert ("type", "feature") in calls


@pytest.mark.asyncio
async def test_spec_critique_codex_runtime_plans_root_and_timeout_kill(
    client, tmp_path, monkeypatch
):
    from routers import spec_critique
    from services import codex_provider

    plans_dir = tmp_path / "plans"
    plans_dir.mkdir()
    plan_file = plans_dir / "2026-12-25-test-plan.md"
    plan_file.write_text(
        "---\ntasks: [101]\n---\n\n- [ ] Verify codex cross critique works\n",
        encoding="utf-8",
    )
    fake_codex = _make_executable(tmp_path / "bin" / "codex")
    monkeypatch.setattr(codex_provider, "find_program", lambda: str(fake_codex))

    seen_cmd: list[tuple] = []

    async def _fake_exec(*cmd, **kwargs):
        seen_cmd.append(cmd)
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"- Clear plan critique", b""))
        return proc

    with patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
        resp = await client.post(
            "/api/specs/plans/2026-12-25-test-plan.md/cross-critique",
            json={
                "reviewer_runtime": "codex",
                "run_live_llm": True,
                "repo_path": str(tmp_path),
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["reviewer_runtime"] == "codex"
    assert body["audit_clear"] is True
    assert body["live_critique"] == "- Clear plan critique"
    assert seen_cmd
    assert seen_cmd[0][0] == str(fake_codex)
    assert "read-only" in seen_cmd[0]

    # Timeout during live critique kills and reaps subprocess
    timed_out_proc = MagicMock()
    timed_out_proc.returncode = None
    timed_out_proc.kill = MagicMock()
    timed_out_proc.wait = AsyncMock(return_value=-9)

    async def _hang():
        await asyncio.sleep(60)
        return (b"", b"")

    timed_out_proc.communicate = _hang

    async def _timeout_wait_for(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError

    with (
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=timed_out_proc)),
        patch("routers.spec_critique.asyncio.wait_for", side_effect=_timeout_wait_for),
    ):
        res = await spec_critique._run_optional_live_critique(
            runtime="codex",
            model=None,
            spec_text="# Plan",
            matched_existing_files=[],
            repo_root=tmp_path,
        )

    assert res is None
    timed_out_proc.kill.assert_called_once()
    timed_out_proc.wait.assert_awaited_once()


def test_personal_name_comments_scrubbed_in_main_and_chat_providers():
    import inspect
    import main as main_mod

    repo_root = Path(__file__).resolve().parents[2]
    chat_providers_text = (repo_root / "api" / "services" / "chat_providers.py").read_text(encoding="utf-8")
    assert "the user pays a 2-8s" in chat_providers_text

    ack_doc = inspect.getsource(main_mod.backfill_chat_ack_bots)
    assert "the user's inline chat would fall back" in ack_doc
