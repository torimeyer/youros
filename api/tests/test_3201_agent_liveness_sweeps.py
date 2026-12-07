"""→3201: live agents were marked stopped early and could not re-register.

Seen 2026-12-06 during the codebase cleanup:

  (a) cleanup-3190, cleanup-3191 and cleanup-3192 could not re-register under
      their own names after an earlier attempt was marked ``stopped``; the
      retries had to invent new names (-retry-1, -r1, ...).
  (b) cleanup-3191-retry-2 was marked ``stopped`` 5 minutes 3 seconds after
      its last heartbeat while it was still working, although the mailbox
      promises agents STALE_AGENT_TIMEOUT_SECONDS (900 s).

Root cause (both symptoms): the background reconcile backstop
(``_reconcile_agents_sync``) used STALE_AGENT_AUTOCOMPLETE_SECONDS (300 s)
as its cutoff, skipped the →2956 evidence standard every other sweep applies,
and wrote ``stopped`` with no ``flagged_by`` sweep marker, so /register and
/heartbeat treated the guess as a final, explicit status and answered 409.

Related holes closed under the same invariant:
  * the list-snapshot sweep demoted heartbeat-contract claude-code rows at
    480 s instead of the 900 s the mailbox promises them;
  * the ghost reaper deleted heartbeat-contract rows 300 s after their last
    heartbeat when no transcript was found;
  * the agent_reaper thread wrote decisions made on old data straight into
    the live table, so a row that completed or heartbeated while the sweep
    was deciding got overwritten with failed / stalled / completed (plan D3).
"""

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import app  # noqa: E402
import routers.agents as ag  # noqa: E402
from routers.agents import (  # noqa: E402
    STALE_AGENT_TIMEOUT_SECONDS,
    STALE_CLAUDE_CODE_SUBAGENT_SECONDS,
    agent_metadata,
)
from lib import agent_reaper  # noqa: E402
from services import ghost_reaper  # noqa: E402


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ago(seconds: int) -> str:
    return (_now() - timedelta(seconds=seconds)).isoformat()


def _dead_pid() -> int:
    import subprocess

    proc = subprocess.Popen(["/usr/bin/true"])
    proc.wait()
    return proc.pid


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    original_metadata = dict(ag.agent_metadata)
    original_active = dict(ag.active_agents)
    ag.agent_metadata.clear()
    ag.active_agents.clear()
    monkeypatch.setattr(ag, "DELETED_AGENTS_PATH", tmp_path / "deleted_agents.json")
    monkeypatch.setattr(ag, "OSTK_DIR", tmp_path)
    monkeypatch.setattr(ag, "_resolve_transcript_source", lambda _n: None)
    ag._reset_transcript_resolver_cache()
    agent_reaper._stall_snapshots.clear()
    # The list endpoint serves a module-level snapshot cache; start and end
    # cold so this file's fixture rows never show up in a later test's list.
    ag._cached_snapshot.update({"agents": [], "computed_at": None})
    yield
    ag._cached_snapshot.update({"agents": [], "computed_at": None})
    ag.agent_metadata.clear()
    ag.agent_metadata.update(original_metadata)
    ag.active_agents.clear()
    ag.active_agents.update(original_active)
    ag._reset_transcript_resolver_cache()
    agent_reaper._stall_snapshots.clear()


def _contract_row(name: str, hb_age: int, **overrides) -> dict:
    """A registration-only cleanup agent that follows the mailbox heartbeat
    contract (it posted a real step), has no spawn pid, and works in an
    isolated workspace, so no transcript resolves for it. Same shape as the
    cleanup-3191-retry-2 row on 2026-12-06."""
    row = {
        "spawned_at": _ago(hb_age + 600),
        "last_heartbeat_at": _ago(hb_age),
        "source": "claude-code",
        "status": "running",
        "budget": "2.0",
        "model": "claude-opus-4-7",
        "current_step": "running the backend test suite",
        "current_step_updated_at": _ago(hb_age),
    }
    row.update(overrides)
    agent_metadata[name] = row
    return row


