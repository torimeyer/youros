"""Tests for the upgrade check service and router."""

import json
import os
import signal
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest


# ---------------------------------------------------------------------------
# Unit tests for upgrade_check service
# ---------------------------------------------------------------------------

class TestSemverTuple:
    def test_basic(self):
        from services.upgrade_check import _semver_tuple
        assert _semver_tuple("2.4.0") == (2, 4, 0)
        assert _semver_tuple("v2.5.1") == (2, 5, 1)
        assert _semver_tuple("1.0") == (1, 0, 0)

    def test_comparison(self):
        from services.upgrade_check import _semver_tuple
        assert _semver_tuple("2.5.0") > _semver_tuple("2.4.0")
        assert _semver_tuple("2.4.0") == _semver_tuple("2.4.0")
        assert _semver_tuple("3.0.0") > _semver_tuple("2.99.99")


class TestCacheHelpers:
    def test_save_and_load(self, tmp_path):
        from services import upgrade_check as mod
        cache_file = tmp_path / "upgrade_cache.json"
        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file), patch.object(
            mod, "MYOS_DIR", tmp_path
        ):
            mod._save_cache({"myos": {"behind": False}, "ostk": {"behind": True}})
            result = mod._load_cache()
            assert result is not None
            assert result["ostk"]["behind"] is True

    def test_expired_cache_returns_none(self, tmp_path):
        from services import upgrade_check as mod
        cache_file = tmp_path / "upgrade_cache.json"
        # Write a cache with a timestamp 2 hours ago
        old_ts = datetime(2020, 1, 1, 0, 0, 0, tzinfo=timezone.utc).isoformat()
        payload = {"cached_at": old_ts, "result": {"myos": {}, "ostk": {}}}
        cache_file.write_text(json.dumps(payload))
        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file):
            result = mod._load_cache()
            assert result is None


class TestCheckMyOS:
    @pytest.mark.asyncio
    async def test_up_to_date(self):
        from services import upgrade_check as mod
        mock_run = MagicMock()
        # fetch returns 0
        # rev-list returns "0"
        # describe returns some tag
        mock_run.side_effect = [
            MagicMock(returncode=0),           # fetch
            MagicMock(returncode=0, stdout="0"),  # rev-list
            MagicMock(returncode=0, stdout="v2.2.0-0-gabcdef"),  # describe local
            MagicMock(returncode=0, stdout="v2.2.0"),            # describe remote
        ]
        with patch.object(mod, "_detect_install_mode", return_value="git"), \
             patch("subprocess.run", mock_run):
            result = await mod.check_myos()
        assert result["behind"] is False
        assert result["commits_behind"] == 0
        assert result["mode"] == "git"
        assert result["check_status"] == "success"
        assert result["checked_at"]

    @pytest.mark.asyncio
    async def test_behind(self):
        from services import upgrade_check as mod
        mock_run = MagicMock()
        mock_run.side_effect = [
            MagicMock(returncode=0),
            MagicMock(returncode=0, stdout="3"),
            MagicMock(returncode=0, stdout="v2.1.0-0-gabcdef"),
            MagicMock(returncode=0, stdout="v2.2.0"),
        ]
        with patch.object(mod, "_detect_install_mode", return_value="git"), \
             patch("subprocess.run", mock_run):
            result = await mod.check_myos()
        assert result["behind"] is True
        assert result["commits_behind"] == 3
        assert result["mode"] == "git"
        assert result["check_status"] == "success"


def _make_async_client_mock(tag_name: str, status_code: int = 200):
    """Build a mock for httpx.AsyncClient used as an async context manager."""
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.json.return_value = {"tag_name": tag_name}

    mock_instance = MagicMock()
    mock_instance.get = AsyncMock(return_value=mock_resp)
    mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
    mock_instance.__aexit__ = AsyncMock(return_value=False)

    mock_class = MagicMock(return_value=mock_instance)
    return mock_class


