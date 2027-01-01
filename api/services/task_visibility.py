"""Shared task visibility helper for user-facing task lists.

The Tasks page hides three classes of tasks by default:
  1. e2e smoke-test tasks (titles starting with "e2e-", case-insensitive).
  2. Session tasks auto-filed by the SessionStart hook.
  3. Closed or shelved tasks.

Any user-facing endpoint that renders tasks (dashboard focus, briefing
action items, etc.) must run candidate tasks through ``is_visible_task``
so the UI agrees everywhere. Admin and debug endpoints, plus
``/api/tasks?include_test_data=true``, should bypass this helper.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Optional

if TYPE_CHECKING:
    from services.task_source_store import TaskSourceStore

_SESSION_TITLE_RE = re.compile(r"^Claude Code session claude-code-", re.IGNORECASE)
# Tasks created by automation_outputs.auto_create_tasks embed the source
# name inside the description as ``called 'NAME'``. An ``e2e-`` prefix
# there means the task came from an e2e probe run, even when the title
# itself reads like a real user task.
_E2E_DESCRIPTION_SOURCE_RE = re.compile(r"called ['\"]e2e-", re.IGNORECASE)


def is_e2e_task(task: dict) -> bool:
    """Return True when the task is an e2e smoke-test leftover.

    Matches on either the title prefix (``e2e-``) or an embedded
    ``called 'e2e-...'`` marker inside the description. The description
    check catches leaks from ``/chat/roadmap/create-tasks`` where the
    generated title is a real user-readable phrase but the automation
    source name is e2e- prefixed.
    """
    title = (task.get("title") or "").lower()
    if title.startswith("e2e-"):
        return True
    description = task.get("description") or ""
    if _E2E_DESCRIPTION_SOURCE_RE.search(description):
        return True
    return False


def is_session_task(task: dict) -> bool:
    """Return True for tasks auto-filed by the SessionStart hook.

    Matches the frontend ``isSessionTask`` helper and the GET /tasks
    filter in ``api/routers/tasks.py``.
    """
    desc = task.get("description") or ""
    title = task.get("title") or ""
    if desc.startswith("session-task:"):
        return True
    if "Auto-filed by SessionStart hook" in desc:
        return True
    if _SESSION_TITLE_RE.match(title):
        return True
    return False


def is_ac_child_task(task: dict) -> bool:
    """Return True for spec-derived acceptance-criteria child tasks.

    AC tasks are auto-created by ostk when a spec file is broken into
    per-requirement rows. They are identified by the absence of an explicit
    priority (real tasks created via ``ostk work add`` always carry P0–P4)
    combined with a ``spec_ref`` back-pointer to the source spec.

    These are excluded from user-facing task lists and counts so the
    headline number reflects distinct work initiatives, not individual
    acceptance-criteria items. The ``_read_active_store_ids`` filter in
    ostk.list_tasks already excludes them in production (they live outside
    ``issues.jsonl``). This function makes the exclusion explicit so test
    environments and any future code path that bypasses that filter remain
    correct.
    """
    # Real tasks always carry a priority; AC rows do not.
    if task.get("priority"):
        return False
    # Must also have a spec back-pointer to avoid misclassifying
    # legitimately un-prioritised tasks filed by other means.
    return bool(task.get("spec_ref"))


_TEST_TASK_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"^test[:\s_]", re.IGNORECASE),
    re.compile(r"^test$", re.IGNORECASE),
    re.compile(r"^diagnose_test", re.IGNORECASE),
    re.compile(r"\bpls\s+delete\b", re.IGNORECASE),
    re.compile(r"\bplease\s+delete\b", re.IGNORECASE),
    re.compile(r"^diagnose\d+$", re.IGNORECASE),
)


def is_test_task(task: dict) -> bool:
    """Return True when the task title is a test/diagnostic placeholder.

    Matches patterns like "DIAGNOSE_TEST: pls delete", "DIAGNOSE2", "TEST",
    "test task", so they are excluded from user-facing summaries.
    """
    title = (task.get("title") or "").strip()
    for pat in _TEST_TASK_PATTERNS:
        if pat.search(title):
            return True
    return False


# Throwaway title patterns: broader than ``is_test_task``. Covers:
#   * The prefix standing alone as the entire title: ``DIAGNOSE``,
#     ``PROBE``, ``SCRATCH``, ``TEMP``, any case.
#   * The prefix in ALL CAPS followed by a non-letter, e.g.
#     ``DIAGNOSE pls delete``, ``PROBE: 42``, ``TEMP-123``. Real task
#     titles use sentence case like ``Diagnose slow DB queries``, which
#     is not in all caps, so they fall through.
#   * Already-handled cases (``DIAGNOSE_TEST``, ``DIAGNOSE2``, etc) still
#     match via the earlier ``_TEST_TASK_PATTERNS`` entries used by
#     ``is_test_task``.
# The two-branch design lets us extend junk prefixes without swatting
# real mixed-case tasks like ``Diagnose 500 api_error in other sessions``.
_THROWAWAY_PREFIX_RE = re.compile(
    r"^(diagnose|probe|scratch|temp)$",
    re.IGNORECASE,
)
_THROWAWAY_UPPER_PREFIX_RE = re.compile(
    r"^(DIAGNOSE|PROBE|SCRATCH|TEMP)(?:[^A-Za-z]|$)",
)

# Accidental LLM dumps that got filed as tasks. These are usually long
# paragraphs that start with a descriptive verb or an article. We match
# titles that start with one of these phrases AND are long, so a short
# real task like "The login flow" still gets through.
_LLM_DUMP_START_PHRASES: tuple[str, ...] = (
    "chat interface displays",
    "the user ",
    "this ",
    "a user ",
    "an ",
    "here ",
    "here's ",
    "here is ",
    "i will ",
    "i'll ",
    "we will ",
    "we'll ",
    "as an ai",
    "user can ",
    "users can ",
    "both models ",
    "both agents ",
    "both ai ",
    "each model ",
    "when the user",
    "when a user",
)


def _looks_like_llm_dump(title: str) -> bool:
    """Return True when the title looks like an accidental LLM response.

    Two signals:
      * Length over 100 characters. Real task titles are short
        imperatives like "Ship the roadmap" or "Fix login flow". A
        100+ char title is almost always pasted text, a feature spec
        sentence, or an LLM response that got filed as a task.
      * Title starts with a phrase typical of LLM descriptive prose
        (``The user ``, ``This ``, ``Both models ``, etc).
    Either signal alone is enough.
    """
    if not title:
        return False
    if len(title) > 100:
        return True
    lowered = title.lower()
    for phrase in _LLM_DUMP_START_PHRASES:
        if lowered.startswith(phrase):
            return True
    return False


def is_throwaway_task(task: dict) -> bool:
    """Return True when a task should be excluded from briefings everywhere.

    One helper used by every briefing enumeration (open tasks, closed
    yesterday, action items) so the rule stays consistent across surfaces.
    Previously ``is_test_task`` was applied to closed_yesterday only, and
    patterns like a bare ``DIAGNOSE`` prefix or an accidental LLM response
    leaked through. This helper extends the rule to:

      * Case-insensitive prefix of DIAGNOSE, TEST, PROBE, SCRATCH, TEMP.
      * Titles longer than 120 chars, or titles that start with one of
        several tell-tale LLM response phrases (``The ``, ``Chat interface
        displays``, etc).
      * The literal ``pls delete`` / ``please delete`` substring anywhere.

    Extending the rule: add patterns to ``_THROWAWAY_PREFIX_RE`` or
    ``_LLM_DUMP_START_PHRASES`` and add a row to the test table.
    """
    if is_test_task(task):
        return True
    title = (task.get("title") or "").strip()
    if not title:
        return False
    if _THROWAWAY_PREFIX_RE.match(title):
        return True
    if _THROWAWAY_UPPER_PREFIX_RE.match(title):
        return True
    if _looks_like_llm_dump(title):
        return True
    return False


def is_closed_or_shelved(task: dict) -> bool:
    """Return True when the task is closed or shelved."""
    return task.get("status") in ("closed", "shelved")


def is_hidden_internal_task(task: dict) -> bool:
    """Return True when a task row is a hidden checklist, session, or e2e internal artifact."""
    return is_e2e_task(task) or is_session_task(task) or is_ac_child_task(task)


def is_visible_task(task: dict) -> bool:
    """Return True when the task belongs in a user-facing open task list.

    A task is visible when it is NOT an e2e leftover, NOT a session
    task, NOT a hidden AC checklist child row, and NOT closed or shelved.
    This mirrors the default filter applied to the /api/tasks list view
    so the Dashboard, the briefing action items, and plan task counts
    stay in sync.
    """
    if is_hidden_internal_task(task):
        return False
    if is_closed_or_shelved(task):
        return False
    return True


def _read_repo_active_store_tasks(repo_root: Path) -> list[dict]:
    """Read active store task entries directly from repo_root/.ostk when no tasks list is supplied."""
    entries_by_id: dict[str, dict] = {}
    for rel in (Path(".ostk") / "needles" / "issues.jsonl", Path(".ostk") / "issues.jsonl"):
        p = repo_root / rel
        if not p.is_file():
            continue
        try:
            for raw_line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                tid = str(entry.get("id") or "").strip()
                if tid:
                    entries_by_id[tid] = entry
        except OSError:
            continue
    return list(entries_by_id.values())


def _collect_plan_keys(
    spec_id: Optional[str],
    spec_path: Optional[str] = None,
) -> list[str]:
    keys: list[str] = []
    for raw in (spec_id, spec_path):
        cleaned = str(raw or "").strip()
        if cleaned and cleaned not in keys:
            keys.append(cleaned)
    return keys


def resolve_plan_linked_task_ids(
    repo_path: Optional[str | Path],
    spec_id: Optional[str],
    *,
    plan_uid: Optional[str] = None,
    linked_task_ids: Optional[Iterable[str]] = None,
    spec_path: Optional[str] = None,
    source_store: Optional[TaskSourceStore] = None,
) -> list[str]:
    """Return normalized task IDs linked to a plan, including saved task_source_store links."""
    from services.task_source_store import normalize_project_key, task_source_store as default_store

    store = source_store if source_store is not None else default_store
    proj_key = normalize_project_key(repo_path)
    plan_keys = _collect_plan_keys(spec_id, spec_path=spec_path)
    if not plan_keys and not linked_task_ids:
        return []
    return store.get_plan_linked_task_ids(
        plan_keys,
        repo_path=proj_key,
        plan_uid=plan_uid,
        explicit_task_ids=linked_task_ids,
    )


def count_plan_linked_tasks(
    repo_path: Optional[str | Path],
    spec_id: Optional[str],
    tasks: Optional[Iterable[dict]] = None,
    *,
    plan_uid: Optional[str] = None,
    linked_task_ids: Optional[Iterable[str]] = None,
    spec_path: Optional[str] = None,
    source_store: Optional[TaskSourceStore] = None,
) -> dict[str, int | bool | str]:
    """Count open and finished tasks linked to a plan using the Tasks page visibility rules.

    Hidden internal rows (AC checklist children, auto-filed session rows, and e2e leftovers)
    are never counted as tasks. Tasks explicitly deleted by a person leave the count, while
    tasks deleted by an agent keep their finished tombstone and still count toward completed.
    """
    from services.task_source_store import (
        normalize_project_key,
        normalize_task_id,
        task_source_store as default_store,
    )

    store = source_store if source_store is not None else default_store
    proj_key = normalize_project_key(repo_path)
    plan_keys = _collect_plan_keys(spec_id, spec_path=spec_path)
    plan_key_set = set(plan_keys)
    clean_uid = (
        plan_uid.strip()
        if isinstance(plan_uid, str) and plan_uid.strip()
        else None
    )

    explicit_ids: list[str] = []
    for raw_tid in linked_task_ids or []:
        norm_tid = normalize_task_id(str(raw_tid))
        if norm_tid and norm_tid not in explicit_ids:
            explicit_ids.append(norm_tid)

    if not plan_keys and not explicit_ids:
        return {
            "total": 0,
            "completed": 0,
            "open": 0,
            "has_linked_tasks": False,
            "label": "No linked tasks",
        }

    if tasks is None:
        raw_tasks: list[dict] = (
            _read_repo_active_store_tasks(Path(proj_key))
            if proj_key and Path(proj_key).is_dir()
            else []
        )
    else:
        raw_tasks = [t for t in tasks if isinstance(t, dict)]

    live_by_id: dict[str, dict] = {}
    hidden_ids: set[str] = set()
    dict_linked_ids: set[str] = set()
    explicit_set = set(explicit_ids)

    for t in raw_tasks:
        task_repo = t.get("repo_path")
        if isinstance(task_repo, str) and task_repo.strip():
            if normalize_project_key(task_repo) != proj_key:
                continue
        norm_id = normalize_task_id(str(t.get("id") or ""))
        if not norm_id:
            continue
        if is_hidden_internal_task(t):
            hidden_ids.add(norm_id)
            continue
        live_by_id[norm_id] = t

        row_origin = str(t.get("origin_plan_id") or "").strip()
        if row_origin and row_origin in plan_key_set:
            row_uid_raw = t.get("origin_plan_uid")
            row_uid = (
                row_uid_raw.strip()
                if isinstance(row_uid_raw, str) and row_uid_raw.strip()
                else None
            )
            if clean_uid is None or row_uid == clean_uid or (row_uid is None and norm_id in explicit_set):
                dict_linked_ids.add(norm_id)

    records = store.get_plan_task_records(
        plan_keys,
        repo_path=proj_key,
        plan_uid=clean_uid,
        explicit_task_ids=explicit_ids,
    )
    person_deleted_ids = records["person_deleted_ids"]
    agent_deleted_ids = records["agent_deleted_ids"]
    saved_linked_ids = records["linked_ids"]

    candidate_ids = (
        (explicit_set | saved_linked_ids | agent_deleted_ids | dict_linked_ids)
        - person_deleted_ids
        - hidden_ids
    )

    completed = 0
    open_count = 0
    for tid in candidate_ids:
        live = live_by_id.get(tid)
        if live is not None:
            if live.get("status") == "closed":
                completed += 1
            else:
                open_count += 1
        else:
            # Missing from live active tasks while linked and not person-deleted
            # (for example, agent-deleted tombstone or rotated closed history).
            completed += 1

    total = completed + open_count
    return {
        "total": total,
        "completed": completed,
        "open": open_count,
        "has_linked_tasks": total > 0,
        "label": "No linked tasks" if total == 0 else f"{completed} of {total}",
    }
