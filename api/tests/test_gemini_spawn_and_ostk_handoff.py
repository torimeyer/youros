"""Phase 3B tests: Gemini subagent spawn via spawn_pipeline, native ostk handoff,
and cross-model spec critique + receipt gate (task ->3095).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from services.runtime_provider import (
    Feature,
    SpawnNotSupportedError,
    SpawnRequest,
    SpawnResult,
)


def _init_git_repo(repo_dir: Path) -> str:
    """Create a real temporary git repo with an initial commit on main."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "README.md").write_text("# Demo External Repo\n", encoding="utf-8")
    existing_svc = repo_dir / "api" / "services" / "existing_mod.py"
    existing_svc.parent.mkdir(parents=True, exist_ok=True)
    existing_svc.write_text("def helper() -> int:\n    return 42\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "chore: initial commit"], cwd=repo_dir, check=True, capture_output=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    return head.stdout.strip()


class FakeStreamReader:
    def __init__(self, lines: list[bytes], gate: asyncio.Event | None = None) -> None:
        self._lines = list(lines)
        self._gate = gate

    async def readline(self) -> bytes:
        if self._gate is not None:
            await self._gate.wait()
        if not self._lines:
            return b""
        return self._lines.pop(0)

    async def read(self, n: int = -1) -> bytes:
        if self._gate is not None:
            await self._gate.wait()
        if not self._lines:
            return b""
        joined = b"".join(self._lines)
        self._lines.clear()
        return joined


class FakeSubprocess:
    def __init__(
        self,
        stdout_lines: list[bytes],
        return_code: int = 0,
        stderr_data: bytes = b"",
        pid: int = 51500,
        finish_gate: asyncio.Event | None = None,
    ) -> None:
        self.pid = pid
        self.stdout = FakeStreamReader(stdout_lines, gate=finish_gate)
        self.stderr = FakeStreamReader([stderr_data] if stderr_data else [], gate=finish_gate)
        self._return_code = return_code
        self.returncode: int | None = None
        self._finish_gate = finish_gate

    async def wait(self) -> int:
        if self._finish_gate is not None:
            await self._finish_gate.wait()
        self.returncode = self._return_code
        return self._return_code

    async def communicate(self) -> tuple[bytes, bytes]:
        out = await self.stdout.read()
        err = await self.stderr.read()
        await self.wait()
        return out, err

    def kill(self) -> None:
        self._return_code = -9
        self.returncode = -9
        if self._finish_gate is not None:
            self._finish_gate.set()


def _jsonl(payload: dict) -> bytes:
    return (json.dumps(payload) + "\n").encode("utf-8")


@pytest.fixture(autouse=True)
def _isolated_youros_home(tmp_path, monkeypatch):
    yh = tmp_path / "youros_home"
    yh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("YOUROS_HOME", str(yh))
    import routers.agents as agents_mod

    saved_meta = dict(agents_mod.agent_metadata)
    saved_active = dict(agents_mod.active_agents)
    yield yh
    agents_mod.agent_metadata.clear()
    agents_mod.agent_metadata.update(saved_meta)
    agents_mod.active_agents.clear()
    agents_mod.active_agents.update(saved_active)


# ---------------------------------------------------------------------------
# 1. GeminiCliRuntimeProvider.spawn_subagent via spawn_pipeline
# ---------------------------------------------------------------------------


def test_gemini_provider_declares_spawn_and_worktree_features():
    from services.gemini_cli_provider import GeminiCliRuntimeProvider

    ge = GeminiCliRuntimeProvider()
    assert ge.features() == {
        Feature.STREAMING,
        Feature.SUBAGENTS,
        Feature.ISOLATION,
        Feature.WORKTREES,
    }
    assert Feature.MONITOR not in ge.features()
    assert Feature.PLAN_MODE not in ge.features()
    assert Feature.HOOKS not in ge.features()


@pytest.mark.asyncio
async def test_gemini_spawn_subagent_missing_binary_raises_plain_language_and_skips_claude_fn():
    from services.gemini_cli_provider import GeminiCliRuntimeProvider

    claude_calls: list[SpawnRequest] = []

    async def claude_only_spawner(req: SpawnRequest) -> SpawnResult:
        claude_calls.append(req)
        return SpawnResult(name=req.name)

    provider = GeminiCliRuntimeProvider(spawn_fn=claude_only_spawner)
    with patch("services.gemini_cli_provider._find_gemini_binary", return_value=None):
        with pytest.raises(SpawnNotSupportedError) as exc_info:
            await provider.spawn_subagent(
                SpawnRequest(name="gem-missing-bin", prompt="check status")
            )

    msg = str(exc_info.value)
    assert "Gemini" in msg
    assert "Settings" in msg
    assert claude_calls == []


@pytest.mark.asyncio
async def test_gemini_adhoc_spawn_provisions_youros_worktree_streams_transcript_and_completes(
    tmp_path,
):
    import routers.agents as agents_mod
    from services.event_bus import AGENT_COMPLETED, AGENT_SPAWNED, bus as event_bus
    from services.gemini_cli_provider import GeminiCliRuntimeProvider

    ext_repo = tmp_path / "ext_repo"
    initial_sha = _init_git_repo(ext_repo)

    claude_calls: list[SpawnRequest] = []

    async def claude_only_spawner(req: SpawnRequest) -> SpawnResult:
        claude_calls.append(req)
        return SpawnResult(name=req.name)

    gate = asyncio.Event()
    fake_proc = FakeSubprocess(
        stdout_lines=[
            _jsonl({"type": "init", "session_id": "gem-sub-1", "model": "gemini-3.1-pro-preview"}),
            _jsonl({"type": "message", "role": "assistant", "content": "Working in worktree", "delta": True}),
            _jsonl({"type": "result", "status": "success", "stats": {"input_tokens": 50, "output_tokens": 20}}),
        ],
        return_code=0,
        pid=64210,
        finish_gate=gate,
    )

    captured_exec: dict = {}

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured_exec["argv"] = list(args)
        captured_exec["cwd"] = kwargs.get("cwd")
        captured_exec["env"] = dict(kwargs.get("env") or {})
        return fake_proc

    bus_events = []
    provider = GeminiCliRuntimeProvider(spawn_fn=claude_only_spawner)
    async with event_bus.subscribe() as q:
        with (
            patch("services.gemini_cli_provider._find_gemini_binary", return_value="/opt/homebrew/bin/gemini"),
            patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", side_effect=fake_create_subprocess_exec),
        ):
            res = await provider.spawn_subagent(
                SpawnRequest(
                    name="gem-adhoc-worker",
                    prompt="Implement helper endpoint and run tests",
                    model="gemini-3.1-pro",
                    isolation="worktree",
                    repo_path=str(ext_repo),
                    extra={"locks": ["api/services/existing_mod.py"]},
                )
            )

        assert claude_calls == [], "Gemini provider must NEVER invoke injected Claude spawn_fn"
        assert res.name == "gem-adhoc-worker"
        assert res.pid == 64210
        assert res.status == "running"
        assert res.repo_path == str(ext_repo.resolve())
        assert res.base_sha == initial_sha
        assert res.worktree_path is not None

        wt_path = Path(res.worktree_path)
        assert wt_path.exists()
        assert str(wt_path).startswith(str(ext_repo.resolve() / ".youros" / "worktrees" / "agent-"))

        # External repo git status must stay clean (.youros/ excluded via .git/info/exclude)
        st = subprocess.run(
            ["git", "-C", str(ext_repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert st.stdout.strip() == ""

        # Verify CLI invocation flags
        argv = captured_exec["argv"]
        assert argv[0] == "/opt/homebrew/bin/gemini"
        assert "-p" in argv
        assert "--output-format" in argv
        assert argv[argv.index("--output-format") + 1] == "stream-json"
        assert "--skip-trust" in argv
        assert "--approval-mode" in argv
        assert argv[argv.index("--approval-mode") + 1] == "yolo"
        assert "-m" in argv
        assert argv[argv.index("-m") + 1] == "gemini-3.1-pro-preview"
        assert "-w" not in argv, "Must NEVER pass Gemini's un-reaped -w worktree flag"
        assert Path(captured_exec["cwd"]).resolve() == wt_path.resolve()

        # Verify short socket env
        env = captured_exec["env"]
        assert "YOUROS_SOCKET_DIR" in env
        assert len(env["YOUROS_SOCKET_DIR"]) < 60
        assert Path(env["OSTK_PROJECT_ROOT"]).resolve() == wt_path.resolve()

        # Verify running metadata row before exit
        meta = agents_mod.agent_metadata.get("gem-adhoc-worker")
        assert meta is not None
        assert meta["status"] == "running"
        assert meta["runtime"] == "gemini"
        assert meta["pid"] == 64210
        assert meta["repo_path"] == str(ext_repo.resolve())
        assert meta["worktree_path"] == str(wt_path)
        assert meta["branch_name"] == res.branch_name
        assert meta["base_sha"] == initial_sha

        # Release subprocess exit gate and let background watcher finish
        gate.set()
        for _ in range(50):
            if agents_mod.agent_metadata["gem-adhoc-worker"]["status"] == "completed":
                break
            await asyncio.sleep(0.02)

        assert agents_mod.agent_metadata["gem-adhoc-worker"]["status"] == "completed"
        assert res.transcript_path is not None
        tpath = Path(res.transcript_path)
        assert tpath.is_file()
        transcript_lines = [json.loads(line) for line in tpath.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert any(ev.get("type") == "message" and "Working in worktree" in ev.get("content", "") for ev in transcript_lines)

        while not q.empty():
            bus_events.append(q.get_nowait())

    event_types = {e.type for e in bus_events}
    assert AGENT_SPAWNED in event_types
    assert AGENT_COMPLETED in event_types


@pytest.mark.asyncio
async def test_gemini_spawn_marks_failed_on_nonzero_exit(tmp_path):
    import routers.agents as agents_mod
    from services.gemini_cli_provider import GeminiCliRuntimeProvider

    ext_repo = tmp_path / "ext_repo_fail"
    _init_git_repo(ext_repo)

    fake_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "error", "message": "boom"})],
        return_code=2,
        stderr_data=b"Fatal error",
        pid=64211,
    )

    with (
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/opt/homebrew/bin/gemini"),
        patch(
            "services.gemini_cli_provider.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_proc),
        ),
    ):
        await GeminiCliRuntimeProvider().spawn_subagent(
            name="gem-fail-worker",
            prompt="run failing task",
            isolation="none",
            repo_path=str(ext_repo),
        )
        for _ in range(50):
            if agents_mod.agent_metadata["gem-fail-worker"]["status"] == "failed":
                break
            await asyncio.sleep(0.02)

    assert agents_mod.agent_metadata["gem-fail-worker"]["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "signed_in,plan_seen,allow,expected",
    [
        # Signed in: the plan pays, never the key.
        (True, True, False, "plan"),
        (True, True, True, "plan"),
        # Signed out of a plan they use: stop and say so.
        (False, True, False, "refused"),
        # They said a key may step in.
        (False, True, True, "key"),
        # The key is this person's only way in, so using it is no surprise.
        (False, False, False, "key"),
    ],
)
async def test_gemini_agent_only_uses_the_paid_key_with_permission(
    tmp_path, monkeypatch, signed_in, plan_seen, allow, expected
):
    import routers.agents as agents_mod
    from services.gemini_cli_provider import GeminiCliRuntimeProvider
    from services.settings_store import settings_store

    ext_repo = tmp_path / "ext_repo_billing"
    _init_git_repo(ext_repo)
    monkeypatch.setenv("GEMINI_API_KEY", "paid-key")
    real_get = settings_store.get
    choices = {"allow_paid_fallback": allow, "gemini_plan_seen": plan_seen}
    monkeypatch.setattr(
        settings_store, "get", lambda k, d=None: choices[k] if k in choices else real_get(k, d)
    )
    start = AsyncMock(
        return_value=FakeSubprocess(stdout_lines=[_jsonl({"type": "result", "status": "success"})])
    )
    with (
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/opt/homebrew/bin/gemini"),
        patch("services.gemini_cli_provider._gemini_signed_in", return_value=signed_in),
        patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", new=start),
    ):
        spawn = GeminiCliRuntimeProvider().spawn_subagent(
            name="gem-billing",
            prompt="check status",
            isolation="worktree",
            repo_path=str(ext_repo),
            extra={"locks": ["README.md"]},
        )
        if expected == "refused":
            with pytest.raises(SpawnNotSupportedError) as refused:
                await spawn
            assert "signed out" in str(refused.value) and "Settings" in str(refused.value)
            start.assert_not_awaited()
            assert "gem-billing" not in agents_mod.agent_metadata
            assert not (ext_repo / ".youros" / "worktrees").exists()
            return
        await spawn
        for _ in range(50):
            if agents_mod.agent_metadata["gem-billing"]["status"] == "completed":
                break
            await asyncio.sleep(0.02)

    used = start.await_args.kwargs["env"].get("GEMINI_API_KEY")
    assert used == ("paid-key" if expected == "key" else None)


# ---------------------------------------------------------------------------
# 2. Native ostk handoff + ostk work activate & worktree reuse
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_and_task_runtime_handoff_reuses_worktree_and_records_receipts(
    tmp_path,
    _isolated_youros_home,
):
    import routers.agents as agents_mod
    import routers.tasks as tasks_mod
    from services.spawn_pipeline import pin_decision, provision_agent_worktree

    ext_repo = tmp_path / "handoff_repo"
    base_sha = _init_git_repo(ext_repo)

    # Provision initial worktree for a Claude agent and make a real commit inside it
    lease = provision_agent_worktree(ext_repo, "claude-origin-agent")
    wt_path = lease.worktree_path
    (wt_path / "feature_part1.py").write_text("PART_ONE = True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt_path), "add", "feature_part1.py"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(wt_path), "commit", "-m", "feat: part 1 progress (→3095)"],
        check=True,
        capture_output=True,
    )
    prior_commit_sha = subprocess.run(
        ["git", "-C", str(wt_path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert prior_commit_sha != base_sha

    # Write a failing pytest audit entry in the worktree's .ostk/audit.jsonl
    ostk_dir = wt_path / ".ostk"
    ostk_dir.mkdir(parents=True, exist_ok=True)
    (ostk_dir / "audit.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-11-13T20:10:00Z",
                "cmd": "pytest api/tests/test_part2.py",
                "exit_code": 1,
                "stderr": "AssertionError: part 2 missing",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # Pin an architectural decision for this repo
    pin_decision(
        repo_root=ext_repo,
        key="auth_strategy",
        value="oauth_first",
        reason="Preserve subscription quota before API key fallback",
    )

    # Register source Claude agent in agent_metadata
    agents_mod.agent_metadata["claude-origin-agent"] = {
        "status": "completed",
        "runtime": "claude",
        "model": "claude-sonnet-4-5",
        "repo_path": str(ext_repo),
        "worktree_path": str(wt_path),
        "branch_name": lease.branch_name,
        "worktree_branch": lease.branch_name,
        "base_sha": base_sha,
        "task_id": "→3095",
        "needle_id": "→3095",
        "prompt": "Build part 1 and part 2",
        "locks": ["feature_part1.py"],
    }

    ostk_cli_calls: list[list[str]] = []
    real_subprocess_run = subprocess.run

    def intercept_ostk_subprocess(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            ostk_cli_calls.append(list(cmd))
            if len(cmd) >= 2 and cmd[1] == "handoff":
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=0,
                    stdout=json.dumps({"ok": True, "target": cmd[2], "kernel_state": "synced"}),
                    stderr="",
                )
            if len(cmd) >= 3 and cmd[1] == "work" and cmd[2] == "activate":
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=0,
                    stdout="Needle →3095 active | Sphere: runtime-handoff | Blockers: none",
                    stderr="",
                )
        return real_subprocess_run(cmd, *args, **kwargs)

    captured_gemini_exec: dict = {}
    gem_proc = FakeSubprocess(
        stdout_lines=[
            _jsonl({"type": "init", "session_id": "gem-ho-1", "model": "gemini-3.1-pro-preview"}),
            _jsonl({"type": "message", "role": "assistant", "content": "Picked up from Claude commit!", "delta": True}),
            _jsonl({"type": "result", "status": "success", "stats": {"input_tokens": 80, "output_tokens": 25}}),
        ],
        return_code=0,
        pid=71001,
    )

    async def fake_gem_exec(*args, **kwargs):
        captured_gemini_exec["argv"] = list(args)
        captured_gemini_exec["cwd"] = kwargs.get("cwd")
        return gem_proc

    app = FastAPI()
    app.include_router(agents_mod.router, prefix="/api")
    app.include_router(tasks_mod.router, prefix="/api")

    with (
        patch("services.ostk_handoff.subprocess.run", side_effect=intercept_ostk_subprocess),
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/opt/homebrew/bin/gemini"),
        patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", side_effect=fake_gem_exec),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/claude-origin-agent/handoff-runtime",
                json={
                    "target_runtime": "gemini",
                    "target_model": "gemini-3.1-pro",
                    "task_id": "→3095",
                    "transition_note": "Finish part 2 and make pytest pass",
                },
            )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    new_agent = body["to_agent"]
    assert body["from_agent"] == "claude-origin-agent"
    assert body["target_runtime"] == "gemini"
    assert body["worktree_path"] == str(wt_path)
    assert body["branch_name"] == lease.branch_name
    assert body["base_sha"] == base_sha

    # Verify ostk handoff and ostk work activate were both invoked natively
    assert any(
        c[:2] == ["ostk", "handoff"]
        and any(arg.startswith("--transition=") for arg in c)
        and "--json" in c
        for c in ostk_cli_calls
    )
    assert any(c[:3] == ["ostk", "work", "activate"] and "→3095" in c for c in ostk_cli_calls)

    # Verify prior commit was preserved untouched in the reused worktree
    head_after = subprocess.run(
        ["git", "-C", str(wt_path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head_after == prior_commit_sha
    assert Path(captured_gemini_exec["cwd"]).resolve() == wt_path.resolve()

    # Verify composed handoff prompt carries git commit log, failing test receipt, pinned decision, and ostk briefing
    gem_argv = captured_gemini_exec["argv"]
    composed_prompt = gem_argv[gem_argv.index("-p") + 1]
    assert "part 1 progress" in composed_prompt
    assert "pytest api/tests/test_part2.py" in composed_prompt
    assert "auth_strategy" in composed_prompt
    assert "oauth_first" in composed_prompt
    assert "Sphere: runtime-handoff" in composed_prompt

    # Verify metadata linkage on both agents
    assert agents_mod.agent_metadata["claude-origin-agent"]["handed_off_to"] == new_agent
    new_meta = agents_mod.agent_metadata[new_agent]
    assert new_meta["handed_off_from"] == "claude-origin-agent"
    assert new_meta["source"] == "handoff"
    assert new_meta["runtime"] == "gemini"
    assert new_meta["worktree_path"] == str(wt_path)

    # Verify ~/.youros/memory/handoffs.jsonl record
    handoffs_file = _isolated_youros_home / "memory" / "handoffs.jsonl"
    assert handoffs_file.is_file()
    records = [json.loads(line) for line in handoffs_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(records) == 1
    assert records[0]["from_agent"] == "claude-origin-agent"
    assert records[0]["to_agent"] == new_agent
    assert records[0]["target_runtime"] == "gemini"
    assert records[0]["worktree_path"] == str(wt_path)
    assert records[0]["head_sha"] == prior_commit_sha

    # Let the Gemini handoff watcher complete before reverse handoff back to Claude.
    for _ in range(50):
        if agents_mod.agent_metadata[new_agent]["status"] == "completed":
            break
        await asyncio.sleep(0.01)

    # Now test reverse handoff via POST /api/tasks/{task_id}/handoff-runtime back to Claude!
    captured_claude_exec: dict = {}
    claude_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "result", "result": "Claude finished review"})],
        return_code=0,
        pid=71002,
    )

    async def fake_claude_exec(*args, **kwargs):
        captured_claude_exec["argv"] = list(args)
        captured_claude_exec["cwd"] = kwargs.get("cwd")
        return claude_proc

    with (
        patch("services.ostk_handoff.subprocess.run", side_effect=intercept_ostk_subprocess),
        patch("services.ostk_handoff._find_claude_binary", return_value="/usr/local/bin/claude"),
        patch("services.ostk_handoff.asyncio.create_subprocess_exec", side_effect=fake_claude_exec),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp2 = await client.post(
                "/api/tasks/3095/handoff-runtime",
                json={
                    "target_runtime": "claude",
                    "target_model": "claude-sonnet-4-5",
                    "transition_note": "Final verification pass on Claude",
                },
            )

    assert resp2.status_code == 200, resp2.text
    body2 = resp2.json()
    claude_agent = body2["to_agent"]
    assert body2["target_runtime"] == "claude"
    assert body2["worktree_path"] == str(wt_path)
    assert body2["branch_name"] == lease.branch_name
    assert Path(captured_claude_exec["cwd"]).resolve() == wt_path.resolve()
    assert captured_claude_exec["argv"][0] == "/usr/local/bin/claude"
    assert agents_mod.agent_metadata[claude_agent]["handed_off_from"] == new_agent
    assert agents_mod.agent_metadata[claude_agent]["source"] == "handoff"

    records2 = [json.loads(line) for line in handoffs_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(records2) == 2
    assert records2[1]["target_runtime"] == "claude"


# ---------------------------------------------------------------------------
# 3. Cross-Model Spec Critique & Spec Receipt Gate (api/routers/spec_critique.py)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_spec_cross_critique_catches_existing_file_listed_as_create(
    tmp_path,
    _isolated_youros_home,
):
    from routers import spec_critique

    ext_repo = tmp_path / "critique_repo"
    _init_git_repo(ext_repo)

    specs_dir = _isolated_youros_home / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    bad_spec = specs_dir / "dup-create-spec.md"
    bad_spec.write_text(
        "---\n"
        "title: Duplicate Create Plan\n"
        "status: spec\n"
        "tasks:\n"
        '  - "3095"\n'
        "---\n\n"
        "## Files\n"
        "- Create: `api/services/existing_mod.py`\n"
        "- Create: `api/services/brand_new_mod.py`\n\n"
        "## Acceptance criteria\n"
        "- [ ] Wire brand new module cleanly\n",
        encoding="utf-8",
    )

    good_spec = specs_dir / "clean-reuse-spec.md"
    good_spec.write_text(
        "---\n"
        "title: Clean Reuse Plan\n"
        "status: spec\n"
        "tasks:\n"
        '  - "3095"\n'
        "---\n\n"
        "## Files\n"
        "- Existing (reuse): `api/services/existing_mod.py`\n"
        "- Create: `api/services/brand_new_mod.py`\n\n"
        "## Acceptance criteria\n"
        "- [ ] Wire brand new module cleanly\n",
        encoding="utf-8",
    )

    app = FastAPI()
    app.include_router(spec_critique.router, prefix="/api")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_bad = await client.post(
            f"/api/specs/{bad_spec}/cross-critique",
            json={"reviewer_runtime": "gemini", "repo_path": str(ext_repo)},
        )
        assert r_bad.status_code == 200, r_bad.text
        d_bad = r_bad.json()
        assert d_bad["audit_clear"] is False
        assert "api/services/existing_mod.py" in d_bad["matched_existing_files"]
        assert "api/services/brand_new_mod.py" not in d_bad["matched_existing_files"]
        assert any("Existing (reuse)" in f.get("message", "") for f in d_bad["findings"])

        r_good = await client.post(
            f"/api/specs/{good_spec}/cross-critique",
            json={"reviewer_runtime": "gemini", "repo_path": str(ext_repo)},
        )
        assert r_good.status_code == 200, r_good.text
        d_good = r_good.json()
        assert d_good["audit_clear"] is True
        assert d_good["matched_existing_files"] == []


@pytest.mark.asyncio
async def test_spec_receipts_gate_blocks_unverified_and_passes_verified_tasks(
    tmp_path,
    _isolated_youros_home,
):
    from routers import spec_critique

    ext_repo = tmp_path / "receipt_repo"
    base_sha = _init_git_repo(ext_repo)

    specs_dir = _isolated_youros_home / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_file = specs_dir / "gated-feature.md"
    spec_file.write_text(
        "---\n"
        "title: Gated Feature\n"
        "status: spec\n"
        "tasks:\n"
        '  - "4101"\n'
        "---\n\n"
        "## Acceptance criteria\n"
        "- [ ] Must have cryptographic git + audit test receipt\n",
        encoding="utf-8",
    )

    app = FastAPI()
    app.include_router(spec_critique.router, prefix="/api")
    transport = ASGITransport(app=app)

    # 1. Before any commit or test run -> all_verified MUST be False
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.get(
            f"/api/specs/{spec_file}/receipts",
            params={"repo_path": str(ext_repo)},
        )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["all_verified"] is False
    assert len(d1["task_receipts"]) == 1
    assert d1["task_receipts"][0]["task_id"] == "4101"
    assert d1["task_receipts"][0]["verified"] is False

    # 2. Add attributed git commit + exit-0 pytest entry in .ostk/audit.jsonl
    (ext_repo / "gated_impl.py").write_text("READY = True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(ext_repo), "add", "gated_impl.py"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(ext_repo), "commit", "-m", "feat: ship gated feature (→4101)"],
        check=True,
        capture_output=True,
    )
    ostk_dir = ext_repo / ".ostk"
    ostk_dir.mkdir(parents=True, exist_ok=True)
    (ostk_dir / "audit.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-11-13T20:20:00Z",
                "cmd": "pytest api/tests/test_gated.py",
                "exit_code": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r2 = await client.get(
            f"/api/specs/{spec_file}/receipts",
            params={"repo_path": str(ext_repo), "base_sha": base_sha},
        )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["all_verified"] is True
    assert len(d2["task_receipts"]) == 1
    assert d2["task_receipts"][0]["verified"] is True
    assert "gated_impl.py" in d2["task_receipts"][0]["changed_files"]


@pytest.mark.asyncio
async def test_agents_spawn_endpoint_adhoc_gemini_never_400s(tmp_path, monkeypatch):
    import routers.agents as agents_mod

    ext_repo = tmp_path / "adhoc_ep_repo"
    _init_git_repo(ext_repo)
    monkeypatch.setenv("YOUROS_RUNTIME", "gemini")
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(ext_repo))

    fake_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "result", "status": "success", "stats": {"input_tokens": 5, "output_tokens": 5}})],
        return_code=0,
        pid=88101,
    )
    app = FastAPI()
    app.include_router(agents_mod.router, prefix="/api")

    with (
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/opt/homebrew/bin/gemini"),
        patch(
            "services.gemini_cli_provider.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_proc),
        ),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": "ep-adhoc-gemini",
                    "prompt": "Summarize repository structure",
                    "model": "gemini-3.1-pro",
                    "isolation": "none",
                },
            )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["name"] == "ep-adhoc-gemini"
    assert data["runtime"] == "gemini"


