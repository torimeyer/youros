"""Agentfile router.

Browse, read, create, and launch agents from Agentfile templates.
Agentfiles are config files in the ``agents/`` directory that ``ostk run``
uses to spawn an agent with a standardized configuration.

Built-in templates ship with the repo. User-created Agentfiles are stored
in ``~/.youros/agentfiles/`` so they survive git pulls.
"""

from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from config import AGENTS_DIR, PROJECT_ROOT
import services.ostk as _ostk_mod
from services.agentfile_parser import agentfile_to_form, form_to_agentfile, unescape_quoted
from services.app_paths import get_agents_bundle_dir
from services.ostk import OstkError, ostk
from services.youros_paths import youros_home

router = APIRouter(tags=["agentfiles"])

# User-created Agentfiles live outside the repo so git pull never clobbers them.
USER_AGENTFILES_DIR = youros_home() / "agentfiles"

# Track background child-reaping tasks so detached subprocesses never become zombies.
_REAP_TASKS: set[asyncio.Task] = set()


async def _reap_subprocess(proc: asyncio.subprocess.Process) -> None:
    """Wait for a detached subprocess to exit so the OS reaps its exit status."""
    try:
        wait_result = proc.wait()
        if inspect.isawaitable(wait_result):
            await wait_result
    except Exception:
        pass


class AgentfileCreate(BaseModel):
    name: str
    prompt: str
    model: str = "auto"
    tools: list[str] = ["shell", "file:read", "file:write"]
    token_limit: int = 200000
    description: Optional[str] = None


class AgentfileFormData(BaseModel):
    name: str
    description: str = ""
    model: str = "auto"
    tools: list[str] = []
    instructions: str = ""
    tags: list[str] = []


class AgentfileRunRequest(BaseModel):
    env_passthrough: list[str] = []
    runtime: str = "host"
    prompt_override: Optional[str] = None


# ---------- helpers ----------

def _parse_agentfile(path: Path) -> dict:
    """Parse an Agentfile into a structured dict.

    The format uses Dockerfile-style directives:
      FROM <model>
      PROMPT "..."
      TOOL <name>
      LIMIT tokens <n>
      BOOT <command>
      PIN <name>
      # comments
    """
    result: dict = {
        "name": path.stem,
        "path": str(path),
        "model": "auto",
        "prompt": "",
        "tools": [],
        "token_limit": 0,
        "boot": "",
        "pin": "",
        "description": "",
        "source": "builtin" if str(path).startswith(str(AGENTS_DIR)) else "user",
        # Empty string means not an alias. When non-empty, this file is
        # a pointer to another agentfile and should be shown as an alias
        # chip on that target, not as its own card.
        "alias_target": "",
    }

    if not path.exists():
        return result

    text = path.read_text()
    for line in text.splitlines():
        stripped = line.strip()

        # Extract description from first comment line that looks like a subtitle
        if stripped.startswith("# Agentfile"):
            # Title line, extract the part after the dash
            _EM_DASH = " " + chr(0x2014) + " "
            if _EM_DASH in stripped:
                result["description"] = stripped.split(_EM_DASH, 1)[1]
            elif " - " in stripped:
                result["description"] = stripped.split(" - ", 1)[1]
            continue

        # Second comment line is a longer description
        if stripped.startswith("#") and not result.get("_desc_set"):
            desc = stripped.lstrip("# ").strip()
            if desc and not desc.startswith("Agentfile"):
                if result["description"]:
                    result["description"] += ". " + desc
                else:
                    result["description"] = desc
                result["_desc_set"] = True
            continue

        if stripped.startswith("FROM "):
            result["model"] = stripped[5:].strip()
        elif stripped.startswith("PROMPT "):
            # Remove surrounding quotes
            prompt_val = stripped[7:].strip()
            if len(prompt_val) >= 2 and prompt_val.startswith('"') and prompt_val.endswith('"'):
                prompt_val = unescape_quoted(prompt_val[1:-1])
            result["prompt"] = prompt_val
        elif stripped.startswith("TOOL "):
            result["tools"].append(stripped[5:].strip())
        elif stripped.startswith("LIMIT tokens "):
            try:
                result["token_limit"] = int(stripped[13:].strip())
            except ValueError:
                pass
        elif stripped.startswith("BOOT "):
            result["boot"] = stripped[5:].strip()
        elif stripped.startswith("PIN "):
            result["pin"] = stripped[4:].strip()
        elif stripped.startswith("ALIAS "):
            result["alias_target"] = stripped[6:].strip()

    # Clean up internal flag
    result.pop("_desc_set", None)
    return result


