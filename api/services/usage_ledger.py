"""Transactional SQLite usage ledger for yourOS.

Provides a single canonical accounting store under ``youros_paths.data_path("usage_ledger.db")``
with:
- WAL mode, busy timeout, schema migrations, and indexed reporting queries
- Cross-process / cross-thread writer lock (``usage_ledger.lock``)
- Atomic ``BEGIN IMMEDIATE ... COMMIT`` batches tying ``usage_events`` upserts,
  account-scoped ``usage_quota_snapshots`` updates, ``usage_checkpoints`` byte-offset
  advancement, and monotonic ``ledger_revision`` increments together
- Truncation / inode rotation detection and partial-line safety
- Non-blocking background historical ingestion with per-source privacy switches
  and ``clear_imported_data()`` rebuild support (never storing raw conversation
  prompts, responses, or credentials)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from services.usage_adapters.claude import (
    discover_claude_transcript_files,
    parse_claude_transcript_batch,
)
from services.usage_adapters.direct_api import (
    normalize_audit_event,
    parse_audit_file_batch,
)
from services.usage_adapters.models import (
    NormalizedUsageEvent,
    ParseBatchResult,
    QuotaSnapshotRecord,
)
from services.usage_adapters.projects import (
    PROJECT_RULES_VERSION,
    clear_project_cache,
    resolve_project_from_cwd,
)
from services.usage_pricing import PRICING_VERSION, calculate_token_cost_usd
from services.atomic_io import exclusive_file_lock
from services.youros_paths import data_path, youros_home

SCHEMA_VERSION = 1

# Costs and project names are worked out from stored token counts and folders.
# When either set of rules changes, rows saved under the old rules are redone.
DERIVED_VERSION = f"pricing:{PRICING_VERSION}|projects:{PROJECT_RULES_VERSION}"

# Providers whose thinking tokens are extra, not already part of their output count.
_SEPARATE_REASONING_RUNTIMES = ("gemini_cli",)

# Gating flag so unit/integration tests never scan ~/.claude, ~/.codex, or ~/.gemini
# unless external historical import is explicitly enabled.
_EXTERNAL_SCAN_ENV = "YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_events (
    event_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    runtime TEXT NOT NULL,
    origin TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    model TEXT NOT NULL,
    ts_iso TEXT NOT NULL,
    ts_epoch REAL,
    local_date TEXT NOT NULL,
    billing_method TEXT NOT NULL,
    auth_evidence TEXT NOT NULL,
    breakdown_available INTEGER NOT NULL DEFAULT 1,
    new_input_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_5m_tokens INTEGER,
    cache_write_1h_tokens INTEGER,
    tool_input_tokens INTEGER,
    output_tokens INTEGER,
    reasoning_tokens INTEGER,
    total_input_tokens INTEGER,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    budget_cap_usd REAL NOT NULL DEFAULT 0.0,
    reported_cost_usd REAL,
    estimated_cost_usd REAL,
    pricing_status TEXT NOT NULL DEFAULT 'unpriced',
    pricing_version TEXT NOT NULL DEFAULT '',
    session_id TEXT,
    turn_id TEXT,
    request_id TEXT,
    agent_name TEXT,
    parent_agent_id TEXT,
    cwd TEXT,
    project_id TEXT NOT NULL DEFAULT 'unattributed',
    project_label TEXT NOT NULL DEFAULT 'Unattributed',
    journey_id TEXT,
    spec_id TEXT,
    source_path TEXT NOT NULL DEFAULT '',
    confidence TEXT NOT NULL DEFAULT 'high',
    diagnostic_note TEXT
);

CREATE INDEX IF NOT EXISTS idx_usage_events_date_origin_provider
    ON usage_events (local_date, origin, provider);
CREATE INDEX IF NOT EXISTS idx_usage_events_epoch
    ON usage_events (ts_epoch);
CREATE INDEX IF NOT EXISTS idx_usage_events_project
    ON usage_events (project_id, local_date);
CREATE INDEX IF NOT EXISTS idx_usage_events_session
    ON usage_events (session_id);
CREATE INDEX IF NOT EXISTS idx_usage_events_request
    ON usage_events (request_id);

CREATE TABLE IF NOT EXISTS usage_checkpoints (
    source_path TEXT PRIMARY KEY,
    inode INTEGER NOT NULL,
    last_offset INTEGER NOT NULL,
    last_mtime_ns INTEGER NOT NULL,
    state_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_quota_snapshots (
    provider TEXT NOT NULL,
    account_key TEXT NOT NULL,
    window_key TEXT NOT NULL,
    status TEXT NOT NULL,
    used_percent REAL,
    resets_at_epoch INTEGER,
    observed_at_epoch REAL NOT NULL,
    plan_tier TEXT,
    source_path TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (provider, account_key, window_key)
);
"""

