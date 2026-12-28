import asyncio
from pathlib import Path

from dotenv import load_dotenv
from services.youros_paths import youros_home

# Load .env before any router imports so that environment variables (like
# GOOGLE_CLIENT_ID) are available when modules read them at import time.
load_dotenv(Path(__file__).resolve().parent / ".env")
# Also load the repo-root .env. Some OAuth client IDs (SLACK_CLIENT_ID,
# GITHUB_CLIENT_ID) live there alongside api/.env. load_dotenv does not
# override already-set keys, so api/.env still wins on the rare overlap.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# →2042 diagnostics: dump every Python thread's stack on SIGUSR1. sample(1)
# cannot unwind CPython frames, so an event-loop freeze is invisible at the
# Python level without this. `kill -USR1 <worker-pid>` prints all stacks to
# stderr (captured in the dev-backend log). Cheap and safe; the registration
# itself does nothing until the signal arrives.
import faulthandler as _faulthandler
import signal as _signal


def _register_optional_stack_dump_signal() -> bool:
    """Register SIGUSR1 stack dump on POSIX; skip cleanly on Windows."""
    sig_usr1 = getattr(_signal, "SIGUSR1", None)
    reg_fn = getattr(_faulthandler, "register", None)
    if sig_usr1 is None or not callable(reg_fn):
        return False
    try:
        reg_fn(sig_usr1, all_threads=True)
        return True
    except (OSError, RuntimeError, ValueError):
        return False


_register_optional_stack_dump_signal()

# Outbound HTTPS (Google's token endpoint, etc.) must be able to verify TLS
# certificates. The macOS framework Python ships with no system CA bundle, so
# bare-urllib calls in services.google_auth fail CERTIFICATE_VERIFY_FAILED,
# which surfaced as the endless Gmail/Calendar reconnect loop. Wire certifi in
# before any router imports create SSL contexts. See services/ssl_bootstrap.py.
from services.ssl_bootstrap import install_certifi_default as _install_certifi_default
_install_certifi_default()

import asyncio
import ipaddress
from contextlib import asynccontextmanager, nullcontext
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from services.staticfiles_ws_guard import StaticFilesWSGuard, SPAStaticFiles
from services.request_trace import TraceMiddleware
from services.loopback_guard import LoopbackGuardMiddleware, _running_under_pytest
from services.host_guard import HostGuardMiddleware, parse_host_header
from services.origin_guard import OriginGuardMiddleware, _header as _origin_header
from services.remote_access import (
    DEFAULT_REMOTE_PORT,
    REMOTE_NATIVE_ORIGIN,
    ListenerTagMiddleware,
    RemoteDeviceAuthMiddleware,
    _normalize_origin as _normalize_remote_origin,
    is_remote_request,
    remote_access_service,
)
from services.security_headers import SecurityHeadersMiddleware
from services.slow_call_middleware import SlowCallMiddleware
from services.app_paths import get_dist_dir
from services.cli_paths import resolve_cli_binary

from routers import tasks, dashboard, settings, agents, chat, status, projects, transcripts, costs, auth, onboarding, onboarding_pack, search, threads, secrets, activity, specs, guesswho, files, beautify, drive, notifications, upgrade, sync, calendar, gmail, gmail_reply, gmail_triage, meeting_prep, meeting_tasks as meeting_tasks_router, workspace, briefing, workflows, export, task_suggestions as task_suggestions_router, recurring_tasks as recurring_tasks_router, agent_patterns, agentfiles, indexing, knowledge, predictions, growth, task_audit, github, push, decisions, sessions, prototypes, models as models_router, trace, providers, since_you_last_looked, agent_undo, mcp_catalog, my_setup, gemini as gemini_router, inbox as inbox_router, spec_drive
from routers import theme_rollup
from routers import tool_approvals as tool_approvals_router
from routers import tack as tack_router
from routers import patterns as patterns_router
from routers import git as git_router
from routers import adhd as adhd_router
from routers import memory as memory_router
from routers import events as events_router
from routers import user_memory as user_memory_router
from routers import ostk as ostk_router
from routers import agent_uploads as agent_uploads_router
from routers import gemini_capture as gemini_capture_router
from routers import internal as internal_router
from routers import narrative as narrative_router
from routers import coordination as coordination_router
from routers import reminders as reminders_router
from routers import rules as rules_router
from routers import chat_models as chat_models_router
from routers import chat_preview as chat_preview_router
from routers import intel as intel_router
from routers import usage as usage_router
from routers import contacts as contacts_router
from routers import skills as skills_router
from routers import time as time_router
from routers import primitives as primitives_router
from routers import parked_tasks as parked_tasks_router
from routers import turn_audit as turn_audit_router
from routers import cross_search as cross_search_router
from routers import dogfood_telemetry as dogfood_telemetry_router
from routers import spec_critique as spec_critique_router
from routers import engine as engine_router
from routers import menubar as menubar_router
from routers import ai_import as ai_import_router
from routers import focus as focus_router
from routers import capture as capture_router
from routers import nudges as nudges_router
from routers import remote_access as remote_access_router
from routers import agent_reviews as agent_reviews_router
from routers import webhooks as webhooks_router
from routers import secret_proxy as secret_proxy_router
from services.settings_store import is_enterprise_enabled, is_team_mode_enabled


async def _start_optional_enterprise_schedulers(keep_fn):
    """Start Work background loops only when enterprise_enabled is True."""
    global _atlassian_sync_task, _portfolio_scheduler_task
    if not is_enterprise_enabled():
        return
    if _atlassian_sync_task is None or _atlassian_sync_task.done():
        atl_task = await schedule_atlassian_sync()
        if isinstance(atl_task, asyncio.Task):
            _atlassian_sync_task = keep_fn(atl_task)
    if _portfolio_scheduler_task is None or _portfolio_scheduler_task.done():
        from services.portfolio_health import start_portfolio_scheduler

        port_task = await start_portfolio_scheduler()
        if isinstance(port_task, asyncio.Task):
            _portfolio_scheduler_task = keep_fn(port_task)
        elif port_task is not None:
            keep_fn(port_task)


async def ensure_work_schedulers_started(target_app: FastAPI | None) -> bool:
    """Idempotently start Work schedulers when Work mode is enabled after cold boot."""
    if target_app is None:
        return False
    if not is_enterprise_enabled():
        return False
    if not getattr(target_app.state, "autonomous_background_started", False):
        return False
    if is_standby_mode():
        return False
    atl_needed = _atlassian_sync_task is None or _atlassian_sync_task.done()
    port_needed = _portfolio_scheduler_task is None or _portfolio_scheduler_task.done()
    if not (atl_needed or port_needed):
        return False
    await _start_optional_enterprise_schedulers(_keep)
    return True


import logging as _logging
import os as _os
import re as _re

_TICKET_QS_RE = _re.compile(r"([?&]ticket=)[^&\s\"'<>]+", _re.IGNORECASE)


def redact_ticket_query(text: str) -> str:
    """Replace any ?ticket=... or &ticket=... query parameter value with [REDACTED]."""
    return _TICKET_QS_RE.sub(r"\1[REDACTED]", text)


