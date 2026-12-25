"""HTTP endpoints for importing notes, memories, and plans from local AI tools.

Mounted at ``prefix="/api"`` by ``api/main.py`` to serve:
  - ``GET  /api/import/sources``
  - ``GET  /api/import/preview/{source}``
  - ``POST /api/import/apply``
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from services import ai_tool_importer

router = APIRouter(prefix="/import", tags=["import"])


class CustomUploadPayload(BaseModel):
    title: str = "Imported Note"
    content: str
    destination: Literal["specs", "memory", "rules"] = "specs"


class ImportApplyRequest(BaseModel):
    source: str
    item_ids: list[str] = Field(default_factory=list)
    custom_upload: Optional[CustomUploadPayload] = None


@router.get("/sources")
async def get_import_sources():
    """Return available local AI tool import sources and item counts."""
    return {"sources": ai_tool_importer.list_import_sources()}


@router.get("/preview/{source}")
async def get_import_preview(source: str):
    """Preview non-secret importable items for a single local AI tool source."""
    try:
        return ai_tool_importer.preview_import(source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/apply")
async def post_import_apply(body: ImportApplyRequest):
    """Import selected allowlisted items and optional custom upload safely."""
    custom_dict = body.custom_upload.model_dump() if body.custom_upload is not None else None
    try:
        return ai_tool_importer.apply_import(
            body.source,
            body.item_ids,
            custom_upload=custom_dict,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
