"""Scoped blind-use secret proxy rule store and execution service.

Allows agents and callers to invoke strictly allowlisted HTTPS API endpoints
using credentials stored in the system keychain without ever exposing raw
secret values to the caller, response payload, headers, error strings, or logs.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlparse

import httpx

from services import secret_scanner
from services.atomic_io import SECRET_FILE_MODE, atomic_write_json, locked_json_load
from services.ostk import ostk
from services.tool_executor import (
    _SSRF_BLOCKED_HOSTNAMES,
    _is_blocked_ip,
    _pinned_request_parts,
    _resolve_fetch_target,
)
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

_PROXY_LOCK = threading.RLock()
_AUDIT_LOCK = threading.Lock()

VALID_METHODS: frozenset[str] = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
FORBIDDEN_INJECT_HEADERS: frozenset[str] = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "te",
        "trailer",
        "upgrade",
        "proxy-connection",
    }
)
ALLOWED_CALLER_HEADERS: frozenset[str] = frozenset(
    {
        "accept",
        "content-type",
        "user-agent",
        "x-github-api-version",
        "if-none-match",
    }
)
MAX_RESPONSE_BYTES = 512 * 1024
UPSTREAM_TIMEOUT_SECONDS = 20.0

_RULE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")


class SecretProxyError(Exception):
    """Base exception for secret proxy failures."""


class SecretProxyValidationError(SecretProxyError):
    """Raised when a rule or request fails input validation."""


class SecretProxyForbiddenError(SecretProxyError):
    """Raised when a request violates a rule allowlist or SSRF policy."""


class SecretProxyNotFoundError(SecretProxyError):
    """Raised when a secret proxy rule cannot be found."""


class SecretUnavailableError(SecretProxyError):
    """Raised when the referenced keychain secret is missing or empty."""


class SecretProxyUpstreamError(SecretProxyError):
    """Raised when the upstream HTTPS request fails."""


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _proxy_rules_path() -> Path:
    return youros_home() / "secret_proxy_rules.json"


def _audit_log_path() -> Path:
    return youros_home() / "logs" / "secret-proxy.jsonl"


def _load_store_locked() -> dict[str, Any]:
    data = locked_json_load(
        _proxy_rules_path(),
        lambda: {"rules": []},
        lock=_PROXY_LOCK,
    )
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        return {"rules": []}
    return data


def _save_store_locked(data: dict[str, Any]) -> None:
    atomic_write_json(_proxy_rules_path(), data, mode=SECRET_FILE_MODE)


def _validate_host_entry(raw_host: str) -> str:
    if not isinstance(raw_host, str):
        raise SecretProxyValidationError("Each allowed host must be a string.")
    host = raw_host.strip().lower()
    if not host:
        raise SecretProxyValidationError("Allowed host entries cannot be empty.")
    if any(ch in host for ch in ("*", "?", "/", ":", "@", "\\", " ", "\t", "\r", "\n")):
        raise SecretProxyValidationError(
            f"Allowed host '{raw_host}' must be an exact hostname without wildcards, schemes, paths, or ports."
        )
    if host.startswith(".") or host.endswith(".") or ".." in host:
        raise SecretProxyValidationError(f"Allowed host '{raw_host}' is not a valid hostname.")
    if host in _SSRF_BLOCKED_HOSTNAMES or host.endswith(".localhost"):
        raise SecretProxyValidationError(f"Loopback or local host '{raw_host}' is not allowed.")

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_blocked_ip(ip_obj):
            raise SecretProxyValidationError(f"Private or local IP address '{raw_host}' is not allowed.")
        return str(ip_obj)

    if not _HOSTNAME_RE.match(host):
        raise SecretProxyValidationError(f"Allowed host '{raw_host}' is not a valid hostname.")
    return host


def _validate_path_prefixes(prefixes: Optional[list[str]]) -> list[str]:
    raw_list = prefixes if prefixes is not None else ["/"]
    if not isinstance(raw_list, list) or not raw_list:
        raise SecretProxyValidationError("allowed_path_prefixes must be a non-empty list.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in raw_list:
        if not isinstance(entry, str):
            raise SecretProxyValidationError("Each path prefix must be a string.")
        prefix = entry.strip()
        if not prefix.startswith("/"):
            raise SecretProxyValidationError(f"Path prefix '{entry}' must start with '/'.")
        if ".." in prefix or "\\" in prefix or "\r" in prefix or "\n" in prefix or "\x00" in prefix:
            raise SecretProxyValidationError(f"Path prefix '{entry}' contains forbidden traversal or control characters.")
        if prefix not in seen:
            seen.add(prefix)
            cleaned.append(prefix)
    return cleaned


def _validate_methods(methods: Optional[list[str]]) -> list[str]:
    raw_list = methods if methods is not None else ["GET"]
    if not isinstance(raw_list, list) or not raw_list:
        raise SecretProxyValidationError("allowed_methods must be a non-empty list.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in raw_list:
        if not isinstance(entry, str):
            raise SecretProxyValidationError("Each allowed method must be a string.")
        method = entry.strip().upper()
        if method not in VALID_METHODS:
            raise SecretProxyValidationError(
                f"HTTP method '{entry}' is not allowed. Choose from GET, POST, PUT, PATCH, DELETE."
            )
        if method not in seen:
            seen.add(method)
            cleaned.append(method)
    return cleaned


def _validate_rule_fields(
    *,
    name: str,
    secret_name: str,
    allowed_hosts: list[str],
    allowed_path_prefixes: list[str],
    allowed_methods: list[str],
    inject_header: str,
    inject_prefix: str,
) -> dict[str, Any]:
    clean_name = (name or "").strip()
    if not clean_name or not _RULE_NAME_RE.match(clean_name):
        raise SecretProxyValidationError(
            "Rule name must be 1 to 64 characters using letters, numbers, dots, hyphens, or underscores."
        )

    clean_secret_name = (secret_name or "").strip()
    if not clean_secret_name:
        raise SecretProxyValidationError("secret_name is required.")

    if not isinstance(allowed_hosts, list) or not allowed_hosts:
        raise SecretProxyValidationError("allowed_hosts must contain at least one exact hostname.")
    clean_hosts: list[str] = []
    seen_hosts: set[str] = set()
    for h in allowed_hosts:
        validated_host = _validate_host_entry(h)
        if validated_host not in seen_hosts:
            seen_hosts.add(validated_host)
            clean_hosts.append(validated_host)

    clean_prefixes = _validate_path_prefixes(allowed_path_prefixes)
    clean_methods = _validate_methods(allowed_methods)

    clean_header = (inject_header or "").strip()
    if not clean_header or not _HEADER_NAME_RE.match(clean_header):
        raise SecretProxyValidationError("inject_header must be a valid HTTP header name.")
    if clean_header.lower() in FORBIDDEN_INJECT_HEADERS:
        raise SecretProxyValidationError(f"Header '{clean_header}' cannot be used as inject_header.")

    if not isinstance(inject_prefix, str) or "\r" in inject_prefix or "\n" in inject_prefix:
        raise SecretProxyValidationError("inject_prefix must be a single-line string.")

    return {
        "name": clean_name,
        "secret_name": clean_secret_name,
        "allowed_hosts": clean_hosts,
        "allowed_path_prefixes": clean_prefixes,
        "allowed_methods": clean_methods,
        "inject_header": clean_header,
        "inject_prefix": inject_prefix,
    }


def list_rules() -> list[dict[str, Any]]:
    with _PROXY_LOCK:
        store = _load_store_locked()
        return [dict(r) for r in store["rules"]]


def get_rule(rule_id: str) -> dict[str, Any]:
    with _PROXY_LOCK:
        store = _load_store_locked()
        for rule in store["rules"]:
            if rule.get("id") == rule_id:
                return dict(rule)
    raise SecretProxyNotFoundError(f"Secret proxy rule '{rule_id}' was not found.")


def _find_rule(rule_id: Optional[str] = None, rule_name: Optional[str] = None) -> dict[str, Any]:
    with _PROXY_LOCK:
        store = _load_store_locked()
        if rule_id:
            for rule in store["rules"]:
                if rule.get("id") == rule_id:
                    return dict(rule)
            raise SecretProxyNotFoundError(f"Secret proxy rule '{rule_id}' was not found.")
        if rule_name:
            target = rule_name.strip().lower()
            for rule in store["rules"]:
                if str(rule.get("name") or "").lower() == target:
                    return dict(rule)
            raise SecretProxyNotFoundError(f"Secret proxy rule '{rule_name}' was not found.")
    raise SecretProxyValidationError("Provide either rule_id or rule_name.")


def create_rule(
    *,
    name: str,
    secret_name: str,
    allowed_hosts: list[str],
    allowed_path_prefixes: Optional[list[str]] = None,
    allowed_methods: Optional[list[str]] = None,
    inject_header: str = "Authorization",
    inject_prefix: str = "Bearer ",
    enabled: bool = True,
) -> dict[str, Any]:
    validated = _validate_rule_fields(
        name=name,
        secret_name=secret_name,
        allowed_hosts=allowed_hosts,
        allowed_path_prefixes=allowed_path_prefixes if allowed_path_prefixes is not None else ["/"],
        allowed_methods=allowed_methods if allowed_methods is not None else ["GET"],
        inject_header=inject_header,
        inject_prefix=inject_prefix,
    )
    now_iso = _now_utc_iso()
    rule: dict[str, Any] = {
        "id": "sp_" + secrets.token_hex(6),
        **validated,
        "enabled": bool(enabled),
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    with _PROXY_LOCK:
        store = _load_store_locked()
        name_lower = validated["name"].lower()
        for existing in store["rules"]:
            if str(existing.get("name") or "").lower() == name_lower:
                raise SecretProxyValidationError(
                    f"A secret proxy rule named '{validated['name']}' already exists."
                )
        store["rules"].append(rule)
        _save_store_locked(store)
    return dict(rule)


def update_rule(rule_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    with _PROXY_LOCK:
        store = _load_store_locked()
        target: Optional[dict[str, Any]] = None
        for rule in store["rules"]:
            if rule.get("id") == rule_id:
                target = rule
                break
        if target is None:
            raise SecretProxyNotFoundError(f"Secret proxy rule '{rule_id}' was not found.")

        validated = _validate_rule_fields(
            name=updates["name"] if "name" in updates and updates["name"] is not None else target["name"],
            secret_name=(
                updates["secret_name"]
                if "secret_name" in updates and updates["secret_name"] is not None
                else target["secret_name"]
            ),
            allowed_hosts=(
                updates["allowed_hosts"]
                if "allowed_hosts" in updates and updates["allowed_hosts"] is not None
                else list(target["allowed_hosts"])
            ),
            allowed_path_prefixes=(
                updates["allowed_path_prefixes"]
                if "allowed_path_prefixes" in updates and updates["allowed_path_prefixes"] is not None
                else list(target["allowed_path_prefixes"])
            ),
            allowed_methods=(
                updates["allowed_methods"]
                if "allowed_methods" in updates and updates["allowed_methods"] is not None
                else list(target["allowed_methods"])
            ),
            inject_header=(
                updates["inject_header"]
                if "inject_header" in updates and updates["inject_header"] is not None
                else target["inject_header"]
            ),
            inject_prefix=(
                updates["inject_prefix"]
                if "inject_prefix" in updates and updates["inject_prefix"] is not None
                else target["inject_prefix"]
            ),
        )

        name_lower = validated["name"].lower()
        for existing in store["rules"]:
            if existing.get("id") != rule_id and str(existing.get("name") or "").lower() == name_lower:
                raise SecretProxyValidationError(
                    f"A secret proxy rule named '{validated['name']}' already exists."
                )

        target.update(validated)
        if "enabled" in updates and updates["enabled"] is not None:
            target["enabled"] = bool(updates["enabled"])
        target["updated_at"] = _now_utc_iso()
        _save_store_locked(store)
        return dict(target)


def delete_rule(rule_id: str) -> dict[str, Any]:
    with _PROXY_LOCK:
        store = _load_store_locked()
        remaining = [r for r in store["rules"] if r.get("id") != rule_id]
        if len(remaining) == len(store["rules"]):
            raise SecretProxyNotFoundError(f"Secret proxy rule '{rule_id}' was not found.")
        store["rules"] = remaining
        _save_store_locked(store)
    return {"ok": True, "deleted_id": rule_id}


# ---------------------------------------------------------------------------
# Scrubbing and audit logging
# ---------------------------------------------------------------------------


def scrub_secret_material(text: str, raw_secret: str) -> str:
    """Strip exact, URL-encoded, base64-encoded, and scanner-matched secrets from text."""
    if not text:
        return ""
    scrubbed = text
    if raw_secret:
        variants: list[str] = []
        raw_bytes = raw_secret.encode("utf-8")
        candidates = (
            raw_secret,
            urllib.parse.quote(raw_secret, safe=""),
            urllib.parse.quote_plus(raw_secret),
            base64.b64encode(raw_bytes).decode("ascii"),
            base64.urlsafe_b64encode(raw_bytes).decode("ascii"),
        )
        for item in candidates:
            if item and item not in variants:
                variants.append(item)
        # Replace longest variants first so overlapping encodings leave no fragments.
        variants.sort(key=len, reverse=True)
        for item in variants:
            if item in scrubbed:
                scrubbed = scrubbed.replace(item, "[REDACTED:proxy_secret]")
    return secret_scanner.redact_secrets(scrubbed)


def _write_audit_entry(
    *,
    rule_id: str,
    rule_name: str,
    host: str,
    method: str,
    status_code: Optional[int],
) -> None:
    record = {
        "timestamp": _now_utc_iso(),
        "rule_id": rule_id,
        "rule_name": rule_name,
        "host": host,
        "method": method,
        "status_code": status_code,
    }
    line = json.dumps(record, ensure_ascii=False) + "\n"
    path = _audit_log_path()
    try:
        with _AUDIT_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, SECRET_FILE_MODE)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError as exc:
        logger.warning("Could not write secret proxy audit entry: %s", exc)


# ---------------------------------------------------------------------------
# Strict request validation and blind execution
# ---------------------------------------------------------------------------


def _path_matches_prefix(path: str, prefix: str) -> bool:
    if prefix == "/":
        return path.startswith("/")
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


def _validate_request_against_rule(
    rule: dict[str, Any],
    *,
    method: str,
    url: str,
) -> tuple[str, str, str]:
    """Validate method and URL against rule boundaries. Returns (clean_method, clean_url, host)."""
    if not bool(rule.get("enabled", True)):
        raise SecretProxyForbiddenError(f"Secret proxy rule '{rule['name']}' is disabled.")

    clean_method = (method or "").strip().upper()
    if clean_method not in VALID_METHODS:
        raise SecretProxyValidationError(f"Unsupported HTTP method '{method}'.")
    if clean_method not in (rule.get("allowed_methods") or []):
        raise SecretProxyForbiddenError(
            f"HTTP method '{clean_method}' is not allowed by secret proxy rule '{rule['name']}'."
        )

    clean_url = (url or "").strip()
    if not clean_url:
        raise SecretProxyValidationError("Request URL is required.")
    parsed = urlparse(clean_url)

    if (parsed.scheme or "").lower() != "https":
        raise SecretProxyValidationError("Only https:// URLs are allowed by the secret proxy.")

    if parsed.username is not None or parsed.password is not None:
        raise SecretProxyValidationError("Embedded credentials in URLs are not allowed.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SecretProxyValidationError("URL contains an invalid port.") from exc
    if port is not None and port != 443:
        raise SecretProxyValidationError("Only standard HTTPS port 443 is allowed.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SecretProxyValidationError("Request URL is missing a hostname.")

    allowed_hosts = {h.lower() for h in (rule.get("allowed_hosts") or [])}
    if hostname not in allowed_hosts:
        raise SecretProxyForbiddenError(
            f"Host '{hostname}' is not allowed by secret proxy rule '{rule['name']}'."
        )

    raw_path = parsed.path or "/"
    decoded_path = unquote(raw_path)
    for candidate_path in (raw_path, decoded_path):
        if ".." in candidate_path or "\\" in candidate_path or "\x00" in candidate_path:
            raise SecretProxyForbiddenError("Path traversal segments are not allowed.")
        segments = candidate_path.split("/")
        if any(seg in ("..", ".") for seg in segments):
            raise SecretProxyForbiddenError("Relative path segments are not allowed.")

    prefixes = list(rule.get("allowed_path_prefixes") or ["/"])
    if not any(_path_matches_prefix(raw_path, p) for p in prefixes) or not any(
        _path_matches_prefix(decoded_path, p) for p in prefixes
    ):
        raise SecretProxyForbiddenError(
            f"Path '{raw_path}' is outside the allowed prefixes for rule '{rule['name']}'."
        )

    return clean_method, clean_url, hostname


def _filter_caller_headers(
    raw_headers: Optional[dict[str, str]],
    *,
    inject_header_lower: str,
) -> dict[str, str]:
    if not raw_headers:
        return {}
    filtered: dict[str, str] = {}
    for key, val in raw_headers.items():
        if not isinstance(key, str) or not isinstance(val, str):
            continue
        lower = key.strip().lower()
        if lower not in ALLOWED_CALLER_HEADERS:
            continue
        if lower == inject_header_lower or lower == "host":
            continue
        if "\r" in val or "\n" in val:
            raise SecretProxyValidationError(f"Header '{key}' contains invalid newline characters.")
        filtered[key.strip()] = val
    return filtered


async def execute_blind_proxy_request(
    *,
    method: str,
    url: str,
    rule_id: Optional[str] = None,
    rule_name: Optional[str] = None,
    headers: Optional[dict[str, str]] = None,
    body: Optional[str] = None,
) -> dict[str, Any]:
    rule = _find_rule(rule_id=rule_id, rule_name=rule_name)
    clean_method, clean_url, hostname = _validate_request_against_rule(
        rule,
        method=method,
        url=url,
    )

    try:
        validated_url, pinned_ip = await _resolve_fetch_target(clean_url)
    except ValueError as exc:
        raise SecretProxyForbiddenError(str(exc)) from exc
    except Exception as exc:
        raise SecretProxyUpstreamError(f"Could not resolve target host '{hostname}': {exc}") from exc

    pinned_url, pin_headers, pin_ext = _pinned_request_parts(validated_url, pinned_ip)
    inject_header = str(rule.get("inject_header") or "Authorization")
    inject_prefix = str(rule.get("inject_prefix") if rule.get("inject_prefix") is not None else "Bearer ")
    safe_caller_headers = _filter_caller_headers(
        headers,
        inject_header_lower=inject_header.lower(),
    )

    raw_secret = (await ostk.secret_get(rule["secret_name"]) or "").strip()
    if not raw_secret:
        raise SecretUnavailableError(
            f"Keychain secret '{rule['secret_name']}' is missing or unavailable."
        )

    final_headers = {
        **safe_caller_headers,
        **pin_headers,
        inject_header: f"{inject_prefix}{raw_secret}",
    }
    body_bytes = body.encode("utf-8") if body is not None else None

    status_code: Optional[int] = None
    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=UPSTREAM_TIMEOUT_SECONDS,
        ) as client:
            async with client.stream(
                clean_method,
                pinned_url,
                headers=final_headers,
                content=body_bytes,
                extensions=pin_ext,
            ) as resp:
                status_code = resp.status_code
                buf = bytearray()
                truncated = False
                async for chunk in resp.aiter_bytes():
                    if not chunk:
                        continue
                    remaining = (MAX_RESPONSE_BYTES + 1) - len(buf)
                    if remaining <= 0:
                        truncated = True
                        break
                    if len(chunk) > remaining:
                        buf.extend(chunk[:remaining])
                        truncated = True
                        break
                    buf.extend(chunk)
                    if len(buf) > MAX_RESPONSE_BYTES:
                        truncated = True
                        break

                if len(buf) > MAX_RESPONSE_BYTES:
                    truncated = True

                raw_text = bytes(buf).decode("utf-8", errors="replace")
                # Scrub BEFORE truncating to MAX_RESPONSE_BYTES so no token fragment leaks.
                scrubbed_body = scrub_secret_material(raw_text, raw_secret)
                body_encoded = scrubbed_body.encode("utf-8")
                if len(body_encoded) > MAX_RESPONSE_BYTES:
                    scrubbed_body = body_encoded[:MAX_RESPONSE_BYTES].decode("utf-8", errors="ignore")
                    truncated = True

                scrubbed_headers = {
                    k: scrub_secret_material(v, raw_secret)
                    for k, v in resp.headers.items()
                }
    except SecretProxyError:
        raise
    except Exception as exc:
        _write_audit_entry(
            rule_id=rule["id"],
            rule_name=rule["name"],
            host=hostname,
            method=clean_method,
            status_code=status_code,
        )
        safe_err = scrub_secret_material(str(exc), raw_secret)
        raise SecretProxyUpstreamError(f"Upstream request failed: {safe_err}") from None

    _write_audit_entry(
        rule_id=rule["id"],
        rule_name=rule["name"],
        host=hostname,
        method=clean_method,
        status_code=status_code,
    )

    return {
        "ok": status_code is not None and 200 <= status_code < 400,
        "rule_id": rule["id"],
        "rule_name": rule["name"],
        "status_code": status_code,
        "headers": scrubbed_headers,
        "body": scrubbed_body,
        "truncated": truncated,
    }
