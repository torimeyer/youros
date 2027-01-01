"""Provider that routes chat through the local ``claude`` command.

Tori's chat panel used to call the Anthropic API with an API key, which
charged pay-as-you-go tokens on top of her Claude subscription. When the
local ``claude`` program is installed and signed in, we shell out to it
instead so the chat bills against her existing subscription quota rather
than extra dollars.

Design notes:

- Detection runs ``claude auth status`` once and caches the answer for
  sixty seconds so we do not shell out on every chat turn.
- Spawning ``claude`` strips the ``ANTHROPIC_API_KEY`` and friends from
  the child environment. If we leave those env vars in place the local
  program silently falls back to API key billing, which is the exact
  thing we are trying to stop.
- The streaming JSON format is ``--output-format stream-json --verbose``.
  Each line is one JSON event. We forward text deltas to the websocket
  as ``token`` events and send a ``done`` event at the end.
- The existing Anthropic API path stays in place as a fallback for when
  the local program is not installed or signed in.
"""

from __future__ import annotations

from services.platform_helpers import is_windows

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Optional

# Repo root: two parents up from api/services/claude_code_provider.py.
# Passed as cwd to every claude subprocess in git checkouts, or resolved via
# config.get_active_repo_path() when running from a signed .app bundle.
_REPO_ROOT: Path = Path(__file__).parent.parent.parent
_DEFAULT_REPO_ROOT: Path = _REPO_ROOT


def _effective_workspace_cwd() -> Path:
    """Return the workspace working directory for Claude CLI subprocesses."""
    from services.app_paths import is_bundled_app, is_inside_app_bundle

    if _REPO_ROOT != _DEFAULT_REPO_ROOT and not is_inside_app_bundle(_REPO_ROOT):
        return Path(_REPO_ROOT)
    if is_bundled_app() or is_inside_app_bundle(_REPO_ROOT):
        import config as _cfg

        return _cfg.get_active_repo_path()
    return Path(_REPO_ROOT)

from fastapi import WebSocket

from services.policy_enforcement import get_claude_cli_permission_flags
from services.settings_store import settings_store


_claude_log = logging.getLogger("myos.chat.claude_code")


# Env vars stripped from the subprocess env before running ``claude auth status``
# or spawning ``claude`` for chat.
#
# ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / CLAUDE_API_KEY: force API-key
# billing inside the child process; stripping them makes the subscription path win.
#
# ANTHROPIC_BASE_URL: when the backend runs inside Claude Code the parent sets
# this to a local ostk proxy (127.0.0.1:8080). The Claude CLI routes its
# startup through that URL; if the proxy is busy or slow the ``auth status``
# call can exceed the 3-second timeout and return a false negative.
#
# CLAUDECODE / CLAUDE_CODE_SESSION_ID / CLAUDE_CODE_ENTRYPOINT / AI_AGENT:
# these tell the Claude CLI it is running inside a Claude Code session, causing
# it to attempt IPC with the parent session. That IPC can hang when the parent
# is processing a long request, again pushing the subprocess past the timeout.
BLOCKED_AUTH_ENV_KEYS: frozenset[str] = frozenset({
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_API_KEY",
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_ENTRYPOINT",
    "AI_AGENT",
})


# Subscription tiers that map to the subscription quota rather than pay-
# as-you-go API billing. Team and enterprise are included for future use.
ALLOWED_SUBSCRIPTION_TYPES: frozenset[str] = frozenset({
    "pro",
    "max",
    "team",
    "enterprise",
})



# ---------- session persistence ----------
# Remembers which Claude Code session each chat tab is using.
# Once a tab has been used, subsequent turns resume the same session so
# the model has full conversation context without us flattening messages.
import uuid as _uuid_mod

_session_ids: dict[str, str] = {}
_known_sessions: set[str] = set()

# ---------------------------------------------------------------------------
# Warm process registry (Phase E, →2468)
#
# One long-lived `claude -p --input-format stream-json` process per active
# chat tab. Reusing it across turns eliminates MCP server restart cost
# (~405 ms), the TLS handshake (~200 ms), and re-sending the full ostk boot
# context (~3.8 s of API time on the first turn).
#
# Keyed by tab_id. Process starts on the first stream_chat() call for a tab
# and stays alive until:
#   - The 30-minute idle reap timer fires (_WARM_PROC_IDLE_REAP_SECONDS)
#   - evict_warm_proc(tab_id) is called (model change, disable_tools change)
#   - The process crashes (detected via .returncode on the next call)
# ---------------------------------------------------------------------------

_warm_procs: dict[str, Any] = {}
_warm_proc_locks: dict[str, asyncio.Lock] = {}
_warm_proc_reap_handles: dict[str, Any] = {}

# Worker configuration fingerprint per warm process (→2650). Records the
# --mcp-config JSON, disable_tools, model, and effort that each warm worker
# was built with. When any of those change, the next turn sees a different
# fingerprint and the stale worker is discarded and rebuilt, so no turn ever
# runs with stale permissions, model, or effort settings.
_warm_proc_fingerprints: dict[str, str] = {}

_WARM_PROC_IDLE_REAP_SECONDS: float = 1800.0


def _build_warm_proc_fingerprint(
    *,
    mcp_config: Optional[str],
    disable_tools: bool,
    model: str,
    effort: str,
    permission_flags: Optional[list[str]] = None,
) -> str:
    """Build a deterministic fingerprint covering every flag baked into a warm worker."""
    resolved_permission_flags = (
        list(permission_flags)
        if permission_flags is not None
        else get_claude_cli_permission_flags()
    )
    return json.dumps(
        {
            "mcp_config": mcp_config or "",
            "disable_tools": bool(disable_tools),
            "model": model,
            "effort": effort,
            "permission_flags": resolved_permission_flags,
        },
        sort_keys=True,
    )


async def _get_or_start_warm_proc(
    tab_id: str,
    warm_args: list[str],
    config_fingerprint: str = "",
    *,
    _lock_held: bool = False,
) -> Optional[Any]:
    """Return the live warm process for tab_id, starting one if needed.

    warm_args is the full argv for ``claude -p --input-format stream-json ...``
    without a prompt positional arg (each turn's message goes to stdin as JSON).

    config_fingerprint identifies the config baked into warm_args (approved MCP
    servers, disable_tools, model, effort). A live process whose stored
    fingerprint differs is killed and rebuilt so a stale warm worker never
    serves a turn with outdated permissions or model settings.

    When called from stream_chat, the caller already holds _warm_proc_locks[tab_id]
    across the entire turn and passes _lock_held=True to avoid re-acquiring the
    non-reentrant asyncio.Lock.

    Returns None only when create_subprocess_exec raises.
    """
    async def _inner() -> Optional[Any]:
        existing = _warm_procs.get(tab_id)
        if existing is not None and existing.returncode is None:
            if _warm_proc_fingerprints.get(tab_id, "") == config_fingerprint:
                return existing
            # The worker configuration changed since this worker started.
            # Discard it so the new flags/tools take effect on this turn.
            try:
                existing.kill()
            except (AttributeError, ProcessLookupError, OSError):
                pass
        # Dead, missing, or stale config: start fresh.
        _warm_procs.pop(tab_id, None)
        proc = await asyncio.create_subprocess_exec(
            *warm_args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_build_subprocess_env(),
            # Use home dir, NOT _REPO_ROOT. With cwd=_REPO_ROOT the CLI
            # auto-loads CLAUDE.md as authoritative project instructions and
            # runs the full boot protocol (ostk boot + file write + ostk
            # version + ToolSearch) before answering, adding ~19 s to the
            # first cold turn. The boot protocol instructions also appear in
            # the --append-system-prompt (via _project_claude_md_context)
            # but there they are framed by "already run, do not run again",
            # so the model skips re-execution. The CLAUDE.md *file* in cwd
            # overrides that note because Claude Code treats project files
            # as higher-priority than the system prompt. Home dir contains
            # no CLAUDE.md, so the model honours the system-prompt framing
            # and the boot overhead disappears.
            cwd=str(Path.home()),
            limit=32 * 1024 * 1024,
        )
        _warm_procs[tab_id] = proc
        _warm_proc_fingerprints[tab_id] = config_fingerprint
        return proc

    if _lock_held:
        return await _inner()

    if tab_id not in _warm_proc_locks:
        _warm_proc_locks[tab_id] = asyncio.Lock()

    async with _warm_proc_locks[tab_id]:
        return await _inner()


def _reap_warm_proc(tab_id: str) -> None:
    """Terminate and remove the warm process for tab_id (idle reaper callback)."""
    proc = _warm_procs.pop(tab_id, None)
    _warm_proc_reap_handles.pop(tab_id, None)
    _warm_proc_fingerprints.pop(tab_id, None)
    if proc is not None:
        try:
            if proc.returncode is None:
                proc.kill()
        except (AttributeError, ProcessLookupError, OSError):
            pass


def _reset_warm_proc_reap_timer(tab_id: str) -> None:
    """Reset the 30-minute idle reap timer for tab_id."""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        return
    old = _warm_proc_reap_handles.pop(tab_id, None)
    if old is not None:
        try:
            old.cancel()
        except Exception:
            pass
    handle = loop.call_later(_WARM_PROC_IDLE_REAP_SECONDS, _reap_warm_proc, tab_id)
    _warm_proc_reap_handles[tab_id] = handle


