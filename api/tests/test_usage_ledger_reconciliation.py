"""TDD reconciliation and transactional integrity tests for usage_ledger + Claude adapter (Phase 1a Steps 6 & 8)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from services.usage_adapters.claude import parse_claude_transcript_batch
from services.usage_adapters.models import NormalizedUsageEvent, QuotaSnapshotRecord
from services.usage_ledger import UsageLedger


def _make_claude_line(
    msg_id: str,
    *,
    model: str = "claude-sonnet-4-6",
    ts: str = "2026-12-25T14:00:00Z",
    cwd: str = "/Users/alex/workspace/youros",
    session_id: str = "sess-123",
    input_tokens: int | None = 10,
    output_tokens: int | None = 50,
    cache_read: int | None = 20_000,
    cache_create_1h: int = 1_000,
    cache_create_5m: int = 0,
    credential: str | None = "login",
) -> str:
    usage = None
    if input_tokens is not None or output_tokens is not None or cache_read is not None:
        usage = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": (cache_create_1h + cache_create_5m),
            "cache_creation": {
                "ephemeral_1h_input_tokens": cache_create_1h,
                "ephemeral_5m_input_tokens": cache_create_5m,
            },
        }
    row: dict = {
        "timestamp": ts,
        "cwd": cwd,
        "sessionId": session_id,
        "message": {
            "id": msg_id,
            "model": model,
            "usage": usage,
        },
    }
    if credential is not None:
        row["credential"] = credential
    return json.dumps(row)


def test_ledger_initializes_wal_mode_and_schema_migrations(tmp_path: Path):
    db_path = tmp_path / "usage_ledger.db"
    ledger = UsageLedger(db_path=db_path)
    ledger.ensure_initialized()

    with sqlite3.connect(db_path) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"
        mig = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        assert mig >= 1
    assert ledger.get_revision() == 0


def test_atomic_batch_rollback_on_failure_leaves_no_partial_events_or_checkpoint(tmp_path: Path):
    db_path = tmp_path / "usage_ledger.db"
    ledger = UsageLedger(db_path=db_path)
    ev = NormalizedUsageEvent(
        event_id="claude:msg_atomic_1",
        provider="claude",
        runtime="claude_cli",
        origin="external",
        event_kind="model_request",
        model="claude-sonnet-4-6",
        ts_iso="2026-12-25T14:00:00Z",
        ts_epoch=1798207200.0,
        local_date="2026-12-25",
        billing_method="subscription",
        auth_evidence="cli_oauth_login",
        new_input_tokens=10,
        cache_read_tokens=100,
        output_tokens=20,
        total_input_tokens=110,
        total_tokens=130,
        source_path="/tmp/fake.jsonl",
    )

    with pytest.raises(RuntimeError, match="simulated crash"):
        ledger.commit_batch(
            events=[ev],
            quotas=[],
            checkpoint=("file_a.jsonl", 101, 512, 999999, {"seen": 1}),
            _inject_error_before_commit=True,
        )

    assert ledger.get_revision() == 0
    assert ledger.get_checkpoint("file_a.jsonl") is None
    assert ledger.count_events() == 0


def test_claude_multi_block_zero_then_nonzero_and_forked_dedup_count_once(tmp_path: Path):
    proj_dir = tmp_path / "projects" / "-Users-alex-workspace-sample-app"
    sub_dir = proj_dir / "sess-parent" / "subagents"
    sub_dir.mkdir(parents=True)

    # Parent transcript: block 1 has (0,0,0), block 2 + block 3 repeat real usage for msg_01
    parent_file = proj_dir / "sess-parent.jsonl"
    parent_file.write_text(
        "\n".join(
            [
                _make_claude_line(
                    "msg_01",
                    cwd="/Users/alex/workspace/sample-app/.claude/worktrees/agent-1",
                    input_tokens=0,
                    output_tokens=0,
                    cache_read=0,
                    cache_create_1h=0,
                ),
                _make_claude_line(
                    "msg_01",
                    cwd="/Users/alex/workspace/sample-app/.claude/worktrees/agent-1",
                    input_tokens=15,
                    output_tokens=400,
                    cache_read=80_000,
                    cache_create_1h=2_000,
                ),
                _make_claude_line(
                    "msg_01",
                    cwd="/Users/alex/workspace/sample-app/.claude/worktrees/agent-1",
                    input_tokens=15,
                    output_tokens=400,
                    cache_read=80_000,
                    cache_create_1h=2_000,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Forked transcript repeats msg_01 and adds msg_02
    fork_file = proj_dir / "sess-fork.jsonl"
    fork_file.write_text(
        "\n".join(
            [
                _make_claude_line(
                    "msg_01",
                    cwd="/Users/alex/workspace/sample-app",
                    input_tokens=15,
                    output_tokens=400,
                    cache_read=80_000,
                    cache_create_1h=2_000,
                ),
                _make_claude_line(
                    "msg_02",
                    cwd="/Users/alex/workspace/sample-app",
                    input_tokens=5,
                    output_tokens=100,
                    cache_read=82_000,
                    cache_create_1h=0,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Subagent nested transcript adds msg_sub_01 (must be discovered 2 levels deep!)
    sub_file = sub_dir / "agent-abc.jsonl"
    sub_file.write_text(
        _make_claude_line(
            "msg_sub_01",
            cwd="/Users/alex/workspace/sample-app",
            input_tokens=20,
            output_tokens=300,
            cache_read=10_000,
            cache_create_1h=500,
        )
        + "\n",
        encoding="utf-8",
    )

    ledger = UsageLedger(db_path=tmp_path / "usage_ledger.db")
    ledger.ingest_claude_directory(tmp_path / "projects")

    # Re-ingesting must be 100% idempotent
    rev_after_first = ledger.get_revision()
    ledger.ingest_claude_directory(tmp_path / "projects")
    assert ledger.get_revision() == rev_after_first

    rows = ledger.query_events()
    assert len(rows) == 3  # msg_01, msg_02, msg_sub_01
    by_id = {r["event_id"]: r for r in rows}

    m1 = by_id["claude:msg_01"]
    assert m1["new_input_tokens"] == 15
    assert m1["cache_read_tokens"] == 80_000
    assert m1["cache_write_1h_tokens"] == 2_000
    assert m1["total_input_tokens"] == 82_015
    assert m1["output_tokens"] == 400
    assert m1["total_tokens"] == 82_415
    assert m1["billing_method"] == "subscription"
    # Worktree path must map cleanly back to parent repo sample-app
    assert m1["project_label"] == "sample-app"


def test_partial_trailing_jsonl_line_waits_for_newline_and_survives_restart(tmp_path: Path):
    f = tmp_path / "stream.jsonl"
    complete_line = _make_claude_line("msg_a", input_tokens=10, output_tokens=20, cache_read=100, cache_create_1h=0)
    partial_half = _make_claude_line("msg_b", input_tokens=30, output_tokens=40, cache_read=200, cache_create_1h=0)[:65]
    f.write_text(complete_line + "\n" + partial_half, encoding="utf-8")

    db_path = tmp_path / "usage_ledger.db"
    ledger1 = UsageLedger(db_path=db_path)
    ledger1.ingest_claude_file(f)
    assert ledger1.count_events() == 1

    # Complete the second line and instantiate a brand-new UsageLedger (engine restart)
    full_second = _make_claude_line("msg_b", input_tokens=30, output_tokens=40, cache_read=200, cache_create_1h=0)
    f.write_text(complete_line + "\n" + full_second + "\n", encoding="utf-8")

    ledger2 = UsageLedger(db_path=db_path)
    ledger2.ingest_claude_file(f)
    assert ledger2.count_events() == 2


def test_claude_quotalimits_rejected_records_account_scoped_cooldown_and_no_raw_prompts_stored(tmp_path: Path):
    f = tmp_path / "quota.jsonl"
    secret_prompt = "SUPER_SECRET_PROMPT_CONTENT_DO_NOT_STORE_99182"
    quota_row = {
        "timestamp": "2026-12-25T15:00:00Z",
        "cwd": "/Users/alex/workspace/youros",
        "content": secret_prompt,
        "quotaLimits": {
            "status": "rejected",
            "rateLimitType": "five_hour",
            "resetsAt": 1798437600,
        },
    }
    f.write_text(json.dumps(quota_row) + "\n", encoding="utf-8")

    db_path = tmp_path / "usage_ledger.db"
    ledger = UsageLedger(db_path=db_path)
    ledger.ingest_claude_file(f, account_key="acct-main")

    quotas = ledger.get_quota_snapshots("claude", account_key="acct-main")
    assert "five_hour" in quotas
    assert quotas["five_hour"]["status"] == "cooldown_rejected"
    assert quotas["five_hour"]["resets_at_epoch"] == 1798437600
    # Different account must NOT see acct-main's quota snapshot
    assert ledger.get_quota_snapshots("claude", account_key="acct-other") == {}

    # Raw database bytes must never contain conversation content
    raw_db_bytes = db_path.read_bytes()
    assert secret_prompt.encode("utf-8") not in raw_db_bytes

    # Clear ledger removes imported events/quotas without deleting source transcript
    ledger.clear_imported_data()
    assert ledger.count_events() == 0
    assert f.exists()


def test_get_rolling_model_usage_windows_and_visibility(tmp_path: Path):
    db_path = tmp_path / "rolling.db"
    ledger = UsageLedger(db_path=db_path)
    now_epoch = 1_800_000_000.0

    def _ev(
        eid: str,
        *,
        provider: str,
        runtime: str,
        origin: str,
        model: str,
        ts_epoch: float,
        total_tokens: int,
        event_kind: str = "model_request",
        source_path: str = "/tmp/src.jsonl",
    ) -> NormalizedUsageEvent:
        return NormalizedUsageEvent(
            event_id=eid,
            provider=provider,
            runtime=runtime,
            origin=origin,
            event_kind=event_kind,
            model=model,
            ts_iso="2026-12-28T12:00:00Z",
            ts_epoch=ts_epoch,
            local_date="2026-12-28",
            billing_method="subscription",
            auth_evidence="test",
            total_tokens=total_tokens,
            source_path=source_path,
        )

    ledger.commit_batch(
        events=[
            # youros live Codex inside 5h
            _ev(
                "codex_live:1",
                provider="codex",
                runtime="codex_cli",
                origin="youros",
                model="gpt-5-codex",
                ts_epoch=now_epoch - 600.0,
                total_tokens=1_200,
                source_path="live:codex_app_server",
            ),
            # youros audit Codex inside 7d but outside 5h
            _ev(
                "audit:codex:2",
                provider="codex",
                runtime="codex_cli",
                origin="youros",
                model="gpt-5-codex",
                ts_epoch=now_epoch - 36_000.0,
                total_tokens=3_000,
                source_path="/tmp/audit.jsonl",
            ),
            # external Claude inside 5h
            _ev(
                "claude:ext:1",
                provider="claude",
                runtime="claude_cli",
                origin="external",
                model="claude-sonnet-5-5",
                ts_epoch=now_epoch - 1_000.0,
                total_tokens=5_000,
                source_path="/Users/alex/.claude/projects/p/s.jsonl",
            ),
            # external Gemini inside 5h
            _ev(
                "antigravity:ext:1",
                provider="gemini",
                runtime="antigravity",
                origin="external",
                model="gemini-4-neon-high",
                ts_epoch=now_epoch - 2_000.0,
                total_tokens=2_500,
                source_path="/Users/alex/.gemini/antigravity-cli/brain/u/.system_generated/logs/transcript.jsonl",
            ),
            # agent_spawn inside 5h -> must be ignored
            _ev(
                "spawn:1",
                provider="claude",
                runtime="claude_cli",
                origin="youros",
                model="claude-sonnet-5-5",
                ts_epoch=now_epoch - 300.0,
                total_tokens=9_999,
                event_kind="agent_spawn",
                source_path="/tmp/audit.jsonl",
            ),
            # older than 7d -> must be ignored
            _ev(
                "old:1",
                provider="codex",
                runtime="codex_cli",
                origin="youros",
                model="gpt-5-codex",
                ts_epoch=now_epoch - 700_000.0,
                total_tokens=8_000,
                source_path="/tmp/audit.jsonl",
            ),
        ],
        quotas=[],
    )

    # external_enabled=False keeps all origin='youros' rows (both live:* and audit.jsonl)
    youros_only = ledger.get_rolling_model_usage(now_epoch, external_enabled=False)
    assert set(youros_only.keys()) == {("codex", "gpt-5-codex")}
    codex_stats = youros_only[("codex", "gpt-5-codex")]
    assert codex_stats["five_hour_requests"] == 1
    assert codex_stats["five_hour_tokens"] == 1_200
    assert codex_stats["seven_day_requests"] == 2
    assert codex_stats["seven_day_tokens"] == 4_200
    assert codex_stats["last_used_epoch"] == now_epoch - 600.0

    # external_enabled=True respects local_sources provider toggles
    filtered = ledger.get_rolling_model_usage(
        now_epoch,
        local_sources={"claude_history": False, "codex_history": True, "gemini_history": True},
        external_enabled=True,
    )
    assert ("claude", "claude-sonnet-5-5") not in filtered
    assert ("codex", "gpt-5-codex") in filtered
    assert ("gemini", "gemini-4-neon-high") in filtered
    assert filtered[("gemini", "gemini-4-neon-high")]["five_hour_tokens"] == 2_500

    # query_events supports origin_filter="youros"
    youros_rows = ledger.query_events(origin_filter="youros")
    assert all(r["origin"] == "youros" for r in youros_rows)
    assert any(r["source_path"] == "live:codex_app_server" for r in youros_rows)


def test_antigravity_model_backfill_clears_checkpoints_once_and_updates_model(tmp_path: Path):
    db_path = tmp_path / "backfill.db"
    ledger = UsageLedger(db_path=db_path)
    ledger.ensure_initialized()

    agy_cli_src = "/Users/alex/.gemini/antigravity-cli/brain/u1/.system_generated/logs/transcript.jsonl"
    agy_desk_src = "/Users/alex/.gemini/antigravity/brain/u2/.system_generated/logs/transcript.jsonl"
    claude_src = "/Users/alex/.claude/projects/p/s.jsonl"

    ev_unreported = NormalizedUsageEvent(
        event_id="antigravity:u1:step:1",
        provider="gemini",
        runtime="antigravity",
        origin="external",
        event_kind="model_request",
        model="antigravity-unreported",
        ts_iso="2026-12-28T12:00:00Z",
        ts_epoch=1_800_000_000.0,
        local_date="2026-12-28",
        billing_method="subscription",
        auth_evidence="antigravity_local_runtime",
        total_tokens=100,
        source_path=agy_cli_src,
    )
    ledger.commit_batch(events=[ev_unreported], quotas=[], checkpoint=(agy_cli_src, 1, 100, 1000, {}))
    ledger.commit_batch(events=[], quotas=[], checkpoint=(agy_desk_src, 2, 200, 1000, {}))
    ledger.commit_batch(events=[], quotas=[], checkpoint=(claude_src, 3, 300, 1000, {}))

    # Simulate an existing DB that has not run antigravity_model_backfill yet
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM ledger_meta WHERE key = 'antigravity_model_backfill'")
        conn.commit()

    ledger2 = UsageLedger(db_path=db_path)
    ledger2.ensure_initialized()
    assert ledger2.get_checkpoint(agy_cli_src) is None
    assert ledger2.get_checkpoint(agy_desk_src) is None
    assert ledger2.get_checkpoint(claude_src) is not None

    # Idempotency: adding a new checkpoint and re-initializing must NOT clear it again
    ev_real_model = NormalizedUsageEvent(
        event_id="antigravity:u1:step:1",
        provider="gemini",
        runtime="antigravity",
        origin="external",
        event_kind="model_request",
        model="gemini-4-neon-high",
        ts_iso="2026-12-28T12:00:00Z",
        ts_epoch=1_800_000_000.0,
        local_date="2026-12-28",
        billing_method="subscription",
        auth_evidence="antigravity_local_runtime",
        total_tokens=100,
        source_path=agy_cli_src,
    )
    ledger2.commit_batch(events=[ev_real_model], quotas=[], checkpoint=(agy_cli_src, 1, 100, 1000, {}))
    rows = ledger2.query_events(provider="gemini")
    assert len(rows) == 1
    assert rows[0]["model"] == "gemini-4-neon-high"

    ledger3 = UsageLedger(db_path=db_path)
    ledger3.ensure_initialized()
    assert ledger3.get_checkpoint(agy_cli_src) is not None

