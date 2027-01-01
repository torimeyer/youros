"""Run other companies' chat programs safely, one per chat tab.

Antigravity and Codex both stay running between messages and hold their own
memory of the chat. This module owns what they share: starting one per tab,
one message at a time, reusing it only while its memory still matches the
chat, and making sure Stop, a crash, or shutdown leaves nothing running.
Each connector supplies how to start its program and how to ask it something.
"""
from __future__ import annotations

from services.platform_helpers import is_windows
from services.process_control import kill_process_tree_sync, kill_process_tree_async
from services.cli_paths import prepare_subprocess_argv
import threading

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from services import chat_revision
from services.youros_paths import youros_home

logger = logging.getLogger("myos.chat.programs")

STOP_TIMEOUT_S = 5.0
IDLE_CLOSE_S = 600.0
HEARTBEAT_S = 10.0

_SECRET_WORDS = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
_PROMPT_WRITER_TASKS: set[asyncio.Task[Any]] = set()


def send_prompt(proc: Any, text: str) -> Optional[asyncio.Task[Any]]:
    """Write ``text`` to ``proc.stdin`` as UTF-8 and close it without blocking."""
    stdin = getattr(proc, "stdin", None)
    if stdin is None:
        return None
    data = text.encode("utf-8")
    if hasattr(stdin, "transport"):
        async def _feed() -> None:
            try:
                chunk_size = 32768
                for offset in range(0, len(data), chunk_size):
                    stdin.write(data[offset : offset + chunk_size])
                    await stdin.drain()
                stdin.close()
            except (OSError, ConnectionError, RuntimeError):
                pass

        task = asyncio.create_task(_feed())
        _PROMPT_WRITER_TASKS.add(task)
        task.add_done_callback(_PROMPT_WRITER_TASKS.discard)
        return task

    stdin.write(data)
    stdin.close()
    return None


class ProgramError(RuntimeError):
    """A failure with a message that is ready to show in chat."""


def child_env() -> dict[str, str]:
    """This process's environment without anything that looks like a secret.

    Keeps an API key from quietly replacing the person's plan, and keeps
    other services' keys out of a program that has no use for them.
    """
    return {k: v for k, v in os.environ.items() if not any(w in k.upper() for w in _SECRET_WORDS)}


