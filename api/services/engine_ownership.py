"""Authoritative engine ownership record, verified identity, and reversible migration.

Maintains a single engine ownership record at ``~/.youros/engine_owner.json``
(honoring ``YOUROS_DATA_DIR`` / ``app_paths.get_data_dir()`` / ``YOUROS_HOME``)
so the Mac app and Terminal installs always verify which engine owns local
state instead of trusting a generic HTTP 200 on ``/api/health``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from services import app_paths
from services.atomic_io import SECRET_FILE_MODE, atomic_write_json, atomic_write_text
from services.youros_paths import youros_home

ENGINE_SERVICE_NAME = "youros-engine"
ENGINE_API_SCHEMA_VERSION = 1
MIGRATION_BACKUP_SCHEMA_VERSION = 2
OWNER_RECORD_FILENAME = "engine_owner.json"
MIGRATION_BACKUP_FILENAME = "engine_migration_backup.json"
AUTH_SECRET_FILENAME = "engine_auth_secret"
DEFAULT_ENGINE_PORT = 8000

_CHALLENGE_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}\Z", re.ASCII)

VALID_INSTALL_METHODS = frozenset({"terminal", "mac_app", "windows_app", "linux_app"})
_DESKTOP_INSTALL_METHODS = frozenset({"mac_app", "windows_app", "linux_app"})
_INSTALL_METHOD_LABELS = {
    "terminal": "Terminal",
    "mac_app": "Mac app",
    "windows_app": "Windows app",
    "linux_app": "Linux app",
}
VALID_PROTOCOLS = frozenset({"http", "https"})

# Stable per-process identity values generated once when the backend loads.
_PROCESS_INSTANCE_ID: str = str(uuid.uuid4())
_PROCESS_STARTED_AT: str = datetime.now(timezone.utc).isoformat()
_PROCESS_STARTED_MONOTONIC: float = time.monotonic()


@dataclass
class EngineOwnerRecord:
    """Authoritative metadata describing the running yourOS engine."""

    service: str = ENGINE_SERVICE_NAME
    install_method: str = "terminal"
    version: str = "0.1.0"
    api_schema_version: int = ENGINE_API_SCHEMA_VERSION
    executable_path: str = ""
    bundle_path: Optional[str] = None
    protocol: str = "http"
    port: int = DEFAULT_ENGINE_PORT
    pid: int = 0
    instance_id: str = ""
    started_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EngineOwnerRecord":
        return cls(
            service=str(data.get("service", ENGINE_SERVICE_NAME)),
            install_method=str(data.get("install_method", "terminal")),
            version=str(data.get("version", "0.1.0")),
            api_schema_version=int(data.get("api_schema_version", ENGINE_API_SCHEMA_VERSION)),
            executable_path=str(data.get("executable_path", "")),
            bundle_path=data.get("bundle_path"),
            protocol=str(data.get("protocol", "http")),
            port=int(data.get("port", DEFAULT_ENGINE_PORT)),
            pid=int(data.get("pid", 0)),
            instance_id=str(data.get("instance_id", "")),
            started_at=str(data.get("started_at", "")),
        )


def _get_data_dir() -> Path:
    """Resolve the active yourOS data directory for engine state files.

    Precedence:
      1. ``YOUROS_DATA_DIR`` env var when explicitly set (legacy test override)
      2. ``youros_paths.youros_home()`` when ``YOUROS_HOME`` or ``MYOS_DIR`` is set
      3. ``app_paths.get_data_dir()`` if exposed by ``services.app_paths``
      4. ``youros_paths.youros_home()`` default (``~/.youros``)
    """
    override = os.environ.get("YOUROS_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if os.environ.get("YOUROS_HOME", "").strip() or os.environ.get("MYOS_DIR", "").strip():
        return youros_home()
    get_data_dir_fn = getattr(app_paths, "get_data_dir", None)
    if callable(get_data_dir_fn):
        return Path(get_data_dir_fn()).expanduser()
    return youros_home()


def get_engine_owner_path() -> Path:
    """Return the path to the authoritative engine ownership record."""
    return _get_data_dir() / OWNER_RECORD_FILENAME


def get_migration_backup_path(data_dir: Optional[Path] = None) -> Path:
    """Return the profile-scoped path to the reversible engine migration backup file."""
    base = Path(data_dir).expanduser() if data_dir is not None else _get_data_dir()
    return base / MIGRATION_BACKUP_FILENAME


def get_engine_auth_secret_path() -> Path:
    """Return the path to the 0600 shared local engine authentication secret."""
    return _get_data_dir() / AUTH_SECRET_FILENAME


def get_or_create_engine_auth_secret() -> str:
    """Load or atomically create a 64-hex-char engine auth secret with 0600 mode."""
    secret_path = get_engine_auth_secret_path()
    if secret_path.is_file():
        try:
            existing = secret_path.read_text(encoding="utf-8").strip()
            if existing:
                try:
                    if stat.S_IMODE(secret_path.stat().st_mode) != SECRET_FILE_MODE:
                        os.chmod(secret_path, SECRET_FILE_MODE)
                except OSError:
                    pass
                return existing
        except OSError:
            pass

    secret_path.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(32)
    fd, tmp_str = tempfile.mkstemp(
        dir=str(secret_path.parent),
        prefix=f".{secret_path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_str)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, SECRET_FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(f"{generated}\n".encode("utf-8"))
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass

        try:
            os.link(tmp_path, secret_path)
            tmp_path.unlink(missing_ok=True)
            return generated
        except FileExistsError:
            tmp_path.unlink(missing_ok=True)
            try:
                raced = secret_path.read_text(encoding="utf-8").strip()
                if raced:
                    try:
                        if stat.S_IMODE(secret_path.stat().st_mode) != SECRET_FILE_MODE:
                            os.chmod(secret_path, SECRET_FILE_MODE)
                    except OSError:
                        pass
                    return raced
            except OSError:
                pass
            atomic_write_text(secret_path, f"{generated}\n", mode=SECRET_FILE_MODE)
            return generated
        except OSError:
            os.replace(tmp_path, secret_path)
            return generated
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        tmp_path.unlink(missing_ok=True)
        raise


def compute_challenge_hmac(
    nonce: str,
    instance_id: str,
    port: int,
    *,
    secret: Optional[str] = None,
) -> str:
    """Compute HMAC-SHA256 over ``nonce:instance_id:port`` using the local secret."""
    if not isinstance(nonce, str) or _CHALLENGE_NONCE_RE.fullmatch(nonce) is None:
        raise ValueError(
            "Invalid challenge nonce: expected 16 to 128 ASCII URL-safe or hex characters."
        )
    if not isinstance(instance_id, str) or not instance_id.strip():
        raise ValueError("Invalid instance_id: expected a non-empty string.")
    try:
        port_int = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid port: expected an integer port.") from exc
    if not (1 <= port_int <= 65535):
        raise ValueError("Invalid port: expected a TCP port between 1 and 65535.")

    if secret is None:
        resolved_secret = get_or_create_engine_auth_secret()
    else:
        if not isinstance(secret, str) or not secret.strip():
            raise ValueError("Engine auth secret must be a non-empty string.")
        resolved_secret = secret.strip()

    message = f"{nonce}:{instance_id}:{port_int}".encode("utf-8")
    return hmac.new(
        resolved_secret.encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()


def get_uptime_seconds() -> float:
    """Return seconds elapsed since this engine process started."""
    return round(max(0.0, time.monotonic() - _PROCESS_STARTED_MONOTONIC), 3)


def _find_app_bundle_ancestor(candidate: Optional[str | Path]) -> Optional[str]:
    """Return the enclosing ``.app`` bundle path if ``candidate`` lives inside one."""
    if not candidate:
        return None
    try:
        path = Path(candidate).expanduser()
    except OSError:
        return None
    for part in (path, *path.parents):
        if part.name.endswith(".app"):
            return str(part)
    return None


def _detect_bundle_path() -> Optional[str]:
    """Detect the enclosing macOS ``.app`` bundle path if running bundled."""
    explicit = os.environ.get("YOUROS_BUNDLE_PATH", "").strip()
    if explicit:
        return str(Path(explicit).expanduser())

    for probe in (
        sys.executable,
        os.environ.get("YOUROS_APP_ASSETS_DIR", "").strip(),
        os.environ.get("YOUROS_DIST_DIR", "").strip(),
    ):
        found = _find_app_bundle_ancestor(probe)
        if found:
            return found
    return None


def _bundled_install_method_for_platform() -> str:
    """Return the desktop app install method matching the active OS."""
    if sys.platform == "win32":
        return "windows_app"
    if sys.platform.startswith("linux"):
        return "linux_app"
    return "mac_app"


def _detect_install_method(bundle_path: Optional[str] = None) -> str:
    """Determine whether this engine belongs to a Terminal install or a desktop app."""
    env_method = os.environ.get("YOUROS_INSTALL_METHOD", "").strip().lower()
    if env_method in VALID_INSTALL_METHODS:
        return env_method

    is_bundled_fn = getattr(app_paths, "is_bundled_app", None)
    if callable(is_bundled_fn):
        try:
            if bool(is_bundled_fn()):
                return _bundled_install_method_for_platform()
        except Exception:
            pass

    resolved_bundle = bundle_path if bundle_path is not None else _detect_bundle_path()
    if resolved_bundle:
        return "mac_app"
    return "terminal"


def _detect_version() -> str:
    """Read the current yourOS version from env, VERSION, or package.json."""
    env_version = os.environ.get("YOUROS_VERSION", "").strip()
    if env_version:
        return env_version

    assets_dir = app_paths.get_app_assets_dir()
    version_file = assets_dir / "VERSION"
    if version_file.is_file():
        try:
            first_line = version_file.read_text(encoding="utf-8").strip().splitlines()[0].strip()
            if first_line:
                return first_line
        except (OSError, IndexError):
            pass

    for pkg_path in (assets_dir / "app" / "package.json", assets_dir / "package.json"):
        if pkg_path.is_file():
            try:
                data = json.loads(pkg_path.read_text(encoding="utf-8"))
                pkg_version = str(data.get("version", "")).strip()
                if pkg_version:
                    return pkg_version
            except (OSError, json.JSONDecodeError, TypeError):
                pass

    return "0.1.0"


def _detect_protocol() -> str:
    """Detect whether the local engine serves HTTPS or HTTP."""
    env_proto = os.environ.get("YOUROS_PROTOCOL", "").strip().lower()
    if env_proto in VALID_PROTOCOLS:
        return env_proto

    tls_flag = os.environ.get("YOUROS_TLS_ENABLED", "").strip().lower()
    if tls_flag in ("1", "true", "yes", "on"):
        return "https"
    if tls_flag in ("0", "false", "no", "off"):
        return "http"

    data_dir = _get_data_dir()
    if (data_dir / "localhost.crt").is_file() and (data_dir / "localhost.key").is_file():
        return "https"
    return "http"


def _detect_port() -> int:
    """Detect the configured local engine port."""
    for var in ("YOUROS_PORT", "PORT", "UVICORN_PORT"):
        raw = os.environ.get(var, "").strip()
        if raw:
            try:
                port = int(raw)
                if 1 <= port <= 65535:
                    return port
            except ValueError:
                pass
    return DEFAULT_ENGINE_PORT


def _resolve_executable_path() -> str:
    """Return the resolved path of the active Python executable."""
    try:
        return str(Path(sys.executable).resolve())
    except OSError:
        return sys.executable


def build_current_identity(
    *,
    install_method: Optional[str] = None,
    version: Optional[str] = None,
    protocol: Optional[str] = None,
    port: Optional[int] = None,
    executable_path: Optional[str] = None,
    bundle_path: Optional[str] = None,
    pid: Optional[int] = None,
    instance_id: Optional[str] = None,
    started_at: Optional[str] = None,
) -> dict[str, Any]:
    """Build the verified identity record for this running engine process.

    ``instance_id`` and ``started_at`` are cached at process startup so repeated
    calls return a stable identity for the lifetime of the process.
    """
    resolved_bundle = bundle_path if bundle_path is not None else _detect_bundle_path()
    resolved_method = (
        install_method.strip().lower()
        if isinstance(install_method, str) and install_method.strip()
        else _detect_install_method(resolved_bundle)
    )
    resolved_protocol = (
        protocol.strip().lower()
        if isinstance(protocol, str) and protocol.strip()
        else _detect_protocol()
    )
    record = EngineOwnerRecord(
        service=ENGINE_SERVICE_NAME,
        install_method=resolved_method,
        version=version if version is not None else _detect_version(),
        api_schema_version=ENGINE_API_SCHEMA_VERSION,
        executable_path=(
            executable_path if executable_path is not None else _resolve_executable_path()
        ),
        bundle_path=resolved_bundle,
        protocol=resolved_protocol,
        port=int(port) if port is not None else _detect_port(),
        pid=int(pid) if pid is not None else os.getpid(),
        instance_id=instance_id if instance_id is not None else _PROCESS_INSTANCE_ID,
        started_at=started_at if started_at is not None else _PROCESS_STARTED_AT,
    )
    return record.to_dict()


def write_engine_owner_record(record: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Atomically persist the engine ownership record and ensure 0600 auth secret exists."""
    get_or_create_engine_auth_secret()
    payload = build_current_identity() if record is None else {**build_current_identity(), **record}
    owner_path = get_engine_owner_path()
    atomic_write_json(owner_path, payload, mode=SECRET_FILE_MODE)
    return payload


