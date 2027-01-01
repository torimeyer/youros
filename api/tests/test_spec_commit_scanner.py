"""Tests for services.spec_commit_scanner (→1427, Phase 3)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

def _make_commits(*messages: str) -> list[dict]:
    """Build a list of fake commit dicts."""
    return [
        {"hash": f"abc{i:03d}", "author": "Test User", "message": msg}
        for i, msg in enumerate(messages)
    ]


# ---------------------------------------------------------------------------
# _get_slug_map
# ---------------------------------------------------------------------------

def test_get_slug_map_returns_empty_when_dir_missing(tmp_path):
    from services.spec_commit_scanner import _get_slug_map

    result = _get_slug_map(specs_dir=tmp_path / "nonexistent")
    assert result == {}


def test_get_slug_map_returns_stems(tmp_path):
    from services.spec_commit_scanner import _get_slug_map

    (tmp_path / "spec-auto-status.md").touch()
    (tmp_path / "gemini-cli-integration.md").touch()

    result = _get_slug_map(specs_dir=tmp_path)
    assert "spec-auto-status" in result
    assert "gemini-cli-integration" in result
    assert all(v.endswith(".md") for v in result.values())


# ---------------------------------------------------------------------------
# _slugs_in_message
# ---------------------------------------------------------------------------

def test_slugs_in_message_whole_word_match():
    from services.spec_commit_scanner import _slugs_in_message

    slug_map = {"spec-auto-status": "/x/spec-auto-status.md"}
    assert _slugs_in_message("feat(spec-auto-status): add phase 3", slug_map) == ["/x/spec-auto-status.md"]


def test_slugs_in_message_case_insensitive():
    from services.spec_commit_scanner import _slugs_in_message

    slug_map = {"my-feature": "/x/my-feature.md"}
    assert _slugs_in_message("feat(My-Feature): something", slug_map) == ["/x/my-feature.md"]


def test_slugs_in_message_no_partial_match():
    from services.spec_commit_scanner import _slugs_in_message

    slug_map = {"feat": "/x/feat.md"}
    # "feature" contains "feat" but not as a whole word
    assert _slugs_in_message("add new feature here", slug_map) == []


def test_slugs_in_message_no_match():
    from services.spec_commit_scanner import _slugs_in_message

    slug_map = {"spec-auto-status": "/x/spec-auto-status.md"}
    assert _slugs_in_message("chore: unrelated commit", slug_map) == []


# ---------------------------------------------------------------------------
# _task_ids_in_message
# ---------------------------------------------------------------------------

def test_task_ids_in_message_arrow_unicode():
    from services.spec_commit_scanner import _task_ids_in_message

    assert _task_ids_in_message("feat(→1427): add watcher") == ["1427"]


def test_task_ids_in_message_arrow_ascii():
    from services.spec_commit_scanner import _task_ids_in_message

    assert _task_ids_in_message("fix(->273): something") == ["273"]


def test_task_ids_in_message_multiple():
    from services.spec_commit_scanner import _task_ids_in_message

    ids = _task_ids_in_message("feat(→1427, →1555): two needles")
    assert "1427" in ids
    assert "1555" in ids


def test_task_ids_in_message_no_match():
    from services.spec_commit_scanner import _task_ids_in_message

    assert _task_ids_in_message("chore: no task references") == []


# ---------------------------------------------------------------------------
# scan_and_claim: slug matching
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_scan_and_claim_records_claim_for_slug_match(tmp_path):
    """A commit mentioning a spec slug should trigger a passive claim."""
    from services import spec_commit_scanner as scs

    spec_file = tmp_path / "spec-auto-status.md"
    spec_file.write_text("---\ntitle: test\n---\n")

    commits = _make_commits("feat(spec-auto-status): implement phase 3")
    seen: set[str] = set()
    claims_recorded: list[tuple] = []

    async def _fake_record(spec_path: str, author: str) -> None:
        claims_recorded.append((spec_path, author))

    with (
        patch.object(scs, "_recent_commits", return_value=commits),
        patch.object(scs, "_record_passive_claim", side_effect=_fake_record),
    ):
        result = await scs.scan_and_claim(
            repo_path=tmp_path,
            specs_dir=tmp_path,
            seen_commits=seen,
        )

    assert result["commits_scanned"] == 1
    assert result["claims_recorded"] == 1
    assert any("spec-auto-status" in sp for sp, _ in claims_recorded)


@pytest.mark.asyncio
async def test_scan_and_claim_skips_unrelated_commits(tmp_path):
    """A commit with no spec slug or task ID should not trigger a claim."""
    from services import spec_commit_scanner as scs

    (tmp_path / "spec-auto-status.md").touch()
    commits = _make_commits("chore: update readme")
    seen: set[str] = set()
    claims_recorded: list = []

    with (
        patch.object(scs, "_recent_commits", return_value=commits),
        patch.object(scs, "_record_passive_claim", side_effect=lambda *a: claims_recorded.append(a)),
    ):
        result = await scs.scan_and_claim(
            repo_path=tmp_path,
            specs_dir=tmp_path,
            seen_commits=seen,
        )

    assert result["claims_recorded"] == 0
    assert not claims_recorded


@pytest.mark.asyncio
async def test_scan_and_claim_deduplicates_seen_commits(tmp_path):
    """Commits already in seen_commits set must not be processed again."""
    from services import spec_commit_scanner as scs

    (tmp_path / "myfeature.md").touch()
    commits = _make_commits("feat(myfeature): something")
    already_seen = {commits[0]["hash"]}
    claims_recorded: list = []

    with (
        patch.object(scs, "_recent_commits", return_value=commits),
        patch.object(scs, "_record_passive_claim", side_effect=lambda *a: claims_recorded.append(a)),
    ):
        result = await scs.scan_and_claim(
            repo_path=tmp_path,
            specs_dir=tmp_path,
            seen_commits=already_seen,
        )

    assert result["commits_scanned"] == 0
    assert result["claims_recorded"] == 0


@pytest.mark.asyncio
async def test_scan_and_claim_task_id_match(tmp_path):
    """A commit with →NNNN matching a spec in _spec_task_origin triggers a claim."""
    from services import spec_commit_scanner as scs

    commits = _make_commits("fix(→1427): something")
    seen: set[str] = set()
    claims_recorded: list = []

    fake_origin = {"1427": "/abs/path/spec-auto-status.md"}

    with (
        patch.object(scs, "_recent_commits", return_value=commits),
        patch.object(scs, "_spec_path_for_task", side_effect=lambda tid: fake_origin.get(tid)),
        patch.object(scs, "_record_passive_claim", side_effect=lambda *a: claims_recorded.append(a)),
    ):
        result = await scs.scan_and_claim(
            repo_path=tmp_path,
            specs_dir=tmp_path,  # empty dir, no slug matches
            seen_commits=seen,
        )

    assert result["claims_recorded"] == 1
    assert claims_recorded[0][0] == "/abs/path/spec-auto-status.md"


@pytest.mark.asyncio
async def test_scan_and_claim_no_double_claim_when_slug_and_task_match_same_spec(tmp_path):
    """If both a slug match and a task ID match point to the same spec, claim once."""
    from services import spec_commit_scanner as scs

    spec_file = tmp_path / "myspec.md"
    spec_file.write_text("---\ntitle: test\n---\n")
    abs_path = str(spec_file.resolve())

    commits = _make_commits("feat(myspec →1234): implement")
    seen: set[str] = set()
    claims_recorded: list = []

    with (
        patch.object(scs, "_recent_commits", return_value=commits),
        patch.object(scs, "_spec_path_for_task", return_value=abs_path),
        patch.object(scs, "_record_passive_claim", side_effect=lambda *a: claims_recorded.append(a)),
    ):
        result = await scs.scan_and_claim(
            repo_path=tmp_path,
            specs_dir=tmp_path,
            seen_commits=seen,
        )

    # Should claim exactly once, not twice
    assert result["claims_recorded"] == 1
    assert len(claims_recorded) == 1


# ---------------------------------------------------------------------------
# Phase 3A: Multi-repo, full-body parsing, checkpoints, scoping, and policy
# ---------------------------------------------------------------------------

import json
import os
import subprocess
import time


def _git(repo: Path, *args: str, env_extra: Optional[dict[str, str]] = None) -> str:
    env = os.environ.copy()
    env.setdefault("GIT_AUTHOR_NAME", "Test Dev")
    env.setdefault("GIT_AUTHOR_EMAIL", "dev@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test Dev")
    env.setdefault("GIT_COMMITTER_EMAIL", "dev@example.com")
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(path: Path, initial_branch: str = "main") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", initial_branch)
    _git(path, "config", "user.name", "Test Dev")
    _git(path, "config", "user.email", "dev@example.com")
    return path


def _commit_file(
    repo: Path,
    filename: str,
    content: str,
    message: str,
    *,
    commit_date: Optional[str] = None,
) -> str:
    target = repo / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", filename)
    env_extra = None
    if commit_date:
        env_extra = {
            "GIT_AUTHOR_DATE": commit_date,
            "GIT_COMMITTER_DATE": commit_date,
        }
    _git(repo, "commit", "-m", message, env_extra=env_extra)
    return _git(repo, "rev-parse", "HEAD")


def _write_spec(
    specs_dir: Path,
    filename: str,
    *,
    spec_id: Optional[str] = None,
    status: str = "in-progress",
    repo_path: Optional[Path] = None,
    project_id: Optional[str] = None,
    target_branch: Optional[str] = None,
    promoted_at: Optional[str] = None,
    created_at: Optional[str] = None,
) -> Path:
    specs_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"title: {filename}", f"status: {status}"]
    if spec_id is not None:
        lines.append(f"spec_id: {spec_id}")
    if project_id is not None:
        lines.append(f"project_id: {project_id}")
    if repo_path is not None:
        lines.append(f"repo_path: {repo_path}")
    if target_branch is not None:
        lines.append(f"target_branch: {target_branch}")
    if promoted_at is not None:
        lines.append(f"promoted_at: {promoted_at}")
    if created_at is not None:
        lines.append(f"created_at: {created_at}")
    lines.extend(["---", "", "# Spec body", ""])
    p = specs_dir / filename
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def test_spec_id_and_closes_regex_rules():
    from services.spec_commit_scanner import CLOSES_SPEC_RE, SPEC_ID_REF_RE

    assert [m.group(1).upper() for m in SPEC_ID_REF_RE.finditer("Work on S029 and s1042")] == [
        "S029",
        "S1042",
    ]
    # Short tokens like S1 or S2 must NOT trigger false positives
    assert SPEC_ID_REF_RE.findall("stage S1 and S2 or S12 or S123456 or XS029") == []

    assert [m.group(1).upper() for m in CLOSES_SPEC_RE.finditer("feat: done\n\nCloses S029")] == [
        "S029"
    ]
    assert [m.group(1).upper() for m in CLOSES_SPEC_RE.finditer("closes s001")] == ["S001"]
    # Never match Ships or Completes
    assert CLOSES_SPEC_RE.findall("Ships S029\nCompletes S030\nFixes S031\nCloses S1") == []


def test_recent_commits_captures_multiline_body_pipes_and_timestamp(tmp_path):
    from services.spec_commit_scanner import _recent_commits

    repo = _init_git_repo(tmp_path / "repo")
    sha = _commit_file(
        repo,
        "a.txt",
        "hello",
        "feat: handle A | B | C\n\nDetailed body with | pipes.\nCloses S029\n",
        commit_date="2026-06-15T14:30:00Z",
    )

    commits = _recent_commits(repo, n=5)
    assert len(commits) == 1
    c = commits[0]
    assert c["hash"] == sha
    assert len(c["hash"]) == 40
    assert c["author"] == "Test Dev"
    assert c["committed_at"].startswith("2026-06-15T14:30:00")
    assert "feat: handle A | B | C" in c["message"]
    assert "Detailed body with | pipes." in c["message"]
    assert "Closes S029" in c["message"]
    assert not c["message"].endswith("\n")


@pytest.mark.asyncio
async def test_scan_all_repos_enforces_canonical_repo_scoping_and_worktrees(tmp_path):
    from services import spec_commit_scanner as scs
    from services.repo_identity import resolve_repo_identity
    from services.spec_mutations import read_frontmatter_value
    from services.spec_receipts import list_receipts

    repo_a = _init_git_repo(tmp_path / "repo-a")
    repo_b = _init_git_repo(tmp_path / "repo-b")
    _commit_file(repo_a, "init.txt", "a", "init a", commit_date="2026-06-10T10:00:00Z")
    _commit_file(repo_b, "init.txt", "b", "init b", commit_date="2026-06-10T10:00:00Z")

    # Add a linked git worktree for repo_a on a feature branch
    wt_a = tmp_path / "repo-a-wt"
    _git(repo_a, "worktree", "add", "-b", "feat/s029", str(wt_a))

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    spec_a = _write_spec(
        specs_dir,
        "feature-a.md",
        spec_id="S029",
        status="in-progress",
        repo_path=wt_a,  # linked via worktree path; must resolve to repo_a canonical project_id
        promoted_at="2026-06-10T11:00:00Z",
    )

    # First tick establishes baseline for repo_a (deduped with wt_a) and repo_b
    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        res1 = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo_a, wt_a, repo_b],
            establish_baseline=True,
            locks_dir=locks_dir,
        )
    assert res1["repos_scanned"] == 2  # wt_a collapsed into repo_a

    # Commit "Closes S029" in Repo B on main: must NOT touch spec_a
    _commit_file(
        repo_b,
        "wrong.txt",
        "x",
        "feat: unrelated\n\nCloses S029",
        commit_date="2026-06-11T10:00:00Z",
    )
    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo_a, wt_a, repo_b],
            establish_baseline=True,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
    assert read_frontmatter_value(spec_a.read_text(), "status") == "in-progress"
    assert list_receipts("S029", receipts_dir=receipts_dir) == []

    # Now commit "Closes S029" inside repo_a's worktree on feat/s029
    wt_sha = _commit_file(
        wt_a,
        "work.txt",
        "impl",
        "feat: build feature\n\nCloses S029",
        commit_date="2026-06-11T12:00:00Z",
    )
    with patch.object(scs, "_record_passive_claim", AsyncMock()) as mock_claim:
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo_a, wt_a, repo_b],
            establish_baseline=True,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )

    # Non-target branch: receipt recorded as implementation_reported, NOT complete
    assert read_frontmatter_value(spec_a.read_text(), "status") == "in-progress"
    receipts = list_receipts("S029", receipts_dir=receipts_dir)
    assert len(receipts) == 1
    assert receipts[0]["evidence_source"] == "git_detected"
    assert receipts[0]["delivery_event"] == "implementation_reported"
    assert receipts[0]["commit_sha"] == wt_sha
    assert receipts[0]["branch"] == "feat/s029"
    assert receipts[0]["project_id"] == resolve_repo_identity(repo_a).project_id
    assert mock_claim.await_count >= 1


@pytest.mark.asyncio
async def test_scan_all_repos_ignores_unlinked_archived_completed_and_duplicate_specs(tmp_path):
    from services import spec_commit_scanner as scs
    from services.spec_mutations import read_frontmatter_value
    from services.spec_receipts import list_receipts

    repo = _init_git_repo(tmp_path / "repo")
    _commit_file(repo, "init.txt", "init", "init", commit_date="2026-06-10T10:00:00Z")

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    # Unlinked spec (no project_id, no repo_path)
    unlinked = _write_spec(
        specs_dir,
        "unlinked.md",
        spec_id="S030",
        status="in-progress",
        promoted_at="2026-06-10T11:00:00Z",
    )
    # Archived spec
    archived = _write_spec(
        specs_dir / "archive",
        "archived.md",
        spec_id="S031",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T11:00:00Z",
    )
    # Already verified/complete spec
    verified = _write_spec(
        specs_dir,
        "already-verified.md",
        spec_id="S032",
        status="verified",
        repo_path=repo,
        promoted_at="2026-06-10T11:00:00Z",
    )
    # Duplicate spec_id S033 across two active specs
    dup1 = _write_spec(
        specs_dir,
        "dup-one.md",
        spec_id="S033",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T11:00:00Z",
    )
    dup2 = _write_spec(
        specs_dir,
        "dup-two.md",
        spec_id="S033",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T11:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )

    _commit_file(
        repo,
        "all.txt",
        "x",
        "feat: test guards\n\nCloses S030\nCloses S031\nCloses S032\nCloses S033",
        commit_date="2026-06-11T12:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        res = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )

    assert res["specs_completed"] == 0
    assert read_frontmatter_value(unlinked.read_text(), "status") == "in-progress"
    assert read_frontmatter_value(archived.read_text(), "status") == "in-progress"
    assert read_frontmatter_value(verified.read_text(), "status") == "verified"
    assert read_frontmatter_value(dup1.read_text(), "status") == "in-progress"
    assert read_frontmatter_value(dup2.read_text(), "status") == "in-progress"
    for sid in ("S030", "S031", "S032", "S033"):
        assert list_receipts(sid, receipts_dir=receipts_dir) == []


@pytest.mark.asyncio
async def test_scan_all_repos_timestamp_guard_and_baseline(tmp_path):
    from services import spec_commit_scanner as scs
    from services.spec_mutations import read_frontmatter_value
    from services.spec_receipts import list_receipts

    repo = _init_git_repo(tmp_path / "repo")
    # Historical commit BEFORE first scan (baseline must not retroactively complete S034)
    _commit_file(
        repo,
        "hist.txt",
        "old",
        "feat: historical\n\nCloses S034",
        commit_date="2026-06-20T10:00:00Z",
    )

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    spec = _write_spec(
        specs_dir,
        "guarded.md",
        spec_id="S034",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-15T12:00:00Z",
    )

    # Tick 1: baseline only
    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
    assert read_frontmatter_value(spec.read_text(), "status") == "in-progress"
    assert list_receipts("S034", receipts_dir=receipts_dir) == []

    # Backdated commit strictly older than promoted_at must be ignored
    _commit_file(
        repo,
        "backdated.txt",
        "old2",
        "feat: backdated\n\nCloses S034",
        commit_date="2026-06-14T12:00:00Z",
    )
    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
    assert read_frontmatter_value(spec.read_text(), "status") == "in-progress"
    assert list_receipts("S034", receipts_dir=receipts_dir) == []

    # Fresh commit newer than promoted_at completes S034
    _commit_file(
        repo,
        "fresh.txt",
        "new",
        "feat: real delivery\n\nCloses S034",
        commit_date="2026-06-15T13:00:00Z",
    )
    notified: list[str] = []
    with (
        patch.object(scs, "_record_passive_claim", AsyncMock()),
        patch.object(scs, "_schedule_completion_notification", side_effect=lambda p: notified.append(p)),
    ):
        res = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
    assert res["specs_completed"] == 1
    text = spec.read_text()
    assert read_frontmatter_value(text, "status") == "complete"
    assert read_frontmatter_value(text, "closed_at") != ""
    assert len(notified) == 1
    assert notified[0] == str(spec.resolve())


@pytest.mark.asyncio
async def test_scan_all_repos_catches_over_10_commits_across_ticks_with_persistent_checkpoints(tmp_path):
    from services import spec_commit_scanner as scs
    from services.spec_mutations import read_frontmatter_value
    from services.spec_receipts import list_receipts

    repo = _init_git_repo(tmp_path / "repo")
    _commit_file(repo, "f0.txt", "0", "init", commit_date="2026-06-10T10:00:00Z")

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    spec = _write_spec(
        specs_dir,
        "batched.md",
        spec_id="S036",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T10:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            max_commits_per_ref=5,
            locks_dir=locks_dir,
        )

    # Create 14 commits after baseline: #2 mentions S036, #13 closes S036
    shas: list[str] = []
    for idx in range(1, 15):
        if idx == 2:
            msg = "wip: progress on S036"
        elif idx == 13:
            msg = "feat: finish work\n\nCloses S036"
        else:
            msg = f"chore: step {idx}"
        shas.append(
            _commit_file(
                repo,
                f"f{idx}.txt",
                str(idx),
                msg,
                commit_date=f"2026-06-11T10:{idx:02d}:00Z",
            )
        )

    with (
        patch.object(scs, "_record_passive_claim", AsyncMock()),
        patch.object(scs, "_schedule_completion_notification"),
    ):
        # Tick 1: commits 1..5 -> sees progress on S036 (#2)
        r1 = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            max_commits_per_ref=5,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
        assert r1["commits_scanned"] == 5
        assert read_frontmatter_value(spec.read_text(), "status") == "in-progress"
        assert [r["delivery_event"] for r in list_receipts("S036", receipts_dir=receipts_dir)] == [
            "progress"
        ]

        # Tick 2: commits 6..10
        r2 = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            max_commits_per_ref=5,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
        assert r2["commits_scanned"] == 5
        assert read_frontmatter_value(spec.read_text(), "status") == "in-progress"

        # Tick 3: commits 11..14 -> sees Closes S036 (#13)
        r3 = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            max_commits_per_ref=5,
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
        assert r3["commits_scanned"] == 4
        assert r3["specs_completed"] == 1
        assert read_frontmatter_value(spec.read_text(), "status") == "complete"
        events = [r["delivery_event"] for r in list_receipts("S036", receipts_dir=receipts_dir)]
        assert events == ["progress", "merged"]

    # Checkpoint persisted to disk at final SHA
    saved = json.loads(checkpoints_path.read_text())
    canonical_key = str(repo.resolve())
    assert saved["repos"][canonical_key]["refs"]["main"]["sha"] == shas[-1]


@pytest.mark.asyncio
async def test_scan_all_repos_recovers_after_rebase_or_force_push(tmp_path):
    from services import spec_commit_scanner as scs
    from services.spec_receipts import list_receipts

    repo = _init_git_repo(tmp_path / "repo")
    _commit_file(repo, "init.txt", "0", "init", commit_date="2026-06-10T10:00:00Z")
    _git(repo, "checkout", "-b", "feat/s037")
    c1 = _commit_file(repo, "a.txt", "1", "wip: S037 draft", commit_date="2026-06-11T10:00:00Z")

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    _write_spec(
        specs_dir,
        "rebase.md",
        spec_id="S037",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T10:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            locks_dir=locks_dir,
        )

    # Rewrite feat/s037 history so checkpoint c1 is no longer an ancestor
    (repo / "a.txt").write_text("2", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(
        repo,
        "commit",
        "--amend",
        "-m",
        "feat: rebased\n\nCloses S037",
        env_extra={
            "GIT_AUTHOR_DATE": "2026-06-11T12:00:00Z",
            "GIT_COMMITTER_DATE": "2026-06-11T12:00:00Z",
        },
    )
    c2 = _git(repo, "rev-parse", "HEAD")
    assert c2 != c1

    # Also set checkpoint updated_at earlier than c2 so --since picks up c2
    cp = json.loads(checkpoints_path.read_text())
    cp["repos"][str(repo.resolve())]["refs"]["feat/s037"]["updated_at"] = "2026-06-11T10:00:00Z"
    checkpoints_path.write_text(json.dumps(cp))

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            locks_dir=locks_dir,
        )
        # Second scan is idempotent
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            locks_dir=locks_dir,
        )

    receipts = list_receipts("S037", receipts_dir=receipts_dir)
    assert len(receipts) == 1
    assert receipts[0]["commit_sha"] == c2
    assert receipts[0]["delivery_event"] == "implementation_reported"


@pytest.mark.asyncio
async def test_scan_all_repos_policy_require_review_and_plain_mentions(tmp_path):
    from services import spec_commit_scanner as scs
    from services.spec_mutations import read_frontmatter_value
    from services.spec_receipts import compute_delivery_state, list_receipts

    repo = _init_git_repo(tmp_path / "repo")
    _commit_file(repo, "init.txt", "0", "init", commit_date="2026-06-10T10:00:00Z")

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    spec_review = _write_spec(
        specs_dir,
        "review-policy.md",
        spec_id="S039",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T10:00:00Z",
    )
    spec_plain = _write_spec(
        specs_dir,
        "plain-mention.md",
        spec_id="S040",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T10:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            locks_dir=locks_dir,
        )

    # Ships S040 / Completes S040 must only count as plain progress mention, never complete
    _commit_file(
        repo,
        "p.txt",
        "1",
        "feat: Ships S040 and Completes S040",
        commit_date="2026-06-11T10:00:00Z",
    )
    _commit_file(
        repo,
        "r.txt",
        "2",
        "feat: land\n\nCloses S039",
        commit_date="2026-06-11T11:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        res = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            completion_policy="require_review",
            locks_dir=locks_dir,
        )

    assert res["specs_completed"] == 0
    assert read_frontmatter_value(spec_review.read_text(), "status") == "in-progress"
    assert read_frontmatter_value(spec_plain.read_text(), "status") == "in-progress"

    r_review = list_receipts("S039", receipts_dir=receipts_dir)
    assert len(r_review) == 1
    assert r_review[0]["delivery_event"] == "merged"
    assert compute_delivery_state("in-progress", r_review) == "merged"

    r_plain = list_receipts("S040", receipts_dir=receipts_dir)
    assert len(r_plain) == 1
    assert r_plain[0]["delivery_event"] == "progress"


@pytest.mark.asyncio
async def test_scan_all_repos_lock_prevents_overlap_and_round_robin_advances(tmp_path):
    from services import spec_commit_scanner as scs

    repo_a = _init_git_repo(tmp_path / "alpha")
    repo_b = _init_git_repo(tmp_path / "beta")
    _commit_file(repo_a, "a.txt", "a", "init a", commit_date="2026-06-10T10:00:00Z")
    _commit_file(repo_b, "b.txt", "b", "init b", commit_date="2026-06-10T10:00:00Z")

    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    checkpoints_path = tmp_path / "checkpoints.json"

    # Overlapping tick must skip cleanly while _scan_lock is held
    async with scs._scan_lock:
        skipped = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            repo_paths=[repo_a, repo_b],
        )
    assert skipped.get("skipped_overlapping") is True
    assert skipped["repos_scanned"] == 0

    # Round-robin cursor advances when tick budget stops after 1st repo
    scanned_order: list[str] = []
    real_scan = scs._scan_repo_refs_sync

    def slow_scan(repo_info, *args, **kwargs):
        scanned_order.append(Path(repo_info["canonical_repo_path"]).name)
        time.sleep(0.06)
        return real_scan(repo_info, *args, **kwargs)

    with patch.object(scs, "_scan_repo_refs_sync", side_effect=slow_scan):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            repo_paths=[repo_a, repo_b],
            tick_budget_seconds=0.02,
            per_repo_timeout_seconds=2.0,
        )
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            repo_paths=[repo_a, repo_b],
            tick_budget_seconds=0.02,
            per_repo_timeout_seconds=2.0,
        )

    assert scanned_order == ["alpha", "beta"]


@pytest.mark.asyncio
async def test_scan_all_repos_new_branch_after_baseline_and_timeout_resilience(tmp_path):
    from services import spec_commit_scanner as scs
    from services.spec_receipts import list_receipts

    repo_a = _init_git_repo(tmp_path / "alpha")
    repo_b = _init_git_repo(tmp_path / "beta")
    _commit_file(repo_a, "a.txt", "0", "init a", commit_date="2026-06-10T10:00:00Z")
    _commit_file(repo_b, "b.txt", "0", "init b", commit_date="2026-06-10T10:00:00Z")

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    _write_spec(
        specs_dir,
        "new-branch.md",
        spec_id="S041",
        status="in-progress",
        repo_path=repo_b,
        promoted_at="2026-06-10T10:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo_a, repo_b],
            establish_baseline=True,
            locks_dir=locks_dir,
        )

    # Create a brand new feature branch on repo_b after baseline and commit Closes S041
    _git(repo_b, "checkout", "-b", "feat/s041")
    sha = _commit_file(
        repo_b,
        "feat.txt",
        "1",
        "feat: new branch\n\nCloses S041",
        commit_date="2026-06-11T10:00:00Z",
    )

    real_scan = scs._scan_repo_refs_sync

    def hang_alpha(repo_info, *args, **kwargs):
        if Path(repo_info["canonical_repo_path"]).name == "alpha":
            time.sleep(2.5)
        return real_scan(repo_info, *args, **kwargs)

    with (
        patch.object(scs, "_scan_repo_refs_sync", side_effect=hang_alpha),
        patch.object(scs, "_record_passive_claim", AsyncMock()),
    ):
        res = await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo_a, repo_b],
            per_repo_timeout_seconds=1.0,  # the healthy repo runs real git, so leave it time on a busy computer
            tick_budget_seconds=5.0,
            locks_dir=locks_dir,
        )

    assert res["repos_scanned"] >= 1
    receipts = list_receipts("S041", receipts_dir=receipts_dir)
    assert len(receipts) == 1
    assert receipts[0]["commit_sha"] == sha
    assert receipts[0]["branch"] == "feat/s041"
    assert receipts[0]["delivery_event"] == "implementation_reported"


def test_main_schedule_spec_commit_scanner_wires_scan_all_repos():
    import inspect
    import main as api_main

    src = inspect.getsource(api_main.schedule_spec_commit_scanner)
    assert "scan_all_repos" in src


@pytest.mark.asyncio
async def test_scan_all_repos_custom_target_branch_and_complete_on_report_policy(tmp_path):
    from services import spec_commit_scanner as scs
    from services.spec_mutations import read_frontmatter_value
    from services.spec_receipts import list_receipts

    repo = _init_git_repo(tmp_path / "repo")
    _commit_file(repo, "init.txt", "0", "init", commit_date="2026-06-10T10:00:00Z")
    _git(repo, "checkout", "-b", "release")
    _git(repo, "checkout", "main")

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    checkpoints_path = tmp_path / "checkpoints.json"
    locks_dir = tmp_path / "locks"

    spec_custom = _write_spec(
        specs_dir,
        "custom-branch.md",
        spec_id="S042",
        status="in-progress",
        repo_path=repo,
        target_branch="release",
        promoted_at="2026-06-10T10:00:00Z",
    )
    spec_report_policy = _write_spec(
        specs_dir,
        "report-policy.md",
        spec_id="S043",
        status="in-progress",
        repo_path=repo,
        promoted_at="2026-06-10T10:00:00Z",
    )

    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            establish_baseline=True,
            locks_dir=locks_dir,
        )

    # Closes S042 on main (not its target_branch "release") -> implementation_reported only
    _commit_file(repo, "m.txt", "1", "feat: on main\n\nCloses S042", commit_date="2026-06-11T10:00:00Z")
    with (
        patch.object(scs, "_record_passive_claim", AsyncMock()),
        patch.object(scs, "_schedule_completion_notification"),
    ):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
    assert read_frontmatter_value(spec_custom.read_text(), "status") == "in-progress"
    assert [r["delivery_event"] for r in list_receipts("S042", receipts_dir=receipts_dir)] == [
        "implementation_reported"
    ]

    # Closes S042 on release -> merged + completed
    _git(repo, "checkout", "release")
    _commit_file(repo, "rel.txt", "2", "feat: on release\n\nCloses S042", commit_date="2026-06-11T11:00:00Z")
    with (
        patch.object(scs, "_record_passive_claim", AsyncMock()),
        patch.object(scs, "_schedule_completion_notification"),
    ):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            completion_policy="complete_on_merge",
            locks_dir=locks_dir,
        )
    assert read_frontmatter_value(spec_custom.read_text(), "status") == "complete"

    # Closes S043 on main with complete_on_report policy -> merged receipt, stays in-progress
    _git(repo, "checkout", "main")
    _commit_file(repo, "r2.txt", "3", "feat: report policy\n\nCloses S043", commit_date="2026-06-11T12:00:00Z")
    with patch.object(scs, "_record_passive_claim", AsyncMock()):
        await scs.scan_all_repos(
            specs_dir=specs_dir,
            checkpoints_path=checkpoints_path,
            receipts_dir=receipts_dir,
            repo_paths=[repo],
            completion_policy="complete_on_report",
            locks_dir=locks_dir,
        )
    assert read_frontmatter_value(spec_report_policy.read_text(), "status") == "in-progress"
    assert [r["delivery_event"] for r in list_receipts("S043", receipts_dir=receipts_dir)] == ["merged"]


@pytest.mark.asyncio
async def test_collect_candidate_repo_paths_merges_specs_projects_and_project_root(tmp_path):
    from services import spec_commit_scanner as scs

    repo_spec = _init_git_repo(tmp_path / "from-spec")
    repo_proj = _init_git_repo(tmp_path / "from-projects")
    repo_root = _init_git_repo(tmp_path / "from-root")

    specs_dir = tmp_path / "specs"
    _write_spec(
        specs_dir,
        "linked.md",
        spec_id="S044",
        status="in-progress",
        repo_path=repo_spec,
    )
    spec_index = scs._build_spec_index(specs_dir)

    with (
        patch("routers.projects.list_git_repos", AsyncMock(return_value={"repos": [{"path": str(repo_proj)}]})),
        patch("config.PROJECT_ROOT", repo_root),
    ):
        paths = await scs._collect_candidate_repo_paths(spec_index)

    resolved_set = {str(Path(p).resolve()) for p in paths}
    assert str(repo_spec.resolve()) in resolved_set
    assert str(repo_proj.resolve()) in resolved_set
    assert str(repo_root.resolve()) in resolved_set


def test_checkpoint_does_not_advance_when_commit_details_cannot_be_read(tmp_path):
    """A failed git read must be retried next tick, not silently skipped."""
    from services import spec_commit_scanner as scanner

    repo = _init_git_repo(tmp_path / "repo")
    _commit_file(repo, "a.txt", "one", "first")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _commit_file(repo, "a.txt", "two", "Closes S042")

    with patch.object(scanner, "_fetch_commits_by_shas", return_value=[]):
        commits, checkpoint = scanner._commits_since_checkpoint(repo, "main", base)
    assert commits == []
    assert checkpoint == base

    commits, checkpoint = scanner._commits_since_checkpoint(repo, "main", base)
    assert [c["message"] for c in commits] == ["Closes S042"]
    assert checkpoint == _git(repo, "rev-parse", "HEAD").strip()


# ---------------------------------------------------------------------------
# Wave 1D: Read-only outside-work discovery (found_not_linked & uncommitted)
# ---------------------------------------------------------------------------


def test_commit_on_branch_without_spec_id_found_not_linked(tmp_path):
    """Commits on the plan's branch after start without spec_id are found_not_linked and read-only."""
    from services import spec_commit_scanner as scs
    from services.repo_identity import resolve_repo_identity
    from services.spec_receipts import list_receipts, record_receipt

    repo = _init_git_repo(tmp_path / "repo")
    base_sha = _commit_file(
        repo,
        "init.txt",
        "base",
        "chore: initial commit",
        commit_date="2026-06-15T09:00:00Z",
    )

    specs_dir = tmp_path / "specs"
    receipts_dir = tmp_path / "receipts"
    spec_file = _write_spec(
        specs_dir,
        "outside-work.md",
        spec_id="S030",
        status="in-progress",
        repo_path=repo,
        target_branch="main",
        promoted_at="2026-06-15T10:00:00Z",
    )
    original_spec_bytes = spec_file.read_bytes()

    # Create the plan's working branch and an unrelated branch.
    _git(repo, "checkout", "-b", "feat/unrelated")
    _commit_file(
        repo,
        "other_branch.txt",
        "unrelated",
        "feat: work on another branch without spec ID",
        commit_date="2026-06-15T10:45:00Z",
    )

    _git(repo, "checkout", "main")
    wt = tmp_path / "repo-wt-s030"
    _git(repo, "worktree", "add", "-b", "feat/s030", str(wt))

    # Commit strictly older than plan start must be excluded by since_iso.
    _commit_file(
        wt,
        "older.txt",
        "pre-plan",
        "chore: pre-plan branch setup",
        commit_date="2026-06-15T09:30:00Z",
    )
    # Commit mentioning S030 is already matched by ID and must NOT be listed as found_not_linked.
    _commit_file(
        wt,
        "named.txt",
        "named",
        "feat: implement part one for S030",
        commit_date="2026-06-15T10:15:00Z",
    )
    # Outside commit on the plan's branch without S030 must be found as found_not_linked.
    unlinked_sha = _commit_file(
        wt,
        "hand_fix.txt",
        "fixed in terminal",
        "fix: handle empty state in terminal\n\nHand-edited outside yourOS.",
        commit_date="2026-06-15T10:30:00Z",
    )

    found = scs.find_unlinked_branch_commits(
        repo_path=repo,
        spec_id="S030",
        branch_name="feat/s030",
        since_iso="2026-06-15T10:00:00.500000Z",
    )
    assert len(found) == 1
    item = found[0]
    assert item["commit_sha"] == unlinked_sha
    assert item["hash"] == unlinked_sha
    assert item["summary"] == "fix: handle empty state in terminal"
    assert "Hand-edited outside yourOS." in item["message"]
    assert item["branch"] == "feat/s030"
    assert item["project_id"] == resolve_repo_identity(repo).project_id
    assert item["status"] == "found_not_linked"
    assert item["verified"] is False

    # Worktree lookup without explicit branch_name resolves the worktree's branch.
    found_via_wt = scs.find_unlinked_branch_commits(
        repo_path=repo,
        worktree_path=wt,
        spec_id="S030",
        base_sha=base_sha,
        since_iso="2026-06-15T10:00:00Z",
    )
    assert [c["commit_sha"] for c in found_via_wt] == [unlinked_sha]

    # Pure base_sha..branch lookup without since_iso includes both non-S030 commits after base_sha.
    found_from_base = scs.find_unlinked_branch_commits(
        repo_path=repo,
        spec_id="S030",
        branch_name="feat/s030",
        base_sha=base_sha,
    )
    assert len(found_from_base) == 2
    assert found_from_base[-1]["commit_sha"] == unlinked_sha

    # Once linked (via explicit linked_commit_shas or saved receipts), it leaves found_not_linked.
    assert (
        scs.find_unlinked_branch_commits(
            repo_path=repo,
            spec_id="S030",
            branch_name="feat/s030",
            since_iso="2026-06-15T10:00:00Z",
            linked_commit_shas={unlinked_sha.upper()},
        )
        == []
    )

    # Read-only guarantee: discovering commits never modifies the plan file or writes receipts.
    assert spec_file.read_bytes() == original_spec_bytes
    assert list_receipts("S030", receipts_dir=receipts_dir) == []

    # Recording a receipt in receipts_dir also excludes it when receipts_dir is supplied.
    record_receipt(
        "S030",
        {
            "spec_id": "S030",
            "commit_sha": unlinked_sha,
            "evidence_source": "git_detected",
            "delivery_event": "progress",
            "summary": "Linked outside commit",
        },
        receipts_dir=receipts_dir,
    )
    assert (
        scs.find_unlinked_branch_commits(
            repo_path=repo,
            spec_id="S030",
            branch_name="feat/s030",
            since_iso="2026-06-15T10:00:00Z",
            receipts_dir=receipts_dir,
        )
        == []
    )


