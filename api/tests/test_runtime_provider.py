"""Tests for the runtime-provider abstraction (Wave 8, →1891, →1892, →1896).

Background (plain language)
---------------------------
myOS spawns "subagents" — child processes that go off and do a piece of
work (research, a code edit, a build). Today that spawn logic is wired
directly to one runtime: the local ``claude`` Code program. Wave 8 wants
myOS to be able to run on more than one runtime (for example a future
Gemini CLI), and to know up front WHICH features each runtime supports —
some runtimes have plan mode and a live monitor, others do not.

``services.runtime_provider`` introduces that seam:

  * ``Feature`` — the named capabilities a runtime may or may not have
    (subagents, hooks, streaming, isolation, worktrees, plan_mode,
    monitor) — exactly the set enumerated in needle →1892.
  * ``RuntimeProvider`` — a Protocol (an interface) with two members:
      - ``spawn_subagent(...)`` — start a child agent.
      - ``features()`` — return the set of Feature values this runtime
        supports, so callers can adapt instead of crashing.
  * ``DefaultRuntimeProvider`` — the concrete provider that wraps the
    CURRENT claude-code spawn behaviour and reports the full feature set.
  * ``ReducedRuntimeProvider`` — a deliberately smaller reference
    provider (no plan_mode, no monitor) used to prove that switching
    providers changes the capability map without breaking spawn (→1896).

These tests do NOT touch the real spawn path in ``api/routers/agents.py``;
the default provider's spawn function is injectable so we exercise the
seam without launching any subprocess.
"""
from __future__ import annotations

import inspect

import pytest

from services.runtime_provider import (
    DefaultRuntimeProvider,
    Feature,
    ReducedRuntimeProvider,
    RuntimeProvider,
    SpawnRequest,
    SpawnResult,
    default_provider,
)


# --------------------------------------------------------------------------
# Feature enum (→1892)
# --------------------------------------------------------------------------

def test_feature_enum_has_exactly_the_seven_wave8_capabilities():
    """→1892 enumerates the capability set verbatim."""
    expected = {
        "subagents",
        "hooks",
        "streaming",
        "isolation",
        "worktrees",
        "plan_mode",
        "monitor",
    }
    assert {f.value for f in Feature} == expected


def test_feature_members_are_accessible_by_name():
    assert Feature.SUBAGENTS.value == "subagents"
    assert Feature.PLAN_MODE.value == "plan_mode"
    assert Feature.MONITOR.value == "monitor"


# --------------------------------------------------------------------------
# Protocol shape (→1891)
# --------------------------------------------------------------------------

def test_runtime_provider_is_a_runtime_checkable_protocol():
    # A class implementing both methods should satisfy isinstance(), and a
    # class missing them should not. This is the contract callers rely on.
    assert isinstance(DefaultRuntimeProvider(), RuntimeProvider)

    class NotAProvider:
        pass

    assert not isinstance(NotAProvider(), RuntimeProvider)


def test_protocol_declares_spawn_subagent_and_features():
    members = set(dir(RuntimeProvider))
    assert "spawn_subagent" in members
    assert "features" in members


def test_default_provider_factory_returns_default_provider():
    assert isinstance(default_provider(), DefaultRuntimeProvider)
    assert isinstance(default_provider(), RuntimeProvider)


# --------------------------------------------------------------------------
# features() per provider (→1896 — each provider reports correct set)
# --------------------------------------------------------------------------

def test_default_provider_reports_the_full_feature_set():
    feats = DefaultRuntimeProvider().features()
    assert feats == set(Feature)
    # supports() is the ergonomic query helper.
    assert DefaultRuntimeProvider().supports(Feature.PLAN_MODE)
    assert DefaultRuntimeProvider().supports(Feature.MONITOR)


def test_reduced_provider_drops_plan_mode_and_monitor():
    feats = ReducedRuntimeProvider().features()
    assert Feature.PLAN_MODE not in feats
    assert Feature.MONITOR not in feats
    # It still supports the core spawn-loop features.
    assert Feature.SUBAGENTS in feats
    assert Feature.HOOKS in feats
    assert Feature.STREAMING in feats
    assert not ReducedRuntimeProvider().supports(Feature.PLAN_MODE)


