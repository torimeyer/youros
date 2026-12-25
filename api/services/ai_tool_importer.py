"""Local AI tool importer for Claude, Antigravity (Gemini), and Codex (OpenAI).

Discovers non-secret memories, instructions, plans, and workspace metadata from
local AI tool directories, strips embedded credentials with ``secret_scanner``,
and saves imported items atomically into yourOS Specs or user MEMORY.md.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from services import secret_scanner, user_memory_store, user_rules_store
from services.atomic_io import atomic_write_text
from services.youros_paths import specs_dir, youros_home

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_SOURCE = 30
_MAX_READ_BYTES = 512 * 1024

SourceId = Literal["claude", "antigravity", "codex"]
ItemKind = Literal["memory", "instruction", "plan", "project", "skill"]
DestinationKind = Literal["specs", "memory", "rules"]

VALID_PREVIEW_SOURCES: tuple[str, ...] = ("claude", "antigravity", "codex")
VALID_APPLY_SOURCES: tuple[str, ...] = ("claude", "antigravity", "codex", "custom")

_SOURCE_META: dict[str, dict[str, str]] = {
    "claude": {
        "name": "Claude",
        "path_hint": "~/.claude/projects",
    },
    "antigravity": {
        "name": "Antigravity (Gemini)",
        "path_hint": "~/.gemini/antigravity/brain",
    },
    "codex": {
        "name": "Codex (OpenAI)",
        "path_hint": "~/.codex",
    },
}

_SECRET_EXACT_NAMES: frozenset[str] = frozenset({"auth.json", ".env"})
_SECRET_SUFFIXES: frozenset[str] = frozenset({".key", ".pem", ".crt", ".p12", ".pfx", ".env"})
_SECRET_SUBSTRINGS: tuple[str, ...] = ("credentials", "token", "secret", "oauth")

_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".system_generated",
        "scratch",
        "logs",
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
    }
)

_CODEX_WORKSPACE_KEYS: tuple[str, ...] = (
    "active-workspace-roots",
    "electron-saved-workspace-roots",
    "workspaces",
    "projects",
    "recentWorkspaces",
    "workspace_roots",
)

_MD_LINK_ONLY_RE = re.compile(r"^\s*(?:[-*]\s*)?\[[^\]]+\]\([^)]+\)\s*$")
_TRAILING_FOUR_DIGITS_RE = re.compile(r"(?:^|[-_])\d{4,}$")


@dataclass(frozen=True)
class _ImportCandidate:
    """Internal allowlist entry discovered by a local scan."""

    id: str
    source: str
    kind: ItemKind
    title: str
    subtitle: str
    destination: DestinationKind
    size_bytes: int
    updated_at: Optional[str]
    mtime: float
    file_path: Optional[Path] = None
    inline_content: Optional[str] = None

    def to_preview_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "subtitle": self.subtitle,
            "destination": self.destination,
            "size_bytes": self.size_bytes,
            "updated_at": self.updated_at,
        }


def _default_home_dir() -> Path:
    """Return the user's home directory (patchable in unit tests)."""
    return Path.home()


def _resolve_home_dir(home_dir: Optional[Path]) -> Path:
    return Path(home_dir).expanduser() if home_dir is not None else _default_home_dir()


def _is_secret_filename(path: Path) -> bool:
    """Return True if a filename matches credential or secret file patterns."""
    name = path.name.lower()
    if name in _SECRET_EXACT_NAMES:
        return True
    if name.startswith(".env.") or path.suffix.lower() in _SECRET_SUFFIXES:
        return True
    return any(marker in name for marker in _SECRET_SUBSTRINGS)


def _is_codex_runtime_artifact(path: Path) -> bool:
    """Return True for non-secret Codex runtime artifacts (.sqlite*, .tmp, .db)."""
    name = path.name.lower()
    if name == ".tmp" or name.endswith(".tmp") or name.endswith(".db"):
        return True
    return ".sqlite" in name


