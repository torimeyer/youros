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

import asyncio
import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from services import chat_revision
from services.youros_paths import youros_home

logger = logging.getLogger("myos.chat.antigravity")

MODEL_KEY = "gemini"
DEFAULT_MODEL = "gemini-4-hydrogen-low"
START_TIMEOUT_S = 20.0
FIRST_REPLY_TIMEOUT_S = 60.0
QUIET_TIMEOUT_S = 120.0
STOP_TIMEOUT_S = 5.0
IDLE_CLOSE_S = 600.0
HEARTBEAT_S = 10.0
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

_SECRET_WORDS = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


class AntigravityError(RuntimeError):
    """A failure with a message that is ready to show in chat."""


# --- finding the program and checking sign-in -------------------------------


def find_program() -> Optional[str]:
    override = os.environ.get("ANTIGRAVITY_CLI_PATH", "")
    candidates = [override, shutil.which("agy") or "", str(Path.home() / ".local/bin/agy"),
                  "/opt/homebrew/bin/agy", "/usr/local/bin/agy"]
    return next((c for c in candidates if c and os.access(c, os.X_OK)), None)


def child_env() -> dict[str, str]:
    """This process's environment without anything that looks like a secret.

    Keeps an API key from quietly replacing the person's plan, and keeps
    other services' keys out of a program that has no use for them.
    """
    return {k: v for k, v in os.environ.items() if not any(w in k.upper() for w in _SECRET_WORDS)}


def chat_folder() -> Path:
    """An empty folder for the program to run in, away from every project."""
    folder = youros_home() / "cache" / "antigravity-chat"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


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
        proc = await asyncio.create_subprocess_exec(
            program, "models", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, env=child_env(), cwd=str(chat_folder()),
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


# --- one running program per chat tab ---------------------------------------


@dataclass
class _Worker:
    proc: Any
    # Fingerprint of the chat this process has seen. Empty means "do not reuse".
    seen: str = ""
    errors: list[str] = field(default_factory=list)
    drain: Optional[asyncio.Task] = None
    idle: Optional[asyncio.TimerHandle] = None


_workers: dict[str, _Worker] = {}
_locks: dict[str, asyncio.Lock] = {}
_closing: set[asyncio.Task] = set()


async def _start(model: Optional[str]) -> _Worker:
    program = find_program()
    if not program:
        raise AntigravityError("Antigravity is not installed. Install it to use Gemini with your Google plan.")
    args = [program, "--input-format", "stream-json", "--output-format", "stream-json", "--sandbox",
            "--disable-slash-commands", "--settings", json.dumps(DENY_EVERY_TOOL)]
    if model:
        args += ["--model", model]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=child_env(), cwd=str(chat_folder()),
            limit=32 * 1024 * 1024,
        )
    except OSError as exc:
        raise AntigravityError("Antigravity could not start. Try running it once in a terminal.") from exc
    worker = _Worker(proc)

    async def drain() -> None:
        # Unread error output would eventually block the program.
        while line := await proc.stderr.readline():
            worker.errors.append(line.decode("utf-8", "replace").strip())
            del worker.errors[:-20]

    worker.drain = asyncio.create_task(drain())
    return worker


async def _stop(worker: _Worker) -> None:
    """End the program and wait until it is really gone."""
    if worker.idle:
        worker.idle.cancel()
    proc = worker.proc
    if proc.returncode is None:
        try:
            proc.stdin.close()
            proc.terminate()
        except (OSError, ProcessLookupError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), STOP_TIMEOUT_S)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
    if worker.drain:
        worker.drain.cancel()


async def close_tab(tab_id: str) -> None:
    worker = _workers.pop(tab_id, None)
    if worker:
        await _stop(worker)
    lock = _locks.get(tab_id)
    if lock and not lock.locked():
        _locks.pop(tab_id, None)


async def close_all() -> None:
    await asyncio.gather(*(close_tab(t) for t in list(_workers)), return_exceptions=True)


def _close_later(tab_id: str, worker: _Worker) -> None:
    def fire() -> None:
        if _workers.get(tab_id) is worker and not _locks[tab_id].locked():
            task = asyncio.get_running_loop().create_task(close_tab(tab_id))
            _closing.add(task)
            task.add_done_callback(_closing.discard)

    if worker.idle:
        worker.idle.cancel()
    worker.idle = asyncio.get_running_loop().call_later(IDLE_CLOSE_S, fire)


# --- a turn ------------------------------------------------------------------


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return str(content or "")


