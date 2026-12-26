"""Gemini through Google's Antigravity program (``agy``).

Google moved personal Gemini plans from Gemini CLI to Antigravity in June
2026. Its terms allow running the unmodified program behind another app's
screen and forbid using its sign-in tokens directly, so this module only
starts ``agy`` and talks to it. It never reads its credentials.

Chat runs with every tool denied, inside an empty folder. Antigravity's
default mode will read files anywhere on the computer without asking, and
chat does not need files: yourOS already puts what matters in the message.

One process per chat tab stays running between messages, which cuts a reply
from about twelve seconds to about two.
"""
from __future__ import annotations

from services.platform_helpers import is_windows

import asyncio
import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any, Optional

from services.chat_programs import (
    ProgramError, Question, TabPrograms, Worker, child_env, empty_folder, launch, pictures_in,
)

logger = logging.getLogger("myos.chat.antigravity")

MODEL_KEY = "gemini"
DEFAULT_MODEL = "gemini-4-hydrogen-low"
FIRST_REPLY_TIMEOUT_S = 60.0
QUIET_TIMEOUT_S = 120.0
SIGN_IN_CHECK_S = 15.0
SIGN_IN_CACHE_S = 600.0
SIGN_IN_RETRY_S = 30.0

DENY_EVERY_TOOL = {
    "permissions": {
        "deny": [
            "read_file(*)", "write_file(*)", "command(*)", "read_url(*)",
            "execute_url(*)", "download_url(*)", "mcp(*)",
        ]
    }
}


class AntigravityError(ProgramError):
    """A failure with a message that is ready to show in chat."""


# --- finding the program and checking sign-in -------------------------------


def find_program() -> Optional[str]:
    from services.cli_paths import resolve_cli_binary

    return resolve_cli_binary("agy", env_override="ANTIGRAVITY_CLI_PATH")


def chat_folder() -> Path:
    """An empty folder for the program to run in, away from every project."""
    return empty_folder("antigravity-chat")


_status: str = ""
_status_until: float = 0.0


def forget_status() -> None:
    global _status, _status_until
    _status, _status_until = "", 0.0


async def status(force: bool = False) -> str:
    """One of ``ready``, ``needs_sign_in``, ``not_installed``, ``unknown``."""
    global _status, _status_until
    program = find_program()
    if not program:
        return "not_installed"
    if _status and not force and time.monotonic() < _status_until:
        return _status

    # Listing models needs a sign-in but uses none of the plan. Never test
    # with a message: signed out, that opens a login and waits for it.
    result = "unknown"
    proc = None
    try:
        from services.cli_paths import prepare_subprocess_argv

        proc = await asyncio.create_subprocess_exec(
            *prepare_subprocess_argv([program, "models"]),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=child_env(),
            cwd=str(chat_folder()),
        )
        out, _ = await asyncio.wait_for(proc.communicate(), SIGN_IN_CHECK_S)
        if proc.returncode == 0:
            result = "ready"
        elif b"sign in" in out.lower():
            result = "needs_sign_in"
    except (OSError, asyncio.TimeoutError):
        logger.warning("antigravity sign-in check got no answer")
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
    _status = result
    _status_until = time.monotonic() + (SIGN_IN_CACHE_S if result == "ready" else SIGN_IN_RETRY_S)
    return result


# --- a turn ------------------------------------------------------------------


def _resolve_model(model: Optional[str] = None) -> str:
    chosen = model.strip() if isinstance(model, str) else ""
    return chosen or os.environ.get("YOUROS_ANTIGRAVITY_MODEL", "").strip() or DEFAULT_MODEL


async def _start(setup: str) -> Worker:
    program = find_program()
    if not program:
        raise AntigravityError("Antigravity is not installed. Install it to use Gemini with your Google plan.")
    resolved_model = _resolve_model(setup)
    args = [program, "--input-format", "stream-json", "--output-format", "stream-json", "--sandbox",
            "--disable-slash-commands", "--settings", json.dumps(DENY_EVERY_TOOL),
            "--model", resolved_model]
    try:
        return await launch(args, cwd=chat_folder(), env=child_env(), setup=setup)
    except OSError as exc:
        raise AntigravityError("Antigravity could not start. Try running it once in a terminal.") from exc


def _explain(raw: str) -> str:
    low = raw.lower()
    if "sign in" in low or "authentication" in low or "unauthenticated" in low:
        return "Gemini needs you to sign in to Antigravity again. Open a terminal, run agy, and sign in."
    if "quota" in low or "usage limit" in low or "resource_exhausted" in low or "rate limit" in low:
        return "Your Google plan has reached its Gemini limit for now. Try again later, or switch to Claude."
    return "Gemini could not answer through Antigravity." + (f" It said: {raw[:200]}" if raw else "")


async def _ask(worker: Worker, question: Question, websocket: Any) -> tuple[str, dict]:
    """Send one message and stream the reply. Raises AntigravityError on failure."""
    line = json.dumps({"event": "user", "message": {"content": question.text}}) + "\n"
    try:
        worker.proc.stdin.write(line.encode())
        await worker.proc.stdin.drain()
    except (OSError, ConnectionError) as exc:
        raise AntigravityError(_explain(worker.last_errors())) from exc

    reply = ""
    wait = FIRST_REPLY_TIMEOUT_S
    while True:
        try:
            raw = await asyncio.wait_for(worker.proc.stdout.readline(), wait)
        except asyncio.TimeoutError as exc:
            raise AntigravityError("Gemini went quiet, so yourOS stopped waiting. Please try again.") from exc
        if not raw:
            raise AntigravityError(_explain(worker.last_errors()))
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        step = event.get("step_update") or {}
        if step.get("step_type") == "agent_response" and step.get("text_delta"):
            reply += step["text_delta"]
            await websocket.send_json({"type": "token", "data": step["text_delta"]})
        if step:
            wait = QUIET_TIMEOUT_S
        if event.get("event") == "result":
            result = event.get("result") or {}
            if result.get("status") != "SUCCESS":
                raise AntigravityError(_explain(str(result.get("error") or "")))
            if not reply and result.get("response"):
                reply = result["response"]
                await websocket.send_json({"type": "token", "data": reply})
            if not reply.strip():
                # Seen when it wanted a tool it may not use: SUCCESS, no text.
                raise AntigravityError("Gemini finished without an answer. Try asking it another way.")
            return reply, result.get("usage") or {}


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
    if pictures_in(messages):
        raise AntigravityError("Gemini can't see pictures through Antigravity yet. Switch to Claude for this one.")
    resolved_model = _resolve_model(model)
    return await programs.answer(
        messages, websocket, system_prompt=system_prompt, tab_id=tab_id, setup=resolved_model
    )
