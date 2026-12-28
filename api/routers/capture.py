"""HTTP endpoints for Voice-First Quick Capture and Context Capture.

Mounted at ``prefix="/api"`` by ``api/main.py`` to serve:
  - ``POST /api/capture/classify`` : zero-side-effect deterministic classification
  - ``POST /api/capture/commit``   : commit as task, reminder, or memory bullet
  - ``POST /api/capture/context``  : classify/match repo for desktop context or handoff
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import services.reminders as reminders_svc
import services.secret_scanner as secret_scanner
import services.user_memory_store as memory_store
from routers import projects as projects_router
from services.capture_classifier import (
    classify_capture,
    match_repo,
    parse_reminder_phrase,
)
from services.ostk import OstkError, ostk
from services.settings_store import settings_store
from services.task_labeling import extract_task_id, schedule_auto_labels
from services.task_source_store import task_source_store

router = APIRouter(prefix="/capture", tags=["capture"])

_VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}
_MAX_TITLE_LEN = 120


class CaptureClassifyRequest(BaseModel):
    text: str
    url: Optional[str] = None
    app_name: Optional[str] = None
    window_title: Optional[str] = None
    time_zone: Optional[str] = None
    repo_path: Optional[str] = None


class CaptureCommitRequest(BaseModel):
    kind: Literal["task", "reminder", "memory"]
    text: str
    title: Optional[str] = None
    priority: Optional[str] = None
    section: Optional[str] = None
    fire_at_utc: Optional[str] = None
    repo_path: Optional[str] = None
    source: str = "quick_capture"
    source_ref: Optional[str] = None
    time_zone: Optional[str] = None


class CaptureContextRequest(BaseModel):
    text: str
    url: Optional[str] = None
    app_name: Optional[str] = None
    window_title: Optional[str] = None
    repo_path: Optional[str] = None
    auto_commit: bool = False
    time_zone: Optional[str] = None


async def _discover_repos() -> list[dict]:
    """Return discovered local git repositories via the projects router helper."""
    try:
        payload = await projects_router.list_git_repos()
        repos = payload.get("repos") if isinstance(payload, dict) else []
        return repos if isinstance(repos, list) else []
    except Exception:
        return []


def _resolve_timezone(explicit_tz: Optional[str] = None) -> str:
    candidate = (explicit_tz or "").strip()
    if not candidate:
        try:
            candidate = str(
                settings_store.get("time_zone")
                or settings_store.get("timezone")
                or "UTC"
            ).strip()
        except Exception:
            candidate = "UTC"
    try:
        ZoneInfo(candidate)
        return candidate
    except Exception:
        return "UTC"


def _normalize_section(raw_section: Optional[str]) -> str:
    cleaned = re.sub(r"\s+", " ", (raw_section or "").lstrip("#").strip())
    return cleaned or "Facts"


def _validate_approved_repo(raw_repo_path: str, repos: list[dict]) -> dict:
    """Ensure raw_repo_path matches one of the discovered local repositories."""
    if "\x00" in raw_repo_path:
        raise HTTPException(status_code=400, detail="Invalid repository path.")
    try:
        target = Path(raw_repo_path).expanduser().resolve()
    except (OSError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid repository path.")

    for repo in repos:
        rpath = repo.get("path")
        if not rpath:
            continue
        try:
            if Path(str(rpath)).expanduser().resolve() == target:
                return repo
        except (OSError, ValueError):
            continue

    raise HTTPException(
        status_code=400,
        detail="Repository path is not an approved local repository.",
    )


def _redact_optional(value: Optional[str]) -> tuple[Optional[str], bool]:
    if value is None:
        return None, False
    stripped = value.strip()
    if not stripped:
        return None, False
    redacted = secret_scanner.redact_secrets(stripped)
    return redacted, (redacted != stripped)


def _fit_task_title(title: str) -> str:
    collapsed = re.sub(r"\s+", " ", title).strip()
    if len(collapsed) <= _MAX_TITLE_LEN:
        return collapsed
    return collapsed[: _MAX_TITLE_LEN - 3].rstrip() + "..."


@router.post("/classify")
async def post_capture_classify(body: CaptureClassifyRequest):
    """Classify capture text deterministically with zero side effects."""
    if not (body.text or "").strip():
        raise HTTPException(status_code=400, detail="Capture text cannot be empty.")

    repos = await _discover_repos()
    approved: Optional[dict] = None
    if body.repo_path and body.repo_path.strip():
        approved = _validate_approved_repo(body.repo_path.strip(), repos)

    tz = _resolve_timezone(body.time_zone)
    proposal = classify_capture(
        body.text,
        repos=repos,
        url=body.url,
        app_name=body.app_name,
        window_title=body.window_title,
        tz=tz,
    )
    if approved is not None:
        proposal["repo_path"] = str(approved["path"])
        proposal["repo_name"] = str(approved["name"])
    return proposal


@router.post("/commit")
async def post_capture_commit(body: CaptureCommitRequest):
    """Commit a quick-capture item as a task, reminder, or memory bullet."""
    raw_text = (body.text or "").strip()
    raw_title = (body.title or "").strip()
    if not raw_text and not raw_title:
        raise HTTPException(status_code=400, detail="Capture text cannot be empty.")

    clean_text, text_redacted = _redact_optional(raw_text)
    clean_title, title_redacted = _redact_optional(raw_title) if raw_title else (None, False)
    clean_source_ref, ref_redacted = _redact_optional(body.source_ref)
    redacted_secrets = text_redacted or title_redacted or ref_redacted

    if body.kind == "task":
        priority = (body.priority or "P2").strip().upper()
        if priority not in _VALID_PRIORITIES:
            raise HTTPException(
                status_code=400,
                detail="Priority must be one of P0, P1, P2, or P3.",
            )

        matched_repo_path: Optional[str] = None
        matched_repo_name: Optional[str] = None
        if body.repo_path and body.repo_path.strip():
            repos = await _discover_repos()
            approved = _validate_approved_repo(body.repo_path.strip(), repos)
            matched_repo_path = str(approved["path"])
            matched_repo_name = str(approved["name"])

        base_title = clean_title or clean_text or ""
        task_title = _fit_task_title(base_title)
        desc_parts: list[str] = []
        if clean_text and clean_text != task_title:
            desc_parts.append(clean_text)
        if matched_repo_name and matched_repo_path:
            desc_parts.append(f"Repo: {matched_repo_name} ({matched_repo_path})")
        description = "\n\n".join(desc_parts)

        try:
            add_kwargs: dict = {"priority": priority, "description": description}
            if matched_repo_path:
                add_kwargs["repo_path"] = matched_repo_path
            result = await ostk.add_task(
                task_title,
                **add_kwargs,
            )
        except OstkError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        task_id = extract_task_id(result)
        source_val = (body.source or "quick_capture").strip() or "quick_capture"
        if task_id:
            try:
                task_source_store.set_source(task_id, source_val, clean_source_ref)
            except Exception:
                pass
            try:
                schedule_auto_labels(task_id, task_title, description)
            except Exception:
                pass

        return {
            "ok": True,
            "kind": "task",
            "task_id": task_id,
            "title": task_title,
            "priority": priority,
            "repo_path": matched_repo_path,
            "repo_name": matched_repo_name,
            "source": source_val,
            "source_ref": clean_source_ref,
            "result": result,
            "redacted_secrets": redacted_secrets,
        }

    if body.kind == "reminder":
        tz = _resolve_timezone(body.time_zone)
        channel = "default"
        if body.fire_at_utc and body.fire_at_utc.strip():
            raw_fire = body.fire_at_utc.strip()
            if raw_fire.endswith("Z"):
                raw_fire = raw_fire[:-1] + "+00:00"
            try:
                fire_dt = datetime.fromisoformat(raw_fire)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="Could not understand that reminder time. Please enter a valid date and time.",
                )
            if fire_dt.tzinfo is None:
                fire_dt = fire_dt.replace(tzinfo=timezone.utc)
            else:
                fire_dt = fire_dt.astimezone(timezone.utc)
            reminder_text = re.sub(r"\s+", " ", (clean_title or clean_text or "")).strip()
        else:
            parsed = parse_reminder_phrase(clean_text or clean_title or "", tz=tz)
            if not parsed["has_time"] or parsed["fire_at_utc"] is None:
                raise HTTPException(
                    status_code=400,
                    detail="Please include a time for this reminder, such as 'at 3pm' or 'tomorrow morning'.",
                )
            fire_dt = parsed["fire_at_utc"]
            reminder_text = re.sub(
                r"\s+",
                " ",
                (clean_title or parsed["title"] or clean_text or ""),
            ).strip()
            channel = parsed.get("channel", "default")

        if not reminder_text:
            raise HTTPException(status_code=400, detail="Reminder text cannot be empty.")

        reminder_row = reminders_svc.create_reminder(
            text=reminder_text,
            fire_at_utc=fire_dt,
            time_zone=tz,
            channel=channel,
        )
        return {
            "ok": True,
            "kind": "reminder",
            "reminder": reminder_row,
            "title": reminder_row["text"],
            "fire_at_utc": reminder_row["fire_at_utc"],
            "redacted_secrets": redacted_secrets,
        }

    # body.kind == "memory"
    section = _normalize_section(body.section)
    bullet_text = re.sub(r"\s+", " ", (clean_title or clean_text or "")).strip()
    if not bullet_text:
        raise HTTPException(status_code=400, detail="Memory bullet text cannot be empty.")

    memory_store.append_bullet(section, bullet_text)
    return {
        "ok": True,
        "kind": "memory",
        "section": section,
        "text": bullet_text,
        "title": bullet_text,
        "redacted_secrets": redacted_secrets,
    }


@router.post("/context")
async def post_capture_context(body: CaptureContextRequest):
    """Classify desktop/browser context, match a discovered repo, and optionally commit as a handoff task."""
    raw_text = (body.text or "").strip()
    if not raw_text:
        raise HTTPException(status_code=400, detail="Capture text cannot be empty.")

    repos = await _discover_repos()
    approved_repo: Optional[dict] = None
    if body.repo_path and body.repo_path.strip():
        approved_repo = _validate_approved_repo(body.repo_path.strip(), repos)

    tz = _resolve_timezone(body.time_zone)
    proposal = classify_capture(
        raw_text,
        repos=repos,
        url=body.url,
        app_name=body.app_name,
        window_title=body.window_title,
        tz=tz,
    )

    if approved_repo is not None:
        proposal["repo_path"] = str(approved_repo["path"])
        proposal["repo_name"] = str(approved_repo["name"])
    elif not proposal.get("repo_path"):
        rpath, rname = match_repo(
            proposal["title"],
            repos,
            url=body.url,
            app_name=body.app_name,
            window_title=body.window_title,
            fallback_to_active=True,
        )
        proposal["repo_path"] = rpath
        proposal["repo_name"] = rname

    if not body.auto_commit:
        return {
            "preview": proposal,
            "committed": False,
        }

    clean_text, _ = _redact_optional(raw_text)
    clean_url, _ = _redact_optional(body.url)
    clean_app, _ = _redact_optional(body.app_name)
    clean_window, _ = _redact_optional(body.window_title)

    task_title = _fit_task_title(proposal["title"])
    priority = proposal.get("priority") or "P2"

    context_lines: list[str] = []
    if clean_text and clean_text != task_title:
        context_lines.append(clean_text)
    if clean_url:
        context_lines.append(f"URL: {clean_url}")
    if clean_app:
        context_lines.append(f"App: {clean_app}")
    if clean_window:
        context_lines.append(f"Window: {clean_window}")
    if proposal.get("repo_name") and proposal.get("repo_path"):
        context_lines.append(f"Repo: {proposal['repo_name']} ({proposal['repo_path']})")
    description = "\n".join(context_lines)

    source_ref: Optional[str] = clean_url
    if not source_ref and (clean_app or clean_window):
        source_ref = ": ".join(part for part in (clean_app, clean_window) if part)

    try:
        ctx_add_kwargs: dict = {"priority": priority, "description": description}
        if proposal.get("repo_path"):
            ctx_add_kwargs["repo_path"] = str(proposal["repo_path"])
        result = await ostk.add_task(
            task_title,
            **ctx_add_kwargs,
        )
    except OstkError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    task_id = extract_task_id(result)
    if task_id:
        try:
            task_source_store.set_source(task_id, "handoff", source_ref)
        except Exception:
            pass
        try:
            schedule_auto_labels(task_id, task_title, description)
        except Exception:
            pass

    return {
        "preview": proposal,
        "committed": True,
        "task_id": task_id,
        "source": "handoff",
        "source_ref": source_ref,
        "repo_path": proposal.get("repo_path"),
        "repo_name": proposal.get("repo_name"),
        "result": result,
        "redacted_secrets": proposal["redacted_secrets"],
    }
