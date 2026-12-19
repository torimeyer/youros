import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# --- Shared AI mock for /onboarding/intent tests ---
# autouse: dream tests override this with their own patch() inside each test body.

@pytest.fixture(autouse=True)
def _mock_intent_ai_client(monkeypatch):
    """Patch get_ai_client so intent tests get realistic pack echoes without real API calls.

    Dream tests use 'with patch(...)' inside the test body, which overrides this fixture
    for the duration of that test. So dream assertions are unaffected.
    """
    import re
    from routers.onboarding import _INTENT_PACKS

    class _Block:
        def __init__(self, text): self.text = text

    class _Resp:
        def __init__(self, items): self.content = [_Block(json.dumps({"items": items}))]

    async def _create(*, model, max_tokens, system, messages, **kwargs):
        user_msg = messages[-1]["content"] if messages else ""
        m = re.search(r"User intent: (\w+)", user_msg)
        intent = m.group(1) if m else "general"
        pack_spec = _INTENT_PACKS.get(intent, _INTENT_PACKS.get("general", []))
        items = [{"id": s["id"], "default_selected": s["default_selected"]} for s in pack_spec]
        return _Resp(items)

    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(side_effect=_create)
    monkeypatch.setattr("routers.onboarding.get_ai_client", AsyncMock(return_value=mock_client))


# --- POST /api/onboarding/intent ---

@pytest.mark.asyncio
async def test_intent_writing_returns_writing_starter_pack(client):
    """Writing intent returns writer agent templates."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "writing"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-writer-blog-post" in ids
    assert "builtin-writer-proofreader" in ids
    # Default-selected items are correctly flagged
    defaults = [item for item in pack if item["default_selected"]]
    assert len(defaults) > 0
    # Each item has the required fields
    for item in pack:
        assert item["kind"] == "agent"
        assert item["name"]
        assert item["description"]


@pytest.mark.asyncio
async def test_intent_coding_returns_coding_starter_pack(client):
    """Coding intent returns engineering agent templates."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "coding"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    ids = [item["id"] for item in pack]
    assert "builtin-builder" in ids
    assert "builtin-diagnose" in ids
    assert "builtin-eng-write-tests" in ids
    # Builder and Diagnose should be default-selected
    by_id = {item["id"]: item for item in pack}
    assert by_id["builtin-builder"]["default_selected"] is True
    assert by_id["builtin-diagnose"]["default_selected"] is True


@pytest.mark.asyncio
async def test_intent_work_role_includes_role_in_request(client):
    """work_role intent with a role string still returns a valid pack."""
    resp = await client.post("/api/onboarding/intent", json={
        "intent": "work_role",
        "role": "Product manager",
    })
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-pm-prd" in ids


@pytest.mark.asyncio
async def test_intent_sales_returns_sales_starter_pack(client):
    """Sales intent returns sales agent templates, not PM templates."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "sales"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-sales-prospect-research" in ids
    assert "builtin-sales-cold-outreach" in ids
    assert "builtin-sales-call-prep" in ids
    by_id = {item["id"]: item for item in pack}
    assert by_id["builtin-sales-prospect-research"]["default_selected"] is True
    assert by_id["builtin-sales-cold-outreach"]["default_selected"] is True
    assert "builtin-pm-prd" not in ids, "Sales intent must not include PM templates"


@pytest.mark.asyncio
async def test_intent_general_returns_universal_starter_pack(client):
    """General intent returns universal templates, not PM templates."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "general"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-builder" in ids
    assert "builtin-research" in ids
    assert "builtin-brainstorm" in ids
    assert "builtin-explain-plain" in ids
    by_id = {item["id"]: item for item in pack}
    assert by_id["builtin-builder"]["default_selected"] is True
    assert "builtin-pm-prd" not in ids, "General intent must not include PM templates"


@pytest.mark.asyncio
async def test_intent_invalid_returns_422(client):
    """An unrecognised intent value should be rejected by Pydantic validation."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "gaming"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_intent_marketing_returns_campaign_brief(client):
    """Marketing intent returns Campaign Brief as the primary agent."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "marketing"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-marketing-campaign-brief" in ids
    by_id = {item["id"]: item for item in pack}
    assert by_id["builtin-marketing-campaign-brief"]["default_selected"] is True


@pytest.mark.asyncio
async def test_intent_founder_returns_investor_update(client):
    """Founder intent returns Investor Update as the primary agent."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "founder"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-founder-investor-update" in ids
    by_id = {item["id"]: item for item in pack}
    assert by_id["builtin-founder-investor-update"]["default_selected"] is True


@pytest.mark.asyncio
async def test_intent_support_returns_customer_reply(client):
    """Support intent returns Customer Reply as the primary agent."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "support"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-support-customer-reply" in ids
    by_id = {item["id"]: item for item in pack}
    assert by_id["builtin-support-customer-reply"]["default_selected"] is True


