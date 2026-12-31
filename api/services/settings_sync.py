"""Settings sync service.

Syncs ~/.youros/ user state files to and from a private git repo the user owns.
This keeps settings, onboarding state, and templates the same across devices.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)


def _external_dispatch_disabled() -> bool:
    """Return True when isolated dev mode disables remote sync mutations."""
    return os.environ.get("YOUROS_DISABLE_EXTERNAL_DISPATCH", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

MYOS_DIR = youros_home()
SYNC_CONFIG_PATH = MYOS_DIR / "sync_config.json"
SYNC_REPO_PATH = MYOS_DIR / "sync_repo"
CONFLICT_LOG_PATH = MYOS_DIR / "sync_conflicts.log"

# Files to sync into the repo (relative to MYOS_DIR)
SYNC_FILES = [
    "settings.json",
    "onboarding_complete",
    "templates.json",
]

_EXPLICIT_SECRET_SETTINGS_KEYS: frozenset[str] = frozenset({
    "anthropic_api_key",
    "gemini_api_key",
    "openai_api_key",
    "slack_client_secret",
    "slack_bot_token",
    "github_token",
    "atlassian_api_token",
    "giphy_api_key",
    "gemini_oauth",
    "gemini_oauth_token",
    "gemini_oauth_tokens",
    "authorization",
    "cookie",
    "x-api-key",
})
_SECRET_SETTINGS_KEY_RE = re.compile(
    r"(api[_-]?key|secret|oauth|token|password|passwd|passphrase|credential|private[_-]?key)",
    re.IGNORECASE,
)

# Local-only security-critical settings that require explicit local Touch ID
# approval to change and must never be overwritten by remote settings sync.
_PROTECTED_LOCAL_SETTINGS_KEYS: frozenset[str] = frozenset({"mcp_servers"})
_PROTECTED_LOCAL_SETTINGS_PREFIXES: tuple[str, ...] = ("review_gate_",)

GIT_COMMAND_TIMEOUT_SECONDS = 30


def _is_secret_settings_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    if key.lower() in _EXPLICIT_SECRET_SETTINGS_KEYS:
        return True
    return bool(_SECRET_SETTINGS_KEY_RE.search(key))


def _is_protected_local_setting(key: object) -> bool:
    if not isinstance(key, str):
        return False
    return key in _PROTECTED_LOCAL_SETTINGS_KEYS or key.startswith(
        _PROTECTED_LOCAL_SETTINGS_PREFIXES
    )


_URL_IN_TEXT_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
_SENSITIVE_QUERY_PARAM_RE = re.compile(
    r"(^|[_-])(token|key|api[_-]?key|secret|password|passwd|passphrase|auth|credential|signature|sig)($|[_-])",
    re.IGNORECASE,
)
_URL_USERINFO_FALLBACK_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)[^/?#\s]+@")


def _scrub_query_params(query: str) -> tuple[str, bool]:
    """Remove sensitive key=value parameters from a URL query string (handling & and ; separators)."""
    if not query:
        return query, False
    raw_items = [item for item in re.split(r"[&;]", query) if item != ""]
    pairs: list[tuple[str, str]] = []
    for item in raw_items:
        if "=" in item:
            k, v = item.split("=", 1)
        else:
            k, v = item, ""
        pairs.append((k, v))
    kept = [
        (k, v)
        for k, v in pairs
        if not _is_secret_settings_key(k) and not _SENSITIVE_QUERY_PARAM_RE.search(k)
    ]
    if len(kept) != len(pairs):
        return urlencode(kept, doseq=True), True
    return query, False


def _scrub_fragment(fragment: str) -> tuple[str, bool]:
    """Scrub sensitive key=value parameters from a URL fragment, or drop it if secret-like."""
    if not fragment:
        return fragment, False
    if "?" in fragment:
        _route, frag_query = fragment.split("?", 1)
        _cleaned_q, q_changed = _scrub_query_params(frag_query)
        if q_changed:
            return "", True
        return fragment, False
    if "=" in fragment:
        raw_items = [item for item in re.split(r"[&;]", fragment) if item != ""]
        pairs: list[tuple[str, str]] = []
        for item in raw_items:
            if "=" in item:
                k, v = item.split("=", 1)
            else:
                k, v = item, ""
            pairs.append((k, v))
        if pairs:
            def _is_sensitive_frag_key(raw_k: str) -> bool:
                parts = [p for p in re.split(r"[/!?:;]+", raw_k) if p]
                return any(
                    _is_secret_settings_key(p) or bool(_SENSITIVE_QUERY_PARAM_RE.search(p))
                    for p in parts
                )
            kept = [(k, v) for k, v in pairs if not _is_sensitive_frag_key(k)]
            if len(kept) != len(pairs):
                cleaned = urlencode(kept, doseq=True)
                if cleaned and (
                    _SECRET_SETTINGS_KEY_RE.search(cleaned)
                    or _SENSITIVE_QUERY_PARAM_RE.search(cleaned)
                ):
                    return "", True
                return cleaned, True
    if _SECRET_SETTINGS_KEY_RE.search(fragment) or _SENSITIVE_QUERY_PARAM_RE.search(fragment):
        return "", True
    return fragment, False


def _scrub_url_fallback(url: str) -> str:
    """Regex fallback for malformed URLs where urlsplit fails or lacks netloc."""
    scrubbed = _URL_USERINFO_FALLBACK_RE.sub(r"\1", url)

    fragment = ""
    if "#" in scrubbed:
        scrubbed, fragment = scrubbed.split("#", 1)
    clean_fragment, _ = _scrub_fragment(fragment)

    query = ""
    if "?" in scrubbed:
        scrubbed, query = scrubbed.split("?", 1)
    clean_query, _ = _scrub_query_params(query)

    result = scrubbed
    if clean_query:
        result += f"?{clean_query}"
    if clean_fragment:
        result += f"#{clean_fragment}"
    return result


def _scrub_single_url(url: str) -> str:
    """Strip userinfo (user:pass@) and sensitive query/fragment parameters from a URL."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return _scrub_url_fallback(url)
    if not parsed.scheme or not parsed.netloc:
        if "://" in url:
            return _scrub_url_fallback(url)
        return url

    changed = False
    clean_netloc = parsed.netloc
    if "@" in clean_netloc:
        clean_netloc = clean_netloc.rsplit("@", 1)[1]
        changed = True

    clean_query, query_changed = _scrub_query_params(parsed.query)
    if query_changed:
        changed = True

    clean_fragment, fragment_changed = _scrub_fragment(parsed.fragment)
    if fragment_changed:
        changed = True

    if not changed:
        return url
    return urlunsplit((parsed.scheme, clean_netloc, parsed.path, clean_query, clean_fragment))


