"""Spec templates: curated starter specs with structured sections and checklists.

Each template provides plain-English framing, scope boundaries, approach steps,
edge cases, concrete milestones, verifiable acceptance criteria, and tailored
prompts. Applying a template renders one clean markdown spec ready for review
and execution.
"""

import re
from typing import Any, Optional


BUILTIN_SPEC_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "new-feature",
        "name": "New Feature",
        "description": "Scope a new feature from user problem through edge cases and verification.",
        "icon": "add_box",
        "produces_doc": True,
        "goal_markdown": (
            "Scope and ship a new user-facing capability with clear boundaries, "
            "predictable edge-case handling, and automated verification before release."
        ),
        "problem_starter": (
            "Describe the user pain point this feature solves, what users do today "
            "without it, and why solving it now matters."
        ),
        "goals": [
            "Deliver a clear end-to-end flow that solves the core user problem with minimal friction.",
            "Keep data contracts, state transitions, and UI feedback consistent with the rest of the app.",
            "Cover empty, loading, error, and permission-denied states before shipping.",
            "Ship with automated tests that prove the happy path and key failure modes.",
        ],
        "non_goals": [
            "Unrelated refactors or visual redesigns outside the feature's direct touchpoints.",
            "Speculative settings, plugins, or extensibility hooks not needed by the first release.",
            "Migrating legacy workflows that are not affected by this change.",
        ],
        "approach": [
            "Confirm the user flow, data shape, and touched files before writing production code.",
            "Implement backend or state logic with explicit validation and clean error responses.",
            "Build the interface states (empty, loading, success, error) and wire them to real data.",
            "Add unit and integration tests covering core behavior and boundary cases.",
        ],
        "edge_cases": [
            "Missing, empty, or malformed user input at submission time.",
            "Slow network responses, duplicate clicks, or partial failures mid-action.",
            "Reloading the page or switching views midway through the workflow.",
            "Narrow mobile viewports and keyboard-only navigation.",
        ],
        "verification": [
            "Run the unit and integration test suites covering all new and modified modules.",
            "Walk through the end-to-end flow manually on desktop and mobile sizes in both light and dark themes.",
            "Verify zero console errors, broken layouts, or unexpected server log warnings.",
        ],
        "acceptance_criteria": [
            "The primary user flow works end to end against real persisted state.",
            "Empty, loading, and error states display clear, actionable plain-language messages.",
            "Invalid inputs are rejected cleanly without corrupting saved data.",
            "Automated tests cover the happy path and at least two real edge cases.",
            "Existing tests and type checks pass with no regressions.",
        ],
        "tasks": [
            "Confirm scope, data model, and touched files",
            "Implement backend or core logic with validation",
            "Build the user interface across all view states",
            "Add automated tests for happy paths and edge cases",
            "Run full verification and review the live flow",
        ],
        "user_inputs": [
            {
                "key": "feature",
                "label": "What are you building?",
                "placeholder": "e.g. keyboard shortcuts, saved filters, team invites",
                "type": "text",
                "required": True,
            },
            {
                "key": "audience",
                "label": "Who is it for and what constraints matter?",
                "placeholder": "e.g. daily users on mobile, must work offline",
                "type": "text",
                "required": False,
            },
        ],
    },
    {
        "id": "bug-fix",
        "name": "Bug Investigation & Fix",
        "description": "Reproduce a bug, prove the root cause before editing code, and add a regression test.",
        "icon": "bug_report",
        "produces_doc": True,
        "goal_markdown": (
            "Reproduce the failure reliably, trace it to the real root cause before "
            "changing production code, ship a minimal durable fix, and lock it down "
            "with a regression test."
        ),
        "problem_starter": (
            "Document the exact observed behavior, the expected behavior, and the "
            "concrete reproduction steps so anyone can trigger the failure on demand."
        ),
        "goals": [
            "Reproduce the bug deterministically in a test or local run before editing code.",
            "Identify and document the true root cause rather than masking symptoms.",
            "Fix the defect cleanly without introducing regressions in adjacent paths.",
            "Add a regression test that fails before the fix and passes after it.",
        ],
        "non_goals": [
            "Broad rewrites or cleanup of unrelated code in the same file.",
            "Workarounds, retries, or silent fallbacks that hide the underlying fault.",
        ],
        "approach": [
            "Reproduce the exact failure and capture logs, stack traces, or failing assertions.",
            "Trace data flow and state changes back to the exact line or contract causing the bug.",
            "Write a focused failing regression test that proves the bug exists.",
            "Implement the minimal root-cause fix and check for twin call sites with the same flaw.",
        ],
        "edge_cases": [
            "Concurrent requests, stale cached state, or race conditions that trigger the bug intermittently.",
            "Existing saved records or persisted state created while the bug was live.",
            "Boundary inputs such as empty strings, null fields, duplicates, or special characters.",
            "Secondary callers relying on the same helper or endpoint.",
        ],
        "verification": [
            "Confirm the new regression test fails on the unpatched code and passes with the fix.",
            "Run the full test suite for the affected subsystem to verify zero regressions.",
            "Re-run the original manual reproduction steps and confirm the expected outcome.",
        ],
        "acceptance_criteria": [
            "Exact reproduction steps and root cause are documented in the spec.",
            "A failing regression test was written first and now passes with the fix.",
            "All twin call sites or related code paths have been checked for the same defect.",
            "Existing saved data or active sessions recover cleanly without manual repair.",
            "Full relevant test suite and type checks pass.",
        ],
        "tasks": [
            "Reproduce the failure and capture exact evidence",
            "Trace and confirm the root cause across related call sites",
            "Write a failing regression test locking in the bug",
            "Implement the root-cause fix",
            "Run verification checks and confirm manual reproduction is resolved",
        ],
        "user_inputs": [
            {
                "key": "symptom",
                "label": "What is broken and how do you reproduce it?",
                "placeholder": "e.g. saving a draft returns 404 after page reload",
                "type": "textarea",
                "required": True,
            },
            {
                "key": "impact",
                "label": "Where does it happen or who is affected?",
                "placeholder": "e.g. Safari on iOS, all users with more than 10 items",
                "type": "text",
                "required": False,
            },
        ],
    },
    {
        "id": "ui-ux-redesign",
        "name": "UI & UX Redesign",
        "description": "Redesign a screen or flow with clear layout states, mobile checks, and light/dark polish.",
        "icon": "design_services",
        "produces_doc": True,
        "goal_markdown": (
            "Improve clarity, hierarchy, and responsiveness for an existing screen or "
            "flow while keeping every existing capability intact across desktop, "
            "mobile, light mode, and dark mode."
        ),
        "problem_starter": (
            "Explain where users hesitate, get lost, or fight layout clutter today, "
            "and define what a calmer, clearer experience looks like."
        ),
        "goals": [
            "Establish clear visual hierarchy so the primary action is obvious on first glance.",
            "Design and implement all real states: empty, loading, populated, error, and confirmation.",
            "Ensure crisp layout, touch targets, and readability across mobile and desktop viewports.",
            "Maintain strong contrast and visual polish in both light and dark themes.",
        ],
        "non_goals": [
            "Changing underlying backend APIs unless a missing field directly blocks the UI.",
            "Introducing a brand-new design system or diverging from existing app tokens.",
            "Removing power-user actions without a clear, discoverable replacement.",
        ],
        "approach": [
            "Audit the current screen across desktop, narrow mobile, light mode, and dark mode.",
            "Define the updated layout hierarchy, copy, spacing, and interactive states.",
            "Implement the redesign using existing theme tokens and responsive layout rules.",
            "Verify keyboard navigation, focus states, and visual screenshots at key breakpoints.",
        ],
        "edge_cases": [
            "Very long titles, descriptions, or user-generated text overflowing containers.",
            "Zero items (first-time empty state) versus dozens of items (scrolling and density).",
            "Compact mobile widths where toolbars, buttons, or modals can clip or overlap.",
            "Keyboard focus order, Escape-to-close dialogs, and screen-reader labels.",
        ],
        "verification": [
            "Inspect real rendered views at desktop and mobile widths in both light and dark themes.",
            "Exercise every interactive state including keyboard navigation and error handling.",
            "Run component tests, browser checks, and TypeScript compilation with zero errors.",
        ],
        "acceptance_criteria": [
            "The redesigned screen preserves all existing actions with clearer visual hierarchy.",
            "Empty, loading, populated, and error states render cleanly with no clipped text.",
            "Layout fits without horizontal overflow or overlapping controls at mobile and desktop sizes.",
            "Both light and dark themes pass contrast checks and use consistent design tokens.",
            "Interactive keyboard and click flows are covered by automated UI tests.",
        ],
        "tasks": [
            "Audit current layout states, breakpoints, and usability friction",
            "Define updated hierarchy, copy, and state transitions",
            "Implement responsive layout and theme styling updates",
            "Update or add UI tests for updated controls and states",
            "Verify desktop, mobile, light, and dark visual polish",
        ],
        "user_inputs": [
            {
                "key": "surface",
                "label": "Which screen or flow are you redesigning?",
                "placeholder": "e.g. template picker, onboarding modal, settings page",
                "type": "text",
                "required": True,
            },
            {
                "key": "pain_point",
                "label": "What feels clunky or confusing today?",
                "placeholder": "e.g. crowded header, unclear next step on mobile",
                "type": "text",
                "required": False,
            },
        ],
    },
    {
        "id": "refactor-cleanup",
        "name": "Refactor & Cleanup",
        "description": "Clean up technical debt or restructure code while keeping existing behavior intact.",
        "icon": "cleaning_services",
        "produces_doc": True,
        "goal_markdown": (
            "Simplify complex or duplicated code into clean, cohesive modules while "
            "proving that observable behavior and external contracts stay identical."
        ),
        "problem_starter": (
            "Explain why the current structure slows changes down or causes bugs, "
            "including concrete files, duplication, or tight coupling to unwind."
        ),
        "goals": [
            "Reduce duplication and clarify module boundaries so future edits are safer and faster.",
            "Preserve 100 percent of existing observable behavior and public contracts.",
            "Delete dead code, unused branches, and obsolete helpers cleanly.",
            "Keep changes incremental so each step can be verified independently.",
        ],
        "non_goals": [
            "Bundling new user-facing features or behavior changes into the same pass.",
            "Renaming public endpoints, storage keys, or config formats without a migration plan.",
        ],
        "approach": [
            "Inventory all call sites, tests, and subtle behavior guarantees of the target code.",
            "Add characterization tests for any uncovered behavior before moving or splitting code.",
            "Restructure code in small, readable steps while keeping tests green after each step.",
            "Remove dead code and update imports, comments, and references to match the new shape.",
        ],
        "edge_cases": [
            "Implicit side effects, import-order dependencies, or circular imports when splitting files.",
            "External callers or tests monkeypatching internal module attributes directly.",
            "Subtle error-handling differences such as status codes or fallback return values.",
            "Performance regressions from extra allocations or repeated lookups in hot paths.",
        ],
        "verification": [
            "Run the full existing test suite and characterization tests before and after the refactor.",
            "Run static type checks and confirm no unused imports or orphaned files remain.",
            "Diff external contracts and confirm zero unintended behavior changes.",
        ],
        "acceptance_criteria": [
            "Characterization tests cover existing behavior before structural edits begin.",
            "Duplicated or tangled logic is consolidated into clear, single-purpose units.",
            "No dead code, orphaned helpers, or stale references remain in the touched area.",
            "All existing tests, new characterization tests, and type checks pass cleanly.",
        ],
        "tasks": [
            "Audit all call sites and hidden dependencies",
            "Add missing characterization tests for current behavior",
            "Extract and simplify modules in incremental steps",
            "Remove dead code and update remaining references",
            "Run full test suite and type checks to confirm parity",
        ],
        "user_inputs": [
            {
                "key": "target",
                "label": "What module, helper, or area needs cleanup?",
                "placeholder": "e.g. duplicate date parsers, oversized specs router",
                "type": "text",
                "required": True,
            },
            {
                "key": "boundary",
                "label": "What behavior or contract must stay unchanged?",
                "placeholder": "e.g. keep all REST response shapes and existing tests green",
                "type": "text",
                "required": False,
            },
            {
                "key": "scope",
                "label": "Which specific folder, page, or files should this touch?",
                "placeholder": "e.g. app/src/pages/Specs.tsx and api/routers/specs.py",
                "type": "text",
                "required": False,
            },
        ],
    },
    {
        "id": "code-review",
        "name": "Code & Security Review",
        "description": "Review a branch or module for correctness, security, and performance with concrete fixes.",
        "icon": "rate_review",
        "produces_doc": True,
        "goal_markdown": (
            "Inspect a branch, pull request, or critical module for logic bugs, "
            "security exposures, and performance bottlenecks, then turn high-impact "
            "findings into concrete verified fixes."
        ),
        "problem_starter": (
            "Name the branch, pull request, or module under review, summarize what "
            "changed, and note the highest-risk assumptions to challenge."
        ),
        "goals": [
            "Catch correctness bugs, race conditions, and missing edge-case handling before merge.",
            "Audit authentication, authorization, input validation, path handling, and secret hygiene.",
            "Identify avoidable latency, N+1 queries, blocking I/O, or memory leaks in hot paths.",
            "Produce prioritized findings with exact file paths, severity, and concrete remedies.",
        ],
        "non_goals": [
            "Stylistic nitpicks or formatting debates that do not affect correctness or clarity.",
            "Unbounded audits of unrelated modules outside the requested review scope.",
        ],
        "approach": [
            "Read the full diff and surrounding module context rather than isolated snippets.",
            "Walk through correctness and state-transition paths with adversarial inputs.",
            "Inspect security boundaries: auth checks, injection vectors, file paths, and error leaks.",
            "Profile or trace hot loops, database calls, and network timeouts, then apply approved fixes.",
        ],
        "edge_cases": [
            "Untrusted input bypassing client-side validation and hitting endpoints directly.",
            "Unbounded payloads, missing request timeouts, or unclosed file and socket handles.",
            "Privilege escalation or cross-tenant data exposure on indirect object references.",
            "Silent failure modes where errors are swallowed instead of surfaced clearly.",
        ],
        "verification": [
            "Add targeted tests proving every resolved security or correctness finding.",
            "Re-run the full relevant test suite and static analysis checks after fixes land.",
            "Confirm zero high-severity findings remain unresolved before sign-off.",
        ],
        "acceptance_criteria": [
            "Findings are ranked by severity with exact file paths and reproduction reasoning.",
            "Auth, input validation, file path safety, and secret handling have been explicitly checked.",
            "Performance and resource-handling risks in modified paths have been evaluated.",
            "All critical and high-severity issues are fixed and covered by regression tests.",
            "A clear ship or hold recommendation is recorded with remaining low-risk follow-ups.",
        ],
        "tasks": [
            "Read full diff and map affected execution paths",
            "Audit correctness, error handling, and edge cases",
            "Audit security boundaries, input validation, and data exposure",
            "Check performance, timeouts, and resource cleanup",
            "Apply fixes for blocking findings and verify with tests",
        ],
        "user_inputs": [
            {
                "key": "scope",
                "label": "What branch, pull request, or module are you reviewing?",
                "placeholder": "e.g. PR #142, auth middleware, billing webhook handler",
                "type": "text",
                "required": True,
            },
            {
                "key": "focus",
                "label": "Any high-risk areas to prioritize?",
                "placeholder": "e.g. permission checks, path traversal, slow queries",
                "type": "text",
                "required": False,
            },
        ],
    },
    {
        "id": "api-design",
        "name": "API & Integration Design",
        "description": "Design endpoints, auth boundaries, error handling, and backwards-compatible contracts.",
        "icon": "api",
        "produces_doc": True,
        "goal_markdown": (
            "Define a clear, durable API or integration contract covering endpoints, "
            "payload schemas, auth boundaries, error responses, and safe rollout "
            "without breaking existing callers."
        ),
        "problem_starter": (
            "Describe the integration need, the systems communicating across the "
            "boundary, and what fails or is awkward with the current interface."
        ),
        "goals": [
            "Specify unambiguous endpoints, request and response shapes, and field semantics.",
            "Define explicit authentication, authorization, rate-limit, and idempotency rules.",
            "Standardize validation errors and status codes so callers can handle failures cleanly.",
            "Preserve backwards compatibility or define a clear versioned migration path.",
        ],
        "non_goals": [
            "Exposing internal database models directly as external API contracts.",
            "Designing speculative endpoints with no concrete caller or use case.",
        ],
        "approach": [
            "Map caller workflows and define resource shapes, verbs, and status codes.",
            "Specify auth rules, rate limits, pagination, timeouts, and idempotency keys.",
            "Document backwards-compatibility guarantees and deprecation steps for existing clients.",
            "Validate the contract with contract tests covering success, validation, and failure paths.",
        ],
        "edge_cases": [
            "Duplicate retries on timeouts causing double writes when idempotency is missing.",
            "Older clients sending omitted fields or receiving newly added optional response fields.",
            "Partial upstream outages, slow third-party responses, and rate-limit backoff.",
            "Invalid payloads, oversized requests, and expired or under-scoped credentials.",
        ],
        "verification": [
            "Run contract tests covering valid requests, schema validation errors, and auth rejections.",
            "Verify backwards compatibility against sample payloads from existing callers.",
            "Confirm API docs or schema definitions match the implemented routes.",
        ],
        "acceptance_criteria": [
            "Every endpoint defines HTTP method, path, request schema, response schema, and status codes.",
            "Authentication, authorization, and rate-limiting boundaries are explicitly specified.",
            "Error payloads use a consistent structure without leaking internal stack traces.",
            "Backwards compatibility and retry/idempotency behavior are documented and tested.",
            "Automated tests verify both happy-path contracts and malformed/unauthorized calls.",
        ],
        "tasks": [
            "Map caller use cases and resource models",
            "Specify endpoints, schemas, pagination, and error codes",
            "Define auth, rate-limit, timeout, and idempotency rules",
            "Check backwards compatibility and rollout sequence",
            "Add automated contract and error-handling tests",
        ],
        "user_inputs": [
            {
                "key": "api",
                "label": "What API or integration are you designing?",
                "placeholder": "e.g. outbound webhooks API, billing sync, export endpoint",
                "type": "text",
                "required": True,
            },
            {
                "key": "consumers",
                "label": "Who calls it and what compatibility rules apply?",
                "placeholder": "e.g. web and iOS clients, existing v1 callers must keep working",
                "type": "text",
                "required": False,
            },
        ],
    },
    {
        "id": "product-launch",
        "name": "Product Launch",
        "description": "Plan launch readiness across messaging, release checklist, docs, and rollout.",
        "icon": "rocket_launch",
        "produces_doc": True,
        "goal_markdown": (
            "Coordinate everything required for a smooth release: crisp user-facing "
            "messaging, updated documentation, pre-launch verification, staged "
            "rollout, and rollback readiness."
        ),
        "problem_starter": (
            "Summarize what is launching, who benefits most, and what would cause "
            "confusion or downtime if launch details were missed."
        ),
        "goals": [
            "Align product messaging, release notes, and help docs around clear user value.",
            "Complete technical readiness checks, migrations, and smoke tests before opening access.",
            "Define a clear rollout sequence with monitoring signals and a fast rollback path.",
            "Ensure support and internal teams know what changed and how to troubleshoot issues.",
        ],
        "non_goals": [
            "Sneaking unreviewed last-minute feature changes into the launch window.",
            "Broad brand campaigns or channel experiments unrelated to this release.",
        ],
        "approach": [
            "Write the core positioning, release notes, and user-facing documentation updates.",
            "Build the pre-launch technical checklist: migrations, flags, env config, and smoke tests.",
            "Define rollout stages, health metrics to watch, and explicit rollback triggers.",
            "Run a dry-run end-to-end check on staging or production preview before announcing.",
        ],
        "edge_cases": [
            "Users on stale cached clients or older app versions hitting updated endpoints.",
            "Feature flags or environment variables missing in production.",
            "Traffic spikes, quota limits, or broken links in launch announcements.",
            "Needing to roll back cleanly after users have already created new data.",
        ],
        "verification": [
            "Complete an end-to-end smoke test on the live or staging deployment before public rollout.",
            "Proofread all user-facing docs, release notes, and screenshots against the shipped UI.",
            "Confirm monitoring, alerts, and rollback steps work as documented.",
        ],
        "acceptance_criteria": [
            "User-facing messaging, release notes, and help docs accurately reflect shipped behavior.",
            "Pre-launch technical checklist (config, migrations, smoke tests) is verified green.",
            "Rollout plan names target cohorts, key health signals, and rollback triggers.",
            "Support FAQ covers likely user questions and known limitations.",
            "Post-launch check-in owner and timing are scheduled.",
        ],
        "tasks": [
            "Draft launch messaging, release notes, and call to action",
            "Update user-facing documentation and FAQ",
            "Complete technical readiness and pre-flight smoke tests",
            "Confirm rollout sequence, monitoring, and rollback plan",
            "Execute launch and verify live production health",
        ],
        "user_inputs": [
            {
                "key": "product",
                "label": "What product or release are you launching?",
                "placeholder": "e.g. v2.0 workspace redesign, self-serve billing",
                "type": "text",
                "required": True,
            },
            {
                "key": "timeline",
                "label": "Target launch date and rollout audience?",
                "placeholder": "e.g. June 15, beta cohort first then general availability",
                "type": "text",
                "required": False,
            },
        ],
    },
    {
        "id": "research-decision",
        "name": "Research & Decision Brief",
        "description": "Compare options across technical, product, and skeptic angles to make a clear call.",
        "icon": "science",
        "produces_doc": True,
        "goal_markdown": (
            "Evaluate realistic options with concrete evidence across product fit, "
            "technical effort, and downside risks so the team can commit to one "
            "clear decision and next step."
        ),
        "problem_starter": (
            "Frame the decision that needs to be made, why it cannot wait, and what "
            "happens if we pick the wrong option or do nothing."
        ),
        "goals": [
            "Compare two to four concrete options against the same explicit criteria.",
            "Ground technical feasibility, effort, and operational cost in real evidence.",
            "Pressure-test the leading option with a candid skeptic review of failure modes.",
            "End with one clear recommendation, reversible vs. irreversible tradeoffs, and next actions.",
        ],
        "non_goals": [
            "Building a full production implementation before the decision is approved.",
            "Exhaustive academic surveys that do not inform the immediate choice.",
        ],
        "approach": [
            "Define the decision question, non-negotiable constraints, and evaluation criteria.",
            "Gather concrete evidence on each option: user impact, engineering effort, and cost.",
            "Run a skeptic pass that challenges key assumptions and names what could go wrong.",
            "Synthesize the comparison into a crisp recommendation and concrete first milestone.",
        ],
        "edge_cases": [
            "Hidden vendor lock-in, pricing cliffs, or maintenance overhead after month one.",
            "Missing data or unverified assumptions treated as facts.",
            "Status quo (doing nothing) being omitted as a baseline option.",
            "Two-way door decisions delayed by over-analysis, or one-way doors rushed without spikes.",
        ],
        "verification": [
            "Cross-check every technical claim against live code, docs, or a quick time-boxed spike.",
            "Confirm every option was scored against the same criteria and constraints.",
            "Review the recommendation with stakeholders and record the final call under DECISION.",
        ],
        "acceptance_criteria": [
            "At least two viable options plus the status quo are compared on the same criteria.",
            "Technical feasibility, effort, and maintenance tradeoffs are backed by concrete evidence.",
            "A skeptic section explicitly challenges top assumptions and lists key risks.",
            "One clear recommended path is chosen with concrete next steps and rollback notes.",
        ],
        "tasks": [
            "Frame decision question, constraints, and scoring criteria",
            "Evaluate product and user impact across candidate options",
            "Assess technical feasibility, effort, and maintenance cost",
            "Run a skeptic review challenging key assumptions and risks",
            "Write final recommendation and next-step proposal",
        ],
        "user_inputs": [
            {
                "key": "question",
                "label": "What decision or question are you evaluating?",
                "placeholder": "e.g. build sync in-house vs. adopt a hosted provider",
                "type": "text",
                "required": True,
            },
            {
                "key": "constraints",
                "label": "What constraints or decision criteria matter most?",
                "placeholder": "e.g. 2-week budget, offline support, low ongoing maintenance",
                "type": "text",
                "required": False,
            },
        ],
    },
]


