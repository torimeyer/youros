"""
/api/usage: combined Claude, Gemini, and Codex plan, connection, and local quota panel.

100% local data policy:
- Usage counts and per-provider 7-day rolling bars come from the normalized SQLite
  usage ledger via ``routers.costs._get_costs_cached`` (including cached input tokens).
- Quota windows come strictly from locally observed CLI runtime records stored in
  ``usage_quota_snapshots`` (Codex ``rate_limits`` snapshots and active Claude
  ``quotaLimits`` cooldown notices), scoped by account key.
- Connection states and ``allow_paid_fallback`` are read from local provider state
  and ``SettingsStore`` with zero external account scraping or OAuth extraction.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Query
from services.cli_paths import resolve_cli_binary

router = APIRouter(tags=["usage"])

_CLAUDE_PREFIXES = ("claude",)
_GEMINI_PREFIXES = ("gemini", "antigravity", "google-plan")
_CODEX_PREFIXES = ("codex", "gpt-", "o1", "o3", "o4", "chatgpt-plan")
_VALID_BILLING_KINDS = {"plan", "api", "estimate", "unavailable"}

_CLAUDE_MANAGE_URL = "https://claude.ai/settings/usage"
_CODEX_MANAGE_URL = "https://chatgpt.com/settings/usage"

_SESSION_TOKENS_TTL_S = 30.0
_session_tokens_cached_val: Optional[dict[str, Any]] = None
_session_tokens_cached_until: float = 0.0


def reset_session_tokens_cache() -> None:
    """Clear the 30-second ostk session tokens cache."""
    global _session_tokens_cached_val, _session_tokens_cached_until
    _session_tokens_cached_val = None
    _session_tokens_cached_until = 0.0


def _is_model(model: str, prefixes: tuple[str, ...]) -> bool:
    m = (model or "").strip().lower()
    return any(m.startswith(p) for p in prefixes)


def _row_matches_provider(row: dict[str, Any], provider_key: str, prefixes: tuple[str, ...]) -> bool:
    explicit_prov = row.get("provider")
    if explicit_prov:
        return explicit_prov == provider_key
    return _is_model(str(row.get("model") or ""), prefixes)


def _provider_billing_kind(
    by_model: list[dict[str, Any]],
    provider_key: str,
    prefixes: tuple[str, ...],
    default_auth_source: str,
) -> str:
    """Resolve the billing kind for one provider without letting legacy estimates mask plan auth."""
    from routers.costs import _merge_billing_kind, classify_billing_bucket

    default_kind = classify_billing_bucket("", auth_mode=default_auth_source, has_tokens=False)
    resolved: Optional[str] = None
    saw_api = False
    saw_plan = False

    for m in by_model:
        if not _row_matches_provider(m, provider_key, prefixes):
            continue
        explicit = m.get("billing_kind")
        if explicit in _VALID_BILLING_KINDS:
            kind = str(explicit)
        else:
            has_tokens = (
                int(m.get("input_tokens", 0) or 0)
                + int(m.get("cache_creation_input_tokens", 0) or 0)
                + int(m.get("cache_read_input_tokens", 0) or 0)
                + int(m.get("output_tokens", 0) or 0)
            ) > 0
            kind = classify_billing_bucket(
                str(m.get("model") or ""),
                auth_mode=default_auth_source,
                has_tokens=has_tokens,
            )
        if kind == "api":
            saw_api = True
        elif kind == "plan":
            saw_plan = True
        resolved = _merge_billing_kind(resolved, kind)

    if saw_api:
        return "api"
    if default_kind == "plan" and (saw_plan or resolved == "estimate" or resolved is None):
        return "plan"
    return resolved if resolved is not None else default_kind


def _rolling_daily(
    by_date: list[dict[str, Any]],
    provider_key: str,
    *,
    provider_has_activity: bool = True,
    days: int = 7,
) -> list[dict[str, Any]]:
    """Build a 7-day local-calendar bar series filtered to ``provider_key``."""
    today = date.today()
    window = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    index: dict[str, dict[str, Any]] = {str(d["date"]): d for d in by_date if d.get("date")}

    result: list[dict[str, Any]] = []
    for day_str in window:
        row = index.get(day_str) or {}
        per_prov = row.get("by_provider")
        if isinstance(per_prov, dict):
            p = per_prov.get(provider_key) or {}
            cnt = int(p.get("count", 0) or 0)
            in_tok = int(p.get("input_tokens", 0) or 0)
            out_tok = int(p.get("output_tokens", 0) or 0)
            tot_tok = int(p.get("total_tokens", in_tok + out_tok) or 0)
        elif provider_has_activity:
            cnt = int(row.get("count", 0) or 0)
            in_tok = (
                int(row.get("input_tokens", 0) or 0)
                + int(row.get("cache_creation_input_tokens", 0) or 0)
                + int(row.get("cache_read_input_tokens", 0) or 0)
            )
            out_tok = int(row.get("output_tokens", 0) or 0)
            tot_tok = int(row.get("total_tokens", in_tok + out_tok) or (in_tok + out_tok))
        else:
            cnt = in_tok = out_tok = tot_tok = 0

        result.append(
            {
                "date": day_str,
                "messages": cnt,
                "requests": cnt,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": tot_tok,
            }
        )
    return result


def _provider_totals(
    costs_data: dict[str, Any],
    provider_key: str,
    prefixes: tuple[str, ...],
) -> dict[str, Any]:
    """Extract cache-inclusive token and request totals for one provider."""
    by_prov = costs_data.get("by_provider")
    if isinstance(by_prov, list):
        for p in by_prov:
            if p.get("provider") == provider_key:
                reqs = int(p.get("requests", 0) or 0)
                in_tok = int(p.get("total_input_tokens", 0) or 0)
                out_tok = int(p.get("output_tokens", 0) or 0)
                tot_tok = int(p.get("total_tokens", in_tok + out_tok) or (in_tok + out_tok))
                return {
                    "total_messages": reqs,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": tot_tok,
                    "billing_method": str(p.get("billing_method") or "subscription"),
                }
        return {
            "total_messages": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "billing_method": "subscription",
        }

    total_messages = 0
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    for m in costs_data.get("by_model") or []:
        if _row_matches_provider(m, provider_key, prefixes):
            total_messages += int(m.get("count", 0) or 0)
            row_in = int(
                m.get("total_input_tokens")
                if m.get("total_input_tokens") is not None
                else (
                    int(m.get("input_tokens", 0) or 0)
                    + int(m.get("cache_creation_input_tokens", 0) or 0)
                    + int(m.get("cache_read_input_tokens", 0) or 0)
                )
            )
            row_out = int(m.get("output_tokens", 0) or 0)
            row_tot = int(m.get("total_tokens") if m.get("total_tokens") is not None else (row_in + row_out))
            input_tokens += row_in
            output_tokens += row_out
            total_tokens += row_tot

    return {
        "total_messages": total_messages,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "billing_method": "subscription",
    }


def _epoch_to_iso(epoch_val: Optional[float]) -> Optional[str]:
    if epoch_val is None:
        return None
    try:
        return datetime.fromtimestamp(float(epoch_val), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, TypeError, ValueError):
        return None


def _load_quota_windows(
    provider_key: str,
    account_keys: list[str],
    now_ts: float,
) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Load account-scoped quota windows from ``usage_ledger`` without leaking across accounts."""
    from services.usage_ledger import get_usage_ledger

    ledger = get_usage_ledger()
    snapshots: dict[str, dict[str, Any]] = {}
    for ak in account_keys:
        if not ak:
            continue
        found = ledger.get_quota_snapshots(provider_key, account_key=ak)
        if found:
            snapshots = found
            break

    last_answer_epoch = ledger.latest_request_epoch("claude_cli") if provider_key == "claude" else None

    windows: list[dict[str, Any]] = []
    detected_tier: Optional[str] = None
    labels = {
        "five_hour": "5-hour window",
        "seven_day": "7-day window",
    }

    for win_key in ("five_hour", "seven_day"):
        snap = snapshots.get(win_key)
        if not snap:
            continue
        if not detected_tier and snap.get("plan_tier"):
            detected_tier = str(snap["plan_tier"])

        raw_status = str(snap.get("status") or "unavailable")
        resets_ep = snap.get("resets_at_epoch")
        resets_int = int(resets_ep) if resets_ep is not None else None
        obs_ep = float(snap["observed_at_epoch"]) if snap.get("observed_at_epoch") is not None else None
        is_expired = bool(resets_int is not None and resets_int <= now_ts)

        if raw_status == "cooldown_rejected":
            if is_expired:
                # Cooldown already elapsed in the past; do not report an active rejection.
                continue
            if last_answer_epoch is not None and obs_ep is not None and last_answer_epoch > obs_ep:
                # The plan has answered since that rejection (reset, upgrade, or another
                # account), so the limit is no longer in force.
                continue
            final_status = "cooldown_rejected"
        elif raw_status == "ok":
            final_status = "expired" if is_expired else "ok"
        else:
            final_status = raw_status

        used_pct = snap.get("used_percent")
        windows.append(
            {
                "window_key": win_key,
                "label": labels.get(win_key, win_key),
                "status": final_status,
                "used_percent": float(used_pct) if used_pct is not None else None,
                "resets_at_epoch": resets_int,
                "resets_at_iso": _epoch_to_iso(resets_int),
                "observed_at_epoch": obs_ep,
                "observed_at_iso": _epoch_to_iso(obs_ep),
                "is_expired": is_expired,
            }
        )

    return windows, detected_tier


