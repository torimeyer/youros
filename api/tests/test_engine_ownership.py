"""Tests for engine ownership record, verified engine identity, and reversible migration."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point engine ownership storage at a temporary directory for each test."""
    data_dir = tmp_path / "youros_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("YOUROS_DATA_DIR", str(data_dir))
    monkeypatch.delenv("YOUROS_INSTALL_METHOD", raising=False)
    monkeypatch.delenv("YOUROS_BUNDLE_PATH", raising=False)
    monkeypatch.delenv("YOUROS_TLS_ENABLED", raising=False)
    monkeypatch.delenv("YOUROS_PROTOCOL", raising=False)
    monkeypatch.delenv("YOUROS_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("UVICORN_PORT", raising=False)
    return data_dir


def _make_sample_identity(**overrides):
    base = {
        "service": "youros-engine",
        "install_method": "terminal",
        "version": "5.18.1",
        "api_schema_version": 1,
        "executable_path": "/usr/local/bin/python3",
        "bundle_path": None,
        "protocol": "https",
        "port": 8000,
        "pid": 4242,
        "instance_id": "11111111-2222-4333-8444-555555555555",
        "started_at": "2026-12-25T20:00:00+00:00",
    }
    base.update(overrides)
    return base


class TestEngineOwnerRecordPersistence:
    def test_write_and_read_owner_record_with_0600_permissions(
        self, isolated_data_dir: Path
    ) -> None:
        from services.engine_ownership import (
            ENGINE_API_SCHEMA_VERSION,
            ENGINE_SERVICE_NAME,
            get_engine_auth_secret_path,
            get_engine_owner_path,
            read_engine_owner_record,
            write_engine_owner_record,
        )

        owner_path = get_engine_owner_path()
        secret_path = get_engine_auth_secret_path()
        assert owner_path == isolated_data_dir / "engine_owner.json"
        assert secret_path == isolated_data_dir / "engine_auth_secret"
        assert read_engine_owner_record() is None

        written = write_engine_owner_record()
        assert owner_path.exists()
        assert secret_path.exists()

        if sys.platform != "win32":
            mode = stat.S_IMODE(owner_path.stat().st_mode)
            assert mode == 0o600
            assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600
        secret_val = secret_path.read_text(encoding="utf-8").strip()
        assert len(secret_val) == 64

        raw = json.loads(owner_path.read_text(encoding="utf-8"))
        assert raw == written
        assert raw["service"] == ENGINE_SERVICE_NAME
        assert raw["api_schema_version"] == ENGINE_API_SCHEMA_VERSION
        assert raw["install_method"] in ("terminal", "mac_app", "windows_app", "linux_app")
        assert isinstance(raw["version"], str) and raw["version"]
        assert isinstance(raw["executable_path"], str) and raw["executable_path"]
        assert raw["protocol"] in ("http", "https")
        assert isinstance(raw["port"], int)
        assert raw["pid"] == os.getpid()
        assert isinstance(raw["instance_id"], str) and len(raw["instance_id"]) >= 16
        assert isinstance(raw["started_at"], str) and "T" in raw["started_at"]

        loaded = read_engine_owner_record()
        assert loaded == written

    def test_youros_home_used_when_data_dir_override_unset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services import app_paths
        from services.engine_ownership import (
            get_engine_auth_secret_path,
            get_engine_owner_path,
        )

        custom_home = tmp_path / "custom_youros_home"
        custom_home.mkdir(parents=True, exist_ok=True)
        fallback_dir = tmp_path / "app_paths_fallback"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(app_paths, "get_data_dir", lambda: fallback_dir, raising=False)

        monkeypatch.delenv("YOUROS_DATA_DIR", raising=False)
        monkeypatch.setenv("YOUROS_HOME", str(custom_home))
        assert get_engine_owner_path() == custom_home / "engine_owner.json"
        assert get_engine_auth_secret_path() == custom_home / "engine_auth_secret"

        # Explicit YOUROS_DATA_DIR override still wins when set
        explicit_dir = tmp_path / "explicit_override"
        monkeypatch.setenv("YOUROS_DATA_DIR", str(explicit_dir))
        assert get_engine_owner_path() == explicit_dir / "engine_owner.json"
        assert get_engine_auth_secret_path() == explicit_dir / "engine_auth_secret"

    def test_build_current_identity_caches_instance_id_and_started_at(
        self, isolated_data_dir: Path
    ) -> None:
        from services.engine_ownership import build_current_identity

        first = build_current_identity()
        second = build_current_identity()
        assert first["instance_id"] == second["instance_id"]
        assert first["started_at"] == second["started_at"]

    def test_auto_detects_install_method_and_protocol(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import build_current_identity

        # Default terminal + http when no certs exist
        default_id = build_current_identity()
        assert default_id["install_method"] == "terminal"
        assert default_id["protocol"] == "http"
        assert default_id["port"] == 8000

        # Local TLS cert files switch default detection to https
        (isolated_data_dir / "localhost.crt").write_text("cert", encoding="utf-8")
        (isolated_data_dir / "localhost.key").write_text("key", encoding="utf-8")
        tls_id = build_current_identity()
        assert tls_id["protocol"] == "https"

        # Explicit env overrides take precedence
        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "mac_app")
        monkeypatch.setenv("YOUROS_BUNDLE_PATH", "/Applications/yourOS.app")
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")
        monkeypatch.setenv("YOUROS_PORT", "8002")
        mac_id = build_current_identity()
        assert mac_id["install_method"] == "mac_app"
        assert Path(mac_id["bundle_path"]) == Path("/Applications/yourOS.app")
        assert mac_id["protocol"] == "http"
        assert mac_id["port"] == 8002

    def test_detects_bundle_via_app_paths_and_reads_version_fallbacks(
        self, isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services import app_paths
        from services.engine_ownership import EngineOwnerRecord, build_current_identity

        # .app ancestor in YOUROS_APP_ASSETS_DIR auto-detects mac_app + bundle_path on macOS
        monkeypatch.setattr(sys, "platform", "darwin")
        bundle_resources = tmp_path / "yourOS.app" / "Contents" / "Resources"
        bundle_resources.mkdir(parents=True)
        (bundle_resources / "VERSION").write_text("6.0.0\n", encoding="utf-8")
        monkeypatch.setenv("YOUROS_APP_ASSETS_DIR", str(bundle_resources))

        bundled_id = build_current_identity()
        assert bundled_id["install_method"] == "mac_app"
        assert bundled_id["bundle_path"] == str(tmp_path / "yourOS.app")
        assert bundled_id["version"] == "6.0.0"

        # Round-trip through EngineOwnerRecord dataclass
        rec = EngineOwnerRecord.from_dict(bundled_id)
        assert rec.to_dict() == bundled_id

        # Missing VERSION and package.json falls back cleanly to 0.1.0
        empty_assets = tmp_path / "empty_assets"
        empty_assets.mkdir()
        monkeypatch.setenv("YOUROS_APP_ASSETS_DIR", str(empty_assets))
        monkeypatch.setattr(app_paths, "is_bundled_app", lambda: True, raising=False)
        fallback_id = build_current_identity()
        assert fallback_id["install_method"] == "mac_app"
        assert fallback_id["version"] == "0.1.0"

        # Bundled app on Windows and Linux resolves to windows_app / linux_app
        monkeypatch.setattr(sys, "platform", "win32")
        win_id = build_current_identity()
        assert win_id["install_method"] == "windows_app"

        monkeypatch.setattr(sys, "platform", "linux")
        linux_id = build_current_identity()
        assert linux_id["install_method"] == "linux_app"

        # Explicit YOUROS_INSTALL_METHOD still wins over platform detection
        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "windows_app")
        override_id = build_current_identity()
        assert override_id["install_method"] == "windows_app"

    def test_missing_and_corrupt_owner_record_handled_safely(
        self, isolated_data_dir: Path
    ) -> None:
        from services.engine_ownership import (
            get_engine_owner_path,
            read_engine_owner_record,
        )

        owner_path = get_engine_owner_path()
        assert read_engine_owner_record() is None

        owner_path.write_text("{corrupt json", encoding="utf-8")
        assert read_engine_owner_record() is None

        owner_path.write_text('["not", "a", "dict"]', encoding="utf-8")
        assert read_engine_owner_record() is None


class TestEvaluateAdoption:
    def test_compatible_same_method_adopts_directly(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "mac_app")
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")

        remote = _make_sample_identity(
            install_method="mac_app",
            bundle_path="/Applications/yourOS.app",
            protocol="http",
        )
        decision = evaluate_adoption(remote)
        assert decision["status"] == "compatible_same_method"
        assert decision["can_adopt"] is True
        assert decision["reversible_migration_available"] is False
        assert decision["protocol_mismatch"] is False
        assert decision["summary"]

    def test_terminal_https_to_mac_app_http_recommends_reversible_migration(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "mac_app")
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")

        remote = _make_sample_identity(
            install_method="terminal",
            protocol="https",
            port=8000,
        )
        decision = evaluate_adoption(remote)
        assert decision["status"] == "migration_recommended"
        assert decision["can_adopt"] is False
        assert decision["reversible_migration_available"] is True
        assert decision["protocol_mismatch"] is True
        assert decision["recommended_action"] == "switch_to_mac_app"
        combined_text = f"{decision['summary']} {decision['reason']}".lower()
        assert "https" in combined_text
        assert "http" in combined_text
        assert "reversible" in combined_text

    def test_mac_app_running_when_terminal_launches_recommends_reversible_migration(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "terminal")
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "1")

        remote = _make_sample_identity(
            install_method="mac_app",
            bundle_path="/Applications/yourOS.app",
            protocol="http",
            port=8000,
        )
        decision = evaluate_adoption(remote)
        assert decision["status"] == "migration_recommended"
        assert decision["can_adopt"] is False
        assert decision["reversible_migration_available"] is True
        assert decision["protocol_mismatch"] is True
        assert decision["recommended_action"] == "switch_to_terminal"

    def test_terminal_http_to_mac_app_http_recommends_reversible_migration(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "mac_app")
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")

        remote = _make_sample_identity(
            install_method="terminal",
            protocol="http",
            port=8000,
        )
        decision = evaluate_adoption(remote)
        assert decision["status"] == "migration_recommended"
        assert decision["can_adopt"] is False
        assert decision["reversible_migration_available"] is True
        assert decision["protocol_mismatch"] is False
        assert decision["recommended_action"] == "switch_to_mac_app"
        assert "reversible" in decision["summary"].lower()

    def test_incompatible_schema_version_rejected_with_clear_error(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "mac_app")

        remote = _make_sample_identity(
            install_method="mac_app",
            api_schema_version=99,
        )
        decision = evaluate_adoption(remote, expected_min_schema=1, expected_max_schema=1)
        assert decision["status"] == "incompatible_version"
        assert decision["can_adopt"] is False
        assert decision["reversible_migration_available"] is False
        assert decision["recommended_action"] == "downgrade_blocked"
        assert "99" in decision["summary"] or "99" in decision["reason"]
        combined = f"{decision['summary']} {decision['reason']}".lower()
        assert "newer youros data" in combined
        assert "blocked" in combined

    def test_older_schema_version_requests_upgrade_instead_of_downgrade_block(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "mac_app")

        remote = _make_sample_identity(
            install_method="mac_app",
            api_schema_version=1,
        )
        decision = evaluate_adoption(remote, expected_min_schema=2, expected_max_schema=3)
        assert decision["status"] == "incompatible_version"
        assert decision["can_adopt"] is False
        assert decision["reversible_migration_available"] is False
        assert decision["recommended_action"] == "upgrade_required"

    @pytest.mark.parametrize(
        "bad_payload",
        [
            None,
            "not-a-dict",
            {"status": "ok"},  # bare /api/health response must never be trusted
            _make_sample_identity(service="other-service"),
            _make_sample_identity(instance_id=""),
            _make_sample_identity(install_method="unknown_method"),
            _make_sample_identity(api_schema_version=True),
        ],
    )
    def test_not_youros_refuses_adoption(
        self, isolated_data_dir: Path, bad_payload
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        decision = evaluate_adoption(bad_payload)
        assert decision["status"] == "not_youros"
        assert decision["can_adopt"] is False
        assert decision["reversible_migration_available"] is False


class TestReversibleMigrationSnapshot:
    def test_record_migration_snapshot_and_get_rollback_plan_round_trip(
        self, isolated_data_dir: Path
    ) -> None:
        from services.engine_ownership import (
            get_migration_backup_path,
            get_rollback_plan,
            record_migration_snapshot,
        )

        assert get_rollback_plan() is None

        previous_owner = _make_sample_identity(
            install_method="terminal",
            version="5.18.0",
            executable_path="/Users/example/repo/api/.venv/bin/python3.13",
            protocol="https",
            port=8000,
        )
        new_owner = _make_sample_identity(
            install_method="mac_app",
            version="5.18.1",
            executable_path="/Applications/yourOS.app/Contents/Resources/python/bin/python3",
            bundle_path="/Applications/yourOS.app",
            protocol="http",
            port=8000,
        )

        snapshot = record_migration_snapshot(
            previous_owner,
            new_owner,
            previous_plist_path="/Users/example/Library/LaunchAgents/com.youros.backend.plist",
        )
        backup_path = get_migration_backup_path()
        assert backup_path == isolated_data_dir / "engine_migration_backup.json"
        assert backup_path.exists()
        if sys.platform != "win32":
            assert stat.S_IMODE(backup_path.stat().st_mode) == 0o600
        assert snapshot["reversible"] is True

        plan = get_rollback_plan()
        assert plan is not None
        assert plan["reversible"] is True
        assert plan["previous_owner"]["install_method"] == "terminal"
        assert plan["previous_owner"]["protocol"] == "https"
        assert plan["previous_owner"]["port"] == 8000
        assert plan["previous_owner"]["version"] == "5.18.0"
        assert (
            plan["previous_owner"]["executable_path"]
            == "/Users/example/repo/api/.venv/bin/python3.13"
        )
        assert (
            plan["previous_owner"]["plist_path"]
            == "/Users/example/Library/LaunchAgents/com.youros.backend.plist"
        )
        assert plan["new_owner"]["install_method"] == "mac_app"
        assert plan["rollback_steps"]

    def test_corrupt_migration_backup_returns_none(
        self, isolated_data_dir: Path
    ) -> None:
        from services.engine_ownership import (
            get_migration_backup_path,
            get_rollback_plan,
        )

        get_migration_backup_path().write_text("not json!", encoding="utf-8")
        assert get_rollback_plan() is None

    def test_journaled_migration_phases_and_multi_os_service_backup_restore(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import (
            MIGRATION_PHASES,
            advance_migration_phase,
            get_migration_backup_path,
            get_rollback_plan,
            read_engine_owner_record,
            record_migration_snapshot,
            restore_migration_snapshot,
            write_engine_owner_record,
        )

        # 1. Windows dev profile: \yourOS-Dev\ task prefix + step-by-step journal + restore.
        win_dev_dir = tmp_path / "win_dev_profile"
        win_dev_dir.mkdir(parents=True)
        monkeypatch.setenv("YOUROS_DATA_DIR", str(win_dev_dir))
        monkeypatch.setattr(sys, "platform", "win32")

        prev_win = _make_sample_identity(
            install_method="terminal",
            version="5.20.0",
            protocol="https",
            port=18765,
        )
        new_win = _make_sample_identity(
            install_method="windows_app",
            version="5.21.0",
            protocol="https",
            port=18765,
        )
        write_engine_owner_record(new_win)

        snap = record_migration_snapshot(
            prev_win,
            new_win,
            profile="dev",
            notes="Windows dev migration",
        )
        assert get_migration_backup_path() == win_dev_dir / "engine_migration_backup.json"
        assert snap["phase"] == "backup_created"
        assert snap["profile"] == "dev"
        assert snap["previous_owner"]["windows_task_prefix"] == "\\yourOS-Dev\\"
        assert snap["previous_owner"]["windows_task_names"] == [
            "\\yourOS-Dev\\Backend",
            "\\yourOS-Dev\\Watchdog",
            "\\yourOS-Dev\\Restart",
        ]
        assert snap["service_metadata"]["windows_task_prefix"] == "\\yourOS-Dev\\"
        assert any("\\yourOS-Dev\\" in step for step in snap["rollback_steps"])

        for phase in ("terminal_stopped", "desktop_registered", "verifying", "completed"):
            updated = advance_migration_phase(phase, detail=f"reached {phase}")
            assert updated["phase"] == phase

        plan = get_rollback_plan()
        assert plan is not None
        assert plan["phase"] == "completed"
        assert [entry["phase"] for entry in plan["phase_history"]] == [
            "backup_created",
            "terminal_stopped",
            "desktop_registered",
            "verifying",
            "completed",
        ]

        with pytest.raises(ValueError, match="Unsupported migration phase"):
            advance_migration_phase("invalid_phase")

        restored = restore_migration_snapshot(detail="user reverted to terminal")
        assert restored is not None
        assert restored["ok"] is True
        assert restored["phase"] == "rolled_back"
        assert restored["restored_owner"]["install_method"] == "terminal"
        assert restored["restored_owner"]["version"] == "5.20.0"
        assert restored["service_metadata"]["windows_task_prefix"] == "\\yourOS-Dev\\"
        assert restored["service_metadata"]["windows_task_names"] == [
            "\\yourOS-Dev\\Backend",
            "\\yourOS-Dev\\Watchdog",
            "\\yourOS-Dev\\Restart",
        ]
        assert read_engine_owner_record()["install_method"] == "terminal"
        assert get_rollback_plan()["phase"] == "rolled_back"
        assert set(MIGRATION_PHASES) == {
            "backup_created",
            "terminal_stopped",
            "desktop_registered",
            "verifying",
            "completed",
            "rolled_back",
        }

        # 2. Linux prod vs dev systemd unit capture in separate profile data_dirs.
        linux_prod_dir = tmp_path / "linux_prod_profile"
        linux_dev_dir = tmp_path / "linux_dev_profile"
        linux_prod_dir.mkdir(parents=True)
        linux_dev_dir.mkdir(parents=True)
        monkeypatch.setattr(sys, "platform", "linux")

        linux_prod_snap = record_migration_snapshot(
            _make_sample_identity(install_method="terminal", version="5.20.0"),
            _make_sample_identity(install_method="linux_app", version="5.21.0"),
            profile="prod",
            data_dir=linux_prod_dir,
        )
        assert linux_prod_snap["previous_owner"]["systemd_unit_name"] == "youros-engine.service"
        assert linux_prod_snap["service_metadata"]["systemd_unit_name"] == "youros-engine.service"
        assert (linux_prod_dir / "engine_migration_backup.json").is_file()

        linux_dev_snap = record_migration_snapshot(
            _make_sample_identity(install_method="terminal", version="5.20.0"),
            _make_sample_identity(install_method="linux_app", version="5.21.0"),
            profile="dev",
            data_dir=linux_dev_dir,
        )
        assert (
            linux_dev_snap["previous_owner"]["systemd_unit_name"]
            == "youros-engine-dev.service"
        )
        assert any(
            "youros-engine-dev.service" in step
            for step in linux_dev_snap["rollback_steps"]
        )

        # 3. macOS dev profile plist_path capture in explicit data_dir.
        mac_dev_dir = tmp_path / "mac_dev_profile"
        mac_dev_dir.mkdir(parents=True)
        monkeypatch.setattr(sys, "platform", "darwin")
        mac_dev_snap = record_migration_snapshot(
            _make_sample_identity(install_method="terminal", version="5.20.0"),
            _make_sample_identity(install_method="mac_app", version="5.21.0"),
            profile="dev",
            data_dir=mac_dev_dir,
        )
        assert mac_dev_snap["previous_owner"]["plist_path"].endswith(
            "com.youros.dev.backend.plist"
        )
        assert mac_dev_snap["service_metadata"]["plist_path"].endswith(
            "com.youros.dev.backend.plist"
        )


class TestEngineRouter:
    @pytest.fixture
    def client(self, isolated_data_dir: Path) -> TestClient:
        from routers import engine

        test_app = FastAPI()
        test_app.include_router(engine.router, prefix="/api")
        return TestClient(test_app)

    def test_get_engine_identity_endpoint(
        self, client: TestClient, isolated_data_dir: Path
    ) -> None:
        from services.engine_ownership import write_engine_owner_record

        resp = client.get("/api/engine/identity")
        assert resp.status_code == 200
        data = resp.json()
        assert data["service"] == "youros-engine"
        assert data["api_schema_version"] == 1
        assert data["instance_id"]
        assert data["started_at"]
        assert isinstance(data["uptime_seconds"], (int, float))
        assert data["uptime_seconds"] >= 0
        assert data["owner_record_present"] is False

        write_engine_owner_record()
        resp_after = client.get("/api/engine/identity")
        assert resp_after.status_code == 200
        assert resp_after.json()["owner_record_present"] is True

    def test_post_adopt_check_endpoint(
        self, client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import write_engine_owner_record

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "mac_app")
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")

        # Candidate Terminal HTTPS engine -> migration_recommended
        resp = client.post(
            "/api/engine/adopt-check",
            json={
                "candidate_identity": _make_sample_identity(
                    install_method="terminal",
                    protocol="https",
                )
            },
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "migration_recommended"
        assert payload["reversible_migration_available"] is True
        assert payload["summary"]

        # Non-yourOS candidate -> not_youros
        bad_resp = client.post(
            "/api/engine/adopt-check",
            json={"candidate_identity": {"status": "ok"}},
        )
        assert bad_resp.status_code == 200
        assert bad_resp.json()["status"] == "not_youros"
        assert bad_resp.json()["reversible_migration_available"] is False

        # Empty body evaluates current owner record on disk
        write_engine_owner_record(
            _make_sample_identity(install_method="mac_app", protocol="http")
        )
        disk_resp = client.post("/api/engine/adopt-check")
        assert disk_resp.status_code == 200
        assert disk_resp.json()["status"] == "compatible_same_method"

    def test_get_migration_plan_endpoint(
        self, client: TestClient, isolated_data_dir: Path
    ) -> None:
        from services.engine_ownership import (
            record_migration_snapshot,
            write_engine_owner_record,
        )

        resp_initial = client.get("/api/engine/migration-plan")
        assert resp_initial.status_code == 200
        initial = resp_initial.json()
        assert initial["owner_record"] is None
        assert initial["rollback_available"] is False
        assert initial["rollback_plan"] is None

        prev = _make_sample_identity(install_method="terminal", protocol="https")
        new = _make_sample_identity(
            install_method="mac_app",
            protocol="http",
            bundle_path="/Applications/yourOS.app",
        )
        write_engine_owner_record(new)
        record_migration_snapshot(prev, new)

        resp_after = client.get("/api/engine/migration-plan")
        assert resp_after.status_code == 200
        after = resp_after.json()
        assert after["owner_record"]["install_method"] == "mac_app"
        assert after["rollback_available"] is True
        assert after["rollback_plan"]["previous_owner"]["install_method"] == "terminal"
        assert after["rollback_plan"]["previous_owner"]["protocol"] == "https"

    def test_verify_challenge_endpoint_proves_hmac_and_rejects_invalid_nonces(
        self, client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import hashlib
        import hmac

        from services.engine_ownership import (
            compute_challenge_hmac,
            get_engine_auth_secret_path,
            get_or_create_engine_auth_secret,
        )

        monkeypatch.setenv("YOUROS_PORT", "18765")
        monkeypatch.setenv("YOUROS_PROTOCOL", "http")

        secret = get_or_create_engine_auth_secret()
        secret_path = get_engine_auth_secret_path()
        assert secret_path.is_file()
        if sys.platform != "win32":
            assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600
        assert len(secret) == 64
        assert int(secret, 16) >= 0
        # Calling again returns the exact same persisted secret
        assert get_or_create_engine_auth_secret() == secret

        nonce = "a1b2c3d4e5f60718293a4b5c6d7e8f90_URL-safe"
        resp = client.post("/api/engine/verify-challenge", json={"nonce": nonce})
        assert resp.status_code == 200
        body = resp.json()
        assert body["service"] == "youros-engine"
        assert body["pid"] == os.getpid()
        assert body["port"] == 18765
        assert body["protocol"] == "http"
        assert body["api_schema_version"] == 1
        assert body["instance_id"]

        expected_msg = f"{nonce}:{body['instance_id']}:18765".encode("utf-8")
        expected_hmac = hmac.new(
            secret.encode("utf-8"), expected_msg, hashlib.sha256
        ).hexdigest()
        assert body["hmac_sha256"] == expected_hmac
        assert compute_challenge_hmac(nonce, body["instance_id"], 18765) == expected_hmac

        # Invalid nonces must return HTTP 400
        for bad_nonce in (
            "",
            "too_short_15chr",
            "x" * 129,
            "has spaces inside 1234567890",
            "has:colon:inside:1234567890",
            "trailing_newline_123456\n",
            "non_ascii_unicode_12345\u00e9",
        ):
            bad_resp = client.post(
                "/api/engine/verify-challenge", json={"nonce": bad_nonce}
            )
            assert bad_resp.status_code == 400, f"Expected 400 for {bad_nonce!r}"
            with pytest.raises(ValueError):
                compute_challenge_hmac(bad_nonce, body["instance_id"], 18765)

        missing_resp = client.post("/api/engine/verify-challenge", json={})
        assert missing_resp.status_code == 400


class TestCrossPlatformAdoptionAndInstallDirGuard:
    @pytest.mark.parametrize("method", ["windows_app", "linux_app"])
    def test_windows_and_linux_app_adopt_own_method_and_migrate_from_terminal(
        self, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch, method: str
    ) -> None:
        from services.engine_ownership import evaluate_adoption

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", method)
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")

        same_remote = _make_sample_identity(
            install_method=method,
            bundle_path=None,
            protocol="http",
        )
        same_decision = evaluate_adoption(same_remote)
        assert same_decision["status"] == "compatible_same_method"
        assert same_decision["can_adopt"] is True
        assert same_decision["recommended_action"] == "adopt"

        terminal_remote = _make_sample_identity(
            install_method="terminal",
            protocol="https",
            port=8000,
        )
        migrate_decision = evaluate_adoption(terminal_remote)
        assert migrate_decision["status"] == "migration_recommended"
        assert migrate_decision["can_adopt"] is False
        assert migrate_decision["reversible_migration_available"] is True
        assert migrate_decision["protocol_mismatch"] is True
        assert migrate_decision["recommended_action"] == f"switch_to_{method}"
        assert "mac app" not in migrate_decision["reason"].lower()

        # Terminal caller encountering running windows_app/linux_app
        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "terminal")
        monkeypatch.setenv("YOUROS_TLS_ENABLED", "0")
        reverse_decision = evaluate_adoption(same_remote)
        assert reverse_decision["status"] == "migration_recommended"
        assert reverse_decision["can_adopt"] is False
        assert reverse_decision["reversible_migration_available"] is True
        assert reverse_decision["recommended_action"] == "switch_to_terminal"
        assert "mac app" not in reverse_decision["reason"].lower()

    def test_is_inside_install_dir_blocks_packaged_install_and_ignores_unsafe_roots(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.app_paths import is_inside_app_bundle, is_inside_install_dir
        from services.workspace_bootstrap import (
            WorkspaceValidationError,
            resolve_active_workspace,
            validate_and_save_workspace,
        )

        # Isolate YOUROS_HOME away from install_dir
        data_home = tmp_path / "youros_data"
        data_home.mkdir()
        monkeypatch.setenv("YOUROS_HOME", str(data_home))
        monkeypatch.delenv("YOUROS_DATA_DIR", raising=False)
        monkeypatch.delenv("YOUROS_BUNDLE_MODE", raising=False)
        monkeypatch.delenv("YOUROS_APP_INSTALL_DIR", raising=False)

        install_dir = tmp_path / "packaged_youros"
        install_sub = install_dir / "resources" / "api"
        install_sub.mkdir(parents=True)
        external_workspace = tmp_path / "my_projects"
        external_workspace.mkdir()

        # Source checkout (YOUROS_BUNDLE_MODE unset) never recurses or blocks
        assert is_inside_app_bundle(install_sub) is False
        assert is_inside_install_dir(install_sub) is False

        # YOUROS_BUNDLE_MODE=1 with unset YOUROS_APP_INSTALL_DIR returns False
        monkeypatch.setenv("YOUROS_BUNDLE_MODE", "1")
        assert is_inside_install_dir(install_sub) is False

        # Filesystem root, Windows drive root, home dir, and parent of youros_home() are ignored
        for unsafe_root in ("/", "C:\\", str(Path.home()), str(tmp_path)):
            monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", unsafe_root)
            assert is_inside_install_dir(install_sub) is False

        # Valid packaged install dir blocks itself and children, allows external and sibling dirs
        monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(install_dir))
        assert is_inside_install_dir(install_dir) is True
        assert is_inside_install_dir(install_sub) is True
        assert is_inside_install_dir(external_workspace) is False
        assert is_inside_install_dir(tmp_path / "packaged_youros_extra") is False

        # Workspace bootstrap rejects the packaged install directory and allows external workspace
        resolved_bad = resolve_active_workspace(
            env_project_root=str(install_sub),
            settings_dir=data_home,
            default_home=tmp_path,
        )
        assert resolved_bad["configured"] is False
        assert resolved_bad["needs_folder_choice"] is True

        with pytest.raises(WorkspaceValidationError) as exc_info:
            validate_and_save_workspace(str(install_sub), settings_dir=data_home)
        assert "application" in str(exc_info.value).lower()

        saved = validate_and_save_workspace(str(external_workspace), settings_dir=data_home)
        assert saved["configured"] is True
        assert saved["workspace_root"] == str(external_workspace.resolve())

        # Case-insensitive matching on Windows
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setenv("YOUROS_APP_INSTALL_DIR", str(install_dir).upper())
        assert is_inside_install_dir(str(install_sub).lower()) is True
        assert is_inside_install_dir(str(external_workspace).lower()) is False


class TestUnifiedMigrationSchemaV2:
    def test_python_writes_and_reads_unified_schema_v2_shared_with_rust(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from services.engine_ownership import (
            MIGRATION_BACKUP_SCHEMA_VERSION,
            advance_migration_phase,
            get_migration_backup_path,
            get_rollback_plan,
            record_migration_snapshot,
        )

        profile_dir = tmp_path / "youros_v2"
        profile_dir.mkdir(parents=True)
        monkeypatch.setenv("YOUROS_DATA_DIR", str(profile_dir))
        monkeypatch.setattr(sys, "platform", "linux")

        prev = _make_sample_identity(install_method="terminal", version="5.20.0", port=18765)
        new = _make_sample_identity(install_method="linux_app", version="5.21.0", port=18765)

        snap = record_migration_snapshot(
            prev,
            new,
            profile="dev",
            migration_id="mig-unified-001",
            notes="start migration",
        )
        raw = json.loads(get_migration_backup_path().read_text(encoding="utf-8"))

        # All unified schema v2 top-level keys must be present on disk, with zero
        # duplicate legacy alias keys (serde rejects primary+alias in the same JSON object).
        canonical_keys = {
            "schema_version",
            "migration_id",
            "phase",
            "profile_mode",
            "youros_home",
            "started_at",
            "updated_at",
            "previous_owner",
            "new_owner",
            "service_backup",
            "phase_history",
            "last_error",
        }
        assert set(raw.keys()) == canonical_keys
        for forbidden_alias in ("profile", "data_dir", "created_at", "service_metadata"):
            assert forbidden_alias not in raw
        assert MIGRATION_BACKUP_SCHEMA_VERSION == 2
        assert raw["schema_version"] == 2
        assert raw["migration_id"] == "mig-unified-001"
        assert raw["phase"] == "backup_created"
        assert raw["profile_mode"] == "development"
        assert raw["youros_home"] == str(profile_dir)
        assert isinstance(raw["started_at"], str) and raw["started_at"]
        assert isinstance(raw["updated_at"], str) and raw["updated_at"]
        assert isinstance(raw["previous_owner"], dict)
        assert isinstance(raw["new_owner"], dict)
        assert raw["service_backup"] == {
            "plist_path": None,
            "windows_task_prefix": None,
            "windows_task_names": [],
            "systemd_unit_name": "youros-engine-dev.service",
        }
        assert isinstance(raw["phase_history"], list) and len(raw["phase_history"]) == 1
        assert raw["last_error"] is None
        assert snap["service_backup"] == raw["service_backup"]

        # Advancing phase preserves ONLY canonical keys on disk and records/clears last_error.
        failed_step = advance_migration_phase(
            "verifying", detail="probe failed", last_error="health timeout"
        )
        assert failed_step["schema_version"] == 2
        assert failed_step["last_error"] == "health timeout"
        raw_after_advance = json.loads(get_migration_backup_path().read_text(encoding="utf-8"))
        assert set(raw_after_advance.keys()) == canonical_keys

        done_step = advance_migration_phase("completed", detail="verified")
        assert done_step["last_error"] is None

        # Python cleanly reads and advances a minimal Rust-written schema v2 journal.
        rust_dir = tmp_path / "rust_written_v2"
        rust_dir.mkdir(parents=True)
        rust_payload = {
            "schema_version": 2,
            "migration_id": "mig-from-rust",
            "phase": "terminal_stopped",
            "profile_mode": "release",
            "youros_home": str(rust_dir),
            "started_at": "2027-01-01T10:00:00+00:00",
            "updated_at": "2027-01-01T10:01:00+00:00",
            "previous_owner": _make_sample_identity(install_method="terminal", port=8000),
            "new_owner": None,
            "service_backup": {
                "plist_path": None,
                "windows_task_prefix": "\\yourOS\\",
                "windows_task_names": ["\\yourOS\\Backend", "\\yourOS\\Watchdog"],
                "systemd_unit_name": None,
            },
            "phase_history": [
                {"phase": "backup_created", "at": "2027-01-01T10:00:00+00:00", "detail": ""}
            ],
            "last_error": None,
        }
        (rust_dir / "engine_migration_backup.json").write_text(
            json.dumps(rust_payload), encoding="utf-8"
        )

        plan = get_rollback_plan(data_dir=rust_dir)
        assert plan is not None
        assert plan["schema_version"] == 2
        assert plan["migration_id"] == "mig-from-rust"
        assert plan["profile_mode"] == "release"
        assert plan["youros_home"] == str(rust_dir)
        assert plan["new_owner"] is None
        assert plan["service_backup"]["windows_task_prefix"] == "\\yourOS\\"
        assert plan["service_metadata"]["windows_task_names"] == [
            "\\yourOS\\Backend",
            "\\yourOS\\Watchdog",
        ]

        advanced_rust = advance_migration_phase(
            "desktop_registered", detail="python saw rust journal", data_dir=rust_dir
        )
        assert advanced_rust["schema_version"] == 2
        assert advanced_rust["migration_id"] == "mig-from-rust"
        assert advanced_rust["phase"] == "desktop_registered"
        assert len(advanced_rust["phase_history"]) == 2

        # Rust-written journal with previous_owner=None is still readable and restorable.
        rust_null_dir = tmp_path / "rust_null_prev_owner"
        rust_null_dir.mkdir(parents=True)
        rust_null_payload = {
            "schema_version": 2,
            "migration_id": "mig-rust-null-owner",
            "phase": "terminal_stopped",
            "profile_mode": "release",
            "youros_home": str(rust_null_dir),
            "started_at": "2027-01-01T10:00:00+00:00",
            "updated_at": "2027-01-01T10:01:00+00:00",
            "previous_owner": None,
            "new_owner": None,
            "service_backup": {
                "plist_path": None,
                "windows_task_prefix": None,
                "windows_task_names": [],
                "systemd_unit_name": "youros-engine.service",
            },
            "phase_history": [
                {"phase": "backup_created", "at": "2027-01-01T10:00:00+00:00", "detail": ""}
            ],
            "last_error": None,
        }
        (rust_null_dir / "engine_migration_backup.json").write_text(
            json.dumps(rust_null_payload), encoding="utf-8"
        )

        from services.engine_ownership import restore_migration_snapshot

        null_plan = get_rollback_plan(data_dir=rust_null_dir)
        assert null_plan is not None
        assert null_plan["previous_owner"] is None
        assert null_plan["service_backup"]["systemd_unit_name"] == "youros-engine.service"
        assert any("youros-engine.service" in step for step in null_plan["rollback_steps"])

        null_restored = restore_migration_snapshot(data_dir=rust_null_dir)
        assert null_restored is not None
        assert null_restored["ok"] is True
        assert null_restored["phase"] == "rolled_back"
        assert null_restored["restored_owner"] is None
        assert null_restored["service_backup"]["systemd_unit_name"] == "youros-engine.service"