@pytest.mark.asyncio
async def test_runtime_handoff_degrades_cleanly_when_external_repo_lacks_ostk_dir(tmp_path):
    from services.ostk_handoff import execute_runtime_handoff

    ext_repo = tmp_path / "no_ostk_repo"
    _init_git_repo(ext_repo)

    real_run = subprocess.run

    def failing_ostk_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=1,
                stdout="",
                stderr="error: not an ostk workspace",
            )
        return real_run(cmd, *args, **kwargs)

    fake_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "result", "status": "success"})],
        return_code=0,
        pid=88102,
    )

    with (
        patch("services.ostk_handoff.subprocess.run", side_effect=failing_ostk_run),
        patch("services.gemini_cli_provider._find_gemini_binary", return_value="/opt/homebrew/bin/gemini"),
        patch(
            "services.gemini_cli_provider.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_proc),
        ),
    ):
        out = await execute_runtime_handoff(
            target_runtime="gemini",
            task_id="9999",
            repo_path=str(ext_repo),
            transition_note="Start fresh in external repo without .ostk",
            locks=["README.md"],
        )

    assert out["ok"] is True
    assert out["ostk_handoff"]["invoked"] is True
    assert out["ostk_handoff"]["ok"] is False
    assert Path(out["worktree_path"]).exists()


