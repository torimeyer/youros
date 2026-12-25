"""Tests for Track 0 Pillow dependency, Finder-safe CLI path resolution,
bundle-safe app paths, dynamic ostk socket resolution, and migrated callers.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# 1. Pillow dependency
# ---------------------------------------------------------------------------


def test_pillow_listed_in_requirements_and_importable():
    req_path = Path(__file__).resolve().parent.parent / "requirements.txt"
    text = req_path.read_text(encoding="utf-8")
    assert re.search(r"^\s*Pillow\s*>=\s*10\.0\.0", text, flags=re.MULTILINE), (
        "Pillow>=10.0.0 must be declared in api/requirements.txt"
    )
    import PIL.Image  # noqa: F401

    assert hasattr(PIL.Image, "open")


# ---------------------------------------------------------------------------
# 2. cli_paths: Finder-safe CLI binary resolver & subprocess env
# ---------------------------------------------------------------------------


def _make_exec(path: Path, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    path.chmod(mode)
    return path


def test_is_safe_executable_enforces_file_exec_and_not_world_writable(tmp_path):
    from services.cli_paths import is_safe_executable

    safe_bin = _make_exec(tmp_path / "safe_tool", 0o755)
    assert is_safe_executable(safe_bin) is True

    not_exec = _make_exec(tmp_path / "not_exec", 0o644)
    assert is_safe_executable(not_exec) is False

    world_writable = _make_exec(tmp_path / "world_writable", 0o777)
    assert is_safe_executable(world_writable) is False

    other_write = _make_exec(tmp_path / "other_write", 0o757)
    assert is_safe_executable(other_write) is False

    subdir = tmp_path / "a_dir"
    subdir.mkdir()
    assert is_safe_executable(subdir) is False

    assert is_safe_executable(tmp_path / "does_not_exist") is False


def test_extra_cli_dirs_order_nvm_newest_first_and_dedup(tmp_path, monkeypatch):
    from services.cli_paths import extra_cli_dirs

    fake_home = tmp_path / "home"
    nvm_base = fake_home / ".nvm" / "versions" / "node"
    (nvm_base / "v9.11.2" / "bin").mkdir(parents=True)
    (nvm_base / "v20.10.0" / "bin").mkdir(parents=True)
    (nvm_base / "v22.14.0" / "bin").mkdir(parents=True)
    (nvm_base / "v22.2.0" / "bin").mkdir(parents=True)

    bundled_dir = tmp_path / "bundled_bin"
    bundled_dir.mkdir()

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bundled_dir))

    dirs = extra_cli_dirs()
    assert dirs[0] == bundled_dir
    assert fake_home / ".local" / "bin" in dirs
    assert Path("/opt/homebrew/bin") in dirs
    assert Path("/usr/local/bin") in dirs
    assert fake_home / ".npm-global" / "bin" in dirs
    assert Path("/usr/local/lib/node_modules/.bin") in dirs
    assert Path("/usr/bin") in dirs
    assert Path("/bin") in dirs

    nvm_found = [d for d in dirs if str(nvm_base) in str(d)]
    assert nvm_found == [
        nvm_base / "v22.14.0" / "bin",
        nvm_base / "v22.2.0" / "bin",
        nvm_base / "v20.10.0" / "bin",
        nvm_base / "v9.11.2" / "bin",
    ]
    assert len(dirs) == len(set(dirs))


def test_resolve_cli_binary_finds_in_youros_bin_dir_under_empty_finder_path(
    tmp_path, monkeypatch
):
    from services.cli_paths import resolve_cli_binary

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bundled_dir = tmp_path / "app_resources_bin"
    bundled_ostk = _make_exec(bundled_dir / "ostk_track0_test_bin", 0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bundled_dir))

    resolved = resolve_cli_binary("ostk_track0_test_bin")
    assert resolved == str(bundled_ostk)


def test_resolve_cli_binary_finds_in_local_bin_under_empty_finder_path(
    tmp_path, monkeypatch
):
    from services.cli_paths import resolve_cli_binary

    fake_home = tmp_path / "home"
    local_tool = _make_exec(fake_home / ".local" / "bin" / "claude_track0_test", 0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.delenv("YOUROS_BIN_DIR", raising=False)

    resolved = resolve_cli_binary("claude_track0_test")
    assert resolved == str(local_tool)


def test_resolve_cli_binary_rejects_world_writable_binary(tmp_path, monkeypatch):
    from services.cli_paths import resolve_cli_binary

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bad_dir = tmp_path / "bad_bin"
    _make_exec(bad_dir / "unsafe_tool", 0o777)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", f"{bad_dir}:/usr/bin:/bin")
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bad_dir))

    assert resolve_cli_binary("unsafe_tool") is None

    # If a safe fallback exists later in extra_cli_dirs, it should be picked instead.
    safe_tool = _make_exec(fake_home / ".local" / "bin" / "unsafe_tool", 0o755)
    assert resolve_cli_binary("unsafe_tool") == str(safe_tool)


def test_resolve_cli_binary_honors_env_override_name_and_path(tmp_path, monkeypatch):
    from services.cli_paths import resolve_cli_binary

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    override_bin = _make_exec(tmp_path / "custom" / "my_tool", 0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("CUSTOM_TOOL_OVERRIDE", str(override_bin))

    # Passing env var name
    assert resolve_cli_binary("my_tool", env_override="CUSTOM_TOOL_OVERRIDE") == str(
        override_bin
    )
    # Passing explicit path directly
    assert resolve_cli_binary("my_tool", env_override=str(override_bin)) == str(
        override_bin
    )

    # World-writable env override must be rejected
    override_bin.chmod(0o777)
    assert resolve_cli_binary("my_tool", env_override="CUSTOM_TOOL_OVERRIDE") is None


def test_augmented_subprocess_env_preserves_order_and_deduplicates(
    tmp_path, monkeypatch
):
    from services.cli_paths import augmented_subprocess_env

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bundled_dir = tmp_path / "bundled_bin"
    bundled_dir.mkdir()

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bundled_dir))

    base = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/usr/bin",
        "FOO": "bar",
    }
    base_snapshot = dict(base)

    merged = augmented_subprocess_env(base)
    assert base == base_snapshot  # caller dict never mutated
    assert merged["FOO"] == "bar"

    parts = merged["PATH"].split(os.pathsep)
    # Existing entries preserved first in original order, without duplicates
    assert parts[:4] == ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    assert len(parts) == len(set(parts))
    assert str(bundled_dir) in parts
    assert str(fake_home / ".local" / "bin") in parts
    assert "/opt/homebrew/bin" in parts
    assert "/usr/local/bin" in parts


# ---------------------------------------------------------------------------
# 3. app_paths: bundle-safe read-only asset & dist paths
# ---------------------------------------------------------------------------


def test_app_paths_defaults_and_env_overrides(tmp_path, monkeypatch):
    from services import app_paths

    monkeypatch.delenv("YOUROS_DIST_DIR", raising=False)
    monkeypatch.delenv("YOUROS_APP_ASSETS_DIR", raising=False)
    monkeypatch.delenv("YOUROS_MIGRATIONS_DIR", raising=False)

    expected_repo_root = Path(__file__).resolve().parent.parent.parent
    assert app_paths.get_dist_dir() == expected_repo_root / "app" / "dist"
    assert app_paths.get_app_assets_dir() == expected_repo_root
    assert app_paths.get_agents_bundle_dir() == expected_repo_root / "agents"
    assert app_paths.get_migrations_dir() == expected_repo_root / "api" / "migrations"

    custom_dist = tmp_path / "bundle" / "dist"
    custom_assets = tmp_path / "bundle" / "resources"
    custom_migrations = tmp_path / "bundle" / "migrations"

    monkeypatch.setenv("YOUROS_DIST_DIR", str(custom_dist))
    monkeypatch.setenv("YOUROS_APP_ASSETS_DIR", str(custom_assets))
    monkeypatch.setenv("YOUROS_MIGRATIONS_DIR", str(custom_migrations))

    assert app_paths.get_dist_dir() == custom_dist
    assert app_paths.get_app_assets_dir() == custom_assets
    assert app_paths.get_agents_bundle_dir() == custom_assets / "agents"
    assert app_paths.get_migrations_dir() == custom_migrations


# ---------------------------------------------------------------------------
# 4. ostk_socket: dynamic active repo resolution + SOCKET_PATH compat
# ---------------------------------------------------------------------------


def test_ostk_socket_get_socket_path_follows_active_repo_and_honors_override(
    tmp_path, monkeypatch
):
    import services.ostk_socket as sock_mod

    sock_mod.reset_ostk_socket()
    try:
        repo_a = tmp_path / "repo_a"
        repo_b = tmp_path / "repo_b"
        repo_a.mkdir()
        repo_b.mkdir()

        monkeypatch.setenv("OSTK_PROJECT_ROOT", str(repo_a))
        assert sock_mod.get_socket_path() == repo_a / ".ostk" / "ostk.sock"
        sock_a = sock_mod.OstkSocket()
        assert sock_a.socket_path == repo_a / ".ostk" / "ostk.sock"
        pooled_a = sock_mod.get_ostk_socket()
        assert pooled_a.socket_path == repo_a / ".ostk" / "ostk.sock"

        # Switching active repo updates get_socket_path() and zero-arg get_ostk_socket()
        monkeypatch.setenv("OSTK_PROJECT_ROOT", str(repo_b))
        assert sock_mod.get_socket_path() == repo_b / ".ostk" / "ostk.sock"
        sock_b = sock_mod.OstkSocket()
        assert sock_b.socket_path == repo_b / ".ostk" / "ostk.sock"
        pooled_b = sock_mod.get_ostk_socket()
        assert pooled_b.socket_path == repo_b / ".ostk" / "ostk.sock"
        assert pooled_b is not pooled_a

        # Explicit monkeypatch of SOCKET_PATH still wins for test compatibility
        override_sock = tmp_path / "custom.sock"
        monkeypatch.setattr(sock_mod, "SOCKET_PATH", override_sock)
        assert sock_mod.get_socket_path() == override_sock
        pooled_override = sock_mod.get_ostk_socket()
        assert pooled_override.socket_path == override_sock
    finally:
        sock_mod.reset_ostk_socket()


# ---------------------------------------------------------------------------
# 5. Migrated non-forbidden callers work under empty Finder PATH
# ---------------------------------------------------------------------------


def test_migrated_callers_use_resolve_cli_binary_under_finder_path(
    tmp_path, monkeypatch
):
    from services import ostk_handoff, runtime_sessions

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bundled_dir = tmp_path / "bundled_bin"
    fake_claude = _make_exec(bundled_dir / "claude", 0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bundled_dir))

    assert runtime_sessions._find_claude_binary() == str(fake_claude)
    assert ostk_handoff._find_claude_binary() == str(fake_claude)


@pytest.mark.asyncio
async def test_search_recall_uses_resolve_cli_binary_under_finder_path(
    tmp_path, monkeypatch
):
    from routers import search as search_router

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bundled_dir = tmp_path / "bundled_bin"
    fake_ostk = _make_exec(bundled_dir / "ostk", 0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bundled_dir))
    monkeypatch.delenv("MYOS_OSTK_BIN", raising=False)

    captured: list[tuple] = []

    async def _fake_exec(*argv, **kwargs):
        captured.append(argv)
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"[]", b""))
        return proc

    with patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
        hits = await search_router._run_ostk_recall_search("hello")

    assert hits == []
    assert captured and captured[0][0] == str(fake_ostk)


@pytest.mark.asyncio
async def test_briefing_and_meeting_prep_resolve_claude_under_finder_path(
    tmp_path, monkeypatch
):
    import subprocess
    from services import briefing, meeting_prep

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bundled_dir = tmp_path / "bundled_bin"
    fake_claude = _make_exec(bundled_dir / "claude", 0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setenv("YOUROS_BIN_DIR", str(bundled_dir))

    seen_briefing_args: list[list[str]] = []

    class _FakeRunResult:
        returncode = 0
        stdout = b'{"result": "finder ok"}'
        stderr = b""

    def _fake_run(args, **_kwargs):
        seen_briefing_args.append(list(args))
        return _FakeRunResult()

    monkeypatch.setattr(subprocess, "run", _fake_run)
    briefing_out = await briefing._call_via_cli("hello")
    assert briefing_out == "finder ok"
    assert seen_briefing_args and seen_briefing_args[0][0] == str(fake_claude)

    seen_meeting_exec: list[tuple[tuple, dict]] = []

    async def _fake_exec(*argv, **kwargs):
        seen_meeting_exec.append((argv, kwargs))
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate = AsyncMock(return_value=(b"prep ok", b""))
        return proc

    with (
        patch("services.ostk_secrets.get_anthropic_key", new=AsyncMock(return_value=None)),
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
    ):
        prep_out = await meeting_prep._call_claude("prep prompt")

    assert prep_out == "prep ok"
    assert seen_meeting_exec and seen_meeting_exec[0][0][0] == str(fake_claude)
    assert str(bundled_dir) in seen_meeting_exec[0][1]["env"]["PATH"].split(os.pathsep)


def test_seed_marketplace_agentfiles_handles_readonly_bundle_without_raising(tmp_path, monkeypatch):
    """Importing or seeding inside a read-only .app bundle must never crash startup."""
    from services import agent_templates_store as store_mod

    ro_parent = tmp_path / "readonly_bundle"
    ro_parent.mkdir()
    ro_parent.chmod(0o555)
    try:
        monkeypatch.setattr(store_mod, "MARKETPLACE_AGENTS_DIR", ro_parent / "agents" / "marketplace")
        store_mod._seed_marketplace_agentfiles()
        assert not (ro_parent / "agents" / "marketplace").exists()
    finally:
        ro_parent.chmod(0o755)


def test_requirements_declares_google_api_client_and_poc_excludes_secrets():
    """google-api-python-client must be declared explicitly and PoC script must block .env/.ostk."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    req_text = (repo_root / "api" / "requirements.txt").read_text(encoding="utf-8")
    assert "google-api-python-client" in req_text

    poc_text = (repo_root / "scripts" / "build-mac-runtime-poc.sh").read_text(encoding="utf-8")
    assert "ls-files" in poc_text
    assert ".env" in poc_text and ".ostk" in poc_text


