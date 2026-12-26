"""Tests for the token_metrics chat-turn recorder.

These lock in the contract that wires myOS chat token usage into ostk
self-measurement: every recorded turn must land in
``<project>/.ostk/metrics.jsonl`` as a ``chat_turn`` event with the
fields the Rust ``ostk metrics`` aggregator reads. If this contract
breaks, ``ostk metrics`` will silently report zero again, which is
exactly the failure mode that prompted this work.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from services import token_metrics


@pytest.fixture
def metrics_file(tmp_path: Path) -> Path:
    """Redirect token_metrics writes into a tmp metrics.jsonl."""
    sf = tmp_path / ".ostk" / "metrics.jsonl"
    with patch.object(token_metrics, "_METRICS_PATH", sf):
        yield sf


def _read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_record_chat_turn_writes_event(metrics_file: Path):
    token_metrics.record_chat_turn(
        model="claude-sonnet-4-20250514",
        input_tokens=1000,
        output_tokens=200,
        has_ostk_boot=True,
        boot_context_bytes=800,
        backend="anthropic_api",
    )
    events = _read_events(metrics_file)
    assert len(events) == 1
    e = events[0]
    assert e["event"] == "chat_turn"
    assert e["model"] == "claude-sonnet-4-20250514"
    assert e["input_tokens"] == 1000
    assert e["output_tokens"] == 200
    assert e["has_ostk_boot"] is True
    assert e["boot_context_bytes"] == 800
    assert e["backend"] == "anthropic_api"
    assert "ts" in e and e["ts"].endswith("Z")


def test_record_chat_turn_appends(metrics_file: Path):
    for i in range(3):
        token_metrics.record_chat_turn(
            model="claude-sonnet-4-20250514",
            input_tokens=100 + i,
            output_tokens=50,
            has_ostk_boot=(i % 2 == 0),
        )
    events = _read_events(metrics_file)
    assert len(events) == 3
    assert [e["input_tokens"] for e in events] == [100, 101, 102]
    assert [e["has_ostk_boot"] for e in events] == [True, False, True]


def test_record_chat_turn_skips_zero_usage(metrics_file: Path):
    """If both token counts are zero (failed/empty turn), do not pollute the file."""
    token_metrics.record_chat_turn(
        model="claude-sonnet-4-20250514",
        input_tokens=0,
        output_tokens=0,
        has_ostk_boot=True,
    )
    assert _read_events(metrics_file) == []


def test_safe_record_swallows_exceptions(metrics_file: Path):
    """A broken recorder must never raise into the chat handler."""
    with patch.object(token_metrics, "record_chat_turn", side_effect=RuntimeError("boom")), \
         patch.object(token_metrics, "maybe_record_compression", return_value=None):
        token_metrics.safe_record_chat_turn(
            model="x",
            input_tokens=1,
            output_tokens=1,
            has_ostk_boot=False,
        )
    assert not metrics_file.exists()




def test_record_chat_turn_writes_cache_fields(metrics_file: Path):
    """Cache fields must be written to metrics.jsonl so the savings
    computation can calculate conversation_cache_pct."""
    token_metrics.record_chat_turn(
        model="claude-sonnet-4-20250514",
        input_tokens=5000,
        output_tokens=300,
        has_ostk_boot=True,
        boot_context_bytes=400,
        backend="anthropic_api",
        cache_creation_input_tokens=2000,
        cache_read_input_tokens=3000,
    )
    events = _read_events(metrics_file)
    assert len(events) == 1
    e = events[0]
    assert e["cache_creation_input_tokens"] == 2000
    assert e["cache_read_input_tokens"] == 3000


def test_record_chat_turn_cache_fields_default_zero(metrics_file: Path):
    """When cache kwargs are omitted, fields should still appear as 0."""
    token_metrics.record_chat_turn(
        model="claude-sonnet-4-20250514",
        input_tokens=1000,
        output_tokens=200,
        has_ostk_boot=False,
    )
    events = _read_events(metrics_file)
    assert len(events) == 1
    e = events[0]
    assert e["cache_creation_input_tokens"] == 0
    assert e["cache_read_input_tokens"] == 0

def test_metrics_file_lives_under_project_dot_ostk():
    """The recorder must write to the same path the Rust `ostk metrics` reads.

    If anyone moves _METRICS_PATH, ostk metrics will stop seeing chat data.
    The Rust read path is ``<project>/.ostk/metrics.jsonl``.
    """
    p = token_metrics._METRICS_PATH
    assert p.name == "metrics.jsonl"
    assert p.parent.name == ".ostk"


# ---------------------------------------------------------------------------
# Disk-cache persistence tests (→29 wedge fix)
# ---------------------------------------------------------------------------

def _make_metrics_line(cache_read: int = 0, cache_create: int = 0, input_tok: int = 0) -> str:
    return json.dumps({
        "event": "chat_turn",
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_create,
        "input_tokens": input_tok,
    }) + "\n"


def test_disk_cache_skips_full_scan_on_cold_start(tmp_path: Path):
    """On a cold in-memory start, _load_metrics_disk_cache should restore the
    persisted tuple so _compute_conv_totals_incremental does a cheap tail-read
    instead of a 4+ second full scan of the 500 MB+ metrics.jsonl (→29 fix).
    """
    metrics_file = tmp_path / ".ostk" / "metrics.jsonl"
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    disk_cache_file = tmp_path / ".ostk" / "metrics_totals_cache.json"

    # Write 3 known lines to metrics.jsonl
    metrics_file.write_text(
        _make_metrics_line(cache_read=100, cache_create=200, input_tok=300)
        + _make_metrics_line(cache_read=10, cache_create=20, input_tok=30)
        + _make_metrics_line(cache_read=1, cache_create=2, input_tok=3)
    )
    st = metrics_file.stat()

    # Pre-populate the disk cache to the full file size with known totals
    disk_cache_file.write_text(json.dumps({
        "file_size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "inode": st.st_ino,
        "cache_read": 111,
        "cache_create": 222,
        "total_input": 333,
    }))

    # Patch paths and reset in-memory cache (simulates cold start)
    with (
        patch.object(token_metrics, "_METRICS_PATH", metrics_file),
        patch.object(token_metrics, "_METRICS_DISK_CACHE_PATH", disk_cache_file),
        patch.object(token_metrics, "_METRICS_TOTALS_CACHE", None),
    ):
        result = token_metrics._compute_conv_totals_incremental()

    # Should return the disk-cached totals (no re-scan)
    assert result == (111, 222, 333)


def test_disk_cache_written_after_full_scan(tmp_path: Path):
    """After a full re-read, _save_metrics_disk_cache should persist the totals
    so the NEXT cold start uses the fast tail-read path.
    """
    metrics_file = tmp_path / ".ostk" / "metrics.jsonl"
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    disk_cache_file = tmp_path / ".ostk" / "metrics_totals_cache.json"

    metrics_file.write_text(
        _make_metrics_line(cache_read=50, cache_create=60, input_tok=70)
    )

    with (
        patch.object(token_metrics, "_METRICS_PATH", metrics_file),
        patch.object(token_metrics, "_METRICS_DISK_CACHE_PATH", disk_cache_file),
        patch.object(token_metrics, "_METRICS_TOTALS_CACHE", None),
    ):
        result = token_metrics._compute_conv_totals_incremental()

    assert result == (50, 60, 70)
    assert disk_cache_file.exists(), "disk cache must be written after full scan"
    data = json.loads(disk_cache_file.read_text())
    assert data["cache_read"] == 50
    assert data["cache_create"] == 60
    assert data["total_input"] == 70