def test_features_returns_a_set_not_a_mutable_alias():
    """Mutating a returned feature set must not corrupt the provider."""
    p = DefaultRuntimeProvider()
    feats = p.features()
    feats.discard(Feature.MONITOR)
    # Second call is unaffected by the caller's mutation.
    assert Feature.MONITOR in p.features()


def test_switching_providers_changes_capability_map_without_error():
    """→1896: switching providers does not break spawn; capability map differs."""
    providers = [DefaultRuntimeProvider(), ReducedRuntimeProvider()]
    maps = [p.features() for p in providers]
    assert maps[0] != maps[1]
    # Both can still describe their own capabilities and spawn.
    for p in providers:
        assert isinstance(p.features(), set)
        assert p.supports(Feature.SUBAGENTS)


# --------------------------------------------------------------------------
# spawn_subagent (→1891) — seam wraps current behaviour, injectable
# --------------------------------------------------------------------------

def test_spawn_request_carries_the_core_spawn_fields():
    req = SpawnRequest(name="agent-x", prompt="do the thing")
    assert req.name == "agent-x"
    assert req.prompt == "do the thing"
    # Sensible defaults mirroring AgentSpawn.
    assert req.model == "sonnet"
    assert req.isolation is None


@pytest.mark.asyncio
async def test_default_provider_spawn_delegates_to_injected_spawn_fn():
    """The default provider wraps current behaviour through an injected
    spawn callable so we can model the seam without launching a process."""
    calls = []

    async def fake_spawn(req: SpawnRequest) -> SpawnResult:
        calls.append(req)
        return SpawnResult(name=req.name, pid=4242, status="running")

    provider = DefaultRuntimeProvider(spawn_fn=fake_spawn)
    req = SpawnRequest(name="agent-y", prompt="research X", model="opus")
    result = await provider.spawn_subagent(req)

    assert len(calls) == 1
    assert calls[0] is req
    assert isinstance(result, SpawnResult)
    assert result.name == "agent-y"
    assert result.pid == 4242
    assert result.status == "running"


@pytest.mark.asyncio
async def test_default_provider_spawn_accepts_kwargs_form():
    """Callers may pass fields directly instead of building a SpawnRequest."""
    seen = {}

    async def fake_spawn(req: SpawnRequest) -> SpawnResult:
        seen["name"] = req.name
        seen["isolation"] = req.isolation
        return SpawnResult(name=req.name, status="running")

    provider = DefaultRuntimeProvider(spawn_fn=fake_spawn)
    result = await provider.spawn_subagent(name="agent-z", prompt="p", isolation="worktree")
    assert seen == {"name": "agent-z", "isolation": "worktree"}
    assert result.name == "agent-z"


@pytest.mark.asyncio
async def test_default_provider_spawn_without_injected_fn_raises_not_implemented():
    """With no spawn_fn wired, the default provider must fail loudly rather
    than silently no-op. Wiring the real spawn path is a later (deferred)
    pass (→1895); until then an unwired provider raises."""
    provider = DefaultRuntimeProvider()
    with pytest.raises(NotImplementedError):
        await provider.spawn_subagent(name="agent-q", prompt="p")


def test_spawn_subagent_signature_is_stable():
    sig = inspect.signature(DefaultRuntimeProvider.spawn_subagent)
    # (self, request=None, /, **fields) — request optional, kwargs accepted.
    params = list(sig.parameters)
    assert params[0] == "self"
    assert "request" in params


# --------------------------------------------------------------------------
# Named provider feature sets (→2145: claude_code_provider + gemini_cli_provider)
# --------------------------------------------------------------------------

def test_claude_code_provider_reports_full_feature_set():
    from services.claude_code_provider import ClaudeCodeRuntimeProvider
    p = ClaudeCodeRuntimeProvider()
    assert isinstance(p, RuntimeProvider)
    assert p.features() == set(Feature)
    assert p.supports(Feature.PLAN_MODE)
    assert p.supports(Feature.WORKTREES)
    assert p.supports(Feature.MONITOR)


def test_gemini_cli_provider_reports_correct_subset():
    from services.gemini_cli_provider import GeminiCliRuntimeProvider
    p = GeminiCliRuntimeProvider()
    assert isinstance(p, RuntimeProvider)
    feats = p.features()
    # Gemini CLI streams tokens and runs subagents in isolated worktrees via spawn_pipeline (->3095).
    assert Feature.STREAMING in feats
    assert Feature.SUBAGENTS in feats
    assert Feature.ISOLATION in feats
    assert Feature.WORKTREES in feats
    # Gemini CLI lacks plan mode, hooks, and live monitor.
    assert Feature.PLAN_MODE not in feats
    assert Feature.MONITOR not in feats
    assert Feature.HOOKS not in feats


