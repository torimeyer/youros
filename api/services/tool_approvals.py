"""Server-issued, one-time approvals for risky chat tools.

The model can only ask for an approval (``request_approval``). Granting it
happens through ``approve`` or ``approve_and_continue``, which are reachable
only from the approval HTTP endpoint that the app calls when the user clicks
Approve. ``consume`` checks that the approval was granted, that the tool and
arguments match exactly what the user saw, and burns the id so it can never
be used twice.

Lifecycle and scope notes:
- Approvals live in process memory and expire cleanly on backend restart; a
  fresh approval request is required after a restart.
- This store covers yourOS tool approvals (``run_command``, ``send_email``,
  ``write_file``, ``edit_file``, ``git_commit``, ``delete_emails``, etc.)
  and is separate from provider-native CLI prompts.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import inspect
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

APPROVAL_TTL_SECONDS = 15 * 60
_TOMBSTONE_TTL_SECONDS = 15 * 60
# A finished action whose chat has not carried on yet is kept longer, so
# opening that chat a while later still picks it up.
_FOLLOW_UP_TTL_SECONDS = 2 * 60 * 60
# How long a device has to actually send the follow-up it took. After that
# another device, or the same one after reconnecting, may take it.
_FOLLOW_UP_LEASE_SECONDS = 60
_MAX_PENDING = 200
_MAX_DECIDED = 200
_SUMMARY_PREVIEW_LIMIT = 120
_RESULT_PREVIEW_LIMIT = 2000

_lock = threading.Lock()
_pending: dict[str, dict[str, Any]] = {}
_decided: dict[str, dict[str, Any]] = {}

_active_headless_approval_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_active_headless_approval_id", default=None
)



def runs_by_itself() -> bool:
    """True while an approved action runs on its own, not as part of a chat reply."""
    return _active_headless_approval_id.get() is not None


NotificationHook = Callable[[dict[str, Any]], Any]
_notify_hook: NotificationHook | None = None

_SENSITIVE_ARG_KEYS = frozenset({
    "password",
    "passwd",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "private_key",
    "credential",
    "credentials",
    "content",
    "body",
    "old_text",
    "new_text",
})

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization)\s*([:=])\s*([^\s'\"`]+|'[^']*'|\"[^\"]*\")"
    ),
)


def _redact_secrets(text: str) -> str:
    """Scrub likely secrets from human-readable summary snippets."""
    cleaned = text
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            cleaned = pattern.sub(lambda m: f"{m.group(1)}{m.group(2) if m.lastindex and m.lastindex >= 2 and m.group(2) in (':', '=') else ' '}[REDACTED]", cleaned)
        else:
            cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


def _truncate_line(text: str, limit: int = _SUMMARY_PREVIEW_LIMIT) -> str:
    collapsed = " ".join(str(text).split())
    cleaned = _redact_secrets(collapsed)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 3)].rstrip() + "..."


def _build_safe_summary(tool: str, args: dict[str, Any]) -> str:
    """Build a concise, human-readable summary without leaking sensitive args."""
    safe_args = args if isinstance(args, dict) else {}
    if tool == "run_command":
        cmd = safe_args.get("command")
        if isinstance(cmd, str) and cmd.strip():
            return f"Run command: {_truncate_line(cmd)}"
        return "Run shell command"
    if tool == "send_email":
        to_val = safe_args.get("to")
        subject = safe_args.get("subject")
        to_str = _truncate_line(to_val, 60) if isinstance(to_val, str) and to_val.strip() else "recipient"
        if isinstance(subject, str) and subject.strip():
            return f"Send email to {to_str}: {_truncate_line(subject, 70)}"
        return f"Send email to {to_str}"
    if tool == "delete_emails":
        ids = safe_args.get("ids")
        count = len(ids) if isinstance(ids, list) else 0
        permanent = bool(safe_args.get("permanent"))
        verb = "Permanently delete" if permanent else "Delete"
        if count:
            noun = "email" if count == 1 else "emails"
            return f"{verb} {count} {noun}"
        return f"{verb} emails"
    if tool == "write_file":
        path = safe_args.get("path")
        if isinstance(path, str) and path.strip():
            return f"Write file: {_truncate_line(path, 90)}"
        return "Write file"
    if tool == "edit_file":
        path = safe_args.get("path")
        if isinstance(path, str) and path.strip():
            return f"Edit file: {_truncate_line(path, 90)}"
        return "Edit file"
    if tool == "git_commit":
        msg = safe_args.get("message")
        if isinstance(msg, str) and msg.strip():
            return f"Git commit: {_truncate_line(msg, 90)}"
        return "Create git commit"

    # Generic fallback: pick the first non-sensitive scalar string preview.
    for key, val in safe_args.items():
        if str(key).lower() in _SENSITIVE_ARG_KEYS:
            continue
        if isinstance(val, str) and val.strip():
            return f"{tool}: {_truncate_line(val, 90)}"
    return f"Approve {tool}"


_CREDENTIAL_ARG_KEYS = frozenset({
    "password",
    "passwd",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "private_key",
    "credential",
    "credentials",
})


def _redact_value_recursive(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_secrets(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).lower() in _CREDENTIAL_ARG_KEYS:
                out[k] = "[REDACTED]"
            else:
                out[k] = _redact_value_recursive(v)
        return out
    if isinstance(value, list):
        return [_redact_value_recursive(item) for item in value]
    return value


def _build_full_action(tool: str, args: dict[str, Any]) -> str:
    """Build the complete, untruncated, secret-redacted action string for review."""
    safe_args = args if isinstance(args, dict) else {}
    if tool == "run_command":
        cmd = safe_args.get("command")
        if isinstance(cmd, str) and cmd.strip():
            return _redact_secrets(cmd.strip())
        return "Run shell command"
    if tool == "send_email":
        to_val = _redact_secrets(str(safe_args.get("to") or "").strip())
        subject = _redact_secrets(str(safe_args.get("subject") or "").strip())
        body = _redact_secrets(str(safe_args.get("body") or "").strip())
        lines = []
        if to_val:
            lines.append(f"To: {to_val}")
        if subject:
            lines.append(f"Subject: {subject}")
        if body:
            lines.append(f"\n{body}")
        return "\n".join(lines) if lines else "Send email"
    if tool == "delete_emails":
        ids = safe_args.get("ids")
        permanent = bool(safe_args.get("permanent"))
        verb = "Permanently delete" if permanent else "Delete"
        if isinstance(ids, list) and ids:
            id_list = ", ".join(_redact_secrets(str(i)) for i in ids)
            return f"{verb} emails: {id_list}"
        return f"{verb} emails"
    if tool == "write_file":
        path = _redact_secrets(str(safe_args.get("path") or "").strip())
        content = _redact_secrets(str(safe_args.get("content") or ""))
        header = f"Write file: {path}" if path else "Write file"
        return f"{header}\n\n{content}" if content else header
    if tool == "edit_file":
        path = _redact_secrets(str(safe_args.get("path") or "").strip())
        old_text = _redact_secrets(str(safe_args.get("old_text") or ""))
        new_text = _redact_secrets(str(safe_args.get("new_text") or ""))
        header = f"Edit file: {path}" if path else "Edit file"
        return f"{header}\n\n--- Old ---\n{old_text}\n\n+++ New +++\n{new_text}"
    if tool == "git_commit":
        msg = _redact_secrets(str(safe_args.get("message") or "").strip())
        return f"git commit -m {msg}" if msg else "Create git commit"

    redacted = _redact_value_recursive(safe_args)
    if redacted:
        return f"{tool}: {json.dumps(redacted, ensure_ascii=False, sort_keys=True, default=str)}"
    return f"Approve {tool}"


def _fingerprint(tool: str, args: dict[str, Any]) -> str:
    payload = json.dumps({"tool": tool, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _public_view(entry: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-serializable, secret-free status view of an approval record."""
    return {
        "approval_id": entry["approval_id"],
        "tool": entry["tool"],
        "status": entry["status"],
        "summary": entry["summary"],
        "full_action": entry.get("full_action") or entry["summary"],
        "purpose": entry.get("purpose") or "",
        "folder": folder_label(entry.get("folder") or ""),
        "succeeded": entry.get("succeeded"),
        "chat_id": entry.get("chat_id"),
        "run_id": entry.get("run_id"),
        "created": entry["created"],
        "expires_at": entry["expires_at"],
        "decided_at": entry.get("decided_at"),
        "has_continuation": entry.get("_on_approve") is not None,
        "execution_result": entry.get("execution_result"),
        "execution_error": entry.get("execution_error"),
    }


