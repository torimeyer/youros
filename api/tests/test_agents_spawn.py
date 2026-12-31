"""Regression tests for silent subagent failure (2026-04-30).

Two root causes fixed:

1. ``remove_worktree`` (spawn_isolation.py) did not check for dirty
   (uncommitted) files before deleting a worktree. Agents that write
   files but say "ready for parent to commit" had their work silently
   deleted when the subprocess exited with 0 commits ahead of main.

2. ``mark_agent_complete`` (agents.py) did not verify that the
   backend-spawned subprocess (PID in metadata) was dead before
   writing the "registered externally" stub and closing the agent row.
   The idle sweep fired after IDLE_COMPLETE_SECONDS of 0-byte
   transcript (subprocess busy with tool calls, no stdout yet),
   prematurely completed the row, and _drain_stderr then cleaned up
   the worktree because it still had 0 commits at exit time.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _git(rc, out=b"", err=b""):
    """Return a coroutine that resolves to (rc, out, err)."""
    return (rc, out, err)


# ---------------------------------------------------------------------------
# remove_worktree: dirty-file guard
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_remove_worktree_refuses_staged_changes(tmp_path):
    """remove_worktree returns False when the worktree has staged (cached) changes."""
    from services.spawn_isolation import remove_worktree

    wt = tmp_path / "agent-wt"
    wt.mkdir(exist_ok=True)

    call_log: list[tuple] = []

    async def mock_run_git(*args, cwd="", timeout=15.0):
        call_log.append(args)
        if "rev-list" in args:
            return (0, b"0", b"")  # 0 commits ahead of main
        if "diff" in args and "--cached" in args and "--quiet" in args:
            return (1, b"", b"")  # exit 1 = staged changes exist
        if "diff" in args and "--quiet" in args:
            return (0, b"", b"")  # no unstaged changes
        return (0, b"", b"")

    with patch("services.spawn_isolation._run_git", side_effect=mock_run_git):
        result = await remove_worktree(
            project_root=tmp_path,
            wt_path=wt,
            branch="worktree-agent-test",
        )

    assert result is False, (
        "remove_worktree must refuse to delete a worktree with staged changes "
        "(fixes silent work loss when subprocess writes files but defers commit)"
    )


@pytest.mark.asyncio
async def test_remove_worktree_refuses_unstaged_changes(tmp_path):
    """remove_worktree returns False when the worktree has unstaged (dirty) changes."""
    from services.spawn_isolation import remove_worktree

    wt = tmp_path / "agent-wt"
    wt.mkdir(exist_ok=True)

    async def mock_run_git(*args, cwd="", timeout=15.0):
        if "rev-list" in args:
            return (0, b"0", b"")
        if "diff" in args and "--cached" in args and "--quiet" in args:
            return (0, b"", b"")  # no staged changes
        if "diff" in args and "--quiet" in args:
            return (1, b"", b"")  # exit 1 = unstaged changes
        return (0, b"", b"")

    with patch("services.spawn_isolation._run_git", side_effect=mock_run_git):
        result = await remove_worktree(
            project_root=tmp_path,
            wt_path=wt,
            branch="worktree-agent-test",
        )

    assert result is False, (
        "remove_worktree must refuse to delete a worktree with unstaged changes"
    )


@pytest.mark.asyncio
async def test_remove_worktree_allows_clean_worktree(tmp_path):
    """remove_worktree proceeds (returns True) when the worktree is clean."""
    from services.spawn_isolation import remove_worktree

    wt = tmp_path / "agent-wt"
    wt.mkdir(exist_ok=True)

    async def mock_run_git(*args, cwd="", timeout=15.0):
        if "rev-list" in args:
            return (0, b"0", b"")  # 0 commits ahead
        if "diff" in args:
            return (0, b"", b"")  # clean on all diff checks
        if "worktree" in args and "unlock" in args:
            return (0, b"", b"")
        if "worktree" in args and "remove" in args:
            # Simulate successful removal by deleting the dir.
            import shutil
            shutil.rmtree(str(wt), ignore_errors=True)
            return (0, b"", b"")
        if "branch" in args and "-D" in args:
            return (0, b"", b"")
        return (0, b"", b"")

    with patch("services.spawn_isolation._run_git", side_effect=mock_run_git):
        result = await remove_worktree(
            project_root=tmp_path,
            wt_path=wt,
            branch="worktree-agent-test",
        )

    assert result is True, "remove_worktree should succeed on a clean worktree"


@pytest.mark.asyncio
async def test_remove_worktree_refuses_unmerged_commits(tmp_path):
    """Existing guard: remove_worktree refuses when branch has commits ahead of main."""
    from services.spawn_isolation import remove_worktree

    wt = tmp_path / "agent-wt"
    wt.mkdir(exist_ok=True)

    async def mock_run_git(*args, cwd="", timeout=15.0):
        if "rev-list" in args:
            return (0, b"2", b"")  # 2 commits ahead
        return (0, b"", b"")

    with patch("services.spawn_isolation._run_git", side_effect=mock_run_git):
        result = await remove_worktree(
            project_root=tmp_path,
            wt_path=wt,
            branch="worktree-agent-test",
        )

    assert result is False, "Existing unmerged-commits guard must still block deletion"


# ---------------------------------------------------------------------------
# mark_agent_complete: live-PID guard
# ---------------------------------------------------------------------------

@pytest.fixture()
def agent_app():
    """Minimal test client for the agents router."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import httpx
    from httpx import AsyncClient, ASGITransport
    from main import app
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.asyncio
async def test_complete_defers_when_subprocess_alive(agent_app):
    """mark_agent_complete returns 200 with status=running when subprocess PID is alive."""
    import routers.agents as agents_mod

    name = "test-agent-live-pid"
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "pid": 99999,
        "spawned_at": "2026-04-30T00:00:00+00:00",
        "source": "api",
    }

    try:
        with patch("routers.agents.os.kill") as mock_kill:
            mock_kill.return_value = None  # os.kill(pid, 0) succeeds = process alive

            async with agent_app as client:
                resp = await client.post(
                    f"/api/agents/{name}/complete",
                    json={"summary": "idle sweep triggered this"},
                )

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "running", (
            "mark_agent_complete must return status=running when subprocess PID is alive, "
            "not prematurely complete the agent"
        )
        assert "still running" in data["result"], (
            "Response should explain the deferral"
        )
        assert agents_mod.agent_metadata.get(name, {}).get("status") == "running", (
            "Agent metadata must remain 'running' after a deferred complete"
        )
    finally:
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_complete_proceeds_when_subprocess_dead(agent_app):
    """mark_agent_complete completes normally when subprocess PID is gone."""
    import routers.agents as agents_mod

    name = "test-agent-dead-pid"
    # source=claude-code skips the AC gate so the test doesn't run the full
    # pytest suite. Real bridge-spawned agents also carry source=task-bridge
    # or source=api but mark_agent_complete only skips the gate for claude-code.
    # Use claude-code here so the test completes quickly and proves the path.
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "pid": 99998,
        "spawned_at": "2026-04-30T00:00:00+00:00",
        "source": "claude-code",
    }

    try:
        with patch("routers.agents.os.kill") as mock_kill:
            mock_kill.side_effect = ProcessLookupError("No such process")

            async with agent_app as client:
                resp = await client.post(
                    f"/api/agents/{name}/complete",
                    json={"summary": "subprocess exited"},
                )

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "completed", (
            "mark_agent_complete must complete normally when subprocess PID is dead"
        )
    finally:
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_complete_proceeds_when_no_pid_in_metadata(agent_app):
    """mark_agent_complete completes normally for externally registered agents (no PID)."""
    import routers.agents as agents_mod

    name = "test-agent-no-pid"
    # source=claude-code skips the AC gate for speed.
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "spawned_at": "2026-04-30T00:00:00+00:00",
        "source": "claude-code",
    }

    try:
        async with agent_app as client:
            resp = await client.post(
                f"/api/agents/{name}/complete",
                json={"summary": "done"},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "completed", (
            "Agents without a PID (registered externally) must still complete normally"
        )
    finally:
        agents_mod.agent_metadata.pop(name, None)


# ---------------------------------------------------------------------------
# mark_agent_complete: auto-merge for bridge-spawned worktree agents (→999)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_complete_auto_merges_bridge_spawned_worktree(agent_app):
    """mark_agent_complete runs git merge --ff-only for task-bridge worktree agents.

    Regression for →999: the PostToolUse complete-agent.sh hook never fires
    when the bridge blocks the native Agent call (exit 2), leaving worktree
    commits stranded until manual cherry-pick. The /complete endpoint must
    trigger the merge itself.
    """
    import routers.agents as agents_mod

    name = "test-bridge-merge-agent"
    branch = f"worktree-agent-{name}"
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "task-bridge",
        "isolation": "worktree",
        "worktree_branch": branch,
    }

    merge_calls: list = []

    def mock_subprocess_run(cmd, **kwargs):
        merge_calls.append(list(cmd))
        result = MagicMock()
        result.returncode = 0
        result.stdout = "Fast-forward\n1 file changed, 1 insertion(+)"
        result.stderr = ""
        return result

    try:
        with patch("subprocess.run", side_effect=mock_subprocess_run):
            async with agent_app as client:
                resp = await client.post(
                    f"/api/agents/{name}/complete",
                    json={"summary": "done"},
                )

        assert resp.status_code == 200
        assert resp.json()["status"] == "completed"
        git_merges = [c for c in merge_calls if "merge" in c]
        assert git_merges, (
            "Expected git merge --ff-only to be called on /complete for a task-bridge worktree agent"
        )
        assert "--ff-only" in git_merges[0], "Merge must be fast-forward only"
        assert branch in git_merges[0], f"Expected branch {branch!r} in merge command, got {git_merges[0]}"
    finally:
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_complete_skips_merge_for_claude_code_source(agent_app):
    """mark_agent_complete does NOT merge for source='claude-code' agents.

    The PostToolUse complete-agent.sh hook handles the merge for native
    Agent-tool spawns. /complete must not double-merge them. (→999)
    """
    import routers.agents as agents_mod

    name = "test-claude-code-no-merge"
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "claude-code",
        "isolation": "worktree",
        "worktree_branch": f"worktree-agent-{name}",
    }

    merge_calls: list = []

    def mock_subprocess_run(cmd, **kwargs):
        merge_calls.append(list(cmd))
        result = MagicMock()
        result.returncode = 0
        result.stdout = "Already up to date."
        result.stderr = ""
        return result

    try:
        with patch("subprocess.run", side_effect=mock_subprocess_run):
            async with agent_app as client:
                resp = await client.post(
                    f"/api/agents/{name}/complete",
                    json={"summary": "done"},
                )

        assert resp.status_code == 200
        git_merges = [c for c in merge_calls if "merge" in c]
        assert not git_merges, (
            "source='claude-code' agents must not trigger merge in /complete "
            "(the PostToolUse complete-agent.sh hook handles it)"
        )
    finally:
        agents_mod.agent_metadata.pop(name, None)


