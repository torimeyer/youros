"""Memory trigger: detect durable user preferences, facts, and forget phrases.

Explicit trigger grammar:
    remember [that] X       (excludes "remember when...", "remember to <verb>...")
    from now on / going forward / for future reference / as a rule X
    keep in mind [that] X
    [make sure you] always X
    [please] never / don't ever X
    I prefer X              (excludes "I prefer not...")

Natural automatic capture (anywhere in a message, with strict false-positive guards):
    I hate / dislike / can't stand X
    stop / quit / avoid using|saying|writing|adding|showing X
    my default / favorite / primary <thing> is <value>
    we / I use <tool> for|as|instead of <purpose>
    I'm / I am working on <project>
    my name is / call me / I go by / I live in / I'm based in / my timezone is / I work as|at|for X

Forget grammar:
    forget X                (excludes "forget when...", "forget to <verb>...")
    stop remembering X
    don't remember X
    remove / delete X from memory
    never mind [about] X

Public surface (backwards-compatible):
    match_trigger(text)        -> Optional[str]
    match_forget_trigger(text) -> Optional[str]
    extract_memories(text)     -> list[tuple[str, str]]
    classify_section(text)     -> str  ("Preferences" | "Facts")
    handle(text, websocket)    -> bool
"""

from __future__ import annotations

import logging
import re
from typing import Optional

import services.user_memory_store as store

_log = logging.getLogger(__name__)

_MAX_MEMORIES_PER_MESSAGE = 3
_MAX_EXPLICIT_LEN = 300
_MAX_IMPLICIT_LEN = 220

# -- preprocessing helpers ---------------------------------------------------

_FENCED_CODE_RE: re.Pattern[str] = re.compile(r"```[\s\S]*?```", re.MULTILINE)

_SENTENCE_PUNCT_RE: re.Pattern[str] = re.compile(r"([.!?]+)(?=\s+|$)")

_NON_SENTENCE_ABBREVS: frozenset[str] = frozenset({
    "e.g", "i.e", "vs", "dr", "mr", "ms", "mrs", "sr", "jr",
    "st", "no", "fig", "vol", "etc",
})

_CLAUSE_SPLIT_RE: re.Pattern[str] = re.compile(
    r",\s+(?:and|but|also|btw|by\s+the\s+way)\s+",
    re.IGNORECASE,
)

# Conversational prefixes stripped repeatedly before matching a segment.
_CONVERSATIONAL_PREFIX: re.Pattern[str] = re.compile(
    r"^(?:"
    r"please\s+"
    r"|can\s+you\s+"
    r"|could\s+you\s+"
    r"|would\s+you\s+"
    r"|will\s+you\s+"
    r"|hey,?\s+"
    r"|hi,?\s+"
    r"|hello,?\s+"
    r"|ok(?:ay)?,?\s+(?:so\s+)?"
    r"|alright,?\s+"
    r"|so,?\s+"
    r"|just\s+"
    r"|also,?\s+"
    r"|and\s+"
    r"|but\s+"
    r"|actually,?\s+"
    r"|honestly,?\s+"
    r"|personally,?\s+"
    r"|btw,?\s+"
    r"|by\s+the\s+way,?\s+"
    r"|fyi,?\s+"
    r"|heads\s+up,?\s+"
    r"|quick\s+note\s*[:,]?\s*"
    r"|note\s+that\s+"
    r"|note:\s*"
    r"|in\s+general,?\s+"
    r")",
    re.IGNORECASE,
)

# -- forget patterns ---------------------------------------------------------

