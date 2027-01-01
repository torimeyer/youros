"""Tests for mandatory lock-on-spawn on POST /api/agents/spawn.

Covers the contract added for the path-lock hardening pass:
  * edit-capable spawns without a ``locks`` field return HTTP 400
  * edit-capable spawns with an empty ``locks`` list return HTTP 400
  * read-only spawns may pass ``locks: ["*"]`` and are accepted
  * two spawns whose locks overlap: the second returns HTTP 409 and
    the response body names the contending spawn id
  * a lock is released when the subprocess exits (drain_stderr path)
  * a lock is released when the subprocess raises (exception path)

The subprocess and fork subprocess are stubbed so the tests do not
actually run ``claude --print`` or ``git worktree add``. The doubles
mirror the helpers in ``test_spawn_worktree_fork.py`` so this file
stays readable in isolation.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient


# ---------------------------------------------------------------------------
# Shared subprocess doubles (copied from test_spawn_worktree_fork.py so the
# two suites stay independent).
# ---------------------------------------------------------------------------


class _FakeStdin:
    def __init__(self) -> None:
        self._closed = False

    def write(self, data: bytes) -> None:  # noqa: D401
        pass

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self._closed = True

    def is_closing(self) -> bool:
        return self._closed

    def can_write_eof(self) -> bool:
        return True

    def write_eof(self) -> None:
        self._closed = True


class _FakeStderr:
    async def read(self, _n: int) -> bytes:
        return b""


class _FakeProc:
    pid = 525252
    returncode = 0

    def __init__(self) -> None:
        self.stdin = _FakeStdin()
        self.stderr = _FakeStderr()

    async def wait(self) -> int:
        return 0

    async def communicate(self):
        return (b"", b"")


class _FakeForkProc:
    def __init__(self, returncode: int = 0, stderr: bytes = b"") -> None:
        self.returncode = returncode
        self._stderr = stderr

    async def communicate(self):
        return (b"", self._stderr)


def _install_spawn_doubles(monkeypatch, fork_returncode: int = 0):
    """Stub out git worktree add + claude --print + the stderr drain task."""
    from routers import agents as agents_module

    calls: dict[str, Any] = {"exec": [], "fork_called": False}

    async def _fake_create_subprocess_exec(*args, **kwargs):
        calls["exec"].append((args, kwargs))
        if args and args[0] == "git" and "worktree" in args[:4]:
            calls["fork_called"] = True
            return _FakeForkProc(returncode=fork_returncode)
        return _FakeProc()

    async def _noop_run(*args, **kwargs):
        return ""

    monkeypatch.setattr(
        agents_module.asyncio,
        "create_subprocess_exec",
        _fake_create_subprocess_exec,
    )
    monkeypatch.setattr(agents_module.ostk, "_run", _noop_run)

    real_create_task = agents_module.asyncio.create_task

    def _maybe_noop_create_task(coro, *a, **kw):
        name = getattr(coro, "__name__", "") or getattr(
            getattr(coro, "cr_code", None), "co_name", ""
        )
        if name.startswith("_drain_stderr"):
            # Run the drain synchronously so the lock-release side
            # effect lands before the test observes the registry.
            try:
                import asyncio as _asyncio
                _asyncio.get_event_loop().create_task(coro)
            except Exception:
                coro.close()

            class _Dummy:
                def cancel(self) -> None:
                    return None

                def done(self) -> bool:
                    return True

            return _Dummy()
        return real_create_task(coro, *a, **kw)

    monkeypatch.setattr(
        agents_module.asyncio, "create_task", _maybe_noop_create_task
    )
    return calls


def _reset_registry():
    """Clear the process-wide spawn-lock registry so tests don't leak."""
    from services.spawn_isolation import _reset_spawn_lock_registry_for_tests
    _reset_spawn_lock_registry_for_tests()


# ---------------------------------------------------------------------------
# 1. Edit spawn without locks -> 400
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_edit_spawn_without_locks_returns_400(monkeypatch):
    from main import app
    from routers.agents import active_agents, agent_metadata

    _install_spawn_doubles(monkeypatch)
    _reset_registry()
    agent_name = "locks-edit-missing"
    agent_metadata.pop(agent_name, None)
    active_agents.pop(agent_name, None)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": agent_name,
                    # "fix" is a code-edit verb; decide_isolation picks
                    # "worktree" which triggers the locks requirement.
                    "prompt": "fix the broken login handler",
                    "model": "sonnet",
                    "budget": 2.0,
                    # No locks field at all.
                },
            )
        assert resp.status_code == 400, resp.text
        body = resp.json()
        # The error must mention the field name so the caller knows
        # what to add. FastAPI wraps the detail under "detail".
        assert "locks" in str(body).lower()
    finally:
        agent_metadata.pop(agent_name, None)
        active_agents.pop(agent_name, None)
        _reset_registry()


# ---------------------------------------------------------------------------
# 2. Edit spawn with empty locks -> 400
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_edit_spawn_with_empty_locks_returns_400(monkeypatch):
    from main import app
    from routers.agents import active_agents, agent_metadata

    _install_spawn_doubles(monkeypatch)
    _reset_registry()
    agent_name = "locks-edit-empty"
    agent_metadata.pop(agent_name, None)
    active_agents.pop(agent_name, None)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": agent_name,
                    "prompt": "implement the retry helper",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": [],
                },
            )
        assert resp.status_code == 400, resp.text
        assert "locks" in resp.text.lower()
    finally:
        agent_metadata.pop(agent_name, None)
        active_agents.pop(agent_name, None)
        _reset_registry()


