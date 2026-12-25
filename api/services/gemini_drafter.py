"""Read-only AI text drafter routed through the user's default AI provider."""

from __future__ import annotations

from services import ai_backend


async def draft(prompt: str, system: str = "") -> str:
    """Draft plain text using the configured default AI provider in read-only mode.

    Raises RuntimeError when no AI provider is connected or when the active
    subscription cannot respond and paid API fallback is disabled.
    """
    return await ai_backend.draft_text_readonly(prompt, system=system)
