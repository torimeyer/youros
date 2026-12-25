"""Tests for scripts/ostk_post_commit_hook.sh and scripts/install-post-commit-hook.sh."""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK_SCRIPT = REPO_ROOT / "scripts" / "ostk_post_commit_hook.sh"
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-post-commit-hook.sh"


def _isolated_git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return an env dict isolated from host global/system git config."""
    env = os.environ.copy()
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env.pop("YOUROS_BACKEND_URL", None)
    env.pop("YOUROS_USER_SPECS_DIR", None)
    env.pop("YOUROS_POST_COMMIT_LOG", None)
    if extra:
        env.update(extra)
    return env


def _init_git_repo(repo_dir: Path, env: dict[str, str]) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", str(repo_dir)],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test Builder"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "builder@example.com"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )


def _git_commit(
    repo_dir: Path,
    filename: str,
    content: str,
    message: str,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    (repo_dir / filename).write_text(content, encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo_dir), "add", filename],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    return subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", message],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )


class _RecordingBackend:
    """Lightweight local HTTP server recording /api/health and /claim requests."""

    def __init__(self) -> None:
        self.health_checks: list[str] = []
        self.claims: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/health":
                    with parent._lock:
                        parent.health_checks.append(self.path)
                    payload = b'{"status":"ok"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length else b""
                parsed_body = json.loads(raw_body.decode("utf-8")) if raw_body else None
                with parent._lock:
                    parent.claims.append(
                        {
                            "path": self.path,
                            "body": parsed_body,
                            "content_type": self.headers.get("Content-Type"),
                        }
                    )
                payload = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _RecordingBackend:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def _get_closed_localhost_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_hook_claims_spec_from_commit_body_over_http(tmp_path: Path) -> None:
    """Hook detects plain HTTP backend via YOUROS_BACKEND_URL and reads commit body."""
    repo = tmp_path / "repo"
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    target_spec = specs_dir / "body-only-sync.md"
    target_spec.write_text("# Body Only Sync\n", encoding="utf-8")
    unrelated_spec = specs_dir / "other-feature.md"
    unrelated_spec.write_text("# Other Feature\n", encoding="utf-8")
    log_file = tmp_path / "hook.log"

    env = _isolated_git_env()
    _init_git_repo(repo, env)
    _git_commit(
        repo,
        "notes.txt",
        "hello\n",
        "Refactor helper module\n\nThis change delivers body-only-sync phase 1.",
        env,
    )

    with _RecordingBackend() as backend:
        hook_env = _isolated_git_env(
            {
                "YOUROS_BACKEND_URL": backend.base_url,
                "YOUROS_USER_SPECS_DIR": str(specs_dir),
                "YOUROS_POST_COMMIT_LOG": str(log_file),
            }
        )
        result = subprocess.run(
            ["bash", str(HOOK_SCRIPT)],
            cwd=str(repo),
            env=hook_env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
    assert backend.health_checks == ["/api/health"]
    assert len(backend.claims) == 1
    expected_abs = os.path.realpath(target_spec)
    assert backend.claims[0]["path"] == f"/api/specs/{expected_abs}/claim"
    assert backend.claims[0]["body"] == {
        "agent": "passive/Test Builder",
        "source": "passive",
    }
    assert log_file.exists()
    assert expected_abs in log_file.read_text(encoding="utf-8")


def test_hook_url_encodes_spaces_in_spec_path(tmp_path: Path) -> None:
    """Hook URL-encodes absolute spec paths while keeping the leading slash."""
    repo = tmp_path / "repo"
    specs_dir = tmp_path / "my specs dir"
    specs_dir.mkdir()
    target_spec = specs_dir / "space-safe-spec.md"
    target_spec.write_text("# Space Safe Spec\n", encoding="utf-8")
    log_file = tmp_path / "hook-spaces.log"

    env = _isolated_git_env()
    _init_git_repo(repo, env)
    _git_commit(
        repo,
        "a.txt",
        "x\n",
        "Update pipeline\n\nCovers space-safe-spec.",
        env,
    )

    with _RecordingBackend() as backend:
        hook_env = _isolated_git_env(
            {
                "YOUROS_BACKEND_URL": backend.base_url,
                "YOUROS_USER_SPECS_DIR": str(specs_dir),
                "YOUROS_POST_COMMIT_LOG": str(log_file),
            }
        )
        result = subprocess.run(
            ["bash", str(HOOK_SCRIPT)],
            cwd=str(repo),
            env=hook_env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    assert result.returncode == 0
    assert len(backend.claims) == 1
    expected_abs = os.path.realpath(target_spec)
    encoded = urllib.parse.quote(expected_abs, safe="/")
    assert "%20" in encoded
    assert backend.claims[0]["path"] == f"/api/specs/{encoded}/claim"


def test_hook_exits_zero_cleanly_when_backend_unreachable(tmp_path: Path) -> None:
    """Hook stays silent and exits 0 when the backend is offline."""
    repo = tmp_path / "repo"
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    (specs_dir / "offline-spec.md").write_text("# Offline\n", encoding="utf-8")
    log_file = tmp_path / "offline.log"
    closed_port = _get_closed_localhost_port()

    env = _isolated_git_env()
    _init_git_repo(repo, env)
    _git_commit(
        repo,
        "b.txt",
        "y\n",
        "Work on offline-spec",
        env,
    )

    hook_env = _isolated_git_env(
        {
            "YOUROS_BACKEND_URL": f"http://127.0.0.1:{closed_port}",
            "YOUROS_USER_SPECS_DIR": str(specs_dir),
            "YOUROS_POST_COMMIT_LOG": str(log_file),
        }
    )
    result = subprocess.run(
        ["bash", str(HOOK_SCRIPT)],
        cwd=str(repo),
        env=hook_env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("working_scheme", "expected_probes", "expected_claim_prefix"),
    [
        (
            "http",
            ["http://127.0.0.1:8000/api/health"],
            "http://127.0.0.1:8000/api/specs/",
        ),
        (
            "https",
            [
                "http://127.0.0.1:8000/api/health",
                "https://127.0.0.1:8000/api/health",
            ],
            "https://127.0.0.1:8000/api/specs/",
        ),
        (
            "none",
            [
                "http://127.0.0.1:8000/api/health",
                "https://127.0.0.1:8000/api/health",
            ],
            None,
        ),
    ],
)
def test_hook_probes_http_before_https_when_env_unset(
    tmp_path: Path,
    working_scheme: str,
    expected_probes: list[str],
    expected_claim_prefix: str | None,
) -> None:
    """Without YOUROS_BACKEND_URL, hook probes HTTP /api/health first, then HTTPS."""
    repo = tmp_path / "repo"
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    (specs_dir / "probe-order-spec.md").write_text("# Probe\n", encoding="utf-8")
    calls_file = tmp_path / "curl-calls.log"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()

    fake_curl = fake_bin / "curl"
    fake_curl.write_text(
        "#!/usr/bin/env bash\n"
        f'CALLS_FILE="{calls_file}"\n'
        f'WORKING="{working_scheme}"\n'
        'url=""\n'
        'for arg in "$@"; do\n'
        '  if [[ "$arg" == http://* || "$arg" == https://* ]]; then\n'
        '    url="$arg"\n'
        "  fi\n"
        "done\n"
        'echo "$url" >> "$CALLS_FILE"\n'
        'if [[ "$url" == *"/api/health" ]]; then\n'
        '  if [[ "$WORKING" == "http" && "$url" == http://* ]]; then exit 0; fi\n'
        '  if [[ "$WORKING" == "https" && "$url" == https://* ]]; then exit 0; fi\n'
        "  exit 7\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_curl.chmod(fake_curl.stat().st_mode | stat.S_IXUSR)

    env = _isolated_git_env()
    _init_git_repo(repo, env)
    _git_commit(
        repo,
        "probe.txt",
        "p\n",
        "Initial work\n\nTracks probe-order-spec in body.",
        env,
    )

    hook_env = _isolated_git_env(
        {
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "YOUROS_USER_SPECS_DIR": str(specs_dir),
            "YOUROS_POST_COMMIT_LOG": str(tmp_path / "probe-hook.log"),
        }
    )
    result = subprocess.run(
        ["bash", str(HOOK_SCRIPT)],
        cwd=str(repo),
        env=hook_env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""

    recorded_urls = calls_file.read_text(encoding="utf-8").splitlines()
    health_urls = [u for u in recorded_urls if u.endswith("/api/health")]
    claim_urls = [u for u in recorded_urls if u.endswith("/claim")]
    assert health_urls == expected_probes
    if expected_claim_prefix is None:
        assert claim_urls == []
    else:
        assert len(claim_urls) == 1
        assert claim_urls[0].startswith(expected_claim_prefix)


def test_install_hook_respects_custom_core_hooks_path(tmp_path: Path) -> None:
    """Installer installs into relative and absolute core.hooksPath and runs on commit."""
    env = _isolated_git_env()

    # Relative core.hooksPath
    repo_rel = tmp_path / "repo-rel"
    _init_git_repo(repo_rel, env)
    subprocess.run(
        ["git", "-C", str(repo_rel), "config", "core.hooksPath", ".ostk/hooks"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    res_rel = subprocess.run(
        ["bash", str(INSTALL_SCRIPT), str(repo_rel)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res_rel.returncode == 0
    rel_dest = repo_rel / ".ostk" / "hooks" / "post-commit"
    assert rel_dest.exists()
    assert os.access(rel_dest, os.X_OK)
    assert os.path.realpath(rel_dest) == os.path.realpath(HOOK_SCRIPT)
    assert not (repo_rel / ".git" / "hooks" / "post-commit").exists()

    # End-to-end git commit triggers the installed hook in core.hooksPath
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    spec_file = specs_dir / "custom-hooks-spec.md"
    spec_file.write_text("# Custom Hooks Spec\n", encoding="utf-8")
    with _RecordingBackend() as backend:
        commit_env = _isolated_git_env(
            {
                "YOUROS_BACKEND_URL": backend.base_url,
                "YOUROS_USER_SPECS_DIR": str(specs_dir),
                "YOUROS_POST_COMMIT_LOG": str(tmp_path / "e2e-hook.log"),
            }
        )
        _git_commit(
            repo_rel,
            "file.txt",
            "data\n",
            "Regular subject\n\nBody mentions custom-hooks-spec.",
            commit_env,
        )
    assert len(backend.claims) == 1
    assert backend.claims[0]["path"] == f"/api/specs/{os.path.realpath(spec_file)}/claim"

    # Absolute core.hooksPath
    repo_abs = tmp_path / "repo-abs"
    abs_hooks_dir = tmp_path / "shared-hooks"
    _init_git_repo(repo_abs, env)
    subprocess.run(
        ["git", "-C", str(repo_abs), "config", "core.hooksPath", str(abs_hooks_dir)],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    res_abs = subprocess.run(
        ["bash", str(INSTALL_SCRIPT), str(repo_abs)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res_abs.returncode == 0
    abs_dest = abs_hooks_dir / "post-commit"
    assert abs_dest.exists()
    assert os.path.realpath(abs_dest) == os.path.realpath(HOOK_SCRIPT)
    assert not (repo_abs / ".git" / "hooks" / "post-commit").exists()


def test_install_hook_falls_back_to_dot_git_hooks_when_unset(tmp_path: Path) -> None:
    """Installer falls back to .git/hooks/post-commit when core.hooksPath is unset."""
    env = _isolated_git_env()
    repo = tmp_path / "repo-default"
    _init_git_repo(repo, env)

    result = subprocess.run(
        ["bash", str(INSTALL_SCRIPT), str(repo)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0
    dest = repo / ".git" / "hooks" / "post-commit"
    assert dest.exists()
    assert os.access(dest, os.X_OK)
    assert os.path.realpath(dest) == os.path.realpath(HOOK_SCRIPT)


def test_install_hook_idempotent_and_chains_existing_hook(tmp_path: Path) -> None:
    """Installer preserves existing hooks and never duplicates lines on repeat runs."""
    env = _isolated_git_env()

    # Case 1: Fresh repo repeated runs (symlink mode)
    repo_fresh = tmp_path / "repo-fresh"
    _init_git_repo(repo_fresh, env)
    for _ in range(3):
        res = subprocess.run(
            ["bash", str(INSTALL_SCRIPT), str(repo_fresh)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert res.returncode == 0
    fresh_dest = repo_fresh / ".git" / "hooks" / "post-commit"
    assert fresh_dest.is_symlink()
    assert os.path.realpath(fresh_dest) == os.path.realpath(HOOK_SCRIPT)

    # Case 2: Existing regular post-commit hook in custom core.hooksPath
    repo_chain = tmp_path / "repo-chain"
    _init_git_repo(repo_chain, env)
    hooks_dir = repo_chain / ".custom-hooks"
    hooks_dir.mkdir()
    subprocess.run(
        ["git", "-C", str(repo_chain), "config", "core.hooksPath", ".custom-hooks"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    marker_file = tmp_path / "existing-hook.marker"
    dest = hooks_dir / "post-commit"
    dest.write_text(
        f'#!/usr/bin/env bash\necho "existing-ran" >> "{marker_file}"\n',
        encoding="utf-8",
    )
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR)

    for _ in range(3):
        res = subprocess.run(
            ["bash", str(INSTALL_SCRIPT), str(repo_chain)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert res.returncode == 0

    assert not dest.is_symlink()
    hook_text = dest.read_text(encoding="utf-8")
    assert 'echo "existing-ran"' in hook_text
    assert hook_text.count("ostk_post_commit_hook.sh") == 1

    # Verify both the existing hook AND our chained passive-claim hook run on commit
    specs_dir = tmp_path / "specs-chain"
    specs_dir.mkdir()
    spec_file = specs_dir / "chained-spec.md"
    spec_file.write_text("# Chained\n", encoding="utf-8")
    with _RecordingBackend() as backend:
        commit_env = _isolated_git_env(
            {
                "YOUROS_BACKEND_URL": backend.base_url,
                "YOUROS_USER_SPECS_DIR": str(specs_dir),
                "YOUROS_POST_COMMIT_LOG": str(tmp_path / "chain-hook.log"),
            }
        )
        _git_commit(
            repo_chain,
            "c.txt",
            "z\n",
            "General commit\n\nMentions chained-spec in body.",
            commit_env,
        )

    assert marker_file.read_text(encoding="utf-8").strip() == "existing-ran"
    assert len(backend.claims) == 1
    assert backend.claims[0]["path"] == f"/api/specs/{os.path.realpath(spec_file)}/claim"
