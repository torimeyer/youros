"""Background jobs use the same Claude account the person chose for chat."""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

API = Path(__file__).resolve().parent.parent

# The only files allowed to open a paid Claude connection themselves.
MAY_OPEN_PAID_CLIENT = {
    "services/ai_backend.py",
    "services/chat_providers.py",
    "services/template_matcher.py",  # handed a key by chat_providers, empty on a plan
    "services/briefing.py",  # key comes from resolve_ai_backend
    "services/meeting_prep.py",  # key comes from resolve_ai_backend
}


def test_no_new_file_opens_a_paid_claude_connection():
    opens = re.compile(r"\b_?anthropic\.(Async)?Anthropic\(")
    found = {
        str(p.relative_to(API))
        for folder in ("routers", "services")
        for p in (API / folder).rglob("*.py")
        if opens.search(p.read_text(encoding="utf-8"))
    }
    assert found <= MAY_OPEN_PAID_CLIENT, (
        "Use services.ai_backend.get_ai_client() so a subscription is never billed: "
        f"{sorted(found - MAY_OPEN_PAID_CLIENT)}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["claude_code", "auto"])
async def test_a_subscription_never_looks_up_the_paid_key(choice):
    from services import ai_backend, chat_providers

    key = AsyncMock(return_value="sk-test")
    with (
        patch.object(chat_providers.settings_store, "get", side_effect=lambda k, d=None: choice if k == "chat_backend_preference" else d),
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
        patch.object(chat_providers.settings_store, "update"),
    ):
        client = await ai_backend.get_ai_client(key)
    assert isinstance(client, ai_backend.ClaudeCliClient)
    key.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_key_still_works_when_it_is_the_choice():
    from services import ai_backend, chat_providers

    with patch.object(
        chat_providers.settings_store, "get",
        side_effect=lambda k, d=None: "anthropic_api" if k == "chat_backend_preference" else d,
    ):
        backend = await ai_backend.resolve_ai_backend(AsyncMock(return_value="sk-test"))
    assert backend == {"kind": "anthropic_api", "api_key": "sk-test"}
