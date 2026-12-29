"""Briefing service.

Generates a short daily briefing using Claude whenever the user asks for
it. State lives in ~/.youros/briefing_state.json so it never touches the
repo and survives git pulls.

Also generates structured action items alongside the text briefing. Each
action item has a type, label, action_url, and context so the dashboard
can render one-click buttons.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from services.atomic_io import atomic_write_json
from services.platform_helpers import strftime_portable
from services.settings_store import settings_store
from services.youros_paths import youros_home

MYOS_DIR = youros_home()
BRIEFING_STATE_PATH = MYOS_DIR / "briefing_state.json"


def _load_state() -> dict:
    import services.briefing as _self
    state_path: Path = _self.BRIEFING_STATE_PATH
    state_path.parent.mkdir(parents=True, exist_ok=True)
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def _save_state(state: dict) -> None:
    import services.briefing as _self
    state_path: Path = _self.BRIEFING_STATE_PATH
    atomic_write_json(state_path, state)


def _today_str() -> str:
    import services.briefing as _self
    return _self.datetime.now().strftime("%Y-%m-%d")


def should_show_briefing() -> bool:
    """Return True when the briefing should be shown right now.

    Returns False when the briefing setting is disabled or when the user
    has already dismissed today's briefing. There is no time-of-day gate:
    the briefing can be requested at any hour.
    """
    # Respect the setting (defaults to True for new installs via schema default)
    if not settings_store.get("briefing_enabled", True):
        return False

    state = _load_state()
    today = _today_str()

    # Already dismissed today
    if state.get("dismissed_date") == today:
        return False

    # Cached briefing for today exists, serve it
    if state.get("last_shown") == today and state.get("briefing"):
        return True

    # Not shown yet today, show it
    if state.get("last_shown") != today:
        return True

    return False


def get_cached_briefing() -> Optional[str]:
    """Return today's cached briefing text, or None if not yet generated."""
    state = _load_state()
    today = _today_str()
    if state.get("last_shown") == today and state.get("briefing"):
        return state["briefing"]
    return None


def _is_active_task(t: dict) -> bool:
    """A task is 'active' for briefing purposes if it is anything other
    than closed. ostk emits 'open' and 'in_progress' as distinct
    statuses. The briefing used to filter strictly for status == 'open'
    and silently skipped every in_progress P0, so Tori's highest
    priority work was invisible the moment an agent picked it up.
    Regression guard for needle 280. Same rule as Tasks.tsx isActiveTask.
    """
    return t.get("status") != "closed"


def _is_briefing_task(t: dict) -> bool:
    """A task is eligible for the briefing's top-task picker when it is
    both active (open or in_progress) AND passes the shared user-facing
    visibility filter. That filter hides e2e smoke leftovers and session
    tasks the SessionStart hook files for each Claude session. Without
    this second gate the briefing narrated e2e rows and 'Session in
    torios' as the top open P1 even though the Tasks page and the
    sidebar badge (via /api/tasks/counts) had hidden them. Keeping the
    briefing, the Tasks page, and the sidebar on the same helper makes
    'shipped' mean the same thing on every surface.

    Also gates on ``is_throwaway_task`` so a bare ``DIAGNOSE`` prefix,
    a ``PROBE``/``SCRATCH``/``TEMP`` prefix, or an accidental LLM dump
    filed as a task never surfaces as the narrated top open task.
    """
    from services.task_visibility import is_throwaway_task, is_visible_task
    return (
        _is_active_task(t)
        and is_visible_task(t)
        and not is_throwaway_task(t)
    )


async def _task_count_changed() -> bool:
    """Return True if the number of active, visible P0/P1 tasks differs
    from when the briefing was cached. Uses the same ``_is_briefing_task``
    gate as ``generate_briefing`` so the cached count and the regenerated
    count agree on what counts as a task.
    """
    from services.ostk import ostk, OstkError
    state = _load_state()
    cached_count = state.get("task_count")
    if cached_count is None:
        return False  # no baseline, treat as fresh
    try:
        # Pull every task (no status filter) so in_progress rows still
        # count toward the priority tally. Filtering in Python lets us
        # treat open and in_progress as the same bucket while also
        # stripping session and e2e tasks the user has hidden.
        all_tasks = await ostk.list_tasks()
        current = len([
            t for t in all_tasks
            if _is_briefing_task(t) and t.get("priority") in ("P0", "P1")
        ])
        return current != cached_count
    except OstkError:
        return False


