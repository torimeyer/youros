"""Resume a native chat through its own CLI, without editing the app's transcripts."""
from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from services import chat_programs, live_chats
from services.atomic_io import atomic_write_text
from services.cli_paths import augmented_subprocess_env, resolve_cli_binary
from services.policy_enforcement import get_claude_cli_permission_flags, get_isolation_level
from services.youros_paths import data_path


@dataclass
class _Turn:
    worker: chat_programs.Worker | None = None
    task: asyncio.Task | None = None
    stopping: bool = False


_active: dict[str, _Turn] = {}
_errors: OrderedDict[str, str] = OrderedDict()


def _link_file(chat_id: str) -> Path:
    return data_path("native-chat-links", f"{chat_id}.txt")


def _desktop(chat: dict) -> bool:
    return chat.get("antigravity_store") == "antigravity"


def _linked_id(chat: dict) -> str | None:
    if not _desktop(chat):
        return None
    try:
        value = _link_file(chat["id"]).read_text().strip()
    except FileNotFoundError:
        return None
    if not live_chats._ID_RE.fullmatch(value) or value == chat["id"]:
        raise HTTPException(409, "The linked Antigravity chat could not be identified.")
    return value


# Byte offsets smaller than this belong to the original Desktop transcript.
# The marker stays below JavaScript's exact integer ceiling.
_LINKED_PAGE = 1 << 48


def _include_linked_page(chat: dict, linked: str, before: int | None, limit: int) -> None:
    if before is not None and before < _LINKED_PAGE:
        return
    cursor = None if before is None else before - _LINKED_PAGE
    try:
        page = live_chats.read_chat("antigravity", linked, cursor, limit)
    except live_chats.ChatNotFound:
        # The CLI publishes its session ID before writing its first message.
        return
    if page["antigravity_store"] != "antigravity-cli":
        return
    if page["running"]:
        chat["state"] = "working"
    messages = page["messages"]
    for message in messages:
        message["key"] = f"cli:{message['key']}"
        if message["role"] == "user" and message["text"].startswith("Continue the Antigravity conversation "):
            message["text"] = message["text"].rsplit("\n\nNew request:\n", 1)[-1]
    if page["earlier"] is not None:
        chat["messages"] = messages
        chat["earlier"] = _LINKED_PAGE + page["earlier"]
    else:
        chat["messages"] = [*chat["messages"], *messages]


async def with_status(chat: dict, before: int | None, limit: int) -> dict:
    linked = await asyncio.to_thread(_linked_id, chat) if _desktop(chat) else None
    if linked:
        await asyncio.to_thread(_include_linked_page, chat, linked, before, limit)
    target = f"antigravity:{linked}" if linked else chat["key"]
    replying = target in _active or chat["key"] in _active
    return {
        **chat, "linked_chat_id": linked, "replying": replying,
        "reply_error": _errors.get(target) or _errors.get(chat["key"]),
        "state": "working" if replying else chat["state"],
    }


def _check(chat: dict) -> None:
    if not chat["can_reply"]:
        raise HTTPException(409, "This chat cannot accept a reply here.")
    if chat["owned_by_process"]:
        raise HTTPException(409, "Close this chat in Claude Code before replying here.")
    if chat["source"] != "claude" and chat["running"] is not False:
        raise HTTPException(409, "Wait until the app confirms this chat is idle.")
    if chat["state"] == "working" or chat["key"] in _active:
        raise HTTPException(409, "This chat is already working.")
    cwd = Path(chat["cwd"])
    if not cwd.is_absolute() or not cwd.is_dir():
        raise HTTPException(409, "The original project folder is unavailable.")


