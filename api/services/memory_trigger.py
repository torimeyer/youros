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
    forget X                (dedicated short message only; excludes "forget when...", "forget to <verb>...")
    stop remembering X
    don't remember X
    remove / delete X from your/my/saved/chat memory
    never mind [about] X    (dedicated short message only)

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

_MAX_DEDICATED_FORGET_LEN = 120
_MAX_DEDICATED_FORGET_WORDS = 15

# Explicit personal/saved/chat qualifier required before "memory" so coding
# instructions like "delete new users from memory after the test" (RAM/cache)
# never delete saved user memories.
_QUALIFIED_MEMORY_PHRASE = (
    r"(?:(?:my|your)\s+(?:saved\s+|chat\s+)?|(?:the\s+)?(?:saved|chat)\s+)memor(?:y|ies)\b"
)

_FORGET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Explicit memory-framed forget: "forget that I ...", "forget my preference/rule/memory/fact ...",
    # or "forget X from your/my/saved/chat memory".
    (
        re.compile(
            r"^forget\s*[,:]?\s*("
            r"(?:that\s+(?:i|we|my|our)\b.+)"
            r"|(?:(?:about\s+)?(?:(?:my|our)\s+(?:preference|preferences|memory|memories|rule|rules|fact|facts)|(?:your|saved|chat)\s+(?:memory|memories))\b.+)"
            r"|(?:.+?\s+from\s+" + _QUALIFIED_MEMORY_PHRASE + r".*)"
            r")",
            re.IGNORECASE | re.DOTALL,
        ),
        "forget_explicit",
    ),
    # Bare "forget X" (excludes "forget when...", "forget to <verb>...") - dedicated short message only
    (re.compile(r"^forget\s*[,:]?\s*(?!when\b)(?!to\s+\w)(.+)", re.IGNORECASE | re.DOTALL), "forget"),
    # "stop remembering X"
    (re.compile(r"^stop\s+remembering\s*[,:]?\s*(.+)", re.IGNORECASE | re.DOTALL), "stop_remembering"),
    # "don't remember X" / "do not remember X"
    (re.compile(r"^(?:don'?t|do\s+not)\s+remember\s*[,:]?\s*(?!when\b)(?!to\s+\w)(.+)", re.IGNORECASE | re.DOTALL), "dont_remember"),
    # "remove X from your/my/saved/chat memory" / "delete X from your/my/saved/chat memory"
    (
        re.compile(
            r"^(?:remove|delete|drop|clear)\s+(.+?)\s+from\s+" + _QUALIFIED_MEMORY_PHRASE + r".*",
            re.IGNORECASE | re.DOTALL,
        ),
        "remove_from_memory",
    ),
    # "never mind X" / "never mind about X" (dedicated short message only)
    (re.compile(r"^never\s+mind\s+(?:about\s+)?(.+)", re.IGNORECASE | re.DOTALL), "never_mind"),
]

# Only explicit memory-targeted forget phrases are scanned mid-message.
# Bare "forget X" and "never mind X" require a short dedicated message.
_MID_MESSAGE_FORGET_KINDS: frozenset[str] = frozenset({
    "forget_explicit",
    "stop_remembering",
    "dont_remember",
    "remove_from_memory",
})

_DEDICATED_ONLY_FORGET_KINDS: frozenset[str] = frozenset({
    "forget",
    "never_mind",
})

_TRAILING_FROM_MEMORY_RE: re.Pattern[str] = re.compile(
    r"\s+from\s+" + _QUALIFIED_MEMORY_PHRASE + r".*$",
    re.IGNORECASE,
)

_MEMORY_META_WORD_RE: re.Pattern[str] = re.compile(
    r"\b(?:preference|preferences|memory|memories|rule|rules|fact|facts)\b"
    r"|\b(?:my|our)\s+(?:[\w-]+\s+){0,2}defaults?\b",
    re.IGNORECASE,
)

_LEADING_FORGET_ABOUT_RE: re.Pattern[str] = re.compile(
    r"^(?:all\s+)?about\s+",
    re.IGNORECASE,
)

