"""Parked tasks store for mychat background work (→1399).

Tracks tasks parked via chat_schedule_wakeup / chat_monitor tools.
Persists to ~/.youros/parked_tasks.json so backend restarts resume timers.
Uses contextvars to thread tab_id + ws_send through execute_tool without
changing its signature.
"""

import asyncio
import contextvars
import json
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, fields as dataclass_fields
from pathlib import Path
from typing import Any, Callable, Optional
from services.atomic_io import atomic_write_json
from services.youros_paths import youros_home

_PARKED_FILE = youros_home() / "parked_tasks.json"
PARKED_TASKS_PATH = _PARKED_FILE

# Context vars set by agent_anthropic before each tool-execution batch.
# asyncio.gather inherits these from the task that called gather, so all
# parallel tool coroutines see the same values.
_ctx_tab_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "parked_ctx_tab_id", default=""
)
_ctx_ws_send: contextvars.ContextVar[Optional[Callable]] = contextvars.ContextVar(
    "parked_ctx_ws_send", default=None
)


@dataclass
class ParkedTask:
    id: str
    tab_id: str
    label: str
    kind: str               # "schedule" | "monitor"
    wakeup_at: Optional[float]   # unix ts; None for monitor
    command: Optional[str]       # monitor: shell command to run
    pattern: Optional[str]       # monitor: stdout grep pattern
    timeout_s: float             # monitor: max wait; default 900
    created_at: float
    cancelled: bool = False
    folder: str = ""             # monitor: project folder it was approved for
    pending_delivery: bool = False
    result_message: Optional[str] = None


_PARKED_TASK_FIELDS: frozenset[str] = frozenset(f.name for f in dataclass_fields(ParkedTask))


