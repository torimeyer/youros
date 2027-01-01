"""Sprint 2 Track 2C regression tests for streaming and chat reliability.

Covers:
  1. Gemini CLI streaming fixes (tab_id forwarding, no silent Claude redirect on
     use_tools=True, WebSocket heartbeat loop, asyncio.to_thread for git in spawn_subagent).
  2. WebSocket /ws/chat cancellation ({"type": "cancel"}), /api/agents/spawn roadmap
     auto-spawn path, /build-spec repo-root docs/draft resolution, Giphy API key env-only
     behavior, and _extract_gif_frames SSRF blocking + size cap.
  3. Claude Code warm-worker full-turn locking and fingerprint hygiene
     (disable_tools, model, effort).
"""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
from pathlib import Path
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import WebSocketDisconnect


# ---------------------------------------------------------------------------
# 1. Gemini CLI streaming & routing fixes
# ---------------------------------------------------------------------------


class TestGeminiRoutingAndTabId:
    @pytest.mark.asyncio
    async def test_call_model_gemini_passes_tab_id(self):
        import routers.chat as chat_router

        ws = AsyncMock()
        mock_stream_gemini = AsyncMock(return_value="hi from gemini")
        mock_agent_anthropic = AsyncMock(return_value="should not run")

        with (
            patch.object(chat_router.chat_service, "stream_gemini", mock_stream_gemini),
            patch.object(chat_router.chat_service, "agent_anthropic", mock_agent_anthropic),
            patch("routers.agents.register_chat_session", new=AsyncMock()),
            patch("routers.agents.complete_chat_session", new=AsyncMock()),
        ):
            result = await chat_router.call_model(
                "gemini",
                [{"role": "user", "content": "hello"}],
                ws,
                use_tools=False,
                tab_id="tab-gem-123",
            )

        assert result == "hi from gemini"
        mock_stream_gemini.assert_awaited_once()
        _, kwargs = mock_stream_gemini.call_args
        assert kwargs.get("tab_id") == "tab-gem-123"
        mock_agent_anthropic.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_call_model_gemini_with_use_tools_routes_to_gemini_not_claude(self):
        import routers.chat as chat_router

        ws = AsyncMock()
        mock_stream_gemini = AsyncMock(return_value="gemini tool turn")
        mock_agent_anthropic = AsyncMock(return_value="claude hijack")

        with (
            patch.object(chat_router.chat_service, "stream_gemini", mock_stream_gemini),
            patch.object(chat_router.chat_service, "agent_anthropic", mock_agent_anthropic),
            patch("routers.agents.register_chat_session", new=AsyncMock()),
            patch("routers.agents.complete_chat_session", new=AsyncMock()),
        ):
            result = await chat_router.call_model(
                "gemini",
                [{"role": "user", "content": "saa check this"}],
                ws,
                use_tools=True,
                tab_id="tab-gem-tools",
            )

        assert result == "gemini tool turn"
        mock_stream_gemini.assert_awaited_once()
        _, kwargs = mock_stream_gemini.call_args
        assert kwargs.get("tab_id") == "tab-gem-tools"
        mock_agent_anthropic.assert_not_awaited()


