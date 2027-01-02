import asyncio
import logging
import subprocess
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services.ai_backend import get_ai_client
from services.workspace_bootstrap import (
    ensure_workspace_tasks_ready,
    WorkspaceValidationError,
    get_three_provider_status,
    resolve_active_workspace,
    validate_and_save_workspace,
)

router = APIRouter(tags=["onboarding"])

logger = logging.getLogger(__name__)


# --- Request / Response models ---

class StarterPackItem(BaseModel):
    kind: Literal["skill", "agent"]
    id: str
    name: str
    description: str
    default_selected: bool


class IntentRequest(BaseModel):
    intent: Literal["writing", "personal", "coding", "research", "work_role", "sales", "general", "marketing", "founder", "support", "designer"]
    role: Optional[str] = None


class IntentResponse(BaseModel):
    starter_pack: list[StarterPackItem]


# --- Intent → starter pack mapping ---

# Only agents from services/agent_lineup.py, so what setup offers is what the
# Templates tab has.
_INTENT_PACKS: dict[str, list[dict]] = {
    "writing": [
        {"id": "builtin-deep-research", "default_selected": True},
        {"id": "builtin-inbox-catch-up", "default_selected": True},
        {"id": "builtin-weekly-update", "default_selected": True},
        {"id": "builtin-plan-my-day", "default_selected": False},
    ],
    "personal": [
        {"id": "builtin-plan-my-day", "default_selected": True},
        {"id": "builtin-inbox-catch-up", "default_selected": True},
        {"id": "builtin-compare-my-options", "default_selected": True},
        {"id": "builtin-home-trip-planner", "default_selected": False},
        {"id": "builtin-follow-up-for-me", "default_selected": False},
    ],
    "coding": [
        {"id": "builtin-fix-a-bug", "default_selected": True},
        {"id": "builtin-check-my-changes", "default_selected": True},
        {"id": "builtin-plan-a-feature", "default_selected": True},
        {"id": "builtin-explain-project", "default_selected": False},
    ],
    "research": [
        {"id": "builtin-deep-research", "default_selected": True},
        {"id": "builtin-compare-my-options", "default_selected": True},
        {"id": "builtin-plan-my-day", "default_selected": False},
        {"id": "builtin-weekly-update", "default_selected": False},
    ],
    "work_role": [
        {"id": "builtin-plan-my-day", "default_selected": True},
        {"id": "builtin-meeting-prep", "default_selected": True},
        {"id": "builtin-weekly-update", "default_selected": True},
        {"id": "builtin-inbox-catch-up", "default_selected": False},
        {"id": "builtin-competitor-check", "default_selected": False},
    ],
    "sales": [
        {"id": "builtin-meeting-prep", "default_selected": True},
        {"id": "builtin-follow-up-for-me", "default_selected": True},
        {"id": "builtin-inbox-catch-up", "default_selected": True},
        {"id": "builtin-competitor-check", "default_selected": False},
        {"id": "builtin-deep-research", "default_selected": False},
    ],
    "general": [
        {"id": "builtin-plan-my-day", "default_selected": True},
        {"id": "builtin-inbox-catch-up", "default_selected": True},
        {"id": "builtin-what-did-i-miss", "default_selected": True},
        {"id": "builtin-deep-research", "default_selected": True},
        {"id": "builtin-compare-my-options", "default_selected": False},
    ],
    "marketing": [
        {"id": "builtin-competitor-check", "default_selected": True},
        {"id": "builtin-deep-research", "default_selected": True},
        {"id": "builtin-weekly-update", "default_selected": True},
        {"id": "builtin-plan-my-day", "default_selected": False},
    ],
    "founder": [
        {"id": "builtin-plan-my-day", "default_selected": True},
        {"id": "builtin-follow-up-for-me", "default_selected": True},
        {"id": "builtin-competitor-check", "default_selected": True},
        {"id": "builtin-weekly-update", "default_selected": True},
        {"id": "builtin-plan-a-feature", "default_selected": False},
    ],
    "support": [
        {"id": "builtin-inbox-catch-up", "default_selected": True},
        {"id": "builtin-follow-up-for-me", "default_selected": True},
        {"id": "builtin-what-did-i-miss", "default_selected": True},
        {"id": "builtin-weekly-update", "default_selected": False},
    ],
    "designer": [
        {"id": "builtin-deep-research", "default_selected": True},
        {"id": "builtin-plan-my-day", "default_selected": True},
        {"id": "builtin-meeting-prep", "default_selected": True},
        {"id": "builtin-compare-my-options", "default_selected": False},
    ],
}


# --- First-runs hints (static, keyed by intent) ---