@pytest.mark.asyncio
async def test_codex_spawn_provisions_worktree_maps_policy_and_completes(tmp_path):
    import routers.agents as agents_mod
    from services import chatgpt_sign_in
    from services.codex_provider import CodexRuntimeProvider
    from services.event_bus import AGENT_COMPLETED, AGENT_SPAWNED, bus as event_bus

    ext_repo = tmp_path / "codex_spawn_repo"
    initial_sha = _init_git_repo(ext_repo)

    claude_calls: list[SpawnRequest] = []

    async def claude_only_spawner(req: SpawnRequest) -> SpawnResult:
        claude_calls.append(req)
        return SpawnResult(name=req.name)

    gate = asyncio.Event()
    fake_proc = FakeSubprocess(
        stdout_lines=[
            _jsonl({"type": "thread.started", "thread_id": "cx-sub-1"}),
            _jsonl({"type": "item.completed", "item": {"type": "agent_message", "text": "Done in worktree"}}),
            _jsonl({"type": "turn.completed", "usage": {"input_tokens": 40, "output_tokens": 15}}),
        ],
        return_code=0,
        pid=75210,
        finish_gate=gate,
    )

    captured_exec: dict = {}

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured_exec["argv"] = list(args)
        captured_exec["cwd"] = kwargs.get("cwd")
        captured_exec["env"] = dict(kwargs.get("env") or {})
        return fake_proc

    bus_events = []
    provider = CodexRuntimeProvider(spawn_fn=claude_only_spawner)
    async with event_bus.subscribe() as q:
        with (
            patch("services.codex_provider.find_program", return_value="/opt/homebrew/bin/codex"),
            patch.object(chatgpt_sign_in, "access_token", new=AsyncMock(return_value="cx-token-123")),
            patch("services.policy_enforcement.get_isolation_level", return_value="supervised"),
            patch("services.codex_provider.asyncio.create_subprocess_exec", side_effect=fake_create_subprocess_exec),
        ):
            res = await provider.spawn_subagent(
                SpawnRequest(
                    name="codex-wt-worker",
                    prompt="Add unit tests and commit",
                    model="gpt-5.4",
                    isolation="worktree",
                    repo_path=str(ext_repo),
                    extra={"locks": ["api/services/existing_mod.py"]},
                )
            )

        assert claude_calls == [], "Codex provider must NEVER invoke injected Claude spawn_fn"
        assert res.name == "codex-wt-worker"
        assert res.pid == 75210
        assert res.status == "running"
        assert res.base_sha == initial_sha
        assert res.worktree_path is not None
        wt_path = Path(res.worktree_path)
        assert wt_path.exists()

        argv = captured_exec["argv"]
        assert argv[:3] == ["/opt/homebrew/bin/codex", "exec", "--json"]
        assert "-C" in argv and Path(argv[argv.index("-C") + 1]).resolve() == wt_path.resolve()
        assert "-s" in argv and argv[argv.index("-s") + 1] == "workspace-write"
        assert "-m" in argv and argv[argv.index("-m") + 1] == "gpt-5.4"
        assert 'model_provider="openai_chatgpt_plan"' in argv
        assert captured_exec["env"].get("ACCESS_TOKEN") == "cx-token-123"
        assert Path(captured_exec["env"]["CODEX_HOME"]).name == "codex-home"

        meta = agents_mod.agent_metadata.get("codex-wt-worker")
        assert meta is not None
        assert meta["runtime"] == "codex"
        assert meta["status"] == "running"

        gate.set()
        for _ in range(50):
            if agents_mod.agent_metadata["codex-wt-worker"]["status"] == "completed":
                break
            await asyncio.sleep(0.02)

        assert agents_mod.agent_metadata["codex-wt-worker"]["status"] == "completed"
        assert agents_mod.agent_metadata["codex-wt-worker"]["tokens_used"] == 55
        assert res.transcript_path is not None
        assert "Done in worktree" in Path(res.transcript_path).read_text(encoding="utf-8")

        while not q.empty():
            bus_events.append(q.get_nowait())

    event_types = {e.type for e in bus_events}
    assert AGENT_SPAWNED in event_types
    assert AGENT_COMPLETED in event_types


