import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / 'scripts'


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@pytest.mark.parametrize('bad', ['HOME','YOUROS_HOME','API_BASE','FRONTEND_URL','API_PORT','token','repo'])
def test_isolation(tmp_path,bad):
    repo = tmp_path/'repo'
    repo.mkdir()
    home = tmp_path/'home'
    (home/'.youros').mkdir(parents=True)
    fake = tmp_path/'curl'
    fake.write_text('#!/bin/sh\necho '+('wrong' if bad=='token' else 'abc'))
    fake.chmod(0o700)
    env = dict(HOME=str(home),YOUROS_HOME=str(home/'.youros'),YOUROS_SMOKE_SANDBOX=str(tmp_path),
               API_PORT='41000',FRONTEND_PORT='41000',YOUROS_SMOKE_TOKEN='abc',
               PATH=str(tmp_path)+':'+os.environ['PATH'],REPO_DIR=str(repo))
    def check():
        return subprocess.run(['bash',str(SCRIPTS/'smoke_guard.sh')],env=env).returncode
    if bad != 'token':
        assert check() == 0
        env['REPO_DIR' if bad=='repo' else bad] = ('8000' if bad=='API_PORT' else 'http://localhost:8000')
    assert check() != 0


@pytest.mark.parametrize('output,ok', [
    ('PASS 2\nFAIL 0\nSKIP 0', True),
    ('\033[32mPASS\033[0m 1\nFAIL 0\nSKIP 2', True),
    # macOS bash 3.2 echo -e output shape with 0;32m / 0;31m / 1;33m
    ('\033[0;34m=== Browser test summary ===\033[0m\n\n  \033[0;32mPASS\033[0m 11\n  \033[0;31mFAIL\033[0m 0\n  \033[1;33mSKIP\033[0m 0\n', True),
    # Linux PTY CRLF + erase-to-EOL CSI codes
    ('\x1b[0;34m=== Browser test summary ===\x1b[0m\r\n  \x1b[0;32mPASS\x1b[0m\x1b[K 9\r\n  \x1b[0;31mFAIL\x1b[0m 1\r\n  \x1b[1;33mSKIP\x1b[0m 0\r\n', True),
    ('PASS 0\nFAIL 0\nSKIP 1', False),
    ('', False),
    ('PASS 3\nFAIL ?\nSKIP 0', False),
])
def test_browser_summary(output, ok):
    res = subprocess.run(
        ['python3', str(SCRIPTS / 'browser_counts.py')],
        input=output, text=True, capture_output=True,
    )
    assert (res.returncode == 0) == ok


def test_sandbox_symlink_guard_rejects_personal_links(tmp_path):
    """e2e_live_sandbox.sh must contain and enforce the zero-external-symlink check."""
    text = (SCRIPTS / 'e2e_live_sandbox.sh').read_text()
    assert 'Sandbox isolation check failed' in text
    assert '.youros' in text

    # Exercise the exact check logic against a repo with a symlink into ~/.youros
    box = tmp_path / 'box'
    repo = box / 'repo'
    box_home = box / 'home'
    venv = tmp_path / 'venv'
    modules = tmp_path / 'node_modules'
    for d in (repo, box_home, venv, modules):
        d.mkdir(parents=True)
    (repo / 'api').mkdir()
    (repo / 'app').mkdir()
    (repo / 'api' / '.venv').symlink_to(venv)
    (repo / 'app' / 'node_modules').symlink_to(modules)

    personal = Path.home() / '.youros'
    evil = repo / 'evil_link'
    evil.symlink_to(personal)

    check_snippet = (
        text.split('# Verify the copied repo', 1)[1]
        .split("<<'PY'", 1)[1]
        .split('\nPY\n', 1)[0]
    )
    proc = subprocess.run(
        [sys.executable, '-c', check_snippet, str(repo), str(box_home), str(box), str(venv), str(modules)],
        capture_output=True, text=True,
    )
    assert proc.returncode != 0
    assert 'evil_link' in proc.stderr


