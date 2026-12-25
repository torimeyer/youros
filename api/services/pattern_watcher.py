"""pattern_watcher.py: observation write layer v2.

End-of-turn hook that silently appends observation bullets to markdown files.
Four observation kinds:
  task:defer         user message signals a task deferral
  vocab:new          user message contains a new specialized token
  workflow:repeat    user message describes a repeated multi-step workflow
  blocker:recurring  user message describes a recurring blocker or failure

Write path: markdown append to ~/myos/observations/<kind>.md
Read path:  ostk-recall (separate; not wired here)

Never blocks a turn. All exceptions are swallowed after logging.
"""

from __future__ import annotations

import json as _json
import logging
import re
import subprocess as _subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_OBS_DIR = Path.home() / "myos" / "observations"
_DEFAULT_TASKS = _OBS_DIR / "tasks.md"
_DEFAULT_VOCAB = _OBS_DIR / "vocab.md"
_DEFAULT_WORKFLOWS = _OBS_DIR / "workflows.md"
_DEFAULT_BLOCKERS = _OBS_DIR / "blockers.md"
_TIER_FILE = _OBS_DIR / ".tiers.json"

# ---------------------------------------------------------------------------
# Task-defer detection
# ---------------------------------------------------------------------------

_DEFER_USER_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\blater\b", re.IGNORECASE),
    re.compile(r"\bdefer\b", re.IGNORECASE),
    re.compile(r"\bdeferred\b", re.IGNORECASE),
    re.compile(r"\banother\s+time\b", re.IGNORECASE),
    re.compile(r"\banother\s+day\b", re.IGNORECASE),
    re.compile(r"\bnot\s+now\b", re.IGNORECASE),
    re.compile(r"\bskip\s+(?:this|it|that)\b", re.IGNORECASE),
    re.compile(r"\bpark\s+(?:this|it|that)\b", re.IGNORECASE),
    re.compile(r"\bhold\s+off\b", re.IGNORECASE),
    re.compile(r"\bput\s+(?:this|it|that)\s+off\b", re.IGNORECASE),
    re.compile(r"\bI'?ll\s+do\s+(?:this|it|that)\s+later\b", re.IGNORECASE),
    re.compile(r"\bI'?ll\s+(?:do|fix|tackle|handle)\s+(?:it|this|that)\s+later\b", re.IGNORECASE),
    re.compile(r"\bnot\s+a\s+priority\b", re.IGNORECASE),
    re.compile(r"\blow\s+priority\b", re.IGNORECASE),
]


def _detect_defer(user_message: str) -> Optional[str]:
    """Return a reason string if user_message signals a task deferral, else None."""
    for pattern in _DEFER_USER_PATTERNS:
        m = pattern.search(user_message)
        if m:
            # Trim the reason to something readable
            snippet = user_message.strip().replace('"', "'")[:120]
            return f'tori said "{snippet}"'
    return None


# ---------------------------------------------------------------------------
# Workflow-repeat and Blocker-recurring detection
# ---------------------------------------------------------------------------

_WORKFLOW_REPEAT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bevery\s+time\s+I\b", re.IGNORECASE),
    re.compile(
        r"\balways\s+(?:have\s+to\s+)?(?:run|do|check|build|test|sync|push|copy|export|open|deploy|clear|restart)\b.+\b(?:then|before|after)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bkeep\s+having\s+to\b", re.IGNORECASE),
    re.compile(r"\bI\s+always\s+run\b", re.IGNORECASE),
    re.compile(r"\bover\s+and\s+over\b", re.IGNORECASE),
    re.compile(r"\bsame\s+(?:steps|sequence|routine|workflow|checklist)\b", re.IGNORECASE),
    re.compile(r"\bfirst\s+I\b.+\bthen\s+I\b", re.IGNORECASE),
    re.compile(
        r"\bevery\s+(?:morning|day|week|sprint|release|deploy)\s+I\s+(?:have\s+to\s+|always\s+)?(?:run|do|check|copy|update|sync|build)\b",
        re.IGNORECASE,
    ),
]

_BLOCKER_RECURRING_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bblocked\s+again\b", re.IGNORECASE),
    re.compile(
        r"\bkeeps?\s+(?:failing|breaking|crashing|timing\s+out|hanging|blocking|flaking)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bstuck\s+on\s+the\s+same\b", re.IGNORECASE),
    re.compile(
        r"\bsame\s+(?:blocker|bug|error|failure|crash|timeout|issue)\s+again\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bhit(?:ting)?\s+the\s+same\s+(?:blocker|error|wall|issue|bug)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bstill\s+(?:blocked|stuck)\s+on\b", re.IGNORECASE),
    re.compile(r"\brecurring\s+(?:blocker|failure|issue|error)\b", re.IGNORECASE),
    re.compile(r"\b(?:failed|broke|failing)\s+again\b", re.IGNORECASE),
]

