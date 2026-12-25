"""Which AIs a chat can use right now, and connecting a ChatGPT plan."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from services import (
    ai_models, antigravity_provider, chatgpt_sign_in, claude_code_provider, codex_provider,
    gemini_cli_provider,
)
from services.chat_providers import _resolve_api_key

router = APIRouter()


async def _claude() -> str:
    if await claude_code_provider.is_claude_code_available() or await _resolve_api_key("anthropic_api_key"):
        return "ready"
    return "needs_sign_in"


async def _gemini() -> str:
    state = await antigravity_provider.status()
    if state == "ready":
        return state
    # Other ways in still count: a key, or a company's Gemini CLI sign-in.
    if await _resolve_api_key("gemini_api_key") or await gemini_cli_provider.is_gemini_cli_available():
        return "ready"
    return state


async def _codex() -> str:
    return (await codex_provider.status())["state"]


_CHECKS = {"claude": _claude, "gemini": _gemini, "codex": _codex}


async def model_states() -> dict[str, str]:
    async def check(key: str) -> str:
        try:
            return await _CHECKS[key]()
        except Exception:
            return "unknown"

    return dict(zip(ai_models.KEYS, await asyncio.gather(*(check(k) for k in ai_models.KEYS))))


@router.get("/chat/models")
async def chat_models():
    states = await model_states()
    return {"models": [
        {"key": m.key, "label": m.label, "company": m.company, "state": states[m.key]}
        for m in ai_models.CHAT_MODELS
    ]}


@router.get("/chatgpt/status")
async def chatgpt_status():
    return await codex_provider.status()


@router.post("/chatgpt/sign-in")
async def chatgpt_begin():
    """Return the ChatGPT address to open. The answer comes back to this computer."""
    try:
        return {"url": await chatgpt_sign_in.begin()}
    except OSError as exc:
        raise HTTPException(status_code=500, detail="yourOS could not start the sign-in. Please try again.") from exc


@router.post("/chatgpt/sign-out")
async def chatgpt_end():
    await codex_provider.close_all()
    return {"confirmed": await chatgpt_sign_in.sign_out()}
