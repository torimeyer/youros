"""Policy enforcement for enterprise mode.

Pure functions that check enterprise policies (budget limits, approval
thresholds, isolation permissions) and return allow/deny decisions.

In solo mode (no enterprise org), everything is allowed.
"""

from __future__ import annotations

from services import enterprise_store
from services import settings_store

ISOLATION_LEVELS = {
    "open": {
        "label": "Open",
        "description": "Full agent access, minimal restrictions. Best for solo use.",
        "agent_permissions": ["shell", "file:read", "file:write", "file:edit", "web:search", "web:fetch"],
        "require_approval": False,
        "allow_destructive": True,
    },
    "governed": {
        "label": "Governed",
        "description": "Agents need approval for destructive operations. Best for teams.",
        "agent_permissions": ["shell:readonly", "file:read", "file:edit", "web:search"],
        "require_approval": True,
        "allow_destructive": False,
    },
    "sealed": {
        "label": "Sealed",
        "description": "Strict enforcement. Agents can only read and suggest. Best for compliance.",
        "agent_permissions": ["file:read", "web:search"],
        "require_approval": True,
        "allow_destructive": False,
    },
}


def check_budget(requested_budget: float) -> tuple[bool, str]:
    """Return (True, "") if allowed, (False, "reason") if blocked."""
    if not enterprise_store.is_enterprise():
        return (True, "")
    policies = enterprise_store.get_policies()
    max_budget = policies.get("max_agent_budget", 10.0)
    if requested_budget > max_budget:
        return (
            False,
            f"Requested budget ${requested_budget:.2f} exceeds the org limit of ${max_budget:.2f}. "
            f"Ask an admin to raise the limit in Settings > Enterprise > Policies.",
        )
    return (True, "")


def check_approval_required(requested_budget: float) -> bool:
    """Return True if this budget needs admin approval."""
    if not enterprise_store.is_enterprise():
        return False
    policies = enterprise_store.get_policies()
    threshold = policies.get("require_approval_above", 5.0)
    return requested_budget > threshold


def check_isolation_permissions(requested_tools: list[str]) -> tuple[bool, str]:
    """Check if requested tools are allowed under the current isolation level."""
    if not enterprise_store.is_enterprise():
        return (True, "")
    policies = enterprise_store.get_policies()
    level = policies.get("isolation_level", "open")
    level_config = ISOLATION_LEVELS.get(level, ISOLATION_LEVELS["open"])
    allowed = set(level_config["agent_permissions"])
    for tool in requested_tools:
        if tool not in allowed:
            return (
                False,
                f"Tool '{tool}' is not allowed under the '{level_config['label']}' isolation level. "
                f"Allowed tools: {', '.join(sorted(allowed))}.",
            )
    return (True, "")


def get_effective_permissions() -> list[str]:
    """Return the permission list for the current isolation level."""
    if not enterprise_store.is_enterprise():
        return list(ISOLATION_LEVELS["open"]["agent_permissions"])
    policies = enterprise_store.get_policies()
    level = policies.get("isolation_level", "open")
    level_config = ISOLATION_LEVELS.get(level, ISOLATION_LEVELS["open"])
    return list(level_config["agent_permissions"])


def get_isolation_level() -> str:
    """Return the current isolation level name.

    Enterprise isolation policies win whenever enterprise mode is active and
    sets an explicit isolation_level. Otherwise, fall back to the personal
    agent_permission_mode setting ("autonomous" -> "open",
    "ask_before_edits" -> "supervised").
    """
    if enterprise_store.is_enterprise():
        policies = enterprise_store.get_policies()
        explicit_level = policies.get("isolation_level")
        if explicit_level:
            return explicit_level
    personal_mode = settings_store.get_agent_permission_mode()
    if personal_mode == "ask_before_edits":
        return "supervised"
    return "open"


def isolation_to_permission_mode(level: str) -> str:
    """Map an isolation level to a Claude CLI permission mode.

    - open -> bypassPermissions (current default, full autonomy)
    - supervised -> acceptEdits (ask before shell commands)
    - governed -> default (interactive approval for destructive ops)
    - sealed / locked -> plan (read-only, suggest only)
    """
    return {
        "open": "bypassPermissions",
        "supervised": "acceptEdits",
        "governed": "default",
        "sealed": "plan",
        "locked": "plan",
    }.get(level, "bypassPermissions")


def get_claude_cli_permission_flags() -> list[str]:
    """Return Claude CLI permission flags for the active isolation level.

    Single source of truth shared by Claude chat, one-shot completion, and
    cross-runtime handoff spawns:
    - open (autonomous) -> ["--dangerously-skip-permissions"]
    - sealed / locked -> ["--permission-mode", "plan"]
    - supervised / governed (ask_before_edits) -> ["--permission-mode", "default"]
    """
    level = get_isolation_level()
    if level == "open":
        return ["--dangerously-skip-permissions"]
    if level in ("sealed", "locked"):
        return ["--permission-mode", "plan"]
    return ["--permission-mode", "default"]