_FORGET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # "forget X" (excludes "forget when...", "forget to <verb>...")
    (re.compile(r"^forget\s*[,:]?\s*(?!when\b)(?!to\s+\w)(.+)", re.IGNORECASE | re.DOTALL), "forget"),
    # "stop remembering X"
    (re.compile(r"^stop\s+remembering\s*[,:]?\s*(.+)", re.IGNORECASE | re.DOTALL), "stop_remembering"),
    # "don't remember X" / "do not remember X"
    (re.compile(r"^(?:don'?t|do\s+not)\s+remember\s*[,:]?\s*(.+)", re.IGNORECASE | re.DOTALL), "dont_remember"),
    # "remove X from memory" / "delete X from memory"
    (re.compile(r"^(?:remove|delete|drop|clear)\s+(.+?)\s+from\s+(?:my\s+|your\s+)?memory\b.*", re.IGNORECASE | re.DOTALL), "remove_from_memory"),
    # "never mind X" / "never mind about X" (anchored to full message only)
    (re.compile(r"^never\s+mind\s+(?:about\s+)?(.+)", re.IGNORECASE | re.DOTALL), "never_mind"),
]

_MID_MESSAGE_FORGET_KINDS: frozenset[str] = frozenset({
    "forget",
    "stop_remembering",
    "dont_remember",
    "remove_from_memory",
})

_FORGET_EXCLUSION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^forget\s+when\b", re.IGNORECASE),
    re.compile(r"^forget\s+to\s+\w", re.IGNORECASE),
    re.compile(r"^forget\s+(?:about\s+)?(?:it|this|that)\s*$", re.IGNORECASE),
]

# -- false-positive guards ---------------------------------------------------

_QUESTION_START_RE: re.Pattern[str] = re.compile(
    r"^(?:"
    r"what\b|why\b|how\b|when\b|where\b|who\b|which\b|whose\b"
    r"|is\s+(?:it|this|that|there|my|our|the)\b"
    r"|are\s+(?:you|we|they|there)\b"
    r"|do\s+(?:you|i|we|they)\b"
    r"|did\s+(?:you|i|we|they|it)\b"
    r"|does\s+(?:it|this|that|the)\b"
    r"|have\s+(?:you|i|we)\b"
    r"|has\s+(?:it|this|that)\b"
    r"|should\s+(?:i|we|you)\b"
    r"|can\s+(?:i|we)\b"
    r"|could\s+(?:i|we)\b"
    r"|would\s+you\s+mind\b"
    r"|wondering\s+if\b"
    r")",
    re.IGNORECASE,
)

_CONDITIONAL_START_RE: re.Pattern[str] = re.compile(
    r"^(?:if|unless|suppose|assuming|whether|imagine|what\s+if|in\s+case|let'?s)\b",
    re.IGNORECASE,
)

_QUOTED_ATTRIBUTION_RE: re.Pattern[str] = re.compile(
    r"^\s*[\"'\u201c\u201d]"
    r"|\b(?:says?|said|wrote|written|reads?|prints?|logs?|returned?|shows?|contains?|error\s+message)\s*[:\-]?\s*[\"'\u201c]",
    re.IGNORECASE,
)

_CODE_OR_LOG_RE: re.Pattern[str] = re.compile(
    r"(?:"
    r"\bTraceback\b"
    r"|\b(?:TypeError|ValueError|ReferenceError|SyntaxError|AssertionError|AttributeError|KeyError|RuntimeError|OSError|ImportError|NameError)\b"
    r"|\bException:"
    r"|\bError:"
    r"|\bexit\s+code\b"
    r"|\bHTTP/[12]"
    r"|\blocalhost:\d+"
    r"|\b127\.0\.0\.1\b"
    r"|https?://"
    r"|===|!==|=>|!=|==|::|->"
    r"|[\{\}]|</|/>"
    r"|\b(?:async\s+)?def\s+\w+\s*\("
    r"|\bclass\s+\w+\s*[\(:]"
    r"|\b(?:import|const|let|var|function)\s+\w+\s*(?:=|\()"
    r"|\bFile\s+[\"'][^\"']+[\"'],\s+line\s+\d+"
    r"|/(?:Users|home|var|tmp|etc|opt)/"
    r"|\b(?:src|api|app|web|tests?)/[\w./-]+"
    r"|\b[\w-]+\.(?:py|tsx|jsx|json|ya?ml|toml|css|html|sql|sh)\b"
    r")",
    re.IGNORECASE,
)

