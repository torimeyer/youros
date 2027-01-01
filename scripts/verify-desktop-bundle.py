#!/usr/bin/env python3
"""Static verification for assembled Windows and Linux desktop bundles.

Never launches any binary inside the bundle. Checks required runtime and app
files, version parity, ostk mode requirements, secret-file hygiene, and
hardcoded personal home directory paths.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse


VALID_PLATFORMS = ("windows", "linux")
VALID_MODES = ("dev", "internal", "public-release")
VALID_OSTK_MODES = ("bundle", "first-launch-download", "external")

SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
PERSONAL_HOME_RE = re.compile(
    r"(?:/Users/|/home/|C:\\Users\\|C:/Users/)([A-Za-z0-9._-]+)(?:/|\\)"
)

# Generic documentation and test placeholder usernames that are safe in docs or comments.
ALLOWED_PLACEHOLDER_USERS: frozenset[str] = frozenset({
    "alice",
    "bob",
    "alex",
    "example",
    "user",
    "you",
    "me",
    "test",
    "username",
    "yourname",
    "shared",
    "runner",
    "runneradmin",
    "...",
})

FORBIDDEN_APP_NAMES: frozenset[str] = frozenset({".env", ".ostk", ".coverage"})
FORBIDDEN_APP_SUFFIXES: tuple[str, ...] = (".key", ".crt", ".pem")

FORBIDDEN_RUNTIME_NAMES: frozenset[str] = frozenset({".env", ".ostk", ".coverage"})
FORBIDDEN_RUNTIME_SUFFIXES: tuple[str, ...] = (".key", ".crt", ".pem")

BINARY_EXTENSIONS: frozenset[str] = frozenset({
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".webp",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".pyc",
    ".pyo",
    ".so",
    ".dll",
    ".exe",
    ".dylib",
    ".wasm",
})


def _is_allowed_runtime_cert(rel_posix: str) -> bool:
    """Explicitly allow only runtime/site-packages/certifi/cacert.pem."""
    return rel_posix == "runtime/site-packages/certifi/cacert.pem"


def _is_valid_https_url(url: str) -> bool:
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.netloc)


def _compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_probably_binary(path: Path) -> bool:
    if path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    try:
        with path.open("rb") as handle:
            sample = handle.read(8192)
    except OSError:
        return True
    return b"\x00" in sample


def _check_required_files(
    *,
    bundle_dir: Path,
    platform_name: str,
    ostk_mode: str,
    expected_version: str | None,
    require_approval_helper: bool = False,
) -> list[str]:
    errors: list[str] = []

    python_rel = "runtime/python/python.exe" if platform_name == "windows" else "runtime/python/bin/python3.13"
    required_files = [
        python_rel,
        "api/main.py",
        "dist/index.html",
        "assets/VERSION",
    ]
    required_paths = [
        "runtime/site-packages/uvicorn",
        "assets/migrations",
    ]

    for rel in required_files:
        if not (bundle_dir / rel).is_file():
            errors.append(f"Missing required bundle file: {rel}")

    for rel in required_paths:
        if not (bundle_dir / rel).exists():
            errors.append(f"Missing required bundle directory or module: {rel}")

    version_path = bundle_dir / "assets" / "VERSION"
    if version_path.is_file():
        actual_version = version_path.read_text(encoding="utf-8").strip()
        if not actual_version:
            errors.append("assets/VERSION is empty.")
        elif expected_version and actual_version != expected_version:
            errors.append(
                f"Version mismatch: assets/VERSION says '{actual_version}', "
                f"expected '{expected_version}'."
            )

    manifest_path = bundle_dir / "bundle-manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"bundle-manifest.json is not valid JSON: {exc}")
        else:
            if manifest.get("platform") and manifest.get("platform") != platform_name:
                errors.append(
                    f"bundle-manifest.json platform is '{manifest.get('platform')}', "
                    f"expected '{platform_name}'."
                )
            if expected_version and manifest.get("version") and manifest.get("version") != expected_version:
                errors.append(
                    f"bundle-manifest.json version is '{manifest.get('version')}', "
                    f"expected '{expected_version}'."
                )

            helper_rel = manifest.get("approval_helper_relpath")
            helper_sha = manifest.get("approval_helper_sha256")
            if require_approval_helper and helper_rel is None and helper_sha is None:
                errors.append(
                    "bundle-manifest.json is missing required approval_helper_relpath and "
                    "approval_helper_sha256."
                )
            if (
                require_approval_helper
                and platform_name == "windows"
                and manifest.get("mode") == "public-release"
            ):
                pub = manifest.get("approval_helper_publisher")
                if not isinstance(pub, str) or not pub.strip():
                    errors.append(
                        "bundle-manifest.json must include non-empty approval_helper_publisher "
                        "for Windows public-release builds."
                    )
            if helper_rel is not None or helper_sha is not None:
                if not isinstance(helper_rel, str) or not helper_rel.strip():
                    errors.append(
                        "bundle-manifest.json approval_helper_relpath must be a non-empty string."
                    )
                if not isinstance(helper_sha, str) or not SHA256_RE.match(helper_sha):
                    errors.append(
                        "bundle-manifest.json approval_helper_sha256 must be a 64-character hex SHA-256."
                    )
                if (
                    isinstance(helper_rel, str)
                    and helper_rel.strip()
                    and isinstance(helper_sha, str)
                    and SHA256_RE.match(helper_sha)
                ):
                    bundle_root_resolved = bundle_dir.resolve()
                    helper_path = (bundle_dir / helper_rel).resolve()
                    try:
                        helper_path.relative_to(bundle_root_resolved)
                    except ValueError:
                        errors.append(
                            f"bundle-manifest.json approval_helper_relpath escapes bundle root: {helper_rel}"
                        )
                    else:
                        if not helper_path.is_file():
                            errors.append(
                                f"Missing bundled approval helper listed in bundle-manifest.json: {helper_rel}"
                            )
                        else:
                            actual_sha = _compute_sha256(helper_path)
                            if actual_sha.lower() != helper_sha.lower():
                                errors.append(
                                    f"Approval helper SHA-256 mismatch for {helper_rel}: "
                                    f"expected {helper_sha.lower()}, got {actual_sha.lower()}."
                                )
    elif require_approval_helper:
        errors.append(
            "Missing required bundle-manifest.json for approval helper verification."
        )

    if ostk_mode == "bundle":
        ostk_rel = "runtime/bin/ostk.exe" if platform_name == "windows" else "runtime/bin/ostk"
        if not (bundle_dir / ostk_rel).is_file():
            errors.append(f"Missing required ostk binary for bundle mode: {ostk_rel}")
    elif ostk_mode == "first-launch-download":
        dl_path = bundle_dir / "assets" / "ostk-download.json"
        if not dl_path.is_file():
            errors.append(
                "Missing required assets/ostk-download.json for first-launch-download mode."
            )
        else:
            try:
                dl_data = json.loads(dl_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                errors.append(f"assets/ostk-download.json is not valid JSON: {exc}")
            else:
                if not _is_valid_https_url(dl_data.get("url", "")):
                    errors.append(
                        "assets/ostk-download.json must contain a valid https:// 'url'."
                    )
                sha_val = str(dl_data.get("sha256", ""))
                if not SHA256_RE.match(sha_val):
                    errors.append(
                        "assets/ostk-download.json must contain a 64-character hex 'sha256'."
                    )

    return errors


def _check_secret_hygiene(bundle_dir: Path) -> list[str]:
    errors: list[str] = []

    for section in ("api", "assets", "dist"):
        base = bundle_dir / section
        if not base.exists():
            continue
        for root, dirnames, filenames in os.walk(base):
            root_path = Path(root)
            for name in sorted(list(dirnames) + list(filenames)):
                if (
                    name in FORBIDDEN_APP_NAMES
                    or name.startswith(".env.")
                    or name.endswith(FORBIDDEN_APP_SUFFIXES)
                ):
                    rel = (root_path / name).relative_to(bundle_dir).as_posix()
                    errors.append(f"Forbidden secret, certificate, or state file in bundle: {rel}")

    runtime_base = bundle_dir / "runtime"
    if runtime_base.exists():
        for root, dirnames, filenames in os.walk(runtime_base):
            root_path = Path(root)
            for name in sorted(list(dirnames) + list(filenames)):
                rel = (root_path / name).relative_to(bundle_dir).as_posix()
                if _is_allowed_runtime_cert(rel):
                    continue
                if (
                    name in FORBIDDEN_RUNTIME_NAMES
                    or name.startswith(".env.")
                    or name.endswith(FORBIDDEN_RUNTIME_SUFFIXES)
                ):
                    errors.append(f"Forbidden secret or local state file in runtime: {rel}")

    return errors


def _check_personal_paths(bundle_dir: Path) -> list[str]:
    errors: list[str] = []
    for section in ("api", "assets", "dist"):
        base = bundle_dir / section
        if not base.exists():
            continue
        for root, _, filenames in os.walk(base):
            root_path = Path(root)
            for filename in sorted(filenames):
                file_path = root_path / filename
                if not file_path.is_file() or _is_probably_binary(file_path):
                    continue
                try:
                    text = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                rel = file_path.relative_to(bundle_dir).as_posix()
                for line_no, line in enumerate(text.splitlines(), start=1):
                    for match in PERSONAL_HOME_RE.finditer(line):
                        username = match.group(1)
                        if username.lower() in ALLOWED_PLACEHOLDER_USERS:
                            continue
                        errors.append(
                            f"Hardcoded personal path found in {rel}:{line_no} ({match.group(0)})"
                        )
    return errors


def verify_bundle(
    *,
    bundle_dir: Path,
    platform_name: str,
    mode: str = "internal",
    ostk_mode: str = "bundle",
    expected_version: str | None = None,
    require_approval_helper: bool = False,
) -> list[str]:
    """Run all static bundle checks and return a list of plain-English errors."""
    if not bundle_dir.is_dir():
        return [f"Bundle directory does not exist: {bundle_dir}"]

    errors: list[str] = []
    errors.extend(
        _check_required_files(
            bundle_dir=bundle_dir,
            platform_name=platform_name,
            ostk_mode=ostk_mode,
            expected_version=expected_version,
            require_approval_helper=require_approval_helper,
        )
    )
    errors.extend(_check_secret_hygiene(bundle_dir))
    errors.extend(_check_personal_paths(bundle_dir))
    return errors


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify an assembled yourOS Windows or Linux desktop bundle."
    )
    parser.add_argument("--bundle-dir", required=True, help="Path to the assembled bundle directory.")
    parser.add_argument("--platform", required=True, choices=VALID_PLATFORMS)
    parser.add_argument("--mode", default="internal", choices=VALID_MODES)
    parser.add_argument("--ostk-mode", default="bundle", choices=VALID_OSTK_MODES)
    parser.add_argument("--expected-version", default=None, help="Expected semantic version in assets/VERSION.")
    parser.add_argument(
        "--require-approval-helper",
        action="store_true",
        help="Fail verification if bundle-manifest.json omits approval_helper_relpath or approval_helper_sha256.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    bundle_dir = Path(args.bundle_dir).resolve()
    errors = verify_bundle(
        bundle_dir=bundle_dir,
        platform_name=args.platform,
        mode=args.mode,
        ostk_mode=args.ostk_mode,
        expected_version=args.expected_version,
        require_approval_helper=args.require_approval_helper,
    )
    if errors:
        print(
            f"Desktop bundle verification FAILED ({args.platform}, mode={args.mode}, "
            f"ostk-mode={args.ostk_mode}):",
            file=sys.stderr,
        )
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"Desktop bundle verification PASSED ({args.platform}, mode={args.mode}, "
        f"ostk-mode={args.ostk_mode}): {bundle_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
