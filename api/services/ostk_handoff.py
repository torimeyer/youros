"""Cross-runtime agent and task handoff built on native ostk handoff and work activate (->3095).

Reuses the exact git worktree, branch, and save-point base SHA across Claude and Gemini
subagents while carrying cryptographic git commits, failing test audit entries, and
pinned architectural decisions in the handoff brief.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Optional

from services import spawn_pipeline
from services.cli_paths import resolve_cli_binary
from services.event_bus import AGENT_COMPLETED, AGENT_DELTA, AGENT_SPAWNED, bus as _event_bus
from services.policy_enforcement import get_claude_cli_permission_flags
from services.runtime_provider import (
    SpawnNotSupportedError,
    SpawnRequest,
    SpawnResult,
)
from services.youros_paths import youros_home

logger = logging.getLogger(__name__)

_claude_handoff_tasks: set[asyncio.Task[Any]] = set()
_inflight_handoff_sources: set[str] = set()

_GIT_STRIP_ENV_KEYS = frozenset({
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
})

_CLAUDE_STRIP_ENV_KEYS = frozenset({
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_API_KEY",
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_ENTRYPOINT",
    "AI_AGENT",
})

_TEST_CMD_RE = re.compile(
    r"(?:\bpytest\b|\bvitest\b|run-vitest\.sh|\bnpm\s+(?:run\s+)?test\b|\btsc\s+-b\b|\bcargo\s+test\b|\bgo\s+test\b)"
)

def _normalize_context_pages(
    context_pages: Optional[list[str]],
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw_name in context_pages or []:
        if not isinstance(raw_name, str):
            raise ValueError("Context page names must be strings.")
        cleaned = raw_name.strip()
        if not cleaned:
            continue
        if cleaned.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
            raise ValueError(f"Invalid context page name: {raw_name!r}")
        if cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)

    return ordered


def _normalize_task_num(raw_task_id: Optional[str]) -> str:
    if not raw_task_id:
        return ""
    return re.sub(r"^(?:\u2192|->|#|t-)+", "", str(raw_task_id).strip())


def _find_claude_binary() -> Optional[str]:
    return resolve_cli_binary("claude")


def _build_claude_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _CLAUDE_STRIP_ENV_KEYS}
    return env


def _mint_handoff_agent_name(
    existing_names: set[str],
    source_agent: Optional[str],
    task_num: str,
    target_runtime: str,
) -> str:
    if source_agent:
        base = re.sub(r"-to-(?:gemini|claude|codex)(?:-\d+)?$", "", source_agent)
        stem = f"{base}-to-{target_runtime}"
    elif task_num:
        stem = f"task-{task_num}-{target_runtime}"
    else:
        stem = f"handoff-{target_runtime}"

    if stem not in existing_names:
        return stem
    idx = 2
    while f"{stem}-{idx}" in existing_names:
        idx += 1
    return f"{stem}-{idx}"


def _find_latest_agent_for_task(
    agent_metadata: dict[str, dict],
    task_num: str,
) -> tuple[Optional[str], Optional[dict]]:
    if not task_num:
        return None, None
    best_name: Optional[str] = None
    best_meta: Optional[dict] = None
    for name, meta in reversed(list(agent_metadata.items())):
        if not isinstance(meta, dict):
            continue
        cand_tid = _normalize_task_num(meta.get("task_id"))
        cand_nid = _normalize_task_num(meta.get("needle_id"))
        cand_extra = [_normalize_task_num(x) for x in (meta.get("needle_ids") or [])]
        if task_num in {cand_tid, cand_nid, *cand_extra}:
            best_name = name
            best_meta = meta
            break
    return best_name, best_meta


def _run_ostk_handoff(
    target_cwd: Path,
    target_arg: str,
    transition_text: str,
) -> dict[str, Any]:
    cmd = ["ostk", "handoff", target_arg, f"--transition={transition_text}", "--json"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(target_cwd),
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        raw_out = (proc.stdout or "").strip()
        parsed: Any = None
        if raw_out:
            try:
                parsed = json.loads(raw_out)
            except json.JSONDecodeError:
                parsed = {"raw": raw_out[:1000]}
        return {
            "invoked": True,
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "envelope": parsed,
            "stderr": (proc.stderr or "").strip()[:500],
        }
    except Exception as exc:
        logger.debug("ostk_handoff.cli_degraded cwd=%s err=%s", target_cwd, exc)
        return {
            "invoked": True,
            "ok": False,
            "returncode": -1,
            "envelope": None,
            "stderr": str(exc)[:300],
        }


def _run_ostk_work_activate(target_cwd: Path, task_num: str) -> dict[str, Any]:
    if not task_num:
        return {"invoked": False, "ok": False, "briefing": ""}
    cmd = ["ostk", "work", "activate", f"\u2192{task_num}"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(target_cwd),
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        return {
            "invoked": True,
            "ok": proc.returncode == 0,
            "briefing": (proc.stdout or "").strip()[:2000],
            "stderr": (proc.stderr or "").strip()[:300],
        }
    except Exception as exc:
        logger.debug("ostk_handoff.work_activate_degraded cwd=%s err=%s", target_cwd, exc)
        return {
            "invoked": True,
            "ok": False,
            "briefing": "",
            "stderr": str(exc)[:300],
        }


def _collect_worktree_git_log(target_cwd: Path, base_sha: Optional[str]) -> tuple[str, str]:
    """Return (head_sha, git_log_oneline)."""
    head_sha = ""
    git_log = ""
    if not target_cwd.is_dir():
        return head_sha, git_log
    try:
        hp = subprocess.run(
            ["git", "-C", str(target_cwd), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if hp.returncode == 0 and hp.stdout.strip():
            head_sha = hp.stdout.strip()
    except Exception:
        pass

    try:
        log_args = (
            ["git", "-C", str(target_cwd), "log", "--oneline", f"{base_sha}..HEAD"]
            if base_sha
            else ["git", "-C", str(target_cwd), "log", "-n", "5", "--oneline"]
        )
        lp = subprocess.run(
            log_args,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if lp.returncode == 0 and lp.stdout.strip():
            git_log = lp.stdout.strip()[:2000]
    except Exception:
        pass
    return head_sha, git_log


def _clean_readonly_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_STRIP_ENV_KEYS}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _agent_process_is_live(
    source_agent_name: Optional[str],
    source_meta: Optional[dict[str, Any]] = None,
) -> bool:
    """Return True when the source agent still has a live running process."""
    if not source_agent_name:
        return False
    from routers import agents as agents_mod
    from services.process_control import find_pids_matching
    from services.spawn_isolation import _agent_process_is_live as _iso_is_live, is_agent_starting

    if is_agent_starting(source_agent_name):
        return True
    if _iso_is_live(source_agent_name):
        return True
    if isinstance(source_meta, dict) and source_agent_name not in agents_mod.agent_metadata:
        try:
            pid = int(source_meta.get("pid") or 0)
        except (TypeError, ValueError):
            return False
        if pid <= 0 or not agents_mod._is_pid_alive(pid):
            return False
        if source_meta.get("status") == "running":
            return True
        wt = str(source_meta.get("worktree_path") or "")
        return agents_mod._is_pid_my_child(pid) or (bool(wt) and pid in find_pids_matching(wt))
    return False


def _infer_source_runtime(source_meta: Optional[dict[str, Any]]) -> Optional[str]:
    if not isinstance(source_meta, dict):
        return None
    explicit = str(source_meta.get("runtime") or source_meta.get("actual_provider") or "").strip().lower()
    if explicit in {"claude", "codex", "gemini"}:
        return explicit
    src_tag = str(source_meta.get("source") or "").strip().lower()
    model_tag = str(source_meta.get("model") or "").strip().lower()
    if "codex" in src_tag or "codex" in model_tag:
        return "codex"
    if "gemini" in src_tag or "gemini" in model_tag:
        return "gemini"
    if "claude" in src_tag or "claude" in model_tag or model_tag in {"sonnet", "opus", "haiku"}:
        return "claude"
    return None


def _collect_uncommitted_files(target_cwd: Path) -> list[dict[str, str]]:
    """Inspect uncommitted modified, added, untracked, deleted, and renamed files read-only."""
    if not target_cwd.is_dir():
        return []
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(target_cwd),
                "-c",
                "core.quotePath=false",
                "status",
                "--porcelain=v1",
                "-uall",
            ],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            env=_clean_readonly_git_env(),
        )
    except Exception:
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []

    items: list[dict[str, str]] = []
    for raw_line in proc.stdout.splitlines():
        if len(raw_line) < 4:
            continue
        xy = raw_line[:2]
        path_part = raw_line[3:].strip()
        if " -> " in path_part and ("R" in xy or "C" in xy):
            path_part = path_part.split(" -> ", 1)[1].strip()
        if not path_part:
            continue
        if "?" in xy:
            kind = "untracked"
        elif "D" in xy:
            kind = "deleted"
        elif "R" in xy:
            kind = "renamed"
        elif "A" in xy:
            kind = "added"
        else:
            kind = "modified"
        items.append({"path": path_part, "status": kind, "xy": xy})
    return items


def _resolve_last_known_commit(
    resolved_repo: Path,
    branch_name: Optional[str],
    source_meta: Optional[dict[str, Any]],
    base_sha: Optional[str],
) -> Optional[str]:
    """Find the most recent commit SHA for a missing worktree from branch ref, metadata, or repo HEAD."""
    candidates: list[str] = []
    if branch_name:
        candidates.append(f"refs/heads/{branch_name}")
        candidates.append(branch_name)
    meta_head = str((source_meta or {}).get("head_sha") or "").strip()
    if meta_head:
        candidates.append(meta_head)
    if base_sha:
        candidates.append(base_sha)
    candidates.append("HEAD")

    if resolved_repo.is_dir():
        env = _clean_readonly_git_env()
        for ref in candidates:
            try:
                rp = subprocess.run(
                    ["git", "-C", str(resolved_repo), "rev-parse", "--verify", f"{ref}^{{commit}}"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                    env=env,
                )
                if rp.returncode == 0 and rp.stdout.strip():
                    return rp.stdout.strip()
            except Exception:
                continue
    return meta_head or base_sha or None


def _normalize_findings_list(
    open_findings: Optional[list[Any]],
    source_meta: Optional[dict[str, Any]],
    resolved_repo: Path,
    branch_name: Optional[str],
) -> list[str]:
    raw_items: list[Any] = []
    if open_findings is not None:
        raw_items = list(open_findings)
    elif isinstance((source_meta or {}).get("open_findings"), list):
        raw_items = list((source_meta or {}).get("open_findings") or [])
    elif branch_name and resolved_repo.is_dir():
        try:
            from services.review_gate import load_record

            rec = load_record(resolved_repo, branch_name)
            if isinstance(rec, dict) and isinstance(rec.get("findings"), list):
                raw_items = list(rec["findings"])
        except Exception:
            raw_items = []

    formatted: list[str] = []
    for item in raw_items:
        if isinstance(item, dict):
            msg = str(
                item.get("message")
                or item.get("summary")
                or item.get("title")
                or json.dumps(item, ensure_ascii=False)
            ).strip()
        else:
            msg = str(item or "").strip()
        if msg:
            formatted.append(msg)
    return formatted


def _normalize_checks_list(
    outstanding_checks: Optional[list[str]],
    source_meta: Optional[dict[str, Any]],
) -> list[str]:
    raw_checks = (
        list(outstanding_checks)
        if outstanding_checks is not None
        else list((source_meta or {}).get("outstanding_checks") or [])
    )
    return [str(c).strip() for c in raw_checks if str(c or "").strip()]


def _collect_latest_failing_test(repo_root: Path, worktree_path: Optional[Path]) -> str:
    candidates: list[Path] = []
    if worktree_path is not None:
        candidates.append(worktree_path / ".ostk" / "audit.jsonl")
    candidates.append(repo_root / ".ostk" / "audit.jsonl")

    latest_failure = ""
    seen: set[Path] = set()
    for audit_file in candidates:
        if not audit_file.is_file():
            continue
        try:
            resolved = audit_file.resolve()
        except OSError:
            resolved = audit_file
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            lines = audit_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            cmd_str = ""
            for k in ("cmd", "command", "shell_command"):
                v = entry.get(k)
                if isinstance(v, str) and v.strip():
                    cmd_str = v.strip()
                    break
            if not cmd_str or not _TEST_CMD_RE.search(cmd_str):
                continue
            rc = entry.get("exit_code")
            if rc is None:
                rc = entry.get("returncode")
            if rc is not None and int(rc) != 0:
                detail = str(
                    entry.get("stderr")
                    or entry.get("output")
                    or entry.get("error")
                    or ""
                ).strip()
                snippet = f" ({detail[:400]})" if detail else ""
                latest_failure = f"Command `{cmd_str}` exited {rc}{snippet}"
    return latest_failure


def _collect_pinned_decisions(repo_root: Path) -> list[str]:
    decisions_path = youros_home() / "memory" / "decisions.jsonl"
    if not decisions_path.is_file():
        return []
    repo_str = str(repo_root.resolve())
    items: list[str] = []
    try:
        for raw_line in decisions_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            entry_repo = str(entry.get("repo_root") or "").strip()
            if entry_repo:
                try:
                    if str(Path(entry_repo).resolve()) != repo_str:
                        continue
                except Exception:
                    continue
            key = str(entry.get("key") or "").strip()
            val = str(entry.get("value") or "").strip()
            reason = str(entry.get("reason") or "").strip()
            if key and val:
                suffix = f" (reason: {reason})" if reason else ""
                items.append(f"- {key} = {val}{suffix}")
    except OSError:
        return []
    return items[-10:]


def _compose_handoff_prompt(
    *,
    source_agent: Optional[str],
    source_runtime: Optional[str],
    target_runtime: str,
    task_id: Optional[str],
    transition_note: Optional[str],
    worktree_path: Path,
    branch_name: Optional[str],
    base_sha: Optional[str],
    head_sha: str,
    git_log: str,
    ostk_handoff_info: dict[str, Any],
    work_activate_info: dict[str, Any],
    latest_failing_test: str,
    pinned_decisions: list[str],
    prior_prompt: str,
    context_pages: Optional[list[str]] = None,
    uncommitted_files: Optional[list[dict[str, str]]] = None,
    spec_revision: Optional[str] = None,
    open_findings: Optional[list[str]] = None,
    outstanding_checks: Optional[list[str]] = None,
) -> str:
    sections: list[str] = [
        f"[CROSS-RUNTIME HANDOFF -> {target_runtime.upper()}]",
        (
            f"You are continuing work handed off from "
            f"{source_agent or 'prior session'}"
            f"{f' ({source_runtime})' if source_runtime else ''}."
        ),
        (
            f"Reused Git Worktree: {worktree_path}\n"
            f"Branch: {branch_name or 'HEAD'}\n"
            f"Save-Point Base SHA: {base_sha or 'unknown'}\n"
            f"Current HEAD SHA: {head_sha or 'unknown'}\n"
            "IMPORTANT: Do NOT reset or discard existing commits or uncommitted files in this folder. Build directly on top of the current state."
        ),
    ]
    if task_id:
        sections.append(f"Task ID: {task_id}")
    if spec_revision:
        sections.append(f"Current Plan Version: {spec_revision}")
    if transition_note:
        sections.append(f"Transition Instructions:\n{transition_note.strip()}")
    if context_pages and (
        not transition_note
        or "Pinned ostk context pages (load via ostk context-load <name>):" not in transition_note
    ):
        pointer_lines = [f"- ostk context-load {page}" for page in context_pages]
        sections.append(
            "Pinned ostk context pages (load via ostk context-load <name>):\n"
            + "\n".join(pointer_lines)
        )
    if uncommitted_files:
        file_lines = [f"- {entry['path']} ({entry['status']})" for entry in uncommitted_files]
        sections.append(
            "Uncommitted files currently in this folder (inspect before editing; "
            "do not assume who changed them, and do not reset or discard them):\n"
            + "\n".join(file_lines)
        )
    if open_findings:
        sections.append(
            "Open Findings:\n" + "\n".join(f"- {finding}" for finding in open_findings)
        )
    if outstanding_checks:
        sections.append(
            "Outstanding Checks:\n" + "\n".join(f"- {chk}" for chk in outstanding_checks)
        )
    if git_log:
        sections.append(f"Existing Commits Ahead of Base:\n{git_log}")
    if work_activate_info.get("briefing"):
        sections.append(f"ostk work activate Briefing:\n{work_activate_info['briefing']}")
    if ostk_handoff_info.get("envelope"):
        sections.append(
            f"ostk handoff Kernel Envelope:\n{json.dumps(ostk_handoff_info['envelope'], ensure_ascii=False)}"
        )
    if latest_failing_test:
        sections.append(f"Latest Failing Test Receipt (.ostk/audit.jsonl):\n{latest_failing_test}")
    if pinned_decisions:
        sections.append("Pinned Architectural Decisions:\n" + "\n".join(pinned_decisions))
    if prior_prompt:
        sections.append(f"Original Task Brief:\n{prior_prompt[:1500]}")
    return "\n\n".join(sections)


async def _spawn_claude_reusing_worktree(req: SpawnRequest) -> SpawnResult:
    """Spawn a Claude CLI subagent directly inside an existing reused worktree."""
    import routers.agents as agents_mod

    claude_bin = _find_claude_binary()
    if not claude_bin:
        raise SpawnNotSupportedError(
            "Claude CLI binary was not found on this machine. "
            "Install Claude Code or switch your target runtime to Gemini in Settings."
        )

    extra = dict(req.extra or {})
    repo_root = spawn_pipeline.resolve_target_repo(req.repo_path)
    wt_raw = extra.get("reuse_worktree_path")
    worktree_path = Path(str(wt_raw)).expanduser().resolve() if wt_raw else repo_root
    branch_name = extra.get("reuse_branch_name") or extra.get("branch_name")
    base_sha = req.base_sha or extra.get("base_sha")

    resolved_model = req.model or "claude-sonnet-4-6"
    if resolved_model in {"", "default", "gemini", "gemini-3.1-pro"}:
        resolved_model = "claude-sonnet-4-6"

    composed_prompt = req.prompt or ""
    try:
        mailbox_short = agents_mod.agent_mailbox_instruction_short(req.name, model=resolved_model)
        if mailbox_short:
            composed_prompt = f"{composed_prompt}\n\n{mailbox_short}"
    except Exception:
        pass

    cmd: list[str] = [
        claude_bin,
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        *get_claude_cli_permission_flags(),
        "--model",
        resolved_model,
        composed_prompt,
    ]

    proc_env = spawn_pipeline.build_short_socket_env(
        _build_claude_env(),
        worktree_path,
        req.name,
    )
    proc_env["CLAUDE_PROJECT_DIR"] = str(worktree_path)

    safe_name = spawn_pipeline._safe_agent_slug(req.name)
    transcripts_dir = youros_home() / "transcripts"
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = transcripts_dir / f"{safe_name}.jsonl"
    transcript_path.touch()

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(worktree_path),
        env=proc_env,
        start_new_session=True,
    )
    pid = getattr(proc, "pid", None)
    now_iso = datetime.now(timezone.utc).isoformat()

    meta_record: dict[str, Any] = {
        "status": "running",
        "spawned_at": now_iso,
        "last_heartbeat_at": now_iso,
        "model": resolved_model,
        "runtime": "claude",
        "budget": str(req.budget),
        "tokens_used": 0,
        "source": str(extra.get("source") or "handoff"),
        "isolation": "worktree",
        "repo_path": str(repo_root),
        "worktree_path": str(worktree_path),
        "branch_name": branch_name,
        "worktree_branch": branch_name,
        "base_sha": base_sha,
        "pid": pid,
        "transcript_path": str(transcript_path),
        "transcript_path_source": "caller",
        "prompt": (req.prompt or "")[:4000],
    }
    if extra.get("task_id"):
        meta_record["task_id"] = extra["task_id"]
    if extra.get("needle_id"):
        meta_record["needle_id"] = extra["needle_id"]
    if extra.get("handed_off_from"):
        meta_record["handed_off_from"] = extra["handed_off_from"]
    if extra.get("locks"):
        meta_record["locks"] = list(extra["locks"])

    from services.spawn_isolation import agent_process_ended

    agents_mod.agent_metadata[req.name] = meta_record
    agents_mod.active_agents[req.name] = proc

    announced = asyncio.Event()

    async def _watch_claude_handoff() -> None:
        try:
            if proc.stdout is not None:
                with open(transcript_path, "ab") as tfh:
                    while True:
                        line = await proc.stdout.readline()
                        if not line:
                            break
                        tfh.write(line)
                        if not line.endswith(b"\n"):
                            tfh.write(b"\n")
                        tfh.flush()
            if proc.stderr is not None:
                await proc.stderr.read()
            rc = await proc.wait()
        except Exception:
            rc = getattr(proc, "returncode", 1) or 1

        done_iso = datetime.now(timezone.utc).isoformat()
        final_status = "completed" if rc == 0 else "failed"
        agent_process_ended(req.name, proc)
        live = agents_mod.agent_metadata.get(req.name)
        if (live or {}).get("pid") == pid and live.get("status") == "running":
            live["status"] = final_status
            live["completed_at"] = done_iso
            live["last_heartbeat_at"] = done_iso
            live["exit_code"] = rc
        await announced.wait()
        await _event_bus.publish(AGENT_DELTA, {"name": req.name, "status": final_status, "terminal": True})
        await _event_bus.publish(
            AGENT_COMPLETED,
            {"name": req.name, "status": final_status, "runtime": "claude", "exit_code": rc},
        )

    watcher = asyncio.create_task(_watch_claude_handoff())
    _claude_handoff_tasks.add(watcher)
    watcher.add_done_callback(_claude_handoff_tasks.discard)

    try:
        await _event_bus.publish(
            AGENT_SPAWNED,
            {
                "name": req.name,
                "runtime": "claude",
                "model": resolved_model,
                "status": "running",
                "pid": pid,
                "worktree_path": str(worktree_path),
            },
        )
        await _event_bus.publish(AGENT_DELTA, {"name": req.name, "status": "running"})
    finally:
        announced.set()

    return SpawnResult(
        name=req.name,
        pid=pid,
        status="running",
        worktree_path=str(worktree_path),
        transcript_path=str(transcript_path),
        branch_name=branch_name,
        base_sha=base_sha,
        repo_path=str(repo_root),
        detail={
            "result": f"Agent '{req.name}' spawned on Claude via handoff",
            "name": req.name,
            "pid": pid,
            "status": "running",
            "runtime": "claude",
            "model": resolved_model,
            "transcript": str(transcript_path),
            "worktree_path": str(worktree_path),
            "branch_name": branch_name,
            "base_sha": base_sha,
            "repo_path": str(repo_root),
        },
    )


def build_handoff_preview(
    *,
    target_runtime: str,
    agent_name: Optional[str] = None,
    task_id: Optional[str] = None,
    transition_note: Optional[str] = None,
    repo_path: Optional[str] = None,
    worktree_path: Optional[str] = None,
    expected_worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    base_sha: Optional[str] = None,
    context_pages: Optional[list[str]] = None,
    spec_revision: Optional[str] = None,
    open_findings: Optional[list[Any]] = None,
    outstanding_checks: Optional[list[str]] = None,
    workflow_run_id: Optional[str] = None,
    run_limit_reserved: bool = False,
) -> dict[str, Any]:
    """Read-only preview of what Resume Work / Choose AI will send to ``target_runtime``.

    Touches nothing on disk and spawns no subprocesses.
    """
    import routers.agents as agents_mod

    norm_runtime = str(target_runtime or "").strip().lower()
    if norm_runtime not in {"gemini", "claude", "codex"}:
        raise ValueError(
            f"Unsupported target_runtime {target_runtime!r}; expected 'gemini', 'claude', or 'codex'."
        )

    effective_context_pages = _normalize_context_pages(context_pages)
    source_agent: Optional[str] = None
    source_meta: Optional[dict[str, Any]] = None

    if agent_name:
        canonical = agents_mod._resolve_agent_name(agent_name)
        source_meta = agents_mod.agent_metadata.get(canonical)
        if source_meta is None and not (worktree_path or expected_worktree_path):
            raise LookupError(f"Agent {agent_name!r} not found")
        source_agent = canonical
    elif task_id:
        tnum = _normalize_task_num(task_id)
        source_agent, source_meta = _find_latest_agent_for_task(agents_mod.agent_metadata, tnum)

    effective_task_id = (
        task_id
        or (source_meta or {}).get("task_id")
        or (source_meta or {}).get("needle_id")
    )
    explicit_repo = repo_path or (source_meta or {}).get("repo_path")
    resolved_repo = spawn_pipeline.resolve_target_repo(explicit_repo)

    recorded_wt = expected_worktree_path or worktree_path or (source_meta or {}).get("worktree_path")
    effective_branch = (
        branch_name
        or (source_meta or {}).get("branch_name")
        or (source_meta or {}).get("worktree_branch")
    )
    effective_base_sha = base_sha or (source_meta or {}).get("base_sha")

    already_running = bool(source_agent and _agent_process_is_live(source_agent, source_meta))
    if not already_running and isinstance(source_meta, dict):
        prev_ho = source_meta.get("handed_off_to")
        if prev_ho and _agent_process_is_live(str(prev_ho)):
            already_running = True

    wt_missing = bool(recorded_wt and not Path(str(recorded_wt)).expanduser().exists())
    last_commit = _resolve_last_known_commit(
        resolved_repo, effective_branch, source_meta, effective_base_sha
    )

    if recorded_wt and not wt_missing:
        wt_dir = Path(str(recorded_wt)).expanduser().resolve()
        head_sha, git_log = _collect_worktree_git_log(wt_dir, effective_base_sha)
        uncommitted = _collect_uncommitted_files(wt_dir)
        latest_fail = _collect_latest_failing_test(resolved_repo, wt_dir)
    else:
        wt_dir = resolved_repo
        head_sha, git_log = (last_commit or "", "")
        uncommitted = []
        latest_fail = _collect_latest_failing_test(resolved_repo, None)

    pinned = _collect_pinned_decisions(resolved_repo)
    source_runtime = _infer_source_runtime(source_meta)
    prior_prompt = str((source_meta or {}).get("prompt") or "")
    effective_spec_rev = (
        spec_revision
        or str(
            (source_meta or {}).get("spec_revision")
            or (source_meta or {}).get("plan_version")
            or ""
        ).strip()
        or None
    )
    norm_findings = _normalize_findings_list(open_findings, source_meta, resolved_repo, effective_branch)
    norm_checks = _normalize_checks_list(outstanding_checks, source_meta)

    prompt_preview = _compose_handoff_prompt(
        source_agent=source_agent,
        source_runtime=source_runtime,
        target_runtime=norm_runtime,
        task_id=str(effective_task_id) if effective_task_id else None,
        transition_note=transition_note,
        worktree_path=wt_dir,
        branch_name=effective_branch,
        base_sha=effective_base_sha,
        head_sha=head_sha,
        git_log=git_log,
        ostk_handoff_info={},
        work_activate_info={},
        latest_failing_test=latest_fail,
        pinned_decisions=pinned,
        prior_prompt=prior_prompt,
        context_pages=effective_context_pages,
        uncommitted_files=uncommitted,
        spec_revision=effective_spec_rev,
        open_findings=norm_findings,
        outstanding_checks=norm_checks,
    )

    goal = (
        (transition_note or "").strip()
        or str((source_meta or {}).get("task") or "").strip()
        or prior_prompt[:300]
    )
    commits = [line for line in git_log.splitlines() if line.strip()] if git_log else []
    requires_new_ai_consent = bool(source_runtime and norm_runtime != source_runtime)

    return {
        "target_runtime": norm_runtime,
        "from_agent": source_agent,
        "from_runtime": source_runtime,
        "requires_new_ai_consent": requires_new_ai_consent,
        "already_running": already_running,
        "active_agent": source_agent if already_running else None,
        "worktree_missing": wt_missing,
        "missing_path": str(Path(str(recorded_wt)).expanduser()) if wt_missing else None,
        "last_commit": last_commit,
        "repo_path": str(resolved_repo),
        "worktree_path": str(wt_dir) if (recorded_wt and not wt_missing) else None,
        "branch_name": effective_branch,
        "base_sha": effective_base_sha,
        "head_sha": head_sha,
        "task_id": str(effective_task_id) if effective_task_id else None,
        "goal": goal,
        "spec_revision": effective_spec_rev,
        "open_findings": norm_findings,
        "outstanding_checks": norm_checks,
        "commits": commits,
        "uncommitted_files": uncommitted,
        "context_pages": effective_context_pages,
        "locks": list((source_meta or {}).get("locks") or []),
        "prompt_preview": prompt_preview,
    }


async def execute_runtime_handoff(
    *,
    target_runtime: str,
    agent_name: Optional[str] = None,
    target_model: Optional[str] = None,
    task_id: Optional[str] = None,
    transition_note: Optional[str] = None,
    repo_path: Optional[str] = None,
    worktree_path: Optional[str] = None,
    expected_worktree_path: Optional[str] = None,
    branch_name: Optional[str] = None,
    base_sha: Optional[str] = None,
    context_pages: Optional[list[str]] = None,
    locks: Optional[list[str]] = None,
    allow_while_running: bool = False,
    confirm_recreate_from_commit: bool = False,
    approved_new_ai_context: bool = True,
    spec_revision: Optional[str] = None,
    open_findings: Optional[list[Any]] = None,
    outstanding_checks: Optional[list[str]] = None,
    workflow_run_id: Optional[str] = None,
    run_limit_reserved: bool = False,
) -> dict[str, Any]:
    """Execute a cross-runtime handoff preserving worktree, commits, uncommitted files, and ostk state."""
    import routers.agents as agents_mod

    norm_runtime = str(target_runtime or "").strip().lower()
    if norm_runtime not in {"gemini", "claude", "codex"}:
        raise ValueError(
            f"Unsupported target_runtime {target_runtime!r}; expected 'gemini', 'claude', or 'codex'."
        )

    effective_context_pages = _normalize_context_pages(context_pages)

    source_agent: Optional[str] = None
    source_meta: Optional[dict[str, Any]] = None

    if agent_name:
        canonical = agents_mod._resolve_agent_name(agent_name)
        source_meta = agents_mod.agent_metadata.get(canonical)
        if source_meta is None and not (worktree_path or expected_worktree_path):
            raise LookupError(f"Agent {agent_name!r} not found")
        source_agent = canonical
    elif task_id:
        tnum = _normalize_task_num(task_id)
        source_agent, source_meta = _find_latest_agent_for_task(agents_mod.agent_metadata, tnum)

    # 1. Active-agent check: if the source agent (or an already-launched handoff child) is still working,
    # start nothing and report the active agent so the UI opens it.
    if not allow_while_running:
        if source_agent and _agent_process_is_live(source_agent, source_meta):
            return {
                "ok": False,
                "already_running": True,
                "active_agent": source_agent,
                "started": False,
            }
        prev_target = (source_meta or {}).get("handed_off_to")
        if prev_target and _agent_process_is_live(str(prev_target)):
            return {
                "ok": False,
                "already_running": True,
                "active_agent": str(prev_target),
                "started": False,
            }

    effective_task_id = (
        task_id
        or (source_meta or {}).get("task_id")
        or (source_meta or {}).get("needle_id")
    )
    task_num = _normalize_task_num(effective_task_id)

    explicit_repo = repo_path or (source_meta or {}).get("repo_path")
    resolved_repo = spawn_pipeline.resolve_target_repo(explicit_repo)

    source_runtime = _infer_source_runtime(source_meta)

    # 2. Context-sharing consent gate: switching to a DIFFERENT AI requires human approval.
    if source_runtime and norm_runtime != source_runtime and not approved_new_ai_context:
        return {
            "ok": False,
            "consent_required": True,
            "approved_new_ai_context": False,
            "from_agent": source_agent,
            "from_runtime": source_runtime,
            "target_runtime": norm_runtime,
            "repo_path": str(resolved_repo),
            "started": False,
        }

    raw_wt = expected_worktree_path or worktree_path or (source_meta or {}).get("worktree_path")
    effective_branch = (
        branch_name
        or (source_meta or {}).get("branch_name")
        or (source_meta or {}).get("worktree_branch")
    )
    effective_base_sha = base_sha or (source_meta or {}).get("base_sha")

    # 3. Missing-folder check: never silently recreate a missing worktree from HEAD without decision.
    if raw_wt and not Path(str(raw_wt)).expanduser().exists():
        last_commit = await asyncio.to_thread(
            _resolve_last_known_commit,
            resolved_repo,
            effective_branch,
            source_meta,
            effective_base_sha,
        )
        if not confirm_recreate_from_commit:
            return {
                "ok": False,
                "worktree_missing": True,
                "missing_path": str(Path(str(raw_wt)).expanduser()),
                "last_commit": last_commit,
                "branch_name": effective_branch,
                "repo_path": str(resolved_repo),
                "started": False,
            }

    # 4. Concurrent double-press guard (e.g. Mac and phone pressing Resume together).
    inflight_key: Optional[str] = None
    if not allow_while_running and (source_agent or raw_wt):
        inflight_key = source_agent or str(Path(str(raw_wt)).expanduser())
        if inflight_key in _inflight_handoff_sources:
            return {
                "ok": False,
                "already_running": True,
                "active_agent": source_agent or inflight_key,
                "started": False,
            }
        _inflight_handoff_sources.add(inflight_key)

    try:
        new_agent_name = _mint_handoff_agent_name(
            existing_names=set(agents_mod.agent_metadata.keys()),
            source_agent=source_agent,
            task_num=task_num,
            target_runtime=norm_runtime,
        )

        effective_run_id = workflow_run_id or (source_meta or {}).get("workflow_run_id")
        if effective_run_id and not run_limit_reserved:
            from fastapi import HTTPException
            from services import run_limits as _rl_mod

            if _rl_mod.get_run(str(effective_run_id)) is not None:
                _rl_gate = _rl_mod.may_i_start_agent(
                    str(effective_run_id),
                    caller_kind="handoff",
                    agent_name=new_agent_name,
                    provider=norm_runtime,
                )
                if not _rl_gate.get("allowed"):
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "run_limit_blocked",
                            "reason": _rl_gate.get("reason"),
                            "message": _rl_gate.get("message"),
                            "run_id": str(effective_run_id),
                        },
                    )

        if raw_wt and Path(str(raw_wt)).expanduser().exists():
            effective_wt_path = Path(str(raw_wt)).expanduser().resolve()
        else:
            recreate_ref = (
                await asyncio.to_thread(
                    _resolve_last_known_commit,
                    resolved_repo,
                    effective_branch,
                    source_meta,
                    effective_base_sha,
                )
                or effective_base_sha
                or "HEAD"
            )
            lease = await asyncio.to_thread(
                spawn_pipeline.provision_agent_worktree,
                resolved_repo,
                new_agent_name,
                recreate_ref,
            )
            effective_wt_path = lease.worktree_path
            effective_branch = lease.branch_name
            if not effective_base_sha:
                effective_base_sha = lease.base_sha

        target_cwd = effective_wt_path if effective_wt_path.is_dir() else resolved_repo
        target_arg = (target_model or "").strip() or norm_runtime
        transition_text = (
            (transition_note or "").strip()
            or f"Cross-runtime handoff from {source_agent or f'task {task_num}'} to {norm_runtime}"
        )

        ostk_handoff_info, work_activate_info = await asyncio.gather(
            asyncio.to_thread(_run_ostk_handoff, target_cwd, target_arg, transition_text),
            asyncio.to_thread(_run_ostk_work_activate, target_cwd, task_num),
        )

        if effective_context_pages:
            from services import ostk_context_pages

            for page_name in effective_context_pages:
                try:
                    await ostk_context_pages.pin_context_page(page_name, cwd=target_cwd)
                    await ostk_context_pages.restore_context_page(page_name, cwd=target_cwd)
                except Exception as exc:
                    logger.debug(
                        "ostk_handoff.context_page_degraded page=%s err=%s",
                        page_name,
                        exc,
                    )

        head_sha, git_log = await asyncio.to_thread(
            _collect_worktree_git_log,
            target_cwd,
            effective_base_sha,
        )
        uncommitted_files = await asyncio.to_thread(_collect_uncommitted_files, target_cwd)
        latest_failing_test = await asyncio.to_thread(
            _collect_latest_failing_test,
            resolved_repo,
            effective_wt_path,
        )
        pinned_decisions = await asyncio.to_thread(_collect_pinned_decisions, resolved_repo)

        prior_prompt = str((source_meta or {}).get("prompt") or "")
        effective_spec_rev = (
            spec_revision
            or str(
                (source_meta or {}).get("spec_revision")
                or (source_meta or {}).get("plan_version")
                or ""
            ).strip()
            or None
        )
        norm_findings = _normalize_findings_list(
            open_findings, source_meta, resolved_repo, effective_branch
        )
        norm_checks = _normalize_checks_list(outstanding_checks, source_meta)

        handoff_prompt = _compose_handoff_prompt(
            source_agent=source_agent,
            source_runtime=source_runtime,
            target_runtime=norm_runtime,
            task_id=str(effective_task_id) if effective_task_id else None,
            transition_note=transition_note,
            worktree_path=effective_wt_path,
            branch_name=effective_branch,
            base_sha=effective_base_sha,
            head_sha=head_sha,
            git_log=git_log,
            ostk_handoff_info=ostk_handoff_info,
            work_activate_info=work_activate_info,
            latest_failing_test=latest_failing_test,
            pinned_decisions=pinned_decisions,
            prior_prompt=prior_prompt,
            context_pages=effective_context_pages,
            uncommitted_files=uncommitted_files,
            spec_revision=effective_spec_rev,
            open_findings=norm_findings,
            outstanding_checks=norm_checks,
        )

        from services.live_task_plan import read_plan
        plan = read_plan("agent", (source_meta or {}).get("plan_key") or source_agent) if source_agent else {"todos": []}
        unfinished = [item["subject"] for item in plan["todos"] if item["status"] != "completed"]
        if unfinished:
            handoff_prompt += "\n\nUnfinished checklist from the previous run:\n" + "\n".join(
                f"- {subject}" for subject in unfinished
            )[:8000]

        if target_model and target_model.strip():
            default_model_for_runtime = target_model.strip()
        elif norm_runtime == "gemini":
            default_model_for_runtime = "gemini-3.1-pro"
        elif norm_runtime == "codex":
            default_model_for_runtime = "codex"
        else:
            default_model_for_runtime = "claude-sonnet-4-6"

        effective_locks = (
            list(locks)
            if locks is not None
            else list((source_meta or {}).get("locks") or [])
        )

        spawn_req = SpawnRequest(
            name=new_agent_name,
            prompt=handoff_prompt,
            model=default_model_for_runtime,
            provider=norm_runtime,
            isolation="worktree",
            repo_path=str(resolved_repo),
            base_sha=effective_base_sha,
            reuse_worktree_path=str(effective_wt_path),
            reuse_branch_name=effective_branch,
            keep_worktree=True,
            task=f"Handoff ({norm_runtime}) for {effective_task_id or source_agent or new_agent_name}",
            extra={
                "reuse_worktree_path": str(effective_wt_path),
                "reuse_branch_name": effective_branch,
                "branch_name": effective_branch,
                "base_sha": effective_base_sha,
                "keep_worktree": True,
                "locks": effective_locks,
                "task_id": str(effective_task_id) if effective_task_id else None,
                "needle_id": str(effective_task_id) if effective_task_id else None,
                "source": "handoff",
                "handed_off_from": source_agent,
            },
        )

        if norm_runtime == "gemini":
            from services.gemini_cli_provider import GeminiCliRuntimeProvider

            spawn_res = await GeminiCliRuntimeProvider().spawn_subagent(spawn_req)
        elif norm_runtime == "codex":
            from services.codex_provider import CodexRuntimeProvider

            spawn_res = await CodexRuntimeProvider().spawn_subagent(spawn_req)
        else:
            from services.claude_code_provider import ClaudeCodeRuntimeProvider
            from services.spawn_isolation import guard_agent_start

            class _ClaudeHandoffProvider(ClaudeCodeRuntimeProvider):
                @guard_agent_start
                async def spawn_subagent(
                    self, request: Optional[SpawnRequest] = None, /, **fields: Any
                ) -> SpawnResult:
                    return await super().spawn_subagent(request, **fields)

            provider = _ClaudeHandoffProvider(spawn_fn=_spawn_claude_reusing_worktree)
            spawn_res = await provider.spawn_subagent(spawn_req)

        handoff_ts = datetime.now(timezone.utc).isoformat()

        if source_meta is not None:
            source_meta["handed_off_to"] = new_agent_name
            source_meta["handed_off_at"] = handoff_ts

        new_meta = agents_mod.agent_metadata.get(new_agent_name)
        if new_meta is not None:
            new_meta["handed_off_from"] = source_agent
            new_meta["source"] = "handoff"
            new_meta["runtime"] = norm_runtime
            new_meta["requested_provider"] = norm_runtime
            new_meta["actual_provider"] = norm_runtime
            new_meta["worktree_path"] = str(effective_wt_path)
            new_meta["branch_name"] = effective_branch
            new_meta["worktree_branch"] = effective_branch
            new_meta["base_sha"] = effective_base_sha
            new_meta["repo_path"] = str(resolved_repo)
            new_meta["keep_worktree"] = True
            if effective_locks:
                new_meta["locks"] = list(effective_locks)
            if effective_spec_rev:
                new_meta["spec_revision"] = effective_spec_rev
            if effective_task_id:
                new_meta["task_id"] = str(effective_task_id)
                new_meta["needle_id"] = str(effective_task_id)
            if effective_run_id:
                new_meta["workflow_run_id"] = str(effective_run_id)

        handoffs_path = youros_home() / "memory" / "handoffs.jsonl"
        handoffs_path.parent.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {
            "timestamp": handoff_ts,
            "from_agent": source_agent,
            "to_agent": new_agent_name,
            "from_runtime": source_runtime,
            "target_runtime": norm_runtime,
            "target_model": (new_meta or {}).get("model") or default_model_for_runtime,
            "task_id": str(effective_task_id) if effective_task_id else None,
            "repo_path": str(resolved_repo),
            "worktree_path": str(effective_wt_path),
            "branch_name": effective_branch,
            "base_sha": effective_base_sha,
            "head_sha": head_sha,
            "transition_note": transition_note,
            "context_pages": effective_context_pages,
            "locks": effective_locks,
            "spec_revision": effective_spec_rev,
            "open_findings": norm_findings,
            "outstanding_checks": norm_checks,
            "uncommitted_files": uncommitted_files,
            "ostk_handoff": ostk_handoff_info,
            "ostk_work_activate": work_activate_info,
            "pid": spawn_res.pid,
            "transcript_path": spawn_res.transcript_path,
        }
        with open(handoffs_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

        return {
            "ok": True,
            "started": True,
            "from_agent": source_agent,
            "to_agent": new_agent_name,
            "from_runtime": source_runtime,
            "target_runtime": norm_runtime,
            "target_model": record["target_model"],
            "task_id": record["task_id"],
            "repo_path": str(resolved_repo),
            "worktree_path": str(effective_wt_path),
            "branch_name": effective_branch,
            "base_sha": effective_base_sha,
            "head_sha": head_sha,
            "pid": spawn_res.pid,
            "status": spawn_res.status,
            "transcript_path": spawn_res.transcript_path,
            "context_pages": effective_context_pages,
            "locks": effective_locks,
            "spec_revision": effective_spec_rev,
            "open_findings": norm_findings,
            "outstanding_checks": norm_checks,
            "uncommitted_files": uncommitted_files,
            "ostk_handoff": ostk_handoff_info,
            "ostk_work_activate": work_activate_info,
            "handoffs_path": str(handoffs_path),
        }
    finally:
        if inflight_key is not None:
            _inflight_handoff_sources.discard(inflight_key)


__all__ = ["build_handoff_preview", "execute_runtime_handoff"]
