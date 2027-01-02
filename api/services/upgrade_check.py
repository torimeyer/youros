"""Upgrade check service.

Checks whether myOS or ostk have newer versions available.
Results are cached in ~/.youros/upgrade_cache.json for 1 hour to avoid
hammering GitHub on every page load.
"""

from __future__ import annotations

from services.platform_helpers import is_windows

import asyncio
import hashlib
import io
import json
import os
import platform
import plistlib
import re
import signal
import subprocess
import tarfile
import tempfile
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import httpx

from config import PROJECT_ROOT
from services import app_paths, engine_ownership
from services.atomic_io import atomic_write_json
from services.process_control import find_pids_matching, kill_process_tree_sync
from services.youros_paths import youros_home

MYOS_DIR = youros_home()
UPGRADE_CACHE_FILE = MYOS_DIR / "upgrade_cache.json"
CACHE_TTL_SECONDS = 3600  # 1 hour

OSTK_REPO = "os-tack/ostk.ai"
YOUROS_REPO = os.environ.get("YOUROS_REPO", "torimeyer/youros")

_MANAGED_INSTALL_METHODS = frozenset({"homebrew", "apt", "winget", "scoop", "chocolatey"})
_DESKTOP_INSTALL_METHODS = frozenset({"mac_app", "windows_app", "linux_app", "deb"})
_SEMVER_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?$")


def _get_youros_repo() -> str:
    """Resolve the GitHub owner/repo slug for yourOS releases."""
    env_repo = os.environ.get("YOUROS_REPO", "").strip()
    if env_repo:
        return env_repo
    return YOUROS_REPO or "torimeyer/youros"


