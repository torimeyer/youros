import asyncio
from dataclasses import dataclass
import json as _json
import logging
import os
import re
import time
import uuid
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from services import ai_models, chat_place, chat_revision
from services.chat_history_store import chat_history_store
from services.chat_providers import (
    MULTI_AI_DEFAULT_ROUNDS,
    VALID_CLAUDE_PATHWAYS,
    VALID_GEMINI_PATHWAYS,
    _accepts_kwarg,
    _resolve_chat_backend,
    _send_backend_active,
    chat_service,
    route_provider,
    stream_group_broadcast,
    stream_multi_ai_conversation,
)
from services.live_task_plan import Kind, TaskStream, plan_path, read_plan
from services.decision_trigger import handle as _handle_decision_trigger
from services.memory_trigger import handle as _handle_memory_trigger
from config import PROJECT_ROOT
from services.chat_context_provider import context_provider
from services.ostk import ostk
from services.platform_helpers import strftime_portable
from services.remote_access import remote_tools_allowed
from services.settings_store import settings_store
from services.youros_paths import youros_home

_context_log = logging.getLogger("myos.chat.context")

router = APIRouter(tags=["chat"])


# Process-wide registry of live chat WebSockets. The shutdown hook in
# main.py iterates this set on SIGTERM / uvicorn reload and sends an
# error frame to every connected client before the socket is forcibly
# closed. Without this, a dev reload surfaces in the chat panel as
# "Connection dropped before the response finished" because the
# frontend's onclose fallback fires with no context. A plain set
# (not WeakSet) is fine here: the register / unregister calls bracket
# the websocket endpoint lifetime, so entries always get cleaned up.
_ACTIVE_CHAT_WEBSOCKETS: set[WebSocket] = set()

# Strong references to fire-and-forget background tasks. asyncio only keeps
# weak refs to tasks, so without this set the GC can destroy them before they
# complete and emit "Task was destroyed but it is pending!".
_BACKGROUND_TASKS: set[asyncio.Task] = set()

# In-memory pending peer-chat sessions. Keyed by pending_id (UUID string).
# Each entry holds: user_message, models, event (asyncio.Event), turns, created_at.
# Entries older than 300 s are pruned on each new peer-chat trigger.
_pending_peer_chats: dict[str, dict] = {}

# How long the WS handler waits for the user to pick a turn count before
# giving up and sending done. Tests can set this to a small value to avoid
# the 5-minute wait.
_PEER_CHAT_TURN_TIMEOUT: float = 300.0


def _fire_and_forget(coro) -> asyncio.Task:
    """Schedule a coroutine as a background task with a strong reference."""
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


def _register_active_ws(ws: WebSocket) -> None:
    _ACTIVE_CHAT_WEBSOCKETS.add(ws)


def _unregister_active_ws(ws: WebSocket) -> None:
    _ACTIVE_CHAT_WEBSOCKETS.discard(ws)


async def notify_active_websockets_of_shutdown(
    reason: str = "backend restarting",
) -> None:
    """Send an error frame to every live chat WS before shutdown.

    Called from main.py's shutdown event. Each send is best-effort: if
    the socket is already half-closed we still try the rest. We collect
    a snapshot of the set first because the ``finally`` blocks in
    ``chat_websocket`` will mutate the registry as sockets unwind.
    """
    snapshot = list(_ACTIVE_CHAT_WEBSOCKETS)
    for ws in snapshot:
        try:
            await ws.send_json({"type": "error", "data": reason})
        except Exception:
            # Socket already gone. Nothing useful we can do here, and
            # the outer shutdown sequence still needs to run for the
            # remaining sockets.
            pass
    # Give the OS/event-loop a brief window to flush the queued frames
    # before uvicorn force-closes the sockets. 200ms is plenty for local
    # loopback and small enough not to delay a real shutdown.
    if snapshot:
        try:
            await asyncio.sleep(0.2)
        except Exception:
            pass

# Where roadmap .md files land. Same directory the Files tab scans. Kept
# as a module-level constant so tests can monkeypatch it onto a tmp_path.
def __getattr__(name):  # PEP 562: resolve MYOS_FILES_DIR at call-time
    if name == "MYOS_FILES_DIR":
        from services.files_dir import get_files_dir
        return get_files_dir()
    raise AttributeError(name)

# Phrases that route to the "create tasks from this roadmap" handler.
# Matched case-insensitively against the full user message (after strip).
# The patterns deliberately accept "the roadmap", "this roadmap", "that
# roadmap", etc., so conversational phrasing lands. Keep the list tight
# to avoid over-matching on unrelated "task" talk.
_ROADMAP_TO_TASKS_PATTERNS: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bcreate\s+tasks?\s+from\s+(?:this|the|that|my)?\s*roadmap\b",
        r"\bmake\s+tasks?\s+from\s+(?:this|the|that|my)?\s*roadmap\b",
        r"\bturn\s+(?:this|the|that|my)?\s*roadmap\s+into\s+tasks?\b",
        r"\bconvert\s+(?:this|the|that|my)?\s*roadmap\s+(?:in)?to\s+tasks?\b",
        r"\bbreak\s+(?:this|the|that|my)?\s*roadmap\s+(?:down\s+)?into\s+tasks?\b",
        r"\bbuild\s+tasks?\s+from\s+(?:this|the|that|my)?\s*roadmap\b",
        r"\bgenerate\s+tasks?\s+from\s+(?:this|the|that|my)?\s*roadmap\b",
    ]
)


def is_roadmap_to_tasks_request(text: str) -> bool:
    """Return True when the user is asking to convert a roadmap into tasks.

    Used by the chat router to intercept these messages before normal AI
    routing. Accepts phrasings like "create tasks from this roadmap",
    "make tasks from the roadmap", "turn the roadmap into tasks", etc.
    """
    if not isinstance(text, str):
        return False
    candidate = text.strip()
    if not candidate:
        return False
    return any(p.search(candidate) for p in _ROADMAP_TO_TASKS_PATTERNS)


# Regex to detect and extract a task title from conversational add-task phrases.
# Title is captured in group 1. Accepts colons, spaces, or dashes as separators.
_ADD_TASK_RE = re.compile(
    r"^(?:add|create|new)\s+(?:a\s+)?(?:new\s+)?task[:\s\-]+(.+)$",
    re.IGNORECASE,
)

# Phrases that mean "show me my open tasks" — answered without AI routing.
_LIST_TASKS_PATTERNS: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in [
        r"^(?:show|list|get)\s+(?:my\s+)?(?:all\s+)?(?:open\s+)?tasks?$",
        r"^what\s+(?:are\s+)?(?:my\s+)?(?:open\s+)?tasks?\b",
        r"^what\s+tasks?\s+do\s+i\s+have\b",
        r"^show\s+me\s+(?:my\s+)?(?:open\s+)?tasks?$",
        r"^(?:list|show)\s+open\s+tasks?$",
    ]
)


def _parse_add_task_title(text: str) -> Optional[str]:
    """Extract the task title from an add-task phrase, or return None."""
    m = _ADD_TASK_RE.match(text.strip())
    return m.group(1).strip() if m else None


def _latest_roadmap_path() -> Optional[Path]:
    """Return the most recent roadmap ``.md`` on disk, or None.

    Prefers ``roadmap.md`` (the stable name the Roadmap template writes
    for chat's shortcut) and falls back to the newest timestamped
    ``roadmap-*.md`` or any file whose front matter declares
    ``kind: roadmap``.
    """
    import sys as _sys
    base = _sys.modules[__name__].MYOS_FILES_DIR
    if not base.exists():
        return None

    stable = base / "roadmap.md"
    if stable.exists():
        return stable

    candidates: list[Path] = []
    for path in base.glob("*.md"):
        if not path.is_file():
            continue
        try:
            head = path.read_text()[:400]
        except OSError:
            continue
        if "kind: roadmap" in head or path.name.startswith("roadmap-"):
            candidates.append(path)
    if not candidates:
        return None
    # Newest mtime wins.
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]

GIPHY_API_KEY = os.environ.get("GIPHY_API_KEY", "").strip()



# Map @mention names to provider keys
MODEL_ALIASES = dict(ai_models.ALIASES)

MENTION_RE = re.compile(r"@(\w+)", re.IGNORECASE)


def parse_mentions(text: str) -> list[str]:
    """Extract unique model names from @mentions in text."""
    mentions = MENTION_RE.findall(text)
    models = []
    seen = set()
    for m in mentions:
        key = MODEL_ALIASES.get(m.lower())
        if key and key not in seen:
            models.append(key)
            seen.add(key)
    return models


def strip_mentions(text: str) -> str:
    """Remove @model mentions from the text for cleaner prompts."""
    return MENTION_RE.sub(lambda m: "" if m.group(1).lower() in MODEL_ALIASES else m.group(0), text).strip()


# Phrases that mean "I want these two AIs to actually talk to each other".
# Matched case-insensitively as substrings against the text AFTER mentions
# are stripped, so "@gemini chat with @claude" trips "chat with". The list
# deliberately covers stems and alternate conjugations so common phrasings
# like "talks to", "talking to", "debating", "arguing with", etc. all land
# in the orchestration path. The ordering does not matter, substrings do
# their own matching.
#
# Do NOT add plain "chat" or plain "talk" to this list. Those words appear
# in normal single-model questions ("what's a chat?", "let's talk about
# my taxes") and would over-route to the orchestration path.
_CONVERSATION_KEYWORDS: tuple[str, ...] = (
    "chat with",
    "talk to",
    "talks to",
    "talking to",
    "have a conversation",
    "discuss with",
    "discusses with",
    "discussing with",
    "debate",
    "debates",
    "debating",
    "argue with",
    "arguing with",
    "back and forth",
    "exchange with",
    "exchange messages",
    "respond to each other",
    "work this out",
    "work it out",
)

# Regex patterns that allow words between the verb and the preposition,
# so phrasings like "discuss your favorite song with @gemini" or
# "argue about politics with claude" still trip the orchestration. Each
# pattern allows up to 60 characters between the verb stem and the
# preposition, which fits a normal sentence object without overmatching
# across an entire message. Built once at import time.
_CONVERSATION_REGEX_PATTERNS: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bdiscuss(?:es|ing)?\b.{0,60}?\bwith\b",
        r"\bchat(?:s|ting)?\b.{0,60}?\bwith\b",
        r"\btalk(?:s|ing)?\b.{0,60}?\b(?:to|with)\b",
        r"\bargue(?:s|d)?\b.{0,60}?\bwith\b",
        r"\barguing\b.{0,60}?\bwith\b",
        r"\bdebate(?:s|d)?\b.{0,60}?\bwith\b",
        r"\bdebating\b.{0,60}?\bwith\b",
        r"\bexchange(?:s|d)?\b.{0,60}?\b(?:with|messages?)\b",
    ]
)

# All provider keys available for group broadcast.
ALL_MODELS: tuple[str, ...] = ai_models.KEYS

# Patterns that mean the user is addressing multiple AIs as a group.
# When any of these match (and no debate intent is detected), every AI in
# ALL_MODELS responds to the same message independently via broadcast mode.
_COLLECTIVE_ADDRESS_RE: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\byou\s+guys\b",
        r"\byou\s+two\b",
        r"\byou\s+both\b",
        r"\bboth\s+of\s+you\b",
        r"\ball\s+of\s+you\b",
        r"\beveryone\b",
        r"\beverybody\b",
        r"\byou\s+all\b",
        r"\by'all\b",
        r"\bthe\s+two\s+of\s+you\b",
        r"\bboth\s+AIs\b",
        r"\bboth\s+models\b",
    ]
)


def is_collective_address(text: str) -> bool:
    """Return True if the message addresses all AIs as a group.

    Patterns like "you guys", "both of you", and "everyone" mean the user
    wants every participating AI to respond, not just one.
    """
    if not isinstance(text, str) or not text:
        return False
    return any(p.search(text) for p in _COLLECTIVE_ADDRESS_RE)


def is_conversation(text: str) -> bool:
    """Return True if ``text`` asks two AIs to actually talk to each other.

    The caller already knows there are at least two mentions in the
    message. This function decides whether those two mentions should
    trigger the multi AI orchestration loop or just fall back to the
    legacy "first mention wins" single model path. Two passes:
    first the literal substring keywords for tight phrasings like
    "chat with" or "back and forth", then the regex patterns that
    allow an object phrase between a verb and its preposition like
    "discuss your favorite song with" or "argue about politics with".
    """
    if not isinstance(text, str) or not text:
        return False
    lowered = text.lower()
    if any(keyword in lowered for keyword in _CONVERSATION_KEYWORDS):
        return True
    return any(pattern.search(lowered) for pattern in _CONVERSATION_REGEX_PATTERNS)


