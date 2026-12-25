"""TDD alignment tests for public docs and marketing website pages (Launch Track L-C).

Verifies that README.md, PRIVACY.md, and marketing/getyouros/*.html stay 100%
factual against the live codebase:
- Multi-model support (Claude, Gemini via Antigravity or CLI, Codex chat-only)
- Subscription-first behavior, Agent & Chat Permissions, and licensing
- Privacy & security accuracy (0700/0600 permissions, Host-header protection,
  separate git worktrees without false sandbox claims, zero Google Fonts,
  no false "encrypted tokens" claims)
- Current roadmap (shipped, next Mac .dmg + Tailscale mobile companion, later)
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
ROADMAP_HTML_PATH = SITE_DIR / "roadmap.html"

ASSIGNED_DOC_AND_SITE_FILES = (
    README_PATH,
    PRIVACY_MD_PATH,
    ROADMAP_HTML_PATH,
    PRIVACY_HTML_PATH,
    INDEX_HTML_PATH,
    INSTALL_HTML_PATH,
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


def test_readme_aligns_providers_permissions_license_and_roadmap() -> None:
    text = README_PATH.read_text(encoding="utf-8")
    lower = text.lower()

    # Multi-model chat: Claude, Gemini (Antigravity or CLI), Codex (chat-only;
    # parallel background agents run on Claude Code).
    assert "claude" in lower
    assert "gemini" in lower
    assert "antigravity" in lower
    assert "gemini cli" in lower
    assert "codex" in lower
    assert "chat-only" in lower or "chat today" in lower or "chat only" in lower
    assert "background agents run on claude code" in lower

    # Subscription-first, optional API keys, never silent fallback.
    assert "silent fallback" in lower or "never used as a silent fallback" in lower or "never used by surprise" in lower
    assert "api key" in lower

    # Agent & Chat Permissions setting + built-in shell/email confirmation.
    assert "agent & chat permissions" in lower
    assert "autonomous" in lower
    assert "one-time confirmation" in lower
    assert "shell" in lower and "email" in lower

    # Licensing clarity: yourOS is MIT; ostk has its own separate open-source license.
    assert "mit" in lower
    assert "ostk" in lower and "separate" in lower and "license" in lower

    # Upcoming roadmap summary: native Mac .dmg app and private Tailscale mobile companion.
    assert ".dmg" in lower
    assert "tailscale" in lower
    assert "companion" in lower


# ---------------------------------------------------------------------------
# 2. PRIVACY.md & marketing/getyouros/privacy.html alignment & sync
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [PRIVACY_MD_PATH, PRIVACY_HTML_PATH],
    ids=["PRIVACY.md", "marketing/getyouros/privacy.html"],
)
def test_privacy_docs_and_page_are_factual_and_synced(path: Path) -> None:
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


# ---------------------------------------------------------------------------
# 3. marketing/getyouros/roadmap.html alignment
# ---------------------------------------------------------------------------


def test_roadmap_reflects_shipped_next_and_later_reality() -> None:
    lower = _read_lower(ROADMAP_HTML_PATH)

    # Shipped / Available today
    assert "claude" in lower
    assert "gemini" in lower
    assert "codex" in lower
    assert "4-bucket" in lower or "four-bucket" in lower
    assert "self-hosted" in lower or "bundled locally" in lower
    assert "host-header" in lower or "host header" in lower
    assert "multi-device chat sync" in lower

    # Next up: native Mac app (.dmg) + private iPhone & iPad companion over Tailscale
    assert ".dmg" in lower
    assert "menu-bar" in lower or "menu bar" in lower
    assert "bundled python" in lower
    assert "guided onboarding" in lower
    assert "iphone" in lower and "ipad" in lower
    assert "tailscale" in lower
    assert "pairing" in lower
    assert "push notifications" in lower
    assert "remote approvals" in lower

    # Later: cross-provider agent handoff + local OpenAI-compatible endpoints
    assert "cross-provider" in lower and "handoff" in lower
    assert "ollama" in lower and "lm studio" in lower
    assert "openai-compatible" in lower


# ---------------------------------------------------------------------------
# 4. marketing/getyouros/index.html & install.html alignment
# ---------------------------------------------------------------------------


def test_marketing_index_aligns_providers_and_honest_claims() -> None:
    lower = _read_lower(INDEX_HTML_PATH)

    assert "claude" in lower
    assert "gemini" in lower
    assert "codex" in lower
    assert "background agents run on claude code" in lower or "parallel background agents run on claude code" in lower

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

    assert "macos" in lower and "linux" in lower
    assert "python 3.11" in lower
    assert "node.js 18" in lower or "node 18" in lower
    assert "claude code" in lower
    assert "gemini" in lower
    assert "codex" in lower


# ---------------------------------------------------------------------------
# 5. Style, hygiene, personal branding, and HTML validity checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [README_PATH, PRIVACY_MD_PATH, *sorted(SITE_DIR.glob("*.html"))],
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
