import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
import pytest_asyncio
import httpx

# Ensure api/ is on sys.path so imports like `from main import app` work
api_path = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(api_path))

# PRE-EMPTIVE ISOLATION (→2042): Patch PROJECT_ROOT before any other module
# imports it. This ensures that even top-level assignments in test modules
# pick up the isolated path.
import config as _config_mod
import tempfile

_fake_root = Path(tempfile.mkdtemp(prefix="pytest_myos_root_"))
if not (_fake_root / ".git").exists():
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=_fake_root)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=_fake_root)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=_fake_root)
    (_fake_root / ".gitignore").write_text(".ostk\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=_fake_root)
    subprocess.run(["git", "commit", "-m", "initial commit", "--no-verify"], cwd=_fake_root)
# Ensure specs and drafts are isolated and consistent between unit/functional tests
_user_specs = _fake_root / "docs" / "spec"
_user_drafts = _fake_root / "docs" / "draft"
_user_specs.mkdir(parents=True, exist_ok=True)
_user_drafts.mkdir(parents=True, exist_ok=True)

# The app's own launcher sets this. Tests must not inherit it from a shell that
# yourOS started, or sign-in redirects point at that server's address.
os.environ.pop("FRONTEND_URL", None)

os.environ["YOUROS_USER_SPECS_DIR"] = str(_user_specs)
os.environ["YOUROS_USER_DRAFTS_DIR"] = str(_user_drafts)
os.environ.setdefault("MYOS_USER_SPECS_DIR", str(_user_specs))
os.environ.setdefault("MYOS_USER_DRAFTS_DIR", str(_user_drafts))

# Capture real root for the guard fixture before we clobber it
REAL_PROJECT_ROOT = _config_mod.PROJECT_ROOT

_config_mod.PROJECT_ROOT = _fake_root
(_fake_root / "transcripts").mkdir(parents=True, exist_ok=True)
(_fake_root / "agents").mkdir(parents=True, exist_ok=True)
(_fake_root / "README.md").write_text("# Test Root")
# Seed the fake root with real agentfiles so templates-based spawns work
# without requiring each test to mock the agentfile parser.
for agent_file in REAL_PROJECT_ROOT.glob("agents/**/*.agent"):
    dest = _fake_root / agent_file.relative_to(REAL_PROJECT_ROOT)
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(agent_file, dest)

# Also seed the manifest
manifest_src = REAL_PROJECT_ROOT / "agents" / "manifest.json"
manifest_dest = _fake_root / "agents" / "manifest.json"
if manifest_src.exists() and not manifest_dest.exists():
    shutil.copy2(manifest_src, manifest_dest)

(_fake_root / ".ostk" / "needles").mkdir(parents=True, exist_ok=True)
(_fake_root / ".ostk" / "needles" / "issues.jsonl").write_text("")

_config_mod.PROJECT_ROOT = _fake_root
_config_mod.OSTK_DIR = _fake_root / ".ostk"
_config_mod.AGENTS_DIR = _fake_root / "agents"

# Also patch the global ostk singleton early
from services.ostk import ostk as _global_ostk
_global_ostk.cwd = str(_fake_root)

# The agents router runs a one-shot retroactive sweep at import time that
# scans ~/.youros/agent_memory/ and writes summaries into ~/.youros/files/.
# That must NEVER fire during tests because it would pollute the user's
# real home directory with test run artifacts.
os.environ.setdefault("MYOS_SKIP_RETRO_AGENT_FILES_SAVE", "1")

# Ensure specs and drafts are isolated to a temporary directory during tests
# so they do not read from or write to the real ~/.youros directory.
_user_data_tmp = Path(tempfile.gettempdir()) / "pytest_youros_user_data"
_user_data_tmp.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("MYOS_USER_SPECS_DIR", str(_user_data_tmp / "specs"))
os.environ.setdefault("MYOS_USER_DRAFTS_DIR", str(_user_data_tmp / "drafts"))
(_user_data_tmp / "specs").mkdir(parents=True, exist_ok=True)
(_user_data_tmp / "drafts").mkdir(parents=True, exist_ok=True)

# services.workflows.run_workflow writes a rollup .md to ~/.youros/files/
# at terminal state so workflow runs surface on the Files tab. Block
# that write during tests so exercising the lifecycle does not pollute
# the user's real home. Individual tests that want to inspect the
# artifact path override the env var or call _write_workflow_artifact
# directly with a patched MYOS_FILES_DIR.
os.environ.setdefault("MYOS_SKIP_AUTOMATION_FILES_SAVE", "1")

# Rate limiter is opt-out during tests. Tests that exercise the limiter
# explicitly clear this and call services.rate_limit._reset_all().
os.environ.setdefault("MYOS_DISABLE_RATE_LIMIT", "1")

# Disable the periodic worktree reaper so its 5-second boot sweep does not
# run subprocess.run() against the real repo during tests and slow down
# (or fail) event-loop latency assertions like test_websocket_round_trip.
os.environ.setdefault("MYOS_REAPER_ENABLED", "0")

# →2492: Redirect all settings I/O away from ~/.youros/ before any module that
# imports settings_store is first loaded. SETTINGS_PATH is a module-level constant
# in settings_store.py, computed from YOUROS_HOME at import time; it must be set
# before "from main import app" so the constant resolves to a safe tmp path rather
# than the real user home.
_youros_session_tmp = Path(tempfile.mkdtemp(prefix="pytest_youros_"))
# Always override: a shell that exports YOUROS_HOME=~/.youros must not make the
# suite write test chats into the real chat history.
os.environ["YOUROS_HOME"] = str(_youros_session_tmp)

from main import app


@pytest.fixture(autouse=True)
def _isolate_settings_store(tmp_path, monkeypatch, request):
    """Redirect SETTINGS_PATH to a per-test tmp path so no test ever writes to the
    real ~/.youros/settings.json (→2492).

    settings_store.py binds SETTINGS_PATH at import time from YOUROS_HOME. The
    session-level setdefault above points that at a tmp dir, but all tests would
    still share that one file. This per-test fixture gives each test its own
    isolated settings file so state cannot bleed between tests.
    """
    import json as _json
    import main as _main_mod
    import services.settings_store as ss_mod
    from models.schemas import Settings as _Settings
    is_ent = request.node.get_closest_marker("enterprise") is not None
    tmp_settings = tmp_path / "settings.json"
    # Seed with schema defaults so load() never raises FileNotFoundError
    seed = _Settings().model_dump()
    if is_ent:
        seed["enterprise_enabled"] = True
        monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
    else:
        monkeypatch.delenv("YOUROS_TEAM_MODE_ENABLED", raising=False)
    tmp_settings.write_text(_json.dumps(seed))
    monkeypatch.setattr(ss_mod, "SETTINGS_PATH", tmp_settings)

    already_mounted = id(app) in _main_mod._ENTERPRISE_ROUTERS_MOUNTED
    added_routes = []
    if is_ent and not already_mounted:
        added_routes = _main_mod.ensure_enterprise_routers(app)
    try:
        yield
    finally:
        if is_ent and not already_mounted:
            added_ids = {id(r) for r in added_routes}
            app.router.routes[:] = [r for r in app.router.routes if id(r) not in added_ids]
            _main_mod._ENTERPRISE_ROUTERS_MOUNTED.discard(id(app))


@pytest.fixture(autouse=True)
def _isolate_tasks_ostk(tmp_path, monkeypatch):
    """Redirect ostk.cwd and PROJECT_ROOT to a tmp path for every test (→1323).

    This ensures that any code path calling 'ostk work add' or similar
    writes to a per-test sandbox, not the shared _fake_root (which would
    cause isolation tests to fail) and certainly not the real repo.
    """
    from services.ostk import ostk
    import services.ostk as ostk_module
    import config
    monkeypatch.setattr(ostk, "cwd", str(tmp_path))
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    
    # Symlink the agents directory from the fake root to the per-test sandbox
    # so tests can read agentfiles while maintaining full workspace isolation.
    if not (tmp_path / "agents").exists():
        from services.platform_helpers import create_dir_link
        assert create_dir_link(_fake_root / "agents", tmp_path / "agents")
    
    # Isolate user specs and drafts to tmp_path.
    # Map them to the legacy docs/ paths that most tests already use.
    user_specs = tmp_path / "docs" / "spec"
    user_drafts = tmp_path / "docs" / "draft"
    user_specs.mkdir(parents=True, exist_ok=True)
    user_drafts.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ostk_module, "USER_SPECS_DIR", user_specs)
    monkeypatch.setattr(ostk_module, "USER_DRAFTS_DIR", user_drafts)

    # Ensure the directory structure exists so ostk doesn't fail on boot
    (tmp_path / ".ostk" / "needles").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".ostk" / "needles" / "issues.jsonl").write_text("")
    yield


