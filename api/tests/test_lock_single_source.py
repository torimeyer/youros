"""Coordination locks have ONE source of truth: the kernel daemon (→3200).

What the kernel actually does (ostk 7.7.7, probed in a throwaway project
with its own daemon):

* ``ostk lock --action create`` from the command line writes
  ``.ostk/locks/<name>.lock`` owned by ``cli:<pid>``. That process exits
  at once, so the daemon treats the file as stale: its ``list`` shows it
  as stale (or not at all for names with a slash) and any ``create`` over
  the socket takes it over with ``"reclaimed": true``.
* The command line has no ``list`` action (exit 2).
* The daemon keeps live holds in memory, refuses a second ``create`` with
  a JSON-RPC error (-32602), and appends a ``[ostk:telemetry]`` trailer to
  every text reply.

The backend used to fall back to the command line whenever the socket
was cooling down after any failure, and also after the daemon refused a
take. A lock taken that way was invisible to the daemon's list and could
be taken again by another agent, so two agents both believed they held
the same file. These tests run the real socket client against a small
stand-in daemon that behaves like the probe above, and a stand-in
command line that behaves like the real one.
"""

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.ostk import OstkError, OstkService  # noqa: E402
from services.ostk_socket import OstkSocket, OstkSocketError  # noqa: E402

TRAILER = "\n[ostk:telemetry]"


