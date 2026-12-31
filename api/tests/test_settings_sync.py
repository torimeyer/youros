"""Regression tests for settings_sync safety and URL credential scrubbing."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from services import settings_sync


def _ok(stdout: str = "", stderr: str = "", returncode: int = 0) -> MagicMock:
    res = MagicMock()
    res.returncode = returncode
    res.stdout = stdout
    res.stderr = stderr
    return res


def test_pull_aborts_when_local_settings_is_corrupt_json(tmp_path):
    """BLOCKER 1: Corrupt local settings.json must abort pull instead of overwriting."""
    myos_dir = tmp_path / "youros"
    myos_dir.mkdir()
    sync_repo = tmp_path / "sync_repo"
    (sync_repo / ".git").mkdir(parents=True)
    (sync_repo / ".git" / "FETCH_HEAD").write_text("abc123\n")
    (sync_repo / "settings.json").write_text(json.dumps({"theme": "light"}))

    local_settings = myos_dir / "settings.json"
    corrupt_bytes = "{corrupt-local-settings-with-secrets"
    local_settings.write_text(corrupt_bytes)

    config_path = myos_dir / "sync_config.json"
    config_path.write_text(json.dumps({"repo_url": "git@github.com:user/sync.git"}))

    with (
        patch.object(settings_sync, "MYOS_DIR", myos_dir),
        patch.object(settings_sync, "SYNC_CONFIG_PATH", config_path),
        patch.object(settings_sync, "SYNC_REPO_PATH", sync_repo),
        patch.object(settings_sync, "_external_dispatch_disabled", return_value=False),
        patch.object(settings_sync, "_run", return_value=_ok()),
        patch.object(settings_sync, "_run_quiet", return_value=_ok()),
    ):
        with pytest.raises(RuntimeError, match="aborting"):
            settings_sync.pull()

    assert local_settings.read_text() == corrupt_bytes


def test_pull_aborts_when_local_settings_is_unreadable(tmp_path, monkeypatch):
    """BLOCKER 1: PermissionError/OSError reading local settings.json must abort pull."""
    myos_dir = tmp_path / "youros"
    myos_dir.mkdir()
    sync_repo = tmp_path / "sync_repo"
    (sync_repo / ".git").mkdir(parents=True)
    (sync_repo / ".git" / "FETCH_HEAD").write_text("abc123\n")
    (sync_repo / "settings.json").write_text(json.dumps({"theme": "light"}))

    local_settings = myos_dir / "settings.json"
    original_content = json.dumps({"anthropic_api_key": "sk-keep", "review_gate_enabled": True})
    local_settings.write_text(original_content)

    config_path = myos_dir / "sync_config.json"
    config_path.write_text(json.dumps({"repo_url": "git@github.com:user/sync.git"}))

    orig_read_text = Path.read_text

    def _fail_local_settings(self, *args, **kwargs):
        if self == local_settings:
            raise PermissionError("permission denied")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _fail_local_settings)

    with (
        patch.object(settings_sync, "MYOS_DIR", myos_dir),
        patch.object(settings_sync, "SYNC_CONFIG_PATH", config_path),
        patch.object(settings_sync, "SYNC_REPO_PATH", sync_repo),
        patch.object(settings_sync, "_external_dispatch_disabled", return_value=False),
        patch.object(settings_sync, "_run", return_value=_ok()),
        patch.object(settings_sync, "_run_quiet", return_value=_ok()),
    ):
        with pytest.raises(RuntimeError, match="aborting"):
            settings_sync.pull()

    # Restore read_text to verify the file was never overwritten.
    monkeypatch.setattr(Path, "read_text", orig_read_text)
    assert local_settings.read_text() == original_content


def test_strip_secrets_scrubs_embedded_url_credentials_and_query_params(tmp_path):
    """SHOULD 2: URLs with user:pass@ or sensitive query params are scrubbed on push."""
    myos_dir = tmp_path / "youros"
    myos_dir.mkdir()
    sync_repo = tmp_path / "sync_repo"
    (sync_repo / ".git").mkdir(parents=True)

    raw_settings = {
        "theme": "dark",
        "mcp_servers": {
            "postgres": {
                "url": "postgresql://admin:supersecret@db.internal:5432/app?sslmode=require&token=tok123&api_key=k999",
                "args": [
                    "--endpoint",
                    "https://user:pw42@mcp.example.com/sse?auth=bearer_xyz&mode=readonly&secret=shh&password=p1&key=k2",
                ],
            },
            "benign": {
                "url": "https://docs.example.com/mcp?version=2&lang=en",
            },
        },
    }
    (myos_dir / "settings.json").write_text(json.dumps(raw_settings))
    config_path = myos_dir / "sync_config.json"
    config_path.write_text(json.dumps({"repo_url": "git@github.com:user/sync.git"}))

    def _run_quiet_side_effect(cmd, cwd):
        if "diff" in cmd:
            return _ok(returncode=1)
        return _ok(returncode=0)

    with (
        patch.object(settings_sync, "MYOS_DIR", myos_dir),
        patch.object(settings_sync, "SYNC_CONFIG_PATH", config_path),
        patch.object(settings_sync, "SYNC_REPO_PATH", sync_repo),
        patch.object(settings_sync, "_external_dispatch_disabled", return_value=False),
        patch.object(settings_sync, "_run", return_value=_ok()),
        patch.object(settings_sync, "_run_quiet", side_effect=_run_quiet_side_effect),
    ):
        result = settings_sync.push()

    assert result["result"] == "pushed"
    pushed_text = (sync_repo / "settings.json").read_text()
    for secret_fragment in ("supersecret", "tok123", "k999", "pw42", "bearer_xyz", "shh", "p1", "k2"):
        assert secret_fragment not in pushed_text

    pushed = json.loads(pushed_text)
    assert pushed["mcp_servers"]["postgres"]["url"] == (
        "postgresql://db.internal:5432/app?sslmode=require"
    )
    assert pushed["mcp_servers"]["postgres"]["args"][1] == (
        "https://mcp.example.com/sse?mode=readonly"
    )
    assert pushed["mcp_servers"]["benign"]["url"] == (
        "https://docs.example.com/mcp?version=2&lang=en"
    )
