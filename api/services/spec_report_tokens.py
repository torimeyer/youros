"""Scoped handoff report token store for spec progress and completion reports.

Tokens are generated with high cryptographic entropy and prefixed with
``yos_spec_``. Only the SHA-256 hex digest is persisted on disk with strict
``0o600`` permissions; raw tokens are returned once at mint time and never
written to storage.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.youros_paths import youros_home

TOKEN_PREFIX = "yos_spec_"
VALID_TOKEN_ROLES: tuple[str, ...] = ("implement", "review", "verify")

_TOKEN_STORE_LOCK = threading.RLock()


def _resolve_store_path(store_path: Optional[Path] = None) -> Path:
    if store_path is not None:
        return Path(store_path)
    return youros_home() / "spec_report_tokens.json"


def _normalize_spec_id(spec_id: str) -> str:
    if not isinstance(spec_id, str) or not spec_id.strip():
        raise ValueError("spec_id must be a non-empty string")
    return spec_id.strip().upper()


def _utc_now(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_utc(value: Optional[str]) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _public_metadata(record: dict) -> dict:
    return {
        "token_id": record["token_id"],
        "spec_id": record["spec_id"],
        "role": record["role"],
        "session_id": record.get("session_id"),
        "created_at": record["created_at"],
        "expires_at": record["expires_at"],
    }


@contextlib.contextmanager
def _locked_store(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    with _TOKEN_STORE_LOCK:
        with open(lock_path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(raw, dict):
        tokens = raw.get("tokens", [])
        return [entry for entry in tokens if isinstance(entry, dict)] if isinstance(tokens, list) else []
    if isinstance(raw, list):
        return [entry for entry in raw if isinstance(entry, dict)]
    return []


def _write_records(path: Path, records: list[dict]) -> None:
    payload = {"version": 1, "tokens": records}
    atomic_write_json(path, payload, mode=SECRET_FILE_MODE)
    os.chmod(path, SECRET_FILE_MODE)


def mint_handoff_token(
    spec_id: str,
    *,
    role: str = "implement",
    session_id: Optional[str] = None,
    ttl_days: int = 7,
    store_path: Optional[Path] = None,
) -> dict:
    """Mint a scoped handoff token and persist only its SHA-256 digest."""
    normalized_spec_id = _normalize_spec_id(spec_id)
    if not isinstance(role, str) or role not in VALID_TOKEN_ROLES:
        raise ValueError(f"role must be one of {VALID_TOKEN_ROLES}")
    if isinstance(ttl_days, bool) or not isinstance(ttl_days, (int, float)) or ttl_days <= 0:
        raise ValueError("ttl_days must be a positive number")

    now_dt = _utc_now()
    expires_dt = now_dt + timedelta(days=ttl_days)
    created_at = _format_utc(now_dt)
    expires_at = _format_utc(expires_dt)

    raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    token_id = f"tok_{secrets.token_hex(8)}"
    token_hash = _hash_token(raw_token)

    stored_record = {
        "token_id": token_id,
        "token_hash": token_hash,
        "spec_id": normalized_spec_id,
        "role": role,
        "session_id": session_id,
        "created_at": created_at,
        "expires_at": expires_at,
        "revoked": False,
        "revoked_at": None,
    }

    path = _resolve_store_path(store_path)
    with _locked_store(path):
        records = _read_records(path)
        records.append(stored_record)
        _write_records(path, records)

    return {
        "token": raw_token,
        "token_id": token_id,
        "spec_id": normalized_spec_id,
        "role": role,
        "session_id": session_id,
        "created_at": created_at,
        "expires_at": expires_at,
    }


def verify_handoff_token(
    raw_token: str,
    expected_spec_id: str,
    *,
    store_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Optional[dict]:
    """Verify a raw handoff token against stored SHA-256 digests.

    Returns safe metadata when valid, or ``None`` if the token is missing,
    unknown, revoked, expired, or scoped to a different spec.
    """
    if not isinstance(raw_token, str) or not raw_token:
        return None
    if not isinstance(expected_spec_id, str) or not expected_spec_id.strip():
        return None

    normalized_expected = expected_spec_id.strip().upper()
    candidate_hash = _hash_token(raw_token)
    now_dt = _utc_now(now)
    path = _resolve_store_path(store_path)

    if not path.exists():
        return None

    with _locked_store(path):
        records = _read_records(path)

    matched: Optional[dict] = None
    for record in records:
        stored_hash = record.get("token_hash")
        if isinstance(stored_hash, str) and hmac.compare_digest(stored_hash, candidate_hash):
            matched = record

    if matched is None:
        return None
    if matched.get("revoked", False):
        return None
    if str(matched.get("spec_id", "")).upper() != normalized_expected:
        return None

    expires_dt = _parse_utc(matched.get("expires_at"))
    if expires_dt is None or now_dt >= expires_dt:
        return None

    return _public_metadata(matched)


def revoke_handoff_token(
    spec_id: str,
    token_id: Optional[str] = None,
    *,
    store_path: Optional[Path] = None,
) -> int:
    """Revoke one token_id scoped to spec_id, or all tokens for spec_id."""
    normalized_spec_id = _normalize_spec_id(spec_id)
    path = _resolve_store_path(store_path)

    if not path.exists():
        return 0

    revoked_count = 0
    revoked_at = _format_utc(_utc_now())

    with _locked_store(path):
        records = _read_records(path)
        for record in records:
            if str(record.get("spec_id", "")).upper() != normalized_spec_id:
                continue
            if token_id is not None and record.get("token_id") != token_id:
                continue
            if not record.get("revoked", False):
                record["revoked"] = True
                record["revoked_at"] = revoked_at
                revoked_count += 1
        if revoked_count > 0:
            _write_records(path, records)

    return revoked_count


def list_active_tokens(
    spec_id: str,
    *,
    store_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Return non-revoked, non-expired token metadata for spec_id."""
    normalized_spec_id = _normalize_spec_id(spec_id)
    now_dt = _utc_now(now)
    path = _resolve_store_path(store_path)

    if not path.exists():
        return []

    with _locked_store(path):
        records = _read_records(path)

    active: list[dict] = []
    for record in records:
        if str(record.get("spec_id", "")).upper() != normalized_spec_id:
            continue
        if record.get("revoked", False):
            continue
        expires_dt = _parse_utc(record.get("expires_at"))
        if expires_dt is None or now_dt >= expires_dt:
            continue
        active.append(_public_metadata(record))
    return active