def evict_warm_proc(tab_id: str) -> None:
    """Evict the warm process for tab_id.

    Called by the settings router when the model changes and by any code
    that changes flags baked into the startup args (disable_tools, etc.).
    """
    proc = _warm_procs.pop(tab_id, None)
    handle = _warm_proc_reap_handles.pop(tab_id, None)
    _warm_proc_fingerprints.pop(tab_id, None)
    if handle is not None:
        try:
            handle.cancel()
        except Exception:
            pass
    if proc is not None:
        try:
            if proc.returncode is None:
                proc.kill()
        except (AttributeError, ProcessLookupError, OSError):
            pass


def forget_tab(tab_id: str) -> None:
    """Drop everything kept for a tab that will never be used again."""
    evict_warm_proc(tab_id)
    _warm_proc_locks.pop(tab_id, None)
    _known_sessions.discard(_session_ids.pop(tab_id, ""))
    _session_decisions_state.pop(tab_id, None)
    _session_repo_roots.pop(tab_id, None)


# Per-tab project decisions freshness tracking:
# tab_id -> (repo_root_str, last_fingerprint, last_active_keys)
_session_decisions_state: dict[str, tuple[str, str, set[str]]] = {}
# Recorded as soon as a tab session becomes resumable (even if the first reply
# is stopped before completing) so a subsequent project switch or decision update
# is never missed.
_session_repo_roots: dict[str, str] = {}


def _record_session_decisions_state(tab_id: str, repo_root_str: str, resolved: dict) -> None:
    active_keys = {e["normalized_key"] for e in (resolved.get("active") or [])}
    _session_decisions_state[tab_id] = (repo_root_str, str(resolved.get("fingerprint") or ""), active_keys)
    if repo_root_str:
        _session_repo_roots[tab_id] = repo_root_str


def _check_session_decisions_delta(
    tab_id: str,
    repo_root_str: str,
    resolved: dict,
) -> tuple[bool, str]:
    """Return ``(invalidate_reuse, delta_block)`` for a resumed Claude tab."""
    prev = _session_decisions_state.get(tab_id)
    if prev is None:
        prev_repo = _session_repo_roots.get(tab_id, "")
        if prev_repo and repo_root_str and prev_repo != repo_root_str:
            return True, ""
        # First reply never finished cleanly; sync active decisions if any exist.
        if resolved.get("active"):
            from services import decisions_store as _ds

            return False, _ds.build_decisions_delta_block(set(), resolved)
        return False, ""
    prev_repo, prev_fp, prev_keys = prev
    if prev_repo and repo_root_str and prev_repo != repo_root_str:
        return True, ""
    curr_fp = str(resolved.get("fingerprint") or "")
    if curr_fp == prev_fp:
        return False, ""
    from services import decisions_store as _ds

    return False, _ds.build_decisions_delta_block(prev_keys, resolved)


def evict_all_warm_procs() -> None:
    """Evict every warm chat process across all tabs.

    Called when the approved-servers list changes in Settings (→2650) so
    no warm worker keeps serving with an outdated tool set. The per-turn
    fingerprint check in _get_or_start_warm_proc covers changes that
    bypass the settings API (e.g. editing settings.json by hand).
    """
    for tab_id in list(_warm_procs.keys()):
        evict_warm_proc(tab_id)


# Per-tab response cache — keyed by tab_id, value is the last full response
# text produced by stream_chat for that tab.  Populated on every successful
# (or partial) stream so the frontend can retrieve the response via
# GET /api/chat/last-response?tab_id=<id> if its WebSocket was torn down
# mid-stream (e.g. uvicorn reload, browser navigation). Capped at 100 entries.
_last_response_cache: dict[str, str] = {}


def _session_id_for_tab(tab_id: str) -> str:
    """The session id this tab is using, so its next turn resumes it."""
    return _session_ids.setdefault(tab_id, str(_uuid_mod.uuid4()))


def _new_session_id_for_tab(tab_id: str) -> str:
    """Give the tab a session id Claude has never seen, and remember it.

    Claude refuses to start a chat under an id it already has on disk, and
    yourOS forgets which ids it used when it restarts. An id worked out from
    the tab name therefore failed on the first message after every restart.
    """
    _session_ids[tab_id] = str(_uuid_mod.uuid4())
    return _session_ids[tab_id]


# How long to trust a cached detection result.
# Bumped from 60s to 600s (10 min) so back to back agent spawns during a
# demo reuse the same warm result. ``claude auth status`` costs ~1.5 s per
# call on a cold shell, and the underlying state (signed in or not) only
# changes when the user runs ``claude login``/``logout`` by hand. A 10 min
# window keeps the freshness reasonable while cutting the per-spawn tax.
_DETECTION_CACHE_TTL_SECONDS: float = 600.0

# How long to wait on ``claude auth status`` before declaring it broken.
# 8 s gives room for thread-pool saturation (the coroutine queues behind other
# workers before asyncio.to_thread finally dispatches it) without making the
# Settings page feel unresponsive on a normal laptop.
_AUTH_STATUS_TIMEOUT_SECONDS: float = 8.0

# Cap on how long a single chat turn may run before we kill the subprocess.
# 1800 s (30 min) gives even very complex multi-tool sessions room to finish
# without triggering the "took too long" error. The CLI has no such ceiling;
# this value is a safety net for hung processes, not a workload limit.
_STREAM_TIMEOUT_SECONDS: float = 1800.0

# How often to send a WS keep-alive frame during silent subprocess phases
# (thinking, tool-use planning). The vite dev proxy and browsers treat a
# WebSocket as idle when no frames flow for ~60-120 s and close it, which
# surfaces in the UI as "Connection dropped before the response finished".
# 10 s matches the interval used by the direct Anthropic API path.
_WS_HEARTBEAT_INTERVAL_S: float = 10.0


# Module-level cache for detection results. Not perfect across processes
# but good enough: the detection command itself is cheap and the cache
# just prevents us from running it on every chat turn.
_detection_cache: dict[str, Any] = {
    "result": None,
    "expires_at": 0.0,
    "subscription_type": None,
}


# ---------------------------------------------------------------------------
# Chat model pinning (→2555)
#
# stream_chat historically passed no --model, so every chat subprocess
# inherited the user-level ~/.claude/settings.json default: claude-fable-5
# at effortLevel xhigh — a deep-reasoning coding model. Measured effect
# (session transcript 1b86da65..., 2026-07-08): 6.0 s user→answer for a
# 6-token reply with input=2 uncached tokens and cache_read=16171; warm
# T3/T4 turns 4.4-4.6 s TTFT with 2 uncached tokens. Backend pre-spawn
# overhead was 4-14 ms (claude_phase=warm_turn_start) and the
# UserPromptSubmit hook 35 ms, so effectively the whole warm-turn latency
# was the model's own time to first token. Prompt caching already worked;
# context size was NOT the cost.
#
# Fix: pin an explicit fast chat model and low effort on every chat spawn.
# Verified 2026-07-09 on the exact warm argv (/tmp/2555-verify.log): with
# --model claude-sonnet-4-6 --effort low, warm-turn first_token=1019 ms
# (cache_read=20427, in=3) vs 5452 ms before on the inherited fable-5 —
# under the 2 s spec bar. Overridable per-install via env; set the env var
# to an empty string to fall back to the CLI's own default.
# ---------------------------------------------------------------------------

_CHAT_MODEL_DEFAULT: str = "claude-sonnet-5-6"
_CHAT_EFFORT_DEFAULT: str = "low"


def _chat_model_args() -> list[str]:
    """Return the --model/--effort argv fragment for chat subprocesses.

    Env overrides: MYOS_CLAUDE_CHAT_MODEL, MYOS_CLAUDE_CHAT_EFFORT.
    An empty-string override drops that flag entirely (CLI default wins).
    """
    import os
    model = os.environ.get("MYOS_CLAUDE_CHAT_MODEL", _CHAT_MODEL_DEFAULT).strip()
    effort = os.environ.get("MYOS_CLAUDE_CHAT_EFFORT", _CHAT_EFFORT_DEFAULT).strip()
    frag: list[str] = []
    if model:
        frag.extend(["--model", model])
    if effort:
        frag.extend(["--effort", effort])
    return frag


# ---------------------------------------------------------------------------
# Approved-servers list for chat (→2650)
#
# Chat blocks every remote tool server by default: the helper is launched
# with --strict-mcp-config and no server list. Each entry in the settings
# mcp_servers list can carry allowed_in_chat (default false, absent means
# false). When at least one server is approved, the helper is ALSO given an
# explicit --mcp-config containing exactly the approved servers. Strict
# plus explicit list means exactly those servers and nothing else. An empty
# approved list changes nothing: the launch is identical to before.
#
# Where the login lives (→2922, S021): approving a server carries no login
# with it; the spawned helper finds credentials the same way an interactive
# ``claude`` run does, because it runs as the same user.
#   - Claude CLI subscription login: the macOS login keychain, generic-
#     password service "Claude Code-credentials" (non-macOS fallback:
#     ~/.claude/.credentials.json). Any process of the logged-in user can
#     read the unlocked login keychain, so a cold-start spawn from the
#     launchd-managed backend needs no interactive terminal session.
#   - Server definitions installed via ``claude mcp add``: ~/.claude.json
#     (resolved by _cli_registered_servers below and re-passed explicitly).
#   - Remote-server OAuth tokens (for example Slack): stored by the CLI in
#     the same per-user credential store as its own login, so they reach
#     the helper the same way. The environment built for the helper strips
#     only the Anthropic auth variables (BLOCKED_AUTH_ENV_KEYS), nothing a
#     tool server needs. Live verification of the Slack path happens on
#     the work laptop, where the Slack connection exists.
# ---------------------------------------------------------------------------