_NON_MEMORY_UI_OR_CODE_TARGET_RE: re.Pattern[str] = re.compile(
    r"^(?!(?:i|we|always|never|don'?t|do\s+not)\b)"
    r"(?:(?:the|a|an|this|that|these|those|my|our|your)\s+)?(?:[\w-]+\s+){0,3}"
    r"(?:banners?|modals?|dialogs?|popups?|popovers?|tooltips?|toasts?|alerts?|notifications?|badges?|spinners?|loaders?|skeletons?|overlays?|drawers?|sidebars?|navbars?|headers?|footers?|menus?|dropdowns?|buttons?|cards?|panels?|tabs?|pages?|screens?|views?|forms?|inputs?|fields?|checkboxes?|toggles?|switches?|sliders?|icons?|avatars?|images?|thumbnails?|widgets?|toolbars?|statusbars?|breadcrumbs?|pagination|tables?|rows?|columns?|borders?|shadows?|placeholders?|counters?|indicators?|settings?|defaults?|notes?|docs?|changelog|bugs?|issues?|errors?|crashes?|tests?|prs?|commits?|branches?|diffs?|files?|endpoints?|routes?|queries?|query|cache|layout|styling|tickets?|tasks?|builds?|deploys?|deployments?|releases?|specs?|plans?|drafts?|configs?|logs?|checks?|warnings?|patches?|fixes|changes?|features?|components?|scripts?|migrations?)\b",
    re.IGNORECASE,
)

_FORGET_TASK_PIVOT_RE: re.Pattern[str] = re.compile(
    r"\binstead\b|,\s*(?:fix|let'?s|work|focus|check|update|use)\b",
    re.IGNORECASE,
)

_FORGET_EXCLUSION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^forget\s+when\b", re.IGNORECASE),
    re.compile(r"^forget\s+to\s+\w", re.IGNORECASE),
    re.compile(r"^forget\s+(?:(?:all\s+)?about\s+)?(?:it|this|that|them|these|those)\s*$", re.IGNORECASE),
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
    r"^(?:this|that|it|both|neither|either)\b"
    r"|(?:(?:\b(?:option|approach|choice|version|variant|plan|path|idea|proposal|candidate|example|way|draft|design|solution|fix|method|number)\s+[a-z0-9])|#\d+)\b"
    r"|\bthe\s+(?:first|second|third|fourth|fifth|next|previous|prev|last|other|latter|former|earlier|later|newer|older|top|bottom|left|right|middle|original|current|new|old|updated|revised|simpler|shorter|longer|cleaner|faster|safer)"
    r"(?:\s+(?:one|approach|option|way|version|variant|choice|idea|plan|path|route|direction|solution|fix|draft|design|layout|style|color|format|name|title|copy|wording|phrasing|proposal|suggestion|alternative|candidate|patch|change|implementation|method|strategy|pattern|model|answer|reply|response|example|mock|mockup|screen|flow|tab|branch|commit|pr))?\b"
    r"|\b(?:this|that)\s+(?:one|version|approach|option|variant|way|choice|idea|plan|path|solution|fix|draft|design|layout|color|style|format)\b",
    re.IGNORECASE,
)

# UI and software-behavior instructions (e.g. "Stop showing the banner when the user is offline").
_UI_OR_APP_INSTRUCTION_RE: re.Pattern[str] = re.compile(
    r"^(?:the|a|an|this|that)\s+(?:[\w-]+\s+){0,2}"
    r"(?:banner|modal|dialog|popup|popover|tooltip|toast|alert|notification|badge|spinner|loader|skeleton|overlay|drawer|sidebar|navbar|header|footer|menu|dropdown|button|card|panel|tab|page|screen|view|form|input|field|checkbox|toggle|switch|slider|icon|avatar|image|thumbnail|widget|toolbar|statusbar|breadcrumbs?|pagination|table|row|column|border|shadow|placeholder|counter|indicator|progress\s+bar|loading\s+state|empty\s+state|error\s+state|offline\s+state)\b"
    r"|\bwhen\s+(?:the\s+user|a\s+user|users|someone|logged\s+(?:in|out)|signed\s+(?:in|out)|offline|online|loading|empty|idle|hovering|clicking|scrolling|submitting|disconnected|reconnecting)\b"
    r"|\b(?:on\s+(?:click|hover|focus|blur|submit|load|page\s+load|mount|scroll|resize|mobile|desktop|ios|android|safari|chrome)|in\s+(?:the\s+app|the\s+ui|the\s+dom|the\s+browser|production|staging|dev\s+mode|dark\s+mode|light\s+mode))\b",
    re.IGNORECASE,
)

