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
import copy
import json
import os
import subprocess
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from fastapi import HTTPException

from models.schemas import TERMINAL_AGENT_STATUSES
from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import damage_notice, load_json
from services.runtime_sessions import _is_pid_alive
from services.youros_paths import youros_home

_ME = uuid.uuid4().hex  # this running copy of yourOS
_LOCK = threading.RLock()
_RECORD = {"id", "started_at", "owner", "owner_pid", "owner_began", "phase", "agents"}
_ENDED = TERMINAL_AGENT_STATUSES | {"timeout"}
_CONFIRMED_ENDED = frozenset({"completed", "failed", "cancelled", "killed", "rate_limited"})

# A finished request is remembered this long, so a late retry gets its answer.
_REMEMBER_REQUESTS = timedelta(days=7)
_MOST_REQUESTS = 500
# An agent with no process number counts as working only while it checks in.
_CHECK_IN = timedelta(minutes=10)


class UnclearLaunch(RuntimeError):
    """An agent may or may not have started. Ask before trying again."""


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


def _check(data: dict) -> None:
    """Raise ValueError unless every part has what the rest of this file needs."""
    for part in ("active", "requests"):
        if not isinstance(data.get(part, {}), dict):
            raise ValueError(f"{part} is not in the expected shape")
    for record in data.get("active", {}).values():
        if not isinstance(record, dict) or not _RECORD <= record.keys():
            raise ValueError("a record is incomplete")
        if "run_id" in record and record["run_id"] is not None and not isinstance(record["run_id"], str):
            raise ValueError("record run_id must be a string or null")
        launches = record["agents"]
        if not isinstance(launches, dict) or not all(
            isinstance(a, dict) and {"name", "state", "at"} <= a.keys() for a in launches.values()
        ):
            raise ValueError("a launch is incomplete")
        for launch in launches.values():
            for opt_key in ("run_id", "step_id", "attempt_id"):
                if opt_key in launch and launch[opt_key] is not None and not isinstance(launch[opt_key], str):
                    raise ValueError(f"launch {opt_key} must be a string or null")
    for request in data.get("requests", {}).values():
        if not isinstance(request, dict) or not {"key", "answer"} <= request.keys():
            raise ValueError("a request is incomplete")


def _process_began(pid: int) -> str:
    """When this process started, to tell it from a later one with its number."""
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=3
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


_began: str = ""


def _i_began() -> str:
    global _began
    _began = _began or _process_began(os.getpid())
    return _began


@contextmanager
def _records(*, save: bool = True) -> Iterator[dict]:
    """Read, change and save as one short step. Never ``await`` inside this."""
    file = path()
    with _LOCK, exclusive_file_lock(file.with_name(f".{file.name}.lock")):
        data = load_json(file, {}, check=_check)
        data.setdefault("active", {})
        data.setdefault("requests", {})
        yield data
        if save:
            atomic_write_json(file, data)


def _agent_state(launch: dict) -> str:
    """ "running", "ended" or "unclear" for one launch."""
    from routers.agents import agent_metadata

    if launch["state"] in ("refused", "ended"):
        return "ended"
    began = _parse(launch["at"])

    def ours(meta: Optional[dict]) -> bool:
        spawned = _parse((meta or {}).get("spawned_at"))
        return bool(spawned and began and spawned >= began)

    meta = agent_metadata.get(launch["name"])
    if not ours(meta):
        meta = None
    if meta is None and launch["state"] == "launching":
        # We stopped before saving the outcome. It may be running under a name
        # with a suffix, but a similar name is not proof, so ask.
        return "unclear"

    # Another copy of yourOS may have started it, so the saved process counts too.
    pid = (meta or {}).get("pid") or launch.get("pid")
    alive = _is_pid_alive(pid)
    status = (meta or {}).get("status")
    if isinstance(pid, int) and not isinstance(pid, bool):
        return "ended" if status == "completed" or not alive else "running"
    if status in _CONFIRMED_ENDED:
        return "ended"
    if status in _ENDED:
        return "unclear"
    seen = _parse((meta or {}).get("last_heartbeat_at")) or _parse((meta or {}).get("spawned_at"))
    return "running" if seen and _now() - seen < _CHECK_IN else "unclear"


