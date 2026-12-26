"""Tests for honest 4-bucket usage and billing separation.

Covers:
- Flat-rate subscription/plan runs across Claude, Google/Antigravity, and ChatGPT/Codex
  classify as "plan" and contribute $0.00 to real API spend.
- Real metered API runs classify as "api".
- Token-priced runs without direct billing data classify as "estimate".
- Runs with missing tokens or unknown pricing classify as "unavailable".
- /api/usage exposes "codex" alongside "claude" and "gemini" with explicit billing_kind.
"""
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient


def test_classify_billing_bucket_plan_prefixes_all_three_providers():
    from routers.costs import classify_billing_bucket

    plan_models = [
        "claude-code-subscription",
        "antigravity",
        "antigravity-pro",
        "gemini-cli-subscription",
        "google-plan",
        "codex-subscription",
        "chatgpt-plan",
        "codex-cli",
    ]
    for model in plan_models:
        assert classify_billing_bucket(model, has_tokens=True) == "plan", (
            f"Expected {model!r} to classify as 'plan'"
        )


def test_classify_billing_bucket_auth_modes_and_sources():
    from routers.costs import classify_billing_bucket

    # Plan auth modes override model family pricing
    assert classify_billing_bucket("claude-sonnet-4-6", auth_mode="subscription", has_tokens=True) == "plan"
    assert classify_billing_bucket("claude-sonnet-4-6", source="claude-code-cli", has_tokens=True) == "plan"
    assert classify_billing_bucket("gemini-2.5-pro", auth_mode="google-plan", has_tokens=True) == "plan"
    assert classify_billing_bucket("gpt-5-codex", auth_mode="chatgpt-plan", has_tokens=True) == "plan"

    # Real metered API key runs or provider-reported charges
    assert classify_billing_bucket("claude-sonnet-4-6", auth_mode="api_key", has_tokens=True) == "api"
    assert classify_billing_bucket("gpt-5-codex", auth_mode="api_key", has_tokens=True) == "api"
    assert classify_billing_bucket("gpt-5-codex", actual_cost_usd=0.42, has_tokens=True) == "api"

    # Estimated from token pricing when no auth_mode or provider charge is attached
    assert classify_billing_bucket("claude-sonnet-4-6", has_tokens=True) == "estimate"
    assert classify_billing_bucket("gpt-5-codex", has_tokens=True) == "estimate"
    assert classify_billing_bucket("o3-mini", has_tokens=True) == "estimate"

    # Unavailable when neither tokens nor known pricing exist
    assert classify_billing_bucket("claude-sonnet-4-6", has_tokens=False) == "unavailable"
    assert classify_billing_bucket("mystery-local-model", has_tokens=True) == "unavailable"
    assert classify_billing_bucket("", has_tokens=False) == "unavailable"


def test_aggregate_plan_runs_never_add_to_real_api_spend():
    from routers.costs import _aggregate

    events = [
        {
            "event": "chat.completion",
            "name": "claude-chat",
            "model": "claude-code-subscription",
            "budget": 0,
            "input_tokens": 200_000,
            "output_tokens": 50_000,
            "timestamp": "2026-06-01T10:00:00Z",
        },
        {
            "event": "chat.completion",
            "name": "google-chat",
            "model": "antigravity",
            "budget": 0,
            "input_tokens": 100_000,
            "output_tokens": 25_000,
            "timestamp": "2026-06-01T10:10:00Z",
        },
        {
            "event": "chat.completion",
            "name": "gemini-cli-chat",
            "model": "gemini-cli-subscription",
            "budget": 0,
            "input_tokens": 50_000,
            "output_tokens": 10_000,
            "timestamp": "2026-06-01T10:20:00Z",
        },
        {
            "event": "chat.completion",
            "name": "google-plan-chat",
            "model": "google-plan",
            "budget": 0,
            "input_tokens": 40_000,
            "output_tokens": 10_000,
            "timestamp": "2026-06-01T10:30:00Z",
        },
        {
            "event": "chat.completion",
            "name": "codex-sub-chat",
            "model": "codex-subscription",
            "budget": 0,
            "input_tokens": 150_000,
            "output_tokens": 30_000,
            "timestamp": "2026-06-01T10:40:00Z",
        },
        {
            "event": "chat.completion",
            "name": "chatgpt-plan-chat",
            "model": "chatgpt-plan",
            "budget": 0,
            "input_tokens": 80_000,
            "output_tokens": 20_000,
            "timestamp": "2026-06-01T10:50:00Z",
        },
        {
            "event": "chat.completion",
            "name": "codex-cli-chat",
            "model": "codex-cli",
            "budget": 0,
            "input_tokens": 60_000,
            "output_tokens": 15_000,
            "timestamp": "2026-06-01T11:00:00Z",
        },
    ]

    result = _aggregate(events)

    assert result["total_cost_usd"] == 0.0
    buckets = result["billing_buckets"]
    assert buckets["api_spend_usd"] == 0.0
    assert buckets["estimated_api_equivalent_usd"] == 0.0
    assert buckets["plan_runs"] == 7
    assert buckets["plan_tokens"] == 840_000
    assert buckets["unavailable_runs"] == 0
    for row in result["by_model"]:
        assert row["billing_kind"] == "plan"
    for item in result["agents"]:
        assert item["billing_kind"] == "plan"