async def _gather_briefing_facts() -> dict:
    """Gather ONLY verified, grounded facts for the briefing.

    Returns a dict with:
      - events: list of today's calendar events (title + time string)
      - priority_tasks: sorted P0/P1 open tasks with age and unblock count
      - top_compound: highest-leverage task dict or None
      - closed_yesterday: list of task titles closed yesterday
      - p0p1_count: count of open P0/P1 tasks (for staleness cache)

    Nothing in this dict is invented. If a data source fails, the key is
    set to an empty list so the renderer knows there is no data there.
    """
    from services.ostk import ostk, OstkError

    facts: dict = {
        "events": [],
        "priority_tasks": [],
        "top_compound": None,
        "closed_yesterday": [],
        "p0p1_count": 0,
    }

    if not settings_store.get("briefing_enabled", True):
        return facts

    # Calendar events
    try:
        from services.google_auth import is_authenticated
        if is_authenticated():
            from services import calendar as cal_service
            events = await cal_service.get_today_events()
            for ev in events or []:
                title = ev.get("summary", "Untitled")
                start = (ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or "")
                time_str = ""
                if start:
                    try:
                        dt = datetime.fromisoformat(start)
                        time_str = strftime_portable(dt, "%-I:%M %p").lower()
                    except Exception:
                        time_str = ""
                facts["events"].append({"title": title, "time": time_str})
    except Exception:
        pass

    # Open P0 and P1 tasks, sorted by priority then age
    try:
        all_tasks = await ostk.list_tasks()
        active_tasks = [t for t in all_tasks if _is_briefing_task(t)]
        priority_order = {"P0": 0, "P1": 1}
        priority_tasks = sorted(
            [t for t in active_tasks if t.get("priority") in ("P0", "P1")],
            key=lambda t: (
                priority_order.get(t.get("priority", "P1"), 1),
                t.get("created_at", "9999"),
            ),
        )
        facts["p0p1_count"] = len(priority_tasks)

        # Compute compound scores for display.
        open_ids = {t.get("id", "") for t in active_tasks}
        blocks_graph: dict[str, set] = {}
        for t in all_tasks:
            tid = t.get("id", "")
            for bid in (t.get("blocks") or []):
                blocks_graph.setdefault(tid, set()).add(bid)
            for did in (t.get("depends_on") or []):
                blocks_graph.setdefault(did, set()).add(tid)
        compound_scores: dict[str, int] = {}
        for tid in open_ids:
            visited: set = set()
            queue = list(blocks_graph.get(tid, set()))
            while queue:
                nid = queue.pop(0)
                if nid in visited or nid == tid:
                    continue
                visited.add(nid)
                if nid in open_ids:
                    queue.extend(blocks_graph.get(nid, set()))
            count = len(visited & open_ids)
            if count > 0:
                compound_scores[tid] = count

        today = datetime.now(timezone.utc)
        for t in priority_tasks[:5]:
            age_days = 0
            created = t.get("created_at", "")
            if created:
                try:
                    age_days = (today - datetime.fromisoformat(created)).days
                except Exception:
                    age_days = 0
            facts["priority_tasks"].append({
                "id": t.get("id", ""),
                "title": t.get("title", "Untitled"),
                "priority": t.get("priority", ""),
                "age_days": age_days,
                "unblocks": compound_scores.get(t.get("id", ""), 0),
            })
    except OstkError:
        pass

    # Highest-leverage compound
    try:
        compounds = await ostk.get_compounds()
        if compounds:
            top = compounds[0]
            facts["top_compound"] = {
                "title": top.get("title", "Untitled"),
                "blocks_count": top.get("blocks_count", 0),
            }
    except OstkError:
        pass

    # Yesterday's closed tasks (titles only, filtered).
    #
    # Uses ``is_throwaway_task`` which supersedes ``is_test_task``: it
    # catches the same DIAGNOSE_TEST / DIAGNOSE2 / pls-delete rows plus
    # bare ``DIAGNOSE`` prefixes, ``PROBE``/``SCRATCH``/``TEMP`` prefixes,
    # and accidental LLM response dumps that got filed as tasks. Without
    # this broader helper, titles like "Chat interface displays two
    # response panels ..." leaked into the briefing's "5 tasks closed
    # yesterday" line even after the earlier test-task filter.
    try:
        from datetime import timedelta
        from services.task_visibility import (
            is_e2e_task,
            is_session_task,
            is_throwaway_task,
        )
        yesterday_str = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        all_tasks_full = await ostk.list_tasks()
        closed = [
            t for t in all_tasks_full
            if t.get("status") == "closed"
            and (t.get("closed_at", "") or "").startswith(yesterday_str)
            and not is_session_task(t)
            and not is_e2e_task(t)
            and not is_throwaway_task(t)
        ]
        facts["closed_yesterday"] = [t.get("title", "Untitled") for t in closed]
    except Exception:
        pass

    return facts


def _render_briefing_from_facts(facts: dict) -> str:
    """Render the briefing text deterministically from verified facts.

    This is the grounding gate. Every sentence here is built by string
    templating from the facts dict. No free-form text, no LLM call, no
    possibility of invented task names, fabricated features, or made-up
    recap claims. If the facts dict does not contain a fact, we do not
    write a sentence about it.
    """
    paragraphs: list[str] = []

    # Calendar block: one bullet per event so each entry is easy to scan.
    events = facts.get("events") or []
    if events:
        count_word = "one event" if len(events) == 1 else f"{len(events)} events"
        bullet_lines = []
        for ev in events:
            if ev.get("time"):
                bullet_lines.append(f"- {ev['time']}: {ev['title']}")
            else:
                bullet_lines.append(f"- {ev['title']}")
        paragraphs.append(
            f"You have {count_word} on the calendar today:\n" + "\n".join(bullet_lines)
        )
    else:
        paragraphs.append("Your calendar is clear today.")

    # Yesterday recap: its own paragraph, each title on its own bullet.
    # Only include this section when at least one task was closed yesterday.
    closed = facts.get("closed_yesterday") or []
    if closed:
        if len(closed) == 1:
            paragraphs.append(f"One task closed yesterday: **{closed[0]}**.")
        else:
            shown = closed[:3]
            rest = len(closed) - len(shown)
            bullet_lines = "\n".join(f"- **{t}**" for t in shown)
            if rest > 0:
                paragraphs.append(
                    f"{len(closed)} tasks closed yesterday:\n{bullet_lines}\n- and {rest} more."
                )
            else:
                paragraphs.append(f"{len(closed)} tasks closed yesterday:\n{bullet_lines}")

    # Paragraph 2: top task to work on.
    p2_parts: list[str] = []
    priority_tasks = facts.get("priority_tasks") or []
    top_compound = facts.get("top_compound")

    if top_compound and top_compound.get("blocks_count", 0) > 1:
        count = top_compound["blocks_count"]
        task_word = "task" if count == 1 else "tasks"
        p2_parts.append(
            f"The highest-leverage task is **{top_compound['title']}**. "
            f"Finishing it unblocks {count} other {task_word}."
        )
    elif priority_tasks:
        top = priority_tasks[0]
        age = top["age_days"]
        age_str = (
            "new today" if age == 0
            else f"open for {age} day" if age == 1
            else f"open for {age} days"
        )
        p2_parts.append(
            f"The top task to work on is **{top['title']}**. "
            f"It is a {top['priority']} and has been {age_str}."
        )
    else:
        p2_parts.append("No high-priority tasks are open right now.")

    paragraphs.append(" ".join(p2_parts))

    return "\n\n".join(paragraphs)


