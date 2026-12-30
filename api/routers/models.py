"""Expose the list of Anthropic chat models to the frontend.

The Settings page fetches from ``/api/models/anthropic`` at mount time
and uses the response to populate its model dropdown. The list itself
lives in ``services.anthropic_models`` so a single edit there updates
both the backend defaults and the UI.
"""

from fastapi import APIRouter

from services import antigravity_provider
from services.anthropic_models import (
    ANTHROPIC_MODELS,
    DEFAULT_ANTHROPIC_MODEL,
    list_models,
)
from services.codex_models import (
    FALLBACK_CODEX_MODELS,
    default_codex_model,
    list_codex_models,
)
from services.gemini_models import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_CLI_ALIASES,
    GEMINI_MODELS,
    format_antigravity_model_label,
    get_gemini_catalog_with_default,
    list_gemini_models,
)

router = APIRouter(tags=["models"])


CLAUDE_PATHWAYS = [
    {"id": "auto", "label": "Auto (Claude plan first)"},
    {"id": "claude_plan", "label": "Claude plan"},
    {"id": "api_key", "label": "API key (paid)"},
]

GEMINI_PATHWAYS = [
    {"id": "auto", "label": "Auto (Google plan first)"},
    {"id": "antigravity", "label": "Google plan"},
    {"id": "gemini_cli", "label": "Gemini CLI"},
    {"id": "api_key", "label": "API key (paid)"},
]

CODEX_PATHWAYS = [
    {"id": "chatgpt_plan", "label": "ChatGPT plan"},
]


@router.get("/models/anthropic")
async def get_anthropic_models():
    """Return the currently offered Anthropic models."""
    return {
        "models": list_models(),
        "default": DEFAULT_ANTHROPIC_MODEL,
    }


@router.get("/models/gemini")
async def get_gemini_models():
    """Return live Antigravity Gemini models (when available) plus Gemini CLI models and aliases."""
    gemini_models, gemini_default = await get_gemini_catalog_with_default()
    return {
        "models": gemini_models,
        "aliases": list(GEMINI_CLI_ALIASES),
        "default": gemini_default,
    }


@router.get("/models/codex")
async def get_codex_models():
    """Return the chat-capable Codex models and default."""
    return {
        "models": list_codex_models(),
        "default": default_codex_model(),
    }


@router.get("/models/chat-options")
async def get_chat_model_options():
    """Return a unified payload of models, defaults, and pathways for all chat providers."""
    gemini_models, gemini_default = await get_gemini_catalog_with_default()
    ag_default = antigravity_provider.DEFAULT_MODEL
    if ag_default and not any(m.get("id") == ag_default for m in gemini_models):
        gemini_models.append({
            "id": ag_default,
            "label": format_antigravity_model_label(ag_default) or "Gemini Neon (Google plan)",
            "tier": "plan",
        })

    return {
        "claude": {
            "models": list_models(),
            "default": DEFAULT_ANTHROPIC_MODEL,
            "pathways": [dict(p) for p in CLAUDE_PATHWAYS],
        },
        "gemini": {
            "models": gemini_models,
            "default": gemini_default,
            "pathways": [dict(p) for p in GEMINI_PATHWAYS],
        },
        "codex": {
            "models": list_codex_models(),
            "default": default_codex_model(),
            "pathways": [dict(p) for p in CODEX_PATHWAYS],
        },
    }


# Exported so main.py can reference the constant without reaching into services.
__all__ = [
    "router",
    "ANTHROPIC_MODELS",
    "DEFAULT_ANTHROPIC_MODEL",
    "GEMINI_MODELS",
    "GEMINI_CLI_ALIASES",
    "DEFAULT_GEMINI_MODEL",
    "FALLBACK_CODEX_MODELS",
]
