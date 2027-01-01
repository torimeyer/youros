"""Save and reuse plan workflows across projects without leaking private project data.

Implements Release 2E portability:
1. ``scan_custom_instructions_for_sensitive_data`` flags folder paths, network
   addresses, emails, and secret keys or tokens so a person inspects and
   acknowledges them before saving.
2. ``export_reusable_workflow`` copies only portable workflow structure
   (stages, order, roles, check rules, human approval requirements, and generic
   custom instructions) while stripping project paths, keys, run results,
   receipts, agent names, task IDs, and past approvals.
3. ``instantiate_reusable_workflow_for_project`` requires fresh project inputs
   (``test_command``, ``app_folder``, ``target_branch``, ``pass_criteria``) and
   produces a runnable workflow definition with zero residue from the first
   project.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from services.plan_workflow_templates import (
    ALLOWED_CHECK_TYPES,
    ALLOWED_STEP_ROLES,
    EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
    get_plan_workflow_template,
    validate_plan_workflow_payload,
)
from services.workflows import check_steps

REQUIRED_PROJECT_INPUTS: tuple[str, ...] = (
    "test_command",
    "app_folder",
    "target_branch",
    "pass_criteria",
)

_PROJECT_DETAILS_HEADER = "\n\nProject details for this run:\n"


class SensitiveWorkflowDataError(ValueError):
    """Raised when custom instructions contain paths, addresses, emails, or keys not yet acknowledged."""

    def __init__(self, warnings: list[dict[str, Any]], message: str | None = None) -> None:
        self.warnings = list(warnings)
        if message is None:
            kinds = ", ".join(sorted({w["category"] for w in self.warnings}))
            message = (
                f"Custom instructions contain project-specific or sensitive text ({kinds}). "
                "Inspect the flagged items and confirm before saving."
            )
        super().__init__(message)


# Ordered from most specific to broadest so overlapping spans are reported once under their primary kind.
_SENSITIVE_PATTERNS: tuple[tuple[str, str, re.Pattern[str], str], ...] = (
    (
        "secret",
        "private_key",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
        "Private key block found in instructions.",
    ),
    (
        "secret",
        "bearer_token",
        re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
        "Authorization token found in instructions.",
    ),
    (
        "secret",
        "api_key",
        re.compile(
            r"(?:"
            r"\bsk-[A-Za-z0-9_-]{8,}\b"
            r"|\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{6,}\b"
            r"|\bAIza[0-9A-Za-z_-]{8,}\b"
            r"|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{8,}\b"
            r"|\bgithub_pat_[A-Za-z0-9_]{10,}\b"
            r"|\bxox[baprs]-[A-Za-z0-9-]{8,}\b"
            r"|\bxapp-[A-Za-z0-9-]{8,}\b"
            r"|\bglpat-[A-Za-z0-9_-]{8,}\b"
            r"|\b(?:AKIA|ASIA)[0-9A-Z]{12,20}\b"
            r"|\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b"
            r")"
        ),
        "API key or access token pattern found in instructions.",
    ),
    (
        "secret",
        "secret_assignment",
        re.compile(
            r"(?i)\b(?:"
            r"[A-Za-z0-9_]*?(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|AUTH_TOKEN|REFRESH_TOKEN|"
            r"CLIENT_SECRET|WEBHOOK_SECRET|PRIVATE_KEY|PASSWORD|PASSWD|SECRET|TOKEN)"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{8,}['\"]?"
            r"|[A-Za-z0-9_]*(?:KEY|CREDENTIAL|AUTH)[A-Za-z0-9_]*"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9+/=_-]{16,}['\"]?"
            r")"
        ),
        "Secret or credential assignment found in instructions.",
    ),
    (
        "address",
        "url",
        re.compile(
            r"\b(?:https?|wss?|ssh|ftp|sftp|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?|amqp)"
            r"://[^\s'\"`<>),;]+"
        ),
        "Network URL found in instructions.",
    ),
    (
        "email",
        "email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}\b"),
        "Email address found in instructions.",
    ),
    (
        "folder_path",
        "windows_path",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:"
            r"[A-Za-z]:[\\/][^\s'\"`<>),;]+"
            r"|\\\\[A-Za-z0-9._-]+\\[^\s'\"`<>),;]+"
            r")"
        ),
        "Windows folder or file path found in instructions.",
    ),
    (
        "folder_path",
        "home_path",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:"
            r"~[\\/][^\s'\"`<>),;]+"
            r"|\$(?:HOME|\{HOME\})[\\/][^\s'\"`<>),;]+"
            r"|%USERPROFILE%[\\/][^\s'\"`<>),;]+"
            r")"
        ),
        "Home folder path found in instructions.",
    ),
    (
        "folder_path",
        "unix_path",
        re.compile(
            r"(?<![A-Za-z0-9_.:/-])/(?:"
            r"(?:Users|home|var|tmp|opt|etc|usr|private|Volumes|Library|Applications|"
            r"System|srv|mnt|root|workspace|projects|repos)(?:/[^\s'\"`<>),;]*)?"
            r"|[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+"
            r")"
        ),
        "Absolute folder or file path found in instructions.",
    ),
    (
        "address",
        "ip_address",
        re.compile(
            r"(?:"
            r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?::\d{1,5})?\b"
            r"|\[(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\](?::\d{1,5})?"
            r")"
        ),
        "IP address found in instructions.",
    ),
    (
        "address",
        "hostname",
        re.compile(
            r"(?:"
            r"\blocalhost(?::\d{1,5})?\b"
            r"|\b(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
            r"(?:com|org|net|io|dev|app|ai|co|edu|gov|mil|cloud|local|internal|corp|lan|"
            r"intranet|tech|xyz|me|us|uk|ca|de|fr|jp|au)(?::\d{1,5})?\b(?!(?:\.[A-Za-z0-9_-]+)|\w)"
            r")"
        ),
        "Hostname or domain address found in instructions.",
    ),
)


def _spans_overlap(a_start: int, a_end: int, occupied: list[tuple[int, int]]) -> bool:
    return any(a_start < b_end and b_start < a_end for b_start, b_end in occupied)


def scan_custom_instructions_for_sensitive_data(text: str) -> list[dict[str, Any]]:
    """Scan custom instructions for paths, URLs/IPs/hostnames, emails, and keys or tokens."""
    if not isinstance(text, str) or not text.strip():
        return []

    findings: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []

    for category, kind, pattern, message in _SENSITIVE_PATTERNS:
        for match in pattern.finditer(text):
            raw = match.group(0)
            trimmed = raw.rstrip(".,;:)")
            if not trimmed:
                continue
            start = match.start()
            end = start + len(trimmed)
            if _spans_overlap(start, end, occupied):
                continue
            occupied.append((start, end))
            findings.append(
                {
                    "category": category,
                    "kind": kind,
                    "match": trimmed,
                    "message": message,
                    "start": start,
                    "end": end,
                }
            )

    findings.sort(key=lambda item: (item["start"], item["end"]))
    return findings


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return cleaned or "stage"


def _strip_bound_project_details(prompt: str) -> str:
    if not isinstance(prompt, str):
        return ""
    idx = prompt.find(_PROJECT_DETAILS_HEADER)
    if idx != -1:
        return prompt[:idx]
    return prompt


def _portable_step_prompt(step: dict[str, Any]) -> str:
    template_prompt = step.get("template_prompt")
    if isinstance(template_prompt, str):
        return template_prompt
    return _strip_bound_project_details(str(step.get("prompt") or ""))


def _infer_legacy_check_type(step: dict[str, Any]) -> str:
    if step.get("requires_human_approval"):
        return "human_approval"
    if step.get("requires_review"):
        return "independent_review"
    if step.get("requires_verification"):
        return "verification_pass"
    return "none"


def export_reusable_workflow(
    workflow_or_run: dict[str, Any],
    *,
    acknowledged_warnings: bool = False,
) -> dict[str, Any]:
    """Export only portable structure from a workflow or run so it can be reused safely.

    Strips every project path, file lock list, API key or token, run status or
    history, delivery receipt, spawned agent name, task ID, and past approval.
    Refuses to save when custom instructions contain sensitive flags unless
    ``acknowledged_warnings=True``.
    """
    if not isinstance(workflow_or_run, dict):
        raise ValueError("workflow_or_run must be a dictionary.")

    name = str(workflow_or_run.get("name") or "").strip()
    if not name:
        raise ValueError("Workflow must have a non-empty name to save for reuse.")

    description = str(workflow_or_run.get("description") or "").strip()
    outcome_summary = str(workflow_or_run.get("outcome_summary") or "").strip()
    custom_instructions = str(workflow_or_run.get("custom_instructions") or "").strip()

    raw_steps = workflow_or_run.get("steps")
    if raw_steps is None:
        raw_steps = workflow_or_run.get("stages")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("Workflow must include at least one stage to save for reuse.")

    warnings: list[dict[str, Any]] = []
    for field_name, text_val in (
        ("name", name),
        ("description", description),
        ("outcome_summary", outcome_summary),
        ("custom_instructions", custom_instructions),
    ):
        for item in scan_custom_instructions_for_sensitive_data(text_val):
            warnings.append({**item, "field": field_name})

    portable_steps: list[dict[str, Any]] = []
    for idx, raw_step in enumerate(raw_steps):
        if not isinstance(raw_step, dict):
            raise ValueError(f"Stage {idx + 1} must be a dictionary.")

        step_id = str(raw_step.get("id") or f"step-{idx + 1}").strip()
        # Never fall back to agent_name here so project-named runtime agents cannot leak.
        step_name = str(raw_step.get("name") or step_id.replace("_", " ").replace("-", " ").title()).strip()
        prompt = _portable_step_prompt(raw_step)
        step_instructions = str(raw_step.get("custom_instructions") or "").strip()

        for sub_field, sub_text in (
            (f"steps[{step_id}].name", step_name),
            (f"steps[{step_id}].prompt", prompt),
            (f"steps[{step_id}].custom_instructions", step_instructions),
        ):
            for item in scan_custom_instructions_for_sensitive_data(sub_text):
                warnings.append({**item, "field": sub_field})

        raw_role = raw_step.get("role")
        role = str(raw_role).strip() if raw_role is not None else "implementer"
        if role not in ALLOWED_STEP_ROLES:
            raise ValueError(f"Unknown role {role!r} on stage '{step_id}'.")

        raw_check = raw_step.get("check_type")
        check_type = str(raw_check).strip() if raw_check is not None else _infer_legacy_check_type(raw_step)
        if check_type not in ALLOWED_CHECK_TYPES:
            raise ValueError(f"Unknown check_type {check_type!r} on stage '{step_id}'.")

        raw_deps = raw_step.get("depends_on") or []
        if not isinstance(raw_deps, list) or not all(isinstance(d, str) and d.strip() for d in raw_deps):
            raise ValueError(f"Stage '{step_id}' depends_on must be a list of stage IDs.")

        portable_step: dict[str, Any] = {
            "id": step_id,
            "name": step_name,
            "prompt": prompt,
            "role": role,
            "check_type": check_type,
            "depends_on": [d.strip() for d in raw_deps],
            "edits_files": bool(raw_step.get("edits_files", False)),
            "creates_task": bool(raw_step.get("creates_task", False)),
            "requires_verification": bool(raw_step.get("requires_verification", False)),
            "requires_review": bool(raw_step.get("requires_review", False)),
            "requires_human_approval": bool(raw_step.get("requires_human_approval", False)),
        }

        approval_kind = raw_step.get("approval_kind")
        if isinstance(approval_kind, str) and approval_kind.strip():
            portable_step["approval_kind"] = approval_kind.strip()

        if raw_step.get("blind_review") is True:
            portable_step["blind_review"] = True
            peer_ids = raw_step.get("peer_step_ids") or []
            if isinstance(peer_ids, list):
                portable_step["peer_step_ids"] = [str(p).strip() for p in peer_ids if str(p).strip()]

        provider_group = raw_step.get("distinct_provider_group")
        if isinstance(provider_group, str) and provider_group.strip():
            portable_step["distinct_provider_group"] = provider_group.strip()

        if step_instructions:
            portable_step["custom_instructions"] = step_instructions

        portable_steps.append(portable_step)

    if warnings and not acknowledged_warnings:
        raise SensitiveWorkflowDataError(warnings)

    check_steps(portable_steps)

    any_step_approval = any(s["requires_human_approval"] for s in portable_steps)
    requires_human_approval = bool(
        workflow_or_run.get("requires_human_approval", False) or any_step_approval
    )

    exported: dict[str, Any] = {
        "name": name,
        "description": description,
        "version": 1,
        "execution_mode": EXECUTION_MODE_ONE_STAGE_AT_A_TIME,
        "requires_human_approval": requires_human_approval,
        "deploys": False,
        "custom_instructions": custom_instructions,
        "required_project_inputs": list(REQUIRED_PROJECT_INPUTS),
        "steps": portable_steps,
    }

    icon = workflow_or_run.get("icon")
    if isinstance(icon, str) and icon.strip():
        exported["icon"] = icon.strip()

    if outcome_summary:
        exported["outcome_summary"] = outcome_summary

    # Preserve built-in base template lineage so required human approvals stay locked.
    candidate_base = workflow_or_run.get("base_template_id") or workflow_or_run.get("id")
    if isinstance(candidate_base, str) and get_plan_workflow_template(candidate_base) is not None:
        exported["base_template_id"] = candidate_base

    max_rounds = workflow_or_run.get("max_rounds")
    if isinstance(max_rounds, int) and not isinstance(max_rounds, bool) and max_rounds >= 1:
        exported["max_rounds"] = max_rounds

    on_max_rounds = workflow_or_run.get("on_max_rounds_reached")
    if isinstance(on_max_rounds, str) and on_max_rounds.strip():
        exported["on_max_rounds_reached"] = on_max_rounds.strip()

    if workflow_or_run.get("blind_parallel_reviews") is True:
        exported["blind_parallel_reviews"] = True

    return exported


def instantiate_reusable_workflow_for_project(
    saved_workflow: dict[str, Any],
    project_inputs: dict[str, Any],
) -> dict[str, Any]:
    """Bind a saved reusable workflow to a target project's inputs with zero prior-project residue."""
    if not isinstance(saved_workflow, dict):
        raise ValueError("saved_workflow must be a dictionary.")
    if not isinstance(project_inputs, dict):
        raise ValueError("project_inputs must be a dictionary.")

    declared_required = saved_workflow.get("required_project_inputs") or list(REQUIRED_PROJECT_INPUTS)
    if not isinstance(declared_required, list):
        raise ValueError("required_project_inputs must be a list of input names.")

    required_keys: list[str] = list(REQUIRED_PROJECT_INPUTS)
    for key in declared_required:
        if isinstance(key, str) and key not in required_keys:
            required_keys.append(key)

    unknown_inputs = sorted(set(project_inputs.keys()) - set(required_keys))
    if unknown_inputs:
        raise ValueError(f"Unknown project_inputs field(s): {', '.join(unknown_inputs)}.")

    clean_inputs: dict[str, str] = {}
    missing: list[str] = []
    for key in required_keys:
        raw_val = project_inputs.get(key)
        if not isinstance(raw_val, str) or not raw_val.strip():
            missing.append(key)
        else:
            clean_inputs[key] = raw_val.strip()

    if missing:
        raise ValueError(
            f"Missing required project details: {', '.join(missing)}."
        )

    workflow_name = str(saved_workflow.get("name") or "").strip()
    raw_steps = saved_workflow.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("saved_workflow must contain a non-empty steps list.")

    details_block = (
        f"{_PROJECT_DETAILS_HEADER}"
        f"- App folder: {clean_inputs['app_folder']}\n"
        f"- Target branch: {clean_inputs['target_branch']}\n"
        f"- Test command: {clean_inputs['test_command']}\n"
        f"- What counts as passing: {clean_inputs['pass_criteria']}"
    )

    bound_steps: list[dict[str, Any]] = []
    for raw_step in raw_steps:
        if not isinstance(raw_step, dict):
            raise ValueError("Each step in saved_workflow must be a dictionary.")
        step_copy = copy.deepcopy(raw_step)
        step_id = str(step_copy.get("id") or "").strip()
        base_prompt = _portable_step_prompt(step_copy)
        step_copy["agent_name"] = _slugify(f"{workflow_name}-{step_id}")
        step_copy["template_prompt"] = base_prompt
        step_copy["prompt"] = f"{base_prompt}{details_block}"
        bound_steps.append(step_copy)

    candidate: dict[str, Any] = {
        **copy.deepcopy(saved_workflow),
        "required_project_inputs": required_keys,
        "project_inputs": clean_inputs,
        "steps": bound_steps,
    }
    return validate_plan_workflow_payload(candidate)