_UPSERT_EVENT_SQL = """
INSERT INTO usage_events (
    event_id, provider, runtime, origin, event_kind, model,
    ts_iso, ts_epoch, local_date, billing_method, auth_evidence,
    breakdown_available, new_input_tokens, cache_read_tokens,
    cache_write_5m_tokens, cache_write_1h_tokens, tool_input_tokens,
    output_tokens, reasoning_tokens, total_input_tokens, total_tokens,
    tool_calls, budget_cap_usd, reported_cost_usd, estimated_cost_usd,
    pricing_status, pricing_version, session_id, turn_id, request_id,
    agent_name, parent_agent_id, cwd, project_id, project_label,
    journey_id, spec_id, source_path, confidence, diagnostic_note
) VALUES (
    ?, ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?,
    ?, ?, ?,
    ?, ?, ?,
    ?, ?, ?, ?,
    ?, ?, ?, ?,
    ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?
)
ON CONFLICT(event_id) DO UPDATE SET
    model = CASE
        WHEN usage_events.model = 'antigravity-unreported' AND excluded.model != 'antigravity-unreported'
        THEN excluded.model
        ELSE usage_events.model
    END,
    new_input_tokens = CASE
        WHEN excluded.new_input_tokens IS NULL THEN usage_events.new_input_tokens
        WHEN usage_events.new_input_tokens IS NULL THEN excluded.new_input_tokens
        ELSE MAX(usage_events.new_input_tokens, excluded.new_input_tokens)
    END,
    cache_read_tokens = CASE
        WHEN excluded.cache_read_tokens IS NULL THEN usage_events.cache_read_tokens
        WHEN usage_events.cache_read_tokens IS NULL THEN excluded.cache_read_tokens
        ELSE MAX(usage_events.cache_read_tokens, excluded.cache_read_tokens)
    END,
    cache_write_5m_tokens = CASE
        WHEN excluded.cache_write_5m_tokens IS NULL THEN usage_events.cache_write_5m_tokens
        WHEN usage_events.cache_write_5m_tokens IS NULL THEN excluded.cache_write_5m_tokens
        ELSE MAX(usage_events.cache_write_5m_tokens, excluded.cache_write_5m_tokens)
    END,
    cache_write_1h_tokens = CASE
        WHEN excluded.cache_write_1h_tokens IS NULL THEN usage_events.cache_write_1h_tokens
        WHEN usage_events.cache_write_1h_tokens IS NULL THEN excluded.cache_write_1h_tokens
        ELSE MAX(usage_events.cache_write_1h_tokens, excluded.cache_write_1h_tokens)
    END,
    tool_input_tokens = CASE
        WHEN excluded.tool_input_tokens IS NULL THEN usage_events.tool_input_tokens
        WHEN usage_events.tool_input_tokens IS NULL THEN excluded.tool_input_tokens
        ELSE MAX(usage_events.tool_input_tokens, excluded.tool_input_tokens)
    END,
    output_tokens = CASE
        WHEN excluded.output_tokens IS NULL THEN usage_events.output_tokens
        WHEN usage_events.output_tokens IS NULL THEN excluded.output_tokens
        ELSE MAX(usage_events.output_tokens, excluded.output_tokens)
    END,
    reasoning_tokens = CASE
        WHEN excluded.reasoning_tokens IS NULL THEN usage_events.reasoning_tokens
        WHEN usage_events.reasoning_tokens IS NULL THEN excluded.reasoning_tokens
        ELSE MAX(usage_events.reasoning_tokens, excluded.reasoning_tokens)
    END,
    total_input_tokens = CASE
        WHEN excluded.total_input_tokens IS NULL THEN usage_events.total_input_tokens
        WHEN usage_events.total_input_tokens IS NULL THEN excluded.total_input_tokens
        ELSE MAX(usage_events.total_input_tokens, excluded.total_input_tokens)
    END,
    total_tokens = MAX(usage_events.total_tokens, excluded.total_tokens),
    tool_calls = MAX(usage_events.tool_calls, excluded.tool_calls),
    estimated_cost_usd = CASE
        WHEN excluded.estimated_cost_usd IS NULL THEN usage_events.estimated_cost_usd
        WHEN usage_events.estimated_cost_usd IS NULL THEN excluded.estimated_cost_usd
        ELSE MAX(usage_events.estimated_cost_usd, excluded.estimated_cost_usd)
    END,
    pricing_status = CASE
        WHEN excluded.pricing_status = 'priced' THEN 'priced'
        ELSE usage_events.pricing_status
    END,
    billing_method = CASE
        WHEN usage_events.billing_method = 'unknown' AND excluded.billing_method != 'unknown'
        THEN excluded.billing_method
        ELSE usage_events.billing_method
    END,
    auth_evidence = CASE
        WHEN usage_events.billing_method = 'unknown' AND excluded.billing_method != 'unknown'
        THEN excluded.auth_evidence
        ELSE usage_events.auth_evidence
    END,
    origin = CASE
        WHEN usage_events.origin = 'youros' OR excluded.origin = 'youros' THEN 'youros'
        ELSE 'external'
    END,
    project_id = CASE
        WHEN usage_events.project_id = 'unattributed' AND excluded.project_id != 'unattributed'
        THEN excluded.project_id
        ELSE usage_events.project_id
    END,
    project_label = CASE
        WHEN usage_events.project_id = 'unattributed' AND excluded.project_id != 'unattributed'
        THEN excluded.project_label
        ELSE usage_events.project_label
    END,
    cwd = CASE
        WHEN usage_events.project_id = 'unattributed' AND excluded.project_id != 'unattributed'
        THEN excluded.cwd
        ELSE usage_events.cwd
    END,
    diagnostic_note = COALESCE(excluded.diagnostic_note, usage_events.diagnostic_note)
"""