@pytest.mark.asyncio
async def test_intent_designer_returns_design_critique(client):
    """Designer intent returns Design Critique as the primary agent."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "designer"})
    assert resp.status_code == 200
    pack = resp.json()["starter_pack"]
    assert len(pack) > 0
    ids = [item["id"] for item in pack]
    assert "builtin-designer-design-critique" in ids
    by_id = {item["id"]: item for item in pack}
    assert by_id["builtin-designer-design-critique"]["default_selected"] is True


@pytest.mark.asyncio
async def test_intent_all_packs_resolve_to_non_empty_list(client):
    """Every intent in the mapping resolves to at least one valid template."""
    all_intents = [
        "writing", "personal", "coding", "research", "work_role",
        "sales", "general", "marketing", "founder", "support", "designer",
    ]
    for intent in all_intents:
        resp = await client.post("/api/onboarding/intent", json={"intent": intent})
        assert resp.status_code == 200, f"intent={intent} returned {resp.status_code}"
        pack = resp.json()["starter_pack"]
        assert len(pack) > 0, f"intent={intent} returned empty starter_pack"


@pytest.mark.asyncio
async def test_intent_no_ai_client_returns_static_pack(client, monkeypatch):
    """No AI backend configured: /intent returns the deterministic pack (200), not
    503. Onboarding's starter-agents step must never require an LLM (->1807)."""
    monkeypatch.setattr("routers.onboarding.get_ai_client", AsyncMock(return_value=None))
    resp = await client.post("/api/onboarding/intent", json={"intent": "coding"})
    assert resp.status_code == 200
    ids = [item["id"] for item in resp.json()["starter_pack"]]
    assert "builtin-builder" in ids


@pytest.mark.asyncio
async def test_intent_llm_exception_returns_static_pack(client, monkeypatch):
    """When the LLM call raises, /intent falls back to the deterministic pack (200),
    not 503 (->1807)."""
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(side_effect=Exception("connection refused"))
    monkeypatch.setattr("routers.onboarding.get_ai_client", AsyncMock(return_value=mock_client))
    resp = await client.post("/api/onboarding/intent", json={"intent": "coding"})
    assert resp.status_code == 200
    ids = [item["id"] for item in resp.json()["starter_pack"]]
    assert "builtin-builder" in ids


@pytest.mark.asyncio
async def test_intent_llm_bad_json_returns_static_pack(client, monkeypatch):
    """When the LLM returns non-JSON text, /intent falls back to the deterministic
    pack (200), not 502 (->1807)."""
    from types import SimpleNamespace
    bad_resp = MagicMock()
    bad_resp.content = [SimpleNamespace(text="not json at all")]
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(return_value=bad_resp)
    monkeypatch.setattr("routers.onboarding.get_ai_client", AsyncMock(return_value=mock_client))
    resp = await client.post("/api/onboarding/intent", json={"intent": "coding"})
    assert resp.status_code == 200
    assert len(resp.json()["starter_pack"]) > 0


@pytest.mark.asyncio
async def test_intent_does_not_call_ai_client(client):
    """/intent is deterministic: it must NOT call the LLM. The personalization
    pass was removed because it made the starter-agents step show 'Loading' for
    up to 6s; the deterministic pack is returned instantly instead."""
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(side_effect=AssertionError("intent() must not call the LLM"))

    with patch("routers.onboarding.get_ai_client", new=AsyncMock(return_value=mock_client)):
        resp = await client.post("/api/onboarding/intent", json={"intent": "coding"})

    assert resp.status_code == 200
    mock_client.messages.create.assert_not_awaited()
    ids = [item["id"] for item in resp.json()["starter_pack"]]
    assert "builtin-builder" in ids
    assert len(ids) > 1  # full deterministic coding pack, not a single LLM-selected item


@pytest.mark.asyncio
async def test_first_runs_writing_returns_three_hints(client):
    resp = await client.get("/api/onboarding/first-runs?intent=writing")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["hints"]) == 3
    for h in data["hints"]:
        assert "label" in h
        assert "seed" in h
        assert h["kind"] in ("chat", "task")


@pytest.mark.asyncio
async def test_first_runs_all_intents_return_three_hints(client):
    for intent in [
        "writing", "personal", "coding", "research", "work_role", "sales", "general",
        "marketing", "founder", "support", "designer",
    ]:
        resp = await client.get(f"/api/onboarding/first-runs?intent={intent}")
        assert resp.status_code == 200
        hints = resp.json()["hints"]
        assert len(hints) == 3, f"{intent} returned {len(hints)} hints (missing from _FIRST_RUNS_HINTS?)"


