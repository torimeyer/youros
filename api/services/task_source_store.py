"""Persistent side-store for task source, source_ref, and origin_plan_id fields.

Stored in ~/.youros/task_source.json. Format:
  {
    "<task_id>": {"source": "slack", "source_ref": "slack:C123/..."},
    "__origin_plans__": {
      "<canonical_project_path>": {
        "<normalized_task_id>": "<origin_plan_id>"
      }
    }
  }

Existing tasks without entries read as None for all fields.
Origin plan IDs are scoped per project + normalized task ID so two projects
that share the same numeric task ID keep independent values across restarts,
closes, and reopens.
"""

from __future__ import annotations

import logging
import os
import threading
from functools import wraps
from pathlib import Path
from typing import Optional

from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import load_json
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

TASK_SOURCE_PATH = youros_home() / "task_source.json"

_MAX_SOURCE_REF_LEN = 500
_ORIGIN_PLANS_KEY = "__origin_plans__"


def normalize_task_id(task_id: str) -> str:
    """Normalize a task ID by stripping whitespace and any leading arrow."""
    return str(task_id or "").strip().lstrip("→")


def normalize_project_key(repo_path: Optional[str | Path] = None) -> str:
    """Resolve a stable, canonical project key for origin_plan_id scoping.

    Falls back to the active ostk working directory when repo_path is omitted.
    Pure Python (no git subprocesses) so task list reads stay fast.
    """
    raw: Optional[str] = None
    if repo_path is not None and str(repo_path).strip():
        raw = str(repo_path).strip()
    else:
        try:
            from services.ostk import ostk
            if getattr(ostk, "cwd", None):
                raw = str(ostk.cwd).strip()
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
    ) -> None:
        """Persist a nullable project-scoped origin_plan_id for task_id."""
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

        cleaned = origin_plan_id.strip() if isinstance(origin_plan_id, str) else ""
        if not cleaned:
            proj_map.pop(norm_tid, None)
            if proj_map:
                origin_plans[proj_key] = proj_map
            else:
                origin_plans.pop(proj_key, None)
            if origin_plans:
                data[_ORIGIN_PLANS_KEY] = origin_plans
            else:
                data.pop(_ORIGIN_PLANS_KEY, None)
        else:
            proj_map[norm_tid] = cleaned
            origin_plans[proj_key] = proj_map
            data[_ORIGIN_PLANS_KEY] = origin_plans
        self._save(data)

    def get_task_origin_plan(
        self,
        task_id: str,
        repo_path: Optional[str | Path] = None,
    ) -> Optional[str]:
        """Return the project-scoped origin_plan_id for task_id, or None."""
        return resolve_origin_plan_id(self._load() or {}, task_id, repo_path=repo_path)

    def get_all(self) -> dict[str, dict]:
        """Return the full store keyed by task_id."""
        return self._load() or {}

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
        origin_plans = data.get(_ORIGIN_PLANS_KEY)
        if norm_tid and isinstance(origin_plans, dict):
            proj_key = normalize_project_key(repo_path)
            proj_map = origin_plans.get(proj_key)
            if isinstance(proj_map, dict):
                proj_map.pop(norm_tid, None)
                if not proj_map:
                    origin_plans.pop(proj_key, None)
            if not origin_plans:
                data.pop(_ORIGIN_PLANS_KEY, None)
        self._save(data)


task_source_store = TaskSourceStore()
