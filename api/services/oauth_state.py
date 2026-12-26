"""Shared in-memory CSRF state for OAuth round-trips.

Multiple OAuth integrations (Google, Slack, Atlassian, GitHub) need to mint a
random `state` value on the redirect-out and validate it on the callback.
Keeping a single dict here means we don't end up with one CSRF store per
provider, and adding a new provider is one import.

In-memory is fine: state lives only for the duration of the OAuth round-trip
(~30s of clock time). No need for a database row.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
from pathlib import Path
from typing import Any

from services.atomic_io import atomic_write_text
from services.youros_paths import youros_home

# Maps state-token -> payload dict (or True for legacy direct test inserts).
oauth_states: dict[str, Any] = {}

# Drive/Calendar/Gmail OAuth states: richer payload with return_to and expiry.
# Persisted to disk so a server restart mid-flow does not invalidate in-flight auth.
_DRIVE_STATES_PATH = youros_home() / "oauth_states.json"
_STATE_TTL_SECONDS = 900  # 15 minutes
MAX_OAUTH_STATES = 64

drive_oauth_states: dict[str, dict] = {}


def frontend_url(request: Any = None) -> str:
    """Resolve the canonical frontend origin URL dynamically at call time."""
    from config import FRONTEND_URL_DEFAULT

    raw = (os.environ.get("FRONTEND_URL") or "").strip()
    if raw:
        return raw.rstrip("/")
    return FRONTEND_URL_DEFAULT.rstrip("/")


def validate_return_to(return_to: str, default: str, request: Any = None) -> str:
    """Validate and return a safe post-OAuth redirect target.

    Accepts only exact same-origin URLs matching FRONTEND_URL or safe relative
    paths starting with a single slash (blocking protocol-relative URLs,
    backslashes, and authority spoofs). Anything else falls back to ``default``.
    """
    if not return_to or return_to != return_to.strip():
        return default
    if any(ch in return_to for ch in ("\r", "\n", "\x00", "\\")):
        return default

    frontend = frontend_url(request).rstrip("/")
    parsed_frontend = urllib.parse.urlparse(frontend)
    expected_origin = (parsed_frontend.scheme.lower(), parsed_frontend.netloc.lower())

    if return_to.startswith("/"):
        if return_to.startswith("//") or return_to.startswith("/\\"):
            return default
        parsed_rel = urllib.parse.urlparse(return_to)
        if parsed_rel.scheme or parsed_rel.netloc or "@" in parsed_rel.path:
            return default
        candidate = f"{frontend}{return_to}"
        parsed_cand = urllib.parse.urlparse(candidate)
        if (
            (parsed_cand.scheme.lower(), parsed_cand.netloc.lower()) != expected_origin
            or parsed_cand.username is not None
            or parsed_cand.password is not None
            or "@" in parsed_cand.netloc
        ):
            return default
        return candidate

    parsed = urllib.parse.urlparse(return_to)
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or (parsed.scheme.lower(), parsed.netloc.lower()) != expected_origin
    ):
        return default
    return return_to


def _entry_timestamp(value: Any, ttl_seconds: float) -> float:
    if isinstance(value, dict):
        if value.get("created_at") is not None:
            try:
                return float(value["created_at"])
            except (TypeError, ValueError):
                pass
        if value.get("expires") is not None:
            try:
                return float(value["expires"]) - ttl_seconds
            except (TypeError, ValueError):
                pass
    return float("-inf")


def prune_oauth_states(
    states: dict,
    *,
    now: float | None = None,
    ttl_seconds: float = _STATE_TTL_SECONDS,
    max_entries: int = MAX_OAUTH_STATES,
) -> dict:
    """Drop expired OAuth state entries and evict oldest entries beyond ``max_entries``."""
    current = time.time() if now is None else float(now)
    for key, val in list(states.items()):
        if isinstance(val, dict):
            exp = val.get("expires")
            created = val.get("created_at")
            try:
                if exp is not None and float(exp) <= current:
                    del states[key]
                    continue
                if created is not None and (current - float(created)) >= ttl_seconds:
                    del states[key]
                    continue
            except (TypeError, ValueError):
                pass

    if max_entries > 0:
        while len(states) > max_entries:
            oldest_key = min(
                enumerate(states.items()),
                key=lambda item: (_entry_timestamp(item[1][1], ttl_seconds), item[0]),
            )[1][0]
            del states[oldest_key]
    return states


def record_oauth_state(
    states: dict,
    state: str,
    payload: Any = True,
    *,
    now: float | None = None,
    ttl_seconds: float = _STATE_TTL_SECONDS,
    max_entries: int = MAX_OAUTH_STATES,
) -> dict:
    """Insert an OAuth CSRF state with TTL metadata and enforce bounded capacity."""
    current = time.time() if now is None else float(now)
    if isinstance(payload, dict):
        entry = dict(payload)
        entry.setdefault("created_at", current)
        entry.setdefault("expires", current + ttl_seconds)
    else:
        entry = {
            "created_at": current,
            "expires": current + ttl_seconds,
            "value": payload,
        }
    states[state] = entry
    prune_oauth_states(
        states,
        now=current,
        ttl_seconds=ttl_seconds,
        max_entries=max_entries,
    )
    return entry


def load_drive_oauth_states() -> dict:
    """Read persisted drive OAuth states, dropping any that have expired."""
    try:
        if _DRIVE_STATES_PATH.exists():
            data = json.loads(_DRIVE_STATES_PATH.read_text())
            if isinstance(data, dict):
                cleaned = {
                    k: v
                    for k, v in data.items()
                    if isinstance(v, dict)
                }
                return prune_oauth_states(cleaned)
    except Exception:
        pass
    return {}


def save_drive_oauth_states(states: dict) -> None:
    """Persist drive OAuth states to disk atomically."""
    try:
        prune_oauth_states(states)
        _DRIVE_STATES_PATH.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(_DRIVE_STATES_PATH, json.dumps(states))
    except Exception:
        pass


# Seed from disk on import so in-flight states survive a server restart.
drive_oauth_states.update(load_drive_oauth_states())