def _cli_registered_servers() -> dict[str, dict]:
    """Server definitions from the Claude CLI's own config (~/.claude.json).

    Servers installed through ``claude mcp add`` are stored by the CLI, not
    in yourOS settings: user-scope servers under the top-level "mcpServers"
    key and local-scope servers under projects[<dir>].mcpServers. Settings
    entries that carry only a name are resolved here so the definition can
    be re-passed explicitly via --mcp-config. User scope wins over any
    project scope; project scopes are scanned in sorted-path order so the
    result is deterministic.
    """
    try:
        raw = json.loads((Path.home() / ".claude.json").read_text())
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    found: dict[str, dict] = {}
    projects = raw.get("projects")
    if isinstance(projects, dict):
        for project_path in sorted(projects):
            project = projects[project_path]
            servers = project.get("mcpServers") if isinstance(project, dict) else None
            if isinstance(servers, dict):
                for name, cfg in servers.items():
                    if isinstance(cfg, dict):
                        found.setdefault(name, cfg)
    top = raw.get("mcpServers")
    if isinstance(top, dict):
        for name, cfg in top.items():
            if isinstance(cfg, dict):
                found[name] = cfg
    return found


def _wrap_windows_mcp_server(cfg: dict) -> dict:
    """Wrap ``npx`` / ``.cmd`` / ``.bat`` stdio servers with ``cmd /c`` on Windows."""
    from services import cli_paths

    if not cli_paths._is_windows():
        return cfg
    cmd = str(cfg.get("command") or "").strip()
    if not cmd:
        return cfg
    low = cmd.lower()
    base = low.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    if base in ("cmd", "cmd.exe"):
        return cfg
    needs_cmd = base in ("npx", "npm") or low.endswith((".cmd", ".bat"))
    if not needs_cmd:
        return cfg
    orig_args = list(cfg.get("args") or []) if isinstance(cfg.get("args"), list) else []
    wrapped: dict = {
        "type": cfg.get("type") or "stdio",
        "command": "cmd",
        "args": ["/c", cmd, *orig_args],
    }
    if isinstance(cfg.get("env"), dict):
        wrapped["env"] = dict(cfg["env"])
    return wrapped


def _chat_mcp_config() -> Optional[str]:
    """Return the --mcp-config JSON for chat-approved servers, or None.

    Reads the settings mcp_servers list and keeps only entries the user
    explicitly marked allowed_in_chat. Each kept entry becomes a Claude
    CLI server definition:

    - entries with a "command" become stdio servers,
    - entries with a "url" become http (or entry["transport"]) servers,
    - name-only entries (installed via ``claude mcp add``) are resolved
      against the CLI's own config; unresolvable names are skipped with a
      warning, so the launch fails closed rather than open.

    Returns None when nothing is approved or nothing resolves, so callers
    add no flags and an empty approved list launches identically to today.
    The JSON is emitted with sorted keys so the same settings always
    produce the same string (it doubles as the warm-worker fingerprint).
    """
    try:
        entries = settings_store.get("mcp_servers", []) or []
    except Exception:
        return None
    approved = [
        e for e in entries
        if isinstance(e, dict) and e.get("allowed_in_chat") is True
    ]
    if not approved:
        return None

    cli_servers: Optional[dict[str, dict]] = None
    servers: dict[str, dict] = {}
    for entry in approved:
        name = str(entry.get("name") or entry.get("url") or "").strip()
        if not name:
            continue
        if isinstance(entry.get("config"), dict):
            servers[name] = _wrap_windows_mcp_server(entry["config"])
        elif entry.get("command"):
            definition: dict = {"type": "stdio", "command": entry["command"]}
            if isinstance(entry.get("args"), list):
                definition["args"] = entry["args"]
            if isinstance(entry.get("env"), dict):
                definition["env"] = entry["env"]
            servers[name] = _wrap_windows_mcp_server(definition)
        elif entry.get("url"):
            definition = {
                "type": entry.get("transport") or "http",
                "url": entry["url"],
            }
            if isinstance(entry.get("headers"), dict):
                definition["headers"] = entry["headers"]
            servers[name] = definition
        else:
            if cli_servers is None:
                cli_servers = _cli_registered_servers()
            cfg = cli_servers.get(name)
            if cfg:
                servers[name] = _wrap_windows_mcp_server(cfg)
            else:
                _claude_log.warning(
                    "chat_mcp_allowlist: no definition found for %r; "
                    "it stays blocked in chat",
                    name,
                )
    if not servers:
        return None
    return json.dumps({"mcpServers": servers}, sort_keys=True)


def _strip_blocked_env(source: dict[str, str]) -> dict[str, str]:
    """Return a copy of ``source`` with Anthropic auth vars removed.

    This is the critical safety step. The research report found that
    ``ANTHROPIC_API_KEY`` in the parent environment silently beats the
    subscription auth in the child process, so we must remove it before
    spawning ``claude``.
    """
    return {k: v for k, v in source.items() if k not in BLOCKED_AUTH_ENV_KEYS}


def _build_subprocess_env() -> dict[str, str]:
    """Return a clean environment dict for spawning ``claude``.

    We copy the parent env and drop any Anthropic auth variables so the
    subscription path wins inside the child process, then merge trusted CLI
    directories into PATH for Finder-launched apps.
    """
    import os
    from services.cli_paths import augmented_subprocess_env

    return augmented_subprocess_env(_strip_blocked_env(dict(os.environ)))


def clear_detection_cache() -> None:
    """Wipe the cached detection result. Used by tests."""
    _detection_cache["result"] = None
    _detection_cache["expires_at"] = 0.0
    _detection_cache["subscription_type"] = None


def get_cached_subscription_type() -> Optional[str]:
    """Return the last locally observed Claude subscription tier (e.g. 'max', 'pro'), or None."""
    val = _detection_cache.get("subscription_type")
    return str(val) if val else None


def _find_claude_binary() -> Optional[str]:
    """Return the absolute path to the ``claude`` program or None."""
    from services.cli_paths import resolve_cli_binary

    return resolve_cli_binary("claude", env_override="CLAUDE_CLI_PATH")


async def _run_auth_status(claude_path: str) -> Optional[dict]:
    """Run ``claude auth status`` and parse its JSON output.

    Returns the parsed dict on success or None on any failure. The
    command is considered broken on non-zero exit, timeout, or unparseable
    output.
    """
    # Run `claude auth status` in a worker thread so the fork+exec of this
    # large backend process happens OFF the event-loop thread. Forking on the
    # loop holds process-wide locks that stall TLS handshakes and wedge the
    # backend during startup and on cache-miss settings polls (->1806).
    import subprocess

    def _probe() -> Optional[bytes]:
        try:
            r = subprocess.run(
                [claude_path, "auth", "status"],
                capture_output=True,
                timeout=_AUTH_STATUS_TIMEOUT_SECONDS,
                env=_build_subprocess_env(),
            )
        except (subprocess.TimeoutExpired, OSError, FileNotFoundError):
            return None
        if r.returncode != 0:
            return None
        return r.stdout

    stdout = await asyncio.to_thread(_probe)
    if stdout is None:
        return None

    text = stdout.decode("utf-8", errors="replace").strip()
    if not text:
        return None

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


async def prewarm_cli() -> None:
    """Put the ``claude`` binary into the OS page cache at backend boot.

    Running ``claude --version`` (44 ms, $0) loads the binary and its shared
    libraries into the page cache so the first ``claude -p`` chat call skips
    the cold-read penalty on a freshly booted machine.

    Why NOT a full ``claude -p "ping"`` call (the previous approach, →2467):
    - Each ``claude -p`` invocation spawns three fresh MCP server processes
      (ostk, stitch, fcp-gdocs) that die when the subprocess exits. Their
      ~405 ms init cost recurs on every chat turn regardless of prewarm.
    - The ostk MCP server injects ~120 K tokens of context, which triggers
      multi-turn agentic behaviour even on "ping": ~$3 per backend restart,
      ~60 s of wall time, and no benefit to the next call.
    - The Anthropic API latency floor (4–8 s) is per-connection and ends
      when the subprocess exits; prewarm cannot carry it forward.
    - Net measured TTFT savings from the old approach: ~50 ms out of 7.9 s.

    For sub-4 s first-chat TTFT a persistent warm ``claude --resume``
    subprocess is needed (design-level change; out of scope here).

    This is best-effort. If the binary is missing or errors out we silently
    give up. The subprocess work runs via asyncio.to_thread so the fork
    happens off the event-loop thread (→1806).
    """
    import subprocess

    try:
        if not await is_claude_code_available():
            return
        claude_path = _find_claude_binary()
        if not claude_path:
            return
        env = _build_subprocess_env()

        def _warm() -> None:
            try:
                subprocess.run(
                    [claude_path, "--version"],
                    capture_output=True,
                    timeout=10.0,
                    env=env,
                )
            except Exception:
                pass

        await asyncio.to_thread(_warm)
        _claude_log.warning("claude_cli_prewarm_complete")
    except Exception:
        # Startup warming must never break the backend. Swallow everything.
        return


# True when the last sign-in check could not get an answer (the program was
# slow or crashed). That is different from "signed out", and callers must not
# treat it as permission to bill an API key instead.
_sign_in_check_failed = False


def sign_in_check_failed() -> bool:
    return _sign_in_check_failed


