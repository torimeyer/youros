import { useState, useEffect, useCallback, useRef, lazy, Suspense } from "react";
import { useSearchParams } from "react-router-dom";
import PatternPanel from "../components/PatternPanel";
import Icon from "../components/Icon";
import InlineDiff from "../components/InlineDiff";
import PageShell from "../components/PageShell";
import { api } from "../lib/api";
import { apiFetch } from "../lib/remoteCsrf";
import { useWebSocket } from "../hooks/useWebSocket";
import { reportError } from '../lib/reportError';
import {
  LoadingState,
  EmptyState,
  PageHeader,
  PageExplainer,
  FilterTabs,
  Button,
} from "../components/ui";
import {
  buildStream,
  groupByDay,
  bundleEntries,
  paletteClasses,
  type RawActivityEvent,
  type StreamEntry,
  type DayGroup,
  type EntryBundle,
} from "../lib/activityStream";

// Re-export for tests that import from here
export { buildStream, groupByDay, bundleEntries } from "../lib/activityStream";

const HOUSEKEEPING_PATTERN =
  /(^|[\s._:/-])(reap_row|reap[\s._-]+row|reap|reaper|reap_stale|oae_verify|oae[\s._-]+verify|heartbeat|heartbeat_injected|housekeeping|gc|garbage[\s._-]*collect(?:ion)?|vacuum|prune|pruning|checkpoint|wal[\s._-]*checkpoint|compaction)($|[\s._:/-])/;

const FRIENDLY_EVENT_TITLES: Record<string, string> = {
  reap_row: "Cleaned up expired record",
  reap: "Cleaned up background process",
  reap_stale: "Cleaned up stale background process",
  daemon_reap_stale: "Cleaned up stale background process",
  daemon_reap_row: "Cleaned up expired record",
  oae_verify: "Verified signed activity record",
  heartbeat: "System health check",
  heartbeat_injected: "System health check",
  gc: "Freed unused storage",
  garbage_collect: "Freed unused storage",
  vacuum: "Optimized local database",
  prune: "Removed old history entries",
  checkpoint: "Saved database checkpoint",
  wal_checkpoint: "Saved database checkpoint",
  housekeeping: "Ran routine maintenance",
  compaction: "Compacted local storage",
  task_closed: "Completed a task",
  task_added: "Created a task",
  task_created: "Created a task",
  task_reopened: "Reopened a task",
  task_updated: "Updated a task",
  agent_spawned: "Started an agent",
  agent_started: "Started an agent",
  agent_completed: "Agent finished",
  agent_failed: "Agent hit an error",
  agent_killed: "Stopped an agent",
  spec_updated: "Updated a plan",
  spec_created: "Created a plan",
  spec_promoted: "Promoted a plan",
  session_start: "Started a session",
  session_shutdown: "Ended a session",
  memory_saved: "Saved a memory",
  memory_updated: "Updated a memory",
  config_updated: "Updated settings",
  settings_updated: "Updated settings",
  backup_created: "Created a backup",
  index_rebuilt: "Rebuilt search index",
  sync_completed: "Finished syncing",
  cache_cleared: "Cleared temporary cache",
};

function normalizeEventKey(value: string): string {
  return value.trim().toLowerCase().replace(/[.\-:/\s]+/g, "_").replace(/^_+|_+$/g, "");
}

function toSentenceCase(rawText: string): string {
  const cleaned = rawText
    .replace(/[._:/-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "Activity event";
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1).toLowerCase();
}

/**
 * Returns true when an activity entry or raw event represents routine internal
 * housekeeping / maintenance (reap_row, vacuum, gc, heartbeat, prune, etc.)
 * that should be hidden from the main feed by default.
 */
export function isHousekeepingEvent(
  item: StreamEntry | Pick<RawActivityEvent, "event" | "label" | "category">,
): boolean {
  if ("kind" in item && item.kind !== "other") {
    return false;
  }
  const raw = "raw" in item ? item.raw : item;
  const eventText = (raw?.event || "").trim().toLowerCase();
  const labelText = (raw?.label || "").trim().toLowerCase();
  if (eventText && HOUSEKEEPING_PATTERN.test(eventText)) return true;
  if (labelText && HOUSEKEEPING_PATTERN.test(labelText)) return true;
  if (!eventText && !labelText && "summary" in item && typeof item.summary === "string") {
    return HOUSEKEEPING_PATTERN.test(item.summary.trim().toLowerCase());
  }
  return false;
}

/**
 * Translate raw technical or snake_case event names into plain-English titles.
 */
export function formatFriendlyEventTitle(
  raw: Pick<RawActivityEvent, "event" | "label">,
): string {
  const eventStr = (raw.event || "").trim();
  const labelStr = (raw.label || "").trim();

  if (eventStr) {
    const normalized = normalizeEventKey(eventStr);
    if (FRIENDLY_EVENT_TITLES[normalized]) {
      return FRIENDLY_EVENT_TITLES[normalized];
    }
    const tail = eventStr.split(/[.:/]/).pop() || "";
    const normalizedTail = normalizeEventKey(tail);
    if (normalizedTail && FRIENDLY_EVENT_TITLES[normalizedTail]) {
      return FRIENDLY_EVENT_TITLES[normalizedTail];
    }
  }

  if (labelStr) {
    const normalizedLabel = normalizeEventKey(labelStr);
    if (FRIENDLY_EVENT_TITLES[normalizedLabel]) {
      return FRIENDLY_EVENT_TITLES[normalizedLabel];
    }
    // Preserve labels that are already plain prose (no underscores, dots, or colons)
    if (!/[_.:/]/.test(labelStr)) {
      return labelStr;
    }
    return toSentenceCase(labelStr);
  }

  return toSentenceCase(eventStr);
}

const Transcripts = lazy(() => import("./Transcripts"));

interface UndoableFileEntry {
  path: string;
  diff?: string;
}

interface UndoableRawActivityEvent extends RawActivityEvent {
  id?: string;
  agent_name?: string;
  repo_name?: string;
  commit_sha?: string;
  turn_id?: string;
  undoable?: boolean;
  undone?: boolean;
  files_changed?: string[];
  files?: Array<string | UndoableFileEntry>;
  diff_preview?: string;
  diff?: string;
  summary?: string;
}

interface ActivityResponse {
  events: UndoableRawActivityEvent[];
  count: number;
}

interface TurnAuditRecentItem {
  turn_id: string;
  timestamp?: string;
  created_at?: string;
  summary?: string;
  label?: string;
  files_changed?: string[];
  files?: Array<string | UndoableFileEntry>;
  diff_preview?: string;
  diff?: string;
  undoable?: boolean;
  undone?: boolean;
  repo_name?: string;
}

interface TurnAuditRecentResponse {
  turns?: TurnAuditRecentItem[];
  items?: TurnAuditRecentItem[];
}

interface AgentLastChangeResponse {
  commit_sha?: string;
  message?: string;
  files_changed?: string[];
  diff?: string;
  diff_preview?: string;
  repo_name?: string;
}

interface LoadedChangeInfo {
  commit_sha?: string;
  message?: string;
  files_changed: string[];
  diff: string;
  repo_name?: string;
  loaded: boolean;
  loading: boolean;
  error?: string;
}

interface UndoTarget {
  rowId: string;
  entry: StreamEntry;
  kind: "agent" | "turn";
  agentName?: string;
  turnId?: string;
  commitSha?: string;
  repoName?: string;
  filesChanged: string[];
}

function normalizeFileList(
  filesChanged?: string[],
  files?: Array<string | UndoableFileEntry>,
): string[] {
  if (Array.isArray(filesChanged) && filesChanged.length > 0) {
    return filesChanged.filter((f): f is string => typeof f === "string" && f.length > 0);
  }
  if (Array.isArray(files) && files.length > 0) {
    return files
      .map((f) => (typeof f === "string" ? f : f?.path || ""))
      .filter((f) => f.length > 0);
  }
  return [];
}

function extractInlineDiffFromFiles(files?: Array<string | UndoableFileEntry>): string {
  if (!Array.isArray(files)) return "";
  const diffs: string[] = [];
  for (const item of files) {
    if (item && typeof item === "object" && typeof item.diff === "string" && item.diff.trim()) {
      diffs.push(item.diff);
    }
  }
  return diffs.join("\n");
}

function getAgentName(entry: StreamEntry): string | null {
  const raw = entry.raw as UndoableRawActivityEvent;
  if (raw.agent_name && raw.agent_name.trim()) return raw.agent_name.trim();
  const match = (raw.detail || "").match(/name="([^"]+)"/);
  return match ? match[1] : null;
}

