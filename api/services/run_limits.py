"""Shared disk-backed limits, start gate, active clock, stop lifecycle, and human raises for runs.

Every unattended workflow or plan run agrees to one summary of limits before any
agent starts. Every agent spawn path checks ``may_i_start_agent`` against the
same persisted run record under ``exclusive_file_lock`` (with zero ``await``
calls while holding the lock), so concurrent builders, reviews, friends-review
peers, repairs, handoffs, retries, and unblocked tasks share one hard ceiling.

Damaged ``run_limits.json`` data is quarantined through ``damaged_files.load_json``
and raises ``DamagedFileError`` rather than silently resetting counters to empty.
"""

from __future__ import annotations

from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
import uuid

from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import load_json
from services import native_approval
from services.settings_store import get_review_gate_max_revisions
from services.youros_paths import data_path

DEFAULT_MAX_STARTS = 10
DEFAULT_MAX_REPAIR_ROUNDS_PER_FINDING = 2
DEFAULT_MAX_ACTIVE_MINUTES = 60
DEFAULT_MIN_USEFUL_SECONDS = 120
DEFAULT_WARNING_LEAD_SECONDS = 300
DEFAULT_RAISE_REQUEST_TTL_SECONDS = 900

ALLOWED_SCOPE = "worktree_only"
REQUIRED_APPROVALS: tuple[str, ...] = ("plan", "sensitive_action", "final_result")
ASKS_FOR_HELP_ON: tuple[str, ...] = (
    "limit_reached",
    "ai_unavailable",
    "unclear_result",
    "repairs_exhausted",
)
BILLING_MODES: frozenset[str] = frozenset({"subscription", "paid_key"})
ALLOWED_HUMAN_CONTROLLERS: frozenset[str] = native_approval.LOCAL_HOST_DEVICES | frozenset({"paired_phone_control"})
RAISABLE_LIMIT_FIELDS: frozenset[str] = frozenset(
    {
        "max_starts",
        "max_repair_rounds_per_finding",
        "max_active_minutes",
        "max_spend_usd",
    }
)
NON_RUNNABLE_STATUSES: frozenset[str] = frozenset(
    {
        "paused",
        "stopping",
        "stopped",
        "waiting_for_approval",
        "limit_reached",
        "interrupted",
        "paused_after_restart_working",
        "completed",
        "failed",
    }
)
TERMINAL_RUN_STATUSES: frozenset[str] = frozenset({"stopped", "completed", "failed"})

_LOCK = threading.RLock()
_REQUIRED_RUN_KEYS = frozenset(
    {
        "run_id",
        "status",
        "limits",
        "agreed_summary_digest",
        "starts_used",
        "reservations",
    }
)
_REQUIRED_RAISE_KEYS = frozenset(
    {
        "request_id",
        "run_id",
        "field",
        "old_value",
        "new_value",
        "expires_at",
    }
)
_EXHAUSTED_QUOTA_STATUSES = frozenset(
    {
        "cooldown_rejected",
        "exhausted",
        "rate_limited",
        "limit_reached",
    }
)
_FORBIDDEN_APPROVAL_METHODS = frozenset(
    {
        "one-time exception",
        "one_time_exception",
        "exception",
        "merge_anyway",
        "review.override",
        "agent",
        "ai",
        "workflow",
        "script",
        "saved_signin",
        "cached_session",
    }
)
_FORBIDDEN_APPROVAL_DEVICES = frozenset(
    {
        "agent",
        "ai",
        "workflow",
        "script",
        "paired_phone_view",
        "paired_phone_interact",
        "remote_unverified",
    }
)


class RunLimitsError(RuntimeError):
    """Base error for run limit agreement, start gate, state, or raise violations."""


class SummaryAgreementRequiredError(RunLimitsError):
    """Raised when a run lacks a matching agreed_summary_digest for the current summary."""

    def __init__(self, message: str, *, reason: str, current_summary: dict[str, Any]):
        super().__init__(message)
        self.reason = reason
        self.current_summary = current_summary


class UnboundedPaidRunError(RunLimitsError):
    """Raised when an unattended paid-key run includes a step that cannot bound cost."""


class RunAlreadyExistsError(RunLimitsError):
    """Raised when a second start click tries to create a duplicate run."""


class RunNotFoundError(RunLimitsError):
    """Raised when a mutating operation references an unknown run_id."""


class RunStateError(RunLimitsError):
    """Raised when an operation is invalid for the run's current lifecycle status."""


class UnauthorizedLimitRaiseError(RunLimitsError):
    """Raised when an AI, script, workflow, or non-control phone asks to raise or resume."""


class InvalidLimitRaiseError(RunLimitsError):
    """Raised when a limit raise targets a forbidden field or invalid value."""


class InvalidLimitRaiseApprovalError(RunLimitsError):
    """Raised when a limit raise approval receipt fails strict verification."""


class ExpiredLimitRaiseError(InvalidLimitRaiseApprovalError):
    """Raised when a limit raise request has expired before approval."""


def run_limits_path() -> Path:
    """Return the active run_limits.json path under YOUROS_HOME."""
    return data_path("run_limits.json")


def _now_epoch(now: Optional[float] = None) -> float:
    if now is not None:
        val = float(now)
        if not math.isfinite(val):
            raise RunLimitsError("Timestamp must be finite.")
        return val
    return time.time()


def _epoch_to_iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, TypeError, ValueError):
        return None


def _is_real_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _check_store(data: dict[str, Any]) -> None:
    """Validate on-disk structure so damaged_files.load_json quarantines corrupt records."""
    for section in ("runs", "raise_requests", "consumed_receipts"):
        if not isinstance(data.get(section, {}), dict):
            raise ValueError(f"{section} is not a dict")
    for run in data.get("runs", {}).values():
        if not isinstance(run, dict) or not (_REQUIRED_RUN_KEYS <= run.keys()):
            raise ValueError("a run record is incomplete")
        if not isinstance(run["limits"], dict):
            raise ValueError("run limits must be a dict")
        if not isinstance(run["reservations"], list):
            raise ValueError("run reservations must be a list")
        if not _is_strict_int(run["starts_used"]) or run["starts_used"] < 0:
            raise ValueError("run starts_used is invalid")
    for req in data.get("raise_requests", {}).values():
        if not isinstance(req, dict) or not (_REQUIRED_RAISE_KEYS <= req.keys()):
            raise ValueError("a raise request record is incomplete")


@contextmanager
def _store(*, save: bool = True) -> Iterator[dict[str, Any]]:
    """Read, mutate, and atomically save run_limits.json. Never await inside this lock."""
    file = run_limits_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    lock_file = file.with_name(f".{file.name}.lock")
    with _LOCK, exclusive_file_lock(lock_file):
        data = load_json(file, {}, check=_check_store)
        data.setdefault("runs", {})
        data.setdefault("raise_requests", {})
        data.setdefault("consumed_receipts", {})
        yield data
        if save:
            atomic_write_json(file, data)


