"""Regression tests that make sure user data never lives inside the repo.

If anyone adds a new store that writes files inside the repo directory, a
`git pull` could clobber that user's data on their next update. These tests
fail loudly when that happens.

Rule: every ``*_store.py`` module under ``api/services/`` must resolve its
storage path to something OUTSIDE the repo root (typically ``~/.youros/``).
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from services.youros_paths import youros_home


_IMPORT_TIME_SETTINGS_PATH = importlib.import_module("services.settings_store").SETTINGS_PATH
_IMPORT_TIME_NOTIFICATIONS_FILE = importlib.import_module(
    "services.notifications"
).NOTIFICATIONS_FILE


@pytest.fixture(autouse=True)
def _restore_settings_path_for_data_safety(monkeypatch):
    """Override per-test store redirects from conftest (→2492/→2520).

    conftest redirects SETTINGS_PATH and NOTIFICATIONS_FILE to per-test tmp
    dirs for isolation. The data-safety tests restore their unpatched module
    import values so the canonical-location check sees the real definitions.
    """
    import services.notifications as _notif
    import services.settings_store as _ss

    monkeypatch.setattr(_ss, "SETTINGS_PATH", _IMPORT_TIME_SETTINGS_PATH)
    monkeypatch.setattr(_notif, "NOTIFICATIONS_FILE", _IMPORT_TIME_NOTIFICATIONS_FILE)

# The repo root is three levels up from this file: api/tests/.. -> api -> repo
REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _is_inside_repo(path: Path) -> bool:
    """True if ``path`` lives anywhere inside the repo."""
    try:
        path.resolve().relative_to(REPO_ROOT)
        return True
    except ValueError:
        return False


# Map of store module name -> module-level path constant name (or tuple of names).
# Every new *_store.py added under api/services/ MUST be added here.
STORE_PATH_CONSTANTS: dict[str, str | tuple[str, ...]] = {
    "services.settings_store": "SETTINGS_PATH",
    "services.chat_history_store": "CHAT_HISTORY_PATH",
    "services.labels_store": "LABELS_PATH",
    "services.threads_store": "THREADS_PATH",
    "services.task_labels_store": "TASK_LABELS_PATH",
    "services.task_order_store": "TASK_ORDER_PATH",
    "services.agent_templates_store": "AGENT_TEMPLATES_PATH",
    "services.recurring_tasks": "RECURRING_TASKS_PATH",
    "services.enterprise_store": "ENTERPRISE_PATH",
    "routers.indexing": "INDEX_PATH",
    "routers.knowledge": "KNOWLEDGE_PATH",
    "routers.growth": "GROWTH_PATH",
    "routers.ostk": "_VERBS_FILE",
    "services.imessage": "IMESSAGE_CACHE_DIR",
    "services.prototypes_store": "PROTOTYPES_PATH",
    "services.task_source_store": "TASK_SOURCE_PATH",
    "services.gemini_captures_store": "GEMINI_CAPTURES_PATH",
    "services.user_memory_store": "_MEMORY_PATH",
    "services.parked_tasks_store": "PARKED_TASKS_PATH",
    "services.turn_audit_store": "DATA_DIR",
    "services.pillar_store": "PILLARS_PATH",
    "services.primitives_db": "PRIMITIVES_DB_PATH",
    "services.google_auth": ("TOKEN_PATH", "CREDENTIALS_PATH"),
    "services.atlassian": "CONFIG_PATH",
    "services.slack": ("TOKEN_PATH", "WORKSPACES_DIR"),
    "services.oauth_state": "_DRIVE_STATES_PATH",
    "services.notifications": "NOTIFICATIONS_FILE",
    "services.workflows": "WORKFLOWS_FILE",
    "services.reminders": "REMINDERS_PATH",
    "services.push": ("VAPID_KEYS_FILE", "SUBSCRIPTIONS_FILE"),
    "services.agent_memory": "AGENT_MEMORY_DIR",
    "services.agent_workspace": "WORKSPACE_FILE",
    "services.briefing": "BRIEFING_STATE_PATH",
    "services.calendar": "EVENTS_CACHE_PATH",
    "services.atlassian_sync": "STATE_PATH",
    "services.session_task_map": "STORE_PATH",
    "services.settings_sync": "SYNC_CONFIG_PATH",
    "services.shares": "SHARES_PATH",
    "services.slack_followups": "FOLLOWUPS_PATH",
    "services.upgrade_check": "UPGRADE_CACHE_FILE",
}

# Stores that work out their location on every call instead of at import time.
# Map of store module name -> the function that returns the storage path.
STORE_PATH_FUNCTIONS = {
    "services.user_rules_store": "rules_dir",
    "services.decisions_store": "legacy_memory_decisions_path",
    "routers.ostk": "_verbs_file",
    "services.seed_loader": "get_seeds_dir",
}


def _iter_store_path_constants() -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for module_name, const_or_tuple in STORE_PATH_CONSTANTS.items():
        if isinstance(const_or_tuple, tuple):
            for const_name in const_or_tuple:
                pairs.append((module_name, const_name))
        else:
            pairs.append((module_name, const_or_tuple))
    return pairs

_IN_MEMORY_STORES = frozenset({
    "services.plan_mode_store",
})


@pytest.mark.parametrize("module_name,const_name", _iter_store_path_constants())
def test_store_path_is_outside_repo(module_name: str, const_name: str):
    """Every store must write to a path outside the repo directory.

    If this test fails, your new store is at risk of being clobbered by
    ``git pull``. Fix it by moving the path resolver to ``~/.youros/`` (or
    another home-directory location).
    """
    module = importlib.import_module(module_name)
    assert hasattr(module, const_name), (
        f"{module_name} is missing the expected path constant {const_name}. "
        "Every store module must expose its storage path as a module-level "
        "constant so data safety can be checked."
    )
    path: Path = getattr(module, const_name)
    assert isinstance(path, Path), f"{module_name}.{const_name} must be a pathlib.Path"
    assert not _is_inside_repo(path), (
        f"{module_name}.{const_name} = {path} lives inside the repo at {REPO_ROOT}. "
        "User data inside the repo is at risk of being overwritten by git pull. "
        "Move this store to ~/.youros/ or another location outside the repo."
    )


@pytest.mark.parametrize("module_name,func_name", list(STORE_PATH_FUNCTIONS.items()))
def test_store_path_function_is_outside_repo(module_name: str, func_name: str):
    """Same guarantee for stores that resolve their path when asked."""
    path = getattr(importlib.import_module(module_name), func_name)()
    assert isinstance(path, Path)
    assert not _is_inside_repo(path)
    assert path.resolve().is_relative_to(youros_home().resolve())


def test_every_services_store_module_is_covered():
    """Fail if a new *_store.py is added to api/services/ but not listed above.

    This is the "trip wire" that forces anyone adding a new store to think
    about data safety. If they skip it, this test breaks.
    """
    services_dir = REPO_ROOT / "api" / "services"
    found_stores = sorted(
        f"services.{p.stem}"
        for p in services_dir.glob("*_store.py")
    )
    covered = sorted({*STORE_PATH_CONSTANTS, *STORE_PATH_FUNCTIONS})
    missing = set(found_stores) - set(covered) - _IN_MEMORY_STORES
    assert not missing, (
        f"New store modules are not covered by the data-safety check: {sorted(missing)}. "
        f"Add them to STORE_PATH_CONSTANTS in {__file__} with the name of the "
        "module-level path constant they expose."
    )


def test_task_suggestions_dismissed_path_is_outside_repo():
    """The smart-suggestions service writes a small "dismissed" file.

    It is not a *_store.py module so the parametrized test above does not
    cover it, but the data-safety guarantee still has to hold: a git pull
    must never wipe the user's dismissed list.
    """
    from services import task_suggestions

    path = task_suggestions.DISMISSED_PATH
    assert isinstance(path, Path)
    assert not _is_inside_repo(path), (
        f"task_suggestions.DISMISSED_PATH = {path} lives inside the repo. "
        "Move it under ~/.youros/ so user data is safe from git pull."
    )
    expected_prefix = youros_home().resolve()
    try:
        path.resolve().relative_to(expected_prefix)
    except ValueError:
        pytest.fail(
            f"task_suggestions.DISMISSED_PATH = {path} is not under {expected_prefix}."
        )


def test_agent_durations_path_is_gitignored():
    """The agent duration history is a user-data file that the pattern
    analyzer reads. It lives under ``.ostk/`` today, which is gitignored,
    so a ``git pull`` cannot clobber it. If anyone moves it inside a
    tracked directory this test fails loudly.
    """
    import subprocess

    from services import agent_patterns

    path: Path = agent_patterns.AGENT_DURATIONS_PATH
    assert isinstance(path, Path)

    # Either the path is completely outside the repo, or it lives in a
    # gitignored location inside the repo. Both are safe from git pull.
    if not _is_inside_repo(path):
        return

    try:
        rel = path.resolve().relative_to(REPO_ROOT)
    except ValueError:
        pytest.fail(f"agent_patterns.AGENT_DURATIONS_PATH = {path} could not be compared to the repo root")
    result = subprocess.run(
        ["git", "check-ignore", str(rel)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    # git check-ignore exits 0 when the path IS ignored, 1 when not.
    assert result.returncode == 0, (
        f"agent_patterns.AGENT_DURATIONS_PATH = {path} lives inside the repo "
        f"and is NOT gitignored. Git pull could clobber learned agent durations. "
        f"Move it to ~/.youros/ or add its directory to .gitignore."
    )


def test_agent_patterns_proven_templates_path_is_outside_repo():
    """The proven templates file written by agent_patterns must live under
    ``~/.youros/`` so a ``git pull`` never clobbers it. The agent_patterns
    service writes to this path when promoting templates to proven status.
    """
    from services import agent_patterns

    path: Path = agent_patterns.PROVEN_TEMPLATES_PATH
    assert isinstance(path, Path)
    assert not _is_inside_repo(path), (
        f"agent_patterns.PROVEN_TEMPLATES_PATH = {path} lives inside the repo. "
        "Move it under ~/.youros/ so user data is safe from git pull."
    )
    expected_prefix = youros_home().resolve()
    try:
        path.resolve().relative_to(expected_prefix)
    except ValueError:
        pytest.fail(
            f"agent_patterns.PROVEN_TEMPLATES_PATH = {path} is not under {expected_prefix}."
        )


def test_myos_home_dir_is_the_canonical_location():
    """Every tracked store should use ~/.youros/ as the home-directory prefix.

    This is a softer check. It enforces that stores all live under one
    predictable place the user can back up, inspect, and move around. If
    you intentionally pick a different home-directory location (e.g.
    ~/.local/share/myos/), update this test.
    """
    expected_prefix = youros_home().resolve()
    for module_name, const_name in _iter_store_path_constants():
        module = importlib.import_module(module_name)
        path: Path = getattr(module, const_name)
        resolved = path.resolve()
        try:
            resolved.relative_to(expected_prefix)
        except ValueError:
            pytest.fail(
                f"{module_name}.{const_name} = {resolved} is not under {expected_prefix}. "
                "All myOS stores should live under ~/.youros/ so users have one "
                "predictable place for their data."
            )


def test_session_signing_secret_writes_under_youros_home(tmp_path, monkeypatch):
    """services.session computes its signing secret path lazily under youros_home()."""
    from services import session as session_mod

    isolated_home = tmp_path / "youros_home"
    isolated_home.mkdir()
    monkeypatch.setenv("YOUROS_HOME", str(isolated_home))

    secret = session_mod._get_secret()
    secret_file = isolated_home / "session_secret"
    assert secret
    assert secret_file.exists()
    assert not _is_inside_repo(secret_file)


@pytest.mark.asyncio
async def test_make_fake_proc_fixture_supports_canonical_async_subprocess_contract(
    make_fake_proc,
):
    """Verify the shared make_fake_proc fixture supports stdout/stderr, stdin, wait, and signals."""
    proc = make_fake_proc(returncode=None, pid=777, stdout=b"ok\n", stderr=b"warn\n")
    assert proc.pid == 777
    assert proc.returncode is None

    proc.stdin.write(b"hello")
    await proc.stdin.drain()
    proc.stdin.close()
    assert proc.stdin.written == b"hello"
    assert proc.stdin.drained == 1
    assert proc.stdin.closed is True

    out, err = await proc.communicate()
    assert out == b"ok\n"
    assert err == b"warn\n"
    assert await proc.wait() == 0

    proc2 = make_fake_proc(returncode=None)
    proc2.terminate()
    assert proc2.terminated is True
    assert proc2.returncode == -15
    proc2.kill()
    assert proc2.killed is True
    assert proc2.returncode == -9