# ---------------------------------------------------------------------------
# 3. Research spawn with wildcard lock -> 200
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_only_spawn_with_wildcard_lock_accepted(monkeypatch):
    from main import app
    from routers.agents import active_agents, agent_metadata

    calls = _install_spawn_doubles(monkeypatch)
    _reset_registry()
    agent_name = "locks-readonly-wildcard"
    agent_metadata.pop(agent_name, None)
    active_agents.pop(agent_name, None)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": agent_name,
                    # Research verb -> decide_isolation returns "none".
                    "prompt": "review the auth module and report findings",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["*"],
                    # Belt: also pass explicit isolation so the test is
                    # robust to future changes in the research-verb
                    # heuristic.
                    "isolation": "none",
                },
            )
        assert resp.status_code == 200, resp.text
        # Wildcard is a no-op in the registry: nothing should be
        # reserved so a later edit spawn on any path succeeds.
        from services.spawn_isolation import _spawn_lock_holders
        assert _spawn_lock_holders == {}
        # No git worktree fork because isolation resolved to "none".
        assert calls["fork_called"] is False
    finally:
        agent_metadata.pop(agent_name, None)
        active_agents.pop(agent_name, None)
        _reset_registry()


# ---------------------------------------------------------------------------
# 4. Overlapping locks -> 409 with contending spawn id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_overlapping_locks_return_409(monkeypatch):
    from main import app
    from routers.agents import active_agents, agent_metadata
    from services.spawn_isolation import (
        _spawn_lock_holders,
        acquire_spawn_locks,
    )

    _install_spawn_doubles(monkeypatch)
    _reset_registry()

    # Reserve the lock out-of-band as if spawn A is already holding it.
    # This keeps the test independent of whether the first POST's drain
    # task has released yet.
    holder_id = "locks-holder-A"
    ok, acquired, _ = acquire_spawn_locks(
        spawn_id=holder_id,
        locks=["api/services/auth.py"],
    )
    assert ok, "seed lock must acquire"
    assert acquired, "seed lock must produce at least one key"

    agent_name = "locks-contender-B"
    agent_metadata.pop(agent_name, None)
    active_agents.pop(agent_name, None)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": agent_name,
                    "prompt": "refactor the auth module helpers",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["api/services/auth.py"],
                },
            )
        assert resp.status_code == 409, resp.text
        body = resp.json()
        detail = body.get("detail") or body
        # Response must carry the contending spawn id so the caller can
        # route a human to the right running agent.
        as_text = str(detail)
        assert holder_id in as_text, as_text
        assert "auth.py" in as_text, as_text
        # Contender never got registered: registry still only holds the
        # seed.
        assert len(_spawn_lock_holders) == 1
        (only_key,) = list(_spawn_lock_holders.keys())
        assert _spawn_lock_holders[only_key][0] == holder_id
    finally:
        agent_metadata.pop(agent_name, None)
        active_agents.pop(agent_name, None)
        _reset_registry()


# ---------------------------------------------------------------------------
# 5. Lock released on normal subprocess exit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lock_released_on_subprocess_exit(monkeypatch):
    from main import app
    from routers.agents import active_agents, agent_metadata
    from services.spawn_isolation import _spawn_lock_holders

    _install_spawn_doubles(monkeypatch)
    _reset_registry()

    first_name = "locks-release-first"
    second_name = "locks-release-second"
    for n in (first_name, second_name):
        agent_metadata.pop(n, None)
        active_agents.pop(n, None)

    path = "app/src/pages/Files.tsx"

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp1 = await client.post(
                "/api/agents/spawn",
                json={
                    "name": first_name,
                    "prompt": "edit the Files page header copy",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": [path],
                },
            )
            assert resp1.status_code == 200, resp1.text

            # Give the drain task a chance to run. The fake proc exits
            # immediately; the drain helper releases the lock in its
            # finally-ish branch. We wait a couple of event-loop turns
            # so the stubbed create_task-routed drain gets to run.
            import asyncio as _asyncio
            for _ in range(20):
                await _asyncio.sleep(0.01)
                if not any(v[0] == first_name for v in _spawn_lock_holders.values()):
                    break

            # The second spawn asks for the same path and must succeed
            # because the first released.
            resp2 = await client.post(
                "/api/agents/spawn",
                json={
                    "name": second_name,
                    "prompt": "edit the Files page footer copy",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": [path],
                },
            )
            assert resp2.status_code == 200, resp2.text
    finally:
        for n in (first_name, second_name):
            agent_metadata.pop(n, None)
            active_agents.pop(n, None)
        _reset_registry()


# ---------------------------------------------------------------------------
# 6. Lock released on subprocess error
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lock_released_on_subprocess_error(monkeypatch):
    """When the spawn path raises, locks must still release.

    Simulated by having create_subprocess_exec raise after the lock
    has been acquired but before the subprocess is started. The spawn
    returns 400, and a follow-up spawn on the same path acquires.
    """
    from main import app
    from routers import agents as agents_module
    from routers.agents import active_agents, agent_metadata
    from services.spawn_isolation import _spawn_lock_holders

    _reset_registry()

    # First: install the happy doubles used by the follow-up spawn.
    _install_spawn_doubles(monkeypatch)

    first_name = "locks-err-first"
    second_name = "locks-err-second"
    for n in (first_name, second_name):
        agent_metadata.pop(n, None)
        active_agents.pop(n, None)

    path = "api/routers/agents.py"

    # Flip create_subprocess_exec: for the first spawn's
    # ``claude --print`` call, raise; for every other call (the git
    # worktree fork and the second spawn's claude call) fall through
    # to the happy-path fake installed by _install_spawn_doubles.
    patched_exec = agents_module.asyncio.create_subprocess_exec
    state = {"raise_on_claude": True}

    async def _raise_on_claude(*args, **kwargs):
        # The git worktree fork call begins with "git". Every other
        # call is the claude --print subprocess; that is the one the
        # test wants to fail.
        is_claude_call = not (args and args[0] in ("git", "rsync"))
        if is_claude_call and state["raise_on_claude"]:
            state["raise_on_claude"] = False
            raise RuntimeError("simulated exec failure")
        return await patched_exec(*args, **kwargs)

    monkeypatch.setattr(
        agents_module.asyncio,
        "create_subprocess_exec",
        _raise_on_claude,
    )

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp1 = await client.post(
                "/api/agents/spawn",
                json={
                    "name": first_name,
                    "prompt": "refactor the agents router",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": [path],
                },
            )
        # The router catches the RuntimeError and raises HTTPException
        # 400. The lock must be released in that except branch.
        assert resp1.status_code == 400, resp1.text
        # Registry holds no entry for the first spawn after release.
        assert not any(v[0] == first_name for v in _spawn_lock_holders.values())

        # Follow-up spawn on the same path succeeds.
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp2 = await client.post(
                "/api/agents/spawn",
                json={
                    "name": second_name,
                    "prompt": "refactor the agents router again",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": [path],
                },
            )
        assert resp2.status_code == 200, resp2.text
    finally:
        for n in (first_name, second_name):
            agent_metadata.pop(n, None)
            active_agents.pop(n, None)
        _reset_registry()