@pytest.fixture(autouse=True)
def _redirect_async_state_save(tmp_path):
    """Redirect _save_agent_state_async writes to a temp path so tests never
    pollute the real .ostk/agent_state.json.

    The sync _save_agent_state has long been patched in individual tests.
    Since →1086 the hot async handlers call _save_agent_state_async, which
    writes via _write_state_content. Redirecting AGENT_STATE_PATH here keeps
    those writes harmless. Tests that need a specific path patch it themselves
    in their own ``with patch("routers.agents.AGENT_STATE_PATH", ...)`` block,
    which takes precedence over this fixture's patch for that scope.
    """
    tmp_state = tmp_path / "test_agent_state.json"
    tmp_state.write_text("{}")
    with patch("routers.agents.AGENT_STATE_PATH", tmp_state):
        yield


@pytest_asyncio.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


class _FakeProcStdin:
    """Reusable mock for asyncio.subprocess.Process.stdin."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self.writes: list[bytes] = []
        self.closed: bool = False
        self.drained: int = 0

    @property
    def written(self) -> bytes:
        return bytes(self._buffer)

    def write(self, data: bytes | str) -> None:
        chunk = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self._buffer.extend(chunk)
        self.writes.append(chunk)

    async def drain(self) -> None:
        self.drained += 1

    def close(self) -> None:
        self.closed = True

    def is_closing(self) -> bool:
        return self.closed

    async def wait_closed(self) -> None:
        return None


class _FakeProcStream:
    """Reusable async stream reader mock for stdout/stderr bytes."""

    def __init__(self, data: bytes = b"") -> None:
        self.raw_bytes = bytes(data)
        self._offset = 0

    async def read(self, n: int = -1) -> bytes:
        if self._offset >= len(self.raw_bytes):
            return b""
        if n is None or n < 0:
            chunk = self.raw_bytes[self._offset:]
            self._offset = len(self.raw_bytes)
            return chunk
        end = min(len(self.raw_bytes), self._offset + n)
        chunk = self.raw_bytes[self._offset:end]
        self._offset = end
        return chunk

    async def readline(self) -> bytes:
        if self._offset >= len(self.raw_bytes):
            return b""
        nl = self.raw_bytes.find(b"\n", self._offset)
        if nl == -1:
            chunk = self.raw_bytes[self._offset:]
            self._offset = len(self.raw_bytes)
            return chunk
        chunk = self.raw_bytes[self._offset:nl + 1]
        self._offset = nl + 1
        return chunk

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        line = await self.readline()
        if not line:
            raise StopAsyncIteration
        return line


class _CanonicalFakeProc:
    """Canonical asyncio.subprocess.Process double shared across backend tests."""

    def __init__(
        self,
        *,
        returncode: int | None = 0,
        pid: int = 42424,
        stdout: bytes | str = b"",
        stderr: bytes | str = b"",
    ) -> None:
        self.returncode: int | None = returncode
        self._final_returncode: int = 0 if returncode is None else returncode
        self.pid: int = pid
        self._stdout_bytes = stdout.encode("utf-8") if isinstance(stdout, str) else bytes(stdout)
        self._stderr_bytes = stderr.encode("utf-8") if isinstance(stderr, str) else bytes(stderr)
        self.stdout = _FakeProcStream(self._stdout_bytes)
        self.stderr = _FakeProcStream(self._stderr_bytes)
        self.stdin = _FakeProcStdin()
        self.killed: bool = False
        self.terminated: bool = False

    async def communicate(self, input: bytes | str | None = None) -> tuple[bytes, bytes]:
        if input is not None:
            self.stdin.write(input)
            self.stdin.close()
        if self.returncode is None:
            self.returncode = self._final_returncode
        return (self._stdout_bytes, self._stderr_bytes)

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = self._final_returncode
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def terminate(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15


@pytest.fixture
def make_fake_proc():
    """Factory fixture returning a canonical fake async subprocess."""

    def _factory(
        *,
        returncode: int | None = 0,
        pid: int = 42424,
        stdout: bytes | str = b"",
        stderr: bytes | str = b"",
    ) -> _CanonicalFakeProc:
        return _CanonicalFakeProc(
            returncode=returncode,
            pid=pid,
            stdout=stdout,
            stderr=stderr,
        )

    return _factory


@pytest_asyncio.fixture
async def live_task_tracker(client):
    """Records task IDs created during a test and deletes them on teardown.

    Use this in any test that calls POST /api/tasks against a real or
    in-process backend without mocking ostk. Without the fixture, a
    failing assertion leaves the created task behind where it surfaces
    on the Tasks page until somebody notices and hand-deletes it. With
    the fixture, teardown runs even when the test raises, so the repo
    never carries a smoke-run ghost forward.

    Contract:
      tracker.track(task_id)       — record a single ID for cleanup
      tracker.track_all([id, id])  — bulk record
      tracker.create(title, **kw)  — POST /api/tasks and auto-track

    The fixture always attempts DELETE /api/tasks/{id} for every tracked
    ID, ignoring 404s (already gone) and logging any other failure so
    the test output is never silently swallowing leaks.
    """
    created: list[str] = []

    class _Tracker:
        def track(self, task_id: str) -> None:
            if task_id and task_id not in created:
                created.append(task_id)

        def track_all(self, ids) -> None:
            for tid in ids or []:
                self.track(tid)

        async def create(self, title: str, **kwargs) -> str:
            payload = {"title": title, **kwargs}
            resp = await client.post(
                "/api/tasks",
                params={"include_test_data": "true"},
                json=payload,
            )
            resp.raise_for_status()
            body = resp.json()
            tid = body.get("task_id") or (body.get("task") or {}).get("id") or body.get("id")
            if not tid:
                raise RuntimeError(f"POST /api/tasks did not return a task id: {body}")
            self.track(tid)
            return tid

        @property
        def tracked(self) -> list[str]:
            return list(created)

    tracker = _Tracker()
    try:
        yield tracker
    finally:
        # Teardown runs even on test failure. Delete every tracked ID.
        # A 404 means the task was already removed (by the test itself
        # or by a downstream cleanup) and is not a leak. Other errors
        # are logged but not raised, so one stuck ID does not mask the
        # rest of the suite's results.
        for tid in list(created):
            try:
                await client.delete(f"/api/tasks/{tid}")
            except Exception as exc:  # noqa: BLE001
                import sys
                print(
                    f"[live_task_tracker] failed to delete {tid}: {exc}",
                    file=sys.stderr,
                )


@pytest.fixture(autouse=True)
def _reset_worktree_mutex():
    """Reset the module-level asyncio.Lock in spawn_isolation between tests.

    asyncio.Lock binds to the first event loop that acquires it. pytest-asyncio
    creates a fresh loop per test, so any test that calls create_worktree or
    remove_worktree (directly or via the HTTP endpoint) will leave the lock
    bound to a dead event loop. The next test then fails with:
      '<lock> is bound to a different event loop'
    Replacing the lock object before and after each test keeps it unbound.
    """
    import asyncio
    _siso = None
    try:
        import services.spawn_isolation as _siso
        _siso._worktree_git_mutex = asyncio.Lock()
    except Exception:
        pass
    yield
    try:
        if _siso is not None:
            _siso._worktree_git_mutex = asyncio.Lock()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _reset_spawn_throttle():
    """Reset services.spawn_throttle between tests (→2130).

    services.spawn_throttle._throttle is a module-level SpawnBurstThrottle
    holding two pieces of state that cannot survive a pytest-asyncio test
    boundary:

      1. asyncio.Lock — binds to the first event loop that acquires it.
         pytest-asyncio creates a fresh loop per test, so the lock is left
         pointing at a dead loop for every subsequent test. Awaiting it
         from a new loop blocks the loop forever in kqueue.control(None)
         instead of raising a useful error.
      2. Deque[float] of spawn timestamps — the 3 spawns per 30s burst
         limit. With persistence across tests, ~4 routes calling
         /api/agents/spawn within a 30s wall-clock window leave the
         bucket full and the next test queues for up to
         MYOS_SPAWN_MAX_WAIT_S (default 90s).

    Together these wedged the full backend suite for 10+ minutes whenever
    test ordering put 4+ spawn-route tests close together. Replacing the
    singleton before and after each test keeps the lock unbound and the
    bucket empty.
    """
    from services import spawn_throttle
    spawn_throttle.reset_for_testing()
    yield
    spawn_throttle.reset_for_testing()


@pytest.fixture(autouse=True)
def _reset_connections_cache():
    """Drop every cached connection-status payload before and after each test.

    The four connection-status endpoints (Gmail, Calendar, Drive, Slack)
    serve their payloads from a short TTL in-memory cache. Tests that
    patch ``TOKEN_PATH`` or the service layer expect a fresh computation
    every request. Without this reset, the second /api/gmail/auth/status
    call in a run would return the first test's cached dict.
    """
    from services import connections_cache
    connections_cache.invalidate_all()
    yield
    connections_cache.invalidate_all()


@pytest.fixture(autouse=True)
def _reset_template_persona_cache():
    """Drop the persona-templates in-memory cache before and after each test.

    The cache is class-level state on AgentTemplatesStore. Tests that
    monkeypatch AGENT_TEMPLATES_PATH would otherwise see the previous
    test's cached payload because the signature uses the path string.
    """
    try:
        from services.agent_templates_store import AgentTemplatesStore
        AgentTemplatesStore._invalidate_persona_cache()
        yield
        AgentTemplatesStore._invalidate_persona_cache()
    except Exception:
        # If the store cannot be imported in a stripped-down test env,
        # do not block the rest of the suite.
        yield


@pytest.fixture(autouse=True)
def clear_costs_caches(tmp_path, monkeypatch):
    """Reset the costs aggregation cache, SQLite usage ledger path, and savings TTL cache before each test.

    Both caches are module-level singletons that persist across tests.
    Without this reset, a test that warms the cache can cause a subsequent
    test (which patches subprocess or the audit path) to see stale data
    instead of the fresh result it expects.
    """
    import tempfile
    from pathlib import Path
    from routers import costs as costs_router
    from routers import usage as usage_router
    from services.token_metrics import invalidate_savings_cache
    from services.usage_ledger import get_usage_ledger

    # Give each test an isolated YOUROS_HOME subdirectory so usage_ledger.db
    # and any lazy data_path() callers never bleed across tests.
    isolated_youros_home = tmp_path / "usage_fixture"
    isolated_youros_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(get_usage_ledger(), "_explicit_db_path", isolated_youros_home / "usage_ledger.db")
    monkeypatch.setattr(costs_router, "_local_sources_config_path", lambda: isolated_youros_home / "usage_sources.json")
    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "0")
    from services import conversation_index
    monkeypatch.setattr(conversation_index, "_db_path", lambda: isolated_youros_home / "conversations.db")

    ledger = get_usage_ledger()
    ledger._initialized_for = None

    costs_router._raw_events_cache.clear()
    costs_router._agg_cache.clear()
    costs_router._savings_cache.clear()
    usage_router.reset_session_tokens_cache()
    # Redirect the savings disk snapshot to a per-test tmp file so cold-path
    # tests that patch _compute_savings_for_period still see a cache miss,
    # and so we never clobber the real user snapshot under ~/.youros/.
    tmp_snapshot = Path(tempfile.mkdtemp()) / "savings_snapshot.json"
    original_path_fn = costs_router._savings_snapshot_path
    costs_router._savings_snapshot_path = lambda: tmp_snapshot
    invalidate_savings_cache()
    try:
        yield
    finally:
        costs_router._savings_snapshot_path = original_path_fn
        costs_router._raw_events_cache.clear()
        costs_router._agg_cache.clear()
        costs_router._savings_cache.clear()
        usage_router.reset_session_tokens_cache()
        ledger._initialized_for = None
        invalidate_savings_cache()
        # Clean up per-test tmpdir. shutil.rmtree handles the case where a
        # background _refresh_savings_async thread raced teardown and wrote
        # additional files into the directory. The daemon thread + join(3)
        # ensures a stuck OS-level stat/rmdir syscall (seen in pytest-timeout
        # tracebacks as pathlib.exists→os.stat blocking) cannot stall the
        # entire test suite — the main thread moves on after 3 seconds and
        # the daemon thread is killed at process exit.
        def _cleanup_tmpdir() -> None:
            shutil.rmtree(str(tmp_snapshot.parent), ignore_errors=True)

        t = threading.Thread(target=_cleanup_tmpdir, daemon=True)
        t.start()
        t.join(timeout=3.0)


@pytest.fixture(autouse=True)
def _reset_gemini_client_cache():
    """Clear the module-level Gemini client cache before and after each test.

    _GEMINI_CLIENT_CACHE stores (api_key, model_name) -> (model_name, model)
    entries that survive between tests. When an earlier test mocks out
    google.generativeai and calls stream_gemini, it populates the cache
    with a mock model instance. A later test with the same api_key and
    model_name skips _genai.GenerativeModel() entirely (cache hit), so
    its fresh mock is never used and assertions on mock_model.start_chat
    fail with "Called 0 times".
    """
    from services.chat_providers import _clear_gemini_client_cache
    _clear_gemini_client_cache()
    yield
    _clear_gemini_client_cache()


@pytest.fixture(autouse=True)
def _reset_anthropic_client_cache():
    """Clear the module-level Anthropic client cache before and after each test.

    _ANTHROPIC_CLIENT_CACHE stores api_key -> AsyncAnthropic client. When
    an earlier test patches ``anthropic.AsyncAnthropic`` with a fake
    factory and calls stream_anthropic or agent_anthropic, the fake
    client gets stored in the cache. A later test with the same api_key
    ("test-key" is common) picks up the stale fake instead of invoking
    its own patched factory, so assertions on the new mock fail.
    """
    from services.chat_providers import _clear_anthropic_client_cache
    _clear_anthropic_client_cache()
    yield
    _clear_anthropic_client_cache()


@pytest.fixture(autouse=True)
def _reset_activity_context_cache():
    """Clear the module-level recent-activity cache before and after each test.

    _ACTIVITY_CONTEXT_CACHE stores the formatted recent-activity block
    for ``_ACTIVITY_CONTEXT_TTL_S`` seconds to save an audit.jsonl read
    on every chat turn. Tests that patch ``read_audit_entries`` to
    return different data must clear this cache or they will see stale
    output from a previous test's run.
    """
    from services.chat_providers import _clear_activity_context_cache
    _clear_activity_context_cache()
    yield
    _clear_activity_context_cache()


@pytest.fixture(autouse=True)
def _isolate_agent_state(tmp_path, monkeypatch):
    """Isolate the module-level ``agent_metadata`` dict and its on-disk
    persistence file from every test run.

    ``routers.agents`` keeps a process-wide ``agent_metadata`` dict that is
    rehydrated from ``.ostk/agent_state.json`` at import time. Three
    ``test_correct_agent_*`` tests call ``_save_agent_state()`` directly
    (unmocked), which writes whatever the dict currently holds back to the
    real file. That means:

      1. A previous pytest session, or a live myOS process, can leave
         rows like ``triage-wip-and-restore-demo`` or a stale
         ``cc-new-agent`` on disk. Module import pulls them into memory.
      2. Any test that asserts a specific agent's metadata shape
         (notably ``test_register_endpoint_stores_metadata``) sees the
         polluted row and fails intermittently depending on which tests
         ran before it in the same process.
      3. The correct-agent tests then checkpoint the already-polluted
         dict back to disk, persisting the leak across sessions.

    This fixture snapshots ``agent_metadata`` and ``active_agents`` at the
    start of each test, redirects the persistence path to
    ``tmp_path/agent_state.json`` so no real writes happen, clears the
    dicts, and restores the snapshots afterwards. Tests that add their own
    rows still see them via the module dicts. Tests that call
    ``_save_agent_state`` write to the tmp path and never touch the shared
    file.

    Also redirects OSTK_DIR so that _emit_audit_event (which constructs
    its audit.jsonl path from OSTK_DIR at call time) writes to a tmp
    directory rather than the production .ostk/audit.jsonl. Without this,
    every POST /register call during tests appends a real agent.registered
    event to the live audit log, causing test-named agents to appear in
    the production GET /api/agents response.

    Also disables the _RESPONSE_STALE_SECONDS filter (set to 10 years) so
    tests with hardcoded historical timestamps are not silently dropped
    from GET /api/agents responses.
    """
    from routers import agents as agents_mod

    tmp_ostk = tmp_path / "ostk"
    tmp_ostk.mkdir(parents=True, exist_ok=True)
    tmp_state = tmp_path / "agent_state.json"
    snapshot = dict(agents_mod.agent_metadata)
    nudge_snapshot = {k: list(v) for k, v in agents_mod.nudge_history.items()}
    active_snapshot = dict(agents_mod.active_agents)

    monkeypatch.setattr(agents_mod, "OSTK_DIR", tmp_ostk)
    monkeypatch.setattr(agents_mod, "AGENT_STATE_PATH", tmp_state)
    monkeypatch.setattr(agents_mod, "DELETED_AGENTS_PATH", tmp_ostk / "deleted_agents.json")
    monkeypatch.setattr(agents_mod, "DURATION_STATS_PATH", tmp_ostk / "agent_durations.json")
    monkeypatch.setattr(agents_mod, "_RESPONSE_STALE_SECONDS", 10 * 365 * 24 * 3600)
    agents_mod.agent_metadata.clear()
    agents_mod.nudge_history.clear()
    agents_mod.active_agents.clear()

    yield

    agents_mod.agent_metadata.clear()
    agents_mod.agent_metadata.update(snapshot)
    agents_mod.nudge_history.clear()
    agents_mod.nudge_history.update(nudge_snapshot)
    agents_mod.active_agents.clear()
    agents_mod.active_agents.update(active_snapshot)


@pytest.fixture(autouse=True)
def _guard_audit_writes(tmp_path):
    """Redirect all write_audit_entry calls to a temp file during tests.

    Without this, tests that exercise chat providers (stream_gemini,
    stream_anthropic) write real entries to .ostk/audit.jsonl, polluting
    the Cost Tracking page with phantom models like "Gemini Custom Test".

    Patches both the definition site (services.ostk) and every module
    that imports the function with ``from services.ostk import
    write_audit_entry``, so the already-bound local name is also
    redirected.
    """
    tmp_audit = tmp_path / "audit.jsonl"

    import services.ostk as ostk_mod
    real_fn = ostk_mod.write_audit_entry

    def _safe_write(entry, audit_path=None):
        real_fn(entry, audit_path=tmp_audit)

    with patch("services.ostk.write_audit_entry", side_effect=_safe_write), \
         patch("services.chat_providers.write_audit_entry", side_effect=_safe_write):
        yield


@pytest.fixture(autouse=True)
def _reset_ostk_singleton():
    """Reset the services.ostk.ostk singleton state between tests.

    The singleton carries mutable state that leaks across tests:

    1. ``_socket_available`` (None/True/False): once a test drives it to False
       (socket unavailable), all subsequent tests skip the socket path even when
       they patch ostk_socket.

    2. ``_audit_cache`` and ``_audit_tail`` (module-level dicts): keyed by
       audit.jsonl path.  A test that reads the real audit.jsonl warms the
       cache; the next test sees stale data even if it patches the audit path.

    3. Instance-attribute bleed from ``monkeypatch.setattr(ostk, "method",
       fake)``: monkeypatch restores by calling ``setattr(ostk, "method",
       original_bound_method)``, which puts the original bound method in the
       INSTANCE DICT.  Any subsequent ``patch("services.ostk.OstkService.method",
       ...)`` then misses because Python's MRO finds the instance-level attr
       first, bypassing the class-level patch.  Stripping unexpected instance
       attrs prevents this ordering sensitivity.
    """
    import services.ostk as ostk_mod

    _EXPECTED_INSTANCE_ATTRS = frozenset({"cwd", "_socket_available"})

    def _clean():
        for k in list(vars(ostk_mod.ostk)):
            if k not in _EXPECTED_INSTANCE_ATTRS:
                try:
                    delattr(ostk_mod.ostk, k)
                except AttributeError:
                    pass
        ostk_mod.ostk._socket_available = None
        ostk_mod._audit_cache.clear()
        ostk_mod._audit_tail.clear()

    _clean()
    yield
    ostk_mod.ostk._socket_available = None
    ostk_mod._audit_cache.clear()
    ostk_mod._audit_tail.clear()


@pytest.fixture(autouse=True)
def _prime_ostk_clock_cache():
    """Pre-populate _clock_cache so /api/status/clock never spawns a subprocess in tests.

    The live app primes this via start_clock_refresher() at startup. In tests,
    that background task races with the first request — the cache is cold until
    the first `ostk os clock` call completes (~500ms). Pre-priming it ensures
    the endpoint always responds in <1ms in tests so event-loop latency assertions
    (e.g. test_websocket_turn_keeps_event_loop_responsive)
    are not falsely tripped by the cold-cache subprocess fallback.
    """
    import services.ostk as ostk_mod
    fake_clock = {
        "wall": "2026-01-01T00:00:00Z",
        "session": "0s",
        "kernel": "test",
        "audit": "0 events",
        "swap": "none",
        "focus": "",
    }
    ostk_mod._clock_cache.clear()
    ostk_mod._clock_cache.update(fake_clock)
    yield
    ostk_mod._clock_cache.clear()


@pytest.fixture(autouse=True)
def _reset_gemini_detection_state():
    """Reset gemini_cli_provider._detection_lock and _detection_cache between tests.

    _detection_lock is an asyncio.Lock that binds to the first event loop that
    acquires it. pytest-asyncio creates a fresh loop per test, so any test that
    calls is_gemini_cli_available leaves the lock bound to a dead event loop.
    The next test's await of _get_detection_lock() then hangs indefinitely in
    kqueue.control(None) — same pattern as _reset_spawn_throttle (→2130).
    Resetting to None forces lazy re-creation in the new loop.

    _detection_cache persists results for 600s. A test that caches True (gemini
    available) causes subsequent tests to attempt real CLI calls, timing out.
    """
    import services.gemini_cli_provider as _gcp
    _gcp._detection_lock = None
    _gcp._detection_cache.update({"result": None, "expires_at": 0.0})
    yield
    _gcp._detection_lock = None
    _gcp._detection_cache.update({"result": None, "expires_at": 0.0})


@pytest.fixture(autouse=True)
def _pin_myos_files_dir_to_tmp(tmp_path, monkeypatch):
    """Redirect ``MYOS_FILES_DIR`` to a tmp path for every test.

    The real dir is ``~/.youros/files/`` and is where user-facing artifacts
    live (roadmap.md, fleet outputs, etc.). Any test that exercises a
    spawn path which calls ``_save_agent_output_to_files`` would
    otherwise overwrite the user's real roadmap.md with the test's fake
    content.

    Individual tests that specifically want to inspect a write can still
    re-patch the attribute themselves (patterns like
    ``with patch.object(agents_module, "MYOS_FILES_DIR", ...)`` in
    test_agents.py already do this locally). The autouse default just
    guarantees the user's real home is never the write target.
    """
    try:
        from routers import agents as _agents_mod
    except Exception:
        yield
        return
    fake_files = tmp_path / "myos-files"
    fake_files.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_agents_mod, "MYOS_FILES_DIR", fake_files)
    yield


@pytest.fixture(autouse=True)
def _isolate_notifications_store(tmp_path, monkeypatch):
    """Redirect NOTIFICATIONS_FILE to a tmp path for every test.

    Without this, any code path that calls notifications_service.add()
    (e.g. _save_agent_output_to_files for roadmap completions) writes a
    real entry to ~/.youros/notifications.json. That causes stale
    'Roadmap ready' toasts to appear in the app after every test run,
    even though the user never created a roadmap.
    """
    try:
        import services.notifications as _notif_mod
    except Exception:
        yield
        return
    fake_notifications = tmp_path / "notifications.json"
    monkeypatch.setattr(_notif_mod, "NOTIFICATIONS_FILE", fake_notifications)
    monkeypatch.setattr(_notif_mod, "MYOS_DIR", tmp_path)
    yield


@pytest.fixture(autouse=True)
def _isolate_external_data_sources():
    """Prevent tests from reading real Claude Code transcripts or live agent state.

    The costs router calls _claude_code_usage_events() which reads
    ~/.claude/projects transcript files, injecting real usage data into
    tests that only intend to test specific audit entries.

    The sessions router calls _claude_code_transcript_sessions() and
    _agent_sessions() which read ~/.claude/projects and live agent
    metadata, injecting real session data into tests that patch
    SESSIONS_DIR to a temp dir.

    Patching these to return [] isolates each test to only the data it
    explicitly sets up.
    """
    with patch("routers.costs._claude_code_usage_events", return_value=[]), \
         patch("routers.sessions._claude_code_transcript_sessions", return_value=[]), \
         patch("routers.sessions._agent_sessions", return_value=[]):
        yield


@pytest.fixture(autouse=True)
def _isolate_live_chats(tmp_path_factory):
    """Never read this computer's real Claude, Codex, or Gemini chats in tests."""
    from services import live_chats

    empty_home = tmp_path_factory.mktemp("live-chats-home")
    live_chats.reset_cache()
    with patch.object(live_chats, "_home", return_value=empty_home):
        yield
    live_chats.reset_cache()


