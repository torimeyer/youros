#!/usr/bin/env python3
"""Assemble a self-contained desktop runtime bundle for Windows or Linux.

Mirrors the macOS bundle layout and release gates in scripts/build-mac-app.sh
so Windows and Linux desktop builds ship the same backend code, read-only
assets, frontend dist, relocatable Python 3.13 runtime, and ostk wiring.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse


SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

VALID_PLATFORMS = ("windows", "linux")
VALID_MODES = ("dev", "internal", "public-release")
VALID_OSTK_MODES = ("bundle", "first-launch-download", "external")

# Tracked asset sources mirrored from scripts/build-mac-app.sh (lines 627-635).
# macOS-only launchd plist templates are intentionally omitted on Windows/Linux.
COMMON_ASSET_SOURCES: tuple[tuple[str, str], ...] = (
    ("agents", ""),
    ("api/migrations", "api/"),
    (".claude/hooks/lib/default-rules.json", ""),
    (".gemini/policies", ""),
    ("docs/primitives", ""),
    ("config/custom_verbs.jsonl", ""),
    ("youros-track.sh", ""),
    ("scripts/backend_watchdog.sh", ""),
    ("scripts/worktree-reaper.sh", ""),
)

WINDOWS_EXTRA_ASSET_SOURCES: tuple[tuple[str, str], ...] = (
    ("scripts/youros_ctl.py", ""),
)

EXECUTABLE_ASSET_RELPATHS: tuple[str, ...] = (
    "youros-track.sh",
    "scripts/backend_watchdog.sh",
    "scripts/worktree-reaper.sh",
)

EXCLUDED_API_PREFIXES: tuple[str, ...] = (
    "api/tests/",
    "api/.venv/",
    "api/.pytest_cache/",
)

EXCLUDED_API_EXACT: frozenset[str] = frozenset({
    "api/.env.example",
})

FORBIDDEN_APP_NAMES: frozenset[str] = frozenset({".env", ".ostk", ".coverage"})
FORBIDDEN_APP_SUFFIXES: tuple[str, ...] = (".key", ".crt", ".pem")
FORBIDDEN_RUNTIME_NAMES: frozenset[str] = frozenset({".env", ".ostk", ".coverage"})
FORBIDDEN_RUNTIME_SUFFIXES: tuple[str, ...] = (".key", ".crt", ".pem")
ALLOWED_RUNTIME_CERT_RELPATH = "runtime/site-packages/certifi/cacert.pem"


def python_relpath_for_platform(platform_name: str) -> str:
    """Return the relative path to the bundled Python 3.13 executable."""
    if platform_name == "windows":
        return "runtime/python/python.exe"
    return "runtime/python/bin/python3.13"


def ostk_relpath_for_platform(platform_name: str) -> str:
    """Return the relative path to the bundled ostk executable."""
    if platform_name == "windows":
        return "runtime/bin/ostk.exe"
    return "runtime/bin/ostk"


def approval_helper_relpath_for_platform(platform_name: str) -> str:
    """Return the relative path to the bundled OS approval helper executable."""
    if platform_name == "windows":
        return "runtime/bin/youros-approval-helper.exe"
    return "runtime/bin/youros-approval-helper"


def compute_sha256(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_executable_file(path: Path) -> bool:
    """Return True when path is an existing executable file."""
    if not path.is_file():
        return False
    if os.name == "nt":
        return True
    return os.access(path, os.X_OK)


def is_valid_https_url(url: str) -> bool:
    """Return True when url is a non-empty https:// URL with a host."""
    if not url or not url.startswith("https://"):
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.netloc)


def detect_default_version(repo_root: Path) -> str:
    """Read the version from app/package.json or fall back to 0.1.0."""
    pkg_json = repo_root / "app" / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
            candidate = str(data.get("version", "")).strip()
            if SEMVER_RE.match(candidate):
                return candidate
        except (OSError, ValueError):
            pass
    return "0.1.0"


def filter_requirements(requirements_text: str, *, include_vertex: bool = False) -> list[str]:
    """Filter api/requirements.txt for the bundled desktop runtime.

    Drops blank lines, comments, pytest packages, and google-cloud-aiplatform
    unless include_vertex is True.
    """
    filtered: list[str] = []
    for raw_line in requirements_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lower = stripped.lower()
        if lower.startswith("pytest"):
            continue
        if not include_vertex and "google-cloud-aiplatform" in lower:
            continue
        filtered.append(raw_line)
    return filtered


