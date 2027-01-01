"""Per-request owner verification and one optional, single-use local exception."""
import asyncio
from collections import deque
import ctypes
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import secrets
import subprocess
import sys
from sys import platform
import threading
from time import monotonic, time

from fastapi import HTTPException

from services.remote_access import is_remote_request

logger = logging.getLogger(__name__)
ACTIONS = {
    "review.confirm": "Confirm a review requirement",
    "review.override": "Merge anyway",
    "trust.sign": "Sign HUMANFILE",
    "proxy.create": "Create a secret proxy rule",
    "proxy.edit": "Edit a secret proxy rule",
    "proxy.delete": "Delete a secret proxy rule",
    "review.policy": "Change independent review settings",
    "settings.tools": "Change tool servers",
    "settings.credentials": "Change credentials in settings",
    "secret.save": "Save or replace a secret",
    "secret.delete": "Delete a secret",
    "webhook.create": "Create a webhook",
    "webhook.edit": "Edit a webhook",
    "webhook.delete": "Delete a webhook",
    "review.disable": "Turn off independent review",
    "storage.fresh": "Start fresh without a damaged file",
    "plan.approve": "Approve a plan before running",
    "run.raise_limit": "Raise an unattended run limit",
    "run.final_approval": "Approve final run result",
    "remote.pair_full_control": "Create a full control pairing code",
    "remote.elevate_full_control": "Grant full control to a paired device",
}
STRICT_ACTIONS = frozenset(
    {
        "run.raise_limit",
        "run.final_approval",
        "remote.pair_full_control",
        "remote.elevate_full_control",
    }
)
LOCAL_HOST_DEVICES: frozenset[str] = frozenset(
    {
        "local_mac",
        "local_windows",
        "local_linux",
    }
)
STRICT_RECEIPT_TTL_SECONDS = 300
_STRICT_RECEIPTS_MAX = 512
_BURNED_NONCES_MAX = 4096
_SESSION_CHECK_TIMEOUT_SECONDS = 5.0
_APPROVE_TIMEOUT_SECONDS = 20.0

_prompt = threading.Lock()
_lock = threading.RLock()
_exception: tuple[str, float, float] | None = None
_generation = 0
_strict_receipts: dict[str, dict] = {}
_burned_nonces: set[str] = set()
_burned_nonce_order: deque[str] = deque()


def _effective_platform(plat: str | None = None) -> str:
    value = platform if plat is None else plat
    return (value or "").strip().lower()


def local_device_id(plat: str | None = None) -> str:
    p = _effective_platform(plat)
    if p == "darwin":
        return "local_mac"
    if p == "win32":
        return "local_windows"
    if p.startswith("linux"):
        return "local_linux"
    return "local_host"


def owner_actor_label(plat: str | None = None) -> str:
    p = _effective_platform(plat)
    if p == "darwin":
        return "Mac owner"
    if p == "win32":
        return "Windows owner"
    if p.startswith("linux"):
        return "Linux owner"
    return "Local owner"


def platform_metadata(plat: str | None = None) -> dict:
    p = _effective_platform(plat)
    if p == "darwin":
        return {
            "platform_label": "Mac",
            "auth_method_label": "Touch ID or your Mac password",
        }
    if p == "win32":
        return {
            "platform_label": "Windows",
            "auth_method_label": "Windows Hello or your Windows password",
        }
    if p.startswith("linux"):
        return {
            "platform_label": "Linux",
            "auth_method_label": "your Linux account password",
        }
    return {
        "platform_label": None,
        "auth_method_label": None,
    }


def _host_noun(plat: str | None = None) -> str:
    label = platform_metadata(plat)["platform_label"]
    return label if label else "this computer"


def local_host_phrase(plat: str | None = None) -> str:
    p = _effective_platform(plat)
    if p == "darwin":
        return "the local Mac"
    if p == "win32":
        return "this Windows PC"
    if p.startswith("linux"):
        return "this Linux computer"
    return "this computer"


def your_host_phrase(plat: str | None = None) -> str:
    p = _effective_platform(plat)
    if p == "darwin":
        return "your Mac"
    if p == "win32":
        return "your Windows PC"
    if p.startswith("linux"):
        return "your Linux computer"
    return "this computer"


