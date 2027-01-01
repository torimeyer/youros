"""Unit tests for Codex, Antigravity, Gemini CLI usage adapters and project attribution."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from services.usage_adapters.antigravity import (
    discover_antigravity_transcripts,
    parse_antigravity_transcript_batch,
)
from services.usage_adapters.codex import (
    parse_codex_session_batch,
    read_archived_codex_sqlite_events,
)
from services.usage_adapters.gemini_cli import discover_gemini_cli_sessions, parse_gemini_cli_session
from services.usage_adapters.projects import normalize_repo_cwd, resolve_project_from_cwd
from services.usage_ledger import UsageLedger
from services.usage_pricing import PRICING_VERSION, calculate_token_cost_usd


# ---------------------------------------------------------------------------
# Codex CLI session JSONL + archived SQLite tests
# ---------------------------------------------------------------------------


def _codex_session_meta(session_id: str = "codex-sess-01", cwd: str = "/Users/alex/workspace/youros") -> str:
    return json.dumps(
        {
            "timestamp": "2026-12-25T16:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "cwd": cwd,
            },
        }
    )


def _codex_turn_context(
    model: str = "gpt-5-codex",
    cwd: str = "/Users/alex/workspace/youros",
    turn_id: str = "turn-1",
) -> str:
    return json.dumps(
        {
            "timestamp": "2026-12-25T16:00:01Z",
            "type": "turn_context",
            "payload": {
                "turn_id": turn_id,
                "model": model,
                "cwd": cwd,
            },
        }
    )


def _codex_token_count(
    *,
    ts: str = "2026-12-25T16:00:05Z",
    total_usage: dict | None = None,
    last_usage: dict | None = None,
    rate_limits: dict | None = None,
) -> str:
    info = None
    if total_usage is not None or last_usage is not None:
        info = {
            "total_token_usage": total_usage or {},
            "last_token_usage": last_usage or {},
        }
    return json.dumps(
        {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": info,
                "rate_limits": rate_limits,
            },
        }
    )


def test_codex_subset_cached_input_tokens_and_pricing(tmp_path: Path):
    log_path = tmp_path / "rollout-1.jsonl"
    registered = {"/Users/alex/workspace/youros": ("proj-torios", "yourOS")}
    log_path.write_text(
        "\n".join(
            [
                _codex_session_meta(
                    session_id="sess-codex-subset",
                    cwd="/Users/alex/workspace/youros/.codex/worktrees/agent-42",
                ),
                _codex_turn_context(
                    model="gpt-5-codex",
                    cwd="/Users/alex/workspace/youros/.codex/worktrees/agent-42",
                ),
                _codex_token_count(
                    total_usage={
                        "input_tokens": 16460,
                        "cached_input_tokens": 11136,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 115,
                        "reasoning_output_tokens": 0,
                        "total_tokens": 16575,
                    },
                    last_usage={
                        "input_tokens": 16460,
                        "cached_input_tokens": 11136,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 115,
                        "reasoning_output_tokens": 0,
                        "total_tokens": 16575,
                    },
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    batch = parse_codex_session_batch(
        log_path,
        known_youros_sessions={"sess-codex-subset"},
        registered_projects=registered,
    )
    assert len(batch.events) == 1
    ev = batch.events[0]
    assert ev.event_id == "codex:sess-codex-subset:turn:1:16575"
    assert ev.provider == "codex"
    assert ev.runtime == "codex_cli"
    assert ev.origin == "youros"
    assert ev.billing_method == "subscription"
    assert ev.auth_evidence == "codex_session_log"
    assert ev.breakdown_available is True
    # input_tokens (16460) ALREADY includes cached_input_tokens (11136) -> 5324 uncached new input
    assert ev.new_input_tokens == 5324
    assert ev.cache_read_tokens == 11136
    assert ev.cache_write_5m_tokens == 0
    assert ev.total_input_tokens == 16460
    assert ev.output_tokens == 115
    assert ev.reasoning_tokens == 0
    assert ev.total_tokens == 16575
    assert ev.project_id == "proj-torios"
    assert ev.project_label == "yourOS"

    expected_cost = calculate_token_cost_usd(
        "gpt-5-codex",
        new_input_tokens=5324,
        cache_read_tokens=11136,
        output_tokens=115,
    )
    assert expected_cost is not None
    assert ev.estimated_cost_usd == pytest.approx(expected_cost)
    assert ev.pricing_status == "priced"
    assert ev.pricing_version == PRICING_VERSION


def test_codex_duplicate_watermark_skipped_and_counter_reset_handled(tmp_path: Path):
    log_path = tmp_path / "rollout-watermark.jsonl"
    log_path.write_text(
        "\n".join(
            [
                _codex_session_meta(session_id="sess-wm"),
                _codex_turn_context(model="gpt-5-codex"),
                # Turn 1: cumulative total 16575
                _codex_token_count(
                    ts="2026-12-25T16:01:00Z",
                    total_usage={"total_tokens": 16575},
                    last_usage={
                        "input_tokens": 16460,
                        "cached_input_tokens": 11136,
                        "output_tokens": 115,
                        "total_tokens": 16575,
                    },
                ),
                # Duplicate status ping with identical cumulative total 16575 -> must be skipped
                _codex_token_count(
                    ts="2026-12-25T16:01:02Z",
                    total_usage={"total_tokens": 16575},
                    last_usage={
                        "input_tokens": 16460,
                        "cached_input_tokens": 11136,
                        "output_tokens": 115,
                        "total_tokens": 16575,
                    },
                ),
                # Session restart counter reset: total drops from 16575 down to 4200 -> emit fresh turn
                _codex_token_count(
                    ts="2026-12-25T16:05:00Z",
                    total_usage={"total_tokens": 4200},
                    last_usage={
                        "input_tokens": 4000,
                        "cached_input_tokens": 1000,
                        "output_tokens": 200,
                        "total_tokens": 4200,
                    },
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    batch = parse_codex_session_batch(log_path)
    assert len(batch.events) == 2
    assert batch.events[0].event_id == "codex:sess-wm:turn:1:16575"
    assert batch.events[0].new_input_tokens == 5324
    assert batch.events[1].event_id == "codex:sess-wm:turn:2:4200"
    assert batch.events[1].new_input_tokens == 3000
    assert batch.events[1].cache_read_tokens == 1000
    assert batch.events[1].output_tokens == 200
    assert batch.events[1].total_tokens == 4200
    assert batch.state["watermark_total_tokens"] == 4200
    assert batch.state["turn_seq"] == 2


def test_codex_total_only_record_leaves_split_columns_none(tmp_path: Path):
    log_path = tmp_path / "rollout-total-only.jsonl"
    log_path.write_text(
        "\n".join(
            [
                _codex_session_meta(session_id="sess-total-only"),
                _codex_turn_context(model="gpt-5-codex"),
                _codex_token_count(
                    total_usage={
                        "input_tokens": 0,
                        "cached_input_tokens": 0,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 0,
                        "reasoning_output_tokens": 0,
                        "total_tokens": 367396,
                    },
                    last_usage={
                        "input_tokens": 0,
                        "cached_input_tokens": 0,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 0,
                        "reasoning_output_tokens": 0,
                        "total_tokens": 367396,
                    },
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    batch = parse_codex_session_batch(log_path)
    assert len(batch.events) == 1
    ev = batch.events[0]
    assert ev.breakdown_available is False
    assert ev.new_input_tokens is None
    assert ev.cache_read_tokens is None
    assert ev.cache_write_5m_tokens is None
    assert ev.cache_write_1h_tokens is None
    assert ev.output_tokens is None
    assert ev.reasoning_tokens is None
    assert ev.total_input_tokens is None
    assert ev.total_tokens == 367396
    assert ev.estimated_cost_usd is None
    assert ev.pricing_status == "unpriced"


def test_codex_partial_trailing_line_and_rate_limits_snapshot(tmp_path: Path):
    log_path = tmp_path / "rollout-stream.jsonl"
    line_meta = _codex_session_meta(session_id="sess-stream")
    line_ctx = _codex_turn_context(model="gpt-5-codex")
    line_quota_and_turn1 = _codex_token_count(
        ts="2026-12-25T17:00:00Z",
        total_usage={"total_tokens": 1500},
        last_usage={
            "input_tokens": 1400,
            "cached_input_tokens": 400,
            "output_tokens": 100,
            "total_tokens": 1500,
        },
        rate_limits={
            "plan_type": "pro",
            "primary": {"used_percent": 18.5, "resets_at": 1798230000},
            "secondary": {"used_percent": 42.0, "resets_at": 1798800000},
        },
    )
    line_turn2 = _codex_token_count(
        ts="2026-12-25T17:02:00Z",
        total_usage={"total_tokens": 3500},
        last_usage={
            "input_tokens": 1800,
            "cached_input_tokens": 800,
            "output_tokens": 200,
            "total_tokens": 2000,
        },
    )

    prefix = "\n".join([line_meta, line_ctx, line_quota_and_turn1]) + "\n"
    partial_turn2 = line_turn2[:55]
    log_path.write_text(prefix + partial_turn2, encoding="utf-8")

    b1 = parse_codex_session_batch(log_path, account_key="codex-acct-1")
    assert len(b1.events) == 1
    assert b1.next_offset == len(prefix.encode("utf-8"))
    assert len(b1.quotas) == 2
    by_win = {q.window_key: q for q in b1.quotas}
    assert by_win["five_hour"].provider == "codex"
    assert by_win["five_hour"].account_key == "codex-acct-1"
    assert by_win["five_hour"].status == "ok"
    assert by_win["five_hour"].used_percent == pytest.approx(18.5)
    assert by_win["five_hour"].resets_at_epoch == 1798230000
    assert by_win["five_hour"].plan_tier == "pro"
    assert by_win["seven_day"].used_percent == pytest.approx(42.0)
    assert by_win["seven_day"].resets_at_epoch == 1798800000

    # Now finish writing the trailing line and resume from b1.next_offset + b1.state
    log_path.write_text(prefix + line_turn2 + "\n", encoding="utf-8")
    b2 = parse_codex_session_batch(
        log_path,
        offset=b1.next_offset,
        state=b1.state,
        account_key="codex-acct-1",
    )
    assert len(b2.events) == 1
    ev2 = b2.events[0]
    assert ev2.event_id == "codex:sess-stream:turn:2:3500"
    assert ev2.model == "gpt-5-codex"
    assert ev2.new_input_tokens == 1000
    assert ev2.cache_read_tokens == 800
    assert ev2.output_tokens == 200
    assert ev2.total_tokens == 2000


def test_codex_rate_limits_classify_by_window_minutes(tmp_path: Path):
    log_path = tmp_path / "rollout-window-mins.jsonl"
    log_path.write_text(
        "\n".join(
            [
                _codex_session_meta(session_id="sess-win-mins"),
                _codex_turn_context(model="gpt-5-codex"),
                # Single weekly-only primary window (window_minutes = 10080, secondary = null)
                _codex_token_count(
                    ts="2026-12-25T17:00:00Z",
                    rate_limits={
                        "plan_type": "pro",
                        "primary": {
                            "used_percent": 55.0,
                            "resets_at": 1798800000,
                            "window_minutes": 10080,
                        },
                        "secondary": None,
                    },
                ),
                # Swapped primary (weekly) + secondary (5h) with explicit window_minutes
                _codex_token_count(
                    ts="2026-12-25T17:05:00Z",
                    rate_limits={
                        "plan_type": "pro",
                        "primary": {
                            "used_percent": 60.0,
                            "resets_at": 1798800000,
                            "window_minutes": 10080,
                        },
                        "secondary": {
                            "used_percent": 15.0,
                            "resets_at": 1798230000,
                            "window_minutes": 300,
                        },
                    },
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    batch = parse_codex_session_batch(log_path, account_key="codex-win-test")
    assert len(batch.quotas) == 3
    assert batch.quotas[0].window_key == "seven_day"
    assert batch.quotas[0].used_percent == pytest.approx(55.0)
    assert batch.quotas[1].window_key == "seven_day"
    assert batch.quotas[1].used_percent == pytest.approx(60.0)
    assert batch.quotas[2].window_key == "five_hour"
    assert batch.quotas[2].used_percent == pytest.approx(15.0)


def test_codex_archived_sqlite_skips_existing_rollouts_and_handles_missing_columns(tmp_path: Path):
    live_rollout = tmp_path / "live-rollout.jsonl"
    live_rollout.write_text("{}\n", encoding="utf-8")
    known_rollout_str = str(tmp_path / "already-indexed-rollout.jsonl")
    missing_rollout_str = str(tmp_path / "deleted-archived-rollout.jsonl")

    db_path = tmp_path / "state_5.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                title TEXT,
                cwd TEXT,
                model TEXT,
                tokens_used INTEGER,
                created_at INTEGER,
                updated_at INTEGER,
                rollout_path TEXT
            )
            """
        )
        conn.executemany(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                # 1. Rollout file exists on disk -> skip
                ("t-live", "Live", "/Users/alex/workspace/youros", "gpt-5-codex", 12000, 1798200000, 1798200100, str(live_rollout)),
                # 2. Rollout path in existing_rollout_paths -> skip
                ("t-listed", "Listed", "/Users/alex/workspace/youros", "gpt-5-codex", 15000, 1798200000, 1798200100, known_rollout_str),
                # 3. Zero tokens -> skip
                ("t-zero", "Zero", "/Users/alex/workspace/youros", "gpt-5-codex", 0, 1798200000, 1798200100, missing_rollout_str),
                # 4. Archived thread whose JSONL rollout no longer exists -> emit total-only
                ("t-archived", "Archived", "/Users/alex/workspace/youros", "gpt-5-codex", 48200, 1798200000, 1798200500, missing_rollout_str),
            ],
        )

    events = read_archived_codex_sqlite_events(
        db_path,
        existing_rollout_paths={known_rollout_str},
        known_youros_sessions={"t-archived"},
        registered_projects={"/Users/alex/workspace/youros": ("proj-torios", "yourOS")},
    )
    assert len(events) == 1
    ev = events[0]
    assert ev.event_id == "codex_sqlite:t-archived"
    assert ev.provider == "codex"
    assert ev.runtime == "codex_cli"
    assert ev.origin == "youros"
    assert ev.breakdown_available is False
    assert ev.new_input_tokens is None
    assert ev.output_tokens is None
    assert ev.total_input_tokens is None
    assert ev.total_tokens == 48200
    assert ev.pricing_status == "unpriced"
    assert ev.estimated_cost_usd is None
    assert ev.project_id == "proj-torios"

    # Legacy SQLite schema without rollout_path column and another DB without threads table
    legacy_db = tmp_path / "state_legacy.sqlite"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, tokens_used INTEGER, created_at INTEGER)")
        conn.execute("INSERT INTO threads VALUES ('t-legacy', 9100, 1798200000)")
    legacy_events = read_archived_codex_sqlite_events(legacy_db)
    assert len(legacy_events) == 1
    assert legacy_events[0].event_id == "codex_sqlite:t-legacy"
    assert legacy_events[0].total_tokens == 9100

    unrelated_db = tmp_path / "goals_1.sqlite"
    with sqlite3.connect(unrelated_db) as conn:
        conn.execute("CREATE TABLE goals (id TEXT PRIMARY KEY)")
    assert read_archived_codex_sqlite_events(unrelated_db) == []