# Regex used to find a second model referenced by bare name after a
# conversation keyword. Built once from MODEL_ALIASES so any new alias
# automatically works. The trailing word boundary stops "claudette" or
# "geminids" from matching by accident.
_BARE_MODEL_RE = re.compile(
    r"\b(" + "|".join(sorted(MODEL_ALIASES.keys(), key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


# Pronouns that signal the user themself is the other party in the
# conversation phrase ("@gemini chat with me", "talk to us about X").
# When the first noun-like token after a conversation keyword is one of
# these, the router must NOT pull in the host model as a second speaker,
# because the user is the interlocutor, not another AI.
_SELF_REFERENCE_TARGETS: frozenset[str] = frozenset({
    "me", "us", "myself", "yourself", "ourselves", "you",
})


def conversation_target_is_user(text: str) -> bool:
    """Return True if the conversation phrase's object is the user.

    Scans the first word right after each conversation keyword and
    returns True if that word is a self-reference pronoun like ``me``,
    ``us``, or ``myself``. Punctuation around the word is stripped
    before the comparison. Used to suppress the host-fallback path so
    ``@gemini chat with me about my day`` stays a single-AI request.

    Only the first token matters. ``chat with me about X`` has ``me``
    as the object. ``chat with claude about me`` has ``claude`` as the
    object and that case should NOT suppress host fallback.
    """
    if not isinstance(text, str) or not text:
        return False
    lowered = text.lower()
    for keyword in _CONVERSATION_KEYWORDS:
        idx = lowered.find(keyword)
        if idx == -1:
            continue
        tail = lowered[idx + len(keyword):].strip()
        if not tail:
            continue
        first_word = tail.split()[0]
        # Strip punctuation like "me," or "us!" so the comparison matches.
        first_word = re.sub(r"[^a-z']+", "", first_word)
        if first_word in _SELF_REFERENCE_TARGETS:
            return True
    return False


def infer_second_model(text: str, already_mentioned: list[str]) -> Optional[str]:
    """Infer a second model referenced by bare name in a conversation phrase.

    Tori often types ``@gemini chat with claude about X`` where only the
    first model has an ``@``. ``parse_mentions`` only catches explicit
    ``@mentions`` so the router used to see a single model, skip the
    orchestration path, and answer with a single bubble. This helper
    looks for a bare model name (``claude``, ``gemini``, ``anthropic``,
    ``google``) that appears right after one of the conversation
    keywords (``chat with``, ``talk to``, ``debate``, ...) and returns
    its canonical provider key if it is not already in
    ``already_mentioned``.

    Returns ``None`` if no new model is inferred. Only returns a model
    name that is actually wired up to a provider via ``MODEL_ALIASES``.
    """
    if not isinstance(text, str) or not text:
        return None
    lowered = text.lower()
    already = set(already_mentioned)
    for keyword in _CONVERSATION_KEYWORDS:
        idx = lowered.find(keyword)
        if idx == -1:
            continue
        tail = lowered[idx + len(keyword):]
        # Scan only the short window right after the keyword. Four words
        # is enough to catch "chat with claude a few times" and
        # "debate claude about X" without dragging in unrelated uses of
        # the bare model name later in the same sentence.
        window = tail.strip().split()
        window = " ".join(window[:4])
        match = _BARE_MODEL_RE.search(window)
        if not match:
            continue
        key = MODEL_ALIASES.get(match.group(1).lower())
        if key and key not in already:
            return key
    return None


CHAT_MEMORY_MSG_LIMIT = 10


async def build_memory_context(current_tab_id: str = "") -> list[dict]:
    """Build a prior-conversation context block if chat memory is enabled.

    Also injects today's cross-session digest (→2455) so the AI can answer
    "what did my other sessions do today?" without the user having to explain.

    Returns a list of user-role messages, or an empty list when memory is
    disabled and the digest is empty.
    """
    messages: list[dict] = []

    # Prior conversation memory
    if settings_store.get("chat_memory_enabled", True):
        prior = chat_history_store.get_prior_messages(
            current_tab_id=current_tab_id,
            limit=CHAT_MEMORY_MSG_LIMIT,
        )
        if prior:
            lines = ["[Prior conversation for context]"]
            for msg in prior:
                role_label = "User" if msg["role"] == "user" else "Assistant"
                lines.append(f"{role_label}: {msg['content']}")
            lines.append("[End of prior conversation]")
            messages.append({"role": "user", "content": "\n".join(lines)})

    # Cross-session digest (→2455): inject today's activity summary
    try:
        from routers.sessions import get_session_digest
        digest = await get_session_digest()
        sessions = digest.get("sessions", [])
        closed_tasks = digest.get("closed_tasks_today", [])
        if sessions or closed_tasks:
            lines = ["[Today across sessions]"]
            for s in sessions:
                label = s.get("label") or s.get("session_id", "")
                count = s.get("activity_count", 0)
                files = s.get("files_touched", [])
                activity = s.get("recent_activity", "")
                line = f"- {label}: {count} actions"
                if activity:
                    line += f", last: {activity}"
                if files:
                    line += f", files: {', '.join(files[:3])}"
                lines.append(line)
            if closed_tasks:
                lines.append("Completed today:")
                for t in closed_tasks:
                    lines.append(f"  - {t.get('title', '')} ({t.get('id', '')})")
            lines.append("[End of today across sessions]")
            messages.append({"role": "user", "content": "\n".join(lines)})
    except Exception:
        pass

    return messages


GIF_RE = re.compile(r"\[gif:(https?://[^\]]+)\]")


_MAX_GIF_BYTES = 15 * 1024 * 1024  # 15 MB max download size


def _run_coro_sync(coro):
    """Run a coroutine from sync code, whether or not a loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _resolve_gif_target(url: str) -> tuple[str, str]:
    """Validate a GIF URL and return (url, checked public IP to connect to)."""
    from services.tool_executor import _resolve_fetch_target

    return _run_coro_sync(_resolve_fetch_target(url))


def _fetch_gif_bytes(
    url: str,
    pinned_ip: str,
    max_bytes: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> bytes:
    """Download a GIF from the already-validated IP, refusing redirects.

    The connection goes to ``pinned_ip`` (no second DNS lookup, so DNS
    rebinding cannot swap in a private address); TLS and the Host header
    still use the real hostname. Any 3xx answer raises ValueError, and so
    does a body larger than ``max_bytes``.
    """
    from services.tool_executor import _pinned_request_parts

    limit = _MAX_GIF_BYTES if max_bytes is None else max_bytes
    pinned_url, headers, extensions = _pinned_request_parts(url, pinned_ip)
    with httpx.Client(follow_redirects=False, timeout=10, transport=transport) as client:
        request = client.build_request("GET", pinned_url, headers=headers, extensions=extensions)
        resp = client.send(request, stream=True)
        try:
            if resp.is_redirect or 300 <= resp.status_code < 400:
                raise ValueError("GIF URL redirected; redirects are not followed")
            resp.raise_for_status()
            raw_len = resp.headers.get("content-length")
            if raw_len is not None:
                try:
                    if int(raw_len) > limit:
                        raise ValueError(f"GIF exceeds maximum size of {limit} bytes")
                except (TypeError, ValueError) as exc:
                    if "exceeds" in str(exc):
                        raise
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_bytes(65536):
                total += len(chunk)
                if total > limit:
                    raise ValueError(f"GIF exceeds maximum size of {limit} bytes")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            resp.close()


def _extract_gif_frames(url: str, max_frames: int = 4) -> list[dict]:
    """Download a GIF and extract evenly spaced frames as base64 PNG blocks.

    Blocks private, loopback, and link-local URLs, connects only to the
    validated IP, refuses redirects, and enforces a download size cap
    (_MAX_GIF_BYTES). Returns a list of Anthropic image blocks. Blocked,
    redirected, or oversized URLs return an empty list; transient network or
    decode failures fall back to a single URL-based image block.
    """
    import base64
    import io

    try:
        validated_url, pinned_ip = _resolve_gif_target(url)
    except ValueError:
        return []
    except Exception:
        # Transient DNS or resolution error on a non-blocked hostname.
        return [{"type": "image", "source": {"type": "url", "url": url}}]

    try:
        try:
            data = _fetch_gif_bytes(validated_url, pinned_ip, max_bytes=_MAX_GIF_BYTES)
        except ValueError:
            return []
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        n_frames = getattr(img, "n_frames", 1)
        if n_frames <= 1:
            # Static image, just one frame.
            return [{"type": "image", "source": {"type": "url", "url": url}}]
        # Pick evenly spaced frame indices including the first and last.
        take = min(max_frames, n_frames)
        indices = [round(i * (n_frames - 1) / (take - 1)) for i in range(take)] if take > 1 else [0]
        blocks: list[dict] = []
        for idx in indices:
            img.seek(idx)
            frame = img.convert("RGB")
            buf = io.BytesIO()
            frame.save(buf, format="PNG", optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            blocks.append({
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": b64},
            })
        return blocks
    except Exception:
        # Fallback: single URL-based image block.
        return [{"type": "image", "source": {"type": "url", "url": url}}]


def _parse_data_uri_image_block(entry: Any) -> Optional[dict]:
    """Parse a single data-URI image string into an Anthropic image block, or None."""
    if not isinstance(entry, str) or not entry.startswith("data:") or "," not in entry:
        return None
    header, b64 = entry.split(",", 1)
    if not b64:
        return None
    media_type = header[5:].split(";", 1)[0].strip()
    if not media_type:
        return None
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": media_type, "data": b64},
    }


def transform_image_messages(messages: list[dict]) -> list[dict]:
    """Convert image data (GIF URLs and pasted base64 images) into content blocks for Claude vision.

    For animated GIFs, extracts up to 4 evenly spaced frames and sends
    them all so the model can see motion, not just the first frame.
    """
    result = []
    for msg in messages:
        content = msg.get("content", "")
        raw_images = msg.get("images")
        image_data = msg.get("image")
        # Preserve the model field so downstream providers (Gemini) can
        # label assistant messages by their source model. Without this,
        # multi-AI chats lose cross-model attribution and Gemini thinks
        # it has no access to Claude's prior responses.
        source_model = msg.get("model")

        if isinstance(raw_images, list) and raw_images:
            candidates = raw_images
        elif image_data is not None:
            candidates = [image_data]
        else:
            candidates = []

        blocks: list[dict] = [
            block
            for entry in candidates
            if (block := _parse_data_uri_image_block(entry)) is not None
        ]

        if blocks:
            stripped = content.strip() if isinstance(content, str) else ""
            if stripped and stripped not in ("[image]", "[images]"):
                text = content
            elif len(blocks) > 1:
                text = "The user pasted these images. Describe what you see."
            else:
                text = "The user pasted this image. Describe what you see."
            blocks.append({"type": "text", "text": text})
            new_msg: dict = {"role": msg["role"], "content": blocks}
            if source_model:
                new_msg["model"] = source_model
            result.append(new_msg)
        elif isinstance(content, str) and GIF_RE.search(content):
            blocks = []
            remaining = content
            for match in GIF_RE.finditer(content):
                url = match.group(1)
                # Single frame is enough for reaction GIFs and keeps response fast.
                blocks.extend(_extract_gif_frames(url, max_frames=1))
                remaining = remaining.replace(match.group(0), "").strip()
            text = (
                remaining
                or "The user sent this GIF. React to it briefly and playfully."
            )
            blocks.append({"type": "text", "text": text})
            new_msg = {"role": msg["role"], "content": blocks}
            if source_model:
                new_msg["model"] = source_model
            result.append(new_msg)
        else:
            new_msg = {"role": msg["role"], "content": content}
            if source_model:
                new_msg["model"] = source_model
            result.append(new_msg)
    return result



def _build_workspace_doc_index() -> str:
    """Return a compact list of draft and spec docs (filenames only, no content).

    Lets the model answer 'what is the status of X' questions without filesystem
    discovery calls. Draft = in-progress; spec = promoted/complete. Capped at
    ~50 entries to keep the injected block small (→1699).
    """
    parts: list[str] = []
    try:
        draft_dir = PROJECT_ROOT / "docs" / "draft"
        if draft_dir.is_dir():
            drafts = sorted(
                p.name for p in draft_dir.iterdir()
                if p.suffix == ".md" and not p.name.startswith("_")
            )[:25]
            if drafts:
                parts.append("Draft docs (in progress): " + ", ".join(drafts))
    except Exception:
        pass
    try:
        spec_dir = PROJECT_ROOT / "docs" / "spec"
        if spec_dir.is_dir():
            specs = sorted(
                p.name for p in spec_dir.iterdir()
                if p.suffix == ".md" and not p.name.startswith("_")
            )[:25]
            if specs:
                parts.append("Spec docs (promoted/complete): " + ", ".join(specs))
    except Exception:
        pass
    return "\n".join(parts)


# Longest a reply waits for any one piece of background information. Missing
# context makes an answer a little less informed; waiting on it made chat
# look dead for minutes.
CONTEXT_STEP_TIMEOUT_S = 4.0


async def gather_context_step(name: str, step, default):
    """Run one background-information step, giving up when slow or broken."""
    started = time.monotonic()
    try:
        return await asyncio.wait_for(step, CONTEXT_STEP_TIMEOUT_S)
    except asyncio.TimeoutError:
        _context_log.warning("chat context step %s skipped after %.1fs", name, time.monotonic() - started)
    except Exception:
        _context_log.warning("chat context step %s failed", name, exc_info=True)
    return default


async def add_chat_context(messages: list[dict], last_text, *, tab_id: str, use_tools: bool) -> list[dict]:
    """Put background information in front of the conversation.

    The three lookups run side by side, so a reply waits for the slowest one
    and not for all of them in turn. Order: earlier chats, connected
    services, then the workspace summary.
    """
    async def no_services():
        return ""

    memory, services, workspace = await asyncio.gather(
        gather_context_step("memory", build_memory_context(current_tab_id=tab_id), default=[]),
        gather_context_step(
            "services", no_services() if use_tools else context_provider.build(last_text), default=""
        ),
        gather_context_step("workspace", build_baseline_context(), default=""),
    )
    context = list(memory)
    context += [{"role": "user", "content": text} for text in (services, workspace) if text]
    return context + messages


async def build_baseline_context() -> str:
    """Always-on system context injected into every chat turn."""
    lines = []
    os_name = settings_store.get("os_name") or "yourOS"
    user_name = settings_store.get("user_name") or ""
    standing = settings_store.get("standing_instructions") or ""
    lines.append(
        f"You are the AI assistant inside {os_name}, a personal AI operating system running locally on the user's machine."
    )
    if user_name:
        lines.append(f"The user's name is {user_name}.")
    if standing:
        lines.append(f"STANDING INSTRUCTIONS (from the user, always apply):\n{standing}")
    try:
        needles = await ostk.list_tasks(status="open")
        if needles:
            lines.append("Current open work items:")
            for n in needles[:10]:
                pri = n.get("priority", "")
                title = n.get("title", "")
                lines.append(f"  [{pri}] {title}")
    except Exception:
        pass
    doc_index = _build_workspace_doc_index()
    if doc_index:
        lines.append(doc_index)
    return "\n".join(lines)





def _resolve_ws_gemini_pathway(raw) -> str:
    """Normalize incoming WebSocket gemini_pathway or fall back to settings."""
    if isinstance(raw, str) and raw.strip() in VALID_GEMINI_PATHWAYS:
        return raw.strip()
    stored = settings_store.get("gemini_pathway", "auto")
    if isinstance(stored, str) and stored.strip() in VALID_GEMINI_PATHWAYS:
        return stored.strip()
    return "auto"


def _resolve_ws_claude_pathway(raw) -> str:
    """Normalize incoming WebSocket claude_pathway or fall back to settings."""
    if isinstance(raw, str) and raw.strip() in VALID_CLAUDE_PATHWAYS:
        return raw.strip()
    stored = settings_store.get("claude_pathway", "auto")
    if isinstance(stored, str) and stored.strip() in VALID_CLAUDE_PATHWAYS:
        return stored.strip()
    return "auto"


_PROVIDER_MODEL_SETTINGS_KEY: dict[str, str] = {
    "claude": "claude_model",
    "gemini": "gemini_model",
    "codex": "codex_model",
}


def _resolve_ws_model_id(raw, provider: str) -> Optional[str]:
    """Normalize incoming WebSocket model_id or fall back to per-provider setting."""
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    settings_key = _PROVIDER_MODEL_SETTINGS_KEY.get(provider)
    if settings_key:
        stored = settings_store.get(settings_key, "")
        if isinstance(stored, str) and stored.strip():
            return stored.strip()
    return None


def _resolve_model_display_label(provider: str, model_id: Optional[str]) -> str:
    """Resolve a plain-language display label for (provider, model_id)."""
    clean_id = model_id.strip() if isinstance(model_id, str) else ""
    if not clean_id:
        return ""
    prov = (provider or "").strip().lower()
    try:
        if prov == "claude":
            from services.anthropic_models import ANTHROPIC_MODELS
            from services.gemini_models import (
                cached_antigravity_claude_models,
                format_antigravity_model_label,
            )

            for item in ANTHROPIC_MODELS:
                if item.get("id") == clean_id and item.get("label"):
                    return str(item["label"])
            for item in cached_antigravity_claude_models():
                if item.get("id") == clean_id and item.get("label"):
                    return str(item["label"])
            formatted_ag_claude = format_antigravity_model_label(clean_id)
            if formatted_ag_claude:
                return formatted_ag_claude
        elif prov == "gemini":
            from services import antigravity_provider
            from services.gemini_models import (
                GEMINI_MODELS,
                cached_antigravity_gemini_models,
                format_antigravity_model_label,
            )

            for item in cached_antigravity_gemini_models():
                if item.get("id") == clean_id and item.get("label"):
                    return str(item["label"])
            for item in GEMINI_MODELS:
                if item.get("id") == clean_id and item.get("label"):
                    return str(item["label"])
            formatted_ag = format_antigravity_model_label(clean_id)
            if formatted_ag:
                return formatted_ag
            if clean_id == getattr(antigravity_provider, "DEFAULT_MODEL", ""):
                return "Gemini Neon (Google plan)"
        elif prov == "codex":
            from services.codex_models import FALLBACK_CODEX_MODELS, list_codex_models

            for item in list_codex_models():
                if item.get("id") == clean_id and item.get("label"):
                    return str(item["label"])
            for item in FALLBACK_CODEX_MODELS:
                if item.get("id") == clean_id and item.get("label"):
                    return str(item["label"])
    except Exception:
        pass
    return clean_id


class _PlanCaptureWS:
    """WebSocket proxy that buffers plan text and suppresses the provider's done frame."""

    def __init__(self, inner: WebSocket) -> None:
        self._inner = inner
        self.collected_tokens: list[str] = []
        self.had_error: bool = False

    @property
    def text(self) -> str:
        return "".join(self.collected_tokens)

    async def send_json(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        msg_type = data.get("type")
        if msg_type == "done":
            return
        if msg_type in ("token", "text"):
            chunk = data.get("data")
            if isinstance(chunk, str):
                self.collected_tokens.append(chunk)
            return
        if msg_type == "error":
            self.had_error = True
        await self._inner.send_json(data)


def _append_plan_mode_instruction(messages: list[dict]) -> list[dict]:
    """Return a shallow copy of messages with plan-mode instructions appended to the last user turn."""
    plan_note = (
        "\n\n[Plan mode is ON for this turn. Write your full step-by-step plan inside "
        "<plan>...</plan> tags. Do not call any tools or take any actions. "
        "Stop after </plan> so the user can approve, cancel, or revise the plan first.]"
    )
    out = [dict(m) for m in messages]
    for idx in range(len(out) - 1, -1, -1):
        if out[idx].get("role") == "user":
            content = out[idx].get("content", "")
            if isinstance(content, str):
                out[idx]["content"] = content + plan_note
            elif isinstance(content, list):
                out[idx]["content"] = list(content) + [{"type": "text", "text": plan_note}]
            return out
    out.append({"role": "user", "content": plan_note.strip()})
    return out


async def call_model(
    provider: str,
    messages: list[dict],
    websocket: WebSocket,
    label: str = "",
    use_tools: bool = False,
    tab_id: str = "",
    claude_tier: str = "",
    plan_mode: bool = False,
    force_plan_mode: bool = False,
    gemini_pathway: Optional[str] = None,
    claude_pathway: Optional[str] = None,
    model_id: Optional[str] = None,
):
    """Call a single model and stream the response, returning the full text."""
    # Remote devices below "control" permission are strictly text-only (no Mac tools).
    if not remote_tools_allowed():
        use_tools = False
        plan_mode = False

    if label:
        _display_label = _resolve_model_display_label(provider, model_id)
        await websocket.send_json({
            "type": "model_label",
            "data": label,
            "provider": provider.lower(),
            "model_id": model_id or "",
            "model_label": _display_label,
        })

    # Register this chat turn as an agent so it appears in the Agents
    # page and Activity feed regardless of which provider answered.
    #
    # Naming: when the user message starts with a saa verb ("saa foo",
    # "diagnose foo", "ship foo"), use a slug of the task text so each
    # ask becomes its own visible agent row. Otherwise fall back to a
    # per-tab generic name so idle chat still shows up but does not
    # clutter the list with one row per passing remark.
    last_user = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                last_user = c
            break

    import re as _re
    _SAA_VERBS = ("saa", "diagnose", "ship", "implement", "build", "fix")
    def _slugify_task(text: str) -> str:
        s = text.strip().lower()
        s = _re.sub(r"[^a-z0-9]+", "-", s).strip("-")
        return s[:40] or "task"

    stripped = (last_user or "").strip()
    lowered = stripped.lower()
    matched_verb: str | None = None
    for verb in _SAA_VERBS:
        if lowered.startswith(verb + " ") or lowered == verb:
            matched_verb = verb
            break
    if matched_verb:
        task_text = stripped[len(matched_verb):].strip() or matched_verb
        chat_agent_name = f"{matched_verb}-{_slugify_task(task_text)}"
    else:
        chat_agent_name = f"chat-{tab_id[:8]}" if tab_id else "chat-default"
    try:
        from routers.agents import register_chat_session
        _fire_and_forget(register_chat_session(
            chat_agent_name,
            model=provider,
            prompt_preview=last_user,
        ))
    except Exception:
        pass

    # Keep the original untransformed messages for plan_mode_store so resume
    # applies cross-model transforms cleanly once.
    original_messages = list(messages)

    # Rewrite cross-model assistant turns so this provider only sees its own
    # prior responses as role:assistant. Other models' turns become user-role
    # context with a [ModelName]: prefix, enabling cross-model references in
    # single-model follow-ups after an all-mode broadcast exchange.
    from services.chat_providers import _transform_messages_for_provider
    messages = _transform_messages_for_provider(messages, provider)

    full_text = ""
    status = "completed"
    try:
        if os.environ.get("YOUROS_MOCK_LLM"):
            # Deterministic mock for CI smoke / clean-profile runs (no creds).
            full_text = await chat_service.stream_mock(messages, websocket, tab_id=tab_id)
        elif plan_mode and provider in ("claude", "codex", "gemini"):
            from services.plan_mode_store import extract_plan, is_trivial, plan_mode_store

            if force_plan_mode or not is_trivial(last_user):
                plan_messages = _append_plan_mode_instruction(messages)
                plan_ws = _PlanCaptureWS(websocket)
                if provider == "claude":
                    _plan_kwargs: dict = {"tab_id": tab_id, "claude_tier": claude_tier}
                    if _accepts_kwarg(chat_service.stream_anthropic, "disable_tools"):
                        _plan_kwargs["disable_tools"] = True
                    if model_id is not None and _accepts_kwarg(chat_service.stream_anthropic, "model_id"):
                        _plan_kwargs["model_id"] = model_id
                    if claude_pathway is not None and _accepts_kwarg(chat_service.stream_anthropic, "claude_pathway"):
                        _plan_kwargs["claude_pathway"] = claude_pathway
                    raw_plan_reply = await chat_service.stream_anthropic(plan_messages, plan_ws, **_plan_kwargs)  # type: ignore[arg-type]
                elif provider == "gemini":
                    _plan_kwargs = {"tab_id": tab_id}
                    if gemini_pathway is not None and _accepts_kwarg(chat_service.stream_gemini, "gemini_pathway"):
                        _plan_kwargs["gemini_pathway"] = gemini_pathway
                    if model_id is not None and _accepts_kwarg(chat_service.stream_gemini, "model_id"):
                        _plan_kwargs["model_id"] = model_id
                    if _accepts_kwarg(chat_service.stream_gemini, "use_tools"):
                        _plan_kwargs["use_tools"] = use_tools
                    if _accepts_kwarg(chat_service.stream_gemini, "plan_mode"):
                        _plan_kwargs["plan_mode"] = True
                    raw_plan_reply = await chat_service.stream_gemini(plan_messages, plan_ws, **_plan_kwargs)  # type: ignore[arg-type]
                else:
                    _plan_kwargs = {"tab_id": tab_id}
                    if model_id is not None and _accepts_kwarg(chat_service.stream_codex, "model_id"):
                        _plan_kwargs["model_id"] = model_id
                    if _accepts_kwarg(chat_service.stream_codex, "use_tools"):
                        _plan_kwargs["use_tools"] = use_tools
                    if _accepts_kwarg(chat_service.stream_codex, "plan_mode"):
                        _plan_kwargs["plan_mode"] = True
                    raw_plan_reply = await chat_service.stream_codex(plan_messages, plan_ws, **_plan_kwargs)  # type: ignore[arg-type]

                if plan_ws.had_error:
                    return ""

                raw_plan_text = plan_ws.text or raw_plan_reply or ""
                plan_text = extract_plan(raw_plan_text) or raw_plan_text.strip()
                plan_id = str(uuid.uuid4())
                effective_model_id = (
                    model_id
                    if isinstance(model_id, str) and model_id.strip()
                    else _resolve_ws_model_id(None, provider)
                )
                plan_mode_store.store(
                    plan_id=plan_id,
                    messages=original_messages,
                    tab_id=tab_id,
                    model=provider,
                    plan=plan_text,
                    model_id=effective_model_id,
                    claude_tier=claude_tier,
                )
                await websocket.send_json({
                    "type": "plan_banner",
                    "data": {"id": plan_id, "plan": plan_text},
                })
                await websocket.send_json({"type": "done"})
                return ""

            # Trivial message while plan_mode=True: run normally without pausing.
            if provider == "claude":
                if use_tools:
                    _claude_kwargs = {"tab_id": tab_id, "plan_mode": False, "claude_tier": claude_tier}
                    if model_id is not None and _accepts_kwarg(chat_service.agent_anthropic, "model_id"):
                        _claude_kwargs["model_id"] = model_id
                    if claude_pathway is not None and _accepts_kwarg(chat_service.agent_anthropic, "claude_pathway"):
                        _claude_kwargs["claude_pathway"] = claude_pathway
                    full_text = await chat_service.agent_anthropic(messages, websocket, **_claude_kwargs)
                else:
                    _claude_kwargs = {"tab_id": tab_id, "claude_tier": claude_tier}
                    if _accepts_kwarg(chat_service.stream_anthropic, "disable_tools"):
                        _claude_kwargs["disable_tools"] = True
                    if model_id is not None and _accepts_kwarg(chat_service.stream_anthropic, "model_id"):
                        _claude_kwargs["model_id"] = model_id
                    if claude_pathway is not None and _accepts_kwarg(chat_service.stream_anthropic, "claude_pathway"):
                        _claude_kwargs["claude_pathway"] = claude_pathway
                    full_text = await chat_service.stream_anthropic(messages, websocket, **_claude_kwargs)
            elif provider == "gemini":
                _gemini_kwargs: dict = {"tab_id": tab_id}
                if gemini_pathway is not None and _accepts_kwarg(chat_service.stream_gemini, "gemini_pathway"):
                    _gemini_kwargs["gemini_pathway"] = gemini_pathway
                if model_id is not None and _accepts_kwarg(chat_service.stream_gemini, "model_id"):
                    _gemini_kwargs["model_id"] = model_id
                if _accepts_kwarg(chat_service.stream_gemini, "use_tools"):
                    _gemini_kwargs["use_tools"] = use_tools
                if _accepts_kwarg(chat_service.stream_gemini, "plan_mode"):
                    _gemini_kwargs["plan_mode"] = False
                full_text = await chat_service.stream_gemini(messages, websocket, **_gemini_kwargs)
            else:
                _codex_kwargs: dict = {"tab_id": tab_id}
                if model_id is not None and _accepts_kwarg(chat_service.stream_codex, "model_id"):
                    _codex_kwargs["model_id"] = model_id
                if _accepts_kwarg(chat_service.stream_codex, "use_tools"):
                    _codex_kwargs["use_tools"] = use_tools
                if _accepts_kwarg(chat_service.stream_codex, "plan_mode"):
                    _codex_kwargs["plan_mode"] = False
                full_text = await chat_service.stream_codex(messages, websocket, **_codex_kwargs)
        elif provider == "claude":
            if use_tools:
                _claude_kwargs = {"tab_id": tab_id, "plan_mode": plan_mode, "claude_tier": claude_tier}
                if model_id is not None and _accepts_kwarg(chat_service.agent_anthropic, "model_id"):
                    _claude_kwargs["model_id"] = model_id
                if claude_pathway is not None and _accepts_kwarg(chat_service.agent_anthropic, "claude_pathway"):
                    _claude_kwargs["claude_pathway"] = claude_pathway
                full_text = await chat_service.agent_anthropic(messages, websocket, **_claude_kwargs)
            else:
                _claude_kwargs = {"tab_id": tab_id, "claude_tier": claude_tier}
                if _accepts_kwarg(chat_service.stream_anthropic, "disable_tools"):
                    _claude_kwargs["disable_tools"] = not use_tools
                if model_id is not None and _accepts_kwarg(chat_service.stream_anthropic, "model_id"):
                    _claude_kwargs["model_id"] = model_id
                if claude_pathway is not None and _accepts_kwarg(chat_service.stream_anthropic, "claude_pathway"):
                    _claude_kwargs["claude_pathway"] = claude_pathway
                full_text = await chat_service.stream_anthropic(messages, websocket, **_claude_kwargs)
        elif provider == "gemini":
            _gemini_kwargs: dict = {"tab_id": tab_id}
            if gemini_pathway is not None and _accepts_kwarg(chat_service.stream_gemini, "gemini_pathway"):
                _gemini_kwargs["gemini_pathway"] = gemini_pathway
            if model_id is not None and _accepts_kwarg(chat_service.stream_gemini, "model_id"):
                _gemini_kwargs["model_id"] = model_id
            if _accepts_kwarg(chat_service.stream_gemini, "use_tools"):
                _gemini_kwargs["use_tools"] = use_tools
            if _accepts_kwarg(chat_service.stream_gemini, "plan_mode"):
                _gemini_kwargs["plan_mode"] = plan_mode
            full_text = await chat_service.stream_gemini(messages, websocket, **_gemini_kwargs)
        elif provider == "codex":
            _codex_kwargs: dict = {"tab_id": tab_id}
            if model_id is not None and _accepts_kwarg(chat_service.stream_codex, "model_id"):
                _codex_kwargs["model_id"] = model_id
            if _accepts_kwarg(chat_service.stream_codex, "use_tools"):
                _codex_kwargs["use_tools"] = use_tools
            if _accepts_kwarg(chat_service.stream_codex, "plan_mode"):
                _codex_kwargs["plan_mode"] = plan_mode
            full_text = await chat_service.stream_codex(messages, websocket, **_codex_kwargs)
        else:
            await websocket.send_json({"type": "error", "data": f"Unknown model: {provider}"})
            status = "failed"
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except Exception:
        status = "failed"
        raise
    finally:
        try:
            from routers.agents import complete_chat_session
            _fire_and_forget(complete_chat_session(chat_agent_name, status=status))
        except Exception:
            pass

    return full_text


@router.get("/api/task-plan/{kind}")
def get_task_plan(kind: Kind, key: str):
    return read_plan(kind, key)


@router.get("/api/chat/history")
async def get_chat_history():
    """Return all saved chat tabs and the active tab id."""
    return chat_history_store.load()


@router.put("/api/chat/history")
async def put_chat_history(body: dict):
    """Merge and save chat history using delete-safe tombstones and revisions."""
    saved = chat_history_store.save(body)
    resp: dict = {"result": "saved", "data": saved, "tabs": saved.get("tabs", [])}
    if "revision" in saved:
        resp["revision"] = saved["revision"]
    return resp


@router.delete("/api/chat/history/tabs/{tab_id}")
async def delete_chat_history_tab(tab_id: str):
    """Delete a single chat tab and record a tombstone so stale devices cannot resurrect it."""
    saved = chat_history_store.delete_tab_tombstone(tab_id)
    plan_path("chat", tab_id).unlink(missing_ok=True)
    resp: dict = {"result": "deleted", "data": saved, "tabs": saved.get("tabs", [])}
    if "revision" in saved:
        resp["revision"] = saved["revision"]
    return resp


@router.delete("/api/chat/history")
async def clear_chat_history():
    """Clear all saved chat tabs after stopping any in-flight replies."""
    active_turns: list[_RunningTurn] = []
    seen_tasks: set[int] = set()
    for turn in list(_running_turns.values()) + list(_turns_by_reply.values()):
        tid = id(turn.task)
        if tid in seen_tasks:
            continue
        seen_tasks.add(tid)
        turn.stop_requested = True
        turn.skip_persist = True
        active_turns.append(turn)
        if not turn.task.done():
            turn.task.cancel()
    for _ws, queued in list(_not_started):
        queued.clear()
    if active_turns:
        await asyncio.gather(
            *(turn.task for turn in active_turns if not turn.task.done()),
            return_exceptions=True,
        )
    from services.plan_mode_store import plan_mode_store

    _turns_by_reply.clear()
    _running_turns.clear()
    _SEEN_REPLY_IDS.clear()
    plan_mode_store.clear()
    chat_history_store.clear()
    for path in plan_path("chat", "").parents[1].glob("*/task.md"):
        path.unlink(missing_ok=True)
    return {"result": "cleared"}


CHAT_ASGI_TIMEOUT_S = 120.0


async def _spawn_roadmap_agent() -> Optional[str]:
    """Spawn a Roadmap agent via the internal ASGI app. Returns agent name or None."""
    import time as _time
    from main import app as _app
    name = f"chat-roadmap-build-{int(_time.time())}"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=_app),
            base_url="http://testserver",
            timeout=CHAT_ASGI_TIMEOUT_S,
        ) as client:
            resp = await client.post(
                "/api/agents/spawn",
                json={"name": name, "template": "Roadmap", "prompt": ""},
            )
            if resp.status_code < 300:
                return name
    except Exception:
        pass
    return None


async def _wait_for_roadmap(timeout: float = 90.0) -> Optional[Path]:
    """Poll until roadmap.md appears on disk or timeout expires."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        path = _latest_roadmap_path()
        if path is not None:
            return path
        await asyncio.sleep(2.0)
    return None


@router.post("/api/chat/roadmap/create-tasks")
async def chat_create_tasks_from_roadmap(body: Optional[dict] = None):
    """Convert the latest roadmap ``.md`` into tasks on user request.

    The chat UI calls this endpoint when the user types a phrase
    like "create tasks from this roadmap". It reads the most recent
    roadmap under ``~/.youros/files/``, harvests actionable items via
    :func:`services.automation_outputs.parse_roadmap_items`, and runs
    the shared :func:`auto_create_tasks` pass so labels and dedup work
    the same way they do for every other automation.

    Request body is optional. When present it may carry:

        {
          "roadmap_path": "~/.youros/files/roadmap.md",
          "agent_name": "e2e-roadmap-check-123"
        }

    ``agent_name`` is used to tag the source name stored on each
    generated task so the test-artifact sweep can catch them. When the
    agent name starts with ``e2e-``, the source name gets the same
    ``e2e-`` prefix. This keeps e2e probe tasks cleanable even when the
    roadmap filename itself does not carry the prefix.

    Returns:

        {
          "status": "ok" | "no_roadmap",
          "reply": "<short chat-ready message>",
          "created": [{"id": "...", "title": "..."}, ...],
          "roadmap_path": "..."
        }

    When no roadmap is found, ``status`` is ``"no_roadmap"`` and
    ``reply`` is a plain-language suggestion. The caller renders the
    reply as an assistant message in the current chat tab.
    """
    from routers.projects import _resolve_readable_path
    from services import automation_outputs as _auto

    body = body or {}
    explicit_path = str(body.get("roadmap_path") or "").strip()
    agent_name = str(body.get("agent_name") or "").strip()
    roadmap_path: Optional[Path]
    if explicit_path:
        expanded = (
            str(Path(explicit_path).expanduser())
            if explicit_path.startswith("~")
            else explicit_path
        )
        roadmap_path = _resolve_readable_path(expanded)
        if not roadmap_path.is_file():
            raise HTTPException(status_code=400, detail="Roadmap path is not a file.")
    else:
        roadmap_path = _latest_roadmap_path()

    if roadmap_path is None or not roadmap_path.exists():
        # No roadmap on disk yet — spawn one and wait for it to land.
        spawned_name = await _spawn_roadmap_agent()
        if spawned_name:
            roadmap_path = await _wait_for_roadmap(timeout=90.0)
        if roadmap_path is None or not roadmap_path.exists():
            return {
                "status": "no_roadmap",
                "reply": (
                    "I started building a roadmap but it isn't ready yet. "
                    "Check the Agents page and try again in a moment."
                )
                if spawned_name
                else (
                    "I don't see a recent roadmap. Open or create one "
                    "first, then ask again."
                ),
                "created": [],
                "roadmap_path": "",
            }

    try:
        content = roadmap_path.read_text()
    except OSError as exc:
        return {
            "status": "no_roadmap",
            "reply": f"I could not read that roadmap: {exc}",
            "created": [],
            "roadmap_path": roadmap_path.as_posix(),
        }

    items = _auto.parse_roadmap_items(content)
    if not items:
        return {
            "status": "empty",
            "reply": (
                "I read the roadmap but could not find any items to "
                "turn into tasks. Add bullets under a Milestones or "
                "Next steps section and try again."
            ),
            "created": [],
            "roadmap_path": roadmap_path.as_posix(),
        }

    source_name = roadmap_path.stem or "roadmap"
    # When an e2e- prefixed agent drives this endpoint, stamp the e2e-
    # prefix onto the source name so the task-artifact sweep can catch
    # the generated tasks by their description. Production agents (no
    # e2e- prefix) are unaffected.
    if agent_name.lower().startswith("e2e-") and not source_name.lower().startswith("e2e-"):
        source_name = f"e2e-{source_name}"
    created = await _auto.auto_create_tasks(
        items,
        source_name=source_name,
        automation_kind="roadmap_from_chat",
        priority="P2",
    )
    count = len(created)
    if count == 0:
        reply = (
            "Those items were already open tasks, so nothing new was "
            "created."
        )
    else:
        noun = "task" if count == 1 else "tasks"
        reply = (
            f"Created {count} {noun} from {roadmap_path.name}. "
            "See them on the [Tasks page](/tasks)."
        )
    return {
        "status": "ok",
        "reply": reply,
        "created": created,
        "roadmap_path": roadmap_path.as_posix(),
    }


@router.post("/api/chat/peer/start")
async def start_peer_chat(body: dict):
    """Resume a pending peer-chat session with a user-chosen turn count.

    Called by the frontend after the user clicks one of the 1/2/3-turn
    buttons in the PeerChatTurnsPicker. Validates the turn count, stores
    it in the pending-session dict, and signals the asyncio Event that
    the WebSocket handler is blocking on, causing it to resume and run
    stream_multi_ai_conversation with the chosen turn count.
    """
    pending_id = (body or {}).get("pending_id", "")
    raw_turns = (body or {}).get("turns")
    turns = max(1, min(3, int(raw_turns) if raw_turns is not None else 2))
    state = _pending_peer_chats.get(pending_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Session expired or not found")
    state["turns"] = turns
    state["event"].set()
    return {"ok": True, "turns": turns}


_GIPHY_HTTP_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
_GIPHY_CACHE_TTL_S = 60.0
_GIPHY_CACHE_MAX_ENTRIES = 64
_giphy_cache: dict[tuple[str, int], tuple[float, list[dict]]] = {}


def _pick_giphy_image_urls(item: dict) -> tuple[str, str] | None:
    """Return (full_url, preview_url) for a GIPHY result, or None if unusable.

    Prefers lightweight thumbnails (preview_gif, fixed_width_small,
    fixed_width_downsampled) for the picker grid so thumbnails load quickly.
    """
    images = item.get("images")
    if not isinstance(images, dict):
        return None

    def _url_for(key: str) -> str:
        entry = images.get(key)
        if isinstance(entry, dict):
            val = entry.get("url")
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    full_url = (
        _url_for("fixed_height")
        or _url_for("fixed_width")
        or _url_for("downsized")
        or _url_for("original")
    )
    preview_url = (
        _url_for("preview_gif")
        or _url_for("fixed_width_small")
        or _url_for("fixed_width_downsampled")
        or _url_for("fixed_height_small")
        or _url_for("fixed_height_downsampled")
        or full_url
    )
    if not full_url:
        full_url = preview_url
    if not full_url:
        return None
    return full_url, preview_url


@router.get("/api/giphy/search")
async def search_giphy(
    q: str = Query(...),
    limit: int = Query(default=12, le=25),
    response: Response = None,  # type: ignore[assignment]
):
    """Search Giphy for GIFs with a short timeout and in-memory TTL cache."""
    query = q.strip()
    if not query:
        return []

    api_key = os.environ.get("GIPHY_API_KEY", "").strip()
    if not api_key:
        if response is not None:
            response.headers["X-Giphy-Status"] = "unconfigured"
        return []

    cache_key = (query.lower(), int(limit))
    now = time.monotonic()
    cached = _giphy_cache.get(cache_key)
    if cached is not None:
        cached_at, cached_items = cached
        if now - cached_at < _GIPHY_CACHE_TTL_S:
            if response is not None:
                response.headers["X-Giphy-Cache"] = "hit"
            return list(cached_items)
        _giphy_cache.pop(cache_key, None)

    try:
        async with httpx.AsyncClient(timeout=_GIPHY_HTTP_TIMEOUT) as client:
            resp = await client.get(
                "https://api.giphy.com/v1/gifs/search",
                params={"api_key": api_key, "q": query, "limit": limit, "rating": "g"},
            )
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="GIPHY search timed out. Please try again.",
        )
    except httpx.HTTPError:
        raise HTTPException(
            status_code=502,
            detail="Could not reach GIPHY right now. Please try again.",
        )

    if resp.status_code == 429:
        raise HTTPException(
            status_code=429,
            detail="GIPHY is rate-limiting searches right now. Try again in a moment.",
        )
    if resp.status_code in (401, 403):
        raise HTTPException(
            status_code=502,
            detail="GIPHY API key was rejected. Check GIPHY_API_KEY.",
        )
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail="GIPHY search failed right now. Please try again.",
        )

    try:
        data = resp.json()
    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="GIPHY returned an unreadable response. Please try again.",
        )

    results: list[dict] = []
    for g in data.get("data", []):
        if not isinstance(g, dict):
            continue
        urls = _pick_giphy_image_urls(g)
        if not urls:
            continue
        full_url, preview_url = urls
        results.append(
            {
                "id": str(g.get("id") or full_url),
                "url": full_url,
                "preview": preview_url,
                "title": str(g.get("title") or ""),
            }
        )

    if len(_giphy_cache) >= _GIPHY_CACHE_MAX_ENTRIES:
        expired = [k for k, (ts, _) in _giphy_cache.items() if now - ts >= _GIPHY_CACHE_TTL_S]
        for k in expired:
            _giphy_cache.pop(k, None)
        while len(_giphy_cache) >= _GIPHY_CACHE_MAX_ENTRIES:
            oldest_key = next(iter(_giphy_cache))
            _giphy_cache.pop(oldest_key, None)

    _giphy_cache[cache_key] = (now, results)
    if response is not None:
        response.headers["X-Giphy-Cache"] = "miss"
    return list(results)


_SLASH_HELP_TEXT = (
    "Available commands:\n"
    "  /status   . Show system status\n"
    "  /tasks    . List open tasks\n"
    "  /commit <message> . Commit with a message\n"
    "  /agents   . Show active and recent agents\n"
    "  /build-spec <slug> . Claim a spec and flip its status to Building\n"
    "  /remind <what and when> . Set a reminder (e.g. /remind call the vet at 3pm)\n"
    "  /mcp      . Info about MCP server management\n"
    "  /help     . Show this list"
)

_MCP_INFO_TEXT = (
    "MCP servers are managed in Settings. "
    "Go to Settings to add or remove servers."
)


_CONTROL_ONLY_SLASH_COMMANDS = frozenset(
    {
        "/commit",
        "/build-spec",
        "/saa",
        "/diagnose",
        "/fix",
        "/deploy",
        "/ship",
        "/implement",
        "/build",
    }
)


async def _handle_slash_command(text: str, websocket: WebSocket, tab_id: str = "") -> bool:
    """Intercept messages starting with ``/`` and run the matching command.

    Returns True if a command was handled (caller should skip AI routing).
    Returns False if the message is not a slash command.
    """
    if not isinstance(text, str) or not text.startswith("/"):
        return False

    parts = text.strip().split(None, 1)
    command = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""

    if command in _CONTROL_ONLY_SLASH_COMMANDS and not remote_tools_allowed():
        result = (
            f"The {command} command requires Full control on this device. "
            "Change this device to Full control in Settings on your Mac to run Mac commands."
        )
        await websocket.send_json({"type": "text", "data": result})
        await websocket.send_json({"type": "done"})
        return True

    result = ""

    if command == "/help":
        result = _SLASH_HELP_TEXT

    elif command == "/mcp":
        result = _MCP_INFO_TEXT

    elif command == "/status":
        try:
            result = await ostk.os_status()
        except Exception as exc:
            result = f"Could not get status: {exc}"

    elif command == "/tasks":
        try:
            tasks = await ostk.list_tasks(status="open")
            if not tasks:
                result = "No open tasks."
            else:
                lines = [f"Open tasks ({len(tasks)}):"]
                for t in tasks[:30]:
                    tid = t.get("id", "?")
                    title = t.get("title", "Untitled")
                    priority = t.get("priority", "")
                    status = t.get("status", "")
                    line = f"  {tid}"
                    if priority:
                        line += f" [{priority}]"
                    line += f" {title}"
                    if status:
                        line += f" ({status})"
                    lines.append(line)
                if len(tasks) > 30:
                    lines.append(f"  ... and {len(tasks) - 30} more")
                result = "\n".join(lines)
        except Exception as exc:
            result = f"Could not list tasks: {exc}"

    elif command == "/commit":
        if not args.strip():
            result = "Usage: /commit <message>"
        else:
            try:
                result = await ostk.commit(args.strip())
                if not result.strip():
                    result = "Commit completed."
            except Exception as exc:
                result = f"Commit failed: {exc}"

    elif command == "/agents":
        try:
            resp = await _fetch_agents_list()
            result = resp
        except Exception as exc:
            result = f"Could not list agents: {exc}"

    elif command == "/build-spec":
        slug = args.strip()
        if not slug or "/" in slug or "\\" in slug or ".." in slug:
            result = "Usage: /build-spec <slug>  (the spec name without path or extension)"
        else:
            try:
                import os as _os
                from pathlib import Path as _Path
                from config import get_active_repo_path
                from routers.specs import _ClaimBody, claim_spec

                _user_specs = _Path(_os.environ.get("MYOS_USER_SPECS_DIR", str(youros_home() / "specs")))
                _project_root = get_active_repo_path()
                _resolved: Optional[str] = None

                for _candidate in [
                    _user_specs / f"{slug}.md",
                    _project_root / "docs" / "draft" / f"{slug}.md",
                ]:
                    if _candidate.exists():
                        _resolved = str(_candidate.resolve())
                        break

                if _resolved is None:
                    result = (
                        f"Spec '{slug}' not found. "
                        f"Checked ~/.youros/specs/{slug}.md and docs/draft/{slug}.md."
                    )
                else:
                    _agent = f"chat-{tab_id[:8]}" if tab_id else "chat-slash"
                    _resp = await claim_spec(_resolved, _ClaimBody(agent=_agent, source="slash"))
                    _n = len(_resp.get("task_ids", []))
                    result = (
                        f"Spec '{slug}' claimed: {_n} task{'s' if _n != 1 else ''} queued. "
                        "Status is now Building."
                    )
            except Exception as exc:
                result = f"Could not claim spec '{slug}': {exc}"

    elif command == "/remind":
        if not args.strip():
            result = "Usage: /remind <what and when>\nExample: /remind call the vet at 3pm"
        else:
            handled_remind = await _handle_remind_me(f"remind me to {args}", websocket, tab_id=tab_id)
            if handled_remind:
                return True
            result = "Could not create reminder. Try: /remind call the vet at 3pm"

    else:
        result = "Unknown command. Type /help for available commands."

    await websocket.send_json({"type": "text", "data": result})
    await websocket.send_json({"type": "done"})
    return True


async def _fetch_agents_list() -> str:
    """Fetch and format the agents list for the /agents slash command."""
    _port = os.environ.get("PORT", os.environ.get("UVICORN_PORT", "8000"))
    data = None
    for _scheme in ("https", "http"):
        try:
            async with httpx.AsyncClient(verify=False) as client:
                resp = await client.get(
                    f"{_scheme}://127.0.0.1:{_port}/api/agents", timeout=5
                )
                data = resp.json()
                break
        except Exception:
            continue
    if data is None:
        # Fall back to ostk kernel ps if neither scheme reaches the backend.
        ps = await ostk.kernel_ps()
        agents = ps.get("agents", [])
        if not agents:
            return "No agents found."
        lines = ["Agents:"]
        for a in agents:
            name = a.get("name", "?")
            status = a.get("status", "unknown")
            lines.append(f"  {name} ({status})")
        return "\n".join(lines)

    agents = data if isinstance(data, list) else data.get("agents", [])
    if not agents:
        return "No agents found."

    running = [a for a in agents if a.get("status") == "running"]
    recent = [a for a in agents if a.get("status") != "running"][:10]

    lines = []
    if running:
        lines.append(f"Running ({len(running)}):")
        for a in running:
            lines.append(f"  {a.get('name', '?')}")
    if recent:
        lines.append(f"Recent ({len(recent)}):")
        for a in recent:
            name = a.get("name", "?")
            status = a.get("status", "unknown")
            lines.append(f"  {name} ({status})")
    return "\n".join(lines) if lines else "No agents found."


def build_thread_context(messages: list[dict], thread_id: str) -> list[dict]:
    """Return only the messages that belong to the given thread.

    The root message (whose id == thread_id) is included first, followed
    by all messages whose thread_id field matches. This isolates the AI's
    context so replies in thread A never see thread B's content.

    ``messages`` is the full flat list the client sent (already cleaned).
    Each message may carry an optional ``thread_id`` and ``id`` field.
    """
    result: list[dict] = []
    for msg in messages:
        msg_id = msg.get("id", "")
        msg_thread_id = msg.get("thread_id")
        # Include the root message itself.
        if msg_id == thread_id and not msg_thread_id:
            result.append(msg)
        # Include all messages in this thread.
        elif msg_thread_id == thread_id:
            result.append(msg)
    return result


# Terminal frame types. When one of these is sent, the frontend considers
# the turn complete and tears down its "thinking" state. If the server
# exits a turn without emitting one, useWebSocket's onclose fallback fires
# the "Connection dropped before the response finished" banner. The
# _TerminalTrackingWS wrapper below watches for these so we can emit a
# guaranteed fallback in a finally block.
_TERMINAL_FRAME_TYPES = {"done", "error"}


@dataclass
class _RunningTurn:
    """A reply being written right now, reachable from any connection."""

    tab_id: str
    message_id: str
    ws: "_TerminalTrackingWS"
    task: asyncio.Task
    # Group replies stream several bubbles at once and cannot be replayed as one.
    can_rejoin: bool
    stop_requested: bool = False
    save_tab_id: str = ""
    skip_persist: bool = False


# tab id -> the reply in progress. A phone that lost its connection finds its
# reply here again, and Stop works from whichever connection sends it.
_running_turns: dict[str, _RunningTurn] = {}

# reply id -> the same, and also replies still waiting in line. Stop names the
# reply it means, so a late one can never stop the reply after it.
_turns_by_reply: dict[str, _RunningTurn] = {}

# Every open connection and the questions it has not started yet. One window
# has one connection, so a second chat's question can wait here.
_not_started: list[tuple[WebSocket, deque[dict]]] = []

# Bounded map of seen assistant_message_id -> "running" | "done" so reconnect
# retries or duplicate sends never execute the same turn twice.
_SEEN_REPLY_IDS_MAX = 500
_SEEN_REPLY_IDS: OrderedDict[str, str] = OrderedDict()


def _set_seen_reply_state(reply_id: str, state: str) -> None:
    if not reply_id:
        return
    _SEEN_REPLY_IDS[reply_id] = state
    _SEEN_REPLY_IDS.move_to_end(reply_id)
    while len(_SEEN_REPLY_IDS) > _SEEN_REPLY_IDS_MAX:
        _SEEN_REPLY_IDS.popitem(last=False)


def _wants_a_reply(item: dict) -> bool:
    """True for a question, and for a plan that was approved or sent back."""
    return bool(item.get("messages")) or item.get("type") in ("plan_confirm", "plan_revise")


def _find_not_started(message_id: str) -> Optional[tuple[WebSocket, deque[dict], dict]]:
    for websocket, queued in _not_started:
        for item in queued:
            if _wants_a_reply(item) and item.get("assistant_message_id") == message_id:
                return websocket, queued, item
    return None


# tab id -> whose turn it is. Replies in one chat run one at a time, in the
# order they arrived, whichever device they came from.
_chat_lines: dict[str, tuple[asyncio.Lock, int]] = {}


@asynccontextmanager
async def _next_in_line(tab_id: str):
    """Wait for this chat's earlier replies to finish."""
    lock, waiting = _chat_lines.get(tab_id) or (asyncio.Lock(), 0)
    _chat_lines[tab_id] = (lock, waiting + 1)
    try:
        async with lock:
            yield
    finally:
        lock, waiting = _chat_lines[tab_id]
        if waiting > 1:
            _chat_lines[tab_id] = (lock, waiting - 1)
        else:
            del _chat_lines[tab_id]


_HAND_OVER_LIMIT = 10  # seconds for a new connection to take the reply so far
_WATCHER_LIMIT = 2  # a second screen this slow is dropped, not waited for


def _turn_matches_reply(turn: _RunningTurn, message_id: str) -> bool:
    return bool(
        turn.message_id
        and (turn.message_id == message_id or message_id.startswith(f"{turn.message_id}-"))
    )


def _find_running_turn(tab_id: str, message_id: str) -> Optional[_RunningTurn]:
    """Find a running turn by reply ID even if tab_id changed, falling back to tab_id."""
    tab_turn = _running_turns.get(tab_id) if tab_id else None
    if message_id:
        if tab_turn is not None and _turn_matches_reply(tab_turn, message_id):
            return tab_turn
        for turn in _running_turns.values():
            if _turn_matches_reply(turn, message_id):
                return turn
    return tab_turn


async def _rejoin_turn(websocket: WebSocket, tab_id: str, message_id: str) -> None:
    """Point a reply in progress at a new connection, or say it is over."""
    turn = _find_running_turn(tab_id, message_id)
    if _find_not_started(message_id) is not None:
        # Its turn has not come yet, so there is nothing to join. Ask again soon.
        await websocket.send_json({
            "type": "rejoin", "tab_id": tab_id, "reply_id": message_id,
            "data": {"running": True, "live": False},
        })
        return
    if turn is None or turn.task.done():
        from services.plan_mode_store import plan_mode_store

        # It may have ended with a plan that nobody was there to see.
        plan = plan_mode_store.waiting_from(message_id)
        await websocket.send_json({
            "type": "rejoin", "tab_id": tab_id, "reply_id": message_id,
            "data": {"running": False, **({"plan": plan} if plan else {})},
        })
        return
    if tab_id and tab_id != turn.tab_id:
        turn.save_tab_id = tab_id
    # If this exact socket is already receiving the live stream (for example,
    # the frontend rescued a tombstoned tab onto a fresh tab_id while still
    # connected), updating turn.save_tab_id above is all that is needed; skip
    # hand_over so we do not re-send collected_text or disrupt the stream.
    already_delivering = (
        (websocket is turn.ws._inner and not turn.ws.client_gone)
        or any(w is websocket for w in turn.ws._also_watching)
    )
    if already_delivering:
        return
    # Once the ending went out there is nothing live to join. The saved reply
    # is ready a moment later, when the phone asks again.
    if turn.message_id != message_id or not turn.can_rejoin or turn.ws.terminal_sent:
        await websocket.send_json({
            "type": "rejoin", "tab_id": tab_id, "reply_id": message_id,
            "data": {
                "running": True, "live": False,
                # A group reply shows as several bubbles, "a1", "a1-2" and so on.
                **({"message_id": turn.message_id} if turn.message_id and message_id.startswith(f"{turn.message_id}-") else {}),
            },
        })
        return
    await turn.ws.hand_over(websocket, message_id, tab_id=tab_id)


async def _stop_reply(websocket: WebSocket, tab_id: str, message_id: str) -> None:
    """Stop this one reply: running, waiting in line, or not started yet.

    When it already ended there is nothing to stop. Another reply may be
    running in the same chat by now, and nobody asked to stop that one.
    """
    turn = _turns_by_reply.get(message_id) if message_id else None
    if turn is None:
        candidate = _find_running_turn(tab_id, message_id)
        if candidate is not None and (not message_id or _turn_matches_reply(candidate, message_id)):
            turn = candidate
    if turn is not None and not turn.task.done():
        # Its own loop reports the stop, on this connection.
        turn.ws.move_to(websocket)
        turn.stop_requested = True
        turn.task.cancel()
        return
    screens = [websocket]
    waiting = _find_not_started(message_id)
    if waiting is not None:
        asked_from, queued, item = waiting
        queued.remove(item)
        if asked_from is not websocket:
            screens.append(asked_from)  # it still shows the question as waiting
    # When another reply is running here, say which. A screen that did not know
    # shows it again, with a Stop that works, instead of looking finished.
    other = _running_turns.get(tab_id)
    carries_on = other and other.message_id and not other.task.done() and not other.stop_requested
    running = {"still_running": other.message_id} if carries_on else {}
    for screen in screens:
        answer = _TerminalTrackingWS(screen, tab_id=tab_id, reply_id=message_id)
        try:
            await answer.send_json({"type": "cancelled"})
            await answer.send_json({"type": "done", "cancelled": True, **running})
        except Exception:
            _context_log.debug("A screen left before it heard about the stop", exc_info=True)


class _TerminalTrackingWS:
    """WebSocket facade that records whether a terminal frame was sent.

    We want a finally block in the per-message handler to emit a fallback
    ``error`` frame if, and only if, no terminal frame (``done`` / ``error``)
    has been sent during the turn. The cleanest way to observe that
    without touching every provider is to wrap the real ``WebSocket`` with
    a thin facade that forwards everything but flips ``terminal_sent``
    when it sees a terminal ``type`` on a ``send_json`` call.

    The facade is a drop-in replacement: ``send_json``, ``send_text``,
    ``receive_json``, ``accept``, ``close`` all pass straight through, and
    any attribute the underlying WS exposes (``.client_state``, etc.) is
    delegated via ``__getattr__``.
    """

    def __init__(self, inner: WebSocket, tab_id: str = "", reply_id: str = "") -> None:
        self._inner = inner
        # Other screens still showing this same reply.
        self._also_watching: list[WebSocket] = []
        # Set while the reply is being handed to another connection.
        self._handing_over: Optional[asyncio.Event] = None
        # A group reply writes several bubbles, each saved on its own.
        self._reply_id = reply_id
        self.bubbles: list[dict] = []
        self._active_bubble_id: str = ""
        self.terminal_sent: bool = False
        # How the reply ended: done, stopped or an error. Kept even when no
        # screen was there to hear it, for the next one that joins.
        self._ending: Optional[dict] = None
        self._tab_id = tab_id
        self._plan = TaskStream(tab_id) if tab_id else None
        # Set when the client disconnected mid-turn. The turn keeps running
        # to completion; failed sends are swallowed instead of raising.
        self.client_gone: bool = False
        # Capture streamed assistant text server-side so completed or partial
        # replies persist even if the client disconnects or cancels mid-turn.
        self.collected_tokens: list[str] = []
        # Distinct provider keys observed running tools or delegated steps in this turn.
        self.execution_providers: list[str] = []
        # Attached _RunningTurn once registered in _run_cancellable_turn.
        self.turn: Optional[_RunningTurn] = None

    @property
    def collected_text(self) -> str:
        return "".join(self.collected_tokens)

    def move_to(self, websocket: WebSocket) -> None:
        """Continue on another connection. A screen that is still there keeps watching."""
        before = self._inner
        if websocket is before:
            self.client_gone = False
            return
        still_there = (
            not self.client_gone
            and getattr(before, "client_state", None) != WebSocketState.DISCONNECTED
        )
        self._also_watching = [w for w in self._also_watching if w is not websocket]
        if still_there:
            self._also_watching.append(before)
        self._inner = websocket
        self.client_gone = False

    async def hand_over(self, websocket: WebSocket, message_id: str, tab_id: str = "") -> None:
        """Show another connection the reply so far, then continue there.

        Anything written meanwhile waits, so no word is lost, repeated or out
        of order, and a reply that ends right now still ends on the new screen.
        """
        while self._handing_over is not None:
            await self._handing_over.wait()
        moved = self._handing_over = asyncio.Event()
        try:
            payload_data: dict[str, Any] = {
                "running": True,
                "live": True,
                "message_id": message_id,
                "text": self.collected_text,
            }
            if len(self.bubbles) > 1:
                payload_data["bubbles"] = [
                    {
                        "id": b.get("id", ""),
                        "model": b.get("model", ""),
                        "text": b.get("text", b.get("content", "")),
                    }
                    for b in self.bubbles
                ]
            await asyncio.wait_for(
                websocket.send_json({
                    "type": "rejoin",
                    "tab_id": tab_id or self._tab_id,
                    "reply_id": message_id,
                    "data": payload_data,
                }),
                timeout=_HAND_OVER_LIMIT,
            )
            self.move_to(websocket)
        finally:
            self._handing_over = None
            moved.set()
        if self._ending is not None:
            # It ended while this connection waited for its turn.
            await websocket.send_json(self._ending)
            self.terminal_sent = True

    async def _deliver(self, how: str, data: Any, *, is_text: bool) -> bool:
        """Send one frame to every screen on this reply. True when one got it."""
        while self._handing_over is not None:
            await self._handing_over.wait()
        got_it = False
        inner = self._inner
        # Who should get these words. A screen that joins while they are on
        # their way already has them, from the reply so far.
        watching = list(self._also_watching)
        reached = [inner]
        try:
            await getattr(inner, how)(data)
            got_it = True
        except Exception:
            # The connection died before anyone noticed. The reply keeps
            # going and is saved; only this connection is given up on.
            if self._inner is inner:
                self.client_gone = True
        for screen in watching if is_text else list(self._also_watching):
            if any(screen is r for r in reached):
                continue
            reached.append(screen)
            try:
                await asyncio.wait_for(getattr(screen, how)(data), timeout=_WATCHER_LIMIT)
                got_it = True
            except Exception:
                if screen in self._also_watching:
                    self._also_watching.remove(screen)
        while not is_text:
            # Screens can also join while the others are being told. They have
            # the words so far, but not this.
            while self._handing_over is not None:
                await self._handing_over.wait()
            joined = next(
                (w for w in (self._inner, *self._also_watching) if not any(w is r for r in reached)), None
            )
            if joined is None:
                break
            reached.append(joined)
            try:
                await asyncio.wait_for(getattr(joined, how)(data), timeout=_HAND_OVER_LIMIT)
                got_it = True
            except Exception:
                if joined is self._inner:
                    self.client_gone = True
                else:
                    self._also_watching = [w for w in self._also_watching if w is not joined]
        return got_it

    def _collect(self, data: dict, chunk: str) -> None:
        self.collected_tokens.append(chunk)
        model = data.get("model")
        for bubble in reversed(self.bubbles):
            if bubble["model"] == model or not model:
                bubble["text"] += chunk
                break

    def _bubble_id_for(self, data: dict) -> str:
        model = data.get("model")
        for bubble in reversed(self.bubbles):
            if bubble["model"] == model or not model:
                return bubble.get("id") or self._active_bubble_id
        return self._active_bubble_id

    def _open_bubble(self, data: dict) -> dict:
        """Name a group reply's bubble, so every device and the saved copy agree."""
        info = data.get("data")
        if not isinstance(info, dict) or not info.get("model"):
            return data
        number = len(self.bubbles) + 1
        bubble_id = ""
        if self._reply_id:
            bubble_id = self._reply_id if number == 1 else f"{self._reply_id}-{number}"
        self.bubbles.append({"model": info["model"], "id": bubble_id, "text": ""})
        self._active_bubble_id = bubble_id
        return {**data, "data": {**info, "message_id": bubble_id}} if bubble_id else data

    def _record_execution_provider(self, actor: object) -> None:
        if isinstance(actor, str) and actor.strip():
            norm = actor.strip().lower()
            if norm not in self.execution_providers:
                self.execution_providers.append(norm)

    async def send_json(self, data: dict) -> bool:
        # Inject tab_id into every streaming frame so the frontend can filter by tab
        is_terminal = (
            isinstance(data, dict) and data.get("type") in _TERMINAL_FRAME_TYPES
        )
        msg_type = data.get("type") if isinstance(data, dict) else None
        if isinstance(data, dict):
            if msg_type in ("token", "text"):
                chunk = data.get("data")
                if isinstance(chunk, str) and chunk:
                    self._collect(data, chunk)
                if self._active_bubble_id and "message_id" not in data:
                    bubble_id = self._bubble_id_for(data)
                    if bubble_id:
                        data = {**data, "message_id": bubble_id}
            elif msg_type == "multi_ai_turn_start":
                data = self._open_bubble(data)
            elif msg_type == "tool_use":
                inner = data.get("data")
                actor = inner.get("actor") if isinstance(inner, dict) else data.get("actor")
                self._record_execution_provider(actor)
            elif msg_type == "execution_provider":
                inner = data.get("data")
                if isinstance(inner, dict):
                    self._record_execution_provider(inner.get("actor"))
        if self._plan and isinstance(data, dict):
            try:
                update = self._plan.consume(data)
                if update and data.get("type") == "todo-list":
                    data = update
                elif update:
                    if isinstance(update, dict):
                        if self._tab_id and "tab_id" not in update:
                            update = {**update, "tab_id": self._tab_id}
                        if self._reply_id and "reply_id" not in update:
                            update = {**update, "reply_id": self._reply_id}
                    await self._deliver("send_json", update, is_text=False)
            except (OSError, ValueError, TypeError):
                _context_log.warning("Could not update task checklist", exc_info=True)
        if isinstance(data, dict) and self._tab_id and "tab_id" not in data:
            data = {**data, "tab_id": self._tab_id}
        # Every word says which reply it belongs to, so a screen never has to guess.
        if isinstance(data, dict) and self._reply_id and "reply_id" not in data:
            data = {**data, "reply_id": self._reply_id}
        if isinstance(data, dict) and data.get("type") == "plan_banner" and self._reply_id:
            from services.plan_mode_store import plan_mode_store

            plan_mode_store.came_with(str((data.get("data") or {}).get("id") or ""), self._reply_id)
        # Send first, then flip terminal_sent. The previous order flipped
        # the flag BEFORE awaiting the inner send. If the inner send
        # raised (socket already half-closed, TLS reset, browser nav
        # mid-turn), the flag was True but no terminal frame ever
        # reached the client. The chat-router fallback at the end of
        # the turn loop checks terminal_sent and skipped emitting a
        # backup done because it thought the client got one. The client
        # then saw the socket close with no terminal frame and surfaced
        # "Connection dropped before the response finished" (→1290).
        got_it = await self._deliver("send_json", data, is_text=msg_type in ("token", "text"))
        if is_terminal:
            self._ending = self._ending or data
            self.terminal_sent = self.terminal_sent or got_it
        return got_it

    async def send_text(self, data: str) -> None:
        # Best-effort peek at the type field so raw send_text callers are
        # tracked too. If the payload is not JSON or not a dict with a
        # known terminal type, just forward untouched.
        is_terminal = is_text = False
        try:
            parsed = _json.loads(data)
            if isinstance(parsed, dict):
                is_terminal = parsed.get("type") in _TERMINAL_FRAME_TYPES
                is_text = parsed.get("type") in ("token", "text")
        except Exception:
            pass
        # Same ordering rule as send_json: flip terminal_sent only after
        # the inner send returns successfully so a failed send does not
        # falsely advertise that the client received a terminal frame.
        was_gone = self.client_gone
        got_it = await self._deliver("send_text", data, is_text=is_text)
        if not got_it and not was_gone:
            raise RuntimeError("The connection closed before this was sent.")
        if is_terminal:
            self._ending = self._ending or parsed
            self.terminal_sent = self.terminal_sent or got_it

    async def receive_json(self) -> dict:
        return await self._inner.receive_json()

    async def accept(self, *args, **kwargs):
        return await self._inner.accept(*args, **kwargs)

    async def close(self, *args, **kwargs):
        return await self._inner.close(*args, **kwargs)

    def __getattr__(self, name: str):
        # Delegate anything we did not explicitly wrap (client_state,
        # headers, scope, etc.) straight to the underlying WS.
        return getattr(self._inner, name)


async def _handle_add_task(text: str, websocket: WebSocket) -> bool:
    """Detect 'add task: X' and create a needle without hitting the AI."""
    title = _parse_add_task_title(text)
    if not title:
        return False
    try:
        await ostk.add_task(title)
        await websocket.send_json({"type": "token", "data": f"Added: {title}"})
        await websocket.send_json({"type": "done"})
        return True
    except Exception:
        return False


_GITHUB_PR_URL_RE = re.compile(
    r"https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)",
    re.IGNORECASE,
)


async def _handle_pr_review(text: str, websocket: WebSocket) -> bool:
    """Detect a GitHub PR URL and return a structured review via WebSocket.

    Sends {"type": "pr_review", "data": <review dict>} then {"type": "done"}.
    Returns False if no PR URL is found, so the message falls through to the
    normal AI routing path.
    """
    if not remote_tools_allowed():
        return False
    m = _GITHUB_PR_URL_RE.search(text)
    if not m:
        return False

    owner, repo, pr_number_str = m.group(1), m.group(2), m.group(3)
    pr_number = int(pr_number_str)

    await websocket.send_json({
        "type": "token",
        "data": f"Reviewing PR #{pr_number} in {owner}/{repo}...",
    })

    try:
        from services.pr_review import review_pr
        review = await review_pr(owner, repo, pr_number)
        await websocket.send_json({"type": "pr_review", "data": review})
        await websocket.send_json({"type": "done"})
    except RuntimeError as exc:
        await websocket.send_json({"type": "token", "data": str(exc)})
        await websocket.send_json({"type": "done"})
    except Exception as exc:
        await websocket.send_json({
            "type": "token",
            "data": f"Could not review this PR. Please try again. ({exc})",
        })
        await websocket.send_json({"type": "done"})
    return True


async def _handle_list_tasks(text: str, websocket: WebSocket) -> bool:
    """Detect 'show my tasks' and return open tasks without hitting the AI."""
    if not any(p.search(text) for p in _LIST_TASKS_PATTERNS):
        return False
    try:
        tasks = await ostk.list_tasks(status="open")
        if not tasks:
            reply = "No open tasks."
        else:
            lines = [
                f"{i + 1}. [{t.get('priority', '')}] {t.get('title', '')}"
                for i, t in enumerate(tasks[:30])
            ]
            reply = "Open tasks:\n" + "\n".join(lines)
        await websocket.send_json({"type": "token", "data": reply})
        await websocket.send_json({"type": "done"})
        return True
    except Exception:
        return False


async def _handle_remind_me(text: str, websocket: WebSocket, tab_id: str = "", data: dict = None) -> bool:
    """Detect reminder intent and create a reminder without hitting the AI.

    Handles both 'remind me to X at TIME' and 'text me at TIME to X' (AC3).
    Uses UTC as default timezone when none is configured (AC21).
    Asks for clarification when no time can be parsed (AC6/AC13).
    Includes the delivery channel in the confirmation message (AC12).
    """
    if not remote_tools_allowed():
        return False
    import re as _re
    _REMIND_PATTERN = _re.compile(
        r"\bremind\s+me\s+to\b|\btext\s+me\b",
        _re.IGNORECASE,
    )
    if not _REMIND_PATTERN.search(text):
        return False
    try:
        from services import reminders as _rem
        from services.settings_store import settings_store as _ss
        # AC21: default to UTC, not America/Chicago
        tz = _ss.get("time_zone") or _ss.get("timezone") or "UTC"
        parsed = _rem.parse_reminder(text, tz=tz)

        # AC6/AC13: if no time was found, ask rather than guess
        if not parsed.get("has_time", True):
            clarification = f"What time should I remind you to {parsed['text'].lower()}?"
            await websocket.send_json({"type": "token", "data": clarification})
            await websocket.send_json({"type": "done"})
            return True

        r = _rem.create_reminder(
            text=parsed["text"],
            fire_at_utc=parsed["fire_at_utc"],
            time_zone=tz,
            channel=parsed.get("channel", "default"),
            conversation_tab_id=tab_id or None,
        )
        fire_local = parsed["fire_at_utc"].astimezone(__import__("zoneinfo").ZoneInfo(tz))
        time_str = strftime_portable(fire_local, "%-I:%M %p on %a, %b %-d")

        # AC12: include channel in confirmation
        channel = r.get("channel", "default")
        _CHANNEL_LABELS = {
            "sms": "text message",
            "email": "email",
            "slack": "Slack",
            "imessage": "iMessage",
            "in_app": "in-app notification",
            "default": "notification",
        }
        channel_label = _CHANNEL_LABELS.get(channel, channel)

        # AC21: note UTC when timezone is not set
        tz_note = ""
        if not (_ss.get("time_zone") or _ss.get("timezone")):
            tz_note = " (times are in UTC since no timezone is set)"

        msg = f"Got it. I'll remind you to {r['text'].lower()} at {time_str} via {channel_label}{tz_note}."
        await websocket.send_json({"type": "token", "data": msg})
        await websocket.send_json({"type": "done"})
        return True
    except Exception:
        return False


MAX_HISTORY_MESSAGES = 20
MAX_HISTORY_CHARS = 60_000
_IMAGE_PLACEHOLDER_CHARS = len("[image]")


def _measure_message_chars(message: dict) -> int:
    """Estimate text size of one chat message without counting raw base64 payloads."""
    if not isinstance(message, dict):
        return 0
    content = message.get("content", "")
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, str):
                total += len(block)
            elif isinstance(block, dict):
                block_type = block.get("type", "")
                if block_type == "text":
                    text = block.get("text")
                    if isinstance(text, str):
                        total += len(text)
                elif block_type in ("image", "image_url"):
                    total += _IMAGE_PLACEHOLDER_CHARS
                elif isinstance(block.get("text"), str):
                    total += len(block["text"])
                elif isinstance(block.get("content"), str):
                    total += len(block["content"])
        return total
    return 0


_OLDER_MESSAGE_CHARS = 400
_OLDER_TOTAL_CHARS = 8_000
_FIRST_REQUEST_CHARS = 4_000


def _shorten_middle(text: str, limit: int) -> str:
    """Keep the start and the end. Limits and exceptions often come last."""
    if len(text) <= limit:
        return text
    end = limit // 3
    return f"{text[:limit - end].rstrip()} ... {text[-end:].lstrip()}"


def _shorten_older_messages(older: list[dict]) -> dict:
    """Turn the messages that no longer fit into one short recap.

    Written from the messages themselves, so it costs nothing and cannot
    invent anything. The first request is kept nearly whole, because it often
    sets the rules for everything after it. Then the newest get the room.
    """
    lines: list[str] = []
    used = 0
    first = next((m for m in older if m.get("role") == "user"), None)
    opening = ""
    for msg in [*([first] if first else []), *reversed([m for m in older if m is not first])]:
        content = msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                str(b.get("text") or "") if b.get("type") == "text" else "[picture]"
                for b in content if isinstance(b, dict)
            )
        text = " ".join(str(content).split())
        if not text:
            continue
        text = _shorten_middle(text, _FIRST_REQUEST_CHARS if msg is first else _OLDER_MESSAGE_CHARS)
        role = msg.get("role")
        who = {"user": "Person", "system": "Note"}.get(role) or str(msg.get("model") or "assistant").capitalize()
        line = f"{who}: {text}"
        if msg is first:
            opening = f"[The first request in this chat]\n{line}\n\n"
            continue
        if used + len(line) > _OLDER_TOTAL_CHARS:
            break
        lines.append(line)
        used += len(line)
    lines.reverse()
    return {"role": "user", "content": opening + "[Earlier in this chat, shortened]\n" + "\n".join(lines)}


