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
import base64
import binascii
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from services.chat_programs import (
    ProgramError, Question, TabPrograms, Worker, child_env, empty_folder, launch, pictures_in,
)

logger = logging.getLogger("myos.chat.antigravity")

MODEL_KEY = "gemini"
DEFAULT_MODEL = "gemini-4-neon-high"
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

# Used only for turns with attached pictures, paired with a PreToolUse hook
# that allows read_file strictly inside the per-turn staged image directory
# and denies every other tool or file path.
DENY_NON_IMAGE_TOOLS = {
    "permissions": {
        "deny": [
            "write_file(*)", "command(*)", "read_url(*)",
            "execute_url(*)", "download_url(*)", "mcp(*)",
        ]
    }
}

_MIME_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

_VISION_TAG = "vision"


class AntigravityError(ProgramError):
    """A failure with a message that is ready to show in chat."""


# --- finding the program and checking sign-in -------------------------------


def find_program() -> Optional[str]:
    from services.cli_paths import resolve_cli_binary

    return resolve_cli_binary("agy", env_override="ANTIGRAVITY_CLI_PATH")


def chat_folder() -> Path:
    """An empty folder for the program to run in, away from every project."""
    return empty_folder("antigravity-chat")


def _hook_command(script_path: Path) -> str:
    argv = [sys.executable, str(script_path)]
    if is_windows():
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


_cleaned_staged_dirs: set[str] = set()