# ---------------------------------------------------------------------------
# 7. Regression: task-specific locks let two comprehensive-build spawns
#    run in parallel without 409 conflicts.
#
# Before the fix, Tasks.tsx used BUILD_LOCKS = ["app/**", "api/**", ...]
# for every build spawn. Two spawns for different tasks both tried to
# acquire the same broad locks, so the second got 409 while the first
# agent was still running. The fix uses task-specific locks
# ("tasks/{taskId}") so different tasks never conflict.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_specific_locks_allow_parallel_comprehensive_builds(monkeypatch):
    """Two comprehensive-build spawns for different tasks must succeed in
    parallel. Task-specific locks like 'tasks/task-123' and 'tasks/task-456'
    never overlap, so neither spawn gets 409."""
    from main import app
    from routers.agents import active_agents, agent_metadata

    _install_spawn_doubles(monkeypatch)
    _reset_registry()

    task_a_name = "implement-task123abc"
    task_b_name = "implement-task456def"
    for n in (task_a_name, task_b_name):
        agent_metadata.pop(n, None)
        active_agents.pop(n, None)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp_a = await client.post(
                "/api/agents/spawn",
                json={
                    "name": task_a_name,
                    "prompt": "Implement this task: 'Add dark mode'. Follow the comprehensive build pattern.",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["tasks/task-123"],
                },
            )
            assert resp_a.status_code == 200, resp_a.text

            # Different task-specific lock — must NOT get 409
            resp_b = await client.post(
                "/api/agents/spawn",
                json={
                    "name": task_b_name,
                    "prompt": "Implement this task: 'Fix login bug'. Follow the comprehensive build pattern.",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["tasks/task-456"],
                },
            )
            assert resp_b.status_code == 200, (
                f"Second comprehensive-build spawn got 409 (broad BUILD_LOCKS regression): {resp_b.text}"
            )
    finally:
        for n in (task_a_name, task_b_name):
            agent_metadata.pop(n, None)
            active_agents.pop(n, None)
        _reset_registry()


@pytest.mark.asyncio
async def test_same_task_lock_prevents_duplicate_spawn(monkeypatch):
    """Spawning the same task twice (same task-specific lock) must return
    409, preventing duplicate comprehensive-build runs for one task."""
    from main import app
    from routers.agents import active_agents, agent_metadata
    from services.spawn_isolation import acquire_spawn_locks

    _install_spawn_doubles(monkeypatch)
    _reset_registry()

    # Pre-acquire the lock as if a first spawn is already running.
    holder_id = "implement-task789-first"
    ok, _, _ = acquire_spawn_locks(spawn_id=holder_id, locks=["tasks/task-789"])
    assert ok, "seed lock must acquire"

    second_name = "implement-task789-second"
    agent_metadata.pop(second_name, None)
    active_agents.pop(second_name, None)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": second_name,
                    "prompt": "Implement this task: 'Add dark mode' (retry).",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["tasks/task-789"],
                },
            )
        assert resp.status_code == 409, resp.text
        detail = resp.json().get("detail") or {}
        assert holder_id in str(detail), "409 body must name the holder"
    finally:
        agent_metadata.pop(second_name, None)
        active_agents.pop(second_name, None)
        _reset_registry()


@pytest.mark.asyncio
async def test_recovering_an_agent_that_is_still_working_changes_nothing(client):
    """The start is refused, so it must not be marked failed or use up a try."""
    from unittest.mock import AsyncMock, patch

    from fastapi import HTTPException
    from routers import agents as agents_mod

    row = {"status": "cancelled", "recovery_count": 1, "prompt": "x"}
    refused = HTTPException(409, {"error": "agent_already_running", "message": "still running"})
    with patch.dict(agents_mod.agent_metadata, {"busy": row}), \
         patch("routers.agents.spawn_agent", new=AsyncMock(side_effect=refused)):
        resp = await client.post("/api/agents/busy/recover")
        after = agents_mod.agent_metadata["busy"]
        assert resp.status_code == 409 and "still running" in resp.text
        assert (after["status"], after["recovery_count"]) == ("cancelled", 1)