# ---------------------------------------------------------------------------
# 6. Four distinct path concepts for read-only .app bundles (Track A1)
# ---------------------------------------------------------------------------


def test_is_inside_app_bundle_and_is_bundled_app_detection(tmp_path, monkeypatch):
    from services import app_paths

    monkeypatch.delenv("YOUROS_BUNDLE_MODE", raising=False)
    monkeypatch.delenv("YOUROS_APP_ASSETS_DIR", raising=False)
    monkeypatch.delenv("YOUROS_DIST_DIR", raising=False)

    app_dir = tmp_path / "yourOS.app" / "Contents" / "Resources"
    app_dir.mkdir(parents=True)
    upper_app = tmp_path / "Test.APP" / "Contents"
    upper_app.mkdir(parents=True)
    plain_dir = tmp_path / "workspace"
    plain_dir.mkdir()

    symlink_to_bundle = tmp_path / "bundle_link"
    symlink_to_bundle.symlink_to(app_dir)

    assert app_paths.is_inside_app_bundle(app_dir) is True
    assert app_paths.is_inside_app_bundle(upper_app) is True
    assert app_paths.is_inside_app_bundle(symlink_to_bundle) is True
    assert app_paths.is_inside_app_bundle(plain_dir) is False

    assert app_paths.is_bundled_app() is False

    monkeypatch.setenv("YOUROS_BUNDLE_MODE", "1")
    assert app_paths.is_bundled_app() is True

    monkeypatch.setenv("YOUROS_BUNDLE_MODE", "0")
    monkeypatch.setenv("YOUROS_APP_ASSETS_DIR", str(app_dir))
    assert app_paths.is_bundled_app() is True

    monkeypatch.delenv("YOUROS_APP_ASSETS_DIR", raising=False)
    monkeypatch.setenv("YOUROS_DIST_DIR", str(app_dir / "dist"))
    assert app_paths.is_bundled_app() is True


