#!/usr/bin/env python3
"""yourOS install, start, stop, and health commands for Windows.

The PowerShell scripts at the top of the repo and the ``youros-*`` commands are
thin wrappers around this file. macOS and Linux keep using the ``.sh`` scripts;
where both exist, this file matches what the ``.sh`` version does and what it
refuses to touch.

Needs only Python 3.11+ itself, so install.ps1 can run it before the project's
own packages are installed. The helpers it borrows from ``api/services`` are
limited to ones with that same property.

Usage: python scripts/youros_ctl.py <command> [options]
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import http.client
import io
import json
import ntpath
import os
import platform
import re
import shutil
import signal
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence
from xml.sax.saxutils import escape as xml_escape

REPO_DIR = Path(os.path.abspath(__file__)).parent.parent
sys.path.insert(0, str(REPO_DIR / "api"))

from services.atomic_io import atomic_write_bytes, atomic_write_text  # noqa: E402
from services.cli_paths import prepare_subprocess_argv  # noqa: E402
from services.platform_helpers import create_dir_link, is_dir_link  # noqa: E402
from services.process_control import (  # noqa: E402
    detached_subprocess_kwargs,
    is_pid_alive,
    kill_process_tree_sync,
)
from services.youros_paths import encode_claude_project_slug, youros_home  # noqa: E402

BACKEND_PORT = 8000
FRONTEND_PORT = 3010

# Must match the names in api/services/engine_lifecycle.py.
TASK_BACKEND = "\\yourOS\\Backend"
TASK_WATCHDOG = "\\yourOS\\Watchdog"
TASK_RESTART = "\\yourOS\\Restart"
ALL_TASKS = (TASK_WATCHDOG, TASK_BACKEND, TASK_RESTART)

OSTK_REPO = "os-tack/ostk.ai"
OSTK_API_LATEST = f"https://api.github.com/repos/{OSTK_REPO}/releases/latest"
OSTK_WEB_BASE = f"https://github.com/{OSTK_REPO}/releases"

LAUNCHER_MARKER = "rem yourOS launcher (created by install.ps1)"
HOOK_MARKERS = ("register_agent.py", "register-agent.sh")


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _is_windows() -> bool:
    return sys.platform == "win32"


def say(message: str = "") -> None:
    if sys.stdout is not None:
        print(message, flush=True)


def warn(message: str) -> None:
    if sys.stderr is not None:
        print(message, file=sys.stderr, flush=True)


def confirm(question: str, assume_yes: bool = False) -> bool:
    if assume_yes:
        say(f"  ({question} yes, because --yes was given)")
        return True
    try:
        reply = input(f"  {question} [y/N] ")
    except EOFError:
        return False
    return reply.strip().lower() in ("y", "yes")


def _hidden_window_kwargs() -> dict:
    if _is_windows():
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def run_quiet(cmd: Sequence[str], *, timeout: float = 30, cwd: Optional[Path] = None):
    """Run a helper program and capture its output. Never raises."""
    try:
        return subprocess.run(
            list(cmd),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            **_hidden_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(cmd), -1, stdout="", stderr=str(exc))


def _timestamp() -> str:
    # Hyphens only: Windows does not allow colons in file names.
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def _console_python(executable: str) -> str:
    """The python.exe next to a pythonw.exe."""
    path = Path(executable)
    if path.name.lower() == "pythonw.exe":
        return str(path.with_name("python.exe"))
    return executable


def _write_json(path: Path, data: Any, *, backup: bool = False) -> None:
    # Follow a symlinked settings file instead of replacing the link itself.
    real = Path(os.path.realpath(path))
    if backup and real.is_file():
        try:
            shutil.copy2(real, real.with_name(real.name + ".bak"))
        except OSError:
            pass
    atomic_write_text(str(real), json.dumps(data, indent=2) + "\n")


class NotJsonObject(ValueError):
    pass


def _read_json_object(path: Path) -> dict:
    """Return the file's JSON object, or {} if the file does not exist."""
    try:
        # utf-8-sig: Notepad and PowerShell 5.1 like to add a byte order mark.
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise NotJsonObject(
            f"{path} is not valid JSON, so it was left alone. "
            "Fix it by hand or remove it first."
        ) from exc
    if not isinstance(data, dict):
        raise NotJsonObject(f"{path} does not hold a JSON object, so it was left alone.")
    return data


# ---------------------------------------------------------------------------
# Local HTTP checks
# ---------------------------------------------------------------------------


def http_status(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    """(status, body) for a local URL, or (0, b"") if nothing answered."""
    # Only used for this computer's own server, whose certificate is self-signed.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        # A company proxy must never see requests to this computer.
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context),
    )
    try:
        with opener.open(url, timeout=timeout) as resp:
            return resp.status, resp.read(1_000_000)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except Exception:
        return 0, b""


def has_local_certs(data_dir: Path) -> bool:
    return (data_dir / "localhost.key").is_file() and (data_dir / "localhost.crt").is_file()


def preferred_schemes() -> tuple[str, str]:
    return ("https", "http") if has_local_certs(youros_home()) else ("http", "https")


def backend_is_healthy(port: int = BACKEND_PORT, timeout: float = 5.0) -> bool:
    """True if yourOS itself answers on the port.

    Tries both http and https: a certificate added while the server is running
    must not make a healthy server look dead.
    """
    for scheme in preferred_schemes():
        code, body = http_status(f"{scheme}://127.0.0.1:{port}/api/health", timeout)
        if code == 200:
            try:
                return json.loads(body).get("service") == "myos-api"
            except (ValueError, AttributeError):
                return False
    return False


def wait_until_healthy(seconds: float, port: int = BACKEND_PORT) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if backend_is_healthy(port, timeout=3.0):
            return True
        time.sleep(1.0)
    return False


# ---------------------------------------------------------------------------
# Finding and ending yourOS processes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    command: str
    executable: str = ""
    started_at: str = ""


_WINDOWS_PROCESS_QUERY = (
    # Windows PowerShell writes in the old console code page by default, which
    # garbles folder names with accents.
    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
    "@(Get-CimInstance Win32_Process | "
    "Select-Object ProcessId, ParentProcessId, CommandLine, ExecutablePath, CreationDate) | ConvertTo-Json -Compress"
)


def process_table() -> dict[int, Proc]:
    table: dict[int, Proc] = {}
    if _is_windows():
        res = run_quiet(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_PROCESS_QUERY],
            timeout=30,
        )
        try:
            rows = json.loads(res.stdout.lstrip("\ufeff") or "[]")
        except ValueError:
            return table
        for row in [rows] if isinstance(rows, dict) else rows:
            pid = int(row.get("ProcessId") or 0)
            table[pid] = Proc(
                pid,
                int(row.get("ParentProcessId") or 0),
                row.get("CommandLine") or "",
                executable=str(row.get("ExecutablePath") or ""),
                started_at=str(row.get("CreationDate") or ""),
            )
        return table

    res = run_quiet(["ps", "-Ao", "pid=,ppid=,command="], timeout=10)
    for line in res.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = Proc(
                int(parts[0]), int(parts[1]), parts[2] if len(parts) == 3 else ""
            )
    return table


def parse_netstat_listeners(output: str, port: int) -> list[int]:
    """PIDs listening on ``port`` from ``netstat -ano`` output.

    The state column is translated ("ABHOEREN" on German Windows), so a
    listening socket is recognized by its remote address ending in port 0.
    """
    pids: set[int] = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0].upper() != "TCP" or not parts[-1].isdigit():
            continue
        local, remote = parts[1], parts[2]
        if local.rsplit(":", 1)[-1] == str(port) and remote.rsplit(":", 1)[-1] == "0":
            pids.add(int(parts[-1]))
    return sorted(pids - {0})


def listening_pids(port: int) -> list[int]:
    if _is_windows():
        return parse_netstat_listeners(run_quiet(["netstat", "-ano"]).stdout, port)
    out = run_quiet(["lsof", f"-tiTCP:{port}", "-sTCP:LISTEN"]).stdout
    return sorted({int(tok) for tok in out.split() if tok.isdigit()})


_SERVER_MARKER_RE = re.compile(
    r"(?:^|[\s\"'/])run_server\.py(?:[\s\"']|$)|\bmain:app\b|/vite/bin/vite\.js|\.bin/vite\b"
)


def _normalize_command(text: str) -> str:
    text = text.replace("\\", "/")
    return text.lower() if _is_windows() else text


def _normalize_path_key(value: str | Path) -> str:
    text = str(value).strip().replace("\\", "/")
    while len(text) > 1 and text.endswith("/"):
        if len(text) == 3 and text[1] == ":":
            break
        text = text[:-1]
    return text.lower() if _is_windows() else text


def _same_path(a: str | Path, b: str | Path) -> bool:
    norm_a = _normalize_path_key(a)
    norm_b = _normalize_path_key(b)
    if not norm_a or not norm_b:
        return False
    return norm_a == norm_b


def _extract_command_executable(command: str) -> str:
    stripped = (command or "").strip()
    if not stripped:
        return ""
    if stripped[0] in ('"', "'"):
        quote = stripped[0]
        end = stripped.find(quote, 1)
        if end > 1:
            return stripped[1:end]
    return stripped.split(None, 1)[0]


def _proc_executable(proc: Proc) -> str:
    return proc.executable.strip() or _extract_command_executable(proc.command)


def _find_server_chain(pid: int, table: dict[int, Proc]) -> tuple[Optional[int], bool]:
    """Return ``(root_pid, in_repo)`` if ``pid`` is a yourOS server process tree."""
    repo = _normalize_path_key(REPO_DIR).rstrip("/") + "/"
    root: Optional[int] = None
    in_repo = False
    current: Optional[Proc] = table.get(pid)
    seen: set[int] = set()
    # Climb to the top of the server: a reload worker has the server as its
    # parent, and the python.exe in .venv is itself the parent of the real one.
    for _ in range(5):
        if current is None or current.pid in seen or current.pid <= 1:
            break
        seen.add(current.pid)
        command = _normalize_command(current.command)
        if _SERVER_MARKER_RE.search(command):
            root = current.pid
            in_repo = in_repo or repo in command
        elif root is not None:
            break
        elif "multiprocessing" not in command:
            # Only a reload worker may lean on its parent's command. Anything
            # else could be an unrelated server that one of our agents started.
            return None, False
        current = table.get(current.ppid)
    return root, in_repo


