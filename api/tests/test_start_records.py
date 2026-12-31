"""Work starts once, even across a crash or two copies of yourOS."""
import asyncio
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services import start_records as sr


@pytest.fixture
def agents(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    found: dict = {}
    with patch("routers.agents.agent_metadata", found):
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
        data["active"]["plan:x"]["agents"]["a"] = {"id": "1", "state": "launching"}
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


def test_a_different_agent_with_a_similar_name_does_not_count(agents):
    start = sr.claim("plan:x").start
    agents["a-reviewer"] = agents["a-rename"] = {"status": "running", "spawned_at": _now()}
    assert sr._find_agent("a", start.started_at) is None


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
    start.finish({"n": 1})
    assert sr.claim("plan:y", request_id="p1").kind == "new"
    data = json.loads(sr.path().read_text())
    data["requests"]["p1"]["at"] = _now(days=8)
    sr.path().write_text(json.dumps(data))
    sr.claim("plan:z", request_id="p2").start.finish({"n": 2})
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
