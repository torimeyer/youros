import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

from models.schemas import Settings
from services.atomic_io import SECRET_FILE_MODE, atomic_write_json
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

# Re-entrant lock shared across SettingsStore instances so read-modify-write
# sequences in update() and load()/save() remain atomic across threads.
_SETTINGS_LOCK = threading.RLock()

# Allow test suites and e2e launchers to redirect all settings I/O to an
# isolated directory by setting YOUROS_HOME in the environment before this
# module is imported.  When unset, the real user home is used as before.
# This is the primary isolation knob for →1345 (e2e settings pollution).
_YOUROS_HOME = Path(os.environ["YOUROS_HOME"]) if "YOUROS_HOME" in os.environ else youros_home()
SETTINGS_PATH = _YOUROS_HOME / "settings.json"

# Map old lowercase feature keys to canonical TitleCase labels used by the UI.
_FEATURE_KEY_MAP: dict[str, str] = {
    "chat": "Chat",
    "tasks": "Tasks",
    "agents": "Agents",
    "projects": "Projects",
    "docs": "Specs",
    "specs": "Specs",
    "transcripts": "Transcripts",
}


def _normalize_features(features: dict[str, bool]) -> dict[str, bool]:
    """Convert any old lowercase feature keys to canonical TitleCase labels.

    Also migrates the old "Docs" feature key to "Specs" so saved user
    preferences carry over after the rename.
    """
    normalized: dict[str, bool] = {}
    for key, value in features.items():
        canonical = _FEATURE_KEY_MAP.get(key, key)
        # Migrate old "Docs" TitleCase key to "Specs"
        if canonical == "Docs":
            canonical = "Specs"
        normalized[canonical] = value
    return normalized


# Keys whose default used to be False in older clients. On first load after
# upgrading to the "all features default on" rule, we flip any of these that
# are still False back to True. Once the migration runs we record a flag so
# future user-initiated toggles (e.g. turning Automations off in Settings)
# are preserved and never overridden.
_HISTORICAL_DEFAULT_FALSE_KEYS: set[str] = {"Automations"}


def _migrate_feature_defaults_all_true(data: dict) -> tuple[dict, bool]:
    """One-shot migration to the "all features default on" rule.

    For any feature key that historically defaulted to False (only
    ``Automations`` at the time of writing), promote a stored ``False`` to
    ``True`` the first time we load this settings file. Also backfill any
    feature key that is entirely missing with ``True`` so new system
    features appear enabled for existing users without a fresh install.

    We write a ``features_default_on_migrated: True`` flag so later user
    toggles are never overridden.
    """
    if data.get("features_default_on_migrated") is True:
        return data, False

    changed = False
    features = data.get("features")
    if isinstance(features, dict):
        for key in _HISTORICAL_DEFAULT_FALSE_KEYS:
            if features.get(key) is False:
                features[key] = True
                changed = True

        # Backfill any missing canonical feature key with True using the
        # schema defaults as the source of truth for the full set.
        from models.schemas import Settings as _Settings

        schema_features = _Settings().features
        for key, default_value in schema_features.items():
            if key not in features:
                features[key] = default_value if default_value is True else True
                changed = True
        data["features"] = features

    # Always mark the migration as run, even if no changes, so this is
    # truly a one-shot pass.
    data["features_default_on_migrated"] = True
    return data, True


def _migrate_gemini_default_provider(data: dict) -> tuple[dict, bool]:
    """One-shot migration healing stale invisible default_provider='gemini'.

    Older installs could leave ``default_provider`` stuck on ``"gemini"`` even
    when the user never opted into Google or Gemini. Only runs on pre-migration
    files that lack ``gemini_default_provider_migrated``, and preserves
    ``default_provider == "gemini"`` whenever the user is actively using Google
    or Gemini (``provider == "Google"``, a Gemini ``default_model``,
    ``gemini_pathway == "gemini_cli"``, or ``use_gemini_cli`` enabled).
    """
    if "gemini_default_provider_migrated" in data:
        return data, False

    default_provider = str(data.get("default_provider") or "").strip().lower()
    provider_name = str(data.get("provider") or "").strip().lower()
    default_model = str(data.get("default_model") or "").strip().lower()
    gemini_pathway = str(data.get("gemini_pathway", "auto") or "auto").strip().lower()
    actively_using_google = (
        provider_name == "google"
        or "gemini" in default_model
        or gemini_pathway == "gemini_cli"
        or bool(data.get("use_gemini_cli"))
    )

    if default_provider == "gemini" and not actively_using_google:
        data["default_provider"] = "claude"

    data["gemini_default_provider_migrated"] = True
    return data, True


