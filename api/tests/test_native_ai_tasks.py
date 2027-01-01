"""Tests for unified native AI task checklists, changed files, artifacts, and background tasks."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from services import live_chats, native_ai_tasks

NOW = datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc).timestamp()
AG_ID = "5c5ba9f6-a914-457d-8630-457bcef4576b"
CLAUDE_ID = "b380fdc2-c7ef-43c9-b7ca-ea36f95fd27b"
CODEX_ID = "01a2b9d6-bc2e-7232-be42-c696b6af2248"
YOUROS_TAB_ID = "youros-chat-tab-alpha"


def _write_jsonl(path: Path, records: list[dict], *, age: int = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(rec) + "\n" for rec in records)
    path.write_text(body, encoding="utf-8")
    ts = NOW - age
    os.utime(path, (ts, ts))
    return path


@pytest.fixture
def sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    youros_dir = tmp_path / ".youros"
    monkeypatch.setenv("YOUROS_HOME", str(youros_dir))
    live_chats.reset_cache()
    if hasattr(native_ai_tasks, "reset_cache"):
        native_ai_tasks.reset_cache()
    with patch.object(live_chats, "_home", return_value=tmp_path):
        yield tmp_path
    live_chats.reset_cache()
    if hasattr(native_ai_tasks, "reset_cache"):
        native_ai_tasks.reset_cache()


def test_antigravity_extracts_numbered_and_unnumbered_tasks_artifacts_changes_and_bg_tasks(
    sandbox_home: Path,
) -> None:
    ag_root = sandbox_home / ".gemini" / "antigravity"
    brain = ag_root / "brain" / AG_ID
    brain.mkdir(parents=True, exist_ok=True)

    repo_dir = sandbox_home / "repos" / "torios"
    repo_dir.mkdir(parents=True, exist_ok=True)

    task_md = brain / "task.md"
    task_md.write_text(
        "# Task: Native AI Task Hub\n"
        "\n"
        "Summary: 2 of 4 steps done (50%), 2 left, ~4m remaining.\n"
        "\n"
        "## Backend Service\n"
        "- [x] 1. Inspect existing chat readers (~1m)\n"
        "- [X] Parse Antigravity brain artifacts (~2m)\n"
        "- [/] 3. Extract changed workspace files (~2m)\n"
        "## UI Wiring\n"
        "- [ ] Wire Tasks page cards (~2m)\n",
        encoding="utf-8",
    )
    (brain / "task.md.metadata.json").write_text(
        json.dumps(
            {
                "summary": "Metadata summary for task checklist",
                "updatedAt": "2026-12-31T17:55:00Z",
                "userFacing": True,
            }
        ),
        encoding="utf-8",
    )

    # User-facing documents and media plus excluded internal files.
    (brain / "implementation_plan.md").write_text("# Plan\nDetails here.\n", encoding="utf-8")
    (brain / "implementation_plan.md.metadata.json").write_text(
        json.dumps(
            {
                "summary": "Unified architecture plan for Wave 3",
                "updatedAt": "2026-12-31T17:50:00Z",
                "userFacing": True,
            }
        ),
        encoding="utf-8",
    )
    (brain / "notes.txt").write_text("Plain notes\n", encoding="utf-8")
    (brain / "report.pdf").write_bytes(b"%PDF-1.4 synthetic")
    (brain / "preview.png").write_bytes(b"\x89PNG\r\n")
    (brain / "walkthrough.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    (brain / "demo.webp").write_bytes(b"RIFFxxxxWEBP")

    # Excluded directories and metadata files.
    (brain / ".system_generated" / "logs").mkdir(parents=True, exist_ok=True)
    (brain / ".system_generated" / "internal.md").write_text("hidden", encoding="utf-8")
    (brain / ".user_uploaded").mkdir(parents=True, exist_ok=True)
    (brain / ".user_uploaded" / "raw_paste.png").write_bytes(b"hidden")
    (brain / "scratch").mkdir(parents=True, exist_ok=True)
    (brain / "scratch" / "temp_debug.md").write_text("scratch", encoding="utf-8")

    file_new = str(repo_dir / "api" / "services" / "new_feature.py")
    file_edit = str(repo_dir / "api" / "routers" / "tasks.py")
    internal_artifact = str(brain / "task.md")

    log_running = str(brain / ".system_generated" / "tasks" / "task-12.log")
    transcript = _write_jsonl(
        brain / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "USER_INPUT",
                "created_at": "2026-12-31T17:40:00Z",
                "content": (
                    f"Active Workspaces:\n- {repo_dir}\n"
                    "<USER_REQUEST>\nBuild native AI task extraction\n</USER_REQUEST>"
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-31T17:42:00Z",
                "content": "Writing service and editing router.",
                "tool_calls": [
                    {
                        "name": "write_file",
                        "args": {
                            "Path": internal_artifact,
                            "Content": "# internal artifact write\n- [ ] 1. Step\n",
                            "ArtifactMetadata": {
                                "Summary": "Checklist",
                                "UserFacing": True,
                                "RequestFeedback": False,
                            },
                        },
                    },
                    {
                        "name": "write_file",
                        "args": {
                            "Path": file_new,
                            "Content": "def alpha():\n    return 1\n\ndef beta():\n    return 2\n",
                        },
                    },
                    {
                        "name": "edit_file",
                        "args": {
                            "Path": file_edit,
                            "Target": "def list_tasks():\n    return []\n",
                            "Replacement": (
                                "def list_tasks():\n"
                                "    items = load_all()\n"
                                "    return items\n"
                            ),
                        },
                    },
                ],
            },
            # Background task 1: starts, then finishes via SYSTEM_MESSAGE.
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-31T17:43:00Z",
                "content": "",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": "pytest api/tests/test_fast.py",
                            "WaitMsBeforeAsync": 5000,
                            "toolSummary": "Run fast backend unit tests",
                        },
                    }
                ],
            },
            {
                "type": "GENERIC",
                "status": "RUNNING",
                "content": (
                    "Created At: 2026-12-31T17:43:05Z\n"
                    f"Tool is running as a background task with task id: {AG_ID}/task-10\n"
                    "Task Description: pytest api/tests/test_fast.py\n"
                    f"Task logs are available at: file://{brain}/.system_generated/tasks/task-10.log\n"
                ),
            },
            {
                "type": "SYSTEM_MESSAGE",
                "content": (
                    f'Task id "{AG_ID}/task-10" finished with result:\n'
                    "Command exited with code 0."
                ),
            },
            # Background task 2: starts, then canceled via SYSTEM_MESSAGE.
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-31T17:44:00Z",
                "content": "",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": "npm run watch",
                            "WaitMsBeforeAsync": 500,
                            "toolSummary": "Start frontend watcher",
                        },
                    }
                ],
            },
            {
                "type": "GENERIC",
                "status": "RUNNING",
                "content": (
                    f"Tool is running as a background task with task id: {AG_ID}/task-11\n"
                    "Task Description: npm run watch\n"
                ),
            },
            {
                "type": "SYSTEM_MESSAGE",
                "content": f'Task id "{AG_ID}/task-11" was canceled with result:\nCanceled.',
            },
            # Background task 3: starts and remains running.
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-31T17:45:00Z",
                "content": "",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": "npm run test:e2e",
                            "WaitMsBeforeAsync": 500,
                            "toolSummary": "Run browser verification suite",
                        },
                    }
                ],
            },
            {
                "type": "GENERIC",
                "status": "RUNNING",
                "content": (
                    f"Tool is running as a background task with task id: {AG_ID}/task-12\n"
                    "Task Description: npm run test:e2e\n"
                    f"Task logs are available at: file://{log_running}\n"
                ),
            },
            # Background task 4: starts, then killed via manage_task.
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-31T17:46:00Z",
                "content": "",
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": "python3 dev_server.py",
                            "WaitMsBeforeAsync": 500,
                            "toolSummary": "Launch temporary dev server",
                        },
                    }
                ],
            },
            {
                "type": "GENERIC",
                "status": "RUNNING",
                "content": (
                    f"Tool is running as a background task with task id: {AG_ID}/task-13\n"
                    "Task Description: python3 dev_server.py\n"
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-31T17:47:00Z",
                "content": "Stopping temporary dev server.",
                "tool_calls": [
                    {
                        "name": "manage_task",
                        "args": {"Action": "kill", "TaskId": f"{AG_ID}/task-13"},
                    }
                ],
            },
        ],
    )

    res = native_ai_tasks.extract_session_artifacts_and_tasks(
        "antigravity",
        AG_ID,
        transcript,
        antigravity_roots=[ag_root],
    )

    assert res["key"] == f"antigravity:{AG_ID}"
    assert res["source"] == "antigravity"
    assert res["session_id"] == AG_ID
    assert res["app_label"] == "Antigravity"
    assert res["provider"] == "gemini"
    assert res["project"] == "torios"
    assert res["repo_path"] == str(repo_dir.resolve())

    plan = res["task_plan"]
    assert plan is not None
    assert plan["title"] == "Native AI Task Hub"
    assert plan["summary"] == "2 of 4 steps done (50%), 2 left, ~4m remaining."
    assert plan["total"] == 4
    assert plan["completed"] == 2
    assert plan["in_progress"] == 1
    assert plan["pending"] == 1
    assert plan["current_step"] == "Extract changed workspace files"
    assert plan["path"] == str(task_md)
    assert plan["updated_at"] == "2026-12-31T17:55:00Z"
    assert "# Task: Native AI Task Hub" in plan["markdown"]
    assert [t["status"] for t in plan["todos"]] == [
        "completed",
        "completed",
        "in_progress",
        "pending",
    ]
    assert [t["group"] for t in plan["todos"]] == [
        "Backend Service",
        "Backend Service",
        "Backend Service",
        "UI Wiring",
    ]
    assert [t["subject"] for t in plan["todos"]] == [
        "Inspect existing chat readers",
        "Parse Antigravity brain artifacts",
        "Extract changed workspace files",
        "Wire Tasks page cards",
    ]

    # Artifacts: documents + media, excluding .system_generated, .user_uploaded, scratch, and .metadata.json
    by_name = {a["name"]: a for a in res["artifacts"]}
    assert set(by_name) == {
        "task.md",
        "implementation_plan.md",
        "notes.txt",
        "report.pdf",
        "preview.png",
        "walkthrough.mp4",
        "demo.webp",
    }
    assert by_name["implementation_plan.md"]["category"] == "document"
    assert by_name["implementation_plan.md"]["summary"] == "Unified architecture plan for Wave 3"
    assert by_name["implementation_plan.md"]["updated_at"] == "2026-12-31T17:50:00Z"
    assert by_name["report.pdf"]["category"] == "document"
    assert by_name["preview.png"]["category"] == "media"
    assert by_name["walkthrough.mp4"]["category"] == "media"
    assert by_name["demo.webp"]["category"] == "media"

    # Changed files: excludes brain/<session_id>/task.md, counts additions & deletions accurately.
    cf = res["changed_files"]
    assert cf["count"] == 2
    files_by_path = {f["path"]: f for f in cf["files"]}
    assert set(files_by_path) == {file_new, file_edit}
    assert files_by_path[file_new] == {
        "path": file_new,
        "status": "created",
        "additions": 5,
        "deletions": 0,
    }
    assert files_by_path[file_edit] == {
        "path": file_edit,
        "status": "modified",
        "additions": 2,
        "deletions": 1,
    }
    assert cf["additions"] == 7
    assert cf["deletions"] == 1

    # Background tasks: only task-12 remains running!
    assert res["background_tasks"] == [
        {
            "task_id": f"{AG_ID}/task-12",
            "summary": "Run browser verification suite",
            "status": "running",
            "log_path": log_running,
        }
    ]


def test_antigravity_uses_metadata_summary_when_inline_summary_absent(sandbox_home: Path) -> None:
    ag_root = sandbox_home / ".gemini" / "antigravity"
    brain = ag_root / "brain" / AG_ID
    brain.mkdir(parents=True, exist_ok=True)
    (brain / "task.md").write_text(
        "# Quick Audit\n- [x] Verify routes (~1m)\n- [ ] Check mobile layout (~2m)\n",
        encoding="utf-8",
    )
    (brain / "task.md.metadata.json").write_text(
        json.dumps({"summary": "Metadata-only summary line", "updatedAt": "2026-12-31T12:00:00Z"}),
        encoding="utf-8",
    )
    res = native_ai_tasks.extract_session_artifacts_and_tasks(
        "antigravity",
        AG_ID,
        antigravity_roots=[ag_root],
    )
    assert res["task_plan"] is not None
    assert res["task_plan"]["summary"] == "Metadata-only summary line"
    assert res["task_plan"]["current_step"] == "Check mobile layout"


def test_claude_replays_task_create_update_delete_changed_files_and_bg_tasks(
    sandbox_home: Path,
) -> None:
    repo_dir = sandbox_home / "repos" / "pepper-runway"
    repo_dir.mkdir(parents=True, exist_ok=True)
    created_file = str(repo_dir / "src" / "newHelper.ts")
    updated_file = str(repo_dir / "src" / "App.tsx")
    ostk_single_file = str(repo_dir / "src" / "ostkSingle.ts")
    ostk_batch_file = str(repo_dir / "src" / "ostkBatch.ts")

    transcript = _write_jsonl(
        sandbox_home / ".claude" / "projects" / "-repos-pepper-runway" / f"{CLAUDE_ID}.jsonl",
        [
            {
                "type": "user",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:00:00Z",
                "message": {"content": "Ship the new helper and verify tests"},
            },
            {
                "type": "assistant",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:01:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_tc_1",
                            "name": "TaskCreate",
                            "input": {
                                "subject": "Create helper module (~2m)",
                                "description": "Build newHelper.ts",
                                "activeForm": "Creating helper module",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_tc_2",
                            "name": "TaskCreate",
                            "input": {
                                "subject": "Obsolete temporary task (~1m)",
                                "description": "Will be deleted",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_tc_3",
                            "name": "TaskCreate",
                            "input": {
                                "subject": "Update App component (~2m)",
                                "activeForm": "Updating App component",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_tc_4",
                            "name": "TaskCreate",
                            "input": {
                                "subject": "Run unit tests (~2m)",
                                "activeForm": "Running unit tests",
                            },
                        },
                    ]
                },
            },
            {
                "type": "assistant",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:02:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_tu_1",
                            "name": "TaskUpdate",
                            "input": {"taskId": "1", "status": "completed"},
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_tu_2",
                            "name": "TaskUpdate",
                            "input": {"taskId": "2", "status": "deleted"},
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_tu_3",
                            "name": "TaskUpdate",
                            "input": {
                                "taskId": "3",
                                "status": "in_progress",
                                "subject": "Update App component and props (~3m)",
                                "activeForm": "Updating App component and props",
                            },
                        },
                    ]
                },
            },
            # File changes via toolUseResult create & update.
            {
                "type": "user",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:03:00Z",
                "message": {"content": [{"type": "tool_result", "content": "Created"}]},
                "toolUseResult": {
                    "type": "create",
                    "filePath": created_file,
                    "content": "export const a = 1;\nexport const b = 2;\nexport const c = 3;\n",
                    "structuredPatch": [],
                },
            },
            {
                "type": "user",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:03:30Z",
                "message": {"content": [{"type": "tool_result", "content": "Updated"}]},
                "toolUseResult": {
                    "type": "update",
                    "filePath": updated_file,
                    "structuredPatch": [
                        {
                            "oldStart": 10,
                            "oldLines": 3,
                            "newStart": 10,
                            "newLines": 4,
                            "lines": [
                                " import React from 'react';",
                                "-const OLD = true;",
                                "+const NEW_A = true;",
                                "+const NEW_B = false;",
                                " export default App;",
                            ],
                        }
                    ],
                },
            },
            # File changes via mcp__ostk__fs_ops (single + batch ops + mkdir ignored).
            {
                "type": "assistant",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:04:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_fs_1",
                            "name": "mcp__ostk__fs_ops",
                            "input": {
                                "path": ostk_single_file,
                                "old_str": "const x = 1;\nconst y = 2;\n",
                                "new_str": "const x = 10;\nconst y = 2;\nconst z = 30;\n",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "tu_fs_2",
                            "name": "mcp__ostk__fs_ops",
                            "input": {
                                "ops": [
                                    {"op": "mkdir", "path": str(repo_dir / "src" / "dir")},
                                    {
                                        "method": "file.write",
                                        "path": ostk_batch_file,
                                        "new_str": "line1\nline2\n",
                                    },
                                ]
                            },
                        },
                    ]
                },
            },
            # Background Bash tasks: bg1 completes via <task-notification>, bg2 stops via TaskStop, bg3 stays running.
            {
                "type": "assistant",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:05:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_bg_1",
                            "name": "Bash",
                            "input": {
                                "command": "npm run test:unit",
                                "description": "Run unit test suite",
                                "run_in_background": True,
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "toolu_bg_2",
                            "name": "Bash",
                            "input": {
                                "command": "npm run dev",
                                "description": "Start dev server",
                                "run_in_background": True,
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "toolu_bg_3",
                            "name": "Bash",
                            "input": {
                                "command": "npx playwright test",
                                "description": "Run Playwright browser checks",
                                "run_in_background": True,
                            },
                        },
                    ]
                },
            },
            {
                "type": "user",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:05:02Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_bg_1",
                            "content": "Command running in background with ID: bgtask1",
                        }
                    ]
                },
                "toolUseResult": {
                    "backgroundTaskId": "bgtask1",
                    "backgroundOutputPath": "/tmp/bgtask1.output",
                },
            },
            {
                "type": "user",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:05:03Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_bg_2",
                            "content": "Command running in background with ID: bgtask2",
                        }
                    ]
                },
                "toolUseResult": {
                    "backgroundTaskId": "bgtask2",
                    "backgroundOutputPath": "/tmp/bgtask2.output",
                },
            },
            {
                "type": "user",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:05:04Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_bg_3",
                            "content": "Command running in background with ID: bgtask3",
                        }
                    ]
                },
                "toolUseResult": {
                    "backgroundTaskId": "bgtask3",
                    "backgroundOutputPath": "/tmp/bgtask3.output",
                },
            },
            {
                "type": "user",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:06:00Z",
                "message": {
                    "content": (
                        "<task-notification>\n"
                        "<task-id>bgtask1</task-id>\n"
                        "<tool-use-id>toolu_bg_1</tool-use-id>\n"
                        "<status>completed</status>\n"
                        "</task-notification>"
                    )
                },
            },
            {
                "type": "assistant",
                "cwd": str(repo_dir),
                "timestamp": "2026-12-31T17:06:30Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_stop_2",
                            "name": "TaskStop",
                            "input": {"task_id": "bgtask2"},
                        }
                    ]
                },
            },
        ],
    )

    res = native_ai_tasks.extract_session_artifacts_and_tasks("claude", CLAUDE_ID, transcript)

    assert res["key"] == f"claude:{CLAUDE_ID}"
    assert res["app_label"] == "Claude Code"
    assert res["provider"] == "claude"
    assert res["project"] == "pepper-runway"
    assert res["repo_path"] == str(repo_dir.resolve())

    plan = res["task_plan"]
    assert plan is not None
    assert plan["total"] == 3
    assert plan["completed"] == 1
    assert plan["in_progress"] == 1
    assert plan["pending"] == 1
    assert [t["id"] for t in plan["todos"]] == ["1", "3", "4"]
    assert [t["subject"] for t in plan["todos"]] == [
        "Create helper module",
        "Update App component and props",
        "Run unit tests",
    ]
    assert [t["status"] for t in plan["todos"]] == ["completed", "in_progress", "pending"]
    assert plan["current_step"] == "Updating App component and props"

    cf = res["changed_files"]
    assert cf["count"] == 4
    by_path = {f["path"]: f for f in cf["files"]}
    assert by_path[created_file] == {
        "path": created_file,
        "status": "created",
        "additions": 3,
        "deletions": 0,
    }
    assert by_path[updated_file] == {
        "path": updated_file,
        "status": "modified",
        "additions": 2,
        "deletions": 1,
    }
    assert by_path[ostk_single_file] == {
        "path": ostk_single_file,
        "status": "modified",
        "additions": 2,
        "deletions": 1,
    }
    assert by_path[ostk_batch_file] == {
        "path": ostk_batch_file,
        "status": "created",
        "additions": 2,
        "deletions": 0,
    }
    assert cf["additions"] == 9
    assert cf["deletions"] == 2

    assert res["background_tasks"] == [
        {
            "task_id": "bgtask3",
            "summary": "Run Playwright browser checks",
            "status": "running",
            "log_path": "/tmp/bgtask3.output",
        }
    ]


def test_claude_todowrite_replaces_current_checklist(sandbox_home: Path) -> None:
    repo_dir = sandbox_home / "repos" / "torios"
    repo_dir.mkdir(parents=True, exist_ok=True)
    transcript = _write_jsonl(
        sandbox_home / ".claude" / "projects" / "-repos-torios" / f"{CLAUDE_ID}.jsonl",
        [
            {
                "type": "user",
                "cwd": str(repo_dir),
                "message": {"content": "Refactor settings store"},
            },
            {
                "type": "assistant",
                "cwd": str(repo_dir),
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tw_1",
                            "name": "TodoWrite",
                            "input": {
                                "todos": [
                                    {"content": "Old first item (~1m)", "status": "pending"},
                                    {"content": "Old second item (~1m)", "status": "pending"},
                                ]
                            },
                        }
                    ]
                },
            },
            {
                "type": "assistant",
                "cwd": str(repo_dir),
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tw_2",
                            "name": "TodoWrite",
                            "input": {
                                "todos": [
                                    {
                                        "content": "Audit store callers (~2m)",
                                        "status": "completed",
                                        "activeForm": "Auditing store callers",
                                    },
                                    {
                                        "subject": "Write migration tests (~2m)",
                                        "status": "in_progress",
                                        "activeForm": "Writing migration tests",
                                    },
                                    {
                                        "content": "Run pytest (~1m)",
                                        "status": "pending",
                                    },
                                ]
                            },
                        }
                    ]
                },
            },
        ],
    )

    res = native_ai_tasks.extract_session_artifacts_and_tasks("claude", CLAUDE_ID, transcript)
    plan = res["task_plan"]
    assert plan is not None
    assert plan["total"] == 3
    assert plan["completed"] == 1
    assert plan["in_progress"] == 1
    assert plan["pending"] == 1
    assert [t["subject"] for t in plan["todos"]] == [
        "Audit store callers",
        "Write migration tests",
        "Run pytest",
    ]
    assert plan["current_step"] == "Writing migration tests"


def test_codex_replays_update_plan_and_plan_events_plus_file_changes(sandbox_home: Path) -> None:
    repo_dir = sandbox_home / "repos" / "torios"
    repo_dir.mkdir(parents=True, exist_ok=True)
    file_a = str(repo_dir / "api" / "a.py")
    file_b = str(repo_dir / "api" / "b.py")

    transcript = _write_jsonl(
        sandbox_home
        / ".codex"
        / "sessions"
        / "2026"
        / "12"
        / "31"
        / f"rollout-2026-12-31T17-00-00-{CODEX_ID}.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {
                    "id": CODEX_ID,
                    "cwd": str(repo_dir),
                    "source": "vscode",
                    "thread_source": "user",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T17:00:00Z",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "UserMessage",
                        "content": [{"type": "text", "text": "Audit Codex rollout extractor"}],
                    },
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-31T17:01:00Z",
                "payload": {
                    "type": "function_call",
                    "name": "update_plan",
                    "arguments": json.dumps(
                        {
                            "plan": [
                                {"step": "Read rollout schema (~1m)", "status": "completed"},
                                {"step": "Implement parser (~2m)", "status": "inProgress"},
                                {"step": "Run pytest (~1m)", "status": "pending"},
                            ]
                        }
                    ),
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T17:02:00Z",
                "payload": {
                    "type": "turn_plan_updated",
                    "plan": [
                        {"step": "Read rollout schema (~1m)", "status": "completed"},
                        {"step": "Implement parser (~2m)", "status": "completed"},
                        {"step": "Run pytest (~1m)", "status": "in_progress"},
                    ],
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T17:03:00Z",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "FileChange",
                        "changes": [
                            {
                                "path": file_a,
                                "kind": "update",
                                "diff": (
                                    "--- a/api/a.py\n"
                                    "+++ b/api/a.py\n"
                                    "@@ -1,2 +1,3 @@\n"
                                    " import os\n"
                                    "-OLD = 1\n"
                                    "+NEW = 2\n"
                                    "+EXTRA = 3\n"
                                ),
                            }
                        ],
                    },
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T17:04:00Z",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "McpToolCall",
                        "server": "ostk",
                        "tool": "fs_ops",
                        "status": "completed",
                        "arguments": {
                            "path": file_b,
                            "new_str": "x = 1\ny = 2\nz = 3\n",
                        },
                    },
                },
            },
        ],
    )

    res = native_ai_tasks.extract_session_artifacts_and_tasks("codex", CODEX_ID, transcript)

    assert res["key"] == f"codex:{CODEX_ID}"
    assert res["app_label"] == "Codex"
    assert res["provider"] == "codex"
    assert res["project"] == "torios"
    assert res["repo_path"] == str(repo_dir.resolve())

    plan = res["task_plan"]
    assert plan is not None
    assert plan["total"] == 3
    assert plan["completed"] == 2
    assert plan["in_progress"] == 1
    assert plan["pending"] == 0
    assert [t["status"] for t in plan["todos"]] == ["completed", "completed", "in_progress"]
    assert plan["current_step"] == "Run pytest"

    cf = res["changed_files"]
    assert cf["count"] == 2
    by_path = {f["path"]: f for f in cf["files"]}
    assert by_path[file_a] == {
        "path": file_a,
        "status": "modified",
        "additions": 2,
        "deletions": 1,
    }
    assert by_path[file_b] == {
        "path": file_b,
        "status": "created",
        "additions": 3,
        "deletions": 0,
    }
    assert cf["additions"] == 5
    assert cf["deletions"] == 1


def test_youros_chat_reads_upgraded_numbered_and_unnumbered_task_md(sandbox_home: Path) -> None:
    plans_root = sandbox_home / ".youros" / "plans"
    digest = hashlib.sha256(YOUROS_TAB_ID.encode("utf-8")).hexdigest()
    task_file = plans_root / "chat" / digest / "task.md"
    task_file.parent.mkdir(parents=True, exist_ok=True)
    task_file.write_text(
        "# Task: Polish Chat Header\n"
        "\n"
        "Progress: 1 of 3 steps done (33%), 2 left, ~4m remaining.\n"
        "\n"
        "## Header\n"
        "- [x] 1. Check compact mobile width (~1m)\n"
        "- [/] Tighten badge spacing (~2m)\n"
        "- [ ] 3. Run Vitest header checks (~2m)\n",
        encoding="utf-8",
    )

    res = native_ai_tasks.extract_session_artifacts_and_tasks(
        "youros",
        YOUROS_TAB_ID,
        youros_plans_root=plans_root,
    )
    assert res["key"] == f"youros:{YOUROS_TAB_ID}"
    assert res["app_label"] == "yourOS Chat"
    assert res["provider"] in ("claude", "gemini", "codex")
    plan = res["task_plan"]
    assert plan is not None
    assert plan["title"] == "Polish Chat Header"
    assert plan["summary"] == "1 of 3 steps done (33%), 2 left, ~4m remaining."
    assert (plan["total"], plan["completed"], plan["in_progress"], plan["pending"]) == (3, 1, 1, 1)
    assert plan["current_step"] == "Tighten badge spacing"
    assert plan["path"] == str(task_file)


def test_list_native_ai_task_sessions_filters_by_project_completion_and_invalidates_cache(
    sandbox_home: Path,
) -> None:
    repo_torios = sandbox_home / "repos" / "torios"
    repo_torios_wt = repo_torios / ".claude" / "worktrees" / "feat-wave"
    repo_pepper = sandbox_home / "repos" / "pepper-runway"
    repo_torios.mkdir(parents=True)
    repo_torios_wt.mkdir(parents=True)
    repo_pepper.mkdir(parents=True)

    # 1. Antigravity active session in torios
    ag_root = sandbox_home / ".gemini" / "antigravity"
    ag_root.mkdir(parents=True)
    conn = sqlite3.connect(ag_root / "conversation_summaries.db")
    conn.execute(
        "CREATE TABLE conversation_summaries (conversation_id text, title text, preview text, "
        "workspace_uris text, status text, last_modified_time datetime, "
        "parent_conversation_id text, killed numeric)"
    )
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?)",
        (
            AG_ID,
            "Wave 3B Antigravity Plan",
            "",
            json.dumps([f"file://{repo_torios}"]),
            "CASCADE_RUN_STATUS_RUNNING",
            "2026-12-31 17:58:00+00:00",
            "",
            0,
        ),
    )
    conn.commit()
    conn.close()

    ag_brain = ag_root / "brain" / AG_ID
    ag_task_md = ag_brain / "task.md"
    ag_task_md.parent.mkdir(parents=True, exist_ok=True)
    ag_task_md.write_text(
        "# Task: Wave 3B\n- [x] 1. Write tests (~2m)\n- [/] 2. Implement service (~2m)\n",
        encoding="utf-8",
    )
    _write_jsonl(
        ag_brain / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "USER_INPUT",
                "created_at": "t1",
                "content": "<USER_REQUEST>\nBuild Wave 3B\n</USER_REQUEST>",
            }
        ],
    )

    # 2. Claude Code active session inside a torios worktree (canonical repo_path -> repo_torios)
    _write_jsonl(
        sandbox_home / ".claude" / "projects" / "-repos-torios" / f"{CLAUDE_ID}.jsonl",
        [
            {
                "type": "user",
                "cwd": str(repo_torios_wt),
                "entrypoint": "cli",
                "timestamp": "2026-12-31T17:50:00Z",
                "message": {"content": "Fix worktree task sync"},
            },
            {
                "type": "assistant",
                "cwd": str(repo_torios_wt),
                "timestamp": "2026-12-31T17:51:00Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tc_wt_1",
                            "name": "TaskCreate",
                            "input": {
                                "subject": "Patch sync lock (~2m)",
                                "activeForm": "Patching sync lock",
                            },
                        }
                    ]
                },
            },
        ],
    )

    # 3. Codex COMPLETED session in pepper-runway
    _write_jsonl(
        sandbox_home
        / ".codex"
        / "sessions"
        / "2026"
        / "12"
        / "31"
        / f"rollout-2026-12-31T17-00-00-{CODEX_ID}.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {
                    "id": CODEX_ID,
                    "cwd": str(repo_pepper),
                    "source": "vscode",
                    "thread_source": "user",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T17:10:00Z",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "UserMessage",
                        "content": [{"type": "text", "text": "Finish outfit check"}],
                    },
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-31T17:12:00Z",
                "payload": {
                    "type": "function_call",
                    "name": "update_plan",
                    "arguments": json.dumps(
                        {"plan": [{"step": "Verify outfit (~1m)", "status": "completed"}]}
                    ),
                },
            },
        ],
    )

    chats = live_chats.list_chats(now=NOW)["chats"]
    assert len(chats) == 3

    # Default excludes completed sessions (Codex session is 1/1 completed).
    active_all = native_ai_tasks.list_native_ai_task_sessions(chats)
    assert {s["key"] for s in active_all} == {
        f"antigravity:{AG_ID}",
        f"claude:{CLAUDE_ID}",
    }

    # include_completed_sessions=True includes the completed Codex session.
    with_completed = native_ai_tasks.list_native_ai_task_sessions(
        chats, include_completed_sessions=True
    )
    assert {s["key"] for s in with_completed} == {
        f"antigravity:{AG_ID}",
        f"claude:{CLAUDE_ID}",
        f"codex:{CODEX_ID}",
    }

    # project_filter matches both basename ("torios") and canonical repo_path (str(repo_torios)).
    torios_by_name = native_ai_tasks.list_native_ai_task_sessions(
        chats, project_filter="torios", include_completed_sessions=True
    )
    assert {s["key"] for s in torios_by_name} == {
        f"antigravity:{AG_ID}",
        f"claude:{CLAUDE_ID}",
    }

    torios_by_path = native_ai_tasks.list_native_ai_task_sessions(
        chats, project_filter=str(repo_torios), include_completed_sessions=True
    )
    assert {s["key"] for s in torios_by_path} == {
        f"antigravity:{AG_ID}",
        f"claude:{CLAUDE_ID}",
    }

    pepper_only = native_ai_tasks.list_native_ai_task_sessions(
        chats, project_filter="pepper-runway", include_completed_sessions=True
    )
    assert [s["key"] for s in pepper_only] == [f"codex:{CODEX_ID}"]

    # Cache hit speed & sibling task.md invalidation check:
    t0 = time.perf_counter()
    cached_hit = native_ai_tasks.list_native_ai_task_sessions(
        chats, include_completed_sessions=True
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 25.0
    ag_before = next(s for s in cached_hit if s["source"] == "antigravity")
    assert ag_before["task_plan"]["completed"] == 1

    # Now update ONLY sibling task.md (transcript.jsonl untouched!) and ensure cache is never stale.
    ag_task_md.write_text(
        "# Task: Wave 3B\n"
        "- [x] 1. Write tests (~2m)\n"
        "- [x] 2. Implement service (~2m)\n"
        "- [/] 3. Verify pytest (~1m)\n",
        encoding="utf-8",
    )
    refreshed = native_ai_tasks.list_native_ai_task_sessions(
        chats, include_completed_sessions=True
    )
    ag_after = next(s for s in refreshed if s["source"] == "antigravity")
    assert ag_after["task_plan"]["completed"] == 2
    assert ag_after["task_plan"]["total"] == 3
    assert ag_after["task_plan"]["current_step"] == "Verify pytest"


def test_list_sessions_discovers_youros_skips_non_task_chats_and_disambiguates_same_basename_repos(
    sandbox_home: Path,
) -> None:
    alpha_app = sandbox_home / "work" / "alpha" / "app"
    beta_app = sandbox_home / "work" / "beta" / "app"
    alpha_app.mkdir(parents=True)
    beta_app.mkdir(parents=True)

    id_alpha = "11111111-1111-4111-8111-111111111111"
    id_beta = "22222222-2222-4222-8222-222222222222"
    id_no_tasks = "33333333-3333-4333-8333-333333333333"

    t_alpha = _write_jsonl(
        sandbox_home / ".claude" / "projects" / "-work-alpha-app" / f"{id_alpha}.jsonl",
        [
            {"type": "user", "cwd": str(alpha_app), "message": {"content": "Alpha feature"}},
            {
                "type": "assistant",
                "cwd": str(alpha_app),
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_a1",
                            "name": "TaskCreate",
                            "input": {"subject": "Alpha step (~1m)"},
                        }
                    ]
                },
            },
        ],
    )
    _write_jsonl(
        sandbox_home / ".claude" / "projects" / "-work-beta-app" / f"{id_beta}.jsonl",
        [
            {"type": "user", "cwd": str(beta_app), "message": {"content": "Beta feature"}},
            {
                "type": "assistant",
                "cwd": str(beta_app),
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_b1",
                            "name": "TaskCreate",
                            "input": {"subject": "Beta step (~1m)"},
                        }
                    ]
                },
            },
        ],
    )
    _write_jsonl(
        sandbox_home / ".claude" / "projects" / "-work-alpha-app" / f"{id_no_tasks}.jsonl",
        [{"type": "user", "cwd": str(alpha_app), "message": {"content": "Just a quick question"}}],
    )

    # Also write a yourOS Chat tab + task.md in YOUROS_HOME.
    yhome = sandbox_home / ".youros"
    yhome.mkdir(parents=True, exist_ok=True)
    (yhome / "chat_history.json").write_text(
        json.dumps(
            {
                "tabs": [
                    {
                        "id": YOUROS_TAB_ID,
                        "name": "Header Redesign",
                        "archived": False,
                        "messages": [
                            {
                                "role": "assistant",
                                "content": "Working",
                                "execution_providers": ["gemini"],
                            }
                        ],
                    }
                ],
                "active_tab_id": YOUROS_TAB_ID,
            }
        ),
        encoding="utf-8",
    )
    digest = hashlib.sha256(YOUROS_TAB_ID.encode("utf-8")).hexdigest()
    youros_task_md = yhome / "plans" / "chat" / digest / "task.md"
    youros_task_md.parent.mkdir(parents=True, exist_ok=True)
    youros_task_md.write_text(
        "# Task: Header Redesign\n- [/] 1. Align status pills (~2m)\n",
        encoding="utf-8",
    )

    chats = live_chats.list_chats(now=NOW)["chats"]
    # Append an unsupported gemini-cli row to verify it is ignored cleanly.
    chats_with_extra = [*chats, {"source": "gemini-cli", "id": "01c7392f-047e-466a-9275-afe41716be01"}]

    all_sessions = native_ai_tasks.list_native_ai_task_sessions(chats_with_extra)
    assert {s["key"] for s in all_sessions} == {
        f"claude:{id_alpha}",
        f"claude:{id_beta}",
        f"youros:{YOUROS_TAB_ID}",
    }
    youros_entry = next(s for s in all_sessions if s["source"] == "youros")
    assert youros_entry["provider"] == "gemini"
    assert youros_entry["app_label"] == "yourOS Chat"

    # Full repo_path filter distinguishes alpha/app from beta/app, while basename "app" matches both.
    only_alpha = native_ai_tasks.list_native_ai_task_sessions(
        chats_with_extra, project_filter=str(alpha_app)
    )
    assert [s["key"] for s in only_alpha] == [f"claude:{id_alpha}"]

    both_apps = native_ai_tasks.list_native_ai_task_sessions(
        chats_with_extra, project_filter="app"
    )
    assert {s["key"] for s in both_apps} == {f"claude:{id_alpha}", f"claude:{id_beta}"}

    # Spy check: repeated call with unchanged file mtime_ns + size performs zero re-extractions.
    with patch.object(
        native_ai_tasks, "_extract_claude", wraps=native_ai_tasks._extract_claude
    ) as spy_claude:
        res_cached = native_ai_tasks.extract_session_artifacts_and_tasks("claude", id_alpha, t_alpha)
        assert spy_claude.call_count == 0
        assert res_cached["task_plan"]["total"] == 1

        # Appending a new TaskCreate changes size/mtime_ns and immediately invalidates the cache.
        with open(t_alpha, "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "type": "assistant",
                        "cwd": str(alpha_app),
                        "message": {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "tu_a2",
                                    "name": "TaskCreate",
                                    "input": {"subject": "Alpha second step (~2m)"},
                                }
                            ]
                        },
                    }
                )
                + "\n"
            )
        res_updated = native_ai_tasks.extract_session_artifacts_and_tasks("claude", id_alpha, t_alpha)
        assert spy_claude.call_count == 1
        assert res_updated["task_plan"]["total"] == 2


def test_codex_plan_update_multi_edit_accumulation_and_exact_schema_keys(
    sandbox_home: Path,
) -> None:
    repo_dir = sandbox_home / "repos" / "torios"
    repo_dir.mkdir(parents=True, exist_ok=True)
    target_file = str(repo_dir / "api" / "services" / "widget.py")
    obsolete_file = str(repo_dir / "api" / "services" / "old.py")

    transcript = _write_jsonl(
        sandbox_home
        / ".codex"
        / "sessions"
        / "2026"
        / "12"
        / "31"
        / f"rollout-2026-12-31T18-00-00-{CODEX_ID}.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {"id": CODEX_ID, "cwd": str(repo_dir), "source": "vscode"},
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-31T18:01:00Z",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "update_plan",
                    "input": {
                        "explanation": "Initial plan",
                        "plan": [{"step": "Draft widget (~2m)", "status": "inProgress"}],
                    },
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T18:02:00Z",
                "payload": {
                    "type": "plan_update",
                    "explanation": "Widget drafted, cleaning up old module",
                    "plan": [
                        {"step": "Draft widget (~2m)", "status": "completed"},
                        {"step": "Remove old module (~1m)", "status": "in_progress"},
                    ],
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T18:02:10Z",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "FileChange",
                        "changes": [
                            {
                                "path": target_file,
                                "kind": {"type": "add"},
                                "diff": "+line1\n+line2\n+line3\n",
                            }
                        ],
                    },
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-31T18:02:30Z",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "FileChange",
                        "changes": [
                            {
                                "path": target_file,
                                "kind": {"type": "update"},
                                "diff": "-line2\n+line2_new\n+line4\n",
                            },
                            {
                                "path": obsolete_file,
                                "kind": {"type": "delete"},
                                "diff": "-legacy1\n-legacy2\n",
                            },
                        ],
                    },
                },
            },
        ],
    )

    res = native_ai_tasks.extract_session_artifacts_and_tasks("codex", CODEX_ID, transcript)

    assert set(res.keys()) == {
        "key",
        "source",
        "session_id",
        "app_label",
        "provider",
        "project",
        "repo_path",
        "title",
        "task_plan",
        "changed_files",
        "artifacts",
        "background_tasks",
    }
    assert res["task_plan"] is not None
    assert set(res["task_plan"].keys()) == {
        "title",
        "summary",
        "total",
        "completed",
        "in_progress",
        "pending",
        "current_step",
        "todos",
        "markdown",
        "path",
        "updated_at",
    }
    assert res["task_plan"]["summary"] == "Widget drafted, cleaning up old module"
    assert res["task_plan"]["current_step"] == "Remove old module"

    by_path = {f["path"]: f for f in res["changed_files"]["files"]}
    # Created first then updated preserves "created" status and sums additions/deletions.
    assert by_path[target_file] == {
        "path": target_file,
        "status": "created",
        "additions": 5,
        "deletions": 1,
    }
    assert by_path[obsolete_file] == {
        "path": obsolete_file,
        "status": "deleted",
        "additions": 0,
        "deletions": 2,
    }
    assert res["changed_files"]["count"] == 2
    assert res["changed_files"]["additions"] == 5
    assert res["changed_files"]["deletions"] == 3


def test_zero_em_dashes_in_service_and_test_files() -> None:
    repo_api = Path(__file__).resolve().parent.parent
    service_path = repo_api / "services" / "native_ai_tasks.py"
    test_path = Path(__file__).resolve()
    assert "\u2014" not in service_path.read_text(encoding="utf-8")
    assert "\u2014" not in test_path.read_text(encoding="utf-8")