def check_public_release_gates(
    *,
    mode: str,
    ostk_mode: str,
    ostk_bin: str | None,
    ostk_sha256: str | None,
    ostk_download_url: str | None,
    env: dict[str, str] | None = None,
) -> list[str]:
    """Validate mandatory public-release gates. Returns a list of error messages."""
    if mode != "public-release":
        return []

    env_map = env if env is not None else dict(os.environ)
    errors: list[str] = []

    if env_map.get("YOUROS_OSTK_REDISTRIBUTION_APPROVED", "") != "1":
        errors.append(
            "Public release gate failed: set YOUROS_OSTK_REDISTRIBUTION_APPROVED=1 "
            "before building a public release."
        )

    if ostk_mode == "bundle":
        if not ostk_bin:
            errors.append(
                "Public release gate failed: --ostk-bin (or YOUROS_OSTK_BIN) must "
                "point to the official ostk binary in bundle mode."
            )
        else:
            bin_path = Path(ostk_bin)
            if not is_executable_file(bin_path):
                errors.append(
                    f"Public release gate failed: ostk binary is missing or not executable: {bin_path}"
                )
            elif not ostk_sha256 or not SHA256_RE.match(ostk_sha256):
                errors.append(
                    "Public release gate failed: --ostk-sha256 (or YOUROS_OSTK_SHA256) "
                    "must be a 64-character hex SHA-256 fingerprint in bundle mode."
                )
            else:
                actual_sha = compute_sha256(bin_path)
                if actual_sha.lower() != ostk_sha256.lower():
                    errors.append(
                        f"Public release gate failed: --ostk-sha256 does not match the "
                        f"SHA-256 fingerprint of {bin_path} (expected {ostk_sha256.lower()}, "
                        f"got {actual_sha.lower()})."
                    )

    if ostk_mode == "first-launch-download":
        if not is_valid_https_url(ostk_download_url or ""):
            errors.append(
                "Public release gate failed: --ostk-mode first-launch-download requires "
                "an https:// --ostk-download-url (or YOUROS_OSTK_DOWNLOAD_URL)."
            )
        if not ostk_sha256 or not SHA256_RE.match(ostk_sha256):
            errors.append(
                "Public release gate failed: --ostk-mode first-launch-download requires "
                "a 64-character hex --ostk-sha256 (or YOUROS_OSTK_SHA256)."
            )

    return errors


def check_ostk_sha256_pin(
    *,
    ostk_mode: str,
    ostk_bin: str | None,
    ostk_sha256: str | None,
) -> list[str]:
    """Verify --ostk-sha256 whenever it is provided, in any build mode."""
    if not ostk_sha256:
        return []

    errors: list[str] = []
    if not SHA256_RE.match(ostk_sha256):
        errors.append(
            "Invalid --ostk-sha256 (or YOUROS_OSTK_SHA256): "
            "must be a 64-character hex SHA-256 fingerprint."
        )
        return errors

    if ostk_bin:
        bin_path = Path(ostk_bin)
        if not is_executable_file(bin_path):
            errors.append(
                f"ostk binary verification failed: ostk binary is missing or not executable: {bin_path}"
            )
            return errors
        actual_sha = compute_sha256(bin_path)
        if actual_sha.lower() != ostk_sha256.lower():
            errors.append(
                f"ostk SHA-256 mismatch for {bin_path}: expected {ostk_sha256.lower()}, "
                f"got {actual_sha.lower()}."
            )

    return errors


def _remove_pycache_dirs(root: Path) -> None:
    """Remove all __pycache__ directories beneath root."""
    if not root.exists():
        return
    for dirpath, dirnames, _ in os.walk(root, topdown=True):
        if "__pycache__" in dirnames:
            shutil.rmtree(Path(dirpath) / "__pycache__", ignore_errors=True)
            dirnames.remove("__pycache__")