# ---------------------------------------------------------------------------
# Batch 2B Item 18: unified finish_agent step
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_unified_finish_agent_rules_crash_never_closes_task():
    """finish_agent with status='failed' must never close the associated task."""
    import routers.agents as agents_mod

    name = "test-finish-crash-no-close"
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "api",
        "needle_id": "7701",
    }
    mock_ostk = MagicMock()
    mock_ostk.close_task = AsyncMock()
    mock_ostk.append_nudge_reply = AsyncMock(
        return_value={"message": "x", "timestamp": "2026-05-06T00:00:00+00:00"}
    )

    try:
        with patch.object(agents_mod, "ostk", mock_ostk), \
             patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch.object(agents_mod, "_emit_audit_event"):
            await agents_mod.finish_agent(name, status="failed", summary="boom")

        assert agents_mod.agent_metadata[name]["status"] == "failed"
        mock_ostk.close_task.assert_not_awaited()
    finally:
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_unified_finish_agent_light_chat_turn_stays_light():
    """complete_chat_session routes through finish_agent(light=True): no merge, no task close, no file output, no bell."""
    import routers.agents as agents_mod

    name = "test-finish-chat-light"
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "chat",
        "needle_id": "7702",
        "tokens_used": 10,
    }
    mock_ostk = MagicMock()
    mock_ostk.close_task = AsyncMock()

    try:
        with patch.object(agents_mod, "ostk", mock_ostk), \
             patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch.object(agents_mod, "_save_agent_output_to_files") as mock_save_out, \
             patch.object(agents_mod, "_emit_audit_event") as mock_audit:
            await agents_mod.complete_chat_session(name, tokens_in=5, tokens_out=7)

        assert agents_mod.agent_metadata[name]["status"] == "completed"
        assert agents_mod.agent_metadata[name]["tokens_used"] == 22
        mock_ostk.close_task.assert_not_awaited()
        mock_save_out.assert_not_called()
        mock_audit.assert_called_once()
    finally:
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_merge_and_reap_uses_unified_finish_agent_to_close_tasks(agent_app):
    """merge_and_reap_agent_endpoint delegates post-merge finish/task-close to finish_agent."""
    import routers.agents as agents_mod

    name = "test-finish-merge-reap"
    agents_mod.agent_metadata[name] = {
        "status": "completed",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "api",
        "isolation": "worktree",
        "branch_name": "worktree-agent-test-finish-merge-reap",
        "needle_id": "7703",
    }
    mock_ostk = MagicMock()
    mock_ostk.close_task = AsyncMock()
    finish_calls: list[dict] = []
    real_finish = agents_mod.finish_agent

    async def spy_finish(*args, **kwargs):
        finish_calls.append({"args": args, "kwargs": kwargs})
        return await real_finish(*args, **kwargs)

    try:
        with patch.object(agents_mod, "ostk", mock_ostk), \
             patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch.object(agents_mod, "finish_agent", side_effect=spy_finish), \
             patch("services.settings_store.is_review_gate_enabled", return_value=False), \
             patch(
                 "services.spawn_pipeline.merge_and_reap_worktree",
                 return_value={"merged_sha": "abc123", "reaped": True},
             ), \
             patch("routers.specs.close_spec_builder_task", new=AsyncMock()):
            async with agent_app as client:
                resp = await client.post(f"/api/agents/{name}/merge-and-reap")

        assert resp.status_code == 200
        assert len(finish_calls) == 1
        assert finish_calls[0]["kwargs"].get("already_merged") is True
        mock_ostk.close_task.assert_awaited_once_with("→7703", closed_reason="completed")
    finally:
        agents_mod.agent_metadata.pop(name, None)


