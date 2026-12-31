"""Per-spec delivery receipt store and delivery state computation.

Each spec stores its receipts in a dedicated locked atomic JSON file under
``youros_home() / "spec_receipts" / "<SPEC_ID>.json"``.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import damage_notice, load_json
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

SPEC_ID_PATTERN = re.compile(r"^S\d{1,5}$")

VALID_EVIDENCE_SOURCES: tuple[str, ...] = ("agent_reported", "git_detected")
VALID_DELIVERY_EVENTS: tuple[str, ...] = (
    "progress",
    "implementation_reported",
    "review",
    "merged",
    "complete",
    "orphan",
)

_RECEIPTS_LOCK = threading.RLock()


def _validate_spec_id(spec_id: str) -> str:
    if not isinstance(spec_id, str):
        raise ValueError("spec_id must be a string matching ^S\\d{1,5}$")
    normalized = spec_id.strip().upper()
    if not SPEC_ID_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid spec_id {spec_id!r}; expected ^S\\d{{1,5}}$")
    return normalized


def _resolve_receipts_dir(receipts_dir: Optional[Path] = None) -> Path:
    if receipts_dir is not None:
        return Path(receipts_dir)
    return youros_home() / "spec_receipts"


def _spec_file_path(spec_id: str, receipts_dir: Optional[Path] = None) -> Path:
    normalized = _validate_spec_id(spec_id)
    return _resolve_receipts_dir(receipts_dir) / f"{normalized}.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_commit_sha(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("commit_sha must be a string")
    return value.strip().lower()


def _normalize_optional_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        return str(value)
    cleaned = value.strip()
    return cleaned if cleaned else None


def _normalize_receipt(spec_id: str, receipt: dict) -> dict:
    if not isinstance(receipt, dict):
        raise ValueError("receipt must be a dict")

    raw_spec = receipt.get("spec_id")
    if raw_spec is not None and str(raw_spec).strip():
        normalized_inner = _validate_spec_id(str(raw_spec))
        if normalized_inner != spec_id:
            raise ValueError(
                f"receipt spec_id {normalized_inner!r} does not match target {spec_id!r}"
            )

    raw_evidence = receipt.get("evidence_source")
    evidence_source = "agent_reported" if raw_evidence is None else str(raw_evidence).strip()
    if evidence_source not in VALID_EVIDENCE_SOURCES:
        raise ValueError(f"evidence_source must be one of {VALID_EVIDENCE_SOURCES}")

    raw_event = receipt.get("delivery_event")
    delivery_event = "progress" if raw_event is None else str(raw_event).strip()
    if delivery_event not in VALID_DELIVERY_EVENTS:
        raise ValueError(f"delivery_event must be one of {VALID_DELIVERY_EVENTS}")

    raw_criteria = receipt.get("criteria_reported")
    if raw_criteria is None:
        criteria_reported: list[dict] = []
    elif isinstance(raw_criteria, list) and all(isinstance(item, dict) for item in raw_criteria):
        criteria_reported = copy.deepcopy(raw_criteria)
    else:
        raise ValueError("criteria_reported must be a list of dicts")

    raw_receipt_id = receipt.get("receipt_id")
    if raw_receipt_id is None or not str(raw_receipt_id).strip():
        receipt_id = f"rcpt_{secrets.token_hex(8)}"
    else:
        receipt_id = str(raw_receipt_id).strip()

    raw_reported_at = receipt.get("reported_at")
    if raw_reported_at is None or not str(raw_reported_at).strip():
        reported_at = _utc_now_iso()
    else:
        reported_at = str(raw_reported_at).strip()

    raw_summary = receipt.get("summary")
    summary = "" if raw_summary is None else str(raw_summary)

    return {
        "receipt_id": receipt_id,
        "spec_id": spec_id,
        "project_id": _normalize_optional_str(receipt.get("project_id")),
        "repo_path": _normalize_optional_str(receipt.get("repo_path")),
        "branch": _normalize_optional_str(receipt.get("branch")),
        "commit_sha": _normalize_commit_sha(receipt.get("commit_sha")),
        "source": _normalize_optional_str(receipt.get("source")),
        "session_id": _normalize_optional_str(receipt.get("session_id")),
        "role": _normalize_optional_str(receipt.get("role")),
        "reported_at": reported_at,
        "summary": summary,
        "test_results": copy.deepcopy(receipt.get("test_results")),
        "evidence_source": evidence_source,
        "spec_revision": _normalize_optional_str(receipt.get("spec_revision")),
        "criteria_reported": criteria_reported,
        "delivery_event": delivery_event,
    }


def _dedup_tuple(receipt: dict) -> Optional[tuple[str, str, str, str, str]]:
    commit_sha = _normalize_commit_sha(receipt.get("commit_sha"))
    if not commit_sha:
        return None
    return (
        str(receipt.get("evidence_source") or ""),
        commit_sha,
        str(receipt.get("session_id") or ""),
        str(receipt.get("role") or ""),
        str(receipt.get("delivery_event") or ""),
    )


@contextlib.contextmanager
def _locked_spec_file(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    with _RECEIPTS_LOCK, exclusive_file_lock(lock_path):
        yield


def _check_receipts(data: Any) -> None:
    if isinstance(data, dict) and not isinstance(data.get("receipts", []), list):
        raise ValueError("receipts are not a list")


def _read_receipts_unlocked(path: Path) -> list[dict]:
    """Every receipt in the file. A damaged file is moved aside whole first.

    Raises OSError when the file is there but cannot be read, so a save never
    replaces it.
    """
    # Older files are a bare list and newer ones a dict. Both are fine.
    default: Any = {}
    with contextlib.suppress(FileNotFoundError, UnicodeDecodeError):
        if path.read_text(encoding="utf-8").lstrip().startswith("["):
            default = []
    raw = load_json(path, default, keep_going=True, check=_check_receipts)
    if isinstance(raw, dict):
        items = raw.get("receipts", [])
        return [entry for entry in items if isinstance(entry, dict)] if isinstance(items, list) else []
    return [entry for entry in raw if isinstance(entry, dict)]


def _write_receipts_unlocked(path: Path, spec_id: str, receipts: list[dict]) -> None:
    payload = {"version": 1, "spec_id": spec_id, "receipts": receipts}
    atomic_write_json(path, payload)


def record_receipt(
    spec_id: str,
    receipt: dict,
    *,
    receipts_dir: Optional[Path] = None,
) -> tuple[dict, bool]:
    """Record a delivery receipt for spec_id with idempotency and deduplication.

    Returns ``(existing_receipt, False)`` when ``receipt_id`` already exists or
    when a non-empty ``commit_sha`` matches an existing
    ``(evidence_source, commit_sha, session_id, role, delivery_event)`` tuple.
    Returns ``(stored_receipt, True)`` when newly added.
    """
    normalized_spec_id = _validate_spec_id(spec_id)
    normalized = _normalize_receipt(normalized_spec_id, receipt)
    path = _spec_file_path(normalized_spec_id, receipts_dir)
    incoming_key = _dedup_tuple(normalized)

    with _locked_spec_file(path):
        existing_list = _read_receipts_unlocked(path)
        for existing in existing_list:
            if existing.get("receipt_id") == normalized["receipt_id"]:
                return copy.deepcopy(existing), False
            if incoming_key is not None and _dedup_tuple(existing) == incoming_key:
                return copy.deepcopy(existing), False

        existing_list.append(normalized)
        _write_receipts_unlocked(path, normalized_spec_id, existing_list)

    return copy.deepcopy(normalized), True


def list_receipts(
    spec_id: str,
    *,
    receipts_dir: Optional[Path] = None,
) -> list[dict]:
    """Return all recorded receipts for spec_id."""
    normalized_spec_id = _validate_spec_id(spec_id)
    path = _spec_file_path(normalized_spec_id, receipts_dir)
    if not path.exists():
        return []
    with _locked_spec_file(path):
        try:
            return copy.deepcopy(_read_receipts_unlocked(path))
        except OSError:
            logger.exception("Could not read plan progress in %s", path)
            return []


def receipts_damaged(spec_id: str, *, receipts_dir: Optional[Path] = None) -> bool:
    """True when some progress for this plan could not be read.

    Damage is noticed while loading, so call this after ``list_receipts``.
    """
    path = _spec_file_path(spec_id, receipts_dir)
    if damage_notice(path) is not None:
        return True
    try:
        with path.open("rb"):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def compute_delivery_state(
    spec_status: str,
    receipts: list[dict],
    active_claims: list[dict] | None = None,
) -> str:
    """Compute the highest-stage delivery state for a spec.

    Returns one of: ``"complete"``, ``"merged"``, ``"ready_for_review"``,
    ``"in_progress"``, or ``"unstarted"``.
    """
    normalized_status = (spec_status or "").strip().lower()
    if normalized_status == "complete":
        return "complete"

    events: set[str] = set()
    for item in receipts or []:
        if not isinstance(item, dict):
            continue
        ev = str(item.get("delivery_event") or "").strip().lower()
        if ev:
            events.add(ev)

    if "merged" in events:
        return "merged"

    # Work reported done but not merged waits for a person or a merge.
    if (
        "complete" in events
        or "implementation_reported" in events
        or normalized_status == "ready_for_review"
    ):
        return "ready_for_review"

    if "review" in events or "progress" in events or bool(active_claims):
        return "in_progress"

    return "unstarted"
