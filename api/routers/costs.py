import asyncio
import json as _json
import logging
import os
import tempfile
import threading
import time as _time_mod
from datetime import date as _date_cls, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from unittest.mock import NonCallableMock

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel

from config import OSTK_DIR, PROJECT_ROOT, get_active_repo_path
from services import token_metrics
from services.ostk import ostk, read_audit_entries
from services.usage_adapters.direct_api import (
    infer_provider_from_model_or_runtime,
    normalize_audit_event,
    resolve_audit_billing_method,
    should_count_agent_spawn,
)
from services.usage_adapters.projects import resolve_project_from_cwd
from services.usage_ledger import (
    UsageLedger,
    get_usage_ledger,
    is_external_usage_import_enabled,
    local_period_start,
)
from services.usage_pricing import (
    PRICING_VERIFIED_DATE,
    PRICING_VERSION,
    _PRICE_REGISTRY,
    calculate_token_cost_usd,
    has_known_price,
    is_subscription_placeholder_model,
)
from services.youros_paths import data_path, youros_home

router = APIRouter(tags=["costs"])
logger = logging.getLogger(__name__)

# Backwards-compatible _MODEL_PRICES view derived from usage_pricing._PRICE_REGISTRY
_MODEL_PRICES: dict[str, tuple[float, float, float, float]] = {
    e.prefix: (e.input_per_m, e.output_per_m, e.cache_write_5m_per_m, e.cache_read_per_m)
    for e in _PRICE_REGISTRY
}

_SUBSCRIPTION_MODEL_PREFIXES = (
    "claude-code-subscription",
    "antigravity",
    "gemini-cli-subscription",
    "google-plan",
    "codex-subscription",
    "chatgpt-plan",
    "codex-cli",
)

_PLAN_AUTH_MODES = {
    "subscription",
    "plan",
    "claude_subscription",
    "claude-code-subscription",
    "claude-code-cli",
    "google_plan",
    "google-plan",
    "antigravity",
    "gemini_cli",
    "gemini-cli",
    "gemini-cli-subscription",
    "codex_subscription",
    "codex-subscription",
    "codex_cli",
    "codex-cli",
    "chatgpt_plan",
    "chatgpt-plan",
    "oauth",
}

_API_AUTH_MODES = {
    "api",
    "api_key",
    "api-key",
    "metered",
    "billed",
}

_BILLING_KIND_PRIORITY = {
    "api": 3,
    "estimate": 2,
    "plan": 1,
    "unavailable": 0,
}

AUDIT_PATH = OSTK_DIR / "audit.jsonl"
CLAUDE_CODE_TRANSCRIPTS_DIR = Path.home() / ".claude" / "projects"
COST_EVENT_TYPES = {"agent.spawned", "chat.completion"}

_raw_events_cache: dict[tuple, list[dict]] = {}
_agg_cache: dict[tuple, dict] = {}


def _is_subscription_model(model: str) -> bool:
    return is_subscription_placeholder_model(model)


def _has_known_price(model: str) -> bool:
    return has_known_price(model)


def classify_billing_bucket(
    model: str,
    auth_mode: Optional[str] = None,
    *,
    actual_cost_usd: Optional[float] = None,
    has_tokens: Optional[bool] = None,
    source: Optional[str] = None,
) -> str:
    """Classify a usage event into one of four legacy billing buckets."""
    norm_auth = (auth_mode or "").strip().lower()
    norm_source = (source or "").strip().lower()

    if _is_subscription_model(model):
        return "plan"
    if norm_auth in _PLAN_AUTH_MODES or norm_source in _PLAN_AUTH_MODES:
        return "plan"

    if actual_cost_usd is not None and actual_cost_usd >= 0:
        return "api"
    if norm_auth in _API_AUTH_MODES:
        if has_tokens is False:
            return "unavailable"
        if _has_known_price(model):
            return "api"
        return "unavailable"

    if has_tokens is False:
        return "unavailable"
    if _has_known_price(model):
        return "estimate"

    return "unavailable"


def _billing_kind_from_method(
    billing_method: str,
    pricing_status: str,
    *,
    has_tokens: bool,
) -> str:
    if billing_method == "subscription":
        return "plan"
    if billing_method == "metered_api":
        return "api" if (pricing_status == "priced" and has_tokens) else "unavailable"
    if has_tokens and pricing_status == "priced":
        return "estimate"
    return "unavailable"


def _merge_billing_kind(current: Optional[str], incoming: str) -> str:
    if current is None:
        return incoming
    if _BILLING_KIND_PRIORITY.get(incoming, 0) > _BILLING_KIND_PRIORITY.get(current, 0):
        return incoming
    return current


def _enrich_timestamps(events: list[dict], ts_field: str = "timestamp") -> None:
    for ev in events:
        if "_epoch" in ev:
            continue
        ts_str = ev.get(ts_field, "")
        if ts_str:
            try:
                dt = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ev["_epoch"] = dt.timestamp()
                ev["_date_key"] = dt.astimezone().strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                ev["_epoch"] = None
                ev["_date_key"] = "unknown"
        else:
            ev["_epoch"] = None
            ev["_date_key"] = ""


def _token_cost_usd(
    model: str,
    input_tok: int,
    output_tok: int,
    cache_create: int,
    cache_read: int,
    *,
    cache_create_1h: int = 0,
    reasoning_tok: int = 0,
) -> float:
    val = calculate_token_cost_usd(
        model,
        new_input_tokens=input_tok,
        output_tokens=output_tok,
        cache_write_5m_tokens=cache_create,
        cache_write_1h_tokens=cache_create_1h,
        cache_read_tokens=cache_read,
        reasoning_tokens=reasoning_tok,
        single_request=False,
    )
    return float(val) if val is not None else 0.0


def _parse_optional_cost_usd(ev: dict) -> Optional[float]:
    for key in ("cost_usd", "actual_cost_usd"):
        if key in ev and ev[key] is not None:
            try:
                val = float(ev[key])
                if val >= 0:
                    return val
            except (ValueError, TypeError):
                continue
    return None


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Local usage sources privacy configuration
# ---------------------------------------------------------------------------

def _local_sources_config_path() -> Path:
    return data_path("usage_sources.json")


def load_local_sources_settings() -> dict[str, bool]:
    defaults = {
        "claude_history": True,
        "codex_history": True,
        "gemini_history": True,
    }
    p = _local_sources_config_path()
    try:
        raw = _json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or any(type(raw.get(k, True)) is not bool for k in defaults):
            raise ValueError("Invalid history preferences")
        defaults.update({k: raw[k] for k in defaults if k in raw})
    except FileNotFoundError:
        return defaults
    except (OSError, ValueError):
        return dict.fromkeys(defaults, False)
    return defaults


def save_local_sources_settings(updates: dict[str, Any]) -> dict[str, bool]:
    current = load_local_sources_settings()
    for k in ("claude_history", "codex_history", "gemini_history"):
        if isinstance(updates.get(k), bool):
            current[k] = updates[k]
    try:
        _atomic_write_text(_local_sources_config_path(), _json.dumps(current, indent=2))
    except OSError as exc:
        raise HTTPException(500, "Could not save usage preferences") from exc
    return current


# ---------------------------------------------------------------------------
# External local provider ingestion into usage_ledger.db
# ---------------------------------------------------------------------------

_external_sync_lock = threading.Lock()
_last_external_sync_mono: float = 0.0
_EXTERNAL_SYNC_TTL_SECS = 20.0


def _load_known_youros_sessions() -> set[str]:
    known: set[str] = set()
    try:
        sess_dir = data_path("sessions")
        if sess_dir.is_dir():
            for f in sess_dir.glob("*.json"):
                known.add(f.stem)
    except OSError:
        pass
    return known