def _list_agentfiles() -> list[dict]:
    """List all Agentfiles from both built-in and user directories.

    Alias files (``ALIAS <target>``) are folded into their target's
    ``aliases`` array and not returned as standalone cards. That way
    ``saa`` shows up as a chip on the ``comprehensive`` card instead of
    duplicating the card with blank capabilities.
    """
    parsed_files: list[dict] = []
    seen_names: set[str] = set()

    # Built-in templates from the repo
    if AGENTS_DIR.is_dir():
        for p in sorted(AGENTS_DIR.glob("*.agent")):
            parsed = _parse_agentfile(p)
            parsed_files.append(parsed)
            seen_names.add(parsed["name"])

    # User-created Agentfiles
    if USER_AGENTFILES_DIR.is_dir():
        for p in sorted(USER_AGENTFILES_DIR.glob("*.agent")):
            parsed = _parse_agentfile(p)
            if parsed["name"] not in seen_names:
                parsed_files.append(parsed)
                seen_names.add(parsed["name"])

    # First pass: collect alias_target -> [alias_name, ...]
    alias_map: dict[str, list[str]] = {}
    for f in parsed_files:
        target = f.get("alias_target") or ""
        if target:
            alias_map.setdefault(target, []).append(f["name"])

    # Second pass: drop alias-only files, attach aliases to the target.
    files: list[dict] = []
    for f in parsed_files:
        if f.get("alias_target"):
            continue
        f["aliases"] = sorted(alias_map.get(f["name"], []))
        files.append(f)

    return files


def _validate_agentfile_name(name: str) -> None:
    """Reject empty names, control characters, or path traversal characters."""
    if (
        not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or ".." in name
        or "\x00" in name
        or "\r" in name
        or "\n" in name
    ):
        raise HTTPException(status_code=400, detail="Invalid agentfile name")


def _sanitize_single_line(value: str) -> str:
    """Collapse CR/LF line breaks into spaces so values stay on one directive line."""
    return re.sub(r"[\r\n]+", " ", value).strip()


def _sanitize_quoted(value: str) -> str:
    """Sanitize a string placed inside double quotes on a single directive line."""
    single = _sanitize_single_line(value)
    return single.replace("\\", "\\\\").replace('"', '\\"')


def _agentfile_to_text(data: AgentfileCreate) -> str:
    """Serialize an AgentfileCreate model to the Agentfile text format."""
    lines: list[str] = []
    title_name = _sanitize_single_line(data.name)
    lines.append(f"# Agentfile - {title_name}")
    if data.description:
        lines.append(f"# {_sanitize_single_line(data.description)}")
    lines.append("")
    lines.append(f"FROM {_sanitize_single_line(data.model) or 'auto'}")
    lines.append(f'PROMPT "{_sanitize_quoted(data.prompt)}"')
    for tool in data.tools:
        clean_tool = _sanitize_single_line(tool)
        if clean_tool:
            lines.append(f"TOOL {clean_tool}")
    lines.append(f"LIMIT tokens {int(data.token_limit)}")
    lines.append("BOOT ostk boot")
    lines.append("PIN default")
    lines.append("")
    return "\n".join(lines)


# ---------- endpoints ----------

@router.get("/agentfiles")
async def list_agentfiles():
    """List all available Agentfile templates (built-in and user-created)."""
    return {"agentfiles": _list_agentfiles()}


@router.get("/agentfiles/{name}")
async def get_agentfile(name: str):
    """Read a specific Agentfile's parsed config and raw text."""
    _validate_agentfile_name(name)
    # Search built-in first, then user directory
    for directory in [AGENTS_DIR, USER_AGENTFILES_DIR]:
        path = directory / f"{name}.agent"
        if path.resolve().parent == directory.resolve() and path.is_file():
            parsed = _parse_agentfile(path)
            parsed["raw"] = path.read_text()
            return parsed

    raise HTTPException(status_code=404, detail=f"Agentfile '{name}' not found")


@router.get("/agentfiles/{name}/form")
async def get_agentfile_form(name: str):
    """Return parsed form fields for an agentfile."""
    _validate_agentfile_name(name)
    for directory in [AGENTS_DIR, USER_AGENTFILES_DIR]:
        path = directory / f"{name}.agent"
        if path.resolve().parent == directory.resolve() and path.is_file():
            form = agentfile_to_form(path.read_text())
            form["name"] = name  # always use the file stem as the canonical name
            form["source"] = "builtin" if str(path).startswith(str(AGENTS_DIR)) else "user"
            return form

    raise HTTPException(status_code=404, detail=f"Agentfile '{name}' not found")


@router.put("/agentfiles/{name}/form")
async def update_agentfile_form(name: str, body: AgentfileFormData):
    """Accept form fields, convert to agentfile text, save to user directory."""
    _validate_agentfile_name(name)
    USER_AGENTFILES_DIR.mkdir(parents=True, exist_ok=True)

    # Only user agentfiles are editable
    path = USER_AGENTFILES_DIR / f"{name}.agent"
    if path.resolve().parent != USER_AGENTFILES_DIR.resolve():
        raise HTTPException(status_code=400, detail="Invalid agentfile name")
    if not path.exists():
        # Check if it's a builtin; if so, refuse
        builtin_path = AGENTS_DIR / f"{name}.agent"
        if builtin_path.resolve().parent == AGENTS_DIR.resolve() and builtin_path.exists():
            raise HTTPException(status_code=403, detail="Built-in agent setups cannot be edited. Create a copy first.")
        raise HTTPException(status_code=404, detail=f"Agentfile '{name}' not found")

    sanitized_form = {
        "name": _sanitize_single_line(body.name),
        "description": _sanitize_single_line(body.description),
        "model": _sanitize_single_line(body.model) or "auto",
        "tools": [t for t in (_sanitize_single_line(item) for item in body.tools) if t],
        "instructions": _sanitize_single_line(body.instructions),
        "tags": [t for t in (_sanitize_single_line(item) for item in body.tags) if t],
    }
    text = form_to_agentfile(sanitized_form)
    path.write_text(text)
    return {"updated": name, "path": str(path)}


