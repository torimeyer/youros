"""Integration checks for native app session reads and single-turn replies."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from routers import sessions
from services import native_ai_tasks
from tests.test_live_chats import (
    AG_ID, CLAUDE_ID, CODEX_ID, _antigravity, _claude, _codex, _codex_item, home,  # noqa: F401
)


@pytest.fixture
def project(home, monkeypatch):  # noqa: F811
    root = home / "my repo"
    root.mkdir()
    monkeypatch.setenv("YOUROS_HOME", str(home / ".youros"))
    monkeypatch.setattr(sessions, "get_effective_root", lambda: root)
    monkeypatch.setattr(sessions, "discover_external_runtime_sessions", AsyncMock(return_value=[]))
    return root


@pytest.mark.asyncio
async def test_project_tasks_and_fresh_detail(client, project):
    home = project.parent
    path = _codex(home, meta={"cwd": str(project)}, extra=[
        {"type": "event_msg", "payload": {"type": "plan_update", "plan": [{"step": "Check login"}]}},
        _codex_item({"type": "FileChange", "changes": [{"path": "file.py", "diff": "-old\n+new"}]}),
    ])
    path.touch()
    _claude(home, [
        {"type": "user", "message": {"content": "Other repo"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "TaskCreate", "input": {"subject": "Other"}}]}},
    ]).touch()
    tasks = (await client.get("/api/sessions/chats?include_tasks=true")).json()["native_tasks"]
    assert [s["session_id"] for s in tasks] == [CODEX_ID]
    detail = (await client.get(f"/api/sessions/chats/codex/{CODEX_ID}")).json()
    assert detail["task_plan"]["current_step"] == "Check login"
    assert detail["changed_files"]["additions"] == 1
    assert detail["changed_files"]["deletions"] == 1

    _antigravity(home)
    task = home / ".gemini/antigravity/brain" / AG_ID / "task.md"
    task.write_text("- [ ] Test")
    url = f"/api/sessions/chats/antigravity/{AG_ID}"
    assert (await client.get(url)).json()["task_plan"]["completed"] == 0
    task.write_text("- [x] Test")
    assert (await client.get(url)).json()["task_plan"]["completed"] == 1


@pytest.mark.asyncio
async def test_artifacts_cover_both_stores_allow_preview_and_skip_internal_files(client, project, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: project.parent)
    for store, name in (("antigravity", "notes.txt"), ("antigravity-cli", "demo.png")):
        base = Path.home() / ".gemini" / store / "brain" / AG_ID
        base.mkdir(parents=True)
        (base / name).write_text("visible")
        (base / "token.md").write_text("secret")
        (base / "internal.md").write_text("hidden")
        (base / "internal.md.metadata.json").write_text('{"userFacing":false}')
    items = (await client.get("/api/chat/antigravity-artifacts", params={
        "session_id": AG_ID, "include_content": True,
    })).json()["artifacts"]
    assert [item["name"] for item in items] == ["notes.txt", "demo.png"]
    assert items[0]["content"] == "visible"
    assert "content" not in items[1]
    assert (await client.get("/api/chat/preview", params={"path": items[1]["path"]})).json()["kind"] == "image"


@pytest.fixture
def programs(project, monkeypatch):
    # Substitute executables at the OS boundary. No account or network needed.
    for name in ("CLAUDE", "CODEX", "ANTIGRAVITY"):
        program = project / name
        program.write_text(f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path
data = sys.stdin.readline()
Path('request').write_text(json.dumps([sys.argv[1:], data, os.getenv('CODEX_HOME')]))
if Path('hold').exists():
    time.sleep(20)
if Path('error').exists():
    sys.exit(1)
if '--input-format' in sys.argv:
    print(json.dumps({{'event':'init', 'conversation_id': '{CLAUDE_ID}'}}))
    print(json.dumps({{'event':'result','result':{{'status':'SUCCESS'}}}}))
""")
        program.chmod(0o700)
        monkeypatch.setenv(name + "_CLI_PATH", str(program))
    return project


async def wait_for_reply(client, url):
    async with asyncio.timeout(5):
        while (detail := (await client.get(url)).json())["replying"]:
            await asyncio.sleep(0.02)
    return detail