_EPHEMERAL_RE: re.Pattern[str] = re.compile(
    r"(?:"
    r"\bright\s+now\b"
    r"|\bfor\s+now\b"
    r"|\bthis\s+time\b"
    r"|\bthis\s+turn\b"
    r"|\bthis\s+once\b"
    r"|\btemporarily\b"
    r"|\btoday\b"
    r"|\btonight\b"
    r"|\btomorrow\b"
    r"|\byesterday\b"
    r"|\blast\s+night\b"
    r"|\bthis\s+(?:morning|afternoon|evening)\b"
    r"|\b(?:this|that)\s+(?:bug|error|crash|issue|file|line|test|pr|commit|branch|diff|change|fix|function|method|class|component|button|card|modal|page|screen|tab|message|reply|response|task|ticket|log|trace|output|build|deploy|run|check|session)\b"
    r"|\bthe\s+(?:bug|error|crash|stack\s+trace|traceback|failing\s+test|broken\s+test)\b"
    r"|\byet\s*$"
    r")",
    re.IGNORECASE,
)

_HATE_EPHEMERAL_OBJ_RE: re.Pattern[str] = re.compile(
    r"^(?:this|that|it|them|him|her)\b"
    r"|^to\s+(?:bother|ask|say|tell|interrupt|be|sound|break|bring|add|delay|miss|see|hear|admit|rush)\b"
    r"|^when\s+(?:this|that|it)\b"
    r"|^how\s+(?:this|that|it)\b"
    r"|\b(?:bug|bugs|error|errors|crash|crashes|crashing|crashed|fails|failing|failed|broke|broken|breaks|happens|exception|timeout)\b",
    re.IGNORECASE,
)

_PREFER_EPHEMERAL_OBJ_RE: re.Pattern[str] = re.compile(
    r"^(?:this|that|it)\b"
    r"|\boption\s+[a-z0-9]\b"
    r"|\bthe\s+(?:first|second|third|fourth|last|other|top|bottom|left|right)\s+one\b"
    r"|\b(?:this|that)\s+(?:one|version|approach|option|variant|draft|design|layout|color)\b",
    re.IGNORECASE,
)

_CALL_ME_NON_NAMES: frozenset[str] = frozenset({
    "back", "later", "soon", "anytime", "sometime", "crazy", "old",
    "weird", "picky", "paranoid", "stupid", "lazy", "stubborn", "silly",
    "boring", "naive", "maybe", "please", "now", "today", "tonight",
    "tomorrow", "first", "next", "out", "up", "in", "over", "directly",
    "instead", "when", "if", "at", "on", "there", "here", "again",
    "once", "twice",
})

_WORKING_ON_EPHEMERAL_RE: re.Pattern[str] = re.compile(
    r"^(?:it|that|this|them|one)\s*$"
    r"|^(?:this|that)\b"
    r"|^(?:a|the|an)\s+(?:bug|issue|error|crash|fix|pr|commit|test|ticket|patch|build|deploy|task|file)\b"
    r"|^(?:fixing|debugging|testing|checking|updating|editing|refactoring|cleaning|investigating|figuring|getting|trying|solving|reproducing|looking|running|deploying|committing|pushing|merging|reviewing)\b"
    r"|\b(?:bug|error|crash|failing|broken|test|tests|pr|commit|branch)\b",
    re.IGNORECASE,
)

_DEFAULT_EPHEMERAL_VAL_RE: re.Pattern[str] = re.compile(
    r"^(?:this|that|it|broken|down|failing|empty|blank|missing|not\s+working|gone|stuck)\b",
    re.IGNORECASE,
)

