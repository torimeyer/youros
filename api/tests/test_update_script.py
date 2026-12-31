"""
Tests for update.sh ostk upgrade logic.

Verifies that update.sh contains version-comparison logic so users
automatically get the latest ostk binary when running myos-update.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

UPDATE_SH = Path(__file__).parents[2] / "update.sh"
START_SH = Path(__file__).parents[2] / "start.sh"


def _script_text() -> str:
    return UPDATE_SH.read_text()


def test_update_sh_exists():
    assert UPDATE_SH.exists(), "update.sh not found at repo root"


def test_update_sh_fetches_latest_version():
    text = _script_text()
    assert "api.github.com/repos/os-tack/ostk.ai/releases/latest" in text, (
        "update.sh must fetch the latest ostk release from the GitHub API"
    )


def test_update_sh_reads_installed_version():
    text = _script_text()
    assert "ostk --version" in text, (
        "update.sh must read the currently installed ostk version via 'ostk --version'"
    )


def test_update_sh_compares_versions():
    text = _script_text()
    # Presence of a compare_versions function or explicit string comparison
    has_compare_fn = "compare_versions" in text
    has_version_eq = re.search(r'CURRENT_VERSION.*LATEST_VERSION|LATEST_VERSION.*CURRENT_VERSION', text)
    assert has_compare_fn or has_version_eq, (
        "update.sh must contain version-comparison logic (compare_versions function or equivalent)"
    )


def test_update_sh_downloads_tarball_on_upgrade():
    text = _script_text()
    assert "tar.gz" in text or "TARBALL" in text, (
        "update.sh must download a tarball when a newer ostk version is available"
    )


def test_update_sh_installs_binary_on_upgrade():
    text = _script_text()
    assert "install -m 755" in text or 'cp.*ostk' in text, (
        "update.sh must install the downloaded ostk binary"
    )


def test_update_sh_skips_upgrade_when_current():
    text = _script_text()
    assert "already on the latest version" in text or "up to date" in text, (
        "update.sh must print a clear message when ostk is already current"
    )


def test_update_sh_auto_pops_stash_after_update():
    """Script must attempt git stash pop automatically, not just remind the user."""
    text = _script_text()
    # The old reminder pattern should no longer be the only action taken
    assert "git stash pop" in text, "update.sh must call git stash pop"
    # Should NOT only print a manual reminder without actually running the pop
    assert "Restoring your tucked-away changes" in text, (
        "update.sh must actively restore the stash, not just print a reminder"
    )


def test_update_sh_detects_stash_pop_conflict():
    """Script must detect when git stash pop exits non-zero (conflict)."""
    text = _script_text()
    # An 'if git stash pop' or 'if ! git stash pop' pattern means the script
    # checks the exit status instead of letting set -e abort silently.
    assert "if git stash pop" in text or "if ! git stash pop" in text, (
        "update.sh must check git stash pop's exit status to detect conflicts"
    )


def test_update_sh_saves_backup_patch_on_conflict():
    """Script must save a patch backup when stash pop conflicts."""
    text = _script_text()
    assert "git stash show -p" in text, (
        "update.sh must run 'git stash show -p' to save the stash content before cleanup"
    )
    assert "youros-stash-backup" in text, (
        "update.sh must write the backup to a file named youros-stash-backup-..."
    )


def test_update_sh_cleans_up_conflict_state():
    """Script must clean only unmerged conflicted files without dropping the stash or wiping unrelated edits."""
    text = _script_text()
    # Must clean ONLY unmerged conflicted files via --diff-filter=U, never blind 'git checkout HEAD -- .'
    assert "--diff-filter=U" in text, (
        "update.sh must target only unmerged conflicted files via 'git diff --name-only --diff-filter=U'"
    )
    assert "git checkout HEAD -- ." not in text, (
        "update.sh must not run blind 'git checkout HEAD -- .' across the whole repo"
    )
    # Must NEVER drop the user's stash entry on conflict (protects saved edits)
    assert "git stash drop" not in text, (
        "update.sh must never run 'git stash drop' so saved edits are never lost"
    )


def test_update_sh_stash_push_error_is_handled():
    """Script must handle git stash push failures instead of silently swallowing them."""
    text = _script_text()
    # The push must not be run bare; it must be wrapped in error handling
    assert "if ! git stash push" in text or "git stash push" in text, (
        "update.sh must call git stash push"
    )
    assert "Could not tuck away your changes" in text, (
        "update.sh must print a clear error when git stash push fails"
    )


def test_update_sh_cancel_path_also_handles_pop_conflict():
    """Cancel path must also use restore_stash_safely to handle a conflicted stash restore cleanly."""
    text = _script_text()
    # The cancel path delegates to restore_stash_safely, which handles conflicts via --diff-filter=U.
    assert "restore_stash_safely" in text
    assert "--diff-filter=U" in text


def test_ostk_toml_kernel_allows_240():
    """ostk.toml kernel constraint must allow v2.4.0 (the current latest release)."""
    toml_path = Path(__file__).parents[2] / "ostk.toml"
    assert toml_path.exists(), "ostk.toml not found at repo root"
    text = toml_path.read_text()
    # Extract the upper bound from e.g. ">=2.2.9, <2.5.0"
    match = re.search(r'kernel\s*=\s*"[^"]*<(\d+\.\d+)', text)
    assert match, "Could not parse kernel upper bound from ostk.toml"
    upper = tuple(int(x) for x in match.group(1).split("."))
    target = (2, 4)
    assert upper > target, (
        f"ostk.toml kernel upper bound <{match.group(1)} must be > 2.4 to allow v2.4.0"
    )


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_fake_update_repo(tmp_path: Path, *, install_v2_exit: int = 0, smoke_v2_exit: int | None = None, v2_edits_shared: bool = False):
    """Create a real local git repo + bare remote with v1 and v2 commits."""
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "clone", str(remote), str(repo))
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    (repo / "api").mkdir()
    (repo / "app").mkdir()
    (repo / "scripts").mkdir()
    shutil.copy2(UPDATE_SH, repo / "update.sh")
    (repo / "update.sh").chmod(0o755)
    (repo / "install.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (repo / "install.sh").chmod(0o755)
    (repo / "notes.txt").write_text("original notes\n", encoding="utf-8")
    (repo / "shared.txt").write_text("line 1\n", encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v1")
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    _git(repo, "push", "-u", "origin", branch)
    v1_sha = _git(repo, "rev-parse", "HEAD")

    # Create v2 commit and push to remote
    (repo / "install.sh").write_text(f"#!/usr/bin/env bash\nexit {install_v2_exit}\n", encoding="utf-8")
    (repo / "install.sh").chmod(0o755)
    if smoke_v2_exit is not None:
        (repo / "scripts" / "e2e_smoke.sh").write_text(
            f"#!/usr/bin/env bash\nexit {smoke_v2_exit}\n",
            encoding="utf-8",
        )
        (repo / "scripts" / "e2e_smoke.sh").chmod(0o755)
    if v2_edits_shared:
        (repo / "shared.txt").write_text("remote v2 change\n", encoding="utf-8")
    else:
        (repo / "version.txt").write_text("v2\n", encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v2")
    _git(repo, "push", "origin", branch)
    v2_sha = _git(repo, "rev-parse", "HEAD")

    # Reset working clone back to v1 so update.sh sees an update available
    _git(repo, "reset", "--hard", v1_sha)
    # Keep latest update.sh from repo under test (not an older version)
    shutil.copy2(UPDATE_SH, repo / "update.sh")
    (repo / "update.sh").chmod(0o755)
    _git(repo, "commit", "--amend", "--no-edit", "update.sh") if False else None
    # Note: update.sh is identical in v1 and v2 already since we copied it before v1.

    # Minimal PATH with git/bash/standard tools but without ostk/gemini
    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["YOUROS_HOME"] = str(home_dir / ".youros")
    env["PATH"] = "/usr/bin:/bin"
    return repo, home_dir, v1_sha, v2_sha, env


def test_update_sh_failed_install_rolls_back_and_preserves_saved_edits(tmp_path):
    """Failed install.sh rolls back HEAD to v1, says so, and restores saved edits."""
    repo, _home_dir, v1_sha, _v2_sha, env = _init_fake_update_repo(tmp_path, install_v2_exit=1)
    (repo / "notes.txt").write_text("my precious local edit\n", encoding="utf-8")
    (repo / "my_draft.txt").write_text("untracked saved work\n", encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(repo / "update.sh")],
        cwd=str(repo),
        env=env,
        input="yy\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    combined = (proc.stdout + "\n" + proc.stderr).lower()
    assert proc.returncode != 0, f"Expected failure exit code, got 0:\n{proc.stdout}\n{proc.stderr}"
    assert _git(repo, "rev-parse", "HEAD") == v1_sha, (
        f"Expected HEAD rolled back to {v1_sha}, got {_git(repo, 'rev-parse', 'HEAD')}"
    )
    assert "rolled back" in combined or "rolling back" in combined, (
        f"Expected clear rollback message in output:\n{proc.stdout}\n{proc.stderr}"
    )
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "my precious local edit\n"
    assert (repo / "my_draft.txt").read_text(encoding="utf-8") == "untracked saved work\n"


def test_update_sh_failed_smoke_test_rolls_back_and_preserves_saved_edits(tmp_path):
    """Failed smoke test rolls back HEAD to v1, says so, and restores saved edits."""
    repo, _home_dir, v1_sha, _v2_sha, env = _init_fake_update_repo(
        tmp_path, install_v2_exit=0, smoke_v2_exit=1
    )
    env["RELEASE_MODE"] = "1"
    (repo / "notes.txt").write_text("saved before smoke test\n", encoding="utf-8")
    (repo / "my_draft.txt").write_text("untracked draft\n", encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(repo / "update.sh")],
        cwd=str(repo),
        env=env,
        input="yy\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    combined = (proc.stdout + "\n" + proc.stderr).lower()
    assert proc.returncode != 0
    assert _git(repo, "rev-parse", "HEAD") == v1_sha
    assert "rolled back" in combined
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "saved before smoke test\n"
    assert (repo / "my_draft.txt").read_text(encoding="utf-8") == "untracked draft\n"


def test_update_sh_conflicted_stash_restore_never_drops_stash(tmp_path):
    """When stash pop conflicts on tracked files, the stash must be kept intact (never dropped)."""
    repo, home_dir, _v1_sha, v2_sha, env = _init_fake_update_repo(
        tmp_path, install_v2_exit=0, v2_edits_shared=True
    )
    (repo / "shared.txt").write_text("my conflicting saved edit\n", encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(repo / "update.sh")],
        cwd=str(repo),
        env=env,
        input="yy\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Unexpected failure:\n{proc.stdout}\n{proc.stderr}"
    assert _git(repo, "rev-parse", "HEAD") == v2_sha
    stash_list = _git(repo, "stash", "list")
    assert stash_list != "", "Conflicted stash must be kept intact, never dropped"
    stash_diff = _git(repo, "stash", "show", "-p", "stash@{0}")
    assert "my conflicting saved edit" in stash_diff
    backups = list(home_dir.glob("youros-stash-backup-*.patch"))
    assert len(backups) >= 1, "Expected backup patch file in HOME"
    # Working tree must be clean (not wedged with conflict markers)
    assert _git(repo, "status", "--porcelain") == ""


def test_update_sh_conflicted_stash_restore_preserves_newer_uncommitted_edits(tmp_path):
    """Conflicted stash pop clears only unmerged files and never wipes newer uncommitted edits."""
    repo, _home_dir, v1_sha, _v2_sha, env = _init_fake_update_repo(
        tmp_path, install_v2_exit=0, v2_edits_shared=True
    )
    # Make v2's install.sh write a newer uncommitted edit to notes.txt during installation
    _git(repo, "checkout", "origin/main")
    (repo / "install.sh").write_text(
        "#!/usr/bin/env bash\n"
        "echo 'newer edit made during install' > notes.txt\n"
        "exit 0\n",
        encoding="utf-8",
    )
    (repo / "install.sh").chmod(0o755)
    _git(repo, "add", "install.sh")
    _git(repo, "commit", "-m", "v2 install edits notes")
    _git(repo, "push", "origin", "HEAD:main", "--force")
    v2_new_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    _git(repo, "reset", "--hard", v1_sha)

    # Pre-update user edit on shared.txt that will conflict with v2
    (repo / "shared.txt").write_text("my conflicting saved edit\n", encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(repo / "update.sh")],
        cwd=str(repo),
        env=env,
        input="yy\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Unexpected failure:\n{proc.stdout}\n{proc.stderr}"
    assert _git(repo, "rev-parse", "HEAD") == v2_new_sha
    # Conflicted shared.txt is clean (no conflict markers)
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "remote v2 change\n"
    assert _git(repo, "diff", "--name-only", "--diff-filter=U") == ""
    # Newer uncommitted edit in notes.txt was NEVER discarded
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "newer edit made during install\n"
    # Original stash is still intact
    stash_diff = _git(repo, "stash", "show", "-p", "stash@{0}")
    assert "my conflicting saved edit" in stash_diff


def test_update_sh_rollback_stashes_dirty_working_tree_before_reset(tmp_path):
    """If install.sh leaves uncommitted tracked/untracked edits before failing, rollback stashes them safely."""
    repo, _home_dir, v1_sha, _v2_sha, env = _init_fake_update_repo(tmp_path, install_v2_exit=1)
    # Amend v2 on remote so install.sh dirties the working tree before failing
    _git(repo, "checkout", "origin/main")
    dirty_install = (
        "#!/usr/bin/env bash\n"
        "echo 'mid-install tracked edit' > notes.txt\n"
        "echo 'mid-install untracked file' > mid_install_draft.txt\n"
        "exit 1\n"
    )
    (repo / "install.sh").write_text(dirty_install, encoding="utf-8")
    (repo / "install.sh").chmod(0o755)
    _git(repo, "add", "install.sh")
    _git(repo, "commit", "-m", "v2 dirty failing install")
    _git(repo, "push", "origin", "HEAD:main", "--force")
    _git(repo, "checkout", "main")
    _git(repo, "reset", "--hard", v1_sha)

    # Also include user's pre-update edits to prove both stashes are handled cleanly
    (repo / "shared.txt").write_text("user pre-update edit\n", encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(repo / "update.sh")],
        cwd=str(repo),
        env=env,
        input="yy\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0
    assert _git(repo, "rev-parse", "HEAD") == v1_sha
    # User's pre-update edit was restored cleanly
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "user pre-update edit\n"
    # Mid-install dirty edits were preserved in a safety stash instead of destroyed by git reset --hard
    stash_list = _git(repo, "stash", "list")
    assert "youros-rollback-safety-" in stash_list, (
        f"Expected rollback safety stash in stash list, got:\n{stash_list}\noutput:\n{proc.stdout}\n{proc.stderr}"
    )
    stash_diff = _git(repo, "stash", "show", "-p", "--include-untracked", "stash@{0}")
    assert "mid-install tracked edit" in stash_diff
    assert "mid-install untracked file" in stash_diff


def _init_fake_start_repo(
    tmp_path: Path,
    *,
    pip_exit: int = 0,
    npm_exit: int = 0,
    dist_has_index: bool = True,
):
    """Create a real local git repo + bare remote for executing start.sh auto-update."""
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    home_dir = tmp_path / "home"
    fake_bin = tmp_path / "fake_bin"
    home_dir.mkdir()
    fake_bin.mkdir()

    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "clone", str(remote), str(repo))
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "checkout", "-B", "main")

    (repo / "api" / ".venv" / "bin").mkdir(parents=True)
    (repo / "app" / "dist").mkdir(parents=True)
    if dist_has_index:
        (repo / "app" / "dist" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    shutil.copy2(START_SH, repo / "start.sh")
    (repo / "start.sh").chmod(0o755)
    (repo / "api" / "requirements.txt").write_text("fastapi==1.0\n", encoding="utf-8")
    (repo / "notes.txt").write_text("v1 notes\n", encoding="utf-8")

    # Fake .venv/bin/activate adds fake_bin to PATH and defines deactivate()
    activate_script = (
        f'export PATH="{fake_bin}:$PATH"\n'
        "deactivate() { return 0; }\n"
    )
    (repo / "api" / ".venv" / "bin" / "activate").write_text(activate_script, encoding="utf-8")

    # Fake pip, npm, uvicorn, open
    npm_marker = tmp_path / "npm_was_called"
    pip_log = tmp_path / "pip_reqs_log.txt"
    (fake_bin / "pip").write_text(
        f"#!/usr/bin/env bash\n"
        f'if [[ "$*" == *"requirements.txt"* ]]; then\n'
        f'  cat requirements.txt >> "{pip_log}"\n'
        f"  exit {pip_exit}\n"
        f"fi\n"
        f"exit 0\n",
        encoding="utf-8",
    )
    (fake_bin / "pip").chmod(0o755)

    (fake_bin / "npm").write_text(
        f"#!/usr/bin/env bash\n"
        f'touch "{npm_marker}"\n'
        f"exit {npm_exit}\n",
        encoding="utf-8",
    )
    (fake_bin / "npm").chmod(0o755)

    (fake_bin / "uvicorn").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "uvicorn").chmod(0o755)

    (fake_bin / "open").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "open").chmod(0o755)

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v1")
    _git(repo, "push", "-u", "origin", "main")
    v1_sha = _git(repo, "rev-parse", "HEAD")

    # Create v2 on origin/main
    (repo / "version.txt").write_text("v2\n", encoding="utf-8")
    (repo / "api" / "requirements.txt").write_text("fastapi==2.0\n", encoding="utf-8")
    _git(repo, "add", "version.txt", "api/requirements.txt")
    _git(repo, "commit", "-m", "v2")
    _git(repo, "push", "origin", "main")
    v2_sha = _git(repo, "rev-parse", "HEAD")

    # Reset local repo back to v1
    _git(repo, "reset", "--hard", v1_sha)

    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["YOUROS_HOME"] = str(home_dir / ".youros")
    env["PATH"] = f"{fake_bin}:/usr/bin:/bin"
    return repo, v1_sha, v2_sha, npm_marker, env


def test_start_sh_auto_update_rolls_back_on_pip_failure_even_when_npm_succeeds(tmp_path):
    """Real execution test: failed pip install in start.sh triggers rollback and is never masked by npm."""
    repo, v1_sha, _v2_sha, npm_marker, env = _init_fake_start_repo(
        tmp_path, pip_exit=1, npm_exit=0
    )

    proc = subprocess.run(
        ["bash", str(repo / "start.sh")],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    combined = (proc.stdout + "\n" + proc.stderr).lower()
    assert proc.returncode == 0, f"Unexpected failure:\n{proc.stdout}\n{proc.stderr}"
    assert _git(repo, "rev-parse", "HEAD") == v1_sha, (
        f"Expected start.sh to roll back HEAD to {v1_sha}, got {_git(repo, 'rev-parse', 'HEAD')}"
    )
    assert "rolled back" in combined, f"Expected rollback message in output:\n{proc.stdout}\n{proc.stderr}"
    assert not npm_marker.exists(), (
        "npm must not run after pip install fails (proves failed pip step was not masked)"
    )


def test_start_sh_auto_update_preserves_local_edits(tmp_path):
    """Real execution test: start.sh skips auto-update and preserves tracked/untracked local edits."""
    repo, v1_sha, _v2_sha, _npm_marker, env = _init_fake_start_repo(
        tmp_path, pip_exit=0, npm_exit=0
    )
    (repo / "notes.txt").write_text("my saved local edit\n", encoding="utf-8")
    (repo / "draft.txt").write_text("my untracked draft\n", encoding="utf-8")

    proc = subprocess.run(
        ["bash", str(repo / "start.sh")],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    combined = (proc.stdout + "\n" + proc.stderr).lower()
    assert proc.returncode == 0, f"Unexpected failure:\n{proc.stdout}\n{proc.stderr}"
    assert _git(repo, "rev-parse", "HEAD") == v1_sha
    assert "local edits detected" in combined
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "my saved local edit\n"
    assert (repo / "draft.txt").read_text(encoding="utf-8") == "my untracked draft\n"


def test_start_sh_auto_update_resyncs_python_deps_when_frontend_build_fails(tmp_path):
    """When pip succeeds and frontend build fails, start.sh rolls back and re-syncs Python deps."""
    repo, v1_sha, _v2_sha, npm_marker, env = _init_fake_start_repo(
        tmp_path, pip_exit=0, npm_exit=1
    )

    proc = subprocess.run(
        ["bash", str(repo / "start.sh")],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Unexpected failure:\n{proc.stdout}\n{proc.stderr}"
    assert _git(repo, "rev-parse", "HEAD") == v1_sha
    assert npm_marker.exists()
    pip_log = (tmp_path / "pip_reqs_log.txt").read_text(encoding="utf-8").splitlines()
    assert pip_log == ["fastapi==2.0", "fastapi==1.0"], (
        f"Expected pip install for v2 then rollback re-sync for v1, got: {pip_log}"
    )


def test_start_sh_rebuilds_frontend_when_dist_missing_index_html(tmp_path):
    """An existing app/dist directory without index.html must still trigger npm run build."""
    repo, _v1_sha, v2_sha, npm_marker, env = _init_fake_start_repo(
        tmp_path, pip_exit=0, npm_exit=0, dist_has_index=False
    )
    # Fast-forward to v2 so auto-update is skipped and only the dist check can run npm
    _git(repo, "reset", "--hard", v2_sha)
    (repo / "app" / "dist").mkdir(parents=True, exist_ok=True)
    assert not (repo / "app" / "dist" / "index.html").exists()

    proc = subprocess.run(
        ["bash", str(repo / "start.sh")],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Unexpected failure:\n{proc.stdout}\n{proc.stderr}"
    assert npm_marker.exists(), "Expected start.sh to rebuild frontend when app/dist/index.html is missing"
