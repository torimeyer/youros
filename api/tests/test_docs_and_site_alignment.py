"""TDD alignment tests for public docs and marketing website pages (Launch Track L-C).

Verifies that README.md, PRIVACY.md, and marketing/getyouros/*.html stay 100%
factual against the live codebase:
- Multi-model chat (Claude, Gemini via Antigravity or CLI, and Codex), with background agents on Claude Code and Gemini CLI
- Subscription-first behavior, Agent & Chat Permissions, and licensing
- Privacy & security accuracy (0700/0600 permissions, Host-header protection,
  separate git worktrees without false sandbox claims, zero Google Fonts,
  no false "encrypted tokens" claims)
- Every released feature described on the Features page and in the README
- Zero em-dashes, zero personal branding, valid HTML structure and local links
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
README_PATH = REPO_ROOT / "README.md"
PRIVACY_MD_PATH = REPO_ROOT / "PRIVACY.md"
SITE_DIR = REPO_ROOT / "marketing" / "getyouros"
INDEX_HTML_PATH = SITE_DIR / "index.html"
INSTALL_HTML_PATH = SITE_DIR / "install.html"
PRIVACY_HTML_PATH = SITE_DIR / "privacy.html"
FEATURES_HTML_PATH = SITE_DIR / "features.html"
SUPPORT_HTML_PATH = SITE_DIR / "support.html"
LLMS_TXT_PATH = SITE_DIR / "llms.txt"
SITEMAP_XML_PATH = SITE_DIR / "sitemap.xml"

ASSIGNED_DOC_AND_SITE_FILES = (
    README_PATH,
    PRIVACY_MD_PATH,
    FEATURES_HTML_PATH,
    PRIVACY_HTML_PATH,
    INDEX_HTML_PATH,
    INSTALL_HTML_PATH,
    SUPPORT_HTML_PATH,
)

# Void HTML elements plus self-closing SVG primitives used in the site header/icons.
_VOID_AND_SVG_LEAF_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
        "circle",
        "ellipse",
        "line",
        "path",
        "polyline",
        "rect",
        "stop",
    }
)


class _StrictHtmlValidator(HTMLParser):
    """Lightweight HTML structure and local link collector."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        for attr in ("href", "src"):
            value = attr_map.get(attr)
            if value:
                self.links.append((attr, value))
        if tag not in _VOID_AND_SVG_LEAF_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        for attr in ("href", "src"):
            value = attr_map.get(attr)
            if value:
                self.links.append((attr, value))

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_AND_SVG_LEAF_TAGS:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(
                f"Unexpected </{tag}> (open stack tail: {self.stack[-4:]})"
            )
        else:
            self.stack.pop()


def _read_lower(path: Path) -> str:
    return path.read_text(encoding="utf-8").lower()


# ---------------------------------------------------------------------------
# 1. README.md alignment
# ---------------------------------------------------------------------------


def test_readme_aligns_providers_permissions_license_and_features() -> None:
    text = README_PATH.read_text(encoding="utf-8")
    lower = text.lower()

    # Multi-model chat: Claude, Gemini (Antigravity or CLI), and Codex all
    # support guarded chat execution. Background agents run on Claude Code,
    # and Gemini CLI can continue a job (see section 6).
    assert "claude" in lower
    assert "gemini" in lower
    assert "antigravity" in lower
    assert "gemini cli" in lower
    assert "codex" in lower
    assert "chat-only" not in lower
    assert "chat today" not in lower
    assert "guarded" in lower
    assert "background agents" in lower and "git worktrees" in lower

    # Subscription-first, optional API keys, never silent fallback.
    assert "silent fallback" in lower or "never used as a silent fallback" in lower or "never used by surprise" in lower
    assert "api key" in lower

    # Agent & Chat Permissions setting + built-in shell/email confirmation.
    assert "agent & chat permissions" in lower
    assert "autonomous" in lower
    assert "one-time confirmation" in lower
    assert "shell" in lower and "email" in lower

    # Licensing clarity: yourOS is MIT; ostk is free to use under its own separate license (not open source yet).
    assert "mit" in lower
    assert "ostk" in lower and "separate" in lower and "license" in lower
    assert "not open source" in lower

    _check_released_features(lower.split("## what you can do today", 1)[1].split("\n## ", 1)[0])