_FIRST_RUNS_HINTS: dict[str, list[dict]] = {
    "writing": [
        {"label": "Draft a blog post", "seed": "Help me draft a blog post about ", "kind": "chat"},
        {"label": "Polish a draft", "seed": "Here's a draft I'd like help polishing: ", "kind": "chat"},
        {"label": "Write three headlines", "seed": "Write me three headline options for: ", "kind": "chat"},
    ],
    "personal": [
        {"label": "Plan today", "seed": "Help me plan my day. Here's what I need to get done: ", "kind": "chat"},
        {"label": "Summarize an email", "seed": "Here's an email I need to summarize: ", "kind": "chat"},
        {"label": "Set a reminder", "seed": "Remind me to ", "kind": "task"},
    ],
    "coding": [
        {"label": "Refactor a function", "seed": "Help me refactor this function: ", "kind": "chat"},
        {"label": "Diagnose a failing test", "seed": "Help me figure out why this test is failing: ", "kind": "chat"},
        {"label": "Write a README section", "seed": "Write a README section for ", "kind": "chat"},
    ],
    "research": [
        {"label": "Summarize a paper or article", "seed": "Summarize this for me: ", "kind": "chat"},
        {"label": "Compare two things", "seed": "Compare these two for me: ", "kind": "chat"},
        {"label": "Build a reading list", "seed": "Build a reading list on the topic of ", "kind": "chat"},
    ],
    "work_role": [
        {"label": "Draft a status update", "seed": "Draft a status update for my team about ", "kind": "chat"},
        {"label": "Prep for a meeting", "seed": "Help me prepare for a meeting about ", "kind": "chat"},
        {"label": "Write a brief", "seed": "Write a brief for ", "kind": "chat"},
    ],
    "sales": [
        {"label": "Research a prospect", "seed": "Research this company for me: ", "kind": "chat"},
        {"label": "Draft an outreach email", "seed": "Help me write an outreach email to ", "kind": "chat"},
        {"label": "Prep for a call", "seed": "Help me prepare for a sales call with ", "kind": "chat"},
    ],
    "general": [
        {"label": "Build something", "seed": "Build this for me: ", "kind": "chat"},
        {"label": "Research a topic", "seed": "Research this for me: ", "kind": "chat"},
        {"label": "Brainstorm ideas", "seed": "Give me ideas for ", "kind": "chat"},
    ],
    "marketing": [
        {"label": "Draft a campaign brief", "seed": "Help me draft a campaign brief for ", "kind": "chat"},
        {"label": "Brainstorm campaign ideas", "seed": "Give me ideas for a marketing campaign about ", "kind": "chat"},
        {"label": "Write social copy", "seed": "Write a social media post about ", "kind": "chat"},
    ],
    "founder": [
        {"label": "Draft an investor update", "seed": "Help me write an investor update about ", "kind": "chat"},
        {"label": "Research a market", "seed": "Research this market for me: ", "kind": "chat"},
        {"label": "Write a product brief", "seed": "Write a product brief for ", "kind": "chat"},
    ],
    "support": [
        {"label": "Draft a customer reply", "seed": "Help me reply to this customer message: ", "kind": "chat"},
        {"label": "Explain something simply", "seed": "Explain this in plain language: ", "kind": "chat"},
        {"label": "Summarize a support issue", "seed": "Summarize this support issue for me: ", "kind": "chat"},
    ],
    "designer": [
        {"label": "Critique a design", "seed": "Give me feedback on this design: ", "kind": "chat"},
        {"label": "Brainstorm visual ideas", "seed": "Give me visual ideas for ", "kind": "chat"},
        {"label": "Explain a design choice", "seed": "Help me explain this design decision: ", "kind": "chat"},
    ],
}


class FirstRunsItem(BaseModel):
    label: str
    seed: str
    kind: Literal["chat", "task"]


class FirstRunsResponse(BaseModel):
    hints: list[FirstRunsItem]


@router.get("/onboarding/first-runs", response_model=FirstRunsResponse)
async def first_runs(intent: str = "writing"):
    """Return 3 concrete starter actions tailored to the user's intent."""
    raw = _FIRST_RUNS_HINTS.get(intent, _FIRST_RUNS_HINTS["writing"])
    return FirstRunsResponse(hints=[FirstRunsItem(**h) for h in raw])


class EnableHooksRequest(BaseModel):
    scope: Optional[Literal['everywhere', 'repo', 'myos-only']] = None
    path: Optional[str] = None