def test_switching_between_claude_code_and_gemini_providers_changes_features():
    from services.claude_code_provider import ClaudeCodeRuntimeProvider
    from services.gemini_cli_provider import GeminiCliRuntimeProvider
    cc = ClaudeCodeRuntimeProvider()
    ge = GeminiCliRuntimeProvider()
    # Feature sets must differ.
    assert cc.features() != ge.features()
    # Both satisfy the RuntimeProvider Protocol.
    assert isinstance(cc, RuntimeProvider)
    assert isinstance(ge, RuntimeProvider)


def test_codex_runtime_provider_features_and_default_provider_selection(monkeypatch):
    from services.codex_provider import CodexRuntimeProvider
    from services.settings_store import settings_store

    p = CodexRuntimeProvider()
    assert isinstance(p, RuntimeProvider)
    assert p.display_name == "Codex"
    assert p.features() == {
        Feature.STREAMING,
        Feature.SUBAGENTS,
        Feature.ISOLATION,
        Feature.WORKTREES,
    }
    assert Feature.PLAN_MODE not in p.features()
    assert Feature.MONITOR not in p.features()
    assert Feature.HOOKS not in p.features()

    monkeypatch.delenv("YOUROS_RUNTIME", raising=False)
    monkeypatch.setattr(
        settings_store,
        "get",
        lambda key, default=None: "codex" if key == "default_provider" else default,
    )
    selected = default_provider()
    assert isinstance(selected, CodexRuntimeProvider)

    monkeypatch.setenv("YOUROS_RUNTIME", "codex")
    assert isinstance(default_provider(), CodexRuntimeProvider)


# --------------------------------------------------------------------------
# Release 3A + 1.0: Per-step AI choice without silent switching & repo_path
# --------------------------------------------------------------------------


def test_spawn_request_and_schemas_carry_release_3a_and_repo_path_fields():
    from models.schemas import (
        AgentSpawn,
        CommitCreate,
        TaskClose,
        TaskDeleteAll,
        TaskLink,
        TaskReorder,
        TaskUpdate,
    )

    body = AgentSpawn(
        name="step-worker",
        prompt="Implement feature",
        provider="codex",
        repo_path="/tmp/project-a",
        reuse_worktree_path="/tmp/project-a/.youros/worktrees/agent-1",
        reuse_branch_name="worktree-agent-1",
        keep_worktree=True,
        read_only=False,
        workflow_step_id="step-implement",
        attempt_id="try-1",
        locks=["src/app.py"],
    )
    assert body.provider == "codex"
    assert body.repo_path == "/tmp/project-a"
    assert body.reuse_worktree_path == "/tmp/project-a/.youros/worktrees/agent-1"
    assert body.reuse_branch_name == "worktree-agent-1"
    assert body.keep_worktree is True
    assert body.read_only is False
    assert body.workflow_step_id == "step-implement"
    assert body.attempt_id == "try-1"

    req = SpawnRequest(
        name="step-worker",
        prompt="Implement feature",
        provider="codex",
        repo_path="/tmp/project-a",
        reuse_worktree_path="/tmp/project-a/.youros/worktrees/agent-1",
        reuse_branch_name="worktree-agent-1",
        keep_worktree=True,
        read_only=True,
        workflow_step_id="step-verify",
        attempt_id="try-2",
    )
    assert req.provider == "codex"
    assert req.repo_path == "/tmp/project-a"
    assert req.reuse_worktree_path == "/tmp/project-a/.youros/worktrees/agent-1"
    assert req.reuse_branch_name == "worktree-agent-1"
    assert req.keep_worktree is True
    assert req.read_only is True
    assert req.workflow_step_id == "step-verify"
    assert req.attempt_id == "try-2"

    assert TaskClose(reason="done", repo_path="/tmp/project-a").repo_path == "/tmp/project-a"
    assert TaskUpdate(title="New", repo_path="/tmp/project-a").repo_path == "/tmp/project-a"
    assert (
        TaskReorder(task_id="1", new_priority="P0", position=0, repo_path="/tmp/project-a").repo_path
        == "/tmp/project-a"
    )
    assert TaskLink(target="2", repo_path="/tmp/project-a").repo_path == "/tmp/project-a"
    assert TaskDeleteAll(repo_path="/tmp/project-a").repo_path == "/tmp/project-a"
    assert CommitCreate(message="feat: x", repo_path="/tmp/project-a").repo_path == "/tmp/project-a"