def _assess(record: dict) -> tuple[str, list[str]]:
    """("active" | "unclear" | "ended", the agents that make it so)."""
    states = [(launch["name"], _agent_state(launch)) for launch in record["agents"].values()]
    running = [name for name, state in states if state == "running"]
    unclear = [name for name, state in states if state == "unclear"]
    if record["phase"] == "starting":
        if record["owner"] == _ME:
            return "active", running
        pid = record["owner_pid"]
        if pid != os.getpid() and _is_pid_alive(pid):
            began = _process_began(pid)
            if not began or not record["owner_began"]:
                return "unclear", running  # Cannot tell if it is the same copy.
            if began == record["owner_began"]:
                return "active", running
    if running:
        return "active", running
    return ("unclear", unclear) if unclear else ("ended", [])


def _classify_launch_readonly(
    launch: dict[str, Any],
    agent_metadata: dict[str, Any],
    check_pid: Callable[[Any], bool],
) -> tuple[str, Optional[int], Optional[str]]:
    """Return (outcome, pid, meta_status) for read-only inspection.

    Distinguishes:
      - ``"active"``: process is alive or checked in recently without terminal status
      - ``"finished"``: refused before launch or terminal result saved in agent_metadata
      - ``"interrupted"``: PID is gone while agent_metadata has no terminal result saved
      - ``"unclear"``: no PID and no confirmed terminal result
    """
    launch_state = str(launch.get("state") or "")
    if launch_state == "refused":
        return "finished", None, "refused"

    began = _parse(launch.get("at"))
    raw_meta = agent_metadata.get(launch.get("name"))
    meta: Optional[dict[str, Any]] = raw_meta if isinstance(raw_meta, dict) else None
    if meta is not None:
        spawned = _parse(meta.get("spawned_at"))
        if not (spawned and began and spawned >= began):
            meta = None

    pid = (meta or {}).get("pid")
    if pid is None:
        pid = launch.get("pid")
    meta_status = str((meta or {}).get("status") or "").strip().lower() or None

    if meta is None and launch_state == "launching":
        if isinstance(pid, int) and not isinstance(pid, bool):
            return ("active" if bool(check_pid(pid)) else "interrupted"), pid, None
        return "unclear", None, None

    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        if meta_status == "completed":
            return "finished", pid, meta_status
        if bool(check_pid(pid)) and meta_status not in _CONFIRMED_ENDED:
            return "active", pid, meta_status
        if meta_status in _CONFIRMED_ENDED:
            return "finished", pid, meta_status
        # PID is gone while agent_metadata has NO confirmed terminal result saved!
        return "interrupted", pid, meta_status

    if meta_status in _CONFIRMED_ENDED:
        return "finished", None, meta_status
    if launch_state == "ended" and meta is not None:
        return "finished", None, meta_status
    if meta_status in _ENDED:
        return "unclear", None, meta_status

    seen = _parse((meta or {}).get("last_heartbeat_at")) or _parse((meta or {}).get("spawned_at"))
    if seen and _now() - seen < _CHECK_IN:
        return "active", None, meta_status
    return "unclear", None, meta_status