def test_four_distinct_path_concepts_bundled_vs_git_checkout(tmp_path, monkeypatch):
    from services import app_paths

    for var in (
        "YOUROS_BUNDLE_MODE",
        "YOUROS_APP_ASSETS_DIR",
        "YOUROS_DIST_DIR",
        "YOUROS_DEFAULT_RULES_PATH",
        "YOUROS_READONLY_POLICY_PATH",
        "YOUROS_OSTK_STATE_DIR",
        "YOUROS_TRANSCRIPTS_DIR",
    ):
        monkeypatch.delenv(var, raising=False)

    fake_repo = tmp_path / "git_checkout"
    fake_repo.mkdir()
    fake_home = tmp_path / "youros_home"
    monkeypatch.setenv("YOUROS_HOME", str(fake_home))

    expected_repo_root = Path(__file__).resolve().parent.parent.parent
    assert (
        app_paths.get_default_rules_path()
        == expected_repo_root / ".claude" / "hooks" / "lib" / "default-rules.json"
    )
    assert (
        app_paths.get_readonly_policy_path()
        == expected_repo_root / ".gemini" / "policies" / "readonly-critique.toml"
    )
    assert app_paths.get_engine_ostk_dir(fake_repo) == fake_repo / ".ostk"
    assert app_paths.get_transcripts_dir(fake_repo) == fake_repo / "transcripts"
    assert (
        app_paths.get_custom_verbs_path(fake_repo)
        == fake_repo / "config" / "custom_verbs.jsonl"
    )

    # Switch to bundled .app mode
    bundle_assets = tmp_path / "yourOS.app" / "Contents" / "Resources" / "assets"
    monkeypatch.setenv("YOUROS_BUNDLE_MODE", "1")
    monkeypatch.setenv("YOUROS_APP_ASSETS_DIR", str(bundle_assets))

    assert (
        app_paths.get_default_rules_path()
        == bundle_assets / ".claude" / "hooks" / "lib" / "default-rules.json"
    )
    assert (
        app_paths.get_readonly_policy_path()
        == bundle_assets / ".gemini" / "policies" / "readonly-critique.toml"
    )
    assert app_paths.get_engine_ostk_dir(fake_repo) == fake_home / "engine-state" / ".ostk"
    assert not app_paths.is_inside_app_bundle(app_paths.get_engine_ostk_dir(fake_repo))
    assert app_paths.get_transcripts_dir(fake_repo) == fake_home / "transcripts"
    assert app_paths.get_custom_verbs_path(fake_repo) == fake_home / "custom_verbs.jsonl"

    # Explicit overrides win even in bundled mode
    custom_rules = tmp_path / "override_rules.json"
    custom_policy = tmp_path / "override_policy.toml"
    custom_ostk = tmp_path / "override_ostk"
    custom_transcripts = tmp_path / "override_transcripts"
    monkeypatch.setenv("YOUROS_DEFAULT_RULES_PATH", str(custom_rules))
    monkeypatch.setenv("YOUROS_READONLY_POLICY_PATH", str(custom_policy))
    monkeypatch.setenv("YOUROS_OSTK_STATE_DIR", str(custom_ostk))
    monkeypatch.setenv("YOUROS_TRANSCRIPTS_DIR", str(custom_transcripts))

    assert app_paths.get_default_rules_path() == custom_rules
    assert app_paths.get_readonly_policy_path() == custom_policy
    assert app_paths.get_engine_ostk_dir(fake_repo) == custom_ostk
    assert app_paths.get_transcripts_dir(fake_repo) == custom_transcripts