function getUndoRowId(entry: StreamEntry): string {
  const raw = entry.raw as UndoableRawActivityEvent;
  if (raw.id) return raw.id;
  if (raw.turn_id) return raw.turn_id;
  const agentName = getAgentName(entry);
  if (agentName) return agentName;
  return entry.key;
}

function isRowUndoable(entry: StreamEntry): boolean {
  const raw = entry.raw as UndoableRawActivityEvent;
  if (raw.undoable !== true && raw.undone !== true) return false;
  return Boolean(raw.turn_id || getAgentName(entry));
}

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err && typeof err === "object") {
    const maybeResponse = (
      err as { response?: { data?: { detail?: unknown; message?: unknown } } }
    ).response;
    const detail = maybeResponse?.data?.detail;
    if (typeof detail === "string" && detail.trim()) return detail.trim();
    if (detail && typeof detail === "object" && "message" in detail) {
      const msg = String((detail as { message: unknown }).message).trim();
      if (msg) return msg;
    }
    const respMsg = maybeResponse?.data?.message;
    if (typeof respMsg === "string" && respMsg.trim()) return respMsg.trim();
    if ("detail" in err && typeof (err as { detail?: unknown }).detail === "string") {
      const d = (err as { detail: string }).detail.trim();
      if (d) return d;
    }
    if ("message" in err && typeof (err as { message?: unknown }).message === "string") {
      const m = (err as { message: string }).message.trim();
      if (m) return m;
    }
  }
  if (typeof err === "string" && err.trim()) return err.trim();
  return fallback;
}

function turnAuditItemToStreamEntry(item: TurnAuditRecentItem): StreamEntry {
  const timestamp = item.timestamp || item.created_at || new Date().toISOString();
  const filesChanged = normalizeFileList(item.files_changed, item.files);
  const diffPreview = item.diff_preview || item.diff || extractInlineDiffFromFiles(item.files);
  const summary =
    item.summary ||
    item.label ||
    (filesChanged.length === 1
      ? `Edited ${filesChanged[0]}`
      : filesChanged.length > 1
        ? `Edited ${filesChanged.length} files in chat`
        : "Edited files in chat");

  const raw: UndoableRawActivityEvent = {
    id: item.turn_id,
    timestamp,
    event: "turn.file_edit",
    label: "Chat file edit",
    category: "chat",
    detail: filesChanged.join(", "),
    turn_id: item.turn_id,
    undoable: item.undoable ?? true,
    undone: Boolean(item.undone),
    files_changed: filesChanged,
    diff_preview: diffPreview,
    repo_name: item.repo_name,
    summary,
  };

  return {
    key: `turn-${item.turn_id}`,
    kind: "other",
    summary,
    icon: "edit_document",
    palette: "blue",
    timestamp,
    raw,
  };
}

type Tab = "events" | "transcripts" | "learned" | "reminders";

interface ReminderRow {
  id: string;
  text: string;
  fire_at_utc: string;
  created_at?: string;
  status: "scheduled" | "delivered" | "cancelled";
  channel?: string;
}

function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return iso;
  }
}

// ─── Single stream row ──────────────────────────────────────────────────────

interface StreamRowProps {
  entry: StreamEntry;
  expanded: boolean;
  onToggle: () => void;
  changesOpen: boolean;
  changeInfo?: LoadedChangeInfo;
  isUndone: boolean;
  onToggleChanges: (entry: StreamEntry, rowId: string) => void;
  onRequestUndo: (entry: StreamEntry, rowId: string) => void;
}