def test_default_provider_honors_explicit_requested_provider_over_settings(monkeypatch):
    from unittest.mock import patch

    from services import chatgpt_sign_in, codex_provider, gemini_cli_provider
    from services.claude_code_provider import ClaudeCodeRuntimeProvider
    from services.codex_provider import CodexRuntimeProvider
    from services.gemini_cli_provider import (
        GeminiCliRuntimeProvider,
        reset_gemini_cli_unsupported_state,
    )
    from services.settings_store import settings_store

    reset_gemini_cli_unsupported_state()
    monkeypatch.delenv("YOUROS_RUNTIME", raising=False)
    monkeypatch.setattr(
        settings_store,
        "get",
        lambda key, default=None: "claude" if key == "default_provider" else default,
    )
    monkeypatch.setattr(codex_provider, "find_program", lambda: "/fake/codex")
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "a@b.c", "waiting": False, "problem": ""},
    )
    monkeypatch.setattr(gemini_cli_provider, "_find_gemini_binary", lambda: "/fake/gemini")
    monkeypatch.setattr(gemini_cli_provider, "_gemini_signed_in", lambda: True)

    with patch("services.claude_code_provider._find_claude_binary", return_value="/fake/claude"):
        assert isinstance(default_provider(requested_provider="codex"), CodexRuntimeProvider)
        assert isinstance(default_provider(requested_provider="gemini"), GeminiCliRuntimeProvider)
        assert isinstance(default_provider(requested_provider="claude"), ClaudeCodeRuntimeProvider)
        assert isinstance(default_provider(requested_provider=None), ClaudeCodeRuntimeProvider)


def test_default_provider_never_silently_switches_unavailable_explicit_or_strict_provider(
    monkeypatch,
):
    from fastapi import HTTPException

    from services import chatgpt_sign_in, codex_provider, gemini_cli_provider
    from services.gemini_cli_provider import (
        mark_gemini_cli_unsupported,
        reset_gemini_cli_unsupported_state,
    )
    from services.runtime_provider import get_provider_availability
    from services.settings_store import settings_store

    monkeypatch.delenv("YOUROS_RUNTIME", raising=False)
    monkeypatch.setattr(
        settings_store,
        "get",
        lambda key, default=None: "gemini" if key == "default_provider" else default,
    )

    try:
        # 1. Gemini marked unsupported: explicit or strict must NOT silently switch to Claude!
        mark_gemini_cli_unsupported("Gemini CLI unsupported on this tier")
        avail_gem = get_provider_availability("gemini")
        assert avail_gem["available"] is False
        assert avail_gem["reason"]

        with pytest.raises(HTTPException) as exc_explicit:
            default_provider(requested_provider="gemini")
        assert exc_explicit.value.status_code == 409
        assert exc_explicit.value.detail["code"] == "provider_unavailable"
        assert exc_explicit.value.detail["provider"] == "gemini"
        assert exc_explicit.value.detail["message"]

        with pytest.raises(HTTPException) as exc_strict:
            default_provider(strict_provider=True)
        assert exc_strict.value.status_code == 409
        assert exc_strict.value.detail["code"] == "provider_unavailable"
        assert exc_strict.value.detail["provider"] == "gemini"
    finally:
        reset_gemini_cli_unsupported_state()

    # 2. Codex signed out: get_provider_availability reports reason and explicit choice raises 409
    monkeypatch.setattr(codex_provider, "find_program", lambda: "/fake/codex")
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {
            "state": "needs_sign_in",
            "email": "",
            "waiting": False,
            "problem": "Connect ChatGPT in Settings.",
        },
    )
    avail_cx = get_provider_availability("codex")
    assert avail_cx["available"] is False
    assert "Settings" in (avail_cx["reason"] or "")

    with pytest.raises(HTTPException) as exc_cx:
        default_provider(requested_provider="codex")
    assert exc_cx.value.status_code == 409
    assert exc_cx.value.detail["code"] == "provider_unavailable"
    assert exc_cx.value.detail["provider"] == "codex"

    # 3. Gemini missing binary: explicit choice raises 409 provider_unavailable
    monkeypatch.setattr(gemini_cli_provider, "_find_gemini_binary", lambda: None)
    with pytest.raises(HTTPException) as exc_gem_bin:
        default_provider(requested_provider="gemini")
    assert exc_gem_bin.value.status_code == 409
    assert exc_gem_bin.value.detail["code"] == "provider_unavailable"
    assert exc_gem_bin.value.detail["provider"] == "gemini"