class TestGeminiCliHeartbeatAndNonBlockingGit:
    @pytest.mark.asyncio
    async def test_gemini_cli_stream_chat_emits_heartbeats_and_cancels_cleanly(self):
        import services.gemini_cli_provider as gcp

        class SlowStdout:
            def __init__(self) -> None:
                self._step = 0

            async def readline(self) -> bytes:
                self._step += 1
                if self._step == 1:
                    await asyncio.sleep(0.08)
                    return (
                        json.dumps({
                            "type": "message",
                            "role": "assistant",
                            "content": "finally awake",
                        })
                        + "\n"
                    ).encode()
                if self._step == 2:
                    return (
                        json.dumps({
                            "type": "result",
                            "status": "success",
                            "stats": {"input_tokens": 5, "output_tokens": 2},
                        })
                        + "\n"
                    ).encode()
                return b""

        class FakeStderr:
            async def read(self) -> bytes:
                return b""

        class FakeProc:
            def __init__(self) -> None:
                self.stdout = SlowStdout()
                self.stderr = FakeStderr()
                self.returncode = 0

            async def wait(self) -> int:
                return 0

            def kill(self) -> None:
                self.returncode = -9

        sent: list[dict[str, Any]] = []

        class FakeWS:
            async def send_json(self, data: dict[str, Any]) -> None:
                sent.append(data)

        ws = FakeWS()
        proc = FakeProc()

        with (
            patch.object(gcp, "_find_gemini_binary", return_value="/usr/local/bin/gemini"),
            patch.object(gcp, "_WS_HEARTBEAT_INTERVAL_S", 0.02),
            patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)),
        ):
            text = await gcp.stream_chat([{"role": "user", "content": "think hard"}], ws)

        assert text == "finally awake"
        heartbeats_at_done = [m for m in sent if m.get("type") == "heartbeat"]
        assert len(heartbeats_at_done) >= 2, (
            f"Expected periodic heartbeat frames during slow Gemini turn, got {sent}"
        )
        # Ensure the heartbeat task was cancelled in finally and stops emitting.
        count_after_return = len(sent)
        await asyncio.sleep(0.06)
        assert len(sent) == count_after_return, (
            "Heartbeat task leaked after stream_chat returned"
        )

    @pytest.mark.asyncio
    async def test_gemini_spawn_subagent_offloads_git_calls_to_thread(self, tmp_path):
        import services.gemini_cli_provider as gcp

        repo_dir = tmp_path / "repo"
        wt_dir = tmp_path / "wt"
        repo_dir.mkdir()
        wt_dir.mkdir()

        git_thread_calls: list[list[str]] = []
        direct_run_calls: list[Any] = []

        real_to_thread = asyncio.to_thread

        async def tracking_to_thread(func, /, *args, **kwargs):
            if func is subprocess.run:
                cmd = list(args[0] if args else kwargs.get("args", []))
                git_thread_calls.append(cmd)
                if "--abbrev-ref" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="agent-branch\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="deadbeef1234\n", stderr="")
            return await real_to_thread(func, *args, **kwargs)

        def fail_direct_run(*args, **kwargs):
            direct_run_calls.append((args, kwargs))
            raise AssertionError(
                f"Synchronous subprocess.run called directly on the event loop: {args}"
            )

        class FakeProc:
            def __init__(self) -> None:
                self.pid = 43210
                self.stdout = None
                self.stderr = None
                self.returncode = 0

            async def wait(self) -> int:
                return 0

        provider = gcp.GeminiCliRuntimeProvider()

        from routers import agents as agents_mod
        from services.spawn_isolation import release_spawn_locks

        try:
            with (
                patch.object(gcp, "_find_gemini_binary", return_value="/usr/local/bin/gemini"),
                patch.object(gcp, "_gemini_signed_in", return_value=True),
                patch("services.spawn_pipeline.resolve_target_repo", return_value=repo_dir),
                patch("services.youros_paths.youros_home", return_value=tmp_path / ".youros"),
                patch("services.gemini_cli_provider.asyncio.to_thread", side_effect=tracking_to_thread),
                patch("subprocess.run", side_effect=fail_direct_run),
                patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=FakeProc())),
                patch("services.event_bus.bus.publish", new=AsyncMock()),
            ):
                # Case 1: reuse_worktree_path exercises both branch and base_sha git calls.
                res1 = await provider.spawn_subagent(
                    name="test-reuse-wt",
                    prompt="do work",
                    extra={"reuse_worktree_path": str(wt_dir), "locks": ["README.md"]},
                )
                assert res1.branch_name == "agent-branch"
                assert res1.base_sha == "deadbeef1234"

                # Case 2: isolation="none" exercises base_sha git call on a disjoint lock path.
                res2 = await provider.spawn_subagent(
                    name="test-no-iso",
                    prompt="do work",
                    isolation="none",
                    extra={"locks": ["CHANGELOG.md"]},
                )
                assert res2.base_sha == "deadbeef1234"
        finally:
            for spawned_name in ("test-reuse-wt", "test-no-iso"):
                agents_mod.active_agents.pop(spawned_name, None)
                release_spawn_locks(spawn_id=spawned_name)

        assert direct_run_calls == []
        assert len(git_thread_calls) == 3, (
            f"Expected 3 git rev-parse calls via asyncio.to_thread, got {len(git_thread_calls)}"
        )


# ---------------------------------------------------------------------------
# 2. WebSocket cancel + roadmap spawn + /build-spec + Giphy + GIF SSRF/size cap
# ---------------------------------------------------------------------------