function StreamRow({
  entry,
  expanded,
  onToggle,
  changesOpen,
  changeInfo,
  isUndone,
  onToggleChanges,
  onRequestUndo,
}: StreamRowProps) {
  const { bg, text } = paletteClasses[entry.palette];
  const raw = entry.raw as UndoableRawActivityEvent;
  const undoEligible = isRowUndoable(entry);
  const rowId = getUndoRowId(entry);
  const effectiveUndone = isUndone || raw.undone === true;

  const inlineFiles =
    changeInfo && changeInfo.files_changed.length > 0
      ? changeInfo.files_changed
      : normalizeFileList(raw.files_changed, raw.files);
  const inlineDiff =
    changeInfo?.diff || raw.diff_preview || raw.diff || extractInlineDiffFromFiles(raw.files);
  const inlineCommitSha = changeInfo?.commit_sha || raw.commit_sha;
  const inlineMessage = changeInfo?.message;

  return (
    <div className="rounded-lg hover:bg-white/60 dark:hover:bg-slate-900/60 transition-colors">
      <div className="flex flex-wrap sm:flex-nowrap items-start sm:items-center gap-2">
        <button
          type="button"
          className="flex-1 min-w-0 flex items-start gap-3 px-4 py-2.5 text-left"
          onClick={onToggle}
          aria-expanded={expanded}
          data-testid="stream-row"
          data-kind={entry.kind}
        >
          {/* Leading icon */}
          <div className={`w-8 h-8 rounded-full flex items-center justify-center shrink-0 mt-0.5 ${bg} ${text}`}>
            <Icon name={entry.icon} size={16} />
          </div>

          {/* Summary */}
          <div className="flex-1 min-w-0">
            <span className="text-sm font-medium text-slate-800 dark:text-slate-200">{entry.summary}</span>
            {raw.repo_name && (
              <span className="ml-2 text-xs text-slate-500 dark:text-slate-400 font-mono">
                {raw.repo_name}
              </span>
            )}
          </div>

          {/* Timestamp + expand chevron */}
          <div className="flex items-center gap-2 shrink-0 mt-1">
            <span className="text-xs text-slate-500 font-mono">{formatTime(entry.timestamp)}</span>
            <Icon
              name={expanded ? "expand_less" : "expand_more"}
              size={14}
              className="text-slate-600"
            />
          </div>
        </button>

        {undoEligible && (
          <div className="flex items-center gap-2 px-4 pb-2.5 sm:pb-0 sm:pl-0 sm:pr-3 shrink-0">
            <button
              type="button"
              onClick={() => onToggleChanges(entry, rowId)}
              aria-expanded={changesOpen}
              aria-label={changesOpen ? "Hide changes" : "View changes"}
              data-testid={`activity-view-changes-${rowId}`}
              className="min-h-[44px] sm:min-h-[36px] px-3 py-1.5 rounded-md text-xs font-medium bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors inline-flex items-center gap-1.5"
            >
              <Icon name="difference" size={14} />
              <span>{changesOpen ? "Hide changes" : "View changes"}</span>
            </button>

            {effectiveUndone ? (
              <span
                data-testid={`activity-undone-badge-${rowId}`}
                className="min-h-[44px] sm:min-h-[36px] px-2.5 py-1 rounded-md text-xs font-medium bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 inline-flex items-center gap-1"
              >
                <Icon name="check_circle" size={14} />
                <span>Undone</span>
              </span>
            ) : (
              <button
                type="button"
                onClick={() => onRequestUndo(entry, rowId)}
                aria-label="Undo"
                data-testid={`activity-undo-btn-${rowId}`}
                className="min-h-[44px] sm:min-h-[36px] px-3 py-1.5 rounded-md text-xs font-medium bg-amber-50 dark:bg-amber-950/50 text-amber-800 dark:text-amber-200 border border-amber-200 dark:border-amber-800 hover:bg-amber-100 dark:hover:bg-amber-900/60 transition-colors inline-flex items-center gap-1.5"
              >
                <Icon name="undo" size={14} />
                <span>Undo</span>
              </button>
            )}
          </div>
        )}
      </div>

      {/* Inline changes drawer */}
      {undoEligible && changesOpen && (
        <div
          className="mx-4 sm:ml-11 sm:mr-3 mb-2 rounded-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 overflow-hidden"
          data-testid={`activity-changes-panel-${rowId}`}
        >
          {changeInfo?.loading ? (
            <div className="px-4 py-3 text-xs text-slate-600 dark:text-slate-400">
              Loading changes...
            </div>
          ) : changeInfo?.error ? (
            <div
              role="alert"
              className="px-4 py-3 text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-950/40"
            >
              {changeInfo.error}
            </div>
          ) : (
            <div>
              {(inlineCommitSha || inlineMessage || inlineFiles.length > 0) && (
                <div className="px-3 py-2 bg-slate-50 dark:bg-slate-800/70 border-b border-slate-200 dark:border-slate-700 space-y-1.5">
                  {(inlineCommitSha || inlineMessage) && (
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      {inlineCommitSha && (
                        <span className="font-mono px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-700 text-slate-800 dark:text-slate-200">
                          {inlineCommitSha.slice(0, 7)}
                        </span>
                      )}
                      {inlineMessage && (
                        <span className="text-slate-700 dark:text-slate-200 font-medium">
                          {inlineMessage}
                        </span>
                      )}
                    </div>
                  )}
                  {inlineFiles.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 text-xs">
                      <span className="text-slate-500 dark:text-slate-400">Files changed:</span>
                      {inlineFiles.map((filePath) => (
                        <span
                          key={filePath}
                          className="font-mono px-1.5 py-0.5 rounded bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300"
                        >
                          {filePath}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {inlineDiff ? (
                <InlineDiff diff={inlineDiff} />
              ) : inlineFiles.length > 0 ? (
                <div className="px-4 py-3 text-xs text-slate-600 dark:text-slate-300">
                  Changed {inlineFiles.length} {inlineFiles.length === 1 ? "file" : "files"}:{" "}
                  {inlineFiles.join(", ")}
                </div>
              ) : (
                <div className="px-4 py-3 text-xs text-slate-600 dark:text-slate-400">
                  No line-by-line diff preview is available for this change.
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Technical detail drawer */}
      {expanded && (
        <div
          className="ml-11 mb-1 px-4 py-3 rounded-lg bg-white/60 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-400 space-y-1"
          data-testid="stream-row-detail"
        >
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            <span>
              <span className="text-slate-600">event</span>{" "}
              <span className="font-mono text-slate-700 dark:text-slate-300">{entry.raw.event}</span>
            </span>
            <span>
              <span className="text-slate-600">category</span>{" "}
              <span className="font-mono text-slate-700 dark:text-slate-300">{entry.raw.category}</span>
            </span>
            <span>
              <span className="text-slate-600">time</span>{" "}
              <span className="font-mono text-slate-700 dark:text-slate-300">{entry.timestamp}</span>
            </span>

          </div>
          {entry.raw.detail && (
            <p className="text-slate-500 break-words">{entry.raw.detail}</p>
          )}
        </div>
      )}
    </div>
  );
}

// ─── Bundled row (N consecutive similar entries) ──────────────────────────

interface BundleRowProps {
  bundle: EntryBundle;
  expanded: boolean;
  onToggle: () => void;
}

/**
 * Pull a short per-entry label for the bundle drawer. Prefers the agent
 * name when present, otherwise falls back to the first task-title-ish
 * field in the raw detail. Keeps things plain and non-empty.
 */
function entryDetailLabel(entry: StreamEntry): string {
  const detail = entry.raw.detail || "";
  const nameMatch = detail.match(/name="([^"]+)"/);
  if (nameMatch) return nameMatch[1];
  const titleMatch = detail.match(/title="([^"]+)"/);
  if (titleMatch) return titleMatch[1];
  const arrow = detail.match(/→\d+\s+(.+)/);
  if (arrow) return arrow[1].trim();
  return entry.summary || entry.raw.label;
}

function BundleRow({ bundle, expanded, onToggle }: BundleRowProps) {
  const { lead, entries } = bundle;
  const count = entries.length;
  const { bg, text } = paletteClasses[lead.palette];

  return (
    <div>
      <button
        type="button"
        className="w-full flex items-start gap-3 px-4 py-2.5 rounded-lg hover:bg-white/60 dark:hover:bg-slate-900/60 transition-colors text-left"
        onClick={onToggle}
        aria-expanded={expanded}
        data-testid="stream-bundle"
        data-kind={lead.kind}
        data-count={count}
      >
        {/* Leading icon */}
        <div className={`w-8 h-8 rounded-full flex items-center justify-center shrink-0 mt-0.5 ${bg} ${text}`}>
          <Icon name={lead.icon} size={16} />
        </div>

        {/* Summary with count badge */}
        <div className="flex-1 min-w-0 flex items-center gap-2">
          <span className="text-sm font-medium text-slate-800 dark:text-slate-200 truncate">{lead.summary}</span>
          <span
            className="text-xs font-medium bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 px-1.5 py-0.5 rounded"
            data-testid="bundle-count"
          >
            {"\u00d7"} {count}
          </span>
        </div>

        {/* Timestamp + expand chevron */}
        <div className="flex items-center gap-2 shrink-0 mt-1">
          <span className="text-xs text-slate-500 font-mono">{formatTime(lead.timestamp)}</span>
          <Icon
            name={expanded ? "expand_less" : "expand_more"}
            size={14}
            className="text-slate-600"
          />
        </div>
      </button>

      {/* Expanded list of individual entries */}
      {expanded && (
        <div
          className="ml-11 mb-1 px-4 py-3 rounded-lg bg-white/60 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-400"
          data-testid="stream-bundle-detail"
        >
          <ul className="space-y-1">
            {entries.map((entry) => (
              <li
                key={entry.key}
                className="flex items-start gap-3"
                data-testid="bundle-entry"
              >
                <span className="font-mono text-slate-500 shrink-0">{formatTime(entry.timestamp)}</span>
                <span className="text-slate-700 dark:text-slate-300 break-words">{entryDetailLabel(entry)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

// ─── Day section ────────────────────────────────────────────────────────────

interface DaySectionProps {
  group: DayGroup;
  expandedKeys: Set<string>;
  onToggle: (key: string) => void;
  /** When true (technical view), skip bundling so every raw row is visible. */
  disableBundling?: boolean;
  changesOpenKeys: Set<string>;
  changeCache: Record<string, LoadedChangeInfo>;
  undoneRowIds: Set<string>;
  onToggleChanges: (entry: StreamEntry, rowId: string) => void;
  onRequestUndo: (entry: StreamEntry, rowId: string) => void;
}

function DaySection({
  group,
  expandedKeys,
  onToggle,
  disableBundling,
  changesOpenKeys,
  changeCache,
  undoneRowIds,
  onToggleChanges,
  onRequestUndo,
}: DaySectionProps) {
  const bundles = disableBundling
    ? group.entries.map((entry) => ({ key: entry.key, lead: entry, entries: [entry] }))
    : bundleEntries(group.entries);
  const itemCount = group.entries.length;
  const groupCount = bundles.length;
  const bundledDown = groupCount !== itemCount;

  return (
    <div className="mb-6">
      <div className="flex items-center gap-3 mb-2">
        <span className="text-sm font-semibold text-slate-700 dark:text-slate-300">{group.label}</span>
        <div className="flex-1 h-px bg-slate-100 dark:bg-slate-800" />
        <span className="text-xs text-slate-600" data-testid="day-count">
          {itemCount} {itemCount === 1 ? "item" : "items"}
          {bundledDown && (
            <>
              {" "}
              <span className="text-slate-700">
                ({groupCount} {groupCount === 1 ? "group" : "groups"})
              </span>
            </>
          )}
        </span>
      </div>
      <div className="space-y-0.5">
        {bundles.map((bundle) => {
          if (bundle.entries.length === 1) {
            const rowId = getUndoRowId(bundle.lead);
            return (
              <StreamRow
                key={bundle.key}
                entry={bundle.lead}
                expanded={expandedKeys.has(bundle.key)}
                onToggle={() => onToggle(bundle.key)}
                changesOpen={changesOpenKeys.has(rowId)}
                changeInfo={changeCache[rowId]}
                isUndone={undoneRowIds.has(rowId)}
                onToggleChanges={onToggleChanges}
                onRequestUndo={onRequestUndo}
              />
            );
          }
          return (
            <BundleRow
              key={bundle.key}
              bundle={bundle}
              expanded={expandedKeys.has(bundle.key)}
              onToggle={() => onToggle(bundle.key)}
            />
          );
        })}
      </div>
    </div>
  );
}

// ─── Undo confirmation modal ────────────────────────────────────────────────

interface UndoConfirmModalProps {
  target: UndoTarget;
  submitting: boolean;
  error: string | null;
  onCancel: () => void;
  onConfirm: () => void;
}

function UndoConfirmModal({
  target,
  submitting,
  error,
  onCancel,
  onConfirm,
}: UndoConfirmModalProps) {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) {
        onCancel();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [submitting, onCancel]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="activity-undo-modal-title"
      data-testid="activity-undo-confirm-modal"
    >
      <div className="w-full max-w-md rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-xl p-5 space-y-4">
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-full bg-amber-100 dark:bg-amber-950/60 text-amber-700 dark:text-amber-300 flex items-center justify-center shrink-0">
            <Icon name="undo" size={18} />
          </div>
          <div className="space-y-1 min-w-0">
            <h2
              id="activity-undo-modal-title"
              className="text-base font-semibold text-slate-900 dark:text-slate-100"
            >
              Undo this change?
            </h2>
            <p className="text-sm text-slate-600 dark:text-slate-300">
              This will safely revert the selected change without overwriting unrelated work.
            </p>
          </div>
        </div>

        <div className="rounded-lg bg-slate-50 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 p-3 space-y-2 text-xs">
          <div>
            <span className="text-slate-500 dark:text-slate-400">Change: </span>
            <span className="font-medium text-slate-800 dark:text-slate-100">
              {target.entry.summary}
            </span>
          </div>
          {target.repoName && (
            <div>
              <span className="text-slate-500 dark:text-slate-400">Repository: </span>
              <span className="font-mono text-slate-800 dark:text-slate-200">
                {target.repoName}
              </span>
            </div>
          )}
          {target.commitSha && (
            <div>
              <span className="text-slate-500 dark:text-slate-400">Commit to revert: </span>
              <span
                className="font-mono text-slate-800 dark:text-slate-200"
                title={target.commitSha}
              >
                {target.commitSha.slice(0, 7)}
              </span>
            </div>
          )}
          {target.filesChanged.length > 0 && (
            <div className="space-y-1">
              <div className="text-slate-500 dark:text-slate-400">
                {target.filesChanged.length === 1 ? "File to revert:" : "Files to revert:"}
              </div>
              <ul className="space-y-0.5 pl-1">
                {target.filesChanged.map((filePath) => (
                  <li
                    key={filePath}
                    className="font-mono text-slate-700 dark:text-slate-200 break-all"
                  >
                    {filePath}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>

        {error && (
          <div
            role="alert"
            data-testid="activity-undo-error"
            className="rounded-lg bg-rose-50 dark:bg-rose-950/50 border border-rose-200 dark:border-rose-800 px-3 py-2 text-xs text-rose-700 dark:text-rose-200"
          >
            {error}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={onCancel}
            disabled={submitting}
            className="min-h-[44px] sm:min-h-[36px] px-4 py-2 rounded-lg text-sm font-medium bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={submitting}
            data-testid="activity-undo-confirm-btn"
            className="min-h-[44px] sm:min-h-[36px] px-4 py-2 rounded-lg text-sm font-medium bg-amber-600 hover:bg-amber-700 text-white transition-colors disabled:opacity-50"
          >
            {submitting ? "Undoing..." : "Confirm undo"}
          </button>
        </div>
      </div>
    </div>
  );
}

// ─── Main page ──────────────────────────────────────────────────────────────

function formatDateTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  } catch {
    return iso;
  }
}

const STATUS_LABELS: Record<string, string> = {
  scheduled: "Pending",
  delivered: "Delivered",
  cancelled: "Cancelled",
};

const SNOOZE_OPTIONS = [
  { label: "15 min", minutes: 15, testSuffix: "15m" },
  { label: "1 hour", minutes: 60, testSuffix: "1h" },
  { label: "1 day", minutes: 1440, testSuffix: "1d" },
] as const;

interface RemindersTabProps {
  reminders: ReminderRow[];
  loading: boolean;
  onSnooze: (id: string, minutes: number) => Promise<void>;
  snoozingId: string | null;
}

function RemindersTab({ reminders, loading, onSnooze, snoozingId }: RemindersTabProps) {
  if (loading) {
    return <LoadingState variant="spinner" message="Loading reminders..." />;
  }
  if (reminders.length === 0) {
    return (
      <div data-testid="reminders-empty" className="py-16 text-center text-slate-500 text-sm">
        No reminders yet. Say "remind me to..." in chat to create one.
      </div>
    );
  }
  return (
    <ul data-testid="reminders-list" className="space-y-2">
      {reminders.map((r) => {
        const isPending = r.status === "scheduled";
        return (
          <li
            key={r.id}
            data-testid={`reminder-row-${r.id}`}
            data-status={r.status}
            className="flex flex-col sm:flex-row sm:items-center gap-3 px-4 py-3 rounded-lg bg-white/60 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800"
          >
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium text-slate-800 dark:text-slate-200 truncate">{r.text}</p>
              <div className="flex flex-wrap gap-x-4 gap-y-0.5 mt-1 text-xs text-slate-500">
                {r.created_at && (
                  <span>Created {formatDateTime(r.created_at)}</span>
                )}
                <span>Fires {formatDateTime(r.fire_at_utc)}</span>
                <span
                  className={`font-medium ${
                    r.status === "scheduled"
                      ? "text-amber-500"
                      : r.status === "delivered"
                      ? "text-emerald-500"
                      : "text-slate-400"
                  }`}
                >
                  {STATUS_LABELS[r.status] ?? r.status}
                </span>
              </div>
            </div>
            {isPending && (
              <div className="flex items-center gap-1.5 shrink-0">
                <span className="text-xs text-slate-500 mr-1">Snooze:</span>
                {SNOOZE_OPTIONS.map(({ label, minutes, testSuffix }) => (
                  <button
                    key={testSuffix}
                    data-testid={`snooze-${testSuffix}-${r.id}`}
                    onClick={() => onSnooze(r.id, minutes)}
                    disabled={snoozingId === r.id}
                    className="text-xs px-2 py-1 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 hover:bg-blue-100 dark:hover:bg-blue-900/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors disabled:opacity-50"
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export default function Activity() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [tab, setTab] = useState<Tab>("events");
  const [rawEvents, setRawEvents] = useState<UndoableRawActivityEvent[]>([]);
  const [recentTurns, setRecentTurns] = useState<TurnAuditRecentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [eventCount, setEventCount] = useState(100);
  const [showTechnical, setShowTechnical] = useState(
    () => searchParams.get("technical") === "1",
  );
  const [showSystemEvents, setShowSystemEvents] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);
  const [searchQuery, setSearchQuery] = useState(() => searchParams.get("q") ?? "");

  useEffect(() => {
    if (!moreMenuOpen) return;
    const onMouseDown = (event: MouseEvent) => {
      if (moreMenuRef.current && !moreMenuRef.current.contains(event.target as Node)) {
        setMoreMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMoreMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [moreMenuOpen]);

  const urlTechnical = searchParams.get("technical");
  const urlQuery = searchParams.get("q");
  useEffect(() => {
    if (urlTechnical === "1") {
      setShowTechnical(true);
    }
    if (urlQuery !== null) {
      setSearchQuery(urlQuery);
    }
  }, [urlTechnical, urlQuery]);

  const clearSearchFilter = useCallback(() => {
    setSearchQuery("");
    if (searchParams.has("q")) {
      const next = new URLSearchParams(searchParams);
      next.delete("q");
      setSearchParams(next, { replace: true });
    }
  }, [searchParams, setSearchParams]);
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(new Set());
  const [changesOpenKeys, setChangesOpenKeys] = useState<Set<string>>(new Set());
  const [changeCache, setChangeCache] = useState<Record<string, LoadedChangeInfo>>({});
  const [undoneRowIds, setUndoneRowIds] = useState<Set<string>>(new Set());
  const [pendingUndoTarget, setPendingUndoTarget] = useState<UndoTarget | null>(null);
  const [undoSubmitting, setUndoSubmitting] = useState(false);
  const [undoModalError, setUndoModalError] = useState<string | null>(null);
  const [undoBanner, setUndoBanner] = useState<string | null>(null);
  const [deduping, setDeduping] = useState(false);
  const [dedupeResult, setDedupeResult] = useState<string | null>(null);
  const [reminders, setReminders] = useState<ReminderRow[]>([]);
  const [remindersLoading, setRemindersLoading] = useState(false);
  const [snoozingId, setSnoozingId] = useState<string | null>(null);

  const fetchReminders = useCallback(async () => {
    setRemindersLoading(true);
    try {
      const data = await api.get<ReminderRow[]>("/reminders?upcoming_only=false");
      setReminders(Array.isArray(data) ? data : []);
    } catch (e) {
      reportError('Failed to fetch reminders', e);
    } finally {
      setRemindersLoading(false);
    }
  }, []);

  const handleSnooze = useCallback(async (id: string, minutes: number) => {
    setSnoozingId(id);
    try {
      await api.post(`/reminders/${id}/snooze`, { minutes });
      await fetchReminders();
    } catch (e) {
      reportError('Failed to snooze reminder', e);
    } finally {
      setSnoozingId(null);
    }
  }, [fetchReminders]);

  const fetchRecentTurns = useCallback(async () => {
    try {
      const doFetch = typeof apiFetch === "function" ? apiFetch : fetch;
      const res = await doFetch("/api/turn_audit/recent?limit=20", {
        credentials: "include",
      });
      if (!res || !res.ok) return;
      const data = (await res.json()) as TurnAuditRecentResponse | TurnAuditRecentItem[];
      const items = Array.isArray(data)
        ? data
        : Array.isArray(data?.turns)
          ? data.turns
          : Array.isArray(data?.items)
            ? data.items
            : [];
      setRecentTurns(items.filter((item) => Boolean(item && item.turn_id)));
    } catch {
      // Fail silently when turn audit is unavailable or unmocked in legacy tests
    }
  }, []);

  const fetchActivity = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const res = await api.get<ActivityResponse>(`/activity?last=${eventCount}`);
      setRawEvents(res.events ?? []);
    } catch (e) {
      reportError('Failed to fetch activity', e);
    } finally {
      if (!silent) setLoading(false);
    }
    void fetchRecentTurns();
  }, [eventCount, fetchRecentTurns]);

  const handleToggleChanges = useCallback(async (entry: StreamEntry, rowId: string) => {
    const isCurrentlyOpen = changesOpenKeys.has(rowId);
    setChangesOpenKeys((prev) => {
      const next = new Set(prev);
      if (next.has(rowId)) next.delete(rowId);
      else next.add(rowId);
      return next;
    });

    if (isCurrentlyOpen) return;

    const raw = entry.raw as UndoableRawActivityEvent;
    const existing = changeCache[rowId];
    if (existing?.loaded || existing?.loading) return;

    const existingDiff = raw.diff_preview || raw.diff || extractInlineDiffFromFiles(raw.files);
    if (existingDiff) return;

    const turnId = raw.turn_id;
    const agentName = getAgentName(entry);

    if (turnId) {
      const existingFiles = normalizeFileList(raw.files_changed, raw.files);
      if (existingFiles.length > 0) return;

      setChangeCache((prev) => ({
        ...prev,
        [rowId]: {
          files_changed: [],
          diff: "",
          loaded: false,
          loading: true,
        },
      }));
      try {
        const res = await api.get<{ files?: UndoableFileEntry[] }>(
          `/turn_audit/file_changes?turn_id=${encodeURIComponent(turnId)}`,
        );
        const files = res?.files ?? [];
        setChangeCache((prev) => ({
          ...prev,
          [rowId]: {
            files_changed: normalizeFileList(undefined, files),
            diff: extractInlineDiffFromFiles(files),
            loaded: true,
            loading: false,
          },
        }));
      } catch (err) {
        setChangeCache((prev) => ({
          ...prev,
          [rowId]: {
            files_changed: [],
            diff: "",
            loaded: false,
            loading: false,
            error: extractErrorMessage(err, "Could not load file changes for this edit."),
          },
        }));
      }
      return;
    }

    if (!agentName) return;

    setChangeCache((prev) => ({
      ...prev,
      [rowId]: {
        commit_sha: raw.commit_sha,
        repo_name: raw.repo_name,
        files_changed: normalizeFileList(raw.files_changed, raw.files),
        diff: "",
        loaded: false,
        loading: true,
      },
    }));

    try {
      const res = await api.get<AgentLastChangeResponse>(
        `/agents/${encodeURIComponent(agentName)}/last-change`,
      );
      setChangeCache((prev) => ({
        ...prev,
        [rowId]: {
          commit_sha: res?.commit_sha || raw.commit_sha,
          message: res?.message,
          repo_name: res?.repo_name || raw.repo_name,
          files_changed: normalizeFileList(res?.files_changed ?? raw.files_changed, raw.files),
          diff: res?.diff || res?.diff_preview || "",
          loaded: true,
          loading: false,
        },
      }));
    } catch (err) {
      setChangeCache((prev) => ({
        ...prev,
        [rowId]: {
          commit_sha: raw.commit_sha,
          repo_name: raw.repo_name,
          files_changed: normalizeFileList(raw.files_changed, raw.files),
          diff: "",
          loaded: false,
          loading: false,
          error: extractErrorMessage(err, "Could not load changes for this agent."),
        },
      }));
    }
  }, [changesOpenKeys, changeCache]);

  const handleRequestUndo = useCallback((entry: StreamEntry, rowId: string) => {
    const raw = entry.raw as UndoableRawActivityEvent;
    const cached = changeCache[rowId];
    const turnId = raw.turn_id;
    const agentName = getAgentName(entry) ?? undefined;

    setUndoModalError(null);
    setPendingUndoTarget({
      rowId,
      entry,
      kind: turnId ? "turn" : "agent",
      turnId,
      agentName,
      commitSha: cached?.commit_sha || raw.commit_sha,
      repoName: cached?.repo_name || raw.repo_name,
      filesChanged:
        cached && cached.files_changed.length > 0
          ? cached.files_changed
          : normalizeFileList(raw.files_changed, raw.files),
    });
  }, [changeCache]);

  const handleConfirmUndo = useCallback(async () => {
    if (!pendingUndoTarget || undoSubmitting) return;
    setUndoSubmitting(true);
    setUndoModalError(null);

    try {
      let message = `Undone: ${pendingUndoTarget.entry.summary}`;
      if (pendingUndoTarget.kind === "turn" && pendingUndoTarget.turnId) {
        const res = await api.post<{ message?: string }>("/turn_audit/undo", {
          turn_id: pendingUndoTarget.turnId,
        });
        if (res?.message) message = res.message;
      } else if (pendingUndoTarget.agentName) {
        const payload: { confirm: boolean; commit_sha?: string } = { confirm: true };
        if (pendingUndoTarget.commitSha) {
          payload.commit_sha = pendingUndoTarget.commitSha;
        }
        const res = await api.post<{ message?: string }>(
          `/agents/${encodeURIComponent(pendingUndoTarget.agentName)}/undo`,
          payload,
        );
        if (res?.message) message = res.message;
      }

      setUndoneRowIds((prev) => {
        const next = new Set(prev);
        next.add(pendingUndoTarget.rowId);
        return next;
      });
      setUndoBanner(message);
      setPendingUndoTarget(null);
    } catch (err) {
      setUndoModalError(
        extractErrorMessage(
          err,
          "Could not undo this change. Check your repository status and try again.",
        ),
      );
    } finally {
      setUndoSubmitting(false);
    }
  }, [pendingUndoTarget, undoSubmitting]);

  const handleDedupe = async () => {
    setDeduping(true);
    setDedupeResult(null);
    try {
      const res = await api.post<{ removed: number; message: string }>("/activity/dedupe-audit", {});
      setDedupeResult(res.message ?? `Removed ${res.removed} duplicates`);
      if ((res.removed ?? 0) > 0) await fetchActivity();
    } catch {
      setDedupeResult("Cleanup failed. Try again.");
    } finally {
      setDeduping(false);
    }
  };

  useEffect(() => {
    fetchActivity();
  }, [fetchActivity]);

  // Fetch reminders when the reminders tab is activated.
  useEffect(() => {
    if (tab === "reminders") fetchReminders();
  }, [tab, fetchReminders]);

  // Keep the events tab live with a 10-second refresh.
  // Pass silent=true so the background poll doesn't flip the page back
  // to the loading spinner every 10 seconds.
  useEffect(() => {
    if (tab !== "events") return;
    const id = setInterval(() => {
      if (!document.hidden) fetchActivity(true);
    }, 10_000);
    return () => clearInterval(id);
  }, [tab, fetchActivity]);

  // Re-fetch immediately when the agent WS delivers a terminal event so
  // new agent.completed / agent.failed rows appear in under 2 seconds.
  const { lastMessage } = useWebSocket("/api/ws/agents/state", true);
  useEffect(() => {
    if (!lastMessage) return;
    const frame = lastMessage as any;
    if (frame.type === "delta" && frame.changed?.terminal === true) {
      fetchActivity(true);
    }
  }, [lastMessage, fetchActivity]);

  const toggleKey = (key: string) => {
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  // When "Show technical details" is on, every row is auto-expanded and
  // the stream includes all raw events (not just curated ones). When off,
  // only user-facing entries show, and expand is per-row.
  const recentTurnById = new Map<string, TurnAuditRecentItem>(
    recentTurns.map((item) => [item.turn_id, item]),
  );
  const baseStreamEntries = buildStream(rawEvents).map((entry) => {
    const raw = entry.raw as UndoableRawActivityEvent;
    if (!raw.turn_id) {
      if (entry.kind === "other") {
        return {
          ...entry,
          summary: formatFriendlyEventTitle(entry.raw),
        };
      }
      return entry;
    }
    const match = recentTurnById.get(raw.turn_id);
    if (!match) return entry;
    const filesChanged = normalizeFileList(
      raw.files_changed ?? match.files_changed,
      raw.files ?? match.files,
    );
    const diffPreview =
      raw.diff_preview || raw.diff || match.diff_preview || match.diff || extractInlineDiffFromFiles(match.files);
    const enrichedRaw: UndoableRawActivityEvent = {
      ...raw,
      files_changed: filesChanged,
      diff_preview: diffPreview,
      undone: raw.undone ?? Boolean(match.undone),
      repo_name: raw.repo_name ?? match.repo_name,
    };
    return {
      ...entry,
      summary: match.summary || entry.summary,
      raw: enrichedRaw,
    };
  });
  const existingTurnIds = new Set(
    baseStreamEntries
      .map((entry) => (entry.raw as UndoableRawActivityEvent).turn_id)
      .filter((id): id is string => Boolean(id)),
  );
  const turnStreamEntries = recentTurns
    .filter((item) => !existingTurnIds.has(item.turn_id))
    .map(turnAuditItemToStreamEntry);
  const streamEntries =
    turnStreamEntries.length > 0
      ? [...baseStreamEntries, ...turnStreamEntries].sort((a, b) =>
          b.timestamp.localeCompare(a.timestamp),
        )
      : baseStreamEntries;
  const housekeepingCount = streamEntries.filter((entry) => isHousekeepingEvent(entry)).length;
  const hiddenHousekeepingCount = showSystemEvents ? 0 : housekeepingCount;
  const visibleStreamEntries = showSystemEvents
    ? streamEntries
    : streamEntries.filter((entry) => !isHousekeepingEvent(entry));
  const normalizedFilter = searchQuery.trim().toLowerCase();
  const matchesFilter = (entry: StreamEntry): boolean => {
    if (!normalizedFilter) return true;
    if ((entry.summary || "").toLowerCase().includes(normalizedFilter)) return true;
    try {
      return JSON.stringify(entry.raw ?? {}).toLowerCase().includes(normalizedFilter);
    } catch {
      return false;
    }
  };

  const filteredStreamEntries = normalizedFilter
    ? visibleStreamEntries.filter(matchesFilter)
    : visibleStreamEntries;
  const dayGroups = groupByDay(filteredStreamEntries);

  // For the technical view, build groups from ALL raw events, surfacing
  // them as generic "other" entries.
  const allEntries = showTechnical
    ? rawEvents.map((ev, i) => ({
        key: `raw-${ev.timestamp}-${i}`,
        kind: "other" as const,
        summary: ev.label || ev.event,
        icon: "code",
        palette: "slate" as const,
        timestamp: ev.timestamp,
        raw: ev,
      }))
    : [];
  const filteredAllEntries = normalizedFilter
    ? allEntries.filter(matchesFilter)
    : allEntries;

  const allDayGroups = groupByDay(filteredAllEntries);
  const displayGroups: DayGroup[] = showTechnical ? allDayGroups : dayGroups;

  // In technical mode, all rows start expanded
  const effectiveExpandedKeys: Set<string> = showTechnical
    ? new Set(filteredAllEntries.map((e) => e.key))
    : expandedKeys;

  const totalVisible = displayGroups.reduce((n, g) => n + g.entries.length, 0);

  return (
    <PageShell title="Activity" fullHeight>
      <div data-tour="activity" className="flex-1 flex flex-col min-h-0">
        <PageHeader
          title="Activity"
          secondaryActions={
            tab === "events" ? (
              <div className="flex flex-wrap items-center gap-3">
                {/* Search / filter input */}
                <div className="relative flex items-center">
                  <Icon
                    name="search"
                    size={15}
                    className="absolute left-2.5 text-slate-400 pointer-events-none"
                  />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Filter events..."
                    aria-label="Filter events"
                    data-testid="activity-search-input"
                    className="bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-md pl-8 pr-7 py-1 text-sm text-slate-800 dark:text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500 w-44 sm:w-56"
                  />
                  {searchQuery && (
                    <button
                      type="button"
                      onClick={clearSearchFilter}
                      aria-label="Clear event filter"
                      data-testid="activity-search-clear"
                      className="absolute right-1.5 text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 p-0.5"
                    >
                      <Icon name="close" size={14} />
                    </button>
                  )}
                </div>

                {/* Show technical details toggle */}
                <label className="flex items-center gap-2 text-sm text-slate-600 dark:text-slate-400 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    className="w-4 h-4 rounded border-slate-600 bg-slate-100 dark:bg-slate-800 text-blue-500 focus:ring-blue-500"
                    checked={showTechnical}
                    onChange={(e) => setShowTechnical(e.target.checked)}
                    data-testid="show-technical-toggle"
                  />
                  Show technical details
                </label>

                <select
                  value={eventCount}
                  onChange={(e) => setEventCount(Number(e.target.value))}
                  className="bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-md px-2 py-1 text-sm text-slate-700 dark:text-slate-300"
                >
                  <option value={50}>Last 50</option>
                  <option value={100}>Last 100</option>
                  <option value={200}>Last 200</option>
                  <option value={500}>Last 500</option>
                </select>

                <Button
                  variant="ghost"
                  size="sm"
                  icon="refresh"
                  onClick={() => fetchActivity()}
                >
                  Refresh
                </Button>

                <div className="relative" ref={moreMenuRef}>
                  <button
                    type="button"
                    onClick={() => setMoreMenuOpen((open) => !open)}
                    aria-label="More actions"
                    aria-haspopup="menu"
                    aria-expanded={moreMenuOpen}
                    data-testid="activity-more-menu-btn"
                    className="inline-flex items-center justify-center w-8 h-8 rounded-md text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-slate-100 transition-colors"
                  >
                    <Icon name="more_horiz" size={18} />
                  </button>
                  {moreMenuOpen && (
                    <div
                      role="menu"
                      aria-label="Activity actions"
                      data-testid="activity-more-menu"
                      className="absolute right-0 mt-1.5 w-60 rounded-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-lg py-1 z-30"
                    >
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          setMoreMenuOpen(false);
                          void handleDedupe();
                        }}
                        disabled={deduping}
                        data-testid="activity-cleanup-btn"
                        className="w-full flex items-start gap-2.5 px-3 py-2 text-left text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors disabled:opacity-50"
                      >
                        <Icon
                          name="auto_fix_high"
                          size={16}
                          className="mt-0.5 text-amber-600 dark:text-amber-400 shrink-0"
                        />
                        <div className="min-w-0">
                          <div className="text-sm font-medium text-slate-800 dark:text-slate-100">
                            {deduping ? "Cleaning..." : "Clean up"}
                          </div>
                          <div className="text-xs text-slate-500 dark:text-slate-400">
                            Remove duplicate entries
                          </div>
                        </div>
                      </button>
                    </div>
                  )}
                </div>
              </div>
            ) : undefined
          }
        />

        <PageExplainer
          description="A live timeline of everything you and your AI agents have done, with one-click undo for recent changes."
          className="mb-6"
        />

        <FilterTabs
          variant="underline"
          className="mb-6"
          activeId={tab}
          onChange={(id) => setTab(id as Tab)}
          items={[
            { id: "events", label: "Events" },
            { id: "transcripts", label: "Transcripts", testId: "transcripts-tab" },
            { id: "learned", label: "What I learned", testId: "learned-tab" },
            { id: "reminders", label: "Reminders", testId: "reminders-tab" },
          ]}
        />

        {undoBanner && tab === "events" && (
          <div
            role="status"
            data-testid="activity-undo-banner"
            className="flex items-center justify-between gap-3 text-sm text-emerald-800 dark:text-emerald-200 bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800 rounded-lg px-4 py-2.5 mb-4"
          >
            <div className="flex items-center gap-2 min-w-0">
              <Icon name="check_circle" size={16} className="shrink-0" />
              <span className="truncate">{undoBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setUndoBanner(null)}
              aria-label="Dismiss confirmation"
              className="min-h-[36px] px-2 text-xs text-emerald-700 dark:text-emerald-300 hover:underline shrink-0"
            >
              Dismiss
            </button>
          </div>
        )}

        {dedupeResult && tab === "events" && (
          <div className="text-xs text-amber-600 dark:text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded px-3 py-1.5 mb-4">
            {dedupeResult}
          </div>
        )}



        {/* Tab content */}
        {tab === "reminders" ? (
          <RemindersTab
            reminders={reminders}
            loading={remindersLoading}
            onSnooze={handleSnooze}
            snoozingId={snoozingId}
          />
        ) : tab === "learned" ? (
          <PatternPanel />
        ) : tab === "transcripts" ? (
          <Suspense fallback={<div className="text-slate-500 text-center py-12">Loading transcripts...</div>}>
            <Transcripts embedded />
          </Suspense>
        ) : (
          <div className="flex-1">
            {loading && rawEvents.length === 0 && recentTurns.length === 0 ? (
              <LoadingState variant="spinner" message="Loading activity..." />
            ) : totalVisible === 0 && normalizedFilter && (rawEvents.length > 0 || recentTurns.length > 0) ? (
              <EmptyState
                icon="search"
                title="No matching activity events"
                description="Try a different search term or clear the event filter."
                action={{ label: "Clear filter", onClick: clearSearchFilter }}
              />
            ) : totalVisible === 0 && !normalizedFilter && !showTechnical && hiddenHousekeepingCount > 0 ? (
              <EmptyState
                icon="history"
                title="No user activity yet"
                description={`${hiddenHousekeepingCount} routine system maintenance ${hiddenHousekeepingCount === 1 ? "event is" : "events are"} hidden.`}
                action={{
                  label: `Show system maintenance (${hiddenHousekeepingCount})`,
                  onClick: () => setShowSystemEvents(true),
                }}
              />
            ) : totalVisible === 0 ? (
              <EmptyState
                icon="history"
                title="Your activity will show up here as you work"
                description="Tasks you finish, agent runs, and file changes will appear here."
              />
            ) : (
              <>
                {showTechnical && (
                  <div className="mb-4 text-xs text-amber-600 dark:text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded px-3 py-1.5">
                    Showing all {rawEvents.length} raw events including internal system activity.
                  </div>
                )}
                {!showTechnical && housekeepingCount > 0 && (
                  <div
                    data-testid="system-maintenance-bar"
                    className="mb-4 flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-lg bg-slate-100/80 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-400"
                  >
                    <span>
                      {showSystemEvents
                        ? `Showing ${housekeepingCount} system maintenance ${housekeepingCount === 1 ? "event" : "events"}.`
                        : `${housekeepingCount} system maintenance ${housekeepingCount === 1 ? "event" : "events"} hidden.`}
                    </span>
                    <button
                      type="button"
                      onClick={() => setShowSystemEvents((prev) => !prev)}
                      data-testid="toggle-system-events"
                      className="font-medium text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white underline underline-offset-2 transition-colors"
                    >
                      {showSystemEvents
                        ? "Hide system maintenance"
                        : `Show system maintenance (${housekeepingCount})`}
                    </button>
                  </div>
                )}
                {displayGroups.map((group) => (
                  <DaySection
                    key={group.dateKey}
                    group={group}
                    expandedKeys={effectiveExpandedKeys}
                    onToggle={showTechnical ? () => {} : toggleKey}
                    disableBundling={showTechnical}
                    changesOpenKeys={changesOpenKeys}
                    changeCache={changeCache}
                    undoneRowIds={undoneRowIds}
                    onToggleChanges={handleToggleChanges}
                    onRequestUndo={handleRequestUndo}
                  />
                ))}
              </>
            )}
          </div>
        )}

        {pendingUndoTarget && (
          <UndoConfirmModal
            target={pendingUndoTarget}
            submitting={undoSubmitting}
            error={undoModalError}
            onCancel={() => {
              if (!undoSubmitting) {
                setPendingUndoTarget(null);
                setUndoModalError(null);
              }
            }}
            onConfirm={handleConfirmUndo}
          />
        )}
      </div>
    </PageShell>
  );
}
