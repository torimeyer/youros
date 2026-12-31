"""Targeted tests for Batch 3A Backend (Items 23 and 24).

Item 23:
- Approved delegate_to_model hand-offs send the whole request (not truncated to 200 chars),
  and approval fingerprinting covers the full task, context, and reason.
- Approved chat_monitor commands actually start even when approved headlessly (ws_send is None)
  and survive a backend restart by resuming from parked_tasks.json.

Item 24:
- quarantine_corrupt_file raises OSError when rename fails instead of silently returning None.
- locked_json_load raises OSError when the file cannot be read or cannot be quarantined,
  never returning an empty default that would overwrite user data on save.
- reminders._load uses locked_json_load + quarantine, quarantining damaged files and
  refusing to overwrite unreadable or unmovable files.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest


def _extract_approval_id(preview: str) -> str:
    for line in preview.splitlines():
        if line.startswith("approval_id:"):
            return line.split("approval_id:", 1)[1].strip()
    raise AssertionError(f"No approval_id found in preview:\n{preview}")


# ---------------------------------------------------------------------------
# Item 23a: Approved hand-offs send the whole request (not first 200 chars)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_approved_handoff_headless_sends_full_task_past_200_chars():
    from services import tool_approvals
    from services.tool_executor import execute_tool, tool_turn_context

    long_tail = "FINAL_SENTINEL_REQUIREMENT_XYZ_98765"
    long_task = ("A" * 260) + " " + long_tail
    full_context = "Important architectural context that must not be dropped."
    full_reason = "Second opinion on concurrency edge cases."

    captured_messages: list[list[dict]] = []

    async def _fake_gemini(msgs, ws, **kwargs):
        captured_messages.append(msgs)
        await ws.send_json({"type": "token", "data": "Reviewed full request."})
        await ws.send_json({"type": "done"})
        return "Reviewed full request."

    with (
        patch("services.policy_enforcement.get_isolation_level", return_value="open"),
        patch(
            "services.settings_store.settings_store.get",
            side_effect=lambda k, d=None: False if k == "allow_auto_cross_model_delegation" else d,
        ),
        patch("services.chat_providers.chat_service.stream_gemini", side_effect=_fake_gemini),
    ):
        with tool_turn_context(websocket=None, tab_id="tab-handoff", provider="claude", depth=0):
            preview = await execute_tool(
                "delegate_to_model",
                {
                    "target": "gemini",
                    "task": long_task,
                    "context": full_context,
                    "reason": full_reason,
                },
            )
            aid = _extract_approval_id(preview)

        outcome = await tool_approvals.approve_and_continue(aid, headless=True)

    assert outcome["ok"] is True
    assert outcome["status"] == "completed"
    assert len(captured_messages) == 1
    sent_prompt = captured_messages[0][0]["content"]
    assert long_task in sent_prompt
    assert long_tail in sent_prompt
    assert full_context in sent_prompt
    assert full_reason in sent_prompt


@pytest.mark.asyncio
async def test_approved_handoff_rejects_tampering_past_200_chars():
    from services import tool_approvals
    from services.tool_executor import execute_tool, tool_turn_context

    base = "B" * 220
    original_task = base + " original ending"
    tampered_task = base + " tampered ending"

    with (
        patch("services.policy_enforcement.get_isolation_level", return_value="open"),
        patch(
            "services.settings_store.settings_store.get",
            side_effect=lambda k, d=None: False if k == "allow_auto_cross_model_delegation" else d,
        ),
        patch("services.chat_providers.chat_service.stream_gemini") as mock_gem,
    ):
        with tool_turn_context(websocket=None, tab_id="tab-handoff", provider="claude", depth=0):
            preview = await execute_tool(
                "delegate_to_model",
                {"target": "gemini", "task": original_task},
            )
            aid = _extract_approval_id(preview)
            assert tool_approvals.approve(aid) is True

            result = await execute_tool(
                "delegate_to_model",
                {"target": "gemini", "task": tampered_task, "approval_id": aid},
            )

    assert "not approved" in result.lower()
    mock_gem.assert_not_called()


# ---------------------------------------------------------------------------
# Item 23b: Approved monitors really start and survive a restart
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_approved_monitor_headless_actually_starts_and_runs(tmp_path, monkeypatch):
    from services import parked_tasks_store as pts_mod
    from services import tool_approvals
    from services.parked_tasks_store import ParkedTasksStore
    from services.tool_executor import execute_tool

    marker = tmp_path / "monitor_ran.txt"
    parked_file = tmp_path / "parked_tasks.json"
    monkeypatch.setattr(pts_mod, "_PARKED_FILE", parked_file)
    fresh_store = ParkedTasksStore()
    monkeypatch.setattr(pts_mod, "parked_tasks_store", fresh_store)

    # Simulate headless approval (no active WebSocket context).
    fresh_store.set_context("tab-mon", None)  # type: ignore[arg-type]

    args = {
        "label": "Headless build watch",
        "command": f"echo STARTED > {marker} && echo READY_TOKEN",
        "pattern": "READY_TOKEN",
        "timeout_seconds": 10,
    }
    preview = await execute_tool("chat_monitor", args)
    aid = _extract_approval_id(preview)

    outcome = await tool_approvals.approve_and_continue(aid, headless=True)
    assert outcome["ok"] is True
    assert outcome["status"] == "completed"

    # Wait briefly for the background monitor subprocess to run and match.
    for _ in range(40):
        if marker.exists() and fresh_store.get_active() == []:
            break
        await asyncio.sleep(0.05)

    assert marker.exists(), "Approved monitor never actually started its subprocess"
    assert "STARTED" in marker.read_text(encoding="utf-8")
    assert fresh_store.get_active() == []


@pytest.mark.asyncio
async def test_monitor_survives_restart_and_resumes_from_disk(tmp_path, monkeypatch):
    from services import parked_tasks_store as pts_mod
    from services.parked_tasks_store import ParkedTask, ParkedTasksStore

    marker = tmp_path / "restarted_monitor.txt"
    parked_file = tmp_path / "parked_tasks.json"
    monkeypatch.setattr(pts_mod, "_PARKED_FILE", parked_file)

    now = time.time()
    persisted_task = ParkedTask(
        id="mon-restart-1",
        tab_id="tab-restart",
        label="Survive restart",
        kind="monitor",
        wakeup_at=None,
        command=f"echo RESUMED > {marker} && echo DONE_MARKER",
        pattern="DONE_MARKER",
        timeout_s=10.0,
        created_at=now,
        folder=str(tmp_path),
    )
    parked_file.write_text(
        json.dumps([persisted_task.__dict__], indent=2),
        encoding="utf-8",
    )

    # Simulate backend restart by constructing a brand new ParkedTasksStore.
    # load() must be pure read-only and must NOT auto-spawn the monitor yet.
    restarted_store = ParkedTasksStore()
    await asyncio.sleep(0.1)
    assert not marker.exists(), "ParkedTasksStore.__init__/_load must not auto-start monitors"
    assert len(restarted_store.get_active()) == 1
    await asyncio.sleep(0.05)
    assert not marker.exists(), "Passive get_active() read must not auto-start monitors"

    # Explicitly start restored monitors (called by main.py only after lock acquisition).
    started = restarted_store.start_restored_monitors()
    assert started == ["mon-restart-1"]

    for _ in range(40):
        if marker.exists() and restarted_store.get_active() == []:
            break
        await asyncio.sleep(0.05)

    assert marker.exists(), "Persisted monitor did not resume after start_restored_monitors()"
    assert "RESUMED" in marker.read_text(encoding="utf-8")
    assert restarted_store.get_active() == []


@pytest.mark.asyncio
async def test_expired_monitor_does_not_spawn_command(tmp_path, monkeypatch):
    """BLOCKER 6: Already-expired persisted monitors must not spawn their command."""
    from services import parked_tasks_store as pts_mod
    from services.parked_tasks_store import ParkedTask, ParkedTasksStore

    marker = tmp_path / "should_not_run.txt"
    parked_file = tmp_path / "parked_tasks.json"
    monkeypatch.setattr(pts_mod, "_PARKED_FILE", parked_file)

    expired_task = ParkedTask(
        id="mon-expired-1",
        tab_id="tab-exp",
        label="Already expired",
        kind="monitor",
        wakeup_at=None,
        command=f"echo RAN > {marker}",
        pattern="RAN",
        timeout_s=10.0,
        created_at=time.time() - 60.0,
        folder=str(tmp_path),
    )
    parked_file.write_text(json.dumps([expired_task.__dict__]), encoding="utf-8")

    store = ParkedTasksStore()
    store.start_restored_monitors()
    await asyncio.sleep(0.15)

    assert not marker.exists(), "Expired monitor must never spawn its command"
    assert store.get_active() == []
    pending = store.get_pending_deliveries("tab-exp")
    assert len(pending) == 1
    assert "expired" in (pending[0].result_message or "").lower()


@pytest.mark.asyncio
async def test_monitor_result_delivers_only_to_owning_tab_and_persists_until_delivered(
    tmp_path, monkeypatch
):
    """SHOULD 8: Never deliver to another tab; keep persisted until owning tab receives it."""
    from services import parked_tasks_store as pts_mod
    from services.parked_tasks_store import ParkedTask, ParkedTasksStore

    parked_file = tmp_path / "parked_tasks.json"
    monkeypatch.setattr(pts_mod, "_PARKED_FILE", parked_file)

    store = ParkedTasksStore()

    other_tab_frames: list[dict] = []
    owner_tab_frames: list[dict] = []

    async def other_ws(msg: dict) -> None:
        other_tab_frames.append(msg)

    fail_first = {"fail": True}

    async def owner_ws(msg: dict) -> None:
        if fail_first["fail"]:
            raise RuntimeError("socket disconnected")
        owner_tab_frames.append(msg)

    # Connect an unrelated tab first.
    store.set_context("tab-other", other_ws)

    task = ParkedTask(
        id="mon-owner-1",
        tab_id="tab-owner",
        label="Owner build",
        kind="monitor",
        wakeup_at=None,
        command="echo READY_OK",
        pattern="READY_OK",
        timeout_s=10.0,
        created_at=time.time(),
        folder=str(tmp_path),
    )
    store.park(task)
    store.schedule_monitor_timer(task, None)

    for _ in range(40):
        if store.get_pending_deliveries("tab-owner"):
            break
        await asyncio.sleep(0.05)

    # Unrelated tab must NEVER receive the monitor result.
    assert other_tab_frames == []
    # Result must remain persisted on disk while owning tab is disconnected.
    persisted = json.loads(parked_file.read_text(encoding="utf-8"))
    assert len(persisted) == 1
    assert persisted[0]["id"] == "mon-owner-1"
    assert persisted[0]["pending_delivery"] is True

    # Owning tab connects, but first delivery attempt fails -> must stay persisted!
    store.set_context("tab-owner", owner_ws)
    await asyncio.sleep(0.1)
    assert owner_tab_frames == []
    persisted_after_fail = json.loads(parked_file.read_text(encoding="utf-8"))
    assert len(persisted_after_fail) == 1

    # Owning tab reconnects and succeeds -> delivered and removed from persistent storage!
    fail_first["fail"] = False
    store.set_context("tab-owner", owner_ws)
    for _ in range(40):
        if any(m.get("type") == "task_resumed" for m in owner_tab_frames):
            break
        await asyncio.sleep(0.05)

    assert any(m.get("type") == "task_resumed" and m.get("tab_id") == "tab-owner" for m in owner_tab_frames)
    assert other_tab_frames == []
    assert store.get_pending_deliveries("tab-owner") == []
    assert json.loads(parked_file.read_text(encoding="utf-8")) == []


# ---------------------------------------------------------------------------
# Item 24: Corrupt JSON quarantine + fail-closed on read/move errors + reminders
# ---------------------------------------------------------------------------


def test_quarantine_corrupt_file_raises_when_rename_fails(tmp_path, monkeypatch):
    from services import atomic_io

    broken = tmp_path / "store.json"
    broken.write_text("{corrupt", encoding="utf-8")

    def _fail_replace(src, dst):
        raise PermissionError("directory is read-only")

    monkeypatch.setattr(os, "replace", _fail_replace)

    with pytest.raises(PermissionError):
        atomic_io.quarantine_corrupt_file(broken)

    assert broken.exists()
    assert broken.read_text(encoding="utf-8") == "{corrupt"


def test_locked_json_load_raises_on_unreadable_file_and_failed_quarantine(tmp_path, monkeypatch):
    from services import atomic_io

    # 1. File exists but cannot be read -> MUST raise OSError, never return empty default.
    unreadable = tmp_path / "unreadable.json"
    unreadable.write_text(json.dumps([{"id": "keep"}]), encoding="utf-8")

    orig_read_text = Path.read_text

    def _fail_read(self, *args, **kwargs):
        if self == unreadable:
            raise PermissionError("cannot read")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _fail_read)
    with pytest.raises(PermissionError):
        atomic_io.locked_json_load(unreadable, list)
    assert unreadable.exists()
    assert list(tmp_path.glob("unreadable.json.corrupt.*")) == []

    # 2. File is corrupt AND quarantine rename fails -> MUST raise OSError.
    corrupt = tmp_path / "stuck_corrupt.json"
    corrupt.write_text("{broken", encoding="utf-8")

    def _fail_replace(src, dst):
        raise OSError("cannot rename")

    monkeypatch.setattr(os, "replace", _fail_replace)
    with pytest.raises(OSError):
        atomic_io.locked_json_load(corrupt, list)
    assert corrupt.exists()
    assert corrupt.read_text(encoding="utf-8") == "{broken"


def test_reminders_quarantines_corrupt_file_and_stops_saving_on_io_error(tmp_path, monkeypatch):
    import services.reminders as rem

    store_path = tmp_path / "reminders.json"
    monkeypatch.setattr(rem, "REMINDERS_PATH", store_path)

    # 1. Damaged JSON is quarantined aside, not silently wiped.
    store_path.write_text("{damaged json", encoding="utf-8")
    assert rem.list_all() == []
    quarantined = list(tmp_path.glob("reminders.json.corrupt.*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "{damaged json"

    # Creating a new reminder after quarantine works cleanly.
    fire = datetime.now(timezone.utc) + timedelta(hours=1)
    created = rem.create_reminder(text="Call vet", fire_at_utc=fire)
    assert len(rem.list_all()) == 1
    assert rem.list_all()[0]["id"] == created["id"]

    # 2. Unreadable reminders.json stops create_reminder from overwriting existing data.
    orig_bytes = store_path.read_text(encoding="utf-8")
    orig_read_text = Path.read_text

    def _fail_read(self, *args, **kwargs):
        if self == store_path:
            raise PermissionError("locked")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _fail_read)
    with pytest.raises(PermissionError):
        rem.create_reminder(text="Should not wipe", fire_at_utc=fire)

    monkeypatch.setattr(Path, "read_text", orig_read_text)
    assert store_path.read_text(encoding="utf-8") == orig_bytes


@pytest.mark.asyncio
async def test_tracking_ws_false_delivery_keeps_parked_task_pending_until_reconnect(
    tmp_path, monkeypatch
):
    """BLOCKER 4: _TerminalTrackingWS.send_json returns False when delivery fails, keeping parked task pending."""
    from routers.chat import _TerminalTrackingWS
    from services import parked_tasks_store as pts_mod
    from services.parked_tasks_store import ParkedTask, ParkedTasksStore

    parked_file = tmp_path / "parked_tasks.json"
    monkeypatch.setattr(pts_mod, "_PARKED_FILE", parked_file)
    store = ParkedTasksStore()

    class _DeadWS:
        async def send_json(self, data: dict) -> None:
            raise RuntimeError("socket closed")

    class _LiveWS:
        def __init__(self) -> None:
            self.frames: list[dict] = []

        async def send_json(self, data: dict) -> None:
            self.frames.append(data)

    dead_tracking_ws = _TerminalTrackingWS(_DeadWS(), tab_id="tab-b4")
    # _TerminalTrackingWS swallows socket errors internally, so it MUST return False.
    assert await dead_tracking_ws.send_json({"type": "ping"}) is False

    task = ParkedTask(
        id="wake-b4-1",
        tab_id="tab-b4",
        label="Reconnect check",
        kind="wakeup",
        wakeup_at=time.time() + 1.0,
        command=None,
        pattern=None,
        timeout_s=0.0,
        created_at=time.time(),
    )
    store.park(task)

    delivered = await store._complete_and_deliver(
        task,
        dead_tracking_ws.send_json,
        "Timer finished while socket was dead.",
    )
    assert delivered is False

    # Task must remain pending_delivery=True with result_message on disk.
    pending = store.get_pending_deliveries("tab-b4")
    assert len(pending) == 1
    assert pending[0].result_message == "Timer finished while socket was dead."
    persisted = json.loads(parked_file.read_text(encoding="utf-8"))
    assert len(persisted) == 1
    assert persisted[0]["pending_delivery"] is True
    assert persisted[0]["result_message"] == "Timer finished while socket was dead."

    # Reconnect with a live _TerminalTrackingWS -> send_json returns True and clears the task.
    live_inner = _LiveWS()
    live_tracking_ws = _TerminalTrackingWS(live_inner, tab_id="tab-b4")
    store.set_context("tab-b4", live_tracking_ws.send_json)

    for _ in range(40):
        if any(f.get("type") == "task_resumed" for f in live_inner.frames):
            break
        await asyncio.sleep(0.05)

    assert any(f.get("type") == "task_resumed" for f in live_inner.frames)
    assert store.get_pending_deliveries("tab-b4") == []
    assert json.loads(parked_file.read_text(encoding="utf-8")) == []
