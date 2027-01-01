import { NativeTasks } from "../components/NativeChatWork";
import { useState, useEffect, useCallback, useMemo, useRef, Fragment } from "react";
import { useWindowVirtualizer } from "@tanstack/react-virtual";
import { useSearchParams, useNavigate } from "react-router-dom";
import {
  DndContext,
  DragOverlay,
  PointerSensor,
  useSensor,
  useSensors,
  closestCenter,
  type DragStartEvent,
  type DragEndEvent,
} from "@dnd-kit/core";
import {
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
  arrayMove,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import Icon from "../components/Icon";
import PageShell from "../components/PageShell";
import { LoadingState, EmptyState, PageHeader, FilterTabs, Button, ErrorBanner } from "../components/ui";
import LabelsView from "../components/LabelsView";
import HealthCheckView from "../components/HealthCheckView";
import type { Label } from "../components/LabelsView";
import { api } from "../lib/api";
import { isDemoMode, useDemoMode } from "../lib/demoMode";
import { reportError } from '../lib/reportError';
import { onTasksChange } from "../lib/sidebarBus";
import TasksAuditModal from "../components/TasksAuditModal";
import PlanWavesPanel from "../components/PlanWavesPanel";
import RecurringTasksSection from "../components/RecurringTasksSection";
import type { StatusFilter as StatusPill, ClosedSortOrder, SortBy } from "./tasks/FilterDrawer";
// StatusFilter keeps the extended legacy set of single-select string values
// used by Tasks.tsx internal logic (all / shelved / week / recurring). The
// toolbar exposes the three real statuses (in_progress / open / closed)
// tracked via multi-select selectedStatuses below.
type StatusFilter = StatusPill | "all" | "shelved" | "week" | "recurring";
type TaskStatusKey = "in_progress" | "open" | "closed";

const TASK_STATUS_OPTIONS: { key: TaskStatusKey; label: string }[] = [
  { key: "in_progress", label: "In progress" },
  { key: "open", label: "Open" },
  { key: "closed", label: "Closed" },
];

const TASK_STATUS_LABELS: Record<TaskStatusKey, string> = {
  in_progress: "In progress",
  open: "Open",
  closed: "Closed",
};

// Statuses the user may set manually. in_progress is reserved for agents only.
export const USER_SELECTABLE_STATUSES = ["open", "closed"] as const;

import ConfirmModal from "../components/ConfirmModal";
import { ComprehensiveBuildPill } from "../components/ComprehensiveBuild";
import { NeedsClarityChip, type ReadinessCheck } from "../components/NeedsClarityChip";
import ReceiptPanel from "../components/ReceiptPanel";
import HandoffRuntimeModal from "../components/HandoffRuntimeModal";
import { ACTIVE_REPO_CHANGED_EVENT } from "../components/RepoSwitcher";
import { useAppStore } from "../stores/app";
import { useRunningAgentsStore } from "../stores/runningAgents";
import { isTerminalAgentStatus } from "../lib/agentUtils";
import { usePageRefresh } from "../hooks/usePullToRefresh";

interface RunningAgentLike {
  status?: string | null;
  task_id?: string | null;
  needle_id?: string | number | null;
  label?: string | null;
  build_state?: "running" | "queued" | null;
}

function deriveRunningAgentState(agents: readonly RunningAgentLike[]) {
  const next = new Set<string>();
  const nextBuildStates = new Map<string, "running" | "queued">();
  for (const a of agents) {
    if (isTerminalAgentStatus(a.status)) continue;
    if (a.task_id) next.add(a.task_id);
    if (a.needle_id) next.add(`→${a.needle_id}`);
    if (a.label) {
      const needleInLabel = a.label.match(/^[a-z_]+-(\d{3,6})-/);
      if (needleInLabel) next.add(`→${needleInLabel[1]}`);
      for (const tok of a.label.split(/[^A-Za-z0-9_-]+/)) {
        if (tok) next.add(tok);
      }
    }
    if (a.build_state && a.task_id) {
      nextBuildStates.set(a.task_id, a.build_state);
    }
  }
  return { next, nextBuildStates };
}

interface Task {
  id: string;
  title: string;
  priority: string;
  status: string;
  created_at: string;
  description?: string;
  tags?: string[];
  goal?: string | null;
  label_ids?: string[];
  auto_label_ids?: string[];
  // Strategic theme this task belongs to, from the org pillars list.
  // Null or absent means untagged, which renders exactly as before.
  pillar?: string | null;
  blocks?: string[];
  depends_on?: string[];
  unblocks?: number;
  closed_at?: string | null;
  closed_reason?: "completed" | "duplicate" | "archived" | null;
  // Claude Code session UUID this task is linked to. Populated by the
  // backend for auto-filed session tasks (the session's own row) and
  // for child tasks that were created during that session. null for
  // tasks with no session link.
  session_id?: string | null;
  // How many tasks were created during this session. Only meaningful
  // for the session's own row (session_id AND description starts with
  // 'session-task:'). Always 0 for child tasks.
  child_task_count?: number;
  // Free-text notes the user can attach to a task. Displayed inline
  // below the description and editable from the detail panel.
  notes?: string | null;
  // Relative path to a plan file if one exists for this needle.
  plan_path?: string | null;
  // Wave number assigned by the last wave-planning run (1-indexed). null when
  // no wave plan has been run yet.
  wave_number?: number | null;
  clear_to_build?: boolean;
  clear_to_build_checks?: ReadinessCheck[];
  needs_clarity?: boolean;
  effective_status?: string;
  repo_path?: string | null;
}

// A task is "active" (shown under the Open tab and counted in the
// open/P0/P1/P2 badges) if it is anything other than closed or shelved.
// ostk's state machine produces both "open" and "in_progress" for active
// work, and before this helper existed the page checked strictly
// for status === "open" so every in_progress task was invisible on
// the Tasks tab. See needle 277 for the regression context.
function isActiveTask(t: { status: string }): boolean {
  return t.status !== "closed" && t.status !== "shelved";
}

// Module-scoped so the memoized filter pipeline below can use it without
// depending on a per-render closure.
function isThisWeek(dateStr: string): boolean {
  const d = new Date(dateStr);
  const now = new Date();
  const weekAgo = new Date(now.getTime() - 7 * 24 * 60 * 60 * 1000);
  return d >= weekAgo;
}


interface BlockerTask {
  id: string;
  title: string;
  description?: string | null;
  priority?: string | null;
  status?: string | null;
}

interface Blocker {
  text: string;
  resolved: boolean;
  blocker_id?: string;
  blocker_task?: BlockerTask | null;
  explanation?: string | null;
}

interface TaskBriefing {
  task_id: string;
  priority: string;
  status: string;
  title: string;
  sphere: string | null;
  neighbors: string[];
  blocked_by: Blocker[];
  unblocks: string[];
  all_blockers_resolved: boolean;
  raw: string;
}

interface BriefingResponse {
  briefing: TaskBriefing;
}

interface TaskTrace {
  headline: string;
  specs: string[];
  drafts: string[];
  agentfiles: string[];
  depends_on: string[];
  blocks: string[];
  commits: string[];
}

interface TraceResponse {
  trace: TaskTrace;
}

interface TasksResponse {
  tasks: Task[];
  closed_count?: number;
  repo_path?: string | null;
}

interface LabelsResponse {
  labels: Label[];
}

const priorityStyles: Record<string, string> = {
  P0: "bg-red-500/15 text-red-600 dark:text-[#F87171] border border-red-500/25",
  P1: "bg-orange-500/15 text-orange-600 dark:text-orange-400 border border-orange-500/25",
  P2: "bg-slate-500/10 text-slate-500 dark:text-slate-400 border border-slate-300/60 dark:border-slate-700/60",
  P3: "bg-slate-500/5 text-slate-400 dark:text-slate-500 border border-slate-200/70 dark:border-slate-800/70",
};

const priorityDotColors: Record<string, string> = {
  P0: "bg-red-500 dark:bg-[#F87171]",
  P1: "bg-orange-500 dark:bg-orange-400",
  P2: "bg-slate-400 dark:bg-slate-500",
  P3: "bg-slate-300 dark:bg-slate-600",
};

const priorityLabels: Record<string, string> = {
  P0: "Urgent",
  P1: "High",
  P2: "Normal",
  P3: "Low",
};

const PRIORITIES = ["P0", "P1", "P2", "P3"] as const;

// Format a task ID consistently without doubling prefixes (e.g. "→3286" stays "→3286", "3286" becomes "#3286").
export function formatTaskNumber(id: string): string {
  if (!id) return "";
  if (id.startsWith("→") || id.startsWith("#")) return id;
  return `#${id}`;
}

// Shorten redundant inline full file paths in resting task titles so rows stay readable,
// while preserving the full title in tooltips, inline editing, and the expanded detail drawer.
export function formatRestingTaskTitle(title: string): string {
  if (!title) return title;
  // 1. Shorten absolute POSIX paths like /Users/foo/bar/src/pages/Tasks.tsx -> Tasks.tsx
  let cleaned = title.replace(
    /(^|[\s([{"'`])\/(?:Users|home|var|tmp|opt|etc|Volumes)\/[^\s)\]}"'`,;]+/g,
    (match, prefix: string) => {
      const pathPart = match.slice(prefix.length);
      const segments = pathPart.split("/").filter(Boolean);
      const base = segments[segments.length - 1];
      return base ? `${prefix}${base}` : match;
    }
  );
  // 2. Shorten deep relative file paths (3+ directory segments ending in a filename.ext), skipping URLs
  cleaned = cleaned.replace(
    /(^|[\s([{"'`])(?!https?:\/\/)(?:[A-Za-z0-9_.-]+\/){3,}([A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8})(?=[\s)\]}"'`,;:]|$)/g,
    (_match, prefix: string, filename: string) => `${prefix}${filename}`
  );
  return cleaned;
}

// Returns text up to (and including) the first sentence boundary ("." or ":").
// Used to show a short summary in the collapsed row; full text appears in the
// detail panel when the row is expanded.
export function getFirstSentence(text: string): string {
  const idx = text.search(/[.:]/)
  if (idx < 0) return text
  return text.slice(0, idx + 1).trim()
}

// First-paint cache (needle 299).
//
// Why this exists:
//   /tasks and /agents previously showed an empty "Loading..." state for
//   several seconds every time the user opened the pages cold. Fixing the
//   backend alone still left a blank first paint because the page rendered
//   empty until the fetch resolved. The render path measured under 300ms in
//   tests with fake latency, whereas in a real cold browser
//   the gap between mount and first data is whatever the slowest thing
//   in the pipeline takes: vite transform, JS parse, fetch, React
//   commit, StrictMode double mount.
//
// The fix:
//   Cache the last successful /tasks response in localStorage so the
//   VERY FIRST render on the next visit paints rows from that cache
//   instead of an empty state. The live fetch still fires in the
//   background and overwrites the cache when it arrives. Worst case
//   the user sees slightly stale rows for a fraction of a second before
//   they refresh. Best case they never see "Loading tasks..." again.
//
// The invariant, enforced by regression tests in Tasks.test.tsx:
//   Every page that fetches primary data on mount must paint real rows
//   within 300ms of render, seeded from localStorage if necessary.
const TASK_VIEW_KEY = "youros_tasks_view";
type TaskView = "list" | "board";
const TASK_VIEWS: { id: TaskView; icon: string; label: string }[] = [
  { id: "list", icon: "view_list", label: "List" },
  { id: "board", icon: "view_kanban", label: "Board" },
];

function readTaskView(): TaskView {
  if (isDemoMode()) return "list";
  try {
    return window.localStorage.getItem(TASK_VIEW_KEY) === "board" ? "board" : "list";
  } catch {
    return "list";
  }
}

const TASKS_CACHE_KEY = "myos.tasksCache.v1";

function tasksCacheKey(repoPath?: string | null): string {
  const trimmed = repoPath?.trim();
  return trimmed ? `${TASKS_CACHE_KEY}:${trimmed}` : TASKS_CACHE_KEY;
}

function readTasksCache(repoPath?: string | null): Task[] {
  if (isDemoMode()) return [];
  try {
    if (typeof window === "undefined" || !window.localStorage) return [];
    const raw = window.localStorage.getItem(tasksCacheKey(repoPath));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as Task[]) : [];
  } catch {
    return [];
  }
}

function writeTasksCache(tasks: Task[], repoPath?: string | null) {
  if (isDemoMode()) return;
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    window.localStorage.setItem(tasksCacheKey(repoPath), JSON.stringify(tasks));
  } catch {
    // Quota or serialization errors are not fatal. Skip the cache.
  }
}

function withRepoQuery(path: string, repoPath: string | null | undefined): string {
  const trimmed = repoPath?.trim();
  if (!trimmed) return path;
  const sep = path.includes("?") ? "&" : "?";
  return `${path}${sep}repo_path=${encodeURIComponent(trimmed)}`;
}

const OLD_TASK_DAYS = 90;

function isOldTask(task: Task): boolean {
  if (task.status !== "open") return false;
  const created = new Date(task.created_at).getTime();
  const now = Date.now();
  return now - created > OLD_TASK_DAYS * 24 * 60 * 60 * 1000;
}

interface SortableTaskWrapperProps {
  taskId: string;
  children: (dragHandleProps: React.HTMLAttributes<HTMLSpanElement>) => React.ReactNode;
}

function SortableTaskWrapper({ taskId, children }: SortableTaskWrapperProps) {
  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({ id: taskId });

  const style: React.CSSProperties = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.4 : 1,
  };

  return (
    <div ref={setNodeRef} style={style}>
      {children({ ...attributes, ...listeners })}
    </div>
  );
}

export default function Tasks() {
  const inputRef = useRef<HTMLInputElement>(null);
  const taskRowRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const focusParam = searchParams.get("focus");
  const focusAppliedRef = useRef(false);
  const focusClosedLookupRef = useRef<string | null>(null);

  const activeRepoPath = useAppStore((s) => s.activeRepoPath);
  const [loadedRepoPath, setLoadedRepoPath] = useState<string | null>(
    () => useAppStore.getState().activeRepoPath
  );
  const repoEpochRef = useRef(0);

  // Seed tasks from the localStorage cache on first mount so the
  // very first paint shows real rows instead of a blank "Loading..."
  // state. The live fetch still runs in useEffect and overwrites
  // this as soon as fresh data arrives. See needle 299.
  const [tasks, setTasks] = useState<Task[]>(() =>
    readTasksCache(useAppStore.getState().activeRepoPath)
  );
  const [serverClosedCount, setServerClosedCount] = useState<number | null>(null);
  const [labels, setLabels] = useState<Label[]>([]);
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled);
  const enterpriseRuntimeReady = useAppStore((s) => s.enterpriseRuntimeReady);
  const [selectedLabelId, setSelectedLabelId] = useState<string | null>(null);
  // Org theme list (spec S009 Track 0.2). Empty means no themes are
  // configured, so the theme filter stays hidden and nothing changes.
  const [orgPillars, setOrgPillars] = useState<string[]>([]);
  const [pillarFilter, setPillarFilter] = useState<string | null>(null);
  // Start in the non-loading state when we have cached rows to show,
  // otherwise start loading so the first-ever visit still renders the
  // "Loading tasks..." hint.
  const [loading, setLoading] = useState<boolean>(
    () => readTasksCache(useAppStore.getState().activeRepoPath).length === 0
  );
  const [newTaskTitle, setNewTaskTitle] = useState("");
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [handoffTask, setHandoffTask] = useState<Task | null>(null);
  const [detailTab, setDetailTab] = useState<"context" | "history" | "related">("context");
  const [briefing, setBriefing] = useState<TaskBriefing | null>(null);
  const [briefingLoading, setBriefingLoading] = useState(false);
  const [trace, setTrace] = useState<TaskTrace | null>(null);
  const [linkedContext, setLinkedContext] = useState<{
    emails: { id: string; subject: string; from: string; snippet: string }[];
    events: { id: string; summary: string; start: string }[];
    files: { id: string; name: string; mimeType: string; webViewLink: string }[];
  } | null>(null);
  const [linkedLoading, setLinkedLoading] = useState(false);
  const [traceLoading, setTraceLoading] = useState(false);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  // Multi-select status filter. An empty set (or all 3 selected) shows every
  // non-shelved task sorted by status priority (in_progress, open, closed).
  // The legacy statusFilter string is still used for shelved/week/recurring
  // views triggered by code paths that call setStatusFilter directly.
  const [selectedStatuses, setSelectedStatuses] = useState<Set<TaskStatusKey>>(() => new Set());
  const [statusDropdownOpen, setStatusDropdownOpen] = useState(false);
  const statusDropdownRef = useRef<HTMLDivElement | null>(null);
  const [closedSortOrder] = useState<ClosedSortOrder>("newest");
  const [sortBy, setSortBy] = useState<SortBy>("date-desc");
  // Agents currently running or queued. Keyed by task_id.
  const [runningAgentTaskIds, setRunningAgentTaskIds] = useState<Set<string>>(
    () => new Set()
  );
  // Real-time agent list from the app-level WS feed (useRunningAgentsFeed in App.tsx).
  const storeAgents = useRunningAgentsStore((s) => s.agents);
  // Build state per task_id: "running" | "queued", only set for tasks that
  // have a comprehensive build agent tracked in the build queue.
  const [buildStateByTaskId, setBuildStateByTaskId] = useState<
    Map<string, "running" | "queued">
  >(() => new Map());
  const [banner, setBanner] = useState<string | null>(null);
  const [openPriorityDropdown, setOpenPriorityDropdown] = useState<string | null>(null);
  const [openLabelDropdown, setOpenLabelDropdown] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<"tasks" | "labels" | "health">("tasks");
  const [taskView, setTaskView] = useState<TaskView>(readTaskView);
  const [openLinkDropdown, setOpenLinkDropdown] = useState<string | null>(null);
  const [linkTarget, setLinkTarget] = useState("");
  const [commitTaskId, setCommitTaskId] = useState<string | null>(null);
  const [commitMessage, setCommitMessage] = useState("");
  const [commitLoading, setCommitLoading] = useState(false);
  const [commitResult, setCommitResult] = useState<string | null>(null);
  const [autoLabelingTaskId, setAutoLabelingTaskId] = useState<string | null>(null);
  const [labelAllLoading, setLabelAllLoading] = useState(false);
  const [labelAllResult, setLabelAllResult] = useState<string | null>(null);
  const [activeDragId, setActiveDragId] = useState<string | null>(null);
  const [undoDelete, setUndoDelete] = useState<{
    task: Task;
    repoPath: string | null;
    timer: ReturnType<typeof setTimeout>;
  } | null>(null);
  const [closeError, setCloseError] = useState<string | null>(null);
  const [fetchError, setFetchError] = useState<string | null>(null);
  // IDs the user has clicked delete on but the 5s undo timer has not
  // fired yet. fetchTasks polls every 3s and the real DELETE only
  // fires on timer expiry, so without this guard the next poll hands
  // back the row we just optimistically removed and the task flashes
  // back into view for a second. The set is read only inside
  // fetchTasks so a ref (no re-render) is fine.
  const pendingDeleteIdsRef = useRef<Set<string>>(new Set());
  const [openActionMenu, setOpenActionMenu] = useState<string | null>(null);
  // Notes editing state for the detail panel context tab.
  const [notesValue, setNotesValue] = useState<string>("");
  const [notesSaving, setNotesSaving] = useState(false);
  const [notesSaved, setNotesSaved] = useState(false);
  // Tracks which row's "what is comprehensive build?" help popover is
  // open. Null when none. We track by task id so the popover is
  // anchored next to the right row.
  const [openBuildHelp, setOpenBuildHelp] = useState<string | null>(null);
  const [showNeedsClarity] = useState(false);
  const [pendingClaritySpawn, setPendingClaritySpawn] = useState<{
    taskId: string;
    spawnMode: SpawnMode;
    checks: ReadinessCheck[];
  } | null>(null);
  const buildHelpRef = useRef<HTMLDivElement | null>(null);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [auditModalOpen, setAuditModalOpen] = useState(false);
  const [wavesModalOpen, setWavesModalOpen] = useState(false);
  // task_id → wave number from the last planning run. Empty when never planned.
  const [waveAssignments, setWaveAssignments] = useState<Record<string, number>>({});
  // Inline title editing: which task row is in edit mode, the draft value,
  // and a ref to suppress the blur-save when Escape was just pressed.
  const [editingTaskId, setEditingTaskId] = useState<string | null>(null);
  const [editingTitleDraft, setEditingTitleDraft] = useState("");
  const titleEditCancelledRef = useRef(false);
  // Priority reason prompt: when a user changes priority, we show a small
  // input asking "Why?" before committing the change. The user can skip it.
  const [pendingPriorityChange, setPendingPriorityChange] = useState<{
    taskId: string;
    priority: string;
  } | null>(null);
  const [priorityReason, setPriorityReason] = useState("");
  const [showOverflowMenu, setShowOverflowMenu] = useState(false);
  const overflowMenuRef = useRef<HTMLDivElement | null>(null);
  const [deleteAllConfirmOpen, setDeleteAllConfirmOpen] = useState(false);
  const [deleteAllLoading, setDeleteAllLoading] = useState(false);
  const [showTasksHelp, setShowTasksHelp] = useState(false);
  const [newTaskModalOpen, setNewTaskModalOpen] = useState(false);
  const [modalTitle, setModalTitle] = useState("");
  const [modalDescription, setModalDescription] = useState("");
  const [modalPriority, setModalPriority] = useState<string>("P2");
  const [modalDepRelation, setModalDepRelation] = useState<"depends-on" | "blocks">("depends-on");
  const [modalDepTarget, setModalDepTarget] = useState("");
  const [modalSubmitting, setModalSubmitting] = useState(false);
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } })
  );

  const includesClosedStatus = selectedStatuses.has("closed");

  const fetchTasks = useCallback(async () => {
    // Do NOT flip loading back on while we have cached rows to show.
    // The cache seeded the first paint with real data, so refreshing
    // should happen silently in the background. The only time we
    // ever want the "Loading tasks..." hint is on the very first
    // ever visit when the cache is empty, and the initial useState
    // value handles that case.
    const requestEpoch = repoEpochRef.current;
    try {
      // The live /tasks endpoint is active-only by default so the 3s poll never
      // ships ~1400 closed needles. Only when the user explicitly selects the
      // Closed status do we ask the backend for closed rows. The default and All
      // views keep the lean active-only poll. (→2026 GROUP 2)
      const url = includesClosedStatus ? "/tasks?include_closed=true" : "/tasks";
      const res = await api.get<TasksResponse>(url);
      if (repoEpochRef.current !== requestEpoch) return;
      const resolvedRepoPath =
        typeof res.repo_path === "string" && res.repo_path.trim()
          ? res.repo_path.trim()
          : useAppStore.getState().activeRepoPath ?? null;
      const nextTasks = res.tasks ?? [];
      const pending = pendingDeleteIdsRef.current;
      const visible = pending.size === 0
        ? nextTasks
        : nextTasks.filter((t) => !pending.has(t.id));
      setLoadedRepoPath(resolvedRepoPath);
      setTasks(visible);
      setServerClosedCount(typeof res.closed_count === "number" ? res.closed_count : null);
      writeTasksCache(visible, resolvedRepoPath);
      setFetchError(null);
    } catch (e) {
      if (repoEpochRef.current !== requestEpoch) return;
      reportError('Failed to fetch tasks', e);
      setFetchError("Could not load tasks. Check your connection and try again.");
    } finally {
      if (repoEpochRef.current === requestEpoch) {
        setLoading(false);
      }
    }
  }, [includesClosedStatus]);

  const fetchLabels = useCallback(async () => {
    try {
      const res = await api.get<LabelsResponse>("/labels");
      setLabels(res.labels ?? []);
    } catch (e) {
      reportError('Failed to fetch labels', e);
    }
  }, []);


  const fetchBriefing = useCallback(async (taskId: string) => {
    setBriefingLoading(true);
    setBriefing(null);
    try {
      const res = await api.get<BriefingResponse>(`/tasks/${taskId}/briefing`);
      setBriefing(res.briefing ?? null);
    } catch (e) {
      reportError('Failed to fetch briefing', e);
    } finally {
      setBriefingLoading(false);
    }
  }, []);

  const fetchTrace = useCallback(async (taskId: string) => {
    setTraceLoading(true);
    setTrace(null);
    try {
      const res = await api.get<TraceResponse>(`/tasks/${taskId}/trace`);
      setTrace(res.trace ?? null);
    } catch (e) {
      reportError('Failed to fetch trace', e);
    } finally {
      setTraceLoading(false);
    }
  }, []);

  const fetchLinkedContext = useCallback(async (taskId: string) => {
    setLinkedLoading(true);
    setLinkedContext(null);
    try {
      const res = await api.get<{
        emails: { id: string; subject: string; from: string; snippet: string }[];
        events: { id: string; summary: string; start: string }[];
        files: { id: string; name: string; mimeType: string; webViewLink: string }[];
      }>(`/tasks/${taskId}/context`);
      setLinkedContext(res);
    } catch {
      // Silently fail. The Related tab just shows "No related items."
    } finally {
      setLinkedLoading(false);
    }
  }, []);

  const handleTaskClick = useCallback((taskId: string) => {
    if (selectedTaskId === taskId) {
      setSelectedTaskId(null);
      setBriefing(null);
      setTrace(null);
      setLinkedContext(null);
    } else {
      setSelectedTaskId(taskId);
      setDetailTab("context");
      fetchBriefing(taskId);
      fetchTrace(taskId);
      fetchLinkedContext(taskId);
      // Sync notes editor with the newly selected task's current notes value.
      const clicked = tasks.find(t => t.id === taskId);
      setNotesValue(clicked?.notes ?? "");
      setNotesSaved(false);
    }
  }, [selectedTaskId, tasks, fetchBriefing, fetchTrace, fetchLinkedContext]);

  const demoMode = useDemoMode();
  const prevDemoModeRef = useRef(demoMode);
  useEffect(() => {
    if (prevDemoModeRef.current === demoMode) return;
    prevDemoModeRef.current = demoMode;
    setTasks(readTasksCache(activeRepoPath));
    setTaskView(readTaskView());
    setSelectedTaskId(null);
    setLabels([]);
    void fetchTasks();
  }, [demoMode, activeRepoPath, fetchTasks]);

  useEffect(() => {
    const handleSessionSwitch = () => {
      repoEpochRef.current += 1;
      setTasks([]);
      setSelectedTaskId(null);
      setLabels([]);
      void fetchTasks();
    };
    window.addEventListener("youros-session-switch", handleSessionSwitch);
    return () => window.removeEventListener("youros-session-switch", handleSessionSwitch);
  }, [fetchTasks]);

  useEffect(() => {
    const handleActiveRepoChanged = (event: Event) => {
      repoEpochRef.current += 1;
      const custom = event as CustomEvent<{ path?: string | null }>;
      const nextRepoPath =
        typeof custom.detail?.path === "string" && custom.detail.path.trim()
          ? custom.detail.path.trim()
          : useAppStore.getState().activeRepoPath ?? null;

      setUndoDelete((prev) => {
        if (prev) {
          clearTimeout(prev.timer);
          const flushRepoPath = prev.task.repo_path ?? prev.repoPath ?? null;
          const flushedId = prev.task.id;
          api
            .delete(withRepoQuery(`/tasks/${flushedId}?source=user`, flushRepoPath))
            .catch(() => {})
            .finally(() => {
              pendingDeleteIdsRef.current.delete(flushedId);
            });
        }
        return null;
      });

      pendingDeleteIdsRef.current.clear();
      setLoadedRepoPath(nextRepoPath);
      const cached = readTasksCache(nextRepoPath);
      setTasks(cached);
      setLoading(cached.length === 0);
      setSelectedTaskId(null);
      setBriefing(null);
      setTrace(null);
      setLinkedContext(null);
      setHandoffTask(null);
      setEditingTaskId(null);
      setPendingPriorityChange(null);
      setPendingClaritySpawn(null);
      setCommitTaskId(null);
      setOpenActionMenu(null);
      setOpenPriorityDropdown(null);
      setOpenLabelDropdown(null);
      setOpenLinkDropdown(null);
      setOpenBuildHelp(null);
      setLabels([]);
      void fetchTasks();
      void fetchLabels();
    };
    window.addEventListener(ACTIVE_REPO_CHANGED_EVENT, handleActiveRepoChanged);
    return () => window.removeEventListener(ACTIVE_REPO_CHANGED_EVENT, handleActiveRepoChanged);
  }, [fetchTasks, fetchLabels]);

  useEffect(() => {
    fetchTasks();
    fetchLabels();
    // Load any previously saved wave assignments so task rows can show badges
    // without having to open the plan-waves panel first.
    api.get<{ assignments: Record<string, number> }>('/tasks/waves/assignments')
      .then((res) => setWaveAssignments(res.assignments ?? {}))
      .catch(() => { /* silent: no assignments yet */ });
  }, [fetchTasks, fetchLabels]);

  useEffect(() => {
    if (!enterpriseEnabled || !enterpriseRuntimeReady) {
      setOrgPillars([]);
      setPillarFilter(null);
      return;
    }
    let cancelled = false;
    api.get<{ job_roles: string[]; pillars: string[] }>('/enterprise/lists')
      .then((res) => {
        if (!cancelled) setOrgPillars(res.pillars ?? []);
      })
      .catch(() => {
        if (!cancelled) setOrgPillars([]);
      });
    return () => {
      cancelled = true;
    };
  }, [enterpriseEnabled, enterpriseRuntimeReady]);

  // Poll running agents every 3s to drive the per-row in-progress indicator
  // (needle: no live feedback that the agent is working on a task). The
  // endpoint returns {agents: [...]}; we extract any agent whose status is
  // non-terminal (running / queued / starting) and whose label or task_id
  // references a task id we already know about.
  useEffect(() => {
    let cancelled = false;
    const refreshAgents = async () => {
      try {
        const resp = await api.get("/agents") as {
          agents?: RunningAgentLike[];
        };
        if (cancelled) return;
        const { next, nextBuildStates } = deriveRunningAgentState(resp?.agents ?? []);
        setRunningAgentTaskIds(next);
        setBuildStateByTaskId(nextBuildStates);
      } catch {
        // silent; /agents may not exist in some test harnesses.
      }
    };
    refreshAgents();
    const interval = setInterval(() => {
      if (!document.hidden) refreshAgents();
    }, 30000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, []);

  // Real-time fast path: re-derive runningAgentTaskIds from the app-level
  // running agents store (populated by useRunningAgentsFeed -> /ws/agents/state).
  // Fires within milliseconds of a WS delta instead of waiting up to 3s for
  // the HTTP poll above. The HTTP poll remains as a safety-net when WS drops.
  useEffect(() => {
    const { next, nextBuildStates } = deriveRunningAgentState(storeAgents);
    // Functional updater: return prev when contents are identical so React
    // skips the re-render. Without this guard, every storeAgents reference
    // change (e.g. the 2s fallback poll in useRunningAgentsFeed) produces a
    // new Set/Map object -> Object.is fails -> infinite render loop (->1730).
    setRunningAgentTaskIds(prev => {
      if (prev.size === next.size && [...next].every(id => prev.has(id))) return prev;
      return next;
    });
    setBuildStateByTaskId(prev => {
      if (
        prev.size === nextBuildStates.size &&
        [...nextBuildStates.entries()].every(([k, v]) => prev.get(k) === v)
      ) return prev;
      return nextBuildStates;
    });
  }, [storeAgents]);

  // Live updates for new tasks. Two channels:
  //
  //  1. sidebarBus: any frontend-initiated task mutation (POST /tasks, close,
  //     reorder, delete, quick-spawn, Calendar add, Slack reply-to-task, etc.)
  //     goes through api.ts which calls bumpTasks() on success. Subscribing
  //     here means the Tasks page refetches within milliseconds of the user
  //     clicking "Add task" anywhere in the app.
  //
  //  2. Safety-net poll every 3 s: backend-initiated creations (AC fallback,
  //     builders, session-task auto-file) never touch the frontend api wrapper
  //     and therefore never bump the bus. Without a poll they would stay
  //     invisible until the user manually navigated away and back. 3 s keeps
  //     the page feeling live without hammering the API.
  useEffect(() => {
    const off = onTasksChange(() => {
      fetchTasks();
    });
    const interval = setInterval(() => {
      if (!document.hidden) fetchTasks();
    }, 3000);
    return () => {
      off();
      clearInterval(interval);
    };
  }, [fetchTasks]);

  // Deep-link handler: when ?focus=<id> is in the URL, auto-select that task,
  // switch to the correct tab if needed, scroll it into view, then clear the
  // query param so a page refresh will not keep re-scrolling.
  useEffect(() => {
    if (!focusParam) return;
    if (focusAppliedRef.current) return;
    if (tasks.length === 0) return;

    const match = tasks.find((t) => t.id === focusParam);
    if (!match) {
      // The normal list leaves out closed tasks. Look there once, and only
      // switch to the Closed view when the task really is in it.
      if (focusClosedLookupRef.current === focusParam) return;
      focusClosedLookupRef.current = focusParam;
      api
        .get<TasksResponse>("/tasks?include_closed=true")
        .then((res) => {
          if ((res.tasks ?? []).some((t) => t.id === focusParam && t.status === "closed")) {
            setSelectedStatuses(new Set(["closed"]));
          }
        })
        .catch((e) => reportError("Failed to look up closed task", e));
      return;
    }

    focusAppliedRef.current = true;

    // Make sure we are on the Tasks list (not Labels, Health or the board)
    setActiveTab("tasks");
    setTaskView("list");

    // Make sure the task is visible under the current status filter. If the
    // focused task is closed or shelved but the current filter hides it, switch.
    // "all" shows everything, so no switch needed.
    // "This week" and "Recurring" can hide it too, so go back to everything.
    setStatusFilter(match.status === "shelved" ? "shelved" : "all");
    // Always switch to the status that frames the focused task so the user
    // sees the relevant context (e.g. deep-linking a closed task shows the
    // closed view, not everything).
    if (match.status === "closed") {
      setSelectedStatuses(new Set(["closed"]));
    } else if (runningAgentTaskIds.has(match.id)) {
      setSelectedStatuses(new Set(["in_progress"]));
    } else if (isActiveTask(match)) {
      setSelectedStatuses(new Set(["open"]));
    }

    // Expand the briefing for this task.
    setSelectedTaskId(match.id);
    setDetailTab("context");
    fetchBriefing(match.id);
    fetchTrace(match.id);

    // Scroll the row into view once the DOM has rendered it.
    setTimeout(() => {
      const node = taskRowRefs.current[match.id];
      if (node && typeof node.scrollIntoView === "function") {
        node.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }, 60);

    // Clear the query param so a refresh will not re-apply this.
    const next = new URLSearchParams(searchParams);
    next.delete("focus");
    setSearchParams(next, { replace: true });
  }, [focusParam, tasks, statusFilter, fetchBriefing, fetchTrace, searchParams, setSearchParams]);

  /** A card opens the task in the list, where everything about it can be changed. */
  const openFromBoard = (id: string) => {
    focusAppliedRef.current = false;
    const next = new URLSearchParams(searchParams);
    next.set("focus", id);
    setSearchParams(next, { replace: true });
  };

  // Listen for quick-add-task event from TopBar
  useEffect(() => {
    const handler = () => {
      setActiveTab("tasks");
      inputRef.current?.focus();
    };
    window.addEventListener('myos-quick-add-task', handler);
    return () => window.removeEventListener('myos-quick-add-task', handler);
  }, []);

  // Handle ?new=1 URL param (fired by keyboard shortcut 'n' in Layout.tsx)
  useEffect(() => {
    if (searchParams.get("new") !== "1") return;
    setActiveTab("tasks");
    setTimeout(() => inputRef.current?.focus(), 50);
    const next = new URLSearchParams(searchParams);
    next.delete("new");
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  // Close dropdowns when clicking outside
  useEffect(() => {
    if (!openPriorityDropdown && !openLabelDropdown && !openLinkDropdown && !openActionMenu) return;
    const handleClick = () => {
      setOpenPriorityDropdown(null);
      setOpenLabelDropdown(null);
      setOpenLinkDropdown(null);
      setOpenActionMenu(null);
      setOpenBuildHelp(null);
    };
    document.addEventListener("click", handleClick);
    return () => document.removeEventListener("click", handleClick);
  }, [openPriorityDropdown, openLabelDropdown, openLinkDropdown, openActionMenu]);

  // Overflow menu closes on outside click.
  useEffect(() => {
    if (!showOverflowMenu) return;
    const handleMouseDown = (e: MouseEvent) => {
      if (overflowMenuRef.current && !overflowMenuRef.current.contains(e.target as Node)) {
        setShowOverflowMenu(false);
      }
    };
    document.addEventListener("mousedown", handleMouseDown);
    return () => document.removeEventListener("mousedown", handleMouseDown);
  }, [showOverflowMenu]);

  // Status filter dropdown closes on outside click or Escape.
  useEffect(() => {
    if (!statusDropdownOpen) return;
    const handleMouseDown = (e: MouseEvent) => {
      if (statusDropdownRef.current && !statusDropdownRef.current.contains(e.target as Node)) {
        setStatusDropdownOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setStatusDropdownOpen(false);
      }
    };
    document.addEventListener("mousedown", handleMouseDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleMouseDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [statusDropdownOpen]);

  // "What is comprehensive build?" help popover closes on outside click
  // and on Escape. Uses a ref so clicks inside the popover itself do
  // not dismiss it. See needle 295 for the plain-language help copy.
  useEffect(() => {
    if (!openBuildHelp) return;
    const handleMouseDown = (e: MouseEvent) => {
      if (buildHelpRef.current && !buildHelpRef.current.contains(e.target as Node)) {
        setOpenBuildHelp(null);
      }
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpenBuildHelp(null);
      }
    };
    document.addEventListener("mousedown", handleMouseDown);
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("mousedown", handleMouseDown);
      document.removeEventListener("keydown", handleKey);
    };
  }, [openBuildHelp]);

  const resolveMutationRepoPath = useCallback(
    (taskOrId?: Task | string | null): string | null => {
      const taskObj =
        typeof taskOrId === "string"
          ? tasks.find((t) => t.id === taskOrId) ?? null
          : taskOrId ?? null;
      const candidate = taskObj?.repo_path ?? loadedRepoPath ?? activeRepoPath ?? null;
      return candidate && candidate.trim() ? candidate.trim() : null;
    },
    [tasks, loadedRepoPath, activeRepoPath]
  );

  const surfaceProjectSwitchError = useCallback(
    (err: unknown): boolean => {
      const detail =
        (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      const msg =
        typeof detail === "string"
          ? detail
          : (err as { message?: string })?.message ?? "";
      if (
        (err as { status?: number })?.status === 409 &&
        msg.includes("You switched projects")
      ) {
        setBanner("You switched projects. Refresh and try again.");
        setTimeout(() => setBanner(null), 5000);
        void fetchTasks();
        return true;
      }
      return false;
    },
    [fetchTasks]
  );

  const addTask = async () => {
    const title = newTaskTitle.trim();
    if (!title) return;
    const repoPath = resolveMutationRepoPath();
    try {
      await api.post(
        withRepoQuery("/tasks", repoPath),
        repoPath ? { title, priority: "P1", repo_path: repoPath } : { title, priority: "P1" }
      );
      setNewTaskTitle("");
      await fetchTasks();
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to add task', e);
    }
  };

  const createFullTask = async () => {
    const title = modalTitle.trim();
    if (!title || modalSubmitting) return;
    const repoPath = resolveMutationRepoPath();
    setModalSubmitting(true);
    try {
      const payload: {
        title: string;
        priority: string;
        description?: string;
        repo_path?: string;
      } = {
        title,
        priority: modalPriority,
      };
      const trimmedDesc = modalDescription.trim();
      if (trimmedDesc) {
        payload.description = trimmedDesc;
      }
      if (repoPath) {
        payload.repo_path = repoPath;
      }
      const res = await api.post<{ task_id?: string | null }>(
        withRepoQuery("/tasks", repoPath),
        payload
      );
      let linkFailed = false;
      const depRaw = modalDepTarget.trim();
      if (depRaw && res?.task_id) {
        const cleanTarget = depRaw.replace(/^#/, "");
        const normalizedTarget = cleanTarget.startsWith("→")
          ? cleanTarget
          : tasks.some((t) => t.id === cleanTarget)
          ? cleanTarget
          : `→${cleanTarget.replace(/^0+/, "").padStart(3, "0")}`;
        try {
          await api.post(
            `/tasks/${res.task_id}/link`,
            repoPath
              ? { target: normalizedTarget, relation: modalDepRelation, repo_path: repoPath }
              : { target: normalizedTarget, relation: modalDepRelation }
          );
        } catch (linkErr) {
          linkFailed = true;
          reportError("Failed to link task dependency", linkErr);
        }
      }
      setModalTitle("");
      setModalDescription("");
      setModalPriority("P2");
      setModalDepRelation("depends-on");
      setModalDepTarget("");
      setNewTaskModalOpen(false);
      await fetchTasks();
      if (linkFailed) {
        setBanner("Task created, but the dependency link could not be saved.");
        setTimeout(() => setBanner(null), 5000);
      }
    } catch (e) {
      reportError("Failed to create task", e);
      if (!surfaceProjectSwitchError(e)) {
        setBanner("Could not create the task. Please try again.");
        setTimeout(() => setBanner(null), 4000);
      }
    } finally {
      setModalSubmitting(false);
    }
  };

  const focusAndScrollToTask = useCallback((targetId: string) => {
    const bare = targetId.replace(/^[#→]/, "");
    const match = tasks.find(
      (t) =>
        t.id === targetId ||
        t.id === bare ||
        t.id === `→${bare}` ||
        t.id.replace(/^[#→]/, "") === bare
    );
    if (!match) return;
    setActiveTab("tasks");
    setTaskView("list");
    if (match.status === "closed" && !selectedStatuses.has("closed") && selectedStatuses.size > 0) {
      setSelectedStatuses(new Set());
    }
    setSelectedTaskId(match.id);
    setDetailTab("context");
    fetchBriefing(match.id);
    fetchTrace(match.id);
    fetchLinkedContext(match.id);
    setNotesValue(match.notes ?? "");
    setNotesSaved(false);
    setTimeout(() => {
      const node = taskRowRefs.current[match.id];
      if (node && typeof node.scrollIntoView === "function") {
        node.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }, 60);
  }, [tasks, selectedStatuses, fetchBriefing, fetchTrace, fetchLinkedContext]);

  const closeTask = async (id: string) => {
    const repoPath = resolveMutationRepoPath(id);
    try {
      await api.post(withRepoQuery(`/tasks/${id}/close?source=user`, repoPath));
      await fetchTasks();
    } catch (e: unknown) {
      reportError('Failed to close task', e);
      const msg =
        (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
        "Couldn't close the task. Please try again.";
      setCloseError(msg);
      setTimeout(() => setCloseError(null), 5000);
    }
  };

  const reopenTask = async (id: string) => {
    const repoPath = resolveMutationRepoPath(id);
    try {
      await api.post(withRepoQuery(`/tasks/${id}/reopen`, repoPath));
      await fetchTasks();
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to reopen task', e);
    }
  };

  const shelveTask = async (id: string) => {
    const repoPath = resolveMutationRepoPath(id);
    try {
      setTasks((prev) =>
        prev.map((t) => (t.id === id ? { ...t, status: "shelved" } : t))
      );
      setOpenActionMenu(null);
      await api.post(withRepoQuery(`/tasks/${id}/shelve`, repoPath));
      await fetchTasks();
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to pause task', e);
      await fetchTasks();
    }
  };

  const unshelveTask = async (id: string) => {
    const repoPath = resolveMutationRepoPath(id);
    try {
      setTasks((prev) =>
        prev.map((t) => (t.id === id ? { ...t, status: "open" } : t))
      );
      setOpenActionMenu(null);
      await api.post(withRepoQuery(`/tasks/${id}/unshelve`, repoPath));
      await fetchTasks();
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to resume task', e);
      await fetchTasks();
    }
  };

  const deleteTask = (id: string) => {
    // Cancel any previous pending delete and flush it immediately while keeping
    // its ID in pendingDeleteIdsRef until the DELETE request settles.
    if (undoDelete) {
      const flushedId = undoDelete.task.id;
      const flushRepoPath = undoDelete.task.repo_path ?? undoDelete.repoPath ?? null;
      clearTimeout(undoDelete.timer);
      api
        .delete(withRepoQuery(`/tasks/${flushedId}?source=user`, flushRepoPath))
        .catch(() => {})
        .finally(() => {
          pendingDeleteIdsRef.current.delete(flushedId);
        });
    }

    const task = tasks.find((t) => t.id === id);
    if (!task) return;
    const targetRepoPath = resolveMutationRepoPath(task);

    // Optimistically remove from UI
    if (selectedTaskId === id) {
      setSelectedTaskId(null);
      setBriefing(null);
      setTrace(null);
    }
    setTasks((prev) => prev.filter((t) => t.id !== id));
    pendingDeleteIdsRef.current.add(id);

    // Start a 5-second timer before actually deleting
    const timer = setTimeout(() => {
      const timerRepoPath = task.repo_path ?? targetRepoPath;
      api.delete(withRepoQuery(`/tasks/${id}?source=user`, timerRepoPath))
        .catch((e) => {
          surfaceProjectSwitchError(e);
          reportError('Failed to delete task', e);
        })
        .finally(() => {
          pendingDeleteIdsRef.current.delete(id);
        });
      setUndoDelete(null);
    }, 5000);

    setUndoDelete({ task, repoPath: targetRepoPath, timer });
  };

  const handleUndo = () => {
    if (!undoDelete) return;
    clearTimeout(undoDelete.timer);
    pendingDeleteIdsRef.current.delete(undoDelete.task.id);
    setTasks((prev) => [...prev, undoDelete.task]);
    setUndoDelete(null);
  };

  const updatePriority = async (id: string, priority: string) => {
    // Show a small "Why?" prompt so the reason can be logged. The user
    // can skip it (commits without a reason) or type a short note.
    setOpenPriorityDropdown(null);
    setPendingPriorityChange({ taskId: id, priority });
    setPriorityReason("");
  };

  const commitPriorityChange = async (skip?: boolean) => {
    if (!pendingPriorityChange) return;
    const { taskId, priority } = pendingPriorityChange;
    const reason = skip ? undefined : priorityReason.trim() || undefined;
    const repoPath = resolveMutationRepoPath(taskId);
    setPendingPriorityChange(null);
    setPriorityReason("");
    try {
      setTasks((prev) =>
        prev.map((t) => (t.id === taskId ? { ...t, priority } : t))
      );
      await api.patch(
        `/tasks/${taskId}`,
        repoPath ? { priority, reason, repo_path: repoPath } : { priority, reason }
      );
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to update priority', e);
      await fetchTasks();
    }
  };

  const updateTaskTitle = async (taskId: string, newTitle: string) => {
    const trimmed = newTitle.trim();
    setEditingTaskId(null);
    if (!trimmed) {
      setBanner("Title can't be empty.");
      setTimeout(() => setBanner(null), 3000);
      return;
    }
    const prev = tasks.find((t) => t.id === taskId)?.title ?? "";
    if (trimmed === prev) return;
    const repoPath = resolveMutationRepoPath(taskId);
    setTasks((ts) => ts.map((t) => (t.id === taskId ? { ...t, title: trimmed } : t)));
    try {
      await api.patch(
        `/tasks/${taskId}`,
        repoPath ? { title: trimmed, repo_path: repoPath } : { title: trimmed }
      );
    } catch (e) {
      reportError('Failed to update title', e);
      setTasks((ts) => ts.map((t) => (t.id === taskId ? { ...t, title: prev } : t)));
      if (!surfaceProjectSwitchError(e)) {
        setBanner("Couldn't save the title. Try again.");
        setTimeout(() => setBanner(null), 4000);
      }
    }
  };

  const assignLabel = async (taskId: string, labelId: string) => {
    const repoPath = resolveMutationRepoPath(taskId);
    try {
      await api.post(withRepoQuery(`/tasks/${taskId}/labels/${labelId}`, repoPath));
      // Optimistic update
      setTasks((prev) =>
        prev.map((t) =>
          t.id === taskId
            ? { ...t, label_ids: [...(t.label_ids || []), labelId] }
            : t
        )
      );
      setOpenLabelDropdown(null);
      fetchLabels(); // Refresh label counts
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to assign label', e);
    }
  };

  const removeLabel = async (taskId: string, labelId: string) => {
    const repoPath = resolveMutationRepoPath(taskId);
    try {
      await api.delete(withRepoQuery(`/tasks/${taskId}/labels/${labelId}`, repoPath));
      // Optimistic update
      setTasks((prev) =>
        prev.map((t) =>
          t.id === taskId
            ? { ...t, label_ids: (t.label_ids || []).filter((id) => id !== labelId) }
            : t
        )
      );
      fetchLabels(); // Refresh label counts
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to remove label', e);
    }
  };

  const handleCommit = async (taskId: string) => {
    const msg = commitMessage.trim();
    if (!msg) return;
    const repoPath = resolveMutationRepoPath(taskId);
    setCommitLoading(true);
    setCommitResult(null);
    try {
      const res = await api.post<{ result: string }>(
        `/tasks/${taskId}/commit`,
        repoPath ? { message: msg, repo_path: repoPath } : { message: msg }
      );
      setCommitResult(res.result ?? "Saved.");
      setCommitMessage("");
      // Refresh trace if open (to show the new commit)
      if (selectedTaskId === taskId) {
        fetchTrace(taskId);
      }
    } catch (e) {
      if (!surfaceProjectSwitchError(e)) {
        setCommitResult("Something went wrong. Please try again.");
      }
      reportError('Failed to commit', e);
    } finally {
      setCommitLoading(false);
    }
  };


  const linkTask = async (sourceId: string, relation: string, targetId: string) => {
    const repoPath = resolveMutationRepoPath(sourceId);
    try {
      await api.post(
        `/tasks/${sourceId}/link`,
        repoPath
          ? { target: targetId, relation, repo_path: repoPath }
          : { target: targetId, relation }
      );
      setOpenLinkDropdown(null);
      setLinkTarget("");
      await fetchTasks();
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to link tasks', e);
    }
  };

  const unlinkTask = async (sourceId: string, relation: string, targetId: string) => {
    const repoPath = resolveMutationRepoPath(sourceId);
    try {
      await api.delete(
        withRepoQuery(`/tasks/${sourceId}/link?target=${targetId}&relation=${relation}`, repoPath)
      );
      await fetchTasks();
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to unlink tasks', e);
    }
  };

  const autoLabelTask = async (taskId: string) => {
    const repoPath = resolveMutationRepoPath(taskId);
    setAutoLabelingTaskId(taskId);
    try {
      const res = await api.post<{ label_ids: string[] }>(
        withRepoQuery(`/tasks/${taskId}/labels/auto`, repoPath)
      );
      setTasks((prev) =>
        prev.map((t) =>
          t.id === taskId ? { ...t, label_ids: res.label_ids ?? t.label_ids } : t
        )
      );
      fetchLabels();
    } catch (e: unknown) {
      if (!surfaceProjectSwitchError(e)) {
        const msg = (e as { message?: string })?.message || '';
        setBanner(msg.includes('API key') ? msg : 'Auto-labeling failed.');
        setTimeout(() => setBanner(null), 5000);
      }
    } finally {
      setAutoLabelingTaskId(null);
    }
  };

  const labelAllTasks = async () => {
    const repoPath = resolveMutationRepoPath();
    setLabelAllLoading(true);
    setLabelAllResult(null);
    try {
      const res = await api.post<{ processed: number; labeled: number; total_open: number }>(
        withRepoQuery("/tasks/backfill-labels", repoPath)
      );
      // UAT item 10: `labeled === 0` is ambiguous. It happens both when every
      // task already had labels AND when we processed unlabeled tasks but found
      // no matching label for any of them. The old copy always said "All tasks
      // already labeled", which was wrong (and confusing) in the second case.
      // Use `processed` to tell the two apart and never claim tasks are labeled
      // when they are not.
      const processed = res.processed ?? 0;
      const labeled = res.labeled ?? 0;
      const totalOpen = res.total_open ?? 0;
      let resultMsg: string;
      if (labeled > 0) {
        resultMsg = `Labeled ${labeled} task${labeled === 1 ? "" : "s"}.`;
        const missed = processed - labeled;
        if (missed > 0) resultMsg += ` ${missed} had no matching label yet.`;
      } else if (processed > 0) {
        resultMsg = `No matching labels for ${processed} task${processed === 1 ? "" : "s"}. Add a few labels first, then try again.`;
      } else if (totalOpen > 0) {
        resultMsg = "Every open task already has labels.";
      } else {
        resultMsg = "No open tasks to label.";
      }
      setLabelAllResult(resultMsg);
      await fetchTasks();
      fetchLabels();
    } catch (e: unknown) {
      const msg = (e as { message?: string })?.message || '';
      setLabelAllResult(msg.includes('API key') ? msg : 'Something went wrong. Please try again.');
    } finally {
      setLabelAllLoading(false);
      setTimeout(() => setLabelAllResult(null), 5000);
    }
  };

  // "plan" keeps the old one-shot plan agent.
  // "comprehensive" runs the full build pattern: plan, build, write tests,
  // run tests, run pytest and tsc, only report done when everything is green.
  //
  // The backend accepts template="comprehensive" as the primary name
  // and template="saa" as a backwards-compatible alias.
  // We post "comprehensive" from the UI to keep telemetry clean.
  type SpawnMode = "plan" | "comprehensive" | "quick";

  const spawnAgentForTask = async (taskId: string, mode: SpawnMode, opts?: { bulk?: boolean }) => {
    const task = tasks.find((t) => t.id === taskId);
    if (!task) return;
    const isBulk = opts?.bulk === true;
    // Bulk callers already set actionLoading("bulk") for the whole run; don't
    // let a per-task spawn clobber that sentinel (→2881 disabled-state fix).
    if (!isBulk) setActionLoading(taskId);
    try {
      let prompt: string;
      let namePrefix: string;
      let bannerLabel: string;
      // Build-mode spawns route to isolation="worktree" because their prompts
      // contain edit verbs ("implement"). The server rejects locks:["*"] for
      // worktree spawns, because the wildcard is the read-only opt-out only.
      // Plan-mode spawns have no edit verbs so they get isolation="none" where
      // locks:["*"] is the correct opt-out. Use a task-specific lock so
      // parallel spawns for different tasks never conflict with each other,
      // while a duplicate spawn for the same task still gets 409.
      const BUILD_LOCKS = [`tasks/${taskId}`];

      const repoPath = resolveMutationRepoPath(task);
      const body: {
        name: string;
        prompt: string;
        model: string;
        budget: number;
        template?: string;
        task_id: string;
        locks: string[];
        isolation?: string;
        read_only?: boolean;
        repo_path?: string;
      } = {
        name: "",
        prompt: "",
        model: "sonnet",
        budget: 2.0,
        task_id: taskId,
        locks: [],
        ...(repoPath ? { repo_path: repoPath } : {}),
      };

      if (mode === "plan") {
        prompt = `Create a detailed plan for this task: "${task.title}". Break it down into steps, identify risks, and estimate effort.`;
        namePrefix = "plan";
        bannerLabel = "Plan";
        body.locks = ["*"];
        body.isolation = "none";
        body.read_only = true;
      } else if (mode === "comprehensive") {
        prompt = `Implement this task: "${task.title}". Follow the comprehensive build pattern. Plan the approach, build the solution, write tests, run them, and only report done when everything is green.`;
        namePrefix = "implement";
        bannerLabel = "Comprehensive build";
        body.template = "comprehensive";
        body.locks = BUILD_LOCKS;
      } else {
        prompt = `Implement this task: "${task.title}".`;
        namePrefix = "implement";
        bannerLabel = "Quick build";
        body.locks = BUILD_LOCKS;
      }

      body.name = `${namePrefix}-${taskId.replace(/[^a-zA-Z0-9]/g, "")}`;
      body.prompt = prompt;

      const spawnRes = await api.post<{ build_state?: string }>("/agents/spawn", body);
      if (spawnRes?.build_state === "queued") {
        setBanner(`Queued. This build will start automatically when the current one finishes.`);
        setRunningAgentTaskIds(prev => {
          const next = new Set(prev);
          next.add(taskId);
          return next;
        });
        setBuildStateByTaskId(prev => new Map([...prev, [taskId, "queued" as const]]));
      } else {
        setBanner(`${bannerLabel} started for "${task.title}".`);
      }
      setTimeout(() => setBanner(null), 4000);
    } catch (e) {
      reportError(`Failed to spawn ${mode} agent`, e);
      const label = mode === "plan" ? "plan" : mode === "comprehensive" ? "Comprehensive build" : "Quick build";
      const detail =
        e != null &&
        typeof e === 'object' &&
        (e as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
      const isLockConflict =
        (e as { status?: number })?.status === 409 &&
        typeof detail === 'object' &&
        detail !== null &&
        (detail as { error?: string }).error === 'lock_conflict';
      if (isLockConflict) {
        const heldBy = (detail as { conflicts?: Array<{ held_by_spawn?: string }> }).conflicts?.[0]?.held_by_spawn;
        setBanner(
          heldBy
            ? `Another build (${heldBy}) is editing some of the same files. Wait for it to finish, then try again.`
            : `Another build is already running on the same files. Wait for it to finish, then try again.`
        );
      } else {
        setBanner(`Could not start ${label}. Please try again.`);
      }
      setTimeout(() => setBanner(null), 4000);
    } finally {
      if (!isBulk) setActionLoading(null);
      setOpenActionMenu(null);
      setOpenBuildHelp(null);
    }
  };


  // Gate spawn through clarity check. Shows modal if task needs clarity, otherwise spawns directly.
  const handleSpawnWithGate = (taskId: string, mode: SpawnMode) => {
    const task = tasks.find((t) => t.id === taskId);
    if (task?.needs_clarity) {
      setPendingClaritySpawn({ taskId, spawnMode: mode, checks: task.clear_to_build_checks ?? [] });
      return;
    }
    spawnAgentForTask(taskId, mode);
  };

  // "Spawn agents for all" in the overflow menu (→2952). Starts a
  // comprehensive build for every task currently visible, skipping tasks
  // that are closed, already have an agent running or queued, or carry
  // the "personal" label. Replaces the old checkbox-selection bulk menu.
  const spawnAllAction = async () => {
    const personalLabelIds = new Set(
      labels.filter((l) => l.name.trim().toLowerCase() === "personal").map((l) => l.id)
    );
    const eligibleIds: string[] = [];
    let skipped = 0;
    for (const t of filteredTasks) {
      const hasPersonalLabel = (t.label_ids || []).some((id) => personalLabelIds.has(id));
      if (t.status === "closed" || runningAgentTaskIds.has(t.id) || hasPersonalLabel) {
        skipped += 1;
        continue;
      }
      eligibleIds.push(t.id);
    }
    if (eligibleIds.length === 0) {
      setBanner(
        skipped > 0
          ? `Nothing to start. Skipped ${skipped} task${skipped === 1 ? "" : "s"} (closed, already running, or personal).`
          : "No tasks to start."
      );
      setTimeout(() => setBanner(null), 4000);
      return;
    }
    setActionLoading("bulk");
    try {
      for (const id of eligibleIds) {
        await spawnAgentForTask(id, "comprehensive", { bulk: true });
      }
      setBanner(
        `Started builds for ${eligibleIds.length} task${eligibleIds.length === 1 ? "" : "s"}.` +
          (skipped > 0 ? ` Skipped ${skipped}.` : "")
      );
      setTimeout(() => setBanner(null), 5000);
    } finally {
      setActionLoading(null);
    }
  };

  const reorderTask = async (taskId: string, newPriority: string, position: number) => {
    const repoPath = resolveMutationRepoPath(taskId);
    try {
      await api.post(
        "/tasks/reorder",
        repoPath
          ? { task_id: taskId, new_priority: newPriority, position, repo_path: repoPath }
          : { task_id: taskId, new_priority: newPriority, position }
      );
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to save task order', e);
      // Revert optimistic update on error
      await fetchTasks();
    }
  };

  const handleDragStart = (event: DragStartEvent) => {
    setActiveDragId(String(event.active.id));
  };

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    setActiveDragId(null);

    if (!over) return;

    const activeId = String(active.id);
    const overId = String(over.id);

    const activeTask = tasks.find((t) => t.id === activeId);
    if (!activeTask) return;

    // Determine target priority
    let targetPriority: string;
    let targetTaskId: string | null = null;

    if (overId.startsWith("group-")) {
      targetPriority = overId.replace("group-", "");
    } else {
      const overTask = tasks.find((t) => t.id === overId);
      if (!overTask) return;
      targetPriority = overTask.priority;
      targetTaskId = overTask.id;
    }

    // Build ordered list for the target priority group
    const groupTasks = tasks.filter((t) => t.priority === targetPriority);
    let newGroupOrder: Task[];

    if (activeTask.priority === targetPriority) {
      // Reordering within the same group
      const oldIndex = groupTasks.findIndex((t) => t.id === activeId);
      const newIndex = targetTaskId
        ? groupTasks.findIndex((t) => t.id === targetTaskId)
        : groupTasks.length - 1;
      if (oldIndex === newIndex) return;
      newGroupOrder = arrayMove(groupTasks, oldIndex, newIndex);
    } else {
      // Moving to a different priority group
      const newIndex = targetTaskId
        ? groupTasks.findIndex((t) => t.id === targetTaskId)
        : groupTasks.length;
      const insertAt = newIndex < 0 ? groupTasks.length : newIndex;
      newGroupOrder = [
        ...groupTasks.slice(0, insertAt),
        { ...activeTask, priority: targetPriority },
        ...groupTasks.slice(insertAt),
      ];
    }

    // Optimistic UI update
    setTasks((prev) => {
      const withoutActive = prev.filter((t) => t.id !== activeId);
      const updatedActive = { ...activeTask, priority: targetPriority };
      // Place updated active task at position in the full list
      const otherPriorityTasks = withoutActive.filter((t) => t.priority !== targetPriority);
      const merged = [...otherPriorityTasks];
      // Insert the new group order inline, just append; visual sort is by priority
      return [...merged, ...newGroupOrder.map((t) => (t.id === activeId ? updatedActive : t))];
    });

    // Persist: position = index within the new group
    const newPosition = newGroupOrder.findIndex((t) => t.id === activeId);
    reorderTask(activeId, targetPriority, newPosition);
  };

  const executeDeleteAll = async () => {
    setDeleteAllLoading(true);
    setDeleteAllConfirmOpen(false);

    // Build the filter body matching what is currently visible on screen.
    const body: {
      status: string;
      priority?: string[];
      labels?: string[];
    } = { status: "all" };

    if (statusFilter === "open") {
      body.status = "open";
    } else if (statusFilter === "closed") {
      body.status = "closed";
    }
    // "week" and "shelved" are client-side sub-filters of open; pass "open"
    // so the backend deletes only open tasks and let the count speak for itself.
    else if (statusFilter === "week" || statusFilter === "shelved") {
      body.status = "open";
    }

    // Optimistically clear the visible list immediately.
    const repoPath = resolveMutationRepoPath();
    setTasks((prev) => prev.filter((t) => !filteredTasks.some((ft) => ft.id === t.id)));

    try {
      await api.post(
        "/tasks/delete-all",
        repoPath ? { ...body, source: "user", repo_path: repoPath } : { ...body, source: "user" }
      );
    } catch (e) {
      surfaceProjectSwitchError(e);
      reportError('Failed to delete all tasks', e);
    } finally {
      setDeleteAllLoading(false);
      // Refetch to reconcile any divergence.
      fetchTasks();
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") {
      addTask();
    }
  };

  // Build a lookup map: label id -> Label. Memoized (→2982): rebuilt only
  // when the labels list changes, not on every render.
  const labelsById = useMemo(() => new Map(labels.map((l) => [l.id, l])), [labels]);

  // Build a lookup map: task id -> Task (for showing dependency titles)
  const tasksById = useMemo(() => new Map(tasks.map((t) => [t.id, t])), [tasks]);

  // Determine whether we're in a tri-state pill view (Open/InProgress/Closed)
  // or a legacy single-select view (all/shelved/week/recurring). Legacy
  // branches are triggered only when the user explicitly selects one of the
  // legacy statuses via code paths that still call setStatusFilter.
  const isLegacyView =
    statusFilter === "shelved" ||
    statusFilter === "week" ||
    statusFilter === "recurring";

  const isAllStatusesSelected =
    selectedStatuses.size === 0 || selectedStatuses.size === TASK_STATUS_OPTIONS.length;

  const onlyClosedSelected =
    !isLegacyView && selectedStatuses.size === 1 && selectedStatuses.has("closed");

  const toggleStatusFilter = (status: TaskStatusKey) => {
    setStatusFilter("all");
    setSelectedStatuses((prev) => {
      const next = new Set(prev);
      if (next.has(status)) {
        next.delete(status);
      } else {
        next.add(status);
      }
      return next;
    });
  };

  const resetStatusFilter = () => {
    setStatusFilter("all");
    setSelectedStatuses(new Set());
  };

  const statusTriggerLabel = useMemo(() => {
    if (isAllStatusesSelected) return "Status: All";
    const activeLabels = TASK_STATUS_OPTIONS
      .filter((opt) => selectedStatuses.has(opt.key))
      .map((opt) => TASK_STATUS_LABELS[opt.key]);
    return `Status: ${activeLabels.join(", ")}`;
  }, [isAllStatusesSelected, selectedStatuses]);

  // Filtering + sorting pipeline. Memoized on its actual inputs (→2982) so
  // unrelated re-renders (typing in the quick-add input, hover state,
  // toggling modals) no longer re-filter and re-sort the entire list.
  // The board shows every status in its own column, so only the label and
  // theme filters apply to it.
  const boardTasks = useMemo(
    () => tasks.filter((t) =>
      (!pillarFilter || t.pillar === pillarFilter) &&
      (!selectedLabelId || (t.label_ids ?? []).includes(selectedLabelId))),
    [tasks, pillarFilter, selectedLabelId],
  );
  const boardColumn = (t: Task) =>
    runningAgentTaskIds.has(t.id) && t.status !== "closed" ? "in_progress" : t.status;

  const chooseTaskView = (view: TaskView) => {
    setTaskView(view);
    if (isDemoMode()) return;
    try {
      window.localStorage.setItem(TASK_VIEW_KEY, view);
    } catch {
      // Private browsing: the choice lasts until the page closes.
    }
  };

  const filteredTasks = useMemo(() => {
    let filteredTasks = tasks;

    if (isLegacyView) {
      if (statusFilter === "shelved") {
        filteredTasks = filteredTasks.filter((t) => t.status === "shelved");
      } else if (statusFilter === "week") {
        filteredTasks = filteredTasks.filter(
          (t) => isActiveTask(t) && isThisWeek(t.created_at)
        );
      }
      // recurring branch is handled separately in the render; skip here.
    } else {
      // Multi-select status filter. Shelved tasks are a legacy bucket outside
      // the three statuses, so they are hidden here. Selecting all or none
      // shows every non-shelved task.
      filteredTasks = filteredTasks.filter((t) => {
        if (t.status === "shelved") return false;
        if (isAllStatusesSelected) return true;
        const effective: TaskStatusKey = (runningAgentTaskIds.has(t.id) && t.status !== "closed")
          ? "in_progress"
          : t.status === "closed"
          ? "closed"
          : "open";
        return selectedStatuses.has(effective);
      });
      if (showNeedsClarity) {
        filteredTasks = filteredTasks.filter((t) => t.needs_clarity === true);
      }
    }

    // Theme filter (spec S009 Track 0.2). Inactive when no theme is chosen,
    // so installs without themes see no change in behavior.
    if (pillarFilter) {
      filteredTasks = filteredTasks.filter((t) => t.pillar === pillarFilter);
    }

    if (selectedLabelId) {
      filteredTasks = filteredTasks.filter((t) => (t.label_ids ?? []).includes(selectedLabelId));
    }

    if (!isLegacyView && isAllStatusesSelected) {
      filteredTasks = [...filteredTasks].sort((a, b) => {
        // 1. Status group: running agents first, closed last
        const statusPriority = (t: typeof a) => {
          if (runningAgentTaskIds.has(t.id) && t.status !== "closed") return 0;
          if (t.status === "closed") return 2;
          return 1;
        };
        const statusDiff = statusPriority(a) - statusPriority(b);
        if (statusDiff !== 0) return statusDiff;
        // 2. When a date-based sort is active, respect it across ALL statuses (→1066)
        if (sortBy === "date-desc") {
          return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
        }
        if (sortBy === "date-asc") {
          return new Date(a.created_at).getTime() - new Date(b.created_at).getTime();
        }
        // 3. Default: priority (P0 < P1 < P2 < P3 < none), then newest first
        const priorityOrder = (t: typeof a) => {
          const p = t.priority;
          if (p === "P0") return 0;
          if (p === "P1") return 1;
          if (p === "P2") return 2;
          if (p === "P3") return 3;
          return 4;
        };
        const priorityDiff = priorityOrder(a) - priorityOrder(b);
        if (priorityDiff !== 0) return priorityDiff;
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
    } else if (onlyClosedSelected) {
      filteredTasks = [...filteredTasks].sort((a, b) => {
        const aTime = a.closed_at ? new Date(a.closed_at).getTime() : 0;
        const bTime = b.closed_at ? new Date(b.closed_at).getTime() : 0;
        return closedSortOrder === "oldest" ? aTime - bTime : bTime - aTime;
      });
    } else {
      // Apply the user-chosen sort order to non-closed views.
      filteredTasks = [...filteredTasks].sort((a, b) => {
        if (sortBy === "date-asc") {
          return new Date(a.created_at).getTime() - new Date(b.created_at).getTime();
        }
        if (sortBy === "date-desc") {
          const aRun = runningAgentTaskIds.has(a.id) && a.status !== "closed";
          const bRun = runningAgentTaskIds.has(b.id) && b.status !== "closed";
          if (aRun !== bRun) return aRun ? -1 : 1;
          return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
        }
        if (sortBy === "status") {
          // Open tasks before closed/shelved; within same status keep by date desc.
          const statusOrder: Record<string, number> = { in_progress: 0, open: 1, shelved: 2, closed: 3 };
          const aOrd = statusOrder[a.status] ?? 99;
          const bOrd = statusOrder[b.status] ?? 99;
          if (aOrd !== bOrd) return aOrd - bOrd;
          return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
        }
        if (sortBy === "label") {
          // Find the first label name for each task, alphabetically.
          const getLabelName = (task: Task) => {
            const id = (task.label_ids || [])[0];
            if (!id) return "\uFFFF"; // tasks without labels sort last
            return labels.find((l) => l.id === id)?.name ?? "\uFFFF";
          };
          const aName = getLabelName(a);
          const bName = getLabelName(b);
          if (aName !== bName) return aName.localeCompare(bName);
          return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
        }
        // Default: newest first
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
    }


    return filteredTasks;
  }, [tasks, isLegacyView, statusFilter, isAllStatusesSelected, selectedStatuses, showNeedsClarity, pillarFilter, selectedLabelId, runningAgentTaskIds, sortBy, closedSortOrder, onlyClosedSelected, labels]);

  // Render groups: wave-grouped when sortBy==="wave", flat for "all" view, priority-grouped otherwise.
  // Grouping walks the whole filtered list; memoized for the same reason.
  const taskGroups: { key: string; label?: string; tasks: Task[] }[] = useMemo(() =>
    sortBy === "wave"
      ? (() => {
          const waveMap = new Map<number, Task[]>();
          const unassigned: Task[] = [];
          for (const task of filteredTasks) {
            const waveNum = waveAssignments[task.id];
            if (waveNum != null) {
              if (!waveMap.has(waveNum)) waveMap.set(waveNum, []);
              waveMap.get(waveNum)!.push(task);
            } else {
              unassigned.push(task);
            }
          }
          const groups = [...waveMap.entries()]
            .sort(([a], [b]) => a - b)
            .map(([waveNum, waveTasks]) => ({ key: `wave-${waveNum}`, label: `Wave ${waveNum}`, tasks: waveTasks }));
          if (unassigned.length > 0) {
            groups.push({ key: "wave-unassigned", label: "Unassigned", tasks: unassigned });
          }
          return groups;
        })()
      : !isLegacyView && isAllStatusesSelected
      ? [{ key: "all-sorted", tasks: filteredTasks }]
      : PRIORITIES.reduce<{ key: string; label?: string; tasks: Task[] }[]>((acc, p) => {
          const grouped = filteredTasks.filter((t) =>
            p === "P3" ? t.priority === "P3" || !t.priority : t.priority === p
          );
          if (grouped.length > 0) acc.push({ key: p, tasks: grouped });
          return acc;
        }, []),
  [sortBy, filteredTasks, waveAssignments, isLegacyView, isAllStatusesSelected]);

  // Flat task list for the non-wave virtual list. In wave mode this is empty
  // because the wave groups rendering handles its own grouping and sorting.
  const flatTasks = useMemo(
    () => (sortBy === "wave" ? [] : taskGroups.flatMap((g) => g.tasks)),
    [sortBy, taskGroups]
  );

  // Scroll margin: distance from window top to the task list container.
  // Measured when the container mounts. Stable between renders because the
  // header/filter bar height does not change after initial paint.
  const [taskListScrollMargin, setTaskListScrollMargin] = useState(0);
  const taskListRefCallback = useCallback((el: HTMLDivElement | null) => {
    setTaskListScrollMargin(el?.offsetTop ?? 0);
  }, []);

  // Window-level virtualizer for the flat (non-wave) task list.
  // Renders only the rows in the viewport; DnD still works because
  // SortableContext receives all item IDs and DragOverlay handles the
  // drag visual independent of DOM presence.
  const taskVirtualizer = useWindowVirtualizer({
    count: flatTasks.length,
    estimateSize: () => 72,
    // Remember each row's height by task, not by position. Without this, sorting
    // or filtering gives a tall row the height of whatever was there before,
    // and rows overlap.
    getItemKey: (index) => flatTasks[index]?.id ?? index,
    overscan: 10,
    scrollMargin: taskListScrollMargin,
  });

  // Only activate the virtualizer when there is a single flat group (the
  // "all tasks" view). Wave mode and priority-grouped views keep the normal
  // flex-col rendering so that per-group DnD ordering is unaffected.
  const useTaskVirtualizer = sortBy !== "wave" && taskGroups.length === 1 && flatTasks.length > 0 && typeof ResizeObserver !== 'undefined';

  // Unfiltered counts used by the FilterDrawer status badge pills so the
  // user can see how many tasks live in each status bucket before choosing
  // one. These deliberately ignore priority/label/thread filters.
  const { openCount, inProgressCount, closedCount } = useMemo(() => ({
    openCount: tasks.filter(
      (t) =>
        isActiveTask(t) &&
        !runningAgentTaskIds.has(t.id)
    ).length,
    inProgressCount: tasks.filter(
      (t) => runningAgentTaskIds.has(t.id) && t.status !== "closed"
    ).length,
    closedCount: tasks.filter((t) => t.status === "closed").length,
  }), [tasks, runningAgentTaskIds]);

  const filterCounts: Record<TaskStatusKey, number> = {
    open: openCount,
    in_progress: inProgressCount,
    closed: closedCount,
  };

  // The footer counter must match what is VISIBLE in the list. filteredTasks
  // already has every active filter applied (status, priority, label, thread,
  // session hide). Use it as the source of truth for the displayed count.
  const visibleCount = filteredTasks.length;

  const filtersHidingAllTasks = false;

  const clearAllFilters = () => {
    setStatusFilter("all");
    setSelectedStatuses(new Set());
  };

  /** Render dependency pills styled as compact label pills alongside task labels */
  const renderDependencyPills = (task: Task) => {
    const blocks = task.blocks || [];
    const dependsOn = task.depends_on || [];
    if (blocks.length === 0 && dependsOn.length === 0) return null;
    return (
      <>
        {dependsOn.map((depId) => {
          const dep = tasksById.get(depId);
          const refLabel = formatTaskNumber(depId);
          return (
            <span
              key={`dep-${depId}`}
              data-testid={`dep-blocked-by-${task.id}-${depId}`}
              className="group/pill inline-flex items-center gap-1 h-5 pl-2 pr-1 rounded-full text-[11px] leading-none font-medium bg-rose-500/12 text-rose-700 dark:text-rose-300 border border-rose-500/25 select-none transition-colors"
            >
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  focusAndScrollToTask(depId);
                }}
                className="inline-flex items-center hover:underline focus-visible:outline-none cursor-pointer"
                title={
                  dep
                    ? `Blocked by ${refLabel}: ${dep.title}. Click to view task.`
                    : `Blocked by ${refLabel}. Click to view task.`
                }
              >
                <span>Blocked by {refLabel}</span>
              </button>
              <button
                type="button"
                aria-label={`Remove blocked by ${refLabel}`}
                title={`Remove dependency on ${refLabel}`}
                onClick={(e) => {
                  e.stopPropagation();
                  unlinkTask(task.id, "depends-on", depId);
                }}
                className="inline-flex items-center justify-center w-3.5 h-3.5 rounded-full text-[11px] leading-none opacity-45 group-hover/pill:opacity-90 hover:bg-rose-500/20 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-current transition-opacity"
              >
                <span aria-hidden="true">×</span>
              </button>
            </span>
          );
        })}
        {blocks.map((blockId) => {
          const blocked = tasksById.get(blockId);
          const refLabel = formatTaskNumber(blockId);
          return (
            <span
              key={`blk-${blockId}`}
              data-testid={`dep-blocks-${task.id}-${blockId}`}
              className="group/pill inline-flex items-center gap-1 h-5 pl-2 pr-1 rounded-full text-[11px] leading-none font-medium bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/25 select-none transition-colors"
            >
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  focusAndScrollToTask(blockId);
                }}
                className="inline-flex items-center hover:underline focus-visible:outline-none cursor-pointer"
                title={
                  blocked
                    ? `Blocks ${refLabel}: ${blocked.title}. Click to view task.`
                    : `Blocks ${refLabel}. Click to view task.`
                }
              >
                <span>Blocks {refLabel}</span>
              </button>
              <button
                type="button"
                aria-label={`Remove blocks ${refLabel}`}
                title={`Remove link blocking ${refLabel}`}
                onClick={(e) => {
                  e.stopPropagation();
                  unlinkTask(task.id, "blocks", blockId);
                }}
                className="inline-flex items-center justify-center w-3.5 h-3.5 rounded-full text-[11px] leading-none opacity-45 group-hover/pill:opacity-90 hover:bg-amber-500/20 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-current transition-opacity"
              >
                <span aria-hidden="true">×</span>
              </button>
            </span>
          );
        })}
      </>
    );
  };

  /** Render label pills and dependency pills together in a consistent row below the title */
  const renderTaskLabels = (task: Task) => {
    const taskLabelIds = task.label_ids || [];
    const autoLabelIds = new Set(task.auto_label_ids || []);
    const resolvedLabels = taskLabelIds
      .map((lid) => ({ lid, label: labelsById.get(lid) }))
      .filter((entry): entry is { lid: string; label: Label } => Boolean(entry.label));
    const hasDeps = (task.blocks?.length ?? 0) > 0 || (task.depends_on?.length ?? 0) > 0;
    if (resolvedLabels.length === 0 && !hasDeps) return null;
    return (
      <div
        data-testid={`task-labels-row-${task.id}`}
        className="flex items-center flex-wrap gap-1.5 mt-1.5"
      >
        {resolvedLabels.map(({ lid, label }) => {
          const isAuto = autoLabelIds.has(lid);
          return (
            <span
              key={lid}
              data-testid={isAuto ? `auto-label-${task.id}-${lid}` : `task-label-${task.id}-${lid}`}
              className="group/pill inline-flex items-center gap-1 h-5 pl-2 pr-1 rounded-full text-[11px] leading-none font-medium cursor-pointer select-none transition-colors"
              style={{
                backgroundColor: label.color + "18",
                color: label.color,
                border: `1px solid ${label.color}33`,
              }}
              onClick={(e) => {
                e.stopPropagation();
                removeLabel(task.id, lid);
              }}
              title={
                isAuto
                  ? `Auto-applied. Click to remove "${label.name}".`
                  : `Remove "${label.name}" label`
              }
            >
              <span className="truncate max-w-[160px]">{label.name}</span>
              <button
                type="button"
                aria-label={`Remove ${label.name} label`}
                onClick={(e) => {
                  e.stopPropagation();
                  removeLabel(task.id, lid);
                }}
                className="inline-flex items-center justify-center w-3.5 h-3.5 rounded-full text-[11px] leading-none opacity-45 group-hover/pill:opacity-90 hover:bg-black/10 dark:hover:bg-white/15 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-current transition-opacity"
              >
                <span aria-hidden="true">×</span>
              </button>
            </span>
          );
        })}
        {renderDependencyPills(task)}
      </div>
    );
  };

  /** Render the label picker popover for a task */
  const renderLabelPickerPopover = (task: Task) => {
    const taskLabelIds = task.label_ids || [];
    const availableLabels = labels.filter((l) => !taskLabelIds.includes(l.id));
    return (
      <div
        data-testid={`label-picker-popover-${task.id}`}
        className="absolute right-0 top-full mt-1 z-50 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg shadow-xl py-1 min-w-[160px]"
        onClick={(e) => e.stopPropagation()}
      >
        {availableLabels.length === 0 ? (
          <p className="px-3 py-2 text-xs text-slate-500">
            {labels.length === 0 ? "No labels created yet" : "All labels assigned"}
          </p>
        ) : (
          availableLabels.map((label) => (
            <button
              key={label.id}
              onClick={(e) => {
                e.stopPropagation();
                assignLabel(task.id, label.id);
              }}
              className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors"
            >
              <span
                className="w-2.5 h-2.5 rounded-full flex-shrink-0"
                style={{ backgroundColor: label.color }}
              />
              <span className="text-slate-700 dark:text-slate-300">{label.name}</span>
            </button>
          ))
        )}
      </div>
    );
  };

  /** Render the dependency linker popover for a task */
  const renderLinkPickerPopover = (task: Task) => {
    const otherTasks = tasks.filter(
      (t) =>
        t.id !== task.id &&
        !(task.blocks || []).includes(t.id) &&
        !(task.depends_on || []).includes(t.id)
    );
    return (
      <div
        data-testid={`link-picker-popover-${task.id}`}
        className="absolute right-0 top-full mt-1 z-50 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg shadow-xl py-2 min-w-[250px]"
        onClick={(e) => e.stopPropagation()}
      >
        <p className="px-3 pb-1.5 text-[10px] font-semibold text-slate-500 uppercase tracking-wide">
          Link to another task
        </p>
        <div className="px-3 pb-2">
          <input
            type="text"
            value={linkTarget}
            onChange={(e) => setLinkTarget(e.target.value)}
            placeholder="Type a task ID..."
            className="w-full bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-600 rounded px-2 py-1 text-xs text-slate-700 dark:text-slate-300 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-blue-500"
            autoFocus
          />
        </div>
        {linkTarget.trim() && (
          <div className="border-t border-slate-200 dark:border-slate-700 pt-1">
            {(() => {
              const targetId = linkTarget.trim().replace(/^#/, "");
              const normalizedTarget = targetId.startsWith("→") ? targetId : `→${targetId.replace(/^0+/, "").padStart(3, "0")}`;
              const targetTask = tasksById.get(normalizedTarget);
              return (
                <>
                  {targetTask && (
                    <p className="px-3 py-1 text-[10px] text-slate-500 truncate">
                      {normalizedTarget}: {targetTask.title}
                    </p>
                  )}
                  <button
                    onClick={() => linkTask(task.id, "blocks", normalizedTarget)}
                    className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-amber-700 dark:text-amber-300"
                  >
                    <Icon name="lock" className="text-sm" />
                    Blocks {normalizedTarget}
                  </button>
                  <button
                    onClick={() => linkTask(task.id, "depends-on", normalizedTarget)}
                    className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-rose-700 dark:text-rose-300"
                  >
                    <Icon name="block" className="text-sm" />
                    Blocked by {normalizedTarget}
                  </button>
                </>
              );
            })()}
          </div>
        )}
        {!linkTarget.trim() && otherTasks.length > 0 && (
          <div className="max-h-32 overflow-y-auto">
            {otherTasks.slice(0, 8).map((t) => (
              <button
                key={t.id}
                onClick={() => setLinkTarget(t.id)}
                className="w-full text-left px-3 py-1 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors"
              >
                <span className="text-slate-500 font-mono">{formatTaskNumber(t.id)}</span>
                <span className="text-slate-700 dark:text-slate-300 truncate">{t.title}</span>
              </button>
            ))}
          </div>
        )}
      </div>
    );
  };

  usePageRefresh(fetchTasks);
  return (
    <PageShell title="Tasks" data-testid="tasks-page">
      <div data-tour="tasks">
        {/* Banner */}
        {banner && banner.trim() && (
          <div className="mb-4 px-4 py-3 bg-purple-500/20 border border-purple-500/40 rounded-lg text-sm text-purple-900 dark:text-purple-200 flex items-center justify-between">
            <span>{banner}</span>
            <button
              onClick={() => setBanner(null)}
              aria-label="Dismiss banner"
              className="text-purple-600 dark:text-purple-400 hover:text-purple-900 dark:hover:text-white ml-4"
            >
              <Icon name="close" className="text-base" />
            </button>
          </div>
        )}

        {/* Primary toolbar + PageHeader */}
        <div data-testid="primary-toolbar">
          <PageHeader
            title="Tasks"
            badge={
              <span className="flex items-center gap-1.5 text-xs text-green-600 dark:text-green-400 bg-green-500/10 px-2 py-0.5 rounded-full" data-testid="live-badge">
                <span className="w-2 h-2 rounded-full bg-green-400 animate-pulse" />
                LIVE
              </span>
            }
            primaryAction={
              <Button
                variant="primary"
                size="md"
                icon="add"
                data-testid="new-task-btn"
                onClick={() => {
                  if (activeTab !== "tasks") {
                    setActiveTab("tasks");
                  }
                  setNewTaskModalOpen(true);
                }}
              >
                New Task
              </Button>
            }
            overflowMenu={
              <div className="relative" ref={overflowMenuRef}>
                <button
                  type="button"
                  onClick={() => setShowOverflowMenu((v) => !v)}
                  data-testid="overflow-menu-trigger"
                  className="inline-flex items-center justify-center w-9 h-9 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 rounded-lg border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-400 transition-colors"
                  title="More actions"
                  aria-label="More actions"
                >
                  <Icon name="more_horiz" className="text-[18px] leading-none block" />
                </button>
                {showOverflowMenu && (
                  <div
                    data-testid="overflow-menu"
                    className="absolute right-0 top-full mt-1 z-50 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-xl shadow-xl py-1 min-w-[230px]"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <button
                      type="button"
                      data-testid="what-should-i-do-next"
                      onClick={() => {
                        setShowOverflowMenu(false);
                        api.get<{ message: string }>('/tasks/next')
                          .then((res) => setBanner(res.message))
                          .catch(() => setBanner('Could not get a suggestion right now.'));
                      }}
                      className="w-full text-left px-3 py-2 text-sm flex items-center gap-2 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                    >
                      <Icon name="psychology" className="text-blue-600 dark:text-blue-400 text-sm" />
                      What should I do next?
                    </button>
                    <button
                      type="button"
                      data-testid="plan-waves-btn"
                      onClick={() => {
                        setShowOverflowMenu(false);
                        setWavesModalOpen(true);
                      }}
                      className="w-full text-left px-3 py-2 text-sm flex items-start gap-2 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                      title="Waves group your tasks into batches that can run in parallel."
                    >
                      <Icon name="account_tree" className="text-purple-600 dark:text-purple-400 text-sm mt-0.5 shrink-0" />
                      <span className="min-w-0">
                        <span className="block leading-tight">Update waves</span>
                        <span className="block text-[11px] text-slate-500 dark:text-slate-400 font-normal leading-snug mt-0.5">
                          Group tasks into parallel batches
                        </span>
                      </span>
                    </button>
                    <div className="border-t border-slate-200 dark:border-slate-700 my-1" />
                    <button
                      data-testid="label-all-btn"
                      onClick={() => { setShowOverflowMenu(false); labelAllTasks(); }}
                      disabled={labelAllLoading}
                      className="w-full text-left px-3 py-2 text-sm flex items-center gap-2 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300 disabled:opacity-50"
                    >
                      {labelAllLoading ? <Icon name="hourglass_empty" className="text-purple-600 dark:text-purple-400 text-sm animate-spin" /> : <Icon name="label" className="text-purple-600 dark:text-purple-400 text-sm" />}
                      {labelAllLoading ? "Labeling..." : "Label all"}
                    </button>
                    <button
                      data-testid="overflow-spawn-all"
                      onClick={() => { setShowOverflowMenu(false); spawnAllAction(); }}
                      disabled={actionLoading === "bulk"}
                      className="w-full text-left px-3 py-2 text-sm flex items-center gap-2 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300 disabled:opacity-50"
                    >
                      {actionLoading === "bulk" ? <Icon name="hourglass_empty" className="text-green-600 dark:text-green-400 text-sm animate-spin" /> : <Icon name="smart_toy" className="text-green-600 dark:text-green-400 text-sm" />}
                      {actionLoading === "bulk" ? "Starting agents..." : "Spawn agents for all"}
                    </button>
                    <button
                      onClick={() => { setShowOverflowMenu(false); setAuditModalOpen(true); }}
                      data-testid="tasks-audit-button"
                      className="w-full text-left px-3 py-2 text-sm flex items-center gap-2 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors text-blue-700 dark:text-blue-300"
                    >
                      <Icon name="fact_check" className="text-blue-600 dark:text-blue-400 text-sm" />
                      Audit for review
                    </button>
                    <div className="border-t border-slate-200 dark:border-slate-700 my-1" />
                    <button
                      onClick={() => { setShowOverflowMenu(false); setDeleteAllConfirmOpen(true); }}
                      data-testid="overflow-delete-all"
                      disabled={deleteAllLoading || filteredTasks.length === 0}
                      className="w-full text-left px-3 py-2 text-sm flex items-center gap-2 hover:bg-red-900/40 transition-colors text-red-600 dark:text-red-400 disabled:opacity-40"
                    >
                      <Icon name="delete_sweep" className="text-red-600 dark:text-red-400 text-sm" />
                      {deleteAllLoading ? "Deleting..." : "Delete all"}
                    </button>
                  </div>
                )}
              </div>
            }
          />
        </div>

        {!demoMode && <NativeTasks key={activeRepoPath} onOpen={navigate} />}
        <div data-testid="tasks-explainer" className="mb-3">
          <div className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
            <span className="truncate">Shared backlog saved across sessions and background agents.</span>
            <button
              type="button"
              data-testid="tasks-help-toggle"
              aria-label="How tasks work"
              aria-expanded={showTasksHelp}
              onClick={() => setShowTasksHelp((v) => !v)}
              className="inline-flex items-center justify-center w-4 h-4 rounded-full border border-slate-300 dark:border-slate-700 text-[10px] font-semibold text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 hover:border-slate-400 dark:hover:border-slate-500 shrink-0 transition-colors"
              title="How tasks work"
            >
              ?
            </button>
          </div>
          {showTasksHelp && (
            <p
              data-testid="tasks-help-details"
              className="mt-1.5 text-xs text-slate-600 dark:text-slate-400 bg-slate-100/80 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-2"
            >
              Your shared project backlog across Claude, Gemini, and Codex. Unlike temporary checklists inside a single chat, tasks here stay saved between sessions and can be handed off to background agents. Add them here or ask an AI in chat.
            </p>
          )}
        </div>

        {/* View tabs */}
        <FilterTabs
          variant="underline"
          activeId={activeTab}
          onChange={(id) => setActiveTab(id as "tasks" | "labels" | "health")}
          items={[
            { id: "tasks", label: "Tasks" },
            { id: "labels", label: "Labels" },
            { id: "health", label: "Health" },
          ]}
          trailing={activeTab === "tasks" ? (
            <div
              role="group"
              aria-label="Task view"
              data-testid="task-view-toggle"
              className="inline-flex shrink-0 rounded-lg bg-slate-100/80 dark:bg-slate-800/70 p-0.5 text-xs border border-slate-200/80 dark:border-slate-700/80"
            >
              {TASK_VIEWS.map(({ id, icon, label }) => (
                <button
                  key={id}
                  type="button"
                  aria-label={`${label} view`}
                  aria-pressed={taskView === id}
                  onClick={() => chooseTaskView(id)}
                  className={`inline-flex items-center gap-1 px-2.5 py-1 pointer-coarse:min-h-11 rounded-md font-medium transition-colors cursor-pointer ${
                    taskView === id
                      ? "bg-white dark:bg-slate-700 text-blue-600 dark:text-blue-300 shadow-sm"
                      : "text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200"
                  }`}
                >
                  <Icon name={icon} className="text-base" />
                  <span>{label}<span className="hidden sm:inline"> view</span></span>
                </button>
              ))}
            </div>
          ) : undefined}
          className="mb-4"
        />

        {/* Label all result toast */}
        {labelAllResult && (
          <div className="mb-2 text-xs text-purple-700 dark:text-purple-300 bg-purple-500/10 px-3 py-1.5 rounded-md border border-purple-500/30 inline-block">
            {labelAllResult}
          </div>
        )}

        {activeTab === "health" ? (
          <HealthCheckView />
        ) : activeTab === "labels" ? (
          <LabelsView
            onFilterByLabel={(id) => {
              setSelectedLabelId(id);
              if (id) setActiveTab("tasks");
            }}
            activeLabelId={selectedLabelId}
            onLabelsChanged={() => {
              fetchLabels();
              fetchTasks();
            }}
          />
        ) : (
          <>
            {/* Quick add input */}
            <div className="flex items-center gap-2 sm:gap-2.5 mb-3 sm:mb-4">
              <div className="flex-1 relative flex items-center">
                <span className="pointer-events-none absolute left-3 inline-flex items-center text-blue-600 dark:text-blue-400 select-none">
                  <Icon name="add" className="text-xl" />
                </span>
                <input
                  ref={inputRef}
                  type="text"
                  data-testid="quick-add-task-input"
                  aria-label="Add a task"
                  value={newTaskTitle}
                  onChange={(e) => setNewTaskTitle(e.target.value)}
                  onKeyDown={handleKeyDown}
                  placeholder="Add a task"
                  className="w-full bg-blue-50/50 dark:bg-blue-500/5 border border-dashed border-blue-300 dark:border-blue-500/40 rounded-lg pl-10 pr-3 py-2 text-sm text-slate-700 dark:text-slate-300 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-solid focus:border-blue-500 transition-colors"
                />
              </div>
              <button
                onClick={addTask}
                data-testid="quick-add-task-submit"
                title="Add this task (Enter)"
                className={`h-10 sm:h-9 px-3.5 flex items-center justify-center rounded-lg shrink-0 text-sm font-medium transition-colors ${
                  newTaskTitle.trim()
                    ? "bg-blue-600 hover:bg-blue-500 text-white"
                    : "bg-slate-100 dark:bg-slate-800/80 border border-slate-200 dark:border-slate-700 text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200"
                }`}
              >
                Add
              </button>
            </div>

            {/* Compact single-line filter and sort toolbar. The board already
                sorts by status, so it does not need it. */}
            {taskView === "list" && <div
              data-testid="filter-drawer"
              className="mb-4 flex flex-wrap items-center justify-between gap-2"
            >
              {/* Multi-select Status dropdown */}
              <div
                ref={statusDropdownRef}
                data-testid="filter-drawer-status-row"
                className="relative"
              >
                <button
                  type="button"
                  data-testid="status-filter-trigger"
                  aria-haspopup="menu"
                  aria-expanded={statusDropdownOpen}
                  onClick={() => setStatusDropdownOpen((open) => !open)}
                  className="inline-flex items-center gap-1.5 max-w-full bg-white dark:bg-slate-800 hover:bg-slate-50 dark:hover:bg-slate-700/80 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs sm:text-sm font-medium text-slate-700 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-blue-500/40 focus:border-blue-500 transition-colors"
                >
                  <span className="truncate max-w-[200px] sm:max-w-none">{statusTriggerLabel}</span>
                  <Icon
                    name="expand_more"
                    className={`text-base text-slate-500 dark:text-slate-400 shrink-0 transition-transform ${
                      statusDropdownOpen ? "rotate-180" : ""
                    }`}
                  />
                </button>
                {statusDropdownOpen && (
                  <div
                    data-testid="status-filter-menu"
                    role="group"
                    aria-label="Filter by status"
                    className="absolute left-0 top-full mt-1.5 z-40 min-w-[210px] bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-xl shadow-lg py-1.5"
                  >
                    <button
                      type="button"
                      data-testid="status-filter-all"
                      aria-pressed={isAllStatusesSelected}
                      onClick={() => {
                        resetStatusFilter();
                      }}
                      className="w-full flex items-center justify-between gap-2 px-3 py-1.5 text-xs sm:text-sm text-left text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700/60 transition-colors"
                    >
                      <span className="font-medium">All</span>
                      {isAllStatusesSelected ? (
                        <Icon name="check" className="text-sm text-blue-600 dark:text-blue-400" />
                      ) : (
                        <span className="text-xs text-blue-600 dark:text-blue-400">Clear</span>
                      )}
                    </button>
                    <div className="my-1 border-t border-slate-200 dark:border-slate-700" />
                    {TASK_STATUS_OPTIONS.map(({ key, label }) => {
                      const checked = selectedStatuses.has(key);
                      const count = filterCounts[key];
                      return (
                        <label
                          key={key}
                          data-testid={`status-filter-${key}`}
                          className="flex items-center justify-between gap-2 px-3 py-1.5 text-xs sm:text-sm text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700/60 cursor-pointer select-none transition-colors"
                        >
                          <span className="flex items-center gap-2 min-w-0">
                            <input
                              type="checkbox"
                              data-testid={`status-filter-checkbox-${key}`}
                              checked={checked}
                              onChange={() => toggleStatusFilter(key)}
                              className="h-3.5 w-3.5 rounded border-slate-300 dark:border-slate-600 text-blue-600 focus:ring-blue-500 cursor-pointer"
                            />
                            <span>{label}</span>
                          </span>
                          <span
                            className={`text-[10px] px-1.5 py-0.5 rounded-full ${
                              checked
                                ? "bg-blue-500/20 text-blue-700 dark:text-blue-300 font-medium"
                                : "bg-slate-100 dark:bg-slate-700 text-slate-600 dark:text-slate-400"
                            }`}
                          >
                            {count}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* Compact Sort dropdown */}
              <div
                data-testid="filter-drawer-sort-row"
                className="flex items-center gap-2"
              >
                <label
                  htmlFor="tasks-sort-select"
                  className="text-xs font-medium text-slate-500 dark:text-slate-400 shrink-0"
                >
                  Sort
                </label>
                <div className="relative">
                  <select
                    id="tasks-sort-select"
                    data-testid="sort-by-select"
                    aria-label="Sort tasks"
                    value={sortBy}
                    onChange={(e) => setSortBy(e.target.value as SortBy)}
                    className="appearance-none bg-white dark:bg-slate-800 hover:bg-slate-50 dark:hover:bg-slate-700/80 border border-slate-200 dark:border-slate-700 rounded-lg pl-3 pr-8 py-1.5 text-xs sm:text-sm font-medium text-slate-700 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-blue-500/40 focus:border-blue-500 cursor-pointer transition-colors"
                  >
                    <option value="date-desc">Newest first</option>
                    <option value="date-asc">Oldest first</option>
                    <option value="status">Status</option>
                    <option value="label">Label</option>
                    <option value="wave">Wave</option>
                  </select>
                  <Icon
                    name="expand_more"
                    className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-base text-slate-500 dark:text-slate-400"
                  />
                </div>
              </div>
            </div>}

            {/* Active label filter chip */}
            {selectedLabelId && (() => {
              const activeLabel = labelsById.get(selectedLabelId);
              const labelColor = activeLabel?.color ?? "#64748b";
              const labelName = activeLabel?.name ?? "Label";
              return (
                <div className="flex items-center gap-2 mb-4">
                  <span
                    data-testid="active-label-filter-chip"
                    className="inline-flex items-center gap-2 px-3 py-1 rounded-full text-xs font-medium bg-white dark:bg-slate-900/80 border border-slate-200 dark:border-slate-700 text-slate-800 dark:text-slate-200"
                  >
                    <span
                      className="w-2.5 h-2.5 rounded-full flex-shrink-0"
                      style={{ backgroundColor: labelColor }}
                    />
                    <span>{labelName}</span>
                    <button
                      type="button"
                      data-testid="clear-label-filter"
                      onClick={() => setSelectedLabelId(null)}
                      className="inline-flex items-center gap-0.5 ml-1 text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white transition-colors"
                      aria-label="Clear label filter"
                    >
                      <span>Clear</span>
                      <span aria-hidden="true">×</span>
                    </button>
                  </span>
                </div>
              );
            })()}

            {/* Theme filter, only when the org has themes configured */}
            {orgPillars.length > 0 && (
              <div data-testid="pillar-filter" className="flex items-center gap-2 mb-4">
                <label
                  htmlFor="pillar-filter-select"
                  className="text-xs text-slate-500 dark:text-slate-400"
                >
                  Theme
                </label>
                <select
                  id="pillar-filter-select"
                  data-testid="pillar-filter-select"
                  value={pillarFilter ?? ""}
                  onChange={(e) => setPillarFilter(e.target.value || null)}
                  className="bg-white/60 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-lg px-2 py-1 text-xs text-slate-700 dark:text-slate-300 focus:outline-none focus:border-slate-600"
                >
                  <option value="">All themes</option>
                  {orgPillars.map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
              </div>
            )}

            {taskView === "board" && (
              <div data-testid="board-view" className="flex gap-4 overflow-x-auto pb-4">
                {(["open", "in_progress", "closed"] as const).map((col) => {
                  const colLabel = col === "in_progress" ? "In Progress" : col === "open" ? "Open" : "Closed";
                  const colTasks = boardTasks.filter((t) => boardColumn(t) === col);
                  return (
                    <div
                      key={col}
                      data-testid={`board-column-${col}`}
                      className="flex-1 min-w-[220px] bg-slate-100 dark:bg-slate-800/60 rounded-xl p-3"
                    >
                      <div className="flex items-center justify-between mb-2">
                        <span className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide">{colLabel}</span>
                        <span className="text-xs text-slate-500 bg-slate-200 dark:bg-slate-700 rounded-full px-2 py-0.5">{colTasks.length}</span>
                      </div>
                      <div className="space-y-2">
                        {colTasks.map((t) => (
                          <div
                            key={t.id}
                            data-testid={`board-card-${t.id}`}
                            className="bg-white dark:bg-slate-800 rounded-lg px-3 py-2.5 shadow-sm border border-slate-200 dark:border-slate-700 hover:border-slate-300 dark:hover:border-slate-600 hover:shadow transition-colors"
                          >
                            {/* Top row: id chip plus optional priority badge */}
                            <div className="flex items-center gap-1.5 mb-1.5">
                              <span
                                data-testid={`board-card-id-${t.id}`}
                                className="text-[10px] font-mono text-slate-500 dark:text-slate-400 bg-slate-100 dark:bg-slate-700/60 rounded px-1.5 py-0.5"
                              >
                                {formatTaskNumber(t.id)}
                              </span>
                              {t.priority && priorityStyles[t.priority] && (
                                <span
                                  title={priorityLabels[t.priority] ? `${t.priority} (${priorityLabels[t.priority]})` : t.priority}
                                  className={`text-[10px] font-medium rounded-full px-1.5 py-0.5 ${priorityStyles[t.priority]}`}
                                >
                                  {t.priority}
                                </span>
                              )}
                              <button
                                type="button"
                                onClick={() => (t.status === "closed" ? reopenTask(t.id) : closeTask(t.id))}
                                aria-label={`${t.status === "closed" ? "Reopen" : "Mark done"}: ${t.title}`}
                                title={t.status === "closed" ? "Reopen" : "Mark done"}
                                className="relative ml-auto grid h-6 w-6 place-items-center rounded-full text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-white after:absolute after:-inset-2.5 lg:after:inset-0"
                              >
                                <Icon name={t.status === "closed" ? "undo" : "check_circle"} className="text-base" />
                              </button>
                            </div>
                            {/* Title, clamped so cards stay uniform height */}
                            <button
                              type="button"
                              onClick={() => openFromBoard(t.id)}
                              className="block w-full min-h-[44px] lg:min-h-0 text-left text-sm font-medium text-slate-800 dark:text-slate-200 line-clamp-2 hover:underline cursor-pointer"
                            >
                              {t.title}
                            </button>
                            {/* Optional description, clamped to two lines */}
                            {t.description && (
                              <div
                                data-testid={`board-card-desc-${t.id}`}
                                className="mt-1 flex items-start gap-1 text-xs text-slate-500 dark:text-slate-400 line-clamp-2"
                              >
                                <Icon name="description" className="text-xs mt-0.5 shrink-0" />
                                <span className="line-clamp-2">{t.description}</span>
                              </div>
                            )}
                          </div>
                        ))}
                        {colTasks.length === 0 && (
                          <div className="text-xs text-slate-400 italic text-center py-2">No tasks</div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {/* Recurring tasks tab */}
            {taskView === "list" && statusFilter === "recurring" && (
              <RecurringTasksSection showSuggestions />
            )}

            {/* Task list */}
            {taskView === "list" && statusFilter !== "recurring" && <DndContext
              sensors={sensors}
              collisionDetection={closestCenter}
              onDragStart={handleDragStart}
              onDragEnd={handleDragEnd}
            >
            <div
              className={useTaskVirtualizer ? undefined : "flex flex-col gap-2"}
              ref={useTaskVirtualizer ? taskListRefCallback : undefined}
              style={useTaskVirtualizer ? { height: taskVirtualizer.getTotalSize(), position: 'relative' } : undefined}
            >
              {fetchError && (
                <ErrorBanner
                  testId="tasks-fetch-error"
                  message={fetchError}
                  action={{ label: "Retry", onClick: fetchTasks }}
                />
              )}
              {loading && tasks.length === 0 && (
                <LoadingState variant="skeleton-list" />
              )}
              {!loading && filteredTasks.length === 0 && tasks.length === 0 && (
                <EmptyState
                  icon="checklist"
                  title="No tasks yet."
                  description="Type a task above, or tell yourOS an idea in chat and it will create tasks for you."
                />
              )}
              {!loading && filteredTasks.length === 0 && tasks.length > 0 && (
                <p className="text-sm text-slate-500 py-4">No tasks match this filter.</p>
              )}
              {taskGroups.map(({ key: priority, label, tasks: groupTasks }) => (
                  <Fragment key={priority}>
                    {label && (
                      <div
                        data-testid={`wave-group-${priority.replace("wave-", "")}`}
                        className="flex items-center gap-2 px-1 pt-3 pb-1 first:pt-0"
                      >
                        <span className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide">{label}</span>
                        <span className="flex-1 h-px bg-slate-100 dark:bg-slate-800" />
                      </div>
                    )}
                  <SortableContext
                    items={groupTasks.map((t) => t.id)}
                    strategy={verticalListSortingStrategy}
                  >
                    {(useTaskVirtualizer
                      ? taskVirtualizer.getVirtualItems().map(vItem => ({ task: flatTasks[vItem.index], vItem }))
                      : groupTasks.map(task => ({ task, vItem: null as ReturnType<typeof taskVirtualizer.getVirtualItems>[0] | null }))
                    ).map(({ task, vItem }) => {
                      const rowHasOpenMenu =
                        openActionMenu === task.id ||
                        openPriorityDropdown === task.id ||
                        openLabelDropdown === task.id ||
                        openLinkDropdown === task.id;
                      return (
                      <div
                        key={task.id}
                        data-index={vItem?.index}
                        ref={vItem ? taskVirtualizer.measureElement : undefined}
                        className={rowHasOpenMenu ? 'relative z-50' : undefined}
                        style={vItem ? {
                          position: 'absolute' as const,
                          top: 0,
                          left: 0,
                          width: '100%',
                          transform: `translateY(${vItem.start - taskListScrollMargin}px)`,
                          paddingBottom: '8px',
                          zIndex: rowHasOpenMenu ? 50 : undefined,
                        } : undefined}
                      >
              <SortableTaskWrapper taskId={task.id}>
                {(dragHandleProps) => (
                <div>
                  <div
                    ref={(el) => { taskRowRefs.current[task.id] = el; }}
                    data-testid={`task-row-${task.id}`}
                    data-in-progress={
                      (runningAgentTaskIds.has(task.id) && task.status !== "closed") ? "true" : undefined
                    }
                    onClick={() => handleTaskClick(task.id)}
                    className={`group ${
                      (runningAgentTaskIds.has(task.id) && task.status !== "closed")
                        ? "ring-1 ring-blue-400/60 "
                        : ""
                    }bg-white/60 dark:bg-slate-900/60 border rounded-lg px-4 py-3 flex flex-wrap sm:flex-nowrap items-center gap-x-3 gap-y-2 cursor-pointer transition-colors ${
                      selectedTaskId === task.id
                        ? "border-blue-500/60 bg-blue-500/5"
                        : "border-slate-200 dark:border-slate-800 hover:border-slate-200 dark:hover:border-slate-700"
                    }`}
                  >
                    {runningAgentTaskIds.has(task.id) && task.status !== "closed" && (
                      <span
                        data-testid={`task-in-progress-indicator-${task.id}`}
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-blue-500/20 text-blue-700 dark:text-blue-300 border border-blue-500/40"
                        title="Agent is working on this task"
                      >
                        <span className="w-1.5 h-1.5 rounded-full bg-blue-300 animate-pulse" />
                        In progress
                      </span>
                    )}
                    <button
                      onClick={(e) => { e.stopPropagation(); task.status === "closed" ? reopenTask(task.id) : closeTask(task.id); }}
                      title={task.status === "closed" ? "Reopen" : "Mark done"}
                      className={`w-5 h-5 rounded-full border-2 flex-shrink-0 flex items-center justify-center transition-colors ${
                        task.status === "closed"
                          ? "border-green-500 bg-green-500/20 hover:border-amber-400 hover:bg-amber-500/20"
                          : "border-slate-600 hover:border-slate-400"
                      }`}
                    >
                      {task.status === "closed" && (
                        <Icon name="check" className="text-green-600 dark:text-green-400 text-xs" />
                      )}
                    </button>
                    <span
                      {...dragHandleProps}
                      onClick={(e) => e.stopPropagation()}
                      className="text-slate-500 dark:text-slate-400 text-xs sm:text-sm font-mono cursor-grab touch-none select-none shrink-0"
                      title="Drag to reorder"
                    >
                      {formatTaskNumber(task.id)}
                    </span>
                    <div className="flex-1 min-w-[200px] sm:min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        {editingTaskId === task.id ? (
                          <textarea
                            data-testid={`title-edit-input-${task.id}`}
                            autoFocus
                            value={editingTitleDraft}
                            rows={Math.max(2, Math.ceil(editingTitleDraft.length / 50))}
                            onChange={(e) => setEditingTitleDraft(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") {
                                e.preventDefault();
                                titleEditCancelledRef.current = false;
                                updateTaskTitle(task.id, editingTitleDraft);
                              } else if (e.key === "Escape") {
                                titleEditCancelledRef.current = true;
                                setEditingTaskId(null);
                              }
                            }}
                            onBlur={() => {
                              if (!titleEditCancelledRef.current) {
                                updateTaskTitle(task.id, editingTitleDraft);
                              }
                              titleEditCancelledRef.current = false;
                            }}
                            onClick={(e) => e.stopPropagation()}
                            className="text-sm bg-slate-100 dark:bg-slate-800 border border-blue-500 rounded px-1.5 py-1 w-full focus:outline-none text-slate-800 dark:text-slate-200 resize-none leading-snug"
                          />
                        ) : (
                          <span className="flex items-center gap-1.5 min-w-0 max-w-full">
                            <span
                              data-testid={`task-title-${task.id}`}
                              className={`text-sm line-clamp-2 break-words min-w-0 cursor-text ${task.status === "closed" ? "line-through text-slate-500" : "text-slate-800 dark:text-slate-100"} ${task.status === "shelved" ? "text-slate-500 dark:text-slate-400" : ""}`}
                              title={task.title}
                              onClick={(e) => {
                                e.stopPropagation();
                                titleEditCancelledRef.current = false;
                                setEditingTaskId(task.id);
                                setEditingTitleDraft(task.title);
                              }}
                            >
                              {formatRestingTaskTitle(task.title)}
                            </span>
                            <button
                              data-testid={`edit-title-btn-${task.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                titleEditCancelledRef.current = false;
                                setEditingTaskId(task.id);
                                setEditingTitleDraft(task.title);
                              }}
                              className="opacity-0 group-hover:opacity-100 text-slate-400 hover:text-slate-700 dark:hover:text-slate-300 transition-opacity flex-shrink-0"
                              title="Edit title"
                              aria-label={`edit title of ${task.title}`}
                            >
                              <Icon name="edit" className="text-xs" />
                            </button>
                          </span>
                        )}
                        {task.status === "shelved" && (
                          <span
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-slate-500/15 text-slate-600 dark:text-slate-400 border border-slate-500/30"
                          >
                            <Icon name="pause" className="text-[10px]" />
                            Paused
                          </span>
                        )}
                        {runningAgentTaskIds.has(task.id) && task.status !== "closed" && (() => {
                          const buildState = buildStateByTaskId.get(task.id);
                          if (buildState) {
                            return (
                              <ComprehensiveBuildPill
                                taskId={task.id}
                                buildState={buildState}
                              />
                            );
                          }
                          return null;
                        })()}

                        {task.status === "closed" && task.closed_reason === "completed" && (
                          <span
                            data-testid={`closed-badge-${task.id}`}
                            className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium bg-green-500/15 text-green-600 dark:text-green-400 border border-green-500/30"
                          >
                            Done
                          </span>
                        )}
                        {task.status === "closed" && task.closed_reason === "duplicate" && (
                          <span
                            data-testid={`closed-badge-${task.id}`}
                            className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium bg-slate-500/15 text-slate-600 dark:text-slate-400 border border-slate-500/30"
                          >
                            Duplicate
                          </span>
                        )}
                        {task.status === "closed" && task.closed_reason === "archived" && (
                          <span
                            data-testid={`closed-badge-${task.id}`}
                            className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-500/15 text-amber-600 dark:text-amber-400 border border-amber-500/30"
                          >
                            Archived
                          </span>
                        )}
                        {task.status === "closed" && task.closed_at && (
                          <span
                            data-testid={`closed-at-${task.id}`}
                            className="text-[10px] text-slate-500"
                          >
                            {new Date(task.closed_at).toLocaleDateString([], { month: 'short', day: 'numeric' })}
                          </span>
                        )}
                        {waveAssignments[task.id] != null && (
                          <span
                            data-testid={`wave-badge-${task.id}`}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-purple-500/15 text-purple-600 dark:text-purple-400 border border-purple-500/25"
                          >
                            W{waveAssignments[task.id]}
                          </span>
                        )}
                        {task.pillar && (
                          <span
                            data-testid={`pillar-chip-${task.id}`}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium bg-teal-500/15 text-teal-600 dark:text-teal-400 border border-teal-500/25"
                          >
                            {task.pillar}
                          </span>
                        )}
                      {task.unblocks && task.unblocks > 0 && (
                        <span
                          className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-400 border border-amber-500/30"
                          title={`Completing this task unblocks ${task.unblocks} other tasks`}
                        >
                          unblocks {task.unblocks}
                        </span>
                      )}
                      </div>
                      {renderTaskLabels(task)}
                      {task.description && (
                        <p
                          data-testid={`task-description-${task.id}`}
                          className="text-xs text-slate-500 dark:text-slate-400 truncate mt-0.5"
                          title={task.description}
                        >
                          {getFirstSentence(task.description)}
                        </p>
                      )}
                      {task.notes && (
                        <p
                          data-testid={`task-notes-${task.id}`}
                          className="text-xs text-amber-600 dark:text-amber-400/70 truncate mt-0.5"
                          title={task.notes}
                        >
                          <span className="font-medium">Note:</span> {task.notes}
                        </p>
                      )}

                    </div>
                    <div className="relative flex flex-col items-center justify-center gap-1 shrink-0">
                      {isOldTask(task) && (
                        <span
                          role="img"
                          className="flex text-amber-600 dark:text-amber-400"
                          title={`Over ${OLD_TASK_DAYS} days old, time to review`}
                          aria-label={`Over ${OLD_TASK_DAYS} days old, time to review`}
                        >
                          <Icon name="error" className="text-base" />
                        </span>
                      )}
                      <button
                        type="button"
                        data-testid={`priority-badge-${task.id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          setOpenPriorityDropdown(
                            openPriorityDropdown === task.id ? null : task.id
                          );
                        }}
                        className={`text-xs font-medium px-2 py-0.5 rounded cursor-pointer hover:ring-1 hover:ring-slate-400/40 dark:hover:ring-white/25 transition-all ${priorityStyles[task.priority] ?? priorityStyles.P2}`}
                        title={`${task.priority} (${priorityLabels[task.priority] ?? "Normal"}): click to change priority`}
                        aria-label={`Priority ${task.priority} ${priorityLabels[task.priority] ?? "Normal"}`}
                      >
                        {task.priority}
                      </button>
                      {openPriorityDropdown === task.id && (
                        <div className="absolute right-0 top-full mt-1 z-50 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg shadow-xl py-1 min-w-[130px]">
                          {PRIORITIES.map((p) => (
                            <button
                              key={p}
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                updatePriority(task.id, p);
                              }}
                              className={`w-full text-left px-3 py-1.5 text-xs font-medium flex items-center justify-between gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors ${
                                task.priority === p ? "opacity-50" : ""
                              }`}
                            >
                              <span className="flex items-center gap-2">
                                <span className={`w-2 h-2 rounded-full ${priorityDotColors[p]}`} />
                                <span className={`px-1.5 py-0.5 rounded text-[11px] ${priorityStyles[p]}`}>{p}</span>
                              </span>
                              <span className="text-slate-500 dark:text-slate-400 font-normal">{priorityLabels[p]}</span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                    {/* Compact row overflow menu (...) */}
                    <div className="relative flex items-center shrink-0">
                      <button
                        type="button"
                        data-testid={`task-actions-btn-${task.id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          setOpenLabelDropdown(null);
                          setOpenLinkDropdown(null);
                          setOpenActionMenu(openActionMenu === task.id ? null : task.id);
                        }}
                        className={`flex items-center justify-center w-7 h-7 rounded-md text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-800 dark:hover:text-slate-200 transition-all ${
                          openActionMenu === task.id || openLabelDropdown === task.id || openLinkDropdown === task.id
                            ? "opacity-100 bg-slate-100 dark:bg-slate-800"
                            : "opacity-100 sm:opacity-50 sm:group-hover:opacity-100 sm:focus-visible:opacity-100"
                        }`}
                        title="Actions"
                        aria-label={`Actions for ${task.title}`}
                      >
                        <Icon name="more_horiz" className="text-base" />
                      </button>
                      {openActionMenu === task.id && (
                        <div
                          data-testid={`task-actions-menu-${task.id}`}
                          className="absolute right-0 top-full mt-1 z-50 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg shadow-xl py-1 min-w-[195px]"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <button
                            type="button"
                            onClick={() => handleSpawnWithGate(task.id, "plan")}
                            disabled={actionLoading === task.id}
                            className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                          >
                            <Icon name="description" className="text-sm text-purple-600 dark:text-purple-400" />
                            Plan with an agent
                          </button>
                          <button
                            type="button"
                            onClick={() => handleSpawnWithGate(task.id, "quick")}
                            disabled={actionLoading === task.id}
                            className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                          >
                            <Icon name="bolt" className="text-sm text-amber-600 dark:text-amber-400" />
                            Quick build
                          </button>
                          <div className="flex items-center w-full hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors">
                            <button
                              type="button"
                              onClick={() => handleSpawnWithGate(task.id, "comprehensive")}
                              disabled={actionLoading === task.id}
                              className="flex-1 text-left px-3 py-1.5 text-xs flex items-center gap-2 text-slate-700 dark:text-slate-300"
                            >
                              <Icon name="code" className="text-sm text-green-600 dark:text-green-400" />
                              Comprehensive build
                            </button>
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setOpenBuildHelp(openBuildHelp === task.id ? null : task.id);
                              }}
                              className="px-2 py-1.5 text-slate-500 hover:text-slate-800 dark:hover:text-slate-200"
                              title="What does this do?"
                              aria-label="What does this do?"
                            >
                              <Icon name="help_outline" className="text-sm" />
                            </button>
                          </div>

                          {openBuildHelp === task.id && (
                            <div
                              ref={buildHelpRef}
                              role="dialog"
                              aria-label="What does this do?"
                              className="absolute right-full top-0 mr-2 w-72 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl shadow-xl z-50 p-4 text-xs text-slate-700 dark:text-slate-300 space-y-2"
                              onClick={(e) => e.stopPropagation()}
                            >
                              <div className="font-semibold text-slate-900 dark:text-slate-100 text-sm">Quick vs Comprehensive build</div>
                              <p><strong>Quick build</strong> jumps straight into making the change for small, straightforward tasks.</p>
                              <p><strong>Comprehensive build</strong> runs the full workflow before reporting done:</p>
                              <ol className="list-decimal list-inside space-y-0.5">
                                <li>Reads your project context and plans the change.</li>
                                <li>Builds the solution.</li>
                                <li>Writes and runs tests, fixing anything that fails.</li>
                                <li>Runs your project checks to catch regressions.</li>
                                <li>Only reports done when everything passes.</li>
                              </ol>
                            </div>
                          )}
                          <button
                            type="button"
                            data-testid="task-action-create-spec"
                            onClick={async () => {
                              setOpenActionMenu(null);
                              setBanner(`Creating a spec from "${task.title}"…`);
                              const specRepoPath = resolveMutationRepoPath(task);
                              try {
                                const res = await api.post<{ result?: string }>(
                                  '/specs/from-task',
                                  specRepoPath
                                    ? { task_id: task.id, repo_path: specRepoPath }
                                    : { task_id: task.id }
                                );
                                setBanner(`Spec created from "${task.title}". Opening it…`);
                                setTimeout(() => setBanner(null), 3000);
                                navigate(
                                  res?.result
                                    ? `/specs?highlight=${encodeURIComponent(res.result)}`
                                    : '/specs'
                                );
                              } catch {
                                setBanner("Couldn't create the spec. Please try again.");
                                setTimeout(() => setBanner(null), 4000);
                              }
                            }}
                            className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                          >
                            <Icon name="article" className="text-sm text-blue-600 dark:text-blue-400" />
                            Create Spec
                          </button>
                          <div className="border-t border-slate-200 dark:border-slate-700 my-1" />
                          <button
                            type="button"
                            data-testid={`menu-add-label-${task.id}`}
                            onClick={() => {
                              setOpenActionMenu(null);
                              setOpenLabelDropdown(task.id);
                            }}
                            className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                          >
                            <Icon name="label" className="text-sm text-slate-500 dark:text-slate-400" />
                            Add label
                          </button>
                          {(task.label_ids || []).length === 0 && (
                            <button
                              type="button"
                              data-testid={`auto-label-btn-${task.id}`}
                              onClick={() => {
                                setOpenActionMenu(null);
                                autoLabelTask(task.id);
                              }}
                              disabled={autoLabelingTaskId === task.id}
                              className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300 disabled:opacity-50"
                            >
                              {autoLabelingTaskId === task.id ? (
                                <Icon name="hourglass_empty" className="text-sm text-purple-600 dark:text-purple-400 animate-spin" />
                              ) : (
                                <Icon name="auto_awesome" className="text-sm text-purple-600 dark:text-purple-400" />
                              )}
                              Auto-label
                            </button>
                          )}
                          <button
                            type="button"
                            data-testid={`menu-add-dependency-${task.id}`}
                            onClick={() => {
                              setOpenActionMenu(null);
                              setLinkTarget("");
                              setOpenLinkDropdown(task.id);
                            }}
                            className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                          >
                            <Icon name="account_tree" className="text-sm text-slate-500 dark:text-slate-400" />
                            Add dependency
                          </button>
                          {task.status === "shelved" ? (
                            <button
                              type="button"
                              data-testid="task-action-resume"
                              onClick={() => unshelveTask(task.id)}
                              className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                            >
                              <Icon name="play_arrow" className="text-sm text-green-600 dark:text-green-400" />
                              Resume
                            </button>
                          ) : task.status === "in_progress" ? (
                            <button
                              type="button"
                              data-testid="task-action-pause"
                              onClick={() => shelveTask(task.id)}
                              className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300"
                            >
                              <Icon name="pause" className="text-sm text-slate-600 dark:text-slate-400" />
                              Pause
                            </button>
                          ) : null}
                          <div className="border-t border-slate-200 dark:border-slate-700 my-1" />
                          <button
                            type="button"
                            data-testid={`delete-task-btn-${task.id}`}
                            onClick={() => {
                              setOpenActionMenu(null);
                              deleteTask(task.id);
                            }}
                            className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 hover:bg-red-500/10 transition-colors text-red-600 dark:text-red-400"
                            title="Delete task permanently"
                            aria-label={`Delete task ${task.title}`}
                          >
                            <Icon name="delete" className="text-sm" />
                            Delete task
                          </button>
                          {actionLoading === task.id && (
                            <div className="px-3 py-1 flex items-center gap-2 text-xs text-slate-500">
                              <Icon name="hourglass_empty" className="text-sm animate-spin" />
                              Working...
                            </div>
                          )}
                        </div>
                      )}
                      {openLabelDropdown === task.id && renderLabelPickerPopover(task)}
                      {openLinkDropdown === task.id && renderLinkPickerPopover(task)}
                    </div>
                  </div>

                  {/* Detail panel (Context + Changelog tabs) */}
                  {selectedTaskId === task.id && (
                    <div data-testid="briefing-panel" className="ml-0 sm:ml-8 mt-1 mb-2 bg-slate-50 dark:bg-slate-900/80 border border-slate-200 dark:border-blue-500/30 rounded-lg p-3 sm:p-4 text-sm text-slate-700 dark:text-slate-300">
                      {/* Full untruncated title */}
                      <div className="flex items-start justify-between gap-3 mb-3">
                        <h3
                          data-testid={`task-detail-full-title-${task.id}`}
                          className="text-sm font-semibold text-slate-900 dark:text-slate-100 break-words leading-snug"
                        >
                          {task.title}
                        </h3>
                        <div className="flex items-center gap-1 shrink-0">
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setOpenActionMenu(null);
                              setOpenLinkDropdown(null);
                              setOpenLabelDropdown(openLabelDropdown === task.id ? null : task.id);
                            }}
                            className="inline-flex items-center gap-1 px-2 py-1 text-xs rounded-md text-slate-600 dark:text-slate-400 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors"
                            title="Add a label"
                          >
                            <Icon name="label" className="text-xs" />
                            <span className="hidden sm:inline">Label</span>
                          </button>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setOpenActionMenu(null);
                              setOpenLabelDropdown(null);
                              setLinkTarget("");
                              setOpenLinkDropdown(openLinkDropdown === task.id ? null : task.id);
                            }}
                            className="inline-flex items-center gap-1 px-2 py-1 text-xs rounded-md text-slate-600 dark:text-slate-400 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors"
                            title="Add a dependency"
                          >
                            <Icon name="account_tree" className="text-xs" />
                            <span className="hidden sm:inline">Dependency</span>
                          </button>
                        </div>
                      </div>
                      {/* Action buttons */}
                      <div className="flex items-center flex-wrap gap-2 mb-3">
                        <button
                          onClick={() => handleSpawnWithGate(task.id, "comprehensive")}
                          disabled={actionLoading === task.id}
                          className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg bg-green-500/20 text-green-600 dark:text-green-400 hover:bg-green-500/30 transition-colors disabled:opacity-50"
                        >
                          <Icon name="code" className="text-sm" />
                          Comprehensive build
                        </button>
                        <button
                          onClick={() => handleSpawnWithGate(task.id, "quick")}
                          disabled={actionLoading === task.id}
                          className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg bg-amber-500/20 text-amber-600 dark:text-amber-400 hover:bg-amber-500/30 transition-colors disabled:opacity-50"
                        >
                          <Icon name="bolt" className="text-sm" />
                          Quick build
                        </button>
                        <button
                          onClick={() => handleSpawnWithGate(task.id, "plan")}
                          disabled={actionLoading === task.id}
                          className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg bg-purple-500/20 text-purple-600 dark:text-purple-400 hover:bg-purple-500/30 transition-colors disabled:opacity-50"
                        >
                          <Icon name="description" className="text-sm" />
                          Plan
                        </button>
                      </div>
                      {/* Tab bar */}
                      <div className="flex items-center gap-4 mb-3 border-b border-slate-200 dark:border-slate-800 pb-2">
                        <button
                          onClick={() => setDetailTab("context")}
                          className={`text-xs font-medium pb-1 ${
                            detailTab === "context"
                              ? "text-blue-600 dark:text-blue-400 border-b-2 border-blue-400"
                              : "text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"
                          }`}
                        >
                          Context
                        </button>
                        <button
                          data-testid="changelog-tab"
                          onClick={() => setDetailTab("history")}
                          className={`text-xs font-medium pb-1 ${
                            detailTab === "history"
                              ? "text-blue-600 dark:text-blue-400 border-b-2 border-blue-400"
                              : "text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"
                          }`}
                        >
                          Changelog
                        </button>
                        <button
                          data-testid="related-tab"
                          onClick={() => setDetailTab("related")}
                          className={`text-xs font-medium pb-1 ${
                            detailTab === "related"
                              ? "text-blue-600 dark:text-blue-400 border-b-2 border-blue-400"
                              : "text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"
                          }`}
                        >
                          Related
                        </button>
                      </div>

                      {/* Context tab (briefing) */}
                      {detailTab === "context" && (
                        <>
                          {briefingLoading && (
                            <div className="flex items-center gap-2 text-slate-600 dark:text-slate-400">
                              <Icon name="hourglass_empty" className="text-base animate-spin" />
                              Loading context...
                            </div>
                          )}
                          {!briefingLoading && !briefing && (
                            <div className="space-y-3">
                              {task.description && (
                                <div data-testid={`task-summary-${task.id}`}>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Summary</h4>
                                  <p className="text-slate-700 dark:text-slate-300 whitespace-pre-wrap">{task.description}</p>
                                </div>
                              )}
                              {!task.description && (
                                <p className="text-slate-500">No briefing available for this task.</p>
                              )}
                            </div>
                          )}
                          {!briefingLoading && briefing && (
                            <div className="space-y-3">
                              {task.description && (
                                <div data-testid={`task-summary-${task.id}`}>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Summary</h4>
                                  <p className="text-slate-700 dark:text-slate-300 whitespace-pre-wrap">{task.description}</p>
                                </div>
                              )}
                              {briefing.blocked_by.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Waiting on</h4>
                                  <div className="space-y-2">
                                    {briefing.blocked_by.map((b, i) => {
                                      const blockerTask = b.blocker_task ?? null;
                                      const title = blockerTask?.title ?? b.text;
                                      const description = (blockerTask?.description ?? "").trim();
                                      const priority = blockerTask?.priority ?? "";
                                      const status = blockerTask?.status ?? "";
                                      const blockerId = b.blocker_id ?? "";
                                      const idLabel = blockerId ? `\u2192${blockerId}` : "";
                                      const priorityClass = priority && priorityStyles[priority] ? priorityStyles[priority] : "bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-300";
                                      const statusLabel = status === "open" ? "Open" : status === "closed" ? "Closed" : status;
                                      const isClickable = Boolean(blockerId);
                                      return (
                                        <div
                                          key={i}
                                          data-testid={`blocker-card-${i}`}
                                          onClick={() => {
                                            if (isClickable) handleTaskClick(`\u2192${blockerId}`);
                                          }}
                                          className={`rounded-md border p-2 ${
                                            b.resolved
                                              ? "border-green-500/30 bg-green-500/5 opacity-60"
                                              : "border-amber-500/30 bg-amber-500/5"
                                          } ${isClickable ? "cursor-pointer hover:border-amber-400" : ""}`}
                                        >
                                          <div className="flex items-center gap-2 text-xs">
                                            <Icon
                                              name={b.resolved ? "check_circle" : "block"}
                                              className={`text-sm ${b.resolved ? "text-green-600 dark:text-green-400" : "text-amber-600 dark:text-amber-400"}`}
                                            />
                                            {idLabel && (
                                              <span className="font-mono text-slate-600 dark:text-slate-400">Blocked by {idLabel}</span>
                                            )}
                                            {priority && (
                                              <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${priorityClass}`}>
                                                {priority}
                                              </span>
                                            )}
                                            {statusLabel && (
                                              <span className="text-slate-600 dark:text-slate-400">{statusLabel}</span>
                                            )}
                                          </div>
                                          <div className={`mt-1 text-sm font-medium ${b.resolved ? "text-slate-500 line-through" : "text-slate-700 dark:text-slate-200"}`}>
                                            {title}
                                          </div>
                                          {description && (
                                            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400 line-clamp-2">
                                              {description}
                                            </p>
                                          )}
                                          {b.explanation && !b.resolved && (
                                            <p className="mt-2 text-xs italic text-slate-600 dark:text-slate-300">
                                              {b.explanation}
                                            </p>
                                          )}
                                        </div>
                                      );
                                    })}
                                  </div>
                                  {briefing.all_blockers_resolved && (
                                    <p className="mt-2 text-green-600 dark:text-green-400 text-xs flex items-center gap-1">
                                      <Icon name="check_circle" className="text-sm" />
                                      All blockers resolved. Ready to go.
                                    </p>
                                  )}
                                </div>
                              )}

                              {briefing.unblocks.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Finishing this unblocks</h4>
                                  <ul className="space-y-1">
                                    {briefing.unblocks.map((u, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300">
                                        <Icon name="lock_open" className="text-sm text-blue-600 dark:text-blue-400" />
                                        {u}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {briefing.neighbors.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Related tasks</h4>
                                  <ul className="space-y-1">
                                    {briefing.neighbors.map((n, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300">
                                        <Icon name="link" className="text-sm text-slate-500" />
                                        {n}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {briefing.blocked_by.length === 0 && briefing.unblocks.length === 0 && briefing.neighbors.length === 0 && (
                                <p className="text-slate-500">This task is standalone. No blockers, no dependencies, no related tasks.</p>
                              )}
                            </div>
                          )}
                        </>
                      )}

                      {/* Plan attachment link */}
                      {detailTab === "context" && task.plan_path && (
                        <div className="mt-3 flex items-center gap-2 text-xs">
                          <Icon name="task_alt" className="text-blue-600 dark:text-blue-400 text-sm" />
                          <a
                            data-testid={`task-plan-${task.id}`}
                            href={`/chat?file=${encodeURIComponent(task.plan_path)}`}
                            title="Open plan in workspace"
                            onClick={e => {
                              e.preventDefault();
                              navigate(`/chat?file=${encodeURIComponent(task.plan_path!)}`);
                            }}
                            className="text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 underline underline-offset-2"
                          >
                            Plan attached
                          </a>
                        </div>
                      )}

                      {/* Notes editor: shown at the bottom of the context tab */}
                      {detailTab === "context" && (
                        <div className="mt-4 border-t border-slate-200 dark:border-slate-700 pt-4">
                          <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-2">Notes</h4>
                          <textarea
                            data-testid="task-notes-editor"
                            className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-600 rounded px-3 py-2 text-sm text-slate-800 dark:text-slate-200 placeholder-slate-500 resize-none focus:outline-none focus:ring-1 focus:ring-blue-500"
                            rows={4}
                            placeholder="Add a note..."
                            value={notesValue}
                            onChange={e => { setNotesValue(e.target.value); setNotesSaved(false); }}
                          />
                          <div className="flex items-center gap-2 mt-1">
                            <button
                              data-testid="task-notes-save"
                              className="text-xs px-3 py-1 rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50"
                              disabled={notesSaving}
                              onClick={async () => {
                                if (!task) return;
                                const notesRepoPath = resolveMutationRepoPath(task);
                                setNotesSaving(true);
                                try {
                                  await api.patch(
                                    `/tasks/${task.id}`,
                                    notesRepoPath
                                      ? { notes: notesValue, repo_path: notesRepoPath }
                                      : { notes: notesValue }
                                  );
                                  setTasks(prev => prev.map(t => t.id === task.id ? { ...t, notes: notesValue } : t));
                                  setNotesSaved(true);
                                } catch (e) {
                                  surfaceProjectSwitchError(e);
                                } finally {
                                  setNotesSaving(false);
                                }
                              }}
                            >
                              {notesSaving ? "Saving…" : "Save"}
                            </button>
                            {notesSaved && <span className="text-xs text-green-600 dark:text-green-400">Saved</span>}
                          </div>
                        </div>
                      )}

                      {/* Changelog tab (trace / attribution chain) */}
                      {detailTab === "history" && (
                        <div data-testid="trace-panel">
                          {traceLoading && (
                            <div className="flex items-center gap-2 text-slate-600 dark:text-slate-400">
                              <Icon name="hourglass_empty" className="text-base animate-spin" />
                              Loading history...
                            </div>
                          )}
                          {!traceLoading && !trace && (
                            <p className="text-slate-500">No history available for this task.</p>
                          )}
                          {!traceLoading && trace && (
                            <div className="space-y-3">
                              {trace.specs.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Specs</h4>
                                  <ul className="space-y-1">
                                    {trace.specs.map((s, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300">
                                        <Icon name="description" className="text-sm text-purple-600 dark:text-purple-400" />
                                        {s}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {trace.drafts.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Drafts</h4>
                                  <ul className="space-y-1">
                                    {trace.drafts.map((d, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300">
                                        <Icon name="edit_note" className="text-sm text-amber-600 dark:text-amber-400" />
                                        {d}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {trace.agentfiles.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Agent work</h4>
                                  <ul className="space-y-1">
                                    {trace.agentfiles.map((a, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300">
                                        <Icon name="smart_toy" className="text-sm text-cyan-600 dark:text-cyan-400" />
                                        {a}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {trace.depends_on.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Depends on</h4>
                                  <ul className="space-y-1">
                                    {trace.depends_on.map((dep, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300">
                                        <Icon name="arrow_back" className="text-sm text-orange-600 dark:text-orange-400" />
                                        {dep}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {trace.blocks.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Blocks</h4>
                                  <ul className="space-y-1">
                                    {trace.blocks.map((b, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300">
                                        <Icon name="arrow_forward" className="text-sm text-blue-600 dark:text-blue-400" />
                                        {b}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {trace.commits.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-1">Commits</h4>
                                  <ul className="space-y-1">
                                    {trace.commits.map((c, i) => (
                                      <li key={i} className="flex items-center gap-2 text-slate-700 dark:text-slate-300 font-mono text-xs">
                                        <Icon name="commit" className="text-sm text-green-600 dark:text-green-400" />
                                        {c}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {trace.specs.length === 0 && trace.drafts.length === 0 && trace.agentfiles.length === 0 && trace.depends_on.length === 0 && trace.blocks.length === 0 && trace.commits.length === 0 && (
                                <p className="text-slate-500">No history yet. Specs, drafts, commits, and connections will appear here as work happens.</p>
                              )}
                            </div>
                          )}
                        </div>
                      )}

                      {/* Related tab (cross-integration context) */}
                      {detailTab === "related" && (
                        <div data-testid="related-panel">
                          {linkedLoading && (
                            <div className="flex items-center gap-2 text-slate-600 dark:text-slate-400">
                              <Icon name="hourglass_empty" className="text-base animate-spin" />
                              Finding related items...
                            </div>
                          )}
                          {!linkedLoading && linkedContext && (
                            <div className="space-y-4">
                              {linkedContext.emails.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-2">Related emails</h4>
                                  <div className="space-y-2">
                                    {linkedContext.emails.map((email) => (
                                      <div
                                        key={email.id}
                                        onClick={() => window.open(`https://mail.google.com/mail/u/0/#inbox/${encodeURIComponent(email.id)}`, '_blank', 'noopener,noreferrer')}
                                        className="flex items-start gap-2 p-2 rounded-md bg-slate-100 dark:bg-slate-800/50 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer transition-colors"
                                      >
                                        <Icon name="mail" className="text-blue-600 dark:text-blue-400 mt-0.5" size={14} />
                                        <div className="flex-1 min-w-0">
                                          <p className="text-slate-800 dark:text-slate-200 text-sm truncate">{email.subject}</p>
                                          <p className="text-slate-500 text-xs">{email.from}</p>
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                </div>
                              )}

                              {linkedContext.events.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-2">Related events</h4>
                                  <div className="space-y-2">
                                    {linkedContext.events.map((ev) => (
                                      <div
                                        key={ev.id}
                                        onClick={() => window.open('https://calendar.google.com', '_blank', 'noopener,noreferrer')}
                                        className="flex items-start gap-2 p-2 rounded-md bg-slate-100 dark:bg-slate-800/50 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer transition-colors"
                                      >
                                        <Icon name="event" className="text-purple-600 dark:text-purple-400 mt-0.5" size={14} />
                                        <div className="flex-1 min-w-0">
                                          <p className="text-slate-800 dark:text-slate-200 text-sm">{ev.summary}</p>
                                          {ev.start && (
                                            <p className="text-slate-500 text-xs">
                                              {(() => {
                                                try {
                                                  const d = new Date(ev.start);
                                                  return d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }) + ' at ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
                                                } catch { return ev.start; }
                                              })()}
                                            </p>
                                          )}
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                </div>
                              )}

                              {linkedContext.files.length > 0 && (
                                <div>
                                  <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide mb-2">Related files</h4>
                                  <div className="space-y-2">
                                    {linkedContext.files.map((file) => (
                                      <a
                                        key={file.id}
                                        href={file.webViewLink || '#'}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        className="flex items-start gap-2 p-2 rounded-md bg-slate-100 dark:bg-slate-800/50 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors block"
                                      >
                                        <Icon name="description" className="text-emerald-400 mt-0.5" size={14} />
                                        <div className="flex-1 min-w-0">
                                          <p className="text-slate-800 dark:text-slate-200 text-sm truncate">{file.name}</p>
                                        </div>
                                        <Icon name="open_in_new" className="text-slate-500" size={12} />
                                      </a>
                                    ))}
                                  </div>
                                </div>
                              )}

                              {linkedContext.emails.length === 0 && linkedContext.events.length === 0 && linkedContext.files.length === 0 && (
                                <p className="text-slate-500">No related emails, events, or files found for this task.</p>
                              )}
                            </div>
                          )}
                          {!linkedLoading && !linkedContext && (
                            <p className="text-slate-500">No related items found.</p>
                          )}
                        </div>
                      )}

                      <div className="mt-3 flex items-center justify-end">
                        <button
                          type="button"
                          data-testid={`handoff-task-${task.id}`}
                          title="Start a new Claude or Gemini agent that picks up this work"
                          onClick={() => setHandoffTask(task)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg bg-blue-500/15 text-blue-600 dark:text-blue-400 hover:bg-blue-500/25 transition-colors"
                        >
                          <Icon name="swap_horiz" className="text-sm" />
                          Continue with another AI
                        </button>
                      </div>

                      <ReceiptPanel
                        taskId={task.id}
                        onActionComplete={() => {
                          fetchTasks();
                          fetchTrace(task.id);
                        }}
                      />

                      {/* Link a commit to this task */}
                      <div className="mt-4 pt-3 border-t border-slate-200 dark:border-slate-800">
                        {commitTaskId === task.id ? (
                          <div className="space-y-2">
                            <h4 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide">Link a commit to this task</h4>
                            <div className="flex items-center gap-2">
                              <input
                                type="text"
                                value={commitMessage}
                                onChange={(e) => setCommitMessage(e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") handleCommit(task.id);
                                  if (e.key === "Escape") { setCommitTaskId(null); setCommitMessage(""); setCommitResult(null); }
                                }}
                                placeholder="What did you change?"
                                className="flex-1 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-sm text-slate-700 dark:text-slate-300 placeholder-slate-600 focus:outline-none focus:border-blue-500"
                                autoFocus
                                data-testid="commit-message-input"
                              />
                              <button
                                onClick={() => handleCommit(task.id)}
                                disabled={commitLoading || !commitMessage.trim()}
                                className="px-3 py-1.5 bg-green-600 hover:bg-green-700 disabled:opacity-40 disabled:cursor-not-allowed rounded-lg text-sm text-white flex items-center gap-1.5"
                                data-testid="commit-submit-btn"
                              >
                                <Icon name="commit" className="text-sm" />
                                {commitLoading ? "Saving..." : "Save"}
                              </button>
                              <button
                                onClick={() => { setCommitTaskId(null); setCommitMessage(""); setCommitResult(null); }}
                                className="p-1.5 text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"
                                title="Cancel"
                              >
                                <Icon name="close" className="text-sm" />
                              </button>
                            </div>
                            {commitResult && (
                              <p data-testid="commit-result" className="text-xs text-green-600 dark:text-green-400 flex items-center gap-1">
                                <Icon name="check_circle" className="text-sm" />
                                {commitResult}
                              </p>
                            )}
                          </div>
                        ) : (
                          <button
                            onClick={() => { setCommitTaskId(task.id); setCommitResult(null); }}
                            className="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 transition-colors"
                            data-testid="commit-trigger-btn"
                          >
                            <Icon name="commit" className="text-sm" />
                            Link a commit to this task
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
                )}
              </SortableTaskWrapper>
                      </div>
                      );
                    })}
                  </SortableContext>
                  </Fragment>
              ))}
            </div>
            <DragOverlay>
              {activeDragId ? (
                <div className="bg-white dark:bg-slate-900/90 border border-blue-500/60 rounded-lg px-4 py-3 flex items-center gap-3 shadow-xl opacity-90">
                  <Icon name="drag_indicator" className="text-slate-600 dark:text-slate-400 text-lg" />
                  <span className="text-sm text-slate-700 dark:text-slate-300">
                    {tasks.find((t) => t.id === activeDragId)?.title ?? activeDragId}
                  </span>
                </div>
              ) : null}
            </DragOverlay>
            </DndContext>}

            {/* Footer */}
            <div className="flex items-center justify-between mt-6 text-sm" data-testid="tasks-footer">
              <div className="flex items-center gap-4 flex-wrap">
                <span className="text-slate-600 dark:text-slate-400" data-testid="footer-open-count">
                  <span className="text-slate-900 dark:text-white font-medium">{visibleCount}</span> Open
                </span>
                <span className="text-slate-600 dark:text-slate-400" data-testid="footer-closed-count">
                  <span className="text-slate-900 dark:text-white font-medium">
                    {includesClosedStatus || serverClosedCount === null ? closedCount : serverClosedCount}
                  </span> Closed
                </span>
                {filtersHidingAllTasks && (
                  <span className="text-slate-500 text-xs" data-testid="filters-hiding-hint">
                    {openCount} open total &middot; 0 match your filters &middot;{" "}
                    <button
                      onClick={clearAllFilters}
                      className="text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 underline"
                      data-testid="clear-filters-btn"
                    >
                      Clear filters
                    </button>
                  </span>
                )}

              </div>
              <span className="text-slate-600 text-xs">
                Press <kbd className="px-1.5 py-0.5 bg-slate-100 dark:bg-slate-800 rounded text-slate-600 dark:text-slate-400">/</kbd> for new task
              </span>
            </div>
          </>
        )}

      <TasksAuditModal
        open={auditModalOpen}
        onClose={() => setAuditModalOpen(false)}
        onTasksChanged={() => {
          fetchTasks();
        }}
      />

      <PlanWavesPanel
        open={wavesModalOpen}
        onClose={() => {
          setWavesModalOpen(false);
          // Refresh wave assignments so badges update after a plan run.
          api.get<{ assignments: Record<string, number> }>('/tasks/waves/assignments')
            .then((res) => setWaveAssignments(res.assignments ?? {}))
            .catch(() => {});
        }}
      />

      <ConfirmModal
        open={deleteAllConfirmOpen}
        title={`Delete all ${filteredTasks.length} task${filteredTasks.length === 1 ? "" : "s"}?`}
        message="This removes every task currently visible with your filters. It cannot be undone."
        confirmLabel="Delete all"
        danger
        onConfirm={executeDeleteAll}
        onCancel={() => setDeleteAllConfirmOpen(false)}
      />

      <HandoffRuntimeModal
        isOpen={handoffTask !== null}
        onClose={() => setHandoffTask(null)}
        taskId={handoffTask?.id}
        onHandedOff={() => {
          fetchTasks();
          if (handoffTask) {
            fetchTrace(handoffTask.id);
          }
        }}
      />

      {/* Undo delete toast */}
      {/* Priority reason prompt */}
      {pendingPriorityChange && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
          <div className="bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-xl shadow-xl p-5 w-80 space-y-3">
            <div className="text-sm font-medium text-slate-800 dark:text-slate-200">
              Why are you changing the priority?
            </div>
            <p className="text-xs text-slate-600 dark:text-slate-400">Optional. Press Skip to change without a note.</p>
            <input
              type="text"
              value={priorityReason}
              onChange={(e) => setPriorityReason(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") commitPriorityChange();
                if (e.key === "Escape") commitPriorityChange(true);
              }}
              placeholder="e.g. customer request, blocking release..."
              className="w-full px-3 py-2 bg-white dark:bg-slate-900 border border-slate-600 rounded-lg text-sm text-slate-800 dark:text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500"
              autoFocus
            />
            <div className="flex items-center justify-end gap-2">
              <button
                onClick={() => commitPriorityChange(true)}
                className="px-3 py-1.5 text-xs text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 transition-colors"
              >
                Skip
              </button>
              <button
                onClick={() => commitPriorityChange()}
                className="px-3 py-1.5 text-xs bg-blue-600 hover:bg-blue-500 text-white rounded-lg transition-colors"
              >
                Save
              </button>
            </div>
          </div>
        </div>
      )}

      {closeError && (
        <div
          data-testid="close-task-error-toast"
          className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 flex items-center gap-3 bg-red-950 border border-red-700 text-sm text-red-200 px-4 py-3 rounded-xl shadow-lg"
        >
          <span>{closeError}</span>
          <button
            data-testid="close-task-error-dismiss"
            onClick={() => setCloseError(null)}
            className="font-medium text-red-600 dark:text-red-400 hover:text-red-700 dark:hover:text-red-300"
          >
            Dismiss
          </button>
        </div>
      )}

      {pendingClaritySpawn && (
        <div
          data-testid="task-clarity-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60"
          onClick={(e) => { if (e.target === e.currentTarget) setPendingClaritySpawn(null) }}
        >
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl p-6 max-w-lg w-full mx-4 shadow-xl">
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-slate-900 dark:text-white text-lg font-semibold">Clarify before building</h2>
              <button
                type="button"
                onClick={() => setPendingClaritySpawn(null)}
                className="text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                aria-label="Close"
              >
                <Icon name="close" />
              </button>
            </div>
            <p className="text-sm text-slate-600 dark:text-slate-400 mb-4">
              Fix these issues first, then the build will start automatically.
            </p>
            <NeedsClarityChip
              mode="task"
              taskId={pendingClaritySpawn.taskId}
              checks={pendingClaritySpawn.checks}
              onResolved={() => {
                const { taskId, spawnMode } = pendingClaritySpawn;
                setPendingClaritySpawn(null);
                spawnAgentForTask(taskId, spawnMode);
              }}
            />
          </div>
        </div>
      )}

      {newTaskModalOpen && (
        <div
          data-testid="new-task-modal"
          role="dialog"
          aria-modal="true"
          aria-labelledby="new-task-modal-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          onClick={(e) => {
            if (e.target === e.currentTarget && !modalSubmitting) setNewTaskModalOpen(false);
          }}
        >
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl shadow-xl w-full max-w-lg p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h2 id="new-task-modal-title" className="text-base font-semibold text-slate-900 dark:text-white">
                New Task
              </h2>
              <button
                type="button"
                onClick={() => setNewTaskModalOpen(false)}
                className="text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-white transition-colors"
                aria-label="Close new task modal"
              >
                <Icon name="close" />
              </button>
            </div>
            <div className="space-y-3">
              <div>
                <label
                  htmlFor="new-task-title-input"
                  className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1"
                >
                  Title
                </label>
                <input
                  id="new-task-title-input"
                  data-testid="new-task-modal-title-input"
                  type="text"
                  autoFocus
                  value={modalTitle}
                  onChange={(e) => setModalTitle(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") setNewTaskModalOpen(false);
                  }}
                  placeholder="Short, clear task title"
                  className="w-full px-3 py-2 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-blue-500"
                />
              </div>
              <div>
                <label
                  htmlFor="new-task-desc-input"
                  className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1"
                >
                  Description <span className="font-normal text-slate-400 dark:text-slate-500">(optional)</span>
                </label>
                <textarea
                  id="new-task-desc-input"
                  data-testid="new-task-modal-description-input"
                  rows={3}
                  value={modalDescription}
                  onChange={(e) => setModalDescription(e.target.value)}
                  placeholder="Context, acceptance criteria, or notes for an agent..."
                  className="w-full px-3 py-2 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-blue-500 resize-none"
                />
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label
                    htmlFor="new-task-priority-select"
                    className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1"
                  >
                    Priority
                  </label>
                  <select
                    id="new-task-priority-select"
                    data-testid="new-task-modal-priority-select"
                    value={modalPriority}
                    onChange={(e) => setModalPriority(e.target.value)}
                    className="w-full px-3 py-2 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-blue-500"
                  >
                    {PRIORITIES.map((p) => (
                      <option key={p} value={p}>
                        {p} ({priorityLabels[p]})
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label
                    htmlFor="new-task-dep-input"
                    className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1"
                  >
                    Dependency <span className="font-normal text-slate-400 dark:text-slate-500">(optional)</span>
                  </label>
                  <div className="flex items-center gap-1.5">
                    <select
                      aria-label="Dependency relation"
                      data-testid="new-task-modal-dep-relation"
                      value={modalDepRelation}
                      onChange={(e) => setModalDepRelation(e.target.value as "depends-on" | "blocks")}
                      className="px-2 py-2 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg text-xs text-slate-800 dark:text-slate-200 focus:outline-none focus:border-blue-500 shrink-0"
                    >
                      <option value="depends-on">Blocked by</option>
                      <option value="blocks">Blocks</option>
                    </select>
                    <input
                      id="new-task-dep-input"
                      data-testid="new-task-modal-dep-target"
                      type="text"
                      value={modalDepTarget}
                      onChange={(e) => setModalDepTarget(e.target.value)}
                      placeholder="#3280"
                      className="w-full min-w-0 px-2.5 py-2 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-blue-500"
                    />
                  </div>
                </div>
              </div>
            </div>
            <div className="flex items-center justify-end gap-2 pt-2 border-t border-slate-200 dark:border-slate-800">
              <button
                type="button"
                onClick={() => setNewTaskModalOpen(false)}
                disabled={modalSubmitting}
                className="px-3 py-1.5 text-sm text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="new-task-modal-submit"
                onClick={createFullTask}
                disabled={modalSubmitting || !modalTitle.trim()}
                className="px-4 py-1.5 text-sm font-medium bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white rounded-lg transition-colors"
              >
                {modalSubmitting ? "Creating..." : "Create task"}
              </button>
            </div>
          </div>
        </div>
      )}

      {undoDelete && (
        <div
          data-testid="undo-delete-task-toast"
          className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 flex items-center gap-3 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-sm text-slate-800 dark:text-slate-200 px-4 py-3 rounded-xl shadow-lg"
        >
          <span>Task deleted.</span>
          <button
            data-testid="undo-delete-task-button"
            onClick={handleUndo}
            className="font-medium text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300"
          >
            Undo
          </button>
        </div>
      )}
    </div>
    </PageShell>
  );
}
