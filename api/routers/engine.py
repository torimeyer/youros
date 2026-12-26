"""Engine identity, adoption verification, and reversible migration endpoints."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from services.engine_ownership import (
    ENGINE_API_SCHEMA_VERSION,
    build_current_identity,
    compute_challenge_hmac,
    evaluate_adoption,
    get_rollback_plan,
    get_uptime_seconds,
    read_engine_owner_record,
)

router = APIRouter(prefix="/engine", tags=["engine"])


class AdoptCheckRequest(BaseModel):
    """Optional payload for checking whether a running engine should be adopted."""

    candidate_identity: Optional[dict[str, Any]] = None
    remote_identity: Optional[dict[str, Any]] = None
    expected_min_schema: int = ENGINE_API_SCHEMA_VERSION
    expected_max_schema: int = ENGINE_API_SCHEMA_VERSION
    caller_install_method: Optional[str] = None
    caller_protocol: Optional[str] = None


class VerifyChallengeRequest(BaseModel):
    """Challenge nonce payload used to cryptographically verify engine ownership."""

    nonce: Optional[str] = None


@router.get("/identity")
async def get_engine_identity() -> dict[str, Any]:
    """Return the verified identity of this running yourOS engine."""
    identity = build_current_identity()
    owner_record = read_engine_owner_record()
    return {
        **identity,
        "uptime_seconds": get_uptime_seconds(),
        "owner_record_present": owner_record is not None,
    }


@router.post("/verify-challenge")
async def post_verify_challenge(
    body: Optional[VerifyChallengeRequest] = Body(default=None),
) -> dict[str, Any]:
    """Prove possession of the 0600 engine_auth_secret via HMAC-SHA256."""
    raw_nonce = body.nonce if body is not None else None
    if not isinstance(raw_nonce, str):
        raise HTTPException(
            status_code=400,
            detail="A valid challenge nonce (16 to 128 URL-safe ASCII characters) is required.",
        )

    identity = build_current_identity()
    try:
        hmac_digest = compute_challenge_hmac(
            raw_nonce,
            identity["instance_id"],
            identity["port"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "service": identity["service"],
        "instance_id": identity["instance_id"],
        "pid": identity["pid"],
        "port": identity["port"],
        "protocol": identity["protocol"],
        "api_schema_version": identity["api_schema_version"],
        "hmac_sha256": hmac_digest,
    }


@router.post("/adopt-check")
async def post_adopt_check(
    body: Optional[AdoptCheckRequest] = Body(default=None),
) -> dict[str, Any]:
    """Evaluate whether a candidate or active engine can be safely adopted."""
    if body is not None and (
        body.candidate_identity is not None or body.remote_identity is not None
    ):
        target = (
            body.candidate_identity
            if body.candidate_identity is not None
            else body.remote_identity
        )
        source = "payload"
    else:
        disk_owner = read_engine_owner_record()
        if disk_owner is not None:
            target = disk_owner
            source = "owner_record"
        else:
            target = build_current_identity()
            source = "current_identity"

    decision = evaluate_adoption(
        target,
        expected_min_schema=(
            body.expected_min_schema if body is not None else ENGINE_API_SCHEMA_VERSION
        ),
        expected_max_schema=(
            body.expected_max_schema if body is not None else ENGINE_API_SCHEMA_VERSION
        ),
        caller_install_method=(body.caller_install_method if body is not None else None),
        caller_protocol=(body.caller_protocol if body is not None else None),
    )
    return {
        **decision,
        "source": source,
    }


@router.get("/migration-plan")
async def get_engine_migration_plan() -> dict[str, Any]:
    """Return current engine ownership state and any saved reversible rollback plan."""
    current_identity = build_current_identity()
    owner_record = read_engine_owner_record()
    rollback_plan = get_rollback_plan()
    adoption = evaluate_adoption(owner_record) if owner_record is not None else None

    if rollback_plan is not None:
        summary = rollback_plan["summary"]
    elif owner_record is not None and adoption is not None:
        summary = adoption["summary"]
    else:
        summary = (
            "No saved engine ownership record or migration backup exists yet. "
            "Current process is ready to claim ownership."
        )

    return {
        "current_identity": current_identity,
        "owner_record": owner_record,
        "adoption": adoption,
        "rollback_available": rollback_plan is not None,
        "rollback_plan": rollback_plan,
        "summary": summary,
    }