def _is_truthy_env(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _sha256_file_hex(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _split_x500_rdns(dn: str) -> list[str]:
    """Split an RFC 4514 / X.500 DN on unquoted, unescaped commas."""
    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    i = 0
    n = len(dn)
    while i < n:
        ch = dn[i]
        if in_quotes:
            if ch == '"':
                if i + 1 < n and dn[i + 1] == '"':
                    buf.append('""')
                    i += 2
                    continue
                in_quotes = False
                buf.append(ch)
                i += 1
                continue
            if ch == "\\" and i + 1 < n:
                buf.append(ch)
                buf.append(dn[i + 1])
                i += 2
                continue
            buf.append(ch)
            i += 1
            continue

        if ch == '"':
            in_quotes = True
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(dn[i + 1])
            i += 2
            continue
        if ch == ",":
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _unescape_x500_value(raw: str) -> str:
    """Unquote and unescape a single RFC 4514 / X.500 RDN value."""
    s = (raw or "").strip()
    if not s:
        return ""
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        out: list[str] = []
        i = 1
        end = len(s) - 1
        valid_quoted = True
        while i < end:
            ch = s[i]
            if ch == '"':
                if i + 1 < end and s[i + 1] == '"':
                    out.append('"')
                    i += 2
                    continue
                valid_quoted = False
                break
            if ch == "\\" and i + 1 < end:
                out.append(s[i + 1])
                i += 2
                continue
            out.append(ch)
            i += 1
        if valid_quoted:
            return "".join(out).strip().casefold()

    out = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            out.append(s[i + 1])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out).strip().casefold()


def _parse_x500_rdns(dn: str, *, allow_unquoted_single_attr: bool = False) -> list[tuple[str, str]]:
    """Parse an RFC 4514 / X.500 DN into normalized ``(attr, value)`` pairs."""
    raw_parts = _split_x500_rdns(dn)
    if not raw_parts:
        return []
    if (
        allow_unquoted_single_attr
        and len(raw_parts) > 1
        and "=" in raw_parts[0]
        and any("=" not in part for part in raw_parts[1:])
    ):
        attr, val = dn.split("=", 1)
        clean_attr = attr.strip().casefold()
        clean_val = _unescape_x500_value(val)
        return [(clean_attr, clean_val)] if clean_attr and clean_val else []

    rdns: list[tuple[str, str]] = []
    for part in raw_parts:
        if "=" not in part:
            return []
        attr, val = part.split("=", 1)
        clean_attr = attr.strip().casefold()
        clean_val = _unescape_x500_value(val)
        if not clean_attr or not clean_val:
            return []
        rdns.append((clean_attr, clean_val))
    return rdns


def _publisher_matches(
    expected_publisher: str,
    *,
    simple_name: str = "",
    subject_dn: str = "",
) -> bool:
    """Return True when the Authenticode signer matches expected_publisher."""
    raw_exp = (expected_publisher or "").strip()
    exp = raw_exp.casefold()
    if not exp:
        return False
    simple = (simple_name or "").strip().casefold()
    dn = (subject_dn or "").strip()
    dn_cf = dn.casefold()
    if simple and simple == exp:
        return True
    if dn_cf and dn_cf == exp:
        return True
    if not dn:
        return False

    subject_rdns = _parse_x500_rdns(dn)
    if not subject_rdns:
        return False

    if "=" in raw_exp:
        expected_rdns = _parse_x500_rdns(raw_exp, allow_unquoted_single_attr=True)
        if not expected_rdns or len(expected_rdns) > len(subject_rdns):
            return False
        return all(pair in subject_rdns for pair in expected_rdns)

    exp_val = _unescape_x500_value(raw_exp)
    if not exp_val:
        return False
    return any(attr in ("cn", "o") and val == exp_val for attr, val in subject_rdns)


def _extract_windows_signer_identity(state_data: object) -> tuple[str, str]:
    """Extract (simple_display_name, subject_x500_dn) from a WinVerifyTrust state handle."""
    from ctypes import wintypes

    if not state_data:
        return ("", "")

    class CRYPT_PROVIDER_CERT(ctypes.Structure):
        _fields_ = [
            ("cbStruct", wintypes.DWORD),
            ("pCert", ctypes.c_void_p),
        ]

    wintrust = ctypes.windll.wintrust  # type: ignore[attr-defined]
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]

    wintrust.WTHelperProvDataFromStateData.argtypes = [wintypes.HANDLE]
    wintrust.WTHelperProvDataFromStateData.restype = ctypes.c_void_p

    wintrust.WTHelperGetProvSignerFromChain.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    wintrust.WTHelperGetProvSignerFromChain.restype = ctypes.c_void_p

    wintrust.WTHelperGetProvCertFromChain.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    wintrust.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(CRYPT_PROVIDER_CERT)

    crypt32.CertGetNameStringW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    crypt32.CertGetNameStringW.restype = wintypes.DWORD

    prov_data = wintrust.WTHelperProvDataFromStateData(state_data)
    if not prov_data:
        return ("", "")
    signer = wintrust.WTHelperGetProvSignerFromChain(prov_data, 0, False, 0)
    if not signer:
        return ("", "")
    prov_cert_ptr = wintrust.WTHelperGetProvCertFromChain(signer, 0)
    if not prov_cert_ptr:
        return ("", "")
    cert_ctx = prov_cert_ptr.contents.pCert
    if not cert_ctx:
        return ("", "")

    def _get_name(dw_type: int, type_para: object = None) -> str:
        cch = crypt32.CertGetNameStringW(cert_ctx, dw_type, 0, type_para, None, 0)
        if cch <= 1:
            return ""
        buf = ctypes.create_unicode_buffer(cch)
        written = crypt32.CertGetNameStringW(cert_ctx, dw_type, 0, type_para, buf, cch)
        if written <= 1:
            return ""
        return buf.value.strip()

    cert_name_rdn_type = 2
    cert_name_simple_display_type = 4
    cert_x500_name_str = wintypes.DWORD(3)

    simple_name = _get_name(cert_name_simple_display_type)
    subject_dn = _get_name(cert_name_rdn_type, ctypes.byref(cert_x500_name_str))
    return (simple_name, subject_dn)