# ---------------------------------------------------------------------------
# Batch 2B Item 19: file-backed output, process group cancel, queued builds
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_spawn_uses_file_backed_stdout_and_stderr_not_pipes(agent_app, tmp_path):
    """Spawned agents must write stdout/stderr to files instead of PIPE so they survive restarts."""
    import asyncio
    import routers.agents as agents_mod

    captured_kwargs: dict = {}

    class _FakeProc:
        pid = 424242
        returncode = 0
        stdout = None
        stderr = None

        async def wait(self):
            return 0

    async def _fake_exec(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return _FakeProc()

    name = "test-file-backed-io"
    try:
        with patch.object(agents_mod, "_pytest_blocks_real_spawn", return_value=False), \
             patch.object(agents_mod, "get_transcripts_dir", return_value=tmp_path), \
             patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch("services.spawn_isolation.release_spawn_locks", return_value=[]), \
             patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
            async with agent_app as client:
                resp = await client.post(
                    "/api/agents/spawn",
                    json={"name": name, "prompt": "say hi", "model": "haiku"},
                )

        assert resp.status_code == 200
        assert captured_kwargs.get("stdout") != asyncio.subprocess.PIPE, (
            "spawn_agent must pass a real file handle for stdout, not PIPE"
        )
        assert captured_kwargs.get("stderr") != asyncio.subprocess.PIPE, (
            "spawn_agent must pass a real file handle for stderr, not PIPE"
        )
        assert hasattr(captured_kwargs.get("stdout"), "fileno")
        assert hasattr(captured_kwargs.get("stderr"), "fileno")
        meta = agents_mod.agent_metadata.get(name) or {}
        assert meta.get("stdout_log_path")
        assert meta.get("stderr_log_path")
    finally:
        agents_mod.agent_metadata.pop(name, None)
        agents_mod.active_agents.pop(name, None)


@pytest.mark.asyncio
async def test_cancel_agent_cancels_queued_build_and_signals_process_group(agent_app):
    """Cancel must cancel queued builds and signal the child process group on POSIX."""
    import signal
    import routers.agents as agents_mod
    from services import build_queue

    name = "test-cancel-queued-build"
    agents_mod.agent_metadata[name] = {
        "status": "queued",
        "build_state": "queued",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "api",
    }
    try:
        with patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch.object(agents_mod, "_emit_audit_event"), \
             patch("services.spawn_isolation.release_spawn_locks", return_value=[]) as mock_rel, \
             patch.object(build_queue, "cancel_queued_build", return_value=True) as mock_bq_cancel:
            async with agent_app as client:
                resp = await client.post(f"/api/agents/{name}/cancel", json={"reason": "stop queued"})

        assert resp.status_code == 200
        mock_bq_cancel.assert_called_once_with(name)
        mock_rel.assert_called_once_with(spawn_id=name)
        assert agents_mod.agent_metadata[name]["status"] == "cancelled"
        assert agents_mod.agent_metadata[name].get("build_state") == "cancelled"
    finally:
        agents_mod.agent_metadata.pop(name, None)

    # Also verify _terminate_with_sigkill_fallback signals the process group immediately.
    mock_proc = MagicMock()
    mock_proc.pid = 77777
    mock_proc.returncode = None
    mock_proc.terminate = MagicMock()
    mock_proc.kill = MagicMock()
    mock_proc.wait = MagicMock(return_value=0)

    killpg_calls: list[tuple] = []
    with patch("routers.agents.process_control.is_windows", return_value=False), \
         patch("os.getpgid", side_effect=lambda p: 77777 if p == 77777 else 11111), \
         patch("os.killpg", side_effect=lambda pgid, sig: killpg_calls.append((pgid, sig))):
        signalled = await agents_mod._terminate_with_sigkill_fallback(mock_proc)

    assert signalled is True
    assert (77777, signal.SIGTERM) in killpg_calls, (
        f"Expected SIGTERM to process group 77777, got {killpg_calls}"
    )


@pytest.mark.asyncio
async def test_cancel_all_cancels_queued_builds_and_spares_user_and_brand_new(agent_app):
    """Cancel All removes queued builds, kills orphaned PIDs, and keeps sparing user-started and brand-new agents."""
    from datetime import datetime, timedelta, timezone
    import routers.agents as agents_mod
    from services import build_queue

    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
    fresh_ts = datetime.now(timezone.utc).isoformat()
    names = ["ca-queued", "ca-orphan", "ca-user", "ca-fresh"]
    agents_mod.agent_metadata["ca-queued"] = {
        "status": "queued",
        "build_state": "queued",
        "spawned_at": old_ts,
        "source": "api",
    }
    agents_mod.agent_metadata["ca-orphan"] = {
        "status": "running",
        "spawned_at": old_ts,
        "source": "api",
        "pid": 65432,
    }
    agents_mod.agent_metadata["ca-user"] = {
        "status": "running",
        "spawned_at": old_ts,
        "source": "api",
        "user_authored": True,
    }
    agents_mod.agent_metadata["ca-fresh"] = {
        "status": "running",
        "spawned_at": fresh_ts,
        "source": "api",
    }

    try:
        with patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch.object(agents_mod, "_emit_audit_event"), \
             patch.object(agents_mod, "_terminate_pid_with_sigkill_fallback", new=AsyncMock(return_value=True)) as mock_pid_kill, \
             patch.object(build_queue, "cancel_queued_build", return_value=True) as mock_bq_cancel:
            async with agent_app as client:
                resp = await client.post("/api/agents/cancel-all")

        assert resp.status_code == 200
        data = resp.json()
        assert "ca-queued" in data["names"]
        assert "ca-orphan" in data["names"]
        assert "ca-user" not in data["names"], "Cancel All must keep sparing user-started agents"
        assert "ca-fresh" not in data["names"], "Cancel All must keep sparing brand-new agents"
        mock_bq_cancel.assert_any_call("ca-queued")
        mock_pid_kill.assert_awaited_once_with(65432)
    finally:
        for n in names:
            agents_mod.agent_metadata.pop(n, None)


# ---------------------------------------------------------------------------
# Track B regression tests: cancel/merge race, late unmerged work, auto-merge repo/branch
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_merge_and_reap_blocks_cancelled_agent_while_process_or_pid_still_alive(agent_app):
    """Cancelled agents must still block merge-and-reap until their subprocess/PID exits."""
    import os
    import routers.agents as agents_mod

    name = "test-cancelled-still-running"
    agents_mod.agent_metadata[name] = {
        "status": "cancelled",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "api",
        "isolation": "worktree",
        "branch_name": f"worktree-agent-{name}",
        "pid": os.getpid(),
    }

    class _AliveProc:
        returncode = None

    try:
        with patch("services.settings_store.is_review_gate_enabled", return_value=False), \
             patch("services.spawn_pipeline.merge_and_reap_worktree") as mock_merge:
            async with agent_app as client:
                # Case 1: live handle in active_agents with returncode is None.
                agents_mod.active_agents[name] = _AliveProc()
                r1 = await client.post(f"/api/agents/{name}/merge-and-reap")
                assert r1.status_code == 409
                assert "still working" in r1.json()["detail"]
                mock_merge.assert_not_called()

                # Case 2: handle removed from active_agents, but PID is still alive.
                agents_mod.active_agents.pop(name, None)
                r2 = await client.post(f"/api/agents/{name}/merge-and-reap")
                assert r2.status_code == 409
                assert "still working" in r2.json()["detail"]
                mock_merge.assert_not_called()

                # Case 3: PID has exited -> merge-and-reap is allowed.
                mock_merge.return_value = {
                    "merged": True,
                    "unmerged_work_remaining": False,
                    "merged_sha": "deadbeef",
                    "reaped": True,
                }
                with patch.object(agents_mod, "_is_pid_alive", return_value=False), \
                     patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
                     patch.object(agents_mod.ostk, "close_task", new=AsyncMock()), \
                     patch("routers.specs.close_spec_builder_task", new=AsyncMock()):
                    r3 = await client.post(f"/api/agents/{name}/merge-and-reap")
                assert r3.status_code == 200, r3.text
                mock_merge.assert_called_once()
    finally:
        agents_mod.active_agents.pop(name, None)
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_merge_and_reap_late_work_refuses_marking_merged_or_closing_task(
    agent_app, tmp_path, monkeypatch
):
    """If late commits or dirty files appear during merge-and-reap, do not mark merged or close task."""
    import subprocess
    import routers.agents as agents_mod
    from services import spawn_pipeline as sp

    def _git(cwd, *args):
        res = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("init\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")

    lease = sp.provision_agent_worktree(repo, "late-writer")
    (lease.worktree_path / "feature.py").write_text("X = 1\n")
    _git(lease.worktree_path, "add", "feature.py")
    _git(lease.worktree_path, "commit", "-m", "feat: initial work")

    real_run_git = sp._run_git

    def _inject_late_commit(target_repo, *args, **kwargs):
        res = real_run_git(target_repo, *args, **kwargs)
        # Right after merge finishes, simulate a late commit landing on the branch before reap.
        if "merge" in args and "--no-edit" in args and res.returncode == 0:
            (lease.worktree_path / "late.py").write_text("LATE = 1\n")
            real_run_git(lease.worktree_path, "add", "late.py")
            real_run_git(
                lease.worktree_path,
                "-c", "user.name=Test",
                "-c", "user.email=test@example.com",
                "commit", "-m", "late commit",
            )
        return res

    monkeypatch.setattr(sp, "_run_git", _inject_late_commit)

    # Direct check on merge_and_reap_worktree return contract.
    direct_res = sp.merge_and_reap_worktree(repo, lease.branch_name, lease.worktree_path)
    assert direct_res["merged"] is False
    assert direct_res["unmerged_work_remaining"] is True
    assert direct_res["reaped"] is False
    assert (lease.worktree_path / "late.py").exists()

    # Endpoint check: must return 409, skip mark_record_merged, and leave the task open.
    name = "late-writer"
    agents_mod.agent_metadata[name] = {
        "status": "completed",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "api",
        "isolation": "worktree",
        "repo_path": str(repo),
        "worktree_path": str(lease.worktree_path),
        "branch_name": lease.branch_name,
        "needle_id": "8804",
    }
    try:
        with patch("services.settings_store.is_review_gate_enabled", return_value=False), \
             patch("services.review_gate.mark_record_merged") as mock_mark_merged, \
             patch.object(agents_mod.ostk, "close_task", new=AsyncMock()) as mock_close, \
             patch(
                 "services.spawn_pipeline.merge_and_reap_worktree",
                 return_value=direct_res,
             ):
            async with agent_app as client:
                resp = await client.post(f"/api/agents/{name}/merge-and-reap")

        assert resp.status_code == 409
        assert "unmerged" in resp.json()["detail"].lower()
        mock_mark_merged.assert_not_called()
        mock_close.assert_not_awaited()
        assert not agents_mod.agent_metadata[name].get("merged_at")
    finally:
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_auto_merge_uses_recorded_repo_and_refuses_mismatched_target_branch(tmp_path):
    """finish_agent auto-merge must run in repo_path and refuse when current branch != target_branch."""
    import subprocess
    import routers.agents as agents_mod
    from services.spawn_pipeline import provision_agent_worktree

    def _git(cwd, *args):
        res = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    ext_repo = tmp_path / "ext_repo"
    ext_repo.mkdir()
    _git(ext_repo, "init", "-b", "main")
    _git(ext_repo, "config", "user.name", "Test")
    _git(ext_repo, "config", "user.email", "test@example.com")
    (ext_repo / "app.txt").write_text("base\n")
    _git(ext_repo, "add", "app.txt")
    _git(ext_repo, "commit", "-m", "base")

    lease = provision_agent_worktree(ext_repo, "ext-worker")
    (lease.worktree_path / "feature.txt").write_text("from-agent\n")
    _git(lease.worktree_path, "add", "feature.txt")
    _git(lease.worktree_path, "commit", "-m", "feat: ext agent commit")

    # Switch external repo to a different branch than target_branch ("main").
    _git(ext_repo, "checkout", "-b", "other-branch")

    name = "ext-worker"
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "task-bridge",
        "isolation": "worktree",
        "repo_path": str(ext_repo),
        "worktree_path": str(lease.worktree_path),
        "worktree_branch": lease.branch_name,
        "target_branch": "main",
        "needle_id": "8805",
    }

    mock_ostk = MagicMock()
    mock_ostk.close_task = AsyncMock()

    try:
        with patch.object(agents_mod, "ostk", mock_ostk), \
             patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch.object(agents_mod, "_emit_audit_event"), \
             patch.object(agents_mod, "_fire_unlock_worktree"), \
             patch("services.settings_store.is_review_gate_enabled", return_value=False), \
             patch("routers.specs.close_spec_builder_task", new=AsyncMock()):
            # Mismatched target branch: must refuse auto-merge and keep task open.
            await agents_mod.finish_agent(name, status="completed", save_output=False, notify=False)
            assert not (ext_repo / "feature.txt").exists()
            assert not agents_mod.agent_metadata[name].get("merged_at")
            mock_ostk.close_task.assert_not_awaited()

            # Switch external repo back to target_branch ("main"): auto-merge must succeed in ext_repo.
            _git(ext_repo, "checkout", "main")
            agents_mod.agent_metadata[name]["status"] = "running"
            await agents_mod.finish_agent(name, status="completed", save_output=False, notify=False)
            assert (ext_repo / "feature.txt").read_text() == "from-agent\n"
            assert agents_mod.agent_metadata[name].get("merged_at")
            mock_ostk.close_task.assert_awaited_once_with("→8805", closed_reason="completed")
    finally:
        agents_mod.agent_metadata.pop(name, None)