def _register_body(name: str) -> dict:
    return {
        "name": name,
        "model": "opus",
        "budget": 2.0,
        "task": "→3201 fixture task",
        "source": "claude-code",
    }


async def _post_register(name: str, monkeypatch):
    monkeypatch.setattr(ag, "_link_session_jsonl", lambda *a, **k: True)
    monkeypatch.setattr(ag, "chat_ack_bot", MagicMock())
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("routers.agents.ostk") as mock_ostk, \
             patch("routers.agents._save_agent_state"), \
             patch("routers.agents._save_agent_state_async", new=AsyncMock()):
            mock_ostk._run = AsyncMock(return_value="")
            return await client.post("/api/agents/register", json=_register_body(name))


# ---------------------------------------------------------------------------
# (b) a heartbeat inside the timeout is never stale or stopped
# ---------------------------------------------------------------------------

def test_reconcile_never_stops_agent_inside_heartbeat_timeout():
    """The cleanup-3191-retry-2 incident: last heartbeat 303 s ago, no pid,
    no resolvable transcript. Reconcile stopped it at the 300 s autocomplete
    cutoff. The mailbox promises 900 s."""
    name = "t3201-quiet-inside-timeout"
    _contract_row(name, hb_age=303)

    with patch.object(ag, "_save_agent_state"):
        stopped, _still = ag._reconcile_agents_sync()

    assert name not in stopped
    assert agent_metadata[name]["status"] == "running", (
        "reconcile stopped an agent whose last heartbeat was inside "
        f"STALE_AGENT_TIMEOUT_SECONDS ({STALE_AGENT_TIMEOUT_SECONDS}s)"
    )


def test_reconcile_spares_contract_row_without_death_evidence():
    """Past the timeout, a contract row with no positive death evidence (no
    pid, no resolvable transcript) still stays running, the →2956 standard
    the other sweeps already apply."""
    name = "t3201-quiet-contract-past-timeout"
    _contract_row(name, hb_age=STALE_AGENT_TIMEOUT_SECONDS + 120)

    with patch.object(ag, "_save_agent_state"):
        stopped, _still = ag._reconcile_agents_sync()

    assert name not in stopped
    assert agent_metadata[name]["status"] == "running"


def test_reconcile_still_stops_true_orphans_and_marks_them_revivable():
    """A row that never spoke, silent past the timeout, is still stopped, and
    the stop is stamped as a sweep inference so the agent can reclaim it."""
    name = "t3201-inert-orphan"
    _contract_row(name, hb_age=STALE_AGENT_TIMEOUT_SECONDS + 120)
    del agent_metadata[name]["current_step"]
    del agent_metadata[name]["current_step_updated_at"]

    with patch.object(ag, "_save_agent_state"):
        stopped, _still = ag._reconcile_agents_sync()

    assert name in stopped
    assert agent_metadata[name]["status"] == "stopped"
    assert agent_metadata[name].get("flagged_by") == "stale_sweep", (
        "a reconcile stop is an inference; without the sweep marker the "
        "agent's own re-register and heartbeat get a final 409"
    )


def _idle_transcript(tmp_path, name: str, idle_seconds: int) -> Path:
    """A non-empty log that has not grown for ``idle_seconds``. On
    2026-12-06 the cleanup rows' transcript_path pointed at the PARENT
    session's log, which goes quiet while the parent waits on its agents."""
    import os

    path = tmp_path / f"{name}.jsonl"
    path.write_text('{"type": "assistant"}\n')
    old = (_now() - timedelta(seconds=idle_seconds)).timestamp()
    os.utime(path, (old, old))
    return path


