"""Sprint 1 Track C regression tests: durability, lifecycle, launchd, and install scripts."""

from __future__ import annotations

import hashlib
import asyncio
import json
import os
import plistlib
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
API_ROOT = REPO_ROOT / "api"


# ---------------------------------------------------------------------------
# 1. Onboarding script path & repo path validation
# ---------------------------------------------------------------------------


def test_youros_track_script_exists_and_is_executable():
    script = REPO_ROOT / "youros-track.sh"
    assert script.is_file(), f"Expected {script} to exist"
    assert os.access(script, os.X_OK), f"Expected {script} to be executable"


@pytest.mark.asyncio
async def test_onboarding_hooks_uses_youros_track_and_blocks_flag_injection(client, tmp_path):
    with patch("routers.onboarding.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        resp = await client.post(
            "/api/onboarding/enable-myos-hooks",
            json={"scope": "repo", "path": str(tmp_path)},
        )
    assert resp.status_code == 200
    assert resp.json()["enabled"] is True
    args = mock_run.call_args[0][0]
    assert Path(args[0]).name == "youros-track.sh"
    assert Path(args[0]).is_file()
    assert os.access(args[0], os.X_OK)

    # Flag injection must be rejected without running subprocess
    with patch("routers.onboarding.subprocess.run") as mock_run:
        resp_flag = await client.post(
            "/api/onboarding/enable-myos-hooks",
            json={"scope": "repo", "path": "--global"},
        )
    assert resp_flag.status_code == 200
    assert resp_flag.json()["enabled"] is False
    mock_run.assert_not_called()

    # Non-existent directory must be rejected without running subprocess
    with patch("routers.onboarding.subprocess.run") as mock_run:
        resp_missing = await client.post(
            "/api/onboarding/enable-myos-hooks",
            json={"scope": "repo", "path": str(tmp_path / "does-not-exist")},
        )
    assert resp_missing.status_code == 200
    assert resp_missing.json()["enabled"] is False
    mock_run.assert_not_called()


# ---------------------------------------------------------------------------
# 2. macOS launchd plists, dev-backend.sh, and backend_watchdog.sh
# ---------------------------------------------------------------------------


def test_backend_plist_template_uses_youros_vars_and_production_env():
    plist_path = REPO_ROOT / "ops" / "com.youros.backend.plist.template"
    data = plistlib.loads(plist_path.read_bytes())
    env = data["EnvironmentVariables"]
    assert env.get("YOUROS_NO_WATCHDOG") == "1"
    assert env.get("YOUROS_FORCE_RESTART") == "1"
    assert env.get("MYOS_ENV") == "production"
    assert "MYOS_NO_WATCHDOG" not in env
    assert "MYOS_FORCE_RESTART" not in env


def test_watchdog_plist_template_uses_youros_vars():
    plist_path = REPO_ROOT / "ops" / "com.youros.watchdog.plist.template"
    data = plistlib.loads(plist_path.read_bytes())
    env = data["EnvironmentVariables"]
    assert env.get("YOUROS_WATCHDOG_KILL_ONLY") == "1"
    assert env.get("YOUROS_WATCHDOG_INTERVAL") == "5"
    assert env.get("YOUROS_WATCHDOG_HEALTH_URL") == "__HEALTH_URL__"
    assert "MYOS_WATCHDOG_KILL_ONLY" not in env
    assert "MYOS_WATCHDOG_INTERVAL" not in env
    assert "MYOS_WATCHDOG_HEALTH_URL" not in env


