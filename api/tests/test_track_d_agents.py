"""Track D: acceptance-command cwd support and Agentfile quote round trip."""

from unittest.mock import MagicMock, patch

import pytest

from routers.agentfiles import AgentfileCreate, _agentfile_to_text, _parse_agentfile
from services.agentfile_parser import AgentfileConfig, parse_agentfile, serialize_agentfile

NASTY_PROMPTS = [
    'Say "hello" to the user',
    "Path is C:\\temp\\new and a trailing slash \\",
    'Mixed \\" backslash-quote and "quotes" \\\\ double',
    '"',
    "\\",
    'ends with quote"',
    "plain text",
]


# ---------- 14. quote and backslash round trip ----------


@pytest.mark.parametrize("prompt", NASTY_PROMPTS)
def test_agentfiles_router_round_trip(tmp_path, prompt):
    text = _agentfile_to_text(AgentfileCreate(name="rt", prompt=prompt))
    path = tmp_path / "rt.agent"
    path.write_text(text)
    assert _parse_agentfile(path)["prompt"] == prompt


@pytest.mark.parametrize("prompt", NASTY_PROMPTS)
def test_router_save_then_service_parser_load(tmp_path, prompt):
    text = _agentfile_to_text(AgentfileCreate(name="rt", prompt=prompt))
    path = tmp_path / "rt.agent"
    path.write_text(text)
    assert parse_agentfile(path).prompt == prompt


@pytest.mark.parametrize("prompt", NASTY_PROMPTS)
def test_service_serialize_round_trip(tmp_path, prompt):
    cfg = AgentfileConfig()
    cfg.name = "rt"
    cfg.prompt = prompt
    path = tmp_path / "rt.agent"
    path.write_text(serialize_agentfile(cfg))
    assert parse_agentfile(path).prompt == prompt


# ---------- 13. AC "cd dir && cmd" ----------


@pytest.mark.asyncio
async def test_ac_cd_prefix_runs_in_subdir(tmp_path):
    from routers.agents import _run_ac_command

    (tmp_path / "app").mkdir()
    done = MagicMock()
    done.returncode = 0
    with patch("subprocess.run", return_value=done) as run:
        failure = await _run_ac_command("cd app && npx tsc -b", cwd=str(tmp_path))
    assert failure is None
    args, kwargs = run.call_args
    assert args[0] == ["npx", "tsc", "-b"]
    assert kwargs["cwd"] == str((tmp_path / "app").resolve())
    assert kwargs["shell"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cmd",
    [
        "cd .. && ls",
        "cd ../../etc && ls",
        "cd /etc && ls",
        "cd app && ls && id",
        "cd app && ls | cat",
        "cd app; ls",
        "cd app && ls; id",
        "cd app && cd .. && ls",
        "cd app &&",
        "cd && ls",
        "cd a b && ls",
        "cd $(id) && ls",
    ],
)
async def test_ac_cd_prefix_rejects_escapes_and_chaining(tmp_path, cmd):
    from routers.agents import _run_ac_command

    (tmp_path / "app").mkdir()
    with patch("subprocess.run") as run:
        failure = await _run_ac_command(cmd, cwd=str(tmp_path))
    assert failure is not None
    run.assert_not_called()


@pytest.mark.asyncio
async def test_ac_cd_symlink_escape_rejected(tmp_path):
    from routers.agents import _run_ac_command

    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "link").symlink_to(outside)
    with patch("subprocess.run") as run:
        failure = await _run_ac_command("cd link && ls", cwd=str(repo))
    assert failure is not None
    run.assert_not_called()


def test_shipped_manifest_ac_commands_are_runnable():
    """Every stored AC command must parse and point at a directory/script that exists."""
    import json
    from pathlib import Path

    from routers.agents import _parse_ac_invocation

    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root / "agents" / "manifest.json").read_text())
    for name, entry in manifest["templates"].items():
        for cmd in entry.get("quality_gates", {}).get("ac", []):
            argv, cwd = _parse_ac_invocation(cmd, str(root))
            assert argv, (name, cmd)
            assert Path(cwd).is_dir(), (name, cmd)
            exe = argv[0]
            if "/" in exe:
                if exe.startswith("api/.venv/") and not (Path(cwd) / "api/.venv").exists():
                    continue
                assert (Path(cwd) / exe).exists(), (name, cmd)