# ---------------------------------------------------------------------------
# 2. PRIVACY.md & marketing/getyouros/privacy.html alignment & sync
# ---------------------------------------------------------------------------


def test_privacy_document_keeps_every_technical_detail() -> None:
    """The website page is the plain summary, so PRIVACY.md must hold the rest."""
    path = PRIVACY_MD_PATH
    text = path.read_text(encoding="utf-8")
    lower = text.lower()

    # Codex / ChatGPT plan sign-in documented cleanly in outbound + storage + disconnect.
    assert "codex" in lower
    assert "chatgpt" in lower
    assert "openai" in lower
    assert "chatgpt_sign_in.json" in lower

    # Owner-only file permissions (0700 / 0600).
    assert "0700" in text
    assert "0600" in text

    # Host-header protection against cross-origin DNS rebinding on localhost.
    assert "host" in lower and "dns rebinding" in lower

    # Separate git worktrees prevent branch collisions (never claiming OS-level sandboxing).
    assert "worktree" in lower and "branch collision" in lower
    assert not re.search(r"os-level\s+sandbox", lower), (
        f"{path.name} must not claim OS-level sandboxing for worktrees"
    )

    # Bundled fonts and icons (zero Google Fonts requests at startup).
    assert "zero requests to google fonts" in lower or "zero google fonts" in lower
    assert "inter" in lower and "material symbols outlined" in lower

    # Never falsely claim local tokens are encrypted at rest.
    assert not re.search(
        r"tokens?\s+(?:are\s+)?encrypted|encrypted\s+(?:at\s+rest|tokens?)",
        lower,
    ), f"{path.name} must not falsely claim local tokens are encrypted at rest"

    # Webhooks, scoped secret proxy, and local-only UI preview screenshots.
    assert "webhooks.json" in lower
    assert "hmac-sha256" in lower
    assert "secret_proxy_rules.json" in lower
    assert "secret-proxy.jsonl" in lower
    assert "443" in text and "redirect" in lower
    assert "preview screenshot" in lower and "loopback" in lower
    assert "prior findings" in lower
    assert "recorded overrides; never sent anywhere" not in lower

    # Details that used to live only on the website page.
    assert "touch id" in lower and "one attempt, five minutes" in lower
    assert "signed timestamp within five minutes" in lower
    assert "usage_ledger.db" in lower and "local export controls" in lower
    assert "retention and deletion" in lower


def test_privacy_page_is_short_plain_and_names_every_destination() -> None:
    raw = PRIVACY_HTML_PATH.read_text(encoding="utf-8")
    main = raw.split("<main", 1)[1].split("</main>", 1)[0]
    words = re.sub(r"<[^>]+>", " ", main)
    lower = words.lower()
    assert len(words.split()) < 800, "keep the page short; details belong in PRIVACY.md"

    # Everything that can receive data, matching the data flow list in PRIVACY.md.
    for place in ("anthropic", "google", "openai", "github", "slack", "atlassian", "jira", "duckduckgo",
                  "giphy", "settings sync", "secret proxy", "push.getyouros.com", "apple", "cloudflare"):
        assert place in lower, place

    # Honest limits, plus what an App Store privacy policy needs.
    assert "not separately encrypted" in lower
    assert "off by default" in lower and "does not delete theirs" in lower
    assert "calendar unless you turn briefings off" in lower
    assert "never gets your messages" in lower and "up to one hour" in lower
    assert "delete everything" in lower and "last updated" in lower
    assert "mailto:hi@getyouros.com" in main and "/blob/main/PRIVACY.md" in main

    for jargon in ("0600", "oauth", "hmac", "loopback", "worktree", "dns rebinding", "app-server", "in-memory"):
        assert jargon not in lower, f"too technical for the website: {jargon}"