_UPSERT_QUOTA_SQL = """
INSERT INTO usage_quota_snapshots (
    provider, account_key, window_key, status,
    used_percent, resets_at_epoch, observed_at_epoch, plan_tier, source_path
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(provider, account_key, window_key) DO UPDATE SET
    status = CASE
        WHEN excluded.observed_at_epoch >= usage_quota_snapshots.observed_at_epoch
        THEN excluded.status ELSE usage_quota_snapshots.status
    END,
    used_percent = CASE
        WHEN excluded.observed_at_epoch >= usage_quota_snapshots.observed_at_epoch
        THEN excluded.used_percent ELSE usage_quota_snapshots.used_percent
    END,
    resets_at_epoch = CASE
        WHEN excluded.observed_at_epoch >= usage_quota_snapshots.observed_at_epoch
        THEN excluded.resets_at_epoch ELSE usage_quota_snapshots.resets_at_epoch
    END,
    plan_tier = CASE
        WHEN excluded.observed_at_epoch >= usage_quota_snapshots.observed_at_epoch
             AND excluded.plan_tier IS NOT NULL
        THEN excluded.plan_tier ELSE usage_quota_snapshots.plan_tier
    END,
    source_path = CASE
        WHEN excluded.observed_at_epoch >= usage_quota_snapshots.observed_at_epoch
        THEN excluded.source_path ELSE usage_quota_snapshots.source_path
    END,
    observed_at_epoch = MAX(usage_quota_snapshots.observed_at_epoch, excluded.observed_at_epoch)
"""


def local_period_start(period: Optional[str], *, now: Optional[datetime] = None) -> Optional[datetime]:
    """Local midnight that opens ``period``, or None for all time.

    "week" and "month" are today plus the 6 or 29 calendar days before it. Each
    midnight is converted with that day's own UTC offset, so a clock change
    inside the window does not shift the boundary by an hour.
    """
    days_back = {"today": 0, "week": 6, "month": 29}.get(period or "")
    if days_back is None:
        return None
    today = (now or datetime.now()).astimezone().date()
    start = today - timedelta(days=days_back)
    return datetime(start.year, start.month, start.day).astimezone()