async def generate_briefing() -> str:
    """Generate a grounded briefing from verified data and cache it.

    The briefing is rendered deterministically from a facts dict built
    by _gather_briefing_facts(). No free-form language model call is
    made in this path. Every sentence in the output is templated from
    ostk data, calendar data, or filtered task data. This is the fix
    for the Okta hallucination: if we never ask a model to write free
    text, a model cannot invent tasks, features, or recap claims.

    Kept the function name and cache shape so callers and tests that
    import generate_briefing do not break.
    """
    if not settings_store.get("briefing_enabled", True):
        return ""

    facts = await _gather_briefing_facts()
    briefing = _render_briefing_from_facts(facts)

    state = _load_state()
    state["last_shown"] = _today_str()
    state["briefing"] = briefing
    state["task_count"] = facts.get("p0p1_count", 0)
    state.pop("dismissed_date", None)
    _save_state(state)

    return briefing


async def _call_claude(prompt: str) -> str:
    """Make a single non-streaming call to Claude and return the text response."""
    messages = [{"role": "user", "content": prompt}]

    # Try the local claude CLI for a non-streaming call
    from services import claude_code_provider
    if await claude_code_provider.is_claude_code_available():
        try:
            result = await _call_via_cli(prompt)
            if result:
                return result
        except Exception:
            pass

    # A paid key only when the account choice allows it
    from services.ai_backend import resolve_ai_backend
    from services.ostk_secrets import get_anthropic_key
    api_key = (await resolve_ai_backend(lambda _name: get_anthropic_key()))["api_key"]

    if not api_key:
        return (
            "Your workspace is ready. "
            "Check your top tasks and have a great day."
        )

    import anthropic
    client = anthropic.AsyncAnthropic(api_key=api_key)
    response = await client.messages.create(
        model="claude-haiku-4-5",
        max_tokens=300,
        messages=messages,
    )
    text_blocks = [b.text for b in response.content if hasattr(b, "text")]
    return " ".join(text_blocks).strip()


async def _call_via_cli(prompt: str) -> str:
    """Use the local claude CLI binary for a non-streaming single call."""
    import asyncio
    import subprocess

    from services.cli_paths import resolve_cli_binary

    claude_path = resolve_cli_binary("claude")
    if not claude_path:
        return ""

    from services.claude_code_provider import _build_subprocess_env

    env = _build_subprocess_env()
    args = [
        claude_path,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--model",
        "sonnet",
    ]

    # ->1806: run the fork+wait inside a worker thread. Forking the heavy
    # backend via asyncio.create_subprocess_exec ON the event-loop thread
    # stalls TLS handshakes and wedges the worker (binds :8000, returns 000).
    # subprocess.run releases the GIL across fork/exec/wait, so the loop stays
    # responsive while this runs in the thread.
    try:
        result = await asyncio.to_thread(
            lambda: subprocess.run(
                args,
                capture_output=True,
                timeout=60,
                env=env,
            )
        )
    except Exception:
        return ""

    if result.returncode != 0:
        return ""

    text = result.stdout.decode("utf-8", errors="replace").strip()
    # claude -p --output-format json returns a JSON object with a "result" field
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            result = data.get("result") or data.get("content") or ""
            if isinstance(result, str):
                return result.strip()
            if isinstance(result, list):
                parts = [b.get("text", "") for b in result if isinstance(b, dict) and b.get("type") == "text"]
                return " ".join(parts).strip()
    except (json.JSONDecodeError, AttributeError):
        pass

    return text


def dismiss_briefing() -> None:
    """Mark today's briefing as dismissed so it does not show again today."""
    state = _load_state()
    state["dismissed_date"] = _today_str()
    _save_state(state)


def get_cached_action_items() -> list[dict] | None:
    """Return cached action items, or None if not yet generated.

    Action items are generated alongside the briefing. They are valid
    as long as they exist in state. They get refreshed on the next
    briefing generation cycle.

    Defensive filter: the briefing no longer surfaces ``review_agent``
    cards (see ``generate_action_items``). But caches written by older
    code still carry those entries, and the next regeneration is only
    triggered when the task count changes, so a "Review failed: ..."
    card can linger for hours after the upgrade. Strip them on read so
    the rule applies to the stale cache immediately, without waiting
    for the next regeneration. Mirrors the "server-side filter at the
    source" fix rule so deprecated card types never leak through.
    """
    state = _load_state()
    items = state.get("action_items")
    if not items:
        return items
    filtered = [i for i in items if i.get("type") != "review_agent"]
    # If the stale cache carried review_agent entries, persist the
    # scrubbed list so subsequent reads skip the filter pass entirely
    # and the state file stops carrying deprecated data.
    if len(filtered) != len(items):
        state["action_items"] = filtered
        try:
            _save_state(state)
        except Exception:
            # Best effort scrub. If the write fails we still return the
            # filtered list above so the caller is not affected.
            pass
    return filtered


_NO_REPLY_SENDER_TOKENS: tuple[str, ...] = (
    "noreply",
    "no-reply",
    "no.reply",
    "donotreply",
    "do-not-reply",
    "do.not.reply",
    "mailer-daemon",
    "notifications@",
    "receipts@",
    "orders@",
    "billing@",
    "invoices@",
    "shipping@",
    "automated@",
    "jobalerts-",
    "updates-noreply",
    "editors-noreply",
    "customerio",
    "announcements@",
)

# Regex patterns for marketing / bulk-mail subdomains. Real personal
# addresses almost never use these subdomain prefixes. "email."
# subdomains in particular are the canonical Customer.io / ESP pattern.
_BULK_SUBDOMAIN_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"(^|\.)express\.medallia\.com$"),
    re.compile(r"(^|\.)mail\.beehiiv\.com$"),
    re.compile(r"(^|\.)email\.[^.]+\.[^.]+$"),  # email.brand.tld
    re.compile(r"(^|\.)rs\.email\.[^.]+\.[^.]+$"),
    re.compile(r"(^|\.)e\.[^.]+\.com$"),
)

