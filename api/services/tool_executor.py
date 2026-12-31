"""Tool definitions and execution for yourOS chat agent loop.

Defines the tools that Claude can call (read files, write files, run commands,
etc.) and executes them safely within the workspace boundary.
"""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, Awaitable, Optional
from urllib.parse import quote_plus, urljoin, urlparse

import httpx

from services.ostk import ostk
from services.tool_approvals import Worked

from config import PROJECT_ROOT
from services.youros_paths import youros_home

WORKSPACE = PROJECT_ROOT
COMMAND_TIMEOUT = 120  # seconds, for commands nobody had to approve
APPROVED_COMMAND_TIMEOUT = 45 * 60  # an approved app build can take a while
_COMMIT_TIMEOUT = 10 * 60  # a project may run its tests before a commit
_STOP_GRACE = 3  # seconds to tidy up before being stopped for good
_OUTPUT_HEAD = 6_000
_OUTPUT_TAIL = 24_000


# Set while an approved action runs: the project it was shown with. Switching
# projects between asking and approving must not move the action.
_approved_folder: ContextVar[Optional[Path]] = ContextVar("_approved_folder", default=None)


def _project_folder(folder: Path) -> Path:
    """``folder``, or the active project when ``folder`` is the installed app.

    The installed app must never treat its own program folder as the
    person's project. Writing there would also break the app's signature.
    """
    from services.app_paths import is_inside_app_bundle

    approved = _approved_folder.get()
    if approved is not None:
        return approved
    if not is_inside_app_bundle(folder):
        return Path(folder)
    from config import get_active_repo_path

    return Path(get_active_repo_path())


def _command_folder() -> Path:
    """Where commands run and searches start."""
    return _project_folder(WORKSPACE)


def _workspace_root() -> Path:
    """The folder file tools may read and write.

    Reads config.PROJECT_ROOT at call time so monkeypatching in tests works.
    """
    import config as _cfg

    return _project_folder(_cfg.PROJECT_ROOT).resolve()


class _BoundedOutput:
    """Keeps the start and the end of a long output, dropping the middle."""

    def __init__(self) -> None:
        self.head = bytearray()
        self.tail = bytearray()
        self.dropped = 0

    def add(self, chunk: bytes) -> None:
        room = _OUTPUT_HEAD - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        self.tail += chunk
        extra = len(self.tail) - _OUTPUT_TAIL
        if extra > 0:
            del self.tail[:extra]
            self.dropped += extra

    def text(self) -> str:
        middle = f"\n... ({self.dropped} characters left out) ...\n" if self.dropped else ""
        return self.head.decode(errors="replace") + middle + self.tail.decode(errors="replace")


async def _stop_command(proc: Any) -> None:
    """Stop a command and everything it started.

    It gets a moment to tidy up first, so git and build tools do not leave
    lock files behind.
    """
    import signal

    def _send(sig: int) -> None:
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    if os.name != "posix":
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return
    _send(signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=_STOP_GRACE)
    except asyncio.TimeoutError:
        pass
    finally:
        # Also reaches anything the command left running behind it.
        _send(signal.SIGKILL)


# Runs after an approved command. pipefail makes "build | tail" report the
# build's failure. It also makes "log | head" report 141, because head stops
# reading. Those two are told apart here by looking at every part of the pipe.
_PIPE_CHECK = """

__youros_code=$? __youros_parts=("${PIPESTATUS[@]}")
if [ "$__youros_code" -eq 141 ]; then
  for __youros_part in "${__youros_parts[@]}"; do
    if [ "$__youros_part" -ne 0 ] && [ "$__youros_part" -ne 141 ]; then exit "$__youros_part"; fi
  done
  if [ "$__youros_part" -eq 0 ] && [ "$YOUROS_ONE_PIPE" = 1 ]; then
    echo "Note: the output was cut short on purpose, so an earlier part of this command may not have finished." >&2
    exit 0
  fi
fi
exit "$__youros_code"
"""


def _ends_in_its_only_pipe(command: str) -> bool:
    """True when nothing after the first pipe could have been skipped.

    In "log | head && deploy" a cut-short log skips the deploy, so that must
    not count as success. The last part must also be one that is known to stop
    reading early. Anything unclear counts as False.
    """
    steps = re.split(r"&&|\|\||[;&\n]", command.strip())
    if any("|" in step for step in steps[:-1]):
        return False
    reader = steps[-1].rsplit("|", 1)[-1].split()
    if not reader:
        return False
    if reader[0] == "head":
        return True
    return reader[0] == "grep" and any(re.fullmatch(r"-[a-zA-Z]*[qm]\d*|--quiet|--max-count.*", a) for a in reader[1:])


async def _finish_command(proc: Any, timeout: float) -> str:
    """Collect a command's output and exit code. Never leaves it running."""
    out, err = _BoundedOutput(), _BoundedOutput()

    async def _drain(stream: Any, into: _BoundedOutput) -> None:
        while chunk := await stream.read(65_536):
            into.add(chunk)

    async def _all() -> int:
        await asyncio.gather(_drain(proc.stdout, out), _drain(proc.stderr, err))
        return await proc.wait()

    timed_out = False
    code: Optional[int] = None
    try:
        code = await asyncio.wait_for(_all(), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
        await _stop_command(proc)
        await proc.wait()
    except asyncio.CancelledError:
        await _stop_command(proc)
        raise
    parts = [text for text in (out.text(),) if text]
    if errors := err.text():
        parts.append(f"STDERR:\n{errors}")
    if timed_out:
        parts.append(f"Command timed out after {int(timeout)} seconds")
    else:
        parts.append(f"Exit code: {code}")
    return "\n".join(parts)

# Tools that mutate files, workspace state, external services, background tasks,
# or delegate execution to another model. Stripped and blocked whenever the
# active isolation policy is "sealed" or "locked".
_MUTATING_TOOLS: frozenset[str] = frozenset({
    "write_file",
    "edit_file",
    "run_command",
    "create_task",
    "create_tasks_from_spec",
    "build_tasks_from_file",
    "build_from_recent_tasks",
    "close_task",
    "git_commit",
    "create_calendar_event",
    "send_email",
    "delete_emails",
    "upload_to_drive",
    "spawn_agent",
    "chat_schedule_wakeup",
    "chat_monitor",
    "delegate_to_model",
    "secret_proxy_request",
})

# Per-turn ContextVars populated while a chat provider runs tools so
# delegate_to_model knows the originating websocket, tab, provider, and depth.
current_ws: ContextVar[Any] = ContextVar("tool_executor_current_ws", default=None)
current_tab_id: ContextVar[str] = ContextVar("tool_executor_current_tab_id", default="")
current_provider: ContextVar[str] = ContextVar("tool_executor_current_provider", default="")
delegation_depth: ContextVar[int] = ContextVar("tool_executor_delegation_depth", default=0)


@contextmanager
def tool_turn_context(
    websocket: Any = None,
    tab_id: str = "",
    provider: str = "",
    depth: Optional[int] = None,
):
    """Bind per-turn tool execution metadata in ContextVars for the duration of a block."""
    tok_ws = current_ws.set(websocket)
    tok_tab = current_tab_id.set(tab_id or "")
    tok_prov = current_provider.set((provider or "").strip().lower())
    tok_depth = delegation_depth.set(depth) if depth is not None else None
    try:
        yield
    finally:
        current_ws.reset(tok_ws)
        current_tab_id.reset(tok_tab)
        current_provider.reset(tok_prov)
        if tok_depth is not None:
            delegation_depth.reset(tok_depth)


def _is_sealed_or_locked() -> bool:
    """Return True when enterprise or personal isolation policy is sealed or locked."""
    try:
        from services import policy_enforcement

        return policy_enforcement.get_isolation_level() in ("sealed", "locked")
    except Exception:
        return False

# Directories containing secrets or private user data that chat tools must never read.
_SECRET_DIR_PARTS = frozenset({".ssh", ".aws", ".gnupg"})
_SECRET_EXACT_FILENAMES = frozenset({
    "settings.json",
    "enterprise.json",
    "session_secret",
    "vapid_keys.json",
    "push_subscriptions.json",
    "signing.key",
    "webhooks.json",
    "secret_proxy_rules.json",
})
_SECRET_SUFFIXES = (".key", ".pem")


def _local_api_base_url() -> str:
    """Return the local backend base URL honoring PORT/UVICORN_PORT and local TLS certs."""
    raw_port = (
        os.environ.get("PORT", "").strip()
        or os.environ.get("UVICORN_PORT", "").strip()
        or "8000"
    )
    try:
        port = int(raw_port)
    except ValueError:
        port = 8000
    home = youros_home()
    has_tls = (home / "localhost.crt").is_file() and (home / "localhost.key").is_file()
    scheme = "https" if has_tls else "http"
    return f"{scheme}://127.0.0.1:{port}"

# Shell metacharacters that can chain, redirect, or expand commands.
_SHELL_META_TOKENS = (";", "&&", "||", "|", "`", "$(", "$", ">", "<", "\n", "\r", "&")
_SAFE_READONLY_EXECUTABLES = frozenset({"pwd", "whoami", "date", "uname", "which", "echo"})
_SAFE_GIT_READONLY_SUBCOMMANDS = frozenset({"status", "diff", "log", "show", "rev-parse"})
_UNSAFE_GIT_FLAGS = ("--output", "-o", "--ext-diff", "--exec", "--upload-pack", "-c", "--no-index", "--textconv")

# Private, loopback, link-local, CGNAT, and IPv6 ULA networks blocked for SSRF protection.
_SSRF_BLOCKED_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)
_SSRF_BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "ip6-localhost",
    "ip6-loopback",
    "0.0.0.0",
    "::",
})
_MAX_FETCH_REDIRECTS = 5


def _safe_path(raw_path: str) -> Path:
    """Resolve a path and ensure it stays within the workspace.

    Raises ValueError if the resolved path escapes the workspace.
    """
    workspace_resolved = _workspace_root()
    candidate = Path(raw_path).expanduser()
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (workspace_resolved / candidate).resolve()
    if not resolved.is_relative_to(workspace_resolved):
        raise ValueError(f"Path is outside the workspace: {raw_path}")
    return resolved


def _is_secret_path(path: Path) -> bool:
    """Return True if path points to a denied secret or sensitive location."""
    parts_lower = [part.lower() for part in path.parts]
    name_lower = path.name.lower()

    if name_lower == ".env" or name_lower.startswith(".env."):
        return True
    if any(part in _SECRET_DIR_PARTS for part in parts_lower):
        return True
    if name_lower in _SECRET_EXACT_FILENAMES:
        return True
    if name_lower.endswith(".json") and ("token" in name_lower or "credentials" in name_lower):
        return True
    if any(name_lower.endswith(suffix) for suffix in _SECRET_SUFFIXES):
        return True
    for i in range(len(parts_lower) - 1):
        pair = (parts_lower[i], parts_lower[i + 1])
        if pair == (".git", "config") or pair == ("library", "messages"):
            return True
    return False


def _allowed_read_roots() -> list[Path]:
    """Return all resolved directory roots that read_file is allowed to access."""
    import config as _cfg
    home_dir = youros_home().resolve()
    roots = [
        _workspace_root(),
        (home_dir / "specs").resolve(),
        (home_dir / "drafts").resolve(),
        (home_dir / "files").resolve(),
        (home_dir / "projects").resolve(),
    ]
    # Same readable roots as the Files page (routers/projects.py
    # _resolve_readable_path): the active repo is readable too.
    try:
        roots.insert(1, Path(_cfg.get_active_repo_path()).resolve())
    except Exception:
        pass
    return roots


def _safe_read_path(raw_path: str) -> Path:
    """Resolve a path for read_file, enforcing allowed roots and secret denylist."""
    import config as _cfg

    stripped = (raw_path or "").strip()
    if stripped.startswith("file://"):
        stripped = stripped[len("file://"):]
    if not stripped:
        raise ValueError("Path cannot be empty")

    workspace_resolved = _workspace_root()
    raw_candidate = Path(stripped).expanduser()
    resolved = (
        raw_candidate.resolve()
        if raw_candidate.is_absolute()
        else (workspace_resolved / raw_candidate).resolve()
    )
    if not raw_candidate.is_absolute() and not resolved.exists():
        # Relative path not in the workspace: try the active repo, like the
        # Files page does.
        try:
            active_root = Path(_cfg.get_active_repo_path()).resolve()
            alt = (active_root / raw_candidate).resolve()
            if alt.is_relative_to(active_root) and alt.exists():
                resolved = alt
        except Exception:
            pass

    if _is_secret_path(raw_candidate) or _is_secret_path(resolved):
        raise ValueError(f"Reading sensitive or secret files is not allowed: {raw_path}")

    for root in _allowed_read_roots():
        if resolved.is_relative_to(root):
            return resolved

    raise ValueError(f"Path is outside the workspace: {raw_path}")


