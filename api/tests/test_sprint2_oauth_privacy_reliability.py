"""Sprint 2 Track 2D regression tests: OAuth CSRF, open redirects, permissions,
event-loop offloading, timeouts, pipe deadlock, watchdog sliding window,
atomic issues.jsonl writes, briefing_enabled gating, and PRIVACY.md accuracy.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ---------------------------------------------------------------------------
# 1. Slack OAuth CSRF state (/api/slack/auth & /api/slack/callback)
# ---------------------------------------------------------------------------


@pytest.mark.enterprise
@pytest.mark.asyncio
async def test_slack_auth_mints_and_includes_csrf_state(client):
    """GET /api/slack/auth must generate a cryptographic state and include it in the URL."""
    from routers import slack as slack_router

    slack_router._SLACK_OAUTH_STATES.clear()
    with patch("routers.slack._get_slack_client_id", return_value="cid-123"):
        resp = await client.get("/api/slack/auth")

    assert resp.status_code == 200
    url = resp.json()["url"]
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    state = qs.get("state", [""])[0]
    assert len(state) >= 32
    assert state in slack_router._SLACK_OAUTH_STATES


@pytest.mark.enterprise
@pytest.mark.asyncio
async def test_slack_callback_rejects_missing_empty_and_unknown_state(client):
    """GET /api/slack/callback must strictly reject missing, empty, or bogus state."""
    from routers import slack as slack_router

    slack_router._SLACK_OAUTH_STATES.clear()
    with patch("routers.slack._get_slack_client_id", return_value="cid"), \
         patch("routers.slack._get_slack_client_secret", return_value="sec"), \
         patch("routers.slack.slack_service") as mock_svc:
        mock_svc.exchange_code = AsyncMock()

        for params in (
            {"code": "abc"},
            {"code": "abc", "state": ""},
            {"code": "abc", "state": "forged-state"},
        ):
            resp = await client.get("/api/slack/callback", params=params, follow_redirects=False)
            assert resp.status_code == 400, f"Expected 400 for params={params}, got {resp.status_code}"

        mock_svc.exchange_code.assert_not_awaited()


@pytest.mark.enterprise
@pytest.mark.asyncio
async def test_slack_callback_rejects_expired_and_replayed_state(client):
    """Expired state is rejected; valid state is one-time-use only."""
    from routers import slack as slack_router

    slack_router._SLACK_OAUTH_STATES.clear()
    slack_router._SLACK_OAUTH_STATES["expired-state"] = time.time() - 10

    with patch("routers.slack._get_slack_client_id", return_value="cid"), \
         patch("routers.slack._get_slack_client_secret", return_value="sec"), \
         patch("routers.slack.slack_service") as mock_svc:
        mock_svc.exchange_code = AsyncMock()

        resp_expired = await client.get(
            "/api/slack/callback",
            params={"code": "abc", "state": "expired-state"},
            follow_redirects=False,
        )
        assert resp_expired.status_code == 400

        # Mint a real state via /slack/auth
        auth_resp = await client.get("/api/slack/auth")
        state = urllib.parse.parse_qs(urllib.parse.urlparse(auth_resp.json()["url"]).query)["state"][0]

        first = await client.get(
            "/api/slack/callback",
            params={"code": "abc", "state": state},
            follow_redirects=False,
        )
        assert first.status_code in (302, 307)
        assert mock_svc.exchange_code.await_count == 1

        # Replay of the same state must fail
        second = await client.get(
            "/api/slack/callback",
            params={"code": "abc", "state": state},
            follow_redirects=False,
        )
        assert second.status_code == 400
        assert mock_svc.exchange_code.await_count == 1


def test_slack_oauth_state_store_is_bounded():
    """Minting many Slack OAuth states must not grow memory without bound."""
    from routers import slack as slack_router

    slack_router._SLACK_OAUTH_STATES.clear()
    limit = slack_router._SLACK_STATE_MAX_ENTRIES
    for _ in range(limit + 50):
        slack_router._mint_slack_oauth_state()
    assert len(slack_router._SLACK_OAUTH_STATES) <= limit


# ---------------------------------------------------------------------------
# 2. Auth router: blank state rejection, no /tmp debug log, to_thread offload
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_slack_callback_rejects_blank_or_missing_state(client):
    """/api/auth/slack/callback must reject missing or empty state (no CSRF bypass)."""
    with patch("routers.auth._slack_client_id", return_value="cid"), \
         patch("routers.auth._slack_client_secret", return_value="sec"), \
         patch("services.slack.exchange_code", new_callable=AsyncMock) as mock_exchange:
        for qs in ("?code=abc", "?code=abc&state="):
            resp = await client.get(f"/api/auth/slack/callback{qs}", follow_redirects=False)
            assert resp.status_code in (302, 307)
            assert "auth_error=invalid_state" in resp.headers["location"]

        mock_exchange.assert_not_awaited()


@pytest.mark.asyncio
async def test_google_callback_offloads_drive_exchange_and_writes_no_tmp_debug_log(client):
    """Drive code exchange must run in a worker thread and never write /tmp/gmail-oauth-debug.log."""
    from services.oauth_state import drive_oauth_states

    debug_log = Path("/tmp/gmail-oauth-debug.log")
    debug_log.unlink(missing_ok=True)

    main_thread_id = threading.get_ident()
    exchange_threads: list[int] = []

    def _failing_exchange(code: str, redirect_uri: str) -> None:
        exchange_threads.append(threading.get_ident())
        raise RuntimeError("boom: secret_code_123")

    state = "drive-offload-state"
    drive_oauth_states[state] = {
        "return_to": "https://localhost:8000/gmail",
        "redirect_uri": "https://localhost:8000/api/auth/google/callback",
        "expires": time.time() + 300,
    }

    with patch("routers.auth._drive_exchange_code", side_effect=_failing_exchange):
        resp = await client.get(
            f"/api/auth/google/callback?code=secret-code&state={state}",
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert "error=token_exchange_failed" in resp.headers["location"]
    assert len(exchange_threads) == 1
    assert exchange_threads[0] != main_thread_id, "_drive_exchange_code must run off the event loop"
    assert not debug_log.exists(), "/tmp/gmail-oauth-debug.log must never be written"


# ---------------------------------------------------------------------------
# 3. Open redirect protection across drive.py, github.py, atlassian.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "module_path",
    [
        "routers.drive",
        "routers.github",
        "routers.atlassian",
    ],
)
def test_validate_return_to_blocks_open_redirect_spoofs(module_path, monkeypatch):
    """Strict urlparse validation must block host suffix, userinfo, and protocol-relative spoofs."""
    import importlib

    mod = importlib.import_module(module_path)
    monkeypatch.setenv("FRONTEND_URL", "https://localhost:8000")

    fake_req = MagicMock()
    fake_req.base_url = "https://localhost:8000/"
    default = "https://localhost:8000/default"

    # Valid same-origin absolute URLs and safe relative paths
    assert mod._validate_return_to("https://localhost:8000/drive", default, fake_req) == "https://localhost:8000/drive"
    assert mod._validate_return_to("https://localhost:8000/settings?tab=1", default, fake_req) == "https://localhost:8000/settings?tab=1"
    assert mod._validate_return_to("/onboarding", default, fake_req) == "https://localhost:8000/onboarding"
    assert mod._validate_return_to("/settings?tab=google", default, fake_req) == "https://localhost:8000/settings?tab=google"

    # Open-redirect payloads that MUST fall back to default
    evil_targets = [
        "https://localhost:8000.evil.com/phish",
        "https://localhost:8000@evil.com/phish",
        "https://evil.com/phish",
        "http://localhost:8000/drive",
        "https://localhost:3010/drive",
        "//evil.com/phish",
        "///evil.com/phish",
        "/\\evil.com/phish",
        "/@evil.com/phish",
        "javascript:alert(1)",
        "https://localhost:8000/ok\r\nLocation: https://evil.com",
    ]
    for evil in evil_targets:
        result = mod._validate_return_to(evil, default, fake_req)
        assert result == default, f"{module_path}._validate_return_to({evil!r}) returned {result!r}, expected {default!r}"


# ---------------------------------------------------------------------------
# 4. secret_files.py tightens ~/.youros/ (0700) and slack_workspaces/*.json (0600)
# ---------------------------------------------------------------------------


def test_tighten_secret_file_modes_tightens_home_dir_and_slack_workspaces(tmp_path):
    """Startup tightening must set ~/.youros to 0700 and slack_workspaces/*.json to 0600."""
    from services.secret_files import tighten_secret_file_modes

    home = tmp_path / "youros_home"
    home.mkdir()
    home.chmod(0o755)

    ws_dir = home / "slack_workspaces"
    ws_dir.mkdir()
    ws_dir.chmod(0o755)
    ws_file = ws_dir / "T12345.json"
    ws_file.write_text('{"access_token": "xoxb-secret"}')
    ws_file.chmod(0o644)

    changed = tighten_secret_file_modes(home)

    assert stat.S_IMODE(home.stat().st_mode) == 0o700
    assert stat.S_IMODE(ws_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(ws_file.stat().st_mode) == 0o600
    assert any("T12345.json" in c for c in changed)


# ---------------------------------------------------------------------------
# 5. Google OAuth urllib timeouts
# ---------------------------------------------------------------------------


def test_google_auth_urlopen_calls_pass_timeout(tmp_path, monkeypatch):
    """exchange_code, _refresh_if_needed, and revoke must pass timeout=15 to urlopen."""
    from services import google_auth as ga

    creds_path = tmp_path / "google_credentials.json"
    creds_path.write_text(json.dumps({"web": {"client_id": "cid", "client_secret": "sec"}}))
    token_path = tmp_path / "google_token.json"

    monkeypatch.setattr(ga, "MYOS_DIR", tmp_path)
    monkeypatch.setattr(ga, "DRIVE_CACHE_DIR", tmp_path / "drive_cache")
    monkeypatch.setattr(ga, "CREDENTIALS_PATH", creds_path)
    monkeypatch.setattr(ga, "TOKEN_PATH", token_path)

    timeouts_seen: list[object] = []

    def _fake_urlopen(req, *args, **kwargs):
        timeouts_seen.append(kwargs.get("timeout"))
        resp = MagicMock()
        resp.read.return_value = json.dumps({
            "access_token": "tok",
            "refresh_token": "rt",
            "expires_in": 3600,
        }).encode()
        resp.__enter__ = lambda s: s
        resp.__exit__ = MagicMock(return_value=False)
        return resp

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        ga.exchange_code("code-1", "https://localhost:8000/api/auth/google/callback")
        ga._refresh_if_needed({"access_token": "old", "refresh_token": "rt", "expires_at": 0})
        ga.revoke()

    assert timeouts_seen == [15, 15, 15], f"Expected timeout=15 on all urlopen calls, got {timeouts_seen}"


# ---------------------------------------------------------------------------
# 6. files.py: async offload for preview handlers, 50MB cap on raw_file, SVG CSP
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_files_preview_runs_non_pdf_parsers_off_event_loop(client, tmp_path):
    """CSV (and docx/xlsx/pptx) parsers must execute in a worker thread via asyncio.to_thread."""
    csv_file = tmp_path / "sample.csv"
    csv_file.write_text("a,b\n1,2\n")

    main_thread_id = threading.get_ident()
    parser_threads: list[int] = []

    from routers import files as files_router

    orig_csv = files_router._read_csv

    def _tracked_csv(path: Path) -> dict:
        parser_threads.append(threading.get_ident())
        return orig_csv(path)

    with patch("routers.projects.TORIOS_DIR", tmp_path), \
         patch.dict(files_router._RICH_HANDLERS, {".csv": _tracked_csv}):
        resp = await client.get("/api/files/preview?path=sample.csv")

    assert resp.status_code == 200
    assert len(parser_threads) == 1
    assert parser_threads[0] != main_thread_id, "CSV preview parser ran on the event loop thread"


@pytest.mark.asyncio
async def test_files_raw_caps_oversized_file_and_preserves_svg_csp(client, tmp_path):
    """/files/raw must reject files over 50 MB with 413 and keep SVG sandbox CSP intact."""
    svg = tmp_path / "diagram.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')

    huge = tmp_path / "huge.bin"
    # Create a sparse file larger than 50 MB without writing 50 MB of data.
    with huge.open("wb") as f:
        f.seek(51 * 1024 * 1024)
        f.write(b"\x00")

    with patch("routers.projects.TORIOS_DIR", tmp_path):
        svg_resp = await client.get("/api/files/raw?path=diagram.svg")
        huge_resp = await client.get("/api/files/raw?path=huge.bin")

    assert svg_resp.status_code == 200
    assert svg_resp.headers.get("content-security-policy") == "default-src 'none'; sandbox"
    assert svg_resp.headers.get("x-content-type-options") == "nosniff"
    assert huge_resp.status_code == 413


# ---------------------------------------------------------------------------
# 7. projects.py: GET /api/docs/recent offloads os.walk to worker thread
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recent_docs_runs_os_walk_off_event_loop(client, tmp_path):
    """GET /api/docs/recent must offload os.walk and file reads via asyncio.to_thread."""
    (tmp_path / "notes.md").write_text("# Notes\n\nHello from disk.\n")

    main_thread_id = threading.get_ident()
    walk_threads: list[int] = []
    real_walk = os.walk

    def _tracked_walk(*args, **kwargs):
        walk_threads.append(threading.get_ident())
        return real_walk(*args, **kwargs)

    fake_home = tmp_path / "home"
    fake_home.mkdir()

    with patch("routers.projects.TORIOS_DIR", tmp_path), \
         patch("routers.projects.os.walk", side_effect=_tracked_walk), \
         patch.dict(os.environ, {"YOUROS_HOME": str(fake_home)}):
        resp = await client.get("/api/docs/recent")

    assert resp.status_code == 200
    assert any(f["name"] == "notes.md" for f in resp.json()["files"])
    assert walk_threads, "Expected os.walk to be called"
    assert all(tid != main_thread_id for tid in walk_threads), "os.walk ran on the event loop thread"


# ---------------------------------------------------------------------------
# 8. workflows.py: background task strong references
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_workflows_start_tracks_and_discards_background_task(client, tmp_path):
    """POST /api/workflows/{id}/run must retain background task refs until done."""
    from routers import workflows as wf_router

    wf_file = tmp_path / "workflows.json"
    gate = asyncio.Event()
    started = asyncio.Event()

    async def _slow_run(workflow_id: str, start):
        started.set()
        await gate.wait()
        start.finish()

    with patch("services.workflows.WORKFLOWS_FILE", wf_file), \
         patch("services.workflows.MYOS_DIR", tmp_path), \
         patch("routers.workflows.run_workflow", side_effect=_slow_run):
        create_r = await client.post(
            "/api/workflows",
            json={"name": "Tracked", "steps": [{"agent_name": "a1", "prompt": "go"}]},
        )
        wf_id = create_r.json()["workflow"]["id"]

        run_r = await client.post(f"/api/workflows/{wf_id}/run")
        assert run_r.status_code == 200

        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert len(wf_router._BACKGROUND_TASKS) >= 1

        gate.set()
        await asyncio.sleep(0.05)
        assert len(wf_router._BACKGROUND_TASKS) == 0


# ---------------------------------------------------------------------------
# 9. agentfiles.py: DEVNULL stdio (no pipe deadlock) & child reaping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agentfile_run_uses_devnull_and_reaps_child(client, tmp_path):
    """run_agentfile must use DEVNULL (not PIPE) and reap the subprocess in a tracked task."""
    from routers import agentfiles as af_router

    af = tmp_path / "fast.agent"
    af.write_text('FROM auto\nPROMPT "hi"\n')

    # Use a real short-lived subprocess via python so we verify actual reaping.
    real_exec = asyncio.create_subprocess_exec
    captured_kwargs: dict = {}

    async def _wrapped_exec(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return await real_exec(sys.executable, "-c", "print('x' * 200000)", **kwargs)

    with patch("routers.agentfiles.AGENTS_DIR", tmp_path), \
         patch("routers.agentfiles.asyncio.create_subprocess_exec", side_effect=_wrapped_exec), \
         patch("routers.agentfiles.asyncio.sleep", new_callable=AsyncMock):
        resp = await client.post("/api/agentfiles/fast/run")

    assert resp.status_code == 200
    assert captured_kwargs.get("stdout") == asyncio.subprocess.DEVNULL
    assert captured_kwargs.get("stderr") == asyncio.subprocess.DEVNULL

    # Wait briefly for the tracked reaper task to finish and clear.
    for _ in range(40):
        if not af_router._REAP_TASKS:
            break
        await asyncio.sleep(0.05)
    assert len(af_router._REAP_TASKS) == 0


# ---------------------------------------------------------------------------
# 10. agent_watchdog.py: sliding-window stall detection
# ---------------------------------------------------------------------------


def test_watchdog_sliding_window_detects_stall_after_initial_progress():
    """An agent that makes early progress and then freezes must be declared stalled."""
    from services.agent_watchdog import AgentWatchdog, WatchdogState

    wd = AgentWatchdog(agent_name="later-stall", stall_threshold_seconds=90)
    t0 = 1000.0
    # Progress at t=0 -> t=30, then flatlined for 95 seconds (t=30 -> t=125)
    wd._states.append(WatchdogState(taken_at=t0, transcript_bytes=1000, log_mtime=None, pid_alive=True))
    wd._states.append(WatchdogState(taken_at=t0 + 30, transcript_bytes=2500, log_mtime=None, pid_alive=True))
    wd._states.append(WatchdogState(taken_at=t0 + 60, transcript_bytes=2500, log_mtime=None, pid_alive=True))
    assert wd.is_stalled() is False  # only 30s since last progress

    wd._states.append(WatchdogState(taken_at=t0 + 125, transcript_bytes=2500, log_mtime=None, pid_alive=True))
    assert wd.is_stalled() is True  # 95s >= 90s since last progress at t0 + 30

    # If the agent resumes writing, it is no longer stalled
    wd._states.append(WatchdogState(taken_at=t0 + 130, transcript_bytes=3000, log_mtime=None, pid_alive=True))
    assert wd.is_stalled() is False


def test_watchdog_sliding_window_detects_stall_after_log_progress():
    """Log mtime progress resets the stall clock, but freezing afterward still triggers stall."""
    from services.agent_watchdog import AgentWatchdog, WatchdogState

    wd = AgentWatchdog(
        agent_name="log-stall",
        progress_log_path=Path("/tmp/fake.log"),
        stall_threshold_seconds=60,
    )
    t0 = 2000.0
    wd._states.append(WatchdogState(taken_at=t0, transcript_bytes=500, log_mtime=t0, pid_alive=True))
    wd._states.append(WatchdogState(taken_at=t0 + 20, transcript_bytes=500, log_mtime=t0 + 20, pid_alive=True))
    wd._states.append(WatchdogState(taken_at=t0 + 50, transcript_bytes=500, log_mtime=t0 + 20, pid_alive=True))
    assert wd.is_stalled() is False

    wd._states.append(WatchdogState(taken_at=t0 + 85, transcript_bytes=500, log_mtime=t0 + 20, pid_alive=True))
    assert wd.is_stalled() is True


# ---------------------------------------------------------------------------
# 11. ostk.py: atomic_write_text for issues.jsonl
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ostk_update_task_status_writes_issues_jsonl_atomically(tmp_path):
    """update_task_status must use atomic_write_text instead of direct Path.write_text."""
    from services import ostk as ostk_mod
    from services.ostk import OstkService

    issues_dir = tmp_path / ".ostk" / "needles"
    issues_dir.mkdir(parents=True, exist_ok=True)
    issues_path = issues_dir / "issues.jsonl"
    issues_path.write_text(json.dumps({"id": "t-1", "status": "in_progress", "title": "Demo"}) + "\n")

    client_obj = OstkService(cwd=str(tmp_path))
    atomic_calls: list[Path] = []
    real_atomic = ostk_mod.atomic_write_text

    def _spy_atomic(path, content, **kwargs):
        atomic_calls.append(Path(path))
        return real_atomic(path, content, **kwargs)

    with patch("services.ostk.atomic_write_text", side_effect=_spy_atomic):
        result = await client_obj.update_task_status("t-1", "open")

    assert "open" in result
    assert issues_path in atomic_calls
    saved = json.loads(issues_path.read_text().strip())
    assert saved["status"] == "open"


# ---------------------------------------------------------------------------
# 12. briefing.py: briefing_enabled=False prevents Google Calendar fetch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_briefing_never_fetches_google_calendar(tmp_path):
    """When briefing_enabled is False, generate_briefing must not fetch Google Calendar."""
    import services.briefing as bf

    cal_mock = AsyncMock(return_value=[{"summary": "Standup"}])

    with patch.object(bf, "BRIEFING_STATE_PATH", tmp_path / "briefing_state.json"), \
         patch("services.briefing.settings_store") as mock_settings, \
         patch("services.google_auth.is_authenticated", return_value=True), \
         patch("services.calendar.get_today_events", cal_mock):
        mock_settings.get.side_effect = lambda key, default=None: False if key == "briefing_enabled" else default
        result = await bf.generate_briefing()
        facts = await bf._gather_briefing_facts()

    assert result == ""
    assert facts["events"] == []
    cal_mock.assert_not_awaited()


# ---------------------------------------------------------------------------
# 13. PRIVACY.md accuracy and style
# ---------------------------------------------------------------------------


def test_privacy_md_reconciles_outbound_and_local_behavior():
    """PRIVACY.md must document DuckDuckGo, optional Giphy, startup upgrade check,
    local-only fleet metrics, and contain zero em-dashes.
    """
    privacy_path = Path(__file__).resolve().parent.parent.parent / "PRIVACY.md"
    text = privacy_path.read_text(encoding="utf-8")
    lower = text.lower()

    assert "\u2014" not in text, "PRIVACY.md must not contain em-dashes"
    assert "duckduckgo" in lower
    assert "giphy_api_key" in lower
    assert "startup" in lower and ("upgrade" in lower or "version check" in lower)
    assert "fleet metrics" in lower
    assert "telemetry" in lower
