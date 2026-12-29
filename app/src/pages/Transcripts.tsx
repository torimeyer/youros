import { demoStorageGuard } from "../lib/demoMode";
import { useState, useEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import PageShell from "../components/PageShell";
import Icon from "../components/Icon";
import TimeFilter from "../components/TimeFilter";
import { api } from "../lib/api";
import SharePopover from "../components/SharePopover";
import { renderMarkdown } from "../lib/markdown";
import {
  PageHeader,
  PageExplainer,
  Button,
  EmptyState,
  LoadingState,
  ErrorBanner,
} from "../components/ui";
import { TEAM_MODE_VISIBLE, useAppStore } from "../stores/app";
import { formatDate, formatRelative } from "../lib/time";
import { isOsPathLike, pathBasename } from "../lib/platform";

interface MessageCounts {
  user: number;
  assistant: number;
  tool_calls: number;
}

interface TranscriptSummary {
  session_id: string;
  name: string;
  friendly_title?: string;
  friendly_preview?: string;
  repo?: string;
  project: string;
  cwd: string;
  started_at: string;
  started_at_iso?: string;
  kind: string;
  entrypoint: string;
  first_message: string;
  message_counts: MessageCounts;
  file_size_bytes: number;
}

interface TranscriptMessage {
  role: "user" | "assistant";
  text: string;
  tool_uses?: string[];
  timestamp: string;
}

interface TranscriptDetail {
  session_id: string;
  name: string;
  cwd: string;
  started_at: string;
  kind: string;
  total_messages: number;
  messages: TranscriptMessage[];
}

const LEADING_XML_WRAPPER_RE =
  /^\s*<(system|system-reminder|command-message|command-name|command-args|local-command-[a-z-]+|task-notification|context)\b[^>]*>[\s\S]*?<\/\1>\s*/i;
const LEADING_XML_ORPHAN_RE =
  /^\s*<\/?(system|system-reminder|command-message|command-name|command-args|local-command-[a-z-]+|task-notification|context)\b[^>]*>\s*/i;
const LEADING_BRACKET_TAG_RE = /^\s*\[(?:MAILBOX|SYSTEM|SYSTEM_MESSAGE|AUTO)\]\s*/i;
const LEADING_LOCKS_RE = /^\s*locks\s*:\s*\[[^\]]*\]\s*/i;
const LEADING_LOCKS_TRUNCATED_RE = /^\s*locks\s*:\s*\[[^\]]*$/i;
const LEADING_REPO_LINE_RE = /^\s*repo\s*:\s*([^\n]+?)\s*\n+/i;
const LEADING_REPO_PATH_RE = /^\s*repo\s*:\s*((?:~[\\/]|\/|\.[\\/]|[A-Za-z]:[\\/]|\\\\)[^\s,;]+)(?:\s*[-:|.]\s*|\s+)/i;
const LEADING_REPO_SEP_RE = /^\s*repo\s*:\s*([^\n]{1,60}?)\s*(?:-\s+|\|\s+|:\s+|\.\s+)/i;
const LEADING_REPO_TOKEN_RE = /^\s*repo\s*:\s*([A-Za-z0-9._-]+)\s+(?=\S)/i;
const LEADING_REPO_ONLY_RE = /^\s*repo\s*:\s*(.+?)\s*$/i;