async def is_claude_code_available(force: bool = False) -> bool:
    """Return True when the local ``claude`` program is signed in with a subscription.

    Result is cached for ``_DETECTION_CACHE_TTL_SECONDS`` to avoid running
    a shell command on every chat turn. Pass ``force=True`` to bypass the
    cache (the Settings page uses this for the live status indicator).
    """
    now = time.monotonic()
    if not force and _detection_cache["result"] is not None and now < _detection_cache["expires_at"]:
        return bool(_detection_cache["result"])

    # Kept local until the end. Two checks can overlap, and one that is still
    # running must never hide that the other one failed.
    global _sign_in_check_failed
    check_failed = False
    try:
        claude_path = _find_claude_binary()
        if not claude_path:
            result = False
        else:
            status = await _run_auth_status(claude_path)
            if not status:
                result = False
                check_failed = True
            else:
                api_provider = str(status.get("apiProvider", "")).lower()
                subscription_raw = status.get("subscriptionType")
                subscription = str(subscription_raw or "").lower()
                _detection_cache["subscription_type"] = subscription or None
                logged_in = bool(status.get("loggedIn", False))
                # A null subscriptionType is returned by some CLI versions when
                # the user is logged in via claude.ai. First-party auth and
                # loggedIn is sufficient evidence of subscription access; we do
                # not require a specific non-null tier so we never accidentally
                # fall through to API-key billing for a signed-in user.
                subscription_ok = (
                    subscription in ALLOWED_SUBSCRIPTION_TYPES
                    or not subscription  # null / empty → OK when first-party
                )
                result = (
                    logged_in
                    and api_provider == "firstparty"
                    and subscription_ok
                )
    except Exception:
        # Never let detection throw.
        result = False
        check_failed = True

    _sign_in_check_failed = check_failed
    _detection_cache["result"] = result
    _detection_cache["expires_at"] = now + _DETECTION_CACHE_TTL_SECONDS
    return result


def _messages_to_prompt(messages: list[dict], system_prompt: Optional[str]) -> str:
    """Flatten the chat history into a single string for ``claude -p``.

    ``claude -p`` expects a single prompt string. We turn the message
    history into a readable transcript so the model has the full
    conversation context, and prepend the system prompt when the caller
    provided one.
    """
    lines: list[str] = []
    if system_prompt:
        lines.append(system_prompt.strip())
        lines.append("")

    for msg in messages:
        role = msg.get("role", "")
        content = msg.get("content", "")

        if isinstance(content, list):
            # Image blocks and tool blocks both land here. Pull plain text
            # pieces out so at least the text parts reach the model.
            text_parts: list[str] = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        text_parts.append(str(block.get("text", "")))
                    elif block.get("type") == "image":
                        text_parts.append("[image]")
            content_text = "\n".join(t for t in text_parts if t)
        else:
            content_text = str(content or "")

        if not content_text.strip():
            continue

        if role == "user":
            lines.append(f"User: {content_text}")
        elif role == "assistant":
            lines.append(f"Assistant: {content_text}")
        else:
            lines.append(content_text)

    # A trailing "Assistant:" hint coaxes the model into responding as
    # the assistant rather than continuing the user turn.
    lines.append("Assistant:")
    return "\n\n".join(lines)


async def _send_safe(websocket: WebSocket, payload: dict) -> None:
    """Send a JSON message, swallowing transport hiccups."""
    try:
        await websocket.send_json(payload)
    except Exception:
        pass


def _handle_stream_event(
    event: dict,
    tool_index_map: Optional[dict[int, str]] = None,
) -> tuple[Optional[str], bool, Optional[dict], Optional[dict]]:
    """Extract text, done flag, usage, and extra WS payloads from a stream event.

    Returns ``(text, done, usage, extra_ws_msg)``:
      - ``text``: a text fragment to forward as a token, or None
      - ``done``: True when this event signals the end of the response
      - ``usage``: token usage dict from the final result event, or None
      - ``extra_ws_msg``: an additional WebSocket message to send (tool calls, thinking), or None

    ``tool_index_map`` (optional) is a mutable dict owned by the caller
    that maps Anthropic content-block indices to tool_use ids. It lets us
    route ``input_json_delta`` fragments to the owning tool_use block so
    the frontend can accumulate args inside the collapsed tool pill
    rather than leaking raw JSON into the assistant bubble body. Tests
    that only exercise text/thinking/start paths can leave it as None.
    """
    etype = event.get("type")

    # Real-time streaming deltas (from --include-partial-messages)
    if etype == "stream_event":
        inner = event.get("event", {})
        inner_type = inner.get("type", "")

        if inner_type == "content_block_delta":
            delta = inner.get("delta", {})
            delta_type = delta.get("type", "")
            if delta_type == "text_delta":
                return delta.get("text") or None, False, None, None
            if delta_type == "thinking_delta":
                thinking = delta.get("thinking", "")
                if thinking:
                    return None, False, None, {"type": "thinking", "data": thinking}
            if delta_type == "input_json_delta":
                # Fragment of a tool_use block's input JSON. Forward to
                # the frontend as a tool_use_delta event so the pill's
                # args accumulate without ever landing in the text body.
                # Silently dropped if we never saw the matching start
                # (malformed stream), which is the safe behavior: the
                # assistant text body must never carry partial JSON.
                if tool_index_map is None:
                    return None, False, None, None
                idx = inner.get("index")
                if not isinstance(idx, int):
                    return None, False, None, None
                tool_id = tool_index_map.get(idx)
                if not tool_id:
                    return None, False, None, None
                partial = delta.get("partial_json", "")
                if not isinstance(partial, str) or not partial:
                    return None, False, None, None
                return None, False, None, {
                    "type": "tool_use_delta",
                    "data": {"id": tool_id, "partial_json": partial},
                }

        elif inner_type == "content_block_start":
            block = inner.get("content_block", {})
            if block.get("type") == "thinking":
                return None, False, None, {"type": "thinking", "data": True}
            if block.get("type") == "tool_use":
                tool_id = block.get("id", "")
                # Record the index→id mapping so subsequent
                # input_json_delta fragments route back to this block.
                if tool_index_map is not None:
                    idx = inner.get("index")
                    if isinstance(idx, int) and tool_id:
                        tool_index_map[idx] = tool_id
                return None, False, None, {
                    "type": "tool_use",
                    "data": {
                        "tool": block.get("name", ""),
                        "id": tool_id,
                        "input": {},
                    },
                }

        return None, False, None, None

    # Full assistant message (arrives after all deltas when using partial messages,
    # or as the only text event when not using partial messages)
    if etype == "assistant":
        message = event.get("message") or {}
        blocks = message.get("content") or []
        parts: list[str] = []
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        text = "".join(parts)
        return (text or None), False, None, None

    if etype == "result":
        usage_raw = event.get("usage") or {}
        usage = {
            "input_tokens": int(usage_raw.get("input_tokens", 0) or 0),
            "output_tokens": int(usage_raw.get("output_tokens", 0) or 0),
            "cache_creation_input_tokens": int(usage_raw.get("cache_creation_input_tokens", 0) or 0),
            "cache_read_input_tokens": int(usage_raw.get("cache_read_input_tokens", 0) or 0),
        }
        return None, True, usage, None

    return None, False, None, None


_LONG_PROMPT_THRESHOLD = 8000


def _should_use_stdin(prompt: str) -> bool:
    from services import cli_paths

    return cli_paths._is_windows() or len(prompt.encode("utf-8")) > _LONG_PROMPT_THRESHOLD


def _system_prompt_args(
    system_prompt: str,
    scope: str = "chat",
    *,
    replace: bool = False,
) -> list[str]:
    """Pass long system prompts via a private file on Windows to stay under command limits."""
    inline_flag = "--system-prompt" if replace else "--append-system-prompt"
    file_flag = "--system-prompt-file" if replace else "--append-system-prompt-file"
    if not is_windows() or len(system_prompt.encode("utf-8")) <= _LONG_PROMPT_THRESHOLD:
        return [inline_flag, system_prompt]

    from services.atomic_io import SECRET_FILE_MODE, atomic_write_text
    from services.youros_paths import youros_home

    prompt_dir = youros_home() / "cache" / "system-prompts"
    prompt_dir.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 2 * 86400
    try:
        for old_file in prompt_dir.glob("*.txt"):
            try:
                if old_file.stat().st_mtime < cutoff:
                    old_file.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass

    safe_scope = re.sub(r"[^a-zA-Z0-9_.-]+", "_", scope or "chat")[:40] or "chat"
    digest = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12]
    target = prompt_dir / f"{safe_scope}-{digest}.txt"
    atomic_write_text(target, system_prompt, mode=SECRET_FILE_MODE)
    return [file_flag, str(target)]