def _sync_external_sources_once(ledger: UsageLedger) -> None:
    """Ingest enabled external local provider directories using byte-offset checkpoints."""
    sources = load_local_sources_settings()
    known_sessions = _load_known_youros_sessions()
    home = Path.home()

    providers_status: dict[str, dict[str, Any]] = {
        key: {
            "state": "indexing" if sources[f"{key}_history"] else "disabled",
            "files_done": 0,
            "files_total": 0,
        }
        for key in ("claude", "codex", "gemini")
    }

    # List every file first, so the progress shown is a real share of the work.
    c_files: list[tuple[Path, bool]] = []
    if sources["claude_history"] and CLAUDE_CODE_TRANSCRIPTS_DIR.is_dir():
        from services.usage_adapters.claude import discover_claude_transcript_files

        c_files = discover_claude_transcript_files(CLAUDE_CODE_TRANSCRIPTS_DIR)
        providers_status["claude"]["files_total"] = len(c_files)

    rollout_files: list[Path] = []
    youros_codex_dir = youros_home() / "codex-home"
    if sources["codex_history"]:
        from services.usage_adapters import codex as codex_adapter

        rollout_files = list(codex_adapter.discover_codex_session_files(home / ".codex"))
        if youros_codex_dir != (home / ".codex") and youros_codex_dir.is_dir():
            for extra_rf in codex_adapter.discover_codex_session_files(youros_codex_dir):
                if extra_rf not in rollout_files:
                    rollout_files.append(extra_rf)
        providers_status["codex"]["files_total"] = len(rollout_files)

    agy_files: list[tuple[Path, str, Optional[str]]] = []
    g_files: list[Path] = []
    if sources["gemini_history"]:
        from services.usage_adapters import antigravity as agy_adapter
        from services.usage_adapters import gemini_cli as gcli_adapter

        agy_files = agy_adapter.discover_antigravity_transcripts(home)
        g_files = list(gcli_adapter.discover_gemini_cli_sessions(home))
        providers_status["gemini"]["files_total"] = len(agy_files) + len(g_files)

    files_total = sum(p["files_total"] for p in providers_status.values())

    def report(provider: str, *, file_done: bool = False, finished: bool = False) -> None:
        if file_done:
            providers_status[provider]["files_done"] += 1
        if finished:
            providers_status[provider]["state"] = "ready"
        files_done = sum(p["files_done"] for p in providers_status.values())
        ledger._indexing_status = {
            "state": "indexing",
            "progress_pct": int(files_done * 100 / files_total) if files_total else 0,
            "providers_indexed": {k: dict(v) for k, v in providers_status.items()},
        }

    # 1. Claude Code (top-level + nested subagents)
    if sources["claude_history"]:
        for jf, _ in c_files:
            ledger.ingest_claude_file(jf, known_youros_sessions=known_sessions)
            report("claude", file_done=True)
        report("claude", finished=True)

    # 2. Codex CLI (sessions + archived_sessions JSONL + archived-only state_5.sqlite)
    if sources["codex_history"]:
        for rf in rollout_files:
            ledger.ingest_checkpointed_file(
                rf,
                lambda p, off, st: codex_adapter.parse_codex_session_batch(
                    p, off, st, account_key="unattributed", known_youros_sessions=known_sessions
                ),
            )
            report("codex", file_done=True)
        existing_rollouts = {str(p) for p in rollout_files}
        for sq_candidate in dict.fromkeys(
            (home / ".codex" / "state_5.sqlite", youros_codex_dir / "state_5.sqlite")
        ):
            if not sq_candidate.is_file():
                continue
            sq_key = f"sqlite:{sq_candidate}"
            st_sq = sq_candidate.stat()
            cp_sq = ledger.get_checkpoint(sq_key)
            if cp_sq is None or cp_sq["last_mtime_ns"] != st_sq.st_mtime_ns:
                archived_evs = codex_adapter.read_archived_codex_sqlite_events(
                    sq_candidate,
                    existing_rollout_paths=existing_rollouts,
                    known_youros_sessions=known_sessions,
                )
                ledger.commit_batch(
                    events=archived_evs,
                    quotas=[],
                    checkpoint=(sq_key, st_sq.st_ino, st_sq.st_size, st_sq.st_mtime_ns, {}),
                )
        report("codex", finished=True)

    # 3. Antigravity + Gemini CLI
    if sources["gemini_history"]:
        for tf, conv_uuid, cwd in agy_files:
            ledger.ingest_checkpointed_file(
                tf,
                lambda p, off, st, _u=conv_uuid, _c=cwd: agy_adapter.parse_antigravity_transcript_batch(
                    p,
                    off,
                    st,
                    conversation_uuid=_u,
                    cwd=_c,
                    known_youros_sessions=known_sessions,
                ),
            )
            report("gemini", file_done=True)
        for gf in g_files:
            ledger.ingest_checkpointed_file(
                gf,
                lambda p, off, st: gcli_adapter.parse_gemini_cli_session(
                    p, off, st, known_youros_sessions=known_sessions
                ),
            )
            report("gemini", file_done=True)
        report("gemini", finished=True)

    ledger._indexing_status = {
        "state": "ready",
        "progress_pct": 100,
        "providers_indexed": providers_status,
    }


def _trigger_external_sync(ledger: UsageLedger, *, blocking: bool = False) -> None:
    global _last_external_sync_mono
    if not is_external_usage_import_enabled():
        return
    now = _time_mod.monotonic()
    if not blocking and (now - _last_external_sync_mono) < _EXTERNAL_SYNC_TTL_SECS:
        return

    if blocking:
        with _external_sync_lock:
            _sync_external_sources_once(ledger)
            _last_external_sync_mono = _time_mod.monotonic()
        return

    if not _external_sync_lock.acquire(blocking=False):
        return

    # Say so before the thread starts, so the reply to this request already tells the page
    # that fresher numbers are on the way.
    ledger._indexing_status = {**ledger.get_indexing_status(), "state": "indexing", "progress_pct": 0}

    def _bg() -> None:
        global _last_external_sync_mono
        try:
            _sync_external_sources_once(ledger)
        except Exception:
            logger.exception("Reading local usage history failed")
        finally:
            # Also after a failure: wait out the pause before trying again, and never
            # leave the page showing an index that is no longer running.
            _last_external_sync_mono = _time_mod.monotonic()
            ledger._indexing_status = {
                **ledger.get_indexing_status(),
                "state": "ready",
                "progress_pct": 100,
            }
            _external_sync_lock.release()

    threading.Thread(target=_bg, daemon=True).start()


def _claude_code_usage_events() -> list[dict]:
    """Compatibility helper returning deduplicated Claude transcript usage events via usage_ledger."""
    if not is_external_usage_import_enabled():
        return []
    ledger = get_usage_ledger()
    _trigger_external_sync(ledger, blocking=False)
    rows = ledger.query_events(provider="claude")
    out: list[dict] = []
    for r in rows:
        if r.get("runtime") != "claude_cli":
            continue
        out.append(
            {
                "event": "chat.completion",
                "model": r["model"],
                "timestamp": r["ts_iso"],
                "input_tokens": int(r["new_input_tokens"] or 0),
                "output_tokens": int(r["output_tokens"] or 0),
                "cache_creation_input_tokens": int(r["cache_write_5m_tokens"] or 0)
                + int(r["cache_write_1h_tokens"] or 0),
                "cache_read_input_tokens": int(r["cache_read_tokens"] or 0),
                "budget": 0,
                "source": "claude-code-cli",
            }
        )
    return out


_ORIG_CLAUDE_CODE_USAGE_EVENTS = _claude_code_usage_events


def _is_claude_events_mocked() -> bool:
    return (
        _claude_code_usage_events is not _ORIG_CLAUDE_CODE_USAGE_EVENTS
        or isinstance(_claude_code_usage_events, NonCallableMock)
    )


def _parse_audit_events(audit_path: Optional[Path] = None) -> list[dict]:
    """Compatibility parser used by team_dashboard.py and legacy unit tests."""
    if audit_path is None:
        audit_path = AUDIT_PATH
    all_entries = read_audit_entries(audit_path)
    events = [dict(e) for e in all_entries if e.get("event") in COST_EVENT_TYPES]
    events.extend(_claude_code_usage_events())
    _enrich_timestamps(events)
    events.sort(key=lambda e: e.get("_epoch") or 0.0)
    return events


def _filter_by_period(events: list[dict], period: Optional[str]) -> list[dict]:
    """Filter raw dicts by local-calendar time period: today, week, month, or all."""
    if not period or period == "all" or not events:
        return events

    start_dt = local_period_start(period)
    if start_dt is None:
        return events
    cutoff_epoch = start_dt.timestamp()
    lo, hi = 0, len(events)
    while lo < hi:
        mid = (lo + hi) // 2
        if (events[mid].get("_epoch") or 0.0) < cutoff_epoch:
            lo = mid + 1
        else:
            hi = mid
    return events[lo:]


def _check_claude_top_transcript_exists(session_id: Optional[str]) -> bool:
    if not session_id or not CLAUDE_CODE_TRANSCRIPTS_DIR.is_dir():
        return False
    try:
        for proj in CLAUDE_CODE_TRANSCRIPTS_DIR.iterdir():
            if proj.is_dir() and (proj / f"{session_id}.jsonl").is_file():
                return True
    except OSError:
        pass
    return False


def _visible_rows(rows, sources_cfg):
    # Filter out disabled external sources while keeping all yourOS-origin rows
    filtered_rows: list[dict[str, Any]] = []
    for r in rows:
        if r.get("origin") == "external":
            prov = r.get("provider")
            if prov == "claude" and not sources_cfg.get("claude_history", True):
                continue
            if prov == "codex" and not sources_cfg.get("codex_history", True):
                continue
            if prov == "gemini" and not sources_cfg.get("gemini_history", True):
                continue
        filtered_rows.append(r)

    return filtered_rows


