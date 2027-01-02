"""Cross-platform Uvicorn entrypoint for yourOS.

Guarantees two invariants on Windows (and harmlessly on macOS and Linux):
1. Python runs in UTF-8 mode (`sys.flags.utf8_mode == 1`) so every file read,
   file write, and `subprocess.run(..., text=True)` defaults to UTF-8 rather
   than `cp1252`.
2. Windows always uses `asyncio.ProactorEventLoop`, even under `--reload`,
   where stock Uvicorn otherwise downgrades to `SelectorEventLoop` and breaks
   `asyncio.create_subprocess_exec`.

It also does the setup that start.sh and dev-backend.sh do in the shell on
macOS and Linux (user `.env`, certificate detection, PATH), because a Windows
Scheduled Task starts this file directly with no script around it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

API_DIR = Path(__file__).resolve().parent


def _bootstrap_bundle_root(bundle_root: Optional[Path] = None) -> Optional[Path]:
    """Self-bootstrap bundle paths and env vars when running inside a packaged bundle.

    Windows Scheduled Tasks launch ``run_server.py`` directly without per-task
    environment blocks. Detecting ``bundle-manifest.json`` next to ``api/``
    lets the server bootstrap ``sys.path`` and protected bundle variables
    before loading ``.env`` or importing ``uvicorn``.
    """
    root = (bundle_root if bundle_root is not None else API_DIR.parent).resolve()
    if not (root / "bundle-manifest.json").is_file():
        return None
    site_packages = str(root / "runtime" / "site-packages")
    if site_packages not in sys.path:
        sys.path.insert(0, site_packages)
    os.environ["YOUROS_BUNDLE_MODE"] = "1"
    os.environ["YOUROS_APP_INSTALL_DIR"] = str(root)
    os.environ["YOUROS_BIN_DIR"] = str(root / "runtime" / "bin")
    os.environ["YOUROS_DIST_DIR"] = str(root / "dist")
    os.environ["YOUROS_APP_ASSETS_DIR"] = str(root / "assets")
    os.environ["YOUROS_MIGRATIONS_DIR"] = str(root / "assets" / "migrations")
    youros_home_env = os.environ.get("YOUROS_HOME", "").strip()
    if youros_home_env:
        os.environ["YOUROS_DATA_DIR"] = youros_home_env
    return root


_bootstrap_bundle_root()

_LOG_MAX_BYTES = 10 * 1024 * 1024

# Files that background agents and tests rewrite constantly. Restarting for
# them would cut off chats mid-answer. Same list as scripts/dev-backend.sh.
_RELOAD_EXCLUDES = [
    "api/tests/*",
    "api/tests/**/*",
    "tests/*",
    "tests/**/*",
    "**/.pytest_cache/*",
    "**/__pycache__/*",
    "**/*.pyc",
    "**/*.tmp",
    "**/.DS_Store",
    "**/*.swp",
    "**/*.swo",
    "**/*~",
    "**/.git/*",
    "**/.git/**/*",
    "routers/agents.py",
]


def ensure_utf8_mode() -> None:
    if getattr(sys.flags, "utf8_mode", 0) == 1:
        return
    if os.environ.get("YOUROS_UTF8_REEXEC") == "1":
        return
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["YOUROS_UTF8_REEXEC"] = "1"
    argv = [sys.executable, "-X", "utf8", *sys.argv]
    if os.name != "nt":
        # Replace this process so signals from launchd, systemd, or a terminal
        # still reach the server directly.
        os.execve(sys.executable, argv, env)
    # Windows has no true exec. start.ps1 and the Scheduled Task pass
    # `-X utf8` themselves, so this extra parent only appears on manual runs.
    raise SystemExit(subprocess.call(argv, env=env))


def windows_proactor_loop_factory() -> asyncio.AbstractEventLoop:
    if sys.platform == "win32" and hasattr(asyncio, "ProactorEventLoop"):
        return asyncio.ProactorEventLoop()
    return asyncio.new_event_loop()


def build_loop_factory(
    platform_name: Optional[str] = None,
) -> Optional[Callable[[], asyncio.AbstractEventLoop]]:
    effective = platform_name or sys.platform
    if effective == "win32":
        return windows_proactor_loop_factory
    return None


def attach_log_file_if_no_console(log_dir: Path) -> Optional[Path]:
    """Send output to a file when there is no console to write to.

    pythonw.exe starts with ``sys.stdout`` and ``sys.stderr`` set to None, and
    Uvicorn's logging crashes on the first line it tries to write.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return None
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "backend.log"
    try:
        if log_path.stat().st_size >= _LOG_MAX_BYTES:
            os.replace(log_path, log_dir / "backend.log.1")
    except OSError:
        pass
    stream = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream
    return log_path