def _store_decided_unlocked(entry: dict[str, Any], now: float) -> None:
    """Move a finalized entry into the bounded tombstone map."""
    entry["_decided_stored_at"] = now
    entry["_on_approve"] = None
    _decided[entry["approval_id"]] = entry
    while len(_decided) > _MAX_DECIDED:
        oldest = min(_decided, key=lambda k: _decided[k].get("_decided_stored_at", _decided[k]["created"]))
        _decided.pop(oldest, None)


def _needs_follow_up(entry: dict[str, Any]) -> bool:
    """True when an action finished and its chat has not heard about it."""
    return (
        bool(entry.get("_ran_here"))
        and entry["status"] in ("completed", "failed")
        and not entry.get("_followed_up")
    )


def _prune(now: float) -> None:
    """Expire stale pending approvals and bound both maps. Caller holds _lock."""
    expired_keys = [
        k
        for k, v in _pending.items()
        if v.get("status") != "executing" and now - v["created"] > APPROVAL_TTL_SECONDS
    ]
    for k in expired_keys:
        entry = _pending.pop(k, None)
        if entry is not None:
            entry["status"] = "expired"
            entry["approved"] = False
            if entry.get("decided_at") is None:
                entry["decided_at"] = now
            _store_decided_unlocked(entry, now)

    while len(_pending) >= _MAX_PENDING:
        oldest = min(_pending, key=lambda k: _pending[k]["created"])
        entry = _pending.pop(oldest, None)
        if entry is not None:
            entry["status"] = "expired"
            entry["approved"] = False
            if entry.get("decided_at") is None:
                entry["decided_at"] = now
            _store_decided_unlocked(entry, now)

    stale_decided = [
        k
        for k, v in _decided.items()
        if now - v.get("_decided_stored_at", v["created"])
        > (_FOLLOW_UP_TTL_SECONDS if _needs_follow_up(v) else _TOMBSTONE_TTL_SECONDS)
    ]
    for k in stale_decided:
        _decided.pop(k, None)


