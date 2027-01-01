"""Gemini and Google-plan Claude through Google's Antigravity program (``agy``).

Google moved personal Gemini plans from Gemini CLI to Antigravity in June
2026. Its terms allow running the unmodified program behind another app's
screen and forbid using its sign-in tokens directly, so this module only
starts ``agy`` and talks to it. It never reads its credentials.

Interactive chat runs in the active workspace folder with permissions matching
yourOS's isolation level (full workspace tool access in ``open`` mode,
strict asking settings in ``supervised`` / ``governed`` mode, and sandboxed
``plan`` read-only mode when ``plan_mode`` / ``read_only`` / ``sealed`` is
requested). Plain-text / broadcast / remote-view turns (``use_tools=False``)
run locked down in an empty folder with every tool denied.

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

# Used for locked-down turns with attached pictures (paired with a PreToolUse
# hook restricting read_file to staged images) and for read-only plan/sealed
# workspace turns where reading repository files is allowed while writes,
# commands, URLs, and MCP tools remain denied.
DENY_NON_IMAGE_TOOLS = {
    "permissions": {
        "deny": [
            "write_file(*)", "command(*)", "read_url(*)",
            "execute_url(*)", "download_url(*)", "mcp(*)",
        ]
    }
}
DENY_MUTATING_TOOLS = DENY_NON_IMAGE_TOOLS

# Used when "Ask before running commands or editing files" (supervised or
# governed isolation) is active. Omitting --mode leaves Antigravity in its
# default "auto" mode and --mode accept-edits auto-approves workspace edits;
# clearing agentMode and setting toolPermission to "strict" requires approval
# before both edits and commands.
SUPERVISED_SETTINGS = {
    "agentMode": "",
    "toolPermission": "strict",
}

_NESTED_ANTIGRAVITY_ENV_PREFIXES = ("ANTIGRAVITY_", "AGY_")
_PRESERVED_ANTIGRAVITY_ENV_KEYS = frozenset({"ANTIGRAVITY_CLI_PATH"})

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
    """An empty folder for locked-down turns and metadata checks, away from every project."""
    return empty_folder("antigravity-chat")


def _effective_workspace_cwd() -> Path:
    """Return the active project folder for interactive workspace chat turns."""
    try:
        import config as _cfg

        repo = Path(_cfg.get_active_repo_path())
        if repo.is_dir():
            return repo
    except Exception:
        pass
    return chat_folder()


def _antigravity_child_env() -> dict[str, str]:
    """Build a secret-free child env without parent Antigravity session handles."""
    base = child_env()
    return {
        k: v
        for k, v in base.items()
        if k in _PRESERVED_ANTIGRAVITY_ENV_KEYS
        or not k.upper().startswith(_NESTED_ANTIGRAVITY_ENV_PREFIXES)
    }


def _workspace_images_folder() -> Path:
    """Per-app staged image root for workspace-enabled turns (never writes hooks into the repo)."""
    staged_dir = empty_folder("antigravity-chat-images") / "staged"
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
    return Path(real_staged)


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


def _stage_pictures(
    decoded_pictures: list[tuple[bytes, str]],
    *,
    locked_down: bool = True,
) -> tuple[Path, list[Path]]:
    """Write validated pictures to a per-turn temp folder for Antigravity."""
    staged_root = (
        vision_chat_folder() / "staged" if locked_down else _workspace_images_folder()
    )
    turn_dir = staged_root / uuid.uuid4().hex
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
            env=_antigravity_child_env(),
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


_ACCESS_MODES = frozenset({"locked_down", "readonly_plan", "supervised", "workspace"})


def _resolve_access_mode(
    *,
    use_tools: bool,
    plan_mode: bool,
    read_only: bool,
) -> str:
    """Choose the Antigravity execution mode from turn flags and policy isolation."""
    from services.policy_enforcement import get_isolation_level
    from services.remote_access import remote_tools_allowed

    if not use_tools or not remote_tools_allowed():
        return "locked_down"
    isolation = get_isolation_level()
    if plan_mode or read_only or isolation in ("sealed", "locked"):
        return "readonly_plan"
    if isolation in ("supervised", "governed"):
        return "supervised"
    return "workspace"


def _pack_setup(
    model: str,
    *,
    vision: bool = False,
    mode: str = "workspace",
    workspace_cwd: str = "",
) -> str:
    return json.dumps(
        {
            "model": model,
            "mode": mode,
            "cwd": workspace_cwd,
            "vision": bool(vision),
        },
        sort_keys=True,
    )


def _unpack_setup(setup: str) -> tuple[str, str, str, bool]:
    if setup.startswith("{"):
        try:
            parsed = json.loads(setup)
            if isinstance(parsed, dict):
                model = str(parsed.get("model") or "")
                mode = str(parsed.get("mode") or "locked_down")
                if mode not in _ACCESS_MODES:
                    mode = "locked_down"
                workspace_cwd = str(parsed.get("cwd") or "")
                vision = bool(parsed.get("vision", False))
                return model, mode, workspace_cwd, vision
        except ValueError:
            pass
    parts = setup.split("\n", 1)
    model = parts[0] if parts else ""
    vision = len(parts) > 1 and parts[1] == _VISION_TAG
    return model, "locked_down", "", vision


def _is_claude_model(model: Optional[str]) -> bool:
    if not isinstance(model, str):
        return False
    from services.gemini_models import is_antigravity_claude_model

    cleaned = model.strip().lower()
    return is_antigravity_claude_model(cleaned) or cleaned.startswith("claude-")


async def _start(setup: str) -> Worker:
    raw_model, mode, workspace_cwd, vision = _unpack_setup(setup)
    resolved_model = _resolve_model(raw_model)
    is_claude = _is_claude_model(resolved_model)
    program = find_program()
    if not program:
        if is_claude:
            raise AntigravityError("Antigravity is not installed. Install it to use Claude with your Google plan.")
        raise AntigravityError("Antigravity is not installed. Install it to use Gemini with your Google plan.")
    args = [
        program,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--model",
        resolved_model,
    ]
    if mode == "locked_down":
        settings = DENY_NON_IMAGE_TOOLS if vision else DENY_EVERY_TOOL
        cwd = vision_chat_folder() if vision else chat_folder()
        args.extend(["--sandbox", "--settings", json.dumps(settings)])
    else:
        candidate = Path(workspace_cwd) if workspace_cwd else _effective_workspace_cwd()
        cwd = candidate if candidate.is_dir() else _effective_workspace_cwd()
        if mode == "readonly_plan":
            args.extend(["--mode", "plan", "--sandbox", "--settings", json.dumps(DENY_MUTATING_TOOLS)])
        elif mode == "supervised":
            args.extend(["--settings", json.dumps(SUPERVISED_SETTINGS)])
        else:
            args.extend(["--mode", "auto", "--dangerously-skip-permissions"])
        if vision:
            args.extend(["--add-dir", str(_workspace_images_folder())])
    try:
        return await launch(args, cwd=cwd, env=_antigravity_child_env(), setup=setup)
    except OSError as exc:
        raise AntigravityError("Antigravity could not start. Try running it once in a terminal.") from exc


def _explain(raw: str, model: Optional[str] = None) -> str:
    is_claude = _is_claude_model(model)
    low = raw.lower()
    if "sign in" in low or "authentication" in low or "unauthenticated" in low:
        if is_claude:
            return "Claude on your Google plan needs you to sign in to Antigravity again. Open a terminal, run agy, and sign in."
        return "Gemini needs you to sign in to Antigravity again. Open a terminal, run agy, and sign in."
    if "quota" in low or "usage limit" in low or "resource_exhausted" in low or "rate limit" in low:
        if is_claude:
            return "Your Google plan has reached its Claude usage limit for now. Try again later, or switch to your Claude plan."
        return "Your Google plan has reached its Gemini limit for now. Try again later, or switch to Claude."
    if is_claude:
        return "Claude could not answer through Antigravity." + (f" It said: {raw[:200]}" if raw else "")
    return "Gemini could not answer through Antigravity." + (f" It said: {raw[:200]}" if raw else "")


async def _ask(
    worker: Worker,
    question: Question,
    websocket: Any,
    turn_ctx: Any = None,
) -> tuple[str, dict]:
    """Send one message and stream the reply. Raises AntigravityError on failure."""
    turn_dir: Optional[Path] = None
    prompt_text = question.text
    worker_model, worker_mode, _, _ = _unpack_setup(worker.setup)
    resolved_model = _resolve_model(worker_model)
    is_claude = _is_claude_model(resolved_model)
    provider_label = "Claude" if is_claude else "Gemini"
    if isinstance(turn_ctx, dict):
        decoded_pictures = turn_ctx.get("decoded_pictures")
        locked_down = bool(turn_ctx.get("locked_down", False))
    else:
        decoded_pictures = turn_ctx
        locked_down = worker_mode == "locked_down"
    if decoded_pictures is None and question.pictures:
        decoded_pictures = _decode_pictures(question.pictures)
    if decoded_pictures:
        turn_dir, image_paths = _stage_pictures(decoded_pictures, locked_down=locked_down)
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
            raise AntigravityError(_explain(worker.last_errors(), model=resolved_model)) from exc

        reply = ""
        wait = FIRST_REPLY_TIMEOUT_S
        while True:
            try:
                async with asyncio.timeout(wait):
                    raw = await worker.proc.stdout.readline()
            except TimeoutError as exc:
                raise AntigravityError(
                    f"{provider_label} went quiet, so yourOS stopped waiting. Please try again."
                ) from exc
            if not raw:
                raise AntigravityError(_explain(worker.last_errors(), model=resolved_model))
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
                    raise AntigravityError(_explain(str(result.get("error") or ""), model=resolved_model))
                if not reply and result.get("response"):
                    reply = result["response"]
                    await websocket.send_json({"type": "token", "data": reply})
                if not reply.strip():
                    # Seen when it wanted a tool it may not use: SUCCESS, no text.
                    raise AntigravityError(f"{provider_label} finished without an answer. Try asking it another way.")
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
    use_tools: bool = True,
    plan_mode: bool = False,
    read_only: bool = False,
    repo_root: Optional[Path] = None,
    **_: Any,
) -> str:
    """Answer the newest message. Sends ``done`` on success, raises otherwise."""
    resolved_model = _resolve_model(model)
    mode = _resolve_access_mode(
        use_tools=bool(use_tools),
        plan_mode=bool(plan_mode),
        read_only=bool(read_only),
    )
    workspace_cwd = "" if mode == "locked_down" else str(repo_root if repo_root is not None else _effective_workspace_cwd())
    pictures = pictures_in(messages)
    decoded_pictures = _decode_pictures(pictures) if pictures else None
    has_pictures = bool(decoded_pictures)
    vision_setup = _pack_setup(
        resolved_model,
        vision=True,
        mode=mode,
        workspace_cwd=workspace_cwd,
    )
    plain_setup = _pack_setup(
        resolved_model,
        vision=False,
        mode=mode,
        workspace_cwd=workspace_cwd,
    )
    existing = programs.workers.get(tab_id) if tab_id else None
    use_vision = has_pictures or bool(existing and existing.setup == vision_setup)
    setup = vision_setup if use_vision else plain_setup
    return await programs.answer(
        messages,
        websocket,
        system_prompt=system_prompt,
        tab_id=tab_id,
        setup=setup,
        turn_ctx={
            "decoded_pictures": decoded_pictures,
            "locked_down": mode == "locked_down",
        },
        repo_root=repo_root,
    )
