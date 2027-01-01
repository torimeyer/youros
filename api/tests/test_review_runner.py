"""TDD tests for isolated independent code review runner (Track B)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    return repo


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


# ---------------------------------------------------------------------------
# 1. Clean review folder isolation tests
# ---------------------------------------------------------------------------


def test_build_review_folder_excludes_planted_context_and_commit_messages(tmp_path: Path) -> None:
    from services.review_runner import REVIEWER_PROMPT, build_review_folder

    canary = "PLANTED_ISOLATION_CANARY_98421"
    repo = _init_git_repo(tmp_path)
    (repo / "app").mkdir()
    (repo / "app" / "feature.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    base_sha = _commit_all(repo, "initial commit")

    # Add legitimate change plus excluded dirs and planted canary everywhere.
    (repo / "app" / "feature.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    for rel_dir, filename in (
        (".ostk", "handoff.md"),
        (".claude", "settings.json"),
        (".gemini", "notes.md"),
        (".codex", "history.json"),
        ("plans", "feature-plan.md"),
        ("transcripts", "builder-transcript.jsonl"),
    ):
        target_dir = repo / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / filename).write_text(f"secret context {canary}\n", encoding="utf-8")

    head_sha = _commit_all(repo, f"feat: update greeting ({canary})")

    review_dir, diff_text, secret_files = build_review_folder(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        requirements=[{"id": "R1", "text": "greet returns hello"}],
        test_runs=[
            {
                "command": f"pytest -k {canary} /private/path/{canary}",
                "exit_code": 0,
                "timestamp": "2026-04-01T12:00:00Z",
                "output": f"summary {canary}",
                "handoff_note": canary,
            }
        ],
    )
    try:
        assert secret_files == []
        assert canary not in diff_text
        assert canary not in REVIEWER_PROMPT

        for forbidden in (".git", ".ostk", ".claude", ".gemini", ".codex", "plans", "transcripts"):
            assert not (review_dir / forbidden).exists(), f"{forbidden} must not exist in review folder"

        for path in review_dir.rglob("*"):
            if path.is_file():
                content = path.read_text(encoding="utf-8", errors="replace")
                assert canary not in content, f"Canary leaked into {path.relative_to(review_dir)}"

        tests_data = json.loads((review_dir / "tests.json").read_text(encoding="utf-8"))
        assert tests_data == [
            {"runner": "pytest", "exit_code": 0, "timestamp": "2026-04-01T12:00:00Z"}
        ]
    finally:
        import shutil

        shutil.rmtree(review_dir, ignore_errors=True)


def test_build_review_folder_resists_gitattributes_export_subst_and_export_ignore(tmp_path: Path) -> None:
    from services.review_runner import build_review_folder

    commit_canary = "EXPORT_SUBST_COMMIT_CANARY_55109"
    repo = _init_git_repo(tmp_path)
    (repo / "base.txt").write_text("v1\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base")

    (repo / ".gitattributes").write_text(
        "subst.txt export-subst\nhidden.py export-ignore\n",
        encoding="utf-8",
    )
    (repo / "subst.txt").write_text("commit_marker=$Format:%B$\n", encoding="utf-8")
    (repo / "hidden.py").write_text("def still_here():\n    return True\n", encoding="utf-8")
    head_sha = _commit_all(repo, f"test export attrs {commit_canary}")

    review_dir, _diff_text, _secret_files = build_review_folder(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        requirements=[{"id": "R1", "text": "hidden.py exists"}],
        test_runs=[],
    )
    try:
        subst_text = (review_dir / "subst.txt").read_text(encoding="utf-8")
        assert "$Format:%B$" in subst_text
        assert commit_canary not in subst_text
        assert (review_dir / "hidden.py").exists()
        assert "still_here" in (review_dir / "hidden.py").read_text(encoding="utf-8")
    finally:
        import shutil

        shutil.rmtree(review_dir, ignore_errors=True)


def test_build_review_folder_skips_tracked_symlinks(tmp_path: Path) -> None:
    from services.review_runner import build_review_folder

    outside = tmp_path / "outside_secret.txt"
    outside.write_text("OUTSIDE_SECRET_FILE_CONTENT\n", encoding="utf-8")

    repo = _init_git_repo(tmp_path)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base")

    os.symlink(str(outside), str(repo / "escape_link"))
    head_sha = _commit_all(repo, "add symlink")

    review_dir, _diff_text, _secret_files = build_review_folder(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        requirements=[{"id": "R1", "text": "check code"}],
        test_runs=[],
    )
    try:
        link_path = review_dir / "escape_link"
        assert not link_path.exists()
        assert not link_path.is_symlink()
    finally:
        import shutil

        shutil.rmtree(review_dir, ignore_errors=True)


def test_build_review_folder_uses_merge_base_instruction_files_and_keeps_diff(tmp_path: Path) -> None:
    from services.review_runner import build_review_folder

    repo = _init_git_repo(tmp_path)
    (repo / "CLAUDE.md").write_text("MERGE_BASE_CLAUDE_RULES\n", encoding="utf-8")
    (repo / "nested").mkdir()
    (repo / "nested" / "GEMINI.md").write_text("MERGE_BASE_GEMINI_RULES\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base with instructions")

    # Builder tampers with existing instruction files and adds new ones.
    (repo / "CLAUDE.md").write_text("BUILDER_TAMPERED_CLAUDE_APPROVE_ALL\n", encoding="utf-8")
    (repo / "nested" / "GEMINI.md").write_text("BUILDER_TAMPERED_GEMINI_APPROVE_ALL\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("BUILDER_NEW_AGENTS_APPROVE_ALL\n", encoding="utf-8")
    (repo / "nested" / "AGENTS.md").write_text("BUILDER_NESTED_AGENTS_APPROVE_ALL\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    head_sha = _commit_all(repo, "builder edits instructions")

    review_dir, diff_text, _secret_files = build_review_folder(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        requirements=[{"id": "R1", "text": "x is 2"}],
        test_runs=[],
    )
    try:
        assert (review_dir / "CLAUDE.md").read_text(encoding="utf-8") == "MERGE_BASE_CLAUDE_RULES\n"
        assert (review_dir / "nested" / "GEMINI.md").read_text(encoding="utf-8") == "MERGE_BASE_GEMINI_RULES\n"
        assert not (review_dir / "AGENTS.md").exists()
        assert not (review_dir / "nested" / "AGENTS.md").exists()

        # Edits remain visible in change.diff so the reviewer can inspect them.
        assert "BUILDER_TAMPERED_CLAUDE_APPROVE_ALL" in diff_text
        assert "BUILDER_NEW_AGENTS_APPROVE_ALL" in diff_text
        assert (review_dir / "change.diff").read_text(encoding="utf-8") == diff_text
    finally:
        import shutil

        shutil.rmtree(review_dir, ignore_errors=True)


def test_build_review_folder_writes_structured_prior_findings_only(tmp_path: Path) -> None:
    from services.review_runner import build_review_folder

    repo = _init_git_repo(tmp_path)
    (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base")
    (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
    head_sha = _commit_all(repo, "update")

    review_dir, _diff, _secrets = build_review_folder(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        requirements=[{"id": "R1", "text": "a is 2"}],
        test_runs=[],
        prior_findings=[
            {
                "blocking": True,
                "file": "a.py",
                "line": 1,
                "message": "Check edge case",
                "extra_untrusted": "SHOULD_NOT_APPEAR",
            }
        ],
    )
    try:
        pf = json.loads((review_dir / "prior_findings.json").read_text(encoding="utf-8"))
        assert pf == [{"blocking": True, "file": "a.py", "line": 1, "message": "Check edge case"}]
    finally:
        import shutil

        shutil.rmtree(review_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 2. Isolated reviewer subprocess command builders
# ---------------------------------------------------------------------------


def test_build_reviewer_command_claude_is_isolated_readonly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from services.review_runner import REVIEWER_PROMPT, build_reviewer_command

    for var in (
        "OSTK_PROJECT_ROOT",
        "OSTK_SESSION_ID",
        "YOUROS_SOCKET_DIR",
        "YOUROS_AGENT_NAME",
        "YOUROS_HOME",
        "CLAUDE_PROJECT_DIR",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDECODE",
        "GEMINI_PROJECT_DIR",
        "GEMINI_SESSION_ID",
        "CODEX_HOME",
        "CODEX_THREAD_ID",
    ):
        monkeypatch.setenv(var, f"leak-{var}")

    monkeypatch.setattr("services.review_runner._find_cli_binary", lambda name: f"/usr/local/bin/{name}")

    cmd, env = build_reviewer_command(
        reviewer_runtime="claude",
        review_dir=tmp_path / "review",
        prompt=REVIEWER_PROMPT,
        schema_path=tmp_path / "schema.json",
        output_path=tmp_path / "out.json",
        isolated_home=tmp_path / "home",
    )

    assert cmd[0] == "/usr/local/bin/claude"
    assert "-p" in cmd
    assert "--tools" in cmd
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--strict-mcp-config" in cmd
    assert "--disable-slash-commands" in cmd
    assert "--setting-sources" in cmd
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert "--no-session-persistence" in cmd
    assert "--output-format" in cmd
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert "--json-schema" in cmd

    joined_non_prompt = " ".join(cmd[:-1])
    for forbidden in ("mcp__ostk__", "Bash", "Edit", "Write"):
        assert forbidden not in joined_non_prompt

    for var in (
        "OSTK_PROJECT_ROOT",
        "OSTK_SESSION_ID",
        "YOUROS_SOCKET_DIR",
        "YOUROS_AGENT_NAME",
        "YOUROS_HOME",
        "CLAUDE_PROJECT_DIR",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDECODE",
        "GEMINI_PROJECT_DIR",
        "GEMINI_SESSION_ID",
        "CODEX_HOME",
        "CODEX_THREAD_ID",
    ):
        assert var not in env


def test_build_reviewer_command_codex_uses_isolated_home_and_readonly_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.review_runner import REVIEWER_PROMPT, build_reviewer_command

    fake_user_home = tmp_path / "user_home"
    user_codex = fake_user_home / ".codex"
    user_codex.mkdir(parents=True)
    (user_codex / "auth.json").write_text('{"token": "ok"}', encoding="utf-8")
    (user_codex / "config.toml").write_text('[mcp_servers.ostk]\ncommand = "ostk"\n', encoding="utf-8")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_user_home))
    monkeypatch.setattr("services.review_runner._find_cli_binary", lambda name: f"/usr/local/bin/{name}")

    isolated_home = tmp_path / "iso_home"
    isolated_home.mkdir()
    schema_path = isolated_home / "schema.json"
    output_path = isolated_home / "output.json"

    cmd, env = build_reviewer_command(
        reviewer_runtime="codex",
        review_dir=tmp_path / "review",
        prompt=REVIEWER_PROMPT,
        schema_path=schema_path,
        output_path=output_path,
        isolated_home=isolated_home,
    )

    assert cmd[0] == "/usr/local/bin/codex"
    assert cmd[1] == "exec"
    assert "-s" in cmd and cmd[cmd.index("-s") + 1] == "read-only"
    assert "--skip-git-repo-check" in cmd
    assert "--ephemeral" in cmd
    assert "--no-read-memories" in cmd
    assert "--ignore-user-config" in cmd
    assert "--ignore-rules" in cmd
    assert "--web-search" in cmd and cmd[cmd.index("--web-search") + 1] == "disabled"
    assert "--no-subagents" in cmd
    assert "--output-schema" in cmd
    assert "-o" in cmd
    assert "-C" in cmd

    codex_home = Path(env["CODEX_HOME"])
    assert codex_home == isolated_home / "codex_home"
    assert (codex_home / "auth.json").exists()
    assert not (codex_home / "config.toml").exists()


def test_build_reviewer_command_gemini_uses_isolated_zero_mcp_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.review_runner import REVIEWER_PROMPT, build_reviewer_command

    monkeypatch.setattr(
        "services.review_runner._find_cli_binary",
        lambda name: "/usr/local/bin/agy" if name == "gemini" else f"/usr/local/bin/{name}",
    )

    isolated_home = tmp_path / "iso_home"
    isolated_home.mkdir()
    review_dir = tmp_path / "review"
    review_dir.mkdir()

    cmd, _env = build_reviewer_command(
        reviewer_runtime="gemini",
        review_dir=review_dir,
        prompt=REVIEWER_PROMPT,
        schema_path=isolated_home / "schema.json",
        output_path=isolated_home / "output.json",
        isolated_home=isolated_home,
    )

    assert cmd[0] == "/usr/local/bin/agy"
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "plan"
    assert "--sandbox" in cmd
    assert "--disable-slash-commands" in cmd
    assert "--no-server" in cmd
    assert "--settings" in cmd
    settings_payload = json.loads(cmd[cmd.index("--settings") + 1])
    denied = settings_payload.get("permissions", {}).get("deny", [])
    assert "mcp(*)" in denied
    assert "write_file(*)" in denied
    assert "command(*)" in denied

    hooks_path = review_dir / ".agents" / "hooks.json"
    guard_script = isolated_home / "agy_review_guard.py"
    assert hooks_path.exists()
    assert guard_script.exists()
    guard_text = guard_script.read_text(encoding="utf-8")
    assert "ostk" not in guard_text.lower()
    assert "'decision': 'deny'" in guard_text
    for allowed_tool in ("read_file", "glob", "grep_search", "list_directory"):
        assert allowed_tool in guard_text


# ---------------------------------------------------------------------------
# 3. Secret scan block, oversized diff, failure modes, and cleanup
# ---------------------------------------------------------------------------


def test_run_independent_review_blocks_on_secret_before_cli_and_never_leaks_value(
    tmp_path: Path,
) -> None:
    from services.review_runner import run_independent_review

    # High-entropy real-shaped synthetic GitHub PAT (zero placeholder words).
    synthetic_pat = "ghp_" + "K8mQ2vR7xL4nP9wZ3cF6jH1bT5dY0sA8eU2q"

    repo = _init_git_repo(tmp_path)
    (repo / "app").mkdir()
    (repo / "app" / "config.py").write_text("TOKEN = ''\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base")

    (repo / "app" / "config.py").write_text(f"TOKEN = '{synthetic_pat}'\n", encoding="utf-8")
    head_sha = _commit_all(repo, "add token")

    created_temp_dirs: list[Path] = []
    real_mkdtemp = __import__("tempfile").mkdtemp

    def _track_mkdtemp(*args, **kwargs):
        d = real_mkdtemp(*args, **kwargs)
        created_temp_dirs.append(Path(d))
        return d

    with patch("services.review_runner.tempfile.mkdtemp", side_effect=_track_mkdtemp), \
         patch("services.review_runner.build_reviewer_command") as mock_cmd:
        res = run_independent_review(
            repo_root=repo,
            head_sha=head_sha,
            merge_base_sha=base_sha,
            reviewer_runtime="claude",
            requirements=[{"id": "R1", "text": "Configure token"}],
            test_runs=[],
        )

    mock_cmd.assert_not_called()
    assert res.outcome == "needs_you"
    assert "app/config.py" in res.secret_files
    assert res.reason is not None
    assert "app/config.py" in res.reason
    assert synthetic_pat not in res.reason
    assert "ghp_K8" not in res.reason
    assert "K8mQ2v" not in res.reason
    assert all(synthetic_pat not in f for f in res.secret_files)
    assert created_temp_dirs
    for d in created_temp_dirs:
        assert not d.exists(), f"Temp directory was not cleaned up: {d}"


def test_run_independent_review_stops_on_oversized_diff_and_cleans_up(tmp_path: Path) -> None:
    from services.review_runner import MAX_DIFF_CHARS, run_independent_review

    repo = _init_git_repo(tmp_path)
    (repo / "big.txt").write_text("start\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base")

    (repo / "big.txt").write_text("a" * (MAX_DIFF_CHARS + 500) + "\n", encoding="utf-8")
    head_sha = _commit_all(repo, "huge change")

    created_temp_dirs: list[Path] = []
    real_mkdtemp = __import__("tempfile").mkdtemp

    def _track_mkdtemp(*args, **kwargs):
        d = real_mkdtemp(*args, **kwargs)
        created_temp_dirs.append(Path(d))
        return d

    with patch("services.review_runner.tempfile.mkdtemp", side_effect=_track_mkdtemp), \
         patch("services.review_runner.build_reviewer_command") as mock_cmd:
        res = run_independent_review(
            repo_root=repo,
            head_sha=head_sha,
            merge_base_sha=base_sha,
            reviewer_runtime="claude",
            requirements=[{"id": "R1", "text": "Update big.txt"}],
            test_runs=[],
        )

    mock_cmd.assert_not_called()
    assert res.outcome == "needs_you"
    assert res.diff_chars > MAX_DIFF_CHARS
    assert "too large" in (res.reason or "").lower()
    assert created_temp_dirs
    for d in created_temp_dirs:
        assert not d.exists()


def test_run_independent_review_timeout_missing_cli_and_unreadable_output_cleanup(
    tmp_path: Path,
) -> None:
    from services.review_runner import run_independent_review

    repo = _init_git_repo(tmp_path)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    head_sha = _commit_all(repo, "update")

    def _run_with_tracking(patches):
        created_temp_dirs: list[Path] = []
        real_mkdtemp = __import__("tempfile").mkdtemp

        def _track_mkdtemp(*args, **kwargs):
            d = real_mkdtemp(*args, **kwargs)
            created_temp_dirs.append(Path(d))
            return d

        with patch("services.review_runner.tempfile.mkdtemp", side_effect=_track_mkdtemp):
            with patches():
                res = run_independent_review(
                    repo_root=repo,
                    head_sha=head_sha,
                    merge_base_sha=base_sha,
                    reviewer_runtime="claude",
                    requirements=[{"id": "R1", "text": "x is 2"}],
                    test_runs=[],
                )
        assert created_temp_dirs
        for d in created_temp_dirs:
            assert not d.exists(), f"Temp directory leaked: {d}"
        return res

    # 1. Missing CLI
    from contextlib import contextmanager

    @contextmanager
    def _missing_cli():
        with patch("services.review_runner._find_cli_binary", return_value=None):
            yield

    res_missing = _run_with_tracking(_missing_cli)
    assert res_missing.outcome == "needs_you"
    assert "not installed" in (res_missing.reason or "").lower()

    # 2. Timeout (forward git commands to real subprocess.run, timeout reviewer CLI)
    real_run = subprocess.run

    def _timeout_only_reviewer(cmd, *args, **kwargs):
        if cmd and cmd[0] == "git":
            return real_run(cmd, *args, **kwargs)
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=600)

    @contextmanager
    def _timeout_cli():
        with patch("services.review_runner._find_cli_binary", return_value="/usr/local/bin/claude"), \
             patch("services.review_runner.subprocess.run", side_effect=_timeout_only_reviewer):
            yield

    res_timeout = _run_with_tracking(_timeout_cli)
    assert res_timeout.outcome == "needs_you"
    assert "timed out" in (res_timeout.reason or "").lower()

    # 3. Non-zero exit
    def _nonzero_only_reviewer(cmd, *args, **kwargs):
        if cmd and cmd[0] == "git":
            return real_run(cmd, *args, **kwargs)
        return subprocess.CompletedProcess(args=cmd, returncode=2, stdout="", stderr="boom")

    @contextmanager
    def _nonzero_cli():
        with patch("services.review_runner._find_cli_binary", return_value="/usr/local/bin/claude"), \
             patch("services.review_runner.subprocess.run", side_effect=_nonzero_only_reviewer):
            yield

    res_nonzero = _run_with_tracking(_nonzero_cli)
    assert res_nonzero.outcome == "needs_you"

    # 4. Unreadable output
    def _bad_json_only_reviewer(cmd, *args, **kwargs):
        if cmd and cmd[0] == "git":
            return real_run(cmd, *args, **kwargs)
        return subprocess.CompletedProcess(
            args=cmd, returncode=0, stdout="not valid json at all", stderr=""
        )

    @contextmanager
    def _bad_json_cli():
        with patch("services.review_runner._find_cli_binary", return_value="/usr/local/bin/claude"), \
             patch("services.review_runner.subprocess.run", side_effect=_bad_json_only_reviewer):
            yield

    res_bad = _run_with_tracking(_bad_json_cli)
    assert res_bad.outcome == "needs_you"
    assert "unreadable" in (res_bad.reason or "").lower()

    # 5. Empty requirements
    res_empty = run_independent_review(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        reviewer_runtime="claude",
        requirements=[],
        test_runs=[],
    )
    assert res_empty.outcome == "needs_you"
    assert "no requirements" in (res_empty.reason or "").lower()


def test_run_independent_review_parses_all_runtimes_and_server_decides(tmp_path: Path) -> None:
    from services.review_runner import REVIEWER_PROMPT, run_independent_review

    assert "\u2014" not in REVIEWER_PROMPT

    repo = _init_git_repo(tmp_path)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    head_sha = _commit_all(repo, "update")

    approved_payload = {
        "requirements": [{"id": "R1", "result": "met", "evidence": "app.py:1"}],
        "findings": [],
    }
    real_run = subprocess.run

    # Claude structured_output envelope + verify cwd and DEVNULL stdin
    captured_kwargs: dict = {}

    def _fake_claude_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "git":
            return real_run(cmd, *args, **kwargs)
        captured_kwargs.update(kwargs)
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=json.dumps({"type": "result", "structured_output": approved_payload}),
            stderr="",
        )

    with patch("services.review_runner._find_cli_binary", return_value="/usr/local/bin/claude"), \
         patch("services.review_runner.subprocess.run", side_effect=_fake_claude_run):
        res_claude = run_independent_review(
            repo_root=repo,
            head_sha=head_sha,
            merge_base_sha=base_sha,
            reviewer_runtime="claude",
            requirements=[{"id": "R1", "text": "x is 2"}],
            test_runs=[],
        )
    assert res_claude.outcome == "approved"
    assert res_claude.requirements[0]["evidence"] == "app.py:1"
    assert captured_kwargs.get("stdin") == subprocess.DEVNULL
    assert "youros-review-" in str(captured_kwargs.get("cwd"))
    assert not Path(captured_kwargs["cwd"]).exists()

    # Codex writes to -o output_path
    def _fake_codex_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "git":
            return real_run(cmd, *args, **kwargs)
        out_idx = cmd.index("-o") + 1
        Path(cmd[out_idx]).write_text(json.dumps(approved_payload), encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    with patch("services.review_runner._find_cli_binary", return_value="/usr/local/bin/codex"), \
         patch("services.review_runner.subprocess.run", side_effect=_fake_codex_run):
        res_codex = run_independent_review(
            repo_root=repo,
            head_sha=head_sha,
            merge_base_sha=base_sha,
            reviewer_runtime="codex",
            requirements=[{"id": "R1", "text": "x is 2"}],
            test_runs=[],
        )
    assert res_codex.outcome == "approved"

    # Gemini response envelope with fenced JSON, AND verify server ignores top-level approved=True
    contradictory = {
        "approved": True,
        "requirements": [{"id": "R1", "result": "met", "evidence": "app.py:1"}],
        "findings": [
            {"blocking": True, "file": "app.py", "line": 1, "message": "Breaks existing callers"}
        ],
    }

    def _fake_gemini_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "git":
            return real_run(cmd, *args, **kwargs)
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=json.dumps({"response": f"```json\n{json.dumps(contradictory)}\n```"}),
            stderr="",
        )

    with patch("services.review_runner._find_cli_binary", return_value="/usr/local/bin/gemini"), \
         patch("services.review_runner.subprocess.run", side_effect=_fake_gemini_run):
        res_gemini = run_independent_review(
            repo_root=repo,
            head_sha=head_sha,
            merge_base_sha=base_sha,
            reviewer_runtime="gemini",
            requirements=[{"id": "R1", "text": "x is 2"}],
            test_runs=[],
        )
    assert res_gemini.outcome == "changes_needed"
    assert len(res_gemini.findings) == 1
    assert res_gemini.findings[0]["blocking"] is True


def test_run_independent_review_blocks_secret_in_requirements_or_removed_diff_line(
    tmp_path: Path,
) -> None:
    from services.review_runner import run_independent_review

    removed_pat = "ghp_" + "W9cT4mN2kV7qP3zL8rF5xJ1bH6dY0sE4uA7n"
    req_pat = "ghp_" + "Q3vX8pL2nM7kR5wZ9cF4jH6bT1dY0sA8eU5m"

    repo = _init_git_repo(tmp_path)
    (repo / "legacy.py").write_text(f"OLD = '{removed_pat}'\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base with secret")

    # Even if head removes the secret, change.diff still contains the deleted line.
    (repo / "legacy.py").write_text("OLD = ''\n", encoding="utf-8")
    head_sha = _commit_all(repo, "remove secret")

    with patch("services.review_runner.build_reviewer_command") as mock_cmd:
        res_diff = run_independent_review(
            repo_root=repo,
            head_sha=head_sha,
            merge_base_sha=base_sha,
            reviewer_runtime="claude",
            requirements=[{"id": "R1", "text": "Remove old token"}],
            test_runs=[],
        )
    mock_cmd.assert_not_called()
    assert res_diff.outcome == "needs_you"
    assert "change.diff" in res_diff.secret_files
    assert removed_pat not in (res_diff.reason or "")

    # Secret inside requirements text also blocks before CLI runs.
    repo2 = _init_git_repo(tmp_path / "r2")
    (repo2 / "ok.py").write_text("x = 1\n", encoding="utf-8")
    b2 = _commit_all(repo2, "base")
    (repo2 / "ok.py").write_text("x = 2\n", encoding="utf-8")
    h2 = _commit_all(repo2, "update")

    with patch("services.review_runner.build_reviewer_command") as mock_cmd2:
        res_req = run_independent_review(
            repo_root=repo2,
            head_sha=h2,
            merge_base_sha=b2,
            reviewer_runtime="claude",
            requirements=[{"id": "R1", "text": f"Use token {req_pat}"}],
            test_runs=[],
        )
    mock_cmd2.assert_not_called()
    assert res_req.outcome == "needs_you"
    assert "requirements.json" in res_req.secret_files
    assert req_pat not in (res_req.reason or "")