_TRANSACTIONAL_SUBJECT_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"^\s*receipt\b", re.I),
    re.compile(r"\byour receipt\b", re.I),
    re.compile(r"\bfinal receipt\b", re.I),
    re.compile(r"\border confirmation\b", re.I),
    re.compile(r"\border\s*#", re.I),
    re.compile(r"\binvoice\s*#", re.I),
    re.compile(r"\byour order\b", re.I),
    re.compile(r"\byour subscription\b", re.I),
    re.compile(r"\bthank you for your order\b", re.I),
    re.compile(r"\bhas shipped\b", re.I),
    re.compile(r"\bdelivery confirmation\b", re.I),
    re.compile(r"\bpayment received\b", re.I),
    re.compile(r"\bstatement is available\b", re.I),
    re.compile(r"\bstatement is ready\b", re.I),
    re.compile(r"\baccount statement\b", re.I),
    re.compile(r"\bwe processed your claim\b", re.I),
    re.compile(r"\bwe.?ve received your payment\b", re.I),
    re.compile(r"\bpayment information\b", re.I),
    re.compile(r"\bgrading notification\b", re.I),
    re.compile(r"\bcirculation summary\b", re.I),
    re.compile(r"\bdelivery status notification\b", re.I),
)

_TRANSACTIONAL_DOMAINS: tuple[str, ...] = (
    "kroger.com",
    "doordash.com",
    "ubereats.com",
    "instacart.com",
    "stripe.com",
    "intuit.com",
    "paypal.com",
    "service.paypal.com",
    "paymentus.com",
    "patient-message.com",
    "securepatientmessage.com",
    "follettdestiny.com",
    "experian.com",
    "s.usa.experian.com",
    "services.discover.com",
    "mem.usaa.com",
    "document.cigna.com",
    "amazonses.com",
    "email.amazon.com",
    "shipment-tracking.amazon.com",
    "order-update.amazon.com",
)

_KEEP_SUBJECT_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"^\s*re\s*:", re.I),
    re.compile(r"^\s*fwd?\s*:", re.I),
)

_KEEP_BODY_PHRASES: tuple[str, ...] = (
    "can you",
    "could you",
    "please confirm",
    "let me know",
    "thoughts?",
    "what do you think",
    "are you able",
    "would you be able",
    "any chance",
)


def is_actionable_for_reply(email: dict) -> bool:
    """Return True only when an unread email is plausibly reply-worthy.

    The briefing surfaces a Reply-to card for each unread email, but most
    unread mail for a normal user is transactional: receipts, order
    confirmations, school notifications, credit card statements. Those
    are not things the user replies to. This helper filters them out.

    Hard exclusions (evaluated FIRST, before any action-phrase matching):
      * Sender is a no-reply / notifications / automated / mailer-daemon
        address.
      * Subject matches a transactional phrase like "Receipt", "Your
        order", "Payment received", "has shipped".
      * Sender domain is a known transactional domain, transactional
        subdomain (receipts/orders/invoices/billing), or bulk/marketing
        subdomain.
      * Gmail flagged the message with a ``List-Unsubscribe`` header
        (bulk / marketing).

    Positive signals (evaluated only after the exclusion checks pass):
      * Subject starts with ``Re:`` or ``Fwd:``.
      * Subject ends with a question mark.
      * Snippet / body contains an explicit action phrase like
        "can you", "please confirm", "let me know".

    Input tolerates either the Gmail-service shape
    (``from_name``/``from_email``) or the older ``from`` string shape
    used by some callers.
    """
    subject = (email.get("subject") or "").strip()
    snippet = (email.get("snippet") or email.get("body") or "").strip()

    from_email = (email.get("from_email") or "").strip().lower()
    from_name = (email.get("from_name") or "").strip()
    from_raw = (email.get("from") or "").strip()
    # If we only got the combined "From" string, pull the email out of it.
    if not from_email and from_raw:
        # Very small parse. Prefers what is inside <...> when present.
        m = re.search(r"<([^>]+)>", from_raw)
        from_email = (m.group(1) if m else from_raw).strip().lower()
        if not from_name:
            from_name = from_raw.split("<", 1)[0].strip() or from_raw

    # ---- Skip FIRST: automated / no-reply senders, transactional/bulk
    # domains, and List-Unsubscribe mail must NEVER be rescued by Re:,
    # Fwd:, or action phrases like "let me know" or "please confirm". ----
    local_part = from_email.split("@", 1)[0] if "@" in from_email else from_email
    domain_part = from_email.split("@", 1)[1] if "@" in from_email else ""
    full_addr = from_email
    name_lc = from_name.lower()
    for token in _NO_REPLY_SENDER_TOKENS:
        if token in full_addr or token in name_lc:
            return False
        # "notifications@", "receipts@", etc. are checked as local-part prefixes.
        if token.endswith("@") and local_part.startswith(token[:-1]):
            return False

    # ---- Skip: known transactional domain (or subdomain of one). ----
    if domain_part:
        for known in _TRANSACTIONAL_DOMAINS:
            if domain_part == known or domain_part.endswith("." + known):
                return False
        # Subdomains that look transactional, e.g. orders.example.com.
        if re.search(r"(^|\.)(receipts?|orders?|invoices?|billing)\.", domain_part):
            return False
        # Bulk / marketing subdomains like "email.", "e.", "rs.email."
        for pat in _BULK_SUBDOMAIN_PATTERNS:
            if pat.search(domain_part):
                return False

    # ---- Skip: Gmail flagged as bulk mail via List-Unsubscribe header. ----
    # The header can live either at the top level if a caller passed the
    # raw Gmail message through, or inside a ``headers`` dict under that
    # key. Accept both.
    if email.get("list_unsubscribe") or email.get("List-Unsubscribe"):
        return False
    hdrs = email.get("headers") or {}
    if isinstance(hdrs, dict):
        for k in hdrs.keys():
            if k.lower() == "list-unsubscribe":
                return False

    # ---- KEEP human replies/forwards from non-automated, non-bulk senders
    # before checking transactional subject keywords (e.g. a friend replying
    # "Re: Your order for Saturday"). ----
    for pat in _KEEP_SUBJECT_PATTERNS:
        if pat.search(subject):
            return True

    # ---- Skip: transactional subject patterns (for non-reply messages). ----
    for pat in _TRANSACTIONAL_SUBJECT_PATTERNS:
        if pat.search(subject):
            return False

    # ---- KEEP signals (only after exclusion checks pass). ----
    if subject.rstrip().endswith("?"):
        return True
    haystack = f"{subject}\n{snippet}".lower()
    for phrase in _KEEP_BODY_PHRASES:
        if phrase in haystack:
            return True

    # Default: no skip trigger fired and no explicit keep either. Lean
    # toward KEEP so real human email from an unknown contact still
    # surfaces. The skip list above is the conservative filter.
    return True


