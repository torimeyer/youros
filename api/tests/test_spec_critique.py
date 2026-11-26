"""Unit and route tests for api/routers/spec_critique.py."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

import routers.spec_critique as sc


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(sc.router, prefix="/api")
    return app


def test_validate_spec_path_arg_rejects_empty_and_traversal():
    with pytest.raises(HTTPException) as exc_empty:
        sc._validate_spec_path_arg("   ")
    assert exc_empty.value.status_code == 400

    with pytest.raises(HTTPException) as exc_trav:
        sc._validate_spec_path_arg("../secret.md")
    assert exc_trav.value.status_code == 400

    sc._validate_spec_path_arg("docs/spec/valid-spec.md")


def test_extract_frontmatter_and_tasks_supports_inline_and_block_lists():
    inline_text = (
        "---\n"
        "title: Inline tasks\n"
        "tasks: [\"→3001\", '->3002']\n"
        "no_ac_needed: true\n"
        "---\n"
        "# Body\n"
    )
    scalars, tasks = sc._extract_frontmatter_and_tasks(inline_text)
    assert scalars["title"] == "Inline tasks"
    assert scalars["no_ac_needed"] == "true"
    assert tasks == ["3001", "3002"]

    block_text = (
        "---\n"
        "title: Block tasks\n"
        "tasks:\n"
        "  - \"→3010\"\n"
        "  - ->3011\n"
        "status: ready\n"
        "---\n"
    )
    scalars2, tasks2 = sc._extract_frontmatter_and_tasks(block_text)
    assert scalars2["status"] == "ready"
    assert tasks2 == ["3010", "3011"]


def test_extract_create_candidates_ignores_existing_and_modify_sections():
    spec_text = (
        "## Plan\n"
        "- Create: `api/services/brand_new.py`\n"
        "- Existing (reuse): `api/routers/agents.py`\n"
        "### Create\n"
        "- `app/src/components/NewCard.tsx`\n"
        "### Modify\n"
        "- `app/src/pages/Agents.tsx`\n"
        "- `api/services/tagged_new.py` (CREATE)\n"
    )
    candidates = sc._extract_create_candidates(spec_text)
    assert candidates == [
        "api/services/brand_new.py",
        "app/src/components/NewCard.tsx",
        "api/services/tagged_new.py",
    ]


@pytest.mark.asyncio
async def test_cross_critique_flags_existing_file_marked_create(tmp_path):
    repo_root = tmp_path / "repo"
    (repo_root / "docs" / "spec").mkdir(parents=True)
    (repo_root / "api" / "routers").mkdir(parents=True)
    (repo_root / "api" / "routers" / "existing.py").write_text("# already here\n", encoding="utf-8")

    spec_file = repo_root / "docs" / "spec" / "demo.md"
    spec_file.write_text(
        "---\n"
        "title: Demo Spec\n"
        "tasks: [\"→3100\"]\n"
        "---\n"
        "## Files\n"
        "- Create: `api/routers/existing.py`\n"
        "- Create: `api/routers/brand_new.py`\n"
        "## Acceptance Criteria\n"
        "- [ ] Works cleanly\n"
        "## USER FEEDBACK\n"
        "Keep it simple.\n",
        encoding="utf-8",
    )

    app = _make_app()
    transport = ASGITransport(app=app)
    with patch.object(sc.spawn_pipeline, "resolve_target_repo", return_value=repo_root):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/specs/docs/spec/demo.md/cross-critique",
                json={"reviewer_runtime": "claude", "run_live_llm": False},
            )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["audit_clear"] is False
    assert data["matched_existing_files"] == ["api/routers/existing.py"]
    assert "api/routers/brand_new.py" in data["created_candidates"]
    categories = {f["category"] for f in data["findings"]}
    assert "pre_design_audit" in categories
    assert "user_override" in categories


@pytest.mark.asyncio
async def test_cross_critique_rejects_unknown_runtime(tmp_path):
    repo_root = tmp_path / "repo"
    (repo_root / "docs" / "spec").mkdir(parents=True)
    (repo_root / "docs" / "spec" / "demo.md").write_text("# Demo\n", encoding="utf-8")

    app = _make_app()
    transport = ASGITransport(app=app)
    with patch.object(sc.spawn_pipeline, "resolve_target_repo", return_value=repo_root):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/specs/docs/spec/demo.md/cross-critique",
                json={"reviewer_runtime": "invalid-runtime"},
            )

    assert resp.status_code == 400
    assert "Unsupported reviewer_runtime" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_get_spec_receipts_verifies_linked_tasks_and_handles_missing_tasks(tmp_path):
    repo_root = tmp_path / "repo"
    (repo_root / "docs" / "spec").mkdir(parents=True)

    spec_with_task = repo_root / "docs" / "spec" / "with-task.md"
    spec_with_task.write_text("---\ntitle: With Task\ntasks: [\"→3200\"]\n---\n", encoding="utf-8")

    spec_no_task = repo_root / "docs" / "spec" / "no-task.md"
    spec_no_task.write_text("---\ntitle: No Task\n---\n", encoding="utf-8")

    @dataclass
    class _FakeReceipt:
        verified: bool = True

        def to_dict(self) -> dict:
            return {"verified": self.verified, "commits": ["abc1234"], "reason": None}

    app = _make_app()
    transport = ASGITransport(app=app)
    with (
        patch.object(sc.spawn_pipeline, "resolve_target_repo", return_value=repo_root),
        patch.object(sc, "verify_task_receipt", return_value=_FakeReceipt(verified=True)),
        patch.object(sc, "_find_agent_worktree_for_task", return_value=(None, None, None)),
        patch("services.ostk.ostk.spec_tasks", new_callable=AsyncMock, return_value=[]),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.get("/api/specs/docs/spec/with-task.md/receipts")
            r2 = await client.get("/api/specs/docs/spec/no-task.md/receipts")

    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["linked_task_count"] == 1
    assert d1["all_verified"] is True
    assert d1["missing_tasks_reason"] is None

    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["linked_task_count"] == 0
    assert d2["all_verified"] is False
    assert d2["missing_tasks_reason"] is not None