_SHOWING_SPECIFIC_THING_RE: re.Pattern[str] = re.compile(
    r"^(?:stop|quit|avoid)\s+showing\s+(?:the|a|an)\b",
    re.IGNORECASE,
)

_CHAT_STYLE_SCOPE_RE: re.Pattern[str] = re.compile(
    r"\bin\s+(?:your\s+)?(?:replies|responses|answers|chat)\b",
    re.IGNORECASE,
)

# Secret / credential guard: NEVER store secrets, tokens, passwords, PINs, or private keys in MEMORY.md.
_SECRET_KEYWORD_RE: re.Pattern[str] = re.compile(
    r"(?:"
    r"\bapi[\s_-]?keys?\b"
    r"|\baccess[\s_-]?keys?\b"
    r"|\bprivate[\s_-]?keys?\b"
    r"|\bssh[\s_-]?keys?\b"
    r"|\bsigning[\s_-]?keys?\b"
    r"|\bencryption[\s_-]?keys?\b"
    r"|\bmaster[\s_-]?keys?\b"
    r"|\blicense[\s_-]?keys?\b"
    r"|\bauth[\s_-]?keys?\b"
    r"|\b(?:aws|gcp|azure|openai|anthropic|claude|gemini|stripe|github|gitlab|slack|twilio|sendgrid|supabase|firebase|vercel|cloudflare|datadog|sentry|npm|pypi|docker|heroku|netlify|digitalocean|prod|production|staging|root|admin|db|database|webhook|oauth|jwt|gpg|pgp|tls|ssl)[\s_-]+keys?\b"
    r"|\bsecrets?\b"
    r"|\btokens?\b"
    r"|\bpass[\s_-]?words?\b"
    r"|\bpasswd\b"
    r"|\bpwds?\b"
    r"|\b(?:my|our|the)\s+pw\b"
    r"|\bwi[\s-]?fi\s*(?::|=)"
    r"|\bwi[\s-]?fi\s+(?:is|are|was|were)\s+(?!(?:(?:not|no\s+longer|never|always|often|usually|sometimes|rarely|still|currently|mostly|generally|super|very|really|pretty|quite|fairly|extremely|terribly|horribly|awfully|kind\s+of|sort\s+of|a\s+(?:bit|little)|too|so|way|much|getting|being)\s+){0,3}(?:slow(?:er|est)?|fast(?:er|est)?|quick(?:er|est)?|flak(?:y|ey)|spotty|weak(?:er|est)?|strong(?:er|est)?|down|up|back(?:\s+(?:up|online))?|out|offline|online|broken|dead|unstable|stable|unreliable|reliable|intermittent|patchy|laggy|sluggish|terrible|horrible|awful|bad|worse|worst|poor|good|great|fine|okay|ok|solid|decent|working|disconnected|dropping|cutting\s+out|acting\s+up|congested|throttled|capped|metered|off|on|disabled|enabled|unavailable|available|unreachable|inconsistent|shaky|sketchy|iffy)\b(?![-_@#$%^&*=\d])(?:(?!\d|[_@#$%^&*=]|!\S).)*$)"
    r"|\bwi[\s-]?fi\s+(?:[\w-]+\s+){0,1}(?:pass(?:word|code|phrase|key)?|pw|pwd|keys?|codes?|pins?|login|creds?|credentials?|secrets?)\b"
    r"|\b(?:my|our|the|guest|home|office)\s+wi[\s-]?fi\s+\S*(?:\d|[-_!@#$%^&*])\S*"
    r"|\b(?:wi[\s-]?fi|router|network|hotspot|admin|root|sudo|ssh|vpn|login|account|email|bank|vault|db|database|guest|netflix|spotify|hulu|disney|apple|icloud|google|gmail|github|slack|aws|steam|xbox|playstation|mac|laptop|phone|computer|server|work|home|office)\s+(?:[\w-]+\s+){0,1}(?:pass|pw)\b"
    r"|\b(?:my|our|the)\s+(?:(?!(?:tests?|checks?|builds?|suites?|specs?|jobs?|pipelines?|lints?|assertions?|workflows?|steps?|gates?|scripts?|first|second|third|final|next|quick|full|single|double|review|edit|cleanup|polish|boarding|season|day|bus|train|transit|ski|gym|parking|press|hall|visitor|free|hard)\b)[\w-]+\s+){0,2}(?:pass|pw)\s+(?!(?:before|after|when|if|while|unless|until|on|in|for|with|without|to|from|through|by|and|or|but|into|out|over|under|up|down|off|around|along|away|back|as|at|of|locally|cleanly|fast|quickly|easily|automatically|reliably|every|each)\b)\S+"
    r"|\b(?:pass|pw)\s*(?:is|are|was|were|:|=)"
    r"|\bpass[\s_-]?codes?\b"
    r"|\bpass[\s_-]?phrases?\b"
    r"|\bpass[\s_-]?key\w*\b"
    r"|\bcredentials?\b"
    r"|\bcreds\b"
    r"|\blogins?\s*(?:is|are|was|were|:|=)"
    r"|\blogin\s+(?:info|details|creds|credentials|password|pass|pwd|pw|code|pin|key|token)\b"
    r"|\bsign[\s-]?ins?\s*(?:is|are|was|were|:|=)"
    r"|\bsign[\s-]?in\s+(?:info|details|creds|credentials|code|pin|key|token)\b"
    r"|\b(?:user(?:name)?|login)\s*(?:/|&|\band\b)\s*(?:pass(?:word|code)?|pwd|pw)\b"
    r"|\brecovery[\s_-]?(?:codes?|keys?|phrases?)\b"
    r"|\bbackup[\s_-]?codes?\b"
    r"|\b(?:alarm|door|gate|entry|garage|keypad|lock|unlock|vault|access|verification|one[\s-]?time|otp|lockbox|keybox|locker|intercom|buzzer|mailbox)[\s_-]?codes?\b"
    r"|\bcodes?\s+(?:to|for)\s+(?:(?:the|my|our|your|this|that)\s+)?(?:[\w-]+\s+){0,4}(?:is|are|was|were|:|=)"
    r"|\bcodes?\s+(?:to|for)\s+(?:(?:the|my|our|your|this|that)\s+)?(?:[\w-]+\s+){0,1}(?:alarm|door|gate|entry|garage|keypad|lock|unlock|vault|safe|house|home|apartment|apt|building|office|room|lobby|elevator|locker|lockbox|keybox|intercom|buzzer|mailbox|padlock|shed|storage|closet|cabinet)\b"
    r"|\b(?:my|our|the|home|office|hotel|wall)\s+safe[\s_-]?codes?\b"
    r"|\bsafe[\s_-]?codes?\s*(?:is|are|was|were|:|=|\d)"
    r"|\b(?:safes?|vaults?|locks?|lockers?|luggage|suitcases?|padlocks?|bikes?(?:\s+locks?)?|gym|doors?|gates?|garage|box(?:es)?|lockbox(?:es)?|keybox(?:es)?|briefcases?|sheds?|storage|cabinets?|master\s*locks?|chains?|codes?|pins?)\s+(?:[\w-]+\s+){0,1}(?:combos?|combinations?)\b"
    r"|\b(?:combos?|combinations?)\s+(?:to|for|on|of)\s+(?:(?:the|my|our|your|this|that)\s+)?(?:[\w-]+\s+){0,2}(?:safes?|vaults?|locks?|lockers?|luggage|suitcases?|padlocks?|bikes?|gym|doors?|gates?|garage|box(?:es)?|lockbox(?:es)?|keybox(?:es)?|briefcases?|sheds?|storage|cabinets?|master\s*locks?|chains?|codes?|pins?)\b"
    r"|\b(?:combos?|combinations?)\s*(?:(?:to|for|on|of)\s+(?:(?:the|my|our|your|this|that)\s+)?(?:[\w-]+\s+){0,3})?(?:(?:is|are|was|were)\s*[:=]?\s*|[:=]\s*|\s+)\d"
    r"|\bseed[\s_-]?phrases?\b"
    r"|\bmnemonic[\s_-]?phrases?\b"
    r"|\b(?:totp|2fa|mfa)[\s_-]?(?:codes?|secrets?|keys?|tokens?)?\b"
    r"|\bpin\s*(?:numbers?|codes?|#)\b"
    r"|\bpins?\s*(?:is|are|was|were|:|=|\d)"
    r"|\b(?:my|our|the|atm|card|debit|credit|bank|phone|unlock|login|security|door|gate|safe|vault|voicemail|sim)\s+(?:[\w-]+\s+){0,2}pins?\b"
    r"|\bbearer\s+\S"
    r"|\bbasic\s+[A-Za-z0-9+/=]{12,}"
    r"|\b(?:ssn|ssns|social\s+security(?:\s+numbers?)?)\b"
    r"|\b(?:credit|debit)\s+cards?(?:\s+numbers?)?\b"
    r"|\b(?:cvv2?|cvc|security\s+codes?)\b"
    r"|\b(?:bank\s+)?(?:routing|account)\s+numbers?\b"
    r")",
    re.IGNORECASE,
)

