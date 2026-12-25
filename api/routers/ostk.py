from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, field_validator
from services import ostk_context_pages, recent_deletes
from services.app_paths import (
    get_app_assets_dir,
    get_custom_verbs_path,
    is_bundled_app,
)

router = APIRouter(tags=["ostk"])

_VERB_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")

_DEFAULT_VERBS_FILE = get_custom_verbs_path()
_VERBS_FILE = _DEFAULT_VERBS_FILE


def _effective_verbs_path() -> Path:
    """Return monkeypatched _VERBS_FILE in tests, otherwise bundle-aware path."""
    if _VERBS_FILE != _DEFAULT_VERBS_FILE:
        return Path(_VERBS_FILE)
    return get_custom_verbs_path()


def _parse_verbs_file(path: Path) -> list[dict]:
    verbs: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            verbs.append(json.loads(line))
    return verbs


def _read_verbs() -> list[dict]:
    target = _effective_verbs_path()
    if target.exists():
        return _parse_verbs_file(target)

    if _VERBS_FILE == _DEFAULT_VERBS_FILE and is_bundled_app():
        bundled_seed = get_app_assets_dir() / "config" / "custom_verbs.jsonl"
        if bundled_seed.is_file():
            return _parse_verbs_file(bundled_seed)
    return []


def _write_verbs(verbs: list[dict]) -> None:
    target = _effective_verbs_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "\n".join(json.dumps(v) for v in verbs) + ("\n" if verbs else ""),
        encoding="utf-8",
    )


class VerbCreate(BaseModel):
    name: str
    description: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if not _VERB_NAME_RE.match(v):
            raise ValueError("name must match ^[a-zA-Z][a-zA-Z0-9_-]*$")
        return v


@router.post("/ostk/language/verb")
@router.post("/ostk/verbs")
def register_verb(body: VerbCreate):
    verbs = _read_verbs()
    verbs.append({"name": body.name, "description": body.description})
    _write_verbs(verbs)
    return {"verb": body.name, "status": "registered"}


@router.get("/ostk/language/verbs")
@router.get("/ostk/verbs")
def list_verbs():
    return {"verbs": _read_verbs()}


@router.delete("/ostk/language/verb/{name}")
def delete_verb(name: str):
    verbs = _read_verbs()
    filtered = [v for v in verbs if v["name"] != name]
    if len(filtered) == len(verbs):
        raise HTTPException(status_code=404, detail=f"verb '{name}' not found")
    _write_verbs(filtered)
    recent_deletes.record_id(f"verb:{name}")
    return {"verb": name, "status": "removed"}


class ContextPageStoreRequest(BaseModel):
    name: str
    content: str
    owner: str | None = None


class ContextPagePinRequest(BaseModel):
    unpin: bool = False


@router.get("/ostk/context-pages")
async def get_ostk_context_pages():
    return await ostk_context_pages.list_context_pages()


@router.post("/ostk/context-pages")
async def post_ostk_context_page(body: ContextPageStoreRequest):
    try:
        return await ostk_context_pages.store_context_page(
            body.name,
            body.content,
            owner=body.owner,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ostk/context-pages/{name}/pin")
async def pin_ostk_context_page(
    name: str,
    body: ContextPagePinRequest | None = Body(default=None),
):
    try:
        return await ostk_context_pages.pin_context_page(
            name,
            unpin=bool(body.unpin) if body is not None else False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ostk/context-pages/{name}/restore")
async def restore_ostk_context_page(name: str):
    try:
        return await ostk_context_pages.restore_context_page(name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
