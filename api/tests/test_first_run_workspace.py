"""Tests for first-run workspace bootstrap and guided 3-provider onboarding."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from services.workspace_bootstrap import (
    WorkspaceValidationError,
    get_three_provider_status,
    is_inside_app_bundle,
    resolve_active_workspace,
    validate_and_save_workspace,
)


# ---------------------------------------------------------------------------
# Unit tests: bundle detection & workspace resolution
# ---------------------------------------------------------------------------


def test_is_inside_app_bundle_detects_macos_bundles(tmp_path):
    assert is_inside_app_bundle(Path("/Applications/yourOS.app")) is True
    assert is_inside_app_bundle(Path("/Applications/yourOS.app/Contents/Resources")) is True
    assert is_inside_app_bundle(Path("/Applications/yourOS.app/Contents/MacOS/yourOS")) is True
    assert is_inside_app_bundle(tmp_path / "Custom.app" / "Contents" / "Resources") is True

    assert is_inside_app_bundle(tmp_path / "Projects") is False
    assert is_inside_app_bundle(tmp_path / "my-app") is False
    assert is_inside_app_bundle(tmp_path / "app") is False


def test_clean_startup_without_ostk_project_root_needs_folder_choice(tmp_path, monkeypatch):
    """Without OSTK_PROJECT_ROOT or saved workspace_root, never fall back to repo or .app."""
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("OSTK_ROOT", raising=False)
    settings_dir = tmp_path / "youros_data"
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    result = resolve_active_workspace(
        env_project_root=None,
        settings_dir=settings_dir,
        default_home=fake_home,
    )

    assert result["configured"] is False
    assert result["needs_folder_choice"] is True
    assert result["workspace_root"] is None
    assert result["suggested_default"] == str(fake_home / "Projects")


def test_inside_simulated_readonly_app_bundle_rejects_save_and_needs_choice(tmp_path, monkeypatch):
    """Simulated read-only .app/Contents/Resources must never be used or saved as workspace."""
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
    settings_dir = tmp_path / "youros_data"
    bundle_resources = tmp_path / "yourOS.app" / "Contents" / "Resources"
    bundle_resources.mkdir(parents=True)
    bundle_resources.chmod(0o555)
    try:
        resolved = resolve_active_workspace(
            env_project_root=str(bundle_resources),
            settings_dir=settings_dir,
            default_home=tmp_path,
        )
        assert resolved["configured"] is False
        assert resolved["needs_folder_choice"] is True
        assert resolved["workspace_root"] is None

        with pytest.raises(WorkspaceValidationError) as exc_info:
            validate_and_save_workspace(str(bundle_resources), settings_dir=settings_dir)
        assert "bundle" in str(exc_info.value).lower() or "application" in str(exc_info.value).lower()
    finally:
        bundle_resources.chmod(0o755)


def test_validate_and_save_writable_folder_persists_across_calls(tmp_path, monkeypatch):
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
    settings_dir = tmp_path / "youros_data"
    project_dir = tmp_path / "my-project"
    project_dir.mkdir()

    saved = validate_and_save_workspace(str(project_dir), settings_dir=settings_dir)
    assert saved["configured"] is True
    assert saved["needs_folder_choice"] is False
    assert saved["workspace_root"] == str(project_dir.resolve())

    settings_file = settings_dir / "settings.json"
    assert settings_file.is_file()
    persisted = json.loads(settings_file.read_text(encoding="utf-8"))
    assert persisted["workspace_root"] == str(project_dir.resolve())

    resolved = resolve_active_workspace(
        env_project_root=None,
        settings_dir=settings_dir,
        default_home=tmp_path,
    )
    assert resolved["configured"] is True
    assert resolved["needs_folder_choice"] is False
    assert resolved["workspace_root"] == str(project_dir.resolve())
    assert resolved["source"] == "settings"


def test_validate_and_save_create_if_missing_creates_subfolder(tmp_path, monkeypatch):
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
    settings_dir = tmp_path / "youros_data"
    new_dir = tmp_path / "new-workspace" / "starter"
    assert not new_dir.exists()

    with pytest.raises(WorkspaceValidationError):
        validate_and_save_workspace(
            str(new_dir), create_if_missing=False, settings_dir=settings_dir
        )

    saved = validate_and_save_workspace(
        str(new_dir), create_if_missing=True, settings_dir=settings_dir
    )
    assert new_dir.is_dir()
    assert saved["configured"] is True
    assert saved["created"] is True
    assert saved["workspace_root"] == str(new_dir.resolve())


def test_validate_and_save_rejects_system_roots_empty_and_readonly(tmp_path):
    settings_dir = tmp_path / "youros_data"

    for bad_path in ("", "   ", "/", "/System", "/Applications", "/usr", "/etc"):
        with pytest.raises(WorkspaceValidationError) as exc_info:
            validate_and_save_workspace(bad_path, settings_dir=settings_dir)
        assert str(exc_info.value).strip()

    regular_file = tmp_path / "notes.txt"
    regular_file.write_text("hello", encoding="utf-8")
    with pytest.raises(WorkspaceValidationError):
        validate_and_save_workspace(str(regular_file), settings_dir=settings_dir)

    readonly_dir = tmp_path / "readonly_folder"
    readonly_dir.mkdir()
    readonly_dir.chmod(0o555)
    try:
        with pytest.raises(WorkspaceValidationError) as exc_info:
            validate_and_save_workspace(str(readonly_dir), settings_dir=settings_dir)
        assert "write" in str(exc_info.value).lower() or "writable" in str(exc_info.value).lower()
    finally:
        readonly_dir.chmod(0o755)


def test_resolve_uses_env_project_root_when_settings_unset(tmp_path):
    settings_dir = tmp_path / "youros_data"
    env_dir = tmp_path / "env-repo"
    env_dir.mkdir()

    resolved = resolve_active_workspace(
        env_project_root=str(env_dir),
        settings_dir=settings_dir,
        default_home=tmp_path,
    )
    assert resolved["configured"] is True
    assert resolved["needs_folder_choice"] is False
    assert resolved["workspace_root"] == str(env_dir.resolve())
    assert resolved["source"] == "env"


def test_validate_and_save_respects_youros_data_dir_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "custom_data"
    monkeypatch.setenv("YOUROS_DATA_DIR", str(data_dir))
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
    workspace_dir = tmp_path / "my-projects"
    workspace_dir.mkdir()

    saved = validate_and_save_workspace(str(workspace_dir))
    assert saved["workspace_root"] == str(workspace_dir.resolve())
    assert (data_dir / "settings.json").is_file()


def test_get_three_provider_status_returns_structured_list_without_network(tmp_path, monkeypatch):
    """Returns Claude, Gemini, and Codex statuses locally with zero network calls."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    fake_claude = tmp_path / "claude"
    fake_claude.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_claude.chmod(0o755)

    fake_home = tmp_path / "home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude" / ".credentials.json").write_text('{"oauthAccount": {"id": "1"}}', encoding="utf-8")

    def fake_resolve(name: str, env_override=None, **kwargs):
        if name == "claude":
            return str(fake_claude)
        if name == "gemini":
            return "/usr/local/bin/gemini"
        return None

    with (
        patch("services.workspace_bootstrap.resolve_cli_binary", side_effect=fake_resolve),
        patch("services.workspace_bootstrap._chatgpt_plan_ready", return_value=False),
        patch("services.workspace_bootstrap._cached_claude_ready", return_value=False),
        patch("services.workspace_bootstrap._cached_antigravity_ready", return_value=False),
    ):
        providers = get_three_provider_status(home=fake_home, settings_dir=tmp_path / "data")

    assert [p["id"] for p in providers] == ["claude", "gemini", "codex"]
    by_id = {p["id"]: p for p in providers}

    assert by_id["claude"]["name"] == "Claude"
    assert by_id["claude"]["status"] == "ready"
    assert by_id["claude"]["detected_path"] == str(fake_claude)
    assert by_id["claude"]["plain_status"] == "Connected"

    assert by_id["gemini"]["name"] == "Gemini"
    assert by_id["gemini"]["status"] == "needs_sign_in"
    assert by_id["gemini"]["detected_path"] == "/usr/local/bin/gemini"
    assert "sign in" in by_id["gemini"]["plain_status"].lower()

    assert by_id["codex"]["name"] == "Codex"
    assert by_id["codex"]["status"] == "install_required"
    assert by_id["codex"]["detected_path"] is None
    assert "install" in by_id["codex"]["plain_status"].lower()


