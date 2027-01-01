"""Automatic Project Decision & Reversal Detection (Phase 3).

Pure compiled regex + domain-synonym matching with zero LLM calls.
Detects explicit project decisions, reversals, and retirements in user chat
messages, auto-saves unambiguous decisions (defaulting brand-new topics to
``visibility="private"``), and asks the user via a ``decision_ambiguous``
WebSocket frame whenever a fuzzy or multi-topic match occurs.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from services import decisions_store, team_sync

_log = logging.getLogger("myos.decision_trigger")

MAX_INPUT_CHARS = 1500
LOCK_TIMEOUT_SECONDS = 1.5

# Strip leading reply-quote headers like:
#   [Replying to Claude: "some text"]\n\n
#   [Replying to "some text"]\n\n
_REPLYING_TO_RE = re.compile(
    r'^\s*\[Replying to (?:[^:\n"]+:\s*)?"[\s\S]*?"\]\s*\n\s*\n?',
    re.DOTALL,
)
# Strip attachment metadata blocks ([Attached: name - path], [Attached file: ...], [Attachment: ...])
_ATTACHMENT_BLOCK_RE = re.compile(
    r"\[(?:Attached\s+file|Attached|Attachment)\s*:[^\]]*\]",
    re.IGNORECASE,
)
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")

# Sentence boundary delimiter: punctuation followed by whitespace/end-of-string, or newline(s).
# Never splits on dots inside identifiers/versions/domains like Next.js, Auth.js, Python 3.13, api.example.com.
_SENTENCE_BOUNDARY_RE = re.compile(r"(?:(?<=[.!?])(?:\s+|$)|\n+)")

# Leading @mention prefix on a sentence
_LEADING_MENTION_RE = re.compile(
    r"^\s*@(?:claude|codex|gemini|all)\b[:,]?\s*",
    re.IGNORECASE,
)

# Per-sentence guard patterns
_QUESTION_START_RE = re.compile(
    r"^\s*(?:should\s+we|could\s+we|can\s+we|what\s+if|would\s+you|do\s+you\s+think)\b",
    re.IGNORECASE,
)
_CONDITIONAL_RE = re.compile(
    r"\b(?:if\s+we|maybe|might|considering|thinking\s+about|probably)\b",
    re.IGNORECASE,
)
_QUOTED_SPEECH_RE = re.compile(
    r'^\s*["\'].*["\']\s*$'
    r'|\b(?:said|asked|wrote|replied|told\s+\w+)\s*[,:]?\s*["\']',
    re.IGNORECASE,
)
_EPHEMERAL_RE = re.compile(
    r"\b(?:for\s+now|temporarily|just\s+for\s+testing|for\s+today|for\s+this\s+test)\b",
    re.IGNORECASE,
)
_SECRET_RE = re.compile(
    r"(?:"
    r"\bapi[\s_-]?keys?\b"
    r"|\baccess[\s_-]?keys?\b"
    r"|\bprivate[\s_-]?keys?\b"
    r"|\bssh[\s_-]?keys?\b"
    r"|\bpasswords?\b"
    r"|\bpasswds?\b"
    r"|\bsecrets?\b"
    r"|\bbearer\s+\S+"
    r"|\btokens?\b"
    r"|\bsk-[a-zA-Z0-9_-]{12,}"
    r"|\bghp_[a-zA-Z0-9]{12,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|-----BEGIN\s+[A-Z ]*KEY-----"
    r")",
    re.IGNORECASE,
)

# Negation guard inside a clause for old_value_hint matching
_CLAUSE_SPLIT_RE = re.compile(r"[,.;:\n]+|\b(?:but|and|or)\b", re.IGNORECASE)
_NEGATION_RE = re.compile(
    r"\b(?:never|not|avoid|don't|do\s+not|instead\s+of)\b",
    re.IGNORECASE,
)

# Rejected pronoun/temporal topics and routine UI/styling topics
_REJECTED_PRONOUN_TOPICS: frozenset[str] = frozenset({
    "this",
    "that",
    "it",
    "here",
    "there",
    "now",
    "today",
    "testing",
    "them",
    "these",
    "those",
    "something",
    "anything",
    "everything",
    "stuff",
    "thing",
    "things",
})
_REJECTED_UI_TOPICS: frozenset[str] = frozenset({
    "button",
    "buttons",
    "color",
    "colors",
    "border",
    "borders",
    "margin",
    "margins",
    "padding",
    "font",
    "fonts",
    "icon",
    "icons",
    "label",
    "labels",
    "header",
    "footer",
    "text",
    "background",
    "hover",
})

# Explicit decision forms (compiled regexes)
_FORM1_STRUCTURED_EQ_RE = re.compile(
    r"^\s*decision\s*:\s*(?P<topic>[^=]+?)\s*=\s*(?P<val>.+?)\s*$",
    re.IGNORECASE,
)
_FORM1_STRUCTURED_COLON_RE = re.compile(
    r"^\s*decision\s*:\s*(?P<topic>[^=:]+?)\s*:\s*(?P<val>.+?)\s*$",
    re.IGNORECASE,
)
_FORM4_RETIRE_RE = re.compile(
    r"^\s*(?:actually,?\s+)?(?:let'?s\s+|we\s+should\s+|please\s+)?"
    r"(?:retire|drop|forget)\s+(?:the|our|my)\s+(?P<topic>.+?)\s+decision\b",
    re.IGNORECASE,
)
_FORM3_SWITCH_WITH_TOPIC_RE = re.compile(
    r"^\s*(?:actually,?\s+)?(?:let'?s\s+|we(?:'re|\s+are)\s+|we\s+decided\s+to\s+)?"
    r"(?:switch|move|moving|migrate|migrating)\s+(?:the\s+|our\s+|my\s+)?(?P<topic>[a-zA-Z0-9][a-zA-Z0-9 _/-]{0,60}?)"
    r"\s+from\s+(?P<old>.+?)\s+to\s+(?P<val>.+?)(?:\s+because\s+(?P<reason>.+))?$",
    re.IGNORECASE,
)
_FORM3_SWITCH_FROM_TO_RE = re.compile(
    r"^\s*(?:actually,?\s+)?(?:let'?s\s+|we(?:'re|\s+are)\s+|we\s+decided\s+to\s+)?"
    r"(?:switch|move|moving|migrate|migrating)\s+from\s+(?P<old>.+?)\s+to\s+(?P<val>.+?)"
    r"(?:\s+for\s+(?:the\s+|our\s+|my\s+)?(?P<topic>[a-zA-Z0-9][a-zA-Z0-9 _/-]{0,60}?))?"
    r"(?:\s+because\s+(?P<reason>.+))?$",
    re.IGNORECASE,
)
_FORM3_USE_INSTEAD_OF_RE = re.compile(
    r"^\s*(?:actually,?\s+)?(?:let'?s\s+|we(?:'re|\s+are)\s+|we\s+decided\s+to\s+)?"
    r"use\s+(?P<val>.+?)\s+instead\s+of\s+(?P<old>.+?)"
    r"(?:\s+for\s+(?:the\s+|our\s+|my\s+)?(?P<topic>[a-zA-Z0-9][a-zA-Z0-9 _/-]{0,60}?))?"
    r"(?:\s+because\s+(?P<reason>.+))?$",
    re.IGNORECASE,
)
_FORM2_EXPLICIT_CHOICE_RE = re.compile(
    r"^\s*(?:actually,?\s+)?(?:let'?s\s+use|we\s+decided\s+on|we\s+decided\s+to\s+use|"
    r"decided\s+to\s+use|we(?:'re|\s+are)\s+going\s+with|let'?s\s+go\s+with|going\s+with|"
    r"we(?:'re|\s+are)\s+standardizing\s+on|standardize\s+on)"
    r"\s+(?P<val>.+?)\s+for\s+(?:the\s+|our\s+|my\s+)?(?P<topic>.+?)"
    r"(?:\s+because\s+(?P<reason>.+))?$",
    re.IGNORECASE,
)

# Domain synonym groups for fuzzy matching
_DOMAIN_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"auth", "authentication", "login", "signin", "oauth", "clerk", "session", "jwt", "cookie"}),
    frozenset({"db", "database", "postgres", "postgresql", "sqlite", "supabase", "firebase", "firestore", "storage"}),
    frozenset({"deploy", "deployment", "hosting", "vercel", "cloudflare", "fly"}),
    frozenset({"css", "styling", "tailwind"}),
    frozenset({"test", "testing", "playwright", "vitest", "pytest"}),
    frozenset({"state", "store", "zustand", "redux"}),
    frozenset({"api", "backend", "fastapi", "express"}),
)
_STOP_WORDS: frozenset[str] = frozenset({
    "the",
    "for",
    "use",
    "with",
    "from",
    "to",
    "on",
    "in",
    "of",
    "our",
    "my",
    "app",
    "project",
    "and",
    "or",
    "be",
    "is",
    "are",
    "we",
    "will",
})


@dataclass
class DecisionCandidate:
    action: str  # "save" or "retire"
    key: str
    value: str = ""
    reason: str = ""
    old_value_hint: str = ""


def _sanitize_input(text: str) -> str:
    cleaned = _REPLYING_TO_RE.sub("", text)
    cleaned = _FENCED_CODE_RE.sub(" ", cleaned)
    cleaned = _ATTACHMENT_BLOCK_RE.sub(" ", cleaned)
    return cleaned.strip()


def _clean_phrase(raw: Optional[str]) -> str:
    if not raw:
        return ""
    text = re.sub(r"\s+", " ", raw).strip()
    text = text.strip(" \t\r\n.,!?;:")
    return text


def _clean_topic(raw: Optional[str]) -> str:
    text = _clean_phrase(raw)
    text = re.sub(r"^(?:the|our|my|a|an)\s+", "", text, flags=re.IGNORECASE).strip()
    return text


def _is_valid_topic(topic: str) -> bool:
    cleaned = _clean_topic(topic)
    if not cleaned or len(cleaned) > 80:
        return False
    norm = decisions_store.normalize_key(cleaned)
    if not norm:
        return False
    if not decisions_store.is_project_decision({"key": cleaned}):
        return False
    words = [w for w in re.split(r"[^a-z0-9]+", cleaned.lower()) if w]
    if not words:
        return False
    if len(words) == 1 and words[0] in _REJECTED_PRONOUN_TOPICS:
        return False
    if all(w in _REJECTED_PRONOUN_TOPICS for w in words):
        return False
    if any(w in _REJECTED_UI_TOPICS for w in words):
        return False
    return True


def _sentence_passes_guards(sentence: str) -> bool:
    s = sentence.strip()
    if not s:
        return False
    if s.endswith("?") or _QUESTION_START_RE.search(s):
        return False
    if _CONDITIONAL_RE.search(s):
        return False
    if _QUOTED_SPEECH_RE.search(s):
        return False
    if _EPHEMERAL_RE.search(s):
        return False
    if _SECRET_RE.search(s):
        return False
    return True


def _iter_sentences(text: str) -> list[tuple[int, int, str]]:
    """Split *text* into ``(start, end, sentence)`` tuples without splitting on dotted identifiers."""
    spans: list[tuple[int, int, str]] = []
    pos = 0
    for m in _SENTENCE_BOUNDARY_RE.finditer(text):
        end = m.start()
        if end > pos:
            chunk = text[pos:end].strip()
            if chunk:
                spans.append((pos, m.end(), chunk))
        pos = m.end()
    if pos < len(text):
        chunk = text[pos:].strip()
        if chunk:
            spans.append((pos, len(text), chunk))
    return spans


def extract_decision_candidate(sentence: str) -> Optional[DecisionCandidate]:
    """Extract an explicit project decision or retirement candidate from one sentence."""
    cleaned_sent = _LEADING_MENTION_RE.sub("", sentence.strip())
    if not _sentence_passes_guards(cleaned_sent):
        return None
    stripped = cleaned_sent.strip().rstrip(".!;:")

    # Form 1: Structured "decision: <topic> = <value>" or "decision: <topic>: <value>"
    # Prefer "=" before ":" so colons inside reserved keys like "pattern:tier:1 = fast"
    # are kept intact as part of the topic and rejected by _is_valid_topic.
    m1 = _FORM1_STRUCTURED_EQ_RE.match(stripped) or _FORM1_STRUCTURED_COLON_RE.match(stripped)
    if m1:
        topic = _clean_topic(m1.group("topic"))
        val = _clean_phrase(m1.group("val"))
        if _is_valid_topic(topic) and val and len(val) <= 240:
            return DecisionCandidate(action="save", key=topic, value=val)
        return None

    # Form 4: Explicit retirement ("retire/drop/forget the <topic> decision")
    m4 = _FORM4_RETIRE_RE.match(stripped)
    if m4:
        topic = _clean_topic(m4.group("topic"))
        if _is_valid_topic(topic):
            return DecisionCandidate(action="retire", key=topic)
        return None

    # Form 3a: "switch <topic> from <old> to <value>"
    m3a = _FORM3_SWITCH_WITH_TOPIC_RE.match(stripped)
    if m3a:
        topic = _clean_topic(m3a.group("topic"))
        old_val = _clean_phrase(m3a.group("old"))
        val = _clean_phrase(m3a.group("val"))
        reason = _clean_phrase(m3a.group("reason"))
        if _is_valid_topic(topic) and val and len(val) <= 240:
            return DecisionCandidate(
                action="save",
                key=topic,
                value=val,
                reason=reason,
                old_value_hint=old_val,
            )
        return None

    # Form 3b: "switch from <old> to <value> [for <topic>]"
    m3b = _FORM3_SWITCH_FROM_TO_RE.match(stripped)
    if m3b:
        topic_raw = m3b.group("topic")
        topic = _clean_topic(topic_raw) if topic_raw else ""
        old_val = _clean_phrase(m3b.group("old"))
        val = _clean_phrase(m3b.group("val"))
        reason = _clean_phrase(m3b.group("reason"))
        if topic and not _is_valid_topic(topic):
            return None
        if not topic and not old_val:
            return None
        if val and len(val) <= 240:
            return DecisionCandidate(
                action="save",
                key=topic,
                value=val,
                reason=reason,
                old_value_hint=old_val,
            )
        return None

    # Form 3c: "use <value> instead of <old> [for <topic>]"
    m3c = _FORM3_USE_INSTEAD_OF_RE.match(stripped)
    if m3c:
        topic_raw = m3c.group("topic")
        topic = _clean_topic(topic_raw) if topic_raw else ""
        old_val = _clean_phrase(m3c.group("old"))
        val = _clean_phrase(m3c.group("val"))
        reason = _clean_phrase(m3c.group("reason"))
        if topic and not _is_valid_topic(topic):
            return None
        if not topic and not old_val:
            return None
        if val and len(val) <= 240:
            return DecisionCandidate(
                action="save",
                key=topic,
                value=val,
                reason=reason,
                old_value_hint=old_val,
            )
        return None

    # Form 2: Explicit choice ("let's use <value> for <topic>", etc.)
    m2 = _FORM2_EXPLICIT_CHOICE_RE.match(stripped)
    if m2:
        topic = _clean_topic(m2.group("topic"))
        val = _clean_phrase(m2.group("val"))
        reason = _clean_phrase(m2.group("reason"))
        if _is_valid_topic(topic) and val and len(val) <= 240:
            return DecisionCandidate(action="save", key=topic, value=val, reason=reason)
        return None

    return None


def _positive_value_match(old_hint: str, active_value: str) -> bool:
    """Whole-word case-insensitive match for *old_hint* not preceded by negation in its clause."""
    hint = old_hint.strip()
    if not hint or not active_value:
        return False
    pattern = re.compile(r"\b" + re.escape(hint) + r"\b", re.IGNORECASE)
    for clause in _CLAUSE_SPLIT_RE.split(active_value):
        m = pattern.search(clause)
        if not m:
            continue
        prefix = clause[: m.start()]
        if not _NEGATION_RE.search(prefix):
            return True
    return False


def _tokens_for(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(tok) >= 2 and tok not in _STOP_WORDS
    }


def _domain_indices(tokens: set[str]) -> set[int]:
    return {idx for idx, grp in enumerate(_DOMAIN_GROUPS) if tokens & grp}


def _find_fuzzy_matches(
    candidate: DecisionCandidate,
    active: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    cand_key_tokens = _tokens_for(candidate.key)
    cand_all_tokens = cand_key_tokens | _tokens_for(candidate.value) | _tokens_for(candidate.old_value_hint)
    cand_domains = _domain_indices(cand_all_tokens)

    matches: list[dict[str, Any]] = []
    for entry in active:
        entry_key_tokens = _tokens_for(str(entry.get("key") or ""))
        entry_all_tokens = entry_key_tokens | _tokens_for(str(entry.get("value") or ""))
        if cand_key_tokens and (cand_key_tokens & entry_key_tokens):
            matches.append(entry)
            continue
        entry_domains = _domain_indices(entry_all_tokens)
        if cand_domains and (cand_domains & entry_domains):
            matches.append(entry)
    return matches


def _maybe_trigger_team_sync(
    visibility: Optional[str],
    *,
    had_previous: bool,
    previous_visibility: Optional[str],
    repo_root: Path,
) -> None:
    try:
        cfg = team_sync.load_config()
        if not cfg or not cfg.auto_sync:
            return
        eff_vis = team_sync.resolve_visibility(
            {"visibility": visibility} if visibility is not None else {},
            "decisions",
            cfg,
        )
        was_shared = False
        if had_previous:
            prev_eff = team_sync.resolve_visibility(
                {"visibility": previous_visibility} if previous_visibility is not None else {},
                "decisions",
                cfg,
            )
            was_shared = prev_eff == "shared"
        if eff_vis == "shared" or was_shared:
            asyncio.ensure_future(asyncio.to_thread(team_sync.sync_outbound, cfg, repo_root))
    except Exception as exc:
        _log.debug("decision_trigger team_sync skipped: %s", exc)


def _format_match_summary(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry.get("id", ""),
        "key": entry.get("key", ""),
        "normalized_key": entry.get("normalized_key", ""),
        "value": entry.get("value", ""),
    }


def _remove_span(text: str, start: int, end: int) -> str:
    remaining = (text[:start] + " " + text[end:]).strip()
    return re.sub(r"\s{2,}", " ", remaining)


async def handle(
    text: str,
    websocket: Any,
    *,
    repo_root: Optional[Path | str] = None,
    source_provider: Optional[str] = None,
) -> tuple[bool, str]:
    """Detect and process an explicit project decision or retirement in *text*.

    Returns ``(handled, remaining_text)`` where ``remaining_text`` removes only
    the matched decision sentence so sibling sentences (such as memory triggers
    or normal questions) continue to be processed cleanly.
    """
    if not isinstance(text, str) or not text.strip():
        return False, text or ""

    sanitized = _sanitize_input(text)
    if not sanitized or len(sanitized) > MAX_INPUT_CHARS:
        return False, text

    matched_candidate: Optional[DecisionCandidate] = None
    matched_span: tuple[int, int] = (0, 0)
    for start, end, sent in _iter_sentences(sanitized):
        cand = extract_decision_candidate(sent)
        if cand is not None:
            matched_candidate = cand
            matched_span = (start, end)
            break

    if matched_candidate is None:
        return False, text

    remaining_text = _remove_span(sanitized, matched_span[0], matched_span[1])
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS

    def _remaining_timeout() -> float:
        return max(0.0, deadline - time.monotonic())

    try:
        resolved_repo = decisions_store.resolve_repo_root(repo_root)
        resolved = await asyncio.to_thread(
            decisions_store.resolve_decisions, resolved_repo, refresh_mirror=False
        )
        active: list[dict[str, Any]] = resolved.get("active") or []
    except Exception as exc:
        _log.debug("decision_trigger read failed: %s", exc)
        return False, text

    cand_norm_key = decisions_store.normalize_key(matched_candidate.key) if matched_candidate.key else ""
    exact_match = next((a for a in active if a.get("normalized_key") == cand_norm_key), None) if cand_norm_key else None

    # --- Retire path (always ask before retiring any existing active decision) ---
    if matched_candidate.action == "retire":
        retire_matches: list[dict[str, Any]]
        if exact_match is not None:
            retire_matches = [exact_match]
        else:
            retire_matches = _find_fuzzy_matches(matched_candidate, active)
        if not retire_matches:
            return False, text
        try:
            await websocket.send_json({
                "type": "decision_ambiguous",
                "action": "retire",
                "candidate": {
                    "key": matched_candidate.key,
                    "value": "",
                    "reason": "",
                },
                "matches": [_format_match_summary(m) for m in retire_matches],
                "match_count": len(retire_matches),
                "exact_key_match": exact_match is not None,
                "repo_root": str(resolved_repo),
            })
        except Exception:
            pass
        return True, remaining_text

    # --- Save / Replace path ---
    # 1. Exact topic match OR positive whole-word old_value_hint match -> ask first!
    target_matches: list[dict[str, Any]] = []
    is_exact_key_match = False
    if exact_match is not None:
        target_matches = [exact_match]
        is_exact_key_match = True
    elif matched_candidate.old_value_hint:
        target_matches = [
            a for a in active
            if _positive_value_match(matched_candidate.old_value_hint, str(a.get("value") or ""))
        ]

    if target_matches:
        if len(target_matches) == 1:
            matched_one = target_matches[0]
            if matched_candidate.value.strip().lower() == str(matched_one.get("value") or "").strip().lower():
                # Identical-value no-op: do not write or emit
                return False, text
        try:
            await websocket.send_json({
                "type": "decision_ambiguous",
                "action": "save",
                "candidate": {
                    "key": matched_candidate.key,
                    "value": matched_candidate.value,
                    "reason": matched_candidate.reason,
                },
                "matches": [_format_match_summary(m) for m in target_matches],
                "match_count": len(target_matches),
                "exact_key_match": is_exact_key_match,
                "repo_root": str(resolved_repo),
            })
        except Exception:
            pass
        return True, remaining_text

    # 2. If no explicit topic key was provided and old_value_hint matched nothing, bail out
    if not matched_candidate.key:
        return False, text

    # 3. Fuzzy / domain-synonym match -> ask user (never auto-save!)
    fuzzy_matches = _find_fuzzy_matches(matched_candidate, active)
    if fuzzy_matches:
        try:
            await websocket.send_json({
                "type": "decision_ambiguous",
                "action": "save",
                "candidate": {
                    "key": matched_candidate.key,
                    "value": matched_candidate.value,
                    "reason": matched_candidate.reason,
                },
                "matches": [_format_match_summary(m) for m in fuzzy_matches],
                "match_count": len(fuzzy_matches),
                "exact_key_match": False,
                "repo_root": str(resolved_repo),
            })
        except Exception:
            pass
        return True, remaining_text

    # 4. Brand-new topic -> auto-save privately with expect_absent=True so a
    # concurrent write on the same topic can never be silently overwritten.
    rem = _remaining_timeout()
    if rem <= 0:
        return False, text
    try:
        saved = await asyncio.to_thread(
            decisions_store.record_decision,
            matched_candidate.key,
            matched_candidate.value,
            matched_candidate.reason,
            visibility="private",
            source_provider=source_provider,
            repo_root=resolved_repo,
            expect_absent=True,
            lock_timeout=rem,
        )
    except decisions_store.DecisionConflictError:
        # Another writer created this topic while we waited for the lock.
        # Re-read and ask the user whether to replace instead of overwriting!
        try:
            fresh = await asyncio.to_thread(
                decisions_store.resolve_decisions, resolved_repo, refresh_mirror=False
            )
            fresh_exact = next(
                (a for a in (fresh.get("active") or []) if a.get("normalized_key") == cand_norm_key),
                None,
            )
            if fresh_exact is not None:
                if matched_candidate.value.strip().lower() == str(fresh_exact.get("value") or "").strip().lower():
                    return False, text
                await websocket.send_json({
                    "type": "decision_ambiguous",
                    "action": "save",
                    "candidate": {
                        "key": matched_candidate.key,
                        "value": matched_candidate.value,
                        "reason": matched_candidate.reason,
                    },
                    "matches": [_format_match_summary(fresh_exact)],
                    "match_count": 1,
                    "exact_key_match": True,
                    "repo_root": str(resolved_repo),
                })
                return True, remaining_text
        except Exception as exc:
            _log.debug("decision_trigger conflict fallback failed: %s", exc)
        return False, text
    except (TimeoutError, ValueError) as exc:
        _log.debug("decision_trigger save skipped: %s", exc)
        return False, text
    except Exception as exc:
        _log.warning("decision_trigger save error: %s", exc)
        return False, text

    rec = saved["decision"]
    _maybe_trigger_team_sync(
        rec.get("visibility"),
        had_previous=False,
        previous_visibility=None,
        repo_root=resolved_repo,
    )
    try:
        await websocket.send_json({
            "type": "decision_saved",
            "decision": rec,
            "superseded_previous": False,
            "previous_entry": None,
            "repo_root": str(resolved_repo),
        })
    except Exception:
        pass
    return True, remaining_text
