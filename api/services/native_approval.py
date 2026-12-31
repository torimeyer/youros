"""Per-request owner verification and one optional, single-use local exception."""
import asyncio
import hashlib
from sys import platform
import logging
import math
import threading
from time import monotonic, time

from fastapi import HTTPException

from services.remote_access import is_remote_request

logger = logging.getLogger(__name__)
ACTIONS = {
    "review.confirm": "Confirm a review requirement",
    "review.override": "Merge anyway",
    "trust.sign": "Sign HUMANFILE",
    "proxy.create": "Create a secret proxy rule",
    "proxy.edit": "Edit a secret proxy rule",
    "proxy.delete": "Delete a secret proxy rule",
    "review.policy": "Change independent review settings",
    "settings.tools": "Change tool servers",
    "settings.credentials": "Change credentials in settings",
    "secret.save": "Save or replace a secret",
    "secret.delete": "Delete a secret",
    "webhook.create": "Create a webhook",
    "webhook.edit": "Edit a webhook",
    "webhook.delete": "Delete a webhook",
    "review.disable": "Turn off independent review",
    "storage.fresh": "Start fresh without a damaged file",
}
_prompt = threading.Lock()
_lock = threading.RLock()
_exception: tuple[str, float, float] | None = None
_generation = 0


def _active_console() -> bool:
    try:
        from Quartz import CGSessionCopyCurrentDictionary
        session = CGSessionCopyCurrentDictionary()
        return bool(session and session.get("kCGSSessionOnConsoleKey")
                    and session.get("kCGSessionLoginDoneKey")
                    and not session.get("CGSSessionScreenIsLocked"))
    except Exception:
        return False


def _authenticate(reason: str) -> bool:
    from LocalAuthentication import LAContext, LAPolicyDeviceOwnerAuthentication

    ctx = LAContext.alloc().init()
    done = threading.Event()
    accepted = False

    def reply(success, error):
        nonlocal accepted
        accepted = bool(success) and error is None
        done.set()

    try:
        ctx.setTouchIDAuthenticationAllowableReuseDuration_(0)
        ctx.evaluatePolicy_localizedReason_reply_(LAPolicyDeviceOwnerAuthentication, reason, reply)
        return done.wait(20) and accepted
    finally:
        ctx.invalidate()


def _local():
    if is_remote_request():
        raise HTTPException(403, "This action requires the local Mac.")


def _verify(reason: str):
    if platform != "darwin":
        raise HTTPException(503, "This action requires macOS owner verification. It is unavailable on this platform.")
    if not _prompt.acquire(blocking=False):
        raise HTTPException(409, "Another Mac approval is pending.")
    try:
        if not _active_console():
            raise HTTPException(403, "Unlock the Mac to approve this action. Mac authentication is required.")
        try:
            accepted = _authenticate(reason)
        except Exception as exc:
            raise HTTPException(503, "Mac authentication is unavailable.") from exc
        if not accepted or not _active_console():
            raise HTTPException(403, "Mac approval was denied or timed out.")
    finally:
        _prompt.release()


def status() -> dict:
    global _exception
    _local()
    with _lock:
        if _exception:
            action, wall, steady = _exception
            left = min(wall - time(), steady - monotonic())
            if left > 0 and _active_console():
                return {"action": action, "seconds": math.ceil(left)}
            logger.info("Approval exception expired for %s", action)
            _exception = None
        return {"action": None, "seconds": 0}


def revoke() -> dict:
    global _exception, _generation
    _local()
    with _lock:
        _generation += 1
        if _exception:
            logger.info("Approval exception revoked for %s", _exception[0])
        _exception = None
        return status()


async def grant(action: str) -> dict:
    global _exception
    _local()
    if action not in ACTIONS:
        raise HTTPException(422, "Select one supported action.")
    with _lock:
        generation = _generation
    await asyncio.to_thread(
        _verify, f"Allow ANY local app or agent to do this once within five minutes without asking again: {ACTIONS[action]}"
    )
    with _lock:
        if generation != _generation:
            raise HTTPException(409, "The exception was revoked during approval.")
        _exception = (action, time() + 300, monotonic() + 300)
        logger.info("Approval exception granted for %s", action)
        return status()


async def authorize(action: str, target: str) -> str:
    global _exception
    _local()
    reason = f"{ACTIONS[action]}: {target}"
    if not reason.isprintable():
        raise HTTPException(400, "The approval details contain hidden characters.")
    if len(reason) > 350:
        digest = hashlib.sha256(reason.encode()).hexdigest()
        reason = f"{reason[:205]}...{reason[-60:]} (SHA256 {digest})"
    with _lock:
        if status()["action"] == action:
            _exception = None
            logger.info("Approval exception consumed for %s", action)
            return "One-time exception"
    await asyncio.to_thread(_verify, reason)
    logger.info("Mac owner approved %s", action)
    return "Mac owner"