class TestWebSocketCancelAndShortcuts:
    @pytest.mark.asyncio
    async def test_ws_chat_cancel_stops_active_stream_and_keeps_socket_open(self):
        import routers.chat as chat_router

        turn_started = asyncio.Event()
        turn_cancelled = asyncio.Event()
        second_turn_ran = asyncio.Event()

        async def fake_call_model(
            provider, messages, websocket, label="", use_tools=False, tab_id="",
            claude_tier="", plan_mode=False, **_kwargs,
        ):
            last_text = messages[-1]["content"]
            if "slow" in last_text:
                turn_started.set()
                try:
                    await websocket.send_json({"type": "token", "data": "partial "})
                    await asyncio.sleep(30.0)
                except asyncio.CancelledError:
                    turn_cancelled.set()
                    raise
            else:
                second_turn_ran.set()
                await websocket.send_json({"type": "token", "data": "fresh reply"})
                await websocket.send_json({"type": "done"})
                return "fresh reply"
            return ""

        class AsyncFakeWS:
            def __init__(self) -> None:
                self.inbox: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue()
                self.sent: list[dict[str, Any]] = []

            async def accept(self) -> None:
                pass

            async def receive_json(self) -> dict[str, Any]:
                item = await self.inbox.get()
                if item is None:
                    raise WebSocketDisconnect()
                return item

            async def send_json(self, data: dict[str, Any]) -> None:
                self.sent.append(data)

        ws = AsyncFakeWS()
        await ws.inbox.put({
            "model": "@claude",
            "tab_id": "tab-cancel-1",
            "messages": [{"role": "user", "content": "slow streaming question"}],
        })

        with (
            patch.object(chat_router, "call_model", new=fake_call_model),
            patch("routers.chat._resolve_chat_backend", AsyncMock(return_value="anthropic_api")),
            patch("routers.chat._send_backend_active", AsyncMock()),
            patch("routers.chat._handle_memory_trigger", AsyncMock()),
            patch("routers.chat.build_baseline_context", AsyncMock(return_value="")),
            patch("routers.chat.build_memory_context", AsyncMock(return_value=[])),
            patch("routers.chat.context_provider.build", AsyncMock(return_value="")),
        ):
            ws_task = asyncio.create_task(chat_router.chat_websocket(ws))
            try:
                await asyncio.wait_for(turn_started.wait(), timeout=2.0)
                # Send cancel while the first turn is actively streaming.
                await ws.inbox.put({"type": "cancel", "tab_id": "tab-cancel-1"})
                await asyncio.wait_for(turn_cancelled.wait(), timeout=2.0)

                # Wait briefly for terminal cancel frames to be sent.
                for _ in range(50):
                    if any(m.get("type") == "done" and m.get("cancelled") for m in ws.sent):
                        break
                    await asyncio.sleep(0.01)

                # Connection must remain usable for a follow-up turn.
                await ws.inbox.put({
                    "model": "@claude",
                    "tab_id": "tab-cancel-1",
                    "messages": [{"role": "user", "content": "next question"}],
                })
                await asyncio.wait_for(second_turn_ran.wait(), timeout=2.0)
                await ws.inbox.put(None)
                await asyncio.wait_for(ws_task, timeout=2.0)
            finally:
                if not ws_task.done():
                    ws_task.cancel()
                    try:
                        await ws_task
                    except BaseException:
                        pass

        assert turn_cancelled.is_set(), "Active streaming turn must be cancelled on cancel frame"
        assert second_turn_ran.is_set(), "WebSocket must stay open after cancel for next turn"
        assert not any(m.get("type") == "error" for m in ws.sent), (
            f"User cancel must not emit error frames: {ws.sent}"
        )
        assert any(m.get("type") == "cancelled" for m in ws.sent), (
            f"Expected cancelled frame on user cancel: {ws.sent}"
        )
        assert any(m.get("type") == "done" and m.get("cancelled") is True for m in ws.sent), (
            f"Expected done frame with cancelled=True: {ws.sent}"
        )

    @pytest.mark.asyncio
    async def test_spawn_roadmap_agent_posts_to_api_agents_spawn(self):
        import routers.chat as chat_router

        posted_urls: list[str] = []

        class FakeResp:
            status_code = 200

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url: str, **kwargs):
                posted_urls.append(url)
                return FakeResp()

        with patch.object(chat_router.httpx, "AsyncClient", FakeAsyncClient):
            name = await chat_router._spawn_roadmap_agent()

        assert name is not None and name.startswith("chat-roadmap-build-")
        assert posted_urls == ["/api/agents/spawn"], (
            f"Expected POST to /api/agents/spawn, got {posted_urls}"
        )

    @pytest.mark.asyncio
    async def test_build_spec_slash_finds_repo_root_docs_draft(self, tmp_path, monkeypatch):
        import routers.chat as chat_router

        # Point MYOS_USER_SPECS_DIR to an empty folder so fallback to docs/draft is used.
        empty_user_specs = tmp_path / "empty-user-specs"
        empty_user_specs.mkdir()
        monkeypatch.setenv("MYOS_USER_SPECS_DIR", str(empty_user_specs))

        # Create a temporary draft inside the active project's docs/draft/.
        active_project = tmp_path / "active-project"
        draft_dir = active_project / "docs" / "draft"
        draft_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("OSTK_PROJECT_ROOT", str(active_project))
        slug = "sprint2-track2c-probe-spec"
        draft_file = draft_dir / f"{slug}.md"
        draft_file.write_text("---\ntitle: probe\n---\n\n- [ ] item\n")

        mock_ws = AsyncMock()
        fake_resp = {"task_ids": ["9999"], "claim": {"source": "slash"}}

        try:
            with patch("routers.specs.claim_spec", new=AsyncMock(return_value=fake_resp)) as mock_claim:
                handled = await chat_router._handle_slash_command(
                    f"/build-spec {slug}", mock_ws, tab_id="tab12345"
                )
        finally:
            draft_file.unlink(missing_ok=True)

        assert handled is True
        mock_claim.assert_awaited_once()
        resolved_path = mock_claim.call_args[0][0]
        assert resolved_path == str(draft_file.resolve())

    @pytest.mark.asyncio
    async def test_giphy_has_no_hardcoded_key_and_returns_empty_when_unset(self, monkeypatch):
        import routers.chat as chat_router

        import re
        source_text = Path(chat_router.__file__).read_text(encoding="utf-8")
        assert re.search(r'["\']api_key["\']\s*:\s*["\'][A-Za-z0-9]{16,}["\']', source_text) is None, (
            "Hardcoded Giphy API key must be removed from routers/chat.py"
        )
        assert "GIPHY_API_KEY" in source_text

        monkeypatch.delenv("GIPHY_API_KEY", raising=False)

        with patch.object(chat_router.httpx, "AsyncClient") as mock_client:
            res = await chat_router.search_giphy(q="cats", limit=5)

        assert res == []
        mock_client.assert_not_called()

    def test_extract_gif_frames_blocks_private_loopback_and_link_local_urls(self):
        import routers.chat as chat_router

        blocked_urls = [
            "http://127.0.0.1/secret.gif",
            "http://localhost:8000/internal.gif",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/private.gif",
            "http://[::1]/loopback.gif",
        ]

        with patch.object(chat_router, "_fetch_gif_bytes") as mock_fetch:
            for url in blocked_urls:
                blocks = chat_router._extract_gif_frames(url, max_frames=2)
                assert blocks == [], f"SSRF URL {url} must return [], got {blocks}"
            mock_fetch.assert_not_called()

    def test_extract_gif_frames_caps_download_size(self):
        import httpx

        import routers.chat as chat_router

        class Endless(httpx.SyncByteStream):
            def __init__(self) -> None:
                self.bytes_sent = 0

            def __iter__(self):
                for _ in range(30):
                    self.bytes_sent += 1024 * 1024
                    yield b"A" * (1024 * 1024)

        stream = Endless()
        transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))

        with pytest.raises(ValueError):
            chat_router._fetch_gif_bytes(
                "http://93.184.215.14/huge.gif", "93.184.215.14",
                max_bytes=1024 * 100, transport=transport,
            )
        assert stream.bytes_sent <= 2 * 1024 * 1024, (
            f"Download must stop once size cap is exceeded; sent {stream.bytes_sent} bytes"
        )

        with (
            patch.object(chat_router, "_MAX_GIF_BYTES", 1024 * 100),
            patch.object(
                chat_router,
                "_fetch_gif_bytes",
                side_effect=ValueError("GIF exceeds maximum size"),
            ),
        ):
            blocks = chat_router._extract_gif_frames("http://93.184.215.14/huge.gif", max_frames=2)
        assert blocks == [], f"Oversized GIF must return [], got {blocks}"


