# Privacy: what stays on your laptop and what leaves

yourOS is a local-first workspace that runs on your own computer with no yourOS account, no cloud data storage, and zero telemetry. AI requests go only to the providers you connect. Optional iOS push notifications use a minimal push relay with short-lived in-memory rate limiting (`push.getyouros.com`) that forwards only fixed generic event codes (never chat text, task titles, or private content).

---

## 1. What lives on your laptop

All user data is stored in `~/.youros/` (owner-only `0700` directory; credential and token files are owner-only `0600`) and never committed to the repo. Local credential files rely on operating-system owner-only file permissions (`0600`) rather than a separate local encryption layer, except Atlassian tokens, which yourOS saves with `ostk secret` (the macOS keychain on a Mac). The files and what they contain:

| File or folder | What it holds |
|---|---|
| `~/.youros/settings.json` | Theme, model preference, API keys, Gemini OAuth tokens |
| `~/.youros/chatgpt_sign_in.json` | ChatGPT OAuth tokens for Codex (owner-only `0600`; yourOS keeps its own sign-in. Setup checks whether a Codex CLI sign-in file exists, but does not use its credentials) |
| `~/.youros/codex-home/` | Isolated `CODEX_HOME` folder (`0700`) used when running Codex chat (Codex's own OS shell, file, and browser tools remain disabled; guarded actions run through yourOS's approval-gated tool executor) |
| `~/.youros/github_token.json` | Your GitHub personal access token |
| `~/.youros/google_token.json` | Google Drive/Calendar/Gmail OAuth tokens |
| `~/.youros/google_credentials.json` | Google OAuth app credentials |
| `~/.youros/slack_workspaces/{team_id}.json` | Slack workspace tokens |
| `~/.youros/atlassian.json` | Atlassian site URL and email |
| `~/.youros/specs/` | Your spec files |
| `~/.youros/drafts/` | Draft documents |
| `~/.youros/reviews/` | Local pre-merge review records for optional independent code review (checked requirements, findings, outcomes, recorded overrides, and optional local UI preview screenshots). Records stay on disk; on later revision rounds, only structured prior findings (file, line, and message) are included for the reviewer |
| `~/.youros/webhooks.json` | Webhook trigger definitions and per-trigger HMAC-SHA256 signing secrets (owner-only `0600`) |
| `~/.youros/secret_proxy_rules.json` | Scoped secret proxy allowlist rules mapping keychain credentials to explicit HTTPS hosts (owner-only `0600`) |
| `~/.youros/logs/secret-proxy.jsonl` | Local audit log of scoped secret proxy requests (timestamps, rule, target host, and status; never raw token values) |
| `~/.youros/plans/` | Live `task.md` progress checklists under `chat/<hash>/task.md` and `agent/<hash>/task.md` |
| `~/.youros/usage_ledger.db` | Local SQLite usage ledger and locally observed quota window snapshots (plus `usage_ledger.lock`; no prompts, replies, or credentials) |
| `~/.youros/cache/conversations.db` | Search index of what was said in your saved Claude Code conversations (owner-only `0600`; built from `~/.claude/projects/`, never sent anywhere, and safe to delete because it rebuilds itself) |
| `~/.youros/upgrade_cache.json` | Cached version-check result (1-hour TTL) |
| `~/.youros/remote_devices.json` | Paired phone device records and hashed session identifiers (owner-only `0600`) |
| `~/.youros/push_subscriptions.json` | Optional browser Web Push and iOS Apple Push registrations tied to paired devices (owner-only `0600`) |

On Windows, the folder is `%USERPROFILE%\.youros`. Windows does not use `0700` or `0600` permissions, so yourOS sets a Windows access list on the folder instead (`api/services/secret_files.py`): inherited access is removed, and only your user account, the Windows SYSTEM account, and local Administrators are granted access. Files inside inherit that list. It is applied once, when the backend starts. If Windows refuses the change, yourOS logs a warning and still starts.

The repo directory holds code, configuration, and ostk state in `.ostk/`. Local fleet metrics (agent run history, token counts, and savings summaries) stay strictly on disk in `~/.youros/` and `.ostk/` with zero outbound telemetry. The pre-commit hook in this repo blocks any accidental commit of session content.

### Local task plans: retention and deletion