def test_config_get_active_repo_path_never_returns_inside_app_bundle(
    tmp_path, monkeypatch
):
    import json
    import config
    from services import app_paths, settings_store

    fake_home = tmp_path / "youros_home"
    fake_home.mkdir()
    settings_file = fake_home / "settings.json"
    monkeypatch.setenv("YOUROS_HOME", str(fake_home))
    monkeypatch.setattr(settings_store, "SETTINGS_PATH", settings_file)

    bundle_root = tmp_path / "Fake yourOS.app" / "Contents" / "Resources"
    bundle_root.mkdir(parents=True)

    monkeypatch.setenv("YOUROS_BUNDLE_MODE", "1")
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("OSTK_ROOT", raising=False)

    # 1. With no workspace configured, falls back to youros_home()/workspace (never .app)
    settings_file.write_text("{}", encoding="utf-8")
    fallback_ws = config.get_active_repo_path()
    assert fallback_ws == fake_home / "workspace"
    assert fallback_ws.is_dir()
    assert not app_paths.is_inside_app_bundle(fallback_ws)

    # 2. If OSTK_PROJECT_ROOT mistakenly points inside .app in bundled mode, ignore it
    monkeypatch.setenv("OSTK_PROJECT_ROOT", str(bundle_root))
    assert config.get_active_repo_path() == fake_home / "workspace"
    monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)

    # 3. Valid writable workspace_root (even without .git) is honored from settings
    chosen_ws = tmp_path / "MyWorkspace"
    chosen_ws.mkdir()
    settings_file.write_text(
        json.dumps({"workspace_root": str(chosen_ws)}), encoding="utf-8"
    )
    assert config.get_active_repo_path() == chosen_ws.resolve()