def inspect_start_key(
    key: str,
    *,
    start_records_path: Optional[Path] = None,
    pid_alive_fn: Optional[Callable[[Any], bool]] = None,
) -> dict[str, Any]:
    """Read-only inspection of ``key`` without creating lock files or mutating disk.

    Distinguishes ``"interrupted"`` (PID gone while ``agent_metadata`` has no
    confirmed terminal result saved, or owner died pre-launch) from
    ``"finished"``, ``"active"``, ``"unclear"``, and ``"missing"``.
    """
    from routers.agents import agent_metadata

    sr_file = Path(start_records_path) if start_records_path is not None else path()
    check_pid = pid_alive_fn or _is_pid_alive

    empty_base = {
        "key": key,
        "records_damaged": False,
        "state": "missing",
        "run_id": None,
        "record": None,
        "agents": [],
        "running_agents": [],
        "interrupted_agents": [],
        "finished_agents": [],
        "unclear_agents": [],
    }

    if damage_notice(sr_file) is not None:
        return {**empty_base, "records_damaged": True, "state": "unclear"}

    if not sr_file.exists():
        return empty_base

    try:
        raw_text = sr_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty_base
    except OSError:
        return {**empty_base, "records_damaged": True, "state": "unclear"}

    if not raw_text.strip():
        return empty_base

    try:
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            raise ValueError("start_records root must be a dict")
        _check(parsed)
    except (ValueError, TypeError):
        return {**empty_base, "records_damaged": True, "state": "unclear"}

    record = (parsed.get("active") or {}).get(key)
    if not isinstance(record, dict):
        return empty_base

    inspected_agents: list[dict[str, Any]] = []
    running_agents: list[str] = []
    interrupted_agents: list[str] = []
    finished_agents: list[str] = []
    unclear_agents: list[str] = []

    for launch_id, launch in (record.get("agents") or {}).items():
        if not isinstance(launch, dict):
            continue
        outcome, pid_val, meta_status = _classify_launch_readonly(launch, agent_metadata, check_pid)
        aname = str(launch.get("name") or "")
        entry = {
            "launch_id": launch_id,
            "name": aname,
            "launch_state": launch.get("state"),
            "outcome": outcome,
            "at": launch.get("at"),
            "pid": pid_val,
            "metadata_status": meta_status,
            "run_id": launch.get("run_id") if launch.get("run_id") is not None else record.get("run_id"),
            "step_id": launch.get("step_id"),
            "attempt_id": launch.get("attempt_id"),
        }
        inspected_agents.append(entry)
        if outcome == "active":
            running_agents.append(aname)
        elif outcome == "interrupted":
            interrupted_agents.append(aname)
        elif outcome == "finished":
            finished_agents.append(aname)
        else:
            unclear_agents.append(aname)

    owner_active = False
    prelaunch_interrupted = False
    owner_unclear = False
    if record.get("phase") == "starting":
        if record.get("owner") == _ME:
            owner_active = True
        else:
            owner_pid = record.get("owner_pid")
            if isinstance(owner_pid, int) and owner_pid != os.getpid() and bool(check_pid(owner_pid)):
                began = _process_began(owner_pid)
                if not began or not record.get("owner_began"):
                    owner_unclear = True
                elif began == record.get("owner_began"):
                    owner_active = True
                elif not inspected_agents:
                    prelaunch_interrupted = True
            elif not inspected_agents:
                prelaunch_interrupted = True

    # Launched agents' own outcomes decide the state. A process gone with no
    # saved result is "interrupted" even while its owner is still starting,
    # because a live owner does not bring that agent's work back. The owner's
    # phase only decides when nothing has launched yet; ``owner_starting``
    # still tells callers a live owner may launch more.
    if running_agents:
        overall = "active"
    elif interrupted_agents:
        overall = "interrupted"
    elif unclear_agents or owner_unclear:
        overall = "unclear"
    elif inspected_agents:
        overall = "finished"
    elif owner_active:
        overall = "active"
    elif prelaunch_interrupted:
        overall = "interrupted"
    else:
        overall = "finished"

    return {
        "key": key,
        "records_damaged": False,
        "state": overall,
        "owner_starting": owner_active,
        "run_id": record.get("run_id"),
        "record": copy.deepcopy(record),
        "agents": inspected_agents,
        "running_agents": running_agents,
        "interrupted_agents": interrupted_agents,
        "finished_agents": finished_agents,
        "unclear_agents": unclear_agents,
    }