def _trim_chat_history(
    messages: list[dict],
    max_messages: int = MAX_HISTORY_MESSAGES,
    max_chars: int = MAX_HISTORY_CHARS,
) -> tuple[list[dict], int, str]:
    """Keep the newest messages within count and character limits.

    Always preserves the most recent message (the current user prompt) even
    when it alone exceeds ``max_chars``. Returns ``(kept, omitted_count, reason)``
    where ``reason`` is ``""``, ``"count"``, ``"size"``, or ``"both"``.
    """
    if not messages:
        return [], 0, ""

    limit = max(1, max_messages)
    kept_rev: list[dict] = [messages[-1]]
    total_chars = _measure_message_chars(messages[-1])
    hit_size = False

    for msg in reversed(messages[:-1]):
        if len(kept_rev) >= limit:
            break
        msg_chars = _measure_message_chars(msg)
        if total_chars + msg_chars > max_chars:
            hit_size = True
            break
        kept_rev.append(msg)
        total_chars += msg_chars

    kept_rev.reverse()
    omitted_count = len(messages) - len(kept_rev)
    hit_count = len(messages) > limit

    if omitted_count == 0:
        reason = ""
    elif hit_size and hit_count:
        reason = "both"
    elif hit_size:
        reason = "size"
    else:
        reason = "count"

    return kept_rev, omitted_count, reason