# ---------------------------------------------------------------------------
# Antigravity transcript JSONL tests
# ---------------------------------------------------------------------------


def test_antigravity_planner_response_additive_cache_and_unpriced_gemini_routing(tmp_path: Path):
    conv_uuid = "555be2e6-20a8-413d-80bf-0a7352c24b6a"
    logs_dir = tmp_path / ".gemini" / "antigravity" / "brain" / conv_uuid / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    transcript = logs_dir / "transcript.jsonl"
    transcript_full = logs_dir / "transcript_full.jsonl"

    rows = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-25T18:00:00Z",
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-25T18:00:04Z",
            "input_tokens": 3945,
            "cache_read_tokens": 21322,
            "output_tokens": 610,
            "tool_calls": [{"name": "read_file"}, {"name": "edit_file"}],
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "CANCELED",
            "created_at": "2026-12-25T18:00:09Z",
            "input_tokens": 5000,
            "cache_read_tokens": 10000,
            "output_tokens": 100,
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-25T18:00:12Z",
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "output_tokens": 0,
        },
    ]
    payload = "\n".join(json.dumps(r) for r in rows) + "\n"
    transcript.write_text(payload, encoding="utf-8")
    transcript_full.write_text(payload, encoding="utf-8")

    # Never ingest transcript_full.jsonl
    full_batch = parse_antigravity_transcript_batch(transcript_full)
    assert full_batch.events == []

    batch = parse_antigravity_transcript_batch(
        transcript,
        cwd="/Users/alex/workspace/sample-app/.claude/worktrees/ui-fix",
        registered_projects={"/Users/alex/workspace/sample-app": ("proj-pepper", "sample-app")},
    )
    assert len(batch.events) == 1
    ev = batch.events[0]
    assert ev.event_id == f"antigravity:{conv_uuid}:step:1"
    assert ev.provider == "gemini"
    assert ev.runtime == "antigravity"
    assert ev.billing_method == "subscription"
    assert ev.auth_evidence == "antigravity_local_runtime"
    assert ev.model == "antigravity-unreported"
    assert ev.pricing_status == "unpriced"
    assert ev.estimated_cost_usd is None
    # Additive token math: 3945 uncached + 21322 cache_read = 25267 total_input; + 610 output = 25877 total
    assert ev.new_input_tokens == 3945
    assert ev.cache_read_tokens == 21322
    assert ev.total_input_tokens == 25267
    assert ev.output_tokens == 610
    assert ev.total_tokens == 25877
    assert ev.tool_calls == 2
    assert ev.project_id == "proj-pepper"
    assert ev.project_label == "sample-app"

    # Discovery helper finds both antigravity and antigravity-cli compact transcripts (and ignores transcript_full.jsonl)
    cli_logs = tmp_path / ".gemini" / "antigravity-cli" / "brain" / "cli-uuid-99" / ".system_generated" / "logs"
    cli_logs.mkdir(parents=True)
    (cli_logs / "transcript.jsonl").write_text(payload, encoding="utf-8")

    discovered = discover_antigravity_transcripts(home_dir=tmp_path)
    discovered_uuids = {u for _, u, _ in discovered}
    assert discovered_uuids == {conv_uuid, "cli-uuid-99"}
    assert all(p.name == "transcript.jsonl" for p, _, _ in discovered)


