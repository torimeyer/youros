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



