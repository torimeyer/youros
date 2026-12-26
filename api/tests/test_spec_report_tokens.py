"""Unit tests for scoped spec handoff report tokens."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from services import spec_report_tokens as tokens


def test_mint_handoff_token_returns_metadata_and_stores_only_hash(tmp_path):
    store = tmp_path / "spec_report_tokens.json"

    minted = tokens.mint_handoff_token(
        "s42",
        role="implement",
        session_id="sess-claude-1",
        ttl_days=7,
        store_path=store,
    )

    assert minted["token"].startswith("yos_spec_")
    assert len(minted["token"]) > 30
    assert minted["token_id"]
    assert minted["spec_id"] == "S42"
    assert minted["role"] == "implement"
    assert minted["session_id"] == "sess-claude-1"
    assert minted["created_at"]
    assert minted["expires_at"]
    assert "token_hash" not in minted

    # Verify permissions are strictly owner read/write (0o600).
    mode = stat.S_IMODE(os.stat(store).st_mode)
    assert mode == 0o600

    # Raw secret must NEVER appear anywhere on disk; only SHA-256 digest is stored.
    raw_disk = store.read_text(encoding="utf-8")
    assert minted["token"] not in raw_disk
    expected_hash = hashlib.sha256(minted["token"].encode("utf-8")).hexdigest()
    assert expected_hash in raw_disk

    parsed = json.loads(raw_disk)
    records = parsed["tokens"] if isinstance(parsed, dict) else parsed
    assert len(records) == 1
    assert records[0]["token_hash"] == expected_hash
    assert "token" not in records[0]


@pytest.mark.parametrize("role", ["implement", "review", "verify"])
def test_mint_handoff_token_accepts_all_valid_roles(tmp_path, role):
    store = tmp_path / "tokens.json"
    minted = tokens.mint_handoff_token("S7", role=role, store_path=store)
    assert minted["role"] == role


@pytest.mark.parametrize("bad_role", ["admin", "owner", "", "IMPLEMENT"])
def test_mint_handoff_token_rejects_invalid_role(tmp_path, bad_role):
    store = tmp_path / "tokens.json"
    with pytest.raises(ValueError):
        tokens.mint_handoff_token("S7", role=bad_role, store_path=store)


def test_mint_handoff_token_rejects_empty_spec_id_or_bad_ttl(tmp_path):
    store = tmp_path / "tokens.json"
    with pytest.raises(ValueError):
        tokens.mint_handoff_token("   ", store_path=store)
    with pytest.raises(ValueError):
        tokens.mint_handoff_token("S7", ttl_days=0, store_path=store)
    with pytest.raises(ValueError):
        tokens.mint_handoff_token("S7", ttl_days=-3, store_path=store)


def test_verify_handoff_token_valid_and_uses_compare_digest(tmp_path, monkeypatch):
    store = tmp_path / "tokens.json"
    minted = tokens.mint_handoff_token(
        "S12",
        role="review",
        session_id="sess-review-9",
        ttl_days=5,
        store_path=store,
    )

    compare_calls = []
    real_compare = hmac.compare_digest

    def _spy_compare(a, b):
        compare_calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(tokens.hmac, "compare_digest", _spy_compare)

    verified = tokens.verify_handoff_token(
        minted["token"],
        "s12",
        store_path=store,
    )

    assert compare_calls, "verify_handoff_token must use hmac.compare_digest"
    assert verified is not None
    assert verified["token_id"] == minted["token_id"]
    assert verified["spec_id"] == "S12"
    assert verified["role"] == "review"
    assert verified["session_id"] == "sess-review-9"
    assert verified["created_at"] == minted["created_at"]
    assert verified["expires_at"] == minted["expires_at"]
    assert "token_hash" not in verified
    assert "token" not in verified


def test_verify_handoff_token_rejects_wrong_spec_missing_expired_and_revoked(tmp_path):
    store = tmp_path / "tokens.json"

    # Missing store file returns None cleanly.
    assert tokens.verify_handoff_token("yos_spec_missing", "S10", store_path=store) is None

    minted = tokens.mint_handoff_token("S10", ttl_days=2, store_path=store)

    # Empty or unknown token.
    assert tokens.verify_handoff_token("", "S10", store_path=store) is None
    assert tokens.verify_handoff_token("yos_spec_wrong", "S10", store_path=store) is None

    # Wrong spec_id.
    assert tokens.verify_handoff_token(minted["token"], "S99", store_path=store) is None

    # Expired token via explicit `now`.
    expires_dt = datetime.fromisoformat(minted["expires_at"].replace("Z", "+00:00"))
    assert (
        tokens.verify_handoff_token(
            minted["token"],
            "S10",
            store_path=store,
            now=expires_dt + timedelta(seconds=1),
        )
        is None
    )
    assert (
        tokens.verify_handoff_token(
            minted["token"],
            "S10",
            store_path=store,
            now=expires_dt,
        )
        is None
    )

    # Still valid 1 second before expiry.
    assert (
        tokens.verify_handoff_token(
            minted["token"],
            "S10",
            store_path=store,
            now=expires_dt - timedelta(seconds=1),
        )
        is not None
    )

    # Revoked token.
    revoked = tokens.revoke_handoff_token("S10", minted["token_id"], store_path=store)
    assert revoked == 1
    assert tokens.verify_handoff_token(minted["token"], "S10", store_path=store) is None


def test_revoke_single_and_all_tokens_scoped_by_spec(tmp_path):
    store = tmp_path / "tokens.json"
    t1 = tokens.mint_handoff_token("S20", role="implement", store_path=store)
    t2 = tokens.mint_handoff_token("S20", role="review", store_path=store)
    t3 = tokens.mint_handoff_token("S21", role="verify", store_path=store)

    # Wrong spec_id for token_id revokes 0.
    assert tokens.revoke_handoff_token("S21", t1["token_id"], store_path=store) == 0
    assert tokens.verify_handoff_token(t1["token"], "S20", store_path=store) is not None

    # Revoking single token leaves sibling active.
    assert tokens.revoke_handoff_token("S20", t1["token_id"], store_path=store) == 1
    assert tokens.revoke_handoff_token("S20", t1["token_id"], store_path=store) == 0
    assert tokens.verify_handoff_token(t1["token"], "S20", store_path=store) is None
    assert tokens.verify_handoff_token(t2["token"], "S20", store_path=store) is not None

    # Revoking all for S20 revokes only remaining active S20 token, leaving S21 untouched.
    assert tokens.revoke_handoff_token("S20", store_path=store) == 1
    assert tokens.verify_handoff_token(t2["token"], "S20", store_path=store) is None
    assert tokens.verify_handoff_token(t3["token"], "S21", store_path=store) is not None


def test_list_active_tokens_filters_revoked_expired_and_hides_hashes(tmp_path):
    store = tmp_path / "tokens.json"
    t_short = tokens.mint_handoff_token("S30", role="implement", ttl_days=1, store_path=store)
    t_long = tokens.mint_handoff_token("S30", role="review", ttl_days=10, store_path=store)
    t_revoked = tokens.mint_handoff_token("S30", role="verify", ttl_days=10, store_path=store)
    tokens.mint_handoff_token("S31", role="implement", ttl_days=10, store_path=store)

    tokens.revoke_handoff_token("S30", t_revoked["token_id"], store_path=store)

    active_now = tokens.list_active_tokens("s30", store_path=store)
    ids_now = {entry["token_id"] for entry in active_now}
    assert ids_now == {t_short["token_id"], t_long["token_id"]}
    for entry in active_now:
        assert "token_hash" not in entry
        assert "token" not in entry

    future = datetime.now(timezone.utc) + timedelta(days=3)
    active_later = tokens.list_active_tokens("S30", store_path=store, now=future)
    assert [entry["token_id"] for entry in active_later] == [t_long["token_id"]]


def test_default_store_path_uses_youros_home(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    minted = tokens.mint_handoff_token("S55", role="verify")
    expected_file = tmp_path / "spec_report_tokens.json"
    assert expected_file.exists()
    assert stat.S_IMODE(os.stat(expected_file).st_mode) == 0o600
    assert tokens.verify_handoff_token(minted["token"], "S55") is not None


def test_concurrent_mints_preserve_all_tokens(tmp_path):
    store = tmp_path / "tokens.json"

    def _mint(idx: int):
        return tokens.mint_handoff_token(
            "S88",
            role="implement",
            session_id=f"worker-{idx}",
            store_path=store,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_mint, range(16)))

    active = tokens.list_active_tokens("S88", store_path=store)
    assert len(active) == 16
    assert {r["token_id"] for r in results} == {a["token_id"] for a in active}
