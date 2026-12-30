"""Every chat knows it is in yourOS and which folder to use."""
import json
from pathlib import Path

import pytest

from services import chat_place


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def _session(home, sid, *folders):
    folder = home / ".claude" / "projects" / "-x"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{sid}.jsonl").write_text("".join(json.dumps({"cwd": str(f)}) + "\n" for f in folders) + "not json\n")


def test_says_it_is_youros_and_names_the_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("config.get_active_repo_path", lambda: tmp_path)
    text = chat_place.where_you_are()
    assert "inside yourOS" in text and str(tmp_path) in text
    assert "source code" not in text  # an ordinary project


def test_names_its_own_source_when_that_is_the_project(monkeypatch):
    repo = Path(__file__).resolve().parents[2]
    monkeypatch.setattr("config.get_active_repo_path", lambda: repo)
    assert f"yourOS's own source code: {repo}" in chat_place.where_you_are()


def test_a_continued_chat_keeps_its_last_real_folder(home, monkeypatch):
    game, gone = home / "game", home / "gone"
    game.mkdir()
    _session(home, "abc", home, game, gone)
    from services.chat_history_store import chat_history_store

    monkeypatch.setattr(chat_history_store, "load", lambda: {
        "tabs": [{"id": "t1", "continued_from": {"app": "Claude Code", "id": "abc"}}]})
    assert chat_place.continued_project_folder("t1") == game
    assert chat_place.continued_project_folder("other") is None


def test_a_strange_session_id_is_ignored(home):
    assert chat_place._last_folder_of_claude_session("../../etc") is None
    assert chat_place._last_folder_of_claude_session("*") is None


def test_the_installed_app_runs_commands_in_the_project(tmp_path, monkeypatch):
    from services import tool_executor

    monkeypatch.setattr(tool_executor, "WORKSPACE", Path("/Applications/yourOS.app/Contents/Resources"))
    monkeypatch.setattr("config.get_active_repo_path", lambda: tmp_path)
    assert tool_executor._command_folder() == tmp_path


def test_the_installed_app_reads_and_writes_in_the_project_never_in_itself(tmp_path, monkeypatch):
    """A saved file used to land inside the signed app and break its signature."""
    from services import tool_executor

    app = Path("/Applications/yourOS.app/Contents/Resources")
    (tmp_path / "README.md").write_text("hi")
    monkeypatch.setattr("config.PROJECT_ROOT", app)
    monkeypatch.setattr("config.get_active_repo_path", lambda: tmp_path)
    here = tmp_path.resolve()
    assert tool_executor._safe_write_path("notes.txt") == here / "notes.txt"
    assert tool_executor._safe_read_path("README.md") == here / "README.md"
    assert tool_executor._safe_path(str(tmp_path / "src")) == here / "src"
    assert tool_executor._is_safe_readonly_arg(str(tmp_path / "README.md"))
    for inside_the_app in (app / "notes.txt", app / "api" / "main.py"):
        with pytest.raises(ValueError):
            tool_executor._safe_write_path(str(inside_the_app))
        assert not tool_executor._is_safe_readonly_arg(str(inside_the_app))
