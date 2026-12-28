#!/usr/bin/env python3
"""Claude Code hook: show the agents a session starts on the yourOS Agents page.

Python counterpart of register-agent.sh, for computers without bash or curl
(native Windows). That file explains the reasoning behind each step; this one
keeps the same request body, files under ``~/.youros/subagents``, retry timing,
and heartbeat loop, so the backend and complete-agent.sh cannot tell which of
the two ran.

Runs before every Agent tool call, in any project. It must therefore never
print anything or fail, even with yourOS stopped. Installed by copying this one
file, so it can use only the Python standard library.
"""

from __future__ import annotations

import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

TRANSCRIPT_IDLE_SECONDS = 120
HEARTBEAT_INTERVAL = 60
HEARTBEAT_TTL = 2700
RETRY_DELAYS = (1, 2, 4, 8, 16)
DRAIN_INTERVAL = 60
DRAIN_BUDGET = 2
TERMINAL_STATUSES = {
    "completed",
    "failed",
    "cancelled",
    "terminated_stale",
    "completed_timeout",
    "stopped",
}
MODEL_MAP = {
    "opus": "claude-opus-4-7",
    "sonnet": "claude-sonnet-4-6",
    "haiku": "claude-haiku-4-5-20251001",
}
_NEGATED_RE = re.compile(r"\b(?:do\s+not|don.t|never|no)\s+\w+")
_EDIT_VERB_RE = re.compile(
    r"(^|[^a-z0-9_])(edit|write|fix|commit|saa|diagnose|build|add|refactor|rename"
    r"|create|delete|update|modify|replace|remove)([^a-z0-9_]|$)"
)


def data_dir() -> Path:
    override = os.environ.get("YOUROS_HOME") or os.environ.get("MYOS_DIR")
    return Path(override).expanduser() if override else Path.home() / ".youros"


def state_dir() -> Path:
    path = data_dir() / "subagents"
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_config() -> dict:
    try:
        config = json.loads((data_dir() / "config.json").read_text(encoding="utf-8-sig"))
        return config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        return {}


def _setting(env_name: str, config_key: str) -> str:
    value = os.environ.get(env_name) or read_config().get(config_key)
    return value.strip() if isinstance(value, str) else ""


# ---------------------------------------------------------------------------
# Talking to the backend
# ---------------------------------------------------------------------------


def api_bases() -> list[str]:
    explicit = _setting("TORIOS_API_BASE", "api_base")
    if explicit:
        return [explicit.rstrip("/")]
    # The server uses https only when a local certificate exists.
    secure = (data_dir() / "localhost.crt").is_file() and (data_dir() / "localhost.key").is_file()
    schemes = ("https", "http") if secure else ("http", "https")
    return [f"{scheme}://127.0.0.1:8000" for scheme in schemes]


