"""Work starts once, even across a crash or two copies of yourOS."""
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from services import start_records as sr


@pytest.fixture
def agents(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    found: dict = {}
    with patch("routers.agents.agent_metadata", found), patch("routers.agents.active_agents", {}):
        yield found


def _now(**ago):
    return (datetime.now(timezone.utc) - timedelta(**ago)).isoformat()


async def _launch(start, name, agents, *, meta=None, error=None, final=None):
    async def fake(body):
        if meta is not None:
            agents[final or name] = {"spawned_at": _now(), **meta}
        if final:
            body.name = final
        if error:
            raise error
        return {}

    with patch("routers.agents.spawn_agent", new=fake):
        return await start.spawn(SimpleNamespace(name=name))


def _crash():
    """yourOS stops: a new copy, with a new process, reads the same file."""
    data = json.loads(sr.path().read_text())
    for record in data["active"].values():
        record["owner"], record["owner_pid"] = "gone", 2**22 + 1
    sr.path().write_text(json.dumps(data))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "meta,kind",
    [({"status": "running"}, "active"), ({"status": "completed"}, "new"), (None, "unclear")],
)
async def test_after_a_stop_between_launching_and_saving_it_checks_first(agents, meta, kind):
    start = sr.claim("plan:x").start
    with pytest.raises(asyncio.CancelledError):
        await _launch(start, "a", agents, meta=meta, error=asyncio.CancelledError())
    if meta:  # the launch worked but its result was never saved
        data = json.loads(sr.path().read_text())
        next(iter(data["active"]["plan:x"]["agents"].values()))["state"] = "launching"
        sr.path().write_text(json.dumps(data))
    _crash()
    assert sr.claim("plan:x").kind == kind


@pytest.mark.asyncio
async def test_a_stop_before_anything_launched_can_simply_be_started(agents):
    sr.claim("plan:x")
    _crash()
    assert sr.claim("plan:x").kind == "new"


@pytest.mark.asyncio
async def test_an_agent_that_got_a_suffix_is_still_recognised(agents):
    start = sr.claim("plan:x").start
    await _launch(start, "a", agents, meta={"status": "running"}, final="a-r1b2c")
    start.finish()
    claim = sr.claim("plan:x")
    assert (claim.kind, claim.agents) == ("active", ["a-r1b2c"])


@pytest.mark.asyncio
async def test_an_agent_with_a_similar_name_is_never_proof_that_ours_ended(agents):
    start = sr.claim("plan:x").start
    with pytest.raises(sr.UnclearLaunch):
        await _launch(start, "api", agents, error=TimeoutError())
    agents["api-retry"] = {"status": "completed", "spawned_at": _now()}
    agents["api-reviewer"] = {"status": "running", "spawned_at": _now(), "pid": os.getpid()}
    start.finish()
    assert sr.claim("plan:x").kind == "unclear"


@pytest.mark.asyncio
async def test_an_agent_whose_process_is_gone_no_longer_holds_the_plan(agents):
    start = sr.claim("plan:x").start
    await _launch(start, "a", agents, meta={"status": "running", "pid": 2**22 + 1})
    start.finish()
    assert sr.claim("plan:x").kind == "new"


@pytest.mark.asyncio
async def test_an_error_after_the_agent_started_still_counts_as_started(agents):
    start = sr.claim("plan:x").start
    with pytest.raises(ValueError):
        await _launch(start, "a", agents, meta={"status": "running"}, error=ValueError("late"))
    start.finish()
    assert sr.claim("plan:x").kind == "active"


def test_start_again_only_overrides_an_unclear_start(agents):
    sr.claim("plan:x")
    assert sr.claim("plan:x", start_again=True).kind == "active"


def test_old_requests_are_forgotten_and_ids_do_not_cross_plans(agents):
    start = sr.claim("plan:x", request_id="p1").start
    start.remember({"n": 1})
    start.finish()
    assert sr.claim("plan:y", request_id="p1").kind == "new"
    data = json.loads(sr.path().read_text())
    data["requests"]["p1"]["at"] = _now(days=8)
    sr.path().write_text(json.dumps(data))
    sr.claim("plan:z", request_id="p2").start.remember({"n": 2})
    assert list(json.loads(sr.path().read_text())["requests"]) == ["p2"]