Multi-step chats and background agents keep live progress checklists in `~/.youros/plans/chat/<sha256-tab-id>/task.md` and `~/.youros/plans/agent/<sha256-agent-key>/task.md`. Deleting a chat tab deletes its matching `chat/<hash>/task.md` file immediately, and clearing chat history removes all `chat/*/task.md` files. Background agent checklists stay locally under `~/.youros/plans/agent/` until removed or purged with `./uninstall.sh --purge`.

### Local usage ledger, quota snapshots, and export controls

- **SQLite usage ledger (`~/.youros/usage_ledger.db`):** stores normalized token counts, model and runtime names, project folder attribution, and local dollar estimates. Conversation text, prompts, replies, and credentials are never copied into the ledger.
- **Quota snapshots:** the `usage_quota_snapshots` table stores locally observed runtime rate limits (such as Codex 5-hour and 7-day `rate_limits` windows scoped by account key, live local Claude CLI `rate_limit_event` windows, and active Claude `quotaLimits` cooldown notices) plus per-model rolling 5-hour and 7-day request counts, all computed locally in `~/.youros/usage_ledger.db` without scraping provider accounts externally.
- **Per-source exclusions and clearing:** under **Usage → History → Local usage sources**, you can toggle local session ingestion on or off individually for **Claude Code history**, **Codex history**, and **Gemini and Antigravity history**, or click **Clear imported usage data** to wipe imported external records while leaving your original CLI session files untouched.
- **Local export controls:** download filtered usage reports directly to your computer in **CSV** or **Markdown** format, scoped by your selected time period, scope, provider, type, project, search filter, and ledger revision.

### Local security boundaries

- **Host-header protection:** The local backend validates the HTTP `Host` header on every HTTP request and WebSocket handshake (`api/services/host_guard.py`) to block cross-origin DNS rebinding requests against `localhost`.
- **Separate git worktrees:** Parallel background agents that edit files run in separate git worktrees to prevent branch collisions. Git worktrees keep branches and working directories separate; they are a git isolation mechanism, not OS-level containment.

Code references: `api/services/youros_paths.py`, `api/services/secret_files.py`, `api/services/host_guard.py`, `api/services/settings_store.py`, `api/services/codex_provider.py`, `api/services/chatgpt_sign_in.py`, `api/services/github.py`, `api/services/google_auth.py`, `api/services/slack.py`, `api/services/atlassian.py`.

---

## 2. What leaves your laptop

### Chat

When you send a message, the text goes to whichever model provider you picked in Settings:

- **Claude via Claude Code** (default): message is sent to the local Claude Code process, which uses your existing Claude subscription. No API key is stored by yourOS.
- **Gemini via Antigravity**: message is sent to Google's own Antigravity program on your computer, which uses your existing Google plan. yourOS never reads its sign-in. In chat, Antigravity remains read-only with every tool turned off, so it cannot open files, run commands, or browse.
- **Gemini via Gemini CLI**: message is sent to the local Gemini CLI process using your existing Google login. No API key is stored by yourOS. Tool execution follows your workspace policy and stays read-only in Plan mode or sealed/locked workspaces.
- **Codex via Codex CLI / ChatGPT plan**: message is sent to your locally installed `codex` CLI (`codex app-server`) authenticated with your ChatGPT plan sign-in (`~/.youros/chatgpt_sign_in.json`, `0600`) and goes to OpenAI (`api.openai.com`) only when you pick Codex (or approve cross-model delegation to Codex). In chat, Codex runs inside its own `0700` settings folder (`~/.youros/codex-home/`) in a read-only sandbox with Codex's own OS shell, file, plugin, and browser tools turned off. On tool-enabled chat turns (and never in Plan mode, sealed/locked workspaces, or read-only broadcasts), Codex can invoke allowlisted yourOS tools through yourOS's guarded tool executor with one-time in-app approval gates for risky actions. If a background agent runs on Codex, it works in an isolated git worktree (to prevent branch collisions).
- **Anthropic API key**: message is sent to `api.anthropic.com` using the key you pasted.
- **Gemini API key or OAuth**: message is sent to Google's Gemini API, with guarded tool execution routed through yourOS's tool executor and approval gates on tool-enabled turns (disabled in Plan mode and sealed/locked workspaces).