def test_dev_backend_frontend_url_default_respects_release_mode(tmp_path):
    script = REPO_ROOT / "scripts" / "dev-backend.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    # Extract only the preamble through FRONTEND_URL export by sourcing a
    # truncated copy up to PIDFILE= so we never launch uvicorn or touch ports.
    lines = script.read_text().splitlines()
    cutoff = next(i for i, line in enumerate(lines) if line.startswith("PIDFILE="))
    # Skip the trunk guard (lines 1..8) and set -e preamble issues
    snippet = "\n".join(lines[8:cutoff]) + '\necho "FRONTEND_URL=$FRONTEND_URL"\n'

    def _eval_frontend_url(extra_env: dict[str, str], fake_home: Path) -> str:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(fake_home),
            **extra_env,
        }
        r = subprocess.run(
            ["bash", "-c", snippet, str(script)],
            capture_output=True,
            text=True,
            env=env,
        )
        assert r.returncode == 0, r.stderr
        for line in r.stdout.splitlines():
            if line.startswith("FRONTEND_URL="):
                return line.split("=", 1)[1]
        raise AssertionError(f"FRONTEND_URL not printed: {r.stdout}")

    # Dev mode defaults to https://localhost:3010
    assert _eval_frontend_url({"RELEASE_MODE": "0", "PORT": "8000"}, tmp_path) == "https://localhost:3010"

    # RELEASE_MODE=1 without localhost certs defaults to http://localhost:<port>
    assert _eval_frontend_url({"RELEASE_MODE": "1", "PORT": "8123"}, tmp_path) == "http://localhost:8123"

    # RELEASE_MODE=1 with localhost certs defaults to https://localhost:<port>
    cert_home = tmp_path / "cert_home"
    (cert_home / ".youros").mkdir(parents=True)
    (cert_home / ".youros" / "localhost.key").write_text("key")
    (cert_home / ".youros" / "localhost.crt").write_text("crt")
    assert _eval_frontend_url({"RELEASE_MODE": "1", "PORT": "8123"}, cert_home) == "https://localhost:8123"

    # Explicit FRONTEND_URL always wins
    assert (
        _eval_frontend_url(
            {"RELEASE_MODE": "1", "FRONTEND_URL": "https://custom.local:9999"}, tmp_path
        )
        == "https://custom.local:9999"
    )


def test_dev_backend_honors_legacy_myos_env_fallbacks():
    text = (REPO_ROOT / "scripts" / "dev-backend.sh").read_text()
    assert "MYOS_NO_WATCHDOG" in text
    assert "MYOS_FORCE_RESTART" in text