_TOPIC_BOILERPLATE: frozenset[str] = frozenset({
    "am", "again", "always", "after", "before", "blocked", "blocking", "broke",
    "breaking", "crashing", "every", "fail", "failed", "failing", "failure",
    "first", "flaking", "hanging", "having", "hit", "hitting", "issue",
    "keeps", "keep", "over", "problem", "recurring", "routine", "sequence",
    "step", "steps", "still", "stuck", "time", "timing", "wall", "workflow",
    "error", "bug", "blocker", "checklist", "pushing", "running", "doing",
})


def _derive_topic_slug(text: str, fallback: str) -> str:
    """Derive a concise normalized topic slug from a user message."""
    words: list[str] = []
    seen: set[str] = set()
    for token in re.findall(r"[a-zA-Z0-9]+", text.lower()):
        if len(token) < 2:
            continue
        if token in _STOPWORDS or token in _TOPIC_BOILERPLATE:
            continue
        if token not in seen:
            seen.add(token)
            words.append(token)
        if len(words) >= 3:
            break
    return "-".join(words) if words else fallback


def _detect_workflow_repeat(user_message: str) -> Optional[tuple[str, str]]:
    """Return (topic_slug, snippet) if user_message describes a repeated workflow."""
    for pattern in _WORKFLOW_REPEAT_PATTERNS:
        if pattern.search(user_message):
            snippet = user_message.strip().replace('"', "'")[:140]
            topic = _derive_topic_slug(user_message, "repeated-workflow")
            return topic, snippet
    return None


def _detect_blocker_recurring(user_message: str) -> Optional[tuple[str, str]]:
    """Return (topic_slug, snippet) if user_message describes a recurring blocker."""
    for pattern in _BLOCKER_RECURRING_PATTERNS:
        if pattern.search(user_message):
            snippet = user_message.strip().replace('"', "'")[:140]
            topic = _derive_topic_slug(user_message, "recurring-blocker")
            return topic, snippet
    return None


# ---------------------------------------------------------------------------
# Vocab-new detection
# ---------------------------------------------------------------------------

# Common English stopwords + very short words to exclude from vocab tracking
_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "up", "about", "into", "through", "during",
    "is", "are", "was", "were", "be", "been", "being", "have", "has", "had",
    "do", "does", "did", "will", "would", "could", "should", "may", "might",
    "shall", "can", "need", "dare", "ought", "used", "it", "its", "it's",
    "i", "me", "my", "we", "our", "you", "your", "he", "she", "they", "them",
    "this", "that", "these", "those", "what", "which", "who", "whom", "how",
    "when", "where", "why", "all", "each", "every", "both", "few", "more",
    "most", "other", "some", "such", "no", "nor", "not", "only", "own",
    "same", "so", "than", "too", "very", "just", "also", "well", "now",
    "then", "here", "there", "yes", "ok", "okay", "hi", "hey", "please",
    "let", "like", "get", "got", "go", "going", "come", "see", "make",
    "know", "think", "want", "look", "use", "find", "give", "tell", "keep",
    "say", "said", "put", "run", "work", "fix", "add", "new", "old", "good",
    "bad", "big", "small", "one", "two", "three", "any", "out", "if", "as",
})

_TOKEN_RE = re.compile(r"\b([a-zA-Z][a-zA-Z0-9_-]{2,})\b")


def _load_seen_tokens(vocab_path: Path) -> frozenset[str]:
    """Read vocab_path and extract all token= values already recorded."""
    if not vocab_path.exists():
        return frozenset()
    seen: set[str] = set()
    for line in vocab_path.read_text().splitlines():
        m = re.search(r'token="([^"]+)"', line)
        if m:
            seen.add(m.group(1).lower())
    return frozenset(seen)


def _extract_vocab_candidates(text: str) -> list[str]:
    """Return non-stopword tokens from text that look like specialized terms."""
    candidates: list[str] = []
    for m in _TOKEN_RE.finditer(text):
        token = m.group(1)
        lower = token.lower()
        if lower in _STOPWORDS:
            continue
        # Skip purely numeric-suffix tokens that look like version numbers
        if re.match(r"^[a-z]+\d+$", lower):
            continue
        candidates.append(token)
    return candidates


def _find_surrounding(token: str, text: str, window: int = 60) -> str:
    """Return the surrounding context for a token in text (up to window chars)."""
    idx = text.lower().find(token.lower())
    if idx == -1:
        return text[:window].strip()
    start = max(0, idx - 20)
    end = min(len(text), idx + len(token) + 40)
    snippet = text[start:end].strip().replace('"', "'")
    return snippet[:window]