# ---------------------------------------------------------------------------
# API endpoint tests via FastAPI client
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_onboarding_workspace_endpoints_roundtrip(client, tmp_path, monkeypatch):
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("OSTK_ROOT", raising=False)
    monkeypatch.setenv("YOUROS_DATA_DIR", str(tmp_path / "youros_data"))

    resp = await client.get("/api/onboarding/workspace")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is False
    assert body["needs_folder_choice"] is True
    assert body["workspace_root"] is None
    assert body["suggested_default"]

    # Rejects .app bundle path with 400 and plain-English detail
    bad = await client.post(
        "/api/onboarding/workspace",
        json={"path": "/Applications/yourOS.app/Contents/Resources", "create_if_missing": False},
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]

    # Rejects system root with 400
    bad_root = await client.post(
        "/api/onboarding/workspace",
        json={"path": "/", "create_if_missing": False},
    )
    assert bad_root.status_code == 400
    assert bad_root.json()["detail"]

    # Creates and saves a valid workspace folder
    chosen = tmp_path / "Projects" / "first-app"
    ok = await client.post(
        "/api/onboarding/workspace",
        json={"path": str(chosen), "create_if_missing": True},
    )
    assert ok.status_code == 200
    saved = ok.json()
    assert saved["configured"] is True
    assert saved["needs_folder_choice"] is False
    assert saved["workspace_root"] == str(chosen.resolve())
    assert chosen.is_dir()

    # Subsequent GET reflects saved workspace
    after = await client.get("/api/onboarding/workspace")
    assert after.status_code == 200
    after_body = after.json()
    assert after_body["configured"] is True
    assert after_body["needs_folder_choice"] is False
    assert after_body["workspace_root"] == str(chosen.resolve())


@pytest.mark.asyncio
async def test_onboarding_providers_endpoint_returns_three_providers(client):
    sample = [
        {
            "id": "claude",
            "name": "Claude",
            "status": "ready",
            "detected_path": "/opt/homebrew/bin/claude",
            "plain_status": "Connected",
            "action_label": "Manage",
        },
        {
            "id": "gemini",
            "name": "Gemini",
            "status": "needs_sign_in",
            "detected_path": "/opt/homebrew/bin/agy",
            "plain_status": "Installed, sign in to connect",
            "action_label": "Sign in",
        },
        {
            "id": "codex",
            "name": "Codex",
            "status": "install_required",
            "detected_path": None,
            "plain_status": "Install required",
            "action_label": "Install Codex",
        },
    ]
    with patch("routers.onboarding.get_three_provider_status", return_value=sample):
        resp = await client.get("/api/onboarding/providers")

    assert resp.status_code == 200
    data = resp.json()
    assert data["ready_count"] == 1
    assert data["minimum_required"] == 1
    assert len(data["providers"]) == 3
    assert [p["id"] for p in data["providers"]] == ["claude", "gemini", "codex"]