def _scrub_url_credentials(value: str) -> str:
    """Scrub embedded credentials from any URLs contained in a string value."""
    if "://" not in value:
        return value
    return _URL_IN_TEXT_RE.sub(lambda m: _scrub_single_url(m.group(0)), value)


def _strip_secrets_recursive(obj: object) -> object:
    """Recursively omit secret keys and scrub embedded URL credentials."""
    if isinstance(obj, dict):
        return {
            k: _strip_secrets_recursive(v)
            for k, v in obj.items()
            if not _is_secret_settings_key(k)
        }
    if isinstance(obj, list):
        return [_strip_secrets_recursive(item) for item in obj]
    if isinstance(obj, str):
        return _scrub_url_credentials(obj)
    return obj


def _merge_preserving_local_secrets(local_obj: object, incoming_obj: object) -> object:
    """Merge incoming sanitized settings over local data while keeping nested local secrets."""
    if isinstance(local_obj, dict) and isinstance(incoming_obj, dict):
        merged = dict(local_obj)
        for k, v in incoming_obj.items():
            if _is_secret_settings_key(k):
                continue
            if k in local_obj and isinstance(local_obj[k], dict) and isinstance(v, dict):
                merged[k] = _merge_preserving_local_secrets(local_obj[k], v)
            else:
                merged[k] = v
        return merged
    return incoming_obj