@pytest.mark.asyncio
async def test_codex_spawn_policy_mapping_open_and_sealed(tmp_path):
    from services import chatgpt_sign_in
    from services.codex_provider import CodexRuntimeProvider

    ext_repo = tmp_path / "codex_policy_repo"
    _init_git_repo(ext_repo)
    argvs: list[list[str]] = []

    async def fake_exec(*args, **kwargs):
        argvs.append(list(args))
        return FakeSubprocess(stdout_lines=[_jsonl({"type": "turn.completed"})], return_code=0, pid=75212)

    provider = CodexRuntimeProvider()
    with (
        patch("services.codex_provider.find_program", return_value="/opt/homebrew/bin/codex"),
        patch.object(chatgpt_sign_in, "access_token", new=AsyncMock(return_value="cx-token")),
        patch("services.codex_provider.asyncio.create_subprocess_exec", side_effect=fake_exec),
    ):
        with patch("services.policy_enforcement.get_isolation_level", return_value="open"):
            await provider.spawn_subagent(name="cx-open", prompt="run", isolation="none", repo_path=str(ext_repo))
        with patch("services.policy_enforcement.get_isolation_level", return_value="sealed"):
            await provider.spawn_subagent(name="cx-sealed", prompt="run", isolation="none", repo_path=str(ext_repo))
        await asyncio.sleep(0.05)

    assert "--dangerously-bypass-approvals-and-sandbox" in argvs[0]
    assert "-s" in argvs[1] and argvs[1][argvs[1].index("-s") + 1] == "read-only"


@pytest.mark.asyncio
async def test_runtime_handoff_to_codex_dispatches_to_codex_runtime_provider(tmp_path):
    from services import chatgpt_sign_in
    from services.ostk_handoff import execute_runtime_handoff
    import routers.agents as agents_mod

    ext_repo = tmp_path / "codex_handoff_repo"
    _init_git_repo(ext_repo)

    real_run = subprocess.run

    def stub_ostk_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout='{"ok": true}', stderr="")
        return real_run(cmd, *args, **kwargs)

    captured: dict = {}
    fake_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}})],
        return_code=0,
        pid=75301,
    )

    async def fake_codex_exec(*args, **kwargs):
        captured["argv"] = list(args)
        captured["cwd"] = kwargs.get("cwd")
        return fake_proc

    with (
        patch("services.ostk_handoff.subprocess.run", side_effect=stub_ostk_run),
        patch("services.codex_provider.find_program", return_value="/opt/homebrew/bin/codex"),
        patch.object(chatgpt_sign_in, "access_token", new=AsyncMock(return_value="cx-handoff-tok")),
        patch("services.codex_provider.asyncio.create_subprocess_exec", side_effect=fake_codex_exec),
    ):
        out = await execute_runtime_handoff(
            target_runtime="codex",
            task_id="3282",
            repo_path=str(ext_repo),
            transition_note="Continue implementation on Codex",
            locks=["api/services/existing_mod.py"],
        )

    assert out["ok"] is True
    assert out["target_runtime"] == "codex"
    assert Path(out["worktree_path"]).exists()
    assert captured["argv"][:3] == ["/opt/homebrew/bin/codex", "exec", "--json"]
    assert Path(captured["cwd"]).resolve() == Path(out["worktree_path"]).resolve()
    assert agents_mod.agent_metadata[out["to_agent"]]["runtime"] == "codex"