def _now_iso() -> str:
    """Return the current UTC timestamp in ISO 8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _normalize_semver(raw: Optional[str]) -> str:
    """Strip an optional leading 'v' and return the version if valid semver, else ''."""
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip().lstrip("vV")
    if not cleaned or not _SEMVER_RE.match(cleaned):
        return ""
    return cleaned


def _semver_tuple(version: str) -> tuple[int, ...]:
    """Convert a semver string like '2.4.0' to a comparable tuple."""
    cleaned = (version or "").strip().lstrip("vV")
    if not cleaned:
        return (0, 0, 0)
    parts = re.split(r"[.\-]", cleaned)
    result = []
    for p in parts[:3]:
        try:
            result.append(int(p))
        except ValueError:
            break
    while len(result) < 3:
        result.append(0)
    return tuple(result)


def _detect_install_mode() -> str:
    """Detect how yourOS is installed: managed, desktop, git, or unknown."""
    install_method = os.environ.get("YOUROS_INSTALL_METHOD", "").strip().lower()
    if install_method in _MANAGED_INSTALL_METHODS:
        return "managed"

    if (
        app_paths.is_bundled_app()
        or (PROJECT_ROOT.parent / "Info.plist").is_file()
        or install_method in _DESKTOP_INSTALL_METHODS
    ):
        return "desktop"

    try:
        res = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip().lower() == "true":
            return "git"
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass

    return "unknown"


def _detect_desktop_version() -> str:
    """Detect the installed desktop app semver version, or '' if missing/malformed.

    Priority order:
    1. YOUROS_APP_VERSION environment variable
    2. PROJECT_ROOT / bundle-manifest.json (version or app_version)
    3. assets/VERSION and engine_ownership._detect_version()
    4. PROJECT_ROOT.parent / Info.plist (CFBundleShortVersionString)
    5. PROJECT_ROOT / app / package.json (version)
    """
    env_ver = _normalize_semver(os.environ.get("YOUROS_APP_VERSION"))
    if env_ver:
        return env_ver

    manifest_path = PROJECT_ROOT / "bundle-manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(manifest, dict):
                manifest_ver = _normalize_semver(
                    manifest.get("version") or manifest.get("app_version")
                )
                if manifest_ver:
                    return manifest_ver
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    local_version_file = PROJECT_ROOT / "assets" / "VERSION"
    if local_version_file.is_file():
        try:
            lines = local_version_file.read_text(encoding="utf-8").strip().splitlines()
            if lines:
                file_ver = _normalize_semver(lines[0])
                if file_ver:
                    return file_ver
        except (OSError, IndexError):
            pass

    assets_env = os.environ.get("YOUROS_APP_ASSETS_DIR", "").strip()
    version_env = os.environ.get("YOUROS_VERSION", "").strip()
    if assets_env or version_env or PROJECT_ROOT == app_paths._REPO_ROOT:
        try:
            detected = engine_ownership._detect_version()
            if detected and detected != "0.1.0":
                norm = _normalize_semver(detected)
                if norm:
                    return norm
        except Exception:
            pass

    info_plist = PROJECT_ROOT.parent / "Info.plist"
    if info_plist.is_file():
        try:
            with info_plist.open("rb") as handle:
                plist_data = plistlib.load(handle)
            if isinstance(plist_data, dict):
                plist_ver = _normalize_semver(plist_data.get("CFBundleShortVersionString"))
                if plist_ver:
                    return plist_ver
        except (OSError, plistlib.InvalidFileException, ValueError, TypeError):
            pass

    pkg_json = PROJECT_ROOT / "app" / "package.json"
    if pkg_json.is_file():
        try:
            pkg_data = json.loads(pkg_json.read_text(encoding="utf-8"))
            if isinstance(pkg_data, dict):
                pkg_ver = _normalize_semver(pkg_data.get("version"))
                if pkg_ver:
                    return pkg_ver
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    return ""


def _select_release_asset(
    assets: list,
    system: str,
    machine: str,
    install_method: str = "",
) -> Optional[str]:
    """Return the browser_download_url for the best matching installer asset, or None."""
    if not isinstance(assets, list):
        return None

    sys_name = (system or "").strip().lower()
    arch = (machine or "").strip().lower()
    method = (install_method or "").strip().lower()

    is_arm64 = arch in ("arm64", "aarch64")
    is_x64 = arch in ("x86_64", "amd64", "x64")

    def _has_arm64(name: str) -> bool:
        return "arm64" in name or "aarch64" in name

    def _has_x64(name: str) -> bool:
        return "x86_64" in name or "amd64" in name or "x64" in name

    def _is_arch_agnostic(name: str) -> bool:
        return not _has_arm64(name) and not _has_x64(name)

    def _valid_assets(extensions: tuple[str, ...]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for item in assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            url = str(item.get("browser_download_url") or "").strip()
            if name and url and name.lower().endswith(extensions):
                out.append((name.lower(), url))
        return out

    if sys_name == "darwin":
        candidates = _valid_assets((".dmg",))
        if not candidates:
            return None
        for name, url in candidates:
            if (is_arm64 and _has_arm64(name)) or (is_x64 and _has_x64(name)):
                return url
        for name, url in candidates:
            if "universal" in name:
                return url
        for name, url in candidates:
            if _is_arch_agnostic(name):
                return url
        return None

    if sys_name == "windows":
        candidates = _valid_assets((".exe", ".msi"))
        if not candidates:
            return None
        # Prefer .exe over .msi at the same architecture match tier.
        candidates.sort(key=lambda pair: 0 if pair[0].endswith(".exe") else 1)
        for name, url in candidates:
            if (is_arm64 and _has_arm64(name)) or (is_x64 and _has_x64(name)):
                return url
        for name, url in candidates:
            if _is_arch_agnostic(name):
                return url
        if is_arm64:
            for name, url in candidates:
                if _has_x64(name):
                    return url
        return None

    if sys_name == "linux":
        prefer_deb = method == "deb" or (
            not os.environ.get("APPIMAGE") and str(PROJECT_ROOT).startswith("/usr/")
        )
        ext_order = ((".deb",), (".appimage",)) if prefer_deb else ((".appimage",), (".deb",))
        for target_ext in ext_order:
            candidates = _valid_assets(target_ext)
            if not candidates:
                continue
            for name, url in candidates:
                if (is_arm64 and _has_arm64(name)) or (is_x64 and _has_x64(name)):
                    return url
            for name, url in candidates:
                if _is_arch_agnostic(name):
                    return url
        return None

    return None


def _load_cache(
    running_current: Optional[str] = None,
    running_mode: Optional[str] = None,
) -> Optional[dict]:
    if not UPGRADE_CACHE_FILE.exists():
        return None
    try:
        data = json.loads(UPGRADE_CACHE_FILE.read_text())
        cached_at = datetime.fromisoformat(data.get("cached_at", ""))
        age = (datetime.now(timezone.utc) - cached_at).total_seconds()
        if age < CACHE_TTL_SECONDS:
            result = data.get("result")
            if isinstance(result, dict):
                cached_youros = result.get("youros") or {}
                if running_mode is not None:
                    cached_mode = cached_youros.get("mode") if isinstance(cached_youros, dict) else None
                    if cached_mode != running_mode:
                        return None
                if running_current is not None:
                    cached_current = str(
                        cached_youros.get("current", "") if isinstance(cached_youros, dict) else ""
                    ).strip().lstrip("vV")
                    running_norm = str(running_current).strip().lstrip("vV")
                    if running_norm and cached_current != running_norm:
                        return None
            return result
    except (json.JSONDecodeError, ValueError, OSError, KeyError):
        pass
    return None


def _save_cache(result: dict) -> None:
    payload = {
        "cached_at": datetime.now(timezone.utc).isoformat(),
        "result": result,
    }
    atomic_write_json(UPGRADE_CACHE_FILE, payload)


def _invalidate_cache() -> None:
    try:
        UPGRADE_CACHE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _humanize_git_describe(raw: str) -> str:
    """Turn 'v3.0-66-gff90e7e' into 'v3.0.66' for display.

    If HEAD is exactly on a tag the --long format is 'v3.0-0-gabcdef';
    in that case just return the tag itself ('v3.0').

    If the nearest tag is not a semver-looking tag (for example an
    internal marker like 'pre-dry-run'), return an empty string so the
    UI hides the line rather than showing noisy git plumbing.
    """
    m = re.match(r"^(v?\d+\.\d+(?:\.\d+)?)-(\d+)-g[0-9a-f]+$", raw)
    if not m:
        return ""
    tag, commits_after = m.group(1), int(m.group(2))
    if commits_after == 0:
        return tag
    return f"{tag}.{commits_after}"


async def _check_myos_git(now_iso: str) -> dict:
    """Check git checkout status against origin/main."""
    repo = str(PROJECT_ROOT)
    try:
        fetch_res = await asyncio.to_thread(
            subprocess.run,
            ["git", "-C", repo, "fetch", "origin", "--quiet"],
            capture_output=True,
            timeout=15,
        )
        if fetch_res.returncode != 0:
            return {
                "current": "unknown",
                "latest": "unknown",
                "behind": False,
                "commits_behind": 0,
                "mode": "git",
                "checked_at": now_iso,
                "check_status": "error",
                "error": "Could not fetch updates from git remote.",
            }
        result = await asyncio.to_thread(
            subprocess.run,
            ["git", "-C", repo, "rev-list", "HEAD..origin/main", "--count"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        behind = int(result.stdout.strip()) if result.returncode == 0 else 0

        # Current version: latest tag + number of commits since it
        desc_result = await asyncio.to_thread(
            subprocess.run,
            ["git", "-C", repo, "describe", "--tags", "--long", "--always"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        current = desc_result.stdout.strip() if desc_result.returncode == 0 else "unknown"
        # Clean up git describe output: "v3.0-66-gff90e7e" -> "v3.0.66"
        current = _humanize_git_describe(current)

        # Latest remote tag
        remote_tag_result = await asyncio.to_thread(
            subprocess.run,
            ["git", "-C", repo, "describe", "--tags", "--abbrev=0", "origin/main"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        latest = remote_tag_result.stdout.strip() if remote_tag_result.returncode == 0 else current

        return {
            "current": current,
            "latest": latest,
            "behind": behind > 0,
            "commits_behind": behind,
            "mode": "git",
            "checked_at": now_iso,
            "check_status": "success",
            "error": None,
        }
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        return {
            "current": "unknown",
            "latest": "unknown",
            "behind": False,
            "commits_behind": 0,
            "mode": "git",
            "checked_at": now_iso,
            "check_status": "error",
            "error": f"Could not check git updates ({exc}).",
        }


async def _check_myos_desktop(now_iso: str) -> dict:
    """Check GitHub Releases for a newer compatible desktop installer."""
    repo = _get_youros_repo()
    releases_page_url = f"https://github.com/{repo}/releases"
    current = _detect_desktop_version()
    if not current:
        return {
            "current": "",
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "release_url": releases_page_url,
            "download_url": "",
            "checked_at": now_iso,
            "check_status": "unknown",
            "error": "Installed app version could not be determined.",
        }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.github.com/repos/{repo}/releases?per_page=10",
                headers={
                    "Accept": "application/vnd.github.v3+json",
                    "User-Agent": "yourOS-upgrade-check",
                },
            )
    except httpx.TimeoutException:
        return {
            "current": current,
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "release_url": releases_page_url,
            "download_url": "",
            "checked_at": now_iso,
            "check_status": "error",
            "error": "Update check timed out while contacting GitHub.",
        }
    except httpx.HTTPError as exc:
        return {
            "current": current,
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "release_url": releases_page_url,
            "download_url": "",
            "checked_at": now_iso,
            "check_status": "error",
            "error": f"Could not reach GitHub to check for updates ({exc}).",
        }

    if resp.status_code != 200:
        if resp.status_code == 403:
            err_msg = "GitHub rate limit reached. Try checking again later."
        else:
            err_msg = f"GitHub returned HTTP {resp.status_code} while checking for updates."
        return {
            "current": current,
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "release_url": releases_page_url,
            "download_url": "",
            "checked_at": now_iso,
            "check_status": "error",
            "error": err_msg,
        }

    try:
        releases = resp.json()
    except (ValueError, TypeError):
        return {
            "current": current,
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "release_url": releases_page_url,
            "download_url": "",
            "checked_at": now_iso,
            "check_status": "error",
            "error": "Received an invalid response from GitHub releases.",
        }

    if not isinstance(releases, list):
        return {
            "current": current,
            "latest": "",
            "behind": False,
            "commits_behind": 0,
            "mode": "desktop",
            "release_url": releases_page_url,
            "download_url": "",
            "checked_at": now_iso,
            "check_status": "error",
            "error": "Received an invalid response from GitHub releases.",
        }

    system = platform.system()
    machine = platform.machine()
    install_method = os.environ.get("YOUROS_INSTALL_METHOD", "").strip().lower()

    best_match: Optional[tuple[tuple[int, ...], str, str, str]] = None
    for rel in releases:
        if not isinstance(rel, dict):
            continue
        if rel.get("draft") or rel.get("prerelease"):
            continue
        latest = _normalize_semver(rel.get("tag_name"))
        if not latest:
            continue
        download_url = _select_release_asset(
            rel.get("assets") or [],
            system,
            machine,
            install_method,
        )
        if not download_url:
            continue

        release_url = str(rel.get("html_url") or releases_page_url)
        ver_tuple = _semver_tuple(latest)
        if best_match is None or ver_tuple > best_match[0]:
            best_match = (ver_tuple, latest, release_url, download_url)

    if best_match is not None:
        ver_tuple, latest, release_url, download_url = best_match
        behind = bool(latest and current and ver_tuple > _semver_tuple(current))
        return {
            "current": current,
            "latest": latest,
            "behind": behind,
            "commits_behind": 0,
            "mode": "desktop",
            "release_url": release_url,
            "download_url": download_url,
            "checked_at": now_iso,
            "check_status": "success",
            "error": None,
        }

    return {
        "current": current,
        "latest": current,
        "behind": False,
        "commits_behind": 0,
        "mode": "desktop",
        "release_url": releases_page_url,
        "download_url": "",
        "checked_at": now_iso,
        "check_status": "success",
        "error": None,
    }


async def check_myos() -> dict:
    """Return yourOS version info according to the detected install mode."""
    now_iso = _now_iso()
    mode = await asyncio.to_thread(_detect_install_mode)
    if mode == "git":
        return await _check_myos_git(now_iso)
    if mode == "desktop":
        return await _check_myos_desktop(now_iso)

    repo = _get_youros_repo()
    current = _detect_desktop_version()
    return {
        "current": current,
        "latest": "",
        "behind": False,
        "commits_behind": 0,
        "mode": mode,
        "release_url": f"https://github.com/{repo}/releases",
        "download_url": "",
        "checked_at": now_iso,
        "check_status": "unknown",
        "error": None,
    }


async def check_ostk() -> dict:
    """Return ostk version info: current installed version vs. latest GitHub release."""
    current = "unknown"
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            ["ostk", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            output = result.stdout.strip() or result.stderr.strip()
            # ostk typically outputs something like "ostk 2.4.0" or just "2.4.0"
            match = re.search(r"(\d+\.\d+[\.\d]*)", output)
            if match:
                current = match.group(1)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass

    latest = "unknown"
    behind = False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.github.com/repos/{OSTK_REPO}/releases/latest",
                headers={
                    "Accept": "application/vnd.github.v3+json",
                    "User-Agent": "yourOS-upgrade-check",
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                tag = data.get("tag_name", "")
                latest = tag.lstrip("v")
                if current != "unknown" and latest != "unknown" and latest and current:
                    behind = _semver_tuple(latest) > _semver_tuple(current)
    except (httpx.HTTPError, KeyError, ValueError):
        pass

    return {"current": current, "latest": latest, "behind": behind}


async def check_all(force: bool = False) -> dict:
    """Return upgrade status for both myOS and ostk, using cache when fresh."""
    if not force and UPGRADE_CACHE_FILE.exists():
        running_current: Optional[str] = None
        mode = await asyncio.to_thread(_detect_install_mode)
        if mode == "desktop":
            detected = _detect_desktop_version()
            if detected:
                running_current = detected
        cached = _load_cache(running_current=running_current, running_mode=mode)
        if cached is not None:
            return cached

    myos_info, ostk_info = await asyncio.gather(
        check_myos(),
        check_ostk(),
    )

    result = {"youros": myos_info, "ostk": ostk_info}
    if (
        myos_info.get("check_status") not in ("error", "unknown")
        and myos_info.get("latest") != "unknown"
        and ostk_info.get("latest") != "unknown"
    ):
        _save_cache(result)
    return result


async def run_upgrade(target: str) -> dict:
    """Run an upgrade for 'myos', 'ostk', or 'both'. Returns success and message."""
    targets = ["myos", "ostk"] if target == "both" else [target]
    messages = []
    success = True

    for t in targets:
        if t == "myos":
            msg = await _upgrade_myos()
        elif t == "ostk":
            msg = await _upgrade_ostk()
        else:
            msg = f"Unknown target: {t}"
            success = False
        if msg.startswith("Error"):
            success = False
        messages.append(msg)

    # Invalidate cache so the next status check reflects new versions
    _invalidate_cache()

    return {"success": success, "message": " ".join(messages)}


async def _upgrade_myos() -> str:
    mode = await asyncio.to_thread(_detect_install_mode)
    if mode != "git":
        repo = _get_youros_repo()
        return (
            "Error: Automatic git updates are not available for desktop installs. "
            f"Download the latest installer from https://github.com/{repo}/releases."
        )
    repo = str(PROJECT_ROOT)
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            ["git", "-C", repo, "pull", "--ff-only", "origin", "main"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode == 0:
            return "myOS updated successfully. Restart myOS to apply the update."
        err = result.stderr.strip() or result.stdout.strip()
        return f"Error updating myOS: {err}"
    except (subprocess.TimeoutExpired, OSError) as e:
        return f"Error updating myOS: {e}"


def _read_anchor_pid(project_root: Path) -> dict | None:
    """Read the ostk daemon anchor.pid file. Returns None if absent or unreadable."""
    anchor_path = project_root / ".ostk" / "anchor.pid"
    try:
        return json.loads(anchor_path.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _restart_stale_daemon(new_version: str) -> None:
    """Terminate the running ostk daemon if it predates new_version.

    The daemon runs from a cached binary (~/.cache/ostk/daemon-<version>).
    After a binary upgrade, the cached binary is not automatically replaced;
    only the anchor.pid file records which version the daemon was started with.
    When the running daemon's ostk_version differs from new_version the boot
    splash and ``ostk --version`` disagree. Sending SIGTERM forces the daemon
    to stop so the next ``ostk boot`` starts a fresh process from the new
    binary's embedded daemon.
    """
    anchor = _read_anchor_pid(PROJECT_ROOT)
    if anchor is None:
        return

    daemon_version = anchor.get("ostk_version", "")
    if daemon_version == new_version:
        return

    pid = anchor.get("pid")
    if not pid:
        return

    if is_windows():
        if int(pid) in find_pids_matching("ostk"):
            kill_process_tree_sync(int(pid))
        return

    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass  # Already stopped or not ours to kill


def _ostk_asset_spec(system: str, machine: str, version: str) -> tuple[str, str]:
    """Return ``(asset_filename, binary_name)`` for the target platform."""
    norm_machine = machine.lower()
    if system == "Windows":
        # Windows on ARM64 runs the x86_64 MSVC build seamlessly.
        return f"ostk-{version}-x86_64-pc-windows-msvc.zip", "ostk.exe"
    arch = "aarch64" if norm_machine in ("arm64", "aarch64") else "x86_64"
    if system == "Darwin":
        return f"ostk-{version}-{arch}-apple-darwin.tar.gz", "ostk"
    if system == "Linux":
        return f"ostk-{version}-{arch}-unknown-linux-musl.tar.gz", "ostk"
    raise ValueError(f"unsupported platform {system}")


def _extract_ostk_binary(archive: bytes, asset_name: str, binary_name: str) -> bytes:
    """Safely validate and extract only ``binary_name`` from an ostk archive."""
    try:
        if asset_name.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(archive)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    if info.filename.replace("\\", "/").rsplit("/", 1)[-1] == binary_name:
                        return zf.read(info)
        else:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if member.isfile() and member.name.rsplit("/", 1)[-1] == binary_name:
                        handle = tf.extractfile(member)
                        if handle is not None:
                            return handle.read()
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as exc:
        raise ValueError(f"invalid archive ({exc})") from exc
    raise ValueError(f"{binary_name} not found in archive")


def _place_binary(staged: Path, dest: Path) -> None:
    """Atomically swap ``staged`` into ``dest``, rolling back on Windows swap failure."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    old = dest.with_name(f"{dest.name}.old")
    try:
        old.unlink(missing_ok=True)
    except OSError:
        pass

    if is_windows():
        try:
            os.replace(staged, dest)
            return
        except PermissionError:
            if not dest.exists():
                raise
            os.replace(dest, old)
            try:
                os.replace(staged, dest)
            except OSError:
                os.replace(old, dest)
                raise
            return

    staged.chmod(0o755)
    os.replace(staged, dest)