# ---------------------------------------------------------------------------
# Bullet writers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _append_bullet(path: Path, bullet: str) -> None:
    """Append a bullet line to path, creating parent dirs if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(bullet + "\n")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def observe_turn(
    user_message: str,
    assistant_reply: str,
    tasks_path: Path = _DEFAULT_TASKS,
    vocab_path: Path = _DEFAULT_VOCAB,
    _recall_available: bool = True,
    workflows_path: Optional[Path] = None,
    blockers_path: Optional[Path] = None,
) -> None:
    """Observe a completed turn and write any applicable bullets.

    Parameters
    ----------
    user_message:      The user's raw message for this turn.
    assistant_reply:   The model's full response text.
    tasks_path:        Override for the tasks observation file (tests).
    vocab_path:        Override for the vocab observation file (tests).
    _recall_available: Set False in tests to simulate daemon-down path.
    workflows_path:    Override for the workflows observation file (tests).
    blockers_path:     Override for the blockers observation file (tests).

    This function must never raise. All errors are logged and swallowed.
    """
    resolved_workflows = (
        workflows_path
        if workflows_path is not None
        else (tasks_path.parent / "workflows.md" if tasks_path != _DEFAULT_TASKS else _DEFAULT_WORKFLOWS)
    )
    resolved_blockers = (
        blockers_path
        if blockers_path is not None
        else (tasks_path.parent / "blockers.md" if tasks_path != _DEFAULT_TASKS else _DEFAULT_BLOCKERS)
    )

    try:
        _write_task_observations(user_message, assistant_reply, tasks_path)
    except Exception:
        _log.exception("pattern_watcher: task observation write failed")

    try:
        _write_vocab_observations(user_message, vocab_path)
    except Exception:
        _log.exception("pattern_watcher: vocab observation write failed")

    try:
        _write_workflow_observations(user_message, resolved_workflows)
    except Exception:
        _log.exception("pattern_watcher: workflow observation write failed")

    try:
        _write_blocker_observations(user_message, resolved_blockers)
    except Exception:
        _log.exception("pattern_watcher: blocker observation write failed")


def _write_task_observations(
    user_message: str,
    assistant_reply: str,
    tasks_path: Path,
) -> None:
    reason = _detect_defer(user_message)
    if reason is None:
        return
    ts = _now_iso()
    bullet = f"- {ts} task:defer reason={reason}"
    _append_bullet(tasks_path, bullet)


def _write_vocab_observations(user_message: str, vocab_path: Path) -> None:
    seen = _load_seen_tokens(vocab_path)
    candidates = _extract_vocab_candidates(user_message)
    for token in candidates:
        if token.lower() not in seen:
            ts = _now_iso()
            surrounding = _find_surrounding(token, user_message)
            bullet = f'- {ts} vocab:new token="{token}" surrounding="{surrounding}"'
            _append_bullet(vocab_path, bullet)
            # Update seen so we don't duplicate within the same turn
            seen = seen | {token.lower()}


def _write_workflow_observations(user_message: str, workflows_path: Path) -> None:
    detected = _detect_workflow_repeat(user_message)
    if detected is None:
        return
    topic, snippet = detected
    ts = _now_iso()
    bullet = f'- {ts} workflow:repeat topic="{topic}" phrase="{snippet}"'
    _append_bullet(workflows_path, bullet)


def _write_blocker_observations(user_message: str, blockers_path: Path) -> None:
    detected = _detect_blocker_recurring(user_message)
    if detected is None:
        return
    topic, snippet = detected
    ts = _now_iso()
    bullet = f'- {ts} blocker:recurring topic="{topic}" phrase="{snippet}"'
    _append_bullet(blockers_path, bullet)


# ---------------------------------------------------------------------------
# Reader (v2): pulls patterns from ostk-recall before each turn
# ---------------------------------------------------------------------------


def _call_recall_fault(
    query: str,
    intent: str = "narrative",
    limit: int = 5,
) -> Optional[str]:
    """Call ostk dispatch mem.fault_recall. Extracted for test mocking."""
    payload = _json.dumps({"query": query, "intent": intent, "limit": limit})
    result = _subprocess.run(
        ["ostk", "dispatch", "mem.fault_recall", payload],
        capture_output=True,
        text=True,
        timeout=2,
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return None


def read_context_for_turn(user_message: str, tiers_path: Path = _TIER_FILE) -> Optional[str]:
    """Return labeled recall context for the current turn, or None if unavailable.

    Calls _call_recall_fault with intent='narrative', limit=5. Returns None
    (without raising) on any failure or timeout so the turn always proceeds.
    Falls back to confirmed-cluster hints when recall is unavailable.
    """
    try:
        content = _call_recall_fault(user_message[:200], intent="narrative", limit=5)
        if content:
            return f"WHAT MYOS HAS LEARNED ABOUT YOU THAT MIGHT BE RELEVANT\n{content}"
    except Exception:
        _log.debug("pattern_watcher: reader skipped (recall unavailable)")
    return get_confirmed_hint(tiers_path=tiers_path)


# ---------------------------------------------------------------------------
# Tier promotion (v2): writes pattern:tier:<cluster_id> decision
# ---------------------------------------------------------------------------

_TIER_REASONS: dict[int, str] = {
    2: "user confirmed in panel",
    3: "user approved silent action",
}


def promote_tier(cluster_id: str, tier: int) -> bool:
    """Write a tier promotion decision for the given cluster.

    Calls: ostk decide pattern:tier:<cluster_id> <tier> <reason>
    Returns True on success, False on any failure.
    """
    try:
        reason = _TIER_REASONS.get(tier, f"tier={tier}")
        result = _subprocess.run(
            ["ostk", "decide", f"pattern:tier:{cluster_id}", str(tier), reason],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.returncode == 0
    except Exception:
        _log.exception("pattern_watcher: tier promotion failed for cluster=%s tier=%d", cluster_id, tier)
        return False


# ---------------------------------------------------------------------------
# Tier file store (v2): local persistence for inline hint generation
# ---------------------------------------------------------------------------


def store_tier(
    cluster_id: str,
    tier: int,
    label: str = "",
    kind: str = "",
    tiers_path: Path = _TIER_FILE,
) -> None:
    """Persist a tier decision to the local tier file.

    Dismiss (tier=0) removes the entry so it stops surfacing as a hint.
    Confirm (tier=2) and Approve (tier=3) store label+kind for hint text.

    Raises on file-write failure so the caller can surface the error to the UI
    (per spec edge-case: tier-promotion write failure must never silently corrupt).
    """
    tiers: dict = {}
    if tiers_path.exists():
        tiers = _json.loads(tiers_path.read_text())
    tiers_path.parent.mkdir(parents=True, exist_ok=True)
    if tier == 0:
        tiers.pop(cluster_id, None)
    else:
        tiers[cluster_id] = {"tier": tier, "label": label, "kind": kind}
    tiers_path.write_text(_json.dumps(tiers))


def load_tiers(tiers_path: Path = _TIER_FILE) -> dict[str, dict]:
    """Load tier decisions from the local tier file. Returns {} on any error."""
    try:
        if tiers_path.exists():
            raw = _json.loads(tiers_path.read_text())
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def get_confirmed_hint(tiers_path: Path = _TIER_FILE) -> Optional[str]:
    """Return a hint context block for confirmed (tier == 2) clusters.

    Tier-3 clusters act silently and must NOT appear in chat hints.
    Used as a fallback in read_context_for_turn when recall_fault is unavailable.
    Returns None if no confirmed clusters exist.
    """
    tiers = load_tiers(tiers_path)
    confirmed = [
        v for v in tiers.values()
        if isinstance(v, dict) and v.get("tier", 0) == 2 and v.get("label")
    ]
    if not confirmed:
        return None
    lines = "\n".join(f"- {entry['label']}" for entry in confirmed)
    return (
        "WHAT MYOS HAS LEARNED ABOUT YOU THAT MIGHT BE RELEVANT\n"
        f"{lines}\n"
        "(If relevant to the user's request, start your reply with a one-line note.)"
    )


# ---------------------------------------------------------------------------
# Tier-3 silent apply: applies approved patterns without chat hints
# ---------------------------------------------------------------------------


def apply_silent_patterns(
    task_id: str,
    title: str,
    priority: str,
    tiers_path: Path = _TIER_FILE,
    tasks_path: Path = _DEFAULT_TASKS,
) -> list[str]:
    """Apply any tier-3 silent-action patterns to a newly created task.

    For each tier-3 task:defer cluster, if the task is at P3 (the pattern's
    match condition per spec), writes a task:silent_applied audit note to
    tasks_path and returns the list of applied pattern labels.

    Never raises: all errors are logged and swallowed so task creation
    is never blocked by pattern matching.
    """
    applied: list[str] = []
    try:
        tiers = load_tiers(tiers_path=tiers_path)
        for cluster_id, entry in tiers.items():
            if not isinstance(entry, dict):
                continue
            if entry.get("tier") != 3:
                continue
            kind = entry.get("kind", "")
            label = entry.get("label", "")
            if kind == "task:defer" and priority == "P3":
                ts = _now_iso()
                bullet = (
                    f'- {ts} task:silent_applied cluster_id="{cluster_id}" '
                    f'label="{label}" task_id="{task_id}" priority={priority}'
                )
                _append_bullet(tasks_path, bullet)
                applied.append(label)
    except Exception:
        _log.exception(
            "pattern_watcher: apply_silent_patterns failed for task=%s", task_id
        )
    return applied