def test_antigravity_extracts_real_model_when_present_and_falls_back_when_absent(tmp_path: Path):
    conv_uuid = "999be2e6-20a8-413d-80bf-0a7352c24b6b"
    logs_dir = tmp_path / ".gemini" / "antigravity-cli" / "brain" / conv_uuid / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    transcript = logs_dir / "transcript.jsonl"

    rows = [
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "model": "gemini-4-neon-high",
            "created_at": "2026-12-28T18:00:04Z",
            "input_tokens": 1000,
            "cache_read_tokens": 500,
            "output_tokens": 200,
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "model": "   ",
            "created_at": "2026-12-28T18:01:04Z",
            "input_tokens": 400,
            "cache_read_tokens": 0,
            "output_tokens": 50,
        },
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    batch = parse_antigravity_transcript_batch(transcript)
    assert len(batch.events) == 2
    assert batch.events[0].model == "gemini-4-neon-high"
    assert batch.events[1].model == "antigravity-unreported"


# ---------------------------------------------------------------------------
# Gemini CLI session JSONL & JSON tests
# ---------------------------------------------------------------------------


def test_gemini_cli_jsonl_subset_cached_separate_thoughts_tool_input_and_dedup(tmp_path: Path):
    proj_tmp = tmp_path / ".gemini" / "tmp" / "hash123"
    chats_dir = proj_tmp / "chats"
    chats_dir.mkdir(parents=True)
    (proj_tmp / ".project_root").write_text(
        "/Users/alex/workspace/youros/.claude/worktrees/release-v551\n",
        encoding="utf-8",
    )
    sess_file = chats_dir / "session-2026-12-25T18-00-gem123.jsonl"

    lines = [
        {
            "sessionId": "gem-sess-123",
            "projectHash": "hash123",
            "startTime": "2026-12-25T18:00:00Z",
            "kind": "main",
        },
        {
            "id": "user-1",
            "type": "user",
            "timestamp": "2026-12-25T18:00:01Z",
        },
        # Streaming block 1 for gem-msg-1 with partial output
        {
            "id": "gem-msg-1",
            "type": "gemini",
            "timestamp": "2026-12-25T18:00:05Z",
            "model": "gemini-2.5-pro",
            "tokens": {
                "input": 18105,
                "output": 10,
                "cached": 14672,
                "thoughts": 5,
                "tool": 300,
                "total": 18420,
            },
        },
        # Final update for same message id gem-msg-1 -> must deduplicate/reconcile to 1 event
        {
            "id": "gem-msg-1",
            "type": "gemini",
            "timestamp": "2026-12-25T18:00:06Z",
            "model": "gemini-2.5-pro",
            "tokens": {
                "input": 18105,
                "output": 35,
                "cached": 14672,
                "thoughts": 25,
                "tool": 300,
                "total": 18465,
            },
        },
    ]
    sess_file.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    batch = parse_gemini_cli_session(
        sess_file,
        registered_projects={"/Users/alex/workspace/youros": ("proj-torios", "yourOS")},
    )
    assert len(batch.events) == 1
    ev = batch.events[0]
    assert ev.event_id == "gemini_cli:gem-sess-123:gem-msg-1"
    assert ev.provider == "gemini"
    assert ev.runtime == "gemini_cli"
    assert ev.billing_method == "subscription"
    assert ev.auth_evidence == "gemini_cli_local_session"
    assert ev.model == "gemini-2.5-pro"
    # input (18105) ALREADY includes cached (14672) -> new_input = 3433
    assert ev.new_input_tokens == 3433
    assert ev.cache_read_tokens == 14672
    # tool (300) is prompt-side tool_input_tokens, NEVER added to output_tokens!
    assert ev.tool_input_tokens == 300
    assert ev.total_input_tokens == 18405
    assert ev.output_tokens == 35
    # thoughts (25) stored in reasoning_tokens
    assert ev.reasoning_tokens == 25
    assert ev.total_tokens == 18465
    assert ev.project_id == "proj-torios"
    assert ev.project_label == "yourOS"

    expected_cost = calculate_token_cost_usd(
        "gemini-2.5-pro",
        new_input_tokens=3433 + 300,
        cache_read_tokens=14672,
        output_tokens=35,
        reasoning_tokens=25,
    )
    assert expected_cost is not None
    assert ev.estimated_cost_usd == pytest.approx(expected_cost)
    assert ev.pricing_status == "priced"

    # Appending an identical duplicate of gem-msg-1 on a subsequent incremental pass emits 0 duplicate events
    with open(sess_file, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(lines[-1]) + "\n")
    batch2 = parse_gemini_cli_session(sess_file, offset=batch.next_offset, state=batch.state)
    assert batch2.events == []