def test_uncommitted_changes_listed_and_untouched(tmp_path):
    """Uncommitted workspace changes are reported accurately without touching files or .git/index."""
    from services import spec_commit_scanner as scs

    repo = _init_git_repo(tmp_path / "repo")
    _commit_file(repo, "tracked.py", "x = 1\n", "init tracked")
    _commit_file(repo, "removed.py", "bye = True\n", "add removed")
    _commit_file(repo, "old_name.py", "rename_me = 1\n", "add old_name")

    # Clean repo on main has no uncommitted changes.
    clean = scs.inspect_uncommitted_workspace(repo_path=repo, branch_name="main")
    assert clean == {"has_uncommitted": False, "count": 0, "files": []}

    # Switch to the plan's branch and create all five uncommitted file states.
    _git(repo, "checkout", "-b", "feat/s030")

    # 1. modified (unstaged edit on tracked file)
    tracked_file = repo / "tracked.py"
    tracked_file.write_text("x = 2\n", encoding="utf-8")

    # 2. added (staged new file)
    added_file = repo / "added.py"
    added_file.write_text("added = True\n", encoding="utf-8")
    _git(repo, "add", "added.py")

    # 3. deleted (unstaged deletion of tracked file)
    removed_file = repo / "removed.py"
    removed_file.unlink()

    # 4. renamed (staged rename)
    _git(repo, "mv", "old_name.py", "new_name.py")
    renamed_file = repo / "new_name.py"

    # 5. untracked (inside a new subdirectory to verify -uall expands nested files)
    untracked_file = repo / "notes" / "scratch.txt"
    untracked_file.parent.mkdir(parents=True, exist_ok=True)
    untracked_file.write_text("draft note\n", encoding="utf-8")

    git_dir = repo / ".git"
    index_file = git_dir / "index"
    index_bytes_before = index_file.read_bytes()
    index_mtime_before = index_file.stat().st_mtime_ns
    tracked_bytes_before = tracked_file.read_bytes()
    added_bytes_before = added_file.read_bytes()
    renamed_bytes_before = renamed_file.read_bytes()
    untracked_bytes_before = untracked_file.read_bytes()

    # Make .git read-only so any attempt by git status to write .git/index.lock would fail
    # unless GIT_OPTIONAL_LOCKS=0 is passed.
    git_dir.chmod(0o555)
    try:
        status = scs.inspect_uncommitted_workspace(
            repo_path=repo,
            branch_name="feat/s030",
        )
    finally:
        git_dir.chmod(0o755)

    assert status["has_uncommitted"] is True
    assert status["count"] == 5
    by_path = {entry["path"]: entry["status"] for entry in status["files"]}
    assert by_path == {
        "tracked.py": "modified",
        "added.py": "added",
        "removed.py": "deleted",
        "new_name.py": "renamed",
        "notes/scratch.txt": "untracked",
    }

    # Verify index, lock file, and all working tree files are completely untouched.
    assert not (git_dir / "index.lock").exists()
    assert index_file.read_bytes() == index_bytes_before
    assert index_file.stat().st_mtime_ns == index_mtime_before
    assert tracked_file.read_bytes() == tracked_bytes_before
    assert added_file.read_bytes() == added_bytes_before
    assert not removed_file.exists()
    assert renamed_file.read_bytes() == renamed_bytes_before
    assert untracked_file.read_bytes() == untracked_bytes_before

    # When querying repo_path for a different branch than the one currently checked out,
    # uncommitted changes on feat/s030 must not be attributed to feat/other-plan.
    wrong_branch = scs.inspect_uncommitted_workspace(
        repo_path=repo,
        branch_name="feat/other-plan",
    )
    assert wrong_branch == {"has_uncommitted": False, "count": 0, "files": []}


