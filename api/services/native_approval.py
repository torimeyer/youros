"""Per-request owner verification and one optional, single-use local exception."""
import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
from sys import platform
import logging
import math
import secrets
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
    "plan.approve": "Approve a plan before running",
    "run.raise_limit": "Raise an unattended run limit",
    "run.final_approval": "Approve final run result",
}
STRICT_ACTIONS = frozenset(
    {
        "run.raise_limit",
        "run.final_approval",
    }
)
STRICT_RECEIPT_TTL_SECONDS = 300
_STRICT_RECEIPTS_MAX = 512

_prompt = threading.Lock()
_lock = threading.RLock()
_exception: tuple[str, float, float] | None = None
_generation = 0
_strict_receipts: dict[str, dict] = {}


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
    if action in STRICT_ACTIONS:
        raise HTTPException(403, "One-time exceptions cannot be granted for strict run approvals.")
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


def _format_reason(reason: str) -> str:
    if not reason.isprintable():
        raise HTTPException(400, "The approval details contain hidden characters.")
    if len(reason) > 350:
        digest = hashlib.sha256(reason.encode()).hexdigest()
        reason = f"{reason[:205]}...{reason[-60:]} (SHA256 {digest})"
    return reason


async def authorize(action: str, target: str) -> str:
    global _exception
    _local()
    if action not in ACTIONS:
        raise HTTPException(422, "Select one supported action.")
    reason = _format_reason(f"{ACTIONS[action]}: {target}")
    if action not in STRICT_ACTIONS:
        with _lock:
            if status()["action"] == action:
                _exception = None
                logger.info("Approval exception consumed for %s", action)
                return "One-time exception"
    await asyncio.to_thread(_verify, reason)
    logger.info("Mac owner approved %s", action)
    return "Mac owner"


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _public_receipt(record: dict) -> dict:
    out = {
        "receipt_id": record["receipt_id"],
        "action": record["action"],
        "run_id": record["run_id"],
        "binding_value": record["binding_value"],
        "approved_by_device": record["approved_by_device"],
        "approved_at": record["approved_at"],
        "expires_at": record["expires_at"],
        "consumed": bool(record["consumed"]),
    }
    if record.get("consumed_at"):
        out["consumed_at"] = record["consumed_at"]
    return out


def _prune_strict_receipts_locked(now_wall: float, now_mono: float) -> None:
    expired_ids = [
        rid
        for rid, rec in _strict_receipts.items()
        if now_wall >= rec["wall_expires"] or now_mono >= rec["mono_expires"]
    ]
    for rid in expired_ids:
        _strict_receipts.pop(rid, None)
    while len(_strict_receipts) >= _STRICT_RECEIPTS_MAX:
        oldest_id = next(iter(_strict_receipts))
        _strict_receipts.pop(oldest_id, None)


async def authorize_strict(
    action: str,
    target: str,
    *,
    run_id: str,
    binding_value: str,
    ttl_seconds: int = STRICT_RECEIPT_TTL_SECONDS,
) -> dict:
    """Require live local Mac Touch ID / password verification and mint a bound single-use receipt.

    Never consults or consumes the 5-minute one-time ``_exception``.
    """
    _local()
    if action not in ACTIONS:
        raise HTTPException(422, "Select one supported action.")
    clean_run_id = (run_id or "").strip() if isinstance(run_id, str) else ""
    clean_binding = (binding_value or "").strip() if isinstance(binding_value, str) else ""
    if not clean_run_id or not clean_binding:
        raise HTTPException(422, "Strict approval requires a non-empty run_id and binding_value.")

    reason = _format_reason(
        f"{ACTIONS[action]}: {target} (run {clean_run_id}, {clean_binding})"
    )
    await asyncio.to_thread(_verify, reason)

    ttl = max(1, int(ttl_seconds))
    with _lock:
        now_wall = time()
        now_mono = monotonic()
        _prune_strict_receipts_locked(now_wall, now_mono)
        receipt_id = f"apr_{secrets.token_urlsafe(24)}"
        record = {
            "receipt_id": receipt_id,
            "action": action,
            "run_id": clean_run_id,
            "binding_value": clean_binding,
            "approved_by_device": "local_mac",
            "approved_at": _iso_utc(now_wall),
            "expires_at": _iso_utc(now_wall + ttl),
            "wall_expires": now_wall + ttl,
            "mono_expires": now_mono + ttl,
            "consumed": False,
            "consumed_at": None,
        }
        _strict_receipts[receipt_id] = record
        logger.info("Mac owner minted strict approval receipt %s for %s on run %s", receipt_id, action, clean_run_id)
        return _public_receipt(record)


def consume_strict_approval_receipt(
    receipt_id: str,
    *,
    action: str,
    run_id: str,
    binding_value: str,
) -> dict:
    """Validate and atomically consume a single-use strict Mac approval receipt."""
    _local()
    clean_id = (receipt_id or "").strip() if isinstance(receipt_id, str) else ""
    if not clean_id:
        raise HTTPException(403, "Approval receipt is missing or invalid.")
    expected_action = (action or "").strip() if isinstance(action, str) else ""
    expected_run_id = (run_id or "").strip() if isinstance(run_id, str) else ""
    expected_binding = (binding_value or "").strip() if isinstance(binding_value, str) else ""

    with _lock:
        record = _strict_receipts.get(clean_id)
        if record is None:
            raise HTTPException(403, "Approval receipt is missing or invalid.")
        if record.get("consumed"):
            raise HTTPException(403, "Approval receipt has already been used.")
        now_wall = time()
        now_mono = monotonic()
        if now_wall >= record["wall_expires"] or now_mono >= record["mono_expires"]:
            _strict_receipts.pop(clean_id, None)
            raise HTTPException(403, "Approval receipt has expired.")
        if not hmac.compare_digest(record["action"], expected_action):
            raise HTTPException(403, "Approval receipt does not match this action.")
        if not hmac.compare_digest(record["run_id"], expected_run_id):
            raise HTTPException(403, "Approval receipt is tied to a different run.")
        if not hmac.compare_digest(record["binding_value"], expected_binding):
            raise HTTPException(403, "Approval receipt does not match the requested value.")

        record["consumed"] = True
        record["consumed_at"] = _iso_utc(now_wall)
        logger.info("Consumed strict approval receipt %s for %s on run %s", clean_id, expected_action, expected_run_id)
        return _public_receipt(record)