def test_backend_watchdog_honors_legacy_myos_env_fallbacks(tmp_path):
    script = REPO_ROOT / "scripts" / "backend_watchdog.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    text = script.read_text()
    assert "MYOS_WATCHDOG_KILL_ONLY" in text
    assert "MYOS_WATCHDOG_INTERVAL" in text
    assert "MYOS_WATCHDOG_HEALTH_URL" in text

    # Launch watchdog briefly in a throwaway state dir using ONLY legacy MYOS_* vars
    # and confirm it logs the legacy interval and health URL cleanly.
    logfile = tmp_path / "wd.log"
    pidfile = tmp_path / "wd.pid"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "YOUROS_WATCHDOG_STATE_DIR": str(tmp_path),
        "YOUROS_WATCHDOG_PIDFILE": str(pidfile),
        "YOUROS_WATCHDOG_LOGFILE": str(logfile),
        "MYOS_WATCHDOG_INTERVAL": "7",
        "MYOS_WATCHDOG_HEALTH_URL": "http://127.0.0.1:19999/api/health",
        "MYOS_WATCHDOG_KILL_ONLY": "1",
    }
    proc = subprocess.Popen(
        ["bash", str(script)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    try:
        deadline = time.monotonic() + 3.0
        log_text = ""
        while time.monotonic() < deadline:
            if logfile.exists():
                log_text = logfile.read_text()
                if "watchdog started" in log_text:
                    break
            time.sleep(0.05)
        assert "interval=7s" in log_text, f"Expected interval=7s in log, got: {log_text!r}"
        assert "health=http://127.0.0.1:19999/api/health" in log_text, (
            f"Expected legacy health URL in log, got: {log_text!r}"
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---------------------------------------------------------------------------
# 3. install.sh, start.sh, update.sh, youros-claude.sh, test_release_conventions.sh
# ---------------------------------------------------------------------------


def test_install_sh_resolves_single_python_bin_and_creates_specs_drafts():
    script = REPO_ROOT / "install.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    text = script.read_text()
    # Must resolve PYTHON_BIN once in prereqs including python3.14 and python3
    assert "python3.14" in text
    assert text.count("for cand in") == 1, (
        "install.sh must resolve PYTHON_BIN in a single loop during prereq checks and reuse it"
    )
    # Must create specs and drafts directories cleanly
    assert "specs" in text and "drafts" in text


def test_start_sh_exports_myos_env_production():
    script = REPO_ROOT / "start.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    text = script.read_text()
    assert 'export MYOS_ENV="${MYOS_ENV:-production}"' in text


def test_update_sh_preserves_pre_pull_local_before_and_protects_untracked_stash(tmp_path):
    script = REPO_ROOT / "update.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    text = script.read_text()
    # LOCAL_BEFORE must be captured from pre-pull LOCAL, not overwritten after git pull
    assert 'LOCAL_BEFORE="$LOCAL"' in text
    assert "LOCAL_BEFORE=$(git rev-parse HEAD" not in text

    # Untracked files in a conflicted stash must not be lost via unconditional git stash drop
    assert "stash@{0}^3" in text or "--include-untracked" in text

    # Real git test: create a repo with an untracked file in stash that conflicts
    # with an upstream file, extract the stash-restore logic, and verify the
    # untracked file is NOT lost when git stash pop fails.
    repo = tmp_path / "repo"
    repo.mkdir()
    git_env = {
        **os.environ,
        "HOME": str(tmp_path),
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }

    def _git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            env=git_env,
        )

    assert _git("init").returncode == 0
    (repo / "README.md").write_text("v1\n")
    assert _git("add", "README.md").returncode == 0
    assert _git("commit", "-m", "init").returncode == 0

    # User creates a tracked modification and an untracked file, then stashes with -u
    (repo / "README.md").write_text("local edit\n")
    (repo / "user_notes.txt").write_text("precious untracked content\n")
    assert _git("stash", "push", "-u", "-m", "test auto stash").returncode == 0

    # Upstream update adds user_notes.txt so git stash pop will fail
    (repo / "user_notes.txt").write_text("upstream content\n")
    assert _git("add", "user_notes.txt").returncode == 0
    assert _git("commit", "-m", "upstream adds user_notes").returncode == 0

    # Extract restore_stash_safely function from update.sh and invoke it
    assert "restore_stash_safely()" in text, "update.sh should define restore_stash_safely()"
    fn_start = text.index("restore_stash_safely()")
    # Find matching closing brace at column 0
    fn_end = text.index("\n}\n", fn_start) + 3
    fn_body = text[fn_start:fn_end]
    runner = f"""
set -e
GREEN=''
YELLOW=''
RED=''
NC=''
{fn_body}
restore_stash_safely
"""
    r = subprocess.run(["bash", "-c", runner], cwd=str(repo), capture_output=True, text=True, env=git_env)
    assert r.returncode == 0, r.stderr
    # Stash entry MUST still exist so untracked file is never destroyed!
    stash_list = _git("stash", "list").stdout.strip()
    assert stash_list != "", "Stash containing untracked files must NOT be dropped on pop conflict"
    # Verify the precious untracked file is still recoverable from stash@{0}^3
    recovered = _git("show", "stash@{0}^3:user_notes.txt")
    assert recovered.returncode == 0
    assert "precious untracked content" in recovered.stdout


def test_youros_claude_runs_exit_cleanup_trap(tmp_path):
    script = REPO_ROOT / "youros-claude.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    text = script.read_text()
    assert "exec claude" not in text

    # Set up fake HOME with staged hook and fake `claude` binary on PATH
    fake_home = tmp_path / "home"
    hook_dir = fake_home / ".youros" / "hooks"
    hook_dir.mkdir(parents=True)
    (hook_dir / "register-agent.sh").write_text("#!/usr/bin/env bash\nexit 0\n")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_claude = fake_bin / "claude"
    seen_file = tmp_path / "seen_settings.json"
    fake_claude.write_text(
        f"#!/usr/bin/env bash\n"
        f"cp .claude/settings.local.json '{seen_file}'\n"
        f"exit 42\n"
    )
    fake_claude.chmod(0o755)

    # Case 1: no pre-existing settings.local.json -> created during run, removed on exit
    workdir1 = tmp_path / "work1"
    workdir1.mkdir()
    env = {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(fake_home),
    }
    r1 = subprocess.run(["bash", str(script), "--version"], cwd=str(workdir1), capture_output=True, text=True, env=env)
    assert r1.returncode == 42, f"Expected exit code 42, got {r1.returncode}: {r1.stderr}"
    assert seen_file.exists(), "claude should have seen .claude/settings.local.json during execution"
    assert "register-agent.sh" in seen_file.read_text()
    assert not (workdir1 / ".claude" / "settings.local.json").exists(), (
        "EXIT trap must clean up .claude/settings.local.json after claude exits"
    )

    # Case 2: pre-existing settings.local.json -> restored on exit
    workdir2 = tmp_path / "work2"
    (workdir2 / ".claude").mkdir(parents=True)
    original = '{"custom": true}\n'
    (workdir2 / ".claude" / "settings.local.json").write_text(original)
    r2 = subprocess.run(["bash", str(script)], cwd=str(workdir2), capture_output=True, text=True, env=env)
    assert r2.returncode == 42
    assert (workdir2 / ".claude" / "settings.local.json").read_text() == original


def test_release_conventions_only_fails_stale_release_notes_when_release_check_1():
    script = REPO_ROOT / "scripts" / "test_release_conventions.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    text = script.read_text()
    assert "RELEASE_CHECK" in text


# ---------------------------------------------------------------------------
# 4. atomic_io.py concurrent safety & settings_store.py lock + corruption
# ---------------------------------------------------------------------------


def test_atomic_io_concurrent_writers_never_collide(tmp_path):
    from services.atomic_io import atomic_write_json

    target = tmp_path / "shared.json"
    errors: list[Exception] = []
    barrier = threading.Barrier(12)

    def _worker(tid: int) -> None:
        try:
            barrier.wait(timeout=5)
            for i in range(20):
                payload = {
                    "writer": tid,
                    "seq": i,
                    "padding": "x" * ((tid * 17 + i * 13) % 500),
                }
                atomic_write_json(target, payload)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(t,)) for t in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert errors == [], f"Concurrent atomic_write_json raised errors: {errors}"
    assert target.exists()
    data = json.loads(target.read_text())
    assert "writer" in data and "seq" in data
    # No leftover .tmp files
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], f"Leftover temp files: {leftovers}"