def _has_console_window() -> bool:
    import ctypes

    return bool(ctypes.windll.kernel32.GetConsoleWindow())  # type: ignore[attr-defined]


def hide_child_console_windows() -> None:
    """Stop child programs from opening their own console window.

    A Windows process without a console gives every console program it starts
    (git, ostk, node) a brand new visible window. With auto-start on, that would
    flash a black box on screen for every command yourOS runs.
    """
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    caller_decided = (
        create_no_window
        | getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    )
    original_init = subprocess.Popen.__init__
    if getattr(original_init, "_youros_hides_windows", False):
        return

    def quiet_init(self, *args, **kwargs):
        # creationflags is almost always a keyword; leave the rare positional
        # call (14th argument) alone rather than guess.
        if len(args) < 14:
            flags = kwargs.get("creationflags", 0) or 0
            if not flags & caller_decided:
                kwargs["creationflags"] = flags | create_no_window
        original_init(self, *args, **kwargs)

    quiet_init._youros_hides_windows = True  # type: ignore[attr-defined]
    subprocess.Popen.__init__ = quiet_init  # type: ignore[method-assign]


_BUNDLE_PROTECTED_ENV_KEYS: tuple[str, ...] = (
    "YOUROS_BUNDLE_MODE",
    "YOUROS_INSTALL_METHOD",
    "YOUROS_PORT",
    "PORT",
    "YOUROS_HOME",
    "YOUROS_DATA_DIR",
    "YOUROS_BIN_DIR",
    "YOUROS_DIST_DIR",
    "YOUROS_APP_ASSETS_DIR",
    "YOUROS_MIGRATIONS_DIR",
    "YOUROS_APP_INSTALL_DIR",
    "YOUROS_APP_VERSION",
    "YOUROS_OSTK_STATE_DIR",
    "YOUROS_TRANSCRIPTS_DIR",
    "YOUROS_PROTOCOL",
    "YOUROS_REQUIRE_SIGNED_HELPER",
    "YOUROS_APPROVAL_HELPER_PUBLISHER",
    "YOUROS_AUTHENTICODE_PUBLISHER",
)