async def _fetch_tasks_for_action_items() -> list:
    """Fetch all tasks for stale-task detection. Best-effort."""
    try:
        from services.ostk import ostk
        return await ostk.list_tasks()
    except Exception:
        return []


async def _fetch_unread_emails_for_action_items() -> list:
    """Fetch unread Gmail summary if authenticated. Best-effort."""
    try:
        from services.google_auth import is_authenticated
        if not is_authenticated():
            return []
        from services import gmail as gmail_service
        return await gmail_service.get_unread_summary()
    except Exception:
        return []


async def _fetch_events_for_action_items() -> list:
    """Fetch today's calendar events if authenticated. Best-effort."""
    try:
        from services.google_auth import is_authenticated
        if not is_authenticated():
            return []
        from services import calendar as cal_service
        return await cal_service.get_today_events()
    except Exception:
        return []


# Infrastructure / fleet agent name prefixes that the user never spawned
# interactively. These come from demo scripts, overnight fleets, smoke
# scripts, and automated build/fix loops. Even when they hit the API
# directly (source='api') they are myOS internals, not user work, so
# failures from them must not clutter the briefing's Review failed list.
_INFRA_AGENT_NAME_RE = re.compile(
    r"^(demo-smoke-|build-\d+|test-|smoke-|overnight-|fix-|diagnose-|verify-|harden-|dedupe-|cleanup-|backfill-|backend-|template-|tasks-|usage-|github-|calendar-|drive-|inline-|onboarding-|chat-|workflow-|spec-|fleet-build-|dupe-guard-|stale-complete-|reap-|ghost-)",
    re.IGNORECASE,
)


async def _fetch_agent_runs_for_action_items() -> list:
    """Fetch recent failed agent runs. Best-effort. Runs in a thread so
    the synchronous analyze_runs() call does not block the event loop.
    """
    try:
        import asyncio as _aio
        from services import agent_patterns
        runs = await _aio.to_thread(agent_patterns.analyze_runs)
        return runs or []
    except Exception:
        return []


async def generate_action_items() -> list[dict]:
    """Generate structured action items from tasks, emails, and calendar.

    Fans out the three upstream fetches (tasks, unread email, calendar)
    with asyncio.gather so total latency is bounded by the slowest
    single call instead of the sum of all three.

    Each item has: type, label, action_url, context.
    Types: reply_email, close_task, prep_meeting.

    Note: agent failures are intentionally never surfaced as briefing
    cards. Raw "Review failed: <agent>" cards were noisy and not
    actionable in the briefing surface. The Agents page is the one
    place to triage agent state. If the briefing ever needs to flag a
    run that needs retry, add a new card type with a plain-language
    label, not a raw failure.
    """
    import asyncio as _aio

    if not settings_store.get("briefing_enabled", True):
        return []

    items: list[dict] = []

    # Fan out the three upstream fetches in parallel. Each helper catches
    # its own exceptions and returns an empty list on failure, so one
    # broken integration cannot break the briefing.
    all_tasks, unread_emails, events = await _aio.gather(
        _fetch_tasks_for_action_items(),
        _fetch_unread_emails_for_action_items(),
        _fetch_events_for_action_items(),
    )

    # 1. Overdue or stale tasks that could be closed. Run every task
    # through the shared is_visible_task helper so e2e smoke leftovers
    # and session tasks never show up as suggested actions. This keeps
    # the briefing in sync with the Tasks page and the Dashboard focus
    # list. Also drop throwaway rows (DIAGNOSE_TEST, DIAGNOSE2, bare
    # DIAGNOSE, PROBE/SCRATCH/TEMP prefixes, accidental LLM dumps) so
    # they never surface as "Review this 14-day-old P1" cards.
    from services.task_visibility import is_throwaway_task, is_visible_task

    today = datetime.now(timezone.utc)
    for t in all_tasks:
        if not is_visible_task(t):
            continue
        if is_throwaway_task(t):
            continue
        task_id = t.get("id", "")
        title = t.get("title", "Untitled")
        priority = t.get("priority", "")
        created = t.get("created_at", "")
        if created:
            try:
                days_open = (today - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
            except Exception:
                days_open = 0
        else:
            days_open = 0
        # Suggest closing tasks that are P0/P1 and open > 14 days
        if priority in ("P0", "P1") and days_open > 14:
            items.append({
                "type": "close_task",
                "label": f"Review: {title}",
                "action_url": f"/api/tasks/{task_id}",
                "context": f"This {priority} task has been open for {days_open} days. Check if it can be closed.",
            })
            if len(items) >= 5:
                break

    # 2. Unread emails that might need a reply. Filter out transactional
    # mail (receipts, order confirmations, no-reply senders, known
    # transactional domains, bulk mailers flagged by List-Unsubscribe)
    # via is_actionable_for_reply so Reply-to cards only surface email
    # a human would actually reply to. We iterate the full unread list
    # (not just the first 3) and take the first 3 actionable matches so
    # a burst of receipts cannot crowd out real email.
    reply_cards_added = 0
    for msg in unread_emails:
        if reply_cards_added >= 3:
            break
        if not is_actionable_for_reply(msg):
            continue
        subject = msg.get("subject", "No subject")
        # Prefer the richer from_name / from_email shape emitted by
        # services.gmail._parse_message, fall back to the combined
        # "from" string for older callers.
        from_name = msg.get("from_name")
        from_email = msg.get("from_email")
        if from_name and from_email:
            sender = f"{from_name} <{from_email}>"
        elif from_email:
            sender = from_email
        else:
            sender = msg.get("from", "Unknown sender")
        msg_id = msg.get("id", "")
        email_url = (
            f"https://mail.google.com/mail/u/0/#inbox/{msg_id}"
            if msg_id
            else "https://mail.google.com"
        )
        items.append({
            "type": "reply_email",
            "label": f"Reply to: {subject[:60]}",
            "action_url": email_url,
            "context": f"From {sender}.",
        })
        reply_cards_added += 1

    # 3. Upcoming meetings that might need prep
    now = datetime.now(timezone.utc)
    for ev in events[:2]:
        summary = ev.get("summary", "Untitled meeting")
        start_str = ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or ""
        if start_str:
            try:
                start_dt = datetime.fromisoformat(start_str)
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=timezone.utc)
                # Only suggest prep for meetings that have not started yet
                if start_dt > now:
                    time_label = strftime_portable(start_dt, "%-I:%M %p").lower()
                    cal_url = ev.get("htmlLink") or "https://calendar.google.com"
                    items.append({
                        "type": "prep_meeting",
                        "label": f"Prep for: {summary[:50]}",
                        "action_url": cal_url,
                        "context": f"Starts at {time_label}.",
                    })
            except Exception:
                pass

    # 4. Recent agent runs are intentionally NOT surfaced as briefing
    # cards. "Review failed: <agent>" items were noisy and not
    # user-actionable. Agent triage lives on the Agents page. The
    # briefing focuses on calendar, email, and stale task nudges.

    # Cap at 6 items total so the dashboard stays clean
    items = items[:6]

    # Cache results
    state = _load_state()
    state["action_items"] = items
    _save_state(state)

    return items