class _TicketQueryRedactionFilter(_logging.Filter):
    """Logging filter that strips raw single-use WS/SSE tickets from log messages."""

    def filter(self, record: _logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "ticket=" in record.msg.lower():
            record.msg = redact_ticket_query(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_ticket_query(arg)
                    if isinstance(arg, str) and "ticket=" in arg.lower()
                    else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (
                        redact_ticket_query(v)
                        if isinstance(v, str) and "ticket=" in v.lower()
                        else v
                    )
                    for k, v in record.args.items()
                }
        return True


def install_ticket_log_redaction() -> None:
    """Attach _TicketQueryRedactionFilter idempotently to access and app loggers."""
    for logger_name in ("uvicorn.access", "uvicorn.error", "uvicorn", ""):
        target_logger = _logging.getLogger(logger_name)
        if not any(isinstance(f, _TicketQueryRedactionFilter) for f in target_logger.filters):
            target_logger.addFilter(_TicketQueryRedactionFilter())


install_ticket_log_redaction()

_STARTUP_TASKS: set = set()
_standby_override: bool | None = None
_autonomous_background_started: bool = False
_atlassian_sync_task: asyncio.Task | None = None
_portfolio_scheduler_task: asyncio.Task | None = None
_remote_listener_server = None
_remote_listener_task: asyncio.Task | None = None
_remote_listener_running: bool = False
_remote_listener_error: str | None = None


def get_remote_listener_state() -> dict[str, object]:
    """Return the real runtime state of the in-process remote listener."""
    task = _remote_listener_task
    server = _remote_listener_server
    listening = bool(
        task is not None
        and not task.done()
        and server is not None
        and (getattr(server, "started", False) or _remote_listener_running)
    )
    return {
        "listening": listening,
        "listener_error": None if listening else _remote_listener_error,
    }


def is_standby_mode() -> bool:
    """Return True while this backend process is running in warm-standby mode."""
    if _standby_override is not None:
        return _standby_override
    return _os.environ.get("YOUROS_STANDBY", "").strip().lower() in ("1", "true", "yes")


def _clear_standby_mode(target_app: FastAPI) -> None:
    """Exit standby mode in-process and clear YOUROS_STANDBY for child processes."""
    global _standby_override
    _standby_override = None
    _os.environ.pop("YOUROS_STANDBY", None)
    target_app.state.standby = False


def _reset_lifespan_runtime_state(target_app: FastAPI) -> None:
    """Reset runtime startup flags on lifespan shutdown (clean across test runs)."""
    global _autonomous_background_started, _standby_override, _atlassian_sync_task, _portfolio_scheduler_task
    global _remote_listener_server, _remote_listener_task, _remote_listener_running, _remote_listener_error
    _autonomous_background_started = False
    _standby_override = None
    _atlassian_sync_task = None
    _portfolio_scheduler_task = None
    _remote_listener_server = None
    _remote_listener_task = None
    _remote_listener_running = False
    _remote_listener_error = None
    target_app.state.autonomous_background_started = False
    target_app.state.standby = is_standby_mode()


async def _start_remote_listener(target_app: FastAPI) -> bool:
    """Start the dedicated in-process remote-access listener on 127.0.0.1:8010.

    Starts ONLY when remote access is enabled in remote_devices.json, we are
    NOT running under pytest, and we are NOT in warm-standby mode. Startup or
    port-bind errors are recorded in ``_remote_listener_error`` and logged as
    warnings so they never crash the main :8000 backend.
    """
    global _remote_listener_server, _remote_listener_task, _remote_listener_running, _remote_listener_error
    if _running_under_pytest() or is_standby_mode():
        return False
    if _remote_listener_task is not None and not _remote_listener_task.done():
        return bool(
            _remote_listener_server is not None
            and (getattr(_remote_listener_server, "started", False) or _remote_listener_running)
        )
    try:
        cfg = remote_access_service.get_config()
    except Exception:
        return False
    if not cfg.get("enabled"):
        _remote_listener_running = False
        _remote_listener_error = None
        return False

    remote_port = int(cfg.get("port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT)
    import logging as _logging
    import uvicorn

    _remote_listener_running = False
    _remote_listener_error = None

    remote_log = _logging.getLogger("youros.remote_access")
    remote_asgi = ListenerTagMiddleware(target_app, listener="remote")
    config = uvicorn.Config(
        remote_asgi,
        host="127.0.0.1",
        port=remote_port,
        proxy_headers=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    server.capture_signals = lambda: nullcontext()
    _remote_listener_server = server

    async def _serve_remote() -> None:
        global _remote_listener_running, _remote_listener_error
        try:
            await server.serve()
        except asyncio.CancelledError:
            raise
        except SystemExit as exc:
            _remote_listener_running = False
            _remote_listener_error = (
                f"Could not bind port {remote_port} (already in use or unavailable)"
            )
            remote_log.warning(
                "Remote access listener on 127.0.0.1:%s failed to bind: %s",
                remote_port,
                exc,
            )
        except (OSError, Exception) as exc:
            _remote_listener_running = False
            _remote_listener_error = str(exc) or f"Could not bind port {remote_port}"
            remote_log.warning(
                "Remote access listener on 127.0.0.1:%s failed or stopped: %s",
                remote_port,
                exc,
            )
        finally:
            _remote_listener_running = False

    task = asyncio.create_task(_serve_remote())
    _remote_listener_task = task

    # Wait briefly (up to 1s) for uvicorn to either bind or fail startup so
    # status/config callers immediately see accurate listening & listener_error.
    deadline = asyncio.get_running_loop().time() + 1.0
    while asyncio.get_running_loop().time() < deadline:
        if getattr(server, "started", False):
            _remote_listener_running = True
            _remote_listener_error = None
            remote_log.info("Started in-process remote access listener on 127.0.0.1:%s", remote_port)
            return True
        if task.done():
            _remote_listener_running = False
            if not _remote_listener_error:
                _remote_listener_error = f"Could not bind port {remote_port}"
            return False
        await asyncio.sleep(0.02)

    if getattr(server, "started", False):
        _remote_listener_running = True
        _remote_listener_error = None
        remote_log.info("Started in-process remote access listener on 127.0.0.1:%s", remote_port)
        return True
    if task.done():
        _remote_listener_running = False
        if not _remote_listener_error:
            _remote_listener_error = f"Could not bind port {remote_port}"
        return False
    return False


async def _stop_remote_listener() -> None:
    """Cleanly stop the in-process remote-access uvicorn listener if running."""
    global _remote_listener_server, _remote_listener_task, _remote_listener_running, _remote_listener_error
    server = _remote_listener_server
    task = _remote_listener_task
    _remote_listener_server = None
    _remote_listener_task = None
    _remote_listener_running = False
    _remote_listener_error = None
    if server is not None:
        server.should_exit = True
    if task is not None and not task.done():
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        except BaseException:
            pass


async def _start_autonomous_background_work(target_app: FastAPI) -> bool:
    """Start all autonomous startup sweeps and background loops (idempotent).

    Skipped during warm-standby boot (YOUROS_STANDBY=1) so the temporary backup
    backend does not race primary :8000 on disk state, session folders, or
    queued builds. Called either at normal startup or on promotion via
    POST /api/internal/promote-standby.
    """
    global _autonomous_background_started
    if _autonomous_background_started:
        return False
    _autonomous_background_started = True
    target_app.state.autonomous_background_started = True
    try:
        await prune_stale_agent_state()
        # →2985: the stale-agent recovery sweep used to run at routers.agents
        # import time, blocking cold start on git subprocesses. It now runs in
        # a worker thread scheduled here.
        await agents.schedule_startup_recovery()
        await fix_audit_watermark()
        await schedule_upgrade_check()
        await schedule_label_backfill()
        await schedule_settings_sync_pull()
        await schedule_overdue_task_check()
        # →1806: prewarm_cli now forks off-thread via subprocess.run + asyncio.to_thread
        # so the event loop stays responsive during startup. Both prewarmed.
        await prewarm_claude_cli()
        await prewarm_gemini_cli()
        await pregenerate_briefing()
        await prewarm_savings()
        await schedule_session_task_reaper()
        await schedule_ghost_spawn_reaper()
        await schedule_liveness_supervisor()
        await backfill_chat_ack_bots()
        await backfill_stuck_in_progress_tasks()
        await sweep_stale_backend_sessions()
        await schedule_agent_reconciliation()
        await schedule_agents_snapshotter()
        await agents.schedule_spawn_lock_sweep()
        await agents.schedule_build_queue_startup_drain()
        await schedule_worktree_reaper()
        await schedule_recurring_task_spawner()
        await schedule_test_artifact_sweep()
        await schedule_test_artifact_spec_sweep()
        await schedule_merge_debt_watcher()
        await schedule_spec_commit_scanner()
        await agent_reviews_router.start_review_gate_background()
        from services.provider_detection import warm_provider_cache
        _keep(asyncio.create_task(warm_provider_cache()))
        # Data-only seed loader (spec S009 Track 0.3): apply any starter
        # content a downstream distribution dropped into ~/.myos/seeds/.
        # Runs off the event loop and is fail-open, so a bad seed can only
        # be logged and skipped, never break startup.
        from services.seed_loader import apply_seeds
        _keep(asyncio.create_task(asyncio.to_thread(apply_seeds)))
        from services.ostk import start_clock_refresher
        _keep(await start_clock_refresher())
        from services.reminders import start_reminder_scheduler
        _keep(await start_reminder_scheduler())
        from services.briefing import start_briefing_scheduler
        _keep(await start_briefing_scheduler())
        await _start_optional_enterprise_schedulers(_keep)
    except Exception:
        _autonomous_background_started = False
        target_app.state.autonomous_background_started = False
        raise
    return True


@asynccontextmanager
async def lifespan(app: FastAPI):
    # →2042: route all logging through a background queue FIRST, before any
    # other startup work logs anything. Without this, a logger.warning() on the
    # event loop (e.g. SlowCallMiddleware's per-slow-request warning) writes to
    # stderr — a pipe under dev-backend.sh — and a full pipe buffer blocks the
    # write while holding the global logging lock, freezing the whole loop.
    from services.nonblocking_logging import install_nonblocking_logging
    install_nonblocking_logging()
    install_ticket_log_redaction()
    # Before anything calls out: a dead IPv6 route must not stall startup
    # sweeps or the first chat.
    from services import network_route
    network_route.install()
    _keep(asyncio.create_task(network_route.watch()))
    await install_signal_shutdown_hook()
    # →3190: token files saved by older versions were readable by every
    # local account. Make them owner-only once per start.
    from services.secret_files import tighten_secret_file_modes
    await asyncio.to_thread(tighten_secret_file_modes)
    power_controller = None
    if not _running_under_pytest():
        try:
            from services.engine_ownership import write_engine_owner_record
            await asyncio.to_thread(write_engine_owner_record)
        except Exception:
            pass
    standby = is_standby_mode()
    app.state.standby = standby
    if standby:
        import logging as _logging
        _logging.getLogger("youros.startup").info(
            "Standby mode active (YOUROS_STANDBY=1): skipped autonomous startup sweeps and background loops until promoted."
        )
    else:
        await _start_autonomous_background_work(app)
        if not _running_under_pytest():
            try:
                from services.mac_power_assertion import start_mac_power_assertion_monitor
                power_controller = start_mac_power_assertion_monitor()
            except Exception:
                power_controller = None
            try:
                from services.keep_awake import sync_keep_awake
                from services.settings_store import settings_store as _settings_store
                if bool(_settings_store.get("keep_awake_on_ac", False)):
                    sync_keep_awake(True)
            except Exception:
                pass
        await _start_remote_listener(app)
    yield
    try:
        from services.keep_awake import stop_keep_awake
        stop_keep_awake()
    except Exception:
        pass
    if power_controller is not None:
        try:
            await power_controller.stop()
        except Exception:
            pass
    await _stop_remote_listener()
    await notify_chat_clients_on_shutdown()
    try:
        from services import claude_code_provider
        claude_code_provider.evict_all_warm_procs()
        from services import antigravity_provider, chatgpt_sign_in, codex_provider
        chatgpt_sign_in.cancel()
        await antigravity_provider.close_all()
        await codex_provider.close_all()
    except Exception:
        pass
    # →1569: cancel background tasks started via _keep() so async tests using
    # AsyncClient(ASGITransport(app=app)) do not leak tasks across event loops.
    for t in list(_STARTUP_TASKS):
        if not t.done():
            t.cancel()
    if _STARTUP_TASKS:
        await asyncio.gather(*_STARTUP_TASKS, return_exceptions=True)
    _reset_lifespan_runtime_state(app)
    # →2042: drain and stop the logging queue listener last, so shutdown logs
    # still flush.
    from services.nonblocking_logging import shutdown_nonblocking_logging
    shutdown_nonblocking_logging()


app = FastAPI(title="yourOS API", lifespan=lifespan)


def _keep(task):
    if task is not None:
        _STARTUP_TASKS.add(task)
        task.add_done_callback(_STARTUP_TASKS.discard)
    return task


_STANDBY_BLOCKED_SPAWN_PATTERNS = (
    _re.compile(r"^/api/agents/spawn/?$"),
    _re.compile(r"^/api/agents/[^/]+/recover/?$"),
    _re.compile(r"^/api/specs/.+/build/?$"),
    _re.compile(r"^/api/workflows/[^/]+/run/?$"),
    _re.compile(r"^/api/webhooks/ingest/[^/]+/?$"),
    _re.compile(r"^/api/webhooks/[^/]+/test/?$"),
)

_STANDBY_SPAWN_BLOCKED_BODY = (
    b'{"detail":"Backend is reloading; new agent spawns are briefly paused. Please retry in a moment."}'
)


def _is_standby_blocked_spawn(method: str, path: str) -> bool:
    if method.upper() != "POST":
        return False
    return any(pattern.match(path) for pattern in _STANDBY_BLOCKED_SPAWN_PATTERNS)


class _StandbySpawnBlockMiddleware:
    """Block new child-process spawns with 503 while running in warm-standby mode."""

    def __init__(self, inner_app):
        self.app = inner_app

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") == "http"
            and is_standby_mode()
            and _is_standby_blocked_spawn(scope.get("method", ""), scope.get("path", ""))
        ):
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(_STANDBY_SPAWN_BLOCKED_BODY)).encode("ascii")),
                        (b"x-youros-restarting", b"1"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": _STANDBY_SPAWN_BLOCKED_BODY})
            return
        await self.app(scope, receive, send)


# Restrict CORS to localhost origins so malicious webpages cannot make
# credentialed requests to the local API while the backend is running.
# In production/enterprise deployments set CORS_ALLOWED_ORIGINS to a
# comma-separated list of additional allowed origins.
from config import build_local_allowed_origins as _build_local_allowed_origins

# Includes the port this backend listens on (PORT / YOUROS_PORT) so the web
# app it serves itself is never refused as a foreign origin.
_CORS_ORIGINS = _build_local_allowed_origins()

_REMOTE_CORS_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_REMOTE_CORS_HEADERS = [
    "Authorization",
    "Content-Type",
    "X-YourOS-CSRF",
    "X-YourOS-Confirm",
]
_REMOTE_CORS_EXPOSE_HEADERS = [
    "X-YourOS-Restarting",
    "Retry-After",
    "X-YourOS-Remote-Auth-Error",
    "Content-Disposition",
]


class _ListenerAwareCORSMiddleware:
    """Apply standard local CORS on :8000 and allow capacitor://localhost ONLY on :8010."""

    def __init__(self, inner_app, *, local_origins: list[str]) -> None:
        self.local_cors = CORSMiddleware(
            inner_app,
            allow_origins=local_origins,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-YourOS-Restarting"],
        )
        self.remote_native_cors = CORSMiddleware(
            inner_app,
            allow_origins=[REMOTE_NATIVE_ORIGIN],
            allow_methods=_REMOTE_CORS_METHODS,
            allow_headers=_REMOTE_CORS_HEADERS,
            allow_credentials=False,
            expose_headers=_REMOTE_CORS_EXPOSE_HEADERS,
        )

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("youros_listener") == "remote":
            origin = (_origin_header(scope, b"origin") or "").strip().lower()
            if origin == REMOTE_NATIVE_ORIGIN:
                await self.remote_native_cors(scope, receive, send)
                return
        await self.local_cors(scope, receive, send)


class _ListenerAwareOriginGuardMiddleware(OriginGuardMiddleware):
    """Allow https://<tailscale_host> and capacitor://localhost Origin ONLY on the remote listener."""

    def _remote_allowed_origins(self) -> set[str]:
        origins: set[str] = {REMOTE_NATIVE_ORIGIN}
        try:
            cfg = remote_access_service.get_config()
            raw = str(cfg.get("tailscale_host") or "").strip()
            if raw:
                parsed = parse_host_header(raw)
                if parsed is not None:
                    host, port = parsed
                    host_fmt = f"[{host}]" if ":" in host else host
                    candidate = (
                        f"https://{host_fmt}:{port}" if port is not None else f"https://{host_fmt}"
                    )
                    norm = _normalize_remote_origin(candidate)
                    if norm:
                        origins.add(norm)
            remote_port = cfg.get("port")
            if isinstance(remote_port, int) and remote_port > 0:
                for scheme in ("http", "https"):
                    for loopback_host in ("127.0.0.1", "localhost"):
                        norm = _normalize_remote_origin(f"{scheme}://{loopback_host}:{remote_port}")
                        if norm:
                            origins.add(norm)
        except Exception:
            pass
        return origins

    def is_allowed_scope(self, scope) -> bool:
        origin = _origin_header(scope, b"origin")
        path = scope.get("path", "")
        if self.is_allowed(origin, path):
            return True
        if scope.get("youros_listener") == "remote" and origin is not None:
            norm = _normalize_remote_origin(origin, allow_capacitor=True)
            if norm and norm in self._remote_allowed_origins():
                return True
        return False

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if self.is_allowed_scope(scope):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(_StandbySpawnBlockMiddleware)
# Remote paired-device auth, route allowlist, CSRF, and Origin enforcement.
# No-op on local :8000; activates ONLY when scope["youros_listener"] == "remote".
app.add_middleware(RemoteDeviceAuthMiddleware)
# →3190: CORS does not cover websockets or body-less "simple" POSTs, so
# refuse any HTTP request or websocket handshake that carries an Origin
# header not on this same list. No Origin (curl, agents) passes through.
# Remote :8010 additionally permits https://<configured tailscale_host> and capacitor://localhost.
app.add_middleware(_ListenerAwareOriginGuardMiddleware, allowed_origins=_CORS_ORIGINS)
# Defense-in-depth against DNS rebinding and unexpected proxy passthrough:
# reject HTTP requests and websocket handshakes with unrecognized Host headers.
app.add_middleware(HostGuardMiddleware, allowed_origins=_CORS_ORIGINS)
app.add_middleware(_ListenerAwareCORSMiddleware, local_origins=_CORS_ORIGINS)
app.add_middleware(TraceMiddleware)
app.add_middleware(SlowCallMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
# Defense-in-depth: reject non-loopback clients unless the operator opts
# in with ALLOW_NON_LOOPBACK=1. See .ostk/plans/security-privacy-review.md
# item G5. Registered AFTER SecurityHeadersMiddleware so the 401 response
# still carries the baseline security headers.
app.add_middleware(LoopbackGuardMiddleware)


def _is_strict_loopback_ip(value: str) -> bool:
    cleaned = value.strip()
    if not cleaned:
        return False
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        return bool(mapped.is_loopback)
    return bool(addr.is_loopback)


def _is_strict_internal_loopback(host: str | None, forwarded_for: str | None = None) -> bool:
    """Return True only when client peer (and every X-Forwarded-For hop) is loopback."""
    if forwarded_for is not None:
        for hop in forwarded_for.split(","):
            cleaned_hop = hop.strip()
            if not cleaned_hop or not _is_strict_loopback_ip(cleaned_hop):
                return False
    if host is None:
        return bool(_running_under_pytest())
    cleaned = host.strip()
    if not cleaned:
        return bool(_running_under_pytest())
    if _is_strict_loopback_ip(cleaned):
        return True
    if cleaned == "testclient" and _running_under_pytest():
        return True
    return False


def _require_strict_internal_loopback(request: Request) -> None:
    """Enforce loopback-only access on internal control routes even under ALLOW_NON_LOOPBACK=1."""
    if request.scope.get("youros_listener") == "remote" or is_remote_request():
        raise HTTPException(status_code=403, detail="Loopback access only")
    host = request.client.host if request.client is not None else None
    forwarded_for = request.headers.get("x-forwarded-for")
    if not _is_strict_internal_loopback(host, forwarded_for):
        raise HTTPException(status_code=403, detail="Loopback access only")

app.include_router(tasks.router, prefix="/api")
app.include_router(events_router.router)
app.include_router(task_audit.router, prefix="/api")
app.include_router(dashboard.router, prefix="/api")
app.include_router(since_you_last_looked.router, prefix="/api")
app.include_router(adhd_router.router, prefix="/api")
app.include_router(settings.router, prefix="/api")
app.include_router(providers.router, prefix="/api")
app.include_router(gemini_router.router, prefix="/api")
app.include_router(gemini_capture_router.router, prefix="/api")
app.include_router(rules_router.router, prefix="/api")
app.include_router(intel_router.router, prefix="/api")
app.include_router(agents.router, prefix="/api")
app.include_router(agent_reviews_router.router, prefix="/api")
app.include_router(webhooks_router.router, prefix="/api")
app.include_router(secret_proxy_router.router, prefix="/api")
app.include_router(chat.router)
app.include_router(tool_approvals_router.router, prefix="/api")
app.include_router(status.router, prefix="/api")
app.include_router(projects.router, prefix="/api")
app.include_router(transcripts.router, prefix="/api")
app.include_router(costs.router, prefix="/api")
app.include_router(usage_router.router, prefix="/api")
app.include_router(auth.router)
app.include_router(onboarding.router, prefix="/api")
app.include_router(onboarding_pack.router, prefix="/api")
app.include_router(search.router, prefix="/api")
app.include_router(threads.router, prefix="/api")
app.include_router(secrets.router, prefix="/api")
app.include_router(chat_models_router.router, prefix="/api")
app.include_router(chat_preview_router.router, prefix="/api")
app.include_router(activity.router, prefix="/api")
app.include_router(trace.router, prefix="/api")
app.include_router(specs.router, prefix="/api")
app.include_router(spec_critique_router.router, prefix="/api")
app.include_router(specs._compat, prefix="/api")
app.include_router(spec_drive.router, prefix="/api")
app.include_router(guesswho.router, prefix="/api")
app.include_router(files.router, prefix="/api")
app.include_router(tack_router.router, prefix="/api")
app.include_router(agent_uploads_router.router, prefix="/api")
app.include_router(beautify.router, prefix="/api")
app.include_router(drive.router, prefix="/api")
app.include_router(notifications.router, prefix="/api")
app.include_router(upgrade.router, prefix="/api")
app.include_router(sync.router, prefix="/api")
app.include_router(calendar.router, prefix="/api")
app.include_router(gmail.router, prefix="/api")
app.include_router(gmail_reply.router, prefix="/api")
app.include_router(gmail_triage.router, prefix="/api")
app.include_router(meeting_prep.router, prefix="/api")
app.include_router(meeting_tasks_router.router, prefix="/api")
app.include_router(workspace.router, prefix="/api")
app.include_router(briefing.router, prefix="/api")
app.include_router(workflows.router, prefix="/api")
app.include_router(export.router, prefix="/api")
app.include_router(task_suggestions_router.router, prefix="/api")
app.include_router(recurring_tasks_router.router, prefix="/api")
app.include_router(agent_patterns.router, prefix="/api")
app.include_router(patterns_router.router, prefix="/api")
app.include_router(agentfiles.router, prefix="/api")
app.include_router(indexing.router, prefix="/api")
app.include_router(knowledge.router, prefix="/api")
app.include_router(predictions.router, prefix="/api")
app.include_router(growth.router, prefix="/api")
app.include_router(github.router, prefix="/api")
app.include_router(git_router.router, prefix="/api")
app.include_router(push.router, prefix="/api")
app.include_router(decisions.router, prefix="/api")
app.include_router(sessions.router, prefix="/api")
app.include_router(contacts_router.router, prefix="/api")
app.include_router(skills_router.router, prefix="/api")
app.include_router(time_router.router, prefix="/api")
app.include_router(primitives_router.router, prefix="/api")
app.include_router(parked_tasks_router.router)
app.include_router(turn_audit_router.router, prefix="/api")
app.include_router(prototypes.router, prefix="/api")
app.include_router(models_router.router, prefix="/api")
app.include_router(agent_undo.router, prefix="/api")
app.include_router(mcp_catalog.router, prefix="/api")
app.include_router(my_setup.router, prefix="/api")
app.include_router(inbox_router.router, prefix="/api")
app.include_router(memory_router.router)
app.include_router(user_memory_router.router)
app.include_router(ostk_router.router, prefix="/api")
app.include_router(internal_router.router, prefix="/api")
app.include_router(narrative_router.router, prefix="/api")
app.include_router(coordination_router.router, prefix="/api")
app.include_router(reminders_router.router, prefix="/api")
app.include_router(cross_search_router.router, prefix="/api")
app.include_router(theme_rollup.router, prefix="/api")
app.include_router(dogfood_telemetry_router.router, prefix="/api")
app.include_router(engine_router.router, prefix="/api")
app.include_router(menubar_router.router, prefix="/api")
app.include_router(ai_import_router.router, prefix="/api")
app.include_router(focus_router.router, prefix="/api")
app.include_router(capture_router.router, prefix="/api")
app.include_router(nudges_router.router, prefix="/api")
app.include_router(remote_access_router.router, prefix="/api")

_ENTERPRISE_ROUTERS_MOUNTED: set[int] = set()


def require_work_enabled() -> None:
    """Allow solo Work mode or authorized Team mode; return 404 otherwise."""
    if not (is_enterprise_enabled() or is_team_mode_enabled()):
        raise HTTPException(status_code=404, detail="Not Found")


def require_team_mode_enabled() -> None:
    """Allow authorized Team mode only; return 404 in Personal and solo Work mode."""
    if not is_team_mode_enabled():
        raise HTTPException(status_code=404, detail="Not Found")


def ensure_enterprise_routers(target_app: FastAPI) -> list:
    """Mount Work and Team optional routers once before any root SPA mount."""
    app_id = id(target_app)
    if app_id in _ENTERPRISE_ROUTERS_MOUNTED:
        return []
    from routers import (
        atlassian,
        enterprise,
        org_settings,
        portfolio,
        shares,
        slack,
        team as team_router,
        team_catalog,
        team_dashboard,
        team_home,
    )

    frontend_mounts = [
        r for r in target_app.router.routes if getattr(r, "name", None) == "frontend"
    ]
    for m in frontend_mounts:
        target_app.router.routes.remove(m)

    before = set(id(r) for r in target_app.router.routes)
    work_deps = [Depends(require_work_enabled)]
    for work_router in (
        portfolio.router,
        slack.router,
        atlassian.router,
        enterprise.lists_router,
    ):
        target_app.include_router(
            work_router, prefix="/api", dependencies=work_deps
        )

    team_deps = [Depends(require_team_mode_enabled)]
    for team_r in (
        enterprise.router,
        shares.router,
        org_settings.router,
        team_dashboard.router,
        team_catalog.router,
        team_home.router,
        team_router.router,
    ):
        target_app.include_router(
            team_r, prefix="/api", dependencies=team_deps
        )

    added = [r for r in target_app.router.routes if id(r) not in before]

    target_app.router.routes.extend(frontend_mounts)
    _ENTERPRISE_ROUTERS_MOUNTED.add(app_id)
    return added


ensure_enterprise_routers(app)


async def prune_stale_agent_state():
    """Drop terminal agent rows older than 30 days from agent_state.json.

    Runs once at startup in a thread so the cold-cache enrich pass that
    follows iterates a small dict instead of 500+ stale rows. Also
    removes pruned keys from the in-memory agent_metadata dict so the
    first /api/agents call never touches the stale rows.
    """
    import asyncio

    def _run_sync():
        from routers.agents import agent_metadata, AGENT_STATE_PATH
        from services.agent_state_prune import run_startup_prune, prune_agent_state

        # Compute pruned set first to know which keys to drop in-memory.
        pruned_dict, removed = prune_agent_state(agent_metadata)
        if removed == 0:
            return

        # Backup + persist the smaller file.
        run_startup_prune(AGENT_STATE_PATH, agent_metadata)

        # Drop pruned keys from the live in-memory dict so enrich never
        # iterates them (agent_metadata is a module-level mutable dict).
        for k in set(agent_metadata) - set(pruned_dict):
            agent_metadata.pop(k, None)

    try:
        await asyncio.to_thread(_run_sync)
    except Exception:
        pass


async def fix_audit_watermark():
    """Auto-fix audit.jsonl watermark if it drifted from the actual file size."""
    import os
    import config
    ostk_dir = Path(config.OSTK_DIR)
    audit_file = ostk_dir / "audit.jsonl"
    size_file = ostk_dir / "audit.size"
    if audit_file.exists() and size_file.exists():
        actual = os.path.getsize(audit_file)
        try:
            expected = int(size_file.read_text(encoding="utf-8").strip())
        except (ValueError, OSError):
            expected = actual
        if actual != expected:
            size_file.write_text(str(actual), encoding="utf-8")


async def schedule_upgrade_check():
    """After a short delay, check for available updates and fire a notification.

    We wait 10 seconds so the server is fully up before doing network I/O.
    Only creates a notification if one with type 'upgrade' is not already unread.
    """
    import asyncio

    async def _check():
        await asyncio.sleep(10)
        try:
            from services.upgrade_check import check_all
            from services.notifications import notifications_service

            # Skip if an unread upgrade notification already exists
            if notifications_service.has_unread_of_type("upgrade"):
                return

            result = await check_all()
            myos = result.get("youros") or result.get("myos") or {}
            ostk = result.get("ostk") or {}

            behind_parts = []
            if myos.get("behind"):
                count = myos.get("commits_behind", 0)
                word = "commit" if count == 1 else "commits"
                behind_parts.append(f"yourOS has {count} new {word}.")
            if ostk.get("behind"):
                latest_v = ostk.get("latest", "")
                current_v = ostk.get("current", "")
                behind_parts.append(
                    f"ostk {latest_v} is out (you have {current_v})."
                )

            if behind_parts:
                body = " ".join(behind_parts)
                notifications_service.add(
                    type="upgrade",
                    title="Update available",
                    body=body,
                    action_label="Update now",
                    action_url="/settings",
                )
        except Exception:
            pass

    import asyncio
    _keep(asyncio.create_task(_check()))


async def schedule_label_backfill():
    """After a short delay, run auto-labeling on any open tasks that have no labels.

    We wait 5 seconds so the server is fully up and the ostk process is ready.
    This ensures fresh installs and upgrades never accumulate unlabeled tasks.
    """
    import asyncio

    async def _backfill():
        await asyncio.sleep(5)
        try:
            from services.ostk import ostk, OstkError
            from services.task_labels_store import task_labels_store
            from services.task_labeling import apply_auto_labels

            tasks = await ostk.list_tasks(status="open")
            all_assignments = task_labels_store.get_all_assignments()
            unlabeled = [t for t in tasks if not all_assignments.get(t.get("id", ""))]
            for task in unlabeled:
                task_id = task.get("id", "")
                title = task.get("title", "")
                if not task_id or not title:
                    continue
                try:
                    await asyncio.wait_for(
                        apply_auto_labels(task_id, title, ""),
                        timeout=10.0,
                    )
                except Exception:
                    pass
        except Exception:
            pass

    _keep(asyncio.create_task(_backfill()))


async def schedule_settings_sync_pull():
    """After a short delay, if sync is configured, pull from the remote.

    This means opening yourOS on a new machine automatically pulls in the
    settings from the user's other device. We wait 15 seconds so the
    server is fully up before doing any git network I/O.
    """
    import asyncio

    async def _pull():
        await asyncio.sleep(15)
        try:
            from services import settings_sync
            from services.notifications import notifications_service

            if not settings_sync.is_configured():
                return

            result = await asyncio.to_thread(settings_sync.pull)
            synced_files = result.get("files") or []
            if "settings.json" in synced_files:
                from services import chat_providers
                from services.settings_store import settings_store as _ss

                _ss.load()
                chat_providers._clear_api_key_cache()
                if is_enterprise_enabled():
                    await ensure_work_schedulers_started(app)
            if synced_files:
                notifications_service.add(
                    type="sync",
                    title="Settings synced",
                    body="Settings synced from your other device.",
                    action_label="View Settings",
                    action_url="/settings",
                )
        except Exception:
            pass

    _keep(asyncio.create_task(_pull()))


async def schedule_overdue_task_check():
    """After a short delay, check for overdue tasks and fire a notification.

    A task is overdue when it has a due date in the past and is still open.
    Only fires once per day by checking for an existing unread overdue notification.
    """
    import asyncio

    async def _check():
        await asyncio.sleep(20)
        try:
            from datetime import date
            from services.ostk import ostk as _ostk
            from services.notifications import notifications_service

            if notifications_service.has_unread_of_type("task_overdue"):
                return

            tasks = await _ostk.list_tasks(status="open")
            today = date.today().isoformat()
            overdue = [
                t for t in tasks
                if t.get("due") and t["due"] < today
            ]
            if overdue:
                count = len(overdue)
                word = "task" if count == 1 else "tasks"
                notifications_service.add(
                    type="task_overdue",
                    title=f"{count} overdue {word}",
                    body=f"You have {count} {word} past their due date.",
                    action_label="View tasks",
                    action_url="/tasks",
                    metadata={"count": count},
                )
        except Exception:
            pass

    _keep(asyncio.create_task(_check()))


async def prewarm_claude_cli():
    """Pre-warm the local ``claude`` program so the first chat is fast.

    The first ``claude -p`` invocation after a cold boot takes 7 to 9
    seconds before the first token arrives because the Node.js runtime
    and CLI plugin loader have not been mapped into memory yet. Running a
    tiny prompt here at backend startup pays that cost in the background
    so the user never sees it. Measured benefit: first real chat drops
    from 7 to 9 seconds down to 3 to 5 seconds for the same prompt.
    """
    import asyncio
    from services import claude_code_provider

    async def _warm():
        await asyncio.sleep(2)  # let higher-priority startup tasks run first
        try:
            await claude_code_provider.prewarm_cli()
        except Exception:
            pass

    _keep(asyncio.create_task(_warm()))


async def prewarm_gemini_cli():
    """Pre-warm the local ``gemini`` program so the first chat is fast.

    Same rationale as prewarm_claude_cli.
    """
    import asyncio
    from services import gemini_cli_provider

    async def _warm():
        await asyncio.sleep(2.5)  # slight offset from claude warmup
        try:
            # Re-implementing a simple ping here or calling a provider method
            # if we added one (similar to claude_code_provider.prewarm_cli).
            # For now, we'll just check availability which warms the cache.
            await gemini_cli_provider.is_gemini_cli_available()
        except Exception:
            pass

    _keep(asyncio.create_task(_warm()))


async def pregenerate_briefing():
    """Pre-generate today's briefing in the background on startup.

    This way the briefing is cached and ready before anyone opens the
    dashboard, avoiding the 5-10 second wait on first load.
    """
    import asyncio
    from services.briefing import get_cached_briefing, generate_briefing

    async def _gen():
        await asyncio.sleep(3)  # let other startup tasks finish first
        if get_cached_briefing():
            return  # already cached for today
        try:
            await generate_briefing()
        except Exception:
            pass

    _keep(asyncio.create_task(_gen()))


async def prewarm_savings():
    """Pre-warm the ostk savings cache on startup.

    The savings endpoint shells out to ostk os metrics which takes 2-5
    seconds on the first call. Warming it here (both the token_metrics
    layer cache and the router-level _savings_cache) means the Cost
    Tracking page loads instantly on first visit and after restarts.
    """
    import asyncio
    from services import token_metrics

    async def _warm():
        await asyncio.sleep(2)
        try:
            loop = asyncio.get_event_loop()
            # Both calls shell out or do heavy I/O — run in a thread so the
            # event loop stays responsive to incoming requests while warming.
            await loop.run_in_executor(None, token_metrics.get_ostk_savings)
            from routers.costs import _compute_savings_for_period, _savings_cache
            import time as _time
            result = await loop.run_in_executor(None, _compute_savings_for_period, None)
            _savings_cache["all"] = (result, _time.monotonic() + 300.0)
        except Exception:
            pass

    _keep(asyncio.create_task(_warm()))


async def schedule_session_task_reaper():
    """Close auto-filed session tasks whose Claude Code session has ended.

    A Claude Code session can exit without firing its SessionEnd hook
    (force quit, crash, reboot). Without a backstop those auto-filed
    rows pile up on the Tasks page forever. This sweep checks every
    open session-task row and closes it when the linked transcript is
    stale and no live process claims the same session_id.
    """
    import asyncio

    from services.session_task_reaper import run_forever

    _keep(asyncio.create_task(run_forever()))


async def schedule_ghost_spawn_reaper():
    """Delete ghost agent-registry entries left by silent-completion failures (→922).

    A ghost is a row with status "running" or "completed_timeout" whose
    subprocess produced no transcript output and stopped sending heartbeats.
    The reaper runs once at boot (to clear leftovers from prior sessions)
    then every 60 seconds so manual cleanup is never needed again.
    """
    import asyncio

    from services.ghost_reaper import run_forever

    _keep(asyncio.create_task(run_forever()))


async def schedule_liveness_supervisor():
    """Mark stuck running agents as failed before the ghost_reaper deletes them.

    Targets agents whose subprocess PID is dead, heartbeat is stale for 3+ min,
    and transcript is essentially empty. Marks them status=failed with a
    human-readable last_error so the Agents page shows a useful failure message.
    Runs every 30 seconds.
    """
    import asyncio

    from lib.agent_reaper import run_forever

    _keep(asyncio.create_task(run_forever()))


async def schedule_worktree_reaper():
    """Start the worktree + agent-row reaper loop (runs every 15 min, R5).

    Skip scheduling when MYOS_REAPER_ENABLED=0 (e.g. CI envs without a
    real git worktree layout).
    """
    import asyncio
    import os

    if os.environ.get("MYOS_REAPER_ENABLED") == "0":
        return

    from services.worktree_reaper import run_forever
    _keep(asyncio.create_task(run_forever()))


async def backfill_chat_ack_bots():
    """Start an ack bot for every running subagent after a restart.

    A backend restart wipes the in-memory ack bot registry but
    ``agent_metadata`` rehydrates from disk. Without this backfill
    every subagent that was mid-flight when the server bounced would
    lose its ack bot and the user's inline chat would fall back to
    "picked up on next mailbox check" wording for the rest of the
    run. The small asyncio.sleep mirrors the other startup hooks and
    gives the router imports time to settle before we iterate.
    """
    import asyncio

    async def _run():
        await asyncio.sleep(1)
        try:
            from services import chat_ack_bot
            chat_ack_bot.start_for_running_agents()
        except Exception:
            pass

    _keep(asyncio.create_task(_run()))


async def backfill_stuck_in_progress_tasks():
    """Reset tasks stuck at in_progress with no live agent back to open.

    in_progress is now a read-only overlay derived from live agent state.
    Any tasks that have in_progress written directly in the DB (from before
    this rule, or from an agent that died without cleanup) are stuck and
    should be moved back to open so they appear in the queue again.

    Scans both issues.jsonl and issues.jsonl.1. Tasks stuck in the rotated
    file (issues.jsonl.1) are fixed by appending an open override entry to
    issues.jsonl so the CLI's last-occurrence-wins read returns them as open.
    """
    import asyncio

    async def _run():
        await asyncio.sleep(2)
        try:
            from routers.agents import get_running_task_ids
            from services import ostk as _ostk_svc
            from pathlib import Path
            import json

            svc = _ostk_svc.OstkService()
            needles_dir = Path(svc.cwd) / ".ostk" / "needles"
            issues_path = needles_dir / "issues.jsonl"
            if not issues_path.exists():
                return

            live_ids = get_running_task_ids()

            # Single-pass last-occurrence-wins parse of issues.jsonl so a task
            # later marked closed or open is never reopened from an earlier row.
            last_by_id: dict[str, dict] = {}
            for raw_line in issues_path.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    entry = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                nid = str(entry.get("id", "")).strip()
                if nid:
                    last_by_id[nid] = entry

            ids_in_active = set(last_by_id.keys())

            # Reset stuck tasks in the active file via update_task_status.
            for nid, task in last_by_id.items():
                if task.get("status") == "in_progress" and nid not in live_ids:
                    try:
                        await svc.update_task_status(nid, "open")
                    except Exception:
                        pass

            # Also scan the rotated file for tasks not present in the active
            # file. A stuck in_progress entry there would be invisible to
            # update_task_status (which only edits issues.jsonl). Fix by
            # writing an open override to issues.jsonl so the CLI's
            # last-occurrence-wins read across both files resolves to open.
            rotated_path = needles_dir / "issues.jsonl.1"
            if not rotated_path.exists():
                return

            # last-occurrence-wins across the rotated file
            by_id: dict[str, dict] = {}
            for raw_line in rotated_path.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    entry = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                nid = str(entry.get("id", "")).strip()
                if nid:
                    by_id[nid] = entry

            for nid, entry in by_id.items():
                if (
                    entry.get("status") == "in_progress"
                    and nid not in live_ids
                    and nid not in ids_in_active
                ):
                    override = dict(entry)
                    override["status"] = "open"
                    override.pop("closed_at", None)
                    override.pop("closed_reason", None)
                    try:
                        with open(issues_path, "a", encoding="utf-8") as fh:
                            fh.write(json.dumps(override, ensure_ascii=False) + "\n")
                    except Exception:
                        pass
        except Exception:
            pass

    _keep(asyncio.create_task(_run()))


async def sweep_stale_backend_sessions():
    """Retire leftover backend session rows from previous uvicorn workers.

    Every hot reload spawns a new worker that opens a new ostk session
    folder. The old worker's folder is left behind with a recent
    events.jsonl mtime, so the sidebar keeps counting it as a live
    session. This sweep back-dates those older folders once at startup
    so only the current worker's session shows up.
    """
    try:
        from routers.sessions import cleanup_stale_backend_sessions
        cleanup_stale_backend_sessions()
    except Exception:
        pass


async def schedule_agent_reconciliation():
    """Reconcile agent state every 5 minutes.

    Scans all running agent_metadata entries. For each, checks if a live
    process exists or if a recent heartbeat was received. If neither is
    true, marks the agent as stopped. This catches agents that died
    without calling /complete (crashed, OOM, force-quit terminal).
    """
    import asyncio

    from routers.agents import _reconcile_loop

    _keep(asyncio.create_task(_reconcile_loop()))


async def schedule_agents_snapshotter():
    """Start the background task that caches GET /api/agents every 500 ms (→1219)."""
    import asyncio
    from routers import agents as _agents_router
    _keep(asyncio.create_task(_agents_router._agents_snapshot_loop()))


async def schedule_merge_debt_watcher():
    """Start the background task that refreshes merge_debt_count every 60 s (→1555)."""
    import asyncio
    from routers import agents as _agents_router
    _keep(asyncio.create_task(_agents_router._merge_debt_tick_loop()))


async def schedule_spec_commit_scanner():
    """Start the background task that passively detects spec work via git commits (→1427).

    Runs ``services.spec_commit_scanner.scan_all_repos`` every 60 s so
    blocking git subprocesses run off the event loop across all discovered
    and spec-linked canonical repositories. This is the fallback for
    environments where the post-commit hook is not installed.
    """
    import asyncio

    async def _loop() -> None:
        import logging as _logging
        _log = _logging.getLogger(__name__)
        # Give other startup tasks a moment to settle.
        await asyncio.sleep(5)
        from services.spec_commit_scanner import scan_all_repos
        while True:
            try:
                result = await scan_all_repos()
                if (
                    result.get("claims_recorded", 0) > 0
                    or result.get("receipts_recorded", 0) > 0
                    or result.get("specs_completed", 0) > 0
                ):
                    _log.info(
                        "spec_commit_scanner: %d claim(s), %d receipt(s), %d completed from %d commit(s) across %d repo(s)",
                        result.get("claims_recorded", 0),
                        result.get("receipts_recorded", 0),
                        result.get("specs_completed", 0),
                        result.get("commits_scanned", 0),
                        result.get("repos_scanned", 0),
                    )
            except Exception:
                _log.exception("spec_commit_scanner tick failed")
            await asyncio.sleep(60)

    _keep(asyncio.create_task(_loop()))


async def schedule_recurring_task_spawner():
    """Spawn any due recurring tasks on boot, then repeat every 30 minutes.

    A recurring task is a rule the user set up in Settings that should
    regenerate a task on a schedule (e.g. "weekly status update every
    Friday"). This loop checks those rules, creates fresh tasks for the
    ones that are due, and records when each rule fired so it does not
    double-fire in the same day.
    """
    import asyncio

    async def _loop():
        # Give the server a moment to settle before touching ostk.
        await asyncio.sleep(8)
        while True:
            try:
                from services.recurring_tasks import spawn_due_tasks
                await spawn_due_tasks()
            except Exception:
                pass
            # Check again in 30 minutes.
            await asyncio.sleep(30 * 60)

    _keep(asyncio.create_task(_loop()))


async def schedule_test_artifact_sweep():
    """Run a periodic sweep that deletes any leaked test-artifact tasks.

    Layer 3 of defense in depth. Layer 1 rejects bad titles at create
    time and Layer 2 hides them at display time. This sweep catches
    anything that slips past both layers within 5 minutes by calling
    the same /api/tasks/cleanup-test-artifacts endpoint that runs on
    demand. Set ``MYOS_NO_SWEEP=1`` to disable (used by tests).

    The first sweep is delayed 30 seconds so initial migrations and
    other startup tasks finish first. After that it runs every 300
    seconds. When it finds anything, it logs a WARNING with the
    titles so the source of the leak can be traced back to whichever
    code path bypassed the create-time rejection.
    """
    import asyncio
    import logging
    import os

    if os.environ.get("MYOS_NO_SWEEP") == "1":
        return

    logger = logging.getLogger(__name__)

    async def _loop():
        # Wait 30 seconds before first sweep so the rest of startup
        # can settle without contention on the audit log.
        await asyncio.sleep(30)
        while True:
            try:
                from services.ostk import ostk, write_audit_entry
                from routers.tasks import (
                    _reject_bad_title,
                    _is_test_label_name,
                )
                from services.labels_store import labels_store
                from services.task_labels_store import task_labels_store

                # Pre-compute leaked titles so the warning log can name
                # them, then call the existing cleanup endpoint via the
                # router function to avoid duplicating delete logic.
                leaked_titles: list[str] = []
                try:
                    open_tasks = await ostk.list_tasks(status="open")
                    all_labels = labels_store.list_labels()
                    bad_label_ids = {
                        label["id"] for label in all_labels
                        if _is_test_label_name(label.get("name", ""))
                    }
                    all_assignments = task_labels_store.get_all_assignments()
                    for t in open_tasks:
                        title = t.get("title") or ""
                        task_id = t.get("id") or ""
                        if not task_id:
                            continue
                        matched_by_title = (
                            _reject_bad_title(title) is not None
                        )
                        assigned = set(all_assignments.get(task_id, []))
                        matched_by_label = bool(assigned & bad_label_ids)
                        if matched_by_title or matched_by_label:
                            leaked_titles.append(title)
                except Exception:
                    leaked_titles = []

                from routers.tasks import cleanup_test_artifacts
                result = await cleanup_test_artifacts()
                deleted = int(result.get("deleted", 0)) if result else 0

                if deleted > 0:
                    logger.warning(
                        "test_artifact_sweep cleaned %d leaked tasks: %s",
                        deleted,
                        leaked_titles,
                    )
                    logger.warning(
                        "investigate why _reject_bad_title missed these."
                    )

                try:
                    write_audit_entry({
                        "event_type": "test_artifact_sweep",
                        "deleted": deleted,
                        "leaked_titles": leaked_titles,
                    })
                except Exception:
                    pass
            except Exception:
                pass
            # Sweep again in 5 minutes.
            await asyncio.sleep(300)

    _keep(asyncio.create_task(_loop()))


async def schedule_test_artifact_spec_sweep():
    """Run a periodic sweep that deletes any leaked test-artifact specs.

    Mirrors ``schedule_test_artifact_sweep`` for tasks. Drafts and specs
    created by smoke runs (``Demo Smoke Spec 87311``, ``v5 verify spec``,
    ``e2e-...``, ``morning-verify-...``) sometimes survive their own
    teardown when a backend reload drops the delete request mid-flight.
    Without this loop they pile up in ``docs/draft/`` forever. The sweep
    runs every 5 minutes after a 45 second startup delay. Set
    ``MYOS_NO_SWEEP=1`` to disable (used by tests).
    """
    import asyncio
    import logging
    import os

    if os.environ.get("MYOS_NO_SWEEP") == "1":
        return

    logger = logging.getLogger(__name__)

    async def _loop():
        # Stagger the first run after the task sweep so they do not
        # contend for the audit log on a cold start.
        await asyncio.sleep(45)
        while True:
            try:
                from routers.specs import cleanup_test_artifact_specs
                from services.ostk import write_audit_entry

                result = await cleanup_test_artifact_specs()
                deleted = int(result.get("deleted", 0)) if result else 0

                if deleted > 0:
                    logger.warning(
                        "test_artifact_spec_sweep cleaned %d leaked specs: %s",
                        deleted,
                        result.get("deleted_paths", []),
                    )

                try:
                    write_audit_entry({
                        "event_type": "test_artifact_spec_sweep",
                        "deleted": deleted,
                        "deleted_paths": result.get("deleted_paths", []),
                    })
                except Exception:
                    pass
            except Exception:
                pass
            # Sweep again in 5 minutes.
            await asyncio.sleep(300)

    _keep(asyncio.create_task(_loop()))


async def schedule_atlassian_sync():
    """Start the Atlassian background poller if the user has connected Atlassian.

    The poller checks is_connected() on every tick, so it is safe to start
    unconditionally -- it simply returns early each cycle until the user
    connects. Starting it always means the poller activates automatically
    when credentials are added without needing a restart.
    """
    global _atlassian_sync_task
    if _atlassian_sync_task is not None and not _atlassian_sync_task.done():
        return _atlassian_sync_task
    from services import atlassian_sync as _atlassian_sync

    _atlassian_sync_task = _keep(asyncio.create_task(_atlassian_sync.start_loop()))
    return _atlassian_sync_task


async def install_signal_shutdown_hook():
    """Install a SIGTERM/SIGINT handler that notifies chat WebSockets.

    Why a signal handler and not the FastAPI ``shutdown`` event:
    uvicorn's graceful shutdown sequence closes active WebSockets with
    a ``1012 service restart`` close frame BEFORE the lifespan
    shutdown event fires. By the time ``on_event("shutdown")`` runs,
    the sockets are already gone. Installing our own SIGTERM/SIGINT
    handler on the running asyncio loop lets us push a friendly
    ``{"type": "error", "data": "backend restarting"}`` frame first,
    while the sockets are still open. The default uvicorn shutdown
    then runs afterwards. Safe: if signal install fails (Windows,
    unusual event loop), we silently skip and fall back to the UI's
    dropped-connection banner, which matches pre-fix behavior.
    """
    import asyncio
    import signal

    async def _notify_and_continue():
        try:
            from routers.chat import notify_active_websockets_of_shutdown
            await notify_active_websockets_of_shutdown(
                "Backend is restarting, please retry in a moment."
            )
        except Exception:
            pass

    loop = asyncio.get_running_loop()

    # Strong-ref set so the notify task is not GC'd before it finishes.
    _shutdown_tasks: set = set()
    previous_handlers: dict[int, object] = {}

    async def _finish_shutdown(signum):
        try:
            await asyncio.wait_for(_notify_and_continue(), timeout=0.5)
        except Exception:
            pass
        prev = previous_handlers.get(signum)
        if callable(prev):
            try:
                prev(signum, None)
            except Exception:
                pass
        elif prev == signal.SIG_IGN:
            return
        else:
            try:
                signal.signal(signum, signal.SIG_DFL)
            except Exception:
                pass
            signal.raise_signal(signum)

    def _handler(signum):
        # Remove our asyncio signal handler and restore any prior Python
        # handler (such as uvicorn's Server.handle_exit) right away so a
        # second signal reaches uvicorn's force-exit path immediately.
        try:
            loop.remove_signal_handler(signum)
        except Exception:
            pass
        prev = previous_handlers.get(signum)
        if callable(prev):
            try:
                signal.signal(signum, prev)
            except Exception:
                pass
        t = asyncio.create_task(_finish_shutdown(signum))
        _shutdown_tasks.add(t)
        t.add_done_callback(_shutdown_tasks.discard)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous_handlers[sig] = signal.getsignal(sig)
            loop.add_signal_handler(sig, lambda s=sig: _handler(s))
        except (NotImplementedError, RuntimeError):
            # add_signal_handler is unavailable on Windows and some
            # embedded loops. Skip silently in those cases.
            pass


async def notify_chat_clients_on_shutdown():
    """Fallback notifier. Uvicorn closes WebSockets before this event
    fires, so this is a best-effort for the case where shutdown comes
    through a path that does not deliver SIGTERM (e.g. some test
    harnesses call the lifespan shutdown directly). The signal handler
    installed at startup is the primary mechanism.
    """
    try:
        from routers.chat import notify_active_websockets_of_shutdown
        await notify_active_websockets_of_shutdown(
            "Backend is restarting, please retry in a moment."
        )
    except Exception:
        pass


@app.get("/api/health")
async def health():
    data_dir = youros_home()
    return {
        "status": "ok",
        "service": "myos-api",
        "checks": {
            "data_dir": data_dir.exists(),
            "ostk": resolve_cli_binary("ostk") is not None,
        },
    }


@app.post("/api/internal/reload-state", include_in_schema=False)
async def reload_internal_state(request: Request):
    _require_strict_internal_loopback(request)
    count = agents.reload_agent_state_from_disk()
    return {"status": "ok", "agents_loaded": count}


@app.post("/api/internal/promote-standby", include_in_schema=False)
async def promote_standby(request: Request):
    _require_strict_internal_loopback(request)
    if not is_standby_mode():
        return {"status": "already_active", "standby": False}
    _clear_standby_mode(app)
    await _start_autonomous_background_work(app)
    await _start_remote_listener(app)
    return {"status": "promoted", "standby": False}


# Serve the built frontend in production mode. When the app/dist directory
# exists (created by npm run build), serve it as static files. This lets
# the whole app run from a single server process.
_dist = get_dist_dir()


@app.get("/admin", include_in_schema=False)
@app.get("/admin/{rest:path}", include_in_schema=False)
async def _admin_spa_gate(rest: str = ""):
    if not is_team_mode_enabled():
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Not Found")
    index_file = _dist / "index.html"
    if index_file.is_file():
        from fastapi.responses import FileResponse
        return FileResponse(str(index_file))
    from fastapi import HTTPException
    raise HTTPException(status_code=404, detail="Not Found")


if _dist.is_dir():
    app.mount("/", StaticFilesWSGuard(SPAStaticFiles(directory=str(_dist), html=True)), name="frontend")
