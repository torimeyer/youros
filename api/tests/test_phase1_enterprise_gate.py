"""Phase 1 regression tests for enterprise_enabled gate and Bucket 4 router purge."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest


def test_settings_enterprise_enabled_defaults_false():
    """Settings schema and store default enterprise_enabled to False."""
    from models.schemas import Settings
    from services import settings_store

    s = Settings()
    assert s.enterprise_enabled is False
    assert settings_store.is_enterprise_enabled() is False


def test_is_enterprise_enabled_env_override(monkeypatch):
    """YOUROS_ENTERPRISE_ENABLED overrides settings.json when set."""
    from services import settings_store

    settings_store.settings_store.update({"enterprise_enabled": False})
    monkeypatch.setenv("YOUROS_ENTERPRISE_ENABLED", "1")
    assert settings_store.is_enterprise_enabled() is True

    settings_store.settings_store.update({"enterprise_enabled": True})
    monkeypatch.setenv("YOUROS_ENTERPRISE_ENABLED", "0")
    assert settings_store.is_enterprise_enabled() is False

    monkeypatch.delenv("YOUROS_ENTERPRISE_ENABLED", raising=False)
    assert settings_store.is_enterprise_enabled() is True


@pytest.mark.asyncio
async def test_settings_endpoint_roundtrips_enterprise_enabled(client):
    """GET/PATCH /api/settings exposes and persists enterprise_enabled."""
    r1 = await client.get("/api/settings")
    assert r1.status_code == 200
    assert r1.json()["enterprise_enabled"] is False

    r2 = await client.patch("/api/settings", json={"enterprise_enabled": True})
    assert r2.status_code == 200

    r3 = await client.get("/api/settings")
    assert r3.status_code == 200
    assert r3.json()["enterprise_enabled"] is True


@pytest.mark.asyncio
async def test_core_mode_unmounts_enterprise_and_purged_routers(client):
    """With enterprise_enabled=False, enterprise, /admin, and Bucket 4 routers return 404 while Core stays 200."""
    # Enterprise / Work extension endpoints must 404 in Core mode
    for path in (
        "/admin",
        "/admin/members",
        "/api/enterprise",
        "/api/org/settings",
        "/api/portfolio",
        "/api/atlassian/status",
        "/api/slack/status",
        "/api/team",
    ):
        resp = await client.get(path)
        assert resp.status_code == 404, f"Expected 404 for {path} in Core mode, got {resp.status_code}"

    # Purged Bucket 4 routers must 404 unconditionally
    for purged in (
        "/api/imessage/status",
        "/api/gems",
        "/api/adventures/templates",
    ):
        resp = await client.get(purged)
        assert resp.status_code == 404, f"Expected 404 for purged {purged}, got {resp.status_code}"

    # Core GitHub PR linkage router remains mounted
    gh_resp = await client.get("/api/github/status")
    assert gh_resp.status_code == 200


@pytest.mark.asyncio
async def test_core_startup_skips_enterprise_and_gmail_background_loops(monkeypatch):
    """Core startup must not start Atlassian sync, Portfolio scheduler, or Gmail unread polling."""
    import main as main_mod

    monkeypatch.setenv("YOUROS_ENTERPRISE_ENABLED", "0")
    assert not hasattr(main_mod, "schedule_gmail_unread_notification"), (
        "schedule_gmail_unread_notification should be removed from main.py"
    )

    with (
        patch.object(main_mod, "schedule_atlassian_sync", new_callable=AsyncMock) as mock_atl,
        patch("services.portfolio_health.start_portfolio_scheduler", new_callable=AsyncMock) as mock_port,
    ):
        await main_mod._start_optional_enterprise_schedulers(lambda t: t)
        mock_atl.assert_not_called()
        mock_port.assert_not_called()


def test_retired_power_user_field_removed_and_stripped_preserving_dynamic_keys(tmp_path, monkeypatch):
    """Retired power-user setting and team_mode_enabled are stripped while valid dynamic keys stay intact."""
    import json
    from models.schemas import Settings
    import services.settings_store as ss_mod

    retired_key = "_".join(("power", "user", "mode"))
    assert retired_key not in Settings.model_fields

    sf = tmp_path / "legacy_settings.json"
    sf.write_text(
        json.dumps(
            {
                "os_name": "yourOS",
                retired_key: True,
                "team_mode_enabled": True,
                "agent_permission_mode": "ask_before_edits",
                "features_default_on_migrated": True,
                "last_probe_result": {"ok": True, "latency_ms": 12},
                "anthropic_api_key": "sk-ant-valid-dynamic-key",
                "default_confluence_space": "ENG",
            }
        )
    )
    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", sf)

    loaded = ss_mod.settings_store.load()
    assert retired_key not in loaded
    assert "team_mode_enabled" not in loaded
    assert loaded["agent_permission_mode"] == "ask_before_edits"
    assert loaded["features_default_on_migrated"] is True
    assert loaded["last_probe_result"] == {"ok": True, "latency_ms": 12}
    assert loaded["anthropic_api_key"] == "sk-ant-valid-dynamic-key"
    assert loaded["default_confluence_space"] == "ENG"

    on_disk = json.loads(sf.read_text())
    assert retired_key not in on_disk
    assert "team_mode_enabled" not in on_disk
    assert on_disk["anthropic_api_key"] == "sk-ant-valid-dynamic-key"


@pytest.mark.asyncio
async def test_team_mode_cannot_be_activated_via_settings_or_sync_pull(client, tmp_path, monkeypatch):
    """PATCH/PUT /api/settings and POST /api/sync/pull cannot activate Team mode."""
    import json
    import services.settings_store as ss_mod

    monkeypatch.delenv("YOUROS_TEAM_MODE_ENABLED", raising=False)
    assert ss_mod.is_team_mode_enabled() is False

    r_patch = await client.patch(
        "/api/settings",
        json={"enterprise_enabled": True, "team_mode_enabled": True},
    )
    assert r_patch.status_code == 200
    assert ss_mod.is_team_mode_enabled() is False
    assert "team_mode_enabled" not in json.loads(ss_mod.SETTINGS_PATH.read_text())

    r_put = await client.put(
        "/api/settings",
        json={"enterprise_enabled": True, "team_mode_enabled": True},
    )
    assert r_put.status_code == 200
    assert ss_mod.is_team_mode_enabled() is False
    assert "team_mode_enabled" not in json.loads(ss_mod.SETTINGS_PATH.read_text())

    for team_path in ("/api/enterprise", "/api/shares", "/api/org/settings", "/api/team", "/admin"):
        resp = await client.get(team_path)
        assert resp.status_code == 404, f"{team_path} must remain 404 when Team mode is not provisioned"

    def _fake_pull():
        ss_mod.SETTINGS_PATH.write_text(
            json.dumps(
                {
                    "os_name": "yourOS",
                    "enterprise_enabled": True,
                    "team_mode_enabled": True,
                }
            )
        )
        return {"result": "pulled", "files": ["settings.json"]}

    with (
        patch("services.settings_sync.is_configured", return_value=True),
        patch("services.settings_sync.pull", side_effect=_fake_pull),
        patch("services.chat_providers._clear_api_key_cache") as mock_clear_cache,
        patch("main.ensure_work_schedulers_started", new_callable=AsyncMock) as mock_sched,
    ):
        r_sync = await client.post("/api/sync/pull")

    assert r_sync.status_code == 200
    assert ss_mod.is_team_mode_enabled() is False
    assert "team_mode_enabled" not in json.loads(ss_mod.SETTINGS_PATH.read_text())
    mock_clear_cache.assert_called()
    mock_sched.assert_awaited_once()


@pytest.mark.asyncio
async def test_three_column_endpoint_authorization_matrix(client, tmp_path, monkeypatch):
    """Verify Personal vs Solo Work (instant toggle, no restart) vs Authorized Team route matrix."""
    import json
    import main as main_mod

    fake_dist = tmp_path / "dist"
    fake_dist.mkdir()
    (fake_dist / "index.html").write_text("<html><body>admin</body></html>")
    monkeypatch.setattr(main_mod, "_dist", fake_dist)
    monkeypatch.setattr("services.pillar_store.PILLARS_PATH", tmp_path / "pillars.json")
    ent_file = tmp_path / "enterprise.json"
    ent_file.write_text(
        json.dumps(
            {
                "org": {"id": "matrix-org", "name": "Matrix Org"},
                "members": [{"id": "m1", "email": "admin@example.com", "role": "admin"}],
            }
        )
    )
    monkeypatch.setattr("services.enterprise_store.ENTERPRISE_PATH", ent_file)
    monkeypatch.delenv("YOUROS_TEAM_MODE_ENABLED", raising=False)
    monkeypatch.delenv("YOUROS_ENTERPRISE_ENABLED", raising=False)

    core_paths = ("/api/health", "/api/settings", "/api/github/status")
    work_paths = (
        "/api/enterprise/lists",
        "/api/portfolio/health",
        "/api/slack/status",
        "/api/atlassian/status",
    )
    team_paths = (
        "/api/enterprise",
        "/api/org/settings",
        "/api/shares",
        "/api/team",
        "/api/team/dashboard",
        "/api/team/catalog",
        "/api/team/home",
        "/admin",
        "/admin/audit",
    )

    # Column 1: Personal mode (enterprise_enabled=False, Team mode unset)
    for p in core_paths:
        resp = await client.get(p)
        assert resp.status_code == 200, f"Personal mode expected 200 for {p}, got {resp.status_code}"
    for p in work_paths + team_paths:
        resp = await client.get(p)
        assert resp.status_code == 404, f"Personal mode expected 404 for {p}, got {resp.status_code}"

    # Column 2: Solo Work mode via PATCH /api/settings (instant activation without restart)
    toggle_resp = await client.patch("/api/settings", json={"enterprise_enabled": True})
    assert toggle_resp.status_code == 200

    for p in core_paths + work_paths:
        resp = await client.get(p)
        assert resp.status_code == 200, f"Solo Work mode expected 200 for {p}, got {resp.status_code}"
    for p in team_paths:
        resp = await client.get(p)
        assert resp.status_code == 404, f"Solo Work mode expected 404 for {p}, got {resp.status_code}"

    # Column 3: Authorized Team mode (YOUROS_TEAM_MODE_ENABLED=1)
    monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
    for p in core_paths + work_paths + team_paths:
        resp = await client.get(p)
        assert resp.status_code == 200, f"Authorized Team mode expected 200 for {p}, got {resp.status_code}"


@pytest.mark.asyncio
async def test_solo_work_lists_uses_pillars_json_without_touching_enterprise_json(
    client, tmp_path, monkeypatch
):
    """Solo Work mode reads/writes defined_pillars in pillars.json and never touches enterprise.json."""
    import json
    from services.pillar_store import PillarStore

    pillars_file = tmp_path / "pillars.json"
    ent_file = tmp_path / "enterprise.json"
    monkeypatch.setattr("services.pillar_store.PILLARS_PATH", pillars_file)
    monkeypatch.setattr("services.enterprise_store.ENTERPRISE_PATH", ent_file)
    monkeypatch.delenv("YOUROS_TEAM_MODE_ENABLED", raising=False)

    await client.patch("/api/settings", json={"enterprise_enabled": True})

    r_get_empty = await client.get("/api/enterprise/lists")
    assert r_get_empty.status_code == 200
    assert r_get_empty.json() == {"job_roles": [], "pillars": []}
    assert not ent_file.exists()

    r_put = await client.put(
        "/api/enterprise/lists/pillars",
        json={"values": ["Platform", "Reliability", "  "]},
    )
    assert r_put.status_code == 200
    assert r_put.json() == {"pillars": ["Platform", "Reliability"]}
    assert not ent_file.exists()

    stored_pillars = json.loads(pillars_file.read_text())
    assert stored_pillars["defined_pillars"] == ["Platform", "Reliability"]

    r_bad_key = await client.put(
        "/api/enterprise/lists/job_roles",
        json={"values": ["Engineer"]},
    )
    assert r_bad_key.status_code == 400
    assert not ent_file.exists()

    with (
        patch("routers.theme_rollup._load_tasks", AsyncMock(return_value=[])),
        patch("routers.theme_rollup._load_projects", AsyncMock(return_value=[])),
        patch("routers.theme_rollup.atlassian.is_connected", return_value=False),
    ):
        rollup_resp = await client.get("/api/themes/rollup")
    assert rollup_resp.status_code == 200
    assert [t["name"] for t in rollup_resp.json()["themes"]] == [
        "Platform",
        "Reliability",
        None,
    ]

    # When Work mode turns OFF, /api/themes/rollup returns no personal pillars and disconnected Jira
    await client.patch("/api/settings", json={"enterprise_enabled": False})
    with (
        patch("routers.theme_rollup._load_tasks", AsyncMock(return_value=[])),
        patch("routers.theme_rollup._load_projects", AsyncMock(return_value=[])),
        patch("routers.theme_rollup.atlassian.is_connected", return_value=True),
        patch("routers.theme_rollup.atlassian.list_assigned_issues", new_callable=AsyncMock) as mock_jira,
    ):
        off_rollup = await client.get("/api/themes/rollup")
    assert off_rollup.status_code == 200
    assert [t["name"] for t in off_rollup.json()["themes"]] == [None]
    assert off_rollup.json()["jira"] == {"connected": False, "tickets": []}
    mock_jira.assert_not_called()

    # Verify one-shot migration: non-org enterprise.json seeds pillars.json, org-owned does NOT leak
    non_org_ent = tmp_path / "non_org_enterprise.json"
    non_org_ent.write_text(json.dumps({"org_lists": {"pillars": ["SoloSeed"]}}))
    monkeypatch.setattr("services.enterprise_store.ENTERPRISE_PATH", non_org_ent)
    seeded_store = PillarStore(path=tmp_path / "seeded_pillars.json")
    assert seeded_store.get_defined_pillars() == ["SoloSeed"]

    org_ent = tmp_path / "org_enterprise.json"
    org_ent.write_text(
        json.dumps(
            {
                "org": {"id": "org-1", "name": "OrgName"},
                "org_lists": {"pillars": ["ConfidentialOrgPillar"]},
            }
        )
    )
    monkeypatch.setattr("services.enterprise_store.ENTERPRISE_PATH", org_ent)
    isolated_store = PillarStore(path=tmp_path / "isolated_pillars.json")
    assert isolated_store.get_defined_pillars() == []


@pytest.mark.asyncio
async def test_leftover_enterprise_json_ignored_by_auth_and_api_keys_and_cache_cleared(
    client, tmp_path, monkeypatch
):
    """Leftover enterprise.json never authenticates admin or resolves org API keys when Team mode is off."""
    import json
    from starlette.requests import Request
    from services.auth import get_current_user
    from services import chat_providers

    ent_file = tmp_path / "enterprise.json"
    ent_file.write_text(
        json.dumps(
            {
                "org": {"id": "org-leftover", "name": "Leftover Corp"},
                "members": [{"id": "m1", "email": "admin@example.com", "role": "admin"}],
                "api_keys": {"anthropic": "sk-org-should-not-leak"},
            }
        )
    )
    monkeypatch.setattr("services.enterprise_store.ENTERPRISE_PATH", ent_file)
    monkeypatch.delenv("YOUROS_TEAM_MODE_ENABLED", raising=False)

    dummy_req = Request({"type": "http", "headers": [], "cookies": {}})

    for work_mode in (False, True):
        await client.patch("/api/settings", json={"enterprise_enabled": work_mode})
        assert get_current_user(dummy_req) is None

        async def _no_secret(_name: str) -> str:
            return ""

        with (
            patch.object(chat_providers.ostk, "secret_get", side_effect=_no_secret),
            patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-personal-env"}, clear=False),
        ):
            chat_providers._clear_api_key_cache()
            resolved = await chat_providers._resolve_api_key("anthropic_api_key")
        assert resolved == "sk-personal-env"

    assert ent_file.exists()

    with patch("services.chat_providers._clear_api_key_cache") as mock_clear:
        await client.patch("/api/settings", json={"enterprise_enabled": False})
        assert mock_clear.call_count == 1
        await client.put("/api/settings", json={"enterprise_enabled": True})
        assert mock_clear.call_count == 2


@pytest.mark.asyncio
async def test_rapid_toggle_work_schedulers_idempotent_and_atlassian_mid_tick_recheck(
    client, tmp_path, monkeypatch
):
    """Rapidly toggling Work mode starts schedulers once, and disabling mid-tick suppresses notifications."""
    import asyncio
    import main as main_mod
    from services import atlassian_sync
    import services.settings_store as ss_mod

    monkeypatch.setattr(atlassian_sync, "STATE_PATH", tmp_path / "atlassian_sync_state.json")
    prev_started = getattr(main_mod.app.state, "autonomous_background_started", False)
    main_mod._atlassian_sync_task = None
    main_mod._portfolio_scheduler_task = None
    main_mod.app.state.autonomous_background_started = True

    sleep_forever_tasks: list[asyncio.Task] = []

    async def _dummy_loop():
        await asyncio.sleep(3600)

    async def _fake_atl_sched():
        t = asyncio.create_task(_dummy_loop())
        sleep_forever_tasks.append(t)
        main_mod._atlassian_sync_task = t
        return t

    async def _fake_port_sched():
        t = asyncio.create_task(_dummy_loop())
        sleep_forever_tasks.append(t)
        return t

    try:
        with (
            patch.object(main_mod, "schedule_atlassian_sync", side_effect=_fake_atl_sched) as mock_atl,
            patch(
                "services.portfolio_health.start_portfolio_scheduler",
                side_effect=_fake_port_sched,
            ) as mock_port,
        ):
            for enabled in (True, False, True, False, True):
                resp = await client.patch("/api/settings", json={"enterprise_enabled": enabled})
                assert resp.status_code == 200

            assert mock_atl.call_count == 1
            assert mock_port.call_count == 1
    finally:
        for t in sleep_forever_tasks:
            t.cancel()
        if sleep_forever_tasks:
            await asyncio.gather(*sleep_forever_tasks, return_exceptions=True)
        main_mod._atlassian_sync_task = None
        main_mod._portfolio_scheduler_task = None
        main_mod.app.state.autonomous_background_started = prev_started

    # 1. Tick skipped immediately when Work mode is off
    ss_mod.settings_store.update({"enterprise_enabled": False})
    with patch("services.atlassian.list_assigned_issues", new_callable=AsyncMock) as mock_issues:
        skipped = await atlassian_sync.run_one_tick()
    assert skipped["ok"] is True
    assert skipped.get("skipped") is True
    mock_issues.assert_not_called()

    # 2. Mid-tick disable before notification publish drops notification and state save
    ss_mod.settings_store.update({"enterprise_enabled": True})

    async def _issues_then_disable():
        ss_mod.settings_store.update({"enterprise_enabled": False})
        return [
            {
                "key": "WORK-1",
                "summary": "Mid-flight update",
                "updated": "2026-12-25T12:00:00.000+0000",
                "url": "https://example.atlassian.net/browse/WORK-1",
            }
        ]

    with (
        patch("services.atlassian.is_connected", return_value=True),
        patch("services.atlassian.list_assigned_issues", side_effect=_issues_then_disable),
        patch("services.atlassian.list_recent_pages", new=AsyncMock(return_value=[])),
        patch("services.atlassian_sync.notifications_service.list_all", return_value=[]),
        patch("services.atlassian_sync.notifications_service.add") as mock_notif_add,
    ):
        mid_res = await atlassian_sync.run_one_tick()

    assert mid_res.get("skipped") is True
    mock_notif_add.assert_not_called()
    assert not (tmp_path / "atlassian_sync_state.json").exists()