def empty_folder(name: str) -> Path:
    """A folder with nothing in it for a chat program to run in."""
    folder = youros_home() / "cache" / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def text_of(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return str(content or "")


def pictures_in(messages: list[dict]) -> list[dict]:
    """Picture blocks in the newest message."""
    content = messages[-1].get("content") if messages else None
    if not isinstance(content, list):
        return []
    return [b for b in content if isinstance(b, dict) and b.get("type") == "image"]


def whole_chat(messages: list[dict], system_prompt: Optional[str]) -> str:
    parts = [f"System: {system_prompt}"] if system_prompt else []
    for m in messages:
        text = text_of(m.get("content")).strip()
        if text:
            parts.append(f"{'You' if m.get('role') == 'assistant' else 'User'}: {text}")
    return "\n\n".join(parts)


@dataclass
class Worker:
    proc: Any
    # Fingerprint of the chat this program has seen. Empty means "do not reuse".
    seen: str = ""
    # What it was started with (for example which sign-in). A change means a new one.
    # Kept out of repr because it can be a token.
    setup: str = field(default="", repr=False)
    errors: list[str] = field(default_factory=list)
    state: dict = field(default_factory=dict)
    drain: Optional[asyncio.Task] = None
    idle: Optional[asyncio.TimerHandle] = None

    def last_errors(self) -> str:
        return " ".join(self.errors[-3:])


async def launch(args: list[str], *, cwd: Path, env: dict[str, str], setup: str = "") -> Worker:
    proc = await asyncio.create_subprocess_exec(
        *prepare_subprocess_argv(args), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=env, cwd=str(cwd), limit=32 * 1024 * 1024,
    )
    worker = Worker(proc, setup=setup)

    async def drain() -> None:
        # Unread error output would eventually block the program.
        while line := await proc.stderr.readline():
            worker.errors.append(line.decode("utf-8", "replace").strip())
            del worker.errors[:-20]

    worker.drain = asyncio.create_task(drain())
    return worker


def kill_program(proc):
    if not is_windows():
        proc.kill()
        return None
    def terminate():
        if not kill_process_tree_sync(proc.pid):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    thread = threading.Thread(target=terminate, daemon=True)
    thread.start()
    return thread


async def stop(worker: Worker) -> None:
    """End the program and wait until it is really gone."""
    if worker.idle:
        worker.idle.cancel()
    proc = worker.proc
    if proc.returncode is None:
        try:
            proc.stdin.close()
            if not is_windows() or not await kill_process_tree_async(proc.pid):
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


@dataclass
class Question:
    text: str
    pictures: list[dict]


Start = Callable[..., Awaitable[Worker]]
Ask = Callable[..., Awaitable[tuple[str, dict]]]


class TabPrograms:
    """The running programs for one connector."""

    def __init__(self, model_key: str, start: Start, ask: Ask) -> None:
        self.model_key = model_key
        self._start = start
        self._ask = ask
        self.workers: dict[str, Worker] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self._closing: set[asyncio.Task] = set()

    async def close_tab(self, tab_id: str) -> None:
        worker = self.workers.pop(tab_id, None)
        if worker:
            await stop(worker)
        lock = self.locks.get(tab_id)
        if lock and not lock.locked():
            self.locks.pop(tab_id, None)

    async def close_all(self) -> None:
        await asyncio.gather(*(self.close_tab(t) for t in list(self.workers)), return_exceptions=True)

    def _close_later(self, tab_id: str, worker: Worker) -> None:
        def fire() -> None:
            lock = self.locks.get(tab_id)
            if self.workers.get(tab_id) is worker and not (lock and lock.locked()):
                task = asyncio.get_running_loop().create_task(self.close_tab(tab_id))
                self._closing.add(task)
                task.add_done_callback(self._closing.discard)

        if worker.idle:
            worker.idle.cancel()
        worker.idle = asyncio.get_running_loop().call_later(IDLE_CLOSE_S, fire)

    async def answer(
        self,
        messages: list[dict],
        websocket: Any,
        *,
        system_prompt: Optional[str],
        tab_id: str,
        setup: str = "",
        start_ctx: Any = None,
        turn_ctx: Any = None,
        repo_root: Optional[Path] = None,
    ) -> str:
        """Answer the newest message. Sends ``done`` on success, raises otherwise."""
        started = time.perf_counter()
        chat = chat_revision.current_chat.get() if tab_id else None
        lock = self.locks.setdefault(tab_id, asyncio.Lock()) if tab_id else asyncio.Lock()
        heartbeat = asyncio.create_task(_heartbeat(websocket))
        worker: Optional[Worker] = None
        keep = False
        try:
            async with lock:
                try:
                    worker = self.workers.get(tab_id) if tab_id else None
                    _decisions_repo_root = ""
                    _decisions_resolved: Optional[dict] = None
                    try:
                        from services import decisions_store as _ds

                        _repo_path = _ds.resolve_repo_root(repo_root)
                        _decisions_repo_root = str(_repo_path)
                        _decisions_resolved = _ds.resolve_decisions(_repo_path, refresh_mirror=False)
                    except Exception:
                        _decisions_resolved = None

                    fresh_facts = any(
                        "[Context from your connected services]" in text_of(m.get("content")) for m in messages
                    )
                    same_repo = (
                        not worker
                        or not _decisions_repo_root
                        or not worker.state.get("decisions_repo_root")
                        or worker.state.get("decisions_repo_root") == _decisions_repo_root
                    )
                    reuse = bool(
                        worker and worker.proc.returncode is None and worker.setup == setup and chat
                        and not fresh_facts and same_repo and worker.seen == chat_revision.before_newest(chat)
                    )
                    if reuse:
                        text = text_of(chat[-1].get("content"))
                        if (
                            _decisions_resolved is not None
                            and worker is not None
                            and worker.state.get("decisions_fingerprint") is not None
                            and worker.state.get("decisions_fingerprint") != _decisions_resolved["fingerprint"]
                        ):
                            from services import decisions_store as _ds

                            delta = _ds.build_decisions_delta_block(
                                worker.state.get("decisions_active_keys") or set(),
                                _decisions_resolved,
                            )
                            text = f"{delta}\n\n{text}"
                    else:
                        if worker:
                            self.workers.pop(tab_id, None)
                            await stop(worker)
                            worker = None
                        worker = (
                            await self._start(setup)
                            if start_ctx is None
                            else await self._start(setup, start_ctx)
                        )
                        if tab_id:
                            self.workers[tab_id] = worker
                        text = whole_chat(messages, system_prompt)
                    worker.seen = ""
                    question = Question(text, pictures_in(messages))
                    reply, usage = (
                        await self._ask(worker, question, websocket)
                        if turn_ctx is None
                        else await self._ask(worker, question, websocket, turn_ctx)
                    )
                    if tab_id and chat:
                        worker.seen = chat_revision.after_reply(chat, self.model_key, reply)
                        if _decisions_resolved is not None and _decisions_repo_root:
                            worker.state["decisions_repo_root"] = _decisions_repo_root
                            worker.state["decisions_fingerprint"] = _decisions_resolved["fingerprint"]
                            worker.state["decisions_active_keys"] = {
                                e["normalized_key"] for e in (_decisions_resolved.get("active") or [])
                            }
                        keep = True
                finally:
                    # Stop, a crash, or a failed turn leaves the program in an
                    # unknown state, so end it. Shielded: a second Stop must not
                    # interrupt the cleanup and leave it running.
                    if worker and not keep:
                        if tab_id and self.workers.get(tab_id) is worker:
                            self.workers.pop(tab_id, None)
                        await asyncio.shield(stop(worker))
            self._close_later(tab_id, worker) if keep else None
        finally:
            heartbeat.cancel()

        logger.info(
            "%s turn reused=%s total_ms=%.0f chars=%d",
            self.model_key, reuse, (time.perf_counter() - started) * 1000, len(reply),
        )
        usage_payload = {
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
        }
        for cache_key in ("cache_read_input_tokens", "cache_creation_input_tokens"):
            if cache_key in usage and usage.get(cache_key) is not None:
                usage_payload[cache_key] = int(usage.get(cache_key) or 0)
        await websocket.send_json({
            "type": "done",
            "usage": usage_payload,
        })
        return reply


async def _heartbeat(websocket: Any) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_S)
        try:
            await websocket.send_json({"type": "heartbeat"})
        except Exception:
            return
