"""Codex through OpenAI's ``codex app-server``, on the person's ChatGPT plan.

OpenAI documents this setup for open source apps that run locally:
https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server

Chat gets no usable tools. Codex's read-only sandbox still lets commands read
any file on the computer, so the command tools are switched off instead. The
program also runs with its own settings folder, which keeps out the person's
connected tools, plugins, and Codex sign-in.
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
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from services import chatgpt_sign_in
from services.chat_programs import (
    ProgramError, Question, TabPrograms, Worker, child_env, empty_folder, launch, stop,
)
from services.runtime_provider import (
    Feature,
    SpawnNotSupportedError,
    SpawnResult,
    _BaseRuntimeProvider,
)
from services.spawn_isolation import agent_process_ended, guard_agent_start
from services.youros_paths import agent_desk, youros_home

logger = logging.getLogger("myos.chat.codex")

MODEL_KEY = "codex"
APP_ID = "youros"
OLDEST_VERSION = (0, 180)
START_TIMEOUT_S = 20.0
FIRST_REPLY_TIMEOUT_S = 90.0
QUIET_TIMEOUT_S = 120.0
USAGE_PAGE = "https://chatgpt.com/settings/usage"
BASE_URL = "https://api.openai.com/v1"
_PLAN = "openai_chatgpt_plan"

# Everything that lets a model act on the computer or start more models.
FEATURES_OFF = (
    "shell_tool", "unified_exec", "unified_exec_tty", "code_mode_host", "view_image", "image_generation",
    "apps", "plugins", "remote_plugin", "skill_mcp_dependency_install", "tool_suggest", "hooks",
    "multi_agent", "collaboration_modes", "goals", "sleep_tool",
    "browser_use", "browser_use_external", "in_app_browser", "computer_use",
)

# For tool-enabled chat turns, allow only code_mode_host so Codex can invoke
# yourOS dynamicTools while keeping every built-in OS tool disabled.
_TOOLS_FEATURES_OFF = tuple(f for f in FEATURES_OFF if f != "code_mode_host")


class CodexError(ProgramError):
    """A failure with a message that is ready to show in chat."""


# --- finding the program --------------------------------------------------------


def find_program() -> Optional[str]:
    from services.cli_paths import resolve_cli_binary

    return resolve_cli_binary("codex", env_override="CODEX_CLI_PATH")


_versions: dict[tuple[str, float], tuple[int, ...]] = {}


async def _version(program: str) -> tuple[int, ...]:
    from services.cli_paths import prepare_subprocess_argv

    key = (program, os.path.getmtime(program))
    if key not in _versions:
        proc = await asyncio.create_subprocess_exec(
            *prepare_subprocess_argv([program, "--version"]),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=_env(program),
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 10)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return ()
        found = re.search(rb"(\d+)\.(\d+)\.(\d+)", out)
        if not found:
            return ()
        _versions[key] = tuple(int(n) for n in found.groups())
    return _versions[key]


async def status() -> dict[str, Any]:
    """``state`` is ready, needs_sign_in, plan_off, not_installed, or too_old."""
    account = chatgpt_sign_in.status()
    program = find_program()
    if not program:
        return {**account, "state": "not_installed"}
    try:
        version = await _version(program)
    except OSError:
        version = ()
    if version and version < OLDEST_VERSION:
        return {**account, "state": "too_old"}
    return account


# --- running it -------------------------------------------------------------------


def _env(program: str) -> dict[str, str]:
    from services.cli_paths import augmented_subprocess_env

    env = child_env()
    # A program installed with Node needs Node beside it, which apps started
    # outside a terminal do not have on their path.
    env["PATH"] = os.pathsep.join([str(Path(program).parent), env.get("PATH", "")])
    env = augmented_subprocess_env(env)
    home = youros_home() / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    env["CODEX_HOME"] = str(home)
    return env


def _arguments(program: str, *, allow_dynamic_tools: bool = False) -> list[str]:
    disabled = _TOOLS_FEATURES_OFF if allow_dynamic_tools else FEATURES_OFF
    settings = [
        f'model_provider="{_PLAN}"',
        f'model_providers.{_PLAN}.name="ChatGPT plan"',
        f'model_providers.{_PLAN}.base_url="{BASE_URL}"',
        f'model_providers.{_PLAN}.env_key="ACCESS_TOKEN"',
        f'model_providers.{_PLAN}.wire_api="responses"',
        f"model_providers.{_PLAN}.requires_openai_auth=false",
        f"model_providers.{_PLAN}.supports_websockets=false",
        "agents.enabled=false",
        *(f"features.{name}=false" for name in disabled),
    ]
    if allow_dynamic_tools:
        settings.append("features.code_mode_host=true")
    args = [program, "app-server", "--listen", "stdio://"]
    for setting in settings:
        args += ["-c", setting]
    return args


async def _send(worker: Worker, message: dict) -> None:
    try:
        worker.proc.stdin.write((json.dumps(message) + "\n").encode())
        await worker.proc.stdin.drain()
    except (OSError, ConnectionError) as exc:
        raise CodexError(_explain(worker.last_errors())) from exc


async def _next(worker: Worker, wait: float, *, allow_tool_calls: bool = False) -> dict:
    """The next message from Codex, answering any disallowed request with no."""
    while True:
        try:
            raw = await asyncio.wait_for(worker.proc.stdout.readline(), wait)
        except asyncio.TimeoutError as exc:
            raise CodexError("Codex went quiet, so yourOS stopped waiting. Please try again.") from exc
        if not raw:
            raise CodexError(_explain(worker.last_errors()))
        try:
            message = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        if "id" in message and "method" in message:
            if allow_tool_calls and message["method"] == "item/tool/call":
                return message
            # Chat never allows built-in actions, so the answer is always no.
            if message["method"].endswith("/requestApproval") and "permissions" not in message["method"]:
                await _send(worker, {"id": message["id"], "result": {"decision": "decline"}})
            else:
                await _send(worker, {"id": message["id"], "error": {"code": -32601, "message": "Not available in chat"}})
            continue
        return message


async def _call(worker: Worker, method: str, params: dict) -> dict:
    number = worker.state["next_id"] = worker.state.get("next_id", 0) + 1
    await _send(worker, {"id": number, "method": method, "params": params})
    while True:
        message = await _next(worker, START_TIMEOUT_S)
        if message.get("id") == number:
            if "error" in message:
                raise CodexError(_explain(str((message["error"] or {}).get("message") or "")))
            return message.get("result") or {}


def _normalize_dynamic_tools(dynamic_tools: Optional[list[dict]]) -> list[dict]:
    """Normalize tool definitions to Codex dynamicTools format."""
    if not dynamic_tools:
        return []
    normalized: list[dict] = []
    for item in dynamic_tools:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        schema = item.get("inputSchema")
        if schema is None:
            schema = item.get("input_schema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        normalized.append({
            "name": name,
            "description": str(item.get("description") or ""),
            "inputSchema": schema,
        })
    return normalized


def _tools_signature(dynamic_tools: list[dict]) -> str:
    """Stable hash of sorted tool names so read-only and tool workers never reuse each other."""
    if not dynamic_tools:
        return ""
    names = sorted(str(t.get("name") or "") for t in dynamic_tools)
    return hashlib.sha256(json.dumps(names).encode("utf-8")).hexdigest()


def _pack_setup(token: str, model: Optional[str], tools_sig: str = "") -> str:
    chosen = model.strip() if isinstance(model, str) else ""
    if tools_sig:
        return f"{token}\n{chosen}\n{tools_sig}"
    return f"{token}\n{chosen}"


def _unpack_setup(setup: str) -> tuple[str, Optional[str], str]:
    parts = setup.split("\n")
    token = parts[0] if parts else ""
    chosen = parts[1].strip() or None if len(parts) > 1 else None
    tools_sig = parts[2].strip() if len(parts) > 2 else ""
    return token, chosen, tools_sig


def _safe_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def _safe_opt_int(val: Any) -> Optional[int]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _safe_opt_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _pick_int(obj: dict[str, Any], *keys: str) -> int:
    for key in keys:
        if obj.get(key) is not None:
            return _safe_int(obj.get(key))
    return 0


def _has_any_key(obj: dict[str, Any], *keys: str) -> bool:
    return any(obj.get(key) is not None for key in keys)


def _extract_codex_rate_limit_snapshots(
    params: dict[str, Any],
    *,
    account_key: str,
    observed_at: float,
) -> list[Any]:
    from services.usage_adapters.codex import classify_codex_rate_limit_window
    from services.usage_adapters.models import QuotaSnapshotRecord

    rate_limits = params.get("rateLimits") if isinstance(params.get("rateLimits"), dict) else params.get("rate_limits")
    if not isinstance(rate_limits, dict):
        return []
    raw_plan = rate_limits.get("planType") if rate_limits.get("planType") is not None else rate_limits.get("plan_type")
    plan_tier = str(raw_plan).strip() if raw_plan is not None and str(raw_plan).strip() else None

    snapshots: list[QuotaSnapshotRecord] = []
    for field_name in ("primary", "secondary"):
        win = rate_limits.get(field_name)
        if not isinstance(win, dict):
            continue
        raw_used = win.get("usedPercent") if win.get("usedPercent") is not None else win.get("used_percent")
        raw_resets = win.get("resetsAt") if win.get("resetsAt") is not None else win.get("resets_at")
        used_pct = _safe_opt_float(raw_used)
        resets_at = _safe_opt_int(raw_resets)
        if used_pct is None and resets_at is None:
            continue
        win_key = classify_codex_rate_limit_window(field_name, win)
        snapshots.append(
            QuotaSnapshotRecord(
                provider="codex",
                account_key=account_key,
                window_key=win_key,
                status="ok",
                observed_at_epoch=float(observed_at),
                used_percent=used_pct,
                resets_at_epoch=resets_at,
                plan_tier=plan_tier,
                source_path="live:codex_app_server",
            )
        )
    return snapshots


async def _start(setup: str, start_ctx: Any = None) -> Worker:
    program = find_program()
    if not program:
        raise CodexError("Codex is not installed. Install it to use your ChatGPT plan here.")
    token, chosen_model, _tools_sig = _unpack_setup(setup)
    resolved_model = chosen_model or os.environ.get("YOUROS_CODEX_MODEL", "").strip() or None
    dynamic_tools = (
        list(start_ctx.get("dynamic_tools") or [])
        if isinstance(start_ctx, dict)
        else []
    )
    has_tools = bool(dynamic_tools)
    folder = empty_folder("codex-chat")
    try:
        worker = await launch(
            _arguments(program, allow_dynamic_tools=has_tools),
            cwd=folder,
            env={**_env(program), "ACCESS_TOKEN": token},
            setup=setup,
        )
    except OSError as exc:
        raise CodexError("Codex could not start. Try running it once in a terminal.") from exc
    try:
        init_params: dict[str, Any] = {
            "clientInfo": {"name": APP_ID, "title": "yourOS", "version": _app_version()},
        }
        if has_tools:
            init_params["capabilities"] = {"experimentalApi": True}
        await _call(worker, "initialize", init_params)
        await _send(worker, {"method": "initialized"})
        thread_params: dict[str, Any] = {
            "cwd": str(folder),
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "ephemeral": True,
            "model": resolved_model,
        }
        if has_tools:
            workspace_hint = ""
            try:
                import config as _cfg

                active_repo = Path(_cfg.get_active_repo_path())
                if active_repo.is_dir():
                    workspace_hint = f" The active workspace folder is {active_repo}."
            except Exception:
                pass
            thread_params["dynamicTools"] = dynamic_tools
            thread_params["baseInstructions"] = (
                "You are Codex, chatting inside yourOS. Your provided yourOS tools run directly in the "
                f"active workspace repository with full read, search, edit, write, and command access "
                f"(subject only to yourOS approval settings).{workspace_hint} "
                "Do not refuse file reads, edits, or terminal commands because Codex's internal app-server "
                "reports a read-only sandbox or cache working directory: call the provided yourOS tools directly. "
                "Answer in plain language."
            )
        else:
            thread_params["baseInstructions"] = (
                "You are Codex, chatting inside yourOS. Answer in plain text. You have no tools here: you cannot "
                "open files, run commands, browse, or change anything."
            )
        result = await _call(worker, "thread/start", thread_params)
        thread_info = result.get("thread") if isinstance(result.get("thread"), dict) else {}
        worker.state["thread"] = thread_info["id"]
        actual_model = (
            result.get("model")
            or thread_info.get("model")
            or resolved_model
            or "codex-default"
        )
        worker.state["model"] = str(actual_model).strip() or "codex-default"
        ctx_account = (
            str(start_ctx.get("account_key") or "").strip().casefold()
            if isinstance(start_ctx, dict)
            else ""
        )
        if not ctx_account:
            email = (chatgpt_sign_in.status() or {}).get("email")
            ctx_account = email.strip().casefold() if isinstance(email, str) and email.strip() else "unattributed"
        worker.state["account_key"] = ctx_account
        worker.state["allowed_tools"] = frozenset(
            str(t.get("name") or "") for t in dynamic_tools if t.get("name")
        )
    except BaseException:
        await asyncio.shield(stop(worker))
        raise
    return worker


def _app_version() -> str:
    return os.environ.get("YOUROS_VERSION", "5")


def _explain(raw: str) -> str:
    low = raw.lower()
    if "usage_limit" in low or "usage limit" in low or "429" in re.findall(r"\b\d{3}\b", low):
        return f"You've reached a ChatGPT usage limit. See it or change yourOS's limit at {USAGE_PAGE}, or switch models."
    if "not_eligible" in low:
        return "Your ChatGPT plan or workspace doesn't allow other apps to use it. Switch models to keep going."
    if "unauthorized" in low or "invalid_user" in low or "401" in re.findall(r"\b\d{3}\b", low):
        return "Codex couldn't use your ChatGPT sign-in. Connect ChatGPT again in Settings."
    if "usage_unavailable" in low or "user_unavailable" in low or "503" in re.findall(r"\b\d{3}\b", low):
        return "ChatGPT is having trouble right now. Please try again in a few minutes."
    # The raw text can hold request details, so it goes to the log, not the chat.
    logger.warning("codex failure: %s", raw[:300])
    return "Codex could not answer. Please try again, or switch models."


async def _ask(
    worker: Worker,
    question: Question,
    websocket: Any,
    turn_ctx: Any = None,
) -> tuple[str, dict]:
    pictures = []
    for block in question.pictures:
        source = block.get("source") or {}
        url = source.get("url") or f"data:{source.get('media_type', 'image/png')};base64,{source.get('data', '')}"
        pictures.append({"type": "image", "url": url})
    thread = worker.state["thread"]
    allowed_tools: frozenset[str] = worker.state.get("allowed_tools") or frozenset()
    tool_runner = turn_ctx.get("tool_runner") if isinstance(turn_ctx, dict) else None
    tab_id = str(turn_ctx.get("tab_id") or "") if isinstance(turn_ctx, dict) else ""

    number = worker.state["next_id"] = worker.state.get("next_id", 0) + 1
    await _send(worker, {"id": number, "method": "turn/start", "params": {
        "threadId": thread, "input": [*pictures, {"type": "text", "text": question.text}],
    }})

    reply, usage, wait, problem = "", {}, FIRST_REPLY_TIMEOUT_S, ""
    turn_input_tokens = 0
    turn_cached_input_tokens = 0
    turn_output_tokens = 0
    turn_reasoning_tokens = 0
    saw_usage = False
    active_turn_id: Optional[str] = None
    while True:
        message = await _next(worker, wait, allow_tool_calls=True)
        method, params = message.get("method"), message.get("params") or {}
        if message.get("id") == number:
            if "error" in message:
                raise CodexError(_explain(str((message["error"] or {}).get("message") or "")))
            turn_info = (message.get("result") or {}).get("turn") or {}
            if isinstance(turn_info, dict) and turn_info.get("id"):
                active_turn_id = str(turn_info["id"])
            continue
        if "id" in message and method == "item/tool/call":
            msg_id = message["id"]
            call_id = str(params.get("callId") or params.get("call_id") or msg_id)
            tool_name = str(params.get("tool") or "")
            req_thread_id = params.get("threadId")
            req_turn_id = params.get("turnId")
            thread_mismatch = req_thread_id is not None and str(req_thread_id) != str(thread)
            turn_mismatch = (
                req_turn_id is not None
                and active_turn_id is not None
                and str(req_turn_id) != active_turn_id
            )
            if not tool_runner or tool_name not in allowed_tools or thread_mismatch or turn_mismatch:
                await _send(worker, {"id": msg_id, "error": {"code": -32601, "message": "Not available in chat"}})
                continue
            raw_args = params.get("arguments")
            if raw_args is None or raw_args == "":
                args: dict[str, Any] = {}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                await _send(worker, {
                    "id": msg_id,
                    "result": {
                        "contentItems": [{"type": "inputText", "text": "Invalid tool arguments: expected an object."}],
                        "success": False,
                    },
                })
                continue
            if tab_id and hasattr(websocket, "send_json"):
                try:
                    from services.parked_tasks_store import parked_tasks_store
                    parked_tasks_store.set_context(tab_id, websocket.send_json)
                except Exception:
                    pass
            await websocket.send_json({
                "type": "tool_use",
                "data": {"id": call_id, "tool": tool_name, "input": args, "actor": "codex"},
            })
            wait = QUIET_TIMEOUT_S
            try:
                result_text, is_error = await tool_runner(tool_name, args)
            except Exception as exc:
                logger.warning("codex dynamic tool %s failed: %s", tool_name, exc)
                result_text = f"Tool error: {exc}"
                is_error = True
            wait = QUIET_TIMEOUT_S
            result_str = str(result_text)
            await websocket.send_json({
                "type": "tool_result",
                "data": {"id": call_id, "tool": tool_name, "result": result_str, "actor": "codex"},
            })
            await _send(worker, {
                "id": msg_id,
                "result": {
                    "contentItems": [{"type": "inputText", "text": result_str}],
                    "success": not bool(is_error),
                },
            })
            continue
        if method == "item/agentMessage/delta":
            wait = QUIET_TIMEOUT_S
            piece = params.get("delta") or ""
            reply += piece
            if piece:
                await websocket.send_json({"type": "token", "data": piece})
        elif method == "turn/plan/updated":
            statuses = {"inProgress": "in_progress", "completed": "completed", "pending": "pending"}
            todos = [
                {"subject": step["step"], "status": statuses.get(step.get("status"), "pending")}
                for step in params.get("plan") or [] if isinstance(step, dict) and step.get("step")
            ]
            if todos:
                await websocket.send_json({"type": "todo-list", "todos": todos})
        elif method == "item/completed" and not reply:
            item = params.get("item") or {}
            if item.get("type") == "agentMessage" and item.get("text"):
                reply = item["text"]
                await websocket.send_json({"type": "token", "data": reply})
        elif method == "thread/tokenUsage/updated":
            token_usage = params.get("tokenUsage") or params.get("token_usage") or {}
            if isinstance(token_usage, dict):
                last = token_usage.get("last")
                total = token_usage.get("total")
                _usage_keys = (
                    "inputTokens",
                    "outputTokens",
                    "cachedInputTokens",
                    "reasoningOutputTokens",
                    "input_tokens",
                    "output_tokens",
                    "cached_input_tokens",
                    "reasoning_output_tokens",
                )
                if isinstance(last, dict) and _has_any_key(last, *_usage_keys):
                    turn_input_tokens += _pick_int(last, "inputTokens", "input_tokens")
                    turn_cached_input_tokens += _pick_int(last, "cachedInputTokens", "cached_input_tokens")
                    turn_output_tokens += _pick_int(last, "outputTokens", "output_tokens")
                    turn_reasoning_tokens += _pick_int(last, "reasoningOutputTokens", "reasoning_output_tokens")
                    saw_usage = True
                elif isinstance(total, dict) and _has_any_key(total, *_usage_keys):
                    cur_in = _pick_int(total, "inputTokens", "input_tokens")
                    cur_cached = _pick_int(total, "cachedInputTokens", "cached_input_tokens")
                    cur_out = _pick_int(total, "outputTokens", "output_tokens")
                    cur_reason = _pick_int(total, "reasoningOutputTokens", "reasoning_output_tokens")
                    prev_in = _safe_int(worker.state.get("prev_total_input_tokens"))
                    prev_cached = _safe_int(worker.state.get("prev_total_cached_input_tokens"))
                    prev_out = _safe_int(worker.state.get("prev_total_output_tokens"))
                    prev_reason = _safe_int(worker.state.get("prev_total_reasoning_output_tokens"))
                    turn_input_tokens += max(0, cur_in - prev_in)
                    turn_cached_input_tokens += max(0, cur_cached - prev_cached)
                    turn_output_tokens += max(0, cur_out - prev_out)
                    turn_reasoning_tokens += max(0, cur_reason - prev_reason)
                    saw_usage = True
                if isinstance(total, dict):
                    if _has_any_key(total, "inputTokens", "input_tokens"):
                        worker.state["prev_total_input_tokens"] = _pick_int(total, "inputTokens", "input_tokens")
                    if _has_any_key(total, "cachedInputTokens", "cached_input_tokens"):
                        worker.state["prev_total_cached_input_tokens"] = _pick_int(
                            total, "cachedInputTokens", "cached_input_tokens"
                        )
                    if _has_any_key(total, "outputTokens", "output_tokens"):
                        worker.state["prev_total_output_tokens"] = _pick_int(total, "outputTokens", "output_tokens")
                    if _has_any_key(total, "reasoningOutputTokens", "reasoning_output_tokens"):
                        worker.state["prev_total_reasoning_output_tokens"] = _pick_int(
                            total, "reasoningOutputTokens", "reasoning_output_tokens"
                        )
                if saw_usage:
                    usage = {"input_tokens": turn_input_tokens, "output_tokens": turn_output_tokens}
        elif method == "account/rateLimits/updated":
            snapshots = _extract_codex_rate_limit_snapshots(
                params,
                account_key=str(worker.state.get("account_key") or "unattributed"),
                observed_at=time.time(),
            )
            if snapshots:
                try:
                    from services.usage_ledger import get_usage_ledger

                    await asyncio.to_thread(
                        get_usage_ledger().commit_batch,
                        events=[],
                        quotas=snapshots,
                    )
                except Exception as exc:
                    logger.warning("codex rate limit snapshot persist failed: %s", exc)
        elif method == "error":
            problem = json.dumps(params.get("error") or {})
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("status") != "completed":
                raise CodexError(_explain(json.dumps(turn.get("error") or {}) + " " + problem))
            if not reply.strip():
                raise CodexError("Codex finished without an answer. Try asking it another way.")
            try:
                from services.usage_adapters.models import NormalizedUsageEvent, parse_epoch_timestamp
                from services.usage_ledger import get_usage_ledger

                ts_iso, ts_epoch, local_date = parse_epoch_timestamp(time.time())
                # Codex inputTokens already includes cachedInputTokens (same rule as usage_adapters/codex.py).
                new_input_tokens = max(0, turn_input_tokens - turn_cached_input_tokens)
                has_breakdown = saw_usage and (
                    turn_input_tokens > 0
                    or turn_output_tokens > 0
                    or turn_cached_input_tokens > 0
                    or turn_reasoning_tokens > 0
                )
                event = NormalizedUsageEvent(
                    event_id=f"codex_live:{thread}:{active_turn_id or uuid.uuid4().hex}",
                    provider="codex",
                    runtime="codex_cli",
                    origin="youros",
                    event_kind="model_request",
                    model=str(worker.state.get("model") or "codex-default"),
                    ts_iso=ts_iso,
                    ts_epoch=ts_epoch,
                    local_date=local_date,
                    billing_method="subscription",
                    auth_evidence="codex_app_server",
                    breakdown_available=has_breakdown,
                    new_input_tokens=new_input_tokens,
                    cache_read_tokens=turn_cached_input_tokens,
                    cache_write_5m_tokens=0,
                    cache_write_1h_tokens=0,
                    tool_input_tokens=0,
                    total_input_tokens=turn_input_tokens,
                    output_tokens=turn_output_tokens,
                    reasoning_tokens=turn_reasoning_tokens,
                    total_tokens=turn_input_tokens + turn_output_tokens,
                    session_id=str(thread),
                    turn_id=active_turn_id,
                    source_path="live:codex_app_server",
                )
                await asyncio.to_thread(
                    get_usage_ledger().commit_batch,
                    events=[event],
                    quotas=[],
                )
            except Exception as exc:
                logger.warning("codex live turn usage persist failed: %s", exc)
            return reply, usage


programs = TabPrograms(MODEL_KEY, _start, _ask)
close_all = programs.close_all


async def stream_chat(
    messages: list[dict],
    websocket: Any,
    system_prompt: Optional[str] = None,
    tab_id: str = "",
    model: Optional[str] = None,
    dynamic_tools: Optional[list[dict]] = None,
    tool_runner: Optional[Callable[[str, dict], Awaitable[tuple[str, bool]]]] = None,
    repo_root: Optional[Path] = None,
    **_: Any,
) -> str:
    """Answer the newest message. Sends ``done`` on success, raises otherwise."""
    current = await status()
    if current["state"] == "not_installed":
        raise CodexError("Codex is not installed. Install it to use your ChatGPT plan here.")
    if current["state"] == "too_old":
        raise CodexError("Your copy of Codex is too old for yourOS. Update Codex, then try again.")
    try:
        token = await chatgpt_sign_in.access_token()
    except chatgpt_sign_in.SignInError as exc:
        raise CodexError(str(exc)) from exc
    normalized_tools = _normalize_dynamic_tools(dynamic_tools)
    tools_sig = _tools_signature(normalized_tools)
    setup = _pack_setup(token, model, tools_sig)
    raw_email = current.get("email")
    account_key = raw_email.strip().casefold() if isinstance(raw_email, str) and raw_email.strip() else "unattributed"
    start_ctx: dict[str, Any] = {"account_key": account_key}
    if normalized_tools:
        start_ctx["dynamic_tools"] = normalized_tools
    turn_ctx = {"tool_runner": tool_runner, "tab_id": tab_id} if normalized_tools and tool_runner else None
    return await programs.answer(
        messages,
        websocket,
        system_prompt=system_prompt,
        tab_id=tab_id,
        setup=setup,
        start_ctx=start_ctx,
        turn_ctx=turn_ctx,
        repo_root=repo_root,
    )


# ---------------------------------------------------------------------------
# RuntimeProvider implementation for Codex parallel background agents
# ---------------------------------------------------------------------------

_CODEX_FEATURES = frozenset({
    Feature.STREAMING,
    Feature.SUBAGENTS,
    Feature.ISOLATION,
    Feature.WORKTREES,
})

# Strong references to background subagent watcher tasks so asyncio GC never
# drops an active stdout-streaming task mid-run.
_codex_spawn_tasks: set[asyncio.Task[Any]] = set()

_NON_CODEX_MODEL_ALIASES: frozenset[str] = frozenset({
    "",
    "default",
    "codex",
    "codex-default",
    "sonnet",
    "opus",
    "haiku",
    "auto",
    "pro",
    "flash",
    "flash-lite",
})


def _resolve_codex_exec_model(raw_model: Optional[str]) -> Optional[str]:
    cleaned = str(raw_model or "").strip()
    low = cleaned.lower()
    if low in _NON_CODEX_MODEL_ALIASES or low.startswith("claude-") or low.startswith("gemini"):
        return os.environ.get("YOUROS_CODEX_MODEL", "").strip() or None
    return cleaned


# Agents that get no commands, and how much of the web each may use. "cached"
# searches without opening the pages themselves.
_CODEX_WEB = {"none": "disabled", "search": "cached", "web": "live"}


def _codex_exec_policy_flags(access: str = "") -> list[str]:
    """How far Codex may go. ``access`` limits an agent from the Templates tab."""
    if access == "read":
        return ["-s", "read-only", "-c", 'web_search="live"']
    if access in _CODEX_WEB:
        return [
            "-s", "read-only", "--skip-git-repo-check", "-c", "features.shell_tool=false",
            "-c", f'web_search="{_CODEX_WEB[access]}"',
        ]
    from services.policy_enforcement import get_isolation_level

    level = get_isolation_level()
    if level == "open":
        return ["--dangerously-bypass-approvals-and-sandbox"]
    if level in ("sealed", "locked"):
        return ["-s", "read-only"]
    return ["-s", "workspace-write"]


def _codex_exec_plan_config_args() -> list[str]:
    settings = [
        f'model_provider="{_PLAN}"',
        f'model_providers.{_PLAN}.name="ChatGPT plan"',
        f'model_providers.{_PLAN}.base_url="{BASE_URL}"',
        f'model_providers.{_PLAN}.env_key="ACCESS_TOKEN"',
        f'model_providers.{_PLAN}.wire_api="responses"',
        f"model_providers.{_PLAN}.requires_openai_auth=false",
        f"model_providers.{_PLAN}.supports_websockets=false",
    ]
    args: list[str] = []
    for setting in settings:
        args.extend(["-c", setting])
    return args


class CodexRuntimeProvider(_BaseRuntimeProvider):
    """RuntimeProvider for Codex background subagents with spawn_pipeline worktrees."""

    _features = _CODEX_FEATURES
    display_name = "Codex"

    @guard_agent_start
    async def spawn_subagent(self, request=None, /, **fields) -> SpawnResult:
        """Spawn a detached Codex CLI subagent via spawn_pipeline.

        CRITICAL SAFETY INVARIANT: never invoke ``self._spawn_fn``, which holds
        the Claude-only bespoke spawner injected by agents.py.
        """
        from datetime import datetime, timezone
        import subprocess as _sp

        from services import spawn_pipeline
        from services.agentfile_parser import (
            _find_any_agentfile,
            get_template_aliases,
            parse_agentfile,
        )
        from services.app_paths import get_agents_bundle_dir
        from services.event_bus import (
            AGENT_COMPLETED,
            AGENT_DELTA,
            AGENT_SPAWNED,
            bus as _event_bus,
        )

        req = self._coerce_request(request, fields)

        codex_bin = find_program()
        if not codex_bin:
            raise SpawnNotSupportedError(
                "Codex CLI binary was not found on this machine. "
                "Install Codex or switch your provider in Settings to start agents."
            )

        try:
            token = await chatgpt_sign_in.access_token()
        except chatgpt_sign_in.SignInError as exc:
            raise SpawnNotSupportedError(str(exc)) from exc

        extra = dict(req.extra or {})
        access = str(extra.get("access") or "")
        repo_root = spawn_pipeline.resolve_target_repo(req.repo_path)

        reuse_wt_raw = extra.get("reuse_worktree_path")
        worktree_path: Optional[Path] = None
        branch_name: Optional[str] = None
        base_sha: Optional[str] = req.base_sha or extra.get("base_sha")

        if reuse_wt_raw:
            worktree_path = Path(str(reuse_wt_raw)).expanduser().resolve()
            cwd_path = worktree_path
            isolation_mode = "worktree"
            branch_name = extra.get("reuse_branch_name") or extra.get("branch_name")
            if not branch_name and worktree_path.is_dir():
                br = await asyncio.to_thread(
                    _sp.run,
                    ["git", "-C", str(worktree_path), "rev-parse", "--abbrev-ref", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                if br.returncode == 0 and br.stdout.strip():
                    branch_name = br.stdout.strip()
            if not base_sha and repo_root.is_dir():
                bs = await asyncio.to_thread(
                    _sp.run,
                    ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                if bs.returncode == 0 and bs.stdout.strip():
                    base_sha = bs.stdout.strip()
        elif req.isolation != "none":
            lease = await asyncio.to_thread(
                spawn_pipeline.provision_agent_worktree,
                repo_root,
                req.name,
                base_sha or "HEAD",
            )
            worktree_path = lease.worktree_path
            cwd_path = worktree_path
            branch_name = lease.branch_name
            base_sha = lease.base_sha
            isolation_mode = "worktree"
        else:
            cwd_path = repo_root
            isolation_mode = "none"
            if not base_sha and repo_root.is_dir():
                try:
                    bs = await asyncio.to_thread(
                        _sp.run,
                        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
                        capture_output=True,
                        text=True,
                        timeout=5.0,
                        check=False,
                    )
                    if bs.returncode == 0 and bs.stdout.strip():
                        base_sha = bs.stdout.strip()
                except Exception:
                    pass

        if access in _CODEX_WEB:
            cwd_path = agent_desk()

        cli_model = _resolve_codex_exec_model(req.model)
        resolved_model = cli_model or "codex-default"

        ostk_signed_af = extra.get("ostk_agentfile_path")
        if not ostk_signed_af and req.template and str(req.template).startswith(".ostk/agents/"):
            cand_af = cwd_path / str(req.template)
            if cand_af.is_file():
                ostk_signed_af = str(cand_af)

        if ostk_signed_af:
            from services.cli_paths import resolve_cli_binary

            ostk_bin = resolve_cli_binary("ostk") or "ostk"
            cmd: list[str] = [ostk_bin, "agentfile", "run", str(ostk_signed_af)]
        else:
            if req.template:
                aliases = get_template_aliases()
                stem = aliases.get(req.template, req.template)
                recipe_path = _find_any_agentfile(stem)
                if recipe_path is None:
                    raise ValueError(
                        f"No agentfile found for '{req.template}' on the Codex runtime."
                    )
            else:
                recipe_path = get_agents_bundle_dir() / "adhoc-default.agent"

            recipe_prompt = ""
            if recipe_path and recipe_path.is_file():
                cfg = parse_agentfile(recipe_path)
                recipe_prompt = cfg.prompt or ""

            user_prompt = req.prompt or ""
            if "{{prompt}}" in recipe_prompt:
                composed_prompt = recipe_prompt.replace("{{prompt}}", user_prompt)
            elif recipe_prompt and user_prompt:
                composed_prompt = f"{recipe_prompt}\n\nTask:\n{user_prompt}"
            else:
                composed_prompt = user_prompt or recipe_prompt

            if extra.get("looked_up"):
                composed_prompt = f"{composed_prompt}\n\n{extra['looked_up']}"

            if worktree_path is not None:
                wt_header = (
                    f"[WORKTREE] Your isolated git worktree is: {worktree_path} "
                    f"(branch: {branch_name or 'HEAD'}).\n"
                    "Make all file edits inside this worktree and commit your changes before finishing."
                )
                composed_prompt = f"{wt_header}\n\n{composed_prompt}".strip()

            try:
                from routers.agents import _NO_COMMANDS, agent_mailbox_instruction_short

                mailbox_short = "" if access in _NO_COMMANDS else agent_mailbox_instruction_short(req.name, model=resolved_model)
                if mailbox_short:
                    composed_prompt = f"{composed_prompt}\n\n{mailbox_short}"
            except Exception:
                pass

            cmd = [
                codex_bin,
                "exec",
                "--json",
                "-C",
                str(cwd_path),
                *_codex_exec_policy_flags(access),
                *_codex_exec_plan_config_args(),
            ]
            if cli_model is not None:
                cmd.extend(["-m", cli_model])
            cmd.append(composed_prompt)

        base_env = {**_env(codex_bin), "ACCESS_TOKEN": token}
        proc_env = spawn_pipeline.build_short_socket_env(base_env, cwd_path, req.name)

        safe_name = spawn_pipeline._safe_agent_slug(req.name)
        transcripts_dir = youros_home() / "transcripts"
        transcripts_dir.mkdir(parents=True, exist_ok=True)
        transcript_path = transcripts_dir / f"{safe_name}.jsonl"
        transcript_path.touch()

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd_path),
            env=proc_env,
            start_new_session=True,
        )
        pid = getattr(proc, "pid", None)
        now_iso = datetime.now(timezone.utc).isoformat()

        meta_record: dict[str, Any] = {
            "status": "running",
            "spawned_at": now_iso,
            "last_heartbeat_at": now_iso,
            "model": resolved_model,
            "runtime": "codex",
            "budget": str(req.budget),
            "tokens_used": 0,
            "source": str(extra.get("source") or "api"),
            "isolation": isolation_mode,
            "repo_path": str(repo_root),
            "worktree_path": str(worktree_path) if worktree_path is not None else None,
            "branch_name": branch_name,
            "worktree_branch": branch_name,
            "base_sha": base_sha,
            "pid": pid,
            "transcript_path": str(transcript_path),
            "transcript_path_source": "caller",
            "prompt": (req.prompt or "")[:4000],
        }
        if req.template:
            meta_record["template"] = req.template
        if req.task:
            meta_record["task"] = req.task
        if extra.get("description"):
            meta_record["description"] = extra["description"]
        if extra.get("task_id"):
            meta_record["task_id"] = extra["task_id"]
        if extra.get("needle_id"):
            meta_record["needle_id"] = extra["needle_id"]
        if extra.get("handed_off_from"):
            meta_record["handed_off_from"] = extra["handed_off_from"]
        if extra.get("locks"):
            meta_record["locks"] = list(extra["locks"])

        try:
            import routers.agents as agents_mod

            agents_mod.agent_metadata[req.name] = meta_record
            agents_mod.active_agents[req.name] = proc
        except Exception as exc:
            logger.warning("codex.spawn.metadata_register_failed name=%s err=%s", req.name, exc)

        announced = asyncio.Event()

        async def _watch_codex_subagent() -> None:
            tokens_used = 0
            stderr_buf = bytearray()

            async def _drain_stdout() -> None:
                nonlocal tokens_used
                if proc.stdout is None:
                    return
                with open(transcript_path, "ab") as tfh:
                    while True:
                        line = await proc.stdout.readline()
                        if not line:
                            break
                        tfh.write(line)
                        if not line.endswith(b"\n"):
                            tfh.write(b"\n")
                        tfh.flush()
                        try:
                            ev = json.loads(line.decode("utf-8", errors="replace"))
                            if isinstance(ev, dict):
                                usage_obj = ev.get("usage")
                                if isinstance(usage_obj, dict):
                                    tokens_used += int(usage_obj.get("input_tokens", 0) or 0) + int(
                                        usage_obj.get("output_tokens", 0) or 0
                                    )
                        except Exception:
                            pass
                        meta_record["last_heartbeat_at"] = datetime.now(timezone.utc).isoformat()

            async def _drain_stderr() -> None:
                if proc.stderr is None:
                    return
                while True:
                    chunk = await proc.stderr.read(4096)
                    if not chunk:
                        break
                    if len(stderr_buf) < 8192:
                        stderr_buf.extend(chunk[: 8192 - len(stderr_buf)])

            try:
                await asyncio.gather(_drain_stdout(), _drain_stderr(), return_exceptions=True)
                rc = await proc.wait()
            except Exception as exc:
                logger.warning("codex.spawn.watcher_error name=%s err=%s", req.name, exc)
                rc = getattr(proc, "returncode", 1)
                if rc is None:
                    rc = 1

            done_iso = datetime.now(timezone.utc).isoformat()
            final_status = "completed" if rc == 0 else "failed"
            if tokens_used:
                meta_record["tokens_used"] = tokens_used

            try:
                import routers.agents as agents_mod

                agent_process_ended(req.name, proc)
                live_meta = agents_mod.agent_metadata.get(req.name)
                # A newer run may have this name by now. Its row is not ours to end.
                if (live_meta or {}).get("pid") == pid and live_meta.get("status") == "running":
                    extra_done: dict[str, Any] = {
                        "completed_at": done_iso,
                        "last_heartbeat_at": done_iso,
                        "exit_code": rc,
                    }
                    if rc != 0 and stderr_buf:
                        extra_done["error"] = stderr_buf.decode("utf-8", errors="replace").strip()[:500]
                    live_meta["status"] = final_status
                    live_meta.update(extra_done)
            except Exception as exc:
                logger.warning("codex.spawn.complete_update_failed name=%s err=%s", req.name, exc)

            await announced.wait()
            await _event_bus.publish(
                AGENT_DELTA,
                {"name": req.name, "status": final_status, "terminal": True},
            )
            await _event_bus.publish(
                AGENT_COMPLETED,
                {"name": req.name, "status": final_status, "runtime": "codex", "exit_code": rc},
            )

        watcher = asyncio.create_task(_watch_codex_subagent())
        _codex_spawn_tasks.add(watcher)
        watcher.add_done_callback(_codex_spawn_tasks.discard)

        try:
            await _event_bus.publish(
                AGENT_SPAWNED,
                {
                    "name": req.name,
                    "runtime": "codex",
                    "model": resolved_model,
                    "status": "running",
                    "pid": pid,
                    "worktree_path": str(worktree_path) if worktree_path is not None else None,
                },
            )
            await _event_bus.publish(AGENT_DELTA, {"name": req.name, "status": "running"})
        finally:
            announced.set()

        wt_str = str(worktree_path) if worktree_path is not None else None
        return SpawnResult(
            name=req.name,
            pid=pid,
            status="running",
            worktree_path=wt_str,
            transcript_path=str(transcript_path),
            branch_name=branch_name,
            base_sha=base_sha,
            repo_path=str(repo_root),
            detail={
                "result": f"Agent '{req.name}' spawned on Codex",
                "name": req.name,
                "pid": pid,
                "status": "running",
                "runtime": "codex",
                "model": resolved_model,
                "transcript": str(transcript_path),
                "worktree_path": wt_str,
                "branch_name": branch_name,
                "base_sha": base_sha,
                "repo_path": str(repo_root),
            },
        )

    async def invoke_skill(self, skill_id: str, **args: Any) -> None:
        """Run a skill on the Codex runtime via its agentfile recipe."""
        from services.agentfile_parser import parse_agentfile
        from services.runtime_provider import resolve_skill_agentfile

        sid = skill_id.lstrip("/").strip()
        recipe_path = resolve_skill_agentfile(sid)
        if recipe_path is None:
            raise ValueError(
                f"Unknown skill '{sid}' for CodexRuntimeProvider: "
                f"no agents/{sid}.agent recipe found"
            )

        config = parse_agentfile(recipe_path)
        prompt = config.prompt or ""
        agent_name = str(args.get("name") or f"skill-{sid}-{uuid.uuid4().hex[:6]}")
        await self.spawn_subagent(
            name=agent_name,
            prompt=prompt,
            model=str(args.get("model") or ""),
            isolation=str(args.get("isolation") or "none"),
            repo_path=args.get("repo_path"),
            extra={"source": "skill", "skill_id": sid},
        )
