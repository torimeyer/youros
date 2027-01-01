"""Shared AI backend selection for all non-chat AI calls in myOS.

The ``chat_backend_preference`` setting governs EVERY AI call, not just chat.
This module centralises the routing decision so the seven non-chat routers
(specs, adventures, tasks, transcripts, onboarding, narrative, beautify) do
not each re-implement the logic, and provides ``draft_text_readonly`` for
strictly tool-free text drafting (such as Slack reply drafts) using the
user's configured default AI provider without silent paid API fallback.

Resolution order for get_ai_client (matches _resolve_chat_backend):
  "claude_code"    -> subscription path (Claude CLI), ignoring API key
  "anthropic_api"  -> API-key path, regardless of CLI availability
  "auto" (default) -> CLI when signed in; the key only when it is the sole
                      sign-in or the person allowed it to step in
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-6"
_DEFAULT_GEMINI_API_MODEL = "gemini-2.5-flash"

_GEMINI_DENY_ALL_POLICY_TOML = """# Strict tool-free admin policy for read-only text drafting.
[[rule]]
toolName = [
  "read_file",
  "read_many_files",
  "grep_search",
  "glob",
  "list_directory",
  "write_file",
  "replace",
  "run_shell_command",
  "save_memory",
  "exit_plan_mode",
  "write_todos",
  "web_fetch",
  "google_web_search"
]
decision = "deny"
priority = 200
denyMessage = "Tools are disabled during read-only text drafting."
"""


async def resolve_ai_backend(resolve_key: Any = None) -> dict:
    """Return ``{"kind": str, "api_key": str}`` for the configured backend.

    Background work follows the same choice as chat replies: a subscription
    is used first, and a paid key only when it is the person's sole sign-in,
    they picked it, or they allowed it to step in.

    ``kind`` is one of ``"claude_code"`` or ``"anthropic_api"``.
    ``api_key`` is the resolved Anthropic key (empty string when
    ``kind == "claude_code"``).
    """
    from services import chat_providers

    if await chat_providers._resolve_chat_backend() == "claude_code":
        return {"kind": "claude_code", "api_key": ""}
    # An empty key means "no backend": get_ai_client() then returns None.
    lookup = resolve_key or chat_providers._resolve_api_key
    return {"kind": "anthropic_api", "api_key": await lookup("anthropic_api_key")}


# ---------------------------------------------------------------------------
# Duck-typed Claude CLI client
# ---------------------------------------------------------------------------


class _FakeBlock:
    """Minimal text-block object compatible with Anthropic API blocks."""

    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


class _FakeResponse:
    """Minimal anthropic.Message-compatible object for CLI-based responses."""

    def __init__(self, text: str) -> None:
        self.content = [_FakeBlock(text)]


class _FakeMessages:
    """Async ``.messages.create()`` adapter that routes through the Claude CLI."""

    async def create(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: list[dict],
        system: Any = None,
        **kwargs: Any,
    ) -> _FakeResponse:
        from services import claude_code_provider

        system_str: Optional[str] = None
        if isinstance(system, str):
            system_str = system
        elif isinstance(system, list):
            parts = [
                b.get("text", "")
                for b in system
                if isinstance(b, dict) and b.get("type") == "text"
            ]
            system_str = "\n".join(parts) if parts else None

        text = await claude_code_provider.complete(
            messages=messages,
            system=system_str,
            model=model,
            max_tokens=max_tokens,
        )
        return _FakeResponse(text or "")


class ClaudeCliClient:
    """Anthropic-client-shaped object routing through the local Claude CLI.

    Drop-in replacement for ``anthropic.AsyncAnthropic`` for non-streaming
    message calls. Only ``.messages.create()`` is implemented.
    """

    def __init__(self) -> None:
        self.messages = _FakeMessages()


# ---------------------------------------------------------------------------
# Public client helper
# ---------------------------------------------------------------------------


async def get_ai_client(resolve_key: Any = None) -> Optional[Any]:
    """Return a client for AI calls, or None when no backend is reachable.

    ``resolve_key`` lets a caller supply its own key lookup.
    """
    backend = await resolve_ai_backend(resolve_key)

    if backend["kind"] == "claude_code":
        return ClaudeCliClient()

    if backend["api_key"]:
        import anthropic

        return anthropic.AsyncAnthropic(api_key=backend["api_key"])

    return None


# ---------------------------------------------------------------------------
# Read-only, tool-free default-provider text drafter (no silent paid fallback)
# ---------------------------------------------------------------------------


class _NullWebSocket:
    """No-op WebSocket sink used to collect single-shot Antigravity text replies."""

    async def send_json(self, payload: dict) -> None:
        return None


def _resolve_default_provider_kind() -> str:
    """Resolve 'gemini' or 'claude' from settings_store (or YOUROS_RUNTIME override)."""
    from services.settings_store import settings_store

    env_runtime = os.environ.get("YOUROS_RUNTIME", "").strip().lower()
    if env_runtime in ("gemini", "claude"):
        return env_runtime

    default_provider = str(settings_store.get("default_provider", "") or "").strip().lower()
    provider_label = str(settings_store.get("provider", "") or "").strip().lower()
    default_model = str(settings_store.get("default_model", "") or "").strip().lower()

    if default_provider == "gemini" or "gemini" in provider_label or "gemini" in default_model:
        return "gemini"
    return "claude"


async def _complete_anthropic_api_readonly(
    api_key: str,
    prompt: str,
    system: str,
    model: str,
    max_tokens: int,
) -> str:
    """One-shot Anthropic API call with zero tools."""
    import anthropic

    client = anthropic.AsyncAnthropic(api_key=api_key)
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if system:
        kwargs["system"] = system
    response = await client.messages.create(**kwargs)
    parts: list[str] = []
    for block in response.content or []:
        if getattr(block, "type", "") == "text":
            parts.append(str(getattr(block, "text", "") or ""))
    text = "".join(parts).strip()
    if not text:
        raise RuntimeError("Claude returned an empty draft. Please try again.")
    return text


async def _complete_gemini_cli_readonly(
    gemini_bin: str,
    prompt: str,
    system: str,
    model: Optional[str],
) -> Optional[str]:
    """One-shot Gemini CLI call in an isolated empty directory with every tool denied."""
    from services import gemini_cli_provider
    from services.chat_programs import empty_folder

    work_dir: Path = empty_folder("gemini-readonly-draft")
    policy_path = work_dir / "deny-all-tools.toml"
    if not policy_path.exists():
        policy_path.write_text(_GEMINI_DENY_ALL_POLICY_TOML, encoding="utf-8")

    combined_prompt = f"System: {system}\n\nUser: {prompt}" if system else prompt
    args: list[str] = [
        gemini_bin,
        "-p",
        combined_prompt,
        "--output-format",
        "text",
        "--approval-mode",
        "plan",
        "--admin-policy",
        str(policy_path),
    ]
    resolved_cli_model = gemini_cli_provider.resolve_gemini_cli_model(model)
    if resolved_cli_model:
        args.extend(["-m", resolved_cli_model])

    env = gemini_cli_provider._build_subprocess_env(api_key=None)
    try:
        res = await asyncio.to_thread(
            lambda: subprocess.run(
                args,
                capture_output=True,
                timeout=45,
                env=env,
                cwd=str(work_dir),
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("gemini_cli readonly draft failed: %s", exc)
        return None

    if res.returncode != 0:
        err_text = res.stderr.decode("utf-8", errors="replace").strip() if res.stderr else ""
        out_text = res.stdout.decode("utf-8", errors="replace").strip() if res.stdout else ""
        combined = f"{out_text}\n{err_text}".strip()
        if gemini_cli_provider.is_gemini_cli_unsupported_error(combined):
            gemini_cli_provider.mark_gemini_cli_unsupported(combined)
            logger.warning(
                "gemini_cli readonly draft failed: %s",
                gemini_cli_provider.GEMINI_CLI_UNSUPPORTED_MESSAGE,
            )
        else:
            logger.warning("gemini_cli readonly draft exited %d", res.returncode)
        return None
    out = res.stdout.decode("utf-8", errors="replace").strip()
    return out or None


async def _complete_gemini_api_readonly(
    api_key: str,
    prompt: str,
    system: str,
    model: str,
    max_tokens: int,
) -> str:
    """One-shot Google GenAI API call with zero tools."""
    from google import genai

    resolved_model = (
        model
        if model and model.lower().startswith("gemini-")
        else os.environ.get("MYOS_GEMINI_MODEL", "").strip() or _DEFAULT_GEMINI_API_MODEL
    )

    def _call() -> str:
        client = genai.Client(api_key=api_key)
        cfg = genai.types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max_tokens,
        )
        resp = client.models.generate_content(
            model=resolved_model,
            contents=prompt,
            config=cfg,
        )
        return str(getattr(resp, "text", "") or "").strip()

    text = await asyncio.to_thread(_call)
    if not text:
        raise RuntimeError("Gemini returned an empty draft. Please try again.")
    return text


async def _draft_claude_readonly(
    prompt: str,
    system: str,
    max_tokens: int,
    allow_paid_fallback: bool,
) -> str:
    from services import claude_code_provider
    from services.chat_providers import _resolve_api_key, _subscription_chosen
    from services.settings_store import settings_store

    pref = str(settings_store.get("chat_backend_preference", "auto") or "auto").strip().lower()
    pathway = str(settings_store.get("claude_pathway", "auto") or "auto").strip().lower()
    if _subscription_chosen():
        pref, pathway = "claude_code", "claude_plan"
    raw_model = str(settings_store.get("claude_model", "") or "").strip()
    model = raw_model if raw_model.startswith("claude-") else _DEFAULT_CLAUDE_MODEL

    if pref == "anthropic_api" or pathway == "api_key":
        api_key = await _resolve_api_key("anthropic_api_key")
        if not api_key:
            raise RuntimeError("No AI provider connected: Anthropic API key is not connected.")
        return await _complete_anthropic_api_readonly(api_key, prompt, system, model, max_tokens)

    if pref == "claude_code" or pathway == "claude_plan":
        if not await claude_code_provider.is_claude_code_available():
            raise RuntimeError("No AI provider connected: Claude subscription is not connected.")
        text = await claude_code_provider.complete(
            messages=[{"role": "user", "content": prompt}],
            system=system or None,
            model=model,
            max_tokens=max_tokens,
        )
        if not text or not text.strip():
            raise RuntimeError(
                "Your Claude subscription could not respond or reached its limit, and paid API fallback is off."
            )
        return text.strip()

    # auto: prefer signed-in Claude subscription first.
    if await claude_code_provider.is_claude_code_available():
        text = await claude_code_provider.complete(
            messages=[{"role": "user", "content": prompt}],
            system=system or None,
            model=model,
            max_tokens=max_tokens,
        )
        if text and text.strip():
            return text.strip()
        if not allow_paid_fallback:
            raise RuntimeError(
                "Your Claude subscription could not respond or reached its limit, and paid API fallback is off."
            )

    sign_in_failed = bool(
        hasattr(claude_code_provider, "sign_in_check_failed")
        and claude_code_provider.sign_in_check_failed()
    )
    plan_seen = bool(settings_store.get("claude_plan_seen", False))
    if (plan_seen or sign_in_failed) and not allow_paid_fallback:
        raise RuntimeError(
            "Your Claude subscription is signed out or unavailable, and paid API fallback is off."
        )

    api_key = await _resolve_api_key("anthropic_api_key")
    if api_key:
        return await _complete_anthropic_api_readonly(api_key, prompt, system, model, max_tokens)

    raise RuntimeError("No AI provider connected: AI account not connected.")


async def _try_claude_fallback_when_gemini_unsupported(
    prompt: str,
    system: str,
    max_tokens: int,
    allow_paid_fallback: bool,
) -> Optional[str]:
    """Fall back to Claude when Gemini CLI is marked unsupported and Claude is ready."""
    from services import claude_code_provider
    from services.chat_providers import _resolve_api_key, _subscription_chosen
    from services.settings_store import settings_store

    pref = str(settings_store.get("chat_backend_preference", "auto") or "auto").strip().lower()
    pathway = str(settings_store.get("claude_pathway", "auto") or "auto").strip().lower()
    if _subscription_chosen():
        pref, pathway = "claude_code", "claude_plan"

    claude_ready = False
    if pref == "anthropic_api" or pathway == "api_key":
        claude_ready = bool(await _resolve_api_key("anthropic_api_key"))
    elif pref == "claude_code" or pathway == "claude_plan":
        claude_ready = await claude_code_provider.is_claude_code_available()
    else:
        if await claude_code_provider.is_claude_code_available():
            claude_ready = True
        elif allow_paid_fallback or not bool(settings_store.get("claude_plan_seen", False)):
            claude_ready = bool(await _resolve_api_key("anthropic_api_key"))

    if not claude_ready:
        return None

    return await _draft_claude_readonly(
        prompt=prompt,
        system=system,
        max_tokens=max_tokens,
        allow_paid_fallback=allow_paid_fallback,
    )


async def _draft_gemini_readonly(
    prompt: str,
    system: str,
    max_tokens: int,
    allow_paid_fallback: bool,
) -> str:
    from services import antigravity_provider, gemini_cli_provider
    from services.chat_providers import _resolve_api_key
    from services.settings_store import settings_store

    pathway = str(settings_store.get("gemini_pathway", "auto") or "auto").strip().lower()
    chosen_model = str(settings_store.get("gemini_model", "") or "").strip() or None
    messages = [{"role": "user", "content": prompt}]

    if pathway == "api_key":
        api_key = await _resolve_api_key("gemini_api_key")
        if not api_key:
            raise RuntimeError("No AI provider connected: Gemini API key is not connected.")
        return await _complete_gemini_api_readonly(
            api_key, prompt, system, chosen_model or _DEFAULT_GEMINI_API_MODEL, max_tokens
        )

    if pathway == "antigravity":
        if await antigravity_provider.status() != "ready":
            raise RuntimeError("No AI provider connected: Antigravity is not connected.")
        try:
            reply = await antigravity_provider.stream_chat(
                messages,
                _NullWebSocket(),
                system_prompt=system or None,
                tab_id="",
                model=chosen_model,
                use_tools=False,
            )
        except antigravity_provider.AntigravityError as exc:
            raise RuntimeError(str(exc)) from exc
        if not reply or not reply.strip():
            raise RuntimeError("Gemini returned an empty draft. Please try again.")
        return reply.strip()

    if pathway == "gemini_cli":
        if gemini_cli_provider.is_gemini_cli_marked_unsupported():
            fallback = await _try_claude_fallback_when_gemini_unsupported(
                prompt, system, max_tokens, allow_paid_fallback
            )
            if fallback is not None:
                return fallback
            raise RuntimeError(gemini_cli_provider.GEMINI_CLI_UNSUPPORTED_MESSAGE)
        gemini_bin = gemini_cli_provider._find_gemini_binary()
        if not gemini_bin or not gemini_cli_provider._gemini_signed_in():
            raise RuntimeError("No AI provider connected: Gemini CLI is not connected.")
        text = await _complete_gemini_cli_readonly(gemini_bin, prompt, system, chosen_model)
        if not text:
            if gemini_cli_provider.is_gemini_cli_marked_unsupported():
                fallback = await _try_claude_fallback_when_gemini_unsupported(
                    prompt, system, max_tokens, allow_paid_fallback
                )
                if fallback is not None:
                    return fallback
                raise RuntimeError(gemini_cli_provider.GEMINI_CLI_UNSUPPORTED_MESSAGE)
            raise RuntimeError(
                "Your Gemini CLI subscription could not respond or reached its limit, and paid API fallback is off."
            )
        return text

    # auto: 1) Antigravity Google plan, 2) signed-in Gemini CLI, 3) Claude fallback if Gemini CLI unsupported, 4) API key.
    ag_status = await antigravity_provider.status()
    if ag_status == "ready":
        try:
            reply = await antigravity_provider.stream_chat(
                messages,
                _NullWebSocket(),
                system_prompt=system or None,
                tab_id="",
                model=chosen_model,
                use_tools=False,
            )
            if reply and reply.strip():
                return reply.strip()
        except antigravity_provider.AntigravityError as exc:
            if not allow_paid_fallback:
                raise RuntimeError(str(exc)) from exc

    gemini_bin = gemini_cli_provider._find_gemini_binary()
    if (
        gemini_bin
        and gemini_cli_provider._gemini_signed_in()
        and not gemini_cli_provider.is_gemini_cli_marked_unsupported()
    ):
        text = await _complete_gemini_cli_readonly(gemini_bin, prompt, system, chosen_model)
        if text:
            return text
        if gemini_cli_provider.is_gemini_cli_marked_unsupported():
            fallback = await _try_claude_fallback_when_gemini_unsupported(
                prompt, system, max_tokens, allow_paid_fallback
            )
            if fallback is not None:
                return fallback
            if not allow_paid_fallback:
                raise RuntimeError(gemini_cli_provider.GEMINI_CLI_UNSUPPORTED_MESSAGE)
        elif not allow_paid_fallback:
            raise RuntimeError(
                "Your Gemini subscription could not respond or reached its limit, and paid API fallback is off."
            )

    if gemini_cli_provider.is_gemini_cli_marked_unsupported():
        fallback = await _try_claude_fallback_when_gemini_unsupported(
            prompt, system, max_tokens, allow_paid_fallback
        )
        if fallback is not None:
            return fallback

    if bool(settings_store.get("gemini_plan_seen", False)) and not allow_paid_fallback:
        raise RuntimeError(
            "Your Google Gemini plan is signed out or unavailable, and paid API fallback is off."
        )

    api_key = await _resolve_api_key("gemini_api_key")
    if api_key:
        return await _complete_gemini_api_readonly(
            api_key, prompt, system, chosen_model or _DEFAULT_GEMINI_API_MODEL, max_tokens
        )

    raise RuntimeError("No AI provider connected: AI account not connected.")


async def draft_text_readonly(
    prompt: str,
    system: str = "",
    max_tokens: int = 512,
) -> str:
    """Draft plain text using the user's configured default AI provider with zero tools.

    Enforces strict read-only generation (no shell, filesystem, MCP, or external
    write tools) and honors ``allow_paid_fallback = False`` by default so an
    exhausted or signed-out subscription never silently bills a paid API key.
    """
    from services.settings_store import settings_store

    allow_paid_fallback = settings_store.get("allow_paid_fallback", False) is True
    provider = _resolve_default_provider_kind()

    if provider == "gemini":
        return await _draft_gemini_readonly(
            prompt=prompt,
            system=system,
            max_tokens=max_tokens,
            allow_paid_fallback=allow_paid_fallback,
        )

    return await _draft_claude_readonly(
        prompt=prompt,
        system=system,
        max_tokens=max_tokens,
        allow_paid_fallback=allow_paid_fallback,
    )
