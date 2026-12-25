"""Unit tests for spec templates, title derivation, duplicate-note stripping, and coaching cleanup."""

from services.spec_templates import (
    BUILTIN_SPEC_TEMPLATES,
    derive_spec_title,
    get_spec_template,
    render_spec_from_template,
)


def test_render_skips_note_echoing_labeled_structured_inputs():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    rendered = render_spec_from_template(
        template,
        "Refactor & Cleanup",
        inputs={
            "target": "yourOS",
            "boundary": "Keep all REST response shapes green",
        },
        note=(
            "What module, helper, or area needs cleanup?: yourOS\n"
            "What behavior or contract must stay unchanged?: Keep all REST response shapes green"
        ),
    )

    assert "Additional notes" not in rendered
    assert rendered.count("yourOS") == 1
    assert rendered.count("Keep all REST response shapes green") == 1


def test_render_skips_note_echoing_inputs_with_whitespace_and_case_differences():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    rendered = render_spec_from_template(
        template,
        "Refactor & Cleanup",
        inputs={"target": "  Specs   page  "},
        note="  specs page  ",
    )

    assert "Additional notes" not in rendered
    assert "Specs   page" in rendered
    assert "specs page" not in rendered.lower()


def test_render_strips_duplicate_lines_but_keeps_distinct_freeform_note():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    rendered = render_spec_from_template(
        template,
        "Refactor & Cleanup",
        inputs={"target": "Specs page"},
        note=(
            "What module, helper, or area needs cleanup?: Specs page\n"
            "Preserve dark mode token contrast across all breakpoints."
        ),
    )

    assert "**Additional notes:** Preserve dark mode token contrast across all breakpoints." in rendered
    solution_section = rendered.split("## Solution", 1)[1].split("## Edge cases & risks", 1)[0]
    assert "What module, helper, or area needs cleanup?:" not in solution_section
    assert rendered.count("Specs page") == 1


def test_render_keeps_distinct_note_when_not_duplicating_inputs():
    template = get_spec_template("api-design")
    assert template is not None

    rendered = render_spec_from_template(
        template,
        "Webhooks API",
        inputs={
            "api": "Outbound event webhooks",
            "consumers": "External partner integrations",
        },
        note="Sign payloads with HMAC-SHA256 headers.",
    )

    assert "**Additional notes:** Sign payloads with HMAC-SHA256 headers." in rendered


def test_render_handles_multiline_textarea_input_echo_in_note():
    template = get_spec_template("bug-fix")
    assert template is not None

    rendered = render_spec_from_template(
        template,
        "Bug Investigation & Fix",
        inputs={"symptom": "Save fails\nReturns 404 after reload"},
        note="What is broken and how do you reproduce it?: Save fails\nReturns 404 after reload",
    )

    assert "Additional notes" not in rendered
    assert rendered.count("Returns 404 after reload") == 1


def test_derive_spec_title_incorporates_primary_prompt_when_default_title_used():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    assert (
        derive_spec_title(template, "Refactor & Cleanup", inputs={"target": "Specs page"})
        == "Refactor & Cleanup: Specs page"
    )
    assert (
        derive_spec_title(template, None, inputs={"target": "yourOS"})
        == "Refactor & Cleanup: yourOS"
    )
    assert (
        derive_spec_title(template, "  ", inputs={"target": "  Specs   page.  "})
        == "Refactor & Cleanup: Specs page"
    )


def test_derive_spec_title_preserves_explicit_custom_title():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    assert (
        derive_spec_title(template, "Split Billing Helpers", inputs={"target": "Specs page"})
        == "Split Billing Helpers"
    )


def test_derive_spec_title_caps_long_target_cleanly_at_72_chars():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    long_target = (
        "The oversized specifications router, helper utilities, and template rendering "
        "pipeline across backend and frontend modules"
    )
    derived = derive_spec_title(template, "Refactor & Cleanup", inputs={"target": long_target})

    assert derived.startswith("Refactor & Cleanup: ")
    assert len(derived) <= 72
    assert derived.endswith("...")
    assert "\u2014" not in derived
    # Must not break cleanly in the middle of a word right before "...".
    body_without_ellipsis = derived[:-3]
    assert not body_without_ellipsis.endswith(" ")


