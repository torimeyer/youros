"""Keep a damaged data file safe, and never mistake it for a fresh install.

``atomic_io.locked_json_load`` moves a damaged file aside and hands back an
empty default. That looks the same as a file that never existed, so work could
start again. This module leaves a small marker beside the file, and the marker
stays until a person repairs the file or chooses to start fresh.

Callers hold their own lock around a load and the save that follows it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

from services.atomic_io import atomic_write_json, quarantine_corrupt_file
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)


class DamagedFileError(RuntimeError):
    """The file is damaged, and nothing should start or save from it yet."""

    def __init__(self, notice: dict):
        self.notice = notice
        super().__init__(
            f"{notice['file']} was damaged, so nothing new will start from it. "
            f"The original is safe at {notice['kept_at']}. "
            "Repair it, or choose Start fresh in Plans."
        )


def _marker(path: Path) -> Path:
    return path.with_name(f".{path.name}.damaged")


def damage_notice(path: Union[str, Path]) -> Optional[dict]:
    """What happened to this file, or None when it is fine."""
    marker = _marker(Path(path))
    try:
        return json.loads(marker.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"file": Path(path).name, "path": str(path), "kept_at": str(Path(path).parent), "found_at": None}


def load_json(path: Union[str, Path], default: Any, *, keep_going: bool = False) -> Any:
    """Load JSON of the same type as ``default``.

    A missing file gives ``default``. A damaged one is moved aside, whole, and
    raises DamagedFileError now and on every later load until it is repaired.

    ``keep_going`` is for records that never start work. It gives ``default``
    after a damaged file so the app stays usable, and keeps the notice so the
    screen can say that something is missing.
    """
    p = Path(path)
    notice = damage_notice(p)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, type(default)):
            raise ValueError(f"expected {type(default).__name__}")
    except FileNotFoundError:
        if notice and not keep_going:
            raise DamagedFileError(notice) from None
        return default
    except ValueError as exc:
        kept = quarantine_corrupt_file(p)
        notice = {
            "file": p.name,
            "path": str(p),
            "kept_at": str(kept),
            "found_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_write_json(_marker(p), notice)
        logger.error("Damaged file %s kept at %s: %s", p, kept, exc)
        if keep_going:
            return default
        raise DamagedFileError(notice) from exc
    if notice and not keep_going:
        _marker(p).unlink(missing_ok=True)  # Someone put a good copy back.
    return data


def list_damaged() -> list[dict]:
    """Every damaged file a person still has to decide about."""
    home = youros_home()
    markers = [*home.glob(".*.damaged"), *home.glob("spec_receipts/.*.damaged")]
    found = [damage_notice(m.with_name(m.name[1 : -len(".damaged")])) for m in sorted(markers)]
    return [n for n in found if n]


def start_fresh(file: str) -> bool:
    """Accept starting over without this file. The damaged copy is kept."""
    for notice in list_damaged():
        if notice["file"] == file:
            _marker(Path(notice["path"])).unlink(missing_ok=True)
            logger.warning("A person chose to start fresh without %s (kept at %s)", file, notice["kept_at"])
            return True
    return False