@pytest.fixture(autouse=True)
def _reset_api_key_cache():
    """Clear the module-level API key cache before and after each test.

    _API_KEY_CACHE stores resolved Anthropic/Gemini API keys for 60s.
    Without this reset, a test that resolves a real key from os.environ
    pollutes later tests that patch settings_store and ostk to return no
    key -- those patches are bypassed by the warm cache, causing the
    patched tests to make real API calls instead of hitting the error path.
    """
    from services.chat_providers import _clear_api_key_cache
    _clear_api_key_cache()
    yield
    _clear_api_key_cache()


# ---------------------------------------------------------------------------
# Pre-flight guard: block registry tests when live claude-code agents run
# ---------------------------------------------------------------------------


def _check_no_live_agents(curl_stdout: str) -> None:
    """Parse curl output from GET /api/agents and raise UsageError if any
    claude-code agent with status 'running' is present.

    Accepts malformed or non-JSON input silently so the fixture degrades
    gracefully when the backend is not reachable.
    """
    try:
        agents = json.loads(curl_stdout)
    except (json.JSONDecodeError, ValueError):
        return
    if not isinstance(agents, list):
        return
    live = [
        a["name"]
        for a in agents
        if isinstance(a, dict)
        and a.get("source") == "claude-code"
        and a.get("status") == "running"
    ]
    if live:
        names = ", ".join(live)
        raise pytest.UsageError(
            f"Cannot run registry tests while live claude-code agents are running: "
            f"{names}. Stop them first via "
            f"curl --connect-timeout 3 -m 5 -sSk -X POST "
            f"https://127.0.0.1:8000/api/agents/<name>/cancel"
        )