def _verify_windows_authenticode(
    helper_path: Path,
    expected_publisher: str | None = None,
) -> bool:
    """Perform offline Windows Authenticode verification via WinVerifyTrust.

    Uses WTD_REVOCATION_CHECK_NONE and WTD_CACHE_ONLY_URL_RETRIEVAL so
    verification never blocks on network access. When ``expected_publisher``
    is provided, verifies the signer certificate subject before closing the
    WinVerifyTrust state handle. Fails closed on non-Windows or any error.
    """
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class WINTRUST_FILE_INFO(ctypes.Structure):
            _fields_ = [
                ("cbStruct", wintypes.DWORD),
                ("pcwszFilePath", wintypes.LPCWSTR),
                ("hFile", wintypes.HANDLE),
                ("pgKnownSubject", ctypes.POINTER(GUID)),
            ]

        class WINTRUST_DATA(ctypes.Structure):
            _fields_ = [
                ("cbStruct", wintypes.DWORD),
                ("pPolicyCallbackData", ctypes.c_void_p),
                ("pSIPClientData", ctypes.c_void_p),
                ("dwUIChoice", wintypes.DWORD),
                ("fdwRevocationChecks", wintypes.DWORD),
                ("dwUnionChoice", wintypes.DWORD),
                ("pFile", ctypes.POINTER(WINTRUST_FILE_INFO)),
                ("dwStateAction", wintypes.DWORD),
                ("hWVTStateData", wintypes.HANDLE),
                ("pwszURLReference", wintypes.LPCWSTR),
                ("dwProvFlags", wintypes.DWORD),
                ("dwUIContext", wintypes.DWORD),
            ]

        # WINTRUST_ACTION_GENERIC_VERIFY_V2 {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
        action_guid = GUID(
            0x00AAC56B,
            0xCD44,
            0x11D0,
            (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
        )
        wtd_ui_none = 2
        wtd_revoke_none = 0
        wtd_choice_file = 1
        wtd_stateaction_verify = 1
        wtd_stateaction_close = 2
        wtd_revocation_check_none = 0x00000010
        wtd_cache_only_url_retrieval = 0x00001000

        file_info = WINTRUST_FILE_INFO(
            ctypes.sizeof(WINTRUST_FILE_INFO),
            str(helper_path),
            None,
            None,
        )
        wtd = WINTRUST_DATA(
            ctypes.sizeof(WINTRUST_DATA),
            None,
            None,
            wtd_ui_none,
            wtd_revoke_none,
            wtd_choice_file,
            ctypes.pointer(file_info),
            wtd_stateaction_verify,
            None,
            None,
            wtd_revocation_check_none | wtd_cache_only_url_retrieval,
            0,
        )
        wintrust = ctypes.windll.wintrust  # type: ignore[attr-defined]
        wintrust.WinVerifyTrust.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(GUID),
            ctypes.POINTER(WINTRUST_DATA),
        ]
        wintrust.WinVerifyTrust.restype = ctypes.c_long
        status = wintrust.WinVerifyTrust(
            None,
            ctypes.byref(action_guid),
            ctypes.byref(wtd),
        )
        try:
            if int(status) != 0:
                return False
            if expected_publisher is not None and expected_publisher.strip():
                simple_name, subject_dn = _extract_windows_signer_identity(wtd.hWVTStateData)
                return _publisher_matches(
                    expected_publisher,
                    simple_name=simple_name,
                    subject_dn=subject_dn,
                )
            return True
        finally:
            wtd.dwStateAction = wtd_stateaction_close
            wintrust.WinVerifyTrust(
                None,
                ctypes.byref(action_guid),
                ctypes.byref(wtd),
            )
    except Exception:
        return False


