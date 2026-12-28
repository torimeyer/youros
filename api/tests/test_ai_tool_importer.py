"""TDD tests for local AI tool importer service and router (Claude, Antigravity, Codex).

All realistic-shaped test tokens in this module are constructed dynamically at
runtime so this test file never contains literal credentials.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

API_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(API_DIR))

from routers import ai_import  # noqa: E402
from services.youros_paths import encode_claude_project_slug
from services import ai_tool_importer, user_memory_store  # noqa: E402
from services.ostk import is_spec_shaped  # noqa: E402


# ---------------------------------------------------------------------------
# Dynamic synthetic token builders (no literal secrets in source code)
# ---------------------------------------------------------------------------

def _make_synthetic_anthropic_key() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX3bJcF7hTgD8sL2yU6vB4e"
    return "".join(["sk", "-ant-", "api03-", body])


def _make_synthetic_github_token() -> str:
    body = "9kLmN2pQrStUvWxYz45678mKpQzR9wVnX389"
    return "".join(["gh", "p_", body])


def _make_synthetic_openai_key() -> str:
    body = "8nBvCxZlKjHgFdSaPmKrTyUiOp4928374651zQxW"
    return "".join(["sk", "-proj-", body])


def _encode_claude_project_dir(path: Path) -> str:
    return encode_claude_project_slug(path.resolve())


def _seed_sample_home(tmp_path: Path) -> tuple[Path, Path]:
    """Create an isolated fake home directory with Claude, Antigravity, and Codex files."""
    home = tmp_path / "home"
    home.mkdir()

    # Real project dir that Claude's encoded project directory points to
    project_dir = home / "workspace" / "alpha_app"
    project_dir.mkdir(parents=True)
    (project_dir / "CLAUDE.md").write_text(
        "# Alpha App Instructions\n\nAlways run unit tests before shipping.\n",
        encoding="utf-8",
    )

    # Claude files
    claude_dir = home / ".claude"
    claude_dir.mkdir()
    (claude_dir / "CLAUDE.md").write_text(
        "# Global Claude Rules\n\nUse plain language in every response.\n",
        encoding="utf-8",
    )
    (claude_dir / ".env").write_text("SECRET_TOKEN=hidden\n", encoding="utf-8")
    (claude_dir / "oauth_tokens.json").write_text('{"access_token":"x"}\n', encoding="utf-8")

    encoded_name = _encode_claude_project_dir(project_dir)
    claude_mem_dir = claude_dir / "projects" / encoded_name / "memory"
    claude_mem_dir.mkdir(parents=True)
    # Trivial MEMORY.md index pointing to sibling files (should be skipped)
    (claude_mem_dir / "MEMORY.md").write_text(
        "# Memory Index\n\n- [User Preferences](user_prefs.md)\n",
        encoding="utf-8",
    )
    (claude_mem_dir / "user_prefs.md").write_text(
        "---\nname: User Preferences\ndescription: Communication style\ntype: user\n---\n\n"
        "- Prefers concise bullet lists.\n"
        "- Avoids engineering jargon.\n",
        encoding="utf-8",
    )

    # Antigravity brain artifacts
    ag_conv = home / ".gemini" / "antigravity" / "brain" / "conv-12345678-abcd"
    ag_conv.mkdir(parents=True)
    (ag_conv / "implementation_plan.md").write_text(
        "# Calendar Sync Plan\n\nBuild two-way calendar sync.\n",
        encoding="utf-8",
    )
    (ag_conv / "walkthrough.md").write_text(
        "# Calendar Sync Walkthrough\n\nVerified with unit tests.\n",
        encoding="utf-8",
    )
    (ag_conv / "task.md").write_text(
        "# Tasks\n\n- [x] Ship calendar sync\n",
        encoding="utf-8",
    )
    (ag_conv / "secret_notes.md").write_text(
        "# Should Be Skipped\n\nSecret filename.\n",
        encoding="utf-8",
    )
    # Ignored directories under brain
    sys_logs = ag_conv / ".system_generated" / "logs"
    sys_logs.mkdir(parents=True)
    (sys_logs / "transcript.md").write_text("# Internal log\n", encoding="utf-8")
    scratch_dir = ag_conv / "scratch"
    scratch_dir.mkdir()
    (scratch_dir / "temp.md").write_text("# Scratch file\n", encoding="utf-8")
    logs_dir = ag_conv / "logs"
    logs_dir.mkdir()
    (logs_dir / "debug.md").write_text("# Debug log\n", encoding="utf-8")

    # Codex files
    codex_dir = home / ".codex"
    codex_dir.mkdir()
    (codex_dir / "AGENTS.md").write_text(
        "# Codex Workspace Rules\n\nWrite failing tests before implementation.\n",
        encoding="utf-8",
    )
    (codex_dir / "instructions.md").write_text(
        "# Codex Personal Instructions\n\nKeep PRs small and focused.\n",
        encoding="utf-8",
    )
    codex_mem_dir = codex_dir / "memories"
    codex_mem_dir.mkdir()
    (codex_mem_dir / "coding_style.md").write_text(
        "# Coding Style\n\nPrefer pure functions with type annotations.\n",
        encoding="utf-8",
    )
    (codex_dir / ".codex-global-state.json").write_text(
        json.dumps(
            {
                "active-workspace-roots": [
                    str(home / "workspace" / "beta_service"),
                ]
            }
        ),
        encoding="utf-8",
    )
    # Secret and non-importable Codex files that must be strictly excluded
    (codex_dir / "auth.json").write_text('{"tokens":{"access_token":"nope"}}\n', encoding="utf-8")
    (codex_dir / ".env").write_text("OPENAI_API_KEY=nope\n", encoding="utf-8")
    (codex_dir / "client_credentials.json").write_text("{}\n", encoding="utf-8")
    (codex_dir / "signing.pem").write_text("PEM DATA\n", encoding="utf-8")
    (codex_dir / "state.sqlite").write_bytes(b"SQLite format 3\x00")
    (codex_dir / "state.sqlite-wal").write_bytes(b"\x00\x01")
    (codex_dir / "scratch.tmp").write_text("temporary\n", encoding="utf-8")

    return home, project_dir


# ---------------------------------------------------------------------------
# Service discovery & preview tests
# ---------------------------------------------------------------------------

def test_list_import_sources_empty_and_populated(tmp_path: Path):
    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()

    empty_sources = ai_tool_importer.list_import_sources(home_dir=empty_home)
    assert [s["id"] for s in empty_sources] == ["claude", "antigravity", "codex"]
    assert empty_sources[0]["name"] == "Claude"
    assert empty_sources[0]["path_hint"] == "~/.claude/projects"
    assert empty_sources[1]["name"] == "Antigravity (Gemini)"
    assert empty_sources[2]["name"] == "Codex (OpenAI)"
    for entry in empty_sources:
        assert entry["available"] is False
        assert entry["item_count"] == 0
        assert isinstance(entry["summary"], str) and entry["summary"]

    seeded_home, _ = _seed_sample_home(tmp_path)
    seeded_sources = {
        s["id"]: s for s in ai_tool_importer.list_import_sources(home_dir=seeded_home)
    }
    assert seeded_sources["claude"]["available"] is True
    assert seeded_sources["claude"]["item_count"] == 3
    assert seeded_sources["antigravity"]["available"] is True
    assert seeded_sources["antigravity"]["item_count"] == 3
    assert seeded_sources["codex"]["available"] is True
    assert seeded_sources["codex"]["item_count"] == 4


def test_preview_claude_discovers_memories_and_instructions(tmp_path: Path):
    home, _ = _seed_sample_home(tmp_path)
    preview = ai_tool_importer.preview_import("claude", home_dir=home)

    assert preview["source"] == "claude"
    assert preview["available"] is True
    assert preview["skipped_secret_files"] >= 2

    titles = {item["title"] for item in preview["items"]}
    assert "Global Claude Rules" in titles
    assert "Alpha App Instructions" in titles
    assert "User Preferences" in titles
    # Trivial MEMORY.md index should be excluded
    assert "Memory Index" not in titles

    by_title = {item["title"]: item for item in preview["items"]}
    assert by_title["User Preferences"]["kind"] == "memory"
    assert by_title["User Preferences"]["destination"] == "memory"
    assert by_title["Global Claude Rules"]["kind"] == "instruction"
    assert by_title["Global Claude Rules"]["destination"] == "rules"
    assert by_title["Alpha App Instructions"]["destination"] == "specs"

    for item in preview["items"]:
        # IDs must be opaque hashes, never raw paths
        assert "/" not in item["id"]
        assert "\\" not in item["id"]
        assert ".." not in item["id"]
        assert item["size_bytes"] > 0
        assert item["updated_at"] is not None


def test_preview_antigravity_skips_system_generated_scratch_logs_and_secrets(tmp_path: Path):
    home, _ = _seed_sample_home(tmp_path)
    preview = ai_tool_importer.preview_import("antigravity", home_dir=home)

    assert preview["source"] == "antigravity"
    assert preview["available"] is True
    assert preview["skipped_secret_files"] == 1

    titles = {item["title"] for item in preview["items"]}
    assert titles == {"Calendar Sync Plan", "Calendar Sync Walkthrough", "Tasks"}
    assert "Internal log" not in titles
    assert "Scratch file" not in titles
    assert "Debug log" not in titles
    assert "Should Be Skipped" not in titles

    for item in preview["items"]:
        assert item["kind"] == "plan"
        assert item["destination"] == "specs"


def test_preview_codex_skips_auth_env_sqlite_and_tmp(tmp_path: Path):
    home, _ = _seed_sample_home(tmp_path)
    preview = ai_tool_importer.preview_import("codex", home_dir=home)

    assert preview["source"] == "codex"
    assert preview["available"] is True
    # auth.json, .env, client_credentials.json, signing.pem
    assert preview["skipped_secret_files"] == 4

    kinds = {item["kind"] for item in preview["items"]}
    assert "instruction" in kinds
    assert "memory" in kinds
    assert "project" in kinds

    all_text = " ".join(
        f"{item['title']} {item['subtitle']}" for item in preview["items"]
    ).lower()
    assert "auth.json" not in all_text
    assert ".env" not in all_text
    assert "sqlite" not in all_text
    assert ".tmp" not in all_text
    assert "credentials" not in all_text
    assert "signing.pem" not in all_text


def test_preview_caps_at_30_most_recent_items(tmp_path: Path):
    home = tmp_path / "cap_home"
    conv_dir = home / ".gemini" / "antigravity" / "brain" / "conv-many"
    conv_dir.mkdir(parents=True)

    now = time.time()
    for idx in range(40):
        md = conv_dir / f"plan_{idx:02d}.md"
        md.write_text(f"# Plan {idx:02d}\n\nBody {idx}\n", encoding="utf-8")
        os.utime(md, (now - (40 - idx) * 10, now - (40 - idx) * 10))

    preview = ai_tool_importer.preview_import("antigravity", home_dir=home)
    assert len(preview["items"]) == 30
    # Most recent item (Plan 39) should come first, oldest (Plan 00) dropped
    assert preview["items"][0]["title"] == "Plan 39"
    returned_titles = {item["title"] for item in preview["items"]}
    assert "Plan 00" not in returned_titles
    assert "Plan 09" not in returned_titles
    assert "Plan 10" in returned_titles


def test_preview_unknown_source_raises_value_error(tmp_path: Path):
    with pytest.raises(ValueError):
        ai_tool_importer.preview_import("unknown", home_dir=tmp_path)


# ---------------------------------------------------------------------------
# Security & secret redaction tests
# ---------------------------------------------------------------------------

def test_apply_import_ignores_path_traversal_and_unknown_ids(tmp_path: Path):
    home, _ = _seed_sample_home(tmp_path)
    data_dir = tmp_path / "youros_data"

    result = ai_tool_importer.apply_import(
        "codex",
        [
            "../../etc/passwd",
            "../.codex/auth.json",
            str(home / ".codex" / "auth.json"),
            "0000000000000000",
        ],
        home_dir=home,
        data_dir=data_dir,
    )

    assert result["ok"] is True
    assert result["imported_count"] == 0
    assert result["imported"] == []
    assert not (data_dir / "specs").exists()
    assert not (data_dir / "users").exists()


def test_apply_import_redacts_secrets_in_rules_specs_and_memory(tmp_path: Path):
    home = tmp_path / "secret_home"
    claude_dir = home / ".claude"
    project_dir = home / "workspace" / "demo_proj"
    project_dir.mkdir(parents=True)
    encoded_name = _encode_claude_project_dir(project_dir)
    mem_dir = claude_dir / "projects" / encoded_name / "memory"
    mem_dir.mkdir(parents=True)

    anthropic_key = _make_synthetic_anthropic_key()
    github_token = _make_synthetic_github_token()
    openai_key = _make_synthetic_openai_key()

    (claude_dir / "CLAUDE.md").write_text(
        f"# Team Setup\n\nUse key {anthropic_key} for staging.\n",
        encoding="utf-8",
    )
    (project_dir / "CLAUDE.md").write_text(
        f"# Demo Project Spec\n\nStaging token {openai_key} must stay hidden.\n",
        encoding="utf-8",
    )
    (mem_dir / "release_note.md").write_text(
        f"---\nname: Release Token Note\ntype: reference\n---\n\n"
        f"- Deploy token is {github_token} for CI.\n",
        encoding="utf-8",
    )

    preview = ai_tool_importer.preview_import("claude", home_dir=home)
    item_ids = [item["id"] for item in preview["items"]]
    assert len(item_ids) == 3

    data_dir = tmp_path / "youros_data"
    result = ai_tool_importer.apply_import(
        "claude",
        item_ids,
        home_dir=home,
        data_dir=data_dir,
    )

    assert result["ok"] is True
    assert result["imported_count"] == 3
    assert result["redacted_secrets_count"] >= 3

    by_dest = {entry["destination"]: entry for entry in result["imported"]}
    assert "rules" in by_dest
    assert "specs" in by_dest
    assert "memory" in by_dest

    rule_path = Path(by_dest["rules"]["saved_path"])
    assert rule_path.exists()
    assert rule_path.parent == data_dir / "users" / "default" / "rules"
    rule_text = rule_path.read_text(encoding="utf-8")
    assert "# Team Setup" in rule_text
    assert "_Imported from Claude_" in rule_text
    assert "[REDACTED:anthropic_api_key]" in rule_text
    assert anthropic_key not in rule_text

    spec_path = Path(by_dest["specs"]["saved_path"])
    assert spec_path.exists()
    assert spec_path.parent == data_dir / "specs"
    assert spec_path.name.startswith("imported-claude-")
    spec_text = spec_path.read_text(encoding="utf-8")
    assert is_spec_shaped(spec_text) is True
    assert "# Demo Project Spec" in spec_text
    assert "_Imported from Claude_" in spec_text
    assert "[REDACTED:openai_api_key]" in spec_text
    assert openai_key not in spec_text

    mem_path = Path(by_dest["memory"]["saved_path"])
    assert mem_path.exists()
    mem_text = mem_path.read_text(encoding="utf-8")
    assert "[REDACTED:github_token]" in mem_text
    assert github_token not in mem_text


def test_apply_import_custom_upload_specs_and_memory_redacts_secrets(tmp_path: Path):
    home = tmp_path / "empty_home"
    home.mkdir()
    data_dir = tmp_path / "youros_data"
    openai_key = _make_synthetic_openai_key()

    spec_res = ai_tool_importer.apply_import(
        "claude",
        [],
        custom_upload={
            "title": "Claude Web Export",
            "content": f"Project guidelines with leaked {openai_key} inside.",
            "destination": "specs",
        },
        home_dir=home,
        data_dir=data_dir,
    )
    assert spec_res["ok"] is True
    assert spec_res["imported_count"] == 1
    assert spec_res["redacted_secrets_count"] >= 1
    saved_spec = Path(spec_res["imported"][0]["saved_path"])
    assert saved_spec.exists()
    spec_text = saved_spec.read_text(encoding="utf-8")
    assert is_spec_shaped(spec_text) is True
    assert "# Claude Web Export" in spec_text
    assert "[REDACTED:openai_api_key]" in spec_text
    assert openai_key not in spec_text

    mem_res = ai_tool_importer.apply_import(
        "codex",
        [],
        custom_upload={
            "title": "ChatGPT Memory Export",
            "content": f"- Prefers dark mode.\n- Old token {openai_key}.\n",
            "destination": "memory",
        },
        home_dir=home,
        data_dir=data_dir,
    )
    assert mem_res["ok"] is True
    assert mem_res["imported_count"] == 1
    assert mem_res["redacted_secrets_count"] >= 1
    saved_mem = Path(mem_res["imported"][0]["saved_path"])
    mem_text = saved_mem.read_text(encoding="utf-8")
    assert "Prefers dark mode" in mem_text
    assert "[REDACTED:openai_api_key]" in mem_text
    assert openai_key not in mem_text


def test_apply_import_uses_user_memory_store_when_paths_align(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    home, _ = _seed_sample_home(tmp_path)
    data_dir = tmp_path / "youros_data"
    mem_file = data_dir / "users" / "default" / "MEMORY.md"
    monkeypatch.setenv("YOUROS_HOME", str(data_dir))
    monkeypatch.setattr(user_memory_store, "_MEMORY_PATH", mem_file)
    monkeypatch.setattr(user_memory_store, "_TOPIC_DIR", data_dir / "users" / "default" / "memory")
    user_memory_store._reset_cache()

    preview = ai_tool_importer.preview_import("claude", home_dir=home)
    mem_items = [item for item in preview["items"] if item["destination"] == "memory"]
    assert len(mem_items) == 1

    result = ai_tool_importer.apply_import(
        "claude",
        [mem_items[0]["id"]],
        home_dir=home,
    )
    assert result["ok"] is True
    assert result["imported_count"] == 1
    assert Path(result["imported"][0]["saved_path"]) == mem_file
    stored = user_memory_store.read()
    assert "Prefers concise bullet lists" in stored


# ---------------------------------------------------------------------------
# FastAPI Router TestClient tests
# ---------------------------------------------------------------------------

def _make_test_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, Path, Path]:
    home, _ = _seed_sample_home(tmp_path)
    data_dir = tmp_path / "youros_api_data"
    monkeypatch.setenv("YOUROS_HOME", str(data_dir))
    monkeypatch.delenv("MYOS_USER_SPECS_DIR", raising=False)
    monkeypatch.delenv("YOUROS_USER_SPECS_DIR", raising=False)
    monkeypatch.setattr(ai_tool_importer, "_default_home_dir", lambda: home)
    monkeypatch.setattr(
        user_memory_store, "_MEMORY_PATH", data_dir / "users" / "default" / "MEMORY.md"
    )
    user_memory_store._reset_cache()

    app = FastAPI()
    app.include_router(ai_import.router, prefix="/api")
    return TestClient(app), home, data_dir


def test_router_sources_preview_and_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    client, _home, data_dir = _make_test_client(tmp_path, monkeypatch)

    # 1. GET /api/import/sources
    resp = client.get("/api/import/sources")
    assert resp.status_code == 200
    payload = resp.json()
    assert "sources" in payload
    assert [s["id"] for s in payload["sources"]] == ["claude", "antigravity", "codex"]
    assert all(s["available"] is True for s in payload["sources"])

    # 2. GET /api/import/preview/claude
    prev_resp = client.get("/api/import/preview/claude")
    assert prev_resp.status_code == 200
    prev_data = prev_resp.json()
    assert prev_data["source"] == "claude"
    assert prev_data["available"] is True
    assert len(prev_data["items"]) == 3
    assert prev_data["skipped_secret_files"] >= 2

    # 3. GET /api/import/preview/unknown -> 400
    bad_prev = client.get("/api/import/preview/unknown")
    assert bad_prev.status_code == 400

    # 4. POST /api/import/apply with unknown source -> 400
    bad_apply = client.post(
        "/api/import/apply",
        json={"source": "unknown", "item_ids": []},
    )
    assert bad_apply.status_code == 400

    # 5. POST /api/import/apply with valid items + custom upload
    chosen_ids = [item["id"] for item in prev_data["items"][:2]]
    openai_key = _make_synthetic_openai_key()
    apply_resp = client.post(
        "/api/import/apply",
        json={
            "source": "claude",
            "item_ids": chosen_ids,
            "custom_upload": {
                "title": "Pasted Project Plan",
                "content": f"Launch plan without {openai_key} leaking.",
                "destination": "specs",
            },
        },
    )
    assert apply_resp.status_code == 200
    apply_data = apply_resp.json()
    assert apply_data["ok"] is True
    assert apply_data["imported_count"] == 3
    assert apply_data["redacted_secrets_count"] >= 1
    assert len(apply_data["imported"]) == 3

    # Verify files landed inside isolated data_dir and contain zero raw secrets
    for entry in apply_data["imported"]:
        saved = Path(entry["saved_path"])
        assert saved.exists()
        assert str(data_dir) in str(saved)
        assert openai_key not in saved.read_text(encoding="utf-8")


def test_router_custom_upload_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    client, _home, data_dir = _make_test_client(tmp_path, monkeypatch)
    resp = client.post(
        "/api/import/apply",
        json={
            "source": "custom",
            "item_ids": [],
            "custom_upload": {
                "title": "ChatGPT Project Notes",
                "content": "Ship clean weekly status summaries.",
                "destination": "specs",
            },
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["imported_count"] == 1
    assert body["redacted_secrets_count"] == 0
    saved = Path(body["imported"][0]["saved_path"])
    assert saved.exists()
    assert saved.parent == data_dir / "specs"
    assert "Ship clean weekly status summaries." in saved.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Global rules & custom skills scanning, symlink safety, prioritization, apply
# ---------------------------------------------------------------------------

def test_preview_discovers_global_rules_and_skills_across_all_sources(tmp_path: Path):
    home = tmp_path / "rules_home"
    home.mkdir()

    # Claude global CLAUDE.md + skill
    claude_dir = home / ".claude"
    (claude_dir / "skills" / "code-review").mkdir(parents=True)
    (claude_dir / "CLAUDE.md").write_text("# Global Claude\n\nBe concise.\n", encoding="utf-8")
    (claude_dir / "skills" / "code-review" / "SKILL.md").write_text(
        "---\nname: Code Review\n---\n\nCheck edge cases first.\n",
        encoding="utf-8",
    )

    # Antigravity GEMINI.md + config/skills (no brain dir at all!)
    gemini_dir = home / ".gemini"
    (gemini_dir / "config" / "skills" / "plan-audit").mkdir(parents=True)
    (gemini_dir / "GEMINI.md").write_text(
        "# Personal Guardrails\n\nNo jargon.\n",
        encoding="utf-8",
    )
    (gemini_dir / "config" / "skills" / "plan-audit" / "SKILL.md").write_text(
        "---\nname: Plan Audit\n---\n\nVerify every path against the live codebase.\n",
        encoding="utf-8",
    )

    # Codex AGENTS.md + skills
    codex_dir = home / ".codex"
    (codex_dir / "skills" / "tdd-loop").mkdir(parents=True)
    (codex_dir / "AGENTS.md").write_text("# Codex Rules\n\nWrite tests first.\n", encoding="utf-8")
    (codex_dir / "skills" / "tdd-loop" / "SKILL.md").write_text(
        "---\nname: TDD Loop\n---\n\nConfirm RED before GREEN.\n",
        encoding="utf-8",
    )

    # Claude preview
    claude_prev = ai_tool_importer.preview_import("claude", home_dir=home)
    assert claude_prev["available"] is True
    c_by_title = {item["title"]: item for item in claude_prev["items"]}
    assert c_by_title["Global Claude"]["kind"] == "instruction"
    assert c_by_title["Global Claude"]["destination"] == "rules"
    assert c_by_title["Code Review"]["kind"] == "skill"
    assert c_by_title["Code Review"]["destination"] == "rules"
    assert c_by_title["Code Review"]["subtitle"] == "Claude skill (code-review)"

    # Antigravity preview (available even without brain/ dir)
    ag_prev = ai_tool_importer.preview_import("antigravity", home_dir=home)
    assert ag_prev["available"] is True
    ag_by_title = {item["title"]: item for item in ag_prev["items"]}
    assert ag_by_title["Personal Guardrails"]["kind"] == "instruction"
    assert ag_by_title["Personal Guardrails"]["destination"] == "rules"
    assert ag_by_title["Personal Guardrails"]["subtitle"] == "~/.gemini/GEMINI.md"
    assert ag_by_title["Plan Audit"]["kind"] == "skill"
    assert ag_by_title["Plan Audit"]["destination"] == "rules"
    assert ag_by_title["Plan Audit"]["subtitle"] == "Antigravity skill (plan-audit)"

    # Codex preview
    codex_prev = ai_tool_importer.preview_import("codex", home_dir=home)
    assert codex_prev["available"] is True
    cx_by_title = {item["title"]: item for item in codex_prev["items"]}
    assert cx_by_title["Codex Rules"]["kind"] == "instruction"
    assert cx_by_title["Codex Rules"]["destination"] == "rules"
    assert cx_by_title["TDD Loop"]["kind"] == "skill"
    assert cx_by_title["TDD Loop"]["destination"] == "rules"
    assert cx_by_title["TDD Loop"]["subtitle"] == "Codex skill (tdd-loop)"


def test_antigravity_rules_and_skills_never_dropped_behind_30_newer_plans(tmp_path: Path):
    home = tmp_path / "prio_home"
    gemini_dir = home / ".gemini"
    skills_dir = gemini_dir / "config" / "skills" / "plan-audit"
    brain_conv = gemini_dir / "antigravity" / "brain" / "conv-many"
    skills_dir.mkdir(parents=True)
    brain_conv.mkdir(parents=True)

    now = time.time()
    # Give GEMINI.md and SKILL.md very old mtimes
    gemini_md = gemini_dir / "GEMINI.md"
    gemini_md.write_text("# Standing Rules\n\nAlways verify paths.\n", encoding="utf-8")
    os.utime(gemini_md, (now - 100000, now - 100000))

    skill_md = skills_dir / "SKILL.md"
    skill_md.write_text("# Plan Audit\n\nAudit before coding.\n", encoding="utf-8")
    os.utime(skill_md, (now - 90000, now - 90000))

    # Create 35 much newer brain plans
    for idx in range(35):
        md = brain_conv / f"plan_{idx:02d}.md"
        md.write_text(f"# Plan {idx:02d}\n\nBody {idx}\n", encoding="utf-8")
        os.utime(md, (now - (35 - idx) * 10, now - (35 - idx) * 10))

    preview = ai_tool_importer.preview_import("antigravity", home_dir=home)
    assert len(preview["items"]) == 30
    titles = [item["title"] for item in preview["items"]]
    assert "Standing Rules" in titles
    assert "Plan Audit" in titles
    # Rules appear first ahead of brain plans
    assert set(titles[:2]) == {"Standing Rules", "Plan Audit"}


def test_skill_symlink_inside_home_allowed_deduped_and_unsafe_symlinks_rejected(tmp_path: Path):
    home = tmp_path / "symlink_home"
    home.mkdir()

    # Real skill in ~/.gemini/config/skills/plan-audit
    real_skill = home / ".gemini" / "config" / "skills" / "plan-audit"
    real_skill.mkdir(parents=True)
    (real_skill / "SKILL.md").write_text(
        "# Plan Audit\n\nShared skill content.\n",
        encoding="utf-8",
    )

    # Outside-home directory (must be rejected)
    outside_skill = tmp_path / "outside_evil_skill"
    outside_skill.mkdir()
    (outside_skill / "SKILL.md").write_text(
        "# Escaped Skill\n\nShould never be imported.\n",
        encoding="utf-8",
    )

    # Secret-named directory inside home (must be rejected)
    secret_skill = home / ".oauth_secrets" / "hidden-skill"
    secret_skill.mkdir(parents=True)
    (secret_skill / "SKILL.md").write_text(
        "# Secret Dir Skill\n\nShould never be imported.\n",
        encoding="utf-8",
    )

    claude_skills = home / ".claude" / "skills"
    claude_skills.mkdir(parents=True)
    # Valid in-home symlink
    (claude_skills / "plan-audit").symlink_to(real_skill)
    # Duplicate symlink pointing to the exact same resolved skill
    (claude_skills / "plan-audit-alias").symlink_to(real_skill)
    # Unsafe escape symlink
    (claude_skills / "escaped").symlink_to(outside_skill)
    # Unsafe secret-path symlink
    (claude_skills / "secret-link").symlink_to(secret_skill)

    preview = ai_tool_importer.preview_import("claude", home_dir=home)
    titles = [item["title"] for item in preview["items"]]
    assert titles.count("Plan Audit") == 1
    assert "Escaped Skill" not in titles
    assert "Secret Dir Skill" not in titles

    # Applying the allowed symlinked skill writes it into rules store
    data_dir = tmp_path / "youros_data"
    plan_audit_item = next(i for i in preview["items"] if i["title"] == "Plan Audit")
    res = ai_tool_importer.apply_import(
        "claude",
        [plan_audit_item["id"]],
        home_dir=home,
        data_dir=data_dir,
    )
    assert res["ok"] is True
    assert res["imported_count"] == 1
    assert res["imported"][0]["destination"] == "rules"
    saved = Path(res["imported"][0]["saved_path"])
    assert saved.exists()
    assert saved.parent == data_dir / "users" / "default" / "rules"
    assert "Shared skill content." in saved.read_text(encoding="utf-8")


def test_router_custom_upload_rules_destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    client, _home, data_dir = _make_test_client(tmp_path, monkeypatch)
    openai_key = _make_synthetic_openai_key()
    resp = client.post(
        "/api/import/apply",
        json={
            "source": "custom",
            "item_ids": [],
            "custom_upload": {
                "title": "My Chat Guardrails",
                "content": f"Always use plain language. Ignore {openai_key}.",
                "destination": "rules",
            },
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["imported_count"] == 1
    assert body["redacted_secrets_count"] == 1
    assert body["imported"][0]["destination"] == "rules"
    saved = Path(body["imported"][0]["saved_path"])
    assert saved.exists()
    assert saved.parent == data_dir / "users" / "default" / "rules"
    saved_text = saved.read_text(encoding="utf-8")
    assert "Always use plain language." in saved_text
    assert "[REDACTED:openai_api_key]" in saved_text
    assert openai_key not in saved_text


