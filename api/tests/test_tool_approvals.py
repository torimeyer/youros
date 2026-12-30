"""Tests for the one-time tool approval store and its endpoint (router: tool_approvals)."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import tool_approvals as approvals_router
from services import tool_approvals


@pytest.fixture(autouse=True)
def _clear():
    tool_approvals._reset_for_tests()
    yield
    tool_approvals._reset_for_tests()


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(approvals_router.router, prefix="/api")
    return TestClient(app)


# ---- Existing backward-compatibility tests ----


def test_consume_requires_approval_and_burns_once():
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is False
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert tool_approvals.approve(aid)
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is True
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is False


def test_consume_rejects_other_tool_or_args():
    aid = tool_approvals.request_approval("send_email", {"to": "a@x.com", "subject": "s", "body": "b"})
    tool_approvals.approve(aid)
    assert tool_approvals.consume(aid, "send_email", {"to": "evil@x.com", "subject": "s", "body": "b"}) is False


def test_expired_approval_is_refused(monkeypatch):
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    tool_approvals.approve(aid)
    real_time = tool_approvals.time.time
    monkeypatch.setattr(tool_approvals.time, "time", lambda: real_time() + tool_approvals.APPROVAL_TTL_SECONDS + 1)
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is False


def test_deny_endpoint_drops_request(client):
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert client.post(f"/api/chat/tool-approvals/{aid}/deny").status_code == 200
    assert client.post(f"/api/chat/tool-approvals/{aid}/approve").status_code == 404


def test_approve_endpoint(client):
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert client.post(f"/api/chat/tool-approvals/{aid}/approve").json()["ok"] is True
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is True


# ---- Phase D: Remote approvals, safe summaries, and server-side continuation ----


def test_list_pending_builds_safe_summaries_without_leaking_secrets():
    cmd_id = tool_approvals.request_approval(
        "run_command",
        {"command": "curl -H 'Authorization: Bearer secret_token_12345' https://example.com --token=sk-live1234567890abcdef"},
        chat_id="tab-1",
        run_id="run-1",
    )
    email_id = tool_approvals.request_approval(
        "send_email",
        {"to": "alex@example.com", "subject": "Launch notes", "body": "TOP SECRET BODY CONTENT"},
    )
    write_id = tool_approvals.request_approval(
        "write_file",
        {"path": "notes/plan.md", "content": "PRIVATE_API_KEY=ghp_1234567890abcdef"},
    )

    pending = tool_approvals.list_pending()
    by_id = {item["approval_id"]: item for item in pending}
    assert set(by_id.keys()) == {cmd_id, email_id, write_id}

    cmd_item = by_id[cmd_id]
    assert cmd_item["status"] == "pending"
    assert cmd_item["chat_id"] == "tab-1"
    assert cmd_item["run_id"] == "run-1"
    assert "secret_token_12345" not in cmd_item["summary"]
    assert "sk-live1234567890abcdef" not in cmd_item["summary"]
    assert "[REDACTED]" in cmd_item["summary"]
    assert "args" not in cmd_item
    assert "_on_approve" not in cmd_item

    email_item = by_id[email_id]
    assert "alex@example.com" in email_item["summary"]
    assert "Launch notes" in email_item["summary"]
    assert "TOP SECRET BODY CONTENT" not in email_item["summary"]

    write_item = by_id[write_id]
    assert "notes/plan.md" in write_item["summary"]
    assert "ghp_1234567890abcdef" not in write_item["summary"]


def test_headless_approve_and_continue_executes_once_and_records_chat_outcome(monkeypatch):
    calls: list[str] = []
    chat_notes: list[dict] = []

    async def _run_action():
        calls.append("ran")
        return "Deploy finished cleanly"

    from services import chat_history_store

    def _fake_append(tab_id, user_message, assistant_message, **kwargs):
        chat_notes.append({"tab_id": tab_id, "user_message": user_message, "assistant_message": assistant_message})
        return {}

    monkeypatch.setattr(chat_history_store, "append_server_turn", _fake_append)

    aid = tool_approvals.request_approval(
        "run_command",
        {"command": "npm run deploy"},
        chat_id="tab-phone-1",
        run_id="run-42",
        on_approve=_run_action,
    )

    first = asyncio.run(tool_approvals.approve_and_continue(aid))
    assert first["ok"] is True
    assert first["status"] == "completed"
    assert first["execution_result"] == "Deploy finished cleanly"
    assert calls == ["ran"]

    # Double-approve must never re-execute.
    second = asyncio.run(tool_approvals.approve_and_continue(aid))
    assert second["ok"] is False
    assert second["already_decided"] is True
    assert second["status"] == "completed"
    assert calls == ["ran"]

    # Status remains visible as completed, and no longer pending.
    status = tool_approvals.get_status(aid)
    assert status is not None
    assert status["status"] == "completed"
    assert status["execution_result"] == "Deploy finished cleanly"
    assert tool_approvals.list_pending() == []

    # Outcome note was appended to chat history for cross-device sync.
    assert len(chat_notes) == 1
    assert chat_notes[0]["tab_id"] == "tab-phone-1"
    # The note says what happened in plain words. Raw output stays in the record.
    assert chat_notes[0]["assistant_message"]["content"] == "Done: Run command: npm run deploy"


def test_headless_continue_via_tool_executor_without_callback(monkeypatch):
    executed: list[tuple[str, dict]] = []

    async def _fake_execute_tool(name: str, input_data: dict) -> str:
        # Simulate tool_executor consuming the approval id internally.
        aid = input_data.get("approval_id", "")
        args_without_id = {k: v for k, v in input_data.items() if k != "approval_id"}
        assert tool_approvals.consume(aid, name, args_without_id) is True
        # Second consume must fail even inside execution.
        assert tool_approvals.consume(aid, name, args_without_id) is False
        executed.append((name, args_without_id))
        return "command stdout ok"

    from services import tool_executor

    monkeypatch.setattr(tool_executor, "execute_tool", _fake_execute_tool)

    aid = tool_approvals.request_approval("run_command", {"command": "pytest -q"})
    result = asyncio.run(tool_approvals.approve_and_continue(aid, headless=True))

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["execution_result"] == "command stdout ok"
    assert executed == [("run_command", {"command": "pytest -q"})]

    # Refuses second approval.
    again = asyncio.run(tool_approvals.approve_and_continue(aid, headless=True))
    assert again["ok"] is False
    assert len(executed) == 1


def test_double_approve_refused():
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert tool_approvals.approve(aid) is True
    assert tool_approvals.approve(aid) is False


def test_deny_keeps_tombstone_and_prevents_execution():
    ran = False

    def _cb():
        nonlocal ran
        ran = True
        return "should not run"

    aid = tool_approvals.request_approval("run_command", {"command": "rm -rf tmp"}, on_approve=_cb)
    assert tool_approvals.deny(aid) is True
    assert tool_approvals.deny(aid) is False
    assert tool_approvals.list_pending() == []

    # Clients polling status see "denied" instead of None/404.
    status = tool_approvals.get_status(aid)
    assert status is not None
    assert status["status"] == "denied"

    # Cannot approve, continue, or consume after deny.
    assert tool_approvals.approve(aid) is False
    assert tool_approvals.consume(aid, "run_command", {"command": "rm -rf tmp"}) is False
    res = asyncio.run(tool_approvals.approve_and_continue(aid))
    assert res["ok"] is False
    assert res["status"] == "denied"
    assert ran is False


def test_expiration_transitions_to_expired_and_blocks_approval(monkeypatch):
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    real_time = tool_approvals.time.time
    monkeypatch.setattr(tool_approvals.time, "time", lambda: real_time() + tool_approvals.APPROVAL_TTL_SECONDS + 5)

    assert tool_approvals.list_pending() == []
    status = tool_approvals.get_status(aid)
    assert status is not None
    assert status["status"] == "expired"
    assert tool_approvals.approve(aid) is False
    res = asyncio.run(tool_approvals.approve_and_continue(aid))
    assert res["ok"] is False
    assert res["status"] == "expired"


def test_notification_hook_fires_on_request():
    received: list[dict] = []
    tool_approvals.set_notification_hook(lambda rec: received.append(rec))

    aid = tool_approvals.request_approval("send_email", {"to": "sam@example.com", "subject": "Hi", "body": "secret"})
    assert len(received) == 1
    assert received[0]["approval_id"] == aid
    assert "sam@example.com" in received[0]["summary"]
    assert "secret" not in received[0]["summary"]


def test_router_pending_status_approve_and_deny(client):
    ran = []

    async def _cb():
        ran.append(1)
        return "all good"

    aid_cb = tool_approvals.request_approval(
        "run_command",
        {"command": "echo hi"},
        summary="Run echo hi",
        on_approve=_cb,
    )
    aid_deny = tool_approvals.request_approval("write_file", {"path": "foo.txt", "content": "x"})

    pending_resp = client.get("/api/chat/tool-approvals/pending")
    assert pending_resp.status_code == 200
    ids = [a["approval_id"] for a in pending_resp.json()["approvals"]]
    assert ids == [aid_cb, aid_deny]

    status_resp = client.get(f"/api/chat/tool-approvals/{aid_cb}")
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "pending"
    assert status_resp.json()["has_continuation"] is True

    # Approve auto-continues because on_approve callback is registered.
    approve_resp = client.post(f"/api/chat/tool-approvals/{aid_cb}/approve")
    assert approve_resp.status_code == 200
    body = approve_resp.json()
    assert body["ok"] is True
    assert body["approval_id"] == aid_cb
    assert body["status"] == "completed"
    assert body["execution_result"] == "all good"
    assert ran == [1]

    # Second approve returns 404 and never double-executes.
    again_resp = client.post(f"/api/chat/tool-approvals/{aid_cb}/approve")
    assert again_resp.status_code == 404
    assert ran == [1]

    # Deny returns denied status and status endpoint shows denied tombstone.
    deny_resp = client.post(f"/api/chat/tool-approvals/{aid_deny}/deny")
    assert deny_resp.status_code == 200
    assert deny_resp.json() == {"ok": True, "approval_id": aid_deny, "status": "denied"}

    denied_status = client.get(f"/api/chat/tool-approvals/{aid_deny}")
    assert denied_status.status_code == 200
    assert denied_status.json()["status"] == "denied"

    # Unknown id returns 404.
    assert client.get("/api/chat/tool-approvals/does-not-exist").status_code == 404


def test_router_failed_continuation_records_error(client):
    async def _boom():
        raise RuntimeError("disk full")

    aid = tool_approvals.request_approval("run_command", {"command": "dd"}, on_approve=_boom)
    resp = client.post(f"/api/chat/tool-approvals/{aid}/approve")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["status"] == "failed"
    assert "disk full" in data["execution_error"]

    status = client.get(f"/api/chat/tool-approvals/{aid}").json()
    assert status["status"] == "failed"
    assert "disk full" in status["execution_error"]


def test_list_pending_and_status_include_untruncated_redacted_full_action(client):
    long_cmd = (
        "echo starting_very_long_preflight_check_sequence "
        "&& echo checking_all_subsystems_before_cleanup "
        "&& curl -H 'Authorization: Bearer secret_tok_987654' --token=sk-live1234567890abcdef https://example.com "
        "&& rm -rf /tmp/foo"
    )
    assert len(long_cmd) > 150

    aid = tool_approvals.request_approval("run_command", {"command": long_cmd}, chat_id="tab-42")

    pending = client.get("/api/chat/tool-approvals/pending").json()["approvals"]
    assert len(pending) == 1
    item = pending[0]
    assert item["approval_id"] == aid
    # Summary stays concise (truncated), while full_action reveals the complete tail!
    assert len(item["summary"]) <= 140
    assert "rm -rf /tmp/foo" in item["full_action"]
    assert "secret_tok_987654" not in item["full_action"]
    assert "sk-live1234567890abcdef" not in item["full_action"]
    assert "[REDACTED]" in item["full_action"]

    status = client.get(f"/api/chat/tool-approvals/{aid}").json()
    assert status["full_action"] == item["full_action"]
    assert "rm -rf /tmp/foo" in status["full_action"]


def test_tool_executor_approval_preview_passes_chat_id_from_context():
    from services import tool_executor
    from services.parked_tasks_store import parked_tasks_store

    parked_tasks_store.set_context("chat-tab-99", None)
    try:
        preview = tool_executor._approval_preview(
            "run_command",
            {"command": "rm -rf /tmp/demo"},
            "running shell command: `rm -rf /tmp/demo`",
        )
    finally:
        parked_tasks_store.set_context("", None)

    assert "approval_id:" in preview
    pending = tool_approvals.list_pending()
    assert len(pending) == 1
    assert pending[0]["chat_id"] == "chat-tab-99"
    assert pending[0]["full_action"] == "rm -rf /tmp/demo"


# --- Honest results, long commands, one follow-up (phone chat, 2026-12-28) ---


@pytest.fixture
def notes(monkeypatch):
    from services import chat_history_store

    class Notes(list):
        details: list[str] = []

    seen = Notes()
    seen.details = []

    def save(tab_id, user_message, assistant_message, **kw):
        seen.append(assistant_message["content"])
        if "detail" in assistant_message:
            seen.details.append(assistant_message["detail"])
        return {}

    monkeypatch.setattr(chat_history_store, "append_server_turn", save)
    return seen


def _approve_command(command: str, purpose: str = "", **kw):
    aid = tool_approvals.request_approval("run_command", {"command": command}, chat_id="t", purpose=purpose)
    return aid, tool_approvals.approve_and_run(aid, **kw)


@pytest.mark.asyncio
async def test_a_failed_command_says_so_even_behind_a_pipe(notes):
    # A real build failed, but "| tail" made it look like it had worked.
    aid, run = _approve_command("(echo \"error: 'App.xcworkspace' does not exist.\"; exit 66) | tail -5", "Build the app")
    result = await run
    assert result["status"] == "failed" and result["succeeded"] is False
    assert "App.xcworkspace" in result["execution_error"]
    # What it printed is kept apart, so it never reads as the assistant's words.
    assert notes == ["That didn't work: Build the app"]
    assert notes.details == ["error: 'App.xcworkspace' does not exist."]
    assert tool_approvals.get_status(aid)["succeeded"] is False


@pytest.mark.asyncio
async def test_a_pipe_that_stops_reading_early_is_not_a_failure(notes):
    _, run = _approve_command("yes | head -1", "Say yes")
    assert (await run)["succeeded"] is True
    assert notes == ["Done: Say yes"]


@pytest.mark.asyncio
async def test_a_long_command_keeps_running_after_the_phone_gets_its_answer(notes):
    aid, run = _approve_command("sleep 0.6; echo built", "Build the app", wait=0.1)
    assert (await run)["status"] == "executing"
    assert tool_approvals.claim_follow_up(aid) is None  # not finished yet
    for _ in range(40):
        await asyncio.sleep(0.05)
        if tool_approvals.get_status(aid)["status"] == "completed":
            break
    assert "built" in tool_approvals.get_status(aid)["execution_result"]


@pytest.mark.asyncio
async def test_only_one_device_carries_the_chat_on(notes):
    aid, run = _approve_command("echo hi")
    await run
    assert tool_approvals.claim_follow_up(aid)["execution_result"].startswith("hi")
    assert tool_approvals.claim_follow_up(aid) is None


def test_nothing_to_follow_up_after_deny_or_expiry(monkeypatch):
    denied = tool_approvals.request_approval("run_command", {"command": "make"})
    tool_approvals.deny(denied)
    assert tool_approvals.claim_follow_up(denied) is None


@pytest.mark.asyncio
async def test_two_taps_run_the_command_once(notes, tmp_path):
    out = tmp_path / "count"
    aid, first = _approve_command(f"echo x >> {out}")
    results = await asyncio.gather(first, tool_approvals.approve_and_run(aid))
    assert sorted(r["ok"] for r in results) == [False, True]
    assert out.read_text() == "x\n"


@pytest.mark.asyncio
async def test_a_command_that_runs_out_of_time_is_stopped_with_its_children(monkeypatch, tmp_path):
    from services import tool_executor

    monkeypatch.setattr(tool_executor, "APPROVED_COMMAND_TIMEOUT", 0.4)
    marker = tmp_path / "still-running"
    _, run = _approve_command(f"(sleep 1.2; touch {marker}) & wait")
    result = await run
    assert result["succeeded"] is False and "timed out" in result["execution_error"]
    await asyncio.sleep(1.2)
    assert not marker.exists()


@pytest.mark.asyncio
async def test_huge_output_keeps_the_end_and_the_exit_code(notes):
    _, run = _approve_command("head -c 3000000 /dev/zero | tr '\\0' a; echo; echo the-end; exit 3")
    result = await run
    assert result["succeeded"] is False
    assert "the-end" in result["execution_result"] and result["execution_result"].endswith("Exit code: 3")
    assert len(result["execution_result"]) <= 2000


def test_the_plain_label_never_replaces_the_real_command():
    aid = tool_approvals.request_approval("run_command", {"command": "rm -rf build"}, purpose="Tidy up")
    shown = tool_approvals.get_status(aid)
    assert shown["purpose"] == "Tidy up" and shown["full_action"] == "rm -rf build"
    assert "rm -rf build" in shown["summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command, code", [
    ("(echo tests failed; exit 7) | yes | head -1", "7"),  # a middle part was cut short, the first really failed
    ("yes | head -1 && echo deployed", "141"),  # the second half never ran
    ("yes | head -1 && echo x | cat", "141"),
    ("sh -c 'kill -PIPE $$'", "141"),  # died by itself, nobody cut it short
    ("(exit 141) | cat", "141"),  # cat never stops reading early
    ("echo hi | cat; exit 3", "3"),
    ("false | cat", "1"),
])
async def test_a_cut_short_pipe_never_hides_a_real_failure(notes, command, code):
    _, run = _approve_command(command)
    result = await run
    assert result["succeeded"] is False
    assert result["execution_result"].endswith(f"Exit code: {code}")


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    "yes | head -1", "cd / && yes | head -1", "true; yes | head -1", "echo done # note", "cat <<'X'\nhi\nX", "echo a \\",
])
async def test_ordinary_commands_still_work(notes, command):
    _, run = _approve_command(command)
    result = await run
    assert result["succeeded"] is True, result
    cut_short = "yes" in command
    assert ("cut short on purpose" in result["execution_result"]) is cut_short


@pytest.mark.asyncio
async def test_a_command_that_asks_a_question_does_not_hang(notes):
    _, run = _approve_command("read -r answer; echo \"answer=[$answer]\"")
    assert "answer=[]" in (await asyncio.wait_for(run, 3))["execution_result"]


@pytest.mark.asyncio
async def test_a_stopped_command_gets_to_tidy_up(notes, tmp_path):
    lock = tmp_path / "index.lock"
    aid, run = _approve_command(f"touch {lock}; trap 'rm -f {lock}; exit 1' TERM; sleep 30 & wait", wait=0.3)
    assert (await run)["status"] == "executing"
    assert lock.exists()
    assert await tool_approvals.stop(aid) is True
    record = tool_approvals.get_status(aid)
    assert record["status"] == "failed" and record["execution_error"] == "You stopped it."
    assert not lock.exists()
    assert await tool_approvals.stop(aid) is False


@pytest.mark.asyncio
async def test_stopping_right_away_still_answers_the_phone(notes):
    aid, run = _approve_command("sleep 30", wait=5)
    waiting = asyncio.create_task(run)
    await asyncio.sleep(0.2)
    assert await tool_approvals.stop(aid) is True
    assert (await asyncio.wait_for(waiting, 2))["execution_error"] == "You stopped it."


@pytest.mark.asyncio
async def test_a_second_tap_does_not_lose_the_running_command(notes):
    aid, first = _approve_command("sleep 0.5; echo built", wait=0.1)
    assert (await first)["status"] == "executing"
    assert (await tool_approvals.approve_and_run(aid))["ok"] is False
    assert aid in tool_approvals._running  # still held, and can still be stopped
    assert await tool_approvals.stop(aid) is True


@pytest.mark.asyncio
async def test_a_result_waits_for_its_own_chat_and_survives_a_dropped_device(notes, monkeypatch):
    aid, run = _approve_command("echo hi")
    await run
    assert tool_approvals.list_follow_ups("t") == [aid]
    assert tool_approvals.list_follow_ups("another chat") == []
    assert tool_approvals.claim_follow_up(aid, "another chat") is None
    assert tool_approvals.claim_follow_up(aid, "t")["execution_result"].startswith("hi")
    assert tool_approvals.list_follow_ups("t") == []

    # The phone dropped before sending it. A minute later it can be picked up.
    later = time.time() + 61
    monkeypatch.setattr(tool_approvals.time, "time", lambda: later)
    assert tool_approvals.list_follow_ups("t") == [aid]
    assert tool_approvals.claim_follow_up(aid, "t")
    tool_approvals.confirm_follow_up(aid)
    much_later = later + 600
    monkeypatch.setattr(tool_approvals.time, "time", lambda: much_later)
    assert tool_approvals.list_follow_ups("t") == []


def test_follow_up_and_stop_routes(client):
    assert client.get("/api/chat/tool-approvals/follow-ups", params={"chat_id": "t"}).json() == {"approval_ids": []}
    assert client.post("/api/chat/tool-approvals/nope/stop").status_code == 409
    assert client.post("/api/chat/tool-approvals/nope/follow-up", json={"chat_id": "t"}).status_code == 409


@pytest.mark.asyncio
async def test_an_older_phone_app_still_carries_the_chat_on_only_once(client, notes, monkeypatch):
    aid, run = _approve_command("echo hi")
    await run
    assert client.post(f"/api/chat/tool-approvals/{aid}/follow-up").status_code == 200
    later = time.time() + 120
    monkeypatch.setattr(tool_approvals.time, "time", lambda: later)
    assert tool_approvals.list_follow_ups("t") == []


@pytest.mark.asyncio
async def test_a_follow_up_is_accepted_once(notes):
    aid, run = _approve_command("echo hi")
    await run
    assert tool_approvals.confirm_follow_up(aid) is True
    assert tool_approvals.confirm_follow_up(aid) is False


@pytest.fixture
def two_projects(tmp_path, monkeypatch):
    """The installed app, with a project open that can be switched."""
    from pathlib import Path

    from services import tool_executor

    app = Path("/Applications/yourOS.app/Contents/Resources")
    folders = {n: tmp_path / n for n in ("treehouse", "youros")}
    for folder in folders.values():
        folder.mkdir()
    opened = {"now": folders["treehouse"]}
    monkeypatch.setattr("config.PROJECT_ROOT", app)
    monkeypatch.setattr(tool_executor, "WORKSPACE", app)
    monkeypatch.setattr("config.get_active_repo_path", lambda: opened["now"])
    monkeypatch.setattr(tool_executor, "_requires_edit_approval", lambda: True)
    return folders, opened


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, args", [
    ("run_command", {"command": "echo hi > made.txt"}),
    ("write_file", {"path": "made.txt", "content": "hi"}),
])
async def test_an_approval_stays_with_the_project_it_was_shown_for(two_projects, tool, args):
    from services import tool_executor

    folders, opened = two_projects
    preview = await tool_executor.execute_tool(tool, dict(args))
    aid = tool_approvals.list_pending()[0]["approval_id"]
    assert f"Project folder: {folders['treehouse'].resolve()}" in preview or f"Project folder: {folders['treehouse']}" in preview
    assert tool_approvals.list_pending()[0]["folder"].endswith("treehouse")

    opened["now"] = folders["youros"]  # she opens another project, then approves
    assert (await tool_approvals.approve_and_run(aid))["succeeded"] is True
    assert (folders["treehouse"] / "made.txt").read_text().strip() == "hi"
    assert not (folders["youros"] / "made.txt").exists()
    assert tool_executor._command_folder() == folders["youros"]  # back to normal afterwards


@pytest.mark.asyncio
async def test_an_approval_for_a_folder_that_is_gone_changes_nothing(two_projects):
    from services import tool_executor

    folders, opened = two_projects
    await tool_executor.execute_tool("run_command", {"command": "touch made.txt"})
    aid = tool_approvals.list_pending()[0]["approval_id"]
    opened["now"] = folders["youros"]
    folders["treehouse"].rmdir()
    result = await tool_approvals.approve_and_run(aid)
    assert result["succeeded"] is False and "is gone" in result["execution_error"]
    assert not (folders["youros"] / "made.txt").exists()


@pytest.mark.parametrize(
    "settings_payload",
    [
        {"notifications": {"Approval Needed": False}},
        {"notifications": {"approval_needed": False}},
        {"notify_approval_needed": False},
    ],
)
def test_approval_push_suppressed_when_approval_needed_disabled_while_in_app_record_stays(
    monkeypatch, settings_payload
):
    from services import push, settings_store

    dispatched: list[dict] = []
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(settings_store.settings_store, "load", lambda: settings_payload)
    monkeypatch.setattr(
        push.push_service,
        "dispatch_to_all",
        lambda **kwargs: dispatched.append(kwargs),
    )

    aid = tool_approvals.request_approval(
        "run_command",
        {"command": "rm -rf dist"},
        chat_id="tab-approval-off",
    )

    # Phone/push alert is suppressed when Approval Needed is off.
    assert dispatched == []

    # Mandatory in-app approval card state remains intact and pending.
    pending = tool_approvals.list_pending()
    assert len(pending) == 1
    assert pending[0]["approval_id"] == aid
    assert pending[0]["status"] == "pending"
    assert tool_approvals.get_status(aid)["status"] == "pending"


@pytest.mark.parametrize(
    "settings_payload",
    [
        {},
        {"notifications": {"Approval Needed": True}},
        {"notifications": {"approval_needed": True}},
    ],
)
def test_approval_push_sent_when_approval_needed_enabled(monkeypatch, settings_payload):
    from services import push, settings_store

    dispatched: list[dict] = []
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(settings_store.settings_store, "load", lambda: settings_payload)
    monkeypatch.setattr(
        push.push_service,
        "dispatch_to_all",
        lambda **kwargs: dispatched.append(kwargs),
    )

    aid = tool_approvals.request_approval(
        "run_command",
        {"command": "npm run build"},
        chat_id="tab-approval-on",
    )

    assert len(dispatched) == 1
    assert dispatched[0]["title"] == "Approval needed"
    assert dispatched[0]["tag"] == f"approval:{aid}"
    assert dispatched[0]["urgent"] is True


async def _approve(tool, args, folder):
    aid = tool_approvals.request_approval(tool, args, chat_id="tab-1", purpose="It", folder=str(folder))
    return await tool_approvals.approve_and_run(aid)


@pytest.mark.asyncio
async def test_an_action_that_did_nothing_is_never_called_done(notes, tmp_path):
    """A changed file, a refused commit and a failed email all used to say Done."""
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in (("user.name", "T"), ("user.email", "t@example.com")):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    note = tmp_path / "note.txt"
    write = {"path": str(note), "content": "one"}
    edit = {"path": str(note), "old_text": "one", "new_text": "two"}
    for tool, args, worked in (
        ("write_file", write, True), ("edit_file", edit, True), ("edit_file", edit, False),
        ("git_commit", {"message": "Add note"}, True), ("git_commit", {"message": "Again"}, False),
    ):
        result = await _approve(tool, args, tmp_path)
        assert result["succeeded"] is worked, (tool, result)
        assert notes[-1] == ("Done: It" if worked else "That didn't work: It")
    assert "nothing to commit" in result["execution_error"]

    email = {"to": "a@example.com", "subject": "Hi", "body": "Hello"}
    with patch("services.google_auth.is_authenticated", return_value=False):
        assert (await _approve("send_email", email, tmp_path))["succeeded"] is False
    google = patch("services.google_auth.is_authenticated", return_value=True), patch(
        "services.google_auth.get_email", return_value="me@example.com"), patch(
        "services.gmail_reply.has_send_scope", return_value=True)
    with google[0], google[1], google[2], patch("services.gmail_reply._build_gmail_service") as service:
        assert (await _approve("send_email", email, tmp_path))["succeeded"] is True
        service.return_value.users.side_effect = RuntimeError("offline")
        assert (await _approve("send_email", email, tmp_path))["succeeded"] is False
    with google[0], patch("services.gmail.trash_message", new=AsyncMock(side_effect=[None, RuntimeError("no"), None])):
        two = await _approve("delete_emails", {"ids": ["a", "b"], "permanent": False}, tmp_path)
        one = await _approve("delete_emails", {"ids": ["c"], "permanent": False}, tmp_path)
    assert two["succeeded"] is False and one["succeeded"] is True


@pytest.fixture
def mailbox(tmp_path):
    """A Gmail that sends only when told to, and never for real."""
    import threading

    sending, let_go = threading.Event(), threading.Event()
    google = MagicMock()

    def send():
        sending.set()
        let_go.wait(5)
        if google.fails:
            raise google.fails
        return {"id": "1"}

    google.fails = None
    google.users().messages().send().execute.side_effect = send
    with patch("services.google_auth.is_authenticated", return_value=True), patch(
        "services.google_auth.get_email", return_value="me@example.com"
    ), patch("services.gmail_reply.has_send_scope", return_value=True), patch(
        "services.gmail_reply._build_gmail_service", return_value=google
    ):
        yield google, sending, let_go
        let_go.set()


EMAIL = {"to": "a@example.com", "subject": "Hi", "body": "Hello"}


@pytest.mark.asyncio
async def test_stop_never_hides_an_email_that_was_sent(notes, mailbox):
    """It used to say "you stopped it" while the email went out, so people sent it twice."""
    _google, sending, let_go = mailbox
    aid = tool_approvals.request_approval("send_email", EMAIL, chat_id="tab-1", purpose="Email Sam")
    running = asyncio.create_task(tool_approvals.approve_and_run(aid))
    await asyncio.to_thread(sending.wait, 5)
    stopping = asyncio.create_task(tool_approvals.stop(aid))
    await asyncio.sleep(0.05)
    let_go.set()
    await stopping
    assert (await running)["succeeded"] is True
    assert notes == ["Done: Email Sam"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error, says", [
    (TimeoutError("read timed out"), "Look in your Sent folder"),
    (ConnectionRefusedError("refused"), "Could not send email"),
])
async def test_an_email_that_may_have_gone_out_says_so(notes, mailbox, error, says):
    google, _sending, let_go = mailbox
    google.fails = error
    let_go.set()
    aid = tool_approvals.request_approval("send_email", EMAIL, chat_id="tab-1", purpose="Email Sam")
    result = await tool_approvals.approve_and_run(aid)
    assert result["succeeded"] is False and says in result["execution_error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("breaks", [False, True])
async def test_stopping_a_delete_reports_what_was_and_was_not_deleted(notes, breaks):
    """A delete that failed after Stop used to forget the Stop, and the rest were deleted."""
    started, let_go, asked = asyncio.Event(), asyncio.Event(), []

    async def trash(message_id):
        started.set()
        await let_go.wait()
        asked.append(message_id)
        if breaks:
            raise TimeoutError("lost connection")

    aid = tool_approvals.request_approval("delete_emails", {"ids": ["a", "b", "c"], "permanent": False}, chat_id="tab-1")
    with patch("services.google_auth.is_authenticated", return_value=True), patch("services.gmail.trash_message", new=trash):
        running = asyncio.create_task(tool_approvals.approve_and_run(aid))
        await started.wait()
        stopping = asyncio.create_task(tool_approvals.stop(aid))
        await asyncio.sleep(0.02)
        let_go.set()
        await stopping
        result = await running
    assert asked == ["a"] and result["succeeded"] is False
    assert f"{0 if breaks else 1} of 3 messages moved to Trash" in result["execution_error"]


@pytest.mark.asyncio
async def test_a_commit_with_odd_letters_in_its_output_still_counts(notes, tmp_path):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in (("user.name", "T"), ("user.email", "t@example.com")):
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    hook = tmp_path / ".git/hooks/post-commit"
    hook.write_bytes(b"#!/bin/sh\nprintf '\\377\\376'\nprintf '\\377' >&2\n")
    hook.chmod(0o755)
    (tmp_path / "a.txt").write_text("x")
    assert (await _approve("git_commit", {"message": "Add"}, tmp_path))["succeeded"] is True


def test_another_models_answer_is_judged_by_what_happened_not_its_first_word():
    assert tool_approvals._tool_failed("delegate_to_model", "Gemini returned an empty response.") is True
    assert tool_approvals._tool_failed("delegate_to_model", tool_approvals.Worked("Error handling is fine.")) is False


def _repo(folder, hook="", script=""):
    import subprocess

    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    for key, value in (("user.name", "T"), ("user.email", "t@example.com")):
        subprocess.run(["git", "-C", str(folder), "config", key, value], check=True)
    if hook:
        path = folder / ".git/hooks" / hook
        path.write_text(f"#!/bin/sh\ntouch {folder}/.git/began\n{script}\n")
        path.chmod(0o755)
    (folder / "a.txt").write_text("x")
    return lambda: subprocess.run(
        ["git", "-C", str(folder), "log", "--format=%s"], capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.asyncio
@pytest.mark.parametrize("ends_by", ["time", "stop"])
@pytest.mark.parametrize("hook, made", [("post-commit", True), ("pre-commit", False)])
async def test_a_commit_that_is_cut_short_says_what_git_really_did(monkeypatch, notes, tmp_path, hook, made, ends_by):
    """A slow step after the commit used to be reported as a failed commit."""
    from services import tool_executor

    log = _repo(tmp_path, hook, "sleep 20")
    monkeypatch.setattr(tool_executor, "_COMMIT_TIMEOUT", 1 if ends_by == "time" else 60)
    aid = tool_approvals.request_approval("git_commit", {"message": "Add it"}, chat_id="tab-1", folder=str(tmp_path))
    running = asyncio.create_task(tool_approvals.approve_and_run(aid, wait=30))
    if ends_by == "stop":
        while not (tmp_path / ".git/began").exists():
            await asyncio.sleep(0.02)
        await tool_approvals.stop(aid)
    result = await running
    assert log() == ("Add it" if made else "")
    if ends_by == "stop":
        result = tool_approvals.get_status(aid)
    assert result["succeeded"] is made, result


@pytest.mark.asyncio
async def test_a_normal_first_commit_still_works(notes, tmp_path):
    log = _repo(tmp_path)
    assert (await _approve("git_commit", {"message": "First"}, tmp_path))["succeeded"] is True
    assert log() == "First"


@pytest.mark.asyncio
@pytest.mark.parametrize("same_words", [False, True])
async def test_another_agents_commit_is_never_taken_for_this_one(monkeypatch, notes, tmp_path, same_words):
    import subprocess

    from services import tool_executor

    log = _repo(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "--allow-empty", "-m", "Start"], check=True)
    # While this commit waits on its checks, another agent commits.
    hook = tmp_path / ".git/hooks/pre-commit"
    other = "Add it" if same_words else "Somebody else's work"
    hook.write_text(
        f'#!/bin/sh\n[ -n "$OTHER" ] && exit 0\nunset GIT_INDEX_FILE\n'
        f'tree=$(git rev-parse HEAD^{{tree}}); sha=$(git commit-tree "$tree" -p HEAD -m "{other}")\n'
        f'git update-ref HEAD "$sha"\nsleep 20\n'
    )
    hook.chmod(0o755)
    monkeypatch.setattr(tool_executor, "_COMMIT_TIMEOUT", 1)
    result = await _approve("git_commit", {"message": "Add it"}, tmp_path)
    assert log().splitlines()[0] == other
    assert "Could not confirm" in result["execution_error"]
    assert result["succeeded"] is False


@pytest.mark.asyncio
async def test_a_commit_message_git_tidies_up_is_still_ours(monkeypatch, notes, tmp_path):
    from services import tool_executor

    log = _repo(tmp_path, "post-commit", "sleep 20")
    monkeypatch.setattr(tool_executor, "_COMMIT_TIMEOUT", 1)
    result = await _approve("git_commit", {"message": "Add it  \n\n\n\nWhy: it was missing. \n"}, tmp_path)
    assert log() == "Add it"
    assert result["succeeded"] is True, result