@pytest.mark.asyncio
async def test_first_runs_marketing_not_writing_fallback(client):
    """marketing intent must return marketing-specific hints, not writing hints."""
    writing_resp = await client.get("/api/onboarding/first-runs?intent=writing")
    writing_labels = [h["label"] for h in writing_resp.json()["hints"]]

    resp = await client.get("/api/onboarding/first-runs?intent=marketing")
    assert resp.status_code == 200
    hints = resp.json()["hints"]
    assert len(hints) == 3
    labels = [h["label"] for h in hints]
    assert labels != writing_labels, f"marketing returned writing fallback: {labels}"
    assert any("campaign" in lbl.lower() or "market" in lbl.lower() for lbl in labels), \
        f"marketing hints not marketing-specific: {labels}"


@pytest.mark.asyncio
async def test_first_runs_founder_not_writing_fallback(client):
    """founder intent must return founder-specific hints, not writing hints."""
    writing_resp = await client.get("/api/onboarding/first-runs?intent=writing")
    writing_labels = [h["label"] for h in writing_resp.json()["hints"]]

    resp = await client.get("/api/onboarding/first-runs?intent=founder")
    assert resp.status_code == 200
    hints = resp.json()["hints"]
    assert len(hints) == 3
    labels = [h["label"] for h in hints]
    assert labels != writing_labels, f"founder returned writing fallback: {labels}"
    assert any("investor" in lbl.lower() or "brief" in lbl.lower() or "pitch" in lbl.lower() or "market" in lbl.lower() for lbl in labels), \
        f"founder hints not founder-specific: {labels}"


@pytest.mark.asyncio
async def test_first_runs_support_not_writing_fallback(client):
    """support intent must return support-specific hints, not writing hints."""
    writing_resp = await client.get("/api/onboarding/first-runs?intent=writing")
    writing_labels = [h["label"] for h in writing_resp.json()["hints"]]

    resp = await client.get("/api/onboarding/first-runs?intent=support")
    assert resp.status_code == 200
    hints = resp.json()["hints"]
    assert len(hints) == 3
    labels = [h["label"] for h in hints]
    assert labels != writing_labels, f"support returned writing fallback: {labels}"
    assert any("customer" in lbl.lower() or "reply" in lbl.lower() or "support" in lbl.lower() or "issue" in lbl.lower() for lbl in labels), \
        f"support hints not support-specific: {labels}"


@pytest.mark.asyncio
async def test_first_runs_designer_not_writing_fallback(client):
    """designer intent must return designer-specific hints, not writing hints."""
    writing_resp = await client.get("/api/onboarding/first-runs?intent=writing")
    writing_labels = [h["label"] for h in writing_resp.json()["hints"]]

    resp = await client.get("/api/onboarding/first-runs?intent=designer")
    assert resp.status_code == 200
    hints = resp.json()["hints"]
    assert len(hints) == 3
    labels = [h["label"] for h in hints]
    assert labels != writing_labels, f"designer returned writing fallback: {labels}"
    assert any("design" in lbl.lower() or "visual" in lbl.lower() or "critiqu" in lbl.lower() for lbl in labels), \
        f"designer hints not designer-specific: {labels}"


@pytest.mark.asyncio
async def test_first_runs_unknown_intent_defaults_to_writing(client):
    resp = await client.get("/api/onboarding/first-runs?intent=unknown_xyz")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["hints"]) == 3


@pytest.mark.asyncio
async def test_first_runs_default_intent_is_writing(client):
    resp = await client.get("/api/onboarding/first-runs")
    assert resp.status_code == 200
    hints = resp.json()["hints"]
    labels = [h["label"] for h in hints]
    assert any("blog" in lbl.lower() or "draft" in lbl.lower() or "headline" in lbl.lower() for lbl in labels)


