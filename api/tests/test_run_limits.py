"""Tests for unattended workflow run limits, shared start gate, clock, stop, recovery, and human raises."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import threading

import pytest

from services import chatgpt_sign_in
from services.damaged_files import DamagedFileError, damage_notice
from services.settings_store import settings_store
from services.usage_adapters.models import QuotaSnapshotRecord
from services.usage_ledger import get_usage_ledger
from services.youros_paths import data_path
import services.run_limits as rl


@pytest.fixture(autouse=True)
def _isolate_run_limits_home(tmp_path, monkeypatch):
    """Give every test its own YOUROS_HOME so run_limits.json never bleeds across tests."""
    home = tmp_path / "youros_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("YOUROS_HOME", str(home))
    ledger = get_usage_ledger()
    monkeypatch.setattr(ledger, "_explicit_db_path", home / "usage_ledger.db")
    ledger._initialized_for = None
    yield
    ledger._initialized_for = None


def _make_agreed_subscription_run(
    run_id: str = "run-1",
    *,
    workflow_id: str = "wf-alpha",
    workflow_version: int = 1,
    step_providers: dict | list | None = None,
    max_starts: int = 10,
    max_repair_rounds_per_finding: int | None = None,
    max_active_minutes: int | float = 60,
    spec_revision: str = "rev-1",
    now: float = 1_700_000_000.0,
) -> dict:
    providers = step_providers if step_providers is not None else {"step-1": "claude", "step-2": "codex"}
    summary = rl.build_run_limits_summary(
        workflow_id=workflow_id,
        workflow_version=workflow_version,
        step_providers=providers,
        max_starts=max_starts,
        max_repair_rounds_per_finding=max_repair_rounds_per_finding,
        max_active_minutes=max_active_minutes,
        billing_mode="subscription",
        spec_revision=spec_revision,
    )
    return rl.create_agreed_run(
        run_id,
        workflow_id=workflow_id,
        workflow_version=workflow_version,
        step_providers=providers,
        max_starts=max_starts,
        max_repair_rounds_per_finding=max_repair_rounds_per_finding,
        max_active_minutes=max_active_minutes,
        billing_mode="subscription",
        spec_revision=spec_revision,
        agreed_summary_digest=summary["summary_digest"],
        now=now,
    )


def _strict_raise_receipt(
    *,
    run_id: str,
    request_id: str,
    field: str,
    new_value: int | float,
    now: float,
    receipt_id: str = "rcpt-1",
    approved_by_device: str = "local_mac",
    expires_offset: float = 300.0,
    **overrides,
) -> dict:
    base = {
        "receipt_id": receipt_id,
        "verified": True,
        "strict": True,
        "source": "native_approval",
        "action": "run.raise_limit",
        "run_id": run_id,
        "binding_value": f"{request_id}:{field}:{new_value}",
        "approved_by_device": approved_by_device,
        "issued_at": now,
        "expires_at": now + expires_offset,
        "consumed": False,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. Pre-Run Limits Summary & Agreement (3B)
# ---------------------------------------------------------------------------


def test_build_run_limits_summary_defaults_and_settings_integration():
    summary = rl.build_run_limits_summary(
        workflow_id="wf-build",
        workflow_version=2,
        step_providers={"plan": "claude", "review": "codex"},
        spec_revision="spec-sha-1",
    )
    assert summary["max_starts"] == 10
    assert summary["max_repair_rounds_per_finding"] == 2
    assert summary["max_active_minutes"] == 60
    assert summary["billing_mode"] == "subscription"
    assert summary["max_spend_usd"] == 0.0
    assert summary["allowed_scope"] == "worktree_only"
    assert summary["required_approvals"] == ["plan", "sensitive_action", "final_result"]
    assert isinstance(summary["summary_digest"], str) and len(summary["summary_digest"]) == 64

    # Updating the review setting in settings_store updates default max_repair_rounds_per_finding
    # and produces a fresh summary_digest so stale summaries must ask again.
    settings_store.update({"review_gate_max_revisions": 4})
    updated = rl.build_run_limits_summary(
        workflow_id="wf-build",
        workflow_version=2,
        step_providers={"plan": "claude", "review": "codex"},
        spec_revision="spec-sha-1",
    )
    assert updated["max_repair_rounds_per_finding"] == 4
    assert updated["summary_digest"] != summary["summary_digest"]


def test_summary_digest_canonical_across_dict_order_and_sensitive_to_every_input():
    base_kwargs = {
        "workflow_id": "wf-1",
        "workflow_version": 1,
        "step_providers": {"step-b": "codex", "step-a": "claude"},
        "max_starts": 10,
        "max_repair_rounds_per_finding": 2,
        "max_active_minutes": 60,
        "billing_mode": "subscription",
        "max_spend_usd": 0.0,
        "spec_revision": "r1",
    }
    s1 = rl.build_run_limits_summary(**base_kwargs)
    s_reordered = rl.build_run_limits_summary(
        **{**base_kwargs, "step_providers": {"step-a": "claude", "step-b": "codex"}}
    )
    assert s1["summary_digest"] == s_reordered["summary_digest"]

    mutations = [
        {"workflow_id": "wf-2"},
        {"workflow_version": 2},
        {"step_providers": {"step-a": "claude", "step-b": "gemini"}},
        {"max_starts": 12},
        {"max_repair_rounds_per_finding": 3},
        {"max_active_minutes": 90},
        {"billing_mode": "paid_key", "allow_paid_key": True, "max_spend_usd": 5.0},
        {"spec_revision": "r2"},
    ]
    for patch_fields in mutations:
        mutated = rl.build_run_limits_summary(**{**base_kwargs, **patch_fields})
        assert mutated["summary_digest"] != s1["summary_digest"], f"Digest did not change for {patch_fields}"

    paid_a = rl.build_run_limits_summary(
        **{**base_kwargs, "billing_mode": "paid_key", "allow_paid_key": True, "max_spend_usd": 5.0}
    )
    paid_b = rl.build_run_limits_summary(
        **{**base_kwargs, "billing_mode": "paid_key", "allow_paid_key": True, "max_spend_usd": 7.5}
    )
    assert paid_a["summary_digest"] != paid_b["summary_digest"]


def test_paid_key_requires_explicit_allow_and_finite_positive_cap():
    with pytest.raises(rl.RunLimitsError):
        rl.build_run_limits_summary(
            workflow_id="wf-paid",
            billing_mode="paid_key",
            allow_paid_key=False,
            max_spend_usd=10.0,
        )

    for bad_cap in (None, 0, 0.0, -3.5, math.inf, math.nan):
        with pytest.raises(rl.RunLimitsError):
            rl.build_run_limits_summary(
                workflow_id="wf-paid",
                billing_mode="paid_key",
                allow_paid_key=True,
                max_spend_usd=bad_cap,
            )

    with pytest.raises(rl.RunLimitsError):
        rl.build_run_limits_summary(
            workflow_id="wf-sub",
            billing_mode="subscription",
            max_spend_usd=5.0,
        )


def test_create_agreed_run_refuses_missing_or_stale_summary_digest():
    summary = rl.build_run_limits_summary(
        workflow_id="wf-1",
        workflow_version=1,
        step_providers={"s1": "claude"},
        spec_revision="rev-a",
    )

    with pytest.raises(rl.SummaryAgreementRequiredError):
        rl.create_agreed_run(
            "run-missing",
            workflow_id="wf-1",
            workflow_version=1,
            step_providers={"s1": "claude"},
            spec_revision="rev-a",
            agreed_summary_digest=None,
        )

    with pytest.raises(rl.SummaryAgreementRequiredError):
        rl.create_agreed_run(
            "run-stale",
            workflow_id="wf-1",
            workflow_version=1,
            step_providers={"s1": "codex"},  # changed after summary was shown!
            spec_revision="rev-a",
            agreed_summary_digest=summary["summary_digest"],
        )

    assert rl.get_run("run-missing") is None
    assert rl.get_run("run-stale") is None


def test_create_agreed_run_refuses_unattended_paid_key_when_step_cannot_bound_cost():
    steps = [
        {"step_id": "build", "provider": "claude", "can_bound_cost": True},
        {"step_id": "review", "provider": "gemini", "can_bound_cost": False},
    ]
    summary = rl.build_run_limits_summary(
        workflow_id="wf-paid",
        step_providers=steps,
        billing_mode="paid_key",
        allow_paid_key=True,
        max_spend_usd=12.0,
    )
    assert summary["can_bound_cost"] is False

    with pytest.raises(rl.UnboundedPaidRunError):
        rl.create_agreed_run(
            "run-unbounded",
            workflow_id="wf-paid",
            step_providers=steps,
            billing_mode="paid_key",
            allow_paid_key=True,
            max_spend_usd=12.0,
            agreed_summary_digest=summary["summary_digest"],
        )
    assert rl.get_run("run-unbounded") is None


def test_create_agreed_run_saves_limits_and_dedupes_double_start():
    now = 1_700_000_000.0
    summary = rl.build_run_limits_summary(
        workflow_id="wf-once",
        step_providers={"s1": "claude"},
    )
    first = rl.create_agreed_run(
        "run-once",
        workflow_id="wf-once",
        step_providers={"s1": "claude"},
        agreed_summary_digest=summary["summary_digest"],
        request_id="click-1",
        dedupe_key="workflow:wf-once",
        now=now,
    )
    assert first["run_id"] == "run-once"
    assert first["status"] == "running"
    assert first["limits"]["max_starts"] == 10

    # Repeating the exact same button click request_id returns the same run idempotently.
    repeat = rl.create_agreed_run(
        "run-once",
        workflow_id="wf-once",
        step_providers={"s1": "claude"},
        agreed_summary_digest=summary["summary_digest"],
        request_id="click-1",
        dedupe_key="workflow:wf-once",
        now=now + 1,
    )
    assert repeat["run_id"] == "run-once"

    # A second Start click (e.g. from phone or double-click with new request_id) refuses to start a second run.
    with pytest.raises(rl.RunAlreadyExistsError):
        rl.create_agreed_run(
            "run-once-second",
            workflow_id="wf-once",
            step_providers={"s1": "claude"},
            agreed_summary_digest=summary["summary_digest"],
            request_id="click-2",
            dedupe_key="workflow:wf-once",
            now=now + 2,
        )


# ---------------------------------------------------------------------------
# 2. Damaged File Quarantine
# ---------------------------------------------------------------------------


def test_damaged_run_limits_json_is_quarantined_and_never_treated_as_empty():
    _make_agreed_subscription_run("run-safe", max_starts=3)
    path = data_path("run_limits.json")
    assert path.exists()

    # Corrupt the file on disk.
    path.write_text("{corrupt-json-payload", encoding="utf-8")

    with pytest.raises(DamagedFileError):
        rl.may_i_start_agent(
            "run-safe",
            caller_kind="workflow",
            agent_name="builder-1",
            provider="claude",
        )

    notice = damage_notice(path)
    assert notice is not None
    assert notice["file"] == "run_limits.json"

    # A second call after the corrupt file was moved aside MUST still raise DamagedFileError,
    # never mistaking the missing file for a brand-new empty store.
    with pytest.raises(DamagedFileError):
        rl.get_run("run-safe")


# ---------------------------------------------------------------------------
# 3. Shared Disk-Backed "May I Start" Gate (3C)
# ---------------------------------------------------------------------------


def test_may_i_start_shares_one_limit_across_all_spawn_callers():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-shared", max_starts=7, now=t0)

    callers = [
        ("spec_build", "builder-1", "claude"),
        ("workflow", "step-agent-2", "claude"),
        ("auto_unblocked_task", "task-agent-3", "claude"),
        ("handoff", "handoff-agent-4", "claude"),
        ("review", "reviewer-5", "claude"),
        ("friends_review", "peer-reviewer-6", "gemini"),
        ("repair", "repair-agent-7", "claude"),
    ]
    for idx, (kind, name, prov) in enumerate(callers, start=1):
        res = rl.may_i_start_agent(
            "run-shared",
            caller_kind=kind,
            agent_name=name,
            provider=prov,
            now=t0 + idx,
        )
        assert res["allowed"] is True
        assert res["starts_used"] == idx
        assert res["reservation"]["caller_kind"] == kind
        assert res["reservation"]["agent_name"] == name
        assert res["reservation"]["provider"] == prov
        assert res["reservation"]["reservation_id"] == res["reservation_id"]

    # 8th start (e.g. automatic retry) hits the shared ceiling of 7 and pauses the run.
    eighth = rl.may_i_start_agent(
        "run-shared",
        caller_kind="retry",
        agent_name="retry-agent-8",
        provider="claude",
        now=t0 + 10,
    )
    assert eighth["allowed"] is False
    assert eighth["reason"] == "start_limit_reached"
    saved = rl.get_run("run-shared")
    assert saved["starts_used"] == 7
    assert saved["status"] == "paused"
    assert saved["pause_reason"] == "start_limit_reached"


def test_two_concurrent_calls_competing_for_slot_10_allow_one_and_refuse_one():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-race", max_starts=10, now=t0)

    for i in range(9):
        res = rl.may_i_start_agent(
            "run-race",
            caller_kind="workflow",
            agent_name=f"worker-{i + 1}",
            provider="claude",
            now=t0 + i,
        )
        assert res["allowed"] is True

    barrier = threading.Barrier(2)

    def _compete(idx: int) -> dict:
        barrier.wait(timeout=5.0)
        return rl.may_i_start_agent(
            "run-race",
            caller_kind="workflow",
            agent_name=f"contender-{idx}",
            provider="claude",
            now=t0 + 20,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_compete, [1, 2]))

    allowed = [r for r in results if r["allowed"]]
    refused = [r for r in results if not r["allowed"]]
    assert len(allowed) == 1
    assert len(refused) == 1
    assert allowed[0]["starts_used"] == 10
    assert refused[0]["reason"] == "start_limit_reached"

    saved = rl.get_run("run-race")
    assert saved["starts_used"] == 10
    assert len(saved["reservations"]) == 10
    assert saved["status"] == "paused"
    assert saved["pause_reason"] == "start_limit_reached"


@pytest.mark.parametrize(
    "non_running_status",
    [
        "paused",
        "stopping",
        "stopped",
        "waiting_for_approval",
        "limit_reached",
        "interrupted",
    ],
)
def test_may_i_start_refuses_immediately_for_non_running_statuses(non_running_status: str):
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run(f"run-{non_running_status}", now=t0)
    path = data_path("run_limits.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["runs"][f"run-{non_running_status}"]["status"] = non_running_status
    path.write_text(json.dumps(raw), encoding="utf-8")

    res = rl.may_i_start_agent(
        f"run-{non_running_status}",
        caller_kind="workflow",
        agent_name="agent-blocked",
        provider="claude",
        now=t0 + 10,
    )
    assert res["allowed"] is False
    assert rl.get_run(f"run-{non_running_status}")["starts_used"] == 0


def test_active_time_excludes_paused_and_approval_waits_and_enforces_min_useful_seconds():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-clock", max_active_minutes=60, now=t0)

    # Run 20 minutes active (t0 .. t0 + 1200), then pause for 45 minutes (t0 + 1200 .. t0 + 3900).
    rl.pause_run("run-clock", "user_break", now=t0 + 1200)
    rl.resume_run("run-clock", resumed_by="local_mac", now=t0 + 3900)

    # Run 20 more active minutes (t0 + 3900 .. t0 + 5100), then wait 90 minutes for approval.
    rl.pause_run("run-clock", "sensitive_action_approval", waiting_for_approval=True, now=t0 + 5100)
    while_waiting = rl.may_i_start_agent(
        "run-clock",
        caller_kind="workflow",
        agent_name="blocked-during-approval",
        provider="claude",
        now=t0 + 7000,
    )
    assert while_waiting["allowed"] is False

    rl.resume_run("run-clock", resumed_by="local_mac", now=t0 + 10500)

    # 15 minutes later (t0 + 11400): wall clock is 190m, but active time is only 20 + 20 + 15 = 55m!
    allowed_at_55m = rl.may_i_start_agent(
        "run-clock",
        caller_kind="workflow",
        agent_name="agent-at-55m",
        provider="claude",
        min_useful_seconds=120,
        now=t0 + 11400,
    )
    assert allowed_at_55m["allowed"] is True
    assert allowed_at_55m["active_elapsed_seconds"] == pytest.approx(3300.0)
    assert allowed_at_55m["remaining_active_seconds"] == pytest.approx(300.0)

    # 4 minutes later (59m active, 60s remaining < min_useful_seconds=120): refused!
    refused_at_59m = rl.may_i_start_agent(
        "run-clock",
        caller_kind="workflow",
        agent_name="too-late-agent",
        provider="claude",
        min_useful_seconds=120,
        now=t0 + 11640,
    )
    assert refused_at_59m["allowed"] is False
    assert refused_at_59m["reason"] == "insufficient_remaining_time"

    # At 60m active (t0 + 11700, remaining <= 0): marks limit_reached / hard stop.
    refused_at_60m = rl.may_i_start_agent(
        "run-clock",
        caller_kind="workflow",
        agent_name="after-60m-agent",
        provider="claude",
        min_useful_seconds=30,
        now=t0 + 11700,
    )
    assert refused_at_60m["allowed"] is False
    assert refused_at_60m["reason"] == "time_limit_reached"
    assert rl.get_run("run-clock")["status"] == "limit_reached"


def test_paid_key_reserves_upfront_refuses_unknown_cost_and_settles_actual_spend():
    t0 = 1_700_000_000.0
    steps = [{"step_id": "s1", "provider": "claude", "can_bound_cost": True}]
    summary = rl.build_run_limits_summary(
        workflow_id="wf-paid",
        step_providers=steps,
        billing_mode="paid_key",
        allow_paid_key=True,
        max_spend_usd=10.0,
    )
    rl.create_agreed_run(
        "run-paid",
        workflow_id="wf-paid",
        step_providers=steps,
        billing_mode="paid_key",
        allow_paid_key=True,
        max_spend_usd=10.0,
        agreed_summary_digest=summary["summary_digest"],
        now=t0,
    )

    # Never treat missing/unknown estimated cost as $0 on a paid key!
    unknown_res = rl.may_i_start_agent(
        "run-paid",
        caller_kind="workflow",
        agent_name="no-estimate",
        provider="claude",
        estimated_max_cost_usd=None,
        now=t0 + 1,
    )
    assert unknown_res["allowed"] is False
    assert unknown_res["reason"] == "unknown_estimated_cost"
    assert rl.get_run("run-paid")["starts_used"] == 0

    # Agent 1 reserves $6.00 upfront.
    first = rl.may_i_start_agent(
        "run-paid",
        caller_kind="workflow",
        agent_name="paid-1",
        provider="claude",
        estimated_max_cost_usd=6.0,
        now=t0 + 2,
    )
    assert first["allowed"] is True
    assert first["total_reserved_spend_usd"] == pytest.approx(6.0)

    # Agent 1 settles at $2.25 actual spend, freeing the extra $3.75 reservation.
    settled = rl.settle_agent_spend("run-paid", first["reservation_id"], 2.25, now=t0 + 10)
    assert settled["settled_spend_usd"] == pytest.approx(2.25)
    assert settled["reserved_spend_usd"] == pytest.approx(0.0)

    # Agent 2 reserves $5.00 while running ($2.25 settled + $5.00 reserved = $7.25 <= $10.00).
    second = rl.may_i_start_agent(
        "run-paid",
        caller_kind="workflow",
        agent_name="paid-2",
        provider="claude",
        estimated_max_cost_usd=5.0,
        now=t0 + 12,
    )
    assert second["allowed"] is True

    # Agent 3 asks for $3.00 while Agent 2 is still in progress ($2.25 + $5.00 + $3.00 = $10.25 > $10.00).
    third = rl.may_i_start_agent(
        "run-paid",
        caller_kind="workflow",
        agent_name="paid-3",
        provider="claude",
        estimated_max_cost_usd=3.0,
        now=t0 + 13,
    )
    assert third["allowed"] is False
    assert third["reason"] == "spend_limit_reached"
    saved = rl.get_run("run-paid")
    assert saved["status"] == "paused"
    assert saved["pause_reason"] == "spend_limit_reached"
    assert saved["starts_used"] == 2


def test_subscription_ignores_per_start_dollar_cap_and_checks_casefolded_codex_email_quota(monkeypatch):
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-sub-codex", now=t0)
    ledger = get_usage_ledger()

    # Seed "default" account as exhausted, while signed-in user "tori@example.com" has plenty of quota.
    ledger.commit_batch(
        events=[],
        quotas=[
            QuotaSnapshotRecord(
                provider="codex",
                account_key="default",
                window_key="five_hour",
                status="cooldown_rejected",
                used_percent=100.0,
                resets_at_epoch=int(t0 + 3600),
                observed_at_epoch=t0,
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="tori@example.com",
                window_key="five_hour",
                status="ok",
                used_percent=35.0,
                resets_at_epoch=int(t0 + 3600),
                observed_at_epoch=t0,
            ),
        ],
    )

    # Even with a huge estimated dollar figure, subscription has NO per-start dollar cap,
    # and casefolded codex_account_email ignores the exhausted "default" row.
    ok_res = rl.may_i_start_agent(
        "run-sub-codex",
        caller_kind="review",
        agent_name="codex-reviewer-1",
        provider="codex",
        estimated_max_cost_usd=999.0,
        codex_account_email="  Tori@Example.COM ",
        now=t0 + 5,
    )
    assert ok_res["allowed"] is True

    # Now exhaust Tori's own Codex quota window and verify chatgpt_sign_in fallback works too.
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "Tori@Example.COM", "waiting": False, "problem": None},
    )
    ledger.commit_batch(
        events=[],
        quotas=[
            QuotaSnapshotRecord(
                provider="codex",
                account_key="tori@example.com",
                window_key="five_hour",
                status="cooldown_rejected",
                used_percent=100.0,
                resets_at_epoch=int(t0 + 1800),
                observed_at_epoch=t0 + 10,
            )
        ],
    )

    exhausted_res = rl.may_i_start_agent(
        "run-sub-codex",
        caller_kind="review",
        agent_name="codex-reviewer-2",
        provider="codex",
        now=t0 + 15,
    )
    assert exhausted_res["allowed"] is False
    assert exhausted_res["reason"] == "quota_exhausted"
    assert rl.get_run("run-sub-codex")["status"] == "paused"
    assert rl.get_run("run-sub-codex")["pause_reason"] == "quota_exhausted"

    # Even AFTER the 5-hour quota window resets (t0 + 4000 > resets_at_epoch),
    # the run MUST stay paused and never auto-resume on reset!
    after_reset = rl.may_i_start_agent(
        "run-sub-codex",
        caller_kind="review",
        agent_name="codex-reviewer-3",
        provider="codex",
        now=t0 + 4000,
    )
    assert after_reset["allowed"] is False
    assert rl.get_run("run-sub-codex")["status"] == "paused"


# ---------------------------------------------------------------------------
# 4. Warning, Hard Stop, Confirmed Stop, & Restart Recovery (3C)
# ---------------------------------------------------------------------------


def test_check_run_clock_one_time_warning_and_hard_stop_at_60_minutes():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-timer", max_active_minutes=60, now=t0)

    c_early = rl.check_run_clock("run-timer", warning_lead_seconds=300, now=t0 + 50 * 60)
    assert c_early["warning_due"] is False
    assert c_early["hard_stop_due"] is False

    # At 55m (300s left), emits one-time warning.
    c_warn_1 = rl.check_run_clock("run-timer", warning_lead_seconds=300, now=t0 + 55 * 60)
    assert c_warn_1["warning_due"] is True
    assert c_warn_1["hard_stop_due"] is False

    # Second check at 56m does NOT re-emit the warning.
    c_warn_2 = rl.check_run_clock("run-timer", warning_lead_seconds=300, now=t0 + 56 * 60)
    assert c_warn_2["warning_due"] is False
    assert c_warn_2["hard_stop_due"] is False

    # Start an agent at minute 59 with a short min_useful_seconds=30, then hit minute 60 hard stop.
    started_59 = rl.may_i_start_agent(
        "run-timer",
        caller_kind="workflow",
        agent_name="late-builder",
        provider="claude",
        min_useful_seconds=30,
        now=t0 + 59 * 60,
    )
    assert started_59["allowed"] is True

    c_stop = rl.check_run_clock("run-timer", warning_lead_seconds=300, now=t0 + 60 * 60)
    assert c_stop["hard_stop_due"] is True
    assert c_stop["keep_changes"] is True
    assert rl.get_run("run-timer")["status"] == "limit_reached"


def test_begin_stop_persists_first_blocks_late_repairs_and_waits_for_confirmed_death():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-stop", now=t0)

    stopping = rl.begin_stop_run(
        "run-stop",
        active_agents=[
            {"name": "builder-a", "pid": 31001},
            {"name": "reviewer-b", "pid": 31002},
        ],
        now=t0 + 30,
    )
    assert stopping["status"] == "stopping"
    assert stopping["stop_requested"] is True

    # Verify persisted on disk right away before any process signals happen.
    on_disk = json.loads(data_path("run_limits.json").read_text(encoding="utf-8"))["runs"]["run-stop"]
    assert on_disk["status"] == "stopping"
    assert on_disk["stop_requested"] is True

    # A late review result or repair handoff after Stop starts nothing.
    for late_kind in ("review", "repair", "handoff"):
        late = rl.may_i_start_agent(
            "run-stop",
            caller_kind=late_kind,
            agent_name=f"late-{late_kind}",
            provider="claude",
            now=t0 + 31,
        )
        assert late["allowed"] is False
        assert late["reason"] == "run_stopping"

    # Partial confirmation keeps status "stopping" and names unconfirmed agents.
    partial = rl.finalize_stop_run(
        "run-stop",
        confirmed_dead=["builder-a"],
        unconfirmed_agents=["reviewer-b"],
        now=t0 + 35,
    )
    assert partial["status"] == "stopping"
    assert partial["unconfirmed_agents"] == ["reviewer-b"]

    # Only when unconfirmed_agents is empty and all tracked processes are confirmed dead does it show "stopped".
    final = rl.finalize_stop_run(
        "run-stop",
        confirmed_dead=["builder-a", "reviewer-b"],
        unconfirmed_agents=[],
        now=t0 + 40,
    )
    assert final["status"] == "stopped"
    assert final["unconfirmed_agents"] == []


def test_recover_runs_on_startup_reconnects_live_agents_and_starts_nothing_new():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-restart", now=t0)

    r1 = rl.may_i_start_agent(
        "run-restart",
        caller_kind="workflow",
        agent_name="still-working-agent",
        provider="claude",
        pid=61001,
        now=t0 + 5,
    )
    r2 = rl.may_i_start_agent(
        "run-restart",
        caller_kind="workflow",
        agent_name="exited-during-crash",
        provider="claude",
        pid=61002,
        now=t0 + 6,
    )
    assert r1["allowed"] and r2["allowed"]

    checked: list[tuple[str, int | None]] = []

    def _checker(name: str, pid: int | None) -> bool:
        checked.append((name, pid))
        return name == "still-working-agent" and pid == 61001

    recovery = rl.recover_runs_on_startup(_checker, now=t0 + 120)
    assert ("still-working-agent", 61001) in checked
    assert ("exited-during-crash", 61002) in checked
    assert recovery["started_new_agents"] == []

    rec_run = rl.get_run("run-restart")
    assert rec_run["status"] == "paused_after_restart_working"
    assert rec_run["starts_used"] == 2
    assert [a["name"] for a in rec_run["working_agents"]] == ["still-working-agent"]

    # Nothing new can start automatically after restart until a human explicitly resumes.
    blocked = rl.may_i_start_agent(
        "run-restart",
        caller_kind="workflow",
        agent_name="auto-next-step",
        provider="claude",
        now=t0 + 125,
    )
    assert blocked["allowed"] is False

    rl.resume_run("run-restart", resumed_by="local_mac", now=t0 + 130)
    resumed_start = rl.may_i_start_agent(
        "run-restart",
        caller_kind="workflow",
        agent_name="human-resumed-step",
        provider="claude",
        now=t0 + 131,
    )
    assert resumed_start["allowed"] is True
    assert resumed_start["starts_used"] == 3


# ---------------------------------------------------------------------------
# 5. Human-Only Limit Raise Flow (3B & 3E)
# ---------------------------------------------------------------------------


def test_request_limit_raise_refuses_ai_and_non_control_callers_and_pauses_run():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-raise-auth", max_starts=10, now=t0)

    for forbidden_actor in (
        "agent",
        "workflow",
        "script",
        "claude",
        "paired_phone_view",
        "paired_phone_interact",
    ):
        with pytest.raises(rl.UnauthorizedLimitRaiseError):
            rl.request_limit_raise(
                "run-raise-auth",
                field="max_starts",
                new_value=15,
                requested_by=forbidden_actor,
                now=t0 + 10,
            )

    # Active run stays untouched after forbidden attempts.
    assert rl.get_run("run-raise-auth")["status"] == "running"
    assert rl.get_run("run-raise-auth")["limits"]["max_starts"] == 10

    # Full-control paired phone CAN request a raise, which pauses the run and creates a bound expiring request.
    req = rl.request_limit_raise(
        "run-raise-auth",
        field="max_starts",
        new_value=15,
        requested_by="paired_phone_control",
        likely_extra_cost="unknown",
        now=t0 + 20,
    )
    assert req["run_id"] == "run-raise-auth"
    assert req["field"] == "max_starts"
    assert req["old_value"] == 10
    assert req["new_value"] == 15
    assert req["likely_extra_cost"] == "unknown"
    assert req["expires_at"] > t0 + 20
    assert req["binding_value"] == f"{req['request_id']}:max_starts:15"
    assert rl.get_run("run-raise-auth")["status"] == "paused"


def test_apply_approved_limit_raise_rejects_exceptions_wrong_binding_expiry_and_replays():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-raise-1", max_starts=10, now=t0)
    _make_agreed_subscription_run("run-raise-2", max_starts=10, now=t0)

    req = rl.request_limit_raise(
        "run-raise-1",
        field="max_starts",
        new_value=16,
        requested_by="local_mac",
        now=t0 + 10,
    )
    rid = req["request_id"]

    # 1. One-time exception cannot raise a limit.
    with pytest.raises(rl.InvalidLimitRaiseApprovalError):
        rl.apply_approved_limit_raise(
            "run-raise-1",
            request_id=rid,
            approval_receipt=_strict_raise_receipt(
                run_id="run-raise-1",
                request_id=rid,
                field="max_starts",
                new_value=16,
                now=t0 + 15,
                used_exception=True,
            ),
            now=t0 + 15,
        )

    # 2. "Merge anyway" or plan approval action cannot raise a limit.
    for wrong_action in ("review.override", "plan.approve", "run.final_approval"):
        with pytest.raises(rl.InvalidLimitRaiseApprovalError):
            rl.apply_approved_limit_raise(
                "run-raise-1",
                request_id=rid,
                approval_receipt=_strict_raise_receipt(
                    run_id="run-raise-1",
                    request_id=rid,
                    field="max_starts",
                    new_value=16,
                    now=t0 + 15,
                    action=wrong_action,
                ),
                now=t0 + 15,
            )

    # 3. Receipt tied to another run_id cannot raise this run's limit.
    with pytest.raises(rl.InvalidLimitRaiseApprovalError):
        rl.apply_approved_limit_raise(
            "run-raise-1",
            request_id=rid,
            approval_receipt=_strict_raise_receipt(
                run_id="run-raise-2",
                request_id=rid,
                field="max_starts",
                new_value=16,
                now=t0 + 15,
            ),
            now=t0 + 15,
        )

    # 4. Tampered binding_value (e.g. different limit value) is refused.
    with pytest.raises(rl.InvalidLimitRaiseApprovalError):
        rl.apply_approved_limit_raise(
            "run-raise-1",
            request_id=rid,
            approval_receipt=_strict_raise_receipt(
                run_id="run-raise-1",
                request_id=rid,
                field="max_starts",
                new_value=99,
                now=t0 + 15,
            ),
            now=t0 + 15,
        )

    # 5. Expired approval receipt is refused.
    with pytest.raises(rl.InvalidLimitRaiseApprovalError):
        rl.apply_approved_limit_raise(
            "run-raise-1",
            request_id=rid,
            approval_receipt=_strict_raise_receipt(
                run_id="run-raise-1",
                request_id=rid,
                field="max_starts",
                new_value=16,
                now=t0 + 15,
                expires_offset=-1.0,
            ),
            now=t0 + 15,
        )

    # 6. Expired raise request (old alert) is refused even with a fresh receipt.
    expired_req = rl.request_limit_raise(
        "run-raise-2",
        field="max_starts",
        new_value=20,
        requested_by="local_mac",
        ttl_seconds=60,
        now=t0 + 10,
    )
    with pytest.raises(rl.ExpiredLimitRaiseError):
        rl.apply_approved_limit_raise(
            "run-raise-2",
            request_id=expired_req["request_id"],
            approval_receipt=_strict_raise_receipt(
                run_id="run-raise-2",
                request_id=expired_req["request_id"],
                field="max_starts",
                new_value=20,
                now=t0 + 120,
                receipt_id="rcpt-fresh",
            ),
            now=t0 + 120,
        )

    # 7. Valid Mac strict receipt succeeds once and records device + timestamp.
    valid_receipt = _strict_raise_receipt(
        run_id="run-raise-1",
        request_id=rid,
        field="max_starts",
        new_value=16,
        now=t0 + 25,
        receipt_id="rcpt-valid-1",
        approved_by_device="local_mac",
    )
    updated = rl.apply_approved_limit_raise(
        "run-raise-1",
        request_id=rid,
        approval_receipt=valid_receipt,
        now=t0 + 25,
    )
    assert updated["limits"]["max_starts"] == 16
    assert updated["last_limit_raise"]["approved_by_device"] == "local_mac"
    assert updated["last_limit_raise"]["approved_at"] == pytest.approx(t0 + 25)

    # 8. Replaying the same request_id OR the same receipt_id is refused.
    with pytest.raises(rl.InvalidLimitRaiseApprovalError):
        rl.apply_approved_limit_raise(
            "run-raise-1",
            request_id=rid,
            approval_receipt=_strict_raise_receipt(
                run_id="run-raise-1",
                request_id=rid,
                field="max_starts",
                new_value=16,
                now=t0 + 26,
                receipt_id="rcpt-second",
            ),
            now=t0 + 26,
        )

    req_next = rl.request_limit_raise(
        "run-raise-1",
        field="max_starts",
        new_value=22,
        requested_by="local_mac",
        now=t0 + 30,
    )
    with pytest.raises(rl.InvalidLimitRaiseApprovalError):
        rl.apply_approved_limit_raise(
            "run-raise-1",
            request_id=req_next["request_id"],
            approval_receipt={
                **valid_receipt,
                "binding_value": f"{req_next['request_id']}:max_starts:22",
            },
            now=t0 + 31,
        )


def test_raising_limits_never_enables_paid_key_changes_provider_or_approves_final_result():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run(
        "run-invariants",
        step_providers={"build": "claude", "review": "codex"},
        max_starts=10,
        max_active_minutes=60,
        now=t0,
    )

    # Attempting to raise non-limit fields or max_spend_usd on a subscription run is refused.
    for forbidden_field, val in (
        ("billing_mode", "paid_key"),
        ("step_providers", {"build": "gemini"}),
        ("final_approved", True),
        ("max_spend_usd", 25.0),
    ):
        with pytest.raises(rl.InvalidLimitRaiseError):
            rl.request_limit_raise(
                "run-invariants",
                field=forbidden_field,
                new_value=val,  # type: ignore[arg-type]
                requested_by="local_mac",
                now=t0 + 5,
            )

    req = rl.request_limit_raise(
        "run-invariants",
        field="max_active_minutes",
        new_value=90,
        requested_by="paired_phone_control",
        now=t0 + 10,
    )
    updated = rl.apply_approved_limit_raise(
        "run-invariants",
        request_id=req["request_id"],
        approval_receipt=_strict_raise_receipt(
            run_id="run-invariants",
            request_id=req["request_id"],
            field="max_active_minutes",
            new_value=90,
            now=t0 + 15,
            receipt_id="rcpt-inv-1",
        ),
        now=t0 + 15,
    )

    assert updated["limits"]["max_active_minutes"] == 90
    assert updated["limits"]["max_starts"] == 10
    assert updated["limits"]["billing_mode"] == "subscription"
    assert updated["limits"]["max_spend_usd"] == 0.0
    assert updated["step_providers"] == rl.build_run_limits_summary(
        workflow_id="wf-alpha",
        step_providers={"build": "claude", "review": "codex"},
    )["step_providers"]
    assert updated["final_approved"] is False


def test_paid_key_rejects_string_unknown_cost_and_handles_float_cent_boundaries():
    t0 = 1_700_000_000.0
    steps = [{"step_id": "s1", "provider": "claude", "can_bound_cost": True}]
    summary = rl.build_run_limits_summary(
        workflow_id="wf-cents",
        step_providers=steps,
        billing_mode="paid_key",
        allow_paid_key=True,
        max_spend_usd=0.30,
    )
    rl.create_agreed_run(
        "run-cents",
        workflow_id="wf-cents",
        step_providers=steps,
        billing_mode="paid_key",
        allow_paid_key=True,
        max_spend_usd=0.30,
        agreed_summary_digest=summary["summary_digest"],
        now=t0,
    )

    unknown_str = rl.may_i_start_agent(
        "run-cents",
        caller_kind="workflow",
        agent_name="str-unknown",
        provider="claude",
        estimated_max_cost_usd="unknown",  # type: ignore[arg-type]
        now=t0 + 1,
    )
    assert unknown_str["allowed"] is False
    assert unknown_str["reason"] == "unknown_estimated_cost"

    a1 = rl.may_i_start_agent(
        "run-cents",
        caller_kind="workflow",
        agent_name="cent-10",
        provider="claude",
        estimated_max_cost_usd=0.10,
        now=t0 + 2,
    )
    a2 = rl.may_i_start_agent(
        "run-cents",
        caller_kind="workflow",
        agent_name="cent-20",
        provider="claude",
        estimated_max_cost_usd=0.20,
        now=t0 + 3,
    )
    assert a1["allowed"] is True
    assert a2["allowed"] is True


def test_stopping_persists_across_startup_recovery_and_unaccounted_agents_block_stopped():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run("run-stop-restart", now=t0)
    r1 = rl.may_i_start_agent(
        "run-stop-restart",
        caller_kind="workflow",
        agent_name="worker-1",
        provider="claude",
        now=t0 + 1,
    )
    rl.attach_agent_pid("run-stop-restart", r1["reservation_id"], pid=71001, now=t0 + 2)
    rl.begin_stop_run("run-stop-restart", now=t0 + 10)

    # Simulate app restart while worker-1 is still shutting down.
    rec = rl.recover_runs_on_startup(lambda name, pid: pid == 71001, now=t0 + 15)
    assert rec["recovered_runs"]["run-stop-restart"]["status"] == "stopping"
    assert rl.get_run("run-stop-restart")["status"] == "stopping"

    blocked = rl.may_i_start_agent(
        "run-stop-restart",
        caller_kind="repair",
        agent_name="post-restart-repair",
        provider="claude",
        now=t0 + 16,
    )
    assert blocked["allowed"] is False
    assert blocked["reason"] == "run_stopping"

    # Calling finalize_stop_run without confirming worker-1 dead keeps status "stopping".
    still_stopping = rl.finalize_stop_run(
        "run-stop-restart",
        confirmed_dead=[],
        unconfirmed_agents=[],
        now=t0 + 17,
    )
    assert still_stopping["status"] == "stopping"
    assert still_stopping["unconfirmed_agents"] == ["worker-1"]

    stopped = rl.finalize_stop_run(
        "run-stop-restart",
        confirmed_dead=["worker-1"],
        unconfirmed_agents=[],
        now=t0 + 20,
    )
    assert stopped["status"] == "stopped"


def test_finding_repairs_cap_and_unused_reservation_release_and_resume_after_raise():
    t0 = 1_700_000_000.0
    _make_agreed_subscription_run(
        "run-repairs",
        max_starts=4,
        max_repair_rounds_per_finding=2,
        now=t0,
    )

    # Reserve and immediately refund a pre-launch failure (no PID attached).
    aborted = rl.may_i_start_agent(
        "run-repairs",
        caller_kind="spec_build",
        agent_name="aborted-builder",
        provider="claude",
        now=t0 + 1,
    )
    assert aborted["allowed"] is True
    rl.release_unused_reservation("run-repairs", aborted["reservation_id"], now=t0 + 2)
    assert rl.get_run("run-repairs")["starts_used"] == 0

    # Two repairs for finding F-1 succeed and count toward starts_used.
    rep1 = rl.may_i_start_agent(
        "run-repairs",
        caller_kind="repair",
        agent_name="fix-1",
        provider="claude",
        finding_id="F-1",
        repair_note="first attempt",
        now=t0 + 3,
    )
    rl.mark_agent_ended("run-repairs", reservation_id=rep1["reservation_id"], now=t0 + 4)
    rep2 = rl.may_i_start_agent(
        "run-repairs",
        caller_kind="repair",
        agent_name="fix-2",
        provider="claude",
        finding_id="F-1",
        repair_note="second attempt",
        now=t0 + 5,
    )
    rl.mark_agent_ended("run-repairs", reservation_id=rep2["reservation_id"], now=t0 + 6)
    assert rl.get_run("run-repairs")["starts_used"] == 2

    # Third repair for F-1 hits max_repair_rounds_per_finding=2 and returns what was tried.
    rep3 = rl.may_i_start_agent(
        "run-repairs",
        caller_kind="repair",
        agent_name="fix-3",
        provider="claude",
        finding_id="F-1",
        now=t0 + 7,
    )
    assert rep3["allowed"] is False
    assert rep3["reason"] == "repair_rounds_exhausted"
    assert len(rep3["attempts_tried"]) == 2

    # Cannot resume while repair rounds remain exhausted.
    with pytest.raises(rl.RunStateError):
        rl.resume_run("run-repairs", resumed_by="local_mac", now=t0 + 8)

    # Human raises max_repair_rounds_per_finding to 3 on Mac, then resumes.
    req = rl.request_limit_raise(
        "run-repairs",
        field="max_repair_rounds_per_finding",
        new_value=3,
        requested_by="local_mac",
        now=t0 + 9,
    )
    rl.apply_approved_limit_raise(
        "run-repairs",
        request_id=req["request_id"],
        approval_receipt=_strict_raise_receipt(
            run_id="run-repairs",
            request_id=req["request_id"],
            field="max_repair_rounds_per_finding",
            new_value=3,
            now=t0 + 10,
            receipt_id="rcpt-rep-raise",
        ),
        now=t0 + 10,
    )
    rl.resume_run("run-repairs", resumed_by="local_mac", now=t0 + 11)
    rep3_retry = rl.may_i_start_agent(
        "run-repairs",
        caller_kind="repair",
        agent_name="fix-3",
        provider="claude",
        finding_id="F-1",
        now=t0 + 12,
    )
    assert rep3_retry["allowed"] is True
    assert rep3_retry["starts_used"] == 3

