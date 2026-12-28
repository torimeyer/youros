"""Token and credential files are owner-only (→3190 A3).

github_token.json, google_token.json and google_credentials.json hold
secrets but were saved 0644, readable by every local account. Every
writer must create them 0600 (no readable window), and backend startup
tightens files left behind by older versions. All paths are tmp dirs;
the real ~/.youros is never touched.
"""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def loose_umask():
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


def test_atomic_write_text_with_mode_creates_owner_only(tmp_path, loose_umask):
    from services.atomic_io import atomic_write_text

    target = tmp_path / "secret.json"
    atomic_write_text(target, "{}", mode=0o600)
    assert _mode(target) == 0o600
    assert target.read_text() == "{}"


def test_atomic_write_text_with_mode_tightens_existing_loose_file(tmp_path, loose_umask):
    from services.atomic_io import atomic_write_text

    target = tmp_path / "secret.json"
    target.write_text("old")
    target.chmod(0o644)
    # A leftover loose temp file from an earlier crash must not leak its mode.
    leftover = target.with_suffix(".json.tmp")
    leftover.write_text("stale")
    leftover.chmod(0o644)
    atomic_write_text(target, "new", mode=0o600)
    assert _mode(target) == 0o600
    assert target.read_text() == "new"


def test_atomic_write_text_default_mode_unchanged(tmp_path, loose_umask):
    from services.atomic_io import atomic_write_text

    target = tmp_path / "plain.json"
    atomic_write_text(target, "{}")
    assert _mode(target) == 0o644


def test_google_save_token_writes_0600(tmp_path, loose_umask):
    from services import google_auth

    token_path = tmp_path / "google_token.json"
    with patch.object(google_auth, "TOKEN_PATH", token_path), patch.object(
        google_auth, "MYOS_DIR", tmp_path
    ), patch.object(google_auth, "DRIVE_CACHE_DIR", tmp_path / "drive_cache"):
        google_auth.save_token({"access_token": "a", "refresh_token": "r"})
    assert _mode(token_path) == 0o600


def test_google_token_self_heal_rewrite_writes_0600(tmp_path, loose_umask):
    from services import google_auth

    token_path = tmp_path / "google_token.json"
    token_path.write_text('{"access_token": "a"}x')
    token_path.chmod(0o644)
    with patch.object(google_auth, "TOKEN_PATH", token_path):
        assert google_auth._read_tokens() == {"access_token": "a"}
    assert _mode(token_path) == 0o600


def test_github_save_config_writes_0600(tmp_path, loose_umask):
    from services import github

    token_path = tmp_path / "github_token.json"
    with patch.object(github, "TOKEN_PATH", token_path), patch.object(
        github, "MYOS_DIR", tmp_path
    ):
        github.save_config("ghp_x", "owner/repo")
    assert _mode(token_path) == 0o600
    assert json.loads(token_path.read_text())["token"] == "ghp_x"


@pytest.mark.asyncio
async def test_drive_credentials_upload_writes_0600(client, tmp_path, loose_umask):
    creds_path = tmp_path / "google_credentials.json"
    valid = json.dumps({
        "installed": {
            "client_id": "xyz.apps.googleusercontent.com",
            "client_secret": "shh",
            "redirect_uris": ["http://localhost"],
        }
    }).encode()
    with patch("routers.drive.CREDENTIALS_PATH", creds_path):
        resp = await client.post(
            "/api/drive/credentials",
            files={"file": ("creds.json", valid, "application/json")},
        )
    assert resp.json()["ok"] is True
    assert _mode(creds_path) == 0o600
    assert creds_path.read_bytes() == valid


def test_startup_tighten_turns_0644_into_0600(tmp_path):
    from services.secret_files import tighten_secret_file_modes

    names = ("github_token.json", "google_token.json", "google_credentials.json")
    for name in names:
        p = tmp_path / name
        p.write_text("{}")
        p.chmod(0o644)
    other = tmp_path / "tasks.json"
    other.write_text("[]")
    other.chmod(0o644)

    tighten_secret_file_modes(tmp_path)

    for name in names:
        assert _mode(tmp_path / name) == 0o600, name
    # Non-secret files are left alone.
    assert _mode(other) == 0o644


def test_startup_tighten_ignores_missing_files(tmp_path):
    from services.secret_files import tighten_secret_file_modes

    home = tmp_path / "empty_home"
    home.mkdir()
    assert tighten_secret_file_modes(home) == []  # must not raise
    assert list(home.iterdir()) == []


@pytest.mark.asyncio
async def test_lifespan_tightens_secret_files(tmp_path, monkeypatch):
    import main as main_module

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.setenv("YOUROS_STANDBY", "1")
    token = tmp_path / "google_token.json"
    token.write_text("{}")
    token.chmod(0o644)
    monkeypatch.setattr(main_module, "notify_chat_clients_on_shutdown", AsyncMock())
    monkeypatch.setattr("services.nonblocking_logging.install_nonblocking_logging", lambda: None)
    monkeypatch.setattr("services.nonblocking_logging.shutdown_nonblocking_logging", lambda: None)

    async with main_module.lifespan(main_module.app):
        assert _mode(token) == 0o600


# --- settings.json, slack_token.json, extension_token (→3198) ---


def test_settings_store_save_writes_0600(tmp_path, loose_umask):
    from services import settings_store as ss

    path = tmp_path / "settings.json"
    with patch.object(ss, "SETTINGS_PATH", path):
        ss.SettingsStore.save(ss.settings_store, {"name": "x"})
    assert _mode(path) == 0o600


def test_settings_store_migration_rewrite_writes_0600(tmp_path, loose_umask):
    from services import settings_store as ss

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"morning_briefing_enabled": True}))
    path.chmod(0o644)
    with patch.object(ss, "SETTINGS_PATH", path):
        ss.settings_store.load()
    assert _mode(path) == 0o600


def test_slack_add_workspace_writes_0600(tmp_path, loose_umask):
    from services import slack

    legacy = tmp_path / "slack_token.json"
    ws_dir = tmp_path / "slack_workspaces"
    with patch.object(slack, "TOKEN_PATH", legacy), patch.object(
        slack, "WORKSPACES_DIR", ws_dir
    ), patch.object(slack, "MYOS_DIR", tmp_path):
        slack.add_workspace({"access_token": "xoxp-1"})
        assert _mode(legacy) == 0o600
        slack.add_workspace({"access_token": "xoxp-2", "workspace_id": "T1"})
    assert _mode(ws_dir / "T1.json") == 0o600


def test_extension_token_created_0600(tmp_path, loose_umask):
    from routers import gemini_capture

    path = tmp_path / "extension_token"
    with patch.object(gemini_capture, "_TOKEN_PATH", path):
        token = gemini_capture._get_token()
    assert token
    assert _mode(path) == 0o600


def test_startup_tighten_covers_settings_slack_and_extension(tmp_path):
    from services.secret_files import SECRET_FILE_NAMES, tighten_secret_file_modes

    assert "remote_devices.json" in SECRET_FILE_NAMES
    names = ("settings.json", "slack_token.json", "extension_token", "remote_devices.json")
    for name in names:
        p = tmp_path / name
        p.write_text("{}")
        p.chmod(0o644)
    tighten_secret_file_modes(tmp_path)
    for name in names:
        assert _mode(tmp_path / name) == 0o600, name