@router.post("/onboarding/enable-myos-hooks")
async def enable_myos_hooks(body: EnableHooksRequest = EnableHooksRequest()):
    """Run youros-track.sh to configure yourOS hooks in Claude Code.

    scope='everywhere': install machine-wide hook at ~/.claude/settings.json
    scope='repo': run youros-track.sh against the provided directory path
    scope='myos-only': no-op, return success without changes
    No scope: keep existing behavior (run youros-track.sh in repo root).
    """
    if body.scope == 'myos-only':
        return {"enabled": True, "method": "myos-only"}

    from config import get_active_repo_path
    from services.app_paths import get_app_assets_dir

    bundled_script = get_app_assets_dir() / "youros-track.sh"
    fallback_script = Path(__file__).resolve().parents[2] / "youros-track.sh"
    script = bundled_script if bundled_script.exists() else fallback_script

    cmd: list[str] = [str(script)]
    cwd = str(get_active_repo_path())

    if body.scope == 'everywhere':
        cmd.append('--global')
    elif body.scope == 'repo':
        if not body.path or not body.path.strip():
            return {"enabled": False, "error": "path is required when scope is 'repo'"}
        raw_path = body.path.strip()
        if raw_path.startswith("-"):
            return {"enabled": False, "error": "Invalid path: path must not start with '-'"}
        try:
            resolved = Path(raw_path).expanduser().resolve()
        except Exception as exc:
            return {"enabled": False, "error": f"Invalid path: {exc}"}
        if not resolved.is_dir():
            return {
                "enabled": False,
                "error": f"Path does not exist or is not a directory: {raw_path}",
            }
        cmd.append(str(resolved))

    try:
        result = await asyncio.to_thread(
            subprocess.run,
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as exc:
        return {"enabled": False, "error": str(exc)}
    if result.returncode != 0:
        return {"enabled": False, "error": result.stderr.strip() or f"exit {result.returncode}"}
    return {"enabled": True, "method": body.scope or "track"}


def _build_static_pack(intent_id: str) -> list[StarterPackItem]:
    """Deterministic starter pack from _INTENT_PACKS + BUILTIN_AGENT_TEMPLATES.

    No LLM, no network. This is the guaranteed result for a known intent so the
    onboarding "Your starter agents" step always resolves instantly, even with
    no API key or a slow or unavailable model.
    """
    from services.agent_templates_store import BUILTIN_AGENT_TEMPLATES

    by_id = {t["id"]: t for t in BUILTIN_AGENT_TEMPLATES}
    pack: list[StarterPackItem] = []
    for spec in _INTENT_PACKS.get(intent_id, []):
        tpl = by_id.get(spec["id"])
        if tpl is None:
            continue
        pack.append(StarterPackItem(
            kind="agent",
            id=tpl["id"],
            name=tpl["name"],
            description=tpl["description"],
            default_selected=bool(spec.get("default_selected", True)),
        ))
    return pack


@router.post("/onboarding/intent", response_model=IntentResponse)
async def intent(body: IntentRequest):
    """Return a deterministic starter pack for the user's intent.

    Builds the pack instantly from _INTENT_PACKS with no LLM call, so the
    onboarding "Your starter agents" step resolves in milliseconds instead of
    waiting up to 6s for an AI personalization pass that was not worth the spinner.
    """
    pack = _build_static_pack(body.intent)
    if not pack:
        # body.intent is constrained by IntentRequest's Literal, so every value
        # has a pack. This guard is defensive against a future intent added to
        # the Literal but not to _INTENT_PACKS.
        raise HTTPException(status_code=404, detail=f"No starter pack defined for intent '{body.intent}'.")
    return IntentResponse(starter_pack=pack)


# --- First-run workspace folder selection & 3-provider summary ---


class WorkspaceStatusResponse(BaseModel):
    configured: bool
    needs_folder_choice: bool
    workspace_root: Optional[str] = None
    source: str
    suggested_default: str


class WorkspaceSaveRequest(BaseModel):
    path: str
    create_if_missing: bool = False


class WorkspaceSaveResponse(BaseModel):
    configured: bool
    needs_folder_choice: bool
    workspace_root: str
    created: bool
    source: str


class OnboardingProviderItem(BaseModel):
    id: Literal["claude", "gemini", "codex"]
    name: str
    status: Literal["ready", "needs_sign_in", "install_required"]
    detected_path: Optional[str] = None
    plain_status: str
    action_label: str


class OnboardingProvidersResponse(BaseModel):
    providers: list[OnboardingProviderItem]
    ready_count: int
    minimum_required: int = 1


@router.get("/onboarding/workspace", response_model=WorkspaceStatusResponse)
async def get_onboarding_workspace():
    """Report whether an active project folder is configured or needs first-run selection."""
    return WorkspaceStatusResponse(**resolve_active_workspace())


@router.post("/onboarding/workspace", response_model=WorkspaceSaveResponse)
async def save_onboarding_workspace(body: WorkspaceSaveRequest):
    """Validate and save the user's chosen project folder."""
    try:
        saved = validate_and_save_workspace(
            body.path,
            create_if_missing=body.create_if_missing,
        )
    except (WorkspaceValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        await asyncio.to_thread(ensure_workspace_tasks_ready, Path(saved["workspace_root"]))
    except WorkspaceValidationError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    try:
        from services.decisions_store import ensure_decisions_mirror
        await asyncio.to_thread(ensure_decisions_mirror, Path(saved["workspace_root"]))
    except Exception:
        pass
    return WorkspaceSaveResponse(**saved)


@router.get("/onboarding/providers", response_model=OnboardingProvidersResponse)
async def get_onboarding_providers():
    """Return local connection status for Claude, Gemini, and Codex."""
    items = [OnboardingProviderItem(**item) for item in get_three_provider_status()]
    ready_count = sum(1 for item in items if item.status == "ready")
    return OnboardingProvidersResponse(
        providers=items,
        ready_count=ready_count,
        minimum_required=1,
    )