@pytest.fixture(autouse=True)
def _isolate_threads_store(tmp_path, monkeypatch):
    """Redirect threads_store to a per-test tmp file so no test writes to
    the real ~/.youros/threads.json.

    Patches both routers.threads and routers.tasks, which each hold a
    module-level reference imported from services.threads_store.

    Root cause of →1323: the ThreadsStore singleton was initialised at import
    time with THREADS_PATH = ~/.youros/threads.json. Any POST /api/threads call
    from the test suite wrote directly to the live file, surfacing ghost groups
    in the sidebar.
    """
    from services.threads_store import ThreadsStore
    import routers.tasks as tasks_mod

    tmp_store = ThreadsStore(path=tmp_path / "threads.json")
    # routers.threads no longer imports threads_store (→1330: routes return 410)
    monkeypatch.setattr(tasks_mod, "threads_store", tmp_store)
    yield


def _guard_jsonl_ids(content: bytes) -> set[str]:
    """Return the set of 'id' values parsed from a JSONL byte string."""
    import json as _json
    ids: set[str] = set()
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = _json.loads(line)
            needle_id = obj.get("id")
            if needle_id:
                ids.add(str(needle_id))
        except Exception:
            pass
    return ids


def _issues_only_external_activity(before: bytes | None, after: bytes | None) -> bool:
    """True when issues.jsonl changed but no new needle IDs were introduced.

    Concurrent ostk agents closing needles rewrite issues.jsonl: existing
    entries change status or are removed, but no new IDs appear.  When
    after_ids ⊆ before_ids the change is entirely external — no test-
    originated needle leaked into the real store (→1723).

    Returns False when before == after (no change) or when a new ID appears
    (potential test leak, keep the guard loud).
    """
    if before is None or after is None or before == after:
        return False
    return _guard_jsonl_ids(after) <= _guard_jsonl_ids(before)