# ---------------------------------------------------------------------------
# 3. Released features stay described now that there is no roadmap page
# ---------------------------------------------------------------------------


def _check_released_features(section: str) -> None:
    for term in ("claude code", "gemini", "codex", "recall", "tasks", "usage", "webhook", "secret proxy"):
        assert term in section, term
    assert "line-by-line" in section or "line by line" in section


def test_features_page_covers_everything_the_roadmap_listed_as_released() -> None:
    lower = _read_lower(FEATURES_HTML_PATH)
    _check_released_features(lower)
    for term in (
        "import your ai settings",
        "write chat rules once",
        "vercel and posthog",
        "capture an idea",
        "save approved plans from claude code, codex, or antigravity",
        "continue the job with claude or codex",
        "independent ai review",
        "check test results",
        "preview screenshots",
        "undo",
        "by model, agent run",
        "jira, slack, and confluence",
    ):
        assert term in lower, term


def test_roadmap_page_is_gone_and_old_links_still_work() -> None:
    assert not (SITE_DIR / "roadmap.html").exists()
    assert "/roadmap /features 301" in (SITE_DIR / "_redirects").read_text(encoding="utf-8")
    for page in [*SITE_DIR.glob("*.html"), LLMS_TXT_PATH, SITEMAP_XML_PATH, README_PATH]:
        assert "/roadmap" not in page.read_text(encoding="utf-8"), page.name


# ---------------------------------------------------------------------------
# 4. marketing/getyouros/index.html & install.html alignment
# ---------------------------------------------------------------------------


def test_marketing_index_aligns_providers_and_honest_claims() -> None:
    lower = _read_lower(INDEX_HTML_PATH)

    assert "claude" in lower
    assert "gemini" in lower
    assert "codex" in lower
    assert "codex is chat today" not in lower
    assert "several claude code agents at once" in lower
    assert "works in its own copy of your project" in lower
    assert 'href="https://ostk.ai/"' in lower
    assert "30-second captioned preview (no sound)." not in lower

    # No exaggerated install time or misleading security claims.
    assert "1-minute install" not in lower
    assert "one-minute install" not in lower
    assert "1 minute install" not in lower
    assert not re.search(
        r"tokens?\s+(?:are\s+)?encrypted|encrypted\s+(?:at\s+rest|tokens?)",
        lower,
    )


def test_marketing_install_lists_requirements_and_optional_codex() -> None:
    lower = _read_lower(INSTALL_HTML_PATH)

    assert "macos" in lower and "linux" in lower and "windows" in lower
    assert "python 3.11" in lower
    assert "node.js 22" in lower or "node 22" in lower
    assert "claude code" in lower
    assert "gemini" in lower
    assert "codex" in lower
    assert 'id="tab-windows"' in lower
    assert 'id="panel-windows"' in lower
    assert "install.ps1" in lower


