"""Decisions router.

GET  /api/decisions           list active project decisions (pinned first, newest first)
GET  /api/decisions/ledger    full ledger (active, superseded, retired, counts, mirror_path)
GET  /api/decisions/cli-links status of managed external CLI instruction file links
POST /api/decisions/cli-links link or unlink a managed instruction block in CLAUDE.md/AGENTS.md/GEMINI.md
POST /api/decisions           record or supersede a project decision
POST /api/decisions/retire    retire a project decision by topic key
POST /api/decisions/pin       toggle pin status on an active project decision
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import decisions_store, team_sync

router = APIRouter(tags=["decisions"])


class CliLinkRequest(BaseModel):
    target: Literal["CLAUDE.md", "AGENTS.md", "GEMINI.md"]
    action: Literal["link", "unlink"]
    expected_repo_root: Optional[str] = None


class DecisionCreate(BaseModel):
    key: str
    value: str
    reason: str = ""
    visibility: Optional[str] = None
    pinned: Optional[bool] = None
    source_provider: Optional[str] = None
    session_id: Optional[str] = None
    expected_current_id: Optional[str] = None
    expected_repo_root: Optional[str] = None
    expect_absent: bool = False


class DecisionRetire(BaseModel):
    key: str
    visibility: Optional[str] = None
    source_provider: Optional[str] = None
    session_id: Optional[str] = None
    expected_current_id: Optional[str] = None
    expected_repo_root: Optional[str] = None


class DecisionUndo(BaseModel):
    key: str
    expected_current_id: str
    previous_entry: Optional[dict] = None
    expected_repo_root: Optional[str] = None


class DecisionPin(BaseModel):
    key: str
    pinned: bool


def _check_expected_repo_root(expected_repo_root: Optional[str], actual_repo_root: Path) -> None:
    if not expected_repo_root:
        return
    try:
        expected_resolved = str(Path(expected_repo_root).expanduser().resolve())
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Active project changed") from exc
    if str(actual_repo_root.resolve()) != expected_resolved:
        raise HTTPException(status_code=409, detail="Active project changed")


def _maybe_trigger_team_sync(
    visibility: Optional[str] = None,
    *,
    had_previous: bool = False,
    previous_visibility: Optional[str] = None,
    repo_root: Optional[Path] = None,
) -> None:
    cfg = team_sync.load_config()
    if not cfg or not cfg.auto_sync:
        return
    effective_vis = team_sync.resolve_visibility(
        {"visibility": visibility} if visibility is not None else {},
        "decisions",
        cfg,
    )
    was_shared = False
    if had_previous:
        prev_eff = team_sync.resolve_visibility(
            {"visibility": previous_visibility} if previous_visibility is not None else {},
            "decisions",
            cfg,
        )
        was_shared = prev_eff == "shared"
    if effective_vis == "shared" or was_shared:
        target_repo = repo_root if repo_root is not None else decisions_store.resolve_repo_root()
        asyncio.ensure_future(asyncio.to_thread(team_sync.sync_outbound, cfg, target_repo))


@router.get("/decisions")
async def list_decisions():
    """Return active project decisions, pinned first then newest first."""
    decisions = await asyncio.to_thread(decisions_store.list_project_decisions)
    return {"decisions": decisions, "count": len(decisions)}


@router.get("/decisions/ledger")
async def get_decisions_ledger():
    """Return full newest-wins decisions ledger including history and mirror path."""
    resolved = await asyncio.to_thread(decisions_store.resolve_decisions)
    return {
        "active": resolved["active"],
        "superseded": resolved["superseded"],
        "retired": resolved["retired"],
        "active_count": resolved["active_count"],
        "superseded_count": resolved["superseded_count"],
        "retired_count": resolved["retired_count"],
        "history_count": resolved["history_count"],
        "mirror_path": resolved["mirror_path"],
        "display_mirror_path": resolved.get("display_mirror_path", resolved["mirror_path"]),
        "is_portable": resolved.get("is_portable", False),
    }


@router.get("/decisions/cli-links")
async def get_decisions_cli_links():
    """Return managed CLI instruction file link status for CLAUDE.md, AGENTS.md, and GEMINI.md."""
    return await asyncio.to_thread(decisions_store.get_cli_links_status)


@router.post("/decisions/cli-links")
async def update_decisions_cli_link(body: CliLinkRequest):
    """Link or unlink a portable managed instruction block in a repo CLI instruction file."""
    repo_root = decisions_store.resolve_repo_root()
    _check_expected_repo_root(body.expected_repo_root, repo_root)
    try:
        return await asyncio.to_thread(
            decisions_store.update_cli_link,
            body.target,
            body.action,
            repo_root=repo_root,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/decisions")
async def create_decision(body: DecisionCreate):
    """Record or supersede a project decision in the canonical ledger."""
    if not decisions_store.normalize_key(body.key):
        raise HTTPException(
            status_code=422,
            detail="Decision key must contain at least one letter or number.",
        )
    if not (body.value or "").strip():
        raise HTTPException(
            status_code=422,
            detail="Decision value is required.",
        )
    repo_root = decisions_store.resolve_repo_root()
    _check_expected_repo_root(body.expected_repo_root, repo_root)
    try:
        saved = await asyncio.to_thread(
            decisions_store.record_decision,
            body.key,
            body.value,
            body.reason,
            visibility=body.visibility,
            pinned=body.pinned,
            source_provider=body.source_provider,
            session_id=body.session_id,
            repo_root=repo_root,
            expected_current_id=body.expected_current_id,
            expect_absent=body.expect_absent,
        )
    except decisions_store.DecisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    record = saved["decision"]
    _maybe_trigger_team_sync(
        record.get("visibility"),
        had_previous=bool(saved.get("superseded_previous")),
        previous_visibility=saved.get("previous_visibility"),
        repo_root=repo_root,
    )
    summary = f"Recorded decision {record['key']} = {record['value']}"
    return {
        "ok": True,
        "result": summary,
        "decision": record,
        "superseded_previous": saved["superseded_previous"],
        "previous_value": saved["previous_value"],
        "previous_entry": saved.get("previous_entry"),
    }


@router.post("/decisions/retire")
async def retire_decision(body: DecisionRetire):
    """Retire a project decision by topic key."""
    if not decisions_store.normalize_key(body.key):
        raise HTTPException(
            status_code=422,
            detail="Decision key must contain at least one letter or number.",
        )
    repo_root = decisions_store.resolve_repo_root()
    _check_expected_repo_root(body.expected_repo_root, repo_root)
    try:
        res = await asyncio.to_thread(
            decisions_store.retire_decision,
            body.key,
            visibility=body.visibility,
            source_provider=body.source_provider,
            session_id=body.session_id,
            repo_root=repo_root,
            expected_current_id=body.expected_current_id,
        )
    except decisions_store.DecisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _maybe_trigger_team_sync(
        res.get("visibility"),
        had_previous=bool(res.get("had_previous_active")),
        previous_visibility=res.get("previous_visibility"),
        repo_root=repo_root,
    )
    return {
        "ok": True,
        "retired_key": res["retired_key"],
        "retired_id": res.get("retired_id"),
        "previous_entry": res.get("previous_entry"),
        "active_count": res["active_count"],
        "history_count": res["history_count"],
    }


@router.post("/decisions/undo")
async def undo_decision_endpoint(body: DecisionUndo):
    """Undo the most recent decision save, supersede, or retirement."""
    if not decisions_store.normalize_key(body.key):
        raise HTTPException(
            status_code=422,
            detail="Decision key must contain at least one letter or number.",
        )
    repo_root = decisions_store.resolve_repo_root()
    _check_expected_repo_root(body.expected_repo_root, repo_root)
    try:
        res = await asyncio.to_thread(
            decisions_store.undo_decision,
            body.key,
            expected_current_id=body.expected_current_id,
            previous_entry=body.previous_entry,
            repo_root=repo_root,
        )
    except decisions_store.DecisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _maybe_trigger_team_sync(
        res.get("visibility"),
        had_previous=True,
        previous_visibility=res.get("previous_visibility"),
        repo_root=repo_root,
    )
    return {
        "ok": True,
        "undone_key": res["undone_key"],
        "restored": res["restored"],
        "active_count": res["active_count"],
        "history_count": res["history_count"],
    }


@router.post("/decisions/pin")
async def pin_decision_endpoint(body: DecisionPin):
    """Toggle pin state on an active project decision."""
    norm_key = decisions_store.normalize_key(body.key)
    if not norm_key:
        raise HTTPException(
            status_code=422,
            detail="Decision key must contain at least one letter or number.",
        )
    repo_root = decisions_store.resolve_repo_root()
    try:
        updated = await asyncio.to_thread(
            decisions_store.toggle_pin_decision,
            body.key,
            body.pinned,
            repo_root=repo_root,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    toggled_vis = next(
        (d.get("visibility") for d in updated["active"] if d.get("normalized_key") == norm_key),
        None,
    )
    _maybe_trigger_team_sync(toggled_vis, repo_root=repo_root)
    return {
        "ok": True,
        "active": updated["active"],
        "active_count": updated["active_count"],
        "history_count": updated["history_count"],
    }