_SECRET_TOKEN_SHAPE_RE: re.Pattern[str] = re.compile(
    r"(?:"
    r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{8,}"
    r"|\b[pr]k_(?:live|test)_[A-Za-z0-9]{8,}"
    r"|\bwhsec_[A-Za-z0-9]{12,}"
    r"|\bAIza[0-9A-Za-z_-]{16,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{16,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{16,}"
    r"|\bglpat-[A-Za-z0-9_-]{16,}"
    r"|\bnpm_[A-Za-z0-9]{16,}"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}"
    r"|\bAQ\.Ab[0-9A-Za-z_-]{20,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|-----BEGIN\s+[A-Z0-9 ]*PRIVATE\s+KEY-----"
    r"|\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp|mssql)://[^\s:@]+:[^\s@]+@"
    r"|\b\d{3}-\d{2}-\d{4}\b"
    r"|\b(?:\d{4}[-\s]?){3}\d{4}\b"
    r")"
)

# Pasted email, forwarded message, and attributed quote guards.
_EMAIL_HEADER_LINE_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:From|To|Cc|Bcc|Subject|Date|Sent|Reply-To)\s*:\s*\S",
    re.IGNORECASE,
)

_EMAIL_FORWARD_MARKER_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:-{3,}\s*(?:Original\s+Message|Forwarded\s+message)\s*-{3,}|On\s+.+\bwrote\s*:)\s*$",
    re.IGNORECASE,
)