def find_youros_server(
    pid: int,
    table: dict[int, Proc],
    *,
    identifies_as_youros: Callable[[], bool],
) -> Optional[int]:
    """Return the top process of the yourOS server that ``pid`` belongs to.

    Returns None when it is some other program that happens to use the port.
    ``uvicorn main:app`` on port 8000 is also what every FastAPI tutorial runs,
    so a familiar command alone is not proof: it must point into this yourOS
    folder, or the server must say it is yourOS when asked.
    """
    root, in_repo = _find_server_chain(pid, table)
    if root is None:
        return None
    return root if in_repo or identifies_as_youros() else None


def _descendants(root: int, table: dict[int, Proc]) -> list[Proc]:
    found: list[Proc] = []
    frontier = {root}
    seen = {root}
    while frontier:
        children = [p for p in table.values() if p.ppid in frontier and p.pid not in seen]
        found.extend(children)
        frontier = {p.pid for p in children}
        seen |= frontier
    return found


@dataclass(frozen=True)
class WorkerIdentity:
    pid: int
    installation: str
    executable: str
    instance_id: str
    command: str = ""
    started_at: str = ""

    @property
    def key(self) -> tuple[Any, ...]:
        return (
            self.pid,
            self.installation,
            self.executable,
            self.instance_id,
            self.started_at,
        )


def _read_recorded_worker(port: int) -> Optional[dict[str, Any]]:
    """Read structured worker ownership metadata from ``backend-<port>.pid``.

    Legacy plain-integer PID files have no installation, executable, or launch
    instance metadata, so they are refused to avoid hitting recycled PIDs.
    """
    try:
        raw = _pid_file(port).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw.startswith("{"):
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    rec_port = data.get("port")
    if rec_port is not None and (isinstance(rec_port, bool) or int(rec_port) != port):
        return None
    installation = str(data.get("installation") or data.get("repo_dir") or "").strip()
    executable = str(data.get("executable_path") or data.get("executable") or "").strip()
    instance_id = str(data.get("instance_id") or data.get("launch_instance") or "").strip()
    if not (installation and executable and instance_id):
        return None
    return {
        "pid": pid,
        "port": port,
        "installation": installation,
        "executable": executable,
        "instance_id": instance_id,
        "process_started_at": str(data.get("process_started_at") or "").strip(),
        "started_at": str(data.get("started_at") or "").strip(),
    }


def _verify_worker_in_table(
    record: dict[str, Any],
    table: dict[int, Proc],
    *,
    expected_identity: Optional[WorkerIdentity] = None,
) -> Optional[WorkerIdentity]:
    pid = int(record["pid"])
    if not is_pid_alive(pid):
        return None
    proc = table.get(pid)
    if proc is None:
        return None

    installation = str(record["installation"])
    executable = str(record["executable"])
    instance_id = str(record["instance_id"])

    # 1. Installation match: record must match this repo AND the live process chain
    #    must belong to this repo's server command.
    if not _same_path(installation, REPO_DIR):
        return None
    root, in_repo = _find_server_chain(pid, table)
    if root is None or not in_repo:
        return None

    # 2. Executable match: live process (or its server root wrapper in .venv) must
    #    run with the recorded executable.
    proc_exe = _proc_executable(proc)
    root_proc = table.get(root)
    root_exe = _proc_executable(root_proc) if root_proc is not None else ""
    exe_matches = _same_path(proc_exe, executable) or (
        root != pid and bool(root_exe) and _same_path(root_exe, executable)
    )
    if not exe_matches:
        return None

    # 3. Launch instance match: non-empty instance_id, optional process start time,
    #    and exact match against any previously verified WorkerIdentity.
    rec_proc_started = str(record.get("process_started_at") or "")
    if rec_proc_started and proc.started_at and rec_proc_started != proc.started_at:
        return None

    identity = WorkerIdentity(
        pid=pid,
        installation=_normalize_path_key(installation),
        executable=_normalize_path_key(executable),
        instance_id=instance_id,
        command=proc.command,
        started_at=proc.started_at,
    )
    if expected_identity is not None:
        if (
            identity.pid != expected_identity.pid
            or identity.installation != expected_identity.installation
            or identity.executable != expected_identity.executable
            or identity.instance_id != expected_identity.instance_id
            or identity.command != expected_identity.command
            or ((expected_identity.started_at or identity.started_at) and identity.started_at != expected_identity.started_at)
        ):
            return None
    return identity


def _verify_target_ownership_now(
    port: int,
    root: int,
    planned_proc: Proc,
    planned_worker: Optional[WorkerIdentity],
    initial_instance_id: Optional[str],
) -> bool:
    """Recheck ownership in a fresh process table right before stopping ``root``."""
    if not is_pid_alive(root):
        return False
    now = process_table()
    now_proc = now.get(root)
    if now_proc is None:
        return False
    if (
        now_proc.command != planned_proc.command
        or now_proc.executable != planned_proc.executable
        or now_proc.started_at != planned_proc.started_at
    ):
        return False

    if planned_worker is not None:
        return _recorded_backend_worker(port, now, expected_identity=planned_worker) is not None

    current_record = _read_recorded_worker(port)
    if current_record is not None:
        if initial_instance_id is None or current_record["instance_id"] != initial_instance_id:
            return False
    matched_root = find_youros_server(
        root, now, identifies_as_youros=lambda p=port: backend_is_healthy(p, 3.0)
    )
    return matched_root == root


def end_youros_on_ports(
    ports: Iterable[int], *, before_kill: Optional[Callable[[], None]] = None
) -> tuple[list[int], dict[int, list[int]]]:
    """End yourOS servers on ``ports``.

    Returns the ports that still have a yourOS listener afterwards, and the
    listeners that were left alone because they belong to another program.
    """
    table = process_table()
    planned: dict[int, tuple[int, Proc, Optional[WorkerIdentity], Optional[str]]] = {}
    foreign: dict[int, list[int]] = {}
    ports = list(ports)
    for port in ports:
        recorded_worker = _recorded_backend_worker(port, table)
        rec_raw = _read_recorded_worker(port)
        initial_inst = rec_raw["instance_id"] if rec_raw is not None else None
        for pid in listening_pids(port):
            root = find_youros_server(
                pid, table, identifies_as_youros=lambda p=port: backend_is_healthy(p, 3.0)
            )
            if root is None:
                foreign.setdefault(port, []).append(pid)
            elif root not in planned and root in table:
                worker_for_root = (
                    recorded_worker
                    if recorded_worker is not None and (recorded_worker.pid == root or recorded_worker.pid == pid)
                    else None
                )
                planned[root] = (port, table[root], worker_for_root, initial_inst)
        # A server that is stuck before it starts listening.
        if recorded_worker is not None and recorded_worker.pid not in planned and recorded_worker.pid in table:
            planned[recorded_worker.pid] = (
                port,
                table[recorded_worker.pid],
                recorded_worker,
                initial_inst,
            )

    # Note the whole tree now. Once the scheduler ends the top process, its
    # children can no longer be found through it.
    tree = [proc for root in planned for proc in _descendants(root, table)]
    if before_kill is not None:
        before_kill()
    killed_roots: list[int] = []
    for root, (port, planned_proc, planned_worker, initial_inst) in planned.items():
        if not _verify_target_ownership_now(port, root, planned_proc, planned_worker, initial_inst):
            say(f"Skipping process {root}: ownership changed before stop")
            continue
        say(f"Stopping yourOS process {root}")
        kill_process_tree_sync(root)
        killed_roots.append(root)
    leftovers = [proc for proc in tree if is_pid_alive(proc.pid)]
    if leftovers and killed_roots:
        now = process_table()
        for proc in leftovers:
            # Same number, command, executable, and start time, so not a new program reusing the pid.
            cur = now.get(proc.pid)
            if (
                cur is not None
                and cur.command == proc.command
                and cur.executable == proc.executable
                and cur.started_at == proc.started_at
            ):
                kill_process_tree_sync(proc.pid)

    def remaining() -> list[int]:
        return [
            port
            for port in ports
            if set(listening_pids(port)) - set(foreign.get(port, []))
        ]

    still = remaining() if killed_roots else []
    deadline = time.monotonic() + 10
    while still and time.monotonic() < deadline:
        time.sleep(0.5)
        still = remaining()
    return still, foreign


# ---------------------------------------------------------------------------
# Windows Scheduled Tasks (what launchd does on macOS)
# ---------------------------------------------------------------------------


def task_registered(name: str) -> bool:
    return _is_windows() and run_quiet(["schtasks", "/Query", "/TN", name]).returncode == 0


def _end_task(name: str) -> None:
    run_quiet(["schtasks", "/End", "/TN", name])


def _run_task(name: str) -> bool:
    return run_quiet(["schtasks", "/Run", "/TN", name]).returncode == 0


def end_tasks() -> None:
    """Watchdog first, or it would start the server again right away."""
    for name in (TASK_WATCHDOG, TASK_BACKEND):
        if task_registered(name):
            _end_task(name)


def _current_user_id() -> str:
    # The SID is plain ASCII whatever the account name looks like.
    res = run_quiet(["whoami", "/user", "/fo", "csv", "/nh"])
    match = re.search(r"S-1-[0-9-]+", res.stdout)
    if match:
        return match.group(0)
    return f"{os.environ.get('USERDOMAIN', '.')}\\{os.environ.get('USERNAME', '')}"