@pytest.mark.asyncio
async def test_spec_receipts_empty_tasks_is_not_verified(tmp_path, _isolated_youros_home):
    from routers import spec_critique

    ext_repo = tmp_path / "empty_spec_repo"
    _init_git_repo(ext_repo)

    specs_dir = _isolated_youros_home / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    empty_spec = specs_dir / "unlinked-spec.md"
    empty_spec.write_text(
        "---\ntitle: Unlinked Spec\nstatus: spec\n---\n\n## Acceptance criteria\n- [ ] Build it\n",
        encoding="utf-8",
    )

    app = FastAPI()
    app.include_router(spec_critique.router, prefix="/api")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get(f"/api/specs/{empty_spec}/receipts", params={"repo_path": str(ext_repo)})

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["all_verified"] is False
    assert data["linked_task_count"] == 0
    assert data["missing_tasks_reason"]


# ---------------------------------------------------------------------------
# Codex and Gemini starts reserve files and names the way Claude starts do
# ---------------------------------------------------------------------------


class _Starts:
    """Start pretend Codex or Gemini agents through the real spawn endpoint."""

    def __init__(self, runtime: str, repo: Path) -> None:
        self.runtime = runtime
        self.repo = repo
        self.procs: list[FakeSubprocess] = []
        self.gates: list[asyncio.Event] = []
        self.launch_error: Exception | None = None
        self.launch_wait: asyncio.Event | None = None

    async def launch(self, *args, **kwargs):
        if self.launch_wait is not None:
            await self.launch_wait.wait()
        if self.launch_error is not None:
            raise self.launch_error
        gate = asyncio.Event()
        # Above any real process number, so it never matches a live program.
        proc = FakeSubprocess(stdout_lines=[], pid=90_000_000 + len(self.procs), finish_gate=gate)
        self.gates.append(gate)
        self.procs.append(proc)
        return proc

    async def start(self, name: str, **fields):
        import routers.agents as agents_mod
        from models.schemas import AgentSpawn

        fields.setdefault("isolation", "none")
        return await agents_mod.spawn_agent(AgentSpawn(name=name, prompt="Fix src/a.py", **fields))

    async def refused(self, name: str, **fields) -> dict:
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as err:
            await self.start(name, **fields)
        assert err.value.status_code == 409
        return err.value.detail

    async def finish(self, index: int = -1) -> None:
        self.gates[index].set()
        for _ in range(20):
            await asyncio.sleep(0)

    def provider(self):
        from services.codex_provider import CodexRuntimeProvider
        from services.gemini_cli_provider import GeminiCliRuntimeProvider

        return CodexRuntimeProvider() if self.runtime == "codex" else GeminiCliRuntimeProvider()


def _holders() -> dict[str, str]:
    from services import spawn_isolation

    return {key: held[0] for key, held in spawn_isolation._spawn_lock_holders.items()}


@pytest.fixture(params=["codex", "gemini"])
def starts(request, tmp_path, monkeypatch):
    from services import chatgpt_sign_in, codex_provider, gemini_cli_provider, spawn_isolation, spawn_throttle

    repo = tmp_path / "locks_repo"
    _init_git_repo(repo)
    made = _Starts(request.param, repo)
    monkeypatch.setenv("YOUROS_RUNTIME", request.param)
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(repo))
    monkeypatch.setattr(codex_provider, "find_program", lambda: "/fake/codex")
    monkeypatch.setattr(chatgpt_sign_in, "access_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(gemini_cli_provider, "_find_gemini_binary", lambda: "/fake/gemini")
    monkeypatch.setattr(gemini_cli_provider, "_gemini_signed_in", lambda: True)
    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", AsyncMock(return_value=0))
    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    spawn_isolation._reset_spawn_lock_registry_for_tests()
    with patch("asyncio.create_subprocess_exec", side_effect=made.launch):
        yield made
    spawn_isolation._reset_spawn_lock_registry_for_tests()


@pytest.mark.asyncio
async def test_start_is_refused_when_another_agent_holds_the_file(starts):
    from services.spawn_isolation import acquire_spawn_locks

    acquire_spawn_locks(spawn_id="claude-holder", locks=["src/a.py"])
    detail = await starts.refused("lock-two", locks=["src/a.py"], isolation="worktree")

    assert detail["error"] == "lock_conflict"
    assert detail["conflicts"] == [
        {"requested": "src/a.py", "held_by_spawn": "claude-holder", "held_path": "src/a.py"}
    ]
    assert starts.procs == []
    assert not (starts.repo / ".youros" / "worktrees").exists(), "refused before a worktree is made"
    assert _holders() == {"src/a.py": "claude-holder"}


@pytest.mark.asyncio
async def test_start_is_refused_when_a_person_holds_the_file(starts, monkeypatch):
    from services import spawn_isolation

    monkeypatch.setattr(
        spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[("src/a.py", "tori", "src/a.py")])
    )
    detail = await starts.refused("lock-manual", locks=["src/a.py"])
    assert detail["conflicts"][0]["held_by_spawn"] == "tori"
    assert starts.procs == [] and _holders() == {}


@pytest.mark.asyncio
async def test_reservation_is_saved_on_the_row_kept_by_the_sweep_and_freed_on_exit(starts):
    import routers.agents as agents_mod

    await starts.start("lock-one", locks=["src/a.py"])
    assert _holders() == {"src/a.py": "lock-one"}
    assert agents_mod.agent_metadata["lock-one"]["locks"] == ["src/a.py"]
    agents_mod._sweep_stale_locks_once()
    assert _holders() == {"src/a.py": "lock-one"}

    await starts.finish()
    assert _holders() == {}
    await starts.start("lock-next", locks=["src/a.py"])
    assert _holders() == {"src/a.py": "lock-next"}


@pytest.mark.asyncio
@pytest.mark.parametrize("locks", [None, [], ["*"]])
async def test_starts_that_reserve_nothing_keep_working(starts, locks):
    from fastapi import HTTPException

    await starts.start("free-one", locks=locks, isolation="none")
    await starts.start("free-two", locks=locks, isolation="none")
    assert len(starts.procs) == 2 and _holders() == {}

    with pytest.raises(HTTPException) as err:
        await starts.start("worktree-missing-locks", locks=locks, isolation="worktree")
    assert err.value.status_code == 400
    assert "locks" in str(err.value.detail).lower()
    assert len(starts.procs) == 2 and _holders() == {}


@pytest.mark.asyncio
async def test_failed_start_frees_its_files_and_its_name(starts):
    starts.launch_error = OSError("could not launch")
    with pytest.raises(OSError):
        await starts.start("lock-fail", locks=["src/a.py"])
    assert _holders() == {}

    starts.launch_error = None
    await starts.start("lock-fail", locks=["src/a.py"])
    assert _holders() == {"src/a.py": "lock-fail"}


@pytest.mark.asyncio
async def test_same_name_is_refused_until_its_process_ends(starts):
    await starts.start("twin", locks=["src/a.py"], isolation="worktree")
    detail = await starts.refused("twin", locks=["src/b.py"], isolation="worktree")
    assert detail["error"] == "agent_already_running" and "twin" in detail["message"]
    assert len(starts.procs) == 1
    assert _holders() == {"src/a.py": "twin"}, "the refusal must not touch the running agent's files"

    await starts.finish()
    await starts.start("twin", locks=["src/b.py"], isolation="worktree")
    assert len(starts.procs) == 2


@pytest.mark.asyncio
async def test_same_name_twice_at_once_starts_one_and_the_sweep_leaves_it_alone(starts):
    import routers.agents as agents_mod

    starts.launch_wait = asyncio.Event()
    first = asyncio.create_task(starts.start("double", locks=["src/a.py"]))
    for _ in range(200):
        if _holders():
            break
        await asyncio.sleep(0.01)
    # No row exists yet, which the sweep would normally read as "nobody owns this".
    agents_mod._sweep_stale_locks_once()
    assert _holders() == {"src/a.py": "double"}
    detail = await starts.refused("double", locks=["src/a.py"])
    assert detail["error"] == "agent_already_running"
    starts.launch_wait.set()
    await first
    assert len(starts.procs) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["running", "cancelled"])
async def test_same_name_is_refused_while_only_its_process_number_is_known(starts, status):
    """After a restart or a cancel yourOS has no handle, but the program may still run."""
    import routers.agents as agents_mod

    program = subprocess.Popen(["sleep", "30"])
    try:
        agents_mod.agent_metadata["survivor"] = {"status": status, "pid": program.pid}
        assert (await starts.refused("survivor"))["error"] == "agent_already_running"
    finally:
        program.kill()
        program.wait()
    await starts.start("survivor")
    assert len(starts.procs) == 1


