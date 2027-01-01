"""Persistent side-store for task source, source_ref, and origin_plan_id fields.

Stored in ~/.youros/task_source.json. Format:
  {
    "<task_id>": {"source": "slack", "source_ref": "slack:C123/..."},
    "__origin_plans__": {
      "<canonical_project_path>": {
        "<normalized_task_id>": "<origin_plan_id>"
      }
    },
    "__origin_plan_uids__": {
      "<canonical_project_path>": {
        "<normalized_task_id>": "<plan_uid>"
      }
    },
    "__plan_tasks__": {
      "<canonical_project_path>": {
        "<plan_scope_key>": {
          "<normalized_task_id>": {
            "origin_plan_id": "<origin_plan_id>",
            "plan_uid": "<plan_uid_or_null>",
            "agent_deleted_completed": false,
            "person_deleted": false
          }
        }
      }
    }
  }

Existing tasks without entries read as None for all fields.
Origin plan IDs and tombstones are scoped per canonical project path + plan key
(including optional plan_uid / created_at fingerprint) so two projects that
share the same numeric task ID never collide, and a deleted plan's old progress
never leaks onto a new plan that receives the same S0NN ID.
"""

from __future__ import annotations

import logging
import os
import threading
from functools import wraps
from pathlib import Path
from typing import Iterable, Optional

from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import load_json
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

TASK_SOURCE_PATH = youros_home() / "task_source.json"

_MAX_SOURCE_REF_LEN = 500
_ORIGIN_PLANS_KEY = "__origin_plans__"
_ORIGIN_PLAN_UIDS_KEY = "__origin_plan_uids__"
_PLAN_TASKS_KEY = "__plan_tasks__"
_PERSON_DELETED_BUCKET = "__person_deleted__"


def normalize_task_id(task_id: str) -> str:
    """Normalize a task ID by stripping whitespace and any leading arrow."""
    return str(task_id or "").strip().lstrip("→")


def normalize_project_key(repo_path: Optional[str | Path] = None) -> str:
    """Resolve a stable, canonical project key for origin_plan_id scoping.

    Falls back to the active ostk working directory when repo_path is omitted.
    Pure Python when .git is a directory or worktree file so task list reads stay fast.
    """
    raw: Optional[str] = None
    if repo_path is not None and str(repo_path).strip():
        raw = str(repo_path).strip()
    else:
        try:
            from services.ostk import get_effective_root, ostk

            cwd_val = getattr(ostk, "cwd", None)
            if isinstance(cwd_val, str) and cwd_val.strip():
                raw = cwd_val.strip()
            else:
                raw = str(get_effective_root())
        except Exception:
            raw = None
    if not raw:
        return ""
    try:
        resolved = Path(raw).expanduser().resolve()
    except OSError:
        return os.path.abspath(os.path.expanduser(raw))
    try:
        if (resolved / ".git").is_file():
            from services.repo_identity import _parse_gitdir_file

            parent = _parse_gitdir_file(resolved)
            if parent is not None:
                return str(parent)
    except Exception:
        pass
    return str(resolved)


def build_plan_scope_key(
    origin_plan_id: Optional[str],
    plan_uid: Optional[str] = None,
) -> str:
    """Build a plan bucket key combining origin_plan_id and optional plan_uid."""
    clean_id = str(origin_plan_id or "").strip()
    if not clean_id:
        return ""
    clean_uid = str(plan_uid or "").strip()
    return f"{clean_id}::{clean_uid}" if clean_uid else clean_id