def build_task_xml(
    *,
    description: str,
    user_id: str,
    command: str,
    arguments: str,
    working_dir: str,
    at_logon: bool,
    restart_on_failure: bool,
) -> str:
    user = xml_escape(user_id)
    trigger = (
        f"<LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger>"
        if at_logon
        else ""
    )
    restart = (
        "<RestartOnFailure><Interval>PT1M</Interval><Count>3</Count></RestartOnFailure>"
        if restart_on_failure
        else ""
    )
    # ExecutionTimeLimit PT0S means no limit (the default ends a task after 72
    # hours). Priority 5 is normal; the default 7 runs the server, and every AI
    # agent it starts, at below-normal speed.
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{xml_escape(description)}</Description></RegistrationInfo>
  <Triggers>{trigger}</Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    {restart}
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(command)}</Command>
      <Arguments>{xml_escape(arguments)}</Arguments>
      <WorkingDirectory>{xml_escape(working_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def task_definitions(user_id: str) -> dict[str, str]:
    pythonw = str(REPO_DIR / "api" / ".venv" / "Scripts" / "pythonw.exe")
    server = REPO_DIR / "api" / "run_server.py"
    ctl = REPO_DIR / "scripts" / "youros_ctl.py"
    common = {"user_id": user_id, "command": pythonw}
    return {
        # No restart_on_failure here: the watchdog owns restarts, and a second
        # owner could bring the server back after someone stopped it.
        TASK_BACKEND: build_task_xml(
            description="Runs the yourOS server in the background while you are signed in.",
            arguments=f'-X utf8 "{server}" --host 127.0.0.1 --port {BACKEND_PORT} --no-access-log',
            working_dir=str(REPO_DIR / "api"),
            at_logon=True,
            restart_on_failure=False,
            **common,
        ),
        TASK_WATCHDOG: build_task_xml(
            description="Starts the yourOS server again if it crashes or stops responding.",
            arguments=f'-X utf8 "{ctl}" watchdog',
            working_dir=str(REPO_DIR),
            at_logon=True,
            restart_on_failure=True,
            **common,
        ),
        TASK_RESTART: build_task_xml(
            description="Restarts the yourOS server when the app asks for it.",
            arguments=f'-X utf8 "{ctl}" restart-tasks',
            working_dir=str(REPO_DIR),
            at_logon=False,
            restart_on_failure=False,
            **common,
        ),
    }


def cmd_register_tasks(args: argparse.Namespace) -> int:
    if not _is_windows():
        warn("Scheduled Tasks exist only on Windows. macOS uses launchd (install.sh).")
        return 2
    for name, xml in task_definitions(_current_user_id()).items():
        fd, tmp = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(xml.encode("utf-16"))
            res = run_quiet(["schtasks", "/Create", "/TN", name, "/XML", tmp, "/F"])
        finally:
            os.unlink(tmp)
        if res.returncode != 0:
            warn(f"Could not set up {name}: {(res.stderr or res.stdout).strip()}")
            cmd_unregister_tasks(args)
            return 1
    say("yourOS will start by itself when you sign in, and restart if it crashes.")
    return 0


def cmd_unregister_tasks(_args: argparse.Namespace) -> int:
    failed = False
    end_tasks()
    for name in ALL_TASKS:
        if task_registered(name):
            res = run_quiet(["schtasks", "/Delete", "/TN", name, "/F"])
            if res.returncode == 0:
                say(f"-> Removed scheduled task {name}")
            else:
                failed = True
                warn(f"Could not remove scheduled task {name}. Remove it in Task Scheduler.")
    return 1 if failed else 0


def cmd_tasks_registered(_args: argparse.Namespace) -> int:
    return 0 if task_registered(TASK_BACKEND) else 1


def cmd_restart_tasks(_args: argparse.Namespace) -> int:
    """End and start the server. The app runs this through the Restart task."""
    if not task_registered(TASK_BACKEND):
        warn("Auto-start is not set up. Start yourOS with start.ps1 instead.")
        return 1
    still, foreign = end_youros_on_ports([BACKEND_PORT], before_kill=end_tasks)
    if foreign.get(BACKEND_PORT):
        _explain_foreign(BACKEND_PORT, foreign[BACKEND_PORT])
        return 1
    if still:
        warn(f"The old server did not let go of port {BACKEND_PORT}.")
    ok = _run_task(TASK_BACKEND)
    if task_registered(TASK_WATCHDOG):
        ok = _run_task(TASK_WATCHDOG) and ok
    return 0 if ok else 1


def cmd_start_tasks(args: argparse.Namespace) -> int:
    if backend_is_healthy():
        # Still make sure the watchdog is up; starting it twice does nothing.
        if task_registered(TASK_WATCHDOG):
            _run_task(TASK_WATCHDOG)
        say("yourOS is already running.")
        return 0
    rc = cmd_restart_tasks(args)
    if rc != 0:
        return rc
    if wait_until_healthy(args.wait):
        say("yourOS is running.")
        return 0
    log = youros_home() / "logs" / "backend.log"
    warn(f"yourOS has not answered after {args.wait} seconds. Look at {log} for the reason.")
    return 1


def _explain_foreign(port: int, pids: list[int]) -> None:
    listed = ", ".join(str(p) for p in pids)
    warn(
        f"Port {port} is in use by a program that is not this yourOS "
        f"(process {listed}). It was left alone."
    )


def cmd_stop(args: argparse.Namespace) -> int:
    if not _is_windows():
        return subprocess.call(["bash", str(REPO_DIR / "stop.sh")])
    still, foreign = end_youros_on_ports([args.port, args.frontend_port], before_kill=end_tasks)
    for port, pids in foreign.items():
        _explain_foreign(port, pids)
    if still:
        ports = ", ".join(str(p) for p in still)
        warn(f"Warning: yourOS is still listening on port {ports}. Run this again to retry.")
        return 1
    say("yourOS stopped.")
    return 0


# ---------------------------------------------------------------------------
# Watchdog: Windows counterpart of scripts/backend_watchdog.sh
# ---------------------------------------------------------------------------


def _pid_file(port: int) -> Path:
    return youros_home() / "run" / f"backend-{port}.pid"


def _recorded_backend_worker(
    port: int = BACKEND_PORT,
    table: Optional[dict[int, Proc]] = None,
    *,
    expected_identity: Optional[WorkerIdentity] = None,
) -> Optional[WorkerIdentity]:
    record = _read_recorded_worker(port)
    if record is None:
        return None
    proc_table = process_table() if table is None else table
    return _verify_worker_in_table(record, proc_table, expected_identity=expected_identity)


def _recorded_backend_pid(
    port: int = BACKEND_PORT, table: Optional[dict[int, Proc]] = None
) -> Optional[int]:
    worker = _recorded_backend_worker(port, table)
    return worker.pid if worker is not None else None


class Watchdog:
    """Starts a crashed server again and ends a frozen one.

    On macOS launchd restarts a crashed server and backend_watchdog.sh only
    ends frozen ones. Windows has no equivalent of launchd's KeepAlive, so this
    does both, using the same thresholds.
    """

    INTERVAL = 5.0
    RETRY_SLEEP = 5.0
    RETRIES = 3
    FROZEN_THRESHOLD = 10
    MAX_BACKOFF = 300.0
    LOG_MAX_BYTES = 2 * 1024 * 1024

    def __init__(
        self,
        *,
        probe: Callable[[], bool] = backend_is_healthy,
        backend_pid: Callable[[], Optional[int]] = _recorded_backend_pid,
        backend_worker: Optional[Callable[[], Optional[WorkerIdentity]]] = None,
        kill: Callable[[int], Any] = kill_process_tree_sync,
        start: Callable[[], bool] = lambda: _run_task(TASK_BACKEND),
        sleep: Callable[[float], None] = time.sleep,
        log_path: Optional[Path] = None,
        data_dir: Optional[Path] = None,
    ) -> None:
        self.probe = probe
        self.backend_pid = backend_pid
        self.backend_worker = backend_worker
        self.kill = kill
        self.start = start
        self.sleep = sleep
        self._explicit_data_dir = Path(data_dir).expanduser() if data_dir is not None else None
        self.log_path = log_path or self._data_dir() / "logs" / "watchdog.log"
        self.frozen_checks = 0
        self.failed_starts = 0
        self._last_worker_identity: Optional[tuple[Any, ...]] = None

    def _data_dir(self) -> Path:
        if self._explicit_data_dir is not None:
            return self._explicit_data_dir
        override = os.environ.get("YOUROS_DATA_DIR", "").strip()
        if override:
            return Path(override).expanduser()
        return youros_home()

    def _intentional_stop_marker(self) -> Path:
        return self._data_dir() / "engine_intentional_stop"

    def _current_worker(self) -> tuple[Optional[WorkerIdentity], Optional[int], Optional[tuple[Any, ...]]]:
        if self.backend_worker is not None:
            worker = self.backend_worker()
            return (worker, worker.pid, worker.key) if worker is not None else (None, None, None)
        if self.backend_pid is _recorded_backend_pid:
            worker = _recorded_backend_worker()
            return (worker, worker.pid, worker.key) if worker is not None else (None, None, None)
        pid = self.backend_pid()
        return (None, pid, (pid,)) if pid is not None else (None, None, None)

    def _confirm_worker_before_kill(
        self, worker: Optional[WorkerIdentity], pid: int
    ) -> bool:
        if self.backend_worker is not None:
            current = self.backend_worker()
            return current is not None and worker is not None and current.key == worker.key
        if self.backend_pid is _recorded_backend_pid:
            if worker is None:
                return False
            return _recorded_backend_worker(expected_identity=worker) is not None
        return self.backend_pid() == pid

    def log(self, message: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if self.log_path.exists() and self.log_path.stat().st_size > self.LOG_MAX_BYTES:
                os.replace(self.log_path, self.log_path.with_suffix(".log.1"))
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] watchdog: {message}\n")
        except OSError:
            pass

    def _healthy_after_retries(self) -> bool:
        if self.probe():
            return True
        for _ in range(self.RETRIES):
            self.sleep(self.RETRY_SLEEP)
            if self.probe():
                self.log("INFO short interruption, recovered on retry")
                return True
        return False

    def check_once(self) -> str:
        if self._intentional_stop_marker().exists():
            self.frozen_checks = 0
            self.failed_starts = 0
            self._last_worker_identity = None
            self.log("INFO intentional stop marker present; skipping restart")
            return "intentional_stop"

        if self._healthy_after_retries():
            self.frozen_checks = 0
            self.failed_starts = 0
            self._last_worker_identity = None
            return "healthy"

        if self._intentional_stop_marker().exists():
            self.frozen_checks = 0
            self.failed_starts = 0
            self._last_worker_identity = None
            self.log("INFO intentional stop marker present; skipping restart")
            return "intentional_stop"

        worker, pid, worker_key = self._current_worker()
        if pid is not None and worker_key is not None:
            if worker_key != self._last_worker_identity:
                self.frozen_checks = 0
                if self._last_worker_identity is not None:
                    self.failed_starts = 0
                self._last_worker_identity = worker_key
            self.frozen_checks += 1
            if self.frozen_checks < self.FROZEN_THRESHOLD:
                self.log(
                    f"INFO no answer but process {pid} is alive "
                    f"({self.frozen_checks}/{self.FROZEN_THRESHOLD}); waiting"
                )
                return "waiting"
            self.log(f"WARNING process {pid} looks frozen; ending it")
            self._dump_stack(pid)
            if not self._confirm_worker_before_kill(worker, pid):
                self.log(f"INFO worker {pid} identity changed before stop; skipping kill")
                self.frozen_checks = 0
                self._last_worker_identity = None
                return "waiting"
            if self._intentional_stop_marker().exists():
                self.frozen_checks = 0
                self.failed_starts = 0
                self._last_worker_identity = None
                self.log("INFO intentional stop marker present; skipping restart")
                return "intentional_stop"
            self.kill(pid)
        self.frozen_checks = 0
        self._last_worker_identity = None

        if self.failed_starts:
            delay = min(self.MAX_BACKOFF, self.INTERVAL * 2**self.failed_starts)
            self.log(f"INFO start {self.failed_starts} did not help; waiting {delay:.0f}s")
            self.sleep(delay)
            if self._intentional_stop_marker().exists():
                self.failed_starts = 0
                self.log("INFO intentional stop marker present; skipping restart")
                return "intentional_stop"
            if self.probe():
                self.failed_starts = 0
                return "healthy"
        if self._intentional_stop_marker().exists():
            self.failed_starts = 0
            self.log("INFO intentional stop marker present; skipping restart")
            return "intentional_stop"
        self.failed_starts += 1
        if self.start():
            self.log("WARNING server was down; started it again")
            return "restarted"
        self.log("ERROR could not start the server task")
        return "start_failed"

    def _dump_stack(self, pid: int) -> None:
        py_spy = shutil.which("py-spy")
        if not py_spy:
            return
        res = run_quiet([py_spy, "dump", "--pid", str(pid)], timeout=5)
        if res.returncode == 0:
            dump = self.log_path.with_name(f"frozen-{_timestamp()}-pid{pid}.txt")
            dump.write_text(res.stdout, encoding="utf-8")
            self.log(f"INFO saved what the server was doing to {dump}")

    def run_forever(self) -> None:
        self.log("INFO watchdog started")
        while True:
            self.sleep(self.INTERVAL)
            try:
                self.check_once()
            except Exception as exc:  # The watchdog itself must never die.
                self.log(f"ERROR {type(exc).__name__}: {exc}")


def cmd_watchdog(_args: argparse.Namespace) -> int:
    if not _is_windows():
        warn("macOS and Linux use scripts/backend_watchdog.sh.")
        return 2
    Watchdog().run_forever()
    return 0


# ---------------------------------------------------------------------------
# ostk download and update
# ---------------------------------------------------------------------------


class OstkError(Exception):
    pass


def _download(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "youros-installer"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except http.client.HTTPException as exc:  # Connection dropped partway.
        raise OSError(f"download interrupted: {exc}") from exc


def ostk_asset_name(version: str) -> str:
    system = "Windows" if _is_windows() else platform.system()
    machine = platform.machine().lower()
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(machine, machine)
    if system == "Windows":
        # Only an x64 build is published. Windows 11 on ARM runs it as is.
        return f"ostk-{version}-x86_64-pc-windows-msvc.zip"
    if system == "Darwin":
        return f"ostk-{version}-{arch}-apple-darwin.tar.gz"
    if system == "Linux":
        return f"ostk-{version}-{arch}-unknown-linux-musl.tar.gz"
    raise OstkError(f"ostk is not available for {system}.")


def latest_ostk_release(timeout: float) -> tuple[str, dict[str, str]]:
    """(tag, {asset name: sha256}) for the newest release."""
    try:
        data = json.loads(_download(OSTK_API_LATEST, timeout))
        digests = {
            a["name"]: a["digest"].split(":", 1)[1].lower()
            for a in data.get("assets", [])
            if str(a.get("digest") or "").startswith("sha256:")
        }
        return data["tag_name"], digests
    except (OSError, ValueError, KeyError):
        pass
    # The API allows few anonymous requests per hour from one address, which a
    # shared office network can use up. The normal web page has no such limit.
    try:
        req = urllib.request.Request(
            f"{OSTK_WEB_BASE}/latest", method="HEAD", headers={"User-Agent": "youros-installer"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            tag = urllib.parse.unquote(resp.geturl().rstrip("/").rsplit("/", 1)[-1])
    except OSError as exc:
        raise OstkError(f"Could not reach GitHub to look up ostk ({exc}).") from exc
    if not re.match(r"^v?\d+\.\d+", tag):
        raise OstkError("Could not work out the latest ostk version.")
    return tag, {}


def published_sha256(asset_url: str, timeout: float) -> Optional[str]:
    """The checksum published next to the download, or None if there is none.

    Any other problem raises: a checksum that exists but cannot be read must
    stop the install, not be skipped.
    """
    try:
        text = _download(f"{asset_url}.sha256", timeout).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise OstkError(f"Could not read the ostk checksum ({exc}). Nothing was installed.") from exc
    except OSError as exc:
        raise OstkError(f"Could not read the ostk checksum ({exc}). Nothing was installed.") from exc
    match = re.match(r"\s*([0-9a-fA-F]{64})\b", text)
    if not match:
        raise OstkError("The published ostk checksum is not readable. Nothing was installed.")
    return match.group(1).lower()


def extract_ostk_binary(archive: bytes, asset: str) -> bytes:
    wanted = "ostk.exe" if asset.endswith(".zip") else "ostk"
    try:
        if asset.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(archive)) as zf:
                for info in zf.infolist():
                    if info.filename.replace("\\", "/").rsplit("/", 1)[-1] == wanted:
                        return zf.read(info)
        else:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if member.isfile() and member.name.rsplit("/", 1)[-1] == wanted:
                        handle = tf.extractfile(member)
                        if handle is not None:
                            return handle.read()
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as exc:
        raise OstkError(f"The ostk download is damaged ({exc}).") from exc
    raise OstkError(f"{wanted} is missing from the ostk download.")


def install_binary(content: bytes, target: Path) -> None:
    """Put a program in place, even while the old copy is running."""
    target.parent.mkdir(parents=True, exist_ok=True)
    for old in target.parent.glob(f"{target.name}.old-*"):
        try:
            old.unlink()
        except OSError:
            pass  # That older copy is still running. Next time.
    fresh = target.with_name(f"{target.name}.new-{os.getpid()}")
    parked = target.with_name(f"{target.name}.old-{os.getpid()}")
    try:
        fresh.write_bytes(content)
        fresh.chmod(0o755)
        if _is_windows() and target.exists():
            # Windows will not overwrite a running program but does let it be
            # renamed out of the way.
            os.replace(target, parked)
            try:
                os.replace(fresh, target)
            except OSError:
                os.replace(parked, target)
                raise
            try:
                parked.unlink()
            except OSError:
                pass
        else:
            os.replace(fresh, target)
    finally:
        fresh.unlink(missing_ok=True)


def find_ostk() -> Optional[Path]:
    found = shutil.which("ostk")
    if found:
        return Path(found)
    local = Path.home() / ".local" / "bin" / ("ostk.exe" if _is_windows() else "ostk")
    return local if local.is_file() else None


def _version_tuple(text: str) -> tuple[int, ...]:
    match = re.search(r"\d+(?:\.\d+)+", text)
    return tuple(int(p) for p in match.group(0).split(".")) if match else ()


def install_ostk(*, timeout: float = 60.0, lookup_timeout: float = 10.0) -> str:
    """Install or update ostk. Returns a plain sentence describing the result."""
    current = find_ostk()
    current_version: tuple[int, ...] = ()
    if current is not None:
        current_version = _version_tuple(run_quiet([str(current), "--version"]).stdout)
        if not current_version:
            return "Could not read the installed ostk version, so it was left as is."

    tag, digests = latest_ostk_release(lookup_timeout)
    version = tag.lstrip("v")
    if current_version and current_version >= _version_tuple(version):
        return f"ostk is up to date ({'.'.join(map(str, current_version))})."

    asset = ostk_asset_name(version)
    url = f"{OSTK_WEB_BASE}/download/{urllib.parse.quote(tag)}/{urllib.parse.quote(asset)}"
    try:
        archive = _download(url, timeout)
    except OSError as exc:
        raise OstkError(f"Could not download ostk ({exc}).") from exc

    expected = {s for s in (published_sha256(url, lookup_timeout), digests.get(asset)) if s}
    actual = hashlib.sha256(archive).hexdigest()
    if expected and expected != {actual}:
        raise OstkError(
            "The ostk download does not match its published checksum, so it was "
            "thrown away. Nothing was installed."
        )

    target = Path.home() / ".local" / "bin" / ("ostk.exe" if _is_windows() else "ostk")
    if current is not None and current.suffix.lower() in ("", ".exe"):
        target = Path(os.path.realpath(current))
    try:
        install_binary(extract_ostk_binary(archive, asset), target)
    except OSError as exc:
        raise OstkError(f"Could not write {target} ({exc}).") from exc
    checked = "" if expected else " (no checksum was published for it)"
    return f"ostk {version} installed to {target}{checked}."


def cmd_install_ostk(args: argparse.Namespace) -> int:
    if args.if_missing and find_ostk() is not None:
        say("ostk already installed.")
        return 0
    try:
        say(install_ostk())
        return 0
    except OstkError as exc:
        warn(str(exc))
        warn("yourOS still works without ostk for basic features (chat, tasks, settings).")
        return 1


# ---------------------------------------------------------------------------
# Data folder: first-time setup and moves
# ---------------------------------------------------------------------------


def _copy_missing(src: Path, dst: Path, conflicts: Optional[Path] = None) -> None:
    """Copy everything under ``src`` that ``dst`` does not have yet.

    Never overwrites. A file that exists in both places with different content
    keeps the ``dst`` version and, if ``conflicts`` is given, saves the other one
    there.
    """
    dst.mkdir(parents=True, exist_ok=True)
    for entry in os.scandir(src):
        source, target = Path(entry.path), dst / entry.name
        if entry.is_dir() and not is_dir_link(source):
            _copy_missing(source, target, conflicts / entry.name if conflicts else None)
        elif not entry.is_file():
            continue
        elif not target.exists():
            shutil.copy2(source, target)
        elif conflicts is not None and source.read_bytes() != target.read_bytes():
            conflicts.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, conflicts / entry.name)


def migrate_legacy_data() -> None:
    legacy, data = Path.home() / ".myos", youros_home()
    if legacy.is_dir() and not data.exists():
        say(f"Copying your settings and history from {legacy} to {data}...")
        _copy_missing(legacy, data)
        say("Done.")


def link_needles() -> int:
    """Keep tasks in the data folder, with a folder link inside the repo."""
    needles = REPO_DIR / ".ostk" / "needles"
    safe = youros_home() / "needles"
    if not needles.parent.is_dir():
        return 0  # ostk has not been set up in this folder yet.
    if is_dir_link(needles):
        safe.mkdir(parents=True, exist_ok=True)
        return 0

    parked: Optional[Path] = None
    try:
        if needles.is_dir():
            _copy_missing(needles, safe, youros_home() / f"needles-conflicts-{_timestamp()}")
            # Park instead of delete until the link is confirmed to work.
            parked = needles.with_name(f"needles.moved-{os.getpid()}")
            os.replace(needles, parked)
        else:
            safe.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        warn(f"Could not move your tasks to {safe} ({exc}). They are still in {needles}.")
        return 1

    if not create_dir_link(safe, needles):
        if parked is not None:
            os.replace(parked, needles)
        warn(f"Could not link {needles} to {safe}. Your tasks were left where they are.")
        return 1
    if parked is not None:
        remove_tree(parked)
        say(f"Moved tasks to {safe} (safe from updates).")
    return 0


def cmd_link_needles(_args: argparse.Namespace) -> int:
    return link_needles()


def windows_mcp_config(config: dict) -> dict:
    """Point the template's bash launcher at its Node twin."""
    for server in (config.get("mcpServers") or {}).values():
        if str(server.get("command", "")).endswith("mcp-quiet.sh"):
            server["command"] = "node"
            server["args"] = ["scripts/mcp-quiet.mjs", *server.get("args", [])]
    return config


def cmd_seed_config(_args: argparse.Namespace) -> int:
    """Create first-time config files. Existing files are never changed."""
    template, mcp = REPO_DIR / ".mcp.json.example", REPO_DIR / ".mcp.json"
    if template.is_file() and not mcp.exists():
        config = json.loads(template.read_text(encoding="utf-8"))
        _write_json(mcp, windows_mcp_config(config) if _is_windows() else config)
        say("Created .mcp.json from the template. Paste your own Stitch API key into it")
        say("to turn on the Stitch tools. The others work without further setup.")

    data = youros_home()
    for folder in (data, data / "specs", data / "drafts", data / "logs"):
        folder.mkdir(parents=True, exist_ok=True)
    settings = data / "settings.json"
    if settings.exists():
        say("Settings already exist. Keeping your current preferences.")
    else:
        shutil.copyfile(REPO_DIR / "settings.default.json", settings)
        say(f"Default settings created at {settings}")

    hooks = data / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REPO_DIR / ".claude" / "hooks" / "register_agent.py", hooks / "register_agent.py")
    return 0


def cmd_prepare(_args: argparse.Namespace) -> int:
    """Quick checks start.ps1 runs before every start. Never blocks starting."""
    migrate_legacy_data()
    if find_ostk() is None:
        say("ostk not installed. Skipping.")
        return 0
    try:
        say(install_ostk(timeout=30, lookup_timeout=5))
    except OstkError as exc:
        warn(f"{exc} Continuing.")
    ostk = find_ostk()
    if ostk is not None:
        try:
            # Output goes nowhere on purpose: ostk leaves a helper running that
            # would keep a pipe open and hang this step.
            subprocess.run(
                [str(ostk), "boot"],
                cwd=str(REPO_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                **_hidden_window_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            pass
    link_needles()
    return 0


def cmd_open_when_ready(args: argparse.Namespace) -> int:
    """Open the browser once the server answers."""
    if args.detach:
        subprocess.Popen(
            [sys.executable, "-X", "utf8", os.path.abspath(__file__), "open-when-ready"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **detached_subprocess_kwargs(),
        )
        return 0
    if not wait_until_healthy(120):
        return 1
    import webbrowser

    webbrowser.open(f"{preferred_schemes()[0]}://localhost:{BACKEND_PORT}")
    return 0


# ---------------------------------------------------------------------------
# youros* commands and the user's PATH
# ---------------------------------------------------------------------------

_PS1_COMMANDS = {
    "youros": "start.ps1",
    "youros-stop": "stop.ps1",
    "youros-update": "update.ps1",
}
_CTL_COMMANDS = {
    "youros-track": "track",
    "youros-claude": "claude-session",
    "youros-doctor": "doctor",
    "youros-bail": "bail",
}


def launcher_text(name: str, install_dir: str, home: str) -> str:
    """Text of one ``.cmd`` launcher.

    cmd.exe reads batch files in the computer's old code page, so an accented
    folder name written out in full would come back garbled. %USERPROFILE%
    avoids writing the user's name at all.
    """
    root = install_dir.rstrip("\\/")
    home = home.rstrip("\\/")
    if root.lower() == home.lower() or root.lower().startswith(home.lower() + "\\"):
        base = "%USERPROFILE%" + root[len(home) :].replace("%", "%%")
    else:
        base = root.replace("%", "%%")

    lines = ["@echo off", LAUNCHER_MARKER]
    if not base.isascii():
        # Installed outside the home folder in a folder with special letters:
        # switch cmd.exe to UTF-8 before it reads the line with the path.
        lines.append("chcp 65001 >nul")
    if name in _PS1_COMMANDS:
        run = (
            '"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile '
            f'-ExecutionPolicy Bypass -File "{base}\\{_PS1_COMMANDS[name]}" %*'
        )
    else:
        run = (
            f'"{base}\\api\\.venv\\Scripts\\python.exe" -X utf8 '
            f'"{base}\\scripts\\youros_ctl.py" {_CTL_COMMANDS[name]} %*'
        )
    # Leaving on the same line matters: updating rewrites this file while
    # cmd.exe is still partway through it.
    lines.append(f"{run} & exit /b")
    return "\r\n".join(lines) + "\r\n"


def write_launchers(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in (*_PS1_COMMANDS, *_CTL_COMMANDS):
        path = bin_dir / f"{name}.cmd"
        content = launcher_text(name, str(REPO_DIR), str(Path.home())).encode("utf-8")
        if not path.is_file() or path.read_bytes() != content:
            atomic_write_bytes(path, content)


def remove_launchers(bin_dir: Path) -> None:
    for name in (*_PS1_COMMANDS, *_CTL_COMMANDS):
        path = bin_dir / f"{name}.cmd"
        try:
            if LAUNCHER_MARKER.encode() in path.read_bytes():
                path.unlink()
                say(f"-> Removed {path}")
        except FileNotFoundError:
            continue


def merged_user_path(raw: str, folder: str) -> Optional[str]:
    """``raw`` with ``folder`` added at the end, or None if already there."""

    def canonical(entry: str) -> str:
        return ntpath.expandvars(entry.strip().strip('"')).rstrip("\\/").lower()

    entries = [e for e in raw.split(";") if e.strip()]
    if canonical(folder) in {canonical(e) for e in entries}:
        return None
    return ";".join([*entries, folder])


def add_to_user_path(folder: str) -> bool:
    """Add ``folder`` to the signed-in user's PATH. Returns True if it changed."""
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE
    ) as key:
        try:
            # QueryValueEx hands back entries such as %JAVA_HOME%\bin exactly as
            # stored. Writing them back with the same type keeps them working.
            raw, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            raw, kind = "", winreg.REG_EXPAND_SZ
        updated = merged_user_path(raw, folder)
        if updated is None:
            return False
        winreg.SetValueEx(key, "Path", 0, kind, updated)

    import ctypes

    # Tell Explorer, so newly opened windows see the change without signing out.
    hwnd_broadcast, wm_settingchange, abort_if_hung = 0xFFFF, 0x001A, 0x0002
    ctypes.windll.user32.SendMessageTimeoutW(  # type: ignore[attr-defined]
        hwnd_broadcast, wm_settingchange, 0, "Environment", abort_if_hung, 3000, None
    )
    return True


def cmd_install_commands(_args: argparse.Namespace) -> int:
    if not _is_windows():
        warn("install.sh sets up the youros commands on macOS and Linux.")
        return 2
    bin_dir = Path.home() / ".local" / "bin"
    write_launchers(bin_dir)
    if add_to_user_path(str(bin_dir)):
        say(f"Added {bin_dir} to your PATH.")
    say("Commands ready: " + ", ".join((*_PS1_COMMANDS, *_CTL_COMMANDS)))
    return 0


# ---------------------------------------------------------------------------
# Claude Code agent tracking (youros-track, youros-claude)
# ---------------------------------------------------------------------------


def staged_hook() -> Path:
    return youros_home() / "hooks" / "register_agent.py"


def _hook_entry(hook_file: Path) -> dict:
    # "args" makes Claude Code start Python directly. Without it the command
    # would go through Git Bash or PowerShell, which disagree about quoting.
    # The base Python is used because .venv can be deleted and rebuilt.
    python = _console_python(getattr(sys, "_base_executable", None) or sys.executable)
    return {"type": "command", "command": python, "args": [str(hook_file)]}


def _is_our_hook(hook: Any) -> bool:
    if not isinstance(hook, dict):
        return False
    text = " ".join([str(hook.get("command", "")), *map(str, hook.get("args") or [])])
    return any(marker in text for marker in HOOK_MARKERS)


def _hook_groups(settings: dict, path: Path) -> list:
    hooks = settings.get("hooks", {})
    groups = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        raise NotJsonObject(f"{path} has an unexpected hooks section, so it was left alone.")
    return groups


def tracking_enabled(path: Path) -> bool:
    return any(
        _is_our_hook(h)
        for g in _hook_groups(_read_json_object(path), path)
        if isinstance(g, dict)
        for h in g.get("hooks") or []
    )


def enable_tracking(path: Path, hook_file: Path) -> str:
    settings = _read_json_object(path)
    entry = _hook_entry(hook_file)
    for group in _hook_groups(settings, path):
        for i, hook in enumerate((group.get("hooks") or []) if isinstance(group, dict) else []):
            if _is_our_hook(hook):
                uses_python = "register_agent.py" in " ".join(map(str, hook.get("args") or []))
                if not uses_python or hook == entry:
                    return "already enabled"
                # Python or the yourOS folder moved since this was written.
                group["hooks"][i] = entry
                _write_json(path, settings, backup=True)
                return "updated"
    settings.setdefault("hooks", {}).setdefault("PreToolUse", []).append(
        {"matcher": "Agent", "hooks": [entry]}
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(path, settings, backup=True)
    return "enabled"


def disable_tracking(path: Path, *, delete_if_empty: bool = True) -> bool:
    settings = _read_json_object(path)
    groups = _hook_groups(settings, path)
    kept, removed = [], False
    for group in groups:
        hooks = (group.get("hooks") or []) if isinstance(group, dict) else []
        remaining = [h for h in hooks if not _is_our_hook(h)]
        if len(remaining) == len(hooks):
            kept.append(group)
            continue
        removed = True
        if remaining:
            kept.append({**group, "hooks": remaining})
    if not removed:
        return False
    settings["hooks"]["PreToolUse"] = kept
    if not kept:
        del settings["hooks"]["PreToolUse"]
    if not settings["hooks"]:
        del settings["hooks"]
    if settings or not delete_if_empty:
        _write_json(path, settings, backup=True)
    else:
        if path.is_file():
            try:
                shutil.copy2(os.path.realpath(path), Path(os.path.realpath(path) + ".bak"))
            except OSError:
                pass
        path.unlink()
    return True


def _require_staged_hook() -> Optional[Path]:
    hook = staged_hook()
    if hook.is_file():
        return hook
    installer = "install.ps1" if _is_windows() else "install.sh"
    warn(f"Missing {hook}. Run {installer} in the yourOS folder first.")
    return None


def cmd_track(args: argparse.Namespace) -> int:
    hook = _require_staged_hook()
    if hook is None:
        return 1
    folder = Path(args.path).expanduser() if args.path else Path.cwd()
    if not folder.is_dir():
        warn(f"Path does not exist: {folder}")
        return 1
    folder = Path(os.path.abspath(folder))
    settings = folder / ".claude" / "settings.local.json"
    try:
        if args.status:
            state = "tracking" if tracking_enabled(settings) else "NOT tracking"
            say(f"youros-track: {state} in {folder}")
        elif args.remove:
            if disable_tracking(settings):
                say(f"youros-track: tracking disabled in {folder}")
            else:
                say(f"youros-track: nothing to remove in {folder}")
        elif args.is_global:
            target = Path.home() / ".claude" / "settings.json"
            say(f"youros-track: {enable_tracking(target, hook)} for this computer (via {target})")
            say("Every Claude Code session on this computer will show its agents in yourOS.")
        else:
            say(f"youros-track: {enable_tracking(settings, hook)} in {folder}")
            say("Claude Code sessions opened here will show their agents in yourOS.")
    except (NotJsonObject, OSError) as exc:
        warn(str(exc))
        return 1
    return 0


def cmd_install_claude_hooks(_args: argparse.Namespace) -> int:
    """Counterpart of scripts/install-claude-hooks.sh (install.ps1 -WithClaudeHooks)."""
    target_dir = Path.home() / ".claude" / "hooks"
    target_dir.mkdir(parents=True, exist_ok=True)
    hook = target_dir / "register_agent.py"
    shutil.copyfile(REPO_DIR / ".claude" / "hooks" / "register_agent.py", hook)
    config = youros_home() / "config.json"
    try:
        result = enable_tracking(Path.home() / ".claude" / "settings.json", hook)
        data = _read_json_object(config)
        if data.get("torios_repo") != str(REPO_DIR):
            data["torios_repo"] = str(REPO_DIR)
            _write_json(config, data)
    except NotJsonObject as exc:
        warn(str(exc))
        return 1
    say(f"Claude Code hook {result} for every project on this computer.")
    return 0


def run_claude_session(claude_args: list[str]) -> int:
    """Run ``claude`` with tracking on, then put the settings file back."""
    if claude_args[:1] == ["--help"]:
        say("Usage: youros-claude [args...]")
        say("Starts Claude Code with yourOS agent tracking for this session only.")
        return 0
    hook = _require_staged_hook()
    if hook is None:
        return 1
    if shutil.which("claude") is None:
        warn(
            "claude was not found. Install it with: "
            "npm install -g @anthropic-ai/claude-code"
        )
        return 1

    folder = Path.cwd() / ".claude"
    settings = folder / "settings.local.json"
    had_folder = folder.is_dir()
    before = settings.read_bytes() if settings.is_file() else None

    class Stopped(Exception):
        pass

    def stop(_signum, _frame):
        raise Stopped

    # Ctrl+C belongs to Claude Code, which uses it to interrupt an answer. A
    # do-nothing handler (unlike SIG_IGN) is not passed on to the child.
    previous = {signal.SIGINT: signal.signal(signal.SIGINT, lambda *_: None)}
    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is not None:
            previous[signum] = signal.signal(signum, stop)

    child: Optional[subprocess.Popen] = None
    try:
        enable_tracking(settings, hook)
        say("youros-claude: tracking active for this session only")
        say()
        child = subprocess.Popen(prepare_subprocess_argv(["claude", *claude_args]))
        while True:
            try:
                # Short waits so Windows gets a chance to run the handlers above.
                return child.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                continue
    except NotJsonObject as exc:
        warn(str(exc))
        return 1
    except Stopped:
        if child is not None and child.poll() is None:
            child.terminate()
        return 143
    finally:
        if before is not None:
            settings.write_bytes(before)
        else:
            settings.unlink(missing_ok=True)
            if not had_folder:
                try:
                    folder.rmdir()
                except OSError:
                    pass
        for signum, handler in previous.items():
            signal.signal(signum, handler)


# ---------------------------------------------------------------------------
# doctor: counterpart of scripts/youros-doctor.sh
# ---------------------------------------------------------------------------


class Report:
    def __init__(self) -> None:
        self.failed = False
        color = sys.stdout is not None and sys.stdout.isatty()
        if color and _is_windows():
            os.system("")  # Makes older Windows consoles understand color codes.
        # The check and cross marks do not exist in many Windows console fonts.
        marks = ("[ok]", "[x]", "[!]") if _is_windows() else ("\u2713", "\u2717", "\u26a0")
        codes = ("32", "31", "33")
        self._marks = [
            f"\033[0;{code}m{mark}\033[0m" if color else mark for mark, code in zip(marks, codes)
        ]

    def ok(self, text: str) -> None:
        say(f"{self._marks[0]} {text}")

    def fail(self, text: str, fix: str) -> None:
        self.failed = True
        say(f"{self._marks[1]} {text}")
        say(f"  fix: {fix}")

    def caution(self, text: str) -> None:
        say(f"{self._marks[2]} {text}")


def _first_answering(urls: Iterable[str]) -> Optional[str]:
    return next((u for u in urls if 200 <= http_status(u)[0] < 300), None)


def cmd_doctor(_args: argparse.Namespace) -> int:
    env = os.environ
    data = Path(env.get("DOCTOR_YOUROS_DIR") or youros_home())
    schemes = ("https", "http") if has_local_certs(data) else ("http", "https")
    start_cmd = ".\\start.ps1" if _is_windows() else "./start.sh"
    dev_frontend = "scripts\\dev-frontend.ps1" if _is_windows() else "scripts/dev-frontend.sh"

    backend = env.get("DOCTOR_BACKEND_URL")
    if not backend:
        candidates = [f"{s}://127.0.0.1:{BACKEND_PORT}" for s in schemes]
        backend = next(
            (u for u in candidates if http_status(f"{u}/api/status")[0] == 200), candidates[0]
        )
    frontend = env.get("DOCTOR_FRONTEND_URL")
    if not frontend:
        candidates = [f"{s}://127.0.0.1:{FRONTEND_PORT}" for s in schemes]
        built = (REPO_DIR / "app" / "dist" / "index.html").is_file()
        frontend = _first_answering([*candidates, backend]) or (backend if built else candidates[0])

    report = Report()

    code, _ = http_status(f"{backend}/api/status")
    backend_up = code == 200
    if backend_up:
        report.ok(f"Backend reachable ({backend})")
    else:
        if _is_windows():
            fix = f"schtasks /Run /TN {TASK_BACKEND}" if task_registered(TASK_BACKEND) else start_cmd
        elif sys.platform == "darwin":
            fix = "launchctl kickstart -k gui/$(id -u)/com.youros.backend"
        else:
            fix = start_cmd
        report.fail(f"Backend not reachable ({backend}, got {code or 'no answer'})", fix)

    if 200 <= http_status(frontend)[0] < 300:
        report.ok(f"Frontend reachable ({frontend})")
    else:
        how = f"{start_cmd} (or {dev_frontend} for development)" if f":{BACKEND_PORT}" in frontend else dev_frontend
        report.caution(f"Frontend not reachable ({frontend}). Run {how}")

    settings = data / "settings.json"
    if not settings.is_file():
        report.fail(f"settings.json not found ({settings})", f"run {'install.ps1' if _is_windows() else './install.sh'} again")
    else:
        try:
            json.loads(settings.read_text(encoding="utf-8-sig"))
            report.ok(f"settings.json exists and parses ({settings})")
        except (ValueError, OSError):
            report.fail(
                f"settings.json exists but is not valid JSON ({settings})",
                f"copy {settings}.bak over it to restore the backup",
            )

    if _is_windows():
        # There is no socket file to look for on Windows.
        ostk = find_ostk()
        version = run_quiet([str(ostk), "--version"]).stdout.strip() if ostk else ""
        if version:
            report.ok(f"ostk works ({version})")
        else:
            report.fail("ostk is missing or does not start", ".\\install.ps1")
    else:
        sock = Path(env.get("DOCTOR_SOCK_PATH") or REPO_DIR / ".ostk" / "ostk.sock")
        if sock.exists():
            report.ok(f"Kernel socket present ({sock})")
        else:
            report.fail(f"Kernel socket not found ({sock})", "ostk boot")

    if backend_up:
        for name, endpoint, marker in (
            ("GitHub", "/api/github/status", "github_token.json"),
            ("Google (Gmail, Calendar, Drive)", "/api/gmail/auth/status", "google_token.json"),
            ("Slack", "/api/slack/status", "slack_workspaces"),
            ("Atlassian", "/api/atlassian/status", "atlassian_config.json"),
        ):
            path = data / marker
            # An empty folder means the tool was never connected: skip, not fail.
            if not path.exists() or (path.is_dir() and not any(path.iterdir())):
                continue
            code, body = http_status(f"{backend}{endpoint}")
            if code == 0:
                warn(f"note: could not ask yourOS about {name}; treating it as not connected")
            try:
                status = json.loads(body)
                connected = bool(status.get("connected") or status.get("authenticated"))
            except (ValueError, AttributeError):
                connected = False
            if connected:
                report.ok(f"{name} connected")
            else:
                report.fail(
                    f"{name} token missing or expired",
                    f"Open yourOS in the browser and reconnect {name} under Settings > Connections",
                )

    for folder in ("specs", "drafts"):
        full = data / folder
        if full.is_dir():
            report.ok(f"{folder} folder present ({full})")
        elif settings.is_file():
            report.caution(f"{full} not created yet. It appears when you create one in the app")
        else:
            report.fail(f"{folder} folder missing ({full})", f'mkdir "{full}"')

    say()
    if report.failed:
        say("One or more checks failed. See the fixes above.")
        return 1
    say("All checks passed.")
    return 0


# ---------------------------------------------------------------------------
# bail: counterpart of scripts/youros-bail.sh (same file format)
# ---------------------------------------------------------------------------

BAIL_STATE = "ostk-state.bail"
BAIL_EXTRAS = "youros-extras.tar.gz"

# Transient, reproducible, or secret. Same list as youros-bail.sh.
BAIL_EXCLUDES = (
    "*.jsonl",
    "github_token.json",
    "localhost.key",
    "localhost.crt",
    ".env",
    "exports",
    "files",
    "agent_workspace",
    "agent_workspace.json",
    "agent_memory",
    "agents",
    "calendar_cache",
    "drive_cache",
)


def _bail_folders() -> list[Path]:
    env = os.environ
    home = Path.home()
    memory = home / ".claude" / "projects" / encode_claude_project_slug(REPO_DIR) / "memory"
    return [
        Path(p)
        for p in (
            env.get("YOUROS_DIR") or youros_home(),
            env.get("MEMORY_DIR") or memory,
            env.get("HANDOFFS_DIR") or home / ".claude" / "handoffs",
            env.get("DECISIONS_DIR") or REPO_DIR / ".ostk" / "decisions",
            env.get("POLICY_DIR") or REPO_DIR / ".ostk" / "policy",
        )
    ]


def _ostk_bail(action: str, *args: str) -> None:
    ostk = find_ostk()
    if ostk is None:
        raise OstkError("ostk is not installed, and this command needs it.")
    if subprocess.run([str(ostk), "bail", action, *args], cwd=str(REPO_DIR)).returncode != 0:
        raise OstkError(f"ostk bail {action} failed.")


def _pack_extras(out: Path) -> None:
    home = Path(os.path.abspath(Path.home()))
    with tarfile.open(out, "w:gz") as tar:

        def add(path: Path) -> None:
            if any(fnmatch.fnmatch(path.name, pattern) for pattern in BAIL_EXCLUDES):
                return
            if is_dir_link(path):
                return
            try:
                tar.add(path, arcname=path.relative_to(home).as_posix(), recursive=False)
                if path.is_dir():
                    for child in sorted(path.iterdir()):
                        add(child)
            except OSError as exc:
                warn(f"skipped {path} ({exc})")

        for folder in _bail_folders():
            folder = Path(os.path.abspath(folder))
            if not folder.is_dir():
                continue
            if not folder.is_relative_to(home):
                warn(f"skipped {folder} because it is outside your home folder")
                continue
            add(folder)


def _restore_extras(archive: Path) -> None:
    home = Path(os.path.realpath(Path.home()))
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            target = Path(os.path.realpath(home / member.name))
            # Only plain files and folders, only inside the home folder.
            if not (member.isfile() or member.isdir()) or not target.is_relative_to(home):
                warn(f"skipped {member.name}")
                continue
            try:
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                assert source is not None
                with source, open(target, "wb") as fh:
                    shutil.copyfileobj(source, fh)
                os.utime(target, (member.mtime, member.mtime))
                if not _is_windows():
                    os.chmod(target, member.mode & 0o777)
            except OSError as exc:
                warn(f"skipped {member.name} ({exc})")


def cmd_bail(args: argparse.Namespace) -> int:
    bundle = Path(os.path.abspath(os.path.expanduser(args.file)))
    try:
        with tempfile.TemporaryDirectory(prefix="youros-bail-") as tmp_name:
            tmp = Path(tmp_name)
            if args.action == "pack":
                say("Packing ostk state (tasks, decisions, docs)...")
                _ostk_bail("pack", "--out", str(tmp / BAIL_STATE))
                say("Adding your data folder, memory, and handoffs...")
                _pack_extras(tmp / BAIL_EXTRAS)
                with tarfile.open(bundle, "w:gz") as tar:
                    for name in (BAIL_STATE, BAIL_EXTRAS):
                        tar.add(tmp / name, arcname=name)
                say(f"Packed {bundle} ({bundle.stat().st_size / 1_048_576:.1f} MB)")
                return 0

            if not bundle.is_file():
                raise OstkError(f"File not found: {bundle}")
            with tarfile.open(bundle, "r:gz") as tar:
                for name in (BAIL_STATE, BAIL_EXTRAS):
                    try:
                        source = tar.extractfile(name)
                    except KeyError:
                        source = None
                    if source is not None:
                        with source, open(tmp / name, "wb") as fh:
                            shutil.copyfileobj(source, fh)
            if not (tmp / BAIL_STATE).is_file():
                raise OstkError(f"Not a yourosbail archive (missing {BAIL_STATE}).")
            say("Verifying signature...")
            _ostk_bail("verify", str(tmp / BAIL_STATE))
            if args.action == "verify":
                say("Signature valid.")
                return 0
            say("Restoring ostk state...")
            _ostk_bail("unpack", str(tmp / BAIL_STATE))
            if (tmp / BAIL_EXTRAS).is_file():
                say("Restoring your data folder, memory, and handoffs...")
                _restore_extras(tmp / BAIL_EXTRAS)
            say("Restored.")
            return 0
    except (OstkError, tarfile.TarError, OSError) as exc:
        warn(f"error: {exc}")
        return 1


# ---------------------------------------------------------------------------
# setup-cert: counterpart of scripts/setup-localhost-cert.sh
# ---------------------------------------------------------------------------

# CA:FALSE matters. OpenSSL's default would make a certificate that can sign
# others, and trusting that would let anyone who reads the key file pose as any
# website on this computer.
_OPENSSL_CONFIG = """[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = localhost
[ext]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost, IP:127.0.0.1, IP:::1
"""


def find_openssl() -> Optional[str]:
    found = shutil.which("openssl")
    if found:
        return found
    git = shutil.which("git")
    if git:
        # Git for Windows ships openssl.exe but does not put it on PATH.
        # git.exe is in <root>\cmd or <root>\bin.
        root = Path(git).parent.parent
        for relative in ("usr/bin/openssl.exe", "mingw64/bin/openssl.exe"):
            if (root / relative).is_file():
                return str(root / relative)
    return None


def create_local_certificate(data: Path) -> bool:
    openssl = find_openssl()
    if openssl is None:
        warn("Creating a certificate needs mkcert or openssl, and neither was found.")
        return False
    data.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="youros-cert-") as tmp_name:
        tmp = Path(tmp_name)
        (tmp / "openssl.cnf").write_text(_OPENSSL_CONFIG, encoding="ascii")
        # Relative names plus cwd: openssl mishandles accented paths on Windows.
        res = run_quiet(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-nodes", "-days", "825",
             "-config", "openssl.cnf", "-keyout", "localhost.key", "-out", "localhost.crt"],
            cwd=tmp,
            timeout=60,
        )
        if res.returncode != 0:
            warn(f"openssl could not create the certificate: {res.stderr.strip()}")
            return False
        atomic_write_bytes(data / "localhost.key", (tmp / "localhost.key").read_bytes(), mode=0o600)
        atomic_write_bytes(data / "localhost.crt", (tmp / "localhost.crt").read_bytes())
    return True


def certificate_thumbprint(cert: Path) -> Optional[str]:
    try:
        der = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    return hashlib.sha1(der).hexdigest()


def cmd_setup_cert(args: argparse.Namespace) -> int:
    if not _is_windows():
        return subprocess.call(["bash", str(REPO_DIR / "scripts" / "setup-localhost-cert.sh")])
    data = youros_home()
    say("yourOS works fine without a certificate. This adds one so the browser can use")
    say("https://localhost, by telling Windows to trust it for your account only.")
    # --trust is the user's own explicit yes. Nothing else ever adds trust.
    if not args.trust and not confirm("Create a certificate and trust it?"):
        say("Nothing changed.")
        return 0

    mkcert = shutil.which("mkcert")
    if mkcert:
        data.mkdir(parents=True, exist_ok=True)
        ok = subprocess.call([mkcert, "-install"]) == 0 and subprocess.call(
            [mkcert, "-cert-file", "localhost.crt", "-key-file", "localhost.key",
             "localhost", "127.0.0.1", "::1"],
            cwd=str(data),
        ) == 0
        if not ok:
            warn("mkcert did not finish. Nothing else was changed.")
            return 1
    else:
        created = not has_local_certs(data)
        if created and not create_local_certificate(data):
            return 1
        say("Windows will now ask you to confirm. Choose Yes.")
        res = run_quiet(
            ["certutil", "-user", "-addstore", "Root", "localhost.crt"], timeout=300, cwd=data
        )
        if res.returncode != 0:
            if created:
                # An untrusted certificate would switch yourOS to https and
                # greet every visit with a browser warning.
                for name in ("localhost.key", "localhost.crt"):
                    (data / name).unlink(missing_ok=True)
            warn("Windows did not add the certificate. Nothing was changed.")
            return 1
    say("Done. Restart yourOS, then open a new browser tab.")
    return 0


def remove_certificate_trust(data: Path) -> None:
    """Remove trust for exactly our certificate.

    Matching by the name "localhost" would also delete the development
    certificate that other tools, such as .NET, install under the same name.
    """
    thumbprint = certificate_thumbprint(data / "localhost.crt")
    if thumbprint:
        run_quiet(["certutil", "-user", "-delstore", "Root", thumbprint], timeout=300)


# ---------------------------------------------------------------------------
# uninstall: counterpart of uninstall.sh
# ---------------------------------------------------------------------------


def _extended_path(path: Path) -> str:
    # node_modules easily exceeds the classic 260-character limit.
    text = os.path.abspath(path)
    if _is_windows() and not text.startswith("\\\\"):
        return "\\\\?\\" + text
    return text


def remove_tree(path: Path) -> bool:
    """Delete a file or folder. A folder link is unlinked, never followed."""
    if is_dir_link(path):
        try:
            # A Windows junction is removed like an empty folder. A symlink on
            # macOS and Linux is removed like a file.
            os.rmdir(path) if os.name == "nt" else os.unlink(path)
            return True
        except OSError as exc:
            warn(f"Could not remove the link {path} ({exc}).")
            return False
    if not path.exists():
        return True

    def retry_writable(func, target, _exc):
        # Windows refuses to delete read-only files.
        os.chmod(target, stat.S_IWRITE)
        func(target)

    try:
        if path.is_dir():
            if sys.version_info >= (3, 12):
                shutil.rmtree(_extended_path(path), onexc=retry_writable)
            else:
                shutil.rmtree(_extended_path(path), onerror=retry_writable)
        else:
            path.unlink()
        return True
    except OSError as exc:
        warn(f"Could not remove {path} ({exc}). Close programs using it and try again.")
        return False


def _ostk_processes() -> list[int]:
    pattern = re.compile(r"\bostk(?:\.exe)?[\"']?\s+(?:daemon|kernel)\b", re.IGNORECASE)
    return [p.pid for p in process_table().values() if pattern.search(p.command)]


def cmd_uninstall(args: argparse.Namespace) -> int:
    if not _is_windows():
        warn("Use ./uninstall.sh on macOS and Linux.")
        return 2
    venv = _normalize_command(str(REPO_DIR / "api" / ".venv"))
    if _normalize_command(sys.executable).startswith(venv + "/"):
        warn("Run uninstall.ps1 instead. This Python is one of the files being removed.")
        return 2

    home, data = Path.home(), youros_home()
    say("=== yourOS uninstall ===")
    say(f"Folder: {REPO_DIR}")
    say()
    say("-> Stopping yourOS...")
    cmd_stop(argparse.Namespace(port=BACKEND_PORT, frontend_port=FRONTEND_PORT))
    ok = cmd_unregister_tasks(args) == 0

    say("-> Removing api\\.venv, app\\node_modules, app\\dist, .mcp.json...")
    for relative in ("api/.venv", "app/node_modules", "app/dist", ".mcp.json"):
        ok = remove_tree(REPO_DIR / relative) and ok
    # Without this, deleting the yourOS folder later with a tool that follows
    # folder links would delete the real tasks in the data folder.
    needles = REPO_DIR / ".ostk" / "needles"
    if is_dir_link(needles):
        ok = remove_tree(needles) and ok
    remove_launchers(home / ".local" / "bin")

    hook = home / ".claude" / "hooks" / "register_agent.py"
    if hook.is_file():
        hook.unlink()
        say(f"-> Removed Claude Code hook {hook}")
    claude_settings = home / ".claude" / "settings.json"
    try:
        if claude_settings.is_file() and disable_tracking(claude_settings, delete_if_empty=False):
            say(f"   removed its entry from {claude_settings}")
    except (NotJsonObject, OSError) as exc:
        warn(f"   {exc} Remove the register_agent entry by hand.")

    ostk = home / ".local" / "bin" / "ostk.exe"
    cache = home / ".cache" / "ostk"
    if not args.purge:
        say()
        say("Done. Kept (run with -Purge to also remove):")
        for path in (data, ostk, cache):
            if path.exists():
                say(f"  - {path}")
    else:
        say()
        say("=== Purge: removing user data and ostk ===")
        if (data / "localhost.crt").is_file() and confirm(
            "Stop trusting the yourOS localhost certificate?", args.yes
        ):
            remove_certificate_trust(data)
        # ostk first: it keeps files inside the data folder open.
        running = _ostk_processes()
        if running and confirm("Stop the running ostk processes?", args.yes):
            for pid in running:
                kill_process_tree_sync(pid)
        if data.exists():
            say(f"-> {data} contains all your tasks, chats, and settings.")
            if confirm(f"Delete {data}?", args.yes):
                ok = remove_tree(data) and ok
        if ostk.is_file() and confirm(f"Remove {ostk}?", args.yes):
            ok = remove_tree(ostk) and ok
        if cache.is_dir() and confirm(f"Remove {cache}?", args.yes):
            ok = remove_tree(cache) and ok
        say()
        say("=== Done. ===")
    say()
    say(f"The yourOS folder itself is untouched. Delete {REPO_DIR} yourself when you are ready.")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="youros_ctl.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func: Callable[[argparse.Namespace], int], help_text: str):
        cmd = sub.add_parser(name, help=help_text, description=help_text)
        cmd.set_defaults(func=func)
        return cmd

    p = add("install-ostk", cmd_install_ostk, "Install ostk, or update it if a newer one exists")
    p.add_argument("--if-missing", action="store_true", help="do nothing if ostk is installed")
    add("seed-config", cmd_seed_config, "Create first-time config files, never changing existing ones")
    add("prepare", cmd_prepare, "Checks to run before starting the server")
    add("link-needles", cmd_link_needles, "Keep tasks in the data folder instead of the repo")
    add("install-commands", cmd_install_commands, "Create the youros commands and add them to PATH")
    add("install-claude-hooks", cmd_install_claude_hooks, "Track agents from every Claude Code session")
    add("register-tasks", cmd_register_tasks, "Start yourOS automatically at sign-in")
    add("unregister-tasks", cmd_unregister_tasks, "Turn automatic start off")
    add("tasks-registered", cmd_tasks_registered, "Exit 0 if automatic start is set up")
    p = add("start-tasks", cmd_start_tasks, "Start yourOS in the background")
    p.add_argument("--wait", type=int, default=90, help="seconds to wait for it to answer")
    add("restart-tasks", cmd_restart_tasks, "Restart yourOS in the background")
    p = add("stop", cmd_stop, "Stop yourOS")
    p.add_argument("--port", type=int, default=BACKEND_PORT)
    p.add_argument("--frontend-port", type=int, default=FRONTEND_PORT)
    add("watchdog", cmd_watchdog, "Restart the server whenever it crashes or freezes")
    p = add("open-when-ready", cmd_open_when_ready, "Open the browser once yourOS answers")
    p.add_argument("--detach", action="store_true")
    add("doctor", cmd_doctor, "Check that everything yourOS needs is working")
    p = add("bail", cmd_bail, "Move your setup to another computer")
    p.add_argument("action", choices=("pack", "unpack", "verify"))
    p.add_argument("file")
    p = add("track", cmd_track, "Show this folder's Claude Code agents in yourOS")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--remove", "--off", action="store_true", help="turn tracking off")
    group.add_argument("--status", action="store_true", help="say whether tracking is on")
    group.add_argument("--global", dest="is_global", action="store_true", help="every folder")
    p.add_argument("path", nargs="?", help="folder to use instead of the current one")
    p = add("setup-cert", cmd_setup_cert, "Create and trust a certificate for https://localhost")
    p.add_argument("--trust", action="store_true", help="answer yes to the question")
    p = add("uninstall", cmd_uninstall, "Remove yourOS (run through uninstall.ps1)")
    p.add_argument("--purge", action="store_true")
    p.add_argument("--yes", "-y", action="store_true")
    # Listed for --help only; main() passes its arguments through untouched.
    add("claude-session", lambda _a: 0, "Run claude with agent tracking for one session")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if argv[:1] == ["claude-session"]:
        return run_claude_session(argv[1:])
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