@pytest.mark.asyncio
async def test_a_program_that_outlived_a_restart_is_known_by_its_worktree(starts, monkeypatch):
    import sys
    import routers.agents as agents_mod

    worktree = str(starts.repo / ".youros" / "worktrees" / "agent-outlived")
    monkeypatch.setattr(agents_mod, "_is_pid_my_child", lambda pid: False)
    program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", worktree])
    try:
        agents_mod.agent_metadata["outlived"] = {
            "status": "abandoned", "pid": program.pid, "worktree_path": worktree
        }
        assert (await starts.refused("outlived"))["error"] == "agent_already_running"
    finally:
        program.kill()
        program.wait()


@pytest.mark.asyncio
async def test_a_reused_process_number_does_not_block_a_finished_name(starts):
    import routers.agents as agents_mod

    # This test run itself is alive and is not one of our agents.
    agents_mod.agent_metadata["old-run"] = {"status": "completed", "pid": os.getpid(), "worktree_path": "/gone/agent-old-run"}
    await starts.start("old-run")
    assert len(starts.procs) == 1


@pytest.mark.asyncio
async def test_old_exit_does_not_free_a_newer_run(starts):
    import routers.agents as agents_mod

    await starts.start("again", locks=["src/a.py"])
    newer = FakeSubprocess(stdout_lines=[], pid=90_000_500)
    agents_mod.active_agents["again"] = newer
    await starts.finish()
    assert agents_mod.active_agents["again"] is newer
    assert _holders() == {"src/a.py": "again"}


@pytest.mark.asyncio
async def test_handoff_reuses_the_worktree_while_its_builder_still_holds_the_files(starts):
    from services.ostk_handoff import execute_runtime_handoff

    built = await starts.start("builder", locks=["src/a.py"], isolation="worktree")
    real_run = subprocess.run

    def no_ostk(cmd, *args, **kwargs):
        if cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="{}", stderr="")
        return real_run(cmd, *args, **kwargs)

    # Default Resume/Handoff while builder is live starts nothing and reports the active builder.
    with patch("services.ostk_handoff.subprocess.run", side_effect=no_ostk):
        blocked = await execute_runtime_handoff(target_runtime=starts.runtime, agent_name="builder")
    assert blocked["already_running"] is True
    assert blocked["active_agent"] == "builder"
    assert blocked["started"] is False
    assert len(starts.procs) == 1
    assert _holders() == {"src/a.py": "builder"}

    # Once builder finishes and frees src/a.py, handoff reuses the worktree and forwards builder's locks.
    await starts.finish(0)
    with patch("services.ostk_handoff.subprocess.run", side_effect=no_ostk):
        out = await execute_runtime_handoff(target_runtime=starts.runtime, agent_name="builder")
    assert out["worktree_path"] == built["worktree_path"]
    assert len(starts.procs) == 2
    assert _holders() == {"src/a.py": out["to_agent"]}


@pytest.mark.asyncio
async def test_handoff_that_names_files_waits_for_whoever_still_holds_them(starts):
    """Even its builder: taking the files over would leave a live builder unprotected."""
    from fastapi import HTTPException
    from services.spawn_isolation import acquire_spawn_locks

    built = await starts.start("builder", locks=["src/a.py"], isolation="worktree")

    async def repair(locks):
        return await starts.provider().spawn_subagent(
            SpawnRequest(
                name="builder-to-repair",
                prompt="Fix the findings",
                repo_path=str(starts.repo),
                extra={
                    "reuse_worktree_path": built["worktree_path"],
                    "handed_off_from": "builder",
                    "locks": locks,
                },
            )
        )

    acquire_spawn_locks(spawn_id="someone-else", locks=["src/b.py"])
    with pytest.raises(HTTPException) as err:
        await repair(["src/b.py"])
    assert err.value.detail["conflicts"][0]["held_by_spawn"] == "someone-else"

    with pytest.raises(HTTPException) as err:
        await repair(["src/a.py"])
    assert err.value.detail["conflicts"][0]["held_by_spawn"] == "builder"
    assert _holders()["src/a.py"] == "builder"

    await starts.finish(0)  # the builder ends, so the repair may have the file
    await repair(["src/a.py"])
    assert _holders() == {"src/b.py": "someone-else", "src/a.py": "builder-to-repair"}


@pytest.mark.asyncio
async def test_bringing_back_an_agent_ignores_a_reused_process_number(starts):
    import routers.agents as agents_mod

    # The old number now belongs to this test run, which is not the agent.
    agents_mod.agent_metadata["back"] = {
        "status": "recovering", "pid": os.getpid(), "worktree_path": "/gone/agent-back",
    }
    await starts.start("back")
    assert len(starts.procs) == 1


@pytest.mark.asyncio
async def test_a_new_run_does_not_inherit_the_files_of_the_last_one(starts):
    from services.spawn_isolation import acquire_spawn_locks

    acquire_spawn_locks(spawn_id="again", locks=["src/old.py"])  # left behind by a finished run
    await starts.start("again", locks=["src/new.py"])
    assert _holders() == {"src/new.py": "again"}


@pytest.mark.asyncio
async def test_an_old_run_ending_late_does_not_end_the_newer_runs_row(starts):
    import routers.agents as agents_mod

    await starts.start("again")
    newer = {"status": "running", "pid": 90_000_501}
    agents_mod.agent_metadata["again"] = newer
    await starts.finish()
    assert newer["status"] == "running"


@pytest.mark.asyncio
async def test_duplicate_refusal_never_strips_live_ostk_run_agent_locks(starts):
    import routers.agents as agents_mod
    from services.spawn_isolation import acquire_spawn_locks

    name = "live-ostk-runner"
    agents_mod.active_agents.pop(name, None)
    agents_mod.agent_metadata[name] = {
        "status": "running",
        "pid": os.getpid(),
    }
    ok, _, _ = acquire_spawn_locks(spawn_id=name, locks=["src/live.py"])
    assert ok

    detail = await starts.refused(name, locks=["src/other.py"])
    assert detail["error"] == "agent_already_running"
    assert _holders() == {"src/live.py": name}


@pytest.mark.asyncio
async def test_exited_in_memory_handle_does_not_fall_through_to_live_os_pid(starts):
    import routers.agents as agents_mod

    done_proc = FakeSubprocess(stdout_lines=[], pid=os.getpid())
    done_proc.returncode = 0
    agents_mod.active_agents["done-handle"] = done_proc
    agents_mod.agent_metadata["done-handle"] = {
        "status": "running",
        "pid": os.getpid(),
    }

    await starts.start("done-handle", locks=["src/reused.py"])
    assert len(starts.procs) == 1
    assert _holders() == {"src/reused.py": "done-handle"}


@pytest.mark.asyncio
async def test_cancel_during_spawn_announce_still_reaps_process_and_frees_locks(
    starts, monkeypatch
):
    import routers.agents as agents_mod
    from services.event_bus import AGENT_SPAWNED, bus as event_bus

    real_publish = event_bus.publish

    async def cancel_on_spawned(event_type: str, payload: dict) -> None:
        if event_type == AGENT_SPAWNED and payload.get("name") == "cancel-announce":
            raise asyncio.CancelledError("simulated disconnect during announce")
        await real_publish(event_type, payload)

    monkeypatch.setattr(event_bus, "publish", cancel_on_spawned)

    with pytest.raises(asyncio.CancelledError):
        await starts.provider().spawn_subagent(
            SpawnRequest(
                name="cancel-announce",
                prompt="Fix src/cancel_race.py",
                isolation="none",
                repo_path=str(starts.repo),
                extra={"locks": ["src/cancel_race.py"]},
            )
        )

    assert len(starts.procs) == 1
    assert "cancel-announce" in agents_mod.active_agents
    assert _holders() == {"src/cancel_race.py": "cancel-announce"}

    await starts.finish()
    for _ in range(50):
        if "cancel-announce" not in agents_mod.active_agents and not _holders():
            break
        await asyncio.sleep(0.01)

    assert starts.procs[0].returncode == 0
    assert "cancel-announce" not in agents_mod.active_agents
    assert _holders() == {}
    assert agents_mod.agent_metadata["cancel-announce"]["status"] == "completed"


