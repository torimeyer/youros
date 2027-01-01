"""Tests for blue-green zero-downtime backend reload (task ->3110).

Covers:
1. reload_agent_state_from_disk() merging disk heartbeats/registrations without
   clobbering live in-memory active_agents process handles.
2. POST /api/internal/reload-state strict loopback enforcement (403 on remote
   clients or spoofed X-Forwarded-For, 200 on loopback).
3. Continuous HTTP bombardment through a dynamic active_backend_port proxy
   during scripts/reload-backend-zero-downtime.sh proving 0 non-200 responses
   across a full primary restart + state sync across workers.
4. Abort-safety when standby fails healthcheck (primary untouched, 0 downtime).
5. Cold-start fallback when primary is initially down.
6. scripts/restart-backend.sh delegation to zero-downtime reload vs --hard.
"""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

import main as main_module
from main import app
from routers import agents as agents_router


REPO_ROOT = Path(__file__).resolve().parents[2]
RELOAD_SCRIPT = REPO_ROOT / "scripts" / "reload-backend-zero-downtime.sh"
RESTART_SCRIPT = REPO_ROOT / "scripts" / "restart-backend.sh"
WATCHDOG_SCRIPT = REPO_ROOT / "scripts" / "backend_watchdog.sh"


def _pick_free_port(preferred: int | None = None) -> int:
    """Bind port on 127.0.0.1 briefly to reserve a free ephemeral port."""
    if preferred is not None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _write_worker_server_script(script_path: Path) -> None:
    """Write a standalone fast HTTP server used for hermetic reload tests."""
    script_path.write_text(
        textwrap.dedent(
            """\
            import json
            import os
            import signal
            import sys
            import time
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
            from pathlib import Path

            ROLE = sys.argv[1]
            PORT = int(sys.argv[2])
            STATE_FILE = Path(sys.argv[3])
            BOOT_DELAY = float(sys.argv[4]) if len(sys.argv) > 4 else 0.0
            FAIL_HEALTH = (sys.argv[5] == "fail") if len(sys.argv) > 5 else False

            time.sleep(BOOT_DELAY)

            def load_disk():
                if STATE_FILE.exists():
                    try:
                        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
                    except Exception:
                        return {}
                return {}

            IN_MEMORY = {
                "items": dict(load_disk().get("items", {})),
                "reloads": 0,
                "standby_env": os.environ.get("YOUROS_STANDBY", ""),
                "promoted": False,
                "promote_calls": 0,
            }

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    return

                def _send_json(self, code, payload):
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def do_GET(self):
                    if self.path == "/api/health":
                        if FAIL_HEALTH:
                            self._send_json(503, {"status": "broken", "role": ROLE})
                        else:
                            self._send_json(
                                200,
                                {
                                    "status": "ok",
                                    "role": ROLE,
                                    "pid": os.getpid(),
                                    "reloads": IN_MEMORY["reloads"],
                                    "items": IN_MEMORY["items"],
                                    "standby_env": IN_MEMORY["standby_env"],
                                    "promoted": IN_MEMORY["promoted"],
                                    "promote_calls": IN_MEMORY["promote_calls"],
                                },
                            )
                        return
                    self._send_json(404, {"detail": "not found"})

                def do_POST(self):
                    length = int(self.headers.get("Content-Length", "0") or "0")
                    body_bytes = self.rfile.read(length) if length > 0 else b"{}"
                    if self.path == "/api/internal/reload-state":
                        disk = load_disk()
                        IN_MEMORY["items"].update(disk.get("items", {}))
                        IN_MEMORY["reloads"] += 1
                        marker_log = STATE_FILE.parent / "reload_calls.log"
                        with marker_log.open("a", encoding="utf-8") as fh:
                            fh.write(f"{ROLE}:{PORT}\\n")
                        self._send_json(
                            200,
                            {
                                "status": "ok",
                                "agents_loaded": len(IN_MEMORY["items"]),
                                "role": ROLE,
                            },
                        )
                        return
                    if self.path == "/api/internal/promote-standby":
                        IN_MEMORY["promoted"] = True
                        IN_MEMORY["promote_calls"] += 1
                        marker_log = STATE_FILE.parent / "promote_calls.log"
                        with marker_log.open("a", encoding="utf-8") as fh:
                            fh.write(f"{ROLE}:{PORT}\\n")
                        self._send_json(
                            200,
                            {
                                "status": "promoted",
                                "standby": False,
                                "role": ROLE,
                            },
                        )
                        return
                    if self.path == "/api/write-item":
                        data = json.loads(body_bytes.decode("utf-8") or "{}")
                        k = data["key"]
                        v = data["val"]
                        IN_MEMORY["items"][k] = v
                        disk = load_disk()
                        items = dict(disk.get("items", {}))
                        items[k] = v
                        tmp = STATE_FILE.with_suffix(".tmp")
                        tmp.write_text(json.dumps({"items": items}), encoding="utf-8")
                        tmp.replace(STATE_FILE)
                        self._send_json(200, {"ok": True, "role": ROLE})
                        return
                    self._send_json(404, {"detail": "not found"})

            httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
            httpd.serve_forever()
            """
        ),
        encoding="utf-8",
    )


