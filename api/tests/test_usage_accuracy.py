"""Accuracy regressions found by checking the Usage ledger against real local logs (→3247)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from routers import costs as costs_router
from services.usage_adapters.antigravity import discover_antigravity_transcripts
from services.usage_adapters.codex import parse_codex_session_batch
from services.usage_adapters.models import NormalizedUsageEvent, QuotaSnapshotRecord
from services.usage_adapters.projects import resolve_project_from_cwd
from services.usage_ledger import UsageLedger, get_usage_ledger, local_period_start
from services.usage_pricing import calculate_token_cost_usd, lookup_model_price


def _event(event_id: str, **over) -> NormalizedUsageEvent:
    now = datetime.now(timezone.utc)
    base = dict(
        event_id=event_id,
        provider="claude",
        runtime="claude_cli",
        origin="external",
        event_kind="model_request",
        model="claude-opus-5-6",
        ts_iso=now.isoformat(),
        ts_epoch=now.timestamp(),
        local_date=now.astimezone().strftime("%Y-%m-%d"),
        billing_method="subscription",
        auth_evidence="test",
        new_input_tokens=100,
        output_tokens=50,
        total_input_tokens=100,
        total_tokens=150,
    )
    base.update(over)
    return NormalizedUsageEvent(**base)


def _rows(*events: NormalizedUsageEvent) -> list[dict]:
    return [dict(e.__dict__) for e in events]


# --- token totals ---------------------------------------------------------------


def test_thinking_tokens_already_inside_output_are_not_counted_twice():
    """Claude and Codex report thinking as part of output; Gemini reports it separately."""
    result = costs_router._aggregate_normalized_rows(
        _rows(
            _event("claude:1", output_tokens=50, reasoning_tokens=30, total_tokens=150),
            _event(
                "gemini:1",
                provider="gemini",
                runtime="gemini_cli",
                model="gemini-3.1-pro",
                output_tokens=50,
                reasoning_tokens=30,
                total_tokens=180,
            ),
        )
    )
    assert result["total_output_tokens"] == 50 + 80
    assert result["total_input_tokens_with_cache"] + result["total_output_tokens"] == 330
    by_provider = {p["provider"]: p for p in result["by_provider"]}
    assert by_provider["claude"]["output_tokens"] == 50
    assert by_provider["gemini"]["output_tokens"] == 80


def test_codex_cost_does_not_bill_reasoning_on_top_of_output(tmp_path: Path):
    log = tmp_path / "rollout-1.jsonl"
    usage = {
        "input_tokens": 1000,
        "cached_input_tokens": 400,
        "output_tokens": 200,
        "reasoning_output_tokens": 150,
        "total_tokens": 1200,
    }
    lines = [
        {"type": "session_meta", "payload": {"id": "s1"}},
        {"type": "turn_context", "payload": {"model": "gpt-6.3-astra"}},
        {
            "type": "event_msg",
            "timestamp": "2026-12-20T12:00:00Z",
            "payload": {
                "type": "token_count",
                "info": {"last_token_usage": usage, "total_token_usage": usage},
            },
        },
    ]
    log.write_text("".join(json.dumps(line) + "\n" for line in lines))
    ev = parse_codex_session_batch(log).events[0]
    assert ev.total_tokens == 1200
    assert ev.estimated_cost_usd == pytest.approx((600 * 8 + 400 * 0.4 + 200 * 40) / 1_000_000)


# --- request counts and billing labels ------------------------------------------


def test_request_counts_leave_out_agent_launches_everywhere():
    spawn = _event(
        "audit:spawn",
        runtime="ostk_agent",
        origin="youros",
        event_kind="agent_spawn",
        billing_method="unknown",
        agent_name="helper",
        new_input_tokens=0,
        output_tokens=0,
        total_input_tokens=0,
        total_tokens=0,
    )
    result = costs_router._aggregate_normalized_rows(_rows(_event("claude:1"), spawn))
    assert result["model_request_count"] == 1
    assert sum(m["requests"] for m in result["by_model"]) == 1
    assert sum(d["requests"] for d in result["by_date"]) == 1
    assert result["by_date"][0]["by_provider"]["claude"]["count"] == 1
    breakdown = result["billing_breakdown"]
    assert breakdown["subscription_requests"] == 1
    assert breakdown["unknown_requests"] == 0


def test_mixed_billing_is_labelled_by_the_larger_share_not_the_first_row():
    result = costs_router._aggregate_normalized_rows(
        _rows(
            _event("claude:old", billing_method="unknown", total_tokens=150),
            _event("claude:new", new_input_tokens=9_950, total_input_tokens=9_950, total_tokens=10_000),
        )
    )
    assert result["by_model"][0]["billing_method"] == "subscription"
    assert result["by_provider"][0]["billing_method"] == "subscription"


def test_subagent_usage_gets_its_own_history_row():
    result = costs_router._aggregate_normalized_rows(
        _rows(
            _event("claude:main", session_id="s1"),
            _event("claude:sub", session_id="s1", agent_name="agent-abc", parent_agent_id="s1"),
        )
    )
    assert len(result["agents"]) == 2
    assert {r["agent_name"] for r in result["agents"]} == {None, "agent-abc"}


# --- pricing (checked 2026-12-25 against the official price pages) ----------------


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-fable-5-2", (8.00, 40.00, 10.00, 16.00, 0.20)),
        ("claude-fable-5-1", (10.00, 50.00, 12.50, 20.00, 0.25)),
        ("claude-fable-5", (10.00, 50.00, 12.50, 20.00, 1.00)),
        ("claude-opus-5", (5.00, 25.00, 6.25, 10.00, 0.50)),
        ("claude-opus-5-6", (4.00, 20.00, 5.00, 8.00, 0.20)),
        ("claude-sonnet-5", (2.00, 10.00, 2.50, 4.00, 0.20)),
        ("claude-sonnet-5-6", (2.00, 10.00, 2.50, 4.00, 0.10)),
        ("gpt-6.3-astra", (8.00, 40.00, 10.00, 20.00, 0.40)),
        ("gpt-6.2-sol", (2.00, 10.00, 2.50, 5.00, 0.10)),
    ],
)
def test_rates_match_official_price_pages(model, expected):
    e = lookup_model_price(model, as_of=date(2026, 12, 25))
    assert e is not None
    assert (
        e.input_per_m,
        e.output_per_m,
        e.cache_write_5m_per_m,
        e.cache_write_1h_per_m,
        e.cache_read_per_m,
    ) == expected


def test_names_missing_from_the_price_page_stay_unpriced():
    assert lookup_model_price("gpt-6.3") is None
    assert lookup_model_price("gpt-6.2-mystery") is None


def test_long_prompt_rates_apply_per_request():
    kwargs = dict(output_tokens=1_000_000, as_of=date(2026, 12, 25))
    short = calculate_token_cost_usd("claude-haiku-5-5", new_input_tokens=100_000, **kwargs)
    long = calculate_token_cost_usd(
        "claude-haiku-5-5", new_input_tokens=1_000, cache_read_tokens=100_000, **kwargs
    )
    assert short == pytest.approx(0.01 + 0.50)
    assert long == pytest.approx(0.0005 + 0.005 + 2.50)


def test_announced_price_change_starts_on_its_date():
    before = lookup_model_price("gemini-3.8-flash", as_of=date(2026, 12, 31))
    after = lookup_model_price("gemini-3.8-flash", as_of=date(2027, 1, 1))
    assert before.input_per_m == 0.75
    assert after.input_per_m == 1.50


# --- projects -------------------------------------------------------------------


def _fake_home(tmp_path: Path, monkeypatch) -> Path:
    """A home folder outside the temp locations the project resolver ignores."""
    from services.usage_adapters import projects

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(projects, "_TEMP_PREFIXES", ())
    monkeypatch.setattr(projects.Path, "home", classmethod(lambda cls: home))
    projects.clear_project_cache()
    return home


def test_deleted_file_inside_a_repo_belongs_to_the_repo(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, monkeypatch)
    repo = home / "claude" / "shop"
    (repo / ".git").mkdir(parents=True)
    _, label, path = resolve_project_from_cwd(str(repo / "src" / "gone.ts"))
    assert (label, path) == ("shop", str(repo))


def test_linked_worktree_beside_the_repo_belongs_to_the_repo(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, monkeypatch)
    repo = home / "claude" / "shop"
    (repo / ".git" / "worktrees" / "shop-fix").mkdir(parents=True)
    side = home / "claude" / "shop-fix"
    side.mkdir()
    (side / ".git").write_text(f"gitdir: {repo}/.git/worktrees/shop-fix\n")
    assert resolve_project_from_cwd(str(side)) == resolve_project_from_cwd(str(repo))


def test_assistant_folders_and_scratch_chats_are_unattributed(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, monkeypatch)
    for rel in (".claude/plans", ".youros/plans", "Documents/Codex/2026-12-20/should"):
        folder = home / rel
        folder.mkdir(parents=True)
        assert resolve_project_from_cwd(str(folder))[0] == "unattributed", rel
    assert resolve_project_from_cwd(str(home))[0] == "unattributed"


def test_removed_project_folder_keeps_its_own_name(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, monkeypatch)
    (home / "claude").mkdir()
    label = resolve_project_from_cwd(str(home / "claude" / "old-app" / "api" / "schemas.py"))[1]
    assert label == "old-app"


def test_antigravity_skips_assistant_folders_when_finding_the_project(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, monkeypatch)
    repo = home / "claude" / "shop"
    (repo / ".git").mkdir(parents=True)
    logs = home / ".gemini" / "antigravity" / "brain" / "conv-1" / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    calls = [
        {"args": {"TargetFile": str(home / ".claude" / "plans" / "plan.md")}},
        {"args": {"TargetFile": str(repo / "src" / "a.ts")}},
    ]
    (logs / "transcript.jsonl").write_text(json.dumps({"tool_calls": calls}) + "\n")
    [(_, _, cwd)] = discover_antigravity_transcripts(home)
    assert resolve_project_from_cwd(cwd)[1] == "shop"


def test_project_row_shows_the_project_folder_not_the_first_file_touched(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, monkeypatch)
    repo = home / "claude" / "shop"
    (repo / ".git").mkdir(parents=True)
    cwd = str(repo / "src" / "a.ts")
    pid, label, _ = resolve_project_from_cwd(cwd)
    result = costs_router._aggregate_normalized_rows(
        _rows(_event("claude:1", cwd=cwd, project_id=pid, project_label=label), _event("claude:2"))
    )
    paths = {p["label"]: p["repo_path"] for p in result["by_project"]}
    assert paths == {"shop": str(repo), "Unattributed": None}


@pytest.mark.asyncio
async def test_cache_write_causes_cover_the_chosen_period():
    from main import app

    profile = AsyncMock(return_value={"api_calls": 1})
    with patch.object(costs_router.ostk, "profile_cache", new=profile):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.get("/api/costs/kernel-cache?period=today")
            await client.get("/api/costs/kernel-cache?period=all")
    today, everything = profile.await_args_list
    midnight = datetime.combine(date.today(), datetime.min.time()).astimezone(timezone.utc)
    assert today.kwargs["since"] == midnight.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert "since" not in everything.kwargs


# --- ledger upkeep ----------------------------------------------------------------


def test_older_rows_are_repriced_and_regrouped_when_the_rules_change(tmp_path, monkeypatch):
    home = _fake_home(tmp_path, monkeypatch)
    repo = home / "claude" / "shop"
    (repo / ".git").mkdir(parents=True)
    db = tmp_path / "ledger.db"
    ledger = UsageLedger(db)
    ledger.commit_batch(
        events=[
            _event(
                "claude:1",
                cwd=str(repo / "gone.ts"),
                project_id="repo-wrong",
                project_label="gone.ts",
                estimated_cost_usd=99.0,
                pricing_status="priced",
                pricing_version="old",
            )
        ],
        quotas=[],
    )
    before = ledger.get_revision()
    conn = sqlite3.connect(db)
    conn.execute("UPDATE ledger_meta SET value = 'old' WHERE key = 'derived_version'")
    conn.commit()
    conn.close()

    reopened = UsageLedger(db)
    [row] = reopened.query_events()
    assert row["project_label"] == "shop"
    assert row["estimated_cost_usd"] == pytest.approx((100 * 4 + 50 * 20) / 1_000_000)
    assert reopened.get_revision() > before


def test_period_start_is_local_midnight_across_a_clock_change(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "America/Chicago")
    time.tzset()
    try:
        # Clocks went back on 2026-11-01, inside this 7-day window.
        start = local_period_start("week", now=datetime(2026, 11, 4, 12, 0).astimezone())
        assert start.astimezone().strftime("%Y-%m-%d %H:%M") == "2026-10-29 00:00"
    finally:
        monkeypatch.undo()
        time.tzset()


# --- live status --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_costs_reports_current_indexing_state_not_the_cached_one():
    from main import app

    ledger = get_usage_ledger()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            ledger._indexing_status = {"state": "indexing", "progress_pct": 40, "providers_indexed": {}}
            first = (await client.get("/api/costs?period=all")).json()
            ledger._indexing_status = {"state": "ready", "progress_pct": 100, "providers_indexed": {}}
            second = (await client.get("/api/costs?period=all")).json()
    finally:
        ledger._indexing_status = {"state": "ready", "progress_pct": 100, "providers_indexed": {}}
    assert first["indexing_status"]["state"] == "indexing"
    assert second["indexing_status"]["state"] == "ready"


def test_failed_background_index_does_not_leave_the_page_indexing_forever(monkeypatch):
    ledger = get_usage_ledger()
    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "1")
    monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)

    def boom(_ledger):
        raise OSError("disk went away")

    monkeypatch.setattr(costs_router, "_sync_external_sources_once", boom)
    costs_router._trigger_external_sync(ledger)
    with costs_router._external_sync_lock:
        assert ledger.get_indexing_status()["state"] == "ready"


@pytest.mark.asyncio
async def test_claude_limit_notice_clears_once_claude_answers_again():
    from main import app

    ledger = get_usage_ledger()
    now = datetime.now(timezone.utc)
    seen = (now - timedelta(hours=5)).timestamp()
    quota = QuotaSnapshotRecord(
        provider="claude",
        account_key="default",
        window_key="seven_day",
        status="cooldown_rejected",
        observed_at_epoch=seen,
        resets_at_epoch=int((now + timedelta(days=2)).timestamp()),
    )

    async def windows() -> list[dict]:
        with patch("routers.usage._session_tokens", new=AsyncMock(return_value={})):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                return (await client.get("/api/usage")).json()["claude"]["quota_windows"]

    ledger.commit_batch(events=[_event("claude:before", ts_epoch=seen - 60)], quotas=[quota])
    assert [w["status"] for w in await windows()] == ["cooldown_rejected"]

    ledger.commit_batch(events=[_event("claude:after", ts_epoch=seen + 3600)], quotas=[])
    assert await windows() == []


# --- request reconciliation & subscription/API spend separation (136, 137) --------


@pytest.mark.asyncio
async def test_reconcile_provider_request_counts_against_anonymized_sample(client, tmp_path, monkeypatch):
    """Step 136: reconcile multi-provider request counts against an anonymized sample fixture."""
    from services.usage_adapters.antigravity import discover_antigravity_transcripts, parse_antigravity_transcript_batch
    from services.usage_adapters.claude import discover_claude_transcript_files
    from services.usage_adapters.codex import discover_codex_session_files
    from services.usage_adapters.gemini_cli import discover_gemini_cli_sessions, parse_gemini_cli_session

    fake_home = tmp_path / "anon_home"
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1. Claude: 2 streaming blocks for msg_c1 (counts as 1 request) + 1 subagent request msg_c_sub = 2 Claude requests
    cl_proj = fake_home / ".claude" / "projects" / "anon-repo"
    cl_sub = cl_proj / "sess-c1" / "subagents"
    cl_sub.mkdir(parents=True)
    (cl_proj / "sess-c1.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"timestamp": ts, "sessionId": "sess-c1", "credential": "login", "message": {"id": "msg_c1", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 100, "output_tokens": 0}}}),
                json.dumps({"timestamp": ts, "sessionId": "sess-c1", "credential": "login", "message": {"id": "msg_c1", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 100, "output_tokens": 40}}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (cl_sub / "agent-sub.jsonl").write_text(
        json.dumps({"timestamp": ts, "sessionId": "sess-c1", "credential": "login", "message": {"id": "msg_c_sub", "model": "claude-haiku-4-5", "usage": {"input_tokens": 50, "output_tokens": 20}}})
        + "\n",
        encoding="utf-8",
    )

    # 2. Codex: 1 real turn + 1 duplicate watermark ping -> 1 Codex request
    cx_dir = fake_home / ".codex" / "sessions"
    cx_dir.mkdir(parents=True)
    (cx_dir / "rollout-anon.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"timestamp": ts, "type": "session_meta", "payload": {"id": "sess-x1"}}),
                json.dumps({"timestamp": ts, "type": "turn_context", "payload": {"model": "gpt-5-codex"}}),
                json.dumps({"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": 300}, "last_token_usage": {"input_tokens": 200, "cached_input_tokens": 50, "output_tokens": 100, "total_tokens": 300}}}}),
                json.dumps({"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": 300}, "last_token_usage": {"input_tokens": 200, "cached_input_tokens": 50, "output_tokens": 100, "total_tokens": 300}}}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # 3. Gemini CLI (1 request) + Antigravity (1 DONE request, 1 CANCELED skipped) = 2 Gemini requests
    gem_chats = fake_home / ".gemini" / "tmp" / "projhash" / "chats"
    gem_chats.mkdir(parents=True)
    (gem_chats / "session-1.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"sessionId": "gem-1", "startTime": ts}),
                json.dumps({"id": "g-turn-1", "type": "gemini", "timestamp": ts, "model": "gemini-2.5-pro", "tokens": {"input": 200, "cached": 100, "tool": 0, "output": 50, "thoughts": 10, "total": 260}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    ag_logs = fake_home / ".gemini" / "antigravity" / "brain" / "uuid-anon" / ".system_generated" / "logs"
    ag_logs.mkdir(parents=True)
    (ag_logs / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts, "input_tokens": 80, "cache_read_tokens": 20, "output_tokens": 15}),
                json.dumps({"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "CANCELED", "created_at": ts, "input_tokens": 999, "cache_read_tokens": 0, "output_tokens": 10}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # 4. Audit log: 1 agent.spawned (0 model requests) + 1 overlapping chat.completion (reconciled) + 1 direct API request = +1 request
    audit = tmp_path / "audit.jsonl"
    audit.write_text(
        "\n".join(
            [
                json.dumps({"event": "agent.spawned", "name": "worker-1", "model": "claude-sonnet-4-6", "auth_mode": "subscription", "timestamp": ts}),
                json.dumps({"event": "chat.completion", "request_id": "msg_c1", "model": "claude-sonnet-4-6", "auth_mode": "subscription", "input_tokens": 100, "output_tokens": 40, "timestamp": ts}),
                json.dumps({"event": "chat.completion", "request_id": "api_direct_1", "model": "claude-sonnet-4-6", "auth_mode": "api_key", "input_tokens": 1000, "output_tokens": 200, "timestamp": ts}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "1")
    monkeypatch.setattr(costs_router.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(costs_router, "CLAUDE_CODE_TRANSCRIPTS_DIR", fake_home / ".claude" / "projects")
    monkeypatch.setattr(costs_router, "AUDIT_PATH", audit)
    monkeypatch.setattr(costs_router, "youros_home", lambda: fake_home / ".youros")
    monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)

    resp = await client.get("/api/costs?period=all&scope=all&refresh=true")
    assert resp.status_code == 200
    data = resp.json()

    # Exact reconciliation: 3 Claude (msg_c1, msg_c_sub, api_direct_1) + 1 Codex + 2 Gemini = 6 model requests, 1 agent run
    by_prov = {p["provider"]: p["requests"] for p in data["by_provider"]}
    assert by_prov == {"claude": 3, "codex": 1, "gemini": 2}
    assert data["model_request_count"] == 6
    assert data["agent_count"] == 1


@pytest.mark.asyncio
async def test_subscription_activity_stays_separate_from_direct_api_spending(client, tmp_path, monkeypatch):
    """Step 137: subscription activity contributes $0 to estimated_api_charges_usd and stays isolated in billing_breakdown."""
    from main import app

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    audit = tmp_path / "audit.jsonl"
    audit.write_text(
        "\n".join(
            [
                # Subscription activity: 1M output on Claude Sonnet 4.6 ($15 API equiv, $0 direct charge)
                json.dumps({"event": "chat.completion", "request_id": "sub_1", "model": "claude-sonnet-4-6", "auth_mode": "subscription", "input_tokens": 0, "output_tokens": 1_000_000, "timestamp": ts}),
                # Direct API spending: 1M output on GPT-4o ($10 direct API charge)
                json.dumps({"event": "chat.completion", "request_id": "api_1", "model": "gpt-4o", "auth_mode": "api_key", "input_tokens": 0, "output_tokens": 1_000_000, "timestamp": ts}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(costs_router, "AUDIT_PATH", audit)
    costs_data = (await client.get("/api/costs?period=all&scope=all")).json()

    assert costs_data["billing_breakdown"]["subscription_tokens"] == 1_000_000
    assert costs_data["billing_breakdown"]["subscription_requests"] == 1
    assert costs_data["billing_breakdown"]["metered_api_tokens"] == 1_000_000
    assert costs_data["billing_breakdown"]["metered_api_requests"] == 1

    # Direct API charge is strictly $10.00 (never inflated by subscription $15.00 equivalent)
    assert costs_data["cost_estimates"]["estimated_api_charges_usd"] == pytest.approx(10.0)
    assert costs_data["cost_estimates"]["subscription_api_equivalent_usd"] == pytest.approx(15.0)
    assert costs_data["billing_buckets"]["api_spend_usd"] == pytest.approx(10.0)

    by_prov = {p["provider"]: p for p in costs_data["by_provider"]}
    assert by_prov["claude"]["estimated_api_charges_usd"] == 0.0
    assert by_prov["claude"]["subscription_api_equivalent_usd"] == pytest.approx(15.0)
    assert by_prov["codex"]["estimated_api_charges_usd"] == pytest.approx(10.0)
    assert by_prov["codex"]["subscription_api_equivalent_usd"] == 0.0

    with patch("routers.usage._session_tokens", new=AsyncMock(return_value={})):
        usage_data = (await client.get("/api/usage")).json()
    assert usage_data["claude"]["billing_method"] == "subscription"
    assert usage_data["codex"]["billing_method"] == "metered_api"