@pytest.mark.asyncio
async def test_claude_duplicate_live_agent_refused_409_and_keeps_ostk_run_locks(monkeypatch):
    """Duplicate Claude spawns (bespoke and ostk-run) must return 409 and preserve live ostk-run locks."""
    import os
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from main import app
    from routers import agents as agents_mod
    from routers.agents import active_agents, agent_metadata
    from services import spawn_isolation, spawn_throttle
    from services.spawn_isolation import _spawn_lock_holders, acquire_spawn_locks

    _install_spawn_doubles(monkeypatch)
    _reset_registry()
    monkeypatch.setenv("YOUROS_RUNTIME", "claude")
    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", AsyncMock(return_value=0))
    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)

    name = "claude-live-ostk-holder"
    active_agents.pop(name, None)
    agent_metadata[name] = {
        "status": "running",
        "pid": os.getpid(),
    }
    ok, _, _ = acquire_spawn_locks(spawn_id=name, locks=["src/live.py"])
    assert ok

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Bespoke Claude spawn with duplicate live name -> 409 and src/live.py stays reserved
            resp_bespoke = await client.post(
                "/api/agents/spawn",
                json={
                    "name": name,
                    "prompt": "fix another file while live agent runs",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["src/other.py"],
                },
            )
            assert resp_bespoke.status_code == 409, resp_bespoke.text
            detail_b = resp_bespoke.json().get("detail") or {}
            assert detail_b.get("error") == "agent_already_running"
            assert {k: v[0] for k, v in _spawn_lock_holders.items()} == {"src/live.py": name}

            # 2. ostk-run spawn with duplicate live name -> 409 and src/live.py stays reserved
            with (
                patch(
                    "services.agentfile_parser._find_any_agentfile",
                    return_value=Path("agents/diagnose.agent"),
                ),
                patch(
                    "services.agentfile_parser.get_agent_config_by_template",
                    return_value=SimpleNamespace(isolation="none", alias=None),
                ),
                patch(
                    "services.ostk.OstkService.run_agentfile",
                    new=AsyncMock(return_value={"exit_code": 0, "pid": 99999, "stdout": "", "stderr": ""}),
                ) as run_mock,
            ):
                resp_ostk = await client.post(
                    "/api/agents/spawn",
                    json={
                        "name": name,
                        "template": "diagnose",
                        "use_ostk_run": True,
                        "prompt": "diagnose another module",
                        "model": "sonnet",
                        "budget": 1.0,
                        "isolation": "worktree",
                        "locks": ["src/other.py"],
                    },
                )
            assert resp_ostk.status_code == 409, resp_ostk.text
            detail_o = resp_ostk.json().get("detail") or {}
            assert detail_o.get("error") == "agent_already_running"
            run_mock.assert_not_awaited()
            assert {k: v[0] for k, v in _spawn_lock_holders.items()} == {"src/live.py": name}
    finally:
        agent_metadata.pop(name, None)
        active_agents.pop(name, None)
        _reset_registry()


@pytest.mark.asyncio
async def test_recover_agent_rejects_concurrent_recovering_and_guards_running_status(client):
    """Concurrent /recover on a 'recovering' row returns 400; non-409 failure never clobbers 'running'."""
    from unittest.mock import AsyncMock, patch

    from routers import agents as agents_mod

    in_flight = {"status": "recovering", "recovery_count": 1, "prompt": "continue task"}
    spawn_mock = AsyncMock(return_value={"result": "ok"})
    with patch.dict(agents_mod.agent_metadata, {"mid-recover": in_flight}), \
         patch("routers.agents.spawn_agent", new=spawn_mock):
        resp = await client.post("/api/agents/mid-recover/recover")
        assert resp.status_code == 400, resp.text
        spawn_mock.assert_not_awaited()
        assert agents_mod.agent_metadata["mid-recover"]["status"] == "recovering"
        assert agents_mod.agent_metadata["mid-recover"]["recovery_count"] == 1

    # If spawn_agent raises after the row has already moved out of 'recovering' to 'running',
    # the rollback must not overwrite 'running' with 'failed'.
    crashed = {"status": "failed", "recovery_count": 0, "prompt": "continue task"}

    async def _flip_running_then_raise(_body):
        agents_mod.agent_metadata["race-recover"]["status"] = "running"
        raise RuntimeError("late post-start failure")

    with patch.dict(agents_mod.agent_metadata, {"race-recover": crashed}), \
         patch("routers.agents.spawn_agent", new=AsyncMock(side_effect=_flip_running_then_raise)):
        resp2 = await client.post("/api/agents/race-recover/recover")
        assert resp2.status_code == 500
        assert agents_mod.agent_metadata["race-recover"]["status"] == "running"


