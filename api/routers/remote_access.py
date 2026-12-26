"""Remote access management and device pairing router.

Local-only management endpoints (blocked on the remote listener by both
``RemoteDeviceAuthMiddleware`` and an explicit dependency check):
- ``GET /api/remote-access/status``
- ``PUT /api/remote-access/config``
- ``POST /api/remote-access/pairing-code``
- ``GET /api/remote-access/devices``
- ``PATCH /api/remote-access/devices/{device_id}/permission``
- ``POST /api/remote-access/devices/{device_id}/revoke``

Remote-callable endpoints:
- ``GET /api/remote-access/session``
- ``POST /api/remote-access/pair``
- ``POST /api/remote-access/logout``
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from services.remote_access import (
    DEFAULT_PERMISSION,
    SESSION_COOKIE_NAME,
    SESSION_TTL_DAYS,
    InvalidPairingCodeError,
    InvalidPermissionError,
    PairingRateLimitError,
    detect_tailscale_status,
    is_remote_request,
    remote_access_service,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/remote-access", tags=["remote-access"])


async def _start_listener_live(app: Any) -> bool:
    try:
        from main import _start_remote_listener

        return await _start_remote_listener(app)
    except Exception as exc:
        logger.debug("Live remote listener start skipped: %s", exc)
        return False


async def _stop_listener_live() -> None:
    try:
        from main import _stop_remote_listener

        await _stop_remote_listener()
    except Exception as exc:
        logger.debug("Live remote listener stop skipped: %s", exc)


def _get_listener_state_live() -> dict[str, Any]:
    try:
        from main import get_remote_listener_state

        state = get_remote_listener_state()
        return {
            "listening": bool(state.get("listening", False)),
            "listener_error": state.get("listener_error"),
        }
    except Exception:
        return {"listening": False, "listener_error": None}


# ---------------------------------------------------------------------------
# Helpers & Dependencies
# ---------------------------------------------------------------------------


def _require_local_request(request: Request) -> None:
    """Reject calls arriving on the remote listener with HTTP 403."""
    if request.scope.get("youros_listener") == "remote" or is_remote_request():
        raise HTTPException(status_code=403, detail="Local access only")


def _is_https_request(request: Request) -> bool:
    """Return True when the request arrived over HTTPS (direct or proxied)."""
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    if forwarded_proto:
        first = forwarded_proto.split(",")[0].strip().lower()
        if first == "https":
            return True
    return request.url.scheme.lower() == "https"


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------


class RemoteConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    tailscale_host: Optional[str] = None
    port: Optional[int] = None


class PairingCodeRequest(BaseModel):
    label: str = Field(default="Phone", max_length=64)
    permission: str = Field(default=DEFAULT_PERMISSION)


class PairDeviceRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=16)
    label: Optional[str] = Field(default=None, max_length=64)


class UpdatePermissionRequest(BaseModel):
    permission: str


# ---------------------------------------------------------------------------
# Local-only Management Endpoints
# ---------------------------------------------------------------------------


@router.get("/status", dependencies=[Depends(_require_local_request)])
async def get_remote_access_status():
    """Return remote access listener configuration, device count, and Tailscale status."""
    status = remote_access_service.get_status()
    ts_info = await asyncio.to_thread(detect_tailscale_status)
    status["detected_tailscale_host"] = ts_info.get("detected_tailscale_host", "")
    status["funnel_enabled"] = bool(ts_info.get("funnel_enabled", False))
    listener_state = _get_listener_state_live()
    status["listening"] = listener_state["listening"]
    status["listener_error"] = listener_state["listener_error"]
    return status


@router.put("/config", dependencies=[Depends(_require_local_request)])
async def update_remote_access_config(payload: RemoteConfigUpdate, request: Request):
    """Enable/disable remote access or update the allowed Tailscale host."""
    prev_cfg = remote_access_service.get_config()
    try:
        status = remote_access_service.update_config(
            enabled=payload.enabled,
            tailscale_host=payload.tailscale_host,
            port=payload.port,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if payload.enabled is False:
        await remote_access_service.close_all_websockets(
            reason="Phone access turned off"
        )
        await _stop_listener_live()
    elif payload.enabled is True:
        if payload.port is not None and payload.port != prev_cfg.get("port"):
            await _stop_listener_live()
        await _start_listener_live(request.app)
    elif (
        payload.port is not None
        and payload.port != prev_cfg.get("port")
        and status.get("enabled")
    ):
        await _stop_listener_live()
        await _start_listener_live(request.app)

    listener_state = _get_listener_state_live()
    status["listening"] = listener_state["listening"]
    status["listener_error"] = listener_state["listener_error"]
    return status


@router.post("/pairing-code", dependencies=[Depends(_require_local_request)])
async def create_pairing_code(
    payload: PairingCodeRequest = Body(default_factory=PairingCodeRequest),
):
    """Generate a single-use 6-digit pairing code (5-minute TTL)."""
    try:
        return remote_access_service.generate_pairing_code(
            label=payload.label,
            permission=payload.permission,
        )
    except InvalidPermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/devices", dependencies=[Depends(_require_local_request)])
async def list_paired_devices():
    """List paired devices without secrets."""
    return {"devices": remote_access_service.list_devices()}


@router.patch(
    "/devices/{device_id}/permission",
    dependencies=[Depends(_require_local_request)],
)
async def update_device_permission(device_id: str, payload: UpdatePermissionRequest):
    """Update a paired device's permission level (view / interact / control)."""
    try:
        updated = await remote_access_service.update_device_permission(
            device_id, payload.permission
        )
    except InvalidPermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Device not found")
    return updated