def test_derive_spec_title_falls_back_to_template_name_when_primary_missing():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    assert derive_spec_title(template, "Refactor & Cleanup", inputs={}) == "Refactor & Cleanup"
    assert derive_spec_title(template, None, inputs=None) == "Refactor & Cleanup"


def test_derive_spec_title_avoids_double_prefix():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    derived = derive_spec_title(
        template,
        "Refactor & Cleanup",
        inputs={"target": "Refactor & Cleanup: Specs page"},
    )
    assert derived == "Refactor & Cleanup: Specs page"


def test_refactor_cleanup_includes_concrete_scope_prompt_and_renders_with_label():
    template = get_spec_template("refactor-cleanup")
    assert template is not None

    user_inputs = template["user_inputs"]
    scope_inputs = [inp for inp in user_inputs if inp["key"] == "scope"]
    assert len(scope_inputs) == 1
    scope_prompt = scope_inputs[0]
    assert scope_prompt["required"] is False
    label_lower = scope_prompt["label"].lower()
    assert any(word in label_lower for word in ("folder", "page", "files"))
    assert "Specs.tsx" in scope_prompt["placeholder"]

    rendered = render_spec_from_template(
        template,
        "Refactor & Cleanup",
        inputs={
            "target": "Specs page",
            "scope": "app/src/pages/Specs.tsx and api/routers/specs.py",
        },
    )
    assert f"**{scope_prompt['label']}** app/src/pages/Specs.tsx and api/routers/specs.py" in rendered
    assert "- **scope:**" not in rendered


def test_render_omits_problem_coaching_sentence_when_answered():
    template = get_spec_template("refactor-cleanup")
    assert template is not None
    coaching = template["problem_starter"]

    # Answered via primary input -> coaching sentence omitted.
    with_input = render_spec_from_template(
        template,
        "Refactor & Cleanup",
        inputs={"target": "Specs page"},
    )
    assert coaching not in with_input
    assert "Specs page" in with_input

    # Answered via note-only -> coaching sentence omitted.
    with_note = render_spec_from_template(
        template,
        "Split Billing Helpers",
        note="Split duplicate invoice formatting helpers.",
    )
    assert coaching not in with_note
    assert "Split duplicate invoice formatting helpers." in with_note

    # Unanswered -> coaching sentence remains to guide the author.
    blank = render_spec_from_template(template, "Refactor & Cleanup")
    assert coaching in blank


def test_render_omits_optional_goals_coaching_sentence_when_goals_answered():
    synthetic = {
        "id": "custom",
        "name": "Custom",
        "problem_starter": "Describe the problem here.",
        "goals_starter": "Describe what success looks like here.",
        "goals": ["Keep tests passing."],
        "non_goals": ["No unrelated rewrites."],
        "approach": ["Take small steps."],
        "edge_cases": ["Empty inputs."],
        "verification": ["Run tests."],
        "acceptance_criteria": ["Behavior holds."],
        "tasks": ["Do the work"],
        "user_inputs": [
            {"key": "topic", "label": "Topic?", "type": "text", "required": True},
            {"key": "constraint", "label": "Constraint?", "type": "text", "required": False},
        ],
    }

    answered = render_spec_from_template(
        synthetic,
        "Custom",
        inputs={"topic": "Routing", "constraint": "Zero downtime"},
    )
    assert "Describe the problem here." not in answered
    assert "Describe what success looks like here." not in answered
    assert "**Constraint?** Zero downtime" in answered

    unanswered = render_spec_from_template(synthetic, "Custom")
    assert "Describe the problem here." in unanswered
    assert "Describe what success looks like here." in unanswered


def test_builtin_templates_have_no_em_dashes():
    for template in BUILTIN_SPEC_TEMPLATES:
        assert "\u2014" not in repr(template)
        rendered = render_spec_from_template(template, template["name"])
        assert "\u2014" not in rendered
