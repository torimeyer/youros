"""Shared normalized accounting dataclasses for usage_ledger and provider adapters.

Every provider adapter converts its native log or SQLite rows into
``NormalizedUsageEvent`` and ``QuotaSnapshotRecord`` instances so that all
reporting, charting, billing summaries, and exports derive from one schema.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


def parse_timestamp_utc(ts_str: Optional[str]) -> tuple[str, Optional[float], str]:
    """Parse an ISO-8601 timestamp into (normalized_iso, utc_epoch, local_date_yyyy_mm_dd).

    Naive ISO timestamps without a timezone offset are treated as UTC rather
    than local time so historical logs never shift across midnight boundaries.
    """
    raw = (ts_str or "").strip()
    if not raw:
        return ("", None, "")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        epoch = dt.timestamp()
        local_date = dt.astimezone().strftime("%Y-%m-%d")
        return (dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), epoch, local_date)
    except (ValueError, TypeError, OverflowError):
        return (raw, None, "")


def parse_epoch_timestamp(epoch_val: Optional[float | int]) -> tuple[str, Optional[float], str]:
    """Convert a Unix epoch (seconds) into (utc_iso, epoch, local_date_yyyy_mm_dd)."""
    if epoch_val is None:
        return ("", None, "")
    try:
        ep = float(epoch_val)
        if ep <= 0:
            return ("", None, "")
        # Normalize millisecond epochs if passed
        if ep > 1e12:
            ep = ep / 1000.0
        dt = datetime.fromtimestamp(ep, tz=timezone.utc)
        local_date = dt.astimezone().strftime("%Y-%m-%d")
        return (dt.isoformat().replace("+00:00", "Z"), ep, local_date)
    except (ValueError, TypeError, OverflowError, OSError):
        return ("", None, "")


@dataclass(frozen=True)
class NormalizedUsageEvent:
    """Single normalized model request or user-spawned agent record."""

    event_id: str
    provider: str  # 'claude' | 'codex' | 'gemini' | 'other'
    runtime: str  # 'claude_cli' | 'codex_cli' | 'antigravity' | 'gemini_cli' | 'anthropic_api' | 'gemini_api' | 'ostk_agent'
    origin: str  # 'youros' | 'external'
    event_kind: str  # 'model_request' | 'agent_spawn'
    model: str
    ts_iso: str
    ts_epoch: Optional[float]
    local_date: str
    billing_method: str  # 'subscription' | 'metered_api' | 'unknown'
    auth_evidence: str  # e.g. 'cli_oauth_login', 'runtime_plan', 'api_key_explicit', 'unverified_historical'
    breakdown_available: bool = True
    new_input_tokens: Optional[int] = 0
    cache_read_tokens: Optional[int] = 0
    cache_write_5m_tokens: Optional[int] = 0
    cache_write_1h_tokens: Optional[int] = 0
    tool_input_tokens: Optional[int] = 0
    output_tokens: Optional[int] = 0
    reasoning_tokens: Optional[int] = 0
    total_input_tokens: Optional[int] = 0
    total_tokens: int = 0
    tool_calls: int = 0
    budget_cap_usd: float = 0.0
    reported_cost_usd: Optional[float] = None
    estimated_cost_usd: Optional[float] = None
    pricing_status: str = "unpriced"  # 'priced' | 'unpriced'
    pricing_version: str = ""
    session_id: Optional[str] = None
    turn_id: Optional[str] = None
    request_id: Optional[str] = None
    agent_name: Optional[str] = None
    parent_agent_id: Optional[str] = None
    cwd: Optional[str] = None
    project_id: str = "unattributed"
    project_label: str = "Unattributed"
    journey_id: Optional[str] = None
    spec_id: Optional[str] = None
    source_path: str = ""
    confidence: str = "high"
    diagnostic_note: Optional[str] = None


@dataclass(frozen=True)
class QuotaSnapshotRecord:
    """Account-scoped last-reported local quota or cooldown observation."""

    provider: str  # 'claude' | 'codex' | 'gemini'
    account_key: str  # stable account fingerprint or 'default'
    window_key: str  # 'five_hour' | 'seven_day'
    status: str  # 'ok' | 'cooldown_rejected' | 'unavailable'
    observed_at_epoch: float
    used_percent: Optional[float] = None
    resets_at_epoch: Optional[int] = None
    plan_tier: Optional[str] = None
    source_path: str = ""


@dataclass
class ParseBatchResult:
    """Result of reading complete records from a file starting at a byte offset."""

    events: list[NormalizedUsageEvent] = field(default_factory=list)
    quotas: list[QuotaSnapshotRecord] = field(default_factory=list)
    next_offset: int = 0
    state: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)
