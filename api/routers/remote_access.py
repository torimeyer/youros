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
- ``GET /api/remote-access/capabilities``
- ``GET /api/remote-access/session``
- ``POST /api/remote-access/pair``
- ``POST /api/remote-access/logout``
- ``POST /api/remote-access/ws-ticket``
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from config import PROJECT_ROOT
from services import native_approval
from services.host_guard import parse_host_header
from services.remote_access import (
    DEFAULT_PERMISSION,
    MIN_IOS_VERSION,
    NATIVE_PROTOCOL_VERSION,
    SESSION_COOKIE_NAME,
    SESSION_TTL_DAYS,
    VALID_PERMISSIONS,
    InvalidPairingCodeError,
    InvalidPermissionError,
    PairingRateLimitError,
    detect_tailscale_status,
    is_remote_request,
    parse_bearer_authorization,
    remote_access_service,
)
from services.wol_info import get_wake_on_lan_info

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


async def _require_touch_id(
    reason: str,
    *,
    action: Optional[str] = None,
    target: Optional[str] = None,
) -> None:
    """Require local owner verification for full-control pairing or elevation."""
    if not reason.isprintable():
        raise HTTPException(400, "The approval details contain hidden characters.")
    if len(reason) > 350:
        digest = hashlib.sha256(reason.encode()).hexdigest()
        reason = f"{reason[:205]}...{reason[-60:]} (SHA256 {digest})"
    if action is not None or target is not None:
        await asyncio.to_thread(native_approval._verify, reason, action=action, target=target)
    else:
        await asyncio.to_thread(native_approval._verify, reason)


def _is_https_request(request: Request) -> bool:
    """Return True when the request arrived over HTTPS (direct or proxied)."""
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    if forwarded_proto:
        first = forwarded_proto.split(",")[0].strip().lower()
        if first == "https":
            return True
    return request.url.scheme.lower() == "https"


@lru_cache(maxsize=1)
def _get_mac_app_version() -> str:
    """Return the Mac app version from app/package.json (cached, fail-safe)."""
    pkg_path = Path(PROJECT_ROOT) / "app" / "package.json"
    try:
        data = json.loads(pkg_path.read_text(encoding="utf-8"))
        version = str(data.get("version") or "").strip()
        if version:
            return version
    except Exception:
        pass
    return "0.0.0"


def _authenticate_request_session(
    request: Request, *, reject_invalid_bearer: bool = True
) -> dict[str, Any] | None:
    """Authenticate a request using Bearer token (strict, no cookie fallback) or cookie.

    When ``reject_invalid_bearer`` is True (default for protected routes), an
    invalid/expired/revoked Bearer token raises HTTP 401 with machine-readable
    error metadata. When False (used by ``GET /api/remote-access/session``), an
    invalid Bearer token returns ``None`` with zero fallback to cookies so the
    caller gets a clean HTTP 200 unpaired response instead of being trapped.
    """
    is_bearer, bearer_token = parse_bearer_authorization(
        request.headers.get("authorization")
    )
    if is_bearer:
        session = remote_access_service.authenticate_session_token(bearer_token)
        if session is None and reject_invalid_bearer:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
                headers={"X-YourOS-Remote-Auth-Error": "invalid_session"},
            )
        return session
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    return remote_access_service.authenticate_session_token(raw_token)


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
    client_type: Literal["browser", "native"] = "browser"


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
        remote_access_service.revoke_all_tickets()
        remote_access_service.close_all_sse_streams()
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
    if payload.permission not in VALID_PERMISSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid permission '{payload.permission}'. Must be one of {sorted(VALID_PERMISSIONS)}",
        )
    if payload.permission == "control":
        await _require_touch_id(
            f"Create a full control pairing code for {payload.label}",
            action="remote.pair_full_control",
            target=payload.label,
        )
    try:
        result = remote_access_service.generate_pairing_code(
            label=payload.label,
            permission=payload.permission,
        )
    except InvalidPermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cfg = remote_access_service.get_config()
    raw_ts_host = str(cfg.get("tailscale_host") or "").strip()
    qr_payload: Optional[str] = None
    if raw_ts_host:
        parsed_ts = parse_host_header(raw_ts_host)
        ts_host = parsed_ts[0] if parsed_ts is not None else raw_ts_host.split(":", 1)[0]
        host_fmt = f"[{ts_host}]" if ":" in ts_host else ts_host
        origin_url = f"https://{host_fmt}"
        qr_payload = json.dumps(
            {
                "v": 1,
                "type": "youros-pair",
                "origin": origin_url,
                "code": result["code"],
                "mac": ts_host,
            },
            separators=(",", ":"),
        )
    result["qr_payload"] = qr_payload
    try:
        ts_info = await asyncio.to_thread(detect_tailscale_status)
        result["funnel_public"] = bool(ts_info.get("funnel_enabled", False))
    except Exception:
        result["funnel_public"] = False
    return result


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
    if payload.permission not in VALID_PERMISSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid permission '{payload.permission}'. Must be one of {sorted(VALID_PERMISSIONS)}",
        )
    if payload.permission == "control":
        existing = next(
            (d for d in remote_access_service.list_devices() if d.get("device_id") == device_id),
            None,
        )
        if existing is None:
            raise HTTPException(status_code=404, detail="Device not found")
        if existing.get("permission") != "control":
            label = existing.get("label") or device_id
            await _require_touch_id(
                f"Grant full control to paired device {label}",
                action="remote.elevate_full_control",
                target=f"{device_id}:{label}",
            )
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