def list_spec_templates() -> list[dict[str, Any]]:
    """Return the built-in spec templates."""
    return BUILTIN_SPEC_TEMPLATES


def get_spec_template(template_id: str) -> Optional[dict[str, Any]]:
    """Return a single spec template by id, or None if not found."""
    for t in BUILTIN_SPEC_TEMPLATES:
        if t["id"] == template_id:
            return t
    return None


def _normalize_dedupe_text(text: str) -> str:
    """Collapse internal whitespace and lowercase for duplicate-note comparison."""
    return re.sub(r"\s+", " ", text).strip().casefold()


def derive_spec_title(
    template: dict[str, Any],
    title: Optional[str] = None,
    *,
    inputs: Optional[dict[str, str]] = None,
    max_length: int = 72,
) -> str:
    """Derive a specific spec title using the primary prompt answer when no custom title was given.

    If the caller explicitly provided a title different from the template's default name,
    that custom title is preserved as-is. Otherwise, when the first prompt has a non-empty
    answer, combines ``"<Template Name>: <primary answer>"`` capped cleanly at ``max_length``.
    """
    template_name = " ".join((template.get("name") or "").split()).strip()
    raw_title = " ".join((title or "").split()).strip()

    if raw_title and template_name and raw_title.casefold() != template_name.casefold():
        return raw_title

    input_defs: list[dict[str, Any]] = list(template.get("user_inputs") or [])
    primary_def = input_defs[0] if input_defs else None
    primary_val = ""
    if primary_def and inputs:
        raw_primary = inputs.get(primary_def["key"])
        if isinstance(raw_primary, str):
            primary_val = " ".join(raw_primary.split()).strip().rstrip(".")

    if not primary_val:
        return raw_title or template_name

    if template_name and primary_val.casefold().startswith(template_name.casefold()):
        candidate = primary_val
    elif template_name:
        candidate = f"{template_name}: {primary_val}"
    else:
        candidate = primary_val

    if len(candidate) <= max_length:
        return candidate

    cutoff = max_length - 3
    if cutoff <= 0:
        return candidate[:max_length]

    truncated = candidate[:cutoff]
    if candidate[cutoff : cutoff + 1] not in ("", " ", "\t"):
        last_space = truncated.rfind(" ")
        min_keep = (len(template_name) + 2) if template_name else 0
        if last_space > min_keep:
            truncated = truncated[:last_space]
    truncated = truncated.rstrip(" ,;:-(")
    return f"{truncated}..."