@pytest.mark.asyncio
async def test_codex_resumes_native_home_rejects_duplicate_stops_and_shows_failure(client, programs):
    root = programs
    _codex(root.parent, meta={"cwd": str(root)}, extra=[
        {"type": "event_msg", "payload": {"type": "task_complete"}},
    ])
    url = f"/api/sessions/chats/codex/{CODEX_ID}"
    msg = {"message": "--help"}
    (root / "hold").touch()
    assert (await client.post(url + "/reply", json=msg)).json() == {"status": "started"}
    assert (await client.post(url + "/reply", json=msg)).status_code == 409
    assert (await client.get(url)).json()["replying"]
    assert (await client.post(url + "/stop")).json() == {"status": "stopped"}
    assert not (await client.get(url)).json()["replying"]
    (root / "hold").unlink()
    (root / "error").touch()
    assert (await client.post(url + "/reply", json=msg)).status_code == 200
    assert (await wait_for_reply(client, url))["reply_error"]
    args, body, codex_home = json.loads((root / "request").read_text())
    assert "resume" in args and args[-2:] == [CODEX_ID, "-"]
    assert body.strip() == "--help"
    assert codex_home == str(root.parent / ".codex")


@pytest.mark.asyncio
async def test_claude_requires_idle_and_unowned_before_resume(client, programs):
    root = programs
    _claude(root.parent, [{"type": "user", "cwd": str(root), "message": {"content": "hi"}}], age=600)
    url = f"/api/sessions/chats/claude/{CLAUDE_ID}"
    sessions.discover_external_runtime_sessions.return_value = [
        {"runtime": "claude", "session_id": CLAUDE_ID, "pid": 42, "status": "idle", "kind": "interactive"}]
    msg = {"message": "continue"}
    assert (await client.post(url + "/reply", json=msg)).status_code == 409
    assert (await client.get(url)).json()["open_in_app"]
    sessions.discover_external_runtime_sessions.return_value = []
    assert (await client.post(url + "/reply", json=msg)).status_code == 200
    assert not (await wait_for_reply(client, url))["reply_error"]
    args, body, _ = json.loads((root / "request").read_text())
    assert args[args.index("--resume") + 1] == CLAUDE_ID
    assert "continue" in (body.strip(), args[-1])


@pytest.mark.asyncio
async def test_desktop_links_once_and_followups_resume_cli(client, programs):
    root = programs
    idle = {"status": "CASCADE_RUN_STATUS_IDLE", "uris": json.dumps([root.as_uri()])}
    _antigravity(root.parent, [idle])
    url = f"/api/sessions/chats/antigravity/{AG_ID}"
    assert (await client.post(url + "/reply", json={"message": "first"})).status_code == 200
    detail = await wait_for_reply(client, url)
    assert detail["linked_chat_id"] == CLAUDE_ID
    args, body, _ = json.loads((root / "request").read_text())
    assert "--resume" not in args and "Build it" in body and "task.md" in body and "SECRET" not in body
    _antigravity(root.parent, [{**idle, "id": CLAUDE_ID}], app="antigravity-cli")
    assert (await client.post(url + "/reply", json={"message": "next"})).status_code == 200
    assert not (await wait_for_reply(client, url))["reply_error"]
    args, body, _ = json.loads((root / "request").read_text())
    assert args[args.index("--resume") + 1] == CLAUDE_ID
    assert json.loads(body)["message"]["content"] == "next"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["task_started", "unknown"])
async def test_codex_requires_positive_idle_evidence(client, programs, state):
    _codex(programs.parent, meta={"cwd": str(programs)}, extra=[
        {"type": "event_msg", "payload": {"type": state}}], age=5000)
    url = f"/api/sessions/chats/codex/{CODEX_ID}"
    assert (await client.post(url + "/reply", json={"message": "test"})).status_code == 409
    assert not (programs / "request").exists()


def test_native_tasks_hide_raw_commands_and_handle_large_logs(project, monkeypatch):
    monkeypatch.setattr(native_ai_tasks, "_MAX_TRANSCRIPT_BYTES", 1024)
    path = _claude(project.parent, [
        {"type": "user", "message": {"content": "x" * 2048}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "SECRET", "run_in_background": True}},
            {"type": "tool_use", "name": "TaskCreate", "input": {"subject": "Test"}},
        ]}},
    ])
    data = native_ai_tasks.extract_session_artifacts_and_tasks("claude", CLAUDE_ID, path)
    assert data["task_plan"]["current_step"] == "Test"
    assert "SECRET" not in json.dumps(data)