def test_atomic_io_uses_unique_mkstemp_paths():
    text = (API_ROOT / "services" / "atomic_io.py").read_text()
    assert "tempfile.mkstemp" in text
    assert 'p.with_suffix(p.suffix + ".tmp")' not in text


def test_settings_store_concurrent_updates_preserve_all_keys(tmp_path):
    from services import settings_store as ss

    sf = tmp_path / "settings.json"
    sf.write_text(json.dumps({"os_name": "yourOS", "features_default_on_migrated": True}))

    errors: list[Exception] = []
    barrier = threading.Barrier(10)

    with patch.object(ss, "SETTINGS_PATH", sf):
        store = ss.SettingsStore()

        def _updater(idx: int) -> None:
            try:
                barrier.wait(timeout=5)
                store.update({f"concurrent_key_{idx}": idx})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_updater, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        assert errors == [], f"Concurrent update errors: {errors}"
        final = store.load()
        for i in range(10):
            assert final.get(f"concurrent_key_{i}") == i, (
                f"Lost update for concurrent_key_{i}: {final}"
            )


def test_settings_store_quarantines_corrupt_json_and_falls_back_to_defaults(tmp_path):
    from models.schemas import Settings
    from services import settings_store as ss

    sf = tmp_path / "settings.json"
    corrupt_payload = "{not valid json at all!!!"
    sf.write_text(corrupt_payload)

    with patch.object(ss, "SETTINGS_PATH", sf):
        store = ss.SettingsStore()
        loaded = store.load()

    defaults = Settings().model_dump()
    assert loaded["default_model"] == defaults["default_model"]
    assert loaded["accent_color"] == defaults["accent_color"]

    # Corrupt file must be quarantined to settings.json.corrupt.<timestamp>
    quarantined = sorted(tmp_path.glob("settings.json.corrupt.*"))
    assert len(quarantined) == 1, f"Expected 1 quarantine file, found {quarantined}"
    assert quarantined[0].read_text() == corrupt_payload

    # Settings file on disk should now be valid JSON
    assert json.loads(sf.read_text())["default_model"] == defaults["default_model"]