def _local_provider_states() -> dict[str, dict[str, Any]]:
    """Inspect fast local provider install/sign-in state without network calls."""
    from services import antigravity_provider, chatgpt_sign_in, claude_code_provider, codex_provider

    # Claude
    claude_bin = claude_code_provider._find_claude_binary()
    cached_det = claude_code_provider._detection_cache.get("result")
    if not claude_bin:
        claude_conn = "not_installed"
    elif cached_det is False:
        claude_conn = "needs_sign_in"
    elif isinstance(cached_det, dict) and cached_det.get("authenticated") is False:
        claude_conn = "needs_sign_in"
    else:
        claude_conn = "ready"
    claude_tier = claude_code_provider.get_cached_subscription_type()

    # Codex / ChatGPT plan
    cg_status = chatgpt_sign_in.status()
    codex_bin = codex_provider.find_program()
    codex_email = str(cg_status.get("email") or "").strip() or None
    if not codex_bin and cg_status.get("state") != "ready":
        codex_conn = "not_installed"
    elif codex_bin and cg_status.get("state") == "needs_sign_in" and (codex_provider.Path.home() / ".codex" / "auth.json").is_file():
        # Local Codex CLI is installed and signed in on disk even if in-app ChatGPT sign-in wasn't used
        codex_conn = "ready"
    else:
        codex_conn = str(cg_status.get("state") or "unknown")

    # Gemini / Antigravity
    agy_cached = getattr(antigravity_provider, "_status", "")
    agy_bin = antigravity_provider.find_program()
    gem_bin = resolve_cli_binary("gemini", env_override="GEMINI_CLI_PATH")
    if agy_cached in ("ready", "needs_sign_in", "not_installed"):
        gemini_conn = agy_cached
    elif agy_bin or gem_bin:
        gemini_conn = "ready"
    else:
        gemini_conn = "not_installed"

    return {
        "claude": {"connection_state": claude_conn, "plan_tier": claude_tier, "account_label": None},
        "codex": {"connection_state": codex_conn, "plan_tier": None, "account_label": codex_email},
        "gemini": {"connection_state": gemini_conn, "plan_tier": "google_plan" if gemini_conn == "ready" else None, "account_label": None},
    }


