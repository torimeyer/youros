from unittest.mock import AsyncMock
import pytest
from services.live_task_plan import plan_path, read_plan
from routers.chat import _TerminalTrackingWS


@pytest.mark.asyncio
async def test_stream_updates_and_restores_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    ws = _TerminalTrackingWS(AsyncMock(), tab_id="../tab")
    for token in ("# Task: Audit\n## First\n- [/] 1. Re", "ad (~2m)\n- [ ] 2. Test (~3m)\n"):
        await ws.send_json({"type": "token", "data": token})
    path = plan_path("chat", "../tab")
    assert path.is_relative_to(tmp_path) and path.name == "task.md"
    assert "0 of 2" in path.read_text()
    assert read_plan("chat", "../tab")["todos"][0]["group"] == "First"
    await ws.send_json({"type": "token", "data": "- [x] 1. Read (~2m)\n- [/] 2. Test (~3m)"})
    await ws.send_json({"type": "done"})
    assert "1 of 2" in path.read_text() and "~3m remaining" in path.read_text()
    assert read_plan("chat", "../tab")["todos"][1]["status"] == "in_progress"
    assert not read_plan("agent", "../tab")["todos"]
    assert not read_plan("chat", "tab")["todos"]


@pytest.mark.asyncio
async def test_provider_tasks_and_interruption(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    ws = _TerminalTrackingWS(AsyncMock(), tab_id="a")
    await ws.send_json({"type": "todo-list", "todos": [{"content": "Test (~1m)", "status": "in_progress"}]})
    await ws.send_json({"type": "error"})
    assert read_plan("chat", "a")["todos"][0]["subject"] == "Test"
    assert "[x]" not in plan_path("chat", "a").read_text()


@pytest.mark.asyncio
async def test_codex_progress_events(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from services import codex_provider as cx
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    ws = _TerminalTrackingWS(AsyncMock(), tab_id="codex")
    monkeypatch.setattr(cx, "_send", AsyncMock())
    monkeypatch.setattr(cx, "_next", AsyncMock(side_effect=[
        {"method": "turn/plan/updated", "params": {"plan": [
            {"step": "Inspect (~1m)", "status": "completed"},
            {"step": "Check (~3m)", "status": "inProgress"}]}},
        {"method": "item/agentMessage/delta", "params": {"delta": "Working"}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ]))
    await cx._ask(SimpleNamespace(state={"thread": "abc"}), SimpleNamespace(pictures=[], text="hi"), ws)
    assert [t["status"] for t in read_plan("chat", "codex")["todos"]] == ["completed", "in_progress"]


def test_agent_plan_and_chat_endpoint(tmp_path, monkeypatch):
    from services.live_task_plan import agent_instruction
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers.chat import router
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    path = plan_path("agent", "worker")
    assert str(path) in agent_instruction("worker")
    path.write_text("# Task: Ship\n## Verify\n- [x] 1. Test (~1m)\n")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/api/task-plan/agent?key=worker").json()["todos"][0]["group"] == "Verify"
        assert not client.get("/api/task-plan/chat?key=worker").json()["todos"]
        assert client.get("/api/task-plan/other?key=worker").status_code == 422


def test_followup_and_fresh_task(tmp_path, monkeypatch):
    from services.live_task_plan import TaskStream
    monkeypatch.setenv('YOUROS_HOME', str(tmp_path))
    def turn(lines):
        return TaskStream('same').consume({'type':'token','data':lines+'\n'})
    turn('# Task: Review\n- [ ] 1. Read (~1m)\n- [x] 2. Save (~1m)')
    assert turn('- [x] 1. Read (~1m)')['todos'][0]['status']=='completed'
    assert not turn('- [x] 1. Unrelated (~1m)')
    assert len(turn('# Task: Review\n- [ ] 1. Start again (~1m)')['todos'])==1


@pytest.mark.asyncio
async def test_failed_respawn_preserves_original_checklist_in_recent(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from fastapi import HTTPException
    import routers.agents as agents_mod
    from models.schemas import AgentSpawn

    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    saved_meta = dict(agents_mod.agent_metadata)
    saved_active = dict(agents_mod.active_agents)
    name = "respawn-plan-worker"
    original_key = f"{name}:run-1"
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        plan_file = plan_path("agent", original_key)
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        plan_file.write_text(
            "# Task: First Run\n## Audit\n- [x] 1. Inspect logs (~1m)\n- [/] 2. Verify fix (~2m)\n",
            encoding="utf-8",
        )
        agents_mod.agent_metadata[name] = {
            "status": "failed",
            "source": "claude-code",
            "model": "sonnet",
            "budget": "2.0",
            "spawned_at": now_iso,
            "last_heartbeat_at": now_iso,
            "plan_key": original_key,
            "prompt": "Finish the audit",
        }
        monkeypatch.setattr(agents_mod, "_save_agent_state_async", AsyncMock())
        # Enrich pipeline and summary=1 projection must preserve plan_key.
        enriched = agents_mod._run_enrich_pipeline(
            [{"name": name, "status": "failed", "source": "claude-code", "spawned_at": now_iso}],
            deleted_names=set(),
            now_for_sweep=datetime.now(timezone.utc),
            user_spawned_filter=None,
            filter_status=None,
            filter_source=None,
            limit=None,
        )
        assert enriched[0].get("plan_key") == original_key

        # Now simulate a failed respawn (missing binary during recovery).
        async def _boom(*_a, **_kw):
            raise FileNotFoundError("claude-missing-binary")

        monkeypatch.setattr("asyncio.create_subprocess_exec", _boom)
        monkeypatch.setattr(agents_mod, "CLAUDE_BIN", "/nonexistent/claude-missing-binary")
        monkeypatch.setattr("services.cli_paths.resolve_cli_binary", lambda *_a, **_kw: None)
        with pytest.raises(HTTPException) as exc_info:
            await agents_mod.recover_agent(name)
        assert exc_info.value.status_code == 500

        # Original plan_key and checklist in Recent must remain intact and readable.
        assert agents_mod.agent_metadata[name]["status"] == "failed"
        assert agents_mod.agent_metadata[name]["plan_key"] == original_key
        restored = read_plan("agent", agents_mod.agent_metadata[name]["plan_key"])
        assert restored["title"] == "First Run"
        assert [t["subject"] for t in restored["todos"]] == ["Inspect logs", "Verify fix"]
        assert [t["status"] for t in restored["todos"]] == ["completed", "in_progress"]
    finally:
        agents_mod.agent_metadata.clear()
        agents_mod.agent_metadata.update(saved_meta)
        agents_mod.active_agents.clear()
        agents_mod.active_agents.update(saved_active)


@pytest.mark.asyncio
async def test_handoff_passes_unfinished_checklist_steps_to_successor(tmp_path, monkeypatch):
    import subprocess
    import routers.agents as agents_mod
    from services import ostk_handoff
    from services.runtime_provider import SpawnResult

    import os
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path / "home"))
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# Test\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    wt = tmp_path / "wt"
    subprocess.run(["git", "worktree", "add", "-b", "feat/handoff-plan", str(wt)], cwd=repo, check=True, capture_output=True)

    source_name = "claude-worker-1"
    source_plan_key = f"{source_name}:run-abc"
    p = plan_path("agent", source_plan_key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "# Task: Handoff Audit\n"
        "- [x] 1. Finished initial scan (~1m)\n"
        "- [/] 2. Patch duplicate reply handler (~2m)\n"
        "- [ ] 3. Run browser verification (~2m)\n",
        encoding="utf-8",
    )

    saved_meta = dict(agents_mod.agent_metadata)
    captured_prompts: list[str] = []

    async def _fake_spawn(self, req):
        captured_prompts.append(req.prompt)
        return SpawnResult(
            name=req.name,
            pid=42424,
            status="running",
            worktree_path=str(wt),
            transcript_path=str(tmp_path / "gemini.jsonl"),
            branch_name="feat/handoff-plan",
            base_sha=base_sha,
            repo_path=str(repo),
        )

    try:
        agents_mod.agent_metadata[source_name] = {
            "status": "completed",
            "source": "claude-code",
            "model": "claude-sonnet-4-5",
            "worktree_path": str(wt),
            "worktree_branch": "feat/handoff-plan",
            "repo_path": str(repo),
            "base_sha": base_sha,
            "plan_key": source_plan_key,
            "prompt": "Original task prompt",
        }
        monkeypatch.setattr(agents_mod, "_save_agent_state_async", AsyncMock())
        monkeypatch.setattr("services.gemini_cli_provider.GeminiCliRuntimeProvider.spawn_subagent", _fake_spawn)
        monkeypatch.setattr(ostk_handoff, "_run_ostk_handoff", lambda *_a, **_kw: {"ran": False})
        monkeypatch.setattr(ostk_handoff, "_run_ostk_work_activate", lambda *_a, **_kw: {"ran": False})

        res = await ostk_handoff.execute_runtime_handoff(
            agent_name=source_name,
            target_runtime="gemini",
            transition_note="Continue remaining steps",
        )
        assert res["from_agent"] == source_name
        assert len(captured_prompts) == 1
        prompt = captured_prompts[0]
        assert "Unfinished checklist from the previous run:" in prompt
        assert "- Patch duplicate reply handler" in prompt
        assert "- Run browser verification" in prompt
        assert "Finished initial scan" not in prompt
    finally:
        agents_mod.agent_metadata.clear()
        agents_mod.agent_metadata.update(saved_meta)


@pytest.mark.asyncio
async def test_step_headings_count_too(tmp_path, monkeypatch):
    """A phone said 0 of 7 because only checkbox lines were counted."""
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    ws = _TerminalTrackingWS(AsyncMock(), tab_id="t")
    steps = "".join(f"- [ ] {n}. Step number {n} (~1m)\n" for n in range(1, 8))
    await ws.send_json({"type": "token", "data": "# Task: TestFlight\n" + steps})
    await ws.send_json({"type": "token", "data": "**Plan: Step 5 of 7 (57% done, ~5m for archive).** Building.\n"})
    assert [t["status"] for t in read_plan("chat", "t")["todos"]] == ["completed"] * 4 + ["in_progress"] + ["pending"] * 2

    # A later message, with no title, carries on from the saved list.
    later = _TerminalTrackingWS(AsyncMock(), tab_id="t")
    await later.send_json({"type": "token", "data": "**Plan: Step 7 of 7 (86% done).**\n"})
    assert [t["status"] for t in read_plan("chat", "t")["todos"]] == ["completed"] * 6 + ["in_progress"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "Step 2 of 3 is where people get stuck.\n",
    "Plan: Step 9 of 7\n",
    "```\nPlan: Step 5 of 7\n```\n",
    "Step 4 of 7 is the tricky one.\n",
])
async def test_other_mentions_of_steps_change_nothing(tmp_path, monkeypatch, text):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    ws = _TerminalTrackingWS(AsyncMock(), tab_id="t")
    steps = "".join(f"- [ ] {n}. Step number {n} (~1m)\n" for n in range(1, 8))
    await ws.send_json({"type": "token", "data": "# Task: TestFlight\n" + steps + text})
    assert {t["status"] for t in read_plan("chat", "t")["todos"]} == {"pending"}


@pytest.mark.asyncio
async def test_a_finished_last_step_stays_finished(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    ws = _TerminalTrackingWS(AsyncMock(), tab_id="t")
    done = "".join(f"- [x] {n}. Step number {n} (~1m)\n" for n in range(1, 8))
    await ws.send_json({"type": "token", "data": "# Task: TestFlight\n" + done + "**Plan: Step 7 of 7 (100% done).**\n"})
    assert {t["status"] for t in read_plan("chat", "t")["todos"]} == {"completed"}


def test_extend_saved_plan_without_absorbing_reply(tmp_path, monkeypatch):
    from services.live_task_plan import TaskStream
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    TaskStream("x").consume({"type":"token", "data":"# Task: Fix\n- [x] 1. First (~1m)\n"})
    stream = TaskStream("x")
    stream.consume({"type":"token", "data":"- [ ] 2. Second (~"})
    stream.consume({"type":"token", "data":"2m)Reply prose.\n"})
    TaskStream("x").consume({"type":"token", "data":"- [ ] 3. Unrelated\n"})
    rows = read_plan("chat","x")["todos"]
    assert [r["subject"] for r in rows] == ["First","Second"]
    assert rows[0]["status"] == "completed"


def test_unrelated_numbered_list_with_estimates_does_not_overwrite_saved_plan(tmp_path, monkeypatch):
    """SHOULD 13: Unrelated numbered lists with time estimates must not clobber saved plans."""
    from services.live_task_plan import TaskStream
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))

    # Save an initial 1-step plan.
    TaskStream("p").consume({"type": "token", "data": "# Task: Ship Fix\n- [x] 1. First step (~1m)\n"})

    # A fresh stream emits an unrelated numbered list with (~2m) estimates.
    unrelated = TaskStream("p")
    res = unrelated.consume({
        "type": "token",
        "data": "- [ ] 1. Buy coffee (~2m)\n- [ ] 2. Walk the dog (~3m)\n",
    })
    assert res is None
    rows = read_plan("chat", "p")["todos"]
    assert [r["subject"] for r in rows] == ["First step"]
    assert rows[0]["status"] == "completed"

    # Even if a resumed stream legitimately extends step 2, a later unrelated step 1
    # must NOT overwrite the saved step 1 row.
    resumed = TaskStream("p")
    resumed.consume({
        "type": "token",
        "data": "- [ ] 2. Second step (~2m)\n- [ ] 1. Completely unrelated (~1m)\n",
    })
    rows2 = read_plan("chat", "p")["todos"]
    assert [r["subject"] for r in rows2] == ["First step", "Second step"]
    assert rows2[0]["status"] == "completed"