_EMAIL_SALUTATION_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:Hi|Hey|Hello|Dear|Good\s+(?:morning|afternoon|evening))\s+[A-Za-z][A-Za-z'\- ]{0,30},\s*$",
    re.IGNORECASE,
)

_EMAIL_SIGNOFF_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:Best|Best\s+regards|Warm\s+regards|Kind\s+regards|Regards|Sincerely|Cheers|Thanks|Thank\s+you|Sent\s+from\s+my\s+\w+)[\s,!.]*$",
    re.IGNORECASE,
)

_PASTED_EMAIL_INTRO_RE: re.Pattern[str] = re.compile(
    r"\b(?:summarize|reply\s+to|respond\s+to|draft\s+a\s+reply(?:\s+to)?|review|read|parse|check|answer|translate|rewrite)\s+(?:this|the|an?|my)\s+(?:email|message|note|letter|thread|dm)\b"
    r"|\bhere(?:'s|\s+is)\s+(?:the|an?|this)\s+(?:email|message|forwarded\s+message)\b",
    re.IGNORECASE,
)

_ATTRIBUTED_QUOTED_SPAN_RE: re.Pattern[str] = re.compile(
    r"(\b(?:says?|said|wrote|written|reads?|prints?|logs?|returned?|shows?|contains?|email|message|text)\s*[:\-]?\s*)(?:\"[^\"\n]{1,400}\"|\u201c[^\u201d\n]{1,400}\u201d)",
    re.IGNORECASE,
)

