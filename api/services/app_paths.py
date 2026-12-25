"""Bundle-safe read-only asset, frontend dist, and migrations path helpers.

When running from a frozen or macOS ``.app`` bundle, read-only assets live
under bundle resource directories passed via environment variables rather than
relative to a writable git checkout.
"""

from __future__ import annotations

import os
from pathlib import Path

_API_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _API_DIR.parent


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