def test_sandbox_failure_cleanup_preserves_other_servers(tmp_path):
    """Failure cleanup in e2e_live_sandbox.sh must leave unrelated servers running."""
    # Start an unrelated process outside any sandbox directory.
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    try:
        # Build a minimal fake repo that satisfies e2e_live_sandbox.sh without vite/uvicorn
        fake_repo = tmp_path / 'repo'
        (fake_repo / 'scripts').mkdir(parents=True)
        (fake_repo / 'api' / '.venv' / 'bin').mkdir(parents=True)
        (fake_repo / 'app' / 'node_modules' / 'vite' / 'bin').mkdir(parents=True)
        (fake_repo / 'app' / 'dist').mkdir(parents=True)
        (fake_repo / 'scripts' / 'e2e_live_sandbox.sh').write_text(
            (SCRIPTS / 'e2e_live_sandbox.sh').read_text()
        )
        (fake_repo / 'api' / '.venv' / 'bin' / 'python').symlink_to(sys.executable)
        (fake_repo / 'app' / 'node_modules' / 'vite' / 'bin' / 'vite.js').write_text(
            'const fs = require("fs"); fs.mkdirSync("dist", {recursive: true});'
        )
        # Stub uvicorn module inside fake venv site-packages or via PYTHONPATH isn't needed
        # if we create a fake python wrapper that handles `-m uvicorn`
        py_wrapper = fake_repo / 'api' / '.venv' / 'bin' / 'python'
        py_wrapper.unlink()
        py_wrapper.write_text(
            f"""#!/bin/sh
if [ "$1" = "-m" ] && [ "$2" = "uvicorn" ]; then
  exec "{sys.executable}" -c '
import os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
port = int(sys.argv[sys.argv.index("--port")+1])
token = open(os.path.join(os.path.dirname(os.getcwd()), "app", "dist", "smoke-identity.txt")).read().strip()
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = token.encode() if self.path == "/smoke-identity.txt" else b"{{}}"
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
HTTPServer(("127.0.0.1", port), H).serve_forever()
' "$@"
fi
exec "{sys.executable}" "$@"
"""
        )
        py_wrapper.chmod(0o755)
        (fake_repo / 'api' / 'main.py').write_text('# stub\n')
        subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=fake_repo, check=True)
        subprocess.run(['git', 'config', 'user.email', 't@example.com'], cwd=fake_repo, check=True)
        subprocess.run(['git', 'config', 'user.name', 't'], cwd=fake_repo, check=True)
        subprocess.run(['git', 'add', '-A'], cwd=fake_repo, check=True)
        subprocess.run(['git', 'commit', '-q', '-m', 'init'], cwd=fake_repo, check=True)

        # Strip ostk from PATH during setup so setup doesn't depend on ostk init
        env = dict(os.environ, KEEP_SANDBOX='0')
        res = subprocess.run(
            ['bash', str(fake_repo / 'scripts' / 'e2e_live_sandbox.sh'), 'sh', '-c', 'echo "$YOUROS_SMOKE_SANDBOX" > /tmp/box_marker_test_46 && exit 1'],
            cwd=fake_repo, env=env, capture_output=True, text=True, timeout=60,
        )
        assert res.returncode != 0
        assert unrelated.poll() is None, 'Unrelated server process was killed by sandbox cleanup!'
        marker = Path('/tmp/box_marker_test_46')
        if marker.exists():
            box_path = Path(marker.read_text().strip())
            marker.unlink(missing_ok=True)
            assert not box_path.exists(), f'Sandbox folder {box_path} was not cleaned up'
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=5)