def test_commit_from_other_project_never_listed(tmp_path):
    """Commits and uncommitted files from a different project repository are never listed."""
    from services import spec_commit_scanner as scs
    from services.repo_identity import resolve_repo_identity

    repo_a = _init_git_repo(tmp_path / "project-a")
    repo_b = _init_git_repo(tmp_path / "project-b")

    _commit_file(repo_a, "init.txt", "a0", "init a", commit_date="2026-06-15T09:00:00Z")
    _commit_file(repo_b, "init.txt", "b0", "init b", commit_date="2026-06-15T09:00:00Z")

    _git(repo_a, "checkout", "-b", "feat/shared-branch")
    _git(repo_b, "checkout", "-b", "feat/shared-branch")

    sha_a = _commit_file(
        repo_a,
        "a_work.txt",
        "project a work",
        "feat: project A outside commit",
        commit_date="2026-06-15T11:00:00Z",
    )
    sha_b = _commit_file(
        repo_b,
        "b_work.txt",
        "project b work",
        "feat: project B outside commit",
        commit_date="2026-06-15T11:05:00Z",
    )
    (repo_b / "dirty_b.txt").write_text("dirty in project B\n", encoding="utf-8")

    proj_a_id = resolve_repo_identity(repo_a).project_id

    # Simulate active project switched to Project B globally.
    with patch("config.PROJECT_ROOT", repo_b):
        # 1. Querying Project A returns ONLY Project A's commit, never Project B's.
        found_a = scs.find_unlinked_branch_commits(
            repo_path=repo_a,
            spec_id="S050",
            branch_name="feat/shared-branch",
            since_iso="2026-06-15T10:00:00Z",
            expected_project_id=proj_a_id,
        )
        assert [c["commit_sha"] for c in found_a] == [sha_a]
        assert all(c["commit_sha"] != sha_b for c in found_a)

        # 2. Passing Project B's repo_path with Project A's expected_project_id is strictly rejected.
        assert (
            scs.find_unlinked_branch_commits(
                repo_path=repo_b,
                spec_id="S050",
                branch_name="feat/shared-branch",
                since_iso="2026-06-15T10:00:00Z",
                expected_project_id=proj_a_id,
            )
            == []
        )
        assert scs.inspect_uncommitted_workspace(
            repo_path=repo_b,
            branch_name="feat/shared-branch",
            expected_project_id=proj_a_id,
        ) == {"has_uncommitted": False, "count": 0, "files": []}

        # 3. Passing Project B as worktree_path alongside Project A's repo_path is strictly rejected.
        assert (
            scs.find_unlinked_branch_commits(
                repo_path=repo_a,
                worktree_path=repo_b,
                spec_id="S050",
                branch_name="feat/shared-branch",
                since_iso="2026-06-15T10:00:00Z",
            )
            == []
        )
        assert scs.inspect_uncommitted_workspace(
            repo_path=repo_a,
            worktree_path=repo_b,
            branch_name="feat/shared-branch",
        ) == {"has_uncommitted": False, "count": 0, "files": []}

        # 4. A non-git subdirectory nested inside Project B never traverses up into Project B.
        nested_non_repo = repo_b / "nested" / "not-a-repo"
        nested_non_repo.mkdir(parents=True, exist_ok=True)
        assert (
            scs.find_unlinked_branch_commits(
                repo_path=nested_non_repo,
                spec_id="S050",
                branch_name="feat/shared-branch",
                since_iso="2026-06-15T10:00:00Z",
            )
            == []
        )
        assert scs.inspect_uncommitted_workspace(repo_path=nested_non_repo) == {
            "has_uncommitted": False,
            "count": 0,
            "files": [],
        }

        # 5. Missing repo_path never falls back to active PROJECT_ROOT.
        assert (
            scs.find_unlinked_branch_commits(
                repo_path=None,
                spec_id="S050",
                branch_name="feat/shared-branch",
                since_iso="2026-06-15T10:00:00Z",
            )
            == []
        )
        assert scs.inspect_uncommitted_workspace(repo_path=None) == {
            "has_uncommitted": False,
            "count": 0,
            "files": [],
        }