def _open(url: str, body: Optional[bytes], timeout: float) -> bytes:
    handlers: list[Any] = []
    if urllib.parse.urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1"):
        # This computer's own server: self-signed certificate, never a proxy.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        handlers = [
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
        ]
    request = urllib.request.Request(
        url,
        data=body,
        method="GET" if body is None else "POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.build_opener(*handlers).open(request, timeout=timeout) as response:
        return response.read()


def call(path: str, body: Optional[str] = None, timeout: float = 5.0) -> Optional[bytes]:
    """Response body, or None if no server answered.

    An error status still counts as answered: sending the same thing again
    would only get the same reply.
    """
    data = None if body is None else body.encode("utf-8")
    for base in api_bases():
        try:
            return _open(base + path, data, timeout)
        except urllib.error.HTTPError:
            return b""
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# Reading the hook payload
# ---------------------------------------------------------------------------


def find_repo() -> Optional[Path]:
    """The yourOS folder, needed only for heartbeat_idle.py."""
    candidates = []
    configured = _setting("TORIOS_REPO", "torios_repo")
    if configured:
        candidates.append(Path(configured).expanduser())
    here = Path(os.path.abspath(__file__))
    if len(here.parents) > 2:
        candidates.append(here.parents[2])
    home = Path.home()
    candidates += [home / "claude" / "torios", home / "youros", home / "torios"]
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        candidates.append(Path(os.environ["CLAUDE_PROJECT_DIR"]))
    return next((c for c in candidates if _idle_script(c).is_file()), None)


def _idle_script(repo: Path) -> Path:
    return repo / "api" / "services" / "heartbeat_idle.py"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _flat(value: str) -> str:
    return " ".join(value.split())


def _tool_use_id(payload: dict) -> str:
    for key in ("tool_use_id", "toolUseId", "id"):
        if _text(payload.get(key)):
            return _text(payload[key])
    nested = payload.get("tool_use")
    if isinstance(nested, dict):
        return _text(nested.get("id") or nested.get("tool_use_id"))
    return ""


def _resolve_model(requested: str, payload: dict, repo: Optional[Path]) -> str:
    if requested:
        return MODEL_MAP.get(requested, requested)
    for root in (payload.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR"), repo):
        if root:
            try:
                recorded = Path(root) / ".ostk" / "current_model"
                model = recorded.read_text(encoding="utf-8").strip()
                if model:
                    return model
            except (OSError, UnicodeDecodeError):
                continue
    return "claude-sonnet-4-6"


def parse_payload(payload: dict, repo: Optional[Path]) -> dict:
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    description = _text(tool_input.get("description"))
    prompt = _text(tool_input.get("prompt"))
    name = re.sub(r"[^a-z0-9]+", "-", description.lower())[:40].strip("-")
    short_description = (
        description or prompt[:140] or _text(tool_input.get("subagent_type")) or "claude-code subagent"
    )
    background = tool_input.get("run_in_background")
    return {
        "name": name or "claude-code-subagent",
        "model": _flat(_resolve_model(_text(tool_input.get("model")), payload, repo)),
        "description": _flat(short_description),
        "prompt": _flat(prompt[:500] or short_description),
        "tool_use_id": _flat(_tool_use_id(payload)),
        "background": str(background).strip().lower() in ("true", "1", "yes"),
        # The full text on purpose. An edit verb can come after character 500.
        "full_text": f"{prompt}\n{description}",
    }


def handled_by_spawn_bridge(full_text: str) -> bool:
    """True if pre-agent-guard will register this agent, so we must not.

    Registering here too would show every such agent twice.
    """
    if os.environ.get("TASK_ISOLATION_BRIDGE_DISABLE") == "1":
        return False
    settings = [Path.home() / ".claude" / "settings.json"]
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        settings.append(Path(os.environ["CLAUDE_PROJECT_DIR"]) / ".claude" / "settings.json")

    def mentions_guard(path: Path) -> bool:
        try:
            return "pre-agent-guard" in path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False

    if not any(mentions_guard(path) for path in settings):
        return False
    return bool(_EDIT_VERB_RE.search(_NEGATED_RE.sub(" ", full_text.lower())))


# ---------------------------------------------------------------------------
# Local records
# ---------------------------------------------------------------------------


def log_payload(raw: str) -> None:
    path = state_dir() / "register-debug.log"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"=== {stamp} ===\n{raw[:5000]}\n")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    if len(lines) > 400:
        path.write_text("".join(lines[-400:]), encoding="utf-8")


def record_name(agent: dict) -> None:
    """Leave the name where complete-agent.sh looks for it."""
    root = state_dir()
    flag = "1" if agent["background"] else ""
    (root / "last.name").write_text(agent["name"], encoding="utf-8")
    (root / "last.bg").write_text(flag, encoding="utf-8")
    if agent["tool_use_id"]:
        by_id = root / "by-tool-use"
        by_id.mkdir(exist_ok=True)
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", agent["tool_use_id"])[:128]
        (by_id / f"{safe_id}.name").write_text(agent["name"], encoding="utf-8")
        if flag:
            (by_id / f"{safe_id}.bg").write_text(flag, encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(root / "history.log", "a", encoding="utf-8") as fh:
        fh.write(f"{stamp}\t{agent['name']}\n")


def _drain(queue: Path, stamp: Path, send) -> None:
    """Resend what was saved while yourOS was down.

    ``send`` returns True when an entry is finished with (delivered, or
    unusable) and False to keep it for next time.
    """
    try:
        if queue.stat().st_size == 0:
            return
    except OSError:
        return
    try:
        if time.time() - float(stamp.read_text(encoding="utf-8")) < DRAIN_INTERVAL:
            return
    except (OSError, ValueError):
        pass
    stamp.write_text(str(int(time.time())), encoding="utf-8")

    # Take the queue away first so an entry another session adds meanwhile
    # lands in a new file instead of being lost.
    working = queue.with_name(f"{queue.name}.draining-{os.getpid()}")
    os.replace(queue, working)
    deadline = time.monotonic() + DRAIN_BUDGET
    kept = [
        line
        for line in working.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip() and (time.monotonic() >= deadline or not send(line))
    ]
    if kept:
        with open(queue, "a", encoding="utf-8") as fh:
            fh.write("".join(f"{line}\n" for line in kept))
    working.unlink()


def _send_register(line: str) -> bool:
    try:
        json.loads(line)
    except ValueError:
        return True
    return call("/api/agents/register", line, timeout=4) is not None


def _send_complete(line: str) -> bool:
    try:
        entry = json.loads(line)
        name, body = entry["name"], entry["body"]
    except (ValueError, KeyError, TypeError):
        return True
    if not name or not isinstance(body, str) or not body:
        return True
    return call(f"/api/agents/{_quote(name)}/complete", body, timeout=4) is not None


def _quote(name: str) -> str:
    return urllib.parse.quote(str(name), safe="")


# ---------------------------------------------------------------------------
# Heartbeat
# ---------------------------------------------------------------------------


def start_heartbeat(name: str) -> None:
    kwargs: dict[str, Any] = {"start_new_session": True}
    if sys.platform == "win32":
        kwargs = {
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        }
    subprocess.Popen(
        [
            sys.executable,
            os.path.abspath(__file__),
            "--heartbeat-worker",
            name,
            str(int(time.time())),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **kwargs,
    )


def _looks_finished(repo: Optional[Path], name: str, registered_at: str) -> bool:
    if repo is None:
        return False
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    result = subprocess.run(
        [
            sys.executable,
            str(_idle_script(repo)),
            name,
            str(TRANSCRIPT_IDLE_SECONDS),
            registered_at,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=60,
        **kwargs,
    )
    # A crash also exits with 1, but leaves a traceback. Only a clean 1 is the
    # detector's verdict.
    return result.returncode == 1 and b"Traceback" not in result.stderr


def _status_of(name: str) -> str:
    try:
        agents = json.loads(call("/api/agents") or b"{}").get("agents") or []
        return next((str(a.get("status", "")) for a in agents if a.get("name") == name), "")
    except (ValueError, AttributeError):
        return ""


def heartbeat_worker(name: str, registered_at: str) -> None:
    """Keep the agent's row alive until it finishes, for at most 45 minutes."""
    repo = find_repo()
    path = f"/api/agents/{_quote(name)}"
    for beat in range(HEARTBEAT_TTL // HEARTBEAT_INTERVAL):
        if beat:
            time.sleep(HEARTBEAT_INTERVAL)
            try:
                finished = _looks_finished(repo, name, registered_at)
            except (OSError, subprocess.SubprocessError):
                finished = False
            if finished:
                summary = "Subagent exited, auto-completed by heartbeat idle detector"
                call(f"{path}/complete", json.dumps({"summary": summary}))
                return
        call(f"{path}/heartbeat", "")
        if _status_of(name) in TERMINAL_STATUSES:
            return


# ---------------------------------------------------------------------------


def run_hook(raw: str) -> None:
    try:
        log_payload(raw)
    except OSError:
        pass
    payload = json.loads(raw or "{}")
    if not isinstance(payload, dict):
        return
    agent = parse_payload(payload, find_repo())
    if handled_by_spawn_bridge(agent["full_text"]):
        return

    body = json.dumps(
        {
            "name": agent["name"],
            "model": agent["model"],
            "status": "running",
            "source": "claude-code",
            "description": agent["description"],
            "prompt": agent["prompt"],
            "hook_preregister": True,
        }
    )
    root = state_dir()
    pending = root / "pending-register.jsonl"
    for delay in RETRY_DELAYS:
        if call("/api/agents/register", body) is not None:
            for queue, stamp, send in (
                (pending, "last-drain.stamp", _send_register),
                (root / "pending-complete.jsonl", "last-drain-complete.stamp", _send_complete),
            ):
                try:
                    _drain(queue, root / stamp, send)
                except OSError:
                    pass
            break
        time.sleep(delay)
    else:
        with open(pending, "a", encoding="utf-8") as fh:
            fh.write(body + "\n")

    try:
        record_name(agent)
    except OSError:
        pass
    start_heartbeat(agent["name"])


def main() -> int:
    try:
        if sys.argv[1:2] == ["--heartbeat-worker"]:
            heartbeat_worker(sys.argv[2], sys.argv[3])
        else:
            # Bytes, because Windows would otherwise decode this as cp1252.
            run_hook(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