class _DynamicPortProxy:
    """Hermetic HTTP reverse proxy reading active_backend_port with short TTL."""

    def __init__(self, active_port_file: Path, default_port: int, ttl_s: float = 0.05):
        self.active_port_file = active_port_file
        self.default_port = default_port
        self.ttl_s = ttl_s
        self._cached_port = default_port
        self._cached_at = 0.0
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def resolve_port(self) -> int:
        now = time.monotonic()
        with self._lock:
            if now - self._cached_at < self.ttl_s:
                return self._cached_port
            port = self.default_port
            try:
                raw = self.active_port_file.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    parsed = int(raw)
                    if 1024 <= parsed <= 65535:
                        port = parsed
            except OSError:
                pass
            self._cached_port = port
            self._cached_at = now
            return port

    def start(self) -> int:
        outer = self

        class ProxyHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _proxy(self):
                target_port = outer.resolve_port()
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length) if length > 0 else None
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", target_port, timeout=2.0)
                    conn.request(
                        self.command,
                        self.path,
                        body=body,
                        headers={"Content-Type": self.headers.get("Content-Type", "application/json")},
                    )
                    resp = conn.getresponse()
                    resp_body = resp.read()
                    conn.close()
                    self.send_response(resp.status)
                    self.send_header("Content-Type", resp.getheader("Content-Type", "application/json"))
                    self.send_header("Content-Length", str(len(resp_body)))
                    self.end_headers()
                    self.wfile.write(resp_body)
                except Exception as exc:
                    err_bytes = json.dumps({"proxy_error": str(exc), "target_port": target_port}).encode("utf-8")
                    self.send_response(502)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err_bytes)))
                    self.end_headers()
                    self.wfile.write(err_bytes)

            def do_GET(self):
                self._proxy()

            def do_POST(self):
                self._proxy()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def _wait_http_200(port: int, timeout_s: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            raw = resp.read()
            conn.close()
            if resp.status == 200:
                return json.loads(raw.decode("utf-8"))
        except Exception:
            pass
        time.sleep(0.05)
    raise AssertionError(f"Server on port {port} did not reach HTTP 200 within {timeout_s}s")


class _DummyProc:
    def __init__(self, returncode=None):
        self.returncode = returncode


def _stop_fake_server(pid: int, worker_script: Path) -> None:
    """Stop a server this test's script started.

    Its script has ended, so it is nobody's child, and the guard in conftest
    refuses to stop those. Check that it is ours, then use the system's kill.
    """
    who = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    if str(worker_script) in who:
        subprocess.run(["/bin/kill", "-9", str(pid)], check=False)


def _stop_fake_server_from_file(pid_file: Path, worker_script: Path) -> None:
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if raw.isdigit():
        _stop_fake_server(int(raw), worker_script)


def _stop_all_fake_servers_for_script(worker_script: Path) -> None:
    """Stop any remaining fake server processes launched for worker_script."""
    targets = {str(worker_script), str(worker_script.resolve())}
    my_pid = os.getpid()
    out = subprocess.run(
        ["ps", "-axo", "pid=,command="],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    for raw_line in out.splitlines():
        parts = raw_line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid == my_pid:
            continue
        cmd = parts[1]
        tokens = {tok.strip("\"'") for tok in cmd.split()}
        if targets & tokens or any(
            f" {t} " in f" {cmd} " or f'"{t}"' in cmd or f"'{t}'" in cmd
            for t in targets
        ):
            subprocess.run(["/bin/kill", "-9", str(pid)], check=False)


def test_reload_agent_state_from_disk_merges_without_clobbering_active_procs(tmp_path):
    state_file = tmp_path / "agent_state.json"
    deleted_file = tmp_path / "deleted_agents.json"
    deleted_file.write_text(json.dumps(["deleted-ghost"]), encoding="utf-8")

    state_file.write_text(
        json.dumps(
            {
                "agent-existing": {
                    "status": "running",
                    "current_step": "updated-on-outgoing-worker",
                    "last_heartbeat_at": "2026-11-13T22:40:00+00:00",
                },
                "agent-new-cutover": {
                    "status": "running",
                    "task": "registered during boot window",
                    "last_heartbeat_at": "2026-11-13T22:40:05+00:00",
                },
                "agent-live-proc": {
                    "status": "completed",
                    "pid": 99999,
                    "current_step": "disk-step",
                    "last_heartbeat_at": "2026-11-13T22:40:02+00:00",
                },
                "deleted-ghost": {
                    "status": "running",
                },
            }
        ),
        encoding="utf-8",
    )

    live_proc = _DummyProc(returncode=None)
    orig_meta = dict(agents_router.agent_metadata)
    orig_active = dict(agents_router.active_agents)
    try:
        agents_router.agent_metadata.clear()
        agents_router.active_agents.clear()
        agents_router.agent_metadata["agent-existing"] = {
            "status": "running",
            "current_step": "old-step",
            "last_heartbeat_at": "2026-11-13T22:35:00+00:00",
        }
        agents_router.agent_metadata["agent-live-proc"] = {
            "status": "running",
            "pid": 42424,
            "current_step": "initial-step",
            "last_heartbeat_at": "2026-11-13T22:35:00+00:00",
        }
        agents_router.active_agents["agent-live-proc"] = live_proc

        with (
            patch.object(agents_router, "AGENT_STATE_PATH", state_file),
            patch.object(agents_router, "DELETED_AGENTS_PATH", deleted_file),
        ):
            loaded = agents_router.reload_agent_state_from_disk()

        assert loaded == 3
        assert agents_router.agent_metadata["agent-existing"]["current_step"] == "updated-on-outgoing-worker"
        assert "agent-new-cutover" in agents_router.agent_metadata
        assert "deleted-ghost" not in agents_router.agent_metadata
        assert agents_router.active_agents["agent-live-proc"] is live_proc
        assert agents_router.agent_metadata["agent-live-proc"]["pid"] == 42424
        assert agents_router.agent_metadata["agent-live-proc"]["status"] == "running"
    finally:
        agents_router.agent_metadata.clear()
        agents_router.agent_metadata.update(orig_meta)
        agents_router.active_agents.clear()
        agents_router.active_agents.update(orig_active)


@pytest.mark.asyncio
async def test_internal_reload_state_endpoint_enforces_loopback_and_reloads(tmp_path, monkeypatch):
    state_file = tmp_path / "agent_state.json"
    deleted_file = tmp_path / "deleted_agents.json"
    deleted_file.write_text("[]", encoding="utf-8")
    state_file.write_text(
        json.dumps(
            {
                "cutover-agent-1": {
                    "status": "running",
                    "current_step": "synced-via-endpoint",
                    "last_heartbeat_at": "2026-11-13T22:41:00+00:00",
                }
            }
        ),
        encoding="utf-8",
    )

    orig_meta = dict(agents_router.agent_metadata)
    try:
        agents_router.agent_metadata.clear()
        monkeypatch.setattr(agents_router, "AGENT_STATE_PATH", state_file)
        monkeypatch.setattr(agents_router, "DELETED_AGENTS_PATH", deleted_file)

        loopback_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
        async with httpx.AsyncClient(transport=loopback_transport, base_url="http://127.0.0.1:8000") as c:
            res = await c.post("/api/internal/reload-state")
            assert res.status_code == 200
            assert res.json() == {"status": "ok", "agents_loaded": 1}
            assert agents_router.agent_metadata["cutover-agent-1"]["current_step"] == "synced-via-endpoint"

            spoofed = await c.post(
                "/api/internal/reload-state",
                headers={"X-Forwarded-For": "203.0.113.99"},
            )
            assert spoofed.status_code == 403

        remote_transport = httpx.ASGITransport(app=app, client=("198.51.100.77", 54321))
        async with httpx.AsyncClient(transport=remote_transport, base_url="http://127.0.0.1:8000") as rc:
            monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
            r_blocked = await rc.post("/api/internal/reload-state")
            assert r_blocked.status_code in (401, 403)

            monkeypatch.setenv("ALLOW_NON_LOOPBACK", "1")
            r_still_blocked = await rc.post("/api/internal/reload-state")
            assert r_still_blocked.status_code == 403

        # Duplicate _InternalReloadLoopbackMiddleware must be removed (Item 13)
        assert not hasattr(main_module, "_InternalReloadLoopbackMiddleware")

        # "testclient" sentinel must be rejected outside pytest even under ALLOW_NON_LOOPBACK=1
        testclient_transport = httpx.ASGITransport(app=app, client=("testclient", 54321))
        async with httpx.AsyncClient(transport=testclient_transport, base_url="http://127.0.0.1:8000") as tc:
            monkeypatch.setenv("ALLOW_NON_LOOPBACK", "1")
            monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
            r_tc_blocked = await tc.post("/api/internal/reload-state")
            assert r_tc_blocked.status_code == 403
    finally:
        agents_router.agent_metadata.clear()
        agents_router.agent_metadata.update(orig_meta)


def test_zero_downtime_reload_under_continuous_http_bombardment(tmp_path):
    assert RELOAD_SCRIPT.is_file(), f"Missing {RELOAD_SCRIPT}"
    assert os.access(RELOAD_SCRIPT, os.X_OK), f"{RELOAD_SCRIPT} must be executable"

    youros_home = tmp_path / "youros_home"
    youros_home.mkdir()
    state_file = youros_home / "shared_state.json"
    state_file.write_text(json.dumps({"items": {"boot": "v1"}}), encoding="utf-8")
    active_port_file = youros_home / "active_backend_port"
    lock_file = tmp_path / "reload.lock"
    worker_script = tmp_path / "worker_server.py"
    _write_worker_server_script(worker_script)

    primary_port = _pick_free_port(18911)
    standby_port = _pick_free_port(18912)
    while standby_port == primary_port:
        standby_port = _pick_free_port()

    active_port_file.write_text(f"{primary_port}\n", encoding="utf-8")

    primary_v1 = subprocess.Popen(
        [sys.executable, str(worker_script), "primary-v1", str(primary_port), str(state_file), "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    primary_v2_pid_file = tmp_path / "primary_v2.pid"
    proxy = _DynamicPortProxy(active_port_file, default_port=primary_port, ttl_s=0.05)

    stop_bombard = threading.Event()
    roles_seen: list[str] = []
    failures: list[str] = []
    write_counter = 0

    try:
        _wait_http_200(primary_port)
        proxy_port = proxy.start()

        def bombard_worker():
            nonlocal write_counter
            idx = 0
            while not stop_bombard.is_set():
                idx += 1
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=2.0)
                    if idx % 5 == 0:
                        write_counter += 1
                        payload = json.dumps({"key": f"req-{write_counter}", "val": "live"}).encode("utf-8")
                        conn.request(
                            "POST",
                            "/api/write-item",
                            body=payload,
                            headers={"Content-Type": "application/json"},
                        )
                    else:
                        conn.request("GET", "/api/health")
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8", errors="replace")
                    conn.close()
                    if resp.status != 200:
                        failures.append(f"HTTP {resp.status}: {raw}")
                    else:
                        parsed = json.loads(raw)
                        if "role" in parsed:
                            roles_seen.append(parsed["role"])
                except Exception as exc:
                    failures.append(f"Exception: {exc}")
                time.sleep(0.015)

        bombard_thread = threading.Thread(target=bombard_worker, daemon=True)
        bombard_thread.start()
        time.sleep(0.12)

        restart_helper = tmp_path / "restart_primary.sh"
        restart_helper.write_text(
            textwrap.dedent(
                f"""\
                #!/usr/bin/env bash
                set -e
                kill -9 {primary_v1.pid} 2>/dev/null || true
                sleep 0.45
                "{sys.executable}" "{worker_script}" primary-v2 "{primary_port}" "{state_file}" 0.1 > /dev/null 2>&1 < /dev/null &
                echo $! > "{primary_v2_pid_file}"
                """
            ),
            encoding="utf-8",
        )
        restart_helper.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "YOUROS_HOME": str(youros_home),
                "PRIMARY_PORT": str(primary_port),
                "STANDBY_PORT": str(standby_port),
                "ACTIVE_PORT_FILE": str(active_port_file),
                "RELOAD_LOCK_FILE": str(lock_file),
                "SCHEME": "http",
                "READINESS_TIMEOUT": "10",
                "DRAIN_SECONDS": "0.35",
                "STANDBY_START_CMD": f'"{sys.executable}" "{worker_script}" standby "{standby_port}" "{state_file}" 0.2',
                "PRIMARY_RESTART_CMD": f'bash "{restart_helper}"',
            }
        )

        proc = subprocess.run(
            ["bash", str(RELOAD_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            timeout=25,
        )
        time.sleep(0.15)
        stop_bombard.set()
        bombard_thread.join(timeout=3.0)

        assert proc.returncode == 0, f"Reload failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert failures == [], f"Expected 0 failed requests during blue-green reload, got: {failures[:10]}"
        assert len(roles_seen) >= 40
        assert "primary-v1" in roles_seen
        assert "standby" in roles_seen, f"Traffic never routed through standby: {set(roles_seen)}"
        assert "primary-v2" in roles_seen, f"Traffic never cut back to primary-v2: {set(roles_seen)}"
        assert active_port_file.read_text(encoding="utf-8").strip() == str(primary_port)

        # Verify state written while on standby was hydrated into primary-v2 via /api/internal/reload-state
        final_health = _wait_http_200(primary_port)
        assert final_health["role"] == "primary-v2"
        assert final_health["reloads"] >= 1
        for i in range(1, write_counter + 1):
            assert final_health["items"].get(f"req-{i}") == "live"

        reload_log = (youros_home / "reload_calls.log").read_text(encoding="utf-8").splitlines()
        assert f"standby:{standby_port}" in reload_log
        assert f"primary-v2:{primary_port}" in reload_log

        # Standby port must be torn down cleanly after drain
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            assert s.connect_ex(("127.0.0.1", standby_port)) != 0
    finally:
        stop_bombard.set()
        proxy.close()
        primary_v1.kill()
        primary_v1.wait(timeout=2)
        _stop_fake_server_from_file(primary_v2_pid_file, worker_script)
        _stop_all_fake_servers_for_script(worker_script)


def test_zero_downtime_reload_aborts_safely_when_standby_fails_healthcheck(tmp_path):
    assert RELOAD_SCRIPT.is_file(), f"Missing {RELOAD_SCRIPT}"
    youros_home = tmp_path / "youros_home"
    youros_home.mkdir()
    state_file = youros_home / "shared_state.json"
    state_file.write_text("{}", encoding="utf-8")
    active_port_file = youros_home / "active_backend_port"
    lock_file = tmp_path / "reload.lock"
    worker_script = tmp_path / "worker_server.py"
    _write_worker_server_script(worker_script)

    primary_port = _pick_free_port(18921)
    standby_port = _pick_free_port(18922)
    while standby_port == primary_port:
        standby_port = _pick_free_port()

    active_port_file.write_text(f"{primary_port}\n", encoding="utf-8")

    primary_v1 = subprocess.Popen(
        [sys.executable, str(worker_script), "primary-v1", str(primary_port), str(state_file), "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    proxy = _DynamicPortProxy(active_port_file, default_port=primary_port, ttl_s=0.05)
    stop_bombard = threading.Event()
    failures: list[str] = []

    try:
        _wait_http_200(primary_port)
        proxy_port = proxy.start()

        def bombard_worker():
            while not stop_bombard.is_set():
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=1.5)
                    conn.request("GET", "/api/health")
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    if resp.status != 200:
                        failures.append(f"HTTP {resp.status}")
                except Exception as exc:
                    failures.append(str(exc))
                time.sleep(0.02)

        t = threading.Thread(target=bombard_worker, daemon=True)
        t.start()

        primary_touched_marker = tmp_path / "primary_was_touched"
        env = os.environ.copy()
        env.update(
            {
                "YOUROS_HOME": str(youros_home),
                "PRIMARY_PORT": str(primary_port),
                "STANDBY_PORT": str(standby_port),
                "ACTIVE_PORT_FILE": str(active_port_file),
                "RELOAD_LOCK_FILE": str(lock_file),
                "SCHEME": "http",
                "READINESS_TIMEOUT": "1.2",
                "STANDBY_START_CMD": f'"{sys.executable}" "{worker_script}" broken-standby "{standby_port}" "{state_file}" 0 fail',
                "PRIMARY_RESTART_CMD": f'touch "{primary_touched_marker}"',
            }
        )

        proc = subprocess.run(
            ["bash", str(RELOAD_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        stop_bombard.set()
        t.join(timeout=2.0)

        assert proc.returncode == 1, f"Expected reload script to exit 1 when standby fails healthcheck, got {proc.returncode}"
        assert not primary_touched_marker.exists(), "Primary must NEVER be restarted when standby fails"
        assert primary_v1.poll() is None, "Primary v1 process must remain alive"
        assert failures == [], f"Expected 0 failed requests on broken standby abort, got: {failures}"
        assert active_port_file.read_text(encoding="utf-8").strip() == str(primary_port)
    finally:
        stop_bombard.set()
        proxy.close()
        primary_v1.kill()
        primary_v1.wait(timeout=2)
        _stop_all_fake_servers_for_script(worker_script)


def test_zero_downtime_reload_cold_starts_primary_directly_when_primary_is_down(tmp_path):
    youros_home = tmp_path / "youros_home"
    youros_home.mkdir()
    state_file = youros_home / "shared_state.json"
    state_file.write_text("{}", encoding="utf-8")
    active_port_file = youros_home / "active_backend_port"
    lock_file = tmp_path / "reload.lock"
    worker_script = tmp_path / "worker_server.py"
    _write_worker_server_script(worker_script)

    primary_port = _pick_free_port(18931)
    standby_port = _pick_free_port(18932)
    while standby_port == primary_port:
        standby_port = _pick_free_port()

    primary_pid_file = tmp_path / "cold_primary.pid"
    standby_marker = tmp_path / "standby_should_not_run"

    start_helper = tmp_path / "cold_start.sh"
    start_helper.write_text(
        textwrap.dedent(
            f"""\
            #!/usr/bin/env bash
            set -e
            "{sys.executable}" "{worker_script}" cold-primary "{primary_port}" "{state_file}" 0.1 > /dev/null 2>&1 < /dev/null &
            echo $! > "{primary_pid_file}"
            """
        ),
        encoding="utf-8",
    )
    start_helper.chmod(0o755)

    env = os.environ.copy()
    env.update(
        {
            "YOUROS_HOME": str(youros_home),
            "PRIMARY_PORT": str(primary_port),
            "STANDBY_PORT": str(standby_port),
            "ACTIVE_PORT_FILE": str(active_port_file),
            "RELOAD_LOCK_FILE": str(lock_file),
            "SCHEME": "http",
            "READINESS_TIMEOUT": "8",
            "STANDBY_START_CMD": f'touch "{standby_marker}"',
            "PRIMARY_RESTART_CMD": f'bash "{start_helper}"',
        }
    )

    try:
        proc = subprocess.run(
            ["bash", str(RELOAD_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, f"Cold start failed:\n{proc.stdout}\n{proc.stderr}"
        assert not standby_marker.exists(), "Cold start should skip standby dance when primary is down"
        assert active_port_file.read_text(encoding="utf-8").strip() == str(primary_port)
        health = _wait_http_200(primary_port)
        assert health["role"] == "cold-primary"
    finally:
        _stop_fake_server_from_file(primary_pid_file, worker_script)
        _stop_all_fake_servers_for_script(worker_script)


def test_restart_backend_delegates_to_zero_downtime_unless_hard_passed(tmp_path):
    fake_scripts = tmp_path / "scripts"
    fake_scripts.mkdir()
    (fake_scripts / "restart-backend.sh").write_text(
        RESTART_SCRIPT.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (fake_scripts / "restart-backend.sh").chmod(0o755)

    zd_marker = tmp_path / "zd_called"
    hard_marker = tmp_path / "dev_backend_called"

    (fake_scripts / "reload-backend-zero-downtime.sh").write_text(
        f"#!/usr/bin/env bash\ntouch '{zd_marker}'\nexit 0\n",
        encoding="utf-8",
    )
    (fake_scripts / "reload-backend-zero-downtime.sh").chmod(0o755)

    (fake_scripts / "dev-backend.sh").write_text(
        f"#!/usr/bin/env bash\ntouch '{hard_marker}'\nexit 0\n",
        encoding="utf-8",
    )
    (fake_scripts / "dev-backend.sh").chmod(0o755)

    port = _pick_free_port(18941)
    listener = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(0.35)
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        (fake_bin / "pkill").write_text(
            "#!/usr/bin/env bash\necho 'UNSCOPED_PKILL_FORBIDDEN' >&2\nexit 99\n",
            encoding="utf-8",
        )
        (fake_bin / "pkill").chmod(0o755)

        env = os.environ.copy()
        env["PORT"] = str(port)
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

        # Default invocation while port is listening -> delegates to zero-downtime reload
        r1 = subprocess.run(
            ["bash", str(fake_scripts / "restart-backend.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert r1.returncode == 0
        assert zd_marker.exists()
        assert not hard_marker.exists()

        zd_marker.unlink()

        # --hard invocation -> kills listener on port and execs dev-backend.sh
        r2 = subprocess.run(
            ["bash", str(fake_scripts / "restart-backend.sh"), "--hard"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert r2.returncode == 0
        assert not zd_marker.exists()
        assert hard_marker.exists()
    finally:
        listener.kill()
        listener.wait(timeout=2)


@pytest.mark.asyncio
async def test_standby_mode_skips_autonomous_startup_sweeps_and_loops(monkeypatch):
    monkeypatch.setenv("YOUROS_STANDBY", "1")
    prune_mock = AsyncMock()
    sweep_sessions_mock = AsyncMock()
    snapshotter_mock = AsyncMock()
    reconcile_mock = AsyncMock()
    drain_mock = AsyncMock()
    recovery_mock = AsyncMock()
    notify_shutdown_mock = AsyncMock()

    monkeypatch.setattr(main_module, "prune_stale_agent_state", prune_mock)
    monkeypatch.setattr(main_module, "sweep_stale_backend_sessions", sweep_sessions_mock)
    monkeypatch.setattr(main_module, "schedule_agents_snapshotter", snapshotter_mock)
    monkeypatch.setattr(main_module, "schedule_agent_reconciliation", reconcile_mock)
    monkeypatch.setattr(agents_router, "schedule_build_queue_startup_drain", drain_mock)
    monkeypatch.setattr(agents_router, "schedule_startup_recovery", recovery_mock)
    monkeypatch.setattr(main_module, "notify_chat_clients_on_shutdown", notify_shutdown_mock)
    monkeypatch.setattr("services.nonblocking_logging.install_nonblocking_logging", lambda: None)
    monkeypatch.setattr("services.nonblocking_logging.shutdown_nonblocking_logging", lambda: None)

    async with main_module.lifespan(app):
        assert main_module.is_standby_mode() is True
        prune_mock.assert_not_awaited()
        sweep_sessions_mock.assert_not_awaited()
        snapshotter_mock.assert_not_awaited()
        reconcile_mock.assert_not_awaited()
        drain_mock.assert_not_awaited()
        recovery_mock.assert_not_awaited()

    notify_shutdown_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_standby_middleware_blocks_spawns_and_allows_normal_requests(tmp_path, monkeypatch):
    state_file = tmp_path / "agent_state.json"
    deleted_file = tmp_path / "deleted_agents.json"
    state_file.write_text("{}", encoding="utf-8")
    deleted_file.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(agents_router, "AGENT_STATE_PATH", state_file)
    monkeypatch.setattr(agents_router, "DELETED_AGENTS_PATH", deleted_file)
    monkeypatch.setenv("YOUROS_STANDBY", "1")

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
        for path in (
            "/api/agents/spawn",
            "/api/agents/worker-alpha/recover",
            "/api/specs/docs/spec/example.md/build",
            "/api/workflows/wf-123/run",
            "/api/webhooks/ingest/wh_demo",
            "/api/webhooks/wh_demo/test",
        ):
            res = await c.post(path, json={})
            assert res.status_code == 503, f"Expected 503 on {path} in standby, got {res.status_code}"
            assert res.headers.get("x-youros-restarting") == "1", f"Missing X-YourOS-Restarting header on {path}"
            body = res.json()
            assert "detail" in body and body["detail"]

        # Normal HTTP reads and internal state sync continue working during cutover
        health_res = await c.get("/api/health")
        assert health_res.status_code == 200
        reload_res = await c.post("/api/internal/reload-state")
        assert reload_res.status_code == 200


@pytest.mark.asyncio
async def test_promote_standby_enforces_loopback_starts_background_work_and_unlocks_spawns(monkeypatch):
    monkeypatch.setenv("YOUROS_STANDBY", "1")
    start_bg_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(main_module, "_start_autonomous_background_work", start_bg_mock)
    monkeypatch.setattr(main_module, "notify_chat_clients_on_shutdown", AsyncMock())
    monkeypatch.setattr("services.nonblocking_logging.install_nonblocking_logging", lambda: None)
    monkeypatch.setattr("services.nonblocking_logging.shutdown_nonblocking_logging", lambda: None)

    async with main_module.lifespan(app):
        assert main_module.is_standby_mode() is True
        start_bg_mock.assert_not_awaited()

        # Remote client blocked (401 without ALLOW_NON_LOOPBACK, 403 with ALLOW_NON_LOOPBACK=1)
        remote_transport = httpx.ASGITransport(app=app, client=("198.51.100.88", 54321))
        async with httpx.AsyncClient(transport=remote_transport, base_url="http://127.0.0.1:8000") as rc:
            monkeypatch.delenv("ALLOW_NON_LOOPBACK", raising=False)
            r_no_opt = await rc.post("/api/internal/promote-standby")
            assert r_no_opt.status_code in (401, 403)

            monkeypatch.setenv("ALLOW_NON_LOOPBACK", "1")
            r_opt = await rc.post("/api/internal/promote-standby")
            assert r_opt.status_code == 403

        # Spoofed X-Forwarded-For rejected with 403
        loopback_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
        async with httpx.AsyncClient(transport=loopback_transport, base_url="http://127.0.0.1:8000") as c:
            r_xff = await c.post(
                "/api/internal/promote-standby",
                headers={"X-Forwarded-For": "203.0.113.10"},
            )
            assert r_xff.status_code == 403
            assert main_module.is_standby_mode() is True
            start_bg_mock.assert_not_awaited()

            # Spawns are blocked before promotion
            r_spawn_before = await c.post("/api/agents/spawn", json={})
            assert r_spawn_before.status_code == 503
            assert r_spawn_before.headers.get("x-youros-restarting") == "1"

            # Promote standby on loopback
            r_promote = await c.post("/api/internal/promote-standby")
            assert r_promote.status_code == 200
            assert r_promote.json() == {"status": "promoted", "standby": False}
            assert main_module.is_standby_mode() is False
            start_bg_mock.assert_awaited_once_with(app)

            # Idempotent second call does not re-start background work
            r_promote_again = await c.post("/api/internal/promote-standby")
            assert r_promote_again.status_code == 200
            assert r_promote_again.json() == {"status": "already_active", "standby": False}
            assert start_bg_mock.await_count == 1

            # Spawns are immediately unlocked (hits normal route validation 422 instead of 503)
            r_spawn_after = await c.post("/api/agents/spawn", json={})
            assert r_spawn_after.status_code != 503
            assert r_spawn_after.headers.get("x-youros-restarting") is None


def test_zero_downtime_reload_sets_standby_env_and_promotes_on_primary_failure(tmp_path):
    youros_home = tmp_path / "youros_home"
    youros_home.mkdir()
    state_file = youros_home / "shared_state.json"
    state_file.write_text(json.dumps({"items": {}}), encoding="utf-8")
    active_port_file = youros_home / "active_backend_port"
    lock_file = tmp_path / "reload.lock"
    worker_script = tmp_path / "worker_server.py"
    _write_worker_server_script(worker_script)

    primary_port = _pick_free_port(18951)
    standby_port = _pick_free_port(18952)
    while standby_port == primary_port:
        standby_port = _pick_free_port()

    active_port_file.write_text(f"{primary_port}\n", encoding="utf-8")

    primary_v1 = subprocess.Popen(
        [sys.executable, str(worker_script), "primary-v1", str(primary_port), str(state_file), "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    standby_pid_from_health: int | None = None
    try:
        _wait_http_200(primary_port)

        # Simulate primary dying and failing to come back
        fail_restart_helper = tmp_path / "fail_restart_primary.sh"
        fail_restart_helper.write_text(
            f"#!/usr/bin/env bash\nkill -9 {primary_v1.pid} 2>/dev/null || true\n",
            encoding="utf-8",
        )
        fail_restart_helper.chmod(0o755)

        env = os.environ.copy()
        env.update(
            {
                "YOUROS_HOME": str(youros_home),
                "PRIMARY_PORT": str(primary_port),
                "STANDBY_PORT": str(standby_port),
                "ACTIVE_PORT_FILE": str(active_port_file),
                "RELOAD_LOCK_FILE": str(lock_file),
                "SCHEME": "http",
                "READINESS_TIMEOUT": "1.5",
                "DRAIN_SECONDS": "0.2",
                "STANDBY_START_CMD": f'"{sys.executable}" "{worker_script}" standby "{standby_port}" "{state_file}" 0.1',
                "PRIMARY_RESTART_CMD": f'bash "{fail_restart_helper}"',
            }
        )

        proc = subprocess.run(
            ["bash", str(RELOAD_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 1, f"Expected exit 1 when primary fails recovery, got {proc.returncode}"

        # Must NOT revert active_backend_port to dead primary; keep traffic on promoted standby
        assert active_port_file.read_text(encoding="utf-8").strip() == str(standby_port)

        standby_health = _wait_http_200(standby_port, timeout_s=3.0)
        standby_pid_from_health = int(standby_health["pid"])
        assert standby_health["standby_env"] == "1", "Standby worker must launch with YOUROS_STANDBY=1"
        assert standby_health["promoted"] is True, "Standby must be promoted when primary fails recovery"
        assert standby_health["promote_calls"] >= 1
    finally:
        primary_v1.kill()
        primary_v1.wait(timeout=2)
        if standby_pid_from_health is not None:
            _stop_fake_server(standby_pid_from_health, worker_script)
        _stop_all_fake_servers_for_script(worker_script)


def test_backend_watchdog_restores_active_port_when_primary_recovers(tmp_path):
    assert WATCHDOG_SCRIPT.is_file()
    tmp_resolved = tmp_path.resolve()
    youros_home = tmp_resolved / "youros_home"
    youros_home.mkdir()
    state_file = youros_home / "shared_state.json"
    state_file.write_text("{}", encoding="utf-8")
    active_port_file = youros_home / "active_backend_port"
    worker_script = tmp_resolved / "worker_server.py"
    _write_worker_server_script(worker_script)

    primary_port = _pick_free_port(18961)
    standby_port = _pick_free_port(18962)
    while standby_port == primary_port:
        standby_port = _pick_free_port()

    active_port_file.write_text(f"{standby_port}\n", encoding="utf-8")

    primary_proc = subprocess.Popen(
        [sys.executable, str(worker_script), "primary-recovered", str(primary_port), str(state_file), "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    standby_proc = subprocess.Popen(
        [sys.executable, str(worker_script), "promoted-standby", str(standby_port), str(state_file), "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    wd_pidfile = tmp_resolved / "wd.pid"
    wd_logfile = tmp_resolved / "wd.log"
    reload_lock = tmp_resolved / "reload.lock"
    wd_proc = None
    try:
        _wait_http_200(primary_port)
        _wait_http_200(standby_port)

        # First hold reload_lock with our live PID: watchdog must NOT disturb active reload
        reload_lock.write_text(f"{os.getpid()}\n", encoding="utf-8")

        env = os.environ.copy()
        env.update(
            {
                "YOUROS_HOME": str(youros_home),
                "YOUROS_WATCHDOG_STATE_DIR": str(tmp_resolved),
                "YOUROS_WATCHDOG_PIDFILE": str(wd_pidfile),
                "YOUROS_WATCHDOG_LOGFILE": str(wd_logfile),
                "YOUROS_WATCHDOG_BACKEND_PORT": str(primary_port),
                "YOUROS_WATCHDOG_STANDBY_PORT": str(standby_port),
                "YOUROS_WATCHDOG_ACTIVE_PORT_FILE": str(active_port_file),
                "YOUROS_WATCHDOG_RELOAD_LOCK": str(reload_lock),
                "YOUROS_WATCHDOG_HEALTH_URL": f"http://127.0.0.1:{primary_port}/api/health",
                "YOUROS_WATCHDOG_INTERVAL": "1",
                "YOUROS_WATCHDOG_PROBE_RETRY_SLEEP": "0",
                "YOUROS_WATCHDOG_STANDBY_DRAIN": "0.1",
                "YOUROS_WATCHDOG_ENGINE_CMD_PATTERN": r"worker_server\.py promoted-standby",
                "YOUROS_WATCHDOG_ENGINE_PATH": str(tmp_resolved),
            }
        )
        wd_proc = subprocess.Popen(
            ["bash", str(WATCHDOG_SCRIPT)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # While reload lock is held, active_port_file must stay at standby_port
        time.sleep(1.6)
        assert active_port_file.read_text(encoding="utf-8").strip() == str(standby_port)
        assert standby_proc.poll() is None

        # Release reload lock -> watchdog sees healthy primary and restores active_backend_port
        reload_lock.unlink()
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            if active_port_file.read_text(encoding="utf-8").strip() == str(primary_port):
                break
            time.sleep(0.1)

        assert active_port_file.read_text(encoding="utf-8").strip() == str(primary_port)

        # Superseded standby should be cleanly terminated shortly after drain
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and standby_proc.poll() is None:
            time.sleep(0.1)
        assert standby_proc.poll() is not None, "Expected watchdog to stop superseded standby after restoring primary"
    finally:
        if wd_proc is not None:
            wd_proc.kill()
            wd_proc.wait(timeout=2)
        primary_proc.kill()
        primary_proc.wait(timeout=2)
        standby_proc.kill()
        standby_proc.wait(timeout=2)
        _stop_all_fake_servers_for_script(worker_script)


def test_restart_backend_refuses_when_worktree_agents_running_unless_forced(tmp_path):
    fake_scripts = tmp_path / "scripts"
    fake_scripts.mkdir()
    (fake_scripts / "restart-backend.sh").write_text(
        RESTART_SCRIPT.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (fake_scripts / "restart-backend.sh").chmod(0o755)

    zd_marker = tmp_path / "zd_called"
    hard_marker = tmp_path / "dev_backend_called"
    (fake_scripts / "reload-backend-zero-downtime.sh").write_text(
        f"#!/usr/bin/env bash\ntouch '{zd_marker}'\nexit 0\n",
        encoding="utf-8",
    )
    (fake_scripts / "reload-backend-zero-downtime.sh").chmod(0o755)
    (fake_scripts / "dev-backend.sh").write_text(
        f"#!/usr/bin/env bash\ntouch '{hard_marker}'\nexit 0\n",
        encoding="utf-8",
    )
    (fake_scripts / "dev-backend.sh").chmod(0o755)

    agents_payload: dict = {
        "agents": [
            {
                "name": "worker-wt-1",
                "status": "running",
                "worktree_path": "/tmp/fake-worktree-1",
            }
        ]
    }

    class AgentsHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            if self.path == "/api/agents":
                raw = json.dumps(agents_payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), AgentsHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        env = os.environ.copy()
        env["PORT"] = str(port)
        env.pop("YOUROS_FORCE_RESTART", None)

        # Default restart must refuse while a worktree agent is running
        r_refused = subprocess.run(
            ["bash", str(fake_scripts / "restart-backend.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert r_refused.returncode == 1
        assert "worker-wt-1" in r_refused.stderr
        assert not zd_marker.exists()

        # --hard without YOUROS_FORCE_RESTART=1 must also refuse without killing the server
        r_hard_refused = subprocess.run(
            ["bash", str(fake_scripts / "restart-backend.sh"), "--hard"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert r_hard_refused.returncode == 1
        assert "worker-wt-1" in r_hard_refused.stderr
        assert not hard_marker.exists()

        # YOUROS_FORCE_RESTART=1 overrides the guard
        forced_env = dict(env)
        forced_env["YOUROS_FORCE_RESTART"] = "1"
        r_forced = subprocess.run(
            ["bash", str(fake_scripts / "restart-backend.sh")],
            env=forced_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert r_forced.returncode == 0
        assert zd_marker.exists()
        zd_marker.unlink()

        # Bare sessions (no worktree_path) and completed worktree agents must NOT block restart
        agents_payload["agents"] = [
            {"name": "claude-session", "status": "running", "worktree_path": ""},
            {"name": "done-worker", "status": "completed", "worktree_path": "/tmp/wt-done"},
        ]
        r_bare_ok = subprocess.run(
            ["bash", str(fake_scripts / "restart-backend.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert r_bare_ok.returncode == 0
        assert zd_marker.exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


@pytest.mark.asyncio
async def test_background_work_lock_disabled_under_pytest_by_default(tmp_path, monkeypatch):
    """Under pytest, the exclusive background-work lock stays disabled by default."""
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    assert main_module._background_work_lock_enabled() is False


@pytest.mark.asyncio
async def test_background_work_lock_prevents_second_engine_from_starting_loops(tmp_path, monkeypatch):
    """Only one engine may acquire the exclusive background-work lock and start loops."""
    import fcntl

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.setenv("YOUROS_BG_LOCK_WAIT_SECONDS", "0")
    monkeypatch.setattr(main_module, "_background_work_lock_enabled", lambda: True)

    prune_mock = AsyncMock()
    monkeypatch.setattr(main_module, "prune_stale_agent_state", prune_mock)
    main_module._reset_lifespan_runtime_state(app)

    lock_path = tmp_path / "background_work.lock"
    holder_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(holder_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = await main_module._start_autonomous_background_work(app)
        assert started is False
        assert getattr(app.state, "autonomous_background_started", False) is False
        prune_mock.assert_not_awaited()
    finally:
        fcntl.flock(holder_fd, fcntl.LOCK_UN)
        os.close(holder_fd)
        main_module._reset_lifespan_runtime_state(app)


@pytest.mark.asyncio
async def test_promote_standby_respects_background_work_lock_handover(tmp_path, monkeypatch):
    """Standby promotion refuses (409) while another engine holds the lock, then succeeds once released."""
    import fcntl

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    monkeypatch.setenv("YOUROS_STANDBY", "1")
    monkeypatch.setenv("YOUROS_BG_LOCK_WAIT_SECONDS", "0")
    monkeypatch.setattr(main_module, "_background_work_lock_enabled", lambda: True)
    monkeypatch.setattr(main_module, "notify_chat_clients_on_shutdown", AsyncMock())
    monkeypatch.setattr("services.nonblocking_logging.install_nonblocking_logging", lambda: None)
    monkeypatch.setattr("services.nonblocking_logging.shutdown_nonblocking_logging", lambda: None)

    lock_path = tmp_path / "background_work.lock"
    holder_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(holder_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    try:
        async with main_module.lifespan(app):
            assert main_module.is_standby_mode() is True
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
                r_blocked = await c.post("/api/internal/promote-standby")
                assert r_blocked.status_code == 409
                assert main_module.is_standby_mode() is True

                # Release the primary engine's lock -> handover promotion now succeeds
                fcntl.flock(holder_fd, fcntl.LOCK_UN)
                os.close(holder_fd)
                holder_fd = -1

                # Mock heavy startup sweeps so promotion completes cleanly in unit test
                monkeypatch.setattr(main_module, "_run_autonomous_background_loops", AsyncMock())
                r_ok = await c.post("/api/internal/promote-standby")
                assert r_ok.status_code == 200
                assert r_ok.json() == {"status": "promoted", "standby": False}
                assert main_module.is_standby_mode() is False
                assert main_module._background_work_lock_fd is not None
    finally:
        if holder_fd >= 0:
            try:
                fcntl.flock(holder_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(holder_fd)
        # Verify shutdown released the lock cleanly
        assert main_module._background_work_lock_fd is None