@pytest.mark.asyncio
async def test_linked_desktop_displays_cli_turns_and_paginates_back_to_original(client, project):
    idle = {"status": "CASCADE_RUN_STATUS_IDLE", "uris": json.dumps([project.as_uri()])}
    home = project.parent
    _antigravity(home, [idle])
    _antigravity(home, [{**idle, "id": CLAUDE_ID}], app="antigravity-cli")
    link = home / ".youros/native-chat-links" / f"{AG_ID}.txt"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.write_text(CLAUDE_ID)
    log = home / ".gemini/antigravity-cli/brain" / CLAUDE_ID / ".system_generated/logs/transcript.jsonl"
    records = [
        {"type": "USER_INPUT", "content": "Continue the Antigravity conversation Plan\n\nNew request:\nfirst"},
        {"type": "PLANNER_RESPONSE", "content": "Answer one"},
        {"type": "USER_INPUT", "content": "next"},
        {"type": "PLANNER_RESPONSE", "content": "Answer two"},
    ]
    log.write_text("".join(json.dumps(record) + "\n" for record in records))
    url = f"/api/sessions/chats/antigravity/{AG_ID}"
    messages, keys = [], set()
    params = {"limit": 2}
    for _ in range(5):
        data = (await client.get(url, params=params)).json()
        messages = [m["text"] for m in data["messages"]] + messages
        keys.update(m["key"] for m in data["messages"])
        if data["earlier"] is None:
            break
        params["before"] = data["earlier"]
    assert messages == ["Build it", "Building.", "first", "Answer one", "next", "Answer two"]
    assert len(keys) == 6


@pytest.mark.asyncio
async def test_cli_direct_reply_does_not_seed_context(client, programs):
    _antigravity(programs.parent, [{"status": "CASCADE_RUN_STATUS_IDLE", "uris": json.dumps([programs.as_uri()])}],
                 app="antigravity-cli")
    url = f"/api/sessions/chats/antigravity/{AG_ID}"
    assert (await client.post(url + "/reply", json={"message": "hi"})).status_code == 200
    assert not (await wait_for_reply(client, url))["reply_error"]
    args, body, _ = json.loads((programs / "request").read_text())
    assert args[args.index("--resume") + 1] == AG_ID
    assert json.loads(body)["message"]["content"] == "hi"


@pytest.mark.asyncio
async def test_native_messages_cannot_read_hidden_task_metadata(client, project):
    _antigravity(project.parent)
    base = project.parent / ".gemini/antigravity/brain" / AG_ID
    (base / "task.md").write_text("- [ ] Internal operation")
    (base / "task.md.metadata.json").write_text('{"userFacing":false}')
    data = (await client.get(f"/api/sessions/chats/antigravity/{AG_ID}")).json()
    assert not data["task_plan"]
    assert not data["artifacts"]


@pytest.mark.asyncio
@pytest.mark.parametrize("isolation", ["supervised", "governed"])
async def test_inline_reply_antigravity_asks_before_edits_under_supervised_or_governed(
    client, programs, monkeypatch, isolation
):
    from services import native_chat_replies

    monkeypatch.setattr(native_chat_replies, "get_isolation_level", lambda: isolation)
    _antigravity(
        programs.parent,
        [{"status": "CASCADE_RUN_STATUS_IDLE", "uris": json.dumps([programs.as_uri()])}],
        app="antigravity-cli",
    )
    url = f"/api/sessions/chats/antigravity/{AG_ID}"
    assert (await client.post(url + "/reply", json={"message": "check file"})).status_code == 200
    assert not (await wait_for_reply(client, url))["reply_error"]
    args, _body, _ = json.loads((programs / "request").read_text())
    assert "--mode" not in args
    assert "accept-edits" not in args
    assert "--dangerously-skip-permissions" not in args
    assert "--settings" in args
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings == {"agentMode": "", "toolPermission": "strict"}