_ALWAYS_OBSERVATION_RE: re.Pattern[str] = re.compile(
    r"^(?:remember|forget|has|had|is|was|were|are|fails?|crashes?|breaks?|happens?|gets?|seems?|looks?|takes?|returns?|throws?|times?\s+out"
    r"|good|great|nice|fun|happy|glad|cool|awesome|helpful|worth|a\s+pleasure|better|best|easier|harder|worse|possible|impossible)\b",
    re.IGNORECASE,
)

_NEVER_OBSERVATION_RE: re.Pattern[str] = re.compile(
    r"^(?:mind|heard|seen|knew|worked|works|finishes?|happens?|returns?|gets?|had|was|been|thought|tried|used\s+to"
    r"|better|again|too\s+late|enough|fails?|less|more|the\s+same)\b",
    re.IGNORECASE,
)

_PRONOUN_ONLY_RE: re.Pattern[str] = re.compile(
    r"^(?:it|this|that|them|those|these|here|there|so|now|anything|nothing|something)$",
    re.IGNORECASE,
)

# -- trigger patterns --------------------------------------------------------

# Explicit patterns: user is directly giving a standing rule or memory write.
_EXPLICIT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # "remember [that] X" (excludes "remember when...", "remember to <verb>...")
    (re.compile(r"^remember\s*[,:]?\s*(?:that\s+)?(?!when\b)(?!to\s+\w)(.+)", re.IGNORECASE | re.DOTALL), "remember"),
    # "from now on / going forward / for future reference / as a rule X"
    (re.compile(r"^(?:from\s+now\s+on|going\s+forward|for\s+future\s+reference|as\s+a\s+rule)\s*[,:]?\s*(.+)", re.IGNORECASE | re.DOTALL), "from_now_on"),
    # "keep in mind [that] X"
    (re.compile(r"^keep\s+in\s+mind\s*[,:]?\s*(?:that\s+)?(.+)", re.IGNORECASE | re.DOTALL), "keep_in_mind"),
    # "[make sure you / be sure to / you should] always X"
    (re.compile(r"^(?:(?:make|be)\s+sure\s+(?:you\s+|to\s+)?|you\s+should\s+)?always\s+(.+)", re.IGNORECASE | re.DOTALL), "always"),
    # "[make sure you / you should / you must] never [ever] X"
    (re.compile(r"^(?:(?:make|be)\s+sure\s+(?:you\s+|to\s+)?|you\s+(?:should|must)\s+)?never(?:\s+ever)?\s+(.+)", re.IGNORECASE | re.DOTALL), "never"),
    # "don't ever X" / "do not ever X"
    (re.compile(r"^(?:don'?t|do\s+not)\s+ever\s+(.+)", re.IGNORECASE | re.DOTALL), "never"),
    # "I prefer X" (excludes "I prefer not...")
    (re.compile(r"^i\s+(?:really\s+|strongly\s+|usually\s+|generally\s+|always\s+)?prefer\s*[,:]?\s*(?!not\b)(.+)", re.IGNORECASE | re.DOTALL), "i_prefer"),
    # "I'd rather X" / "I'd prefer X"
    (re.compile(r"^i'?d\s+(?:much\s+)?(?:rather|prefer)\s+(?!not\b)(.+)", re.IGNORECASE | re.DOTALL), "i_prefer_full"),
]