def _refresh_derived_fields(conn: sqlite3.Connection) -> None:
    """Redo cost estimates and project names for rows saved under older rules."""
    clear_project_cache()
    for row in conn.execute("SELECT DISTINCT cwd FROM usage_events WHERE cwd IS NOT NULL").fetchall():
        project_id, label, _ = resolve_project_from_cwd(row["cwd"])
        conn.execute(
            "UPDATE usage_events SET project_id = ?, project_label = ? WHERE cwd = ?",
            (project_id, label, row["cwd"]),
        )
    updates = []
    for row in conn.execute(
        "SELECT event_id, model, runtime, ts_epoch, new_input_tokens, tool_input_tokens, output_tokens, "
        "reasoning_tokens, cache_write_5m_tokens, cache_write_1h_tokens, cache_read_tokens, reported_cost_usd "
        "FROM usage_events WHERE breakdown_available = 1 AND runtime != 'antigravity'"
    ):
        as_of = None
        if row["ts_epoch"] is not None:
            as_of = datetime.fromtimestamp(row["ts_epoch"], tz=timezone.utc).date()
        separate = row["runtime"] in _SEPARATE_REASONING_RUNTIMES
        cost = calculate_token_cost_usd(
            row["model"],
            new_input_tokens=(row["new_input_tokens"] or 0) + (row["tool_input_tokens"] or 0),
            output_tokens=row["output_tokens"] or 0,
            cache_write_5m_tokens=row["cache_write_5m_tokens"] or 0,
            cache_write_1h_tokens=row["cache_write_1h_tokens"] or 0,
            cache_read_tokens=row["cache_read_tokens"] or 0,
            reasoning_tokens=(row["reasoning_tokens"] or 0) if separate else 0,
            as_of=as_of,
        )
        priced = cost is not None or row["reported_cost_usd"] is not None
        updates.append(
            (cost, "priced" if priced else "unpriced", PRICING_VERSION if cost is not None else "", row["event_id"])
        )
    conn.executemany(
        "UPDATE usage_events SET estimated_cost_usd = ?, pricing_status = ?, pricing_version = ? WHERE event_id = ?",
        updates,
    )
    # Antigravity logs name no project, so logs are read again for a better hint.
    # Saving a row again only fills in a project where there was none.
    conn.execute("DELETE FROM usage_checkpoints WHERE source_path LIKE '%/antigravity%/brain/%'")
    conn.execute(
        "UPDATE ledger_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key = 'ledger_revision'"
    )


def _backfill_codex_quota_accounts(conn: sqlite3.Connection) -> int:
    """Re-attribute legacy unlabeled Codex quota snapshots using their Codex dir auth.json."""
    from services.usage_adapters.codex import resolve_codex_rollout_file_account

    rows = conn.execute(
        "SELECT account_key, window_key, status, used_percent, resets_at_epoch, "
        "       observed_at_epoch, plan_tier, source_path "
        "FROM usage_quota_snapshots "
        "WHERE provider = 'codex' AND account_key IN ('unattributed', 'default') AND source_path != ''"
    ).fetchall()
    migrated = 0
    for r in rows:
        src = str(r["source_path"] or "").strip()
        if not src:
            continue
        old_account = str(r["account_key"])
        resolved = resolve_codex_rollout_file_account(
            Path(src),
            fallback_account_key=old_account,
        )
        if not resolved or resolved == old_account:
            continue
        conn.execute(
            _UPSERT_QUOTA_SQL,
            (
                "codex",
                resolved,
                r["window_key"],
                r["status"],
                r["used_percent"],
                r["resets_at_epoch"],
                r["observed_at_epoch"],
                r["plan_tier"],
                src,
            ),
        )
        conn.execute(
            "DELETE FROM usage_quota_snapshots "
            "WHERE provider = 'codex' AND account_key = ? AND window_key = ? AND source_path = ?",
            (old_account, r["window_key"], src),
        )
        migrated += 1
    return migrated


def _event_to_tuple(ev: NormalizedUsageEvent) -> tuple:
    return (
        ev.event_id,
        ev.provider,
        ev.runtime,
        ev.origin,
        ev.event_kind,
        ev.model,
        ev.ts_iso,
        ev.ts_epoch,
        ev.local_date,
        ev.billing_method,
        ev.auth_evidence,
        1 if ev.breakdown_available else 0,
        ev.new_input_tokens,
        ev.cache_read_tokens,
        ev.cache_write_5m_tokens,
        ev.cache_write_1h_tokens,
        ev.tool_input_tokens,
        ev.output_tokens,
        ev.reasoning_tokens,
        ev.total_input_tokens,
        ev.total_tokens,
        ev.tool_calls,
        ev.budget_cap_usd,
        ev.reported_cost_usd,
        ev.estimated_cost_usd,
        ev.pricing_status,
        ev.pricing_version,
        ev.session_id,
        ev.turn_id,
        ev.request_id,
        ev.agent_name,
        ev.parent_agent_id,
        ev.cwd,
        ev.project_id,
        ev.project_label,
        ev.journey_id,
        ev.spec_id,
        ev.source_path,
        ev.confidence,
        ev.diagnostic_note,
    )