def set_notification_hook(hook: NotificationHook | None) -> None:
    """Register (or clear) a custom notification hook for new approval requests."""
    global _notify_hook
    _notify_hook = hook


def _dispatch_approval_notification(public_record: dict[str, Any]) -> None:
    """Best-effort, non-blocking notification when a new approval is requested.

    Respects the user's ``Approval Needed`` notification switch before sending
    phone/push/desktop alerts. Mandatory in-app approval records remain stored
    in ``_pending`` regardless of alert preferences so approval cards in chat
    always stay visible.
    """
    hook = _notify_hook
    if hook is not None:
        try:
            hook(dict(public_record))
        except Exception as exc:
            logger.debug("Approval notification hook failed: %s", exc)
        return

    # Avoid real push network calls or touching ~/.youros/push_subscriptions.json during unit tests.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return

    try:
        from services.notifications import is_notification_type_enabled

        if not is_notification_type_enabled("approval_needed"):
            return
    except Exception as exc:
        logger.debug("Approval notification preference check failed: %s", exc)

    try:
        from services.push import push_service

        push_service.dispatch_to_all(
            title="Approval needed",
            body=public_record["summary"],
            url="/",
            tag=f"approval:{public_record['approval_id']}",
            urgent=True,
        )
    except Exception as exc:
        logger.debug("Approval push dispatch skipped: %s", exc)


