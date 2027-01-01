import asyncio
import contextlib
import copy
from datetime import datetime, timezone
import hmac
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

import config
from models.schemas import SpecDraft, SpecPromote, SpecDecompose
from services import ostk as ostk_module
from services import engine_lifecycle, native_approval, ostk_handoff, run_limits, workflows as workflows_service
from services.atomic_io import atomic_write_text
from services.ostk import ostk, OstkError, OstkService, SpecIdConflictError
from services.plan_workflow_templates import (
    ALLOWED_STEP_FIELDS,
    PlanWorkflowValidationError,
    get_plan_workflow_template,
    suggest_workflow_for_spec,
    validate_plan_workflow_payload,
)
from services.remote_access import (
    is_remote_request,
    redact_plan_payload_for_remote,
    remote_permission,
)
from services.repo_identity import (
    RepoIdentity,
    canonicalize_repo_path,
    is_git_repo,
    resolve_repo_identity,
    validate_authorized_repo,
)
from services.settings_store import get_spec_completion_policy
from services.spec_audit import audit_all_specs, compute_shipped, compute_husk_status
from services.spec_commit_scanner import discover_outside_work_async
from services.spec_mutations import (
    SpecRevisionConflictError,
    apply_criteria_updates,
    edit_spec_text,
    mutate_spec_locked,
    parse_acceptance_criteria,
    read_frontmatter_value,
    read_spec_revision,
    upsert_frontmatter_key,
)
from services import start_records
from services.spec_receipts import (
    build_private_delivery_report,
    compute_delivery_state,
    compute_next_step,
    effective_human_commit_links,
    format_private_delivery_report_markdown,
    has_newer_commit_after_review_finding,
    inspect_plan_start_state,
    list_human_commit_links,
    list_receipts,
    list_reported_test_notes,
    receipts_damaged,
    record_human_commit_link,
    record_receipt,
    record_reported_test_note,
    scrub_private_report_text,
)
from services.spec_report_tokens import (
    _hash_token,
    _parse_utc as _parse_token_utc,
    _read_records as _read_token_records,
    _resolve_store_path as _resolve_token_store_path,
    list_active_tokens,
    mint_handoff_token,
    revoke_handoff_token,
    verify_handoff_token,
)
from services.task_source_store import task_source_store
from services.task_visibility import (
    count_plan_linked_tasks,
    resolve_plan_linked_task_ids,
)
from services.tracing import trace_event
from services.youros_paths import youros_home

_ORIG_LIST_RECEIPTS = list_receipts
_ORIG_LIST_ACTIVE_TOKENS = list_active_tokens

logger = logging.getLogger(__name__)

router = APIRouter(tags=["specs"])


def _effective_repo_root() -> Path:
    """Return the active repository root (falling back to config.PROJECT_ROOT)."""
    return ostk_module.get_effective_root()


def _resolve_origin_plan_id_for_spec(
    spec_path: str, spec_text: Optional[str] = None
) -> Optional[str]:
    """Return the stable plan or spec ID for a spec file.

    Prefers the frontmatter ``spec_id`` (for example ``S042``) and falls back
    to the spec path when no frontmatter ID is present.
    """
    text = spec_text
    if text is None and spec_path:
        try:
            p = Path(os.path.expanduser(spec_path))
            full = p if p.is_absolute() else (_effective_repo_root() / spec_path)
            if full.is_file():
                text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = None
    if text:
        fm_id = (read_frontmatter_value(text, "spec_id") or "").strip().upper()
        if fm_id:
            return fm_id
    cleaned = (spec_path or "").strip()
    return cleaned or None


def _record_tasks_origin_plan(
    task_ids: list[str],
    origin_plan_id: Optional[str],
    repo_path: Optional[str] = None,
) -> None:
    """Persist origin_plan_id for tasks created from or linked to a spec/plan."""
    if not origin_plan_id or not task_ids:
        return
    effective_repo = repo_path or getattr(ostk, "cwd", None) or str(_effective_repo_root())
    for tid in task_ids:
        norm = str(tid or "").strip().lstrip("→")
        if norm:
            try:
                task_source_store.set_task_origin_plan(
                    norm,
                    origin_plan_id,
                    repo_path=effective_repo,
                )
            except Exception as exc:
                logger.warning(
                    "failed to persist origin_plan_id %s for task %s: %s",
                    origin_plan_id,
                    norm,
                    exc,
                )


# Model used for acceptance-criteria drafting. Haiku produces the same
# shape of output (3 short checklist items plus a 2-3 sentence "What we
# want" paragraph) as Sonnet but lands in roughly half the wall time:
# measured p50 2.3 s on Haiku 4.5 vs 4.5 s on Sonnet 4.5 for the demo
# subjects, and the tail that pushed "Improve direct LLM integration
# with myOS" to 12 s on Sonnet collapses under Haiku. AC drafting is
# pattern-shaped writing, not reasoning-heavy, so quality holds at
# Haiku pricing and speed. Kept as a module constant so tests and
# future tuning can override without touching every call site.
AC_DRAFT_MODEL = "claude-haiku-4-5"


# In-memory map: task_id -> agent_name, populated when /specs/{path}/build
# spawns per-task builder agents. Read by GET /specs/{path}/tasks so the
# Specs page can render spinners labeled with the agent doing each task
# and link to the Agents tab. This is intentionally process-local and
# best-effort: a server restart clears it, and the UI falls back to
# unassigned rows cleanly.
_task_assignments: dict[str, str] = {}

# In-memory map: spec_path -> journey_id, populated by build_spec() when
# the spec has a journey_id in its frontmatter. Used for cost attribution
# (→2534) and activity feed filtering (→2518). Process-local / best-effort.
_spec_journey_ids: dict[str, str] = {}


# In-memory map: task_id -> spec_path, populated alongside _task_assignments
# when /specs/{path}/build spawns per-task builder agents. Used by
# delete_spec() to clean up any leftover builder task rows when the spec
# file is removed, and by the per-task cleanup helper so builders that
# finish successfully remove their originating task row rather than only
# closing it. Kept as a sibling of _task_assignments so the pair stays in
# sync and the existing loose-coupling between specs.py and tasks.py is
# preserved (no agents.py changes, no cross-router imports at call time).
_spec_task_origin: dict[str, str] = {}

# In-memory map: task_id -> linked canonical repo_path for specs linked to a project.
# Used by close_spec_builder_task and _advance_spec_status_if_all_builder_tasks_closed_async
# so task closure stays pinned to the plan's repository even if the active workspace switched.
_task_repo_paths: dict[str, str] = {}

# Bounded read-only caches for fast Plans tab loading (keyed on path + mtime_ns + size).
_SPEC_FILE_META_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_SPEC_FILE_META_CACHE_MAX = 512
_SPEC_READINESS_CACHE: dict[tuple[str, int, int, str, int], tuple[bool, list[dict]]] = {}
_SPEC_READINESS_CACHE_MAX = 512
_RECEIPT_FILE_CACHE: dict[tuple[str, int, int], list[dict]] = {}
_RECEIPT_FILE_CACHE_MAX = 512
_PLAN_PREVIEW_CACHE: dict[tuple[str, int, int], tuple[str, str]] = {}
_PLAN_PREVIEW_CACHE_MAX = 2048
_TRACKED_PLAN_FILE_CACHE: dict[tuple[str, int, int], tuple[str, str]] = {}
_TRACKED_PLAN_FILE_CACHE_MAX = 512
_DISCOVERED_REPO_PLANS_CACHE: dict[tuple[int, str, str], tuple[float, list[tuple[Path, str]]]] = {}
_DISCOVERED_REPO_PLANS_TTL_S = 15.0


def _cache_put(cache: dict, key: Any, value: Any, max_size: int) -> None:
    """Insert into a bounded dict cache, evicting oldest entries when full."""
    if len(cache) >= max_size:
        # Evict oldest ~25% to keep amortized insertion O(1).
        drop_count = max(1, max_size // 4)
        for old_key in list(cache.keys())[:drop_count]:
            cache.pop(old_key, None)
    cache[key] = value


@contextlib.contextmanager
def _pinned_project_root(repo_path: Optional[str | Path]):
    """Temporarily pin ostk._PROJECT_IN_USE to a plan's linked repository."""
    if not repo_path:
        yield
        return
    cleaned = str(repo_path).strip()
    if not cleaned:
        yield
        return
    target = str(Path(cleaned).expanduser())
    token = ostk_module._PROJECT_IN_USE.set(target)
    try:
        yield
    finally:
        ostk_module._PROJECT_IN_USE.reset(token)


def _parse_allowed_files(text: str) -> list[str]:
    """Parse frontmatter allowed_files from inline comma list, JSON list, or YAML bullets."""
    raw = read_frontmatter_value(text, "allowed_files").strip()
    if raw:
        if raw.startswith("[") and raw.endswith("]"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x or "").strip()]
            except json.JSONDecodeError:
                inner = raw[1:-1]
                return [
                    part.strip().strip('"').strip("'")
                    for part in inner.split(",")
                    if part.strip().strip('"').strip("'")
                ]
        return [
            part.strip().strip('"').strip("'")
            for part in raw.split(",")
            if part.strip().strip('"').strip("'")
        ]

    lines = text.split("\n")
    if not (lines and lines[0].strip() == "---"):
        return []
    fm_end: Optional[int] = None
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            fm_end = i
            break
    if fm_end is None:
        return []
    items: list[str] = []
    in_key = False
    for line in lines[1:fm_end]:
        stripped = line.strip()
        if stripped.startswith("allowed_files:"):
            in_key = True
            continue
        if in_key:
            if stripped.startswith("- "):
                val = stripped[2:].strip().strip('"').strip("'")
                if val:
                    items.append(val)
            elif stripped:
                in_key = False
    return items


# In-memory registry: spec_path -> list of claim records.
# Each claim record: {agent: str, source: str, started_at: str, task_ids: [str]}.
# Source values: "build" | "wrapper" | "agent" | "slash" | "passive".
# Persisted to SPEC_ASSIGNMENTS_PATH on write; loaded at startup.  See →22.
_spec_claims: dict[str, list[dict]] = {}

SPEC_ASSIGNMENTS_PATH = youros_home() / "spec_assignments.json"

# Artifact registry (→2532): append-only JSONL mapping every produced
# artifact back to the spec and journey that created it. One record per
# line: {artifact_path, spec_path, journey_id, created_at}. Lives in the
# user-local data root (never the repo) alongside spec_assignments.json.
ARTIFACT_REGISTRY_PATH = youros_home() / "artifact_registry.jsonl"


def _resolve_spec_journey_id(spec_path: str) -> str:
    """Return the journey_id for a spec, from the in-memory cache first
    (populated by build_spec) and the spec's frontmatter as fallback."""
    jid = _spec_journey_ids.get(spec_path, "")
    if jid:
        return jid
    try:
        full = _effective_repo_root() / os.path.expanduser(spec_path)
        if full.exists():
            return _read_frontmatter_value(full.read_text(), "journey_id")
    except OSError:
        pass
    return ""


def record_artifact(
    artifact_path: str, spec_path: str, journey_id: Optional[str] = None
) -> dict:
    """Append one artifact record to the registry (→2532).

    journey_id resolves from the argument, then _spec_journey_ids, then the
    spec's frontmatter, so callers on the artifact-agent path do not need to
    know the journey. Best-effort on IO: a failed append is logged, and the
    record is still returned so the caller's response stays useful.
    """
    from datetime import datetime, timezone as _tz

    record = {
        "artifact_path": artifact_path,
        "spec_path": spec_path,
        "journey_id": journey_id or _resolve_spec_journey_id(spec_path) or None,
        "created_at": datetime.now(_tz.utc).isoformat(),
    }
    try:
        ARTIFACT_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        with ARTIFACT_REGISTRY_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError as exc:
        logger.warning("artifact registry append failed: %s", exc)
    return record


def _read_artifact_registry() -> list[dict]:
    """Return every artifact record, skipping blank or corrupt lines."""
    if not ARTIFACT_REGISTRY_PATH.exists():
        return []
    records: list[dict] = []
    try:
        for line in ARTIFACT_REGISTRY_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError:
        return []
    return records


def _save_assignments() -> None:
    """Atomically persist _spec_task_origin, _task_repo_paths, and _spec_claims to disk."""
    data = {
        "spec_task_origin": dict(_spec_task_origin),
        "task_repo_paths": dict(_task_repo_paths),
        "spec_claims": dict(_spec_claims),
    }
    tmp = SPEC_ASSIGNMENTS_PATH.with_suffix(".tmp")
    try:
        SPEC_ASSIGNMENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.rename(SPEC_ASSIGNMENTS_PATH)
    except Exception as exc:
        logger.warning("spec_assignments persist failed: %s", exc)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _load_assignments() -> None:
    """Load persisted assignments from disk into the in-memory maps."""
    if not SPEC_ASSIGNMENTS_PATH.exists():
        return
    try:
        data = json.loads(SPEC_ASSIGNMENTS_PATH.read_text(encoding="utf-8"))
        _spec_task_origin.update(data.get("spec_task_origin", {}))
        _task_repo_paths.update(data.get("task_repo_paths", {}))
        _spec_claims.update(data.get("spec_claims", {}))
    except Exception as exc:
        logger.warning("spec_assignments load failed: %s", exc)


def _extract_task_ids_from_spec_frontmatter(text: str) -> list[str]:
    """Return bare numeric task IDs from a spec's YAML frontmatter ``tasks:`` list.

    Handles quoted (``- "123"``), unquoted (``- 123``), and arrow-prefixed
    (``- "→123"``) entries. Returns an empty list when no frontmatter or no
    ``tasks:`` key is found.
    """
    lines = text.split("\n")
    if not (lines and lines[0].strip() == "---"):
        return []
    fm_end: Optional[int] = None
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            fm_end = i
            break
    if fm_end is None:
        return []
    task_ids: list[str] = []
    in_tasks = False
    for line in lines[1:fm_end]:
        stripped = line.strip()
        if stripped.startswith("tasks:"):
            in_tasks = True
            continue
        if in_tasks:
            m = re.match(r'^\s+-\s+"?→?(\d+)"?\s*$', line)
            if m:
                task_ids.append(m.group(1))
            elif stripped and not stripped.startswith("-"):
                in_tasks = False
    return task_ids


def _register_spec_tasks_in_origin(spec_path: str, task_ids: list[str]) -> None:
    """Populate ``_spec_task_origin`` for tasks not already registered there.

    Called from ``claim_spec`` and ``_rebuild_origin_from_spec_dirs`` so that
    specs implemented via the claim+direct-agent path (not the Build-it button)
    are visible to the auto-advance hook when their tasks later close. Existing
    entries (from ``build_spec``) are never overwritten.
    """
    for tid in task_ids:
        norm = str(tid).strip().lstrip("→")
        if norm and norm not in _spec_task_origin:
            _spec_task_origin[norm] = spec_path


def _rebuild_origin_from_spec_dirs() -> None:
    """Augment ``_spec_task_origin`` from spec and draft frontmatter at startup.

    Scans ``~/.youros/specs/`` and ``~/.youros/drafts/`` for spec files that
    carry a ``tasks:`` frontmatter field and registers any task IDs not already
    in the map. This closes the S015 gap: specs implemented via claim+direct-
    agent (not the Build-it button) never called ``build_spec``, so their
    tasks were not in ``_spec_task_origin``, and the auto-advance hook returned
    None immediately on every task close.

    Best-effort: IO errors per file are logged and skipped so a malformed spec
    never breaks startup. Does not call ``_save_assignments``; the disk copy is
    intentionally build_spec-only so frontmatter entries are re-derived on every
    restart (they are cheap to scan and always up to date).
    """
    from services.youros_paths import specs_dir as _specs_dir, drafts_dir as _drafts_dir
    for search_dir in (_specs_dir(), _drafts_dir()):
        if not search_dir.exists():
            continue
        for md_file in search_dir.glob("*.md"):
            try:
                text = md_file.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                logger.debug("_rebuild_origin_from_spec_dirs: skipping %s: %s", md_file, exc)
                continue
            task_ids = _extract_task_ids_from_spec_frontmatter(text)
            if task_ids:
                _register_spec_tasks_in_origin(str(md_file), task_ids)


_load_assignments()
_rebuild_origin_from_spec_dirs()


async def _ensure_decomposed(spec_path: str) -> list[dict]:
    """Ensure a spec has tasks, decomposing it if it does not.

    Returns the current task list for the spec (existing or newly
    created).  Idempotent: calling twice does not double-decompose.

    Used by the /claim endpoint and the passive watcher so decomposition
    is deferred until work actually starts rather than paid upfront on
    every promote.
    """
    # Step 1: check if tasks already exist.
    try:
        existing = await ostk.spec_tasks(spec_path)
        if existing:
            return existing
    except Exception:
        pass

    # Step 2: return existing tasks (may be empty if no builder tasks yet).
    try:
        return await ostk.spec_tasks(spec_path)
    except Exception:
        return []


async def _create_needle(title: str, description: str = "") -> dict:
    """Create a task and return a standard shape.

    Used by the 5 creation endpoints when kind='task'. Calls the same
    ostk.add_task primitive that POST /api/tasks uses, so tasks created
    via the wizard or roadmap flow land in the same Tasks list.
    """
    result = await ostk.add_task(title, description=description)
    task_id: str | None = None
    for line in (result or "").split("\n"):
        m = re.search(r"(?:->|→)(\d+)", line)
        if m:
            task_id = m.group(1)
            break
    return {"kind": "task", "task_id": task_id, "result": result}


@ostk_module.in_one_project
async def _delete_builder_task(task_id: str) -> bool:
    """Delete one builder-spawned task row. Returns True on success.

    Called on two paths: when a spec file is deleted (residue cleanup) and
    from the explicit cleanup endpoint below when a builder agent finishes
    its work. Swallows OstkError so a missing or already-deleted task does
    not break the wider deletion flow; logs a warning so the audit trail
    still reflects the miss.
    """
    try:
        await ostk.delete_task(task_id)
    except OstkError as exc:
        logger.warning(
            "builder-task cleanup: could not delete %s: %s", task_id, exc
        )
        return False
    task_source_store.remove_task(task_id, repo_path=getattr(ostk, "cwd", None))
    # Clear both local maps so a later delete_spec on the same path does
    # not re-attempt the deletion and log a spurious warning.
    _task_assignments.pop(task_id, None)
    _spec_task_origin.pop(task_id, None)
    _save_assignments()
    return True


# --- Acceptance-criteria generation prompt ---------------------------------
#
# Grounds the AC-drafting LLM call in what myOS already ships, caps the
# output at 3 criteria so a live Build is buildable in under two minutes,
# and explicitly bans proposals that would pull in OpenAI/ChatGPT (the
# user only wants Claude and Gemini for now).
#
# Without this grounding the LLM happily proposes criteria like "users
# can connect their own LLM API keys" or "integration works with three
# providers" for a spec that is supposed to improve EXISTING Claude and
# Gemini wiring. Those criteria describe features that already ship or
# that are out of scope.
_MYOS_ALREADY_SHIPS = (
    "- Multi-model chat with Claude (via Claude Code subscription) and Gemini.\n"
    "- API-key management in Settings, including Anthropic and Google keys.\n"
    "- Connection status for Gmail, Google Calendar, Google Drive, Slack, "
    "GitHub, and iMessage.\n"
    "- Onboarding wizard, guided tour, briefing, tasks, agents, fleets, "
    "specs, workflows, cost tracking, activity feed.\n"
    "- Agent templates including Roadmap, PRD, Builder, Diagnose, Review, "
    "Research, Test, Explain plain.\n"
    "- One-click spawn for every agent template and one-click build for "
    "every spec."
)


def _ac_generation_prompt(subject: str, *, from_roadmap: bool = False) -> str:
    """Legacy single-string builder. Retained so existing call sites keep
    working while the caching-friendly split (``_ac_generation_system`` +
    ``_ac_generation_user``) takes over.
    """
    return _ac_generation_system() + "\n\n" + _ac_generation_user(
        subject, from_roadmap=from_roadmap
    )


def _ac_generation_system() -> str:
    """Static portion of the AC generation prompt.

    This is the stable frame: format, the myOS-already-ships list, scope
    notes. Pulled out so the Anthropic client call can mark it
    ``cache_control: ephemeral`` and reuse the processed prefix across
    every AC generation call. Prompt caching cuts TTFT substantially
    on Haiku — typical wins are 40-60% on the cached prefix portion —
    which is the difference the user feels as "fast" vs "slow" during
    the Generating acceptance criteria spinner.
    """
    return (
        "myOS ALREADY SHIPS these features. Do NOT propose acceptance "
        "criteria that re-describe or duplicate them:\n"
        f"{_MYOS_ALREADY_SHIPS}\n\n"
        "Propose criteria that are INCREMENTAL improvements on top of "
        "what already ships. Each criterion must be small enough for a "
        "single builder agent to implement in under 60 seconds. Avoid "
        "vague criteria like 'fast', 'scalable', 'handles N requests'.\n\n"
        "Scope note: myOS uses Claude and Gemini. Do NOT propose adding "
        "OpenAI, ChatGPT, or any other LLM provider. Work only with the "
        "existing two.\n\n"
        "Format:\n"
        "## What we want\n"
        "(2-3 sentences describing the work)\n\n"
        "## Acceptance criteria\n"
        "- [ ] (criterion 1)\n"
        "- [ ] (criterion 2)\n"
        "- [ ] (criterion 3)\n\n"
        "Exactly 3 criteria. Keep it concise. Plain language. No jargon."
    )


def _ac_generation_user(subject: str, *, from_roadmap: bool = False) -> str:
    """Dynamic per-request portion: just the subject line. Kept short
    so the cached prefix dominates the prompt."""
    if from_roadmap:
        return (
            f"Write a short spec and acceptance criteria for this "
            f"initiative from a roadmap: \"{subject}\""
        )
    return (
        f"Write a short spec and acceptance criteria for this feature: "
        f"\"{subject}\""
    )


# Test-artifact spec patterns. Specs whose path or title match any of
# these are machine-generated leftovers from smoke runs and demo
# scripts, never user content. The sweep deletes them.
#
# Coverage targets the leak signatures that have actually shown up in
# docs/draft/ across runs:
#   - "e2e-..." (the original smoke prefix).
#   - "Demo Smoke Spec 87311" / "demo-smoke-..." (capitalized title and
#     hyphen path forms).
#   - "v5 verify spec" / "v12-verify-spec.md" (any "v<digits> verify").
#   - "morning verify ..." / "morning-verify-..." (verification jobs).
#   - any leftover whose title ends in a 4+ digit timestamp/id, e.g.
#     "Demo Smoke Spec 87311" or "smoke run 1776380622".
#
# A real user spec like "Spec for the spec wizard" must NOT match. The
# patterns are anchored where it matters and only fire on the smoke
# prefixes, not on the word "spec" alone.
_SPEC_ARTIFACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Smoke prefixes that lead a path/filename or a title.
    # NOTE: the "test" prefix uses [-_] (no space): "test-foo" is a fixture
    # but a real spec titled "Test spec" must NOT be hidden. The bare "e2e"
    # prefix was dropped on purpose: "e2e-http-journey" is a legitimate spec
    # name, while real e2e fixtures carry a trailing id (caught by \d{4,}).
    re.compile(
        r"^(?:demo[-_ ]smoke[-_ ]?|smoke[-_ ]|test[-_]"
        r"|v\d+[-_ ]verify[-_ ]?|morning[-_ ]verify[-_ ]?)",
        re.IGNORECASE,
    ),
    # The same prefix sitting after a directory segment, so the match
    # holds for "docs/draft/demo-smoke-spec-87311.md" and friends.
    re.compile(
        r"/(?:demo[-_ ]smoke[-_ ]?|smoke[-_ ]|test[-_]"
        r"|v\d+[-_ ]verify[-_ ]?|morning[-_ ]verify[-_ ]?)",
        re.IGNORECASE,
    ),
    # Trailing 4+ digit timestamp/id in a title or filename, e.g.
    # "Demo Smoke Spec 87311" or "spec-87311.md". Real user titles do
    # not end in a long numeric run.
    re.compile(r"[-_ ]\d{4,}(?:\.md)?$", re.IGNORECASE),
    # Known test-fixture stub injected by test_spec_to_artifact.py via
    # the /build endpoint path docs/spec/code-spec.md.  Kept as an
    # explicit slug so the filter is self-documenting (→1751).
    re.compile(r"(?:^|/)code[-_]spec(?:\.md)?$", re.IGNORECASE),
    # Version-dot release prefix — agent-written release reports like
    # "v4.1.0-backend-regression-check.md". A real user spec has a
    # descriptive slug, not a semver prefix.
    re.compile(r"(?:^|/)v\d+\.\d+\.\d+[-_ ]", re.IGNORECASE),
    # Date suffix — agent-generated files stamped with YYYY-MM-DD, e.g.
    # "launchd-activation-kill-test-2026-05-28.md". Real specs don't
    # embed a calendar date in their filename.
    re.compile(r"-\d{4}-\d{2}-\d{2}(?:\.md)?$", re.IGNORECASE),
    # Root-cause suffix — diagnosis reports like "vite-504-root-cause.md".
    re.compile(r"[-_ ]root[-_ ]cause\b", re.IGNORECASE),
    # Verification suffix - agent verification writeups like
    # "pre-design-audit-script-verification.md".
    re.compile(r"[-_ ]verification(?:\.md)?$", re.IGNORECASE),
    # E2E journey run fixtures carrying an embedded run id (e.g.
    # "e2e-specs-journey-id1782854089-end.md"); leaves plain
    # "e2e-http-journey.md" untouched.
    re.compile(r"(?:^|/)e2e[-_ ]specs[-_ ]journey[-_ ](?:id)?\d+", re.IGNORECASE),
)


def _is_test_artifact_spec(path: str, title: str) -> bool:
    """True when a spec's path OR title matches a smoke-test signature.

    The check runs both fields through every pattern so a leak that
    sets only the title (or only the path) still gets caught. False on
    user specs like "Spec for the spec wizard" because none of the
    patterns match a title that simply contains the word "spec".
    """
    candidates = (path or "", title or "")
    for value in candidates:
        if not value:
            continue
        for pat in _SPEC_ARTIFACT_PATTERNS:
            if pat.search(value):
                return True
    return False


# Patterns for detecting subagent scratch notes (→1749).
# Signal 1: explicit scratch/diagnostic keywords in path or title.
_SCRATCH_NOTE_KEYWORDS = re.compile(
    r"\b(?:diagnosis|scratch[-_ ]?note|debug[-_ ]?notes?|findings|investigation[-_ ]?notes?)\b",
    re.IGNORECASE,
)
# Signal 2: filename starts with a needle ID (3+ digits) in docs/draft/.
# Subagents write scratch notes as NNNN-description.md; real user specs use
# descriptive names without numeric prefixes.  Group 1 captures the numeric ID.
_SCRATCH_NOTE_NEEDLE_PREFIX = re.compile(r"(?:^|/)(\d{3,})[-_]")


def _is_scratch_note(path: str, title: str, doc: dict | None = None) -> bool:
    """True when a docs/draft file is a subagent scratch note, not a real spec.

    Two independent signals:
    1. Scratch keywords in path or title ("diagnosis", "scratch-note", etc.).
    2. Needle-ID filename prefix (subagent convention) combined with absent
       frontmatter — real specs from `ostk doc draft` always carry created_at.

    Precedent: mirrors _is_test_artifact_spec which excludes smoke-test leaks.
    """
    # Signal 1: explicit scratch keywords in path or title.
    for val in (path or "", title or ""):
        if _SCRATCH_NOTE_KEYWORDS.search(val):
            return True
    # Signal 2: needle-ID prefix in docs/draft/ + no frontmatter.
    # created_at is written by the ostk doc draft pipeline; its absence means
    # the file was dropped directly (no pipeline), which is the scratch-note pattern.
    if (
        (path or "").startswith("docs/draft/")
        and _SCRATCH_NOTE_NEEDLE_PREFIX.search(path or "")
        and doc is not None
        and not (doc.get("created_at") or doc.get("acceptance_criteria"))
    ):
        return True
    return False


def _validate_doc_path(path: str) -> None:
    """Reject path traversal and paths outside docs/draft/, docs/spec/, ~/.youros/specs/, or ~/.youros/drafts/."""
    from services import ostk as ostk_module
    p = PurePosixPath(path)
    if ".." in p.parts:
        raise HTTPException(status_code=400, detail="Path traversal not allowed")

    # Expand ~ and resolve canonical paths so sibling prefix spoofs (e.g. specs_evil) fail closed.
    expanded = os.path.expanduser(path)
    is_user_local = False
    if os.path.isabs(expanded):
        resolved_abs = Path(expanded).resolve()
        allowed_roots = (
            Path(ostk_module.USER_SPECS_DIR).resolve(),
            Path(ostk_module.USER_DRAFTS_DIR).resolve(),
        )
        is_user_local = any(
            resolved_abs != root and resolved_abs.is_relative_to(root)
            for root in allowed_roots
        )

    if not (
        str(p).startswith("docs/draft/")
        or str(p).startswith("docs/spec/")
        or str(p).startswith("docs/specs/")
        or str(p).startswith("docs/archive/")
        or is_user_local
    ):
        raise HTTPException(
            status_code=400,
            detail="Path must be under docs/draft/, docs/spec/, docs/specs/, docs/archive/, ~/.youros/specs/, or ~/.youros/drafts/",
        )


def _validate_write_doc_path(path: str) -> None:
    """Like _validate_doc_path but also rejects docs/spec/ and docs/draft/ for new writes (→1512, →2104).

    All new drafts go to ~/.youros/drafts/ and all promoted specs go to
    ~/.youros/specs/. Preventing repo writes stops these dirs from being
    resurrected after migration.
    """
    _validate_doc_path(path)
    p = PurePosixPath(path)
    if str(p).startswith(("docs/spec/", "docs/specs/", "docs/archive/")):
        raise HTTPException(
            status_code=400,
            detail=(
                "Writing to docs/spec/ is no longer allowed. "
                "Promote to ~/.youros/specs/ via /specs/promote."
            ),
        )
    if str(p).startswith("docs/draft/"):
        raise HTTPException(
            status_code=400,
            detail=(
                "Writing to docs/draft/ is no longer allowed. "
                "New drafts are written to ~/.youros/drafts/ automatically."
            ),
        )