@pytest.mark.asyncio
async def test_discover_outside_work_async_combines_commits_and_uncommitted(tmp_path):
    """Async outside-work discovery combines found_not_linked and uncommitted off the event loop."""
    from services import spec_commit_scanner as scs
    from services.repo_identity import resolve_repo_identity

    repo = _init_git_repo(tmp_path / "repo")
    base_sha = _commit_file(repo, "a.txt", "0", "init", commit_date="2026-06-15T09:00:00Z")
    wt = tmp_path / "repo-wt"
    _git(repo, "worktree", "add", "-b", "feat/s060", str(wt))

    outside_sha = _commit_file(
        wt,
        "a.txt",
        "1",
        "fix: outside commit without spec reference",
        commit_date="2026-06-15T10:30:00Z",
    )
    (wt / "wip.txt").write_text("in progress\n", encoding="utf-8")

    result = await scs.discover_outside_work_async(
        repo_path=repo,
        worktree_path=wt,
        spec_id="S060",
        base_sha=base_sha,
        since_iso="2026-06-15T10:00:00Z",
    )

    assert result["project_id"] == resolve_repo_identity(repo).project_id
    assert result["branch"] == "feat/s060"
    assert [c["commit_sha"] for c in result["found_not_linked"]] == [outside_sha]
    assert result["uncommitted"] == {
        "has_uncommitted": True,
        "count": 1,
        "files": [{"path": "wip.txt", "status": "untracked"}],
    }


