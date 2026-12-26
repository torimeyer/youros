"""patterns.py: REST endpoints for the pattern watcher v2 review panel.

Exposes:
  GET  /api/patterns/clusters             list observation clusters for the panel
  POST /api/patterns/clusters/{id}/tier   promote or dismiss a cluster tier

Clusters are derived from ~/myos/observations/ markdown files. Observations are
grouped by (kind, topic_key) so distinct recurring topics form separate clusters
while identical or closely related observations cluster together.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services.pattern_watcher import promote_tier, store_tier, load_tiers
from services.youros_paths import youros_home

_log = logging.getLogger(__name__)
router = APIRouter(tags=["patterns"])

_DEFAULT_LEGACY_OBS_DIR = Path.home() / "myos" / "observations"
_OBS_DIR = _DEFAULT_LEGACY_OBS_DIR


def _resolve_obs_dir() -> Path:
    """Resolve observation directory dynamically, isolating YOUROS_HOME while honoring test overrides."""
    if _OBS_DIR != _DEFAULT_LEGACY_OBS_DIR:
        return _OBS_DIR
    candidate = youros_home() / "observations"
    if os.environ.get("YOUROS_HOME") or candidate.exists():
        return candidate
    return _DEFAULT_LEGACY_OBS_DIR

# ---------------------------------------------------------------------------
# Parsing and topic-clustering helpers
# ---------------------------------------------------------------------------

_BULLET_RE = re.compile(
    r"^- (?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\s+"
    r"(?P<kind>\w+:\w+)(?P<rest>.*)"
)

_TOKEN_ATTR_RE = re.compile(r'token="([^"]+)"')
_TOPIC_ATTR_RE = re.compile(r'topic="([^"]+)"')
_PHRASE_ATTR_RE = re.compile(r'phrase="([^"]+)"')

_TOPIC_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "up", "about", "into", "through", "during",
    "is", "are", "was", "were", "be", "been", "being", "have", "has", "had",
    "do", "does", "did", "will", "would", "could", "should", "may", "might",
    "shall", "can", "need", "used", "it", "its", "me", "my", "we", "our",
    "you", "your", "he", "she", "they", "them", "their", "this", "that",
    "these", "those", "what", "which", "who", "how", "when", "where", "why",
    "all", "each", "every", "both", "few", "more", "most", "other", "some",
    "such", "no", "nor", "not", "only", "own", "same", "so", "than", "too",
    "very", "just", "also", "well", "now", "then", "here", "there", "yes",
    "ok", "okay", "please", "let", "like", "get", "got", "go", "going",
    "come", "see", "make", "know", "think", "want", "look", "use", "find",
    "give", "tell", "keep", "keeps", "say", "said", "put", "run", "work",
    "fix", "add", "new", "old", "good", "bad", "big", "small", "any", "out",
    "if", "as", "am", "ll", "re", "ve", "don", "doesn", "didn", "can",
    "won", "isn", "aren",
    # Observation boilerplate words
    "reason", "later", "defer", "deferred", "another", "time", "day",
    "skip", "park", "hold", "off", "task", "tasks", "again", "always",
    "having", "blocked", "blocking", "failing", "failed", "fail", "stuck",
    "still", "before", "after", "first", "over", "priority", "low",
    "workflow", "blocker", "issue", "problem", "error", "bug", "step",
    "steps", "thing", "stuff", "repeated", "recurring",
})


def _parse_bullets(path: Path) -> list[dict]:
    if not path.exists():
        return []
    bullets = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _BULLET_RE.match(line.strip())
        if m:
            bullets.append({
                "ts": m.group("ts"),
                "kind": m.group("kind"),
                "rest": m.group("rest").strip(),
            })
    return bullets


def _extract_exact_topic(kind: str, rest: str) -> Optional[str]:
    """Return an atomic topic key when the kind identifies an exact token."""
    if kind == "vocab:new":
        tok = _TOKEN_ATTR_RE.search(rest)
        if tok:
            return tok.group(1).strip().lower()
    return None


def _extract_topic_tokens(rest: str) -> frozenset[str]:
    """Extract normalized content tokens from an observation bullet body."""
    topic_match = _TOPIC_ATTR_RE.search(rest)
    if topic_match:
        source_text = topic_match.group(1)
    else:
        phrase_match = _PHRASE_ATTR_RE.search(rest)
        if phrase_match:
            source_text = phrase_match.group(1)
        else:
            # Drop speaker attribution ("reason=<name> said ...") so whoever
            # deferred the task never becomes a shared clustering token.
            source_text = re.sub(r"\breason=[\"']?\w+\s+said\b", " ", rest)
            source_text = re.sub(r"\breason=", " ", source_text)

    tokens = {
        tok
        for tok in re.findall(r"[a-zA-Z0-9]+", source_text.lower())
        if len(tok) >= 2 and tok not in _TOPIC_STOPWORDS
    }
    return frozenset(tokens)


def _cluster_by_topic(bullets: list[dict]) -> list[tuple[str, list[dict]]]:
    """Group bullets of the same kind into (topic_key, bullets) clusters.

    - Exact-key kinds (like vocab:new token="...") cluster strictly by token.
    - Free-text or topic-tagged bullets cluster by shared content tokens so
      distinct subjects stay separate while similar observations merge.
    """
    exact_groups: dict[str, list[dict]] = defaultdict(list)
    free_items: list[tuple[dict, frozenset[str]]] = []
    general_items: list[dict] = []

    for b in bullets:
        exact = _extract_exact_topic(b["kind"], b["rest"])
        if exact is not None:
            exact_groups[exact].append(b)
            continue
        tokens = _extract_topic_tokens(b["rest"])
        if not tokens:
            general_items.append(b)
        else:
            free_items.append((b, tokens))

    result: list[tuple[str, list[dict]]] = []
    for key, items in exact_groups.items():
        result.append((key, items))

    if general_items:
        result.append(("general", general_items))

    if free_items:
        n = len(free_items)
        parent = list(range(n))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        token_owner: dict[str, int] = {}
        for idx, (_, tokens) in enumerate(free_items):
            for tok in tokens:
                if tok in token_owner:
                    union(idx, token_owner[tok])
                else:
                    token_owner[tok] = idx

        components: dict[int, list[tuple[dict, frozenset[str]]]] = defaultdict(list)
        for idx, item in enumerate(free_items):
            components[find(idx)].append(item)

        for comp in components.values():
            freq: Counter[str] = Counter()
            comp_bullets: list[dict] = []
            for b, tokens in comp:
                comp_bullets.append(b)
                for tok in tokens:
                    freq[tok] += 1
            top_tokens = [
                tok for tok, _ in sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            ]
            topic_key = "-".join(top_tokens) if top_tokens else "general"
            result.append((topic_key, comp_bullets))

    return result


def _cluster_id(kind: str, topic_key: str) -> str:
    key = f"{kind}:{topic_key[:80]}"
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def _human_label(kind: str, sample_rest: str, topic_key: str = "") -> str:
    if kind == "task:defer":
        return "You frequently defer tasks"
    if kind == "vocab:new":
        tok = _TOKEN_ATTR_RE.search(sample_rest)
        if tok:
            return f'You use the term "{tok.group(1)}"'
        return "New vocabulary term used"
    if kind == "workflow:repeat":
        topic_m = _TOPIC_ATTR_RE.search(sample_rest)
        if topic_m:
            readable = topic_m.group(1).replace("-", " ").strip()
            return f"Repeated workflow: {readable}"
        phrase_m = _PHRASE_ATTR_RE.search(sample_rest)
        if phrase_m:
            return f"Repeated workflow: {phrase_m.group(1)[:60]}"
        if topic_key and topic_key != "general":
            return f"Repeated workflow: {topic_key.replace('-', ' ')}"
        return "Repeated workflow detected"
    if kind == "blocker:recurring":
        topic_m = _TOPIC_ATTR_RE.search(sample_rest)
        if topic_m:
            readable = topic_m.group(1).replace("-", " ").strip()
            return f"Recurring blocker: {readable}"
        phrase_m = _PHRASE_ATTR_RE.search(sample_rest)
        if phrase_m:
            return f"Recurring blocker: {phrase_m.group(1)[:60]}"
        if topic_key and topic_key != "general":
            return f"Recurring blocker: {topic_key.replace('-', ' ')}"
        return "Recurring blocker detected"
    return f"Pattern: {kind}"


def _time_ago(iso: str) -> str:
    try:
        dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        secs = (datetime.now(tz=timezone.utc) - dt).total_seconds()
        if secs < 60:
            return "just now"
        if secs < 3600:
            return f"{int(secs / 60)}m ago"
        if secs < 86400:
            return f"{int(secs / 3600)}h ago"
        return f"{int(secs / 86400)}d ago"
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/patterns/clusters")
async def get_clusters():
    """Return observation clusters for the review panel."""
    obs_dir = _resolve_obs_dir()
    if not obs_dir.exists():
        return {"clusters": []}
    all_bullets: list[dict] = []
    for md in obs_dir.glob("*.md"):
        all_bullets.extend(_parse_bullets(md))

    if not all_bullets:
        return {"clusters": []}

    by_kind: dict[str, list[dict]] = defaultdict(list)
    for b in all_bullets:
        by_kind[b["kind"]].append(b)

    clusters = []
    for kind, kind_bullets in by_kind.items():
        for topic_key, bullets in _cluster_by_topic(kind_bullets):
            bullets_sorted = sorted(bullets, key=lambda x: x["ts"])
            rep = bullets_sorted[-1]["rest"]
            cid = _cluster_id(kind, topic_key)
            clusters.append({
                "id": cid,
                "kind": kind,
                "topic": topic_key,
                "label": _human_label(kind, rep, topic_key),
                "count": len(bullets),
                "last_seen": _time_ago(bullets_sorted[-1]["ts"]),
                "tier": 1,
            })

    # Merge stored tier decisions so confirmed clusters show the correct tier
    tiers_on_disk = load_tiers()
    for c in clusters:
        cid = c["id"]
        if cid in tiers_on_disk:
            c["tier"] = tiers_on_disk[cid].get("tier", 1)

    clusters.sort(key=lambda c: (-c["count"], c["kind"], c["topic"]))
    return {"clusters": clusters}


class TierRequest(BaseModel):
    tier: int
    action: Optional[str] = None


@router.post("/patterns/clusters/{cluster_id}/tier")
async def set_cluster_tier(cluster_id: str, body: TierRequest):
    """Promote or dismiss a cluster tier (Confirm=2, Approve silent=3, Dismiss=0)."""
    tier = body.tier
    if tier not in (0, 2, 3):
        raise HTTPException(
            status_code=400,
            detail="tier must be 0 (dismiss), 2 (confirm), or 3 (approve silent)",
        )

    # Resolve label + kind from the current cluster list (for hint generation)
    label = ""
    kind = ""
    if tier != 0:
        try:
            cluster_data = await get_clusters()
            for c in cluster_data.get("clusters", []):
                if c["id"] == cluster_id:
                    label = c.get("label", "")
                    kind = c.get("kind", "")
                    break
        except Exception:
            pass

    # Persist tier locally so get_clusters and read_context_for_turn reflect it.
    # Raises -> 500 on failure so the UI can show an error (never silently corrupt).
    try:
        store_tier(cluster_id, tier, label=label, kind=kind)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to save tier decision: {exc}",
        )

    # Also write to ostk decide (best-effort)
    success = promote_tier(cluster_id, tier)
    if not success:
        _log.warning("patterns: tier promotion failed cluster=%s tier=%d", cluster_id, tier)

    return {"ok": True, "cluster_id": cluster_id, "tier": tier}
