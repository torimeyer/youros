import asyncio
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException

from services import github as github_service
from services import google_auth
from services import slack as slack_service
from services.cli_paths import augmented_subprocess_env, resolve_cli_binary
from services.native_approval import authorize, local_host_phrase
from services.remote_access import is_remote_request
from services.settings_sync import _scrub_url_credentials

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mcp_catalog"])

CATEGORIES: list[dict] = [
    {"id": "all", "label": "All"},
    {"id": "popular", "label": "Popular"},
    {"id": "coding", "label": "Coding & Web"},
    {"id": "cloud", "label": "Cloud & Data"},
    {"id": "productivity", "label": "Productivity & Design"},
]

CATALOG: list[dict] = [
    {
        "name": "GitHub",
        "slug": "github",
        "description": "Access repos, issues, and pull requests",
        "icon": "code",
        "npm_package": "@modelcontextprotocol/server-github",
        "category": "coding",
        "popular": True,
        "requires_auth": True,
        "auth_hint": "Needs a GitHub access key. Create one at github.com/settings/tokens.",
        "auth_ready_hint": "Using your connected GitHub account",
        "env_var": "GITHUB_PERSONAL_ACCESS_TOKEN",
        "input_kind": "secret",
        "input_label": "GitHub access key",
        "input_placeholder": "ghp_...",
    },
    {
        "name": "Context7",
        "slug": "context7",
        "description": "Fetch live, up-to-date documentation for any code library",
        "icon": "menu_book",
        "npm_package": "@upstash/context7-mcp",
        "category": "coding",
        "popular": True,
        "requires_auth": False,
        "env_var": None,
        "input_kind": None,
        "input_label": None,
        "input_placeholder": None,
    },
    {
        "name": "Playwright",
        "slug": "playwright",
        "description": "Control a real browser to inspect, test, and navigate web pages",
        "icon": "web",
        "npm_package": "@playwright/mcp",
        "category": "coding",
        "popular": True,
        "requires_auth": False,
        "env_var": None,
        "input_kind": None,
        "input_label": None,
        "input_placeholder": None,
    },
    {
        "name": "Brave Search",
        "slug": "brave-search",
        "description": "Search the web using Brave",
        "icon": "travel_explore",
        "npm_package": "@modelcontextprotocol/server-brave-search",
        "category": "coding",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Brave Search API key (set BRAVE_API_KEY).",
        "env_var": "BRAVE_API_KEY",
        "input_kind": "secret",
        "input_label": "Brave Search API key",
        "input_placeholder": "BSA...",
    },
    {
        "name": "Firecrawl",
        "slug": "firecrawl",
        "description": "Crawl and convert websites into clean text for research",
        "icon": "public",
        "npm_package": "firecrawl-mcp",
        "category": "coding",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Firecrawl API key from firecrawl.dev/app/api-keys.",
        "env_var": "FIRECRAWL_API_KEY",
        "input_kind": "secret",
        "input_label": "Firecrawl API key",
        "input_placeholder": "fc-...",
    },
    {
        "name": "Sentry",
        "slug": "sentry",
        "description": "Query errors, issues, and performance data from Sentry",
        "icon": "error_outline",
        "npm_package": "@sentry/mcp-server",
        "category": "coding",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Sentry auth token from sentry.io/settings/account/api/auth-tokens.",
        "env_var": "SENTRY_AUTH_TOKEN",
        "input_kind": "secret",
        "input_label": "Sentry auth token",
        "input_placeholder": "sntrys_...",
    },
    {
        "name": "Tavily",
        "slug": "tavily",
        "description": "AI-focused web search and deep research extraction",
        "icon": "manage_search",
        "npm_package": "tavily-mcp",
        "category": "coding",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Tavily API key from app.tavily.com/home.",
        "env_var": "TAVILY_API_KEY",
        "input_kind": "secret",
        "input_label": "Tavily API key",
        "input_placeholder": "tvly-...",
    },
    {
        "name": "GitLab",
        "slug": "gitlab",
        "description": "Access GitLab repositories, merge requests, issues, and pipelines",
        "icon": "merge_type",
        "npm_package": "@zereight/mcp-gitlab",
        "category": "coding",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a GitLab personal access token from gitlab.com/-/user_settings/personal_access_tokens.",
        "env_var": "GITLAB_PERSONAL_ACCESS_TOKEN",
        "input_kind": "secret",
        "input_label": "GitLab personal access token",
        "input_placeholder": "glpat-...",
    },
    {
        "name": "Vercel",
        "slug": "vercel",
        "description": "Inspect deployments, build logs, previews, and domains in Vercel",
        "icon": "rocket_launch",
        "transport": "http",
        "http_url": "https://mcp.vercel.com",
        "npm_package": "https://mcp.vercel.com",
        "category": "cloud",
        "popular": False,
        "requires_auth": False,
        "env_var": None,
        "input_kind": None,
        "input_label": None,
        "input_placeholder": None,
    },
    {
        "name": "PostHog",
        "slug": "posthog",
        "description": "Query product analytics, funnels, feature flags, and user trends",
        "icon": "insights",
        "transport": "http",
        "http_url": "https://mcp.posthog.com/mcp",
        "npm_package": "https://mcp.posthog.com/mcp",
        "auth_header_prefix": "Bearer ",
        "category": "cloud",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a PostHog personal API key from app.posthog.com/settings/user-api-keys.",
        "env_var": "POSTHOG_API_KEY",
        "input_kind": "secret",
        "input_label": "PostHog personal API key",
        "input_placeholder": "phx_...",
    },
    {
        "name": "Neon",
        "slug": "neon",
        "description": "Manage serverless Postgres databases, branches, and queries in Neon",
        "icon": "bolt",
        "npm_package": "@neondatabase/mcp-server-neon",
        "category": "cloud",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Neon API key from console.neon.tech/app/settings/api-keys.",
        "env_var": "NEON_API_KEY",
        "input_kind": "secret",
        "input_label": "Neon API key",
        "input_placeholder": "napi_...",
    },
    {
        "name": "Supabase",
        "slug": "supabase",
        "description": "Query tables, run SQL, and manage Supabase projects",
        "icon": "storage",
        "npm_package": "@supabase/mcp-server-supabase",
        "category": "cloud",
        "popular": True,
        "requires_auth": True,
        "auth_hint": "Needs a Supabase access token from supabase.com/dashboard/account/tokens.",
        "env_var": "SUPABASE_ACCESS_TOKEN",
        "input_kind": "secret",
        "input_label": "Supabase access token",
        "input_placeholder": "sbp_...",
    },
    {
        "name": "Postgres",
        "slug": "postgres",
        "description": "Query and manage your databases",
        "icon": "database",
        "npm_package": "@modelcontextprotocol/server-postgres",
        "category": "cloud",
        "popular": False,
        "requires_auth": False,
        "env_var": None,
        "input_kind": "url",
        "input_label": "Postgres connection URL",
        "input_placeholder": "postgresql://user:pass@localhost:5432/mydb",
    },
    {
        "name": "Cloudflare",
        "slug": "cloudflare",
        "description": "Manage Workers, KV, R2, and DNS in Cloudflare",
        "icon": "cloud",
        "npm_package": "@cloudflare/mcp-server-cloudflare",
        "category": "cloud",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Cloudflare API token from dash.cloudflare.com/profile/api-tokens.",
        "env_var": "CLOUDFLARE_API_TOKEN",
        "input_kind": "secret",
        "input_label": "Cloudflare API token",
        "input_placeholder": "cf_...",
    },
    {
        "name": "Stripe",
        "slug": "stripe",
        "description": "Look up customers, payments, and subscriptions",
        "icon": "credit_card",
        "npm_package": "@stripe/mcp",
        "category": "cloud",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Stripe secret key (set STRIPE_SECRET_KEY).",
        "env_var": "STRIPE_SECRET_KEY",
        "input_kind": "secret",
        "input_label": "Stripe secret key",
        "input_placeholder": "sk_live_...",
    },
    {
        "name": "Airtable",
        "slug": "airtable",
        "description": "Read and write Airtable bases, tables, and records",
        "icon": "table_chart",
        "npm_package": "airtable-mcp-server",
        "category": "cloud",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs an Airtable personal access token from airtable.com/create/tokens.",
        "env_var": "AIRTABLE_API_KEY",
        "input_kind": "secret",
        "input_label": "Airtable personal access token",
        "input_placeholder": "pat...",
    },
    {
        "name": "Notion",
        "slug": "notion",
        "description": "Read and write pages, databases, and blocks in Notion",
        "icon": "article",
        "npm_package": "@notionhq/mcp",
        "category": "productivity",
        "popular": True,
        "requires_auth": True,
        "auth_hint": "Needs a Notion integration token from notion.so/my-integrations.",
        "env_var": "NOTION_TOKEN",
        "input_kind": "secret",
        "input_label": "Notion integration token",
        "input_placeholder": "ntn_...",
    },
    {
        "name": "Linear",
        "slug": "linear",
        "description": "Manage issues, projects, and teams in Linear",
        "icon": "track_changes",
        "npm_package": "@linear/mcp-server",
        "category": "productivity",
        "popular": True,
        "requires_auth": True,
        "auth_hint": "Needs a Linear API key from linear.app/settings/api.",
        "env_var": "LINEAR_API_KEY",
        "input_kind": "secret",
        "input_label": "Linear API key",
        "input_placeholder": "lin_api_...",
    },
    {
        "name": "Slack",
        "slug": "slack",
        "description": "Send messages and read channels",
        "icon": "forum",
        "npm_package": "@modelcontextprotocol/server-slack",
        "category": "productivity",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Slack bot key from your Slack app settings.",
        "auth_ready_hint": "Using your connected Slack workspace",
        "env_var": "SLACK_BOT_TOKEN",
        "input_kind": "secret",
        "input_label": "Slack bot token",
        "input_placeholder": "xoxb-...",
    },
    {
        "name": "Figma",
        "slug": "figma",
        "description": "Access and inspect design files",
        "icon": "palette",
        "npm_package": "figma-mcp",
        "category": "productivity",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Figma access key from figma.com/developers.",
        "env_var": "FIGMA_API_KEY",
        "input_kind": "secret",
        "input_label": "Figma access key",
        "input_placeholder": "figd_...",
    },
    {
        "name": "Jira",
        "slug": "jira",
        "description": "Search, create, and update Jira issues and projects",
        "icon": "bug_report",
        "npm_package": "mcp-server-jira",
        "category": "productivity",
        "popular": False,
        "requires_auth": True,
        "auth_hint": "Needs a Jira API token and your Atlassian account email.",
        "env_var": "JIRA_API_TOKEN",
        "extra_env_var": "JIRA_EMAIL",
        "input_kind": "secret",
        "input_label": "Jira API token",
        "input_placeholder": "ATATT...",
        "extra_input_label": "Atlassian account email",
        "extra_input_placeholder": "you@company.com",
    },
    {
        "name": "Obsidian",
        "slug": "obsidian",
        "description": "Search, read, and update notes inside your local Obsidian vault",
        "icon": "book",
        "npm_package": "@zethictech/obsidian-mcp",
        "category": "productivity",
        "popular": False,
        "requires_auth": False,
        "env_var": "OBSIDIAN_VAULT",
        "input_kind": "path",
        "input_label": "Obsidian vault folder",
        "input_placeholder": "~/Documents/MyVault",
    },
]