def _strip_python_tree(python_dir: Path) -> None:
    """Remove stdlib test suites, idlelib, turtledemo, ensurepip, bundled pip, share docs, and __pycache__."""
    candidates = [
        python_dir / "lib" / "python3.13" / "test",
        python_dir / "lib" / "python3.13" / "idlelib",
        python_dir / "lib" / "python3.13" / "turtledemo",
        python_dir / "lib" / "python3.13" / "ensurepip",
        python_dir / "lib" / "python3.13" / "site-packages" / "pip",
        python_dir / "Lib" / "test",
        python_dir / "Lib" / "idlelib",
        python_dir / "Lib" / "turtledemo",
        python_dir / "Lib" / "ensurepip",
        python_dir / "Lib" / "site-packages" / "pip",
        python_dir / "share",
    ]
    for target in candidates:
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    # Remove any pip-*.dist-info metadata directories left next to stripped pip.
    for sp in (
        python_dir / "lib" / "python3.13" / "site-packages",
        python_dir / "Lib" / "site-packages",
    ):
        if sp.is_dir():
            for dist_info in sp.glob("pip-*.dist-info"):
                shutil.rmtree(dist_info, ignore_errors=True)
    _remove_pycache_dirs(python_dir)


def _resolve_reuse_runtime(reuse_path: Path, platform_name: str) -> Path | None:
    """Find a reusable runtime directory containing python and site-packages."""
    py_sub = Path("python/python.exe") if platform_name == "windows" else Path("python/bin/python3.13")
    candidates = [
        reuse_path,
        reuse_path / "runtime",
        reuse_path / "Contents" / "Resources" / "runtime",
    ]
    for cand in candidates:
        if (cand / py_sub).is_file() and (cand / "site-packages").is_dir():
            return cand
    return None


def _provision_python_runtime(
    *,
    repo_root: Path,
    runtime_dir: Path,
    platform_name: str,
    reuse_runtime: str | None,
    include_vertex: bool,
) -> None:
    """Populate runtime/python and runtime/site-packages."""
    python_dst = runtime_dir / "python"
    site_packages_dst = runtime_dir / "site-packages"

    if reuse_runtime:
        resolved = _resolve_reuse_runtime(Path(reuse_runtime), platform_name)
        if resolved is None:
            expected_py = "python/python.exe" if platform_name == "windows" else "python/bin/python3.13"
            raise RuntimeError(
                f"--reuse-runtime '{reuse_runtime}' does not contain {expected_py} and site-packages."
            )
        print(f"  Reusing runtime from: {resolved}")
        shutil.copytree(resolved / "python", python_dst, symlinks=(os.name != "nt"))
        shutil.copytree(resolved / "site-packages", site_packages_dst, symlinks=(os.name != "nt"))
        _remove_pycache_dirs(python_dst)
        _remove_pycache_dirs(site_packages_dst)
        return

    uv_bin = shutil.which("uv")
    if not uv_bin:
        raise RuntimeError(
            "'uv' is required to provision the standalone relocatable Python 3.13 runtime."
        )

    find_res = subprocess.run(
        [uv_bin, "python", "find", "--managed-python", "3.13"],
        capture_output=True,
        text=True,
        check=False,
    )
    managed_py = find_res.stdout.strip() if find_res.returncode == 0 else ""
    if not managed_py:
        subprocess.run([uv_bin, "python", "install", "3.13"], check=True)
        find_res = subprocess.run(
            [uv_bin, "python", "find", "--managed-python", "3.13"],
            capture_output=True,
            text=True,
            check=True,
        )
        managed_py = find_res.stdout.strip()

    managed_py_real = Path(os.path.realpath(managed_py))
    if managed_py_real.parent.name.lower() in ("bin", "scripts"):
        py_home = managed_py_real.parent.parent
    else:
        py_home = managed_py_real.parent

    shutil.copytree(py_home, python_dst, symlinks=(os.name != "nt"))
    _strip_python_tree(python_dst)

    req_source = repo_root / "api" / "requirements.txt"
    if not req_source.is_file():
        raise RuntimeError(f"Missing requirements file: {req_source}")

    filtered_lines = filter_requirements(
        req_source.read_text(encoding="utf-8"),
        include_vertex=include_vertex,
    )

    bundled_py = runtime_dir.parent / python_relpath_for_platform(platform_name)
    if not bundled_py.is_file():
        # Fall back to whatever python3.13 / python.exe exists in python_dst
        alt = python_dst / ("python.exe" if platform_name == "windows" else "bin/python3.13")
        if alt.is_file():
            bundled_py = alt

    site_packages_dst.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix="-requirements-runtime.txt",
        delete=False,
    ) as tmp_req:
        tmp_req.write("\n".join(filtered_lines) + "\n")
        tmp_req_path = Path(tmp_req.name)

    try:
        subprocess.run(
            [
                uv_bin,
                "pip",
                "install",
                "--python",
                str(bundled_py),
                "--target",
                str(site_packages_dst),
                "--no-compile",
                "-r",
                str(tmp_req_path),
            ],
            check=True,
        )
    finally:
        tmp_req_path.unlink(missing_ok=True)

    _remove_pycache_dirs(python_dst)
    _remove_pycache_dirs(site_packages_dst)