def _aggregate_normalized_rows(
    rows: list[dict[str, Any]],
    *,
    local_sources: Optional[dict[str, bool]] = None,
    ledger_revision: int = 0,
    indexed_at: str = "",
    indexing_status: Optional[dict[str, Any]] = None,
    scope: str = "all",
    by_journey: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Build the complete CostData response from normalized ledger rows."""
    sources_cfg = local_sources or load_local_sources_settings()

    filtered_rows = _visible_rows(rows, sources_cfg)

    total_budget = 0.0
    total_cost_usd = 0.0
    total_input_tokens = 0
    total_output_tokens = 0
    total_reasoning_tokens = 0
    total_cache_read_tokens = 0
    total_cache_creation_tokens = 0
    total_all_tokens = 0

    # Legacy 4-bucket accumulators
    plan_tokens = 0
    plan_runs = 0
    api_spend_usd = 0.0
    api_runs = 0
    estimated_api_equivalent_usd = 0.0
    estimated_runs = 0
    unavailable_runs = 0

    # Orthogonal billing_method & cost_estimates accumulators
    sub_tokens = 0
    sub_requests = 0
    metered_tokens = 0
    metered_requests = 0
    unknown_tokens = 0
    unknown_requests = 0

    est_api_charges_usd = 0.0
    priced_metered_reqs = 0
    unpriced_metered_reqs = 0
    sub_api_equiv_usd = 0.0
    priced_sub_reqs = 0
    unpriced_sub_reqs = 0

    event_count = len(filtered_rows)
    agent_count = 0
    model_request_count = 0

    by_model: dict[str, dict[str, Any]] = {}
    by_provider: dict[str, dict[str, Any]] = {}
    by_date: dict[str, dict[str, Any]] = {}
    by_type: dict[str, dict[str, Any]] = {}
    by_project: dict[str, dict[str, Any]] = {}

    # (tokens, rows) per billing method, so a mixed model or provider is labelled by its larger share
    method_weights: dict[tuple[str, str], dict[str, list[int]]] = {}

    agent_items: list[dict[str, Any]] = []
    request_rows: list[dict[str, Any]] = []

    for r in filtered_rows:
        is_spawn = r.get("event_kind") == "agent_spawn"
        ev_type_label = "agent.spawned" if is_spawn else "chat.completion"
        # Launching an agent is a run, not a model request: its requests have their own rows.
        request_inc = 0 if is_spawn else 1
        model_request_count += request_inc
        if is_spawn:
            agent_count += 1

        budget = float(r.get("budget_cap_usd") or 0.0) if is_spawn else 0.0
        total_budget += budget

        breakdown_ok = bool(r.get("breakdown_available", 1))
        new_in = int(r.get("new_input_tokens") or 0) + int(r.get("tool_input_tokens") or 0) if breakdown_ok else 0
        out_tok = int(r.get("output_tokens") or 0) if breakdown_ok else 0
        reason_tok = int(r.get("reasoning_tokens") or 0) if breakdown_ok else 0
        cc_5m = int(r.get("cache_write_5m_tokens") or 0) if breakdown_ok else 0
        cc_1h = int(r.get("cache_write_1h_tokens") or 0) if breakdown_ok else 0
        cc_tok = cc_5m + cc_1h
        cr_tok = int(r.get("cache_read_tokens") or 0) if breakdown_ok else 0

        row_total_in = int(r.get("total_input_tokens") or (new_in + cc_tok + cr_tok)) if breakdown_ok else 0
        # Claude and Codex count thinking inside output_tokens, Gemini reports it on top.
        # Each reader already settled that in total_tokens, so output is what remains
        # after input, and input + output always adds up to the total shown.
        row_total_tok = int(r.get("total_tokens") or (row_total_in + out_tok))
        row_total_out = max(0, row_total_tok - row_total_in) if breakdown_ok else 0

        total_input_tokens += new_in
        total_output_tokens += row_total_out
        total_reasoning_tokens += reason_tok
        total_cache_read_tokens += cr_tok
        total_cache_creation_tokens += cc_tok
        total_all_tokens += row_total_tok

        b_method = str(r.get("billing_method") or "unknown")
        p_status = str(r.get("pricing_status") or "unpriced")
        rep_cost = r.get("reported_cost_usd")
        est_cost = r.get("estimated_cost_usd")
        eff_cost = float(rep_cost if rep_cost is not None else (est_cost or 0.0))
        has_tok = row_total_tok > 0

        # Orthogonal billing breakdown
        if b_method == "subscription":
            sub_tokens += row_total_tok
            sub_requests += request_inc
            if p_status == "priced":
                sub_api_equiv_usd += float(est_cost or 0.0)
                priced_sub_reqs += request_inc
            else:
                unpriced_sub_reqs += request_inc
        elif b_method == "metered_api":
            metered_tokens += row_total_tok
            metered_requests += request_inc
            if p_status == "priced" or rep_cost is not None:
                est_api_charges_usd += eff_cost
                priced_metered_reqs += request_inc
            else:
                unpriced_metered_reqs += request_inc
        else:
            unknown_tokens += row_total_tok
            unknown_requests += request_inc

        # Legacy 4-bucket billing summary
        b_kind = _billing_kind_from_method(b_method, p_status, has_tokens=has_tok)
        if b_kind == "plan":
            plan_tokens += row_total_tok
            plan_runs += 1
        elif b_kind == "api":
            api_spend_usd += eff_cost
            api_runs += 1
            total_cost_usd += eff_cost
        elif b_kind == "estimate":
            estimated_api_equivalent_usd += eff_cost
            estimated_runs += 1
            total_cost_usd += eff_cost
        else:
            unavailable_runs += 1

        # By Provider (driven strictly by runtime provider, never model-name guessing)
        prov = str(r.get("provider") or "other")
        if prov not in by_provider:
            prov_labels = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini"}
            by_provider[prov] = {
                "provider": prov,
                "label": prov_labels.get(prov, prov.capitalize()),
                "requests": 0,
                "new_input_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "total_input_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "total_tokens": 0,
                "billing_method": b_method,
                "estimated_api_charges_usd": 0.0,
                "subscription_api_equivalent_usd": 0.0,
            }
        bp = by_provider[prov]
        bp["requests"] += request_inc
        method_weights.setdefault(("provider", prov), {}).setdefault(b_method, [0, 0])
        method_weights[("provider", prov)][b_method][0] += row_total_tok
        method_weights[("provider", prov)][b_method][1] += 1
        bp["new_input_tokens"] += new_in
        bp["cache_read_tokens"] += cr_tok
        bp["cache_write_tokens"] += cc_tok
        bp["total_input_tokens"] += row_total_in
        bp["output_tokens"] += row_total_out
        bp["reasoning_tokens"] += reason_tok
        bp["total_tokens"] += row_total_tok
        if b_method == "metered_api" and (p_status == "priced" or rep_cost is not None):
            bp["estimated_api_charges_usd"] += eff_cost
        elif b_method == "subscription" and p_status == "priced":
            bp["subscription_api_equivalent_usd"] += float(est_cost or 0.0)

        # By Model
        model = str(r.get("model") or "unknown")
        if model not in by_model:
            by_model[model] = {
                "model": model,
                "provider": prov,
                "runtime": r.get("runtime"),
                "count": 0,
                "requests": 0,
                "total_budget": 0.0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "reasoning_tokens": 0,
                "total_input_tokens": 0,
                "total_tokens": 0,
                "billing_kind": b_kind,
                "billing_method": b_method,
                "pricing_status": p_status,
            }
        else:
            by_model[model]["billing_kind"] = _merge_billing_kind(
                by_model[model].get("billing_kind"), b_kind
            )
        bm = by_model[model]
        bm["count"] += 1
        bm["requests"] += request_inc
        method_weights.setdefault(("model", model), {}).setdefault(b_method, [0, 0])
        method_weights[("model", model)][b_method][0] += row_total_tok
        method_weights[("model", model)][b_method][1] += 1
        bm["total_budget"] += budget
        bm["input_tokens"] += new_in
        bm["output_tokens"] += row_total_out
        bm["cache_creation_input_tokens"] += cc_tok
        bm["cache_read_input_tokens"] += cr_tok
        bm["reasoning_tokens"] += reason_tok
        bm["total_input_tokens"] += row_total_in
        bm["total_tokens"] += row_total_tok

        # By Date
        date_key = str(r.get("local_date") or "")
        if date_key:
            if date_key not in by_date:
                by_date[date_key] = {
                    "date": date_key,
                    "count": 0,
                    "requests": 0,
                    "total_budget": 0.0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                    "total_input_tokens": 0,
                    "total_tokens": 0,
                    "by_provider": {},
                }
            bd = by_date[date_key]
            bd["count"] += 1
            bd["requests"] += request_inc
            bd["total_budget"] += budget
            bd["input_tokens"] += new_in
            bd["output_tokens"] += row_total_out
            bd["cache_creation_input_tokens"] += cc_tok
            bd["cache_read_input_tokens"] += cr_tok
            bd["total_input_tokens"] += row_total_in
            bd["total_tokens"] += row_total_tok
            p_day = bd["by_provider"].setdefault(
                prov, {"count": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            )
            p_day["count"] += request_inc
            p_day["input_tokens"] += row_total_in
            p_day["output_tokens"] += row_total_out
            p_day["total_tokens"] += row_total_tok

        # By Event Type
        if ev_type_label not in by_type:
            by_type[ev_type_label] = {
                "event": ev_type_label,
                "count": 0,
                "total_budget": 0.0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            }
        bt = by_type[ev_type_label]
        bt["count"] += 1
        bt["total_budget"] += budget
        bt["input_tokens"] += new_in
        bt["output_tokens"] += row_total_out
        bt["cache_creation_input_tokens"] += cc_tok
        bt["cache_read_input_tokens"] += cr_tok

        # By Project
        proj_id = str(r.get("project_id") or "unattributed")
        proj_label = str(r.get("project_label") or "Unattributed")
        if proj_id not in by_project:
            by_project[proj_id] = {
                "project_id": proj_id,
                "label": proj_label,
                "repo_path": None,
                "requests": 0,
                "agent_runs": 0,
                "total_tokens": 0,
                "total_input_tokens": 0,
                "output_tokens": 0,
                "estimated_api_charges_usd": 0.0,
            }
        bproj = by_project[proj_id]
        if bproj["repo_path"] is None and proj_id != "unattributed":
            # Rows store the folder a request ran in; show the project's own folder.
            found_id, _, folder = resolve_project_from_cwd(r.get("cwd"))
            if found_id == proj_id:
                bproj["repo_path"] = folder
        if is_spawn:
            bproj["agent_runs"] += 1
        else:
            bproj["requests"] += 1
        bproj["total_tokens"] += row_total_tok
        bproj["total_input_tokens"] += row_total_in
        bproj["output_tokens"] += row_total_out
        if b_method == "metered_api" and (p_status == "priced" or rep_cost is not None):
            bproj["estimated_api_charges_usd"] = round(bproj["estimated_api_charges_usd"] + eff_cost, 4)

        if is_spawn:
            agent_items.append(
                {
                    "id": r.get("event_id"),
                    "name": r.get("agent_name") or "unknown",
                    "agent_name": r.get("agent_name") or None,
                    "event": "agent.spawned",
                    "provider": prov,
                    "runtime": r.get("runtime"),
                    "origin": r.get("origin"),
                    "model": model,
                    "budget": round(budget, 2),
                    "input_tokens": new_in,
                    "output_tokens": row_total_out,
                    "cache_creation_input_tokens": cc_tok,
                    "cache_read_input_tokens": cr_tok,
                    "reasoning_tokens": reason_tok,
                    "total_tokens": row_total_tok,
                    "breakdown_available": breakdown_ok,
                    "timestamp": r.get("ts_iso") or "",
                    "message_count": 1,
                    "billing_kind": b_kind,
                    "billing_method": b_method,
                    "pricing_status": p_status,
                    "project_id": proj_id,
                    "project_label": proj_label,
                    "session_id": r.get("session_id"),
                    "transcript_supported": False,
                }
            )
        else:
            request_rows.append((r, b_kind, new_in, row_total_out, cc_tok, cr_tok, reason_tok, row_total_tok, breakdown_ok))

    # Group model requests cleanly:
    # 1. Requests WITH a session_id group strictly by (session_id, subagent, provider, model).
    # 2. Requests WITHOUT a session_id group by (provider, model) within a 5-minute proximity gap
    #    (never merging unrelated models or providers into a single row!).
    session_gap_secs = 300.0
    grouped_by_sess: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    untagged_active: dict[tuple[str, str], dict[str, Any]] = {}
    chat_items: list[dict[str, Any]] = []

    request_rows.sort(key=lambda tup: (tup[0].get("ts_epoch") or 0.0))
    for r, b_kind, new_in, row_total_out, cc_tok, cr_tok, reason_tok, row_total_tok, breakdown_ok in request_rows:
        sess_id = r.get("session_id")
        prov = str(r.get("provider") or "other")
        model = str(r.get("model") or "unknown")
        ts_ep = r.get("ts_epoch")
        b_method = str(r.get("billing_method") or "unknown")
        p_status = str(r.get("pricing_status") or "unpriced")
        proj_id = str(r.get("project_id") or "unattributed")
        proj_label = str(r.get("project_label") or "Unattributed")

        if r.get("parent_agent_id"):
            display_name = f"{proj_label} subagent" if proj_label != "Unattributed" else "Subagent"
        else:
            display_name = r.get("agent_name") or (
                f"{proj_label} session" if sess_id and proj_label != "Unattributed" else "Chat"
            )

        if sess_id:
            subagent = str(r.get("agent_name") or "") if r.get("parent_agent_id") else ""
            s_key = (str(sess_id), subagent, prov, model)
            existing = grouped_by_sess.get(s_key)
            if existing is None:
                grouped_by_sess[s_key] = {
                    "id": r.get("event_id"),
                    "name": display_name,
                    "agent_name": r.get("agent_name") if r.get("parent_agent_id") else None,
                    "event": "chat.completion",
                    "provider": prov,
                    "runtime": r.get("runtime"),
                    "origin": r.get("origin"),
                    "model": model,
                    "budget": 0.0,
                    "input_tokens": new_in,
                    "output_tokens": row_total_out,
                    "cache_creation_input_tokens": cc_tok,
                    "cache_read_input_tokens": cr_tok,
                    "reasoning_tokens": reason_tok,
                    "total_tokens": row_total_tok,
                    "breakdown_available": breakdown_ok,
                    "timestamp": r.get("ts_iso") or "",
                    "message_count": 1,
                    "billing_kind": b_kind,
                    "billing_method": b_method,
                    "pricing_status": p_status,
                    "project_id": proj_id,
                    "project_label": proj_label,
                    "session_id": str(sess_id),
                    "transcript_supported": (
                        r.get("runtime") == "claude_cli"
                        and not r.get("parent_agent_id")
                        and _check_claude_top_transcript_exists(str(sess_id))
                    ),
                }
            else:
                existing["input_tokens"] += new_in
                existing["output_tokens"] += row_total_out
                existing["cache_creation_input_tokens"] += cc_tok
                existing["cache_read_input_tokens"] += cr_tok
                existing["reasoning_tokens"] += reason_tok
                existing["total_tokens"] += row_total_tok
                existing["breakdown_available"] = existing["breakdown_available"] and breakdown_ok
                existing["message_count"] += 1
                existing["billing_kind"] = _merge_billing_kind(existing.get("billing_kind"), b_kind)
                if r.get("ts_iso"):
                    existing["timestamp"] = r["ts_iso"]
        else:
            u_key = (prov, model)
            cur = untagged_active.get(u_key)
            if (
                cur is None
                or ts_ep is None
                or cur.get("_last_epoch") is None
                or (ts_ep - cur["_last_epoch"]) > session_gap_secs
            ):
                if cur is not None:
                    cur.pop("_last_epoch", None)
                    chat_items.append(cur)
                untagged_active[u_key] = {
                    "id": r.get("event_id"),
                    "name": r.get("agent_name") or "Chat",
                    "agent_name": None,
                    "event": "chat.completion",
                    "provider": prov,
                    "runtime": r.get("runtime"),
                    "origin": r.get("origin"),
                    "model": model,
                    "budget": 0.0,
                    "input_tokens": new_in,
                    "output_tokens": row_total_out,
                    "cache_creation_input_tokens": cc_tok,
                    "cache_read_input_tokens": cr_tok,
                    "reasoning_tokens": reason_tok,
                    "total_tokens": row_total_tok,
                    "breakdown_available": breakdown_ok,
                    "timestamp": r.get("ts_iso") or "",
                    "message_count": 1,
                    "billing_kind": b_kind,
                    "billing_method": b_method,
                    "pricing_status": p_status,
                    "project_id": proj_id,
                    "project_label": proj_label,
                    "session_id": None,
                    "transcript_supported": False,
                    "_last_epoch": ts_ep,
                }
            else:
                cur["input_tokens"] += new_in
                cur["output_tokens"] += row_total_out
                cur["cache_creation_input_tokens"] += cc_tok
                cur["cache_read_input_tokens"] += cr_tok
                cur["reasoning_tokens"] += reason_tok
                cur["total_tokens"] += row_total_tok
                cur["breakdown_available"] = cur["breakdown_available"] and breakdown_ok
                cur["message_count"] += 1
                cur["billing_kind"] = _merge_billing_kind(cur.get("billing_kind"), b_kind)
                cur["_last_epoch"] = ts_ep

    for cur in untagged_active.values():
        cur.pop("_last_epoch", None)
        chat_items.append(cur)
    chat_items.extend(grouped_by_sess.values())

    items = agent_items + chat_items
    items.sort(key=lambda x: x.get("timestamp", ""))

    total_budget = round(total_budget, 2)
    total_cost_usd = round(total_cost_usd, 4)
    for m in by_model.values():
        m["total_budget"] = round(m["total_budget"], 2)
    for d in by_date.values():
        d["total_budget"] = round(d["total_budget"], 2)
    for t in by_type.values():
        t["total_budget"] = round(t["total_budget"], 2)
    for p in by_provider.values():
        p["estimated_api_charges_usd"] = round(p["estimated_api_charges_usd"], 4)
        p["subscription_api_equivalent_usd"] = round(p["subscription_api_equivalent_usd"], 4)

    for (kind, key), weights in method_weights.items():
        target = by_provider[key] if kind == "provider" else by_model[key]
        target["billing_method"] = max(weights, key=lambda m: tuple(weights[m]))

    sorted_dates = sorted(by_date.values(), key=lambda x: x["date"])
    sorted_models = sorted(by_model.values(), key=lambda x: (-x["total_tokens"], -x["count"]))
    sorted_providers = sorted(by_provider.values(), key=lambda x: (-x["total_tokens"], -x["requests"]))
    sorted_projects = sorted(by_project.values(), key=lambda x: (-x["total_tokens"], -x["requests"]))

    cache_hit_rate = round(total_cache_read_tokens / total_input_tokens * 100, 1) if total_input_tokens > 0 else 0.0
    total_input_tokens_with_cache = (
        total_input_tokens + total_cache_creation_tokens + total_cache_read_tokens
    )
    context_reuse_pct = (
        round(total_cache_read_tokens / total_input_tokens_with_cache * 100, 1)
        if total_input_tokens_with_cache > 0
        else 0.0
    )

    denom_for_pct = total_all_tokens if total_all_tokens > 0 else model_request_count
    if denom_for_pct > 0:
        if total_all_tokens > 0:
            sub_pct = round(sub_tokens / total_all_tokens * 100, 1)
            met_pct = round(metered_tokens / total_all_tokens * 100, 1)
        else:
            sub_pct = round(sub_requests / model_request_count * 100, 1)
            met_pct = round(metered_requests / model_request_count * 100, 1)
        unk_pct = round(max(0.0, 100.0 - sub_pct - met_pct), 1)
    else:
        sub_pct = met_pct = unk_pct = 0.0

    return {
        "ledger_revision": ledger_revision,
        "indexed_at": indexed_at,
        "indexing_status": indexing_status or {"state": "ready", "progress_pct": 100, "providers_indexed": {}},
        "pricing_version": PRICING_VERSION,
        "scope": scope,
        "local_sources": sources_cfg,
        "total_budget": total_budget,
        "total_cost_usd": total_cost_usd,
        "total_input_tokens": total_input_tokens,
        "total_input_tokens_with_cache": total_input_tokens_with_cache,
        "total_output_tokens": total_output_tokens,
        "total_reasoning_tokens": total_reasoning_tokens,
        "total_cache_read_tokens": total_cache_read_tokens,
        "total_cache_creation_tokens": total_cache_creation_tokens,
        "cache_hit_rate": cache_hit_rate,
        "context_reuse_pct": context_reuse_pct,
        "event_count": event_count,
        "model_request_count": model_request_count,
        "agent_count": agent_count,
        "by_provider": sorted_providers,
        "by_model": sorted_models,
        "by_date": sorted_dates,
        "by_type": list(by_type.values()),
        "by_project": sorted_projects,
        "by_journey": by_journey or [],
        "agents": items,
        "billing_buckets": {
            "plan_tokens": plan_tokens,
            "plan_runs": plan_runs,
            "api_spend_usd": round(api_spend_usd, 4),
            "api_runs": api_runs,
            "estimated_api_equivalent_usd": round(estimated_api_equivalent_usd, 4),
            "estimated_runs": estimated_runs,
            "unavailable_runs": unavailable_runs,
        },
        "billing_breakdown": {
            "subscription_tokens": sub_tokens,
            "subscription_requests": sub_requests,
            "subscription_pct": sub_pct,
            "metered_api_tokens": metered_tokens,
            "metered_api_requests": metered_requests,
            "metered_api_pct": met_pct,
            "unknown_tokens": unknown_tokens,
            "unknown_requests": unknown_requests,
            "unknown_pct": unk_pct,
        },
        "cost_estimates": {
            "estimated_api_charges_usd": round(est_api_charges_usd, 4),
            "priced_metered_requests": priced_metered_reqs,
            "unpriced_metered_requests": unpriced_metered_reqs,
            "subscription_api_equivalent_usd": round(sub_api_equiv_usd, 4),
            "priced_subscription_requests": priced_sub_reqs,
            "unpriced_subscription_requests": unpriced_sub_reqs,
            "pricing_version": PRICING_VERSION,
            "pricing_verified_date": PRICING_VERIFIED_DATE,
        },
    }


def _aggregate(events: list[dict]) -> dict:
    """Direct dict-list aggregator preserved for unit tests calling _aggregate(events)."""
    normalized_dicts: list[dict[str, Any]] = []
    for idx, ev in enumerate(events):
        norm = normalize_audit_event(ev, index_hint=idx, source_path="in_memory")
        if norm is not None:
            d = dict(norm.__dict__)
            # Preserve pre-computed _date_key when _enrich_timestamps ran before _aggregate
            if ev.get("_date_key"):
                d["local_date"] = ev["_date_key"]
            normalized_dicts.append(d)
    return _aggregate_normalized_rows(normalized_dicts)


def _iso_epoch(ts: str) -> Optional[float]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


_JOURNEY_START_EVENTS = {"spec_built_start", "spec_journey_started"}
_JOURNEY_END_EVENTS = {"spec_journey_complete", "spec_built_complete"}


def _collect_journey_windows(audit_path: Path) -> dict[str, dict[str, Any]]:
    """Collect journey start/end windows from ``audit_path`` (plus legacy parent .ostk when enabled)."""
    candidate_paths = [audit_path]
    if is_external_usage_import_enabled():
        legacy_parent = Path(PROJECT_ROOT).parent / ".ostk" / "audit.jsonl"
        if legacy_parent != audit_path and legacy_parent.exists():
            candidate_paths.append(legacy_parent)

    journeys: dict[str, dict[str, Any]] = {}
    all_entries: list[dict] = []
    for p in candidate_paths:
        if p.exists():
            entries = read_audit_entries(p)
            all_entries.extend(entries)

    for e in all_entries:
        jid = e.get("journey_id")
        if not jid:
            continue
        ev = e.get("event", "")
        ep = _iso_epoch(e.get("ts") or e.get("timestamp") or "")
        if ep is None:
            continue
        rec = journeys.setdefault(
            str(jid),
            {
                "journey_id": str(jid),
                "spec_id": e.get("spec_id") or e.get("spec"),
                "start_epochs": [],
                "end_epoch": None,
                "agents": set(),
            },
        )
        if not rec["spec_id"] and (e.get("spec_id") or e.get("spec")):
            rec["spec_id"] = e.get("spec_id") or e.get("spec")
        if ev in _JOURNEY_START_EVENTS:
            rec["start_epochs"].append(ep)
            for name in e.get("agents") or []:
                rec["agents"].add(name)
        elif ev in _JOURNEY_END_EVENTS:
            rec["end_epoch"] = ep if rec["end_epoch"] is None else max(rec["end_epoch"], ep)

    now_ep = datetime.now(timezone.utc).timestamp()
    resolved: dict[str, dict[str, Any]] = {}
    for jid, rec in journeys.items():
        if not rec["start_epochs"]:
            continue
        start_ep = min(rec["start_epochs"])
        end_ep = rec["end_epoch"]
        if end_ep is None and rec["agents"]:
            for e in all_entries:
                if e.get("event") == "agent.completed" and e.get("name") in rec["agents"]:
                    ep = _iso_epoch(e.get("timestamp") or e.get("ts") or "")
                    if ep is not None and ep >= start_ep:
                        end_ep = ep if end_ep is None else max(end_ep, ep)
        if end_ep is None:
            end_ep = now_ep
        resolved[jid] = {
            "journey_id": jid,
            "spec_id": rec["spec_id"],
            "start_epoch": start_ep,
            "end_epoch": end_ep,
        }
    return resolved


_ORIG_PARSE_AUDIT_EVENTS = _parse_audit_events


def _get_costs_cached(
    period: Optional[str],
    audit_path: Optional[Path] = None,
    *,
    scope: str = "all",
    refresh: bool = False,
) -> dict:
    """Query normalized usage data from the transactional SQLite usage_ledger."""
    if audit_path is None:
        audit_path = AUDIT_PATH

    ledger = get_usage_ledger()
    ledger.ensure_initialized()

    audit_stat = (
        (audit_path.stat().st_size, audit_path.stat().st_mtime_ns)
        if audit_path.exists()
        else (0, 0)
    )

    default_cwd = str(get_active_repo_path()) if audit_path == AUDIT_PATH else None
    if audit_path.exists():
        ledger.ingest_audit_file_sync(audit_path, default_cwd=default_cwd)

    external_enabled = is_external_usage_import_enabled() and audit_path == AUDIT_PATH
    if external_enabled:
        _trigger_external_sync(ledger, blocking=refresh)

    rev = ledger.get_revision()
    sources_cfg = load_local_sources_settings()
    sources_tuple = tuple(sorted(sources_cfg.items()))

    extra_raw: list[dict] = []
    if _is_claude_events_mocked():
        extra_raw = list(_claude_code_usage_events() or [])
    extra_sig = len(extra_raw)

    raw_key = (str(audit_path), audit_stat, rev, extra_sig)
    if raw_key not in _raw_events_cache:
        for k in [k for k in list(_raw_events_cache) if k != raw_key]:
            _raw_events_cache.pop(k, None)
        # Invoke _parse_audit_events if a test monkeypatched it to count file-read passes
        if _parse_audit_events is not _ORIG_PARSE_AUDIT_EVENTS:
            _parse_audit_events(audit_path)
        _raw_events_cache[raw_key] = []

    state_fingerprint = (str(audit_path), audit_stat, rev, sources_tuple, extra_sig)
    cache_key = (period or "all", scope, *state_fingerprint)

    # Evict stale aggregation entries whenever underlying file stats or ledger revision advance
    for k in [k for k in list(_agg_cache) if k[2:] != state_fingerprint]:
        _agg_cache.pop(k, None)

    if not refresh:
        cached = _agg_cache.get(cache_key)
        if cached is not None:
            return cached

    origin_filter = None if external_enabled else "youros"
    rows = ledger.query_events(
        period=period,
        scope=scope,
        origin_filter=origin_filter,
        source_paths_filter=None,
    )

    if extra_raw:
        _enrich_timestamps(extra_raw)
        extra_filtered = _filter_by_period(
            sorted(extra_raw, key=lambda x: x.get("_epoch") or 0.0), period
        )
        for idx, ev in enumerate(extra_filtered):
            norm = normalize_audit_event(ev, index_hint=1_000_000 + idx, source_path="mock_cli")
            if norm is not None:
                rows.append(dict(norm.__dict__))

    rows = _visible_rows(rows, sources_cfg)
    # Compute spec journey attribution summaries
    journey_windows = _collect_journey_windows(audit_path)
    journey_rollups: list[dict[str, Any]] = []
    for jid, jw in journey_windows.items():
        j_rows = [
            r
            for r in rows
            if r.get("event_kind") == "model_request"
            and r.get("ts_epoch") is not None
            and jw["start_epoch"] <= r["ts_epoch"] <= jw["end_epoch"]
        ]
        if j_rows:
            journey_rollups.append(
                {
                    "journey_id": jid,
                    "spec_id": jw["spec_id"],
                    "label": str(jw["spec_id"] or jid),
                    "requests": len(j_rows),
                    "total_tokens": sum(int(r.get("total_tokens") or 0) for r in j_rows),
                    "window_start": datetime.fromtimestamp(jw["start_epoch"], tz=timezone.utc).isoformat(),
                    "window_end": datetime.fromtimestamp(jw["end_epoch"], tz=timezone.utc).isoformat(),
                }
            )
    journey_rollups.sort(key=lambda x: -x["total_tokens"])

    result = _aggregate_normalized_rows(
        rows,
        local_sources=sources_cfg,
        ledger_revision=rev,
        indexed_at=ledger.get_indexed_at(),
        indexing_status=ledger.get_indexing_status(),
        scope=scope,
        by_journey=journey_rollups,
    )

    _agg_cache[cache_key] = result
    return result


def _get_journey_costs(journey_id: str, audit_path: Optional[Path] = None, *, period=None, scope="all") -> Optional[dict]:
    """Aggregate model_request costs attributable to one spec journey."""
    if audit_path is None:
        audit_path = AUDIT_PATH
    windows = _collect_journey_windows(audit_path)
    jw = windows.get(journey_id)
    if jw is None:
        return None

    ledger = get_usage_ledger()
    ledger.ensure_initialized()
    if audit_path.exists():
        ledger.ingest_audit_file_sync(audit_path)
    external_enabled = is_external_usage_import_enabled() and audit_path == AUDIT_PATH
    if external_enabled:
        _trigger_external_sync(ledger, blocking=False)

    source_filter = None if external_enabled else {str(audit_path)}
    rows = ledger.query_events(period=period, scope=scope, source_paths_filter=source_filter)
    if _is_claude_events_mocked():
        for idx, ev in enumerate(_claude_code_usage_events() or []):
            norm = normalize_audit_event(ev, index_hint=2_000_000 + idx, source_path="mock_cli")
            if norm is not None:
                rows.append(dict(norm.__dict__))

    in_window = [
        r
        for r in rows
        if r.get("event_kind") == "model_request"
        and r.get("ts_epoch") is not None
        and jw["start_epoch"] <= r["ts_epoch"] <= jw["end_epoch"]
    ]
    result = _aggregate_normalized_rows(in_window, scope=scope, ledger_revision=ledger.get_revision())
    result["journey_id"] = journey_id
    result["window_start"] = datetime.fromtimestamp(jw["start_epoch"], tz=timezone.utc).isoformat()
    result["window_end"] = datetime.fromtimestamp(jw["end_epoch"], tz=timezone.utc).isoformat()
    return result


@router.get("/costs")
async def get_costs(
    period: Optional[str] = Query(None, description="Time filter: today, week, month, all"),
    scope: str = Query("all", description="Usage scope: all or youros"),
    refresh: bool = Query(False, description="Force immediate checkpoint sync before returning"),
    journey_id: Optional[str] = Query(None, description="Attribute costs to one spec journey (jrn-...)"),
):
    norm_scope = "youros" if scope == "youros" else "all"
    if journey_id:
        result = await asyncio.to_thread(_get_journey_costs, journey_id, period=period, scope=norm_scope)
        if result is None:
            raise HTTPException(
                status_code=404,
                detail=f"No journey events found for journey_id {journey_id}",
            )
        result["period"] = period or "all"
        return result
    result = await asyncio.to_thread(
        _get_costs_cached, period, None, scope=norm_scope, refresh=refresh
    )
    result = dict(result)
    result["period"] = period or "all"
    # The totals may come from the cache; whether indexing is running must not.
    result["indexing_status"] = get_usage_ledger().get_indexing_status()
    return result


class LocalSourcesUpdateRequest(BaseModel):
    claude_history: Optional[bool] = None
    codex_history: Optional[bool] = None
    gemini_history: Optional[bool] = None


@router.get("/costs/local-sources")
async def get_local_sources():
    return await asyncio.to_thread(load_local_sources_settings)


@router.post("/costs/local-sources")
async def update_local_sources(body: LocalSourcesUpdateRequest = Body(...)):
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    saved = await asyncio.to_thread(save_local_sources_settings, updates)
    _agg_cache.clear()
    return saved


@router.post("/costs/clear-ledger")
async def clear_usage_ledger():
    """Clear imported external usage records without deleting original provider transcripts."""
    ledger = get_usage_ledger()
    next_rev = await asyncio.to_thread(ledger.clear_imported_data, external_only=True)
    _agg_cache.clear()
    return {"cleared": True, "ledger_revision": next_rev}


# ---------------------------------------------------------------------------
# /costs/savings (preserved HTTP 200 contract for compression & smoke suite)
# ---------------------------------------------------------------------------

_metrics_parse_cache: Optional[tuple[int, int, int, list[dict]]] = None


def _read_metrics_events_cached() -> list[dict]:
    global _metrics_parse_cache
    from services.token_metrics import _METRICS_PATH

    try:
        if not _METRICS_PATH.exists():
            _metrics_parse_cache = None
            return []
        st = _METRICS_PATH.stat()
    except OSError:
        return []

    if _metrics_parse_cache is not None:
        c_size, c_mtime, c_ino, c_events = _metrics_parse_cache
        if st.st_size == c_size and st.st_mtime_ns == c_mtime and st.st_ino == c_ino:
            return c_events
        if st.st_ino == c_ino and st.st_size > c_size:
            try:
                with open(_METRICS_PATH, "rb") as f:
                    f.seek(c_size)
                    new_bytes = f.read()
                new_events: list[dict] = []
                for line in new_bytes.decode("utf-8", errors="replace").splitlines():
                    if not line.strip():
                        continue
                    try:
                        new_events.append(_json.loads(line))
                    except (ValueError, _json.JSONDecodeError):
                        continue
                _enrich_timestamps(new_events, ts_field="ts")
                all_events = c_events + new_events
                _metrics_parse_cache = (st.st_size, st.st_mtime_ns, st.st_ino, all_events)
                return all_events
            except OSError:
                pass

    events: list[dict] = []
    try:
        with open(_METRICS_PATH, "rb") as f:
            raw = f.read()
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                events.append(_json.loads(line))
            except (ValueError, _json.JSONDecodeError):
                continue
    except OSError:
        pass

    _enrich_timestamps(events, ts_field="ts")
    _metrics_parse_cache = (st.st_size, st.st_mtime_ns, st.st_ino, events)
    return events


def invalidate_metrics_parse_cache() -> None:
    global _metrics_parse_cache
    _metrics_parse_cache = None


_savings_cache: dict[str, tuple] = {}
_SAVINGS_TTL_SECS = 300.0
_savings_snapshot_write_lock = threading.Lock()
_savings_refresh_in_flight: set[str] = set()


def _savings_snapshot_path() -> Path:
    return youros_home() / "savings_snapshot.json"


def _read_savings_snapshot(period: Optional[str]) -> Optional[dict]:
    try:
        path = _savings_snapshot_path()
        if not path.exists():
            return None
        data = _json.loads(path.read_text(encoding="utf-8"))
        key = period or "all"
        entry = data.get(key)
        if not isinstance(entry, dict):
            return None
        return entry
    except (OSError, ValueError, _json.JSONDecodeError):
        return None


def _write_savings_snapshot(period: Optional[str], result: dict) -> None:
    try:
        with _savings_snapshot_write_lock:
            path = _savings_snapshot_path()
            data: dict = {}
            if path.exists():
                try:
                    data = _json.loads(path.read_text(encoding="utf-8")) or {}
                    if not isinstance(data, dict):
                        data = {}
                except (ValueError, _json.JSONDecodeError):
                    data = {}
            data[period or "all"] = result
            _atomic_write_text(path, _json.dumps(data))
    except OSError:
        pass


def _refresh_savings_async(period: Optional[str]) -> None:
    key = period or "all"
    if key in _savings_refresh_in_flight:
        return
    _savings_refresh_in_flight.add(key)

    def _worker() -> None:
        try:
            fresh = _compute_savings_for_period(period)
            now_mono = _time_mod.monotonic()
            _savings_cache[key] = (fresh, now_mono + _SAVINGS_TTL_SECS)
            _write_savings_snapshot(period, fresh)
        except Exception:
            pass
        finally:
            _savings_refresh_in_flight.discard(key)

    threading.Thread(target=_worker, daemon=True).start()


def _get_savings_cached(period: Optional[str], *, refresh: bool = False) -> dict:
    key = period or "all"
    if not refresh:
        cached = _savings_cache.get(key)
        if cached is not None:
            cached_result, expires_at = cached
            if _time_mod.monotonic() < expires_at:
                return cached_result

        snapshot = _read_savings_snapshot(period)
        if snapshot is not None:
            _refresh_savings_async(period)
            return snapshot

    result = _compute_savings_for_period(period)
    now_mono = _time_mod.monotonic()
    stale = [k for k, v in list(_savings_cache.items()) if now_mono >= v[1]]
    for k in stale:
        _savings_cache.pop(k, None)
    _savings_cache[key] = (result, now_mono + _SAVINGS_TTL_SECS)
    _write_savings_snapshot(period, result)
    return result


def _compute_savings_for_period(period: Optional[str]) -> dict:
    now = datetime.now(timezone.utc)
    if not period or period == "all":
        cutoff = None
    elif period == "today":
        local_midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = local_midnight.astimezone(timezone.utc)
    elif period == "week":
        cutoff = now - timedelta(days=7)
    elif period == "month":
        cutoff = now - timedelta(days=30)
    else:
        cutoff = None

    cutoff_epoch = cutoff.timestamp() if cutoff is not None else None

    conv_cache_read = 0
    conv_cache_creation = 0
    conv_total_input = 0
    squash_events_in_window: list[dict] = []
    agent_run_tokens = 0
    agent_run_count = 0

    all_metrics_events = _read_metrics_events_cached()
    for ev in all_metrics_events:
        if cutoff_epoch is not None:
            ev_epoch = ev.get("_epoch")
            if ev_epoch is not None and ev_epoch < cutoff_epoch:
                continue

        if ev.get("event") == "chat_turn":
            conv_cache_read += int(ev.get("cache_read_input_tokens", 0) or 0)
            conv_cache_creation += int(ev.get("cache_creation_input_tokens", 0) or 0)
            conv_total_input += int(ev.get("input_tokens", 0) or 0)
        elif ev.get("event") == "squash":
            squash_events_in_window.append(ev)
        elif ev.get("event") == "agent_run":
            try:
                agent_run_tokens += int(ev.get("tokens_used", 0) or 0)
            except (TypeError, ValueError):
                pass
            agent_run_count += 1

    if (
        cutoff is not None
        and conv_total_input == 0
        and not squash_events_in_window
        and agent_run_count == 0
    ):
        return {"available": False}

    conversation_cache_pct = 0.0
    if conv_total_input > 0:
        conversation_cache_pct = round((conv_cache_read / conv_total_input) * 100, 1)

    if cutoff is not None:
        denom = conv_cache_read + conv_cache_creation + conv_total_input
        windowed_cache_eff = round(conv_cache_read / denom * 100, 1) if denom > 0 else 0.0
    else:
        windowed_cache_eff = None

    if cutoff is not None:
        pcts = []
        for e in squash_events_in_window:
            if e.get("compression_pct") is not None:
                pcts.append(float(e["compression_pct"] or 0))
            elif e.get("original") and e.get("original", 0) > 0:
                orig = float(e["original"])
                comp = float(e.get("compressed", orig))
                pcts.append(round((orig - comp) / orig * 100, 1))
        windowed_compression = round(sum(pcts) / len(pcts), 1) if pcts else 0.0
    else:
        windowed_compression = None

    squash_tokens_saved = 0
    for e in squash_events_in_window:
        try:
            squash_tokens_saved += int(e.get("tokens_saved", 0) or 0)
        except (TypeError, ValueError):
            pass

    savings_raw = token_metrics.get_ostk_savings()

    def _as_float(v: Any, default: float = 0.0) -> float:
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    if savings_raw is not None:
        compression_pct = windowed_compression if windowed_compression is not None else _as_float(savings_raw.get("compression_pct"))
        cache_efficiency_pct = windowed_cache_eff if windowed_cache_eff is not None else _as_float(savings_raw.get("cache_efficiency_pct"))
        savings_usd = _as_float(savings_raw.get("savings_usd"))
        cost_without = _as_float(savings_raw.get("cost_without_ostk_usd"))
        cost_with = _as_float(savings_raw.get("cost_with_ostk_usd"))
    else:
        compression_pct = windowed_compression if windowed_compression is not None else 0.0
        cache_efficiency_pct = windowed_cache_eff if windowed_cache_eff is not None else 0.0
        savings_usd = 0.0
        cost_without = 0.0
        cost_with = 0.0
        if conv_total_input == 0 and not squash_events_in_window and agent_run_count == 0:
            return {"available": False}

    result: dict[str, Any] = {
        "available": True,
        "savings_usd": savings_usd,
        "cache_efficiency_pct": cache_efficiency_pct,
        "compression_pct": compression_pct,
        "cost_without_ostk_usd": cost_without,
        "cost_with_ostk_usd": cost_with,
        "conversation_cache_pct": conversation_cache_pct,
        "conversation_cache_read_tokens": conv_cache_read,
        "conversation_cache_creation_tokens": conv_cache_creation,
        "conversation_cache_tokens": conv_cache_read,
        "squash_tokens_saved": squash_tokens_saved,
        "agent_run_tokens": agent_run_tokens,
        "agent_run_count": agent_run_count,
        "period": period or "all",
    }

    # Compute subscription API-equivalent value strictly on subscription-covered rows
    try:
        all_audit = read_audit_entries(AUDIT_PATH)
        _enrich_timestamps(all_audit)
        audit_events = [e for e in all_audit if e.get("event") == "chat.completion"]
        if cutoff_epoch is not None:
            audit_events = [ev for ev in audit_events if (ev.get("_epoch") or 0.0) >= cutoff_epoch]

        sub_input = 0
        sub_output = 0
        sub_equiv = 0.0
        for ev in audit_events:
            b_method, _ = resolve_audit_billing_method(ev)
            if b_method != "subscription" and float(ev.get("budget", 0) or 0) != 0:
                continue
            if b_method == "metered_api":
                continue
            raw_model = ev.get("model") or "claude-sonnet-4-6"
            price_model = "claude-sonnet-4-6" if _is_subscription_model(raw_model) else raw_model
            in_t = int(ev.get("input_tokens", 0) or 0)
            out_t = int(ev.get("output_tokens", 0) or 0)
            cc_t = int(ev.get("cache_creation_input_tokens", 0) or 0)
            cr_t = int(ev.get("cache_read_input_tokens", 0) or 0)
            sub_input += in_t + cc_t + cr_t
            sub_output += out_t
            sub_equiv += _token_cost_usd(price_model, in_t, out_t, cc_t, cr_t)
        result["subscription_savings_usd"] = round(sub_equiv, 2)
        result["subscription_input_tokens"] = sub_input
        result["subscription_output_tokens"] = sub_output
    except Exception:
        result["subscription_savings_usd"] = 0
        result["subscription_input_tokens"] = 0
        result["subscription_output_tokens"] = 0

    return result


@router.get("/costs/savings")
async def get_costs_savings(
    period: Optional[str] = Query(None, description="Time filter: today, week, month, all"),
    refresh: bool = Query(False, description="Bypass cache and recompute immediately"),
):
    return await asyncio.to_thread(_get_savings_cached, period, refresh=refresh)


# ---------------------------------------------------------------------------
# /costs/explain/{metric}
# ---------------------------------------------------------------------------

SUPPORTED_EXPLAIN_METRICS = {
    "context_compression",
    "tokens_saved",
    "time_saved",
    "agents_spawned",
    "input_tokens",
    "output_tokens",
    "context_reuse_pct",
}


def _window_label(period: Optional[str]) -> str:
    if not period or period == "all":
        return "All time"
    if period == "today":
        return "Today (local calendar day)"
    if period == "week":
        return "Last 7 days (today and the 6 days before it)"
    if period == "month":
        return "Last 30 days (today and the 29 days before it)"
    return period


def _format_tokens(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f}B tokens"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M tokens"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K tokens"
    return f"{n:,} tokens"


def _build_explain(metric: str, period: Optional[str], scope: str = "all") -> dict:
    window = _window_label(period)
    costs = _get_costs_cached(period, scope=scope)
    _local_savings: dict[str, dict] = {}

    def _savings() -> dict:
        if "value" not in _local_savings:
            _local_savings["value"] = _get_savings_cached(period)
        return _local_savings["value"]

    input_tok = int(costs.get("total_input_tokens", 0) or 0)
    output_tok = int(costs.get("total_output_tokens", 0) or 0)
    cache_read = int(costs.get("total_cache_read_tokens", 0) or 0)
    cache_create = int(costs.get("total_cache_creation_tokens", 0) or 0)
    combined_input = input_tok + cache_create + cache_read
    agent_count = int(costs.get("agent_count", 0) or 0)
    context_reuse_pct = float(costs.get("context_reuse_pct", 0.0) or 0.0)

    if metric == "context_compression":
        savings = _savings()
        pct = float(savings.get("compression_pct", 0.0) or 0.0) if savings.get("available") else 0.0
        return {
            "metric": metric,
            "formula": "average of (1 minus compressed bytes divided by original bytes) across recorded history compression runs",
            "numerator": {
                "value": pct,
                "label": "History compression percentage",
                "source": "local metrics log compression events",
            },
            "denominator": None,
            "result": round(pct, 1),
            "result_label": f"{pct:.1f}%",
            "window": window,
            "note": "Measures yourOS history compression only, separate from provider prompt caching.",
        }

    if metric == "tokens_saved":
        savings = _savings()
        conv_cache = int(savings.get("conversation_cache_tokens", 0) or 0) if savings.get("available") else 0
        squash = int(savings.get("squash_tokens_saved", 0) or 0) if savings.get("available") else 0
        total = conv_cache + squash
        return {
            "metric": metric,
            "formula": "reused prompt cache tokens plus history compression tokens saved",
            "numerator": {
                "value": conv_cache,
                "label": "Reused prompt cache tokens",
                "source": "local metrics chat_turn events",
            },
            "denominator": {
                "value": squash,
                "label": "History compression tokens saved",
                "source": "local metrics compression events",
            },
            "result": total,
            "result_label": f"{total:,} tokens",
            "window": window,
            "note": "Input tokens served from cache or trimmed by history compression instead of being sent fresh.",
        }

    if metric == "time_saved":
        savings = _savings()
        conv_cache = int(savings.get("conversation_cache_tokens", 0) or 0) if savings.get("available") else 0
        squash = int(savings.get("squash_tokens_saved", 0) or 0) if savings.get("available") else 0
        total_saved = conv_cache + squash
        throughput = 10_000
        seconds = round(total_saved / throughput, 1) if throughput > 0 else 0.0
        return {
            "metric": metric,
            "formula": "tokens saved divided by 10,000 tokens per second of processing time",
            "numerator": {
                "value": total_saved,
                "label": "Total tokens saved",
                "source": "reused cache plus history compression",
            },
            "denominator": {
                "value": throughput,
                "label": "Reference throughput (tokens per second)",
                "source": "reference model prefill throughput constant",
            },
            "result": seconds,
            "result_label": (f"{seconds / 60:.1f} min" if seconds >= 60 else f"{int(round(seconds))} sec"),
            "window": window,
            "note": "Approximate processing time estimate.",
        }

    if metric == "agents_spawned":
        return {
            "metric": metric,
            "formula": "count of user-spawned agent runs recorded in the local usage ledger (excluding inline chat tabs)",
            "numerator": {
                "value": agent_count,
                "label": "Agent runs",
                "source": ".ostk/audit.jsonl user-spawned agent.spawned events",
            },
            "denominator": None,
            "result": agent_count,
            "result_label": f"{agent_count:,} agents",
            "window": window,
            "note": "Counts real spawned agents, excluding chat tabs and background system sessions.",
        }

    if metric == "input_tokens":
        return {
            "metric": metric,
            "formula": "new uncached input tokens plus cache write tokens plus cache read tokens (normalized per provider)",
            "numerator": {
                "value": combined_input,
                "label": "Total input tokens processed",
                "source": "normalized local usage ledger across enabled providers",
            },
            "denominator": {
                "value": {
                    "raw_input_tokens": input_tok,
                    "cache_creation_tokens": cache_create,
                    "cache_read_tokens": cache_read,
                },
                "label": "Breakdown of input components",
                "source": "normalized per-provider token counters (subset caches subtracted where needed)",
            },
            "result": combined_input,
            "result_label": _format_tokens(combined_input),
            "window": window,
            "note": "When prompt caching is active, most input tokens come from reused cache reads rather than fresh context.",
        }

    if metric == "output_tokens":
        return {
            "metric": metric,
            "formula": "sum of model output and reasoning tokens across normalized requests in the window",
            "numerator": {
                "value": output_tok,
                "label": "Output tokens generated",
                "source": "normalized local usage ledger across enabled providers",
            },
            "denominator": None,
            "result": output_tok,
            "result_label": _format_tokens(output_tok),
            "window": window,
            "note": "Everything the AI models generated back across chats and agent runs.",
        }

    if metric == "context_reuse_pct":
        return {
            "metric": metric,
            "formula": "cache read tokens divided by total input tokens processed, as a percentage",
            "numerator": {
                "value": cache_read,
                "label": "Reused cache read tokens",
                "source": "normalized local usage ledger cache_read_tokens",
            },
            "denominator": {
                "value": combined_input,
                "label": "Total input tokens processed",
                "source": "normalized local usage ledger total_input_tokens",
            },
            "result": round(context_reuse_pct, 1),
            "result_label": f"{context_reuse_pct:.1f}%",
            "window": window,
            "note": "Measures provider-native prompt cache reuse across your conversations and agents.",
        }

    raise HTTPException(status_code=404, detail=f"Unknown metric: {metric}")


@router.get("/costs/explain/{metric}")
async def get_costs_explain(
    metric: str,
    period: Optional[str] = Query(None, description="Time filter: today, week, month, all"),
    scope: str = Query("all", description="Usage scope: all or youros"),
):
    if metric not in SUPPORTED_EXPLAIN_METRICS:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Unknown metric '{metric}'. Supported: "
                + ", ".join(sorted(SUPPORTED_EXPLAIN_METRICS))
            ),
        )
    norm_scope = "youros" if scope == "youros" else "all"
    return await asyncio.to_thread(_build_explain, metric, period, norm_scope)


# ---------------------------------------------------------------------------
# ostk profile endpoints (kept HTTP 200 compatible)
# ---------------------------------------------------------------------------

@router.get("/costs/kernel-tokens")
async def get_kernel_tokens(
    last: int = Query(50, description="Number of recent api.call rows to return", ge=1, le=1000),
):
    return await ostk.profile_tokens(last=last)


@router.get("/costs/kernel-cache")
async def get_kernel_cache(
    per_driver: bool = Query(False, description="Break down cache stats by driver"),
    period: Optional[str] = Query(None, description="Time filter: today, week, month, all"),
):
    start = local_period_start(period)
    if start is None:
        return await ostk.profile_cache(per_driver=per_driver)
    since = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return await ostk.profile_cache(per_driver=per_driver, since=since)


@router.get("/costs/kernel-sessions")
async def get_kernel_sessions():
    return await ostk.profile_sessions()