@pytest.mark.asyncio
async def test_concurrent_multi_ai_tokens_never_splice_into_plan_title(tmp_path, monkeypatch):
    """Parallel group-chat bubbles must not splice a second model's usage-limit text mid-title."""
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    ws = _TerminalTrackingWS(AsyncMock(), tab_id="multi-tab", reply_id="rep-1")
    await ws.send_json({"type": "multi_ai_turn_start", "data": {"model": "claude"}})
    await ws.send_json({"type": "multi_ai_turn_start", "data": {"model": "codex"}})

    await ws.send_json({
        "type": "token",
        "model": "codex",
        "data": "# Task: Festival vs. yourOS competitive deep",
    })
    await ws.send_json({
        "type": "token",
        "model": "claude",
        "data": "You've hit your 5-hour limit · resets 4:10pm (America/Chicago)",
    })
    await ws.send_json({
        "type": "token",
        "model": "codex",
        "data": " dive\n\n- [ ] 1. Review Festival's README (~2m)\n",
    })
    await ws.send_json({"type": "done"})

    saved = read_plan("chat", "multi-tab")
    assert saved["title"] == "Festival vs. yourOS competitive deep dive"
    assert "hit your 5-hour limit" not in saved["title"]
    assert [t["subject"] for t in saved["todos"]] == ["Review Festival's README"]


