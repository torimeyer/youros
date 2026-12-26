"""Agent, persona, and project template endpoints under /agents.

Part of ``routers.agents``, which includes this router. Import that module, not
this one, so every route is registered in the right order.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional
import os

from fastapi import APIRouter, HTTPException

from config import AGENTS_DIR
from services import recent_deletes
from services.ostk import OstkError, ostk

router = APIRouter()


@router.get("/agents/delegate")
async def delegation_suggestions(needle_id: Optional[str] = None):
    """Return tasks that are good candidates for agent delegation.

    Wraps ``ostk work radiate`` which finds nearby open tasks that could
    be handed off to an agent.
    """
    try:
        data = await ostk.work_radiate(needle_id or None)
        return data
    except OstkError as e:
        raise HTTPException(status_code=500, detail=str(e))


# Parsing every ``.agent`` file on every /agents/templates request is
# the dominant cost of the Templates tab on /agents. The file set
# changes rarely (only when a user creates/edits/deletes a template or
# an agentfile on disk), so we cache the parsed list and invalidate it
# on two signals:
#   (1) a manual invalidation hook the store can call when it writes
#       custom agentfiles, and
#   (2) a signature of (filename, mtime) across AGENTS_DIR so cold
#       starts and direct-file edits still refresh.
#
# Cache hits return the cached list in microseconds; cold misses pay
# the normal parse cost. Tests enforce both the hit path (no re-parse)
# and the invalidation hook.
_templates_cache: dict[str, object] = {
    "signature": None,  # tuple of (name, mtime_ns) pairs, or None
    "agents_dir": None,  # the AGENTS_DIR used when the cache was built
    "list": None,  # the cached list of template dicts
    "build_count": 0,  # how many times we re-parsed from disk
}


def _agents_dir_signature() -> tuple:
    """Build a fast invalidation signature for AGENTS_DIR.

    Returns a tuple of (filename, mtime_ns) pairs for every ``.agent``
    file in AGENTS_DIR. Cheap enough to compute on every request: one
    directory listing plus one stat per file.
    """
    if not AGENTS_DIR.exists():
        return ()
    entries: list[tuple[str, int]] = []
    try:
        with os.scandir(AGENTS_DIR) as it:
            for e in it:
                if e.is_file() and e.name.endswith(".agent"):
                    try:
                        entries.append((e.name, e.stat().st_mtime_ns))
                    except OSError:
                        # Ignore files that vanished between scan and stat.
                        pass
    except OSError:
        return ()
    entries.sort()
    return tuple(entries)


def invalidate_templates_cache() -> None:
    """Drop the cached templates list.

    Called after any store action that may change the rendered templates
    (install, uninstall, create, update, delete). The next /agents/templates
    request repopulates the cache on demand.
    """
    _templates_cache["signature"] = None
    _templates_cache["list"] = None


def _build_templates_list() -> list[dict]:
    """Build the deduped templates list for the Agents page.

    Uses a module-level cache keyed on (AGENTS_DIR, file signatures).
    Cache hits skip all parsing. Invalidation triggers:
      * any ``.agent`` file in AGENTS_DIR has a different mtime
      * AGENTS_DIR itself was swapped (tests use monkeypatch)
      * ``invalidate_templates_cache()`` was called manually

    Rules (tested in tests/test_agent_templates.py):

    1. Alias-only agentfiles (those whose body contains ``ALIAS <target>``)
       are NOT returned as their own rows. Instead, their stem is folded
       into the target row's ``aliases`` list so the UI can render a chip
       like ``alias: elit`` under the target card. Examples: ``saa.agent``
       (alias of ``builder``), ``elit.agent`` (alias of ``explain-plain``).
    2. Fleet member agentfiles (``fleet-<parent>-<role>.agent``, where a
       parent fleet template with id ``fleet-<parent>`` exists in
       ``BUILTIN_FLEET_TEMPLATES``) are NOT returned as rows. They are
       team members spawned through the Fleets panel, not standalone
       templates.
    3. Case-insensitive deduplication by stem: ``Explain-plain`` and
       ``Explain Plain`` would otherwise render as two cards because the
       frontend fetches both ``/agents/templates`` (stems) and
       ``/agents/persona-templates`` (Title Case names). The first
       occurrence by sorted stem wins.

    Alias resolution still works for the chat matcher and spawn path.
    This only changes what appears on the Agents templates grid.
    """
    # Cache check before any import or I/O work. The signature is a
    # cheap directory scan; the previous cold-path was glob + read_text
    # + parse per file, so this shortcut is a large win on every hit.
    signature = _agents_dir_signature()
    cached_sig = _templates_cache.get("signature")
    cached_dir = _templates_cache.get("agents_dir")
    cached_list = _templates_cache.get("list")
    if (
        cached_list is not None
        and cached_sig == signature
        and cached_dir == AGENTS_DIR
    ):
        return cached_list  # type: ignore[return-value]

    from services.agentfile_parser import (
        build_capabilities_summary,
        parse_agentfile,
        AgentfileParseError,
    )
    from services.fleet_templates import BUILTIN_FLEET_TEMPLATES

    if not AGENTS_DIR.exists():
        _templates_cache["signature"] = signature
        _templates_cache["agents_dir"] = AGENTS_DIR
        _templates_cache["list"] = []
        _templates_cache["build_count"] = int(_templates_cache.get("build_count", 0) or 0) + 1
        return []

    # Step 1: parse every .agent file.
    parsed: list[tuple[Path, dict, object]] = []
    for f in sorted(AGENTS_DIR.glob("*.agent")):
        content = f.read_text()
        entry: dict = {
            "name": f.stem,
            "file": f.name,
            "content": content[:500],
            "capabilities": None,
            "parse_error": None,
        }
        config = None
        try:
            config = parse_agentfile(f)
            entry["capabilities"] = build_capabilities_summary(config)
            entry["description"] = config.description or ""
            entry["mcp_servers"] = config.mcp_servers
            entry["skills"] = config.skills
        except AgentfileParseError as exc:
            entry["parse_error"] = str(exc)
        parsed.append((f, entry, config))

    # Step 2: build the alias_target -> [alias_stem, ...] map so alias-only
    # files can be folded into their target card as chips.
    alias_map: dict[str, list[str]] = {}
    for f, entry, config in parsed:
        if config is not None and getattr(config, "alias", ""):
            alias_map.setdefault(config.alias, []).append(f.stem)

    # Step 3: determine fleet parent IDs so we can filter out member files.
    # Members follow ``fleet-<parent>-<role>`` where ``fleet-<parent>`` is
    # a top-level fleet template ID.
    fleet_parent_ids: set[str] = {
        fleet["id"] for fleet in BUILTIN_FLEET_TEMPLATES
    }

    def _is_fleet_member(stem: str) -> bool:
        # If the stem is EXACTLY a parent (e.g. ``fleet-build-website``) it's
        # the parent card itself, not a member. If it extends the parent with
        # ``-<role>`` (e.g. ``fleet-build-website-product-manager``), it's a
        # member and must be filtered out.
        for parent in fleet_parent_ids:
            if stem == parent:
                return False
            if stem.startswith(parent + "-"):
                return True
        return False

    # Step 4: collapse case-insensitive stem duplicates. First occurrence
    # (by sorted order) wins so the output is deterministic.
    templates: list[dict] = []
    seen_stems: set[str] = set()
    for f, entry, config in parsed:
        # Skip alias-only files: they never get their own card.
        if config is not None and getattr(config, "alias", ""):
            continue
        # Skip fleet member files: parent fleet card lives in the Fleets panel.
        if _is_fleet_member(f.stem):
            continue
        key = f.stem.strip().lower()
        if key in seen_stems:
            continue
        seen_stems.add(key)
        # Attach aliases (if any alias files point to this stem).
        aliases = sorted(alias_map.get(f.stem, []))
        if aliases:
            entry["aliases"] = aliases
        templates.append(entry)

    # Populate the cache so the next request is a hit. Store under the
    # signature we captured at the top of this function, not a fresh
    # one, to avoid racing with concurrent writes.
    _templates_cache["signature"] = signature
    _templates_cache["agents_dir"] = AGENTS_DIR
    _templates_cache["list"] = templates
    _templates_cache["build_count"] = int(_templates_cache.get("build_count", 0) or 0) + 1
    return templates


@router.get("/agents/roadmap-output")
async def get_roadmap_output():
    """Return the raw text of ~/.youros/files/roadmap.md for frontend parsing."""
    from services.files_dir import get_files_dir
    roadmap_path = get_files_dir() / "roadmap.md"
    if not roadmap_path.exists():
        raise HTTPException(status_code=404, detail="No roadmap found")
    content = roadmap_path.read_text(encoding="utf-8")
    return {"content": content, "path": roadmap_path.as_posix()}


@router.get("/agents/templates")
async def list_templates():
    """List every Agentfile in the repo with parsed capabilities.

    Each entry carries a ``capabilities`` field so the Agents page can
    show writes, restrictions, budget, time limit, and sandbox in plain
    language before the user hits Spawn. If an Agentfile fails to
    parse, the entry still appears with ``parse_error`` set, so the UI
    can mark the card unspawnable and tell the user to fix the file.

    Alias-only files (e.g. ``elit.agent``, ``saa.agent``) and fleet
    member files (``fleet-build-website-product-manager.agent`` etc.)
    are filtered out so the grid shows one card per real template.
    Aliases are attached to their target card as a list so the UI can
    render them as chips under the title. See ``_build_templates_list``.
    """
    return {"templates": _build_templates_list()}


from services.agent_templates_store import agent_templates_store  # noqa: E402


@router.get("/agents/pm-templates")
async def list_pm_templates():
    """List all installed agent templates (built-ins + user-installed marketplace + custom).

    ``source=builtin`` entries are always present.
    ``source=marketplace`` entries appear here only when installed=True.
    ``source=custom`` entries are always present.
    """
    return {"templates": agent_templates_store.list_installed()}


@router.get("/agents/pm-templates/marketplace")
async def list_marketplace_templates():
    """List marketplace templates not yet installed by the user.

    Each entry is augmented with ``declared_mcps`` and ``declared_skills``
    parsed from the corresponding agentfile so the Agents page can display
    which integrations an agent will use before the user spawns it.
    """
    from services.agentfile_parser import get_agent_config_by_template
    templates = [dict(t) for t in agent_templates_store.list_marketplace()]
    for t in templates:
        stem = t["name"].lower().replace(" ", "-")
        config = get_agent_config_by_template(stem)
        if config:
            t["declared_mcps"] = config.mcp_servers
            t["declared_skills"] = config.skills
    return {"templates": templates}


@router.post("/agents/pm-templates/install-persona")
async def install_persona_templates(body: dict):
    """Install all marketplace templates for a given persona.

    Body: { "persona_id": "pm" }
    Returns the list of newly installed templates.
    Called during onboarding when the user picks a persona.
    """
    persona_id = (body.get("persona_id") or "").strip()
    if not persona_id:
        raise HTTPException(status_code=400, detail="persona_id is required")
    installed = agent_templates_store.install_for_persona(persona_id)
    return {"installed": installed, "count": len(installed)}


@router.post("/agents/pm-templates")
async def create_pm_template(body: dict):
    """Create a new custom agent template."""
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    template = agent_templates_store.create(body)
    return {"template": template}


@router.put("/agents/pm-templates/{template_id}")
async def update_pm_template(template_id: str, body: dict):
    """Update an existing custom agent template."""
    if template_id.startswith("builtin-"):
        raise HTTPException(status_code=400, detail="Built-in templates cannot be edited")
    updated = agent_templates_store.update(template_id, body)
    if updated is None:
        raise HTTPException(status_code=404, detail="Template not found")
    return {"template": updated}


@router.delete("/agents/pm-templates/{template_id}")
async def delete_pm_template(template_id: str):
    """Delete a custom agent template."""
    if template_id.startswith("builtin-"):
        raise HTTPException(status_code=400, detail="Built-in templates cannot be deleted")
    deleted = agent_templates_store.delete(template_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Template not found")
    recent_deletes.record_id(f"agent-template:{template_id}")
    return {"result": "deleted", "id": template_id}


@router.get("/agents/persona-templates")
async def list_persona_templates(persona: str = "pm"):
    """Return installed templates for the given persona.

    Built-in templates (source=builtin) are always included.
    Marketplace templates are included only when they list the requested
    persona in their ``personas`` field and are currently installed.

    If ``persona`` is empty the PM set is returned as a safe default.
    """
    from services.agentfile_parser import get_agent_config_by_template
    effective_persona = (persona or "pm").strip()
    templates = [dict(t) for t in agent_templates_store.list_for_persona(effective_persona)]
    for t in templates:
        stem = t["name"].lower().replace(" ", "-")
        config = get_agent_config_by_template(stem)
        if config:
            t["declared_mcps"] = config.mcp_servers
            t["declared_skills"] = config.skills
    return {"templates": templates, "persona": effective_persona}


@router.get("/agents/user-templates")
async def list_user_templates():
    """Return all user-created custom templates.

    These templates are not scoped to any persona. They appear in the
    Agent Templates section regardless of which persona the user has set.
    """
    return {"templates": agent_templates_store.list_user_custom()}


@router.post("/agents/user-templates")
async def create_user_template(body: dict):
    """Create a new user custom template (persona-agnostic)."""
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    template = agent_templates_store.create(body)
    return {"template": template}


@router.put("/agents/user-templates/{template_id}")
async def update_user_template(template_id: str, body: dict):
    """Update an existing user custom template."""
    if template_id.startswith("builtin-"):
        raise HTTPException(status_code=400, detail="Built-in templates cannot be edited")
    updated = agent_templates_store.update(template_id, body)
    if updated is None:
        raise HTTPException(status_code=404, detail="Template not found")
    return {"template": updated}


@router.delete("/agents/user-templates/{template_id}")
async def delete_user_template(template_id: str):
    """Delete a user custom template."""
    if template_id.startswith("builtin-"):
        raise HTTPException(status_code=400, detail="Built-in templates cannot be deleted")
    deleted = agent_templates_store.delete(template_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Template not found")
    recent_deletes.record_id(f"agent-template:{template_id}")
    return {"result": "deleted", "id": template_id}


@router.patch("/agents/templates/{template_id}/alias")
async def set_template_alias(template_id: str, body: dict):
    """Set or clear a user alias for a template.

    Send ``{"alias": "my-shortcut"}`` to set, or ``{"alias": null}`` to clear.
    Alias rules: 2-30 chars, lowercase letters, digits, and hyphens only.
    No collisions with existing template names or other aliases.
    """
    alias = body.get("alias")
    if alias is None:
        result = agent_templates_store.clear_alias(template_id)
        return {"template": result}

    if not isinstance(alias, str):
        raise HTTPException(status_code=400, detail="alias must be a string or null")

    try:
        result = agent_templates_store.set_alias(template_id, alias)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"template": result}


@router.get("/agents/templates/{template_id}/alias")
async def get_template_alias(template_id: str):
    """Return the current user alias for a template, or null."""
    alias = agent_templates_store.get_alias(template_id)
    return {"template_id": template_id, "alias": alias}


@router.patch("/agents/templates/{template_id}/description")
async def set_template_description(template_id: str, body: dict):
    """Save a user-edited description for a template.

    Send ``{"description": "new text"}`` to set, or ``{"description": null}``
    to clear a builtin / marketplace override and fall back to the shipped
    blurb. Custom templates cannot have their description cleared to null
    because they require a description, the call is treated as a no-op in
    that case.
    """
    description = body.get("description")
    if description is None:
        try:
            result = agent_templates_store.clear_description(template_id)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"template": result}

    if not isinstance(description, str):
        raise HTTPException(status_code=400, detail="description must be a string or null")

    try:
        result = agent_templates_store.set_description(template_id, description)
    except ValueError as e:
        # 404 when the template id does not exist; 400 for validation.
        detail = str(e)
        status = 404 if detail.startswith("No template") else 400
        raise HTTPException(status_code=status, detail=detail)
    return {"template": result}


@router.get("/agents/templates/{template_id}/description")
async def get_template_description(template_id: str):
    """Return the merged description for a template (user override wins)."""
    description = agent_templates_store.get_description(template_id)
    if description is None:
        raise HTTPException(status_code=404, detail=f"No template with id '{template_id}'.")
    return {"template_id": template_id, "description": description}