@pytest.mark.asyncio
async def test_finish_agent_fails_safe_on_missing_worktree_and_respects_target_branch(tmp_path):
    """BLOCKER 2: Completion refuses to close tasks when worktree is missing/unverifiable or ahead of target_branch."""
    import subprocess
    import routers.agents as agents_mod
    from services.spawn_pipeline import provision_agent_worktree

    def _git(cwd, *args):
        res = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    # 1. Direct unit checks on _worktree_branch_has_commits fail-safe & target_branch.
    missing_dir = tmp_path / "does-not-exist"
    assert agents_mod._worktree_branch_has_commits(
        "agent/x", target_branch="release/v2", repo_root=missing_dir, default_on_error=False
    ) is False
    assert agents_mod._worktree_branch_has_commits(
        "agent/x", target_branch="release/v2", repo_root=missing_dir, default_on_error=True
    ) is True
    assert agents_mod._worktree_branch_has_commits(
        "", target_branch="release/v2", repo_root=tmp_path, default_on_error=True
    ) is True

    # 2. Repo whose default branch is release/v2 (no "main" branch at all).
    repo = tmp_path / "non_main_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "release/v2")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "base.txt").write_text("v2\n")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base on release/v2")

    lease = provision_agent_worktree(repo, "rel-worker")
    (lease.worktree_path / "work.txt").write_text("unmerged work\n")
    _git(lease.worktree_path, "add", "work.txt")
    _git(lease.worktree_path, "commit", "-m", "feat: unmerged on release/v2")

    assert agents_mod._worktree_branch_has_commits(
        lease.branch_name, target_branch="release/v2", repo_root=repo, default_on_error=True
    ) is True

    mock_ostk = MagicMock()
    mock_ostk.close_task = AsyncMock()

    # Case A: Unmerged commit ahead of non-main target_branch -> must NOT close task.
    name_unmerged = "rel-worker-unmerged"
    agents_mod.agent_metadata[name_unmerged] = {
        "status": "running",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "claude-code",
        "isolation": "worktree",
        "repo_path": str(repo),
        "worktree_path": str(lease.worktree_path),
        "worktree_branch": lease.branch_name,
        "target_branch": "release/v2",
        "needle_id": "8806",
    }

    # Case B: Worktree and repo paths missing -> git cannot verify -> must NOT close task.
    name_missing = "rel-worker-missing"
    agents_mod.agent_metadata[name_missing] = {
        "status": "running",
        "spawned_at": "2026-05-06T00:00:00+00:00",
        "source": "claude-code",
        "isolation": "worktree",
        "repo_path": str(missing_dir),
        "worktree_path": str(tmp_path / "vanished-wt"),
        "worktree_branch": "agent/vanished",
        "target_branch": "release/v2",
        "needle_id": "8807",
    }

    try:
        with patch.object(agents_mod, "ostk", mock_ostk), \
             patch.object(agents_mod, "_save_agent_state_async", new=AsyncMock()), \
             patch.object(agents_mod, "_emit_audit_event"), \
             patch.object(agents_mod, "_fire_unlock_worktree"), \
             patch("services.settings_store.is_review_gate_enabled", return_value=False), \
             patch("routers.specs.close_spec_builder_task", new=AsyncMock()):
            await agents_mod.finish_agent(name_unmerged, status="completed", save_output=False, notify=False)
            await agents_mod.finish_agent(name_missing, status="completed", save_output=False, notify=False)

        mock_ostk.close_task.assert_not_awaited()
    finally:
        agents_mod.agent_metadata.pop(name_unmerged, None)
        agents_mod.agent_metadata.pop(name_missing, None)
