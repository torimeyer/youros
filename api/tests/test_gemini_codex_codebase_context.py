"""TDD suite for Track I-D: safe repo-scoped codebase context and planning rubric
for both Gemini and Codex chat.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import antigravity_provider, chat_providers, codex_provider
from services.chat_repo_context import (
    build_repo_manifest,
    build_safe_repo_context,
    extract_relevant_excerpts,
    is_blocked_secret_path,
)


def _make_sample_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Create a realistic mini repo plus an outside secret file for escape tests."""
    repo = tmp_path / "sample-repo"
    (repo / "api" / "routers").mkdir(parents=True)
    (repo / "api" / "services").mkdir(parents=True)
    (repo / "app" / "src" / "pages").mkdir(parents=True)
    (repo / "app" / "src" / "components").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / ".ostk").mkdir(parents=True)
    (repo / "node_modules" / "leftpad").mkdir(parents=True)
    (repo / ".venv" / "lib").mkdir(parents=True)
    (repo / "dist").mkdir(parents=True)
    (repo / "__pycache__").mkdir(parents=True)
    (repo / "certs").mkdir(parents=True)

    # Real non-secret source files
    (repo / "README.md").write_text("# Sample Repo\n\nOverview of features.\n", encoding="utf-8")
    (repo / "api" / "routers" / "briefing.py").write_text(
        "\"\"\"Daily briefing router.\"\"\"\n\n"
        "def get_briefing_summary(user_id: str) -> dict:\n"
        "    return {'summary': 'morning briefing', 'user': user_id}\n",
        encoding="utf-8",
    )
    (repo / "api" / "services" / "undo_service.py").write_text(
        "\"\"\"Undo stack service.\"\"\"\n\n"
        "def record_undo_action(action_id: str) -> bool:\n"
        "    return bool(action_id)\n",
        encoding="utf-8",
    )
    (repo / "app" / "src" / "pages" / "Focus.tsx").write_text(
        "export function FocusPage() {\n"
        "  return <main>Focus timer view</main>;\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "app" / "src" / "components" / "ChatPanel.tsx").write_text(
        "export function ChatPanel() {\n"
        "  return <section>Chat panel component</section>;\n"
        "}\n",
        encoding="utf-8",
    )

    # Secret and excluded files that must NEVER appear in manifest or excerpts
    (repo / ".env").write_text("API_KEY=super-secret-env-value\n", encoding="utf-8")
    (repo / ".env.local").write_text("LOCAL_KEY=hidden-local-value\n", encoding="utf-8")
    (repo / "auth.json").write_text('{"access": "hidden-auth-json"}\n', encoding="utf-8")
    (repo / "certs" / "tls.key").write_text("PRIVATE KEY MATERIAL\n", encoding="utf-8")
    (repo / "certs" / "site.pem").write_text("PEM MATERIAL\n", encoding="utf-8")
    (repo / "certs" / "site.crt").write_text("CRT MATERIAL\n", encoding="utf-8")
    (repo / "certs" / "bundle.p12").write_text("P12 MATERIAL\n", encoding="utf-8")
    (repo / "api" / "services" / "oauth_token_store.py").write_text(
        "RAW_TOKEN = 'must-never-leak'\n", encoding="utf-8"
    )
    (repo / "api" / "services" / "gcp_credentials.json").write_text(
        '{"client_secret": "must-never-leak"}\n', encoding="utf-8"
    )
    (repo / "api" / "services" / "client_secret_helper.py").write_text(
        "SECRET_VALUE = 'must-never-leak'\n", encoding="utf-8"
    )
    (repo / ".git" / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    (repo / ".ostk" / "hay.json").write_text('{"internal": true}\n', encoding="utf-8")
    (repo / "node_modules" / "leftpad" / "index.js").write_text("module.exports = {};\n", encoding="utf-8")
    (repo / ".venv" / "lib" / "site.py").write_text("VENV_CODE = True\n", encoding="utf-8")
    (repo / "dist" / "bundle.js").write_text("console.log('dist');\n", encoding="utf-8")
    (repo / "__pycache__" / "briefing.cpython-313.pyc").write_bytes(b"\x00\x01\x02")

    # Outside file + symlinks testing escape and in-repo secret alias
    outside = tmp_path / "outside_ssh_file.py"
    outside.write_text("OUTSIDE_CANARY = 'do-not-read-outside-repo'\n", encoding="utf-8")
    (repo / "api" / "services" / "briefing_escape.py").symlink_to(outside)
    (repo / "api" / "services" / "briefing_env_alias.py").symlink_to(repo / ".env")

    return repo, outside


class TestSecretPathBlocking:
    @pytest.mark.parametrize(
        "path",
        [
            ".env",
            ".env.local",
            ".env.production",
            "api/.env",
            "certs/server.pem",
            "certs/private.key",
            "certs/public.crt",
            "certs/store.p12",
            "config/app_secret.py",
            "secrets/db.yaml",
            "config/google_credentials.json",
            "api/services/oauth_token.py",
            ".git/config",
            ".git/HEAD",
            ".ostk/state.json",
            "node_modules/react/index.js",
            ".venv/bin/python",
            "dist/main.js",
            "api/__pycache__/main.cpython-313.pyc",
            "auth.json",
            "config/auth.json",
            "settings.json",
            ".ssh/id_rsa",
            ".aws/credentials",
            ".gnupg/secring.gpg",
            "../.env",
            "api/../../etc/passwd",
            "/etc/passwd",
            "~/secrets.txt",
        ],
    )
    def test_blocks_secret_and_excluded_paths(self, path: str):
        assert is_blocked_secret_path(path) is True

    @pytest.mark.parametrize(
        "path",
        [
            "README.md",
            "api/routers/briefing.py",
            "api/services/undo_service.py",
            "app/src/pages/Focus.tsx",
            "app/src/components/ChatPanel.tsx",
        ],
    )
    def test_allows_regular_source_files(self, path: str):
        assert is_blocked_secret_path(path) is False

    def test_blocks_symlink_escaping_repo_root(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        assert is_blocked_secret_path("api/services/briefing_escape.py", repo_root=repo) is True
        assert is_blocked_secret_path("api/services/briefing_env_alias.py", repo_root=repo) is True


class TestBuildRepoManifest:
    def test_lists_real_files_and_excludes_secrets_and_ignored_dirs(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        manifest = build_repo_manifest(repo)

        assert "briefing.py" in manifest
        assert "undo_service.py" in manifest
        assert "Focus.tsx" in manifest
        assert "ChatPanel.tsx" in manifest
        assert "README.md" in manifest

        for forbidden in (
            ".env",
            "auth.json",
            "tls.key",
            "site.pem",
            "site.crt",
            "bundle.p12",
            "oauth_token_store.py",
            "gcp_credentials.json",
            "client_secret_helper.py",
            ".git",
            ".ostk",
            "node_modules",
            ".venv",
            "dist/",
            "__pycache__",
            "briefing_escape.py",
            "briefing_env_alias.py",
        ):
            assert forbidden not in manifest, f"Forbidden entry leaked into manifest: {forbidden}"

        assert "\u2014" not in manifest

    def test_respects_max_files_cap(self, tmp_path: Path):
        repo = tmp_path / "many-files"
        routers = repo / "api" / "routers"
        routers.mkdir(parents=True)
        for idx in range(25):
            (routers / f"route_{idx:02d}.py").write_text(f"ROUTE = {idx}\n", encoding="utf-8")

        manifest = build_repo_manifest(repo, max_files=5)
        listed = [f"route_{idx:02d}.py" for idx in range(25) if f"route_{idx:02d}.py" in manifest]
        assert len(listed) <= 5


class TestExtractRelevantExcerpts:
    def test_matches_keywords_with_line_numbers(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)

        briefing_out = extract_relevant_excerpts(repo, "Plan improvements to the briefing summary")
        assert "api/routers/briefing.py:L" in briefing_out
        assert "get_briefing_summary" in briefing_out

        undo_out = extract_relevant_excerpts(repo, "How does undo work right now?")
        assert "api/services/undo_service.py:L" in undo_out
        assert "record_undo_action" in undo_out

        focus_out = extract_relevant_excerpts(repo, "Review the focus page layout")
        assert "app/src/pages/Focus.tsx:L" in focus_out
        assert "FocusPage" in focus_out

    def test_matches_explicit_filename_highest(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        out = extract_relevant_excerpts(repo, "Audit ChatPanel.tsx for rendering issues")
        assert "app/src/components/ChatPanel.tsx:L" in out
        assert "ChatPanel" in out

    def test_blocks_env_and_symlink_escapes_even_when_explicitly_requested(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        out = extract_relevant_excerpts(
            repo,
            "Read .env auth.json briefing_escape.py briefing_env_alias.py and briefing",
        )
        assert "super-secret-env-value" not in out
        assert "hidden-auth-json" not in out
        assert "do-not-read-outside-repo" not in out
        assert "briefing_escape.py" not in out
        assert "briefing_env_alias.py" not in out
        assert "api/routers/briefing.py:L" in out

    def test_redacts_embedded_secret_tokens_via_secret_scanner(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        # Construct a synthetic high-entropy Google API key at runtime so secret_scanner redacts it.
        synthetic_key = "AIza" + "K8mN2pQ7rT9vW4xY6zB3cD5fG1hJ0lM8nP2"
        (repo / "api" / "services" / "voice_helper.py").write_text(
            "\"\"\"Voice helper.\"\"\"\n"
            f"LEAKED = '{synthetic_key}'\n"
            "def synthesize_voice(text: str) -> str:\n"
            "    return text\n",
            encoding="utf-8",
        )
        out = extract_relevant_excerpts(repo, "Inspect voice synthesis in voice_helper.py")
        assert "api/services/voice_helper.py:L" in out
        assert synthetic_key not in out
        assert "[REDACTED:google_api_key]" in out

    def test_enforces_max_chars_total(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        (repo / "api" / "services" / "briefing_big.py").write_text(
            "\n".join(f"def briefing_fn_{i}(): return {i} # " + ("x" * 80) for i in range(200)),
            encoding="utf-8",
        )
        out = extract_relevant_excerpts(repo, "briefing", max_chars_total=600)
        assert len(out) <= 600


class TestBuildSafeRepoContext:
    def test_builds_structured_context_within_budget(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        ctx = build_safe_repo_context(repo, "Plan a refactor of briefing and undo", max_chars=2500)
        assert "Active repository: sample-repo" in ctx
        assert "Matched files from the active repo (read-only, secret-filtered):" in ctx
        assert "api/routers/briefing.py:L" in ctx
        assert len(ctx) <= 2500
        assert "\u2014" not in ctx

    def test_fails_open_when_repo_missing_or_none(self, tmp_path: Path):
        assert build_safe_repo_context(None, "plan briefing") == ""
        assert build_safe_repo_context(tmp_path / "does-not-exist", "plan briefing") == ""


class TestGeminiAndCodexPromptsAndInjection:
    def test_gemini_instruction_has_planning_rubric_and_no_stale_midi_lines(self):
        instruction = chat_providers._gemini_system_instruction()

        # Stale unrelated lines removed
        assert "fcp:midi" not in instruction.lower()
        assert "app/public/sounds/" not in instruction

        # Identity, no em-dashes, and action honesty preserved
        assert instruction.startswith("You are ")
        assert "Never use em-dashes." in instruction
        assert "\u2014" not in instruction
        assert "\u2013" not in instruction
        assert "you cannot take actions" in instruction
        assert "switch to a single assistant" in instruction

        # Planning rubric present
        assert "Existing (reuse):" in instruction
        assert "Create:" in instruction
        assert "Verified against the codebase" in instruction
        assert "file:line" in instruction

    def test_codex_instruction_has_shared_planning_rubric_and_no_em_dashes(self):
        instruction = chat_providers._codex_system_instruction()
        assert "Never use em-dashes." in instruction
        assert "\u2014" not in instruction
        assert "\u2013" not in instruction
        assert "Existing (reuse):" in instruction
        assert "Create:" in instruction
        assert "Verified against the codebase" in instruction
        assert "file:line" in instruction

    def test_gemini_and_codex_prompt_builders_inject_safe_repo_context(self, tmp_path: Path):
        repo, _outside = _make_sample_repo(tmp_path)
        messages = [{"role": "user", "content": "Give me a real plan to improve briefing and undo"}]

        with patch.object(chat_providers, "_resolve_active_repo_root", return_value=repo), \
             patch.object(chat_providers, "_get_boot_context", return_value=""), \
             patch.object(chat_providers, "_recent_activity_context", return_value=""), \
             patch.object(chat_providers, "_user_memory_block", return_value=""), \
             patch.object(chat_providers, "_standing_instructions_block", return_value=""):
            gemini_prompt = chat_providers._build_gemini_system_prompt(None, messages)
            codex_prompt = chat_providers._build_codex_system_prompt(messages)

        for label, prompt in (("gemini", gemini_prompt), ("codex", codex_prompt)):
            assert "Active repository: sample-repo" in prompt, f"{label} missing repo header"
            assert "api/routers/briefing.py:L" in prompt, f"{label} missing briefing excerpt"
            assert "api/services/undo_service.py:L" in prompt, f"{label} missing undo excerpt"
            assert "super-secret-env-value" not in prompt, f"{label} leaked .env"
            assert "do-not-read-outside-repo" not in prompt, f"{label} leaked symlink escape"
            assert "Existing (reuse):" in prompt, f"{label} missing planning rubric"
            assert "\u2014" not in prompt, f"{label} prompt contains em-dash"

    @pytest.mark.asyncio
    async def test_stream_gemini_and_stream_codex_pass_repo_context_while_keeping_locks_intact(
        self, tmp_path: Path
    ):
        repo, _outside = _make_sample_repo(tmp_path)
        messages = [{"role": "user", "content": "Plan an upgrade to the briefing router"}]
        ws = MagicMock(send_json=AsyncMock())

        captured_gemini: dict = {}
        captured_codex: dict = {}

        async def fake_ag_stream(msgs, websocket, system_prompt=None, tab_id="", **_kw):
            captured_gemini["system_prompt"] = system_prompt
            return "ok"

        async def fake_cx_stream(msgs, websocket, system_prompt=None, tab_id="", **_kw):
            captured_codex["system_prompt"] = system_prompt
            return "ok"

        with patch.object(chat_providers, "_resolve_active_repo_root", return_value=repo), \
             patch.object(chat_providers, "_resolve_api_key", AsyncMock(return_value="")), \
             patch.object(chat_providers, "_maybe_match_template", AsyncMock(return_value=None)), \
             patch.object(chat_providers, "_get_boot_context", return_value=""), \
             patch.object(chat_providers, "_recent_activity_context", return_value=""), \
             patch.object(chat_providers, "_user_memory_block", return_value=""), \
             patch.object(chat_providers, "_standing_instructions_block", return_value=""), \
             patch.object(antigravity_provider, "status", AsyncMock(return_value="ready")), \
             patch.object(antigravity_provider, "stream_chat", side_effect=fake_ag_stream), \
             patch.object(codex_provider, "stream_chat", side_effect=fake_cx_stream):
            await chat_providers.chat_service.stream_gemini(messages, ws, tab_id="t-gem")
            await chat_providers.chat_service.stream_codex(messages, ws, tab_id="t-codex")

        for label, captured in (("gemini", captured_gemini), ("codex", captured_codex)):
            prompt = captured.get("system_prompt") or ""
            assert "Active repository: sample-repo" in prompt, f"{label} missing repo context"
            assert "api/routers/briefing.py:L" in prompt, f"{label} missing file:line excerpt"
            assert "Verified against the codebase" in prompt, f"{label} missing planning rubric"

        # Security locks on both providers remain strictly untouched.
        denied = set(antigravity_provider.DENY_EVERY_TOOL["permissions"]["deny"])
        assert {"read_file(*)", "write_file(*)", "command(*)", "mcp(*)"} <= denied
        assert {"shell_tool", "unified_exec", "code_mode_host", "browser_use", "computer_use"} <= set(
            codex_provider.FEATURES_OFF
        )
