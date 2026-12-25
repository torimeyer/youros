"""Cross-platform Uvicorn entrypoint for yourOS.

Guarantees two invariants on Windows (and harmlessly on macOS and Linux):
1. Python runs in UTF-8 mode (`sys.flags.utf8_mode == 1`) so every file read,
   file write, and `subprocess.run(..., text=True)` defaults to UTF-8 rather
   than `cp1252`.
2. Windows always uses `asyncio.ProactorEventLoop`, even under `--reload`,
   where stock Uvicorn otherwise downgrades to `SelectorEventLoop` and breaks
   `asyncio.create_subprocess_exec`.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from typing import Callable, Optional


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


def main(argv: Optional[list[str]] = None) -> int:
    ensure_utf8_mode()
    parser = argparse.ArgumentParser(description="Run the yourOS FastAPI server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    parser.add_argument("--no-access-log", action="store_true")
    parser.add_argument("--ssl-keyfile", default=None)
    parser.add_argument("--ssl-certfile", default=None)
    args = parser.parse_args(argv)

    import uvicorn

    config_kwargs: dict = {
        "app": "main:app",
        "host": args.host,
        "port": args.port,
        "reload": args.reload,
        "workers": 1,
        "access_log": not args.no_access_log,
    }
    if args.ssl_keyfile and args.ssl_certfile:
        config_kwargs["ssl_keyfile"] = args.ssl_keyfile
        config_kwargs["ssl_certfile"] = args.ssl_certfile
    if sys.platform == "win32":
        config_kwargs["loop"] = "run_server:windows_proactor_loop_factory"

    uvicorn.run(**config_kwargs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