@router.get("/capabilities")
async def get_remote_capabilities():
    """Return unauthenticated remote access protocol and version compatibility metadata."""
    enabled = bool(remote_access_service.get_config().get("enabled", False))
    return {
        "remote_access_enabled": enabled,
        "native_protocol_version": NATIVE_PROTOCOL_VERSION,
        "min_ios_version": MIN_IOS_VERSION,
        "mac_version": _get_mac_app_version(),
    }


@router.get("/session")
async def get_remote_session(request: Request):
    """Return current remote session state for the caller's Bearer token or cookie."""
    is_remote = (
        request.scope.get("youros_listener") == "remote" or is_remote_request()
    )
    enabled = bool(remote_access_service.get_config().get("enabled", False))
    platform_meta = native_approval.platform_metadata()
    if is_remote and not enabled:
        return {
            "enabled": False,
            "authenticated": False,
            "paired": False,
            "is_remote": True,
            "remote": True,
            "native_protocol_version": NATIVE_PROTOCOL_VERSION,
            "device_id": None,
            "label": None,
            "permission": None,
            "platform_label": platform_meta["platform_label"],
            "auth_method_label": platform_meta["auth_method_label"],
        }

    session = _authenticate_request_session(request, reject_invalid_bearer=False)
    if session is None:
        return {
            "enabled": enabled,
            "authenticated": False,
            "paired": False,
            "is_remote": is_remote,
            "remote": is_remote,
            "native_protocol_version": NATIVE_PROTOCOL_VERSION,
            "device_id": None,
            "label": None,
            "permission": None,
            "platform_label": platform_meta["platform_label"],
            "auth_method_label": platform_meta["auth_method_label"],
        }
    payload: dict[str, Any] = {
        "enabled": enabled,
        "authenticated": True,
        "paired": True,
        "is_remote": is_remote,
        "remote": is_remote,
        "native_protocol_version": NATIVE_PROTOCOL_VERSION,
        "device_id": session["device_id"],
        "label": session["label"],
        "permission": session["permission"],
        "csrf_token": session["csrf_token"],
        "expires_at": session["expires_at"],
        "platform_label": platform_meta["platform_label"],
        "auth_method_label": platform_meta["auth_method_label"],
    }
    try:
        wol_info = await asyncio.to_thread(get_wake_on_lan_info)
        wake_mac = wol_info.get("wake_mac") if isinstance(wol_info, dict) else None
        wake_broadcast = wol_info.get("wake_broadcast") if isinstance(wol_info, dict) else None
        wake_ip = wol_info.get("ip") if isinstance(wol_info, dict) else None
        if wake_mac:
            payload["wake_mac"] = wake_mac
            if wake_broadcast:
                payload["wake_broadcast"] = wake_broadcast
            if wake_ip:
                payload["wake_ip"] = wake_ip
    except Exception:
        pass
    return payload


@router.post("/pair")
async def pair_remote_device(
    payload: PairDeviceRequest,
    request: Request,
    response: Response,
):
    """Exchange a single-use 6-digit pairing code for a paired-device session."""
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

    body: dict[str, Any] = {
        "authenticated": True,
        "device_id": session_info["device_id"],
        "label": session_info["label"],
        "permission": session_info["permission"],
        "csrf_token": session_info["csrf_token"],
        "expires_at": session_info["expires_at"],
    }

    if payload.client_type == "native":
        body["session_token"] = raw_token
    else:
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=raw_token,
            max_age=SESSION_TTL_DAYS * 86400,
            path="/",
            httponly=True,
            samesite="lax",
            secure=_is_https_request(request),
        )
    return body


@router.post("/ws-ticket")
async def create_ws_ticket(request: Request):
    """Issue a 30-second single-use ticket for remote WebSocket or SSE auth."""
    session = _authenticate_request_session(request, reject_invalid_bearer=True)
    if session is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"X-YourOS-Remote-Auth-Error": "invalid_session"},
        )
    return remote_access_service.issue_ws_ticket(
        device_id=session["device_id"],
        permission=session["permission"],
        label=session.get("label", ""),
    )


@router.post("/logout")
async def logout_remote_device(request: Request, response: Response):
    """Invalidate the caller's remote session and clear the session cookie."""
    is_bearer, bearer_token = parse_bearer_authorization(
        request.headers.get("authorization")
    )
    if is_bearer:
        session = remote_access_service.authenticate_session_token(bearer_token)
        if session is None:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
                headers={"X-YourOS-Remote-Auth-Error": "invalid_session"},
            )
        await remote_access_service.revoke_device(session["device_id"])
    else:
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
