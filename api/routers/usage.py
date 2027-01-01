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

_GEMINI_ALIAS_MAP: dict[str, str] = {
    "gemini-3.1-pro-preview": "gemini-3.1-pro",
    "flash": "gemini-3.5-flash",
    "flash-lite": "gemini-3.1-flash-lite",
}
_ANTIGRAVITY_UNREPORTED_LABEL = "Google plan (model not reported by runtime)"

_SESSION_TOKENS_TTL_S = 30.0
_session_tokens_cached_val: Optional[dict[str, Any]] = None
_session_tokens_cached_until: float = 0.0


def reset_session_tokens_cache() -> None:
    """Clear the 30-second ostk session tokens cache and usage response cache."""
    global _session_tokens_cached_val, _session_tokens_cached_until
    _session_tokens_cached_val = None
    _session_tokens_cached_until = 0.0
    _USAGE_RESPONSE_CACHE["payload"] = None
    _USAGE_RESPONSE_CACHE["ts"] = 0.0
    _USAGE_RESPONSE_CACHE["rev"] = -1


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

    def _window_label(wk: str) -> str:
        if wk in labels:
            return labels[wk]
        if wk.endswith("h") and wk[:-1].isdigit():
            return f"{wk[:-1]}-hour window"
        if wk.endswith("m") and wk[:-1].isdigit():
            return f"{wk[:-1]}-minute window"
        return wk

    ordered_keys = [
        "five_hour",
        "seven_day",
        *(k for k in sorted(snapshots.keys()) if k not in ("five_hour", "seven_day")),
    ]
    for win_key in ordered_keys:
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
                "label": _window_label(win_key),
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


def _normalize_model_id(provider_key: str, model_id: str) -> str:
    cleaned = (model_id or "").strip()
    if provider_key == "gemini":
        return _GEMINI_ALIAS_MAP.get(cleaned, cleaned)
    return cleaned


def _provider_catalog_models() -> dict[str, list[tuple[str, str]]]:
    """Return ordered (model_id, display_name) catalog entries per provider."""
    from services import antigravity_provider, codex_models
    from services.anthropic_models import ANTHROPIC_MODELS
    from services.gemini_models import GEMINI_MODELS

    claude_catalog = [(str(m["id"]), str(m.get("label") or m["id"])) for m in ANTHROPIC_MODELS]
    codex_catalog = [
        (str(m["id"]), str(m.get("label") or m["id"]))
        for m in codex_models.list_codex_models()
    ]
    gemini_catalog = [(str(m["id"]), str(m.get("label") or m["id"])) for m in GEMINI_MODELS]
    default_agy = str(antigravity_provider.DEFAULT_MODEL or "").strip()
    if default_agy and all(mid != default_agy for mid, _ in gemini_catalog):
        gemini_catalog.append((default_agy, default_agy))
    return {
        "claude": claude_catalog,
        "gemini": gemini_catalog,
        "codex": codex_catalog,
    }


def _build_model_limit_window(
    requests: int,
    tokens: int,
    provider_window: Optional[dict[str, Any]],
) -> dict[str, Any]:
    if provider_window is not None:
        return {
            "requests": requests,
            "tokens": tokens,
            "status": provider_window["status"],
            "used_percent": provider_window["used_percent"],
            "resets_at_epoch": provider_window["resets_at_epoch"],
            "resets_at_iso": provider_window["resets_at_iso"],
            "observed_at_epoch": provider_window["observed_at_epoch"],
            "observed_at_iso": provider_window["observed_at_iso"],
            "is_expired": bool(provider_window["is_expired"]),
            "scope": "provider_shared",
        }
    return {
        "requests": requests,
        "tokens": tokens,
        "status": "unavailable",
        "used_percent": None,
        "resets_at_epoch": None,
        "resets_at_iso": None,
        "observed_at_epoch": None,
        "observed_at_iso": None,
        "is_expired": False,
        "scope": "activity_only",
    }