@pytest.mark.asyncio
async def test_claude_handoff_guards_duplicate_start_and_cancel_during_announce(
    tmp_path, _isolated_youros_home, monkeypatch
):
    import routers.agents as agents_mod
    from fastapi import HTTPException
    from services import spawn_isolation
    from services.event_bus import AGENT_SPAWNED, bus as event_bus
    from services.ostk_handoff import execute_runtime_handoff

    ext_repo = tmp_path / "claude_ho_race_repo"
    _init_git_repo(ext_repo)

    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    spawn_isolation._reset_spawn_lock_registry_for_tests()

    real_run = subprocess.run

    def stub_ostk_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="{}", stderr="")
        return real_run(cmd, *args, **kwargs)

    # 1. If the minted Claude handoff target name is already mid-start, guard_agent_start refuses with 409.
    expected_name = "task-7711-claude"
    spawn_isolation._starting_agents.add(expected_name)
    try:
        with (
            patch("services.ostk_handoff.subprocess.run", side_effect=stub_ostk_run),
            patch("services.ostk_handoff._find_claude_binary", return_value="/usr/local/bin/claude"),
        ):
            with pytest.raises(HTTPException) as dup_err:
                await execute_runtime_handoff(
                    target_runtime="claude",
                    task_id="7711",
                    repo_path=str(ext_repo),
                    locks=["README.md"],
                )
        assert dup_err.value.status_code == 409
        assert dup_err.value.detail["error"] == "agent_already_running"
    finally:
        spawn_isolation._starting_agents.discard(expected_name)

    # 2. If AGENT_SPAWNED raises CancelledError after proc starts, watcher still reaps and cleans up.
    gate = asyncio.Event()
    claude_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "result", "result": "done"})],
        return_code=0,
        pid=71888,
        finish_gate=gate,
    )
    real_publish = event_bus.publish

    async def cancel_on_claude_spawned(event_type: str, payload: dict) -> None:
        if event_type == AGENT_SPAWNED and payload.get("name") == expected_name:
            raise asyncio.CancelledError("simulated cancel on claude handoff announce")
        await real_publish(event_type, payload)

    monkeypatch.setattr(event_bus, "publish", cancel_on_claude_spawned)

    with (
        patch("services.ostk_handoff.subprocess.run", side_effect=stub_ostk_run),
        patch("services.ostk_handoff._find_claude_binary", return_value="/usr/local/bin/claude"),
        patch(
            "services.ostk_handoff.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=claude_proc),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await execute_runtime_handoff(
                target_runtime="claude",
                task_id="7711",
                repo_path=str(ext_repo),
                locks=["README.md"],
            )

    assert expected_name in agents_mod.active_agents
    gate.set()
    for _ in range(50):
        if expected_name not in agents_mod.active_agents:
            break
        await asyncio.sleep(0.01)

    assert claude_proc.returncode == 0
    assert expected_name not in agents_mod.active_agents
    assert agents_mod.agent_metadata[expected_name]["status"] == "completed"
    spawn_isolation._reset_spawn_lock_registry_for_tests()


# ---------------------------------------------------------------------------
# Release 1C: Resume Work & Cross-Runtime Handoff Safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resume_handoff_while_first_agent_is_working_starts_nothing(tmp_path):
    """1C: Resume while the source agent is still live opens that agent and starts nothing."""
    import routers.agents as agents_mod
    from services.ostk_handoff import execute_runtime_handoff

    ext_repo = tmp_path / "live_resume_repo"
    base_sha = _init_git_repo(ext_repo)

    live_gate = asyncio.Event()
    live_proc = FakeSubprocess(stdout_lines=[], pid=91001, finish_gate=live_gate)
    agents_mod.active_agents["working-builder"] = live_proc
    agents_mod.agent_metadata["working-builder"] = {
        "status": "running",
        "runtime": "claude",
        "pid": 91001,
        "repo_path": str(ext_repo),
        "worktree_path": str(ext_repo),
        "branch_name": "main",
        "base_sha": base_sha,
        "locks": ["README.md"],
    }

    spawn_spy = AsyncMock(side_effect=AssertionError("Must not start a second agent while first is live"))
    with patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", new=spawn_spy):
        res = await execute_runtime_handoff(
            target_runtime="gemini",
            agent_name="working-builder",
        )

    assert res["already_running"] is True
    assert res["active_agent"] == "working-builder"
    assert res["started"] is False
    spawn_spy.assert_not_awaited()
    live_gate.set()


@pytest.mark.asyncio
async def test_two_concurrent_resume_presses_start_only_one_agent(tmp_path, monkeypatch):
    """1C: Two presses at once (Mac and phone together) start only one agent."""
    import routers.agents as agents_mod
    from services import spawn_isolation
    from services.ostk_handoff import execute_runtime_handoff
    from services.spawn_pipeline import provision_agent_worktree

    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    spawn_isolation._reset_spawn_lock_registry_for_tests()

    ext_repo = tmp_path / "double_press_repo"
    base_sha = _init_git_repo(ext_repo)
    lease = provision_agent_worktree(ext_repo, "origin-stopped")

    agents_mod.agent_metadata["origin-stopped"] = {
        "status": "completed",
        "runtime": "claude",
        "repo_path": str(ext_repo),
        "worktree_path": str(lease.worktree_path),
        "branch_name": lease.branch_name,
        "base_sha": base_sha,
        "locks": ["README.md"],
    }

    gate = asyncio.Event()
    started_procs: list[FakeSubprocess] = []

    async def _fake_gem_exec(*args, **kwargs):
        p = FakeSubprocess(stdout_lines=[], pid=92000 + len(started_procs), finish_gate=gate)
        started_procs.append(p)
        return p

    real_run = subprocess.run

    def _stub_ostk(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="{}", stderr="")
        return real_run(cmd, *args, **kwargs)

    try:
        with (
            patch("services.ostk_handoff.subprocess.run", side_effect=_stub_ostk),
            patch("services.gemini_cli_provider._find_gemini_binary", return_value="/fake/gemini"),
            patch("services.gemini_cli_provider._gemini_signed_in", return_value=True),
            patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", side_effect=_fake_gem_exec),
        ):
            r1, r2 = await asyncio.gather(
                execute_runtime_handoff(target_runtime="gemini", agent_name="origin-stopped"),
                execute_runtime_handoff(target_runtime="gemini", agent_name="origin-stopped"),
            )
        results = [r1, r2]
        started = [r for r in results if r.get("started") is not False and r.get("ok") is True]
        blocked = [r for r in results if r.get("already_running") is True and r.get("started") is False]
        assert len(started) == 1
        assert len(blocked) == 1
        assert len(started_procs) == 1
    finally:
        gate.set()
        await asyncio.sleep(0.05)
        spawn_isolation._reset_spawn_lock_registry_for_tests()


@pytest.mark.asyncio
async def test_resume_handoff_preserves_uncommitted_new_and_deleted_files_and_previews_cleanly(
    tmp_path, monkeypatch
):
    """1C: Uncommitted, new, and deleted files stay byte-identical; preview changes nothing on disk; neutral wording + plan/findings/checks included."""
    import routers.agents as agents_mod
    from services import spawn_isolation
    from services.ostk_handoff import build_handoff_preview, execute_runtime_handoff
    from services.spawn_pipeline import provision_agent_worktree

    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    spawn_isolation._reset_spawn_lock_registry_for_tests()

    ext_repo = tmp_path / "dirty_resume_repo"
    base_sha = _init_git_repo(ext_repo)
    lease = provision_agent_worktree(ext_repo, "dirty-origin")
    wt = lease.worktree_path

    # Create modified, untracked (new), and deleted files in the worktree without committing
    (wt / "README.md").write_text("# Edited in progress\nLine two\n", encoding="utf-8")
    (wt / "draft_helper.py").write_text("DRAFT = 'keep me'\n", encoding="utf-8")
    (wt / "api" / "services" / "existing_mod.py").unlink()

    agents_mod.agent_metadata["dirty-origin"] = {
        "status": "failed",
        "runtime": "claude",
        "repo_path": str(ext_repo),
        "worktree_path": str(wt),
        "branch_name": lease.branch_name,
        "base_sha": base_sha,
        "locks": ["README.md", "draft_helper.py", "api/services/existing_mod.py"],
        "prompt": "Finish helper refactor",
    }

    # 1. Preview changes nothing on disk and reports uncommitted files + plan version + findings + checks
    preview = build_handoff_preview(
        target_runtime="gemini",
        agent_name="dirty-origin",
        spec_revision="rev-7",
        open_findings=["Missing edge-case validation on empty input"],
        outstanding_checks=["pytest api/tests/test_helper.py"],
    )
    assert preview["spec_revision"] == "rev-7"
    assert preview["open_findings"] == ["Missing edge-case validation on empty input"]
    assert preview["outstanding_checks"] == ["pytest api/tests/test_helper.py"]
    by_path = {item["path"]: item["status"] for item in preview["uncommitted_files"]}
    assert by_path["README.md"] == "modified"
    assert by_path["draft_helper.py"] == "untracked"
    assert by_path["api/services/existing_mod.py"] == "deleted"
    assert preview["requires_new_ai_consent"] is True

    # Verify preview touched nothing on disk
    assert (wt / "README.md").read_text(encoding="utf-8") == "# Edited in progress\nLine two\n"
    assert (wt / "draft_helper.py").read_text(encoding="utf-8") == "DRAFT = 'keep me'\n"
    assert not (wt / "api" / "services" / "existing_mod.py").exists()

    captured_gem: dict = {}
    gem_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "result", "status": "success"})],
        return_code=0,
        pid=93111,
    )

    async def _fake_gem(*args, **kwargs):
        captured_gem["argv"] = list(args)
        return gem_proc

    real_run = subprocess.run

    def _stub_ostk(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="{}", stderr="")
        return real_run(cmd, *args, **kwargs)

    try:
        with (
            patch("services.ostk_handoff.subprocess.run", side_effect=_stub_ostk),
            patch("services.gemini_cli_provider._find_gemini_binary", return_value="/fake/gemini"),
            patch("services.gemini_cli_provider._gemini_signed_in", return_value=True),
            patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", side_effect=_fake_gem),
        ):
            out = await execute_runtime_handoff(
                target_runtime="gemini",
                agent_name="dirty-origin",
                spec_revision="rev-7",
                open_findings=["Missing edge-case validation on empty input"],
                outstanding_checks=["pytest api/tests/test_helper.py"],
            )
        assert out["ok"] is True
        assert out["started"] is True
        # Files remain byte-for-byte identical after handoff!
        assert (wt / "README.md").read_text(encoding="utf-8") == "# Edited in progress\nLine two\n"
        assert (wt / "draft_helper.py").read_text(encoding="utf-8") == "DRAFT = 'keep me'\n"
        assert not (wt / "api" / "services" / "existing_mod.py").exists()

        # Verify Locks forwarded to new agent metadata
        new_meta = agents_mod.agent_metadata[out["to_agent"]]
        assert new_meta["locks"] == ["README.md", "draft_helper.py", "api/services/existing_mod.py"]

        # Verify prompt includes neutral uncommitted files, spec_revision, open_findings, outstanding_checks, and zero em-dashes
        argv = captured_gem["argv"]
        prompt_sent = argv[argv.index("-p") + 1]
        assert "\u2014" not in prompt_sent
        assert "README.md" in prompt_sent
        assert "draft_helper.py" in prompt_sent
        assert "api/services/existing_mod.py" in prompt_sent
        assert "rev-7" in prompt_sent
        assert "Missing edge-case validation on empty input" in prompt_sent
        assert "pytest api/tests/test_helper.py" in prompt_sent
    finally:
        await asyncio.sleep(0.05)
        spawn_isolation._reset_spawn_lock_registry_for_tests()