def _is_safe_readonly_arg(arg: str) -> bool:
    """Return False if an argument could point a read-only command at a file
    outside the workspace or at a secret: ~ paths, absolute paths outside the
    workspace, ``..`` escapes, and secret names (also after ``rev:`` in
    ``git show HEAD:.env``)."""
    value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
    if arg.startswith("-") and "=" not in arg:
        return True
    if not value:
        return True
    if value.startswith("~"):
        return False
    path_part = value.split(":", 1)[1] if ":" in value and not value.startswith("/") else value
    if not path_part:
        return True
    if _is_secret_path(Path(path_part)):
        return False
    workspace = _workspace_root()
    candidate = Path(path_part)
    resolved = candidate.resolve() if candidate.is_absolute() else (workspace / candidate).resolve()
    if not resolved.is_relative_to(workspace):
        return False
    if _is_secret_path(resolved):
        return False
    return True


def _is_safe_readonly_command(command: str) -> bool:
    """Return True only for simple, non-chained read-only shell commands."""
    if not command or not command.strip():
        return False
    if any(meta in command for meta in _SHELL_META_TOKENS):
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    if not tokens:
        return False

    exe = tokens[0]
    args = tokens[1:]
    if "/" in exe or "\\" in exe:
        return False

    if exe in _SAFE_READONLY_EXECUTABLES:
        return True

    if exe == "ls":
        for arg in args:
            if not _is_safe_readonly_arg(arg):
                return False
        return True

    if exe == "git":
        if not args or args[0].startswith("-"):
            return False
        if args[0] not in _SAFE_GIT_READONLY_SUBCOMMANDS:
            return False
        for arg in args[1:]:
            if any(arg == flag or arg.startswith(flag + "=") for flag in _UNSAFE_GIT_FLAGS):
                return False
            if not _is_safe_readonly_arg(arg):
                return False
        return True

    return False


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP address is private, loopback, link-local, or otherwise non-public."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        if _is_blocked_ip(ip_obj.ipv4_mapped):
            return True
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return True
    return any(ip_obj in net for net in _SSRF_BLOCKED_NETWORKS)


async def _validate_fetch_url(url: str) -> str:
    """Validate that a URL targets a public HTTP(S) host, blocking SSRF targets."""
    validated, _ip = await _resolve_fetch_target(url)
    return validated