@router.websocket("/ws/chat")
async def chat_websocket(websocket: WebSocket):

    await websocket.accept()
    # Register this socket in the process-wide active set so the shutdown
    # hook can notify every live client before uvicorn tears them down.
    _register_active_ws(websocket)

    queued_messages: deque[dict] = deque()
    _not_started.append((websocket, queued_messages))
    pending_recv: Optional[asyncio.Task] = None
    ws_disconnected = False

    async def _next_message() -> dict:
        nonlocal pending_recv, ws_disconnected
        if queued_messages:
            return queued_messages.popleft()
        if ws_disconnected:
            raise WebSocketDisconnect()
        if pending_recv is not None:
            task = pending_recv
            pending_recv = None
            return await task
        return await websocket.receive_json()

    async def _run_cancellable_turn(
        coro,
        tracked_ws: _TerminalTrackingWS,
        active_tab_id: str,
        message_id: str = "",
        can_rejoin: bool = False,
    ) -> bool:
        """Run a streaming turn coroutine while listening for client cancel frames.

        Returns True if cancelled by a client {"type": "cancel"} frame, False otherwise.
        """
        nonlocal pending_recv, ws_disconnected

        async def _when_it_is_my_turn() -> None:
            began = False
            try:
                async with _next_in_line(active_tab_id) if active_tab_id else nullcontext():
                    if active_tab_id:
                        _running_turns[active_tab_id] = turn
                    began = True
                    try:
                        await coro
                    finally:
                        if _running_turns.get(active_tab_id) is turn:
                            del _running_turns[active_tab_id]
            finally:
                if not began:
                    coro.close()  # stopped while waiting

        turn_task = asyncio.create_task(_when_it_is_my_turn())
        turn = _RunningTurn(
            tab_id=active_tab_id,
            message_id=message_id,
            ws=tracked_ws,
            task=turn_task,
            can_rejoin=can_rejoin,
        )
        tracked_ws.turn = turn
        if message_id:
            _turns_by_reply[message_id] = turn

        async def _say_stopped() -> None:
            if not tracked_ws.terminal_sent:
                await tracked_ws.send_json({"type": "cancelled"})
                await tracked_ws.send_json({"type": "done", "cancelled": True})

        try:
            while not turn_task.done():
                if pending_recv is None and not ws_disconnected:
                    pending_recv = asyncio.create_task(websocket.receive_json())
                wait_set: set[asyncio.Task] = {turn_task}
                if pending_recv is not None:
                    wait_set.add(pending_recv)
                done, _ = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
                if turn_task in done:
                    break
                if pending_recv is not None and pending_recv in done:
                    recv_task = pending_recv
                    pending_recv = None
                    try:
                        incoming = recv_task.result()
                    except WebSocketDisconnect:
                        # The client went away (drawer closed, network
                        # drop, page reload). That is not a Stop: only an
                        # explicit {"type": "cancel"} frame cancels a turn.
                        # Let the turn run to completion so the provider
                        # finishes cleanly (no half-killed warm process, no
                        # half-written transcript); sends that fail from
                        # here on are swallowed instead of raising.
                        ws_disconnected = True
                        tracked_ws.client_gone = True
                        continue
                    except Exception:
                        ws_disconnected = True
                        tracked_ws.client_gone = True
                        continue

                    if isinstance(incoming, dict) and incoming.get("type") == "cancel":
                        cancel_tab = incoming.get("tab_id", "")
                        cancel_reply = str(incoming.get("assistant_message_id") or "")
                        if cancel_reply and cancel_reply != message_id:
                            await _stop_reply(websocket, cancel_tab, cancel_reply)
                            continue
                        if (
                            (cancel_reply and cancel_reply == message_id)
                            or not cancel_tab
                            or not active_tab_id
                            or cancel_tab == active_tab_id
                        ):
                            turn.stop_requested = True
                            turn_task.cancel()
                            try:
                                await turn_task
                            except asyncio.CancelledError:
                                pass
                            await _say_stopped()
                            return True
                        # A cancel for another tab: that tab has no turn
                        # running on this socket. Queue it so the main loop
                        # acks it with frames tagged for that tab only.
                        queued_messages.append(incoming)
                        continue

                    if isinstance(incoming, dict) and incoming.get("type") == "rejoin":
                        await _rejoin_turn(
                            websocket,
                            str(incoming.get("tab_id") or ""),
                            str(incoming.get("assistant_message_id") or ""),
                        )
                        continue

                    queued_messages.append(incoming)

            if turn.stop_requested and turn_task.cancelled():
                # Stop came from another connection, after this one dropped.
                await _say_stopped()
                return True
            await turn_task
            if (
                ws_disconnected
                and not any(_wants_a_reply(m) for m in queued_messages)
                and getattr(websocket, "client_state", None) == WebSocketState.DISCONNECTED
            ):
                raise WebSocketDisconnect()
            return False
        except asyncio.CancelledError:
            if not turn_task.done():
                turn_task.cancel()
                try:
                    await turn_task
                except BaseException:
                    pass
            raise
        finally:
            if _turns_by_reply.get(message_id) is turn:
                del _turns_by_reply[message_id]

    async def _answer_plan(data: dict, plan: dict, *, approved: bool) -> None:
        """Carry out an approved plan, or write a new one.

        This is a reply like any other: it has a name, can be stopped and
        joined again, and is saved even when nobody is connected any more.
        """
        comment = str(data.get("comment") or "").strip()
        said = "Plan approved. Please proceed." if approved else (comment or "Please revise the plan.")
        tab = str(plan.get("tab_id") or "")
        name = str(data.get("assistant_message_id") or "")
        provider = str(plan.get("model") or "claude").strip().lower() or "claude"
        proposed = str(plan.get("plan") or "").strip()
        turn_messages = list(plan["messages"])
        if proposed:
            turn_messages.append({"role": "assistant", "content": f"<plan>\n{proposed}\n</plan>", "model": provider})
        turn_messages.append({"role": "user", "content": said})
        tab_token = chat_place.current_tab.set(tab)
        chat_token = chat_revision.current_chat.set(list(turn_messages))
        reply = _TerminalTrackingWS(websocket, tab_id=tab, reply_id=name)
        options: dict[str, Any] = {
            "label": provider.capitalize(), "use_tools": approved, "tab_id": tab, "plan_mode": not approved,
        }
        if not approved and _accepts_kwarg(call_model, "force_plan_mode"):
            options["force_plan_mode"] = True
        saved_model_id = (
            plan["model_id"]
            if "model_id" in plan
            else _resolve_ws_model_id(None, provider)
        )
        saved_claude_tier = str(plan.get("claude_tier") or "")
        extras: dict[str, Any] = {
            "model_id": saved_model_id,
            "gemini_pathway": _resolve_ws_gemini_pathway(None),
            "claude_pathway": _resolve_ws_claude_pathway(None),
        }
        if saved_claude_tier:
            extras["claude_tier"] = saved_claude_tier
        for key, value in extras.items():
            if _accepts_kwarg(call_model, key) and (key != "model_id" or value is not None):
                options[key] = value
        cancelled = False
        try:
            cancelled = await _run_cancellable_turn(
                call_model(provider, turn_messages, reply, **options),
                reply, tab, message_id=name, can_rejoin=bool(name),
            )
        except WebSocketDisconnect:
            raise
        except Exception as exc:
            _context_log.warning("A plan's answer failed", exc_info=True)
            await reply.send_json({"type": "error", "data": str(exc)})
        finally:
            chat_place.current_tab.reset(tab_token)
            chat_revision.current_chat.reset(chat_token)
            skip_persist = bool(reply.turn is not None and reply.turn.skip_persist)
            save_tab = (reply.turn.save_tab_id if reply.turn else "") or tab
            if not skip_persist and save_tab and name and reply.collected_text.strip():
                try:
                    chat_history_store.append_server_turn(
                        save_tab, None,
                        {
                            "role": "assistant", "id": name, "message_id": name, "content": reply.collected_text,
                            **({"cancelled": True} if cancelled else {}),
                            **({"execution_providers": list(reply.execution_providers)} if reply.execution_providers else {}),
                        },
                        model=provider,
                    )
                except Exception:
                    _context_log.warning("Could not save a plan's answer for chat %s", save_tab, exc_info=True)
            if not reply.terminal_sent:
                try:
                    await reply.send_json(reply._ending or {"type": "done"})
                except Exception:
                    _context_log.debug("Nobody was left to hear a plan's answer end", exc_info=True)

    active_seen_reply_id = ""

    def _finish_seen_reply() -> None:
        nonlocal active_seen_reply_id
        if active_seen_reply_id:
            if active_seen_reply_id in _SEEN_REPLY_IDS:
                _set_seen_reply_state(active_seen_reply_id, "done")
            active_seen_reply_id = ""

    try:
        while True:
            data = await _next_message()
            fallback_model = data.get("model", "@claude").lstrip("@")
            messages = data.get("messages", [])
            if isinstance(data.get("follow_up_of"), str):
                from services import tool_approvals

                if not tool_approvals.confirm_follow_up(data["follow_up_of"]):
                    # Another device already carried the chat on from this.
                    await _TerminalTrackingWS(
                        websocket,
                        tab_id=str(data.get("tab_id") or ""),
                        reply_id=str(data.get("assistant_message_id") or ""),
                    ).send_json(
                        {"type": "done", "cancelled": True}
                    )
                    continue
            # Thread-scoped reply support. When replyToId is provided, the
            # message belongs to a thread. thread_id is the id of the root
            # message that started that thread (same as replyToId on the
            # first reply, or the inherited thread_id on subsequent replies).
            reply_to_id: Optional[str] = data.get("replyToId")
            payload_thread_id: Optional[str] = data.get("thread_id")

            _msg_type = data.get("type")
            if _msg_type == "cancel":
                _cancel_tab = data.get("tab_id", "")
                if data.get("assistant_message_id"):
                    await _stop_reply(websocket, _cancel_tab, str(data["assistant_message_id"]))
                    continue
                _running = _running_turns.get(_cancel_tab)
                if _running is not None and not _running.task.done():
                    # The reply started on a connection that has since dropped.
                    # Its own loop reports the stop, on this connection.
                    _running.ws.move_to(websocket)
                    _running.stop_requested = True
                    _running.task.cancel()
                    continue
                _cancel_tracked = _TerminalTrackingWS(websocket, tab_id=_cancel_tab)
                await _cancel_tracked.send_json({"type": "cancelled"})
                await _cancel_tracked.send_json({"type": "done", "cancelled": True})
                continue

            if _msg_type == "rejoin":
                await _rejoin_turn(
                    websocket,
                    str(data.get("tab_id") or ""),
                    str(data.get("assistant_message_id") or ""),
                )
                continue

            # --- Plan confirmation intercept (→1533) ---
            # plan_confirm / plan_cancel / plan_revise arrive as bare
            # WebSocket messages without the normal ``messages`` payload.
            if _msg_type in ("plan_confirm", "plan_cancel", "plan_revise"):
                from services.plan_mode_store import plan_mode_store as _pms
                _plan_id = data.get("id", "")
                _pending = _pms.consume(_plan_id)

                # A plan belongs to the chat that asked for it, whichever is open now.
                _plan_screen = _TerminalTrackingWS(
                    websocket, tab_id=str((_pending or {}).get("tab_id") or data.get("tab_id") or ""),
                    reply_id=str(data.get("assistant_message_id") or ""),
                )
                if _msg_type == "plan_cancel":
                    await _plan_screen.send_json({"type": "token", "data": "Plan cancelled."})
                    await _plan_screen.send_json({"type": "done"})
                elif _pending:
                    await _answer_plan(data, _pending, approved=_msg_type == "plan_confirm")
                else:
                    # Plan not found (expired or double-clicked): just ack
                    await _plan_screen.send_json({"type": "done"})

                continue
            # --- End plan confirmation intercept ---

            if not messages:
                await _TerminalTrackingWS(
                    websocket, tab_id=str(data.get("tab_id") or ""), reply_id=str(data.get("assistant_message_id") or ""),
                ).send_json({"type": "error", "data": "No messages"})
                continue

            client_assistant_msg_id = (
                data["assistant_message_id"].strip()
                if isinstance(data.get("assistant_message_id"), str)
                else ""
            )
            early_tab_id = str(data.get("tab_id") or "")
            if client_assistant_msg_id:
                existing_turn = _find_running_turn(early_tab_id, client_assistant_msg_id)
                is_same_running_turn = (
                    existing_turn is not None
                    and not existing_turn.task.done()
                    and _turn_matches_reply(existing_turn, client_assistant_msg_id)
                )
                seen_state = _SEEN_REPLY_IDS.get(client_assistant_msg_id)
                if is_same_running_turn or seen_state == "running":
                    if is_same_running_turn:
                        await _rejoin_turn(websocket, early_tab_id, client_assistant_msg_id)
                    else:
                        await websocket.send_json({
                            "type": "rejoin",
                            "tab_id": early_tab_id,
                            "reply_id": client_assistant_msg_id,
                            "data": {"running": True, "live": False},
                        })
                    continue
                if seen_state == "done":
                    await websocket.send_json({
                        "type": "done",
                        "tab_id": early_tab_id,
                        "reply_id": client_assistant_msg_id,
                    })
                    continue
                _set_seen_reply_state(client_assistant_msg_id, "running")
                active_seen_reply_id = client_assistant_msg_id

            raw_last_message = (
                dict(messages[-1])
                if isinstance(messages[-1], dict) and messages[-1].get("role") == "user"
                else None
            )
            last_text = messages[-1].get("content", "")

            # What answers below without an AI also belongs to the chat it was asked in.
            _asked_in = _TerminalTrackingWS(
                websocket, tab_id=early_tab_id, reply_id=client_assistant_msg_id,
            )

            # --- Slash commands: intercept before AI routing ---
            if isinstance(last_text, str) and last_text.strip().startswith("/"):
                _slash_tab = data.get("tab_id", "")
                handled = await _handle_slash_command(last_text.strip(), _asked_in, tab_id=_slash_tab)
                if handled:
                    _finish_seen_reply()
                    continue

            tools_allowed = remote_tools_allowed()

            # --- Remind-me: intercept "remind me to X at TIME" ---
            if tools_allowed and isinstance(last_text, str):
                _remind_tab = data.get("tab_id", "")
                _remind_handled = await _handle_remind_me(last_text.strip(), _asked_in, tab_id=_remind_tab, data=data)
                if _remind_handled:
                    _finish_seen_reply()
                    continue

            # --- PR review: detect a GitHub PR URL and trigger a structured review ---
            if tools_allowed and isinstance(last_text, str):
                _pr_handled = await _handle_pr_review(last_text.strip(), _asked_in)
                if _pr_handled:
                    _finish_seen_reply()
                    continue

            # --- Add task: intercept "add task: X", "create task: X", etc. ---
            if isinstance(last_text, str):
                _add_task_handled = await _handle_add_task(last_text.strip(), _asked_in)
                if _add_task_handled:
                    _finish_seen_reply()
                    continue

            # --- List tasks: intercept "show my tasks", "list tasks", etc. ---
            if isinstance(last_text, str):
                _list_tasks_handled = await _handle_list_tasks(last_text.strip(), _asked_in)
                if _list_tasks_handled:
                    _finish_seen_reply()
                    continue

            # --- Decision & Memory triggers: detect explicit project decisions
            # and "remember X" / "from now on X" before model routing so updates
            # land before the model assembles its system prompt for this turn.
            # The message is still forwarded to the model unchanged.
            if tools_allowed and isinstance(last_text, str):
                _last_msg_role = messages[-1].get("role") if messages and isinstance(messages[-1], dict) else None
                _decision_handled = False
                _remaining_for_memory = last_text.strip()
                if _last_msg_role == "user" and not data.get("follow_up_of"):
                    try:
                        _decision_source = str(data.get("model") or "").strip().lower() or None
                        _decision_handled, _remaining_for_memory = await _handle_decision_trigger(
                            last_text.strip(),
                            _asked_in,
                            source_provider=_decision_source,
                        )
                    except Exception:
                        _decision_handled = False
                        _remaining_for_memory = last_text.strip()
                if _remaining_for_memory.strip():
                    if _decision_handled:
                        await _handle_memory_trigger(
                            _remaining_for_memory,
                            _asked_in,
                            allow_forget=False,
                        )
                    else:
                        await _handle_memory_trigger(_remaining_for_memory, _asked_in)

            # Extract tab_id early so streaming keepalives and backend_active
            # events are tagged with the correct tab.
            tab_id = data.get("tab_id", "")

            if not tools_allowed:
                # Remote devices without "control" permission are strictly text-only.
                use_tools = False
                plan_mode = False
            else:
                use_tools = data.get("tools", False)
                # SAA/diagnose/fix commands require spawn_agent, which only exists
                # in agent_anthropic (the use_tools=True path). Auto-upgrade so the
                # model can actually call spawn_agent instead of just talking about it.
                if not use_tools and isinstance(last_text, str):
                    _ltext = last_text.strip().lower()
                    if any(_ltext.startswith(v + " ") or _ltext == v for v in ("saa", "diagnose", "fix")):
                        use_tools = True
                plan_mode = bool(data.get("plan_mode", False))
            mentioned_models = parse_mentions(last_text)
            had_explicit_mention = bool(mentioned_models)

            # Side-by-side broadcast flag. Baseline-permanent so the
            # frontend can opt a turn into broadcast without requiring
            # a coordinated uvicorn reload. When the UI's All pill is
            # active it sends ``side_by_side: true``; when the flag is
            # false (the default for every existing caller) this is a
            # no-op and the rest of the routing behaves as before.
            side_by_side_flag = bool(data.get("side_by_side", False))
            if side_by_side_flag:
                mentioned_models = list(ALL_MODELS)

            # If the user explicitly tagged one model and asked it to
            # chat with another model by bare name ("@gemini chat with
            # claude ..."), infer the second model so the orchestration
            # loop still fires. Without this the router falls back to
            # the single model path and the user gets one bubble
            # instead of a real back and forth.
            #
            # If the bare name is missing too ("chat with @gemini about
            # X"), the implicit second speaker is the current host model
            # the user is chatting with in the UI (the dropdown
            # selection sent as fallback_model). Example: user is
            # "Talking to Claude" and types "chat with @gemini about
            # songs" -> mentioned_models becomes [gemini, claude] so
            # orchestration alternates both models for three rounds.
            if (
                isinstance(last_text, str)
                and len(mentioned_models) == 1
                and is_conversation(last_text)
            ):
                inferred = infer_second_model(last_text, mentioned_models)
                if inferred:
                    mentioned_models = [*mentioned_models, inferred]
                elif not conversation_target_is_user(last_text):
                    # No explicit second model name, and the phrasing is
                    # NOT "chat with me" / "talk to us". Pull in the
                    # host model the user is talking to (the dropdown
                    # selection) as the second speaker so phrases like
                    # "chat with @gemini about X" become a real back
                    # and forth instead of one silent Claude turn.
                    host_key = MODEL_ALIASES.get(fallback_model.lower())
                    if host_key and host_key not in mentioned_models:
                        mentioned_models = [*mentioned_models, host_key]

            # Collective addressing ("you guys", "both of you", "everyone") means
            # the user wants every AI to respond, unless the UI explicitly locked
            # a single model (side_by_side: False), in which case ordinary phrases
            # like "once you all agree" must not hijack the selected assistant.
            explicit_single_model = data.get("side_by_side") is False
            collective = (not explicit_single_model) and is_collective_address(last_text)
            if collective:
                mentioned_models = list(ALL_MODELS)

            # If no @mentions, use the dropdown selection
            if not mentioned_models:
                model_key = MODEL_ALIASES.get(fallback_model.lower(), "claude")
                mentioned_models = [model_key]

            # Re-run inference after the fallback. Bare-name phrasings
            # like "chat with claude" parse to zero @mentions, so the
            # earlier inference block sees len(mentioned_models)==0 and
            # skips. Now that the fallback has filled in the host model
            # (e.g. ["gemini"] when the user is on the Gemini panel),
            # infer the second speaker from the bare name in the text
            # so peer-chat triggers correctly.
            if (
                isinstance(last_text, str)
                and len(mentioned_models) == 1
                and is_conversation(last_text)
                and not conversation_target_is_user(last_text)
            ):
                inferred = infer_second_model(last_text, mentioned_models)
                if inferred and inferred not in mentioned_models:
                    mentioned_models = [*mentioned_models, inferred]

            # Clear the 30s dead-backend timer BEFORE any blocking context work
            # (build_baseline_context / image transforms) while only emitting
            # Claude's backend_active when Claude is actually the routed provider,
            # so Codex and Gemini turns never flash Claude's label.
            _early_multi_ai = (
                len(mentioned_models) >= 2
                and is_conversation(last_text)
                and not side_by_side_flag
            )
            _early_broadcast = (collective or side_by_side_flag) and not _early_multi_ai
            _early_provider = mentioned_models[0] if mentioned_models else "claude"
            _early_reply_id = str(data.get("assistant_message_id") or "")
            try:
                if _early_multi_ai or _early_broadcast:
                    await _send_backend_active(websocket, "multi_model", tab_id=tab_id, reply_id=_early_reply_id)
                elif _early_provider == "claude":
                    _early_backend = await _resolve_chat_backend()
                    await _send_backend_active(websocket, _early_backend, tab_id=tab_id, reply_id=_early_reply_id)
                elif _early_provider == "codex":
                    await _send_backend_active(websocket, "codex", tab_id=tab_id, reply_id=_early_reply_id)
                else:
                    hb_frame: dict = {"type": "heartbeat"}
                    if tab_id:
                        hb_frame["tab_id"] = tab_id
                    if _early_reply_id:
                        hb_frame["reply_id"] = _early_reply_id
                    await websocket.send_json(hb_frame)
            except Exception:
                pass

            claude_tier = data.get("claude_tier", "")
            raw_model_id = data.get("model_id")
            # The picker's model_id belongs to the provider the composer is
            # talking to (the payload ``model``). Every other provider that
            # answers this turn (an @mention, a broadcast, or an AI-to-AI
            # chat) uses its own saved model instead, so a Claude model id is
            # never sent to Gemini or Codex.
            payload_provider = MODEL_ALIASES.get(fallback_model.lower(), fallback_model.lower())

            def _model_id_for(provider: str) -> Optional[str]:
                own_raw = raw_model_id if provider == payload_provider else None
                return _resolve_ws_model_id(own_raw, provider)

            provider_model_ids: dict[str, str] = {}
            for _p in dict.fromkeys([*ALL_MODELS, *mentioned_models]):
                _mid = _model_id_for(_p)
                if _mid is not None:
                    provider_model_ids[_p] = _mid
            claude_pathway = _resolve_ws_claude_pathway(data.get("claude_pathway"))
            gemini_pathway = _resolve_ws_gemini_pathway(data.get("gemini_pathway"))
            # Programs that keep their own session compare against the chat as
            # the person sees it, before background information is added.
            chat_revision.current_chat.set(list(messages))
            chat_place.current_tab.set(tab_id if isinstance(tab_id, str) else "")
            messages = await add_chat_context(messages, last_text, tab_id=tab_id, use_tools=use_tools)

            # --- Pattern watcher v2: inject learned-patterns context (→1835 NC-1) ---
            # Appended as a system-message segment before the user message.
            # Skips silently if recall is unavailable or times out.
            try:
                from services.pattern_watcher import read_context_for_turn as _pw_read
                _learned = _pw_read(last_text if isinstance(last_text, str) else "")
                if _learned:
                    messages = [{"role": "user", "content": _learned}] + messages
            except Exception:
                pass

            # Clean up tool-heavy history to prevent context pollution.
            # When a prior turn used tools (Bash, Read, etc.), the message
            # list contains dozens of tool_use/tool_result blocks that bloat
            # context and confuse the model on new requests. Strip them down
            # to just the final assistant text from each turn.
            cleaned: list[dict] = []
            for m in messages:
                content = m.get("content", "")
                role = m.get("role", "")
                # Keep user messages as-is
                if role == "user":
                    cleaned.append(m)
                    continue
                # For assistant messages, extract only the text content
                if role == "assistant":
                    if isinstance(content, str) and content.strip():
                        cleaned.append(m)
                    elif isinstance(content, list):
                        # Extract text blocks, skip tool_use blocks
                        text_parts = [
                            b.get("text", "") for b in content
                            if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip()
                        ]
                        if text_parts:
                            # Preserve the model field so downstream providers
                            # can label assistant messages by source model.
                            rebuilt: dict = {"role": "assistant", "content": " ".join(text_parts)}
                            source_model = m.get("model")
                            if source_model:
                                rebuilt["model"] = source_model
                            cleaned.append(rebuilt)
                    continue
                # Keep system/other messages
                cleaned.append(m)
            # Bound context by both message count and total text size.
            messages, omitted_count, trim_reason = _trim_chat_history(
                cleaned,
                max_messages=MAX_HISTORY_MESSAGES,
                max_chars=MAX_HISTORY_CHARS,
            )
            if omitted_count > 0:
                _context_log.info("chat.history_shortened omitted=%d reason=%s", omitted_count, trim_reason)
                messages = [_shorten_older_messages(cleaned[:omitted_count]), *messages]

            # Convert [gif:URL] markers to image content blocks for vision.
            # transform_image_messages calls urllib.request.urlopen and PIL
            # decode per GIF, both blocking. Run on a worker thread so the
            # uvicorn event loop keeps serving other HTTP requests while
            # a GIF is being fetched.
            messages = await asyncio.to_thread(transform_image_messages, messages)

            # Thread context isolation. When the client sends replyToId (or
            # thread_id), we restrict the conversation context to only the
            # messages in that thread. This prevents replies in thread A from
            # seeing thread B's content, giving each thread its own isolated
            # back-and-forth that the AI only sees from that thread's root.
            effective_thread_id = payload_thread_id or reply_to_id
            if effective_thread_id:
                thread_msgs = build_thread_context(messages, effective_thread_id)
                # Always use the thread-scoped subset. If thread is empty
                # (e.g. first reply before history is sent), fall through to
                # full context so the user gets a response rather than nothing.
                if thread_msgs:
                    messages = thread_msgs

            # The last message content might now be a list (image blocks), so
            # extract text for mention parsing from the original last_text.

            # Two mentions with conversational intent trigger the real
            # multi AI orchestration loop. Each model reads the full
            # transcript so far and replies in turn, one bubble per
            # turn, with live "thinking" / "speaking" status events
            # streaming to the chat panel. Without the intent keywords
            # we fall back to the legacy single-model path so a message
            # like "@claude what does @gemini mean?" still goes to one
            # model only.
            trigger_multi_ai = (
                len(mentioned_models) >= 2
                and is_conversation(last_text)
                and not side_by_side_flag
            )
            # Collective addressing without debate intent means broadcast:
            # every AI responds to the same message independently. The
            # side-by-side flag always forces broadcast so the All pill
            # does not fall through to the debate path.
            trigger_broadcast = (
                (collective or side_by_side_flag)
                and not trigger_multi_ai
            )

            # Wrap the real WebSocket so we can observe whether a terminal
            # frame (done or error) was emitted during this turn. The
            # finally block below uses that flag to send a fallback error
            # frame when a provider bailed without a terminal frame, which
            # is what surfaced as "Connection dropped before the response
            # finished" in the UI on backend reload / subprocess crash.
            # Also inject tab_id into all streaming frames so the frontend
            # can route them to the correct tab.
            tracked_ws = _TerminalTrackingWS(websocket, tab_id=tab_id, reply_id=client_assistant_msg_id)
            turn_state: dict = {
                "model": mentioned_models[0] if mentioned_models else fallback_model,
                "model_id": "",
                "model_label": "",
                "reply_text": "",
                "turn_id": None,
                "persisted": False,
            }
            def _persist_bubbles(*, cancelled: bool, target_tab_id: str) -> None:
                """Save each assistant's part of a group reply as its own message."""
                question = raw_last_message
                for place, bubble in enumerate(tracked_ws.bubbles, 1):
                    if not bubble["text"].strip():
                        continue
                    part: dict = {"role": "assistant", "content": bubble["text"], "model": bubble["model"]}
                    if bubble["id"]:
                        part["id"] = part["message_id"] = bubble["id"]
                    if cancelled:
                        part["cancelled"] = True
                    if question is None:
                        # Saved in the same instant as the one before, but shown after it.
                        later = datetime.now(timezone.utc) + timedelta(milliseconds=place)
                        part["timestamp"] = later.isoformat(timespec="milliseconds").replace("+00:00", "Z")
                    try:
                        chat_history_store.append_server_turn(
                            target_tab_id,
                            question,
                            part,
                            title=data.get("tab_title") if isinstance(data.get("tab_title"), str) else None,
                        )
                        question = None
                        turn_state["persisted"] = True
                    except Exception:
                        _context_log.warning("Failed to save a group reply for tab %s", target_tab_id, exc_info=True)

            def _persist_server_turn(*, cancelled: bool = False) -> None:
                if turn_state["persisted"]:
                    return
                if tracked_ws.turn is not None and tracked_ws.turn.skip_persist:
                    return
                save_tab_id = (tracked_ws.turn.save_tab_id if tracked_ws.turn else "") or tab_id
                if not isinstance(save_tab_id, str) or not save_tab_id.strip():
                    return
                if tracked_ws.bubbles:
                    _persist_bubbles(cancelled=cancelled, target_tab_id=save_tab_id)
                    return
                raw_reply = turn_state["reply_text"]
                if not (isinstance(raw_reply, str) and raw_reply.strip()):
                    raw_reply = tracked_ws.collected_text
                if not (isinstance(raw_reply, str) and raw_reply.strip()):
                    return
                assistant_msg: dict = {
                    "role": "assistant",
                    "content": raw_reply,
                }
                if client_assistant_msg_id:
                    assistant_msg["id"] = client_assistant_msg_id
                    assistant_msg["message_id"] = client_assistant_msg_id
                if turn_state.get("turn_id"):
                    assistant_msg["turn_id"] = turn_state["turn_id"]
                if turn_state.get("model_id"):
                    assistant_msg["model_id"] = turn_state["model_id"]
                if turn_state.get("model_label"):
                    assistant_msg["model_label"] = turn_state["model_label"]
                if tracked_ws.execution_providers:
                    assistant_msg["execution_providers"] = list(tracked_ws.execution_providers)
                if cancelled:
                    assistant_msg["cancelled"] = True
                try:
                    chat_history_store.append_server_turn(
                        save_tab_id,
                        raw_last_message,
                        assistant_msg,
                        model=turn_state.get("model") or None,
                        title=data.get("tab_title") if isinstance(data.get("tab_title"), str) else None,
                    )
                    turn_state["persisted"] = True
                except Exception:
                    _context_log.warning("Failed to persist server chat turn for tab %s", save_tab_id, exc_info=True)

            async def _execute_turn() -> None:
                if trigger_multi_ai:
                    clean_text = strip_mentions(last_text)
                    _pending_id = str(uuid.uuid4())
                    _peer_evt = asyncio.Event()
                    _now = time.time()
                    # Prune entries older than 300 s to cap dict size.
                    for _k in list(_pending_peer_chats):
                        if _now - _pending_peer_chats[_k].get("created_at", 0) > 300:
                            del _pending_peer_chats[_k]
                    _pending_peer_chats[_pending_id] = {
                        "user_message": clean_text or last_text,
                        "models": mentioned_models[:2],
                        "event": _peer_evt,
                        "turns": None,
                        "created_at": _now,
                    }
                    await tracked_ws.send_json({
                        "type": "peer_chat_turns_required",
                        "pending_id": _pending_id,
                        "participants": mentioned_models[:2],
                        "prompt": last_text,
                    })
                    _timed_out = False
                    try:
                        await asyncio.wait_for(_peer_evt.wait(), timeout=_PEER_CHAT_TURN_TIMEOUT)
                    except asyncio.TimeoutError:
                        _timed_out = True
                    _state = _pending_peer_chats.pop(_pending_id, {})
                    if _timed_out:
                        await tracked_ws.send_json({"type": "done"})
                    else:
                        _turns = max(1, min(3, _state.get("turns") or 2))
                        _multi_kwargs = {
                            "websocket": tracked_ws,
                            "models": _state.get("models", mentioned_models[:2]),
                            "user_message": _state.get("user_message", clean_text or last_text),
                            "rounds": _turns,
                        }
                        if _accepts_kwarg(stream_multi_ai_conversation, "gemini_pathway"):
                            _multi_kwargs["gemini_pathway"] = gemini_pathway
                        if _accepts_kwarg(stream_multi_ai_conversation, "claude_pathway"):
                            _multi_kwargs["claude_pathway"] = claude_pathway
                        if provider_model_ids and _accepts_kwarg(stream_multi_ai_conversation, "model_ids"):
                            _multi_kwargs["model_ids"] = provider_model_ids
                        await stream_multi_ai_conversation(**_multi_kwargs)
                elif trigger_broadcast:
                    # Broadcast (All pill or "everyone"/"you guys") is a
                    # plain text fan-out. Every model streams a direct
                    # reply to the user. No tool loops, no grep/read/bash,
                    # no agent tools. Forcing use_tools=False here means
                    # the Claude leg goes through stream_anthropic
                    # (text-only) instead of agent_anthropic (tool loop),
                    # which matches what Gemini does and keeps both
                    # bubbles symmetric for casual questions.
                    answering = list(mentioned_models)
                    if "codex" in answering and not had_explicit_mention:
                        # Codex joins group replies only once it is connected.
                        from services import codex_provider
                        if (await codex_provider.status())["state"] != "ready":
                            answering.remove("codex")
                    _broadcast_kwargs = {
                        "websocket": tracked_ws,
                        "models": answering,
                        "messages": messages,
                        "use_tools": False,
                    }
                    if _accepts_kwarg(stream_group_broadcast, "gemini_pathway"):
                        _broadcast_kwargs["gemini_pathway"] = gemini_pathway
                    if _accepts_kwarg(stream_group_broadcast, "claude_pathway"):
                        _broadcast_kwargs["claude_pathway"] = claude_pathway
                    if provider_model_ids and _accepts_kwarg(stream_group_broadcast, "model_ids"):
                        _broadcast_kwargs["model_ids"] = provider_model_ids
                    await stream_group_broadcast(**_broadcast_kwargs)
                else:
                    # Single model call (even if @mentioned)
                    model = mentioned_models[0]
                    # Apply org provider policy only in team mode and when the
                    # user did not explicitly @mention a specific model.
                    if not had_explicit_mention:
                        try:
                            from services import enterprise_store as _es
                            from routers.gemini import is_gemini_available
                            org = _es.get_org()
                            if org:
                                from routers.org_settings import _load_settings, _default_settings
                                org_settings = {**_default_settings(), **_load_settings(org["id"])}
                                org_policy = org_settings.get("provider_policy", "auto")
                                gemini_ok = await is_gemini_available()
                                available = ["claude"] + (["gemini"] if gemini_ok else [])
                                model = route_provider(
                                    message=last_text if isinstance(last_text, str) else "",
                                    org_policy=org_policy,
                                    available_providers=available,
                                    # The thread selector's model (resolved from the
                                    # payload's ``model`` field) is the source of
                                    # truth; cost heuristics must not override it (→2552).
                                    user_selected=model,
                                )
                        except Exception:
                            pass
                    # Always label which model is responding so single-model chats
                    # show the provider name, not "Assistant".
                    label = model.capitalize()
                    try:
                        from config import get_active_repo_path
                        from services.turn_audit_store import turn_audit_store as _turn_audit_store
                        _REPO_ROOT = get_active_repo_path()
                        _turn_id = _turn_audit_store.begin_turn(tab_id=tab_id, repo_root=_REPO_ROOT)
                    except Exception:
                        _turn_id = None
                    resolved_model_id = _model_id_for(model)
                    resolved_display_label = _resolve_model_display_label(model, resolved_model_id)
                    turn_state["model"] = model
                    turn_state["model_id"] = resolved_model_id or ""
                    turn_state["model_label"] = resolved_display_label or ""
                    turn_state["turn_id"] = _turn_id
                    _call_kwargs = {
                        "label": label,
                        "use_tools": use_tools,
                        "tab_id": tab_id,
                        "claude_tier": claude_tier,
                        "plan_mode": plan_mode,
                    }
                    if _accepts_kwarg(call_model, "gemini_pathway"):
                        _call_kwargs["gemini_pathway"] = gemini_pathway
                    if _accepts_kwarg(call_model, "claude_pathway"):
                        _call_kwargs["claude_pathway"] = claude_pathway
                    if resolved_model_id is not None and _accepts_kwarg(call_model, "model_id"):
                        _call_kwargs["model_id"] = resolved_model_id
                    _reply_text = await call_model(model, messages, tracked_ws, **_call_kwargs)
                    turn_state["model"] = model
                    turn_state["reply_text"] = _reply_text or ""
                    turn_state["turn_id"] = _turn_id
                    _persist_server_turn(cancelled=False)
                    if _turn_id:
                        try:
                            from config import get_active_repo_path
                            from services.turn_audit_store import turn_audit_store as _turn_audit_store
                            _REPO_ROOT = get_active_repo_path()
                            _turn_audit_store.end_turn(_turn_id, repo_root=_REPO_ROOT)
                            _fc = _turn_audit_store.get_file_changes(_turn_id)
                            if _fc:
                                await tracked_ws.send_json({
                                    "type": "file_changes",
                                    "turn_id": _turn_id,
                                    "files": [
                                        {
                                            "path": f["path"],
                                            "diff": f["diff"],
                                            "is_binary": f["is_binary"],
                                            "size_bytes": f["size_bytes"],
                                            "mime_type": f["mime_type"],
                                        }
                                        for f in _fc
                                    ],
                                })
                        except Exception:
                            pass
                    if settings_store.get("chat_receipts_gate_enabled", True):
                        try:
                            from services.receipts_gate import check_receipts as _check_receipts
                            _rw = _check_receipts(_reply_text or "")
                            if _rw:
                                await tracked_ws.send_json({
                                    "type": "receipts-warning",
                                    "trigger_word": _rw.trigger_word,
                                    "message": _rw.message,
                                })
                        except Exception:
                            pass
                    # --- Pattern watcher: end-of-turn observation write (→1539 AC1/AC2) ---
                    try:
                        from services.pattern_watcher import observe_turn as _pw_observe
                        _fire_and_forget(
                            asyncio.to_thread(
                                _pw_observe,
                                last_text if isinstance(last_text, str) else "",
                                _reply_text or "",
                            )
                        )
                    except Exception:
                        pass

            turn_was_cancelled = False
            try:
                turn_was_cancelled = await _run_cancellable_turn(
                    _execute_turn(),
                    tracked_ws,
                    tab_id,
                    message_id=client_assistant_msg_id,
                    can_rejoin=not trigger_multi_ai,
                )
            except WebSocketDisconnect:
                raise
            except BaseException as exc:
                # Catch-all including CancelledError (a BaseException in
                # Python 3.8+). Make sure the frontend always receives a
                # terminal frame so it clears its "Thinking" state instead
                # of hanging. Re-raise non-Exception BaseExceptions (like
                # CancelledError) after trying to notify the client.
                try:
                    await tracked_ws.send_json({"type": "error", "data": str(exc)})
                except Exception:
                    pass
                if not isinstance(exc, Exception):
                    raise
            finally:
                # Persist any completed or non-empty partial assistant reply
                # server-side (covers disconnect mid-turn, cancel after partial
                # tokens, and multi-model streams).
                _persist_server_turn(cancelled=turn_was_cancelled)
                _finish_seen_reply()
                # Guarantee terminal frame. If the provider reached a
                # silent exit path (subprocess torn down, cleanup
                # happened before ``done`` or ``error`` reached the
                # wire), emit a fallback ``done`` frame so the frontend
                # clears its "Thinking" state and the WebSocket close
                # handshake can complete cleanly instead of the client
                # seeing "no close frame received or sent".
                if not tracked_ws.terminal_sent:
                    try:
                        await tracked_ws.send_json(tracked_ws._ending or {"type": "done"})
                    except Exception:
                        pass

    except WebSocketDisconnect:
        pass
    finally:
        _finish_seen_reply()
        if pending_recv is not None and not pending_recv.done():
            pending_recv.cancel()
            try:
                await pending_recv
            except BaseException:
                pass
        _unregister_active_ws(websocket)
        _not_started[:] = [entry for entry in _not_started if entry[1] is not queued_messages]
        # Close the WebSocket so the WS close-frame handshake completes
        # cleanly. Without this, if the handler exits due to an unhandled
        # BaseException (e.g. CancelledError from a server reload mid-
        # stream), the TCP connection is dropped without a WS CLOSE frame
        # and the client raises "no close frame received or sent". Guard
        # on client_state so we do not call close() on a socket that the
        # client has already torn down, which would block until the
        # starlette TestClient's internal channel times out.
        try:
            if getattr(websocket, "client_state", None) != WebSocketState.DISCONNECTED:
                await websocket.close()
        except BaseException:
            # BaseException covers CancelledError (not caught by
            # Exception in Python 3.8+) as well as standard errors.
            pass


