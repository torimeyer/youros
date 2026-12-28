"""Push notifications router.

Endpoints for managing Web Push and APNs relay subscriptions and sending test
notifications. Subscriptions are stored in ~/.youros/push_subscriptions.json.
"""

import asyncio
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services.push import (
    _get_remote_device_metadata,
    enrich_subscription_metadata,
    get_apns_relay_url,
    push_service,
    validate_apns_token,
)

router = APIRouter(tags=["push"])


class PushSubscription(BaseModel):
    """Browser PushSubscription object with optional per-device metadata."""
    endpoint: str
    keys: dict
    expirationTime: Optional[float] = None
    device_id: Optional[str] = None
    device_label: Optional[str] = None


class ApnsRegisterRequest(BaseModel):
    """Native iOS APNs relay registration request."""
    apns_token: str
    relay_token: str
    environment: Literal["sandbox", "production"] = "production"


class ApnsUnregisterRequest(BaseModel):
    """Native iOS APNs relay unregistration request."""
    apns_token: str


class TestPushRequest(BaseModel):
    """Optional overrides for the test notification."""
    title: Optional[str] = None
    body: Optional[str] = None


@router.get("/push/vapid-public-key")
async def get_vapid_public_key():
    """Return the VAPID public key so the browser can subscribe."""
    return {"public_key": push_service.get_public_key()}


@router.post("/push/subscribe")
async def subscribe(subscription: PushSubscription):
    """Save a push subscription from the browser."""
    payload = enrich_subscription_metadata(subscription.model_dump(exclude_none=True))
    push_service.add_subscription(payload)
    return {"result": "ok"}


@router.post("/push/unsubscribe")
async def unsubscribe(subscription: PushSubscription):
    """Remove a push subscription."""
    found = push_service.remove_subscription(subscription.endpoint)
    return {"result": "ok", "found": found}


@router.post("/push/register-apns")
async def register_apns(req: ApnsRegisterRequest):
    """Register or update a native iOS APNs token with the Mac push service."""
    try:
        norm_token = validate_apns_token(req.apns_token)
        clean_relay_token = (req.relay_token or "").strip()
        if not clean_relay_token:
            raise ValueError("Invalid relay_token: must be a non-empty string")
        # Always validate and use the Mac's own trusted configured relay URL.
        get_apns_relay_url()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    remote_id, remote_label = _get_remote_device_metadata()
    device_id = remote_id or "local"

    try:
        entry = push_service.register_apns(
            norm_token,
            clean_relay_token,
            environment=req.environment,
            device_id=device_id,
            device_label=remote_label,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "result": "ok",
        "device_id": entry["device_id"],
        "environment": entry["environment"],
    }


@router.post("/push/unregister-apns")
async def unregister_apns(req: ApnsUnregisterRequest):
    """Unregister a native iOS APNs token for the calling device."""
    try:
        norm_token = validate_apns_token(req.apns_token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    remote_id, _remote_label = _get_remote_device_metadata()
    device_id = remote_id or "local"
    found = push_service.unregister_apns(norm_token, device_id=device_id)
    return {"result": "ok", "found": found}


@router.post("/push/test")
async def test_push(req: TestPushRequest = TestPushRequest()):
    """Send a test push notification to all subscriptions."""
    title = req.title or "myOS Test"
    body = req.body or "Push notifications are working."
    count = await asyncio.to_thread(
        push_service.send_to_all,
        title=title,
        body=body,
        tag="test",
    )
    return {"result": "ok", "delivered": count}


@router.get("/push/subscriptions/count")
async def subscription_count():
    """Return the number of active push subscriptions."""
    total = len(push_service.list_subscriptions()) + len(
        push_service.list_apns_subscriptions()
    )
    return {"count": total}