# ---------------------------------------------------------------------------
# 5. upgrade_check.py tarball URL & main.py fixes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upgrade_ostk_uses_tarball_name_without_v_prefix(tmp_path):
    from services import upgrade_check as mod

    captured_urls: list[str] = []

    # Build a valid tar.gz containing a dummy `ostk` binary
    tar_buf = BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        data = b"#!/bin/sh\necho ostk 4.2.1\n"
        info = tarfile.TarInfo(name="ostk")
        info.size = len(data)
        tf.addfile(info, BytesIO(data))
    tar_bytes = tar_buf.getvalue()

    class _FakeStream:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_bytes(self, chunk_size=8192):
            yield tar_bytes

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {"tag_name": "v4.2.1"}
            resp.text = f"{hashlib.sha256(tar_bytes).hexdigest()}  ostk.tar.gz"
            return resp

        def stream(self, method, url, **kwargs):
            captured_urls.append(url)
            return _FakeStream()

    with patch("services.upgrade_check.httpx.AsyncClient", _FakeClient), \
         patch("services.upgrade_check.Path.home", return_value=tmp_path), \
         patch("services.upgrade_check._restart_stale_daemon"):
        msg = await mod._upgrade_ostk()

    assert "4.2.1" in msg and "successfully" in msg, msg
    assert len(captured_urls) == 1
    url = captured_urls[0]
    assert "/releases/download/v4.2.1/ostk-4.2.1-" in url, f"Wrong ostk tarball URL: {url}"
    assert "ostk-v4.2.1-" not in url, f"Extra 'v' in tarball filename: {url}"


@pytest.mark.asyncio
async def test_main_schedule_upgrade_check_reads_youros_key():
    import main as main_module

    added_notifications: list[dict] = []

    fake_notif = MagicMock()
    fake_notif.has_unread_of_type.return_value = False
    fake_notif.add.side_effect = lambda **kw: added_notifications.append(kw)

    async def _instant_sleep(_secs):
        return None

    fake_check_all = AsyncMock(
        return_value={
            "youros": {"current": "v3.0.0", "latest": "v3.1.0", "behind": True, "commits_behind": 4},
            "ostk": {"current": "4.0.0", "latest": "4.0.0", "behind": False},
        }
    )

    with patch("asyncio.sleep", side_effect=_instant_sleep), \
         patch("services.upgrade_check.check_all", fake_check_all), \
         patch("services.notifications.notifications_service", fake_notif):
        await main_module.schedule_upgrade_check()
        # Let the scheduled task complete
        tasks = list(main_module._STARTUP_TASKS)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    assert len(added_notifications) == 1, (
        f"Expected startup upgrade notice to fire for 'youros' key, got: {added_notifications}"
    )
    assert "4 new commits" in added_notifications[0]["body"]