class TestCheckOstk:
    @pytest.mark.asyncio
    async def test_up_to_date(self):
        from services import upgrade_check as mod
        mock_run = MagicMock(returncode=0, stdout="ostk 2.4.0\n")
        mock_client_cls = _make_async_client_mock("v2.4.0")
        with patch("subprocess.run", return_value=mock_run), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_client_cls):
            result = await mod.check_ostk()
        assert result["current"] == "2.4.0"
        assert result["latest"] == "2.4.0"
        assert result["behind"] is False
        call_kwargs = mock_client_cls.return_value.get.call_args.kwargs
        assert call_kwargs["headers"]["User-Agent"] == "yourOS-upgrade-check"

    @pytest.mark.asyncio
    async def test_behind(self):
        from services import upgrade_check as mod
        mock_run = MagicMock(returncode=0, stdout="ostk 2.4.0\n")
        mock_client_cls = _make_async_client_mock("v2.5.0")
        with patch("subprocess.run", return_value=mock_run), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_client_cls):
            result = await mod.check_ostk()
        assert result["current"] == "2.4.0"
        assert result["latest"] == "2.5.0"
        assert result["behind"] is True

    @pytest.mark.asyncio
    async def test_ostk_not_installed(self):
        from services import upgrade_check as mod
        mock_client_cls = _make_async_client_mock("v2.5.0")
        with patch("subprocess.run", side_effect=FileNotFoundError), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_client_cls):
            result = await mod.check_ostk()
        assert result["current"] == "unknown"
        assert result["behind"] is False