def _read_umbrella_fields_from_text(text: str) -> dict:
    """Parse umbrella and parent frontmatter keys from already-loaded spec text."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {"is_umbrella": False, "parent_slug": None}
    end = None
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            end = i
            break
    if not end:
        return {"is_umbrella": False, "parent_slug": None}
    is_umbrella = False
    parent_slug = None
    for line in lines[1:end]:
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key == "umbrella" and val.lower() in ("true", "yes", "1"):
            is_umbrella = True
        elif key == "parent" and val:
            parent_slug = val
    return {"is_umbrella": is_umbrella, "parent_slug": parent_slug}


def _read_umbrella_fields(path_str: str) -> dict:
    """Return is_umbrella and parent_slug by reading frontmatter from the spec file.

    Specs declare hierarchy via two frontmatter keys:
      umbrella: true        this spec groups one or more leaf specs under it
      parent: <slug>        this leaf belongs to the umbrella whose filename
                            stem matches <slug>

    Both fields default to False / None when absent or unreadable.
    """
    if not path_str:
        return {"is_umbrella": False, "parent_slug": None}
    raw = path_str.expanduser() if hasattr(path_str, "expanduser") else path_str
    if raw.startswith("~"):
        abs_path = Path(raw).expanduser()
    elif raw.startswith("/"):
        abs_path = Path(raw)
    else:
        abs_path = _effective_repo_root() / raw
    try:
        text = abs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"is_umbrella": False, "parent_slug": None}
    return _read_umbrella_fields_from_text(text)


def _load_spec_file_meta_cached(abs_path: Optional[Path]) -> tuple[dict[str, Any], Optional[tuple[int, int]]]:
    """Read and parse spec frontmatter + umbrella metadata once per (path, mtime_ns, size)."""
    default_meta: dict[str, Any] = {
        "is_umbrella": False,
        "parent_slug": None,
        "project_id": None,
        "repo_path": None,
        "target_branch": None,
        "spec_revision": 1,
        "spec_id": "",
        "workflow_id": None,
        "workflow_run_mode": None,
        "workflow_removed": False,
        "allowed_files": [],
        "artifact_template": "",
        "template_id": "",
    }
    if abs_path is None:
        return default_meta, None
    try:
        st = abs_path.stat()
    except OSError:
        return default_meta, None
    sig = (st.st_mtime_ns, st.st_size)
    cache_key = (str(abs_path), sig[0], sig[1])
    cached = _SPEC_FILE_META_CACHE.get(cache_key)
    if cached is not None:
        return cached, sig
    try:
        text = abs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default_meta, None
    umbrella = _read_umbrella_fields_from_text(text)
    wf_id = read_frontmatter_value(text, "workflow_id").strip() or None
    wf_mode = read_frontmatter_value(text, "workflow_run_mode").strip() or None
    wf_removed = read_frontmatter_value(text, "workflow_removed").strip().lower() in ("true", "yes", "1")
    meta = {
        "is_umbrella": umbrella["is_umbrella"],
        "parent_slug": umbrella["parent_slug"],
        "project_id": read_frontmatter_value(text, "project_id") or None,
        "repo_path": read_frontmatter_value(text, "repo_path") or None,
        "target_branch": read_frontmatter_value(text, "target_branch") or None,
        "spec_revision": read_spec_revision(text),
        "spec_id": read_frontmatter_value(text, "spec_id").strip().upper(),
        "workflow_id": wf_id,
        "workflow_run_mode": wf_mode if wf_mode in ("one_stage_at_a_time", "until_done") else None,
        "workflow_removed": wf_removed,
        "allowed_files": _parse_allowed_files(text),
        "artifact_template": read_frontmatter_value(text, "artifact_template").strip(),
        "template_id": read_frontmatter_value(text, "template").strip(),
    }
    _cache_put(_SPEC_FILE_META_CACHE, cache_key, meta, _SPEC_FILE_META_CACHE_MAX)
    return meta, sig


def _batch_active_token_counts() -> dict[str, int]:
    """Read spec_report_tokens.json once and return {SPEC_ID: active_count}."""
    store_path = _resolve_token_store_path()
    if not store_path.exists():
        return {}
    now_dt = datetime.now(timezone.utc)
    counts: dict[str, int] = {}
    for record in _read_token_records(store_path):
        if record.get("revoked", False):
            continue
        expires_dt = _parse_token_utc(record.get("expires_at"))
        if expires_dt is None or now_dt >= expires_dt:
            continue
        sid = str(record.get("spec_id", "")).strip().upper()
        if sid:
            counts[sid] = counts.get(sid, 0) + 1
    return counts


def _list_existing_receipt_files() -> dict[str, Path]:
    """Scan youros_home()/spec_receipts once and return {SPEC_ID: file_path}."""
    receipts_dir = youros_home() / "spec_receipts"
    found: dict[str, Path] = {}
    try:
        with os.scandir(receipts_dir) as it:
            for entry in it:
                if entry.is_file() and entry.name.endswith(".json"):
                    sid = entry.name[:-5].upper()
                    if _SPEC_ID_RE.fullmatch(sid):
                        found[sid] = Path(entry.path)
    except OSError:
        return {}
    return found


def _read_receipts_for_list_specs(
    spec_id: str, existing_files: Optional[dict[str, Path]]
) -> list[dict]:
    """Read receipts for spec_id using mtime+size cache when list_receipts is unpatched."""
    if list_receipts is not _ORIG_LIST_RECEIPTS or existing_files is None:
        return list_receipts(spec_id)
    rfile = existing_files.get(spec_id)
    if rfile is None:
        return []
    try:
        st = rfile.stat()
    except OSError:
        return []
    cache_key = (str(rfile), st.st_mtime_ns, st.st_size)
    cached = _RECEIPT_FILE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    loaded = list_receipts(spec_id)
    _cache_put(_RECEIPT_FILE_CACHE, cache_key, loaded, _RECEIPT_FILE_CACHE_MAX)
    return loaded


_LIST_DOCS_FINGERPRINT_CACHE: dict[str, tuple[tuple, list[dict], list[str]]] = {}
_LIST_DOCS_FINGERPRINT_CACHE_MAX = 16


def _dir_md_fingerprint(directory: Path, *, recursive: bool = False) -> tuple:
    """Return a fast (name, mtime_ns, size) tuple for markdown files under directory."""
    if not directory.is_dir():
        return ()
    items: list[tuple[str, int, int]] = []
    if recursive:
        stack = [directory]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.name.endswith(".md"):
                            try:
                                st = entry.stat()
                                items.append((entry.path, st.st_mtime_ns, st.st_size))
                            except OSError:
                                continue
            except OSError:
                continue
    else:
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    if entry.name.endswith(".md") and entry.is_file():
                        try:
                            st = entry.stat()
                            items.append((entry.name, st.st_mtime_ns, st.st_size))
                        except OSError:
                            continue
        except OSError:
            return ()
    items.sort()
    return tuple(items)


def _compute_list_docs_fingerprint(repo_root: Path) -> tuple:
    """Compute a fast filesystem fingerprint covering all inputs to ostk.list_docs()."""
    user_specs = ostk_module.USER_SPECS_DIR
    user_drafts = ostk_module.USER_DRAFTS_DIR
    docs_dir = repo_root / "docs"
    task_files: list[tuple[str, int, int]] = []
    for base in (repo_root / ".ostk" / "needles", repo_root / ".ostk"):
        if base.is_dir():
            try:
                with os.scandir(base) as it:
                    for entry in it:
                        if entry.name.startswith("issues.jsonl") and entry.is_file():
                            try:
                                st = entry.stat()
                                task_files.append((entry.path, st.st_mtime_ns, st.st_size))
                            except OSError:
                                continue
            except OSError:
                continue
    task_files.sort()
    return (
        str(repo_root),
        str(user_specs),
        str(user_drafts),
        _dir_md_fingerprint(user_specs),
        _dir_md_fingerprint(user_drafts),
        _dir_md_fingerprint(user_specs / "archive", recursive=True),
        _dir_md_fingerprint(docs_dir / "spec"),
        _dir_md_fingerprint(docs_dir / "specs"),
        _dir_md_fingerprint(docs_dir / "archive", recursive=True),
        _dir_md_fingerprint(docs_dir / "spec" / "archive", recursive=True),
        _dir_md_fingerprint(docs_dir / "specs" / "archive", recursive=True),
        tuple(task_files),
    )


@router.get("/specs")
async def list_specs(clear_to_build: Optional[bool] = None):
    """List all draft and spec documents with lifecycle metadata.

    Each document includes task_ids, task_summary, acceptance_criteria,
    and a computed status (draft/ready/in_progress).

    Plan transcripts (status="plan") are excluded here. They surface via
    /specs/recent for the Recent Documents widget. Including them would
    inflate the page count and show agent plan files as user specs.

    Strictly read-only: never mutates spec files, receipts, or task state.
    """
    try:
        repo_root = _effective_repo_root()
        can_use_doc_cache = (
            getattr(ostk.list_docs, "__func__", None) is OstkService.list_docs
            and getattr(ostk.list_tasks, "__func__", None) is OstkService.list_tasks
        )
        misfiled: list[str] = []
        docs: Optional[list[dict]] = None
        fingerprint: Optional[tuple] = None
        cache_key = f"{repo_root}|{ostk_module.USER_SPECS_DIR}|{ostk_module.USER_DRAFTS_DIR}"
        if can_use_doc_cache:
            fingerprint = await asyncio.to_thread(_compute_list_docs_fingerprint, repo_root)
            cached_entry = _LIST_DOCS_FINGERPRINT_CACHE.get(cache_key)
            if cached_entry is not None and cached_entry[0] == fingerprint:
                docs = copy.deepcopy(cached_entry[1])
                misfiled = list(cached_entry[2])

        if docs is None:
            docs = await ostk.list_docs(misfiled_out=misfiled)
            docs = [d for d in docs if d.get("status") != "plan"]
            if can_use_doc_cache and fingerprint is not None:
                _cache_put(
                    _LIST_DOCS_FINGERPRINT_CACHE,
                    cache_key,
                    (fingerprint, copy.deepcopy(docs), list(misfiled)),
                    _LIST_DOCS_FINGERPRINT_CACHE_MAX,
                )

        from services.ostk import COMPLETED_SPEC_STATUSES as _COMPLETED_SPEC_STATUSES

        def _enrich_specs_sync(docs: list, root: Path) -> list:
            _filtered_docs: list[dict] = []
            for _d in docs:
                if not _is_scratch_note(_d.get("path", ""), _d.get("title", ""), _d):
                    _filtered_docs.append(_d)
            docs = [
                d for d in _filtered_docs
                if not _is_test_artifact_spec(d.get("path", ""), d.get("title", ""))
            ]

            try:
                from services.gemini_ready import compute_spec_readiness
            except Exception:
                compute_spec_readiness = None

            readiness_fn_id = id(compute_spec_readiness) if compute_spec_readiness is not None else 0
            root_str = str(root)
            use_batched_tokens = list_active_tokens is _ORIG_LIST_ACTIVE_TOKENS
            token_counts_map = _batch_active_token_counts() if use_batched_tokens else None
            existing_receipt_files = (
                _list_existing_receipt_files() if list_receipts is _ORIG_LIST_RECEIPTS else None
            )

            for d in docs:
                raw_path = d.get("path", "")
                abs_path: Optional[Path] = None
                if raw_path:
                    abs_path = (
                        Path(os.path.expanduser(raw_path))
                        if raw_path.startswith("/") or raw_path.startswith("~")
                        else (root / raw_path)
                    )

                claims = _get_claims_for_doc(raw_path, abs_path, repo_root=root)
                if claims:
                    raw_ids = d.get("task_ids", [])
                    norm_ids = [ostk._normalize_task_id(t) for t in raw_ids]
                    summary = d.get("task_summary", {})
                    n_open = summary.get("open", len(norm_ids))
                    task_map = (
                        {tid: "closed" for tid in norm_ids}
                        if norm_ids and n_open == 0
                        else {}
                    )
                    d["status"] = ostk.compute_spec_status(
                        d["status"], norm_ids, task_map, claims=claims
                    )

                meta, sig = _load_spec_file_meta_cached(abs_path)
                d["is_umbrella"] = meta["is_umbrella"]
                d["parent_slug"] = meta["parent_slug"]

                norm_status = str(d.get("status") or "").strip().lower()
                is_completed = norm_status in _COMPLETED_SPEC_STATUSES

                if compute_spec_readiness is not None and abs_path is not None:
                    try:
                        abs_str = str(abs_path)
                        if is_completed and sig is not None:
                            r_key = (abs_str, sig[0], sig[1], root_str, readiness_fn_id)
                            cached_r = _SPEC_READINESS_CACHE.get(r_key)
                            if cached_r is not None:
                                r_ready, r_checks = cached_r
                            else:
                                r = compute_spec_readiness(abs_str)
                                r_ready = r.ready
                                r_checks = r.as_dict()["checks"]
                                _cache_put(
                                    _SPEC_READINESS_CACHE,
                                    r_key,
                                    (r_ready, r_checks),
                                    _SPEC_READINESS_CACHE_MAX,
                                )
                        else:
                            r = compute_spec_readiness(abs_str)
                            r_ready = r.ready
                            r_checks = r.as_dict()["checks"]
                        d["clear_to_build"] = r_ready
                        d["clear_to_build_checks"] = r_checks
                        if not r_ready and not is_completed:
                            d["needs_clarity"] = True
                    except Exception:
                        d.setdefault("clear_to_build", False)
                        d.setdefault("clear_to_build_checks", [])
                else:
                    d.setdefault("clear_to_build", False)
                    d.setdefault("clear_to_build_checks", [])

                if is_completed:
                    open_boxes = sum(
                        1 for c in (d.get("acceptance_criteria") or [])
                        if not c.get("checked")
                    )
                    if open_boxes:
                        d["ac_open_count"] = open_boxes
                        noun = "checkbox is" if open_boxes == 1 else "checkboxes are"
                        d["status_warning"] = (
                            f"Marked done, but {open_boxes} {noun} still unchecked "
                            "in the spec file."
                        )

                d["project_id"] = meta["project_id"]
                d["repo_path"] = meta["repo_path"]
                d["target_branch"] = meta["target_branch"]
                d["spec_revision"] = meta["spec_revision"]
                d["workflow_id"] = meta["workflow_id"]
                if meta["workflow_run_mode"]:
                    d["workflow_run_mode"] = meta["workflow_run_mode"]
                if meta["allowed_files"]:
                    d["allowed_files"] = list(meta["allowed_files"])

                raw_sid = str(d.get("spec_id") or meta["spec_id"] or "").strip().upper()
                if raw_sid and not d.get("spec_id"):
                    d["spec_id"] = raw_sid

                if _SPEC_ID_RE.fullmatch(raw_sid):
                    receipts = _read_receipts_for_list_specs(raw_sid, existing_receipt_files)
                    if token_counts_map is not None:
                        active_tokens_count = token_counts_map.get(raw_sid, 0)
                    else:
                        active_tokens_count = len(list_active_tokens(raw_sid))
                else:
                    receipts = []
                    active_tokens_count = 0

                d["delivery_state"] = compute_delivery_state(
                    str(d.get("status") or ""),
                    receipts,
                    active_claims=claims,
                )
                d["receipt_count"] = len(receipts)
                d["active_handoff_tokens_count"] = active_tokens_count
                d["suggested_workflow_id"] = suggest_workflow_for_spec(
                    {
                        **d,
                        "workflow_removed": meta["workflow_removed"],
                        "artifact_template": meta["artifact_template"],
                        "template_id": meta["template_id"],
                    }
                )
            return docs

        docs = await asyncio.to_thread(_enrich_specs_sync, docs, repo_root)
        if clear_to_build is not None:
            docs = [d for d in docs if d.get("clear_to_build") is clear_to_build]
        return {"docs": docs, "misfiled": misfiled}
    except OstkError as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/specs/recent")
async def get_recent_specs():
    """Get the 5 most recently created or updated specs.

    Returns specs sorted by created_at (falling back to promoted_at),
    most recent first. Used by the dashboard widget to show recently
    accessed specs for quick resumption of work.
    """
    try:
        docs = await ostk.list_docs()
        # Sort by created_at (most recent first), falling back to promoted_at
        sorted_docs = sorted(
            docs,
            key=lambda d: d.get("created_at") or d.get("promoted_at") or "0",
            reverse=True,
        )
        # Return top 5
        recent = sorted_docs[:5]
        return {"docs": recent}
    except OstkError as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/specs/counts")
async def spec_counts():
    """Return a count of unfinished specs for the sidebar badge.

    A spec is "unfinished" when its computed stage is anything other
    than ``complete``. That covers ``draft``, ``ready``, ``in-progress``,
    and any future stage we have not yet named. This is exactly the set
    the Specs page tabs show as not done (Draft + Ready + In Progress),
    so the sidebar badge always adds up to the same number as the page
    (→2623). Mirrors the shape of /tasks/counts so the Sidebar can
    treat both badges the same way.

    Returns ``{"unfinished": N, "total": M}``.

    Plan transcripts (status="plan") are excluded so the badge matches
    what the Specs page shows. They are agent-generated plan files, not
    user specs.
    """
    try:
        from services.ostk import COMPLETED_SPEC_STATUSES as _COMPLETED_SPEC_STATUSES
        docs = await ostk.list_docs()
        real_specs = [d for d in docs if d.get("status") != "plan"]
        total = len(real_specs)
        # Map raw statuses onto the stage buckets the Specs page tabs use.
        _status_to_stage = {
            "draft": "draft",
            "ready": "ready",
            "spec": "ready",
            "in-progress": "in_progress",
            "in_progress": "in_progress",
            "building": "in_progress",
            **{s: "complete" for s in _COMPLETED_SPEC_STATUSES},
        }
        by_stage: dict[str, int] = {}
        for d in real_specs:
            raw_status = str(d.get("status", "draft") or "draft").strip().lower()
            stage = d.get("stage") or _status_to_stage.get(raw_status, "draft")
            # Normalise: any stage we don't know maps to "draft" so it still counts as
            # unfinished but doesn't silently inflate the in_progress bucket.
            if stage not in ("draft", "ready", "in_progress", "complete"):
                stage = "draft"
            # The `stage` field from list_docs() can lag behind explicit status changes.
            # Always honour completed statuses - a spec marked done/shipped/archived is done.
            if raw_status in _COMPLETED_SPEC_STATUSES:
                stage = "complete"
            by_stage[stage] = by_stage.get(stage, 0) + 1
        # →2623: unfinished = every spec that is not done. The Specs page
        # tabs count Draft + Ready + In Progress as "not done"; the badge
        # must equal that sum. (→1561 excluded drafts here, which made the
        # sidebar badge show 3 while the page tabs added up to 6.)
        unfinished = (
            by_stage.get("draft", 0)
            + by_stage.get("ready", 0)
            + by_stage.get("in_progress", 0)
        )
        return {"unfinished": unfinished, "total": total, "by_stage": by_stage}
    except OstkError as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/specs/audit")
async def get_specs_audit():
    """Return a quality audit of every spec on disk (→1469).

    Scores each spec against the 10-section template and returns a
    JSON report with per-spec details and an aggregate summary.
    """
    return audit_all_specs()


@router.get("/specs/artifacts")
async def list_artifacts(
    journey_id: Optional[str] = None, spec_path: Optional[str] = None
):
    """List artifact records, optionally filtered by journey or spec (→2532)."""
    records = _read_artifact_registry()
    if journey_id:
        records = [r for r in records if r.get("journey_id") == journey_id]
    if spec_path:
        records = [r for r in records if r.get("spec_path") == spec_path]
    return {"artifacts": records, "count": len(records)}


# ---------------------------------------------------------------------------
# Cross-session spec sync: by-id resolution, repo linking, handoff tokens,
# structured delivery reports, and plan-to-spec creation.
# Registered before all /{spec_path:path} wildcard routes so FastAPI matches
# every /specs/by-id/..., /specs/plans, and /specs/from-plan route cleanly.
# ---------------------------------------------------------------------------

_SPEC_ID_RE = re.compile(r"^S\d{1,5}$")
_STRICT_LOOPBACK_HOSTS = frozenset(
    {"127.0.0.1", "::1", "localhost", "testclient", "::ffff:127.0.0.1"}
)
_spec_background_tasks: set[asyncio.Task] = set()


def _normalize_spec_id_or_400(spec_id: str) -> str:
    """Validate spec_id against ^S\\d{1,5}$ (case-insensitive) and return uppercase."""
    normalized = (spec_id or "").strip().upper()
    if not _SPEC_ID_RE.fullmatch(normalized):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid spec_id {spec_id!r}. Expected format S### (for example S001).",
        )
    return normalized


def _spec_scan_dirs() -> list[Path]:
    """Return active spec directories scanned for spec_id lookup and allocation."""
    return [ostk_module.USER_SPECS_DIR, _effective_repo_root() / "docs" / "spec"]


def _resolve_active_spec_by_id(spec_id: str) -> Optional[Path]:
    """Resolve an active spec file by spec_id, raising 400 on invalid format or 409 on conflict."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    try:
        return OstkService.resolve_spec_by_id(norm_id, _spec_scan_dirs(), strict=True)
    except SpecIdConflictError as exc:
        names = ", ".join(p.name for p in exc.paths)
        raise HTTPException(
            status_code=409,
            detail=f"Multiple active specs share spec_id {norm_id}: {names}",
        ) from exc


def _find_archived_spec_by_id(spec_id: str) -> Optional[Path]:
    """Return the archived spec file for spec_id if present, else None."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    return OstkService.find_archived_spec_by_id(norm_id, _spec_scan_dirs())


def _spec_claim_key(spec_file: Path, *, repo_root: Optional[Path] = None) -> str:
    """Compute the canonical _spec_claims map key matching list_docs display paths."""
    root = repo_root if repo_root is not None else Path(ostk.cwd)
    try:
        return str(spec_file.relative_to(root))
    except ValueError:
        return str(spec_file)


def _get_claims_for_doc(
    doc_path: str,
    abs_path: Optional[Path] = None,
    *,
    repo_root: Optional[Path] = None,
) -> list[dict]:
    """Look up active claims for a spec by display path or resolved absolute path."""
    if not _spec_claims:
        return []
    if doc_path and doc_path in _spec_claims:
        return list(_spec_claims.get(doc_path, []))
    if abs_path is not None:
        key_from_file = _spec_claim_key(abs_path, repo_root=repo_root)
        if key_from_file in _spec_claims:
            return list(_spec_claims.get(key_from_file, []))
        abs_str = str(abs_path)
        if abs_str in _spec_claims:
            return list(_spec_claims.get(abs_str, []))
        try:
            res_str = str(abs_path.resolve())
            if res_str in _spec_claims:
                return list(_spec_claims.get(res_str, []))
        except OSError:
            pass
    return []


def _get_claims_for_spec_file(spec_file: Path) -> list[dict]:
    """Return active claims recorded for an on-disk spec file."""
    if not _spec_claims:
        return []
    return _get_claims_for_doc(_spec_claim_key(spec_file), spec_file)


async def _resolve_creation_repo_identity(
    repo_path: Optional[str],
    *,
    discovered_repos: Optional[list[dict]] = None,
) -> Optional[RepoIdentity]:
    """Resolve canonical repository identity for spec creation.

    Uses an explicit repo_path when provided (validating it belongs to an
    authorized discovered git repository), otherwise falls back to
    projects.get_active_repo_path() only if it is a valid git repository.
    """
    from routers import projects as projects_router

    if repo_path is not None and repo_path.strip():
        repos_list = discovered_repos
        if repos_list is None:
            try:
                repos_resp = await projects_router.list_git_repos()
                repos_list = (
                    repos_resp.get("repos", []) if isinstance(repos_resp, dict) else []
                )
            except Exception:
                repos_list = []
        try:
            return validate_authorized_repo(repo_path, discovered_repos=repos_list)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        active = projects_router.get_active_repo_path()
        if active and is_git_repo(Path(active)):
            return resolve_repo_identity(active)
    except Exception:
        return None
    return None


def _stamp_creation_frontmatter(
    content: str, identity: Optional[RepoIdentity]
) -> str:
    """Stamp spec_revision and optional canonical repository fields into frontmatter."""
    updated = upsert_frontmatter_key(content, "spec_revision", "1")
    if identity is not None:
        updated = upsert_frontmatter_key(updated, "project_id", identity.project_id)
        updated = upsert_frontmatter_key(
            updated, "repo_path", identity.canonical_repo_path
        )
        updated = upsert_frontmatter_key(
            updated, "target_branch", identity.target_branch
        )
    return updated


def _require_strict_loopback(request: Request) -> None:
    """Reject any non-loopback client or forwarded proxy hop with HTTP 403."""
    client_host = getattr(getattr(request, "client", None), "host", None)
    if not client_host or client_host.strip() not in _STRICT_LOOPBACK_HOSTS:
        raise HTTPException(
            status_code=403,
            detail="Spec report endpoint only accepts local loopback requests.",
        )

    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        hops = [part.strip() for part in xff.split(",") if part.strip()]
        if not hops or any(hop not in _STRICT_LOOPBACK_HOSTS for hop in hops):
            raise HTTPException(
                status_code=403,
                detail="Spec report endpoint rejects non-loopback forwarded requests.",
            )

    x_real_ip = (request.headers.get("x-real-ip") or "").strip()
    if x_real_ip and x_real_ip not in _STRICT_LOOPBACK_HOSTS:
        raise HTTPException(
            status_code=403,
            detail="Spec report endpoint rejects non-loopback proxy requests.",
        )


def _authenticate_handoff_bearer(request: Request, norm_spec_id: str) -> dict:
    """Verify scoped Bearer handoff token; 401 on missing/unknown, 403 on wrong-spec/revoked/expired."""
    auth_header = (request.headers.get("authorization") or "").strip()
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail="Missing Authorization Bearer handoff token.",
        )
    raw_token = auth_header[7:].strip()
    if not raw_token:
        raise HTTPException(
            status_code=401,
            detail="Missing Authorization Bearer handoff token.",
        )

    verified = verify_handoff_token(raw_token, norm_spec_id)
    if verified is not None:
        return verified

    # Distinguish an unknown token (401) from a real minted token that is
    # revoked, expired, or scoped to another spec (403).
    candidate_hash = _hash_token(raw_token)
    known_record = False
    for record in _read_token_records(_resolve_token_store_path()):
        stored_hash = record.get("token_hash")
        if isinstance(stored_hash, str) and hmac.compare_digest(
            stored_hash, candidate_hash
        ):
            known_record = True
    if known_record:
        raise HTTPException(
            status_code=403,
            detail="Handoff token is revoked, expired, or scoped to a different spec.",
        )
    raise HTTPException(status_code=401, detail="Invalid handoff token.")


def _extract_markdown_title(text: str, fallback: str) -> str:
    """Extract title from YAML frontmatter or first H1 heading, falling back to stem."""
    fm_title = read_frontmatter_value(text, "title").strip()
    if fm_title:
        return fm_title
    body = _strip_frontmatter(text)
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            candidate = stripped[2:].strip()
            if candidate:
                return candidate
    return fallback


def _strip_frontmatter(text: str) -> str:
    """Return markdown content without any leading YAML frontmatter block."""
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                return "\n".join(lines[idx + 1 :]).lstrip("\n")
    return text


def _claim_matches_owner(
    claim: dict, token_id: str, session_id: Optional[str]
) -> bool:
    if token_id and claim.get("token_id") == token_id:
        return True
    if session_id and claim.get("session_id") == session_id:
        return True
    return False


class SpecRepoUpdate(BaseModel):
    repo_path: str
    target_branch: Optional[str] = None


class SpecHandoffTokenRequest(BaseModel):
    role: Literal["implement", "review", "verify"] = "implement"
    session_id: Optional[str] = None


class SpecExternalReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Optional[Literal["in-progress", "ready-for-review", "complete"]] = None
    source: str = "agent"
    agent: Optional[str] = None
    role: Optional[Literal["implement", "review", "verify"]] = None
    commit_sha: Optional[str] = None
    repo_path: Optional[str] = None
    project_id: Optional[str] = None
    branch: Optional[str] = None
    summary: str = ""
    test_results: Optional[str] = None
    receipt_id: Optional[str] = None
    expected_revision: Optional[int] = None
    criteria_results: list[dict] = Field(default_factory=list)


class SpecFromPlanRequest(BaseModel):
    plan_path: Optional[str] = None
    markdown_content: Optional[str] = None
    title: Optional[str] = None
    repo_path: Optional[str] = None


@router.patch("/specs/by-id/{spec_id}/repo")
async def patch_spec_repo_by_id(spec_id: str, body: SpecRepoUpdate):
    """Link or relink an active spec to an authorized discovered git repository."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot be modified.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    from routers import projects as projects_router

    repos_resp = await projects_router.list_git_repos()
    discovered_repos = (
        repos_resp.get("repos", []) if isinstance(repos_resp, dict) else []
    )
    try:
        identity = validate_authorized_repo(body.repo_path, discovered_repos)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    target_branch = (body.target_branch or "").strip() or identity.target_branch

    def _mutate(text: str, _rev: int) -> tuple[str, None]:
        updated = upsert_frontmatter_key(text, "project_id", identity.project_id)
        updated = upsert_frontmatter_key(
            updated, "repo_path", identity.canonical_repo_path
        )
        updated = upsert_frontmatter_key(updated, "target_branch", target_branch)
        return updated, None

    _, new_rev, _ = mutate_spec_locked(spec_file, _mutate)
    return {
        "ok": True,
        "spec_id": norm_id,
        "project_id": identity.project_id,
        "repo_path": identity.canonical_repo_path,
        "target_branch": target_branch,
        "spec_revision": new_rev,
    }


@router.post("/specs/by-id/{spec_id}/handoff-token")
async def create_spec_handoff_token(
    spec_id: str,
    body: SpecHandoffTokenRequest = Body(default_factory=SpecHandoffTokenRequest),
):
    """Mint a scoped bearer handoff token for a promoted active spec."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot issue handoff tokens.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    try:
        if spec_file.resolve().is_relative_to(ostk_module.USER_DRAFTS_DIR.resolve()):
            raise HTTPException(
                status_code=400,
                detail="Draft specs must be promoted before minting a handoff token.",
            )
    except OSError:
        pass

    text = spec_file.read_text(encoding="utf-8", errors="replace")
    fm_status = (read_frontmatter_value(text, "status") or "").strip().lower()
    fm_spec_id = (read_frontmatter_value(text, "spec_id") or "").strip().upper()
    if fm_status == "draft" or not _SPEC_ID_RE.fullmatch(fm_spec_id):
        raise HTTPException(
            status_code=400,
            detail="Draft specs must be promoted with a spec_id before minting a handoff token.",
        )

    minted = mint_handoff_token(
        norm_id,
        role=body.role,
        session_id=body.session_id,
    )
    return {
        **minted,
        "spec_revision": read_spec_revision(text),
        "project_id": read_frontmatter_value(text, "project_id") or None,
        "repo_path": read_frontmatter_value(text, "repo_path") or None,
        "target_branch": read_frontmatter_value(text, "target_branch") or None,
        "criteria": parse_acceptance_criteria(text),
    }


@router.delete("/specs/by-id/{spec_id}/handoff-token/{token_id}")
async def delete_spec_handoff_token(spec_id: str, token_id: str):
    """Revoke one handoff token scoped to spec_id."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    revoked = revoke_handoff_token(norm_id, token_id=token_id)
    return {
        "ok": True,
        "spec_id": norm_id,
        "token_id": token_id,
        "revoked": revoked,
    }


@router.delete("/specs/by-id/{spec_id}/handoff-tokens")
async def delete_all_spec_handoff_tokens(spec_id: str):
    """Revoke all handoff tokens scoped to spec_id."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    revoked = revoke_handoff_token(norm_id)
    return {
        "ok": True,
        "spec_id": norm_id,
        "revoked": revoked,
    }


_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


class SpecCommitLinkRequest(BaseModel):
    commit_sha: str
    branch: Optional[str] = None
    message: Optional[str] = None


class SpecReportedTestRequest(BaseModel):
    note: str
    command: Optional[str] = None
    commit_sha: Optional[str] = None


class SpecResumeRequest(BaseModel):
    target_runtime: str = "claude"
    target_model: Optional[str] = None
    transition_note: Optional[str] = None
    context_pages: Optional[list[str]] = None
    approved_new_ai_context: bool = False
    confirm_recreate_from_commit: bool = False
    request_id: Optional[str] = None
    start_again: bool = False
    preview: bool = False


class SpecWorkflowUpdate(BaseModel):
    workflow_id: Optional[str] = None
    run_mode: Optional[Literal["one_stage_at_a_time", "until_done"]] = None
    workflow: Optional[dict[str, Any]] = None


def _spec_since_iso(text: str, spec_file: Optional[Path]) -> Optional[str]:
    """Return baseline ISO timestamp for outside-work commit discovery."""
    for key in ("promoted_at", "created_at"):
        val = read_frontmatter_value(text, key).strip()
        if val:
            return val
    if spec_file is not None:
        try:
            st = spec_file.stat()
            ts = st.st_mtime
            birthtime = getattr(st, "st_birthtime", None)
            if isinstance(birthtime, (int, float)) and birthtime > 0:
                ts = min(ts, birthtime)
            return (
                datetime.fromtimestamp(ts, tz=timezone.utc)
                .replace(microsecond=0)
                .isoformat()
                .replace("+00:00", "Z")
            )
        except OSError:
            pass
    return None


def _extract_spec_goal(text: str, title: str) -> str:
    """Return a concise plain-text goal from the spec body for the private delivery report."""
    body = _strip_frontmatter(text)
    in_goal_section = False
    collected: list[str] = []
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("## "):
            heading = stripped[3:].strip().lower()
            if heading in ("problem", "goal", "what we want", "summary", "overview"):
                in_goal_section = True
                continue
            if in_goal_section and collected:
                break
            in_goal_section = False
            continue
        if in_goal_section and stripped and not stripped.startswith(("- [ ]", "- [x]", "#")):
            collected.append(stripped)
            if len(" ".join(collected)) >= 240:
                break
    if collected:
        return " ".join(collected)[:300]
    return title


def _find_plan_agents(
    norm_id: str,
    spec_file: Optional[Path],
    linked_task_ids: list[str],
    spec_repo_path: Optional[str],
    claims: list[dict],
) -> list[tuple[str, dict[str, Any]]]:
    """Return matching (agent_name, metadata) entries for this plan in newest-first order."""
    from routers import agents as agents_mod

    task_set = {str(tid).strip().lstrip("\u2192") for tid in linked_task_ids if str(tid or "").strip()}
    claim_agents = {str(c.get("agent") or "").strip() for c in claims if isinstance(c, dict)}
    for tid in task_set:
        assigned = _task_assignments.get(tid)
        if assigned:
            claim_agents.add(assigned)

    spec_abs_str = ""
    if spec_file is not None:
        try:
            spec_abs_str = str(spec_file.resolve())
        except OSError:
            spec_abs_str = str(spec_file)

    expected_canonical = ""
    if spec_repo_path:
        try:
            expected_canonical = str(canonicalize_repo_path(spec_repo_path))
        except Exception:
            expected_canonical = str(Path(spec_repo_path).expanduser())

    matched: list[tuple[str, dict[str, Any]]] = []
    for name, meta in reversed(list(agents_mod.agent_metadata.items())):
        if not isinstance(meta, dict):
            continue
        meta_repo = str(meta.get("repo_path") or "").strip()
        if expected_canonical and meta_repo:
            try:
                cand_canonical = str(canonicalize_repo_path(meta_repo))
            except Exception:
                cand_canonical = str(Path(meta_repo).expanduser())
            if cand_canonical != expected_canonical:
                continue

        meta_sid = str(meta.get("spec_id") or "").strip().upper()
        meta_spath = str(meta.get("spec_path") or "").strip()
        meta_tid = str(meta.get("task_id") or "").strip().lstrip("\u2192")
        meta_nid = str(meta.get("needle_id") or "").strip().lstrip("\u2192")
        meta_nids = {
            str(x).strip().lstrip("\u2192")
            for x in (meta.get("needle_ids") or [])
            if str(x or "").strip()
        }

        is_match = (
            (meta_sid and meta_sid == norm_id)
            or (spec_abs_str and meta_spath and meta_spath == spec_abs_str)
            or (meta_tid and meta_tid in task_set)
            or (meta_nid and meta_nid in task_set)
            or bool(meta_nids & task_set)
            or (name in claim_agents)
        )
        if is_match:
            matched.append((name, meta))
    return matched


def _verify_git_commit_in_repo(repo_path: Path, commit_sha: str) -> tuple[bool, str, str]:
    """Read-only verification that commit_sha exists in repo_path. Returns (exists, full_sha, subject)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        rp = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--verify", f"{commit_sha}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            env=env,
        )
        if rp.returncode != 0 or not (rp.stdout or "").strip():
            return False, "", ""
        full_sha = rp.stdout.strip().lower()
        sp = subprocess.run(
            ["git", "-C", str(repo_path), "show", "-s", "--format=%s", full_sha],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            env=env,
        )
        subject = (sp.stdout or "").strip() if sp.returncode == 0 else ""
        return True, full_sha, subject
    except Exception:
        return False, "", ""