def test_aggregate_separates_all_four_buckets_cleanly():
    from routers.costs import _aggregate

    events = [
        # 1. Plan run: $0.00 real spend, tokens go to plan_tokens
        {
            "event": "chat.completion",
            "name": "plan-run",
            "model": "codex-subscription",
            "budget": 0,
            "input_tokens": 100_000,
            "output_tokens": 20_000,
            "timestamp": "2026-06-01T09:00:00Z",
        },
        # 2. Metered API key run with explicit provider cost: goes to api_spend_usd
        {
            "event": "chat.completion",
            "name": "api-run",
            "model": "gpt-5-codex",
            "auth_mode": "api_key",
            "cost_usd": 1.75,
            "budget": 0,
            "input_tokens": 50_000,
            "output_tokens": 10_000,
            "timestamp": "2026-06-01T09:10:00Z",
        },
        # 3. Token-estimated run (no auth_mode, known pricing: 1M output on Sonnet = $15.00)
        {
            "event": "chat.completion",
            "name": "estimated-run",
            "model": "claude-sonnet-4-6",
            "budget": 0,
            "input_tokens": 0,
            "output_tokens": 1_000_000,
            "timestamp": "2026-06-01T09:20:00Z",
        },
        # 4. Unavailable run (unknown model and no cost)
        {
            "event": "agent.spawned",
            "name": "unknown-run",
            "model": "custom-local-model",
            "budget": "0",
            "input_tokens": 0,
            "output_tokens": 0,
            "timestamp": "2026-06-01T09:30:00Z",
        },
    ]

    result = _aggregate(events)
    buckets = result["billing_buckets"]

    assert buckets["plan_tokens"] == 120_000
    assert buckets["plan_runs"] == 1
    assert buckets["api_spend_usd"] == 1.75
    assert buckets["api_runs"] == 1
    assert buckets["estimated_api_equivalent_usd"] == 15.0
    assert buckets["estimated_runs"] == 1
    assert buckets["unavailable_runs"] == 1
    # total_cost_usd keeps real API + estimated runs, never plan runs
    assert result["total_cost_usd"] == 16.75

    by_model = {m["model"]: m for m in result["by_model"]}
    assert by_model["codex-subscription"]["billing_kind"] == "plan"
    assert by_model["gpt-5-codex"]["billing_kind"] == "api"
    assert by_model["claude-sonnet-4-6"]["billing_kind"] == "estimate"
    assert by_model["custom-local-model"]["billing_kind"] == "unavailable"


@pytest.mark.asyncio
async def test_costs_endpoint_exposes_billing_buckets(client):
    events = [
        {
            "event": "chat.completion",
            "name": "plan-chat",
            "model": "antigravity",
            "budget": 0,
            "input_tokens": 12_000,
            "output_tokens": 3_000,
            "timestamp": "2026-06-01T10:00:00Z",
        },
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        audit_path = Path(tmpdir) / "audit.jsonl"
        audit_path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
        with patch("routers.costs.AUDIT_PATH", audit_path):
            resp = await client.get("/api/costs")

    assert resp.status_code == 200
    data = resp.json()
    assert data["total_cost_usd"] == 0.0
    assert data["billing_buckets"]["plan_tokens"] == 15_000
    assert data["billing_buckets"]["api_spend_usd"] == 0.0


@pytest.mark.asyncio
async def test_usage_endpoint_includes_codex_and_billing_kinds():
    from main import app

    mock_all = {
        "by_model": [
            {
                "model": "claude-code-subscription",
                "count": 12,
                "input_tokens": 40_000,
                "output_tokens": 10_000,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
            {
                "model": "antigravity",
                "count": 4,
                "input_tokens": 8_000,
                "output_tokens": 2_000,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
            {
                "model": "gpt-5-codex",
                "count": 6,
                "input_tokens": 15_000,
                "output_tokens": 5_000,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
            {
                "model": "o3-mini",
                "count": 2,
                "input_tokens": 3_000,
                "output_tokens": 1_000,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
        ],
        "by_date": [],
        "total_budget": 0.0,
        "total_input_tokens": 66_000,
        "total_output_tokens": 18_000,
        "event_count": 24,
        "agent_count": 0,
        "agents": [],
        "by_type": [],
    }
    mock_today = {
        "by_model": [
            {
                "model": "claude-code-subscription",
                "count": 3,
                "input_tokens": 5_000,
                "output_tokens": 1_000,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
            {
                "model": "antigravity",
                "count": 1,
                "input_tokens": 2_000,
                "output_tokens": 500,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
            {
                "model": "gpt-5-codex",
                "count": 2,
                "input_tokens": 4_000,
                "output_tokens": 1_000,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
            {
                "model": "o4-mini",
                "count": 1,
                "input_tokens": 1_000,
                "output_tokens": 500,
                "total_budget": 0.0,
                "billing_kind": "plan",
            },
        ],
        "by_date": [],
        "total_budget": 0.0,
        "total_input_tokens": 12_000,
        "total_output_tokens": 3_000,
        "event_count": 7,
        "agent_count": 0,
        "agents": [],
        "by_type": [],
    }

    def fake_get_costs_cached(period, audit_path=None):
        return mock_all if period == "all" else mock_today

    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("routers.costs._get_costs_cached", side_effect=fake_get_costs_cached),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    assert resp.status_code == 200
    data = resp.json()

    assert "claude" in data
    assert "gemini" in data
    assert "codex" in data

    assert data["claude"]["billing_kind"] == "plan"
    assert data["gemini"]["billing_kind"] == "plan"
    assert data["gemini"]["messages_today"] == 1
    assert data["gemini"]["tokens_today"] == 2_500

    codex = data["codex"]
    assert codex["billing_kind"] == "plan"
    assert codex["messages_today"] == 3
    assert codex["tokens_today"] == 6_500
    assert codex["total_messages"] == 8
    from datetime import date, timedelta
    today = date.today()
    assert [row["date"] for row in codex["recent_daily"]] == [
        (today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)
    ]
    assert isinstance(codex["quota_available"], bool)
    assert "quota_note" in codex