def _build_model_limits(
    ledger: Any,
    now_ts: float,
    *,
    claude_windows: list[dict[str, Any]],
    codex_windows: list[dict[str, Any]],
    gemini_windows: list[dict[str, Any]],
    local_sources: Optional[dict[str, bool]],
    external_enabled: bool,
) -> dict[str, list[dict[str, Any]]]:
    """Build per-model 5-hour and 7-day rolling usage + shared quota window metadata."""
    raw_usage = ledger.get_rolling_model_usage(
        now_ts,
        local_sources=local_sources,
        external_enabled=external_enabled,
    )

    aggregated: dict[str, dict[str, dict[str, Any]]] = {
        "claude": {},
        "gemini": {},
        "codex": {},
    }
    for (prov, raw_model), stats in raw_usage.items():
        if prov not in aggregated:
            continue
        model_id = _normalize_model_id(prov, raw_model)
        if not model_id:
            continue
        bucket = aggregated[prov].get(model_id)
        if bucket is None:
            aggregated[prov][model_id] = {
                "five_hour_requests": int(stats["five_hour_requests"]),
                "five_hour_tokens": int(stats["five_hour_tokens"]),
                "seven_day_requests": int(stats["seven_day_requests"]),
                "seven_day_tokens": int(stats["seven_day_tokens"]),
                "last_used_epoch": float(stats["last_used_epoch"]),
            }
        else:
            bucket["five_hour_requests"] += int(stats["five_hour_requests"])
            bucket["five_hour_tokens"] += int(stats["five_hour_tokens"])
            bucket["seven_day_requests"] += int(stats["seven_day_requests"])
            bucket["seven_day_tokens"] += int(stats["seven_day_tokens"])
            bucket["last_used_epoch"] = max(
                float(bucket["last_used_epoch"]),
                float(stats["last_used_epoch"]),
            )

    catalogs = _provider_catalog_models()
    windows_by_provider = {
        "claude": {w["window_key"]: w for w in claude_windows},
        "gemini": {w["window_key"]: w for w in gemini_windows},
        "codex": {w["window_key"]: w for w in codex_windows},
    }

    result: dict[str, list[dict[str, Any]]] = {}
    for prov in ("claude", "gemini", "codex"):
        catalog = catalogs[prov]
        label_map = {mid: label for mid, label in catalog}
        prov_usage = aggregated[prov]
        prov_windows = windows_by_provider[prov]
        five_win = prov_windows.get("five_hour")
        seven_win = prov_windows.get("seven_day")

        used_ids = sorted(
            prov_usage.keys(),
            key=lambda mid: (-float(prov_usage[mid]["last_used_epoch"]), mid),
        )
        used_set = set(used_ids)
        remaining_catalog_ids = [mid for mid, _ in catalog if mid not in used_set]
        ordered_ids = used_ids + remaining_catalog_ids

        entries: list[dict[str, Any]] = []
        for mid in ordered_ids:
            stats = prov_usage.get(mid)
            if mid == "antigravity-unreported":
                display_name = _ANTIGRAVITY_UNREPORTED_LABEL
            else:
                display_name = label_map.get(mid, mid)
            entries.append(
                {
                    "model_id": mid,
                    "display_name": display_name,
                    "provider": prov,
                    "last_used_epoch": float(stats["last_used_epoch"]) if stats else None,
                    "five_hour": _build_model_limit_window(
                        int(stats["five_hour_requests"]) if stats else 0,
                        int(stats["five_hour_tokens"]) if stats else 0,
                        five_win,
                    ),
                    "seven_day": _build_model_limit_window(
                        int(stats["seven_day_requests"]) if stats else 0,
                        int(stats["seven_day_tokens"]) if stats else 0,
                        seven_win,
                    ),
                }
            )
        result[prov] = entries

    return result


def _read_local_codex_auth_email() -> Optional[str]:
    """Read the signed-in email from Codex's local auth.json when local external reads are enabled."""
    from services import codex_provider
    from services.usage_adapters.codex import read_codex_auth_email
    from services.usage_ledger import is_external_usage_import_enabled

    if not is_external_usage_import_enabled():
        return None
    return read_codex_auth_email(codex_provider.Path.home() / ".codex")


def _codex_account_keys_from_email(
    codex_email: Optional[str],
    *,
    local_cli_email: Optional[str] = None,
) -> list[str]:
    if codex_email:
        return [codex_email.casefold()]
    keys: list[str] = []
    if local_cli_email:
        keys.append(local_cli_email.casefold())
    for fallback in ("unattributed", "default"):
        if fallback not in keys:
            keys.append(fallback)
    return keys


@router.get("/usage/model-limits")
async def get_usage_model_limits():
    """Fast (~10ms) per-model 5-hour and 7-day rolling usage and quota window snapshot."""
    from routers.costs import load_local_sources_settings
    from services import chatgpt_sign_in
    from services.usage_ledger import get_usage_ledger, is_external_usage_import_enabled

    ledger = get_usage_ledger()
    now_ts = time.time()
    local_sources = load_local_sources_settings()
    external_enabled = is_external_usage_import_enabled()

    cg_status = chatgpt_sign_in.status()
    codex_email = str(cg_status.get("email") or "").strip() or None
    local_cli_email = None if codex_email else _read_local_codex_auth_email()
    codex_account_keys = _codex_account_keys_from_email(
        codex_email,
        local_cli_email=local_cli_email,
    )

    claude_windows, _ = _load_quota_windows("claude", ["default"], now_ts)
    codex_windows, _ = _load_quota_windows("codex", codex_account_keys, now_ts)
    gemini_windows: list[dict[str, Any]] = []

    model_limits = _build_model_limits(
        ledger,
        now_ts,
        claude_windows=claude_windows,
        codex_windows=codex_windows,
        gemini_windows=gemini_windows,
        local_sources=local_sources,
        external_enabled=external_enabled,
    )

    return {
        "ledger_revision": ledger.get_revision(),
        "claude": {
            "quota_windows": claude_windows,
            "model_limits": model_limits["claude"],
        },
        "gemini": {
            "quota_windows": gemini_windows,
            "model_limits": model_limits["gemini"],
        },
        "codex": {
            "quota_windows": codex_windows,
            "model_limits": model_limits["codex"],
        },
    }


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
    local_codex_email: Optional[str] = None
    if not codex_bin and cg_status.get("state") != "ready":
        codex_conn = "not_installed"
    elif codex_bin and cg_status.get("state") == "needs_sign_in" and (codex_provider.Path.home() / ".codex" / "auth.json").is_file():
        # Local Codex CLI is installed and signed in on disk even if in-app ChatGPT sign-in wasn't used
        codex_conn = "ready"
        local_codex_email = _read_local_codex_auth_email()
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
        "codex": {
            "connection_state": codex_conn,
            "plan_tier": None,
            "account_label": codex_email,
            "local_account_label": local_codex_email,
        },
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


