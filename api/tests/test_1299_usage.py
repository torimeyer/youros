"""Tests for /api/usage (→1299)."""
import json
import pytest
from unittest.mock import patch, AsyncMock
from httpx import AsyncClient, ASGITransport


MOCK_ALL_COSTS = {
    "by_model": [
        {"model": "claude-sonnet-4-6", "count": 30, "input_tokens": 100000, "output_tokens": 20000, "total_budget": 0.0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        {"model": "gemini-2.0-flash", "count": 5, "input_tokens": 10000, "output_tokens": 2000, "total_budget": 0.0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
    ],
    "by_date": [
        {"date": "2026-05-09", "count": 4, "input_tokens": 20000, "output_tokens": 4000, "total_budget": 0.0},
        {"date": "2026-05-10", "count": 7, "input_tokens": 30000, "output_tokens": 6000, "total_budget": 0.0},
        {"date": "2026-05-11", "count": 6, "input_tokens": 25000, "output_tokens": 5000, "total_budget": 0.0},
        {"date": "2026-05-12", "count": 8, "input_tokens": 15000, "output_tokens": 3000, "total_budget": 0.0},
        {"date": "2026-05-13", "count": 10, "input_tokens": 10000, "output_tokens": 2000, "total_budget": 0.0},
    ],
    "total_budget": 0.0,
    "total_input_tokens": 110000,
    "total_output_tokens": 22000,
    "event_count": 35,
    "agent_count": 10,
    "agents": [],
    "by_type": [],
}

MOCK_TODAY_COSTS = {
    "by_model": [
        {"model": "claude-sonnet-4-6", "count": 8, "input_tokens": 8000, "output_tokens": 1600, "total_budget": 0.0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        {"model": "gemini-2.0-flash", "count": 2, "input_tokens": 2000, "output_tokens": 400, "total_budget": 0.0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
    ],
    "by_date": [],
    "total_budget": 0.0,
    "total_input_tokens": 10000,
    "total_output_tokens": 2000,
    "event_count": 10,
    "agent_count": 3,
    "agents": [],
    "by_type": [],
}

MOCK_SESSION_TOKENS = {
    "api_calls": 8,
    "aggregate": {
        "prompt": 28,
        "cache_read": 267061,
        "cache_create": 126432,
        "output": 3467,
        "billed": 393521,
        "cost_usd": 0.0,
        "cache_hit_rate_pct": 67.9,
    },
}


@pytest.mark.asyncio
async def test_usage_response_shape():
    from main import app

    def fake_get_costs_cached(period, audit_path=None):
        return MOCK_ALL_COSTS if period == "all" else MOCK_TODAY_COSTS

    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value=MOCK_SESSION_TOKENS)),
        patch("routers.costs._get_costs_cached", side_effect=fake_get_costs_cached),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    assert resp.status_code == 200
    data = resp.json()

    # Top-level keys
    assert "claude" in data
    assert "gemini" in data

    c = data["claude"]
    assert c["auth_source"] == "subscription"
    assert isinstance(c["messages_today"], int)
    assert isinstance(c["tokens_today"], int)
    assert isinstance(c["total_messages"], int)
    assert len(c["recent_daily"]) == 7
    assert isinstance(c["quota_available"], bool)
    assert "quota_note" in c

    g = data["gemini"]
    assert g["auth_source"] == "gemini_cli"
    assert isinstance(g["messages_today"], int)
    assert isinstance(g["tokens_today"], int)
    assert len(g["recent_daily"]) == 7


@pytest.mark.asyncio
async def test_usage_claude_counts():
    from main import app

    def fake_get_costs_cached(period, audit_path=None):
        return MOCK_ALL_COSTS if period == "all" else MOCK_TODAY_COSTS

    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value=MOCK_SESSION_TOKENS)),
        patch("routers.costs._get_costs_cached", side_effect=fake_get_costs_cached),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    data = resp.json()
    # Claude today: 8 messages, 8000+1600 = 9600 tokens
    assert data["claude"]["messages_today"] == 8
    assert data["claude"]["tokens_today"] == 9600
    # Claude all-time: 30 messages
    assert data["claude"]["total_messages"] == 30


@pytest.mark.asyncio
async def test_usage_gemini_counts():
    from main import app

    def fake_get_costs_cached(period, audit_path=None):
        return MOCK_ALL_COSTS if period == "all" else MOCK_TODAY_COSTS

    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value=MOCK_SESSION_TOKENS)),
        patch("routers.costs._get_costs_cached", side_effect=fake_get_costs_cached),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    data = resp.json()
    # Gemini today: 2 messages, 2000+400 = 2400 tokens
    assert data["gemini"]["messages_today"] == 2
    assert data["gemini"]["tokens_today"] == 2400
    # Gemini all-time: 5 messages
    assert data["gemini"]["total_messages"] == 5


