"""Per-spec delivery receipt store, next-step engine, and private delivery report.

Each spec stores its receipts, human commit links, and reported test notes in a
dedicated locked atomic JSON file under
``youros_home() / "spec_receipts" / "<SPEC_ID>.json"``.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from services.atomic_io import atomic_write_json, exclusive_file_lock
from services.damaged_files import damage_notice, load_json
from services.spec_mutations import _criterion_text_hash, normalize_criterion_text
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

ACCEPTED_SPEC_STATUSES: frozenset[str] = frozenset(
    {
        "complete",
        "completed",
        "done",
        "shipped",
        "implemented",
        "closed",
        "accepted",
    }
)

_CONFIRMED_ENDED_AGENT_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "cancelled", "killed", "rate_limited"}
)
_ABNORMAL_ENDED_AGENT_STATUSES: frozenset[str] = frozenset(
    {"failed", "cancelled", "killed", "rate_limited", "crashed", "interrupted"}
)
_AGENT_HEARTBEAT_WINDOW = timedelta(minutes=10)

REPORT_TOP_LEVEL_KEYS: tuple[str, ...] = (
    "title",
    "spec_id",
    "goal",
    "status_label",
    "generated_at",
    "checks",
    "findings",
    "repairs",
    "open_items",
    "notes",
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:handoff_token|access_token|refresh_token|api_key|secret_key|auth_token|token)"
        r"\s*[:=]\s*[\"']?[A-Za-z0-9._~+/=-]{6,}[\"']?"
    ),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"\byos_spec_[A-Za-z0-9._~+/=-]+"),
    re.compile(r"\byos_[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}"),
)

_WINDOWS_ABS_PATH_RE = re.compile(r"\b[A-Za-z]:[\\/][^\s\"')\],;:]*")
_UNIX_PRIVATE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9._-])/(?:Users|home|root|private|var/folders|Volumes)(?:/[^\s\"')\],;:]*)*"
)
_TILDE_PATH_RE = re.compile(r"(?<![A-Za-z0-9._-])~/[^\s\"')\],;:]+")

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


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_revision(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    if raw.lower().startswith("rev-"):
        raw = raw[4:].strip()
    try:
        return int(raw)
    except ValueError:
        return None


def _normalize_commit_sha(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("commit_sha must be a string")
    return value.strip().lower()


def _coerce_commit_sha(value: Any) -> str:
    if not isinstance(value, str):
        return ""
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
    if isinstance(data, dict):
        for list_key in ("receipts", "human_commit_links", "reported_test_notes"):
            if not isinstance(data.get(list_key, []), list):
                raise ValueError(f"{list_key} is not a list")


def _empty_store() -> dict[str, list[dict]]:
    return {
        "receipts": [],
        "human_commit_links": [],
        "reported_test_notes": [],
    }


def _extract_store_sections(raw: Any) -> dict[str, list[dict]]:
    if isinstance(raw, dict):
        receipts = raw.get("receipts", [])
        links = raw.get("human_commit_links", [])
        notes = raw.get("reported_test_notes", [])
        return {
            "receipts": [item for item in receipts if isinstance(item, dict)]
            if isinstance(receipts, list)
            else [],
            "human_commit_links": [item for item in links if isinstance(item, dict)]
            if isinstance(links, list)
            else [],
            "reported_test_notes": [item for item in notes if isinstance(item, dict)]
            if isinstance(notes, list)
            else [],
        }
    if isinstance(raw, list):
        return {
            "receipts": [item for item in raw if isinstance(item, dict)],
            "human_commit_links": [],
            "reported_test_notes": [],
        }
    return _empty_store()


def _read_store_unlocked(path: Path) -> dict[str, list[dict]]:
    """Read every section of the receipt store. Quarantines damaged files whole."""
    # Older files are a bare list and newer ones a dict. Both are supported.
    default: Any = {}
    with contextlib.suppress(FileNotFoundError, UnicodeDecodeError):
        if path.read_text(encoding="utf-8").lstrip().startswith("["):
            default = []
    raw = load_json(path, default, keep_going=True, check=_check_receipts)
    return _extract_store_sections(raw)


def _read_receipts_unlocked(path: Path) -> list[dict]:
    """Every receipt in the file. A damaged file is moved aside whole first."""
    return _read_store_unlocked(path)["receipts"]


def _read_store_readonly(path: Path) -> dict[str, list[dict]]:
    """Read store contents without creating lock files or mutating timestamps.

    Falls back to locked quarantine only when an existing file contains damaged
    JSON so corrupt-file safety markers keep working as expected.
    """
    with _RECEIPTS_LOCK:
        try:
            raw_text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return _empty_store()
        except OSError:
            logger.exception("Could not read plan progress in %s", path)
            return _empty_store()

        try:
            parsed = json.loads(raw_text)
            if not isinstance(parsed, (dict, list)):
                raise ValueError("expected dict or list")
            _check_receipts(parsed)
        except ValueError:
            with _locked_spec_file(path):
                try:
                    return copy.deepcopy(_read_store_unlocked(path))
                except OSError:
                    logger.exception("Could not read plan progress in %s", path)
                    return _empty_store()

        return copy.deepcopy(_extract_store_sections(parsed))


def _write_store_unlocked(
    path: Path,
    spec_id: str,
    store: dict[str, list[dict]],
) -> None:
    payload: dict[str, Any] = {
        "version": 1,
        "spec_id": spec_id,
        "receipts": store.get("receipts", []),
    }
    if store.get("human_commit_links"):
        payload["human_commit_links"] = store["human_commit_links"]
    if store.get("reported_test_notes"):
        payload["reported_test_notes"] = store["reported_test_notes"]
    atomic_write_json(path, payload)


def _write_receipts_unlocked(path: Path, spec_id: str, receipts: list[dict]) -> None:
    existing = _empty_store()
    if path.exists():
        with contextlib.suppress(Exception):
            existing = _read_store_unlocked(path)
    existing["receipts"] = receipts
    _write_store_unlocked(path, spec_id, existing)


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
        store = _read_store_unlocked(path)
        existing_list = store["receipts"]
        for existing in existing_list:
            if existing.get("receipt_id") == normalized["receipt_id"]:
                return copy.deepcopy(existing), False
            if incoming_key is not None and _dedup_tuple(existing) == incoming_key:
                return copy.deepcopy(existing), False

        existing_list.append(normalized)
        _write_store_unlocked(path, normalized_spec_id, store)

    return copy.deepcopy(normalized), True


def list_receipts(
    spec_id: str,
    *,
    receipts_dir: Optional[Path] = None,
) -> list[dict]:
    """Return all recorded receipts for spec_id without mutating disk state."""
    normalized_spec_id = _validate_spec_id(spec_id)
    path = _spec_file_path(normalized_spec_id, receipts_dir)
    return _read_store_readonly(path)["receipts"]


def record_human_commit_link(
    spec_id: str,
    commit_sha: str,
    *,
    linked: bool,
    actor: str = "person",
    branch: Optional[str] = None,
    message: Optional[str] = None,
    recorded_at: Optional[str] = None,
    receipts_dir: Optional[Path] = None,
) -> dict:
    """Record a person's Link or Unlink decision for an outside commit.

    Linking a commit associates it with the plan for visibility and review
    checks without ever marking any checklist item or receipt verified.
    """
    normalized_spec_id = _validate_spec_id(spec_id)
    norm_sha = _normalize_commit_sha(commit_sha)
    if not norm_sha:
        raise ValueError("commit_sha must be a non-empty string")
    if not isinstance(linked, bool):
        raise ValueError("linked must be a bool")

    entry = {
        "link_id": f"link_{secrets.token_hex(8)}",
        "spec_id": normalized_spec_id,
        "commit_sha": norm_sha,
        "linked": linked,
        "state": "linked" if linked else "unlinked",
        "verification_status": "not_verified",
        "verified": False,
        "actor": _normalize_optional_str(actor) or "person",
        "evidence_source": "person_recorded",
        "branch": _normalize_optional_str(branch),
        "message": "" if message is None else str(message).strip(),
        "recorded_at": _normalize_optional_str(recorded_at) or _utc_now_iso(),
    }

    path = _spec_file_path(normalized_spec_id, receipts_dir)
    with _locked_spec_file(path):
        store = _read_store_unlocked(path)
        store["human_commit_links"].append(entry)
        _write_store_unlocked(path, normalized_spec_id, store)

    return copy.deepcopy(entry)


def list_human_commit_links(
    spec_id: str,
    *,
    receipts_dir: Optional[Path] = None,
) -> list[dict]:
    """Return all recorded human commit link and unlink entries for spec_id."""
    normalized_spec_id = _validate_spec_id(spec_id)
    path = _spec_file_path(normalized_spec_id, receipts_dir)
    return _read_store_readonly(path)["human_commit_links"]


def effective_human_commit_links(links: Optional[list[dict]]) -> dict[str, dict]:
    """Collapse chronological link/unlink history to latest record per commit_sha."""
    latest_by_sha: dict[str, dict] = {}
    for item in links or []:
        if not isinstance(item, dict):
            continue
        sha = _coerce_commit_sha(
            item.get("commit_sha") or item.get("hash") or item.get("sha")
        )
        if not sha:
            continue
        latest_by_sha[sha] = item
    return latest_by_sha


def record_reported_test_note(
    spec_id: str,
    *,
    note: str,
    command: Optional[str] = None,
    actor: str = "person",
    commit_sha: Optional[str] = None,
    reported_at: Optional[str] = None,
    receipts_dir: Optional[Path] = None,
) -> dict:
    """Record a person's 'I ran the tests' note as reported_not_verified."""
    normalized_spec_id = _validate_spec_id(spec_id)
    if not isinstance(note, str) or not note.strip():
        raise ValueError("note must be a non-empty string")

    entry = {
        "note_id": f"tnote_{secrets.token_hex(8)}",
        "spec_id": normalized_spec_id,
        "note": note.strip(),
        "command": _normalize_optional_str(command),
        "actor": _normalize_optional_str(actor) or "person",
        "commit_sha": _normalize_commit_sha(commit_sha),
        "verification_status": "reported_not_verified",
        "verified": False,
        "reported_at": _normalize_optional_str(reported_at) or _utc_now_iso(),
    }

    path = _spec_file_path(normalized_spec_id, receipts_dir)
    with _locked_spec_file(path):
        store = _read_store_unlocked(path)
        store["reported_test_notes"].append(entry)
        _write_store_unlocked(path, normalized_spec_id, store)

    return copy.deepcopy(entry)