@pytest.fixture(autouse=True)
def _guard_real_store_writes():
    """Fail any test that silently writes to the real ostk or myOS data stores.

    Snapshots the content of issues.jsonl and threads.json before the test,
    then asserts both are unchanged after. Writes that sneak past the isolation
    fixtures (e.g. via a raw subprocess call to the real ostk binary) are caught
    here instead of persisting silently into the live store.

    Uses content comparison (bytes), not (mtime_ns, size). Concurrent ostk
    commands that atomically rewrite the file with identical content only bump
    mtime — a content-based snapshot ignores those and avoids the false-positive
    that made test_complete_agent_hook_queues_on_transport_failure flaky (→1460).

    For issues.jsonl, changes where no new needle IDs appeared are tolerated —
    they indicate concurrent ostk agents closing/modifying existing needles,
    not the test leaking new data into the real store (→1723).

    Defined last so its teardown assertion runs while the isolation fixtures are
    still patched — it can see the real on-disk files, not the tmp copies.
    """
    from pathlib import Path
    # Use REAL_PROJECT_ROOT captured at the top of conftest.py (→2042)
    # so we guard the real repo even when config.PROJECT_ROOT is patched.

    # Sentinel: file exists but the read blocked (e.g. ostk kernel holds an
    # exclusive lock on issues.jsonl while rewriting it).  When either snap
    # times out we skip the comparison rather than hanging for 30 s per test.
    # Root cause: in worktree contexts PROJECT_ROOT/.ostk/needles/ resolves
    # through a symlink to the live repo store which the kernel locks on write.
    _TIMEOUT = object()

    def _snap(path: Path):
        # All path I/O (exists check + read) runs inside the daemon thread so
        # the main test thread is never blocked even when the OS enters D-state
        # on the syscall (observed on macOS APFS when the ostk kernel holds a
        # VFS-level lock during an atomic rename of issues.jsonl).  A 0.1 s
        # join timeout is enough for fast local reads; stalled threads are
        # abandoned as daemons and will exit when the process does.
        result: list = [_TIMEOUT]

        def _read() -> None:
            try:
                if not path.exists():
                    result[0] = None
                    return
                result[0] = path.read_bytes()
            except OSError:
                result[0] = None

        t = threading.Thread(target=_read, daemon=True)
        t.start()
        t.join(timeout=0.1)
        return result[0]

    issues_path = REAL_PROJECT_ROOT / ".ostk" / "needles" / "issues.jsonl"
    threads_path = Path.home() / ".youros" / "threads.json"

    # In worktree contexts .ostk/needles is a symlink to the live repo store.
    # The ostk kernel rewrites issues.jsonl atomically on every needle change;
    # read threads targeting this symlink can accumulate in D-state
    # (uninterruptible I/O wait) when the kernel holds the VFS lock during the
    # rename.  Over a full suite run (~6000 tests × 4 snaps each) the count of
    # stranded daemon threads reaches a threshold that prevents Python from
    # exiting after the last test file, producing an "unkillable / exiting"
    # hang attributed to the last test that ran (→2158 root-cause fix).
    # Skip snapping issues.jsonl entirely when the path is symlinked — the
    # comparison guard is already a no-op in that configuration, so we lose
    # no safety coverage.
    _issues_is_shared_store = issues_path.parent.is_symlink()
    snap_issues = _TIMEOUT if _issues_is_shared_store else _snap(issues_path)
    snap_threads = _snap(threads_path)

    yield

    after_issues = _TIMEOUT if _issues_is_shared_store else _snap(issues_path)
    if (
        not _issues_is_shared_store
        and after_issues is not _TIMEOUT
        and snap_issues is not _TIMEOUT
        and after_issues != snap_issues
        and not _issues_only_external_activity(snap_issues, after_issues)
    ):
        raise AssertionError(
            f"Real issues.jsonl was modified during test — "
            f"a code path bypassed _isolate_tasks_ostk. "
            f"Content before: {len(snap_issues or b'')} bytes, "
            f"after: {len(after_issues or b'')} bytes"
        )

    after_threads = _snap(threads_path)
    if after_threads is not _TIMEOUT and snap_threads is not _TIMEOUT:
        assert after_threads == snap_threads, (
            f"Real threads.json was modified during test — "
            f"a code path bypassed _isolate_threads_store. "
            f"Content before: {len(snap_threads or b'')} bytes, "
            f"after: {len(after_threads or b'')} bytes"
        )


