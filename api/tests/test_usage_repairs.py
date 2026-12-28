import json
import os
from pathlib import Path
import pytest
from routers import costs
from services.usage_ledger import UsageLedger


def test_settings_failure(tmp_path, monkeypatch):
    path = tmp_path/'settings'
    monkeypatch.setattr(costs, '_local_sources_config_path', lambda: path)
    costs.save_local_sources_settings({'claude_history': False})
    def deny(*args):
        raise PermissionError
    monkeypatch.setattr(costs, '_atomic_write_text', deny)
    with pytest.raises(costs.HTTPException) as err:
        costs.save_local_sources_settings({'claude_history': True})
    assert err.value.status_code == 500
    assert not costs.load_local_sources_settings()['claude_history']
    path.write_text('{')
    assert not any(costs.load_local_sources_settings().values())


@pytest.mark.parametrize('order',['aca','cac'])
def test_import_order(tmp_path, order):
    audit, cli = tmp_path/'audit.jsonl', tmp_path/'cli.jsonl'
    meta = {'timestamp':'2026-12-25T12:00:00Z'}
    m = {'id':'msg1','model':'claude-sonnet-4-6','usage':{'input_tokens':10,'output_tokens':50}}
    audit.write_text(json.dumps(dict(meta,event='chat.completion',request_id='msg1',model=m['model'],**m['usage']))+'\n')
    cli.write_text(json.dumps(dict(meta,sessionId='sess',message=m))+'\n')
    ledger = UsageLedger(tmp_path/'test.db')
    for run in order:
        if run=='a':
            ledger.ingest_audit_file_sync(audit)
        else:
            ledger.ingest_claude_file(cli,known_youros_sessions={'sess'})
    row, = ledger.query_events(period='all')
    assert row['total_tokens']==60 and row['event_id']=='claude:msg1'
    t = cli.stat()
    cli.write_text(cli.read_text().replace('msg1','msg2'))
    os.utime(cli,ns=(t.st_atime_ns,t.st_mtime_ns+1000000000))
    assert ledger.ingest_claude_file(cli)
    assert [r['event_id'] for r in ledger.query_events(period='all')]==['claude:msg2']