def test_bundled_custom_verbs_provider_cwd_and_spec_audit_isolation(
    tmp_path, monkeypatch
):
    import json
    import config
    from routers import ostk as ostk_router
    from services import claude_code_provider, gemini_cli_provider, settings_store, spec_audit

    fake_home = tmp_path / "youros_home"
    fake_home.mkdir()
    bundle_assets = tmp_path / "Fake.app" / "Contents" / "Resources" / "assets"
    (bundle_assets / "config").mkdir(parents=True)
    (bundle_assets / "config" / "custom_verbs.jsonl").write_text(
        json.dumps({"name": "seedverb", "description": "seeded from bundle"}) + "\n",
        encoding="utf-8",
    )
    bundle_assets.chmod(0o555)
    (bundle_assets / "config").chmod(0o555)

    chosen_ws = tmp_path / "UserWorkspace"
    chosen_ws.mkdir()
    settings_file = fake_home / "settings.json"
    settings_file.write_text(
        json.dumps({"workspace_root": str(chosen_ws)}), encoding="utf-8"
    )

    try:
        monkeypatch.setenv("YOUROS_BUNDLE_MODE", "1")
        monkeypatch.setenv("YOUROS_HOME", str(fake_home))
        monkeypatch.setenv("YOUROS_APP_ASSETS_DIR", str(bundle_assets))
        monkeypatch.delenv("MYOS_USER_SPECS_DIR", raising=False)
        monkeypatch.delenv("YOUROS_USER_SPECS_DIR", raising=False)
        monkeypatch.delenv("OSTK_PROJECT_ROOT", raising=False)
        monkeypatch.delenv("OSTK_ROOT", raising=False)
        monkeypatch.setattr(settings_store, "SETTINGS_PATH", settings_file)

        # Reset _VERBS_FILE to its unpatched module default so bundled routing runs
        monkeypatch.setattr(ostk_router, "_VERBS_FILE", ostk_router._DEFAULT_VERBS_FILE)
        initial_verbs = ostk_router._read_verbs()
        assert any(v["name"] == "seedverb" for v in initial_verbs)

        ostk_router._write_verbs(
            initial_verbs + [{"name": "userverb", "description": "saved to home"}]
        )
        assert (fake_home / "custom_verbs.jsonl").is_file()
        reread = ostk_router._read_verbs()
        assert [v["name"] for v in reread] == ["seedverb", "userverb"]

        # Provider subprocess cwd helpers never return .app when bundled
        assert claude_code_provider._effective_workspace_cwd() == chosen_ws.resolve()
        assert gemini_cli_provider._effective_workspace_cwd() == chosen_ws.resolve()

        # spec_audit reads YOUROS_HOME/specs instead of hardcoded ~/.youros/specs
        user_specs = fake_home / "specs"
        user_specs.mkdir(parents=True)
        (user_specs / "isolated-spec.md").write_text("# Problem\nIsolated\n", encoding="utf-8")
        report = spec_audit.audit_all_specs()
        assert any("isolated-spec.md" in s["path"] for s in report["specs"])
    finally:
        (bundle_assets / "config").chmod(0o755)
        bundle_assets.chmod(0o755)




