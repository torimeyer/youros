"""Scoped blind-use secret proxy management and request router."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from services.native_approval import authorize
from services import recent_deletes, secret_proxy as proxy_svc

router = APIRouter(tags=["secret-proxy"])


class SecretProxyRuleCreate(BaseModel):
    name: str
    secret_name: str
    allowed_hosts: list[str]
    allowed_path_prefixes: list[str] = Field(default_factory=lambda: ["/"])
    allowed_methods: list[str] = Field(default_factory=lambda: ["GET"])
    inject_header: str = "Authorization"
    inject_prefix: str = "Bearer "
    enabled: bool = True
    confirm: bool = False


class SecretProxyRuleUpdate(BaseModel):
    name: Optional[str] = None
    secret_name: Optional[str] = None
    allowed_hosts: Optional[list[str]] = None
    allowed_path_prefixes: Optional[list[str]] = None
    allowed_methods: Optional[list[str]] = None
    inject_header: Optional[str] = None
    inject_prefix: Optional[str] = None
    enabled: Optional[bool] = None
    confirm: bool = False


class SecretProxyRequestBody(BaseModel):
    rule_id: Optional[str] = None
    rule_name: Optional[str] = None
    method: str = "GET"
    url: str
    headers: Optional[dict[str, str]] = None
    body: Optional[str] = None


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


def _scope(rule: dict) -> str:
    return (f"{rule['secret_name']} to {', '.join(rule['allowed_hosts'])} "
            f"via {rule['inject_header']}, {','.join(rule['allowed_methods'])} "
            f"{','.join(rule['allowed_path_prefixes'])}, enabled={rule['enabled']}, rule {rule['name']}")


async def _approve_change(rule_id: str, action: str, updates: dict):
    before = proxy_svc.get_rule(rule_id)
    effective = {**before, **{k: v for k, v in updates.items() if v is not None}}
    await authorize(action, _scope(effective))
    if proxy_svc.get_rule(rule_id) != before:
        raise HTTPException(409, "The rule changed during approval. Refresh and try again.")


@router.get("/secret-proxy/rules")
async def list_rules():
    return {"rules": proxy_svc.list_rules()}


@router.get("/secret-proxy/rules/{rule_id}")
async def get_rule(rule_id: str):
    try:
        return proxy_svc.get_rule(rule_id)
    except proxy_svc.SecretProxyNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/secret-proxy/rules")
async def create_rule(
    body: SecretProxyRuleCreate,
    x_youros_confirm: Optional[str] = Header(default=None, alias="X-YourOS-Confirm"),
):
    _require_confirmation(x_youros_confirm, body.confirm)
    try:
        await authorize("proxy.create", _scope(body.model_dump()))
        return proxy_svc.create_rule(
            name=body.name,
            secret_name=body.secret_name,
            allowed_hosts=body.allowed_hosts,
            allowed_path_prefixes=body.allowed_path_prefixes,
            allowed_methods=body.allowed_methods,
            inject_header=body.inject_header,
            inject_prefix=body.inject_prefix,
            enabled=body.enabled,
        )
    except proxy_svc.SecretProxyValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/secret-proxy/rules/{rule_id}")
async def update_rule(
    rule_id: str,
    body: SecretProxyRuleUpdate,
    x_youros_confirm: Optional[str] = Header(default=None, alias="X-YourOS-Confirm"),
):
    _require_confirmation(x_youros_confirm, body.confirm)
    updates = body.model_dump(exclude_unset=True)
    updates.pop("confirm", None)
    try:
        await _approve_change(rule_id, "proxy.edit", updates)
        return proxy_svc.update_rule(rule_id, updates)
    except proxy_svc.SecretProxyNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except proxy_svc.SecretProxyValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/secret-proxy/rules/{rule_id}")
async def delete_rule(
    rule_id: str,
    x_youros_confirm: Optional[str] = Header(default=None, alias="X-YourOS-Confirm"),
):
    _require_confirmation(x_youros_confirm)
    try:
        await _approve_change(rule_id, "proxy.delete", {})
        result = proxy_svc.delete_rule(rule_id)
    except proxy_svc.SecretProxyNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    recent_deletes.record_id(rule_id)
    return result


@router.post("/secret-proxy/request")
async def proxy_request(body: SecretProxyRequestBody):
    try:
        return await proxy_svc.execute_blind_proxy_request(
            rule_id=body.rule_id,
            rule_name=body.rule_name,
            method=body.method,
            url=body.url,
            headers=body.headers,
            body=body.body,
        )
    except proxy_svc.SecretProxyNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except proxy_svc.SecretProxyValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except proxy_svc.SecretProxyForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except proxy_svc.SecretUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except proxy_svc.SecretProxyUpstreamError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