@pytest.mark.asyncio
async def test_resume_handoff_missing_folder_starts_nothing_until_confirmed(tmp_path, monkeypatch):
    """1C: When the recorded worktree folder is missing on disk, nothing starts until confirm_recreate_from_commit=True."""
    import shutil
    import routers.agents as agents_mod
    from services import spawn_isolation
    from services.ostk_handoff import execute_runtime_handoff
    from services.spawn_pipeline import provision_agent_worktree

    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    spawn_isolation._reset_spawn_lock_registry_for_tests()

    ext_repo = tmp_path / "missing_wt_repo"
    base_sha = _init_git_repo(ext_repo)
    lease = provision_agent_worktree(ext_repo, "vanished-origin")
    wt = lease.worktree_path
    (wt / "saved_in_commit.py").write_text("SAVED = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt), "add", "saved_in_commit.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(wt), "commit", "-m", "feat: saved commit"], check=True, capture_output=True)
    saved_commit = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()

    # Simulate the folder disappearing on disk while the branch commit still exists in git
    shutil.rmtree(wt)
    assert not wt.exists()

    agents_mod.agent_metadata["vanished-origin"] = {
        "status": "abandoned",
        "runtime": "claude",
        "repo_path": str(ext_repo),
        "worktree_path": str(wt),
        "branch_name": lease.branch_name,
        "base_sha": base_sha,
        "locks": ["saved_in_commit.py"],
    }

    spawn_spy = AsyncMock(side_effect=AssertionError("Must not start when worktree folder is missing"))
    with patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", new=spawn_spy):
        paused = await execute_runtime_handoff(
            target_runtime="gemini",
            agent_name="vanished-origin",
        )

    assert paused["worktree_missing"] is True
    assert paused["missing_path"] == str(wt)
    assert paused["last_commit"] == saved_commit
    assert paused["started"] is False
    spawn_spy.assert_not_awaited()

    # Once person confirms recreating from commit, handoff recreates worktree from saved_commit and starts!
    gem_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "result", "status": "success"})],
        return_code=0,
        pid=94222,
    )
    real_run = subprocess.run

    def _stub_ostk(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="{}", stderr="")
        return real_run(cmd, *args, **kwargs)

    try:
        with (
            patch("services.ostk_handoff.subprocess.run", side_effect=_stub_ostk),
            patch("services.gemini_cli_provider._find_gemini_binary", return_value="/fake/gemini"),
            patch("services.gemini_cli_provider._gemini_signed_in", return_value=True),
            patch(
                "services.gemini_cli_provider.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=gem_proc),
            ),
        ):
            resumed = await execute_runtime_handoff(
                target_runtime="gemini",
                agent_name="vanished-origin",
                confirm_recreate_from_commit=True,
            )
        assert resumed["ok"] is True
        assert resumed["started"] is True
        recreated_wt = Path(resumed["worktree_path"])
        assert recreated_wt.is_dir()
        assert (recreated_wt / "saved_in_commit.py").read_text(encoding="utf-8") == "SAVED = 1\n"
    finally:
        await asyncio.sleep(0.05)
        spawn_isolation._reset_spawn_lock_registry_for_tests()


@pytest.mark.asyncio
async def test_resume_handoff_uses_saved_project_over_open_project_and_enforces_new_ai_consent(
    tmp_path, monkeypatch
):
    """1C + 3A: Saved project is used even when another project is open; switching AIs without approved_new_ai_context=True starts nothing."""
    import routers.agents as agents_mod
    from services import settings_store as ss_mod, spawn_isolation
    from services.ostk_handoff import execute_runtime_handoff
    from services.spawn_pipeline import provision_agent_worktree

    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    spawn_isolation._reset_spawn_lock_registry_for_tests()

    project_a = tmp_path / "saved_project_a"
    project_b = tmp_path / "currently_open_project_b"
    sha_a = _init_git_repo(project_a)
    _init_git_repo(project_b)
    lease_a = provision_agent_worktree(project_a, "proj-a-builder")

    # Another project (Project B) is currently open in Settings AND OSTK_PROJECT_ROOT!
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(project_b))
    monkeypatch.setattr(
        ss_mod.settings_store,
        "load",
        lambda: {"active_repo_path": str(project_b)},
    )

    agents_mod.agent_metadata["proj-a-builder"] = {
        "status": "completed",
        "runtime": "claude",
        "repo_path": str(project_a),
        "worktree_path": str(lease_a.worktree_path),
        "branch_name": lease_a.branch_name,
        "base_sha": sha_a,
        "locks": ["README.md"],
    }

    # 1. Automated switch to a DIFFERENT AI (claude -> gemini) with approved_new_ai_context=False must NOT start!
    forbid_exec = AsyncMock(side_effect=AssertionError("New AI must never receive project context without approval"))
    with patch("services.gemini_cli_provider.asyncio.create_subprocess_exec", new=forbid_exec):
        unapproved = await execute_runtime_handoff(
            target_runtime="gemini",
            agent_name="proj-a-builder",
            approved_new_ai_context=False,
        )
    assert unapproved["started"] is False
    assert unapproved["consent_required"] is True
    assert unapproved["from_runtime"] == "claude"
    assert unapproved["target_runtime"] == "gemini"
    forbid_exec.assert_not_awaited()

    # 2. With approved_new_ai_context=True, it starts in saved Project A (never Project B)!
    gem_proc = FakeSubprocess(
        stdout_lines=[_jsonl({"type": "result", "status": "success"})],
        return_code=0,
        pid=95333,
    )
    real_run = subprocess.run

    def _stub_ostk(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ostk":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="{}", stderr="")
        return real_run(cmd, *args, **kwargs)

    try:
        with (
            patch("services.ostk_handoff.subprocess.run", side_effect=_stub_ostk),
            patch("services.gemini_cli_provider._find_gemini_binary", return_value="/fake/gemini"),
            patch("services.gemini_cli_provider._gemini_signed_in", return_value=True),
            patch(
                "services.gemini_cli_provider.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=gem_proc),
            ),
        ):
            approved = await execute_runtime_handoff(
                target_runtime="gemini",
                agent_name="proj-a-builder",
                approved_new_ai_context=True,
            )
        assert approved["ok"] is True
        assert approved["started"] is True
        assert Path(approved["repo_path"]).resolve() == project_a.resolve()
        assert Path(approved["worktree_path"]).resolve() == lease_a.worktree_path.resolve()
    finally:
        await asyncio.sleep(0.05)
        spawn_isolation._reset_spawn_lock_registry_for_tests()