# ---------------------------------------------------------------------------
# Schedule state & Daily Wrap-Up
# ---------------------------------------------------------------------------


def _schedule_state_path() -> Path:
    """Return the path to briefing_schedule_state.json under youros_home()."""
    return youros_home() / "briefing_schedule_state.json"


def _load_schedule_state() -> dict:
    path = _schedule_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_schedule_state(state: dict) -> None:
    atomic_write_json(_schedule_state_path(), state)


def is_wrapup_dismissed(date_str: Optional[str] = None) -> bool:
    """Return True if the daily wrap-up has been dismissed for the given local date."""
    target = date_str or _today_str()
    state = _load_schedule_state()
    return state.get("wrapup_dismissed_date") == target


def dismiss_wrapup(date_str: Optional[str] = None) -> dict:
    """Mark today's daily wrap-up as dismissed in the atomic schedule state file."""
    target = date_str or _today_str()
    state = _load_schedule_state()
    state["wrapup_dismissed_date"] = target
    _save_schedule_state(state)
    return {"dismissed": True, "date": target}


def _is_timestamp_on_local_date(raw_ts: str, date_str: str) -> bool:
    """Return True if raw_ts falls on local calendar date date_str."""
    if not raw_ts:
        return False
    if raw_ts.startswith(date_str):
        return True
    try:
        parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed.astimezone().strftime("%Y-%m-%d") == date_str
    except ValueError:
        pass
    return False


async def _fetch_wrapup_tasks(today_str: str) -> tuple[list[dict], list[dict]]:
    """Return (closed_today, carry_over_tasks) from ostk, failing open to ([], [])."""
    try:
        from services.ostk import ostk
        from services.task_visibility import (
            is_e2e_task,
            is_session_task,
            is_throwaway_task,
        )

        all_tasks = await ostk.list_tasks()
    except Exception:
        return [], []

    closed_today: list[dict] = []
    for t in all_tasks or []:
        if t.get("status") != "closed":
            continue
        if not _is_timestamp_on_local_date(t.get("closed_at") or "", today_str):
            continue
        if is_session_task(t) or is_e2e_task(t) or is_throwaway_task(t):
            continue
        closed_today.append({
            "id": t.get("id", ""),
            "title": t.get("title", "Untitled"),
            "priority": t.get("priority", ""),
        })

    priority_order = {"P0": 0, "P1": 1}
    active_high = [
        t for t in (all_tasks or [])
        if _is_briefing_task(t) and t.get("priority") in ("P0", "P1")
    ]
    active_high.sort(
        key=lambda t: (
            priority_order.get(t.get("priority", "P1"), 1),
            t.get("created_at", "9999"),
        )
    )
    carry_over_tasks = [
        {
            "id": t.get("id", ""),
            "title": t.get("title", "Untitled"),
            "priority": t.get("priority", ""),
            "status": t.get("status", "open"),
        }
        for t in active_high[:8]
    ]
    return closed_today, carry_over_tasks


_WRAPUP_EXCLUDED_AGENT_PREFIXES: tuple[str, ...] = (
    "chat-",
    "claude-code-",
    "gemini-cli-",
    "antigravity-client-",
    "myos-api-",
)

_WRAPUP_EXCLUDED_AGENT_SOURCES: frozenset[str] = frozenset({
    "chat",
    "audit",
    "hook",
    "daemon",
})

_WRAPUP_EXCLUDED_SUMMARY_PREFIXES: tuple[str, ...] = (
    "Claude Code session",
    "Gemini session",
)


