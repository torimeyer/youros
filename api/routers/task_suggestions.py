"""Smart task suggestions router.

Surfaces actionable suggestions about your task list (stale P0s, hidden
bottlenecks, forgotten tasks, etc.) and lets the UI apply or dismiss them
with a single click.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from services import task_suggestions
from services.ostk import OstkError

router = APIRouter(tags=["task-suggestions"])


@router.get("/task-suggestions")
async def list_task_suggestions():
    """Return the current list of suggestions."""
    items = await task_suggestions.suggestions()
    return {"suggestions": items}


@router.post("/task-suggestions/{suggestion_id}/apply")
async def apply_task_suggestion(suggestion_id: str):
    """Apply a task suggestion by ID."""
    try:
        result = await task_suggestions.apply_suggestion(suggestion_id)
    except OstkError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to apply suggestion: {exc}",
        )
    if not result.get("ok"):
        err = str(result.get("error") or "Unable to apply suggestion")
        if err == "suggestion not found":
            raise HTTPException(status_code=404, detail="Suggestion not found")
        raise HTTPException(status_code=400, detail=err)
    return result


@router.post("/task-suggestions/{suggestion_id}/dismiss")
async def dismiss_task_suggestion(suggestion_id: str):
    """Dismiss a task suggestion permanently so it does not return."""
    suggestion = await task_suggestions.get_suggestion(suggestion_id)
    if suggestion is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    dismissed = task_suggestions.dismiss_suggestion(suggestion_id)
    return {"ok": True, "id": suggestion_id, "dismissed": dismissed}