def test_two_separate_copies_of_youros_cannot_both_start_a_plan(agents, tmp_path):
    script = (
        "import sys, time; from services import start_records as s\n"
        "print(s.claim('plan:x').kind, flush=True); time.sleep(float(sys.argv[1]))"
    )
    cwd = str(__import__("pathlib").Path(__file__).resolve().parent.parent)
    copies = [
        subprocess.Popen([sys.executable, "-c", script, "4"], cwd=cwd, stdout=subprocess.PIPE, text=True)
        for _ in range(3)
    ]
    kinds = sorted(c.stdout.readline().strip() for c in copies)
    for c in copies:
        c.kill()
        c.wait()
    assert kinds == ["active", "active", "new"]


@pytest.mark.asyncio
@pytest.mark.parametrize("alive,kind", [(True, "active"), (False, "new")])
async def test_another_copy_sees_agents_it_never_started(agents, alive, kind):
    """The second copy has no row for the agent, only the saved process."""
    start = sr.claim("plan:x").start
    pid = os.getpid() if alive else 2**22 + 1
    await _launch(start, "a", agents, meta={"status": "running", "pid": pid})
    start.finish()
    agents.clear()
    assert sr.claim("plan:x").kind == kind


@pytest.mark.asyncio
async def test_a_started_agent_nobody_can_find_is_asked_about(agents):
    start = sr.claim("plan:x").start
    await _launch(start, "a", agents)
    start.finish()
    assert sr.claim("plan:x").kind == "unclear"
    assert sr.claim("plan:x", start_again=True).kind == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,kind", [(400, "new"), (409, "new"), (501, "new"), (503, "new"), (500, "unclear")]
)
async def test_only_a_clear_refusal_frees_the_plan(agents, status, kind):
    start = sr.claim("plan:x").start
    with pytest.raises((HTTPException, sr.UnclearLaunch)):
        await _launch(start, "a", agents, error=HTTPException(status, "x"))
    start.finish()
    assert sr.claim("plan:x").kind == kind


@pytest.mark.asyncio
async def test_an_error_turned_into_a_refusal_after_the_process_started(agents):
    """spawn_agent reports any late error as a 400, even with a live process."""
    from routers import agents as agents_mod

    start = sr.claim("plan:x").start

    async def fake(body):
        agents_mod.active_agents[body.name] = SimpleNamespace(pid=os.getpid(), returncode=None)
        raise HTTPException(400, "OSError: late")

    with patch("routers.agents.spawn_agent", new=fake), pytest.raises(HTTPException):
        await start.spawn(SimpleNamespace(name="a"))
    start.finish()
    assert sr.claim("plan:x").kind == "active"


@pytest.mark.asyncio
async def test_an_agent_with_no_process_number_cannot_block_a_plan_forever(agents):
    start = sr.claim("plan:x").start
    await _launch(start, "a", agents, meta={"status": "running"})
    start.finish()
    assert sr.claim("plan:x").kind == "active"
    later = datetime.now(timezone.utc) + timedelta(minutes=11)
    with patch.object(sr, "_now", lambda: later):
        assert sr.claim("plan:x").kind == "unclear"
        assert sr.claim("plan:x", start_again=True).kind == "new"


@pytest.mark.asyncio
async def test_a_step_that_reuses_a_name_is_not_mistaken_for_the_earlier_one(agents):
    start = sr.claim("workflow:x").start
    await _launch(start, "builder", agents, meta={"status": "completed"})
    with pytest.raises(sr.UnclearLaunch):
        await _launch(start, "builder", agents, error=TimeoutError())
    start.finish()
    assert sr.claim("workflow:x").kind == "unclear"


def test_a_long_start_in_another_copy_still_counts_and_a_reused_number_does_not(agents):
    sr.claim("workflow:x")
    data = json.loads(sr.path().read_text())
    record = data["active"]["workflow:x"]
    record["owner"], record["owner_pid"] = "other", os.getppid()
    record["owner_began"] = sr._process_began(os.getppid())
    record["started_at"] = _now(hours=5)
    sr.path().write_text(json.dumps(data))
    assert sr.claim("workflow:x", start_again=True).kind == "active"
    record["owner_began"] = "a different process"
    sr.path().write_text(json.dumps(data))
    assert sr.claim("workflow:x").kind == "new"