def _is_wrapup_user_agent(run: dict, meta: Optional[dict] = None) -> bool:
    """Return True when a run is a real user-spawned completed background agent."""
    if run.get("status") != "completed":
        return False

    name = str(run.get("name") or "")
    name_lc = name.lower()
    if any(name_lc.startswith(prefix) for prefix in _WRAPUP_EXCLUDED_AGENT_PREFIXES):
        return False

    merged: dict = {}
    if isinstance(meta, dict):
        merged.update(meta)
    merged.update(run)

    source = str(merged.get("source") or "").strip().lower()
    if source in _WRAPUP_EXCLUDED_AGENT_SOURCES:
        return False

    for text in (
        run.get("summary"),
        merged.get("summary"),
        merged.get("description"),
    ):
        text_str = str(text or "").strip()
        if any(text_str.startswith(prefix) for prefix in _WRAPUP_EXCLUDED_SUMMARY_PREFIXES):
            return False

    try:
        from services.agent_filters import is_user_spawned_agent

        if not is_user_spawned_agent(merged):
            return False
    except Exception:
        pass

    return True


def _fetch_wrapup_agent_runs_today(now_local: datetime) -> list[dict]:
    """Return completed user-spawned background agent runs from today, failing open to []."""
    try:
        from routers.since_you_last_looked import _get_completed_agents

        local_midnight = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        since_utc = local_midnight.astimezone(timezone.utc) - timedelta(microseconds=1)
        runs = _get_completed_agents(since_utc)
        try:
            from routers.agents import agent_metadata
        except Exception:
            agent_metadata = {}
        meta_map = agent_metadata if isinstance(agent_metadata, dict) else {}
        return [
            r for r in (runs or [])
            if isinstance(r, dict)
            and _is_wrapup_user_agent(r, meta_map.get(str(r.get("name") or "")))
        ]
    except Exception:
        return []