@pytest.mark.asyncio
async def test_snapshot_sweep_gives_contract_rows_the_full_timeout(tmp_path, monkeypatch):
    """The 480 s claude-code demotion is for Agent-tool subagents that never
    heard of the heartbeat contract. A row that posts real steps was promised
    900 s: a step heartbeat 600 s ago is newer proof of life than a log that
    went quiet 1000 s ago, so the row must not be demoted."""
    name = "t3201-contract-600s"
    _contract_row(name, hb_age=600)
    log = _idle_transcript(tmp_path, name, 1000)
    monkeypatch.setattr(ag, "_resolve_transcript_source", lambda _n: log)
    assert 600 > STALE_CLAUDE_CODE_SUBAGENT_SECONDS

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("routers.agents.ostk") as mock_ostk, \
             patch("routers.agents._save_agent_state"), \
             patch("config.PROJECT_ROOT", ag.OSTK_DIR):
            mock_ostk.kernel_ps = AsyncMock(return_value={
                "raw": "no daemon", "daemon_running": False, "agents": []
            })
            mock_ostk.audit_agents = AsyncMock(return_value=[])
            mock_ostk._run = AsyncMock(return_value="")
            resp = await client.get("/api/agents")
            assert resp.status_code == 200

    assert agent_metadata[name]["status"] == "running", (
        "snapshot sweep demoted a heartbeat-contract row inside "
        f"STALE_AGENT_TIMEOUT_SECONDS: {agent_metadata[name]['status']!r}"
    )


def test_idle_autocomplete_spares_contract_row_inside_timeout(tmp_path, monkeypatch):
    """Same signals through the idle auto-complete pass: no pid (death
    unproven), log idle past its 1200 s threshold, but a step heartbeat
    600 s ago. The heartbeat wins."""
    name = "t3201-idle-autocomplete"
    _contract_row(name, hb_age=600)
    log = _idle_transcript(tmp_path, name, 1300)
    monkeypatch.setattr(ag, "_resolve_transcript_source", lambda _n: log)

    with patch.object(ag, "_save_agent_state"), \
         patch.object(ag, "_emit_audit_event"):
        ag._autocomplete_exited_subagents()

    assert agent_metadata[name]["status"] == "running"


def test_reconcile_spares_contract_row_with_idle_log_inside_timeout(tmp_path, monkeypatch):
    name = "t3201-reconcile-idle-log"
    _contract_row(name, hb_age=600)
    log = _idle_transcript(tmp_path, name, 1000)
    monkeypatch.setattr(ag, "_resolve_transcript_source", lambda _n: log)

    with patch.object(ag, "_save_agent_state"):
        stopped, _still = ag._reconcile_agents_sync()

    assert name not in stopped
    assert agent_metadata[name]["status"] == "running"


def test_ghost_reaper_never_deletes_contract_row_inside_timeout(tmp_path):
    """A registration-only contract row with no transcript, 400 s after its
    last heartbeat, was deleted as a ghost at the 300 s cutoff."""
    name = "t3201-ghost-contract"
    registry = {name: _contract_row(name, hb_age=400)}

    victims = ghost_reaper.reap_ghost_agents(registry, tmp_path, _now())

    assert victims == [], (
        "ghost reaper deleted an agent that heartbeated with a real step "
        "inside the heartbeat timeout"
    )


def test_ghost_reaper_contract_timeout_matches_router():
    assert (
        ghost_reaper.CONTRACT_HEARTBEAT_TIMEOUT_SECONDS
        == STALE_AGENT_TIMEOUT_SECONDS
    )


def test_ghost_reaper_still_reaps_silent_rows(tmp_path):
    """Rows that never spoke keep the old 300 s ghost behaviour."""
    name = "t3201-ghost-inert"
    row = _contract_row(name, hb_age=400)
    del row["current_step"]
    del row["current_step_updated_at"]

    victims = ghost_reaper.reap_ghost_agents({name: row}, tmp_path, _now())

    assert victims == [name]


