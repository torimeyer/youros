"""Tests for services/gemini_cli_provider.py.

Covers:
  1. Normal response  -> done (not error)
  2. Empty response   -> RuntimeError (to trigger fallback)
  3. Timeout          -> error (not done)
  4. Approval mode    -> asserts "yolo" is used
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from services.gemini_cli_provider import stream_chat


class FakeWebSocket:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.messages.append(data)

    def types(self) -> list[str]:
        return [m["type"] for m in self.messages]

    def of_type(self, t: str) -> list[dict]:
        return [m for m in self.messages if m.get("type") == t]


class FakeStdout:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    async def readline(self) -> bytes:
        if not self._lines:
            return b""
        return self._lines.pop(0)


class FakeProcess:
    def __init__(self, stdout_lines: list[bytes], return_code: int = 0) -> None:
        self.stdout = FakeStdout(stdout_lines)
        self.stderr = _StaticStderr(b"")
        self._return_code = return_code

    @property
    def returncode(self) -> int:
        return self._return_code

    async def wait(self) -> int:
        return self._return_code

    def kill(self) -> None:
        pass


class _StaticStderr:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def read(self) -> bytes:
        return self._data


def _token_line(text: str) -> bytes:
    return (json.dumps({"type": "token", "data": text}) + "\n").encode()


@pytest.fixture()
def gemini_binary():
    with patch(
        "services.gemini_cli_provider._find_gemini_binary",
        return_value="/usr/local/bin/gemini",
    ):
        yield


class TestStreamChat:
    @pytest.mark.asyncio
    async def test_normal_response_sends_done_not_error(self, gemini_binary):
        proc = FakeProcess(stdout_lines=[_token_line("hello"), _token_line(" world")])
        ws = FakeWebSocket()
        with patch(
            "asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=proc),
        ):
            result = await stream_chat([{"role": "user", "content": "hi"}], ws)

        assert result == "hello world"
        assert "done" in ws.types()
        assert "error" not in ws.types()
        assert len(ws.of_type("done")) == 1

    @pytest.mark.asyncio
    async def test_stream_chat_uses_yolo_approval_mode(self, gemini_binary):
        proc = FakeProcess(stdout_lines=[_token_line("ok")])
        ws = FakeWebSocket()
        with (
            patch("services.policy_enforcement.get_isolation_level", return_value="open"),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=proc),
            ) as mock_exec,
        ):
            await stream_chat([{"role": "user", "content": "hi"}], ws)

            # Check that --approval-mode yolo was passed in open mode
            args, _ = mock_exec.call_args
            assert "--approval-mode" in args
            idx = args.index("--approval-mode")
            assert args[idx + 1] == "yolo"
            assert "--admin-policy" not in args

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs,isolation",
        [
            ({"use_tools": False}, "open"),
            ({"plan_mode": True}, "open"),
            ({"read_only": True}, "open"),
            ({}, "sealed"),
            ({}, "locked"),
        ],
    )
    async def test_stream_chat_enforces_readonly_policy_when_restricted(
        self, gemini_binary, kwargs, isolation
    ):
        from services.gemini_cli_provider import get_readonly_policy_path

        proc = FakeProcess(stdout_lines=[_token_line("ok")])
        ws = FakeWebSocket()
        with (
            patch("services.policy_enforcement.get_isolation_level", return_value=isolation),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=proc),
            ) as mock_exec,
        ):
            await stream_chat([{"role": "user", "content": "hi"}], ws, **kwargs)

        args, _ = mock_exec.call_args
        assert "--approval-mode" in args
        assert args[args.index("--approval-mode") + 1] == "plan"
        assert "--admin-policy" in args
        assert args[args.index("--admin-policy") + 1] == str(get_readonly_policy_path())

    @pytest.mark.asyncio
    async def test_stream_chat_runs_in_active_repo_path_when_project_switched(
        self, gemini_binary, tmp_path, monkeypatch
    ):
        active_repo = tmp_path / "other-project"
        active_repo.mkdir()
        monkeypatch.setenv("OSTK_PROJECT_ROOT", str(active_repo))
        proc = FakeProcess(stdout_lines=[_token_line("ok")])
        ws = FakeWebSocket()
        with (
            patch("services.policy_enforcement.get_isolation_level", return_value="open"),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=proc),
            ) as mock_exec,
        ):
            await stream_chat([{"role": "user", "content": "hi"}], ws)

        args, exec_kwargs = mock_exec.call_args
        assert "--approval-mode" in args
        assert args[args.index("--approval-mode") + 1] == "yolo"
        assert exec_kwargs["cwd"] == str(active_repo)

    @pytest.mark.asyncio
    async def test_stream_chat_enforces_readonly_when_remote_tools_disallowed(
        self, gemini_binary
    ):
        from services.gemini_cli_provider import get_readonly_policy_path

        proc = FakeProcess(stdout_lines=[_token_line("ok")])
        ws = FakeWebSocket()
        with (
            patch("services.policy_enforcement.get_isolation_level", return_value="open"),
            patch("services.remote_access.remote_tools_allowed", return_value=False),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=proc),
            ) as mock_exec,
        ):
            await stream_chat([{"role": "user", "content": "hi"}], ws)

        args, _ = mock_exec.call_args
        assert "--approval-mode" in args
        assert args[args.index("--approval-mode") + 1] == "plan"
        assert "--admin-policy" in args
        assert args[args.index("--admin-policy") + 1] == str(get_readonly_policy_path())

    @pytest.mark.asyncio
    @pytest.mark.parametrize("isolation", ["supervised", "governed"])
    async def test_stream_chat_uses_default_approval_mode_for_supervised_or_governed(
        self, gemini_binary, isolation
    ):
        proc = FakeProcess(stdout_lines=[_token_line("ok")])
        ws = FakeWebSocket()
        with (
            patch("services.policy_enforcement.get_isolation_level", return_value=isolation),
            patch(
                "asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=proc),
            ) as mock_exec,
        ):
            await stream_chat([{"role": "user", "content": "hi"}], ws)

        args, _ = mock_exec.call_args
        assert "--approval-mode" in args
        assert args[args.index("--approval-mode") + 1] == "default"
        assert "--admin-policy" not in args

    @pytest.mark.asyncio
    async def test_stream_chat_emits_canonical_wrapped_tool_frames(self, gemini_binary):
        lines = [
            (json.dumps({
                "type": "tool_use",
                "tool_id": "t-1",
                "tool_name": "read_file",
                "parameters": {"path": "README.md"},
            }) + "\n").encode(),
            (json.dumps({
                "type": "tool_result",
                "tool_id": "t-1",
                "tool_name": "read_file",
                "output": "file body",
                "status": "success",
            }) + "\n").encode(),
            _token_line("done"),
        ]
        proc = FakeProcess(stdout_lines=lines)
        ws = FakeWebSocket()
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            result = await stream_chat([{"role": "user", "content": "hi"}], ws)

        assert result == "done"
        assert ws.of_type("tool_use") == [
            {
                "type": "tool_use",
                "data": {
                    "id": "t-1",
                    "tool": "read_file",
                    "input": {"path": "README.md"},
                    "actor": "gemini",
                },
            }
        ]
        assert ws.of_type("tool_result") == [
            {
                "type": "tool_result",
                "data": {
                    "id": "t-1",
                    "tool": "read_file",
                    "result": "file body",
                    "actor": "gemini",
                },
            }
        ]

    @pytest.mark.asyncio
    async def test_stream_chat_raises_on_empty_response(self, gemini_binary):
        proc = FakeProcess(stdout_lines=[])
        ws = FakeWebSocket()
        with patch(
            "asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=proc),
        ):
            with pytest.raises(RuntimeError, match="no tokens"):
                await stream_chat([{"role": "user", "content": "hi"}], ws)

    @pytest.mark.asyncio
    async def test_timeout_sends_exactly_one_error_no_done(self, gemini_binary):
        class HangingStdout:
            async def readline(self) -> bytes:
                await asyncio.sleep(9999)
                return b""

        proc = FakeProcess(stdout_lines=[])
        proc.stdout = HangingStdout()
        ws = FakeWebSocket()

        with patch(
            "asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=proc),
        ), patch(
            "services.gemini_cli_provider._STREAM_TIMEOUT_SECONDS",
            0.05,
        ):
            await stream_chat([{"role": "user", "content": "hi"}], ws)

        assert "error" in ws.types()
        assert "done" not in ws.types()
        assert len(ws.of_type("error")) == 1