class ParkedTasksStore:
    def __init__(self) -> None:
        self._tasks: dict[str, ParkedTask] = {}
        self._bg: set[asyncio.Task] = set()
        self._running: dict[str, asyncio.Task] = {}
        self._tab_ws_send: dict[str, Callable] = {}
        self._load()

    # ---- context ----

    def set_context(self, tab_id: str, ws_send: Optional[Callable]) -> None:
        """Call from agent_anthropic before the tool-execution loop."""
        _ctx_tab_id.set(tab_id)
        _ctx_ws_send.set(ws_send)
        if ws_send is not None and tab_id:
            self._tab_ws_send[tab_id] = ws_send
            self.flush_pending_deliveries(tab_id)

    def ctx_tab_id(self) -> str:
        return _ctx_tab_id.get()

    def ctx_ws_send(self) -> Optional[Callable]:
        return _ctx_ws_send.get()

    # ---- CRUD ----

    def park(self, task: ParkedTask) -> None:
        self._tasks[task.id] = task
        self._persist()

    def cancel(self, task_id: str) -> Optional[ParkedTask]:
        t = self._tasks.get(task_id)
        if not t or t.cancelled:
            return None
        t.cancelled = True
        t.pending_delivery = False
        self._persist()
        running = self._running.pop(task_id, None)
        if running is not None and not running.done():
            running.cancel()
        return t

    def get_active(self) -> list[ParkedTask]:
        return [
            t for t in self._tasks.values()
            if not t.cancelled and not t.pending_delivery
        ]

    def get_pending_deliveries(self, tab_id: Optional[str] = None) -> list[ParkedTask]:
        return [
            t for t in self._tasks.values()
            if not t.cancelled
            and t.pending_delivery
            and (tab_id is None or t.tab_id == tab_id)
        ]

    def get(self, task_id: str) -> Optional[ParkedTask]:
        return self._tasks.get(task_id)

    # ---- background timers ----

    def _track_bg(self, task_id: str, bg: asyncio.Task) -> None:
        self._bg.add(bg)
        self._running[task_id] = bg

        def _cleanup(done_task: asyncio.Task) -> None:
            self._bg.discard(done_task)
            if self._running.get(task_id) is done_task:
                self._running.pop(task_id, None)

        bg.add_done_callback(_cleanup)

    def schedule_wakeup_timer(
        self, task: ParkedTask, ws_send: Optional[Callable] = None
    ) -> None:
        existing = self._running.get(task.id)
        if existing is not None and not existing.done():
            return
        delay = max(0.0, (task.wakeup_at or 0) - time.time())
        bg = asyncio.create_task(self._fire_wakeup(delay, task, ws_send))
        self._track_bg(task.id, bg)

    def schedule_monitor_timer(
        self, task: ParkedTask, ws_send: Optional[Callable] = None
    ) -> None:
        existing = self._running.get(task.id)
        if existing is not None and not existing.done():
            return
        bg = asyncio.create_task(self._run_monitor(task, ws_send))
        self._track_bg(task.id, bg)

    def start_restored_monitors(self) -> list[str]:
        """Explicitly start background runners for persisted active tasks.

        Called by backend startup only after the background-work lock is held
        (never during standby boot or passive reads).
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return []

        started: list[str] = []
        for task in list(self._tasks.values()):
            if task.cancelled or task.pending_delivery:
                continue
            existing = self._running.get(task.id)
            if existing is not None and not existing.done():
                continue
            target_ws = self._tab_ws_send.get(task.tab_id) if task.tab_id else None
            if task.kind == "monitor":
                self.schedule_monitor_timer(task, target_ws)
                started.append(task.id)
            elif task.kind == "schedule":
                self.schedule_wakeup_timer(task, target_ws)
                started.append(task.id)
        return started

    def resume_active(self) -> list[str]:
        """Backwards-compatible alias for start_restored_monitors()."""
        return self.start_restored_monitors()

    def flush_pending_deliveries(self, tab_id: str) -> list[str]:
        """Deliver completed monitor/wakeup results waiting for tab_id to reconnect."""
        if not tab_id:
            return []
        ws_send = self._tab_ws_send.get(tab_id)
        if ws_send is None:
            return []
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return []

        scheduled: list[str] = []
        for task in self.get_pending_deliveries(tab_id):
            existing = self._running.get(task.id)
            if existing is not None and not existing.done():
                continue
            bg = asyncio.create_task(self._deliver_pending(task, ws_send))
            self._track_bg(task.id, bg)
            scheduled.append(task.id)
        return scheduled

    async def _deliver_pending(
        self, task: ParkedTask, ws_send: Optional[Callable] = None
    ) -> bool:
        t = self._tasks.get(task.id)
        if not t or t.cancelled or not t.pending_delivery:
            return False
        resume_text = t.result_message or f"Task '{t.label}' finished. Ready to continue."
        delivered = await self._emit_resume(ws_send, t, resume_text)
        if delivered:
            t.cancelled = True
            t.pending_delivery = False
            self._persist()
        return delivered

    async def _complete_and_deliver(
        self, task: ParkedTask, ws_send: Optional[Callable], resume_text: str
    ) -> bool:
        t = self._tasks.get(task.id)
        if not t or t.cancelled:
            return False
        t.pending_delivery = True
        t.result_message = resume_text
        self._persist()
        delivered = await self._emit_resume(ws_send, t, resume_text)
        if delivered:
            t.cancelled = True
            t.pending_delivery = False
            self._persist()
        return delivered

    async def _fire_wakeup(
        self, delay: float, task: ParkedTask, ws_send: Optional[Callable] = None
    ) -> None:
        await asyncio.sleep(delay)
        t = self._tasks.get(task.id)
        if not t or t.cancelled:
            return
        resume = f"I'm back: the '{task.label}' timer fired. Ready to continue."
        await self._complete_and_deliver(t, ws_send, resume)

    async def _run_monitor(
        self, task: ParkedTask, ws_send: Optional[Callable] = None
    ) -> None:
        """Run the command and watch stdout for the pattern (or timeout)."""
        t = self._tasks.get(task.id)
        if not t or t.cancelled or t.pending_delivery:
            return
        base_ts = task.created_at if task.created_at and task.created_at > 0 else time.time()
        deadline = base_ts + task.timeout_s
        if time.time() >= deadline:
            resume = (
                f"Monitor for '{task.label}' expired after {int(task.timeout_s)}s. "
                "Ready to continue."
            )
            await self._complete_and_deliver(t, ws_send, resume)
            return

        matched_line: Optional[str] = None
        proc = None
        try:
            proc = await asyncio.create_subprocess_shell(
                task.command or "true",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=task.folder or None,
            )
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                t = self._tasks.get(task.id)
                if not t or t.cancelled:
                    proc.kill()
                    return
                try:
                    raw = await asyncio.wait_for(
                        proc.stdout.readline(),  # type: ignore[union-attr]
                        timeout=min(remaining, 5.0),
                    )
                except asyncio.TimeoutError:
                    continue
                if not raw:
                    break
                line = raw.decode(errors="replace").rstrip()
                if task.pattern and task.pattern in line:
                    matched_line = line
                    break
            try:
                proc.kill()
            except Exception:
                pass
        except asyncio.CancelledError:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            raise
        except Exception:
            pass
        t = self._tasks.get(task.id)
        if not t or t.cancelled:
            return
        if matched_line is not None:
            resume = f"Monitor matched '{task.pattern}' in command output. Ready to continue."
        else:
            resume = f"Monitor for '{task.label}' timed out after {int(task.timeout_s)}s. Ready to continue."
        await self._complete_and_deliver(t, ws_send, resume)

    async def _emit_resume(
        self, ws_send: Optional[Callable], task: ParkedTask, resume_text: str
    ) -> bool:
        sender = (
            ws_send
            if ws_send is not None
            else (self._tab_ws_send.get(task.tab_id) if task.tab_id else None)
        )
        if sender is None:
            return False
        try:
            for payload in (
                {
                    "type": "task_resumed",
                    "data": {
                        "id": task.id,
                        "label": task.label,
                        "message": resume_text,
                    },
                    "tab_id": task.tab_id,
                },
                # Inject the resume text as a chat message so the user sees it.
                {
                    "type": "token",
                    "data": resume_text,
                    "tab_id": task.tab_id,
                },
                {"type": "done", "tab_id": task.tab_id},
            ):
                delivered = await sender(payload)
                if delivered is False:
                    return False
            return True
        except Exception:
            return False

    # ---- persistence ----

    def _persist(self) -> None:
        try:
            active = [asdict(t) for t in self._tasks.values() if not t.cancelled]
            atomic_write_json(_PARKED_FILE, active)
        except Exception:
            pass

    def _load(self) -> None:
        """Pure read-only load of persisted tasks (never auto-schedules runners)."""
        try:
            if _PARKED_FILE.exists():
                raw = json.loads(_PARKED_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    for item in raw:
                        if not isinstance(item, dict):
                            continue
                        filtered = {
                            k: v for k, v in item.items() if k in _PARKED_TASK_FIELDS
                        }
                        t = ParkedTask(**filtered)
                        if not t.cancelled:
                            self._tasks[t.id] = t
        except Exception:
            pass


parked_tasks_store = ParkedTasksStore()