When you switch models in a chat, the new model receives your recent messages (up to 20, within a size limit), including what the other model said. yourOS tells you this the first time. Cross-model delegation (asking another AI provider to help via `delegate_to_model`) requires one-time in-app approval before sending context to a different provider, unless you explicitly turn on automatic cross-model delegation in Settings.

yourOS stores your conversations in the local chat history in `~/.youros/`. The browser or iOS Companion app also keeps a short local cache of recent chat messages on the device for fast reload (scoped per Mac and cleared when you disconnect or switch Macs). Claude Code, Antigravity, Gemini CLI, and Codex also keep their own history on your computer and with their companies. The chat list reads the chats those apps used in the last day so you can open them in yourOS. Outside chats stay read-only and are sent nowhere, except to your own phone if you paired it with full control. yourOS only copies recent messages into a local yourOS chat when you press **Continue here**, and nothing goes to an AI provider until you send your next message. Deleting a chat in yourOS does not delete those copies.

**API keys are never used by surprise.** If your plan can't answer, yourOS says so and stops, unless you turn on "Use my API key if my plan can't answer" in Settings.

### Independent code review (optional)

Independent code review before merge is off by default. When you turn it on in Settings, yourOS runs your chosen reviewer provider (OpenAI for Codex, Anthropic for Claude, or Google for Gemini) against a temporary read-only folder containing the git diff, structured requirements, sanitized test results, and tracked files at the reviewed commit. Chat transcripts, handoff notes, commit messages, and `.ostk/` files are excluded. Review records stay on disk under `~/.youros/reviews/`; on later revision rounds, only structured prior findings (file, line, and message) are included for the reviewer. Before anything is sent to the reviewer provider, local secret scanning checks the diff, requirements, test results, and every file in the review folder, and stops the review immediately if a possible secret is detected.

### Optional local UI preview screenshots

When you enable local UI preview capture for pre-merge review, yourOS uses a local headless browser restricted to the loopback preview origin you configure (blocking external requests and yourOS API routes). Preview screenshots are stored strictly locally under `~/.youros/reviews/` and are never sent to external AI providers.

### Approving sensitive changes

Starting in version 5.19.1, yourOS requires native owner verification on your computer before changing credentials, proxy rules, webhook settings, tool servers, review policies, full-control phone pairing codes, or granting full control to a paired phone. Phones can never add tool servers. Signing trust files and approving review decisions also require verification. On macOS, yourOS prompts for Touch ID or your Mac password. In the Windows desktop app, yourOS prompts for Windows Hello or your verified local Windows password. In the Linux `.deb` desktop app, yourOS prompts for your current-user Linux password via Polkit. Headless servers, terminal-only Windows or Linux installs without the desktop approval helper, and Linux `.AppImage` installs without the host Polkit policy fail closed, so these sensitive actions remain unavailable there.

In **Settings → Preferences → Owner approvals** (shown as **Mac approvals** on macOS), you can authorize one action in advance. Any local app or agent can use it for any matching target. The permission ends after one attempt, five minutes, revocation, or a backend restart.

### Webhook triggers

Incoming webhook triggers are off until you create one. Each trigger requires a per-trigger HMAC-SHA256 signature on incoming deliveries (`~/.youros/webhooks.json`, `0600`). Webhooks work for local tools on your computer or through tunnels and private networks you explicitly configure, and default to creating tasks rather than running agents automatically.

