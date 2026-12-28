"""Webhook and event trigger management and ingest router."""
from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from services.native_approval import authorize
from services import recent_deletes, webhooks as webhooks_svc

router = APIRouter(tags=["webhooks"])


class WebhookCreateRequest(BaseModel):
    name: str
    source: str = "github"
    enabled: bool = True
    event_filter: str = "*"
    conclusion_filter: Optional[str] = None
    action: str = "create_task"
    allowed_authors: list[str] = Field(default_factory=list)
    title_template: str = webhooks_svc.DEFAULT_TITLE_TEMPLATE
    repo_path: Optional[str] = None
    max_per_hour: int = webhooks_svc.DEFAULT_MAX_PER_HOUR
    confirm: bool = False


class WebhookUpdateRequest(BaseModel):
    name: Optional[str] = None
    source: Optional[str] = None
    enabled: Optional[bool] = None
    event_filter: Optional[str] = None
    conclusion_filter: Optional[str] = None
    action: Optional[str] = None
    allowed_authors: Optional[list[str]] = None
    title_template: Optional[str] = None
    repo_path: Optional[str] = None
    max_per_hour: Optional[int] = None
    confirm: bool = False


class WebhookTestRequest(BaseModel):
    dry_run: bool = True
    event: Optional[str] = None
    payload: Optional[dict[str, Any]] = None


def _require_confirmation(confirm_header: Optional[str], body_confirm: Optional[bool] = None) -> None:
    if (confirm_header or "").strip() != "1":
        raise HTTPException(
            status_code=400,
            detail="Human confirmation is required. Send header X-YourOS-Confirm: 1 to proceed.",
        )
    if body_confirm is not None and body_confirm is not True:
        raise HTTPException(
            status_code=400,
            detail="Human confirmation is required. Include confirm: true in the request body.",
        )


@router.get("/webhooks")
async def list_webhooks():
    return {"webhooks": webhooks_svc.list_webhooks()}


@router.get("/webhooks/{webhook_id}")
async def get_webhook(webhook_id: str):
    try:
        return webhooks_svc.get_webhook(webhook_id)
    except webhooks_svc.WebhookNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/webhooks")
async def create_webhook(
    body: WebhookCreateRequest,
    x_youros_confirm: Optional[str] = Header(default=None, alias="X-YourOS-Confirm"),
):
    _require_confirmation(x_youros_confirm, body.confirm)
    try:
        await authorize("webhook.create", json.dumps(body.model_dump(exclude={"confirm"})))
        return webhooks_svc.create_webhook(
            name=body.name,
            source=body.source,
            enabled=body.enabled,
            event_filter=body.event_filter,
            conclusion_filter=body.conclusion_filter,
            action=body.action,
            allowed_authors=body.allowed_authors,
            title_template=body.title_template,
            repo_path=body.repo_path,
            max_per_hour=body.max_per_hour,
        )
    except webhooks_svc.WebhookValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _configuration(webhook_id: str) -> dict:
    rule = webhooks_svc.get_webhook(webhook_id)
    return {key: rule.get(key) for key in WebhookCreateRequest.model_fields if key != "confirm"}


@router.patch("/webhooks/{webhook_id}")
async def update_webhook(
    webhook_id: str,
    body: WebhookUpdateRequest,
    x_youros_confirm: Optional[str] = Header(default=None, alias="X-YourOS-Confirm"),
):
    _require_confirmation(x_youros_confirm, body.confirm)
    updates = body.model_dump(exclude_unset=True)
    updates.pop("confirm", None)
    try:
        before = _configuration(webhook_id)
        await authorize("webhook.edit", f"{webhook_id} / {before['name']} / {json.dumps(updates)}")
        if _configuration(webhook_id) != before:
            raise HTTPException(409, "Webhook changed during approval.")
        return webhooks_svc.update_webhook(webhook_id, updates)
    except webhooks_svc.WebhookNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except webhooks_svc.WebhookValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/webhooks/{webhook_id}")
async def delete_webhook(
    webhook_id: str,
    x_youros_confirm: Optional[str] = Header(default=None, alias="X-YourOS-Confirm"),
):
    _require_confirmation(x_youros_confirm)
    try:
        before = _configuration(webhook_id)
        await authorize("webhook.delete", f"{webhook_id} / {before['name']}")
        if _configuration(webhook_id) != before:
            raise HTTPException(409, "Webhook changed during approval.")
        result = webhooks_svc.delete_webhook(webhook_id)
    except webhooks_svc.WebhookNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    recent_deletes.record_id(webhook_id)
    return result


@router.post("/webhooks/ingest/{webhook_id}")
async def ingest_webhook(webhook_id: str, request: Request):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > webhooks_svc.MAX_WEBHOOK_BODY_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Webhook payload exceeds the 256 KB size limit.",
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > webhooks_svc.MAX_WEBHOOK_BODY_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Webhook payload exceeds the 256 KB size limit.",
            )
        chunks.append(chunk)
    raw_body = b"".join(chunks)

    try:
        return await webhooks_svc.ingest_webhook(
            webhook_id=webhook_id,
            raw_body=raw_body,
            headers=dict(request.headers),
        )
    except webhooks_svc.WebhookPayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except webhooks_svc.WebhookNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except webhooks_svc.WebhookAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except webhooks_svc.WebhookRateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except webhooks_svc.WebhookValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/webhooks/{webhook_id}/test")
async def test_webhook(webhook_id: str, body: Optional[WebhookTestRequest] = None):
    req = body or WebhookTestRequest()
    try:
        return await webhooks_svc.test_webhook(
            webhook_id=webhook_id,
            dry_run=req.dry_run,
            event=req.event,
            payload=req.payload,
        )
    except webhooks_svc.WebhookNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except webhooks_svc.WebhookValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
