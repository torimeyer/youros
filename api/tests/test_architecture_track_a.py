"""Track A regression tests: backend security, tool approvals, safe undo,
secret file permissions, settings sync secret stripping, and runtime fixes.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _extract_approval_id(text: str) -> str:
    match = re.search(r"approval_id[:=]\s*([A-Za-z0-9_-]+)", text)
    assert match, f"Expected approval_id in preview, got: {text!r}"
    return match.group(1)


@pytest.fixture(autouse=True)
def _reset_track_a_approvals():
    from services import tool_approvals

    tool_approvals._reset_for_tests()
    yield
    tool_approvals._reset_for_tests()


# ---------------------------------------------------------------------------
# 1. api/services/auth.py Team-mode loopback guard
# ---------------------------------------------------------------------------


class TestTeamModeLoopbackAuth:
    def _seed_org(self, tmp_path: Path) -> Path:
        ent_path = tmp_path / "enterprise.json"
        ent_path.write_text(
            json.dumps(
                {
                    "org": {"id": "org1", "name": "Acme"},
                    "members": [
                        {"id": "m1", "email": "admin@acme.com", "role": "admin"}
                    ],
                }
            )
        )
        return ent_path

    def test_team_mode_allows_loopback_admin_fallback(self, tmp_path, monkeypatch):
        from services.auth import get_current_user

        monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
        ent_path = self._seed_org(tmp_path)

        for host in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "testclient"):
            req = MagicMock()
            req.cookies = {}
            req.headers = {}
            req.client.host = host
            with patch("services.enterprise_store.ENTERPRISE_PATH", ent_path):
                user = get_current_user(req)
            assert user is not None
            assert user["role"] == "admin"
            assert user["email"] == "admin@acme.com"

    def test_team_mode_rejects_non_loopback_client_without_session(
        self, tmp_path, monkeypatch
    ):
        from services.auth import get_current_user

        monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
        ent_path = self._seed_org(tmp_path)

        for host in ("192.168.1.50", "203.0.113.5"):
            req = MagicMock()
            req.cookies = {}
            req.headers = {}
            req.client.host = host
            with patch("services.enterprise_store.ENTERPRISE_PATH", ent_path):
                with pytest.raises(HTTPException) as exc_info:
                    get_current_user(req)
            assert exc_info.value.status_code == 401
            assert exc_info.value.detail == "Not authenticated. Log in required."

    def test_team_mode_rejects_non_loopback_x_forwarded_for(
        self, tmp_path, monkeypatch
    ):
        from services.auth import get_current_user

        monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
        ent_path = self._seed_org(tmp_path)

        req = MagicMock()
        req.cookies = {}
        req.headers = {"X-Forwarded-For": "203.0.113.5, 127.0.0.1"}
        req.client.host = "127.0.0.1"
        with patch("services.enterprise_store.ENTERPRISE_PATH", ent_path):
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(req)
        assert exc_info.value.status_code == 401

    def test_team_mode_missing_host_outside_pytest_fails_closed(
        self, tmp_path, monkeypatch
    ):
        from services.auth import get_current_user

        monkeypatch.setenv("YOUROS_TEAM_MODE_ENABLED", "1")
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        ent_path = self._seed_org(tmp_path)

        req = MagicMock()
        req.cookies = {}
        req.headers = {}
        req.client = None
        with patch("services.enterprise_store.ENTERPRISE_PATH", ent_path):
            with pytest.raises(HTTPException) as exc_info:
                get_current_user(req)
        assert exc_info.value.status_code == 401


# ---------------------------------------------------------------------------
# 2. api/services/tool_executor.py approvals, secret paths, and base URL
# ---------------------------------------------------------------------------


class TestToolExecutorHardening:
    def test_gated_tools_expose_optional_approval_id_in_schema(self):
        from services.tool_executor import TOOL_DEFINITIONS

        by_name = {t["name"]: t for t in TOOL_DEFINITIONS}
        for name in (
            "chat_monitor",
            "delete_emails",
            "write_file",
            "edit_file",
            "git_commit",
        ):
            schema = by_name[name]["input_schema"]
            assert "approval_id" in schema["properties"], name
            assert "approval_id" not in schema.get("required", []), name

    @pytest.mark.asyncio
    async def test_chat_monitor_always_requires_approval(self):
        from services import tool_approvals
        from services.parked_tasks_store import parked_tasks_store
        from services.tool_executor import execute_tool

        args = {
            "label": "Watch build",
            "command": "echo READY",
            "pattern": "READY",
            "timeout_seconds": 30,
        }
        with patch.object(parked_tasks_store, "park") as park_mock:
            preview = await execute_tool("chat_monitor", args)
            park_mock.assert_not_called()
            aid = _extract_approval_id(preview)

            unapproved = await execute_tool(
                "chat_monitor", {**args, "approval_id": aid}
            )
            park_mock.assert_not_called()
            assert "not approved" in unapproved.lower()

            preview2 = await execute_tool("chat_monitor", args)
            aid2 = _extract_approval_id(preview2)
            assert tool_approvals.approve(aid2) is True

            started = await execute_tool(
                "chat_monitor", {**args, "approval_id": aid2}
            )
            assert "Monitor started" in started
            park_mock.assert_called_once()

    @pytest.mark.asyncio
    async def test_write_edit_and_git_commit_require_approval_in_ask_before_edits(
        self, tmp_path, monkeypatch
    ):
        from services import tool_approvals
        from services.tool_executor import execute_tool

        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", tmp_path)

        target = tmp_path / "notes.txt"
        with patch(
            "services.settings_store.get_agent_permission_mode",
            return_value="ask_before_edits",
        ):
            # write_file gated
            w_preview = await execute_tool(
                "write_file", {"path": str(target), "content": "hello v1"}
            )
            assert not target.exists()
            w_aid = _extract_approval_id(w_preview)
            assert tool_approvals.approve(w_aid) is True
            w_res = await execute_tool(
                "write_file",
                {"path": str(target), "content": "hello v1", "approval_id": w_aid},
            )
            assert "Wrote" in w_res
            assert target.read_text() == "hello v1"

            # edit_file gated
            e_preview = await execute_tool(
                "edit_file",
                {
                    "path": str(target),
                    "old_text": "hello v1",
                    "new_text": "hello v2",
                },
            )
            assert target.read_text() == "hello v1"
            e_aid = _extract_approval_id(e_preview)
            assert tool_approvals.approve(e_aid) is True
            e_res = await execute_tool(
                "edit_file",
                {
                    "path": str(target),
                    "old_text": "hello v1",
                    "new_text": "hello v2",
                    "approval_id": e_aid,
                },
            )
            assert "Edited" in e_res
            assert target.read_text() == "hello v2"

            # git_commit gated
            with patch(
                "services.tool_executor.asyncio.create_subprocess_exec"
            ) as exec_mock:
                c_preview = await execute_tool(
                    "git_commit", {"message": "Save notes"}
                )
                exec_mock.assert_not_called()
                c_aid = _extract_approval_id(c_preview)
                assert tool_approvals.approve(c_aid) is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "secret_rel",
        [
            ".env",
            "settings.json",
            "enterprise.json",
            "session_secret",
            "vapid_keys.json",
            "push_subscriptions.json",
            "signing.key",
            "orgs/acme/signing.key",
        ],
    )
    async def test_safe_write_path_and_resolve_tasks_file_reject_secret_paths(
        self, tmp_path, monkeypatch, secret_rel
    ):
        from services.tool_executor import _resolve_tasks_file, execute_tool

        workspace = tmp_path / "ws"
        workspace.mkdir()
        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", workspace)

        write_res = await execute_tool(
            "write_file", {"path": secret_rel, "content": "injected"}
        )
        assert "error" in write_res.lower()
        assert not (workspace / secret_rel).exists()

        # Even if the secret file already exists on disk, edit_file and
        # _resolve_tasks_file must refuse it.
        secret_file = workspace / secret_rel
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text("- Secret bullet item\n")

        edit_res = await execute_tool(
            "edit_file",
            {
                "path": secret_rel,
                "old_text": "Secret",
                "new_text": "Tampered",
            },
        )
        assert "error" in edit_res.lower()
        assert secret_file.read_text() == "- Secret bullet item\n"
        assert _resolve_tasks_file(str(secret_file)) is None
        assert _resolve_tasks_file(secret_rel) is None

    def test_resolve_tasks_file_rejects_outside_workspace(self, tmp_path, monkeypatch):
        from services.tool_executor import _resolve_tasks_file

        workspace = tmp_path / "workspace"
        workspace.mkdir()
        outside = tmp_path / "outside.md"
        outside.write_text("- Do secret thing\n")
        monkeypatch.setattr("config.PROJECT_ROOT", workspace)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", workspace)
        monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "youros_home"))

        assert _resolve_tasks_file(str(outside)) is None

    def test_ls_readonly_check_uses_safe_readonly_arg(self, tmp_path, monkeypatch):
        from services.tool_executor import _is_safe_readonly_command

        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path)
        assert _is_safe_readonly_command("ls") is True
        assert _is_safe_readonly_command("ls -la") is True
        assert _is_safe_readonly_command("ls subdir") is True
        assert _is_safe_readonly_command("ls /etc") is False
        assert _is_safe_readonly_command("ls ../outside") is False
        assert _is_safe_readonly_command("ls enterprise.json") is False

    @pytest.mark.asyncio
    async def test_create_tasks_from_spec_blocks_prefix_spoof_dir(
        self, tmp_path, monkeypatch
    ):
        from services import ostk as ostk_mod
        from services.tool_executor import execute_tool

        real_specs = tmp_path / "specs"
        real_specs.mkdir()
        spoof_specs = tmp_path / "specs_evil"
        spoof_specs.mkdir()
        spoof_file = spoof_specs / "plan.md"
        spoof_file.write_text("# Plan\n")

        monkeypatch.setattr(ostk_mod, "USER_SPECS_DIR", real_specs)
        monkeypatch.setenv("YOUROS_USER_SPECS_DIR", str(real_specs))

        res = await execute_tool(
            "create_tasks_from_spec", {"spec_path": str(spoof_file)}
        )
        assert "Cannot decompose spec" in res

    def test_allowed_read_roots_drops_hardcoded_home_myos_and_docstring_clean(
        self, tmp_path, monkeypatch
    ):
        from services import tool_executor

        fake_home = tmp_path / "fake_home"
        fake_home.mkdir()
        monkeypatch.setattr("config.PROJECT_ROOT", tmp_path / "repo")
        monkeypatch.setenv("YOUROS_HOME", str(fake_home / ".youros"))
        with patch.object(tool_executor.Path, "home", return_value=fake_home):
            roots = tool_executor._allowed_read_roots()
        assert (fake_home / "myos").resolve() not in roots
        assert "ToriChat" not in (tool_executor.__doc__ or "")
        assert "yourOS chat" in (tool_executor.__doc__ or "")

    def test_local_api_base_url_honors_port_and_tls_certs(self, tmp_path, monkeypatch):
        from services import tool_executor

        home = tmp_path / "youros_home"
        home.mkdir()
        monkeypatch.setenv("YOUROS_HOME", str(home))
        monkeypatch.delenv("PORT", raising=False)
        monkeypatch.setenv("UVICORN_PORT", "18123")

        assert tool_executor._local_api_base_url() == "http://127.0.0.1:18123"

        (home / "localhost.crt").write_text("cert")
        assert tool_executor._local_api_base_url() == "http://127.0.0.1:18123"

        (home / "localhost.key").write_text("key")
        monkeypatch.setenv("PORT", "19000")
        assert tool_executor._local_api_base_url() == "https://127.0.0.1:19000"


# ---------------------------------------------------------------------------
# 3. TurnAuditStore & turn_audit router hardening + direct write recording
# ---------------------------------------------------------------------------


class TestTurnAuditHardening:
    @pytest.mark.asyncio
    async def test_direct_tool_writes_recorded_without_gen_table(
        self, tmp_path, monkeypatch
    ):
        from services.tool_executor import execute_tool
        from services.turn_audit_store import TurnAuditStore

        repo = tmp_path / "repo"
        repo.mkdir()
        audit_data = tmp_path / "audit_data"
        audit_data.mkdir()

        monkeypatch.setattr("config.PROJECT_ROOT", repo)
        monkeypatch.setattr("services.tool_executor.WORKSPACE", repo)

        target = repo / "app.py"
        target.write_text("x = 1\n")

        store = TurnAuditStore(data_dir=audit_data)
        turn_id = store.begin_turn("tab-direct", repo_root=repo)
        await execute_tool("edit_file", {
            "path": str(target),
            "old_text": "x = 1",
            "new_text": "x = 2",
        })
        store.end_turn(turn_id)

        changes = store.get_file_changes(turn_id)
        assert len(changes) == 1
        assert changes[0]["path"] == str(target.resolve())
        assert "-x = 1" in changes[0]["diff"]
        assert "+x = 2" in changes[0]["diff"]

        store.undo_file(turn_id, str(target.resolve()))
        assert target.read_text() == "x = 1\n"

        store.redo_file(turn_id, str(target.resolve()))
        assert target.read_text() == "x = 2\n"

    def test_end_turn_defaults_gen_table_to_recorded_repo_root_and_youros_api_writer(
        self, tmp_path
    ):
        from services.turn_audit_store import TurnAuditStore

        repo = tmp_path / "repo"
        repo.mkdir()
        data_dir = tmp_path / "youros_data"
        data_dir.mkdir()

        f = repo / "service.py"
        f.write_text("old\n")

        store = TurnAuditStore(data_dir=data_dir)
        turn_id = store.begin_turn("tab-1", repo_root=repo)
        record = store.get_record(turn_id)
        assert record is not None
        assert record["repo_root"] == str(repo.resolve())

        store._snapshot_file(turn_id, str(f), "old\n")
        f.write_text("new\n")
        gen_table = repo / ".ostk" / "gen_table.jsonl"
        gen_table.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        gen_table.write_text(
            json.dumps({"path": str(f), "writer": "youros-api-8000", "timestamp": ts})
            + "\n"
        )

        # Call end_turn WITHOUT passing gen_table_path or repo_root.
        store.end_turn(turn_id)
        changes = store.get_file_changes(turn_id)
        assert len(changes) == 1
        assert changes[0]["path"] == str(f)

    def test_invalid_turn_id_raises_value_error_and_http_400(
        self, tmp_path, monkeypatch
    ):
        from routers import turn_audit as ta_router
        from services.turn_audit_store import TurnAuditStore

        monkeypatch.setenv("MYOS_TURN_AUDIT_DIR", str(tmp_path))
        store = TurnAuditStore(data_dir=tmp_path)

        for bad_id in ("", ".", "..", "../secret", "foo/bar", "a..b", ".hidden"):
            with pytest.raises(ValueError):
                store.get_record(bad_id)

        app = FastAPI()
        app.include_router(ta_router.router, prefix="/api")
        tc = TestClient(app)

        assert tc.get("/api/turn_audit/file_changes?turn_id=../evil").status_code == 400
        assert (
            tc.post("/api/turn_audit/undo", json={"turn_id": "../evil"}).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/turn_audit/redo",
                json={"turn_id": "a..b", "path": str(tmp_path / "x.py")},
            ).status_code
            == 400
        )

    def test_undo_and_redo_enforce_repo_root_and_post_undo_conflict(self, tmp_path):
        from services.turn_audit_store import ConflictError, TurnAuditStore

        repo = tmp_path / "repo"
        repo.mkdir()
        outside = tmp_path / "outside.py"
        outside.write_text("outside-after\n")

        store = TurnAuditStore(data_dir=tmp_path / "audit")
        turn_id = store.begin_turn("tab-1", repo_root=repo)

        # Inject a forged file_change pointing outside repo_root.
        rec = store.get_record(turn_id)
        assert rec is not None
        rec["end_time"] = time.time()
        rec["file_changes"] = [
            {
                "path": str(outside),
                "diff": "",
                "content_before": "outside-before\n",
                "content_after": "outside-after\n",
                "is_binary": False,
                "size_bytes": 14,
                "mime_type": "text/x-python",
            }
        ]
        store._save(turn_id, rec)

        with pytest.raises(ValueError):
            store.undo_file(turn_id, str(outside))
        assert outside.read_text() == "outside-after\n"

        # Valid inside-repo file: test post-undo external edit conflict on redo.
        inside = repo / "inside.py"
        inside.write_text("v1\n")
        turn2 = store.begin_turn("tab-2", repo_root=repo)
        store.record_direct_write(turn2, str(inside), "v1\n", "v2\n")
        inside.write_text("v2\n")
        store.end_turn(turn2)

        store.undo_file(turn2, str(inside))
        assert inside.read_text() == "v1\n"

        # External edit after undo must cause redo_file to raise ConflictError.
        inside.write_text("manual user edit\n")
        with pytest.raises(ConflictError):
            store.redo_file(turn2, str(inside))
        assert inside.read_text() == "manual user edit\n"

    def test_prunes_old_and_excess_completed_turns_but_keeps_active_turns(
        self, tmp_path
    ):
        from services.turn_audit_store import TurnAuditStore

        store = TurnAuditStore(data_dir=tmp_path)
        active_id = store.begin_turn("tab-active", repo_root=tmp_path)
        # Backdate active turn so we prove end_time=None protects it from 14d pruning.
        active_rec = store.get_record(active_id)
        assert active_rec is not None
        active_rec["start_time"] = time.time() - (30 * 86400)
        store._save(active_id, active_rec)

        # Create one 20-day-old completed turn.
        old_id = "old-completed-turn"
        store._save(
            old_id,
            {
                "turn_id": old_id,
                "tab_id": "tab-old",
                "start_time": time.time() - (20 * 86400),
                "end_time": time.time() - (20 * 86400),
                "file_changes": [],
            },
        )

        # Create 205 recent completed turns.
        now = time.time()
        for idx in range(205):
            tid = f"recent-turn-{idx:03d}"
            store._save(
                tid,
                {
                    "turn_id": tid,
                    "tab_id": "tab-r",
                    "start_time": now - 1000 + idx,
                    "end_time": now - 1000 + idx,
                    "file_changes": [],
                },
            )

        trigger_id = store.begin_turn("tab-trigger", repo_root=tmp_path)
        store.end_turn(trigger_id)

        assert store.get_record(active_id) is not None
        assert store.get_record(old_id) is None
        completed_files = [
            p
            for p in (tmp_path / "turn_audit").glob("*.json")
            if json.loads(p.read_text()).get("end_time") is not None
        ]
        assert len(completed_files) <= 200


# ---------------------------------------------------------------------------
# 4. Secret file 0o600 tightening, signing org_id guard, and settings_sync
# ---------------------------------------------------------------------------


class TestSecretsSigningAndSync:
    def test_writers_create_0600_secret_files_and_tighten_covers_all(self, tmp_path):
        from services import enterprise_store, push, session, signing
        from services.secret_files import tighten_secret_file_modes

        old_umask = os.umask(0o022)
        try:
            with patch.dict(os.environ, {"YOUROS_HOME": str(tmp_path)}):
                sec = session._get_secret()
                assert sec
                assert _mode(tmp_path / "session_secret") == 0o600

            ent_file = tmp_path / "enterprise.json"
            with patch.object(enterprise_store, "ENTERPRISE_PATH", ent_file):
                enterprise_store.create_org("Acme", "admin@acme.com")
            assert _mode(ent_file) == 0o600

            with patch.object(signing, "_MYOS_DIR", tmp_path):
                signing.generate("acme_1")
            priv_key = tmp_path / "orgs" / "acme_1" / "signing.key"
            assert _mode(priv_key) == 0o600
            assert _mode(tmp_path / "orgs") == 0o700
            assert _mode(tmp_path / "orgs" / "acme_1") == 0o700

            vapid_file = tmp_path / "vapid_keys.json"
            subs_file = tmp_path / "push_subscriptions.json"
            svc = push.PushService()
            with (
                patch.object(push, "MYOS_DIR", tmp_path),
                patch.object(push, "VAPID_KEYS_FILE", vapid_file),
                patch.object(push, "SUBSCRIPTIONS_FILE", subs_file),
            ):
                svc.get_vapid_keys()
                svc.add_subscription({"endpoint": "https://push.example/1"})
            assert _mode(vapid_file) == 0o600
            assert _mode(subs_file) == 0o600

            # Loosen modes and verify tighten_secret_file_modes restores 0600/0700.
            for p in (
                tmp_path / "session_secret",
                ent_file,
                priv_key,
                vapid_file,
                subs_file,
            ):
                p.chmod(0o644)
            (tmp_path / "orgs").chmod(0o755)
            (tmp_path / "orgs" / "acme_1").chmod(0o755)

            changed = tighten_secret_file_modes(tmp_path)
            assert _mode(tmp_path / "session_secret") == 0o600
            assert _mode(ent_file) == 0o600
            assert _mode(priv_key) == 0o600
            assert _mode(vapid_file) == 0o600
            assert _mode(subs_file) == 0o600
            assert _mode(tmp_path / "orgs") == 0o700
            assert _mode(tmp_path / "orgs" / "acme_1") == 0o700
            assert "orgs/acme_1/signing.key" in changed
        finally:
            os.umask(old_umask)

    def test_signing_rejects_invalid_org_id(self, tmp_path):
        from services import signing

        with patch.object(signing, "_MYOS_DIR", tmp_path):
            for bad in ("", "../outside", "org/sub", "org.bad", "org space"):
                with pytest.raises(ValueError):
                    signing.get_status(bad)

    def test_settings_sync_rejects_unsafe_repo_urls(self, tmp_path):
        from services import settings_sync

        with (
            patch.object(settings_sync, "MYOS_DIR", tmp_path),
            patch.object(settings_sync, "SYNC_CONFIG_PATH", tmp_path / "sync.json"),
            patch.object(settings_sync, "SYNC_REPO_PATH", tmp_path / "repo"),
        ):
            for bad_url in (
                "-u",
                "--upload-pack=/bin/sh",
                "ext::sh -c touch% /tmp/pwn",
                "EXT::evil",
            ):
                with pytest.raises(ValueError):
                    settings_sync.configure(bad_url)

    def test_settings_sync_push_strips_secrets_and_pull_preserves_local_secrets(
        self, tmp_path
    ):
        from services import settings_sync

        myos_dir = tmp_path / "myos"
        myos_dir.mkdir()
        sync_repo = myos_dir / "sync_repo"
        (sync_repo / ".git").mkdir(parents=True)
        config_path = myos_dir / "sync_config.json"
        config_path.write_text(json.dumps({"repo_url": "https://github.com/u/s.git"}))

        local_settings = myos_dir / "settings.json"
        local_settings.write_text(
            json.dumps(
                {
                    "os_name": "DeviceA",
                    "dark_mode": True,
                    "anthropic_api_key": "sk-ant-secret",
                    "gemini_api_key": "AIza-secret",
                    "openai_api_key": "sk-openai-secret",
                    "slack_client_secret": "slack-sec",
                }
            )
        )

        ok = MagicMock(returncode=0, stdout="origin", stderr="")
        dirty = MagicMock(returncode=1, stdout="", stderr="")

        def fake_quiet(cmd, cwd):
            if "diff" in cmd and "--cached" in cmd:
                return dirty
            return ok

        with (
            patch.object(settings_sync, "MYOS_DIR", myos_dir),
            patch.object(settings_sync, "SYNC_CONFIG_PATH", config_path),
            patch.object(settings_sync, "SYNC_REPO_PATH", sync_repo),
            patch.object(settings_sync, "_run", return_value=ok),
            patch.object(settings_sync, "_run_quiet", side_effect=fake_quiet),
        ):
            settings_sync.push()

        pushed_settings = json.loads((sync_repo / "settings.json").read_text())
        assert pushed_settings["os_name"] == "DeviceA"
        assert "anthropic_api_key" not in pushed_settings
        assert "gemini_api_key" not in pushed_settings
        assert "openai_api_key" not in pushed_settings
        assert "slack_client_secret" not in pushed_settings

        # Simulate remote device updating os_name while local file has loose mode + secrets.
        (sync_repo / ".git" / "FETCH_HEAD").write_text("abc origin/main")
        (sync_repo / "settings.json").write_text(
            json.dumps({"os_name": "DeviceB", "dark_mode": False})
        )
        local_settings.chmod(0o644)

        with (
            patch.object(settings_sync, "MYOS_DIR", myos_dir),
            patch.object(settings_sync, "SYNC_CONFIG_PATH", config_path),
            patch.object(settings_sync, "SYNC_REPO_PATH", sync_repo),
            patch.object(settings_sync, "_run_quiet", return_value=ok),
        ):
            settings_sync.pull()

        merged = json.loads(local_settings.read_text())
        assert merged["os_name"] == "DeviceB"
        assert merged["dark_mode"] is False
        assert merged["anthropic_api_key"] == "sk-ant-secret"
        assert merged["gemini_api_key"] == "AIza-secret"
        assert merged["openai_api_key"] == "sk-openai-secret"
        assert _mode(local_settings) == 0o600


# ---------------------------------------------------------------------------
# 5. Remaining runtime fixes
# ---------------------------------------------------------------------------


class TestRuntimeFixes:
    def test_agent_reaper_youros_api_bridge_and_stall_snapshot_eviction(self):
        from lib.agent_reaper import (
            _stall_snapshots,
            detect_stalled_agents,
            find_stale_session_bridge_rows,
        )

        now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        old_ts = (now - timedelta(seconds=600)).isoformat()

        bridge_reg = {
            "youros-api-8000": {
                "status": "running",
                "source": "claude-code",
                "pid": None,
                "spawned_at": old_ts,
            }
        }
        victims = find_stale_session_bridge_rows(
            bridge_reg, now, get_transcript_bytes=lambda _n: 0
        )
        assert len(victims) == 1
        assert victims[0][0] == "youros-api-8000"

        _stall_snapshots.clear()
        _stall_snapshots["finished-agent"] = (0, now.isoformat(), None)
        _stall_snapshots["deleted-agent"] = (0, now.isoformat(), None)
        _stall_snapshots["active-agent"] = (0, now.isoformat(), None)

        reg = {
            "finished-agent": {
                "status": "completed",
                "source": "claude-code",
                "pid": os.getpid(),
            },
            "active-agent": {
                "status": "running",
                "source": "claude-code",
                "pid": os.getpid(),
            },
        }
        detect_stalled_agents(reg, now, get_transcript_bytes=lambda _n: 0)
        assert "finished-agent" not in _stall_snapshots
        assert "deleted-agent" not in _stall_snapshots
        assert "active-agent" in _stall_snapshots

    @pytest.mark.asyncio
    async def test_detect_ostk_trust_keys_cache_by_effective_cwd_and_passes_cwd(
        self, tmp_path
    ):
        from services import provider_detection as pd

        pd._reset_provider_cache()
        repo_a = tmp_path / "repo_a"
        repo_b = tmp_path / "repo_b"
        repo_a.mkdir()
        repo_b.mkdir()

        seen_cwds: list[str] = []

        def fake_run(cmd, **kwargs):
            seen_cwds.append(kwargs.get("cwd", ""))
            proc = MagicMock()
            proc.returncode = 0
            if kwargs.get("cwd") == str(repo_a.resolve()):
                proc.stdout = "HUMANFILE: verified\n"
            else:
                proc.stdout = "HUMANFILE: signature invalid - refusing secret injection\n"
            proc.stderr = ""
            return proc

        with (
            patch(
                "services.provider_detection.resolve_cli_binary",
                return_value="/opt/homebrew/bin/ostk",
            ) as mock_resolve,
            patch("services.provider_detection.subprocess.run", side_effect=fake_run),
            patch("services.ostk.get_effective_root", side_effect=[repo_a, repo_b, repo_a]),
        ):
            res_a = await pd.detect_ostk_trust()
            res_b = await pd.detect_ostk_trust()
            # Cached hit for repo_a should not invoke subprocess.run a third time.
            res_a_cached = await pd.detect_ostk_trust()

        assert res_a["humanfile_valid"] is True
        assert res_b["humanfile_valid"] is False
        assert res_a_cached["humanfile_valid"] is True
        assert seen_cwds == [str(repo_a.resolve()), str(repo_b.resolve())]
        assert mock_resolve.call_count == 2

    @pytest.mark.asyncio
    async def test_mcp_server_name_and_agent_spawn_endpoint(
        self, tmp_path, monkeypatch
    ):
        from mcp_server.server import SERVER_INFO
        from mcp_server.tools import handle_agent_spawn

        assert SERVER_INFO["name"] == "youros"

        home = tmp_path / "youros_home"
        home.mkdir()
        monkeypatch.setenv("YOUROS_HOME", str(home))
        monkeypatch.setenv("PORT", "18080")

        posted_urls: list[str] = []

        class _FakeResp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"spawned": True}

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, json=None):
                posted_urls.append(url)
                return _FakeResp()

        with patch("httpx.AsyncClient", _FakeClient):
            await handle_agent_spawn({"name": "a1", "prompt": "hi"})
            (home / "localhost.crt").write_text("cert")
            await handle_agent_spawn({"name": "a2", "prompt": "hi"})

        assert posted_urls == [
            "http://127.0.0.1:18080/api/agents/spawn",
            "https://127.0.0.1:18080/api/agents/spawn",
        ]

    def test_seed_loader_lazy_youros_home_and_legacy_fallback(
        self, tmp_path, monkeypatch
    ):
        from services import seed_loader

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        legacy_seeds = fake_home / ".myos" / "seeds"
        legacy_seeds.mkdir(parents=True)

        # When YOUROS_HOME is set, never fall back to ~/.myos/seeds.
        isolated = tmp_path / "isolated_youros"
        monkeypatch.setenv("YOUROS_HOME", str(isolated))
        with patch.object(seed_loader.Path, "home", return_value=fake_home):
            assert seed_loader.get_seeds_dir() == isolated / "seeds"

        # When YOUROS_HOME is unset and ~/.youros/seeds does not exist, fall back to ~/.myos/seeds.
        monkeypatch.delenv("YOUROS_HOME", raising=False)
        monkeypatch.delenv("MYOS_DIR", raising=False)
        with patch("services.youros_paths.Path.home", return_value=fake_home), patch.object(
            seed_loader.Path, "home", return_value=fake_home
        ):
            assert seed_loader.get_seeds_dir() == legacy_seeds

            # Once ~/.youros/seeds exists, it wins over ~/.myos/seeds.
            primary_seeds = fake_home / ".youros" / "seeds"
            primary_seeds.mkdir(parents=True)
            assert seed_loader.get_seeds_dir() == primary_seeds

    def test_youros_paths_prefers_youros_env_over_myos_env(
        self, tmp_path, monkeypatch
    ):
        from services.youros_paths import drafts_dir, specs_dir

        monkeypatch.setenv("MYOS_USER_SPECS_DIR", str(tmp_path / "legacy_specs"))
        monkeypatch.setenv("YOUROS_USER_SPECS_DIR", str(tmp_path / "youros_specs"))
        monkeypatch.setenv("MYOS_USER_DRAFTS_DIR", str(tmp_path / "legacy_drafts"))
        monkeypatch.setenv("YOUROS_USER_DRAFTS_DIR", str(tmp_path / "youros_drafts"))

        assert specs_dir() == tmp_path / "youros_specs"
        assert drafts_dir() == tmp_path / "youros_drafts"

    def test_task_audit_has_neutral_operator_copy_and_deps_declared(self):
        from services import task_audit

        api_root = Path(__file__).resolve().parent.parent
        task_audit_src = (api_root / "services" / "task_audit.py").read_text()
        assert "requires the user to approve it one by one" in task_audit_src
        assert (
            "requires you to approve it one by one"
            in task_audit.AUDIT_REVIEW_ONLY_INVARIANT
        )

        req_txt = (api_root / "requirements.txt").read_text()
        pyproject_txt = (api_root / "pyproject.toml").read_text()
        assert "google-generativeai" in req_txt
        for pkg in ("PyYAML>=6.0", "cryptography>=42.0.0", "certifi>=2024.0.0"):
            assert pkg in req_txt
            assert pkg in pyproject_txt
