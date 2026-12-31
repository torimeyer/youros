"""Remember what was started, so the same work never starts twice.

One small file holds a record for each plan or workflow being started or
worked on. The file lock is held only while reading and writing it, never while
tasks are made or agents launch: ``exclusive_file_lock`` blocks the thread it
runs on, so holding it across an ``await`` would freeze the whole app. The same
short lock covers two copies of yourOS overlapping during an update.

A record is only dropped when we know how its work ended. If a launch is
unclear, the answer is to ask, never to start it again.
"""

from __future__ import annotations

import asyncio
import os
import re
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from models.schemas import TERMINAL_AGENT_STATUSES
from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import load_json
from services.runtime_sessions import _is_pid_alive
from services.youros_paths import youros_home

_ME = uuid.uuid4().hex  # this running copy of yourOS
_LOCK = threading.RLock()

# A finished request is remembered this long, so a late retry gets its answer.
_REMEMBER_REQUESTS = timedelta(days=7)
_MOST_REQUESTS = 500
# Another copy of yourOS that has been "starting" for longer than this may be a
# reused process number, so ask instead of trusting it.
_OTHER_COPY_LIMIT = timedelta(minutes=15)


def path() -> Path:
    return youros_home() / "start_records.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@contextmanager
def _records(*, save: bool = True) -> Iterator[dict]:
    """Read, change and save as one short step. Never ``await`` inside this."""
    file = path()
    with _LOCK, exclusive_file_lock(file.with_name(f".{file.name}.lock")):
        data = load_json(file, {})
        data.setdefault("active", {})
        data.setdefault("requests", {})
        yield data
        if save:
            atomic_write_json(file, data)


def _find_agent(name: str, since: str) -> Optional[dict]:
    """The agent this start made, even if spawning added its ``-rxxxx`` suffix."""
    from routers.agents import agent_metadata

    started = _parse(since)
    for found, meta in list(agent_metadata.items()):
        if not re.fullmatch(re.escape(name) + r"(-r[a-z0-9]{4})?", found):
            continue
        spawned = _parse(meta.get("spawned_at"))
        if spawned and started and spawned >= started:
            return meta
    return None


def _agent_state(name: str, since: str) -> Optional[str]:
    """ "running", "ended", or None when there is no trace of it."""
    meta = _find_agent(name, since)
    if meta is None:
        return None
    if meta.get("status") in TERMINAL_AGENT_STATUSES:
        return "ended"
    pid = meta.get("pid")
    return "ended" if isinstance(pid, int) and not _is_pid_alive(pid) else "running"


def _assess(record: dict) -> tuple[str, list[str]]:
    """("active" | "unclear" | "ended", the agents that make it so)."""
    since = record["started_at"]
    running, unclear = [], []
    for asked, agent in record["agents"].items():
        if agent["state"] == "refused":
            continue
        name = agent.get("name") or asked
        state = _agent_state(name, since)
        if state == "running":
            running.append(name)
        elif state is None and agent["state"] == "launching":
            unclear.append(name)
    if record["phase"] == "starting":
        if record["owner"] == _ME:
            return "active", running
        if record["owner_pid"] != os.getpid() and _is_pid_alive(record["owner_pid"]):
            began = _parse(since)
            recent = began is not None and _now() - began < _OTHER_COPY_LIMIT
            return ("active" if recent or running else "unclear"), running
    if running:
        return "active", running
    return ("unclear", unclear) if unclear else ("ended", [])


@dataclass
class Start:
    """One go at starting some work. Always call ``finish`` at the end."""

    key: str
    id: str
    started_at: str
    request_id: Optional[str] = None

    def _change(self, change: Callable[[dict], Any]) -> None:
        with _records() as data:
            record = data["active"].get(self.key)
            if record and record["id"] == self.id:
                change(record)

    def _note(self, asked: str, state: str, name: str) -> None:
        self._change(lambda r: r["agents"][asked].update(state=state, name=name))

    async def spawn(self, body: Any) -> Any:
        """Launch one agent, saving the intent first and the outcome after."""
        from routers.agents import spawn_agent

        asked = body.name
        launch = {"id": uuid.uuid4().hex, "state": "launching"}
        self._change(lambda r: r["agents"].__setitem__(asked, launch))
        try:
            result = await spawn_agent(body)
        except BaseException as exc:
            if _find_agent(body.name, self.started_at) is not None:
                self._note(asked, "launched", body.name)
            elif not isinstance(exc, (TimeoutError, asyncio.CancelledError)):
                self._note(asked, "refused", body.name)
            # Otherwise it may have started. Leave it unclear on purpose.
            raise
        self._note(asked, "launched", body.name)
        return result

    def finish(self, answer: Optional[dict] = None) -> None:
        """This copy is done starting. Keep the record while agents are working."""
        with _records() as data:
            record = data["active"].get(self.key)
            if record and record["id"] == self.id:
                record["phase"] = "started"
                if _assess(record)[0] == "ended":
                    del data["active"][self.key]
            if self.request_id and answer is not None:
                data["requests"][self.request_id] = {
                    "key": self.key,
                    "at": _now().isoformat(),
                    "answer": answer,
                }
                oldest = _now() - _REMEMBER_REQUESTS
                kept = [
                    (rid, r)
                    for rid, r in data["requests"].items()
                    if (_parse(r.get("at")) or oldest) > oldest
                ]
                data["requests"] = dict(kept[-_MOST_REQUESTS:])


@dataclass
class Claim:
    """What happened when we asked to start. Only "new" may go ahead."""

    kind: str  # new | active | unclear | repeat
    start: Optional[Start] = None
    agents: list[str] = field(default_factory=list)
    answer: Optional[dict] = None


def claim(key: str, *, request_id: Optional[str] = None, start_again: bool = False) -> Claim:
    """Ask to start the work called ``key``.

    ``request_id`` marks one press of a button, so a retry gets the first
    answer. ``start_again`` is a person saying to go ahead although yourOS
    cannot tell how the last start ended. It never overrides running work.
    """
    with _records() as data:
        earlier = data["requests"].get(request_id) if request_id else None
        if earlier and earlier["key"] == key:
            return Claim("repeat", answer=earlier["answer"])
        record = data["active"].get(key)
        if record:
            state, agents = _assess(record)
            if state == "active" or (state == "unclear" and not start_again):
                return Claim(state, agents=agents)
        start = Start(key, uuid.uuid4().hex, _now().isoformat(), request_id)
        data["active"][key] = {
            "id": start.id,
            "started_at": start.started_at,
            "owner": _ME,
            "owner_pid": os.getpid(),
            "phase": "starting",
            "agents": {},
        }
        return Claim("new", start=start)


def is_active(key: str) -> bool:
    """True while this work is running, or nobody can say that it ended."""
    with _records(save=False) as data:
        record = data["active"].get(key)
        return bool(record) and _assess(record)[0] != "ended"
