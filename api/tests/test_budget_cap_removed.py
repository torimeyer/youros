"""Regression tests: per-spawn USD budget cap is NOT set on subscription auth.

On claude.ai subscription auth the cost is fixed per month. Passing
--max-budget-usd to `claude --print` only kills agents prematurely;
it does not save money. These tests guard against the cap being
re-introduced by accident.
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


BRIDGE_PATH = (
    Path(__file__).parent.parent.parent
    / ".claude" / "hooks" / "lib" / "rules" / "isolation_bridge.sh"
)
AGENTS_PY_PATH = (
    Path(__file__).parent.parent / "routers" / "agents.py"
)


# ---------------------------------------------------------------------------
# Bridge: "budget" key must not be in the spawn body
# ---------------------------------------------------------------------------

def test_bridge_spawn_body_has_no_budget_field():
    """The isolation-bridge rule must not hardcode a budget into the spawn body.

    The bridge posts JSON to /api/agents/spawn. If it includes a "budget"
    field the server will pass --max-budget-usd to `claude --print`, which
    kills agents prematurely on subscription auth. Verified by reading the
    rule source and checking the Python inline script. Wave 2 of →1288 moved
    the bridge body assembly from task-isolation-bridge.sh into
    .claude/hooks/lib/rules/isolation_bridge.sh.
    """
    source = BRIDGE_PATH.read_text()

    # The body dict literal must not contain a "budget" key.
    # We check that neither '"budget": 5' nor '"budget":5' appears inside
    # the inline Python block. A numeric budget sentinel like budget=5 or
    # "budget": <anything> in the body dict is the regression we're guarding.
    assert '"budget":' not in source.replace(" ", ""), (
        'isolation_bridge.sh must not set "budget" in the spawn body. '
        "On subscription auth the cap only kills agents early."
    )


# ---------------------------------------------------------------------------
# Spawn command: --max-budget-usd must not appear in the subprocess argv
# ---------------------------------------------------------------------------

def test_spawn_agent_cmd_has_no_max_budget_flag():
    """spawn_agent must not pass --max-budget-usd to the claude subprocess.

    On subscription auth the flag is ignored by billing but still enforced
    by the claude CLI, terminating the agent when it hits the cap. Even when
    callers send budget=2.0 for bookkeeping, no hard spend cap may be passed.
    """
    import inspect
    import sys

    sys.path.insert(0, str(AGENTS_PY_PATH.parent.parent))
    from routers.agents import _build_claude_print_spawn_cmd

    source = AGENTS_PY_PATH.read_text()
    assert "--max-budget-usd" not in source, (
        "agents.py must not pass --max-budget-usd to the claude subprocess. "
        "Removing it ensures subscription-auth agents are not killed by a "
        "billing cap that has no effect on per-month costs."
    )
    assert "budget_cap" not in source, (
        "agents.py must not track or carry over a hard budget_cap."
    )

    assert "budget" not in inspect.signature(_build_claude_print_spawn_cmd).parameters
    cmd = _build_claude_print_spawn_cmd(model="claude-opus-5-5", perm_mode="default")
    assert "--max-budget-usd" not in cmd


@pytest.mark.asyncio
async def test_spawn_endpoint_with_explicit_budget_omits_max_budget_flag(monkeypatch):
    """Explicit budget=2.0 in /api/agents/spawn is bookkeeping only and never
    emits --max-budget-usd in the claude subprocess argv."""
    import sys
    from httpx import ASGITransport, AsyncClient

    sys.path.insert(0, str(AGENTS_PY_PATH.parent.parent))
    import routers.agents as agents_mod
    from main import app
    from services.spawn_isolation import _reset_spawn_lock_registry_for_tests

    agent_name = "test-3143-explicit-budget"
    captured_cmds: list[list[str]] = []

    class _FakeStream:
        async def read(self, _n: int) -> bytes:
            return b""

    class _FakeProc:
        pid = 613143
        returncode = 0

        def __init__(self) -> None:
            self.stdin = None
            self.stdout = _FakeStream()
            self.stderr = _FakeStream()

        async def wait(self) -> int:
            return 0

    async def _fake_exec(*args, **_kwargs):
        captured_cmds.append([str(a) for a in args])
        return _FakeProc()

    async def _noop_run(*_args, **_kwargs):
        return ""

    real_create_task = agents_mod.asyncio.create_task

    def _quiet_background_tasks(coro, *a, **kw):
        cname = getattr(coro, "__name__", "") or getattr(
            getattr(coro, "cr_code", None), "co_name", ""
        )
        if cname.startswith(("_drain_stderr", "_drain_stdout", "_startup_deadline_watchdog")):
            coro.close()

            class _DoneTask:
                def cancel(self) -> None:
                    return None

                def done(self) -> bool:
                    return True

                def add_done_callback(self, _cb) -> None:
                    return None

            return _DoneTask()
        return real_create_task(coro, *a, **kw)

    monkeypatch.setenv("YOUROS_SPAWN_FORCE_CUSTOM", "1")
    monkeypatch.setattr(agents_mod.asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(agents_mod.ostk, "_run", _noop_run)
    monkeypatch.setattr(agents_mod.asyncio, "create_task", _quiet_background_tasks)

    _reset_spawn_lock_registry_for_tests()
    agents_mod.agent_metadata.pop(agent_name, None)
    agents_mod.active_agents.pop(agent_name, None)
    agents_mod._resolve_cache.pop(agent_name, None)
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={
                    "name": agent_name,
                    "prompt": "Check configuration.",
                    "model": "sonnet",
                    "budget": 2.0,
                    "isolation": "none",
                },
            )
        assert resp.status_code == 200, resp.text
        assert len(captured_cmds) == 1
        assert "--max-budget-usd" not in captured_cmds[0]
        assert agents_mod.agent_metadata[agent_name]["budget"] == "2.0"
        assert "budget_cap" not in agents_mod.agent_metadata[agent_name]
    finally:
        agents_mod.agent_metadata.pop(agent_name, None)
        agents_mod.active_agents.pop(agent_name, None)
        agents_mod._resolve_cache.pop(agent_name, None)
        _reset_spawn_lock_registry_for_tests()


# ---------------------------------------------------------------------------
# Mailbox instruction: registration example must not embed a budget sentinel
# ---------------------------------------------------------------------------

def test_mailbox_instruction_has_no_budget_sentinel():
    """agent_mailbox_instruction must not embed '"budget": 5' (or any numeric
    budget sentinel) in the registration curl example baked into every agent's
    spawn prompt.

    When the registration example includes '"budget": 5', agents read it as
    their own spending limit. On subscription auth this causes agents to bail
    mid-investigation without committing once they perceive they have spent $5,
    even though the claude CLI is never actually passed --max-budget-usd.
    The short variant already omits budget; this guards the long variant too.
    """
    try:
        from routers.agents import agent_mailbox_instruction, agent_mailbox_instruction_short
    except ImportError:
        # Fallback: read source and check the string literally (avoids heavy
        # FastAPI import chain in lightweight CI environments).
        source = AGENTS_PY_PATH.read_text()
        assert '"budget": 5' not in source, (
            'agent_mailbox_instruction must not embed \'"budget": 5\' in the '
            "registration curl example. Remove the budget field from the "
            "registration body so agents are not told to self-limit at $5."
        )
        return

    for fn_name, fn in (
        ("agent_mailbox_instruction", agent_mailbox_instruction),
        ("agent_mailbox_instruction_short", agent_mailbox_instruction_short),
    ):
        result = fn("test-agent")
        # The registration body must not contain a numeric budget sentinel.
        # We check the serialised JSON substring rather than parsing the curl
        # command because the format is stable and easy to scan.
        assert '"budget": 5' not in result, (
            f"{fn_name} must not embed '\"budget\": 5' in the registration "
            "curl example. Remove the budget field from the registration body "
            "so agents are not told to self-limit at $5."
        )
        assert '"budget":5' not in result.replace(" ", ""), (
            f"{fn_name} must not embed a '\"budget\":5' sentinel (any spacing) "
            "in the registration curl example."
        )