def _migrate_briefing_keys(data: dict) -> tuple[dict, bool]:
    """One-shot migration of the old morning_briefing keys to briefing.

    Renames ``morning_briefing_enabled`` to ``briefing_enabled`` and
    replaces ``"morning_briefing"`` with ``"briefing"`` inside the
    ``dashboard_widgets`` list. Returns the updated data and a flag
    indicating whether any change was made so callers can persist it.
    """
    changed = False
    if "morning_briefing_enabled" in data:
        # Only copy the old value if the new key is not already set.
        if "briefing_enabled" not in data:
            data["briefing_enabled"] = data["morning_briefing_enabled"]
        data.pop("morning_briefing_enabled", None)
        changed = True

    widgets = data.get("dashboard_widgets")
    if isinstance(widgets, list) and "morning_briefing" in widgets:
        new_widgets: list = []
        for w in widgets:
            if w == "morning_briefing":
                if "briefing" not in new_widgets:
                    new_widgets.append("briefing")
            elif w not in new_widgets:
                new_widgets.append(w)
        data["dashboard_widgets"] = new_widgets
        changed = True

    return data, changed


def _migrate_quiet_hours_key(data: dict) -> tuple[dict, bool]:
    """Reconcile legacy ``quiet_hours`` into canonical ``quiet_hours_enabled``.

    Older UI builds wrote ``quiet_hours`` while the schema defaulted
    ``quiet_hours_enabled`` to True, leaving two conflicting booleans on disk.
    When ``quiet_hours`` is present, migrate its boolean value into
    ``quiet_hours_enabled`` and drop the stale duplicate key.
    """
    if "quiet_hours" not in data:
        return data, False
    legacy_value = data.pop("quiet_hours", None)
    if isinstance(legacy_value, bool):
        data["quiet_hours_enabled"] = legacy_value
    return data, True


def _deep_update(base: dict, incoming: dict) -> dict:
    """Merge incoming into base in place, recursively for nested dicts.

    Unlike dict.update() (which replaces nested dicts entirely), this
    preserves existing keys in any nested dict that appears in both
    base and incoming. This is the right semantic for settings patches:
    updating {"notifications": {"agent_complete": False}} must not wipe
    {"notifications": {"agent_failed": True}} that was already there.
    """
    for key, value in incoming.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_update(base[key], value)
        else:
            base[key] = value
    return base


# Personal agent permission mode setting.
# Default "autonomous" preserves full hands-off behavior for existing users.
# "ask_before_edits" switches Claude chat, handoff, and agent spawns to
# ask before modifying files or running shell commands.
DEFAULT_AGENT_PERMISSION_MODE = "autonomous"
VALID_AGENT_PERMISSION_MODES: frozenset[str] = frozenset({
    "autonomous",
    "ask_before_edits",
})

DEFAULT_CLAUDE_PATHWAY = "auto"
VALID_CLAUDE_PATHWAYS: frozenset[str] = frozenset({
    "auto",
    "claude_plan",
    "google_plan",
    "api_key",
})


def normalize_claude_pathway(value) -> str:
    """Return a valid claude_pathway, falling back to 'auto'."""
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned in VALID_CLAUDE_PATHWAYS:
            return cleaned
    return DEFAULT_CLAUDE_PATHWAY

# Retired and non-user-activatable keys stripped from settings.json on load,
# save, and update while preserving valid dynamic keys (API keys, probe
# results, migration flags, permission mode).
_RETIRED_POWER_MODE_KEY = "_".join(("power", "user", "mode"))
_BLOCKED_SETTINGS_KEYS: frozenset[str] = frozenset({
    _RETIRED_POWER_MODE_KEY,
    "team_mode_enabled",
})