def resolve_origin_plan_id(
    source_map: dict,
    task_id: str,
    repo_path: Optional[str | Path] = None,
) -> Optional[str]:
    """Read a task's project-scoped origin_plan_id from a pre-loaded store dict."""
    norm_tid = normalize_task_id(task_id)
    if not norm_tid or not isinstance(source_map, dict):
        return None
    origin_plans = source_map.get(_ORIGIN_PLANS_KEY)
    if isinstance(origin_plans, dict):
        proj_key = normalize_project_key(repo_path)
        proj_map = origin_plans.get(proj_key)
        if isinstance(proj_map, dict):
            val = proj_map.get(norm_tid)
            if isinstance(val, str) and val.strip():
                return val.strip()
    # Fallback for flat/mocked dicts that carry origin_plan_id directly on a task row.
    entry = source_map.get(task_id)
    if not isinstance(entry, dict) and norm_tid != task_id:
        entry = source_map.get(norm_tid)
    if isinstance(entry, dict):
        val = entry.get("origin_plan_id")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def resolve_origin_plan_uid(
    source_map: dict,
    task_id: str,
    repo_path: Optional[str | Path] = None,
) -> Optional[str]:
    """Read a task's project-scoped plan_uid fingerprint from a pre-loaded store dict."""
    norm_tid = normalize_task_id(task_id)
    if not norm_tid or not isinstance(source_map, dict):
        return None
    uid_map_all = source_map.get(_ORIGIN_PLAN_UIDS_KEY)
    if isinstance(uid_map_all, dict):
        proj_key = normalize_project_key(repo_path)
        proj_uids = uid_map_all.get(proj_key)
        if isinstance(proj_uids, dict):
            val = proj_uids.get(norm_tid)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _one_at_a_time(change):
    """Read, change and save as one step, so two changes never lose one."""
    @wraps(change)
    def locked(self, *args, **kwargs):
        with self._lock, exclusive_file_lock(self._path.with_name(f".{self._path.name}.lock")):
            return change(self, *args, **kwargs)
    return locked


