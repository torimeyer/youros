"""Codex through OpenAI's ``codex app-server``, on the person's ChatGPT plan.

OpenAI documents this setup for open source apps that run locally:
https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server

Chat gets no usable tools. Codex's read-only sandbox still lets commands read
any file on the computer, so the command tools are switched off instead. The
program also runs with its own settings folder, which keeps out the person's
connected tools, plugins, and Codex sign-in.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, Optional

from services import chatgpt_sign_in
from services.chat_programs import (
    ProgramError, Question, TabPrograms, Worker, child_env, empty_folder, launch, stop,
)
from services.youros_paths import youros_home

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


class CodexError(ProgramError):
    """A failure with a message that is ready to show in chat."""


# --- finding the program --------------------------------------------------------


def find_program() -> Optional[str]:
    override = os.environ.get("CODEX_CLI_PATH", "")
    nvm = sorted((Path.home() / ".nvm/versions/node").glob("*/bin/codex"), reverse=True)
    candidates = [override, shutil.which("codex") or "", *map(str, nvm), str(Path.home() / ".local/bin/codex"),
                  "/opt/homebrew/bin/codex", "/usr/local/bin/codex"]
    return next((c for c in candidates if c and os.access(c, os.X_OK)), None)


_versions: dict[tuple[str, float], tuple[int, ...]] = {}


async def _version(program: str) -> tuple[int, ...]:
    key = (program, os.path.getmtime(program))
    if key not in _versions:
        proc = await asyncio.create_subprocess_exec(
            program, "--version", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=_env(program),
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


def _arguments(program: str) -> list[str]:
    settings = [
        f'model_provider="{_PLAN}"',
        f'model_providers.{_PLAN}.name="ChatGPT plan"',
        f'model_providers.{_PLAN}.base_url="{BASE_URL}"',
        f'model_providers.{_PLAN}.env_key="ACCESS_TOKEN"',
        f'model_providers.{_PLAN}.wire_api="responses"',
        f"model_providers.{_PLAN}.requires_openai_auth=false",
        f"model_providers.{_PLAN}.supports_websockets=false",
        "agents.enabled=false",
        *(f"features.{name}=false" for name in FEATURES_OFF),
    ]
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


async def _next(worker: Worker, wait: float) -> dict:
    """The next message from Codex, answering any question it asks with no."""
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
            # Chat never allows actions, so the answer is always no.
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


def _pack_setup(token: str, model: Optional[str]) -> str:
    chosen = model.strip() if isinstance(model, str) else ""
    return f"{token}\n{chosen}"


def _unpack_setup(setup: str) -> tuple[str, Optional[str]]:
    if "\n" in setup:
        token, chosen = setup.split("\n", 1)
        return token, (chosen.strip() or None)
    return setup, None


async def _start(setup: str) -> Worker:
    program = find_program()
    if not program:
        raise CodexError("Codex is not installed. Install it to use your ChatGPT plan here.")
    token, chosen_model = _unpack_setup(setup)
    resolved_model = chosen_model or os.environ.get("YOUROS_CODEX_MODEL", "").strip() or None
    folder = empty_folder("codex-chat")
    try:
        worker = await launch(
            _arguments(program), cwd=folder, env={**_env(program), "ACCESS_TOKEN": token}, setup=setup
        )
    except OSError as exc:
        raise CodexError("Codex could not start. Try running it once in a terminal.") from exc
    try:
        await _call(worker, "initialize", {"clientInfo": {"name": APP_ID, "title": "yourOS", "version": _app_version()}})
        await _send(worker, {"method": "initialized"})
        result = await _call(worker, "thread/start", {
            "cwd": str(folder), "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": True,
            "model": resolved_model,
            "baseInstructions": (
                "You are Codex, chatting inside yourOS. Answer in plain text. You have no tools here: you cannot "
                "open files, run commands, browse, or change anything. If someone wants an action taken, tell them "
                "to switch to Claude using the buttons below the chat box."
            ),
        })
        worker.state["thread"] = result["thread"]["id"]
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


async def _ask(worker: Worker, question: Question, websocket: Any) -> tuple[str, dict]:
    pictures = []
    for block in question.pictures:
        source = block.get("source") or {}
        url = source.get("url") or f"data:{source.get('media_type', 'image/png')};base64,{source.get('data', '')}"
        pictures.append({"type": "image", "url": url})
    thread = worker.state["thread"]
    number = worker.state["next_id"] = worker.state.get("next_id", 0) + 1
    await _send(worker, {"id": number, "method": "turn/start", "params": {
        "threadId": thread, "input": [*pictures, {"type": "text", "text": question.text}],
    }})

    reply, usage, wait, problem = "", {}, FIRST_REPLY_TIMEOUT_S, ""
    while True:
        message = await _next(worker, wait)
        method, params = message.get("method"), message.get("params") or {}
        if message.get("id") == number and "error" in message:
            raise CodexError(_explain(str((message["error"] or {}).get("message") or "")))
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
            last = ((params.get("tokenUsage") or {}).get("last")) or {}
            usage = {"input_tokens": last.get("inputTokens"), "output_tokens": last.get("outputTokens")}
        elif method == "error":
            problem = json.dumps(params.get("error") or {})
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("status") != "completed":
                raise CodexError(_explain(json.dumps(turn.get("error") or {}) + " " + problem))
            if not reply.strip():
                raise CodexError("Codex finished without an answer. Try asking it another way.")
            return reply, usage


programs = TabPrograms(MODEL_KEY, _start, _ask)
close_all = programs.close_all


async def stream_chat(
    messages: list[dict],
    websocket: Any,
    system_prompt: Optional[str] = None,
    tab_id: str = "",
    model: Optional[str] = None,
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
    setup = _pack_setup(token, model)
    return await programs.answer(messages, websocket, system_prompt=system_prompt, tab_id=tab_id, setup=setup)
