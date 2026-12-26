"""Tests for the /api/export endpoints.

Covers:
- tasks export as markdown
- tasks export as csv
- status filter (open vs closed)
- timeline export honors the days window
- labels export returns all labels
- invalid format returns 400
- empty dataset returns an empty file
"""

from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock, patch

import pytest


# ---------------------------------------------------------------------------
# Sample data
# ---------------------------------------------------------------------------

SAMPLE_TASKS = [
    {
        "id": "→001",
        "title": "Fix login bug",
        "priority": "P0",
        "status": "open",
        "description": "Login fails for users with apostrophes",
        "created_at": "2026-04-01T10:00:00Z",
    },
    {
        "id": "→002",
        "title": "Add dark mode",
        "priority": "P1",
        "status": "open",
        "description": "Toggle in settings",
        "created_at": "2026-04-02T11:00:00Z",
    },
    {
        "id": "→003",
        "title": "Old completed task",
        "priority": "P2",
        "status": "closed",
        "description": "Already done",
        "created_at": "2026-03-01T09:00:00Z",
    },
]


def _now_iso(offset_days: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=offset_days)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Tasks export
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_export_tasks_markdown(client):
    """GET /api/export/tasks?format=markdown returns markdown with the right headers."""
    with patch("routers.export.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=SAMPLE_TASKS)
        with patch("routers.export.task_labels_store") as mock_tls, \
             patch("routers.export.labels_store") as mock_ls:
            mock_tls.get_labels_for_task.return_value = []
            mock_ls.list_labels.return_value = []
            resp = await client.get("/api/export/tasks?format=markdown&status=open")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/markdown")
    cd = resp.headers.get("content-disposition", "")
    assert "attachment" in cd
    assert "tasks-open" in cd
    assert ".md" in cd

    body = resp.text
    # Title and section
    assert "# Open tasks" in body
    # Closed task should be filtered out
    assert "Fix login bug" in body
    assert "Add dark mode" in body
    assert "Old completed task" not in body
    # Markdown checkbox format
    assert "- [ ] **→001**" in body


@pytest.mark.asyncio
async def test_export_tasks_csv(client):
    """GET /api/export/tasks?format=csv returns CSV with header and one row per task."""
    with patch("routers.export.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=SAMPLE_TASKS)
        with patch("routers.export.task_labels_store") as mock_tls, \
             patch("routers.export.labels_store") as mock_ls:
            mock_tls.get_labels_for_task.return_value = []
            mock_ls.list_labels.return_value = []
            resp = await client.get("/api/export/tasks?format=csv&status=all")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    cd = resp.headers.get("content-disposition", "")
    assert "attachment" in cd
    assert ".csv" in cd

    body = resp.text
    lines = body.strip().splitlines()
    # Header + 3 task rows
    assert len(lines) == 4
    assert lines[0] == "id,title,priority,status,description,created_at,labels"
    assert "Fix login bug" in lines[1]
    assert "Add dark mode" in lines[2]
    assert "Old completed task" in lines[3]


@pytest.mark.asyncio
async def test_export_tasks_open_filter(client):
    """status=open should only export open tasks."""
    with patch("routers.export.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=SAMPLE_TASKS)
        with patch("routers.export.task_labels_store") as mock_tls, \
             patch("routers.export.labels_store") as mock_ls:
            mock_tls.get_labels_for_task.return_value = []
            mock_ls.list_labels.return_value = []
            resp = await client.get("/api/export/tasks?format=csv&status=open")

    assert resp.status_code == 200
    body = resp.text
    lines = body.strip().splitlines()
    # Header + 2 open task rows (closed task excluded)
    assert len(lines) == 3
    assert "Fix login bug" in body
    assert "Add dark mode" in body
    assert "Old completed task" not in body


@pytest.mark.asyncio
async def test_export_tasks_closed_filter(client):
    """status=closed should only export closed tasks."""
    with patch("routers.export.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=SAMPLE_TASKS)
        with patch("routers.export.task_labels_store") as mock_tls, \
             patch("routers.export.labels_store") as mock_ls:
            mock_tls.get_labels_for_task.return_value = []
            mock_ls.list_labels.return_value = []
            resp = await client.get("/api/export/tasks?format=markdown&status=closed")

    assert resp.status_code == 200
    body = resp.text
    assert "# Closed tasks" in body
    assert "Old completed task" in body
    assert "Fix login bug" not in body
    assert "Add dark mode" not in body
    # Closed tasks render with [x]
    assert "- [x] **→003**" in body


# ---------------------------------------------------------------------------
# Timeline export
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_export_timeline_respects_days(client):
    """timeline export should only include events within the requested window."""
    events = [
        {"timestamp": _now_iso(0), "event": "task.added", "detail": "→100 Recent"},
        {"timestamp": _now_iso(2), "event": "task.added", "detail": "→099 Two days ago"},
        {"timestamp": _now_iso(20), "event": "task.added", "detail": "→050 Way old"},
    ]
    with patch("routers.export.ostk") as mock_ostk:
        mock_ostk.get_history = AsyncMock(return_value=events)
        resp = await client.get("/api/export/timeline?format=markdown&days=7")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/markdown")
    cd = resp.headers.get("content-disposition", "")
    assert "timeline-7d" in cd

    body = resp.text
    assert "# Activity timeline (last 7 days)" in body
    assert "→100 Recent" in body
    assert "→099 Two days ago" in body
    # Outside the window
    assert "→050 Way old" not in body


# ---------------------------------------------------------------------------
# Labels export
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_export_labels_returns_all(client):
    """labels export should list every label with its task count."""
    fake_labels = [
        {"id": "l1", "name": "Bug", "color": "#ef4444"},
        {"id": "l2", "name": "Docs", "color": "#3b82f6"},
        {"id": "l3", "name": "Empty", "color": "#22c55e"},
    ]
    fake_assignments = {
        "→001": ["l1"],
        "→002": ["l1", "l2"],
    }
    with patch("routers.export.labels_store") as mock_ls, \
         patch("routers.export.task_labels_store") as mock_tls:
        mock_ls.list_labels.return_value = fake_labels
        mock_tls.get_all_assignments.return_value = fake_assignments

        # CSV
        resp_csv = await client.get("/api/export/labels?format=csv")
        # Markdown
        resp_md = await client.get("/api/export/labels?format=markdown")

    assert resp_csv.status_code == 200
    assert resp_csv.headers["content-type"].startswith("text/csv")
    csv_body = resp_csv.text
    csv_lines = csv_body.strip().splitlines()
    assert csv_lines[0] == "id,name,color,task_count"
    # Header + 3 labels
    assert len(csv_lines) == 4
    assert "Bug" in csv_body
    assert "Docs" in csv_body
    assert "Empty" in csv_body
    # Task counts: Bug=2, Docs=1, Empty=0
    assert ",2" in csv_lines[1]
    assert ",1" in csv_lines[2]
    assert ",0" in csv_lines[3]

    assert resp_md.status_code == 200
    md_body = resp_md.text
    assert "# Labels" in md_body
    assert "**Bug** (2 tasks)" in md_body
    assert "**Docs** (1 task)" in md_body
    assert "**Empty** (0 tasks)" in md_body


# ---------------------------------------------------------------------------
# Errors / edge cases
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_export_invalid_format_returns_400(client):
    """An unknown format should return a 400 with a clear error."""
    resp = await client.get("/api/export/tasks?format=pdf&status=open")
    assert resp.status_code == 400
    assert "format must be" in resp.json()["detail"]

    resp2 = await client.get("/api/export/timeline?format=csv&days=7")
    assert resp2.status_code == 400

    resp3 = await client.get("/api/export/labels?format=xml")
    assert resp3.status_code == 400


@pytest.mark.asyncio
async def test_export_tasks_empty_dataset(client):
    """An empty task list should still produce a valid file (no crash)."""
    with patch("routers.export.ostk") as mock_ostk:
        mock_ostk.list_tasks = AsyncMock(return_value=[])
        with patch("routers.export.task_labels_store") as mock_tls, \
             patch("routers.export.labels_store") as mock_ls:
            mock_tls.get_labels_for_task.return_value = []
            mock_ls.list_labels.return_value = []
            resp_md = await client.get("/api/export/tasks?format=markdown&status=open")
            resp_csv = await client.get("/api/export/tasks?format=csv&status=open")

    assert resp_md.status_code == 200
    assert "# Open tasks" in resp_md.text
    assert "No tasks to export" in resp_md.text

    assert resp_csv.status_code == 200
    csv_lines = resp_csv.text.strip().splitlines()
    # Just the header
    assert len(csv_lines) == 1
    assert csv_lines[0].startswith("id,title")


# ---------------------------------------------------------------------------
# Usage export & ledger revision reconciliation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_export_usage_csv_and_markdown_reconcile_with_costs(client, tmp_path):
    """Overview /api/costs totals and /api/export/usage CSV/Markdown reconcile 100% at the same ledger_revision."""
    import csv as _csv
    import io as _io
    import json as _json

    audit_file = tmp_path / "audit.jsonl"
    events = [
        {
            "event": "agent.spawned",
            "name": "ledger-builder",
            "model": "claude-opus-4-7",
            "auth_mode": "subscription",
            "input_tokens": 10_000,
            "cache_read_input_tokens": 40_000,
            "cache_creation_input_tokens": 5_000,
            "output_tokens": 3_000,
            "cwd": "/Users/test/claude/torios",
            "timestamp": _now_iso(0),
        },
        {
            "event": "chat.completion",
            "name": "Chat",
            "model": "gpt-5.2",
            "auth_mode": "api_key",
            "input_tokens": 4_000,
            "output_tokens": 1_000,
            "session_id": "sess-api-1",
            "cwd": "/Users/test/claude/pepper-runway",
            "timestamp": _now_iso(0),
        },
    ]
    audit_file.write_text("\n".join(_json.dumps(e) for e in events) + "\n", encoding="utf-8")

    with patch("routers.costs.AUDIT_PATH", audit_file):
        costs_resp = await client.get("/api/costs?period=all&scope=all")
        assert costs_resp.status_code == 200
        costs_data = costs_resp.json()
        rev = costs_data["ledger_revision"]
        expected_total_tokens = (
            costs_data["total_input_tokens_with_cache"] + costs_data["total_output_tokens"]
        )
        assert expected_total_tokens == 63_000

        csv_resp = await client.get(
            f"/api/export/usage?format=csv&period=all&scope=all&as_of_revision={rev}"
        )
        md_resp = await client.get(
            f"/api/export/usage?format=markdown&period=all&scope=all&as_of_revision={rev}"
        )

    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    assert csv_resp.headers.get("x-ledger-revision") == str(rev)

    reader = list(_csv.DictReader(_io.StringIO(csv_resp.text)))
    assert len(reader) == 2
    exported_total_tokens = sum(int(r["total_tokens"]) for r in reader)
    assert exported_total_tokens == expected_total_tokens
    assert all(r["ledger_revision"] == str(rev) for r in reader)
    assert all(r["pricing_version"] == costs_data["pricing_version"] for r in reader)

    assert md_resp.status_code == 200
    assert md_resp.headers["content-type"].startswith("text/markdown")
    md_text = md_resp.text
    assert f"Ledger revision: `{rev}`" in md_text
    assert costs_data["pricing_version"] in md_text
    assert "Included in subscription" in md_text
    assert "Metered API usage" in md_text


@pytest.mark.asyncio
async def test_export_usage_filters_and_invalid_format(client, tmp_path):
    """Usage export applies provider, type, project, and search filters and rejects invalid formats."""
    import csv as _csv
    import io as _io
    import json as _json

    audit_file = tmp_path / "audit.jsonl"
    events = [
        {
            "event": "agent.spawned",
            "name": "claude-worker",
            "model": "claude-sonnet-4-6",
            "auth_mode": "subscription",
            "input_tokens": 2_000,
            "output_tokens": 500,
            "cwd": "/Users/test/claude/torios",
            "timestamp": _now_iso(0),
        },
        {
            "event": "chat.completion",
            "name": "Chat",
            "model": "gpt-5.2",
            "auth_mode": "api_key",
            "input_tokens": 1_000,
            "output_tokens": 200,
            "session_id": "sess-codex-2",
            "cwd": "/Users/test/claude/other-repo",
            "timestamp": _now_iso(0),
        },
    ]
    audit_file.write_text("\n".join(_json.dumps(e) for e in events) + "\n", encoding="utf-8")

    with patch("routers.costs.AUDIT_PATH", audit_file):
        resp = await client.get(
            "/api/export/usage?format=csv&period=all&scope=all&provider=claude&type=agents&search=claude-worker"
        )
        bad = await client.get("/api/export/usage?format=pdf")

    assert bad.status_code == 400
    assert resp.status_code == 200
    rows = list(_csv.DictReader(_io.StringIO(resp.text)))
    assert len(rows) == 1
    assert rows[0]["name"] == "claude-worker"
    assert int(rows[0]["total_tokens"]) == 2_500


@pytest.mark.asyncio
async def test_export_usage_excludes_private_message_content(client, tmp_path, monkeypatch):
    """Step 143: Usage CSV and Markdown exports never leak conversation prompts, responses, or secrets."""
    from routers import costs as costs_router

    fake_home = tmp_path / "home"
    claude_proj = fake_home / ".claude" / "projects" / "priv-proj"
    claude_proj.mkdir(parents=True)
    secret_prompt = "PRIVATE_USER_MESSAGE_DO_NOT_EXPORT_98765"
    secret_reply = "PRIVATE_ASSISTANT_RESPONSE_SECRET_54321"
    secret_key = "sk-" + "ant-private-token-abcdef"

    (claude_proj / "priv-sess.jsonl").write_text(
        json.dumps(
            {
                "timestamp": _now_iso(0),
                "sessionId": "priv-sess-1",
                "cwd": "/Users/test/claude/torios",
                "credential": "login",
                "api_key": secret_key,
                "prompt": secret_prompt,
                "message": {
                    "id": "msg_priv_1",
                    "model": "claude-sonnet-4-6",
                    "content": [{"type": "text", "text": secret_reply}],
                    "usage": {"input_tokens": 120, "output_tokens": 30},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    audit_file = tmp_path / "audit.jsonl"
    audit_file.write_text(
        json.dumps(
            {
                "event": "chat.completion",
                "request_id": "req_priv_audit",
                "model": "gpt-4o",
                "auth_mode": "api_key",
                "prompt": secret_prompt,
                "messages": [{"role": "user", "content": secret_reply}],
                "input_tokens": 50,
                "output_tokens": 10,
                "timestamp": _now_iso(0),
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("YOUROS_ENABLE_EXTERNAL_USAGE_IMPORT", "1")
    monkeypatch.setattr(costs_router.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(costs_router, "CLAUDE_CODE_TRANSCRIPTS_DIR", fake_home / ".claude" / "projects")
    monkeypatch.setattr(costs_router, "AUDIT_PATH", audit_file)
    monkeypatch.setattr(costs_router, "youros_home", lambda: fake_home / ".youros")
    monkeypatch.setattr(costs_router, "_last_external_sync_mono", -1e9)

    await client.get("/api/costs?period=all&scope=all&refresh=true")
    csv_resp = await client.get("/api/export/usage?format=csv&period=all&scope=all")
    md_resp = await client.get("/api/export/usage?format=markdown&period=all&scope=all")

    assert csv_resp.status_code == 200
    assert md_resp.status_code == 200
    for secret in (secret_prompt, secret_reply, secret_key):
        assert secret not in csv_resp.text
        assert secret not in md_resp.text


@pytest.mark.asyncio
async def test_export_usage_filtered_markdown_labels_and_csv_totals_reconcile(client, tmp_path):
    """Step 281: filtered export row totals match displayed filtered sum and Markdown clearly labels filtered vs full-period."""
    import csv as _csv
    import io as _io
    import json as _json

    audit_file = tmp_path / "audit.jsonl"
    events = [
        {
            "event": "agent.spawned",
            "name": "claude-worker",
            "model": "claude-sonnet-4-6",
            "auth_mode": "subscription",
            "input_tokens": 2_000,
            "output_tokens": 500,
            "cwd": "/Users/test/claude/torios",
            "timestamp": _now_iso(0),
        },
        {
            "event": "chat.completion",
            "name": "Codex API Chat",
            "model": "gpt-4o",
            "auth_mode": "api_key",
            "input_tokens": 8_000,
            "output_tokens": 2_000,
            "session_id": "sess-codex-281",
            "cwd": "/Users/test/claude/other-repo",
            "timestamp": _now_iso(0),
        },
    ]
    audit_file.write_text("\n".join(_json.dumps(e) for e in events) + "\n", encoding="utf-8")

    with patch("routers.costs.AUDIT_PATH", audit_file):
        csv_resp = await client.get(
            "/api/export/usage?format=csv&period=all&scope=all&provider=codex"
        )
        md_resp = await client.get(
            "/api/export/usage?format=markdown&period=all&scope=all&provider=codex"
        )

    assert csv_resp.status_code == 200
    assert md_resp.status_code == 200

    rows = list(_csv.DictReader(_io.StringIO(csv_resp.text)))
    assert len(rows) == 1
    assert sum(int(r["total_tokens"]) for r in rows) == 10_000

    md_text = md_resp.text
    assert "Row filters: provider=codex" in md_text
    assert "Exported entries (filtered rows): 1 (10,000 total tokens)" in md_text
    assert "Billing definitions and full-period breakdown" in md_text
    assert "cover the entire selected period and scope (unfiltered)" in md_text
