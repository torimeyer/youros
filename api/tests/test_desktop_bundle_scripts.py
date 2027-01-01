"""Unit tests for scripts/assemble-desktop-runtime.py and scripts/verify-desktop-bundle.py."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
ASSEMBLE_SCRIPT = REPO_ROOT / "scripts" / "assemble-desktop-runtime.py"
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify-desktop-bundle.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


assemble_mod = _load_module("assemble_desktop_runtime", ASSEMBLE_SCRIPT)
verify_mod = _load_module("verify_desktop_bundle", VERIFY_SCRIPT)


def _create_synthetic_bundle(
    root: Path,
    *,
    platform_name: str,
    version: str = "0.5.0",
    mode: str = "internal",
    ostk_mode: str = "bundle",
) -> Path:
    """Create a minimal valid synthetic desktop bundle for Windows or Linux."""
    bundle = root / f"bundle-{platform_name}"
    py_rel = "runtime/python/python.exe" if platform_name == "windows" else "runtime/python/bin/python3.13"
    py_path = bundle / py_rel
    py_path.parent.mkdir(parents=True, exist_ok=True)
    py_path.write_bytes(b"fake-python")

    uvicorn_dir = bundle / "runtime" / "site-packages" / "uvicorn"
    uvicorn_dir.mkdir(parents=True, exist_ok=True)
    (uvicorn_dir / "__init__.py").write_text("# uvicorn\n", encoding="utf-8")

    # certifi root CA bundle should always be allowed in runtime/site-packages/
    certifi_pem = bundle / "runtime" / "site-packages" / "certifi" / "cacert.pem"
    certifi_pem.parent.mkdir(parents=True, exist_ok=True)
    certifi_pem.write_text("-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----\n", encoding="utf-8")

    api_main = bundle / "api" / "main.py"
    api_main.parent.mkdir(parents=True, exist_ok=True)
    api_main.write_text('"""Sample API module.\nExample path: /Users/alice/my-app\n"""\napp = object()\n', encoding="utf-8")

    dist_index = bundle / "dist" / "index.html"
    dist_index.parent.mkdir(parents=True, exist_ok=True)
    dist_index.write_text("<!doctype html><html><body>yourOS</body></html>\n", encoding="utf-8")

    migrations_dir = bundle / "assets" / "migrations"
    migrations_dir.mkdir(parents=True, exist_ok=True)
    (migrations_dir / "001_init.sql").write_text("SELECT 1;\n", encoding="utf-8")

    (bundle / "assets" / "VERSION").write_text(f"{version}\n", encoding="utf-8")

    if ostk_mode == "bundle":
        ostk_rel = "runtime/bin/ostk.exe" if platform_name == "windows" else "runtime/bin/ostk"
        ostk_path = bundle / ostk_rel
        ostk_path.parent.mkdir(parents=True, exist_ok=True)
        ostk_path.write_bytes(b"fake-ostk")
    elif ostk_mode == "first-launch-download":
        dl_payload = {
            "url": "https://releases.example.com/ostk/v1.0.0/ostk.bin",
            "sha256": "a" * 64,
            "platform": platform_name,
            "version": version,
        }
        (bundle / "assets" / "ostk-download.json").write_text(
            json.dumps(dl_payload, indent=2) + "\n",
            encoding="utf-8",
        )

    manifest = {
        "platform": platform_name,
        "version": version,
        "mode": mode,
        "ostk_mode": ostk_mode,
        "python_relpath": py_rel,
    }
    (bundle / "bundle-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return bundle


def _create_fake_git_repo(root: Path) -> Path:
    """Create a tiny git-initialized repository matching the tracked layout."""
    repo = root / "fake-repo"
    repo.mkdir(parents=True, exist_ok=True)

    files = {
        "app/package.json": json.dumps({"name": "youros-app", "version": "0.9.1"}),
        "app/dist/index.html": "<!doctype html><html><body>OK</body></html>\n",
        "api/main.py": "app = object()\n",
        "api/requirements.txt": (
            "# Core deps\n"
            "fastapi==0.136.3\n"
            "uvicorn[standard]==0.49.0\n"
            "pytest==9.0.3\n"
            "pytest-asyncio==1.4.0\n"
            "google-cloud-aiplatform==1.156.0\n"
        ),
        "api/tests/test_sample.py": "def test_ok(): assert True\n",
        "api/.env.example": "SECRET=placeholder\n",
        "api/migrations/001_init.sql": "SELECT 1;\n",
        "agents/planner.md": "# Planner\n",
        ".claude/hooks/lib/default-rules.json": "{}\n",
        ".gemini/policies/default.toml": "allow = true\n",
        "docs/primitives/overview.md": "# Primitives\n",
        "config/custom_verbs.jsonl": '{"verb": "ping"}\n',
        "youros-track.sh": "#!/bin/sh\necho ok\n",
        "scripts/backend_watchdog.sh": "#!/bin/sh\necho ok\n",
        "scripts/worktree-reaper.sh": "#!/bin/sh\necho ok\n",
        "scripts/youros_ctl.py": "# windows helper\n",
        "ops/com.youros.mac-backend.plist.template": "<plist/>\n",
        "ops/com.youros.mac-watchdog.plist.template": "<plist/>\n",
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    # Add untracked local directories that should never be copied.
    untracked_venv = repo / "api" / ".venv" / "bin" / "python"
    untracked_venv.parent.mkdir(parents=True, exist_ok=True)
    untracked_venv.write_text("venv\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    return repo


def _create_reusable_runtime(root: Path, platform_name: str) -> Path:
    runtime = root / f"reuse-runtime-{platform_name}"
    py_rel = "python/python.exe" if platform_name == "windows" else "python/bin/python3.13"
    py_path = runtime / py_rel
    py_path.parent.mkdir(parents=True, exist_ok=True)
    py_path.write_bytes(b"fake-python")

    uvicorn_init = runtime / "site-packages" / "uvicorn" / "__init__.py"
    uvicorn_init.parent.mkdir(parents=True, exist_ok=True)
    uvicorn_init.write_text("# uvicorn\n", encoding="utf-8")

    certifi_pem = runtime / "site-packages" / "certifi" / "cacert.pem"
    certifi_pem.parent.mkdir(parents=True, exist_ok=True)
    certifi_pem.write_text("-----BEGIN CERTIFICATE-----\nROOT\n-----END CERTIFICATE-----\n", encoding="utf-8")

    pycache = runtime / "site-packages" / "uvicorn" / "__pycache__" / "x.pyc"
    pycache.parent.mkdir(parents=True, exist_ok=True)
    pycache.write_bytes(b"\x00\x01")
    return runtime


# ---------------------------------------------------------------------------
# Verifier tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform_name", ["windows", "linux"])
def test_verify_passes_for_valid_windows_and_linux_bundles(tmp_path: Path, platform_name: str):
    bundle = _create_synthetic_bundle(tmp_path, platform_name=platform_name, version="0.5.0")
    rc = verify_mod.main([
        "--bundle-dir",
        str(bundle),
        "--platform",
        platform_name,
        "--mode",
        "internal",
        "--ostk-mode",
        "bundle",
        "--expected-version",
        "0.5.0",
    ])
    assert rc == 0


def test_verify_allows_certifi_cacert_pem_in_runtime_site_packages(tmp_path: Path):
    bundle = _create_synthetic_bundle(tmp_path, platform_name="linux", version="0.5.0")
    assert (bundle / "runtime" / "site-packages" / "certifi" / "cacert.pem").is_file()
    errors = verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="linux",
        mode="public-release",
        ostk_mode="bundle",
        expected_version="0.5.0",
    )
    assert errors == []


def test_verify_rejects_rogue_pems_in_runtime_while_allowing_exact_certifi_path(tmp_path: Path):
    bundle = _create_synthetic_bundle(tmp_path, platform_name="linux", version="0.5.0")
    # Baseline with only runtime/site-packages/certifi/cacert.pem passes
    assert verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="linux",
        mode="internal",
        ostk_mode="bundle",
        expected_version="0.5.0",
    ) == []

    # Planting rogue .pem files in runtime/ and runtime/site-packages/ must fail
    rogue_top = bundle / "runtime" / "rogue.pem"
    rogue_top.write_text("-----BEGIN CERTIFICATE-----\nROGUE\n-----END CERTIFICATE-----\n", encoding="utf-8")
    rogue_sp = bundle / "runtime" / "site-packages" / "evil.pem"
    rogue_sp.write_text("-----BEGIN CERTIFICATE-----\nEVIL\n-----END CERTIFICATE-----\n", encoding="utf-8")

    errors = verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="linux",
        mode="internal",
        ostk_mode="bundle",
        expected_version="0.5.0",
    )
    assert any("runtime/rogue.pem" in err for err in errors)
    assert any("runtime/site-packages/evil.pem" in err for err in errors)
    assert not any("certifi/cacert.pem" in err for err in errors)


@pytest.mark.parametrize(
    "bad_relpath",
    [
        "api/.env",
        "api/.env.local",
        "api/.ostk",
        "api/.coverage",
        "api/private.key",
        "api/server.crt",
        "api/cert.pem",
        "assets/secret.pem",
        "dist/dev.env",
        "runtime/.env",
        "runtime/.env.prod",
        "runtime/.ostk",
        "runtime/.coverage",
        "runtime/tls.key",
        "runtime/rogue.pem",
        "runtime/rogue.crt",
        "runtime/site-packages/evil.pem",
        "runtime/site-packages/nested/certifi/cacert.pem",
    ],
)
def test_verify_rejects_forbidden_secret_and_state_files(tmp_path: Path, bad_relpath: str):
    bundle = _create_synthetic_bundle(tmp_path, platform_name="linux", version="0.5.0")
    bad_file = bundle / bad_relpath
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_text("sensitive\n", encoding="utf-8")

    # dist/dev.env does not match .env or .env.*; replace with dist/.env.dev to test .env.*
    if bad_relpath == "dist/dev.env":
        bad_file.unlink()
        bad_file = bundle / "dist" / ".env.dev"
        bad_file.write_text("sensitive\n", encoding="utf-8")

    errors = verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="linux",
        mode="internal",
        ostk_mode="bundle",
        expected_version="0.5.0",
    )
    assert errors, f"Expected verification failure for {bad_file}"
    assert any("Forbidden" in err for err in errors)


@pytest.mark.parametrize(
    "bad_line",
    [
        'DATA_DIR = "' + "/" + 'Users/devperson/work/youros"',
        'CACHE = "/home/builduser/private/cache"',
        r'CONFIG = "C:\Users\devperson\AppData\Local\youros"',
    ],
)
def test_verify_rejects_hardcoded_personal_paths(tmp_path: Path, bad_line: str):
    bundle = _create_synthetic_bundle(tmp_path, platform_name="windows", version="0.5.0")
    (bundle / "api" / "leaky.py").write_text(bad_line + "\n", encoding="utf-8")

    errors = verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="windows",
        mode="internal",
        ostk_mode="bundle",
        expected_version="0.5.0",
    )
    assert any("Hardcoded personal path" in err for err in errors)


def test_verify_rejects_version_mismatch(tmp_path: Path):
    bundle = _create_synthetic_bundle(tmp_path, platform_name="linux", version="0.5.0")
    errors = verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="linux",
        mode="internal",
        ostk_mode="bundle",
        expected_version="0.6.0",
    )
    assert any("Version mismatch" in err for err in errors)


def test_verify_ostk_modes_bundle_vs_first_launch_download_vs_external(tmp_path: Path):
    # Bundle mode missing ostk binary fails
    bundle = _create_synthetic_bundle(tmp_path / "b1", platform_name="linux", ostk_mode="external")
    errors = verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="linux",
        ostk_mode="bundle",
    )
    assert any("ostk" in err for err in errors)

    # External mode passes without ostk or ostk-download.json
    assert verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="linux",
        ostk_mode="external",
    ) == []

    # first-launch-download mode passes with valid ostk-download.json
    dl_bundle = _create_synthetic_bundle(
        tmp_path / "b2",
        platform_name="windows",
        ostk_mode="first-launch-download",
    )
    assert verify_mod.verify_bundle(
        bundle_dir=dl_bundle,
        platform_name="windows",
        ostk_mode="first-launch-download",
    ) == []

    # first-launch-download mode rejects http:// URL
    (dl_bundle / "assets" / "ostk-download.json").write_text(
        json.dumps({"url": "http://insecure.example.com/ostk", "sha256": "b" * 64}),
        encoding="utf-8",
    )
    errors = verify_mod.verify_bundle(
        bundle_dir=dl_bundle,
        platform_name="windows",
        ostk_mode="first-launch-download",
    )
    assert any("https://" in err for err in errors)


# ---------------------------------------------------------------------------
# Requirements filtering tests
# ---------------------------------------------------------------------------


def test_filter_requirements_excludes_pytest_and_vertex_by_default():
    sample = (
        "# Comment line\n"
        "\n"
        "fastapi==0.136.3\n"
        "uvicorn[standard]==0.49.0\n"
        "pytest==9.0.3\n"
        "pytest-asyncio==1.4.0\n"
        "pytest-cov==7.1.0\n"
        "google-cloud-aiplatform==1.156.0\n"
        "certifi>=2024.0.0\n"
    )
    default_reqs = assemble_mod.filter_requirements(sample, include_vertex=False)
    assert "fastapi==0.136.3" in default_reqs
    assert "uvicorn[standard]==0.49.0" in default_reqs
    assert "certifi>=2024.0.0" in default_reqs
    assert not any("pytest" in line for line in default_reqs)
    assert not any("google-cloud-aiplatform" in line for line in default_reqs)
    assert not any(line.strip().startswith("#") for line in default_reqs)

    with_vertex = assemble_mod.filter_requirements(sample, include_vertex=True)
    assert "google-cloud-aiplatform==1.156.0" in with_vertex
    assert not any("pytest" in line for line in with_vertex)


# ---------------------------------------------------------------------------
# Public-release gate tests
# ---------------------------------------------------------------------------


def test_public_release_gate_requires_redistribution_approval(tmp_path: Path):
    ostk_bin = tmp_path / "bin" / "ostk"
    ostk_bin.parent.mkdir(parents=True, exist_ok=True)
    ostk_bin.write_bytes(b"ostk-release-binary")
    ostk_bin.chmod(0o755)
    sha = hashlib.sha256(b"ostk-release-binary").hexdigest()

    errors = assemble_mod.check_public_release_gates(
        mode="public-release",
        ostk_mode="bundle",
        ostk_bin=str(ostk_bin),
        ostk_sha256=sha,
        ostk_download_url=None,
        env={},
    )
    assert any("YOUROS_OSTK_REDISTRIBUTION_APPROVED=1" in err for err in errors)


def test_public_release_gate_bundle_mode_checks_executable_and_sha256(tmp_path: Path):
    ostk_bin = tmp_path / "bin" / "ostk"
    ostk_bin.parent.mkdir(parents=True, exist_ok=True)
    ostk_bin.write_bytes(b"official-ostk-bytes")
    ostk_bin.chmod(0o755)
    good_sha = hashlib.sha256(b"official-ostk-bytes").hexdigest()
    bad_sha = "0" * 64
    approved = {"YOUROS_OSTK_REDISTRIBUTION_APPROVED": "1"}

    # Matching binary and SHA passes
    assert assemble_mod.check_public_release_gates(
        mode="public-release",
        ostk_mode="bundle",
        ostk_bin=str(ostk_bin),
        ostk_sha256=good_sha,
        ostk_download_url=None,
        env=approved,
    ) == []

    # Mismatched SHA fails
    errors = assemble_mod.check_public_release_gates(
        mode="public-release",
        ostk_mode="bundle",
        ostk_bin=str(ostk_bin),
        ostk_sha256=bad_sha,
        ostk_download_url=None,
        env=approved,
    )
    assert any("does not match" in err for err in errors)

    # Non-executable binary fails on POSIX
    if os.name != "nt":
        ostk_bin.chmod(stat.S_IRUSR | stat.S_IWUSR)
        errors = assemble_mod.check_public_release_gates(
            mode="public-release",
            ostk_mode="bundle",
            ostk_bin=str(ostk_bin),
            ostk_sha256=good_sha,
            ostk_download_url=None,
            env=approved,
        )
        assert any("not executable" in err for err in errors)


def test_public_release_gate_first_launch_download_mode():
    approved = {"YOUROS_OSTK_REDISTRIBUTION_APPROVED": "1"}

    # Valid https URL + 64-hex SHA passes
    assert assemble_mod.check_public_release_gates(
        mode="public-release",
        ostk_mode="first-launch-download",
        ostk_bin=None,
        ostk_sha256="f" * 64,
        ostk_download_url="https://downloads.example.com/ostk-linux",
        env=approved,
    ) == []

    # Non-https URL and short SHA fail
    errors = assemble_mod.check_public_release_gates(
        mode="public-release",
        ostk_mode="first-launch-download",
        ostk_bin=None,
        ostk_sha256="1234",
        ostk_download_url="http://downloads.example.com/ostk-linux",
        env=approved,
    )
    assert len(errors) == 2
    assert any("https://" in err for err in errors)
    assert any("64-character hex" in err for err in errors)


# ---------------------------------------------------------------------------
# End-to-end assembly + verification tests (reusing synthetic runtime)
# ---------------------------------------------------------------------------


def test_assemble_and_verify_windows_public_release_bundle_mode(tmp_path: Path):
    repo = _create_fake_git_repo(tmp_path)
    reuse = _create_reusable_runtime(tmp_path, "windows")
    ostk_bin = tmp_path / "ostk.exe"
    ostk_bin.write_bytes(b"windows-ostk-binary")
    ostk_bin.chmod(0o755)
    sha = hashlib.sha256(b"windows-ostk-binary").hexdigest()
    out_dir = tmp_path / "out-win"

    manifest_path = assemble_mod.assemble_bundle(
        repo_root=repo,
        platform_name="windows",
        out_dir=out_dir,
        version="0.9.1",
        mode="public-release",
        ostk_mode="bundle",
        ostk_bin=str(ostk_bin),
        ostk_sha256=sha,
        skip_frontend_build=True,
        reuse_runtime=str(reuse),
        env={"YOUROS_OSTK_REDISTRIBUTION_APPROVED": "1"},
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest == {
        "platform": "windows",
        "version": "0.9.1",
        "mode": "public-release",
        "ostk_mode": "bundle",
        "python_relpath": "runtime/python/python.exe",
    }

    # Tracked filtering and Windows-specific assets
    assert (out_dir / "api" / "main.py").is_file()
    assert not (out_dir / "api" / "tests").exists()
    assert not (out_dir / "api" / ".env.example").exists()
    assert not (out_dir / "api" / ".venv").exists()
    assert (out_dir / "assets" / "migrations" / "001_init.sql").is_file()
    assert (out_dir / "assets" / "scripts" / "youros_ctl.py").is_file()
    assert not (out_dir / "assets" / "ops").exists()
    assert not (out_dir / "runtime" / "site-packages" / "uvicorn" / "__pycache__").exists()
    assert (out_dir / "runtime" / "bin" / "ostk.exe").is_file()

    # Assembled bundle passes verify-desktop-bundle.py
    errors = verify_mod.verify_bundle(
        bundle_dir=out_dir,
        platform_name="windows",
        mode="public-release",
        ostk_mode="bundle",
        expected_version="0.9.1",
    )
    assert errors == []


def test_assemble_and_verify_linux_first_launch_download_mode(tmp_path: Path):
    repo = _create_fake_git_repo(tmp_path)
    reuse = _create_reusable_runtime(tmp_path, "linux")
    out_dir = tmp_path / "out-linux"
    dl_url = "https://releases.example.com/ostk/v1.2.3/ostk-linux-x64"
    dl_sha = "c" * 64

    assemble_mod.assemble_bundle(
        repo_root=repo,
        platform_name="linux",
        out_dir=out_dir,
        version="1.0.0",
        mode="public-release",
        ostk_mode="first-launch-download",
        ostk_download_url=dl_url,
        ostk_sha256=dl_sha,
        skip_frontend_build=True,
        reuse_runtime=str(reuse),
        env={"YOUROS_OSTK_REDISTRIBUTION_APPROVED": "1"},
    )

    assert not (out_dir / "assets" / "scripts" / "youros_ctl.py").exists()
    dl_json = json.loads((out_dir / "assets" / "ostk-download.json").read_text(encoding="utf-8"))
    assert dl_json["url"] == dl_url
    assert dl_json["sha256"] == dl_sha
    assert dl_json["platform"] == "linux"
    assert dl_json["version"] == "1.0.0"

    # CLI execution of verify-desktop-bundle.py exits 0
    proc = subprocess.run(
        [
            sys.executable,
            str(VERIFY_SCRIPT),
            "--bundle-dir",
            str(out_dir),
            "--platform",
            "linux",
            "--mode",
            "public-release",
            "--ostk-mode",
            "first-launch-download",
            "--expected-version",
            "1.0.0",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("mode", ["internal", "dev"])
def test_assemble_rejects_mismatched_ostk_sha256_in_non_public_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mode: str
):
    repo = _create_fake_git_repo(tmp_path)
    reuse = _create_reusable_runtime(tmp_path, "linux")
    ostk_bin = tmp_path / "bin" / "ostk"
    ostk_bin.parent.mkdir(parents=True, exist_ok=True)
    ostk_bin.write_bytes(b"internal-ostk-binary")
    ostk_bin.chmod(0o755)
    out_dir = tmp_path / f"out-{mode}-bad-sha"

    with pytest.raises(SystemExit) as exc_info:
        assemble_mod.assemble_bundle(
            repo_root=repo,
            platform_name="linux",
            out_dir=out_dir,
            version="0.9.1",
            mode=mode,
            ostk_mode="bundle",
            ostk_bin=str(ostk_bin),
            ostk_sha256="0" * 64,
            skip_frontend_build=True,
            reuse_runtime=str(reuse),
        )
    assert exc_info.value.code == 2
    captured = capsys.readouterr()
    assert "SHA-256 mismatch" in captured.err


def test_assemble_accepts_matching_ostk_sha256_in_internal_mode(tmp_path: Path):
    repo = _create_fake_git_repo(tmp_path)
    reuse = _create_reusable_runtime(tmp_path, "linux")
    ostk_bin = tmp_path / "bin" / "ostk"
    ostk_bin.parent.mkdir(parents=True, exist_ok=True)
    ostk_bin.write_bytes(b"internal-ostk-binary")
    ostk_bin.chmod(0o755)
    good_sha = hashlib.sha256(b"internal-ostk-binary").hexdigest()
    out_dir = tmp_path / "out-internal-good-sha"

    manifest_path = assemble_mod.assemble_bundle(
        repo_root=repo,
        platform_name="linux",
        out_dir=out_dir,
        version="0.9.1",
        mode="internal",
        ostk_mode="bundle",
        ostk_bin=str(ostk_bin),
        ostk_sha256=good_sha,
        skip_frontend_build=True,
        reuse_runtime=str(reuse),
    )
    assert manifest_path.is_file()
    assert (out_dir / "runtime" / "bin" / "ostk").is_file()


@pytest.mark.parametrize("platform_name", ["windows", "linux"])
def test_assemble_and_verify_with_approval_helper_and_tamper_detection(
    tmp_path: Path, platform_name: str
):
    repo = _create_fake_git_repo(tmp_path)
    reuse = _create_reusable_runtime(tmp_path, platform_name)
    helper_name = "youros-approval-helper.exe" if platform_name == "windows" else "youros-approval-helper"
    helper_src = tmp_path / helper_name
    helper_bytes = f"compiled-helper-{platform_name}".encode("utf-8")
    helper_src.write_bytes(helper_bytes)
    expected_sha = hashlib.sha256(helper_bytes).hexdigest()
    out_dir = tmp_path / f"out-{platform_name}-helper"

    manifest_path = assemble_mod.assemble_bundle(
        repo_root=repo,
        platform_name=platform_name,
        out_dir=out_dir,
        version="0.9.1",
        mode="internal",
        ostk_mode="external",
        approval_helper=str(helper_src),
        skip_frontend_build=True,
        reuse_runtime=str(reuse),
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_rel = f"runtime/bin/{helper_name}"
    assert manifest["approval_helper_relpath"] == expected_rel
    assert manifest["approval_helper_sha256"] == expected_sha
    bundled_helper = out_dir / expected_rel
    assert bundled_helper.is_file()

    # Matching digest passes verification.
    assert verify_mod.verify_bundle(
        bundle_dir=out_dir,
        platform_name=platform_name,
        mode="internal",
        ostk_mode="external",
        expected_version="0.9.1",
    ) == []

    # Tampered helper binary fails verification with SHA-256 mismatch.
    bundled_helper.write_bytes(b"tampered-helper-bytes")
    errors = verify_mod.verify_bundle(
        bundle_dir=out_dir,
        platform_name=platform_name,
        mode="internal",
        ostk_mode="external",
        expected_version="0.9.1",
    )
    assert any("Approval helper SHA-256 mismatch" in err for err in errors)

    # Missing helper binary fails verification.
    bundled_helper.unlink()
    missing_errors = verify_mod.verify_bundle(
        bundle_dir=out_dir,
        platform_name=platform_name,
        mode="internal",
        ostk_mode="external",
        expected_version="0.9.1",
    )
    assert any("Missing bundled approval helper" in err for err in missing_errors)


def test_verify_require_approval_helper_flag_and_publisher_manifest(tmp_path: Path):
    # Bundle without approval helper fails when --require-approval-helper is set.
    bundle = _create_synthetic_bundle(tmp_path, platform_name="windows", version="0.5.0")
    errors = verify_mod.verify_bundle(
        bundle_dir=bundle,
        platform_name="windows",
        mode="internal",
        ostk_mode="bundle",
        expected_version="0.5.0",
        require_approval_helper=True,
    )
    assert any("approval_helper_relpath" in err for err in errors)

    rc = verify_mod.main([
        "--bundle-dir",
        str(bundle),
        "--platform",
        "windows",
        "--mode",
        "internal",
        "--ostk-mode",
        "bundle",
        "--expected-version",
        "0.5.0",
        "--require-approval-helper",
    ])
    assert rc == 1

    # Assembling with --approval-helper and --approval-helper-publisher records publisher and passes.
    repo = _create_fake_git_repo(tmp_path)
    reuse = _create_reusable_runtime(tmp_path, "windows")
    helper_src = tmp_path / "youros-approval-helper.exe"
    helper_src.write_bytes(b"signed-windows-helper")
    out_dir = tmp_path / "out-win-publisher"

    manifest_path = assemble_mod.assemble_bundle(
        repo_root=repo,
        platform_name="windows",
        out_dir=out_dir,
        version="0.9.1",
        mode="internal",
        ostk_mode="external",
        approval_helper=str(helper_src),
        approval_helper_publisher="CN=yourOS Inc.",
        skip_frontend_build=True,
        reuse_runtime=str(reuse),
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["approval_helper_publisher"] == "CN=yourOS Inc."

    rc_ok = verify_mod.main([
        "--bundle-dir",
        str(out_dir),
        "--platform",
        "windows",
        "--mode",
        "internal",
        "--ostk-mode",
        "external",
        "--expected-version",
        "0.9.1",
        "--require-approval-helper",
    ])
    assert rc_ok == 0
