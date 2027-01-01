"""Cross-language desktop contract tests backed by tests/desktop_contracts/*.json."""

from __future__ import annotations

import hmac
import json
from pathlib import Path
from urllib.parse import urlparse

import pytest

from services.engine_ownership import DEFAULT_ENGINE_PORT, compute_challenge_hmac

CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "tests" / "desktop_contracts"


def _load_contract(filename: str) -> dict:
    path = CONTRACTS_DIR / filename
    assert path.is_file(), f"Missing shared desktop contract fixture: {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_engine_auth_valid_vectors_match_python_hmac() -> None:
    data = _load_contract("engine_auth_vectors.json")
    assert data["algorithm"] == "HMAC-SHA256"
    assert data["message_format"] == "{nonce}:{instance_id}:{port}"

    for vector in data["valid_vectors"]:
        expected_msg = f"{vector['nonce']}:{vector['instance_id']}:{vector['port']}"
        assert vector["message"] == expected_msg

        actual = compute_challenge_hmac(
            vector["nonce"],
            vector["instance_id"],
            vector["port"],
            secret=vector["secret"],
        )
        assert hmac.compare_digest(actual, vector["expected_hmac_sha256"]), (
            f"Vector {vector['name']} digest mismatch"
        )


def test_engine_auth_tampered_vectors_do_not_match() -> None:
    data = _load_contract("engine_auth_vectors.json")

    for vector in data["tampered_vectors"]:
        actual = compute_challenge_hmac(
            vector["nonce"],
            vector["instance_id"],
            vector["port"],
            secret=vector["secret"],
        )
        assert not hmac.compare_digest(actual, vector["provided_hmac_sha256"]), (
            f"Tampered vector {vector['name']} unexpectedly matched"
        )


def test_engine_auth_invalid_nonces_are_rejected() -> None:
    data = _load_contract("engine_auth_vectors.json")

    for vector in data["invalid_nonce_vectors"]:
        with pytest.raises(ValueError):
            compute_challenge_hmac(
                vector["nonce"],
                "inst-invalid-nonce-test",
                8000,
                secret="valid-test-secret",
            )


def _is_allowed_desktop_url(raw_url: str, allowed_schemes: set[str]) -> bool:
    trimmed = raw_url.strip()
    if not trimmed or len(trimmed) > 2048:
        return False
    parsed = urlparse(trimmed)
    scheme = f"{parsed.scheme.lower()}:" if parsed.scheme else ""
    if scheme not in allowed_schemes:
        return False
    if scheme in {"http:", "https:"}:
        return bool(parsed.hostname)
    if scheme == "mailto:":
        return bool(parsed.path.strip())
    return False


def test_bridge_gate_vectors_commands_and_urls() -> None:
    data = _load_contract("bridge_gate_vectors.json")

    allowed_commands = data["allowed_commands"]
    assert allowed_commands == [
        "pickWorkspaceFolder",
        "openExternalURL",
        "getShellCapabilities",
        "focusMainWindow",
    ]
    assert set(allowed_commands).isdisjoint(set(data["disallowed_commands"]))

    allowed_schemes = set(data["allowed_external_url_schemes"])
    assert allowed_schemes == {"http:", "https:", "mailto:"}

    for url in data["external_urls"]["allowed"]:
        assert _is_allowed_desktop_url(url, allowed_schemes), (
            f"Allowed URL was rejected: {url!r}"
        )

    for url in data["external_urls"]["blocked"]:
        assert not _is_allowed_desktop_url(url, allowed_schemes), (
            f"Blocked URL was accepted: {url!r}"
        )