class FakeKernel:
    """Lock table shaped like the real kernel: daemon memory plus lock files."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}  # name -> live seat (daemon memory)
        self.cli_files: dict[str, str] = {}  # name -> "cli:<pid>" (dead owner)
        self.cli_calls: list[list[str]] = []
        self._seat_counter = 0
        self.server: asyncio.AbstractServer | None = None
        self.writers: list[asyncio.StreamWriter] = []

    # --- daemon side -------------------------------------------------
    def lock_tool(self, seat: str, args: dict) -> tuple[bool, str]:
        action = args.get("action")
        name = args.get("name")
        if action == "list":
            rows = [
                {"lock": n, "state": "held", "holder": h, "ttl_remaining_secs": 600}
                for n, h in self.held.items()
            ]
            rows += [
                {"lock": n, "state": "stale", "holder": o}
                for n, o in self.cli_files.items()
                if "/" not in n  # the real daemon does not look in subfolders
            ]
            return True, json.dumps({"count": len(rows), "locks": rows}, indent=2)
        if action == "create":
            if name in self.held:
                return False, f"lock '{name}' already held"
            reclaimed = self.cli_files.pop(name, None) is not None
            self.held[name] = seat
            body = {"lock": name, "status": "created", "holder": seat}
            if reclaimed:
                body["reclaimed"] = True
            return True, json.dumps(body, indent=2)
        if action == "release":
            self.held.pop(name, None)
            self.cli_files.pop(name, None)
            return True, json.dumps({"lock": name, "status": "released"}, indent=2)
        if action == "status":
            state = "held" if (name in self.held or name in self.cli_files) else "free"
            return True, json.dumps({"lock": name, "state": state}, indent=2)
        return False, f"unknown action {action}"

    async def _serve_client(self, reader, writer) -> None:
        self._seat_counter += 1
        seat = f"seat-{self._seat_counter}"
        self.writers.append(writer)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                msg = json.loads(line)
                if "id" not in msg:
                    continue  # notification
                if msg["method"] == "initialize":
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
                elif msg["method"] == "tools/call" and msg["params"]["name"] == "lock":
                    ok, text = self.lock_tool(seat, msg["params"]["arguments"])
                    if ok:
                        reply = {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {"content": [{"type": "text", "text": text + TRAILER}]},
                        }
                    else:
                        reply = {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32602, "message": text + TRAILER},
                        }
                else:
                    reply = {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32601, "message": "no such tool"},
                    }
                writer.write((json.dumps(reply) + "\n").encode())
                await writer.drain()
        finally:
            writer.close()

    # --- command line side ------------------------------------------
    def cli(self, cmd: list[str]) -> subprocess.CompletedProcess:
        self.cli_calls.append(cmd)
        flags = dict(zip(cmd[2::2], cmd[3::2]))
        action, name = flags.get("--action"), flags.get("--name")

        def done(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(cmd, rc, out, err)

        if action == "create":
            if name in self.held:
                return done(1, err=f"error: lock error: lock {name}: already held by "
                                   f"{self.held[name]} (live daemon, in-memory)")
            if name in self.cli_files:
                return done(1, err=f"error: lock error: lock {name}: already held")
            self.cli_files[name] = "cli:99999"
            return done(0, out=f"+ lock:created {name} (owner cli:99999)")
        if action == "release":
            if name in self.held:
                return done(1, err=f"error: lock error: lock release {name}: held in live "
                                   "daemon memory")
            self.cli_files.pop(name, None)
            return done(0, out=f"+ lock:released {name}")
        return done(2, err=f"error: invalid value '{action}' for '--action <ACTION>'")


@pytest_asyncio.fixture
async def kernel(monkeypatch):
    # Unix socket paths are length-limited on macOS, so keep it short.
    tmpdir = Path(tempfile.mkdtemp(prefix="lk"))
    k = FakeKernel()
    sock_path = tmpdir / "k.sock"
    k.server = await asyncio.start_unix_server(k._serve_client, path=str(sock_path))
    k.socket_path = sock_path

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd[:2] == ["ostk", "lock"]:
            return k.cli(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    try:
        yield k
    finally:
        # Drop any client a failed test left connected, or wait_closed()
        # waits on it forever.
        for w in k.writers:
            w.close()
        k.server.close()
        await asyncio.wait_for(k.server.wait_closed(), timeout=5)
        shutil.rmtree(tmpdir, ignore_errors=True)


def _cooling_down(svc: OstkService) -> None:
    """Put the service in the state left by an earlier, unrelated socket hiccup."""
    svc._socket_available = False
    svc._socket_failed_at = time.monotonic()


@pytest.fixture
def shared_ostk():
    """The app's shared OstkService, pointed at a socket per test.

    conftest strips unexpected instance attributes from it between tests,
    so set them directly and drop them again here (monkeypatch's undo
    would trip over attributes conftest already removed).
    """
    from services.ostk import ostk

    def point_at(socket_path: Path):
        ostk._socket_path = socket_path
        ostk._explicit_socket = None
        return ostk

    yield point_at
    for attr in ("_socket_path", "_explicit_socket", "_socket_failed_at"):
        ostk.__dict__.pop(attr, None)
    ostk._socket_available = None


async def _other_agent_take(kernel: FakeKernel, name: str) -> str:
    """Another agent takes the lock straight through the daemon (its MCP lock tool)."""
    other = OstkSocket(socket_path=kernel.socket_path)
    try:
        return await other.call_tool("lock", {"action": "create", "name": name})
    finally:
        await other.close()


@pytest.mark.asyncio
async def test_lock_taken_during_socket_cooldown_is_held_by_the_kernel(kernel):
    svc = OstkService(socket_path=kernel.socket_path)
    _cooling_down(svc)

    await svc.create_lock("app/src/x.ts")

    assert kernel.cli_calls == [], "lock verbs must never go to the command line table"
    assert kernel.held.get("app/src/x.ts"), "the kernel daemon must hold the lock"

    # Shown from the other way: the daemon's own list has it.
    names = [row["name"] for row in await svc.list_locks()]
    assert names == ["app/src/x.ts"]

    # And a conflicting take by another agent is refused.
    with pytest.raises(OstkSocketError, match="already held"):
        await _other_agent_take(kernel, "app/src/x.ts")
    await svc._get_repo_socket().close()


@pytest.mark.asyncio
async def test_refused_take_is_not_retried_through_the_command_line(kernel):
    await _other_agent_take(kernel, "app/src/x.ts")
    svc = OstkService(socket_path=kernel.socket_path)

    with pytest.raises(OstkError, match="already held"):
        await svc.create_lock("app/src/x.ts")

    assert kernel.cli_calls == []
    # A refusal is an answer, not a broken socket: later calls still use it.
    assert svc._socket_available is not False
    await svc._get_repo_socket().close()


@pytest.mark.asyncio
async def test_list_locks_reads_the_daemon_reply_with_its_trailer(kernel):
    await _other_agent_take(kernel, "deploy")
    svc = OstkService(socket_path=kernel.socket_path)

    locks = await svc.list_locks()

    assert [(row["name"], row["state"]) for row in locks] == [("deploy", "held")]
    await svc._get_repo_socket().close()


@pytest.mark.asyncio
async def test_release_during_cooldown_frees_the_kernel_lock(kernel):
    svc = OstkService(socket_path=kernel.socket_path)
    await svc.create_lock("deploy")
    _cooling_down(svc)

    await svc.release_lock("deploy")

    assert kernel.cli_calls == []
    assert "deploy" not in kernel.held
    await svc._get_repo_socket().close()


@pytest.mark.asyncio
async def test_lock_verbs_fail_loudly_when_the_daemon_is_unreachable(kernel, tmp_path):
    from services.ostk import OstkLockUnavailableError

    svc = OstkService(socket_path=tmp_path / "missing.sock")

    with pytest.raises(OstkLockUnavailableError):
        await svc.create_lock("app/src/x.ts")
    with pytest.raises(OstkLockUnavailableError):
        await svc.release_lock("app/src/x.ts")
    assert kernel.cli_calls == []


@pytest.mark.asyncio
async def test_lock_routes_share_one_table_with_other_agents(kernel, shared_ostk):
    from main import app

    ostk = shared_ostk(kernel.socket_path)
    _cooling_down(ostk)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/agents/locks", json={"name": "app/src/x.ts"})
        assert first.status_code == 200, first.text

        listed = await client.get("/api/agents/locks")
        assert [row["name"] for row in listed.json()["locks"]] == ["app/src/x.ts"]

        second = await client.post("/api/agents/locks", json={"name": "app/src/x.ts"})
        assert second.status_code == 409
        assert "already held" in second.json()["detail"]
        assert "[ostk:telemetry]" not in second.json()["detail"]

        with pytest.raises(OstkSocketError, match="already held"):
            await _other_agent_take(kernel, "app/src/x.ts")

        released = await client.delete("/api/agents/locks/app%2Fsrc%2Fx.ts")
        assert released.status_code == 200, released.text
        assert (await client.get("/api/agents/locks")).json()["locks"] == []

    assert kernel.cli_calls == []
    await ostk._get_repo_socket().close()


@pytest.mark.asyncio
async def test_post_lock_reports_unreachable_daemon_as_503(kernel, shared_ostk, tmp_path):
    from main import app

    shared_ostk(tmp_path / "missing.sock")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/agents/locks", json={"name": "app/src/x.ts"})

    assert resp.status_code == 503
    assert kernel.cli_calls == []
