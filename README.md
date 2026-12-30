![yourOS: All your AIs, working together](marketing/getyouros/assets/share-card-v2.png)

# yourOS

**All your AIs, working together.**

yourOS is your personal AI workspace for macOS, Linux, and Windows, built on [ostk](https://ostk.ai). Chat, plan, and review work with Claude, Gemini, and Codex in one place, bring your recent messages along when you switch, and run background agents on your own computer with the AI accounts you already have.

[Try the interactive demo](https://getyouros.com/demo) · [Download Mac app (Apple Silicon, v5.19.2)](https://github.com/torimeyer/youros/releases/download/v5.19.2/yourOS-v5.19.2-arm64.dmg) · [Website](https://getyouros.com) · [Install guide](https://getyouros.com/install) · [Privacy](https://getyouros.com/privacy) · [Support](https://getyouros.com/support)

## Try it or download the Mac app

- **Interactive browser demo (no install needed):** Explore the desktop workspace and iPhone companion right in your browser at [getyouros.com/demo](https://getyouros.com/demo).
- **Mac desktop app (Apple Silicon, v5.19.2):** [Download `yourOS-v5.19.2-arm64.dmg`](https://github.com/torimeyer/youros/releases/download/v5.19.2/yourOS-v5.19.2-arm64.dmg). Signed and notarized by Apple with a standalone engine included, so no Python, Node, or Terminal setup is required. Open the `.dmg`, drag **yourOS** into **Applications**, and launch it.
- **Intel Mac, Linux, or Windows 10 and 11:** Use the [terminal installer](#install) below.

## Why yourOS if you already use Claude Code?

Claude Code, Codex, and Antigravity can each remember things and run agents, but each keeps its own history. yourOS gives **Claude**, **Gemini** (via Antigravity, Gemini CLI, or API), and **Codex** a persistent local workspace powered by [ostk](https://ostk.ai):

- **Specs, tasks, and memory that carry across sessions:** Turn rough ideas into structured specs, break specs into dependency-linked tasks, and pick up at the next task after a restart.
- **Supervise background agents in one place:** Run parallel Claude Code background agents, with separate git worktrees for jobs that edit files (to reduce branch collisions), continue a job with Gemini through Gemini CLI or with Codex, watch live progress, review permissions, and inspect inline line-by-line diffs, commit and test receipts, optional local UI preview screenshots, and an independent second opinion from another AI before merging.
- **Subscription-first with no surprise charges:** Runs your own installed CLIs and connected accounts (Claude Code, Gemini via [Antigravity](https://antigravity.google/download) or Gemini CLI, and optional Codex CLI via Sign in with ChatGPT). API keys are optional and never used as a silent fallback unless you turn that on in Settings.
- **Switch models mid-conversation:** Start with Claude, ask Gemini or Codex for a second opinion, and switch back. Each model receives your recent messages.
- **Bring in plans from other tools:** Copy a short rule from **Settings** into Claude Code, Codex, or Antigravity, and it can save approved plans to yourOS. To let an outside tool report finished checks, use **Copy agent handoff** on the saved plan.

## What each AI can do in yourOS

Different tools support different features. Start with whichever account you already have.

| Integration | Chat | Background jobs | Second-opinion reviews | Account needed |
|---|---|---|---|---|
| **Claude Code** | Yes, with images and guarded tools | Starts and runs parallel jobs in isolated copies | Yes | Claude subscription (API key optional) |
| **Antigravity** (Gemini) | Yes, chat and planning | No (chat only) | In chat; Review Gate needs a supported Gemini CLI account | Google AI Pro or Ultra plan |
| **Gemini CLI** | Yes, chat and planning | Can continue jobs where configured | Yes | Gemini Code Assist Standard or Enterprise |
| **Gemini API** | Yes, chat, planning, and images | No (chat only) | In chat; Review Gate needs a supported Gemini CLI account | Optional Gemini API key (metered) |
| **Codex CLI** | Yes, chat, planning, and images | Can continue any job (new jobs start with Claude Code) | Yes | ChatGPT subscription sign-in |

## How it works

yourOS runs on your own computer with no yourOS account required, no cloud data storage, and zero telemetry. You open it in your browser at `https://localhost:8000` (`http://localhost:8000` on Windows; protected by Host-header validation to block cross-origin DNS rebinding requests on localhost). Optional iOS push notifications use a minimal stateless push relay (`push.getyouros.com`) that forwards only fixed generic event codes with zero chat text or private details.

All of your personal data (settings, chat history, specs, drafts, and local task state) lives in `~/.youros/` (owner-only `0700` directory with `0600` credential files; on Windows, `%USERPROFILE%\.youros` with a Windows access list instead), outside the repository directory. Pulling updates never touches your data. Nothing leaves your machine except messages sent to the AI provider you selected, requests to optional external tools you explicitly connect and enable, web searches you trigger, and automatic update checks. See [PRIVACY.md](PRIVACY.md) for the full breakdown.

Icons and UI fonts (Inter and Material Symbols Outlined) are bundled locally inside the app, so startup works offline and makes zero requests to Google Fonts.

## Install

You need **Python 3.11 or newer**, **Node 22 or newer** (22.12+ or 20.19+), `curl`, and `git`. Installing yourOS does not require Homebrew. yourOS runs on macOS, Linux, and Windows. Native Windows support is new, and some sensitive owner-approval actions (credential changes, review approvals, and sensitive settings) currently require macOS.

### On macOS

Make sure Python 3.11+ ([python.org](https://python.org/downloads)) and Node 22+ ([nodejs.org](https://nodejs.org)) are installed, then run:

```bash
git clone https://github.com/torimeyer/youros.git ~/youros
cd ~/youros
./install.sh
```

On macOS, `install.sh` sets up `ostk` (if not already installed), creates the Python virtual environment in `api/.venv`, builds the frontend in `app/`, seeds `~/.youros/settings.json` without overwriting existing settings, configures background `launchd` agents so the backend recovers automatically, and adds the `youros` and `youros-update` commands to your shell config.

### On Linux

First install the basic prerequisites with your system package manager.

Ubuntu or Debian:

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates python3 python3-venv python3-pip nodejs npm
```

Fedora:

```bash
sudo dnf install -y git curl ca-certificates python3 python3-pip nodejs npm
```

Arch:

```bash
sudo pacman -Sy --noconfirm git curl ca-certificates python python-pip nodejs npm
```

Then clone and run the installer:

```bash
git clone https://github.com/torimeyer/youros.git ~/youros
cd ~/youros
./install.sh
```

If your Linux distribution ships a Python older than 3.11 or Node older than 22 (or 20.19), install newer versions first (for example with `pyenv` and `nvm`):

```bash
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash
source ~/.bashrc
nvm install 22
```

For contributors who already have a GitHub SSH key set up: `git clone git@github.com:torimeyer/youros.git ~/youros`

### On Windows

Native Windows support is new. yourOS installs and runs in PowerShell, with no WSL2 needed.

Install the prerequisites with `winget`, then close PowerShell and open it again so it can find them:

```powershell
winget install --id Git.Git -e
winget install --id Python.Python.3.13 -e
winget install --id OpenJS.NodeJS.LTS -e
```

Then clone and run the installer. `-ExecutionPolicy Bypass` lets this one script run without changing your Windows settings:

```powershell
git clone https://github.com/torimeyer/youros.git "$HOME\youros"
cd "$HOME\youros"
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Or use the one-liner, which downloads the same script from GitHub:

```powershell
irm https://getyouros.com/install.ps1 | iex
```

Open a new PowerShell window afterwards and run `youros`. It opens `http://localhost:8000` in your browser.

`install.ps1` accepts `-WithClaudeHooks` (track agents from every Claude Code session), `-WithoutAutoStart` (do not start the backend automatically when you sign in), and `-Help`.

If you prefer [WSL2](https://learn.microsoft.com/en-us/windows/wsl/install), that works too: open your Ubuntu terminal, follow the **Ubuntu or Debian** steps under **On Linux** above, run `youros`, and open `http://localhost:8000` in your Windows browser.

### Subagent tracking in other repositories (optional)

When you spawn Claude Code subagents, yourOS can register them on its **Agents** page so you have one dashboard for in-flight AI work. By default, tracking only activates inside the `yourOS` repository itself. To track work in other repositories, pick whichever scope fits your workflow:

| Scope | Command | Behavior |
|---|---|---|
| **Per-repo** | `cd some-project && youros-track` | Enables persistent tracking in that repository by writing `.claude/settings.local.json`. Run `youros-track --remove` to reverse it. |
| **Per-session** | `cd some-project && youros-claude` | Launches a single tracked Claude Code session and cleans up on exit, leaving subsequent plain `claude` runs untracked. |
| **Machine-wide** | `./install.sh --with-claude-hooks` | Installs a hook in `~/.claude/hooks/register-agent.sh` so every Claude Code session on your machine reports to yourOS. `./uninstall.sh` removes it. On Windows, run `install.ps1 -WithClaudeHooks` instead. |

All three options point at `~/.youros/hooks/register-agent.sh`, which `install.sh` stages automatically.

### Building the native macOS desktop app locally (Apple Silicon, contributors)

Ready-to-run signed and notarized `.dmg` releases for Apple Silicon are available on [GitHub Releases](https://github.com/torimeyer/youros/releases/latest) (latest: [v5.19.2](https://github.com/torimeyer/youros/releases/download/v5.19.2/yourOS-v5.19.2-arm64.dmg)). Contributors on Apple Silicon (`arm64`) running macOS 14 or newer with Xcode (or the Swift 5.10+ command line toolchain), Node 22+, and [`uv`](https://docs.astral.sh/uv/) can also assemble and test the standalone `.app` and `.dmg` locally:

```bash
# Isolated development build (com.getyouros.desktop.dev on port 18765;
# stores state under ~/Library/Application Support/yourOS-Dev/ and never
# touches a live ~/.youros/ workspace or port 8000)
bash scripts/build-mac-app.sh --mode dev --skip-dmg --out /tmp/youros-mac-dev

# Internal QA .app + .dmg package (reusing an existing assembled runtime for fast iteration)
bash scripts/build-mac-app.sh --mode internal --out /tmp/youros-mac-internal
```

`scripts/build-mac-app.sh` compiles `app/dist` and the native Swift shell, bundles a relocatable Python 3.13 runtime without Homebrew dynamic library links, enforces a secret-file exclusion check, and signs every embedded Mach-O binary under Hardened Runtime. Public release builds (`--mode public-release`) enforce hard release gates requiring explicit `ostk` redistribution approval, a `Developer ID Application` certificate, and Apple notarization.

## Start, Stop, Update, and Uninstall

### Start

Open a new terminal window so your shell picks up the installed aliases, then run:

```bash
youros
```

Or directly from the repository directory:

```bash
./start.sh
```

On Windows, run `youros`, or from the repository folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

Your browser opens automatically to `https://localhost:8000` (or `http://localhost:8000` on Windows, or if local TLS certificates were skipped).

For active frontend development with Vite hot reload, run the backend and frontend in separate terminals instead:

```bash
scripts/dev-backend.sh      # FastAPI backend on https://127.0.0.1:8000
scripts/dev-frontend.sh     # Vite dev server on https://localhost:3010
```

### Stop

```bash
./stop.sh
```

On macOS (`launchd`) and in dev mode (`backend_watchdog.sh`), a supervisor restarts `uvicorn` automatically if it exits unexpectedly, so pressing `Ctrl+C` alone can leave port `8000` running. `./stop.sh` unloads the supervisor cleanly before stopping ports `8000` and `3010`.

On Windows:

```powershell
youros-stop
```

Or from the repository folder, `powershell -ExecutionPolicy Bypass -File .\stop.ps1`.

### Update

```bash
youros-update
```

Or from inside the repository:

```bash
cd ~/youros
./update.sh
```

`update.sh` pulls the latest code, refreshes Python and Node dependencies, rebuilds the frontend, and upgrades `ostk` when a newer release is available. Your data in `~/.youros/` is never modified by updates.

On Windows, `youros-update` works too, or run `powershell -ExecutionPolicy Bypass -File .\update.ps1` from the repository folder.

### Uninstall

```bash
./uninstall.sh
```

Stops running processes and removes build artifacts created by `install.sh` (`api/.venv`, `app/node_modules`, `app/dist`, `.mcp.json`, `launchd` plists, and the `youros`, `youros-update`, `youros-track`, and `youros-claude` shell aliases) while preserving `~/.youros/` so re-running `./install.sh` restores your workspace immediately.

To wipe everything including `~/.youros/` (permanently deletes local user data), `ostk`, and the localhost certificate:

```bash
./uninstall.sh --purge
```

Prompts before each destructive step (pass `--yes` to skip confirmation prompts). Remove the cloned repository folder itself with `rm -rf ~/youros` when finished.

On Windows, run one of these from the repository folder. The first keeps your data, and the second also deletes it after asking (add `-Yes` to skip the questions):

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1 -Purge
```

## First Run

Opening yourOS for the first time launches a three-step setup wizard:

1. **Connect:** Automatically detects your **Claude Code**, **Antigravity** / **Gemini CLI**, and optional **Codex** CLI sign-ins, lets you optionally paste Anthropic or Gemini API keys, and checks `ostk` kernel and `HUMANFILE` signature health.
2. **Tracking:** Lets you choose whether background agent tracking stays scoped to `yourOS`, per-project (`youros-track`), or machine-wide.
3. **Personalize:** Sets your display name, names your OS instance (for example `alexOS` or `samOS`), and picks Light or Dark mode.

## What's Inside

- **Dashboard:** Smart focus card, daily summary, session diff ("What Changed"), and quick launch actions.
- **Chat:** Multi-tab chat across Claude, Gemini (Antigravity, Gemini CLI, or API), and Codex with guarded tool execution, file and image attachments, and quick task creation.
- **Specs:** Draft specs, promote approved designs, and decompose specs directly into dependency-ordered tasks.
- **Tasks:** Priorities (`P0` to `P3`), labels, dependency graphs (`blocks` / `needs`), pre-flight context briefings, duplicate health checks, and attributed git commits.
- **Agents:** Run parallel Claude Code background agents, with separate git worktrees for jobs that edit files, continue a job with Gemini, monitor live progress, delegate tasks, and edit `Agentfile` recipes.
- **Pre-merge Review Gate & Visual Sign-off:** Run an optional independent code review from another AI before merging, inspect inline line-by-line diff hunks, confirm each requirement visually, and capture optional local-only UI preview screenshots from your loopback dev server.
- **Webhook Triggers & Scoped Secret Proxy:** Trigger local tasks from signed HMAC-SHA256 webhooks (defaulting to creating tasks rather than running agents automatically) and keep raw API tokens out of agent prompts, transcripts, and env vars using an allowlisted HTTPS secret proxy.
- **Agent & Chat Permissions:** Parallel background work runs with an autonomous default so agents can complete multi-step tasks without blocking, with an option in **Settings > Agent & Chat Permissions** to ask before commands or edits. Built-in shell and email tools in chat always ask for a one-time confirmation before running.
- **Ideas:** Fast thought capture with automatic topic clustering and one-click promotion into tasks.
- **Activity & Safe Undo:** Chronological history of agent runs, commits, specs, and task milestones, plus Safe Activity Undo to preview a secret-redacted diff and cleanly revert supported agent commits or chat file edits (refuses to run if you have uncommitted edits or merge commits, and aborts automatically on conflicts).
- **Files:** Browse workspace files with in-app markdown and code previews.
- **Breakroom:** Lightweight arcade mini-games tucked into the bottom bar while background agents finish a test suite or build.
- **Usage & Cost Tracking:** Honest 4-bucket usage and billing visibility broken down by model and agent run.
- **Settings:** Theme and accent customization, model defaults, Agent & Chat Permissions, provider credentials, MCP servers, backup/restore, and integration toggles.

## ostk Integration

yourOS is built directly on [ostk](https://ostk.ai), a local coordination kernel for AI agents and human operators:

| ostk Command | yourOS Surface |
|---|---|
| `ostk work add / close / list / pull / edit` | Tasks page |
| `ostk work link / unlink` | Task dependency graph (`blocks` / `needs`) |
| `ostk work activate` | Task pre-flight context briefings |
| `ostk work show --radiate` | Delegation view on Agents page |
| `ostk work capture / triage` | Ideas capture and clustering |
| `ostk work compounds` | Smart focus card on Dashboard |
| `ostk doc draft / promote / decompose` | Specs workflow |
| `ostk agentfile` | Agent templates and Agentfile editor |
| `ostk spawn / interact / session` | Background agent supervision |
| `ostk handoff / context-store / context-restore` | Session handoffs and tiered context memory |
| `ostk commit` / `ostk trace` | Attributed git commits and lineage history |
| `ostk search / recall` | Command palette (`Cmd+K`) and memory search |
| `ostk session-history / show` | Activity feed and system status |
| `ostk bail` | Portable workspace backup and restore (`scripts/youros-bail.sh`) |
| `ostk boot / inspect` | Runtime health and `HUMANFILE` trust checks |

## Keyboard Shortcuts

| macOS | Windows and Linux | Action |
|---|---|---|
| `Cmd+K` | `Ctrl+K` | Command palette and workspace search |
| `Cmd+L` | `Ctrl+L` | Toggle chat panel |
| `Cmd+N` | `Ctrl+N` | Create a new task |
| `Cmd+Shift+K` | `Ctrl+Shift+K` | Quick capture |
| `Cmd+1` to `Cmd+8` | `Ctrl+1` to `Ctrl+8` | Jump between workspace pages |

Some browsers keep a few of these, such as `Ctrl+N`, for themselves.

## Connecting AI Providers and Integrations

- **Claude Code, Gemini, and Codex (subscription-first, no API key required):** yourOS runs your own installed CLIs and connected accounts: Claude Code (`@anthropic-ai/claude-code`), Gemini via [Antigravity](https://antigravity.google/download) or Gemini CLI (with a Gemini Code Assist license), and optional Codex CLI via Sign in with ChatGPT. All three support guarded chat execution (Antigravity remains read-only in chat). Background agents run on Claude Code, and you can continue a job with Gemini if Gemini CLI is installed. yourOS detects active CLI sessions automatically during setup and in **Settings**.
- **API Keys (optional, never a silent fallback):** You can paste an Anthropic API key or Gemini API key directly in **Settings** (or copy `api/.env.example` to `api/.env`). API keys are optional and are never used as a silent fallback if your subscription cannot answer unless you explicitly opt in under Settings.
- **Google Cloud / Vertex AI:** If you have `gcloud auth application-default login` configured locally, Gemini calls can authenticate through Application Default Credentials without a separate API key.
- **Google OAuth (optional):** To sign in with your own Google OAuth client, create a Web Application OAuth 2.0 Client ID in [Google Cloud Console](https://console.cloud.google.com/apis/credentials), add `http://localhost:8000/api/auth/google/callback` as an authorized redirect URI, and add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` to `api/.env` (see `api/.env.example`) or upload credentials in **Settings**.
- **Atlassian (Jira & Confluence, optional):** Connect via OAuth in **Settings > Atlassian**. Setup and permission details live in [docs/integrations/atlassian.md](docs/integrations/atlassian.md).

## Pre-commit Test Hook

Contributors can install a fast git pre-commit hook that runs `pytest`, `vitest`, and `tsc -b` only against staged files:

```bash
scripts/install-git-hooks.sh
scripts/install-git-hooks.sh --status
scripts/install-git-hooks.sh --uninstall
```

Any existing local pre-commit hook is preserved as `.git/hooks/pre-commit.local` and executed first.

## Troubleshooting

Run `scripts/youros-doctor.sh` (on Windows, `youros-doctor`) for an automated health check with exact fix commands, or see [docs/recovery.md](docs/recovery.md) to back up and restore your workspace with `scripts/youros-bail.sh`.

- **Icons render as text labels (`home`, `checklist`, `drag_indicator`):** The Material Symbols font failed to load, usually from a stale browser cache after an update. Hard refresh with `Cmd+Shift+R` (macOS) or `Ctrl+Shift+R` (Windows and Linux). If needed, rebuild the frontend with `cd app && npm run build` and restart.
- **`localhost:8000` still responds after closing the terminal:** `launchd` (macOS) or `backend_watchdog.sh` keeps the backend alive in the background. Run `./stop.sh` to shut everything down cleanly.
- **Windows says running scripts is disabled:** Use `powershell -ExecutionPolicy Bypass -File .\install.ps1` (and the same form for the other `.ps1` scripts).
- **Port 8000 is already in use:** Run `./stop.sh`. If another process is still bound to port 8000, run `lsof -nP -iTCP:8000 -sTCP:LISTEN` to inspect it (on Windows, `Get-NetTCPConnection -LocalPort 8000 -State Listen`).
- **`ostk` reports an invalid `HUMANFILE` signature:** Run `ostk boot` in your terminal to inspect trust status and re-sign your `HUMANFILE` after local edits, then click **Re-check** in Onboarding or Settings.

## What you can do today

Run natively on macOS, Linux, and Windows 10 and 11, chat with Claude, Gemini, or Codex, reuse chat rules and connect tools, open every AI chat in one chat list with Continue here, follow live Steps checklists, and search older chats with Recall, turn specs into tasks, run Claude Code agents in parallel, review changes line by line before merging with an independent second opinion from another AI and optional local preview screenshots, trigger tasks from signed webhooks, keep tokens out of agent prompts with a scoped secret proxy, and track usage and costs.

## License

**yourOS** is MIT licensed (see [LICENSE](LICENSE)). It uses `ostk` ([ostk.ai](https://ostk.ai)), which is free to use under its own separate license, not open source yet.

## Contributing: why some internal identifiers still say "myos"

Before open-sourcing as **yourOS**, early internal prototypes used the working codenames `toriOS` and `myos`. User-facing paths (`~/.youros/`, `com.youros.*` launchd agents, and the `youros*` CLI commands) all use `youros`, while a handful of low-level engineering identifiers keep `myos` for backward compatibility:

- `MYOS_*` environment variables used by test harnesses and daemon tuning
- `myos.*` browser `localStorage` keys (renaming would reset saved UI preferences)
- `/api/health` returning `{"service":"myos-api"}` (checked by smoke tests and watchdogs)
- `BACKEND_SESSION_PREFIX = "myos-api-"` for internal `ostk` API session directories

See [CONTRIBUTING.md](CONTRIBUTING.md) to set up a local development environment and run the test suites.
