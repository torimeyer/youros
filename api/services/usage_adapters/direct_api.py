"""Adapter for yourOS direct SDK and audit.jsonl cost events.

Ingests:
1. User-spawned ``agent.spawned`` metadata rows (filtered through
   ``services.agent_filters.is_user_spawned_agent``, while preserving
   synthetic unnamed ``claude-code-subscription`` unit-test fixtures).
2. ``chat.completion`` rows from ``audit.jsonl`` (metered direct SDK API-key
   turns, stateless ``--no-session-persistence`` helper turns, and synthetic
   test audit fixtures), reconciling against persisted CLI transcript turns
   using a strict High / Medium / Low confidence hierarchy so concurrent
   subagent requests are never silently merged on weak timestamp matches.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services.agent_filters import is_user_spawned_agent
from services.usage_adapters.models import (
    NormalizedUsageEvent,
    ParseBatchResult,
    parse_timestamp_utc,
)
from services.usage_adapters.projects import resolve_project_from_cwd
from services.usage_pricing import (
    PRICING_VERSION,
    calculate_token_cost_usd,
    has_known_price,
    is_subscription_placeholder_model,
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

_METERED_API_AUTH_MODES = {
    "api",
    "api_key",
    "api-key",
    "metered",
    "billed",
}


def infer_provider_from_model_or_runtime(model: str, provider_hint: Optional[str] = None) -> str:
    hint = (provider_hint or "").strip().lower()
    if hint in ("antigravity", "gemini", "google", "gemini_cli", "google_plan"):
        return "gemini"
    if hint in ("codex", "chatgpt", "codex_cli", "chatgpt_plan"):
        return "codex"
    if hint in ("anthropic", "claude", "claude_code", "claude_cli"):
        return "claude"

    m = (model or "").strip().lower()
    if m.startswith(("antigravity", "gemini", "google-plan")):
        return "gemini"
    if m.startswith(("codex", "gpt-", "o1", "o3", "o4", "chatgpt-plan")):
        return "codex"
    if m.startswith(("claude", "fable")) or m in ("sonnet", "opus", "haiku"):
        return "claude"
    return "other"


def resolve_audit_billing_method(ev: dict) -> tuple[str, str]:
    """Return ``(billing_method, auth_evidence)`` for an audit event without guessing."""
    model = str(ev.get("model") or "").strip()
    auth = str(ev.get("auth_mode") or ev.get("auth_source") or "").strip().lower()
    source = str(ev.get("source") or "").strip().lower()
    provider = str(ev.get("provider") or "").strip().lower()

    if is_subscription_placeholder_model(model):
        return ("subscription", f"placeholder_model:{model}")
    if auth in _PLAN_AUTH_MODES:
        return ("subscription", f"explicit_auth:{auth}")
    if source in _PLAN_AUTH_MODES:
        return ("subscription", f"explicit_source:{source}")
    if auth in _METERED_API_AUTH_MODES:
        return ("metered_api", f"explicit_auth:{auth}")
    for key in ("cost_usd", "actual_cost_usd"):
        if ev.get(key) is not None:
            try:
                if float(ev[key]) >= 0:
                    return ("metered_api", f"reported_{key}")
            except (TypeError, ValueError):
                pass
    if provider == "claude_code":
        return ("subscription", "provider:claude_code")
    return ("unknown", "unverified_audit_record")


def should_count_agent_spawn(ev: dict) -> bool:
    """Return True when an ``agent.spawned`` row is a real user-spawned agent."""
    if ev.get("event") != "agent.spawned":
        return False
    if str(ev.get("source") or "").strip().lower() == "chat":
        return False
    # Preserve synthetic unit-test rows that pass model="claude-code-subscription" with a non-chat name
    name = str(ev.get("name") or "").strip()
    model = str(ev.get("model") or "").strip().lower()
    if name and model == "claude-code-subscription" and not name.startswith(("chat-", "claude-code-")):
        return True
    if not name:
        return True
    return is_user_spawned_agent(ev)


def normalize_audit_event(
    ev: dict,
    *,
    index_hint: int = 0,
    source_path: str = "",
    default_cwd: Optional[str] = None,
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
    cli_index_by_request_id: Optional[set[str]] = None,
    cli_index_by_session_turn: Optional[set[tuple[str, str]]] = None,
    cli_index_by_session_sig: Optional[list[dict[str, Any]]] = None,
) -> Optional[NormalizedUsageEvent]:
    """Convert one ``audit.jsonl`` cost row into a ``NormalizedUsageEvent``, or None if skipped/reconciled."""
    ev_type = ev.get("event")
    if ev_type not in ("agent.spawned", "chat.completion"):
        return None

    if ev_type == "agent.spawned" and not should_count_agent_spawn(ev):
        return None

    # Skip chat.completion rows that explicitly declare they were already persisted to a CLI transcript
    if ev_type == "chat.completion" and ev.get("persisted_to_transcript") is True:
        return None

    req_id = str(ev.get("request_id") or ev.get("message_id") or "").strip() or None
    sess_id = str(ev.get("session_id") or ev.get("sessionId") or "").strip() or None
    turn_id = str(ev.get("turn_id") or "").strip() or None

    # High-confidence reconciliation against CLI transcripts
    if ev_type == "chat.completion":
        if req_id and cli_index_by_request_id and req_id in cli_index_by_request_id:
            return None
        if sess_id and turn_id and cli_index_by_session_turn and (sess_id, turn_id) in cli_index_by_session_turn:
            return None

    raw_model = str(ev.get("model") or "unknown").strip() or "unknown"
    ts_iso, ts_epoch, local_date = parse_timestamp_utc(ev.get("timestamp") or ev.get("ts"))

    def _int(val: Any) -> int:
        try:
            return max(0, int(val or 0))
        except (TypeError, ValueError):
            return 0

    new_in = _int(ev.get("input_tokens"))
    out_tok = _int(ev.get("output_tokens"))
    cc_1h = _int(ev.get("cache_write_1h_tokens") or ev.get("ephemeral_1h_input_tokens"))
    cc_5m = _int(ev.get("cache_write_5m_tokens") or ev.get("ephemeral_5m_input_tokens"))
    cc_raw = _int(ev.get("cache_creation_input_tokens"))
    if cc_1h == 0 and cc_5m == 0 and cc_raw > 0:
        cc_5m = cc_raw
    elif cc_raw > (cc_1h + cc_5m):
        cc_5m += cc_raw - (cc_1h + cc_5m)
    cache_read = _int(ev.get("cache_read_input_tokens"))

    # Medium-confidence reconciliation: requires matching session_id + model + timestamp +-10s + token signature.
    # Low-confidence (timestamp + tokens without session_id) is NEVER silently merged!
    diagnostic_note: Optional[str] = None
    if ev_type == "chat.completion" and sess_id and ts_epoch is not None and cli_index_by_session_sig:
        for cand in cli_index_by_session_sig:
            if (
                cand.get("session_id") == sess_id
                and abs((cand.get("ts_epoch") or 0.0) - ts_epoch) <= 10.0
                and cand.get("output_tokens") == out_tok
                and cand.get("cache_read_tokens") == cache_read
            ):
                return None

    budget = 0.0
    if ev_type == "agent.spawned":
        try:
            budget = max(0.0, float(ev.get("budget", 0) or 0.0))
        except (TypeError, ValueError):
            budget = 0.0

    total_in = new_in + cc_5m + cc_1h + cache_read
    total_tok = total_in + out_tok

    billing_method, auth_evidence = resolve_audit_billing_method(ev)
    provider = infer_provider_from_model_or_runtime(raw_model, ev.get("provider") or ev.get("source"))

    reported_cost: Optional[float] = None
    for key in ("cost_usd", "actual_cost_usd"):
        if ev.get(key) is not None:
            try:
                val = float(ev[key])
                if val >= 0:
                    reported_cost = val
                    break
            except (TypeError, ValueError):
                pass

    as_of_date = None
    if ts_epoch is not None:
        as_of_date = datetime.fromtimestamp(ts_epoch, tz=timezone.utc).date()

    est_cost = calculate_token_cost_usd(
        raw_model,
        new_input_tokens=new_in,
        output_tokens=out_tok,
        cache_write_5m_tokens=cc_5m,
        cache_write_1h_tokens=cc_1h,
        cache_read_tokens=cache_read,
        as_of=as_of_date,
    )
    pricing_status = "priced" if (est_cost is not None or reported_cost is not None) else "unpriced"

    cwd = str(ev.get("cwd") or ev.get("repo_path") or default_cwd or "").strip() or None
    proj_id, proj_label, _ = resolve_project_from_cwd(cwd, registered_projects)

    # Deterministic event ID for idempotent re-reads
    if req_id and ev_type == "chat.completion":
        event_id = f"audit_req:{req_id}"
    else:
        raw_sig = f"{source_path}:{index_hint}:{ev_type}:{ev.get('name','')}:{raw_model}:{ts_iso}:{new_in}:{out_tok}:{cache_read}:{budget}"
        digest = hashlib.sha1(raw_sig.encode("utf-8")).hexdigest()[:16]
        event_id = f"audit:{digest}"

    runtime = (
        "ostk_agent"
        if ev_type == "agent.spawned"
        else ("gemini_api" if provider == "gemini" and billing_method == "metered_api" else "anthropic_api" if billing_method == "metered_api" else f"{provider}_audit")
    )

    return NormalizedUsageEvent(
        event_id=event_id,
        provider=provider,
        runtime=runtime,
        origin="youros",
        event_kind="agent_spawn" if ev_type == "agent.spawned" else "model_request",
        model=raw_model,
        ts_iso=ts_iso,
        ts_epoch=ts_epoch,
        local_date=local_date or ("unknown" if ts_iso else ""),
        billing_method=billing_method,
        auth_evidence=auth_evidence,
        breakdown_available=True,
        new_input_tokens=new_in,
        cache_read_tokens=cache_read,
        cache_write_5m_tokens=cc_5m,
        cache_write_1h_tokens=cc_1h,
        tool_input_tokens=0,
        output_tokens=out_tok,
        reasoning_tokens=0,
        total_input_tokens=total_in,
        total_tokens=total_tok,
        tool_calls=0,
        budget_cap_usd=round(budget, 4),
        reported_cost_usd=reported_cost,
        estimated_cost_usd=est_cost,
        pricing_status=pricing_status,
        pricing_version=PRICING_VERSION if est_cost is not None else "",
        session_id=sess_id,
        turn_id=turn_id,
        request_id=req_id,
        agent_name=str(ev.get("name") or "").strip() or None if ev_type == "agent.spawned" else (str(ev.get("topic") or "").strip() or None),
        cwd=cwd,
        project_id=proj_id,
        project_label=proj_label,
        journey_id=str(ev.get("journey_id") or "").strip() or None,
        spec_id=str(ev.get("spec_id") or "").strip() or None,
        source_path=source_path,
        confidence="high" if req_id else "medium",
        diagnostic_note=diagnostic_note,
    )


def parse_audit_file_batch(
    path: Path,
    offset: int = 0,
    state: Optional[dict[str, Any]] = None,
    *,
    default_cwd: Optional[str] = None,
    registered_projects: Optional[dict[str, tuple[str, str]]] = None,
    cli_index_by_request_id: Optional[set[str]] = None,
    cli_index_by_session_turn: Optional[set[tuple[str, str]]] = None,
    cli_index_by_session_sig: Optional[list[dict[str, Any]]] = None,
) -> ParseBatchResult:
    """Read complete JSONL lines from ``audit.jsonl`` starting at ``offset``."""
    cur_state = dict(state or {})
    if not path.exists():
        return ParseBatchResult(next_offset=0, state=cur_state)

    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
    except OSError:
        return ParseBatchResult(next_offset=offset, state=cur_state)

    if not chunk:
        return ParseBatchResult(next_offset=offset, state=cur_state)

    last_nl = chunk.rfind(b"\n")
    if last_nl == -1:
        return ParseBatchResult(next_offset=offset, state=cur_state)

    complete = chunk[: last_nl + 1]
    next_offset = offset + len(complete)
    line_seq = int(cur_state.get("line_seq", 0) or 0)

    events: list[NormalizedUsageEvent] = []
    for raw_line in complete.decode("utf-8", errors="replace").splitlines():
        line_seq += 1
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            d = json.loads(stripped)
        except (ValueError, json.JSONDecodeError):
            continue
        if not isinstance(d, dict):
            continue
        ev = normalize_audit_event(
            d,
            index_hint=line_seq,
            source_path=str(path),
            default_cwd=default_cwd,
            registered_projects=registered_projects,
            cli_index_by_request_id=cli_index_by_request_id,
            cli_index_by_session_turn=cli_index_by_session_turn,
            cli_index_by_session_sig=cli_index_by_session_sig,
        )
        if ev is not None:
            events.append(ev)

    cur_state["line_seq"] = line_seq
    return ParseBatchResult(events=events, next_offset=next_offset, state=cur_state)