def test_gemini_cli_full_json_session_format(tmp_path: Path):
    json_file = tmp_path / "session-2026-12-25-full.json"
    doc = {
        "sessionId": "gem-json-77",
        "messages": [
            {"id": "u1", "type": "user", "timestamp": "2026-12-25T19:00:00Z"},
            {
                "id": "g1",
                "type": "gemini",
                "timestamp": "2026-12-25T19:00:03Z",
                "model": "gemini-2.5-flash",
                "tokens": {
                    "input": 5000,
                    "cached": 4000,
                    "tool": 50,
                    "output": 120,
                    "thoughts": 40,
                    "total": 5210,
                },
            },
            # Duplicate message id inside full JSON messages array
            {
                "id": "g1",
                "type": "gemini",
                "timestamp": "2026-12-25T19:00:03Z",
                "model": "gemini-2.5-flash",
                "tokens": {
                    "input": 5000,
                    "cached": 4000,
                    "tool": 50,
                    "output": 120,
                    "thoughts": 40,
                    "total": 5210,
                },
            },
        ],
    }
    json_file.write_text(json.dumps(doc), encoding="utf-8")

    batch = parse_gemini_cli_session(json_file, known_youros_sessions={"gem-json-77"})
    assert len(batch.events) == 1
    ev = batch.events[0]
    assert ev.event_id == "gemini_cli:gem-json-77:g1"
    assert ev.origin == "youros"
    assert ev.new_input_tokens == 1000
    assert ev.cache_read_tokens == 4000
    assert ev.tool_input_tokens == 50
    assert ev.total_input_tokens == 5050
    assert ev.output_tokens == 120
    assert ev.reasoning_tokens == 40
    assert ev.total_tokens == 5210