def test_homepage_interactive_iphone_demo_windows_and_honest_privacy_banner() -> None:
    lower = _read_lower(INDEX_HTML_PATH)
    features_path = SITE_DIR / "features.html"
    demo_path = SITE_DIR / "demo.html"
    assert features_path.exists(), "marketing/getyouros/features.html must exist"
    assert demo_path.exists(), "marketing/getyouros/demo.html must exist"

    demo_lower = _read_lower(demo_path)
    features_lower = _read_lower(features_path)

    # Interactive 5-tab iPhone Companion demo lives on both mobile / and dedicated /demo
    for page_name, text in (("index.html", lower), ("demo.html", demo_lower)):
        assert "data-phone-demo" in text, page_name
        for tab_key in ("chat", "agents", "tasks", "settings", "more"):
            assert f'data-phone-tab="{tab_key}"' in text, f"{page_name}: {tab_key}"
        assert "data-phone-approve" in text, page_name
        assert "data-phone-diff-toggle" in text, page_name
        assert "data-phone-task-item" in text, page_name
        assert "data-phone-push-toggle" in text, page_name
        assert "see push alert privacy" not in text, f"{page_name} should leave push privacy on /privacy"

    # Mobile homepage replaces static phone screenshots with the interactive iPhone demo
    assert "home-phone-v3.webp" not in lower
    assert "preview-mobile-only" in lower
    # The desktop app screens live on /demo only, not repeated on the homepage.
    assert 'class="showcase' not in lower and 'id="demo-panel-home"' in demo_lower

    # Native Windows quick-start, theme toggle, and clean multi-page links
    assert "windows via wsl2" not in lower
    assert "install.ps1" in lower
    assert "there is no hosted youros server" not in lower
    assert "data-theme-toggle" in lower
    assert 'href="/features"' in lower
    assert 'href="/demo"' in lower
    assert 'href="/privacy"' in lower
    assert 'href="/support"' in lower

    # Dedicated /features and /demo canonicals, sitemap, and llms.txt entries
    assert 'rel="canonical" href="https://getyouros.com/features"' in features_lower
    assert 'rel="canonical" href="https://getyouros.com/demo"' in demo_lower
    assert "independent" in features_lower and "secret proxy" in features_lower and "webhook" in features_lower

    sitemap_text = SITEMAP_XML_PATH.read_text(encoding="utf-8")
    assert "<loc>https://getyouros.com/features</loc>" in sitemap_text
    assert "<loc>https://getyouros.com/demo</loc>" in sitemap_text
    llms_text = LLMS_TXT_PATH.read_text(encoding="utf-8")
    assert "https://getyouros.com/features\n" in llms_text
    assert "https://getyouros.com/demo\n" in llms_text

    # Push privacy details live on /privacy and PRIVACY.md with accurate in-memory rate-limiting wording
    privacy_lower = _read_lower(PRIVACY_HTML_PATH)
    privacy_md_lower = _read_lower(PRIVACY_MD_PATH)
    assert "in memory only" in privacy_lower
    assert "in-memory rate limiting" in privacy_md_lower
    assert 'id="push-privacy"' in privacy_lower


def test_support_page_exists_and_covers_app_store_and_desktop_help() -> None:
    assert SUPPORT_HTML_PATH.exists(), "marketing/getyouros/support.html must exist"
    lower = _read_lower(SUPPORT_HTML_PATH)

    assert 'rel="canonical" href="https://getyouros.com/support"' in lower
    assert "qr" in lower and "tailscale" in lower
    assert "demo mode" in lower
    # Alert and install details live on their own pages, so Support links there.
    assert 'href="/privacy#push-privacy"' in lower and "never include your messages" in lower
    assert 'href="/install"' in lower
    assert "mac" in lower and "linux" in lower and "windows" in lower
    assert "mailto:hi@getyouros.com" in lower
    assert "github.com/torimeyer/youros/issues" in lower

    sitemap_text = SITEMAP_XML_PATH.read_text(encoding="utf-8")
    assert "<loc>https://getyouros.com/support</loc>" in sitemap_text
    llms_text = LLMS_TXT_PATH.read_text(encoding="utf-8")
    assert "https://getyouros.com/support\n" in llms_text