@pytest.fixture(autouse=True)
def _guard_os_kill_in_tests(monkeypatch):
    """Prevent tests with fake hardcoded PIDs from signalling unrelated OS processes.

    On fresh Linux CI VMs, system/runner processes (such as GitHub Actions'
    Runner.Worker) occupy low PIDs (1000-5000) that collide with hardcoded fake
    PIDs in tests (e.g. 4242, 1234, 3131). Sending SIGTERM/SIGKILL to such a
    PID kills the CI runner itself and hangs the job until the 20m watchdog.
    Only allow non-zero signals to processes that are descendants of the
    current pytest process; treat any other PID as absent (ProcessLookupError).
    """
    real_kill = os.kill
    real_killpg = getattr(os, "killpg", None)
    my_pid = os.getpid()

    def _is_descendant(target_pid: int) -> bool:
        if target_pid <= 0 or target_pid == my_pid:
            return False
        cur = target_pid
        seen = set()
        for _ in range(16):
            if cur in seen or cur <= 1:
                return False
            seen.add(cur)
            ppid = None
            stat_path = Path(f"/proc/{cur}/stat")
            if stat_path.exists():
                try:
                    raw = stat_path.read_text(encoding="utf-8", errors="replace")
                    rparen = raw.rfind(")")
                    if rparen != -1:
                        fields = raw[rparen + 2:].split()
                        if len(fields) >= 2:
                            ppid = int(fields[1])
                except Exception:
                    ppid = None
            if ppid is None:
                try:
                    out = subprocess.run(
                        ["ps", "-o", "ppid=", "-p", str(cur)],
                        capture_output=True, text=True, timeout=2,
                    ).stdout.strip()
                    ppid = int(out) if out else None
                except Exception:
                    return False
            if ppid is None:
                return False
            if ppid == my_pid:
                return True
            cur = ppid
        return False

    def _safe_kill(pid: int, sig: int):
        if sig != 0 and not _is_descendant(int(pid)):
            raise ProcessLookupError(f"Blocked non-zero signal {sig} to non-child PID {pid} in test")
        return real_kill(pid, sig)

    monkeypatch.setattr(os, "kill", _safe_kill)
    if real_killpg is not None:
        def _safe_killpg(pgid: int, sig: int):
            if sig != 0 and not _is_descendant(int(pgid)):
                raise ProcessLookupError(f"Blocked non-zero signal {sig} to non-child PGID {pgid} in test")
            return real_killpg(pgid, sig)
        monkeypatch.setattr(os, "killpg", _safe_killpg)


