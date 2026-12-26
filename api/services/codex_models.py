"""Dynamic Codex chat model discovery from ~/.codex with clean fallback.

Reads ``~/.codex/models_cache.json`` when available to surface the chat-capable
Codex models offered on the person's ChatGPT plan, skipping internal or hidden
non-chat slugs (such as ``codex-auto-review``). Reads ``~/.codex/config.toml``
to detect the configured default model. Falls back to ``FALLBACK_CODEX_MODELS``
on clean machines or CI where no Codex cache exists.
"""
from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional


FALLBACK_CODEX_MODELS: List[Dict[str, str]] = [
    {
        "id": "gpt-6.3-astra",
        "label": "GPT-6.3-Astra",
        "tier": "default",
    },
    {
        "id": "gpt-6.2-astra",
        "label": "GPT-6.2-Astra",
        "tier": "default",
    },
    {
        "id": "gpt-6.2-sol",
        "label": "GPT-6.2-Sol",
        "tier": "default",
    },
    {
        "id": "gpt-6.1-terra",
        "label": "GPT-6.1 Terra",
        "tier": "default",
    },
    {
        "id": "gpt-6.1-sol",
        "label": "GPT-6.1-Sol",
        "tier": "default",
    },
]

_NON_CHAT_SLUGS: frozenset[str] = frozenset({
    "codex-auto-review",
})

_NON_CHAT_PREFIXES: tuple[str, ...] = (
    "codex-auto-",
)


def _resolve_codex_dir(codex_dir: Optional[Path] = None) -> Path:
    """Return the Codex folder whose model list matches what chat really runs.

    Order: an explicit folder, then a non-blank ``CODEX_HOME``, then the
    private ``youros_home()/codex-home`` folder that ``codex_provider`` hands
    to Codex (when it holds a cache or config). A development profile with
    ``YOUROS_HOME`` set always stays inside that private folder so it never
    reads the person's real ``~/.codex``. Otherwise fall back to ``~/.codex``.
    """
    if codex_dir is not None:
        return Path(codex_dir)
    env_home = (os.environ.get("CODEX_HOME") or "").strip()
    if env_home:
        if env_home == "~":
            return Path.home()
        if env_home.startswith("~/"):
            return Path.home() / env_home[2:]
        return Path(env_home)
    from services.youros_paths import youros_home

    private_home = youros_home() / "codex-home"
    if (private_home / "models_cache.json").is_file() or (private_home / "config.toml").is_file():
        return private_home
    profile = (os.environ.get("YOUROS_RUNTIME_PROFILE") or "").strip().lower()
    if profile == "development" and (os.environ.get("YOUROS_HOME") or "").strip():
        return private_home
    return Path.home() / ".codex"


def _is_chat_capable(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    slug = entry.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        return False
    lowered = slug.strip().lower()
    if lowered in _NON_CHAT_SLUGS or any(lowered.startswith(prefix) for prefix in _NON_CHAT_PREFIXES):
        return False
    visibility = entry.get("visibility")
    if isinstance(visibility, str) and visibility.strip().lower() == "hide":
        return False
    if entry.get("supported_in_api") is False:
        return False
    modalities = entry.get("input_modalities")
    if isinstance(modalities, list) and modalities and "text" not in modalities:
        return False
    return True


def list_codex_models(codex_dir: Optional[Path] = None) -> list[dict]:
    """Return chat-capable Codex models from models_cache.json, or fallback."""
    cache_path = _resolve_codex_dir(codex_dir) / "models_cache.json"
    try:
        if cache_path.is_file():
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            entries = raw.get("models") if isinstance(raw, dict) else raw
            if isinstance(entries, list):
                ranked: list[tuple[tuple[float, int], dict[str, str]]] = []
                seen: set[str] = set()
                for idx, entry in enumerate(entries):
                    if not _is_chat_capable(entry):
                        continue
                    slug = str(entry["slug"]).strip()
                    if slug in seen:
                        continue
                    seen.add(slug)
                    display_name = entry.get("display_name")
                    label = (
                        display_name.strip()
                        if isinstance(display_name, str) and display_name.strip()
                        else slug
                    )
                    prio = entry.get("priority")
                    sort_prio = float(prio) if isinstance(prio, (int, float)) else 999999.0
                    ranked.append(
                        ((sort_prio, idx), {"id": slug, "label": label, "tier": "default"})
                    )
                if ranked:
                    ranked.sort(key=lambda item: item[0])
                    return [item[1] for item in ranked]
    except Exception:
        pass
    return [dict(m) for m in FALLBACK_CODEX_MODELS]


def default_codex_model(codex_dir: Optional[Path] = None) -> str:
    """Return the configured default Codex model from config.toml, or first offered."""
    config_path = _resolve_codex_dir(codex_dir) / "config.toml"
    try:
        if config_path.is_file():
            parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
            configured = parsed.get("model") if isinstance(parsed, dict) else None
            if isinstance(configured, str) and configured.strip():
                return configured.strip()
    except Exception:
        pass
    models = list_codex_models(codex_dir=codex_dir)
    return models[0]["id"] if models else FALLBACK_CODEX_MODELS[0]["id"]