@pytest.mark.asyncio
async def test_spawn_agent_explicit_codex_skips_ostk_run_and_records_provider_metadata(
    tmp_path, monkeypatch
):
    import subprocess
    from unittest.mock import AsyncMock, patch

    from httpx import ASGITransport, AsyncClient

    from main import app
    import routers.agents as agents_mod
    from services import chatgpt_sign_in, codex_provider, spawn_isolation, spawn_throttle
    from services.settings_store import settings_store

    repo_dir = tmp_path / "explicit_codex_repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "yh"))
    # Even when Settings default_provider is claude and YOUROS_SPAWN_USE_OSTK_RUN=1 is active,
    # a step explicitly requesting provider="codex" must NEVER route into ostk-run (Claude)!
    monkeypatch.delenv("YOUROS_RUNTIME", raising=False)
    monkeypatch.setenv("YOUROS_SPAWN_USE_OSTK_RUN", "1")
    monkeypatch.setattr(
        settings_store,
        "get",
        lambda key, default=None: "claude" if key == "default_provider" else default,
    )
    monkeypatch.setattr(codex_provider, "find_program", lambda: "/fake/codex")
    monkeypatch.setattr(
        chatgpt_sign_in,
        "status",
        lambda: {"state": "ready", "email": "a@b.c", "waiting": False, "problem": ""},
    )
    monkeypatch.setattr(chatgpt_sign_in, "access_token", AsyncMock(return_value="tok-cx"))
    monkeypatch.setattr(spawn_throttle, "acquire_spawn_slot", AsyncMock(return_value=0))
    monkeypatch.setattr(spawn_isolation, "manual_lock_conflicts", AsyncMock(return_value=[]))
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_create", lambda *a: None)
    monkeypatch.setattr(spawn_isolation, "_schedule_ostk_lock_release", lambda *a: None)
    spawn_isolation._reset_spawn_lock_registry_for_tests()

    class _EmptyStream:
        async def readline(self) -> bytes:
            return b""

        async def read(self, n: int = -1) -> bytes:
            return b""

    class _FakeCodexProc:
        pid = 88441
        returncode = 0
        stdout = _EmptyStream()
        stderr = _EmptyStream()

        async def wait(self) -> int:
            return 0

    codex_argvs: list[list[str]] = []

    async def _fake_codex_exec(*args, **kwargs):
        codex_argvs.append(list(args))
        return _FakeCodexProc()

    ostk_run_mock = AsyncMock(side_effect=AssertionError("ostk run must never execute for explicit codex step"))
    agent_name = "step-codex-explicit"
    agents_mod.agent_metadata.pop(agent_name, None)
    agents_mod.active_agents.pop(agent_name, None)

    try:
        with (
            patch.object(agents_mod.ostk, "run_agentfile", new=ostk_run_mock),
            patch("services.codex_provider.asyncio.create_subprocess_exec", side_effect=_fake_codex_exec),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/agents/spawn",
                    json={
                        "name": agent_name,
                        "prompt": "",
                        "provider": "codex",
                        "read_only": True,
                        "isolation": "none",
                        "repo_path": str(repo_dir),
                        "workflow_step_id": "review-codex",
                        "attempt_id": "attempt-1",
                    },
                )
        assert resp.status_code == 200, resp.text
        ostk_run_mock.assert_not_awaited()
        assert len(codex_argvs) == 1
        assert codex_argvs[0][0] == "/fake/codex"
        meta = agents_mod.agent_metadata[agent_name]
        assert meta["runtime"] == "codex"
        assert meta["requested_provider"] == "codex"
        assert meta["actual_provider"] == "codex"
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)
        agents_mod.active_agents.pop(agent_name, None)
        spawn_isolation._reset_spawn_lock_registry_for_tests()