def _format_execution_result(result: Any) -> Any:
    """Normalize a continuation result into a safe, bounded JSON-serializable value."""
    if result is None:
        return None
    if isinstance(result, str):
        if len(result) > _RESULT_PREVIEW_LIMIT:
            # The end matters most: it holds the error and the exit code.
            head = _RESULT_PREVIEW_LIMIT // 4
            tail = _RESULT_PREVIEW_LIMIT - head - 5
            return f"{result[:head]}\n...\n{result[-tail:]}"
        return result
    if isinstance(result, (bool, int, float)):
        return result
    try:
        serialized = json.dumps(result, default=str)
        if len(serialized) <= _RESULT_PREVIEW_LIMIT:
            return json.loads(serialized)
        return serialized[: _RESULT_PREVIEW_LIMIT - 3] + "..."
    except Exception:
        text = str(result)
        if len(text) > _RESULT_PREVIEW_LIMIT:
            return text[: _RESULT_PREVIEW_LIMIT - 3] + "..."
        return text


class Worked(str):
    """What an action returns when it really happened.

    Every other answer from an action in ``_SAYS_WHEN_IT_WORKED`` is a failure,
    so a new way to fail can never be reported to the person as done.
    """


_SAYS_WHEN_IT_WORKED = frozenset({"write_file", "edit_file", "git_commit", "send_email", "delete_emails", "delegate_to_model"})
_EXIT_CODE = re.compile(r"(?:^|\n)Exit code: (-?\d+)\s*$")


def _tool_failed(tool: str, result: Any) -> bool:
    """True when a tool came back with a failure instead of raising one."""
    if tool in _SAYS_WHEN_IT_WORKED:
        return not isinstance(result, Worked)
    if not isinstance(result, str):
        return False
    text = result.strip()
    if tool == "run_command":
        if code := _EXIT_CODE.search(text):
            return code[1] != "0"
        if re.search(r"Command timed out after \d+ seconds$", text):
            return True
    return text.startswith("Error")


def _plain_name(entry: dict[str, Any]) -> str:
    return entry.get("purpose") or entry["summary"]


def _append_chat_outcome(
    *,
    chat_id: str | None,
    approval_id: str,
    name: str,
    succeeded: bool,
    execution_error: str | None,
) -> None:
    """Fail-safe note in chat history so Mac, iPhone, and iPad all see the outcome."""
    if not chat_id:
        return
    try:
        from services import chat_history_store as chs

        if succeeded:
            content = f"Done: {name}"
        else:
            content = f"That didn't work: {name}"
        # What the command printed is shown to the person, but kept out of the
        # text, which later goes to the assistant as something it said.
        detail = {} if succeeded or not execution_error else {"detail": _truncate_line(execution_error, 300)}

        chs.append_server_turn(
            tab_id=chat_id,
            user_message=None,
            assistant_message={
                "id": f"approval-{approval_id}",
                "message_id": f"approval-{approval_id}",
                "role": "assistant",
                "content": content,
                **detail,
            },
        )
    except Exception as exc:
        logger.debug("Failed to record approval outcome in chat history: %s", exc)


def request_approval(
    tool: str,
    args: dict[str, Any],
    *,
    chat_id: str | None = None,
    run_id: str | None = None,
    summary: str | None = None,
    purpose: str = "",
    folder: str = "",
    on_approve: Callable[[], Awaitable[Any] | Any] | None = None,
) -> str:
    """Register a pending action and return its approval id (not yet approved)."""
    now = time.time()
    approval_id = secrets.token_urlsafe(18)
    safe_args = copy.deepcopy(args) if isinstance(args, dict) else {}
    resolved_summary = (
        _truncate_line(summary)
        if isinstance(summary, str) and summary.strip()
        else _build_safe_summary(tool, safe_args)
    )
    resolved_full_action = _build_full_action(tool, safe_args)
    entry: dict[str, Any] = {
        "approval_id": approval_id,
        "tool": tool,
        "fingerprint": _fingerprint(tool, safe_args),
        "status": "pending",
        "approved": False,
        "chat_id": chat_id,
        "run_id": run_id,
        "summary": resolved_summary,
        "full_action": resolved_full_action,
        "purpose": _truncate_line(purpose, 90) if isinstance(purpose, str) and purpose.strip() else "",
        "args": safe_args,
        "folder": folder,
        "created": now,
        "expires_at": now + APPROVAL_TTL_SECONDS,
        "decided_at": None,
        "execution_result": None,
        "execution_error": None,
        "_on_approve": on_approve,
        "_consumed": False,
    }
    with _lock:
        _prune(now)
        _pending[approval_id] = entry
        public_record = _public_view(entry)

    _dispatch_approval_notification(public_record)
    return approval_id


