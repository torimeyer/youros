"""Tests for Antigravity (agy) Gemini reviews and unified signed-in Codex reviews."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.fake_cli import write_fake_cli


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _make_committed_change(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "feature.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "set value to 2")
    head_sha = _git(repo, "rev-parse", "HEAD")
    return repo, base_sha, head_sha


def _make_executable(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_find_cli_binary_gemini_discovers_agy_via_which_and_macos_paths_never_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import review_runner

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.delenv("ANTIGRAVITY_CLI_PATH", raising=False)
    monkeypatch.delenv("YOUROS_BIN_DIR", raising=False)

    # Put old gemini CLI on PATH, with no agy anywhere.
    legacy_bin_dir = tmp_path / "legacy_bin"
    _make_executable(legacy_bin_dir / "gemini")
    monkeypatch.setenv("PATH", str(legacy_bin_dir))
    monkeypatch.setattr("services.cli_paths.extra_cli_dirs", lambda: [legacy_bin_dir])
    monkeypatch.setattr(
        review_runner,
        "_antigravity_extra_dirs",
        lambda: [
            fake_home / ".local" / "bin",
            tmp_path / "Applications" / "Antigravity.app" / "Contents" / "Resources" / "app" / "bin",
            fake_home / ".antigravity" / "bin",
        ],
    )

    assert review_runner._find_cli_binary("gemini") is None

    # 1. Discoverable via ~/.antigravity/bin/agy fallback
    dot_agy = _make_executable(fake_home / ".antigravity" / "bin" / "agy")
    assert review_runner._find_cli_binary("gemini") == str(dot_agy)

    # 2. Discoverable via /Applications/Antigravity.app/Contents/Resources/app/bin/agy
    app_agy = _make_executable(
        tmp_path / "Applications" / "Antigravity.app" / "Contents" / "Resources" / "app" / "bin" / "agy"
    )
    assert review_runner._find_cli_binary("gemini") == str(app_agy)

    # 3. Discoverable via shutil.which("agy") on PATH
    path_bin_dir = tmp_path / "path_bin"
    path_agy = _make_executable(path_bin_dir / "agy")
    monkeypatch.setenv("PATH", f"{path_bin_dir}{os.pathsep}{legacy_bin_dir}")
    assert review_runner._find_cli_binary("gemini") == str(path_agy)

    # 4. Explicit ANTIGRAVITY_CLI_PATH override takes top priority
    override_agy = _make_executable(tmp_path / "override" / "agy")
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(override_agy))
    assert review_runner._find_cli_binary("gemini") == str(override_agy)


def test_build_reviewer_command_gemini_invokes_agy_locked_down_with_read_guard_and_no_paid_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.review_runner import REVIEWER_PROMPT, build_reviewer_command

    fake_agy = _make_executable(tmp_path / "bin" / "agy")
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(fake_agy))
    monkeypatch.setenv("GEMINI_API_KEY", "AI" + "za-paid-key-must-be-stripped")
    monkeypatch.setenv("GOOGLE_API_KEY", "AI" + "za-google-key-must-be-stripped")
    monkeypatch.setenv("CUSTOM_SERVICE_TOKEN", "secret-token-must-be-stripped")
    monkeypatch.setenv("OSTK_SESSION_ID", "leak-session")

    review_dir = tmp_path / "review"
    review_dir.mkdir()
    (review_dir / "feature.py").write_text("VALUE = 2\n", encoding="utf-8")
    (review_dir / "requirements.json").write_text('[{"id": "R1", "text": "VALUE is 2"}]\n', encoding="utf-8")

    isolated_home = tmp_path / "iso_home"
    isolated_home.mkdir()

    cmd, env = build_reviewer_command(
        reviewer_runtime="gemini",
        review_dir=review_dir,
        prompt=REVIEWER_PROMPT,
        schema_path=isolated_home / "schema.json",
        output_path=isolated_home / "output.json",
        isolated_home=isolated_home,
    )

    assert Path(cmd[0]).name.startswith("agy")
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "plan"
    assert "--sandbox" in cmd
    assert "--disable-slash-commands" in cmd
    assert "--no-server" in cmd
    assert "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "json"
    assert "-p" in cmd and REVIEWER_PROMPT in cmd[cmd.index("-p") + 1]
    assert not any("dangerously" in part for part in cmd)

    settings = json.loads(cmd[cmd.index("--settings") + 1])
    denied = set(settings["permissions"]["deny"])
    assert {
        "write_file(*)",
        "command(*)",
        "read_url(*)",
        "execute_url(*)",
        "download_url(*)",
        "mcp(*)",
    } <= denied

    for forbidden_env in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "CUSTOM_SERVICE_TOKEN", "OSTK_SESSION_ID"):
        assert forbidden_env not in env

    hooks_file = review_dir / ".agents" / "hooks.json"
    assert hooks_file.is_file()
    hooks_cfg = json.loads(hooks_file.read_text(encoding="utf-8"))
    hook_groups = next(iter(hooks_cfg.values()))["PreToolUse"]
    guard_script = isolated_home / "agy_review_guard.py"
    assert guard_script.is_file()
    assert str(guard_script) in hook_groups[0]["hooks"][0]["command"]

    def _run_guard(payload_obj: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(guard_script)],
            input=json.dumps(payload_obj),
            text=True,
            capture_output=True,
            check=False,
        )

    # Allowed read inside review_dir (both absolute and relative)
    ok_abs = _run_guard({"toolCall": {"name": "read_file", "args": {"Path": str(review_dir / "feature.py")}}})
    assert ok_abs.returncode == 0 and ok_abs.stdout.strip() == ""

    ok_rel = _run_guard({"toolCall": {"name": "read_file", "args": {"Path": "requirements.json"}}})
    assert ok_rel.returncode == 0 and ok_rel.stdout.strip() == ""

    ok_grep = _run_guard({"toolCall": {"name": "grep_search", "args": {"SearchPath": str(review_dir)}}})
    assert ok_grep.returncode == 0 and ok_grep.stdout.strip() == ""

    # Denied outside review_dir, traversal, .agents hook inspection, write tools, and malformed input
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("secret\n", encoding="utf-8")
    for bad_payload in (
        {"toolCall": {"name": "read_file", "args": {"Path": str(outside_file)}}},
        {"toolCall": {"name": "read_file", "args": {"Path": "../outside.txt"}}},
        {"toolCall": {"name": "read_file", "args": {"Path": str(hooks_file)}}},
        {"toolCall": {"name": "write_file", "args": {"Path": str(review_dir / "feature.py")}}},
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}},
        {"toolCall": {"name": "read_file", "args": {"Path": "feature\x00.py"}}},
        "malformed",
    ):
        res = _run_guard(bad_payload)
        assert res.returncode == 0
        assert json.loads(res.stdout)["decision"] == "deny"


def test_gemini_review_runs_via_stand_in_agy_even_when_legacy_gemini_cli_marked_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.gemini_cli_provider import (
        is_gemini_cli_marked_unsupported,
        mark_gemini_cli_unsupported,
        reset_gemini_cli_unsupported_state,
    )
    from services.review_runner import run_independent_review

    repo, base_sha, head_sha = _make_committed_change(tmp_path)

    agy_script = tmp_path / "stand_in_agy.py"
    agy_script.write_text(
        "import json, os, pathlib, sys\n"
        "cwd = pathlib.Path(os.getcwd())\n"
        "assert (cwd / 'requirements.json').is_file()\n"
        "assert (cwd / 'change.diff').is_file()\n"
        "assert 'GEMINI_API_KEY' not in os.environ\n"
        "payload = {\n"
        "    'requirements': [{'id': 'R1', 'result': 'met', 'evidence': 'feature.py:1'}],\n"
        "    'findings': [],\n"
        "}\n"
        "print(json.dumps({'result': {'status': 'SUCCESS', 'response': json.dumps(payload)}}))\n",
        encoding="utf-8",
    )
    agy_bin = write_fake_cli(tmp_path, "agy", agy_script)
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(agy_bin))
    monkeypatch.setenv("GEMINI_API_KEY", "AI" + "za-should-not-pass-through")

    mark_gemini_cli_unsupported("IneligibleTierError: UNSUPPORTED_CLIENT")
    try:
        assert is_gemini_cli_marked_unsupported() is True
        res = run_independent_review(
            repo_root=repo,
            head_sha=head_sha,
            merge_base_sha=base_sha,
            reviewer_runtime="gemini",
            requirements=[{"id": "R1", "text": "VALUE is 2"}],
            test_runs=[{"command": "pytest -q", "exit_code": 0, "timestamp": "2026-12-31T12:00:00Z"}],
        )
        assert res.outcome == "approved"
        assert res.requirements[0]["result"] == "met"
        assert res.requirements[0]["evidence"] == "feature.py:1"
    finally:
        reset_gemini_cli_unsupported_state()


def test_gemini_review_unavailable_or_failed_agy_returns_plain_english_without_paid_key_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import review_runner
    from services.settings_store import settings_store

    repo, base_sha, head_sha = _make_committed_change(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "AI" + "za-paid-key-do-not-charge")
    monkeypatch.setenv("GOOGLE_API_KEY", "AI" + "za-paid-key-do-not-charge")
    settings_store.update({"gemini_plan_seen": True, "allow_paid_fallback": False})

    # 1. agy missing while legacy gemini exists on PATH: must NOT call legacy gemini or paid API
    legacy_marker = tmp_path / "legacy_gemini_called.txt"
    legacy_dir = tmp_path / "legacy_only"
    _make_executable(
        legacy_dir / "gemini",
        f"#!/bin/sh\necho called > '{legacy_marker}'\nexit 0\n",
    )
    monkeypatch.delenv("ANTIGRAVITY_CLI_PATH", raising=False)
    monkeypatch.setenv("PATH", f"{legacy_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr("services.cli_paths.extra_cli_dirs", lambda: [legacy_dir])
    monkeypatch.setattr(review_runner, "_antigravity_extra_dirs", lambda: [tmp_path / "no_agy_here"])

    missing_res = review_runner.run_independent_review(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        reviewer_runtime="gemini",
        requirements=[{"id": "R1", "text": "VALUE is 2"}],
        test_runs=[],
    )
    assert missing_res.outcome == "needs_you"
    assert "antigravity" in (missing_res.reason or "").lower()
    assert "not installed" in (missing_res.reason or "").lower()
    assert "\u2014" not in (missing_res.reason or "")
    assert not legacy_marker.exists()

    # 2. agy signed out
    signed_out_script = tmp_path / "agy_signed_out.py"
    signed_out_script.write_text(
        "import sys\n"
        "sys.stderr.write('Error: You are not logged into Antigravity. Run agy login.\\n')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    agy_signed_out = write_fake_cli(tmp_path / "so", "agy", signed_out_script)
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(agy_signed_out))

    so_res = review_runner.run_independent_review(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        reviewer_runtime="gemini",
        requirements=[{"id": "R1", "text": "VALUE is 2"}],
        test_runs=[],
    )
    assert so_res.outcome == "needs_you"
    assert "sign in" in (so_res.reason or "").lower()
    assert "antigravity" in (so_res.reason or "").lower()
    assert "\u2014" not in (so_res.reason or "")

    # 3. agy Google plan quota reached (JSON ERROR payload)
    quota_script = tmp_path / "agy_quota.py"
    quota_script.write_text(
        "import json\n"
        "print(json.dumps({'result': {'status': 'ERROR', 'error': 'RESOURCE_EXHAUSTED: quota'}}))\n",
        encoding="utf-8",
    )
    agy_quota = write_fake_cli(tmp_path / "qt", "agy", quota_script)
    monkeypatch.setenv("ANTIGRAVITY_CLI_PATH", str(agy_quota))

    qt_res = review_runner.run_independent_review(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        reviewer_runtime="gemini",
        requirements=[{"id": "R1", "text": "VALUE is 2"}],
        test_runs=[],
    )
    assert qt_res.outcome == "needs_you"
    assert "limit" in (qt_res.reason or "").lower()
    assert "\u2014" not in (qt_res.reason or "")


def test_codex_review_runs_with_youros_signin_only_without_codex_auth_json_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import chatgpt_sign_in
    from services.review_runner import run_independent_review
    from services.youros_paths import youros_home

    fake_home = tmp_path / "no_dot_codex_home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert not (fake_home / ".codex" / "auth.json").exists()

    youros_dir = tmp_path / "youros_home"
    youros_dir.mkdir()
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-paid-key-must-not-leak")
    monkeypatch.setenv("CODEX_API_KEY", "sk-codex-key-must-not-leak")

    chatgpt_sign_in._save(
        {
            "client_id": "client-1",
            "subject": "sub-1",
            "email": "Tori@Example.com",
            "access_token": "youros-plan-tok-99",
            "refresh_token": "refresh-tok-99",
            "expires_at": time.time() + 3600,
            "scopes": ["openid", "email", chatgpt_sign_in.PLAN_SCOPE],
        }
    )

    codex_observations = tmp_path / "codex_obs.json"
    codex_script = tmp_path / "stand_in_codex.py"
    codex_script.write_text(
        "import json, os, pathlib, sys\n"
        "argv = sys.argv[1:]\n"
        "out_path = pathlib.Path(argv[argv.index('-o') + 1])\n"
        f"obs_path = pathlib.Path({str(codex_observations)!r})\n"
        "codex_home = pathlib.Path(os.environ['CODEX_HOME'])\n"
        "obs_path.write_text(json.dumps({\n"
        "    'argv': argv,\n"
        "    'access_token': os.environ.get('ACCESS_TOKEN'),\n"
        "    'has_openai_key': 'OPENAI_API_KEY' in os.environ,\n"
        "    'has_codex_key': 'CODEX_API_KEY' in os.environ,\n"
        "    'codex_home': str(codex_home),\n"
        "    'auth_json_exists': (codex_home / 'auth.json').exists(),\n"
        "}))\n"
        "out_path.write_text(json.dumps({\n"
        "    'requirements': [{'id': 'R1', 'result': 'met', 'evidence': 'feature.py:1'}],\n"
        "    'findings': [],\n"
        "}))\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'thr-review-1', 'model': 'gpt-5-codex'}))\n"
        "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 250, 'output_tokens': 50}}))\n",
        encoding="utf-8",
    )
    codex_bin = write_fake_cli(tmp_path / "cx", "codex", codex_script)
    monkeypatch.setenv("CODEX_CLI_PATH", str(codex_bin))

    repo, base_sha, head_sha = _make_committed_change(tmp_path)
    res = run_independent_review(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        reviewer_runtime="codex",
        requirements=[{"id": "R1", "text": "VALUE is 2"}],
        test_runs=[],
    )

    assert res.outcome == "approved"
    obs = json.loads(codex_observations.read_text(encoding="utf-8"))
    assert obs["access_token"] == "youros-plan-tok-99"
    assert obs["has_openai_key"] is False
    assert obs["has_codex_key"] is False
    assert Path(obs["codex_home"]).resolve() == (youros_home() / "codex-home").resolve()
    assert obs["auth_json_exists"] is False
    assert "--json" in obs["argv"]
    assert 'model_provider="openai_chatgpt_plan"' in obs["argv"]
    assert 'model_providers.openai_chatgpt_plan.env_key="ACCESS_TOKEN"' in obs["argv"]


@pytest.mark.asyncio
async def test_codex_review_attributes_usage_and_quota_to_signed_in_account_email_in_usage_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from main import app
    from services import chatgpt_sign_in
    from services.review_runner import run_independent_review
    from services.usage_ledger import get_usage_ledger

    fake_home = tmp_path / "acct_home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    chatgpt_sign_in._save(
        {
            "client_id": "client-alice",
            "subject": "sub-alice",
            "email": "Alice@Example.com",
            "access_token": "alice-tok-123",
            "refresh_token": "alice-refresh-123",
            "expires_at": time.time() + 3600,
            "scopes": ["openid", "email", chatgpt_sign_in.PLAN_SCOPE],
        }
    )

    reset_epoch = int(time.time() + 3600)
    codex_script = tmp_path / "codex_usage_cli.py"
    codex_script.write_text(
        "import json, pathlib, sys\n"
        "argv = sys.argv[1:]\n"
        "out_path = pathlib.Path(argv[argv.index('-o') + 1])\n"
        "out_path.write_text(json.dumps({\n"
        "    'requirements': [{'id': 'R1', 'result': 'met', 'evidence': 'feature.py:1'}],\n"
        "    'findings': [],\n"
        "}))\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'thr-alice-rev', 'model': 'gpt-5-codex'}))\n"
        "print(json.dumps({\n"
        "    'type': 'turn.completed',\n"
        "    'usage': {\n"
        "        'input_tokens': 600,\n"
        "        'cached_input_tokens': 150,\n"
        "        'output_tokens': 90,\n"
        "        'reasoning_output_tokens': 20,\n"
        "    },\n"
        f"    'rate_limits': {{'plan_type': 'pro', 'primary': {{'used_percent': 27.5, 'resets_at': {reset_epoch}}}}},\n"
        "}))\n",
        encoding="utf-8",
    )
    codex_bin = write_fake_cli(tmp_path / "cx_usage", "codex", codex_script)
    monkeypatch.setenv("CODEX_CLI_PATH", str(codex_bin))

    repo, base_sha, head_sha = _make_committed_change(tmp_path)
    res = await asyncio.to_thread(
        run_independent_review,
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        reviewer_runtime="codex",
        requirements=[{"id": "R1", "text": "VALUE is 2"}],
        test_runs=[],
    )
    assert res.outcome == "approved"

    ledger = get_usage_ledger()
    events = ledger.query_events(provider="codex")
    assert len(events) == 1
    ev = events[0]
    assert ev["origin"] == "youros"
    assert ev["runtime"] == "codex_cli"
    assert ev["event_kind"] == "model_request"
    assert ev["model"] == "gpt-5-codex"
    assert ev["billing_method"] == "subscription"
    assert ev["new_input_tokens"] == 450
    assert ev["cache_read_tokens"] == 150
    assert ev["total_input_tokens"] == 600
    assert ev["output_tokens"] == 90
    assert ev["reasoning_tokens"] == 20
    assert ev["total_tokens"] == 690
    assert ev["diagnostic_note"] == "account:alice@example.com"

    alice_snaps = ledger.get_quota_snapshots("codex", account_key="alice@example.com")
    assert "five_hour" in alice_snaps
    assert alice_snaps["five_hour"]["used_percent"] == pytest.approx(27.5)
    assert alice_snaps["five_hour"]["plan_tier"] == "pro"
    assert ledger.get_quota_snapshots("codex", account_key="unattributed") == {}

    with patch("routers.usage._session_tokens", new=AsyncMock(return_value={})):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            alice_usage = (await client.get("/api/usage?refresh=true")).json()["codex"]
            alice_limits = (await client.get("/api/usage/model-limits")).json()["codex"]

    assert alice_usage["account_label"] == "Alice@Example.com"
    assert alice_usage["requests_today"] == 1
    assert alice_usage["tokens_today"] == 690
    assert alice_usage["plan_tier"] == "pro"
    assert alice_usage["quota_available"] is True
    assert alice_usage["quota_windows"][0]["used_percent"] == pytest.approx(27.5)

    top_model = alice_limits["model_limits"][0]
    assert top_model["model_id"] == "gpt-5-codex"
    assert top_model["five_hour"]["requests"] == 1
    assert top_model["five_hour"]["tokens"] == 690
    assert top_model["five_hour"]["scope"] == "provider_shared"
    assert top_model["five_hour"]["used_percent"] == pytest.approx(27.5)

    # Switching to Bob must not surface Alice's account-scoped quota snapshots.
    chatgpt_sign_in._save(
        {
            "client_id": "client-bob",
            "subject": "sub-bob",
            "email": "bob@example.com",
            "access_token": "bob-tok-456",
            "refresh_token": "bob-refresh-456",
            "expires_at": time.time() + 3600,
            "scopes": ["openid", "email", chatgpt_sign_in.PLAN_SCOPE],
        }
    )
    with patch("routers.usage._session_tokens", new=AsyncMock(return_value={})):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            bob_usage = (await client.get("/api/usage")).json()["codex"]
    assert bob_usage["account_label"] == "bob@example.com"
    assert bob_usage["quota_windows"] == []


def test_codex_review_broken_youros_signin_stops_with_reason_without_stale_file_or_paid_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import chatgpt_sign_in
    from services.review_runner import run_independent_review

    fake_home = tmp_path / "stale_home"
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".codex" / "auth.json").write_text('{"token": "stale-other-account"}', encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-paid-do-not-use")

    # Signed in to yourOS without plan permission (plan_off).
    chatgpt_sign_in._save(
        {
            "client_id": "client-plan-off",
            "subject": "sub-plan-off",
            "email": "tori@example.com",
            "access_token": "tok-no-plan",
            "refresh_token": "ref-no-plan",
            "expires_at": time.time() + 3600,
            "scopes": ["openid", "email"],
        }
    )

    called_marker = tmp_path / "codex_should_not_start.txt"
    codex_bin = _make_executable(
        tmp_path / "bin" / "codex",
        f"#!/bin/sh\necho started > '{called_marker}'\nexit 0\n",
    )
    monkeypatch.setenv("CODEX_CLI_PATH", str(codex_bin))

    repo, base_sha, head_sha = _make_committed_change(tmp_path)
    res = run_independent_review(
        repo_root=repo,
        head_sha=head_sha,
        merge_base_sha=base_sha,
        reviewer_runtime="codex",
        requirements=[{"id": "R1", "text": "VALUE is 2"}],
        test_runs=[],
    )
    assert res.outcome == "needs_you"
    assert "chatgpt" in (res.reason or "").lower()
    assert not called_marker.exists()
