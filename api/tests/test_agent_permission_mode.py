"""Tests for personal agent_permission_mode setting and Claude CLI permission flags.

Covers:
  - Default agent_permission_mode ("autonomous") in settings_store and GET /api/settings
  - Normalization of missing or legacy/invalid values on disk to "autonomous"
  - Persisting updates via PATCH and PUT /api/settings, rejecting invalid values with HTTP 400
  - Policy resolution: solo personal mode vs enterprise policy precedence
  - get_claude_cli_permission_flags() single source of truth
  - Wiring into claude_code_provider.complete(), claude_code_provider.stream_chat(),
    and ostk_handoff._spawn_claude_reusing_worktree()
  - Warm-process fingerprint invalidation and eviction when agent_permission_mode changes
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import services.claude_code_provider as ccp
from services.runtime_provider import SpawnRequest


# ---------------------------------------------------------------------------
# Helpers & fakes
# ---------------------------------------------------------------------------


def _patch_enterprise(tmp_path: Path, data: Optional[dict] = None):
    """Point enterprise_store at a temp file (None means solo mode)."""
    ent_path = tmp_path / "enterprise.json"
    if data is not None:
        ent_path.write_text(json.dumps(data))
    return patch("services.enterprise_store.ENTERPRISE_PATH", ent_path)


def _enterprise_json(isolation_level: Optional[str] = None) -> dict:
    policies: dict = {
        "max_agent_budget": 10.0,
        "require_approval_above": 5.0,
    }
    if isolation_level is not None:
        policies["isolation_level"] = isolation_level
    return {
        "org": {"id": "test-org", "name": "TestCo"},
        "members": [],
        "policies": policies,
    }


def _patch_settings(tmp_path: Path, data: Optional[dict] = None):
    """Point settings_store at a temp file."""
    sf = tmp_path / "settings.json"
    if data is not None:
        sf.write_text(json.dumps(data))
    return patch("services.settings_store.SETTINGS_PATH", sf), sf


class _FakeStdin:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        pass


class _FakeStderr:
    async def read(self) -> bytes:
        return b""


class _FakeWarmStdout:
    def __init__(self, turns: list[list[bytes]]) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._turns = list(turns)
        self._loaded = 0

    def load_turn(self, lines: list[bytes]) -> None:
        for line in lines:
            self._queue.put_nowait(line)

    async def readline(self) -> bytes:
        if self._loaded == 0 and self._turns:
            self.load_turn(self._turns.pop(0))
            self._loaded += 1
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=5.0)
        except asyncio.TimeoutError:
            return b""


class _FakeWarmProc:
    def __init__(self, turns: list[list[bytes]]) -> None:
        self._returncode: Optional[int] = None
        self.stdin = _FakeStdin()
        self.stdout = _FakeWarmStdout(turns)
        self.stderr = _FakeStderr()
        self.killed = False

    @property
    def returncode(self) -> Optional[int]:
        return self._returncode

    def kill(self) -> None:
        self.killed = True
        self._returncode = -1

    async def wait(self) -> int:
        return self._returncode if self._returncode is not None else 0


class _FakeWebSocket:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.events.append(payload)


def _turn_lines(text: str = "ok") -> list[bytes]:
    delta = (json.dumps({
        "type": "stream_event",
        "event": {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": text},
        },
    }) + "\n").encode()
    result = (json.dumps({
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 1,
        "result": text,
        "session_id": "perm-test-session",
        "duration_ms": 100,
        "usage": {
            "input_tokens": 5,
            "output_tokens": 5,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }) + "\n").encode()
    return [delta, result]


def _standard_chat_patches() -> list:
    return [
        patch("services.claude_code_provider._find_claude_binary", return_value="/usr/bin/claude"),
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
        patch("routers.agents.register_chat_session", new=AsyncMock()),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
        patch("services.token_metrics.safe_record_chat_turn", return_value=None),
        patch("services.chat_providers._get_boot_context", return_value=""),
        patch("services.chat_providers._log_chat_completion", return_value=None),
        patch("services.chat_providers._extract_chat_topic", return_value="test"),
    ]


@pytest.fixture(autouse=True)
def _clean_warm_procs():
    ccp._warm_procs.clear()
    ccp._warm_proc_locks.clear()
    ccp._warm_proc_fingerprints.clear()
    ccp._known_sessions.clear()
    yield
    for proc in list(ccp._warm_procs.values()):
        try:
            proc.kill()
        except Exception:
            pass
    ccp._warm_procs.clear()
    ccp._warm_proc_locks.clear()
    ccp._warm_proc_fingerprints.clear()
    ccp._known_sessions.clear()


# ---------------------------------------------------------------------------
# 1. Settings defaults, normalization, and API endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_settings_returns_default_autonomous_mode(client, tmp_path):
    """GET /api/settings returns agent_permission_mode='autonomous' by default."""
    patch_sf, _ = _patch_settings(tmp_path, {"os_name": "yourOS"})
    with patch_sf:
        resp = await client.get("/api/settings")

    assert resp.status_code == 200
    assert resp.json()["agent_permission_mode"] == "autonomous"


def test_fresh_settings_store_writes_default_agent_permission_mode(tmp_path):
    """A brand-new settings.json includes agent_permission_mode='autonomous'."""
    sf = tmp_path / "fresh" / "settings.json"
    with patch("services.settings_store.SETTINGS_PATH", sf):
        from services.settings_store import SettingsStore

        SettingsStore()
        saved = json.loads(sf.read_text())

    assert saved["agent_permission_mode"] == "autonomous"


@pytest.mark.parametrize("raw_value", [None, "", "legacy_yolo", 42])
def test_settings_store_normalizes_legacy_or_corrupt_mode_to_autonomous(tmp_path, raw_value):
    """Missing, null, or legacy values on disk normalize safely to 'autonomous'."""
    patch_sf, _ = _patch_settings(tmp_path, {"os_name": "yourOS", "agent_permission_mode": raw_value})
    with patch_sf:
        from services.settings_store import settings_store

        loaded = settings_store.load()

    assert loaded["agent_permission_mode"] == "autonomous"


@pytest.mark.asyncio
async def test_patch_settings_persists_agent_permission_mode(client, tmp_path):
    """PATCH /api/settings persists agent_permission_mode across reads and restarts."""
    patch_sf, sf = _patch_settings(tmp_path, {"os_name": "yourOS"})
    with patch_sf:
        resp = await client.patch(
            "/api/settings",
            json={"agent_permission_mode": "ask_before_edits"},
        )
        assert resp.status_code == 200

        get_resp = await client.get("/api/settings")
        assert get_resp.status_code == 200
        assert get_resp.json()["agent_permission_mode"] == "ask_before_edits"

        # Switch back to autonomous
        resp2 = await client.patch(
            "/api/settings",
            json={"agent_permission_mode": "autonomous"},
        )
        assert resp2.status_code == 200
        get_resp2 = await client.get("/api/settings")
        assert get_resp2.json()["agent_permission_mode"] == "autonomous"

    saved = json.loads(sf.read_text())
    assert saved["agent_permission_mode"] == "autonomous"


@pytest.mark.asyncio
async def test_put_settings_persists_agent_permission_mode(client, tmp_path):
    """PUT /api/settings accepts and persists valid agent_permission_mode values."""
    patch_sf, sf = _patch_settings(tmp_path, {"os_name": "yourOS"})
    with patch_sf:
        resp = await client.put(
            "/api/settings",
            json={"agent_permission_mode": "ask_before_edits"},
        )
        assert resp.status_code == 200

        get_resp = await client.get("/api/settings")
        assert get_resp.json()["agent_permission_mode"] == "ask_before_edits"

    saved = json.loads(sf.read_text())
    assert saved["agent_permission_mode"] == "ask_before_edits"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["patch", "put"])
@pytest.mark.parametrize("bad_value", ["yolo", "", None, 123, ["autonomous"]])
async def test_settings_rejects_invalid_agent_permission_mode_with_400(
    client, tmp_path, method, bad_value
):
    """Invalid agent_permission_mode values return HTTP 400 and leave disk unchanged."""
    patch_sf, sf = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "autonomous"}
    )
    with patch_sf:
        req = getattr(client, method)
        resp = await req("/api/settings", json={"agent_permission_mode": bad_value})

    assert resp.status_code == 400
    detail = resp.json().get("detail", "")
    assert "autonomous" in detail
    assert "ask_before_edits" in detail
    saved = json.loads(sf.read_text())
    assert saved["agent_permission_mode"] == "autonomous"


@pytest.mark.asyncio
async def test_settings_update_agent_permission_mode_evicts_warm_procs(client, tmp_path):
    """Changing agent_permission_mode through /api/settings evicts warm chat workers."""
    patch_sf, _ = _patch_settings(tmp_path, {"os_name": "yourOS"})
    with patch_sf, patch(
        "services.claude_code_provider.evict_all_warm_procs"
    ) as mock_evict:
        resp = await client.patch(
            "/api/settings",
            json={"agent_permission_mode": "ask_before_edits"},
        )
        assert resp.status_code == 200
        assert mock_evict.called


# ---------------------------------------------------------------------------
# 2. Policy resolution & CLI flags
# ---------------------------------------------------------------------------


def test_default_autonomous_mode_produces_open_bypass_and_skip_flag(tmp_path):
    """Default personal 'autonomous' mode preserves full autonomous permissions."""
    from services.policy_enforcement import (
        get_claude_cli_permission_flags,
        get_isolation_level,
        isolation_to_permission_mode,
    )

    patch_sf, _ = _patch_settings(tmp_path, {"os_name": "yourOS"})
    with patch_sf, _patch_enterprise(tmp_path, data=None):
        level = get_isolation_level()
        assert level == "open"
        assert isolation_to_permission_mode(level) == "bypassPermissions"
        assert get_claude_cli_permission_flags() == ["--dangerously-skip-permissions"]


def test_ask_before_edits_produces_supervised_accept_edits_and_default_cli_flags(tmp_path):
    """Personal 'ask_before_edits' switches isolation to supervised and drops skip flag."""
    from services.policy_enforcement import (
        get_claude_cli_permission_flags,
        get_isolation_level,
        isolation_to_permission_mode,
    )

    patch_sf, _ = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "ask_before_edits"}
    )
    with patch_sf, _patch_enterprise(tmp_path, data=None):
        level = get_isolation_level()
        assert level == "supervised"
        assert isolation_to_permission_mode(level) == "acceptEdits"
        flags = get_claude_cli_permission_flags()
        assert flags == ["--permission-mode", "default"]
        assert "--dangerously-skip-permissions" not in flags


def test_enterprise_locked_overrides_personal_autonomous(tmp_path, monkeypatch):
    """Enterprise 'locked' isolation overrides personal 'autonomous' setting in Team mode."""
    from services.policy_enforcement import (
        get_claude_cli_permission_flags,
        get_isolation_level,
        isolation_to_permission_mode,
    )

    monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
    patch_sf, _ = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "autonomous"}
    )
    with patch_sf, _patch_enterprise(tmp_path, _enterprise_json(isolation_level="locked")):
        level = get_isolation_level()
        assert level == "locked"
        assert isolation_to_permission_mode(level) == "plan"
        flags = get_claude_cli_permission_flags()
        assert "--dangerously-skip-permissions" not in flags
        assert flags == ["--permission-mode", "plan"]


def test_enterprise_supervised_overrides_personal_autonomous(tmp_path, monkeypatch):
    """Enterprise 'supervised' isolation overrides personal 'autonomous' setting in Team mode."""
    from services.policy_enforcement import (
        get_claude_cli_permission_flags,
        get_isolation_level,
        isolation_to_permission_mode,
    )

    monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
    patch_sf, _ = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "autonomous"}
    )
    with patch_sf, _patch_enterprise(tmp_path, _enterprise_json(isolation_level="supervised")):
        level = get_isolation_level()
        assert level == "supervised"
        assert isolation_to_permission_mode(level) == "acceptEdits"
        flags = get_claude_cli_permission_flags()
        assert "--dangerously-skip-permissions" not in flags
        assert flags == ["--permission-mode", "default"]


def test_enterprise_without_explicit_isolation_falls_back_to_personal_mode(tmp_path, monkeypatch):
    """Enterprise org with no explicit isolation_level defers to personal setting in Team mode."""
    from services.policy_enforcement import (
        get_claude_cli_permission_flags,
        get_isolation_level,
    )

    monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
    patch_sf, _ = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "ask_before_edits"}
    )
    with patch_sf, _patch_enterprise(tmp_path, _enterprise_json(isolation_level=None)):
        assert get_isolation_level() == "supervised"
        assert get_claude_cli_permission_flags() == ["--permission-mode", "default"]


def test_personal_mode_ignores_populated_enterprise_json(tmp_path, monkeypatch):
    """With Team mode off and enterprise_enabled=False, leftover enterprise.json is ignored."""
    from services.policy_enforcement import (
        get_claude_cli_permission_flags,
        get_isolation_level,
    )

    monkeypatch.delenv("YOUROS_TEAM_MODE_ENABLED", raising=False)
    patch_sf, _ = _patch_settings(
        tmp_path,
        {
            "os_name": "yourOS",
            "enterprise_enabled": False,
            "agent_permission_mode": "autonomous",
        },
    )
    with patch_sf, _patch_enterprise(tmp_path, _enterprise_json(isolation_level="locked")):
        assert get_isolation_level() == "open"
        assert get_claude_cli_permission_flags() == ["--dangerously-skip-permissions"]
    assert (tmp_path / "enterprise.json").exists()


def test_solo_work_mode_ignores_populated_enterprise_json(tmp_path, monkeypatch):
    """With solo Work mode ON (enterprise_enabled=True) and Team mode unset, enterprise.json is ignored."""
    from services.policy_enforcement import (
        get_claude_cli_permission_flags,
        get_isolation_level,
    )

    monkeypatch.delenv("YOUROS_TEAM_MODE_ENABLED", raising=False)
    patch_sf, _ = _patch_settings(
        tmp_path,
        {
            "os_name": "yourOS",
            "enterprise_enabled": True,
            "agent_permission_mode": "autonomous",
        },
    )
    with patch_sf, _patch_enterprise(tmp_path, _enterprise_json(isolation_level="locked")):
        assert get_isolation_level() == "open"
        assert get_claude_cli_permission_flags() == ["--dangerously-skip-permissions"]
    assert (tmp_path / "enterprise.json").exists()


# ---------------------------------------------------------------------------
# 3. Provider and handoff CLI flag wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_claude_complete_uses_permission_flags_for_ask_before_edits(tmp_path):
    """claude_code_provider.complete() omits --dangerously-skip-permissions in ask_before_edits mode."""
    captured_args: list[str] = []

    def _fake_run(args, **kwargs):
        captured_args.extend(args)
        result = MagicMock()
        result.returncode = 0
        result.stdout = b"hello"
        return result

    patch_sf, _ = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "ask_before_edits"}
    )
    with patch_sf, _patch_enterprise(tmp_path, data=None), patch(
        "services.claude_code_provider._find_claude_binary", return_value="/usr/bin/claude"
    ), patch("subprocess.run", side_effect=_fake_run):
        out = await ccp.complete([{"role": "user", "content": "hi"}])

    assert out == "hello"
    assert "--dangerously-skip-permissions" not in captured_args
    idx = captured_args.index("--permission-mode")
    assert captured_args[idx + 1] == "default"


@pytest.mark.asyncio
async def test_claude_stream_chat_uses_permission_flags_for_ask_before_edits(tmp_path):
    """claude_code_provider.stream_chat() passes --permission-mode default when ask_before_edits is set."""
    captured_args: list[str] = []
    fake_proc = _FakeWarmProc([_turn_lines("reply")])

    async def _fake_exec(*args, **kwargs):
        captured_args.extend(args)
        return fake_proc

    patch_sf, _ = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "ask_before_edits"}
    )
    with patch_sf, _patch_enterprise(tmp_path, data=None), patch(
        "services.claude_code_provider.asyncio.create_subprocess_exec",
        side_effect=_fake_exec,
    ):
        patches = _standard_chat_patches()
        for p in patches:
            p.start()
        try:
            ws = _FakeWebSocket()
            await ccp.stream_chat(
                [{"role": "user", "content": "check file"}],
                ws,
                tab_id="tab-perm-ask",
            )
        finally:
            for p in patches:
                p.stop()

    assert "--dangerously-skip-permissions" not in captured_args
    idx = captured_args.index("--permission-mode")
    assert captured_args[idx + 1] == "default"


@pytest.mark.asyncio
async def test_ostk_handoff_uses_permission_flags_for_ask_before_edits(tmp_path):
    """ostk_handoff._spawn_claude_reusing_worktree() respects ask_before_edits mode."""
    from services import ostk_handoff

    captured_cmd: list[str] = []

    class _DummyProc:
        pid = 42424
        stdout = None
        stderr = None

        async def wait(self):
            return 0

    async def _fake_exec(*args, **kwargs):
        captured_cmd.extend(args)
        return _DummyProc()

    worktree_dir = tmp_path / "wt"
    worktree_dir.mkdir()
    youros_dir = tmp_path / "youros_home"
    youros_dir.mkdir(exist_ok=True)

    patch_sf, _ = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "ask_before_edits"}
    )
    req = SpawnRequest(
        name="handoff-perm-test",
        prompt="Review the code",
        model="claude-sonnet-4-5",
        repo_path=str(worktree_dir),
        extra={"reuse_worktree_path": str(worktree_dir), "reuse_branch_name": "feat/test"},
    )

    import routers.agents as agents_mod

    with patch_sf, _patch_enterprise(tmp_path, data=None), patch(
        "services.ostk_handoff._find_claude_binary", return_value="/usr/bin/claude"
    ), patch(
        "services.ostk_handoff.youros_home", return_value=youros_dir
    ), patch(
        "services.ostk_handoff.asyncio.create_subprocess_exec", side_effect=_fake_exec
    ), patch(
        "services.ostk_handoff.spawn_pipeline.resolve_target_repo", return_value=worktree_dir
    ), patch(
        "services.ostk_handoff.spawn_pipeline.build_short_socket_env", return_value={}
    ), patch(
        "services.ostk_handoff._event_bus.publish", new=AsyncMock()
    ):
        try:
            await ostk_handoff._spawn_claude_reusing_worktree(req)
            if ostk_handoff._claude_handoff_tasks:
                await asyncio.gather(*list(ostk_handoff._claude_handoff_tasks), return_exceptions=True)
        finally:
            agents_mod.agent_metadata.pop(req.name, None)
            agents_mod.active_agents.pop(req.name, None)

    assert "--dangerously-skip-permissions" not in captured_cmd
    idx = captured_cmd.index("--permission-mode")
    assert captured_cmd[idx + 1] == "default"


# ---------------------------------------------------------------------------
# 4. Warm-proc fingerprint invalidation on permission mode switch
# ---------------------------------------------------------------------------


def test_warm_proc_fingerprint_changes_when_permission_mode_changes(tmp_path):
    """_build_warm_proc_fingerprint changes when agent_permission_mode toggles."""
    patch_sf, sf = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "autonomous"}
    )
    with patch_sf, _patch_enterprise(tmp_path, data=None):
        fp_autonomous = ccp._build_warm_proc_fingerprint(
            mcp_config=None,
            disable_tools=False,
            model="claude-sonnet-4-6",
            effort="low",
        )
        sf.write_text(json.dumps({"os_name": "yourOS", "agent_permission_mode": "ask_before_edits"}))
        fp_ask = ccp._build_warm_proc_fingerprint(
            mcp_config=None,
            disable_tools=False,
            model="claude-sonnet-4-6",
            effort="low",
        )

    assert fp_autonomous != fp_ask


@pytest.mark.asyncio
async def test_stream_chat_rebuilds_warm_proc_when_permission_mode_changes(tmp_path):
    """Switching agent_permission_mode kills the stale warm worker and spawns a fresh one."""
    tab_id = "tab-perm-switch"
    proc1 = _FakeWarmProc([_turn_lines("turn 1")])
    proc2 = _FakeWarmProc([_turn_lines("turn 2")])
    spawn_argvs: list[list[str]] = []
    procs_to_return = [proc1, proc2]

    async def _fake_exec(*args, **kwargs):
        spawn_argvs.append(list(args))
        return procs_to_return.pop(0)

    patch_sf, sf = _patch_settings(
        tmp_path, {"os_name": "yourOS", "agent_permission_mode": "autonomous"}
    )
    with patch_sf, _patch_enterprise(tmp_path, data=None), patch(
        "services.claude_code_provider.asyncio.create_subprocess_exec",
        side_effect=_fake_exec,
    ):
        patches = _standard_chat_patches()
        for p in patches:
            p.start()
        try:
            ws = _FakeWebSocket()
            await ccp.stream_chat(
                [{"role": "user", "content": "first"}],
                ws,
                tab_id=tab_id,
            )

            # Switch setting directly on disk (without manual eviction) to verify
            # fingerprint mismatch alone prevents stale worker reuse.
            sf.write_text(
                json.dumps({"os_name": "yourOS", "agent_permission_mode": "ask_before_edits"})
            )

            await ccp.stream_chat(
                [{"role": "user", "content": "second"}],
                ws,
                tab_id=tab_id,
            )
        finally:
            for p in patches:
                p.stop()

    assert len(spawn_argvs) == 2
    assert proc1.killed is True
    assert "--dangerously-skip-permissions" in spawn_argvs[0]
    assert "--dangerously-skip-permissions" not in spawn_argvs[1]
    idx = spawn_argvs[1].index("--permission-mode")
    assert spawn_argvs[1][idx + 1] == "default"