# Implicit natural-language patterns: durable aversions, habits, defaults, stack, identity.
_IMPLICIT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # "I hate / dislike / detest / loathe X"
    (re.compile(r"^i\s+(?:really\s+|absolutely\s+|strongly\s+)?(?:hate|dislike|detest|loathe)\s+(.+)", re.IGNORECASE | re.DOTALL), "i_hate"),
    # "I can't stand X"
    (re.compile(r"^i\s+(?:really\s+)?can'?t\s+stand\s+(.+)", re.IGNORECASE | re.DOTALL), "i_hate"),
    # "stop / quit / avoid using|saying|writing|adding|including|showing|putting X"
    (re.compile(r"^(?:stop|quit|avoid)\s+(?:using|saying|writing|adding|including|showing|putting)\s+(.+)", re.IGNORECASE | re.DOTALL), "stop_using"),
    # "my default / preferred / favorite / main / primary / go-to <thing> is|are <value>"
    (re.compile(r"^my\s+(?:default|preferred|favorite|favourite|main|primary|go-to)\s+[a-z0-9][a-z0-9\s-]{0,40}\s+(?:is|are)\s+(.+)", re.IGNORECASE | re.DOTALL), "my_default"),
    # "we / I / our team use <tool> for|as|to|instead of <purpose>"
    (re.compile(r"^(?:we|i|our\s+team|my\s+team)\s+(?:always\s+|usually\s+|typically\s+|mostly\s+)?use\s+(.+?)\s+(?:for|as|instead\s+of)\s+(.+)", re.IGNORECASE | re.DOTALL), "we_use"),
    # "I'm / I am / we're working on <project>"
    (re.compile(r"^(?:i'?m|i\s+am|we'?re|we\s+are)\s+(?:currently\s+)?working\s+on\s+(.+)", re.IGNORECASE | re.DOTALL), "working_on"),
    # "my name is X" / "call me X" / "I go by X"
    (re.compile(r"^(?:my\s+name\s+is|call\s+me|i\s+go\s+by)\s+([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+)?)\s*$", re.IGNORECASE), "identity_fact"),
    # "I live in X" / "I'm based in X" / "my timezone is X" / "I work as|at|for X"
    (re.compile(r"^(?:i\s+live\s+in|(?:i'?m|i\s+am)\s+based\s+in|my\s+time\s*zone\s+is|i\s+work\s+(?:at|for|as))\s+(.+)", re.IGNORECASE | re.DOTALL), "identity_fact"),
]

# Phrase-level exclusions applied after prefix normalization.
_EXCLUSION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^remember\s+to\s+\w", re.IGNORECASE),
    re.compile(r"^remember\s+when\b", re.IGNORECASE),
    re.compile(r"^always\s+(?:remember|forget)\b", re.IGNORECASE),
]

# Fact-shaped phrases: text that matches these is filed under "Facts".
_FACT_SIGNALS: list[re.Pattern[str]] = [
    re.compile(r"\bi\s+am\b", re.IGNORECASE),
    re.compile(r"\bi'?m\s+(?:a|an)\b", re.IGNORECASE),
    re.compile(r"\b(?:i'?m|i\s+am|we'?re|we\s+are)\s+(?:currently\s+)?(?:working\s+on|based\s+in)\b", re.IGNORECASE),
    re.compile(r"\b(?:we|i|our\s+team|my\s+team)\s+(?:always\s+|usually\s+|typically\s+|mostly\s+)?use\s+.+?\s+(?:for|as|instead\s+of)\b", re.IGNORECASE),
    re.compile(r"\bmy\s+(?:[\w-]+\s+){1,3}(?:is|are)\b", re.IGNORECASE),
    re.compile(r"\bi\s+(?:work|live|grew)\b", re.IGNORECASE),
    re.compile(r"\bmy\s+name\b", re.IGNORECASE),
    re.compile(r"\b(?:call\s+me|i\s+go\s+by)\b", re.IGNORECASE),
]


# -- internal helpers --------------------------------------------------------


def _strip_conversational_prefixes(text: str) -> str:
    """Repeatedly strip polite or transitional leading fillers."""
    cur = text.strip()
    for _ in range(6):
        nxt = _CONVERSATIONAL_PREFIX.sub("", cur).strip()
        if nxt == cur:
            break
        cur = nxt
    return cur


def _strip_fenced_code(text: str) -> str:
    """Remove triple-backtick code blocks before scanning prose."""
    return _FENCED_CODE_RE.sub("\n", text)