class UsageLedger:
    """Transactional SQLite ledger for normalized multi-provider AI usage."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._explicit_db_path = db_path
        self._thread_lock = threading.RLock()
        self._initialized_for: Optional[Path] = None
        self._bg_lock = threading.Lock()
        self._bg_running = False
        self._indexing_status: dict[str, Any] = {
            "state": "ready",
            "progress_pct": 100,
            "providers_indexed": {},
        }

    @property
    def db_path(self) -> Path:
        if self._explicit_db_path is not None:
            return self._explicit_db_path
        return data_path("usage_ledger.db")

    @property
    def lock_path(self) -> Path:
        return self.db_path.with_suffix(".lock")

    def _connect(self) -> sqlite3.Connection:
        p = self.db_path
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @contextmanager
    def _writer_lock(self) -> Iterator[None]:
        p = self.lock_path
        p.parent.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            with exclusive_file_lock(p):
                yield

    def ensure_initialized(self) -> None:
        target = self.db_path
        if self._initialized_for == target and target.exists():
            return
        with self._writer_lock():
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
                conn.executescript(_SCHEMA_SQL)
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, time.time()),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO ledger_meta (key, value) VALUES ('ledger_revision', '0')"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO ledger_meta (key, value) VALUES ('indexed_at', '')"
                )
                saved = conn.execute(
                    "SELECT value FROM ledger_meta WHERE key = 'derived_version'"
                ).fetchone()
                if saved is None or saved["value"] != DERIVED_VERSION:
                    if conn.execute("SELECT 1 FROM usage_events LIMIT 1").fetchone():
                        _refresh_derived_fields(conn)
                    conn.execute(
                        "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('derived_version', ?)",
                        (DERIVED_VERSION,),
                    )
                backfill = conn.execute(
                    "SELECT value FROM ledger_meta WHERE key = 'antigravity_model_backfill'"
                ).fetchone()
                if backfill is None or backfill["value"] != "1":
                    has_agy_cp = conn.execute(
                        "SELECT 1 FROM usage_checkpoints "
                        "WHERE source_path LIKE '%/.gemini/antigravity-cli/%' "
                        "   OR source_path LIKE '%/.gemini/antigravity/%' "
                        "LIMIT 1"
                    ).fetchone()
                    if has_agy_cp:
                        conn.execute(
                            "DELETE FROM usage_checkpoints "
                            "WHERE source_path LIKE '%/.gemini/antigravity-cli/%' "
                            "   OR source_path LIKE '%/.gemini/antigravity/%'"
                        )
                    conn.execute(
                        "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('antigravity_model_backfill', '1')"
                    )
                codex_backfill = conn.execute(
                    "SELECT value FROM ledger_meta WHERE key = 'codex_auth_quota_backfill'"
                ).fetchone()
                if codex_backfill is None or codex_backfill["value"] != "1":
                    migrated_codex = _backfill_codex_quota_accounts(conn)
                    if migrated_codex:
                        conn.execute(
                            "UPDATE ledger_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
                            "WHERE key = 'ledger_revision'"
                        )
                    conn.execute(
                        "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('codex_auth_quota_backfill', '1')"
                    )
                conn.execute("COMMIT")
                self._initialized_for = target
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def get_revision(self) -> int:
        self.ensure_initialized()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM ledger_meta WHERE key = 'ledger_revision'"
            ).fetchone()
            return int(row["value"]) if row else 0
        finally:
            conn.close()

    def get_indexed_at(self) -> str:
        self.ensure_initialized()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM ledger_meta WHERE key = 'indexed_at'"
            ).fetchone()
            return str(row["value"]) if row and row["value"] else datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        finally:
            conn.close()

    def get_indexing_status(self) -> dict[str, Any]:
        return dict(self._indexing_status)

    def get_checkpoint(self, source_path: str) -> Optional[dict[str, Any]]:
        self.ensure_initialized()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT source_path, inode, last_offset, last_mtime_ns, state_json, updated_at "
                "FROM usage_checkpoints WHERE source_path = ?",
                (source_path,),
            ).fetchone()
            if row is None:
                return None
            try:
                st = json.loads(row["state_json"] or "{}")
            except (ValueError, json.JSONDecodeError):
                st = {}
            return {
                "source_path": row["source_path"],
                "inode": int(row["inode"]),
                "last_offset": int(row["last_offset"]),
                "last_mtime_ns": int(row["last_mtime_ns"]),
                "state": st if isinstance(st, dict) else {},
                "updated_at": float(row["updated_at"]),
            }
        finally:
            conn.close()

    def commit_batch(
        self,
        *,
        events: list[NormalizedUsageEvent],
        quotas: list[QuotaSnapshotRecord],
        checkpoint: Optional[tuple[str, int, int, int, dict[str, Any]]] = None,
        delete_source_before_insert: Optional[str] = None,
        _inject_error_before_commit: bool = False,
    ) -> int:
        """Atomically persist events, quota snapshots, and checkpoint advancement."""
        self.ensure_initialized()
        has_mutations = bool(events or quotas or checkpoint is not None or delete_source_before_insert)
        if not has_mutations:
            return self.get_revision()

        with self._writer_lock():
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if delete_source_before_insert:
                    conn.execute(
                        "DELETE FROM usage_events WHERE source_path = ?",
                        (delete_source_before_insert,),
                    )
                    conn.execute("DELETE FROM usage_quota_snapshots WHERE source_path = ?", (delete_source_before_insert,))
                if events:
                    conn.executemany(_UPSERT_EVENT_SQL, [_event_to_tuple(e) for e in events])
                    for e in events:
                        if e.request_id and (e.runtime.endswith("_cli") or e.event_id.startswith("audit_req:")):
                            conn.execute("""
                                UPDATE usage_events SET origin='youros'
                                WHERE request_id=? AND provider=? AND runtime LIKE '%_cli'
                                AND EXISTS (SELECT 1 FROM usage_events WHERE event_id=? AND provider=?)
                            """, (e.request_id, e.provider, "audit_req:" + e.request_id, e.provider))
                            conn.execute("""
                                DELETE FROM usage_events WHERE event_id=? AND provider=?
                                AND EXISTS (SELECT 1 FROM usage_events WHERE request_id=? AND provider=? AND runtime LIKE '%_cli')
                            """, ("audit_req:" + e.request_id, e.provider, e.request_id, e.provider))
                if quotas:
                    conn.executemany(
                        _UPSERT_QUOTA_SQL,
                        [
                            (
                                q.provider,
                                q.account_key,
                                q.window_key,
                                q.status,
                                q.used_percent,
                                q.resets_at_epoch,
                                q.observed_at_epoch,
                                q.plan_tier,
                                q.source_path,
                            )
                            for q in quotas
                        ],
                    )
                now_ts = time.time()
                if checkpoint is not None:
                    src_path, ino, next_off, mtime_ns, state_dict = checkpoint
                    conn.execute(
                        """
                        INSERT INTO usage_checkpoints (
                            source_path, inode, last_offset, last_mtime_ns, state_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source_path) DO UPDATE SET
                            inode = excluded.inode,
                            last_offset = excluded.last_offset,
                            last_mtime_ns = excluded.last_mtime_ns,
                            state_json = excluded.state_json,
                            updated_at = excluded.updated_at
                        """,
                        (src_path, int(ino), int(next_off), int(mtime_ns), json.dumps(state_dict), now_ts),
                    )

                rev_row = conn.execute(
                    "SELECT value FROM ledger_meta WHERE key = 'ledger_revision'"
                ).fetchone()
                current_rev = int(rev_row["value"]) if rev_row else 0
                next_rev = current_rev + (1 if (events or quotas or delete_source_before_insert) else 0)
                now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                conn.execute(
                    "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('ledger_revision', ?)",
                    (str(next_rev),),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('indexed_at', ?)",
                    (now_iso,),
                )
                if _inject_error_before_commit:
                    raise RuntimeError("simulated crash before commit")
                conn.execute("COMMIT")
                return next_rev
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def ingest_checkpointed_file(
        self,
        path: Path,
        parser_fn: Callable[[Path, int, dict[str, Any]], ParseBatchResult],
    ) -> bool:
        """Incrementally ingest ``path`` from its stored checkpoint. Returns True if mutated."""
        self.ensure_initialized()
        if not path.exists():
            return False
        try:
            st = path.stat()
        except OSError:
            return False

        src_key = str(path)
        cp = self.get_checkpoint(src_key)
        offset = 0
        state: dict[str, Any] = {}
        delete_prior: Optional[str] = None

        if cp is not None:
            if cp["inode"] == st.st_ino and cp["last_offset"] == st.st_size and cp["last_mtime_ns"] == st.st_mtime_ns:
                return False
            if cp["inode"] != st.st_ino or st.st_size <= cp["last_offset"]:
                # File rotated or truncated: reset checkpoint and clear stale rows from this path
                offset = 0
                state = {}
                delete_prior = src_key
            else:
                offset = cp["last_offset"]
                state = cp["state"]

        batch = parser_fn(path, offset, state)
        if not batch.events and not batch.quotas and batch.next_offset == offset and delete_prior is None:
            return False

        self.commit_batch(
            events=batch.events,
            quotas=batch.quotas,
            checkpoint=(src_key, st.st_ino, batch.next_offset, st.st_mtime_ns, batch.state),
            delete_source_before_insert=delete_prior,
        )
        return bool(batch.events or batch.quotas or delete_prior)

    def ingest_claude_file(
        self,
        path: Path,
        *,
        account_key: str = "default",
        known_youros_sessions: Optional[set[str]] = None,
        registered_projects: Optional[dict[str, tuple[str, str]]] = None,
    ) -> bool:
        return self.ingest_checkpointed_file(
            path,
            lambda p, off, st: parse_claude_transcript_batch(
                p,
                off,
                st,
                account_key=account_key,
                known_youros_sessions=known_youros_sessions,
                registered_projects=registered_projects,
            ),
        )

    def ingest_claude_directory(
        self,
        projects_dir: Path,
        *,
        account_key: str = "default",
        known_youros_sessions: Optional[set[str]] = None,
        registered_projects: Optional[dict[str, tuple[str, str]]] = None,
    ) -> int:
        files = discover_claude_transcript_files(projects_dir)
        mutated = 0
        for jsonl_path, _ in files:
            if self.ingest_claude_file(
                jsonl_path,
                account_key=account_key,
                known_youros_sessions=known_youros_sessions,
                registered_projects=registered_projects,
            ):
                mutated += 1
        return mutated

    def ingest_audit_file_sync(
        self,
        audit_path: Path,
        *,
        default_cwd: Optional[str] = None,
        registered_projects: Optional[dict[str, tuple[str, str]]] = None,
    ) -> bool:
        """Synchronously ingest ``audit.jsonl`` with CLI deduplication indices."""
        self.ensure_initialized()
        if not audit_path.exists():
            return False

        # Load known CLI request_ids and session signatures for High/Medium reconciliation
        conn = self._connect()
        try:
            req_rows = conn.execute(
                "SELECT request_id FROM usage_events WHERE runtime LIKE '%_cli' AND request_id IS NOT NULL"
            ).fetchall()
            cli_req_ids = {str(r["request_id"]) for r in req_rows if r["request_id"]}

            st_rows = conn.execute(
                "SELECT session_id, turn_id, ts_epoch, output_tokens, cache_read_tokens "
                "FROM usage_events WHERE runtime LIKE '%_cli' AND session_id IS NOT NULL"
            ).fetchall()
            cli_sess_turns = {
                (str(r["session_id"]), str(r["turn_id"]))
                for r in st_rows
                if r["session_id"] and r["turn_id"]
            }
            cli_sess_sigs = [
                {
                    "session_id": str(r["session_id"]),
                    "ts_epoch": r["ts_epoch"],
                    "output_tokens": r["output_tokens"],
                    "cache_read_tokens": r["cache_read_tokens"],
                }
                for r in st_rows
            ]
        finally:
            conn.close()

        return self.ingest_checkpointed_file(
            audit_path,
            lambda p, off, st: parse_audit_file_batch(
                p,
                off,
                st,
                default_cwd=default_cwd,
                registered_projects=registered_projects,
                cli_index_by_request_id=cli_req_ids,
                cli_index_by_session_turn=cli_sess_turns,
                cli_index_by_session_sig=cli_sess_sigs,
            ),
        )

    def clear_imported_data(self, *, external_only: bool = False) -> int:
        """Clear imported usage rows and checkpoints without touching original provider logs."""
        self.ensure_initialized()
        with self._writer_lock():
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if external_only:
                    conn.execute("DELETE FROM usage_events WHERE origin = 'external'")
                    conn.execute("DELETE FROM usage_checkpoints WHERE source_path NOT LIKE '%audit.jsonl'")
                else:
                    conn.execute("DELETE FROM usage_events")
                    conn.execute("DELETE FROM usage_checkpoints")
                conn.execute("DELETE FROM usage_quota_snapshots")
                rev_row = conn.execute(
                    "SELECT value FROM ledger_meta WHERE key = 'ledger_revision'"
                ).fetchone()
                next_rev = (int(rev_row["value"]) if rev_row else 0) + 1
                now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                conn.execute(
                    "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('ledger_revision', ?)",
                    (str(next_rev),),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('indexed_at', ?)",
                    (now_iso,),
                )
                conn.execute("COMMIT")
                return next_rev
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def latest_request_epoch(self, runtime: str) -> Optional[float]:
        """When ``runtime`` last completed a model request, or None if never."""
        self.ensure_initialized()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT MAX(ts_epoch) AS latest FROM usage_events "
                "WHERE runtime = ? AND event_kind = 'model_request' AND total_tokens > 0",
                (runtime,),
            ).fetchone()
            return float(row["latest"]) if row and row["latest"] is not None else None
        finally:
            conn.close()

    def count_events(self) -> int:
        self.ensure_initialized()
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS c FROM usage_events").fetchone()
            return int(row["c"]) if row else 0
        finally:
            conn.close()

    def get_quota_snapshots(
        self,
        provider: str,
        *,
        account_key: str = "default",
    ) -> dict[str, dict[str, Any]]:
        self.ensure_initialized()
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT window_key, status, used_percent, resets_at_epoch, observed_at_epoch, plan_tier, source_path "
                "FROM usage_quota_snapshots WHERE provider = ? AND account_key = ?",
                (provider, account_key),
            ).fetchall()
            out: dict[str, dict[str, Any]] = {}
            for r in rows:
                out[str(r["window_key"])] = dict(r)
            return out
        finally:
            conn.close()

    def get_rolling_model_usage(
        self,
        now_epoch: float,
        *,
        local_sources: Optional[dict[str, bool]] = None,
        external_enabled: bool = True,
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Aggregate rolling 5-hour and 7-day model_request counts and tokens per (provider, model)."""
        self.ensure_initialized()
        seven_day_cutoff = float(now_epoch) - 604_800.0
        five_hour_cutoff = float(now_epoch) - 18_000.0

        sources_cfg = local_sources if local_sources is not None else {}
        disabled_external_providers: set[str] = set()
        if external_enabled:
            if not sources_cfg.get("claude_history", True):
                disabled_external_providers.add("claude")
            if not sources_cfg.get("codex_history", True):
                disabled_external_providers.add("codex")
            if not sources_cfg.get("gemini_history", True):
                disabled_external_providers.add("gemini")

        clauses = [
            "ts_epoch IS NOT NULL",
            "ts_epoch >= ?",
            "ts_epoch <= ?",
            "event_kind = 'model_request'",
        ]
        params: list[Any] = [seven_day_cutoff, float(now_epoch)]

        if not external_enabled:
            clauses.append("origin = 'youros'")
        elif disabled_external_providers:
            placeholders = ", ".join("?" for _ in disabled_external_providers)
            clauses.append(f"(origin = 'youros' OR provider NOT IN ({placeholders}))")
            params.extend(sorted(disabled_external_providers))

        sql = (
            "SELECT provider, model, "
            "SUM(CASE WHEN ts_epoch >= ? THEN 1 ELSE 0 END) AS five_hour_requests, "
            "SUM(CASE WHEN ts_epoch >= ? THEN total_tokens ELSE 0 END) AS five_hour_tokens, "
            "COUNT(*) AS seven_day_requests, "
            "SUM(total_tokens) AS seven_day_tokens, "
            "MAX(ts_epoch) AS last_used_epoch "
            f"FROM usage_events WHERE {' AND '.join(clauses)} "
            "GROUP BY provider, model"
        )
        full_params = [five_hour_cutoff, five_hour_cutoff, *params]

        conn = self._connect()
        try:
            rows = conn.execute(sql, full_params).fetchall()
        finally:
            conn.close()

        out: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            prov = str(r["provider"] or "").strip()
            model = str(r["model"] or "").strip()
            if not prov or not model:
                continue
            out[(prov, model)] = {
                "five_hour_requests": int(r["five_hour_requests"] or 0),
                "five_hour_tokens": int(r["five_hour_tokens"] or 0),
                "seven_day_requests": int(r["seven_day_requests"] or 0),
                "seven_day_tokens": int(r["seven_day_tokens"] or 0),
                "last_used_epoch": float(r["last_used_epoch"]),
            }
        return out

    def query_events(
        self,
        *,
        period: Optional[str] = None,
        scope: str = "all",
        provider: Optional[str] = None,
        origin_filter: Optional[str] = None,
        source_paths_filter: Optional[set[str]] = None,
    ) -> list[dict[str, Any]]:
        """Query normalized events matching local-calendar period and scope."""
        self.ensure_initialized()
        clauses: list[str] = []
        params: list[Any] = []

        if scope == "youros":
            clauses.append("origin = 'youros'")
        elif origin_filter:
            clauses.append("origin = ?")
            params.append(origin_filter)
        if provider:
            clauses.append("provider = ?")
            params.append(provider)

        start_dt = local_period_start(period)
        if start_dt is not None:
            clauses.append("ts_epoch IS NOT NULL AND ts_epoch >= ?")
            params.append(start_dt.timestamp())

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM usage_events{where_sql} ORDER BY COALESCE(ts_epoch, 0.0) ASC, event_id ASC"

        conn = self._connect()
        try:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

        if source_paths_filter is not None:
            rows = [r for r in rows if r["source_path"] in source_paths_filter]
        return rows


_default_ledger = UsageLedger()


def get_usage_ledger() -> UsageLedger:
    return _default_ledger


def is_external_usage_import_enabled() -> bool:
    """Return False inside pytest/isolated runs unless explicitly opted in."""
    val = os.environ.get(_EXTERNAL_SCAN_ENV, "").strip().lower()
    if val in ("0", "false", "no", "off"):
        return False
    if val in ("1", "true", "yes", "on"):
        return True
    # Default: disabled under pytest, enabled in normal app runtime
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    return True