# ---------------------------------------------------------------------------
# Project attribution & worktree / temp-dir normalization tests
# ---------------------------------------------------------------------------


def test_projects_worktree_stripping_and_unattributed_temp_preservation():
    registered = {
        "/Users/alex/workspace/youros": ("proj-torios", "yourOS"),
        "/Users/alex/workspace/sample-app": ("proj-pepper", "Sample App"),
    }

    assert (
        normalize_repo_cwd("/Users/alex/workspace/youros/.claude/worktrees/agent-abc123/api")
        == "/Users/alex/workspace/youros"
    )
    assert (
        normalize_repo_cwd("/Users/alex/workspace/sample-app/.codex/worktrees/fix-hud")
        == "/Users/alex/workspace/sample-app"
    )

    pid, label, canon = resolve_project_from_cwd(
        "/Users/alex/workspace/youros/.claude/worktrees/agent-abc123/api/services",
        registered,
    )
    assert (pid, label, canon) == ("proj-torios", "yourOS", "/Users/alex/workspace/youros")

    # Temporary directories and missing cwds must remain explicitly Unattributed
    for temp_or_empty in (
        None,
        "",
        "   ",
        "/",
        "/tmp/pytest-of-alex/pytest-99/test_run",
        "/private/tmp/scratch-repo",
        "/var/folders/zz/abc123/T/temp-work",
        "/private/var/folders/zz/abc123/T/temp-work",
    ):
        assert resolve_project_from_cwd(temp_or_empty, registered) == (
            "unattributed",
            "Unattributed",
            None,
        )