async def _build_spec_delivery_bundle(
    norm_id: str,
    spec_file: Optional[Path],
    text: str,
    *,
    is_archived: bool = False,
    is_deleted: bool = False,
) -> dict[str, Any]:
    """Assemble strictly read-only delivery receipts, task counts, outside work, next step, and report."""
    raw_receipts = list_receipts(norm_id)
    human_links = list_human_commit_links(norm_id)
    reported_notes = list_reported_test_notes(norm_id)
    progress_unavailable = receipts_damaged(norm_id)
    active_tokens = list_active_tokens(norm_id)
    completion_policy = get_spec_completion_policy()

    status = (
        "deleted"
        if is_deleted
        else (read_frontmatter_value(text, "status") or ("complete" if is_archived else "spec"))
    )
    spec_rev = None if is_deleted else read_spec_revision(text)
    spec_project_id = None if is_deleted else (read_frontmatter_value(text, "project_id") or None)
    spec_repo_path = None if is_deleted else (read_frontmatter_value(text, "repo_path") or None)
    spec_target_branch = None if is_deleted else (read_frontmatter_value(text, "target_branch") or None)
    claims = [] if (is_archived or is_deleted or spec_file is None) else _get_claims_for_spec_file(spec_file)
    parsed_criteria = [] if is_deleted else parse_acceptance_criteria(text)
    fm_task_ids = [] if is_deleted else _extract_task_ids_from_spec_frontmatter(text)
    title = (
        norm_id
        if is_deleted
        else _extract_markdown_title(text, spec_file.stem if spec_file is not None else norm_id)
    )

    spec_path_str = str(spec_file) if spec_file is not None else None
    task_counts = count_plan_linked_tasks(
        spec_repo_path,
        norm_id,
        linked_task_ids=fm_task_ids,
        spec_path=spec_path_str,
        source_store=task_source_store,
    )
    linked_task_ids = resolve_plan_linked_task_ids(
        spec_repo_path,
        norm_id,
        linked_task_ids=fm_task_ids,
        spec_path=spec_path_str,
        source_store=task_source_store,
    )

    # Active human-linked commits (collapsing link/unlink history per SHA).
    effective_links = effective_human_commit_links(human_links)
    active_linked_entries: list[dict[str, Any]] = [
        item for item in effective_links.values() if item.get("linked") is True
    ]

    already_linked_shas: set[str] = set()
    for rcpt in raw_receipts:
        if isinstance(rcpt, dict) and str(rcpt.get("delivery_event") or "").lower() != "orphan":
            rsha = str(rcpt.get("commit_sha") or "").strip().lower()
            if rsha:
                already_linked_shas.add(rsha)
    for item in active_linked_entries:
        lsha = str(item.get("commit_sha") or "").strip().lower()
        if lsha:
            already_linked_shas.add(lsha)

    discovered_unlinked: list[dict[str, Any]] = []
    uncommitted_info: dict[str, Any] = {"has_uncommitted": False, "count": 0, "files": []}
    if not is_deleted and spec_repo_path and Path(spec_repo_path).expanduser().is_dir():
        since_iso = _spec_since_iso(text, spec_file)
        discovered = await discover_outside_work_async(
            spec_repo_path,
            spec_id=norm_id,
            branch_name=spec_target_branch,
            since_iso=since_iso,
            expected_project_id=spec_project_id,
            linked_commit_shas=already_linked_shas,
        )
        raw_uncommitted = discovered.get("uncommitted")
        if isinstance(raw_uncommitted, dict):
            uncommitted_info = {
                "has_uncommitted": bool(raw_uncommitted.get("has_uncommitted")),
                "count": int(raw_uncommitted.get("count") or 0),
                "files": list(raw_uncommitted.get("files") or []),
            }
        for c in discovered.get("found_not_linked") or []:
            csha = str(c.get("commit_sha") or c.get("hash") or "").strip().lower()
            if not csha:
                continue
            discovered_unlinked.append(
                {
                    "sha": csha,
                    "short_sha": csha[:7],
                    "commit_sha": csha,
                    "message": str(c.get("summary") or c.get("message") or "").strip(),
                    "author": str(c.get("author") or "unknown"),
                    "timestamp": str(c.get("committed_at") or ""),
                    "branch": c.get("branch"),
                    "verified": False,
                }
            )

    # Check if a review finding exists and whether a newer commit followed it.
    latest_review_finding: Optional[dict[str, Any]] = None
    findings_for_report: list[dict[str, Any]] = []
    for rec in raw_receipts:
        if not isinstance(rec, dict):
            continue
        is_rev = (
            str(rec.get("delivery_event") or "").strip().lower() == "review"
            or str(rec.get("role") or "").strip().lower() == "review"
        )
        if is_rev:
            summary_low = str(rec.get("summary") or "").lower()
            has_failed_crit = any(
                isinstance(cr, dict) and (cr.get("passed") is False or cr.get("verified") is False)
                for cr in (rec.get("criteria_reported") or [])
            )
            if has_failed_crit or any(w in summary_low for w in ("finding", "issue", "problem", "changes requested", "fail")):
                latest_review_finding = rec
                findings_for_report.append(
                    {
                        "summary": rec.get("summary") or "Review finding",
                        "status": "open",
                        "reviewer": rec.get("source") or "reviewer",
                        "commit_sha": rec.get("commit_sha") or "",
                        "reported_at": rec.get("reported_at") or "",
                    }
                )

    needs_fresh_review = bool(
        latest_review_finding
        and has_newer_commit_after_review_finding(raw_receipts, human_links, latest_review_finding)
    )
    review_state_for_next: Optional[dict[str, Any]] = None
    if latest_review_finding is not None:
        review_state_for_next = {
            "has_problem": True,
            "findings_count": len(findings_for_report),
            "newer_commit_after_finding": needs_fresh_review,
            "finding_at": latest_review_finding.get("reported_at"),
            "finding_commit_sha": latest_review_finding.get("commit_sha"),
        }

    outside_work: dict[str, Any] = {
        "uncommitted_changes": uncommitted_info,
        "has_uncommitted": uncommitted_info["has_uncommitted"],
        "uncommitted_count": uncommitted_info["count"],
        "unlinked_commits": discovered_unlinked,
        "linked_commits": [
            {
                "sha": str(item.get("commit_sha") or ""),
                "short_sha": str(item.get("commit_sha") or "")[:7],
                "commit_sha": str(item.get("commit_sha") or ""),
                "message": str(item.get("message") or ""),
                "branch": item.get("branch"),
                "recorded_at": item.get("recorded_at"),
                "verified": False,
            }
            for item in active_linked_entries
        ],
        "reported_tests": [
            {
                "note_id": n.get("note_id"),
                "note": n.get("note", ""),
                "command": n.get("command"),
                "reported_at": n.get("reported_at", ""),
                "verified": False,
                "verification_status": n.get("verification_status", "reported_not_verified"),
            }
            for n in reported_notes
        ],
        "needs_fresh_review": needs_fresh_review,
        "latest_review_agent": (
            latest_review_finding.get("source") if latest_review_finding else None
        ),
    }

    plan_agent_pairs = _find_plan_agents(
        norm_id, spec_file, linked_task_ids, spec_repo_path, claims
    )
    plan_agent_records = {name: meta for name, meta in plan_agent_pairs}
    start_state = (
        inspect_plan_start_state(
            _plan_key(str(spec_file)),
            agent_records=plan_agent_records,
            receipts=raw_receipts,
        )
        if spec_file is not None
        else {"records_damaged": False, "start_record": None}
    )

    next_step = compute_next_step(
        status,
        spec_revision=spec_rev,
        criteria=parsed_criteria,
        receipts=raw_receipts,
        archived=is_archived,
        records_damaged=bool(progress_unavailable or start_state.get("records_damaged")),
        start_record=start_state.get("start_record"),
        agent_records=plan_agent_records,
        review_state=review_state_for_next,
        outside_work=outside_work,
        human_commit_links=human_links,
        reported_test_notes=reported_notes,
    )

    raw_report = build_private_delivery_report(
        spec_id=norm_id,
        title=title,
        goal=_extract_spec_goal(text, title),
        spec_status=status,
        status_label=next_step.get("status_label"),
        spec_revision=spec_rev,
        criteria=parsed_criteria,
        receipts=raw_receipts,
        findings=findings_for_report,
        human_commit_links=human_links,
        reported_test_notes=reported_notes,
        repo_path=spec_repo_path,
    )
    report_markdown = scrub_private_report_text(
        format_private_delivery_report_markdown(raw_report),
        repo_path=spec_repo_path,
    )
    delivery_report: dict[str, Any] = {
        **raw_report,
        "checks": [
            {
                **chk,
                "id": chk.get("check_id", ""),
                "text": chk.get("label", ""),
            }
            for chk in (raw_report.get("checks") or [])
        ],
        "repairs": [
            {
                **rep,
                "agent": rep.get("actor"),
            }
            for rep in (raw_report.get("repairs") or [])
        ],
        "open_items": [
            (
                f"{item['label']} ({item['reason']})"
                if isinstance(item, dict) and item.get("reason")
                else (item.get("label", "") if isinstance(item, dict) else str(item))
            )
            for item in (raw_report.get("open_items") or [])
        ],
        "markdown": report_markdown,
    }

    # Combine stored delivery receipts with currently active human-linked commits
    # so the delivery timeline renders linked commits explicitly marked unverified.
    display_receipts: list[dict[str, Any]] = list(raw_receipts)
    for item in active_linked_entries:
        sha = str(item.get("commit_sha") or "").strip().lower()
        if not sha:
            continue
        display_receipts.append(
            {
                "receipt_id": item.get("link_id") or f"link_{sha[:8]}",
                "spec_id": norm_id,
                "project_id": spec_project_id,
                "repo_path": spec_repo_path,
                "branch": item.get("branch") or spec_target_branch,
                "commit_sha": sha,
                "source": item.get("actor") or "person",
                "session_id": None,
                "role": "person",
                "reported_at": item.get("recorded_at"),
                "summary": item.get("message") or f"Linked commit {sha[:7]}",
                "test_results": None,
                "evidence_source": "human_linked",
                "spec_revision": str(spec_rev) if spec_rev is not None else None,
                "criteria_reported": [],
                "delivery_event": "commit_linked",
                "verified": False,
                "verification_status": "not_verified",
            }
        )

    payload: dict[str, Any] = {
        "spec_id": norm_id,
        "spec_revision": spec_rev,
        "status": status,
        "delivery_state": compute_delivery_state(status, raw_receipts, active_claims=claims),
        "project_id": spec_project_id,
        "repo_path": spec_repo_path,
        "target_branch": spec_target_branch,
        "receipts": display_receipts,
        "progress_unavailable": progress_unavailable,
        "claims": claims,
        "criteria": parsed_criteria,
        "active_tokens": active_tokens,
        "completion_policy": completion_policy,
        "task_counts": task_counts,
        "next_step": next_step,
        "outside_work": outside_work,
        "delivery_report": delivery_report,
        "remote_permission": remote_permission() if is_remote_request() else None,
    }
    return redact_plan_payload_for_remote(payload)


@router.get("/specs/by-id/{spec_id}/receipts")
async def get_spec_receipts_by_id(spec_id: str):
    """Return structured delivery receipts, next step, task counts, outside work, and report."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)

    if spec_file is None:
        archived_file = _find_archived_spec_by_id(norm_id)
        if archived_file is not None:
            text = archived_file.read_text(encoding="utf-8", errors="replace")
            return await _build_spec_delivery_bundle(
                norm_id, archived_file, text, is_archived=True
            )
        raw_receipts = list_receipts(norm_id)
        progress_unavailable = receipts_damaged(norm_id)
        if raw_receipts or progress_unavailable:
            return await _build_spec_delivery_bundle(
                norm_id, None, "", is_deleted=True
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    text = spec_file.read_text(encoding="utf-8", errors="replace")
    return await _build_spec_delivery_bundle(norm_id, spec_file, text)


@router.get("/specs/by-id/{spec_id}/report")
async def get_spec_delivery_report_by_id(spec_id: str):
    """Return the scrubbed private delivery report for a spec by spec_id."""
    bundle = await get_spec_receipts_by_id(spec_id)
    return redact_plan_payload_for_remote(
        {
            "spec_id": bundle["spec_id"],
            "delivery_report": bundle["delivery_report"],
            "markdown": bundle["delivery_report"].get("markdown", ""),
        }
    )


@router.post("/specs/by-id/{spec_id}/commits/link")
async def link_spec_commit_by_id(spec_id: str, body: SpecCommitLinkRequest):
    """Record a human link to an existing commit in the plan's repository (marked not verified)."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot be modified.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    raw_sha = (body.commit_sha or "").strip()
    if not _COMMIT_SHA_RE.fullmatch(raw_sha):
        raise HTTPException(
            status_code=422,
            detail="Provide a valid commit SHA (7 to 40 hex characters).",
        )

    text = spec_file.read_text(encoding="utf-8", errors="replace")
    spec_repo_path = read_frontmatter_value(text, "repo_path").strip()
    spec_target_branch = read_frontmatter_value(text, "target_branch").strip() or None
    if not spec_repo_path or not Path(spec_repo_path).expanduser().is_dir():
        raise HTTPException(
            status_code=409,
            detail="Link a git repository to this plan before linking commits.",
        )

    exists, full_sha, subject = await asyncio.to_thread(
        _verify_git_commit_in_repo,
        Path(spec_repo_path).expanduser(),
        raw_sha,
    )
    if not exists:
        raise HTTPException(
            status_code=404,
            detail="That commit was not found in this plan's repository.",
        )

    entry = record_human_commit_link(
        norm_id,
        full_sha,
        linked=True,
        branch=(body.branch or "").strip() or spec_target_branch,
        message=(body.message or "").strip() or subject,
    )
    return {"ok": True, "spec_id": norm_id, "link": entry}


@router.post("/specs/by-id/{spec_id}/commits/unlink")
async def unlink_spec_commit_by_id(spec_id: str, body: SpecCommitLinkRequest):
    """Unlink a previously human-linked commit from this plan."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot be modified.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    raw_sha = (body.commit_sha or "").strip()
    if not _COMMIT_SHA_RE.fullmatch(raw_sha):
        raise HTTPException(
            status_code=422,
            detail="Provide a valid commit SHA (7 to 40 hex characters).",
        )

    text = spec_file.read_text(encoding="utf-8", errors="replace")
    spec_repo_path = read_frontmatter_value(text, "repo_path").strip()
    spec_target_branch = read_frontmatter_value(text, "target_branch").strip() or None

    resolved_sha = raw_sha.lower()
    if spec_repo_path and Path(spec_repo_path).expanduser().is_dir():
        exists, full_sha, _ = await asyncio.to_thread(
            _verify_git_commit_in_repo,
            Path(spec_repo_path).expanduser(),
            raw_sha,
        )
        if exists and full_sha:
            resolved_sha = full_sha

    entry = record_human_commit_link(
        norm_id,
        resolved_sha,
        linked=False,
        branch=(body.branch or "").strip() or spec_target_branch,
    )
    return {"ok": True, "spec_id": norm_id, "link": entry}


@router.post("/specs/by-id/{spec_id}/reported-tests")
async def record_spec_reported_tests_by_id(spec_id: str, body: SpecReportedTestRequest):
    """Record a person's 'I ran the tests' note (always marked reported, not verified)."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot be modified.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    if not isinstance(body.note, str) or not body.note.strip():
        raise HTTPException(status_code=422, detail="Provide a non-empty test note.")

    entry = record_reported_test_note(
        norm_id,
        note=body.note.strip(),
        command=body.command,
        commit_sha=body.commit_sha,
    )
    return {"ok": True, "spec_id": norm_id, "reported_test": entry}


def _resolve_plan_resume_context(
    norm_id: str, spec_file: Path, text: str
) -> dict[str, Any]:
    """Gather linked project, agent, worktree, revision, and open checks for Resume Work."""
    spec_rev = read_spec_revision(text)
    spec_repo_path = read_frontmatter_value(text, "repo_path").strip() or None
    spec_target_branch = read_frontmatter_value(text, "target_branch").strip() or None
    fm_task_ids = _extract_task_ids_from_spec_frontmatter(text)
    claims = _get_claims_for_spec_file(spec_file)
    linked_task_ids = resolve_plan_linked_task_ids(
        spec_repo_path,
        norm_id,
        linked_task_ids=fm_task_ids,
        spec_path=str(spec_file),
        source_store=task_source_store,
    )
    plan_agents = _find_plan_agents(
        norm_id, spec_file, linked_task_ids, spec_repo_path, claims
    )

    # Prefer a currently running agent if one exists; otherwise pick the most recent matching agent.
    chosen_name: Optional[str] = None
    chosen_meta: Optional[dict[str, Any]] = None
    for name, meta in plan_agents:
        if str(meta.get("status") or "").strip().lower() == "running":
            chosen_name, chosen_meta = name, meta
            break
    if chosen_name is None and plan_agents:
        chosen_name, chosen_meta = plan_agents[0]

    source_task_id = (
        (chosen_meta or {}).get("task_id")
        or (chosen_meta or {}).get("needle_id")
        or (linked_task_ids[0] if linked_task_ids else None)
    )
    source_worktree = (chosen_meta or {}).get("worktree_path") or spec_repo_path
    source_branch = (
        (chosen_meta or {}).get("branch_name")
        or (chosen_meta or {}).get("worktree_branch")
        or spec_target_branch
    )
    parsed_criteria = parse_acceptance_criteria(text)
    outstanding_checks = [c["text"] for c in parsed_criteria if not c.get("checked")]

    return {
        "spec_revision": spec_rev,
        "repo_path": spec_repo_path,
        "target_branch": spec_target_branch,
        "agent_name": chosen_name,
        "task_id": str(source_task_id) if source_task_id else None,
        "worktree_path": str(source_worktree) if source_worktree else None,
        "branch_name": source_branch,
        "outstanding_checks": outstanding_checks,
        "title": _extract_markdown_title(text, spec_file.stem),
    }


def _format_preview_commits(raw_commits: Any) -> list[dict[str, str]]:
    """Normalize git oneline commit strings into {sha, message} dicts for the resume modal."""
    formatted: list[dict[str, str]] = []
    for entry in raw_commits or []:
        if isinstance(entry, dict):
            sha = str(entry.get("sha") or entry.get("hash") or "").strip()
            msg = str(entry.get("message") or entry.get("summary") or "").strip()
            if sha:
                formatted.append({"sha": sha, "message": msg})
        elif isinstance(entry, str) and entry.strip():
            parts = entry.strip().split(" ", 1)
            formatted.append({"sha": parts[0], "message": parts[1] if len(parts) > 1 else ""})
    return formatted


@router.get("/specs/by-id/{spec_id}/resume-preview")
async def preview_spec_resume_by_id(spec_id: str, target_runtime: str = "claude"):
    """Read-only preview of what Resume Work or Choose AI will send for this plan."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot be resumed.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    text = spec_file.read_text(encoding="utf-8", errors="replace")
    ctx = _resolve_plan_resume_context(norm_id, spec_file, text)
    try:
        raw_preview = await asyncio.to_thread(
            ostk_handoff.build_handoff_preview,
            target_runtime=target_runtime,
            agent_name=ctx["agent_name"],
            task_id=ctx["task_id"],
            repo_path=ctx["repo_path"],
            worktree_path=ctx["worktree_path"],
            branch_name=ctx["branch_name"],
            spec_revision=str(ctx["spec_revision"]),
            outstanding_checks=ctx["outstanding_checks"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        **raw_preview,
        "spec_id": norm_id,
        "spec_revision": ctx["spec_revision"],
        "last_known_commit": raw_preview.get("last_commit"),
        "commits": _format_preview_commits(raw_preview.get("commits")),
        "goal": raw_preview.get("goal") or ctx["title"],
    }


@router.post("/specs/by-id/{spec_id}/resume")
async def resume_spec_by_id(spec_id: str, body: SpecResumeRequest):
    """Continue a plan in its working folder on the same or another AI, starting only once."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot be resumed.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    if body.preview:
        return await preview_spec_resume_by_id(norm_id, target_runtime=body.target_runtime)

    text = spec_file.read_text(encoding="utf-8", errors="replace")
    ctx = _resolve_plan_resume_context(norm_id, spec_file, text)

    resume_key = f"resume:{norm_id}:{spec_file.resolve()}"
    claim = start_records.claim(
        resume_key,
        request_id=body.request_id,
        start_again=body.start_again,
    )
    if claim.kind == "repeat":
        return claim.answer
    if claim.kind == "active":
        return {
            "ok": False,
            "already_running": True,
            "active_agent": claim.agents[0] if claim.agents else None,
            "started": False,
            "message": "This plan is already running.",
        }
    if claim.kind == "unclear":
        return {
            "ok": False,
            "needs_check": True,
            "started": False,
            "message": "yourOS cannot tell whether the previous run finished. Check Agents first.",
        }

    try:
        result = await ostk_handoff.execute_runtime_handoff(
            target_runtime=body.target_runtime,
            agent_name=ctx["agent_name"],
            target_model=body.target_model,
            task_id=ctx["task_id"],
            transition_note=body.transition_note,
            repo_path=ctx["repo_path"],
            worktree_path=ctx["worktree_path"],
            branch_name=ctx["branch_name"],
            context_pages=body.context_pages,
            confirm_recreate_from_commit=body.confirm_recreate_from_commit,
            approved_new_ai_context=body.approved_new_ai_context,
            spec_revision=str(ctx["spec_revision"]),
            outstanding_checks=ctx["outstanding_checks"],
        )
    except ValueError as exc:
        claim.start.finish()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        claim.start.finish()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        claim.start.finish()
        raise

    if isinstance(result, dict):
        if result.get("started"):
            claim.start.remember(result)
        claim.start.finish()
        return result

    claim.start.finish()
    return {"ok": True, "started": True}


def _apply_plan_workflow_update(spec_file: Path, body: SpecWorkflowUpdate) -> dict[str, Any]:
    """Validate and persist a plan's workflow choice into spec frontmatter."""
    wf_id = (body.workflow_id or "").strip() or None
    run_mode = body.run_mode or "one_stage_at_a_time"

    if wf_id is not None:
        if body.workflow is not None:
            try:
                validate_plan_workflow_payload(body.workflow)
            except PlanWorkflowValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        else:
            known = get_plan_workflow_template(wf_id) or workflows_service.get_workflow(wf_id)
            if known is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Workflow '{wf_id}' was not found.",
                )

    def _mutate(text: str, _rev: int) -> tuple[str, None]:
        if wf_id is None:
            updated = upsert_frontmatter_key(text, "workflow_id", "")
            updated = upsert_frontmatter_key(updated, "workflow_removed", "true")
            return updated, None
        updated = upsert_frontmatter_key(text, "workflow_id", wf_id)
        updated = upsert_frontmatter_key(updated, "workflow_run_mode", run_mode)
        updated = upsert_frontmatter_key(updated, "workflow_removed", "false")
        return updated, None

    _, new_rev, _ = mutate_spec_locked(spec_file, _mutate, bump_revision=True)
    return {
        "ok": True,
        "workflow_id": wf_id,
        "run_mode": run_mode,
        "spec_revision": new_rev,
    }


@router.patch("/specs/by-id/{spec_id}/workflow")
async def patch_spec_workflow_by_id(spec_id: str, body: SpecWorkflowUpdate):
    """Save or clear the workflow template and run mode on an active spec by spec_id."""
    norm_id = _normalize_spec_id_or_400(spec_id)
    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        if _find_archived_spec_by_id(norm_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Spec {norm_id} is archived and cannot be modified.",
            )
        raise HTTPException(status_code=404, detail=f"Spec {norm_id} not found.")

    res = _apply_plan_workflow_update(spec_file, body)
    return {"spec_id": norm_id, **res}


@router.post("/specs/by-id/{spec_id}/report")
async def report_spec_progress_by_id(
    spec_id: str,
    body: SpecExternalReportRequest,
    request: Request,
):
    """Accept an authenticated loopback delivery report for a spec by spec_id."""
    _require_strict_loopback(request)
    norm_id = _normalize_spec_id_or_400(spec_id)
    token_record = _authenticate_handoff_bearer(request, norm_id)

    effective_role = body.role or token_record.get("role") or "implement"
    token_id = token_record["token_id"]
    session_id = token_record.get("session_id")
    effective_session_id = session_id or token_id

    spec_file = _resolve_active_spec_by_id(norm_id)
    if spec_file is None:
        orphan_project_id = (body.project_id or "").strip() or None
        orphan_repo_path = (body.repo_path or "").strip() or None
        if orphan_repo_path and not orphan_project_id:
            try:
                orphan_ident = resolve_repo_identity(orphan_repo_path)
                orphan_project_id = orphan_ident.project_id
                orphan_repo_path = orphan_ident.canonical_repo_path
            except Exception:
                pass
        receipt, created = record_receipt(
            norm_id,
            {
                "receipt_id": body.receipt_id,
                "project_id": orphan_project_id,
                "repo_path": orphan_repo_path,
                "branch": body.branch,
                "commit_sha": body.commit_sha,
                "source": body.source,
                "session_id": effective_session_id,
                "role": effective_role,
                "summary": body.summary,
                "test_results": body.test_results,
                "evidence_source": "agent_reported",
                "spec_revision": None,
                "criteria_reported": body.criteria_results,
                "delivery_event": "orphan",
            },
        )
        return {
            "ok": True,
            "archived_or_missing": True,
            "spec_id": norm_id,
            "receipt": receipt,
            "receipt_created": created,
        }

    # Canonical repository identity check before mutating the spec.
    initial_text = spec_file.read_text(encoding="utf-8", errors="replace")
    spec_project_id = read_frontmatter_value(initial_text, "project_id") or None
    spec_repo_path = read_frontmatter_value(initial_text, "repo_path") or None
    if not spec_project_id and spec_repo_path:
        try:
            spec_project_id = resolve_repo_identity(spec_repo_path).project_id
        except Exception:
            spec_project_id = None

    supplied_repo_raw = (body.repo_path or "").strip()
    supplied_project_raw = (body.project_id or "").strip()
    supplied_commit = (body.commit_sha or "").strip()
    resolved_supplied_repo_path: Optional[str] = None
    resolved_supplied_project_id: Optional[str] = None

    if supplied_repo_raw:
        try:
            supplied_ident = resolve_repo_identity(supplied_repo_raw)
        except Exception as exc:
            raise HTTPException(
                status_code=409,
                detail=f"Could not resolve supplied repo_path: {exc}",
            ) from exc
        resolved_supplied_repo_path = supplied_ident.canonical_repo_path
        resolved_supplied_project_id = supplied_ident.project_id
        if supplied_project_raw and supplied_project_raw != resolved_supplied_project_id:
            raise HTTPException(
                status_code=409,
                detail="Reported project_id does not match supplied repo_path.",
            )
    elif supplied_project_raw:
        resolved_supplied_project_id = supplied_project_raw

    if (spec_project_id or spec_repo_path) and (
        supplied_commit or supplied_repo_raw or supplied_project_raw
    ):
        if not resolved_supplied_project_id or resolved_supplied_project_id != spec_project_id:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Repository mismatch for {norm_id}: spec is linked to "
                    f"{spec_project_id or spec_repo_path}, report supplied "
                    f"{resolved_supplied_project_id or 'no matching repository'}."
                ),
            )

    policy = get_spec_completion_policy()
    if body.status == "complete":
        if policy == "complete_on_report":
            delivery_event = "complete"
            should_complete = True
        else:
            delivery_event = "implementation_reported"
            should_complete = False
    elif effective_role == "review":
        delivery_event = "review"
        should_complete = False
    elif body.status == "ready-for-review":
        delivery_event = "implementation_reported"
        should_complete = False
    else:
        delivery_event = "progress"
        should_complete = False

    # A retry after a lost response must succeed without changing anything, even
    # though its expected_revision is now out of date because of itself.
    if body.receipt_id and body.receipt_id.strip():
        prior_receipts = list_receipts(norm_id)
        replayed = next(
            (r for r in prior_receipts if r.get("receipt_id") == body.receipt_id.strip()),
            None,
        )
        if replayed is not None:
            current_status = (
                (read_frontmatter_value(initial_text, "status") or "spec").strip().lower()
            )
            current_claims = _get_claims_for_spec_file(spec_file)
            return {
                "ok": True,
                "spec_id": norm_id,
                "status": current_status,
                "delivery_state": compute_delivery_state(
                    current_status, prior_receipts, active_claims=current_claims
                ),
                "spec_revision": read_spec_revision(initial_text),
                "completion_policy": policy,
                "transitioned_to_complete": False,
                "receipt": replayed,
                "receipt_created": False,
                "criteria_applied": [],
                "criteria_rejected": [],
                "claims": current_claims,
            }

    def _mutate(text: str, _current_rev: int) -> tuple[str, dict]:
        updated, applied, rejected = apply_criteria_updates(
            text, body.criteria_results
        )
        previous_status = (read_frontmatter_value(updated, "status") or "spec").strip().lower()
        final_status = previous_status
        transitioned = False

        if should_complete and previous_status == "complete":
            pass  # keep the original closed_at
        elif should_complete:
            updated = upsert_frontmatter_key(updated, "status", "complete")
            closed_iso = (
                datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            )
            updated = upsert_frontmatter_key(updated, "closed_at", closed_iso)
            final_status = "complete"
            transitioned = True
        elif body.status in ("in-progress", "ready-for-review", "complete"):
            if previous_status in ("spec", "ready", "draft", ""):
                updated = upsert_frontmatter_key(updated, "status", "building")
                final_status = "building"

        return updated, {
            "applied": applied,
            "rejected": rejected,
            "final_status": final_status,
            "transitioned_to_complete": transitioned,
        }

    try:
        _, new_rev, mutation_info = mutate_spec_locked(
            spec_file,
            _mutate,
            expected_revision=body.expected_revision,
        )
    except SpecRevisionConflictError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "current_revision": exc.current_revision,
                "expected_revision": exc.expected_revision,
                "criteria": exc.criteria,
            },
        )

    final_status = mutation_info["final_status"]
    transitioned_to_complete = bool(mutation_info["transitioned_to_complete"])
    criteria_applied = mutation_info["applied"]
    criteria_rejected = mutation_info["rejected"]

    # Session-scoped claim ownership and release.
    spec_key = _spec_claim_key(spec_file)
    existing_claims = list(_spec_claims.get(spec_key, []))
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    agent_label = (body.agent or "").strip() or session_id or token_id

    if body.status in ("complete", "ready-for-review"):
        remaining = [
            c
            for c in existing_claims
            if not _claim_matches_owner(c, token_id, session_id)
        ]
        if remaining:
            _spec_claims[spec_key] = remaining
        else:
            _spec_claims.pop(spec_key, None)
    else:
        updated_existing = False
        for claim in existing_claims:
            if _claim_matches_owner(claim, token_id, session_id):
                claim["agent"] = agent_label
                claim["source"] = body.source
                claim["role"] = effective_role
                claim["token_id"] = token_id
                claim["session_id"] = session_id
                claim["updated_at"] = now_iso
                updated_existing = True
                break
        if not updated_existing:
            existing_claims.append(
                {
                    "agent": agent_label,
                    "source": body.source,
                    "role": effective_role,
                    "token_id": token_id,
                    "session_id": session_id,
                    "started_at": now_iso,
                    "task_ids": [],
                }
            )
        _spec_claims[spec_key] = existing_claims
    _save_assignments()

    receipt, created = record_receipt(
        norm_id,
        {
            "receipt_id": body.receipt_id,
            "project_id": resolved_supplied_project_id or spec_project_id,
            "repo_path": resolved_supplied_repo_path or spec_repo_path,
            "branch": body.branch,
            "commit_sha": body.commit_sha,
            "source": body.source,
            "session_id": effective_session_id,
            "role": effective_role,
            "summary": body.summary,
            "test_results": body.test_results,
            "evidence_source": "agent_reported",
            "spec_revision": str(new_rev),
            "criteria_reported": criteria_applied,
            "delivery_event": delivery_event,
        },
    )

    if transitioned_to_complete and created:
        bg_task = asyncio.create_task(
            asyncio.to_thread(_fire_spec_complete_notification, str(spec_file))
        )
        _spec_background_tasks.add(bg_task)
        bg_task.add_done_callback(_spec_background_tasks.discard)

    all_receipts = list_receipts(norm_id)
    current_claims = list(_spec_claims.get(spec_key, []))
    delivery_state = compute_delivery_state(
        final_status,
        all_receipts,
        active_claims=current_claims,
    )
    return {
        "ok": True,
        "spec_id": norm_id,
        "status": final_status,
        "delivery_state": delivery_state,
        "spec_revision": new_rev,
        "completion_policy": policy,
        "transitioned_to_complete": transitioned_to_complete,
        "receipt": receipt,
        "receipt_created": created,
        "criteria_applied": criteria_applied,
        "criteria_rejected": criteria_rejected,
        "claims": current_claims,
    }


