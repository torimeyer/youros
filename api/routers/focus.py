"""Focus Timer router.

Exposes endpoints to start, inspect, stop, and read end-of-session digests for
timed Focus Timer sessions. Mounted under ``/api`` by ``api/main.py``.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel, Field

from services import focus_session

router = APIRouter(prefix="/focus", tags=["focus"])


class FocusStartRequest(BaseModel):
    """Payload to start a Focus Timer session."""

    duration_minutes: int = Field(
        default=focus_session.DEFAULT_DURATION_MINUTES,
        ge=focus_session.MIN_DURATION_MINUTES,
        le=focus_session.MAX_DURATION_MINUTES,
    )
    label: str = Field(
        default=focus_session.DEFAULT_LABEL,
        max_length=focus_session.MAX_LABEL_LENGTH,
    )


@router.get("/status")
async def get_focus_status():
    """Return current Focus Timer status and remaining countdown."""
    return focus_session.get_status()


@router.post("/start")
async def start_focus_timer(
    req: FocusStartRequest = Body(default_factory=FocusStartRequest),
):
    """Start a new Focus Timer session."""
    try:
        return focus_session.start_focus(
            duration_minutes=req.duration_minutes,
            label=req.label,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/stop")
async def stop_focus_timer():
    """Stop an active Focus Timer session early and return its digest."""
    return focus_session.stop_focus()


@router.get("/digest")
async def get_focus_digest(mark_seen: bool = Query(default=False)):
    """Return the most recent Focus Timer digest, optionally marking it seen."""
    return focus_session.get_latest_digest(mark_seen=mark_seen)