function normalizeRepoLabel(rawRepo: string): string {
  const cleaned = rawRepo.trim().replace(/^["']|["']$/g, "");
  if (!cleaned) return "";
  if (isOsPathLike(cleaned)) {
    return pathBasename(cleaned) || cleaned;
  }
  return cleaned;
}

function stripOrchestrationPrefixes(raw: string): { text: string; repo?: string } {
  let current = raw.trimStart();
  let repo: string | undefined;

  while (current) {
    let changed = false;

    const xmlMatch = current.match(LEADING_XML_WRAPPER_RE);
    if (xmlMatch) {
      current = current.slice(xmlMatch[0].length);
      changed = true;
      continue;
    }

    const orphanMatch = current.match(LEADING_XML_ORPHAN_RE);
    if (orphanMatch) {
      current = current.slice(orphanMatch[0].length);
      changed = true;
      continue;
    }

    const bracketMatch = current.match(LEADING_BRACKET_TAG_RE);
    if (bracketMatch) {
      current = current.slice(bracketMatch[0].length);
      changed = true;
      continue;
    }

    const locksMatch = current.match(LEADING_LOCKS_RE);
    if (locksMatch) {
      current = current.slice(locksMatch[0].length);
      changed = true;
      continue;
    }

    if (LEADING_LOCKS_TRUNCATED_RE.test(current)) {
      current = "";
      changed = true;
      continue;
    }

    for (const repoRe of [
      LEADING_REPO_LINE_RE,
      LEADING_REPO_PATH_RE,
      LEADING_REPO_SEP_RE,
      LEADING_REPO_TOKEN_RE,
      LEADING_REPO_ONLY_RE,
    ]) {
      const repoMatch = current.match(repoRe);
      if (repoMatch) {
        const label = normalizeRepoLabel(repoMatch[1]);
        if (label && !repo) repo = label;
        current = current.slice(repoMatch[0].length);
        changed = true;
        break;
      }
    }

    if (!changed) break;
  }

  return { text: current.trim(), repo };
}

function collapseSpaces(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

function trimAtWordBoundary(text: string, maxLen: number): { head: string; tail: string } {
  const collapsed = collapseSpaces(text);
  if (collapsed.length <= maxLen) {
    return { head: collapsed, tail: "" };
  }
  const cut = collapsed.lastIndexOf(" ", maxLen);
  if (cut >= Math.max(1, Math.floor(maxLen / 3))) {
    return {
      head: collapsed.slice(0, cut).replace(/[ ,;:-]+$/, ""),
      tail: collapsed.slice(cut).trim(),
    };
  }
  return {
    head: collapsed.slice(0, maxLen),
    tail: collapsed.slice(maxLen).trim(),
  };
}

function findSentenceEnd(text: string, maxLen: number, minLen = 15): number | null {
  const re = /[.!?](?:\s+|$)/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(text)) !== null) {
    const end = match.index + 1;
    if (end >= minLen && end <= maxLen && match.index + match[0].length < text.length) {
      return end;
    }
  }
  return null;
}

function splitTitleAndPreview(cleanedText: string, maxTitleLen = 80, maxPreviewLen = 180): {
  title: string;
  preview: string;
} {
  const lines = cleanedText
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length === 0) return { title: "", preview: "" };

  const firstLine = collapseSpaces(lines[0]);
  const rest = lines.length > 1 ? collapseSpaces(lines.slice(1).join(" ")) : "";

  if (firstLine.length <= maxTitleLen) {
    const sentenceEnd = findSentenceEnd(firstLine, maxTitleLen);
    if (!rest && sentenceEnd !== null) {
      const title = firstLine.slice(0, sentenceEnd).trim();
      const tail = firstLine.slice(sentenceEnd).trim();
      return { title, preview: trimAtWordBoundary(tail, maxPreviewLen).head };
    }
    return {
      title: firstLine,
      preview: rest ? trimAtWordBoundary(rest, maxPreviewLen).head : "",
    };
  }

  const sentenceEnd = findSentenceEnd(firstLine, maxTitleLen);
  if (sentenceEnd !== null) {
    const title = firstLine.slice(0, sentenceEnd).trim();
    const tail = collapseSpaces(`${firstLine.slice(sentenceEnd).trim()} ${rest}`);
    return { title, preview: tail ? trimAtWordBoundary(tail, maxPreviewLen).head : "" };
  }

  const { head, tail: overflow } = trimAtWordBoundary(firstLine, maxTitleLen);
  const tail = collapseSpaces(`${overflow} ${rest}`);
  return { title: head, preview: tail ? trimAtWordBoundary(tail, maxPreviewLen).head : "" };
}

