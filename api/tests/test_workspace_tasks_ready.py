"""Choosing a project folder on a brand new Mac must leave tasks working."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from routers import onboarding
from services import workspace_bootstrap

pytestmark = pytest.mark.skipif(os.name == "nt", reason="uses a shell script as a stand-in for ostk")


@pytest.fixture()
def bare_dir():
    """conftest puts task storage in pytest's own bare_dir, so use a bare folder."""
    folder = Path(tempfile.mkdtemp(prefix="youros-workspace-", dir="/tmp")).resolve()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture()
def fake_ostk(bare_dir, monkeypatch):
    """Stand-in ostk that records its calls and creates .ostk like the real one."""
    bin_dir = bare_dir / "bin"
    bin_dir.mkdir()
    calls = bare_dir / "calls"
    script = bin_dir / "ostk"
    script.write_text(f'#!/bin/sh\necho "$1 $PWD" >> "{calls}"\nmkdir -p .ostk/needles\n', encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return script, calls


@pytest.fixture(autouse=True)
def isolated_settings(bare_dir, monkeypatch):
    home = bare_dir / "youros-home"
    home.mkdir()
    monkeypatch.setattr(workspace_bootstrap, "youros_home", lambda: home)


@pytest.mark.asyncio
async def test_new_folder_is_set_up_for_tasks(bare_dir, fake_ostk):
    _, calls = fake_ostk
    folder = bare_dir / "Projects"
    body = onboarding.WorkspaceSaveRequest(path=str(folder), create_if_missing=True)

    saved = await onboarding.save_onboarding_workspace(body)

    assert Path(saved.workspace_root) == folder.resolve()
    assert (folder / ".ostk").is_dir()
    assert calls.read_text().split() == ["init", str(folder.resolve())]


@pytest.mark.asyncio
async def test_folder_already_set_up_is_left_alone(bare_dir, fake_ostk):
    _, calls = fake_ostk
    parent = bare_dir / "repo"
    (parent / ".ostk" / "needles").mkdir(parents=True)
    child = parent / "app"
    child.mkdir()

    await onboarding.save_onboarding_workspace(onboarding.WorkspaceSaveRequest(path=str(child)))

    assert not calls.exists()


@pytest.mark.asyncio
async def test_keys_in_the_home_folder_do_not_count_as_a_project(bare_dir, fake_ostk, monkeypatch):
    """ostk keeps keys in ~/.ostk, so every folder under home has a .ostk above it."""
    _, calls = fake_ostk
    monkeypatch.setattr(Path, "home", lambda: bare_dir)
    (bare_dir / ".ostk" / "keys").mkdir(parents=True)
    (bare_dir / ".ostk" / "needles").mkdir()
    folder = bare_dir / "Projects"

    await onboarding.save_onboarding_workspace(
        onboarding.WorkspaceSaveRequest(path=str(folder), create_if_missing=True)
    )

    assert calls.exists() and (folder / ".ostk").is_dir()


@pytest.mark.asyncio
async def test_setup_failure_is_reported_in_plain_words(bare_dir, fake_ostk):
    script, _ = fake_ostk
    script.write_text("#!/bin/sh\necho 'disk is full' >&2\nexit 1\n", encoding="utf-8")
    folder = bare_dir / "Projects"
    folder.mkdir()

    with pytest.raises(HTTPException) as err:
        await onboarding.save_onboarding_workspace(onboarding.WorkspaceSaveRequest(path=str(folder)))

    assert err.value.status_code == 500
    assert "could not set up tasks" in err.value.detail and "disk is full" in err.value.detail


def test_mac_app_finds_the_worktree_cleanup_script_with_its_other_files(bare_dir, monkeypatch):
    from services import worktree_reaper

    monkeypatch.delenv("MYOS_REAPER_SCRIPT", raising=False)
    monkeypatch.setenv("YOUROS_APP_ASSETS_DIR", str(bare_dir / "assets"))
    script = worktree_reaper._reaper_script(bare_dir / "Resources")
    assert script == str(bare_dir / "assets" / "scripts" / "worktree-reaper.sh")