async def complete(
    messages: list[dict],
    system: Optional[str] = None,
    model: str = "claude-sonnet-4-6",
    max_tokens: int = 1024,
) -> Optional[str]:
    """One-shot non-streaming call through the local Claude CLI.

    Used by non-chat routers (specs, adventures, narrative, etc.) when the
    AI backend preference is set to ``claude_code`` (use the subscription).

    Returns the response text on success, or ``None`` if the CLI is
    unavailable, returns a non-zero exit code, or times out.
    """
    from services.cli_paths import prepare_subprocess_argv

    claude_path = _find_claude_binary()
    if not claude_path:
        _claude_log.debug("claude_complete: claude binary not found")
        return None

    env = _build_subprocess_env()
    prompt = _messages_to_prompt(messages, system)
    use_stdin = _should_use_stdin(prompt)
    args = [
        claude_path,
        "-p",
        "--output-format",
        "text",
        *get_claude_cli_permission_flags(),
        # Disable all built-in tools, skills/slash commands, MCP servers, and
        # session file persistence on stateless helper inference calls (->3118).
        # Empty equals assignment (--tools=) plus "--" before prompt prevents
        # Commander's variadic <tools...> parser from consuming the prompt and
        # avoids passing literal quotes without a shell.
        "--tools=",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--strict-mcp-config",
    ]
    if not use_stdin:
        args.extend(["--", prompt])
    args = prepare_subprocess_argv(args)
    import subprocess
    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "timeout": 30,
        "env": env,
        "cwd": str(_effective_workspace_cwd()),
    }
    if use_stdin:
        run_kwargs["input"] = prompt.encode("utf-8")
    try:
        # ->1806: run the fork+wait inside a worker thread. Forking the heavy
        # backend via create_subprocess_exec ON the event-loop thread stalls
        # TLS handshakes and wedges the worker. subprocess.run releases the GIL
        # across fork/exec/wait, so the loop stays responsive while this runs.
        result = await asyncio.to_thread(
            lambda: subprocess.run(args, **run_kwargs)
        )
        if result.returncode != 0:
            _claude_log.warning("claude_complete: CLI exited %d", result.returncode)
            return None
        return result.stdout.decode("utf-8", errors="replace").strip()
    except subprocess.TimeoutExpired:
        _claude_log.warning("claude_complete: timed out after 30s")
        return None
    except Exception as exc:
        _claude_log.warning("claude_complete: unexpected error: %s", exc)
        return None


# ---------------------------------------------------------------------------
# RuntimeProvider implementation (→1891, →1892, →2145)
# ---------------------------------------------------------------------------
from services.runtime_provider import ALL_FEATURES, DefaultRuntimeProvider  # noqa: E402


class ClaudeCodeRuntimeProvider(DefaultRuntimeProvider):
    """RuntimeProvider for the local claude-code CLI. Supports the full feature set.

    Spawn composition (→2945): ``spawn_subagent`` here IS the Claude spawn
    implementation. It runs the spawn callable the endpoint injects (the
    in-process bespoke spawn internals in ``routers/agents.py``), which are
    Claude-specific by construction. Owning that delegation in this class
    keeps the spawn endpoint itself free of vendor knowledge.
    """

    _features = ALL_FEATURES
    display_name = "Claude Code"

    async def invoke_skill(self, skill_id: str, **args: Any) -> None:
        import os
        import uuid
        import shutil
        import asyncio
        import logging
        from pathlib import Path

        logger = logging.getLogger(__name__)

        from services.runtime_provider import resolve_skill_agentfile

        sid = skill_id.lstrip("/").strip()

        # Skills with a native claude-code slash command run it directly.
        NATIVE_SLASH_COMMANDS = {
            "handoff": "/handoff",
            "review": "/review",
            "init": "/init",
        }
        claude_arg = NATIVE_SLASH_COMMANDS.get(sid)
        if claude_arg is None:
            # No native command (e.g. build, diagnose): run the skill's
            # model-neutral agentfile recipe as the prompt, the same recipe
            # the Gemini provider runs. A skill that works on one runtime
            # must not crash on the other (→2947).
            from services.agentfile_parser import parse_agentfile

            recipe_path = resolve_skill_agentfile(sid)
            if recipe_path is None:
                raise ValueError(
                    f"Unknown skill '{sid}' for ClaudeCodeRuntimeProvider: "
                    f"no native command and no agents/{sid}.agent recipe found"
                )
            config = parse_agentfile(recipe_path)
            claude_arg = config.prompt or ""
            if not claude_arg.strip():
                raise ValueError(
                    f"Skill '{sid}' recipe {recipe_path.name} has no PROMPT "
                    "to run"
                )

        claude_bin = shutil.which("claude")
        job_id = str(uuid.uuid4())[:8]

        if not claude_bin:
            logger.warning("skills.run: claude CLI not found for job=%s skill=%s", job_id, skill_id)
            return

        from services.cli_paths import augmented_subprocess_env

        env = {**os.environ}
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_API_KEY"):
            env.pop(key, None)
        env = augmented_subprocess_env(env)

        workspace_cwd = _effective_workspace_cwd()
        cmd = [claude_bin, "--print", claude_arg]
        logger.info("skills.run: spawning job=%s skill=%s cmd=%s", job_id, skill_id, " ".join(cmd))
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=str(workspace_cwd),
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
            if proc.returncode != 0:
                logger.warning(
                    "skills.run: job=%s skill=%s exit=%s stderr=%s",
                    job_id, skill_id, proc.returncode,
                    stderr.decode(errors="replace")[:500],
                )
            else:
                logger.info("skills.run: job=%s skill=%s completed", job_id, skill_id)
        except asyncio.TimeoutError:
            logger.warning("skills.run: job=%s skill=%s timed out after 120s", job_id, skill_id)
        except Exception as exc:
            logger.error("skills.run: job=%s skill=%s error=%s", job_id, skill_id, exc)


def _safe_opt_int(val: Any) -> Optional[int]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _extract_claude_rate_limit_snapshots(
    event: dict[str, Any],
    *,
    observed_at: float,
) -> list[Any]:
    """Extract account-level 5-hour / 7-day quota snapshots from a Claude ``rate_limit_event``."""
    from services.usage_adapters.models import QuotaSnapshotRecord

    info = event.get("rate_limit_info")
    if not isinstance(info, dict):
        return []

    snapshots: list[QuotaSnapshotRecord] = []
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for win_key in ("five_hour", "seven_day"):
            win = unified.get(win_key)
            if not isinstance(win, dict):
                continue
            raw_util = win.get("utilization")
            used_pct: Optional[float] = None
            if isinstance(raw_util, (int, float)) and not isinstance(raw_util, bool):
                val = float(raw_util)
                if 0.0 <= val <= 1.0:
                    val = round(val * 100.0, 2)
                used_pct = max(0.0, min(100.0, val))
            raw_status = str(win.get("status") or "").strip().lower()
            resets_raw = win.get("resetsAt") if win.get("resetsAt") is not None else win.get("resets_at")
            resets_at = _safe_opt_int(resets_raw)
            if raw_status == "rejected":
                status = "cooldown_rejected"
            elif used_pct is not None:
                status = "ok"
            else:
                continue
            snapshots.append(
                QuotaSnapshotRecord(
                    provider="claude",
                    account_key="default",
                    window_key=win_key,
                    status=status,
                    observed_at_epoch=float(observed_at),
                    used_percent=used_pct,
                    resets_at_epoch=resets_at,
                    source_path="live:claude_cli",
                )
            )

    if not snapshots:
        raw_status = str(info.get("status") or "").strip().lower()
        rate_limit_type = info.get("rateLimitType")
        if raw_status == "rejected" and rate_limit_type in ("five_hour", "seven_day"):
            resets_raw = info.get("resetsAt") if info.get("resetsAt") is not None else info.get("resets_at")
            snapshots.append(
                QuotaSnapshotRecord(
                    provider="claude",
                    account_key="default",
                    window_key=str(rate_limit_type),
                    status="cooldown_rejected",
                    observed_at_epoch=float(observed_at),
                    used_percent=None,
                    resets_at_epoch=_safe_opt_int(resets_raw),
                    source_path="live:claude_cli",
                )
            )

    return snapshots


# ---------------------------------------------------------------------------