def _read_allow_paid_fallback() -> bool:
    try:
        from services.settings_store import SettingsStore

        return bool(SettingsStore().load().allow_paid_fallback)
    except Exception:
        return False


async def _session_tokens() -> dict[str, Any]:
    global _session_tokens_cached_val, _session_tokens_cached_until
    now = time.monotonic()
    if _session_tokens_cached_val is not None and now < _session_tokens_cached_until:
        return _session_tokens_cached_val

    proc = None
    try:
        ostk_bin = resolve_cli_binary("ostk", env_override="MYOS_OSTK_BIN") or "ostk"
        proc = await asyncio.create_subprocess_exec(
            ostk_bin,
            "profile",
            "tokens",
            "--json",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        parsed = json.loads(stdout)
        result = parsed if isinstance(parsed, dict) else {}
    except asyncio.TimeoutError:
        if proc is not None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        result = {}
    except Exception:
        if proc is not None and getattr(proc, "returncode", None) is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        result = {}

    _session_tokens_cached_val = result
    _session_tokens_cached_until = time.monotonic() + _SESSION_TOKENS_TTL_S
    return result


def _fetch_costs(period: str, refresh: bool) -> dict[str, Any]:
    from routers.costs import _get_costs_cached

    if refresh:
        try:
            return _get_costs_cached(period, refresh=True)
        except TypeError:
            return _get_costs_cached(period)
    return _get_costs_cached(period)


@router.get("/usage")
async def get_usage(refresh: bool = Query(False)):
    """Return combined Claude, Gemini, and Codex plan, connection, and quota snapshot state."""
    if refresh:
        reset_session_tokens_cache()

    all_data, today_data = await asyncio.gather(
        asyncio.to_thread(_fetch_costs, "all", refresh),
        asyncio.to_thread(_fetch_costs, "today", refresh),
    )

    by_model: list[dict[str, Any]] = all_data.get("by_model", [])
    by_date_all: list[dict[str, Any]] = all_data.get("by_date", [])

    claude_totals = _provider_totals(all_data, "claude", _CLAUDE_PREFIXES)
    gemini_totals = _provider_totals(all_data, "gemini", _GEMINI_PREFIXES)
    codex_totals = _provider_totals(all_data, "codex", _CODEX_PREFIXES)

    claude_daily = _rolling_daily(
        by_date_all, "claude", provider_has_activity=claude_totals["total_messages"] > 0
    )
    gemini_daily = _rolling_daily(
        by_date_all, "gemini", provider_has_activity=gemini_totals["total_messages"] > 0
    )
    codex_daily = _rolling_daily(
        by_date_all, "codex", provider_has_activity=codex_totals["total_messages"] > 0
    )

    claude_today = _provider_totals(today_data, "claude", _CLAUDE_PREFIXES)
    gemini_today = _provider_totals(today_data, "gemini", _GEMINI_PREFIXES)
    codex_today = _provider_totals(today_data, "codex", _CODEX_PREFIXES)

    claude_billing_kind = _provider_billing_kind(by_model, "claude", _CLAUDE_PREFIXES, "subscription")
    gemini_billing_kind = _provider_billing_kind(by_model, "gemini", _GEMINI_PREFIXES, "gemini_cli")
    codex_billing_kind = _provider_billing_kind(by_model, "codex", _CODEX_PREFIXES, "codex_cli")

    local_states = _local_provider_states()
    now_ts = time.time()

    claude_windows, claude_snap_tier = _load_quota_windows("claude", ["default"], now_ts)
    codex_email = local_states["codex"]["account_label"]
    codex_account_keys = [codex_email.casefold()] if codex_email else ["unattributed", "default"]
    codex_windows, codex_snap_tier = _load_quota_windows("codex", codex_account_keys, now_ts)

    claude_tier = local_states["claude"]["plan_tier"] or claude_snap_tier
    codex_tier = local_states["codex"]["plan_tier"] or codex_snap_tier

    has_active_codex_quota = any(w["status"] == "ok" and not w["is_expired"] for w in codex_windows)
    has_active_claude_cooldown = any(w["status"] == "cooldown_rejected" for w in claude_windows)

    session_tokens = await _session_tokens()

    return {
        "ledger_revision": all_data.get("ledger_revision", 0),
        "indexed_at": all_data.get("indexed_at", ""),
        "allow_paid_fallback": _read_allow_paid_fallback(),
        "codex_enabled": True,
        "claude": {
            "auth_source": "subscription",
            "connection_state": local_states["claude"]["connection_state"],
            "plan_tier": claude_tier,
            "account_label": local_states["claude"]["account_label"],
            "billing_kind": claude_billing_kind,
            "billing_method": claude_totals["billing_method"],
            "messages_today": claude_today["total_messages"],
            "requests_today": claude_today["total_messages"],
            "tokens_today": claude_today["total_tokens"],
            "total_messages": claude_totals["total_messages"],
            "total_requests": claude_totals["total_messages"],
            "recent_daily": claude_daily,
            "session_tokens": session_tokens.get("aggregate", {}),
            "quota_available": has_active_claude_cooldown,
            "quota_note": (
                "Active rate-limit cooldown reported by local Claude Code runtime."
                if has_active_claude_cooldown
                else "Remaining quota percentage is not reported by the local Claude Code runtime."
            ),
            "quota_windows": claude_windows,
            "manage_url": _CLAUDE_MANAGE_URL,
        },
        "gemini": {
            "auth_source": "gemini_cli",
            "connection_state": local_states["gemini"]["connection_state"],
            "plan_tier": local_states["gemini"]["plan_tier"],
            "account_label": local_states["gemini"]["account_label"],
            "billing_kind": gemini_billing_kind,
            "billing_method": gemini_totals["billing_method"],
            "messages_today": gemini_today["total_messages"],
            "requests_today": gemini_today["total_messages"],
            "tokens_today": gemini_today["total_tokens"],
            "total_messages": gemini_totals["total_messages"],
            "total_requests": gemini_totals["total_messages"],
            "recent_daily": gemini_daily,
            "quota_available": False,
            "quota_note": "Quota percentage is not reported by the local Gemini or Antigravity runtime.",
            "quota_windows": [],
            "manage_url": None,
        },
        "codex": {
            "auth_source": "codex_cli",
            "connection_state": local_states["codex"]["connection_state"],
            "plan_tier": codex_tier,
            "account_label": codex_email,
            "billing_kind": codex_billing_kind,
            "billing_method": codex_totals["billing_method"],
            "messages_today": codex_today["total_messages"],
            "requests_today": codex_today["total_messages"],
            "tokens_today": codex_today["total_tokens"],
            "total_messages": codex_totals["total_messages"],
            "total_requests": codex_totals["total_messages"],
            "recent_daily": codex_daily,
            "quota_available": has_active_codex_quota,
            "quota_note": (
                "Last-reported quota snapshot from local Codex session logs."
                if codex_windows
                else "No recent quota snapshot recorded in local Codex session logs."
            ),
            "quota_windows": codex_windows,
            "manage_url": _CODEX_MANAGE_URL,
        },
    }