def test_main_has_no_dogwalk_router_and_no_duplicate_meeting_tasks():
    import main as main_module

    route_paths = [getattr(r, "path", "") for r in main_module.app.routes]
    assert not any("/dogwalk" in p for p in route_paths), (
        f"dogwalk routes should be removed from main.py: {[p for p in route_paths if '/dogwalk' in p]}"
    )

    # Count (path, methods) pairs for meeting-tasks routes to catch duplicate mounts
    meeting_task_entries: list[tuple[str, tuple[str, ...]]] = []
    for r in main_module.app.routes:
        p = getattr(r, "path", "")
        if "meeting-tasks" in p or "meeting_tasks" in p:
            methods = tuple(sorted(getattr(r, "methods", set()) or set()))
            meeting_task_entries.append((p, methods))
    assert len(meeting_task_entries) == len(set(meeting_task_entries)), (
        f"Duplicate meeting_tasks routes mounted in main.py: {meeting_task_entries}"
    )


@pytest.mark.asyncio
async def test_install_signal_shutdown_hook_awaits_notify_and_invokes_prior_handler():
    import main as main_module

    order: list[str] = []
    prior_called = asyncio.Event()

    def _prior_handler(sig, frame):
        order.append(f"prior:{sig}")
        prior_called.set()

    async def _fake_notify(msg):
        await asyncio.sleep(0.02)
        order.append("notified")

    registered: dict[int, object] = {}
    loop = asyncio.get_running_loop()

    def _fake_add_signal_handler(sig, cb, *args):
        registered[sig] = lambda: cb(*args)

    def _fake_remove_signal_handler(sig):
        registered.pop(sig, None)
        return True

    restored: list[tuple[int, object]] = []

    def _fake_signal(sig, handler):
        restored.append((sig, handler))
        return _prior_handler

    with patch.object(loop, "add_signal_handler", side_effect=_fake_add_signal_handler), \
         patch.object(loop, "remove_signal_handler", side_effect=_fake_remove_signal_handler), \
         patch("signal.getsignal", return_value=_prior_handler), \
         patch("signal.signal", side_effect=_fake_signal), \
         patch("routers.chat.notify_active_websockets_of_shutdown", side_effect=_fake_notify), \
         patch("os.kill", side_effect=AssertionError("Must not os.kill with SIG_DFL when prior handler exists")):
        await main_module.install_signal_shutdown_hook()
        assert signal.SIGTERM in registered
        # Trigger the installed handler
        registered[signal.SIGTERM]()
        await asyncio.wait_for(prior_called.wait(), timeout=2.0)

    assert order == ["notified", f"prior:{signal.SIGTERM}"], (
        f"Expected WebSocket notify BEFORE invoking prior handler, got: {order}"
    )
    assert any(sig == signal.SIGTERM and h is _prior_handler for sig, h in restored)


@pytest.mark.asyncio
async def test_lifespan_shutdown_evicts_warm_claude_procs(tmp_path, monkeypatch):
    import main as main_module

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.setenv("YOUROS_STANDBY", "1")
    monkeypatch.setattr(main_module, "notify_chat_clients_on_shutdown", AsyncMock())
    monkeypatch.setattr(main_module, "install_signal_shutdown_hook", AsyncMock())
    monkeypatch.setattr("services.nonblocking_logging.install_nonblocking_logging", lambda: None)
    monkeypatch.setattr("services.nonblocking_logging.shutdown_nonblocking_logging", lambda: None)

    evict_mock = MagicMock()
    with patch("services.claude_code_provider.evict_all_warm_procs", evict_mock):
        async with main_module.lifespan(main_module.app):
            evict_mock.assert_not_called()
    evict_mock.assert_called_once()