Generic webhook requests must include a signed timestamp within five minutes of the Mac’s clock. yourOS stores hashes of request bodies and delivery IDs to detect repeat deliveries for ten minutes on generic triggers and 24 hours on GitHub triggers. [Update a webhook sender](https://github.com/torimeyer/youros/blob/main/SECURITY.md#webhook-sender-migration).

### Scoped secret proxy

The optional scoped secret proxy (`~/.youros/secret_proxy_rules.json`, `0600`, audited locally in `~/.youros/logs/secret-proxy.jsonl`) keeps raw API tokens out of agent prompts, transcripts, environment variables, and HTTP responses. It injects keychain headers only on requests to explicitly allowlisted HTTPS hosts on port 443 with redirects disabled. It is a workflow guardrail to prevent accidental token leakage, not OS-level container isolation.

### Web search in chat

When chat runs a web search tool call, yourOS sends the search query to DuckDuckGo (`https://html.duckduckgo.com/html/`). No API key or account token is sent with the query. This only happens when chat actively runs a web search.

### Optional GIF search (Giphy)

GIF search in chat is optional and only contacts Giphy (`api.giphy.com`) when you explicitly configure your own `GIPHY_API_KEY` environment variable and search for a GIF. When `GIPHY_API_KEY` is not set, no requests are sent to Giphy.

### Connected tools

When you ask yourOS to do something that requires a connected tool (read a GitHub issue, check your calendar, search Slack), the request goes to that tool's own API:

- GitHub: `api.github.com`
- Google (Drive, Calendar, Gmail): `*.googleapis.com`
- Slack: Slack's API
- Atlassian: `api.atlassian.com` or your own Atlassian site

When daily briefings are enabled in Settings (the default), startup pre-generation may read today's Google Calendar events if Google is connected. Turning briefings off in Settings disables that startup fetch.

Chat cannot use connected services or external MCP tools until you switch on "Allow in chat" for that tool in Settings; once allowed, chat can send requests to that tool's service, and those requests leave your laptop the same way. Built-in high-risk mutating tools (`send_email`, `delete_emails`, `run_command`, `chat_monitor`, plus file and git edits `write_file`, `edit_file`, and `git_commit` when running in "ask before edits" mode) require explicit in-app approval before acting.

### Pages chat opens for you

When chat reads a web page for you, yourOS contacts that page's own address directly (`api/services/tool_executor.py:_web_fetch`).

### Jira and Confluence checks in work mode

Work mode is off by default. If you turn it on and connect Atlassian, yourOS checks your Jira tickets and recent Confluence pages every 5 minutes so it can notify you of changes (`api/services/atlassian_sync.py`).

### Settings sync between your own computers

This is off until you set it up. Once it is on, yourOS checks the git location you chose for newer settings each time it starts (`api/services/settings_sync.py`). Settings sync excludes API keys, tokens, and passwords, and never overwrites local MCP tool servers or review policies without approval.

### Automatic startup upgrade check

On backend startup (and when you open the Settings upgrade panel), yourOS runs an automatic upgrade check for `ostk` and `yourOS` releases (querying `api.github.com/repos/os-tack/ostk.ai/releases/latest` and git remote tags). The result is cached in `~/.youros/upgrade_cache.json` for one hour. No personal data or installation details are sent outbound in that request.

### Optional iOS Companion & push notifications

When you pair the optional iOS Companion app (`com.getyouros.companion`) with your Mac, the iPhone talks directly to your Mac's private HTTPS remote address over your own private network (such as Tailscale Serve), and stores its pairing session credential in the iOS Keychain (`WhenUnlockedThisDeviceOnly`). Your Mac never sends chat messages, tasks, specs, or repo data to any yourOS server.

If you opt in to iOS push notifications, the iPhone registers its Apple Push Notification service (APNs) token with a minimal push relay with short-lived in-memory rate limiting (`push.getyouros.com`, verified with Apple DeviceCheck) to receive a device-bound relay credential. The relay keeps only hashed device identifiers and hashed client IPs in memory for up to one hour for rate limiting, and stores no message text or logs of tokens. When your Mac triggers a notification, it strips all private details locally and sends only a fixed generic event code (`approval_needed`, `agent_done`, `agent_error`, `agent_attention`, or `test`) to the relay, which forwards a generic alert to Apple APNs. Revoking or disconnecting a phone removes its session and push registrations immediately.

### UI fonts and icons

The app bundles its text font (Inter) and icon font (Material Symbols Outlined) locally. Startup makes zero requests to Google Fonts (`fonts.googleapis.com` or `fonts.gstatic.com`).

### Telemetry and local fleet metrics

**There is no telemetry.** No usage analytics, no crash reports, no error tracking. Local fleet metrics (agent run counts, token usage, and cost savings) are calculated and stored strictly on disk on your laptop and are never sent off your machine. The codebase was searched for posthog, mixpanel, segment, amplitude, sentry, and datadog. None are present. The app's own in-app Privacy Policy page (`app/src/pages/PrivacyPolicy.tsx`) states the same.

---

## 3. Disconnecting a tool

Disconnecting a tool removes the stored credential immediately. Here is what actually happens for each provider, based on the code:

**GitHub** (`api/services/github.py:disconnect`): deletes `~/.youros/github_token.json` and clears the in-memory token cache. Subsequent API calls fail immediately. No call is made to GitHub to invalidate the token server-side; if you want that, revoke the PAT in your GitHub account settings.

**Slack** (`api/services/slack.py:disconnect`): deletes the per-workspace JSON file at `~/.youros/slack_workspaces/{team_id}.json`. Disconnecting all workspaces removes all files in that directory.

**Atlassian** (`api/services/atlassian.py:disconnect`): deletes `~/.youros/atlassian.json` and overwrites the matching entries in your macOS keychain (access token, refresh token, PAT) with empty values via `ostk secret`.

**Google Drive/Calendar/Gmail** (`api/services/google_auth.py`): on token refresh failure Google marks the token revoked and sets a `revoked: true` flag in `~/.youros/google_token.json`. The code also calls `https://oauth2.googleapis.com/revoke?` to invalidate the token at Google's server.

**Google AI (Gemini OAuth)** (`api/routers/secrets.py:disconnect_google`): clears `gemini_oauth_access_token`, `gemini_oauth_refresh_token`, and `gemini_auth_method` to empty strings in `~/.youros/settings.json`.

**Codex / ChatGPT plan** (`api/services/chatgpt_sign_in.py:sign_out`): calls `https://auth.openai.com/api/accounts/oauth/revoke` to revoke the refresh token at OpenAI and removes the OAuth tokens and account email from `~/.youros/chatgpt_sign_in.json` (keeping only an anonymous random installation ID).

Mid-session behavior: the credential is removed from disk immediately when you disconnect. The in-memory cache is also cleared at the same time. Any in-flight request that started before you disconnected may still complete (it already has the token in memory for that request), but no new requests will be made with the old credential.

---

## 4. Data flow at a glance

```
Your keyboard
     |
     v
yourOS frontend (localhost:8000, or localhost:3010 in dev)
     |
     v
yourOS backend (localhost:8000; Host-header validated against DNS rebinding)
     |
     +---> model provider API (chat text when you send a message, plus optional code review when enabled)
     |       Claude: Anthropic (via local Claude Code CLI or API key)
     |       Gemini: Google (via Antigravity, Gemini CLI, OAuth, or API key)
     |       Codex:  OpenAI (api.openai.com via local Codex CLI + ChatGPT plan, when you pick Codex)
     |
     +---> html.duckduckgo.com (only when chat runs a web search)
     |
     +---> api.giphy.com (only when GIPHY_API_KEY is configured and you search GIFs)
     |
     +---> connected tool APIs (when you use that tool)
     |       GitHub: api.github.com
     |       Google: *.googleapis.com
     |       Slack:  slack.com
     |       Jira:   api.atlassian.com / your-site.atlassian.net
     |
     +---> api.github.com/repos/os-tack/ostk.ai (automatic startup upgrade check, hourly cache)
     |
     +---> web pages you ask chat to read
     |
     +---> allowlisted HTTPS hosts on port 443 via scoped secret proxy (redirects disabled; only when explicitly configured)
     |
     +---> your own git location (only if you set up settings sync)
     |
     +---> push.getyouros.com -> Apple APNs (only if iOS push notifications are enabled; fixed generic event codes only, zero message text)
     |
     x    (nowhere else)

Credentials:   ~/.youros/ (0700 dir, 0600 secret files; owner-only permissions)
Local guard:   Host-header validation blocks cross-origin DNS rebinding on localhost
Worktrees:     separate git worktrees prevent branch collisions
Fleet metrics: ~/.youros/ and .ostk/ (strictly local on disk)
Fonts & icons: bundled locally in the app (zero Google Fonts requests)
Telemetry:     none
Repo:          code only
```

---

*Verified against the source. Checked files: `api/services/github.py`, `api/services/google_auth.py`, `api/services/slack.py`, `api/services/atlassian.py`, `api/services/settings_store.py`, `api/services/secret_files.py`, `api/services/host_guard.py`, `api/services/codex_provider.py`, `api/services/chatgpt_sign_in.py`, `api/routers/secrets.py`, `api/services/upgrade_check.py`, `api/services/tool_executor.py`, `api/services/briefing.py`, `api/routers/chat.py`, `api/services/chat_providers.py`, `api/services/gemini_cli_provider.py`, `api/services/review_runner.py`, `api/services/review_gate.py`.*
