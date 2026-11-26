"""Watchdog test: subprocess that produces no stdout for too long is killed.

Reproduces the →1042 spawn-hang where claude --print would register and
heartbeat forever without streaming any model output. Before the fix, the
drain loop would wait on p.stdout.read() indefinitely; the heartbeat loop
would dutifully write [heartbeat ts=...] markers every 30s, making the
agent look alive while it was actually wedged.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from routers import agents as agents_mod  # noqa: E402


class _FakeProc:
    """Minimal subprocess.Process stand-in for the drain loop."""

    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdout = self  # acts as the stream too
        self._killed = False

    async def read(self, n: int) -> bytes:
        # Block forever until kill() is called, then return EOF.
        while not self._killed:
            await asyncio.sleep(0.05)
        return b""

    def kill(self) -> None:
        self._killed = True
        self.returncode = -9


@pytest.mark.asyncio
async def test_silent_subprocess_killed_after_limit(tmp_path, monkeypatch):
    """A subprocess that produces no stdout for limit seconds gets killed."""
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.05)
    monkeypatch.setattr(agents_mod, "_STDOUT_SILENCE_LIMIT_SECONDS", 0.2)
    monkeypatch.setattr(agents_mod, "_STDOUT_FIRST_BYTE_LIMIT_SECONDS", 0.2)

    transcript = tmp_path / "transcript.md"
    transcript.write_text("")
    proc = _FakeProc()

    drain_coro = _run_drain_helper(proc, "test-silent-agent", transcript)
    await asyncio.wait_for(drain_coro, timeout=2.0)

    body = transcript.read_text()
    assert "silent for" in body, f"watchdog message missing: {body!r}"
    assert "killing wedged process" in body, f"kill marker missing: {body!r}"
    assert proc._killed, "watchdog did not call proc.kill()"


@pytest.mark.asyncio
async def test_active_subprocess_not_killed(tmp_path, monkeypatch):
    """A subprocess producing stdout regularly is NOT killed by the watchdog."""
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.05)
    monkeypatch.setattr(agents_mod, "_STDOUT_SILENCE_LIMIT_SECONDS", 0.5)

    transcript = tmp_path / "transcript.md"
    transcript.write_text("")
    proc = _ChattyProc(chunks=[b"hello ", b"world\n"], gap_s=0.1)

    drain_coro = _run_drain_helper(proc, "test-active-agent", transcript)
    await asyncio.wait_for(drain_coro, timeout=2.0)

    body = transcript.read_text()
    assert "hello" in body and "world" in body, f"real stdout missing: {body!r}"
    assert "killing wedged process" not in body, f"watchdog falsely fired: {body!r}"
    assert not proc._killed, "watchdog killed an actively-streaming proc"


class _ChattyProc:
    """Subprocess stand-in that emits a few stdout chunks then EOFs."""

    def __init__(self, chunks: list[bytes], gap_s: float) -> None:
        self.returncode: int | None = None
        self.stdout = self
        self._chunks = list(chunks)
        self._gap_s = gap_s
        self._killed = False

    async def read(self, n: int) -> bytes:
        if self._killed:
            return b""
        if not self._chunks:
            self.returncode = 0
            return b""
        await asyncio.sleep(self._gap_s)
        return self._chunks.pop(0)

    def kill(self) -> None:
        self._killed = True
        self.returncode = -9


class _HookOnlyProc:
    """Emits one JSON system/hook event then blocks forever — simulates API hang."""

    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdout = self
        self._sent = False
        self._killed = False

    async def read(self, n: int) -> bytes:
        if self._killed:
            return b""
        if not self._sent:
            self._sent = True
            return b'{"type":"system","subtype":"hook_started","hook_type":"PreToolUse"}\n'
        while not self._killed:
            await asyncio.sleep(0.05)
        return b""

    def kill(self) -> None:
        self._killed = True
        self.returncode = -9


class _PeriodicHookProc:
    """Emits JSON hook events every gap_s forever, never produces model output.

    Simulates a subprocess whose heartbeat hook fires every 30s but whose
    model call never returns.  Before the _first_any_byte_at fix, the
    api-hang watchdog would keep resetting _last_any_byte_at on every hook
    event and never fire.
    """

    def __init__(self, gap_s: float) -> None:
        self.returncode: int | None = None
        self.stdout = self
        self._gap_s = gap_s
        self._killed = False

    async def read(self, n: int) -> bytes:
        if self._killed:
            return b""
        await asyncio.sleep(self._gap_s)
        if self._killed:
            return b""
        return b'{"type":"system","subtype":"heartbeat"}\n'

    def kill(self) -> None:
        self._killed = True
        self.returncode = -9


class _OneThenSilentProc:
    """Emits one chunk then blocks forever — simulates mid-stream stall."""

    def __init__(self, first_chunk: bytes) -> None:
        self.returncode: int | None = None
        self.stdout = self
        self._first_chunk = first_chunk
        self._sent = False
        self._killed = False

    async def read(self, n: int) -> bytes:
        if self._killed:
            return b""
        if not self._sent:
            self._sent = True
            return self._first_chunk
        while not self._killed:
            await asyncio.sleep(0.05)
        return b""

    def kill(self) -> None:
        self._killed = True
        self.returncode = -9


async def _run_drain_helper(proc, name: str, tpath: Path, clock_fn=None) -> None:
    """Invoke the same drain logic spawn_agent uses, isolated for testing.

    Mirrors the three-threshold + stream-json parsing in _drain_stdout,
    including the _open_tool_calls guard introduced for →1570.
    Non-JSON chunks fall through to raw write so existing fake procs work.
    """
    import json as _json
    import time as _time

    _now = clock_fn or _time.monotonic
    _had_any_byte = False
    _had_model_output = False
    _last_any_byte_at = [_now()]
    _first_any_byte_at = [_now()]
    _last_model_output_at = [_now()]
    _open_tool_calls = [0]  # incremented on tool_use, decremented on tool_result
    _MODEL_EVENT_TYPES = frozenset(("text", "tool_use", "tool_result", "thinking"))

    async def _heartbeat_loop() -> None:
        while True:
            await asyncio.sleep(agents_mod._TRANSCRIPT_FLUSH_INTERVAL)
            if proc.returncode is not None:
                break
            now = _now()
            if not _had_any_byte:
                silent_for = now - _last_any_byte_at[0]
                limit = agents_mod._STDOUT_FIRST_BYTE_LIMIT_SECONDS
                hang_kind = "startup (no first byte)"
            elif not _had_model_output:
                silent_for = now - _first_any_byte_at[0]
                limit = agents_mod._STDOUT_API_HANG_LIMIT_SECONDS
                hang_kind = "api-hang (hooks only, no model output)"
            else:
                silent_for = now - _last_model_output_at[0]
                limit = agents_mod._STDOUT_SILENCE_LIMIT_SECONDS
                hang_kind = "mid-stream"
            if silent_for > limit:
                if _open_tool_calls[0] > 0:
                    continue
                try:
                    with open(str(tpath), "a") as fh:
                        fh.write(
                            f"\nAgent '{name}' subprocess silent for "
                            f"{int(silent_for)}s ({hang_kind}) - "
                            f"killing wedged process.\n"
                        )
                    proc.kill()
                except Exception:
                    pass
                break
            try:
                with open(str(tpath), "ab") as _fh:
                    _fh.write(b"\n[heartbeat ts=test]\n")
                    _fh.flush()
            except Exception:
                pass

    hb_task = asyncio.create_task(_heartbeat_loop())
    try:
        with open(str(tpath), "ab") as tfh:
            _json_buf = b""
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                if not _had_any_byte:
                    _first_any_byte_at[0] = _now()
                _had_any_byte = True
                _last_any_byte_at[0] = _now()
                _json_buf += chunk
                while b"\n" in _json_buf:
                    line, _json_buf = _json_buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        event = _json.loads(line.decode("utf-8", errors="replace"))
                        etype = event.get("type")
                        if etype == "text":
                            text = event.get("text", "")
                            if text:
                                _had_model_output = True
                                _last_model_output_at[0] = _now()
                                tfh.write(text.encode("utf-8", errors="replace"))
                                tfh.flush()
                        elif etype in _MODEL_EVENT_TYPES:
                            _had_model_output = True
                            _last_model_output_at[0] = _now()
                            if etype == "tool_use":
                                _open_tool_calls[0] += 1
                            elif etype == "tool_result":
                                _open_tool_calls[0] = max(0, _open_tool_calls[0] - 1)
                        # system/hook events: tracked via _had_any_byte, skip transcript
                    except (ValueError, UnicodeDecodeError):
                        # Non-JSON: write raw (covers plain-text fake procs in tests)
                        tfh.write(line + b"\n")
                        tfh.flush()
                        _had_model_output = True
                        _last_model_output_at[0] = _now()
    finally:
        hb_task.cancel()
        try:
            await hb_task
        except (asyncio.CancelledError, Exception):
            pass


@pytest.mark.asyncio
async def test_startup_hang_killed_at_first_byte_limit(tmp_path, monkeypatch):
    """Subprocess silent before first byte uses the fast startup limit, not the slow general limit."""
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.05)
    monkeypatch.setattr(agents_mod, "_STDOUT_FIRST_BYTE_LIMIT_SECONDS", 0.2)
    monkeypatch.setattr(agents_mod, "_STDOUT_SILENCE_LIMIT_SECONDS", 9999.0)  # would never fire

    transcript = tmp_path / "transcript.md"
    transcript.write_text("")
    proc = _FakeProc()

    drain_coro = _run_drain_helper(proc, "test-startup-hang", transcript)
    await asyncio.wait_for(drain_coro, timeout=2.0)

    body = transcript.read_text()
    assert "killing wedged process" in body, f"watchdog did not fire: {body!r}"
    assert "startup" in body, f"expected startup hang label, got: {body!r}"
    assert proc._killed, "watchdog did not kill the process"


@pytest.mark.asyncio
async def test_mid_stream_silence_uses_general_limit(tmp_path, monkeypatch):
    """A subprocess that emits some content then goes silent uses the slower general limit."""
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.05)
    monkeypatch.setattr(agents_mod, "_STDOUT_FIRST_BYTE_LIMIT_SECONDS", 0.1)  # would fire fast if wrong
    monkeypatch.setattr(agents_mod, "_STDOUT_SILENCE_LIMIT_SECONDS", 0.5)

    transcript = tmp_path / "transcript.md"
    transcript.write_text("")
    # Emit one chunk, then block forever (simulates mid-stream stall)
    proc = _OneThenSilentProc(first_chunk=b"first chunk\n")

    drain_coro = _run_drain_helper(proc, "test-mid-stream", transcript)
    await asyncio.wait_for(drain_coro, timeout=3.0)

    body = transcript.read_text()
    assert "first chunk" in body, f"real stdout missing: {body!r}"
    assert "killing wedged process" in body, f"general watchdog did not fire: {body!r}"
    assert "mid-stream" in body, f"expected mid-stream label, got: {body!r}"
    assert proc._killed


@pytest.mark.asyncio
async def test_api_hang_killed_after_hooks_only(tmp_path, monkeypatch):
    """Subprocess emitting hook events but no model text uses the API-hang limit.

    With stream-json, hook events arrive within 1-2s proving the process is
    alive. If the model never responds, _STDOUT_API_HANG_LIMIT_SECONDS fires
    before the slower mid-stream limit would.
    """
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.05)
    monkeypatch.setattr(agents_mod, "_STDOUT_FIRST_BYTE_LIMIT_SECONDS", 9999.0)
    monkeypatch.setattr(agents_mod, "_STDOUT_API_HANG_LIMIT_SECONDS", 0.3)
    monkeypatch.setattr(agents_mod, "_STDOUT_SILENCE_LIMIT_SECONDS", 9999.0)

    transcript = tmp_path / "transcript.md"
    transcript.write_text("")
    proc = _HookOnlyProc()

    drain_coro = _run_drain_helper(proc, "test-api-hang", transcript)
    await asyncio.wait_for(drain_coro, timeout=3.0)

    body = transcript.read_text()
    assert "killing wedged process" in body, f"api-hang watchdog did not fire: {body!r}"
    assert "api-hang" in body, f"expected api-hang label, got: {body!r}"
    assert proc._killed, "watchdog did not kill the process"


class _ToolWaitProc:
    """Emits one tool_use event then blocks forever — simulates an agent waiting
    for a long-running bash/pytest tool result (the →1570 scenario).

    The subprocess is alive and correct; it just can't produce more stdout
    until the tool_result arrives.
    """

    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdout = self
        self._sent = False
        self._killed = False

    async def read(self, n: int) -> bytes:
        if self._killed:
            return b""
        if not self._sent:
            self._sent = True
            # Flat stream-json tool_use event (matches _run_drain_helper's parser)
            return b'{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"pytest"}}\n'
        while not self._killed:
            await asyncio.sleep(0.05)
        return b""

    def kill(self) -> None:
        self._killed = True
        self.returncode = -9


@pytest.mark.asyncio
async def test_tool_wait_subprocess_not_killed(tmp_path, monkeypatch):
    """Watchdog must NOT kill a subprocess that is waiting for a tool result.

    Regression for →1570: an agent emitted tool_use (starting a 5-min pytest
    run), then was killed after 317s of stdout silence because _open_tool_calls
    was not tracked.  The fix increments _open_tool_calls on tool_use and
    decrements on tool_result, suppressing the Phase-3 kill while a call is
    in-flight.
    """
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.05)
    monkeypatch.setattr(agents_mod, "_STDOUT_SILENCE_LIMIT_SECONDS", 0.2)

    transcript = tmp_path / "transcript.md"
    transcript.write_text("")
    proc = _ToolWaitProc()

    # Run for 0.7s — 3.5× the silence limit; watchdog would fire without the fix
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            _run_drain_helper(proc, "test-tool-wait", transcript),
            timeout=0.7,
        )

    body = transcript.read_text()
    assert "killing wedged process" not in body, (
        f"watchdog incorrectly killed subprocess waiting for tool result: {body!r}"
    )
    assert not proc._killed, "watchdog killed a subprocess that was legitimately waiting for a tool"


@pytest.mark.asyncio
async def test_periodic_hooks_do_not_prevent_api_hang_kill(tmp_path, monkeypatch):
    """A subprocess that emits periodic hook events but no model output is still
    killed after _STDOUT_API_HANG_LIMIT_SECONDS.

    Regression for the _first_any_byte_at fix: before that fix, each hook event
    reset _last_any_byte_at, so silent_for never exceeded the limit and agents
    hung indefinitely while the API call was wedged.
    """
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.05)
    monkeypatch.setattr(agents_mod, "_STDOUT_FIRST_BYTE_LIMIT_SECONDS", 9999.0)
    monkeypatch.setattr(agents_mod, "_STDOUT_API_HANG_LIMIT_SECONDS", 0.3)
    monkeypatch.setattr(agents_mod, "_STDOUT_SILENCE_LIMIT_SECONDS", 9999.0)

    transcript = tmp_path / "transcript.md"
    transcript.write_text("")
    # Hook fires every 0.05s — much faster than the 0.3s limit, so without
    # the fix _last_any_byte_at would reset each tick and the watchdog would
    # never fire.
    proc = _PeriodicHookProc(gap_s=0.05)

    drain_coro = _run_drain_helper(proc, "test-periodic-hooks", transcript)
    await asyncio.wait_for(drain_coro, timeout=3.0)

    body = transcript.read_text()
    assert "killing wedged process" in body, f"watchdog did not fire: {body!r}"
    assert "api-hang" in body, f"expected api-hang label, got: {body!r}"
    assert proc._killed, "watchdog did not kill the process"


def test_default_stdout_silence_limit_is_900s_and_env_overridable(monkeypatch):
    """Item 9 (3119): Phase-3 silence limit defaults to 900s and honors env override."""
    assert agents_mod._STDOUT_SILENCE_LIMIT_SECONDS == 900.0
    monkeypatch.setenv("YOUROS_STDOUT_SILENCE_LIMIT_SECONDS", "1200")
    assert agents_mod._parse_stdout_silence_limit(900.0) == 1200.0
    monkeypatch.setenv("YOUROS_STDOUT_SILENCE_LIMIT_SECONDS", "not-a-number")
    assert agents_mod._parse_stdout_silence_limit(900.0) == 900.0
    monkeypatch.setenv("YOUROS_STDOUT_SILENCE_LIMIT_SECONDS", "-5")
    assert agents_mod._parse_stdout_silence_limit(900.0) == 900.0


@pytest.mark.asyncio
async def test_post_tool_turn_over_5_minutes_is_not_killed(tmp_path, monkeypatch):
    """Item 9 (3119): a 360s post-tool thinking turn (>300s, <900s) must NOT be killed."""
    monkeypatch.setattr(agents_mod, "_TRANSCRIPT_FLUSH_INTERVAL", 0.02)

    clock = [1000.0]

    class _PostToolLongThinkProc:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.stdout = self
            self._step = 0
            self._killed = False

        async def read(self, n: int) -> bytes:
            if self._killed:
                return b""
            if self._step == 0:
                self._step = 1
                return b'{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"ls"}}\n'
            if self._step == 1:
                self._step = 2
                return b'{"type":"tool_result","tool_use_id":"t1","content":"ok"}\n'
            if self._step == 2:
                # Advance fake clock by 360s (6 minutes) after tool_result while
                # _open_tool_calls is 0, simulating a long post-tool thinking turn.
                self._step = 3
                clock[0] += 360.0
                await asyncio.sleep(0.08)
                if self._killed:
                    return b""
                return b'{"type":"text","text":"Finished reasoning after 6 minutes."}\n'
            self.returncode = 0
            return b""

        def kill(self) -> None:
            self._killed = True
            self.returncode = -9

    transcript = tmp_path / "post_tool_think.md"
    transcript.write_text("")
    proc = _PostToolLongThinkProc()

    await asyncio.wait_for(
        _run_drain_helper(proc, "test-post-tool-6min", transcript, clock_fn=lambda: clock[0]),
        timeout=2.0,
    )

    body = transcript.read_text()
    assert not proc._killed, f"watchdog falsely killed 6-min post-tool turn: {body!r}"
    assert "killing wedged process" not in body, body
    assert "Finished reasoning after 6 minutes." in body


def test_nested_subagent_tool_events_do_not_change_open_tool_delta():
    """Item 9 (3119): _extract_drain_stream_chunks counts tool_delta only on top-level events."""
    top_use = {
        "type": "assistant",
        "message": {
            "content": [{"type": "tool_use", "id": "t_top", "name": "Agent"}]
        },
    }
    _, had_model_top_use, delta_top_use = agents_mod._extract_drain_stream_chunks(top_use)
    assert had_model_top_use is True
    assert delta_top_use == 1

    nested_use = {
        "type": "assistant",
        "parent_tool_use_id": "t_top",
        "message": {
            "content": [
                {"type": "text", "text": "Subagent checking file."},
                {"type": "tool_use", "id": "t_nested", "name": "Read"},
            ]
        },
    }
    texts_nested, had_model_nested_use, delta_nested_use = agents_mod._extract_drain_stream_chunks(nested_use)
    assert had_model_nested_use is True
    assert delta_nested_use == 0
    assert any("[subagent: t_top]" in t for t in texts_nested)

    nested_result = {
        "type": "user",
        "parent_tool_use_id": "t_top",
        "message": {
            "content": [{"type": "tool_result", "tool_use_id": "t_nested", "content": "ok"}]
        },
    }
    _, had_model_nested_res, delta_nested_res = agents_mod._extract_drain_stream_chunks(nested_result)
    assert had_model_nested_res is True
    assert delta_nested_res == 0

    nested_flat_result = {
        "type": "tool_result",
        "parent_tool_use_id": "t_top",
        "tool_use_id": "t_nested",
        "content": "ok",
    }
    _, had_model_flat, delta_flat = agents_mod._extract_drain_stream_chunks(nested_flat_result)
    assert had_model_flat is True
    assert delta_flat == 0

    top_result = {
        "type": "user",
        "message": {
            "content": [{"type": "tool_result", "tool_use_id": "t_top", "content": "done"}]
        },
    }
    _, had_model_top_res, delta_top_res = agents_mod._extract_drain_stream_chunks(top_result)
    assert had_model_top_res is True
    assert delta_top_res == -1


@pytest.mark.asyncio
async def test_list_agents_standby_mode_refreshes_snapshot_after_2s_ttl(monkeypatch):
    """Standby mode enforces a 2-second TTL on list_agents snapshot cache."""
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock

    monkeypatch.setenv("YOUROS_STANDBY", "1")
    monkeypatch.setattr(agents_mod, "_STANDBY_SNAPSHOT_TTL_SECONDS", 2.0)

    saved_snapshot = dict(agents_mod._cached_snapshot)
    compute_calls = 0

    async def fake_compute(*args, **kwargs):
        nonlocal compute_calls
        compute_calls += 1
        return {
            "daemon_running": False,
            "status": "ok",
            "agents": [],
            "avg_min_per_dollar": 0.0,
            "computed_at": datetime.now(timezone.utc).isoformat(),
        }

    try:
        agents_mod._cached_snapshot.clear()
        agents_mod._cached_snapshot.update({"agents": [], "computed_at": None, "daemon_running": False})
        monkeypatch.setattr(agents_mod, "_compute_agents_snapshot_async", fake_compute)
        monkeypatch.setattr(agents_mod, "_load_deleted_agents", lambda: set())
        monkeypatch.setattr(agents_mod, "_fill_transcript_bytes", lambda rows: None)

        # Call 1: cold cache -> computes once
        await agents_mod.list_agents(summary=1)
        assert compute_calls == 1

        # Call 2: fresh cache (<2s) -> serves cached snapshot
        await agents_mod.list_agents(summary=1)
        assert compute_calls == 1

        # Simulate 3 seconds elapsed in standby mode -> must recompute
        stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=3)).isoformat()
        agents_mod._cached_snapshot["computed_at"] = stale_ts
        await agents_mod.list_agents(summary=1)
        assert compute_calls == 2
    finally:
        agents_mod._cached_snapshot.clear()
        agents_mod._cached_snapshot.update(saved_snapshot)


@pytest.mark.asyncio
async def test_dead_code_removed_model_event_types_and_transcript_entries(tmp_path):
    """Item 12a-b: unused _MODEL_EVENT_TYPES and transcript 'entries' field are removed."""
    import json as _json
    from unittest.mock import patch

    agents_src = Path(agents_mod.__file__).read_text(encoding="utf-8")
    assert "_MODEL_EVENT_TYPES" not in agents_src, "Unused _MODEL_EVENT_TYPES must be removed"

    jsonl_path = tmp_path / "deadcode-transcript.jsonl"
    jsonl_path.write_text(
        _json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Hello cleanly."}],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    saved_meta = dict(agents_mod.agent_metadata)
    try:
        agents_mod.agent_metadata["test-deadcode-entries"] = {
            "spawned_at": "2026-11-26T01:00:00+00:00",
            "source": "claude-code",
            "transcript_path": str(jsonl_path),
            "transcript_path_source": "caller",
        }
        with patch("config.PROJECT_ROOT", tmp_path):
            (tmp_path / "transcripts").mkdir(parents=True, exist_ok=True)
            res = await agents_mod.get_agent_transcript("test-deadcode-entries")
        assert res["empty"] is False
        assert "Hello cleanly." in res["content"]
        assert "entries" not in res, f"Unused 'entries' field must not be returned: {list(res.keys())}"
    finally:
        agents_mod.agent_metadata.clear()
        agents_mod.agent_metadata.update(saved_meta)