def _pinned_request_parts(url: str, ip: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """Return (url_with_ip, headers, extensions) so the request connects to the
    already-validated IP while TLS and the Host header still use the real name.

    This closes DNS rebinding: the HTTP client never does its own lookup.
    """
    parsed = urlparse(url)
    hostname = parsed.hostname or ""
    ip_host = f"[{ip}]" if ":" in ip else ip
    netloc = ip_host + (f":{parsed.port}" if parsed.port else "")
    pinned = parsed._replace(netloc=netloc).geturl()
    host_header = parsed.netloc.rsplit("@", 1)[-1]
    extensions = {"sni_hostname": hostname} if parsed.scheme == "https" else {}
    return pinned, {"Host": host_header}, extensions


async def _resolve_fetch_target(url: str) -> tuple[str, str]:
    """Validate a URL like _validate_fetch_url and also return the checked IP
    to connect to."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Blocked URL scheme '{parsed.scheme}': only http and https are allowed.")
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("Blocked URL: missing hostname.")
    if hostname in _SSRF_BLOCKED_HOSTNAMES or hostname.endswith(".localhost"):
        raise ValueError(f"Blocked private or loopback host: {hostname}")

    # Direct IP literal check first (covers IPv4, IPv6, and IPv4-mapped IPv6).
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_blocked_ip(ip_literal):
            raise ValueError(f"Blocked private, loopback, or link-local IP address: {hostname}")
        return parsed.geturl(), str(ip_literal)

    # Resolve DNS and ensure every returned IP address is public.
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError(f"Could not resolve hostname: {hostname}")
    pinned_ip = ""
    for info in infos:
        sockaddr = info[4]
        raw_ip = sockaddr[0]
        # Strip IPv6 zone index (e.g. fe80::1%lo0) before parsing.
        clean_ip = raw_ip.split("%", 1)[0]
        resolved_ip = ipaddress.ip_address(clean_ip)
        if _is_blocked_ip(resolved_ip):
            raise ValueError(
                f"Blocked private, loopback, or link-local IP address ({resolved_ip}) for host {hostname}"
            )
        if not pinned_ip:
            pinned_ip = str(resolved_ip)
    return parsed.geturl(), pinned_ip


# ---- Anthropic tool definitions (sent to the API) ----

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "read_file",
        "description": "Read the contents of a file. Returns the file text.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative path to the file.",
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write content to a file. Creates the file if it does not exist, overwrites if it does.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative path to the file.",
                },
                "content": {
                    "type": "string",
                    "description": "The content to write.",
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace a specific piece of text in a file. The old_text must appear exactly once in the file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative path to the file.",
                },
                "old_text": {
                    "type": "string",
                    "description": "The exact text to find and replace.",
                },
                "new_text": {
                    "type": "string",
                    "description": "The replacement text.",
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "run_command",
        "description": (
            "Run a shell command in the workspace directory. Returns stdout and stderr. "
            "Simple read-only commands (such as ls, pwd, echo without shell variables, git status/diff/log) run directly. "
            "All other shell commands need the user's approval: the first call returns a preview and an approval_id, "
            "and the app shows the user an Approve button. Only after the user approves in the app, call again with "
            "the same command and that approval_id. Asking in chat is not approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The shell command to execute.",
                },
                "purpose": {
                    "type": "string",
                    "description": (
                        "What this does for the person, in 3 to 10 plain words, for example "
                        "\"Check the app's version number\". Shown above the command when it needs approval."
                    ),
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": ["command"],
        },
    },
    {
        "name": "list_directory",
        "description": "List files and directories at a given path.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory path. Defaults to workspace root if omitted.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "search_files",
        "description": "Search for a text pattern across files using grep. Returns matching lines with file paths and surrounding context.",
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "The search pattern (regular expression).",
                },
                "path": {
                    "type": "string",
                    "description": "Directory to search in. Defaults to workspace root.",
                },
                "context_lines": {
                    "type": "integer",
                    "description": "Lines of surrounding context to include before and after each match. Default 2.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of output lines to return. Default 100, capped at 200.",
                },
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "list_tasks",
        "description": "List open tasks from the workspace task tracker.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "create_task",
        "description": (
            "Create a new task in the workspace task tracker. "
            "Use this when the user asks to add a task, create a needle, or track a to-do item. "
            "When the user says 'create tasks for all of it', 'break this down into tasks', "
            "or 'turn this into tasks', call this tool once per task rather than just describing them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": (
                        "One sentence, imperative, max 80 chars. "
                        "Never put file paths, blocker IDs, or numbered steps in the title "
                        "(those go in description)."
                    ),
                },
                "description": {
                    "type": "string",
                    "description": (
                        "Structured body following this exact shape:\n"
                        "**Why:** 1-3 sentences: the user problem or constraint this addresses.\n"
                        "**Acceptance:**\n- [ ] checkbox 1\n- [ ] checkbox 2\n"
                        "**Blockers:** comma-separated needle IDs or 'none'\n"
                        "**Notes:** optional free-form: file paths, references, background"
                    ),
                },
                "priority": {
                    "type": "string",
                    "description": "Priority level: P0 (urgent), P1 (high), P2 (normal), or P3 (low).",
                    "enum": ["P0", "P1", "P2", "P3"],
                },
                "labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of label strings to attach to the task.",
                },
            },
            "required": ["title"],
        },
    },
    {
        "name": "create_tasks_from_spec",
        "description": (
            "Break a spec document into individual tasks and create them all at once. "
            "Use this when the user says 'create tasks for all of it', 'break this spec into tasks', "
            "'turn this into tasks', or 'decompose this spec'. "
            "Pass the spec's file path (e.g. 'docs/spec/my-feature.md' or 'docs/draft/my-draft.md'). "
            "Returns the list of created task IDs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "spec_path": {
                    "type": "string",
                    "description": "Path to the spec file under docs/draft/ or docs/spec/ (e.g. 'docs/spec/my-feature.md').",
                },
            },
            "required": ["spec_path"],
        },
    },
    {
        "name": "build_tasks_from_file",
        "description": (
            "Read a plain-language file (like roadmap.md) and turn its "
            "contents into individual tracked tasks. Use this when the "
            "user says 'build tasks from <filename>', 'break <file> into "
            "tasks', or points at a markdown file and asks for a task "
            "list. The file can be a workspace-relative path (e.g. "
            "'roadmap.md') or an absolute path (e.g. "
            "'~/.youros/files/roadmap.md'). Returns the number of tasks "
            "created and their IDs. After this tool runs, the same batch "
            "can be turned into live agents by calling "
            "build_from_recent_tasks."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Path to the file to decompose into tasks.",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "build_from_recent_tasks",
        "description": (
            "Spawn a Builder background agent for every task created by "
            "the most recent build_tasks_from_file call. Use this when "
            "the user says 'build it', 'ship it', 'start building', or "
            "asks to execute the tasks that were just decomposed. Each "
            "agent runs in quick mode so the spawn is fast. Returns the "
            "list of agent names."
        ),
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "close_task",
        "description": "Close (complete) a task by its ID.",
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "The task ID to close.",
                },
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "web_search",
        "description": "Search the web for information. Returns a summary of search results.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "description": "Fetch the content of a web page. Returns the text content.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The URL to fetch.",
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": "git_status",
        "description": "Show the current git status of the workspace (modified files, staged changes, branch info).",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "git_diff",
        "description": "Show the git diff of uncommitted changes in the workspace.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Optional file path to diff. Omit for all changes.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "git_commit",
        "description": "Stage all changes and create a git commit with the given message.",
        "input_schema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "The commit message.",
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": ["message"],
        },
    },
    {
        "name": "check_agents",
        "description": "Check the status of background agents. Shows which agents are running, completed, failed, or stopped.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "get_calendar_events",
        "description": "Get today's events from the user's Google Calendar. Returns a formatted list of today's meetings and events.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "create_calendar_event",
        "description": (
            "Create a new event on the user's Google Calendar. "
            "Use this when the user asks to add something to their calendar, schedule a meeting, or create a reminder. "
            "For all-day events (field trips, birthdays, holidays), set all_day to true and use YYYY-MM-DD for the date. "
            "For timed events, use ISO datetime format like 2026-04-28T09:00:00. "
            "When the user names specific people to invite, include their emails in attendees."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "The event title (e.g. 'Pepper magic show field trip').",
                },
                "start": {
                    "type": "string",
                    "description": "Start date (YYYY-MM-DD for all-day) or datetime (ISO format like 2026-04-28T09:00:00).",
                },
                "end": {
                    "type": "string",
                    "description": "Optional end date or datetime. Defaults to next day for all-day events, or one hour later for timed events.",
                },
                "all_day": {
                    "type": "boolean",
                    "description": "Set to true for all-day events (field trips, birthdays, etc.).",
                },
                "description": {
                    "type": "string",
                    "description": "Optional event description or notes.",
                },
                "location": {
                    "type": "string",
                    "description": "Optional event location.",
                },
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of attendee email addresses. Google Calendar sends each one an invite.",
                },
            },
            "required": ["title", "start"],
        },
    },
    {
        "name": "send_email",
        "description": (
            "Send a new email via the user's connected Gmail account. "
            "Use this when the user asks to send, email, or write to someone. "
            "Needs the user's approval: the first call returns a preview and an approval_id, and the app shows the "
            "user an Approve button. Only after the user approves in the app, call again with the same recipient, "
            "subject, and body plus that approval_id. Asking in chat is not approval. "
            "If the user's Gmail is not connected or send permission is missing, returns an error with instructions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "string",
                    "description": "Recipient email address.",
                },
                "subject": {
                    "type": "string",
                    "description": "Email subject line.",
                },
                "body": {
                    "type": "string",
                    "description": "Plain text email body.",
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": ["to", "subject", "body"],
        },
    },
    {
        "name": "delete_emails",
        "description": (
            "Move Gmail messages to Trash (or permanently delete them). "
            "Use this when the user says 'delete the <X> emails', 'trash the emails from <Y>', "
            "'delete marketing emails', or similar. "
            "Default behavior is Trash, which matches Gmail's own Delete button: the messages "
            "leave the inbox and Gmail auto purges them after 30 days. "
            "First call with a ``query`` to preview matching messages. "
            "Then call with the matched ``ids`` to issue an in-app approval button and ``approval_id``. "
            "Only after the user approves in the app, call again with the same ``ids`` and ``approval_id``. "
            "Set ``permanent: true`` ONLY when the user explicitly asks for a permanent or "
            "forever delete. There is no undo for that path."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Gmail search string (e.g. 'from:amazon marketing', 'subject:newsletter'). "
                        "Provide this on the first call to preview matches."
                    ),
                },
                "ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of Gmail message ids to move to Trash or permanently delete.",
                },
                "permanent": {
                    "type": "boolean",
                    "description": "Set to true only if the user explicitly asked for a forever delete. No undo.",
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "upload_to_drive",
        "description": (
            "Create a text file and upload it to the user's Google Drive (myOS folder). "
            "Use this when the user asks to save something to Drive or create a document."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Name for the file (e.g. 'meeting-notes.txt').",
                },
                "content": {
                    "type": "string",
                    "description": "The text content of the file.",
                },
            },
            "required": ["filename", "content"],
        },
    },
    {
        "name": "spawn_agent",
        "description": "Spawn a background AI agent to work on a task independently. The agent runs in the background and can be monitored on the Agents page. Use this for tasks that take a while or can run in parallel. When writing the agent's prompt, always include instructions to write tests for the work and verify they pass before finishing.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "A short name for the agent (e.g. 'research-api', 'fix-tests').",
                },
                "prompt": {
                    "type": "string",
                    "description": "Detailed instructions for what the agent should do.",
                },
                "model": {
                    "type": "string",
                    "description": "Which model to use: sonnet, opus, or haiku.",
                    "enum": ["sonnet", "opus", "haiku"],
                },
            },
            "required": ["name", "prompt"],
        },
    },
    {
        "name": "chat_schedule_wakeup",
        "description": (
            "Park this chat session and resume it automatically after a specified "
            "number of seconds. Use when you need to wait for something to finish "
            "before continuing (e.g. 'remind me in 5 minutes'). The user sees a "
            "countdown pill in the chat header and can cancel early. The chat "
            "resumes with a message when the timer fires."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "label": {
                    "type": "string",
                    "description": "Short description shown in the pill, e.g. 'Waiting 5 min for build'.",
                },
                "seconds": {
                    "type": "number",
                    "description": "How many seconds to wait before resuming.",
                },
            },
            "required": ["label", "seconds"],
        },
    },
    {
        "name": "chat_monitor",
        "description": (
            "Park this chat session and resume it when a shell command's stdout "
            "contains a given pattern (or when the timeout is reached). Use for "
            "'wake me when the tests pass' or 'ping me when the server is ready'. "
            "Requires the user's in-app approval via approval_id before starting."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "label": {
                    "type": "string",
                    "description": "Short description shown in the pill, e.g. 'Watching test run'.",
                },
                "command": {
                    "type": "string",
                    "description": "Shell command to run (stdout is watched).",
                },
                "pattern": {
                    "type": "string",
                    "description": "Substring to look for in stdout. Resume fires on first match.",
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Max seconds to wait (default 900 = 15 min). Resume fires on timeout too.",
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": ["label", "command", "pattern"],
        },
    },
    {
        "name": "semantic_search",
        "description": (
            "Search the codebase, tasks, decisions, or history by meaning rather than exact text. "
            "Use this when search_files would miss results because the user's words don't literally "
            "appear in the code (e.g. 'how does auth work', 'where is the login flow', "
            "'find where we handle errors'). Falls back gracefully if ostk is unavailable. "
            "Use search_files for exact pattern/regex matches; use semantic_search for concept-level exploration."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Natural language description of what you are looking for.",
                },
                "scope": {
                    "type": "string",
                    "description": (
                        "Where to search. Options: 'code' (default, source files), "
                        "'work' (tasks/needles), 'decisions' (past decisions log), "
                        "'history' (git/audit history), 'transcripts' (past sessions), 'all'."
                    ),
                    "enum": ["code", "work", "decisions", "history", "transcripts", "all"],
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default 20).",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_gmail",
        "description": "Search Gmail messages using Gmail query syntax (e.g. 'from:airline flight confirmation'). Returns sender, subject, and snippet for each match.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Gmail search query."},
                "max_results": {"type": "integer", "description": "Max messages to return (default 10)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_slack",
        "description": "Search Slack messages across connected workspaces. Returns channel, user, and message text.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Slack search query."},
                "count": {"type": "integer", "description": "Max messages to return (default 10)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_jira",
        "description": "Search Jira tickets and Confluence pages. Returns key and summary for each result.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search terms."},
                "limit": {"type": "integer", "description": "Max results (default 8)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_github",
        "description": "List open GitHub issues from the connected repository.",
        "input_schema": {
            "type": "object",
            "properties": {
                "state": {"type": "string", "description": "Issue state: open (default) or closed.", "enum": ["open", "closed"]},
                "per_page": {"type": "integer", "description": "Max issues to return (default 10)."},
            },
            "required": [],
        },
    },
    {
        "name": "search_contacts",
        "description": "Search macOS Contacts by name prefix. Returns name, phone, and email.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Name prefix to search for."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_drive",
        "description": "Search Google Drive files. (Stub -- returns a placeholder until Drive API is wired up.)",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search terms."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "delegate_to_model",
        "description": (
            "Delegate a focused subtask to another AI model (claude, gemini, or codex) and return its output. "
            "Use this when another model is better suited for a specific step. "
            "Unless auto cross-model delegation is enabled in Settings, the first call returns a preview "
            "and an approval_id so the user can approve sending this step to the target model in the app."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Target AI provider to delegate to: claude, gemini, or codex.",
                    "enum": ["claude", "gemini", "codex"],
                },
                "task": {
                    "type": "string",
                    "description": "Clear, self-contained instructions for the subtask to perform.",
                },
                "context": {
                    "type": "string",
                    "description": "Optional background context, file snippets, or constraints for the subtask.",
                },
                "reason": {
                    "type": "string",
                    "description": "Optional short explanation of why this model was chosen for the step.",
                },
                "approval_id": {
                    "type": "string",
                    "description": "The approval_id from the preview, usable once after the user approves it in the app.",
                },
            },
            "required": ["target", "task"],
        },
    },
    {
        "name": "secret_proxy_request",
        "description": (
            "Send an authenticated HTTPS request through a user-configured blind-use secret proxy rule. "
            "The proxy injects the keychain credential on the host side and scrubs any secret material from "
            "the response before returning it. Only allowlisted hosts, path prefixes, and methods succeed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "rule_name": {
                    "type": "string",
                    "description": "Name of the configured secret proxy rule (provide rule_name or rule_id).",
                },
                "rule_id": {
                    "type": "string",
                    "description": "ID of the configured secret proxy rule (provide rule_name or rule_id).",
                },
                "method": {
                    "type": "string",
                    "description": "HTTP method allowed by the rule (GET, POST, PUT, PATCH, or DELETE).",
                    "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"],
                },
                "url": {
                    "type": "string",
                    "description": "Full https:// URL matching the rule's allowed host and path prefix.",
                },
                "headers": {
                    "type": "object",
                    "description": "Optional allowlisted request headers (accept, content-type, user-agent, x-github-api-version, if-none-match).",
                },
                "body": {
                    "type": "string",
                    "description": "Optional request body string for POST, PUT, or PATCH requests.",
                },
            },
            "required": ["method", "url"],
        },
    },
]


# ---- Tool execution ----

async def execute_tool(name: str, input_data: dict[str, Any]) -> str:
    """Execute a tool call and return the result as a string.

    An approved action runs in the project it was approved for, even when a
    different project is open by now.
    """
    from services import tool_approvals

    folder = tool_approvals.approved_folder(str(input_data.get("approval_id") or ""))
    if folder and not Path(folder).is_dir():
        return f"Error: nothing was changed. The project folder this was approved for is gone: {folder}"
    token = _approved_folder.set(Path(folder) if folder else None)
    try:
        return await _execute_tool(name, input_data)
    finally:
        _approved_folder.reset(token)


async def _execute_tool(name: str, input_data: dict[str, Any]) -> str:
    from services.remote_access import remote_tools_allowed

    if not remote_tools_allowed():
        raise PermissionError("Mac tools are disabled for remote chat requests")
    if name in _MUTATING_TOOLS and _is_sealed_or_locked():
        return f"Error: Tool '{name}' is blocked under the current read-only isolation policy."
    try:
        if name == "read_file":
            return await _read_file(input_data["path"])
        elif name == "write_file":
            return await _write_file(
                input_data["path"],
                input_data["content"],
                approval_id=str(input_data.get("approval_id") or ""),
            )
        elif name == "edit_file":
            return await _edit_file(
                input_data["path"],
                input_data["old_text"],
                input_data["new_text"],
                approval_id=str(input_data.get("approval_id") or ""),
            )
        elif name == "run_command":
            return await _run_command(
                input_data["command"],
                approval_id=str(input_data.get("approval_id") or ""),
                purpose=str(input_data.get("purpose") or ""),
            )
        elif name == "list_directory":
            return await _list_directory(input_data.get("path", ""))
        elif name == "search_files":
            return await _search_files(
                input_data["pattern"],
                input_data.get("path", ""),
                context_lines=input_data.get("context_lines", 2),
                max_results=input_data.get("max_results", 100),
            )
        elif name == "list_tasks":
            return await _list_tasks()
        elif name == "create_task":
            return await _create_task(
                input_data["title"],
                priority=input_data.get("priority", "P1"),
                description=input_data.get("description", ""),
                labels=input_data.get("labels"),
            )
        elif name == "create_tasks_from_spec":
            return await _create_tasks_from_spec(input_data["spec_path"])
        elif name == "build_tasks_from_file":
            return await _build_tasks_from_file(input_data["file_path"])
        elif name == "build_from_recent_tasks":
            return await _build_from_recent_tasks()
        elif name == "close_task":
            return await _close_task(input_data["task_id"])
        elif name == "web_search":
            return await _web_search(input_data["query"])
        elif name == "web_fetch":
            return await _web_fetch(input_data["url"])
        elif name == "git_status":
            return await _git_status()
        elif name == "git_diff":
            return await _git_diff(input_data.get("path", ""))
        elif name == "git_commit":
            return await _git_commit(
                input_data["message"],
                approval_id=str(input_data.get("approval_id") or ""),
            )
        elif name == "check_agents":
            return await _check_agents()
        elif name == "get_calendar_events":
            return await _get_calendar_events()
        elif name == "create_calendar_event":
            return await _create_calendar_event(
                title=input_data["title"],
                start=input_data["start"],
                end=input_data.get("end"),
                all_day=input_data.get("all_day", False),
                description=input_data.get("description", ""),
                location=input_data.get("location", ""),
                attendees=input_data.get("attendees"),
            )
        elif name == "send_email":
            return await _send_email(
                to=input_data["to"],
                subject=input_data["subject"],
                body=input_data["body"],
                approval_id=str(input_data.get("approval_id") or ""),
            )
        elif name == "delete_emails":
            return await _delete_emails(
                query=input_data.get("query"),
                ids=input_data.get("ids"),
                confirm=input_data.get("confirm", False),
                permanent=input_data.get("permanent", False),
                approval_id=str(input_data.get("approval_id") or ""),
            )
        elif name == "upload_to_drive":
            return await _upload_to_drive(
                filename=input_data["filename"],
                content=input_data["content"],
            )
        elif name == "spawn_agent":
            return await _spawn_agent(
                input_data["name"],
                input_data["prompt"],
                input_data.get("model", "sonnet"),
            )
        elif name == "chat_schedule_wakeup":
            return await _chat_schedule_wakeup(input_data)
        elif name == "chat_monitor":
            return await _chat_monitor(input_data)
        elif name == "semantic_search":
            return await _semantic_search(
                input_data["query"],
                scope=input_data.get("scope", "code"),
                limit=int(input_data.get("limit", 20)),
            )
        elif name == "search_gmail":
            from services.google_auth import is_authenticated
            from services import gmail as _gmail
            if not is_authenticated():
                return "Gmail is not connected."
            messages = await _gmail.search_messages(
                input_data.get("query", ""), max_results=int(input_data.get("max_results", 10))
            )
            return json.dumps(messages, default=str)
        elif name == "search_slack":
            from services import slack as _slack
            if not _slack.is_connected():
                return "Slack is not connected."
            messages = await _slack.search_messages(
                input_data.get("query", ""), count=int(input_data.get("count", 10))
            )
            return json.dumps(messages, default=str)
        elif name == "search_jira":
            from services import atlassian as _atlassian
            if not _atlassian.is_connected():
                return "Jira / Confluence is not connected."
            results = await _atlassian.search(
                input_data.get("query", ""), limit=int(input_data.get("limit", 8))
            )
            return json.dumps([str(r) for r in results], default=str)
        elif name == "search_github":
            from services import github as _github
            if not _github.is_connected():
                return "GitHub is not connected."
            issues = await _github.list_issues(
                state=input_data.get("state", "open"), per_page=int(input_data.get("per_page", 10))
            )
            return json.dumps(issues, default=str)
        elif name == "search_contacts":
            from services import imessage_contacts as _contacts
            contacts = await asyncio.get_event_loop().run_in_executor(
                None, lambda: _contacts.search_by_prefix(input_data.get("query", ""), limit=8)
            )
            return json.dumps(contacts, default=str)
        elif name == "search_drive":
            return "Drive search not yet implemented."
        elif name == "delegate_to_model":
            return await _delegate_to_model(
                target=str(input_data.get("target") or ""),
                task=str(input_data.get("task") or ""),
                context=str(input_data.get("context") or ""),
                reason=str(input_data.get("reason") or ""),
                approval_id=str(input_data.get("approval_id") or ""),
            )
        elif name == "secret_proxy_request":
            return await _secret_proxy_request(
                rule_name=input_data.get("rule_name"),
                rule_id=input_data.get("rule_id"),
                method=str(input_data.get("method") or "GET"),
                url=str(input_data.get("url") or ""),
                headers=input_data.get("headers"),
                body=input_data.get("body"),
            )
        else:
            return f"Unknown tool: {name}"
    except Exception as e:
        return f"Error: {e}"


async def _read_file(path: str) -> str:
    try:
        safe = _safe_read_path(path)
    except ValueError as e:
        return f"Error: {e}"
    if not safe.exists():
        return f"File not found: {path}"
    if not safe.is_file():
        return f"Not a file: {path}"
    content = safe.read_text(errors="replace")
    # Truncate very large files
    if len(content) > 50_000:
        return content[:50_000] + f"\n\n... (truncated, file is {len(content)} characters)"
    return content


def _safe_write_path(raw_path: str) -> Path:
    """Resolve a write target inside the workspace, refusing .git and secret files."""
    candidate = Path(raw_path).expanduser()
    resolved = _safe_path(raw_path)
    for p in (candidate, resolved):
        if any(part.lower() == ".git" for part in p.parts):
            raise ValueError(f"Writing inside a .git folder is not allowed: {raw_path}")
    if _is_secret_path(candidate) or _is_secret_path(resolved):
        raise ValueError(f"Writing sensitive or secret files is not allowed: {raw_path}")
    return resolved


def _requires_edit_approval() -> bool:
    """Return True when agent_permission_mode is set to ask_before_edits."""
    from services import settings_store as _settings_store_mod

    return _settings_store_mod.get_agent_permission_mode() == "ask_before_edits"


async def _write_file(path: str, content: str, approval_id: str = "") -> str:
    try:
        safe = _safe_write_path(path)
    except ValueError as e:
        return f"Error: {e}"
    if _requires_edit_approval():
        from services import tool_approvals

        write_args = {"path": path, "content": content}
        if not approval_id:
            return _approval_preview(
                "write_file",
                write_args,
                f"writing {len(content)} characters to `{path}`",
                folder=_workspace_root(),
            )
        if not tool_approvals.consume(approval_id, "write_file", write_args):
            return (
                "Error: writing this file was not approved in the app, or the approval expired, was already used, "
                "or was for different file contents. Call write_file without approval_id to ask again."
            )
    before_text = safe.read_text(errors="replace") if safe.exists() else ""
    safe.parent.mkdir(parents=True, exist_ok=True)
    safe.write_text(content)
    try:
        from services.turn_audit_store import record_active_write

        record_active_write(str(safe), before_text, content)
    except Exception:
        pass
    return Worked(f"Wrote {len(content)} characters to {safe}")


async def _edit_file(
    path: str, old_text: str, new_text: str, approval_id: str = ""
) -> str:
    try:
        safe = _safe_write_path(path)
    except ValueError as e:
        return f"Error: {e}"
    if not safe.exists():
        return f"File not found: {path}"
    content = safe.read_text()
    count = content.count(old_text)
    if count == 0:
        return f"old_text not found in {path}"
    if count > 1:
        return f"old_text appears {count} times in {path}. It must appear exactly once."
    if _requires_edit_approval():
        from services import tool_approvals

        edit_args = {"path": path, "old_text": old_text, "new_text": new_text}
        if not approval_id:
            return _approval_preview("edit_file", edit_args, f"editing `{path}`", folder=_workspace_root())
        if not tool_approvals.consume(approval_id, "edit_file", edit_args):
            return (
                "Error: editing this file was not approved in the app, or the approval expired, was already used, "
                "or was for a different edit. Call edit_file without approval_id to ask again."
            )
        content = safe.read_text()
        recheck_count = content.count(old_text)
        if recheck_count == 0:
            return f"old_text not found in {path}"
        if recheck_count > 1:
            return f"old_text appears {recheck_count} times in {path}. It must appear exactly once."
    new_content = content.replace(old_text, new_text, 1)
    safe.write_text(new_content)
    try:
        from services.turn_audit_store import record_active_write

        record_active_write(str(safe), content, new_content)
    except Exception:
        pass
    return Worked(f"Edited {safe}")


def _approval_preview(
    tool: str, args: dict[str, Any], summary: str, *, purpose: str = "", folder: Optional[Path] = None
) -> str:
    """Register a pending action and return the preview text with its approval id.

    ``folder`` is the project the action belongs to. It is shown to the person
    and used when the action runs, whichever project is open by then.
    """
    from services import tool_approvals

    chat_id: str | None = None
    try:
        from services.parked_tasks_store import parked_tasks_store

        ctx_tab = parked_tasks_store.ctx_tab_id()
        if isinstance(ctx_tab, str) and ctx_tab.strip():
            chat_id = ctx_tab.strip()
    except Exception:
        chat_id = None

    approval_id = tool_approvals.request_approval(
        tool, args, chat_id=chat_id, purpose=purpose, folder=str(folder or "")
    )
    where = f"Project folder: {tool_approvals.folder_label(str(folder))}\n" if folder else ""
    return (
        f"Approval required before {summary}\n"
        f"approval_id: {approval_id}\n"
        f"[approval_required tool={tool} approval_id={approval_id}]\n"
        f"{where}"
        "The app is showing the user an Approve button for this exact action. "
        f"Only after the user approves it in the app, call {tool} again with the same arguments "
        f"and approval_id={approval_id}. A yes typed in chat is not approval."
    )


async def _run_command(command: str, approval_id: str = "", purpose: str = "") -> str:
    from services import tool_approvals

    args = {"command": command}
    readonly = _is_safe_readonly_command(command)
    if not readonly:
        if not approval_id:
            return _approval_preview(
                "run_command", args, f"running shell command: `{command}`", purpose=purpose, folder=_command_folder()
            )
        if not tool_approvals.consume(approval_id, "run_command", args):
            return (
                "Error: this command was not approved in the app, or the approval expired, was already used, "
                "or was for a different command. Call run_command without approval_id to ask again."
            )
    spawn: dict[str, Any] = {
        # Nobody can type an answer here. A command that asks a question gets
        # "no answer" at once instead of waiting until it runs out of time.
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "cwd": str(_command_folder()),
        "start_new_session": os.name == "posix",
    }
    if readonly:
        # Read-only commands never go through a shell: no expansion of ~,
        # globs, or variables, and nothing can be chained.
        proc = await asyncio.create_subprocess_exec(*shlex.split(command), **spawn)
        return await _finish_command(proc, COMMAND_TIMEOUT)
    bash = shutil.which("bash") if os.name == "posix" else None
    if bash:
        one_pipe = "1" if _ends_in_its_only_pipe(command) else "0"
        proc = await asyncio.create_subprocess_exec(
            bash, "-o", "pipefail", "-c", command + _PIPE_CHECK, **spawn,
            env={**os.environ, "YOUROS_ONE_PIPE": one_pipe},
        )
    else:
        proc = await asyncio.create_subprocess_shell(command, **spawn)
    return await _finish_command(proc, APPROVED_COMMAND_TIMEOUT)


async def _list_directory(path: str) -> str:
    if path:
        safe = _safe_path(path)
    else:
        safe = _command_folder()
    if not safe.exists():
        return f"Directory not found: {path}"
    if not safe.is_dir():
        return f"Not a directory: {path}"
    entries = sorted(safe.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    lines = []
    for entry in entries[:200]:
        prefix = "d " if entry.is_dir() else "f "
        lines.append(f"{prefix}{entry.name}")
    if len(entries) > 200:
        lines.append(f"... and {len(entries) - 200} more")
    return "\n".join(lines) if lines else "(empty directory)"


async def _search_files(
    pattern: str, path: str, context_lines: int = 2, max_results: int = 100
) -> str:
    if path:
        safe = _safe_path(path)
    else:
        safe = _command_folder()
    limit = min(max(1, max_results), 200)
    try:
        grep_args = [
            "grep", "-rn",
            "--include=*.py", "--include=*.ts", "--include=*.tsx",
            "--include=*.js", "--include=*.json", "--include=*.md", "--include=*.toml",
            "--include=*.yaml", "--include=*.yml", "--include=*.html", "--include=*.css",
            "--exclude-dir=.venv", "--exclude-dir=node_modules",
            "--exclude-dir=.git", "--exclude-dir=dist", "--exclude-dir=.vite",
            "-I",  # skip binary files
        ]
        if context_lines > 0:
            grep_args.append(f"-C{context_lines}")
        grep_args += [pattern, str(safe)]
        proc = await asyncio.create_subprocess_exec(
            *grep_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=COMMAND_TIMEOUT)
        result = stdout.decode(errors="replace")
        if not result:
            return f"No matches found for: {pattern}"
        lines = result.splitlines()
        if len(lines) > limit:
            result = "\n".join(lines[:limit]) + f"\n... ({len(lines)} total lines)"
        return result
    except asyncio.TimeoutError:
        return f"Search timed out after {COMMAND_TIMEOUT} seconds"


async def _semantic_search(query: str, scope: str = "code", limit: int = 20) -> str:
    """Search by meaning via the ostk MCP search tool (mode=semantic).

    Falls back to a plain grep-style search if ostk is unavailable so
    the chat agent always gets some result.
    """
    try:
        from services.ostk_socket import call_tool, OstkSocketError
        raw = await call_tool(
            "search",
            {"query": query, "mode": "semantic", "scope": scope, "limit": limit},
            timeout=10.0,
        )
        return raw or f"No semantic search results for: {query}"
    except Exception:
        # ostk unavailable, fall back to literal grep so the tool still works.
        return await _search_files(query, str(_workspace_root()))


async def _list_tasks() -> str:
    tasks = await ostk.list_tasks(status="open")
    if not tasks:
        return "No open tasks."
    lines = []
    for t in tasks:
        lines.append(f"{t.get('id')} [{t.get('priority')}] {t.get('title')}")
    return "\n".join(lines)


def _norm_title(s: str) -> str:
    import re as _re
    return _re.sub(r"\s+", " ", (s or "").strip().lower())


async def _create_task(
    title: str,
    priority: str = "P1",
    description: str = "",
    labels: Optional[list[str]] = None,
) -> str:
    # Deduplicate: if an open task with the same normalised title already exists,
    # return it instead of creating a duplicate. This prevents the chat model from
    # filing two identical needles on a single saa turn (→1123).
    try:
        existing = await ostk.list_tasks(status="open")
        key = _norm_title(title)
        for task in existing:
            if _norm_title(task.get("title") or "") == key:
                tid = task.get("id") or ""
                return f"Task already exists: {tid}: {task.get('title', title)}"
    except Exception:
        pass  # dedup is best-effort; never block creation on a list failure

    result = await ostk.add_task(title, priority)
    # Fire-and-forget auto label suggestion. Never blocks task creation.
    # Imported lazily to avoid a circular import via chat_providers.
    from services.task_labeling import extract_task_id, schedule_auto_labels
    new_id = extract_task_id(result)
    schedule_auto_labels(new_id, title, description or "")
    return result


async def _create_tasks_from_spec(spec_path: str) -> str:
    """Break a spec document into tasks via the /api/specs/decompose endpoint.

    Returns a summary of the created task IDs on success, or an actionable
    error message if the spec path is invalid or the decompose call fails.
    """
    # Validate that the path is under docs/draft/ or docs/spec/ before
    # hitting the network so the error message is more informative.
    from services.ostk import USER_SPECS_DIR
    from services.youros_paths import specs_dir
    p = PurePosixPath(spec_path)
    if ".." in p.parts:
        return "Cannot decompose spec: path traversal not allowed."

    # Expand ~ for absolute path check using Path.resolve().is_relative_to(...)
    abs_path = Path(os.path.expanduser(spec_path))
    allowed_spec_roots = (
        Path(USER_SPECS_DIR).expanduser().resolve(),
        specs_dir().resolve(),
    )
    is_user_local = abs_path.is_absolute() and any(
        abs_path.resolve().is_relative_to(root) for root in allowed_spec_roots
    )

    if not (str(p).startswith("docs/draft/") or str(p).startswith("docs/spec/") or is_user_local):
        return (
            f"Cannot decompose spec: path must be under docs/draft/, docs/spec/, or ~/.youros/specs/. "
            f"Got: {spec_path}"
        )
    try:
        from config import get_local_api_base_url

        async with httpx.AsyncClient(verify=False, timeout=30) as client:
            resp = await client.post(
                f"{get_local_api_base_url()}/api/specs/decompose",
                json={"path": spec_path},
            )
            if resp.status_code != 200:
                try:
                    detail = resp.json().get("detail", resp.text)
                except Exception:
                    detail = resp.text
                return (
                    f"Could not decompose spec (HTTP {resp.status_code}): {detail}. "
                    "Make sure the spec file exists and has a title."
                )
            data = resp.json()
            task_ids = data.get("task_ids", [])
            raw_result = data.get("result", "")
            if not task_ids:
                return (
                    f"Spec decomposed but no tasks were created. "
                    f"ostk output: {raw_result}"
                )
            id_list = ", ".join(str(t) for t in task_ids)
            return f"Created {len(task_ids)} task(s) from spec: {id_list}"
    except Exception as e:
        return (
            f"Could not decompose spec: {e}. "
            "The backend may be restarting. Wait a few seconds and try again."
        )


# Path where the most recent "build tasks from <file>" batch is recorded.
# Used by build_from_recent_tasks to find the right set of tasks to
# hand to Builder agents. Kept in ~/.youros so a repo checkout wipe does
# not lose pending batches mid-demo.
_LAST_BATCH_PATH = youros_home() / "last_task_batch.json"


def _save_last_task_batch(file_path: str, task_ids: list[str]) -> None:
    """Persist the most recent decomposition batch to disk.

    Writing is best-effort: a failure logs nothing and returns silently
    so the tool still reports success to the chat. The build_from_recent
    tool falls back to "no recent batch" messaging when the file is
    missing.
    """
    try:
        _LAST_BATCH_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "file_path": file_path,
            "task_ids": list(task_ids),
            "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        }
        _LAST_BATCH_PATH.write_text(json.dumps(payload, indent=2))
    except Exception:
        pass


def _load_last_task_batch() -> Optional[dict[str, Any]]:
    """Return the most recent batch record or None if no batch exists."""
    try:
        if not _LAST_BATCH_PATH.exists():
            return None
        return json.loads(_LAST_BATCH_PATH.read_text())
    except Exception:
        return None


def _resolve_tasks_file(raw: str) -> Optional[Path]:
    """Resolve a user-supplied file path to a safe readable Path, or None.

    Enforces _safe_read_path and _is_secret_path on every candidate so
    build_tasks_from_file can never read outside allowed roots or touch secrets.
    """
    if not raw or not raw.strip():
        return None
    stripped = raw.strip()
    if stripped.startswith("file://"):
        stripped = stripped[len("file://"):]
    if not stripped:
        return None

    raw_expanded = Path(stripped).expanduser()
    if _is_secret_path(raw_expanded):
        return None

    # 1. Absolute or tilde paths must pass _safe_read_path.
    if stripped.startswith("/") or stripped.startswith("~"):
        try:
            safe_direct = _safe_read_path(stripped)
        except ValueError:
            return None
        if safe_direct.exists() and safe_direct.is_file() and not _is_secret_path(safe_direct):
            return safe_direct
        return None

    # 2. Bare filename in ~/.youros/files (e.g. "roadmap.md"), rejecting "..".
    if ".." not in Path(stripped).parts:
        filename_only = stripped.split("/")[-1]
        if filename_only:
            files_candidate = youros_home() / "files" / filename_only
            if not _is_secret_path(files_candidate):
                try:
                    safe_files = _safe_read_path(str(files_candidate))
                    if safe_files.exists() and safe_files.is_file() and not _is_secret_path(safe_files):
                        return safe_files
                except ValueError:
                    pass

    # 3. Workspace-relative fallback through _safe_read_path.
    try:
        safe_ws = _safe_read_path(stripped)
        if safe_ws.exists() and safe_ws.is_file() and not _is_secret_path(safe_ws):
            return safe_ws
    except ValueError:
        return None
    return None


async def _build_tasks_from_file(file_path: str) -> str:
    """Read a markdown file and break it into tracked tasks.

    Strategy: ask the model to split the document into one bullet per
    task, then create each as a standalone ostk task. This avoids the
    docs/spec/ path constraint of create_tasks_from_spec so files like
    ~/.youros/files/roadmap.md work directly.

    Returns a plain-language summary with the count and IDs. The same
    IDs are stashed in ~/.youros/last_task_batch.json so
    build_from_recent_tasks can pick them up on the next turn.
    """
    resolved = _resolve_tasks_file(file_path)
    if resolved is None:
        return (
            f"Could not find a file at '{file_path}'. Try an absolute "
            "path or drop the file into ~/.youros/files/ and reference it "
            "by name."
        )

    try:
        text = resolved.read_text(errors="replace")
    except OSError as exc:
        return f"Could not read {resolved}: {exc}"
    if not text.strip():
        return f"{resolved.name} is empty, nothing to break into tasks."

    # Truncate very large files so the extraction call stays cheap.
    if len(text) > 30_000:
        text = text[:30_000] + "\n... (truncated)"

    # Ask Claude to produce a JSON list of task titles. Falls back to
    # a simple line-based parse if the API call fails so the demo
    # still produces tasks.
    titles: list[str] = []
    try:
        from services.ai_backend import get_ai_client
        client = await get_ai_client()
        if client is not None:
            prompt = (
                "You are a PM turning a plan into concrete trackable "
                "tasks. Read the document and output ONLY a JSON array "
                "of short task titles. Each title should be one action "
                "(e.g. 'Build onboarding wizard'). No numbering, no "
                "preamble, no markdown fences. Aim for 5 to 15 titles "
                "depending on document size.\n\n"
                f"Document:\n{text}"
            )
            resp = await client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=1500,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = ""
            for block in resp.content:
                if getattr(block, "type", "") == "text":
                    raw = block.text.strip()
                    break
            # Trim fences if the model added them despite instructions.
            if raw.startswith("```"):
                raw = raw.strip("`")
                # Drop leading language tag like "json\n"
                if "\n" in raw:
                    raw = raw.split("\n", 1)[1]
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    titles = [str(t).strip() for t in parsed if str(t).strip()]
            except Exception:
                pass
    except Exception:
        pass

    # Fallback: pull bullet/numbered lines as tasks.
    if not titles:
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            # Strip bullet markers and numbering.
            for marker in ("- ", "* ", "• "):
                if stripped.startswith(marker):
                    stripped = stripped[len(marker):].strip()
                    break
            # Strip "1. ", "2. ", etc.
            import re as _re
            stripped = _re.sub(r"^\d+[\.)]\s+", "", stripped)
            # Skip headings, front matter, and code fences.
            if not stripped or stripped.startswith("#") or stripped.startswith("```") or stripped.startswith("---"):
                continue
            if len(stripped) < 5 or len(stripped) > 200:
                continue
            titles.append(stripped)
            if len(titles) >= 15:
                break

    # Run every extracted title through the same sanitizer the tasks
    # router uses so trailing machine IDs, UUIDs, and pure-test
    # patterns never leak into the user-facing list even when they
    # were baked into the source markdown.
    from routers.tasks import _sanitize_task_title, _reject_bad_title
    cleaned_titles: list[str] = []
    for raw in titles:
        sanitized = _sanitize_task_title(raw)
        if _reject_bad_title(sanitized):
            continue
        cleaned_titles.append(sanitized)
    titles = cleaned_titles

    if not titles:
        return f"Could not extract any tasks from {resolved.name}."

    # Idempotency: load current open tasks once and skip any title the
    # user already has. Paired with the recent-delete tombstone cache so
    # a spec-build retry loop (smoke test, Builder re-run, workflow
    # step) cannot create duplicates OR resurrect tasks the user just
    # deleted. Matches on normalized title so casing and whitespace do
    # not defeat the guard.
    from services import recent_deletes

    def _norm(s: str) -> str:
        import re as _re
        return _re.sub(r"\s+", " ", (s or "").strip().lower())

    existing_titles: set[str] = set()
    existing_id_by_title: dict[str, str] = {}
    try:
        current = await ostk.list_tasks(status="open")
        for t in current:
            key = _norm(t.get("title") or "")
            if key:
                existing_titles.add(key)
                existing_id_by_title.setdefault(key, str(t.get("id") or ""))
    except Exception:
        pass

    created_ids: list[str] = []
    reused_ids: list[str] = []
    skipped_deleted: list[str] = []
    for title in titles:
        key = _norm(title)
        # Skip titles the user just deleted. This closes the race
        # where a smoke loop reads the same roadmap.md right after
        # the user wiped the tasks from the UI.
        if recent_deletes.is_recent(title):
            skipped_deleted.append(title)
            continue
        # Reuse an existing open task with the same title. Same file,
        # same headings, same tasks: we do not duplicate.
        if key in existing_titles:
            tid = existing_id_by_title.get(key)
            if tid:
                reused_ids.append(tid)
            continue
        try:
            result = await ostk.add_task(title, "P1")
            # ostk output format: "Added task →NNN: <title>" or similar.
            from services.task_labeling import extract_task_id, schedule_auto_labels
            tid = extract_task_id(result)
            # If ostk just handed us back a task ID the user recently
            # deleted (for example because issues.jsonl got rewritten
            # from a backup or an older counter value got restored),
            # roll the create back so we never resurrect a deleted id.
            if tid and recent_deletes.is_id_recent(tid):
                try:
                    await ostk.delete_task(tid)
                except Exception:
                    pass
                skipped_deleted.append(title)
                continue
            if tid:
                created_ids.append(tid)
                existing_titles.add(key)
                existing_id_by_title[key] = tid
                schedule_auto_labels(tid, title, "")
        except Exception:
            continue

    # Store both newly-created and reused IDs so "build it" covers the
    # full set of tasks from this file, not just the fresh ones.
    batch_ids = created_ids + reused_ids
    _save_last_task_batch(str(resolved), batch_ids)

    parts: list[str] = []
    if created_ids:
        parts.append(f"Created {len(created_ids)} tasks ({', '.join(created_ids)})")
    if reused_ids:
        parts.append(f"reused {len(reused_ids)} existing ({', '.join(reused_ids)})")
    if skipped_deleted:
        parts.append(f"skipped {len(skipped_deleted)} recently deleted")
    if not parts:
        return f"No tasks created from {resolved.name} (all titles were either duplicates or recently deleted)."
    summary = "; ".join(parts)
    return (
        f"{summary} from {resolved.name}. "
        "Say 'build it' to spawn a Builder agent for each one."
    )


async def _build_from_recent_tasks() -> str:
    """Spawn a Builder agent for every task in the last decomposition batch.

    Uses the same Builder template that the spec Build flow uses so
    quick-mode kicks in. Each agent is named ``build-<task_id>``.
    Returns a plain summary with the count and agent names.
    """
    batch = _load_last_task_batch()
    if not batch:
        return (
            "No recent task batch to build. Say 'build tasks from "
            "<filename>' first, then 'build it' to execute them."
        )

    task_ids = list(batch.get("task_ids") or [])
    if not task_ids:
        return (
            "The most recent batch has no task IDs. Re-run 'build tasks "
            "from <filename>' to create tasks, then try 'build it' again."
        )

    # Pull current task titles so each agent gets a real instruction.
    try:
        tasks = await ostk.list_tasks()
    except Exception:
        tasks = []
    title_by_id: dict[str, str] = {}
    for t in tasks:
        tid = str(t.get("id", "")).lstrip("\u2192")
        if tid:
            title_by_id[tid] = t.get("title", "") or ""

    spawned: list[str] = []
    failures: list[str] = []

    import httpx
    from config import get_local_api_base_url

    api_base = get_local_api_base_url()
    async with httpx.AsyncClient(verify=False, timeout=10) as client:
        for raw_id in task_ids:
            tid_stripped = str(raw_id).lstrip("\u2192")
            title = title_by_id.get(tid_stripped) or str(raw_id)
            agent_name = f"build-{tid_stripped}".lower().replace(" ", "-")
            # Reuse the Builder template so it inherits quick_mode and
            # the close-task instruction pattern.
            prompt = (
                f"Build task {raw_id}: {title}. When the work is done, "
                f"close the task via "
                f"curl -sSk --connect-timeout 3 -m 5 -X POST "
                f"{api_base}/api/tasks/{tid_stripped}/close"
            )
            try:
                resp = await client.post(
                    f"{api_base}/api/agents/spawn",
                    json={
                        "name": agent_name,
                        "prompt": prompt,
                        "model": "sonnet",
                        "budget": 2.0,
                        "template": "builder",
                        "source": "chat-build-it",
                        # Include the task title so the Agents page shows
                        # what each build-<id> agent is actually working on
                        # instead of the opaque internal name. The UI's
                        # agentTitleParts helper uses this as the primary
                        # row label.
                        "task": (
                            f"Build task {raw_id}: {title}"
                            if title and title != str(raw_id)
                            else f"Build task {raw_id}"
                        ),
                    },
                )
                if resp.status_code == 200:
                    spawned.append(agent_name)
                else:
                    try:
                        detail = resp.json().get("detail", resp.text)
                    except Exception:
                        detail = resp.text
                    failures.append(f"{agent_name}: {detail}")
            except Exception as exc:
                failures.append(f"{agent_name}: {exc}")

    if not spawned:
        return (
            f"Could not spawn any Builder agents. {'; '.join(failures)}"
            if failures else "No agents were spawned."
        )

    msg = f"Started {len(spawned)} Builder agents: {', '.join(spawned)}."
    if failures:
        msg += f" {len(failures)} failed: {'; '.join(failures)}"
    msg += " Watch progress on the Agents page."
    return msg


async def _close_task(task_id: str) -> str:
    result = await ostk.close_task(task_id)
    return result


async def _web_search(query: str) -> str:
    """Search the web using DuckDuckGo HTML (no API key needed)."""
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
            resp = await client.get(
                "https://html.duckduckgo.com/html/",
                params={"q": query},
                headers={"User-Agent": "Mozilla/5.0"},
            )
            # Extract result snippets from the HTML
            text = resp.text
            results = []
            # Parse result blocks
            import re
            for match in re.finditer(r'class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</span>', text, re.DOTALL):
                url = match.group(1)
                title = re.sub(r'<[^>]+>', '', match.group(2)).strip()
                snippet = re.sub(r'<[^>]+>', '', match.group(3)).strip()
                if title:
                    results.append(f"**{title}**\n{url}\n{snippet}")
                if len(results) >= 5:
                    break
            if not results:
                return f"No results found for: {query}"
            return "\n\n".join(results)
    except Exception as e:
        return f"Search failed: {e}"


async def _web_fetch(url: str) -> str:
    """Fetch a public web page and return its text content, blocking SSRF targets."""
    try:
        current_url, current_ip = await _resolve_fetch_target(url)
    except ValueError as e:
        return f"Fetch blocked: {e}"
    except Exception as e:
        return f"Fetch failed: {e}"

    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=15) as client:
            resp = None
            for _ in range(_MAX_FETCH_REDIRECTS + 1):
                pinned_url, pin_headers, pin_ext = _pinned_request_parts(current_url, current_ip)
                resp = await client.get(
                    pinned_url,
                    headers={"User-Agent": "Mozilla/5.0", **pin_headers},
                    extensions=pin_ext,
                )
                is_redirect = getattr(resp, "is_redirect", False) or resp.status_code in (301, 302, 303, 307, 308)
                location = resp.headers.get("location") if is_redirect else None
                if location:
                    next_url = urljoin(current_url, location)
                    try:
                        current_url, current_ip = await _resolve_fetch_target(next_url)
                    except ValueError as e:
                        return f"Fetch blocked on redirect: {e}"
                    continue
                break
            else:
                return f"Fetch failed: too many redirects (limit {_MAX_FETCH_REDIRECTS})."

            import re
            # Strip HTML tags for a text-only view
            text = re.sub(r'<script[^>]*>.*?</script>', '', resp.text, flags=re.DOTALL)
            text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL)
            text = re.sub(r'<[^>]+>', ' ', text)
            text = re.sub(r'\s+', ' ', text).strip()
            if len(text) > 20_000:
                text = text[:20_000] + "\n... (truncated)"
            return text if text else "Page returned no text content."
    except Exception as e:
        return f"Fetch failed: {e}"


async def _git_status() -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "status", "--short", "--branch",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=str(_command_folder()),
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        return stdout.decode().strip() or "Working tree clean."
    except Exception as e:
        return f"Git status failed: {e}"


async def _git_diff(path: str) -> str:
    try:
        cmd = ["git", "diff"]
        if path:
            cmd.append(path)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=str(_command_folder()),
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        result = stdout.decode().strip()
        if not result:
            return "No uncommitted changes."
        if len(result) > 30_000:
            result = result[:30_000] + "\n... (diff truncated)"
        return result
    except Exception as e:
        return f"Git diff failed: {e}"


async def _git_commit(message: str, approval_id: str = "") -> str:
    if _requires_edit_approval():
        from services import tool_approvals

        commit_args = {"message": message}
        if not approval_id:
            return _approval_preview(
                "git_commit",
                commit_args,
                f"creating git commit: `{message}`",
                folder=_command_folder(),
            )
        if not tool_approvals.consume(approval_id, "git_commit", commit_args):
            return (
                "Error: this git commit was not approved in the app, or the approval expired, was already used, "
                "or was for a different commit message. Call git_commit without approval_id to ask again."
            )
    return await _commit_everything(message)


async def _git(*args: str, timeout: float) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=str(_command_folder()), start_new_session=os.name == "posix",
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await _stop_command(proc)
        raise
    return proc.returncode or 0, out.decode(errors="replace").strip(), err.decode(errors="replace").strip()


def _as_git_saves(message: str) -> str:
    """Git trims line ends and squeezes empty lines when it saves a message."""
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in message.splitlines())).strip()


async def _commit_with(message: str, files: str, since: str) -> str:
    """The commit of exactly these files with this message, made after ``since``.

    Several agents can commit to one project, even with the same words, so
    neither a changed history nor the message alone says whose commit it was.
    """
    span = f"{since}..HEAD" if since else "HEAD"
    code, out, _ = await _git("log", span, "--format=%H%x00%T%x00%B%x01", timeout=10)
    if code != 0:
        raise RuntimeError("could not read the history")
    for entry in out.split("\x01"):
        sha, tree, text = (entry.strip().split("\x00", 2) + ["", ""])[:3]
        if tree == files and _as_git_saves(text) == _as_git_saves(message):
            return sha
    return ""


async def _commit_everything(message: str) -> str:
    """Commit, and say what git really did.

    A project's own checks run around a commit and can take minutes. When that
    is stopped, or takes too long, the commit may or may not exist, so look.
    """
    async def head() -> str:
        code, sha, _ = await _git("rev-parse", "--verify", "-q", "HEAD", timeout=10)
        return sha if code == 0 else ""

    try:
        code, _, err = await _git("add", "-A", timeout=COMMAND_TIMEOUT)
        if code != 0:
            return f"Commit failed: {err}"
        before = await head()
        tree_code, tree_out, _ = await _git("write-tree", timeout=COMMAND_TIMEOUT)
        files = tree_out if tree_code == 0 else ""
    except asyncio.TimeoutError:
        return "Commit failed: git took too long to look at the changes. Nothing was committed."
    except Exception as e:
        return f"Git commit failed: {e}"
    try:
        code, out, err = await _git("commit", "-m", message, timeout=_COMMIT_TIMEOUT)
    except (asyncio.TimeoutError, asyncio.CancelledError) as why:
        stopped = isinstance(why, asyncio.CancelledError)
        unsure = "Could not confirm whether the commit was made. Look at the project's history before trying again."
        try:
            after = await head()
            mine = await _commit_with(message, files, before) if files and after != before else ""
        except Exception:
            after, mine = "unknown", ""
        if mine:
            if stopped:
                await _then_stop(f"The commit was made before you stopped: {message}")
            return Worked(f"[{mine[:8]}] {message}\nThe commit was made. What the project runs after a commit was stopped.")
        if after != before:
            # Something else changed the history meanwhile, such as another agent.
            if stopped:
                await _then_stop(unsure)
            return unsure
        if stopped:
            raise
        return f"Commit failed: the project's checks ran longer than {_COMMIT_TIMEOUT // 60} minutes. Nothing was committed."
    except Exception as e:
        return f"Git commit failed: {e}"
    if code != 0:
        return f"Commit failed: {err or (out.splitlines() or [''])[-1]}"
    return Worked(out)


async def _check_agents() -> str:
    """Check agent status via the API endpoint with retry on transient errors.

    Bug 3 fix: retries twice (100 ms then 300 ms back-off) so a server
    reload window or TLS handshake reset does not surface as a user-visible
    failure.
    """
    _RETRY_DELAYS = [0.1, 0.3]
    last_exc: Optional[Exception] = None
    for attempt, delay in enumerate([-1] + _RETRY_DELAYS):
        if delay >= 0:
            await asyncio.sleep(delay)
        try:
            import httpx
            from config import get_local_api_base_url

            async with httpx.AsyncClient(verify=False) as client:
                resp = await client.get(
                    f"{get_local_api_base_url()}/api/agents",
                    timeout=5,
                )
                data = resp.json()

            agents = data.get("agents", [])
            if not agents:
                return "No agents have been spawned yet."

            lines = []
            for a in agents:
                name = a.get("name", "unknown")
                status = a.get("status", "unknown").upper()
                model = a.get("model", "")
                source = a.get("source", "")
                lines.append(f"{name}: {status} (model: {model}, source: {source})")

            active = data.get("active", [])
            if active:
                lines.append(f"\nCurrently running: {', '.join(active)}")
            else:
                lines.append("\nNo agents currently running.")

            return "\n".join(lines)
        except Exception as e:
            last_exc = e
            continue

    return (
        f"Could not reach the agents service after {len(_RETRY_DELAYS) + 1} tries: {last_exc}. "
        "The backend may be restarting. Wait a few seconds and try again."
    )


async def _get_calendar_events() -> str:
    """Return today's calendar events as formatted text."""
    try:
        from services.google_auth import is_authenticated
        if not is_authenticated():
            return "Google Calendar is not connected. Connect your Google account in the Drive settings."
        from services import calendar as cal_service
        events = await cal_service.get_today_events()
        if not events:
            return "No events on your calendar today."
        lines = []
        for ev in events:
            title = ev.get("summary", "Untitled")
            start = ev.get("start", {})
            end = ev.get("end", {})
            start_val = start.get("dateTime") or start.get("date") or ""
            end_val = end.get("dateTime") or end.get("date") or ""
            location = ev.get("location", "")
            meet_link = ev.get("hangoutLink", "")

            def _fmt(dt_str: str) -> str:
                if not dt_str:
                    return ""
                try:
                    from datetime import datetime
                    dt = datetime.fromisoformat(dt_str)
                    return dt.strftime("%-I:%M%p").lower()
                except Exception:
                    return dt_str[:5]

            time_str = ""
            if start_val and end_val:
                time_str = f"{_fmt(start_val)}-{_fmt(end_val)}"
            elif start_val:
                time_str = _fmt(start_val)

            line = f"- {time_str}: {title}" if time_str else f"- {title}"
            if location:
                line += f" (at {location})"
            if meet_link:
                line += f" [Meet: {meet_link}]"
            lines.append(line)
        return "Today's calendar events:\n" + "\n".join(lines)
    except Exception as exc:
        return f"Could not load calendar events: {exc}"


async def _create_calendar_event(
    title: str,
    start: str,
    end: Optional[str] = None,
    all_day: bool = False,
    description: str = "",
    location: str = "",
    attendees: list | None = None,
) -> str:
    """Create a Google Calendar event via the calendar service."""
    try:
        from services.google_auth import is_authenticated
        if not is_authenticated():
            return (
                "Google Calendar is not connected. "
                "Connect your Google account in Settings to add events."
            )
        from services import calendar as cal_service
        event = await cal_service.create_event(
            summary=title,
            start=start,
            end=end,
            all_day=all_day,
            description=description,
            location=location,
            attendees=attendees or [],
        )
        summary = event.get("summary", title)
        link = event.get("htmlLink", "")
        start_info = event.get("start", {})
        start_display = start_info.get("dateTime") or start_info.get("date") or start
        result = f"Created calendar event: {summary} on {start_display}"
        if link:
            result += f"\nLink: {link}"
        return result
    except Exception as exc:
        msg = str(exc).lower()
        if "insufficientpermissions" in msg or "insufficient authentication scopes" in msg:
            return (
                "Calendar write access has not been granted. "
                "Reconnect your Google account in Settings to allow creating events."
            )
        return f"Could not create the calendar event: {exc}"


async def _see_through(work: Awaitable[Any]) -> tuple[Any, Optional[Exception], bool]:
    """Finish something that cannot be taken back once it started.

    Stop only ends the waiting. The email would still go out, and the person
    would be told it was stopped and send it again. So wait for what really
    happened: the result, the error if it failed, and whether Stop was pressed
    meanwhile. A failure must not hide the Stop, or the next step would start.
    """
    task = asyncio.ensure_future(work)
    stopped = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            stopped = True
        except Exception:
            break
    error = task.exception()
    if error is not None and not isinstance(error, Exception):
        raise error
    return (None if error else task.result()), error, stopped


async def _then_stop(said: str) -> None:
    """Let a Stop that had to wait take effect now.

    Seeing something through swallows the Stop. An approved action on its own
    just reports what happened. Inside a chat reply there is more to come, so
    say what was done, where the person will see it, and stop the reply.
    """
    from services import tool_approvals

    if tool_approvals.runs_by_itself():
        return
    screen = current_ws.get()
    if screen is not None:
        try:
            await screen.send_json({"type": "token", "data": f"\n\n{said}"})
        except Exception:
            pass
    raise asyncio.CancelledError


def _surely_not_sent(exc: Exception) -> bool:
    """True when Gmail said no, or was never reached. A broken connection proves nothing."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    return (status is not None and int(status) < 500) or isinstance(exc, (ConnectionRefusedError, socket.gaierror)) or (
        type(exc).__name__ in ("ServerNotFoundError", "RefreshError")
    )


async def _send_email(to: str, subject: str, body: str, approval_id: str = "") -> str:
    """Preview or send a new email via the user's connected Gmail account."""
    try:
        from services.google_auth import is_authenticated, get_email
        if not is_authenticated():
            return (
                "Gmail is not connected. "
                "Connect your Google account in Settings to send emails."
            )

        from services.gmail_reply import has_send_scope, _build_gmail_service
        if not has_send_scope():
            return (
                "Gmail send access has not been granted. "
                "Reconnect your Google account in Settings to enable sending emails."
            )

        from services import tool_approvals

        email_args = {"to": to, "subject": subject, "body": body}
        if not approval_id:
            preview_body = body if len(body) <= 500 else body[:500] + "... (truncated)"
            return _approval_preview(
                "send_email",
                email_args,
                f"sending email:\nTo: {to}\nSubject: {subject}\nBody:\n{preview_body}\n",
            )
        if not tool_approvals.consume(approval_id, "send_email", email_args):
            return (
                "Error: this email was not approved in the app, or the approval expired, was already used, "
                "or was for a different draft. Call send_email without approval_id to ask again."
            )

        import base64
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["To"] = to
        msg["Subject"] = subject
        from_addr = get_email() or ""
        if from_addr:
            msg["From"] = from_addr
        msg.set_content(body)

        raw = base64.urlsafe_b64encode(bytes(msg)).decode("ascii")

        service = _build_gmail_service()

        def _send_sync():
            return (
                service.users()
                .messages()
                .send(userId="me", body={"raw": raw})
                .execute()
            )

        _, error, stopped = await _see_through(asyncio.get_running_loop().run_in_executor(None, _send_sync))
        said = f"The email to {to} was sent before you stopped."
        if error is not None:
            if _surely_not_sent(error):
                if stopped:
                    await _then_stop(f"The email to {to} was not sent.")
                raise error
            said = (
                f"Could not confirm whether the email to {to} was sent. "
                "Look in your Sent folder before sending it again."
            )
        if stopped:
            await _then_stop(said)
        if error is not None:
            return said

        # Invalidate inbox cache so the sent message shows up.
        try:
            from services import gmail as gmail_service
            gmail_service.invalidate_full_inbox_cache()
        except Exception:
            pass

        return Worked(f"Email sent to {to} with subject \"{subject}\".")
    except Exception as exc:
        return f"Could not send email: {exc}"


async def _delete_emails(
    query: Optional[str] = None,
    ids: Optional[list[str]] = None,
    confirm: bool = False,
    permanent: bool = False,
    approval_id: str = "",
) -> str:
    """Preview or execute a Gmail delete by query or approved id list.

    First call with ``query`` returns matching message summaries without writes.
    When ``ids`` are provided, deleting always requires a server-issued
    ``approval_id`` approved by the user in the app (``confirm=True`` alone
    never bypasses approval).
    """
    try:
        from services.google_auth import is_authenticated
        from services import gmail as gmail_service
        from services import tool_approvals

        if not is_authenticated():
            return (
                "Gmail is not connected. "
                "Connect your Google account in Settings to delete emails."
            )

        clean_ids = [str(i).strip() for i in (ids or []) if str(i).strip()]
        if not clean_ids:
            if confirm or approval_id:
                return (
                    "Cannot delete: requires an explicit list of "
                    "message ids. Run a preview first."
                )
            if not query:
                return (
                    "Cannot preview: provide a 'query' string (for example "
                    "'from:amazon marketing') or an explicit list of ids."
                )
            try:
                matches = await gmail_service.search_messages(query)
            except Exception as exc:
                return f"Could not search Gmail: {exc}"

            if not matches:
                return f"No messages matched '{query}'."

            action = "permanently delete" if permanent else "move to Trash"
            lines = [f"Found {len(matches)} messages matching '{query}'. Approve in the app to {action}:"]
            for msg in matches[:25]:
                sender = msg.get("from_name") or msg.get("from_email") or "(unknown)"
                subject = msg.get("subject") or "(no subject)"
                lines.append(f"- [{msg.get('id')}] {sender}: {subject}")
            if len(matches) > 25:
                lines.append(f"... and {len(matches) - 25} more")
            lines.append("")
            lines.append(
                "Next, call delete_emails with ids="
                + str([m.get("id") for m in matches])
                + " to request user approval in the app."
            )
            return "\n".join(lines)

        approval_args = {"ids": clean_ids, "permanent": bool(permanent)}
        if not approval_id:
            action_desc = "permanently deleting" if permanent else "moving to Trash"
            preview_ids = ", ".join(clean_ids[:10])
            if len(clean_ids) > 10:
                preview_ids += f", ... (+{len(clean_ids) - 10} more)"
            return _approval_preview(
                "delete_emails",
                approval_args,
                f"{action_desc} {len(clean_ids)} Gmail message(s): {preview_ids}",
            )
        if not tool_approvals.consume(approval_id, "delete_emails", approval_args):
            return (
                "Error: deleting these emails was not approved in the app, or the approval expired, was already used, "
                "or was for a different set of messages. Call delete_emails without approval_id to ask again."
            )

        succeeded: list[str] = []
        failed: list[tuple[str, str]] = []
        stopped = False
        for message_id in clean_ids:
            act = gmail_service.permanent_delete_message if permanent else gmail_service.trash_message
            _, error, stopped = await _see_through(act(message_id))
            if error is None:
                succeeded.append(message_id)
            else:
                failed.append((message_id, str(error) or type(error).__name__))
            if stopped:
                done = len(succeeded) + len(failed)
                failed.extend((left, "you stopped it") for left in clean_ids[done:])
                break

        verb = "permanently deleted" if permanent else "moved to Trash"
        if stopped:
            await _then_stop(f"{len(succeeded)} of {len(clean_ids)} emails were {verb} before you stopped.")
        if not failed:
            return Worked(f"{len(succeeded)} messages {verb}.")
        return "\n".join([
            f"{len(succeeded)} of {len(clean_ids)} messages {verb}. {len(failed)} failed:",
            *(f"- {message_id}: {reason}" for message_id, reason in failed),
        ])
    except Exception as exc:
        return f"Could not delete emails: {exc}"


async def _upload_to_drive(filename: str, content: str) -> str:
    """Create a text file and upload it to the user's myOS Drive folder."""
    try:
        from services.google_auth import is_authenticated, has_write_scope
        if not is_authenticated():
            return (
                "Google Drive is not connected. "
                "Connect your Google account in Settings to upload files."
            )
        if not has_write_scope():
            return (
                "Drive write access has not been granted. "
                "Reconnect your Google account in Settings to enable uploads."
            )

        # Use the existing upload endpoint via internal HTTP call.
        import io
        from config import get_local_api_base_url

        async with httpx.AsyncClient(verify=False) as client:
            files = {"file": (filename, io.BytesIO(content.encode("utf-8")), "text/plain")}
            resp = await client.post(
                f"{get_local_api_base_url()}/api/drive/files/upload",
                files=files,
                timeout=15,
            )
            if resp.status_code == 200:
                data = resp.json()
                name = data.get("name", filename)
                link = data.get("webViewLink", "")
                result = f"Uploaded \"{name}\" to Google Drive."
                if link:
                    result += f"\nLink: {link}"
                return result
            else:
                return f"Could not upload to Drive: {resp.text}"
    except Exception as exc:
        return f"Could not upload to Drive: {exc}"


def _chat_close_prelude(agent_name: str) -> str:
    """Return a chat-specific close-task prelude.

    The long ``agent_mailbox_instruction`` block already tells the agent
    to POST /complete when done, but claude-code subagents spawned via
    the ``spawn_agent`` tool exit naturally at the end of their turn
    without executing the sidecar curl. That leaves every chat-spawned
    agent's row stuck in the "Agent finished its work. It didn't formally
    close the task" fallback.

    This prelude goes at the VERY TOP of the prompt, above the mailbox
    block, so it is the last thing the model sees before reading the
    user task. It is short, direct, and restated in plain language: the
    final tool call of the turn must be a POST to /complete. Phrased
    this way the instruction survives prompt compaction and mid-turn
    reasoning resets.
    """
    from config import get_local_api_base_url

    base = f"{get_local_api_base_url()}/api/agents"
    return (
        "IMPORTANT: You were spawned from chat. Your VERY LAST action, "
        "after all code changes and tests pass, must be to formally close "
        "this task. Run this exact shell command as your final tool call "
        "(not optional, not skippable):\n"
        f"  curl --connect-timeout 3 -m 5 -sSk -X POST {base}/{agent_name}/complete "
        "-H 'Content-Type: application/json' "
        "-d '{\"summary\": \"<one line summary of what you did>\"}'\n"
        "Without this final call the user sees a misleading \"Agent "
        "didn\'t formally close the task\" warning even though your work "
        "is done. Close the task."
    )


async def _spawn_agent(name: str, prompt: str, model: str = "sonnet") -> str:
    """Spawn a Claude Code subprocess as a background agent.

    Bug 3 fix: validates that name is non-empty (hyphens are allowed and
    the API accepts them), validates that prompt is non-empty, and returns
    specific actionable error for each failure mode instead of the raw
    exception message.

    Chat close fix: prepends an explicit "post /complete as your final
    tool call" prelude so the agent actually formally closes the task
    instead of exiting silently and tripping the stale-sweep fallback.
    """

    import re as _re

    if not name or not name.strip():
        return (
            "Cannot spawn agent: 'name' is empty. "
            "Provide a short identifier like 'api-spec' or 'roadmap-tasks'."
        )
    if not prompt or not prompt.strip():
        return (
            f"Cannot spawn agent '{name}': prompt is empty. "
            "Provide a non-empty prompt describing what the agent should do."
        )
    # Names with spaces or special chars (other than hyphens and underscores)
    # cause issues in the transcript filename and ostk tracking.
    clean_name = name.strip()
    if _re.search(r"[^a-zA-Z0-9_\-]", clean_name):
        return (
            f"Cannot spawn agent '{clean_name}': name must contain only letters, "
            "numbers, hyphens, and underscores (e.g. 'api-spec' or 'roadmap_tasks')."
        )

    # Prepend the chat-specific close prelude so the subagent treats
    # the POST /complete as a non-optional final tool call rather than
    # drifting into the natural-exit path that tripped the stale-sweep
    # fallback notification for every chat-spawned agent.
    final_prompt = _chat_close_prelude(clean_name) + "\n\n---\n\n" + prompt

    try:
        # Use the API endpoint so it's tracked consistently
        import httpx
        from config import get_local_api_base_url

        spawn_payload: dict = {"name": clean_name, "prompt": final_prompt, "model": model, "budget": 2.0}
        async with httpx.AsyncClient(verify=False) as client:
            resp = await client.post(
                f"{get_local_api_base_url()}/api/agents/spawn",
                json=spawn_payload,
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                return f"Agent '{clean_name}' spawned and running (PID {data.get('pid', '?')}). Check the Agents page to monitor it."
            else:
                try:
                    detail = resp.json().get("detail", resp.text)
                except Exception:
                    detail = resp.text
                return (
                    f"Failed to spawn agent '{clean_name}' (HTTP {resp.status_code}): {detail}. "
                    "Check the Agents page for details or try a different agent name."
                )
    except Exception as e:
        return (
            f"Failed to spawn agent '{clean_name}': {e}. "
            "The backend may be restarting. Wait a few seconds and try again."
        )


async def _chat_schedule_wakeup(input_data: dict[str, Any]) -> str:
    """Park the chat and resume after `seconds` seconds (→1399)."""
    import time
    import uuid as _uuid
    from services.parked_tasks_store import ParkedTask, parked_tasks_store

    label = str(input_data.get("label", "Wakeup"))
    seconds = float(input_data.get("seconds", 60))
    tab_id = parked_tasks_store.ctx_tab_id()
    ws_send = parked_tasks_store.ctx_ws_send()

    now = time.time()
    task = ParkedTask(
        id=str(_uuid.uuid4()),
        tab_id=tab_id,
        label=label,
        kind="schedule",
        wakeup_at=now + seconds,
        command=None,
        pattern=None,
        timeout_s=seconds,
        created_at=now,
    )
    parked_tasks_store.park(task)

    if ws_send:
        try:
            await ws_send({
                "type": "task_parked",
                "data": {
                    "id": task.id,
                    "label": label,
                    "kind": "schedule",
                    "wakeup_at": task.wakeup_at,
                },
                "tab_id": tab_id,
            })
        except Exception:
            pass
        parked_tasks_store.schedule_wakeup_timer(task, ws_send)

    mins = int(seconds) // 60
    secs = int(seconds) % 60
    when = f"{mins}m {secs}s" if mins else f"{secs}s"
    return f"Chat parked for {when} ({label}). I'll resume automatically when the timer fires."


async def _chat_monitor(input_data: dict[str, Any]) -> str:
    """Park the chat and resume when a command's stdout matches a pattern (->1399)."""
    import time
    import uuid as _uuid
    from services import tool_approvals
    from services.parked_tasks_store import ParkedTask, parked_tasks_store

    label = str(input_data.get("label", "Monitor"))
    command = str(input_data.get("command", ""))
    pattern = str(input_data.get("pattern", ""))
    timeout_s = float(input_data.get("timeout_seconds", 900))
    approval_id = str(input_data.get("approval_id") or "")

    monitor_args = {
        "label": label,
        "command": command,
        "pattern": pattern,
        "timeout_seconds": timeout_s,
    }
    if not approval_id:
        return _approval_preview(
            "chat_monitor",
            monitor_args,
            f"running background monitor `{command}` (label: {label}, pattern: `{pattern}`)",
            folder=_command_folder(),
        )
    if not tool_approvals.consume(approval_id, "chat_monitor", monitor_args):
        return (
            "Error: this monitor command was not approved in the app, or the approval expired, was already used, "
            "or was for a different monitor command. Call chat_monitor without approval_id to ask again."
        )

    tab_id = parked_tasks_store.ctx_tab_id()
    ws_send = parked_tasks_store.ctx_ws_send()

    now = time.time()
    task = ParkedTask(
        id=str(_uuid.uuid4()),
        tab_id=tab_id,
        label=label,
        kind="monitor",
        wakeup_at=None,
        command=command,
        pattern=pattern,
        timeout_s=timeout_s,
        created_at=now,
        folder=str(_command_folder()),
    )
    parked_tasks_store.park(task)

    if ws_send:
        try:
            await ws_send({
                "type": "task_parked",
                "data": {
                    "id": task.id,
                    "label": label,
                    "kind": "monitor",
                    "wakeup_at": None,
                },
                "tab_id": tab_id,
            })
        except Exception:
            pass
    parked_tasks_store.schedule_monitor_timer(task, ws_send)

    return (
        f"Monitor started for '{label}'. Watching '{command}' for '{pattern}'. "
        f"Chat will resume when the pattern is found or after {int(timeout_s)}s."
    )


class _DelegationProxyWS:
    """WebSocket proxy isolating a delegated child turn inside a parent turn.

    Suppresses child terminal/header frames (done, model_label, backend_active,
    error), captures child errors so the parent turn stays alive, buffers child
    token text as the tool result, and forwards child tool_use/tool_result
    frames tagged with actor and delegated_by.
    """

    def __init__(self, parent_ws: Any, target: str, delegated_by: str) -> None:
        self._parent_ws = parent_ws
        self._target = target
        self._delegated_by = delegated_by
        self.collected_tokens: list[str] = []
        self.errors: list[str] = []

    @property
    def text(self) -> str:
        return "".join(self.collected_tokens)

    async def send_json(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        msg_type = data.get("type")
        if msg_type in ("done", "model_label", "backend_active"):
            return
        if msg_type == "error":
            err = data.get("data")
            self.errors.append(str(err) if err is not None else "Unknown delegated model error")
            return
        if msg_type in ("token", "text"):
            chunk = data.get("data")
            if isinstance(chunk, str):
                self.collected_tokens.append(chunk)
            return
        if msg_type in ("tool_use", "tool_result"):
            inner = data.get("data")
            if isinstance(inner, dict):
                tagged_data = {
                    **inner,
                    "actor": self._target,
                    "delegated_by": self._delegated_by,
                }
                frame = {**data, "data": tagged_data}
            else:
                frame = {**data, "actor": self._target, "delegated_by": self._delegated_by}
            if self._parent_ws is not None:
                try:
                    await self._parent_ws.send_json(frame)
                except Exception:
                    pass
            return
        if self._parent_ws is not None and msg_type in ("thinking", "heartbeat", "step_progress"):
            try:
                await self._parent_ws.send_json(data)
            except Exception:
                pass


_VALID_DELEGATION_TARGETS: frozenset[str] = frozenset({"claude", "gemini", "codex"})


async def _delegate_to_model(
    target: str,
    task: str,
    context: str = "",
    reason: str = "",
    approval_id: str = "",
) -> str:
    """Delegate a focused subtask to another AI provider with privacy and isolation guards."""
    from services.remote_access import remote_tools_allowed

    if not remote_tools_allowed():
        raise PermissionError("Mac tools are disabled for remote chat requests")
    if _is_sealed_or_locked():
        return "Error: Tool 'delegate_to_model' is blocked under the current read-only isolation policy."

    normalized_target = (target or "").strip().lower()
    if normalized_target not in _VALID_DELEGATION_TARGETS:
        return (
            f"Error: Unknown delegation target '{target}'. "
            "Choose one of: claude, gemini, codex."
        )

    clean_task = (task or "").strip()
    if not clean_task:
        return "Error: 'task' cannot be empty when delegating to another model."

    depth = delegation_depth.get()
    if depth >= 1:
        return "Delegation cannot be nested further. Complete this step directly."

    caller = (current_provider.get() or "").strip().lower()
    if caller and normalized_target == caller:
        return "You are already running as that model. Use your own tools directly."

    from services import settings_store as _settings_store_mod
    from services import tool_approvals

    clean_context = (context or "").strip()
    clean_reason = (reason or "").strip()

    allow_auto = (
        _settings_store_mod.settings_store.get("allow_auto_cross_model_delegation", False)
        is True
    )
    if not allow_auto:
        approval_args: dict[str, Any] = {"target": normalized_target, "task": clean_task}
        if clean_context:
            approval_args["context"] = clean_context
        if clean_reason:
            approval_args["reason"] = clean_reason
        if not approval_id:
            return _approval_preview(
                "delegate_to_model",
                approval_args,
                f"delegating this step to {normalized_target.capitalize()}",
            )
        if not tool_approvals.consume(approval_id, "delegate_to_model", approval_args):
            return (
                "Error: delegating this step was not approved in the app, or the approval expired, "
                "was already used, or was for a different task. Call delegate_to_model without "
                "approval_id to ask again."
            )

    parent_ws = current_ws.get()
    if parent_ws is not None:
        try:
            await parent_ws.send_json({
                "type": "execution_provider",
                "data": {
                    "actor": normalized_target,
                    "delegated_by": caller,
                    "label": f"Delegated to {normalized_target.capitalize()}",
                },
            })
        except Exception:
            pass

    prompt_parts = [clean_task]
    if context and context.strip():
        prompt_parts.append(f"Context:\n{context.strip()}")
    if reason and reason.strip():
        prompt_parts.append(f"Delegation reason: {reason.strip()}")
    child_messages = [{"role": "user", "content": "\n\n".join(prompt_parts)}]

    proxy_ws = _DelegationProxyWS(parent_ws, target=normalized_target, delegated_by=caller)

    from services import chat_revision
    from services.chat_providers import _accepts_kwarg, chat_service

    rev_tok = chat_revision.current_chat.set(None)
    result_text = ""
    try:
        with tool_turn_context(
            websocket=proxy_ws,
            tab_id="",
            provider=normalized_target,
            depth=depth + 1,
        ):
            if normalized_target == "claude":
                result_text = await chat_service.agent_anthropic(
                    child_messages,
                    proxy_ws,
                    tab_id="",
                    plan_mode=False,
                )
            elif normalized_target == "codex":
                cx_kwargs: dict[str, Any] = {"tab_id": ""}
                if _accepts_kwarg(chat_service.stream_codex, "use_tools"):
                    cx_kwargs["use_tools"] = True
                if _accepts_kwarg(chat_service.stream_codex, "plan_mode"):
                    cx_kwargs["plan_mode"] = False
                result_text = await chat_service.stream_codex(
                    child_messages,
                    proxy_ws,
                    **cx_kwargs,
                )
            elif normalized_target == "gemini":
                gem_kwargs: dict[str, Any] = {"tab_id": ""}
                if _accepts_kwarg(chat_service.stream_gemini, "use_tools"):
                    gem_kwargs["use_tools"] = True
                if _accepts_kwarg(chat_service.stream_gemini, "plan_mode"):
                    gem_kwargs["plan_mode"] = False
                result_text = await chat_service.stream_gemini(
                    child_messages,
                    proxy_ws,
                    **gem_kwargs,
                )
    except Exception as exc:
        return f"Delegated model error: {exc}"
    finally:
        chat_revision.current_chat.reset(rev_tok)

    if proxy_ws.errors:
        return f"Delegated model error: {'; '.join(proxy_ws.errors)}"
    final_output = (proxy_ws.text or result_text or "").strip()
    return Worked(final_output) if final_output else f"{normalized_target.capitalize()} returned an empty response."


async def _secret_proxy_request(
    *,
    method: str,
    url: str,
    rule_name: Optional[str] = None,
    rule_id: Optional[str] = None,
    headers: Optional[dict[str, Any]] = None,
    body: Optional[str] = None,
) -> str:
    """Invoke a configured blind-use secret proxy rule and return scrubbed JSON."""
    from services.secret_proxy import execute_blind_proxy_request

    clean_headers: Optional[dict[str, str]] = None
    if isinstance(headers, dict):
        clean_headers = {str(k): str(v) for k, v in headers.items() if v is not None}

    result = await execute_blind_proxy_request(
        rule_id=str(rule_id) if rule_id else None,
        rule_name=str(rule_name) if rule_name else None,
        method=method,
        url=url,
        headers=clean_headers,
        body=str(body) if body is not None else None,
    )
    return json.dumps(result, ensure_ascii=False)

