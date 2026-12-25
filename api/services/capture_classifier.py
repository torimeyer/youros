"""Deterministic, zero-network classifier for quick capture and context handoffs.

Priority order:
  1. Reminder: explicit reminder cues ("remind me...", "text me...", "reminder:")
     or natural-language time cues parsed via services.reminders.parse_reminder
     (including named dayparts like "tomorrow morning" or "tonight").
  2. Memory: preference or personal fact phrases via services.memory_trigger
     ("remember that...", "always...", "I prefer...", "prefer...", "from now on...").
  3. Task: everything else, with P1 priority for urgent/asap/critical cues and
     best-effort repo matching against discovered local repositories.

All inputs are redacted with services.secret_scanner.redact_secrets before
classification or output assembly.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import services.memory_trigger as memory_trigger
import services.reminders as reminders_svc
import services.secret_scanner as secret_scanner

_EXPLICIT_REMINDER_RE = re.compile(
    r"(?:^|\b)(?:remind\s+me|reminder\s*:|text\s+me)\b",
    re.IGNORECASE,
)

# "remind me at 4pm to X" or "remind me tomorrow morning to X" or "remind me in 10 min to X"
_REMIND_ME_SPLIT_TO_RE = re.compile(
    r"^remind\s+me\b.*?\bto\s+(.+)$",
    re.IGNORECASE,
)
_REMIND_ME_PREFIX_RE = re.compile(
    r"^(?:remind\s+me(?:\s+to)?|reminder\s*:)\s*",
    re.IGNORECASE,
)

# Named daypart phrases that do not include an explicit clock time.
_DAYPART_MAP: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\btomorrow\s+morning\b", re.IGNORECASE), "tomorrow at 9:00am"),
    (re.compile(r"\btomorrow\s+afternoon\b", re.IGNORECASE), "tomorrow at 2:00pm"),
    (re.compile(r"\btomorrow\s+(?:evening|night)\b", re.IGNORECASE), "tomorrow at 6:00pm"),
    (re.compile(r"\bthis\s+morning\b", re.IGNORECASE), "at 9:00am"),
    (re.compile(r"\bthis\s+afternoon\b", re.IGNORECASE), "at 2:00pm"),
    (re.compile(r"\b(?:this\s+evening|tonight)\b", re.IGNORECASE), "at 6:00pm"),
    (re.compile(r"\b(?:at\s+)?(?:noon|midday)\b", re.IGNORECASE), "at 12:00pm"),
)

_DAYPART_CLEANUP_RE = re.compile(
    r"\b(?:tomorrow\s+(?:morning|afternoon|evening|night)|"
    r"this\s+(?:morning|afternoon|evening)|"
    r"tonight|(?:at\s+)?(?:noon|midday))\b",
    re.IGNORECASE,
)

_EXPLICIT_CLOCK_RE = re.compile(
    r"\b(?:at\s+)?(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2})\b",
    re.IGNORECASE,
)

_BARE_PREFER_RE = re.compile(
    r"^(?:(?:please|just|always|note\s+that|note:)\s+)*prefer\s+(?!not\b)(.+)",
    re.IGNORECASE | re.DOTALL,
)

_LEADING_THAT_RE = re.compile(r"^that\s+", re.IGNORECASE)

_URGENT_RE = re.compile(r"\b(?:urgent|asap|critical)\b", re.IGNORECASE)

_TASK_PREFIX_RE = re.compile(
    r"^(?:todo|task|add\s+(?:a\s+)?task)\s*[:,-]\s*",
    re.IGNORECASE,
)

_GIT_HOST_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org)/[^/\s]+/([^/\s?#]+)",
    re.IGNORECASE,
)


def _safe_zoneinfo(tz: str) -> tuple[str, ZoneInfo]:
    try:
        return tz, ZoneInfo(tz)
    except Exception:
        return "UTC", ZoneInfo("UTC")


def _clean_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _augment_dayparts(text: str) -> tuple[str, bool]:
    """Rewrite named dayparts (e.g. 'tomorrow morning') into explicit clock times
    when no explicit clock time is already present."""
    if _EXPLICIT_CLOCK_RE.search(text):
        return text, False
    updated = text
    matched = False
    for pattern, replacement in _DAYPART_MAP:
        if pattern.search(updated):
            updated = pattern.sub(replacement, updated)
            matched = True
            break
    return updated, matched


def _clean_reminder_title(raw_text: str, parsed_text: str) -> str:
    """Produce a concise, capitalized reminder title free of time/prefix noise."""
    candidate = raw_text.strip()
    split_m = _REMIND_ME_SPLIT_TO_RE.match(candidate)
    if split_m:
        body = split_m.group(1)
        body = _DAYPART_CLEANUP_RE.sub("", body)
        cleaned = reminders_svc._strip_meta(body)
        cleaned = _REMIND_ME_PREFIX_RE.sub("", cleaned).strip()
        if cleaned:
            return cleaned[0].upper() + cleaned[1:]

    title = _DAYPART_CLEANUP_RE.sub("", parsed_text)
    title = _REMIND_ME_PREFIX_RE.sub("", title)
    title = re.sub(r"^\s*to\s+", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s{2,}", " ", title).strip(" ,:-")
    if not title:
        title = parsed_text.strip()
    return title[0].upper() + title[1:] if title else raw_text.strip()


def parse_reminder_phrase(
    text: str,
    *,
    tz: str = "UTC",
    now: Optional[datetime] = None,
) -> dict:
    """Inspect *text* for reminder cues and parse any fire time.

    Returns a dict with:
      - is_reminder: bool
      - has_time: bool
      - title: str
      - fire_at_utc: Optional[datetime]
      - fire_at_local: Optional[datetime]
      - channel: str
    """
    tz_name, zone = _safe_zoneinfo(tz)
    explicit_cue = bool(_EXPLICIT_REMINDER_RE.search(text))
    augmented, matched_daypart = _augment_dayparts(text)

    try:
        parsed = reminders_svc.parse_reminder(augmented, tz=tz_name, now=now)
    except ValueError:
        parsed = {
            "text": text.strip(),
            "fire_at_utc": None,
            "channel": "default",
            "has_time": False,
        }

    has_time = bool(parsed.get("has_time")) or matched_daypart
    is_reminder = explicit_cue or has_time
    if not is_reminder:
        return {
            "is_reminder": False,
            "has_time": False,
            "title": text.strip(),
            "fire_at_utc": None,
            "fire_at_local": None,
            "channel": "default",
        }

    fire_utc = parsed.get("fire_at_utc") if has_time else None
    fire_local = fire_utc.astimezone(zone) if isinstance(fire_utc, datetime) else None
    title = _clean_reminder_title(text, str(parsed.get("text") or text))
    return {
        "is_reminder": True,
        "has_time": has_time and fire_utc is not None,
        "title": title,
        "fire_at_utc": fire_utc,
        "fire_at_local": fire_local,
        "channel": str(parsed.get("channel") or "default"),
    }


def _extract_git_slugs(values: list[str]) -> list[str]:
    slugs: list[str] = []
    for val in values:
        for match in _GIT_HOST_URL_RE.finditer(val):
            slug = match.group(1).strip()
            if slug.lower().endswith(".git"):
                slug = slug[:-4]
            if slug:
                slugs.append(slug.lower())
    return slugs


def _norm_repo_token(name: str) -> str:
    return re.sub(r"[\s_-]+", "-", name.strip().lower())


def match_repo(
    text: str,
    repos: Optional[list[dict]] = None,
    *,
    url: Optional[str] = None,
    app_name: Optional[str] = None,
    window_title: Optional[str] = None,
    fallback_to_active: bool = True,
) -> tuple[Optional[str], Optional[str]]:
    """Infer the best matching repository (repo_path, repo_name) from context.

    Checks, in priority order:
      1. Explicit folder path mention in text, url, or window_title.
      2. GitHub/GitLab/Bitbucket URL repository slug in url or text.
      3. Explicit repo name mention in text, url, window_title, or app_name.
      4. Active repository fallback (when fallback_to_active is True).
    """
    if not repos:
        return None, None

    valid_repos = [
        r for r in repos
        if isinstance(r, dict) and r.get("path") and r.get("name")
    ]
    if not valid_repos:
        return None, None

    home_str = str(Path.home())
    sources_for_path = [s for s in (text, url or "", window_title or "") if s]

    # 1. Explicit folder path match (longest path wins).
    repos_by_path_len = sorted(valid_repos, key=lambda r: len(str(r["path"])), reverse=True)
    for repo in repos_by_path_len:
        rpath = str(repo["path"]).rstrip("/")
        candidates = [rpath]
        if rpath.startswith(home_str):
            candidates.append("~" + rpath[len(home_str):])
        for hay in sources_for_path:
            for cand in candidates:
                if cand and cand in hay:
                    return str(repo["path"]), str(repo["name"])

    # 2. Git host URL slug match (url takes precedence over embedded URLs in text).
    url_slugs = _extract_git_slugs([s for s in (url or "", text) if s])
    if url_slugs:
        for slug in url_slugs:
            slug_norm = _norm_repo_token(slug)
            for repo in valid_repos:
                rname = str(repo["name"])
                if rname.lower() == slug or _norm_repo_token(rname) == slug_norm:
                    return str(repo["path"]), rname

    # 3. Explicit repo name mention (longest name wins, checking text > url > window_title > app_name).
    repos_by_name_len = sorted(valid_repos, key=lambda r: len(str(r["name"])), reverse=True)
    name_haystacks = [s for s in (text, url or "", window_title or "", app_name or "") if s]
    for hay in name_haystacks:
        hay_lower = hay.lower()
        for repo in repos_by_name_len:
            rname = str(repo["name"])
            rname_lower = rname.lower()
            variants = {rname_lower}
            if "-" in rname_lower:
                variants.add(rname_lower.replace("-", " "))
            if "_" in rname_lower:
                variants.add(rname_lower.replace("_", " "))
            for variant in variants:
                pattern = re.compile(
                    r"(?<![A-Za-z0-9_])" + re.escape(variant) + r"(?![A-Za-z0-9_])",
                    re.IGNORECASE,
                )
                if pattern.search(hay_lower):
                    return str(repo["path"]), rname

    # 4. Fail-open to the active repo.
    if fallback_to_active:
        for repo in valid_repos:
            if repo.get("is_active"):
                return str(repo["path"]), str(repo["name"])

    return None, None


def _match_memory(clean_text: str) -> Optional[tuple[str, str]]:
    """Return (section, cleaned_bullet) if *clean_text* is a memory/preference capture."""
    extracted = memory_trigger.match_trigger(clean_text)
    if extracted is not None:
        bullet = _LEADING_THAT_RE.sub("", extracted).strip()
        if bullet:
            section = memory_trigger.classify_section(bullet)
            return section, bullet

    bare_prefer = _BARE_PREFER_RE.match(clean_text)
    if bare_prefer:
        body = bare_prefer.group(1).strip()
        if body:
            return "Preferences", f"Prefer {body}"

    return None


def classify_capture(
    text: str,
    *,
    repos: Optional[list[dict]] = None,
    url: Optional[str] = None,
    app_name: Optional[str] = None,
    window_title: Optional[str] = None,
    tz: str = "UTC",
    now: Optional[datetime] = None,
) -> dict:
    """Deterministically classify a quick-capture utterance into reminder, memory, or task."""
    raw_text = (text or "").strip()
    redacted_text = secret_scanner.redact_secrets(raw_text)
    redacted_secrets = redacted_text != raw_text

    clean_url = None
    if url:
        redacted_url = secret_scanner.redact_secrets(url.strip())
        if redacted_url != url.strip():
            redacted_secrets = True
        clean_url = redacted_url

    clean_app = None
    if app_name:
        redacted_app = secret_scanner.redact_secrets(app_name.strip())
        if redacted_app != app_name.strip():
            redacted_secrets = True
        clean_app = redacted_app

    clean_window = None
    if window_title:
        redacted_win = secret_scanner.redact_secrets(window_title.strip())
        if redacted_win != window_title.strip():
            redacted_secrets = True
        clean_window = redacted_win

    clean_text = _clean_whitespace(redacted_text)

    # Priority 1: Reminder
    rem = parse_reminder_phrase(clean_text, tz=tz, now=now)
    if rem["is_reminder"]:
        fire_utc = rem["fire_at_utc"]
        fire_local = rem["fire_at_local"]
        return {
            "kind": "reminder",
            "title": rem["title"],
            "section": None,
            "priority": None,
            "fire_at_utc": fire_utc.isoformat() if isinstance(fire_utc, datetime) else None,
            "fire_at_local": fire_local.isoformat() if isinstance(fire_local, datetime) else None,
            "repo_path": None,
            "repo_name": None,
            "confidence": "high",
            "redacted_secrets": redacted_secrets,
        }

    # Priority 2: Memory
    mem = _match_memory(clean_text)
    if mem is not None:
        section, bullet = mem
        return {
            "kind": "memory",
            "title": bullet,
            "section": section,
            "priority": None,
            "fire_at_utc": None,
            "fire_at_local": None,
            "repo_path": None,
            "repo_name": None,
            "confidence": "high",
            "redacted_secrets": redacted_secrets,
        }

    # Priority 3: Task
    task_title = _TASK_PREFIX_RE.sub("", clean_text).strip() or clean_text
    priority = "P1" if _URGENT_RE.search(clean_text) else "P2"
    repo_path, repo_name = match_repo(
        clean_text,
        repos,
        url=clean_url,
        app_name=clean_app,
        window_title=clean_window,
        fallback_to_active=True,
    )
    return {
        "kind": "task",
        "title": task_title,
        "section": None,
        "priority": priority,
        "fire_at_utc": None,
        "fire_at_local": None,
        "repo_path": repo_path,
        "repo_name": repo_name,
        "confidence": "medium",
        "redacted_secrets": redacted_secrets,
    }