# ---------------------------------------------------------------------------
# (a) re-register of a stopped name succeeds and resets it to running
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reregister_reclaims_reconcile_stopped_row(monkeypatch):
    """Exactly the cleanup-3190 row on disk today: status stopped, reason
    'reconcile: ...', no flagged_by (written before this fix). The agent
    re-registering under its own name must get its row back."""
    name = "t3201-reconcile-stopped"
    agent_metadata[name] = {
        "spawned_at": "2026-12-06T20:20:00+00:00",
        "last_heartbeat_at": "2026-12-06T20:24:14+00:00",
        "source": "claude-code",
        "status": "stopped",
        "terminated_at": "2026-12-06T20:30:10+00:00",
        "terminated_reason": "reconcile: no live process or recent heartbeat",
        "tokens_used": 42,
    }

    resp = await _post_register(name, monkeypatch)

    assert resp.status_code == 200, resp.text
    meta = agent_metadata[name]
    assert meta["status"] == "running"
    assert meta["spawned_at"] == "2026-12-06T20:20:00+00:00"
    assert meta.get("reclaim_count") == 1
    assert "terminated_at" not in meta
    assert "terminated_reason" not in meta


@pytest.mark.asyncio
async def test_reconcile_stop_then_reregister_round_trip(monkeypatch):
    """End to end: reconcile stops a silent orphan, then the agent comes
    back and re-registers under the same name."""
    name = "t3201-round-trip"
    _contract_row(name, hb_age=STALE_AGENT_TIMEOUT_SECONDS + 120)
    del agent_metadata[name]["current_step"]
    del agent_metadata[name]["current_step_updated_at"]
    with patch.object(ag, "_save_agent_state"):
        ag._reconcile_agents_sync()
    assert agent_metadata[name]["status"] == "stopped"

    resp = await _post_register(name, monkeypatch)

    assert resp.status_code == 200, resp.text
    assert agent_metadata[name]["status"] == "running"