function dedupePreview(title: string, preview: string): string {
  if (!preview) return "";
  const cleanTitle = title.trim();
  const cleanPreview = preview.trim();
  if (!cleanTitle) return cleanPreview;

  const lowerTitle = cleanTitle.toLowerCase();
  const lowerTitleNoDot = lowerTitle.replace(/\.+$/, "");
  const lowerPreview = cleanPreview.toLowerCase();

  if (lowerPreview === lowerTitle || lowerPreview === lowerTitleNoDot) {
    return "";
  }
  if (lowerPreview.startsWith(lowerTitle)) {
    return cleanPreview.slice(cleanTitle.length).replace(/^[ .,:;-]+/, "");
  }
  if (lowerPreview.startsWith(lowerTitleNoDot)) {
    return cleanPreview.slice(lowerTitleNoDot.length).replace(/^[ .,:;-]+/, "");
  }
  return cleanPreview;
}

export function formatFriendlyTranscript(
  item: Partial<Pick<TranscriptSummary, "name" | "first_message" | "friendly_title" | "friendly_preview" | "repo">>
): { title: string; preview: string; repo?: string } {
  const rawTitle = item.friendly_title || item.name || "";
  const rawPreview = item.friendly_preview !== undefined ? item.friendly_preview : item.first_message || "";

  const strippedTitle = stripOrchestrationPrefixes(rawTitle);
  const strippedPreview = stripOrchestrationPrefixes(rawPreview);
  const repo = item.repo || strippedPreview.repo || strippedTitle.repo;

  // When the stored title was truncated inside a Locks/Repo header or is a raw
  // prefix of the full first message, derive both title and preview cleanly from
  // the fuller cleaned message so nothing cuts mid-word or repeats.
  if (!strippedTitle.text && strippedPreview.text) {
    const split = splitTitleAndPreview(strippedPreview.text);
    return {
      title: split.title,
      preview: dedupePreview(split.title, split.preview),
      repo,
    };
  }

  if (strippedTitle.text && strippedPreview.text) {
    const titleCollapsed = collapseSpaces(strippedTitle.text).toLowerCase().replace(/\.+$/, "");
    const previewCollapsed = collapseSpaces(strippedPreview.text).toLowerCase();
    if (titleCollapsed && previewCollapsed.startsWith(titleCollapsed)) {
      const split = splitTitleAndPreview(strippedPreview.text);
      return {
        title: split.title,
        preview: dedupePreview(split.title, split.preview),
        repo,
      };
    }
  }

  if (strippedTitle.text) {
    const title = trimAtWordBoundary(strippedTitle.text, 80).head;
    const previewCandidate = strippedPreview.text
      ? trimAtWordBoundary(strippedPreview.text, 180).head
      : "";
    return {
      title,
      preview: dedupePreview(title, previewCandidate),
      repo,
    };
  }

  const fallback = trimAtWordBoundary(rawTitle || rawPreview || "Untitled session", 80).head;
  return { title: fallback, preview: "", repo };
}

function parseTranscriptTimestamp(startedAt?: string, startedAtIso?: string): Date | null {
  const candidates = [startedAtIso, startedAt].filter((v): v is string => Boolean(v && v.trim()));
  for (const raw of candidates) {
    const trimmed = raw.trim();
    // Backend started_at strings use UTC "YYYY-MM-DD HH:MM" without a timezone suffix.
    const isoCandidate = /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(:\d{2})?$/.test(trimmed)
      ? `${trimmed.replace(/\s+/, "T")}${trimmed.length === 16 ? ":00" : ""}Z`
      : trimmed;
    const parsed = new Date(isoCandidate);
    if (!Number.isNaN(parsed.getTime())) {
      return parsed;
    }
  }
  return null;
}

export function formatTranscriptDate(startedAt?: string, startedAtIso?: string): string {
  const parsed = parseTranscriptTimestamp(startedAt, startedAtIso);
  if (!parsed) return startedAt || "";

  const diffMs = Date.now() - parsed.getTime();
  if (diffMs < 0) return formatDate(parsed);

  const mins = Math.floor(diffMs / 60000);
  if (mins < 1) return "Just now";

  const hours = Math.floor(mins / 60);
  if (hours < 24) return formatRelative(parsed);

  const days = Math.floor(hours / 24);
  if (days === 1) return "Yesterday";

  return formatDate(parsed);
}