def _is_truthy_env(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _norm_path_entry(entry: str, is_win: bool) -> str:
    cleaned = entry.strip()
    if not cleaned:
        return ""
    if is_win:
        return cleaned.rstrip("\\/").lower()
    return cleaned.rstrip("/") or "/"


def prepare_environment(
    data_dir: Path,
    port: int,
    reload: bool,
    ssl_certfile: Optional[str] = None,
) -> None:
    """Apply the environment the shell launchers set on macOS and Linux."""
    # Python programs started by the server inherit UTF-8 text handling too.
    os.environ["PYTHONUTF8"] = "1"

    bundle_mode = _is_truthy_env(os.environ.get("YOUROS_BUNDLE_MODE"))
    protected_snapshot: dict[str, Optional[str]] = {}
    if bundle_mode:
        protected_snapshot = {
            key: os.environ[key] if key in os.environ else None
            for key in _BUNDLE_PROTECTED_ENV_KEYS
        }

    env_file = data_dir / ".env"
    if env_file.is_file():
        from dotenv import load_dotenv

        load_dotenv(env_file, override=True, encoding="utf-8")

    if bundle_mode:
        for key, prev_val in protected_snapshot.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val

    is_win = os.name == "nt" or sys.platform == "win32"
    raw_path = os.environ.get("PATH") or os.environ.get("Path") or ""
    entries = [e for e in raw_path.split(os.pathsep) if e]

    # ostk lives here, and a Scheduled Task can start with an older PATH.
    local_bin = str(Path.home() / ".local" / "bin")
    local_bin_norm = _norm_path_entry(local_bin, is_win)
    path_changed = False
    if not any(_norm_path_entry(e, is_win) == local_bin_norm for e in entries):
        entries = [local_bin, *entries]
        path_changed = True

    youros_bin = os.environ.get("YOUROS_BIN_DIR", "").strip()
    if bundle_mode and youros_bin:
        bin_norm = _norm_path_entry(youros_bin, is_win)
        entries = [youros_bin, *[e for e in entries if _norm_path_entry(e, is_win) != bin_norm]]
        path_changed = True

    if path_changed:
        if is_win:
            for key in [k for k in list(os.environ.keys()) if k.lower() == "path" and k != "PATH"]:
                os.environ.pop(key, None)
        os.environ["PATH"] = os.pathsep.join(entries)

    if not reload:
        os.environ.setdefault("MYOS_ENV", "production")
    scheme = "https" if (ssl_certfile or find_local_certificate(data_dir)) else "http"
    ui_port = 3010 if reload else port
    if bundle_mode:
        os.environ["YOUROS_DATA_DIR"] = os.environ.get("YOUROS_HOME", "").strip() or str(data_dir)
        os.environ["YOUROS_PORT"] = str(port)
        os.environ["PORT"] = str(port)
        os.environ["YOUROS_PROTOCOL"] = scheme
        os.environ["FRONTEND_URL"] = f"{scheme}://localhost:{ui_port}"
    else:
        youros_home_env = os.environ.get("YOUROS_HOME", "").strip()
        if youros_home_env:
            os.environ["YOUROS_DATA_DIR"] = youros_home_env
        os.environ.setdefault("YOUROS_PORT", str(port))
        os.environ.setdefault("FRONTEND_URL", f"{scheme}://localhost:{ui_port}")


def find_local_certificate(data_dir: Path) -> Optional[tuple[str, str]]:
    key, cert = data_dir / "localhost.key", data_dir / "localhost.crt"
    if key.is_file() and cert.is_file():
        return str(key), str(cert)
    return None


def write_pid_file(data_dir: Path, port: int) -> Optional[Path]:
    """Record this process so `youros_ctl.py watchdog` can tell a crashed server
    from a frozen one, and verify installation, executable, and launch instance."""
    path = data_dir / "run" / f"backend-{port}.pid"
    instance_id = os.environ.get("YOUROS_LAUNCH_INSTANCE_ID", "").strip() or str(uuid.uuid4())
    os.environ["YOUROS_LAUNCH_INSTANCE_ID"] = instance_id
    payload = {
        "pid": os.getpid(),
        "port": int(port),
        "installation": str(API_DIR.parent),
        "executable_path": os.path.abspath(sys.executable),
        "instance_id": instance_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return path
    except OSError:
        return None


def remove_pid_file(path: Optional[Path]) -> None:
    """Remove the record only if a newer server has not already replaced it."""
    try:
        if not path:
            return
        raw = path.read_text(encoding="utf-8").strip()
        if raw.startswith("{"):
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("pid") == os.getpid():
                current_instance = os.environ.get("YOUROS_LAUNCH_INSTANCE_ID", "").strip()
                if not current_instance or data.get("instance_id") == current_instance:
                    path.unlink()
        elif raw == str(os.getpid()):
            path.unlink()
    except (OSError, ValueError):
        pass


def main(argv: Optional[list[str]] = None) -> int:
    _bootstrap_bundle_root()
    from services.youros_paths import youros_home

    data_dir = youros_home()
    attach_log_file_if_no_console(data_dir / "logs")
    ensure_utf8_mode()
    parser = argparse.ArgumentParser(description="Run the yourOS FastAPI server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    parser.add_argument("--no-access-log", action="store_true")
    parser.add_argument("--ssl-keyfile", default=None)
    parser.add_argument("--ssl-certfile", default=None)
    args = parser.parse_args(argv)

    if sys.platform == "win32" and not _has_console_window():
        hide_child_console_windows()
    prepare_environment(
        data_dir,
        args.port,
        args.reload,
        ssl_certfile=args.ssl_certfile if (args.ssl_keyfile and args.ssl_certfile) else None,
    )

    import uvicorn

    config_kwargs: dict = {
        "app": "main:app",
        "host": args.host,
        "port": args.port,
        "reload": args.reload,
        "workers": 1,
        "access_log": not args.no_access_log,
        "timeout_keep_alive": 75,
    }
    if args.reload:
        config_kwargs["reload_dirs"] = [str(API_DIR)]
        config_kwargs["reload_excludes"] = _RELOAD_EXCLUDES
        config_kwargs["reload_delay"] = 10.0
    certificate = (
        (args.ssl_keyfile, args.ssl_certfile)
        if args.ssl_keyfile and args.ssl_certfile
        else find_local_certificate(data_dir)
    )
    if certificate:
        config_kwargs["ssl_keyfile"], config_kwargs["ssl_certfile"] = certificate
    if sys.platform == "win32":
        config_kwargs["loop"] = "run_server:windows_proactor_loop_factory"

    # "main:app" is looked up from the working directory in the reload child.
    os.chdir(API_DIR)
    pid_file = write_pid_file(data_dir, args.port)
    try:
        uvicorn.run(**config_kwargs)
    finally:
        remove_pid_file(pid_file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