def test_runtime_isolation_vectors_release_vs_dev_separation() -> None:
    data = _load_contract("runtime_isolation_vectors.json")

    release = data["release"]
    dev = data["development"]
    blocked = data["blocked_production_targets_in_dev"]

    assert release["port"] == DEFAULT_ENGINE_PORT == 8000
    assert dev["port"] == 18765
    assert release["port"] != dev["port"]
    assert release["home_dir_name"] != dev["home_dir_name"]
    assert release["bundle_identifier"] != dev["bundle_identifier"]

    assert release["port"] in blocked["ports"]
    assert dev["port"] not in blocked["ports"]
    assert release["home_dir_name"] in blocked["home_dir_names"]
    assert dev["home_dir_name"] not in blocked["home_dir_names"]

    blocked_labels_lower = {label.lower() for label in blocked["service_labels"]}
    assert release["backend_label"].lower() in blocked_labels_lower
    assert release["watchdog_label"].lower() in blocked_labels_lower
    assert dev["backend_label"].lower() not in blocked_labels_lower
    assert dev["watchdog_label"].lower() not in blocked_labels_lower

    # Verify production validator rejects every blocked service label in dev mode.
    from services.engine_lifecycle import validate_profile_labels

    for blocked_label in blocked["service_labels"]:
        if blocked_label.endswith(".service"):
            with pytest.raises(ValueError):
                validate_profile_labels(is_dev_profile=True, backend_unit=blocked_label)
        elif "\\" in blocked_label or blocked_label.lower().startswith("youros"):
            with pytest.raises(ValueError):
                validate_profile_labels(
                    is_dev_profile=True,
                    backend_task_name=blocked_label,
                    watchdog_task_name=r"\yourOS-Dev\Watchdog",
                    restart_task_name=r"\yourOS-Dev\Restart",
                )
            # Also verify omitting the leading backslash cannot bypass dev isolation.
            stripped = blocked_label.lstrip("\\")
            with pytest.raises(ValueError):
                validate_profile_labels(
                    is_dev_profile=True,
                    backend_task_name=stripped,
                    watchdog_task_name=r"\yourOS-Dev\Watchdog",
                    restart_task_name=r"\yourOS-Dev\Restart",
                )
        else:
            with pytest.raises(ValueError):
                validate_profile_labels(
                    is_dev_profile=True,
                    backend_label=blocked_label,
                    watchdog_label="com.youros.dev.watchdog",
                )


def test_owner_approval_vectors_binding_and_platform_metadata() -> None:
    from services import native_approval

    data = _load_contract("owner_approval_vectors.json")
    assert data["schema_version"] == 1

    valid = data["valid_vector"]
    ch = valid["challenge"]
    resp = valid["response"]
    assert resp["outcome"] == "approved"
    assert hmac.compare_digest(resp["action"], ch["action"])
    assert hmac.compare_digest(resp["target_hash"], ch["target_hash"])
    assert hmac.compare_digest(resp["nonce"], ch["nonce"])

    for vec in data["tampered_vectors"]:
        vch = vec["challenge"]
        vresp = vec["response"]
        expected = vec["expected_error"]
        if expected == "binding_mismatch":
            assert vresp["outcome"] == "approved"
            matched = (
                hmac.compare_digest(vresp["action"], vch["action"])
                and hmac.compare_digest(vresp["target_hash"], vch["target_hash"])
                and hmac.compare_digest(vresp["nonce"], vch["nonce"])
            )
            assert not matched, f"Tampered vector {vec['name']} unexpectedly matched"
        elif expected in {"denied", "cancelled"}:
            assert vresp["outcome"] == expected
            assert vresp["outcome"] != "approved"
        else:
            pytest.fail(f"Unexpected expected_error in vector {vec['name']}: {expected}")

    for pvec in data["platform_device_vectors"]:
        plat = pvec["platform"]
        assert native_approval.local_device_id(plat) == pvec["device_id"]
        assert pvec["device_id"] in native_approval.LOCAL_HOST_DEVICES
        assert native_approval.owner_actor_label(plat) == pvec["actor"]
        meta = native_approval.platform_metadata(plat)
        assert meta["platform_label"] == pvec["platform_label"]
        assert isinstance(meta["auth_method_label"], str) and meta["auth_method_label"]


def _is_safe_notification_route(raw_route: str, safe_routes: set[str]) -> bool:
    trimmed = raw_route.strip()
    if not trimmed or not trimmed.startswith("/") or trimmed.startswith("//"):
        return False
    if "\\" in trimmed or ".." in trimmed:
        return False
    base = trimmed.split("?", 1)[0].split("#", 1)[0]
    if base != "/":
        base = base.rstrip("/")
    return base in safe_routes


