"""Executive Summary API (internal code namespace: portfolio).

Vendor-neutral. Returns configured:false and writes nothing when the
~/.youros/portfolio.json mapping is absent. On approval, writes the confidence
field + a "why" comment back to the source via the existing atlassian helpers.

The user-visible name is "Executive Summary"; "portfolio" is internal only.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import atlassian
from services import portfolio_health
from services.portfolio_health import build_health_report
from services.settings_store import is_enterprise_enabled

_log = logging.getLogger(__name__)

router = APIRouter()


class ConfidenceApproval(BaseModel):
    value: str
    note: str = ""
    why: str = ""


class PortfolioConfigUpdate(BaseModel):
    source_mode: Optional[str] = None
    board_or_jql: Optional[str] = None
    confidence_field_id: Optional[str] = None
    kr_page_id: Optional[str] = None
    mitigation_field_id: Optional[str] = None


def _serialize_config(cfg: dict) -> dict:
    raw_mode = str(cfg.get("source_mode") or "").strip().lower()
    source_mode = raw_mode if raw_mode in ("jira", "local") else "jira"
    return {
        "configured": portfolio_health.is_configured(cfg),
        "source_mode": source_mode,
        "board_or_jql": str(cfg.get("board_or_jql") or ""),
        "confidence_field_id": str(cfg.get("confidence_field_id") or ""),
        "kr_page_id": str(cfg.get("kr_page_id") or ""),
        "mitigation_field_id": str(cfg.get("mitigation_field_id") or ""),
    }


@router.get("/portfolio/health")
async def get_portfolio_health() -> dict:
    """Return the rollup tree + audit findings + computed health + draft confidence.

    When unconfigured returns the exact empty payload and reads nothing.
    """
    return await build_health_report()


@router.get("/portfolio/config")
async def get_portfolio_config() -> dict:
    """Return the saved Executive Summary mapping."""
    cfg = portfolio_health.load_portfolio_config()
    return _serialize_config(cfg)


@router.put("/portfolio/config")
async def put_portfolio_config(body: PortfolioConfigUpdate) -> dict:
    """Save the Executive Summary mapping, preserving omitted keys."""
    current = portfolio_health.load_portfolio_config()
    incoming = body.model_dump(exclude_none=True)

    raw_mode = incoming.get("source_mode")
    if raw_mode is None:
        effective_mode = str(current.get("source_mode") or "jira").strip().lower()
    else:
        effective_mode = str(raw_mode).strip().lower()

    if effective_mode not in ("jira", "local"):
        raise HTTPException(
            status_code=400,
            detail="Choose either local goals or Jira goals.",
        )

    raw_field = (
        incoming["confidence_field_id"]
        if "confidence_field_id" in incoming
        else current.get("confidence_field_id")
    )
    effective_field = str(raw_field or "").strip()
    if effective_mode == "jira" and not effective_field:
        raise HTTPException(
            status_code=400,
            detail="Enter a Jira confidence custom field ID, or switch to local goals.",
        )

    incoming["source_mode"] = effective_mode
    saved = portfolio_health.save_portfolio_config(incoming)
    return {"ok": True, **_serialize_config(saved)}


@router.post("/portfolio/confidence/{key}/approve")
async def approve_confidence(key: str, body: ConfidenceApproval) -> dict:
    """On explicit approval, write the confidence field + the "why" comment back.

    The confidence field id and (optional) mitigation field id come from the
    operator-supplied ~/.youros/portfolio.json. With no Jira confidence field
    configured we write nothing and return ok:false. External writes are also
    rechecked against Work mode authorization immediately before execution.
    """
    if not is_enterprise_enabled():
        raise HTTPException(status_code=404, detail="Not Found")

    config = portfolio_health.load_portfolio_config()
    confidence_field_id = str(config.get("confidence_field_id") or "").strip()
    if (
        not portfolio_health.is_configured(config)
        or str(config.get("source_mode") or "").strip().lower() == "local"
        or not confidence_field_id
    ):
        return {
            "key": key,
            "written_value": None,
            "comment_id": None,
            "ok": False,
            "reason": "unconfigured",
        }

    fields = {confidence_field_id: body.value}
    mitigation_field_id = str(config.get("mitigation_field_id") or "").strip()
    if mitigation_field_id and body.note:
        fields[mitigation_field_id] = body.note

    if not is_enterprise_enabled():
        raise HTTPException(status_code=404, detail="Not Found")

    await atlassian.update_issue_fields(key, fields)

    comment_id = None
    if body.why:
        try:
            comment = await atlassian.add_comment(key, body.why)
            comment_id = comment.get("id")
        except Exception as exc:  # noqa: BLE001 - field write already succeeded
            _log.warning("portfolio approve: comment failed for %s: %s", key, exc)

    return {
        "key": key,
        "written_value": body.value,
        "comment_id": comment_id,
        "ok": True,
    }