def test_second_browser_session_survives_helper_timeout(tmp_path):
    """A second concurrent browser session must survive when e2e_browser.sh hits a helper timeout."""
    other_session = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(60)', '--session', 'user-concurrent-session'],
    )
    try:
        port = _free_port()
        token = 'deadbeefcafebabe1234'

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass
            def do_GET(self):
                if self.path == '/smoke-identity.txt':
                    body = token.encode()
                elif self.path == '/api/settings':
                    body = b'{"onboarded": true, "os_name": "smoke-check"}'
                else:
                    body = b'<html><body>Home</body></html>'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json' if self.path.startswith('/api/') else 'text/html')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = HTTPServer(('127.0.0.1', port), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            box = tmp_path / 'box'
            repo = box / 'repo'
            home = box / 'home'
            youros_home = home / '.youros'
            fake_bin = box / 'bin'
            for d in (repo / 'scripts', youros_home, fake_bin):
                d.mkdir(parents=True)
            (repo / 'scripts' / 'smoke_guard.sh').write_text((SCRIPTS / 'smoke_guard.sh').read_text())
            (repo / 'scripts' / 'e2e_browser.sh').write_text((SCRIPTS / 'e2e_browser.sh').read_text())
            fake_ab = fake_bin / 'agent-browser'
            fake_ab.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = "open" ] || [ "$1" = "snapshot" ]; then sleep 10; fi\n'
                'exit 0\n'
            )
            fake_ab.chmod(0o755)
            env = {
                'PATH': f'{fake_bin}:{os.environ["PATH"]}',
                'HOME': str(home),
                'YOUROS_HOME': str(youros_home),
                'YOUROS_SMOKE_SANDBOX': str(box),
                'YOUROS_SMOKE_TOKEN': token,
                'REPO_DIR': str(repo),
                'API_PORT': str(port),
                'FRONTEND_PORT': str(port),
                'E2E_AB_TIMEOUT': '1',
                'E2E_REQUIRE_BROWSER': '1',
            }
            res = subprocess.run(
                ['bash', str(repo / 'scripts' / 'e2e_browser.sh')],
                cwd=repo, env=env, capture_output=True, text=True, timeout=45,
            )
            assert res.returncode != 0
            assert other_session.poll() is None, 'Concurrent browser session was killed during helper timeout!'
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        other_session.terminate()
        other_session.wait(timeout=5)


def test_required_skipped_chat_check_blocks_release(tmp_path):
    """When RELEASE_MODE=1, skipping the live WebSocket chat check must exit non-zero."""
    port = _free_port()
    token = 'feedface12345678abcd'

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            if self.path == '/smoke-identity.txt':
                body = token.encode()
            else:
                body = b'{"ok": true, "tasks": [], "agents": [], "labels": [], "docs": [], "workflows": [], "templates": []}'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            body = b'{"result": "ok"}'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_PATCH(self):
            self.do_POST()
        def do_DELETE(self):
            self.do_POST()

    srv = HTTPServer(('127.0.0.1', port), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        box = tmp_path / 'box'
        repo = box / 'repo'
        home = box / 'home'
        youros_home = home / '.youros'
        for d in (repo / 'scripts' / 'lib', youros_home):
            d.mkdir(parents=True)
        for name in ('e2e_smoke.sh', 'smoke_guard.sh', 'browser_counts.py'):
            (repo / 'scripts' / name).write_text((SCRIPTS / name).read_text())
        (repo / 'scripts' / 'lib' / 'e2e_orphan_sweep.py').write_text(
            (SCRIPTS / 'lib' / 'e2e_orphan_sweep.py').read_text()
        )
        env = {
            'PATH': os.environ['PATH'],
            'HOME': str(home),
            'YOUROS_HOME': str(youros_home),
            'YOUROS_SMOKE_SANDBOX': str(box),
            'YOUROS_SMOKE_TOKEN': token,
            'REPO_DIR': str(repo),
            'API_PORT': str(port),
            'FRONTEND_PORT': str(port),
            'RELEASE_MODE': '1',
            'SKIP_CHAT': '1',
            'SKIP_BROWSER': '1',
        }
        res = subprocess.run(
            ['bash', str(repo / 'scripts' / 'e2e_smoke.sh')],
            cwd=repo, env=env, capture_output=True, text=True, timeout=60,
        )
        assert res.returncode != 0
        assert 'WebSocket chat (SKIP_CHAT=1)' in res.stdout
        assert 'did not run' in res.stdout
    finally:
        srv.shutdown()
        srv.server_close()