_EXPLICIT_CALL_ME_PREFIX_RE: re.Pattern[str] = re.compile(
    r"^(?:please\s+|you\s+can\s+|feel\s+free\s+to\s+)call\s+me\b",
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


def _contains_secret(text: str) -> bool:
    """Return True if *text* contains secret keywords or credential token shapes."""
    if not text:
        return False
    return bool(_SECRET_KEYWORD_RE.search(text) or _SECRET_TOKEN_SHAPE_RE.search(text))


def _is_pasted_email_message(text: str) -> bool:
    """Return True if *text* looks like a pasted email or forwarded third-party message."""
    lines = text.splitlines()
    if len(lines) < 2:
        return False
    has_salutation = False
    has_signoff = False
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if _EMAIL_HEADER_LINE_RE.match(line) or _EMAIL_FORWARD_MARKER_RE.match(line):
            return True
        if _EMAIL_SALUTATION_RE.match(line):
            has_salutation = True
        if _EMAIL_SIGNOFF_RE.match(line):
            has_signoff = True
    if has_salutation and has_signoff:
        return True
    first_non_empty = next((ln.strip() for ln in lines if ln.strip()), "")
    if first_non_empty and _PASTED_EMAIL_INTRO_RE.search(first_non_empty):
        return True
    return False


def _split_segments(text: str) -> list[str]:
    """Split prose into sentence-level segments while preserving trailing '?'."""
    cleaned = _strip_fenced_code(text)
    cleaned = _ATTRIBUTED_QUOTED_SPAN_RE.sub(r"\1", cleaned)
    segments: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(">"):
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
    """Return True if *segment* is a secret, question, code/log snippet, quote, or noise."""
    raw = segment.strip()
    if not raw or len(raw) < 3:
        return True
    if _contains_secret(raw):
        return True
    max_len = _MAX_EXPLICIT_LEN if explicit else _MAX_IMPLICIT_LEN
    if len(raw) > max_len:
        return True
    if raw.endswith("?") or raw.rstrip("\"'").endswith("?"):
        return True
    if _QUOTED_ATTRIBUTION_RE.search(raw):
        return True
    if raw.endswith(("\"", "\u201d")) and raw.count("\"") % 2 == 1:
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


def _match_single_segment(segment: str, *, is_standalone: bool = False) -> Optional[str]:
    """Try matching one sentence or clause into a cleaned plain-English memory."""
    if _starts_with_forget_phrase(segment):
        return None
    if _is_rejected_segment(segment, explicit=True):
        return None

    body_no_punct = re.sub(r"[.!]+$", "", segment.strip()).strip()
    explicit_call_me = bool(_EXPLICIT_CALL_ME_PREFIX_RE.match(body_no_punct))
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
        if _contains_secret(captured):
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
        if _contains_secret(captured):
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
            if _UI_OR_APP_INSTRUCTION_RE.search(captured):
                return None
            if _SHOWING_SPECIFIC_THING_RE.match(normalized) and not _CHAT_STYLE_SCOPE_RE.search(normalized):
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
                if not (is_standalone or explicit_call_me):
                    return None
                words = [w.lower() for w in captured.split()]
                if any(w in _CALL_ME_NON_NAMES for w in words):
                    return None
            return _clean_extracted_bullet(normalized)

    return None


# -- public API --------------------------------------------------------------


def _clean_forget_capture(raw_capture: str, kind: str) -> str:
    """Clean captured forget target, stripping trailing 'from ... memory' clauses."""
    text = raw_capture
    if kind == "forget_explicit":
        text = _TRAILING_FROM_MEMORY_RE.sub("", text)
    return _clean_extracted_bullet(text)


def _is_non_memory_dedicated_forget(raw_text: str, extracted: str) -> bool:
    """Return True when a bare 'forget X' / 'never mind X' looks like a UI or code task pivot."""
    if _EPHEMERAL_RE.search(raw_text) or _CODE_OR_LOG_RE.search(raw_text):
        return True
    if _FORGET_TASK_PIVOT_RE.search(raw_text):
        return True
    target = _LEADING_FORGET_ABOUT_RE.sub("", extracted).strip()
    if not target or _PRONOUN_ONLY_RE.match(target):
        return True
    if _NON_MEMORY_UI_OR_CODE_TARGET_RE.match(target) and not _MEMORY_META_WORD_RE.search(target):
        return True
    return False


def match_forget_trigger(text: str) -> Optional[str]:
    """Return extracted forget text if *text* is a forget-trigger phrase.

    Returns None when the message is not a forget trigger.
    Bare "forget X" and "never mind X" only match short, single-sentence
    dedicated messages that are not UI/code task pivots. Multi-sentence
    mid-message scanning is restricted strictly to explicit personal memory
    commands ("stop remembering ...", "don't remember ...", "remove/delete ...
    from your/my/saved/chat memory", or "forget that I / my preference ...").
    """
    if not text or not text.strip():
        return None

    stripped = _strip_fenced_code(text).strip()
    if not stripped or stripped.endswith("?"):
        return None

    segments = _split_segments(text)
    is_dedicated_short = (
        "\n" not in stripped
        and len(segments) == 1
        and len(stripped) <= _MAX_DEDICATED_FORGET_LEN
        and len(stripped.split()) <= _MAX_DEDICATED_FORGET_WORDS
    )

    # 1. Check full normalized message first.
    normalized = _strip_conversational_prefixes(stripped)
    for excl in _FORGET_EXCLUSION_PATTERNS:
        if excl.match(normalized):
            return None

    for pattern, kind in _FORGET_PATTERNS:
        if kind in _DEDICATED_ONLY_FORGET_KINDS and not is_dedicated_short:
            continue
        m = pattern.match(normalized)
        if m:
            extracted = _clean_forget_capture(m.group(1), kind)
            if not extracted:
                continue
            if kind in _DEDICATED_ONLY_FORGET_KINDS and _is_non_memory_dedicated_forget(stripped, extracted):
                continue
            return extracted

    # 2. Scan individual sentences ONLY for explicit memory-targeted forget phrases.
    for segment in segments:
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
                extracted = _clean_forget_capture(m.group(1), kind)
                if extracted:
                    return extracted

    return None


def extract_memories(text: str) -> list[tuple[str, str]]:
    """Extract up to 3 durable (section, bullet_text) pairs from *text*.

    Scans every sentence (and coordinated clauses after ", and / , also / , btw")
    while ignoring fenced code blocks, pasted emails, blockquotes, questions,
    stack traces, file paths, secrets/credentials, and ephemeral instructions.
    """
    if not text or not text.strip():
        return []

    stripped = _strip_fenced_code(text).strip()
    if not stripped or _is_pasted_email_message(stripped):
        return []

    segments = _split_segments(text)
    is_standalone_message = "\n" not in stripped and len(segments) == 1

    results: list[tuple[str, str]] = []
    for segment in segments:
        candidate = _match_single_segment(segment, is_standalone=is_standalone_message)
        if candidate is None:
            # Check trailing clauses like "Fix the button padding, and make sure you always..."
            clauses = _CLAUSE_SPLIT_RE.split(segment)
            if len(clauses) > 1:
                for clause in clauses[1:]:
                    candidate = _match_single_segment(clause, is_standalone=False)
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


async def handle(text: str, websocket, *, allow_forget: bool = True) -> bool:  # type: ignore[type-arg]
    """Attempt a memory forget or automatic memory write for *text*.

    Forget path: checked first (unless ``allow_forget=False``). If *text* is a
    forget phrase, calls ``store.remove_bullet`` and emits one of:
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
    forget_text = match_forget_trigger(text) if allow_forget else None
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