def test_records_in_the_wrong_shape_count_as_damaged(agents):
    from services.damaged_files import DamagedFileError

    sr.path().write_text('{"active": []}')
    with pytest.raises(DamagedFileError):
        sr.claim("plan:x")


def test_an_unfinished_record_counts_as_damaged_instead_of_crashing(agents):
    from services.damaged_files import DamagedFileError

    sr.claim("plan:x")
    data = json.loads(sr.path().read_text())
    del data["active"]["plan:x"]["owner_began"]
    sr.path().write_text(json.dumps(data))
    with pytest.raises(DamagedFileError):
        sr.claim("plan:x")


def test_when_the_other_copy_cannot_be_identified_it_asks(agents):
    sr.claim("plan:x")
    data = json.loads(sr.path().read_text())
    data["active"]["plan:x"].update(owner="other", owner_pid=os.getppid())
    sr.path().write_text(json.dumps(data))
    with patch.object(sr, "_process_began", return_value=""):
        assert sr.claim("plan:x").kind == "unclear"


@pytest.mark.asyncio
async def test_one_step_ending_does_not_free_another_with_the_same_name(agents):
    start = sr.claim("workflow:x").start
    with pytest.raises(sr.UnclearLaunch):
        await _launch(start, "builder", agents, error=TimeoutError())
    second = SimpleNamespace(name="builder")
    with patch("routers.agents.spawn_agent", new=lambda body: asyncio.sleep(0)):
        await start.spawn(second)
    start.ended(second)
    start.finish()
    assert sr.claim("workflow:x").kind == "unclear"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,expected_exc,expected_kind",
    [
        (
            HTTPException(500, detail={"error": "worktree_creation_failed", "message": "git worktree add failed"}),
            HTTPException,
            "new",
        ),
        (
            HTTPException(500, detail={"error": "worktree_creation_exception", "message": "disk full"}),
            HTTPException,
            "new",
        ),
        (
            HTTPException(500, detail="Claude Code CLI binary not found on PATH"),
            HTTPException,
            "new",
        ),
        (
            FileNotFoundError("No such file or directory: 'claude'"),
            FileNotFoundError,
            "new",
        ),
        (
            HTTPException(500, detail="ostk run failed: timed out"),
            sr.UnclearLaunch,
            "unclear",
        ),
    ],
)
async def test_deterministic_pre_launch_errors_free_the_plan_while_unknown_500_asks(
    agents, error, expected_exc, expected_kind
):
    start = sr.claim("plan:x").start
    with pytest.raises(expected_exc):
        await _launch(start, "a", agents, error=error)
    start.finish()
    assert sr.claim("plan:x").kind == expected_kind


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["terminated_stale", "abandoned", "completed_timeout", "stopped"])
async def test_sweep_and_restart_statuses_ask_first_without_a_pid_but_free_dead_pid(agents, status):
    # Without an OS PID, sweep/restart guesses are not proof of exit: ask first,
    # both immediately after a restart (abandoned) and past the check-in window.
    start = sr.claim("plan:no-pid").start
    await _launch(start, "a", agents, meta={"status": status})
    start.finish()
    assert sr.claim("plan:no-pid").kind == "unclear"
    later = datetime.now(timezone.utc) + timedelta(minutes=16)
    with patch.object(sr, "_now", lambda: later):
        assert sr.claim("plan:no-pid").kind == "unclear"
        assert sr.claim("plan:no-pid", start_again=True).kind == "new"

    # With a dead integer PID, the OS confirmed exit so no prompt is needed.
    agents.clear()
    start_pid = sr.claim("plan:dead-pid").start
    await _launch(start_pid, "b", agents, meta={"status": status, "pid": 999999})
    start_pid.finish()
    assert sr.claim("plan:dead-pid").kind == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "failed", "cancelled", "killed", "rate_limited"])
async def test_confirmed_terminal_statuses_free_the_plan_without_a_pid(agents, status):
    start = sr.claim("plan:x").start
    await _launch(start, "a", agents, meta={"status": status})
    start.finish()
    assert sr.claim("plan:x").kind == "new"