def _format_mtime_iso(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()


def _make_item_id(source: str, kind: str, unique_key: str) -> str:
    digest = hashlib.sha256(f"{source}:{kind}:{unique_key}".encode("utf-8")).hexdigest()
    return digest[:16]


def _read_utf8_safe(path: Path) -> Optional[str]:
    """Read a regular non-symlink UTF-8 text file safely, or return None."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = path.read_bytes()[:_MAX_READ_BYTES]
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split optional YAML frontmatter into a simple key-value dict and body."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end_idx: Optional[int] = None
    for idx in range(1, min(len(lines), 80)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        k = key.strip().lower()
        v = val.strip().strip('"').strip("'")
        if k and v:
            meta[k] = v
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return meta, body


def _extract_title(text: str, fallback: str) -> str:
    """Extract a human-friendly title from frontmatter or the first heading."""
    meta, body = _split_frontmatter(text)
    for key in ("title", "name"):
        if meta.get(key):
            return meta[key]
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                return heading
    return fallback


def _is_trivial_memory_index(path: Path, text: str) -> bool:
    """Return True if a MEMORY.md file only contains headings and markdown links."""
    if path.name.lower() != "memory.md":
        return False
    _meta, body = _split_frontmatter(text)
    substantive_lines = 0
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _MD_LINK_ONLY_RE.match(stripped):
            continue
        substantive_lines += 1
    return substantive_lines == 0


def _decode_claude_project_dir(encoded_name: str) -> Optional[Path]:
    """Decode a Claude encoded project directory name back to an existing Path.

    Claude encodes ``/Users/alice/my-app`` as ``-Users-alice-my-app``. Because
    individual directory names can themselves contain hyphens, this resolves
    existing path segments using a bounded longest-match search on disk.
    """
    if not encoded_name.startswith("-"):
        return None
    tokens = [tok for tok in encoded_name[1:].split("-") if tok]
    if not tokens:
        return None

    direct = Path("/" + "/".join(tokens))
    try:
        if direct.is_dir():
            return direct
    except OSError:
        pass

    probes = 0
    max_probes = 128
    failed_states: set[tuple[str, int]] = set()

    def _walk(cur: Path, idx: int) -> Optional[Path]:
        nonlocal probes
        if idx == len(tokens):
            return cur
        state = (str(cur), idx)
        if state in failed_states or probes >= max_probes:
            return None

        max_span = min(len(tokens), idx + 8)
        for end in range(max_span, idx, -1):
            if probes >= max_probes:
                break
            segment = "-".join(tokens[idx:end])
            candidate = cur / segment
            probes += 1
            try:
                is_dir = candidate.is_dir()
            except OSError:
                is_dir = False
            if is_dir:
                found = _walk(candidate, end)
                if found is not None:
                    return found
        failed_states.add(state)
        return None

    return _walk(Path("/"), 0)


def _build_file_candidate(
    *,
    source: str,
    kind: ItemKind,
    destination: DestinationKind,
    path: Path,
    subtitle: str,
    fallback_title: str,
    unique_key: str,
) -> Optional[_ImportCandidate]:
    text = _read_utf8_safe(path)
    if text is None or not text.strip():
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    title = _extract_title(text, fallback_title)
    return _ImportCandidate(
        id=_make_item_id(source, kind, unique_key),
        source=source,
        kind=kind,
        title=title,
        subtitle=subtitle,
        destination=destination,
        size_bytes=st.st_size,
        updated_at=_format_mtime_iso(st.st_mtime),
        mtime=st.st_mtime,
        file_path=path,
    )


def _is_path_within_home(target: Path, home: Path) -> bool:
    """Return True when ``target`` resolves inside ``home``."""
    try:
        resolved_home = home.resolve()
        resolved_target = target.resolve()
        resolved_target.relative_to(resolved_home)
        return True
    except (OSError, ValueError):
        return False


def _has_secret_path_component(target: Path, home: Path) -> bool:
    """Return True if ``target`` or any relative parent under ``home`` looks secret."""
    if _is_secret_filename(target):
        return True
    try:
        rel_parts = target.resolve().relative_to(home.resolve()).parts
    except (OSError, ValueError):
        return True
    return any(_is_secret_filename(Path(part)) for part in rel_parts)


def _scan_skills_dir(
    skills_dir: Path,
    *,
    home: Path,
    source: str,
    subtitle_prefix: str,
    seen_paths: set[Path],
) -> tuple[list[_ImportCandidate], int]:
    """Scan ``<skills_dir>/*/SKILL.md`` safely, allowing in-home non-secret symlinks."""
    skipped_secrets = 0
    try:
        if skills_dir.is_symlink():
            resolved_skills_dir = skills_dir.resolve(strict=True)
            if not resolved_skills_dir.is_dir():
                return [], 0
            if not _is_path_within_home(resolved_skills_dir, home):
                return [], 0
            if _has_secret_path_component(resolved_skills_dir, home):
                return [], 1
        elif not skills_dir.is_dir():
            return [], 0
    except OSError:
        return [], 0

    try:
        entries = sorted(skills_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return [], 0

    found: list[_ImportCandidate] = []
    for entry in entries:
        if entry.name.startswith(".") or entry.name in _SKIP_DIR_NAMES:
            continue

        if entry.is_symlink():
            try:
                resolved_entry = entry.resolve(strict=True)
            except OSError:
                continue
            if not resolved_entry.is_dir():
                continue
            if not _is_path_within_home(resolved_entry, home):
                continue
            if _is_secret_filename(entry) or _has_secret_path_component(resolved_entry, home):
                skipped_secrets += 1
                continue
        else:
            if entry.is_file():
                if _is_secret_filename(entry):
                    skipped_secrets += 1
                continue
            if not entry.is_dir():
                continue
            if _has_secret_path_component(entry, home):
                skipped_secrets += 1
                continue

        skill_md = entry / "SKILL.md"
        try:
            resolved_file = skill_md.resolve(strict=True)
        except OSError:
            continue
        if not resolved_file.is_file():
            continue
        if not _is_path_within_home(resolved_file, home):
            continue
        if _has_secret_path_component(resolved_file, home):
            skipped_secrets += 1
            continue
        if resolved_file in seen_paths:
            continue

        fallback = entry.name.replace("_", " ").replace("-", " ").title()
        cand = _build_file_candidate(
            source=source,
            kind="skill",
            destination="rules",
            path=resolved_file,
            subtitle=f"{subtitle_prefix} ({entry.name})",
            fallback_title=fallback,
            unique_key=f"skill:{entry.name}",
        )
        if cand is not None:
            found.append(cand)
            seen_paths.add(resolved_file)

    return found, skipped_secrets


def _prioritize_and_cap(candidates: list[_ImportCandidate]) -> list[_ImportCandidate]:
    """Keep all discovered chat rules and skills first, then fill with most recent items."""
    rules_items = [c for c in candidates if c.destination == "rules"]
    other_items = [c for c in candidates if c.destination != "rules"]
    rules_items.sort(key=lambda c: c.mtime, reverse=True)
    other_items.sort(key=lambda c: c.mtime, reverse=True)
    remaining = max(0, MAX_ITEMS_PER_SOURCE - len(rules_items))
    return rules_items + other_items[:remaining]


def _scan_claude(home: Path) -> tuple[bool, list[_ImportCandidate], int]:
    claude_dir = home / ".claude"
    projects_dir = claude_dir / "projects"
    global_claude_md = claude_dir / "CLAUDE.md"
    skills_dir = claude_dir / "skills"

    available = (
        projects_dir.is_dir()
        or global_claude_md.is_file()
        or skills_dir.is_dir()
        or claude_dir.is_dir()
    )
    if not available:
        return False, [], 0

    candidates: list[_ImportCandidate] = []
    seen_paths: set[Path] = set()
    skipped_secrets = 0

    # Check top-level files inside ~/.claude for secret files and CLAUDE.md
    if claude_dir.is_dir():
        try:
            top_entries = sorted(claude_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            top_entries = []
        for entry in top_entries:
            if entry.is_symlink() or not entry.is_file():
                continue
            if _is_secret_filename(entry):
                skipped_secrets += 1

    if global_claude_md.is_file() and not global_claude_md.is_symlink():
        cand = _build_file_candidate(
            source="claude",
            kind="instruction",
            destination="rules",
            path=global_claude_md,
            subtitle="~/.claude/CLAUDE.md",
            fallback_title="Claude Global Instructions",
            unique_key="global:CLAUDE.md",
        )
        if cand is not None:
            candidates.append(cand)
            seen_paths.add(global_claude_md.resolve())

    skill_cands, skill_skipped = _scan_skills_dir(
        skills_dir,
        home=home,
        source="claude",
        subtitle_prefix="Claude skill",
        seen_paths=seen_paths,
    )
    candidates.extend(skill_cands)
    skipped_secrets += skill_skipped

    if projects_dir.is_dir():
        try:
            proj_dirs = sorted(projects_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            proj_dirs = []
        for proj_dir in proj_dirs:
            if proj_dir.is_symlink() or not proj_dir.is_dir():
                continue
            label = proj_dir.name.strip("-") or proj_dir.name
            mem_dir = proj_dir / "memory"
            if mem_dir.is_dir() and not mem_dir.is_symlink():
                try:
                    mem_entries = sorted(mem_dir.iterdir(), key=lambda p: p.name)
                except OSError:
                    mem_entries = []
                for entry in mem_entries:
                    if entry.is_symlink() or not entry.is_file():
                        continue
                    if _is_secret_filename(entry):
                        skipped_secrets += 1
                        continue
                    if entry.suffix.lower() != ".md":
                        continue
                    text = _read_utf8_safe(entry)
                    if text is None or not text.strip():
                        continue
                    if _is_trivial_memory_index(entry, text):
                        continue
                    resolved = entry.resolve()
                    if resolved in seen_paths:
                        continue
                    cand = _build_file_candidate(
                        source="claude",
                        kind="memory",
                        destination="memory",
                        path=entry,
                        subtitle=f"Claude project memory: {entry.name}",
                        fallback_title=entry.stem.replace("_", " ").replace("-", " ").title(),
                        unique_key=f"memory:{proj_dir.name}/{entry.name}",
                    )
                    if cand is not None:
                        candidates.append(cand)
                        seen_paths.add(resolved)

            # Discover CLAUDE.md inside decoded existing project directory
            decoded_dir = _decode_claude_project_dir(proj_dir.name)
            if decoded_dir is not None:
                proj_claude_md = decoded_dir / "CLAUDE.md"
                if proj_claude_md.is_file() and not proj_claude_md.is_symlink():
                    resolved = proj_claude_md.resolve()
                    if resolved not in seen_paths:
                        proj_title = f"{decoded_dir.name} Instructions"
                        cand = _build_file_candidate(
                            source="claude",
                            kind="instruction",
                            destination="specs",
                            path=proj_claude_md,
                            subtitle=f"Project CLAUDE.md ({decoded_dir.name})",
                            fallback_title=proj_title,
                            unique_key=f"project:{proj_dir.name}/CLAUDE.md",
                        )
                        if cand is not None:
                            candidates.append(cand)
                            seen_paths.add(resolved)
                            label = decoded_dir.name

            # Also count any secret files directly inside the encoded project folder
            try:
                for p_entry in proj_dir.iterdir():
                    if p_entry.is_file() and not p_entry.is_symlink() and _is_secret_filename(p_entry):
                        skipped_secrets += 1
            except OSError:
                pass
            _ = label

    return True, _prioritize_and_cap(candidates), skipped_secrets


def _scan_antigravity(home: Path) -> tuple[bool, list[_ImportCandidate], int]:
    gemini_dir = home / ".gemini"
    gemini_md = gemini_dir / "GEMINI.md"
    skills_dir = gemini_dir / "config" / "skills"
    brain_dir = gemini_dir / "antigravity" / "brain"

    available = (
        brain_dir.is_dir()
        or (gemini_md.is_file() and not gemini_md.is_symlink())
        or skills_dir.is_dir()
    )
    if not available:
        return False, [], 0

    candidates: list[_ImportCandidate] = []
    seen_paths: set[Path] = set()
    skipped_secrets = 0

    if gemini_md.is_file() and not gemini_md.is_symlink():
        cand = _build_file_candidate(
            source="antigravity",
            kind="instruction",
            destination="rules",
            path=gemini_md,
            subtitle="~/.gemini/GEMINI.md",
            fallback_title="Gemini Global Rules",
            unique_key="global:GEMINI.md",
        )
        if cand is not None:
            candidates.append(cand)
            seen_paths.add(gemini_md.resolve())

    skill_cands, skill_skipped = _scan_skills_dir(
        skills_dir,
        home=home,
        source="antigravity",
        subtitle_prefix="Antigravity skill",
        seen_paths=seen_paths,
    )
    candidates.extend(skill_cands)
    skipped_secrets += skill_skipped

    if brain_dir.is_dir():
        try:
            conv_dirs = sorted(brain_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            conv_dirs = []

        for conv_dir in conv_dirs:
            if conv_dir.is_symlink() or not conv_dir.is_dir():
                continue
            if conv_dir.name in _SKIP_DIR_NAMES or conv_dir.name.startswith("."):
                continue

            short_conv = conv_dir.name[:8]
            for dirpath, dirnames, filenames in os.walk(conv_dir, topdown=True, followlinks=False):
                dirnames[:] = sorted(
                    d for d in dirnames if d not in _SKIP_DIR_NAMES and not d.startswith(".")
                )
                parent = Path(dirpath)
                for filename in sorted(filenames):
                    file_path = parent / filename
                    if file_path.is_symlink() or not file_path.is_file():
                        continue
                    if _is_secret_filename(file_path):
                        skipped_secrets += 1
                        continue
                    if file_path.suffix.lower() != ".md":
                        continue
                    rel = file_path.relative_to(conv_dir).as_posix()
                    fallback = file_path.stem.replace("_", " ").replace("-", " ").title()
                    cand = _build_file_candidate(
                        source="antigravity",
                        kind="plan",
                        destination="specs",
                        path=file_path,
                        subtitle=f"Antigravity artifact ({short_conv}/{rel})",
                        fallback_title=fallback,
                        unique_key=f"brain:{conv_dir.name}/{rel}",
                    )
                    if cand is not None:
                        candidates.append(cand)

    return True, _prioritize_and_cap(candidates), skipped_secrets


def _extract_codex_workspaces(state_path: Path) -> list[tuple[str, str]]:
    """Extract (name, path_str) workspace entries from .codex-global-state.json."""
    text = _read_utf8_safe(state_path)
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []

    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key in _CODEX_WORKSPACE_KEYS:
        raw_val = data.get(key)
        if not isinstance(raw_val, list):
            continue
        for entry in raw_val:
            ws_path = ""
            ws_name = ""
            if isinstance(entry, str) and entry.strip():
                ws_path = entry.strip()
                ws_name = Path(ws_path).name or ws_path
            elif isinstance(entry, dict):
                ws_path = str(entry.get("path") or entry.get("root") or "").strip()
                ws_name = str(entry.get("name") or "").strip() or (Path(ws_path).name if ws_path else "")
            if ws_path and ws_path not in seen:
                seen.add(ws_path)
                found.append((ws_name or ws_path, ws_path))
    return found


def _scan_codex(home: Path) -> tuple[bool, list[_ImportCandidate], int]:
    codex_dir = home / ".codex"
    if not codex_dir.is_dir():
        return False, [], 0

    candidates: list[_ImportCandidate] = []
    seen_paths: set[Path] = set()
    skipped_secrets = 0

    # Top-level files in ~/.codex
    try:
        top_entries = sorted(codex_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        top_entries = []

    for entry in top_entries:
        if entry.is_symlink() or not entry.is_file():
            continue
        if _is_secret_filename(entry):
            skipped_secrets += 1
            continue
        if _is_codex_runtime_artifact(entry):
            continue
        if entry.suffix.lower() == ".md":
            fallback = entry.stem.replace("_", " ").replace("-", " ").title()
            cand = _build_file_candidate(
                source="codex",
                kind="instruction",
                destination="rules",
                path=entry,
                subtitle=f"~/.codex/{entry.name}",
                fallback_title=fallback,
                unique_key=f"top:{entry.name}",
            )
            if cand is not None:
                candidates.append(cand)
                seen_paths.add(entry.resolve())

    # Skills under ~/.codex/skills/*/SKILL.md
    skill_cands, skill_skipped = _scan_skills_dir(
        codex_dir / "skills",
        home=home,
        source="codex",
        subtitle_prefix="Codex skill",
        seen_paths=seen_paths,
    )
    candidates.extend(skill_cands)
    skipped_secrets += skill_skipped

    # Memories under ~/.codex/memories or ~/.codex/memory
    for mem_dirname in ("memories", "memory"):
        mem_dir = codex_dir / mem_dirname
        if not mem_dir.is_dir() or mem_dir.is_symlink():
            continue
        try:
            mem_entries = sorted(mem_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            mem_entries = []
        for entry in mem_entries:
            if entry.is_symlink() or not entry.is_file():
                continue
            if _is_secret_filename(entry):
                skipped_secrets += 1
                continue
            if _is_codex_runtime_artifact(entry):
                continue
            if entry.suffix.lower() != ".md":
                continue
            fallback = entry.stem.replace("_", " ").replace("-", " ").title()
            cand = _build_file_candidate(
                source="codex",
                kind="memory",
                destination="memory",
                path=entry,
                subtitle=f"~/.codex/{mem_dirname}/{entry.name}",
                fallback_title=fallback,
                unique_key=f"{mem_dirname}:{entry.name}",
            )
            if cand is not None:
                candidates.append(cand)

    # Workspace entries from .codex-global-state.json
    state_path = codex_dir / ".codex-global-state.json"
    if state_path.is_file() and not state_path.is_symlink():
        try:
            state_mtime = state_path.stat().st_mtime
        except OSError:
            state_mtime = 0.0
        for ws_name, ws_path in _extract_codex_workspaces(state_path):
            body_parts = [
                f"Workspace path: `{ws_path}`",
                "",
                "Imported from Codex global workspace state.",
            ]
            ws_agents = Path(ws_path) / "AGENTS.md"
            if ws_agents.is_file() and not ws_agents.is_symlink():
                agents_text = _read_utf8_safe(ws_agents)
                if agents_text and agents_text.strip():
                    body_parts.extend(["", "## Workspace AGENTS.md", "", agents_text.strip()])
            inline_md = "\n".join(body_parts) + "\n"
            candidates.append(
                _ImportCandidate(
                    id=_make_item_id("codex", "project", f"workspace:{ws_path}"),
                    source="codex",
                    kind="project",
                    title=f"Codex Workspace: {ws_name}",
                    subtitle=f"Codex workspace ({ws_name})",
                    destination="specs",
                    size_bytes=len(inline_md.encode("utf-8")),
                    updated_at=_format_mtime_iso(state_mtime) if state_mtime else None,
                    mtime=state_mtime,
                    file_path=None,
                    inline_content=inline_md,
                )
            )

    return True, _prioritize_and_cap(candidates), skipped_secrets


def _scan_source(source: str, *, home_dir: Optional[Path] = None) -> tuple[bool, list[_ImportCandidate], int]:
    home = _resolve_home_dir(home_dir)
    if source == "claude":
        return _scan_claude(home)
    if source == "antigravity":
        return _scan_antigravity(home)
    if source == "codex":
        return _scan_codex(home)
    raise ValueError(f"Unknown import source: {source}")


def _build_source_summary(source: str, available: bool, item_count: int) -> str:
    label = _SOURCE_META[source]["name"]
    if not available:
        return f"No local {label} folder found on this Mac."
    if item_count == 0:
        return f"{label} folder found, with no importable notes yet."
    noun = "item" if item_count == 1 else "items"
    return f"{item_count} local {noun} ready to preview and import."


def list_import_sources(home_dir: Optional[Path] = None) -> list[dict]:
    """List supported local AI tool sources with availability and item counts."""
    results: list[dict] = []
    for source_id in VALID_PREVIEW_SOURCES:
        meta = _SOURCE_META[source_id]
        available, candidates, _skipped = _scan_source(source_id, home_dir=home_dir)
        item_count = len(candidates)
        results.append(
            {
                "id": source_id,
                "name": meta["name"],
                "available": available,
                "path_hint": meta["path_hint"],
                "item_count": item_count,
                "summary": _build_source_summary(source_id, available, item_count),
            }
        )
    return results


def preview_import(source: str, *, home_dir: Optional[Path] = None) -> dict:
    """Return a safe preview of importable items for a local AI tool source."""
    if source not in VALID_PREVIEW_SOURCES:
        raise ValueError(f"Unknown import source: {source}")
    available, candidates, skipped_secrets = _scan_source(source, home_dir=home_dir)
    return {
        "source": source,
        "available": available,
        "items": [c.to_preview_dict() for c in candidates],
        "skipped_secret_files": skipped_secrets,
    }


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    cleaned = cleaned[:48].strip("-")
    if not cleaned:
        cleaned = "note"
    if _TRAILING_FOUR_DIGITS_RE.search(cleaned):
        cleaned = f"{cleaned}-note"
    return cleaned


def _yaml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()


def _source_display_name(source: str) -> str:
    meta = _SOURCE_META.get(source)
    return meta["name"] if meta else "Uploaded note"


def _resolve_specs_dir(data_dir: Optional[Path]) -> Path:
    if data_dir is not None:
        return Path(data_dir) / "specs"
    return specs_dir()


def _resolve_memory_path(data_dir: Optional[Path]) -> Path:
    if data_dir is not None:
        return Path(data_dir) / "users" / "default" / "MEMORY.md"
    return youros_home() / "users" / "default" / "MEMORY.md"


def _save_spec_item(
    *,
    source: str,
    item_id: str,
    title: str,
    clean_body: str,
    data_dir: Optional[Path],
    used_paths: set[Path],
) -> Path:
    target_dir = _resolve_specs_dir(data_dir)
    slug = _slugify(title)
    dest_path = target_dir / f"imported-{source}-{slug}.md"
    if dest_path in used_paths:
        dest_path = target_dir / f"imported-{source}-{slug}-i{item_id[:6]}.md"
    used_paths.add(dest_path)

    source_name = _source_display_name(source)
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rendered = (
        "---\n"
        f'title: "{_yaml_escape(title)}"\n'
        "status: draft\n"
        f"created_at: {created_at}\n"
        f"source: {source}\n"
        "---\n\n"
        f"# {title}\n\n"
        f"_Imported from {source_name}_\n\n"
        f"{clean_body.strip()}\n"
    )
    atomic_write_text(dest_path, rendered)
    return dest_path


def _extract_memory_bullets(title: str, source_name: str, clean_text: str) -> list[str]:
    _meta, body = _split_frontmatter(clean_text)
    lines: list[str] = []
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(("- ", "* ")):
            stripped = stripped[2:].strip()
        if stripped:
            lines.append(" ".join(stripped.split()))

    if not lines:
        return [f"[{source_name}] {title}"]

    bullets: list[str] = []
    for idx, line in enumerate(lines[:20]):
        if idx == 0:
            bullets.append(f"[{source_name}: {title}] {line}")
        else:
            bullets.append(f"[{source_name}] {line}")
    return bullets


def _append_memory_atomic_fallback(target_path: Path, section: str, bullets: list[str]) -> None:
    existing = ""
    if target_path.exists():
        try:
            existing = target_path.read_text(encoding="utf-8")
        except OSError:
            existing = ""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    heading = f"# {section}"
    content = user_memory_store._ensure_section(existing, section)
    for bullet_text in bullets:
        bullet_line = f"- {bullet_text} <!-- added {ts} -->"
        content = user_memory_store._insert_bullet(content, heading, bullet_line)
    atomic_write_text(target_path, content)


def _save_memory_item(
    *,
    source: str,
    title: str,
    clean_body: str,
    data_dir: Optional[Path],
) -> Path:
    source_name = _source_display_name(source)
    section = "Imported"
    bullets = _extract_memory_bullets(title, source_name, clean_body)
    target_path = _resolve_memory_path(data_dir)

    use_store = False
    if data_dir is None:
        try:
            store_path = user_memory_store._memory_path()
            use_store = store_path.resolve() == target_path.resolve()
        except Exception:
            use_store = False

    if use_store:
        try:
            for bullet_text in bullets:
                user_memory_store.append_bullet(section, bullet_text)
            return user_memory_store._memory_path()
        except Exception as exc:
            logger.warning("user_memory_store write failed, falling back to atomic write: %s", exc)

    _append_memory_atomic_fallback(target_path, section, bullets)
    return target_path


def _redact_payload(title: str, raw_text: str, source_name: str) -> tuple[str, str, int]:
    title_findings = secret_scanner.scan_text(title, source_name=source_name)
    body_findings = secret_scanner.scan_text(raw_text, source_name=source_name)
    clean_title = secret_scanner.redact_secrets(title).strip() or "Imported Note"
    clean_body = secret_scanner.redact_secrets(raw_text)
    return clean_title, clean_body, len(title_findings) + len(body_findings)


def apply_import(
    source: str,
    item_ids: list[str],
    *,
    custom_upload: Optional[dict] = None,
    home_dir: Optional[Path] = None,
    data_dir: Optional[Path] = None,
) -> dict:
    """Import selected allowlisted local items and optional custom upload safely."""
    if source not in VALID_APPLY_SOURCES:
        raise ValueError(f"Unknown import source: {source}")

    candidates_by_id: dict[str, _ImportCandidate] = {}
    if source in VALID_PREVIEW_SOURCES:
        _available, candidates, _skipped = _scan_source(source, home_dir=home_dir)
        candidates_by_id = {c.id: c for c in candidates}

    imported: list[dict] = []
    redacted_secrets_count = 0
    used_spec_paths: set[Path] = set()
    seen_ids: set[str] = set()

    for requested_id in item_ids:
        if not isinstance(requested_id, str) or requested_id in seen_ids:
            continue
        seen_ids.add(requested_id)
        candidate = candidates_by_id.get(requested_id)
        if candidate is None:
            # Unknown or path-traversal IDs are ignored safely.
            continue

        if candidate.inline_content is not None:
            raw_text = candidate.inline_content
        elif candidate.file_path is not None:
            raw_text = _read_utf8_safe(candidate.file_path) or ""
        else:
            raw_text = ""
        if not raw_text.strip():
            continue

        if candidate.destination == "rules":
            clean_title = secret_scanner.redact_secrets(candidate.title).strip() or "Imported Rule"
            if candidate.kind == "skill" and candidate.file_path is not None:
                slug_hint = candidate.file_path.parent.name
            else:
                slug_hint = f"{source}-{clean_title}"
            saved_path, found_count = user_rules_store.save_rule(
                candidate.title,
                raw_text,
                source=_source_display_name(source),
                slug_hint=slug_hint,
                data_dir=data_dir,
            )
            redacted_secrets_count += found_count
        else:
            clean_title, clean_body, found_count = _redact_payload(
                candidate.title, raw_text, candidate.subtitle
            )
            redacted_secrets_count += found_count

            if candidate.destination == "memory":
                saved_path = _save_memory_item(
                    source=source,
                    title=clean_title,
                    clean_body=clean_body,
                    data_dir=data_dir,
                )
            else:
                saved_path = _save_spec_item(
                    source=source,
                    item_id=candidate.id,
                    title=clean_title,
                    clean_body=clean_body,
                    data_dir=data_dir,
                    used_paths=used_spec_paths,
                )

        imported.append(
            {
                "id": candidate.id,
                "title": clean_title,
                "destination": candidate.destination,
                "saved_path": str(saved_path),
            }
        )

    if custom_upload is not None:
        raw_content = str(custom_upload.get("content") or "")
        if not raw_content.strip():
            raise ValueError("Custom upload content cannot be empty")
        raw_title = str(custom_upload.get("title") or "Imported Note").strip() or "Imported Note"
        destination = str(custom_upload.get("destination") or "specs").strip().lower()
        if destination not in ("specs", "memory", "rules"):
            raise ValueError(f"Invalid import destination: {destination}")

        upload_id = _make_item_id(source, "upload", f"{raw_title}:{len(raw_content)}")

        if destination == "rules":
            clean_title = secret_scanner.redact_secrets(raw_title).strip() or "Imported Rule"
            saved_path, found_count = user_rules_store.save_rule(
                raw_title,
                raw_content,
                source=_source_display_name(source),
                data_dir=data_dir,
            )
            redacted_secrets_count += found_count
        else:
            clean_title, clean_body, found_count = _redact_payload(
                raw_title, raw_content, "custom_upload"
            )
            redacted_secrets_count += found_count

            if destination == "memory":
                saved_path = _save_memory_item(
                    source=source,
                    title=clean_title,
                    clean_body=clean_body,
                    data_dir=data_dir,
                )
            else:
                saved_path = _save_spec_item(
                    source=source,
                    item_id=upload_id,
                    title=clean_title,
                    clean_body=clean_body,
                    data_dir=data_dir,
                    used_paths=used_spec_paths,
                )

        imported.append(
            {
                "id": upload_id,
                "title": clean_title,
                "destination": destination,
                "saved_path": str(saved_path),
            }
        )

    return {
        "ok": True,
        "imported_count": len(imported),
        "redacted_secrets_count": redacted_secrets_count,
        "imported": imported,
    }