def _split_segments(text: str) -> list[str]:
    """Split prose into sentence-level segments while preserving trailing '?'."""
    cleaned = _strip_fenced_code(text)
    segments: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        pos = 0
        for m in _SENTENCE_PUNCT_RE.finditer(line):
            punct = m.group(1)
            start = m.start(1)
            end = m.end(1)
            # Do not split on abbreviations like "e.g." or "Dr." when using a single period.
            if punct == ".":
                prefix = line[pos:start].rstrip()
                last_token = prefix.split()[-1].lower().strip("\"'(") if prefix else ""
                if last_token in _NON_SENTENCE_ABBREVS or (len(last_token) == 1 and last_token.isalpha()):
                    continue
            seg = line[pos:end].strip()
            if seg:
                segments.append(seg)
            pos = end
        tail = line[pos:].strip()
        if tail:
            segments.append(tail)
    return segments


def _clean_extracted_bullet(text: str) -> str:
    """Normalize whitespace and strip trailing sentence punctuation."""
    collapsed = " ".join((text or "").split()).strip()
    # Strip trailing period or exclamation mark while keeping meaningful text.
    collapsed = re.sub(r"[.!]+$", "", collapsed).strip()
    return collapsed


def _is_rejected_segment(segment: str, *, explicit: bool = False) -> bool:
    """Return True if *segment* is a question, code/log snippet, quote, or noise."""
    raw = segment.strip()
    if not raw or len(raw) < 3:
        return True
    max_len = _MAX_EXPLICIT_LEN if explicit else _MAX_IMPLICIT_LEN
    if len(raw) > max_len:
        return True
    if raw.endswith("?") or raw.rstrip("\"'").endswith("?"):
        return True
    if _QUOTED_ATTRIBUTION_RE.search(raw):
        return True
    if _CODE_OR_LOG_RE.search(raw):
        return True

    stripped_no_punct = re.sub(r"[.!]+$", "", raw).strip()
    norm = _strip_conversational_prefixes(stripped_no_punct)
    if _QUESTION_START_RE.match(stripped_no_punct) or _QUESTION_START_RE.match(norm):
        return True
    if _CONDITIONAL_START_RE.match(stripped_no_punct) or _CONDITIONAL_START_RE.match(norm):
        return True
    return False


def _starts_with_forget_phrase(segment: str) -> bool:
    """Return True when *segment* is a forget command (must not trigger remember)."""
    cleaned = re.sub(r"[.!]+$", "", segment.strip()).strip()
    norm = _strip_conversational_prefixes(cleaned)
    for excl in _FORGET_EXCLUSION_PATTERNS:
        if excl.match(norm):
            return False
    for pattern, _kind in _FORGET_PATTERNS:
        if pattern.match(norm):
            return True
    return False