@pytest.mark.asyncio
async def test_enable_myos_hooks_success(client):
    """enable-myos-hooks runs youros-track.sh and returns enabled:True on success."""
    import os
    from pathlib import Path

    with patch("routers.onboarding.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        resp = await client.post("/api/onboarding/enable-myos-hooks")
    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["method"] == "track"
    script_path = Path(mock_run.call_args[0][0][0])
    assert script_path.name == "youros-track.sh"
    assert script_path.is_file(), f"Referenced hook script does not exist: {script_path}"
    assert os.access(script_path, os.X_OK), f"Referenced hook script is not executable: {script_path}"


@pytest.mark.asyncio
async def test_enable_myos_hooks_scope_everywhere(client):
    """scope=everywhere passes --global to youros-track.sh."""
    with patch("routers.onboarding.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        resp = await client.post("/api/onboarding/enable-myos-hooks", json={"scope": "everywhere"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["method"] == "everywhere"
    args = mock_run.call_args[0][0]
    assert "--global" in args


@pytest.mark.asyncio
async def test_enable_myos_hooks_scope_repo_with_path(client, tmp_path):
    """scope=repo passes the resolved existing directory path to youros-track.sh."""
    repo_dir = tmp_path / "myproject"
    repo_dir.mkdir()
    with patch("routers.onboarding.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        resp = await client.post(
            "/api/onboarding/enable-myos-hooks",
            json={"scope": "repo", "path": str(repo_dir)},
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["method"] == "repo"
    args = mock_run.call_args[0][0]
    assert str(repo_dir.resolve()) in args


@pytest.mark.asyncio
async def test_enable_myos_hooks_scope_repo_rejects_flag_injection(client):
    """scope=repo rejects paths starting with '-' so flags cannot be injected."""
    with patch("routers.onboarding.subprocess.run") as mock_run:
        for bad_path in ("--global", "--remove", "-h"):
            resp = await client.post(
                "/api/onboarding/enable-myos-hooks",
                json={"scope": "repo", "path": bad_path},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["enabled"] is False
            assert data.get("error")
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_enable_myos_hooks_scope_repo_rejects_nonexistent_or_file_path(client, tmp_path):
    """scope=repo rejects paths that do not resolve to an existing directory."""
    regular_file = tmp_path / "not_a_dir.txt"
    regular_file.write_text("hi")
    with patch("routers.onboarding.subprocess.run") as mock_run:
        for bad_path in (str(tmp_path / "missing_dir"), str(regular_file)):
            resp = await client.post(
                "/api/onboarding/enable-myos-hooks",
                json={"scope": "repo", "path": bad_path},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["enabled"] is False
            assert data.get("error")
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_enable_myos_hooks_scope_repo_missing_path(client):
    """scope=repo without path returns enabled:False."""
    resp = await client.post("/api/onboarding/enable-myos-hooks", json={"scope": "repo"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is False
    assert "path" in data["error"]


@pytest.mark.asyncio
async def test_enable_myos_hooks_scope_myos_only(client):
    """scope=myos-only returns success without calling youros-track.sh."""
    with patch("routers.onboarding.subprocess.run") as mock_run:
        resp = await client.post("/api/onboarding/enable-myos-hooks", json={"scope": "myos-only"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["method"] == "myos-only"
    mock_run.assert_not_called()


# --- POST /api/onboarding/intent — starter agents step ---

ALL_VALID_INTENTS = [
    "writing", "personal", "coding", "research", "work_role",
    "sales", "general", "marketing", "founder", "support", "designer",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("intent", ALL_VALID_INTENTS)
async def test_intent_returns_nonempty_pack_for_all_valid_intents(client, intent):
    """Every valid intent returns 200 with at least one starter agent.

    No LLM client is injected — the endpoint must not require one.
    This assertion guards against the demo-blocker where step 6 shows
    'Couldn't load suggestions' because the pack comes back empty.
    """
    resp = await client.post("/api/onboarding/intent", json={"intent": intent})
    assert resp.status_code == 200, f"intent={intent!r} returned {resp.status_code}"
    data = resp.json()
    assert "starter_pack" in data
    assert len(data["starter_pack"]) > 0, f"intent={intent!r} returned empty starter_pack"
    for item in data["starter_pack"]:
        assert item["id"], f"item missing id in intent={intent!r}"
        assert item["name"], f"item missing name in intent={intent!r}"


@pytest.mark.asyncio
async def test_intent_returns_422_for_unknown_intent(client):
    """An unrecognised intent value is rejected with 422, not 500."""
    resp = await client.post("/api/onboarding/intent", json={"intent": "personal_productivity"})
    assert resp.status_code == 422


# --- /onboarding/intent resilience: never hang for a valid intent (->1807) ---

@pytest.mark.asyncio
async def test_intent_falls_back_to_static_pack_on_llm_timeout(client):
    """LLM call times out: fall back to the deterministic pack rather than 504,
    which would strand the starter-agents step on 'Loading...' (->1807)."""
    slow = MagicMock()
    slow.messages.create = AsyncMock(side_effect=asyncio.TimeoutError())
    with patch("routers.onboarding.get_ai_client", new=AsyncMock(return_value=slow)):
        resp = await client.post("/api/onboarding/intent", json={"intent": "coding"})
    assert resp.status_code == 200
    ids = [item["id"] for item in resp.json()["starter_pack"]]
    assert "builtin-builder" in ids