@pytest.mark.asyncio
async def test_heartbeat_with_step_revives_legacy_reconcile_stop():
    """A 'stopped' row is only ever written by the reconcile sweep, so it is
    an inference even without the marker; a real step heartbeat revives it."""
    name = "t3201-legacy-stop-heartbeat"
    agent_metadata[name] = {
        "spawned_at": "2026-12-06T22:00:00+00:00",
        "last_heartbeat_at": "2026-12-06T22:03:07+00:00",
        "source": "claude-code",
        "status": "stopped",
        "terminated_at": "2026-12-06T22:08:10+00:00",
        "terminated_reason": "reconcile: no live process or recent heartbeat",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("routers.agents._save_agent_state"), \
             patch("routers.agents._save_agent_state_async", new=AsyncMock()):
            resp = await client.post(
                f"/api/agents/{name}/heartbeat", json={"step": "still testing"}
            )

    assert resp.status_code == 200, resp.text
    assert agent_metadata[name]["status"] == "running"


@pytest.mark.asyncio
async def test_reregister_still_409_after_user_cancel(monkeypatch):
    """The explicit-terminal guard stays: a user cancel is a fact."""
    name = "t3201-user-cancelled"
    agent_metadata[name] = {
        "spawned_at": "2026-12-06T20:00:00+00:00",
        "last_heartbeat_at": "2026-12-06T20:00:05+00:00",
        "source": "claude-code",
        "status": "cancelled",
        "terminated_reason": "user cancelled",
    }

    resp = await _post_register(name, monkeypatch)

    assert resp.status_code == 409, resp.text
    assert agent_metadata[name]["status"] == "cancelled"


# ---------------------------------------------------------------------------
# D3: reaper writes never downgrade a row that moved after its snapshot
# ---------------------------------------------------------------------------

def _run_reaper_sweep(monkeypatch, *, stuck=(), stalled=(), zombies=(), bridge=(),
                      during_detect=None):
    """Run one agent_reaper sweep with the four detectors replaced. The
    ``during_detect`` hook mutates the LIVE table while detection runs, the
    same as a /complete or /heartbeat landing on the event loop while the
    reaper thread is deciding."""

    def _hook():
        if during_detect is not None:
            during_detect()

    def fake_stuck(registry, now, **kw):
        _hook()
        return list(stuck)

    monkeypatch.setattr(agent_reaper, "find_stuck_agents", fake_stuck)
    monkeypatch.setattr(agent_reaper, "detect_stalled_agents",
                        lambda registry, now, **kw: list(stalled))
    monkeypatch.setattr(agent_reaper, "find_zombie_agents",
                        lambda registry, **kw: list(zombies))
    monkeypatch.setattr(agent_reaper, "find_stale_session_bridge_rows",
                        lambda registry, now, **kw: list(bridge))
    monkeypatch.setattr(ag, "_get_transcript_metrics",
                        lambda _n: {"transcript_bytes": 0})
    with patch.object(ag, "_save_agent_state"), \
         patch.object(ag, "_save_agent_state_async", new=AsyncMock()):
        return asyncio.run(agent_reaper._do_sweep())


def test_reaper_never_overwrites_row_completed_during_sweep(monkeypatch):
    name = "t3201-completed-mid-sweep"
    _contract_row(name, hb_age=200, pid=_dead_pid())

    def complete():
        agent_metadata[name]["status"] = "completed"
        agent_metadata[name]["completed_at"] = _now().isoformat()

    _run_reaper_sweep(monkeypatch, stuck=[(name, "stuck: test")],
                      during_detect=complete)

    assert agent_metadata[name]["status"] == "completed", (
        "reaper overwrote an agent that completed while the sweep was deciding"
    )
    assert "last_error" not in agent_metadata[name]


def test_reaper_never_stalls_row_that_heartbeated_during_sweep(monkeypatch):
    name = "t3201-heartbeat-mid-sweep"
    _contract_row(name, hb_age=200)

    def heartbeat():
        agent_metadata[name]["last_heartbeat_at"] = _now().isoformat()

    _run_reaper_sweep(monkeypatch, stalled=[name], during_detect=heartbeat)

    assert agent_metadata[name]["status"] == "running", (
        "reaper marked stalled an agent whose heartbeat is newer than the "
        "reaper's snapshot"
    )


def test_reaper_never_completes_row_that_stepped_during_sweep(monkeypatch):
    name = "t3201-step-mid-sweep"
    _contract_row(name, hb_age=200, pid=_dead_pid())

    def step():
        agent_metadata[name]["current_step_updated_at"] = _now().isoformat()

    _run_reaper_sweep(monkeypatch, zombies=[(name, "pid-exit: test")],
                      during_detect=step)

    assert agent_metadata[name]["status"] == "running"


def test_reaper_detection_reads_a_snapshot_not_the_live_table(monkeypatch):
    """Single owner (plan D3): the detection thread gets its own copy, so it
    never iterates the live dict while the event loop mutates it."""
    name = "t3201-snapshot-owner"
    _contract_row(name, hb_age=10)
    seen = {}

    def fake_stuck(registry, now, **kw):
        seen["is_live"] = registry is agent_metadata
        seen["row_is_live"] = registry.get(name) is agent_metadata.get(name)
        return []

    monkeypatch.setattr(agent_reaper, "find_stuck_agents", fake_stuck)
    monkeypatch.setattr(agent_reaper, "detect_stalled_agents", lambda r, n, **kw: [])
    monkeypatch.setattr(agent_reaper, "find_zombie_agents", lambda r, **kw: [])
    monkeypatch.setattr(agent_reaper, "find_stale_session_bridge_rows",
                        lambda r, n, **kw: [])
    monkeypatch.setattr(ag, "_get_transcript_metrics",
                        lambda _n: {"transcript_bytes": 0})
    with patch.object(ag, "_save_agent_state"), \
         patch.object(ag, "_save_agent_state_async", new=AsyncMock()):
        asyncio.run(agent_reaper._do_sweep())

    assert seen == {"is_live": False, "row_is_live": False}


def test_reaper_still_applies_decisions_on_unchanged_rows(monkeypatch):
    """Positive control: when nothing moved, the reaper's decision lands."""
    name = "t3201-unchanged-stuck"
    _contract_row(name, hb_age=200, pid=_dead_pid())

    n = _run_reaper_sweep(monkeypatch, stuck=[(name, "stuck: test")])

    assert n == 1
    assert agent_metadata[name]["status"] == "failed"
    assert agent_metadata[name]["last_error"] == "stuck: test"