def _has_picture(messages: list[dict]) -> bool:
    content = messages[-1].get("content") if messages else None
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "image" for b in content)


def _whole_chat(messages: list[dict], system_prompt: Optional[str]) -> str:
    parts = [f"System: {system_prompt}"] if system_prompt else []
    for m in messages:
        text = _text(m.get("content")).strip()
        if text:
            parts.append(f"{'You' if m.get('role') == 'assistant' else 'User'}: {text}")
    return "\n\n".join(parts)


def _explain(raw: str) -> str:
    low = raw.lower()
    if "sign in" in low or "authentication" in low or "unauthenticated" in low:
        return "Gemini needs you to sign in to Antigravity again. Open a terminal, run agy, and sign in."
    if "quota" in low or "usage limit" in low or "resource_exhausted" in low or "rate limit" in low:
        return "Your Google plan has reached its Gemini limit for now. Try again later, or switch to Claude."
    return "Gemini could not answer through Antigravity." + (f" It said: {raw[:200]}" if raw else "")


async def _ask(worker: _Worker, prompt: str, websocket: Any) -> tuple[str, dict]:
    """Send one message and stream the reply. Raises AntigravityError on failure."""
    line = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
    try:
        worker.proc.stdin.write(line.encode())
        await worker.proc.stdin.drain()
    except (OSError, ConnectionError) as exc:
        raise AntigravityError(_explain(" ".join(worker.errors[-3:]))) from exc

    reply = ""
    wait = FIRST_REPLY_TIMEOUT_S
    while True:
        try:
            raw = await asyncio.wait_for(worker.proc.stdout.readline(), wait)
        except asyncio.TimeoutError as exc:
            raise AntigravityError("Gemini went quiet, so yourOS stopped waiting. Please try again.") from exc
        if not raw:
            raise AntigravityError(_explain(" ".join(worker.errors[-3:])))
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


def _configured_model() -> str:
    return os.environ.get("YOUROS_ANTIGRAVITY_MODEL", "").strip() or DEFAULT_MODEL


async def stream_chat(
    messages: list[dict],
    websocket: Any,
    system_prompt: Optional[str] = None,
    tab_id: str = "",
    **_: Any,
) -> str:
    """Answer the newest message. Sends ``done`` on success, raises otherwise."""
    if _has_picture(messages):
        raise AntigravityError("Gemini can't see pictures through Antigravity yet. Switch to Claude for this one.")

    started = time.perf_counter()
    chat = chat_revision.current_chat.get() if tab_id else None
    lock = _locks.setdefault(tab_id, asyncio.Lock()) if tab_id else asyncio.Lock()
    heartbeat = asyncio.create_task(_heartbeat(websocket))
    worker: Optional[_Worker] = None
    keep = False
    try:
        async with lock:
            try:
                worker = _workers.get(tab_id) if tab_id else None
                fresh_facts = any(
                    "[Context from your connected services]" in _text(m.get("content")) for m in messages
                )
                reuse = bool(
                    worker and worker.proc.returncode is None and chat and not fresh_facts
                    and worker.seen == chat_revision.before_newest(chat)
                )
                if reuse:
                    prompt = _text(chat[-1].get("content"))
                else:
                    if worker:
                        _workers.pop(tab_id, None)
                        await _stop(worker)
                    worker = await _start(_configured_model())
                    if tab_id:
                        _workers[tab_id] = worker
                    prompt = _whole_chat(messages, system_prompt)
                worker.seen = ""
                reply, usage = await _ask(worker, prompt, websocket)
                if tab_id and chat:
                    worker.seen = chat_revision.after_reply(chat, MODEL_KEY, reply)
                    keep = True
            finally:
                # Stop, a crash, or a failed turn leaves the program in an
                # unknown state, so end it. Shielded: a second Stop must not
                # interrupt the cleanup and leave it running.
                if worker and not keep:
                    if tab_id and _workers.get(tab_id) is worker:
                        _workers.pop(tab_id, None)
                    await asyncio.shield(_stop(worker))
        if keep and worker:
            _close_later(tab_id, worker)
    finally:
        heartbeat.cancel()

    logger.info(
        "antigravity turn reused=%s total_ms=%.0f chars=%d", reuse, (time.perf_counter() - started) * 1000, len(reply)
    )
    await websocket.send_json({
        "type": "done",
        "usage": {
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
        },
    })
    return reply


async def _heartbeat(websocket: Any) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_S)
        try:
            await websocket.send_json({"type": "heartbeat"})
        except Exception:
            return