# ---------------------------------------------------------------------------
# Router tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_upgrade_status_endpoint(client):
    mock_result = {
        "myos": {"current": "v2.2.0-0-gabc", "latest": "v2.2.0", "behind": False, "commits_behind": 0},
        "ostk": {"current": "2.4.0", "latest": "2.5.0", "behind": True},
    }
    with patch("routers.upgrade.check_all", new=AsyncMock(return_value=mock_result)):
        resp = await client.get("/api/upgrade/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["myos"]["behind"] is False
    assert data["ostk"]["behind"] is True


@pytest.mark.asyncio
async def test_upgrade_run_myos(client):
    mock_result = {"success": True, "message": "myOS updated successfully. Restart myOS to apply the update."}
    with patch("routers.upgrade.run_upgrade", new=AsyncMock(return_value=mock_result)):
        resp = await client.post("/api/upgrade/run", json={"target": "myos"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True


@pytest.mark.asyncio
async def test_upgrade_run_ostk(client):
    mock_result = {"success": True, "message": "ostk updated to 2.5.0 successfully."}
    with patch("routers.upgrade.run_upgrade", new=AsyncMock(return_value=mock_result)):
        resp = await client.post("/api/upgrade/run", json={"target": "ostk"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True


@pytest.mark.asyncio
async def test_upgrade_run_both(client):
    mock_result = {"success": True, "message": "myOS updated. ostk updated."}
    with patch("routers.upgrade.run_upgrade", new=AsyncMock(return_value=mock_result)):
        resp = await client.post("/api/upgrade/run", json={"target": "both"})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_upgrade_run_invalid_target(client):
    resp = await client.post("/api/upgrade/run", json={"target": "invalid"})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Regression tests: daemon restart after ostk upgrade (version drift fix)
# ---------------------------------------------------------------------------

class TestReadAnchorPid:
    def test_returns_dict_when_valid(self, tmp_path):
        from services.upgrade_check import _read_anchor_pid
        anchor = {"pid": 12345, "ostk_version": "6.0.0"}
        (tmp_path / ".ostk").mkdir(exist_ok=True)
        (tmp_path / ".ostk" / "anchor.pid").write_text(json.dumps(anchor))
        result = _read_anchor_pid(tmp_path)
        assert result == anchor

    def test_returns_none_when_missing(self, tmp_path):
        from services.upgrade_check import _read_anchor_pid
        result = _read_anchor_pid(tmp_path)
        assert result is None

    def test_returns_none_on_bad_json(self, tmp_path):
        from services.upgrade_check import _read_anchor_pid
        (tmp_path / ".ostk").mkdir(exist_ok=True)
        (tmp_path / ".ostk" / "anchor.pid").write_text("not json")
        result = _read_anchor_pid(tmp_path)
        assert result is None


@pytest.fixture
def unix_signals(monkeypatch):
    """Windows ends the process tree instead, see the Windows test below."""
    monkeypatch.setattr("services.upgrade_check.is_windows", lambda: False)


@pytest.mark.usefixtures("unix_signals")
class TestRestartStaleDaemon:
    def test_kills_stale_daemon(self, tmp_path):
        """Stale daemon (old version) must receive SIGTERM after upgrade."""
        from services import upgrade_check as mod
        anchor = {"pid": 99999, "ostk_version": "6.0.0"}
        (tmp_path / ".ostk").mkdir(exist_ok=True)
        (tmp_path / ".ostk" / "anchor.pid").write_text(json.dumps(anchor))

        with patch.object(mod, "PROJECT_ROOT", tmp_path), \
             patch("os.kill") as mock_kill:
            mod._restart_stale_daemon("6.0.5")

        mock_kill.assert_called_once_with(99999, signal.SIGTERM)

    def test_skips_when_version_already_matches(self, tmp_path):
        """No kill when daemon already runs the new version."""
        from services import upgrade_check as mod
        anchor = {"pid": 99999, "ostk_version": "6.0.5"}
        (tmp_path / ".ostk").mkdir(exist_ok=True)
        (tmp_path / ".ostk" / "anchor.pid").write_text(json.dumps(anchor))

        with patch.object(mod, "PROJECT_ROOT", tmp_path), \
             patch("os.kill") as mock_kill:
            mod._restart_stale_daemon("6.0.5")

        mock_kill.assert_not_called()

    def test_skips_when_no_anchor_pid(self, tmp_path):
        """No kill when anchor.pid is absent (daemon not running)."""
        from services import upgrade_check as mod
        with patch.object(mod, "PROJECT_ROOT", tmp_path), \
             patch("os.kill") as mock_kill:
            mod._restart_stale_daemon("6.0.5")

        mock_kill.assert_not_called()

    def test_handles_dead_process_gracefully(self, tmp_path):
        """ProcessLookupError (daemon already stopped) must not propagate."""
        from services import upgrade_check as mod
        anchor = {"pid": 99999, "ostk_version": "6.0.0"}
        (tmp_path / ".ostk").mkdir(exist_ok=True)
        (tmp_path / ".ostk" / "anchor.pid").write_text(json.dumps(anchor))

        with patch.object(mod, "PROJECT_ROOT", tmp_path), \
             patch("os.kill", side_effect=ProcessLookupError) as mock_kill:
            mod._restart_stale_daemon("6.0.5")  # must not raise

        mock_kill.assert_called_once_with(99999, signal.SIGTERM)


@pytest.mark.parametrize("still_ostk", [True, False])
def test_windows_ends_the_stale_daemon_only_if_it_is_still_ostk(tmp_path, still_ostk):
    from services import upgrade_check as mod

    (tmp_path / ".ostk").mkdir(exist_ok=True)
    (tmp_path / ".ostk" / "anchor.pid").write_text(json.dumps({"pid": 99999, "ostk_version": "6.0.0"}))
    with patch.object(mod, "PROJECT_ROOT", tmp_path), \
         patch.object(mod, "is_windows", lambda: True), \
         patch.object(mod, "find_pids_matching", lambda _name: [99999] if still_ostk else []), \
         patch.object(mod, "kill_process_tree_sync") as kill:
        mod._restart_stale_daemon("7.0.0")
    assert kill.called is still_ostk


@pytest.mark.usefixtures("unix_signals")
class TestRestartStaleDaemonIntegration:
    """_restart_stale_daemon is the single gate: binary version == daemon version."""

    def test_version_drift_is_detected(self, tmp_path):
        """The function must kill any PID whose ostk_version != the new binary version.

        This is the regression gate for the boot-splash/--version drift bug.
        The boot splash version comes from the running daemon; ``ostk --version``
        reads the binary on disk. They drift when the binary is upgraded but the
        daemon is not restarted. The fix: _restart_stale_daemon() is called after
        every successful install and sends SIGTERM to the stale process.
        """
        from services import upgrade_check as mod

        # Simulate daemon running at 6.0.0 while binary is now 6.0.5
        anchor = {"pid": 54321, "ostk_version": "6.0.0", "build_hash": "abc"}
        (tmp_path / ".ostk").mkdir(exist_ok=True)
        (tmp_path / ".ostk" / "anchor.pid").write_text(json.dumps(anchor))

        with patch.object(mod, "PROJECT_ROOT", tmp_path), \
             patch("os.kill") as mock_kill:
            mod._restart_stale_daemon("6.0.5")

        # Daemon must be terminated so next boot starts with 6.0.5
        mock_kill.assert_called_once_with(54321, signal.SIGTERM)


# ---------------------------------------------------------------------------
# Desktop updater, install-mode detection, asset matching, and cache hygiene
# ---------------------------------------------------------------------------

def _make_releases_client_mock(
    payload=None,
    *,
    status_code: int = 200,
    side_effect=None,
    json_side_effect=None,
):
    """Build a mock httpx.AsyncClient for GitHub releases list responses."""
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    if json_side_effect is not None:
        mock_resp.json.side_effect = json_side_effect
    else:
        mock_resp.json.return_value = payload

    mock_instance = MagicMock()
    if side_effect is not None:
        mock_instance.get = AsyncMock(side_effect=side_effect)
    else:
        mock_instance.get = AsyncMock(return_value=mock_resp)
    mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
    mock_instance.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=mock_instance), mock_instance


class TestDetectInstallMode:
    @pytest.mark.parametrize("method", ["homebrew", "APT", "winget", "scoop", "chocolatey"])
    def test_managed_install_methods(self, monkeypatch, tmp_path, method):
        from services import upgrade_check as mod

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", method)
        monkeypatch.delenv("YOUROS_BUNDLE_MODE", raising=False)
        with patch.object(mod, "PROJECT_ROOT", tmp_path):
            assert mod._detect_install_mode() == "managed"

    def test_desktop_via_bundled_app(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        monkeypatch.delenv("YOUROS_INSTALL_METHOD", raising=False)
        monkeypatch.setenv("YOUROS_BUNDLE_MODE", "1")
        with patch.object(mod, "PROJECT_ROOT", tmp_path):
            assert mod._detect_install_mode() == "desktop"

    def test_desktop_via_deb_install_method(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        monkeypatch.setenv("YOUROS_INSTALL_METHOD", "deb")
        monkeypatch.delenv("YOUROS_BUNDLE_MODE", raising=False)
        with patch.object(mod, "PROJECT_ROOT", tmp_path), \
             patch.object(mod.app_paths, "is_bundled_app", return_value=False):
            assert mod._detect_install_mode() == "desktop"

    def test_desktop_via_info_plist(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        contents_dir = tmp_path / "Contents"
        resources_dir = contents_dir / "Resources"
        resources_dir.mkdir(parents=True)
        (contents_dir / "Info.plist").write_bytes(b"plist")

        monkeypatch.delenv("YOUROS_INSTALL_METHOD", raising=False)
        monkeypatch.delenv("YOUROS_BUNDLE_MODE", raising=False)
        with patch.object(mod, "PROJECT_ROOT", resources_dir), \
             patch.object(mod.app_paths, "is_bundled_app", return_value=False):
            assert mod._detect_install_mode() == "desktop"

    def test_git_standard_repo_and_worktree(self, monkeypatch, tmp_path):
        import subprocess
        from services import upgrade_check as mod

        monkeypatch.delenv("YOUROS_INSTALL_METHOD", raising=False)
        monkeypatch.delenv("YOUROS_BUNDLE_MODE", raising=False)

        main_repo = tmp_path / "main-repo"
        main_repo.mkdir()
        subprocess.run(["git", "init", str(main_repo)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(main_repo), "config", "user.email", "test@example.com"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(main_repo), "config", "user.name", "Test"],
            check=True,
            capture_output=True,
        )
        (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(main_repo), "add", "README.md"], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(main_repo), "commit", "-m", "init"],
            check=True,
            capture_output=True,
        )

        wt_dir = tmp_path / "wt-branch"
        subprocess.run(
            ["git", "-C", str(main_repo), "worktree", "add", "-b", "wt", str(wt_dir)],
            check=True,
            capture_output=True,
        )
        assert (wt_dir / ".git").is_file()

        with patch.object(mod.app_paths, "is_bundled_app", return_value=False):
            with patch.object(mod, "PROJECT_ROOT", main_repo):
                assert mod._detect_install_mode() == "git"
            with patch.object(mod, "PROJECT_ROOT", wt_dir):
                assert mod._detect_install_mode() == "git"

    def test_unknown_for_plain_directory(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        plain = tmp_path / "plain"
        plain.mkdir()
        monkeypatch.delenv("YOUROS_INSTALL_METHOD", raising=False)
        monkeypatch.delenv("YOUROS_BUNDLE_MODE", raising=False)
        with patch.object(mod, "PROJECT_ROOT", plain), \
             patch.object(mod.app_paths, "is_bundled_app", return_value=False):
            assert mod._detect_install_mode() == "unknown"


class TestDetectDesktopVersion:
    def test_priority_order_and_validation(self, monkeypatch, tmp_path):
        import plistlib
        from services import upgrade_check as mod

        contents = tmp_path / "Contents"
        resources = contents / "Resources"
        (resources / "assets").mkdir(parents=True)
        (resources / "app").mkdir(parents=True)

        monkeypatch.delenv("YOUROS_APP_VERSION", raising=False)
        monkeypatch.delenv("YOUROS_APP_ASSETS_DIR", raising=False)
        monkeypatch.delenv("YOUROS_VERSION", raising=False)

        with patch.object(mod, "PROJECT_ROOT", resources):
            # Missing everywhere -> ""
            assert mod._detect_desktop_version() == ""

            # 5. package.json
            (resources / "app" / "package.json").write_text(json.dumps({"version": "5.18.0"}))
            assert mod._detect_desktop_version() == "5.18.0"

            # 4. Info.plist beats package.json
            (contents / "Info.plist").write_bytes(
                plistlib.dumps({"CFBundleShortVersionString": "5.19.0"})
            )
            assert mod._detect_desktop_version() == "5.19.0"

            # 3. assets/VERSION beats Info.plist
            (resources / "assets" / "VERSION").write_text("5.20.0\n")
            assert mod._detect_desktop_version() == "5.20.0"

            # 2. bundle-manifest.json beats assets/VERSION
            (resources / "bundle-manifest.json").write_text(json.dumps({"version": "v5.20.1"}))
            assert mod._detect_desktop_version() == "5.20.1"

            # 1. YOUROS_APP_VERSION beats bundle-manifest.json
            monkeypatch.setenv("YOUROS_APP_VERSION", "v5.20.2")
            assert mod._detect_desktop_version() == "5.20.2"

    def test_malformed_version_returns_empty(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        monkeypatch.setenv("YOUROS_APP_VERSION", "not-a-version")
        monkeypatch.delenv("YOUROS_APP_ASSETS_DIR", raising=False)
        monkeypatch.delenv("YOUROS_VERSION", raising=False)
        (tmp_path / "bundle-manifest.json").write_text(json.dumps({"version": "broken"}))
        with patch.object(mod, "PROJECT_ROOT", tmp_path):
            assert mod._detect_desktop_version() == ""


class TestSelectReleaseAsset:
    def test_darwin_arm64_and_x86_64(self):
        from services.upgrade_check import _select_release_asset

        assets = [
            {"name": "yourOS-v5.20.3-x86_64.dmg", "browser_download_url": "https://example.com/x64.dmg"},
            {"name": "yourOS-v5.20.3-arm64.dmg", "browser_download_url": "https://example.com/arm64.dmg"},
            {"name": "yourOS-v5.20.3-amd64.AppImage", "browser_download_url": "https://example.com/linux.AppImage"},
        ]
        assert _select_release_asset(assets, "Darwin", "arm64") == "https://example.com/arm64.dmg"
        assert _select_release_asset(assets, "Darwin", "x86_64") == "https://example.com/x64.dmg"

    def test_darwin_skips_linux_only_release(self):
        from services.upgrade_check import _select_release_asset

        linux_only = [
            {"name": "yourOS-v5.20.1-amd64.AppImage", "browser_download_url": "https://example.com/appimage"},
            {"name": "yourOS-v5.20.1-amd64.deb", "browser_download_url": "https://example.com/deb"},
        ]
        assert _select_release_asset(linux_only, "Darwin", "arm64") is None

    def test_darwin_fallback_universal_and_arch_agnostic(self):
        from services.upgrade_check import _select_release_asset

        universal = [
            {"name": "yourOS-v5.20.3-universal.dmg", "browser_download_url": "https://example.com/uni.dmg"},
        ]
        assert _select_release_asset(universal, "Darwin", "arm64") == "https://example.com/uni.dmg"

        agnostic = [
            {"name": "yourOS-v5.20.3.dmg", "browser_download_url": "https://example.com/mac.dmg"},
        ]
        assert _select_release_asset(agnostic, "Darwin", "arm64") == "https://example.com/mac.dmg"

    def test_windows_prefers_exe_over_msi(self):
        from services.upgrade_check import _select_release_asset

        assets = [
            {"name": "yourOS-v5.20.3-x64.msi", "browser_download_url": "https://example.com/setup.msi"},
            {"name": "yourOS-v5.20.3-x64.exe", "browser_download_url": "https://example.com/setup.exe"},
        ]
        assert _select_release_asset(assets, "Windows", "AMD64") == "https://example.com/setup.exe"

    def test_linux_appimage_vs_deb(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        assets = [
            {"name": "yourOS-v5.20.3-amd64.AppImage", "browser_download_url": "https://example.com/amd64.AppImage"},
            {"name": "yourOS-v5.20.3-amd64.deb", "browser_download_url": "https://example.com/amd64.deb"},
        ]
        monkeypatch.delenv("APPIMAGE", raising=False)
        with patch.object(mod, "PROJECT_ROOT", tmp_path):
            assert mod._select_release_asset(assets, "Linux", "x86_64", "linux_app") == "https://example.com/amd64.AppImage"
            assert mod._select_release_asset(assets, "Linux", "x86_64", "deb") == "https://example.com/amd64.deb"

    def test_linux_usr_root_prefers_deb_unless_appimage_env_set(self, monkeypatch):
        from services import upgrade_check as mod

        assets = [
            {"name": "yourOS-v5.20.3-amd64.AppImage", "browser_download_url": "https://example.com/amd64.AppImage"},
            {"name": "yourOS-v5.20.3-amd64.deb", "browser_download_url": "https://example.com/amd64.deb"},
        ]
        monkeypatch.delenv("APPIMAGE", raising=False)
        with patch.object(mod, "PROJECT_ROOT", Path("/usr/lib/youros")):
            assert mod._select_release_asset(assets, "Linux", "x86_64", "linux_app") == "https://example.com/amd64.deb"
            monkeypatch.setenv("APPIMAGE", "/tmp/yourOS.AppImage")
            assert mod._select_release_asset(assets, "Linux", "x86_64", "linux_app") == "https://example.com/amd64.AppImage"

    def test_linux_falls_back_between_deb_and_appimage(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        deb_only = [
            {"name": "yourOS-v5.20.3-amd64.deb", "browser_download_url": "https://example.com/amd64.deb"},
        ]
        appimage_only = [
            {"name": "yourOS-v5.20.3-amd64.AppImage", "browser_download_url": "https://example.com/amd64.AppImage"},
        ]
        monkeypatch.delenv("APPIMAGE", raising=False)
        with patch.object(mod, "PROJECT_ROOT", tmp_path):
            assert mod._select_release_asset(deb_only, "Linux", "x86_64", "linux_app") == "https://example.com/amd64.deb"
            assert mod._select_release_asset(appimage_only, "Linux", "x86_64", "deb") == "https://example.com/amd64.AppImage"


class TestCheckMyOSDesktop:
    @pytest.mark.asyncio
    async def test_5202_detects_5203_and_skips_prerelease_and_linux_only(self, monkeypatch):
        from services import upgrade_check as mod

        releases = [
            {
                "tag_name": "v5.21.0-rc.1",
                "draft": False,
                "prerelease": True,
                "html_url": "https://github.com/torimeyer/youros/releases/tag/v5.21.0-rc.1",
                "assets": [
                    {"name": "yourOS-v5.21.0-rc.1-arm64.dmg", "browser_download_url": "https://example.com/rc.dmg"}
                ],
            },
            {
                "tag_name": "v5.20.4",
                "draft": True,
                "prerelease": False,
                "html_url": "https://github.com/torimeyer/youros/releases/tag/v5.20.4",
                "assets": [
                    {"name": "yourOS-v5.20.4-arm64.dmg", "browser_download_url": "https://example.com/draft.dmg"}
                ],
            },
            {
                "tag_name": "v5.20.4",
                "draft": False,
                "prerelease": False,
                "html_url": "https://github.com/torimeyer/youros/releases/tag/v5.20.4",
                "assets": [
                    {"name": "yourOS-v5.20.4-amd64.AppImage", "browser_download_url": "https://example.com/linux.AppImage"}
                ],
            },
            {
                "tag_name": "v5.20.3",
                "draft": False,
                "prerelease": False,
                "html_url": "https://github.com/torimeyer/youros/releases/tag/v5.20.3",
                "assets": [
                    {"name": "yourOS-v5.20.3-arm64.dmg", "browser_download_url": "https://example.com/5.20.3-arm64.dmg"}
                ],
            },
        ]
        mock_cls, mock_client = _make_releases_client_mock(releases)
        monkeypatch.setenv("YOUROS_APP_VERSION", "5.20.2")
        with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
             patch.object(mod.platform, "system", return_value="Darwin"), \
             patch.object(mod.platform, "machine", return_value="arm64"), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_cls):
            result = await mod.check_myos()

        assert result["mode"] == "desktop"
        assert result["current"] == "5.20.2"
        assert result["latest"] == "5.20.3"
        assert result["behind"] is True
        assert result["check_status"] == "success"
        assert result["error"] is None
        assert result["download_url"] == "https://example.com/5.20.3-arm64.dmg"
        assert result["release_url"] == "https://github.com/torimeyer/youros/releases/tag/v5.20.3"
        assert result["checked_at"]
        # Verify User-Agent header was sent
        call_kwargs = mock_client.get.call_args.kwargs
        assert call_kwargs["headers"]["User-Agent"] == "yourOS-upgrade-check"

    @pytest.mark.asyncio
    async def test_missing_desktop_version_returns_unknown(self, monkeypatch, tmp_path):
        from services import upgrade_check as mod

        monkeypatch.delenv("YOUROS_APP_VERSION", raising=False)
        monkeypatch.delenv("YOUROS_APP_ASSETS_DIR", raising=False)
        monkeypatch.delenv("YOUROS_VERSION", raising=False)
        with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
             patch.object(mod, "PROJECT_ROOT", tmp_path):
            result = await mod.check_myos()

        assert result["mode"] == "desktop"
        assert result["current"] == ""
        assert result["latest"] == ""
        assert result["behind"] is False
        assert result["check_status"] == "unknown"
        assert result["error"] == "Installed app version could not be determined."

    @pytest.mark.asyncio
    async def test_rate_limit_403_returns_error(self, monkeypatch):
        from services import upgrade_check as mod

        mock_cls, _ = _make_releases_client_mock({"message": "API rate limit exceeded"}, status_code=403)
        monkeypatch.setenv("YOUROS_APP_VERSION", "5.20.2")
        with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_cls):
            result = await mod.check_myos()

        assert result["check_status"] == "error"
        assert result["behind"] is False
        assert "rate limit" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_timeout_returns_error(self, monkeypatch):
        import httpx
        from services import upgrade_check as mod

        mock_cls, _ = _make_releases_client_mock(side_effect=httpx.ReadTimeout("timed out"))
        monkeypatch.setenv("YOUROS_APP_VERSION", "5.20.2")
        with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_cls):
            result = await mod.check_myos()

        assert result["check_status"] == "error"
        assert result["behind"] is False
        assert "timed out" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_malformed_json_returns_error(self, monkeypatch):
        from services import upgrade_check as mod

        mock_cls, _ = _make_releases_client_mock(json_side_effect=ValueError("bad json"))
        monkeypatch.setenv("YOUROS_APP_VERSION", "5.20.2")
        with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_cls):
            result = await mod.check_myos()

        assert result["check_status"] == "error"
        assert result["behind"] is False
        assert result["error"]

    @pytest.mark.asyncio
    async def test_picks_highest_semver_compatible_release_not_first_published(self, monkeypatch):
        from services import upgrade_check as mod

        releases = [
            {
                "tag_name": "v5.19.9",
                "draft": False,
                "prerelease": False,
                "html_url": "https://github.com/torimeyer/youros/releases/tag/v5.19.9",
                "assets": [
                    {"name": "yourOS-v5.19.9-arm64.dmg", "browser_download_url": "https://example.com/5.19.9-arm64.dmg"}
                ],
            },
            {
                "tag_name": "v5.20.5",
                "draft": False,
                "prerelease": False,
                "html_url": "https://github.com/torimeyer/youros/releases/tag/v5.20.5",
                "assets": [
                    {"name": "yourOS-v5.20.5-arm64.dmg", "browser_download_url": "https://example.com/5.20.5-arm64.dmg"}
                ],
            },
            {
                "tag_name": "v5.20.3",
                "draft": False,
                "prerelease": False,
                "html_url": "https://github.com/torimeyer/youros/releases/tag/v5.20.3",
                "assets": [
                    {"name": "yourOS-v5.20.3-arm64.dmg", "browser_download_url": "https://example.com/5.20.3-arm64.dmg"}
                ],
            },
        ]
        mock_cls, _ = _make_releases_client_mock(releases)
        monkeypatch.setenv("YOUROS_APP_VERSION", "5.20.2")
        with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
             patch.object(mod.platform, "system", return_value="Darwin"), \
             patch.object(mod.platform, "machine", return_value="arm64"), \
             patch("services.upgrade_check.httpx.AsyncClient", mock_cls):
            result = await mod.check_myos()

        assert result["latest"] == "5.20.5"
        assert result["behind"] is True
        assert result["download_url"] == "https://example.com/5.20.5-arm64.dmg"
        assert result["release_url"] == "https://github.com/torimeyer/youros/releases/tag/v5.20.5"

    @pytest.mark.asyncio
    async def test_managed_mode_never_runs_git_fetch(self):
        from services import upgrade_check as mod

        with patch.object(mod, "_detect_install_mode", return_value="managed"), \
             patch("subprocess.run") as mock_run:
            result = await mod.check_myos()

        assert result["mode"] == "managed"
        assert result["behind"] is False
        assert result["check_status"] == "unknown"
        mock_run.assert_not_called()


class TestCacheHygieneAndDesktopUpgrade:
    def test_load_cache_invalidates_on_version_change(self, tmp_path):
        from services import upgrade_check as mod

        cache_file = tmp_path / "upgrade_cache.json"
        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file):
            mod._save_cache({
                "youros": {"current": "v5.20.0", "latest": "5.20.2", "behind": True, "mode": "desktop"},
                "ostk": {"behind": False},
            })
            assert mod._load_cache(running_current="5.20.0", running_mode="desktop") is not None
            assert mod._load_cache(running_current="5.20.2", running_mode="desktop") is None

    def test_load_cache_invalidates_on_mode_change(self, tmp_path):
        from services import upgrade_check as mod

        cache_file = tmp_path / "upgrade_cache.json"
        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file):
            mod._save_cache({
                "youros": {"current": "5.20.0", "latest": "5.20.2", "behind": True, "mode": "git"},
                "ostk": {"behind": False},
            })
            assert mod._load_cache(running_mode="git") is not None
            assert mod._load_cache(running_mode="desktop") is None

    @pytest.mark.asyncio
    async def test_check_all_invalidates_cache_on_mode_change(self, tmp_path):
        from services import upgrade_check as mod

        cache_file = tmp_path / "upgrade_cache.json"
        fresh_youros = {
            "current": "5.20.2",
            "latest": "5.20.3",
            "behind": True,
            "commits_behind": 0,
            "mode": "desktop",
            "check_status": "success",
            "error": None,
        }
        ostk_ok = {"current": "6.0.0", "latest": "6.0.0", "behind": False}

        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file):
            mod._save_cache({
                "youros": {"current": "5.20.2", "latest": "5.20.2", "behind": False, "mode": "git"},
                "ostk": ostk_ok,
            })
            mock_myos = AsyncMock(return_value=fresh_youros)
            mock_ostk = AsyncMock(return_value=ostk_ok)
            with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
                 patch.object(mod, "_detect_desktop_version", return_value="5.20.2"), \
                 patch.object(mod, "check_myos", new=mock_myos), \
                 patch.object(mod, "check_ostk", new=mock_ostk):
                result = await mod.check_all(force=False)

        assert result["youros"]["mode"] == "desktop"
        assert result["youros"]["latest"] == "5.20.3"
        mock_myos.assert_awaited_once()
        mock_ostk.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_check_all_does_not_cache_unknown_myos_or_unknown_ostk(self, tmp_path):
        from services import upgrade_check as mod

        cache_file = tmp_path / "upgrade_cache.json"
        unknown_youros = {
            "current": "",
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "check_status": "unknown",
            "error": "Installed app version could not be determined.",
        }
        ok_youros = {
            "current": "5.20.2",
            "latest": "5.20.2",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "check_status": "success",
            "error": None,
        }
        ostk_ok = {"current": "6.0.0", "latest": "6.0.0", "behind": False}
        ostk_unknown = {"current": "6.0.0", "latest": "unknown", "behind": False}

        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file), \
             patch.object(mod, "check_myos", new=AsyncMock(return_value=unknown_youros)), \
             patch.object(mod, "check_ostk", new=AsyncMock(return_value=ostk_ok)):
            await mod.check_all(force=False)
        assert not cache_file.exists()

        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file), \
             patch.object(mod, "check_myos", new=AsyncMock(return_value=ok_youros)), \
             patch.object(mod, "check_ostk", new=AsyncMock(return_value=ostk_unknown)):
            await mod.check_all(force=False)
        assert not cache_file.exists()

    @pytest.mark.asyncio
    async def test_check_all_does_not_cache_error_result(self, tmp_path):
        from services import upgrade_check as mod

        cache_file = tmp_path / "upgrade_cache.json"
        err_youros = {
            "current": "5.20.2",
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "check_status": "error",
            "error": "GitHub rate limit reached.",
        }
        ostk_ok = {"current": "6.0.0", "latest": "6.0.0", "behind": False}

        with patch.object(mod, "UPGRADE_CACHE_FILE", cache_file), \
             patch.object(mod, "check_myos", new=AsyncMock(return_value=err_youros)), \
             patch.object(mod, "check_ostk", new=AsyncMock(return_value=ostk_ok)):
            result = await mod.check_all(force=False)

        assert result["youros"]["check_status"] == "error"
        assert not cache_file.exists()

    @pytest.mark.asyncio
    async def test_upgrade_status_endpoint_forwards_force_param(self, client):
        mock_result = {
            "youros": {"current": "5.20.2", "latest": "5.20.2", "behind": False, "mode": "desktop", "check_status": "success"},
            "ostk": {"current": "6.0.0", "latest": "6.0.0", "behind": False},
        }
        mock_check_all = AsyncMock(return_value=mock_result)
        with patch("routers.upgrade.check_all", new=mock_check_all):
            resp = await client.get("/api/upgrade/status?force=true")
        assert resp.status_code == 200
        mock_check_all.assert_awaited_once_with(force=True)

    @pytest.mark.asyncio
    async def test_desktop_upgrade_myos_returns_error_and_success_false(self):
        from services import upgrade_check as mod

        with patch.object(mod, "_detect_install_mode", return_value="desktop"), \
             patch("subprocess.run") as mock_run:
            result = await mod.run_upgrade("myos")

        assert result["success"] is False
        assert result["message"].startswith("Error:")
        assert "https://github.com/torimeyer/youros/releases" in result["message"]
        mock_run.assert_not_called()

    def test_run_server_protects_youros_app_version(self):
        import run_server

        assert "YOUROS_APP_VERSION" in run_server._BUNDLE_PROTECTED_ENV_KEYS