def _match_single_segment(segment: str) -> Optional[str]:
    """Try matching one sentence or clause into a cleaned plain-English memory."""
    if _starts_with_forget_phrase(segment):
        return None
    if _is_rejected_segment(segment, explicit=True):
        return None

    body_no_punct = re.sub(r"[.!]+$", "", segment.strip()).strip()
    normalized = _strip_conversational_prefixes(body_no_punct)
    if not normalized:
        return None

    for excl in _EXCLUSION_PATTERNS:
        if excl.match(normalized):
            return None

    # 1. Explicit patterns
    for pattern, kind in _EXPLICIT_PATTERNS:
        m = pattern.match(normalized)
        if not m:
            continue
        captured = _clean_extracted_bullet(m.group(1))
        if not captured or len(captured) < 3 or _PRONOUN_ONLY_RE.match(captured):
            return None
        if kind == "always":
            if _ALWAYS_OBSERVATION_RE.match(captured) or _EPHEMERAL_RE.search(captured):
                return None
            return f"Always {captured}"
        if kind == "never":
            if _NEVER_OBSERVATION_RE.match(captured) or _EPHEMERAL_RE.search(captured):
                return None
            return f"Never {captured}"
        if kind == "keep_in_mind":
            if _EPHEMERAL_RE.search(captured):
                return None
            return captured
        if kind == "i_prefer":
            if _EPHEMERAL_RE.search(captured) or _PREFER_EPHEMERAL_OBJ_RE.search(captured):
                return None
            return f"I prefer {captured}"
        if kind == "i_prefer_full":
            if _EPHEMERAL_RE.search(captured) or _PREFER_EPHEMERAL_OBJ_RE.search(captured):
                return None
            return _clean_extracted_bullet(normalized)
        # remember / from_now_on
        if kind == "from_now_on" and _EPHEMERAL_RE.search(captured):
            return None
        return captured

    # 2. Implicit natural-language patterns (stricter length and ephemeral guards)
    if _is_rejected_segment(segment, explicit=False):
        return None
    if _EPHEMERAL_RE.search(normalized):
        return None

    for pattern, kind in _IMPLICIT_PATTERNS:
        m = pattern.match(normalized)
        if not m:
            continue
        captured = _clean_extracted_bullet(m.group(1))
        if not captured or len(captured) < 2 or _PRONOUN_ONLY_RE.match(captured):
            return None

        if kind == "i_hate":
            # Allow "it when <durable complaint>" while blocking "I hate it" / "I hate this bug".
            hate_target = re.sub(r"^it\s+when\s+", "when ", captured, flags=re.IGNORECASE)
            if _HATE_EPHEMERAL_OBJ_RE.search(hate_target):
                return None
            return _clean_extracted_bullet(normalized)

        if kind == "stop_using":
            if _HATE_EPHEMERAL_OBJ_RE.search(captured):
                return None
            return _clean_extracted_bullet(normalized)

        if kind == "my_default":
            if _DEFAULT_EPHEMERAL_VAL_RE.search(captured):
                return None
            return _clean_extracted_bullet(normalized)

        if kind == "we_use":
            purpose = _clean_extracted_bullet(m.group(2))
            if not purpose or _PRONOUN_ONLY_RE.match(purpose):
                return None
            if _EPHEMERAL_RE.search(purpose):
                return None
            return _clean_extracted_bullet(normalized)

        if kind == "working_on":
            if _WORKING_ON_EPHEMERAL_RE.search(captured):
                return None
            return _clean_extracted_bullet(normalized)

        if kind == "identity_fact":
            if normalized.lower().startswith("call me "):
                first_word = captured.split()[0].lower()
                if first_word in _CALL_ME_NON_NAMES:
                    return None
            return _clean_extracted_bullet(normalized)

    return None


# -- public API --------------------------------------------------------------


def match_forget_trigger(text: str) -> Optional[str]:
    """Return extracted forget text if *text* is a forget-trigger phrase.

    Returns None when the message is not a forget trigger.
    Applies conversational-prefix normalization and scans multi-sentence
    messages for explicit forget directives.
    """
    if not text or not text.strip():
        return None

    stripped = _strip_fenced_code(text).strip()
    if not stripped or stripped.endswith("?"):
        return None

    # 1. Check full normalized message first (preserves legacy exact behavior).
    normalized = _strip_conversational_prefixes(stripped)
    for excl in _FORGET_EXCLUSION_PATTERNS:
        if excl.match(normalized):
            return None

    for pattern, _kind in _FORGET_PATTERNS:
        m = pattern.match(normalized)
        if m:
            extracted = _clean_extracted_bullet(m.group(1))
            if extracted:
                return extracted

    # 2. Scan individual sentences for explicit mid-message forget commands.
    for segment in _split_segments(text):
        if segment.endswith("?"):
            continue
        seg_clean = re.sub(r"[.!]+$", "", segment.strip()).strip()
        seg_norm = _strip_conversational_prefixes(seg_clean)
        if any(excl.match(seg_norm) for excl in _FORGET_EXCLUSION_PATTERNS):
            continue
        for pattern, kind in _FORGET_PATTERNS:
            if kind not in _MID_MESSAGE_FORGET_KINDS:
                continue
            m = pattern.match(seg_norm)
            if m:
                extracted = _clean_extracted_bullet(m.group(1))
                if extracted:
                    return extracted

    return None


