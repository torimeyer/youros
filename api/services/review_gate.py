"""Independent pre-merge review gate: records, outcome rules, and merge checks.

Stores one JSON file per (canonical repo_path, branch_name) under
``~/.youros/reviews/`` using atomic writes. The server computes review
outcomes strictly from structured per-requirement and finding results rather
than trusting any top-level approval flag from a model.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services.atomic_io import atomic_write_json
from services.settings_store import (
    get_review_gate_max_revisions,
    get_review_gate_reviewer,
    is_review_gate_enabled,
)
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

VALID_RECORD_STATES: frozenset[str] = frozenset({
    "reviewing",
    "revising",
    "approved",
    "needs_you",
    "merged",
})
VALID_REQ_RESULTS: frozenset[str] = frozenset({"met", "not_met", "cannot_tell"})

_STORE_LOCK = threading.RLock()
_CHECKBOX_PREFIX_RE = re.compile(r"^\s*[-*]\s*\[[ xX]\]\s*")
_LINE_EVIDENCE_RE = re.compile(r"^([^:\s]+)(?::(\d+)(?:-\d+)?)?")

_TEST_TOOL_NAMES: tuple[tuple[str, str], ...] = (
    ("pytest", "pytest"),
    ("vitest", "vitest"),
    ("playwright", "playwright"),
    ("tsc", "tsc"),
    ("jest", "jest"),
    ("cargo test", "cargo test"),
    ("go test", "go test"),
    ("npm test", "npm test"),
    ("npm run test", "npm test"),
    ("npm run build", "npm build"),
    ("xcodebuild", "xcodebuild"),
    ("unittest", "unittest"),
    ("e2e_smoke", "e2e_smoke"),
)


@dataclass
class MergeGateDecision:
    allowed: bool
    reason: str
    expected_sha: Optional[str] = None
    record: Optional[dict] = None
    via_override: bool = False


def reviews_dir() -> Path:
    return youros_home() / "reviews"


def canonical_repo_path(repo_path: str | Path) -> str:
    return os.path.abspath(os.path.expanduser(str(repo_path)))


def review_key(repo_path: str | Path, branch_name: str) -> str:
    canon = canonical_repo_path(repo_path)
    branch = (branch_name or "").strip()
    raw = f"{canon}\0{branch}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _record_path(repo_path: str | Path, branch_name: str) -> Path:
    return reviews_dir() / f"{review_key(repo_path, branch_name)}.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_req_text_for_hash(text: str) -> str:
    """Strip checkbox ticks and collapse whitespace so ticking boxes never invalidates approval."""
    lines = []
    for raw_line in (text or "").splitlines():
        cleaned = _CHECKBOX_PREFIX_RE.sub("", raw_line).strip()
        if cleaned:
            lines.append(" ".join(cleaned.split()))
    return "\n".join(lines)


def compute_requirements_hash(requirements: list[dict]) -> str:
    canonical_items = []
    for item in requirements or []:
        rid = str(item.get("id") or "").strip()
        text = _normalize_req_text_for_hash(str(item.get("text") or ""))
        canonical_items.append({"id": rid, "text": text})
    payload = json.dumps(canonical_items, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def sanitize_test_runs(test_runs: list[dict]) -> list[dict]:
    """Keep only tool name, exit code, and timestamp so raw commands never leak paths or notes."""
    sanitized: list[dict] = []
    for run in test_runs or []:
        if not isinstance(run, dict):
            continue
        raw_cmd = str(run.get("command") or run.get("cmd") or "").lower()
        runner = "test_runner"
        for needle, label in _TEST_TOOL_NAMES:
            if needle in raw_cmd:
                runner = label
                break
        exit_code = run.get("exit_code")
        if not isinstance(exit_code, int):
            continue
        sanitized.append(
            {
                "runner": runner,
                "exit_code": exit_code,
                "timestamp": str(run.get("timestamp") or ""),
            }
        )
    return sanitized


def load_record(repo_path: str | Path, branch_name: str) -> Optional[dict]:
    path = _record_path(repo_path, branch_name)
    with _STORE_LOCK:
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        return data


def save_record(record: dict) -> dict:
    repo_path = canonical_repo_path(record["repo_path"])
    branch_name = str(record["branch_name"]).strip()
    record["repo_path"] = repo_path
    record["branch_name"] = branch_name
    record["updated_at"] = _now_iso()
    path = _record_path(repo_path, branch_name)
    with _STORE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, record)
    return record


def create_or_load_record(
    *,
    repo_path: str | Path,
    branch_name: str,
    task_id: Optional[str] = None,
    spec_path: Optional[str] = None,
    reviewer_runtime: Optional[str] = None,
    builder_runtime: Optional[str] = None,
) -> dict:
    canon = canonical_repo_path(repo_path)
    branch = (branch_name or "").strip()
    with _STORE_LOCK:
        existing = load_record(canon, branch)
        if existing is not None:
            if task_id and not existing.get("task_id"):
                existing["task_id"] = str(task_id)
            if spec_path and not existing.get("spec_path"):
                existing["spec_path"] = str(spec_path)
            if reviewer_runtime:
                existing["reviewer_runtime"] = reviewer_runtime
            if builder_runtime:
                existing["builder_runtime"] = builder_runtime
            existing["same_provider"] = bool(
                existing.get("reviewer_runtime")
                and existing.get("builder_runtime")
                and _provider_family(existing.get("reviewer_runtime"))
                == _provider_family(existing.get("builder_runtime"))
            )
            return save_record(existing)

        key = review_key(canon, branch)
        rev = reviewer_runtime or get_review_gate_reviewer()
        record = {
            "id": f"rev_{key}",
            "repo_path": canon,
            "branch_name": branch,
            "task_id": str(task_id) if task_id else None,
            "spec_path": str(spec_path) if spec_path else None,
            "state": "needs_you",
            "reason": None,
            "revisions_used": 0,
            "max_revisions": get_review_gate_max_revisions(),
            "reviewer_runtime": rev,
            "builder_runtime": builder_runtime,
            "same_provider": bool(
                rev
                and builder_runtime
                and _provider_family(rev) == _provider_family(builder_runtime)
            ),
            "rounds": [],
            "override": None,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        return save_record(record)


def _provider_family(runtime: Optional[str]) -> str:
    raw = (runtime or "").strip().lower()
    if "codex" in raw or "openai" in raw or "gpt" in raw:
        return "codex"
    if "gemini" in raw or "google" in raw or "antigravity" in raw:
        return "gemini"
    if "claude" in raw or "anthropic" in raw or "sonnet" in raw or "opus" in raw or "haiku" in raw:
        return "claude"
    return raw


def list_all_records() -> list[dict]:
    root = reviews_dir()
    with _STORE_LOCK:
        if not root.exists():
            return []
        records: list[dict] = []
        for path in sorted(root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("branch_name"):
                    records.append(data)
            except (OSError, json.JSONDecodeError):
                continue
        return records


def find_active_record_for_task(task_id: str) -> Optional[dict]:
    """Return an unmerged review record linked to task_id, if any."""
    norm = str(task_id or "").strip().lstrip("\u2192")
    if not norm:
        return None
    for rec in list_all_records():
        rec_tid = str(rec.get("task_id") or "").strip().lstrip("\u2192")
        if rec_tid == norm and rec.get("state") != "merged":
            return rec
    return None


def is_task_awaiting_review_merge(task_id: str) -> bool:
    if not is_review_gate_enabled():
        return False
    return find_active_record_for_task(task_id) is not None


def recover_interrupted_reviews() -> int:
    """On server startup, move any in-flight 'reviewing' records to 'needs_you'."""
    recovered = 0
    for rec in list_all_records():
        if rec.get("state") == "reviewing":
            rec["state"] = "needs_you"
            rec["reason"] = "Review was interrupted"
            save_record(rec)
            recovered += 1
    return recovered


def evaluate_review_output(
    raw_output: Any,
    expected_requirements: list[dict],
    review_dir: Optional[Path] = None,
) -> tuple[str, Optional[str], list[dict], list[dict]]:
    """Compute the review outcome strictly on the server from structured output.

    Ignores any top-level 'approved' or 'outcome' claim from the model.
    Returns ``(outcome, reason, normalized_requirements, normalized_findings)``.
    """
    if not expected_requirements:
        return "needs_you", "No requirements were found to review against.", [], []

    if not isinstance(raw_output, dict):
        return "needs_you", "Reviewer returned unreadable output.", [], []

    raw_reqs = raw_output.get("requirements")
    raw_findings = raw_output.get("findings")
    if not isinstance(raw_reqs, list):
        return "needs_you", "Reviewer output was missing the requirements list.", [], []
    if raw_findings is None:
        raw_findings = []
    if not isinstance(raw_findings, list):
        return "needs_you", "Reviewer output had an invalid findings list.", [], []

    expected_by_id = {str(r["id"]): str(r.get("text") or "") for r in expected_requirements}
    seen_by_id: dict[str, dict] = {}
    for entry in raw_reqs:
        if not isinstance(entry, dict):
            return "needs_you", "Reviewer returned a malformed requirement entry.", [], []
        rid = str(entry.get("id") or "").strip()
        result = str(entry.get("result") or "").strip().lower()
        evidence = str(entry.get("evidence") or "").strip()
        if rid not in expected_by_id:
            continue
        if result not in VALID_REQ_RESULTS:
            return "needs_you", f"Reviewer returned an invalid result for {rid}.", [], []
        if review_dir is not None and evidence:
            match = _LINE_EVIDENCE_RE.match(evidence)
            if match:
                cited_rel = match.group(1).lstrip("./")
                cited_path = (review_dir / cited_rel).resolve()
                try:
                    cited_path.relative_to(review_dir.resolve())
                except ValueError:
                    return (
                        "needs_you",
                        f"Reviewer cited a path outside the reviewed code for {rid}.",
                        [],
                        [],
                    )
                if not cited_path.exists():
                    return (
                        "needs_you",
                        f"Reviewer cited missing file '{cited_rel}' for {rid}.",
                        [],
                        [],
                    )
        seen_by_id[rid] = {
            "id": rid,
            "text": expected_by_id[rid],
            "result": result,
            "evidence": evidence,
        }

    missing_ids = [rid for rid in expected_by_id if rid not in seen_by_id]
    if missing_ids:
        return (
            "needs_you",
            f"Reviewer output was missing requirements: {', '.join(missing_ids)}.",
            [],
            [],
        )

    normalized_reqs = [seen_by_id[str(r["id"])] for r in expected_requirements]
    normalized_findings: list[dict] = []
    for f in raw_findings:
        if not isinstance(f, dict):
            return "needs_you", "Reviewer returned a malformed finding entry.", [], []
        msg = str(f.get("message") or "").strip()
        if not msg:
            continue
        line_val = f.get("line")
        if line_val is not None and not isinstance(line_val, int):
            try:
                line_val = int(line_val)
            except (TypeError, ValueError):
                line_val = None
        normalized_findings.append(
            {
                "blocking": bool(f.get("blocking", False)),
                "file": str(f.get("file") or "").strip(),
                "line": line_val,
                "message": msg,
            }
        )

    has_not_met = any(r["result"] == "not_met" for r in normalized_reqs)
    has_blocking = any(f["blocking"] for f in normalized_findings)
    has_cannot_tell = any(r["result"] == "cannot_tell" for r in normalized_reqs)

    if has_not_met or has_blocking:
        return "changes_needed", None, normalized_reqs, normalized_findings
    if has_cannot_tell:
        return (
            "needs_you",
            "Reviewer could not confirm every requirement from code alone.",
            normalized_reqs,
            normalized_findings,
        )
    return "approved", None, normalized_reqs, normalized_findings


def confirm_requirement(
    *,
    repo_path: str | Path,
    branch_name: str,
    head_sha: str,
    requirements_hash: str,
    round_index: int,
    requirement_id: str,
    note: str,
    actor: str = "local UI request",
) -> dict:
    """Record per-requirement human sign-off for a single 'cannot_tell' requirement.

    Strictly pinned to (state == 'needs_you', round_index, head_sha, requirements_hash)
    under _STORE_LOCK, and refuses rounds that still have any 'not_met' requirement
    or blocking finding. Promotes the round and record to 'approved' once every
    requirement is met or human-confirmed for this exact commit.
    """
    clean_note = (note or "").strip()
    if not clean_note:
        raise ValueError("Please enter a short note explaining how you verified this requirement.")

    canon = canonical_repo_path(repo_path)
    branch = (branch_name or "").strip()
    with _STORE_LOCK:
        rec = load_record(canon, branch)
        if rec is None:
            raise LookupError("No review record found for this branch.")
        if rec.get("state") != "needs_you":
            raise PermissionError(
                f"Cannot confirm a requirement while review state is '{rec.get('state')}'."
            )
        rounds = rec.get("rounds") or []
        if not rounds or round_index != len(rounds) - 1:
            raise PermissionError("Review has moved to a newer round. Refresh before confirming.")

        latest_round = rounds[-1]
        if latest_round.get("head_sha") != head_sha:
            raise PermissionError("Commit SHA does not match the latest reviewed commit.")
        if latest_round.get("requirements_hash") != requirements_hash:
            raise PermissionError("Requirements changed since this review round.")

        current_branch_sha = _git_output(Path(canon), "rev-parse", "--verify", f"refs/heads/{branch}")
        if not current_branch_sha or current_branch_sha != head_sha:
            raise PermissionError("A newer commit was added to this branch. Run review again.")

        reqs = latest_round.get("requirements") or []
        findings = latest_round.get("findings") or []
        if any(r.get("result") == "not_met" for r in reqs):
            raise PermissionError(
                "Cannot confirm individual items while another requirement is Not met."
            )
        if any(bool(f.get("blocking")) for f in findings):
            raise PermissionError(
                "Cannot confirm individual items while blocking findings remain."
            )

        target_req = None
        for r in reqs:
            if str(r.get("id")) == str(requirement_id):
                target_req = r
                break
        if target_req is None:
            raise LookupError(f"Requirement '{requirement_id}' was not found in this review round.")
        if target_req.get("result") != "cannot_tell":
            raise PermissionError(
                f"Only 'Could not tell' requirements can be confirmed (got '{target_req.get('result')}')."
            )

        target_req["human_confirmation"] = {
            "confirmed_by": (actor or "local UI request").strip(),
            "confirmed_at": _now_iso(),
            "note": clean_note,
            "head_sha": head_sha,
        }

        all_satisfied = all(
            r.get("result") == "met"
            or (
                r.get("result") == "cannot_tell"
                and isinstance(r.get("human_confirmation"), dict)
                and r["human_confirmation"].get("head_sha") == head_sha
            )
            for r in reqs
        )
        if all_satisfied:
            latest_round["outcome"] = "approved"
            latest_round["reason"] = None
            rec["state"] = "approved"
            rec["reason"] = None

        return save_record(rec)


def carry_forward_confirmations(
    previous_rounds: list[dict],
    new_requirements: list[dict],
    head_sha: str,
    requirements_hash: str,
) -> list[dict]:
    """Carry forward valid human confirmations on reruns of the exact same commit + requirements."""
    if not previous_rounds:
        return new_requirements
    prev = previous_rounds[-1]
    if prev.get("head_sha") != head_sha or prev.get("requirements_hash") != requirements_hash:
        return new_requirements
    prev_conf_by_id: dict[str, dict] = {}
    for r in prev.get("requirements") or []:
        hc = r.get("human_confirmation")
        if isinstance(hc, dict) and hc.get("head_sha") == head_sha:
            prev_conf_by_id[str(r.get("id"))] = hc
    for r in new_requirements:
        if r.get("result") == "cannot_tell" and str(r.get("id")) in prev_conf_by_id:
            r["human_confirmation"] = prev_conf_by_id[str(r.get("id"))]
    return new_requirements


def record_override(
    *,
    repo_path: str | Path,
    branch_name: str,
    head_sha: str,
    reason: str,
    actor: str = "local request",
    task_id: Optional[str] = None,
    spec_path: Optional[str] = None,
) -> dict:
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("A non-empty reason is required to override the review gate.")
    rec = create_or_load_record(
        repo_path=repo_path,
        branch_name=branch_name,
        task_id=task_id,
        spec_path=spec_path,
    )
    rec["override"] = {
        "head_sha": head_sha.strip(),
        "reason": clean_reason,
        "actor": (actor or "local request").strip(),
        "created_at": _now_iso(),
    }
    return save_record(rec)


def mark_record_merged(repo_path: str | Path, branch_name: str, merged_sha: str) -> Optional[dict]:
    rec = load_record(repo_path, branch_name)
    if rec is None:
        return None
    rec["state"] = "merged"
    rec["merged_sha"] = merged_sha
    rec["merged_at"] = _now_iso()
    return save_record(rec)


def _git_output(cwd: Path, *args: str) -> Optional[str]:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return None
    if res.returncode != 0:
        return None
    return res.stdout.strip()


def worktree_has_uncommitted_changes(worktree_path: Optional[Path]) -> bool:
    if worktree_path is None:
        return False
    if not worktree_path.exists():
        # A recorded worktree that disappeared cannot be verified clean.
        return True
    out = _git_output(worktree_path, "status", "--porcelain")
    if out is None:
        return True
    for raw_line in out.splitlines():
        if not raw_line.strip():
            continue
        # Ignore ostk runtime metadata under .ostk/ (not project code).
        path_part = raw_line[3:].strip() if len(raw_line) >= 4 else raw_line.strip()
        if path_part == ".ostk" or path_part.startswith(".ostk/"):
            continue
        return True
    return False


def _main_touched_overlapping_files(
    repo_root: Path,
    merge_base_sha: str,
    head_sha: str,
    target_branch: str,
) -> Optional[list[str]]:
    if not merge_base_sha or not head_sha:
        return []
    target_head = _git_output(repo_root, "rev-parse", "--verify", f"refs/heads/{target_branch}")
    if not target_head:
        return None
    if target_head == merge_base_sha:
        return []
    branch_files_raw = _git_output(repo_root, "diff", "--name-only", f"{merge_base_sha}..{head_sha}")
    main_files_raw = _git_output(repo_root, "diff", "--name-only", f"{merge_base_sha}..{target_head}")
    if branch_files_raw is None or main_files_raw is None:
        return None
    branch_files = {f.strip() for f in branch_files_raw.splitlines() if f.strip()}
    main_files = {f.strip() for f in main_files_raw.splitlines() if f.strip()}
    return sorted(branch_files & main_files)


def check_merge_allowed(
    *,
    repo_root: Path,
    branch_name: str,
    worktree_path: Optional[Path] = None,
    task_id: Optional[str] = None,
    base_sha: Optional[str] = None,
    target_branch: str = "main",
    current_requirements_hash: Optional[str] = None,
    gate_enabled: Optional[bool] = None,
) -> MergeGateDecision:
    """Single source of truth for whether a branch is allowed to merge."""
    enabled = is_review_gate_enabled() if gate_enabled is None else bool(gate_enabled)
    if not enabled:
        return MergeGateDecision(allowed=True, reason="Review gate is off.")

    repo = Path(canonical_repo_path(repo_root))
    branch = (branch_name or "").strip()
    if not branch:
        return MergeGateDecision(allowed=False, reason="No branch recorded to merge.")

    head_sha = _git_output(repo, "rev-parse", "--verify", f"refs/heads/{branch}")
    if not head_sha:
        return MergeGateDecision(allowed=False, reason=f"Branch '{branch}' was not found.")

    if worktree_has_uncommitted_changes(worktree_path):
        return MergeGateDecision(
            allowed=False,
            reason="Worktree has uncommitted changes. Commit or clean them before merging.",
        )

    # Always require a verified receipt when the gate is on.
    from services.git_receipts import verify_task_receipt

    receipt = verify_task_receipt(
        repo_root=repo,
        worktree_path=worktree_path,
        branch_name=branch,
        base_sha=base_sha,
        task_id=task_id,
    )
    if not receipt.verified:
        missing = "; ".join(receipt.missing_reasons) if receipt.missing_reasons else "Receipt is not verified."
        return MergeGateDecision(
            allowed=False,
            reason=f"Receipt is not verified: {missing}",
        )

    rec = load_record(repo, branch)
    if rec is None:
        return MergeGateDecision(
            allowed=False,
            reason="This branch has not been reviewed yet. Run review or record a Merge anyway reason.",
        )

    # Recorded override unlocks the review verdict for this exact commit only.
    override = rec.get("override")
    if isinstance(override, dict) and override.get("head_sha") == head_sha and (override.get("reason") or "").strip():
        return MergeGateDecision(
            allowed=True,
            reason=f"Merge allowed by recorded override: {override['reason']}",
            expected_sha=head_sha,
            record=rec,
            via_override=True,
        )

    if rec.get("state") != "approved":
        state = rec.get("state") or "needs_you"
        detail = rec.get("reason")
        if state == "reviewing":
            msg = "Independent review is still running."
        elif state == "revising":
            msg = "Changes were requested and the builder is revising."
        elif detail:
            msg = f"Review did not approve this commit: {detail}"
        else:
            msg = "This commit is not approved for merge yet."
        return MergeGateDecision(allowed=False, reason=msg, record=rec)

    rounds = rec.get("rounds") or []
    latest_round = rounds[-1] if rounds else None
    if not isinstance(latest_round, dict) or latest_round.get("outcome") != "approved":
        return MergeGateDecision(
            allowed=False,
            reason="No approved review round exists for this branch.",
            record=rec,
        )

    if latest_round.get("head_sha") != head_sha:
        return MergeGateDecision(
            allowed=False,
            reason="A new commit was added after approval. Run review again before merging.",
            record=rec,
        )

    if (
        current_requirements_hash
        and latest_round.get("requirements_hash")
        and latest_round.get("requirements_hash") != current_requirements_hash
    ):
        return MergeGateDecision(
            allowed=False,
            reason="The requirements changed after approval. Run review again before merging.",
            record=rec,
        )

    merge_base_sha = str(latest_round.get("merge_base_sha") or "")
    overlapping = _main_touched_overlapping_files(repo, merge_base_sha, head_sha, target_branch)
    if overlapping is None:
        return MergeGateDecision(
            allowed=False,
            reason=f"Could not verify whether '{target_branch}' changed overlapping files since review.",
            record=rec,
        )
    if overlapping:
        preview = ", ".join(overlapping[:5])
        return MergeGateDecision(
            allowed=False,
            reason=f"Target branch '{target_branch}' changed overlapping files since review ({preview}). Rebase or run review again.",
            record=rec,
        )

    return MergeGateDecision(
        allowed=True,
        reason="Approved for merge.",
        expected_sha=head_sha,
        record=rec,
    )


def extract_requirements_for_review(
    *,
    spec_path: Optional[str] = None,
    task_id: Optional[str] = None,
    task_title: Optional[str] = None,
    task_description: Optional[str] = None,
    repo_root: Optional[Path] = None,
) -> list[dict]:
    """Extract structured requirements for the reviewer.

    Scopes to the task when building a single task of a multi-task spec, and
    includes USER FEEDBACK and DECISION sections labeled as superseding earlier text.
    """
    requirements: list[dict] = []
    idx = 1

    def _add(text: str) -> None:
        nonlocal idx
        cleaned = (text or "").strip()
        if cleaned:
            requirements.append({"id": f"R{idx}", "text": cleaned})
            idx += 1

    spec_text = ""
    if spec_path:
        raw_p = Path(os.path.expanduser(spec_path))
        if not raw_p.is_absolute() and repo_root is not None:
            raw_p = repo_root / raw_p
        if raw_p.exists() and raw_p.is_file():
            try:
                spec_text = raw_p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                spec_text = ""

    # Check if this spec has multiple linked tasks; if so and we have a task_title/description,
    # scope requirements to this task + superseding USER FEEDBACK / DECISION sections.
    multi_task_spec = False
    if spec_text:
        m_tasks = re.search(r"^tasks:\s*\[([^\]]*)\]", spec_text, flags=re.MULTILINE)
        if m_tasks:
            items = [x.strip() for x in m_tasks.group(1).split(",") if x.strip()]
            if len(items) > 1:
                multi_task_spec = True

    if multi_task_spec and (task_title or task_description):
        if task_title:
            _add(f"Task requirement: {task_title}")
        if task_description:
            for line in task_description.splitlines():
                stripped = line.strip()
                if stripped.startswith(("- [ ]", "- [x]", "- [X]", "- ", "* ")):
                    _add(_CHECKBOX_PREFIX_RE.sub("", stripped).lstrip("-* ").strip())
            if idx == 2 and task_description.strip():
                _add(task_description.strip())
    elif spec_text:
        ac_lines = _extract_acceptance_criteria_lines(spec_text)
        for line in ac_lines:
            _add(line)

    # Always append USER FEEDBACK and DECISION sections as superseding requirements.
    if spec_text:
        for heading in ("USER FEEDBACK", "DECISION"):
            section = _extract_markdown_section(spec_text, heading)
            if section and not section.lower().startswith("_not decided yet"):
                _add(f"SUPERSEDING {heading} (replaces earlier text): {section}")

    # Fallback to task title/description if no spec criteria were found.
    if not requirements:
        if task_title:
            _add(task_title)
        if task_description:
            for line in task_description.splitlines():
                stripped = line.strip()
                if stripped.startswith(("- [ ]", "- [x]", "- [X]")):
                    _add(_CHECKBOX_PREFIX_RE.sub("", stripped).strip())
            if len(requirements) <= 1 and task_description.strip():
                _add(task_description.strip())

    return requirements


def _extract_acceptance_criteria_lines(markdown_text: str) -> list[str]:
    section = _extract_markdown_section(markdown_text, "Acceptance criteria")
    if not section:
        return []
    out: list[str] = []
    for line in section.splitlines():
        stripped = line.strip()
        if stripped.startswith(("- [ ]", "- [x]", "- [X]", "- ", "* ")):
            cleaned = _CHECKBOX_PREFIX_RE.sub("", stripped).lstrip("-* ").strip()
            if cleaned:
                out.append(cleaned)
    return out


def _extract_markdown_section(markdown_text: str, heading_title: str) -> str:
    pattern = re.compile(
        rf"^##\s+{re.escape(heading_title)}\s*$",
        flags=re.IGNORECASE | re.MULTILINE,
    )
    match = pattern.search(markdown_text)
    if not match:
        return ""
    rest = markdown_text[match.end():]
    next_heading = re.search(r"^##\s+", rest, flags=re.MULTILINE)
    body = rest[: next_heading.start()] if next_heading else rest
    return body.strip()