@dataclass
class Start:
    """One go at starting some work. Always call ``finish`` at the end."""

    key: str
    id: str
    started_at: str
    request_id: Optional[str] = None
    run_id: Optional[str] = None
    _launches: dict[int, str] = field(default_factory=dict)

    def _change(self, change: Callable[[dict], Any]) -> None:
        with _records() as data:
            record = data["active"].get(self.key)
            if record and record["id"] == self.id:
                change(record)

    async def spawn(
        self,
        body: Any,
        *,
        run_id: Optional[str] = None,
        step_id: Optional[str] = None,
        attempt_id: Optional[str] = None,
    ) -> Any:
        """Launch one agent, saving the intent first and the outcome after.

        Raises UnclearLaunch when the agent may have started anyway.
        """
        from routers.agents import active_agents, agent_metadata, spawn_agent

        eff_run_id = run_id or getattr(body, "workflow_run_id", None) or self.run_id
        eff_step_id = step_id or getattr(body, "workflow_step_id", None)
        eff_attempt_id = attempt_id or getattr(body, "attempt_id", None)

        launch_id = self._launches[id(body)] = uuid.uuid4().hex
        launch: dict[str, Any] = {
            "name": body.name,
            "state": "launching",
            "at": _now().isoformat(),
        }
        if eff_run_id is not None:
            launch["run_id"] = str(eff_run_id)
        if eff_step_id is not None:
            launch["step_id"] = str(eff_step_id)
        if eff_attempt_id is not None:
            launch["attempt_id"] = str(eff_attempt_id)

        before = active_agents.get(body.name)
        self._change(lambda r: r["agents"].__setitem__(launch_id, launch))

        def note(state: str) -> None:
            proc = active_agents.get(body.name)
            pid = getattr(proc, "pid", None) if proc is not before else None
            if pid is None:
                pid = (agent_metadata.get(body.name) or {}).get("pid")
            self._change(
                lambda r: r["agents"][launch_id].update(
                    state=state, name=body.name, pid=pid if isinstance(pid, int) else None
                )
            )

        try:
            result = await spawn_agent(body)
        except BaseException as exc:
            proc = active_agents.get(body.name)
            meta = agent_metadata.get(body.name) or {}
            spawned = _parse(meta.get("spawned_at"))
            if (proc is not None and proc is not before) or (
                spawned and spawned >= _parse(launch["at"])
            ):
                note("launched")  # It started, then something else went wrong.
            elif not self._may_have_started(exc):
                note("refused")
            elif isinstance(exc, Exception):
                raise UnclearLaunch(
                    f"yourOS could not tell whether {body.name} started. Check the Agents tab."
                ) from exc
            raise
        note("launched")
        return result

    def ended(self, body: Any) -> None:
        """We watched the agent started with ``body`` end, so it frees the work."""
        launch_id = self._launches[id(body)]
        self._change(lambda r: r["agents"][launch_id].update(state="ended"))

    @staticmethod
    def _may_have_started(exc: BaseException) -> bool:
        """False only for answers that mean the launch was turned down first."""
        if isinstance(exc, FileNotFoundError):
            return False
        if isinstance(exc, HTTPException):
            detail = exc.detail
            if isinstance(detail, dict) and detail.get("error") in (
                "worktree_creation_failed",
                "worktree_creation_exception",
            ):
                return False
            if isinstance(detail, str) and detail.startswith("Claude Code CLI binary not found"):
                return False
            return exc.status_code >= 500 and exc.status_code not in (501, 503)
        return isinstance(exc, (TimeoutError, asyncio.CancelledError))

    def remember(self, answer: dict) -> None:
        """Give this answer to anyone who repeats the same request."""
        if not self.request_id:
            return
        with _records() as data:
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

    def finish(self) -> None:
        """This copy is done starting. Keep the record while agents are working."""
        with _records() as data:
            record = data["active"].get(self.key)
            if record and record["id"] == self.id:
                record["phase"] = "started"
                if _assess(record)[0] == "ended":
                    del data["active"][self.key]


@dataclass
class Claim:
    """What happened when we asked to start. Only "new" may go ahead."""

    kind: str  # new | active | unclear | repeat
    start: Optional[Start] = None
    agents: list[str] = field(default_factory=list)
    answer: Optional[dict] = None


def claim(
    key: str,
    *,
    request_id: Optional[str] = None,
    start_again: bool = False,
    run_id: Optional[str] = None,
) -> Claim:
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
        clean_run_id = str(run_id) if run_id is not None else None
        start = Start(key, uuid.uuid4().hex, _now().isoformat(), request_id, run_id=clean_run_id)
        entry: dict[str, Any] = {
            "id": start.id,
            "started_at": start.started_at,
            "owner": _ME,
            "owner_pid": os.getpid(),
            "owner_began": _i_began(),
            "phase": "starting",
            "agents": {},
        }
        if clean_run_id is not None:
            entry["run_id"] = clean_run_id
        data["active"][key] = entry
        return Claim("new", start=start)


def is_active(key: str) -> bool:
    """True while this work is running, or nobody can say that it ended."""
    with _records(save=False) as data:
        record = data["active"].get(key)
        return bool(record) and _assess(record)[0] != "ended"
