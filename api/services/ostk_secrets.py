"""Centralised API-key resolution via the ostk keychain or private local fallback.

Resolution order for every key:
  1. ostk keychain      (``ostk secret get <NAME>``)
  2. local secrets file (``~/.youros/secrets.json``, mode 0600 / NTFS ACL)
  3. settings_store     (legacy settings.json field)
  4. os.environ         (transitional fallback)

Results are cached in-process for 60 s to avoid hammering the keychain
subprocess on every request. The cache is keyed on the env-var name so
Anthropic and Gemini share the same table.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.youros_paths import youros_home

_CACHE: dict[str, tuple[float, str]] = {}
_TTL: float = 60.0


class DamagedSecretsFileError(RuntimeError):
    """Raised when ``secrets.json`` exists on disk but cannot be parsed safely."""


def _clear_cache() -> None:
    """Flush the in-process key cache (used in tests)."""
    _CACHE.clear()


def secrets_file_path() -> Path:
    """Return the path to the private fallback secrets file."""
    return youros_home() / "secrets.json"


def _read_local_secrets_strict() -> dict[str, str]:
    path = secrets_file_path()
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DamagedSecretsFileError(
            f"Could not read local secrets file {path}; leaving it unchanged."
        ) from exc
    if not isinstance(data, dict):
        raise DamagedSecretsFileError(
            f"Local secrets file {path} does not hold a JSON object; leaving it unchanged."
        )
    return {str(k): str(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def local_secret_names() -> list[str]:
    """Return secret names stored in the private local file (empty if missing/damaged)."""
    try:
        return list(_read_local_secrets_strict().keys())
    except (OSError, DamagedSecretsFileError):
        return []


def get_local_secret(key: str) -> str:
    """Return a secret value from the private local file, or empty string."""
    try:
        return _read_local_secrets_strict().get(key, "")
    except (OSError, DamagedSecretsFileError):
        return ""


def save_local_secret(key: str, value: str) -> None:
    """Persist ``key`` to ``secrets.json`` with strict private file permissions."""
    data = _read_local_secrets_strict()
    data[key] = value
    atomic_write_json(secrets_file_path(), data, mode=SECRET_FILE_MODE)
    _CACHE.pop(key, None)


def delete_local_secret(key: str) -> bool:
    """Delete ``key`` from ``secrets.json``. Returns True if it was present."""
    path = secrets_file_path()
    if not path.is_file():
        return False
    data = _read_local_secrets_strict()
    if key not in data:
        return False
    del data[key]
    if data:
        atomic_write_json(path, data, mode=SECRET_FILE_MODE)
    else:
        path.unlink(missing_ok=True)
    _CACHE.pop(key, None)
    return True


async def _resolve(env_name: str, settings_key: str) -> str:
    now = time.monotonic()
    cached = _CACHE.get(env_name)
    if cached is not None and (now - cached[0]) < _TTL:
        return cached[1]

    # 1. ostk keychain (preferred source of truth)
    try:
        from services.ostk import ostk
        value = await ostk.secret_get(env_name)
        if value:
            _CACHE[env_name] = (now, value)
            return value
    except Exception:
        pass

    # 2. Private local secrets file (when system keychain is unavailable)
    local_value = get_local_secret(env_name)
    if local_value:
        _CACHE[env_name] = (now, local_value)
        return local_value

    # 3. Legacy settings.json field
    try:
        from services.settings_store import settings_store
        value = settings_store.get(settings_key, "") or ""
        if value:
            _CACHE[env_name] = (now, value)
            return value
    except Exception:
        pass

    # 4. Environment variable (transitional fallback)
    value = os.environ.get(env_name, "") or ""
    _CACHE[env_name] = (now, value)
    return value


async def get_anthropic_key() -> str:
    """Return the Anthropic API key, or an empty string if unavailable."""
    return await _resolve("ANTHROPIC_API_KEY", "anthropic_api_key")


async def get_gemini_key() -> str:
    """Return the Gemini API key, or an empty string if unavailable."""
    return await _resolve("GEMINI_API_KEY", "gemini_api_key")