def _command(chat: dict, message: str) -> tuple[list[str], dict[str, str], str]:
    source = chat["source"]
    program = resolve_cli_binary(
        "agy" if source == "antigravity" else source,
        env_override=f"{source.upper()}_CLI_PATH",
    )
    if not program:
        raise HTTPException(503, f"Install {chat['app']} to reply here.")
    env = augmented_subprocess_env(chat_programs.child_env())
    if source == "claude":
        env.pop("CLAUDECODE", None)
        args = [program, "-p", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", *get_claude_cli_permission_flags(), "--resume", chat["id"]]
    elif source == "codex":
        from services import codex_provider

        env["CODEX_HOME"] = str(live_chats._home() / ".codex")
        # The native account and history belong together. Sandbox flags go
        # before resume because the subcommand does not accept -s.
        args = [program, "exec", *codex_provider._codex_exec_policy_flags(),
                "resume", "--json", "--all", chat["id"], "-"]
    else:
        from services.antigravity_provider import SUPERVISED_SETTINGS

        args = [program, "--input-format", "stream-json", "--output-format", "stream-json",
                "--sandbox", "--disable-slash-commands"]
        isolation = get_isolation_level()
        if isolation in ("sealed", "locked"):
            args += ["--mode", "plan"]
        elif isolation in ("supervised", "governed"):
            args += ["--settings", json.dumps(SUPERVISED_SETTINGS)]
        if _desktop(chat):
            recent = "\n".join(f"{m['role']}: {m['text']}" for m in chat["messages"] if m["text"])
            message = (
                f"Continue the Antigravity conversation {chat['title']}. "
                f"Original checklist: {chat['brain_dir']}/task.md\n"
                f"Recent conversation for context:\n{recent[-12000:]}\n\nNew request:\n{message}"
            )
        else:
            args += ["--resume", chat["id"]]
        message = json.dumps({"event": "user", "message": {"content": message}}) + "\n"
    return args, env, message


def _forget(turn: _Turn) -> None:
    for key, active in list(_active.items()):
        if active is turn:
            _active.pop(key)


async def _run(turn: _Turn, chat: dict, body: str) -> None:
    worker = turn.worker
    proc = worker.proc
    agy = chat["source"] == "antigravity"
    linked = False
    success = False
    try:
        proc.stdin.write(body.encode())
        await proc.stdin.drain()
        if not agy:
            proc.stdin.close()
        async with asyncio.timeout(3600):
            while line := await proc.stdout.readline():
                event = live_chats._loads(line) or {}
                if agy and _desktop(chat) and event.get("event") == "init" and not linked:
                    sid = event.get("conversation_id") or (event.get("init") or {}).get("conversation_id")
                    if not isinstance(sid, str) or not live_chats._ID_RE.fullmatch(sid) or sid == chat["id"]:
                        break
                    alias = f"antigravity:{sid}"
                    if alias in _active:
                        break
                    _active[alias] = turn
                    await asyncio.to_thread(atomic_write_text, _link_file(chat["id"]), sid, mode=0o600)
                    linked = True
                if agy and event.get("event") == "result":
                    success = (event.get("result") or {}).get("status") == "SUCCESS"
                    success = success and (linked or not _desktop(chat))
                    break
                if event.get("is_error") or event.get("type") == "turn.failed":
                    break
            else:
                success = await proc.wait() == 0 and not agy
    except (OSError, ValueError, TimeoutError, AttributeError):
        success = False
    finally:
        try:
            await chat_programs.stop(worker)
        finally:
            if not success and not turn.stopping:
                for key, active in _active.items():
                    if active is turn:
                        _errors[key] = f"{chat['app']} could not finish the reply. Check the chat in the app."
                while len(_errors) > 128:
                    _errors.popitem(last=False)
            _forget(turn)


async def start(chat: dict, message: str) -> None:
    _check(chat)
    target = chat
    if _desktop(chat):
        sid = await asyncio.to_thread(_linked_id, chat)
        if sid:
            try:
                target = await asyncio.to_thread(live_chats.chat_context, "antigravity", sid)
            except live_chats.ChatNotFound as exc:
                raise HTTPException(409, "The linked Antigravity chat is unavailable.") from exc
            if target["antigravity_store"] != "antigravity-cli":
                raise HTTPException(409, "The linked chat must belong to Antigravity CLI.")
            _check(target)
        _check(chat)

    # Reserve both names before yielding to the subprocess launcher.
    turn = _Turn()
    for key in (chat["key"], target["key"]):
        _active[key] = turn
        _errors.pop(key, None)
    try:
        args, env, body = await asyncio.to_thread(_command, target, message)
        turn.worker = await chat_programs.launch(args, env=env, cwd=Path(target["cwd"]))
        turn.task = asyncio.create_task(_run(turn, target, body))
    except OSError as exc:
        raise HTTPException(503, f"{chat['app']} could not start.") from exc
    finally:
        if turn.task is None:
            _forget(turn)


async def stop(source: str, chat_id: str) -> None:
    turn = _active.get(f"{source}:{chat_id}")
    if not turn or not turn.task:
        raise HTTPException(409, "There is no running reply here to stop.")
    turn.stopping = True
    await chat_programs.stop(turn.worker)
    await turn.task
