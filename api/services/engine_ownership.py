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


def get_migration_backup_path() -> Path:
    """Return the path to the reversible engine migration backup file."""
    return _get_data_dir() / MIGRATION_BACKUP_FILENAME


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


def _extract_owner_snapshot(
    owner: dict[str, Any], *, plist_path: Optional[str] = None
) -> dict[str, Any]:
    """Extract the portable ownership metadata needed for clean rollback."""
    method = str(owner.get("install_method", "terminal"))
    resolved_plist = plist_path or owner.get("plist_path")
    if resolved_plist is None and method == "terminal" and sys.platform == "darwin":
        resolved_plist = str(
            Path.home() / "Library" / "LaunchAgents" / "com.youros.backend.plist"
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
        "plist_path": resolved_plist,
    }


def record_migration_snapshot(
    previous_owner: dict[str, Any],
    new_owner: dict[str, Any],
    *,
    previous_plist_path: Optional[str] = None,
    notes: Optional[str] = None,
) -> dict[str, Any]:
    """Save a reversible migration snapshot before switching engine ownership.

    Persists previous owner metadata (executable, plist/install method,
    protocol, port, version) to ``engine_migration_backup.json`` with strict
    ``0600`` permissions so users can revert cleanly.
    """
    prev_meta = _extract_owner_snapshot(previous_owner, plist_path=previous_plist_path)
    new_meta = _extract_owner_snapshot(new_owner)

    prev_method = prev_meta["install_method"]
    prev_proto = str(prev_meta["protocol"]).upper()
    prev_port = prev_meta["port"]

    rollback_steps = [
        f"Stop the active {new_meta['install_method']} engine service.",
        f"Restore the previous {prev_method} engine ownership record ({prev_proto} on port {prev_port}).",
    ]
    if prev_meta.get("plist_path"):
        rollback_steps.append(
            f"Reload the saved launchd service at {prev_meta['plist_path']}."
        )
    elif prev_meta.get("executable_path"):
        rollback_steps.append(
            f"Restart the previous engine executable at {prev_meta['executable_path']}."
        )

    snapshot: dict[str, Any] = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "reversible": True,
        "previous_owner": prev_meta,
        "new_owner": new_meta,
        "rollback_steps": rollback_steps,
        "notes": notes or "",
    }
    atomic_write_json(get_migration_backup_path(), snapshot, mode=SECRET_FILE_MODE)
    return snapshot


def get_rollback_plan() -> Optional[dict[str, Any]]:
    """Return the saved reversible rollback plan, or None if none exists."""
    backup_path = get_migration_backup_path()
    if not backup_path.is_file():
        return None
    try:
        data = json.loads(backup_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("previous_owner"), dict):
        return None

    prev = data["previous_owner"]
    prev_method = prev.get("install_method", "terminal")
    prev_proto = str(prev.get("protocol", "http")).upper()
    prev_port = prev.get("port", DEFAULT_ENGINE_PORT)
    prev_version = prev.get("version", "unknown")

    return {
        **data,
        "backup_path": str(backup_path),
        "summary": (
            f"Reversible rollback available to restore the previous {prev_method} engine "
            f"(version {prev_version}, {prev_proto} on port {prev_port})."
        ),
    }
