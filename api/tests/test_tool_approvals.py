"""Tests for the one-time tool approval store and its endpoint (router: tool_approvals)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import tool_approvals as approvals_router
from services import tool_approvals


@pytest.fixture(autouse=True)
def _clear():
    tool_approvals._reset_for_tests()
    yield
    tool_approvals._reset_for_tests()


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(approvals_router.router, prefix="/api")
    return TestClient(app)


def test_consume_requires_approval_and_burns_once():
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is False
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert tool_approvals.approve(aid)
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is True
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is False


def test_consume_rejects_other_tool_or_args():
    aid = tool_approvals.request_approval("send_email", {"to": "a@x.com", "subject": "s", "body": "b"})
    tool_approvals.approve(aid)
    assert tool_approvals.consume(aid, "send_email", {"to": "evil@x.com", "subject": "s", "body": "b"}) is False


def test_expired_approval_is_refused(monkeypatch):
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    tool_approvals.approve(aid)
    real_time = tool_approvals.time.time
    monkeypatch.setattr(tool_approvals.time, "time", lambda: real_time() + tool_approvals.APPROVAL_TTL_SECONDS + 1)
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is False


def test_deny_endpoint_drops_request(client):
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert client.post(f"/api/chat/tool-approvals/{aid}/deny").status_code == 200
    assert client.post(f"/api/chat/tool-approvals/{aid}/approve").status_code == 404


def test_approve_endpoint(client):
    aid = tool_approvals.request_approval("run_command", {"command": "make"})
    assert client.post(f"/api/chat/tool-approvals/{aid}/approve").json()["ok"] is True
    assert tool_approvals.consume(aid, "run_command", {"command": "make"}) is True
