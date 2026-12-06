"""Smart task suggestions router.

Surfaces actionable suggestions about your task list (stale P0s, hidden
bottlenecks, forgotten tasks, etc.) and lets the UI apply or dismiss them
with a single click.
"""

from __future__ import annotations

from fastapi import APIRouter

from services import task_suggestions

router = APIRouter(tags=["task-suggestions"])


@router.get("/task-suggestions")
async def list_task_suggestions():
    """Return the current list of suggestions."""
    items = await task_suggestions.suggestions()
    return {"suggestions": items}