@pytest.fixture(autouse=True)
def _preflight_no_live_agents(request):
    """Block test execution if live claude-code agents are running.

    Only activates for tests marked with @pytest.mark.touches_agent_registry.
    When the backend is unreachable the check is skipped rather than
    blocking the whole test session.
    """
    if not request.node.get_closest_marker("touches_agent_registry"):
        return
    result = subprocess.run(
        [
            "curl",
            "--connect-timeout", "1",
            "-m", "2",
            "-sSk",
            "https://127.0.0.1:8000/api/agents",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return
    _check_no_live_agents(result.stdout)


# ---------------------------------------------------------------------------
# Assertion-free test guard (→2067)
# A test with no assert/raises/warns always passes even when the code under
# test is broken.  The hook below fails any such test before it runs.
# ---------------------------------------------------------------------------
import ast as _ast
import inspect as _inspect
import os as _os
import textwrap as _textwrap
import warnings as _warnings


def _has_assertion(func) -> bool:
    """Return True if *func* source contains at least one meaningful assertion."""
    try:
        src = _textwrap.dedent(_inspect.getsource(func))
        tree = _ast.parse(src)
    except Exception:
        return True  # can't inspect — benefit of the doubt
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Assert):
            return True
        if isinstance(node, _ast.With):
            for item in node.items:
                call = item.context_expr
                if isinstance(call, _ast.Call):
                    fn = call.func
                    if isinstance(fn, _ast.Attribute) and fn.attr in ("raises", "warns"):
                        return True
        if isinstance(node, _ast.Call):
            fn = node.func
            if isinstance(fn, _ast.Attribute):
                if fn.attr in ("raises", "warns", "fail"):
                    return True
                # unittest.mock assertions: assert_called_with, assert_not_called,
                # assert_called_once, assert_any_call, assert_has_calls, etc.
                # These are real assertions even though they don't use the `assert` keyword.
                if fn.attr.startswith("assert_"):
                    return True
            if isinstance(fn, _ast.Name) and fn.id == "fail":
                return True
    return False


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    """Flag assertion-free test functions (→2067).

    Warn by default so the signal is visible without breaking the suite.
    Set MYOS_ENFORCE_ASSERTION_GUARD=1 to hard-fail — flip that on once the
    existing assertion-free tests are triaged (given real assertions or
    marked @pytest.mark.no_assert).
    """
    func = getattr(item, "function", None)
    if func is not None and not _has_assertion(func):
        skip_markers = {"skip", "xfail", "no_assert"}
        if not any(item.get_closest_marker(m) for m in skip_markers):
            msg = (
                f"Assertion-free test: '{item.nodeid}' contains no assert, "
                "pytest.raises, or pytest.warns — it will always pass even "
                "when the code is broken.  Add at least one assertion, or "
                "mark with @pytest.mark.no_assert if the test legitimately "
                "relies on a fixture that asserts internally."
            )
            if _os.environ.get("MYOS_ENFORCE_ASSERTION_GUARD") == "1":
                pytest.fail(msg, pytrace=False)
            else:
                _warnings.warn(msg, stacklevel=2)
    yield


@pytest.fixture(autouse=True)
def _reset_github_response_cache():
    """Clear the github service in-process response cache before and after each test.

    get_pr (and list_issues) cache results keyed by a tuple. Tests that
    patch _github_get with the same owner/repo/number but different payloads
    would otherwise get the first test's cached result instead of calling
    the mock again.
    """
    from services.github import _cache_clear
    _cache_clear()
    yield
    _cache_clear()


@pytest.fixture(autouse=True)
def _fresh_snapshot_compute_lock():
    """Give every test its own agents snapshot lock.

    routers.agents keeps one module-level asyncio.Lock. The real app has a
    single event loop, so that is fine, but every async test runs in its own
    loop. The first test that contends the lock binds it to that loop, and
    the next test that contends it fails with "is bound to a different event
    loop" (seen with test_agent_http_drops.py followed by
    test_agents_snapshot_single_flight.py, in the full suite and the smoke
    test). A fresh lock per test removes the order dependence.
    """
    import asyncio

    import routers.agents as _agents_mod

    _agents_mod._snapshot_compute_lock = asyncio.Lock()
    yield
    _agents_mod._snapshot_compute_lock = asyncio.Lock()


@pytest.fixture(autouse=True)
def _fresh_agents_cached_snapshot():
    """Give every test an empty agents list cache (→3213).

    GET /api/agents stores its computed list in the module-level
    routers.agents._cached_snapshot. A test that lists agents while it has
    fake rows leaves those rows in the cache after its own agent_metadata is
    restored, so the next test that lists agents sees a ghost row (seen with
    test_2956_board_trust.py followed by test_1308_ttl_stale_rows.py). Reset
    the cache before and after each test, even when the test fails.
    """
    import routers.agents as _agents_mod

    def _empty() -> dict:
        return {"agents": [], "computed_at": None, "daemon_running": False}

    _agents_mod._cached_snapshot = _empty()
    yield
    _agents_mod._cached_snapshot = _empty()


@pytest.fixture(autouse=True)
def _never_run_the_real_antigravity(monkeypatch):
    """Tests must not talk to Google through a developer's own sign-in.

    A test that wants the program points ANTIGRAVITY_CLI_PATH at a stand-in.
    """
    import os

    from services import antigravity_provider

    monkeypatch.setattr(
        antigravity_provider, "find_program", lambda: os.environ.get("ANTIGRAVITY_CLI_PATH") or None
    )
    antigravity_provider.forget_status()
    yield
    antigravity_provider.forget_status()


_AI_HOSTS = ("anthropic.com", "googleapis.com", "openai.com", "chatgpt.com")
_AI_KEYS = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY")
_AI_PROGRAMS = frozenset({"claude", "codex", "gemini", "agy", "antigravity"})


@pytest.fixture(autouse=True)
def _no_real_ai_from_tests(monkeypatch, request):
    """Stop real AI requests at the door, and fail the test that made one.

    The code that chooses between a subscription and a paid key runs for real
    here, so a billing mistake cannot hide. Only the way out is closed: looking
    up an AI company's address, and starting a real AI program. A test's own
    stand-in program, made in a temp folder, still runs, and so does the real
    Codex in tests marked ``pretend_ai_server``, which talks to this computer.

    Every test starts signed out of the Claude program, with no saved AI keys.
    A developer's own sign-in or keychain must not change a result or be used.
    """
    import shutil
    import socket
    import subprocess

    from services import claude_code_provider as _cc
    from services.ostk import OstkService

    caught: list[str] = []
    pretend_server = request.node.get_closest_marker("pretend_ai_server") is not None
    real_secret, real_run = OstkService.secret_get, OstkService._run
    real_lookup, real_start = socket.getaddrinfo, subprocess.Popen.__init__
    temp = os.path.realpath(tempfile.gettempdir())

    def lookup(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else str(host or "")
        if name.endswith(_AI_HOSTS):
            caught.append(name)
            raise socket.gaierror(socket.EAI_NONAME, f"Tests may not contact {name}")
        return real_lookup(host, *args, **kwargs)

    def start(self, args, *rest, **kwargs):
        program = str(args if isinstance(args, (str, os.PathLike)) else args[0])
        asks_nothing = [] if isinstance(args, (str, os.PathLike)) else [str(a) for a in list(args)[1:2]]
        if os.path.basename(program) in _AI_PROGRAMS and not pretend_server and asks_nothing != ["--version"]:
            found = os.path.realpath(shutil.which(program) or program)
            if os.path.exists(found) and not found.startswith((temp, "/private/tmp", "/tmp")):
                if asks_nothing != ["agents"]:  # only lists the chats open on this computer
                    caught.append(program)
                raise FileNotFoundError(f"Tests may not start the real {program}")
        return real_start(self, args, *rest, **kwargs)

    async def signed_out(_path):
        return {"loggedIn": False}

    async def secret(self, key):
        # A test that fakes the keychain program still gets its own answer.
        real_keychain = type(self)._run is real_run and "_run" not in vars(self)
        return "" if key in _AI_KEYS and real_keychain else await real_secret(self, key)

    for name in _AI_KEYS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(OstkService, "secret_get", secret)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(subprocess.Popen, "__init__", start)
    monkeypatch.setattr(_cc, "_run_auth_status", signed_out)
    _cc.clear_detection_cache()
    yield
    _cc.clear_detection_cache()
    assert not caught, f"This test tried to use a real AI: {sorted(set(caught))}"