class TaskSourceStore:
    def __init__(self, path: Path = TASK_SOURCE_PATH):
        self._path = path
        self._lock = threading.RLock()
        self._ensure_exists()

    def _ensure_exists(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            atomic_write_json(self._path, {})

    def _load(self) -> Optional[dict[str, dict]]:
        """The saved links, or None when the file is there but cannot be read.

        A damaged file is moved aside whole and flagged, then links start empty.
        On None, never save: that would replace links that may still be fine.
        """
        try:
            with self._lock:
                return load_json(self._path, {}, keep_going=True)
        except OSError:
            logger.exception("Could not read task links in %s", self._path)
            return None

    def _save(self, data: dict[str, dict]) -> None:
        atomic_write_json(self._path, data)

    @_one_at_a_time
    def set_source(
        self,
        task_id: str,
        source: Optional[str],
        source_ref: Optional[str] = None,
    ) -> None:
        if not task_id:
            return
        data = self._load()
        if data is None:
            return
        if source is None and source_ref is None:
            data.pop(task_id, None)
        else:
            entry: dict = {}
            if source is not None:
                entry["source"] = source
            if source_ref is not None:
                entry["source_ref"] = source_ref[:_MAX_SOURCE_REF_LEN]
            data[task_id] = entry
        self._save(data)

    def get_source(self, task_id: str) -> dict:
        data = self._load() or {}
        entry = data.get(task_id, {})
        if not isinstance(entry, dict):
            entry = {}
        return {
            "source": entry.get("source"),
            "source_ref": entry.get("source_ref"),
        }

    @_one_at_a_time
    def set_task_origin_plan(
        self,
        task_id: str,
        origin_plan_id: Optional[str],
        repo_path: Optional[str | Path] = None,
        *,
        plan_uid: Optional[str] = None,
    ) -> None:
        """Persist a nullable project-scoped origin_plan_id (and optional plan_uid) for task_id."""
        norm_tid = normalize_task_id(task_id)
        if not norm_tid:
            return
        proj_key = normalize_project_key(repo_path)
        data = self._load()
        if data is None:
            return

        origin_plans = data.get(_ORIGIN_PLANS_KEY)
        if not isinstance(origin_plans, dict):
            origin_plans = {}
        proj_map = origin_plans.get(proj_key)
        if not isinstance(proj_map, dict):
            proj_map = {}

        origin_uids = data.get(_ORIGIN_PLAN_UIDS_KEY)
        if not isinstance(origin_uids, dict):
            origin_uids = {}
        proj_uids = origin_uids.get(proj_key)
        if not isinstance(proj_uids, dict):
            proj_uids = {}

        plan_tasks = data.get(_PLAN_TASKS_KEY)
        if not isinstance(plan_tasks, dict):
            plan_tasks = {}
        proj_plan_tasks = plan_tasks.get(proj_key)
        if not isinstance(proj_plan_tasks, dict):
            proj_plan_tasks = {}

        cleaned = origin_plan_id.strip() if isinstance(origin_plan_id, str) else ""
        cleaned_uid = (
            plan_uid.strip()
            if isinstance(plan_uid, str) and plan_uid.strip()
            else None
        )

        if not cleaned:
            proj_map.pop(norm_tid, None)
            proj_uids.pop(norm_tid, None)
            for bkey in list(proj_plan_tasks.keys()):
                if bkey == _PERSON_DELETED_BUCKET:
                    continue
                bmap = proj_plan_tasks.get(bkey)
                if isinstance(bmap, dict) and norm_tid in bmap:
                    rec = bmap.get(norm_tid)
                    if isinstance(rec, dict) and not rec.get("agent_deleted_completed") and not rec.get("person_deleted"):
                        bmap.pop(norm_tid, None)
                    if not bmap:
                        proj_plan_tasks.pop(bkey, None)
        else:
            proj_map[norm_tid] = cleaned
            if cleaned_uid:
                proj_uids[norm_tid] = cleaned_uid
                # Migrate any plain un-fingerprinted link for the same plan ID so it is not counted twice.
                plain_bucket = proj_plan_tasks.get(cleaned)
                if isinstance(plain_bucket, dict) and norm_tid in plain_bucket:
                    old_rec = plain_bucket.get(norm_tid)
                    if isinstance(old_rec, dict) and not old_rec.get("agent_deleted_completed") and not old_rec.get("person_deleted"):
                        plain_bucket.pop(norm_tid, None)
                        if not plain_bucket:
                            proj_plan_tasks.pop(cleaned, None)
            else:
                proj_uids.pop(norm_tid, None)

            # Clear any prior project-wide person_deleted marker for a newly created/relinked task ID.
            pdel_bucket = proj_plan_tasks.get(_PERSON_DELETED_BUCKET)
            if isinstance(pdel_bucket, dict):
                pdel_bucket.pop(norm_tid, None)
                if not pdel_bucket:
                    proj_plan_tasks.pop(_PERSON_DELETED_BUCKET, None)

            scope_key = build_plan_scope_key(cleaned, cleaned_uid)
            bucket = proj_plan_tasks.get(scope_key)
            if not isinstance(bucket, dict):
                bucket = {}
            bucket[norm_tid] = {
                "origin_plan_id": cleaned,
                "plan_uid": cleaned_uid,
                "agent_deleted_completed": False,
                "person_deleted": False,
            }
            proj_plan_tasks[scope_key] = bucket

        if proj_map:
            origin_plans[proj_key] = proj_map
        else:
            origin_plans.pop(proj_key, None)
        if origin_plans:
            data[_ORIGIN_PLANS_KEY] = origin_plans
        else:
            data.pop(_ORIGIN_PLANS_KEY, None)

        if proj_uids:
            origin_uids[proj_key] = proj_uids
        else:
            origin_uids.pop(proj_key, None)
        if origin_uids:
            data[_ORIGIN_PLAN_UIDS_KEY] = origin_uids
        else:
            data.pop(_ORIGIN_PLAN_UIDS_KEY, None)

        if proj_plan_tasks:
            plan_tasks[proj_key] = proj_plan_tasks
        else:
            plan_tasks.pop(proj_key, None)
        if plan_tasks:
            data[_PLAN_TASKS_KEY] = plan_tasks
        else:
            data.pop(_PLAN_TASKS_KEY, None)

        self._save(data)

    def get_task_origin_plan(
        self,
        task_id: str,
        repo_path: Optional[str | Path] = None,
    ) -> Optional[str]:
        """Return the project-scoped origin_plan_id for task_id, or None."""
        return resolve_origin_plan_id(self._load() or {}, task_id, repo_path=repo_path)

    def get_task_origin_plan_uid(
        self,
        task_id: str,
        repo_path: Optional[str | Path] = None,
    ) -> Optional[str]:
        """Return the project-scoped plan_uid fingerprint for task_id, or None."""
        return resolve_origin_plan_uid(self._load() or {}, task_id, repo_path=repo_path)

    def get_all(self) -> dict[str, dict]:
        """Return the full store keyed by task_id."""
        return self._load() or {}

    def _find_existing_plan_bindings(
        self,
        data: dict,
        proj_key: str,
        norm_tid: str,
        origin_plan_id: Optional[str] = None,
        plan_uid: Optional[str] = None,
    ) -> list[tuple[str, Optional[str]]]:
        """Locate all (origin_plan_id, plan_uid) bindings currently recorded for (proj_key, norm_tid)."""
        found: list[tuple[str, Optional[str]]] = []
        seen: set[tuple[str, Optional[str]]] = set()

        clean_explicit_id = (
            origin_plan_id.strip()
            if isinstance(origin_plan_id, str) and origin_plan_id.strip()
            else None
        )
        clean_explicit_uid = (
            plan_uid.strip()
            if isinstance(plan_uid, str) and plan_uid.strip()
            else None
        )
        if clean_explicit_id:
            pair = (clean_explicit_id, clean_explicit_uid)
            seen.add(pair)
            found.append(pair)

        origin_plans = data.get(_ORIGIN_PLANS_KEY)
        origin_uids = data.get(_ORIGIN_PLAN_UIDS_KEY)
        if isinstance(origin_plans, dict):
            proj_map = origin_plans.get(proj_key)
            if isinstance(proj_map, dict):
                saved_id = proj_map.get(norm_tid)
                if isinstance(saved_id, str) and saved_id.strip():
                    saved_uid: Optional[str] = None
                    if isinstance(origin_uids, dict):
                        proj_uids = origin_uids.get(proj_key)
                        if isinstance(proj_uids, dict):
                            raw_uid = proj_uids.get(norm_tid)
                            if isinstance(raw_uid, str) and raw_uid.strip():
                                saved_uid = raw_uid.strip()
                    pair = (saved_id.strip(), clean_explicit_uid or saved_uid)
                    if pair not in seen:
                        seen.add(pair)
                        found.append(pair)

        plan_tasks = data.get(_PLAN_TASKS_KEY)
        if isinstance(plan_tasks, dict):
            proj_plan_tasks = plan_tasks.get(proj_key)
            if isinstance(proj_plan_tasks, dict):
                for bkey, bmap in proj_plan_tasks.items():
                    if bkey == _PERSON_DELETED_BUCKET or not isinstance(bmap, dict):
                        continue
                    rec = bmap.get(norm_tid)
                    if not isinstance(rec, dict):
                        continue
                    rec_id = rec.get("origin_plan_id")
                    if not isinstance(rec_id, str) or not rec_id.strip():
                        continue
                    raw_uid = rec.get("plan_uid")
                    rec_uid = (
                        raw_uid.strip()
                        if isinstance(raw_uid, str) and raw_uid.strip()
                        else None
                    )
                    pair = (rec_id.strip(), rec_uid)
                    if pair not in seen:
                        seen.add(pair)
                        found.append(pair)

        return found

    @_one_at_a_time
    def record_agent_deleted_task(
        self,
        task_id: str,
        repo_path: Optional[str | Path] = None,
        *,
        origin_plan_id: Optional[str] = None,
        plan_uid: Optional[str] = None,
    ) -> bool:
        """Preserve a finished tombstone when an agent deletes a plan-linked task."""
        norm_tid = normalize_task_id(task_id)
        if not norm_tid:
            return False
        proj_key = normalize_project_key(repo_path)
        data = self._load()
        if data is None:
            return False

        bindings = self._find_existing_plan_bindings(
            data, proj_key, norm_tid, origin_plan_id=origin_plan_id, plan_uid=plan_uid
        )
        if not bindings:
            return False

        plan_tasks = data.get(_PLAN_TASKS_KEY)
        if not isinstance(plan_tasks, dict):
            plan_tasks = {}
        proj_plan_tasks = plan_tasks.get(proj_key)
        if not isinstance(proj_plan_tasks, dict):
            proj_plan_tasks = {}

        pdel_bucket = proj_plan_tasks.get(_PERSON_DELETED_BUCKET)
        if isinstance(pdel_bucket, dict) and norm_tid in pdel_bucket:
            return False

        recorded = False
        for pid, puid in bindings:
            scope_key = build_plan_scope_key(pid, puid)
            if not scope_key:
                continue
            bucket = proj_plan_tasks.get(scope_key)
            if not isinstance(bucket, dict):
                bucket = {}
            existing = bucket.get(norm_tid)
            if isinstance(existing, dict) and existing.get("person_deleted"):
                continue
            bucket[norm_tid] = {
                "origin_plan_id": pid,
                "plan_uid": puid,
                "agent_deleted_completed": True,
                "person_deleted": False,
            }
            proj_plan_tasks[scope_key] = bucket
            recorded = True

        if recorded:
            plan_tasks[proj_key] = proj_plan_tasks
            data[_PLAN_TASKS_KEY] = plan_tasks
            self._save(data)
        return recorded

    @_one_at_a_time
    def record_person_deleted_task(
        self,
        task_id: str,
        repo_path: Optional[str | Path] = None,
        *,
        origin_plan_id: Optional[str] = None,
        plan_uid: Optional[str] = None,
    ) -> bool:
        """Mark a task as explicitly deleted by a person so it leaves the plan's count."""
        norm_tid = normalize_task_id(task_id)
        if not norm_tid:
            return False
        proj_key = normalize_project_key(repo_path)
        data = self._load()
        if data is None:
            return False

        bindings = self._find_existing_plan_bindings(
            data, proj_key, norm_tid, origin_plan_id=origin_plan_id, plan_uid=plan_uid
        )

        plan_tasks = data.get(_PLAN_TASKS_KEY)
        if not isinstance(plan_tasks, dict):
            plan_tasks = {}
        proj_plan_tasks = plan_tasks.get(proj_key)
        if not isinstance(proj_plan_tasks, dict):
            proj_plan_tasks = {}

        for pid, puid in bindings:
            scope_key = build_plan_scope_key(pid, puid)
            if not scope_key:
                continue
            bucket = proj_plan_tasks.get(scope_key)
            if not isinstance(bucket, dict):
                bucket = {}
            bucket[norm_tid] = {
                "origin_plan_id": pid,
                "plan_uid": puid,
                "agent_deleted_completed": False,
                "person_deleted": True,
            }
            proj_plan_tasks[scope_key] = bucket

        # Also record project-scoped person_deleted so frontmatter-only task IDs leave the count too.
        pdel_bucket = proj_plan_tasks.get(_PERSON_DELETED_BUCKET)
        if not isinstance(pdel_bucket, dict):
            pdel_bucket = {}
        pdel_bucket[norm_tid] = {"person_deleted": True}
        proj_plan_tasks[_PERSON_DELETED_BUCKET] = pdel_bucket

        plan_tasks[proj_key] = proj_plan_tasks
        data[_PLAN_TASKS_KEY] = plan_tasks
        self._save(data)
        return True

    @_one_at_a_time
    def remove_task(
        self,
        task_id: str,
        repo_path: Optional[str | Path] = None,
    ) -> None:
        data = self._load()
        if data is None:
            return
        data.pop(task_id, None)
        norm_tid = normalize_task_id(task_id)
        proj_key = normalize_project_key(repo_path)

        origin_plans = data.get(_ORIGIN_PLANS_KEY)
        if norm_tid and isinstance(origin_plans, dict):
            proj_map = origin_plans.get(proj_key)
            if isinstance(proj_map, dict):
                proj_map.pop(norm_tid, None)
                if not proj_map:
                    origin_plans.pop(proj_key, None)
            if not origin_plans:
                data.pop(_ORIGIN_PLANS_KEY, None)

        origin_uids = data.get(_ORIGIN_PLAN_UIDS_KEY)
        if norm_tid and isinstance(origin_uids, dict):
            proj_uids = origin_uids.get(proj_key)
            if isinstance(proj_uids, dict):
                proj_uids.pop(norm_tid, None)
                if not proj_uids:
                    origin_uids.pop(proj_key, None)
            if not origin_uids:
                data.pop(_ORIGIN_PLAN_UIDS_KEY, None)

        plan_tasks = data.get(_PLAN_TASKS_KEY)
        if norm_tid and isinstance(plan_tasks, dict):
            proj_plan_tasks = plan_tasks.get(proj_key)
            if isinstance(proj_plan_tasks, dict):
                for bkey in list(proj_plan_tasks.keys()):
                    if bkey == _PERSON_DELETED_BUCKET:
                        continue
                    bmap = proj_plan_tasks.get(bkey)
                    if not isinstance(bmap, dict) or norm_tid not in bmap:
                        continue
                    rec = bmap.get(norm_tid)
                    # Preserve explicit agent_deleted_completed or person_deleted tombstones;
                    # remove plain links when remove_task is called directly (e.g. spec deleted).
                    if isinstance(rec, dict) and (
                        rec.get("agent_deleted_completed") or rec.get("person_deleted")
                    ):
                        continue
                    bmap.pop(norm_tid, None)
                    if not bmap:
                        proj_plan_tasks.pop(bkey, None)
                if not proj_plan_tasks:
                    plan_tasks.pop(proj_key, None)
            if not plan_tasks:
                data.pop(_PLAN_TASKS_KEY, None)

        self._save(data)

    @_one_at_a_time
    def clear_plan_tasks(
        self,
        origin_plan_id: str,
        repo_path: Optional[str | Path] = None,
        *,
        plan_uid: Optional[str] = None,
    ) -> None:
        """Clear saved task links and tombstones for a deleted plan in repo_path."""
        clean_id = str(origin_plan_id or "").strip()
        if not clean_id:
            return
        clean_uid = (
            plan_uid.strip()
            if isinstance(plan_uid, str) and plan_uid.strip()
            else None
        )
        proj_key = normalize_project_key(repo_path)
        data = self._load()
        if data is None:
            return

        origin_plans = data.get(_ORIGIN_PLANS_KEY)
        origin_uids = data.get(_ORIGIN_PLAN_UIDS_KEY)
        if isinstance(origin_plans, dict):
            proj_map = origin_plans.get(proj_key)
            proj_uids = (
                origin_uids.get(proj_key) if isinstance(origin_uids, dict) else None
            )
            if isinstance(proj_map, dict):
                for tid in list(proj_map.keys()):
                    if proj_map.get(tid) != clean_id:
                        continue
                    saved_uid = (
                        proj_uids.get(tid) if isinstance(proj_uids, dict) else None
                    )
                    if clean_uid is not None and saved_uid is not None and saved_uid != clean_uid:
                        continue
                    proj_map.pop(tid, None)
                    if isinstance(proj_uids, dict):
                        proj_uids.pop(tid, None)
                if not proj_map:
                    origin_plans.pop(proj_key, None)
            if isinstance(origin_uids, dict) and isinstance(proj_uids, dict) and not proj_uids:
                origin_uids.pop(proj_key, None)
            if not origin_plans:
                data.pop(_ORIGIN_PLANS_KEY, None)
            if isinstance(origin_uids, dict) and not origin_uids:
                data.pop(_ORIGIN_PLAN_UIDS_KEY, None)

        plan_tasks = data.get(_PLAN_TASKS_KEY)
        if isinstance(plan_tasks, dict):
            proj_plan_tasks = plan_tasks.get(proj_key)
            if isinstance(proj_plan_tasks, dict):
                for bkey in list(proj_plan_tasks.keys()):
                    if bkey == _PERSON_DELETED_BUCKET:
                        continue
                    bmap = proj_plan_tasks.get(bkey)
                    if not isinstance(bmap, dict):
                        continue
                    for tid, rec in list(bmap.items()):
                        if not isinstance(rec, dict) or rec.get("origin_plan_id") != clean_id:
                            continue
                        rec_uid = rec.get("plan_uid")
                        if clean_uid is not None and rec_uid is not None and rec_uid != clean_uid:
                            continue
                        bmap.pop(tid, None)
                    if not bmap:
                        proj_plan_tasks.pop(bkey, None)
                if not proj_plan_tasks:
                    plan_tasks.pop(proj_key, None)
            if not plan_tasks:
                data.pop(_PLAN_TASKS_KEY, None)

        self._save(data)

    def get_plan_task_records(
        self,
        origin_plan_ids: str | Iterable[str],
        repo_path: Optional[str | Path] = None,
        *,
        plan_uid: Optional[str] = None,
        explicit_task_ids: Optional[Iterable[str]] = None,
    ) -> dict[str, set[str]]:
        """Return project- and plan-scoped sets of linked, agent-deleted, and person-deleted task IDs."""
        if isinstance(origin_plan_ids, str):
            raw_ids = [origin_plan_ids]
        else:
            raw_ids = list(origin_plan_ids or [])
        plan_keys = {str(k).strip() for k in raw_ids if str(k or "").strip()}
        clean_uid = (
            plan_uid.strip()
            if isinstance(plan_uid, str) and plan_uid.strip()
            else None
        )
        explicit_norm = {
            normalize_task_id(t)
            for t in (explicit_task_ids or [])
            if normalize_task_id(t)
        }

        linked_ids: set[str] = set()
        agent_deleted_ids: set[str] = set()
        person_deleted_ids: set[str] = set()

        data = self._load() or {}
        proj_key = normalize_project_key(repo_path)

        plan_tasks = data.get(_PLAN_TASKS_KEY)
        recorded_in_plan_tasks: set[str] = set()
        if isinstance(plan_tasks, dict):
            proj_plan_tasks = plan_tasks.get(proj_key)
            if isinstance(proj_plan_tasks, dict):
                pdel_bucket = proj_plan_tasks.get(_PERSON_DELETED_BUCKET)
                if isinstance(pdel_bucket, dict):
                    for tid, rec in pdel_bucket.items():
                        norm_tid = normalize_task_id(tid)
                        if norm_tid and isinstance(rec, dict) and rec.get("person_deleted"):
                            person_deleted_ids.add(norm_tid)

                for bkey, bmap in proj_plan_tasks.items():
                    if bkey == _PERSON_DELETED_BUCKET or not isinstance(bmap, dict):
                        continue
                    for tid, rec in bmap.items():
                        norm_tid = normalize_task_id(tid)
                        if not norm_tid or not isinstance(rec, dict):
                            continue
                        rec_plan_id = str(rec.get("origin_plan_id") or "").strip()
                        if rec_plan_id not in plan_keys:
                            continue
                        recorded_in_plan_tasks.add(norm_tid)
                        raw_rec_uid = rec.get("plan_uid")
                        rec_uid = (
                            raw_rec_uid.strip()
                            if isinstance(raw_rec_uid, str) and raw_rec_uid.strip()
                            else None
                        )
                        if clean_uid is not None:
                            if rec_uid is not None and rec_uid != clean_uid:
                                continue
                            if rec_uid is None and norm_tid not in explicit_norm:
                                continue

                        if rec.get("person_deleted"):
                            person_deleted_ids.add(norm_tid)
                        elif rec.get("agent_deleted_completed"):
                            agent_deleted_ids.add(norm_tid)
                        else:
                            linked_ids.add(norm_tid)

        origin_plans = data.get(_ORIGIN_PLANS_KEY)
        origin_uids = data.get(_ORIGIN_PLAN_UIDS_KEY)
        if isinstance(origin_plans, dict) and plan_keys:
            proj_map = origin_plans.get(proj_key)
            proj_uids = (
                origin_uids.get(proj_key) if isinstance(origin_uids, dict) else None
            )
            if isinstance(proj_map, dict):
                for tid, val in proj_map.items():
                    norm_tid = normalize_task_id(tid)
                    if not norm_tid or norm_tid in recorded_in_plan_tasks:
                        continue
                    if not isinstance(val, str) or val.strip() not in plan_keys:
                        continue
                    raw_saved_uid = (
                        proj_uids.get(norm_tid)
                        if isinstance(proj_uids, dict)
                        else None
                    )
                    saved_uid = (
                        raw_saved_uid.strip()
                        if isinstance(raw_saved_uid, str) and raw_saved_uid.strip()
                        else None
                    )
                    if clean_uid is not None:
                        if saved_uid is not None and saved_uid != clean_uid:
                            continue
                        if saved_uid is None and norm_tid not in explicit_norm:
                            continue
                    linked_ids.add(norm_tid)

        linked_ids -= person_deleted_ids
        agent_deleted_ids -= person_deleted_ids
        return {
            "linked_ids": linked_ids,
            "agent_deleted_ids": agent_deleted_ids,
            "person_deleted_ids": person_deleted_ids,
        }

    def get_plan_linked_task_ids(
        self,
        origin_plan_id: str | Iterable[str],
        repo_path: Optional[str | Path] = None,
        *,
        plan_uid: Optional[str] = None,
        explicit_task_ids: Optional[Iterable[str]] = None,
    ) -> list[str]:
        """Return ordered normalized task IDs linked to a plan (including saved links, excluding person-deleted)."""
        records = self.get_plan_task_records(
            origin_plan_id,
            repo_path=repo_path,
            plan_uid=plan_uid,
            explicit_task_ids=explicit_task_ids,
        )
        person_deleted = records["person_deleted_ids"]
        ordered: list[str] = []
        seen: set[str] = set()
        for tid in explicit_task_ids or []:
            norm = normalize_task_id(tid)
            if norm and norm not in person_deleted and norm not in seen:
                seen.add(norm)
                ordered.append(norm)
        for tid in sorted(records["linked_ids"] | records["agent_deleted_ids"]):
            if tid not in person_deleted and tid not in seen:
                seen.add(tid)
                ordered.append(tid)
        return ordered


task_source_store = TaskSourceStore()