def _git_env() -> dict[str, str]:
    """Return a non-interactive environment so git never hangs on prompts."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=10")
    return env


def _validate_repo_url(repo_url: str) -> str:
    cleaned = (repo_url or "").strip()
    if not cleaned:
        raise ValueError("repo_url is required")
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError("Unsafe git remote URL rejected")
    if cleaned.startswith("-") or cleaned.lower().startswith("ext::"):
        raise ValueError(f"Unsafe git remote URL rejected: {repo_url!r}")
    return cleaned


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """Run a subprocess and return the result. Raises on non-zero exit or timeout."""
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=True,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            env=_git_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"Git sync command timed out after {GIT_COMMAND_TIMEOUT_SECONDS}s."
        ) from exc


def _run_quiet(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """Run a subprocess, returning result without raising."""
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            env=_git_env(),
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=124,
            stdout="",
            stderr=f"Git sync command timed out after {GIT_COMMAND_TIMEOUT_SECONDS}s.",
        )


def _load_config() -> dict:
    if not SYNC_CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(SYNC_CONFIG_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def _save_config(data: dict) -> None:
    atomic_write_json(SYNC_CONFIG_PATH, data)


def is_configured() -> bool:
    """Return True if a sync repo URL has been configured."""
    config = _load_config()
    return bool(config.get("repo_url"))


def status() -> dict:
    """Return the current sync status."""
    config = _load_config()
    return {
        "configured": bool(config.get("repo_url")),
        "last_synced": config.get("last_synced"),
        "remote_url": config.get("repo_url"),
    }


def configure(repo_url: str) -> None:
    """Store the remote git repo URL and initialize the local sync repo."""
    repo_url = _validate_repo_url(repo_url)
    MYOS_DIR.mkdir(parents=True, exist_ok=True)

    config = _load_config()
    config["repo_url"] = repo_url
    _save_config(config)

    # Initialize or re-configure the local sync repo
    if not SYNC_REPO_PATH.exists():
        SYNC_REPO_PATH.mkdir(parents=True, exist_ok=True)
        _run(["git", "init"], cwd=SYNC_REPO_PATH)

    # Set (or update) the remote origin
    result = _run_quiet(["git", "remote"], cwd=SYNC_REPO_PATH)
    if "origin" in result.stdout:
        _run(["git", "remote", "set-url", "origin", repo_url], cwd=SYNC_REPO_PATH)
    else:
        _run(["git", "remote", "add", "origin", repo_url], cwd=SYNC_REPO_PATH)

    # Try to fetch existing remote content so the first push does not diverge
    _run_quiet(["git", "fetch", "origin"], cwd=SYNC_REPO_PATH)

    logger.info("Sync configured with repo: %s", repo_url)


def push() -> dict:
    """Copy user state files into the sync repo, commit, and push."""
    if _external_dispatch_disabled():
        return {"result": "disabled", "files": []}

    if not is_configured():
        raise RuntimeError("Sync is not configured. Call configure() first.")

    config = _load_config()
    repo_url = config["repo_url"]

    SYNC_REPO_PATH.mkdir(parents=True, exist_ok=True)

    # Make sure the repo has git initialized and the remote set
    if not (SYNC_REPO_PATH / ".git").exists():
        _run(["git", "init"], cwd=SYNC_REPO_PATH)
        _run(["git", "remote", "add", "origin", repo_url], cwd=SYNC_REPO_PATH)

    # Copy files into the sync repo, stripping secret keys from settings.json
    copied = []
    for filename in SYNC_FILES:
        src = MYOS_DIR / filename
        if src.exists():
            dest = SYNC_REPO_PATH / filename
            if filename == "settings.json":
                try:
                    raw_settings = json.loads(src.read_text())
                except (json.JSONDecodeError, OSError) as exc:
                    raise RuntimeError(f"Could not read local settings.json for sync: {exc}")
                if not isinstance(raw_settings, dict):
                    raise RuntimeError("Local settings.json must be a JSON object")
                sanitized_settings = _strip_secrets_recursive(raw_settings)
                atomic_write_json(dest, sanitized_settings)
            else:
                shutil.copy2(src, dest)
            copied.append(filename)

    if not copied:
        return {"result": "nothing to sync", "files": []}

    # Stage and commit
    _run(["git", "add", "--all"], cwd=SYNC_REPO_PATH)

    # Check if there's actually anything staged
    diff = _run_quiet(["git", "diff", "--cached", "--quiet"], cwd=SYNC_REPO_PATH)
    if diff.returncode == 0:
        # Nothing changed
        _update_last_synced(config)
        return {"result": "already up to date", "files": copied}

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    _run(
        ["git", "commit", "-m", f"myOS sync {timestamp}"],
        cwd=SYNC_REPO_PATH,
    )

    # Push (try main then master as default branch name)
    push_result = _run_quiet(["git", "push", "-u", "origin", "main"], cwd=SYNC_REPO_PATH)
    if push_result.returncode != 0:
        push_result2 = _run_quiet(["git", "push", "-u", "origin", "HEAD:main"], cwd=SYNC_REPO_PATH)
        if push_result2.returncode != 0:
            raise RuntimeError(
                f"Push failed: {push_result.stderr or push_result2.stderr}"
            )

    _update_last_synced(config)
    logger.info("Pushed sync: %s", copied)
    return {"result": "pushed", "files": copied}


def pull() -> dict:
    """Fetch the remote, merge, and copy files back to ~/.youros/."""
    if _external_dispatch_disabled():
        return {"result": "disabled", "files": []}

    if not is_configured():
        raise RuntimeError("Sync is not configured. Call configure() first.")

    config = _load_config()
    repo_url = config["repo_url"]

    SYNC_REPO_PATH.mkdir(parents=True, exist_ok=True)

    if not (SYNC_REPO_PATH / ".git").exists():
        _run(["git", "init"], cwd=SYNC_REPO_PATH)
        result = _run_quiet(["git", "remote"], cwd=SYNC_REPO_PATH)
        if "origin" not in result.stdout:
            _run(["git", "remote", "add", "origin", repo_url], cwd=SYNC_REPO_PATH)

    # Fetch from remote
    fetch_result = _run_quiet(["git", "fetch", "origin"], cwd=SYNC_REPO_PATH)
    if fetch_result.returncode != 0:
        raise RuntimeError(f"Fetch failed: {fetch_result.stderr}")

    # Check if FETCH_HEAD exists (i.e., remote had content)
    fetch_head = SYNC_REPO_PATH / ".git" / "FETCH_HEAD"
    if not fetch_head.exists():
        return {"result": "remote is empty", "files": []}

    # Check if we have a local HEAD (any commits yet)
    head_result = _run_quiet(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=SYNC_REPO_PATH
    )

    if head_result.returncode != 0:
        # No local commits yet, just checkout remote
        checkout_result = _run_quiet(
            ["git", "checkout", "-b", "main", "origin/main"], cwd=SYNC_REPO_PATH
        )
        if checkout_result.returncode != 0:
            # Try HEAD
            _run_quiet(
                ["git", "checkout", "-b", "main", "FETCH_HEAD"], cwd=SYNC_REPO_PATH
            )
    else:
        # Merge with remote, prefer remote on conflict
        merge_result = _run_quiet(
            ["git", "merge", "-X", "theirs", "origin/main", "--allow-unrelated-histories"],
            cwd=SYNC_REPO_PATH,
        )
        if merge_result.returncode != 0:
            # Log conflict and force checkout of remote files
            _log_conflict(merge_result.stderr)
            _run_quiet(
                ["git", "checkout", "--theirs", "."], cwd=SYNC_REPO_PATH
            )
            _run_quiet(["git", "add", "--all"], cwd=SYNC_REPO_PATH)
            timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            _run_quiet(
                ["git", "commit", "-m", f"myOS sync conflict resolved {timestamp}"],
                cwd=SYNC_REPO_PATH,
            )

    # Copy files back to ~/.youros/, preserving local machine secrets and 0600 on settings.json
    MYOS_DIR.mkdir(parents=True, exist_ok=True)
    restored = []
    for filename in SYNC_FILES:
        src = SYNC_REPO_PATH / filename
        if src.exists():
            dest = MYOS_DIR / filename
            if filename == "settings.json":
                try:
                    incoming_raw = json.loads(src.read_text())
                except (json.JSONDecodeError, OSError):
                    incoming_raw = {}
                if isinstance(incoming_raw, dict):
                    incoming_non_secret = {
                        k: _strip_secrets_recursive(v)
                        for k, v in incoming_raw.items()
                        if not _is_secret_settings_key(k)
                        and not _is_protected_local_setting(k)
                    }
                else:
                    incoming_non_secret = {}
                local_data: dict = {}
                if dest.exists():
                    try:
                        parsed_local = json.loads(dest.read_text())
                    except (json.JSONDecodeError, OSError) as exc:
                        raise RuntimeError(
                            f"Could not read local settings.json during sync pull; "
                            f"aborting to preserve local settings: {exc}"
                        ) from exc
                    if not isinstance(parsed_local, dict):
                        raise RuntimeError(
                            "Local settings.json must be a JSON object; "
                            "aborting sync pull to preserve local settings."
                        )
                    local_data = parsed_local
                merged_settings = _merge_preserving_local_secrets(
                    local_data, incoming_non_secret
                )
                atomic_write_json(dest, merged_settings, mode=SECRET_FILE_MODE)
            else:
                shutil.copy2(src, dest)
            restored.append(filename)

    _update_last_synced(config)
    logger.info("Pulled sync: %s", restored)
    return {"result": "pulled", "files": restored}


def disconnect() -> None:
    """Remove sync configuration. Does not delete the remote repo."""
    if SYNC_CONFIG_PATH.exists():
        SYNC_CONFIG_PATH.unlink()
    logger.info("Sync disconnected")


def _update_last_synced(config: Optional[dict] = None) -> None:
    if config is None:
        config = _load_config()
    config["last_synced"] = datetime.now(timezone.utc).isoformat()
    _save_config(config)


def _log_conflict(message: str) -> None:
    MYOS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat()
    with open(CONFLICT_LOG_PATH, "a") as f:
        f.write(f"[{timestamp}] Merge conflict resolved by preferring remote:\n{message}\n\n")