def extract_memories(text: str) -> list[tuple[str, str]]:
    """Extract up to 3 durable (section, bullet_text) pairs from *text*.

    Scans every sentence (and coordinated clauses after ", and / , also / , btw")
    while ignoring fenced code blocks, questions, stack traces, file paths, and
    ephemeral debugging instructions.
    """
    if not text or not text.strip():
        return []

    results: list[tuple[str, str]] = []
    for segment in _split_segments(text):
        candidate = _match_single_segment(segment)
        if candidate is None:
            # Check trailing clauses like "Fix the button padding, and make sure you always..."
            clauses = _CLAUSE_SPLIT_RE.split(segment)
            if len(clauses) > 1:
                for clause in clauses[1:]:
                    candidate = _match_single_segment(clause)
                    if candidate is not None:
                        break

        if candidate is None:
            continue

        # Avoid saving duplicate bullets from the same message.
        if any(store._is_duplicate_bullet(candidate, existing) for _, existing in results):
            continue

        section = classify_section(candidate)
        results.append((section, candidate))
        if len(results) >= _MAX_MEMORIES_PER_MESSAGE:
            break

    return results


def match_trigger(text: str) -> Optional[str]:
    """Return the first extracted durable preference or fact, or None."""
    items = extract_memories(text)
    if not items:
        return None
    return items[0][1]


def classify_section(text: str) -> str:
    """Return "Facts" if *text* reads as a personal or team fact, else "Preferences"."""
    for pattern in _FACT_SIGNALS:
        if pattern.search(text):
            return "Facts"
    return "Preferences"


async def handle(text: str, websocket) -> bool:  # type: ignore[type-arg]
    """Attempt a memory forget or automatic memory write for *text*.

    Forget path: checked first. If *text* is a forget phrase, calls
    ``store.remove_bullet`` and emits one of:
      - ``memory_removed``          : single match removed
      - ``memory_remove_ambiguous`` : multiple matches; user must pick
      - ``memory_remove_failed``    : no match found

    Remember path: extracts durable preferences/facts anywhere in *text*,
    skips duplicates already in user memory, appends new bullets, and emits
    ``memory_added`` with ``{"type": "memory_added", "data": bullet, "section": section}``
    only when something was actually written. On write failure emits
    ``memory_write_failed``.

    Returns True if a forget fired or at least one new memory was saved,
    False otherwise.
    """
    # -- forget path ---------------------------------------------------------
    forget_text = match_forget_trigger(text)
    if forget_text is not None:
        try:
            result = store.remove_bullet(forget_text)
        except Exception as exc:
            _log.error("memory remove failed: %s", exc)
            try:
                await websocket.send_json({"type": "memory_remove_failed", "data": str(exc)})
            except Exception:
                pass
            return True

        if result is None:
            try:
                await websocket.send_json({
                    "type": "memory_remove_failed",
                    "data": "I don't have a preference about that.",
                })
            except Exception:
                pass
        elif isinstance(result, list):
            try:
                await websocket.send_json({
                    "type": "memory_remove_ambiguous",
                    "data": result,
                })
            except Exception:
                pass
        else:
            try:
                await websocket.send_json({"type": "memory_removed", "data": result})
            except Exception:
                pass
        return True

    # -- remember path -------------------------------------------------------
    items = extract_memories(text)
    if not items:
        return False

    any_saved = False
    for section, extracted in items:
        try:
            wrote = store.append_bullet(section, extracted)
        except Exception as exc:
            _log.error("memory write failed: %s", exc)
            try:
                await websocket.send_json({"type": "memory_write_failed", "data": str(exc)})
            except Exception:
                pass
            continue

        # Skip emitting when deduplication determined the bullet already exists.
        if wrote is False:
            continue

        any_saved = True
        try:
            await websocket.send_json({
                "type": "memory_added",
                "data": extracted,
                "section": section,
            })
        except Exception:
            pass

    return any_saved