def _parse_iso8601_utc(raw: str):
    from datetime import datetime, timezone

    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def test_notification_dedup_vectors_contract() -> None:
    from collections import deque

    data = _load_contract("notification_dedup_vectors.json")
    assert data["schema_version"] == 1
    assert data["ring_buffer_capacity"] == 256
    assert data["approval_ttl_seconds"] == 900

    urgent_types = set(data["urgent_types"])
    assert urgent_types == {"approval_needed", "approval_required", "agent_failed"}
    approval_types = {"approval_needed", "approval_required"}

    safe_routes = set(data["safe_routes"])
    assert safe_routes == {"/", "/agents", "/plans", "/tasks", "/settings", "/activity"}
    for route in data["safe_routes"]:
        assert _is_safe_notification_route(route, safe_routes), (
            f"Safe route unexpectedly rejected: {route!r}"
        )
    for route in data["blocked_routes"]:
        assert not _is_safe_notification_route(route, safe_routes), (
            f"Blocked route unexpectedly accepted: {route!r}"
        )

    vector_names = {vec["name"] for vec in data["vectors"]}
    expected_vectors = {
        "initial_snapshot_seeding",
        "duplicate_id_suppression",
        "read_true_suppression",
        "older_than_high_water_suppression",
        "expired_approval_ttl_suppression",
        "focused_window_non_urgent_suppression",
        "focused_window_urgent_suppressed_on_agents",
        "focused_window_urgent_delivered_on_tasks",
    }
    assert expected_vectors.issubset(vector_names)

    capacity = data["ring_buffer_capacity"]
    ttl_seconds = data["approval_ttl_seconds"]

    for vec in data["vectors"]:
        seen_order: deque[str] = deque()
        seen_set: set[str] = set()
        high_water = None

        def record_seen(item_id: str) -> None:
            if item_id in seen_set:
                return
            if len(seen_order) >= capacity:
                evicted = seen_order.popleft()
                seen_set.discard(evicted)
            seen_order.append(item_id)
            seen_set.add(item_id)

        for snap in vec["snapshot_items"]:
            item_id = snap["id"].strip()
            if item_id:
                record_seen(item_id)
            dt = _parse_iso8601_utc(snap.get("created_at", ""))
            if dt is not None and (high_water is None or dt > high_water):
                high_water = dt

        for event in vec["live_events"]:
            item = event["item"]
            item_id = item["id"].strip()
            deliver = True
            if not item_id or item_id in seen_set:
                deliver = False
            elif item.get("read", False):
                record_seen(item_id)
                deliver = False
            else:
                item_dt = _parse_iso8601_utc(item.get("created_at", ""))
                if item_dt is not None and high_water is not None and item_dt < high_water:
                    record_seen(item_id)
                    deliver = False
                else:
                    norm_type = item.get("type", "").strip().lower()
                    ref_now = _parse_iso8601_utc(event.get("reference_now", ""))
                    if norm_type in approval_types and item_dt is not None and ref_now is not None:
                        if (ref_now - item_dt).total_seconds() > ttl_seconds:
                            record_seen(item_id)
                            deliver = False
                    if deliver:
                        record_seen(item_id)
                        if item_dt is not None and (high_water is None or item_dt > high_water):
                            high_water = item_dt
                        if event["is_main_window_focused"]:
                            if norm_type not in urgent_types:
                                deliver = False
                            else:
                                active = event["active_frontend_path"].split("?", 1)[0].split("#", 1)[0]
                                if active != "/":
                                    active = active.rstrip("/")
                                if active == "/agents":
                                    deliver = False

            assert deliver is event["expected_deliver"], (
                f"Vector {vec['name']} item {item_id!r}: expected {event['expected_deliver']}, got {deliver}"
            )

        expected_hw = _parse_iso8601_utc(vec.get("expected_high_water_created_at") or "")
        assert high_water == expected_hw, (
            f"Vector {vec['name']} high-water mismatch: expected {expected_hw}, got {high_water}"
        )