_USAGE_RESPONSE_CACHE: dict[str, Any] = {"ts": 0.0, "rev": -1, "payload": None}
_USAGE_RESPONSE_TTL_SECONDS = 25.0


@router.get("/usage")
async def get_usage(refresh: bool = Query(False)):
    """Return combined Claude, Gemini, and Codex plan, connection, and quota snapshot state."""
    from services.usage_ledger import get_usage_ledger

    if refresh:
        reset_session_tokens_cache()
        _USAGE_RESPONSE_CACHE["payload"] = None
    else:
        cached = _USAGE_RESPONSE_CACHE.get("payload")
        if cached is not None:
            now_check = time.time()
            try:
                cur_rev = get_usage_ledger().current_revision()
            except Exception:
                cur_rev = -1
            if (
                cur_rev == _USAGE_RESPONSE_CACHE.get("rev")
                and (now_check - float(_USAGE_RESPONSE_CACHE.get("ts", 0.0))) < _USAGE_RESPONSE_TTL_SECONDS
            ):
                return cached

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
    local_codex_email = local_states["codex"].get("local_account_label")
    if not codex_email and not local_codex_email:
        local_codex_email = _read_local_codex_auth_email()
    codex_account_keys = _codex_account_keys_from_email(
        codex_email,
        local_cli_email=local_codex_email,
    )
    codex_windows, codex_snap_tier = _load_quota_windows("codex", codex_account_keys, now_ts)
    codex_display_email = codex_email or local_codex_email
    gemini_windows: list[dict[str, Any]] = []

    from routers.costs import load_local_sources_settings
    from services.usage_ledger import get_usage_ledger, is_external_usage_import_enabled

    model_limits = _build_model_limits(
        get_usage_ledger(),
        now_ts,
        claude_windows=claude_windows,
        codex_windows=codex_windows,
        gemini_windows=gemini_windows,
        local_sources=load_local_sources_settings(),
        external_enabled=is_external_usage_import_enabled(),
    )

    claude_tier = local_states["claude"]["plan_tier"] or claude_snap_tier
    codex_tier = local_states["codex"]["plan_tier"] or codex_snap_tier

    has_active_codex_quota = any(w["status"] == "ok" and not w["is_expired"] for w in codex_windows)
    has_active_claude_ok = any(w["status"] == "ok" and not w["is_expired"] for w in claude_windows)
    has_active_claude_cooldown = any(w["status"] == "cooldown_rejected" for w in claude_windows)
    has_active_claude_quota = has_active_claude_ok or has_active_claude_cooldown

    session_tokens = await _session_tokens()

    payload = {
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
            "quota_available": has_active_claude_quota,
            "quota_note": (
                "Active rate-limit cooldown reported by local Claude Code runtime."
                if has_active_claude_cooldown
                else (
                    "Last-reported quota snapshot from local Claude Code runtime."
                    if claude_windows
                    else "Remaining quota percentage is not reported by the local Claude Code runtime."
                )
            ),
            "quota_windows": claude_windows,
            "model_limits": model_limits["claude"],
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
            "quota_windows": gemini_windows,
            "model_limits": model_limits["gemini"],
            "manage_url": None,
        },
        "codex": {
            "auth_source": "codex_cli",
            "connection_state": local_states["codex"]["connection_state"],
            "plan_tier": codex_tier,
            "account_label": codex_display_email,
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
            "model_limits": model_limits["codex"],
            "manage_url": _CODEX_MANAGE_URL,
        },
    }
    _USAGE_RESPONSE_CACHE["payload"] = payload
    _USAGE_RESPONSE_CACHE["ts"] = time.time()
    _USAGE_RESPONSE_CACHE["rev"] = payload["ledger_revision"]
    return payload