def list_reported_test_notes(
    spec_id: str,
    *,
    receipts_dir: Optional[Path] = None,
) -> list[dict]:
    """Return all recorded person-reported test notes for spec_id."""
    normalized_spec_id = _validate_spec_id(spec_id)
    path = _spec_file_path(normalized_spec_id, receipts_dir)
    return _read_store_readonly(path)["reported_test_notes"]


def has_newer_commit_after_review_finding(
    receipts: Optional[list[dict]],
    linked_commits: Optional[list[Any]],
    latest_review_finding_at_or_sha: Any,
) -> bool:
    """Return True when a newer active commit follows a review finding."""
    if latest_review_finding_at_or_sha is None:
        return False

    finding_dt: Optional[datetime] = None
    finding_sha = ""

    if isinstance(latest_review_finding_at_or_sha, dict):
        finding_dt = _parse_iso_dt(
            latest_review_finding_at_or_sha.get("reported_at")
            or latest_review_finding_at_or_sha.get("finding_at")
            or latest_review_finding_at_or_sha.get("at")
            or latest_review_finding_at_or_sha.get("committed_at")
        )
        finding_sha = _coerce_commit_sha(
            latest_review_finding_at_or_sha.get("commit_sha")
            or latest_review_finding_at_or_sha.get("sha")
            or latest_review_finding_at_or_sha.get("hash")
        )
    elif isinstance(latest_review_finding_at_or_sha, str):
        raw_anchor = latest_review_finding_at_or_sha.strip()
        if not raw_anchor:
            return False
        parsed_dt = _parse_iso_dt(raw_anchor)
        if parsed_dt is not None:
            finding_dt = parsed_dt
        else:
            finding_sha = raw_anchor.lower()
    else:
        return False

    receipt_items = [r for r in (receipts or []) if isinstance(r, dict)]
    finding_receipt_idx: Optional[int] = None

    for idx, rec in enumerate(receipt_items):
        if str(rec.get("delivery_event") or "").strip().lower() == "orphan":
            continue
        rec_sha = _coerce_commit_sha(rec.get("commit_sha"))
        rec_dt = _parse_iso_dt(rec.get("reported_at") or rec.get("committed_at"))
        is_review = (
            str(rec.get("delivery_event") or "").strip().lower() == "review"
            or str(rec.get("role") or "").strip().lower() == "review"
        )
        if finding_sha and rec_sha == finding_sha and is_review:
            finding_receipt_idx = idx
            if finding_dt is None and rec_dt is not None:
                finding_dt = rec_dt
        elif finding_dt is not None and rec_dt == finding_dt and is_review:
            finding_receipt_idx = idx
            if not finding_sha and rec_sha:
                finding_sha = rec_sha

    if finding_dt is None and finding_sha:
        for idx, rec in enumerate(receipt_items):
            if str(rec.get("delivery_event") or "").strip().lower() == "orphan":
                continue
            if _coerce_commit_sha(rec.get("commit_sha")) == finding_sha:
                finding_receipt_idx = idx
                rec_dt = _parse_iso_dt(rec.get("reported_at") or rec.get("committed_at"))
                if rec_dt is not None:
                    finding_dt = rec_dt

    # Check non-orphan, non-finding receipts for a newer commit.
    pre_finding_shas: set[str] = set()
    if finding_sha:
        pre_finding_shas.add(finding_sha)
    for idx, rec in enumerate(receipt_items):
        if str(rec.get("delivery_event") or "").strip().lower() == "orphan":
            continue
        rec_sha = _coerce_commit_sha(rec.get("commit_sha"))
        rec_dt = _parse_iso_dt(rec.get("reported_at") or rec.get("committed_at"))
        if not rec_sha:
            continue
        if finding_dt is not None and rec_dt is not None:
            if rec_dt <= finding_dt:
                pre_finding_shas.add(rec_sha)
                continue
            if finding_sha and rec_sha == finding_sha:
                continue
            return True
        if finding_receipt_idx is not None:
            if idx <= finding_receipt_idx:
                pre_finding_shas.add(rec_sha)
                continue
            if rec_sha not in pre_finding_shas:
                return True

    # Resolve effective active linked commits (skipping any commit later unlinked).
    active_linked: list[tuple[str, Optional[datetime], int]] = []
    link_dicts_with_flag: list[dict] = []
    other_linked: list[tuple[str, Optional[datetime], int]] = []
    for idx, entry in enumerate(linked_commits or []):
        if isinstance(entry, str):
            sha = _coerce_commit_sha(entry)
            if sha:
                other_linked.append((sha, None, idx))
        elif isinstance(entry, dict):
            if "linked" in entry:
                link_dicts_with_flag.append(entry)
            else:
                sha = _coerce_commit_sha(
                    entry.get("commit_sha") or entry.get("hash") or entry.get("sha")
                )
                dt = _parse_iso_dt(
                    entry.get("committed_at")
                    or entry.get("recorded_at")
                    or entry.get("reported_at")
                )
                if sha:
                    other_linked.append((sha, dt, idx))

    if link_dicts_with_flag:
        effective = effective_human_commit_links(link_dicts_with_flag)
        for idx, (sha, item) in enumerate(effective.items()):
            if item.get("linked") is False:
                continue
            dt = _parse_iso_dt(
                item.get("committed_at")
                or item.get("recorded_at")
                or item.get("reported_at")
            )
            active_linked.append((sha, dt, idx))
    active_linked.extend(other_linked)

    if finding_dt is None and finding_sha:
        for sha, dt, _ in active_linked:
            if sha == finding_sha and dt is not None:
                finding_dt = dt
                break

    finding_linked_idx: Optional[int] = None
    if finding_sha:
        for sha, _dt, idx in active_linked:
            if sha == finding_sha:
                finding_linked_idx = idx

    for sha, dt, idx in active_linked:
        if finding_sha and sha == finding_sha:
            continue
        if finding_dt is not None and dt is not None:
            if dt > finding_dt:
                return True
            continue
        if finding_dt is not None and dt is None:
            if sha not in pre_finding_shas:
                return True
            continue
        if finding_linked_idx is not None:
            if idx > finding_linked_idx and sha not in pre_finding_shas:
                return True
        elif finding_sha and sha not in pre_finding_shas:
            return True

    return False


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