@pytest.mark.asyncio
async def test_real_agent_startup_rules_worktree_subprocess_and_lock_lifecycle(
    tmp_path, monkeypatch
):
    """Step 12: Real POST /api/agents/spawn integration test with a real git worktree and OS subprocess."""
    import asyncio
    import os
    from pathlib import Path
    import subprocess
    import sys
    from unittest.mock import AsyncMock

    import config as config_mod
    from main import app
    from routers import agents as agents_mod
    from routers.agents import active_agents, agent_metadata
    from services import chat_ack_bot, spawn_isolation, spawn_throttle
    from services.spawn_isolation import _spawn_lock_holders

    _reset_registry()

    # 1. Initialize a real temporary git repo so worktree creation runs real git commands safely.
    repo_dir = tmp_path / "real_startup_repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    src_file = repo_dir / "src" / "real_startup.py"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=repo_dir, check=True, capture_output=True)

    # 2. Write a tiny local executable binary that holds alive until release_flag appears, then exits 0.
    ready_file = tmp_path / "subproc_ready.pid"
    release_file = tmp_path / "subproc_release.flag"
    fake_cli = tmp_path / "fake-claude-cli"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys, time\n"
        f"ready = pathlib.Path({str(ready_file)!r})\n"
        f"release = pathlib.Path({str(release_file)!r})\n"
        "ready.write_text(str(os.getpid()), encoding='utf-8')\n"
        "deadline = time.monotonic() + 5.0\n"
        "while time.monotonic() < deadline and not release.exists():\n"
        "    time.sleep(0.01)\n"
        "sys.stdout.write(json.dumps({'type': 'result', 'result': 'done'}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)

    # 3. Isolate state paths to tmp_path while keeping spawn_agent and create_subprocess_exec real.
    yh = tmp_path / "youros_home"
    yh.mkdir(parents=True, exist_ok=True)
    ostk_tmp = repo_dir / ".ostk"
    ostk_tmp.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("YOUROS_HOME", str(yh))
    monkeypatch.setenv("YOUROS_RUNTIME", "claude")
    monkeypatch.setenv("YOUROS_SPAWN_ALLOW_REAL_IN_TESTS", "1")
    monkeypatch.setattr(config_mod, "PROJECT_ROOT", repo_dir)
    monkeypatch.setattr(agents_mod, "OSTK_DIR", ostk_tmp)
    monkeypatch.setattr(agents_mod, "AGENT_STATE_PATH", ostk_tmp / "agent_state.json")
    monkeypatch.setattr(agents_mod, "DELETED_AGENTS_PATH", ostk_tmp / "deleted_agents.json")
    monkeypatch.setattr(agents_mod, "CLAUDE_BIN", str(fake_cli))
    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", AsyncMock(return_value=0))
    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)

    async def _noop_ostk_run(*_a, **_kw):
        return ""

    monkeypatch.setattr(agents_mod.ostk, "_run", _noop_ostk_run)

    names = ("real-missing-locks", "real-holder", "real-contender")
    for n in names:
        agent_metadata.pop(n, None)
        active_agents.pop(n, None)

    spawned_pid: int | None = None
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # (a) Editing worktree spawn without locks is refused with HTTP 400.
            r_400 = await client.post(
                "/api/agents/spawn",
                json={
                    "name": "real-missing-locks",
                    "prompt": "implement startup check",
                    "isolation": "worktree",
                    "model": "sonnet",
                    "budget": 2.0,
                },
            )
            assert r_400.status_code == 400, r_400.text
            assert "locks" in r_400.text.lower()
            assert not ready_file.exists()

            # (b) Valid worktree spawn with locks launches a real OS subprocess.
            r_ok = await client.post(
                "/api/agents/spawn",
                json={
                    "name": "real-holder",
                    "prompt": "implement startup check",
                    "isolation": "worktree",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["src/real_startup.py"],
                },
            )
            assert r_ok.status_code == 200, r_ok.text
            spawned_pid = r_ok.json()["pid"]
            assert isinstance(spawned_pid, int) and spawned_pid > 0 and spawned_pid != os.getpid()

            for _ in range(100):
                if ready_file.exists():
                    break
                await asyncio.sleep(0.02)
            assert ready_file.exists(), "Real subprocess did not start within 2 seconds"
            os.kill(spawned_pid, 0)
            assert {k: v[0] for k, v in _spawn_lock_holders.items()} == {
                "src/real_startup.py": "real-holder"
            }

            # Overlapping spawn on the reserved path is blocked with HTTP 409.
            r_overlap = await client.post(
                "/api/agents/spawn",
                json={
                    "name": "real-contender",
                    "prompt": "edit overlapping path",
                    "isolation": "worktree",
                    "model": "sonnet",
                    "budget": 2.0,
                    "locks": ["src/real_startup.py"],
                },
            )
            assert r_overlap.status_code == 409, r_overlap.text
            assert "real-holder" in r_overlap.text

            # Let the real subprocess exit cleanly and verify reservation + drain task finish cleanly.
            holder_wt = (agent_metadata.get("real-holder") or {}).get("worktree_path")
            release_file.write_text("done\n", encoding="utf-8")
            for _ in range(150):
                wt_gone = not holder_wt or not os.path.exists(holder_wt)
                if not _spawn_lock_holders and "real-holder" not in active_agents and wt_gone:
                    break
                await asyncio.sleep(0.02)

            assert _spawn_lock_holders == {}
            assert "real-holder" not in active_agents
    finally:
        release_file.write_text("cleanup\n", encoding="utf-8")
        if spawned_pid:
            try:
                os.kill(spawned_pid, 9)
            except OSError:
                pass
        for t in list(agents_mod._startup_watchdog_tasks):
            t.cancel()
        for n in names:
            chat_ack_bot.stop(n)
            agent_metadata.pop(n, None)
            active_agents.pop(n, None)
        _reset_registry()