def _filter_duplicate_note_lines(
    note_text: str,
    clean_inputs: dict[str, str],
    input_defs: list[dict[str, Any]],
) -> str:
    """Return only freeform note lines not already captured by structured inputs."""
    if not note_text or not clean_inputs:
        return note_text

    norm_values: set[str] = set()
    norm_value_lines: set[str] = set()
    for val in clean_inputs.values():
        norm_val = _normalize_dedupe_text(val)
        if norm_val:
            norm_values.add(norm_val)
            norm_value_lines.add(norm_val)
        for line in val.splitlines():
            norm_part = _normalize_dedupe_text(line)
            if norm_part:
                norm_value_lines.add(norm_part)

    norm_note = _normalize_dedupe_text(note_text)
    norm_combined = _normalize_dedupe_text("\n".join(clean_inputs.values()))
    if norm_note in norm_values or norm_note == norm_combined:
        return ""

    known_prefixes: set[str] = set()
    known_labels: set[str] = set()
    for key in clean_inputs:
        known_prefixes.add(_normalize_dedupe_text(key).rstrip("?"))
    for inp in input_defs:
        key = inp.get("key")
        label = inp.get("label")
        if isinstance(key, str) and key.strip():
            known_prefixes.add(_normalize_dedupe_text(key).rstrip("?"))
        if isinstance(label, str) and label.strip():
            norm_lbl = _normalize_dedupe_text(label.replace("**", ""))
            known_labels.add(norm_lbl)
            known_prefixes.add(norm_lbl.rstrip("?"))

    kept_lines: list[str] = []
    for raw_line in note_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        candidate = re.sub(r"^[-*]\s+", "", stripped).replace("**", "").strip()
        norm_line = _normalize_dedupe_text(candidate)
        if norm_line in norm_value_lines:
            continue

        is_dup = False
        if ":" in candidate:
            prefix, rest = candidate.split(":", 1)
            norm_rest = _normalize_dedupe_text(rest)
            norm_prefix = _normalize_dedupe_text(prefix).rstrip("?")
            if norm_rest in norm_value_lines and (
                norm_prefix in known_prefixes or prefix.rstrip().endswith("?")
            ):
                is_dup = True

        if not is_dup:
            for lbl in known_labels:
                if norm_line.startswith(lbl + " "):
                    remainder = norm_line[len(lbl) + 1 :].strip()
                    if remainder in norm_value_lines:
                        is_dup = True
                        break

        if not is_dup:
            kept_lines.append(stripped)

    return "\n".join(kept_lines)


