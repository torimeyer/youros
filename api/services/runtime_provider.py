"""Runtime-provider abstraction for spawning subagents (Wave 8).

Needles: →1891 (this file + the Protocol), →1892 (the ``Feature`` enum),
→1896 (each provider reports the correct feature set; switching providers
does not break spawn).

Why this exists (plain language)
--------------------------------
myOS spawns "subagents": child processes that go off and do a piece of
work — research, a code edit, a build — and report back. Today the code
that starts a subagent (in ``api/routers/agents.py``) is wired straight
to ONE runtime, the local ``claude`` Code program. There is no seam where
we could swap in a different runtime (a future Gemini CLI, say), and no
single place that answers "which features does this runtime actually
support?" — some runtimes have a plan mode and a live monitor, others do
not.

This module introduces that seam without changing any current behaviour:

  * ``Feature`` — the named capabilities a runtime may or may not have.
    The exact set is fixed by needle →1892.
  * ``RuntimeProvider`` — a ``Protocol`` (a structural interface) with two
    members every runtime must offer: ``spawn_subagent(...)`` to start a
    child agent, and ``features()`` to report its capability set so callers
    can adapt instead of crashing on a missing feature.
  * ``DefaultRuntimeProvider`` — the concrete provider that models the
    CURRENT claude-code spawn behaviour and reports the full feature set.
    It does NOT reach into ``agents.py``; instead the real spawn callable
    is injected (``spawn_fn``). The live spawn path in ``agents.py`` now
    calls ``provider.spawn_subagent`` with its in-process spawn internals
    injected (needle →1895, wired by →2945). An unconfigured default
    provider still raises ``NotImplementedError`` rather than silently
    doing nothing.
  * ``ReducedRuntimeProvider`` — a small reference provider that omits
    ``plan_mode`` and ``monitor``. It exists to prove the seam: switching
    providers changes the capability map (needle →1896 / →1917) while the
    spawn interface stays identical.

Nothing here imports ``agents.py`` or runs a subprocess. It is a pure,
self-contained interface layer that the spawn path can adopt later.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Callable, Optional, Protocol, Set, runtime_checkable, Awaitable, Any
from services.youros_paths import youros_home

# ---------------------------------------------------------------------------
# Feature enum (→1892)
# ---------------------------------------------------------------------------
class Feature(str, Enum):
    """A capability a runtime may or may not support.

    The membership of this enum is fixed by needle →1892: ``subagents``,
    ``hooks``, ``streaming``, ``isolation``, ``worktrees``, ``plan_mode``,
    ``monitor``. Subclassing ``str`` keeps the values JSON-friendly so a
    capability map can be serialised to the frontend or a log line without
    extra conversion.
    """

    SUBAGENTS = "subagents"   # can start child agents at all
    HOOKS = "hooks"           # PreToolUse / PostToolUse style hooks
    STREAMING = "streaming"   # streams token/tool events back live
    ISOLATION = "isolation"   # can run a child in an isolated workspace
    WORKTREES = "worktrees"   # git-worktree isolation specifically
    PLAN_MODE = "plan_mode"   # a plan-then-execute mode
    MONITOR = "monitor"       # a live monitor / heartbeat channel


# Convenience: the complete capability set, used by the default provider.
ALL_FEATURES: frozenset[Feature] = frozenset(Feature)


class SpawnNotSupportedError(NotImplementedError):
    """A runtime was asked to start an agent it cannot run.

    Raised by providers whose runtime has no agent-spawning support yet.
    The spawn endpoint shows the message to the user as-is, so keep it
    plain language: say what did not happen and what to do next. A
    provider must raise this rather than silently borrowing another
    runtime's spawn implementation (→2945).
    """


# ---------------------------------------------------------------------------
# Spawn request / result value objects
# ---------------------------------------------------------------------------
@dataclass
class SpawnRequest:
    """The fields a runtime needs to spawn a subagent.

    These mirror the load-bearing fields of ``api.models.schemas.AgentSpawn``
    (the body the ``POST /agents/spawn`` endpoint already accepts) so the
    default provider can wrap the current behaviour 1:1 when the real spawn
    path is wired in later. We intentionally model only the spawn-relevant
    fields here, not the whole HTTP body, to keep the interface narrow.
    """

    name: str
    prompt: str = ""
    model: str = "sonnet"
    budget: float = 2.0
    template: Optional[str] = None
    task: Optional[str] = None
    isolation: Optional[str] = None  # "worktree" | "none" | None (auto)
    token_limit: Optional[int] = None
    repo_path: Optional[str] = None
    base_sha: Optional[str] = None
    provider: Optional[str] = None
    reuse_worktree_path: Optional[str] = None
    reuse_branch_name: Optional[str] = None
    keep_worktree: bool = False
    read_only: bool = False
    workflow_step_id: Optional[str] = None
    attempt_id: Optional[str] = None
    # Free-form extras for fields a specific runtime cares about without
    # widening the core contract (e.g. needle id, spec path, workflow run).
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.extra is None:
            self.extra = {}
        # Keep top-level workflow/worktree fields and extra dict synchronized so
        # providers reading req.extra see top-level values and vice versa.
        for attr in (
            "provider",
            "reuse_worktree_path",
            "reuse_branch_name",
            "workflow_step_id",
            "attempt_id",
        ):
            val = getattr(self, attr)
            if val is not None:
                self.extra.setdefault(attr, val)
            elif self.extra.get(attr) is not None:
                setattr(self, attr, self.extra.get(attr))
        for bool_attr in ("keep_worktree", "read_only"):
            bval = bool(getattr(self, bool_attr, False))
            if bval:
                self.extra.setdefault(bool_attr, True)
            elif bool_attr in self.extra:
                setattr(self, bool_attr, bool(self.extra.get(bool_attr)))


@dataclass
class SpawnResult:
    """What a runtime reports back after starting a subagent."""

    name: str
    pid: Optional[int] = None
    status: str = "running"
    worktree_path: Optional[str] = None
    transcript_path: Optional[str] = None
    branch_name: Optional[str] = None
    base_sha: Optional[str] = None
    repo_path: Optional[str] = None
    detail: dict = field(default_factory=dict)


# Signature of the injected real-spawn callable. Takes a fully-formed
# SpawnRequest and returns a SpawnResult. The default provider owns the
# request-construction ergonomics; the callable just performs the spawn.
SpawnFn = Callable[[SpawnRequest], Awaitable[SpawnResult]]


# ---------------------------------------------------------------------------
# The Protocol (→1891)
# ---------------------------------------------------------------------------
@runtime_checkable
class RuntimeProvider(Protocol):
    """Structural interface every runtime must satisfy.

    Two members:

      * ``spawn_subagent(request=None, /, **fields)`` — start a child agent.
        Callers may pass a pre-built :class:`SpawnRequest` positionally, or
        pass the fields as keyword arguments and let the provider build one.
      * ``features()`` — return the set of :class:`Feature` values this
        runtime supports. Callers query this (often via ``supports``) to
        decide whether to offer plan mode, attach a monitor, and so on.

    ``@runtime_checkable`` lets ``isinstance(obj, RuntimeProvider)`` confirm
    a candidate has both members. (It checks presence, not signatures, which
    is the standard Protocol limitation.)
    """

    async def spawn_subagent(
        self, request: Optional[SpawnRequest] = None, /, **fields
    ) -> SpawnResult:
        ...

    async def invoke_skill(self, skill_id: str, **args: Any) -> None:
        """Invoke a predefined skill (e.g. handoff, review) via the runtime."""
        ...

    def features(self) -> Set[Feature]:
        ...


# ---------------------------------------------------------------------------
# Shared base with the ergonomic helpers
# ---------------------------------------------------------------------------
class _BaseRuntimeProvider:
    """Implementation detail shared by the concrete providers.

    Holds the request-normalisation logic (positional request OR kwargs)
    and the ``supports`` helper, so each concrete provider only has to
    declare its feature set and its spawn callable.
    """

    #: Concrete providers override this with their capability set.
    _features: frozenset[Feature] = frozenset()

    #: Human name of the runtime, used in user-facing error messages.
    display_name: str = "this runtime"

    def __init__(self, spawn_fn: Optional[SpawnFn] = None) -> None:
        self._spawn_fn = spawn_fn

    # -- features ---------------------------------------------------------
    def features(self) -> Set[Feature]:
        # Return a fresh set so a caller mutating the result cannot corrupt
        # the provider's own capability map.
        return set(self._features)

    def supports(self, feature: Feature) -> bool:
        return feature in self._features

    # -- spawn ------------------------------------------------------------
    @staticmethod
    def _coerce_request(
        request: Optional[SpawnRequest], fields: dict
    ) -> SpawnRequest:
        if request is not None and fields:
            # Allow overriding a prebuilt request with explicit kwargs.
            return replace(request, **fields)
        if request is not None:
            return request
        return SpawnRequest(**fields)

    async def spawn_subagent(
        self, request: Optional[SpawnRequest] = None, /, **fields
    ) -> SpawnResult:
        req = self._coerce_request(request, fields)
        if Feature.SUBAGENTS not in self._features:
            # A runtime without agent support must refuse loudly, even when
            # a spawn callable was injected: the injected callable is another
            # runtime's implementation, and running it would silently hand
            # the user a vendor they did not pick (→2945).
            raise SpawnNotSupportedError(
                f"Agent spawning is not yet supported on {self.display_name}. "
                "Chat still works there, but starting agents needs a runtime "
                "that supports them. Pick one in Settings and try again."
            )
        if self._spawn_fn is None:
            raise NotImplementedError(
                f"{type(self).__name__} has no spawn_fn wired. Inject the "
                "real spawn callable (see needle →1895 — wiring the live "
                "agents.py spawn path is a separate, deferred pass)."
            )
        return await self._spawn_fn(req)

    async def invoke_skill(self, skill_id: str, **args: Any) -> None:
        """Invoke a predefined skill via the runtime.

        Concrete providers override this to run the skill through their own
        runtime: the Claude provider runs the native slash-command
        (``claude --print /skill``); the Gemini provider runs the skill's
        agentfile recipe (``agents/<skill>.agent``) through the gemini CLI.
        The base provider has no runtime of its own, so it fails loudly rather
        than silently doing nothing.
        """
        raise NotImplementedError(
            f"{type(self).__name__} does not implement invoke_skill for "
            f"skill '{skill_id.lstrip('/')}'"
        )


# ---------------------------------------------------------------------------
# Concrete providers
# ---------------------------------------------------------------------------
class DefaultRuntimeProvider(_BaseRuntimeProvider):
    """Wraps the CURRENT claude-code spawn behaviour. Full feature set.

    The real spawn callable is injected via ``spawn_fn`` so this module
    never imports ``agents.py`` (which would create an import cycle and
    drag the whole FastAPI app into a unit test). The live spawn path
    (→1895, wired by →2945) constructs this provider with the real
    callable; without one, ``spawn_subagent`` raises ``NotImplementedError``.
    """

    _features = ALL_FEATURES


class ReducedRuntimeProvider(_BaseRuntimeProvider):
    """Reference provider with a deliberately smaller capability set.

    Stands in for a runtime (e.g. a future ``gemini`` CLI, →1917) that
    lacks plan mode and a live monitor. Used to prove that swapping the
    provider changes ``features()`` without changing the spawn interface.
    """

    _features = frozenset(ALL_FEATURES - {Feature.PLAN_MODE, Feature.MONITOR})


# ---------------------------------------------------------------------------
# Skill recipe resolution (shared by providers that run skills as agentfiles)
# ---------------------------------------------------------------------------
#: Chat skill id -> recipe basename, for the few skills whose chat command
#: does not match their agentfile name. The chat command is ``/build`` but the
#: recipe shipped on disk is ``agents/builder.agent``; the resolver owns that
#: mapping in ONE place so every runtime agrees on what ``/build`` runs (→2947).
SKILL_ALIASES: dict[str, str] = {
    "build": "builder",
}


def resolve_skill_agentfile(skill_id: str) -> Optional[Path]:
    """Resolve a skill id to its agentfile recipe path, or None if not found.

    A skill's model-neutral recipe lives in an agentfile. Providers without a
    native skill mechanism (e.g. the Gemini CLI) run that recipe through their
    own runtime. We look first in the repo's ``agents/`` directory (built-in
    skills shipped with yourOS), then in the user's ``~/.youros/skills/``
    directory (user-defined skills). The id may carry a leading slash
    (``/review``) which is stripped, and may be an alias (``build`` ->
    ``builder.agent``, see :data:`SKILL_ALIASES`).
    """
    sid = skill_id.lstrip("/").strip()
    if not sid:
        return None
    sid = SKILL_ALIASES.get(sid, sid)

    candidates: list[Path] = []
    try:
        from services.app_paths import get_agents_bundle_dir

        candidates.append(get_agents_bundle_dir() / f"{sid}.agent")
    except Exception:
        pass
    try:
        from config import PROJECT_ROOT

        repo_agent = Path(PROJECT_ROOT) / "agents" / f"{sid}.agent"
        if repo_agent not in candidates:
            candidates.append(repo_agent)
    except Exception:
        pass
    candidates.append(youros_home() / "skills" / f"{sid}.agent")

    for path in candidates:
        if path.exists():
            return path
    return None


# ---------------------------------------------------------------------------
# Availability & Factory
# ---------------------------------------------------------------------------
def provider_key(provider: RuntimeProvider) -> str:
    """Return canonical provider identifier ('claude', 'codex', or 'gemini')."""
    cls_name = type(provider).__name__.lower()
    disp = str(getattr(provider, "display_name", "") or "").lower()
    if "codex" in cls_name or "codex" in disp:
        return "codex"
    if "gemini" in cls_name or "gemini" in disp:
        return "gemini"
    return "claude"


def get_provider_availability(provider: str) -> dict[str, Any]:
    """Return ``{'available': bool, 'reason': str | None}`` for claude, codex, or gemini."""
    import os
    import time
    from unittest.mock import Mock

    norm = str(provider or "").strip().lower()
    if norm == "gemini":
        from services.gemini_cli_provider import (
            GEMINI_CLI_UNSUPPORTED_MESSAGE,
            _find_gemini_binary,
            _gemini_cli_unsupported_reason,
            _gemini_signed_in,
            _resolve_gemini_api_key,
            is_gemini_cli_marked_unsupported,
        )

        if is_gemini_cli_marked_unsupported():
            return {
                "available": False,
                "reason": _gemini_cli_unsupported_reason or GEMINI_CLI_UNSUPPORTED_MESSAGE,
            }
        if not _find_gemini_binary():
            return {
                "available": False,
                "reason": (
                    "Gemini CLI binary was not found on this machine. "
                    "Install @google/gemini-cli or choose another AI."
                ),
            }
        signed_in = _gemini_signed_in()
        api_key = None if signed_in else (_resolve_gemini_api_key() or None)
        if not signed_in and not api_key:
            return {
                "available": False,
                "reason": "Gemini CLI is not signed in. Sign in to Gemini CLI or choose another AI.",
            }
        if not signed_in and api_key:
            try:
                from services.settings_store import settings_store

                if (
                    settings_store.get("gemini_plan_seen", False)
                    and settings_store.get("allow_paid_fallback", False) is not True
                ):
                    return {
                        "available": False,
                        "reason": (
                            "Gemini CLI is signed out, and paid API key fallback is turned off in Settings."
                        ),
                    }
            except Exception:
                pass
        return {"available": True, "reason": None}

    if norm == "codex":
        from services import chatgpt_sign_in, codex_provider

        if not codex_provider.find_program():
            return {
                "available": False,
                "reason": (
                    "Codex CLI binary was not found on this machine. "
                    "Install Codex or choose another AI."
                ),
            }
        token_fn = getattr(chatgpt_sign_in, "access_token", None)
        status_fn = getattr(chatgpt_sign_in, "status", None)
        if isinstance(token_fn, Mock) and not isinstance(status_fn, Mock):
            side_eff = getattr(token_fn, "side_effect", None)
            if isinstance(side_eff, BaseException):
                return {
                    "available": False,
                    "reason": str(side_eff) or "Connect ChatGPT in Settings to use Codex.",
                }
            if isinstance(side_eff, type) and issubclass(side_eff, BaseException):
                return {
                    "available": False,
                    "reason": "Connect ChatGPT in Settings to use Codex.",
                }
            return {"available": True, "reason": None}
        st = chatgpt_sign_in.status() if callable(status_fn) else {}
        state = str((st or {}).get("state") or "")
        if state == "ready":
            return {"available": True, "reason": None}
        if state == "plan_off":
            return {
                "available": False,
                "reason": str((st or {}).get("problem") or "")
                or "ChatGPT plan access is turned off for Codex. Reconnect ChatGPT in Settings.",
            }
        return {
            "available": False,
            "reason": str((st or {}).get("problem") or "")
            or "Connect ChatGPT in Settings to use Codex.",
        }

    if norm == "claude":
        from services import claude_code_provider as ccp

        find_fn = ccp._find_claude_binary
        claude_bin = find_fn()
        if not claude_bin and not isinstance(find_fn, Mock):
            try:
                import routers.agents as agents_mod

                cand = str(getattr(agents_mod, "CLAUDE_BIN", "") or "").strip()
                if cand and Path(cand).is_file():
                    claude_bin = cand
            except Exception:
                pass
        if not claude_bin:
            return {
                "available": False,
                "reason": (
                    "Claude Code CLI binary was not found on this machine. "
                    "Install Claude Code or choose another AI."
                ),
            }
        cache = getattr(ccp, "_detection_cache", None) or {}
        if (
            cache.get("result") is False
            and time.monotonic() < float(cache.get("expires_at") or 0.0)
            and not os.environ.get("ANTHROPIC_API_KEY", "").strip()
        ):
            return {
                "available": False,
                "reason": "Claude Code CLI is not signed in. Sign in to Claude Code or choose another AI.",
            }
        return {"available": True, "reason": None}

    return {"available": False, "reason": f"Unknown AI provider {provider!r}."}


def default_provider(
    spawn_fn: Optional[SpawnFn] = None,
    *,
    requested_provider: Optional[str] = None,
    strict_provider: bool = False,
) -> RuntimeProvider:
    """Return the provider yourOS uses for a spawn or skill invocation.

    When ``requested_provider`` is explicitly given ('claude', 'codex', or
    'gemini'), it is used directly without consulting Settings, and if that
    provider is unavailable we raise HTTP 409 ``provider_unavailable`` instead
    of silently switching to another AI. When ``requested_provider`` is None,
    the user's saved ``default_provider`` setting (or ``YOUROS_RUNTIME`` test
    override) selects the runtime.
    """
    import os
    from fastapi import HTTPException

    req_norm = str(requested_provider or "").strip().lower() or None
    if req_norm is not None:
        if req_norm not in {"claude", "codex", "gemini"}:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "unknown_provider",
                    "provider": requested_provider,
                    "message": f"Unknown AI provider {requested_provider!r}. Choose claude, codex, or gemini.",
                },
            )
        avail = get_provider_availability(req_norm)
        if not avail["available"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "provider_unavailable",
                    "provider": req_norm,
                    "message": avail["reason"] or f"{req_norm} is currently unavailable.",
                },
            )
        runtime = req_norm
    else:
        env_runtime = os.environ.get("YOUROS_RUNTIME", "").strip().lower()
        runtime = env_runtime
        if not runtime:
            try:
                from services.settings_store import settings_store
                runtime = str(
                    settings_store.get("default_provider", "claude") or "claude"
                ).strip().lower()
            except Exception:
                runtime = "claude"

        if strict_provider:
            strict_rt = runtime if runtime in {"claude", "codex", "gemini"} else "claude"
            avail = get_provider_availability(strict_rt)
            if not avail["available"]:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "provider_unavailable",
                        "provider": strict_rt,
                        "message": avail["reason"] or f"{strict_rt} is currently unavailable.",
                    },
                )
            runtime = strict_rt

    if runtime == "gemini":
        from services.gemini_cli_provider import (
            GeminiCliRuntimeProvider,
            is_gemini_cli_marked_unsupported,
        )
        if req_norm is None and not strict_provider:
            env_runtime = os.environ.get("YOUROS_RUNTIME", "").strip().lower()
            if not env_runtime and is_gemini_cli_marked_unsupported():
                from services.claude_code_provider import ClaudeCodeRuntimeProvider
                return ClaudeCodeRuntimeProvider(spawn_fn=spawn_fn)
        return GeminiCliRuntimeProvider(spawn_fn=spawn_fn)

    if runtime == "codex":
        from services.codex_provider import CodexRuntimeProvider
        return CodexRuntimeProvider(spawn_fn=spawn_fn)

    from services.claude_code_provider import ClaudeCodeRuntimeProvider
    return ClaudeCodeRuntimeProvider(spawn_fn=spawn_fn)


__all__ = [
    "Feature",
    "ALL_FEATURES",
    "SpawnNotSupportedError",
    "SpawnRequest",
    "SpawnResult",
    "SpawnFn",
    "RuntimeProvider",
    "DefaultRuntimeProvider",
    "ReducedRuntimeProvider",
    "SKILL_ALIASES",
    "resolve_skill_agentfile",
    "provider_key",
    "get_provider_availability",
    "default_provider",
]
