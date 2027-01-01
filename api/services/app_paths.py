"""Bundle-safe read-only asset, mutable engine state, and migrations path helpers.

When running from a frozen or macOS ``.app`` bundle, read-only assets live
under bundle resource directories passed via environment variables, while all
mutable engine state and transcripts live under ``youros_home()`` outside the
signed ``.app`` bundle.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

_API_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _API_DIR.parent

_TRUTHY_BUNDLE_FLAGS = frozenset({"1", "true", "yes", "on"})


def _resolve_safe(path: Path) -> Path:
    expanded = path.expanduser()
    try:
        return expanded.resolve(strict=False)
    except OSError:
        return expanded


def _is_root_path(path: Path, raw_str: str = "") -> bool:
    if path == path.parent:
        return True
    cleaned = raw_str.strip().replace("\\", "/")
    if len(cleaned) >= 2 and cleaned[0].isalpha() and cleaned[1] == ":" and cleaned[2:].strip("/") == "":
        return True
    return False


def _is_same_or_child(candidate: Path, parent: Path) -> bool:
    if sys.platform == "win32":
        cand_str = str(candidate).replace("\\", "/").rstrip("/").lower()
        parent_str = str(parent).replace("\\", "/").rstrip("/").lower()
        if not parent_str:
            return False
        return cand_str == parent_str or cand_str.startswith(parent_str + "/")
    return candidate == parent or parent in candidate.parents


def is_inside_app_bundle(path: Path | str) -> bool:
    """Return True when ``path`` is a macOS ``.app`` bundle or lives inside one."""
    expanded = Path(path).expanduser()
    candidates = [expanded]
    try:
        resolved = expanded.resolve(strict=False)
        if resolved != expanded:
            candidates.append(resolved)
    except OSError:
        pass

    for candidate in candidates:
        for part in candidate.parts:
            if part.lower().endswith(".app"):
                return True
    return False


def is_inside_install_dir(path: Path | str) -> bool:
    """Return True when bundled and ``path`` is equal to or inside ``YOUROS_APP_INSTALL_DIR``."""
    bundle_flag = os.environ.get("YOUROS_BUNDLE_MODE", "").strip().lower()
    if bundle_flag not in _TRUTHY_BUNDLE_FLAGS:
        return False

    raw_install = os.environ.get("YOUROS_APP_INSTALL_DIR", "").strip()
    if not raw_install:
        logger.debug(
            "YOUROS_BUNDLE_MODE is enabled but YOUROS_APP_INSTALL_DIR is unset; skipping install directory guard."
        )
        return False

    install_expanded = Path(raw_install).expanduser()
    install_resolved = _resolve_safe(install_expanded)

    if _is_root_path(install_resolved, raw_install):
        logger.warning("Ignoring YOUROS_APP_INSTALL_DIR because it resolves to a root directory: %s", raw_install)
        return False

    home_resolved = _resolve_safe(Path.home())
    if _is_same_or_child(home_resolved, install_resolved):
        logger.warning(
            "Ignoring YOUROS_APP_INSTALL_DIR because it matches or contains the user home directory: %s",
            raw_install,
        )
        return False

    data_home_resolved = _resolve_safe(youros_home())
    if _is_same_or_child(data_home_resolved, install_resolved):
        logger.warning(
            "Ignoring YOUROS_APP_INSTALL_DIR because it contains youros_home(): %s",
            raw_install,
        )
        return False

    expanded = Path(path).expanduser()
    candidates = [expanded]
    resolved = _resolve_safe(expanded)
    if resolved != expanded:
        candidates.append(resolved)

    install_targets = [install_resolved]
    if install_expanded != install_resolved:
        install_targets.append(install_expanded)

    for candidate in candidates:
        for install_target in install_targets:
            if _is_same_or_child(candidate, install_target):
                return True
    return False


def is_bundled_app() -> bool:
    """Return True when the backend is executing in macOS ``.app`` bundle mode."""
    bundle_flag = os.environ.get("YOUROS_BUNDLE_MODE", "").strip().lower()
    if bundle_flag in _TRUTHY_BUNDLE_FLAGS:
        return True

    for env_var in ("YOUROS_APP_ASSETS_DIR", "YOUROS_DIST_DIR"):
        raw = os.environ.get(env_var, "").strip()
        if raw and is_inside_app_bundle(Path(raw)):
            return True

    return is_inside_app_bundle(_API_DIR)


def get_dist_dir() -> Path:
    """Return the built frontend dist directory."""
    override = os.environ.get("YOUROS_DIST_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _REPO_ROOT / "app" / "dist"


def get_app_assets_dir() -> Path:
    """Return the root directory holding read-only bundled app assets."""
    override = os.environ.get("YOUROS_APP_ASSETS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _REPO_ROOT


def get_agents_bundle_dir() -> Path:
    """Return the directory containing bundled agent definitions."""
    return get_app_assets_dir() / "agents"


def get_migrations_dir() -> Path:
    """Return the directory containing backend database/schema migrations."""
    override = os.environ.get("YOUROS_MIGRATIONS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _API_DIR / "migrations"


def get_default_rules_path() -> Path:
    """Return the read-only default rules schema JSON path."""
    override = os.environ.get("YOUROS_DEFAULT_RULES_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return get_app_assets_dir() / ".claude" / "hooks" / "lib" / "default-rules.json"


def get_readonly_policy_path() -> Path:
    """Return the read-only Gemini critique policy TOML path."""
    override = os.environ.get("YOUROS_READONLY_POLICY_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return get_app_assets_dir() / ".gemini" / "policies" / "readonly-critique.toml"


def get_engine_ostk_dir(default_repo_root: Path | None = None) -> Path:
    """Return the mutable engine ``.ostk`` state directory.

    In bundled ``.app`` mode this resolves to ``youros_home() / 'engine-state' / '.ostk'``
    so engine state never writes inside a signed ``.app`` bundle and stays stable
    across workspace switches. In non-bundled git checkouts it returns
    ``(default_repo_root or _REPO_ROOT) / '.ostk'`` unchanged.
    """
    override = os.environ.get("YOUROS_OSTK_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    base_root = Path(default_repo_root) if default_repo_root is not None else _REPO_ROOT
    if is_bundled_app() or is_inside_app_bundle(base_root):
        return youros_home() / "engine-state" / ".ostk"
    return base_root / ".ostk"


def get_transcripts_dir(default_repo_root: Path | None = None) -> Path:
    """Return the mutable transcripts directory."""
    override = os.environ.get("YOUROS_TRANSCRIPTS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    base_root = Path(default_repo_root) if default_repo_root is not None else _REPO_ROOT
    if is_bundled_app() or is_inside_app_bundle(base_root):
        return youros_home() / "transcripts"
    return base_root / "transcripts"


def get_custom_verbs_path(default_repo_root: Path | None = None) -> Path:
    """Return the writable custom verbs JSONL file path."""
    base_root = Path(default_repo_root) if default_repo_root is not None else _REPO_ROOT
    if is_bundled_app() or is_inside_app_bundle(base_root):
        return youros_home() / "custom_verbs.jsonl"
    return base_root / "config" / "custom_verbs.jsonl"