def normalize_agent_permission_mode(value) -> str:
    """Return a valid agent_permission_mode, falling back to the default."""
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned in VALID_AGENT_PERMISSION_MODES:
            return cleaned
    return DEFAULT_AGENT_PERMISSION_MODE


VALID_SPEC_COMPLETION_POLICIES: tuple[str, ...] = (
    "complete_on_merge",
    "require_review",
    "complete_on_report",
)
DEFAULT_SPEC_COMPLETION_POLICY = "complete_on_merge"
DEFAULT_AUTO_CREATE_SPEC_FROM_PLANS = True

VALID_REVIEW_GATE_REVIEWERS: frozenset[str] = frozenset({"codex", "gemini", "claude"})
DEFAULT_REVIEW_GATE_ENABLED = False
DEFAULT_REVIEW_GATE_MAX_REVISIONS = 2
MIN_REVIEW_GATE_MAX_REVISIONS = 0
MAX_REVIEW_GATE_MAX_REVISIONS = 5
DEFAULT_REVIEW_GATE_VISUAL_PREVIEW_ENABLED = False
DEFAULT_REVIEW_GATE_PREVIEW_URL = ""
_BLOCKED_PREVIEW_PORTS: frozenset[int] = frozenset({8000, 8010})


def validate_review_gate_preview_url(value) -> str:
    """Validate an optional loopback-only preview URL (rejects non-loopback and API ports)."""
    from urllib.parse import urlparse

    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("review_gate_preview_url must be a string URL")
    cleaned = value.strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("review_gate_preview_url must start with http:// or https://")
    if parsed.username or parsed.password:
        raise ValueError("review_gate_preview_url must not contain credentials")
    host = (parsed.hostname or "").strip().lower()
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("review_gate_preview_url must point to localhost or 127.0.0.1")
    port = parsed.port
    if port is None:
        raise ValueError("review_gate_preview_url must include an explicit local port")
    if port in _BLOCKED_PREVIEW_PORTS:
        raise ValueError("review_gate_preview_url cannot point to yourOS API ports 8000 or 8010")
    return cleaned


def _normalize_review_gate_preview_url(value) -> str:
    try:
        return validate_review_gate_preview_url(value)
    except ValueError:
        return ""