def test_antigravity_and_gemini_cli_partial_trailing_lines_and_fallbacks(tmp_path: Path):
    # Antigravity: source="MODEL" without step_index falls back to deterministic line counter,
    # and incomplete trailing JSONL fragment waits for newline.
    ag_dir = tmp_path / ".gemini" / "antigravity" / "brain" / "uuid-partial" / ".system_generated" / "logs"
    ag_dir.mkdir(parents=True)
    ag_path = ag_dir / "transcript.jsonl"
    ag_line1 = json.dumps(
        {
            "source": "MODEL",
            "status": "DONE",
            "created_at": "2026-12-25T20:00:00Z",
            "input_tokens": 1000,
            "cache_read_tokens": 500,
            "output_tokens": 50,
        }
    )
    ag_line2 = json.dumps(
        {
            "step_index": 9,
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-25T20:01:00Z",
            "input_tokens": 200,
            "cache_read_tokens": 300,
            "output_tokens": 40,
        }
    )
    ag_path.write_text(ag_line1 + "\n" + ag_line2[:30], encoding="utf-8")

    b1 = parse_antigravity_transcript_batch(ag_path)
    assert len(b1.events) == 1
    assert b1.events[0].event_id == "antigravity:uuid-partial:step:line_1"
    assert b1.events[0].project_id == "unattributed"
    assert b1.events[0].project_label == "Unattributed"

    ag_path.write_text(ag_line1 + "\n" + ag_line2 + "\n", encoding="utf-8")
    b2 = parse_antigravity_transcript_batch(ag_path, offset=b1.next_offset, state=b1.state)
    assert len(b2.events) == 1
    assert b2.events[0].event_id == "antigravity:uuid-partial:step:9"
    assert b2.events[0].total_tokens == 540

    # Gemini CLI: $set.messages extraction + partial trailing line + session discovery dedup
    chats_dir = tmp_path / ".gemini" / "tmp" / "h9" / "chats"
    chats_dir.mkdir(parents=True)
    gc_jsonl = chats_dir / "session-2026-12-25-patch.jsonl"
    gc_json_dup = chats_dir / "session-2026-12-25-patch.json"
    gc_json_only = chats_dir / "session-2026-12-25-legacy.json"
    gc_json_dup.write_text("{}", encoding="utf-8")
    gc_json_only.write_text("{}", encoding="utf-8")

    gc_header = json.dumps({"sessionId": "gem-patch-1", "startTime": "2026-12-25T20:10:00Z"})
    gc_set_line = json.dumps(
        {
            "$set": {
                "messages": [
                    {
                        "id": "m-patch-1",
                        "type": "gemini",
                        "timestamp": "2026-12-25T20:10:05Z",
                        "model": "gemini-2.5-flash",
                        "tokens": {"input": 1200, "cached": 200, "tool": 100, "output": 80, "thoughts": 20, "total": 1400},
                    }
                ]
            }
        }
    )
    gc_jsonl.write_text(gc_header + "\n" + gc_set_line[:40], encoding="utf-8")
    gb1 = parse_gemini_cli_session(gc_jsonl)
    assert gb1.events == []

    gc_jsonl.write_text(gc_header + "\n" + gc_set_line + "\n", encoding="utf-8")
    gb2 = parse_gemini_cli_session(gc_jsonl, offset=gb1.next_offset, state=gb1.state)
    assert len(gb2.events) == 1
    assert gb2.events[0].event_id == "gemini_cli:gem-patch-1:m-patch-1"
    assert gb2.events[0].new_input_tokens == 1000
    assert gb2.events[0].tool_input_tokens == 100
    assert gb2.events[0].total_input_tokens == 1300
    assert gb2.events[0].output_tokens == 80
    assert gb2.events[0].reasoning_tokens == 20
    assert gb2.events[0].total_tokens == 1400

    discovered_gc = discover_gemini_cli_sessions(home_dir=tmp_path)
    assert discovered_gc == [gc_json_only, gc_jsonl]


