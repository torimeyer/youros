"""Pillar tags for tasks and projects (spec S009 Track 0.2).

Tasks live in the ostk kernel and projects are derived from the
filesystem, so the pillar tag is stored in a sidecar file, mirroring
task_source_store. Stored in ~/.youros/pillars.json:

  {"tasks": {"→123": "Growth"}, "projects": {"card-compass": "Trust"}}

Items without entries read as None, which keeps every existing surface
behaving exactly as before when no pillars are configured.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from services.atomic_io import atomic_write_json
from services.youros_paths import youros_home

PILLARS_PATH = youros_home() / "pillars.json"

_KINDS = ("tasks", "projects")


class PillarStore:
    def __init__(self, path: Optional[Path] = None):
        self._custom_path = path
        self._ensure_exists()

    @property
    def _path(self) -> Path:
        return self._custom_path if self._custom_path is not None else PILLARS_PATH

    def _ensure_exists(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            atomic_write_json(self._path, {})

    def _load(self) -> dict:
        try:
            data = json.loads(self._path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(data, dict):
            return {}
        return data

    def _save(self, data: dict) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path, data)

    def get_defined_pillars(self) -> list[str]:
        """Return personal strategic themes stored in pillars.json.

        On first read when ``defined_pillars`` is absent, performs a one-shot
        non-destructive seed from enterprise.json ONLY if enterprise.json has
        no ``org`` object so personal themes migrate while org-owned lists
        never leak into personal or solo Work mode.
        """
        data = self._load()
        if "defined_pillars" in data and isinstance(data["defined_pillars"], list):
            return [str(v).strip() for v in data["defined_pillars"] if str(v).strip()]

        seeded: list[str] = []
        from services import enterprise_store

        ent_path = enterprise_store.ENTERPRISE_PATH
        if ent_path.exists():
            try:
                ent_data = json.loads(ent_path.read_text())
            except (json.JSONDecodeError, OSError):
                ent_data = {}
            if isinstance(ent_data, dict) and not ent_data.get("org"):
                raw_lists = ent_data.get("org_lists")
                if not isinstance(raw_lists, dict):
                    raw_lists = ent_data.get("lists")
                if isinstance(raw_lists, dict):
                    raw_pillars = raw_lists.get("pillars", [])
                    if isinstance(raw_pillars, list):
                        seeded = [str(v).strip() for v in raw_pillars if str(v).strip()]

        data["defined_pillars"] = seeded
        self._save(data)
        return list(seeded)

    def set_defined_pillars(self, values: list[str]) -> list[str]:
        """Replace personal defined strategic themes wholesale."""
        cleaned = [str(v).strip() for v in values if str(v).strip()]
        data = self._load()
        data["defined_pillars"] = cleaned
        self._save(data)
        return list(cleaned)

    def get(self, kind: str, item_id: str) -> Optional[str]:
        """Return the pillar for one item, or None when untagged."""
        bucket = self._load().get(kind, {})
        if not isinstance(bucket, dict):
            return None
        return bucket.get(item_id)

    def get_all(self, kind: str) -> dict[str, str]:
        """Return every tagged item of one kind, keyed by item id."""
        bucket = self._load().get(kind, {})
        return bucket if isinstance(bucket, dict) else {}

    def set(self, kind: str, item_id: str, pillar: Optional[str]) -> None:
        """Set or clear an item's pillar. None or blank clears the entry."""
        if kind not in _KINDS or not item_id:
            return
        data = self._load()
        bucket = data.setdefault(kind, {})
        value = (pillar or "").strip()
        if value:
            bucket[item_id] = value
        else:
            bucket.pop(item_id, None)
        self._save(data)

    def remove(self, kind: str, item_id: str) -> None:
        """Drop an item's entry entirely (used on delete cleanup)."""
        data = self._load()
        bucket = data.get(kind)
        if isinstance(bucket, dict) and item_id in bucket:
            bucket.pop(item_id, None)
            self._save(data)


pillar_store = PillarStore()