def _normalize_review_gate_enabled(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return DEFAULT_REVIEW_GATE_ENABLED
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in ("1", "true", "yes", "on"):
            return True
        if cleaned in ("0", "false", "no", "off"):
            return False
    return bool(value)


def _normalize_review_gate_reviewer(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned == "":
            return None
        if cleaned in VALID_REVIEW_GATE_REVIEWERS:
            return cleaned
    return None


def _normalize_review_gate_max_revisions(value) -> int:
    if isinstance(value, bool) or value is None:
        return DEFAULT_REVIEW_GATE_MAX_REVISIONS
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_REVIEW_GATE_MAX_REVISIONS
    if MIN_REVIEW_GATE_MAX_REVISIONS <= parsed <= MAX_REVIEW_GATE_MAX_REVISIONS:
        return parsed
    return DEFAULT_REVIEW_GATE_MAX_REVISIONS


def _normalize_spec_completion_policy(value) -> str:
    """Return a valid spec_completion_policy, falling back to the default."""
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned in VALID_SPEC_COMPLETION_POLICIES:
            return cleaned
    return DEFAULT_SPEC_COMPLETION_POLICY


def _normalize_auto_create_spec_from_plans(value) -> bool:
    """Coerce auto_create_spec_from_plans to bool, defaulting to True."""
    if isinstance(value, bool):
        return value
    if value is None:
        return DEFAULT_AUTO_CREATE_SPEC_FROM_PLANS
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in ("1", "true", "yes", "on"):
            return True
        if cleaned in ("0", "false", "no", "off"):
            return False
    return bool(value)


def _default_settings_dict() -> dict:
    """Return schema defaults merged with store-level personal defaults."""
    defaults = Settings().model_dump()
    defaults.setdefault("agent_permission_mode", DEFAULT_AGENT_PERMISSION_MODE)
    defaults.setdefault("spec_completion_policy", DEFAULT_SPEC_COMPLETION_POLICY)
    defaults.setdefault(
        "auto_create_spec_from_plans", DEFAULT_AUTO_CREATE_SPEC_FROM_PLANS
    )
    defaults.setdefault("keep_awake_on_ac", False)
    return defaults


class SettingsStore:
    def __init__(self):
        self._lock = _SETTINGS_LOCK
        self._ensure_exists()

    def _ensure_exists(self):
        with self._lock:
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            if not SETTINGS_PATH.exists():
                self.save(_default_settings_dict())

    def _quarantine_corrupt_file(self) -> None:
        """Move a corrupt settings.json aside to settings.json.corrupt.<timestamp>."""
        ts = int(time.time())
        dest = SETTINGS_PATH.with_name(f"{SETTINGS_PATH.name}.corrupt.{ts}")
        if dest.exists():
            dest = SETTINGS_PATH.with_name(
                f"{SETTINGS_PATH.name}.corrupt.{ts}.{time.time_ns() % 1_000_000}"
            )
        try:
            os.replace(SETTINGS_PATH, dest)
            logger.warning(
                "Quarantined corrupt settings file from %s to %s; falling back to defaults.",
                SETTINGS_PATH,
                dest,
            )
        except OSError as exc:
            logger.warning(
                "Failed to quarantine corrupt settings file %s: %s; falling back to defaults.",
                SETTINGS_PATH,
                exc,
            )

    def load(self) -> dict:
        with self._lock:
            try:
                raw_text = SETTINGS_PATH.read_text()
                data = json.loads(raw_text)
                if not isinstance(data, dict):
                    raise json.JSONDecodeError("settings root must be a JSON object", raw_text, 0)
            except json.JSONDecodeError:
                self._quarantine_corrupt_file()
                defaults = _default_settings_dict()
                atomic_write_json(SETTINGS_PATH, defaults, mode=SECRET_FILE_MODE)
                return defaults
            except FileNotFoundError:
                defaults = _default_settings_dict()
                atomic_write_json(SETTINGS_PATH, defaults, mode=SECRET_FILE_MODE)
                return defaults

            if "features" in data and isinstance(data["features"], dict):
                data["features"] = _normalize_features(data["features"])
            # One-shot migration: the setting used to be called
            # ``morning_briefing_enabled`` and the dashboard widget id used
            # to be ``morning_briefing``. Carry the old user values over to
            # the new keys, drop the old ones, and rewrite the file in place
            # so future loads skip this branch.
            data, migrated = _migrate_briefing_keys(data)
            data, quiet_hours_migrated = _migrate_quiet_hours_key(data)
            # One-shot migration: promote any historically default-False
            # feature (Automations, etc.) to True so every system feature
            # is on by default for existing users. Subsequent user toggles
            # are preserved via the ``features_default_on_migrated`` flag.
            data, features_migrated = _migrate_feature_defaults_all_true(data)
            data, gemini_provider_migrated = _migrate_gemini_default_provider(data)
            blocked_stripped = False
            for blocked_key in _BLOCKED_SETTINGS_KEYS:
                if blocked_key in data:
                    data.pop(blocked_key, None)
                    blocked_stripped = True
            if (
                migrated
                or features_migrated
                or quiet_hours_migrated
                or gemini_provider_migrated
                or blocked_stripped
            ):
                atomic_write_json(SETTINGS_PATH, data, mode=SECRET_FILE_MODE)
            # Backfill any fields missing from an older settings.json with the
            # pydantic schema defaults. This is how new server-backed settings
            # like ``tour_complete`` show up for users who were onboarded before
            # the field existed, without rewriting their file on disk. New
            # writes (``save`` / ``update``) still carry only what the caller
            # passed plus what was already on disk.
            defaults = _default_settings_dict()
            for key, default_value in defaults.items():
                if key not in data:
                    data[key] = default_value
            data["agent_permission_mode"] = normalize_agent_permission_mode(
                data.get("agent_permission_mode")
            )
            data["claude_pathway"] = normalize_claude_pathway(
                data.get("claude_pathway")
            )
            data["spec_completion_policy"] = _normalize_spec_completion_policy(
                data.get("spec_completion_policy")
            )
            data["auto_create_spec_from_plans"] = _normalize_auto_create_spec_from_plans(
                data.get("auto_create_spec_from_plans")
            )
            data["review_gate_enabled"] = _normalize_review_gate_enabled(
                data.get("review_gate_enabled")
            )
            data["review_gate_reviewer"] = _normalize_review_gate_reviewer(
                data.get("review_gate_reviewer")
            )
            data["review_gate_max_revisions"] = _normalize_review_gate_max_revisions(
                data.get("review_gate_max_revisions")
            )
            data["review_gate_visual_preview_enabled"] = _normalize_review_gate_enabled(
                data.get("review_gate_visual_preview_enabled")
            )
            data["review_gate_preview_url"] = _normalize_review_gate_preview_url(
                data.get("review_gate_preview_url")
            )
            data["keep_awake_on_ac"] = bool(data.get("keep_awake_on_ac", False))
            return data

    def save(self, data: dict):
        with self._lock:
            cleaned = dict(data)
            for blocked_key in _BLOCKED_SETTINGS_KEYS:
                cleaned.pop(blocked_key, None)
            if "features" in cleaned and isinstance(cleaned["features"], dict):
                cleaned["features"] = _normalize_features(cleaned["features"])
            if "quiet_hours" in cleaned:
                legacy_qh = cleaned.pop("quiet_hours", None)
                if "quiet_hours_enabled" not in cleaned and isinstance(legacy_qh, bool):
                    cleaned["quiet_hours_enabled"] = legacy_qh
            atomic_write_json(SETTINGS_PATH, cleaned, mode=SECRET_FILE_MODE)

    def get(self, key: str, default=None):
        return self.load().get(key, default)

    def update(self, partial: dict):
        with self._lock:
            current = self.load()
            patch_data = dict(partial)
            for blocked_key in _BLOCKED_SETTINGS_KEYS:
                patch_data.pop(blocked_key, None)
                current.pop(blocked_key, None)
            if "features" in patch_data and isinstance(patch_data["features"], dict):
                patch_data["features"] = _normalize_features(patch_data["features"])
            if "quiet_hours" in patch_data:
                legacy_qh = patch_data.pop("quiet_hours", None)
                if "quiet_hours_enabled" not in patch_data and isinstance(legacy_qh, bool):
                    patch_data["quiet_hours_enabled"] = legacy_qh
            if "agent_permission_mode" in patch_data:
                raw_mode = patch_data["agent_permission_mode"]
                if not isinstance(raw_mode, str) or raw_mode.strip() not in VALID_AGENT_PERMISSION_MODES:
                    raise ValueError(
                        "agent_permission_mode must be 'autonomous' or 'ask_before_edits'"
                    )
                patch_data["agent_permission_mode"] = raw_mode.strip()
            if "claude_pathway" in patch_data:
                raw_cp = patch_data["claude_pathway"]
                if not isinstance(raw_cp, str) or raw_cp.strip() not in VALID_CLAUDE_PATHWAYS:
                    raise ValueError(
                        "claude_pathway must be 'auto', 'claude_plan', 'google_plan', or 'api_key'"
                    )
                patch_data["claude_pathway"] = raw_cp.strip()
            if "spec_completion_policy" in patch_data:
                raw_policy = patch_data["spec_completion_policy"]
                if (
                    not isinstance(raw_policy, str)
                    or raw_policy.strip() not in VALID_SPEC_COMPLETION_POLICIES
                ):
                    raise ValueError(
                        "spec_completion_policy must be one of "
                        + ", ".join(repr(p) for p in VALID_SPEC_COMPLETION_POLICIES)
                    )
                patch_data["spec_completion_policy"] = raw_policy.strip()
            if "auto_create_spec_from_plans" in patch_data:
                patch_data["auto_create_spec_from_plans"] = (
                    _normalize_auto_create_spec_from_plans(
                        patch_data["auto_create_spec_from_plans"]
                    )
                )
            if "review_gate_reviewer" in patch_data:
                raw_rev = patch_data["review_gate_reviewer"]
                if raw_rev is None or (isinstance(raw_rev, str) and not raw_rev.strip()):
                    patch_data["review_gate_reviewer"] = None
                elif isinstance(raw_rev, str) and raw_rev.strip().lower() in VALID_REVIEW_GATE_REVIEWERS:
                    patch_data["review_gate_reviewer"] = raw_rev.strip().lower()
                else:
                    raise ValueError(
                        "review_gate_reviewer must be 'codex', 'gemini', 'claude', or null"
                    )
            if "review_gate_max_revisions" in patch_data:
                raw_max = patch_data["review_gate_max_revisions"]
                if isinstance(raw_max, bool) or not isinstance(raw_max, int) or not (
                    MIN_REVIEW_GATE_MAX_REVISIONS <= raw_max <= MAX_REVIEW_GATE_MAX_REVISIONS
                ):
                    raise ValueError(
                        "review_gate_max_revisions must be an integer between 0 and 5"
                    )
            if "review_gate_enabled" in patch_data:
                raw_en = patch_data["review_gate_enabled"]
                if not isinstance(raw_en, bool):
                    raise ValueError("review_gate_enabled must be a boolean")
            if "review_gate_visual_preview_enabled" in patch_data:
                raw_vp = patch_data["review_gate_visual_preview_enabled"]
                if not isinstance(raw_vp, bool):
                    raise ValueError("review_gate_visual_preview_enabled must be a boolean")
            if "review_gate_preview_url" in patch_data:
                patch_data["review_gate_preview_url"] = validate_review_gate_preview_url(
                    patch_data["review_gate_preview_url"]
                )
            if "keep_awake_on_ac" in patch_data:
                patch_data["keep_awake_on_ac"] = bool(patch_data["keep_awake_on_ac"])
            effective_enabled = patch_data.get(
                "review_gate_enabled", current.get("review_gate_enabled", False)
            )
            effective_reviewer = (
                patch_data["review_gate_reviewer"]
                if "review_gate_reviewer" in patch_data
                else current.get("review_gate_reviewer")
            )
            if effective_enabled and not effective_reviewer:
                raise ValueError(
                    "Choose a reviewer (codex, claude, or gemini) before turning on the review gate"
                )
            current.pop("quiet_hours", None)
            _deep_update(current, patch_data)
            self.save(current)

    def load_settings(self) -> dict:
        return self.load()

    def save_settings(self, partial: dict) -> None:
        self.update(partial)


settings_store = SettingsStore()


def load_settings() -> dict:
    """Load merged user settings dictionary from disk with schema defaults."""
    return settings_store.load()


def save_settings(partial: dict) -> None:
    """Persist a partial settings update safely without clobbering sibling keys."""
    settings_store.update(partial)


def get_active_repo_path() -> Path:
    """Re-export config.get_active_repo_path for callers importing from settings_store."""
    import config as _config

    return _config.get_active_repo_path()


def is_enterprise_enabled() -> bool:
    """Return True when opt-in solo Work mode is enabled.

    Checks ``YOUROS_ENTERPRISE_ENABLED`` first so CI and tests can toggle
    Work mode deterministically without mutating settings on disk.
    """
    env_override = os.environ.get("YOUROS_ENTERPRISE_ENABLED")
    if env_override is not None:
        normalized = env_override.strip().lower()
        if normalized in ("1", "true", "yes", "on"):
            return True
        if normalized in ("0", "false", "no", "off"):
            return False
    try:
        return bool(settings_store.get("enterprise_enabled", False))
    except Exception:
        return False


def is_team_mode_enabled() -> bool:
    """Return True only when Team mode is provisioned via YOUROS_TEAM_MODE_ENABLED.

    Never reads settings.json, enterprise_enabled, or enterprise.json so ordinary
    settings patches, sync pulls, or leftover org files cannot activate Team mode.
    """
    return os.environ.get("YOUROS_TEAM_MODE_ENABLED", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def get_agent_permission_mode() -> str:
    """Return the normalized personal agent_permission_mode setting."""
    try:
        raw = settings_store.get("agent_permission_mode", DEFAULT_AGENT_PERMISSION_MODE)
    except Exception:
        return DEFAULT_AGENT_PERMISSION_MODE
    return normalize_agent_permission_mode(raw)


def get_spec_completion_policy(settings: Optional[dict] = None) -> str:
    """Return the validated spec_completion_policy, defaulting to complete_on_merge."""
    if settings is not None:
        raw = settings.get("spec_completion_policy") if isinstance(settings, dict) else None
        return _normalize_spec_completion_policy(raw)
    try:
        raw = settings_store.get("spec_completion_policy", DEFAULT_SPEC_COMPLETION_POLICY)
    except Exception:
        return DEFAULT_SPEC_COMPLETION_POLICY
    return _normalize_spec_completion_policy(raw)


def is_auto_create_spec_from_plans_enabled(settings: Optional[dict] = None) -> bool:
    """Return the coerced auto_create_spec_from_plans boolean setting."""
    if settings is not None:
        raw = (
            settings.get("auto_create_spec_from_plans", DEFAULT_AUTO_CREATE_SPEC_FROM_PLANS)
            if isinstance(settings, dict)
            else DEFAULT_AUTO_CREATE_SPEC_FROM_PLANS
        )
        return _normalize_auto_create_spec_from_plans(raw)
    try:
        raw = settings_store.get(
            "auto_create_spec_from_plans", DEFAULT_AUTO_CREATE_SPEC_FROM_PLANS
        )
    except Exception:
        return DEFAULT_AUTO_CREATE_SPEC_FROM_PLANS
    return _normalize_auto_create_spec_from_plans(raw)


def is_review_gate_enabled(settings: Optional[dict] = None) -> bool:
    """Return True when the independent pre-merge review gate is turned on."""
    if settings is not None and isinstance(settings, dict):
        return _normalize_review_gate_enabled(
            settings.get("review_gate_enabled", DEFAULT_REVIEW_GATE_ENABLED)
        )
    try:
        return _normalize_review_gate_enabled(
            settings_store.get("review_gate_enabled", DEFAULT_REVIEW_GATE_ENABLED)
        )
    except Exception:
        return DEFAULT_REVIEW_GATE_ENABLED


def get_review_gate_reviewer(settings: Optional[dict] = None) -> Optional[str]:
    """Return the configured reviewer runtime ('codex', 'claude', 'gemini') or None."""
    if settings is not None and isinstance(settings, dict):
        return _normalize_review_gate_reviewer(settings.get("review_gate_reviewer"))
    try:
        return _normalize_review_gate_reviewer(settings_store.get("review_gate_reviewer"))
    except Exception:
        return None


def get_review_gate_max_revisions(settings: Optional[dict] = None) -> int:
    """Return the allowed automatic revision rounds (0..5, default 2)."""
    if settings is not None and isinstance(settings, dict):
        return _normalize_review_gate_max_revisions(
            settings.get("review_gate_max_revisions", DEFAULT_REVIEW_GATE_MAX_REVISIONS)
        )
    try:
        return _normalize_review_gate_max_revisions(
            settings_store.get("review_gate_max_revisions", DEFAULT_REVIEW_GATE_MAX_REVISIONS)
        )
    except Exception:
        return DEFAULT_REVIEW_GATE_MAX_REVISIONS


def get_review_gate_config(settings: Optional[dict] = None) -> dict:
    """Return a normalized snapshot of all review gate settings."""
    loaded = settings if isinstance(settings, dict) else settings_store.load()
    return {
        "enabled": is_review_gate_enabled(loaded),
        "reviewer": get_review_gate_reviewer(loaded),
        "max_revisions": get_review_gate_max_revisions(loaded),
        "visual_preview_enabled": _normalize_review_gate_enabled(
            loaded.get("review_gate_visual_preview_enabled", DEFAULT_REVIEW_GATE_VISUAL_PREVIEW_ENABLED)
        ),
        "preview_url": _normalize_review_gate_preview_url(
            loaded.get("review_gate_preview_url", DEFAULT_REVIEW_GATE_PREVIEW_URL)
        ),
    }
