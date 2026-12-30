"""Single source of truth for Gemini CLI models, short aliases, and live Antigravity models.

``GEMINI_MODELS`` contains the Gemini CLI / API verified model catalog so every
identifier and short alias passes Gemini CLI validation on spawn and chat turns.

When Google Antigravity (``agy``) is installed and signed in, this module also
discovers live Google plan Gemini models (such as Gemini Neon, Carbon, Helium,
and Hydrogen) by running ``agy models`` with an in-memory TTL cache and timeout,
filtering out non-Gemini (``claude-*``) and orchestrator entries.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Dict, List, Optional

logger = logging.getLogger("myos.models.gemini")


GEMINI_MODELS: List[Dict[str, str]] = [
    {
        "id": "gemini-3.1-pro",
        "label": "Gemini 3.1 Pro",
        "tier": "pro",
        "alias": "pro",
    },
    {
        "id": "gemini-3.5-flash",
        "label": "Gemini 3.5 Flash",
        "tier": "flash",
        "alias": "flash",
    },
    {
        "id": "gemini-3.1-flash-lite",
        "label": "Gemini 3.1 Flash Lite",
        "tier": "flash-lite",
        "alias": "flash-lite",
    },
    {
        "id": "gemini-2.5-pro",
        "label": "Gemini 2.5 Pro",
        "tier": "pro",
        "alias": "pro",
    },
    {
        "id": "gemini-2.5-flash",
        "label": "Gemini 2.5 Flash",
        "tier": "flash",
        "alias": "flash",
    },
]

GEMINI_CLI_ALIASES: List[str] = ["auto", "pro", "flash", "flash-lite"]

DEFAULT_GEMINI_MODEL: str = "gemini-3.1-pro"
DEFAULT_ANTIGRAVITY_GEMINI_MODEL: str = "gemini-4-neon-high"

_ANTIGRAVITY_MODELS_CACHE_TTL_S: float = 300.0
_ANTIGRAVITY_MODELS_RETRY_TTL_S: float = 30.0
_ANTIGRAVITY_MODELS_TIMEOUT_S: float = 8.0

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SAFE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

_ANTIGRAVITY_ONLY_MODEL_PREFIXES = (
    "gemini-4-neon-",
    "gemini-4-carbon-",
    "gemini-helium-",
    "gemini-4-hydrogen-",
)

_ANTIGRAVITY_FAMILY_NAMES = {
    "gemini-4-neon": "Gemini Neon",
    "gemini-4-carbon": "Gemini Carbon",
    "gemini-helium": "Gemini Helium",
    "gemini-4-hydrogen": "Gemini Hydrogen",
}

_ANTIGRAVITY_TIER_NAMES = {
    "xhigh": "XHigh",
    "high": "High",
    "medium": "Medium",
    "low": "Low",
}

_ag_models_cache: Optional[List[Dict[str, str]]] = None
_ag_models_cache_until: float = 0.0
_ag_models_cache_program: str = ""
_ag_models_lock: Optional[asyncio.Lock] = None
_ag_models_lock_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_discovery_lock() -> asyncio.Lock:
    """Return an asyncio.Lock bound to the current running event loop."""
    global _ag_models_lock, _ag_models_lock_loop
    loop = asyncio.get_running_loop()
    if _ag_models_lock is None or _ag_models_lock_loop is not loop:
        _ag_models_lock = asyncio.Lock()
        _ag_models_lock_loop = loop
    return _ag_models_lock


def is_antigravity_only_model(model_id: Optional[str]) -> bool:
    """Return True if ``model_id`` is an Antigravity-only Gemini model identifier."""
    if not isinstance(model_id, str):
        return False
    cleaned = model_id.strip().lower()
    if not cleaned:
        return False
    return any(cleaned.startswith(prefix) for prefix in _ANTIGRAVITY_ONLY_MODEL_PREFIXES)


def format_antigravity_model_label(model_id: Optional[str]) -> Optional[str]:
    """Format a known Antigravity Gemini model ID cleanly even when the model cache is cold."""
    if not isinstance(model_id, str):
        return None
    cleaned = model_id.strip().lower()
    if not cleaned:
        return None
    for prefix, family_label in _ANTIGRAVITY_FAMILY_NAMES.items():
        if cleaned == prefix:
            return f"{family_label} (Google plan)"
        if cleaned.startswith(prefix + "-"):
            suffix = cleaned[len(prefix) + 1:]
            tier_label = _ANTIGRAVITY_TIER_NAMES.get(suffix, suffix.replace("-", " ").title())
            return f"{family_label} ({tier_label})"
    return None


def list_gemini_models() -> List[Dict[str, str]]:
    """Return a copy of the Gemini CLI model list so callers cannot mutate module state."""
    return [dict(m) for m in GEMINI_MODELS]


def clear_antigravity_models_cache() -> None:
    """Clear the cached Antigravity model list (used in tests and manual refresh)."""
    global _ag_models_cache, _ag_models_cache_until, _ag_models_cache_program
    _ag_models_cache = None
    _ag_models_cache_until = 0.0
    _ag_models_cache_program = ""


def parse_antigravity_models_output(raw_output: str) -> List[Dict[str, str]]:
    """Parse ``agy models`` stdout into Gemini model option dicts.

    Keeps only ``gemini-*`` chat models (for example Neon, Carbon, Helium, and
    Hydrogen). Excludes ``claude-*`` entries so Claude models never duplicate
    inside the Gemini picker, and excludes ``orchestrator`` models.
    """
    if not raw_output:
        return []
    models: List[Dict[str, str]] = []
    seen: set[str] = set()
    for raw_line in raw_output.splitlines():
        # Strip ANSI escapes and any carriage-return spinner prefix.
        cleaned = _ANSI_ESCAPE_RE.sub("", raw_line)
        if "\r" in cleaned:
            cleaned = cleaned.rsplit("\r", 1)[-1]
        cleaned = cleaned.strip()
        if not cleaned:
            continue
        parts = re.split(r"\s{2,}", cleaned, maxsplit=1)
        if len(parts) == 1:
            parts = cleaned.split(None, 1)
        model_id = parts[0].strip()
        if not _SAFE_MODEL_ID_RE.match(model_id):
            continue
        lower_id = model_id.lower()
        if not lower_id.startswith("gemini-"):
            continue
        if "orchestrator" in lower_id:
            continue
        label = parts[1].strip() if len(parts) > 1 and parts[1].strip() else model_id
        if "orchestrator" in label.lower():
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        models.append({
            "id": model_id,
            "label": label,
            "tier": "plan",
        })
    return models


def _resolve_agy_program() -> Optional[str]:
    """Return the Antigravity CLI path via antigravity_provider (respects test stubs)."""
    try:
        from services import antigravity_provider

        return antigravity_provider.find_program()
    except Exception:
        from services.cli_paths import resolve_cli_binary

        return resolve_cli_binary("agy", env_override="ANTIGRAVITY_CLI_PATH")


def cached_antigravity_gemini_models() -> List[Dict[str, str]]:
    """Return currently cached Antigravity Gemini models without spawning a subprocess."""
    program = _resolve_agy_program()
    if (
        not program
        or _ag_models_cache is None
        or _ag_models_cache_program != program
        or time.monotonic() >= _ag_models_cache_until
    ):
        return []
    return [dict(m) for m in _ag_models_cache]


async def discover_antigravity_gemini_models(force: bool = False) -> List[Dict[str, str]]:
    """Discover live Gemini models from ``agy models`` with an in-memory TTL cache."""
    global _ag_models_cache, _ag_models_cache_until, _ag_models_cache_program

    program = _resolve_agy_program()
    if not program:
        return []

    now = time.monotonic()
    if (
        not force
        and _ag_models_cache is not None
        and _ag_models_cache_program == program
        and now < _ag_models_cache_until
    ):
        return [dict(m) for m in _ag_models_cache]

    async with _get_discovery_lock():
        now = time.monotonic()
        if (
            not force
            and _ag_models_cache is not None
            and _ag_models_cache_program == program
            and now < _ag_models_cache_until
        ):
            return [dict(m) for m in _ag_models_cache]

        discovered: List[Dict[str, str]] = []
        proc = None
        try:
            from services import antigravity_provider
            from services.chat_programs import child_env
            from services.cli_paths import prepare_subprocess_argv

            proc = await asyncio.create_subprocess_exec(
                *prepare_subprocess_argv([program, "models"]),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=child_env(),
                cwd=str(antigravity_provider.chat_folder()),
            )
            out, _ = await asyncio.wait_for(
                proc.communicate(),
                timeout=_ANTIGRAVITY_MODELS_TIMEOUT_S,
            )
            if proc.returncode == 0 and out:
                discovered = parse_antigravity_models_output(
                    out.decode("utf-8", errors="replace")
                )
        except (OSError, asyncio.TimeoutError) as exc:
            logger.debug("antigravity model discovery unavailable: %s", exc)
        except Exception as exc:
            logger.debug("antigravity model discovery error: %s", exc)
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass

        if discovered:
            _ag_models_cache = [dict(m) for m in discovered]
            _ag_models_cache_program = program
            _ag_models_cache_until = time.monotonic() + _ANTIGRAVITY_MODELS_CACHE_TTL_S
            return [dict(m) for m in discovered]

        # On a timeout, failure, or empty lookup, keep the last good cached
        # model list for this program instead of wiping it to [] for 30s.
        if _ag_models_cache and _ag_models_cache_program == program:
            _ag_models_cache_until = time.monotonic() + _ANTIGRAVITY_MODELS_RETRY_TTL_S
            return [dict(m) for m in _ag_models_cache]

        _ag_models_cache = []
        _ag_models_cache_program = program
        _ag_models_cache_until = time.monotonic() + _ANTIGRAVITY_MODELS_RETRY_TTL_S
        return []


async def get_gemini_catalog_with_default(
    force: bool = False,
) -> tuple[List[Dict[str, str]], str]:
    """Return ``(models, default_model)`` honoring live Antigravity models when available.

    When Antigravity / Google plan models are discovered, ``gemini-4-neon-high``
    is placed at the top and selected as the default (falling back to the first
    discovered Antigravity model if Neon High is absent). When Antigravity is
    unavailable, ``DEFAULT_GEMINI_MODEL`` (``gemini-3.1-pro``) remains the default.
    """
    ag_models = await discover_antigravity_gemini_models(force=force)
    combined: List[Dict[str, str]] = [dict(m) for m in ag_models]
    if ag_models:
        neon_idx = next(
            (i for i, m in enumerate(combined) if m.get("id") == DEFAULT_ANTIGRAVITY_GEMINI_MODEL),
            None,
        )
        if neon_idx is not None and neon_idx > 0:
            combined.insert(0, combined.pop(neon_idx))
        default_model = (
            DEFAULT_ANTIGRAVITY_GEMINI_MODEL
            if neon_idx is not None
            else combined[0]["id"]
        )
    else:
        default_model = DEFAULT_GEMINI_MODEL

    seen = {m["id"] for m in combined}
    for model in GEMINI_MODELS:
        if model["id"] not in seen:
            combined.append(dict(model))
            seen.add(model["id"])
    return combined, default_model


async def list_gemini_models_with_antigravity(force: bool = False) -> List[Dict[str, str]]:
    """Return live Antigravity Gemini models (when available) plus Gemini CLI/API models."""
    models, _ = await get_gemini_catalog_with_default(force=force)
    return models

