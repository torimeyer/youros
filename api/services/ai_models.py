"""The AI choices people see in chat, in one place.

``key`` is what the rest of the app stores and compares ("claude",
"gemini"). It names the choice, not the program behind it: Gemini may answer
through Antigravity, Gemini CLI, or an API key. Connectors decide that.

Adding a choice means adding a row here plus its connector.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from services.settings_store import settings_store


@dataclass(frozen=True)
class AiModel:
    key: str
    label: str
    company: str
    aliases: tuple[str, ...]
    # Hidden until it has passed a real conversation, unless "codex" is in the
    # ``preview_models`` setting or YOUROS_PREVIEW_MODELS. Read at startup.
    released: bool = True


ALL_KNOWN: tuple[AiModel, ...] = (
    AiModel("claude", "Claude", "Anthropic", ("claude", "anthropic")),
    AiModel("gemini", "Gemini", "Google", ("gemini", "google", "antigravity")),
    AiModel("codex", "Codex", "OpenAI", ("codex", "openai", "chatgpt"), released=False),
)

_preview = {name.strip().lower() for name in os.environ.get("YOUROS_PREVIEW_MODELS", "").split(",")}
_preview |= {str(name).lower() for name in settings_store.get("preview_models", None) or []}
CHAT_MODELS: tuple[AiModel, ...] = tuple(m for m in ALL_KNOWN if m.released or m.key in _preview)

KEYS: tuple[str, ...] = tuple(m.key for m in CHAT_MODELS)
ALIASES: dict[str, str] = {alias: m.key for m in CHAT_MODELS for alias in m.aliases}
_BY_KEY = {m.key: m for m in ALL_KNOWN}


def label_for(key: str) -> str:
    """Display name for a stored key. Unknown keys are shown capitalized."""
    model = _BY_KEY.get(str(key or "").lower())
    return model.label if model else str(key or "").capitalize()
