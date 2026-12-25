"""
/api/usage: combined Claude, Gemini, and Codex usage status panel.

Source strategy (no stable CLI quota API exists):
- Claude: audit + transcript events, filtered by model prefix. Auth source is
  always "subscription" on this install (ANTHROPIC_API_KEY is stripped from
  spawn env per feedback_prefer_subscription_over_api_key.md).
- Gemini: same audit events, filtered to gemini, antigravity, and google-plan entries.
- Codex: same audit events, filtered to codex, gpt-, o1, o3, o4, and chatgpt-plan entries.
- Daily rolling window comes from the by_date aggregation in costs.py.
- Session-level token snapshot from `ostk profile tokens --json`.

What this does NOT include: Anthropic's server-side quota (reset date, hard
cap). That requires an authenticated call to the Anthropic account API which
is not yet wired. See docs/integrations/claude-usage.md.
"""
import asyncio
import json
import subprocess
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter

router = APIRouter(tags=["usage"])

_CLAUDE_PREFIXES = ("claude",)
_GEMINI_PREFIXES = ("gemini", "antigravity", "google-plan")
_CODEX_PREFIXES = ("codex", "gpt-", "o1", "o3", "o4", "chatgpt-plan")
_VALID_BILLING_KINDS = {"plan", "api", "estimate", "unavailable"}


def _is_model(model: str, prefixes: tuple[str, ...]) -> bool:
    m = (model or "").strip().lower()
    return any(m.startswith(p) for p in prefixes)


def _provider_billing_kind(
    by_model: list[dict],
    prefixes: tuple[str, ...],
    default_auth_source: str,
) -> str:
    """Resolve the billing kind for one provider across its matching model rows."""
    from routers.costs import _merge_billing_kind, classify_billing_bucket

    resolved: Optional[str] = None
    for m in by_model:
        model_name = m.get("model", "")
        if not _is_model(model_name, prefixes):
            continue
        explicit = m.get("billing_kind")
        if explicit in _VALID_BILLING_KINDS:
            kind = explicit
        else:
            has_tokens = (
                int(m.get("input_tokens", 0) or 0) + int(m.get("output_tokens", 0) or 0)
            ) > 0
            kind = classify_billing_bucket(
                model_name,
                auth_mode=default_auth_source,
                has_tokens=has_tokens,
            )
        resolved = _merge_billing_kind(resolved, kind)

    if resolved is not None:
        return resolved

    return classify_billing_bucket("", auth_mode=default_auth_source, has_tokens=False)


def _rolling_daily(by_date: list[dict], prefixes: tuple[str, ...], days: int = 5) -> list[dict]:
    today = date.today()
    window = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    index: dict[str, dict] = {d["date"]: d for d in by_date}

    result = []
    for day_str in window:
        row = index.get(day_str, {})
        result.append({
            "date": day_str,
            "messages": row.get("count", 0),
            "input_tokens": row.get("input_tokens", 0),
            "output_tokens": row.get("output_tokens", 0),
        })
    return result


def _model_totals(by_model: list[dict], prefixes: tuple[str, ...]) -> dict:
    total_messages = 0
    input_tokens = 0
    output_tokens = 0
    for m in by_model:
        if _is_model(m.get("model", ""), prefixes):
            total_messages += m.get("count", 0)
            input_tokens += m.get("input_tokens", 0)
            output_tokens += m.get("output_tokens", 0)
    return {
        "total_messages": total_messages,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }


async def _session_tokens() -> dict:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ostk", "profile", "tokens", "--json",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        return json.loads(stdout)
    except Exception:
        return {}


@router.get("/usage")
async def get_usage():
    """Return combined Claude, Gemini, and Codex usage state.

    Pulls from the same audit+transcript cache as /api/costs so there
    is no extra disk I/O. Session tokens come from ostk profile tokens.
    """
    from routers.costs import _get_costs_cached

    all_data, today_data = await asyncio.gather(
        asyncio.to_thread(_get_costs_cached, "all"),
        asyncio.to_thread(_get_costs_cached, "today"),
    )

    by_model: list[dict] = all_data.get("by_model", [])
    by_date_all: list[dict] = all_data.get("by_date", [])

    claude_totals = _model_totals(by_model, _CLAUDE_PREFIXES)
    gemini_totals = _model_totals(by_model, _GEMINI_PREFIXES)
    codex_totals = _model_totals(by_model, _CODEX_PREFIXES)

    claude_daily = _rolling_daily(by_date_all, _CLAUDE_PREFIXES)
    gemini_daily = _rolling_daily(by_date_all, _GEMINI_PREFIXES)
    codex_daily = _rolling_daily(by_date_all, _CODEX_PREFIXES)

    today_model_data = today_data.get("by_model", [])
    claude_today = _model_totals(today_model_data, _CLAUDE_PREFIXES)
    gemini_today = _model_totals(today_model_data, _GEMINI_PREFIXES)
    codex_today = _model_totals(today_model_data, _CODEX_PREFIXES)

    claude_billing_kind = _provider_billing_kind(by_model, _CLAUDE_PREFIXES, "subscription")
    gemini_billing_kind = _provider_billing_kind(by_model, _GEMINI_PREFIXES, "gemini_cli")
    codex_billing_kind = _provider_billing_kind(by_model, _CODEX_PREFIXES, "codex_cli")

    session_tokens = await _session_tokens()

    return {
        "claude": {
            "auth_source": "subscription",
            "billing_kind": claude_billing_kind,
            "messages_today": claude_today["total_messages"],
            "tokens_today": claude_today["input_tokens"] + claude_today["output_tokens"],
            "total_messages": claude_totals["total_messages"],
            "recent_daily": claude_daily,
            "session_tokens": session_tokens.get("aggregate", {}),
            "quota_available": False,
            "quota_note": "Subscription quota not available without Anthropic account API auth. See docs/integrations/claude-usage.md.",
        },
        "gemini": {
            "auth_source": "gemini_cli",
            "billing_kind": gemini_billing_kind,
            "messages_today": gemini_today["total_messages"],
            "tokens_today": gemini_today["input_tokens"] + gemini_today["output_tokens"],
            "total_messages": gemini_totals["total_messages"],
            "recent_daily": gemini_daily,
            "quota_available": False,
            "quota_note": "Gemini CLI has no native quota command. Usage sourced from local audit log.",
        },
        "codex": {
            "auth_source": "codex_cli",
            "billing_kind": codex_billing_kind,
            "messages_today": codex_today["total_messages"],
            "tokens_today": codex_today["input_tokens"] + codex_today["output_tokens"],
            "total_messages": codex_totals["total_messages"],
            "recent_daily": codex_daily,
            "quota_available": False,
            "quota_note": "Codex CLI has no native quota command. Usage comes from your local activity log.",
        },
    }