def _git_ls_files(repo_root: Path, pathspec: str) -> list[str]:
    """Return git-tracked file paths (POSIX style) matching pathspec."""
    res = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z", "--", pathspec],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        return []
    raw = res.stdout.decode("utf-8", errors="surrogateescape")
    return [entry for entry in raw.split("\0") if entry]


def _copy_tracked_api(repo_root: Path, out_dir: Path) -> int:
    """Copy git-tracked api/ files while excluding tests, venv, caches, and .env.example."""
    copied = 0
    for relpath in _git_ls_files(repo_root, "api"):
        if relpath in EXCLUDED_API_EXACT:
            continue
        if any(relpath.startswith(prefix) for prefix in EXCLUDED_API_PREFIXES):
            continue
        if "/__pycache__/" in relpath:
            continue
        src = repo_root / relpath
        if not src.is_file():
            continue
        dst = out_dir / relpath
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    return copied


def _copy_tracked_assets(repo_root: Path, assets_dir: Path, platform_name: str) -> int:
    """Copy tracked read-only assets mirroring scripts/build-mac-app.sh."""
    sources = list(COMMON_ASSET_SOURCES)
    if platform_name == "windows":
        sources.extend(WINDOWS_EXTRA_ASSET_SOURCES)

    copied = 0
    for pathspec, strip_prefix in sources:
        for relpath in _git_ls_files(repo_root, pathspec):
            src = repo_root / relpath
            if not src.is_file():
                continue
            sub = relpath[len(strip_prefix):] if strip_prefix and relpath.startswith(strip_prefix) else relpath
            dst = assets_dir / sub
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1

    if os.name != "nt":
        for rel in EXECUTABLE_ASSET_RELPATHS:
            target = assets_dir / rel
            if target.is_file():
                target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    return copied


