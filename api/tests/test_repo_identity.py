"""Tests for canonical repository identity, worktree deduplication, and validation."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from services.repo_identity import (
    RepoIdentity,
    canonicalize_repo_path,
    compute_project_id,
    deduplicate_canonical_repos,
    detect_target_branch,
    is_git_repo,
    resolve_repo_identity,
    validate_authorized_repo,
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return result


def _init_git_repo(repo_dir: Path, branch: str = "main", commit: bool = True) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-q", "-b", branch)
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test User")
    if commit:
        (repo_dir / "README.md").write_text("# Test Repo\n", encoding="utf-8")
        _git(repo_dir, "add", "README.md")
        _git(repo_dir, "commit", "-q", "-m", "initial commit", "--no-verify")
    return repo_dir.resolve()


def _add_worktree(repo_dir: Path, wt_dir: Path, branch: str) -> Path:
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "worktree", "add", "-q", "-b", branch, str(wt_dir))
    return wt_dir.resolve()


def test_is_git_repo_accepts_git_dir_and_worktree_file_and_rejects_non_git(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "main-repo")
    wt = _add_worktree(repo, tmp_path / "sibling-wt", "feat/sibling")
    plain_dir = tmp_path / "plain-dir"
    plain_dir.mkdir()
    plain_file = tmp_path / "plain-file.txt"
    plain_file.write_text("hello", encoding="utf-8")
    missing = tmp_path / "does-not-exist"

    assert is_git_repo(repo) is True
    assert is_git_repo(wt) is True
    assert is_git_repo(plain_dir) is False
    assert is_git_repo(plain_file) is False
    assert is_git_repo(missing) is False


def test_canonicalize_repo_path_resolves_symlinks(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "real-repo")
    link = tmp_path / "symlink-repo"
    link.symlink_to(repo)

    assert canonicalize_repo_path(link) == repo
    assert canonicalize_repo_path(str(link)) == repo


def test_canonicalize_repo_path_maps_sibling_worktree_without_subprocess(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "parent-repo")
    sibling_wt = _add_worktree(repo, tmp_path / "sibling-wt", "feat/sibling")

    with patch("services.repo_identity.subprocess.run") as mock_run:
        mock_run.side_effect = AssertionError("Fast .git file path should not shell out")
        assert canonicalize_repo_path(sibling_wt) == repo


def test_canonicalize_repo_path_maps_nested_claude_and_codex_worktrees(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "nested-parent")
    claude_wt = _add_worktree(
        repo,
        repo / ".claude" / "worktrees" / "agent-alpha",
        "feat/claude-agent",
    )
    codex_wt = _add_worktree(
        repo,
        repo / ".codex" / "worktrees" / "agent-beta",
        "feat/codex-agent",
    )

    assert canonicalize_repo_path(claude_wt) == repo
    assert canonicalize_repo_path(codex_wt) == repo


def test_canonicalize_repo_path_handles_relative_gitdir_and_subprocess_fallback(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "rel-parent")
    wt = _add_worktree(repo, tmp_path / "rel-wt", "feat/rel")

    # Rewrite .git marker to use a relative gitdir pointer
    rel_gitdir = Path("..") / "rel-parent" / ".git" / "worktrees" / "rel-wt"
    (wt / ".git").write_text(f"gitdir: {rel_gitdir}\n", encoding="utf-8")

    with patch("services.repo_identity.subprocess.run") as mock_run:
        mock_run.side_effect = AssertionError("Relative gitdir should parse without subprocess")
        assert canonicalize_repo_path(wt) == repo

    # Subdirectory inside a worktree has no direct .git marker and falls back to git rev-parse
    nested_subdir = wt / "src" / "pkg"
    nested_subdir.mkdir(parents=True)
    assert canonicalize_repo_path(nested_subdir) == repo


def test_compute_project_id_matches_usage_ledger_sha1_convention(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "ledger-repo")
    link = tmp_path / "ledger-link"
    link.symlink_to(repo)

    expected = f"repo-{hashlib.sha1(str(repo.resolve()).encode('utf-8')).hexdigest()[:10]}"
    assert compute_project_id(repo) == expected
    assert compute_project_id(str(repo)) == expected
    assert compute_project_id(link) == expected


def test_detect_target_branch_origin_head_takes_precedence(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "origin-head-repo", branch="main")
    _git(repo, "checkout", "-q", "-b", "develop")
    origin_head = repo / ".git" / "refs" / "remotes" / "origin" / "HEAD"
    origin_head.parent.mkdir(parents=True, exist_ok=True)
    origin_head.write_text("ref: refs/remotes/origin/develop\n", encoding="utf-8")

    assert detect_target_branch(repo) == "develop"


def test_detect_target_branch_prefers_local_main_and_master_over_checked_out_feature(tmp_path: Path):
    repo_main = _init_git_repo(tmp_path / "repo-main", branch="main")
    _git(repo_main, "checkout", "-q", "-b", "feat/other")
    assert detect_target_branch(repo_main) == "main"

    repo_master = _init_git_repo(tmp_path / "repo-master", branch="master")
    _git(repo_master, "checkout", "-q", "-b", "feat/other")
    assert detect_target_branch(repo_master) == "master"


def test_detect_target_branch_handles_packed_refs_custom_head_and_detached_head(tmp_path: Path):
    packed_repo = _init_git_repo(tmp_path / "packed-repo", branch="main")
    _git(packed_repo, "checkout", "-q", "-b", "feat/packed")
    _git(packed_repo, "pack-refs", "--all")
    assert not (packed_repo / ".git" / "refs" / "heads" / "main").exists()
    assert detect_target_branch(packed_repo) == "main"

    custom_repo = _init_git_repo(tmp_path / "custom-repo", branch="trunk")
    assert detect_target_branch(custom_repo) == "trunk"

    commit_sha = _git(custom_repo, "rev-parse", "HEAD").stdout.strip()
    _git(custom_repo, "checkout", "-q", "--detach", commit_sha)
    assert detect_target_branch(custom_repo) == "main"


def test_resolve_repo_identity_for_canonical_symlink_and_worktrees(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "my-app", branch="main")
    link = tmp_path / "my-app-link"
    link.symlink_to(repo)
    sibling_wt = _add_worktree(repo, tmp_path / "my-app-wt", "feat/ui")
    nested_wt = _add_worktree(repo, repo / ".claude" / "worktrees" / "worker-1", "feat/worker")

    canonical_id = resolve_repo_identity(repo)
    assert isinstance(canonical_id, RepoIdentity)
    assert canonical_id.project_id == compute_project_id(repo)
    assert canonical_id.project_label == "my-app"
    assert canonical_id.canonical_repo_path == str(repo)
    assert canonical_id.worktree_path is None
    assert canonical_id.target_branch == "main"

    link_id = resolve_repo_identity(link)
    assert link_id == canonical_id

    sibling_id = resolve_repo_identity(sibling_wt)
    assert sibling_id.project_id == canonical_id.project_id
    assert sibling_id.project_label == "my-app"
    assert sibling_id.canonical_repo_path == str(repo)
    assert sibling_id.worktree_path == str(sibling_wt)
    assert sibling_id.target_branch == "main"

    nested_id = resolve_repo_identity(nested_wt)
    assert nested_id.project_id == canonical_id.project_id
    assert nested_id.canonical_repo_path == str(repo)
    assert nested_id.worktree_path == str(nested_wt)


def test_deduplicate_canonical_repos_collapses_worktrees_and_sorts_deterministically(tmp_path: Path):
    beta = _init_git_repo(tmp_path / "beta-app", branch="master")
    alpha = _init_git_repo(tmp_path / "alpha-app", branch="main")
    alpha_wt_b = _add_worktree(alpha, tmp_path / "alpha-wt-b", "feat/b")
    alpha_wt_a = _add_worktree(alpha, alpha / ".claude" / "worktrees" / "wt-a", "feat/a")
    alpha_link = tmp_path / "alpha-link"
    alpha_link.symlink_to(alpha)
    wt_link = tmp_path / "alpha-wt-b-link"
    wt_link.symlink_to(alpha_wt_b)
    plain = tmp_path / "not-a-repo"
    plain.mkdir()

    deduped = deduplicate_canonical_repos([
        beta,
        alpha_wt_b,
        plain,
        alpha,
        alpha_link,
        wt_link,
        alpha_wt_a,
    ])

    assert len(deduped) == 2
    assert [item["project_label"] for item in deduped] == ["alpha-app", "beta-app"]

    alpha_entry = deduped[0]
    assert set(alpha_entry.keys()) == {
        "project_id",
        "project_label",
        "canonical_repo_path",
        "target_branch",
        "worktrees",
    }
    assert alpha_entry["project_id"] == compute_project_id(alpha)
    assert alpha_entry["canonical_repo_path"] == str(alpha)
    assert alpha_entry["target_branch"] == "main"
    assert alpha_entry["worktrees"] == sorted([str(alpha_wt_a), str(alpha_wt_b)])

    beta_entry = deduped[1]
    assert beta_entry["project_id"] == compute_project_id(beta)
    assert beta_entry["canonical_repo_path"] == str(beta)
    assert beta_entry["target_branch"] == "master"
    assert beta_entry["worktrees"] == []


def test_deduplicate_canonical_repos_worktrees_only_still_yields_one_canonical_repo(tmp_path: Path):
    parent = _init_git_repo(tmp_path / "solo-parent")
    wt1 = _add_worktree(parent, tmp_path / "solo-wt-1", "feat/one")
    wt2 = _add_worktree(parent, tmp_path / "solo-wt-2", "feat/two")

    deduped = deduplicate_canonical_repos([wt2, wt1])
    assert len(deduped) == 1
    assert deduped[0]["canonical_repo_path"] == str(parent)
    assert deduped[0]["worktrees"] == sorted([str(wt1), str(wt2)])


def test_validate_authorized_repo_rejects_empty_nul_missing_and_non_git(tmp_path: Path):
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    plain_file = tmp_path / "file.txt"
    plain_file.write_text("hi", encoding="utf-8")

    with pytest.raises(ValueError):
        validate_authorized_repo("")
    with pytest.raises(ValueError):
        validate_authorized_repo("   ")
    with pytest.raises(ValueError):
        validate_authorized_repo("/tmp/bad\x00path")
    with pytest.raises(ValueError):
        validate_authorized_repo(str(tmp_path / "missing-repo"))
    with pytest.raises(ValueError):
        validate_authorized_repo(str(plain_file))
    with pytest.raises(ValueError):
        validate_authorized_repo(str(plain_dir))


def test_validate_authorized_repo_allows_discovered_external_and_worktrees_and_rejects_unknown(
    tmp_path: Path,
):
    ext_repo = _init_git_repo(tmp_path / "external_drive" / "external-project")
    ext_wt = _add_worktree(ext_repo, tmp_path / "external_drive" / "external-wt", "feat/ext")
    ext_link = tmp_path / "ext-link"
    ext_link.symlink_to(ext_repo)
    other_repo = _init_git_repo(tmp_path / "unlisted-repo")

    discovered = [
        {
            "name": ext_repo.name,
            "path": str(ext_repo),
        }
    ]

    # Exact match on external drive outside ~/
    ext_identity = validate_authorized_repo(str(ext_repo), discovered_repos=discovered)
    assert ext_identity.canonical_repo_path == str(ext_repo)
    assert ext_identity.worktree_path is None

    # Worktree of discovered canonical parent repo is authorized
    wt_identity = validate_authorized_repo(str(ext_wt), discovered_repos=discovered)
    assert wt_identity.canonical_repo_path == str(ext_repo)
    assert wt_identity.worktree_path == str(ext_wt)

    # Symlink to discovered repo is authorized
    link_identity = validate_authorized_repo(str(ext_link), discovered_repos=discovered)
    assert link_identity.canonical_repo_path == str(ext_repo)

    # Also works with deduplicated shape (canonical_repo_path key)
    deduped_discovered = deduplicate_canonical_repos([ext_repo])
    wt_identity_2 = validate_authorized_repo(str(ext_wt), discovered_repos=deduped_discovered)
    assert wt_identity_2.canonical_repo_path == str(ext_repo)

    # Unlisted valid git repo is rejected when discovered_repos is provided
    with pytest.raises(ValueError):
        validate_authorized_repo(str(other_repo), discovered_repos=discovered)

    # Empty discovered_repos rejects everything
    with pytest.raises(ValueError):
        validate_authorized_repo(str(ext_repo), discovered_repos=[])

    # None discovered_repos skips allowlist check and succeeds for valid git repo
    unfiltered_id = validate_authorized_repo(str(other_repo), discovered_repos=None)
    assert unfiltered_id.canonical_repo_path == str(other_repo)
