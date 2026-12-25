"""Write a stand-in command-line program that a test can really launch.

macOS and Linux get an executable shell script. Windows cannot run one, so it
gets the ``.cmd`` launcher npm-style tools use there.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional


def write_fake_cli(bin_dir: Path, name: str, script: Optional[Path] = None) -> Path:
    """Create a fake ``name`` in ``bin_dir`` and return its full path.

    With ``script`` the program runs that Python file and passes its arguments
    along. Without one it exits successfully and does nothing.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        program = bin_dir / f"{name}.cmd"
        body = f'"{sys.executable}" "{script}" %*' if script else "exit /b 0"
        program.write_bytes(f"@echo off\r\n{body}\r\n".encode("utf-8"))
        return program
    program = bin_dir / name
    body = f'exec "{sys.executable}" "{script}" "$@"' if script else "exit 0"
    program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    program.chmod(0o755)
    return program