def _install_ostk_asset_or_binary(
    *,
    out_dir: Path,
    platform_name: str,
    mode: str,
    ostk_mode: str,
    ostk_bin: str | None,
    ostk_sha256: str | None,
    ostk_download_url: str | None,
    version: str,
) -> None:
    """Place bundled ostk binary or write assets/ostk-download.json."""
    if ostk_mode == "bundle":
        candidates: list[Path] = []
        if ostk_bin:
            candidates.append(Path(ostk_bin))
        if mode != "public-release":
            which_ostk = shutil.which("ostk")
            if which_ostk:
                candidates.append(Path(which_ostk))
            exe_name = "ostk.exe" if platform_name == "windows" else "ostk"
            candidates.append(Path.home() / ".local" / "bin" / exe_name)
            if platform_name == "linux":
                candidates.append(Path("/usr/local/bin/ostk"))

        found: Path | None = None
        for cand in candidates:
            if is_executable_file(cand):
                found = cand
                break

        if found is not None:
            if ostk_sha256:
                actual_sha = compute_sha256(found)
                if actual_sha.lower() != ostk_sha256.lower():
                    print(
                        f"ostk SHA-256 mismatch for {found}: expected {ostk_sha256.lower()}, "
                        f"got {actual_sha.lower()}.",
                        file=sys.stderr,
                    )
                    raise SystemExit(2)
            dst = out_dir / ostk_relpath_for_platform(platform_name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(found, dst)
            if os.name != "nt":
                dst.chmod(0o755)
            print(f"  Bundled ostk binary into {ostk_relpath_for_platform(platform_name)}")
        elif mode == "public-release" or ostk_sha256:
            print(
                f"ERROR: ostk binary not found to verify against --ostk-sha256 in {mode} build.",
                file=sys.stderr,
            )
            raise SystemExit(2)
        else:
            print(
                f"  Warning: ostk binary not found on host; skipping bundled ostk for {mode} build.",
                file=sys.stderr,
            )

    elif ostk_mode == "first-launch-download":
        if ostk_download_url or ostk_sha256:
            payload = {
                "url": ostk_download_url or "",
                "sha256": (ostk_sha256 or "").lower(),
                "platform": platform_name,
                "version": version,
            }
            dl_file = out_dir / "assets" / "ostk-download.json"
            dl_file.parent.mkdir(parents=True, exist_ok=True)
            dl_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _find_forbidden_bundle_files(out_dir: Path) -> list[str]:
    """Mirror the secret-file hygiene gate from scripts/build-mac-app.sh."""
    violations: list[str] = []
    for section in ("api", "assets", "dist"):
        base = out_dir / section
        if not base.exists():
            continue
        for root, dirnames, filenames in os.walk(base):
            root_path = Path(root)
            for name in list(dirnames) + list(filenames):
                if (
                    name in FORBIDDEN_APP_NAMES
                    or name.startswith(".env.")
                    or name.endswith(FORBIDDEN_APP_SUFFIXES)
                ):
                    violations.append((root_path / name).relative_to(out_dir).as_posix())

    runtime_base = out_dir / "runtime"
    if runtime_base.exists():
        for root, dirnames, filenames in os.walk(runtime_base):
            root_path = Path(root)
            for name in list(dirnames) + list(filenames):
                rel = (root_path / name).relative_to(out_dir).as_posix()
                if rel == ALLOWED_RUNTIME_CERT_RELPATH:
                    continue
                if (
                    name in FORBIDDEN_RUNTIME_NAMES
                    or name.startswith(".env.")
                    or name.endswith(FORBIDDEN_RUNTIME_SUFFIXES)
                ):
                    violations.append(rel)

    return sorted(violations)


def _install_approval_helper(
    *,
    out_dir: Path,
    platform_name: str,
    approval_helper: str | None,
) -> tuple[str, str] | None:
    """Copy the compiled OS approval helper into runtime/bin and return (relpath, sha256)."""
    if not approval_helper:
        return None
    src = Path(approval_helper)
    if not src.is_file():
        raise RuntimeError(f"Approval helper binary was not found: {src}")
    relpath = approval_helper_relpath_for_platform(platform_name)
    dst = out_dir / relpath
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    if os.name != "nt":
        dst.chmod(0o755)
    sha256_hex = compute_sha256(dst)
    print(f"  Bundled approval helper into {relpath} (sha256={sha256_hex})")
    return relpath, sha256_hex


def assemble_bundle(
    *,
    repo_root: Path,
    platform_name: str,
    out_dir: Path,
    version: str,
    mode: str = "internal",
    ostk_mode: str = "bundle",
    ostk_bin: str | None = None,
    ostk_sha256: str | None = None,
    ostk_download_url: str | None = None,
    approval_helper: str | None = None,
    approval_helper_publisher: str | None = None,
    skip_frontend_build: bool = False,
    reuse_runtime: str | None = None,
    include_vertex: bool = False,
    env: dict[str, str] | None = None,
) -> Path:
    """Assemble the desktop runtime bundle into out_dir and return the manifest path."""
    if platform_name not in VALID_PLATFORMS:
        raise ValueError(f"Invalid --platform '{platform_name}'. Expected one of: {', '.join(VALID_PLATFORMS)}.")
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid --mode '{mode}'. Expected one of: {', '.join(VALID_MODES)}.")
    if ostk_mode not in VALID_OSTK_MODES:
        raise ValueError(f"Invalid --ostk-mode '{ostk_mode}'. Expected one of: {', '.join(VALID_OSTK_MODES)}.")
    if not SEMVER_RE.match(version):
        raise ValueError(f"Invalid --version '{version}'. Expected a semantic version like 0.2.0.")

    gate_errors = check_public_release_gates(
        mode=mode,
        ostk_mode=ostk_mode,
        ostk_bin=ostk_bin,
        ostk_sha256=ostk_sha256,
        ostk_download_url=ostk_download_url,
        env=env,
    )
    if mode != "public-release":
        gate_errors.extend(
            check_ostk_sha256_pin(
                ostk_mode=ostk_mode,
                ostk_bin=ostk_bin,
                ostk_sha256=ostk_sha256,
            )
        )
    if gate_errors:
        for err in gate_errors:
            print(err, file=sys.stderr)
        raise SystemExit(2)

    if not skip_frontend_build:
        print("[1/5] Building frontend bundle (app/dist)...")
        npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
        subprocess.run([npm_cmd, "run", "build"], cwd=str(repo_root / "app"), check=True)
    else:
        print("[1/5] Skipping frontend build (--skip-frontend-build).")

    dist_src = repo_root / "app" / "dist"
    if not (dist_src / "index.html").is_file():
        raise RuntimeError(f"Missing built frontend at {dist_src / 'index.html'}.")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir = out_dir / "runtime"
    (runtime_dir / "bin").mkdir(parents=True, exist_ok=True)
    (out_dir / "api").mkdir(parents=True, exist_ok=True)
    (out_dir / "assets").mkdir(parents=True, exist_ok=True)

    print("[2/5] Assembling standalone Python 3.13 runtime and site-packages...")
    _provision_python_runtime(
        repo_root=repo_root,
        runtime_dir=runtime_dir,
        platform_name=platform_name,
        reuse_runtime=reuse_runtime,
        include_vertex=include_vertex,
    )

    _install_ostk_asset_or_binary(
        out_dir=out_dir,
        platform_name=platform_name,
        mode=mode,
        ostk_mode=ostk_mode,
        ostk_bin=ostk_bin,
        ostk_sha256=ostk_sha256,
        ostk_download_url=ostk_download_url,
        version=version,
    )

    helper_info = _install_approval_helper(
        out_dir=out_dir,
        platform_name=platform_name,
        approval_helper=approval_helper,
    )

    print("[3/5] Copying git-tracked backend source, read-only assets, and frontend dist...")
    _copy_tracked_api(repo_root, out_dir)
    _copy_tracked_assets(repo_root, out_dir / "assets", platform_name)
    shutil.copytree(dist_src, out_dir / "dist", dirs_exist_ok=True)
    (out_dir / "assets" / "VERSION").write_text(f"{version}\n", encoding="utf-8")

    print("[4/5] Running secret and hygiene gate...")
    violations = _find_forbidden_bundle_files(out_dir)
    if violations:
        msg = "Forbidden secret, certificate, or local state files found inside bundle:\n  " + "\n  ".join(violations)
        raise RuntimeError(msg)

    print("[5/5] Writing bundle-manifest.json...")
    manifest = {
        "platform": platform_name,
        "version": version,
        "mode": mode,
        "ostk_mode": ostk_mode,
        "python_relpath": python_relpath_for_platform(platform_name),
    }
    if helper_info is not None:
        manifest["approval_helper_relpath"] = helper_info[0]
        manifest["approval_helper_sha256"] = helper_info[1]
    if approval_helper_publisher is not None and approval_helper_publisher.strip():
        manifest["approval_helper_publisher"] = approval_helper_publisher.strip()
    manifest_path = out_dir / "bundle-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Assemble a standalone yourOS desktop runtime bundle for Windows or Linux."
    )
    parser.add_argument("--platform", required=True, choices=VALID_PLATFORMS)
    parser.add_argument("--out", required=True, help="Output directory for the assembled bundle.")
    parser.add_argument("--version", default=None, help="Semantic version (defaults to app/package.json).")
    parser.add_argument("--mode", default="internal", choices=VALID_MODES)
    parser.add_argument("--ostk-mode", default="bundle", choices=VALID_OSTK_MODES)
    parser.add_argument("--ostk-bin", default=os.environ.get("YOUROS_OSTK_BIN"))
    parser.add_argument("--ostk-sha256", default=os.environ.get("YOUROS_OSTK_SHA256"))
    parser.add_argument("--ostk-download-url", default=os.environ.get("YOUROS_OSTK_DOWNLOAD_URL"))
    parser.add_argument(
        "--approval-helper",
        default=None,
        help="Optional path to compiled youros-approval-helper binary to bundle into runtime/bin.",
    )
    parser.add_argument(
        "--approval-helper-publisher",
        default=None,
        help="Optional expected Authenticode publisher subject for the bundled approval helper.",
    )
    parser.add_argument("--skip-frontend-build", action="store_true")
    parser.add_argument("--reuse-runtime", default=None)
    parser.add_argument("--with-vertex", action="store_true")
    parser.add_argument("--repo-root", default=None, help="Override repository root path.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = Path(args.repo_root).resolve() if args.repo_root else Path(__file__).resolve().parent.parent
    version = args.version or detect_default_version(repo_root)

    try:
        manifest_path = assemble_bundle(
            repo_root=repo_root,
            platform_name=args.platform,
            out_dir=Path(args.out).resolve(),
            version=version,
            mode=args.mode,
            ostk_mode=args.ostk_mode,
            ostk_bin=args.ostk_bin,
            ostk_sha256=args.ostk_sha256,
            ostk_download_url=args.ostk_download_url,
            approval_helper=args.approval_helper,
            approval_helper_publisher=args.approval_helper_publisher,
            skip_frontend_build=args.skip_frontend_build,
            reuse_runtime=args.reuse_runtime,
            include_vertex=args.with_vertex,
        )
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Bundle assembled successfully: {manifest_path.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