def _candidate_bundle_roots() -> list[Path]:
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(raw: Path | str | None) -> None:
        if not raw:
            return
        try:
            resolved = Path(raw).resolve()
        except OSError:
            return
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            candidates.append(resolved)

    _add(os.environ.get("YOUROS_APP_INSTALL_DIR", "").strip() or None)
    _add(Path(__file__).resolve().parents[2])
    bin_dir = os.environ.get("YOUROS_BIN_DIR", "").strip()
    if bin_dir:
        try:
            _add(Path(bin_dir).resolve().parent.parent)
        except OSError:
            pass
    return candidates


def resolve_bundled_helper() -> tuple[Path, str] | None:
    """Locate and integrity-verify the bundled native approval helper.

    Reads ``bundle-manifest.json`` from the bundle root, verifies no path
    traversal, checks SHA-256 in constant time, and on Windows runs offline
    Authenticode verification when required by environment configuration.
    """
    for root in _candidate_bundle_roots():
        manifest_path = root / "bundle-manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(manifest, dict):
            return None
        relpath = manifest.get("approval_helper_relpath")
        expected_sha = manifest.get("approval_helper_sha256")
        if not isinstance(relpath, str) or not relpath.strip():
            return None
        if not isinstance(expected_sha, str) or len(expected_sha.strip()) != 64:
            return None
        expected_hex = expected_sha.strip().lower()
        try:
            bytes.fromhex(expected_hex)
        except ValueError:
            return None

        try:
            helper_path = (root / relpath).resolve()
        except OSError:
            return None
        if not helper_path.is_relative_to(root) or not helper_path.is_file():
            return None

        try:
            actual_hex = _sha256_file_hex(helper_path).lower()
        except OSError:
            return None
        if not hmac.compare_digest(actual_hex, expected_hex):
            logger.warning("Approval helper SHA-256 mismatch at %s", helper_path)
            return None

        if _effective_platform() == "win32":
            raw_manifest_publisher = manifest.get("approval_helper_publisher")
            if raw_manifest_publisher is not None and not isinstance(raw_manifest_publisher, str):
                return None
            manifest_publisher = (raw_manifest_publisher or "").strip()
            env_publisher = (
                os.environ.get("YOUROS_APPROVAL_HELPER_PUBLISHER", "").strip()
                or os.environ.get("YOUROS_AUTHENTICODE_PUBLISHER", "").strip()
            )
            expected_publisher = env_publisher or manifest_publisher or None
            is_public_release = str(manifest.get("mode") or "").strip().lower() == "public-release"
            require_signed = (
                is_public_release
                or _is_truthy_env(os.environ.get("YOUROS_REQUIRE_SIGNED_HELPER"))
                or bool(expected_publisher)
            )
            if is_public_release and not expected_publisher:
                logger.warning("Public-release Windows bundle is missing approval_helper_publisher")
                return None
            if require_signed and not _verify_windows_authenticode(
                helper_path,
                expected_publisher=expected_publisher,
            ):
                logger.warning("Approval helper Authenticode verification failed at %s", helper_path)
                return None

        return (helper_path, expected_hex)
    return None