def read_engine_owner_record() -> Optional[dict[str, Any]]:
    """Read the engine ownership record, returning None if missing or corrupt."""
    owner_path = get_engine_owner_path()
    if not owner_path.is_file():
        return None
    try:
        data = json.loads(owner_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _is_valid_schema_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def evaluate_adoption(
    remote_identity: Optional[dict[str, Any]],
    *,
    expected_min_schema: int = ENGINE_API_SCHEMA_VERSION,
    expected_max_schema: int = ENGINE_API_SCHEMA_VERSION,
    caller_install_method: Optional[str] = None,
    caller_protocol: Optional[str] = None,
) -> dict[str, Any]:
    """Decide whether a running engine can be adopted, migrated, or rejected.

    Returns a structured decision distinguishing:
      - ``compatible_same_method``: verified yourOS engine with matching install method
      - ``migration_recommended``: verified yourOS engine owned by the other install method
      - ``incompatible_version``: verified yourOS engine with unsupported API schema version
      - ``not_youros``: unrecognized or malformed identity (never trust /api/health alone)
    """
    resolved_caller_method = (
        caller_install_method.strip().lower()
        if isinstance(caller_install_method, str) and caller_install_method.strip()
        else _detect_install_method()
    )
    resolved_caller_protocol = (
        caller_protocol.strip().lower()
        if isinstance(caller_protocol, str) and caller_protocol.strip()
        else _detect_protocol()
    )

    if not isinstance(remote_identity, dict):
        reason = "The running service did not return a valid yourOS engine identity record."
        return {
            "status": "not_youros",
            "can_adopt": False,
            "reversible_migration_available": False,
            "protocol_mismatch": False,
            "recommended_action": "refuse",
            "recommended_protocol": None,
            "caller_install_method": resolved_caller_method,
            "caller_protocol": resolved_caller_protocol,
            "remote_install_method": None,
            "remote_protocol": None,
            "remote_schema_version": None,
            "reason": reason,
            "summary": reason,
        }

    service = remote_identity.get("service")
    instance_id = remote_identity.get("instance_id")
    remote_method = remote_identity.get("install_method")
    schema_version = remote_identity.get("api_schema_version")
    raw_remote_proto = remote_identity.get("protocol")
    remote_protocol = (
        raw_remote_proto.strip().lower()
        if isinstance(raw_remote_proto, str) and raw_remote_proto.strip().lower() in VALID_PROTOCOLS
        else None
    )

    invalid_reasons: list[str] = []
    if service != ENGINE_SERVICE_NAME:
        invalid_reasons.append("missing verified service marker 'youros-engine'")
    if not isinstance(instance_id, str) or not instance_id.strip():
        invalid_reasons.append("missing non-empty instance_id")
    if not isinstance(remote_method, str) or remote_method not in VALID_INSTALL_METHODS:
        invalid_reasons.append("unrecognized install_method")
    if not _is_valid_schema_int(schema_version):
        invalid_reasons.append("missing integer api_schema_version")

    if invalid_reasons:
        detail = ", ".join(invalid_reasons)
        reason = (
            "The service listening on this port is not a verified yourOS engine "
            f"({detail}). Refusing to connect."
        )
        return {
            "status": "not_youros",
            "can_adopt": False,
            "reversible_migration_available": False,
            "protocol_mismatch": False,
            "recommended_action": "refuse",
            "recommended_protocol": None,
            "caller_install_method": resolved_caller_method,
            "caller_protocol": resolved_caller_protocol,
            "remote_install_method": remote_method if isinstance(remote_method, str) else None,
            "remote_protocol": remote_protocol,
            "remote_schema_version": schema_version if _is_valid_schema_int(schema_version) else None,
            "reason": reason,
            "summary": reason,
        }

    protocol_mismatch = bool(
        remote_protocol
        and resolved_caller_protocol
        and remote_protocol != resolved_caller_protocol
    )

    if schema_version < expected_min_schema or schema_version > expected_max_schema:
        if expected_min_schema == expected_max_schema:
            expected_label = f"version {expected_min_schema}"
        else:
            expected_label = f"versions {expected_min_schema} to {expected_max_schema}"
        if schema_version > expected_max_schema:
            recommended_action = "downgrade_blocked"
            reason = (
                f"Newer yourOS data was detected (API schema version {schema_version}, "
                f"while this app supports {expected_label}). "
                "Opening an older app version is blocked to protect your data. "
                "Please open the newer version of yourOS."
            )
        else:
            recommended_action = "upgrade_required"
            reason = (
                f"The running yourOS engine uses API schema version {schema_version}, "
                f"which is older than expected {expected_label}. "
                "Please update yourOS before connecting."
            )
        return {
            "status": "incompatible_version",
            "can_adopt": False,
            "reversible_migration_available": False,
            "protocol_mismatch": protocol_mismatch,
            "recommended_action": recommended_action,
            "recommended_protocol": remote_protocol or resolved_caller_protocol,
            "caller_install_method": resolved_caller_method,
            "caller_protocol": resolved_caller_protocol,
            "remote_install_method": remote_method,
            "remote_protocol": remote_protocol,
            "remote_schema_version": schema_version,
            "reason": reason,
            "summary": reason,
        }

    if remote_method == resolved_caller_method:
        if protocol_mismatch:
            reason = (
                f"A compatible {remote_method} yourOS engine is already running on "
                f"{remote_protocol.upper()} (local default expected "
                f"{resolved_caller_protocol.upper()}). Connect using {remote_protocol.upper()}."
            )
        else:
            reason = (
                f"A compatible {remote_method} yourOS engine is already running and "
                "can be adopted directly."
            )
        return {
            "status": "compatible_same_method",
            "can_adopt": True,
            "reversible_migration_available": False,
            "protocol_mismatch": protocol_mismatch,
            "recommended_action": "adopt",
            "recommended_protocol": remote_protocol or resolved_caller_protocol,
            "caller_install_method": resolved_caller_method,
            "caller_protocol": resolved_caller_protocol,
            "remote_install_method": remote_method,
            "remote_protocol": remote_protocol,
            "remote_schema_version": schema_version,
            "reason": reason,
            "summary": reason,
        }

    # Verified compatible yourOS engine owned by another install method.
    caller_label = _INSTALL_METHOD_LABELS.get(resolved_caller_method, resolved_caller_method)
    remote_label = _INSTALL_METHOD_LABELS.get(remote_method, remote_method)

    if remote_method == "terminal" and resolved_caller_method in _DESKTOP_INSTALL_METHODS:
        recommended_action = f"switch_to_{resolved_caller_method}"
        if protocol_mismatch:
            reason = (
                f"An existing Terminal yourOS engine is running over {remote_protocol.upper()}, "
                f"while the {caller_label} uses {resolved_caller_protocol.upper()}. "
                "Do not send plain HTTP to an HTTPS Terminal engine. "
                f"Switch to the {caller_label} engine with a reversible backup so you can revert anytime."
            )
        else:
            tray_label = "menu bar" if resolved_caller_method == "mac_app" else "system tray"
            reason = (
                "An existing Terminal yourOS engine is running. "
                f"Switch to the {caller_label} engine with a reversible backup so updates and "
                f"{tray_label} controls stay in sync."
            )
    elif resolved_caller_method == "terminal":
        recommended_action = "switch_to_terminal"
        if protocol_mismatch:
            reason = (
                f"An existing {remote_label} yourOS engine is running over {remote_protocol.upper()}, "
                f"while Terminal expects {resolved_caller_protocol.upper()}. "
                "Use a reversible migration before changing engine ownership."
            )
        else:
            reason = (
                f"An existing {remote_label} yourOS engine is running. "
                "Use a reversible migration if you want Terminal to take over ownership."
            )
    else:
        recommended_action = f"switch_to_{resolved_caller_method}"
        if protocol_mismatch:
            reason = (
                f"An existing {remote_label} yourOS engine is running over {remote_protocol.upper()}, "
                f"while the {caller_label} uses {resolved_caller_protocol.upper()}. "
                "Use a reversible migration before changing engine ownership."
            )
        else:
            reason = (
                f"An existing {remote_label} yourOS engine is running. "
                f"Use a reversible migration if you want the {caller_label} to take over ownership."
            )

    return {
        "status": "migration_recommended",
        "can_adopt": False,
        "reversible_migration_available": True,
        "protocol_mismatch": protocol_mismatch,
        "recommended_action": recommended_action,
        "recommended_protocol": remote_protocol or resolved_caller_protocol,
        "caller_install_method": resolved_caller_method,
        "caller_protocol": resolved_caller_protocol,
        "remote_install_method": remote_method,
        "remote_protocol": remote_protocol,
        "remote_schema_version": schema_version,
        "reason": reason,
        "summary": reason,
    }


MIGRATION_PHASES = (
    "backup_created",
    "terminal_stopped",
    "desktop_registered",
    "verifying",
    "completed",
    "rolled_back",
)
VALID_MIGRATION_PHASES = frozenset(MIGRATION_PHASES)


def _normalize_windows_task_prefix(prefix: str) -> str:
    cleaned = prefix.strip().replace("/", "\\")
    if not cleaned:
        return ""
    if not cleaned.startswith("\\"):
        cleaned = "\\" + cleaned
    if not cleaned.endswith("\\"):
        cleaned = cleaned + "\\"
    return cleaned


def _resolve_profile_name(
    owner: dict[str, Any], profile: Optional[str] = None
) -> str:
    raw = (
        profile
        or owner.get("profile")
        or os.environ.get("YOUROS_PROFILE", "")
        or ""
    )
    cleaned = str(raw).strip().lower()
    return "dev" if cleaned == "dev" else "prod"


def _extract_owner_snapshot(
    owner: dict[str, Any],
    *,
    plist_path: Optional[str] = None,
    windows_task_prefix: Optional[str] = None,
    windows_task_names: Optional[list[str]] = None,
    systemd_unit_name: Optional[str] = None,
    profile: Optional[str] = None,
) -> dict[str, Any]:
    """Extract portable ownership and profile-scoped service metadata for clean rollback."""
    method = str(owner.get("install_method", "terminal"))
    effective_profile = _resolve_profile_name(owner, profile=profile)
    is_dev = effective_profile == "dev"

    resolved_plist = plist_path or owner.get("plist_path")
    if resolved_plist is None and method == "terminal" and sys.platform == "darwin":
        label = "com.youros.dev.backend" if is_dev else "com.youros.backend"
        resolved_plist = str(
            Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        )

    raw_win_prefix = (
        windows_task_prefix
        if windows_task_prefix is not None
        else owner.get("windows_task_prefix")
    )
    resolved_win_prefix: Optional[str] = (
        _normalize_windows_task_prefix(str(raw_win_prefix))
        if raw_win_prefix
        else None
    )
    if resolved_win_prefix is None and sys.platform == "win32":
        resolved_win_prefix = "\\yourOS-Dev\\" if is_dev else "\\yourOS\\"

    raw_win_tasks = (
        windows_task_names
        if windows_task_names is not None
        else owner.get("windows_task_names")
    )
    if isinstance(raw_win_tasks, (list, tuple)) and raw_win_tasks:
        resolved_win_tasks = [str(item).strip() for item in raw_win_tasks if str(item).strip()]
    elif resolved_win_prefix:
        resolved_win_tasks = [
            f"{resolved_win_prefix}Backend",
            f"{resolved_win_prefix}Watchdog",
            f"{resolved_win_prefix}Restart",
        ]
    else:
        resolved_win_tasks = []

    raw_systemd_unit = (
        systemd_unit_name
        if systemd_unit_name is not None
        else owner.get("systemd_unit_name")
    )
    resolved_systemd_unit: Optional[str] = (
        str(raw_systemd_unit).strip() if raw_systemd_unit else None
    )
    if resolved_systemd_unit is None and sys.platform.startswith("linux"):
        resolved_systemd_unit = (
            "youros-engine-dev.service" if is_dev else "youros-engine.service"
        )

    return {
        "service": owner.get("service", ENGINE_SERVICE_NAME),
        "install_method": method,
        "version": owner.get("version", "0.1.0"),
        "api_schema_version": owner.get("api_schema_version", ENGINE_API_SCHEMA_VERSION),
        "executable_path": owner.get("executable_path", ""),
        "bundle_path": owner.get("bundle_path"),
        "protocol": owner.get("protocol", "http"),
        "port": owner.get("port", DEFAULT_ENGINE_PORT),
        "pid": owner.get("pid"),
        "instance_id": owner.get("instance_id", ""),
        "started_at": owner.get("started_at", ""),
        "profile": effective_profile,
        "plist_path": resolved_plist,
        "windows_task_prefix": resolved_win_prefix,
        "windows_task_names": resolved_win_tasks,
        "systemd_unit_name": resolved_systemd_unit,
    }


def _extract_service_metadata(owner_snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "plist_path": owner_snapshot.get("plist_path"),
        "windows_task_prefix": owner_snapshot.get("windows_task_prefix"),
        "windows_task_names": list(owner_snapshot.get("windows_task_names") or []),
        "systemd_unit_name": owner_snapshot.get("systemd_unit_name"),
    }


def _normalize_service_backup(
    raw: Any, fallback_owner: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    if isinstance(raw, dict):
        raw_tasks = raw.get("windows_task_names")
        tasks = (
            [str(item).strip() for item in raw_tasks if str(item).strip()]
            if isinstance(raw_tasks, (list, tuple))
            else []
        )
        return {
            "plist_path": raw.get("plist_path"),
            "windows_task_prefix": raw.get("windows_task_prefix"),
            "windows_task_names": tasks,
            "systemd_unit_name": raw.get("systemd_unit_name"),
        }
    if isinstance(fallback_owner, dict):
        return _extract_service_metadata(fallback_owner)
    return {
        "plist_path": None,
        "windows_task_prefix": None,
        "windows_task_names": [],
        "systemd_unit_name": None,
    }


def _profile_mode_for_profile(profile: str) -> str:
    return "development" if str(profile).strip().lower() in {"dev", "development"} else "release"


def _build_rollback_steps(
    prev_owner: Optional[dict[str, Any]],
    new_owner: Optional[dict[str, Any]],
    service_backup: dict[str, Any],
) -> list[str]:
    new_method_label = (
        new_owner.get("install_method", "desktop") if isinstance(new_owner, dict) else "desktop"
    )
    rollback_steps = [f"Stop the active {new_method_label} engine service."]
    if isinstance(prev_owner, dict):
        prev_method = prev_owner.get("install_method", "terminal")
        prev_proto = str(prev_owner.get("protocol", "http")).upper()
        prev_port = prev_owner.get("port", DEFAULT_ENGINE_PORT)
        rollback_steps.append(
            f"Restore the previous {prev_method} engine ownership record ({prev_proto} on port {prev_port})."
        )
    plist_path = service_backup.get("plist_path") or (
        prev_owner.get("plist_path") if isinstance(prev_owner, dict) else None
    )
    win_prefix = service_backup.get("windows_task_prefix") or (
        prev_owner.get("windows_task_prefix") if isinstance(prev_owner, dict) else None
    )
    win_tasks = service_backup.get("windows_task_names") or (
        prev_owner.get("windows_task_names") if isinstance(prev_owner, dict) else []
    )
    systemd_unit = service_backup.get("systemd_unit_name") or (
        prev_owner.get("systemd_unit_name") if isinstance(prev_owner, dict) else None
    )
    if plist_path:
        rollback_steps.append(f"Reload the saved launchd service at {plist_path}.")
    if win_prefix:
        task_list = ", ".join(win_tasks)
        rollback_steps.append(
            f"Re-enable Windows Scheduled Tasks under {win_prefix}"
            + (f" ({task_list})." if task_list else ".")
        )
    if systemd_unit:
        rollback_steps.append(f"Re-enable the saved systemd user unit {systemd_unit}.")
    if (
        not plist_path
        and not win_prefix
        and not systemd_unit
        and isinstance(prev_owner, dict)
        and prev_owner.get("executable_path")
    ):
        rollback_steps.append(
            f"Restart the previous engine executable at {prev_owner['executable_path']}."
        )
    return rollback_steps


def record_migration_snapshot(
    previous_owner: dict[str, Any],
    new_owner: Optional[dict[str, Any]] = None,
    *,
    previous_plist_path: Optional[str] = None,
    previous_windows_task_prefix: Optional[str] = None,
    previous_windows_task_names: Optional[list[str]] = None,
    previous_systemd_unit_name: Optional[str] = None,
    profile: Optional[str] = None,
    phase: str = "backup_created",
    migration_id: Optional[str] = None,
    last_error: Optional[str] = None,
    data_dir: Optional[Path] = None,
    notes: Optional[str] = None,
) -> dict[str, Any]:
    """Save a reversible, journaled migration snapshot before switching engine ownership.

    Persists previous owner metadata and profile-scoped service metadata
    (macOS ``plist_path``, Windows ``windows_task_prefix`` / ``windows_task_names``,
    and Linux ``systemd_unit_name``) to ``<data_dir>/engine_migration_backup.json``
    using ONLY the canonical unified schema_version=2 keys shared with the Rust
    desktop shell (no duplicate legacy alias keys) with strict ``0600`` permissions.
    """
    clean_phase = (phase or "").strip()
    if clean_phase not in VALID_MIGRATION_PHASES:
        raise ValueError(
            f"Unsupported migration phase '{phase}'. Expected one of: {', '.join(MIGRATION_PHASES)}."
        )

    resolved_dir = Path(data_dir).expanduser() if data_dir is not None else _get_data_dir()
    effective_profile = _resolve_profile_name(previous_owner, profile=profile)
    profile_mode = _profile_mode_for_profile(effective_profile)
    prev_meta = _extract_owner_snapshot(
        previous_owner,
        plist_path=previous_plist_path,
        windows_task_prefix=previous_windows_task_prefix,
        windows_task_names=previous_windows_task_names,
        systemd_unit_name=previous_systemd_unit_name,
        profile=effective_profile,
    )
    new_meta = (
        _extract_owner_snapshot(new_owner, profile=effective_profile)
        if isinstance(new_owner, dict)
        else None
    )
    service_backup = _extract_service_metadata(prev_meta)
    rollback_steps = _build_rollback_steps(prev_meta, new_meta, service_backup)

    now_iso = datetime.now(timezone.utc).isoformat()
    resolved_migration_id = (
        str(migration_id).strip()
        if isinstance(migration_id, str) and migration_id.strip()
        else f"mig-{uuid.uuid4().hex[:12]}"
    )
    on_disk: dict[str, Any] = {
        "schema_version": MIGRATION_BACKUP_SCHEMA_VERSION,
        "migration_id": resolved_migration_id,
        "phase": clean_phase,
        "profile_mode": profile_mode,
        "youros_home": str(resolved_dir),
        "started_at": now_iso,
        "updated_at": now_iso,
        "previous_owner": prev_meta,
        "new_owner": new_meta,
        "service_backup": service_backup,
        "phase_history": [
            {
                "phase": clean_phase,
                "at": now_iso,
                "detail": notes or "",
            }
        ],
        "last_error": str(last_error) if last_error is not None else None,
    }
    atomic_write_json(
        get_migration_backup_path(resolved_dir), on_disk, mode=SECRET_FILE_MODE
    )
    return {
        **on_disk,
        "reversible": True,
        "profile": effective_profile,
        "service_metadata": dict(service_backup),
        "rollback_steps": rollback_steps,
        "notes": notes or "",
    }


def advance_migration_phase(
    phase: str,
    *,
    detail: str = "",
    last_error: Optional[str] = None,
    data_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Advance and persist the step-by-step migration journal phase."""
    clean_phase = (phase or "").strip()
    if clean_phase not in VALID_MIGRATION_PHASES:
        raise ValueError(
            f"Unsupported migration phase '{phase}'. Expected one of: {', '.join(MIGRATION_PHASES)}."
        )

    backup_path = get_migration_backup_path(data_dir)
    if not backup_path.is_file():
        raise FileNotFoundError(f"Migration backup journal not found at {backup_path}.")
    try:
        data = json.loads(backup_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"Migration backup journal at {backup_path} is unreadable.") from exc
    if not isinstance(data, dict) or (
        not isinstance(data.get("previous_owner"), dict)
        and not isinstance(data.get("service_backup"), dict)
        and not isinstance(data.get("service_metadata"), dict)
    ):
        raise ValueError(f"Migration backup journal at {backup_path} is malformed.")

    now_iso = datetime.now(timezone.utc).isoformat()
    history = data.get("phase_history")
    if not isinstance(history, list):
        history = []
    history.append(
        {
            "phase": clean_phase,
            "at": now_iso,
            "detail": str(detail or "").strip(),
        }
    )
    prev_owner = data.get("previous_owner") if isinstance(data.get("previous_owner"), dict) else None
    new_owner = data.get("new_owner") if isinstance(data.get("new_owner"), dict) else None
    service_backup = _normalize_service_backup(
        data.get("service_backup") or data.get("service_metadata"),
        fallback_owner=prev_owner,
    )
    resolved_last_error: Optional[str]
    if last_error is not None:
        resolved_last_error = str(last_error)
    elif clean_phase == "completed":
        resolved_last_error = None
    else:
        resolved_last_error = data.get("last_error")

    canonical: dict[str, Any] = {
        "schema_version": MIGRATION_BACKUP_SCHEMA_VERSION,
        "migration_id": str(data.get("migration_id") or f"mig-{uuid.uuid4().hex[:12]}"),
        "phase": clean_phase,
        "profile_mode": str(
            data.get("profile_mode")
            or _profile_mode_for_profile(str(data.get("profile") or "prod"))
        ),
        "youros_home": str(data.get("youros_home") or data.get("data_dir") or backup_path.parent),
        "started_at": str(data.get("started_at") or data.get("created_at") or now_iso),
        "updated_at": now_iso,
        "previous_owner": prev_owner,
        "new_owner": new_owner,
        "service_backup": service_backup,
        "phase_history": history,
        "last_error": resolved_last_error,
    }
    atomic_write_json(backup_path, canonical, mode=SECRET_FILE_MODE)
    return canonical


def restore_migration_snapshot(
    *,
    data_dir: Optional[Path] = None,
    detail: str = "",
) -> Optional[dict[str, Any]]:
    """Restore previous engine ownership and mark the migration journal rolled_back."""
    resolved_dir = Path(data_dir).expanduser() if data_dir is not None else _get_data_dir()
    backup_path = get_migration_backup_path(resolved_dir)
    if not backup_path.is_file():
        return None
    try:
        data = json.loads(backup_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or (
        not isinstance(data.get("previous_owner"), dict)
        and not isinstance(data.get("service_backup"), dict)
        and not isinstance(data.get("service_metadata"), dict)
    ):
        return None

    prev = data.get("previous_owner") if isinstance(data.get("previous_owner"), dict) else None
    restored_owner: Optional[dict[str, Any]] = None
    if prev is not None:
        restored_owner = EngineOwnerRecord.from_dict(prev).to_dict()
        atomic_write_json(
            resolved_dir / OWNER_RECORD_FILENAME,
            restored_owner,
            mode=SECRET_FILE_MODE,
        )
    updated_journal = advance_migration_phase(
        "rolled_back",
        detail=detail
        or (
            "Restored previous engine ownership record."
            if restored_owner is not None
            else "Marked migration rolled back using saved service backup metadata."
        ),
        data_dir=resolved_dir,
    )
    service_backup = _normalize_service_backup(
        updated_journal.get("service_backup") or updated_journal.get("service_metadata"),
        fallback_owner=prev,
    )
    new_owner = (
        updated_journal.get("new_owner")
        if isinstance(updated_journal.get("new_owner"), dict)
        else None
    )
    rollback_steps = _build_rollback_steps(prev, new_owner, service_backup)
    return {
        "ok": True,
        "schema_version": updated_journal["schema_version"],
        "migration_id": updated_journal["migration_id"],
        "phase": updated_journal["phase"],
        "profile_mode": updated_journal["profile_mode"],
        "youros_home": updated_journal["youros_home"],
        "phase_history": updated_journal["phase_history"],
        "backup_path": str(backup_path),
        "owner_path": str(resolved_dir / OWNER_RECORD_FILENAME),
        "restored_owner": restored_owner,
        "service_backup": service_backup,
        "service_metadata": dict(service_backup),
        "rollback_steps": rollback_steps,
    }


def get_rollback_plan(*, data_dir: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """Return the saved reversible rollback plan, or None if none exists."""
    backup_path = get_migration_backup_path(data_dir)
    if not backup_path.is_file():
        return None
    try:
        data = json.loads(backup_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or (
        not isinstance(data.get("previous_owner"), dict)
        and not isinstance(data.get("service_backup"), dict)
        and not isinstance(data.get("service_metadata"), dict)
    ):
        return None

    prev = data.get("previous_owner") if isinstance(data.get("previous_owner"), dict) else None
    new_owner = data.get("new_owner") if isinstance(data.get("new_owner"), dict) else None
    service_backup = _normalize_service_backup(
        data.get("service_backup") or data.get("service_metadata"),
        fallback_owner=prev,
    )
    profile_mode = str(
        data.get("profile_mode")
        or _profile_mode_for_profile(str(data.get("profile") or "prod"))
    )
    youros_home_str = str(data.get("youros_home") or data.get("data_dir") or backup_path.parent)
    started_at = str(data.get("started_at") or data.get("created_at") or "")
    updated_at = str(data.get("updated_at") or started_at)
    rollback_steps = list(data.get("rollback_steps") or _build_rollback_steps(prev, new_owner, service_backup))

    if prev is not None:
        prev_method = prev.get("install_method", "terminal")
        prev_proto = str(prev.get("protocol", "http")).upper()
        prev_port = prev.get("port", DEFAULT_ENGINE_PORT)
        prev_version = prev.get("version", "unknown")
        summary = (
            f"Reversible rollback available to restore the previous {prev_method} engine "
            f"(version {prev_version}, {prev_proto} on port {prev_port})."
        )
    else:
        summary = (
            "Reversible rollback available to restore the previous service configuration "
            f"for profile {profile_mode}."
        )

    return {
        **data,
        "schema_version": int(data.get("schema_version") or MIGRATION_BACKUP_SCHEMA_VERSION),
        "migration_id": str(data.get("migration_id") or ""),
        "phase": data.get("phase", "backup_created"),
        "profile_mode": profile_mode,
        "youros_home": youros_home_str,
        "started_at": started_at,
        "updated_at": updated_at,
        "previous_owner": prev,
        "new_owner": new_owner,
        "service_backup": service_backup,
        "service_metadata": dict(service_backup),
        "phase_history": list(data.get("phase_history") or []),
        "last_error": data.get("last_error"),
        "reversible": bool(data.get("reversible", True)),
        "rollback_steps": rollback_steps,
        "backup_path": str(backup_path),
        "summary": summary,
    }