# ---------------------------------------------------------------------------
# Intel digest synthesis (FR-005 — →1441 Theme C v2)
# ---------------------------------------------------------------------------


def _rule_based_digest(captures: list[dict]) -> str:
    """Rule-based fallback when no LLM key is available."""
    if not captures:
        return "## Intel Digest\n\nNo competitor signals captured in this window."
    lines = ["## Intel Digest\n"]
    by_competitor: dict[str, list[dict]] = {}
    for c in captures:
        name = c.get("competitor", "Unknown")
        by_competitor.setdefault(name, []).append(c)
    for name, signals in sorted(by_competitor.items()):
        lines.append(f"### {name}\n")
        for s in signals:
            snippet = s.get("text") or s.get("url") or "(no detail)"
            lines.append(f"- {snippet}")
        lines.append("")
    return "\n".join(lines)


async def synthesize_intel_digest(captures: list[dict]) -> str:
    """Synthesize a list of intel captures into a markdown digest.

    # TODO: replace with intel-synthesize skill
    This inline LLM call will be replaced when the intel-synthesize marketplace
    skill ships. The TODO marker is intentional per FR-005 so the upgrade path
    is obvious. Until then: use claude-haiku-4-5 on whichever Claude account
    the person chose; otherwise fall back to a rule-based summary.
    """
    if not captures:
        return _rule_based_digest(captures)

    try:
        from services.ai_backend import get_ai_client

        client = await get_ai_client()
        if client is None:
            return _rule_based_digest(captures)
        bullets = "\n".join(
            f"- [{c.get('competitor', 'Unknown')}] {c.get('text') or c.get('url') or '(no detail)'}"
            for c in captures
        )
        message = await client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1024,
            messages=[
                {
                    "role": "user",
                    "content": (
                        "Synthesize these competitor signals into a concise markdown digest. "
                        "Group by competitor. Lead with a one-line summary per competitor, "
                        "then bullet the key signals.\n\n"
                        f"{bullets}"
                    ),
                }
            ],
        )
        return message.content[0].text
    except Exception:
        return _rule_based_digest(captures)