@pytest.mark.asyncio
async def test_usage_session_tokens_attached():
    from main import app

    def fake_get_costs_cached(period, audit_path=None):
        return MOCK_ALL_COSTS if period == "all" else MOCK_TODAY_COSTS

    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value=MOCK_SESSION_TOKENS)),
        patch("routers.costs._get_costs_cached", side_effect=fake_get_costs_cached),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    data = resp.json()
    assert data["claude"]["session_tokens"]["cache_hit_rate_pct"] == pytest.approx(67.9, rel=0.01)


@pytest.mark.asyncio
async def test_usage_empty_costs():
    from main import app

    empty = {
        "by_model": [],
        "by_date": [],
        "total_budget": 0.0,
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "event_count": 0,
        "agent_count": 0,
        "agents": [],
        "by_type": [],
    }

    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("routers.costs._get_costs_cached", return_value=empty),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    assert resp.status_code == 200
    data = resp.json()
    assert data["claude"]["messages_today"] == 0
    assert data["gemini"]["messages_today"] == 0
    assert len(data["claude"]["recent_daily"]) == 7


@pytest.mark.asyncio
async def test_usage_per_provider_recent_daily_and_cache_tokens():
    """Each provider's 7-day chart reflects only its own daily activity and tokens_today includes cache tokens."""
    from datetime import date, timedelta
    from main import app

    today_str = date.today().isoformat()
    yesterday_str = (date.today() - timedelta(days=1)).isoformat()

    mock_all = {
        "by_provider": [
            {
                "provider": "claude",
                "requests": 10,
                "total_input_tokens": 56_000,
                "output_tokens": 4_000,
                "total_tokens": 60_000,
                "billing_method": "subscription",
            },
            {
                "provider": "gemini",
                "requests": 3,
                "total_input_tokens": 8_000,
                "output_tokens": 2_000,
                "total_tokens": 10_000,
                "billing_method": "subscription",
            },
        ],
        "by_model": [
            {
                "model": "claude-opus-4-7",
                "provider": "claude",
                "count": 10,
                "input_tokens": 1_000,
                "cache_creation_input_tokens": 5_000,
                "cache_read_input_tokens": 50_000,
                "output_tokens": 4_000,
                "billing_kind": "plan",
            },
            {
                "model": "claude-sonnet-4-6",
                "provider": "claude",
                "count": 1,
                "input_tokens": 500,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "output_tokens": 100,
                "billing_kind": "estimate",
            },
            {
                "model": "antigravity-unreported",
                "provider": "gemini",
                "count": 3,
                "input_tokens": 8_000,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "output_tokens": 2_000,
                "billing_kind": "plan",
            },
        ],
        "by_date": [
            {
                "date": yesterday_str,
                "count": 3,
                "input_tokens": 8_000,
                "output_tokens": 2_000,
                "by_provider": {
                    "gemini": {"count": 3, "input_tokens": 8_000, "output_tokens": 2_000, "total_tokens": 10_000},
                },
            },
            {
                "date": today_str,
                "count": 10,
                "input_tokens": 1_000,
                "cache_creation_input_tokens": 5_000,
                "cache_read_input_tokens": 50_000,
                "output_tokens": 4_000,
                "by_provider": {
                    "claude": {"count": 10, "input_tokens": 56_000, "output_tokens": 4_000, "total_tokens": 60_000},
                },
            },
        ],
    }
    mock_today = {
        "by_provider": [
            {
                "provider": "claude",
                "requests": 10,
                "total_input_tokens": 56_000,
                "output_tokens": 4_000,
                "total_tokens": 60_000,
                "billing_method": "subscription",
            },
        ],
        "by_model": [
            {
                "model": "claude-opus-4-7",
                "provider": "claude",
                "count": 10,
                "input_tokens": 1_000,
                "cache_creation_input_tokens": 5_000,
                "cache_read_input_tokens": 50_000,
                "output_tokens": 4_000,
                "billing_kind": "plan",
            },
        ],
        "by_date": [],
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

    # Cache-read + cache-write + new input + output are all included in tokens_today
    assert data["claude"]["tokens_today"] == 60_000
    # Plan billing kind is preserved instead of flipping to "estimate" from a legacy row
    assert data["claude"]["billing_kind"] == "plan"

    claude_days = {d["date"]: d for d in data["claude"]["recent_daily"]}
    gemini_days = {d["date"]: d for d in data["gemini"]["recent_daily"]}
    codex_days = {d["date"]: d for d in data["codex"]["recent_daily"]}

    assert claude_days[today_str]["messages"] == 10
    assert claude_days[yesterday_str]["messages"] == 0
    assert gemini_days[yesterday_str]["messages"] == 3
    assert gemini_days[today_str]["messages"] == 0
    assert codex_days[today_str]["messages"] == 0
    assert codex_days[yesterday_str]["messages"] == 0


@pytest.mark.asyncio
async def test_usage_exposes_quota_windows_and_expired_status():
    """Account-scoped Codex quota snapshots mark expired reset windows without assuming 0% reset."""
    import time
    from main import app
    from services.usage_adapters.models import QuotaSnapshotRecord
    from services.usage_ledger import get_usage_ledger

    now_ts = time.time()
    ledger = get_usage_ledger()
    ledger.commit_batch(
        events=[],
        quotas=[
            QuotaSnapshotRecord(
                provider="codex",
                account_key="default",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 120,
                used_percent=34.0,
                resets_at_epoch=int(now_ts + 3600),
                plan_tier="pro",
                source_path="test_rollout.jsonl",
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="default",
                window_key="seven_day",
                status="ok",
                observed_at_epoch=now_ts - 86400 * 3,
                used_percent=91.0,
                resets_at_epoch=int(now_ts - 600),
                plan_tier="pro",
                source_path="test_rollout.jsonl",
            ),
        ],
    )

    empty = {"by_model": [], "by_date": []}
    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("routers.costs._get_costs_cached", return_value=empty),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    assert resp.status_code == 200
    data = resp.json()
    assert data["claude"]["manage_url"] == "https://claude.ai/settings/usage"
    assert data["codex"]["manage_url"] == "https://chatgpt.com/settings/usage"
    assert isinstance(data["allow_paid_fallback"], bool)

    windows = {w["window_key"]: w for w in data["codex"]["quota_windows"]}
    assert windows["five_hour"]["status"] == "ok"
    assert windows["five_hour"]["is_expired"] is False
    assert windows["five_hour"]["used_percent"] == 34.0

    assert windows["seven_day"]["status"] == "expired"
    assert windows["seven_day"]["is_expired"] is True
    assert windows["seven_day"]["used_percent"] == 91.0


@pytest.mark.asyncio
async def test_usage_quota_snapshots_do_not_leak_across_accounts():
    """Switching signed-in Codex accounts never displays the previous account's quota snapshot."""
    import time
    from main import app
    from services.usage_adapters.models import QuotaSnapshotRecord
    from services.usage_ledger import get_usage_ledger

    now_ts = time.time()
    ledger = get_usage_ledger()
    ledger.commit_batch(
        events=[],
        quotas=[
            QuotaSnapshotRecord(
                provider="codex",
                account_key="alice@example.com",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 30,
                used_percent=88.0,
                resets_at_epoch=int(now_ts + 3600),
                plan_tier="pro",
                source_path="alice.jsonl",
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="default",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 30,
                used_percent=77.0,
                resets_at_epoch=int(now_ts + 3600),
                plan_tier="plus",
                source_path="default.jsonl",
            ),
        ],
    )

    empty = {"by_model": [], "by_date": []}
    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("routers.costs._get_costs_cached", return_value=empty),
        patch(
            "services.chatgpt_sign_in.status",
            return_value={"state": "ready", "email": "bob@example.com", "waiting": False, "problem": ""},
        ),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage")

    assert resp.status_code == 200
    data = resp.json()
    assert data["codex"]["account_label"] == "bob@example.com"
    assert data["codex"]["quota_windows"] == []
    assert data["codex"]["quota_available"] is False


@pytest.mark.asyncio
async def test_codex_sync_leaves_unattributed_files_separate_from_signed_in_account(tmp_path, monkeypatch):
    """Step 270: historical Codex files without account_email are stored under 'unattributed', never stamped with active account."""
    import time
    from main import app
    from routers import costs as costs_router
    from services.usage_ledger import get_usage_ledger

    fake_home = tmp_path / "home"
    codex_dir = fake_home / ".codex" / "sessions"
    codex_dir.mkdir(parents=True)
    now_ts = int(time.time())
    (codex_dir / "historical-no-email.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"timestamp": "2026-12-25T10:00:00Z", "type": "session_meta", "payload": {"id": "hist-1"}}),
                json.dumps({"timestamp": "2026-12-25T10:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}}),
                json.dumps({
                    "timestamp": "2026-12-25T10:00:02Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": {"total_tokens": 500}, "last_token_usage": {"input_tokens": 400, "cached_input_tokens": 0, "output_tokens": 100, "total_tokens": 500}},
                        "rate_limits": {"plan_type": "plus", "primary": {"used_percent": 65.0, "resets_at": now_ts + 3600}},
                    },
                }),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "1")
    monkeypatch.setattr(costs_router.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(costs_router, "CLAUDE_CODE_TRANSCRIPTS_DIR", fake_home / ".claude" / "projects")
    monkeypatch.setattr(costs_router, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setattr(costs_router, "youros_home", lambda: fake_home / ".youros")
    monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)

    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("services.chatgpt_sign_in.status", return_value={"state": "ready", "email": "alice@example.com", "waiting": False, "problem": ""}),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage?refresh=true")

    assert resp.status_code == 200
    data = resp.json()
    # Unattributed snapshot stays under "unattributed", NOT stamped onto alice@example.com
    ledger = get_usage_ledger()
    assert "five_hour" in ledger.get_quota_snapshots("codex", account_key="unattributed")
    assert ledger.get_quota_snapshots("codex", account_key="alice@example.com") == {}
    assert data["codex"]["account_label"] == "alice@example.com"
    assert data["codex"]["quota_windows"] == []


@pytest.mark.asyncio
async def test_account_switching_with_expired_quota_snapshots():
    """Step 139: switching accounts accurately surfaces each account's active vs expired quota windows without cross-leak."""
    import time
    from main import app
    from services.usage_adapters.models import QuotaSnapshotRecord
    from services.usage_ledger import get_usage_ledger

    now_ts = time.time()
    ledger = get_usage_ledger()
    ledger.commit_batch(
        events=[],
        quotas=[
            QuotaSnapshotRecord(
                provider="codex",
                account_key="alice@example.com",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 60,
                used_percent=22.0,
                resets_at_epoch=int(now_ts + 3600),
                plan_tier="pro",
                source_path="alice.jsonl",
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="alice@example.com",
                window_key="seven_day",
                status="ok",
                observed_at_epoch=now_ts - 86400 * 2,
                used_percent=94.0,
                resets_at_epoch=int(now_ts - 600),
                plan_tier="pro",
                source_path="alice.jsonl",
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="bob@example.com",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 3600 * 6,
                used_percent=81.0,
                resets_at_epoch=int(now_ts - 300),
                plan_tier="plus",
                source_path="bob.jsonl",
            ),
        ],
    )

    empty = {"by_model": [], "by_date": []}

    async def fetch_for(email: str) -> dict:
        with (
            patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
            patch("routers.costs._get_costs_cached", return_value=empty),
            patch("services.chatgpt_sign_in.status", return_value={"state": "ready", "email": email, "waiting": False, "problem": ""}),
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                return (await client.get("/api/usage")).json()["codex"]

    alice = await fetch_for("alice@example.com")
    assert alice["plan_tier"] == "pro"
    assert alice["quota_available"] is True
    alice_wins = {w["window_key"]: w for w in alice["quota_windows"]}
    assert alice_wins["five_hour"]["status"] == "ok" and alice_wins["five_hour"]["is_expired"] is False
    assert alice_wins["seven_day"]["status"] == "expired" and alice_wins["seven_day"]["is_expired"] is True

    bob = await fetch_for("bob@example.com")
    assert bob["plan_tier"] == "plus"
    assert bob["quota_available"] is False
    assert len(bob["quota_windows"]) == 1
    assert bob["quota_windows"][0]["window_key"] == "five_hour"
    assert bob["quota_windows"][0]["status"] == "expired"
    assert bob["quota_windows"][0]["is_expired"] is True
    assert bob["quota_windows"][0]["used_percent"] == 81.0


@pytest.mark.asyncio
async def test_two_account_codex_rebuild_after_switching_accounts(tmp_path, monkeypatch):
    """Step 272: rebuilding a two-account fixture after switching accounts keeps each account's readings strictly isolated."""
    import time
    from main import app
    from routers import costs as costs_router

    fake_home = tmp_path / "home"
    codex_dir = fake_home / ".codex" / "sessions"
    codex_dir.mkdir(parents=True)
    now_ts = int(time.time())

    def _write_codex_file(fname: str, sid: str, email: str | None, pct: float, tier: str) -> None:
        meta_payload: dict = {"id": sid}
        if email is not None:
            meta_payload["account_email"] = email
        (codex_dir / fname).write_text(
            "\n".join(
                [
                    json.dumps({"timestamp": "2026-12-25T10:00:00Z", "type": "session_meta", "payload": meta_payload}),
                    json.dumps({"timestamp": "2026-12-25T10:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}}),
                    json.dumps({
                        "timestamp": "2026-12-25T10:00:02Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {"total_token_usage": {"total_tokens": 300}, "last_token_usage": {"input_tokens": 200, "cached_input_tokens": 0, "output_tokens": 100, "total_tokens": 300}},
                            "rate_limits": {"plan_type": tier, "primary": {"used_percent": pct, "resets_at": now_ts + 3600}},
                        },
                    }),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

    _write_codex_file("acct-alice.jsonl", "s-alice", "Alice@Example.com", 19.0, "pro")
    _write_codex_file("acct-bob.jsonl", "s-bob", "bob@example.com", 73.0, "plus")
    _write_codex_file("acct-legacy.jsonl", "s-legacy", None, 99.0, "plus")

    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "1")
    monkeypatch.setattr(costs_router.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(costs_router, "CLAUDE_CODE_TRANSCRIPTS_DIR", fake_home / ".claude" / "projects")
    monkeypatch.setattr(costs_router, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setattr(costs_router, "youros_home", lambda: fake_home / ".youros")

    async def rebuild_and_fetch(email: str) -> dict:
        monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)
        with (
            patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
            patch("services.chatgpt_sign_in.status", return_value={"state": "ready", "email": email, "waiting": False, "problem": ""}),
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                await client.post("/api/costs/clear-ledger")
                monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)
                return (await client.get("/api/usage?refresh=true")).json()["codex"]

    alice_res = await rebuild_and_fetch("alice@example.com")
    assert alice_res["plan_tier"] == "pro"
    assert [w["used_percent"] for w in alice_res["quota_windows"]] == [19.0]

    bob_res = await rebuild_and_fetch("bob@example.com")
    assert bob_res["plan_tier"] == "plus"
    assert [w["used_percent"] for w in bob_res["quota_windows"]] == [73.0]


@pytest.mark.asyncio
async def test_usage_model_limits_endpoint_and_usage_attachment():
    """GET /api/usage/model-limits is fast (no costs/session_tokens), normalizes Gemini aliases, isolates Codex accounts, and attaches to /api/usage."""
    import time
    from main import app
    from services import antigravity_provider, codex_models
    from services.usage_adapters.models import NormalizedUsageEvent, QuotaSnapshotRecord
    from services.usage_ledger import get_usage_ledger

    now_ts = time.time()
    ledger = get_usage_ledger()
    ledger.commit_batch(
        events=[
            NormalizedUsageEvent(
                event_id="claude:ml:1",
                provider="claude",
                runtime="claude_cli",
                origin="youros",
                event_kind="model_request",
                model="claude-sonnet-5-5",
                ts_iso="2026-12-28T12:00:00Z",
                ts_epoch=now_ts - 600.0,
                local_date="2026-12-28",
                billing_method="subscription",
                auth_evidence="test",
                total_tokens=4_000,
                source_path="live:claude_cli",
            ),
            NormalizedUsageEvent(
                event_id="codex:ml:1",
                provider="codex",
                runtime="codex_cli",
                origin="youros",
                event_kind="model_request",
                model="gpt-5-codex",
                ts_iso="2026-12-28T12:00:00Z",
                ts_epoch=now_ts - 300.0,
                local_date="2026-12-28",
                billing_method="subscription",
                auth_evidence="test",
                total_tokens=2_000,
                source_path="live:codex_app_server",
            ),
            NormalizedUsageEvent(
                event_id="gemini:alias:pro",
                provider="gemini",
                runtime="gemini_cli",
                origin="youros",
                event_kind="model_request",
                model="gemini-3.1-pro-preview",
                ts_iso="2026-12-28T12:00:00Z",
                ts_epoch=now_ts - 100.0,
                local_date="2026-12-28",
                billing_method="subscription",
                auth_evidence="test",
                total_tokens=1_500,
                source_path="audit.jsonl",
            ),
            NormalizedUsageEvent(
                event_id="gemini:alias:flash",
                provider="gemini",
                runtime="gemini_cli",
                origin="youros",
                event_kind="model_request",
                model="flash",
                ts_iso="2026-12-28T12:00:00Z",
                ts_epoch=now_ts - 200.0,
                local_date="2026-12-28",
                billing_method="subscription",
                auth_evidence="test",
                total_tokens=800,
                source_path="audit.jsonl",
            ),
            NormalizedUsageEvent(
                event_id="gemini:alias:lite",
                provider="gemini",
                runtime="gemini_cli",
                origin="youros",
                event_kind="model_request",
                model="flash-lite",
                ts_iso="2026-12-28T12:00:00Z",
                ts_epoch=now_ts - 400.0,
                local_date="2026-12-28",
                billing_method="subscription",
                auth_evidence="test",
                total_tokens=300,
                source_path="audit.jsonl",
            ),
            NormalizedUsageEvent(
                event_id="gemini:agy:unreported",
                provider="gemini",
                runtime="antigravity",
                origin="youros",
                event_kind="model_request",
                model="antigravity-unreported",
                ts_iso="2026-12-28T12:00:00Z",
                ts_epoch=now_ts - 500.0,
                local_date="2026-12-28",
                billing_method="subscription",
                auth_evidence="test",
                total_tokens=700,
                source_path="transcript.jsonl",
            ),
        ],
        quotas=[
            QuotaSnapshotRecord(
                provider="claude",
                account_key="default",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 30.0,
                used_percent=22.0,
                resets_at_epoch=int(now_ts + 3600),
                plan_tier="max",
                source_path="live:claude_cli",
            ),
            QuotaSnapshotRecord(
                provider="claude",
                account_key="default",
                window_key="seven_day",
                status="ok",
                observed_at_epoch=now_ts - 30.0,
                used_percent=45.0,
                resets_at_epoch=int(now_ts + 86400),
                plan_tier="max",
                source_path="live:claude_cli",
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="alice@example.com",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 30.0,
                used_percent=38.0,
                resets_at_epoch=int(now_ts + 3600),
                plan_tier="pro",
                source_path="live:codex_app_server",
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="alice@example.com",
                window_key="seven_day",
                status="ok",
                observed_at_epoch=now_ts - 30.0,
                used_percent=62.0,
                resets_at_epoch=int(now_ts + 86400),
                plan_tier="pro",
                source_path="live:codex_app_server",
            ),
        ],
    )

    def _forbid(*args, **kwargs):
        raise AssertionError("GET /api/usage/model-limits must not invoke costs or session_tokens")

    with (
        patch("routers.costs._get_costs_cached", side_effect=_forbid),
        patch("routers.usage._session_tokens", side_effect=_forbid),
        patch(
            "services.chatgpt_sign_in.status",
            return_value={"state": "ready", "email": "alice@example.com", "waiting": False, "problem": ""},
        ),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/usage/model-limits")

    assert resp.status_code == 200
    ml = resp.json()
    assert isinstance(ml["ledger_revision"], int)

    # Claude: recently used model first, provider_shared scope from live ok snapshots
    claude_models = ml["claude"]["model_limits"]
    assert claude_models[0]["model_id"] == "claude-sonnet-5-5"
    assert claude_models[0]["five_hour"]["requests"] == 1
    assert claude_models[0]["five_hour"]["tokens"] == 4_000
    assert claude_models[0]["five_hour"]["scope"] == "provider_shared"
    assert claude_models[0]["five_hour"]["status"] == "ok"
    assert claude_models[0]["five_hour"]["used_percent"] == 22.0
    assert claude_models[0]["seven_day"]["used_percent"] == 45.0

    # Codex: recently used model first, provider_shared scope for alice@example.com
    codex_models_list = ml["codex"]["model_limits"]
    assert codex_models_list[0]["model_id"] == "gpt-5-codex"
    assert codex_models_list[0]["five_hour"]["scope"] == "provider_shared"
    assert codex_models_list[0]["five_hour"]["used_percent"] == 38.0
    assert codex_models_list[0]["seven_day"]["used_percent"] == 62.0
    expected_codex_ids = {m["id"] for m in codex_models.list_codex_models()}
    returned_codex_ids = {m["model_id"] for m in codex_models_list}
    assert expected_codex_ids.issubset(returned_codex_ids)

    # Gemini: aliases normalized, newest first, antigravity-unreported labeled honestly, default model included
    gemini_models = ml["gemini"]["model_limits"]
    assert [m["model_id"] for m in gemini_models[:4]] == [
        "gemini-3.1-pro",
        "gemini-3.5-flash",
        "gemini-3.1-flash-lite",
        "antigravity-unreported",
    ]
    gem_by_id = {m["model_id"]: m for m in gemini_models}
    assert gem_by_id["gemini-3.1-pro"]["five_hour"]["tokens"] == 1_500
    assert gem_by_id["gemini-3.1-pro"]["five_hour"]["scope"] == "activity_only"
    assert gem_by_id["gemini-3.1-pro"]["five_hour"]["status"] == "unavailable"
    assert gem_by_id["gemini-3.1-pro"]["five_hour"]["used_percent"] is None
    assert gem_by_id["gemini-3.1-pro"]["five_hour"]["is_expired"] is False
    assert gem_by_id["antigravity-unreported"]["display_name"] == "Google plan (model not reported by runtime)"
    assert antigravity_provider.DEFAULT_MODEL in gem_by_id

    # Codex account isolation on /api/usage/model-limits
    with (
        patch("routers.costs._get_costs_cached", side_effect=_forbid),
        patch("routers.usage._session_tokens", side_effect=_forbid),
        patch(
            "services.chatgpt_sign_in.status",
            return_value={"state": "ready", "email": "bob@example.com", "waiting": False, "problem": ""},
        ),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            bob_ml = (await client.get("/api/usage/model-limits")).json()
    assert bob_ml["codex"]["quota_windows"] == []
    assert bob_ml["codex"]["model_limits"][0]["five_hour"]["scope"] == "activity_only"
    assert bob_ml["codex"]["model_limits"][0]["five_hour"]["used_percent"] is None

    # /api/usage attaches model_limits and marks claude.quota_available=True when ok snapshots exist
    empty = {"by_model": [], "by_date": []}
    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("routers.costs._get_costs_cached", return_value=empty),
        patch(
            "services.chatgpt_sign_in.status",
            return_value={"state": "ready", "email": "alice@example.com", "waiting": False, "problem": ""},
        ),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            usage_resp = (await client.get("/api/usage")).json()

    assert usage_resp["claude"]["quota_available"] is True
    assert len(usage_resp["claude"]["model_limits"]) >= 1
    assert len(usage_resp["codex"]["model_limits"]) >= 1
    assert len(usage_resp["gemini"]["model_limits"]) >= 1


def _fake_jwt(payload: dict) -> str:
    import base64

    header = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{header}.{body}.sig"


@pytest.mark.asyncio
async def test_codex_auth_json_attributes_rollout_quotas_on_usage_and_model_limits(tmp_path, monkeypatch):
    """Codex rollout logs without account_email are attributed via ~/.codex/auth.json and shown on /api/usage and /api/usage/model-limits without cross-account leakage."""
    import time
    from main import app
    from routers import costs as costs_router
    from services import codex_provider

    fake_home = tmp_path / "home"
    codex_dir = fake_home / ".codex"
    sessions_dir = codex_dir / "sessions" / "2026" / "12" / "31"
    sessions_dir.mkdir(parents=True)
    now_ts = int(time.time())

    # Codex app signed in as Alice
    id_token = _fake_jwt(
        {
            "email": "Alice@Example.com",
            "https://api.openai.com/auth": {
                "chatgpt_account_id": "acct-alice",
                "chatgpt_user_id": "user-alice",
            },
        }
    )
    (codex_dir / "auth.json").write_text(
        json.dumps({"auth_mode": "chatgpt", "tokens": {"id_token": id_token, "account_id": "acct-alice"}}),
        encoding="utf-8",
    )

    # Alice's modern Codex rollout (no account_email, matching creator_account_id)
    (sessions_dir / "rollout-alice.jsonl").write_text(
        "\n".join(
            [
                json.dumps({
                    "timestamp": "2026-12-31T10:00:00Z",
                    "type": "session_meta",
                    "payload": {
                        "id": "sess-alice",
                        "creator_account_id": "acct-alice",
                        "creator_user_id": "user-alice",
                    },
                }),
                json.dumps({"timestamp": "2026-12-31T10:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}}),
                json.dumps({
                    "timestamp": "2026-12-31T10:00:02Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {"total_tokens": 500},
                            "last_token_usage": {"input_tokens": 400, "cached_input_tokens": 0, "output_tokens": 100, "total_tokens": 500},
                        },
                        "rate_limits": {
                            "plan_type": "plus",
                            "primary": {"used_percent": 99.0, "resets_at": now_ts + 3600},
                            "secondary": {"used_percent": 15.0, "resets_at": now_ts + 86400 * 5},
                        },
                    },
                }),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Older rollout from a genuinely different account (acct-bob) with a newer timestamp must NOT overwrite Alice
    (sessions_dir / "rollout-other-account.jsonl").write_text(
        "\n".join(
            [
                json.dumps({
                    "timestamp": "2026-12-31T10:05:00Z",
                    "type": "session_meta",
                    "payload": {
                        "id": "sess-other",
                        "creator_account_id": "acct-bob",
                        "creator_user_id": "user-bob",
                    },
                }),
                json.dumps({"timestamp": "2026-12-31T10:05:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}}),
                json.dumps({
                    "timestamp": "2026-12-31T10:05:02Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {"total_tokens": 300},
                            "last_token_usage": {"input_tokens": 200, "cached_input_tokens": 0, "output_tokens": 100, "total_tokens": 300},
                        },
                        "rate_limits": {
                            "plan_type": "pro",
                            "primary": {"used_percent": 41.0, "resets_at": now_ts + 3600},
                        },
                    },
                }),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "1")
    monkeypatch.setattr(costs_router.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(codex_provider.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(costs_router, "CLAUDE_CODE_TRANSCRIPTS_DIR", fake_home / ".claude" / "projects")
    monkeypatch.setattr(costs_router, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setattr(costs_router, "youros_home", lambda: fake_home / ".youros")
    monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)

    # 1. yourOS signed in as Alice -> sees Alice's 99% / 15% on both /api/usage and /api/usage/model-limits
    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("services.chatgpt_sign_in.status", return_value={"state": "ready", "email": "alice@example.com", "waiting": False, "problem": ""}),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            usage_alice = (await client.get("/api/usage?refresh=true")).json()
            ml_alice = (await client.get("/api/usage/model-limits")).json()

    assert usage_alice["codex"]["quota_available"] is True
    assert usage_alice["codex"]["plan_tier"] == "plus"
    usage_wins = {w["window_key"]: w["used_percent"] for w in usage_alice["codex"]["quota_windows"]}
    assert usage_wins == {"five_hour": 99.0, "seven_day": 15.0}

    ml_wins = {w["window_key"]: w["used_percent"] for w in ml_alice["codex"]["quota_windows"]}
    assert ml_wins == {"five_hour": 99.0, "seven_day": 15.0}

    # 2. yourOS signed in as Bob -> never sees Alice's readings
    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("services.chatgpt_sign_in.status", return_value={"state": "ready", "email": "bob@example.com", "waiting": False, "problem": ""}),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            usage_bob = (await client.get("/api/usage")).json()
            ml_bob = (await client.get("/api/usage/model-limits")).json()

    assert usage_bob["codex"]["quota_windows"] == []
    assert usage_bob["codex"]["quota_available"] is False
    assert ml_bob["codex"]["quota_windows"] == []

    # 3. yourOS not signed into ChatGPT, local Codex CLI signed in as Alice -> still surfaces Alice's readings
    with (
        patch("routers.usage._session_tokens", new=AsyncMock(return_value={})),
        patch("services.codex_provider.find_program", return_value="/usr/local/bin/codex"),
        patch("services.chatgpt_sign_in.status", return_value={"state": "needs_sign_in", "email": "", "waiting": False, "problem": ""}),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            usage_cli = (await client.get("/api/usage")).json()
            ml_cli = (await client.get("/api/usage/model-limits")).json()

    assert usage_cli["codex"]["connection_state"] == "ready"
    assert usage_cli["codex"]["account_label"] == "alice@example.com"
    assert {w["window_key"]: w["used_percent"] for w in usage_cli["codex"]["quota_windows"]} == {
        "five_hour": 99.0,
        "seven_day": 15.0,
    }
    assert {w["window_key"]: w["used_percent"] for w in ml_cli["codex"]["quota_windows"]} == {
        "five_hour": 99.0,
        "seven_day": 15.0,
    }


def test_usage_ledger_backfills_existing_unattributed_codex_quotas_on_init(tmp_path):
    """Pre-existing unattributed Codex quota rows are re-attributed once on ledger init using their Codex dir auth.json without conflating different accounts."""
    import sqlite3
    import time
    from services.usage_adapters.models import QuotaSnapshotRecord
    from services.usage_ledger import UsageLedger

    now_ts = time.time()
    codex_dir = tmp_path / ".codex"
    sessions_dir = codex_dir / "sessions" / "2026" / "12" / "31"
    sessions_dir.mkdir(parents=True)

    id_token = _fake_jwt(
        {
            "email": "Alice@Example.com",
            "https://api.openai.com/auth": {
                "chatgpt_account_id": "acct-alice",
                "chatgpt_user_id": "user-alice",
            },
        }
    )
    (codex_dir / "auth.json").write_text(
        json.dumps({"tokens": {"id_token": id_token, "account_id": "acct-alice"}}),
        encoding="utf-8",
    )

    alice_file = sessions_dir / "rollout-alice.jsonl"
    alice_file.write_text(
        json.dumps({
            "timestamp": "2026-12-31T10:00:00Z",
            "type": "session_meta",
            "payload": {"id": "s-alice", "creator_account_id": "acct-alice", "creator_user_id": "user-alice"},
        }) + "\n",
        encoding="utf-8",
    )
    bob_file = sessions_dir / "rollout-bob.jsonl"
    bob_file.write_text(
        json.dumps({
            "timestamp": "2026-12-31T10:05:00Z",
            "type": "session_meta",
            "payload": {"id": "s-bob", "creator_account_id": "acct-bob", "creator_user_id": "user-bob"},
        }) + "\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "legacy_usage_ledger.db"
    seed_ledger = UsageLedger(db_path=db_path)
    seed_ledger.commit_batch(
        events=[],
        quotas=[
            QuotaSnapshotRecord(
                provider="codex",
                account_key="default",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 86400,
                used_percent=14.0,
                resets_at_epoch=int(now_ts - 3600),
                plan_tier="plus",
                source_path=str(alice_file),
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="unattributed",
                window_key="five_hour",
                status="ok",
                observed_at_epoch=now_ts - 60,
                used_percent=99.0,
                resets_at_epoch=int(now_ts + 3600),
                plan_tier="plus",
                source_path=str(alice_file),
            ),
            QuotaSnapshotRecord(
                provider="codex",
                account_key="unattributed",
                window_key="seven_day",
                status="ok",
                observed_at_epoch=now_ts - 60,
                used_percent=15.0,
                resets_at_epoch=int(now_ts + 86400 * 5),
                plan_tier="plus",
                source_path=str(alice_file),
            ),
            # Mismatched account under another window must NOT be stamped with Alice's email
            QuotaSnapshotRecord(
                provider="codex",
                account_key="unattributed",
                window_key="12h",
                status="ok",
                observed_at_epoch=now_ts - 30,
                used_percent=50.0,
                resets_at_epoch=int(now_ts + 7200),
                plan_tier="pro",
                source_path=str(bob_file),
            ),
        ],
    )

    # Simulate pre-fix DB by removing the one-time backfill flag
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM ledger_meta WHERE key = 'codex_auth_quota_backfill'")
        conn.commit()
    finally:
        conn.close()

    reopened = UsageLedger(db_path=db_path)
    alice_snaps = reopened.get_quota_snapshots("codex", account_key="alice@example.com")
    assert alice_snaps["five_hour"]["used_percent"] == pytest.approx(99.0)
    assert alice_snaps["seven_day"]["used_percent"] == pytest.approx(15.0)
    assert "12h" not in alice_snaps

    unattr_snaps = reopened.get_quota_snapshots("codex", account_key="unattributed")
    assert "five_hour" not in unattr_snaps
    assert "seven_day" not in unattr_snaps
    assert unattr_snaps["12h"]["used_percent"] == pytest.approx(50.0)


