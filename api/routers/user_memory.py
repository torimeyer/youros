"""User MEMORY.md HTTP endpoints.

GET /api/memory         : return current user memory file contents as a string.
PUT /api/memory         : replace the entire file (used by Settings editor).
POST /api/memory/bullet : atomically append a single redacted bullet under a section.

These routes co-exist with the existing agent-memory router
(api/routers/memory.py) which owns /api/memory/{agent_name} paths.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import services.secret_scanner as secret_scanner
import services.user_memory_store as store

router = APIRouter(prefix="/api", tags=["user-memory"])


class UserMemoryPayload(BaseModel):
    content: str


class UserMemoryBulletPayload(BaseModel):
    section: str = "Facts"
    text: str


def _normalize_section(raw_section: str | None) -> str:
    cleaned = re.sub(r"\s+", " ", (raw_section or "").lstrip("#").strip())
    return cleaned or "Facts"


@router.get("/memory")
async def get_user_memory():
    """Return the current user memory file as plain text."""
    content = store.read()
    return {"content": content}


@router.put("/memory")
async def put_user_memory(body: UserMemoryPayload):
    """Replace the entire user memory file."""
    store.replace_all(body.content)
    return {"ok": True}


@router.post("/memory/bullet")
async def post_user_memory_bullet(body: UserMemoryBulletPayload):
    """Atomically append a single bullet to MEMORY.md after redacting secrets."""
    raw_text = (body.text or "").strip()
    if not raw_text:
        raise HTTPException(
            status_code=400,
            detail="Memory bullet text cannot be empty.",
        )

    redacted = secret_scanner.redact_secrets(raw_text)
    redacted_secrets = redacted != raw_text
    clean_text = re.sub(r"\s+", " ", redacted).strip()
    if not clean_text:
        raise HTTPException(
            status_code=400,
            detail="Memory bullet text cannot be empty.",
        )

    section = _normalize_section(body.section)
    store.append_bullet(section, clean_text)
    return {
        "ok": True,
        "section": section,
        "text": clean_text,
        "redacted_secrets": redacted_secrets,
    }