def _note_is_captured_by_inputs(
    note_text: str,
    clean_inputs: dict[str, str],
    input_defs: Optional[list[dict[str, Any]]] = None,
) -> bool:
    """Return True if note_text only repeats text already present in clean_inputs."""
    if not clean_inputs:
        return False
    return not bool(_filter_duplicate_note_lines(note_text, clean_inputs, input_defs or []))


def render_spec_from_template(
    template: dict[str, Any],
    title: str,
    *,
    inputs: Optional[dict[str, str]] = None,
    note: Optional[str] = None,
) -> str:
    """Render one clean markdown spec body (without YAML frontmatter) from a template.

    Sections are emitted in exact order:
    Problem, Goals, Non-goals, Solution, Edge cases & risks, Planned tasks,
    Acceptance criteria, Verification, USER FEEDBACK, DECISION, References.
    """
    _ = title  # Frontmatter carries the title; kept in signature for caller clarity.
    clean_inputs: dict[str, str] = {}
    if inputs:
        for key, raw in inputs.items():
            if isinstance(raw, str):
                val = raw.strip()
                if val:
                    clean_inputs[key] = val

    input_defs: list[dict[str, Any]] = list(template.get("user_inputs") or [])
    input_labels_by_key: dict[str, str] = {
        inp["key"]: inp["label"]
        for inp in input_defs
        if isinstance(inp.get("key"), str) and isinstance(inp.get("label"), str)
    }
    primary_def = input_defs[0] if len(input_defs) >= 1 else None
    secondary_def = input_defs[1] if len(input_defs) >= 2 else None

    used_keys: set[str] = set()
    primary_val = ""
    if primary_def and primary_def["key"] in clean_inputs:
        primary_val = clean_inputs[primary_def["key"]]
        used_keys.add(primary_def["key"])

    secondary_val = ""
    if secondary_def and secondary_def["key"] in clean_inputs:
        secondary_val = clean_inputs[secondary_def["key"]]
        used_keys.add(secondary_def["key"])

    extra_inputs = [
        (k, v) for k, v in clean_inputs.items() if k not in used_keys
    ]

    note_text = (note or "").strip()
    note_in_problem = bool(note_text and not clean_inputs)
    filtered_note = (
        _filter_duplicate_note_lines(note_text, clean_inputs, input_defs)
        if note_text and clean_inputs
        else ""
    )
    note_in_solution = bool(filtered_note)

    sections: list[str] = []

    # 1. Problem
    problem_parts: list[str] = []
    if primary_val and primary_def is not None:
        problem_parts.append(f"**{primary_def['label']}** {primary_val}")
    elif note_in_problem:
        problem_parts.append(note_text)
    if not problem_parts:
        problem_starter = (
            template.get("problem_starter") or template.get("goal_markdown") or ""
        ).strip()
        if problem_starter:
            problem_parts.append(problem_starter)
    sections.append("## Problem\n\n" + "\n\n".join(problem_parts))

    # 2. Goals
    goals_parts: list[str] = []
    if secondary_val and secondary_def is not None:
        goals_parts.append(f"**{secondary_def['label']}** {secondary_val}")
    if not goals_parts:
        goals_starter = (template.get("goals_starter") or "").strip()
        if goals_starter:
            goals_parts.append(goals_starter)
    goals_list = [g.strip() for g in (template.get("goals") or []) if g and g.strip()]
    if goals_list:
        goals_parts.append("\n".join(f"- {item}" for item in goals_list))
    sections.append("## Goals\n\n" + "\n\n".join(goals_parts))

    # 3. Non-goals
    non_goals_list = [
        item.strip() for item in (template.get("non_goals") or []) if item and item.strip()
    ]
    non_goals_body = "\n".join(f"- {item}" for item in non_goals_list)
    sections.append("## Non-goals\n\n" + non_goals_body)

    # 4. Solution
    solution_parts: list[str] = []
    labeled_extras = [(k, v) for k, v in extra_inputs if k in input_labels_by_key]
    adhoc_extras = [(k, v) for k, v in extra_inputs if k not in input_labels_by_key]
    for k, v in labeled_extras:
        solution_parts.append(f"**{input_labels_by_key[k]}** {v}")
    approach_list = [
        step.strip() for step in (template.get("approach") or []) if step and step.strip()
    ]
    if approach_list:
        solution_parts.append("\n".join(f"- {step}" for step in approach_list))
    if adhoc_extras:
        solution_parts.append(
            "\n".join(f"- **{k}:** {v}" for k, v in adhoc_extras)
        )
    if note_in_solution:
        solution_parts.append(f"**Additional notes:** {filtered_note}")
    sections.append("## Solution\n\n" + "\n\n".join(solution_parts))

    # 5. Edge cases & risks
    edge_cases_list = [
        item.strip() for item in (template.get("edge_cases") or []) if item and item.strip()
    ]
    edge_cases_body = "\n".join(f"- {item}" for item in edge_cases_list)
    sections.append("## Edge cases & risks\n\n" + edge_cases_body)

    # 6. Planned tasks
    tasks_list = [
        task.strip() for task in (template.get("tasks") or []) if task and task.strip()
    ]
    tasks_body = "\n".join(f"{idx}. {task}" for idx, task in enumerate(tasks_list, 1))
    sections.append("## Planned tasks\n\n" + tasks_body)

    # 7. Acceptance criteria (single checklist, never duplicated)
    criteria_list = [
        item.strip()
        for item in (template.get("acceptance_criteria") or [])
        if item and item.strip()
    ]
    ac_body = "\n".join(f"- [ ] {item}" for item in criteria_list) if criteria_list else "- [ ] "
    sections.append("## Acceptance criteria\n\n" + ac_body)

    # 8. Verification
    verification_list = [
        item.strip()
        for item in (template.get("verification") or [])
        if item and item.strip()
    ]
    verification_body = "\n".join(f"- {item}" for item in verification_list)
    sections.append("## Verification\n\n" + verification_body)

    # 9. USER FEEDBACK
    sections.append("## USER FEEDBACK\n\n*(Reserved for your overrides and decisions.)*")

    # 10. DECISION
    sections.append("## DECISION\n\n*(Final calls on open questions will be recorded here.)*")

    # 11. References
    sections.append("## References\n\n<!-- Related specs, tasks, or files -->")

    return "\n\n".join(sections) + "\n"


def canonical_spec_template_body() -> str:
    """Return the 8-section canonical spec template body (→1600).

    Sections: Problem, Goals, Non-goals, Solution, Acceptance criteria,
    USER FEEDBACK, DECISION, References. Edge cases and Verification
    are intentionally excluded.
    """
    return (
        "## Problem\n\n"
        "<!-- What is broken or missing? Who is affected? -->\n\n"
        "## Goals\n\n"
        "<!-- What does success look like? -->\n\n"
        "## Non-goals\n\n"
        "<!-- What are we explicitly NOT doing? -->\n\n"
        "## Solution\n\n"
        "<!-- How will we solve it? -->\n\n"
        "## Acceptance criteria\n\n"
        "- [ ] \n\n"
        "## USER FEEDBACK\n\n"
        "*(Reserved for your overrides and decisions.)*\n\n"
        "## DECISION\n\n"
        "*(Final calls on open questions will be recorded here.)*\n\n"
        "## References\n\n"
        "<!-- Related specs, needles (→NNN), or files -->\n"
    )