def folder_label(folder: str) -> str:
    """A project folder the way a person writes it, such as ~/claude/my-app."""
    home = os.path.expanduser("~")
    return "~" + folder[len(home):] if folder == home or folder.startswith(home + os.sep) else folder


def approved_folder(approval_id: str) -> str:
    """The project folder this action was shown with, or empty when it has none."""
    with _lock:
        entry = _pending.get(approval_id) or _decided.get(approval_id)
        return str((entry or {}).get("folder") or "")


def approve(approval_id: str) -> bool:
    """Atomically transition a pending action to approved.

    Returns False if unknown, expired, or already decided.
    """
    now = time.time()
    with _lock:
        _prune(now)
        entry = _pending.get(approval_id)
        if entry is None or entry.get("status") != "pending":
            return False
        entry["status"] = "approved"
        entry["approved"] = True
        entry["decided_at"] = now
        return True


def deny(approval_id: str) -> bool:
    """Atomically transition a pending action to denied and retain a short tombstone.

    Returns False if unknown, expired, or already decided.
    """
    now = time.time()
    with _lock:
        _prune(now)
        entry = _pending.get(approval_id)
        if entry is None or entry.get("status") != "pending":
            return False
        _pending.pop(approval_id, None)
        entry["status"] = "denied"
        entry["approved"] = False
        entry["decided_at"] = now
        _store_decided_unlocked(entry, now)
        return True


def consume(approval_id: str, tool: str, args: dict[str, Any]) -> bool:
    """Use an approval once. True only if approved, unexpired, and args match.

    Any attempt on an approved id burns it, so a mismatched call cannot be retried.
    """
    if not approval_id:
        return False
    now = time.time()
    with _lock:
        entry = _pending.get(approval_id)
        if entry is None:
            return False

        is_headless = (
            entry.get("status") == "executing"
            and _active_headless_approval_id.get() == approval_id
            and not entry.get("_consumed")
        )
        if not (entry.get("status") == "approved" or is_headless):
            return False

        if now - entry["created"] > APPROVAL_TTL_SECONDS:
            if not is_headless:
                _pending.pop(approval_id, None)
                entry["status"] = "expired"
                entry["approved"] = False
                entry["decided_at"] = now
                _store_decided_unlocked(entry, now)
            return False

        matched = entry["tool"] == tool and entry["fingerprint"] == _fingerprint(tool, args)
        if is_headless:
            entry["_consumed"] = True
            return matched

        _pending.pop(approval_id, None)
        entry["_consumed"] = True
        entry["status"] = "completed" if matched else "failed"
        if not matched:
            entry["execution_error"] = "Tool or arguments did not match the approved request."
        _store_decided_unlocked(entry, now)
        return matched