def test_missing_worktree_and_quoted_porcelain_paths_handled_safely(tmp_path):
    """Deleted worktree still finds branch commits via repo_path without leaking main dirty files."""
    import shutil
    from services import spec_commit_scanner as scs

    repo = _init_git_repo(tmp_path / "repo")
    base_sha = _commit_file(repo, "base.txt", "base\n", "init", commit_date="2026-06-15T09:00:00Z")

    wt = tmp_path / "repo-wt-ephemeral"
    _git(repo, "worktree", "add", "-b", "feat/s070", str(wt))
    branch_sha = _commit_file(
        wt,
        "feature.txt",
        "done\n",
        "feat: outside branch commit before worktree removal",
        commit_date="2026-06-15T10:20:00Z",
    )

    # Unicode filename in worktree to exercise git C-quoting in porcelain v1 output.
    unicode_rel = "notes/caf\u00e9 report.txt"
    unicode_file = wt / unicode_rel
    unicode_file.parent.mkdir(parents=True, exist_ok=True)
    unicode_file.write_text("unicode path\n", encoding="utf-8")

    wt_status = scs.inspect_uncommitted_workspace(repo_path=repo, worktree_path=wt)
    assert wt_status == {
        "has_uncommitted": True,
        "count": 1,
        "files": [{"path": unicode_rel, "status": "untracked"}],
    }

    # Dirty main repo checkout and remove the worktree directory from disk.
    (repo / "main_only_dirty.txt").write_text("main dirty\n", encoding="utf-8")
    shutil.rmtree(wt)

    # Missing worktree must NOT fall back to main's uncommitted files,
    # while branch commits on feat/s070 remain discoverable via repo_path.
    after_removal = scs.discover_outside_work(
        repo_path=repo,
        worktree_path=wt,
        spec_id="S070",
        branch_name="feat/s070",
        base_sha=base_sha,
        since_iso="2026-06-15T10:00:00Z",
    )
    assert [c["commit_sha"] for c in after_removal["found_not_linked"]] == [branch_sha]
    assert after_removal["uncommitted"] == {
        "has_uncommitted": False,
        "count": 0,
        "files": [],
    }