def _criterion_fingerprint(item: dict) -> str:
    raw_hash = item.get("text_hash")
    if isinstance(raw_hash, str) and raw_hash.strip():
        return raw_hash.strip()
    raw_norm = item.get("normalized_text")
    if isinstance(raw_norm, str) and raw_norm.strip():
        return _criterion_text_hash(raw_norm.strip())
    raw_text = item.get("text") if item.get("text") is not None else item.get("exact_text")
    if isinstance(raw_text, str) and raw_text.strip():
        return _criterion_text_hash(normalize_criterion_text(raw_text))
    return ""


def _criterion_report_passed(entry: dict) -> bool:
    if entry.get("verified") is False:
        return False
    v_status = str(entry.get("verification_status") or "").strip().lower()
    if v_status in {"not_verified", "reported_not_verified", "out_of_date", "failed"}:
        return False
    passed = entry.get("passed")
    if passed is False:
        return False
    status = str(entry.get("status") or "").strip().lower()
    if status in {"failed", "rejected", "not_verified", "reported_not_verified", "open"}:
        return False
    if passed is True or status in {"passed", "verified", "complete", "completed"}:
        return True
    evidence = entry.get("evidence")
    return isinstance(evidence, str) and bool(evidence.strip())


def _is_valid_verification_receipt(receipt: dict) -> bool:
    if not isinstance(receipt, dict):
        return False
    ev = str(receipt.get("delivery_event") or "").strip().lower()
    if ev == "orphan":
        return False
    src = str(receipt.get("evidence_source") or "").strip().lower()
    if src in {"person_recorded", "human_linked"}:
        return False
    if receipt.get("verified") is False:
        return False
    v_status = str(receipt.get("verification_status") or "").strip().lower()
    if v_status in {"not_verified", "reported_not_verified"}:
        return False
    return True


def _test_results_passed(test_results: Any) -> bool:
    if test_results is None or test_results is False:
        return False
    if test_results is True:
        return True
    if isinstance(test_results, dict):
        failed = test_results.get("failed", 0)
        errors = test_results.get("errors", 0)
        passed = test_results.get("passed", 0)
        ok = test_results.get("ok")
        if ok is False:
            return False
        try:
            if int(failed or 0) > 0 or int(errors or 0) > 0:
                return False
            if ok is True or int(passed or 0) > 0:
                return True
        except (TypeError, ValueError):
            return False
        return False
    if isinstance(test_results, str):
        text = test_results.strip().lower()
        if not text:
            return False
        if any(bad in text for bad in ("failed", "error", "traceback")) and "0 failed" not in text:
            return False
        return any(good in text for good in ("pass", "ok", "green", "succeeded"))
    return False


