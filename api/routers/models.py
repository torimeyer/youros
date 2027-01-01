"""Expose the list of Anthropic chat models to the frontend.

The Settings page fetches from ``/api/models/anthropic`` at mount time
and uses the response to populate its model dropdown. The list itself
lives in ``services.anthropic_models`` so a single edit there updates
both the backend defaults and the UI.
"""

import asyncio
from typing import Any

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
    discover_antigravity_claude_models,
    format_antigravity_model_label,
    get_gemini_catalog_with_default,
    is_antigravity_only_model,
    list_gemini_models,
)

router = APIRouter(tags=["models"])


CLAUDE_PATHWAYS = [
    {"id": "auto", "label": "Auto"},
    {"id": "claude_plan", "label": "Claude plan"},
    {"id": "google_plan", "label": "Google plan"},
    {"id": "api_key", "label": "API key"},
]

GEMINI_PATHWAYS = [
    {"id": "auto", "label": "Auto"},
    {"id": "antigravity", "label": "Google plan"},
    {"id": "gemini_cli", "label": "Gemini CLI"},
    {"id": "api_key", "label": "API key"},
]

CODEX_PATHWAYS = [
    {"id": "chatgpt_plan", "label": "ChatGPT plan"},
]


async def _detect_pathway_connections() -> dict[str, bool]:
    """Check which AI accounts are currently connected using existing provider checks."""
    from services import claude_code_provider, codex_provider, gemini_cli_provider
    from services.chat_providers import _resolve_api_key

    async def _safe_bool(coro) -> bool:
        try:
            return bool(await coro)
        except Exception:
            return False

    async def _safe_antigravity() -> bool:
        try:
            return (await antigravity_provider.status()) == "ready"
        except Exception:
            return False

    async def _safe_codex() -> bool:
        try:
            info = await codex_provider.status()
            return isinstance(info, dict) and info.get("state") == "ready"
        except Exception:
            return False

    (
        claude_plan_ok,
        antigravity_ok,
        gemini_cli_ok,
        anthropic_api_ok,
        gemini_api_ok,
        codex_ok,
    ) = await asyncio.gather(
        _safe_bool(claude_code_provider.is_claude_code_available()),
        _safe_antigravity(),
        _safe_bool(gemini_cli_provider.is_gemini_cli_available()),
        _safe_bool(_resolve_api_key("anthropic_api_key")),
        _safe_bool(_resolve_api_key("gemini_api_key")),
        _safe_codex(),
    )
    return {
        "claude_plan": claude_plan_ok,
        "antigravity": antigravity_ok,
        "gemini_cli": gemini_cli_ok,
        "anthropic_api": anthropic_api_ok,
        "gemini_api": gemini_api_ok,
        "codex": codex_ok,
    }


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
    """Return a unified payload of models, defaults, accounts, and connected pathways."""
    (gemini_models, gemini_default), ag_claude_models, connections = await asyncio.gather(
        get_gemini_catalog_with_default(),
        discover_antigravity_claude_models(),
        _detect_pathway_connections(),
    )

    ag_default = antigravity_provider.DEFAULT_MODEL
    if ag_default and not any(m.get("id") == ag_default for m in gemini_models):
        gemini_models.append({
            "id": ag_default,
            "label": format_antigravity_model_label(ag_default) or "Gemini Neon (Google plan)",
            "tier": "plan",
        })

    tagged_gemini_models: list[dict[str, Any]] = []
    for item in gemini_models:
        model_dict: dict[str, Any] = dict(item)
        if is_antigravity_only_model(model_dict.get("id")) or model_dict.get("tier") == "plan":
            model_dict["accounts"] = ["antigravity"]
        else:
            model_dict["accounts"] = ["gemini_cli", "api_key"]
        tagged_gemini_models.append(model_dict)

    tagged_claude_models: list[dict[str, Any]] = [
        {**dict(item), "accounts": ["claude_plan", "api_key"]}
        for item in list_models()
    ]
    seen_claude_ids = {m["id"] for m in tagged_claude_models}
    for item in ag_claude_models:
        if item["id"] in seen_claude_ids:
            continue
        seen_claude_ids.add(item["id"])
        tagged_claude_models.append({**dict(item), "accounts": ["google_plan"]})

    tagged_codex_models: list[dict[str, Any]] = [
        {**dict(item), "accounts": ["chatgpt_plan"]}
        for item in list_codex_models()
    ]

    claude_any_connected = (
        connections["claude_plan"]
        or connections["antigravity"]
        or connections["anthropic_api"]
    )
    claude_pathway_connected = {
        "auto": claude_any_connected,
        "claude_plan": connections["claude_plan"],
        "google_plan": connections["antigravity"],
        "api_key": connections["anthropic_api"],
    }

    gemini_any_connected = (
        connections["antigravity"]
        or connections["gemini_cli"]
        or connections["gemini_api"]
    )
    gemini_pathway_connected = {
        "auto": gemini_any_connected,
        "antigravity": connections["antigravity"],
        "gemini_cli": connections["gemini_cli"],
        "api_key": connections["gemini_api"],
    }

    codex_pathway_connected = {
        "chatgpt_plan": connections["codex"],
    }

    from services.settings_store import settings_store

    auto_paid_fallback_allowed = settings_store.get("allow_paid_fallback", False) is True
    claude_plan_seen = bool(settings_store.get("claude_plan_seen", False))

    return {
        "claude": {
            "models": tagged_claude_models,
            "default": DEFAULT_ANTHROPIC_MODEL,
            "pathways": [
                {**dict(p), "connected": claude_pathway_connected[p["id"]]}
                for p in CLAUDE_PATHWAYS
            ],
            "auto_paid_fallback_allowed": auto_paid_fallback_allowed,
            "claude_plan_seen": claude_plan_seen,
        },
        "gemini": {
            "models": tagged_gemini_models,
            "default": gemini_default,
            "pathways": [
                {**dict(p), "connected": gemini_pathway_connected[p["id"]]}
                for p in GEMINI_PATHWAYS
            ],
        },
        "codex": {
            "models": tagged_codex_models,
            "default": default_codex_model(),
            "pathways": [
                {**dict(p), "connected": codex_pathway_connected[p["id"]]}
                for p in CODEX_PATHWAYS
            ],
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