# Org-curated MCPs: empty stub, populated by enterprise config (E1) later.
ORG_CATALOG: list[dict] = []


def _all_catalog_entries() -> list[dict]:
    return CATALOG + ORG_CATALOG


def _find_catalog_entry(name: str) -> Optional[dict]:
    for entry in _all_catalog_entries():
        if entry.get("name") == name:
            return entry
    return None


def _detect_github_token() -> Optional[str]:
    for var in ("GITHUB_PERSONAL_ACCESS_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(var, "").strip()
        if val:
            return val

    try:
        if github_service.is_connected():
            saved = github_service.get_config()
            token = str(saved.get("token", "")).strip()
            if token:
                return token
    except Exception:
        pass

    gh_bin = resolve_cli_binary("gh")
    if gh_bin:
        try:
            result = subprocess.run(
                [gh_bin, "auth", "token"],
                capture_output=True,
                text=True,
                timeout=2,
                env=augmented_subprocess_env(),
            )
            if result.returncode == 0:
                token = result.stdout.strip()
                if token:
                    return token
        except (subprocess.TimeoutExpired, OSError, Exception):
            pass

    return None


def _detect_existing_credential(entry: dict) -> Optional[str]:
    """Return an existing credential for a catalog entry, or None if unavailable.

    The returned value is strictly for backend subprocess configuration and must
    never be serialized into API responses or logs.
    """
    if not entry.get("requires_auth"):
        return None

    slug = (entry.get("slug") or "").lower()
    env_var = entry.get("env_var")

    if slug == "github":
        return _detect_github_token()

    if env_var:
        direct = os.environ.get(env_var, "").strip()
        if direct:
            return direct

    if slug == "notion":
        alt = os.environ.get("NOTION_API_KEY", "").strip()
        if alt:
            return alt

    if slug == "slack":
        try:
            if slack_service.is_connected():
                tokens = slack_service.get_tokens()
                token = str(tokens.get("access_token") or tokens.get("bot_access_token") or "").strip()
                if token:
                    return token
        except Exception:
            pass

    if slug == "google-calendar":
        try:
            if google_auth.CREDENTIALS_PATH.exists():
                return str(google_auth.CREDENTIALS_PATH)
        except Exception:
            pass

    return None


def _sanitize_error_text(text: str, secrets_to_redact: list[str], env_vars: list[str]) -> str:
    sanitized = text
    for secret in secrets_to_redact:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    for var in env_vars:
        if var:
            sanitized = re.sub(rf"{re.escape(var)}=\S+", f"{var}=[REDACTED]", sanitized)
    return sanitized


def _build_catalog_response() -> list[dict]:
    home_dir = str(Path.home())
    items: list[dict] = []
    for entry in _all_catalog_entries():
        auth_ready = bool(_detect_existing_credential(entry))
        item = dict(entry)
        item["auth_ready"] = auth_ready
        if item.get("input_kind") == "path" and not item.get("default_value"):
            item["default_value"] = home_dir
        items.append(item)
    return items


def _run_mcp_list() -> list[str]:
    claude_bin = resolve_cli_binary("claude")
    if not claude_bin:
        return []

    try:
        result = subprocess.run(
            [claude_bin, "mcp", "list"],
            capture_output=True,
            text=True,
            timeout=10,
            env=augmented_subprocess_env(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("claude mcp list failed to run: %s", exc)
        return []

    if result.returncode != 0:
        logger.warning("claude mcp list failed: %s", result.stderr)
        return []

    entries = _all_catalog_entries()
    slug_to_name = {
        str(e.get("slug", "")).lower(): str(e["name"])
        for e in entries
        if e.get("slug") and e.get("name")
    }
    name_to_name = {
        str(e["name"]).lower(): str(e["name"])
        for e in entries
        if e.get("name")
    }

    installed: list[str] = []
    seen: set[str] = set()
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        first_token = parts[0]
        cleaned = first_token.rstrip(":").strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        mapped: Optional[str] = None
        if key in slug_to_name:
            mapped = slug_to_name[key]
        elif key in name_to_name:
            mapped = name_to_name[key]
        elif first_token.endswith(":") or len(parts) == 1:
            mapped = cleaned
        if mapped and mapped not in seen:
            seen.add(mapped)
            installed.append(mapped)
    return installed


def _run_mcp_add(
    entry: dict,
    config_value: Optional[str] = None,
    extra_config_value: Optional[str] = None,
) -> tuple[bool, str]:
    claude_bin = resolve_cli_binary("claude")
    if not claude_bin:
        return False, "Claude Code CLI is not installed yet. Install it first to add tools."

    name = str(entry["name"])
    slug = str(entry.get("slug") or name.lower().replace(" ", "-"))
    transport = str(entry.get("transport") or "stdio")
    npm_package = str(entry["npm_package"])
    input_kind = entry.get("input_kind")
    env_var = entry.get("env_var")
    extra_env_var = entry.get("extra_env_var")

    if transport != "http":
        npx_bin = resolve_cli_binary("npx")
        if not npx_bin:
            return False, "Node.js (npx) is not installed yet. Install Node.js first to add tools."
    else:
        npx_bin = ""

    env_flags: list[str] = []
    header_flags: list[str] = []
    positional_args: list[str] = []
    secrets_to_redact: list[str] = []
    env_vars_used: list[str] = []

    if input_kind == "secret" or (entry.get("requires_auth") and env_var):
        secret = (config_value or "").strip()
        if not secret:
            secret = (_detect_existing_credential(entry) or "").strip()
        if not secret:
            return False, f"{name} needs credentials before it can be added."
        secrets_to_redact.append(secret)
        if transport == "http":
            prefix = str(entry.get("auth_header_prefix") or "Bearer ")
            header_flags.extend(["-H", f"Authorization: {prefix}{secret}"])
        elif env_var:
            env_vars_used.append(env_var)
            env_flags.extend(["-e", f"{env_var}={secret}"])
        if extra_env_var and transport != "http":
            extra_val = (extra_config_value or "").strip()
            if extra_val:
                secrets_to_redact.append(extra_val)
                env_vars_used.append(extra_env_var)
                env_flags.extend(["-e", f"{extra_env_var}={extra_val}"])
    elif input_kind == "path":
        folder = (config_value or "").strip() or str(entry.get("default_value") or Path.home())
        expanded_folder = str(Path(folder).expanduser())
        if env_var:
            env_flags.extend(["-e", f"{env_var}={expanded_folder}"])
        else:
            positional_args.append(expanded_folder)
    elif input_kind == "url":
        url = (config_value or "").strip()
        if not url:
            label = entry.get("input_label") or "connection URL"
            return False, f"Please enter a {label} for {name}."
        secrets_to_redact.append(url)
        positional_args.append(url)

    if transport == "http":
        http_url = str(entry.get("http_url") or npm_package)
        cmd = [
            claude_bin,
            "mcp",
            "add",
            "--transport",
            "http",
            slug,
            http_url,
            *header_flags,
        ]
    else:
        from services import cli_paths

        npx_args = ["-y", npm_package, *positional_args]
        if cli_paths._is_windows():
            has_cmd_meta = any(
                any(ch in str(tok) for ch in ("&", "|", "^", "<", ">", "%", "\n", "\r"))
                for tok in (*env_flags, *npx_args)
            )
            if has_cmd_meta:
                unwrapped = cli_paths.unwrap_windows_cmd_shim(npx_bin)
                if unwrapped is not None:
                    npx_cmd = [*unwrapped, *npx_args]
                else:
                    node_bin = cli_paths.resolve_cli_binary("node")
                    npx_cli = Path(npx_bin).parent / "node_modules" / "npm" / "bin" / "npx-cli.js"
                    if node_bin and npx_cli.is_file():
                        npx_cmd = [node_bin, str(npx_cli), *npx_args]
                    else:
                        npx_cmd = [npx_bin, *npx_args]
            else:
                npx_cmd = ["cmd", "/c", "npx", *npx_args]
        else:
            npx_cmd = [npx_bin, *npx_args]
        cmd = [
            *cli_paths.prepare_subprocess_argv([claude_bin]),
            "mcp",
            "add",
            "--transport",
            "stdio",
            slug,
            *env_flags,
            "--",
            *npx_cmd,
        ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            env=augmented_subprocess_env(),
        )
    except subprocess.TimeoutExpired:
        logger.warning("claude mcp add %s timed out", slug)
        return False, f"Adding {name} timed out. Please try again."
    except OSError as exc:
        logger.warning("claude mcp add %s failed to launch: %s", slug, exc)
        return False, f"Could not run Claude Code CLI to add {name}."

    if result.returncode == 0:
        return True, f"{name} was added successfully."

    raw_err = (result.stderr or result.stdout or "").strip()
    safe_err = _sanitize_error_text(raw_err, secrets_to_redact, env_vars_used)
    logger.warning("claude mcp add %s failed: %s", slug, safe_err)
    if safe_err:
        first_line = safe_err.splitlines()[0].strip()
        if len(first_line) > 160:
            first_line = first_line[:157] + "..."
        return False, f"Could not add {name}: {first_line}"
    return False, f"Something went wrong while adding {name}. Please try again."


@router.get("/mcp/catalog")
async def get_catalog():
    catalog = await asyncio.to_thread(_build_catalog_response)
    return {"catalog": catalog, "categories": CATEGORIES}


@router.get("/mcp/installed")
async def get_installed():
    installed = await asyncio.to_thread(_run_mcp_list)
    return {"installed": installed}


def _format_approval_reason(entry: dict, config_value: Optional[str]) -> str:
    """Build a clear Touch ID reason string including requested folder or URL scope."""
    base = f"Add {entry['name']}"
    input_kind = entry.get("input_kind")
    if input_kind == "path":
        folder = (config_value or "").strip() or str(entry.get("default_value") or Path.home())
        expanded_folder = str(Path(folder).expanduser())
        return f"{base} for folder {expanded_folder}"
    if input_kind == "url":
        raw_url = (config_value or "").strip()
        if raw_url:
            safe_url = _scrub_url_credentials(raw_url)
            return f"{base} for {safe_url}"
    return base


@router.post("/mcp/install")
async def install_mcp(body: dict):
    if is_remote_request():
        raise HTTPException(status_code=403, detail=f"This action requires {local_host_phrase()}.")
    name: Optional[str] = body.get("name")
    if not name or not isinstance(name, str):
        return {"ok": False, "message": "No tool name provided."}
    entry = _find_catalog_entry(name)
    if entry is None:
        return {"ok": False, "message": "Unknown tool."}
    config_value = body.get("config_value")
    extra_config_value = body.get("extra_config_value")
    if config_value is not None and not isinstance(config_value, str):
        return {"ok": False, "message": "Invalid setup value provided."}
    if extra_config_value is not None and not isinstance(extra_config_value, str):
        return {"ok": False, "message": "Invalid setup value provided."}
    await authorize("settings.tools", _format_approval_reason(entry, config_value))
    ok, message = await asyncio.to_thread(
        _run_mcp_add, entry, config_value, extra_config_value
    )
    return {"ok": ok, "message": message}