type DateRange = 'today' | 'week' | 'month' | 'all';

interface TranscriptListResponse {
  transcripts: TranscriptSummary[];
  total: number;
}

export default function Transcripts({ embedded }: { embedded?: boolean }) {
  const instanceName = useAppStore((s) => s.instanceName);
  const instanceMode = useAppStore((s) => s.instanceMode);
  const [searchParams] = useSearchParams();
  const [transcripts, setTranscripts] = useState<TranscriptSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  // If a session query param is present (e.g. from the Tasks page
  // "View transcript" button), pre-select it so the viewer opens
  // directly on that transcript.
  const [selectedId, setSelectedId] = useState<string | null>(() => {
    const sid = searchParams.get("session");
    return sid && sid.trim() ? sid : null;
  });
  const [detail, setDetail] = useState<TranscriptDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [showTranscriptShare, setShowTranscriptShare] = useState(false);

  // Search and filter state
  const [searchQuery, setSearchQuery] = useState("");
  const [dateRange, setDateRange] = useState<DateRange>(() => {
    const saved = demoStorageGuard.readLocalStorage("myos_transcripts_period") as DateRange | null;
    return saved === "today" || saved === "week" || saved === "month" || saved === "all" ? saved : "all";
  });
  const [kindFilter, setKindFilter] = useState<string>("all");
  const [searchInput, setSearchInput] = useState("");
  const [resultCount, setResultCount] = useState(0);

  // Track all known kinds (from the initial unfiltered load) so the dropdown
  // stays populated even when filters are active.
  const [allKnownKinds, setAllKnownKinds] = useState<string[]>([]);
  const listReqSeqRef = useRef(0);
  const detailReqSeqRef = useRef(0);

  const fetchTranscripts = async (search?: string, range?: DateRange, kind?: string) => {
    const seq = ++listReqSeqRef.current;
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if (search) params.set("search", search);
      if (range && range !== "all") params.set("date_range", range);
      if (kind && kind !== "all") params.set("kind", kind);
      const query = params.toString();
      const url = `/transcripts${query ? `?${query}` : ""}`;
      const data = await api.get<TranscriptListResponse>(url);
      if (seq !== listReqSeqRef.current) return;
      const items = data.transcripts || [];
      setTranscripts(items);
      setResultCount(data.total ?? items.length);

      // On unfiltered fetches, update the known kinds list
      if (!search && (!range || range === "all") && (!kind || kind === "all")) {
        const kinds = Array.from(new Set(items.map((t) => t.kind).filter(Boolean)));
        setAllKnownKinds(kinds);
      }
    } catch {
      if (seq !== listReqSeqRef.current) return;
      setError("Could not load conversations. Check that the backend is running and try again.");
    } finally {
      if (seq === listReqSeqRef.current) {
        setLoading(false);
      }
    }
  };

  // Load on mount and whenever date range or kind filter changes.
  // A single effect avoids two simultaneous fetches on mount (one with no args,
  // one with defaults) that could race and leave a stale error if one fails.
  useEffect(() => {
    fetchTranscripts(searchQuery, dateRange, kindFilter);
    // searchQuery intentionally excluded: user must press Search to trigger
    // a content-scan fetch (it can be slow). dateRange and kindFilter are
    // cheap server-side filters and should re-run automatically.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dateRange, kindFilter]);

  const handleSearch = () => {
    setSearchQuery(searchInput);
    fetchTranscripts(searchInput, dateRange, kindFilter);
  };

  const handleSearchKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      handleSearch();
    }
  };

  const clearSearch = () => {
    setSearchInput("");
    setSearchQuery("");
    fetchTranscripts("", dateRange, kindFilter);
  };

  const openTranscript = async (sessionId: string) => {
    const seq = ++detailReqSeqRef.current;
    setSelectedId(sessionId);
    setDetailLoading(true);
    setDetailError("");
    setDetail(null);
    try {
      const data = await api.get<TranscriptDetail>(`/transcripts/${sessionId}?limit=200`);
      if (seq !== detailReqSeqRef.current) return;
      setDetail(data);
    } catch {
      if (seq !== detailReqSeqRef.current) return;
      setDetail(null);
      setDetailError("Could not find a saved transcript for this session.");
    } finally {
      if (seq === detailReqSeqRef.current) {
        setDetailLoading(false);
      }
    }
  };

  // Auto-load the detail when a session id was supplied in the URL
  // (so linking from the Tasks or Usage page opens the viewer directly).
  useEffect(() => {
    const sid = searchParams.get("session");
    if (sid && sid.trim() && !detail && !detailLoading && !detailError) {
      openTranscript(sid);
    }
    // Only react to the URL param on mount/change; openTranscript is
    // stable enough for this limited trigger.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  const goBack = () => {
    detailReqSeqRef.current += 1;
    setSelectedId(null);
    setDetail(null);
    setDetailLoading(false);
    setDetailError("");
  };

  // Detail view: show the conversation
  if (selectedId) {
    const summary = transcripts.find((t) => t.session_id === selectedId);
    const detailFriendlyTitle = summary
      ? formatFriendlyTranscript(summary).title
      : detail?.name
        ? formatFriendlyTranscript({ name: detail.name }).title
        : !detailLoading && !detail
          ? "Conversation unavailable"
          : "Loading...";
    const detailDateLabel = formatTranscriptDate(
      detail?.started_at || summary?.started_at,
      summary?.started_at_iso
    );
    const detailContent = (
      <div>
        {/* Back button and header */}
        <div className="flex items-center gap-4 mb-6">
          <button
            onClick={goBack}
            aria-label="Back to transcripts"
            className="p-2 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <Icon name="arrow_back" size={20} />
          </button>
          <div className="flex-1 min-w-0">
            <h1 className="text-xl font-bold text-slate-900 dark:text-white truncate">
              {detailFriendlyTitle}
            </h1>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-600 dark:text-slate-400 mt-1">
              {detailDateLabel && (
                <span title={detail?.started_at || summary?.started_at}>
                  {detailDateLabel}
                </span>
              )}
              {detail?.total_messages !== undefined && (
                <span>
                  {detail.total_messages} {detail.total_messages === 1 ? "message" : "messages"}
                </span>
              )}
              {(detail?.cwd || summary?.cwd) && (
                <span className="font-mono text-xs">{detail?.cwd || summary?.cwd}</span>
              )}
            </div>
          </div>
          {TEAM_MODE_VISIBLE && instanceMode === "team" && (
            <div className="relative">
              <Button
                variant="secondary"
                size="sm"
                icon="share"
                onClick={() => setShowTranscriptShare((v) => !v)}
                title="Share this transcript"
              >
                Share
              </Button>
              {showTranscriptShare && (
                <SharePopover
                  shareType="agent_output"
                  contentIds={[detailFriendlyTitle || selectedId || ""]}
                  title={detailFriendlyTitle || "Transcript"}
                  onClose={() => setShowTranscriptShare(false)}
                />
              )}
            </div>
          )}
        </div>

        {detailLoading && (
          <LoadingState variant="spinner" message="Loading conversation..." />
        )}

        {!detailLoading && !detail && (
          <div
            data-testid="transcript-unavailable-state"
            className="bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-8 text-center text-slate-700 dark:text-slate-300 space-y-3"
          >
            <p className="text-sm font-medium">
              {detailError || "Could not find a saved transcript for this session."}
            </p>
            <button
              type="button"
              onClick={goBack}
              className="inline-flex items-center gap-1.5 text-sm font-medium text-blue-600 dark:text-blue-400 hover:underline min-h-[44px] px-3"
            >
              Back to conversations
            </button>
          </div>
        )}

        {!detailLoading && detail && detail.messages.length === 0 && (
          <div className="bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-8 text-center text-slate-600 dark:text-slate-400">
            This transcript has no readable messages. It may contain only system or tool data.
          </div>
        )}

        {!detailLoading && detail && detail.messages.length > 0 && (
          <div className="flex flex-col gap-4 max-w-6xl">
            {detail.messages.map((msg, i) => (
              <div
                key={i}
                className={`rounded-xl p-4 ${
                  msg.role === "user"
                    ? "bg-blue-500/10 border border-blue-500/20"
                    : "bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800"
                }`}
              >
                <div className="flex items-center gap-2 mb-2">
                  <Icon
                    name={msg.role === "user" ? "person" : "smart_toy"}
                    className={`text-sm ${msg.role === "user" ? "text-blue-600 dark:text-blue-400" : "text-purple-600 dark:text-purple-400"}`}
                    size={16}
                  />
                  <span
                    className={`text-xs font-semibold uppercase ${
                      msg.role === "user" ? "text-blue-600 dark:text-blue-400" : "text-purple-600 dark:text-purple-400"
                    }`}
                  >
                    {msg.role === "user" ? "You" : instanceName}
                  </span>
                  {msg.timestamp && (
                    <span className="text-xs text-slate-500 ml-auto">{msg.timestamp}</span>
                  )}
                </div>

                {msg.text && (
                  <div className="chat-bubble-content text-slate-800 dark:text-slate-200 text-sm leading-relaxed">
                    {renderMarkdown(msg.text)}
                  </div>
                )}

                {msg.tool_uses && msg.tool_uses.length > 0 && (
                  <div className="mt-2 flex flex-col gap-1">
                    {msg.tool_uses.map((tool, j) => (
                      <div
                        key={j}
                        className="text-xs text-slate-600 dark:text-slate-400 bg-slate-50/60 dark:bg-slate-800/60 rounded px-3 py-1.5 font-mono"
                      >
                        {tool}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ))}

            {detail.total_messages > detail.messages.length && (
              <div className="text-center text-slate-500 text-sm py-4">
                Showing {detail.messages.length} of {detail.total_messages} messages.
              </div>
            )}
          </div>
        )}
      </div>
    );

    if (embedded) return detailContent;
    return <PageShell title="Transcripts">{detailContent}</PageShell>;
  }

  // List view
  const hasActiveFilters = searchQuery || dateRange !== "all" || kindFilter !== "all";
  const countText = hasActiveFilters
    ? `${resultCount} result${resultCount !== 1 ? "s" : ""} found`
    : `${transcripts.length} session${transcripts.length !== 1 ? "s" : ""}`;
  const sessionCountBadge = (
    <span className="text-xs font-medium px-2.5 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 tabular-nums">
      {countText}
    </span>
  );

  const listContent = (
    <div>
      {!embedded && (
        <>
          <PageHeader title="Transcripts" badge={sessionCountBadge} />
          <PageExplainer
            description="Conversation history from your AI sessions"
            className="mb-6"
          />
        </>
      )}

      {/* Search and filters */}
      <div className="flex flex-wrap items-center gap-3 mb-6">
        {/* Search input */}
        <div className="relative flex-1 min-w-[240px] max-w-md">
          <Icon
            name="search"
            className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500"
            size={18}
          />
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            onKeyDown={handleSearchKeyDown}
            placeholder="Search messages..."
            className="w-full bg-white/80 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700 rounded-lg pl-10 pr-10 py-2 text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500/50 transition-colors"
          />
          {searchInput && (
            <button
              onClick={clearSearch}
              aria-label="Clear search"
              className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-900 dark:hover:text-white transition-colors"
            >
              <Icon name="close" size={16} />
            </button>
          )}
        </div>

        {/* Search button */}
        <Button
          variant="primary"
          size="md"
          onClick={handleSearch}
          disabled={loading}
        >
          Search
        </Button>

        {/* Date range filter */}
        <TimeFilter
          value={dateRange}
          onChange={(r) => { setDateRange(r); demoStorageGuard.writeLocalStorage("myos_transcripts_period", r); }}
          includeAll
        />

        {/* Kind filter */}
        {allKnownKinds.length > 1 && (
          <select
            value={kindFilter}
            onChange={(e) => setKindFilter(e.target.value)}
            className="bg-white/80 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500/50 transition-colors appearance-none cursor-pointer"
          >
            <option value="all">All types</option>
            {allKnownKinds.map((k) => (
              <option key={k} value={k}>
                {k === "interactive" ? "Conversations" : k === "task" ? "Agent sessions" : k}
              </option>
            ))}
          </select>
        )}

        {/* Clear filters */}
        {hasActiveFilters && (
          <Button
            variant="ghost"
            size="sm"
            icon="filter_list_off"
            onClick={() => {
              setSearchInput("");
              setSearchQuery("");
              setDateRange("all");
              demoStorageGuard.writeLocalStorage("myos_transcripts_period", "all");
              setKindFilter("all");
              fetchTranscripts("", "all", "all");
            }}
          >
            Clear filters
          </Button>
        )}

        {embedded && <div className="ml-auto">{sessionCountBadge}</div>}
      </div>

      {loading && (
        <LoadingState variant="spinner" message="Loading transcripts..." />
      )}

      {error && (
        <div className="mb-4">
          <ErrorBanner message={error} />
        </div>
      )}

      {!loading && !error && transcripts.length === 0 && (
        hasActiveFilters ? (
          <EmptyState
            icon="search"
            title="No results"
            description="No conversations match your search. Try different terms or clear the filters."
          />
        ) : (
          <EmptyState
            icon="description"
            title="No conversations yet"
            description="Conversations you have with AI will appear here."
          />
        )
      )}

      {!loading && !error && transcripts.length > 0 && (
        <div className="flex flex-col gap-3">
          {transcripts.map((t) => {
            const friendly = formatFriendlyTranscript(t);
            const relativeDate = formatTranscriptDate(t.started_at, t.started_at_iso);
            const totalMessages = t.message_counts.user + t.message_counts.assistant;
            return (
              <button
                key={t.session_id}
                onClick={() => openTranscript(t.session_id)}
                className="bg-white/80 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-4 sm:p-5 text-left hover:border-blue-500/40 hover:bg-white dark:hover:bg-slate-900/60 transition-colors group w-full"
              >
                <div className="flex items-start justify-between gap-4">
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2.5 min-w-0">
                      <Icon
                        name="description"
                        className="text-slate-500 group-hover:text-blue-600 dark:group-hover:text-blue-400 transition-colors shrink-0"
                        size={20}
                      />
                      <span className="text-slate-900 dark:text-white font-semibold text-sm sm:text-base truncate">
                        {friendly.title}
                      </span>
                      {t.kind && t.kind !== "unknown" && (
                        <span className="text-xs bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 px-2 py-0.5 rounded shrink-0">
                          {t.kind === "interactive" ? "conversation" : t.kind === "task" ? "agent" : t.kind}
                        </span>
                      )}
                      {friendly.repo && !friendly.title.toLowerCase().includes(friendly.repo.toLowerCase()) && (
                        <span className="hidden sm:inline text-xs bg-blue-50 dark:bg-blue-950/50 text-blue-700 dark:text-blue-300 px-2 py-0.5 rounded shrink-0">
                          {friendly.repo}
                        </span>
                      )}
                    </div>
                    {friendly.preview && (
                      <p className="text-slate-600 dark:text-slate-400 text-sm truncate ml-8 mt-1.5">
                        {friendly.preview}
                      </p>
                    )}
                  </div>

                  <div className="flex flex-col items-end gap-1 shrink-0 text-right">
                    {relativeDate && (
                      <span
                        className="text-xs font-medium text-slate-600 dark:text-slate-400"
                        title={t.started_at || t.started_at_iso}
                      >
                        {relativeDate}
                      </span>
                    )}
                    <div className="flex items-center gap-3 text-xs text-slate-500 dark:text-slate-400">
                      <span>{totalMessages} {totalMessages === 1 ? "message" : "messages"}</span>
                      {t.message_counts.tool_calls > 0 && (
                        <span>
                          {t.message_counts.tool_calls}{" "}
                          {t.message_counts.tool_calls === 1 ? "tool call" : "tool calls"}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );

  if (embedded) return listContent;
  return <PageShell title="Transcripts">{listContent}</PageShell>;
}
