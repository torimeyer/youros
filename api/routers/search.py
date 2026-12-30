"""Search tasks and past conversations for the search popup."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from services.ostk import OstkError, ostk

router = APIRouter(tags=["search"])


@router.get("/search")
async def search(
    q: str = Query(..., min_length=1, description="Task number, or words from a task")
):
    """Find tasks, open or closed, by number or by words."""
    try:
        return await ostk.search_near(q)
    except OstkError as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/search/recall")
async def search_conversations(
    q: str = Query(..., min_length=1, description="Words from a past conversation"),
    limit: int = Query(8, ge=1, le=50, description="Maximum conversations to return"),
    app: str = Query("", description="Only conversations written in this app: youros or claude"),
    since: Optional[datetime] = Query(None, description="Not older than this"),
    until: Optional[datetime] = Query(None, description="Older than this"),
):
    """Find past conversations by what was said in them."""
    from routers.transcripts import find_conversations

    return {"hits": await asyncio.to_thread(find_conversations, q, limit, app, since, until), "query": q}