def _run_helper_json(
    helper_path: Path,
    args: list[str],
    payload: dict | None = None,
    *,
    timeout: float = _APPROVE_TIMEOUT_SECONDS,
) -> tuple[int, dict | None]:
    kwargs: dict = {
        "input": json.dumps(payload).encode("utf-8") if payload is not None else b"",
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
        "check": False,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    proc = subprocess.run([str(helper_path), *args], **kwargs)
    parsed: dict | None = None
    raw_out = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    if raw_out:
        try:
            obj = json.loads(raw_out)
            if isinstance(obj, dict):
                parsed = obj
        except ValueError:
            parsed = None
    if proc.returncode == 0 and parsed is None:
        raise RuntimeError("approval helper returned invalid JSON")
    if proc.returncode not in (0, 1, 2, 3):
        raise RuntimeError(f"approval helper exited with code {proc.returncode}")
    return (proc.returncode, parsed)


def _check_helper_session(helper_path: Path) -> tuple[bool, bool]:
    """Return ``(supported, unlocked)`` from the helper's ``--check-session``."""
    try:
        rc, data = _run_helper_json(
            helper_path,
            ["--check-session"],
            payload=None,
            timeout=_SESSION_CHECK_TIMEOUT_SECONDS,
        )
    except Exception:
        return (False, False)
    if rc == 3:
        return (False, False)
    if isinstance(data, dict):
        supported = data.get("supported") is True
        unlocked = bool(data.get("unlocked", data.get("active_console", False))) and rc == 0
        return (supported, unlocked)
    if rc == 2:
        return (True, False)
    return (False, False)


def is_supported() -> bool:
    p = _effective_platform()
    if p == "darwin":
        return True
    if p == "win32" or p.startswith("linux"):
        resolved = resolve_bundled_helper()
        if resolved is None:
            return False
        helper_path, _digest = resolved
        supported, _unlocked = _check_helper_session(helper_path)
        return supported
    return False


def _active_console() -> bool:
    p = _effective_platform()
    if p == "darwin":
        try:
            from Quartz import CGSessionCopyCurrentDictionary
            session = CGSessionCopyCurrentDictionary()
            return bool(session and session.get("kCGSSessionOnConsoleKey")
                        and session.get("kCGSessionLoginDoneKey")
                        and not session.get("CGSSessionScreenIsLocked"))
        except Exception:
            return False
    if p == "win32" or p.startswith("linux"):
        resolved = resolve_bundled_helper()
        if resolved is None:
            return False
        helper_path, _digest = resolved
        supported, unlocked = _check_helper_session(helper_path)
        return supported and unlocked
    return False


_DEFAULT_ACTIVE_CONSOLE = _active_console


def _authenticate(reason: str) -> bool:
    from LocalAuthentication import LAContext, LAPolicyDeviceOwnerAuthentication

    ctx = LAContext.alloc().init()
    done = threading.Event()
    accepted = False

    def reply(success, error):
        nonlocal accepted
        accepted = bool(success) and error is None
        done.set()

    try:
        ctx.setTouchIDAuthenticationAllowableReuseDuration_(0)
        ctx.evaluatePolicy_localizedReason_reply_(LAPolicyDeviceOwnerAuthentication, reason, reply)
        return done.wait(20) and accepted
    finally:
        ctx.invalidate()


def _burn_nonce(nonce: str) -> None:
    with _lock:
        if nonce in _burned_nonces:
            return
        _burned_nonces.add(nonce)
        _burned_nonce_order.append(nonce)
        while len(_burned_nonce_order) > _BURNED_NONCES_MAX:
            oldest = _burned_nonce_order.popleft()
            _burned_nonces.discard(oldest)


def _is_nonce_burned(nonce: str) -> bool:
    with _lock:
        return nonce in _burned_nonces


def _local():
    if is_remote_request():
        raise HTTPException(403, f"This action requires {local_host_phrase()}.")


def _verify(reason: str, *, action: str | None = None, target: str | None = None):
    p = _effective_platform()
    if p == "darwin":
        if not _prompt.acquire(blocking=False):
            raise HTTPException(409, "Another Mac approval is pending.")
        try:
            if not _active_console():
                raise HTTPException(403, "Unlock the Mac to approve this action. Mac authentication is required.")
            try:
                accepted = _authenticate(reason)
            except Exception as exc:
                raise HTTPException(503, "Mac authentication is unavailable.") from exc
            if not accepted or not _active_console():
                raise HTTPException(403, "Mac approval was denied or timed out.")
        finally:
            _prompt.release()
        return

    if p == "win32" or p.startswith("linux"):
        host = _host_noun(p)
        resolved = resolve_bundled_helper()
        if resolved is None:
            raise HTTPException(
                503,
                f"This action requires {host} owner verification. The bundled approval helper is missing or could not be verified.",
            )
        helper_path, _expected_sha = resolved
        if not _prompt.acquire(blocking=False):
            raise HTTPException(409, f"Another {host} approval is pending.")
        try:
            if _active_console is _DEFAULT_ACTIVE_CONSOLE:
                supported, unlocked = _check_helper_session(helper_path)
                if not supported:
                    raise HTTPException(
                        503,
                        f"This action requires {host} owner verification. Native approval is unavailable in this environment.",
                    )
                if not unlocked:
                    raise HTTPException(
                        403,
                        f"Unlock {host} to approve this action. {host} authentication is required.",
                    )
            elif not _active_console():
                raise HTTPException(
                    403,
                    f"Unlock {host} to approve this action. {host} authentication is required.",
                )

            nonce = secrets.token_hex(24)
            eff_action = (action or "owner.approve").strip()
            target_source = target if target is not None else reason
            target_hash = f"sha256:{hashlib.sha256(target_source.encode('utf-8')).hexdigest()}"
            req_payload = {
                "action": eff_action,
                "target_hash": target_hash,
                "nonce": nonce,
                "display_reason": reason,
            }
            try:
                try:
                    rc, resp = _run_helper_json(
                        helper_path,
                        ["--approve"],
                        payload=req_payload,
                        timeout=_APPROVE_TIMEOUT_SECONDS,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise HTTPException(403, f"{host} approval was denied or timed out.") from exc
                except Exception as exc:
                    raise HTTPException(503, f"{host} authentication is unavailable.") from exc

                outcome = str((resp or {}).get("outcome") or "").strip().lower()
                if rc == 3 or outcome == "unsupported":
                    raise HTTPException(503, f"{host} authentication is unavailable.")
                if rc in (1, 2) or outcome != "approved" or not isinstance(resp, dict):
                    raise HTTPException(403, f"{host} approval was denied or timed out.")

                echoed_action = str(resp.get("action") or "")
                echoed_target_hash = str(resp.get("target_hash") or "")
                echoed_nonce = str(resp.get("nonce") or "")
                if (
                    _is_nonce_burned(nonce)
                    or not hmac.compare_digest(echoed_action, eff_action)
                    or not hmac.compare_digest(echoed_target_hash, target_hash)
                    or not hmac.compare_digest(echoed_nonce, nonce)
                ):
                    raise HTTPException(403, f"{host} approval verification failed.")

                if _active_console is not _DEFAULT_ACTIVE_CONSOLE and not _active_console():
                    raise HTTPException(403, f"{host} approval was denied or timed out.")
            finally:
                _burn_nonce(nonce)
        finally:
            _prompt.release()
        return

    raise HTTPException(
        503,
        "This action requires local owner verification. It is unavailable on this platform.",
    )


def status() -> dict:
    global _exception
    _local()
    with _lock:
        exc = _exception
        if not exc:
            return {"action": None, "seconds": 0}
        action, wall, steady = exc
        left = min(wall - time(), steady - monotonic())
        if left <= 0:
            logger.info("Approval exception expired for %s", action)
            _exception = None
            return {"action": None, "seconds": 0}
        gen = _generation

    # Release _lock while checking active console so helper subprocesses never block other callers.
    active = _active_console()

    with _lock:
        if not active:
            if _exception == exc and _generation == gen:
                logger.info("Approval exception expired for %s", action)
                _exception = None
            return {"action": None, "seconds": 0}
        if _exception != exc or _generation != gen:
            if not _exception:
                return {"action": None, "seconds": 0}
            cur_action, cur_wall, cur_steady = _exception
            cur_left = min(cur_wall - time(), cur_steady - monotonic())
            if cur_left > 0:
                return {"action": cur_action, "seconds": math.ceil(cur_left)}
            _exception = None
            return {"action": None, "seconds": 0}
        left = min(wall - time(), steady - monotonic())
        if left > 0:
            return {"action": action, "seconds": math.ceil(left)}
        logger.info("Approval exception expired for %s", action)
        _exception = None
        return {"action": None, "seconds": 0}


def revoke() -> dict:
    global _exception, _generation
    _local()
    with _lock:
        _generation += 1
        if _exception:
            logger.info("Approval exception revoked for %s", _exception[0])
        _exception = None
    return {"action": None, "seconds": 0, **platform_metadata()}


async def grant(action: str) -> dict:
    global _exception
    _local()
    if action not in ACTIONS:
        raise HTTPException(422, "Select one supported action.")
    if action in STRICT_ACTIONS:
        raise HTTPException(403, "One-time exceptions cannot be granted for strict owner approvals.")
    with _lock:
        generation = _generation
    await asyncio.to_thread(
        _verify,
        f"Allow ANY local app or agent to do this once within five minutes without asking again: {ACTIONS[action]}",
        action=action,
        target="one-time-exception",
    )
    with _lock:
        if generation != _generation:
            raise HTTPException(409, "The exception was revoked during approval.")
        _exception = (action, time() + 300, monotonic() + 300)
        logger.info("Approval exception granted for %s", action)
        return {"action": action, "seconds": 300, **platform_metadata()}


def _format_reason(reason: str) -> str:
    if not reason.isprintable():
        raise HTTPException(400, "The approval details contain hidden characters.")
    if len(reason) > 350:
        digest = hashlib.sha256(reason.encode()).hexdigest()
        reason = f"{reason[:205]}...{reason[-60:]} (SHA256 {digest})"
    return reason


async def authorize(action: str, target: str) -> str:
    global _exception
    _local()
    if action not in ACTIONS:
        raise HTTPException(422, "Select one supported action.")
    reason = _format_reason(f"{ACTIONS[action]}: {target}")
    if action not in STRICT_ACTIONS:
        candidate = None
        gen = -1
        with _lock:
            if _exception and _exception[0] == action:
                _act, wall, steady = _exception
                if min(wall - time(), steady - monotonic()) > 0:
                    candidate = _exception
                    gen = _generation
                else:
                    logger.info("Approval exception expired for %s", action)
                    _exception = None
        if candidate is not None:
            active = await asyncio.to_thread(_active_console)
            with _lock:
                if active and _exception == candidate and _generation == gen:
                    _act, wall, steady = candidate
                    if min(wall - time(), steady - monotonic()) > 0:
                        _exception = None
                        logger.info("Approval exception consumed for %s", action)
                        return "One-time exception"
                    logger.info("Approval exception expired for %s", action)
                    _exception = None
                elif not active and _exception == candidate and _generation == gen:
                    logger.info("Approval exception expired for %s", action)
                    _exception = None
    await asyncio.to_thread(_verify, reason, action=action, target=target)
    actor = owner_actor_label()
    logger.info("%s approved %s", actor, action)
    return actor


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _public_receipt(record: dict) -> dict:
    out = {
        "receipt_id": record["receipt_id"],
        "action": record["action"],
        "run_id": record["run_id"],
        "binding_value": record["binding_value"],
        "approved_by_device": record["approved_by_device"],
        "approved_at": record["approved_at"],
        "expires_at": record["expires_at"],
        "consumed": bool(record["consumed"]),
    }
    if record.get("consumed_at"):
        out["consumed_at"] = record["consumed_at"]
    return out


def _prune_strict_receipts_locked(now_wall: float, now_mono: float) -> None:
    expired_ids = [
        rid
        for rid, rec in _strict_receipts.items()
        if now_wall >= rec["wall_expires"] or now_mono >= rec["mono_expires"]
    ]
    for rid in expired_ids:
        _strict_receipts.pop(rid, None)
    while len(_strict_receipts) >= _STRICT_RECEIPTS_MAX:
        oldest_id = next(iter(_strict_receipts))
        _strict_receipts.pop(oldest_id, None)


async def authorize_strict(
    action: str,
    target: str,
    *,
    run_id: str,
    binding_value: str,
    ttl_seconds: int = STRICT_RECEIPT_TTL_SECONDS,
) -> dict:
    """Require live local owner verification and mint a bound single-use receipt.

    Never consults or consumes the 5-minute one-time ``_exception``.
    """
    _local()
    if action not in ACTIONS:
        raise HTTPException(422, "Select one supported action.")
    clean_run_id = (run_id or "").strip() if isinstance(run_id, str) else ""
    clean_binding = (binding_value or "").strip() if isinstance(binding_value, str) else ""
    if not clean_run_id or not clean_binding:
        raise HTTPException(422, "Strict approval requires a non-empty run_id and binding_value.")

    bound_target = f"{target} (run {clean_run_id}, {clean_binding})"
    reason = _format_reason(f"{ACTIONS[action]}: {bound_target}")
    await asyncio.to_thread(_verify, reason, action=action, target=bound_target)

    ttl = max(1, int(ttl_seconds))
    device_id = local_device_id()
    actor = owner_actor_label()
    with _lock:
        now_wall = time()
        now_mono = monotonic()
        _prune_strict_receipts_locked(now_wall, now_mono)
        receipt_id = f"apr_{secrets.token_urlsafe(24)}"
        record = {
            "receipt_id": receipt_id,
            "action": action,
            "run_id": clean_run_id,
            "binding_value": clean_binding,
            "approved_by_device": device_id,
            "approved_at": _iso_utc(now_wall),
            "expires_at": _iso_utc(now_wall + ttl),
            "wall_expires": now_wall + ttl,
            "mono_expires": now_mono + ttl,
            "consumed": False,
            "consumed_at": None,
        }
        _strict_receipts[receipt_id] = record
        logger.info("%s minted strict approval receipt %s for %s on run %s", actor, receipt_id, action, clean_run_id)
        return _public_receipt(record)


def consume_strict_approval_receipt(
    receipt_id: str,
    *,
    action: str,
    run_id: str,
    binding_value: str,
) -> dict:
    """Validate and atomically consume a single-use strict local owner approval receipt."""
    _local()
    clean_id = (receipt_id or "").strip() if isinstance(receipt_id, str) else ""
    if not clean_id:
        raise HTTPException(403, "Approval receipt is missing or invalid.")
    expected_action = (action or "").strip() if isinstance(action, str) else ""
    expected_run_id = (run_id or "").strip() if isinstance(run_id, str) else ""
    expected_binding = (binding_value or "").strip() if isinstance(binding_value, str) else ""

    with _lock:
        record = _strict_receipts.get(clean_id)
        if record is None:
            raise HTTPException(403, "Approval receipt is missing or invalid.")
        if record.get("consumed"):
            raise HTTPException(403, "Approval receipt has already been used.")
        now_wall = time()
        now_mono = monotonic()
        if now_wall >= record["wall_expires"] or now_mono >= record["mono_expires"]:
            _strict_receipts.pop(clean_id, None)
            raise HTTPException(403, "Approval receipt has expired.")
        if not hmac.compare_digest(record["action"], expected_action):
            raise HTTPException(403, "Approval receipt does not match this action.")
        if not hmac.compare_digest(record["run_id"], expected_run_id):
            raise HTTPException(403, "Approval receipt is tied to a different run.")
        if not hmac.compare_digest(record["binding_value"], expected_binding):
            raise HTTPException(403, "Approval receipt does not match the requested value.")

        record["consumed"] = True
        record["consumed_at"] = _iso_utc(now_wall)
        logger.info("Consumed strict approval receipt %s for %s on run %s", clean_id, expected_action, expected_run_id)
        return _public_receipt(record)