# ---------------------------------------------------------------------------
# 3. Claude Code warm-worker locking & fingerprint hygiene
# ---------------------------------------------------------------------------


class _LockedFakeStdin:
    def __init__(self, on_write=None) -> None:
        self.written: list[bytes] = []
        self._on_write = on_write

    def write(self, data: bytes) -> None:
        self.written.append(data)
        if self._on_write:
            self._on_write(data)

    async def drain(self) -> None:
        pass


class _LockedFakeStdout:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    def push(self, lines: list[bytes]) -> None:
        for line in lines:
            self._queue.put_nowait(line)

    async def readline(self) -> bytes:
        return await asyncio.wait_for(self._queue.get(), timeout=5.0)


class _LockedFakeStderr:
    async def read(self) -> bytes:
        return b""


class _LockedFakeWarmProc:
    def __init__(self, on_write=None) -> None:
        self._returncode: Optional[int] = None
        self.stdin = _LockedFakeStdin(on_write=on_write)
        self.stdout = _LockedFakeStdout()
        self.stderr = _LockedFakeStderr()

    @property
    def returncode(self) -> Optional[int]:
        return self._returncode

    def kill(self) -> None:
        self._returncode = -1

    async def wait(self) -> int:
        return self._returncode if self._returncode is not None else 0


