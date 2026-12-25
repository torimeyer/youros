"""Tests for the Executive Summary backend (portfolio_health + portfolio router).

All hermetic: no real file I/O beyond tmp_path/monkeypatch, no network. The
atlassian client is mocked the way test_atlassian_sync.py mocks it.

The whole feature is vendor-neutral: no source-specific identifiers appear in
the code under test. Tests supply a fake mapping via a temp portfolio.json.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

pytestmark = pytest.mark.enterprise

from services import portfolio_health


# ---------------------------------------------------------------------------
# Config accessor
# ---------------------------------------------------------------------------

def _write_config(tmp_path, monkeypatch, **kwargs) -> None:
    cfg_path = tmp_path / "portfolio.json"
    cfg_path.write_text(json.dumps(kwargs))
    monkeypatch.setattr(portfolio_health, "PORTFOLIO_CONFIG_PATH", cfg_path)


def test_unconfigured_when_no_config_file(tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio_health, "PORTFOLIO_CONFIG_PATH", tmp_path / "portfolio.json")
    cfg = portfolio_health.load_portfolio_config()
    assert cfg == {}
    assert portfolio_health.is_configured(cfg) is False


def test_unconfigured_when_confidence_field_missing(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, board_or_jql="BOARD-1")
    cfg = portfolio_health.load_portfolio_config()
    assert portfolio_health.is_configured(cfg) is False


def test_configured_when_confidence_field_present(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, confidence_field_id="cf_x", board_or_jql="BOARD-1")
    cfg = portfolio_health.load_portfolio_config()
    assert cfg["confidence_field_id"] == "cf_x"
    assert portfolio_health.is_configured(cfg) is True


def test_load_config_tolerates_corrupt_json(tmp_path, monkeypatch):
    cfg_path = tmp_path / "portfolio.json"
    cfg_path.write_text("{ this is not json ")
    monkeypatch.setattr(portfolio_health, "PORTFOLIO_CONFIG_PATH", cfg_path)
    assert portfolio_health.load_portfolio_config() == {}


# ---------------------------------------------------------------------------
# compute_rollup_audit
# ---------------------------------------------------------------------------

def test_audit_flags_all_missing():
    # Initiative with no parent, no KR link, blank description, no ref docs.
    issues = [{
        "key": "INIT-1",
        "summary": "Some initiative",
        "type": "Initiative",
        "description_html": "",
        "parent": None,
    }]
    links = {"INIT-1": {"issuelinks": []}}
    audit = portfolio_health.compute_rollup_audit(issues, links)
    assert len(audit) == 1
    row = audit[0]
    assert row["key"] == "INIT-1"
    a = row["audit"]
    assert a["missing_initiative_parent"] is True
    assert a["missing_kr_link"] is True
    assert a["missing_description"] is True
    assert a["missing_ref_docs"] is True


def test_audit_clean_ticket_flags_nothing():
    issues = [{
        "key": "INIT-2",
        "summary": "Healthy initiative",
        "type": "Initiative",
        "description_html": "A real description with a reference doc: https://docs.example/spec",
        "parent": {"key": "KR-9"},
    }]
    links = {"INIT-2": {"issuelinks": [
        {"type": {"outward": "relates to"}, "outwardIssue": {"key": "KR-9"}}
    ]}}
    audit = portfolio_health.compute_rollup_audit(issues, links)
    a = audit[0]["audit"]
    assert a["missing_initiative_parent"] is False
    assert a["missing_kr_link"] is False
    assert a["missing_description"] is False
    assert a["missing_ref_docs"] is False


# ---------------------------------------------------------------------------
# compute_health
# ---------------------------------------------------------------------------

def test_health_off_track_when_blocked():
    issue = {"key": "T-1", "summary": "x"}
    signals = {"blocked": True, "children_total": 4, "children_done": 1, "due_slipped": False}
    res = portfolio_health.compute_health(issue, signals)
    assert res["health"] == portfolio_health.HEALTH_OFF_TRACK
    assert any("block" in r.lower() for r in res["reasons"])


def test_health_at_risk_when_due_slipped():
    issue = {"key": "T-2", "summary": "x"}
    signals = {"blocked": False, "children_total": 4, "children_done": 3, "due_slipped": True}
    res = portfolio_health.compute_health(issue, signals)
    assert res["health"] == portfolio_health.HEALTH_AT_RISK
    assert any("due" in r.lower() or "slip" in r.lower() for r in res["reasons"])


def test_health_on_track_when_progressing():
    issue = {"key": "T-3", "summary": "x"}
    signals = {"blocked": False, "children_total": 4, "children_done": 4, "due_slipped": False}
    res = portfolio_health.compute_health(issue, signals)
    assert res["health"] == portfolio_health.HEALTH_ON_TRACK
    assert isinstance(res["reasons"], list)


def test_health_enum_always_valid():
    valid = {portfolio_health.HEALTH_ON_TRACK, portfolio_health.HEALTH_AT_RISK, portfolio_health.HEALTH_OFF_TRACK}
    for sig in [
        {"blocked": True},
        {"blocked": False, "children_total": 0, "children_done": 0, "due_slipped": False},
        {"blocked": False, "children_total": 10, "children_done": 0, "due_slipped": False},
    ]:
        res = portfolio_health.compute_health({"key": "K"}, sig)
        assert res["health"] in valid


# ---------------------------------------------------------------------------
# draft_confidence_note
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_draft_confidence_note_shape():
    issue = {"key": "T-9", "summary": "Migrate auth", "description_html": "desc"}
    health = {"health": portfolio_health.HEALTH_AT_RISK, "reasons": ["due date slipped"]}
    fake_text = "Mitigation: rolling out the fix. Help needed: need a reviewer."
    with patch(
        "services.portfolio_health._llm_complete",
        new=AsyncMock(return_value=fake_text),
    ):
        note = await portfolio_health.draft_confidence_note(issue, health)
    assert isinstance(note, str)
    assert "Mitigation" in note


@pytest.mark.asyncio
async def test_draft_confidence_note_fallback_without_llm():
    # When no LLM is available, returns a deterministic templated note (never empty).
    issue = {"key": "T-9", "summary": "Migrate auth"}
    health = {"health": portfolio_health.HEALTH_OFF_TRACK, "reasons": ["blocked by T-5"]}
    with patch("services.portfolio_health._llm_complete", new=AsyncMock(return_value=None)):
        note = await portfolio_health.draft_confidence_note(issue, health)
    assert isinstance(note, str) and note.strip()
    assert "Mitigation" in note


# ---------------------------------------------------------------------------
# atlassian.update_issue_fields (PUT shape)
# ---------------------------------------------------------------------------

def test_update_issue_fields_puts_fields_payload():
    import asyncio
    from services import atlassian

    captured = {}

    async def fake_request_with_refresh(product, fn):
        class FakeResp:
            status_code = 204

            def json(self):
                return {}

        class FakeClient:
            async def put(self, url, **kwargs):
                captured["url"] = url
                captured["json"] = kwargs.get("json")
                return FakeResp()

        resp = await fn(FakeClient(), {}, "https://base", "site")
        return resp, "https://base", "site"

    async def run():
        with patch.object(atlassian, "_request_with_refresh", new=fake_request_with_refresh):
            await atlassian.update_issue_fields("ABC-1", {"customfield_999": "On track"})

    asyncio.run(run())

    assert captured["url"].endswith("/rest/api/3/issue/ABC-1")
    assert captured["json"] == {"fields": {"customfield_999": "On track"}}


# ---------------------------------------------------------------------------
# GET /api/portfolio/health
# ---------------------------------------------------------------------------

def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import portfolio

    app = FastAPI()
    app.include_router(portfolio.router, prefix="/api")
    return TestClient(app)


def test_get_health_unconfigured_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio_health, "PORTFOLIO_CONFIG_PATH", tmp_path / "portfolio.json")
    client = _client()
    resp = client.get("/api/portfolio/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "configured": False,
        "krs": [],
        "audit_findings": [],
        "pending_approvals": [],
    }


def test_get_health_configured_returns_tree(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, confidence_field_id="cf_x", board_or_jql="BOARD-1")

    fake = {
        "configured": True,
        "krs": [{
            "key": "KR-1", "title": "Grow X", "health": "at_risk", "reasons": ["one initiative off track"],
            "initiatives": [{
                "key": "INIT-1", "title": "Do thing", "health": "off_track", "reasons": ["blocked"],
                "audit": {"missing_initiative_parent": False, "missing_kr_link": False,
                          "missing_description": True, "missing_ref_docs": True},
            }],
        }],
        "audit_findings": [{"key": "INIT-1", "finding": "missing_description", "detail": "No description"}],
        "pending_approvals": [{"key": "INIT-1", "title": "Do thing", "draft_value": "off_track",
                               "draft_note": "Mitigation: ...", "why": "blocked"}],
    }
    with patch(
        "routers.portfolio.build_health_report", new=AsyncMock(return_value=fake)
    ):
        client = _client()
        resp = client.get("/api/portfolio/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True
    assert body["krs"][0]["key"] == "KR-1"
    assert body["krs"][0]["initiatives"][0]["audit"]["missing_description"] is True
    assert body["pending_approvals"][0]["draft_value"] == "off_track"


# ---------------------------------------------------------------------------
# POST /api/portfolio/confidence/{key}/approve
# ---------------------------------------------------------------------------

def test_approve_writes_field_and_comment(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, confidence_field_id="cf_x")

    update_mock = AsyncMock()
    comment_mock = AsyncMock(return_value={"id": "10001"})

    with (
        patch("routers.portfolio.atlassian.update_issue_fields", new=update_mock),
        patch("routers.portfolio.atlassian.add_comment", new=comment_mock),
    ):
        client = _client()
        resp = client.post(
            "/api/portfolio/confidence/INIT-1/approve",
            json={"value": "on_track", "note": "Mitigation: shipping", "why": "tests green"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["key"] == "INIT-1"
    assert body["written_value"] == "on_track"
    assert body["comment_id"] == "10001"
    update_mock.assert_awaited_once()
    # The confidence field id from config must be the key written.
    _, kwargs_or_args = update_mock.await_args
    called_args = update_mock.await_args.args
    assert called_args[0] == "INIT-1"
    assert called_args[1] == {"cf_x": "on_track"}
    comment_mock.assert_awaited_once()


def test_approve_unconfigured_is_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio_health, "PORTFOLIO_CONFIG_PATH", tmp_path / "portfolio.json")
    update_mock = AsyncMock()
    with patch("routers.portfolio.atlassian.update_issue_fields", new=update_mock):
        client = _client()
        resp = client.post(
            "/api/portfolio/confidence/INIT-1/approve",
            json={"value": "on_track", "note": "x", "why": "y"},
        )
    # Unconfigured: nothing is written. (Returns ok:false; never calls atlassian.)
    body = resp.json()
    assert body.get("ok") is False
    update_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Weekly job surfaces a briefing action item (not an auto-write)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_weekly_job_surfaces_action_item(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, confidence_field_id="cf_x", board_or_jql="BOARD-1")
    fake_report = {
        "configured": True,
        "krs": [],
        "audit_findings": [],
        "pending_approvals": [
            {"key": "INIT-1", "title": "A", "draft_value": "at_risk", "draft_note": "Mitigation: x", "why": "z"},
            {"key": "INIT-2", "title": "B", "draft_value": "off_track", "draft_note": "Mitigation: y", "why": "w"},
        ],
    }
    with patch(
        "services.portfolio_health.build_health_report", new=AsyncMock(return_value=fake_report)
    ):
        item = await portfolio_health.build_weekly_action_item()
    assert item is not None
    assert item["type"] == "review_confidence_updates"
    assert "2" in item["label"]
    assert item["action_url"] == "/executive-summary"


@pytest.mark.asyncio
async def test_weekly_job_no_item_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio_health, "PORTFOLIO_CONFIG_PATH", tmp_path / "portfolio.json")
    item = await portfolio_health.build_weekly_action_item()
    assert item is None


@pytest.mark.asyncio
async def test_refresh_weekly_merges_into_briefing(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, confidence_field_id="cf_x", board_or_jql="BOARD-1")
    from services import briefing

    state_path = tmp_path / "briefing_state.json"
    monkeypatch.setattr(briefing, "BRIEFING_STATE_PATH", state_path)
    # Seed an existing unrelated item to prove we prepend, not clobber.
    briefing._save_state({"action_items": [{"type": "close_task", "label": "x"}]})

    fake_item = {
        "type": "review_confidence_updates",
        "label": "3 confidence updates awaiting your approval",
        "action_url": "/executive-summary",
        "context": "...",
    }
    with patch(
        "services.portfolio_health.build_weekly_action_item",
        new=AsyncMock(return_value=fake_item),
    ):
        written = await portfolio_health.refresh_weekly_briefing()

    assert written == fake_item
    items = briefing._load_state()["action_items"]
    assert items[0]["type"] == "review_confidence_updates"
    assert any(i["type"] == "close_task" for i in items)


@pytest.mark.asyncio
async def test_refresh_weekly_noop_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(portfolio_health, "PORTFOLIO_CONFIG_PATH", tmp_path / "portfolio.json")
    written = await portfolio_health.refresh_weekly_briefing()
    assert written is None


# ---------------------------------------------------------------------------
# Track 2: Jira parent/description fields, board_or_jql, local goals, config API,
# write-back diff details, and Work-off guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_atlassian_readers_request_and_return_parent_and_description():
    from unittest.mock import MagicMock
    from services import atlassian

    atlassian._response_cache.clear()
    payload = {
        "issues": [
            {
                "key": "PROJ-10",
                "fields": {
                    "summary": "Ship goal rollup",
                    "status": {"name": "In Progress"},
                    "priority": {"name": "High"},
                    "issuetype": {"name": "Initiative"},
                    "updated": "2026-07-01T00:00:00Z",
                    "duedate": "2026-07-20",
                    "parent": {"key": "KR-1"},
                    "description": {
                        "type": "doc",
                        "version": 1,
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [
                                    {"type": "text", "text": "Spec link: https://docs.example/spec"}
                                ],
                            }
                        ],
                    },
                },
            }
        ]
    }
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload

    mock_client = MagicMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.post = AsyncMock(return_value=resp)

    with (
        patch(
            "services.atlassian._get_auth_and_base",
            AsyncMock(return_value=({"auth": MagicMock()}, "https://example.atlassian.net", "example.atlassian.net")),
        ),
        patch("services.atlassian.httpx.AsyncClient", return_value=mock_client),
    ):
        assigned = await atlassian.list_assigned_issues()
        jql_rows = await atlassian.run_jql('project = "PROJ"')

    for call in mock_client.post.call_args_list:
        requested_fields = call.kwargs["json"]["fields"]
        assert "parent" in requested_fields
        assert "description" in requested_fields

    for rows in (assigned, jql_rows):
        assert rows[0]["parent"] == {"key": "KR-1"}
        assert "https://docs.example/spec" in rows[0]["description"]
        audit = portfolio_health.compute_rollup_audit(
            rows, {"PROJ-10": {"issuelinks": [{"outwardIssue": {"key": "KR-1"}}]}}
        )
        assert audit[0]["audit"] == {
            "missing_initiative_parent": False,
            "missing_kr_link": False,
            "missing_description": False,
            "missing_ref_docs": False,
        }


@pytest.mark.asyncio
async def test_build_health_report_expands_bare_project_key_and_includes_diff_details(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        confidence_field_id="customfield_10001",
        board_or_jql="PROJ",
    )
    fake_issues = [
        {
            "key": "PROJ-1",
            "summary": "Core rollout",
            "url": "https://acme.atlassian.net/browse/PROJ-1",
            "parent": {"key": "KR-1"},
            "description": "See https://docs.example/spec",
            "customfield_10001": {"value": "On track"},
        }
    ]
    run_jql_mock = AsyncMock(return_value=fake_issues)
    assigned_mock = AsyncMock(return_value=[])

    with (
        patch("services.atlassian.run_jql", new=run_jql_mock),
        patch("services.atlassian.list_assigned_issues", new=assigned_mock),
        patch("services.atlassian.list_blocked_issues", new=AsyncMock(return_value=[{"key": "PROJ-1"}])),
        patch(
            "services.atlassian.get_issue_links",
            new=AsyncMock(return_value={"issuelinks": [{"outwardIssue": {"key": "KR-1"}}]}),
        ),
        patch("services.portfolio_health._llm_complete", new=AsyncMock(return_value=None)),
    ):
        report = await portfolio_health.build_health_report()

    run_jql_mock.assert_awaited_once()
    assert run_jql_mock.await_args.args[0] == 'project = "PROJ" AND statusCategory != Done'
    assigned_mock.assert_not_called()

    assert report["configured"] is True
    assert len(report["pending_approvals"]) == 1
    pending = report["pending_approvals"][0]
    assert pending["key"] == "PROJ-1"
    assert pending["current_value"] == "On track"
    assert pending["confidence_field_id"] == "customfield_10001"
    assert pending["jira_site"] == "acme.atlassian.net"


@pytest.mark.asyncio
async def test_build_health_report_passes_full_jql_to_run_jql(tmp_path, monkeypatch):
    custom_jql = 'project = "PROJ" AND labels = Q1 ORDER BY updated DESC'
    _write_config(
        tmp_path,
        monkeypatch,
        confidence_field_id="customfield_10001",
        board_or_jql=custom_jql,
    )
    run_jql_mock = AsyncMock(return_value=[])

    with (
        patch("services.atlassian.run_jql", new=run_jql_mock),
        patch("services.atlassian.list_blocked_issues", new=AsyncMock(return_value=[])),
    ):
        report = await portfolio_health.build_health_report()

    run_jql_mock.assert_awaited_once()
    assert run_jql_mock.await_args.args[0] == custom_jql
    assert report["configured"] is True


@pytest.mark.asyncio
async def test_local_source_mode_configured_without_jira(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, source_mode="local")
    cfg = portfolio_health.load_portfolio_config()
    assert portfolio_health.is_configured(cfg) is True

    fake_tasks = [
        {"id": "101", "title": "Ship Work mode toggle", "status": "open", "description": "Update Settings card"},
        {"id": "102", "title": "Blocked migration", "status": "open", "depends_on": ["101"], "description": "Spec"},
    ]
    fake_projects = [{"name": "core-platform", "pillar": "Reliability"}]
    assigned_mock = AsyncMock()
    run_jql_mock = AsyncMock()

    with (
        patch("services.portfolio_health._load_local_tasks", new=AsyncMock(return_value=fake_tasks)),
        patch("services.portfolio_health._load_local_projects", new=AsyncMock(return_value=fake_projects)),
        patch("services.portfolio_health._load_local_task_pillars", return_value={"101": "Reliability", "102": "Reliability"}),
        patch("services.atlassian.list_assigned_issues", new=assigned_mock),
        patch("services.atlassian.run_jql", new=run_jql_mock),
    ):
        report = await portfolio_health.build_health_report()

    assigned_mock.assert_not_called()
    run_jql_mock.assert_not_called()
    assert report["configured"] is True
    assert report["pending_approvals"] == []
    assert len(report["krs"]) >= 1
    rel_kr = next(k for k in report["krs"] if k["title"] == "Reliability")
    assert rel_kr["health"] == portfolio_health.HEALTH_OFF_TRACK
    init_keys = {i["key"] for i in rel_kr["initiatives"]}
    assert {"101", "102", "core-platform"}.issubset(init_keys)


def test_put_portfolio_config_preserves_kr_page_id_and_validates_jira_mode(tmp_path, monkeypatch):
    _write_config(
        tmp_path,
        monkeypatch,
        kr_page_id="KR-900",
        mitigation_field_id="customfield_20002",
    )
    client = _client()

    # Jira mode without confidence_field_id is rejected with 400.
    bad = client.put(
        "/api/portfolio/config",
        json={"source_mode": "jira", "board_or_jql": "PROJ", "confidence_field_id": "   "},
    )
    assert bad.status_code == 400

    # Valid Jira setup saves and preserves kr_page_id + mitigation_field_id.
    ok_resp = client.put(
        "/api/portfolio/config",
        json={
            "source_mode": "jira",
            "board_or_jql": "PROJ",
            "confidence_field_id": "customfield_10001",
        },
    )
    assert ok_resp.status_code == 200
    saved = portfolio_health.load_portfolio_config()
    assert saved["source_mode"] == "jira"
    assert saved["board_or_jql"] == "PROJ"
    assert saved["confidence_field_id"] == "customfield_10001"
    assert saved["kr_page_id"] == "KR-900"
    assert saved["mitigation_field_id"] == "customfield_20002"

    get_resp = client.get("/api/portfolio/config")
    assert get_resp.status_code == 200
    assert get_resp.json()["configured"] is True
    assert get_resp.json()["kr_page_id"] == "KR-900"

    # Local mode does not require confidence_field_id.
    local_resp = client.put(
        "/api/portfolio/config",
        json={"source_mode": "local"},
    )
    assert local_resp.status_code == 200
    assert local_resp.json()["configured"] is True
    assert local_resp.json()["source_mode"] == "local"


def test_approve_rejected_when_work_mode_disabled(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, confidence_field_id="cf_x")
    monkeypatch.setenv("YOUROS_ENTERPRISE_ENABLED", "0")
    update_mock = AsyncMock()

    with patch("routers.portfolio.atlassian.update_issue_fields", new=update_mock):
        client = _client()
        resp = client.post(
            "/api/portfolio/confidence/INIT-1/approve",
            json={"value": "on_track", "note": "x", "why": "y"},
        )

    assert resp.status_code == 404
    update_mock.assert_not_called()


@pytest.mark.asyncio
async def test_weekly_briefing_and_briefing_router_hide_confidence_updates_when_work_off(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, confidence_field_id="cf_x")
    monkeypatch.setenv("YOUROS_ENTERPRISE_ENABLED", "0")

    from services import briefing as briefing_svc
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import briefing as briefing_router

    state_path = tmp_path / "briefing_state.json"
    monkeypatch.setattr(briefing_svc, "BRIEFING_STATE_PATH", state_path)
    briefing_svc._save_state({
        "action_items": [
            {"type": "review_confidence_updates", "label": "2 confidence updates awaiting your approval", "action_url": "/executive-summary"},
            {"type": "close_task", "label": "Close finished task", "action_url": "/tasks"},
        ]
    })

    # refresh_weekly_briefing must skip writing while Work mode is disabled.
    written = await portfolio_health.refresh_weekly_briefing()
    assert written is None

    # GET /api/briefing must filter out review_confidence_updates while Work mode is disabled.
    app = FastAPI()
    app.include_router(briefing_router.router, prefix="/api")
    with (
        patch("routers.briefing.should_show_briefing", return_value=True),
        patch("routers.briefing.get_cached_briefing", return_value="Good morning."),
        patch("routers.briefing.get_cached_action_items", return_value=briefing_svc._load_state()["action_items"]),
        patch("routers.briefing._maybe_regenerate_if_changed", new=AsyncMock()),
    ):
        resp = TestClient(app).get("/api/briefing")

    assert resp.status_code == 200
    items = resp.json()["action_items"]
    assert [i["type"] for i in items] == ["close_task"]