async def stream_chat(
    messages: list[dict],
    websocket: WebSocket,
    system_prompt: Optional[str] = None,
    **kwargs: Any,
) -> str:
    """Stream a chat response from the local ``claude`` program.

    This is the main entry point used by ``chat_providers.ChatService``
    when the local program is available. It spawns the program with a
    clean environment (no leaked API key), reads the stream-json output
    line by line, forwards text fragments to the websocket, and returns
    the full assembled text.
    """
    _t_entry = time.perf_counter()
    claude_path = _find_claude_binary()
    if not claude_path:
        await _send_safe(
            websocket,
            {
                "type": "error",
                "data": "Your Claude subscription is not set up on this machine yet.",
            },
        )
        return ""

    # Session mode: if we have a tab_id, use Claude Code session persistence
    # instead of flattening messages into a single prompt string.
    tab_id = kwargs.get("tab_id")
    saw_partial = False  # track if we got stream deltas (avoid double-counting)
    image_blocks: list[dict] = []  # pictures in the newest message
    saw_deltas = False   # track if any streaming deltas arrived (skip assistant dup)

    _disable_tools = bool(kwargs.get("disable_tools"))
    _decisions_repo_root = ""
    _decisions_resolved: Optional[dict] = None
    _decisions_delta = ""
    if tab_id:
        try:
            from services import decisions_store as _ds

            _repo_path = _ds.resolve_repo_root(kwargs.get("repo_root"))
            _decisions_repo_root = str(_repo_path)
            _decisions_resolved = _ds.resolve_decisions(_repo_path, refresh_mirror=False)
        except Exception:
            _decisions_resolved = None

        session_uuid = _session_id_for_tab(tab_id)
        is_resume = session_uuid in _known_sessions
        if _decisions_resolved is not None:
            _invalidate_reuse, _decisions_delta = _check_session_decisions_delta(
                tab_id,
                _decisions_repo_root,
                _decisions_resolved,
            )
            if _invalidate_reuse:
                is_resume = False
                _decisions_delta = ""
                _known_sessions.discard(session_uuid)
                _session_decisions_state.pop(tab_id, None)
                _session_repo_roots.pop(tab_id, None)
                evict_warm_proc(tab_id)
            elif not is_resume:
                _decisions_delta = ""
        if not is_resume:
            session_uuid = _new_session_id_for_tab(tab_id)
        # Extract the latest user message
        last_msg = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, list):
                    image_blocks = [
                        b for b in content if isinstance(b, dict) and b.get("type") == "image"
                    ]
                    last_msg = " ".join(
                        b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text"
                    )
                else:
                    last_msg = str(content)
                break

        # Check if the conversation has messages from other models.
        # Claude's session only stores its own turns, so messages from
        # Gemini or other providers are invisible to it. When that
        # happens, include the full conversation as context so Claude
        # can see what the other models said.
        has_other_model_msgs = any(
            msg.get("model") and msg.get("model") != "claude"
            for msg in messages
            if msg.get("role") == "assistant"
        )
        # A chat this process has not opened yet (yourOS restarted, or Claude
        # joins late) has no session to resume, so send what came before.
        needs_history = not is_resume and any(m.get("role") == "assistant" for m in messages[:-1])
        if (has_other_model_msgs and is_resume) or needs_history:
            # Build a context preamble with the conversation so far,
            # then append the latest user message at the end.
            context_lines: list[str] = [
                "Here is the full conversation so far (it includes "
                "responses from multiple AI models):",
                "",
            ]
            for msg in messages[:-1]:  # exclude the latest user msg
                role = msg.get("role", "")
                c = msg.get("content", "")
                if isinstance(c, list):
                    c = " ".join(
                        b.get("text", "") for b in c
                        if isinstance(b, dict) and b.get("type") == "text"
                    )
                c = str(c or "").strip()
                if not c:
                    continue
                model_tag = msg.get("model", role)
                if role == "user":
                    context_lines.append(f"User: {c}")
                else:
                    context_lines.append(f"{model_tag}: {c}")
            context_lines.append("")
            context_lines.append(f"User: {last_msg}")
            prompt = "\n\n".join(context_lines)
        else:
            prompt = last_msg or "hello"
        if is_resume and _decisions_delta:
            prompt = f"{_decisions_delta}\n\n{prompt}"
        saw_partial = True  # session mode always uses partial messages
    else:
        session_uuid = None
        is_resume = False
        prompt = _messages_to_prompt(
            messages,
            None if (_disable_tools and system_prompt) else system_prompt,
        )

    _permission_flags = get_claude_cli_permission_flags()
    args = [
        claude_path,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        *_permission_flags,
    ]
    # Pin a fast chat model + low effort (→2555). Without an explicit
    # --model the CLI inherits the user's coding-session default from
    # ~/.claude/settings.json (claude-fable-5, effort xhigh), whose TTFT
    # alone was 4.4-6 s per warm turn even with a fully cached prompt.
    _model_args = _chat_model_args()
    _effective_model = ""
    _effective_effort = ""
    for _idx in range(0, len(_model_args) - 1, 2):
        if _model_args[_idx] == "--model":
            _effective_model = _model_args[_idx + 1]
        elif _model_args[_idx] == "--effort":
            _effective_effort = _model_args[_idx + 1]
    if kwargs.get("model"):
        _effective_model = str(kwargs.get("model")).strip()
    if kwargs.get("effort"):
        _effective_effort = str(kwargs.get("effort")).strip()
    if _effective_model:
        args.extend(["--model", _effective_model])
    if _effective_effort:
        args.extend(["--effort", _effective_effort])
    # Disable every tool for plain-text chat turns (e.g. All pill
    # broadcast). Without this, the CLI runs its full agent loop even
    # for casual questions because --dangerously-skip-permissions gives
    # it unrestricted access. Using --tools= with empty equals assignment
    # disables every built-in tool cleanly without variadic consumption of
    # the positional prompt or literal quotes, --disable-slash-commands
    # blocks skills/commands, and --strict-mcp-config with no explicit
    # --mcp-config blocks every MCP server so remote tools cannot fire
    # either (->3118).
    if _disable_tools:
        args.extend([
            "--tools=",
            "--disable-slash-commands",
            "--strict-mcp-config",
        ])
    else:
        # Tool-enabled chat turns: block the three native file-inspection
        # tools that have direct mcp__ostk__* equivalents.
        # --dangerously-skip-permissions bypasses PreToolUse hooks
        # (including ostk-first.sh), so we enforce the ostk-first rule at
        # the CLI layer here instead. Bash, Edit, Write stay available so
        # the model can still run shell commands and modify files.
        args.append("--disallowed-tools=Grep,Read,Glob")
    # Approved-servers list (→2650). With nothing approved this adds no
    # flags and the launch is identical to before. When the user approved
    # servers in Settings, pass an explicit --mcp-config carrying exactly
    # those servers; on the warm path below --strict-mcp-config is always
    # present, so the helper loads exactly the approved set and nothing
    # else. Plain-text turns (disable_tools) never load any server.
    _mcp_allowlist_cfg: Optional[str] = None
    if not _disable_tools:
        _mcp_allowlist_cfg = _chat_mcp_config()
        if _mcp_allowlist_cfg:
            args.extend(["--mcp-config", _mcp_allowlist_cfg])
    # Session persistence flags: persist/resume when session_uuid is set
    # for a resumable chat tab; pass --no-session-persistence on stateless
    # helper/broadcast calls so no orphaned JSONL files accumulate (->3118).
    if session_uuid:
        if is_resume:
            args.extend(["--resume", session_uuid])
        else:
            args.extend(["--session-id", session_uuid])
            if system_prompt:
                args.extend(
                    _system_prompt_args(
                        system_prompt,
                        tab_id or "chat",
                        replace=_disable_tools,
                    )
                )
        _known_sessions.add(session_uuid)
        if tab_id and _decisions_repo_root:
            _session_repo_roots[tab_id] = _decisions_repo_root
    else:
        args.append("--no-session-persistence")
        if _disable_tools and system_prompt:
            args.extend(
                _system_prompt_args(
                    system_prompt,
                    tab_id or "chat",
                    replace=True,
                )
            )

    # Separate option flags (used by warm stream-json stdin mode) from the
    # cold-spawn argv, which terminates options with "--" before the prompt
    # unless the prompt is sent over stdin (Windows or long prompts).
    _flag_args = list(args)
    _use_cold_stdin = _should_use_stdin(prompt)
    if not _use_cold_stdin:
        args.extend(["--", prompt])

    env = _build_subprocess_env()

    # Register this chat turn as an agent so it shows up on the Agents
    # page and in the Activity feed. Without this, the in-app chat is
    # invisible to both surfaces even though it is doing real work.
    chat_agent_name = f"chat-{tab_id[:8]}" if tab_id else "chat-default"
    last_user = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                last_user = c
            break
    try:
        from routers.agents import register_chat_session
        await register_chat_session(
            chat_agent_name,
            model="claude-code-subscription",
            prompt_preview=last_user,
        )
    except Exception:
        # Registration is best-effort. A router-import glitch must not
        # block the chat turn.
        pass

    # --- Warm process path (tab_id only) ---
    # Reuse a persistent process to eliminate per-turn startup costs:
    # MCP server restart (~405 ms), TLS handshake (~200 ms), and the ostk
    # boot context upload (~3.8 s of API time on the first turn).
    # Falls through to the cold spawn below on any failure.
    #
    # --strict-mcp-config is always added to warm_args to prevent loading
    # MCP servers (ostk, stitch, fcp-gdocs). Without it the warm process
    # starts all three MCP servers on cold start (~18 s) and includes
    # every tool (~112 definitions, ~22 K tokens) in every Anthropic API
    # call, pushing warm-turn TTFT to 4–6 s even with a live process.
    # With it, only native tools (~15 definitions, ~750 tokens) are
    # loaded: cold start drops to ~2 s and warm turns drop to ~1 s.
    # The model still reaches ostk via Bash (ostk CLI) when needed.
    _is_warm_turn = False
    _was_reused_warm_proc = False
    _t_spawn: Optional[float] = None
    proc = None
    _warm_lock: Optional[asyncio.Lock] = None
    _warm_lock_acquired = False
    # True once this turn's prompt has been written to the warm worker's
    # stdin. From that point the worker will emit output for this turn, so
    # a cancel anywhere after it (drain, first read, stream) must evict the
    # worker or that unread output leaks into the next turn on this tab.
    _warm_stdin_written = False

    def _release_warm_lock() -> None:
        nonlocal _warm_lock_acquired
        if _warm_lock_acquired and _warm_lock is not None:
            _warm_lock_acquired = False
            _warm_lock.release()

    try:
        if tab_id:
            # Hold _warm_proc_locks[tab_id] across the entire warm turn (worker
            # lookup/start + stdin write + stdout read until turn completion) so
            # overlapping messages on the same tab serialize cleanly instead of
            # interleaving on the shared pipe.
            _warm_lock = _warm_proc_locks.setdefault(tab_id, asyncio.Lock())
            await _warm_lock.acquire()
            _warm_lock_acquired = True

            # warm_args: same option flags as cold spawn with --input-format
            # stream-json inserted, no trailing positional prompt (each turn's
            # prompt goes to stdin as a JSON event), and --strict-mcp-config
            # added to suppress MCP server loading on warm turns.
            _warm_args = _flag_args[:2] + ["--input-format", "stream-json"] + _flag_args[2:]
            if "--strict-mcp-config" not in _warm_args:
                _warm_args.append("--strict-mcp-config")
            _warm_fingerprint = _build_warm_proc_fingerprint(
                mcp_config=_mcp_allowlist_cfg,
                disable_tools=bool(kwargs.get("disable_tools")),
                model=_effective_model,
                effort=_effective_effort,
                permission_flags=_permission_flags,
            )
            try:
                _existing_wp = _warm_procs.get(tab_id)
                _was_reused_warm_proc = bool(
                    _existing_wp is not None
                    and _existing_wp.returncode is None
                    and _warm_proc_fingerprints.get(tab_id, "") == _warm_fingerprint
                )
                _wproc = await _get_or_start_warm_proc(
                    tab_id,
                    _warm_args,
                    config_fingerprint=_warm_fingerprint,
                    _lock_held=True,
                )
                _msg_json = (
                    json.dumps({
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [*image_blocks, {"type": "text", "text": prompt}],
                        },
                    }) + "\n"
                )
                _wproc.stdin.write(_msg_json.encode())
                _warm_stdin_written = True
                await _wproc.stdin.drain()
                proc = _wproc
                _is_warm_turn = True
                _t_spawn = time.perf_counter()
                _claude_log.info(
                    "claude_phase=warm_turn_start ms=%.0f tab=%s",
                    (_t_spawn - _t_entry) * 1000,
                    tab_id,
                )
                _reset_warm_proc_reap_timer(tab_id)
            except Exception as _warm_e:
                _was_reused_warm_proc = False
                _claude_log.warning(
                    "warm_proc: start/write failed tab=%s: %s; falling back to cold spawn",
                    tab_id,
                    _warm_e,
                )
                evict_warm_proc(tab_id)
                _release_warm_lock()

        if not _is_warm_turn and image_blocks:
            # The one-shot launch below only takes text. Say so instead of
            # answering as if no picture had been sent.
            if session_uuid and not is_resume:
                # Nothing was started, so sending it again must start fresh.
                _known_sessions.discard(session_uuid)
            await _send_safe(
                websocket,
                {
                    "type": "error",
                    "category": "picture_not_sent",
                    "data": "Your picture didn't reach Claude. Please send it again.",
                },
            )
            try:
                from routers.agents import complete_chat_session
                await complete_chat_session(chat_agent_name, status="failed")
            except Exception:
                pass
            return ""

        if not _is_warm_turn:
            from services import chat_programs
            from services.cli_paths import prepare_subprocess_argv

            cold_exec_kwargs: dict[str, Any] = {
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "env": env,
                # Run from the repo root so the Claude Code CLI picks up
                # .claude/settings.json (PreToolUse hooks including
                # ostk-first.sh) and .mcp.json (ostk MCP server) from
                # the project root. Without this the CWD is the api/
                # directory inherited from uvicorn and neither file is
                # found directly, so hooks never fire and ostk MCP tools
                # are unavailable, causing the model to fall back to
                # native Grep/Read.
                "cwd": str(_effective_workspace_cwd()),
                # A single Claude Code stream event (e.g. a tool_result
                # containing a large Read or Grep output) can be much
                # larger than asyncio's default 64 KiB StreamReader limit.
                # When that happens, proc.stdout.readline() raises
                # LimitOverrunError("Separator is found, but chunk is
                # longer than limit") and the whole chat turn dies with
                # that message surfaced to the UI. 32 MiB comfortably
                # absorbs anything the CLI emits on one line.
                "limit": 32 * 1024 * 1024,
            }
            if _use_cold_stdin:
                cold_exec_kwargs["stdin"] = asyncio.subprocess.PIPE
            try:
                proc = await asyncio.create_subprocess_exec(
                    *prepare_subprocess_argv(args),
                    **cold_exec_kwargs,
                )
                if _use_cold_stdin:
                    chat_programs.send_prompt(proc, prompt)
                _t_spawn = time.perf_counter()
                _claude_log.info(
                    "claude_phase=spawned ms=%.0f resume=%s",
                    (_t_spawn - _t_entry) * 1000,
                    bool(session_uuid and is_resume),
                )
            except (OSError, FileNotFoundError):
                await _send_safe(
                    websocket,
                    {
                        "type": "error",
                        "data": "Your Claude subscription is not responding right now.",
                    },
                )
                try:
                    from routers.agents import complete_chat_session
                    await complete_chat_session(chat_agent_name, status="failed")
                except Exception:
                    pass
                return ""

        full_text = ""
        saw_result = False  # Claude sends one result event when a reply is complete
        result_is_error = False
        final_usage: Optional[dict] = None
        _first_token_logged = False
        _init_ms: Optional[float] = None
        _first_token_ms: Optional[float] = None

        # Maps Anthropic content-block index → tool_use id for the current
        # stream so input_json_delta fragments can be routed back to the
        # owning tool_use block. Scoped to this turn; reset on each spawn.
        tool_index_map: dict[int, str] = {}

        async def _read_stdout() -> None:
            nonlocal full_text, saw_result, result_is_error, final_usage, saw_deltas, _first_token_logged, _init_ms, _first_token_ms
            assert proc.stdout is not None
            # Track text-block boundaries so we can inject \n\n when a new text
            # block starts after a non-text block (e.g. tool_use). Mirrors the
            # same logic in chat_providers.py stream_anthropic(). Without this
            # the first token of the new block appends directly onto the last
            # character of the previous block: "world.Now" instead of
            # "world.\n\nNow". →1737
            _in_text_block = False
            _had_text_block = False
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    event = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue

                etype = event.get("type", "")
                if etype == "rate_limit_event":
                    snapshots = _extract_claude_rate_limit_snapshots(event, observed_at=time.time())
                    if snapshots:
                        try:
                            from services.usage_ledger import get_usage_ledger

                            await asyncio.to_thread(
                                get_usage_ledger().commit_batch,
                                events=[],
                                quotas=snapshots,
                            )
                        except Exception as exc:
                            _claude_log.warning("claude rate_limit_event persist failed: %s", exc)
                if etype in ("system", "init") and _init_ms is None:
                    _init_ms = (time.perf_counter() - _t_entry) * 1000.0
                if etype == "stream_event":
                    inner = event.get("event", {})
                    inner_type = inner.get("type", "")
                    if inner_type == "content_block_start":
                        block = inner.get("content_block", {})
                        if block.get("type") == "text":
                            if _had_text_block and not _in_text_block:
                                sep = "\n\n"
                                full_text += sep
                                await _send_safe(websocket, {"type": "token", "data": sep})
                            _in_text_block = True
                    elif inner_type == "content_block_stop":
                        if _in_text_block:
                            _had_text_block = True
                            _in_text_block = False

                text, done, usage, extra_msg = _handle_stream_event(event, tool_index_map)
                if text:
                    if not _first_token_logged:
                        _first_token_ms = (time.perf_counter() - _t_entry) * 1000.0
                        _claude_log.info(
                            "claude_phase=first_token ms=%.0f",
                            _first_token_ms,
                        )
                        _first_token_logged = True
                    if etype == "stream_event":
                        saw_deltas = True
                    # The "assistant" event carries the complete response text.
                    # When streaming deltas already forwarded it chunk-by-chunk,
                    # sending it again would duplicate the entire response.
                    if etype == "assistant" and saw_deltas:
                        # Deltas already delivered this assistant turn; skip
                        # both accumulation and WebSocket send, then reset for
                        # any subsequent assistant turn (e.g. a non-streamed
                        # rate-limit notice after an earlier tool step).
                        pass
                    else:
                        if etype == "assistant" and full_text and not full_text.endswith("\n\n"):
                            sep = "\n" if full_text.endswith("\n") else "\n\n"
                            full_text += sep
                            await _send_safe(websocket, {"type": "token", "data": sep})
                        # Always accumulate regardless of saw_partial. The old
                        # `if not saw_partial` guard prevented full_text from being
                        # built in session mode (saw_partial=True), making
                        # stream_chat always return "" → empty bubble regression.
                        full_text += text
                        await _send_safe(websocket, {"type": "token", "data": text})
                if etype == "assistant":
                    saw_deltas = False
                if extra_msg:
                    await _send_safe(websocket, extra_msg)
                # Intercept TodoWrite calls to push live todo-list WS messages.
                # The full input is only available in the "assistant" event (not
                # streaming deltas), so we inspect there after the main handler.
                if etype == "assistant":
                    _blocks = (event.get("message") or {}).get("content") or []
                    for _blk in _blocks:
                        if (
                            isinstance(_blk, dict)
                            and _blk.get("type") == "tool_use"
                            and _blk.get("name") == "TodoWrite"
                        ):
                            _todos = (_blk.get("input") or {}).get("todos", [])
                            if isinstance(_todos, list):
                                await _send_safe(
                                    websocket, {"type": "todo-list", "todos": _todos}
                                )
                if done:
                    saw_result = True
                    if bool(event.get("is_error")) or str(event.get("subtype") or "").strip().lower().startswith("error"):
                        result_is_error = True
                    if usage:
                        final_usage = usage
                    if _is_warm_turn:
                        break

        # Run a heartbeat loop alongside _read_stdout() so the WebSocket stays
        # warm during silent phases (thinking, tool-use planning). Without this,
        # the vite dev proxy closes the idle socket and the UI shows "Connection
        # dropped before the response finished" (→1122).
        async def _heartbeat_loop() -> None:
            while True:
                await asyncio.sleep(_WS_HEARTBEAT_INTERVAL_S)
                try:
                    await _send_safe(websocket, {"type": "heartbeat"})
                except Exception:
                    return

        _heartbeat_task = asyncio.create_task(_heartbeat_loop())
        try:
            try:
                await asyncio.wait_for(_read_stdout(), timeout=_STREAM_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                if _is_warm_turn and tab_id:
                    evict_warm_proc(tab_id)
                else:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                await _send_safe(
                    websocket,
                    {
                        "type": "error",
                        "data": "Your Claude subscription took too long to respond. Try again.",
                    },
                )
                return full_text
            except asyncio.CancelledError:
                if _is_warm_turn and tab_id:
                    # Evict the warm worker so unread output from the cancelled
                    # turn cannot leak into the next turn on this tab.
                    evict_warm_proc(tab_id)
                else:
                    try:
                        proc.kill()
                    except (AttributeError, ProcessLookupError, OSError):
                        pass
                raise
        finally:
            _heartbeat_task.cancel()
            try:
                await _heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass

        if _is_warm_turn and tab_id and not saw_result:
            # Claude's output ended before it said the reply was complete, so
            # this process is gone. Drop it while this turn still holds the
            # tab, and forget the session too: Claude may not have saved it,
            # and a new one is sent the whole chat.
            evict_warm_proc(tab_id)
            _known_sessions.discard(session_uuid)
    except asyncio.CancelledError:
        if _warm_stdin_written and tab_id:
            evict_warm_proc(tab_id)
        raise
    finally:
        _release_warm_lock()

    def _record_claude_turn_latency(warm_flag: bool) -> None:
        try:
            from services.chat_latency import TurnLatencySample, record_turn_latency

            m_frag = _chat_model_args()
            default_mod = (
                m_frag[1]
                if len(m_frag) >= 2 and m_frag[0] == "--model"
                else "claude-code-subscription"
            )
            mod_label = str(kwargs.get("model") or "").strip() or default_mod
            spawn_val = (
                (_t_spawn - _t_entry) * 1000.0 if _t_spawn is not None else None
            )
            record_turn_latency(
                TurnLatencySample(
                    provider="claude_code",
                    model=mod_label,
                    tab_id=tab_id,
                    warm_session=warm_flag,
                    spawn_ms=spawn_val,
                    init_ms=_init_ms,
                    first_token_ms=_first_token_ms,
                    total_ms=(time.perf_counter() - _t_entry) * 1000.0,
                )
            )
        except Exception:
            pass

    if _is_warm_turn and not saw_result:
        # Log what Claude said on its way out, but do not show it to the user.
        try:
            _stderr = await asyncio.wait_for(proc.stderr.read(), timeout=2.0)
        except Exception:
            _stderr = b""
        _claude_log.warning(
            "claude_phase=warm_turn_ended_early tab=%s chars=%d stderr=%s",
            tab_id,
            len(full_text),
            _stderr.decode("utf-8", errors="replace")[-2000:],
        )
        await _send_safe(
            websocket,
            {
                "type": "error",
                "data": "Claude stopped before finishing this reply. Please send your message again.",
            },
        )
        try:
            from routers.agents import complete_chat_session
            await complete_chat_session(chat_agent_name, status="failed")
        except Exception:
            pass
        return full_text

    # Warm turns: the process stays alive for the next turn.
    # Send done, record metrics, and return without waiting for process exit.
    if _is_warm_turn:
        await _send_safe(
            websocket,
            {
                "type": "done",
                "usage": final_usage or {"input_tokens": 0, "output_tokens": 0},
            },
        )
        _claude_log.info(
            "claude_phase=warm_turn_complete ms=%.0f chars=%d",
            (time.perf_counter() - _t_entry) * 1000,
            len(full_text),
        )
        _record_claude_turn_latency(_was_reused_warm_proc)
        try:
            from routers.agents import complete_chat_session
            _wu = final_usage or {}
            await complete_chat_session(
                chat_agent_name,
                tokens_in=int(_wu.get("input_tokens", 0) or 0),
                tokens_out=int(_wu.get("output_tokens", 0) or 0),
                status="completed",
            )
        except Exception:
            pass
        try:
            from services.token_metrics import safe_record_chat_turn
            from services.chat_providers import _get_boot_context, _log_chat_completion, _extract_chat_topic
            _wu = final_usage or {}
            boot_ctx = _get_boot_context()
            _cc = int(_wu.get("cache_creation_input_tokens", 0) or 0)
            _cr = int(_wu.get("cache_read_input_tokens", 0) or 0)
            safe_record_chat_turn(
                model="claude-code-subscription",
                input_tokens=int(_wu.get("input_tokens", 0) or 0),
                output_tokens=int(_wu.get("output_tokens", 0) or 0),
                has_ostk_boot=bool(boot_ctx),
                boot_context_bytes=len(boot_ctx.encode("utf-8")) if boot_ctx else 0,
                backend="claude_code",
                cache_creation_input_tokens=_cc,
                cache_read_input_tokens=_cr,
            )
            _log_chat_completion(
                model="claude-code-subscription",
                input_tokens=int(_wu.get("input_tokens", 0) or 0),
                output_tokens=int(_wu.get("output_tokens", 0) or 0),
                provider="claude_code",
                cache_creation_input_tokens=_cc,
                cache_read_input_tokens=_cr,
                topic=_extract_chat_topic(messages),
                auth_mode="subscription",
                session_id=session_uuid or None,
                persisted_to_transcript=bool(session_uuid),
            )
        except Exception:
            pass
        if tab_id and _decisions_resolved is not None and _decisions_repo_root and not result_is_error:
            _record_session_decisions_state(tab_id, _decisions_repo_root, _decisions_resolved)
        if tab_id and full_text:
            _last_response_cache[tab_id] = full_text
            if len(_last_response_cache) > 100:
                oldest = next(iter(_last_response_cache))
                del _last_response_cache[oldest]
        return full_text

    return_code = await proc.wait()

    # Drain stderr so we can surface a friendly error on failure. We do
    # this even on success because the program sometimes writes warnings
    # to stderr and we want to log them.
    stderr_bytes = b""
    if proc.stderr is not None:
        try:
            stderr_bytes = await proc.stderr.read()
        except Exception:
            stderr_bytes = b""

    if return_code != 0:
        # Log the stderr for debugging but do not leak it to the user.
        if stderr_bytes:
            try:
                print(
                    "[claude_code_provider] stderr:",
                    stderr_bytes.decode("utf-8", errors="replace"),
                )
            except Exception:
                pass
        await _send_safe(
            websocket,
            {
                "type": "error",
                "data": "Your Claude subscription is not responding right now.",
            },
        )
        try:
            from routers.agents import complete_chat_session
            await complete_chat_session(chat_agent_name, status="failed")
        except Exception:
            pass
        return full_text

    await _send_safe(
        websocket,
        {
            "type": "done",
            "usage": final_usage or {"input_tokens": 0, "output_tokens": 0},
        },
    )
    _claude_log.info(
        "claude_phase=stream_complete ms=%.0f chars=%d",
        (time.perf_counter() - _t_entry) * 1000,
        len(full_text),
    )
    _record_claude_turn_latency(False)
    try:
        from routers.agents import complete_chat_session
        usage = final_usage or {}
        await complete_chat_session(
            chat_agent_name,
            tokens_in=int(usage.get("input_tokens", 0) or 0),
            tokens_out=int(usage.get("output_tokens", 0) or 0),
            status="completed",
        )
    except Exception:
        pass

    # Record the turn so `ostk metrics` can show real numbers. The boot
    # context is included in the system prompt that ostk built upstream,
    # so import it lazily and reuse the same cached value to tag the
    # event consistently with the anthropic_api path.
    try:
        from services.token_metrics import safe_record_chat_turn
        from services.chat_providers import _get_boot_context, _log_chat_completion, _extract_chat_topic
        usage = final_usage or {}
        boot_ctx = _get_boot_context()
        _cache_creation = int(usage.get("cache_creation_input_tokens", 0) or 0)
        _cache_read = int(usage.get("cache_read_input_tokens", 0) or 0)
        safe_record_chat_turn(
            model="claude-code-subscription",
            input_tokens=int(usage.get("input_tokens", 0) or 0),
            output_tokens=int(usage.get("output_tokens", 0) or 0),
            has_ostk_boot=bool(boot_ctx),
            boot_context_bytes=len(boot_ctx.encode("utf-8")) if boot_ctx else 0,
            backend="claude_code",
            cache_creation_input_tokens=_cache_creation,
            cache_read_input_tokens=_cache_read,
        )
        _log_chat_completion(
            model="claude-code-subscription",
            input_tokens=int(usage.get("input_tokens", 0) or 0),
            output_tokens=int(usage.get("output_tokens", 0) or 0),
            provider="claude_code",
            cache_creation_input_tokens=_cache_creation,
            cache_read_input_tokens=_cache_read,
            topic=_extract_chat_topic(messages),
            auth_mode="subscription",
            session_id=session_uuid or None,
            persisted_to_transcript=bool(session_uuid),
        )
        _claude_log.info(
            "claude_code_cache cache_read=%d cache_creation=%d ratio_pct=%d",
            _cache_read,
            _cache_creation,
            int(_cache_read / (_cache_read + _cache_creation) * 100) if (_cache_read + _cache_creation) > 0 else 0,
        )
    except Exception:
        pass

    # Cache the completed response so the frontend can recover it via
    # GET /api/chat/last-response?tab_id=<id> if the WebSocket was torn
    # down mid-stream (e.g. uvicorn reload, browser navigation).
    if tab_id and _decisions_resolved is not None and _decisions_repo_root and not result_is_error:
        _record_session_decisions_state(tab_id, _decisions_repo_root, _decisions_resolved)
    if tab_id and full_text:
        _last_response_cache[tab_id] = full_text
        if len(_last_response_cache) > 100:
            oldest = next(iter(_last_response_cache))
            del _last_response_cache[oldest]

    return full_text