def evaluate_criteria_verification(
    criteria: Optional[list[dict]],
    receipts: Optional[list[dict]],
    *,
    spec_revision: Optional[int | str] = None,
    head_commit_sha: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Match each checklist item against receipts on (text_hash, spec_revision, commit_sha)."""
    current_rev = _parse_revision(spec_revision)
    norm_head_sha = _coerce_commit_sha(head_commit_sha)
    valid_receipts = [r for r in (receipts or []) if _is_valid_verification_receipt(r)]

    proof_revisions: list[int] = []
    for rec in valid_receipts:
        rec_rev = _parse_revision(rec.get("spec_revision"))
        if rec_rev is None:
            continue
        reported = rec.get("criteria_reported")
        has_passing_crit = isinstance(reported, list) and any(
            isinstance(rep, dict) and _criterion_report_passed(rep) for rep in reported
        )
        ev = str(rec.get("delivery_event") or "").strip().lower()
        if has_passing_crit or ev in {"implementation_reported", "complete", "merged"}:
            proof_revisions.append(rec_rev)

    max_proof_rev = max(proof_revisions) if proof_revisions else None

    results: list[dict[str, Any]] = []
    for idx, item in enumerate(criteria or []):
        if not isinstance(item, dict):
            continue
        cid = str(item.get("criterion_id") or item.get("id") or f"ac_{idx + 1}").strip()
        ctext = str(item.get("text") or "").strip()
        chash = _criterion_fingerprint(item)
        checked = bool(item.get("checked"))

        matched_receipt: Optional[dict] = None
        matched_entry: Optional[dict] = None
        stale_reason: Optional[str] = None

        for rec in valid_receipts:
            rec_sha = _coerce_commit_sha(rec.get("commit_sha"))
            rec_rev = _parse_revision(rec.get("spec_revision"))
            reported_list = rec.get("criteria_reported")
            if not isinstance(reported_list, list):
                continue

            for rep in reported_list:
                if not isinstance(rep, dict) or not _criterion_report_passed(rep):
                    continue
                rep_cid = str(rep.get("criterion_id") or rep.get("id") or "").strip()
                rep_hash = _criterion_fingerprint(rep)

                if chash:
                    words_match = rep_hash == chash
                    if not words_match:
                        if rep_cid == cid and rep_hash:
                            stale_reason = "text_changed"
                        continue
                else:
                    if rep_hash or rep_cid != cid:
                        continue

                # Words match; now check commit_sha and spec_revision.
                if not rec_sha:
                    continue

                if norm_head_sha and rec_sha != norm_head_sha:
                    stale_reason = "commit_changed"
                    matched_receipt = None
                    matched_entry = None
                    continue

                if current_rev is not None:
                    if rec_rev is None:
                        continue
                    if rec_rev > current_rev:
                        stale_reason = "revision_changed"
                        matched_receipt = None
                        matched_entry = None
                        continue
                    if rec_rev < current_rev and (
                        max_proof_rev is None or max_proof_rev < current_rev
                    ):
                        stale_reason = "revision_changed"
                        matched_receipt = None
                        matched_entry = None
                        continue

                matched_receipt = rec
                matched_entry = rep
                stale_reason = None

        if matched_receipt is not None and matched_entry is not None:
            raw_ev = matched_entry.get("evidence")
            ev_text = (
                raw_ev.strip()
                if isinstance(raw_ev, str) and raw_ev.strip()
                else str(matched_receipt.get("summary") or "Verified by receipt").strip()
            )
            results.append(
                {
                    "criterion_id": cid,
                    "text": ctext,
                    "text_hash": chash,
                    "checked": checked,
                    "verified": True,
                    "verification_status": "verified",
                    "stale_reason": None,
                    "evidence": ev_text,
                    "commit_sha": _coerce_commit_sha(matched_receipt.get("commit_sha")),
                    "spec_revision": matched_receipt.get("spec_revision"),
                    "source": matched_receipt.get("source"),
                }
            )
        elif stale_reason is not None:
            results.append(
                {
                    "criterion_id": cid,
                    "text": ctext,
                    "text_hash": chash,
                    "checked": checked,
                    "verified": False,
                    "verification_status": "out_of_date",
                    "stale_reason": stale_reason,
                    "evidence": "",
                    "commit_sha": "",
                    "spec_revision": None,
                    "source": None,
                }
            )
        else:
            results.append(
                {
                    "criterion_id": cid,
                    "text": ctext,
                    "text_hash": chash,
                    "checked": checked,
                    "verified": False,
                    "verification_status": "not_verified",
                    "stale_reason": None,
                    "evidence": "",
                    "commit_sha": "",
                    "spec_revision": None,
                    "source": None,
                }
            )

    return results


def _default_is_pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        from services.runtime_sessions import _is_pid_alive

        return bool(_is_pid_alive(pid))
    except Exception:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False


def classify_plan_liveness(
    start_record: Optional[dict],
    *,
    agent_records: Optional[dict[str, dict] | list[dict]] = None,
    receipts: Optional[list[dict]] = None,
    pid_alive_fn: Optional[Callable[[Any], bool]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Classify Foundation start_records + agent metadata into active, unclear, interrupted, or finished."""
    check_pid = pid_alive_fn or _default_is_pid_alive
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    agent_map: dict[str, dict] = {}
    if isinstance(agent_records, dict):
        for name, meta in agent_records.items():
            if isinstance(name, str) and isinstance(meta, dict):
                agent_map[name] = meta
    elif isinstance(agent_records, list):
        for meta in agent_records:
            if isinstance(meta, dict):
                name = str(meta.get("name") or "").strip()
                if name:
                    agent_map[name] = meta

    result_receipt_dts: list[datetime] = []
    has_any_result_receipt = False
    for rec in receipts or []:
        if not _is_valid_verification_receipt(rec):
            continue
        ev = str(rec.get("delivery_event") or "").strip().lower()
        if ev in {"implementation_reported", "complete", "merged"}:
            has_any_result_receipt = True
            dt = _parse_iso_dt(rec.get("reported_at"))
            if dt is not None:
                result_receipt_dts.append(dt)

    running_agents: list[str] = []
    unclear_agents: list[str] = []
    interrupted_agents: list[str] = []

    def _has_result_since(began_dt: Optional[datetime]) -> bool:
        if not has_any_result_receipt:
            return False
        if began_dt is None or not result_receipt_dts:
            return has_any_result_receipt
        return any(dt >= began_dt for dt in result_receipt_dts)

    if isinstance(start_record, dict):
        launches = start_record.get("agents")
        if isinstance(launches, dict):
            for launch in launches.values():
                if not isinstance(launch, dict):
                    continue
                name = str(launch.get("name") or "").strip() or "agent"
                state = str(launch.get("state") or "").strip().lower()
                if state in {"refused", "ended"}:
                    continue

                began_dt = _parse_iso_dt(launch.get("at"))
                meta = agent_map.get(name)
                if meta is not None and began_dt is not None:
                    spawned_dt = _parse_iso_dt(meta.get("spawned_at"))
                    if spawned_dt is not None and spawned_dt < began_dt:
                        meta = None

                if meta is None and state == "launching":
                    unclear_agents.append(name)
                    continue

                pid = (meta or {}).get("pid")
                if pid is None:
                    pid = launch.get("pid")
                status = str((meta or {}).get("status") or "").strip().lower()

                if isinstance(pid, int) and not isinstance(pid, bool):
                    if status == "completed":
                        continue
                    if check_pid(pid):
                        running_agents.append(name)
                    elif not _has_result_since(began_dt):
                        interrupted_agents.append(name)
                    continue

                if status == "completed":
                    continue
                if status in _ABNORMAL_ENDED_AGENT_STATUSES:
                    if not _has_result_since(began_dt):
                        interrupted_agents.append(name)
                    continue
                if status == "timeout":
                    unclear_agents.append(name)
                    continue

                seen_dt = _parse_iso_dt((meta or {}).get("last_heartbeat_at")) or _parse_iso_dt(
                    (meta or {}).get("spawned_at")
                )
                if seen_dt is not None and (now_dt - seen_dt) < _AGENT_HEARTBEAT_WINDOW:
                    running_agents.append(name)
                else:
                    unclear_agents.append(name)

        if (
            str(start_record.get("phase") or "").strip().lower() == "starting"
            and not running_agents
            and not unclear_agents
        ):
            owner_pid = start_record.get("owner_pid")
            if isinstance(owner_pid, int) and not isinstance(owner_pid, bool) and check_pid(owner_pid):
                if start_record.get("owner_began"):
                    running_agents.append(str(start_record.get("owner") or "starting-agent"))
                else:
                    unclear_agents.append(str(start_record.get("owner") or "starting-agent"))
    elif agent_map:
        for name, meta in agent_map.items():
            pid = meta.get("pid")
            status = str(meta.get("status") or "").strip().lower()
            spawned_dt = _parse_iso_dt(meta.get("spawned_at"))
            if status == "completed":
                continue
            if isinstance(pid, int) and not isinstance(pid, bool):
                if check_pid(pid):
                    running_agents.append(name)
                elif not _has_result_since(spawned_dt):
                    interrupted_agents.append(name)
            elif status in _ABNORMAL_ENDED_AGENT_STATUSES and not _has_result_since(spawned_dt):
                interrupted_agents.append(name)

    return {
        "running_agents": running_agents,
        "unclear_agents": unclear_agents,
        "interrupted_agents": interrupted_agents,
    }


def inspect_plan_start_state(
    plan_key: str,
    *,
    start_records_path: Optional[Path] = None,
    agent_records: Optional[dict[str, dict] | list[dict]] = None,
    receipts: Optional[list[dict]] = None,
    pid_alive_fn: Optional[Callable[[Any], bool]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Read Foundation start_records.json without creating lock files or mutating timestamps."""
    sr_path = (
        Path(start_records_path)
        if start_records_path is not None
        else (youros_home() / "start_records.json")
    )
    if damage_notice(sr_path) is not None:
        return {
            "records_damaged": True,
            "start_record": None,
            "running_agents": [],
            "unclear_agents": [],
            "interrupted_agents": [],
        }

    record: Optional[dict] = None
    try:
        raw_text = sr_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raw_text = ""
    except OSError:
        return {
            "records_damaged": True,
            "start_record": None,
            "running_agents": [],
            "unclear_agents": [],
            "interrupted_agents": [],
        }

    if raw_text:
        try:
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("active", {}), dict):
                raise ValueError("invalid start_records shape")
            candidate = parsed.get("active", {}).get(plan_key)
            if candidate is not None and not isinstance(candidate, dict):
                raise ValueError("invalid start_record entry")
            record = copy.deepcopy(candidate) if isinstance(candidate, dict) else None
        except ValueError:
            return {
                "records_damaged": True,
                "start_record": None,
                "running_agents": [],
                "unclear_agents": [],
                "interrupted_agents": [],
            }

    liveness = classify_plan_liveness(
        record,
        agent_records=agent_records,
        receipts=receipts,
        pid_alive_fn=pid_alive_fn,
        now=now,
    )
    return {
        "records_damaged": False,
        "start_record": record,
        **liveness,
    }


def _build_step(
    *,
    row: int,
    kind: str,
    status_label: str,
    summary: str,
    actions: list[str],
    active_owner: Optional[str] = None,
    first_unchecked: Optional[dict] = None,
    stale_items: Optional[list[str]] = None,
) -> dict[str, Any]:
    return {
        "row": row,
        "kind": kind,
        "status_label": status_label,
        "summary": summary,
        "actions": list(actions),
        "active_owner": active_owner,
        "first_unchecked": copy.deepcopy(first_unchecked) if first_unchecked is not None else None,
        "stale_items": list(stale_items or []),
    }


def _extract_waiting_detail(waiting_on_person: Any) -> tuple[bool, Optional[str]]:
    if waiting_on_person is None or waiting_on_person is False:
        return False, None
    if waiting_on_person is True:
        return True, None
    if isinstance(waiting_on_person, str):
        cleaned = waiting_on_person.strip()
        return (True, cleaned) if cleaned else (False, None)
    if isinstance(waiting_on_person, dict):
        if waiting_on_person.get("waiting") is False or waiting_on_person.get("pending") is False:
            return False, None
        for key in ("detail", "summary", "decision", "reason", "prompt", "title"):
            val = waiting_on_person.get(key)
            if isinstance(val, str) and val.strip():
                return True, val.strip()
        if waiting_on_person.get("waiting") is True or waiting_on_person.get("pending") is True:
            return True, None
        if waiting_on_person.get("kind"):
            return True, str(waiting_on_person["kind"]).strip()
    return False, None


def _extract_review_status(
    review_state: Any,
    receipts: Optional[list[dict]],
    human_commit_links: Optional[list[dict]],
) -> tuple[bool, bool, bool]:
    """Return (has_problem, is_pending, newer_commit_after_finding)."""
    if review_state is None or review_state is False:
        return False, False, False
    if isinstance(review_state, str):
        norm = review_state.strip().lower()
        if norm in {"finding", "findings", "problem", "changes_requested", "rejected", "failed", "needs_repair"}:
            return True, False, False
        if norm in {"pending", "in_review", "awaiting_review", "awaiting_merge", "running"}:
            return False, True, False
        return False, False, False
    if isinstance(review_state, dict):
        status = str(review_state.get("status") or review_state.get("state") or "").strip().lower()
        findings_raw = review_state.get("findings")
        findings_count = review_state.get("findings_count")
        count = 0
        if isinstance(findings_count, int) and not isinstance(findings_count, bool):
            count = findings_count
        elif isinstance(findings_raw, list):
            count = len(findings_raw)

        has_problem = bool(
            review_state.get("has_problem")
            or review_state.get("problem")
            or count > 0
            or status
            in {
                "finding",
                "findings",
                "problem",
                "changes_requested",
                "rejected",
                "failed",
                "needs_repair",
            }
        )
        is_pending = bool(
            review_state.get("pending")
            or status in {"pending", "in_review", "awaiting_review", "awaiting_merge", "running"}
        )
        newer_after = bool(review_state.get("newer_commit_after_finding"))
        if has_problem and not newer_after:
            anchor = (
                review_state.get("finding_commit_sha")
                or review_state.get("finding_at")
                or review_state.get("commit_sha")
                or review_state.get("reported_at")
            )
            if anchor:
                newer_after = has_newer_commit_after_review_finding(
                    receipts, human_commit_links, anchor
                )
        return has_problem, is_pending, newer_after
    return False, False, False


def _has_unchecked_outside_work(
    outside_work: Optional[dict],
    receipts: Optional[list[dict]],
    human_commit_links: Optional[list[dict]],
    reported_test_notes: Optional[list[dict]],
) -> bool:
    valid_receipts = [r for r in (receipts or []) if _is_valid_verification_receipt(r)]
    verified_shas: set[str] = set()
    latest_verified_test_dt: Optional[datetime] = None

    for rec in valid_receipts:
        rec_sha = _coerce_commit_sha(rec.get("commit_sha"))
        ev = str(rec.get("delivery_event") or "").strip().lower()
        reported = rec.get("criteria_reported")
        has_passing_crit = isinstance(reported, list) and any(
            isinstance(rep, dict) and _criterion_report_passed(rep) for rep in reported
        )
        tests_ok = _test_results_passed(rec.get("test_results"))
        if tests_ok:
            dt = _parse_iso_dt(rec.get("reported_at"))
            if dt is not None and (latest_verified_test_dt is None or dt > latest_verified_test_dt):
                latest_verified_test_dt = dt
        if rec_sha and (tests_ok or has_passing_crit or ev in {"implementation_reported", "complete", "merged"}):
            verified_shas.add(rec_sha)

    if isinstance(outside_work, dict):
        if outside_work.get("has_uncommitted") is True:
            return True
        uncommitted_count = outside_work.get("uncommitted_count")
        if isinstance(uncommitted_count, int) and uncommitted_count > 0:
            return True
        uncommitted_files = outside_work.get("uncommitted_files")
        if isinstance(uncommitted_files, list) and len(uncommitted_files) > 0:
            return True
        unlinked_commits = outside_work.get("unlinked_commits") or outside_work.get("found_commits")
        if isinstance(unlinked_commits, list) and len(unlinked_commits) > 0:
            return True
        ow_linked = outside_work.get("linked_commits")
        if isinstance(ow_linked, list):
            for entry in ow_linked:
                sha = (
                    _coerce_commit_sha(entry)
                    if isinstance(entry, str)
                    else _coerce_commit_sha(
                        entry.get("commit_sha") or entry.get("hash") or entry.get("sha")
                    )
                    if isinstance(entry, dict) and entry.get("linked") is not False
                    else ""
                )
                if sha and sha not in verified_shas:
                    return True
        ow_notes = outside_work.get("reported_test_notes")
        if isinstance(ow_notes, list) and ow_notes:
            if _has_unverified_test_notes(ow_notes, verified_shas, latest_verified_test_dt):
                return True

    effective_links = effective_human_commit_links(human_commit_links)
    for sha, link_rec in effective_links.items():
        if link_rec.get("linked") is True and sha not in verified_shas:
            return True

    if reported_test_notes and _has_unverified_test_notes(
        reported_test_notes, verified_shas, latest_verified_test_dt
    ):
        return True

    return False


def _has_unverified_test_notes(
    notes: list[dict],
    verified_shas: set[str],
    latest_verified_test_dt: Optional[datetime],
) -> bool:
    for item in notes:
        if not isinstance(item, dict):
            continue
        v_status = str(item.get("verification_status") or "reported_not_verified").strip().lower()
        if v_status != "reported_not_verified" and item.get("verified") is True:
            continue
        note_sha = _coerce_commit_sha(item.get("commit_sha"))
        if note_sha and note_sha in verified_shas:
            continue
        note_dt = _parse_iso_dt(item.get("reported_at"))
        if note_dt is not None and latest_verified_test_dt is not None and latest_verified_test_dt >= note_dt:
            continue
        return True
    return False


def compute_next_step(
    spec_status: str = "spec",
    *,
    spec_revision: Optional[int | str] = None,
    criteria: Optional[list[dict]] = None,
    receipts: Optional[list[dict]] = None,
    head_commit_sha: Optional[str] = None,
    archived: bool = False,
    records_damaged: bool = False,
    records_disagree: bool = False,
    unclear_outcome: bool = False,
    active_owner: Optional[str] = None,
    waiting_on_person: Optional[dict | str | bool] = None,
    review_state: Optional[dict | str] = None,
    interrupted_work: Optional[dict | bool] = None,
    outside_work: Optional[dict] = None,
    plan_changed_since_proof: bool = False,
    all_applicable_passed: Optional[bool] = None,
    human_commit_links: Optional[list[dict]] = None,
    reported_test_notes: Optional[list[dict]] = None,
    start_record: Optional[dict] = None,
    agent_records: Optional[dict[str, dict] | list[dict]] = None,
    pid_alive_fn: Optional[Callable[[Any], bool]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Compute the single deterministic next step across the 11-row priority table.

    Pure function: performs zero disk writes, zero network calls, and zero mutations
    of its input arguments.
    """
    normalized_status = (spec_status or "").strip().lower()
    is_archived = bool(archived) or normalized_status == "archived"
    is_draft = normalized_status == "draft"
    is_deleted = normalized_status == "deleted"
    is_accepted = normalized_status in ACCEPTED_SPEC_STATUSES

    criteria_evals = evaluate_criteria_verification(
        criteria,
        receipts,
        spec_revision=spec_revision,
        head_commit_sha=head_commit_sha,
    )

    first_unchecked: Optional[dict] = None
    unchecked_evals: list[dict] = []
    unverified_evals: list[dict] = []
    hard_stale_items: list[str] = []
    revision_stale_items: list[str] = []

    for ev in criteria_evals:
        if not ev["checked"]:
            unchecked_evals.append(ev)
        if not ev["verified"]:
            unverified_evals.append(ev)
        if ev["stale_reason"] in {"text_changed", "commit_changed"}:
            hard_stale_items.append(ev["criterion_id"])
        elif ev["stale_reason"] == "revision_changed":
            revision_stale_items.append(ev["criterion_id"])

    if unchecked_evals:
        first_ev = unchecked_evals[0]
        first_unchecked = {
            "criterion_id": first_ev["criterion_id"],
            "text": first_ev["text"],
            "text_hash": first_ev["text_hash"],
        }

    stale_items: list[str] = list(hard_stale_items)
    for cid in revision_stale_items:
        if (is_accepted or not unchecked_evals) and cid not in stale_items:
            stale_items.append(cid)

    liveness = classify_plan_liveness(
        start_record,
        agent_records=agent_records,
        receipts=receipts,
        pid_alive_fn=pid_alive_fn,
        now=now,
    )

    resolved_owner = (active_owner or "").strip() or (
        liveness["running_agents"][0] if liveness["running_agents"] else None
    )
    resolved_unclear = bool(unclear_outcome or liveness["unclear_agents"])

    explicit_interrupted = False
    if interrupted_work is True:
        explicit_interrupted = True
    elif isinstance(interrupted_work, dict) and interrupted_work:
        if interrupted_work.get("interrupted") is not False:
            explicit_interrupted = True
    resolved_interrupted = bool(explicit_interrupted or liveness["interrupted_agents"])

    # Row 1: Records are missing, damaged, or disagree.
    if records_damaged or records_disagree or is_deleted:
        return _build_step(
            row=1,
            kind="records_missing_or_damaged",
            status_label="Needs attention",
            summary="Refresh or repair before assigning work.",
            actions=["refresh", "repair_records"],
            active_owner=resolved_owner,
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 2: yourOS cannot tell how work ended.
    if resolved_unclear:
        return _build_step(
            row=2,
            kind="unclear_outcome",
            status_label="Needs a check",
            summary="Check what happened before starting anything.",
            actions=["check_agents", "view_evidence"],
            active_owner=resolved_owner,
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 3: Someone already has this work (including after earlier interrupted work).
    if resolved_owner:
        return _build_step(
            row=3,
            kind="active_owner",
            status_label="In progress",
            summary=f"Open {resolved_owner}'s work. Do not start another.",
            actions=["open_active_work"],
            active_owner=resolved_owner,
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 4: Waiting on a person.
    is_waiting, waiting_detail = _extract_waiting_detail(waiting_on_person)
    if is_waiting:
        summary = (
            f"Make the pending decision: {waiting_detail}."
            if waiting_detail
            else "Make the pending decision."
        )
        return _build_step(
            row=4,
            kind="waiting_on_person",
            status_label="Waiting for you",
            summary=summary,
            actions=["make_decision", "view_evidence"],
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 5: Review found a problem, or is still pending.
    review_problem, review_pending, newer_after_finding = _extract_review_status(
        review_state, receipts, human_commit_links
    )
    if review_problem or review_pending:
        if review_problem and newer_after_finding:
            review_summary = (
                "Look at the review: a newer commit followed the finding, so run a fresh review."
            )
            review_actions = ["request_fresh_review", "view_evidence"]
            review_label = "Needs repair"
        elif review_problem:
            review_summary = (
                "Look at the review: resolve the reviewer's finding and rerun the affected checks."
            )
            review_actions = ["resume_work", "choose_ai", "view_evidence"]
            review_label = "Needs repair"
        else:
            review_summary = "Look at the review: wait for the pending review to finish."
            review_actions = ["view_review", "view_evidence"]
            review_label = "In review"
        return _build_step(
            row=5,
            kind="review_problem_or_pending",
            status_label=review_label,
            summary=review_summary,
            actions=review_actions,
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 6: Work was interrupted and is safe to continue (nobody else owns it).
    if resolved_interrupted:
        return _build_step(
            row=6,
            kind="interrupted_safe_to_continue",
            status_label="Needs attention",
            summary="Resume work in the same folder.",
            actions=["resume_work", "choose_ai", "view_evidence"],
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 7: Uncommitted or outside work is not linked or checked.
    if _has_unchecked_outside_work(
        outside_work, receipts, human_commit_links, reported_test_notes
    ):
        return _build_step(
            row=7,
            kind="unlinked_or_unchecked_outside_work",
            status_label="Needs attention",
            summary="Look at the outside changes, then link or check them.",
            actions=["review_outside_work", "run_checks", "view_evidence"],
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 8: The plan changed after its proof was collected (also checked for complete plans).
    current_rev = _parse_revision(spec_revision)
    valid_receipts = [r for r in (receipts or []) if _is_valid_verification_receipt(r)]
    proof_revs = [
        rev
        for rev in (
            _parse_revision(r.get("spec_revision"))
            for r in valid_receipts
            if str(r.get("delivery_event") or "").strip().lower()
            in {"implementation_reported", "complete", "merged"}
            or _test_results_passed(r.get("test_results"))
            or (
                isinstance(r.get("criteria_reported"), list)
                and any(
                    isinstance(rep, dict) and _criterion_report_passed(rep)
                    for rep in r["criteria_reported"]
                )
            )
        )
        if rev is not None
    ]
    max_proof_rev = max(proof_revs) if proof_revs else None
    revision_drifted_after_proof = bool(
        not is_archived
        and current_rev is not None
        and max_proof_rev is not None
        and current_rev > max_proof_rev
        and (is_accepted or not unchecked_evals)
    )
    accepted_with_unverified_additions = bool(
        not is_archived and is_accepted and bool(proof_revs) and bool(unchecked_evals)
    )

    if (
        plan_changed_since_proof
        or bool(stale_items)
        or revision_drifted_after_proof
        or accepted_with_unverified_additions
    ):
        return _build_step(
            row=8,
            kind="plan_changed_after_proof",
            status_label="Needs attention",
            summary="The plan changed after checks ran. Check the affected parts again.",
            actions=["resume_work", "choose_ai", "view_evidence"],
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Draft, archived, or clean accepted plans skip Rows 9 and 10 and land on Row 11.
    if is_draft or is_archived or is_accepted:
        terminal_label = "Archived" if is_archived else ("Draft" if is_draft else "Done")
        return _build_step(
            row=11,
            kind="none",
            status_label=terminal_label,
            summary="",
            actions=[],
            first_unchecked=first_unchecked,
            stale_items=stale_items,
        )

    # Row 9: Something is unchecked (or unverified without explicit pass), or there is no checklist.
    if not criteria_evals:
        return _build_step(
            row=9,
            kind="unchecked_items_or_no_checklist",
            status_label="Ready",
            summary="Complete the next open item, or decide how to verify this plan (no checklist items).",
            actions=["resume_work", "choose_ai", "view_evidence"],
            first_unchecked=None,
            stale_items=stale_items,
        )

    resolved_all_passed = (
        all_applicable_passed
        if all_applicable_passed is not None
        else (not unchecked_evals and not unverified_evals)
    )

    if unchecked_evals or not resolved_all_passed:
        target_ev = unchecked_evals[0] if unchecked_evals else unverified_evals[0]
        open_item = {
            "criterion_id": target_ev["criterion_id"],
            "text": target_ev["text"],
            "text_hash": target_ev["text_hash"],
        }
        has_progress = any(ev["checked"] or ev["verified"] for ev in criteria_evals) or bool(
            valid_receipts
        )
        return _build_step(
            row=9,
            kind="unchecked_items_or_no_checklist",
            status_label="In progress" if has_progress else "Ready",
            summary=(
                "Complete the next open item, or decide how to verify this plan "
                f"({open_item['criterion_id']}: {open_item['text']})."
            ),
            actions=["resume_work", "choose_ai", "view_evidence"],
            first_unchecked=open_item,
            stale_items=stale_items,
        )

    # Row 10: Everything that applies has passed, awaiting person's final acceptance.
    return _build_step(
        row=10,
        kind="ready_for_acceptance",
        status_label="Waiting for you",
        summary="Look over the evidence and accept.",
        actions=["view_evidence", "accept"],
        first_unchecked=None,
        stale_items=stale_items,
    )


def _derive_project_display_name(
    project_name: Optional[str],
    repo_path: Optional[str],
    worktree_path: Optional[str],
) -> tuple[str, list[str]]:
    """Return a safe display label and candidate repo basenames without leaking private roots."""
    basenames: list[str] = []
    for raw in (repo_path, worktree_path):
        if isinstance(raw, str) and raw.strip():
            cleaned = raw.strip().replace("\\", "/").rstrip("/")
            base = cleaned.rsplit("/", 1)[-1].strip()
            if base and base not in {"Users", "home", "private", "var", "tmp"}:
                basenames.append(base)

    if isinstance(project_name, str) and project_name.strip():
        display = project_name.strip()
        for pat in _SECRET_PATTERNS:
            display = pat.sub("[redacted]", display)
        if not ("/Users/" in display or "/private/" in display or ":\\" in display):
            return display, basenames

    if basenames:
        return basenames[0], basenames
    return "project", basenames


def scrub_private_report_text(
    value: Any,
    *,
    project_name: Optional[str] = None,
    repo_path: Optional[str] = None,
    worktree_path: Optional[str] = None,
) -> str:
    """Scrub secrets, tokens, private absolute paths, and em-dashes from report text."""
    if value is None:
        return ""
    text = str(value).replace("\u2014", " - ")
    if not text:
        return ""

    display_name, repo_basenames = _derive_project_display_name(
        project_name, repo_path, worktree_path
    )

    # First replace known repo/worktree prefixes so relative repository paths stay intact.
    roots: list[str] = []
    for candidate in (worktree_path, repo_path):
        if isinstance(candidate, str) and candidate.strip():
            norm_cand = candidate.strip().rstrip("/\\")
            if len(norm_cand) > 1:
                roots.append(norm_cand)
    roots.sort(key=len, reverse=True)

    for root in roots:
        slash_prefix = root + "/"
        backslash_prefix = root + "\\"
        if slash_prefix in text:
            text = text.replace(slash_prefix, "")
        if backslash_prefix in text:
            text = text.replace(backslash_prefix, "")
        if root in text:
            text = text.replace(root, display_name)

    for pat in _SECRET_PATTERNS:
        text = pat.sub("[redacted]", text)

    def _reduce_segments(parts: list[str], *, drop_count: int = 0) -> str:
        remaining = list(parts[drop_count:]) if drop_count > 0 else list(parts)
        if not remaining:
            return display_name
        for base in repo_basenames:
            if base in remaining:
                idx = remaining.index(base)
                tail = remaining[idx + 1 :]
                return "/".join(tail) if tail else display_name
        return remaining[-1] or display_name

    def _replace_win_path(match: re.Match[str]) -> str:
        raw_match = match.group(0)
        normalized = raw_match[2:].replace("\\", "/")
        parts = [seg for seg in normalized.split("/") if seg]
        if not parts:
            return display_name
        if parts[0].lower() == "users":
            return _reduce_segments(parts, drop_count=2)
        return _reduce_segments(parts, drop_count=0)

    def _replace_unix_path(match: re.Match[str]) -> str:
        raw_match = match.group(0)
        parts = [seg for seg in raw_match.split("/") if seg]
        if not parts:
            return display_name
        if parts[0] in {"Users", "home"}:
            return _reduce_segments(parts, drop_count=2)
        if parts[0] == "root":
            return _reduce_segments(parts, drop_count=1)
        if len(parts) >= 2 and parts[0] == "private" and parts[1] in {"Users", "home"}:
            return _reduce_segments(parts, drop_count=3)
        return _reduce_segments(parts, drop_count=0)

    def _replace_tilde_path(match: re.Match[str]) -> str:
        raw_match = match.group(0)[2:]
        parts = [seg for seg in raw_match.split("/") if seg]
        return _reduce_segments(parts, drop_count=0)

    text = _WINDOWS_ABS_PATH_RE.sub(_replace_win_path, text)
    text = _UNIX_PRIVATE_PATH_RE.sub(_replace_unix_path, text)
    text = _TILDE_PATH_RE.sub(_replace_tilde_path, text)
    return text


def build_private_delivery_report(
    *,
    spec_id: str,
    title: str = "",
    goal: str = "",
    spec_status: str = "spec",
    status_label: Optional[str] = None,
    spec_revision: Optional[int | str] = None,
    head_commit_sha: Optional[str] = None,
    criteria: Optional[list[dict]] = None,
    receipts: Optional[list[dict]] = None,
    findings: Optional[list[dict]] = None,
    repairs: Optional[list[dict]] = None,
    human_commit_links: Optional[list[dict]] = None,
    reported_test_notes: Optional[list[dict]] = None,
    project_name: Optional[str] = None,
    repo_path: Optional[str] = None,
    worktree_path: Optional[str] = None,
    generated_at: Optional[str] = None,
    extra_context: Optional[dict] = None,
) -> dict[str, Any]:
    """Build a strictly allowlisted, secret-scrubbed, path-scrubbed private delivery report."""
    del extra_context  # Explicitly ignored: only allowlisted parameters are ever inspected.

    normalized_spec_id = _validate_spec_id(spec_id)
    scrub = lambda val: scrub_private_report_text(  # noqa: E731
        val,
        project_name=project_name,
        repo_path=repo_path,
        worktree_path=worktree_path,
    )

    norm_head_sha = _coerce_commit_sha(head_commit_sha)
    repair_shas: list[str] = []
    for rep in repairs or []:
        if isinstance(rep, dict):
            r_sha = _coerce_commit_sha(rep.get("commit_sha") or rep.get("sha"))
            if r_sha:
                repair_shas.append(r_sha)

    effective_head_sha = norm_head_sha or (repair_shas[-1] if repair_shas else "")
    current_rev = _parse_revision(spec_revision)

    criteria_evals = evaluate_criteria_verification(
        criteria,
        receipts,
        spec_revision=spec_revision,
        head_commit_sha=effective_head_sha or None,
    )

    checks: list[dict[str, Any]] = []
    open_items: list[dict[str, Any]] = []

    for ev in criteria_evals:
        if ev["verified"]:
            chk_status = "Verified"
        elif ev["verification_status"] == "out_of_date":
            chk_status = "Out of date"
        else:
            chk_status = "Not verified"

        checks.append(
            {
                "check_id": scrub(ev["criterion_id"]),
                "label": scrub(ev["text"] or ev["criterion_id"]),
                "status": chk_status,
                "evidence": scrub(ev["evidence"]) if ev["evidence"] else (
                    "Check is out of date after plan or code changes"
                    if chk_status == "Out of date"
                    else "No verified check receipt recorded"
                ),
                "commit_sha": _coerce_commit_sha(ev["commit_sha"]),
                "spec_revision": _normalize_optional_str(ev["spec_revision"]),
                "source": scrub(ev["source"]) if ev["source"] else None,
            }
        )

        if chk_status != "Verified":
            reason_map = {
                "text_changed": "Checklist wording changed after verification",
                "revision_changed": "Plan changed after checks ran",
                "commit_changed": "Newer commit landed after checks ran",
            }
            open_items.append(
                {
                    "item_id": scrub(ev["criterion_id"]),
                    "label": scrub(ev["text"] or ev["criterion_id"]),
                    "status": chk_status,
                    "reason": reason_map.get(ev["stale_reason"], "Not yet verified"),
                }
            )

    # Automated test receipts and verified commit tracking for repairs.
    valid_receipts = [r for r in (receipts or []) if _is_valid_verification_receipt(r)]
    verified_test_shas_at_current_rev: set[str] = set()

    for idx, rec in enumerate(valid_receipts):
        tr = rec.get("test_results")
        if tr is None:
            continue
        rec_sha = _coerce_commit_sha(rec.get("commit_sha"))
        rec_rev = _parse_revision(rec.get("spec_revision"))
        passed = _test_results_passed(tr)

        rev_stale = current_rev is not None and (rec_rev is None or rec_rev < current_rev)
        sha_stale = bool(effective_head_sha and rec_sha and rec_sha != effective_head_sha)

        if not passed or not rec_sha:
            tr_status = "Not verified"
        elif rev_stale or sha_stale:
            tr_status = "Out of date"
        else:
            tr_status = "Verified"
            verified_test_shas_at_current_rev.add(rec_sha)

        if isinstance(tr, dict):
            ev_summary = f"{tr.get('passed', 0)} passed, {tr.get('failed', 0)} failed"
        else:
            ev_summary = str(tr)

        checks.append(
            {
                "check_id": scrub(f"tests_{rec.get('receipt_id') or idx + 1}"),
                "label": "Automated tests",
                "status": tr_status,
                "evidence": scrub(ev_summary),
                "commit_sha": rec_sha,
                "spec_revision": _normalize_optional_str(rec.get("spec_revision")),
                "source": scrub(rec.get("source")) if rec.get("source") else None,
            }
        )

    # Person-reported test notes are always surfaced and explicitly labeled "Not verified".
    notes_out: list[dict[str, Any]] = []
    for idx, note_item in enumerate(reported_test_notes or []):
        if not isinstance(note_item, dict):
            continue
        note_id = scrub(note_item.get("note_id") or f"tnote_{idx + 1}")
        note_text = scrub(note_item.get("note") or "Reported test run")
        cmd_text = scrub(note_item.get("command") or "")
        detail = f"{note_text} ({cmd_text})" if cmd_text else note_text
        actor = scrub(note_item.get("actor") or "person")
        reported_at = scrub(note_item.get("reported_at") or "")

        checks.append(
            {
                "check_id": note_id,
                "label": f"Reported tests: {note_text}",
                "status": "Not verified",
                "evidence": f"Reported by {actor}, not verified by automated checks",
                "commit_sha": _coerce_commit_sha(note_item.get("commit_sha")),
                "spec_revision": None,
                "source": actor,
            }
        )
        notes_out.append(
            {
                "note_id": note_id,
                "summary": detail,
                "verification_status": "Not verified",
                "actor": actor,
                "recorded_at": reported_at,
            }
        )

    for sha, link_item in effective_human_commit_links(human_commit_links).items():
        if link_item.get("linked") is not True:
            continue
        link_status = (
            "Verified" if sha in verified_test_shas_at_current_rev else "Not verified"
        )
        msg = scrub(link_item.get("message") or "")
        summary = f"Linked commit {sha[:12]}: {msg}" if msg else f"Linked commit {sha[:12]}"
        notes_out.append(
            {
                "note_id": scrub(link_item.get("link_id") or f"link_{sha[:8]}"),
                "summary": summary,
                "verification_status": link_status,
                "actor": scrub(link_item.get("actor") or "person"),
                "recorded_at": scrub(link_item.get("recorded_at") or ""),
            }
        )

    findings_out: list[dict[str, Any]] = []
    for idx, f_item in enumerate(findings or []):
        if not isinstance(f_item, dict):
            continue
        f_id = scrub(f_item.get("finding_id") or f_item.get("id") or f"finding_{idx + 1}")
        f_summary = scrub(f_item.get("summary") or f_item.get("detail") or "Review finding")
        f_status_raw = str(f_item.get("status") or "open").strip().lower()
        f_status = "Resolved" if f_status_raw in {"resolved", "fixed", "closed", "accepted"} else "Open"
        findings_out.append(
            {
                "finding_id": f_id,
                "summary": f_summary,
                "status": f_status,
                "reviewer": scrub(f_item.get("reviewer") or f_item.get("source") or "reviewer"),
                "commit_sha": _coerce_commit_sha(f_item.get("commit_sha")),
                "reported_at": scrub(f_item.get("reported_at") or ""),
            }
        )
        if f_status == "Open":
            open_items.append(
                {
                    "item_id": f_id,
                    "label": f_summary,
                    "status": "Open finding",
                    "reason": "Review finding still needs verification",
                }
            )

    repairs_out: list[dict[str, Any]] = []
    for idx, r_item in enumerate(repairs or []):
        if not isinstance(r_item, dict):
            continue
        r_sha = _coerce_commit_sha(r_item.get("commit_sha") or r_item.get("sha"))
        if r_sha and r_sha in verified_test_shas_at_current_rev:
            rep_v_status = "Verified"
        elif r_sha and effective_head_sha and r_sha != effective_head_sha:
            rep_v_status = "Out of date"
        else:
            rep_v_status = "Not verified"

        repairs_out.append(
            {
                "repair_id": scrub(r_item.get("repair_id") or r_item.get("id") or f"repair_{idx + 1}"),
                "summary": scrub(r_item.get("summary") or r_item.get("message") or "Repair commit"),
                "commit_sha": r_sha,
                "actor": scrub(r_item.get("actor") or r_item.get("source") or "person"),
                "verification_status": rep_v_status,
                "recorded_at": scrub(r_item.get("recorded_at") or r_item.get("reported_at") or ""),
            }
        )

    if not criteria_evals and not any(c["status"] == "Verified" for c in checks):
        open_items.append(
            {
                "item_id": "open_verification",
                "label": "Decide how to verify this plan",
                "status": "Not verified",
                "reason": "No checklist items or verified checks recorded",
            }
        )

    if status_label is not None and str(status_label).strip():
        resolved_label = scrub(status_label)
    else:
        derived_step = compute_next_step(
            spec_status,
            spec_revision=spec_revision,
            criteria=criteria,
            receipts=receipts,
            head_commit_sha=effective_head_sha or None,
            human_commit_links=human_commit_links,
            reported_test_notes=reported_test_notes,
        )
        resolved_label = scrub(derived_step["status_label"])

    clean_title = scrub(title).strip() or f"Plan {normalized_spec_id} Delivery Report"
    clean_goal = scrub(goal).strip() or "No goal recorded."
    clean_generated_at = scrub(generated_at).strip() or _utc_now_iso()

    report = {
        "title": clean_title,
        "spec_id": normalized_spec_id,
        "goal": clean_goal,
        "status_label": resolved_label,
        "generated_at": clean_generated_at,
        "checks": checks,
        "findings": findings_out,
        "repairs": repairs_out,
        "open_items": open_items,
        "notes": notes_out,
    }
    return {key: report[key] for key in REPORT_TOP_LEVEL_KEYS}


def format_private_delivery_report_markdown(report: dict[str, Any]) -> str:
    """Format an allowlisted private delivery report dict as clean Markdown."""
    if not isinstance(report, dict):
        raise ValueError("report must be a dict")

    scrub = scrub_private_report_text
    title = scrub(report.get("title") or "Delivery Report").strip()
    spec_id = scrub(report.get("spec_id") or "").strip()
    status_label = scrub(report.get("status_label") or "Unknown").strip()
    generated_at = scrub(report.get("generated_at") or "").strip()
    goal = scrub(report.get("goal") or "No goal recorded.").strip()

    lines: list[str] = [
        f"# {title}",
        "",
        f"- Plan ID: {spec_id}",
        f"- Status: {status_label}",
        f"- Generated: {generated_at}",
        "",
        "## Goal",
        "",
        goal,
        "",
        "## Checks",
        "",
    ]

    checks = report.get("checks")
    if isinstance(checks, list) and checks:
        for chk in checks:
            if not isinstance(chk, dict):
                continue
            status = scrub(chk.get("status") or "Not verified")
            label = scrub(chk.get("label") or chk.get("check_id") or "Check")
            evidence = scrub(chk.get("evidence") or "")
            sha = _coerce_commit_sha(chk.get("commit_sha"))
            sha_note = f" (commit {sha[:12]})" if sha else ""
            evidence_note = f": {evidence}" if evidence else ""
            lines.append(f"- [{status}] {label}{sha_note}{evidence_note}")
    else:
        lines.append("- [Not verified] No checks recorded yet.")

    lines.extend(["", "## Findings", ""])
    findings = report.get("findings")
    if isinstance(findings, list) and findings:
        for f_item in findings:
            if not isinstance(f_item, dict):
                continue
            f_status = scrub(f_item.get("status") or "Open")
            f_summary = scrub(f_item.get("summary") or "Finding")
            reviewer = scrub(f_item.get("reviewer") or "reviewer")
            lines.append(f"- [{f_status}] ({reviewer}) {f_summary}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Repairs", ""])
    repairs = report.get("repairs")
    if isinstance(repairs, list) and repairs:
        for r_item in repairs:
            if not isinstance(r_item, dict):
                continue
            v_status = scrub(r_item.get("verification_status") or "Not verified")
            r_summary = scrub(r_item.get("summary") or "Repair")
            sha = _coerce_commit_sha(r_item.get("commit_sha"))
            sha_note = f" (commit {sha[:12]})" if sha else ""
            lines.append(f"- [{v_status}] {r_summary}{sha_note}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Still open", ""])
    open_items = report.get("open_items")
    if isinstance(open_items, list) and open_items:
        for item in open_items:
            if not isinstance(item, dict):
                continue
            item_status = scrub(item.get("status") or "Not verified")
            label = scrub(item.get("label") or item.get("item_id") or "Open item")
            reason = scrub(item.get("reason") or "")
            reason_note = f" ({reason})" if reason else ""
            lines.append(f"- [{item_status}] {label}{reason_note}")
    else:
        lines.append("- Nothing open.")

    notes = report.get("notes")
    if isinstance(notes, list) and notes:
        lines.extend(["", "## Notes", ""])
        for n_item in notes:
            if not isinstance(n_item, dict):
                continue
            v_status = scrub(n_item.get("verification_status") or "Not verified")
            n_summary = scrub(n_item.get("summary") or "")
            lines.append(f"- [{v_status}] {n_summary}")

    lines.append("")
    return "\n".join(lines)