async def approve_and_continue(
    approval_id: str,
    *,
    headless: bool = False,
) -> dict[str, Any]:
    """Atomically approve and, when configured or requested, execute server-side once.

    - If an ``on_approve`` callback was registered, executes it once on the server.
    - If ``headless=True`` and no callback was registered, executes the stored tool
      and args through ``tool_executor.execute_tool`` once on the server.
    - Otherwise (classic desktop-driven flow), transitions cleanly to ``approved`` so
      the existing desktop retry flow continues to work unchanged.
    """
    now = time.time()
    with _lock:
        _prune(now)
        entry = _pending.get(approval_id)
        if entry is None:
            decided = _decided.get(approval_id)
            if decided is not None:
                return {
                    "ok": False,
                    "approval_id": approval_id,
                    "status": decided["status"],
                    "already_decided": True,
                    "execution_result": decided.get("execution_result"),
                    "execution_error": decided.get("execution_error"),
                }
            return {
                "ok": False,
                "approval_id": approval_id,
                "status": "not_found",
                "already_decided": False,
                "execution_result": None,
                "execution_error": "Approval request not found.",
            }

        if entry.get("status") != "pending":
            return {
                "ok": False,
                "approval_id": approval_id,
                "status": entry["status"],
                "already_decided": True,
                "execution_result": entry.get("execution_result"),
                "execution_error": entry.get("execution_error"),
            }

        on_approve = entry.get("_on_approve")
        should_execute = (on_approve is not None) or bool(headless)
        if not should_execute:
            entry["status"] = "approved"
            entry["approved"] = True
            entry["decided_at"] = now
            return {
                "ok": True,
                "approval_id": approval_id,
                "status": "approved",
                "execution_result": None,
            }

        # Atomically claim for single execution.
        entry["status"] = "executing"
        entry["approved"] = True
        entry["decided_at"] = now
        tool = entry["tool"]
        args = copy.deepcopy(entry["args"])
        chat_id = entry.get("chat_id")

    # Execute outside the lock so other approval operations never stall.
    try:
        if on_approve is not None:
            raw_result = on_approve()
            if inspect.isawaitable(raw_result):
                raw_result = await raw_result
        else:
            from services import tool_executor

            token = _active_headless_approval_id.set(approval_id)
            try:
                exec_args = dict(args)
                exec_args["approval_id"] = approval_id
                raw_result = await tool_executor.execute_tool(tool, exec_args)
            finally:
                _active_headless_approval_id.reset(token)

        error = _failure_line(raw_result) if _tool_failed(tool, raw_result) else None
        result = _format_execution_result(raw_result)
    except asyncio.CancelledError:
        why = "You stopped it." if entry.get("_stopped") else "yourOS closed before this finished."
        _finish(approval_id, entry, chat_id, None, why)
        raise
    except Exception as exc:
        result, error = None, str(exc) or exc.__class__.__name__
    return _finish(approval_id, entry, chat_id, result, error)


def _failure_line(result: str) -> str:
    """The most useful line of a failed command: its last error, or its last line."""
    lines = [line.strip() for line in result.splitlines() if line.strip()]
    said = [line for line in lines if not line.startswith(("Exit code:", "STDERR:"))]
    errors = [line for line in said if re.search(r"\b(error|failed|not found|denied)\b", line, re.IGNORECASE)]
    return _truncate_line((errors or said or lines or ["It stopped without saying why."])[-1], 300)


def _finish(
    approval_id: str,
    entry: dict[str, Any],
    chat_id: str | None,
    result: Any,
    error: str | None,
) -> dict[str, Any]:
    """Record how an approved action ended, once, and tell the chat."""
    status = "failed" if error else "completed"
    with _lock:
        current = _pending.pop(approval_id, entry)
        current["status"] = status
        current["succeeded"] = not error
        current["execution_result"] = result
        current["execution_error"] = error
        current["_ran_here"] = True
        _store_decided_unlocked(current, time.time())
    _append_chat_outcome(
        chat_id=chat_id,
        approval_id=approval_id,
        name=_plain_name(entry),
        succeeded=not error,
        execution_error=error,
    )
    outcome: dict[str, Any] = {
        "ok": True,
        "approval_id": approval_id,
        "status": status,
        "succeeded": not error,
        "execution_result": result,
    }
    if error:
        outcome["execution_error"] = error
    return outcome


_running: dict[str, asyncio.Task] = {}


