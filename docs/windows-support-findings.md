# Windows support

## Status

Native Windows support is new. It installs and runs from PowerShell, with no WSL2 needed. WSL2 also still works.

It has **not** been tried on a personal Windows PC yet.

## What is tested automatically

A workflow (`.github/workflows/windows.yml`) checks the following on GitHub's Windows machines:

- The frontend builds (twice in a row) and its unit tests pass.
- A selected set of backend tests passes (not the whole backend suite).
- The PowerShell scripts pass their checks in PowerShell 7 and Windows PowerShell 5.1.
- A full install, a second install over it, start, health check, a chat reply from a stand-in AI, stop, and uninstall.

Those machines are not a substitute for a real PC: they do not cover signing in to real AI tools, starting again after a restart, or antivirus software.

## Install and daily use

See the Windows section of [README.md](../README.md). The app runs at `http://localhost:8000`.

## What works differently on Windows

- File protection uses a Windows access list on `%USERPROFILE%\.youros` (your account, SYSTEM, and Administrators) instead of `0700` and `0600` permissions.
- The local address is plain `http`, so no certificate setup is needed.
- macOS-only integrations, such as iMessage, report that they are not available.
- `ostk` ships a native Windows build (`x86_64`), which ARM64 Windows also uses.

## Not done yet

- A downloadable Windows app with a tray icon. This is planned as separate work.