@router.post("/agentfiles")
async def create_agentfile(body: AgentfileCreate):
    """Create a new user Agentfile.

    User-created files are stored in ~/.youros/agentfiles/ so they are
    never overwritten by a git pull.
    """
    USER_AGENTFILES_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = body.name.lower().replace(" ", "-")
    safe_name = re.sub(r"[^a-z0-9\-]", "", safe_name)
    if not safe_name:
        raise HTTPException(status_code=400, detail="Name must contain at least one letter or number")

    path = USER_AGENTFILES_DIR / f"{safe_name}.agent"
    path.write_text(_agentfile_to_text(body))

    return {"created": safe_name, "path": str(path)}


@router.post("/agentfiles/{name}/validate")
async def validate_agentfile(name: str):
    """Validate and lint an Agentfile via ``ostk agentfile validate`` and ``lint``."""
    _validate_agentfile_name(name)
    effective_root = _ostk_mod.get_effective_root()

    search_dirs: list[Path] = []
    default_agents_dir = get_agents_bundle_dir()
    if AGENTS_DIR != default_agents_dir:
        search_dirs.append(AGENTS_DIR)
    search_dirs.append(effective_root / "agents")
    if AGENTS_DIR not in search_dirs:
        search_dirs.append(AGENTS_DIR)
    search_dirs.append(USER_AGENTFILES_DIR)

    agentfile_path: Path | None = None
    for directory in search_dirs:
        if not directory.exists():
            continue
        candidate = directory / f"{name}.agent"
        try:
            if (
                candidate.resolve().parent == directory.resolve()
                and candidate.is_file()
            ):
                agentfile_path = candidate
                break
        except OSError:
            continue

    if agentfile_path is None:
        raise HTTPException(
            status_code=404, detail=f"Agentfile '{name}' not found"
        )

    repo_agents_dir = effective_root / "agents"
    if agentfile_path.parent == repo_agents_dir:
        target_arg = f"agents/{name}.agent"
    else:
        resolved_root = effective_root.resolve()
        resolved_af = agentfile_path.resolve()
        try:
            target_arg = str(resolved_af.relative_to(resolved_root))
        except ValueError:
            target_arg = str(resolved_af)

    try:
        result = await ostk.validate_agentfile(
            target_arg, cwd=str(effective_root)
        )
    except FileNotFoundError:
        raise HTTPException(
            status_code=500,
            detail="ostk CLI not found. Make sure ostk is installed and on PATH.",
        )
    except OstkError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    result["name"] = name
    return result


@router.post("/agentfiles/{name}/run")
async def run_agentfile(name: str, body: Optional[AgentfileRunRequest] = None):
    """Launch an agent from an Agentfile via ``ostk agentfile run``.

    This calls ``ostk agentfile run <path>`` in a subprocess. The agent registers
    itself with the ToriOS API on boot (via the BOOT directive), so it
    will appear in the Active tab automatically.
    """
    _validate_agentfile_name(name)
    from services.engine_lifecycle import assert_not_in_maintenance_mode

    assert_not_in_maintenance_mode()
    body = body or AgentfileRunRequest()

    # Find the Agentfile
    agentfile_path: Path | None = None
    for directory in [AGENTS_DIR, USER_AGENTFILES_DIR]:
        candidate = directory / f"{name}.agent"
        if candidate.resolve().parent == directory.resolve() and candidate.is_file():
            agentfile_path = candidate
            break

    if agentfile_path is None:
        raise HTTPException(status_code=404, detail=f"Agentfile '{name}' not found")

    # Build the canonical ostk agentfile run command
    cmd = ["ostk", "agentfile", "run"]
    for key in (body.env_passthrough or []):
        cmd.extend(["--env-passthrough", key])
    if body.runtime and body.runtime != "host":
        cmd.extend(["--runtime", body.runtime])
    cmd.append(str(agentfile_path))

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        reap_task = asyncio.create_task(_reap_subprocess(proc))
        _REAP_TASKS.add(reap_task)
        reap_task.add_done_callback(_REAP_TASKS.discard)
        # Do not await completion. The agent runs in the background.
        # Give it a moment to start, then return.
        await asyncio.sleep(0.5)
    except FileNotFoundError:
        raise HTTPException(
            status_code=500,
            detail="ostk CLI not found. Make sure ostk is installed and on PATH.",
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    parsed = _parse_agentfile(agentfile_path)
    return {
        "launched": name,
        "pid": proc.pid,
        "model": parsed.get("model", "auto"),
        "agentfile": str(agentfile_path),
    }