def _fetch_wrapup_commits_today(now_local: datetime) -> list[dict]:
    """Return today's git commits on the active repo, failing open to []."""
    import subprocess

    repo_dir: Optional[Path] = None
    try:
        from services.ostk import ostk

        cwd_val = getattr(ostk, "cwd", None)
        if cwd_val:
            repo_dir = Path(str(cwd_val))
    except Exception:
        repo_dir = None

    if repo_dir is None or not repo_dir.exists():
        try:
            import config as _config

            repo_dir = Path(_config.PROJECT_ROOT)
        except Exception:
            return []

    git_marker = repo_dir / ".git"
    if not (git_marker.is_dir() or git_marker.is_file()):
        return []

    local_midnight = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    since_iso = local_midnight.isoformat()

    try:
        proc = subprocess.run(
            [
                "git",
                "log",
                f"--since={since_iso}",
                "--format=%h%x1f%s",
                "-n",
                "20",
            ],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except Exception:
        return []

    if proc.returncode != 0 or not proc.stdout:
        return []

    commits: list[dict] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x1f", 1)
        if len(parts) != 2:
            continue
        sha = parts[0].strip()
        subject = parts[1].strip()
        if sha and subject:
            commits.append({"sha": sha, "message": subject})
    return commits


async def _fetch_tomorrow_first_event(tomorrow_str: str) -> Optional[dict]:
    """Return the first calendar event scheduled for tomorrow, or None."""
    try:
        from services.google_auth import is_authenticated

        if not is_authenticated():
            return None
        from services import calendar as cal_service

        events = await cal_service.get_upcoming_events(days=2)
    except Exception:
        return None

    tomorrow_matches: list[tuple[str, dict]] = []
    for ev in events or []:
        start = ev.get("start") or {}
        if start.get("date"):
            if start["date"] == tomorrow_str:
                tomorrow_matches.append((
                    f"{tomorrow_str}T00:00:00",
                    {
                        "title": ev.get("summary") or "Untitled",
                        "time": "All day",
                        "start": start["date"],
                        "htmlLink": ev.get("htmlLink", ""),
                    },
                ))
            continue

        start_val = start.get("dateTime") or ""
        if not start_val:
            continue
        matched = False
        sort_key = start_val
        time_str = ""
        try:
            parsed = datetime.fromisoformat(start_val.replace("Z", "+00:00"))
            local_start = parsed.astimezone() if parsed.tzinfo is not None else parsed
            if local_start.strftime("%Y-%m-%d") == tomorrow_str:
                matched = True
                sort_key = local_start.isoformat()
                time_str = strftime_portable(local_start, "%-I:%M %p").lower()
        except ValueError:
            if start_val.startswith(tomorrow_str):
                matched = True
        if matched:
            tomorrow_matches.append((
                sort_key,
                {
                    "title": ev.get("summary") or "Untitled",
                    "time": time_str,
                    "start": start_val,
                    "htmlLink": ev.get("htmlLink", ""),
                },
            ))

    if not tomorrow_matches:
        return None
    tomorrow_matches.sort(key=lambda pair: pair[0])
    return tomorrow_matches[0][1]


def _fetch_wrapup_reminders_remaining(now_utc: datetime, today_str: str) -> list[dict]:
    """Return today's remaining upcoming reminders, failing open to []."""
    try:
        import services.reminders as _reminders_svc

        upcoming = _reminders_svc.list_upcoming()
    except Exception:
        return []

    remaining: list[tuple[datetime, dict]] = []
    for r in upcoming or []:
        raw_fire = r.get("fire_at_utc")
        if not raw_fire:
            continue
        try:
            fire = datetime.fromisoformat(str(raw_fire).replace("Z", "+00:00"))
            if fire.tzinfo is None:
                fire = fire.replace(tzinfo=timezone.utc)
            if fire >= now_utc and fire.astimezone().strftime("%Y-%m-%d") == today_str:
                remaining.append((fire, r))
        except (TypeError, ValueError):
            continue

    remaining.sort(key=lambda pair: pair[0])
    return [r for _, r in remaining]


def _build_wrapup_summary(
    closed_count: int,
    carry_over_count: int,
    commits_count: int = 0,
) -> str:
    """Build a concise plain-English summary line for the daily wrap-up."""
    closed_word = "task" if closed_count == 1 else "tasks"
    carry_word = "item" if carry_over_count == 1 else "items"
    commit_word = "commit" if commits_count == 1 else "commits"
    if closed_count > 0 and carry_over_count > 0:
        return (
            f"{closed_count} {closed_word} wrapped up today, "
            f"{carry_over_count} high-priority {carry_word} carrying over."
        )
    if closed_count > 0:
        return (
            f"{closed_count} {closed_word} wrapped up today, "
            "with no high-priority items carrying over."
        )
    if commits_count > 0 and carry_over_count > 0:
        return (
            f"Shipped {commits_count} {commit_word} today, "
            f"{carry_over_count} high-priority {carry_word} carrying over."
        )
    if commits_count > 0:
        return (
            f"Shipped {commits_count} {commit_word} today, "
            "with no high-priority items carrying over."
        )
    if carry_over_count > 0:
        return (
            f"No tasks wrapped up today, "
            f"{carry_over_count} high-priority {carry_word} carrying over."
        )
    return "Quiet day on tasks, with no high-priority items carrying over."


async def generate_wrapup() -> dict:
    """Aggregate today's end-of-day wrap-up across tasks, commits, agents,
    calendar, and reminders. Degrades gracefully when any upstream source is
    unavailable.
    """
    import asyncio as _aio

    now_local = datetime.now().astimezone()
    now_utc = datetime.now(timezone.utc)
    today_str = now_local.strftime("%Y-%m-%d")
    tomorrow_str = (now_local + timedelta(days=1)).strftime("%Y-%m-%d")

    (closed_today, carry_over_tasks), tomorrow_first_event, commits_today = await _aio.gather(
        _fetch_wrapup_tasks(today_str),
        _fetch_tomorrow_first_event(tomorrow_str),
        _aio.to_thread(_fetch_wrapup_commits_today, now_local),
    )
    agent_runs_today = _fetch_wrapup_agent_runs_today(now_local)
    reminders_remaining = _fetch_wrapup_reminders_remaining(now_utc, today_str)

    return {
        "closed_today": closed_today,
        "carry_over_tasks": carry_over_tasks,
        "commits_today": commits_today,
        "agent_runs_today": agent_runs_today,
        "tomorrow_first_event": tomorrow_first_event,
        "reminders_remaining": reminders_remaining,
        "summary": _build_wrapup_summary(
            len(closed_today),
            len(carry_over_tasks),
            len(commits_today),
        ),
        "generated_at": now_utc.isoformat(),
        "date": today_str,
        "dismissed": is_wrapup_dismissed(today_str),
    }


# ---------------------------------------------------------------------------
# Lightweight time-of-day briefing scheduler
# ---------------------------------------------------------------------------


def _parse_hhmm(value: object, fallback: tuple[int, int]) -> tuple[int, int]:
    """Parse an HH:MM string into (hour, minute), returning fallback if invalid."""
    if not isinstance(value, str):
        return fallback
    parts = value.strip().split(":")
    if len(parts) != 2:
        return fallback
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return fallback
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return (hour, minute)
    return fallback


async def check_and_fire_scheduled_briefings(
    now_local: Optional[datetime] = None,
) -> list[str]:
    """Check whether the morning briefing or evening wrap-up notification should
    fire for the current local date. Fires at most once per calendar day per
    slot once local HH:MM >= configured time.

    Returns the list of slots fired during this check (e.g. ["morning"]).
    """
    from services.notifications import notifications_service

    now = now_local if now_local is not None else datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    now_hm = (now.hour, now.minute)

    briefing_enabled = bool(settings_store.get("briefing_enabled", True))
    wrapup_enabled = bool(settings_store.get("briefing_wrapup_enabled", True))
    morning_hm = _parse_hhmm(
        settings_store.get("briefing_morning_time", "08:30"),
        (8, 30),
    )
    evening_hm = _parse_hhmm(
        settings_store.get("briefing_evening_time", "17:30"),
        (17, 30),
    )

    state = _load_schedule_state()
    fired: list[str] = []

    if (
        briefing_enabled
        and state.get("morning_last_date") != today_str
        and now_hm >= morning_hm
    ):
        notifications_service.add(
            type="briefing",
            title="Morning Briefing ready",
            body="Your daily briefing is ready on Home.",
            action_label="Open Home",
            action_url="/",
            metadata={"kind": "briefing", "slot": "morning", "date": today_str},
            target=f"briefing:morning:{today_str}",
        )
        state["morning_last_date"] = today_str
        fired.append("morning")

    if (
        wrapup_enabled
        and state.get("evening_last_date") != today_str
        and now_hm >= evening_hm
    ):
        notifications_service.add(
            type="briefing",
            title="Daily Wrap-Up ready",
            body="Your daily wrap-up is ready to review.",
            action_label="Open Wrap-Up",
            action_url="/?wrapup=1",
            metadata={"kind": "briefing", "slot": "evening", "date": today_str},
            target=f"briefing:evening:{today_str}",
        )
        state["evening_last_date"] = today_str
        fired.append("evening")

    if fired:
        _save_schedule_state(state)

    return fired


async def start_briefing_scheduler():
    """Start a lightweight background loop checking scheduled briefing slots
    every 60 seconds. Cleanly skipped under pytest or warm-standby mode.
    """
    import asyncio as _aio
    from services.loopback_guard import _running_under_pytest

    if _running_under_pytest():
        return None
    if os.environ.get("YOUROS_STANDBY", "").strip().lower() in ("1", "true", "yes"):
        return None

    async def _loop() -> None:
        while True:
            try:
                await check_and_fire_scheduled_briefings()
            except Exception:
                pass
            await _aio.sleep(60)

    return _aio.create_task(_loop())