def _atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` via a same-directory temp file and atomic replace."""
    try:
        if path.exists() and path.read_text(encoding="utf-8") == content:
            return
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def vision_chat_folder() -> Path:
    """Isolated folder with a PreToolUse hook restricting read_file to staged images."""
    workspace = empty_folder("antigravity-chat-vision")
    staged_dir = workspace / "staged"
    staged_dir.mkdir(parents=True, exist_ok=True)
    real_staged = os.path.realpath(str(staged_dir))

    if real_staged not in _cleaned_staged_dirs:
        _cleaned_staged_dirs.add(real_staged)
        for leftover in staged_dir.iterdir():
            if leftover.is_dir() and not leftover.is_symlink():
                shutil.rmtree(leftover, ignore_errors=True)
            else:
                try:
                    leftover.unlink()
                except OSError:
                    pass

    guard_path = workspace / "image_guard.py"
    guard_code = (
        "import json, os, sys\n"
        f"ALLOWED = {real_staged!r}\n"
        "DENY = json.dumps({'decision': 'deny', 'reason': 'Only attached images may be read.'})\n"
        "try:\n"
        "    raw = sys.stdin.read()\n"
        "    data = json.loads(raw) if raw.strip() else {}\n"
        "    if isinstance(data, dict):\n"
        "        tc = data.get('toolCall')\n"
        "        if isinstance(tc, dict):\n"
        "            name = tc.get('name')\n"
        "            args = tc.get('args')\n"
        "            if name == 'read_file' and isinstance(args, dict):\n"
        "                p = args.get('Path') or args.get('path')\n"
        "                if isinstance(p, str) and p and '\\x00' not in p:\n"
        "                    real_p = os.path.realpath(p)\n"
        "                    if real_p.startswith(ALLOWED + os.sep) and os.path.isfile(real_p):\n"
        "                        sys.exit(0)\n"
        "except Exception:\n"
        "    pass\n"
        "print(DENY)\n"
        "sys.exit(0)\n"
    )
    _atomic_write_text(guard_path, guard_code)

    agents_dir = workspace / ".agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    hooks_path = agents_dir / "hooks.json"
    hooks_payload = json.dumps(
        {
            "youros-image-guard": {
                "PreToolUse": [
                    {
                        "matcher": ".*",
                        "hooks": [
                            {
                                "type": "command",
                                "command": _hook_command(guard_path),
                                "timeout": 30,
                            }
                        ],
                    }
                ]
            }
        }
    )
    _atomic_write_text(hooks_path, hooks_payload)

    return workspace


_REMOTE_URL_ERROR = (
    "Gemini can only read uploaded or pasted images, not web image links. "
    "Save or copy the image and attach it directly."
)
_UNREADABLE_PICTURE_ERROR = (
    "Gemini could not read the attached picture. "
    "Try pasting or uploading a PNG, JPEG, GIF, or WebP image."
)


def _decode_picture(block: dict) -> tuple[bytes, str]:
    """Decode one image content block into ``(raw_bytes, file_extension)``.

    Raises ``AntigravityError`` if the picture cannot be decoded.
    """
    source = block.get("source")
    if not isinstance(source, dict):
        raise AntigravityError(_UNREADABLE_PICTURE_ERROR)
    raw_data = source.get("data")
    media_type = str(source.get("media_type") or "image/png").strip().lower()
    if not isinstance(raw_data, str) or not raw_data.strip():
        url = source.get("url")
        if isinstance(url, str):
            stripped_url = url.strip()
            if stripped_url.startswith("data:") and ";base64," in stripped_url:
                header, raw_data = stripped_url.split(";base64,", 1)
                media_type = header[5:].strip().lower() or "image/png"
            elif stripped_url.lower().startswith(("http://", "https://")):
                raise AntigravityError(_REMOTE_URL_ERROR)
            else:
                raise AntigravityError(_UNREADABLE_PICTURE_ERROR)
        else:
            raise AntigravityError(_UNREADABLE_PICTURE_ERROR)
    else:
        stripped_data = raw_data.strip()
        if stripped_data.startswith("data:") and ";base64," in stripped_data:
            header, raw_data = stripped_data.split(";base64,", 1)
            media_type = header[5:].strip().lower() or media_type
        elif stripped_data.lower().startswith(("http://", "https://")):
            raise AntigravityError(_REMOTE_URL_ERROR)
    try:
        decoded = base64.b64decode(raw_data.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AntigravityError(_UNREADABLE_PICTURE_ERROR) from exc
    if not decoded:
        raise AntigravityError(_UNREADABLE_PICTURE_ERROR)
    ext = _MIME_EXTENSIONS.get(media_type, ".png")
    return decoded, ext


def _decode_pictures(pictures: list[dict]) -> list[tuple[bytes, str]]:
    """Decode and validate every attached picture, failing if any one is invalid."""
    return [_decode_picture(block) for block in pictures]


def _stage_pictures(decoded_pictures: list[tuple[bytes, str]]) -> tuple[Path, list[Path]]:
    """Write validated pictures to a per-turn temp folder inside the vision workspace."""
    workspace = vision_chat_folder()
    turn_dir = workspace / "staged" / uuid.uuid4().hex
    turn_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    try:
        for idx, (raw_bytes, ext) in enumerate(decoded_pictures, 1):
            img_path = turn_dir / f"image_{idx}{ext}"
            img_path.write_bytes(raw_bytes)
            if not is_windows():
                os.chmod(img_path, 0o600)
            paths.append(Path(os.path.realpath(str(img_path))))
    except OSError as exc:
        shutil.rmtree(turn_dir, ignore_errors=True)
        raise AntigravityError("yourOS could not prepare the attached picture for Gemini.") from exc
    if not paths:
        shutil.rmtree(turn_dir, ignore_errors=True)
        raise AntigravityError(_UNREADABLE_PICTURE_ERROR)
    return turn_dir, paths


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


def _pack_setup(model: str, *, vision: bool = False) -> str:
    return f"{model}\n{_VISION_TAG}" if vision else model


def _unpack_setup(setup: str) -> tuple[str, bool]:
    parts = setup.split("\n", 1)
    model = parts[0] if parts else ""
    vision = len(parts) > 1 and parts[1] == _VISION_TAG
    return model, vision


async def _start(setup: str) -> Worker:
    program = find_program()
    if not program:
        raise AntigravityError("Antigravity is not installed. Install it to use Gemini with your Google plan.")
    raw_model, vision = _unpack_setup(setup)
    resolved_model = _resolve_model(raw_model)
    settings = DENY_NON_IMAGE_TOOLS if vision else DENY_EVERY_TOOL
    cwd = vision_chat_folder() if vision else chat_folder()
    args = [program, "--input-format", "stream-json", "--output-format", "stream-json", "--sandbox",
            "--disable-slash-commands", "--settings", json.dumps(settings),
            "--model", resolved_model]
    try:
        return await launch(args, cwd=cwd, env=child_env(), setup=setup)
    except OSError as exc:
        raise AntigravityError("Antigravity could not start. Try running it once in a terminal.") from exc


def _explain(raw: str) -> str:
    low = raw.lower()
    if "sign in" in low or "authentication" in low or "unauthenticated" in low:
        return "Gemini needs you to sign in to Antigravity again. Open a terminal, run agy, and sign in."
    if "quota" in low or "usage limit" in low or "resource_exhausted" in low or "rate limit" in low:
        return "Your Google plan has reached its Gemini limit for now. Try again later, or switch to Claude."
    return "Gemini could not answer through Antigravity." + (f" It said: {raw[:200]}" if raw else "")


async def _ask(
    worker: Worker,
    question: Question,
    websocket: Any,
    decoded_pictures: Optional[list[tuple[bytes, str]]] = None,
) -> tuple[str, dict]:
    """Send one message and stream the reply. Raises AntigravityError on failure."""
    turn_dir: Optional[Path] = None
    prompt_text = question.text
    if decoded_pictures is None and question.pictures:
        decoded_pictures = _decode_pictures(question.pictures)
    if decoded_pictures:
        turn_dir, image_paths = _stage_pictures(decoded_pictures)
        path_lines = "\n".join(f"- {p}" for p in image_paths)
        body = prompt_text.strip() or "Please describe or respond to the attached image(s)."
        prompt_text = (
            f"The user attached {len(image_paths)} image(s). "
            f"Use read_file to inspect each attached image before answering:\n{path_lines}\n\n{body}"
        )

    try:
        line = json.dumps({"event": "user", "message": {"content": prompt_text}}) + "\n"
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
    finally:
        if turn_dir is not None:
            shutil.rmtree(turn_dir, ignore_errors=True)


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
    resolved_model = _resolve_model(model)
    pictures = pictures_in(messages)
    decoded_pictures = _decode_pictures(pictures) if pictures else None
    has_pictures = bool(decoded_pictures)
    vision_setup = _pack_setup(resolved_model, vision=True)
    existing = programs.workers.get(tab_id) if tab_id else None
    use_vision = has_pictures or bool(existing and existing.setup == vision_setup)
    setup = vision_setup if use_vision else resolved_model
    return await programs.answer(
        messages,
        websocket,
        system_prompt=system_prompt,
        tab_id=tab_id,
        setup=setup,
        turn_ctx=decoded_pictures,
    )