# ---------------------------------------------------------------------------
# 5. Style, hygiene, personal branding, and HTML validity checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [README_PATH, PRIVACY_MD_PATH, LLMS_TXT_PATH, *sorted(SITE_DIR.glob("*.html"))],
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_zero_em_dashes_in_docs_and_marketing_pages(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "\u2014" not in text, f"{path.relative_to(REPO_ROOT)} contains an em-dash"


@pytest.mark.parametrize(
    "path",
    ASSIGNED_DOC_AND_SITE_FILES,
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_zero_personal_branding_in_public_docs_and_site(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "/Users/torimeyer" not in text
    assert "treehouse hideaway" not in text.lower()

    # README.md intentionally keeps a single-line historical naming-continuity
    # note required by tests/test_install.sh; disallow toriOS everywhere else.
    check_text = text
    if path.name == "README.md":
        check_text = re.sub(
            r"working codenames `toriOS` and `myos`",
            "",
            check_text,
            count=1,
        )
    assert "torios" not in check_text.lower()

    # Strip the real GitHub repository URL before checking for personal name mentions.
    stripped = re.sub(
        r"(?:https://github\.com/|git@github\.com:)torimeyer/youros\b",
        "",
        check_text,
        flags=re.IGNORECASE,
    )
    assert not re.search(r"\btori(?:meyer)?\b", stripped, flags=re.IGNORECASE), (
        f"{path.relative_to(REPO_ROOT)} contains personal branding outside repo URL"
    )


@pytest.mark.parametrize(
    "html_path",
    sorted(SITE_DIR.glob("*.html")),
    ids=lambda p: p.name,
)
def test_marketing_html_structure_and_local_links_are_valid(html_path: Path) -> None:
    text = html_path.read_text(encoding="utf-8")
    validator = _StrictHtmlValidator()
    validator.feed(text)
    validator.close()

    assert validator.errors == [], f"{html_path.name} HTML tag errors: {validator.errors}"
    assert validator.stack == [], f"{html_path.name} unclosed HTML tags: {validator.stack}"

    broken_links: list[str] = []
    for _attr, target in validator.links:
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        clean = target.split("#", 1)[0].split("?", 1)[0]
        if not clean or clean == "/":
            continue
        rel = clean.lstrip("/")
        if not (SITE_DIR / rel).exists() and not (SITE_DIR / f"{rel}.html").exists():
            broken_links.append(target)

    assert broken_links == [], f"{html_path.name} has broken local links: {broken_links}"


# ---------------------------------------------------------------------------
# 6. What yourOS adds: main message and claims the app must be able to back up
# ---------------------------------------------------------------------------

COMPARE_HTML_PATH = SITE_DIR / "youros-vs-claude-code.html"
HANDOFF_MODAL_PATH = REPO_ROOT / "app" / "src" / "components" / "HandoffRuntimeModal.tsx"

_PRODUCT_CLAIM_FILES = (
    README_PATH,
    PRIVACY_MD_PATH,
    LLMS_TXT_PATH,
    *sorted(SITE_DIR.glob("*.html")),
)


def _file_id(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT))


def test_homepage_leads_with_what_youros_adds() -> None:
    lower = _read_lower(INDEX_HTML_PATH)
    hero = lower.split('class="hero-lead"', 1)[1].split("</p>", 1)[0]
    assert "whichever ai you use" in hero
    assert "on your own computer" in hero


@pytest.mark.parametrize("path", _PRODUCT_CLAIM_FILES, ids=_file_id)
def test_site_does_not_overpromise_shared_chat_or_exclusivity(path: Path) -> None:
    """Chat sends a trimmed recent history, so never promise the whole conversation."""
    lower = _read_lower(path)
    for phrase in ("conversation so far", "without losing context", "only possible with youros"):
        assert phrase not in lower, f"{path.name}: {phrase}"


@pytest.mark.parametrize("path", _PRODUCT_CLAIM_FILES, ids=_file_id)
def test_codex_background_agents_not_promised_before_the_app_offers_them(path: Path) -> None:
    if '<option value="codex">' in HANDOFF_MODAL_PATH.read_text(encoding="utf-8"):
        pytest.skip("The app now offers Codex for background work, so the site may say so.")
    lower = _read_lower(path)
    for pattern in (
        r"codex background agents",
        r"\b(?:run|start|launch|assign|spawn|dispatch)\b[^.<\n]{0,60}\bbackground\b[^.<\n]{0,40}\b(?:with|on|to) codex",
        r"gemini,? (?:and|or) codex (?:background )?agents",
        r"agents(?![^.<\n]{0,60}\bnot\b)[^.<\n]{0,60}gemini,? (?:and|or) codex",
        r"\bcodex agents\b",
        r"worker</strong> \(on claude, gemini, or codex\)",
        r"codex:[^\n]*parallel background agents",
        r"all three support[^.\n]*background agents",
    ):
        assert not re.search(pattern, lower), f"{path.name}: {pattern}"


def test_comparison_page_covers_every_tool_with_official_sources() -> None:
    lower = _read_lower(COMPARE_HTML_PATH)
    for name in ("claude code", "codex", "antigravity", "youros"):
        assert f'<th scope="col">{name}</th>' in lower, name
    validator = _StrictHtmlValidator()  # Reads real links, not comments.
    validator.feed(COMPARE_HTML_PATH.read_text(encoding="utf-8"))
    links = [target for attr, target in validator.links if attr == "href"]
    for source in ("https://code.claude.com/docs/", "https://learn.chatgpt.com/docs/",
                   "https://antigravity.google/docs/"):
        assert any(link.startswith(source) for link in links), source


def test_index_screenshots_stay_plain_and_demo_supports_zoom() -> None:
    index_lower = _read_lower(INDEX_HTML_PATH)
    for word in ("lightbox", "tap image to zoom", "showcase-zoom", "zoom-in"):
        assert word not in index_lower, f"index.html: {word}"
    demo_lower = _read_lower(SITE_DIR / "demo.html")
    assert "data-zoom-src=" in demo_lower
    assert "-mobile-v4.webp" in demo_lower


def test_marketing_pages_and_llms_reflect_review_webhooks_and_secret_proxy() -> None:
    index_lower = _read_lower(INDEX_HTML_PATH)
    for term in ("independent", "diff", "preview screenshot", "webhook", "secret proxy"):
        assert term in index_lower, f"index.html missing {term}"

    llms_lower = _read_lower(LLMS_TXT_PATH)
    for term in ("independent", "diff", "preview screenshot", "webhook", "secret proxy"):
        assert term in llms_lower, f"llms.txt missing {term}"

    assert "independent review before merge" in _read_lower(COMPARE_HTML_PATH)


@pytest.mark.parametrize(
    ("name", "limit"),
    [("index.html", 600), ("features.html", 550), ("demo.html", 550), ("support.html", 500), ("about.html", 550),
     ("claude-code-memory.html", 450), ("parallel-claude-code-agents.html", 400),
     ("claude-and-gemini-together.html", 450)],
)
def test_pages_stay_short_and_plain(name: str, limit: int) -> None:
    """Each topic has one home, so a page that grows past its limit is probably repeating another."""
    raw = (SITE_DIR / name).read_text(encoding="utf-8")
    words = re.sub(r"<[^>]+>", " ", raw.split("<main", 1)[1].split("</main>", 1)[0])
    assert len(words.split()) < limit
    for jargon in ("scoped secret proxy", "hmac", "loopback", "guarded tool", "review gates and", "in-memory",
                   "allowlisted", "separate git worktrees"):
        assert jargon not in words.lower(), f"{name}: {jargon}"


@pytest.mark.parametrize("path", sorted(SITE_DIR.glob("*.html")), ids=lambda p: p.name)
def test_no_page_says_windows_is_unsupported(path: Path) -> None:
    lower = _read_lower(path)
    for stale in ("runs on macos and linux.", "only through wsl2", "natively on windows, or in the cloud"):
        assert stale not in lower, f"{path.name}: {stale}"


@pytest.mark.parametrize("path", sorted(SITE_DIR.glob("*.html")), ids=lambda p: p.name)
def test_no_small_label_above_the_main_heading(path: Path) -> None:
    before_heading = path.read_text(encoding="utf-8").split("<main", 1)[1].split("<h1", 1)[0]
    assert "section-eyebrow" not in before_heading
