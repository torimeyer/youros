"""End-to-end read-only macOS ``.app`` bundle subprocess boot test (Track A1).

Assembles a ``Fake yourOS.app`` directory containing tracked ``api/`` modules,
read-only ``assets/`` and ``dist/``, locks the entire ``.app`` bundle read-only
with ``chmod a-w``, boots a real ``uvicorn main:app`` subprocess on an isolated
ephemeral loopback port with ``YOUROS_BUNDLE_MODE=1`` and stripped Finder
``PATH``, and verifies read/write HTTP routes succeed with zero write errors
and zero mutations inside ``Fake yourOS.app``.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx


def _find_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _chmod_tree_readonly(root: Path) -> None:
    """Strip all write permission bits recursively (files first, then dirs)."""
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
        dp = Path(dirpath)
        for fn in filenames:
            fp = dp / fn
            if fp.is_symlink():
                continue
            mode = fp.stat().st_mode
            fp.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        if not dp.is_symlink():
            dmode = dp.stat().st_mode
            dp.chmod(dmode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _chmod_tree_writable(root: Path) -> None:
    """Restore owner write bits recursively (dirs first, then files) for teardown."""
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root, topdown=True):
        dp = Path(dirpath)
        if not dp.is_symlink():
            dp.chmod(dp.stat().st_mode | stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
        for fn in filenames:
            fp = dp / fn
            if not fp.is_symlink():
                fp.chmod(fp.stat().st_mode | stat.S_IWUSR | stat.S_IRUSR)


def _snapshot_tree(root: Path) -> dict[str, int]:
    """Capture relative file paths and byte sizes inside the bundle."""
    snap: dict[str, int] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            snap[str(path.relative_to(root))] = path.stat().st_size
    return snap


def _assemble_fake_app_bundle(repo_root: Path, fake_app: Path) -> dict[str, Path]:
    """Copy tracked api/ files plus minimal read-only dist/ and assets/ into fake_app."""
    resources = fake_app / "Contents" / "Resources"
    api_dest = resources / "api"
    dist_dest = resources / "dist"
    assets_dest = resources / "assets"

    ls_res = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "api"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    for rel_str in ls_res.stdout.splitlines():
        rel_str = rel_str.strip()
        if not rel_str or rel_str.startswith("api/tests/"):
            continue
        src = repo_root / rel_str
        if not src.is_file():
            continue
        rel_inside_api = Path(rel_str).relative_to("api")
        dst = api_dest / rel_inside_api
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # Ensure untracked new service modules created in the worktree (if any) are also copied
    for py_file in (repo_root / "api").rglob("*.py"):
        rel_inside_api = py_file.relative_to(repo_root / "api")
        if rel_inside_api.parts and rel_inside_api.parts[0] in ("tests", ".venv", "__pycache__"):
            continue
        dst = api_dest / rel_inside_api
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(py_file, dst)

    # Minimal frontend dist
    dist_dest.mkdir(parents=True, exist_ok=True)
    (dist_dest / "index.html").write_text(
        "<!doctype html><html><head><title>yourOS</title></head>"
        "<body>yourOS Read-Only App Bundle OK</body></html>\n",
        encoding="utf-8",
    )

    # Read-only bundled assets
    assets_dest.mkdir(parents=True, exist_ok=True)
    version_src = repo_root / "VERSION"
    if version_src.is_file():
        shutil.copy2(version_src, assets_dest / "VERSION")
    else:
        (assets_dest / "VERSION").write_text("0.1.0\n", encoding="utf-8")

    agents_src = repo_root / "agents"
    if agents_src.is_dir():
        shutil.copytree(agents_src, assets_dest / "agents", dirs_exist_ok=True)

    rules_src = repo_root / ".claude" / "hooks" / "lib" / "default-rules.json"
    rules_dst = assets_dest / ".claude" / "hooks" / "lib" / "default-rules.json"
    rules_dst.parent.mkdir(parents=True, exist_ok=True)
    if rules_src.is_file():
        shutil.copy2(rules_src, rules_dst)
    else:
        rules_dst.write_text(
            json.dumps({"rules": {"demo_rule": {"enabled": True, "_meta": {"title": "Demo"}}}}),
            encoding="utf-8",
        )

    policy_src = repo_root / ".gemini" / "policies" / "readonly-critique.toml"
    policy_dst = assets_dest / ".gemini" / "policies" / "readonly-critique.toml"
    policy_dst.parent.mkdir(parents=True, exist_ok=True)
    if policy_src.is_file():
        shutil.copy2(policy_src, policy_dst)
    else:
        policy_dst.write_text("# readonly policy\n", encoding="utf-8")

    primitives_docs = repo_root / "docs" / "primitives"
    if primitives_docs.is_dir():
        shutil.copytree(
            primitives_docs,
            assets_dest / "docs" / "primitives",
            dirs_exist_ok=True,
        )

    track_src = repo_root / "youros-track.sh"
    if track_src.is_file():
        shutil.copy2(track_src, assets_dest / "youros-track.sh")

    verbs_dst = assets_dest / "config" / "custom_verbs.jsonl"
    verbs_dst.parent.mkdir(parents=True, exist_ok=True)
    verbs_dst.write_text(
        json.dumps({"name": "bundledseed", "description": "shipped inside readonly app"}) + "\n",
        encoding="utf-8",
    )

    return {
        "resources": resources,
        "api": api_dest,
        "dist": dist_dest,
        "assets": assets_dest,
        "migrations": api_dest / "migrations",
    }


def test_uvicorn_boots_and_serves_routes_from_chmod_readonly_app_bundle(tmp_path):
    repo_root = Path(__file__).resolve().parent.parent.parent
    fake_app = tmp_path / "Fake yourOS.app"
    isolated_os_home = tmp_path / "isolated-macos-home"
    isolated_os_home.mkdir()
    youros_home_dir = tmp_path / "youros-home"
    youros_home_dir.mkdir()

    layout = _assemble_fake_app_bundle(repo_root, fake_app)
    before_snapshot = _snapshot_tree(fake_app)

    port = _find_free_loopback_port()
    base_url = f"http://127.0.0.1:{port}"
    log_path = tmp_path / "uvicorn_readonly_boot.log"

    proc: subprocess.Popen[bytes] | None = None
    log_fh = None
    try:
        _chmod_tree_readonly(fake_app)
        assert not os.access(fake_app, os.W_OK)
        assert not os.access(layout["api"], os.W_OK)
        assert not os.access(layout["assets"], os.W_OK)
        assert not os.access(layout["dist"], os.W_OK)

        env = {
            "HOME": str(isolated_os_home),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONPATH": str(layout["api"]),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "YOUROS_BUNDLE_MODE": "1",
            "YOUROS_HOME": str(youros_home_dir),
            "YOUROS_DIST_DIR": str(layout["dist"]),
            "YOUROS_APP_ASSETS_DIR": str(layout["assets"]),
            "YOUROS_MIGRATIONS_DIR": str(layout["migrations"]),
            "YOUROS_PROTOCOL": "http",
            "YOUROS_PORT": str(port),
            "PORT": str(port),
            "CORS_ALLOWED_ORIGINS": base_url,
            "YOUROS_STANDBY": "1",
            "YOUROS_DISABLE_EXTERNAL_DISPATCH": "1",
            "MYOS_REAPER_ENABLED": "0",
            "MYOS_SKIP_RETRO_AGENT_FILES_SAVE": "1",
        }

        log_fh = open(log_path, "wb")
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
            ],
            cwd=str(layout["resources"]),
            env=env,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
        )

        # Wait up to 20s for /api/health to answer 200
        ready = False
        deadline = time.monotonic() + 20.0
        with httpx.Client(base_url=base_url, timeout=3.0) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    log_fh.flush()
                    boot_output = log_path.read_text(encoding="utf-8", errors="replace")
                    raise AssertionError(
                        f"uvicorn exited prematurely with code {proc.returncode}:\n{boot_output}"
                    )
                try:
                    r = client.get("/api/health")
                    if r.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)

            if not ready:
                log_fh.flush()
                boot_output = log_path.read_text(encoding="utf-8", errors="replace")
                raise AssertionError(
                    f"uvicorn did not become healthy within 20s:\n{boot_output}"
                )

            # 1. /api/health
            health_resp = client.get("/api/health")
            assert health_resp.status_code == 200
            assert health_resp.json()["status"] == "ok"

            # 2. /api/engine/identity
            id_resp = client.get("/api/engine/identity")
            assert id_resp.status_code == 200
            identity = id_resp.json()
            assert identity["install_method"] == "mac_app"
            assert identity["protocol"] == "http"
            assert identity["port"] == port
            assert identity["bundle_path"] == str(fake_app)

            # 3. /api/menubar/summary
            mb_resp = client.get("/api/menubar/summary")
            assert mb_resp.status_code == 200
            assert "running_agents" in mb_resp.json()

            # 4. /api/settings
            settings_resp = client.get("/api/settings")
            assert settings_resp.status_code == 200

            # 5. /api/rules (read bundled defaults + write user override to YOUROS_HOME)
            rules_resp = client.get("/api/rules")
            assert rules_resp.status_code == 200
            rules_list = rules_resp.json()
            assert isinstance(rules_list, list) and len(rules_list) > 0
            first_rule_key = rules_list[0]["key"]
            put_rule_resp = client.put(
                f"/api/rules/{first_rule_key}",
                json={"enabled": not bool(rules_list[0]["enabled"])},
            )
            assert put_rule_resp.status_code == 200
            assert (youros_home_dir / "rules.json").is_file()

            # 6. /api/agentfiles (reads bundled .agent definitions)
            af_resp = client.get("/api/agentfiles")
            assert af_resp.status_code == 200
            assert len(af_resp.json().get("agentfiles", [])) > 0

            # 7. POST /api/ostk/verbs (writes custom_verbs.jsonl to YOUROS_HOME, keeping seed)
            verb_post = client.post(
                "/api/ostk/verbs",
                json={"name": "macbundleverb", "description": "saved outside readonly app"},
            )
            assert verb_post.status_code == 200
            assert verb_post.json()["status"] == "registered"

            verb_get = client.get("/api/ostk/verbs")
            assert verb_get.status_code == 200
            verb_names = [v["name"] for v in verb_get.json()["verbs"]]
            assert "bundledseed" in verb_names
            assert "macbundleverb" in verb_names
            assert (youros_home_dir / "custom_verbs.jsonl").is_file()

            # 8. GET / (serves bundled frontend dist/index.html)
            root_resp = client.get("/")
            assert root_resp.status_code == 200
            assert "yourOS Read-Only App Bundle OK" in root_resp.text

        # Clean shutdown so we can inspect complete server logs
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        proc = None

        log_fh.flush()
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        for forbidden_err in (
            "Read-only file system",
            "PermissionError",
            "[Errno 30]",
            "[Errno 13]",
        ):
            assert forbidden_err not in log_text, (
                f"Unexpected write error {forbidden_err!r} in read-only app boot log:\n{log_text}"
            )

        after_snapshot = _snapshot_tree(fake_app)
        assert after_snapshot == before_snapshot, (
            "Files inside the read-only Fake yourOS.app bundle must remain untouched"
        )
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:
                pass
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:
                pass
        _chmod_tree_writable(fake_app)
