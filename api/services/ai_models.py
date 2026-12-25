"""The AI choices people see in chat, in one place.

``key`` is what the rest of the app stores and compares ("claude",
"gemini"). It names the choice, not the program behind it: Gemini may answer
through Antigravity, Gemini CLI, or an API key. Connectors decide that.

Adding a choice means adding a row here plus its connector.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AiModel:
    key: str
    label: str
    company: str
    aliases: tuple[str, ...]


CHAT_MODELS: tuple[AiModel, ...] = (
    AiModel("claude", "Claude", "Anthropic", ("claude", "anthropic")),
    AiModel("gemini", "Gemini", "Google", ("gemini", "google", "antigravity")),
)

KEYS: tuple[str, ...] = tuple(m.key for m in CHAT_MODELS)
ALIASES: dict[str, str] = {alias: m.key for m in CHAT_MODELS for alias in m.aliases}
_BY_KEY = {m.key: m for m in CHAT_MODELS}


def label_for(key: str) -> str:
    """Display name for a stored key. Unknown keys are shown capitalized."""
    model = _BY_KEY.get(str(key or "").lower())
    return model.label if model else str(key or "").capitalize()