@router.post(
    "/devices/{device_id}/revoke",
    dependencies=[Depends(_require_local_request)],
)
async def revoke_paired_device(device_id: str):
    """Revoke a paired device, close its active WebSockets, and remove push subs."""
    found = await remote_access_service.revoke_device(device_id)
    if not found:
        raise HTTPException(status_code=404, detail="Device not found")
    return {"revoked": True, "device_id": device_id}


# ---------------------------------------------------------------------------
# Remote-callable Endpoints
# ---------------------------------------------------------------------------


@router.get("/session")
async def get_remote_session(request: Request):
    """Return current remote session state for the caller's cookie."""
    is_remote = (
        request.scope.get("youros_listener") == "remote" or is_remote_request()
    )
    enabled = bool(remote_access_service.get_config().get("enabled", False))
    if is_remote and not enabled:
        return {
            "enabled": False,
            "authenticated": False,
            "is_remote": True,
            "device_id": None,
            "label": None,
            "permission": None,
        }

    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    session = remote_access_service.authenticate_session_token(raw_token)
    if session is None:
        return {
            "enabled": enabled,
            "authenticated": False,
            "is_remote": is_remote,
            "device_id": None,
            "label": None,
            "permission": None,
        }
    return {
        "enabled": enabled,
        "authenticated": True,
        "is_remote": is_remote,
        "device_id": session["device_id"],
        "label": session["label"],
        "permission": session["permission"],
        "csrf_token": session["csrf_token"],
        "expires_at": session["expires_at"],
    }


@router.post("/pair")
async def pair_remote_device(
    payload: PairDeviceRequest,
    request: Request,
    response: Response,
):
    """Exchange a single-use 6-digit pairing code for a paired-device session cookie."""
    try:
        session_info, raw_token = remote_access_service.pair_device(
            payload.code,
            label_override=payload.label,
        )
    except PairingRateLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except InvalidPairingCodeError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=SESSION_TTL_DAYS * 86400,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
    )
    return {
        "authenticated": True,
        "device_id": session_info["device_id"],
        "label": session_info["label"],
        "permission": session_info["permission"],
        "csrf_token": session_info["csrf_token"],
    }


@router.post("/logout")
async def logout_remote_device(request: Request, response: Response):
    """Invalidate the caller's remote session and clear the session cookie."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    await remote_access_service.logout_token(raw_token)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
    )
    return {"ok": True, "logged_out": True}