async def _upgrade_ostk() -> str:
    """Download, verify, and install the latest ostk binary from GitHub releases."""
    import platform as _platform

    try:
        system = _platform.system()
        machine = _platform.machine()

        # Fetch latest release info
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                f"https://api.github.com/repos/{OSTK_REPO}/releases/latest",
                headers={
                    "Accept": "application/vnd.github.v3+json",
                    "User-Agent": "yourOS-upgrade-check",
                },
            )
            if resp.status_code != 200:
                return f"Error updating ostk: could not fetch release info (HTTP {resp.status_code})"
            data = resp.json()
            version = data.get("tag_name", "").lstrip("v")
            if not version:
                return "Error updating ostk: could not determine latest version"

            try:
                asset_name, binary_name = _ostk_asset_spec(system, machine, version)
            except ValueError as exc:
                return f"Error updating ostk: {exc}"

            download_url = (
                f"https://github.com/{OSTK_REPO}/releases/download/"
                f"v{version}/{asset_name}"
            )

            # Download the archive into memory first so a bad download never touches ~/.local/bin
            chunks: list[bytes] = []
            async with client.stream("GET", download_url, follow_redirects=True) as stream:
                if stream.status_code != 200:
                    return f"Error updating ostk: download failed (HTTP {stream.status_code})"
                async for chunk in stream.aiter_bytes(8192):
                    chunks.append(chunk)
            archive_bytes = b"".join(chunks)

            # Verify published .sha256 checksum when present (404 means none published).
            sum_resp = await client.get(f"{download_url}.sha256")
            if sum_resp.status_code != 404:
                if sum_resp.status_code != 200:
                    return f"Error updating ostk: could not read checksum (HTTP {sum_resp.status_code})"
                match = re.match(r"\s*([0-9a-fA-F]{64})\b", sum_resp.text or "")
                if not match:
                    return "Error updating ostk: published checksum is not readable"
                expected_sha = match.group(1).lower()
                actual_sha = hashlib.sha256(archive_bytes).hexdigest()
                if actual_sha != expected_sha:
                    return "Error updating ostk: checksum mismatch"

        try:
            binary_bytes = _extract_ostk_binary(archive_bytes, asset_name, binary_name)
        except ValueError as exc:
            return f"Error updating ostk: {exc}"

        bin_dir = Path.home() / ".local" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        dest = bin_dir / binary_name
        staged = bin_dir / f".{binary_name}.staged-{os.getpid()}"
        try:
            staged.write_bytes(binary_bytes)
            _place_binary(staged, dest)
        finally:
            staged.unlink(missing_ok=True)

        # Restart any stale daemon so the boot splash and --version agree.
        _restart_stale_daemon(version)
        return f"ostk updated to {version} successfully."
    except (httpx.HTTPError, OSError, subprocess.TimeoutExpired) as e:
        return f"Error updating ostk: {e}"