def test_reversible_ledger_rebuild_repairs_historical_duplicates_on_copy(tmp_path):
    """Step 275: historical duplicate rows (audit_req + claude) repair cleanly on a disposable DB copy and can revert."""
    import shutil
    from datetime import datetime, timezone
    from routers import costs as costs_router
    from services.usage_adapters.models import NormalizedUsageEvent

    db_copy = tmp_path / "usage_ledger_copy.db"
    backup_copy = tmp_path / "usage_ledger_copy.bak.db"
    audit = tmp_path / "audit.jsonl"
    cli = tmp_path / "cli.jsonl"

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    local_date = datetime.now().astimezone().strftime("%Y-%m-%d")
    epoch = datetime.now(timezone.utc).timestamp()

    audit.write_text(
        json.dumps(
            {
                "event": "chat.completion",
                "request_id": "msg_hist_1",
                "session_id": "sess-hist",
                "model": "claude-sonnet-4-6",
                "auth_mode": "subscription",
                "input_tokens": 10,
                "output_tokens": 50,
                "timestamp": ts,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    cli.write_text(
        json.dumps(
            {
                "timestamp": ts,
                "sessionId": "sess-hist",
                "credential": "login",
                "message": {
                    "id": "msg_hist_1",
                    "model": "claude-sonnet-4-6",
                    "usage": {"input_tokens": 10, "output_tokens": 50},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # Seed historical duplicate rows directly into the disposable DB copy (pre-fix state)
    import sqlite3
    ledger = UsageLedger(db_copy)
    ledger.ensure_initialized()
    conn = sqlite3.connect(db_copy)
    try:
        for eid, rt, src in (
            ("audit_req:msg_hist_1", "claude_audit", str(audit)),
            ("claude:msg_hist_1", "claude_cli", str(cli)),
        ):
            conn.execute(
                """
                INSERT INTO usage_events (
                    event_id, provider, runtime, origin, event_kind, model,
                    ts_iso, ts_epoch, local_date, billing_method, auth_evidence,
                    breakdown_available, new_input_tokens, output_tokens,
                    total_input_tokens, total_tokens, estimated_cost_usd,
                    pricing_status, request_id, session_id, source_path
                ) VALUES (?, 'claude', ?, 'youros', 'model_request', 'claude-sonnet-4-6',
                          ?, ?, ?, 'subscription', 'legacy', 1, 10, 50, 10, 60, 0.00078,
                          'priced', 'msg_hist_1', 'sess-hist', ?)
                """,
                (eid, rt, ts, epoch, local_date, src),
            )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    assert ledger.count_events() == 2

    # Save reversible backup before rebuild
    shutil.copy2(db_copy, backup_copy)

    # Rebuild on the copy: clear and re-ingest from source logs
    ledger.clear_imported_data(external_only=False)
    assert ledger.count_events() == 0
    ledger.ingest_audit_file_sync(audit)
    ledger.ingest_claude_file(cli, known_youros_sessions={"sess-hist"})

    rows = ledger.query_events(period="all")
    assert len(rows) == 1
    agg = costs_router._aggregate_normalized_rows(rows)
    assert agg["model_request_count"] == 1
    assert agg["total_input_tokens_with_cache"] + agg["total_output_tokens"] == 60
    assert agg["cost_estimates"]["subscription_api_equivalent_usd"] == pytest.approx(0.0008, abs=1e-4)

    # Reversible check: restoring the backup recovers the exact pre-rebuild copy
    conn2 = sqlite3.connect(db_copy)
    try:
        conn2.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn2.close()
    shutil.copy2(backup_copy, db_copy)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_copy) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    reverted = UsageLedger(db_copy)
    assert reverted.count_events() == 2


@pytest.mark.parametrize("order", ["audit_first", "transcript_first"])
def test_arrival_order_reconciles_to_one_request_one_token_total_and_one_charge(tmp_path, order):
    """Step 276: both audit-first and transcript-first produce 1 request, 1 token total, and 1 charge."""
    from datetime import datetime, timezone
    from routers import costs as costs_router

    audit = tmp_path / "audit.jsonl"
    cli = tmp_path / "cli.jsonl"
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    audit.write_text(
        json.dumps(
            {
                "event": "chat.completion",
                "request_id": "msg_order_1",
                "session_id": "sess-order",
                "model": "claude-sonnet-4-6",
                "auth_mode": "subscription",
                "input_tokens": 10_000,
                "output_tokens": 5_000,
                "timestamp": ts,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    cli.write_text(
        json.dumps(
            {
                "timestamp": ts,
                "sessionId": "sess-order",
                "credential": "login",
                "message": {
                    "id": "msg_order_1",
                    "model": "claude-sonnet-4-6",
                    "usage": {"input_tokens": 10_000, "output_tokens": 5_000},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    ledger = UsageLedger(tmp_path / f"{order}.db")
    if order == "audit_first":
        ledger.ingest_audit_file_sync(audit)
        ledger.ingest_claude_file(cli, known_youros_sessions={"sess-order"})
    else:
        ledger.ingest_claude_file(cli, known_youros_sessions={"sess-order"})
        ledger.ingest_audit_file_sync(audit)

    rows = ledger.query_events(period="all")
    assert len(rows) == 1
    assert rows[0]["event_id"] == "claude:msg_order_1"
    assert rows[0]["origin"] == "youros"

    agg = costs_router._aggregate_normalized_rows(rows)
    assert agg["model_request_count"] == 1
    assert agg["total_input_tokens_with_cache"] == 10_000
    assert agg["total_output_tokens"] == 5_000
    # 10k * $3/M + 5k * $15/M = $0.03 + $0.075 = $0.105 (counted once, never $0.21)
    assert agg["cost_estimates"]["subscription_api_equivalent_usd"] == pytest.approx(0.105, abs=1e-4)
    assert agg["cost_estimates"]["estimated_api_charges_usd"] == 0.0


def test_rewritten_provider_log_drops_stale_usage_and_quota_records(tmp_path):
    """Step 278: rewriting a Codex or Claude log (same size or smaller) drops stale usage AND stale quota snapshots."""
    from services.usage_adapters.codex import parse_codex_session_batch

    ledger = UsageLedger(tmp_path / "rewrite.db")

    # 1. Codex rollout with usage + rate_limits quota
    codex_file = tmp_path / "rollout-rewrite.jsonl"
    line_meta = json.dumps({"timestamp": "2026-12-25T10:00:00Z", "type": "session_meta", "payload": {"id": "sess-rw", "account_email": "alice@example.com"}})
    line_ctx = json.dumps({"timestamp": "2026-12-25T10:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}})
    line_tok = json.dumps({
        "timestamp": "2026-12-25T10:00:02Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {"total_tokens": 500},
                "last_token_usage": {"input_tokens": 400, "cached_input_tokens": 0, "output_tokens": 100, "total_tokens": 500},
            },
            "rate_limits": {"plan_type": "pro", "primary": {"used_percent": 77.0, "resets_at": 1798500000}},
        },
    })
    codex_file.write_text("\n".join([line_meta, line_ctx, line_tok]) + "\n", encoding="utf-8")
    assert ledger.ingest_checkpointed_file(codex_file, lambda p, off, st: parse_codex_session_batch(p, off, st, account_key="unattributed"))
    assert len(ledger.query_events(provider="codex")) == 1
    assert "five_hour" in ledger.get_quota_snapshots("codex", account_key="alice@example.com")

    # Rewrite codex file with a shorter session that has no rate_limits and a new token count
    old_stat = codex_file.stat()
    new_tok = json.dumps({
        "timestamp": "2026-12-25T11:00:02Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {"total_tokens": 120},
                "last_token_usage": {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 20, "total_tokens": 120},
            },
        },
    })
    codex_file.write_text("\n".join([line_meta, line_ctx, new_tok]) + "\n", encoding="utf-8")
    os.utime(codex_file, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000_000))
    assert ledger.ingest_checkpointed_file(codex_file, lambda p, off, st: parse_codex_session_batch(p, off, st, account_key="unattributed"))
    codex_rows = ledger.query_events(provider="codex")
    assert [r["total_tokens"] for r in codex_rows] == [120]
    assert ledger.get_quota_snapshots("codex", account_key="alice@example.com") == {}

    # 2. Claude transcript rewrite drops stale cooldown quota and stale event
    claude_file = tmp_path / "claude-rw.jsonl"
    c_line = json.dumps({
        "timestamp": "2026-12-25T12:00:00Z",
        "sessionId": "cl-1",
        "credential": "login",
        "quotaLimits": {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 1798600000},
        "message": {"id": "msg_old_1", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 50, "output_tokens": 10}},
    })
    claude_file.write_text(c_line + "\n", encoding="utf-8")
    assert ledger.ingest_claude_file(claude_file, account_key="default")
    assert "five_hour" in ledger.get_quota_snapshots("claude", account_key="default")

    old_c = claude_file.stat()
    c_replacement = json.dumps({
        "timestamp": "2026-12-25T12:05:00Z",
        "sessionId": "cl-1",
        "credential": "login",
        "message": {"id": "msg_new_2", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 80, "output_tokens": 20}},
    })
    claude_file.write_text(c_replacement + "\n", encoding="utf-8")
    os.utime(claude_file, ns=(old_c.st_atime_ns, old_c.st_mtime_ns + 1_000_000_000))
    assert ledger.ingest_claude_file(claude_file, account_key="default")
    assert [r["event_id"] for r in ledger.query_events(provider="claude")] == ["claude:msg_new_2"]
    assert ledger.get_quota_snapshots("claude", account_key="default") == {}


def test_ordinary_append_imports_only_newly_completed_lines(tmp_path):
    """Step 279: ordinary append seeks to prior checkpoint and imports only newly completed lines."""
    from services.usage_adapters.codex import parse_codex_session_batch

    ledger = UsageLedger(tmp_path / "append.db")
    codex_file = tmp_path / "rollout-append.jsonl"
    line_meta = json.dumps({"timestamp": "2026-12-25T10:00:00Z", "type": "session_meta", "payload": {"id": "sess-app"}})
    line_ctx = json.dumps({"timestamp": "2026-12-25T10:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}})
    turn1 = json.dumps({
        "timestamp": "2026-12-25T10:00:02Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {"total_tokens": 1000},
                "last_token_usage": {"input_tokens": 800, "cached_input_tokens": 0, "output_tokens": 200, "total_tokens": 1000},
            },
        },
    })
    turn2 = json.dumps({
        "timestamp": "2026-12-25T10:01:02Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {"total_tokens": 2500},
                "last_token_usage": {"input_tokens": 1200, "cached_input_tokens": 0, "output_tokens": 300, "total_tokens": 1500},
            },
        },
    })
    initial_text = "\n".join([line_meta, line_ctx, turn1]) + "\n"
    codex_file.write_text(initial_text, encoding="utf-8")
    assert ledger.ingest_checkpointed_file(codex_file, lambda p, off, st: parse_codex_session_batch(p, off, st, account_key="unattributed"))
    rev1 = ledger.get_revision()
    assert [r["event_id"] for r in ledger.query_events(provider="codex")] == ["codex:sess-app:turn:1:1000"]

    # Append a partial trailing line (no newline yet) -> must NOT import or advance offset past turn1
    with open(codex_file, "a", encoding="utf-8") as fh:
        fh.write(turn2[:35])
    assert ledger.ingest_checkpointed_file(codex_file, lambda p, off, st: parse_codex_session_batch(p, off, st, account_key="unattributed")) is False
    assert ledger.get_revision() == rev1
    assert len(ledger.query_events(provider="codex")) == 1

    # Finish turn2 with newline -> imports ONLY turn2 using saved checkpoint state (turn_seq=2)
    with open(codex_file, "a", encoding="utf-8") as fh:
        fh.write(turn2[35:] + "\n")
    assert ledger.ingest_checkpointed_file(codex_file, lambda p, off, st: parse_codex_session_batch(p, off, st, account_key="unattributed")) is True
    rows = ledger.query_events(provider="codex")
    assert [r["event_id"] for r in rows] == ["codex:sess-app:turn:1:1000", "codex:sess-app:turn:2:2500"]
    assert [r["total_tokens"] for r in rows] == [1000, 1500]


@pytest.mark.asyncio
async def test_per_source_privacy_exclusion_survives_full_reindex(client, tmp_path, monkeypatch):
    """Step 140: disabling a local source survives clear-ledger + full reindex without re-importing excluded history."""
    from datetime import datetime, timezone
    from routers import costs as costs_router

    fake_home = tmp_path / "home"
    claude_proj = fake_home / ".claude" / "projects" / "proj-a"
    codex_dir = fake_home / ".codex" / "sessions"
    claude_proj.mkdir(parents=True)
    codex_dir.mkdir(parents=True)
    audit = tmp_path / "audit.jsonl"

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (claude_proj / "ext-sess.jsonl").write_text(
        json.dumps(
            {
                "timestamp": ts,
                "sessionId": "ext-claude-1",
                "credential": "login",
                "message": {"id": "msg_ext_cl", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 500, "output_tokens": 100}},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (codex_dir / "rollout-1.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"timestamp": ts, "type": "session_meta", "payload": {"id": "ext-codex-1"}}),
                json.dumps({"timestamp": ts, "type": "turn_context", "payload": {"model": "gpt-5-codex"}}),
                json.dumps({
                    "timestamp": ts,
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {"total_tokens": 400},
                            "last_token_usage": {"input_tokens": 300, "cached_input_tokens": 0, "output_tokens": 100, "total_tokens": 400},
                        },
                    },
                }),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    audit.write_text(
        json.dumps(
            {
                "event": "chat.completion",
                "request_id": "req-youros-1",
                "model": "claude-sonnet-4-6",
                "auth_mode": "subscription",
                "input_tokens": 50,
                "output_tokens": 25,
                "timestamp": ts,
            }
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

    # Turn off Claude history, clear ledger, and run full reindex
    resp_off = await client.post("/api/costs/local-sources", json={"claude_history": False})
    assert resp_off.status_code == 200
    assert resp_off.json()["claude_history"] is False

    resp_clear = await client.post("/api/costs/clear-ledger")
    assert resp_clear.status_code == 200

    monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)
    resp_costs = await client.get("/api/costs?period=all&scope=all&refresh=true")
    assert resp_costs.status_code == 200
    data = resp_costs.json()

    # Exclusion survived full reindex: external Claude is absent, Codex + yourOS audit remain
    assert data["local_sources"]["claude_history"] is False
    providers = {p["provider"]: p["total_tokens"] for p in data["by_provider"]}
    assert providers.get("codex") == 400
    assert providers.get("claude") == 75  # only the yourOS audit row, NOT the 600-token external Claude transcript


@pytest.mark.asyncio
async def test_hidden_source_disappears_from_totals_single_journey_and_exports(client, tmp_path, monkeypatch):
    """Step 269: disabling a source removes its external records from /costs totals, ?journey_id=, and /export/usage."""
    import csv as _csv
    import io as _io
    from routers import costs as costs_router

    fake_home = tmp_path / "home"
    claude_proj = fake_home / ".claude" / "projects" / "proj-j"
    claude_proj.mkdir(parents=True)
    audit = tmp_path / "audit.jsonl"

    # Build a spec journey window spanning 10:00..10:30 UTC on today's date
    today_date = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%d")
    audit.write_text(
        "\n".join(
            [
                json.dumps({"event": "spec_journey_started", "spec_id": "SPEC-269", "journey_id": "jrn-269", "ts": f"{today_date}T10:00:00Z"}),
                json.dumps({
                    "event": "chat.completion",
                    "request_id": "req-j-youros",
                    "model": "claude-sonnet-4-6",
                    "auth_mode": "subscription",
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "timestamp": f"{today_date}T10:10:00Z",
                }),
                json.dumps({"event": "spec_journey_complete", "spec_id": "SPEC-269", "journey_id": "jrn-269", "ts": f"{today_date}T10:30:00Z"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (claude_proj / "ext-j.jsonl").write_text(
        json.dumps(
            {
                "timestamp": f"{today_date}T10:15:00Z",
                "sessionId": "ext-j-sess",
                "credential": "login",
                "message": {"id": "msg_ext_j", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 9000, "output_tokens": 1000}},
            }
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

    # First verify both rows appear when claude_history is enabled
    r_all = (await client.get("/api/costs?period=all&scope=all&refresh=true")).json()
    assert r_all["total_input_tokens_with_cache"] + r_all["total_output_tokens"] == 10_150

    # Now disable claude_history
    await client.post("/api/costs/local-sources", json={"claude_history": False})

    # 1. Overview /costs totals exclude the 10,000-token hidden external record
    r_hidden = (await client.get("/api/costs?period=all&scope=all")).json()
    assert r_hidden["total_input_tokens_with_cache"] + r_hidden["total_output_tokens"] == 150
    assert r_hidden["by_journey"][0]["total_tokens"] == 150

    # 2. Single-journey details ?journey_id=jrn-269 also exclude the hidden external record
    r_jrn = (await client.get("/api/costs?journey_id=jrn-269&period=all&scope=all")).json()
    assert r_jrn["total_input_tokens_with_cache"] + r_jrn["total_output_tokens"] == 150
    assert r_jrn["model_request_count"] == 1

    # 3. CSV and Markdown exports exclude the hidden external record
    csv_resp = await client.get("/api/export/usage?format=csv&period=all&scope=all")
    md_resp = await client.get("/api/export/usage?format=markdown&period=all&scope=all")
    csv_rows = list(_csv.DictReader(_io.StringIO(csv_resp.text)))
    assert len(csv_rows) == 1
    assert sum(int(r["total_tokens"]) for r in csv_rows) == 150
    assert "150 total tokens" in md_resp.text
    assert "10,000" not in md_resp.text


def test_costs_keeps_live_youros_rows_when_external_import_disabled(tmp_path, monkeypatch):
    """When external history import is disabled, in-app live:* youros rows remain visible while external rows stay hidden."""
    from datetime import datetime, timezone
    from routers import costs as costs_router
    from services.usage_adapters.models import NormalizedUsageEvent
    from services.usage_ledger import get_usage_ledger

    audit = tmp_path / "audit.jsonl"
    audit.write_text("", encoding="utf-8")
    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "0")
    monkeypatch.setattr(costs_router, "AUDIT_PATH", audit)
    monkeypatch.setattr(costs_router, "youros_home", lambda: tmp_path / ".youros")

    ledger = get_usage_ledger()
    now_dt = datetime.now(timezone.utc)
    ts_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    local_date = now_dt.astimezone().strftime("%Y-%m-%d")
    ts_epoch = now_dt.timestamp()

    ledger.commit_batch(
        events=[
            NormalizedUsageEvent(
                event_id="codex_live:inapp-1",
                provider="codex",
                runtime="codex_cli",
                origin="youros",
                event_kind="model_request",
                model="gpt-5-codex",
                ts_iso=ts_iso,
                ts_epoch=ts_epoch,
                local_date=local_date,
                billing_method="subscription",
                auth_evidence="codex_app_server",
                new_input_tokens=300,
                output_tokens=100,
                total_input_tokens=300,
                total_tokens=400,
                source_path="live:codex_app_server",
            ),
            NormalizedUsageEvent(
                event_id="codex:ext-hidden-1",
                provider="codex",
                runtime="codex_cli",
                origin="external",
                event_kind="model_request",
                model="gpt-5-codex",
                ts_iso=ts_iso,
                ts_epoch=ts_epoch,
                local_date=local_date,
                billing_method="subscription",
                auth_evidence="codex_cli_rollout",
                new_input_tokens=9_000,
                output_tokens=1_000,
                total_input_tokens=9_000,
                total_tokens=10_000,
                source_path="/Users/alex/.codex/sessions/ext.jsonl",
            ),
        ],
        quotas=[],
    )

    res = costs_router._get_costs_cached("all", audit_path=audit, refresh=True)
    assert res["model_request_count"] == 1
    assert res["total_input_tokens_with_cache"] + res["total_output_tokens"] == 400