async def approve_and_run(approval_id: str, *, wait: float = 5.0) -> dict[str, Any]:
    """Approve, run once on this computer, and answer soon either way.

    A phone can lose its connection during a long build, so the work belongs
    to the server. Quick actions finish within ``wait`` seconds and return
    their result; longer ones return ``executing`` and are followed with
    ``get_status``.
    """
    task = asyncio.create_task(approve_and_continue(approval_id, headless=True))
    # A second tap must not replace the task that is really running.
    if approval_id not in _running:
        _running[approval_id] = task

        def _forget(_t: asyncio.Task) -> None:
            if _running.get(approval_id) is task:
                del _running[approval_id]

        task.add_done_callback(_forget)
    done, _ = await asyncio.wait({task}, timeout=wait)
    if task.cancelled():
        return {"ok": True, **(get_status(approval_id) or {"approval_id": approval_id, "status": "failed"})}
    if done:
        return task.result()
    return {"ok": True, "approval_id": approval_id, "status": "executing", "execution_result": None}


async def stop(approval_id: str) -> bool:
    """Stop an approved action that is still running, with everything it started."""
    task = _running.get(approval_id)
    with _lock:
        entry = _pending.get(approval_id)
        if task is None or task.done() or entry is None or entry["status"] != "executing":
            return False
        entry["_stopped"] = True
    task.cancel()
    await asyncio.wait({task}, timeout=10)
    return True


def _can_be_claimed(entry: dict[str, Any], now: float) -> bool:
    return _needs_follow_up(entry) and now - entry.get("_claimed_at", 0) > _FOLLOW_UP_LEASE_SECONDS


def list_follow_ups(chat_id: str) -> list[str]:
    """Finished actions this chat has not carried on from, oldest first."""
    now = time.time()
    with _lock:
        _prune(now)
        found = [e for e in _decided.values() if e.get("chat_id") == chat_id and _can_be_claimed(e, now)]
    return [e["approval_id"] for e in sorted(found, key=lambda e: e["_decided_stored_at"])]


def claim_follow_up(approval_id: str, chat_id: str | None = None) -> dict[str, Any] | None:
    """Hand the finished result to one device, so the chat carries on once.

    ``chat_id`` is the chat that device has open. A result for another chat
    stays here until that chat is opened. ``confirm_follow_up`` settles it.
    """
    now = time.time()
    with _lock:
        entry = _decided.get(approval_id)
        if entry is None or not _can_be_claimed(entry, now):
            return None
        if chat_id and entry.get("chat_id") and entry["chat_id"] != chat_id:
            return None
        entry["_claimed_at"] = now
        return _public_view(entry)


_accepted_follow_ups: dict[str, None] = {}


def confirm_follow_up(approval_id: str) -> bool:
    """Accept the follow-up for one action. False when it was already accepted."""
    with _lock:
        entry = _decided.get(approval_id)
        if approval_id in _accepted_follow_ups:
            return False
        _accepted_follow_ups[approval_id] = None
        while len(_accepted_follow_ups) > _MAX_DECIDED:
            del _accepted_follow_ups[next(iter(_accepted_follow_ups))]
        if entry is not None:
            entry["_followed_up"] = True
        return True


def list_pending() -> list[dict[str, Any]]:
    """Return safe JSON-serializable summaries of all currently pending approvals."""
    now = time.time()
    with _lock:
        _prune(now)
        items = [
            _public_view(entry)
            for entry in _pending.values()
            if entry.get("status") == "pending"
        ]
    items.sort(key=lambda item: item["created"])
    return items


def get_status(approval_id: str) -> dict[str, Any] | None:
    """Return a safe JSON-serializable status record for an approval, or None."""
    now = time.time()
    with _lock:
        _prune(now)
        entry = _pending.get(approval_id) or _decided.get(approval_id)
        if entry is None:
            return None
        return _public_view(entry)


def _reset_for_tests() -> None:
    global _notify_hook
    with _lock:
        _pending.clear()
        _decided.clear()
        _accepted_follow_ups.clear()
    _notify_hook = None
