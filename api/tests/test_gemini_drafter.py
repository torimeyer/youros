"""Tests for services.gemini_drafter and services.ai_backend.draft_text_readonly."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_draft_delegates_to_ai_backend_readonly():
    from services import gemini_drafter

    mock_readonly = AsyncMock(return_value="Here is my reply.")
    with patch("services.ai_backend.draft_text_readonly", new=mock_readonly):
        result = await gemini_drafter.draft("Say hi", system="Be brief.")

    assert result == "Here is my reply."
    mock_readonly.assert_awaited_once_with("Say hi", system="Be brief.")


@pytest.mark.asyncio
async def test_draft_text_readonly_uses_claude_subscription_without_tools():
    from services import ai_backend
    from services.settings_store import settings_store

    settings_store.update({
        "default_provider": "claude",
        "default_model": "@claude",
        "chat_backend_preference": "auto",
        "allow_paid_fallback": False,
    })

    complete_mock = AsyncMock(return_value="On it, thanks!")
    with (
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
        patch("services.claude_code_provider.complete", new=complete_mock),
    ):
        text = await ai_backend.draft_text_readonly("Draft a reply", system="Short reply.")

    assert text == "On it, thanks!"
    complete_mock.assert_awaited_once()
    call_kwargs = complete_mock.await_args.kwargs
    assert "tools" not in call_kwargs


@pytest.mark.asyncio
async def test_draft_text_readonly_never_silently_falls_back_to_paid_anthropic_key():
    from services import ai_backend
    from services.settings_store import settings_store

    settings_store.update({
        "default_provider": "claude",
        "default_model": "@claude",
        "chat_backend_preference": "auto",
        "claude_plan_seen": True,
        "allow_paid_fallback": False,
    })

    resolve_key_mock = AsyncMock(return_value="sk-ant-paid-key")
    with (
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
        patch("services.claude_code_provider.complete", new=AsyncMock(return_value=None)),
        patch("services.chat_providers._resolve_api_key", new=resolve_key_mock),
    ):
        with pytest.raises(RuntimeError, match="paid API fallback"):
            await ai_backend.draft_text_readonly("Draft a reply")

    resolve_key_mock.assert_not_called()


@pytest.mark.asyncio
async def test_draft_text_readonly_uses_gemini_antigravity_when_default_provider_is_gemini():
    from services import ai_backend
    from services.settings_store import settings_store

    settings_store.update({
        "default_provider": "gemini",
        "default_model": "@gemini",
        "gemini_pathway": "auto",
        "allow_paid_fallback": False,
    })

    ag_mock = AsyncMock(return_value="Sounds good to me.")
    with (
        patch("services.antigravity_provider.status", new=AsyncMock(return_value="ready")),
        patch("services.antigravity_provider.stream_chat", new=ag_mock),
    ):
        text = await ai_backend.draft_text_readonly("Draft a reply", system="Short reply.")

    assert text == "Sounds good to me."
    ag_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_draft_text_readonly_blocks_paid_gemini_fallback_when_antigravity_exhausted():
    from services import ai_backend, antigravity_provider
    from services.settings_store import settings_store

    settings_store.update({
        "default_provider": "gemini",
        "default_model": "@gemini",
        "gemini_pathway": "auto",
        "gemini_plan_seen": True,
        "allow_paid_fallback": False,
    })

    resolve_key_mock = AsyncMock(return_value="AIza-paid-key")
    with (
        patch("services.antigravity_provider.status", new=AsyncMock(return_value="ready")),
        patch(
            "services.antigravity_provider.stream_chat",
            new=AsyncMock(side_effect=antigravity_provider.AntigravityError("Your Google plan has reached its Gemini limit for now.")),
        ),
        patch("services.chat_providers._resolve_api_key", new=resolve_key_mock),
    ):
        with pytest.raises(RuntimeError, match="Gemini limit"):
            await ai_backend.draft_text_readonly("Draft a reply")

    resolve_key_mock.assert_not_called()


@pytest.mark.asyncio
async def test_draft_text_readonly_raises_when_no_provider_connected():
    from services import ai_backend
    from services.settings_store import settings_store

    settings_store.update({
        "default_provider": "claude",
        "default_model": "@claude",
        "chat_backend_preference": "auto",
        "claude_plan_seen": False,
        "allow_paid_fallback": False,
    })

    with (
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=False)),
        patch("services.claude_code_provider.sign_in_check_failed", return_value=False),
        patch("services.chat_providers._resolve_api_key", new=AsyncMock(return_value="")),
    ):
        with pytest.raises(RuntimeError, match="No AI provider connected"):
            await ai_backend.draft_text_readonly("Say hi")
