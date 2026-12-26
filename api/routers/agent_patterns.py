"""Agent patterns router.

Exposes the pattern analyzer to the Template Insights section in the UI.
Includes read-only analysis endpoints plus proven template management.
All synchronous analyzer calls run off the event loop via asyncio.to_thread
behind a shared module-level asyncio.Lock so concurrent mounts coalesce.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional, TypeVar

from fastapi import APIRouter, HTTPException

from services import agent_patterns

router = APIRouter(tags=["agent-patterns"])

T = TypeVar("T")

_patterns_lock: Optional[asyncio.Lock] = asyncio.Lock()
_patterns_lock_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_patterns_lock() -> asyncio.Lock:
    """Return an asyncio.Lock bound to the current running event loop."""
    global _patterns_lock, _patterns_lock_loop
    loop = asyncio.get_running_loop()
    if _patterns_lock is None or _patterns_lock_loop is not loop:
        _patterns_lock = asyncio.Lock()
        _patterns_lock_loop = loop
    return _patterns_lock


async def _run_coalesced(fn: Callable[..., T], *args: Any) -> T:
    async with _get_patterns_lock():
        return await asyncio.to_thread(fn, *args)


@router.get("/agent-patterns/recommendations")
async def get_recommendations():
    """Return the actionable recommendations, grouped client-side by severity."""
    recs = await _run_coalesced(agent_patterns.recommendations)
    return {"recommendations": recs}


@router.get("/agent-patterns/template-stats")
async def get_template_stats():
    """Return per-template aggregate stats (success rate, median duration, etc)."""
    stats = await _run_coalesced(agent_patterns.template_stats)
    return {"stats": stats}


@router.get("/agent-patterns/runs")
async def get_runs(limit: int = 100, offset: int = 0):
    """Return analyzed runs (latest first), paginated."""
    if limit < 1:
        limit = 1
    if limit > 500:
        limit = 500
    if offset < 0:
        offset = 0
    all_runs = await _run_coalesced(agent_patterns.analyze_runs)
    sliced = all_runs[offset: offset + limit]
    return {
        "runs": sliced,
        "total": len(all_runs),
        "limit": limit,
        "offset": offset,
    }


@router.get("/agent-patterns/proven")
async def get_proven_templates():
    """Return all proven (high-confidence) templates."""
    proven = await _run_coalesced(agent_patterns.proven_templates)
    return {"proven": proven}


@router.post("/agent-patterns/promote/{template_name}")
async def promote_template(template_name: str):
    """Promote a template to proven status.

    The template must exist in the stats with >= 2 runs and >= 75%
    success rate. Returns the promoted entry on success.
    """
    entry = await _run_coalesced(agent_patterns.promote_template, template_name)
    if entry is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Template '{template_name}' was not found or does not qualify. "
                "It needs at least 2 runs and 75% or higher success rate."
            ),
        )
    return {"promoted": entry}


@router.get("/agent-patterns/adjustments")
async def get_suggested_adjustments():
    """Return suggested adjustments for templates that keep failing."""
    adjustments = await _run_coalesced(agent_patterns.suggested_adjustments)
    return {"adjustments": adjustments}
