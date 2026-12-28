from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, field_validator
from services import ostk_context_pages, recent_deletes
from services.app_paths import get_app_assets_dir, is_bundled_app
from services.atomic_io import atomic_write_text
from services.youros_paths import youros_home

router = APIRouter(tags=["ostk"])

_VERB_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")

_VERBS_LOCK = threading.RLock()
_INITIAL_VERBS_FILE = youros_home() / "custom_verbs.jsonl"
_DEFAULT_VERBS_FILE = _INITIAL_VERBS_FILE
_VERBS_FILE: Path = _INITIAL_VERBS_FILE
_LEGACY_VERBS_FILE: Path | None = None
_migrated_verb_pairs: set[tuple[str, str]] = set()


def _verbs_file() -> Path:
    """Resolve the active custom verbs store path under ``youros_home()``."""
    if _VERBS_FILE != _INITIAL_VERBS_FILE:
        return Path(_VERBS_FILE)
    return youros_home() / "custom_verbs.jsonl"


def _legacy_verbs_file() -> Path:
    if _LEGACY_VERBS_FILE is not None:
        return Path(_LEGACY_VERBS_FILE)
    import config

    return Path(config.PROJECT_ROOT) / "config" / "custom_verbs.jsonl"


def _parse_verbs_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    verbs: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        name = parsed.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        verbs.append(parsed)
    return verbs


def _serialize_verbs(verbs: list[dict]) -> str:
    return "\n".join(json.dumps(v) for v in verbs) + ("\n" if verbs else "")


def _ensure_legacy_verbs_merged(target: Path) -> None:
    """Idempotently merge legacy ``<repo>/config/custom_verbs.jsonl`` into ``target``.

    Deduplicates by verb ``name`` with ``youros_home()`` entries winning over
    legacy repo entries, persists atomically, and leaves the legacy file intact.
    """
    legacy = _legacy_verbs_file()
    pair_key = (str(target), str(legacy))
    if pair_key in _migrated_verb_pairs:
        return
    try:
        if not legacy.exists() or legacy.resolve() == target.resolve():
            _migrated_verb_pairs.add(pair_key)
            return
    except OSError:
        return

    legacy_verbs = _parse_verbs_jsonl(legacy)
    home_verbs = _parse_verbs_jsonl(target)
    if not legacy_verbs:
        _migrated_verb_pairs.add(pair_key)
        return

    home_by_name: dict[str, dict] = {v["name"]: v for v in home_verbs}
    merged_by_name: dict[str, dict] = {}
    for v in legacy_verbs:
        v_name = v["name"]
        if v_name in home_by_name:
            merged_by_name[v_name] = home_by_name[v_name]
        elif v_name not in merged_by_name:
            merged_by_name[v_name] = v
    for v_name, v in home_by_name.items():
        merged_by_name[v_name] = v

    merged = list(merged_by_name.values())
    atomic_write_text(target, _serialize_verbs(merged))
    _migrated_verb_pairs.add(pair_key)


def _read_verbs() -> list[dict]:
    with _VERBS_LOCK:
        target = _verbs_file()
        if not is_bundled_app():
            _ensure_legacy_verbs_merged(target)
        if target.exists():
            return _parse_verbs_jsonl(target)
        if _VERBS_FILE == _INITIAL_VERBS_FILE and is_bundled_app():
            bundled_seed = get_app_assets_dir() / "config" / "custom_verbs.jsonl"
            if bundled_seed.is_file():
                return _parse_verbs_jsonl(bundled_seed)
        return []


def _write_verbs(verbs: list[dict]) -> None:
    with _VERBS_LOCK:
        target = _verbs_file()
        atomic_write_text(target, _serialize_verbs(verbs))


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
    with _VERBS_LOCK:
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
    with _VERBS_LOCK:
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
