"""Tests must never write to the real ~/.youros, even when the shell exports YOUROS_HOME."""
from pathlib import Path


def test_youros_home_is_a_throwaway_folder_even_when_shell_exports_the_real_one():
    import os

    from services import chat_history_store

    real_home = (Path.home() / ".youros").resolve()
    assert Path(os.environ["YOUROS_HOME"]).resolve() != real_home
    assert real_home not in chat_history_store.CHAT_HISTORY_PATH.resolve().parents
