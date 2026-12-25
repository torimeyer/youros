# Privacy: what stays on your laptop and what leaves

yourOS runs entirely on your own computer.

---

## 1. What lives on your laptop

All user data is stored in `~/.youros/` (owner-only `0700` directory; credential and token files are owner-only `0600`) and never committed to the repo. The files and what they contain:

| File or folder | What it holds |
|---|---|
| `~/.youros/settings.json` | Theme, model preference, API keys, Gemini OAuth tokens |
| `~/.youros/github_token.json` | Your GitHub personal access token |
| `~/.youros/google_token.json` | Google Drive/Calendar/Gmail OAuth tokens |
| `~/.youros/google_credentials.json` | Google OAuth app credentials |
| `~/.youros/slack_workspaces/{team_id}.json` | Slack workspace tokens |
| `~/.youros/atlassian.json` | Atlassian site URL and email |
| `~/.youros/specs/` | Your spec files |
| `~/.youros/drafts/` | Draft documents |
| `~/.youros/upgrade_cache.json` | Cached version-check result (1-hour TTL) |

The repo directory holds code, configuration, and ostk state in `.ostk/`. Local fleet metrics (agent run history, token counts, and savings summaries) stay strictly on disk in `~/.youros/` and `.ostk/` with zero outbound telemetry. The pre-commit hook in this repo blocks any accidental commit of session content.

Code references: `api/services/youros_paths.py`, `api/services/secret_files.py`, `api/services/settings_store.py`, `api/services/github.py`, `api/services/google_auth.py`, `api/services/slack.py`, `api/services/atlassian.py`.

---

## 2. What leaves your laptop

### Chat

When you send a message, the text goes to whichever model provider you picked in Settings:

- **Claude via Claude Code** (default): message is sent to the local Claude Code process, which uses your existing Claude subscription. No API key is stored by yourOS.
- **Gemini via Antigravity**: message is sent to Google's own Antigravity program on your computer, which uses your existing Google plan. yourOS never reads its sign-in. In chat, Antigravity runs with every tool turned off, so it cannot open files, run commands, or browse.
- **Gemini via Gemini CLI**: message is sent to the local Gemini CLI process using your existing Google login. No API key is stored by yourOS.
- **Anthropic API key**: message is sent to `api.anthropic.com` using the key you pasted.
- **Gemini API key or OAuth**: message is sent to Google's Gemini API.

When you switch models in a chat, the new model receives the conversation so far, including what the other model said. yourOS tells you this the first time.

yourOS stores your conversations only in the local chat history in `~/.youros/`. Claude Code, Antigravity, and Gemini CLI also keep their own history on your computer and with their companies. Deleting a chat in yourOS does not delete those copies.

**API keys are never used by surprise.** If your plan can't answer, yourOS says so and stops, unless you turn on "Use my API key if my plan can't answer" in Settings.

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

Chat cannot use any of these tools until you switch on "Allow in chat" for a tool in Settings; once allowed, chat can send requests to that tool's service, and those requests leave your laptop the same way.

### Pages chat opens for you

When chat reads a web page for you, yourOS contacts that page's own address directly (`api/services/tool_executor.py:_web_fetch`).

### Jira and Confluence checks in work mode

Work mode is off by default. If you turn it on and connect Atlassian, yourOS checks your Jira tickets and recent Confluence pages every 5 minutes so it can notify you of changes (`api/services/atlassian_sync.py`).

### Settings sync between your own computers

This is off until you set it up. Once it is on, yourOS checks the git location you chose for newer settings each time it starts (`api/services/settings_sync.py`).

### Automatic startup upgrade check

On backend startup (and when you open the Settings upgrade panel), yourOS runs an automatic upgrade check for `ostk` and `yourOS` releases (querying `api.github.com/repos/os-tack/ostk.ai/releases/latest` and git remote tags). The result is cached in `~/.youros/upgrade_cache.json` for one hour. No personal data or installation details are sent outbound in that request.

### UI fonts

The app loads its text font and icons from Google Fonts (`fonts.googleapis.com` and `fonts.gstatic.com`) at startup. Like any web request, it shows Google your IP address and browser type. It carries none of your yourOS data.

### Telemetry and local fleet metrics

**There is no telemetry.** No usage analytics, no crash reports, no error tracking. Local fleet metrics (agent run counts, token usage, and cost savings) are calculated and stored strictly on disk on your laptop and are never sent off your machine. The codebase was searched for posthog, mixpanel, segment, amplitude, sentry, and datadog. None are present. The app's own in-app Privacy Policy page (`app/src/pages/PrivacyPolicy.tsx`) states the same.

---

## 3. Disconnecting a tool

Disconnecting a tool removes the stored credential immediately. Here is what actually happens for each provider, based on the code:

**GitHub** (`api/services/github.py:disconnect`): deletes `~/.youros/github_token.json` and clears the in-memory token cache. Subsequent API calls fail immediately. No call is made to GitHub to invalidate the token server-side; if you want that, revoke the PAT in your GitHub account settings.

**Slack** (`api/services/slack.py:disconnect`): deletes the per-workspace JSON file at `~/.youros/slack_workspaces/{team_id}.json`. Disconnecting all workspaces removes all files in that directory.

**Atlassian** (`api/services/atlassian.py:disconnect`): deletes `~/.youros/atlassian.json` and clears the matching entries in your macOS keychain (access token, refresh token, PAT). The keychain entries are zeroed out, not just removed, so the memory is overwritten.

**Google Drive/Calendar/Gmail** (`api/services/google_auth.py`): on token refresh failure Google marks the token revoked and sets a `revoked: true` flag in `~/.youros/google_token.json`. The code also calls `https://oauth2.googleapis.com/revoke?` to invalidate the token at Google's server.

**Google AI (Gemini OAuth)** (`api/routers/secrets.py:disconnect_google`): clears `gemini_oauth_access_token`, `gemini_oauth_refresh_token`, and `gemini_auth_method` to empty strings in `~/.youros/settings.json`.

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
yourOS backend (localhost:8000)
     |
     +---> model provider API (chat text only, when you send a message)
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
     +---> fonts.googleapis.com, fonts.gstatic.com (text font and icons)
     |
     +---> web pages you ask chat to read
     |
     +---> your own git location (only if you set up settings sync)
     |
     x    (nowhere else)

Credentials:   ~/.youros/ (0700 dir, 0600 secret files)
Fleet metrics: ~/.youros/ and .ostk/ (strictly local on disk)
Telemetry:     none
Repo:          code only
```

---

*Verified against the source. Checked files: `api/services/github.py`, `api/services/google_auth.py`, `api/services/slack.py`, `api/services/atlassian.py`, `api/services/settings_store.py`, `api/services/secret_files.py`, `api/routers/secrets.py`, `api/services/upgrade_check.py`, `api/services/tool_executor.py`, `api/services/briefing.py`, `api/routers/chat.py`, `api/services/chat_providers.py`, `api/services/gemini_cli_provider.py`.*