# ---------------------------------------------------------------------------
# Release 2A + 1.0: Unified pre-provider file check, 10 built-in automations,
# out-of-scope file detector, and shared job worktree + lock release order
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen_ai", ["claude", "codex", "gemini"])
async def test_unified_file_check_refuses_implement_approved_scope_without_locks_across_all_ais(
    tmp_path, monkeypatch, chosen_ai
):
    """Real startup check on 'Implement approved scope' refuses missing locks before launching any AI."""
    import subprocess
    from unittest.mock import AsyncMock, patch

    from main import app
    from routers import agents as agents_mod
    from routers.agents import active_agents, agent_metadata
    from services import chatgpt_sign_in, codex_provider, gemini_cli_provider, spawn_isolation, spawn_throttle

    _reset_registry()
    repo_dir = tmp_path / f"unified_{chosen_ai}"
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "app.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "yh"))
    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", AsyncMock(return_value=0))
    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    monkeypatch.setattr(codex_provider, "find_program", lambda: "/fake/codex")
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "a@b.c", "waiting": False, "problem": ""},
    )
    monkeypatch.setattr(chatgpt_sign_in, "access_token", AsyncMock(return_value="tok"))
    monkeypatch.setattr(gemini_cli_provider, "_find_gemini_binary", lambda: "/fake/gemini")
    monkeypatch.setattr(gemini_cli_provider, "_gemini_signed_in", lambda: True)

    launched: list[tuple] = []

    async def _forbid_exec(*args, **kwargs):
        launched.append(args)
        raise AssertionError("Subprocess must never start when file list is missing")

    agent_name = f"implement-scope-{chosen_ai}"
    agent_metadata.pop(agent_name, None)
    active_agents.pop(agent_name, None)
    try:
        with (
            patch("services.claude_code_provider._find_claude_binary", return_value="/fake/claude"),
            patch("asyncio.create_subprocess_exec", side_effect=_forbid_exec),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/agents/spawn",
                    json={
                        "name": agent_name,
                        "description": "Implement approved scope",
                        "prompt": "Implement approved scope from the plan and run checks.",
                        "provider": chosen_ai,
                        "repo_path": str(repo_dir),
                    },
                )
        assert resp.status_code == 400, resp.text
        assert "locks" in resp.text.lower()
        assert launched == []
        assert not (repo_dir / ".youros" / "worktrees").exists()
        assert not (repo_dir / ".claude" / "worktrees").exists()
    finally:
        agent_metadata.pop(agent_name, None)
        active_agents.pop(agent_name, None)
        _reset_registry()


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen_ai", ["claude", "codex", "gemini"])
async def test_all_ten_builtin_automations_pass_real_startup_check_across_all_ais(
    tmp_path, monkeypatch, chosen_ai
):
    """All 10 legacy automations stay at 10 with unchanged IDs/names and pass startup on all 3 AIs."""
    import subprocess
    from unittest.mock import AsyncMock, patch

    from main import app
    from routers.agents import active_agents, agent_metadata
    from services import (
        chatgpt_sign_in,
        codex_provider,
        gemini_cli_provider,
        settings_store as settings_store_mod,
        spawn_isolation,
        spawn_throttle,
    )
    from services.automation_templates import BUILTIN_AUTOMATION_TEMPLATES

    expected_ids = [
        "builtin-daily-standup",
        "builtin-weekly-review",
        "builtin-meeting-prep",
        "builtin-inbox-triage",
        "builtin-eod-recap",
        "builtin-stale-tasks",
        "builtin-project-status",
        "builtin-email-followup",
        "builtin-pre-release",
        "builtin-sprint-planning",
    ]
    assert len(BUILTIN_AUTOMATION_TEMPLATES) == 10
    assert [t["id"] for t in BUILTIN_AUTOMATION_TEMPLATES] == expected_ids

    _reset_registry()
    repo_dir = tmp_path / f"auto_repo_{chosen_ai}"
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "README.md").write_text("# Auto\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "yh"))
    monkeypatch.setenv("YOUROS_SPAWN_FORCE_CUSTOM", "1")
    # Enable Review Gate too so we prove read_only=True keeps legacy automations out of worktrees!
    monkeypatch.setattr(settings_store_mod, "is_review_gate_enabled", lambda: True)
    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", AsyncMock(return_value=0))
    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    monkeypatch.setattr(codex_provider, "find_program", lambda: "/fake/codex")
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "a@b.c", "waiting": False, "problem": ""},
    )
    monkeypatch.setattr(chatgpt_sign_in, "access_token", AsyncMock(return_value="tok"))
    monkeypatch.setattr(gemini_cli_provider, "_find_gemini_binary", lambda: "/fake/gemini")
    monkeypatch.setattr(gemini_cli_provider, "_gemini_signed_in", lambda: True)

    calls = _install_spawn_doubles(monkeypatch)

    class _StreamDoneProc(_FakeProc):
        class _Out:
            async def readline(self) -> bytes:
                return b""

            async def read(self, _n: int = -1) -> bytes:
                return b""

        stdout = _Out()
        stderr = _Out()

    async def _fake_provider_exec(*args, **kwargs):
        calls["exec"].append((args, kwargs))
        return _StreamDoneProc()

    created_names: list[str] = []
    try:
        with (
            patch("services.claude_code_provider._find_claude_binary", return_value="/fake/claude"),
            patch("services.codex_provider.asyncio.create_subprocess_exec", side_effect=_fake_provider_exec),
            patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", side_effect=_fake_provider_exec),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                for tpl in BUILTIN_AUTOMATION_TEMPLATES:
                    for idx, step in enumerate(tpl["steps"]):
                        sname = f"{tpl['id']}-{chosen_ai}-{idx}"
                        created_names.append(sname)
                        payload = {
                            "name": sname,
                            "description": step["name"],
                            "prompt": step["prompt"],
                            "provider": chosen_ai,
                            "repo_path": str(repo_dir),
                            "read_only": bool(step.get("read_only", False)),
                            "isolation": step.get("isolation"),
                        }
                        resp = await client.post("/api/agents/spawn", json=payload)
                        assert resp.status_code == 200, (
                            f"{tpl['id']} step {step['name']!r} failed on {chosen_ai}: {resp.text}"
                        )
        assert calls["fork_called"] is False
        assert not (repo_dir / ".youros" / "worktrees").exists()
    finally:
        for sname in created_names:
            agent_metadata.pop(sname, None)
            active_agents.pop(sname, None)
        _reset_registry()


def test_detect_out_of_scope_changes_covers_modified_added_deleted_renamed_and_symlinks(tmp_path):
    """Out-of-scope detector catches modified, added, deleted, renamed (both ends), and escaping symlinks."""
    import os
    import subprocess
    from services.spawn_isolation import detect_out_of_scope_changes

    repo = tmp_path / "scope_repo"
    repo.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True, env=env)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True, env=env)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True, env=env)

    (repo / "src").mkdir()
    (repo / "src" / "sub").mkdir()
    (repo / "src" / "allowed.py").write_text("ALLOWED = 1\n", encoding="utf-8")
    (repo / "src" / "sub" / "one.py").write_text("ONE = 1\n", encoding="utf-8")
    (repo / "src" / "forbidden.py").write_text("FORBIDDEN = 1\n", encoding="utf-8")
    (repo / "src" / "keep_me.py").write_text("KEEP = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True, env=env)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()

    allowed = ["src/allowed.py", "src/sub/**"]

    # 1. Clean in-scope edit + in-scope untracked file -> ok=True, has_uncommitted=True
    (repo / "src" / "allowed.py").write_text("ALLOWED = 2\n", encoding="utf-8")
    (repo / "src" / "sub" / "new_in_scope.py").write_text("NEW = 1\n", encoding="utf-8")
    res_ok = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_ok["ok"] is True
    assert res_ok["out_of_scope_files"] == []
    assert "src/allowed.py" in res_ok["touched_files"]
    assert "src/sub/new_in_scope.py" in res_ok["touched_files"]
    assert res_ok["head_sha"] == base_sha
    assert res_ok["has_uncommitted"] is True

    # 2. Out-of-scope untracked file -> ok=False
    (repo / "src" / "sneaky_new.py").write_text("SNEAKY = 1\n", encoding="utf-8")
    res_new = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_new["ok"] is False
    assert any(f["path"] == "src/sneaky_new.py" for f in res_new["out_of_scope_files"])
    (repo / "src" / "sneaky_new.py").unlink()

    # 3. Out-of-scope modified file -> ok=False
    (repo / "src" / "forbidden.py").write_text("FORBIDDEN = 99\n", encoding="utf-8")
    res_mod = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_mod["ok"] is False
    assert any(f["path"] == "src/forbidden.py" for f in res_mod["out_of_scope_files"])
    (repo / "src" / "forbidden.py").write_text("FORBIDDEN = 1\n", encoding="utf-8")

    # 4. Out-of-scope deleted file -> ok=False
    (repo / "src" / "keep_me.py").unlink()
    res_del = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_del["ok"] is False
    assert any(f["path"] == "src/keep_me.py" for f in res_del["out_of_scope_files"])
    (repo / "src" / "keep_me.py").write_text("KEEP = 1\n", encoding="utf-8")

    # 5. Renamed file: BOTH old and new paths must match allowed_files!
    # 5a. In-scope rename (src/sub/one.py -> src/sub/two.py) -> ok=True
    (repo / "src" / "sub" / "new_in_scope.py").unlink()
    subprocess.run(["git", "mv", "src/sub/one.py", "src/sub/two.py"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "add", "src/allowed.py"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-m", "in-scope rename"], cwd=repo, check=True, capture_output=True, env=env)
    res_ren_ok = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_ren_ok["ok"] is True
    assert res_ren_ok["has_uncommitted"] is False
    assert res_ren_ok["head_sha"] != base_sha

    # 5b. Rename from allowed path to out-of-scope path -> ok=False
    subprocess.run(["git", "mv", "src/sub/two.py", "src/escaped_rename.py"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-m", "bad rename out"], cwd=repo, check=True, capture_output=True, env=env)
    res_ren_out = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_ren_out["ok"] is False
    assert any("escaped_rename.py" in f["path"] for f in res_ren_out["out_of_scope_files"])

    # Restore rename and test 5c: rename from out-of-scope path into allowed path -> ok=False
    subprocess.run(["git", "mv", "src/escaped_rename.py", "src/sub/two.py"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "mv", "src/forbidden.py", "src/sub/smuggled.py"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-m", "bad rename in"], cwd=repo, check=True, capture_output=True, env=env)
    res_ren_in = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_ren_in["ok"] is False
    assert any(
        f.get("path") == "src/sub/smuggled.py" or f.get("old_path") == "src/forbidden.py"
        for f in res_ren_in["out_of_scope_files"]
    )

    # Restore forbidden.py and test 6: symlink at an allowed path escaping worktree -> ok=False
    subprocess.run(["git", "mv", "src/sub/smuggled.py", "src/forbidden.py"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-m", "restore"], cwd=repo, check=True, capture_output=True, env=env)
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET\n", encoding="utf-8")
    evil_link = repo / "src" / "sub" / "link_escape.py"
    evil_link.symlink_to(outside_secret)
    res_sym = detect_out_of_scope_changes(repo, base_sha, allowed)
    assert res_sym["ok"] is False
    assert any(
        f["path"] == "src/sub/link_escape.py" and "symlink" in f.get("reason", "")
        for f in res_sym["out_of_scope_files"]
    )


@pytest.mark.asyncio
async def test_shared_job_worktree_in_target_repo_preserves_files_and_releases_locks_before_completed(
    tmp_path, monkeypatch
):
    """Implement -> Verify -> Repair share one Project A worktree while Project B is open, and locks release before AGENT_COMPLETED."""
    import asyncio
    import os
    from pathlib import Path
    import subprocess
    import sys
    from unittest.mock import AsyncMock

    import config as config_mod
    from main import app
    from routers import agents as agents_mod
    from routers.agents import active_agents, agent_metadata
    from services import chat_ack_bot, spawn_isolation, spawn_throttle
    from services.event_bus import AGENT_COMPLETED, bus as event_bus
    from services.spawn_isolation import _spawn_lock_holders

    _reset_registry()
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)

    def _make_repo(path):
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True, capture_output=True)
        (path / "src").mkdir()
        (path / "src" / "shared.py").write_text("STEP = 0\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=path, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)

    project_a = tmp_path / "project_a"
    project_b = tmp_path / "project_b"
    _make_repo(project_a)
    _make_repo(project_b)

    # Project B is currently open as PROJECT_ROOT, while the plan targets Project A!
    yh = tmp_path / "yh_shared"
    yh.mkdir(parents=True, exist_ok=True)
    ostk_b = project_b / ".ostk"
    ostk_b.mkdir(parents=True, exist_ok=True)

    fake_cli = tmp_path / "fake-shared-claude"
    cwd_log = tmp_path / "cwd_seen.jsonl"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "cwd = pathlib.Path.cwd().resolve()\n"
        "name = os.environ.get('YOUROS_AGENT_NAME', '')\n"
        "if name == 'job-implement':\n"
        "    (cwd / 'src' / 'shared.py').write_text('STEP = 1\\n', encoding='utf-8')\n"
        "    (cwd / 'src' / 'uncommitted_note.txt').write_text('from implement\\n', encoding='utf-8')\n"
        "saw_note = (cwd / 'src' / 'uncommitted_note.txt').exists()\n"
        f"with open({str(cwd_log)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'name': name, 'cwd': str(cwd), 'saw_note': saw_note}) + '\\n')\n"
        "sys.stdout.write(json.dumps({'type': 'result', 'result': 'ok'}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)

    monkeypatch.setenv("YOUROS_HOME", str(yh))
    monkeypatch.setenv("YOUROS_RUNTIME", "claude")
    monkeypatch.setenv("YOUROS_SPAWN_ALLOW_REAL_IN_TESTS", "1")
    monkeypatch.setattr(config_mod, "PROJECT_ROOT", project_b)
    monkeypatch.setattr(agents_mod, "OSTK_DIR", ostk_b)
    monkeypatch.setattr(agents_mod, "AGENT_STATE_PATH", ostk_b / "agent_state.json")
    monkeypatch.setattr(agents_mod, "DELETED_AGENTS_PATH", ostk_b / "deleted_agents.json")
    monkeypatch.setattr(agents_mod, "CLAUDE_BIN", str(fake_cli))
    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", AsyncMock(return_value=0))
    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    monkeypatch.setattr(agents_mod.ostk, "_run", AsyncMock(return_value=""))

    locks_at_completed_event: list[dict] = []
    real_publish = event_bus.publish

    async def _spy_publish(event_type: str, payload: dict) -> None:
        if event_type == AGENT_COMPLETED and payload.get("name") == "roadmap-job-implement":
            locks_at_completed_event.append(dict(_spawn_lock_holders))
        await real_publish(event_type, payload)

    monkeypatch.setattr(event_bus, "publish", _spy_publish)

    names = ("job-implement", "job-verify", "roadmap-job-implement")
    for n in names:
        agent_metadata.pop(n, None)
        active_agents.pop(n, None)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Roadmap-style quick-completing edit agent verifies _agent_process_ended runs BEFORE AGENT_COMPLETED
            r_order = await client.post(
                "/api/agents/spawn",
                json={
                    "name": "roadmap-job-implement",
                    "template": "roadmap",
                    "prompt": "implement shared file in project A",
                    "isolation": "worktree",
                    "keep_worktree": True,
                    "repo_path": str(project_a),
                    "locks": ["src/shared.py"],
                },
            )
            assert r_order.status_code == 200, r_order.text
            for _ in range(100):
                if "roadmap-job-implement" not in active_agents and locks_at_completed_event:
                    break
                await asyncio.sleep(0.02)
            assert locks_at_completed_event == [{}], (
                f"Locks must be empty BEFORE AGENT_COMPLETED fires, saw: {locks_at_completed_event}"
            )

            # 2. Implement step in Project A with keep_worktree=True
            r_imp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": "job-implement",
                    "prompt": "implement shared file",
                    "isolation": "worktree",
                    "keep_worktree": True,
                    "repo_path": str(project_a),
                    "locks": ["src/shared.py"],
                },
            )
            assert r_imp.status_code == 200, r_imp.text
            for _ in range(100):
                if "job-implement" not in active_agents and not _spawn_lock_holders:
                    break
                await asyncio.sleep(0.02)

            imp_wt = agent_metadata["job-implement"]["worktree_path"]
            imp_branch = agent_metadata["job-implement"]["worktree_branch"]
            assert imp_wt is not None
            assert str(Path(imp_wt).resolve()).startswith(str(project_a.resolve()))
            assert Path(imp_wt).is_dir(), "keep_worktree=True must preserve the worktree after Implement exits"
            assert (Path(imp_wt) / "src" / "uncommitted_note.txt").read_text(encoding="utf-8") == "from implement\n"

            # 3. Verify step (read_only=True, isolation='none') reuses the exact same worktree folder and sees uncommitted files!
            r_ver = await client.post(
                "/api/agents/spawn",
                json={
                    "name": "job-verify",
                    "prompt": "verify shared file changes",
                    "read_only": True,
                    "isolation": "none",
                    "repo_path": str(project_a),
                    "reuse_worktree_path": imp_wt,
                    "reuse_branch_name": imp_branch,
                    "keep_worktree": True,
                },
            )
            assert r_ver.status_code == 200, r_ver.text
            for _ in range(100):
                if "job-verify" not in active_agents:
                    break
                await asyncio.sleep(0.02)

            import json as _json
            seen_rows = [_json.loads(line) for line in cwd_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            by_name = {r["name"]: r for r in seen_rows}
            assert by_name["job-implement"]["cwd"] == str(Path(imp_wt).resolve())
            assert by_name["job-verify"]["cwd"] == str(Path(imp_wt).resolve())
            assert by_name["job-verify"]["saw_note"] is True
    finally:
        for t in list(agents_mod._startup_watchdog_tasks):
            t.cancel()
        for n in names:
            chat_ack_bot.stop(n)
            agent_metadata.pop(n, None)
            active_agents.pop(n, None)
        _reset_registry()