def _delta_line(text: str) -> bytes:
    return (
        json.dumps({
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
        })
        + "\n"
    ).encode()


def _result_line(text: str) -> bytes:
    return (
        json.dumps({
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "num_turns": 1,
            "result": text,
            "usage": {"input_tokens": 5, "output_tokens": 5},
        })
        + "\n"
    ).encode()


class _RecordingWS:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.messages.append(data)


def _patch_claude_deps():
    return [
        patch("services.claude_code_provider._find_claude_binary", return_value="/usr/bin/claude"),
        patch("services.claude_code_provider.is_claude_code_available", new=AsyncMock(return_value=True)),
        patch("routers.agents.register_chat_session", new=AsyncMock()),
        patch("routers.agents.complete_chat_session", new=AsyncMock()),
        patch("services.token_metrics.safe_record_chat_turn", return_value=None),
        patch("services.chat_providers._get_boot_context", return_value=""),
        patch("services.chat_providers._log_chat_completion", return_value=None),
        patch("services.chat_providers._extract_chat_topic", return_value="test"),
    ]


class TestClaudeWarmWorkerLockingAndFingerprint:
    @pytest.fixture(autouse=True)
    def _reset_warm_state(self):
        import services.claude_code_provider as ccp

        ccp._warm_procs.clear()
        ccp._warm_proc_locks.clear()
        ccp._warm_proc_fingerprints.clear()
        ccp._known_sessions.clear()
        yield
        for p in list(ccp._warm_procs.values()):
            try:
                p.kill()
            except Exception:
                pass
        ccp._warm_procs.clear()
        ccp._warm_proc_locks.clear()
        ccp._warm_proc_fingerprints.clear()
        ccp._known_sessions.clear()

    @pytest.mark.asyncio
    async def test_warm_proc_lock_serializes_overlapping_turns_same_tab(self):
        import services.claude_code_provider as ccp

        tab_id = "tab-serialize-1"
        events: list[str] = []
        turn1_started = asyncio.Event()
        release_turn1 = asyncio.Event()

        proc = _LockedFakeWarmProc()

        def on_write(raw: bytes) -> None:
            payload = json.loads(raw.decode())
            txt = payload["message"]["content"][0]["text"]
            events.append(f"write:{txt}")
            if txt == "first":
                turn1_started.set()
                proc.stdout.push([_delta_line("reply-1-part1")])
                asyncio.get_event_loop().create_task(_finish_turn1())
            elif txt == "second":
                proc.stdout.push([_delta_line("reply-2"), _result_line("reply-2")])

        async def _finish_turn1() -> None:
            await release_turn1.wait()
            proc.stdout.push([_delta_line("-part2"), _result_line("reply-1-part1-part2")])

        proc.stdin._on_write = on_write

        ws1 = _RecordingWS()
        ws2 = _RecordingWS()

        patches = _patch_claude_deps()
        for p in patches:
            p.start()
        try:
            with patch(
                "services.claude_code_provider.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=proc),
            ):
                t1 = asyncio.create_task(
                    ccp.stream_chat([{"role": "user", "content": "first"}], ws1, tab_id=tab_id)
                )
                await asyncio.wait_for(turn1_started.wait(), timeout=2.0)

                # Launch overlapping Turn 2 on the same tab while Turn 1 is mid-stream.
                t2 = asyncio.create_task(
                    ccp.stream_chat([{"role": "user", "content": "second"}], ws2, tab_id=tab_id)
                )
                await asyncio.sleep(0.05)

                # Turn 2 must NOT have written to stdin while Turn 1 holds the lock.
                assert events == ["write:first"], (
                    f"Turn 2 interleaved onto warm proc stdin before Turn 1 finished: {events}"
                )

                release_turn1.set()
                r1, r2 = await asyncio.gather(t1, t2)
        finally:
            for p in patches:
                p.stop()

        assert events == ["write:first", "write:second"]
        assert r1 == "reply-1-part1-part2"
        assert r2 == "reply-2"
        ws1_tokens = "".join(m["data"] for m in ws1.messages if m.get("type") == "token")
        ws2_tokens = "".join(m["data"] for m in ws2.messages if m.get("type") == "token")
        assert ws1_tokens == "reply-1-part1-part2"
        assert ws2_tokens == "reply-2"

    @pytest.mark.asyncio
    async def test_warm_proc_fingerprint_rebuilds_on_disable_tools_flip(self):
        import services.claude_code_provider as ccp

        tab_id = "tab-fp-tools"
        first_proc = _LockedFakeWarmProc()
        second_proc = _LockedFakeWarmProc()
        first_proc.stdout.push([_delta_line("with-tools"), _result_line("with-tools")])
        second_proc.stdout.push([_delta_line("no-tools"), _result_line("no-tools")])
        procs = [first_proc, second_proc]

        async def fake_exec(*args, **kwargs):
            return procs.pop(0)

        patches = _patch_claude_deps()
        for p in patches:
            p.start()
        try:
            with patch(
                "services.claude_code_provider.asyncio.create_subprocess_exec",
                side_effect=fake_exec,
            ) as mock_exec:
                await ccp.stream_chat(
                    [{"role": "user", "content": "hi"}],
                    _RecordingWS(),
                    tab_id=tab_id,
                    disable_tools=False,
                )
                await ccp.stream_chat(
                    [{"role": "user", "content": "hi again"}],
                    _RecordingWS(),
                    tab_id=tab_id,
                    disable_tools=True,
                )
        finally:
            for p in patches:
                p.stop()

        assert mock_exec.call_count == 2, (
            "Flipping disable_tools must invalidate warm worker fingerprint and respawn"
        )
        assert first_proc.returncode == -1

    @pytest.mark.asyncio
    async def test_warm_proc_fingerprint_rebuilds_on_model_and_effort_change(self, monkeypatch):
        import services.claude_code_provider as ccp

        tab_id = "tab-fp-model-effort"
        p1 = _LockedFakeWarmProc()
        p2 = _LockedFakeWarmProc()
        p3 = _LockedFakeWarmProc()
        p1.stdout.push([_delta_line("a"), _result_line("a")])
        p2.stdout.push([_delta_line("b"), _result_line("b")])
        p3.stdout.push([_delta_line("c"), _result_line("c")])
        procs = [p1, p2, p3]

        async def fake_exec(*args, **kwargs):
            return procs.pop(0)

        patches = _patch_claude_deps()
        for p in patches:
            p.start()
        try:
            with patch(
                "services.claude_code_provider.asyncio.create_subprocess_exec",
                side_effect=fake_exec,
            ) as mock_exec:
                monkeypatch.setenv("MYOS_CLAUDE_CHAT_MODEL", "claude-sonnet-4-6")
                monkeypatch.setenv("MYOS_CLAUDE_CHAT_EFFORT", "low")
                await ccp.stream_chat(
                    [{"role": "user", "content": "turn 1"}],
                    _RecordingWS(),
                    tab_id=tab_id,
                )

                # Change model -> must rebuild
                monkeypatch.setenv("MYOS_CLAUDE_CHAT_MODEL", "claude-opus-4-7")
                await ccp.stream_chat(
                    [{"role": "user", "content": "turn 2"}],
                    _RecordingWS(),
                    tab_id=tab_id,
                )

                # Change effort -> must rebuild
                monkeypatch.setenv("MYOS_CLAUDE_CHAT_EFFORT", "high")
                await ccp.stream_chat(
                    [{"role": "user", "content": "turn 3"}],
                    _RecordingWS(),
                    tab_id=tab_id,
                )
        finally:
            for p in patches:
                p.stop()

        assert mock_exec.call_count == 3, (
            "Changing model or effort must invalidate warm worker fingerprint and respawn"
        )
        assert p1.returncode == -1
        assert p2.returncode == -1