def test_adapters_persist_cleanly_into_sqlite_usage_ledger(tmp_path: Path):
    ledger = UsageLedger(db_path=tmp_path / "usage_ledger.db")

    codex_file = tmp_path / "codex.jsonl"
    codex_file.write_text(
        "\n".join(
            [
                _codex_session_meta(session_id="s-db"),
                _codex_turn_context(model="gpt-5-codex"),
                _codex_token_count(
                    total_usage={"total_tokens": 9000},
                    last_usage={"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0, "total_tokens": 9000},
                    rate_limits={"plan_type": "plus", "primary": {"used_percent": 12.0, "resets_at": 1798300000}},
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert ledger.ingest_checkpointed_file(
        codex_file,
        lambda p, off, st: parse_codex_session_batch(p, off, st, account_key="acct-codex"),
    )

    rows = ledger.query_events(provider="codex")
    assert len(rows) == 1
    assert rows[0]["breakdown_available"] == 0
    assert rows[0]["new_input_tokens"] is None
    assert rows[0]["total_tokens"] == 9000

    quotas = ledger.get_quota_snapshots("codex", account_key="acct-codex")
    assert quotas["five_hour"]["used_percent"] == pytest.approx(12.0)
    assert quotas["five_hour"]["plan_tier"] == "plus"


def _make_unsigned_jwt(payload: dict) -> str:
    import base64

    header = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{header}.{body}.sig"


def test_read_codex_auth_identity_extracts_email_and_ids_safely(tmp_path: Path, caplog):
    import logging
    from services.usage_adapters.codex import read_codex_auth_email, read_codex_auth_identity

    # 1. Missing auth file -> None
    assert read_codex_auth_identity(tmp_path / "missing") is None
    assert read_codex_auth_email(auth_path=tmp_path / "missing.json") is None

    # 2. Malformed JSON / non-dict / broken JWT -> None without raising
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    assert read_codex_auth_identity(auth_path=bad_json) is None

    list_json = tmp_path / "list.json"
    list_json.write_text('["nope"]', encoding="utf-8")
    assert read_codex_auth_identity(auth_path=list_json) is None

    bad_jwt = tmp_path / "bad_jwt.json"
    bad_jwt.write_text(json.dumps({"tokens": {"id_token": "not-a-jwt"}}), encoding="utf-8")
    assert read_codex_auth_identity(auth_path=bad_jwt) is None

    # 3. Standard Codex auth.json with id_token JWT + tokens.account_id
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    secret_marker = "sk-never-log-this-secret-token"
    id_token = _make_unsigned_jwt(
        {
            "email": "Alice@Example.com",
            "https://api.openai.com/auth": {
                "chatgpt_account_id": "acct-alice-1",
                "chatgpt_user_id": "user-alice-1",
            },
        }
    )
    (codex_dir / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "chatgpt",
                "tokens": {
                    "id_token": id_token,
                    "access_token": _make_unsigned_jwt({"sub": secret_marker}),
                    "refresh_token": secret_marker,
                    "account_id": "acct-alice-1",
                },
            }
        ),
        encoding="utf-8",
    )

    with caplog.at_level(logging.DEBUG):
        ident = read_codex_auth_identity(codex_dir)
    assert ident is not None
    assert ident.email == "alice@example.com"
    assert ident.account_id == "acct-alice-1"
    assert ident.user_id == "user-alice-1"
    assert read_codex_auth_email(codex_dir) == "alice@example.com"
    assert secret_marker not in caplog.text
    assert id_token not in caplog.text

    # 4. Fallback to access_token profile email when id_token lacks email
    access_only = tmp_path / "access_only.json"
    access_only.write_text(
        json.dumps(
            {
                "tokens": {
                    "access_token": _make_unsigned_jwt(
                        {
                            "https://api.openai.com/profile": {"email": "Bob@Example.com"},
                            "https://api.openai.com/auth": {"chatgpt_account_id": "acct-bob-2"},
                        }
                    )
                }
            }
        ),
        encoding="utf-8",
    )
    ident_bob = read_codex_auth_identity(auth_path=access_only)
    assert ident_bob is not None
    assert ident_bob.email == "bob@example.com"
    assert ident_bob.account_id == "acct-bob-2"

    # 5. Plain top-level email field
    plain_auth = tmp_path / "plain.json"
    plain_auth.write_text(json.dumps({"email": "Carol@Example.com"}), encoding="utf-8")
    assert read_codex_auth_email(auth_path=plain_auth) == "carol@example.com"


def test_codex_rollout_uses_auth_json_email_and_blocks_mismatched_creator_id(tmp_path: Path):
    codex_dir = tmp_path / ".codex"
    sessions_dir = codex_dir / "sessions" / "2026" / "12" / "31"
    sessions_dir.mkdir(parents=True)

    id_token = _make_unsigned_jwt(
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

    def _rollout_text(meta_extra: dict, five_pct: float, seven_pct: float) -> str:
        meta_payload = {"id": "sess-1", **meta_extra}
        return (
            "\n".join(
                [
                    json.dumps({"timestamp": "2026-12-31T10:00:00Z", "type": "session_meta", "payload": meta_payload}),
                    _codex_turn_context(model="gpt-5-codex"),
                    _codex_token_count(
                        ts="2026-12-31T10:01:00Z",
                        rate_limits={
                            "plan_type": "plus",
                            "primary": {"used_percent": five_pct, "resets_at": 1798787111},
                            "secondary": {"used_percent": seven_pct, "resets_at": 1799373911},
                        },
                    ),
                ]
            )
            + "\n"
        )

    # Matching creator_account_id + creator_user_id (real modern Codex app format)
    matching = sessions_dir / "rollout-matching.jsonl"
    matching.write_text(
        _rollout_text({"creator_account_id": "acct-alice", "creator_user_id": "user-alice"}, 99.0, 15.0),
        encoding="utf-8",
    )
    b_match = parse_codex_session_batch(matching, account_key="unattributed")
    assert {q.window_key: (q.account_key, q.used_percent) for q in b_match.quotas} == {
        "five_hour": ("alice@example.com", 99.0),
        "seven_day": ("alice@example.com", 15.0),
    }

    # Unlabeled rollout (no account_email and no creator IDs) inside signed-in Codex dir
    unlabeled = sessions_dir / "rollout-unlabeled.jsonl"
    unlabeled.write_text(_rollout_text({}, 44.0, 12.0), encoding="utf-8")
    b_unlabeled = parse_codex_session_batch(unlabeled, account_key="unattributed")
    assert {q.account_key for q in b_unlabeled.quotas} == {"alice@example.com"}

    # Different account's rollout (creator_account_id disagrees with auth.json) -> never conflated!
    other_acct = sessions_dir / "rollout-other-account.jsonl"
    other_acct.write_text(
        _rollout_text({"creator_account_id": "acct-bob", "creator_user_id": "user-bob"}, 80.0, 50.0),
        encoding="utf-8",
    )
    b_other = parse_codex_session_batch(other_acct, account_key="unattributed")
    assert {q.account_key for q in b_other.quotas} == {"unattributed"}

    # Explicit account_email in session_meta always wins over auth.json
    explicit = sessions_dir / "rollout-explicit.jsonl"
    explicit.write_text(_rollout_text({"account_email": "Charlie@Example.com"}, 25.0, 5.0), encoding="utf-8")
    b_explicit = parse_codex_session_batch(explicit, account_key="unattributed")
    assert {q.account_key for q in b_explicit.quotas} == {"charlie@example.com"}

    # Incremental resume from a legacy pre-fix checkpoint (quota_account="unattributed", no header_checked)
    old_offset = matching.stat().st_size
    appended_line = (
        _codex_token_count(
            ts="2026-12-31T10:05:00Z",
            total_usage={"total_tokens": 5000},
            last_usage={"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 200, "total_tokens": 1200},
            rate_limits={
                "plan_type": "plus",
                "primary": {"used_percent": 100.0, "resets_at": 1798787111},
            },
        )
        + "\n"
    )
    with open(matching, "a", encoding="utf-8") as fh:
        fh.write(appended_line)
    b_resumed = parse_codex_session_batch(
        matching,
        offset=old_offset,
        state={"quota_account": "unattributed", "session_id": "sess-1", "model": "gpt-5-codex"},
        account_key="unattributed",
    )
    assert len(b_resumed.quotas) == 1
    assert b_resumed.quotas[0].account_key == "alice@example.com"
    assert b_resumed.quotas[0].used_percent == pytest.approx(100.0)


