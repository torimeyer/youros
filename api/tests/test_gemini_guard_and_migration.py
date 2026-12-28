"""Tests for Gemini CLI entry guards, spec critique returncode check, Claude fallback, and settings migration."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models.schemas import Settings
from services.gemini_cli_provider import (
    GEMINI_CLI_UNSUPPORTED_MESSAGE,
    GeminiCliRuntimeProvider,
    is_gemini_cli_marked_unsupported,
    mark_gemini_cli_unsupported,
    reset_gemini_cli_unsupported_state,
)
from services.runtime_provider import SpawnNotSupportedError, SpawnRequest
from services.settings_store import SettingsStore


@pytest.fixture(autouse=True)
def _reset_gemini_breaker():
    reset_gemini_cli_unsupported_state()
    yield
    reset_gemini_cli_unsupported_state()


@pytest.mark.asyncio
async def test_spawn_subagent_blocked_at_entry_when_circuit_breaker_tripped():
    mark_gemini_cli_unsupported("UNSUPPORTED_CLIENT")
    provider = GeminiCliRuntimeProvider()

    with (
        patch("services.gemini_cli_provider._find_gemini_binary") as mock_find,
        patch("asyncio.create_subprocess_exec", new=AsyncMock()) as mock_exec,
    ):
        with pytest.raises(SpawnNotSupportedError) as exc_info:
            await provider.spawn_subagent(
                SpawnRequest(name="gem-test", prompt="do work", isolation="none")
            )

    assert isinstance(exc_info.value, RuntimeError)
    assert str(exc_info.value) == GEMINI_CLI_UNSUPPORTED_MESSAGE
    mock_find.assert_not_called()
    mock_exec.assert_not_awaited()


@pytest.mark.asyncio
async def test_invoke_skill_blocked_at_entry_when_circuit_breaker_tripped():
    mark_gemini_cli_unsupported("IneligibleTierError")
    provider = GeminiCliRuntimeProvider()

    with (
        patch("services.gemini_cli_provider._find_gemini_binary") as mock_find,
        patch("asyncio.create_subprocess_exec", new=AsyncMock()) as mock_exec,
    ):
        with pytest.raises(SpawnNotSupportedError) as exc_info:
            await provider.invoke_skill("review")

    assert isinstance(exc_info.value, RuntimeError)
    assert str(exc_info.value) == GEMINI_CLI_UNSUPPORTED_MESSAGE
    mock_find.assert_not_called()
    mock_exec.assert_not_awaited()


@pytest.mark.asyncio
async def test_spec_critique_does_not_trip_breaker_on_zero_exit_code(tmp_path):
    import routers.spec_critique as sc

    fake_proc = MagicMock()
    fake_proc.returncode = 0
    critique_body = (
        b"- Make sure UNSUPPORTED_CLIENT and IneligibleTierError are tested.\n"
        b"- Add acceptance criteria for fallback behavior.\n"
    )
    with (
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/usr/local/bin/gemini"),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)),
        patch.object(sc, "_communicate_or_kill", new=AsyncMock(return_value=(critique_body, b""))),
    ):
        critique = await sc._run_optional_live_critique(
            runtime="gemini",
            model=None,
            spec_text="# Spec about UNSUPPORTED_CLIENT handling",
            matched_existing_files=[],
            repo_root=tmp_path,
        )

    assert is_gemini_cli_marked_unsupported() is False
    assert critique is not None
    assert "UNSUPPORTED_CLIENT" in critique


@pytest.mark.asyncio
async def test_ai_backend_falls_back_to_claude_when_gemini_cli_marked_unsupported():
    from services import ai_backend
    from services.settings_store import settings_store

    mark_gemini_cli_unsupported("UNSUPPORTED_CLIENT")
    settings_store.update(
        {
            "default_provider": "gemini",
            "default_model": "@gemini",
            "gemini_pathway": "auto",
            "claude_pathway": "auto",
            "chat_backend_preference": "auto",
            "gemini_plan_seen": False,
            "allow_paid_fallback": False,
        }
    )

    with (
        patch("services.antigravity_provider.status", new=AsyncMock(return_value="not_signed_in")),
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
        patch(
            "services.claude_code_provider.complete",
            new=AsyncMock(return_value="Drafted cleanly via Claude fallback."),
        ) as mock_claude_complete,
        patch("services.chat_providers._resolve_api_key", new=AsyncMock(return_value="")),
    ):
        result = await ai_backend.draft_text_readonly("Draft a reply")

    assert result == "Drafted cleanly via Claude fallback."
    mock_claude_complete.assert_awaited_once()


@pytest.mark.asyncio
async def test_ai_backend_falls_back_to_claude_when_gemini_cli_trips_mid_call():
    from services import ai_backend
    from services.settings_store import settings_store

    settings_store.update(
        {
            "default_provider": "gemini",
            "default_model": "@gemini",
            "gemini_pathway": "auto",
            "claude_pathway": "auto",
            "chat_backend_preference": "auto",
            "gemini_plan_seen": False,
            "allow_paid_fallback": False,
        }
    )

    failed_proc = subprocess.CompletedProcess(
        args=["gemini"],
        returncode=1,
        stdout=b"",
        stderr=b"IneligibleTierError: UNSUPPORTED_CLIENT",
    )

    with (
        patch("services.antigravity_provider.status", new=AsyncMock(return_value="not_signed_in")),
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/usr/local/bin/gemini"),
        patch("services.gemini_cli_provider._gemini_signed_in", return_value=True),
        patch("subprocess.run", return_value=failed_proc),
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
        patch(
            "services.claude_code_provider.complete",
            new=AsyncMock(return_value="Recovered via Claude."),
        ),
        patch("services.chat_providers._resolve_api_key", new=AsyncMock(return_value="")),
    ):
        result = await ai_backend.draft_text_readonly("Draft a reply")

    assert is_gemini_cli_marked_unsupported() is True
    assert result == "Recovered via Claude."


def test_fresh_install_defaults_gemini_migrated_true_and_preserves_later_gemini_choice(tmp_path):
    assert Settings().gemini_default_provider_migrated is True

    settings_file = tmp_path / "settings.json"
    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        store = SettingsStore()
        initial = store.load()
        assert initial["gemini_default_provider_migrated"] is True
        assert initial["default_provider"] == "claude"

        store.update({"default_provider": "gemini"})
        reloaded = store.load()
        assert reloaded["default_provider"] == "gemini"
        assert reloaded["gemini_default_provider_migrated"] is True


@pytest.mark.parametrize(
    "active_fields",
    [
        {"provider": "Google"},
        {"default_model": "gemini-2.5-pro"},
        {"gemini_pathway": "gemini_cli"},
        {"use_gemini_cli": True},
    ],
)
def test_migration_preserves_gemini_when_user_actively_using_google(tmp_path, active_fields):
    settings_file = tmp_path / "settings.json"
    payload = {
        "default_provider": "gemini",
        "features_default_on_migrated": True,
        **active_fields,
    }
    settings_file.write_text(json.dumps(payload), encoding="utf-8")

    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        store = SettingsStore()
        loaded = store.load()

    assert loaded["default_provider"] == "gemini"
    assert loaded["gemini_default_provider_migrated"] is True


def test_migration_skips_files_that_already_have_flag_present(tmp_path):
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "default_provider": "gemini",
                "gemini_default_provider_migrated": False,
                "features_default_on_migrated": True,
            }
        ),
        encoding="utf-8",
    )

    with patch("services.settings_store.SETTINGS_PATH", settings_file):
        store = SettingsStore()
        loaded = store.load()

    assert loaded["default_provider"] == "gemini"