def _tracked_plan_spec_ids() -> dict[str, str]:
    """Map resolved source_plan_path -> spec_id across active USER_SPECS_DIR specs."""
    tracked: dict[str, str] = {}
    specs_dir = ostk_module.USER_SPECS_DIR
    if not specs_dir.is_dir():
        return tracked
    try:
        entries = sorted(os.scandir(specs_dir), key=lambda e: e.name)
    except OSError:
        return tracked
    for entry in entries:
        if not entry.name.endswith(".md") or not entry.is_file():
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        ckey = (entry.path, st.st_mtime_ns, st.st_size)
        cached = _TRACKED_PLAN_FILE_CACHE.get(ckey)
        if cached is not None:
            resolved_src, sid = cached
        else:
            try:
                text = Path(entry.path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            source_plan = read_frontmatter_value(text, "source_plan_path").strip()
            sid = read_frontmatter_value(text, "spec_id").strip().upper()
            if source_plan and sid:
                try:
                    resolved_src = str(Path(source_plan).expanduser().resolve())
                except OSError:
                    resolved_src = source_plan
            else:
                resolved_src, sid = "", ""
            _cache_put(
                _TRACKED_PLAN_FILE_CACHE,
                ckey,
                (resolved_src, sid),
                _TRACKED_PLAN_FILE_CACHE_MAX,
            )
        if resolved_src and sid:
            tracked[resolved_src] = sid
    return tracked


_PLAN_BODY_MAX_CHARS = 4_000
_LOCAL_PLANS_DEFAULT_LIMIT = 30
_LOCAL_PLANS_INCLUDE_ALL_LIMIT = 2_000
_TASK_PLAN_FILE_RE = re.compile(r"^plan-(\d+)\.md$")


def _read_plan_preview(path: Path, max_chars: int = _PLAN_BODY_MAX_CHARS + 2_048) -> str:
    """Read only the leading preview slice of a markdown plan file."""
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        return fh.read(max_chars)


def _read_plan_title_and_body_cached(
    resolved_md: Path,
    resolved_str: str,
    fallback_title: str,
    mtime_ns: int,
    size: int,
) -> tuple[str, str]:
    """Return cached (title, capped_body) for a plan file keyed on (path, mtime_ns, size)."""
    ckey = (resolved_str, mtime_ns, size)
    cached = _PLAN_PREVIEW_CACHE.get(ckey)
    if cached is not None:
        return cached
    text = _read_plan_preview(resolved_md)
    title = _extract_markdown_title(text, fallback_title)
    body = text[:_PLAN_BODY_MAX_CHARS]
    result = (title, body)
    _cache_put(_PLAN_PREVIEW_CACHE, ckey, result, _PLAN_PREVIEW_CACHE_MAX)
    return result


def _collect_plan_candidates(
    plans_dir: Path,
    *,
    plan_type: str,
    repo_name: Optional[str],
    seen_resolved: set[str],
) -> list[tuple[float, int, int, Path, Path, str, str, Optional[str]]]:
    """Collect metadata-only plan candidates from a single directory without reading contents.

    Skips any markdown file whose resolved target escapes ``plans_dir`` (symlink containment).
    """
    try:
        if not plans_dir.is_dir():
            return []
        resolved_dir = plans_dir.resolve()
        entries = list(os.scandir(resolved_dir))
    except OSError:
        return []

    candidates: list[tuple[float, int, int, Path, Path, str, str, Optional[str]]] = []
    for entry in entries:
        if not entry.name.endswith(".md"):
            continue
        try:
            md = Path(entry.path)
            if entry.is_symlink():
                resolved_md = md.resolve()
                if not resolved_md.is_relative_to(resolved_dir):
                    continue
                if not resolved_md.is_file():
                    continue
                stat = resolved_md.stat()
            else:
                if not entry.is_file(follow_symlinks=False):
                    continue
                resolved_md = md
                stat = entry.stat(follow_symlinks=False)
            resolved_str = str(resolved_md)
            if resolved_str in seen_resolved:
                continue
        except (OSError, ValueError):
            continue
        seen_resolved.add(resolved_str)
        candidates.append(
            (stat.st_mtime, stat.st_mtime_ns, stat.st_size, md, resolved_md, resolved_str, plan_type, repo_name)
        )
    return candidates


def _hydrate_plan_candidates(
    candidates: list[tuple[float, int, int, Path, Path, str, str, Optional[str]]],
    *,
    tracked: dict[str, str],
    include_body: bool,
) -> list[dict]:
    """Read markdown contents (mtime-cached) only for the selected top-N plan candidates."""
    items: list[dict] = []
    for mtime, mtime_ns, size, md, resolved_md, resolved_str, plan_type, repo_name in candidates:
        fallback_title = md.stem.replace("-", " ").replace("_", " ").strip() or md.stem
        try:
            title, body = _read_plan_title_and_body_cached(
                resolved_md, resolved_str, fallback_title, mtime_ns, size
            )
        except OSError:
            continue
        modified_at = (
            datetime.fromtimestamp(mtime, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
        item: dict = {
            "filename": md.name,
            "path": resolved_str,
            "title": title,
            "modified_at": modified_at,
            "already_tracked_spec_id": tracked.get(resolved_str),
        }
        if include_body:
            item["plan_type"] = plan_type
            item["repo_name"] = repo_name
            item["body"] = body
        items.append(item)
    return items


def _select_and_hydrate_plan_candidates(
    candidates: list[tuple[float, int, int, Path, Path, str, str, Optional[str]]],
    *,
    tracked: dict[str, str],
    include_body: bool,
    limit: int,
    query: str = "",
) -> tuple[list[dict], int, int]:
    """Filter sorted candidates by optional query, apply limit, and hydrate previews.

    Returns (hydrated_items, total_matching, truncated_count).
    """
    norm_query = query.strip().lower()
    if not norm_query:
        total_matching = len(candidates)
        selected = candidates[:limit]
        truncated_count = max(0, total_matching - len(selected))
        hydrated = _hydrate_plan_candidates(
            selected,
            tracked=tracked,
            include_body=include_body,
        )
        return hydrated, total_matching, truncated_count

    hydrated: list[dict] = []
    matched_total = 0
    for mtime, mtime_ns, size, md, resolved_md, resolved_str, plan_type, repo_name in candidates:
        meta_match = (
            norm_query in md.name.lower()
            or norm_query in resolved_str.lower()
            or (repo_name is not None and norm_query in repo_name.lower())
        )
        body: Optional[str] = None
        title: Optional[str] = None
        fallback_title = md.stem.replace("-", " ").replace("_", " ").strip() or md.stem

        if not meta_match:
            try:
                title, body = _read_plan_title_and_body_cached(
                    resolved_md, resolved_str, fallback_title, mtime_ns, size
                )
            except OSError:
                continue
            if norm_query not in title.lower():
                continue
        elif len(hydrated) < limit:
            try:
                title, body = _read_plan_title_and_body_cached(
                    resolved_md, resolved_str, fallback_title, mtime_ns, size
                )
            except OSError:
                continue

        matched_total += 1
        if len(hydrated) >= limit or body is None or title is None:
            continue

        modified_at = (
            datetime.fromtimestamp(mtime, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
        item: dict = {
            "filename": md.name,
            "path": resolved_str,
            "title": title,
            "modified_at": modified_at,
            "already_tracked_spec_id": tracked.get(resolved_str),
        }
        if include_body:
            item["plan_type"] = plan_type
            item["repo_name"] = repo_name
            item["body"] = body
        hydrated.append(item)

    truncated_count = max(0, matched_total - len(hydrated))
    return hydrated, matched_total, truncated_count


def _read_task_plan_body(rel_path: str, fallback_body: str, *, repo_root: Optional[Path] = None) -> tuple[str, Optional[float]]:
    """Read full task plan markdown from disk (capped) and return (body, mtime)."""
    if rel_path and "\x00" not in rel_path:
        try:
            root = (repo_root if repo_root is not None else Path(ostk.cwd)).resolve()
            candidate = (root / rel_path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                stat = candidate.stat()
                text = candidate.read_text(encoding="utf-8", errors="replace")
                return text[:_PLAN_BODY_MAX_CHARS], stat.st_mtime
        except (OSError, ValueError):
            pass
    return (fallback_body or "")[:_PLAN_BODY_MAX_CHARS], None


def _collect_task_plans_direct_sync(repo_root: Path, norm_query: str) -> list[dict]:
    """Scan transcripts/plan-*.md directly without triggering a redundant full list_docs scan."""
    transcripts_dir = repo_root / "transcripts"
    if not transcripts_dir.is_dir():
        return []
    task_entries: list[tuple[float, dict]] = []
    try:
        entries = list(os.scandir(transcripts_dir))
    except OSError:
        return []
    for entry in entries:
        m = _TASK_PLAN_FILE_RE.match(entry.name)
        if not m or not entry.is_file():
            continue
        needle_id = m.group(1)
        rel_path = f"transcripts/{entry.name}"
        try:
            st = entry.stat()
            text = Path(entry.path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if ostk._is_orphan_plan_transcript(text):
            continue
        title = f"Plan for \u2192{needle_id}"
        for line in text.split("\n"):
            stripped = line.strip()
            if stripped and not stripped.startswith("[heartbeat"):
                candidate = stripped.lstrip("#").lstrip("*").rstrip("*").strip()
                if candidate and candidate != "---":
                    title = candidate[:80]
                    break
        if norm_query:
            haystack = " ".join(
                part for part in (title, entry.name, rel_path, needle_id) if part
            ).lower()
            if norm_query not in haystack:
                continue
        mtime = st.st_mtime
        modified_at = (
            datetime.fromtimestamp(mtime, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
        task_entries.append(
            (
                mtime,
                {
                    "plan_type": "task_plan",
                    "filename": entry.name,
                    "path": rel_path,
                    "title": title,
                    "task_id": needle_id,
                    "modified_at": modified_at,
                    "body": text[:_PLAN_BODY_MAX_CHARS],
                },
            )
        )
    task_entries.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in task_entries]


@router.get("/specs/plans")
async def list_spec_plans(
    include_all: bool = False,
    limit: Optional[int] = None,
    q: str = "",
):
    """List recent markdown plan files.

    When include_all is False (default), returns only ~/.youros/plans/*.md
    for backward compatibility with existing callers.
    When include_all is True, returns saved plans, active/authorized repo
    plans/*.md (deduplicated by resolved path), and non-orphan task plans
    from transcripts/plan-*.md.
    Optional ``limit`` caps returned local plans (up to 2,000), and optional
    ``q`` filters all matching local plans and task plans before truncation.
    """
    resolved_home = youros_home().expanduser().resolve()
    raw_plans_dir = resolved_home / "plans"
    try:
        plans_dir = raw_plans_dir.resolve()
        saved_dir_contained = plans_dir.is_relative_to(resolved_home)
    except OSError:
        plans_dir = raw_plans_dir
        saved_dir_contained = False

    norm_query = (q or "").strip().lower()
    default_limit = (
        _LOCAL_PLANS_INCLUDE_ALL_LIMIT if include_all else _LOCAL_PLANS_DEFAULT_LIMIT
    )
    effective_limit = (
        default_limit
        if limit is None
        else max(1, min(int(limit), _LOCAL_PLANS_INCLUDE_ALL_LIMIT))
    )

    if not include_all:
        if not saved_dir_contained or not plans_dir.is_dir():
            return {"plans": []}
        tracked = _tracked_plan_spec_ids()
        seen_resolved: set[str] = set()
        candidates = _collect_plan_candidates(
            plans_dir,
            plan_type="saved_plan",
            repo_name=None,
            seen_resolved=seen_resolved,
        )
        candidates.sort(key=lambda item: item[0], reverse=True)
        plans, _total, _truncated = _select_and_hydrate_plan_candidates(
            candidates,
            tracked=tracked,
            include_body=False,
            limit=effective_limit,
            query=norm_query,
        )
        return {"plans": plans}

    from routers import projects as projects_router

    repo_root = _effective_repo_root()
    active_repo: Optional[Path] = None
    try:
        raw_active = projects_router.get_active_repo_path()
        if raw_active:
            active_repo = Path(raw_active)
    except Exception:
        active_repo = None

    list_repos_fn = getattr(projects_router, "list_git_repos", None)
    is_real_list_repos = (
        callable(list_repos_fn)
        and getattr(list_repos_fn, "__module__", "") == "routers.projects"
        and getattr(list_repos_fn, "__name__", "") == "list_git_repos"
    )

    async def _resolve_repo_plan_dirs() -> list[tuple[Path, str]]:
        repo_dirs_local: list[tuple[Path, str]] = []
        seen_repo_plan_dirs: set[str] = set()

        def _add_repo_plan_dir(r_root: Path, repo_name: Optional[str] = None) -> None:
            try:
                resolved_root = r_root.expanduser().resolve()
                candidate_plans = (resolved_root / "plans").resolve()
            except OSError:
                return
            if not candidate_plans.is_relative_to(resolved_root):
                return
            key = str(candidate_plans)
            if key in seen_repo_plan_dirs:
                return
            seen_repo_plan_dirs.add(key)
            repo_dirs_local.append((candidate_plans, repo_name or resolved_root.name))

        if active_repo is not None:
            _add_repo_plan_dir(active_repo)

        cache_key = (id(list_repos_fn), str(active_repo or ""), str(resolved_home))
        now_mono = time.monotonic()
        if is_real_list_repos:
            cached_entry = _DISCOVERED_REPO_PLANS_CACHE.get(cache_key)
            if cached_entry is not None and (now_mono - cached_entry[0]) < _DISCOVERED_REPO_PLANS_TTL_S:
                return list(cached_entry[1])

        try:
            repos_resp = await projects_router.list_git_repos()
        except Exception:
            repos_resp = {}
        discovered_repos = (
            repos_resp.get("repos", []) if isinstance(repos_resp, dict) else []
        )
        for repo in discovered_repos:
            if not isinstance(repo, dict):
                continue
            rname = repo.get("name") if isinstance(repo.get("name"), str) else None
            for key in ("canonical_repo_path", "path"):
                rval = repo.get(key)
                if isinstance(rval, str) and rval.strip():
                    _add_repo_plan_dir(Path(rval.strip()), rname)
            for wt in repo.get("worktrees") or []:
                if isinstance(wt, str) and wt.strip():
                    _add_repo_plan_dir(Path(wt.strip()), rname)

        if is_real_list_repos:
            _cache_put(_DISCOVERED_REPO_PLANS_CACHE, cache_key, (now_mono, list(repo_dirs_local)), 32)
        return repo_dirs_local

    ostk_cwd_path = Path(ostk.cwd)

    async def _collect_task_plans_async() -> list[dict]:
        # Avoid a redundant full ostk.list_docs() scan when list_docs is unmocked:
        # task plans live strictly in transcripts/plan-*.md under ostk.cwd.
        if getattr(ostk.list_docs, "__func__", None) is OstkService.list_docs:
            return await asyncio.to_thread(_collect_task_plans_direct_sync, ostk_cwd_path, norm_query)

        try:
            docs = await ostk.list_docs()
        except Exception:
            docs = []

        def _collect_from_docs_sync() -> list[dict]:
            task_entries: list[tuple[float, dict]] = []
            for doc in docs:
                if not isinstance(doc, dict) or doc.get("status") != "plan":
                    continue
                rel_path = str(doc.get("path") or "").strip()
                if not rel_path:
                    continue
                filename = str(doc.get("filename") or Path(rel_path).name)
                task_ids = doc.get("task_ids")
                task_id: Optional[str] = None
                if isinstance(task_ids, list) and task_ids:
                    first_tid = str(task_ids[0]).strip()
                    if first_tid:
                        task_id = first_tid
                title = str(doc.get("title") or "").strip() or (
                    Path(filename).stem.replace("-", " ").replace("_", " ").strip()
                )
                if norm_query:
                    haystack = " ".join(
                        part for part in (title, filename, rel_path, task_id or "") if part
                    ).lower()
                    if norm_query not in haystack:
                        continue
                body_text, disk_mtime = _read_task_plan_body(
                    rel_path, str(doc.get("body") or ""), repo_root=ostk_cwd_path
                )
                updated_ms = doc.get("updated_at_ms")
                sort_ts = 0.0
                modified_at = ""
                if isinstance(updated_ms, (int, float)) and updated_ms > 0:
                    sort_ts = float(updated_ms) / 1000.0
                    modified_at = (
                        datetime.fromtimestamp(sort_ts, tz=timezone.utc)
                        .isoformat()
                        .replace("+00:00", "Z")
                    )
                elif disk_mtime is not None:
                    sort_ts = disk_mtime
                    modified_at = (
                        datetime.fromtimestamp(disk_mtime, tz=timezone.utc)
                        .isoformat()
                        .replace("+00:00", "Z")
                    )
                elif doc.get("created_at"):
                    modified_at = str(doc["created_at"]).replace("+00:00", "Z")
                task_entries.append(
                    (
                        sort_ts,
                        {
                            "plan_type": "task_plan",
                            "filename": filename,
                            "path": rel_path,
                            "title": title,
                            "task_id": task_id,
                            "modified_at": modified_at,
                            "body": body_text,
                        },
                    )
                )
            task_entries.sort(key=lambda item: item[0], reverse=True)
            return [item[1] for item in task_entries]

        return await asyncio.to_thread(_collect_from_docs_sync)

    repo_dirs, task_plans = await asyncio.gather(
        _resolve_repo_plan_dirs(),
        _collect_task_plans_async(),
    )

    def _collect_local_plans_sync() -> tuple[list[dict], int, int]:
        tracked = _tracked_plan_spec_ids()
        seen_resolved: set[str] = set()
        candidates: list[tuple[float, int, int, Path, Path, str, str, Optional[str]]] = []
        if saved_dir_contained:
            candidates.extend(
                _collect_plan_candidates(
                    plans_dir,
                    plan_type="saved_plan",
                    repo_name=None,
                    seen_resolved=seen_resolved,
                )
            )
        for repo_plans_dir, repo_name in repo_dirs:
            candidates.extend(
                _collect_plan_candidates(
                    repo_plans_dir,
                    plan_type="repo_plan",
                    repo_name=repo_name,
                    seen_resolved=seen_resolved,
                )
            )
        candidates.sort(key=lambda item: item[0], reverse=True)
        return _select_and_hydrate_plan_candidates(
            candidates,
            tracked=tracked,
            include_body=True,
            limit=effective_limit,
            query=norm_query,
        )

    plans, total_local_plans, truncated_count = await asyncio.to_thread(
        _collect_local_plans_sync
    )
    return {
        "plans": plans,
        "task_plans": task_plans,
        "total_plans": total_local_plans,
        "total_local_plans": total_local_plans,
        "truncated": truncated_count > 0,
        "truncated_count": truncated_count,
    }


@router.post("/specs/from-plan")
async def create_spec_from_plan(body: SpecFromPlanRequest):
    """Create (or return existing) promoted spec from a local plan file or markdown."""
    raw_plan_path = (body.plan_path or "").strip()
    raw_markdown = body.markdown_content
    if not raw_plan_path and not (raw_markdown and raw_markdown.strip()):
        raise HTTPException(
            status_code=400,
            detail="Provide either plan_path or non-empty markdown_content.",
        )

    source_plan_path: Optional[str] = None
    fallback_title = "Untitled Plan Spec"
    plan_markdown = ""

    if raw_plan_path:
        if "\x00" in raw_plan_path:
            raise HTTPException(status_code=400, detail="Invalid plan_path.")
        if ".." in Path(raw_plan_path).parts:
            raise HTTPException(
                status_code=403,
                detail="Path traversal is not allowed in plan_path.",
            )
        try:
            resolved_plan = Path(raw_plan_path).expanduser().resolve()
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid plan_path: {exc}") from exc

        allowed_plan_dirs: list[Path] = []
        try:
            resolved_home = youros_home().expanduser().resolve()
            saved_plans_dir = (resolved_home / "plans").resolve()
            if saved_plans_dir.is_relative_to(resolved_home):
                allowed_plan_dirs.append(saved_plans_dir)
        except OSError:
            pass

        from routers import projects as projects_router

        def _add_allowed_repo_plans(repo_root: Path) -> None:
            try:
                resolved_root = repo_root.expanduser().resolve()
                candidate_plans = (resolved_root / "plans").resolve()
            except OSError:
                return
            if not candidate_plans.is_relative_to(resolved_root):
                return
            allowed_plan_dirs.append(candidate_plans)

        try:
            active_repo = projects_router.get_active_repo_path()
            if active_repo:
                _add_allowed_repo_plans(Path(active_repo))
        except Exception:
            pass

        repos_resp = await projects_router.list_git_repos()
        discovered_repos = (
            repos_resp.get("repos", []) if isinstance(repos_resp, dict) else []
        )
        for repo in discovered_repos:
            if not isinstance(repo, dict):
                continue
            for key in ("canonical_repo_path", "path"):
                rval = repo.get(key)
                if isinstance(rval, str) and rval.strip():
                    _add_allowed_repo_plans(Path(rval.strip()))
            for wt in repo.get("worktrees") or []:
                if isinstance(wt, str) and wt.strip():
                    _add_allowed_repo_plans(Path(wt.strip()))

        in_allowed = any(
            resolved_plan != allowed_dir and resolved_plan.is_relative_to(allowed_dir)
            for allowed_dir in allowed_plan_dirs
        )
        if not in_allowed:
            raise HTTPException(
                status_code=403,
                detail="Plan path must live under ~/.youros/plans or an authorized repository's plans/ folder.",
            )
        if not resolved_plan.exists():
            raise HTTPException(
                status_code=404, detail=f"Plan file not found: {raw_plan_path}"
            )
        if not resolved_plan.is_file() or resolved_plan.suffix.lower() != ".md":
            raise HTTPException(
                status_code=400, detail="Plan path must point to a markdown (.md) file."
            )

        plan_markdown = resolved_plan.read_text(encoding="utf-8", errors="replace")
        source_plan_path = str(resolved_plan)
        fallback_title = (
            resolved_plan.stem.replace("-", " ").replace("_", " ").strip()
            or fallback_title
        )

        # Idempotent check across active specs in USER_SPECS_DIR.
        specs_dir = ostk_module.USER_SPECS_DIR
        if specs_dir.is_dir():
            for md in sorted(specs_dir.glob("*.md")):
                try:
                    existing_text = md.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                existing_source = read_frontmatter_value(
                    existing_text, "source_plan_path"
                ).strip()
                if not existing_source:
                    continue
                try:
                    existing_resolved = str(Path(existing_source).expanduser().resolve())
                except OSError:
                    existing_resolved = existing_source
                if existing_resolved == source_plan_path:
                    return {
                        "ok": True,
                        "created": False,
                        "spec_id": read_frontmatter_value(existing_text, "spec_id").strip().upper(),
                        "path": str(md),
                        "title": read_frontmatter_value(existing_text, "title") or md.stem,
                        "project_id": read_frontmatter_value(existing_text, "project_id") or None,
                        "repo_path": read_frontmatter_value(existing_text, "repo_path") or None,
                        "target_branch": read_frontmatter_value(existing_text, "target_branch") or None,
                        "spec_revision": read_spec_revision(existing_text),
                        "source_plan_path": source_plan_path,
                    }
    else:
        plan_markdown = raw_markdown or ""

    title = (body.title or "").strip() or _extract_markdown_title(
        plan_markdown, fallback_title
    )
    title = " ".join(title.splitlines()).strip() or fallback_title

    identity = await _resolve_creation_repo_identity(body.repo_path)
    new_spec_id = OstkService._next_spec_id(_spec_scan_dirs(), youros_home() / "spec_receipts")
    promoted_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    clean_body = _strip_frontmatter(plan_markdown).strip()
    fm_lines = [
        "---",
        f"title: {title}",
        "status: spec",
        f"spec_id: {new_spec_id}",
        f"promoted_at: {promoted_at}",
        "spec_revision: 1",
    ]
    if identity is not None:
        fm_lines.append(f"project_id: {identity.project_id}")
        fm_lines.append(f"repo_path: {identity.canonical_repo_path}")
        fm_lines.append(f"target_branch: {identity.target_branch}")
    if source_plan_path:
        fm_lines.append(f"source_plan_path: {source_plan_path}")
    fm_lines.append("---")

    full_content = "\n".join(fm_lines) + "\n\n" + clean_body + "\n"

    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80] or "plan-spec"
    specs_dir = ostk_module.USER_SPECS_DIR
    specs_dir.mkdir(parents=True, exist_ok=True)
    candidate_name = f"{slug}.md"
    suffix = 2
    while (specs_dir / candidate_name).exists():
        candidate_name = f"{slug}-{suffix}.md"
        suffix += 1
    dest_file = specs_dir / candidate_name
    atomic_write_text(dest_file, full_content)

    trace_event(
        "spec_created_from_plan",
        spec_id=new_spec_id,
        path=str(dest_file),
        source_plan_path=source_plan_path,
    )
    return {
        "ok": True,
        "created": True,
        "spec_id": new_spec_id,
        "path": str(dest_file),
        "title": title,
        "project_id": identity.project_id if identity else None,
        "repo_path": identity.canonical_repo_path if identity else None,
        "target_branch": identity.target_branch if identity else None,
        "spec_revision": 1,
        "source_plan_path": source_plan_path,
    }


class ArtifactRegisterBody(BaseModel):
    artifact_path: str
    journey_id: Optional[str] = None


@router.post("/specs/{spec_path:path}/artifacts")
async def register_artifact(spec_path: str, body: ArtifactRegisterBody):
    """Record an artifact produced for this spec (→2532).

    Called by artifact-drafter agents when they finish writing their output
    file, so "which files did journey jrn-xxx produce" stays answerable
    after the agents are gone.
    """
    _validate_doc_path(spec_path)
    artifact_path = body.artifact_path.strip()
    if not artifact_path:
        raise HTTPException(status_code=422, detail="artifact_path is required")
    return record_artifact(artifact_path, spec_path, journey_id=body.journey_id)


class SpecDraftCreate(SpecDraft):
    repo_path: Optional[str] = None


@router.post("/specs/draft")
async def create_draft(body: SpecDraftCreate):
    """Create a new draft document or a task, depending on kind.

    When kind='task' (default): adds a task to the task store and
    returns immediately. No doc file is created.

    When kind='spec': auto-generates acceptance criteria and promotes the
    draft to a plan so the user lands on a one-click build path.
    """
    if body.kind == "task":
        try:
            payload = await _create_needle(body.title)
        except OstkError as e:
            raise HTTPException(status_code=400, detail=str(e))
        trace_event("needle_created", title=body.title, source="draft", task_id=payload.get("task_id"))
        return payload

    # →2104: write directly to ostk_module.USER_DRAFTS_DIR (not via CLI binary which writes to docs/draft/)
    # Validate title (mirrors ostk.doc_draft guards)
    if not body.title.strip():
        raise HTTPException(status_code=400, detail="Title must not be empty")
    if "hook" in body.title.lower():
        raise HTTPException(
            status_code=400,
            detail="Titles containing 'hook' belong in ~/.youros/hooks/, not as a spec draft.",
        )
    identity = await _resolve_creation_repo_identity(body.repo_path)
    from services.spec_templates import canonical_spec_template_body
    _slug = re.sub(r"[^a-z0-9]+", "-", body.title.lower()).strip("-")[:80] or "untitled"
    ostk_module.USER_DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    _draft_file = ostk_module.USER_DRAFTS_DIR / f"{_slug}.md"
    draft_content = _stamp_creation_frontmatter(
        f"---\ntitle: {body.title}\nstatus: draft\n---\n\n"
        + canonical_spec_template_body(),
        identity,
    )
    _draft_file.write_text(draft_content)
    result = str(_draft_file)

    # Auto-generate acceptance criteria and append to the draft.
    # Track whether AC generation succeeded so we only auto-promote
    # drafts that actually have a checklist.
    ac_written = False
    try:
        from services.ai_backend import get_ai_client

        # →2899: fallback callers run without a live AI model; never attempt
        # the call for them. The real call gets a 30s cap because the SDK's
        # 600s default froze draft creation when the AI service hung.
        client = None if body.fallback_ac else await get_ai_client()
        if client is not None:
            response = await client.messages.create(
                model=AC_DRAFT_MODEL,
                max_tokens=250,
                timeout=30.0,
                system=[{
                    "type": "text",
                    "text": _ac_generation_system(),
                    "cache_control": {"type": "ephemeral"},
                }],
                messages=[{
                    "role": "user",
                    "content": _ac_generation_user(body.title),
                }],
            )
            ac_text = response.content[0].text.strip()

            # Find the draft file and append the generated content
            draft_path = result.strip()
            full_path = Path(draft_path)  # already absolute path in ostk_module.USER_DRAFTS_DIR
            if full_path.exists():
                content = full_path.read_text()
                if content.endswith("\n"):
                    content += "\n" + ac_text + "\n"
                else:
                    content += "\n\n" + ac_text + "\n"
                full_path.write_text(content)
                # Only mark as ready-to-promote if the appended text
                # actually includes an acceptance-criteria checkbox. The
                # promote command requires at least one unchecked box.
                if "- [ ]" in ac_text:
                    ac_written = True
    except Exception:
        logger.warning("create_draft: AC generation failed for %r", body.title, exc_info=True)

    if not ac_written:
        # No API key (subscription auth) or AI call failed.
        # The canonical template body was already injected when we wrote the file.
        logger.warning(
            "create_draft: AC generation skipped for %r (no API key or error).",
            body.title,
        )

    # When the caller requests fallback_ac (e.g. smoke tests that run
    # without a live AI model), write a minimal placeholder checkbox so
    # promote doesn't reject the draft.
    if not ac_written and body.fallback_ac:
        draft_path = result.strip()
        full_path = Path(draft_path)  # already absolute path in ostk_module.USER_DRAFTS_DIR
        if full_path.exists():
            placeholder = "\n## Acceptance Criteria\n\n- [ ] (e2e smoke test placeholder)\n"
            full_path.write_text(full_path.read_text() + placeholder)
            ac_written = True

    # No auto-promote: a newly created draft stays a draft until the user
    # explicitly promotes it (yourOS informs, never acts without approval).
    # Auto-promote previously moved the file to ostk_module.USER_SPECS_DIR while the
    # returned ``result`` still pointed at the ostk_module.USER_DRAFTS_DIR path, which
    # made a subsequent explicit promote fail with "Draft not found".
    status = "draft"
    promoted_path: str | None = None

    trace_event(
        "spec_created",
        path=result.strip() if result else "",
        source="draft",
        status=status,
    )
    return {"result": result, "status": status, "promoted_path": promoted_path}


class SpecFromTemplate(BaseModel):
    template_id: str
    title: Optional[str] = None
    # Structured prompt answers keyed by template user_inputs[].key.
    inputs: Optional[dict[str, str]] = None
    # Optional free-text note the user typed when applying the template.
    # Captured cleanly without duplicating any structured input answers.
    note: Optional[str] = None
    kind: str = "spec"  # "draft", "spec" (default for legacy API callers), or "task"
    repo_path: Optional[str] = None


@router.get("/specs/templates")
async def list_spec_templates_endpoint():
    """Return the starter spec templates shown on the Specs page grid.

    Each entry carries an id, name, short description, icon, structured
    sections, acceptance_criteria list, tasks list, and user_inputs prompts.
    """
    from services.spec_templates import list_spec_templates

    return {"templates": list_spec_templates()}


@router.post("/specs/from-template")
async def create_from_template(body: SpecFromTemplate):
    """Create a draft or spec from a starter template, or a task when kind='task'.

    When kind='draft': renders one clean draft markdown document with
    structured sections and acceptance criteria so the user can enhance it
    with codebase context before promoting and building.

    When kind='spec': renders one clean spec markdown document and
    auto-promotes to ready.

    When kind='task': creates a task using the template title and the
    user's note (or joined inputs) as description.

    A 404 is returned when the template id is not known.
    """
    from services.spec_templates import (
        derive_spec_title,
        get_spec_template,
        render_spec_from_template,
    )

    template = get_spec_template(body.template_id)
    if template is None:
        raise HTTPException(
            status_code=404,
            detail=f"Plan template '{body.template_id}' not found",
        )

    title = derive_spec_title(template, body.title, inputs=body.inputs)

    if body.kind == "task":
        description = (body.note or "").strip()
        if not description and body.inputs:
            parts = [
                v.strip()
                for v in body.inputs.values()
                if isinstance(v, str) and v.strip()
            ]
            description = "\n".join(parts)
        try:
            payload = await _create_needle(title, description=description)
        except OstkError as e:
            raise HTTPException(status_code=400, detail=str(e))
        trace_event("needle_created", title=title, source="from-template", task_id=payload.get("task_id"))
        return {**payload, "template_id": body.template_id}

    # Create the draft directly in ostk_module.USER_DRAFTS_DIR (→2104 pattern; avoids
    # the CLI binary that writes to docs/draft/ in the repo) and pick the first
    # unused filename across drafts and specs so existing files are never overwritten.
    _slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80] or "untitled"
    ostk_module.USER_DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    candidate_name = f"{_slug}.md"
    suffix = 2
    while (
        (ostk_module.USER_DRAFTS_DIR / candidate_name).exists()
        or (ostk_module.USER_SPECS_DIR / candidate_name).exists()
    ):
        candidate_name = f"{_slug}-{suffix}.md"
        suffix += 1

    identity = await _resolve_creation_repo_identity(body.repo_path)
    rendered_body = render_spec_from_template(
        template,
        title,
        inputs=body.inputs,
        note=body.note,
    )
    frontmatter = (
        f"---\n"
        f"title: {title}\n"
        f"status: draft\n"
        f"template: {template['id']}\n"
        f"---\n\n"
    )
    _draft_file = ostk_module.USER_DRAFTS_DIR / candidate_name
    _draft_file.write_text(
        _stamp_creation_frontmatter(frontmatter + rendered_body, identity)
    )
    draft_path = str(_draft_file)

    criteria: list[str] = template.get("acceptance_criteria", []) or []
    ac_written = bool(criteria)

    # Auto-promote when kind='spec' and acceptance criteria are present so
    # promoted template specs land in ready state. When kind='draft', keep as
    # a draft so the user can enhance it with codebase context before building.
    status = "draft"
    promoted_path: str | None = None
    if ac_written and body.kind != "draft":
        try:
            promoted_path = await ostk.doc_promote(draft_path)
            status = "ready"
        except OstkError:
            pass

    return {
        "result": promoted_path or draft_path,
        "status": status,
        "promoted_path": promoted_path,
        "template_id": body.template_id,
    }


class SpeckitImport(BaseModel):
    yaml: str
    format: str = "speckit"
    kind: str = "task"  # "task" (default) or "spec"


@router.post("/specs/import")
async def import_spec(body: SpeckitImport):
    """Import a spec from spec-kit YAML, or create a task when kind='task'.

    When kind='task' (default): parses the YAML and creates a single
    task from the spec name and description.

    When kind='spec': parses the YAML, creates a spec draft via ostk,
    writes the body, and creates tasks for each entry in the tasks list.
    Returns the created spec id (its path).
    """
    if body.format != "speckit":
        raise HTTPException(status_code=400, detail=f"Unsupported format: {body.format}")
    from services.speckit_import import parse_speckit, SpeckitParseError
    try:
        parsed = parse_speckit(body.yaml)
    except SpeckitParseError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    spec = {"title": parsed["name"], "description": parsed["description"], "tasks": parsed["tasks"]}

    if body.kind == "task":
        try:
            payload = await _create_needle(spec["title"], description=spec["description"] or "")
        except OstkError as e:
            raise HTTPException(status_code=400, detail=str(e))
        trace_event("needle_created", title=spec["title"], source="import", task_id=payload.get("task_id"))
        return {**payload, "title": spec["title"]}

    # Create the draft directly in ostk_module.USER_DRAFTS_DIR (→2104 pattern; avoids
    # the CLI binary that writes to docs/draft/ in the repo).
    from services.spec_templates import canonical_spec_template_body as _tmpl_body
    _slug = re.sub(r"[^a-z0-9]+", "-", spec["title"].lower()).strip("-")[:80] or "untitled"
    ostk_module.USER_DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    _draft_file = ostk_module.USER_DRAFTS_DIR / f"{_slug}.md"
    _draft_file.write_text(
        f"---\ntitle: {spec['title']}\nstatus: draft\n---\n\n" + _tmpl_body()
    )
    draft_path = str(_draft_file)

    # Write description + acceptance criteria from tasks into the draft.
    tasks = spec.get("tasks") or []
    body_lines: list[str] = []
    if spec["description"]:
        body_lines.append(spec["description"])
        body_lines.append("")
    if tasks:
        body_lines.append("## Acceptance criteria")
        for t in tasks:
            acs = t.get("acceptance_criteria") or []
            if acs:
                for ac in acs:
                    body_lines.append(f"- [ ] {ac}")
            else:
                body_lines.append(f"- [ ] {t['title']}")
        body_lines.append("")

    # Write tasks section as context.
    if tasks:
        body_lines.append("## Tasks")
        for t in tasks:
            priority = t.get("priority", "P2")
            body_lines.append(f"- **[{priority}]** {t['title']}")
            if t.get("description"):
                body_lines.append(f"  {t['description']}")
        body_lines.append("")

    full_path = Path(draft_path)  # already absolute path in ostk_module.USER_DRAFTS_DIR
    ac_written = False
    if body_lines and full_path.exists():
        content = full_path.read_text()
        appended = "\n".join(body_lines)
        if content.endswith("\n"):
            content += "\n" + appended
        else:
            content += "\n\n" + appended
        full_path.write_text(content)
        ac_written = any("- [ ]" in line for line in body_lines)

    # Auto-promote when we have acceptance criteria.
    status = "draft"
    promoted_path: str | None = None
    if ac_written:
        try:
            promoted_path = await ostk.doc_promote(draft_path)
            status = "ready"
        except OstkError:
            pass

    # Create tasks from the spec-kit tasks list.
    created_task_ids: list[str] = []
    for t in tasks:
        try:
            ac_lines = t.get("acceptance_criteria") or []
            ac_text = "; ".join(ac_lines) if ac_lines else t["title"]
            raw = await ostk.add_task(
                title=t["title"],
                priority=t.get("priority", "P2"),
                description=t.get("description", ""),
                ac=ac_text,
            )
            for line in (raw or "").split("\n"):
                m = __import__("re").search(r"(?:->|→)(\d+)", line)
                if m:
                    created_task_ids.append(m.group(1))
                    break
        except OstkError:
            pass

    spec_target_path = promoted_path or draft_path
    if created_task_ids:
        origin_id = _resolve_origin_plan_id_for_spec(spec_target_path)
        _record_tasks_origin_plan(created_task_ids, origin_id)

    trace_event("spec_imported", path=draft_path, format="speckit", task_count=len(tasks))
    return {
        "id": spec_target_path,
        "path": spec_target_path,
        "status": status,
        "task_ids": created_task_ids,
        "title": spec["title"],
    }


@router.get("/specs/{spec_path:path}/export")
async def export_spec(spec_path: str, format: str = "speckit"):
    """Export a spec as spec-kit YAML.

    Returns the spec-kit YAML as plain text. Raises 404 if the spec
    does not exist, 400 for unsupported formats.
    """
    if format != "speckit":
        raise HTTPException(status_code=400, detail=f"Unsupported format: {format}")
    _validate_doc_path(spec_path)
    # SECURITY (UAT item 8): never serve spec/draft CONTENT from the repo-local
    # docs/draft or docs/spec trees. Those dirs can hold husk files carried in
    # from another machine's checkout; returning their content would let a spec
    # leave the machine that created it. Spec content is read ONLY from the
    # per-user ~/.youros store (list_docs is already locked to ~/.youros). We answer
    # 404 (not 400) so a husk's presence is never even revealed.
    if spec_path.startswith("docs/draft/") or spec_path.startswith("docs/spec/"):
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")
    full_path = (_effective_repo_root() / spec_path).resolve()
    if not full_path.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")
    text = full_path.read_text()

    # Parse title and body from the spec file.
    lines = text.split("\n")
    title = ""
    description_lines: list[str] = []
    tasks: list[dict] = []

    # Extract front matter fields.
    fm_end = 0
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                fm_end = i
                break
            if line.startswith("title:"):
                title = line[len("title:"):].strip().strip('"').strip("'")

    body_lines = lines[fm_end + 1:] if fm_end else lines
    body_text = "\n".join(body_lines).strip()

    # Extract description (first non-heading paragraph).
    in_description = True
    for line in body_lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            in_description = False
            break
        if stripped:
            description_lines.append(stripped)

    description = " ".join(description_lines).strip()

    # Extract AC bullets as tasks.
    ac_bullets = _parse_unchecked_ac_bullets(body_text)
    for bullet in ac_bullets:
        tasks.append({"title": bullet, "acceptance_criteria": [bullet]})

    from services.speckit_import import spec_to_speckit
    spec_dict = {"title": title, "description": description, "tasks": tasks}
    yaml_str = spec_to_speckit(spec_dict)

    from fastapi.responses import Response
    filename = Path(spec_path).stem + ".speckit.yaml"
    return Response(
        content=yaml_str,
        media_type="text/yaml",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/specs/promote")
async def promote_draft(body: SpecPromote):
    """Promote a draft to a finalized spec.

    Delegates to ``ostk.doc_promote()`` which implements the file move
    and front-matter flip in pure Python to ensure correct routing
    to ``~/.youros/specs/``.
    """
    _validate_doc_path(body.path)
    # Accept paths from docs/draft/ (legacy) OR absolute paths under ostk_module.USER_DRAFTS_DIR (→2104)
    _is_myos_draft = str(Path(os.path.expanduser(body.path)).resolve()).startswith(
        str(ostk_module.USER_DRAFTS_DIR.resolve())
    )
    if not body.path.startswith("docs/draft/") and not _is_myos_draft:
        raise HTTPException(
            status_code=400,
            detail="Only drafts can be promoted. Path must be under docs/draft/ or ~/.youros/drafts/.",
        )

    # Readiness is informational: compute it but never block promotion.
    # (yourOS informs, it does not block.)
    _readiness_payload: dict = {}
    try:
        from services.gemini_ready import compute_spec_readiness
        abs_path = str(_effective_repo_root() / body.path)
        r = compute_spec_readiness(abs_path)
        _readiness_payload = {
            "clear_to_build": r.ready,
            "clear_to_build_checks": r.as_dict()["checks"],
        }
    except Exception:
        pass  # readiness errors never block promotion

    # Append any missing canonical headings before promoting (→1600).
    _CANONICAL_HEADINGS = [
        "Problem", "Goals", "Non-goals", "Solution",
        "Acceptance criteria", "USER FEEDBACK", "DECISION", "References",
    ]
    _HEADING_PLACEHOLDER: dict[str, str] = {
        "Problem": "<!-- What is broken or missing? Who is affected? -->",
        "Goals": "<!-- What does success look like? -->",
        "Non-goals": "<!-- What are we explicitly NOT doing? -->",
        "Solution": "<!-- How will we solve it? -->",
        "Acceptance criteria": "- [ ] ",
        "USER FEEDBACK": "*(Reserved for your overrides and decisions.)*",
        "DECISION": "*(Final calls on open questions will be recorded here.)*",
        "References": "<!-- Related specs, tasks (→NNN), or files -->",
    }
    try:
        _promote_path = _effective_repo_root() / body.path
        if _promote_path.exists():
            _text = _promote_path.read_text(encoding="utf-8", errors="replace")
            _heading_re = re.compile(r"^#{1,3}\s+(.+)$", re.MULTILINE)
            _existing = {m.group(1).strip().lower() for m in _heading_re.finditer(_text)}
            _appended = []
            for heading in _CANONICAL_HEADINGS:
                if heading.lower() not in _existing:
                    placeholder = _HEADING_PLACEHOLDER.get(heading, "")
                    _appended.append(f"\n## {heading}\n\n{placeholder}\n")
            if _appended:
                _promote_path.write_text(_text + "".join(_appended), encoding="utf-8")
    except Exception:
        pass  # heading injection is best-effort; don't block promotion

    try:
        target_path = await ostk.doc_promote(body.path)
        return {"result": target_path, "promoted_path": target_path, **_readiness_payload}
    except OstkError as e:
        raise HTTPException(status_code=400, detail=str(e))


class SpecClarityFix(BaseModel):
    check: str
    fix: str


_CLARITY_CHECK_SECTION: dict[str, str] = {
    "has_ac_checkboxes": "## Acceptance criteria",
    "no_vague_ac": "## Acceptance criteria",
    "ac_count_threshold": "## Acceptance criteria",
    "has_file_paths": "## Critical files",
    "referenced_files_exist": "## Critical files",
    "in_repo_scope": "## Scope",
    "is_unblocked": "## Blockers",
}


@router.patch("/specs/{spec_path:path}/clarity")
async def patch_spec_clarity(spec_path: str, body: SpecClarityFix):
    """Append user clarification text to the spec then re-run readiness.

    The check name determines which markdown section to append under.
    Returns updated checks so the frontend can refresh the modal live.
    """
    _validate_doc_path(spec_path)

    abs_path = (
        spec_path
        if spec_path.startswith("/") or spec_path.startswith("~")
        else str(_effective_repo_root() / spec_path)
    )
    abs_path = str(Path(os.path.expanduser(abs_path)).resolve())

    if not Path(abs_path).exists():
        raise HTTPException(status_code=404, detail="Spec file not found")

    section_header = _CLARITY_CHECK_SECTION.get(body.check, "## Notes")

    def _add_fix(text: str) -> str:
        if section_header in text:
            return text.replace(section_header, f"{section_header}\n{body.fix}", 1)
        return text.rstrip() + f"\n\n{section_header}\n{body.fix}\n"

    edit_spec_text(abs_path, _add_fix)

    from services.gemini_ready import compute_spec_readiness
    r = compute_spec_readiness(abs_path)
    return {"checks": r.as_dict()["checks"], "ready": r.ready}


class SpecBodyUpdate(BaseModel):
    body: str
    # Revision the editor was opened on. When it no longer matches, the save is
    # refused with 409 so it cannot erase criteria another session checked off.
    expected_revision: Optional[int] = None


@router.patch("/specs/{spec_path:path}/body")
async def patch_spec_body(spec_path: str, body: SpecBodyUpdate):
    """Replace the markdown body of a spec without touching its frontmatter."""
    _validate_doc_path(spec_path)

    abs_path = (
        spec_path
        if spec_path.startswith("/") or spec_path.startswith("~")
        else str(_effective_repo_root() / spec_path)
    )
    abs_path = str(Path(os.path.expanduser(abs_path)).resolve())

    if not Path(abs_path).exists():
        raise HTTPException(status_code=404, detail="Spec file not found")

    def _replace_body(text: str) -> str:
        # Preserve YAML frontmatter (between the opening and closing ---) and
        # replace only the markdown content that follows it.
        if text.startswith("---\n"):
            end = text.find("\n---\n", 4)
            if end != -1:
                return text[: end + 5] + body.body  # include closing ---\n
        return body.body

    try:
        _, new_rev = edit_spec_text(
            abs_path, _replace_body, expected_revision=body.expected_revision
        )
    except SpecRevisionConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail="This spec changed while you were editing it.",
        ) from exc
    return {"ok": True, "spec_revision": new_rev}


class SpecNoAcNeededUpdate(BaseModel):
    no_ac_needed: bool


@router.patch("/specs/{spec_path:path}/no-ac-needed")
async def patch_spec_no_ac_needed(spec_path: str, body: SpecNoAcNeededUpdate):
    """Update the no_ac_needed field in a spec's YAML frontmatter."""
    _validate_doc_path(spec_path)

    abs_path = (
        spec_path
        if spec_path.startswith("/") or spec_path.startswith("~")
        else str(_effective_repo_root() / spec_path)
    )
    abs_path = str(Path(os.path.expanduser(abs_path)).resolve())

    if not Path(abs_path).exists():
        raise HTTPException(status_code=404, detail="Spec file not found")

    def _set_flag(text: str) -> str:
        lines = text.split("\n")
        new_lines: list[str] = []

        in_fm = False
        fm_start_idx = -1
        fm_end_idx = -1

        if lines and lines[0].strip() == "---":
            in_fm = True
            fm_start_idx = 0
            for i in range(1, len(lines)):
                if lines[i].strip() == "---":
                    fm_end_idx = i
                    break

        if fm_start_idx == 0 and fm_end_idx > 0:
            # We have frontmatter. Update or add the key.
            saw_key = False
            for i in range(len(lines)):
                if i > fm_start_idx and i < fm_end_idx:
                    if lines[i].strip().startswith("no_ac_needed:"):
                        indent = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
                        new_lines.append(f"{indent}no_ac_needed: {str(body.no_ac_needed).lower()}")
                        saw_key = True
                        continue

                new_lines.append(lines[i])

                if i == fm_end_idx - 1 and not saw_key:
                    # Add it before the end of frontmatter
                    new_lines.append(f"no_ac_needed: {str(body.no_ac_needed).lower()}")
        else:
            # No frontmatter? Add it.
            new_lines.append("---")
            new_lines.append(f"no_ac_needed: {str(body.no_ac_needed).lower()}")
            new_lines.append("---")
            if lines:
                new_lines.extend(lines)
        return "\n".join(new_lines)

    edit_spec_text(abs_path, _set_flag)
    return {"ok": True, "no_ac_needed": body.no_ac_needed}


class SpecCriterionUpdate(BaseModel):
    text: str
    checked: bool


# Matches any markdown checkbox bullet, checked or not, splitting it into
# the bullet prefix, the checkbox state, and the criterion text so a single
# criterion can be flipped in place without disturbing indentation (→2233).
_AC_CHECKBOX_LINE_RE = re.compile(r"^(\s*[-*]\s*)\[( |x|X)\](\s+)(.+)$")


@router.patch("/specs/{spec_path:path}/criteria")
async def patch_spec_criterion(spec_path: str, body: SpecCriterionUpdate):
    """Tick or untick one acceptance criterion in the spec body (→2233).

    The review step lets the person confirm the criteria they checked
    themselves and leave the rest unchecked. Matching is by the bullet's
    exact text so edits elsewhere in the file cannot flip the wrong box.
    404 when the spec or the criterion text cannot be found.
    """
    _validate_doc_path(spec_path)

    abs_path = (
        spec_path
        if spec_path.startswith("/") or spec_path.startswith("~")
        else str(_effective_repo_root() / spec_path)
    )
    abs_path = str(Path(os.path.expanduser(abs_path)).resolve())

    if not Path(abs_path).exists():
        raise HTTPException(status_code=404, detail="Spec file not found")

    target = body.text.strip()
    marker = "x" if body.checked else " "

    def _flip(text: str) -> str:
        lines = text.split("\n")
        for i, line in enumerate(lines):
            m = _AC_CHECKBOX_LINE_RE.match(line)
            if m and m.group(4).strip() == target:
                lines[i] = f"{m.group(1)}[{marker}]{m.group(3)}{m.group(4)}"
                return "\n".join(lines)
        raise HTTPException(status_code=404, detail="Criterion not found in spec")

    edit_spec_text(abs_path, _flip)
    trace_event(
        "spec_criterion_toggle", spec_path=spec_path, checked=body.checked
    )
    return {"ok": True, "text": target, "checked": body.checked}


class SpecTitleUpdate(BaseModel):
    title: str


@router.patch("/specs/{spec_path:path}/title")
async def patch_spec_title(spec_path: str, body: SpecTitleUpdate):
    """Update the title field in a spec's YAML frontmatter and its H1 heading."""
    _validate_doc_path(spec_path)

    new_title = body.title.strip()
    if not new_title:
        raise HTTPException(status_code=422, detail="Title cannot be empty")

    abs_path = (
        spec_path
        if spec_path.startswith("/") or spec_path.startswith("~")
        else str(_effective_repo_root() / spec_path)
    )
    abs_path = str(Path(os.path.expanduser(abs_path)).resolve())

    if not Path(abs_path).exists():
        raise HTTPException(status_code=404, detail="Spec file not found")

    def _set_title(text: str) -> str:
        lines = text.split("\n")
        new_lines: list[str] = []
        in_fm = bool(lines and lines[0].strip() == "---")
        saw_fm_end = False
        h1_updated = False

        for i, line in enumerate(lines):
            if in_fm and not saw_fm_end:
                stripped = line.strip()
                if stripped.startswith("title:"):
                    indent = line[: len(line) - len(line.lstrip())]
                    new_lines.append(f"{indent}title: {new_title}")
                    continue
                if stripped == "---" and new_lines:
                    saw_fm_end = True
                    in_fm = False
            elif saw_fm_end and not h1_updated and line.startswith("# "):
                new_lines.append(f"# {new_title}")
                h1_updated = True
                continue
            new_lines.append(line)
        return "\n".join(new_lines)

    edit_spec_text(abs_path, _set_title)
    return {"ok": True, "title": new_title}


class SpecClarifySuggestBody(BaseModel):
    check: str


@router.post("/specs/{spec_path:path}/clarity/suggest")
async def spec_clarity_suggest(spec_path: str, body: SpecClarifySuggestBody):
    """Return an AI-proposed fix for a failing spec readiness check.

    Does NOT persist anything. The caller previews the suggestion and
    decides whether to apply it via ``PATCH /specs/{path}/clarity``.
    """
    _validate_doc_path(spec_path)

    abs_path = (
        spec_path
        if spec_path.startswith("/") or spec_path.startswith("~")
        else str(_effective_repo_root() / spec_path)
    )
    abs_path = str(Path(os.path.expanduser(abs_path)).resolve())

    if not Path(abs_path).exists():
        raise HTTPException(status_code=404, detail="Spec file not found")

    file_text = Path(abs_path).read_text(encoding="utf-8")

    # Extract H1 title for the prompt context
    import re as _re
    title_m = _re.search(r"^#\s+(.+)$", file_text, _re.MULTILINE)
    spec_title = title_m.group(1).strip() if title_m else spec_path

    context = {
        "kind": "spec",
        "title": spec_title,
        "description": file_text[:500],
        "file_text": file_text,
        "failing_check": body.check,
    }

    try:
        from services.clarity_suggest import suggest_clarification
        result = await suggest_clarification(body.check, context)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"AI suggestion failed: {e}")

    return result


@router.post("/specs/{spec_path:path}/unlock")
async def unlock_spec(spec_path: str):
    """Move a ready plan back to draft so the user can edit acceptance criteria.

    Moves the file from ``docs/spec/<name>.md`` or ``~/.youros/specs/<name>.md``
    to ``docs/draft/<name>.md`` and flips the ``status:`` front matter field
    from ``spec`` to ``draft``. This is the inverse of promote.
    """
    from services import ostk as ostk_module

    _validate_doc_path(spec_path)
    
    # Expand ~ for absolute path check
    abs_source = Path(os.path.expanduser(spec_path))
    is_user_local = str(abs_source).startswith(str(ostk_module.USER_SPECS_DIR))

    if not (spec_path.startswith("docs/spec/") or is_user_local):
        raise HTTPException(
            status_code=400,
            detail="Only plans in the ready state can be unlocked.",
        )
    
    if is_user_local:
        source = abs_source
        # User-local specs unlock back to ostk_module.USER_DRAFTS_DIR, not docs/draft/ in the repo.
        target = ostk_module.USER_DRAFTS_DIR / source.name
        target_rel = str(target)
    else:
        source = (_effective_repo_root() / spec_path).resolve()
        target_rel = spec_path.replace("docs/spec/", "docs/draft/", 1)
        target = (_effective_repo_root() / target_rel).resolve()
        # Safety: legacy target must live under docs/draft/
        draft_root = (_effective_repo_root() / "docs" / "draft").resolve()
        if not target.is_relative_to(draft_root):
            raise HTTPException(status_code=400, detail="Invalid target path")

    if not source.exists():
        raise HTTPException(status_code=404, detail="Plan not found")
    
    target.parent.mkdir(parents=True, exist_ok=True)
    # Flip the status field in front matter. doc_promote writes
    # "status: spec"; unlock reverses that. We also strip any
    # promoted_at line so the new draft looks freshly-drafted.
    def _move_to_draft(text: str) -> str:
        new_lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("status:") and "spec" in stripped:
                new_lines.append("status: draft")
            elif stripped.startswith("promoted_at:"):
                # Drop the promoted_at marker when returning to draft.
                continue
            else:
                new_lines.append(line)
        target.write_text("\n".join(new_lines) + ("\n" if text.endswith("\n") else ""))
        source.unlink()
        return text

    # Hold the spec's lock across the move so an update landing at the same
    # moment is carried into the draft instead of being dropped.
    edit_spec_text(source, _move_to_draft)
    return {"result": target_rel, "path": target_rel}


@router.post("/specs/decompose")
async def decompose_spec(body: SpecDecompose):
    """No-op: spec progress derives from file checkboxes, not ledger rows.

    Decomposing a spec into task-ledger rows is no longer part of the promote
    flow (→2938). Progress is computed from the spec file's own - [ ] / - [x]
    checkboxes via _parse_acceptance_criteria. Builder tasks are created
    explicitly via /specs/{path}/build when the user clicks Build.
    """
    _validate_doc_path(body.path)
    return {"result": "ok", "task_ids": []}


class DecomposeKernelBody(BaseModel):
    auto: bool = False


@router.post("/specs/{spec_path:path}/decompose-kernel")
async def decompose_spec_kernel(spec_path: str, body: DecomposeKernelBody):
    """Decompose a spec into sub-tasks via the ostk kernel.

    Unlike /specs/decompose (which always passes --auto), this endpoint
    lets the caller control whether ostk runs non-interactively. Pass
    ``auto: true`` to skip confirmation prompts.
    """
    _validate_doc_path(spec_path)
    if start_records.is_active(_plan_key(spec_path)):
        raise HTTPException(
            status_code=409, detail="This plan is being built. Wait for it to finish, then try again."
        )
    try:
        result = await ostk.doc_decompose(spec_path, auto=body.auto)
        if isinstance(result, dict):
            raw_ids = result.get("task_ids") or []
            if isinstance(raw_ids, list) and raw_ids:
                origin_id = _resolve_origin_plan_id_for_spec(spec_path)
                _record_tasks_origin_plan(
                    [str(tid) for tid in raw_ids if tid], origin_id
                )
        return result
    except OstkError as e:
        if any(word in str(e).lower() for word in ("timed out", "unavailable", "connection")):
            raise HTTPException(
                status_code=503,
                detail="The AI service is not responding right now. Please try again in a moment.",
            )
        raise HTTPException(status_code=400, detail=str(e))


class SpecFromTask(BaseModel):
    task_id: str


@router.post("/specs/from-task")
async def create_spec_from_task(body: SpecFromTask):
    """Create a spec draft from an existing task.

    Reads the task's title and description, creates a draft via ostk,
    then uses AI to generate acceptance criteria and appends them to
    the draft body. One click from task to spec.
    """
    try:
        tasks = await ostk.list_tasks()
        task = None
        for t in tasks:
            if str(t.get("id", "")).lstrip("→") == body.task_id.lstrip("→"):
                task = t
                break
        if not task:
            raise HTTPException(status_code=404, detail=f"Task {body.task_id} not found.")

        title = task.get("title", "Untitled")
        description = task.get("description", "")

        # Create the draft directly in ostk_module.USER_DRAFTS_DIR (→2104 pattern).
        from services.spec_templates import canonical_spec_template_body as _tmpl_body
        _slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80] or "untitled"
        ostk_module.USER_DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
        _draft_file = ostk_module.USER_DRAFTS_DIR / f"{_slug}.md"
        _draft_file.write_text(
            f"---\ntitle: {title}\nstatus: draft\n---\n\n" + _tmpl_body()
        )
        result = str(_draft_file)

        # Auto-generate acceptance criteria
        try:
            from services.ai_backend import get_ai_client

            client = await get_ai_client()
            if client is not None:
                prompt_text = f"Write a short spec and acceptance criteria for this feature: \"{title}\""
                if description:
                    prompt_text += f"\n\nContext: {description}"
                prompt_text += (
                    "\n\nFormat:\n"
                    "## What we want\n"
                    "(2-3 sentences describing the feature)\n\n"
                    "## Acceptance criteria\n"
                    "- [ ] (criterion 1)\n"
                    "- [ ] (criterion 2)\n"
                    "(4-6 criteria total)\n\n"
                    "Keep it concise. Plain language. No jargon."
                )
                response = await client.messages.create(
                    model=AC_DRAFT_MODEL,
                    max_tokens=300,
                    messages=[{"role": "user", "content": prompt_text}],
                )
                ac_text = response.content[0].text.strip()

                draft_path = result.strip()
                full_path = Path(draft_path)  # already absolute in ostk_module.USER_DRAFTS_DIR
                if full_path.exists():
                    content = full_path.read_text()
                    content = content.rstrip() + "\n\n" + ac_text + "\n"
                    full_path.write_text(content)
        except Exception:
            pass

        return {"result": result, "task_id": body.task_id, "title": title}
    except OstkError as e:
        raise HTTPException(status_code=400, detail=str(e))


class SpecFromRoadmapLine(BaseModel):
    roadmap_path: str
    initiative_text: str
    title: Optional[str] = None
    kind: str = "task"  # "task" (default) or "spec"


@router.post("/specs/from-roadmap-line")
async def create_spec_from_roadmap_line(body: SpecFromRoadmapLine):
    """Create a task or a ready plan from a single roadmap initiative line.

    When kind='task' (default): validates the roadmap file exists, then
    adds a task using the initiative text as the title. Fast path.

    When kind='spec': drafts a plan whose goal is the initiative text,
    lets acceptance criteria generation run in the background, and
    auto-promotes the draft to ready.

    Raises 404 when the roadmap file is missing (bad frontend state).
    """
    # Validate the roadmap path exists. Keep the check broad so both
    # files under ``~/.youros/files`` (the normal Roadmap output) and any
    # absolute path the frontend sends back work. This is a read-only
    # lookup, not a write; we only need to be sure the file is real
    # before we spend model tokens on acceptance criteria.
    raw_path = (body.roadmap_path or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail="Roadmap path is required")
    try:
        roadmap_file = Path(raw_path).expanduser().resolve()
    except Exception:
        raise HTTPException(status_code=404, detail=f"Roadmap not found: {raw_path}")
    if not roadmap_file.exists() or not roadmap_file.is_file():
        raise HTTPException(status_code=404, detail=f"Roadmap not found: {raw_path}")

    initiative = (body.initiative_text or "").strip()
    if not initiative:
        raise HTTPException(
            status_code=400,
            detail="Initiative text is required to create a plan.",
        )

    # Title: caller-supplied or the initiative text itself, clipped so
    # the filename stays reasonable. Plain language.
    title = (body.title or initiative).strip()
    if len(title) > 80:
        title = title[:77].rstrip() + "..."

    if body.kind == "task":
        try:
            payload = await _create_needle(title, description=initiative)
        except OstkError as e:
            raise HTTPException(status_code=400, detail=str(e))
        trace_event("needle_created", title=title, source="from-roadmap-line", task_id=payload.get("task_id"))
        return {**payload, "title": title, "roadmap_path": raw_path}

    # Create the draft directly in ostk_module.USER_DRAFTS_DIR (→2104 pattern).
    from services.spec_templates import canonical_spec_template_body as _tmpl_body
    _slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80] or "untitled"
    ostk_module.USER_DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    _draft_file = ostk_module.USER_DRAFTS_DIR / f"{_slug}.md"
    _draft_file.write_text(
        f"---\ntitle: {title}\nstatus: draft\n---\n\n" + _tmpl_body()
    )
    draft_path = str(_draft_file)

    full_path = Path(draft_path)  # already absolute in ostk_module.USER_DRAFTS_DIR

    # Write the initiative as the plan goal with a short header that
    # links back to the source roadmap by its basename. Keeps the plan
    # self describing when the user opens it later.
    header_written = False
    if full_path.exists():
        existing = full_path.read_text()
        header = f"## From roadmap: {roadmap_file.name}\n\n{initiative}\n\n"
        existing = existing.rstrip() + "\n\n" + header
        full_path.write_text(existing)
        header_written = True

    # Background AC generation + auto-promote.
    #
    # Return fast (this endpoint used to block 2-8s on the Anthropic
    # call, which is what "Generating acceptance criteria..." spinner
    # was measuring). Now we schedule the AC call as a background task
    # and return immediately with status="draft". When the AC response
    # lands, the background task appends it to the draft file and calls
    # ostk.doc_promote, flipping the on-disk status to "spec". The
    # frontend's per-second Specs poll picks up the status flip and the
    # pending-spec shimmer resolves automatically.
    #
    # Safe-by-default: if the Anthropic key is missing or the call
    # errors, the draft stays as-is and the user can hand-edit + promote
    # from the Specs page. Any exception is swallowed to stop it from
    # killing the event loop — the task is fire-and-forget.
    async def _finish_ac_and_promote() -> None:
        if not header_written:
            return
        try:
            from services.ai_backend import get_ai_client

            client = await get_ai_client()
            if client is None:
                return
            response = await client.messages.create(
                model=AC_DRAFT_MODEL,
                max_tokens=250,
                system=[{
                    "type": "text",
                    "text": _ac_generation_system(),
                    "cache_control": {"type": "ephemeral"},
                }],
                messages=[
                    {
                        "role": "user",
                        "content": _ac_generation_user(
                            initiative, from_roadmap=True
                        ),
                    }
                ],
            )
            ac_text = response.content[0].text.strip()
            content = full_path.read_text()
            content = content.rstrip() + "\n\n" + ac_text + "\n"
            full_path.write_text(content)
            if "- [ ]" in ac_text:
                try:
                    await ostk.doc_promote(draft_path)
                except OstkError:
                    pass
        except Exception:
            logger.exception(
                "from_roadmap_line: background AC generation failed for %s",
                draft_path,
            )

    import asyncio as _asyncio
    try:
        _asyncio.create_task(_finish_ac_and_promote())
    except Exception:
        logger.exception(
            "from_roadmap_line: could not schedule AC background task"
        )

    return {
        "result": str(full_path),
        # status="draft" because AC generation is still in flight. The
        # Specs page's 1s poll picks up the flip to "spec" (ready) when
        # the background task finishes and promotes. Frontend pending-
        # spec rows already render a generating state while the server
        # walks the background task through to auto-promote.
        "status": "draft",
        "promoted_path": None,
        "title": title,
        "roadmap_path": raw_path,
    }


@router.get("/specs/{spec_path:path}/tasks")
async def get_spec_tasks(spec_path: str):
    """Return all tasks linked to a spec, with their current status.

    Reads the spec's ``tasks:`` front matter field and fetches each
    task's current status from ostk.  Also returns the active claims
    array so the UI can render the terminal-agent status note (→1422).
    """
    _validate_doc_path(spec_path)
    try:
        tasks = await ostk.spec_tasks(spec_path)
    except OstkError as e:
        raise HTTPException(status_code=404, detail=str(e))

    # Attach the builder agent assigned to each open task so the Specs
    # page can render live progress: spinner + agent name while the
    # task is open, a green checkmark with the builder name once closed.
    enriched = []
    for t in tasks:
        task_id = str(t.get("id", "")).lstrip("\u2192")
        agent_name = _task_assignments.get(task_id)
        enriched.append({**t, "assigned_agent": agent_name})
    return {"tasks": enriched, "claims": _spec_claims.get(spec_path, [])}


class _ClaimBody(BaseModel):
    agent: str
    source: str = "agent"  # build | wrapper | agent | slash | passive


@router.post("/specs/{spec_path:path}/claim")
async def claim_spec(spec_path: str, body: _ClaimBody):
    """Register a claim that work on this spec has started.

    Ensures the spec is decomposed (one Haiku call if needed), records
    a claim entry so the spec status flips to ``in-progress`` even when
    work is happening in a terminal session rather than through the
    in-app Build button.

    Returns the task_ids list so the caller knows what tasks exist.
    See spec-auto-status.md §4 for the active-claim paths (→1422).
    """
    _validate_doc_path(spec_path)
    spec_full_path = _effective_repo_root() / spec_path
    if not spec_full_path.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")

    tasks = await _ensure_decomposed(spec_path)
    task_ids = [str(t.get("id", "")).lstrip("\u2192") for t in tasks]

    from datetime import datetime, timezone as _tz
    claim: dict = {
        "agent": body.agent,
        "source": body.source,
        "started_at": datetime.now(_tz.utc).isoformat(),
        "task_ids": task_ids,
    }

    if spec_path not in _spec_claims:
        _spec_claims[spec_path] = []
    _spec_claims[spec_path].append(claim)

    # Register task → spec_path in _spec_task_origin so the auto-advance
    # hook fires when these tasks later close. build_spec does this too
    # (line ~3025), but claim_spec is the only entry point for the
    # claim+direct-agent flow where build_spec is never called. Without
    # this registration, _advance_spec_status_if_all_builder_tasks_closed_async
    # returns None immediately for every task close (S015 root cause).
    if task_ids:
        abs_spec = Path(os.path.expanduser(spec_path))
        _register_spec_tasks_in_origin(
            str(abs_spec) if abs_spec.is_absolute() else spec_path,
            task_ids,
        )
        origin_id = _resolve_origin_plan_id_for_spec(spec_path)
        _record_tasks_origin_plan(task_ids, origin_id)

    _save_assignments()

    return {"task_ids": task_ids, "claim": claim}


# ─── plain-language release notes generation (→2519) ─────────────────────────

_JARGON_RE = re.compile(
    r'\b\w+\.(py|tsx?|sh|md)\b'   # file extensions
    r'|\b[0-9a-f]{7,40}\b'         # commit hashes
    r'|\btest_\w+'                  # test function names
    r'|\w+\.test\.\w+'              # test file names
)


def _fallback_release_notes(ac_texts: list[str]) -> list[str]:
    """Deterministic plain-language bullets when LLM is unavailable.

    Keeps ACs that contain no file paths, commit hashes, or test identifiers,
    truncates each to its first sentence, and caps at five bullets.
    """
    bullets: list[str] = []
    for text in ac_texts:
        if _JARGON_RE.search(text):
            continue
        first = re.split(r"[.!?]", text, maxsplit=1)[0].strip()
        if first:
            bullets.append(first)
        if len(bullets) >= 5:
            break
    return bullets or ["Your feature is built and ready to try."]


class _SyncClaude:
    """Blocking ``messages.create`` on whichever Claude account was chosen.

    Release notes are written from worker threads and plain functions, so
    each call runs in its own short-lived event loop.
    """

    class messages:  # noqa: N801 - mirrors the SDK's shape
        @staticmethod
        def create(**kwargs):
            from concurrent.futures import ThreadPoolExecutor

            from services.ai_backend import get_ai_client

            async def _ask():
                client = await get_ai_client()
                if client is None:
                    raise RuntimeError("No Claude account is connected")
                return await client.messages.create(**kwargs)

            with ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, _ask()).result()


def _make_anthropic_client():
    """Return a blocking client for the Claude account the person chose."""
    return _SyncClaude()


def generate_release_notes(spec_title: str, ac_texts: list[str]) -> list[str]:
    """Generate 3–5 plain-language bullets describing what the user can now do.

    Calls Claude Haiku with a strict prompt. Falls back to deterministic
    filtering if the API is unavailable. Generated once per spec at completion
    time; callers must persist the result to avoid re-generating on every poll.
    """
    try:
        client = _make_anthropic_client()
        prompt = (
            f"Spec: {spec_title}\n\n"
            "Acceptance criteria:\n"
            + "\n".join(f"- {t}" for t in ac_texts[:10])
            + "\n\nWrite 3 to 5 short bullets describing what the user can NOW DO. "
            "Rules: start each bullet with a verb such as 'You can', "
            "plain English only, no file paths, no commit hashes, no test names, "
            "no em-dashes, no technical jargon. Each bullet is one sentence. "
            "Return ONLY the bullets, one per line, no numbering or bullet symbols."
        )
        response = client.messages.create(
            model=AC_DRAFT_MODEL,
            max_tokens=300,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = response.content[0].text.strip()
        bullets = [
            line.lstrip("••-* ").strip()
            for line in raw.split("\n")
            if line.strip()
        ]
        bullets = [b for b in bullets if b][:5]
        if bullets:
            return bullets
    except Exception:
        logger.info("generate_release_notes: LLM unavailable, using deterministic fallback")
    return _fallback_release_notes(ac_texts)


def _fire_spec_complete_notification(spec_path: str) -> None:
    """Emit the "Spec done" persistent notification for a completed spec.

    Single source of truth for the notification shape so both code paths
    that detect completion (explicit ``/verify`` and the automatic
    all-builder-tasks-closed advancer) produce identical rows. The
    ``target`` key dedupes repeat fires for the same spec, so firing
    from both paths on the same run collapses to a single bell row
    instead of two.

    Best-effort. Never raises to the caller; a flaky notifications layer
    must not break the spec-status flip or the verify response.
    """
    try:
        from services.notifications import notifications_service as _notif
        from pathlib import Path as _Path

        title_from_path = _Path(spec_path).stem.replace("-", " ").strip() or "Spec"

        # Generate plain-language release notes once at completion time.
        # Try to find and read the spec so we have AC text to summarise.
        release_notes: list[str] = []
        try:
            candidate = (
                _Path(spec_path) if _Path(spec_path).is_absolute()
                else _effective_repo_root() / os.path.expanduser(spec_path)
            )
            if not candidate.exists():
                # Also try user specs dir (tilde paths like ~/.youros/specs/...)
                candidate = ostk_module.USER_SPECS_DIR / _Path(spec_path).name
            if candidate.exists():
                doc = ostk._parse_doc_frontmatter(candidate, "spec")
                # Only generate if we don't already have notes persisted
                existing = doc.get("release_notes") or []
                if existing:
                    release_notes = existing
                else:
                    ac_texts = [a["text"] for a in doc.get("acceptance_criteria", []) if a.get("text")]
                    release_notes = generate_release_notes(title_from_path, ac_texts)
                    ostk._write_release_notes_to_frontmatter(candidate, release_notes)
        except Exception:
            logger.info("spec_complete: could not generate release_notes for %s", spec_path)

        first_bullet = release_notes[0] if release_notes else (
            f"{title_from_path} is built and ready to try."
        )

        _notif.add(
            type="spec_complete",
            title="Your feature is live",
            body=first_bullet,
            action_label="Open spec",
            action_url=f"/specs?expand={spec_path}",
            metadata={
                "spec_path": spec_path,
                "kind": "spec_complete",
            },
            target=f"spec_complete:{spec_path}",
        )
    except Exception:
        logger.exception(
            "spec_complete notification emit failed for %s", spec_path
        )


@router.post("/specs/{spec_path:path}/verify")
async def verify_spec(spec_path: str, fresh: bool = False):
    """Verify a spec's acceptance criteria against linked task status.

    With fresh=True (E4): runs with a new assistant that sees only the
    requirements and referenced tests, not the original implementation.
    Returns informational {fresh, ok, summary} and never fires notifications.

    Without fresh=True: checks task statuses and fires a notification
    when all criteria are met.
    """
    _validate_doc_path(spec_path)
    if fresh:
        return await _fresh_verify_spec(spec_path)
    try:
        result = await ostk.spec_verify(spec_path)
    except OstkError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if isinstance(result, dict) and result.get("all_met") is True:
        _fire_spec_complete_notification(spec_path)
    return result


async def _fresh_verify_spec(spec_path: str) -> dict:
    """E4 fresh-eyes verify: reads only spec requirements + referenced test files.

    The LLM call is given only the AC requirements and test content, so
    the assistant that built the work is never the one that signs off.
    Informational only, never blocks, never fires completion notifications.
    """
    candidate_roots = [
        _effective_repo_root() / spec_path,
        youros_home() / "specs" / spec_path,
        youros_home() / "drafts" / spec_path,
    ]
    full_path: Optional[Path] = None
    for p in candidate_roots:
        if p.exists():
            full_path = p
            break
    if full_path is None:
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")
    try:
        text = full_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise HTTPException(status_code=404, detail=f"Could not read spec: {spec_path}")

    requirements = _extract_requirements_for_fresh(text)
    test_context = _collect_test_context_for_fresh(text)
    prompt = _build_fresh_verify_prompt(requirements, test_context)

    try:
        from services.ai_backend import get_ai_client

        client = await get_ai_client()
        if client is None:
            raise RuntimeError("No Claude account is connected")
        response = await client.messages.create(
            model=AC_DRAFT_MODEL,
            max_tokens=400,
            system=(
                "You are an independent reviewer who has not seen the implementation. "
                "Read the requirements and tests provided, then state briefly which "
                "requirements appear to be tested, which have no test, and whether any "
                "tests go beyond the listed requirements. Be factual and brief."
            ),
            messages=[{"role": "user", "content": prompt}],
        )
        assessment = response.content[0].text.strip()
        return {"fresh": True, "ok": True, "summary": assessment[:400], "model": AC_DRAFT_MODEL}
    except Exception as exc:
        logger.warning("fresh_verify: LLM call failed for %r: %s", spec_path, exc)
        return {
            "fresh": True,
            "ok": False,
            "summary": "Fresh review could not run (no API key or error).",
            "model": AC_DRAFT_MODEL,
        }


def _extract_requirements_for_fresh(spec_text: str) -> str:
    """Return the AC section of a spec (or body without frontmatter if no AC heading)."""
    lines = spec_text.split("\n")
    ac_start: Optional[int] = None
    ac_end = len(lines)
    for idx, line in enumerate(lines):
        if _AC_HEADING_RE.match(line):
            ac_start = idx
            break
    if ac_start is None:
        in_fm = False
        fm_done = False
        result_lines: list[str] = []
        for line in lines:
            if not fm_done and line.strip() == "---":
                in_fm = not in_fm
                if not in_fm:
                    fm_done = True
                continue
            if fm_done or not in_fm:
                result_lines.append(line)
        return "\n".join(result_lines)[:2000]
    for idx in range(ac_start + 1, len(lines)):
        if _ANY_HEADING_RE.match(lines[idx]):
            ac_end = idx
            break
    return "\n".join(lines[ac_start:ac_end])


_FRESH_ANN_RE = re.compile(
    r"\(\s*test:\s*([^,)]+?)(?:,\s*covers:\s*([^)]+))?\s*\)",
    re.IGNORECASE,
)


def _collect_test_context_for_fresh(spec_text: str) -> str:
    """Read test files referenced via E2 AC annotations."""
    test_paths: set[str] = set()
    for m in _FRESH_ANN_RE.finditer(spec_text):
        test_ref = m.group(1).strip()
        test_path_str = test_ref.split("::")[0].strip()
        if test_path_str:
            test_paths.add(test_path_str)
    if not test_paths:
        return ""
    parts = []
    for tp in sorted(test_paths):
        full = _effective_repo_root() / tp
        if full.exists():
            try:
                content = full.read_text(encoding="utf-8", errors="replace")
                parts.append(f"--- {tp} ---\n{content[:1500]}")
            except OSError:
                pass
    return "\n\n".join(parts)


def _build_fresh_verify_prompt(requirements: str, test_context: str) -> str:
    if test_context:
        return (
            f"Requirements:\n{requirements}\n\n"
            f"Tests:\n{test_context}\n\n"
            "For each requirement, note whether a test covers it."
        )
    return (
        f"Requirements:\n{requirements}\n\n"
        "No test files were referenced in this spec. "
        "Note which requirements appear to have no automated test coverage."
    )


# Matches a markdown unchecked checkbox bullet. Permissive so specs
# authored with varying indentation or ``*`` bullets still yield tasks:
#
#   - leading whitespace allowed (nested lists, soft-wrapped templates)
#   - ``-`` or ``*`` as the bullet marker
#   - any amount of whitespace between the marker and ``[ ]``
#   - at least one space after ``[ ]`` before the bullet text
#
# The captured group is the bullet text with surrounding whitespace.
_UNCHECKED_AC_RE = re.compile(r"^\s*[-*]\s*\[ \]\s+(.+)")

# Matches a markdown ``## Acceptance criteria`` heading (case-insensitive,
# any heading depth >= 2). Used to scope the bullet scan to the section
# the user intends as criteria, so prose bullets that happen to live
# elsewhere in the spec body do not become builder tasks.
_AC_HEADING_RE = re.compile(r"^\s{0,3}#{2,}\s+acceptance\s+criteria\b", re.I)

# Matches any subsequent ``##`` heading; used to bound the AC section.
_ANY_HEADING_RE = re.compile(r"^\s{0,3}#{2,}\s+")


def _parse_unchecked_ac_bullets(spec_body: str) -> list[str]:
    """Return the text of every unchecked AC checkbox bullet in a spec body.

    Scoping: if the body contains a ``## Acceptance Criteria`` heading
    (case-insensitive), only the lines between that heading and the
    next ``##`` heading are scanned. Otherwise the whole body is
    scanned. This keeps prose ``- [ ]`` bullets from earlier sections
    (for example, checklists in a "What we want" narrative) out of the
    task list the AC fallback creates.

    Regex: see ``_UNCHECKED_AC_RE`` above. Already-checked ``- [x]``
    bullets are skipped because the fallback only needs to create
    builders for work that is still open.
    """
    lines = spec_body.split("\n")

    # Find the "## Acceptance Criteria" heading, if any, and scope the
    # scan to its section. If no such heading is present, fall back to
    # scanning the entire body so template specs that forget the
    # heading still produce tasks.
    start = 0
    end = len(lines)
    ac_start: Optional[int] = None
    for idx, line in enumerate(lines):
        if _AC_HEADING_RE.match(line):
            ac_start = idx + 1
            break
    if ac_start is not None:
        start = ac_start
        for idx in range(ac_start, len(lines)):
            if _ANY_HEADING_RE.match(lines[idx]):
                end = idx
                break

    bullets: list[str] = []
    for line in lines[start:end]:
        match = _UNCHECKED_AC_RE.match(line)
        if match:
            text = match.group(1).strip()
            if text:
                bullets.append(text)
    return bullets


async def _build_fallback_from_acceptance_criteria(
    spec_path: str,
) -> list[dict]:
    """Create one builder task per unchecked AC bullet and return configs.

    Reads the spec file, parses the body for ``- [ ]`` bullets, calls
    ``ostk.add_task`` per bullet (capturing the returned task id),
    writes the new ids back to the spec's frontmatter via
    ``ostk._write_tasks_to_frontmatter`` so state stays consistent, and
    returns a list of agent-config dicts in the same shape that
    ``ostk.spec_build`` emits so the existing spawn loop can consume
    them unchanged.
    """
    full = _effective_repo_root() / spec_path
    if not full.exists():
        return []

    # Parse body out of the file so we do not re-run frontmatter logic
    # from ostk. The body is everything after the closing "---" line of
    # the YAML front matter; if no front matter is present, the entire
    # file is the body.
    text = full.read_text()
    lines = text.split("\n")
    body = text
    if lines and lines[0].strip() == "---":
        end = None
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                end = i
                break
        if end is not None:
            body = "\n".join(lines[end + 1:])

    bullets = _parse_unchecked_ac_bullets(body)
    if not bullets:
        return []

    spec_name = Path(spec_path).stem
    # Serial (not parallel) task creation. A prior attempt parallelized
    # these with asyncio.gather to save ~300ms on the click-to-spawn
    # window, but concurrent subprocesses raced for the ostk task
    # counter lock, so bullets[i] no longer reliably got task_id
    # (first_id + i). Serial preserves the one-task-per-bullet mapping.
    configs: list[dict] = []
    created_ids: list[str] = []
    for idx, bullet_text in enumerate(bullets):
        description = f"AC for spec {spec_path}: {bullet_text}"
        try:
            raw = await ostk.add_task(
                title=bullet_text,
                priority="P1",
                description=description,
                ac=bullet_text,
            )
        except OstkError as exc:
            logger.warning(
                "build_spec AC fallback: add_task failed for '%s': %s",
                bullet_text, exc,
            )
            continue
        task_id = ""
        for line in (raw or "").split("\n"):
            m = re.search(r"(?:->|\u2192)(\d+)", line)
            if m:
                task_id = m.group(1)
                break
        if not task_id:
            stripped_raw = (raw or "").strip().lstrip("\u2192").lstrip("-> ")
            if stripped_raw.isdigit():
                task_id = stripped_raw
        if not task_id:
            logger.warning(
                "build_spec AC fallback: could not parse task id from '%s'",
                raw,
            )
            continue
        created_ids.append(task_id)
        agent_name = f"spec-{spec_name}-{task_id}"
        prompt = (
            f"You are building task {task_id}: {bullet_text}\n\n"
            f"## Spec\n\n{body.strip()}\n\n"
            "## Instructions\n\n"
            "- Complete the task described above.\n"
            "- Edit files directly. Do NOT run `ostk commit` or "
            "`ostk work close` .  those calls can lag under load. The "
            "spec router closes the task for you via HTTP when you "
            "finish.\n"
        )
        configs.append({
            "name": agent_name,
            "task_id": task_id,
            "task_title": bullet_text,
            "prompt": prompt,
        })

    # Persist the new ids into the spec's frontmatter so subsequent
    # list_docs / spec_tasks calls see the link and do not double-create
    # on a second Build it click.
    if created_ids:
        origin_id = _resolve_origin_plan_id_for_spec(spec_path, spec_text=text)
        _record_tasks_origin_plan(created_ids, origin_id)
        try:
            ostk._write_tasks_to_frontmatter(spec_path, created_ids)
        except Exception:
            logger.exception(
                "build_spec AC fallback: frontmatter write failed for %s",
                spec_path,
            )

    return configs


def _resolve_repo_path_for_spec_task(
    task_id: str, spec_path: Optional[str] = None
) -> Optional[str]:
    """Return the linked repository path for a spec-builder task if known."""
    norm = str(task_id or "").strip().lstrip("\u2192")
    if norm and norm in _task_repo_paths:
        return _task_repo_paths[norm]
    sp = spec_path or (_spec_task_origin.get(norm) if norm else None)
    if sp:
        try:
            full = _effective_repo_root() / os.path.expanduser(sp)
            if full.is_file():
                rp = read_frontmatter_value(
                    full.read_text(encoding="utf-8", errors="replace"), "repo_path"
                ).strip()
                if rp:
                    return rp
        except OSError:
            pass
    return None


async def close_spec_builder_task(
    agent_name: str,
    task_id: Optional[str] = None,
) -> Optional[str]:
    """Close the builder task tied to ``agent_name`` (or ``task_id``) and advance spec status.

    Called from ``agents.mark_agent_complete`` (when the review gate is off) or
    from ``agents_finish.merge_and_reap_agent_endpoint`` (when the review gate
    is on). Accepts an optional ``task_id`` so revision rounds with a new agent
    name still close the original spec task on merge.
    """
    target_tid: Optional[str] = None
    for tid, aname in _task_assignments.items():
        if aname == agent_name:
            target_tid = tid
            break
    if not target_tid and task_id:
        norm = str(task_id).strip().lstrip("\u2192")
        if norm in _task_assignments or norm in _spec_task_origin:
            target_tid = norm
    if not target_tid:
        return None
    linked_repo = _resolve_repo_path_for_spec_task(target_tid)
    with _pinned_project_root(linked_repo):
        try:
            await ostk.close_task(target_tid, closed_reason="completed")
        except Exception:
            logger.exception(
                "close_spec_builder_task: ostk close failed for task %s agent %s (continuing to advance spec)",
                target_tid,
                agent_name,
            )
        try:
            await _advance_spec_status_if_all_builder_tasks_closed_async(target_tid)
        except Exception:
            logger.exception(
                "close_spec_builder_task: spec-status advance failed for task %s",
                target_tid,
            )
    return target_tid


async def _advance_spec_status_if_all_builder_tasks_closed_async(
    task_id: str,
) -> Optional[str]:
    """Async version of the spec-status advancer. See sync docstring.

    Returns the spec path whose status was flipped to ``done``, or
    ``None`` if the flip did not fire. Never raises to callers; swallows
    IO errors so task close always succeeds even if the status write
    fails (the next list_docs run will still render an accurate
    computed status from task state).
    """
    norm_tid = str(task_id or "").lstrip("\u2192")
    spec_path = _spec_task_origin.get(norm_tid)
    if not spec_path:
        return None

    sibling_ids = [
        tid for tid, sp in _spec_task_origin.items() if sp == spec_path
    ]
    if not sibling_ids:
        return None

    linked_repo = _resolve_repo_path_for_spec_task(norm_tid, spec_path=spec_path)
    with _pinned_project_root(linked_repo):
        try:
            all_tasks = await ostk.list_tasks()
        except OstkError:
            return None
        status_by_id: dict[str, str] = {}
        for t in all_tasks:
            raw = t.get("id")
            norm = str(raw or "").lstrip("\u2192")
            if norm:
                status_by_id[norm] = t.get("status", "open")

        for tid in sibling_ids:
            effective = status_by_id.get(tid, "deleted")
            if effective not in ("closed", "deleted"):
                return None

        # Item 22: respect Require review before marking the spec complete.
        if _spec_has_pending_review(spec_path, sibling_ids):
            return None

        full = _effective_repo_root() / os.path.expanduser(spec_path)
        if not full.exists():
            return None
        from datetime import datetime as _dt, timezone as _tz

        completed_at = _dt.now(_tz.utc).isoformat()
        flipped = False

        def _complete(text: str) -> str:
            nonlocal flipped
            lines = text.split("\n")
            if not (lines and lines[0].strip() == "---"):
                return text
            for i, line in enumerate(lines[1:], 1):
                stripped = line.strip()
                if stripped == "---":
                    break
                if not stripped.startswith("status:"):
                    continue
                current_val = stripped[len("status:"):].strip().strip('"').strip("'")
                if current_val == "complete":
                    return text
                indent = line[: len(line) - len(line.lstrip())]
                lines[i] = f"{indent}status: complete"
                flipped = True
                return _frontmatter_set_key("\n".join(lines), "journey_complete", completed_at)
            return text

        try:
            text, _ = edit_spec_text(full, _complete)
        except OSError:
            return None
        if flipped:
            _fire_spec_complete_notification(spec_path)
            journey_id = (
                _read_frontmatter_value(text, "journey_id")
                or _spec_journey_ids.get(spec_path, "")
            )
            trace_event(
                "spec_built_complete",
                spec_path=spec_path,
                task_count=len(sibling_ids),
                journey_id=journey_id or None,
            )
            if journey_id:
                trace_event(
                    "spec_journey_complete",
                    spec_path=spec_path,
                    journey_id=journey_id,
                    completed_at=completed_at,
                    last_agent=_task_assignments.get(norm_tid) or None,
                    task_count=len(sibling_ids),
                )
            return spec_path
    return None


def _set_spec_status(spec_path: str, new_status: str) -> Optional[str]:
    """Rewrite a spec's frontmatter ``status:`` line.

    Returns the spec_path on a successful write, ``None`` otherwise.
    Best-effort: swallows IO errors so callers (typically build_spec
    right after a successful spawn) never break the response because a
    status flip failed. The sibling _advance_spec_status_if_all_builder_
    tasks_closed_async helper uses the same pattern for ``done``.

    ``spec_path`` may be repo-relative (``api/x.md``), absolute, or
    ``~``-prefixed (``~/.youros/specs/x.md``). expanduser handles the last
    case; joining an absolute path onto PROJECT_ROOT yields the absolute path,
    so all three forms resolve correctly.
    """
    full = _effective_repo_root() / os.path.expanduser(spec_path)
    if not full.exists():
        return None
    flipped = False

    def _flip(text: str) -> str:
        nonlocal flipped
        lines = text.split("\n")
        if not (lines and lines[0].strip() == "---"):
            return text
        for i, line in enumerate(lines[1:], 1):
            stripped = line.strip()
            if stripped == "---":
                break
            if stripped.startswith("status:"):
                indent = line[: len(line) - len(line.lstrip())]
                lines[i] = f"{indent}status: {new_status}"
                flipped = True
                return "\n".join(lines)
        return text

    try:
        edit_spec_text(full, _flip)
    except OSError:
        return None
    return spec_path if flipped else None


async def _resolve_task_configs(spec_path: str) -> list[dict]:
    """Run the ordered Build it cascade once and return builder configs.

    One ordered path, three steps, always terminates:

    1. ``ostk.spec_build`` first. Any OstkError (CLI missing, non-zero
       exit, parse error) is caught and turned into an empty list so
       the next step can run.
    2. If still empty: ``ostk.doc_decompose`` + retry ``spec_build``.
       Covers the case where the spec has never been decomposed.
    3. If still empty: ``_build_fallback_from_acceptance_criteria``
       parses the spec's Acceptance Criteria checklist directly and
       creates one builder task per unchecked bullet. Guarantees Build
       it always has something to spawn when the spec has unchecked ACs.

    Returns ``[]`` only when the spec literally has no unchecked AC
    bullets. Callers treat that as "no work to do" rather than a
    failure.
    """
    # Step 1: spec_build.
    try:
        result = await ostk.spec_build(spec_path)
        configs = result.get("agents", []) or []
        if configs:
            return configs
    except OstkError as e:
        logger.warning(
            "build_spec: ostk.spec_build failed for %s: %s", spec_path, e
        )

    # Step 2: decompose + retry spec_build. decompose can fail if the
    # spec was already decomposed; that is fine. spec_build still
    # running empty falls through to the AC fallback below.
    try:
        await ostk.doc_decompose(spec_path, auto=True)
        result = await ostk.spec_build(spec_path)
        configs = result.get("agents", []) or []
        if configs:
            return configs
    except OstkError:
        pass

    # Step 3: parse the AC checklist ourselves. Never raises to
    # callers; any exception is swallowed so the cascade can return a
    # clean empty list and the handler lands on the "no unchecked ACs"
    # message instead of a 500.
    try:
        return await _build_fallback_from_acceptance_criteria(spec_path)
    except Exception:
        logger.exception(
            "build_spec: AC fallback failed for %s", spec_path
        )
        return []


_VALID_BUILD_MODELS = {"sonnet", "opus", "haiku", "gemini", "codex"}


def _resolve_model_and_provider(
    requested_model: Optional[str],
) -> tuple[str, Optional[str]]:
    """Map an explicit build model choice to (model_name, provider)."""
    raw = (requested_model or "").strip().lower()
    if raw in ("gemini", "@gemini"):
        return ("gemini-3.1-pro", "gemini")
    if raw == "codex":
        return ("codex", "codex")
    if raw in ("sonnet", "opus", "haiku"):
        return (raw, "claude")
    return ("sonnet", None)


async def _build_artifact_agent(
    spec_path: str,
    spec_full_path: "Path",
    template: str,
    start: start_records.Start,
    model: Optional[str] = None,
) -> dict:
    """Spawn one artifact-drafter agent for a non-code spec (→1531).

    Reads the full spec body, creates a single agent config using the
    given template, and spawns it. Returns the same shape as build_spec.
    """
    from models.schemas import AgentSpawn

    spec_text = spec_full_path.read_text(encoding="utf-8", errors="replace")
    spec_repo_path = read_frontmatter_value(spec_text, "repo_path").strip() or None
    spec_name = Path(spec_path).stem
    agent_name = f"spec-{spec_name}-{template}"
    chosen_model, chosen_provider = _resolve_model_and_provider(model)

    prompt = (
        f"You are building the spec: {spec_path}\n\n"
        f"## Spec\n\n{spec_text.strip()}\n\n"
        "## Instructions\n\n"
        "Read the spec above and produce the requested artifact. "
        "Ground your work in any attached Library sources (KNOWLEDGE directive). "
        "Return the output file path in your final message.\n"
        "When the artifact file is written, register it so the artifact "
        "registry links it to this spec's journey (->2532): "
        f"`curl -sSk --connect-timeout 3 -m 5 -X POST "
        f"{__import__('config').get_local_api_base_url()}/api/specs/{spec_path}/artifacts "
        "-H 'Content-Type: application/json' "
        '-d \'{"artifact_path": "<path/to/artifact>"}\'`\n'
    )

    body = AgentSpawn(
        name=agent_name,
        prompt=prompt,
        model=chosen_model,
        provider=chosen_provider,
        repo_path=spec_repo_path,
        budget=2.0,
        template=template,
        source="spec-build",
        task=f"Draft {template} for {spec_name}",
        locks=[f"specs/{spec_path}"],
    )
    try:
        await start.spawn(body)
    except HTTPException as exc:
        return {
            "agents": [],
            "message": f"Could not spawn artifact agent: {exc.detail}",
            "has_unchecked_acs": True,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "agents": [],
            "message": f"Could not spawn artifact agent: {exc}",
            "has_unchecked_acs": True,
        }
    return {
        "agents": [body.name],
        "message": f"Spawned {template} agent. Check the transcript for the output file path.",
        "has_unchecked_acs": True,
    }


def build_recheck_preamble(spawn_lock: list) -> str:
    """Return the conflict-recheck block prepended to every builder prompt.

    Instructs the agent to verify no other agent is holding its paths
    before making any file edits, so a late-arriving duplicate spawn
    aborts cleanly instead of clobbering in-progress work.
    """
    from config import get_local_api_base_url

    return (
        "## Conflict recheck (do this FIRST, before any other step)\n\n"
        f"Call `curl -sSk --connect-timeout 3 -m 5 {get_local_api_base_url()}/api/agents` "
        "to list active agents. If any agent OTHER THAN YOURSELF holds any path in your "
        f"spawn locks ({spawn_lock!r}), exit immediately with a message naming the "
        "conflicting agent. Do NOT proceed with any file edits.\n\n"
    )


@router.get("/specs/{spec_path:path}/review")
async def review_spec(spec_path: str):
    """Read-only review surface (phase 5).

    One place that summarizes a spec's readiness, its plan-vs-shipped drift,
    and the project principles it inherits, so the user reviews the state
    rather than re-reading the whole document (the read-overload fix).
    Informational only; never blocks.
    """
    _validate_doc_path(spec_path)
    full = _effective_repo_root() / spec_path
    if not full.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")
    from services.gemini_ready import compute_spec_readiness
    from services.spec_drift import compute_spec_drift
    from services.spec_constitution import load_constitution, check_spec_text
    text = full.read_text()
    acked = _read_frontmatter_value(text, "drift_acked").lower() in ("true", "yes", "1")
    github_pr = _read_frontmatter_value(text, "github_pr").strip()
    return {
        "spec_path": spec_path,
        "readiness": compute_spec_readiness(str(full)).as_dict(),
        "drift": {**compute_spec_drift(str(full)), "acked": acked},
        "constitution": {
            "principles": load_constitution(),
            "violations": check_spec_text(text),
        },
        "github_pr": github_pr,
    }


def _frontmatter_set_key(text: str, key: str, value: str) -> str:
    """Insert or replace a key in YAML frontmatter. Creates frontmatter if absent."""
    from services.spec_mutations import upsert_frontmatter_key

    return upsert_frontmatter_key(text, key, value)


class SpecGithubPrUpdate(BaseModel):
    github_pr: str


@router.patch("/specs/{spec_path:path}/github-pr")
async def patch_spec_github_pr(spec_path: str, body: SpecGithubPrUpdate):
    """Set or clear the optional github_pr link on a spec.

    Informational only. Accepts owner/repo#123 shorthand or a full pull
    request URL; storage is verbatim. An empty string clears the link.
    """
    _validate_doc_path(spec_path)
    abs_path = (
        spec_path
        if spec_path.startswith("/") or spec_path.startswith("~")
        else str(_effective_repo_root() / spec_path)
    )
    abs_path = str(Path(os.path.expanduser(abs_path)).resolve())
    if not Path(abs_path).exists():
        raise HTTPException(status_code=404, detail="Spec file not found")

    value = body.github_pr.strip()

    def _set_link(text: str) -> str:
        if value:
            return _frontmatter_set_key(text, "github_pr", value)
        # Clear: drop any existing github_pr line from the frontmatter.
        lines = text.split("\n")
        if lines and lines[0].strip() == "---":
            close = next((i for i, l in enumerate(lines[1:], 1) if l.strip() == "---"), None)
            if close:
                return "\n".join(
                    l
                    for i, l in enumerate(lines)
                    if not (0 < i < close and l.strip().startswith("github_pr:"))
                )
        return text

    edit_spec_text(abs_path, _set_link)
    return {"ok": True, "github_pr": value}


@router.post("/specs/{spec_path:path}/drift/reconcile")
async def reconcile_spec_drift(spec_path: str):
    """Check off unchecked acceptance-criteria items in the spec body.

    Safe: only converts '- [ ]' to '- [x]'. Idempotent. Never removes content.
    Returns the updated drift result so the panel can refresh.
    """
    _validate_doc_path(spec_path)
    full = _effective_repo_root() / spec_path
    if not full.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")
    import re as _re
    changed = False

    def _check_all(text: str) -> str:
        nonlocal changed
        checked = _re.sub(r'^(\s*-\s+)\[ \]', r'\1[x]', text, flags=_re.MULTILINE)
        changed = checked != text
        return checked

    updated, _ = edit_spec_text(full, _check_all)
    from services.spec_drift import compute_spec_drift
    acked = _read_frontmatter_value(updated, "drift_acked").lower() in ("true", "yes", "1")
    return {"drift": {**compute_spec_drift(str(full)), "acked": acked}, "reconciled": changed}


@router.post("/specs/{spec_path:path}/drift/ack")
async def ack_spec_drift(spec_path: str):
    """Record that the user has acknowledged the current drift and is OK with it.

    Writes 'drift_acked: true' into the spec frontmatter. Idempotent.
    The review panel reads this flag and suppresses the drift warning.
    """
    _validate_doc_path(spec_path)
    full = _effective_repo_root() / spec_path
    if not full.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")

    def _ack(text: str) -> str:
        if _read_frontmatter_value(text, "drift_acked").lower() in ("true", "yes", "1"):
            return text
        return _frontmatter_set_key(text, "drift_acked", "true")

    edit_spec_text(full, _ack)
    from services.spec_drift import compute_spec_drift
    return {"acked": True, "drift": {**compute_spec_drift(str(full)), "acked": True}}


_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n.*?\n---[ \t]*(?:\n|\Z)", re.DOTALL)
_NOTHING_TO_BUILD = {
    "agents": [],
    "message": (
        "This plan has no unchecked acceptance criteria. Add "
        "at least one, then click Build."
    ),
    "has_unchecked_acs": False,
}


async def _preview_build(spec_path: str, spec_text: str, artifact_template: Optional[str]) -> dict:
    """Describe what Build would start, without starting or saving anything."""
    if artifact_template:
        breakdown = [{"task_id": None, "task_title": f"Draft {artifact_template} for {Path(spec_path).stem}"}]
    else:
        try:
            # Read-only: looks up tasks already linked to the plan.
            configs = (await ostk.spec_build(spec_path)).get("agents", []) or []
        except OstkError as e:
            logger.warning("build preview: could not read tasks for %s: %s", spec_path, e)
            configs = []
        breakdown = [
            {"task_id": cfg.get("task_id"), "task_title": cfg.get("task_title", "")}
            for cfg in configs
        ] or [
            # Build creates these tasks. A preview only lists them.
            {"task_id": None, "task_title": bullet}
            for bullet in _parse_unchecked_ac_bullets(_FRONTMATTER_RE.sub("", spec_text, count=1))
        ]
    count = len(breakdown)
    if not count:
        return {"preview": True, "breakdown": [], **_NOTHING_TO_BUILD}
    return {
        "preview": True,
        "agents": [],
        "breakdown": breakdown,
        "message": (
            f"This will start {count} builder{'s' if count != 1 else ''}. "
            "Review the breakdown, then Build to begin."
        ),
    }


def _plan_key(spec_path: str) -> str:
    """The name this plan's start record is kept under."""
    return f"plan:{(_effective_repo_root() / os.path.expanduser(spec_path)).resolve()}"


_AGENT_HEADER_NAMES: tuple[str, ...] = (
    "x-youros-agent",
    "x-agent-name",
    "x-ostk-agent",
    "x-claude-session",
    "x-claude-session-id",
)
_FORBIDDEN_ACTORS = frozenset({"agent", "ai", "workflow", "script"})


def _reject_ai_or_agent_caller(
    request: Optional[Request],
    explicit_actor: Optional[str] = None,
) -> None:
    """Refuse plan build starts initiated by an AI agent, workflow, or script."""
    if request is not None:
        for hname in _AGENT_HEADER_NAMES:
            val = (request.headers.get(hname) or "").strip()
            if val:
                raise HTTPException(
                    status_code=403,
                    detail="Only a person can start a plan build; AI agents are not allowed.",
                )
        actor_hdr = (request.headers.get("x-youros-actor") or "").strip().lower()
        if actor_hdr in _FORBIDDEN_ACTORS:
            raise HTTPException(
                status_code=403,
                detail="Only a person can start a plan build.",
            )
        auth_hdr = (request.headers.get("authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer yh_"):
            raise HTTPException(
                status_code=403,
                detail="Agent handoff tokens cannot start plan builds or approve paid runs.",
            )
    if explicit_actor and explicit_actor.strip().lower() in _FORBIDDEN_ACTORS:
        raise HTTPException(
            status_code=403,
            detail="Only a person on the Mac or a paired full-control phone can perform this action.",
        )


def _resolve_plan_build_human_controller(
    request: Optional[Request],
    explicit_actor: Optional[str] = None,
) -> str:
    """Verify a human caller on this computer or a paired full-control phone."""
    _reject_ai_or_agent_caller(request, explicit_actor=explicit_actor)
    if is_remote_request():
        if remote_permission() != "control":
            raise HTTPException(
                status_code=403,
                detail=f"This action requires a paired phone with full control permission or {native_approval.local_host_phrase()}.",
            )
        return "paired_phone_control"
    return native_approval.local_device_id()


class SpecBuildRequest(BaseModel):
    model: Optional[str] = None
    expected_revision: Optional[int] = None
    request_id: Optional[str] = None
    start_again: Optional[bool] = None
    workflow_id: Optional[str] = None
    stage_id: Optional[str] = None
    run_mode: Optional[Literal["one_stage_at_a_time", "until_done"]] = None
    agreed_summary_digest: Optional[str] = None
    limits: Optional[dict[str, Any]] = None
    run_id: Optional[str] = None
    preview: Optional[bool] = None
    approve_stage: bool = False


@router.patch("/specs/{spec_path:path}/workflow")
async def patch_spec_workflow_by_path(spec_path: str, body: SpecWorkflowUpdate):
    """Save or clear the workflow template and run mode on a spec or draft by path."""
    _validate_doc_path(spec_path)
    full = _effective_repo_root() / os.path.expanduser(spec_path)
    if not full.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")
    return _apply_plan_workflow_update(full, body)


def _normalize_plan_limits_payload(raw_limits: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Normalize optional limits overrides from UI or API callers."""
    src = raw_limits if isinstance(raw_limits, dict) else {}
    max_starts = src.get("max_starts")
    if max_starts is None:
        max_starts = src.get("max_agent_starts")
    if max_starts is None:
        max_starts = run_limits.DEFAULT_MAX_STARTS

    max_repairs = src.get("max_repair_rounds_per_finding")
    if max_repairs is None:
        max_repairs = src.get("max_repair_rounds")

    max_minutes = src.get("max_active_minutes")
    if max_minutes is None:
        max_minutes = src.get("max_minutes")
    if max_minutes is None:
        max_minutes = run_limits.DEFAULT_MAX_ACTIVE_MINUTES

    billing_mode = str(src.get("billing_mode") or "subscription").strip().lower()
    allow_paid_key = bool(src.get("allow_paid_key", False))
    max_spend_usd = src.get("max_spend_usd")
    return {
        "max_starts": max_starts,
        "max_repair_rounds_per_finding": max_repairs,
        "max_active_minutes": max_minutes,
        "billing_mode": billing_mode,
        "allow_paid_key": allow_paid_key,
        "max_spend_usd": max_spend_usd,
    }


def _resolve_plan_workflow_definition(
    workflow_id: str,
    spec_path: str,
    spec_text: str,
) -> tuple[str, dict[str, Any]]:
    """Resolve deterministic per-plan workflow ID and base template/workflow definition."""
    wf_def = get_plan_workflow_template(workflow_id) or workflows_service.get_workflow(workflow_id)
    if wf_def is None:
        raise HTTPException(
            status_code=404,
            detail=f"Workflow '{workflow_id}' was not found.",
        )
    spec_id = read_frontmatter_value(spec_text, "spec_id").strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", (spec_id or Path(spec_path).stem).lower()).strip("-") or "plan"
    wf_slug = re.sub(r"[^a-z0-9_-]+", "-", workflow_id.lower()).strip("-") or "wf"
    if workflow_id.startswith(f"plan-{slug}-"):
        plan_wf_id = workflow_id
    else:
        plan_wf_id = f"plan-{slug}-{wf_slug}"
    return plan_wf_id, wf_def


def _build_plan_step_providers(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build canonical step_providers list matching workflows.prepare_plan_workflow_run."""
    return [
        {
            "step_id": s["id"],
            "provider": str(s.get("provider") or "claude"),
            "model": s.get("model"),
        }
        for s in steps
    ]


def _resolve_active_plan_run(
    existing_plan_wf: Optional[dict[str, Any]],
    *,
    run_id: Optional[str],
    start_again: bool,
) -> Optional[dict[str, Any]]:
    """Return the active (non-terminal) workflow run for a plan when continuing an in-progress run."""
    if existing_plan_wf is None:
        return None
    if run_id:
        found = (existing_plan_wf.get("plan_runs") or {}).get(run_id)
        if (
            found is None
            and isinstance(existing_plan_wf.get("active_run"), dict)
            and existing_plan_wf["active_run"].get("run_id") == run_id
        ):
            found = existing_plan_wf["active_run"]
        return found if isinstance(found, dict) else None
    if start_again:
        return None
    cand = existing_plan_wf.get("active_run")
    if not isinstance(cand, dict):
        return None
    if cand.get("stop_requested") or cand.get("completed_at"):
        return None
    if cand.get("status") in (
        workflows_service.WF_DONE,
        workflows_service.WF_STOPPED,
        workflows_service.WF_FAILED,
    ):
        return None
    return cand


def _select_actionable_plan_stage(
    steps: list[dict[str, Any]],
    active_run: Optional[dict[str, Any]],
    explicit_stage_id: Optional[str],
) -> tuple[int, Optional[str], Optional[dict[str, Any]], bool]:
    """Select the actionable stage index, optional approval action, waiting step, and running flag."""
    idx_by_id = {s["id"]: idx for idx, s in enumerate(steps) if s.get("id")}
    run_steps = list(active_run.get("steps") or []) if isinstance(active_run, dict) else []
    run_by_id = {s["id"]: s for s in run_steps if isinstance(s, dict) and s.get("id")}

    cleaned_sid = (explicit_stage_id or "").strip()
    if cleaned_sid:
        chosen_idx = idx_by_id.get(cleaned_sid, 0)
        run_step = run_by_id.get(cleaned_sid)
        if (
            run_step is not None
            and run_step.get("requires_human_approval")
            and run_step.get("status") == workflows_service.STEP_WAITING_FOR_APPROVAL
            and run_step.get("finished") is True
        ):
            if run_step.get("approval_kind") == "final_result":
                return chosen_idx, "approve_final", run_step, False
            return chosen_idx, "approve_stage", run_step, False
        if (
            isinstance(active_run, dict)
            and active_run.get("pending_final_approval")
            and run_step is not None
            and run_step.get("approval_kind") == "final_result"
        ):
            return chosen_idx, "approve_final", run_step, False
        return chosen_idx, None, None, False

    if isinstance(active_run, dict) and run_steps:
        # 1. Stage finished and waiting for non-final human approval (such as Plan in Feature development).
        waiting_non_final = next(
            (
                rs
                for rs in run_steps
                if rs.get("requires_human_approval")
                and rs.get("status") == workflows_service.STEP_WAITING_FOR_APPROVAL
                and rs.get("finished") is True
                and rs.get("approval_kind") != "final_result"
            ),
            None,
        )
        if waiting_non_final is not None and waiting_non_final["id"] in idx_by_id:
            return idx_by_id[waiting_non_final["id"]], "approve_stage", waiting_non_final, False

        # 2. Next pending stage whose dependencies are all done and verified/approved.
        approved_ids = set(active_run.get("approved_stage_ids") or [])
        for idx, step in enumerate(steps):
            sid = step.get("id")
            rs = run_by_id.get(sid) if sid else None
            if rs is None:
                continue
            if (
                rs.get("status") == workflows_service.STEP_PENDING
                and sid not in approved_ids
                and not workflows_service._is_step_truly_done(rs)
                and all(
                    workflows_service._is_step_truly_done(run_by_id[dep])
                    for dep in (rs.get("depends_on") or [])
                    if dep in run_by_id
                )
            ):
                return idx, None, None, False

        # 3. Run waiting on Mac-only final approval.
        waiting_final = next(
            (
                rs
                for rs in run_steps
                if rs.get("requires_human_approval")
                and rs.get("status") == workflows_service.STEP_WAITING_FOR_APPROVAL
                and rs.get("approval_kind") == "final_result"
            ),
            None,
        )
        if waiting_final is not None or active_run.get("pending_final_approval"):
            final_idx = (
                idx_by_id.get(waiting_final["id"], len(steps) - 1)
                if waiting_final is not None
                else len(steps) - 1
            )
            return final_idx, "approve_final", waiting_final, False

        # 4. Stage currently executing.
        running_step = next(
            (
                rs
                for rs in run_steps
                if rs.get("status")
                in (workflows_service.STEP_RUNNING, workflows_service.STEP_WAITING_FOR_REVIEW)
            ),
            None,
        )
        if running_step is not None:
            return idx_by_id.get(running_step["id"], 0), None, None, True

    return 0, None, None, False


def _build_workflow_stage_preview_response(
    *,
    workflow_id: str,
    plan_wf_id: str,
    wf_def: dict[str, Any],
    run_mode: str,
    spec_rev: int,
    allowed_files: list[str],
    stage_id: Optional[str],
    limits_cfg: dict[str, Any],
    active_run: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build the read-only stage preview + pre-run limits summary without mutating disk."""
    steps = list(wf_def.get("steps") or [])
    if not steps:
        raise HTTPException(status_code=422, detail="Selected workflow has no stages.")

    chosen_idx, approval_action, _waiting_step, already_running = _select_actionable_plan_stage(
        steps, active_run, stage_id
    )
    stage = steps[chosen_idx]
    stage_name = stage.get("name") or stage["id"]
    stage_files = list(stage.get("files") or []) or (list(allowed_files) if stage.get("edits_files") else [])
    approvals: list[str] = []
    if stage.get("requires_human_approval"):
        approvals.append(str(stage.get("approval_kind") or "Human approval"))
    if run_mode == "one_stage_at_a_time":
        approvals.append("Stops after this stage and waits for your approval")

    step_providers = _build_plan_step_providers(steps)
    wf_version = int(wf_def.get("version") or 1)
    try:
        limits_summary = run_limits.build_run_limits_summary(
            workflow_id=plan_wf_id,
            workflow_version=wf_version,
            step_providers=step_providers,
            max_starts=limits_cfg["max_starts"],
            max_repair_rounds_per_finding=limits_cfg["max_repair_rounds_per_finding"],
            max_active_minutes=limits_cfg["max_active_minutes"],
            billing_mode=limits_cfg["billing_mode"],
            allow_paid_key=limits_cfg["allow_paid_key"],
            max_spend_usd=limits_cfg["max_spend_usd"],
            spec_revision=str(spec_rev),
        )
    except run_limits.RunLimitsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if already_running:
        msg = f"Stage '{stage_name}' is already running. Watch the Agents tab."
    elif approval_action == "approve_stage":
        msg = f"Stage '{stage_name}' finished and is waiting for your approval."
    elif approval_action == "approve_final":
        msg = f"Final result approval requires {native_approval.your_host_phrase()} on the Agents tab."
    else:
        msg = f"Ready to run stage '{stage_name}'."

    payload: dict[str, Any] = {
        "preview": True,
        "workflow_id": workflow_id,
        "plan_workflow_id": plan_wf_id,
        "run_mode": run_mode,
        "spec_revision": spec_rev,
        "stage": {
            "id": stage["id"],
            "name": stage_name,
            "index": chosen_idx + 1,
            "total": len(steps),
            "provider": str(stage.get("provider") or "claude"),
            "reviewer": "Independent reviewer" if stage.get("requires_review") else "None",
            "files": stage_files,
            "approvals": approvals,
            "estimated_cost": stage.get("budget"),
        },
        "limits_summary": limits_summary,
        "message": msg,
    }
    if isinstance(active_run, dict) and active_run.get("run_id"):
        payload["run_id"] = active_run["run_id"]
    if already_running:
        payload["already_building"] = True
    if approval_action == "approve_stage":
        payload["approval_action"] = "approve_stage"
        payload["waiting_for_approval"] = True
    elif approval_action == "approve_final":
        payload["approval_action"] = "approve_final"
        payload["pending_final_approval"] = True
    return payload


_PLAN_CONTEXT_MARKER = "\n\nPlan context:\n"
_CLEAN_PLAN_STEP_FIELDS: frozenset[str] = ALLOWED_STEP_FIELDS - {"status"}
_OPTIONAL_PLAN_WORKFLOW_FIELDS: tuple[str, ...] = (
    "icon",
    "outcome_summary",
    "release_phase",
    "max_rounds",
    "on_max_rounds_reached",
    "blind_parallel_reviews",
    "custom_instructions",
)


def _format_plan_context(
    *,
    spec_path: str,
    spec_id: Optional[str],
    spec_title: str,
    spec_repo_path: Optional[str],
) -> str:
    return (
        f"{_PLAN_CONTEXT_MARKER}"
        f"- Plan file: {spec_path}\n"
        f"- Plan title: {spec_title}\n"
        + (f"- Plan ID: {spec_id}\n" if spec_id else "")
        + (f"- Repository: {spec_repo_path}\n" if spec_repo_path else "")
    )


def _strip_plan_context(prompt: str) -> str:
    text = str(prompt or "")
    if _PLAN_CONTEXT_MARKER in text:
        return text.split(_PLAN_CONTEXT_MARKER, 1)[0].rstrip()
    if text.startswith("Plan context:\n"):
        return ""
    return text.strip()


def _build_clean_plan_steps(
    source_steps: list[dict[str, Any]],
    *,
    plan_context: str,
    allowed_files: list[str],
    fallback_files_by_step: Optional[dict[str, list[str]]] = None,
) -> list[dict[str, Any]]:
    """Strip runtime or progress fields and bind current plan context and allowed files."""
    cleaned_steps: list[dict[str, Any]] = []
    fallback_map = fallback_files_by_step or {}
    for raw_step in source_steps:
        step = {
            k: copy.deepcopy(v)
            for k, v in raw_step.items()
            if k in _CLEAN_PLAN_STEP_FIELDS and v is not None
        }
        base_prompt = _strip_plan_context(str(step.get("prompt") or ""))
        step["prompt"] = f"{base_prompt}{plan_context}".strip()
        if step.get("edits_files"):
            if allowed_files:
                step["files"] = list(allowed_files)
            else:
                sid = str(step.get("id") or "")
                fallback = list(fallback_map.get(sid) or [])
                if fallback:
                    step["files"] = fallback
                else:
                    step.pop("files", None)
        cleaned_steps.append(step)
    return cleaned_steps


def _build_clean_plan_workflow_payload(
    *,
    plan_wf_id: str,
    source_wf: dict[str, Any],
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a schema-clean plan workflow definition payload with zero runtime fields."""
    requires_approval = bool(
        source_wf.get("requires_human_approval", False)
        or any(bool(s.get("requires_human_approval")) for s in steps)
    )
    payload: dict[str, Any] = {
        "id": plan_wf_id,
        "name": str(source_wf.get("name") or plan_wf_id),
        "description": str(source_wf.get("description") or ""),
        "version": int(source_wf.get("version") or 1),
        "execution_mode": "one_stage_at_a_time",
        "requires_human_approval": requires_approval,
        "deploys": False,
        "steps": steps,
    }
    candidate_base = source_wf.get("base_template_id") or source_wf.get("id")
    if isinstance(candidate_base, str) and get_plan_workflow_template(candidate_base) is not None:
        payload["base_template_id"] = candidate_base
    for opt_key in _OPTIONAL_PLAN_WORKFLOW_FIELDS:
        if opt_key in source_wf and source_wf[opt_key] is not None:
            payload[opt_key] = copy.deepcopy(source_wf[opt_key])
    return payload


def _plan_steps_need_refresh(
    existing_steps: list[dict[str, Any]],
    refreshed_steps: list[dict[str, Any]],
) -> bool:
    if len(existing_steps) != len(refreshed_steps):
        return True
    for cur, nxt in zip(existing_steps, refreshed_steps):
        if str(cur.get("prompt") or "") != str(nxt.get("prompt") or ""):
            return True
        if list(cur.get("files") or []) != list(nxt.get("files") or []):
            return True
    return False


def _materialize_plan_workflow(
    *,
    plan_wf_id: str,
    wf_def: dict[str, Any],
    spec_path: str,
    spec_id: Optional[str],
    spec_title: str,
    spec_repo_path: Optional[str],
    allowed_files: list[str],
) -> dict[str, Any]:
    """Ensure a persisted plan workflow definition exists and reflects current plan details."""
    plan_context = _format_plan_context(
        spec_path=spec_path,
        spec_id=spec_id,
        spec_title=spec_title,
        spec_repo_path=spec_repo_path,
    )
    fallback_files = (
        {
            str(s.get("id") or ""): list(s.get("files") or [])
            for s in (wf_def.get("steps") or [])
            if s.get("files")
        }
        if str(wf_def.get("id") or "") != plan_wf_id
        else {}
    )

    existing = workflows_service.get_workflow(plan_wf_id)
    if existing is not None:
        existing_steps = list(existing.get("steps") or [])
        refreshed_steps = _build_clean_plan_steps(
            existing_steps,
            plan_context=plan_context,
            allowed_files=allowed_files,
            fallback_files_by_step=fallback_files,
        )
        if not _plan_steps_need_refresh(existing_steps, refreshed_steps):
            return existing
        update_payload = _build_clean_plan_workflow_payload(
            plan_wf_id=plan_wf_id,
            source_wf=existing,
            steps=refreshed_steps,
        )
        updated = workflows_service.update_definition(
            plan_wf_id,
            update_payload["name"],
            refreshed_steps,
            payload_extra=update_payload,
        )
        return updated if updated is not None else existing

    cleaned_steps = _build_clean_plan_steps(
        list(wf_def.get("steps") or []),
        plan_context=plan_context,
        allowed_files=allowed_files,
        fallback_files_by_step=fallback_files,
    )
    payload = _build_clean_plan_workflow_payload(
        plan_wf_id=plan_wf_id,
        source_wf=wf_def,
        steps=cleaned_steps,
    )
    return workflows_service.create_plan_workflow(payload)


async def _dispatch_plan_workflow_build(
    *,
    spec_path: str,
    spec_text: str,
    workflow_id: str,
    run_mode: str,
    preview: bool,
    stage_id: Optional[str],
    agreed_summary_digest: Optional[str],
    raw_limits: Optional[dict[str, Any]],
    run_id: Optional[str],
    request_id: Optional[str],
    start_again: bool,
    approve_stage: bool = False,
    request: Optional[Request] = None,
) -> Any:
    """Preview or dispatch a plan build through services.workflows + services.run_limits."""
    agreed_by = native_approval.local_device_id()
    if not preview:
        engine_lifecycle.assert_not_in_maintenance_mode()
        agreed_by = _resolve_plan_build_human_controller(request)

    spec_rev = read_spec_revision(spec_text)
    spec_id = read_frontmatter_value(spec_text, "spec_id").strip().upper() or None
    spec_repo_path = read_frontmatter_value(spec_text, "repo_path").strip() or None
    spec_title = _extract_markdown_title(spec_text, Path(spec_path).stem)
    allowed_files = _parse_allowed_files(spec_text)
    limits_cfg = _normalize_plan_limits_payload(raw_limits)

    plan_wf_id, wf_def = _resolve_plan_workflow_definition(
        workflow_id, spec_path, spec_text
    )

    plan_context = _format_plan_context(
        spec_path=spec_path,
        spec_id=spec_id,
        spec_title=spec_title,
        spec_repo_path=spec_repo_path,
    )
    fallback_files = (
        {
            str(s.get("id") or ""): list(s.get("files") or [])
            for s in (wf_def.get("steps") or [])
            if s.get("files")
        }
        if str(wf_def.get("id") or "") != plan_wf_id
        else {}
    )
    existing_plan_wf = workflows_service.get_workflow(plan_wf_id)
    if existing_plan_wf is not None:
        existing_steps = list(existing_plan_wf.get("steps") or [])
        preview_steps = _build_clean_plan_steps(
            existing_steps,
            plan_context=plan_context,
            allowed_files=allowed_files,
            fallback_files_by_step=fallback_files,
        )
        preview_wf_version = int(existing_plan_wf.get("version") or 1) + (
            1 if _plan_steps_need_refresh(existing_steps, preview_steps) else 0
        )
        preview_wf_def = {
            **existing_plan_wf,
            "steps": preview_steps,
            "version": preview_wf_version,
        }
    else:
        preview_steps = _build_clean_plan_steps(
            list(wf_def.get("steps") or []),
            plan_context=plan_context,
            allowed_files=allowed_files,
            fallback_files_by_step=fallback_files,
        )
        preview_wf_def = {**wf_def, "steps": preview_steps}

    active_run = _resolve_active_plan_run(
        existing_plan_wf,
        run_id=run_id,
        start_again=start_again,
    )

    preview_payload = _build_workflow_stage_preview_response(
        workflow_id=workflow_id,
        plan_wf_id=plan_wf_id,
        wf_def=preview_wf_def,
        run_mode=run_mode,
        spec_rev=spec_rev,
        allowed_files=allowed_files,
        stage_id=stage_id,
        limits_cfg=limits_cfg,
        active_run=active_run,
    )
    if preview:
        return preview_payload

    wf_steps = list(preview_wf_def.get("steps") or [])
    step_ids = {s["id"] for s in wf_steps}
    explicit_stage = (stage_id or "").strip()
    if explicit_stage and explicit_stage not in step_ids:
        raise HTTPException(
            status_code=422,
            detail="Choose a valid workflow stage to run.",
        )

    effective_stage_id = explicit_stage or str((preview_payload.get("stage") or {}).get("id") or "").strip()
    _sel_idx, approval_action, waiting_step, _already_running = _select_actionable_plan_stage(
        wf_steps, active_run, explicit_stage or None
    )

    # Never approve final_result via /specs/.../build; final approval stays local-only via /approve-final.
    if approval_action == "approve_final":
        raise HTTPException(
            status_code=403,
            detail=f"Final result approval requires {native_approval.your_host_phrase()} via /approve-final.",
        )

    # Always verify agreed_summary_digest BEFORE performing any approval or starting work in until_done mode.
    if run_mode == "until_done":
        expected_digest = preview_payload["limits_summary"]["summary_digest"]
        provided_digest = str(agreed_summary_digest or "").strip()
        if not provided_digest:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "Review and agree to the run limits summary before starting.",
                    "reason": "missing_agreed_summary",
                    "limits_summary": preview_payload["limits_summary"],
                },
            )
        if not hmac.compare_digest(provided_digest, expected_digest):
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "The run limits changed since the summary was shown. Review and agree again.",
                    "reason": "summary_mismatch",
                    "limits_summary": preview_payload["limits_summary"],
                },
            )

    # Never silently approve a waiting stage: require explicit approve_stage=True.
    if approval_action == "approve_stage" and active_run is not None and waiting_step is not None:
        if not approve_stage:
            detail_msg = (
                "Approve the waiting stage first before starting an unattended run."
                if run_mode == "until_done"
                else "Approve the waiting stage explicitly before continuing."
            )
            return JSONResponse(
                status_code=409,
                content={
                    "detail": detail_msg,
                    "reason": "waiting_stage_approval_required",
                    "waiting_stage_id": waiting_step["id"],
                    "run_id": active_run["run_id"],
                },
            )
        persisted_wf = _materialize_plan_workflow(
            plan_wf_id=plan_wf_id,
            wf_def=wf_def,
            spec_path=spec_path,
            spec_id=spec_id,
            spec_title=spec_title,
            spec_repo_path=spec_repo_path,
            allowed_files=allowed_files,
        )
        files_by_step = {
            s["id"]: list(s.get("files") or allowed_files)
            for s in (persisted_wf.get("steps") or wf_steps)
            if s.get("edits_files") and (s.get("files") or allowed_files)
        }
        workflows_service.sync_pending_run_steps_from_workflow(
            plan_wf_id,
            active_run["run_id"],
            files_by_step=files_by_step or None,
            spec_title=spec_title,
            spec_revision=str(spec_rev),
        )
        try:
            approved_run = workflows_service.approve_workflow_run_stage(
                active_run["run_id"],
                stage_id=waiting_step["id"],
                approved_by=agreed_by,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (workflows_service.WorkflowBusyError, run_limits.RunStateError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (workflows_service.WorkflowPlanError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        stage_label = waiting_step.get("name") or waiting_step["id"]
        if (
            approved_run.get("execution_mode") == "until_done"
            and approved_run.get("status") == workflows_service.WF_PAUSED
        ):
            try:
                resumed_view = workflows_service.resume_workflow_run(
                    approved_run["run_id"],
                    resumed_by=agreed_by,
                )
            except run_limits.RunStateError:
                resumed_view = None
            if resumed_view is not None and resumed_view.get("status") == workflows_service.WF_RUNNING:
                from routers.workflows import _schedule_plan_run_continuation

                _schedule_plan_run_continuation(approved_run["run_id"])
                approved_run = workflows_service.get_workflow_run(approved_run["run_id"]) or approved_run
            next_steps = [
                s for s in (approved_run.get("steps") or []) if s.get("status") == workflows_service.STEP_PENDING
            ]
            return {
                "agents": [str(s.get("agent_name") or s.get("id") or "stage") for s in next_steps],
                "run_id": approved_run["run_id"],
                "workflow_id": plan_wf_id,
                "execution_mode": "until_done",
                "stage_approved": waiting_step["id"],
                "next_ready_stage_ids": [s["id"] for s in next_steps],
                "run": approved_run,
                "message": f"Approved stage '{stage_label}' and resumed the workflow.",
                "has_unchecked_acs": True,
            }

        return {
            "agents": [],
            "run_id": approved_run["run_id"],
            "workflow_id": plan_wf_id,
            "execution_mode": approved_run.get("execution_mode", run_mode),
            "stage_approved": waiting_step["id"],
            "next_ready_stage_ids": list(approved_run.get("next_ready_stage_ids") or []),
            "run": approved_run,
            "message": f"Approved stage '{stage_label}'. Ready for the next stage.",
            "has_unchecked_acs": True,
        }

    if run_mode != "until_done":
        if not effective_stage_id or effective_stage_id not in step_ids:
            raise HTTPException(
                status_code=422,
                detail="Choose a valid workflow stage to run.",
            )

    claim = start_records.claim(
        _plan_key(spec_path),
        request_id=request_id,
        start_again=start_again,
    )
    if claim.kind == "repeat":
        return claim.answer
    if claim.kind == "active":
        return {
            "agents": claim.agents,
            "already_building": True,
            "has_unchecked_acs": True,
            "message": "This plan is already being built. Watch the Agents tab.",
        }
    if claim.kind == "unclear":
        who = f" ({', '.join(claim.agents)})" if claim.agents else ""
        return {
            "agents": [],
            "needs_check": True,
            "has_unchecked_acs": True,
            "message": (
                f"yourOS cannot tell whether the last build{who} is still working. "
                "Check the Agents tab before starting it again."
            ),
        }

    try:
        try:
            persisted_wf = _materialize_plan_workflow(
                plan_wf_id=plan_wf_id,
                wf_def=wf_def,
                spec_path=spec_path,
                spec_id=spec_id,
                spec_title=spec_title,
                spec_repo_path=spec_repo_path,
                allowed_files=allowed_files,
            )
            step_providers = _build_plan_step_providers(persisted_wf.get("steps") or wf_steps)
            files_by_step = {
                s["id"]: list(s.get("files") or allowed_files)
                for s in (persisted_wf.get("steps") or wf_steps)
                if s.get("edits_files") and (s.get("files") or allowed_files)
            }
            effective_run_id = run_id
            paused_between_stages = (
                isinstance(active_run, dict)
                and active_run.get("execution_mode") == "one_stage_at_a_time"
                and active_run.get("status") == workflows_service.WF_PAUSED
                and not active_run.get("stop_requested")
                and not any(
                    s.get("status")
                    in (
                        workflows_service.STEP_RUNNING,
                        workflows_service.STEP_WAITING_FOR_REVIEW,
                    )
                    for s in (active_run.get("steps") or [])
                )
            )
            if (
                effective_run_id is None
                and not start_again
                and run_mode == "one_stage_at_a_time"
                and isinstance(active_run, dict)
                and (
                    active_run.get("status") == workflows_service.WF_WAITING_FOR_STAGE_APPROVAL
                    or paused_between_stages
                )
            ):
                effective_run_id = active_run.get("run_id")

            if (
                effective_run_id
                and run_mode == "one_stage_at_a_time"
                and paused_between_stages
                and isinstance(active_run, dict)
                and active_run.get("run_id") == effective_run_id
            ):
                workflows_service.resume_workflow_run(
                    effective_run_id,
                    resumed_by=agreed_by,
                )

            _wf_snap, run_snap, wf_start = workflows_service.prepare_plan_workflow_run(
                plan_wf_id,
                run_id=effective_run_id,
                execution_mode=run_mode,
                approved_stage_id=effective_stage_id if run_mode == "one_stage_at_a_time" else None,
                spec_id=spec_id,
                spec_title=spec_title,
                spec_revision=str(spec_rev),
                spec_path=spec_path,
                repo_path=spec_repo_path,
                files_by_step=files_by_step or None,
                agreed_summary_digest=agreed_summary_digest,
                step_providers=step_providers,
                max_starts=limits_cfg["max_starts"],
                max_repair_rounds_per_finding=limits_cfg["max_repair_rounds_per_finding"],
                max_active_minutes=limits_cfg["max_active_minutes"],
                billing_mode=limits_cfg["billing_mode"],
                allow_paid_key=limits_cfg["allow_paid_key"],
                max_spend_usd=limits_cfg["max_spend_usd"],
                agreed_by=agreed_by,
                request_id=request_id,
                start_again=start_again,
            )
        except run_limits.SummaryAgreementRequiredError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(exc),
                    "reason": exc.reason,
                    "limits_summary": exc.current_summary,
                },
            )
        except (
            PlanWorkflowValidationError,
            run_limits.UnboundedPaidRunError,
            run_limits.RunLimitsError,
            workflows_service.WorkflowPlanError,
        ) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (
            run_limits.RunAlreadyExistsError,
            workflows_service.WorkflowBusyError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        async def _run_plan_workflow_bg() -> None:
            try:
                await workflows_service.execute_prepared_plan_run(
                    plan_wf_id, run_snap, wf_start
                )
            except Exception:
                logger.exception("Plan workflow execution failed for %s", plan_wf_id)
            finally:
                wf_start.finish()

        bg_task = asyncio.create_task(_run_plan_workflow_bg())
        _spec_background_tasks.add(bg_task)
        bg_task.add_done_callback(_spec_background_tasks.discard)

        active_steps = (
            [s for s in run_snap.get("steps", []) if s.get("id") == effective_stage_id]
            if run_mode == "one_stage_at_a_time" and effective_stage_id
            else list(run_snap.get("steps", []))
        )
        agent_names = [
            str(s.get("agent_name") or s.get("id") or "stage") for s in active_steps
        ]
        answer = {
            "agents": agent_names,
            "run_id": run_snap["run_id"],
            "workflow_id": plan_wf_id,
            "execution_mode": run_mode,
            "message": f"Started workflow '{persisted_wf['name']}'. Watch the Agents tab.",
            "has_unchecked_acs": True,
        }
        claim.start.remember(answer)
        return answer
    finally:
        claim.start.finish()


def _lookup_remembered_start_answer(key: str, request_id: Optional[str]) -> Optional[dict]:
    """Read-only lookup of a previously remembered start_records answer for request_id."""
    if not request_id:
        return None
    try:
        sr_file = start_records.path()
        if not sr_file.is_file():
            return None
        parsed = json.loads(sr_file.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return None
        requests_map = parsed.get("requests")
        if not isinstance(requests_map, dict):
            return None
        earlier = requests_map.get(request_id)
        if isinstance(earlier, dict) and earlier.get("key") == key and isinstance(earlier.get("answer"), dict):
            return earlier["answer"]
    except Exception:
        return None
    return None


@router.post("/specs/{spec_path:path}/build")
async def build_spec(
    spec_path: str,
    model: Optional[str] = None,
    preview: bool = False,
    request_id: Optional[str] = None,
    start_again: bool = False,
    body: Optional[SpecBuildRequest] = None,
    request: Request = None,
):
    """Build a plan, once.

    A second Build while the first is starting or working gets
    ``already_building`` and starts nothing. ``request_id`` identifies one
    press, so repeating the request returns the first answer. When yourOS
    cannot tell how the last start ended it answers ``needs_check``, and only
    ``start_again`` (a person saying so) goes ahead. See services.start_records.
    """
    _validate_doc_path(spec_path)
    req_body = body if isinstance(body, SpecBuildRequest) else None
    effective_model = model or (req_body.model if req_body else None)
    effective_preview = bool(
        preview or (req_body.preview if req_body and req_body.preview is not None else False)
    )
    effective_request_id = request_id or (req_body.request_id if req_body else None)
    effective_start_again = bool(
        start_again or (req_body.start_again if req_body and req_body.start_again is not None else False)
    )
    expected_revision = req_body.expected_revision if req_body is not None else None

    if not effective_preview:
        engine_lifecycle.assert_not_in_maintenance_mode()
        _reject_ai_or_agent_caller(request)

    if not effective_preview and effective_request_id:
        replayed = _lookup_remembered_start_answer(_plan_key(spec_path), effective_request_id)
        if replayed is not None:
            return replayed

    spec_full_path = _effective_repo_root() / os.path.expanduser(spec_path)
    if not spec_full_path.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {spec_path}")

    spec_text = spec_full_path.read_text(encoding="utf-8", errors="replace")
    if expected_revision is not None:
        current_rev = read_spec_revision(spec_text)
        if int(expected_revision) != int(current_rev):
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "This plan changed since you opened it. Refresh to see the latest version.",
                    "error": "spec_revision_conflict",
                    "current_revision": current_rev,
                    "expected_revision": int(expected_revision),
                },
            )

    selected_wf_id = (
        (req_body.workflow_id.strip() if req_body and req_body.workflow_id else "")
        or read_frontmatter_value(spec_text, "workflow_id").strip()
        or None
    )
    if selected_wf_id:
        selected_run_mode = (
            (req_body.run_mode if req_body and req_body.run_mode else None)
            or read_frontmatter_value(spec_text, "workflow_run_mode").strip()
            or "one_stage_at_a_time"
        )
        return await _dispatch_plan_workflow_build(
            spec_path=spec_path,
            spec_text=spec_text,
            workflow_id=selected_wf_id,
            run_mode=selected_run_mode,
            preview=effective_preview,
            stage_id=req_body.stage_id if req_body else None,
            agreed_summary_digest=req_body.agreed_summary_digest if req_body else None,
            raw_limits=req_body.limits if req_body else None,
            run_id=req_body.run_id if req_body else None,
            request_id=effective_request_id,
            start_again=effective_start_again,
            approve_stage=bool(req_body.approve_stage) if req_body else False,
            request=request,
        )

    if effective_preview:
        return await _build_spec(spec_path, effective_model, None)

    claim = start_records.claim(
        _plan_key(spec_path),
        request_id=effective_request_id,
        start_again=effective_start_again,
    )
    if claim.kind == "repeat":
        return claim.answer
    if claim.kind == "active":
        return {
            "agents": claim.agents,
            "already_building": True,
            "has_unchecked_acs": True,
            "message": "This plan is already being built. Watch the Agents tab.",
        }
    if claim.kind == "unclear":
        who = f" ({', '.join(claim.agents)})" if claim.agents else ""
        return {
            "agents": [],
            "needs_check": True,
            "has_unchecked_acs": True,
            "message": (
                f"yourOS cannot tell whether the last build{who} is still working. "
                "Check the Agents tab before starting it again."
            ),
        }
    try:
        answer = await _build_spec(spec_path, effective_model, claim.start)
        claim.start.remember(answer)
        return answer
    finally:
        claim.start.finish()


async def _build_spec(
    spec_path: str, model: Optional[str], start: Optional[start_records.Start]
) -> dict:
    """One-click build: decompose if needed, then spawn a builder per open task."""
    preview = start is None  # Nothing starts or changes without a start record.
    _validate_doc_path(spec_path)
    if model is not None and model not in _VALID_BUILD_MODELS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown model '{model}'. Valid options: {sorted(_VALID_BUILD_MODELS)}",
        )
    spec_full_path = _effective_repo_root() / os.path.expanduser(spec_path)
    if not spec_full_path.exists():
        raise HTTPException(
            status_code=404, detail=f"Spec not found: {spec_path}"
        )

    spec_text = spec_full_path.read_text(encoding="utf-8", errors="replace")
    spec_repo_path = read_frontmatter_value(spec_text, "repo_path").strip() or None
    spec_id_fm = read_frontmatter_value(spec_text, "spec_id").strip().upper() or None

    with _pinned_project_root(spec_repo_path):
        # Read journey_id from frontmatter and cache it for cost attribution (→2534).
        _build_journey_id = _read_frontmatter_value(spec_text, "journey_id") or ""
        if _build_journey_id and not preview:
            _spec_journey_ids[spec_path] = _build_journey_id

        if (_read_frontmatter_value(spec_text, "frozen").lower() in ("true", "yes", "on")
                or _read_frontmatter_value(spec_text, "locked").lower() in ("true", "yes", "on")):
            return {
                "agents": [],
                "message": "This spec is locked, so building is paused. Unlock it in the spec to build.",
                "has_unchecked_acs": False,
                "locked": True,
            }
        produces = _read_frontmatter_produces(spec_text)
        artifact_template = _PRODUCES_TEMPLATE.get(produces)
        if artifact_template:
            if preview:
                return await _preview_build(spec_path, spec_text, artifact_template)
            return await _build_artifact_agent(spec_path, spec_full_path, artifact_template, start, model)
        from services.spec_types import get_spec_type
        _type_entry = get_spec_type(_read_frontmatter_value(spec_text, "type") or None)
        if "build" not in _type_entry["pipeline_phases"]:
            return {
                "agents": [],
                "message": (
                    f"This is a {_type_entry['display_name']} spec, a planning doc with no "
                    "build step. Break it into engineering specs when you are ready to build."
                ),
                "has_unchecked_acs": False,
                "no_build_phase": True,
            }

        if preview:
            return await _preview_build(spec_path, spec_text, None)

        agent_configs = await _resolve_task_configs(spec_path)
        requested_model, requested_provider = _resolve_model_and_provider(model)
        if model and agent_configs:
            for cfg in agent_configs:
                cfg["model"] = requested_model
                if requested_provider:
                    cfg["provider"] = requested_provider

        if not agent_configs:
            return dict(_NOTHING_TO_BUILD)

        try:
            from services.tracing import trace_event as _trace_event
            _trace_event(
                "spec_built_start",
                spec_path=str(spec_path),
                agent_count=len(agent_configs),
                journey_id=_build_journey_id or None,
            )
        except Exception:
            pass

        try:
            from datetime import datetime, timezone as _tz
            _build_task_ids = [
                str(cfg.get("task_id", "")).lstrip("\u2192")
                for cfg in agent_configs
                if cfg.get("task_id")
            ]
            _build_claim: dict = {
                "agent": "build",
                "source": "build",
                "started_at": datetime.now(_tz.utc).isoformat(),
                "task_ids": _build_task_ids,
            }
            if spec_path not in _spec_claims:
                _spec_claims[spec_path] = []
            _spec_claims[spec_path].append(_build_claim)
            if _build_task_ids:
                _origin_id = _resolve_origin_plan_id_for_spec(spec_path, spec_text=spec_text)
                _record_tasks_origin_plan(
                    _build_task_ids, _origin_id, repo_path=spec_repo_path
                )
        except Exception:
            logger.exception("build_spec: failed to record build claim for %s", spec_path)

        import asyncio as _asyncio
        from models.schemas import AgentSpawn

        async def _spawn_one(cfg: dict) -> tuple[str, Optional[str]]:
            """Spawn one builder. Returns (name, error_or_none)."""
            name = cfg.get("name")
            prompt = cfg.get("prompt", "")
            task_id = cfg.get("task_id", "")
            task_title = cfg.get("task_title", "")
            if not name:
                return ("", "missing agent name")
            from services.settings_store import is_review_gate_enabled as _is_rg_enabled

            _rg_on = _is_rg_enabled()
            spawn_lock = [f"tasks/{task_id}"] if task_id else [f"specs/{spec_path}"]
            if _rg_on:
                prompt_with_close = (
                    build_recheck_preamble(spawn_lock)
                    + prompt
                    + "\n\n## When done\n\n"
                    + "Commit all changes on your worktree branch and run tests before finishing. "
                    + "Do not remove or close the task yourself; yourOS will review your commit "
                    + "and close the task after merge.\n"
                )
            else:
                prompt_with_close = (
                    build_recheck_preamble(spawn_lock)
                    + prompt
                    + "\n\n## When done\n\n"
                    + "Commit all changes and run tests before finishing. "
                    + "Do not remove the task yourself; yourOS closes it automatically when your run finishes.\n"
                )
            if task_title:
                friendly_task = f"Build task {task_id}: {task_title}"
            else:
                friendly_task = f"Build task {task_id} for spec {spec_path}"
            cfg_model = cfg.get("model")
            cfg_provider = cfg.get("provider")
            if cfg_provider:
                chosen_model = cfg_model or requested_model
                chosen_provider = cfg_provider
            elif cfg_model in ("gemini", "@gemini"):
                chosen_model, chosen_provider = ("gemini-3.1-pro", "gemini")
            elif cfg_model == "codex":
                chosen_model, chosen_provider = ("codex", "codex")
            else:
                chosen_model = cfg_model or "sonnet"
                chosen_provider = requested_provider
            body = AgentSpawn(
                name=name,
                prompt=prompt_with_close,
                model=chosen_model,
                provider=chosen_provider,
                repo_path=spec_repo_path,
                spec_id=spec_id_fm,
                budget=2.0,
                template="builder",
                source="spec-build",
                task=friendly_task,
                locks=spawn_lock,
                isolation="worktree" if _rg_on else None,
                needle_id=str(task_id).lstrip("\u2192") if task_id else None,
            )
            norm_tid = str(task_id).lstrip("\u2192") if task_id else ""
            if norm_tid:
                _task_assignments[norm_tid] = name
                _spec_task_origin[norm_tid] = spec_path
                if spec_repo_path:
                    _task_repo_paths[norm_tid] = spec_repo_path
                _save_assignments()
            try:
                await start.spawn(body)
                if norm_tid and body.name != name:
                    _task_assignments[norm_tid] = body.name
                    _save_assignments()
                return (body.name, None)
            except HTTPException as e:
                if norm_tid:
                    _task_assignments.pop(norm_tid, None)
                    _spec_task_origin.pop(norm_tid, None)
                    _task_repo_paths.pop(norm_tid, None)
                return (name, str(e.detail))
            except Exception as e:  # noqa: BLE001
                if norm_tid:
                    _task_assignments.pop(norm_tid, None)
                    _spec_task_origin.pop(norm_tid, None)
                    _task_repo_paths.pop(norm_tid, None)
                return (name, str(e))

        results = await _asyncio.gather(
            *(_spawn_one(cfg) for cfg in agent_configs)
        )

        spawned: list[str] = []
        failures: list[str] = []
        for name, err in results:
            if not name:
                continue
            if err is None:
                spawned.append(name)
            else:
                failures.append(f"{name}: {err}")

        count = len(spawned)
        if count == 0:
            return {
                "agents": [],
                "message": f"Could not spawn any agents. {'; '.join(failures)}",
            }

        try:
            _set_spec_status(spec_path, "building")
        except Exception:
            logger.exception(
                "build_spec: failed to flip status to building for %s", spec_path
            )

        message = f"Spawned {count} agent{'s' if count != 1 else ''} to build this spec. Watch the Agents tab."
        if failures:
            message += f" {len(failures)} failed: {'; '.join(failures)}"

        if _build_journey_id:
            try:
                from services.tracing import trace_event as _trace_event2
                _trace_event2(
                    "spec_journey_started",
                    spec_path=str(spec_path),
                    journey_id=_build_journey_id,
                    agents=spawned,
                )
            except Exception:
                pass

        return {
            "agents": spawned,
            "message": message,
            "task_ids": [cfg.get("task_id") for cfg in agent_configs if cfg.get("task_id")],
            "journey_id": _build_journey_id or None,
        }


@router.delete("/specs/orphan-drafts")
async def delete_orphan_plan_drafts():
    """Delete plan transcript files that contain no real plan content.

    Scans transcripts/ for plan-{id}.md files whose content matches
    known orphan patterns (cancelled without work, registered-externally
    stubs, or explicit "no plan needed" messages) and removes them.

    Returns the count and paths of deleted files. Safe to call repeatedly.
    """
    import re as _re

    _plan_re = _re.compile(r"^plan-(\d+)\.md$")
    transcripts_dir = _effective_repo_root() / "transcripts"
    deleted: list[str] = []

    if not transcripts_dir.is_dir():
        return {"deleted": 0, "deleted_paths": []}

    for md in sorted(transcripts_dir.glob("plan-*.md")):
        if not _plan_re.match(md.name):
            continue
        try:
            text = md.read_text(errors="replace")
        except OSError:
            continue
        if not ostk._is_orphan_plan_transcript(text):
            continue
        rel = f"transcripts/{md.name}"
        try:
            md.unlink()
            deleted.append(rel)
        except OSError as exc:
            logger.warning("delete_orphan_plan_drafts: unlink failed %s: %s", rel, exc)

    if deleted:
        logger.info("delete_orphan_plan_drafts removed %d orphans: %s", len(deleted), deleted)
    return {"deleted": len(deleted), "deleted_paths": deleted}


@router.delete("/specs/{doc_path:path}")
async def delete_spec(doc_path: str):
    """Delete a draft or spec document by its relative path.

    The path must live under docs/draft/ or docs/spec/ inside the
    project root. Any path that escapes those directories is rejected.

    Accepts both ``docs/draft/foo.md`` (as stored in Spec.path from the
    list endpoint) and ``draft/foo.md``. Without this normalization the
    frontend's ``doc.path`` would resolve to ``docs/docs/draft/foo.md``
    and every delete would fail with 400.
    """
    # Frontend sends the full stored path as returned by list_docs.
    # User-local files (promoted specs and drafts) are stored at absolute paths
    # like /Users/.../myos/specs/foo.md. Repo-local files are relative like
    # docs/draft/foo.md. Detect user-local first so we don't try to prepend
    # "docs/" to an absolute path (which produced "docs//abs/path" and a 404).
    _abs = Path(os.path.expanduser(doc_path))
    is_user_local = (
        str(_abs).startswith(str(ostk_module.USER_SPECS_DIR.resolve()))
        or str(_abs).startswith(str(ostk_module.USER_DRAFTS_DIR.resolve()))
    )

    if is_user_local:
        _validate_doc_path(doc_path)
        target = _abs.resolve()
        if not (
            target.is_relative_to(ostk_module.USER_SPECS_DIR.resolve())
            or target.is_relative_to(ostk_module.USER_DRAFTS_DIR.resolve())
        ):
            raise HTTPException(
                status_code=400,
                detail="Path must be under ~/.youros/specs/ or ~/.youros/drafts/",
            )
    else:
        if not doc_path.startswith("docs/"):
            doc_path = "docs/" + doc_path
        _validate_doc_path(doc_path)
        docs_dir = _effective_repo_root() / "docs"
        target = (_effective_repo_root() / doc_path).resolve()
        # Safety: directory-boundary check (is_relative_to avoids prefix substring false positives)
        if not (
            target.is_relative_to((docs_dir / "draft").resolve())
            or target.is_relative_to((docs_dir / "spec").resolve())
        ):
            raise HTTPException(status_code=400, detail="Path must be under docs/draft/ or docs/spec/")
    if not target.exists():
        raise HTTPException(status_code=404, detail="Document not found")
    target.unlink()

    # Residue cleanup: every task row that was spawned from this spec is
    # an in-flight build artifact, not a free-standing task. Once the
    # spec file is gone, the tasks have nothing to build against, so
    # sweep them. Without this, the Tasks page keeps 2 to 6 orphan
    # "Build X / Ship Y" rows per demo run, and the demo script's
    # separate cleanup pass has to paper over the gap. We iterate over a
    # snapshot of the map because _delete_builder_task mutates it.
    # We compare on the stored spec_path verbatim; build_spec records
    # that exact string, and delete_spec normalises doc_path above to
    # the same "docs/..." prefix, so equality is the right match.
    stranded = [
        tid for tid, sp in list(_spec_task_origin.items()) if sp == doc_path
    ]
    deleted_tasks: list[str] = []
    for tid in stranded:
        if await _delete_builder_task(tid):
            deleted_tasks.append(tid)
    if deleted_tasks:
        logger.info(
            "delete_spec: swept %d builder task(s) for %s: %s",
            len(deleted_tasks),
            doc_path,
            deleted_tasks,
        )
    return {"result": "deleted", "cleaned_builder_tasks": deleted_tasks}


@router.post("/specs/cleanup-test-artifacts")
async def cleanup_test_artifact_specs():
    """Delete every draft/spec whose path or title matches a smoke signature.

    Walks ``ostk.list_docs()``, matches each entry against the
    test-artifact patterns above, and removes the file from disk. Safe
    to run as often as you like, it is idempotent and skips real user
    specs (anything whose title and path are both clean).

    Returns the count plus the deleted paths so the caller can log
    exactly what was removed.
    """
    try:
        docs = await ostk.list_docs()
    except OstkError as e:
        raise HTTPException(status_code=500, detail=str(e))

    deleted: list[str] = []
    for d in docs:
        path = d.get("path") or ""
        title = d.get("title") or ""
        if not path:
            continue
        if not _is_test_artifact_spec(path, title):
            continue
        target = (_effective_repo_root() / path).resolve()
        # Defense in depth: only delete files inside docs/draft/ or
        # docs/spec/ even if the listing somehow returned a path
        # outside those dirs.
        docs_dir = (_effective_repo_root() / "docs").resolve()
        if not (
            target.is_relative_to((docs_dir / "draft").resolve())
            or target.is_relative_to((docs_dir / "spec").resolve())
        ):
            continue
        try:
            if target.exists():
                target.unlink()
                deleted.append(path)
        except OSError as exc:
            logger.warning(
                "cleanup_test_artifact_specs: unlink failed for %s: %s",
                path,
                exc,
            )
            continue

    if deleted:
        logger.warning(
            "cleanup_test_artifact_specs cleaned %d leaked specs: %s",
            len(deleted),
            deleted,
        )
    return {"deleted": len(deleted), "deleted_paths": deleted}


# --- SDD Wizard ---


class WizardSuggestRequest(BaseModel):
    problem: str
    in_scope: Optional[list[str]] = None


class WizardCreateRequest(BaseModel):
    title: str
    problem: str = ""
    in_scope: list[str] = []
    out_of_scope: list[str] = []
    non_goals: list[str] = []
    criteria: list[str] = []
    technical_context: Optional[str] = None
    api_contract: Optional[str] = None
    ui_requirements: Optional[str] = None
    kind: str = "task"  # "task" (default) or "spec"
    produces: str = "code"  # "code"|"agent"|"document"|"slides"|"diagram"|"skill"
    type: str = "engineering"  # engineering|prototype|vision|customer_docs


# Maps produces value to the template agent name
_PRODUCES_TEMPLATE: dict[str, str] = {
    "agent": "builder-of-agents",
    "document": "document-drafter",
    "slides": "slides-drafter",
    "diagram": "diagram-drafter",
    "skill": "skill-builder",
}


def _inject_frontmatter_key(content: str, key: str, value: str) -> str:
    """Insert key: value into YAML frontmatter, before the closing '---' line.

    If the key already exists it is left unchanged. If there is no frontmatter
    the content is returned as-is.
    """
    from services.spec_mutations import _find_frontmatter_end, upsert_frontmatter_key

    lines = content.split("\n")
    end_idx = _find_frontmatter_end(lines)
    if end_idx is None:
        return content
    fm_block = "\n".join(lines[1:end_idx])
    if re.search(rf"(?m)^{re.escape(key)}\s*:", fm_block):
        return content
    return upsert_frontmatter_key(content, key, value)


def _read_frontmatter_value(text: str, key: str) -> str:
    """Return a frontmatter scalar value for key, or "" if absent."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith(f"{key}:"):
            return line.split(":", 1)[1].strip()
    return ""


def _read_frontmatter_produces(text: str) -> str:
    """Extract the 'produces' key from YAML frontmatter; returns 'code' if absent."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return "code"
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("produces:"):
            return line.split(":", 1)[1].strip()
    return "code"


def _wizard_system_prompt() -> str:
    return (
        "You are helping a product manager write a spec for a feature in myOS, "
        "a personal productivity OS.\n\n"
        f"myOS ALREADY SHIPS these features:\n{_MYOS_ALREADY_SHIPS}\n\n"
        "Do NOT propose criteria that duplicate existing features. "
        "Each criterion must be testable by a single builder agent. "
        "Plain language, no jargon."
    )


@router.post("/specs/wizard/suggest")
async def wizard_suggest(body: WizardSuggestRequest):
    """Given a problem statement, suggest success criteria and non-goals."""
    if not body.problem.strip():
        raise HTTPException(status_code=400, detail="Problem statement is required")

    scope_hint = ""
    if body.in_scope:
        scope_hint = "\nIn scope: " + "; ".join(body.in_scope)

    try:
        from services.ai_backend import get_ai_client

        client = await get_ai_client()
        if client is None:
            return {"criteria": [], "non_goals": [], "after_statement": ""}

        response = await client.messages.create(
            model=AC_DRAFT_MODEL,
            max_tokens=400,
            system=[{
                "type": "text",
                "text": _wizard_system_prompt(),
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{
                "role": "user",
                "content": (
                    f"Problem: {body.problem}{scope_hint}\n\n"
                    "Respond with EXACTLY this format, no extra text:\n\n"
                    "AFTER: (one sentence: 'After this ships, [who] can [what] "
                    "instead of [workaround].')\n\n"
                    "CRITERIA:\n"
                    "- (criterion 1, starts with a verb)\n"
                    "- (criterion 2)\n"
                    "- (criterion 3)\n"
                    "- (criterion 4)\n\n"
                    "NON_GOALS:\n"
                    "- (thing this does NOT do 1)\n"
                    "- (thing this does NOT do 2)"
                ),
            }],
        )
        text = response.content[0].text.strip()

        criteria = []
        non_goals = []
        after_statement = ""
        section = None
        for line in text.split("\n"):
            stripped = line.strip()
            if stripped.startswith("AFTER:"):
                after_statement = stripped[6:].strip()
                section = None
            elif stripped == "CRITERIA:":
                section = "criteria"
            elif stripped == "NON_GOALS:":
                section = "non_goals"
            elif stripped.startswith("- ") and section == "criteria":
                criteria.append(stripped[2:].strip())
            elif stripped.startswith("- ") and section == "non_goals":
                non_goals.append(stripped[2:].strip())

        return {
            "criteria": criteria[:5],
            "non_goals": non_goals[:3],
            "after_statement": after_statement,
        }
    except Exception as exc:
        logger.warning("wizard_suggest AI call failed: %s", exc)
        return {"criteria": [], "non_goals": [], "after_statement": ""}


@router.post("/specs/wizard/create")
async def wizard_create(body: WizardCreateRequest):
    """Create a task or a rich SDD spec from wizard inputs.

    When kind='task' (default): creates a task from the title and
    optional description. No spec file is written.

    When kind='spec': assembles a structured markdown spec from the wizard
    fields, creates a draft via ostk, writes the body, and auto-promotes.
    Requires a non-empty problem statement when kind='spec'.
    """
    if not body.title.strip():
        raise HTTPException(status_code=400, detail="Title is required")

    if body.kind == "task":
        description = body.problem.strip()
        try:
            payload = await _create_needle(body.title.strip(), description=description)
        except OstkError as e:
            raise HTTPException(status_code=400, detail=str(e))
        trace_event("needle_created", title=body.title.strip(), source="wizard", task_id=payload.get("task_id"))
        return {**payload, "path": None}

    if not body.problem.strip():
        raise HTTPException(status_code=400, detail="Problem statement is required")

    # Create the draft directly in ostk_module.USER_DRAFTS_DIR (→2104 pattern).
    from services.spec_templates import canonical_spec_template_body as _tmpl_body
    _title = body.title.strip()
    _slug = re.sub(r"[^a-z0-9]+", "-", _title.lower()).strip("-")[:80] or "untitled"
    ostk_module.USER_DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    _draft_file = ostk_module.USER_DRAFTS_DIR / f"{_slug}.md"
    _draft_file.write_text(
        f"---\ntitle: {_title}\nstatus: draft\n---\n\n" + _tmpl_body()
    )
    draft_path = str(_draft_file)

    from services.spec_types import SPEC_TYPES
    spec_type = body.type if body.type in SPEC_TYPES else "engineering"

    # The problem field and the criteria list are framed under type-appropriate
    # headings so each type's REQUIRED readiness section is present: vision needs
    # Success measures, customer_docs needs Audience, prototype needs a Learning
    # goal. Engineering keeps Problem + Acceptance criteria.
    _PROBLEM_HEADING = {
        "engineering": "Problem",
        "prototype": "Learning goal",
        "vision": "Why this matters",
        "customer_docs": "Audience",
    }
    _CRITERIA_HEADING = {
        "engineering": ("Acceptance criteria", True),
        "prototype": ("What we'll build", False),
        "vision": ("Success measures", False),
        "customer_docs": ("Outline", False),
    }

    sections: list[str] = []

    sections.append(f"## {_PROBLEM_HEADING[spec_type]}")
    sections.append(body.problem.strip())
    sections.append("")

    if body.in_scope:
        sections.append("## Scope")
        for item in body.in_scope:
            sections.append(f"- {item}")
        sections.append("")

    if body.out_of_scope:
        sections.append("## Out of scope")
        for item in body.out_of_scope:
            sections.append(f"- {item}")
        sections.append("")

    if body.non_goals:
        sections.append("## Non-goals")
        for item in body.non_goals:
            sections.append(f"- {item}")
        sections.append("")

    if body.criteria:
        crit_heading, as_checkbox = _CRITERIA_HEADING[spec_type]
        sections.append(f"## {crit_heading}")
        for item in body.criteria:
            sections.append(f"- [ ] {item}" if as_checkbox else f"- {item}")
        sections.append("")

    if body.technical_context:
        sections.append("## Technical context")
        sections.append(body.technical_context.strip())
        sections.append("")

    if body.api_contract:
        sections.append("## API contract")
        sections.append(body.api_contract.strip())
        sections.append("")

    if body.ui_requirements:
        sections.append("## UI requirements")
        sections.append(body.ui_requirements.strip())
        sections.append("")

    body_text = "\n".join(sections)

    full_path = Path(draft_path)  # already absolute in ostk_module.USER_DRAFTS_DIR
    ac_written = False
    if full_path.exists():
        content = full_path.read_text()
        # Record the spec type so readiness uses the right per-type profile.
        content = _inject_frontmatter_key(content, "type", spec_type)
        # Inject produces into YAML frontmatter when it's not the default "code"
        if body.produces and body.produces != "code":
            content = _inject_frontmatter_key(content, "produces", body.produces)
        if content.endswith("\n"):
            content += "\n" + body_text
        else:
            content += "\n\n" + body_text
        full_path.write_text(content)
        ac_written = bool(body.criteria)

    status = "draft"
    promoted_path: str | None = None
    if ac_written:
        try:
            promoted_path = await ostk.doc_promote(draft_path)
            status = "ready"
        except OstkError:
            pass

    trace_event(
        "spec_created",
        path=draft_path,
        source="wizard",
        status=status,
        sections=len(sections),
    )
    return {
        "result": str(full_path),
        "status": status,
        "promoted_path": promoted_path,
        "path": promoted_path or draft_path,
    }


# ---------------------------------------------------------------------------
# →1470  Backfill and Archive endpoints
# ---------------------------------------------------------------------------

_BACKFILL_SECTIONS: list[tuple[str, str]] = [
    ("Problem", "_What's broken and who's affected._"),
    ("Goals", "_What success looks like._"),
    ("Non-goals", "_What is explicitly out of scope._"),
    ("Solution", "_How we will solve the problem._"),
    ("Edge cases", "_Scenarios that need special handling._"),
    ("Success criteria", "_How we know this is done._"),
    ("Acceptance criteria", "_Checkboxes the implementer must tick._"),
    ("Verification", "_How the solution was confirmed to work._"),
    ("USER FEEDBACK", "_Open questions and user responses._"),
    ("DECISION", "_Final decisions made and their rationale._"),
]


@router.post("/specs/{slug}/backfill")
async def backfill_spec(slug: str):
    """Append any missing required sections to a spec in ~/.youros/specs/.

    Reads ~/.youros/specs/<slug>.md, finds the subset of the 10 required
    sections that are absent, and appends each missing one as a
    section-header + one-line placeholder:

        ## Problem
        _What's broken and who's affected._

    Returns the updated file content and path.  Idempotent: sections that
    already exist are left untouched.
    """
    from services import ostk as ostk_module

    spec_file = ostk_module.USER_SPECS_DIR / f"{slug}.md"
    if not spec_file.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {slug}")

    appended: list[str] = []

    def _add_missing(content: str) -> str:
        additions = []
        for section_name, placeholder in _BACKFILL_SECTIONS:
            if f"## {section_name}" not in content:
                additions.append(f"\n## {section_name}\n{placeholder}\n")
                appended.append(section_name)
        if not additions:
            return content
        return content.rstrip("\n") + "\n" + "".join(additions)

    new_content, _ = edit_spec_text(spec_file, _add_missing)

    trace_event("spec_backfill", path=str(spec_file), added=appended)
    return {
        "path": str(spec_file),
        "content": new_content,
        "added_sections": appended,
    }


@router.post("/specs/{slug}/archive")
async def archive_spec(slug: str):
    """Move a spec from ~/.youros/specs/<slug>.md to ~/.youros/specs/archive/<ts>-<slug>.md (→1512).

    Returns the new path.  The original file is removed.
    404 if the spec does not exist.
    409 if the spec is already in the archive directory.
    """
    from datetime import timezone
    from services import ostk as ostk_module

    archive_dir = ostk_module.USER_SPECS_DIR / "archive"

    # 409 if already archived (file found in archive/ by any ts prefix)
    if archive_dir.is_dir():
        existing = list(archive_dir.glob(f"*-{slug}.md"))
        if existing:
            raise HTTPException(
                status_code=409,
                detail=f"Spec '{slug}' is already archived at {existing[0].name}",
            )

    spec_file = ostk_module.USER_SPECS_DIR / f"{slug}.md"
    if not spec_file.exists():
        raise HTTPException(status_code=404, detail=f"Spec not found: {slug}")

    import datetime as _dt
    ts = _dt.datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / f"{ts}-{slug}.md"

    spec_file.rename(dest)

    trace_event("spec_archive", slug=slug, path=str(dest))
    return {"path": str(dest)}


# --- Spec board reconciliation (spec-board cleanup, 2026-06-14) ---
# Two manual-correction surfaces for the cases the auto-advance / auto-archive
# rules in list_specs do not cover: assigning IDs to specs promoted before
# _next_spec_id existed, and overriding a status that drifted out of sync.

# Statuses a spec frontmatter may carry. "spec" is the legacy promoted value
# (list_specs maps it to "ready" for display); kept so a PATCH can round-trip it.
_VALID_SPEC_STATUSES = {
    "draft",
    "ready",
    "spec",
    "building",
    "complete",
    "completed",
    "done",
    "shipped",
    "implemented",
    "closed",
    "deferred",
    "archived",
}


class SpecStatusUpdate(BaseModel):
    status: str


class SpecCompleteRequest(BaseModel):
    archive: bool = False


def _spec_has_pending_review(spec_path: str, task_ids: list[str]) -> Optional[str]:
    """Return a blocking reason if Require review is on and any linked review is unmerged."""
    from services.review_gate import (
        is_task_awaiting_review_merge,
        list_all_records,
    )
    from services.settings_store import is_review_gate_enabled

    if not is_review_gate_enabled():
        return None

    seen_tids: set[str] = set()
    for raw_tid in task_ids:
        norm = str(raw_tid or "").strip().lstrip("\u2192")
        if not norm or norm in seen_tids:
            continue
        seen_tids.add(norm)
        if is_task_awaiting_review_merge(norm):
            return f"Task →{norm} is still awaiting review and merge before this spec can be completed."

    try:
        target_resolved = str((_effective_repo_root() / os.path.expanduser(spec_path)).resolve())
    except OSError:
        target_resolved = str(spec_path)

    for rec in list_all_records():
        if rec.get("state") == "merged":
            continue
        rec_spec = str(rec.get("spec_path") or "").strip()
        if not rec_spec:
            continue
        try:
            rec_resolved = str((_effective_repo_root() / os.path.expanduser(rec_spec)).resolve())
        except OSError:
            rec_resolved = rec_spec
        if rec_spec == spec_path or rec_resolved == target_resolved:
            branch = rec.get("branch_name") or "unknown branch"
            return f"Review for branch '{branch}' is still awaiting approval and merge."

    return None


async def complete_spec_deliberately(
    spec_path: str,
    *,
    archive: bool = False,
) -> dict:
    """Deliberately mark a spec complete (and optionally archive it), respecting Require review.

    Raises HTTPException(404) if the spec file does not exist and
    HTTPException(409) if Require review is enabled and a linked review is not
    yet merged.
    """
    from datetime import datetime as _dt, timezone as _tz

    _validate_doc_path(spec_path)
    full = _effective_repo_root() / os.path.expanduser(spec_path)
    if not full.exists() or not full.is_file():
        raise HTTPException(status_code=404, detail="Spec not found")

    parsed = ostk._parse_doc_frontmatter(full, fallback_status="spec")
    linked_ids: list[str] = list(parsed.get("task_ids") or [])
    for tid, origin_sp in _spec_task_origin.items():
        if origin_sp == spec_path or origin_sp == str(full):
            linked_ids.append(tid)

    blocked_reason = _spec_has_pending_review(str(full), linked_ids)
    if blocked_reason:
        raise HTTPException(status_code=409, detail=blocked_reason)

    completed_at = _dt.now(_tz.utc).isoformat()
    prior_status = str(parsed.get("status") or "").strip().lower()
    was_complete = prior_status in ostk_module.COMPLETED_SPEC_STATUSES

    ostk._write_status_to_frontmatter(full, "complete")
    try:
        edit_spec_text(
            full,
            lambda text: _frontmatter_set_key(text, "journey_complete", completed_at),
            bump_revision=False,
        )
    except OSError:
        pass

    final_path = full
    archived = False
    if archive:
        try:
            if full.parent.resolve() == ostk_module.USER_SPECS_DIR.resolve():
                archive_dir = ostk_module.USER_SPECS_DIR / "archive"
                archive_dir.mkdir(parents=True, exist_ok=True)
                ts = _dt.now(_tz.utc).strftime("%Y-%m-%dT%H%M%SZ")
                dest = archive_dir / f"{ts}-{full.stem}.md"
                full.rename(dest)
                final_path = dest
                archived = True
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not archive spec: {exc}")

    if not was_complete:
        _fire_spec_complete_notification(str(final_path))

    try:
        spec_text = final_path.read_text()
    except OSError:
        spec_text = ""

    trace_event(
        "spec_complete",
        spec_path=str(final_path),
        archived=archived,
    )
    return {
        "ok": True,
        "status": "complete",
        "path": str(final_path),
        "archived": archived,
        "unchecked_criteria": _parse_unchecked_ac_bullets(spec_text),
    }


@router.post("/specs/{spec_path:path}/complete")
async def complete_spec_endpoint(
    spec_path: str,
    body: Optional[SpecCompleteRequest] = None,
):
    """Deliberately mark a spec complete (and optionally archive it).

    Respects the Require review gate: returns 409 if any linked task or spec
    review record is still unmerged.
    """
    archive = bool(body.archive) if body is not None else False
    return await complete_spec_deliberately(spec_path, archive=archive)


@router.post("/specs/reconcile-ids")
async def reconcile_spec_ids():
    """Assign a sequential spec_id to every ~/.youros/specs/ spec that lacks one.

    Uses the same _next_spec_id scan used at promote time, so IDs continue the
    existing S### sequence and are never reused or renumbered. Idempotent:
    specs that already carry a spec_id are skipped, and the archive/ subdir is
    never touched (glob is non-recursive). Returns the assignments made plus the
    count skipped.
    """
    specs_dir = ostk_module.USER_SPECS_DIR
    if not specs_dir.is_dir():
        return {"assigned": [], "skipped": 0}

    assigned: list[dict] = []
    skipped = 0
    # Deterministic order so a re-run after a partial failure is stable.
    for md in sorted(specs_dir.glob("*.md")):
        try:
            text = md.read_text()
        except OSError:
            continue
        if not text.lstrip().startswith("---"):
            continue  # no frontmatter -> nothing to inject into
        if _read_frontmatter_value(text, "spec_id"):
            skipped += 1
            continue
        new_id = ostk_module.OstkService._next_spec_id([specs_dir], youros_home() / "spec_receipts")
        new_text = _inject_frontmatter_key(text, "spec_id", new_id)
        if new_text == text:
            continue  # inject failed (malformed frontmatter)
        try:
            edit_spec_text(
                md,
                lambda current: _inject_frontmatter_key(current, "spec_id", new_id),
                bump_revision=False,
            )
        except OSError:
            continue
        assigned.append({"file": md.name, "spec_id": new_id})

    trace_event("spec_reconcile_ids", assigned=[a["spec_id"] for a in assigned])
    return {"assigned": assigned, "skipped": skipped}


@router.patch("/specs/{spec_path:path}/status")
async def patch_spec_status(spec_path: str, body: SpecStatusUpdate):
    """Set a spec's frontmatter ``status:`` line (manual override).

    For the cases auto-advance does not reach: a shipped spec whose tasks were
    never closed, or a status flag that drifted. Validates against the known
    status set and rejects unknown values with 422. 404 if the spec does not
    exist or has no status line to flip.
    """
    new_status = body.status.strip().lower()
    if new_status not in _VALID_SPEC_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid status '{body.status}'. Allowed: {sorted(_VALID_SPEC_STATUSES)}",
        )
    _validate_doc_path(spec_path)
    from services.ostk import COMPLETED_SPEC_STATUSES as _COMPLETED_SPEC_STATUSES
    if new_status in _COMPLETED_SPEC_STATUSES:
        full = _effective_repo_root() / os.path.expanduser(spec_path)
        if full.exists() and full.is_file():
            parsed = ostk._parse_doc_frontmatter(full, fallback_status="spec")
            linked_ids: list[str] = list(parsed.get("task_ids") or [])
            for tid, origin_sp in _spec_task_origin.items():
                if origin_sp == spec_path or origin_sp == str(full):
                    linked_ids.append(tid)
            blocked_reason = _spec_has_pending_review(str(full), linked_ids)
            if blocked_reason:
                raise HTTPException(status_code=409, detail=blocked_reason)
    # _set_spec_status joins spec_path onto PROJECT_ROOT; an absolute user-local
    # path wins that join (Path('/root') / '/abs' == '/abs'), so both repo-relative
    # and ~/.youros absolute paths resolve correctly.
    result = _set_spec_status(spec_path, new_status)
    if result is None:
        raise HTTPException(status_code=404, detail="Spec not found or has no status line")
    response: dict = {"ok": True, "status": new_status}
    if new_status in _COMPLETED_SPEC_STATUSES:
        # →2231 →2234: marking done with unchecked criteria always succeeds;
        # the unchecked list rides along as information, never a refusal.
        # The status flip above already happened unconditionally.
        full = _effective_repo_root() / os.path.expanduser(spec_path)
        try:
            spec_text = full.read_text()
        except OSError:
            spec_text = ""
        response["unchecked_criteria"] = _parse_unchecked_ac_bullets(spec_text)
    return response


# --- Backward-compatible aliases for /api/docs/* ---
# These mirror every /api/specs/* route so existing bookmarks, external
# callers, and in-flight frontend builds keep working during migration.

_compat = APIRouter(tags=["docs-compat"])


@_compat.get("/docs")
async def list_docs_compat():
    return await list_specs()


@_compat.post("/docs/draft")
async def create_draft_compat(body: SpecDraftCreate):
    return await create_draft(body)