def _normalize_step_providers(
    step_providers: Optional[dict[str, Any] | list[dict[str, Any]]],
    can_bound_cost_override: Optional[bool | dict[str, bool]] = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Return canonical step-provider list and whether every step can bound per-job cost."""
    normalized: list[dict[str, Any]] = []
    all_bounded = True

    if isinstance(can_bound_cost_override, bool) and not can_bound_cost_override:
        all_bounded = False

    def _override_for(step_id: str, default_val: bool) -> bool:
        if isinstance(can_bound_cost_override, bool):
            return bool(default_val and can_bound_cost_override)
        if isinstance(can_bound_cost_override, dict) and step_id in can_bound_cost_override:
            return bool(default_val and bool(can_bound_cost_override[step_id]))
        return default_val

    if step_providers is None:
        if isinstance(can_bound_cost_override, dict) and any(not bool(v) for v in can_bound_cost_override.values()):
            all_bounded = False
        return normalized, all_bounded

    if isinstance(step_providers, dict):
        for step_id in sorted(step_providers.keys(), key=lambda k: str(k)):
            raw_val = step_providers[step_id]
            sid = str(step_id).strip()
            if isinstance(raw_val, dict):
                prov = str(raw_val.get("provider") or "").strip().lower()
                raw_bound = raw_val.get("can_bound_cost", True)
                step_bound = _override_for(sid, bool(raw_bound))
                entry: dict[str, Any] = {
                    "step_id": sid,
                    "provider": prov,
                    "can_bound_cost": step_bound,
                }
                if "receives" in raw_val and raw_val["receives"] is not None:
                    entry["receives"] = raw_val["receives"]
                if "model" in raw_val and raw_val["model"] is not None:
                    entry["model"] = str(raw_val["model"])
            else:
                prov = str(raw_val or "").strip().lower()
                step_bound = _override_for(sid, True)
                entry = {
                    "step_id": sid,
                    "provider": prov,
                    "can_bound_cost": step_bound,
                }
            if not step_bound:
                all_bounded = False
            normalized.append(entry)
        return normalized, all_bounded

    if isinstance(step_providers, list):
        for idx, item in enumerate(step_providers):
            if not isinstance(item, dict):
                raise RunLimitsError("Each step_providers list item must be a dict.")
            sid = str(item.get("step_id") or item.get("id") or f"step-{idx + 1}").strip()
            prov = str(item.get("provider") or "").strip().lower()
            raw_bound = item.get("can_bound_cost", True)
            step_bound = _override_for(sid, bool(raw_bound))
            entry = {
                "step_id": sid,
                "provider": prov,
                "can_bound_cost": step_bound,
            }
            if "receives" in item and item["receives"] is not None:
                entry["receives"] = item["receives"]
            if "model" in item and item["model"] is not None:
                entry["model"] = str(item["model"])
            if not step_bound:
                all_bounded = False
            normalized.append(entry)
        return normalized, all_bounded

    raise RunLimitsError("step_providers must be a dict, a list of step dicts, or None.")


def _default_repair_rounds() -> int:
    try:
        val = int(get_review_gate_max_revisions())
        return max(0, val)
    except Exception:
        return DEFAULT_MAX_REPAIR_ROUNDS_PER_FINDING


def _compute_summary_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 1. Pre-Run Limits Summary & Agreement (3B)
# ---------------------------------------------------------------------------


def build_run_limits_summary(
    *,
    workflow_id: str = "",
    workflow_version: str | int = 1,
    step_providers: Optional[dict[str, Any] | list[dict[str, Any]]] = None,
    max_starts: int = DEFAULT_MAX_STARTS,
    max_repair_rounds_per_finding: Optional[int] = None,
    max_active_minutes: int | float = DEFAULT_MAX_ACTIVE_MINUTES,
    billing_mode: str = "subscription",
    allow_paid_key: bool = False,
    max_spend_usd: Optional[float] = None,
    spec_revision: str = "",
    can_bound_cost: Optional[bool | dict[str, bool]] = None,
) -> dict[str, Any]:
    """Build the pre-run limits summary and canonical summary_digest."""
    if not _is_strict_int(max_starts) or max_starts < 1:
        raise RunLimitsError("max_starts must be a whole number of at least 1.")

    resolved_repairs = (
        _default_repair_rounds()
        if max_repair_rounds_per_finding is None
        else max_repair_rounds_per_finding
    )
    if not _is_strict_int(resolved_repairs) or resolved_repairs < 0:
        raise RunLimitsError("max_repair_rounds_per_finding must be a non-negative whole number.")

    if not _is_real_number(max_active_minutes) or float(max_active_minutes) <= 0:
        raise RunLimitsError("max_active_minutes must be a finite positive number.")
    normalized_active_minutes: int | float = (
        int(max_active_minutes)
        if _is_strict_int(max_active_minutes)
        else float(max_active_minutes)
    )

    mode = str(billing_mode or "").strip().lower()
    if mode not in BILLING_MODES:
        raise RunLimitsError(f"Unsupported billing_mode '{billing_mode}'.")

    if mode == "subscription":
        if max_spend_usd is not None:
            if not _is_real_number(max_spend_usd) or float(max_spend_usd) != 0.0:
                raise RunLimitsError(
                    "Subscription runs spend $0.00; set billing_mode='paid_key' with allow_paid_key=True for a dollar cap."
                )
        resolved_spend = 0.0
    else:
        if allow_paid_key is not True:
            raise RunLimitsError(
                "Paid-key runs require explicit confirmation (allow_paid_key=True) and a finite dollar maximum."
            )
        if not _is_real_number(max_spend_usd) or float(max_spend_usd) <= 0.0:
            raise RunLimitsError(
                "Paid-key runs require a finite max_spend_usd greater than $0.00."
            )
        resolved_spend = round(float(max_spend_usd), 6)

    normalized_steps, all_costs_bounded = _normalize_step_providers(
        step_providers,
        can_bound_cost_override=can_bound_cost,
    )
    unattended_allowed = True if mode == "subscription" else bool(all_costs_bounded)

    wf_id_str = str(workflow_id or "").strip()
    wf_ver_norm: str | int = (
        int(workflow_version) if _is_strict_int(workflow_version) else str(workflow_version)
    )
    spec_rev_str = str(spec_revision or "").strip()

    digest_tuple_payload = {
        "workflow_id": wf_id_str,
        "workflow_version": wf_ver_norm,
        "step_providers": normalized_steps,
        "max_starts": int(max_starts),
        "max_repair_rounds_per_finding": int(resolved_repairs),
        "max_active_minutes": float(normalized_active_minutes),
        "billing_mode": mode,
        "max_spend_usd": resolved_spend,
        "spec_revision": spec_rev_str,
    }
    summary_digest = _compute_summary_digest(digest_tuple_payload)

    return {
        "workflow_id": wf_id_str,
        "workflow_version": wf_ver_norm,
        "spec_revision": spec_rev_str,
        "finished_means": "workflow_checks",
        "step_providers": normalized_steps,
        "max_starts": int(max_starts),
        "max_repair_rounds_per_finding": int(resolved_repairs),
        "max_active_minutes": normalized_active_minutes,
        "billing_mode": mode,
        "max_spend_usd": resolved_spend,
        "allowed_scope": ALLOWED_SCOPE,
        "required_approvals": list(REQUIRED_APPROVALS),
        "asks_for_help_on": list(ASKS_FOR_HELP_ON),
        "stop_behavior": "end_active_agents_start_nothing_new_keep_changes",
        "can_bound_cost": bool(all_costs_bounded),
        "unattended_allowed": unattended_allowed,
        "summary_digest": summary_digest,
    }


def create_agreed_run(
    run_id: str,
    *,
    agreed_summary_digest: Optional[str] = None,
    workflow_id: str = "",
    workflow_version: str | int = 1,
    step_providers: Optional[dict[str, Any] | list[dict[str, Any]]] = None,
    max_starts: int = DEFAULT_MAX_STARTS,
    max_repair_rounds_per_finding: Optional[int] = None,
    max_active_minutes: int | float = DEFAULT_MAX_ACTIVE_MINUTES,
    billing_mode: str = "subscription",
    allow_paid_key: bool = False,
    max_spend_usd: Optional[float] = None,
    spec_revision: str = "",
    can_bound_cost: Optional[bool | dict[str, bool]] = None,
    agreed_by: Optional[str] = None,
    request_id: Optional[str] = None,
    dedupe_key: Optional[str] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Persist an agreed run record after verifying the pre-run summary digest."""
    rid = str(run_id or "").strip()
    if not rid:
        raise RunLimitsError("run_id is required.")

    actor = native_approval.local_device_id() if agreed_by is None else str(agreed_by).strip()
    if actor not in ALLOWED_HUMAN_CONTROLLERS:
        raise UnauthorizedLimitRaiseError(
            f"Only a person on {native_approval.local_host_phrase()} or a paired full-control phone can agree to start a run."
        )

    current_summary = build_run_limits_summary(
        workflow_id=workflow_id,
        workflow_version=workflow_version,
        step_providers=step_providers,
        max_starts=max_starts,
        max_repair_rounds_per_finding=max_repair_rounds_per_finding,
        max_active_minutes=max_active_minutes,
        billing_mode=billing_mode,
        allow_paid_key=allow_paid_key,
        max_spend_usd=max_spend_usd,
        spec_revision=spec_revision,
        can_bound_cost=can_bound_cost,
    )

    provided_digest = str(agreed_summary_digest or "").strip()
    if not provided_digest:
        raise SummaryAgreementRequiredError(
            "Review and agree to the run limits summary before starting.",
            reason="missing_agreed_summary",
            current_summary=current_summary,
        )
    if not hmac.compare_digest(provided_digest, current_summary["summary_digest"]):
        raise SummaryAgreementRequiredError(
            "The run details changed since the summary was shown. Review and agree again.",
            reason="summary_mismatch",
            current_summary=current_summary,
        )

    if current_summary["billing_mode"] == "paid_key" and not current_summary["can_bound_cost"]:
        raise UnboundedPaidRunError(
            "Unattended paid-key runs are turned off when a step cannot enforce a per-job cost maximum."
        )

    now_ts = _now_epoch(now)
    req_key = str(request_id).strip() if request_id else None
    dkey = str(dedupe_key).strip() if dedupe_key else None

    with _store() as data:
        existing = data["runs"].get(rid)
        if existing is not None:
            if req_key and existing.get("create_request_id") == req_key:
                return copy.deepcopy(existing)
            raise RunAlreadyExistsError(f"Run '{rid}' already exists.")

        if dkey:
            for other in data["runs"].values():
                if other.get("dedupe_key") == dkey and other.get("status") not in TERMINAL_RUN_STATUSES:
                    if req_key and other.get("create_request_id") == req_key:
                        return copy.deepcopy(other)
                    raise RunAlreadyExistsError(
                        f"A run for '{dkey}' is already active as '{other['run_id']}'."
                    )

        record: dict[str, Any] = {
            "run_id": rid,
            "workflow_id": current_summary["workflow_id"],
            "workflow_version": current_summary["workflow_version"],
            "spec_revision": current_summary["spec_revision"],
            "dedupe_key": dkey,
            "create_request_id": req_key,
            "status": "running",
            "pause_reason": None,
            "limit_reached": False,
            "reached_limit_fields": [],
            "stop_requested": False,
            "stop_requested_at": None,
            "stopped_at": None,
            "keep_changes": True,
            "final_approved": False,
            "agreed_summary_digest": current_summary["summary_digest"],
            "agreed_by": actor,
            "agreed_at": now_ts,
            "agreed_at_iso": _epoch_to_iso(now_ts),
            "created_at": now_ts,
            "started_at": now_ts,
            "accumulated_active_seconds": 0.0,
            "active_segment_started_at": now_ts,
            "paused_at": None,
            "paused_intervals": [],
            "time_warning_emitted": False,
            "time_warning_emitted_at": None,
            "time_warning_emitted_for_max_minutes": None,
            "hard_stop_triggered_at": None,
            "limits": {
                "max_starts": current_summary["max_starts"],
                "max_repair_rounds_per_finding": current_summary["max_repair_rounds_per_finding"],
                "max_active_minutes": current_summary["max_active_minutes"],
                "billing_mode": current_summary["billing_mode"],
                "max_spend_usd": current_summary["max_spend_usd"],
                "allowed_scope": current_summary["allowed_scope"],
                "required_approvals": list(current_summary["required_approvals"]),
            },
            "step_providers": copy.deepcopy(current_summary["step_providers"]),
            "summary": copy.deepcopy(current_summary),
            "starts_used": 0,
            "reserved_spend_usd": 0.0,
            "settled_spend_usd": 0.0,
            "reservations": [],
            "working_agents": [],
            "stopping_agents": [],
            "confirmed_dead_agents": [],
            "unconfirmed_agents": [],
            "finding_repairs": {},
            "limit_raise_history": [],
            "last_limit_raise": None,
        }
        data["runs"][rid] = record
        return copy.deepcopy(record)


def get_run(run_id: str) -> Optional[dict[str, Any]]:
    """Return a copy of one run record, or None if not found."""
    with _store(save=False) as data:
        rec = data["runs"].get(str(run_id or "").strip())
        return copy.deepcopy(rec) if rec is not None else None


def require_run(run_id: str) -> dict[str, Any]:
    """Return a copy of one run record, raising RunNotFoundError if missing."""
    rec = get_run(run_id)
    if rec is None:
        raise RunNotFoundError(f"Run '{run_id}' was not found.")
    return rec


def list_runs() -> list[dict[str, Any]]:
    """Return copies of all saved run records ordered by created_at."""
    with _store(save=False) as data:
        runs = [copy.deepcopy(r) for r in data["runs"].values()]
    runs.sort(key=lambda r: (float(r.get("created_at") or 0.0), str(r.get("run_id") or "")))
    return runs


def get_raise_request(request_id: str) -> Optional[dict[str, Any]]:
    """Return a copy of a pending or historical limit raise request."""
    with _store(save=False) as data:
        req = data["raise_requests"].get(str(request_id or "").strip())
        return copy.deepcopy(req) if req is not None else None


# ---------------------------------------------------------------------------
# Internal clock & quota helpers
# ---------------------------------------------------------------------------


def _active_elapsed_seconds(run: dict[str, Any], now_ts: float) -> float:
    elapsed = float(run.get("accumulated_active_seconds") or 0.0)
    seg_start = run.get("active_segment_started_at")
    if seg_start is not None:
        elapsed += max(0.0, now_ts - float(seg_start))
    return elapsed


def _freeze_active_clock(
    run: dict[str, Any],
    now_ts: float,
    *,
    reason: str,
    waiting_for_approval: bool = False,
    open_pause_interval: bool = True,
) -> None:
    seg_start = run.get("active_segment_started_at")
    if seg_start is not None:
        run["accumulated_active_seconds"] = float(run.get("accumulated_active_seconds") or 0.0) + max(
            0.0, now_ts - float(seg_start)
        )
        run["active_segment_started_at"] = None
    intervals = run.setdefault("paused_intervals", [])
    has_open = any(isinstance(iv, dict) and iv.get("ended_at") is None for iv in intervals)
    if open_pause_interval and not has_open:
        intervals.append(
            {
                "started_at": now_ts,
                "ended_at": None,
                "reason": reason,
                "waiting_for_approval": bool(waiting_for_approval),
            }
        )


def _close_open_pause_intervals(run: dict[str, Any], now_ts: float) -> None:
    for iv in run.get("paused_intervals", []):
        if isinstance(iv, dict) and iv.get("ended_at") is None:
            iv["ended_at"] = max(float(iv.get("started_at") or now_ts), now_ts)


def _canonical_quota_provider(provider: str) -> str:
    p = (provider or "").strip().lower()
    if p in ("codex", "codex_cli", "openai"):
        return "codex"
    if p in ("claude", "claude_cli", "claude-code", "anthropic"):
        return "claude"
    if p in ("gemini", "gemini_cli", "antigravity", "google"):
        return "gemini"
    return p


def _check_subscription_quota_exhausted(
    provider: str,
    codex_account_email: Optional[str],
    now_ts: float,
) -> Optional[dict[str, Any]]:
    """Return exhausted window metadata if the provider's subscription quota is exhausted."""
    from services import chatgpt_sign_in
    from services.usage_ledger import get_usage_ledger

    canonical = _canonical_quota_provider(provider)
    if canonical not in ("claude", "codex", "gemini"):
        return None

    if canonical == "codex":
        raw_email = (codex_account_email or "").strip()
        if not raw_email:
            try:
                cg = chatgpt_sign_in.status()
                raw_email = str(cg.get("email") or "").strip()
            except Exception:
                raw_email = ""
        account_key = raw_email.casefold()
        # Never query hardcoded "default" for Codex; without a signed-in email there is no account snapshot.
        if not account_key:
            return None
    else:
        account_key = "default"

    ledger = get_usage_ledger()
    snapshots = ledger.get_quota_snapshots(canonical, account_key=account_key)
    if not snapshots:
        return None

    runtime_for_provider = {
        "claude": "claude_cli",
        "codex": "codex_cli",
        "gemini": "gemini_cli",
    }.get(canonical)
    last_answer_epoch = (
        ledger.latest_request_epoch(runtime_for_provider) if runtime_for_provider else None
    )

    for win_key in sorted(snapshots.keys()):
        snap = snapshots[win_key]
        raw_status = str(snap.get("status") or "unavailable").strip().lower()
        resets_ep = snap.get("resets_at_epoch")
        resets_int = int(resets_ep) if resets_ep is not None else None
        obs_ep = (
            float(snap["observed_at_epoch"])
            if snap.get("observed_at_epoch") is not None
            else None
        )
        if resets_int is not None and resets_int <= now_ts:
            continue
        if (
            raw_status == "cooldown_rejected"
            and last_answer_epoch is not None
            and obs_ep is not None
            and last_answer_epoch > obs_ep
        ):
            continue

        used_pct = snap.get("used_percent")
        pct_exhausted = used_pct is not None and float(used_pct) >= 100.0
        if raw_status in _EXHAUSTED_QUOTA_STATUSES or pct_exhausted:
            return {
                "provider": canonical,
                "account_key": account_key,
                "window_key": win_key,
                "status": raw_status,
                "used_percent": float(used_pct) if used_pct is not None else None,
                "resets_at_epoch": resets_int,
            }
    return None


def _refusal_response(
    run: Optional[dict[str, Any]],
    *,
    run_id: str,
    reason: str,
    message: str,
    now_ts: float,
) -> dict[str, Any]:
    if run is None:
        return {
            "allowed": False,
            "reason": reason,
            "message": message,
            "run_id": run_id,
            "status": "missing",
            "pause_reason": None,
            "reservation_id": None,
            "reservation": None,
            "starts_used": 0,
            "max_starts": 0,
            "starts_remaining": 0,
            "active_elapsed_seconds": 0.0,
            "remaining_active_seconds": 0.0,
            "reserved_cost_usd": 0.0,
            "total_reserved_spend_usd": 0.0,
            "settled_spend_usd": 0.0,
            "max_spend_usd": 0.0,
        }
    limits = run["limits"]
    elapsed = _active_elapsed_seconds(run, now_ts)
    max_active_s = float(limits["max_active_minutes"]) * 60.0
    remaining_s = max(0.0, max_active_s - elapsed)
    return {
        "allowed": False,
        "reason": reason,
        "message": message,
        "run_id": run["run_id"],
        "status": run["status"],
        "pause_reason": run.get("pause_reason"),
        "reservation_id": None,
        "reservation": None,
        "starts_used": int(run["starts_used"]),
        "max_starts": int(limits["max_starts"]),
        "starts_remaining": max(0, int(limits["max_starts"]) - int(run["starts_used"])),
        "active_elapsed_seconds": elapsed,
        "remaining_active_seconds": remaining_s,
        "reserved_cost_usd": 0.0,
        "total_reserved_spend_usd": float(run.get("reserved_spend_usd") or 0.0),
        "settled_spend_usd": float(run.get("settled_spend_usd") or 0.0),
        "max_spend_usd": float(limits.get("max_spend_usd") or 0.0),
    }


def _status_refusal_code(run: dict[str, Any]) -> str:
    status = str(run.get("status") or "")
    if run.get("stop_requested") or status == "stopping":
        return "run_stopping"
    if status == "stopped":
        return "run_stopped"
    if status == "paused":
        return "run_paused"
    if status == "waiting_for_approval":
        return "waiting_for_approval"
    if status == "limit_reached":
        return str(run.get("pause_reason") or "limit_reached")
    if status == "interrupted":
        return "run_interrupted"
    if status == "paused_after_restart_working":
        return "paused_after_restart"
    return f"run_{status or 'unavailable'}"


# ---------------------------------------------------------------------------
# 2. Shared Disk-Backed "May I Start" Gate & Spend Settlement (3C)
# ---------------------------------------------------------------------------


def may_i_start_agent(
    run_id: str,
    *,
    caller_kind: str,
    agent_name: str,
    provider: str,
    estimated_max_cost_usd: float | None = None,
    min_useful_seconds: int = DEFAULT_MIN_USEFUL_SECONDS,
    codex_account_email: str | None = None,
    now: float | None = None,
    pid: int | None = None,
    finding_id: str | None = None,
    repair_note: str | None = None,
) -> dict[str, Any]:
    """Atomically check and reserve one agent start against the run's persisted limits."""
    rid = str(run_id or "").strip()
    kind = str(caller_kind or "").strip()
    name = str(agent_name or "").strip()
    prov = str(provider or "").strip().lower()
    if not kind or not name or not prov:
        raise RunLimitsError("caller_kind, agent_name, and provider are required.")
    if not _is_strict_int(min_useful_seconds) or min_useful_seconds < 0:
        raise RunLimitsError("min_useful_seconds must be a non-negative whole number.")

    now_ts = _now_epoch(now)

    # Read quota snapshot outside the run_limits.json file lock so lock ordering never nests.
    quota_check_cache: dict[str, Optional[dict[str, Any]]] = {}

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            return _refusal_response(
                None,
                run_id=rid,
                reason="run_not_found",
                message=f"Run '{rid}' does not exist or has no agreed limits.",
                now_ts=now_ts,
            )

        if run.get("stop_requested") or run.get("status") != "running" or run.get("status") in NON_RUNNABLE_STATUSES:
            code = _status_refusal_code(run)
            return _refusal_response(
                run,
                run_id=rid,
                reason=code,
                message=f"Run '{rid}' cannot start new agents while status is '{run['status']}'.",
                now_ts=now_ts,
            )

        limits = run["limits"]
        elapsed = _active_elapsed_seconds(run, now_ts)
        max_active_s = float(limits["max_active_minutes"]) * 60.0
        remaining_s = max_active_s - elapsed

        if remaining_s <= 0.0:
            _freeze_active_clock(run, now_ts, reason="time_limit_reached")
            run["status"] = "limit_reached"
            run["limit_reached"] = True
            if "max_active_minutes" not in run.setdefault("reached_limit_fields", []):
                run["reached_limit_fields"].append("max_active_minutes")
            run["pause_reason"] = "time_limit_reached"
            run["paused_at"] = now_ts
            run["hard_stop_triggered_at"] = run.get("hard_stop_triggered_at") or now_ts
            return _refusal_response(
                run,
                run_id=rid,
                reason="time_limit_reached",
                message="Active running time limit has been reached.",
                now_ts=now_ts,
            )

        if remaining_s < float(min_useful_seconds):
            return _refusal_response(
                run,
                run_id=rid,
                reason="insufficient_remaining_time",
                message=(
                    f"Only {int(remaining_s)}s of active time remain, which is under the "
                    f"{min_useful_seconds}s needed for a useful agent start."
                ),
                now_ts=now_ts,
            )

        # Optional per-finding repair cap check (3D) before consuming a shared start slot.
        if finding_id is not None and kind == "repair":
            fid = str(finding_id).strip()
            if fid:
                f_entry = run.setdefault("finding_repairs", {}).setdefault(
                    fid, {"count": 0, "attempts": []}
                )
                max_repairs = int(limits["max_repair_rounds_per_finding"])
                if int(f_entry["count"]) >= max_repairs:
                    _freeze_active_clock(run, now_ts, reason="repair_rounds_exhausted")
                    run["status"] = "paused"
                    run["limit_reached"] = True
                    if "max_repair_rounds_per_finding" not in run.setdefault("reached_limit_fields", []):
                        run["reached_limit_fields"].append("max_repair_rounds_per_finding")
                    run["pause_reason"] = "repair_rounds_exhausted"
                    run["paused_at"] = now_ts
                    resp = _refusal_response(
                        run,
                        run_id=rid,
                        reason="repair_rounds_exhausted",
                        message=f"Finding '{fid}' reached the repair limit of {max_repairs} rounds.",
                        now_ts=now_ts,
                    )
                    resp["attempts_tried"] = copy.deepcopy(f_entry["attempts"])
                    return resp

        # Shared start count limit.
        if int(run["starts_used"]) >= int(limits["max_starts"]):
            _freeze_active_clock(run, now_ts, reason="start_limit_reached")
            run["status"] = "paused"
            run["limit_reached"] = True
            if "max_starts" not in run.setdefault("reached_limit_fields", []):
                run["reached_limit_fields"].append("max_starts")
            run["pause_reason"] = "start_limit_reached"
            run["paused_at"] = now_ts
            return _refusal_response(
                run,
                run_id=rid,
                reason="start_limit_reached",
                message=f"Run '{rid}' reached its limit of {limits['max_starts']} agent starts.",
                now_ts=now_ts,
            )

        # Billing & subscription quota checks.
        reserved_cost = 0.0
        mode = str(limits["billing_mode"])
        if mode == "paid_key":
            if not _is_real_number(estimated_max_cost_usd):
                return _refusal_response(
                    run,
                    run_id=rid,
                    reason="unknown_estimated_cost",
                    message="Paid-key runs require a known finite estimated_max_cost_usd before starting an agent.",
                    now_ts=now_ts,
                )
            est = float(estimated_max_cost_usd)  # type: ignore[arg-type]
            if est <= 0.0:
                return _refusal_response(
                    run,
                    run_id=rid,
                    reason="invalid_estimated_cost",
                    message="Paid-key estimated_max_cost_usd must be greater than $0.00.",
                    now_ts=now_ts,
                )
            settled = float(run.get("settled_spend_usd") or 0.0)
            in_flight = float(run.get("reserved_spend_usd") or 0.0)
            max_spend = float(limits["max_spend_usd"])
            if round(settled + in_flight + est, 9) > round(max_spend, 9):
                _freeze_active_clock(run, now_ts, reason="spend_limit_reached")
                run["status"] = "paused"
                run["limit_reached"] = True
                if "max_spend_usd" not in run.setdefault("reached_limit_fields", []):
                    run["reached_limit_fields"].append("max_spend_usd")
                run["pause_reason"] = "spend_limit_reached"
                run["paused_at"] = now_ts
                return _refusal_response(
                    run,
                    run_id=rid,
                    reason="spend_limit_reached",
                    message=(
                        f"Starting '{name}' (up to ${est:.2f}) would exceed the "
                        f"${max_spend:.2f} spend limit."
                    ),
                    now_ts=now_ts,
                )
            reserved_cost = round(est, 6)
        else:
            # Subscription runs enforce NO per-start dollar cap, and check account-scoped quota windows.
            if "exhausted" not in quota_check_cache:
                quota_check_cache["exhausted"] = _check_subscription_quota_exhausted(
                    prov, codex_account_email, now_ts
                )
            exhausted = quota_check_cache["exhausted"]
            if exhausted is not None:
                _freeze_active_clock(run, now_ts, reason="quota_exhausted")
                run["status"] = "paused"
                run["pause_reason"] = "quota_exhausted"
                run["paused_at"] = now_ts
                run["paused_quota"] = exhausted
                resp = _refusal_response(
                    run,
                    run_id=rid,
                    reason="quota_exhausted",
                    message=(
                        f"Subscription usage limit reached for {exhausted['provider']} "
                        f"({exhausted['window_key']}). Run paused."
                    ),
                    now_ts=now_ts,
                )
                resp["quota_window"] = copy.deepcopy(exhausted)
                return resp

        # All checks passed: atomically increment starts_used, reserve spend, and record launch.
        reservation_id = f"rsv-{uuid.uuid4().hex[:16]}"
        clean_pid = pid if _is_strict_int(pid) and int(pid) > 0 else None
        reservation_entry: dict[str, Any] = {
            "reservation_id": reservation_id,
            "caller_kind": kind,
            "agent_name": name,
            "provider": prov,
            "at": now_ts,
            "at_iso": _epoch_to_iso(now_ts),
            "pid": clean_pid,
            "agent_state": "working",
            "reserved_cost_usd": reserved_cost,
            "settled": mode != "paid_key",
            "actual_cost_usd": 0.0 if mode != "paid_key" else None,
            "settled_at": now_ts if mode != "paid_key" else None,
        }
        if finding_id is not None and kind == "repair":
            fid = str(finding_id).strip()
            if fid:
                reservation_entry["finding_id"] = fid
                f_entry = run.setdefault("finding_repairs", {}).setdefault(
                    fid, {"count": 0, "attempts": []}
                )
                f_entry["count"] = int(f_entry["count"]) + 1
                f_entry["attempts"].append(
                    {
                        "reservation_id": reservation_id,
                        "agent_name": name,
                        "at": now_ts,
                        "note": str(repair_note or ""),
                    }
                )

        run["starts_used"] = int(run["starts_used"]) + 1
        if reserved_cost > 0.0:
            run["reserved_spend_usd"] = round(
                float(run.get("reserved_spend_usd") or 0.0) + reserved_cost, 6
            )
        run["reservations"].append(reservation_entry)
        run.setdefault("working_agents", []).append(
            {
                "reservation_id": reservation_id,
                "name": name,
                "provider": prov,
                "caller_kind": kind,
                "pid": clean_pid,
                "started_at": now_ts,
            }
        )

        return {
            "allowed": True,
            "reason": None,
            "message": None,
            "run_id": rid,
            "status": run["status"],
            "pause_reason": run.get("pause_reason"),
            "reservation_id": reservation_id,
            "reservation": copy.deepcopy(reservation_entry),
            "starts_used": int(run["starts_used"]),
            "max_starts": int(limits["max_starts"]),
            "starts_remaining": int(limits["max_starts"]) - int(run["starts_used"]),
            "active_elapsed_seconds": elapsed,
            "remaining_active_seconds": remaining_s,
            "reserved_cost_usd": reserved_cost,
            "total_reserved_spend_usd": float(run.get("reserved_spend_usd") or 0.0),
            "settled_spend_usd": float(run.get("settled_spend_usd") or 0.0),
            "max_spend_usd": float(limits.get("max_spend_usd") or 0.0),
        }


def settle_agent_spend(
    run_id: str,
    reservation_id: str,
    actual_cost_usd: float,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Release an upfront cost reservation and add the agent's settled spend."""
    if not _is_real_number(actual_cost_usd) or float(actual_cost_usd) < 0.0:
        raise RunLimitsError("actual_cost_usd must be a finite non-negative number.")
    actual = round(float(actual_cost_usd), 6)
    now_ts = _now_epoch(now)
    rid = str(run_id or "").strip()
    rsv_id = str(reservation_id or "").strip()

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        target = next(
            (r for r in run["reservations"] if r.get("reservation_id") == rsv_id),
            None,
        )
        if target is None:
            raise RunLimitsError(f"Reservation '{rsv_id}' was not found on run '{rid}'.")

        if target.get("settled") is True:
            prev_actual = float(target.get("actual_cost_usd") or 0.0)
            if math.isclose(prev_actual, actual, abs_tol=1e-6):
                return {
                    "run_id": rid,
                    "reservation_id": rsv_id,
                    "actual_cost_usd": prev_actual,
                    "reserved_spend_usd": float(run.get("reserved_spend_usd") or 0.0),
                    "settled_spend_usd": float(run.get("settled_spend_usd") or 0.0),
                    "max_spend_usd": float(run["limits"].get("max_spend_usd") or 0.0),
                    "status": run["status"],
                }
            raise RunLimitsError(
                f"Reservation '{rsv_id}' was already settled with ${prev_actual:.4f}."
            )

        reserved = float(target.get("reserved_cost_usd") or 0.0)
        run["reserved_spend_usd"] = max(
            0.0, round(float(run.get("reserved_spend_usd") or 0.0) - reserved, 6)
        )
        run["settled_spend_usd"] = round(
            float(run.get("settled_spend_usd") or 0.0) + actual, 6
        )
        target["settled"] = True
        target["actual_cost_usd"] = actual
        target["settled_at"] = now_ts

        limits = run["limits"]
        if (
            limits.get("billing_mode") == "paid_key"
            and run["status"] == "running"
            and round(run["settled_spend_usd"] + run["reserved_spend_usd"], 9)
            >= round(float(limits["max_spend_usd"]), 9)
        ):
            _freeze_active_clock(run, now_ts, reason="spend_limit_reached")
            run["status"] = "paused"
            run["limit_reached"] = True
            run["pause_reason"] = "spend_limit_reached"
            run["paused_at"] = now_ts

        return {
            "run_id": rid,
            "reservation_id": rsv_id,
            "actual_cost_usd": actual,
            "reserved_spend_usd": float(run["reserved_spend_usd"]),
            "settled_spend_usd": float(run["settled_spend_usd"]),
            "max_spend_usd": float(limits.get("max_spend_usd") or 0.0),
            "status": run["status"],
        }


def attach_agent_pid(
    run_id: str,
    reservation_id: str,
    *,
    pid: int,
    agent_name: Optional[str] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Attach the spawned OS PID to an existing reservation for restart recovery and stop tracking."""
    if not _is_strict_int(pid) or pid <= 0:
        raise RunLimitsError("pid must be a positive integer.")
    _ = _now_epoch(now)
    rid = str(run_id or "").strip()
    rsv_id = str(reservation_id or "").strip()

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        target = next(
            (r for r in run["reservations"] if r.get("reservation_id") == rsv_id),
            None,
        )
        if target is None:
            raise RunLimitsError(f"Reservation '{rsv_id}' was not found on run '{rid}'.")
        target["pid"] = int(pid)
        if agent_name:
            target["agent_name"] = str(agent_name).strip()
        for wa in run.get("working_agents", []):
            if wa.get("reservation_id") == rsv_id:
                wa["pid"] = int(pid)
                if agent_name:
                    wa["name"] = str(agent_name).strip()
        return copy.deepcopy(run)


def mark_agent_ended(
    run_id: str,
    *,
    reservation_id: Optional[str] = None,
    agent_name: Optional[str] = None,
    outcome: str = "completed",
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Mark a launched run agent as ended so startup recovery does not look for it."""
    now_ts = _now_epoch(now)
    rid = str(run_id or "").strip()
    rsv_id = str(reservation_id).strip() if reservation_id else None
    name = str(agent_name).strip() if agent_name else None
    if not rsv_id and not name:
        raise RunLimitsError("Provide reservation_id or agent_name.")

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        for r in run["reservations"]:
            if (rsv_id and r.get("reservation_id") == rsv_id) or (
                not rsv_id and name and r.get("agent_name") == name
            ):
                r["agent_state"] = str(outcome or "completed")
                r["ended_at"] = now_ts
        run["working_agents"] = [
            wa
            for wa in run.get("working_agents", [])
            if not (
                (rsv_id and wa.get("reservation_id") == rsv_id)
                or (not rsv_id and name and wa.get("name") == name)
            )
        ]
        return copy.deepcopy(run)


def release_unused_reservation(
    run_id: str,
    reservation_id: str,
    *,
    reason: str = "launch_aborted",
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Refund a start slot and reserved cost when process creation failed before launch."""
    now_ts = _now_epoch(now)
    rid = str(run_id or "").strip()
    rsv_id = str(reservation_id or "").strip()

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        target = next(
            (r for r in run["reservations"] if r.get("reservation_id") == rsv_id),
            None,
        )
        if target is None:
            raise RunLimitsError(f"Reservation '{rsv_id}' was not found on run '{rid}'.")
        if target.get("agent_state") == "cancelled_before_launch":
            return copy.deepcopy(run)
        if target.get("pid") is not None:
            raise RunLimitsError(
                f"Reservation '{rsv_id}' already attached PID {target['pid']} and cannot be refunded as unused."
            )

        run["starts_used"] = max(0, int(run["starts_used"]) - 1)
        if not target.get("settled"):
            reserved = float(target.get("reserved_cost_usd") or 0.0)
            run["reserved_spend_usd"] = max(
                0.0, round(float(run.get("reserved_spend_usd") or 0.0) - reserved, 6)
            )
            target["settled"] = True
            target["actual_cost_usd"] = 0.0
            target["settled_at"] = now_ts
        target["agent_state"] = "cancelled_before_launch"
        target["cancel_reason"] = str(reason or "launch_aborted")
        target["ended_at"] = now_ts

        fid = target.get("finding_id")
        if fid and fid in (run.get("finding_repairs") or {}):
            f_entry = run["finding_repairs"][fid]
            f_entry["count"] = max(0, int(f_entry.get("count") or 0) - 1)
            f_entry["attempts"] = [
                a for a in f_entry.get("attempts", []) if a.get("reservation_id") != rsv_id
            ]

        run["working_agents"] = [
            wa for wa in run.get("working_agents", []) if wa.get("reservation_id") != rsv_id
        ]
        return copy.deepcopy(run)


# ---------------------------------------------------------------------------
# 3. Clock, Pause, Resume, Confirmed Stop, & Restart Recovery (3C)
# ---------------------------------------------------------------------------


def check_run_clock(
    run_id: str,
    *,
    warning_lead_seconds: int = DEFAULT_WARNING_LEAD_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Check active elapsed time, emitting a one-time warning and triggering hard stop at ceiling."""
    if not _is_strict_int(warning_lead_seconds) or warning_lead_seconds < 0:
        raise RunLimitsError("warning_lead_seconds must be a non-negative whole number.")
    now_ts = _now_epoch(now)
    rid = str(run_id or "").strip()

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")

        limits = run["limits"]
        max_minutes = float(limits["max_active_minutes"])
        max_active_s = max_minutes * 60.0
        elapsed = _active_elapsed_seconds(run, now_ts)
        remaining_s = max(0.0, max_active_s - elapsed)

        warning_due = False
        hard_stop_due = False

        if elapsed >= max_active_s:
            _freeze_active_clock(run, now_ts, reason="time_limit_reached")
            if run["status"] not in ("stopping", "stopped", "completed", "failed"):
                run["status"] = "limit_reached"
                run["limit_reached"] = True
                if "max_active_minutes" not in run.setdefault("reached_limit_fields", []):
                    run["reached_limit_fields"].append("max_active_minutes")
                run["pause_reason"] = "time_limit_reached"
                run["paused_at"] = run.get("paused_at") or now_ts
            if run.get("hard_stop_triggered_at") is None:
                run["hard_stop_triggered_at"] = now_ts
            hard_stop_due = run["status"] not in ("stopped", "completed", "failed")
        elif (
            run["status"] == "running"
            and 0.0 < remaining_s <= float(warning_lead_seconds)
            and run.get("time_warning_emitted_for_max_minutes") != max_minutes
        ):
            run["time_warning_emitted"] = True
            run["time_warning_emitted_at"] = now_ts
            run["time_warning_emitted_for_max_minutes"] = max_minutes
            warning_due = True

        return {
            "run_id": rid,
            "status": run["status"],
            "active_elapsed_seconds": elapsed,
            "remaining_active_seconds": remaining_s,
            "max_active_seconds": max_active_s,
            "warning_due": warning_due,
            "hard_stop_due": hard_stop_due,
            "keep_changes": True,
        }


def pause_run(
    run_id: str,
    reason: str,
    *,
    waiting_for_approval: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Pause a run so active agents can finish while nothing new starts and the active clock pauses."""
    rid = str(run_id or "").strip()
    clean_reason = str(reason or "user_paused").strip() or "user_paused"
    now_ts = _now_epoch(now)

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        if run.get("stop_requested") or run["status"] in ("stopping", "stopped"):
            raise RunStateError(f"Run '{rid}' is already stopping or stopped and cannot be paused.")
        if run["status"] in ("completed", "failed"):
            raise RunStateError(f"Run '{rid}' has already ended with status '{run['status']}'.")

        _freeze_active_clock(
            run,
            now_ts,
            reason=clean_reason,
            waiting_for_approval=waiting_for_approval,
        )
        run["status"] = "waiting_for_approval" if waiting_for_approval else "paused"
        run["pause_reason"] = clean_reason
        run["paused_at"] = run.get("paused_at") or now_ts
        return copy.deepcopy(run)


def resume_run(
    run_id: str,
    *,
    resumed_by: Optional[str] = None,
    codex_account_email: Optional[str] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Resume a paused run after checking that no limit or stop prevents continuing."""
    actor = native_approval.local_device_id() if resumed_by is None else str(resumed_by).strip()
    if actor not in ALLOWED_HUMAN_CONTROLLERS:
        raise UnauthorizedLimitRaiseError(
            f"Only a person on {native_approval.local_host_phrase()} or a paired full-control phone can resume a run."
        )

    rid = str(run_id or "").strip()
    now_ts = _now_epoch(now)

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        if run.get("stop_requested") or run["status"] in ("stopping", "stopped"):
            raise RunStateError(f"Run '{rid}' has been stopped and cannot be resumed.")
        if run["status"] in ("completed", "failed"):
            raise RunStateError(f"Run '{rid}' has already ended.")
        if run["status"] == "running":
            return copy.deepcopy(run)

        limits = run["limits"]
        reached_fields = set(run.get("reached_limit_fields") or [])
        elapsed = _active_elapsed_seconds(run, now_ts)
        if elapsed >= float(limits["max_active_minutes"]) * 60.0:
            raise RunStateError("Raise max_active_minutes before resuming this run.")
        if (
            run.get("pause_reason") == "start_limit_reached" or "max_starts" in reached_fields
        ) and int(run["starts_used"]) >= int(limits["max_starts"]):
            raise RunStateError("Raise max_starts before resuming this run.")
        if (
            limits.get("billing_mode") == "paid_key"
            and (
                run.get("pause_reason") == "spend_limit_reached"
                or "max_spend_usd" in reached_fields
            )
            and round(
                float(run.get("settled_spend_usd") or 0.0)
                + float(run.get("reserved_spend_usd") or 0.0),
                9,
            )
            >= round(float(limits["max_spend_usd"]), 9)
        ):
            raise RunStateError("Raise max_spend_usd before resuming this run.")
        if (
            run.get("pause_reason") == "repair_rounds_exhausted"
            or "max_repair_rounds_per_finding" in reached_fields
        ):
            max_rep = int(limits["max_repair_rounds_per_finding"])
            if any(
                int(fe.get("count") or 0) >= max_rep
                for fe in (run.get("finding_repairs") or {}).values()
                if isinstance(fe, dict)
            ):
                raise RunStateError(
                    "Raise max_repair_rounds_per_finding before resuming this run."
                )
        if run.get("pause_reason") == "quota_exhausted" and limits.get("billing_mode") == "subscription":
            paused_q = run.get("paused_quota") or {}
            q_prov = str(paused_q.get("provider") or "")
            if q_prov and _check_subscription_quota_exhausted(q_prov, codex_account_email, now_ts):
                raise RunStateError(f"Subscription quota for {q_prov} is still exhausted.")

        _close_open_pause_intervals(run, now_ts)
        run["active_segment_started_at"] = now_ts
        run["status"] = "running"
        run["pause_reason"] = None
        run["paused_at"] = None
        run["limit_reached"] = False
        run["reached_limit_fields"] = []
        return copy.deepcopy(run)


def begin_stop_run(
    run_id: str,
    *,
    active_agents: Optional[list[dict[str, Any]]] = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Persist 'stopping' and stop_requested=True to disk BEFORE signalling any OS process."""
    rid = str(run_id or "").strip()
    now_ts = _now_epoch(now)

    explicit_agents: Optional[list[dict[str, Any]]] = None
    if active_agents is not None:
        explicit_agents = []
        for item in active_agents:
            if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                raise RunLimitsError("Each entry in active_agents must be a dict with a non-empty 'name'.")
            pid_val = item.get("pid")
            explicit_agents.append(
                {
                    "name": str(item["name"]).strip(),
                    "pid": int(pid_val) if _is_strict_int(pid_val) and int(pid_val) > 0 else None,
                }
            )

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")

        if explicit_agents is not None:
            normalized_agents = explicit_agents
        else:
            normalized_agents = [
                {
                    "name": str(wa["name"]).strip(),
                    "pid": int(wa["pid"]) if _is_strict_int(wa.get("pid")) and int(wa["pid"]) > 0 else None,
                }
                for wa in (run.get("working_agents") or [])
                if isinstance(wa, dict) and str(wa.get("name") or "").strip()
            ]

        _freeze_active_clock(run, now_ts, reason="stop_requested", open_pause_interval=False)
        _close_open_pause_intervals(run, now_ts)
        run["stop_requested"] = True
        run["stop_requested_at"] = run.get("stop_requested_at") or now_ts
        run["keep_changes"] = True
        if run["status"] != "stopped":
            run["status"] = "stopping"
            run["stopping_agents"] = normalized_agents
            run["unconfirmed_agents"] = [a["name"] for a in normalized_agents]
        return copy.deepcopy(run)


def finalize_stop_run(
    run_id: str,
    *,
    confirmed_dead: list[str],
    unconfirmed_agents: list[str],
    now: float | None = None,
) -> dict[str, Any]:
    """Transition to 'stopped' ONLY when every tracked process is confirmed gone."""
    rid = str(run_id or "").strip()
    now_ts = _now_epoch(now)
    dead_names = {str(n).strip() for n in (confirmed_dead or []) if str(n).strip()}
    explicit_unconfirmed = {str(n).strip() for n in (unconfirmed_agents or []) if str(n).strip()}

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")

        _freeze_active_clock(run, now_ts, reason="stop_finalized", open_pause_interval=False)
        _close_open_pause_intervals(run, now_ts)
        run["stop_requested"] = True
        cumulative_dead = (
            set(run.get("confirmed_dead_agents") or []) | dead_names
        ) - explicit_unconfirmed
        tracked_names = {
            str(a["name"]).strip()
            for a in (run.get("stopping_agents") or [])
            if isinstance(a, dict) and str(a.get("name") or "").strip()
        }
        still_unconfirmed = sorted(explicit_unconfirmed | (tracked_names - cumulative_dead))

        run["confirmed_dead_agents"] = sorted(cumulative_dead)
        run["unconfirmed_agents"] = still_unconfirmed

        if not still_unconfirmed:
            run["status"] = "stopped"
            run["stopped_at"] = run.get("stopped_at") or now_ts
            run["working_agents"] = []
        else:
            run["status"] = "stopping"

        return copy.deepcopy(run)


def recover_runs_on_startup(
    live_agent_checker: Callable[[str, Optional[int]], bool],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Reconnect still-working agents after a restart and start NOTHING new automatically."""
    if not callable(live_agent_checker):
        raise RunLimitsError("live_agent_checker must be callable.")
    now_ts = _now_epoch(now)
    recovered_summary: dict[str, dict[str, Any]] = {}

    with _store() as data:
        for rid, run in data["runs"].items():
            prev_status = str(run.get("status") or "")
            if prev_status in TERMINAL_RUN_STATUSES:
                continue

            # If Stop was persisted before the restart, keep it stopping and never allow new starts.
            if run.get("stop_requested") or prev_status == "stopping":
                run["stop_requested"] = True
                run["status"] = "stopping"
                _freeze_active_clock(
                    run, now_ts, reason="stop_persisted_across_restart", open_pause_interval=False
                )
                still_alive: list[str] = []
                for entry in run.get("stopping_agents") or []:
                    aname = str(entry.get("name") or "").strip()
                    apid = entry.get("pid")
                    if aname and bool(live_agent_checker(aname, apid)):
                        still_alive.append(aname)
                if still_alive:
                    run["unconfirmed_agents"] = sorted(
                        set(run.get("unconfirmed_agents") or []) | set(still_alive)
                    )
                recovered_summary[rid] = {
                    "run_id": rid,
                    "previous_status": prev_status,
                    "status": run["status"],
                    "working_agents": [],
                    "still_stopping_agents": still_alive,
                    "ended_or_missing_agents": [],
                    "started_new_agents": [],
                }
                continue

            # Gather candidate agents that had not yet been marked ended before the restart.
            candidates: list[dict[str, Any]] = []
            seen_keys: set[str] = set()
            for rsv in run.get("reservations") or []:
                if rsv.get("agent_state") != "working":
                    continue
                key = str(rsv.get("reservation_id") or rsv.get("agent_name") or "")
                if key and key not in seen_keys:
                    seen_keys.add(key)
                    candidates.append(
                        {
                            "reservation_id": rsv.get("reservation_id"),
                            "name": str(rsv["agent_name"]),
                            "provider": rsv.get("provider"),
                            "caller_kind": rsv.get("caller_kind"),
                            "pid": rsv.get("pid"),
                            "started_at": rsv.get("at"),
                        }
                    )

            still_working: list[dict[str, Any]] = []
            missing_or_ended: list[str] = []
            for cand in candidates:
                alive = bool(live_agent_checker(cand["name"], cand.get("pid")))
                if alive:
                    still_working.append({**cand, "reconnected": True})
                else:
                    missing_or_ended.append(cand["name"])
                    for rsv in run.get("reservations") or []:
                        if rsv.get("reservation_id") == cand.get("reservation_id"):
                            rsv["agent_state"] = "interrupted_on_restart"
                            rsv["ended_at"] = now_ts

            _freeze_active_clock(run, now_ts, reason="server_restart")
            run["working_agents"] = still_working
            run["paused_at"] = run.get("paused_at") or now_ts

            if still_working:
                run["status"] = "paused_after_restart_working"
                run["shown_as_working"] = True
                run["pause_reason"] = run.get("pause_reason") or "restarted_with_working_agents"
            else:
                run["shown_as_working"] = False
                if prev_status == "running":
                    run["status"] = "paused"
                    run["pause_reason"] = "server_restart"

            recovered_summary[rid] = {
                "run_id": rid,
                "previous_status": prev_status,
                "status": run["status"],
                "working_agents": copy.deepcopy(still_working),
                "ended_or_missing_agents": missing_or_ended,
                "started_new_agents": [],
            }

    return {
        "recovered_runs": recovered_summary,
        "started_new_agents": [],
    }


# ---------------------------------------------------------------------------
# 4. Human-Only Limit Raise Flow (3B & 3E)
# ---------------------------------------------------------------------------


def _validate_limit_raise_target(
    run: dict[str, Any],
    *,
    field: str,
    new_value: int | float,
) -> tuple[int | float, int | float]:
    clean_field = str(field or "").strip()
    if clean_field not in RAISABLE_LIMIT_FIELDS:
        raise InvalidLimitRaiseError(
            f"Field '{clean_field}' cannot be raised. Only numeric run limits can be raised."
        )

    limits = run["limits"]
    if clean_field == "max_spend_usd" and limits.get("billing_mode") != "paid_key":
        raise InvalidLimitRaiseError(
            "Cannot raise max_spend_usd on a subscription run; raising limits never turns on a paid key."
        )

    if clean_field in ("max_starts", "max_repair_rounds_per_finding"):
        if not _is_strict_int(new_value):
            raise InvalidLimitRaiseError(f"{clean_field} must be raised to a whole number.")
        norm_new: int | float = int(new_value)
    else:
        if not _is_real_number(new_value):
            raise InvalidLimitRaiseError(f"{clean_field} must be raised to a finite number.")
        norm_new = int(new_value) if _is_strict_int(new_value) else round(float(new_value), 6)

    old_val = limits[clean_field]
    if float(norm_new) <= float(old_val):
        raise InvalidLimitRaiseError(
            f"New {clean_field} ({norm_new}) must be greater than current limit ({old_val})."
        )
    return old_val, norm_new


def request_limit_raise(
    run_id: str,
    *,
    field: str,
    new_value: int | float,
    requested_by: str,
    likely_extra_cost: str = "unknown",
    ttl_seconds: int = DEFAULT_RAISE_REQUEST_TTL_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Pause the run if running and create a single-use expiring human limit raise request."""
    actor = str(requested_by or "").strip()
    if actor not in ALLOWED_HUMAN_CONTROLLERS:
        raise UnauthorizedLimitRaiseError(
            f"Only {native_approval.local_host_phrase()} or a paired full-control phone may request a limit raise."
        )
    if not _is_strict_int(ttl_seconds) or ttl_seconds <= 0:
        raise InvalidLimitRaiseError("ttl_seconds must be a positive whole number.")

    rid = str(run_id or "").strip()
    clean_field = str(field or "").strip()
    extra_cost_str = str(likely_extra_cost or "unknown").strip() or "unknown"
    now_ts = _now_epoch(now)

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        if run.get("stop_requested") or run["status"] in ("stopping", "stopped"):
            raise RunStateError(f"Run '{rid}' is stopping or stopped and cannot raise limits.")
        if run["status"] in ("completed", "failed"):
            raise RunStateError(f"Run '{rid}' has already ended.")

        old_val, norm_new = _validate_limit_raise_target(
            run, field=clean_field, new_value=new_value
        )

        # Pause run if not already paused.
        if run["status"] == "running":
            _freeze_active_clock(run, now_ts, reason="awaiting_limit_raise")
            run["status"] = "paused"
            run["pause_reason"] = "awaiting_limit_raise"
            run["paused_at"] = now_ts

        req_id = f"raise-{uuid.uuid4().hex[:16]}"
        binding_value = f"{req_id}:{clean_field}:{norm_new}"
        req_record: dict[str, Any] = {
            "request_id": req_id,
            "run_id": rid,
            "field": clean_field,
            "old_value": old_val,
            "new_value": norm_new,
            "likely_extra_cost": extra_cost_str,
            "requested_by": actor,
            "created_at": now_ts,
            "expires_at": now_ts + float(ttl_seconds),
            "binding_value": binding_value,
            "status": "pending",
            "consumed": False,
            "consumed_at": None,
            "approved_by_device": None,
            "approved_at": None,
        }
        data["raise_requests"][req_id] = req_record
        return copy.deepcopy(req_record)


def _verify_strict_raise_receipt(
    approval_receipt: Any,
    *,
    run_id: str,
    expected_binding: str,
    now_ts: float,
    consumed_receipts: dict[str, Any],
    receipt_verifier: Optional[Callable[[dict[str, Any]], bool]],
) -> tuple[str, str]:
    """Validate a strict native_approval receipt and return (receipt_key, approved_by_device)."""
    if not isinstance(approval_receipt, dict):
        raise InvalidLimitRaiseApprovalError("A strict approval receipt dict is required.")

    if approval_receipt.get("verified") is not True:
        raise InvalidLimitRaiseApprovalError("Approval receipt is not verified.")

    if approval_receipt.get("strict") is False:
        raise InvalidLimitRaiseApprovalError("Limit raises require a strict approval receipt.")

    source = str(approval_receipt.get("source") or "native_approval").strip().lower()
    if source != "native_approval":
        raise InvalidLimitRaiseApprovalError(
            f"Approval receipt must come from native_approval, not '{source}'."
        )

    if (
        approval_receipt.get("used_exception") is True
        or approval_receipt.get("one_time_exception") is True
        or approval_receipt.get("via_exception") is True
    ):
        raise InvalidLimitRaiseApprovalError("A one-time exception cannot raise a run limit.")

    for meta_key in ("approved_by", "approver", "method"):
        meta_val = str(approval_receipt.get(meta_key) or "").strip().lower()
        if meta_val in _FORBIDDEN_APPROVAL_METHODS:
            raise InvalidLimitRaiseApprovalError(
                f"Approval via '{meta_val}' cannot raise a run limit."
            )

    raw_device = approval_receipt.get("approved_by_device")
    if raw_device is None:
        raw_device = approval_receipt.get("device")
    device = str(raw_device or "").strip()
    device_low = device.lower()
    if not device or device_low in _FORBIDDEN_APPROVAL_DEVICES:
        raise InvalidLimitRaiseApprovalError(
            f"Device '{device}' is not permitted to approve a limit raise."
        )
    if device_low in ("paired_phone_control", "paired_phone", "phone", "iphone"):
        if approval_receipt.get("biometric_hardware_verified") is not True:
            raise InvalidLimitRaiseApprovalError(
                f"Phone raise requests must be approved on {native_approval.local_host_phrase()} until phone biometric signing is enabled."
            )
    elif device not in native_approval.LOCAL_HOST_DEVICES:
        raise InvalidLimitRaiseApprovalError(
            f"Device '{device}' is not permitted to approve a limit raise."
        )

    if approval_receipt.get("action") != "run.raise_limit":
        raise InvalidLimitRaiseApprovalError(
            "Approval receipt action must equal 'run.raise_limit'."
        )

    if str(approval_receipt.get("run_id") or "") != run_id:
        raise InvalidLimitRaiseApprovalError(
            "Approval receipt run_id does not match the target run."
        )

    actual_binding = str(approval_receipt.get("binding_value") or "")
    if not hmac.compare_digest(actual_binding, expected_binding):
        raise InvalidLimitRaiseApprovalError(
            "Approval receipt binding_value does not match this request, field, and new limit."
        )

    expires_at = approval_receipt.get("expires_at")
    if not _is_real_number(expires_at) or float(expires_at) <= now_ts:
        raise InvalidLimitRaiseApprovalError("Approval receipt is missing expires_at or has expired.")

    if approval_receipt.get("consumed") is True:
        raise InvalidLimitRaiseApprovalError("Approval receipt has already been consumed.")

    raw_receipt_id = str(approval_receipt.get("receipt_id") or "").strip()
    if raw_receipt_id:
        receipt_key = raw_receipt_id
    else:
        receipt_key = "sha256:" + _compute_summary_digest(
            {
                "action": approval_receipt.get("action"),
                "run_id": approval_receipt.get("run_id"),
                "binding_value": actual_binding,
                "expires_at": float(expires_at),
                "issued_at": approval_receipt.get("issued_at"),
                "device": device,
            }
        )

    if receipt_key in consumed_receipts:
        raise InvalidLimitRaiseApprovalError("Approval receipt was already used once.")

    if receipt_verifier is not None and not bool(receipt_verifier(approval_receipt)):
        raise InvalidLimitRaiseApprovalError("Approval receipt failed cryptographic verification.")

    return receipt_key, device


def apply_approved_limit_raise(
    run_id: str,
    *,
    request_id: str,
    approval_receipt: dict[str, Any],
    receipt_verifier: Optional[Callable[[dict[str, Any]], bool]] = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Verify a single-use strict receipt and raise ONLY the bound limit field."""
    rid = str(run_id or "").strip()
    req_id = str(request_id or "").strip()
    now_ts = _now_epoch(now)

    with _store() as data:
        run = data["runs"].get(rid)
        if run is None:
            raise RunNotFoundError(f"Run '{rid}' was not found.")
        if run.get("stop_requested") or run["status"] in ("stopping", "stopped"):
            raise RunStateError(f"Run '{rid}' is stopping or stopped and cannot raise limits.")

        req = data["raise_requests"].get(req_id)
        if req is None or req.get("run_id") != rid:
            raise InvalidLimitRaiseApprovalError(
                f"Raise request '{req_id}' does not exist for run '{rid}'."
            )

        if req.get("consumed") is True or req.get("status") != "pending":
            raise InvalidLimitRaiseApprovalError(
                f"Raise request '{req_id}' has already been {req.get('status') or 'used'}."
            )

        if now_ts >= float(req["expires_at"]):
            req["status"] = "expired"
            atomic_write_json(run_limits_path(), data)
            raise ExpiredLimitRaiseError(f"Raise request '{req_id}' has expired.")

        field = str(req["field"])
        new_val = req["new_value"]
        # Re-validate target invariants against live run state right before applying.
        old_val, norm_new = _validate_limit_raise_target(run, field=field, new_value=new_val)
        expected_binding = f"{req_id}:{field}:{norm_new}"

        receipt_key, approved_device = _verify_strict_raise_receipt(
            approval_receipt,
            run_id=rid,
            expected_binding=expected_binding,
            now_ts=now_ts,
            consumed_receipts=data["consumed_receipts"],
            receipt_verifier=receipt_verifier,
        )

        # Snapshot immutable security invariants before mutating the single limit field.
        prior_billing_mode = run["limits"]["billing_mode"]
        prior_step_providers = copy.deepcopy(run["step_providers"])
        prior_final_approved = bool(run.get("final_approved", False))
        prior_allowed_scope = run["limits"]["allowed_scope"]
        prior_required_approvals = list(run["limits"]["required_approvals"])

        run["limits"][field] = norm_new
        if field == "max_active_minutes":
            run["time_warning_emitted"] = False
            run["hard_stop_triggered_at"] = None
        if "reached_limit_fields" in run and isinstance(run["reached_limit_fields"], list):
            run["reached_limit_fields"] = [f for f in run["reached_limit_fields"] if f != field]
            if not run["reached_limit_fields"]:
                run["limit_reached"] = False

        # Hard invariant checks: raising a limit NEVER flips paid_key, changes AI, or approves final result.
        assert run["limits"]["billing_mode"] == prior_billing_mode
        assert run["step_providers"] == prior_step_providers
        assert run["final_approved"] is False and prior_final_approved is False
        assert run["limits"]["allowed_scope"] == prior_allowed_scope
        assert run["limits"]["required_approvals"] == prior_required_approvals

        req["consumed"] = True
        req["consumed_at"] = now_ts
        req["status"] = "approved"
        req["approved_by_device"] = approved_device
        req["approved_at"] = now_ts

        data["consumed_receipts"][receipt_key] = {
            "run_id": rid,
            "request_id": req_id,
            "field": field,
            "new_value": norm_new,
            "approved_by_device": approved_device,
            "consumed_at": now_ts,
        }

        audit_entry = {
            "request_id": req_id,
            "receipt_id": receipt_key,
            "field": field,
            "old_value": old_val,
            "new_value": norm_new,
            "requested_by": req["requested_by"],
            "approved_by_device": approved_device,
            "approved_at": now_ts,
            "approved_at_iso": _epoch_to_iso(now_ts),
        }
        run.setdefault("limit_raise_history", []).append(audit_entry)
        run["last_limit_raise"] = copy.deepcopy(audit_entry)
        return copy.deepcopy(run)
