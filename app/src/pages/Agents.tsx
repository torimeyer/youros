import { useState, useEffect, useRef, useCallback, useMemo } from "react";
import { TodayDigestPanel, type DigestData } from "./TodayDigestPanel";
import { useSearchParams, useNavigate } from 'react-router-dom';
import PageShell from "../components/PageShell";
import Icon from "../components/Icon";
import TemplateCard, { type TemplateCardProps } from "../components/TemplateCard";
import { AgentChatThread } from "../components/AgentChatThread";
import ConfirmModal from "../components/ConfirmModal";
import { useConfirm } from "../hooks/useConfirm";
import { useNowTick } from "../hooks/useNowTick";
import { api, ApiError, ApiTimeoutError } from "../lib/api";
import { apiFetch, type RemoteSessionState } from "../lib/remoteCsrf";
import {
  getHostPlatformCopy,
  normalizeHostPlatformLabel,
  useHostPlatformCopy,
  type HostPlatformCopy,
  type KnownHostPlatform,
} from "../lib/hostPlatformCopy";
import { isDemoMode, useDemoMode } from "../lib/demoMode";
import { isNativeIos } from "../lib/serverOrigin";
import { onAgentsChange, addDismissed, isDismissed, clearDismissed } from "../lib/sidebarBus";
import { useRunningAgentsStore } from "../stores/runningAgents";
import { useGrantsStore } from "../stores/grantsStore";
import { useLocksStore, type LockSnapshot } from "../stores/locksStore";
import { isAgentStatusNotificationEnabled, useNotificationStore, whenSwitchesAreKnown } from "../stores/notifications";
import { privacyEpoch } from "../lib/privacyEpoch";
import { useAppStore, type CustomAgentTemplate } from "../stores/app";
import { AGENT_GROUPS, AGENT_LINEUP, type AgentQuestion } from "../data/agentLineup";
import { TimePill } from "../lib/timePill";
import {
  type ActiveWorkflowRun,
  type ActiveWorkflowRunStatus,
  type AgentInfo,
  agentTitleParts,
  isAgentActive,
  isUserSpawnedAgent,
  computeAgentGhostState,
  isTerminalAgentStatus,
  formatAgentErrorSummary,
  formatAgentAiMismatchNote,
  formatLimitRaiseChange,
  formatProviderLabel,
} from "../lib/agentUtils";
import { renderMarkdown } from "../lib/markdown";
import { hasSpeakerPrefixes, parseTranscript } from "../lib/transcript";
import { Button, EmptyState, Card, PageHeader, PageExplainer, FilterTabs, LoadingState, ErrorBanner } from "../components/ui";
import AgentInsights from "../components/AgentInsights";
import AgentTemplateFileUpload from "../components/AgentTemplateFileUpload";
import { RoadmapCards } from "../components/RoadmapCards";
import { parseRoadmapJson, type RoadmapQuarter } from "../lib/parseRoadmapJson";
import { formatTokenBudget } from "../lib/budgetDisplay";
import { RecentAgentActions } from "../components/RecentAgentActions";
import { isChatAgent, useChatFilter, ChatFilterChip } from "../components/AgentsFilter";
import { VirtualList } from "../components/VirtualList";
import ReceiptPanel, { type ReceiptData } from "../components/ReceiptPanel";
import ReviewGate, {
  getReviewBadgeStyle,
  getReviewPillLabel,
  type ReviewRecord,
} from "../components/ReviewGate";
import { LiveTaskPlan } from "../components/TodoListPanel";
import HandoffRuntimeModal from "../components/HandoffRuntimeModal";
import { copyTextSafely, pathBasename } from "../lib/platform";
import { usePageRefresh } from "../hooks/usePullToRefresh";

type AgentWithTaskMeta = AgentInfo & {
  task_id?: string | null;
  needle_id?: string | null;
  receipt?: ReceiptData | null;
};

function resolveAgentTaskId(agent: AgentInfo): string | undefined {
  const meta = agent as AgentWithTaskMeta;
  return meta.task_id ?? meta.needle_id ?? undefined;
}

function resolveAgentReceipt(agent: AgentInfo): ReceiptData | null | undefined {
  return (agent as AgentWithTaskMeta).receipt;
}


// Re-export so tests can still import these from './Agents'
export { friendlyAgentName, isMainSession, isUserSpawnedAgent, TERMINAL_AGENT_STATUSES } from "../lib/agentUtils";

const BASE_TABS = ["Active", "Recent", "Templates", "Teams"];

// Agent Teams types (→2147)
interface AgentTeamMember {
  agent_name: string;
  role: string;
  joined_at: string;
}

interface AgentTeam {
  id: string;
  parent_task_id: string;
  description: string;
  members: AgentTeamMember[];
  task_ids: string[];
  created_at: string;
}

// Team membership is optional and may overlap. Each live worker gets one card.
function groupLiveWorkers(rows: AgentInfo[], teams: AgentTeam[]) {
  const remaining = new Set(rows.map(row => row.name))
  const groups: { team?: AgentTeam; workers: AgentInfo[] }[] = []
  for (const team of teams) {
    if (!team.parent_task_id || !Array.isArray(team.members)) continue
    const names = new Set(team.members.map(member => member.agent_name))
    const workers = rows.filter(row => remaining.has(row.name) && names.has(row.name))
    if (workers.length < 2) continue
    groups.push({ team, workers })
    for (const row of workers) remaining.delete(row.name)
  }
  if (remaining.size) groups.push({ workers: rows.filter(row => remaining.has(row.name)) })
  return groups
}

// When Claude runs on a subscription (the `claude` CLI), agents whose
// source falls through to the autonomous-backend default of "api" should be
// shown as "Subscription" in the UI. See app/src/lib/budgetDisplay.ts.
function formatAgentSource(source: string | undefined | null): string {
  if (!source || source === "api" || source === "claude-code") return "Subscription";
  return source;
}

// Statuses the "Hiding cancelled" chip hides by default. ``failed`` and
// ``completed`` are intentionally NOT in this list: a genuine failure or
// success should always be visible in Recent even when the user has the
// chip set to hide cancellations. Keeping the other cancellation-synonyms
// in place preserves existing behavior where a cancel-all flood does not
// drown out the completed rows the user actually cares about.
export const CANCELLED_SYNONYM_STATUSES = [
  "cancelled",
  "terminated_stale",
  "killed",
  "abandoned",
  "stopped",
] as const;

/* ---------- Icon Picker ---------- */
const ICON_PICKER_ICONS = [
  // General
  "smart_toy", "psychology", "search", "edit", "code", "bug_report",
  "rocket_launch", "summarize", "today", "mail",
  // Business
  "business", "campaign", "article", "assignment_ind", "analytics",
  "trending_up",
  // Creative
  "edit_note", "share", "title", "spellcheck", "label", "brush", "palette",
  // Communication
  "question_answer", "support_agent", "forward_to_inbox", "outgoing_mail",
  "record_voice_over",
  // Education
  "school", "menu_book", "quiz", "format_quote", "format_list_numbered",
  // Home / Lifestyle
  "restaurant", "shopping_cart", "flight_takeoff", "redeem", "home",
  // Tech
  "storage", "security", "speed", "engineering", "architecture", "api", "build",
  // Status
  "check_circle", "warning", "info", "help_outline",
];

function IconPicker({
  value,
  onChange,
}: {
  value: string;
  onChange: (icon: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);

  // Close on outside click
  useEffect(() => {
    if (!open) return;
    function handleClick(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClick);
    return () => document.removeEventListener("mousedown", handleClick);
  }, [open]);

  const filtered = search.trim()
    ? ICON_PICKER_ICONS.filter((ic) =>
        ic.toLowerCase().includes(search.trim().toLowerCase()),
      )
    : ICON_PICKER_ICONS;

  return (
    <div ref={containerRef} className="relative mb-4">
      <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Icon</label>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="flex items-center gap-2 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm hover:border-blue-500 transition-colors w-full text-left"
        data-testid="icon-picker-trigger"
      >
        <Icon name={value} size={20} className="text-blue-600 dark:text-blue-400" />
        <span className="flex-1">{value}</span>
        <Icon name={open ? "expand_less" : "expand_more"} size={18} className="text-slate-500" />
      </button>

      {open && (
        <div className="absolute z-50 mt-1 left-0 right-0 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-xl shadow-xl p-3 max-h-80 overflow-y-auto" data-testid="icon-picker-dropdown">
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search icons..."
            className="w-full bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 mb-2"
            data-testid="icon-picker-search"
            autoFocus
          />
          {filtered.length === 0 ? (
            <p className="text-xs text-slate-500 text-center py-2">No matching icons</p>
          ) : (
            <div className="grid grid-cols-8 gap-1" data-testid="icon-picker-grid">
              {filtered.map((ic) => (
                <button
                  key={ic}
                  type="button"
                  onClick={() => {
                    onChange(ic);
                    setOpen(false);
                    setSearch("");
                  }}
                  title={ic}
                  aria-label={ic}
                  className={`flex items-center justify-center p-1.5 rounded-lg transition-colors ${
                    ic === value
                      ? "bg-blue-500/20 text-blue-600 dark:text-blue-400 ring-1 ring-blue-500"
                      : "text-slate-600 dark:text-slate-400 hover:bg-slate-200 dark:hover:bg-slate-700 hover:text-slate-900 dark:hover:text-white"
                  }`}
                  data-testid={`icon-option-${ic}`}
                >
                  <Icon name={ic} size={22} />
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

type CustomTemplate = CustomAgentTemplate;

/* ---------- Template Input Helpers ---------- */

function buildMessage(inputs: UserInput[], values: Record<string, string>): string {
  return inputs
    .filter((inp) => values[inp.key]?.trim())
    .map((inp) => `${inp.label}: ${values[inp.key].trim()}`)
    .join("\n");
}

function ChipsField({ input, value, onChange, autoFocus }: {
  input: UserInput;
  value: string;
  onChange: (v: string) => void;
  autoFocus?: boolean;
}) {
  const [otherOpen, setOtherOpen] = useState(false);
  const [otherText, setOtherText] = useState("");
  const isKnown = (input.options ?? []).includes(value);
  const isOther = value !== "" && !isKnown;

  const selectKnown = (opt: string) => {
    setOtherOpen(false);
    onChange(opt);
  };
  const openOther = () => {
    setOtherOpen(true);
    onChange(otherText);
  };

  return (
    <div>
      <div className="flex flex-wrap gap-2">
        {(input.options ?? []).map((opt) => (
          <button key={opt} type="button" onClick={() => selectKnown(opt)}
            className={`px-3 py-1 rounded-full text-xs border transition-colors ${
              value === opt
                ? "border-blue-500 bg-blue-500/20 text-blue-700 dark:text-blue-300"
                : "border-slate-600 text-slate-600 dark:text-slate-400 hover:border-slate-400 hover:text-slate-700 dark:hover:text-slate-300"
            }`}>
            {opt}
          </button>
        ))}
        <button type="button" onClick={openOther}
          className={`px-3 py-1 rounded-full text-xs border transition-colors ${
            isOther || otherOpen
              ? "border-blue-500 bg-blue-500/20 text-blue-700 dark:text-blue-300"
              : "border-slate-600 text-slate-600 dark:text-slate-400 hover:border-slate-400 hover:text-slate-700 dark:hover:text-slate-300"
          }`}>
          Other
        </button>
      </div>
      {otherOpen && (
        <input type="text" value={otherText} autoFocus={autoFocus}
          onChange={(e) => { setOtherText(e.target.value); onChange(e.target.value); }}
          placeholder="Type your own..."
          className="mt-2 w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500" />
      )}
    </div>
  );
}

function MultiChipsField({ input, value, onChange }: {
  input: UserInput;
  value: string;
  onChange: (v: string) => void;
}) {
  const selected = value ? value.split(", ").filter(Boolean) : [];
  const toggle = (opt: string) => {
    const next = selected.includes(opt)
      ? selected.filter((s) => s !== opt)
      : [...selected, opt];
    onChange(next.join(", "));
  };
  return (
    <div className="flex flex-wrap gap-2">
      {(input.options ?? []).map((opt) => (
        <button key={opt} type="button" onClick={() => toggle(opt)}
          className={`px-3 py-1 rounded-full text-xs border transition-colors ${
            selected.includes(opt)
              ? "border-blue-500 bg-blue-500/20 text-blue-700 dark:text-blue-300"
              : "border-slate-600 text-slate-600 dark:text-slate-400 hover:border-slate-400 hover:text-slate-700 dark:hover:text-slate-300"
          }`}>
          {opt}
        </button>
      ))}
    </div>
  );
}

/* ---------- Template Editor Modal ---------- */
// prompt_template is the system prompt shown read-only in detail view.
// userMessage is what the user types before spawning.
function TemplateEditorModal({
  initial,
  isNew,
  promptTemplate,
  templateId,
  source,
  aliases,
  userInputs,
  declaredMcps,
  declaredSkills,
  workspaceMcps,
  onSpawn,
  onSave,
  onCancel,
  onDescriptionSaved,
}: {
  initial: CustomTemplate | null;
  isNew: boolean;
  promptTemplate?: string;
  templateId?: string;
  source?: string;
  aliases?: string[];
  userInputs?: UserInput[];
  declaredMcps?: string[];
  declaredSkills?: string[];
  workspaceMcps?: string[];
  onSpawn: (t: CustomTemplate, userMessage: string) => void;
  onSave: (t: CustomTemplate) => void;
  onCancel: () => void;
  onDescriptionSaved?: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [icon, setIcon] = useState(initial?.icon ?? "smart_toy");
  const [model, setModel] = useState(initial?.model ?? "sonnet");
  const [budget, setBudget] = useState(initial?.budget ?? 2.0);
  // Structured field values for per-template inputs
  const [fieldValues, setFieldValues] = useState<Record<string, string>>({});
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const answers = Object.fromEntries(
    (userInputs ?? []).map((inp) => [inp.key, fieldValues[inp.key] ?? inp.default ?? ""]),
  );
  // The question someone tried to skip.
  const [unanswered, setUnanswered] = useState<string | null>(null);
  const submit = () => {
    const skipped = (userInputs ?? []).find((inp) => inp.required && !answers[inp.key].trim());
    if (skipped) {
      setUnanswered(skipped.key);
      document.getElementById(`template-answer-${skipped.key}`)?.focus();
      return;
    }
    onSpawn(current, userInputs && userInputs.length > 0 ? buildMessage(userInputs, answers) : userMessage);
  };
  // Legacy single textarea for templates without userInputs
  const [userMessage, setUserMessage] = useState("");

  // Reset field values when the template changes
  useEffect(() => {
    setFieldValues({});
    setUnanswered(null);
    setAdvancedOpen(false);
    setUserMessage("");
  }, [initial?.name]);

  // Alias editing state
  const [aliasValue, setAliasValue] = useState("");
  const [aliasLoading, setAliasLoading] = useState(false);
  const [aliasError, setAliasError] = useState("");
  const [aliasSaved, setAliasSaved] = useState(false);
  const [promptExpanded, setPromptExpanded] = useState(false);

  // Escape cancels the modal.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);

  // Description editing state (detail view only). ``descriptionBaseline``
  // is the last saved value so Save only lights up when the user has
  // actually typed something new.
  const [descriptionLoading, setDescriptionLoading] = useState(false);
  const [descriptionError, setDescriptionError] = useState("");
  const [descriptionSaved, setDescriptionSaved] = useState(false);
  const [descriptionBaseline, setDescriptionBaseline] = useState(initial?.description ?? "");
  const descriptionDirty = description.trim() !== descriptionBaseline.trim();

  // Fetch existing alias when opening detail view
  useEffect(() => {
    if (!isNew && templateId) {
      api.get<{ alias: string | null }>(`/agents/templates/${templateId}/alias`)
        .then((data) => {
          if (data.alias) setAliasValue(data.alias);
        })
        .catch(() => { /* non-fatal */ });
    }
  }, [isNew, templateId]);

  const handleSaveAlias = async () => {
    if (!templateId) return;
    setAliasLoading(true);
    setAliasError("");
    setAliasSaved(false);
    try {
      await api.patch(`/agents/templates/${templateId}/alias`, {
        alias: aliasValue.trim() || null,
      });
      setAliasSaved(true);
      setTimeout(() => setAliasSaved(false), 2000);
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : (err instanceof Error ? err.message : String(err));
      setAliasError(msg);
    } finally {
      setAliasLoading(false);
    }
  };

  const handleClearAlias = async () => {
    if (!templateId) return;
    setAliasLoading(true);
    setAliasError("");
    try {
      await api.patch(`/agents/templates/${templateId}/alias`, { alias: null });
      setAliasValue("");
      setAliasSaved(true);
      setTimeout(() => setAliasSaved(false), 2000);
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : (err instanceof Error ? err.message : String(err));
      setAliasError(msg);
    } finally {
      setAliasLoading(false);
    }
  };

  const handleSaveDescription = async () => {
    if (!templateId) return;
    const trimmed = description.trim();
    if (!trimmed) {
      setDescriptionError("Description cannot be empty.");
      return;
    }
    setDescriptionLoading(true);
    setDescriptionError("");
    setDescriptionSaved(false);
    try {
      const res = await api.patch<{ template: { description?: string } }>(
        `/agents/templates/${templateId}/description`,
        { description: trimmed },
      );
      const saved = res?.template?.description ?? trimmed;
      setDescription(saved);
      setDescriptionBaseline(saved);
      setDescriptionSaved(true);
      setTimeout(() => setDescriptionSaved(false), 2000);
      // Notify the parent so it can refresh the template list so the card
      // under the modal reflects the new description the next time it paints.
      if (onDescriptionSaved) onDescriptionSaved();
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : (err instanceof Error ? err.message : String(err));
      setDescriptionError(msg);
    } finally {
      setDescriptionLoading(false);
    }
  };

  const current: CustomTemplate = { name, description, icon, model, budget };

  // Detail view (existing template): show prompt + user message input
  if (!isNew && promptTemplate) {
    const promptPreview = promptTemplate.length > 500 && !promptExpanded
      ? promptTemplate.slice(0, 500) + "..."
      : promptTemplate;
    const sourceBadge = source === "builtin"
      ? { label: "built-in", cls: "bg-blue-100 text-blue-700 dark:bg-blue-500/20 dark:text-blue-400" }
      : source === "custom"
        ? { label: "custom", cls: "bg-purple-100 text-purple-700 dark:bg-purple-500/20 dark:text-purple-400" }
        : source === "marketplace"
          ? { label: "marketplace", cls: "bg-slate-200 text-slate-700 dark:bg-slate-700/60 dark:text-slate-400" }
          : null;

    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
        <div
          className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-lg shadow-xl overflow-hidden max-h-[90vh] flex flex-col"
          data-testid="template-detail-modal"
        >
          {/* Header */}
          <div className="flex items-center gap-3 p-6 border-b border-slate-200 dark:border-slate-800 shrink-0">
            <Icon name={icon} className="text-blue-600 dark:text-blue-400 text-2xl" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 flex-wrap">
                <h3 className="text-lg font-semibold text-slate-900 dark:text-white">{name}</h3>
                {sourceBadge && (
                  <span className={`text-[10px] px-1.5 py-0.5 rounded ${sourceBadge.cls}`}>
                    {sourceBadge.label}
                  </span>
                )}
                {(aliases || []).map((a) => (
                  <span key={a} className="text-[10px] px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-700 text-slate-600 dark:text-slate-400 font-mono">
                    alias: {a}
                  </span>
                ))}
              </div>
              <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5 line-clamp-2" data-testid="template-detail-description-preview">
                {description}
              </p>
            </div>
            <button
              onClick={onCancel}
              className="ml-auto text-slate-500 hover:text-slate-900 dark:hover:text-white transition-colors shrink-0"
              aria-label="Close"
            >
              <Icon name="close" size={20} />
            </button>
          </div>

          <div className="p-6 space-y-5 overflow-y-auto flex-1">
            {/* Description section (editable) */}
            {templateId && (
              <div data-testid="template-description-section">
                <p className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">
                  Description
                </p>
                <p className="text-[10px] text-slate-500 mb-2">
                  Edit the short summary that shows on the template card.
                </p>
                <textarea
                  value={description}
                  onChange={(e) => { setDescription(e.target.value); setDescriptionError(""); }}
                  rows={3}
                  className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 resize-y"
                  data-testid="template-description-input"
                  maxLength={2000}
                  placeholder="Short summary shown on the template card"
                />
                <div className="flex items-center justify-end gap-2 mt-1">
                  {descriptionError && (
                    <p className="text-xs text-red-600 dark:text-red-400 mr-auto" data-testid="template-description-error">{descriptionError}</p>
                  )}
                  {descriptionSaved && (
                    <p className="text-xs text-green-600 dark:text-green-400 mr-auto" data-testid="template-description-saved">Description saved.</p>
                  )}
                  <button
                    onClick={handleSaveDescription}
                    disabled={descriptionLoading || !descriptionDirty || !description.trim()}
                    className="bg-blue-500 hover:bg-blue-600 disabled:bg-slate-200 dark:bg-slate-700 disabled:text-slate-500 text-white rounded-lg px-3 py-1.5 text-xs transition-colors"
                    data-testid="template-description-save"
                  >
                    {descriptionLoading ? "Saving..." : "Save description"}
                  </button>
                </div>
              </div>
            )}

            {/* Prompt section: hidden when identical to description */}
            {promptTemplate.trim() !== description.trim() && (
              <div data-testid="template-prompt-section">
                <p className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">Prompt</p>
                <div className="bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-4 py-3 text-xs text-slate-700 dark:text-slate-300 leading-relaxed max-h-48 overflow-y-auto whitespace-pre-wrap">
                  {promptPreview}
                </div>
                {promptTemplate.length > 500 && (
                  <button
                    onClick={() => setPromptExpanded(!promptExpanded)}
                    className="text-[10px] text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 mt-1 transition-colors"
                    data-testid="template-prompt-expand"
                  >
                    {promptExpanded ? "Show less" : "Show full prompt"}
                  </button>
                )}
              </div>
            )}

            {/* MCPs and Skills declared by this agent */}
            {((declaredMcps && declaredMcps.length > 0) || (declaredSkills && declaredSkills.length > 0) || (workspaceMcps && workspaceMcps.length > 0)) && (
              <div data-testid="template-mcp-skills-section">
                <p className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">
                  Tools &amp; integrations
                </p>
                {declaredMcps && declaredMcps.length > 0 && (
                  <div className="mb-2">
                    <p className="text-[10px] text-slate-500 mb-1.5">This agent uses:</p>
                    <div className="flex flex-wrap gap-1.5">
                      {declaredMcps.map((mcp) => (
                        <span key={mcp} className="text-[10px] px-2 py-0.5 rounded bg-blue-500/15 text-blue-600 dark:text-blue-400 font-mono" data-testid="declared-mcp-chip">
                          {mcp}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                {declaredSkills && declaredSkills.length > 0 && (
                  <div className="mb-2">
                    <p className="text-[10px] text-slate-500 mb-1.5">Skills:</p>
                    <div className="flex flex-wrap gap-1.5">
                      {declaredSkills.map((skill) => (
                        <span key={skill} className="text-[10px] px-2 py-0.5 rounded bg-purple-500/15 text-purple-600 dark:text-purple-400 font-mono" data-testid="declared-skill-chip">
                          {skill}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                {workspaceMcps && workspaceMcps.length > 0 && (
                  <p className="text-[10px] text-slate-600 dark:text-slate-400" data-testid="workspace-mcps-note">
                    Plus all enabled MCPs in your workspace: {workspaceMcps.join(", ")}.
                  </p>
                )}
              </div>
            )}

            {/* Alias section */}
            {templateId && (
              <div data-testid="template-alias-section">
                <p className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">
                  Custom alias
                </p>
                <p className="text-[10px] text-slate-500 mb-2">
                  Set a shortcut name you can type in chat or use when spawning agents.
                </p>
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    value={aliasValue}
                    onChange={(e) => { setAliasValue(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "")); setAliasError(""); }}
                    onKeyDown={(e) => { if (e.key === "Enter" && aliasValue.trim()) handleSaveAlias(); }}
                    placeholder="e.g. my-builder"
                    className="flex-1 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500"
                    data-testid="template-alias-input"
                    maxLength={30}
                  />
                  <button
                    onClick={handleSaveAlias}
                    disabled={aliasLoading || !aliasValue.trim()}
                    className="bg-blue-500 hover:bg-blue-600 disabled:bg-slate-200 dark:bg-slate-700 disabled:text-slate-500 text-white rounded-lg px-3 py-1.5 text-sm transition-colors"
                    data-testid="template-alias-save"
                  >
                    {aliasLoading ? "Saving..." : "Save"}
                  </button>
                  {aliasValue && (
                    <button
                      onClick={handleClearAlias}
                      disabled={aliasLoading}
                      className="text-slate-500 hover:text-red-600 dark:hover:text-red-400 transition-colors"
                      title="Remove alias"
                      aria-label="Remove alias"
                      data-testid="template-alias-delete"
                    >
                      <Icon name="delete" size={18} />
                    </button>
                  )}
                </div>
                {aliasError && (
                  <p className="text-xs text-red-600 dark:text-red-400 mt-1" data-testid="template-alias-error">{aliasError}</p>
                )}
                {aliasSaved && (
                  <p className="text-xs text-green-600 dark:text-green-400 mt-1" data-testid="template-alias-saved">Alias saved.</p>
                )}
              </div>
            )}

            {/* User input section: structured fields or legacy textarea */}
            <div data-testid="template-user-input-section">
              {userInputs && userInputs.length > 0 ? (
                <>
                  {/* Main (non-advanced) fields */}
                  {userInputs.filter((inp) => !inp.advanced).map((inp, idx) => (
                    <div key={inp.key} className="mb-3">
                      <label htmlFor={`template-answer-${inp.key}`} className="block text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">
                        {inp.label}{inp.required && <span className="text-pink-600 dark:text-pink-400 ml-1">*</span>}
                      </label>
                      {inp.type === "textarea" && (
                        <textarea
                          id={`template-answer-${inp.key}`}
                          aria-invalid={unanswered === inp.key || undefined}
                          value={answers[inp.key]}
                          onChange={(e) => setFieldValues((v) => ({ ...v, [inp.key]: e.target.value }))}
                          rows={3}
                          placeholder={inp.placeholder ?? ""}
                          className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 resize-none"
                          autoFocus={idx === 0}
                          data-testid={idx === 0 ? "template-user-message-input" : undefined}
                        />
                      )}
                      {inp.type === "text" && (
                        <input
                          id={`template-answer-${inp.key}`}
                          aria-invalid={unanswered === inp.key || undefined}
                          type="text"
                          value={answers[inp.key]}
                          onChange={(e) => setFieldValues((v) => ({ ...v, [inp.key]: e.target.value }))}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") { e.preventDefault(); submit(); }
                          }}
                          placeholder={inp.placeholder ?? ""}
                          className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500"
                          autoFocus={idx === 0}
                          data-testid={idx === 0 ? "template-user-message-input" : undefined}
                        />
                      )}
                      {inp.type === "chips" && (
                        <ChipsField input={inp} value={answers[inp.key]} onChange={(v) => setFieldValues((prev) => ({ ...prev, [inp.key]: v }))} autoFocus={idx === 0} />
                      )}
                      {inp.type === "multi_chips" && (
                        <MultiChipsField input={inp} value={answers[inp.key]} onChange={(v) => setFieldValues((prev) => ({ ...prev, [inp.key]: v }))} />
                      )}
                      {inp.type === "select" && (
                        <select
                          value={answers[inp.key]}
                          onChange={(e) => setFieldValues((v) => ({ ...v, [inp.key]: e.target.value }))}
                          className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm focus:outline-none focus:border-blue-500"
                        >
                          <option value="">Select...</option>
                          {(inp.options ?? []).map((opt) => <option key={opt} value={opt}>{opt}</option>)}
                        </select>
                      )}
                      {unanswered === inp.key && !answers[inp.key].trim() && (
                        <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">
                          Answer this one first, so the agent knows what to do.
                        </p>
                      )}
                    </div>
                  ))}
                  {/* Advanced options */}
                  {userInputs.some((inp) => inp.advanced) && (
                    <div className="mt-2">
                      <button
                        type="button"
                        onClick={() => setAdvancedOpen((o) => !o)}
                        className="flex items-center gap-1 text-xs text-slate-500 hover:text-slate-700 dark:hover:text-slate-300 transition-colors"
                      >
                        <span className="material-symbols-outlined text-sm">{advancedOpen ? "expand_less" : "expand_more"}</span>
                        Advanced options
                      </button>
                      {advancedOpen && (
                        <div className="mt-3 space-y-3">
                          {userInputs.filter((inp) => inp.advanced).map((inp) => (
                            <div key={inp.key}>
                              <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">
                                {inp.label}
                              </label>
                              {inp.type === "textarea" && (
                                <textarea
                                  value={answers[inp.key]}
                                  onChange={(e) => setFieldValues((v) => ({ ...v, [inp.key]: e.target.value }))}
                                  rows={2}
                                  placeholder={inp.placeholder ?? ""}
                                  className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 resize-none"
                                />
                              )}
                              {inp.type === "text" && (
                                <input
                                  type="text"
                                  value={answers[inp.key]}
                                  onChange={(e) => setFieldValues((v) => ({ ...v, [inp.key]: e.target.value }))}
                                  placeholder={inp.placeholder ?? ""}
                                  className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500"
                                />
                              )}
                              {inp.type === "chips" && (
                                <ChipsField input={inp} value={answers[inp.key]} onChange={(v) => setFieldValues((prev) => ({ ...prev, [inp.key]: v }))} />
                              )}
                              {inp.type === "multi_chips" && (
                                <MultiChipsField input={inp} value={answers[inp.key]} onChange={(v) => setFieldValues((prev) => ({ ...prev, [inp.key]: v }))} />
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </>
              ) : (
                /* Legacy: no user_inputs, show generic textarea */
                <>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">
                    What do you want to tell this agent?
                  </label>
                  <textarea
                    value={userMessage}
                    onChange={(e) => setUserMessage(e.target.value)}
                    onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); } }}
                    rows={3}
                    placeholder="Describe the specific task, provide context, or paste content for the agent to work with... (Enter to spawn, Shift+Enter for newline)"
                    className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 resize-none"
                    data-testid="template-user-message-input"
                    autoFocus
                  />
                </>
              )}
            </div>

            <div className="flex items-center justify-end gap-3 pt-1">
              <button
                onClick={onCancel}
                className="text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white text-sm transition-colors px-4 py-2"
              >
                Cancel
              </button>
              <button
                onClick={submit}
                className="bg-pink-500 hover:bg-pink-600 text-white rounded-lg px-5 py-2 text-sm font-medium transition-colors"
                data-testid="template-spawn-button"
              >
                Spawn agent
              </button>
            </div>
          </div>
        </div>
      </div>
    );
  }

  // New template creation form
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-lg p-6 shadow-xl">
        <h3 className="text-lg font-semibold text-slate-900 dark:text-white mb-4">
          {isNew ? "New Template" : "Edit Template"}
        </h3>

        {/* Name */}
        <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Name</label>
        <input
          type="text"
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && name.trim()) onSpawn(current, userMessage);
          }}
          placeholder="e.g. Research Agent"
          className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 mb-4"
        />

        {/* Description / Prompt */}
        <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Description</label>
        <textarea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && name.trim()) {
              e.preventDefault();
              onSpawn(current, userMessage);
            }
          }}
          rows={3}
          placeholder="What should this agent do? (Enter to spawn, Shift+Enter for newline)"
          className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 mb-4 resize-none"
        />

        {/* Icon */}
        <IconPicker value={icon} onChange={setIcon} />

        {/* Model + Budget row */}
        <div className="flex gap-4 mb-6">
          <div className="flex-1">
            <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Model</label>
            <select
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm focus:outline-none focus:border-blue-500"
            >
              <option value="sonnet">Sonnet</option>
              <option value="opus">Opus</option>
              <option value="haiku">Haiku</option>
            </select>
          </div>
          <div className="flex-1">
            <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Token budget</label>
            <input
              type="number"
              min={0}
              step={0.5}
              value={budget}
              onChange={(e) => setBudget(parseFloat(e.target.value) || 0)}
              className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm focus:outline-none focus:border-blue-500"
            />
          </div>
        </div>

        {/* Actions */}
        <div className="flex items-center justify-end gap-3">
          <button
            onClick={onCancel}
            className="text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white text-sm transition-colors px-4 py-2"
          >
            Cancel
          </button>
          {isNew && (
            <button
              onClick={() => { if (name.trim()) onSave(current); }}
              disabled={!name.trim()}
              className="border border-blue-500 text-blue-600 dark:text-blue-400 hover:bg-blue-500/10 disabled:border-slate-200 dark:border-slate-700 disabled:text-slate-600 rounded-lg px-4 py-2 text-sm transition-colors"
            >
              Save Template
            </button>
          )}
          <button
            onClick={() => { if (name.trim()) onSpawn(current, userMessage); }}
            disabled={!name.trim()}
            className="bg-pink-500 hover:bg-pink-600 disabled:bg-slate-200 dark:bg-slate-700 disabled:text-slate-500 text-white rounded-lg px-4 py-2 text-sm transition-colors"
          >
            Spawn Agent
          </button>
        </div>
      </div>
    </div>
  );
}

// First-paint cache (needle 299).
//
// See the matching block in Tasks.tsx for the full rationale. Short
// version: users see a blank Active Sessions panel for several seconds
// every time they open /agents cold, so we seed the list from the last
// good /agents response stashed in localStorage. The live poll still
// runs and overwrites the cache as soon as fresh data arrives.
const AGENTS_CACHE_KEY = "myos.agentsCache.v1";

// Cache keys for the three template lists shown on the Templates tab.
// Templates parse rarely (only when the user adds or removes one) but
// the first paint otherwise waits on three parallel fetches. Seeding
// state from localStorage lets the cards appear instantly, then the
// background fetch reconciles any drift.
const TEMPLATES_CACHE_KEY = "myos.templatesCache.v1";
const PM_TEMPLATES_CACHE_KEY = "myos.pmTemplatesCache.v3";
const USER_TEMPLATES_CACHE_KEY = "myos.userTemplatesCache.v1";

// Persistence key for the Recent tab's "show cancelled" toggle. Default
// is hidden. When the user clicks the chip to reveal cancelled rows we
// store "1" here so a page refresh keeps their choice.
const RECENT_SHOW_CANCELLED_KEY = "myos.recentShowCancelled.v1";

// Persistence key for the Recent tab's "show e2e tests" toggle. Same
// pattern as the cancelled toggle: default hidden, click to reveal,
// persist across refreshes. Agents spawned by scripts/e2e_smoke.sh get
// tagged source="e2e-smoke" by the backend so we can filter on it.
const RECENT_SHOW_E2E_KEY = "myos.recentShowE2e.v1";

function readShowCancelledPref(): boolean {
  if (isDemoMode()) return false;
  try {
    if (typeof window === "undefined" || !window.localStorage) return false;
    return window.localStorage.getItem(RECENT_SHOW_CANCELLED_KEY) === "1";
  } catch {
    return false;
  }
}

function writeShowCancelledPref(show: boolean) {
  if (isDemoMode()) return;
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    if (show) {
      window.localStorage.setItem(RECENT_SHOW_CANCELLED_KEY, "1");
    } else {
      window.localStorage.removeItem(RECENT_SHOW_CANCELLED_KEY);
    }
  } catch {
    // Quota or serialization errors are not fatal.
  }
}

function readShowE2ePref(): boolean {
  if (isDemoMode()) return false;
  try {
    if (typeof window === "undefined" || !window.localStorage) return false;
    return window.localStorage.getItem(RECENT_SHOW_E2E_KEY) === "1";
  } catch {
    return false;
  }
}

function writeShowE2ePref(show: boolean) {
  if (isDemoMode()) return;
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    if (show) {
      window.localStorage.setItem(RECENT_SHOW_E2E_KEY, "1");
    } else {
      window.localStorage.removeItem(RECENT_SHOW_E2E_KEY);
    }
  } catch {
    // Quota or serialization errors are not fatal.
  }
}

// Active-session card expanded state lives in sessionStorage so
// navigating away and back in the same tab keeps what the user chose.
// A fresh tab starts with every card collapsed. Each agent gets its
// own entry keyed by name so multiple cards can be expanded
// independently of each other.
const ACTIVE_EXPANDED_KEY = "myos.agents.activeExpanded.v1";

function readActiveExpandedMap(): Record<string, boolean> {
  if (isDemoMode()) return {};
  try {
    if (typeof window === "undefined" || !window.sessionStorage) return {};
    const raw = window.sessionStorage.getItem(ACTIVE_EXPANDED_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      const out: Record<string, boolean> = {};
      for (const [k, v] of Object.entries(parsed)) {
        if (typeof v === "boolean") out[k] = v;
      }
      return out;
    }
    return {};
  } catch {
    return {};
  }
}

function writeActiveExpandedMap(map: Record<string, boolean>) {
  if (isDemoMode()) return;
  try {
    if (typeof window === "undefined" || !window.sessionStorage) return;
    // Drop false entries so the blob does not grow forever.
    const pruned: Record<string, boolean> = {};
    for (const [k, v] of Object.entries(map)) {
      if (v) pruned[k] = true;
    }
    window.sessionStorage.setItem(ACTIVE_EXPANDED_KEY, JSON.stringify(pruned));
  } catch {
    // Quota or privacy mode: skip persistence.
  }
}

function readAgentsCache(): AgentInfo[] {
  if (isDemoMode()) return [];
  try {
    if (typeof window === "undefined" || !window.localStorage) return [];
    const raw = window.localStorage.getItem(AGENTS_CACHE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as AgentInfo[]) : [];
  } catch {
    return [];
  }
}

function writeAgentsCache(agents: AgentInfo[]) {
  if (isDemoMode()) return;
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    window.localStorage.setItem(AGENTS_CACHE_KEY, JSON.stringify(agents));
  } catch {
    // Quota or serialization errors are not fatal. Skip the cache.
  }
}

// Generic reader for template list caches. Returns [] on any error so
// a corrupt cache never blocks the page.
function readTemplatesCache<T>(key: string): T[] {
  if (isDemoMode()) return [];
  try {
    if (typeof window === "undefined" || !window.localStorage) return [];
    const raw = window.localStorage.getItem(key);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as T[]) : [];
  } catch {
    return [];
  }
}

function writeTemplatesCache<T>(key: string, list: T[]): void {
  if (isDemoMode()) return;
  try {
    if (typeof window === "undefined" || !window.localStorage) return;
    window.localStorage.setItem(key, JSON.stringify(list));
  } catch {
    // Quota or serialization errors are not fatal.
  }
}

/** The agents yourOS comes with, without their questions, for before the computer answers. */
/** The server keeps this many letters of what an agent was asked (spawn_meta). */
const SAVED_REQUEST_LIMIT = 4000;

/** An agent's name is used in web addresses and file names. "What Did I Miss?" becomes what-did-i-miss. */
function agentSlug(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9_]+/g, "-").replace(/^-+|-+$/g, "") || "agent";
}

/** An agent's row may hold the template's name, its id, or its short name. */
function isNamed(tpl: { id: string; name: string }, name: string): boolean {
  const short = agentSlug(name).replace(/^builtin-/, "");
  return short === agentSlug(tpl.name) || short === tpl.id.replace(/^builtin-/, "");
}

function lineupTemplates(): PMAgentTemplate[] {
  return AGENT_LINEUP.map((agent) => ({
    ...agent, prompt_template: agent.description, model: "sonnet", budget: 2, builtin: true, source: "builtin", listed: true,
  }));
}

// Read the persona-templates cache, falling back to the hardcoded PM seed
// so the very first cold visit never paints an empty Templates tab. The
// background fetch overwrites this with the real backend data within
// milliseconds.
function readPersonaTemplatesCacheOrSeed<T>(key: string): T[] {
  const cached = readTemplatesCache<T>(key);
  if (cached.length > 0) return cached;
  return lineupTemplates() as unknown as T[];
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
}

function formatModelShort(model?: string): string {
  if (!model) return "auto";
  if (model.includes("sonnet")) return "sonnet";
  if (model.includes("opus")) return "opus";
  if (model.includes("haiku")) return "haiku";
  return model.split("-")[0] || model;
}

const ROLE_LABEL: Record<string, string> = {
  User: "User",
  Assistant: "Assistant",
  Tool: "Tool",
  "Tool result": "Tool result",
  System: "System",
};

const ROLE_COLORS: Record<string, string> = {
  User: "text-blue-600 dark:text-blue-400",
  Assistant: "text-emerald-400",
  Tool: "text-amber-600 dark:text-amber-400",
  "Tool result": "text-amber-700 dark:text-amber-300",
  System: "text-slate-600 dark:text-slate-400",
};

function TranscriptContent({ content }: { content: string }) {
  if (hasSpeakerPrefixes(content)) {
    const blocks = parseTranscript(content);
    return (
      <div className="space-y-3">
        {blocks.map((block, idx) => (
          <Card key={idx} variant="outlined" padding="sm">
            <div className={`text-xs font-semibold uppercase tracking-wide mb-1 ${ROLE_COLORS[block.role] ?? "text-slate-600 dark:text-slate-400"}`}>
              {ROLE_LABEL[block.role] ?? block.role}
            </div>
            <div className="chat-bubble-content text-sm text-slate-700 dark:text-slate-300 space-y-1">
              {renderMarkdown(block.body)}
            </div>
          </Card>
        ))}
      </div>
    );
  }
  // Fallback: no speaker prefixes, render full content as markdown
  return (
    <div className="chat-bubble-content text-sm text-slate-700 dark:text-slate-300 space-y-1">
      {renderMarkdown(content)}
    </div>
  );
}

export function AgentStatusBar({ spawnedAt, budget, model, transcriptBytes, transcriptLines, durationStats }: {
  spawnedAt: string;
  budget?: string;
  model?: string;
  transcriptBytes?: number;
  transcriptLines?: number;
  durationStats?: { median_seconds: number; sample_count: number } | null;
}) {
  // Shared 1s clock (→2982): one interval total, no matter how many
  // agent cards are mounted.
  const now = useNowTick();

  const startMs = new Date(spawnedAt).getTime();
  const elapsedSec = Math.max(0, Math.floor((now - startMs) / 1000));
  const elapsedMin = Math.floor(elapsedSec / 60);
  const elapsedRemSec = elapsedSec % 60;

  // Remaining time comes from a rolling median of recently completed
  // agents (api/services/agent_duration_stats.py). We subtract elapsed
  // from that median while the agent is within the typical window. Once
  // elapsed exceeds the median the "left" estimate is a lie, so we
  // switch to an honest "running Nm, typical ~Mm" readout that keeps
  // growing with real time rather than freezing at "<1m left". When we
  // do not yet have any samples, show "calculating" instead of a
  // guessed number.
  let etaText = "";
  if (durationStats && durationStats.sample_count > 0 && durationStats.median_seconds > 0) {
    const medianSec = durationStats.median_seconds;
    const typicalMin = Math.max(1, Math.round(medianSec / 60));
    if (elapsedSec >= medianSec) {
      // Past typical: no more fake countdown. Show honest "over typical".
      const overMin = Math.max(1, Math.round((elapsedSec - medianSec) / 60));
      etaText = `${overMin}m over typical ~${typicalMin}m`;
    } else {
      const remainingSec = medianSec - elapsedSec;
      if (remainingSec < 60) {
        etaText = "<1m left";
      } else {
        const remainingMin = Math.round(remainingSec / 60);
        etaText = `~${remainingMin}m left`;
      }
    }
  } else if (durationStats && durationStats.sample_count === 0) {
    etaText = "calculating";
  }

  // Per-agent limit is a token budget, not a dollar charge. When running on
  // a Claude subscription nothing is debited. See app/src/lib/budgetDisplay.ts
  // for the conversion source.
  const tokenBudgetLabel = budget ? formatTokenBudget(budget, model) : "";
  const segments = [
    `${elapsedMin}:${elapsedRemSec.toString().padStart(2, "0")}`,
    formatModelShort(model),
    tokenBudgetLabel || null,
    transcriptBytes ? formatBytes(transcriptBytes) : null,
    transcriptLines ? `${transcriptLines} lines` : null,
  ].filter(Boolean);

  return (
    <div className="bg-white dark:bg-slate-950/80 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-2 font-mono text-xs flex items-center gap-1 flex-wrap" data-testid="agent-status-bar">
      {segments.map((seg, i) => (
        <span key={i} className="flex items-center gap-1">
          {i > 0 && <span className="text-slate-700 mx-0.5">|</span>}
          <span className={i === 0 ? "text-cyan-600 dark:text-[#22D3EE]" : "text-slate-600 dark:text-slate-400"}>{seg}</span>
        </span>
      ))}
      {etaText && (
        <>
          <span className="text-slate-700 mx-0.5">|</span>
          <span className="text-blue-600 dark:text-blue-400">{etaText}</span>
        </>
      )}
    </div>
  );
}

// One-line condensed view shown when an active agent card is collapsed.
// Mirrors the AgentStatusBar but in a single inline row so the card stays
// tiny so the Active Sessions list is scannable by
// default and the full chat + controls only appear on demand.
export function AgentCompactSummary({ spawnedAt, budget, model, costEstimate: _costEstimate, durationStats, transcriptBytes }: {
  spawnedAt?: string;
  budget?: string;
  model?: string;
  costEstimate?: number;
  durationStats?: { median_seconds: number; sample_count: number } | null;
  transcriptBytes?: number;
}) {
  // Shared 1s clock (→2982): one interval total, no matter how many
  // agent cards are mounted.
  const now = useNowTick();

  const segments: string[] = [];
  if (spawnedAt) {
    const startMs = new Date(spawnedAt).getTime();
    const elapsedSec = Math.max(0, Math.floor((now - startMs) / 1000));
    if (elapsedSec < 60) {
      segments.push(`${elapsedSec}s`);
    } else {
      const m = Math.floor(elapsedSec / 60);
      const s = elapsedSec % 60;
      segments.push(`${m}:${s.toString().padStart(2, "0")}`);
    }
  }
  segments.push(formatModelShort(model));
  // Per-agent limit is a token budget, not a dollar charge. See
  // app/src/lib/budgetDisplay.ts for the conversion source.
  if (budget) {
    segments.push(formatTokenBudget(budget, model));
  }
  if (transcriptBytes && transcriptBytes > 0) {
    segments.push(formatBytes(transcriptBytes));
  }

  // See AgentStatusBar above for the rationale. Once elapsed exceeds
  // the rolling median, showing a countdown lies. Switch to an honest
  // "running Nm over typical" readout that keeps growing with real time.
  let etaText = "";
  if (spawnedAt && durationStats && durationStats.sample_count > 0 && durationStats.median_seconds > 0) {
    const startMs = new Date(spawnedAt).getTime();
    const elapsedSec = Math.max(0, Math.floor((now - startMs) / 1000));
    const medianSec = durationStats.median_seconds;
    const typicalMin = Math.max(1, Math.round(medianSec / 60));
    if (elapsedSec >= medianSec) {
      const overMin = Math.max(1, Math.round((elapsedSec - medianSec) / 60));
      etaText = `${overMin}m over typical ~${typicalMin}m`;
    } else {
      const remainingSec = medianSec - elapsedSec;
      if (remainingSec < 60) {
        etaText = "<1m left";
      } else {
        const remainingMin = Math.round(remainingSec / 60);
        etaText = `${remainingMin}m left`;
      }
    }
  }

  return (
    <div
      className="font-mono text-xs text-slate-600 dark:text-slate-400 flex items-center gap-1 flex-wrap"
      data-testid="agent-compact-summary"
    >
      {segments.map((seg, i) => (
        <span key={i} className="flex items-center gap-1">
          {i > 0 && <span className="text-slate-700 mx-0.5">|</span>}
          <span className={i === 0 ? "text-cyan-600 dark:text-[#22D3EE]" : "text-slate-600 dark:text-slate-400"}>{seg}</span>
        </span>
      ))}
      {etaText && (
        <>
          <span className="text-slate-700 mx-0.5">|</span>
          <span className="text-blue-600 dark:text-blue-400">{etaText}</span>
        </>
      )}
    </div>
  );
}

function BudgetProgressBar({ tokensUsed, tokenLimit, costEstimate }: {
  tokensUsed: number;
  tokenLimit: number | null | undefined;
  costEstimate?: number;
}) {
  // Only show a percentage progress bar when real measurable usage exists.
  if (tokensUsed <= 0) return null;

  if (!tokenLimit || tokenLimit <= 0) {
    // No limit set, show usage only
    return (
      <div className="flex items-center gap-2 text-xs" data-testid="budget-bar">
        <span className="text-slate-600 dark:text-slate-400">{(tokensUsed / 1000).toFixed(1)}k used</span>
        {costEstimate !== undefined && costEstimate > 0 && (
          <span className="text-slate-500">(~${costEstimate.toFixed(4)})</span>
        )}
      </div>
    );
  }

  const pct = Math.min(100, Math.round((tokensUsed / tokenLimit) * 100));
  const barColor =
    pct < 50
      ? "bg-cyan-500 dark:bg-[#22D3EE]"
      : pct < 80
        ? "bg-amber-500 dark:bg-[#FBBF24]"
        : "bg-red-500 dark:bg-[#F87171]";
  const textColor =
    pct < 50
      ? "text-cyan-600 dark:text-[#22D3EE]"
      : pct < 80
        ? "text-amber-600 dark:text-[#FBBF24]"
        : "text-red-600 dark:text-[#F87171]";

  return (
    <div className="mt-2" data-testid="budget-bar">
      <div className="flex items-center justify-between text-xs mb-1">
        <span className={textColor}>
          {(tokensUsed / 1000).toFixed(1)}k / {(tokenLimit / 1000).toFixed(0)}k ({pct}%)
        </span>
        {costEstimate !== undefined && costEstimate > 0 && (
          <span className="text-slate-500">~${costEstimate.toFixed(4)}</span>
        )}
      </div>
      <div className="w-full h-1.5 bg-slate-100 dark:bg-slate-800 rounded-full overflow-hidden">
        <div
          className={`h-full rounded-full transition-all duration-500 ${barColor}`}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

const AGENT_STATUS_BADGE_CONFIG: Record<string, { label: string; className: string; title: string }> = {
  clean: {
    label: "CLEAN",
    className: "bg-emerald-500/15 text-emerald-600 dark:text-[#34D399]",
    title: "Agent finished and committed its work",
  },
  salvaged: {
    label: "SALVAGED",
    className: "bg-blue-500/20 text-blue-600 dark:text-blue-400",
    title: "Agent stopped but its work was rescued and merged by another session",
  },
  failed: {
    label: "FAILED",
    className: "bg-red-500/15 text-red-600 dark:text-[#F87171]",
    title: "Agent produced real output but did not finish",
  },
  "abandoned-no-work": {
    label: "NO WORK",
    className: "bg-slate-500/20 text-slate-600 dark:text-slate-400",
    title: "Agent stopped without producing any meaningful output",
  },
};

function AgentStatusBadge({ badge }: { badge?: string }) {
  if (!badge) return null;
  const cfg = AGENT_STATUS_BADGE_CONFIG[badge];
  if (!cfg) return null;
  return (
    <span
      className={`text-xs font-bold px-2 py-0.5 rounded ${cfg.className}`}
      data-testid="agent-status-badge"
      title={cfg.title}
    >
      {cfg.label}
    </span>
  );
}

function RecoveryBadge({ recoveryCount, maxRecoveries }: {
  recoveryCount: number;
  maxRecoveries: number;
}) {
  if (recoveryCount <= 0) return null;
  return (
    <span
      className="text-xs font-bold px-2 py-0.5 rounded bg-yellow-500/20 text-yellow-600 dark:text-yellow-400"
      data-testid="recovery-badge"
    >
      Recovered ({recoveryCount}/{maxRecoveries})
    </span>
  );
}

/**
 * Ghost vs alive indicator for active agent rows.
 *
 * Ghost detection (mirrors computeAgentGhostState in agentUtils.ts):
 *   - status === 'abandoned'  → ghost
 *   - status === 'running' AND pid is null  → ghost
 *   - status === 'running' AND last_heartbeat_at AND now - heartbeat > 120 000 ms  → ghost
 *   - otherwise  → alive (only shown for running/spawned)
 *
 * Ghost badge is actionable: clicking reveals a Dismiss button that POSTs
 * /api/agents/<name>/cancel to clear the stalled row.
 */
function resolveAgentGhostState(
  agent: Pick<AgentInfo, "status" | "pid" | "last_heartbeat_at" | "spawned_at">,
  now: number,
): "ghost" | "alive" | null {
  if (agent.status === "starting" && agent.pid == null && !agent.last_heartbeat_at) {
    if (!agent.spawned_at) return null;
    const spawnedMs = Date.parse(agent.spawned_at);
    if (!Number.isNaN(spawnedMs) && now - spawnedMs <= 120_000) return null;
  }
  return computeAgentGhostState(agent, now);
}

function AgentGhostBadge({
  agent,
  onDismiss,
  dismissing,
}: {
  agent: Pick<AgentInfo, "status" | "pid" | "last_heartbeat_at" | "spawned_at" | "name">;
  onDismiss: () => void;
  dismissing: boolean;
}) {
  const [showDismiss, setShowDismiss] = useState(false);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => {
      if (!document.hidden) setNow(Date.now());
    }, 15_000);
    return () => clearInterval(t);
  }, []);
  const state = resolveAgentGhostState(agent, now);
  if (!state) return null;

  if (state === "alive") {
    return (
      <span
        className="inline-flex items-center gap-1.5 text-xs px-2 py-0.5 rounded bg-cyan-500/15 text-cyan-600 dark:text-[#22D3EE] font-semibold"
        data-testid="alive-badge"
        title="Checked in within the last 2 minutes, so it looks healthy."
      >
        <span
          className="h-1.5 w-1.5 rounded-full bg-cyan-500 dark:bg-[#22D3EE] motion-safe:animate-pulse motion-reduce:animate-none"
          aria-hidden="true"
        />
        Alive
      </span>
    );
  }

  return (
    <span className="flex items-center gap-1">
      <button
        onClick={() => setShowDismiss((s) => !s)}
        className="text-xs px-2 py-0.5 rounded bg-red-500/20 text-red-600 dark:text-red-400 font-semibold hover:bg-red-500/30 transition-colors"
        data-testid="ghost-badge"
        title="Still marked as running but has not checked in for over 2 minutes, so we cannot confirm it is alive. It may just be busy with a long step like running tests, or it may have stopped. Click to dismiss."
      >
        ⚠ Ghost
      </button>
      {showDismiss && (
        <button
          onClick={() => { setShowDismiss(false); onDismiss(); }}
          disabled={dismissing}
          className="text-xs px-2 py-0.5 rounded bg-red-600 hover:bg-red-700 disabled:opacity-50 text-white font-semibold transition-colors"
          data-testid="ghost-dismiss-btn"
        >
          {dismissing ? "Dismissing…" : "Dismiss"}
        </button>
      )}
    </span>
  );
}

function AgentMemorySection({
  agentName,
  memory,
  clearing,
  onClear,
}: {
  agentName: string;
  memory: { facts: Record<string, string>; summaries: { text: string; saved_at: string }[] } | undefined;
  clearing: boolean;
  onClear: () => void;
}) {
  const facts = memory?.facts ?? {};
  const summaries = memory?.summaries ?? [];
  const hasSomething = Object.keys(facts).length > 0 || summaries.length > 0;

  return (
    <div className="mt-2">
      <div className="flex items-center justify-between mb-2">
        <span className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider">
          Memory
        </span>
        {hasSomething && (
          <button
            onClick={onClear}
            disabled={clearing}
            className="text-xs text-red-600 dark:text-red-400 hover:text-red-700 dark:hover:text-red-300 disabled:opacity-50 transition-colors"
          >
            {clearing ? "Clearing..." : "Clear memory"}
          </button>
        )}
      </div>
      {!hasSomething ? (
        <p className="text-xs text-slate-600">
          No memory yet. When {agentName} finishes with a summary, it will appear here and load automatically next time this agent runs.
        </p>
      ) : (
        <div className="space-y-2">
          {Object.keys(facts).length > 0 && (
            <div className="bg-white dark:bg-slate-950 rounded-lg p-3 text-xs space-y-1">
              <p className="text-slate-500 mb-1">Remembered facts</p>
              {Object.entries(facts).map(([k, v]) => (
                <div key={k} className="flex gap-2">
                  <span className="text-slate-600 dark:text-slate-400 shrink-0">{k}:</span>
                  <span className="text-slate-900 dark:text-white">{v}</span>
                </div>
              ))}
            </div>
          )}
          {summaries.length > 0 && (
            <div className="bg-white dark:bg-slate-950 rounded-lg p-3 text-xs space-y-2">
              <p className="text-slate-500 mb-1">Past sessions</p>
              {summaries.map((s, i) => (
                <div key={i} className="flex gap-2">
                  <span className="text-slate-600 shrink-0 tabular-nums">
                    {s.saved_at ? s.saved_at.slice(0, 10) : ""}
                  </span>
                  <span className="text-slate-700 dark:text-slate-300">{s.text}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

interface AgentsResponse {
  daemon_running: boolean;
  status: string;
  active: string[];
  agents: AgentInfo[];
  avg_min_per_dollar?: Record<string, number>;
}

interface TemplateCapabilities {
  writes_to: string;
  cannot_touch: string;
  budget: string;
  time_limit: string;
  sandbox: string;
}

interface AgentfileTemplate {
  name: string;
  file: string;
  content: string;
  description?: string;
  capabilities: TemplateCapabilities | null;
  parse_error: string | null;
  // Aliases folded in from alias-only .agent files (e.g. ``saa`` on
  // ``builder``, ``elit`` on ``explain-plain``). The server filters the
  // alias stubs out and attaches their stems here so the UI can render
  // them as chips under the card title.
  aliases?: string[];
}

interface TemplatesResponse {
  templates: AgentfileTemplate[];
}

type UserInput = AgentQuestion;

interface FollowOnAction {
  label: string;
  prompt: string;
}

interface PMAgentTemplate {
  id: string;
  name: string;
  description: string;
  icon: string;
  prompt_template: string;
  model: string;
  budget: number;
  builtin: boolean;
  /** False for recipes yourOS and chat use by themselves. */
  listed?: boolean;
  group?: string;
  source?: 'builtin' | 'marketplace' | 'custom' | string;
  user_inputs?: UserInput[];
  attached_files?: string[];
  follow_on_actions?: FollowOnAction[];
  declared_mcps?: string[];
  declared_skills?: string[];
}

interface PMTemplatesResponse {
  templates: PMAgentTemplate[];
}

interface NudgeRecord {
  message: string;
  timestamp: string;
  source: string;
  stdin_delivered: boolean;
  // Delivery status field added for needle 235. Older records written
  // before the fix will not have these, so the UI treats them as
  // optional and falls back to a neutral status line.
  delivery?: "stdin" | "file_only" | "unavailable";
  delivery_message?: string;
  // "user_message" for the default chat send, "correction" for the
  // structured course-change channel. Optional for back compat with
  // older records that predate the field.
  kind?: "user_message" | "correction" | string;
}

interface NudgeReplyRecord {
  message: string;
  timestamp: string;
  source: string;
  in_reply_to?: string | null;
  // "ack" tags the warm canned reply from chat_ack_bot. "real" tags
  // the substantive reply from the live subagent. "conversational" tags
  // a server-side LLM reply generated by agent_chat_responder (needle 857).
  // Older records may have neither field; treat as "real".
  kind?: "ack" | "real" | "conversational" | string;
}

interface NudgeResponse {
  result: string;
  nudge: NudgeRecord;
}

interface NudgesListResponse {
  agent: string;
  nudges: NudgeRecord[];
  session_nudges: NudgeRecord[];
  // Replies were added by needle 235. Older backends may not return
  // them, so the UI treats them as optional and defaults to [].
  replies?: NudgeReplyRecord[];
  session_replies?: NudgeReplyRecord[];
}

interface GrantRequest {
  id: string;
  type: string;
  agent: string;
  target: string;
  status: string;
  requested_at: string;
  detail?: string;
}

interface GrantsResponse {
  grants: GrantRequest[];
  status_filter: string;
}

interface AgentMemoryFact {
  [key: string]: string;
}

interface AgentMemorySummary {
  text: string;
  saved_at: string;
}

interface AgentMemoryResponse {
  agent: string;
  facts: AgentMemoryFact;
  summaries: AgentMemorySummary[];
}

interface AgentNoteRecord {
  content: string;
  ts: string;
}

const statusLabel = (status: string) => {
  switch (status) {
    case "running":
    case "spawned":
      return "RUNNING";
    case "completed":
      return "COMPLETE";
    case "failed":
      return "FAILED";
    case "rate_limited":
      return "RATE LIMITED";
    case "killed":
      return "KILLED";
    case "recovering":
      return "RECOVERING";
    case "terminated_stale":
      return "STALE";
    case "abandoned":
      return "ABANDONED";
    default:
      return status.toUpperCase();
  }
};

const statusColor = (status: string) => {
  switch (status) {
    case "running":
    case "spawned":
    case "starting":
      return "bg-cyan-500/15 text-cyan-600 dark:text-[#22D3EE]";
    case "completed":
      return "bg-emerald-500/15 text-emerald-600 dark:text-[#34D399]";
    case "failed":
      return "bg-red-500/15 text-red-600 dark:text-[#F87171]";
    case "rate_limited":
    case "needs_approval":
      return "bg-amber-500/15 text-amber-600 dark:text-[#FBBF24]";
    case "killed":
      return "bg-orange-500/15 text-orange-600 dark:text-orange-400";
    case "recovering":
      return "bg-amber-500/15 text-amber-600 dark:text-[#FBBF24]";
    case "terminated_stale":
    case "abandoned":
      return "bg-red-500/15 text-red-600 dark:text-[#F87171]";
    default:
      return "bg-slate-500/20 text-slate-600 dark:text-slate-400";
  }
};

/** The same rule and the same wait as the pop-ups on the page. */
export function tryBrowserNotification(agentName: string, status: string) {
  whenSwitchesAreKnown((prefs) => {
    if (isAgentStatusNotificationEnabled(status, prefs)) showBrowserNotification(agentName, status);
  });
}

function showBrowserNotification(agentName: string, status: string) {
  if (typeof window === "undefined" || !("Notification" in window)) return;
  const messages: Record<string, string> = {
    completed: "finished successfully",
    failed: "failed",
    killed: "was cancelled",
    stopped: "stopped",
  };
  const msg = messages[status];
  if (!msg) return;
  try {
    if (Notification.permission === "granted") {
      new Notification(`${agentName} ${msg}`, { silent: true });
    } else if (Notification.permission !== "denied") {
      const from = privacyEpoch();
      Promise.resolve(Notification.requestPermission())
        .then((perm) => {
          if (perm === "granted" && privacyEpoch() === from) {
            try {
              new Notification(`${agentName} ${msg}`, { silent: true });
            } catch {
              // Ignored when browser blocks Notification construction over HTTP
            }
          }
        })
        .catch(() => {});
    }
  } catch {
    // Ignored when notifications are unavailable or blocked over HTTP
  }
}
function PMTemplateEditorForm({
  initial,
  saving,
  onSave,
  onCancel,
}: {
  initial: PMAgentTemplate | null;
  saving: boolean;
  onSave: (data: Partial<PMAgentTemplate>) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [promptTemplate, setPromptTemplate] = useState(initial?.prompt_template ?? "");
  const [icon, setIcon] = useState(initial?.icon ?? "smart_toy");
  const [model, setModel] = useState(initial?.model ?? "sonnet");
  const [budget, setBudget] = useState(initial?.budget ?? 2.0);
  const [attachedFiles, setAttachedFiles] = useState<string[]>(initial?.attached_files ?? []);

  const handleSave = () => {
    if (name.trim()) {
      onSave({ name, description, prompt_template: promptTemplate, icon, model, budget });
    }
  };

  return (
    <>
      <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Name</label>
      <input
        type="text"
        value={name}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter") handleSave(); }}
        placeholder="e.g. Competitive analysis"
        className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 mb-4"
      />

      <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Description</label>
      <input
        type="text"
        value={description}
        onChange={(e) => setDescription(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter") handleSave(); }}
        placeholder="One line summary of what this template does"
        className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 mb-4"
      />

      <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Instructions template</label>
      <textarea
        value={promptTemplate}
        onChange={(e) => setPromptTemplate(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); handleSave(); } }}
        rows={4}
        placeholder="Use [placeholders] for parts you will fill in before spawning (Enter to save, Shift+Enter for newline)"
        className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500 mb-1 resize-none"
      />
      <p className="text-xs text-slate-500 mb-4">Use [square brackets] for parts the user fills in. Example: Research [topic] and write a summary.</p>

      <IconPicker value={icon} onChange={setIcon} />

      <div className="flex gap-4 mb-6">
        <div className="flex-1">
          <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Model</label>
          <select
            value={model}
            onChange={(e) => setModel(e.target.value)}
            className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm focus:outline-none focus:border-blue-500"
          >
            <option value="sonnet">Sonnet</option>
            <option value="opus">Opus</option>
            <option value="haiku">Haiku</option>
          </select>
        </div>
        <div className="flex-1">
          <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Token budget</label>
          <input
            type="number"
            min={0}
            step={0.5}
            value={budget}
            onChange={(e) => setBudget(parseFloat(e.target.value) || 0)}
            className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-slate-900 dark:text-white text-sm focus:outline-none focus:border-blue-500"
          />
        </div>
      </div>

      {/* File attachments: only available after the template is saved */}
      {initial?.id ? (
        <AgentTemplateFileUpload
          templateId={initial.id}
          attachedFiles={attachedFiles}
          onFilesChange={setAttachedFiles}
        />
      ) : (
        <div className="mb-6">
          <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1">Attach files</label>
          <p className="text-xs text-slate-500">
            Save the template first, then open it again to attach files.
          </p>
        </div>
      )}

      <div className="flex items-center justify-end gap-3">
        <button
          onClick={onCancel}
          className="text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white text-sm transition-colors px-4 py-2"
        >
          Cancel
        </button>
        <button
          onClick={handleSave}
          disabled={!name.trim() || saving}
          className="bg-blue-500 hover:bg-blue-600 disabled:bg-slate-200 dark:bg-slate-700 disabled:text-slate-500 text-white rounded-lg px-4 py-2 text-sm transition-colors"
        >
          {saving ? "Saving..." : "Save Template"}
        </button>
      </div>
    </>
  );
}

interface MCPServer {
  name: string;
  url: string;
  auth_token?: string;
  enabled: boolean;
}

interface OstkMCPServer {
  name: string;
  command: string;
}

interface MCPDirectoryEntry {
  name: string;
  description: string;
  icon: string;
  npmPackage: string;
  setupCommand: string;
  requiresAuth: boolean;
  authHint?: string;
}

const MCP_DIRECTORY: MCPDirectoryEntry[] = [
  { name: 'Filesystem', description: 'Access local files and folders on your machine', icon: 'folder_open', npmPackage: '@modelcontextprotocol/server-filesystem', setupCommand: 'npx -y @modelcontextprotocol/server-filesystem /path/to/allowed/dir', requiresAuth: false },
  { name: 'GitHub', description: 'Access repos, issues, and pull requests', icon: 'code', npmPackage: '@modelcontextprotocol/server-github', setupCommand: 'npx -y @modelcontextprotocol/server-github', requiresAuth: true, authHint: 'Needs a GitHub access key. Create one at github.com/settings/tokens.' },
  { name: 'Postgres', description: 'Query and manage your databases', icon: 'database', npmPackage: '@modelcontextprotocol/server-postgres', setupCommand: 'npx -y @modelcontextprotocol/server-postgres postgresql://localhost/mydb', requiresAuth: false },
  { name: 'Brave Search', description: 'Search the web using Brave', icon: 'travel_explore', npmPackage: '@modelcontextprotocol/server-brave-search', setupCommand: 'npx -y @modelcontextprotocol/server-brave-search', requiresAuth: true, authHint: 'Needs a Brave Search API key (set BRAVE_API_KEY)' },
  { name: 'Puppeteer', description: 'Automate a web browser for scraping or testing', icon: 'web', npmPackage: '@modelcontextprotocol/server-puppeteer', setupCommand: 'npx -y @modelcontextprotocol/server-puppeteer', requiresAuth: false },
  { name: 'Memory', description: 'Persistent notes and memory that last across sessions', icon: 'psychology', npmPackage: '@modelcontextprotocol/server-memory', setupCommand: 'npx -y @modelcontextprotocol/server-memory', requiresAuth: false },
  { name: 'Google Calendar', description: 'View and manage your calendar events', icon: 'calendar_month', npmPackage: 'mcp-server-google-calendar', setupCommand: 'npx -y mcp-server-google-calendar', requiresAuth: true, authHint: 'Needs Google OAuth credentials (client ID and secret)' },
  { name: 'Slack', description: 'Send messages and read channels', icon: 'forum', npmPackage: '@modelcontextprotocol/server-slack', setupCommand: 'npx -y @modelcontextprotocol/server-slack', requiresAuth: true, authHint: 'Needs a Slack bot key from your Slack app settings.' },
  { name: 'Figma', description: 'Access and inspect design files', icon: 'palette', npmPackage: 'figma-mcp', setupCommand: 'npx -y figma-mcp', requiresAuth: true, authHint: 'Needs a Figma access key from figma.com/developers.' },
  { name: 'Google Drive', description: 'Access Google Docs, Sheets, and Drive files', icon: 'folder_shared', npmPackage: '@modelcontextprotocol/server-gdrive', setupCommand: 'npx -y @modelcontextprotocol/server-gdrive', requiresAuth: true, authHint: 'Needs Google OAuth credentials (client ID and secret)' },
  { name: 'Linear', description: 'Manage issues, projects, and teams in Linear', icon: 'track_changes', npmPackage: '@linear/mcp-server', setupCommand: 'npx -y @linear/mcp-server', requiresAuth: true, authHint: 'Needs a Linear API key from linear.app/settings/api.' },
  { name: 'Notion', description: 'Read and write pages, databases, and blocks in Notion', icon: 'article', npmPackage: '@notionhq/mcp', setupCommand: 'npx -y @notionhq/mcp', requiresAuth: true, authHint: 'Needs a Notion integration token from notion.so/my-integrations.' },
  { name: 'Jira', description: 'Search, create, and update Jira issues and projects', icon: 'bug_report', npmPackage: 'mcp-server-jira', setupCommand: 'npx -y mcp-server-jira', requiresAuth: true, authHint: 'Needs a Jira API token and your Atlassian account email.' },
  { name: 'Sentry', description: 'Query errors, issues, and performance data from Sentry', icon: 'error_outline', npmPackage: '@sentry/mcp-server', setupCommand: 'npx -y @sentry/mcp-server', requiresAuth: true, authHint: 'Needs a Sentry auth token from sentry.io/settings/account/api/auth-tokens.' },
  { name: 'Stripe', description: 'Look up customers, payments, and subscriptions', icon: 'credit_card', npmPackage: '@stripe/mcp', setupCommand: 'npx -y @stripe/mcp --tools=all', requiresAuth: true, authHint: 'Needs a Stripe secret key (set STRIPE_SECRET_KEY).' },
  { name: 'Airtable', description: 'Read and write Airtable bases, tables, and records', icon: 'table_chart', npmPackage: 'airtable-mcp-server', setupCommand: 'npx -y airtable-mcp-server', requiresAuth: true, authHint: 'Needs an Airtable personal access token from airtable.com/create/tokens.' },
];

interface ConflictEntry {
  path: string;
  session_ids: string[];
  last_write_times: Record<string, string>;
}

function ConflictsStrip({ conflicts }: { conflicts: ConflictEntry[] }) {
  if (conflicts.length === 0) return null;
  return (
    <div
      data-testid="conflicts-strip"
      className="mb-4 rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-3"
    >
      <p className="text-xs font-semibold text-amber-500 uppercase tracking-wider mb-2">
        File conflicts (informational)
      </p>
      {conflicts.map((c, i) => (
        <div
          key={`${c.path}-${i}`}
          data-testid="conflict-row"
          className="flex flex-wrap items-center gap-1.5 text-xs text-slate-300 mb-1 last:mb-0"
        >
          <span
            data-testid="conflict-path"
            className="font-mono text-amber-400 truncate max-w-[200px]"
            title={c.path}
          >
            {pathBasename(c.path) || c.path}
          </span>
          <span className="text-slate-500">written by</span>
          <span data-testid="conflict-sessions">
            {c.session_ids.join(" and ")}
          </span>
        </div>
      ))}
    </div>
  );
}

interface CoordinationEventEntry {
  from_session: string;
  to_session: string;
  message: string;
  timestamp: string;
  kind: string;
}

function formatCoordinationRelativeTime(iso: string | null): string {
  if (!iso) return "-";
  try {
    const diff = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
    if (diff < 60) return `${diff}s ago`;
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    return `${Math.floor(diff / 3600)}h ago`;
  } catch {
    return iso;
  }
}

type ExtendedLockSnapshot = LockSnapshot & {
  stale?: boolean;
  isStale?: boolean;
  is_stale?: boolean;
  expired?: boolean;
  alive?: boolean;
  state?: string;
  status?: string;
  expires_at?: string;
  ttl?: number;
  ttl_seconds?: number;
};

function isLockStale(
  lock: LockSnapshot,
  activeAgentNames: Set<string>,
  terminalAgentNames: Set<string>,
  nowMs = Date.now(),
): boolean {
  const lk = lock as ExtendedLockSnapshot;
  if (lk.stale || lk.isStale || lk.is_stale || lk.expired || lk.alive === false) {
    return true;
  }
  const state = (lk.state || lk.status || "").trim().toLowerCase();
  if (
    state === "stale" ||
    state === "expired" ||
    state === "dead" ||
    state === "orphaned" ||
    state === "released"
  ) {
    return true;
  }
  if (lk.created_at && /\b(stale|expired|dead|orphaned)\b/i.test(lk.created_at)) {
    return true;
  }
  if (lk.expires_at) {
    const expMs = Date.parse(lk.expires_at);
    if (!Number.isNaN(expMs) && expMs <= nowMs) {
      return true;
    }
  }
  const ttlSec = lk.ttl_seconds ?? lk.ttl;
  if (lk.created_at && typeof ttlSec === "number" && ttlSec > 0) {
    const createdMs = Date.parse(lk.created_at);
    if (!Number.isNaN(createdMs) && createdMs + ttlSec * 1000 <= nowMs) {
      return true;
    }
  }
  const owner = (lk.holder || "").trim();
  if (owner && !activeAgentNames.has(owner) && terminalAgentNames.has(owner)) {
    return true;
  }
  return false;
}

function formatLockTitle(rawName: string): string {
  const trimmed = rawName.trim();
  if (!trimmed) return "Shared item";
  if (trimmed.includes("/") || /\.[a-z0-9]{1,8}$/i.test(trimmed)) {
    return trimmed;
  }
  const withoutNumericSuffix = trimmed.replace(/[-_]\d+$/, "");
  const words = (withoutNumericSuffix || trimmed)
    .replace(/[-_]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!words) return trimmed;
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function isTerminalSessionHolder(owner: string): boolean {
  return /^cli(?::|$)/i.test(owner.trim());
}

function EventsColumn({ events }: { events: CoordinationEventEntry[] }) {
  if (events.length === 0) return null;
  return (
    <div
      data-testid="events-column"
      className="mt-6 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-4 flex flex-col gap-2"
    >
      <h2 className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-1">
        Recent coordination
      </h2>
      {events.map((ev, i) => (
        <div
          key={`${ev.timestamp}-${i}`}
          data-testid="event-row"
          className="bg-white dark:bg-slate-900 rounded-lg px-3 py-2"
        >
          <p className="text-xs text-slate-500 mb-0.5">
            {ev.from_session} → {ev.to_session} · {formatCoordinationRelativeTime(ev.timestamp)}
          </p>
          <p className="text-sm text-slate-700 dark:text-slate-300 line-clamp-2">{ev.message}</p>
        </div>
      ))}
    </div>
  );
}

function resolveAgentsTabFromParam(
  rawParam: string | null,
  availableTabs: readonly string[] = BASE_TABS,
): string | null {
  if (!rawParam) return null;
  const norm = rawParam.trim().toLowerCase();
  if (!norm) return null;
  const mapped =
    norm === "active"
      ? "Active"
      : norm === "recent" || norm === "history"
        ? "Recent"
        : norm === "templates" || norm === "insights"
          ? "Templates"
          : norm === "teams"
            ? "Teams"
            : null;
  if (mapped && availableTabs.includes(mapped)) {
    return mapped;
  }
  return "Active";
}

/** One entry in the Templates tab, wherever the template comes from. */
type TemplateListItem = Pick<
  TemplateCardProps,
  "name" | "description" | "icon" | "aliases" | "source" | "capabilities" | "parseError" | "testId" | "onDelete"
> & { onUse: () => void; group: string };

type RaiseLimitField = "max_active_minutes" | "max_starts" | "max_repair_rounds";

interface RaiseLimitDraft {
  field: RaiseLimitField;
  oldValue: number;
  newValue: number;
}

type WorkflowRunStepSummary = {
  id?: string;
  name?: string;
  status?: string;
  requires_human_approval?: boolean;
  approval_kind?: string | null;
};

type ActiveWorkflowRunStatusExtended =
  | ActiveWorkflowRunStatus
  | "waiting_for_stage_approval";

type ActiveWorkflowRunWithStage = Omit<ActiveWorkflowRun, "status"> & {
  status: ActiveWorkflowRunStatusExtended;
  approval_kind?: string | null;
  pending_stage_approval?: {
    stage_id: string;
    stage_name?: string;
    approval_kind?: string | null;
  } | null;
  steps?: WorkflowRunStepSummary[];
};

function formatWorkflowRunStatusLabel(status: ActiveWorkflowRunStatusExtended): string {
  switch (status) {
    case "running":
      return "Running";
    case "paused":
      return "Paused";
    case "stopping":
      return "Stopping...";
    case "stopped":
      return "Stopped";
    case "waiting_for_approval":
    case "waiting_for_stage_approval":
      return "Waiting for approval";
    case "limit_reached":
      return "Limit reached";
    case "interrupted":
      return "Interrupted";
    case "done":
      return "Done";
    default:
      return status;
  }
}

function workflowRunStatusStyle(status: ActiveWorkflowRunStatusExtended): string {
  switch (status) {
    case "running":
      return "bg-cyan-500/15 text-cyan-700 dark:text-cyan-300 border-cyan-500/30";
    case "stopping":
    case "paused":
    case "waiting_for_approval":
    case "waiting_for_stage_approval":
    case "limit_reached":
      return "bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30";
    case "interrupted":
      return "bg-red-500/15 text-red-700 dark:text-red-300 border-red-500/30";
    case "done":
      return "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30";
    case "stopped":
    default:
      return "bg-slate-500/15 text-slate-700 dark:text-slate-300 border-slate-500/30";
  }
}

function buildDefaultRaiseDraft(
  run: ActiveWorkflowRunWithStage,
  field: RaiseLimitField = "max_active_minutes",
): RaiseLimitDraft {
  if (field === "max_starts") {
    return {
      field,
      oldValue: run.max_starts,
      newValue: run.max_starts + 5,
    };
  }
  if (field === "max_repair_rounds") {
    return {
      field,
      oldValue: run.max_repair_rounds,
      newValue: run.max_repair_rounds + 1,
    };
  }
  return {
    field: "max_active_minutes",
    oldValue: run.max_active_minutes,
    newValue: run.max_active_minutes + 30,
  };
}

function ActiveWorkflowRunsStrip({
  runs,
  isRemote,
  remotePermission,
  hostCopy = getHostPlatformCopy(),
  busyMap,
  notices,
  raiseDrafts,
  onOpenRaiseSummary,
  onChangeRaiseField,
  onCancelRaiseSummary,
  onConfirmRaiseSummary,
  onPause,
  onResume,
  onStop,
  onApproveLimitRaise,
  onApproveStage,
  onApproveFinal,
}: {
  runs: ActiveWorkflowRunWithStage[];
  isRemote: boolean;
  remotePermission: "view" | "interact" | "control";
  hostCopy?: HostPlatformCopy;
  busyMap: Record<string, string>;
  notices: Record<string, { kind: "info" | "error"; text: string }>;
  raiseDrafts: Record<string, RaiseLimitDraft>;
  onOpenRaiseSummary: (run: ActiveWorkflowRunWithStage) => void;
  onChangeRaiseField: (run: ActiveWorkflowRunWithStage, field: RaiseLimitField) => void;
  onCancelRaiseSummary: (runId: string) => void;
  onConfirmRaiseSummary: (run: ActiveWorkflowRunWithStage, draft: RaiseLimitDraft) => void;
  onPause: (runId: string) => void;
  onResume: (runId: string) => void;
  onStop: (runId: string) => void;
  onApproveLimitRaise: (run: ActiveWorkflowRunWithStage) => void;
  onApproveStage: (runId: string, stageId?: string, stageName?: string) => void;
  onApproveFinal: (runId: string) => void;
}) {
  if (runs.length === 0) return null;

  const isViewPhone = isRemote && remotePermission === "view";
  const isInteractPhone = isRemote && remotePermission === "interact";
  const isControlPhone = isRemote && remotePermission === "control";
  const isLocalMac = !isRemote;

  return (
    <section
      data-testid="active-workflow-runs-panel"
      aria-label="Active workflow runs"
      className="mb-6 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white/60 dark:bg-slate-900/50 p-4 space-y-3"
    >
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
          Active Workflow Runs
        </h2>
        <span className="text-xs text-slate-500 dark:text-slate-400">
          {runs.length} {runs.length === 1 ? "run" : "runs"}
        </span>
      </div>

      <div className="space-y-3">
        {runs.map((run) => {
          const elapsedMinutes = Math.max(0, Math.floor((run.active_elapsed_seconds || 0) / 60));
          const providerLabel = formatProviderLabel(run.current_provider) || "Not assigned";
          const stepLabel = run.current_step_name?.trim() || "Starting";
          const busyAction = busyMap[run.run_id];
          const isBusy = Boolean(busyAction);
          const draft = raiseDrafts[run.run_id];
          const notice = notices[run.run_id];
          const unconfirmed = Array.isArray(run.unconfirmed_agents)
            ? run.unconfirmed_agents.filter(Boolean)
            : [];
          const canPause =
            run.status !== "paused" &&
            run.status !== "stopping" &&
            run.status !== "stopped" &&
            run.status !== "done";
          const canStop =
            run.status !== "stopping" &&
            run.status !== "stopped" &&
            run.status !== "done";
          const waitingStageStep = Array.isArray(run.steps)
            ? run.steps.find(
                (s) =>
                  s.status === "waiting_for_approval" &&
                  s.approval_kind !== "final_result",
              )
            : undefined;
          const hasFinalWaitingStep = Array.isArray(run.steps)
            ? run.steps.some(
                (s) =>
                  s.status === "waiting_for_approval" &&
                  s.approval_kind === "final_result",
              )
            : false;
          const isFinalApprovalPending = Boolean(
            run.pending_final_approval ||
              run.approval_kind === "final_result" ||
              run.pause_reason === "awaiting_final_approval" ||
              hasFinalWaitingStep,
          );
          const isNonApprovalPause =
            run.pause_reason === "out_of_scope_files" ||
            run.pause_reason === "missing_file_list" ||
            run.pause_reason === "repairs_exhausted";
          const pendingStageInfo =
            !isFinalApprovalPending && !isNonApprovalPause
              ? run.pending_stage_approval &&
                run.pending_stage_approval.approval_kind !== "final_result"
                ? {
                    stageId: run.pending_stage_approval.stage_id,
                    stageName:
                      run.pending_stage_approval.stage_name?.trim() ||
                      run.current_step_name?.trim() ||
                      undefined,
                  }
                : waitingStageStep
                  ? {
                      stageId: waitingStageStep.id,
                      stageName:
                        waitingStageStep.name?.trim() ||
                        run.current_step_name?.trim() ||
                        undefined,
                    }
                  : run.status === "waiting_for_stage_approval" ||
                      (run.status === "waiting_for_approval" &&
                        (!Array.isArray(run.steps) || run.steps.length === 0))
                    ? {
                        stageId: undefined,
                        stageName: run.current_step_name?.trim() || undefined,
                      }
                    : null
              : null;
          const canResume =
            run.status === "paused" ||
            run.status === "limit_reached" ||
            (run.status === "waiting_for_approval" &&
              !isFinalApprovalPending &&
              !pendingStageInfo &&
              !isNonApprovalPause);

          return (
            <div
              key={run.run_id}
              data-testid={`workflow-run-card-${run.run_id}`}
              className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-950/80 p-4 space-y-3"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-white break-words">
                    {run.spec_title
                      ? `${run.spec_title} · ${run.workflow_name}`
                      : run.workflow_name}
                  </h3>
                  <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-400 break-words">
                    Step: <span className="font-medium text-slate-800 dark:text-slate-200">{stepLabel}</span>
                    {" · "}
                    AI: <span className="font-medium text-slate-800 dark:text-slate-200">{providerLabel}</span>
                  </p>
                </div>

                <span
                  data-testid={`workflow-run-status-${run.run_id}`}
                  className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold border ${workflowRunStatusStyle(run.status)}`}
                >
                  {formatWorkflowRunStatusLabel(run.status)}
                </span>
              </div>

              <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-slate-700 dark:text-slate-300">
                <span>
                  Time: <span className="font-semibold">{elapsedMinutes}m of {run.max_active_minutes}m</span>
                </span>
                <span>
                  Starts: <span className="font-semibold">{run.starts_used} of {run.max_starts}</span>
                </span>
                <span>
                  Repairs: <span className="font-semibold">{run.repairs_used} of {run.max_repair_rounds}</span>
                </span>
              </div>

              {run.status === "stopping" && unconfirmed.length > 0 && (
                <p
                  data-testid={`workflow-run-stopping-agents-${run.run_id}`}
                  className="rounded-lg border border-amber-300 dark:border-amber-800/80 bg-amber-50 dark:bg-amber-950/40 px-3 py-2 text-xs text-amber-900 dark:text-amber-200 break-words"
                >
                  Stopping... Still waiting to confirm: {unconfirmed.join(", ")}
                </p>
              )}

              {run.pause_reason && run.status !== "stopping" && (
                <p
                  data-testid={`workflow-run-pause-reason-${run.run_id}`}
                  className="rounded-lg border border-amber-200 dark:border-slate-700 bg-amber-50/70 dark:bg-slate-900 px-3 py-2 text-xs text-slate-800 dark:text-slate-200 break-words"
                >
                  {run.pause_reason}
                </p>
              )}

              {run.pending_limit_raise && (
                <div
                  data-testid={`workflow-run-pending-raise-${run.run_id}`}
                  className="rounded-lg border border-amber-300 dark:border-amber-800/80 bg-amber-50 dark:bg-amber-950/40 px-3 py-2 text-xs text-amber-950 dark:text-amber-200 space-y-1"
                >
                  <p className="font-medium break-words">
                    Limit raise requested ({formatLimitRaiseChange(run.pending_limit_raise)})
                  </p>
                  <p className="break-words">
                    Likely extra usage or cost:{" "}
                    {run.pending_limit_raise.likely_extra_cost?.trim() || "unknown"}
                  </p>
                  {isRemote && <p>Approval happens on {hostCopy.host}</p>}
                </div>
              )}

              {notice && (
                <p
                  role={notice.kind === "error" ? "alert" : "status"}
                  className={`rounded-lg px-3 py-2 text-xs font-medium break-words ${
                    notice.kind === "error"
                      ? "bg-red-50 dark:bg-red-950/50 text-red-800 dark:text-red-200 border border-red-200 dark:border-red-900"
                      : "bg-blue-50 dark:bg-blue-950/50 text-blue-900 dark:text-blue-200 border border-blue-200 dark:border-blue-900"
                  }`}
                >
                  {notice.text}
                </p>
              )}

              {isViewPhone && (
                <div className="flex flex-wrap items-center gap-2 pt-1 text-xs text-slate-600 dark:text-slate-300">
                  <span className="inline-flex items-center min-h-[44px] px-3 py-2 rounded-lg bg-slate-100 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 font-medium">
                    Continue on {hostCopy.short}
                  </span>
                  {run.pending_final_approval && (
                    <span className="inline-flex items-center min-h-[44px] px-3 py-2 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-amber-900 dark:text-amber-200 font-medium">
                      Final approval requires {hostCopy.host}
                    </span>
                  )}
                </div>
              )}

              {(isInteractPhone || isControlPhone || isLocalMac) && (
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    data-testid={`pause-workflow-run-${run.run_id}`}
                    disabled={isBusy || !canPause}
                    onClick={() => onPause(run.run_id)}
                    className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-semibold text-slate-800 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {busyAction === "pause" ? "Pausing..." : "Pause"}
                  </button>

                  {(isControlPhone || isLocalMac) && canResume && (
                    <button
                      type="button"
                      data-testid={`resume-workflow-run-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() => onResume(run.run_id)}
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      {busyAction === "resume" ? "Resuming..." : "Resume"}
                    </button>
                  )}

                  <button
                    type="button"
                    data-testid={`stop-workflow-run-${run.run_id}`}
                    disabled={isBusy || !canStop}
                    onClick={() => onStop(run.run_id)}
                    className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg border border-red-300 dark:border-red-800 bg-red-500/10 hover:bg-red-500/20 text-xs font-semibold text-red-700 dark:text-red-300 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {busyAction === "stop" ? "Stopping..." : "Stop"}
                  </button>

                  {isControlPhone && (
                    <button
                      type="button"
                      data-testid={`ask-raise-limit-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() => onOpenRaiseSummary(run)}
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg border border-blue-400 dark:border-blue-700 bg-blue-500/10 hover:bg-blue-500/20 text-xs font-semibold text-blue-700 dark:text-blue-300 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      Ask to raise limit
                    </button>
                  )}

                  {isLocalMac && run.pending_limit_raise && (
                    <button
                      type="button"
                      data-testid={`approve-limit-raise-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() => onApproveLimitRaise(run)}
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      {busyAction === "approve-raise" ? "Approving..." : "Approve limit raise"}
                    </button>
                  )}

                  {isLocalMac && !run.pending_limit_raise && (
                    <button
                      type="button"
                      data-testid={`raise-limit-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() => onOpenRaiseSummary(run)}
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg border border-blue-400 dark:border-blue-700 bg-blue-500/10 hover:bg-blue-500/20 text-xs font-semibold text-blue-700 dark:text-blue-300 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      Raise limit
                    </button>
                  )}

                  {(isLocalMac || isControlPhone) && pendingStageInfo && (
                    <button
                      type="button"
                      data-testid={`approve-workflow-stage-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() =>
                        onApproveStage(
                          run.run_id,
                          pendingStageInfo.stageId,
                          pendingStageInfo.stageName,
                        )
                      }
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      {busyAction === "approve-stage"
                        ? "Approving..."
                        : pendingStageInfo.stageName
                          ? `Approve ${pendingStageInfo.stageName}`
                          : "Approve stage"}
                    </button>
                  )}

                  {isLocalMac && run.pending_final_approval && (
                    <button
                      type="button"
                      data-testid={`approve-final-result-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() => onApproveFinal(run.run_id)}
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      {busyAction === "approve-final" ? "Approving..." : "Approve final result"}
                    </button>
                  )}

                  {isRemote && run.pending_final_approval && (
                    <span
                      data-testid={`final-approval-mac-only-${run.run_id}`}
                      className="inline-flex items-center min-h-[44px] px-3 py-2 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-xs font-medium text-amber-900 dark:text-amber-200"
                    >
                      Final approval requires {hostCopy.host}
                    </span>
                  )}
                </div>
              )}

              {draft && (isControlPhone || isLocalMac) && (
                <div
                  data-testid={`raise-limit-summary-${run.run_id}`}
                  className="rounded-xl border border-blue-300 dark:border-blue-800 bg-slate-50 dark:bg-slate-900 p-3.5 space-y-3 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="font-semibold text-slate-900 dark:text-white">
                      Review limits before raising
                    </p>
                    {isRemote && (
                      <span className="font-medium text-amber-700 dark:text-amber-300">
                        Approval happens on {hostCopy.host}
                      </span>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <label
                      htmlFor={`raise-field-${run.run_id}`}
                      className="text-slate-700 dark:text-slate-300 font-medium"
                    >
                      Limit to raise
                    </label>
                    <select
                      id={`raise-field-${run.run_id}`}
                      value={draft.field}
                      onChange={(e) =>
                        onChangeRaiseField(run, e.target.value as RaiseLimitField)
                      }
                      className="min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-1.5 text-xs text-slate-900 dark:text-white"
                    >
                      <option value="max_active_minutes">
                        Longest running time ({run.max_active_minutes}m to {run.max_active_minutes + 30}m)
                      </option>
                      <option value="max_starts">
                        Most agent starts ({run.max_starts} to {run.max_starts + 5})
                      </option>
                      <option value="max_repair_rounds">
                        Most repair rounds ({run.max_repair_rounds} to {run.max_repair_rounds + 1})
                      </option>
                    </select>
                  </div>

                  <dl className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-slate-700 dark:text-slate-300">
                    <div>
                      <dt className="text-slate-500 dark:text-slate-400">Most agent starts</dt>
                      <dd className="font-medium">
                        {run.starts_used} of {run.max_starts} used
                        {draft.field === "max_starts" ? ` (new limit: ${draft.newValue})` : ""}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 dark:text-slate-400">Most repair rounds</dt>
                      <dd className="font-medium">
                        {run.repairs_used} of {run.max_repair_rounds} used
                        {draft.field === "max_repair_rounds" ? ` (new limit: ${draft.newValue})` : ""}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 dark:text-slate-400">Longest running time</dt>
                      <dd className="font-medium">
                        {elapsedMinutes}m of {run.max_active_minutes}m
                        {draft.field === "max_active_minutes" ? ` (new limit: ${draft.newValue}m)` : ""}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 dark:text-slate-400">How it is paid for</dt>
                      <dd className="font-medium">
                        {run.billing_mode === "paid_key"
                          ? `Paid key (up to $${run.max_spend_usd ?? 0})`
                          : "Your subscription"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 dark:text-slate-400">Likely extra usage or cost</dt>
                      <dd className="font-medium">
                        {run.billing_mode === "paid_key"
                          ? "unknown"
                          : "Included in your subscription"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500 dark:text-slate-400">What it may do</dt>
                      <dd className="font-medium">
                        Edit its own copy of the project. Never merge, deploy, or publish.
                      </dd>
                    </div>
                  </dl>

                  <div className="flex flex-wrap items-center justify-end gap-2">
                    <button
                      type="button"
                      data-testid={`cancel-raise-limit-${run.run_id}`}
                      onClick={() => onCancelRaiseSummary(run.run_id)}
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      data-testid={`confirm-raise-limit-request-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() => onConfirmRaiseSummary(run, draft)}
                      className="inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      {isRemote ? "Send request to Mac" : "Confirm limit raise"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

export default function Agents() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialResolvedTab = resolveAgentsTabFromParam(searchParams.get("tab"), BASE_TABS) ?? "Active";
  const [activeTab, setActiveTab] = useState(initialResolvedTab);
  const navigate = useNavigate();
  // Ref so fetchAgents can read the current tab without a stale closure.
  const activeTabRef = useRef(initialResolvedTab);
  const setActiveTabWithRef = (tab: string) => {
    activeTabRef.current = tab;
    setActiveTab(tab);
  };
  useEffect(() => {
    const resolved = resolveAgentsTabFromParam(searchParams.get("tab"), BASE_TABS) ?? "Active";
    if (resolved && resolved !== activeTabRef.current) {
      setActiveTabWithRef(resolved);
    }
  }, [searchParams]);
  // Seed from the localStorage cache so the first paint shows the last
  // known list of agents instead of the empty "Loading..." state.
  // Needle 299. The daemon-filter matches the runtime filter in
  // fetchAgents so a stale cached daemon row never sneaks back in.
  const [allAgents, setAllAgents] = useState<AgentInfo[]>(() =>
    readAgentsCache().filter((a) => a.name !== 'daemon'),
  );
  // Tracks whether the first /agents fetch has resolved. We use this to show
  // a loading state on first paint instead of flashing the empty state.
  // Subsequent polling refreshes do not reset this flag, so the spinner never
  // reappears during background updates.
  // When we have cached rows to show, start in the loaded state so the
  // "Loading..." placeholder never appears over real data.
  const [agentsLoaded, setAgentsLoaded] = useState<boolean>(
    () => readAgentsCache().length > 0,
  );
  const [, setActiveAgents] = useState<string[]>([]);
  // The same snapshot drives the sidebar and Active, including a confirmed
  // zero. Keep history separate: a missed heartbeat is not a completion.
  const storeAgents = useRunningAgentsStore((s) => s.agents)
  const feedConnected = useRunningAgentsStore((s) => s.connected)
  const hasSnapshot = useRunningAgentsStore((s) => s.lastUpdatedAt !== null || s.agents.length > 0)
  const activeRows = useMemo(() => {
    if (!hasSnapshot) {
      const now = Date.now()
      return allAgents.filter(a => isUserSpawnedAgent(a) && isAgentActive(a, now) && resolveAgentGhostState(a, now) !== 'ghost')
    }
    const details = new Map(allAgents.map(a => [a.name, a]))
    return storeAgents.map(row => ({
      source: 'claude-code', ...details.get(row.name), ...row,
      last_heartbeat_at: row.last_heartbeat_at ?? details.get(row.name)?.last_heartbeat_at,
    } as AgentInfo))
  }, [allAgents, storeAgents, hasSnapshot])

  const [connectionStatus, setConnectionStatus] = useState("Connecting...");
  const hasCachedRows = allAgents.length > 0 || storeAgents.length > 0;
  const isReconnecting =
    connectionStatus === "Disconnected" || (hasCachedRows && !feedConnected);
  const [, setDaemonRunning] = useState(false);
  // Rolling median of recent agent durations, used by AgentStatusBar
  // to compute "~Nm left". Fetched from /api/agents/duration-stats on
  // mount and refreshed every 5 minutes. Null until first response.
  const [durationStats, setDurationStats] = useState<{
    median_seconds: number;
    p75_seconds: number;
    sample_count: number;
    window_days: number;
  } | null>(null);
  // Seed template state from localStorage so the Templates tab paints
  // cards immediately instead of flashing the empty state while the
  // three fetches run. The background fetch reconciles any drift.
  const [templates, setTemplates] = useState<TemplatesResponse["templates"]>(
    () => readTemplatesCache<TemplatesResponse["templates"][number]>(TEMPLATES_CACHE_KEY),
  );
  // Seed from cache OR a hardcoded PM persona default so the first cold
  // visit (no localStorage) still paints Roadmap and the other PM cards
  // synchronously. The fetch overwrites this once it returns.
  const [pmTemplates, setPmTemplates] = useState<PMAgentTemplate[]>(
    () => readPersonaTemplatesCacheOrSeed<PMAgentTemplate>(PM_TEMPLATES_CACHE_KEY),
  );
  // persona-aware: persona built-ins come from /agents/persona-templates,
  // user custom templates come from /agents/user-templates (persona-agnostic).
  const [, setCurrentPersona] = useState<string>("");
  const [userTemplates, setUserTemplates] = useState<PMAgentTemplate[]>(
    () => readTemplatesCache<PMAgentTemplate>(USER_TEMPLATES_CACHE_KEY),
  );
  const [pmTemplateEditor, setPmTemplateEditor] = useState<{
    open: boolean;
    template: PMAgentTemplate | null;
    isNew: boolean;
  }>({ open: false, template: null, isNew: false });
  const [pmTemplateSaving, setPmTemplateSaving] = useState(false);

  // Escape closes the PM template editor modal.
  useEffect(() => {
    if (!pmTemplateEditor.open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPmTemplateEditor({ open: false, template: null, isNew: false });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pmTemplateEditor.open]);

  const [showNewForm, setShowNewForm] = useState(false);
  const [newAgentName, setNewAgentName] = useState("");
  const [newAgentPrompt, setNewAgentPrompt] = useState("");
  const [newAgentTokenLimit, setNewAgentTokenLimit] = useState<string>("");
  const [recoveringAgents, setRecoveringAgents] = useState<Record<string, boolean>>({});
  const [slidePickerFor, setSlidePickerFor] = useState<string | null>(null);
  const [, setLastUpdate] = useState<Date | null>(null);
  const [transcriptModal, setTranscriptModal] = useState<{name: string; content: string; loading: boolean; error?: string; retryable?: boolean} | null>(null);
  const { confirm, confirmProps } = useConfirm();
  const setAgentsLastViewed = useAppStore((s) => s.setAgentsLastViewed);

  // Mark agents as viewed on mount and when the window regains focus so the
  // sidebar badge clears the moment the user looks at this page.
  useEffect(() => {
    const mark = () => setAgentsLastViewed(new Date().toISOString());
    mark();
    window.addEventListener('focus', mark);
    return () => window.removeEventListener('focus', mark);
  }, [setAgentsLastViewed]);

  // Escape closes the transcript viewer.
  useEffect(() => {
    if (!transcriptModal) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setTranscriptModal(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [transcriptModal]);

  // Escape dismisses the slide format picker.
  useEffect(() => {
    if (!slidePickerFor) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setSlidePickerFor(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [slidePickerFor]);

  const openTranscript = async (name: string) => {
    setTranscriptModal({name, content: "", loading: true, error: undefined});
    try {
      const data = await api.get<{content: string; empty?: boolean; reason?: string}>(`/agents/${encodeURIComponent(name)}/transcript`);
      if (data.empty) {
        // Backend explicitly signalled no transcript. Show its reason
        // and do NOT offer a retry. This is not an error, just absence.
        setTranscriptModal({
          name,
          content: "",
          loading: false,
          error: data.reason ?? "No transcript available for this agent yet.",
          retryable: false,
        });
      } else {
        // 200 with content. Render it, clear any prior error state.
        setTranscriptModal({name, content: data.content ?? "", loading: false, error: undefined, retryable: false});
      }
    } catch (err) {
      // Distinguish real failures so the user sees an actionable
      // message with the HTTP status and a hint, not a generic
      // "Upstream unavailable" catch-all from the vite proxy.
      let msg: string;
      if (err instanceof ApiTimeoutError) {
        msg = "Transcript request timed out. The backend may be slow or stuck. Try again or check backend logs.";
      } else if (err instanceof ApiError) {
        if (err.status === 502 || err.status === 503 || err.status === 504) {
          msg = `Transcript endpoint returned ${err.status} (backend unreachable via proxy). Try again or check backend logs.`;
        } else if (err.status >= 500) {
          msg = `Transcript endpoint returned ${err.status}. Try again or check backend logs.`;
        } else {
          msg = `Transcript endpoint returned ${err.status}: ${err.message}`;
        }
      } else {
        const raw = err instanceof Error ? err.message : String(err);
        msg = `Could not load transcript (${raw}). Try again or check backend logs.`;
      }
      setTranscriptModal({
        name,
        content: "",
        loading: false,
        error: msg,
        retryable: true,
      });
    }
  };

  const addNotification = useNotificationStore((s) => s.addNotification);
  // Track previous agent statuses to detect changes between polls
  const prevStatusRef = useRef<Record<string, string>>({});

  // Grant / permission request state (inline on Active agent cards)
  const [grants, setGrants] = useState<GrantRequest[]>([]);
  const [grantActioning, setGrantActioning] = useState<Record<string, boolean>>({});

  // WS-backed pending grants: merge store into local state.
  const wsGrants = useGrantsStore((s) => s.grants);

  // Memory state: per-agent memory facts and summaries
  const [agentMemory, setAgentMemory] = useState<Record<string, AgentMemoryResponse>>({});
  const [agentNotes, setAgentNotes] = useState<Record<string, AgentNoteRecord[]>>({});
  const [memoryClearing, setMemoryClearing] = useState<Record<string, boolean>>({});

  // Nudge state: per-agent input text and message history
  const [nudgeInputs, setNudgeInputs] = useState<Record<string, string>>({});
  const [nudgeHistory, setNudgeHistory] = useState<Record<string, NudgeRecord[]>>({});
  const [nudgeReplies, setNudgeReplies] = useState<Record<string, NudgeReplyRecord[]>>({});
  // Per-agent "since" marker used by the long-poll version of
  // fetchNudges. A ref (not state) so the freshly updated timestamp is
  // visible to the next long-poll iteration without re-rendering. The
  // value is the newest ISO timestamp the UI has already seen across
  // nudges, session_nudges, replies, and session_replies for that
  // agent. Used as the ?since= query param so the backend blocks the
  // request until something strictly newer arrives (needle 300).
  const nudgeSinceRef = useRef<Record<string, string>>({});
  // Tracks the spawned_at seen for each agent name. When it changes the
  // agent was respawned and local nudge/reply state is stale, cleared
  // before the next merge so old bubbles don't bleed into a fresh session.
  const agentSpawnedAtRef = useRef<Record<string, string>>({});
  const [nudgeSending, setNudgeSending] = useState<Record<string, boolean>>({});
  // Per-agent inline error message for the nudge Send flow. Empty
  // string means no error. Shown under the input so a failed send is
  // never silent (feedback_chat_response_silent.md).
  const [nudgeErrors, setNudgeErrors] = useState<Record<string, string>>({});
  const [expandedAgent, setExpandedAgent] = useState<string | null>(null);
  const [handoffTarget, setHandoffTarget] = useState<{
    agentName: string;
    taskId?: string;
    currentModel?: string;
    stillRunning?: boolean;
  } | null>(null);
  const [agentReviews, setAgentReviews] = useState<Record<string, ReviewRecord | null>>({});
  const [receiptVisibleMap, setReceiptVisibleMap] = useState<Record<string, boolean>>({});
  const [reviewRefreshKey, setReviewRefreshKey] = useState(0);
  const handleAgentReviewChange = useCallback((name: string, next: ReviewRecord | null) => {
    setAgentReviews((prev) => (prev[name] === next ? prev : { ...prev, [name]: next }));
  }, []);
  const handleReceiptVisibilityChange = useCallback((name: string, visible: boolean) => {
    setReceiptVisibleMap((prev) => (prev[name] === visible ? prev : { ...prev, [name]: visible }));
  }, []);
  const [agentRoadmaps, setAgentRoadmaps] = useState<Record<string, RoadmapQuarter[]>>({});
  const [roadmapFilePath, setRoadmapFilePath] = useState<string>('');
  // Active Sessions cards start collapsed so the list is scannable at a
  // glance. Clicking Expand on a card reveals the metrics bar, chat
  // thread, message input, and transcript controls. Each agent has its
  // own entry so multiple cards can be expanded independently. The map
  // is persisted in sessionStorage so an in-tab navigation preserves
  // what the user chose, but a fresh tab starts every card collapsed.
  const [activeExpandedMap, setActiveExpandedMap] = useState<Record<string, boolean>>(
    () => readActiveExpandedMap(),
  );
  const toggleActiveExpanded = useCallback((agentName: string) => {
    setActiveExpandedMap((prev) => {
      const next = { ...prev, [agentName]: !prev[agentName] };
      writeActiveExpandedMap(next);
      return next;
    });
  }, []);
  // Recent tab hides cancelled, terminated_stale, killed, abandoned,
  // stopped, and failed rows by default. Clicking the chip flips this
  // flag to show them. Persisted to localStorage so a page refresh
  // keeps the user's choice.
  const [showInactive, setShowInactive] = useState<boolean>(() => readShowCancelledPref());
  const toggleShowInactive = () => {
    setShowInactive((prev) => {
      const next = !prev;
      writeShowCancelledPref(next);
      return next;
    });
  };
  // Recent tab also hides agents spawned by scripts/e2e_smoke.sh. The
  // backend tags them source="e2e-smoke" when the spawn context contains
  // "e2e test only". Default hidden, click to reveal, persist across
  // refreshes just like the cancelled toggle.
  const [showE2e, setShowE2e] = useState<boolean>(() => readShowE2ePref());
  const toggleShowE2e = () => {
    setShowE2e((prev) => {
      const next = !prev;
      writeShowE2ePref(next);
      return next;
    });
  };
  const { showChat, toggleShowChat } = useChatFilter();

  // Coordination locks (needle 338): driven by WS feed (->1130)
  const locks = useLocksStore((s) => s.locks);
  const setLocks = useLocksStore((s) => s.setLocks);
  const [releasingLock, setReleasingLock] = useState<Record<string, boolean>>({});
  const [showStaleLocks, setShowStaleLocks] = useState(false);
  const [expandedLockDetails, setExpandedLockDetails] = useState<Record<string, boolean>>({});

  // Session enrichment: label, activity, recent_files, stuck from /sessions/coordination
  const [coordinationConflicts, setCoordinationConflicts] = useState<ConflictEntry[]>([]);
  const [coordinationEvents, setCoordinationEvents] = useState<CoordinationEventEntry[]>([]);
  const [todayDigest, setTodayDigest] = useState<DigestData | null>(null);
  const [sessionEnrichmentMap, setSessionEnrichmentMap] = useState<Record<string, {
    label?: string;
    activity?: string;
    recent_files?: string[];
    stuck?: boolean;
  }>>({});

  // Context pressure per agent (needle 337)
  const [contextPressure, setContextPressure] = useState<Record<string, { available: boolean; pressure_pct?: number }>>({});

  // Active workflow runs supervision & remote phone permission state (Release 3E)
  const [workflowRuns, setWorkflowRuns] = useState<ActiveWorkflowRunWithStage[]>([]);
  const [remoteSession, setRemoteSession] = useState<{
    isRemote: boolean;
    permission: "view" | "interact" | "control";
    platformLabel?: KnownHostPlatform;
  }>(() => ({
    isRemote: isNativeIos(),
    permission: isNativeIos() ? "view" : "control",
  }));
  const hostCopy = useHostPlatformCopy({ platformLabel: remoteSession.platformLabel });
  const [workflowRunBusy, setWorkflowRunBusy] = useState<Record<string, string>>({});
  const [workflowRunNotices, setWorkflowRunNotices] = useState<
    Record<string, { kind: "info" | "error"; text: string }>
  >({});
  const [raiseDrafts, setRaiseDrafts] = useState<Record<string, RaiseLimitDraft>>({});

  const fetchRemoteAccessSession = useCallback(async () => {
    try {
      const data = await api.get<RemoteSessionState>("/remote-access/session");
      const isRemote = isNativeIos() || Boolean(data?.is_remote ?? data?.remote);
      const rawPerm = data?.permission;
      const permission: "view" | "interact" | "control" =
        rawPerm === "view" || rawPerm === "interact" || rawPerm === "control"
          ? rawPerm
          : isRemote
            ? "view"
            : "control";
      const platformLabel = normalizeHostPlatformLabel(data?.platform_label) ?? undefined;
      setRemoteSession({ isRemote, permission, platformLabel });
    } catch {
      // Default to local Mac on localhost or view-only on native iOS when session route fails.
    }
  }, []);

  const fetchWorkflowRuns = useCallback(async (opts?: { force?: boolean }) => {
    if (!opts?.force && typeof document !== "undefined" && document.hidden) {
      return;
    }
    try {
      const data = await api.get<{ runs?: ActiveWorkflowRunWithStage[] }>("/workflows/active-runs");
      setWorkflowRuns(Array.isArray(data?.runs) ? data.runs : []);
    } catch {
      // Gracefully ignore 404 or transient errors so existing screens never break.
    }
  }, []);

  const handlePauseWorkflowRun = async (runId: string) => {
    if (workflowRunBusy[runId]) return;
    setWorkflowRunBusy((prev) => ({ ...prev, [runId]: "pause" }));
    try {
      await api.post(`/workflows/runs/${encodeURIComponent(runId)}/pause`, {});
      setWorkflowRuns((prev) =>
        prev.map((r) => (r.run_id === runId ? { ...r, status: "paused" } : r)),
      );
      await fetchWorkflowRuns({ force: true });
    } catch (err) {
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "error",
          text: err instanceof ApiError ? err.message : "Could not pause this run. Please try again.",
        },
      }));
    } finally {
      setWorkflowRunBusy((prev) => {
        const next = { ...prev };
        delete next[runId];
        return next;
      });
    }
  };

  const handleResumeWorkflowRun = async (runId: string) => {
    if (workflowRunBusy[runId]) return;
    setWorkflowRunBusy((prev) => ({ ...prev, [runId]: "resume" }));
    try {
      await api.post(`/workflows/runs/${encodeURIComponent(runId)}/resume`, {});
      setWorkflowRuns((prev) =>
        prev.map((r) => (r.run_id === runId ? { ...r, status: "running", pause_reason: null } : r)),
      );
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "info",
          text: "Run resumed.",
        },
      }));
      await fetchWorkflowRuns({ force: true });
    } catch (err) {
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "error",
          text: err instanceof ApiError ? err.message : "Could not resume this run. Please try again.",
        },
      }));
      await fetchWorkflowRuns({ force: true });
    } finally {
      setWorkflowRunBusy((prev) => {
        const next = { ...prev };
        delete next[runId];
        return next;
      });
    }
  };

  const handleStopWorkflowRun = async (runId: string) => {
    if (workflowRunBusy[runId]) return;
    setWorkflowRunBusy((prev) => ({ ...prev, [runId]: "stop" }));
    // Never mark a run "stopped" before all processes are confirmed gone.
    setWorkflowRuns((prev) =>
      prev.map((r) => (r.run_id === runId ? { ...r, status: "stopping" } : r)),
    );
    try {
      await api.post(`/workflows/runs/${encodeURIComponent(runId)}/stop`, {});
      await fetchWorkflowRuns({ force: true });
    } catch (err) {
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "error",
          text: err instanceof ApiError ? err.message : "Could not stop this run. Please try again.",
        },
      }));
      await fetchWorkflowRuns({ force: true });
    } finally {
      setWorkflowRunBusy((prev) => {
        const next = { ...prev };
        delete next[runId];
        return next;
      });
    }
  };

  const handleOpenRaiseSummary = (run: ActiveWorkflowRunWithStage) => {
    const defaultField: RaiseLimitField =
      run.starts_used >= run.max_starts &&
      Math.floor((run.active_elapsed_seconds || 0) / 60) < run.max_active_minutes
        ? "max_starts"
        : "max_active_minutes";
    setRaiseDrafts((prev) => ({
      ...prev,
      [run.run_id]: buildDefaultRaiseDraft(run, defaultField),
    }));
  };

  const handleChangeRaiseField = (run: ActiveWorkflowRunWithStage, field: RaiseLimitField) => {
    setRaiseDrafts((prev) => ({
      ...prev,
      [run.run_id]: buildDefaultRaiseDraft(run, field),
    }));
  };

  const handleCancelRaiseSummary = (runId: string) => {
    setRaiseDrafts((prev) => {
      const next = { ...prev };
      delete next[runId];
      return next;
    });
  };

  const handleConfirmRaiseSummary = async (run: ActiveWorkflowRunWithStage, draft: RaiseLimitDraft) => {
    const runId = run.run_id;
    if (workflowRunBusy[runId]) return;
    setWorkflowRunBusy((prev) => ({ ...prev, [runId]: "raise-request" }));
    try {
      if (remoteSession.isRemote) {
        await api.post(`/workflows/runs/${encodeURIComponent(runId)}/raise-limit-request`, {
          field: draft.field,
          old_value: draft.oldValue,
          new_value: draft.newValue,
        });
        setWorkflowRunNotices((prev) => ({
          ...prev,
          [runId]: {
            kind: "info",
            text: `Limit raise request sent. Approval happens on ${hostCopy.host}.`,
          },
        }));
      } else {
        await api.post(`/workflows/runs/${encodeURIComponent(runId)}/approve-limit-raise`, {
          field: draft.field,
          old_value: draft.oldValue,
          new_value: draft.newValue,
        });
        setWorkflowRunNotices((prev) => ({
          ...prev,
          [runId]: {
            kind: "info",
            text: "Limit raised for this run.",
          },
        }));
      }
      handleCancelRaiseSummary(runId);
      await fetchWorkflowRuns({ force: true });
    } catch (err) {
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "error",
          text:
            err instanceof ApiError
              ? err.message
              : "Could not submit this limit raise. Please try again.",
        },
      }));
    } finally {
      setWorkflowRunBusy((prev) => {
        const next = { ...prev };
        delete next[runId];
        return next;
      });
    }
  };

  const handleApprovePendingLimitRaise = async (run: ActiveWorkflowRunWithStage) => {
    const raise = run.pending_limit_raise;
    if (!raise || workflowRunBusy[run.run_id]) return;
    setWorkflowRunBusy((prev) => ({ ...prev, [run.run_id]: "approve-raise" }));
    try {
      await api.post(`/workflows/runs/${encodeURIComponent(run.run_id)}/approve-limit-raise`, {
        request_id: raise.request_id,
        field: raise.field,
        new_value: raise.new_value,
      });
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [run.run_id]: {
          kind: "info",
          text: "Limit raise approved.",
        },
      }));
      await fetchWorkflowRuns({ force: true });
    } catch (err) {
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [run.run_id]: {
          kind: "error",
          text:
            err instanceof ApiError
              ? err.message
              : "Could not approve this limit raise. Please try again.",
        },
      }));
    } finally {
      setWorkflowRunBusy((prev) => {
        const next = { ...prev };
        delete next[run.run_id];
        return next;
      });
    }
  };

  const handleApproveWorkflowStage = async (
    runId: string,
    stageId?: string,
    stageName?: string,
  ) => {
    if (workflowRunBusy[runId]) return;
    setWorkflowRunBusy((prev) => ({ ...prev, [runId]: "approve-stage" }));
    try {
      await api.post(
        `/workflows/runs/${encodeURIComponent(runId)}/approve-stage`,
        stageId ? { stage_id: stageId } : {},
      );
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "info",
          text: stageName ? `Approved ${stageName}.` : "Stage approved.",
        },
      }));
      await fetchWorkflowRuns({ force: true });
    } catch (err) {
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "error",
          text:
            err instanceof ApiError
              ? err.message
              : "Could not approve this stage. Please try again.",
        },
      }));
      await fetchWorkflowRuns({ force: true });
    } finally {
      setWorkflowRunBusy((prev) => {
        const next = { ...prev };
        delete next[runId];
        return next;
      });
    }
  };

  const handleApproveFinalResult = async (runId: string) => {
    if (workflowRunBusy[runId]) return;
    setWorkflowRunBusy((prev) => ({ ...prev, [runId]: "approve-final" }));
    try {
      await api.post(`/workflows/runs/${encodeURIComponent(runId)}/approve-final`, {});
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "info",
          text: "Final result approved.",
        },
      }));
      await fetchWorkflowRuns({ force: true });
    } catch (err) {
      setWorkflowRunNotices((prev) => ({
        ...prev,
        [runId]: {
          kind: "error",
          text:
            err instanceof ApiError
              ? err.message
              : "Could not approve the final result. Please try again.",
        },
      }));
    } finally {
      setWorkflowRunBusy((prev) => {
        const next = { ...prev };
        delete next[runId];
        return next;
      });
    }
  };

  // When an agent is respawned under the same name its spawned_at changes.
  // The backend purges nudges/replies on spawn, but the frontend keeps
  // per-name state that the merge in fetchNudges re-adds over the (now
  // empty) server response. Detect the change here and clear local state
  // so no prior-session bubbles bleed into the fresh chat thread.
  useEffect(() => {
    for (const agent of allAgents) {
      const name = agent.name;
      const spawnedAt = agent.spawned_at || agent.timestamp || "";
      if (!spawnedAt) continue;
      const prev = agentSpawnedAtRef.current[name];
      if (prev && prev !== spawnedAt) {
        setNudgeHistory((h) => {
          if (!h[name]) return h;
          const next = { ...h };
          delete next[name];
          return next;
        });
        setNudgeReplies((r) => {
          if (!r[name]) return r;
          const next = { ...r };
          delete next[name];
          return next;
        });
        delete nudgeSinceRef.current[name];
      }
      agentSpawnedAtRef.current[name] = spawnedAt;
    }
  }, [allAgents]);

  // Fetch nudge history and memory when expanding an agent.
  //
  // Instead of a 5s plain-GET poll (the pre-long-poll behaviour, which
  // meant replies took up to 5s to appear in the thread), we run a
  // recursive long-poll loop. The initial call does a snapshot GET to
  // seed the per-agent "since" marker; every subsequent call uses
  // ?wait=30&since=<latest_ts> and returns the instant something
  // strictly newer lands on the backend. A 60s safety interval still
  // does a plain refresh so a dropped connection or clock skew never
  // permanently wedges the thread.
  useEffect(() => {
    if (!expandedAgent) return;
    let cancelled = false;
    const agent = expandedAgent;
    (async () => {
      // Seed: snapshot GET so nudgeSinceRef has a marker before the
      // first long-poll iteration.
      await fetchNudges(agent);
      fetchMemory(agent);
      fetchNotes(agent);
      while (!cancelled) {
        await fetchNudges(agent, { longPoll: true });
        // Yield to the event loop between iterations. In production
        // the backend holds the long-poll open for up to 30s so this
        // is effectively a no-op. But if something returns instantly
        // (empty snapshot, proxy strips the wait param, a test mocks
        // api.get to resolve synchronously), the setTimeout keeps us
        // from busy-looping and starving the microtask queue.
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
    })();
    // Safety net: if a long-poll stalls for any reason (network
    // blip, backend restart, browser throttling the tab in the
    // background), a 60s snapshot refresh guarantees the thread
    // catches up eventually.
    const safety = setInterval(() => {
      if (!cancelled && !document.hidden) fetchNudges(agent);
    }, 60000);
    return () => {
      cancelled = true;
      clearInterval(safety);
    };
  }, [expandedAgent]);

  // Active Sessions cards hide the chat thread until expanded. When any
  // card opens for the first time, pull the nudge history and memory so
  // the thread shows existing messages immediately rather than an empty
  // box that only fills in after the next poll tick.
  const expandedActiveNames = Object.keys(activeExpandedMap)
    .filter((n) => activeExpandedMap[n])
    .sort()
    .join("|");
  useEffect(() => {
    if (!expandedActiveNames) return;
    for (const name of expandedActiveNames.split("|")) {
      if (!name) continue;
      fetchNudges(name);
      fetchMemory(name);
      fetchNotes(name);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [expandedActiveNames]);

  // Regression for needle 235: sending an inline nudge to a running
  // agent previously showed no reply because polling only fired while the card
  // was expanded. We now poll nudges for every active agent the user
  // has messaged in this session, whether or not its card is expanded,
  // so agent replies surface in the same place the user sent them.
  //
  // Speed-up: the pre-long-poll implementation did a plain GET every
  // 3 seconds, which put a 3s floor on how fast the ack bot reply
  // could show up in the thread. We now run one recursive long-poll
  // loop per agent with messages. Each loop uses
  // ?wait=30&since=<latest_ts> and wakes sub-second when a new nudge
  // or reply lands. The 60s safety refresh below guards against a
  // stalled connection so the thread never goes silent forever.
  // Only track agents that have at least one message. Agents whose nudgeHistory
  // entry was seeded with an empty array (e.g. from the expandedActiveNames
  // one-shot fetch) must NOT start a long-poll loop: there is nothing to
  // follow up on and the tight 100ms yield causes unbounded re-renders.
  const agentsWithMessages = Object.keys(nudgeHistory).filter(
    (name) => (nudgeHistory[name]?.length ?? 0) > 0,
  );
  const agentsWithMessagesKey = agentsWithMessages.sort().join("|");
  useEffect(() => {
    if (agentsWithMessages.length === 0) return;
    let cancelled = false;
    for (const name of agentsWithMessages) {
      (async () => {
        while (!cancelled) {
          await fetchNudges(name, { longPoll: true });
          // Yield to the event loop between iterations. See comment
          // above on the expanded-agent long-poll for rationale.
          await new Promise((resolve) => setTimeout(resolve, 100));
        }
      })();
    }
    const safety = setInterval(() => {
      if (cancelled || document.hidden) return;
      for (const name of agentsWithMessages) {
        fetchNudges(name);
      }
    }, 60000);
    return () => {
      cancelled = true;
      clearInterval(safety);
    };
    // Using the joined key string so the effect only re-subscribes
    // when the set of agents actually changes, not on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentsWithMessagesKey]);

  // Template editor modal state
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorInitial, setEditorInitial] = useState<CustomTemplate | null>(null);
  const [editorIsNew, setEditorIsNew] = useState(false);
  const [editorBuiltInName, setEditorBuiltInName] = useState<string | null>(null);
  // The system prompt shown in the template detail view (read-only)
  const [editorPromptTemplate, setEditorPromptTemplate] = useState<string | undefined>(undefined);
  // Detail view metadata
  const [editorTemplateId, setEditorTemplateId] = useState<string | undefined>(undefined);
  const [editorSource, setEditorSource] = useState<string | undefined>(undefined);
  const [editorAliases, setEditorAliases] = useState<string[] | undefined>(undefined);
  const [editorUserInputs, setEditorUserInputs] = useState<UserInput[] | undefined>(undefined);
  const [editorDeclaredMcps, setEditorDeclaredMcps] = useState<string[] | undefined>(undefined);
  const [editorDeclaredSkills, setEditorDeclaredSkills] = useState<string[] | undefined>(undefined);

  // MCP servers for the Templates tab
  const [mcpServers, setMcpServers] = useState<MCPServer[]>([]);
  const [mcpSaveError, setMcpSaveError] = useState<string | null>(null);
  const [ostkMcpServers, setOstkMcpServers] = useState<OstkMCPServer[]>([]);
  const [newMcpName, setNewMcpName] = useState('');
  const [newMcpUrl, setNewMcpUrl] = useState('');
  const [newMcpToken, setNewMcpToken] = useState('');
  const [showBrowse, setShowBrowse] = useState(false);
  const [browseSearch, setBrowseSearch] = useState('');
  const [expandedEntry, setExpandedEntry] = useState<string | null>(null);
  const [mcpHelpOpen, setMcpHelpOpen] = useState(false);

  // Custom templates live on the server via the app store. localStorage
  // is only a first paint cache.
  const customTemplates = useAppStore((s) => s.customAgentTemplates);
  const setCustomTemplates = useAppStore((s) => s.setCustomAgentTemplates);
  const savedFavorites = useAppStore((s) => s.favoriteAgentTemplates);
  const setFavorites = useAppStore((s) => s.setFavoriteAgentTemplates);
  const chatOpen = useAppStore((s) => s.chatOpen);
  const templateGridCols = chatOpen
    ? "grid grid-cols-1 lg:grid-cols-2 2xl:grid-cols-3 gap-3"
    : "grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3";
  const tabs = BASE_TABS;
  const agentFilterParam = (searchParams.get("q") || searchParams.get("agent") || "").trim();
  const clearAgentFilter = useCallback(() => {
    const next = new URLSearchParams(searchParams);
    next.set("tab", activeTabRef.current.toLowerCase());
    next.delete("q");
    next.delete("agent");
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  // Agent Teams state (→2147)
  const [teams, setTeams] = useState<AgentTeam[]>([]);
  const [teamsFailed, setTeamsFailed] = useState(false);
  const [teamsLoading, setTeamsLoading] = useState(false);

  const fetchTeams = useCallback(async () => {
    setTeamsLoading(true);
    setTeamsFailed(false);
    try {
      const data = await api.get('/teams');
      const list = (data as { teams: AgentTeam[] }).teams;
      setTeams(Array.isArray(list) ? list : []);
    } catch {
      setTeams([]);
      setTeamsFailed(true);
    } finally {
      setTeamsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeTab === "Teams") fetchTeams();
  }, [activeTab, fetchTeams]);

  // Fleets panel removed. The backend /agents/fleets/* endpoints stay
  // alive for backwards compatibility, but the Plans page template grid
  // is the new home for team-style starter templates.

  const addCustomTemplate = useCallback(
    (t: CustomTemplate) => {
      setCustomTemplates([...customTemplates, t]);
    },
    [customTemplates, setCustomTemplates],
  );

  const deleteCustomTemplate = useCallback(
    (name: string) => {
      setCustomTemplates(customTemplates.filter((t) => t.name !== name));
    },
    [customTemplates, setCustomTemplates],
  );


  // Aliases shown on agentfile cards (from the store's alias lists).
  // Keyed by Title Case template name.

  // Map agentfile template names to their pm-templates store IDs for the alias feature

  // Convert an agentfile stem name to Title Case.
  // Hyphens in stems become spaces so ``explain-plain`` becomes
  // ``Explain Plain`` and collapses with the pm-templates entry of the
  // same name (fixes the duplicate-card bug where ``Explain-plain`` and
  // ``Explain Plain`` both rendered).
  const toTitleCase = (name: string): string => {
    const map: Record<string, string> = {
      builder: "Builder",
      diagnose: "Diagnose",
      research: "Research",
      review: "Review",
      test: "Test",
    };
    const mapped = map[name.toLowerCase()];
    if (mapped) return mapped;
    return name
      .split(/[-_\s]+/)
      .filter(Boolean)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
      .join(" ");
  };

  const fetchAgents = async (opts?: { force?: boolean }) => {
    if (!opts?.force && typeof document !== "undefined" && document.hidden) {
      return;
    }
    try {
      const data = await api.get<AgentsResponse>("/agents");
      const newAgents = data.agents || [];

      // Detect status changes and fire notifications
      const prev = prevStatusRef.current;
      for (const agent of newAgents) {
        // Skip notifications for agents the user explicitly dismissed
        if (isDismissed(agent.name)) continue;
        const prevStatus = prev[agent.name];
        const newStatus = agent.status;
        if (prevStatus !== undefined && prevStatus !== newStatus) {
          const wasActive = ["running", "spawned", "starting", "stalled"].includes(prevStatus);
          const isDone = isTerminalAgentStatus(newStatus);
          if (wasActive && isDone && isUserSpawnedAgent(agent) && !isAgentActive(agent)) {
            // Pass the full agent so the store can filter out chat/audit/
            // hook/subscription rows via isUserSpawnedAgent. This stops the
            // "chat-default Agent finished" toast from firing (bug 1) and
            // the store dedupes on (name, status) so the same terminal
            // transition cannot fire twice (bug 2).
            addNotification(agent, prevStatus, newStatus);
            tryBrowserNotification(agent.name, newStatus);
            // Auto-switch from Active to Recent so the row moves without
            // requiring a manual tab click or page reload.
            if (activeTabRef.current === "Active" &&
                !newAgents.some(a => isUserSpawnedAgent(a) && isAgentActive(a) && resolveAgentGhostState(a, Date.now()) !== "ghost")) {
              setActiveTabWithRef("Recent");
            }
          }
        }
      }
      prevStatusRef.current = Object.fromEntries(newAgents.map((a) => [a.name, a.status]));

      const filtered = newAgents.filter(
        (a) => a.name !== 'daemon' && !isDismissed(a.name)
      );
      // Persist the last good response so the next cold visit paints
      // real rows from the first render. Needle 299.
      writeAgentsCache(filtered);
      setAllAgents(filtered);
      // A template can start just before the event arrives. Publish new
      // workers to both surfaces together, never just the page.
      const feed = useRunningAgentsStore.getState()
      const now = Date.now()
      const additions = filtered.filter(a => a.spawned_at && now - Date.parse(a.spawned_at) < 30_000 &&
        isUserSpawnedAgent(a) && isAgentActive(a, now) && resolveAgentGhostState(a, now) !== 'ghost' &&
        !feed.agents.some(row => row.name === a.name))
      if (feed.lastUpdatedAt && additions.length) {
        const next = [...feed.agents, ...additions]
        feed.setSnapshot(next.length, next)
      }
      setActiveAgents(data.active || []);
      setDaemonRunning(data.daemon_running ?? false);
      setConnectionStatus(data.daemon_running ? "Connected" : "Standby");
      setLastUpdate(new Date());
    } catch {
      setConnectionStatus("Disconnected");
    } finally {
      // Mark the inbox as loaded once the first fetch settles (success or
      // failure). This flips the Active tab from the loading state to either
      // the real agent list or the empty state, with no flash in between.
      setAgentsLoaded(true);
    }
  };

  const fetchTemplates = async () => {
    try {
      const data = await api.get<TemplatesResponse>("/agents/templates");
      const list = data.templates || [];
      setTemplates(list);
      // Persist the fresh list so the next cold visit to the Templates
      // tab paints real cards on first render instead of empty state.
      writeTemplatesCache(TEMPLATES_CACHE_KEY, list);
    } catch {
      // keep empty
    }
  };

  // Fetch persona from settings, then load persona-specific built-ins.
  // Falls back to "pm" when persona is not set so the section is never empty.
  const fetchPersonaTemplates = async () => {
    let persona = "";
    try {
      const settings = await api.get<{ persona?: string }>("/settings");
      persona = (settings.persona || "").trim();
    } catch {
      // keep empty persona, will default to pm
    }
    setCurrentPersona(persona);
    try {
      const effectivePersona = persona || "pm";
      const data = await api.get<PMTemplatesResponse & { persona: string }>(
        `/agents/persona-templates?persona=${encodeURIComponent(effectivePersona)}`
      );
      const list = data.templates || [];
      setPmTemplates(list);
      writeTemplatesCache(PM_TEMPLATES_CACHE_KEY, list);
    } catch {
      // keep empty
    }
  };

  const fetchUserTemplates = async () => {
    try {
      const data = await api.get<PMTemplatesResponse>("/agents/user-templates");
      const list = data.templates || [];
      setUserTemplates(list);
      writeTemplatesCache(USER_TEMPLATES_CACHE_KEY, list);
    } catch {
      // keep empty
    }
  };



  /** Open a template the person saved in this app. */
  const openCustomTemplate = (tpl: CustomTemplate) => {
    setEditorInitial(tpl);
    setEditorIsNew(false);
    setEditorBuiltInName(null);
    setEditorPromptTemplate(tpl.description || undefined);
    setEditorTemplateId(undefined);
    setEditorSource("custom");
    setEditorAliases([]);
    setEditorUserInputs(undefined);
    setEditorDeclaredMcps(undefined);
    setEditorDeclaredSkills(undefined);
    setEditorOpen(true);
  };

  const handleUsePmTemplate = (tpl: PMAgentTemplate) => {
    // Open the template detail modal so the user can type a prompt (or
    // accept the template's default prompt) and then spawn. The prior
    // fast-path skipped the modal and appended a random suffix to the
    // agent name; both of those were wrong. The modal gives the user the
    // intended "type what you want, click spawn" flow, and its spawn
    // callback calls handleSpawn() which already does optimistic insert +
    // Active tab switch, so the row still appears instantly on click.
    setEditorInitial({
      name: tpl.name,
      description: tpl.description,
      icon: tpl.icon,
      model: tpl.model,
      budget: tpl.budget,
    });
    setEditorIsNew(false);
    // Pass the template name through so the modal spawn path tags the
    // resulting agent row with its template. Without this the POST body
    // drops the `template` field entirely and the backend loses the
    // hook it uses to map agents back to their source template.
    setEditorBuiltInName(tpl.name);
    setEditorPromptTemplate(tpl.prompt_template);
    setEditorTemplateId(tpl.id);
    setEditorSource(tpl.source ?? (tpl.builtin ? "builtin" : "marketplace"));
    setEditorAliases(undefined);
    setEditorUserInputs(tpl.user_inputs);
    setEditorDeclaredMcps(tpl.declared_mcps);
    setEditorDeclaredSkills(tpl.declared_skills);
    setEditorOpen(true);
  };

  useEffect(() => {
    const templateId = searchParams.get('template');
    if (!templateId) return;
    const tpl = [...pmTemplates, ...userTemplates].find((t) => t.id === templateId && t.listed !== false);
    if (!tpl) return;
    setSearchParams({}, { replace: true });
    handleUsePmTemplate(tpl);
  }, [pmTemplates, userTemplates, searchParams]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleSavePmTemplate = async (d: Partial<PMAgentTemplate>) => {
    setPmTemplateSaving(true);
    try {
      if (pmTemplateEditor.isNew) {
        await api.post("/agents/user-templates", d);
      } else if (pmTemplateEditor.template) {
        await api.put(`/agents/user-templates/${pmTemplateEditor.template.id}`, d);
      }
      await fetchUserTemplates();
      setPmTemplateEditor({ open: false, template: null, isNew: false });
    } catch {
      // keep
    } finally {
      setPmTemplateSaving(false);
    }
  };

  const handleDeletePmTemplate = async (templateId: string) => {
    try {
      await api.delete(`/agents/user-templates/${templateId}`);
      await fetchUserTemplates();
    } catch {
      // keep
    }
  };

  const fetchGrants = useCallback(async (status = "pending") => {
    try {
      const data = await api.get<GrantsResponse>(`/agents/grants?status=${status}`);
      setGrants(data.grants || []);
    } catch {
      setGrants([]);
    }
  }, []);

  const handleApproveGrant = async (grantId: string) => {
    setGrantActioning((prev) => ({ ...prev, [grantId]: true }));
    try {
      await api.post(`/agents/grants/${grantId}/approve`);
      await fetchGrants();
    } catch {
      // handle silently
    } finally {
      setGrantActioning((prev) => ({ ...prev, [grantId]: false }));
    }
  };

  const handleDenyGrant = async (grantId: string) => {
    setGrantActioning((prev) => ({ ...prev, [grantId]: true }));
    try {
      await api.post(`/agents/grants/${grantId}/deny`);
      await fetchGrants();
    } catch {
      // handle silently
    } finally {
      setGrantActioning((prev) => ({ ...prev, [grantId]: false }));
    }
  };

  const fetchMemory = async (agentName: string) => {
    try {
      const data = await api.get<AgentMemoryResponse>(`/agents/${agentName}/memory`);
      setAgentMemory((prev) => ({ ...prev, [agentName]: data }));
    } catch {
      // keep existing
    }
  };

  const fetchNotes = async (agentName: string) => {
    try {
      const data = await api.get<{ notes: AgentNoteRecord[] }>(`/agents/${agentName}/notes`);
      setAgentNotes((prev) => ({ ...prev, [agentName]: data.notes || [] }));
    } catch {
      // keep existing
    }
  };

  function isRoadmapAgent(agent: AgentInfo): boolean {
    const tpl = (agent.template || '').toLowerCase().trim();
    return ['roadmap', 'pm-roadmap', 'builtin-pm-roadmap'].includes(tpl);
  }

  const followOnMap = useMemo(() => {
    const map = new Map<string, FollowOnAction[]>();
    for (const tpl of pmTemplates) {
      if (!tpl.follow_on_actions?.length) continue;
      const actions = tpl.follow_on_actions;
      map.set(tpl.id.toLowerCase(), actions);
      map.set(tpl.name.toLowerCase(), actions);
    }
    return map;
  }, [pmTemplates]);

  function getFollowOns(agent: AgentInfo): FollowOnAction[] {
    const tpl = (agent.template || '').toLowerCase().trim();
    return followOnMap.get(tpl) ?? followOnMap.get(tpl.replace(/^builtin-/, '')) ?? [];
  }

  const fetchRoadmapForAgent = useCallback(async (agentName: string) => {
    if (agentRoadmaps[agentName] !== undefined) return;
    try {
      const data = await api.get<{ content: string; path?: string }>('/agents/roadmap-output');
      const quarters = parseRoadmapJson(data.content);
      if (quarters && quarters.length > 0) {
        setAgentRoadmaps((prev) => ({ ...prev, [agentName]: quarters }));
        if (data.path) setRoadmapFilePath(data.path);
      }
    } catch { /* no roadmap yet */ }
  }, [agentRoadmaps]);

  const handleClearMemory = async (agentName: string) => {
    setMemoryClearing((prev) => ({ ...prev, [agentName]: true }));
    try {
      await api.delete(`/agents/${agentName}/memory`);
      setAgentMemory((prev) => ({
        ...prev,
        [agentName]: { agent: agentName, facts: {}, summaries: [] },
      }));
    } catch {
      // handle silently
    } finally {
      setMemoryClearing((prev) => ({ ...prev, [agentName]: false }));
    }
  };

  // Refresh the nudge + reply thread for one agent. When
  // options.longPoll is true, the request uses the backend long-poll
  // branch with ?wait=30&since=<latest_ts_seen>, so it blocks on the
  // server until something strictly newer than the caller's marker
  // lands. That collapses the old 3-5s UI polling gap (plain GET every
  // few seconds) down to sub-second delivery for both the ack bot
  // reply and the real subagent reply. Without options.longPoll it
  // does a plain snapshot GET (used on first open and as a safety
  // refresh). Needle for the speed-up follows the research in
  // docs/inline-chat-latency-research.md.
  const fetchNudges = async (
    agentName: string,
    options?: { longPoll?: boolean },
  ) => {
    try {
      const longPoll = !!options?.longPoll;
      let path = `/agents/${agentName}/nudges`;
      if (longPoll) {
        const since = nudgeSinceRef.current[agentName];
        // The backend requires a since marker to arm the long-poll
        // waiter. Without one it returns immediately, so we fall back
        // to a snapshot GET rather than wasting a connection. The
        // first call after mount has no marker yet; it will pick one
        // up from the snapshot response below.
        if (since) {
          path = `/agents/${agentName}/nudges?wait=30&since=${encodeURIComponent(since)}`;
        }
      }
      const data = await api.get<NudgesListResponse>(path);
      // Merge file-based and session nudges from the server, then
      // merge again with any optimistic entries we already have in
      // local state. A server poll must never erase a message the
      // user just sent, so local entries always win the dedupe and
      // stay visible until the server catches up. Needle 235 added
      // this invariant after the inline status line depended on the
      // optimistic delivery_message that the poll would otherwise
      // overwrite before the user had a chance to read it.
      const serverAll = [...(data.nudges || []), ...(data.session_nudges || [])];
      setNudgeHistory((prev) => {
        const existing = prev[agentName] || [];
        const all = [...serverAll, ...existing];
        const seen = new Set<string>();
        const unique = all.filter((n) => {
          const key = `${n.timestamp}-${n.message}`;
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        });
        unique.sort((a, b) => a.timestamp.localeCompare(b.timestamp));
        return { ...prev, [agentName]: unique };
      });

      // Merge file-based and session replies the same way. Needle 235
      // added this second channel so agent responses surface inline
      // without the user having to click View Transcript.
      const serverReplies = [...(data.replies || []), ...(data.session_replies || [])];
      setNudgeReplies((prev) => {
        const existing = prev[agentName] || [];
        const all = [...serverReplies, ...existing];
        const seen = new Set<string>();
        const unique = all.filter((r) => {
          const key = `${r.timestamp}-${r.message}`;
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        });
        unique.sort((a, b) => a.timestamp.localeCompare(b.timestamp));
        return { ...prev, [agentName]: unique };
      });

      // Update the per-agent "since" marker to the newest timestamp in
      // the merged response. The next long-poll iteration uses this as
      // its ?since= so only strictly-newer messages wake it.
      const allStamps: string[] = [];
      for (const n of data.nudges || []) allStamps.push(n.timestamp);
      for (const n of data.session_nudges || []) allStamps.push(n.timestamp);
      for (const r of data.replies || []) allStamps.push(r.timestamp);
      for (const r of data.session_replies || []) allStamps.push(r.timestamp);
      if (allStamps.length > 0) {
        const latest = allStamps.reduce((a, b) => (a > b ? a : b));
        const prev = nudgeSinceRef.current[agentName];
        if (!prev || latest > prev) {
          nudgeSinceRef.current[agentName] = latest;
        }
      }
    } catch {
      // keep existing
    }
  };

  const handleNudge = async (agentName: string, explicitMessage?: string) => {
    // AgentChatThread manages its own input state and passes the typed
    // message directly, so when explicitMessage is provided we use it and
    // skip reading from nudgeInputs. The older call sites that still rely
    // on nudgeInputs continue to work unchanged.
    const rawMessage = explicitMessage ?? nudgeInputs[agentName] ?? "";
    const message = rawMessage.trim();
    if (!message) return;

    // Clear any previous error line for this agent so the user gets a
    // fresh slate on every send attempt.
    setNudgeErrors((prev) => {
      if (!prev[agentName]) return prev;
      const next = { ...prev };
      delete next[agentName];
      return next;
    });
    setNudgeSending((prev) => ({ ...prev, [agentName]: true }));

    // Belt and suspenders: even if one of the state updates below
    // throws (e.g. a setter closed over a stale scope, or an exception
    // inside a functional updater), the finally block guarantees the
    // sending flag is cleared. This is the regression guard for needle
    // 237 where the Send button got stuck on "Sending..." because the
    // previous implementation relied solely on a silent catch to unwind
    // and swallowed every clue about why. Do not remove this block.
    try {
      const resp = await api.post<NudgeResponse>(`/agents/${agentName}/nudge`, { message });
      // Clear the sending flag FIRST, before any other state update
      // that could theoretically throw. This makes the button
      // responsive again the instant the server replies, even if the
      // optimistic history merge below hits a bug.
      setNudgeSending((prev) => {
        if (!prev[agentName]) return prev;
        const next = { ...prev };
        delete next[agentName];
        return next;
      });
      // Add to local history immediately.
      setNudgeHistory((prev) => ({
        ...prev,
        [agentName]: [...(prev[agentName] || []), resp.nudge],
      }));
      setNudgeInputs((prev) => ({ ...prev, [agentName]: "" }));
      // Pull the latest nudges and replies right away so any
      // reply already on disk surfaces without waiting a poll cycle.
      // The merge logic in fetchNudges protects the optimistic
      // record we just added. We do not await it so a slow follow-up
      // fetch cannot wedge the Send button.
      void fetchNudges(agentName);
    } catch (err) {
      // Never silent: users must always see what went wrong. Per
      // feedback_chat_response_silent.md: chat and chat-adjacent flows
      // must surface an error, never render blank.
      const errorMessage =
        err instanceof ApiTimeoutError
          ? "The server did not respond in time. Your message was not sent. Please try again."
          : err instanceof ApiError
            ? `Could not send message. ${err.message}`
            : "Could not send message. Check your connection and try again.";
      setNudgeErrors((prev) => ({ ...prev, [agentName]: errorMessage }));
    } finally {
      // Final clear. If the try block already cleared the flag this
      // is a no-op for the agent's key. If anything threw before the
      // early clear, this is the safety net that guarantees the
      // button returns to "Send".
      setNudgeSending((prev) => {
        if (!prev[agentName]) return prev;
        const next = { ...prev };
        delete next[agentName];
        return next;
      });
    }
  };

  // Fetch session enrichment and conflict alerts from coordination endpoint
  const fetchSessionEnrichment = useCallback(async () => {
    try {
      const data = await api.get<{
        sessions: Array<{ name: string; label?: string; activity?: string; recent_files?: string[]; stuck?: boolean }>;
        conflicts?: ConflictEntry[];
        events?: CoordinationEventEntry[];
      }>("/sessions/coordination");
      const map: Record<string, { label?: string; activity?: string; recent_files?: string[]; stuck?: boolean }> = {};
      for (const s of data.sessions || []) {
        map[s.name] = { label: s.label, activity: s.activity, recent_files: s.recent_files, stuck: s.stuck };
      }
      setSessionEnrichmentMap(map);
      setCoordinationConflicts(data.conflicts || []);
      setCoordinationEvents(data.events || []);
    } catch {
      // Optional enrichment; ignore errors
    }
  }, []);

  // Fetch today's cross-session digest (→2455)
  const fetchTodayDigest = useCallback(async () => {
    try {
      const data = await api.get<DigestData>("/sessions/digest");
      setTodayDigest(data);
    } catch {
      // Optional; ignore errors
    }
  }, []);

  // Phone pull-to-refresh: running agents stay live over the socket, so reload the rest.
  usePageRefresh(() =>
    Promise.all([fetchWorkflowRuns({ force: true }), fetchSessionEnrichment(), fetchTodayDigest()]),
  );

  // Release a coordination lock (needle 338)
  const handleReleaseLock = async (lockName: string) => {
    setReleasingLock((prev) => ({ ...prev, [lockName]: true }));
    try {
      await api.delete(`/agents/locks/${encodeURIComponent(lockName)}`);
      // Optimistic remove; WS delta will confirm when it arrives
      setLocks(useLocksStore.getState().locks.filter((l) => l.name !== lockName));
    } catch {
      // show nothing, the lock may already be released
    } finally {
      setReleasingLock((prev) => {
        const next = { ...prev };
        delete next[lockName];
        return next;
      });
    }
  };

  // Fetch context pressure for a running agent (needle 337)
  const fetchContextPressure = useCallback(async (agentName: string) => {
    try {
      const data = await api.get<{ available: boolean; pressure_pct?: number }>(
        `/agents/${encodeURIComponent(agentName)}/context-pressure`
      );
      setContextPressure((prev) => ({ ...prev, [agentName]: data }));
    } catch {
      // Service unavailable, do not show anything
    }
  }, []);

  // Send a correction to a running agent (needle 333)
  const handleCorrection = async (agentName: string, message: string) => {
    if (!message.trim()) return;
    setNudgeSending((prev) => ({ ...prev, [agentName]: true }));
    try {
      const resp = await api.post<{ nudge: NudgeRecord }>(`/agents/${agentName}/correct`, { message });
      setNudgeSending((prev) => {
        const next = { ...prev };
        delete next[agentName];
        return next;
      });
      setNudgeHistory((prev) => ({
        ...prev,
        [agentName]: [...(prev[agentName] || []), resp.nudge],
      }));
      void fetchNudges(agentName);
    } catch (err) {
      const errorMessage =
        err instanceof ApiTimeoutError
          ? "The server did not respond in time. Correction was not sent."
          : err instanceof ApiError
            ? `Could not send correction. ${err.message}`
            : "Could not send correction. Check your connection and try again.";
      setNudgeErrors((prev) => ({ ...prev, [agentName]: errorMessage }));
    } finally {
      setNudgeSending((prev) => {
        const next = { ...prev };
        delete next[agentName];
        return next;
      });
    }
  };

  const demoMode = useDemoMode();
  const prevDemoModeRef = useRef(demoMode);
  useEffect(() => {
    if (prevDemoModeRef.current === demoMode) return;
    prevDemoModeRef.current = demoMode;
    setAllAgents(readAgentsCache().filter((a) => a.name !== 'daemon'));
    void fetchAgents({ force: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demoMode]);

  useEffect(() => {
    const handleSessionSwitch = () => {
      setAllAgents([]);
      void fetchAgents({ force: true });
    };
    window.addEventListener("youros-session-switch", handleSessionSwitch);
    return () => window.removeEventListener("youros-session-switch", handleSessionSwitch);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    fetchAgents({ force: true });
    fetchTemplates();
    fetchPersonaTemplates();
    fetchUserTemplates();
    void fetchRemoteAccessSession();
    void fetchWorkflowRuns({ force: true });

    // Safety-net poll: the WS fast path (useEffect below) handles live
    // updates; this catches dropped connections and backend-initiated
    // changes that the WS feed misses.
    const interval = setInterval(fetchAgents, 30000);
    const workflowInterval = setInterval(fetchWorkflowRuns, 30000);
    return () => {
      clearInterval(interval);
      clearInterval(workflowInterval);
    };
  }, []);

  // When the live event feed transitions from disconnected to connected after
  // a failed /agents poll, refresh immediately so Reconnecting... clears right away.
  const prevFeedConnectedRef = useRef(feedConnected);
  useEffect(() => {
    const wasConnected = prevFeedConnectedRef.current;
    prevFeedConnectedRef.current = feedConnected;
    if (!wasConnected && feedConnected && connectionStatus === "Disconnected") {
      void fetchAgents();
    }
  }, [feedConnected, connectionStatus]);


  // Clean up stale customAgentTemplates entries. Older onboarding builds
  // stuffed persona marketplace templates into this list, which made the
  // Templates page render them twice (once here with a "custom" badge,
  // once again from /agents/persona-templates). After the backend has
  // finished loading, drop any localStorage entry whose name matches a
  // backend-owned template so "custom" only ever means user-created.
  useEffect(() => {
    if (customTemplates.length === 0) return;
    const backendNames = new Set<string>();
    for (const t of templates) backendNames.add(toTitleCase(t.name).toLowerCase().trim());
    for (const t of pmTemplates) backendNames.add(t.name.toLowerCase().trim());
    for (const t of userTemplates) backendNames.add(t.name.toLowerCase().trim());
    if (backendNames.size === 0) return; // nothing loaded yet, keep cache
    const cleaned = customTemplates.filter(
      (ct) => !backendNames.has(ct.name.toLowerCase().trim())
    );
    if (cleaned.length !== customTemplates.length) {
      setCustomTemplates(cleaned);
    }
  }, [templates, pmTemplates, userTemplates, customTemplates, setCustomTemplates]);

  // Fetch rolling duration stats for the "~Nm left" pill. The backend
  // caches the computation for 60s, so refreshing every 5 minutes is
  // plenty while still picking up new samples as agents complete.
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const data = await api.get<{
          median_seconds: number;
          p75_seconds: number;
          sample_count: number;
          window_days: number;
        }>("/agents/duration-stats");
        if (!cancelled) setDurationStats(data);
      } catch {
        // Leave the previous value in place so we do not flicker back
        // to "calculating" during a transient network blip.
      }
    };
    load();
    const interval = setInterval(() => {
      if (!document.hidden) load();
    }, 5 * 60 * 1000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, []);

  // Real-time fast path: useGrantsFeed in App.tsx keeps useGrantsStore live via
  // WS with HTTP fallback, so mirror wsGrants into local grants state.
  useEffect(() => {
    setGrants(wsGrants);
  }, [wsGrants]);

  // Poll session enrichment every 5s on Active tab while visible
  useEffect(() => {
    if (activeTab === "Active") {
      fetchSessionEnrichment();
      const interval = setInterval(() => {
        if (!document.hidden) fetchSessionEnrichment();
      }, 5000);
      return () => clearInterval(interval);
    }
  }, [activeTab, fetchSessionEnrichment]);

  // Poll today's digest every 30s on Active tab while visible (TTL-cached on backend)
  useEffect(() => {
    if (activeTab === "Active") {
      fetchTodayDigest();
      const interval = setInterval(() => {
        if (!document.hidden) fetchTodayDigest();
      }, 30000);
      return () => clearInterval(interval);
    }
  }, [activeTab, fetchTodayDigest]);

  // Stable sorted key of currently running agent names so context-pressure
  // polling does not tear down and refire on unrelated allAgents object changes.
  const runningPressureKey = useMemo(() => activeRows.map(a => a.name).sort().join('\0'), [activeRows])

  useEffect(() => {
    if (activeTab !== "Active" || !runningPressureKey.includes('\0')) return
    void fetchTeams()
    const timer = setInterval(() => {
      if (!document.hidden) void fetchTeams()
    }, 30_000)
    return () => clearInterval(timer)
  }, [activeTab, runningPressureKey, fetchTeams])

  // Fetch context pressure for running agents (needle 337)
  useEffect(() => {
    if (activeTab !== "Active" || !runningPressureKey) return;
    const names = runningPressureKey.split('\0');
    const poll = () => {
      for (const name of names) {
        fetchContextPressure(name);
      }
    };
    poll();
    const interval = setInterval(() => {
      if (!document.hidden) poll();
    }, 30000); // Check every 30 seconds
    return () => clearInterval(interval);
  }, [activeTab, runningPressureKey, fetchContextPressure]);

  // Fetch roadmap content for completed roadmap agents so RoadmapCards renders
  useEffect(() => {
    if (activeTab !== "Recent") return;
    allAgents
      .filter((a) => a.status === 'completed' && isRoadmapAgent(a))
      .forEach((a) => fetchRoadmapForAgent(a.name));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, allAgents]);

  // Load MCP servers when Templates tab is active
  useEffect(() => {
    if (activeTab === "Templates") {
      api.get<{ mcp_servers?: MCPServer[] }>('/settings')
        .then((data) => setMcpServers(data.mcp_servers ?? []))
        .catch(() => {});
      api.get<{ ostk_servers?: OstkMCPServer[] }>('/settings/mcp-servers')
        .then((data) => setOstkMcpServers(data.ostk_servers ?? []))
        .catch(() => {});
    }
  }, [activeTab]);

  // Close MCP help popover on Escape
  useEffect(() => {
    if (!mcpHelpOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMcpHelpOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [mcpHelpOpen]);

  // Close browse modal on Escape
  useEffect(() => {
    if (!showBrowse) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setShowBrowse(false);
        setBrowseSearch('');
        setExpandedEntry(null);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [showBrowse]);

  const saveMcpServers = (servers: MCPServer[]) => {
    const previous = mcpServers;
    setMcpServers(servers);
    setMcpSaveError(null);
    api.patch('/settings', { mcp_servers: servers }).catch(() => {
      setMcpServers(previous);
      setMcpSaveError('Could not save your tool server changes. Please try again.');
    });
  };

  const handleAddMcpServer = () => {
    const name = newMcpName.trim();
    const url = newMcpUrl.trim();
    if (!name || !url) return;
    const server: MCPServer = { name, url, auth_token: newMcpToken.trim() || undefined, enabled: true };
    saveMcpServers([...mcpServers, server]);
    setNewMcpName(''); setNewMcpUrl(''); setNewMcpToken('');
  };

  const handleRemoveMcpServer = (index: number) => saveMcpServers(mcpServers.filter((_, i) => i !== index));

  const handleToggleMcpServer = (index: number) =>
    saveMcpServers(mcpServers.map((s, i) => i === index ? { ...s, enabled: !s.enabled } : s));

  const handleSelectDirectoryServer = (entry: MCPDirectoryEntry) => {
    setNewMcpName(entry.name);
    setShowBrowse(false);
    setBrowseSearch('');
    setExpandedEntry(null);
  };

  const isServerAdded = (entryName: string) =>
    mcpServers.some((s) => s.name.toLowerCase() === entryName.toLowerCase());

  const filteredDirectory = MCP_DIRECTORY.filter((entry) => {
    const q = browseSearch.toLowerCase();
    return entry.name.toLowerCase().includes(q) || entry.description.toLowerCase().includes(q);
  });

  // Listen for the dashboard "Spawn Agent" quick launch so the form
  // opens the moment the user lands on this page.
  useEffect(() => {
    const handler = () => {
      setActiveTabWithRef("Active");
      setShowNewForm(true);
    };
    window.addEventListener('myos-quick-spawn-agent', handler);
    return () => window.removeEventListener('myos-quick-spawn-agent', handler);
  }, []);

  // When ANY surface in the app spawns an agent (template card, chat
  // tool call, dashboard quick-spawn, sidebar shortcut), the api
  // wrapper bumps the agents bus. Subscribe here so the Active list
  // refreshes within milliseconds instead of waiting up to 2 seconds
  // for the next poll. Without this, "spawn roadmap" from chat would
  // not show the new row until the poll caught up. Also covers the
  // case where the user switches away from the Agents tab and a chat-driven
  // spawn happens in the background.
  useEffect(() => {
    const unsubscribe = onAgentsChange(() => {
      fetchAgents();
      setReviewRefreshKey((k) => k + 1);
    });
    return () => unsubscribe();
  }, []);

  // Refresh agent rows and mounted review panels immediately when an
  // agent.review_* SSE event arrives on the consolidated event stream.
  useEffect(() => {
    if (isDemoMode() || isNativeIos() || typeof EventSource === "undefined") return;
    let es: EventSource | null = null;

    const closeStream = () => {
      if (es !== null) {
        es.close();
        es = null;
      }
    };

    const openStream = () => {
      if (es !== null) return;
      const next = new EventSource("/api/events");
      es = next;
      next.onmessage = (event) => {
        try {
          const frame = JSON.parse(event.data) as { type?: string };
          if (typeof frame.type === "string" && frame.type.startsWith("agent.review_")) {
            fetchAgents();
            setReviewRefreshKey((k) => k + 1);
          }
        } catch {
          // Ignore keepalives and non-JSON frames.
        }
      };
    };

    const onPageHide = () => closeStream();
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) openStream();
    };

    openStream();
    window.addEventListener("pagehide", onPageHide);
    window.addEventListener("pageshow", onPageShow);

    return () => {
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onPageShow);
      closeStream();
    };
  }, []);

  const [spawnError, setSpawnError] = useState<string | null>(null);
  const handleSpawn = async (name: string, prompt?: string, model?: string, budget?: number, tokenLimit?: number | null, template?: string, isolation?: string) => {
    if (!name.trim()) return;
    setSpawnError(null);
    const cleanName = name.trim();
    const cleanModel = model || "sonnet";
    // Optimistic insert: the row appears the moment the user clicks,
    // before the spawn POST returns. The next fetchAgents call
    // reconciles by replacing the placeholder with the server row
    // (matched by name). This keeps the Active tab visually instant
    // even when the spawn POST takes 100-300ms and the next poll tick
    // is 2 seconds away.
    const placeholder: AgentInfo = {
      name: cleanName,
      status: "spawned",
      source: "ui",
      model: cleanModel,
      budget: String(budget ?? 2.0),
      spawned_at: new Date().toISOString(),
      transcript_bytes: 0,
      transcript_lines: 0,
    };
    // Make sure the placeholder is not blocked by a stale dismissal.
    clearDismissed(cleanName);
    setAllAgents((prev) => {
      // If a row with this name is already in the list (rare race),
      // do not insert a duplicate.
      if (prev.some((a) => a.name === cleanName)) return prev;
      return [placeholder, ...prev];
    });
    // Switch to the Active tab so the user sees the new row immediately
    // even if they clicked from the Templates tab.
    setActiveTabWithRef("Active");
    try {
      const spawnPayload: Record<string, unknown> = {
        name: cleanName,
        prompt: prompt || `You are a ${cleanName} agent. Do your job well.`,
        model: cleanModel,
        budget: budget ?? 2.0,
        // Every spawn initiated from the Agents UI (template Run button,
        // manual form, retry) carries source="ui". Without this the
        // backend falls back to "api", which still shows up in the Recent
        // tab, but "ui" is more precise and lets the filter keep the
        // row visible even if list_agents logic changes in the future.
        source: "ui",
      };
      if (tokenLimit && tokenLimit > 0) {
        spawnPayload.token_limit = tokenLimit;
      }
      if (template) {
        spawnPayload.template = template;
      }
      if (isolation) {
        spawnPayload.isolation = isolation;
        if (isolation === "none") spawnPayload.follow_on = true;
      }
      const spawned = await api.post<{name?: string}>("/agents/spawn", spawnPayload);
      // The server can rename a worker if a previous worktree still exists.
      const workerName = spawned?.name || cleanName;
      clearDismissed(workerName);
      const store = useRunningAgentsStore.getState();
      if (!store.agents.some(a => a.name === workerName)) {
        store.setSnapshot(store.agents.length + 1, [
          ...store.agents,
          { name: workerName, status: "spawned" },
        ]);
      }
      setShowNewForm(false);
      setNewAgentName("");
      setEditorOpen(false);
      await fetchAgents();
    } catch (err) {
      // Spawn failed: drop the placeholder and say why, instead of the agent
      // just vanishing from the list.
      setAllAgents((prev) => prev.filter((a) => a.name !== cleanName));
      setSpawnError(err instanceof ApiError ? err.message : "The agent could not start. Please try again.");
    }
  };

  const [killingAgents, setKillingAgents] = useState<Record<string, boolean>>({});
  const [cancelAllPending, setCancelAllPending] = useState(false);

  const handleCancelAll = async () => {
    const eligible = activeRows
    if (eligible.length === 0) return;
    const confirmed = await confirm({
      title: `Cancel all ${eligible.length} running agent${eligible.length === 1 ? "" : "s"}?`,
      message: "This applies to all eligible background agents. Protected and newly started agents may keep running. This cannot be undone.",
      confirmLabel: `Cancel all`,
      danger: true,
    });
    if (!confirmed) return;
    setCancelAllPending(true);
    try {
      const data = await api.post<{ cancelled: number; names: string[] }>("/agents/cancel-all", {});
      const count = data.cancelled ?? 0;
      // cancel-all is a user-initiated one-shot, not a real agent. Use a
      // unique synthetic name per click so the store's dedupe Set never
      // blocks a repeat Cancel-All.
      addNotification(
        { name: `cancel-all-${Date.now()}` },
        "running",
        count > 0
          ? `Cancelled ${count} agent${count === 1 ? "" : "s"}`
          : "No agents were eligible for bulk cancellation"
      );
      // Remove cancelled agents from the local list immediately.
      if (data.names && data.names.length > 0) {
        const cancelledSet = new Set(data.names);
        cancelledSet.forEach((n) => addDismissed(n));
        setAllAgents((prev) => prev.filter((a) => !cancelledSet.has(a.name)));
      }
      // Refresh the full agent list so the UI reflects the updated statuses.
      await fetchAgents();
    } catch {
      addNotification(
        { name: `cancel-all-${Date.now()}` },
        "running",
        "Could not cancel agents. Try again."
      );
    } finally {
      setCancelAllPending(false);
    }
  };

  const [cancelError, setCancelError] = useState("")
  const handleKill = async (name: string) => {
    setKillingAgents((prev) => ({ ...prev, [name]: true }));
    setCancelError("")
    try {
      try {
        await api.post(`/agents/${name}/cancel`, { reason: "user cancelled" });
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 404) throw error
        await api.post(`/agents/${name}/kill`);
      }
      addDismissed(name);
      setAllAgents((prev) => prev.filter((a) => a.name !== name));
    } catch {
      setCancelError(`Could not cancel ${name}. Check its status and try again.`)
    } finally {
      setKillingAgents((prev) => ({ ...prev, [name]: false }));
    }
  };

  const handleRecover = async (name: string) => {
    setRecoveringAgents((prev) => ({ ...prev, [name]: true }));
    try {
      await api.post(`/agents/${name}/recover`);
      clearDismissed(name);
      await fetchAgents();
    } catch {
      // Recovery may fail if cap is reached
    } finally {
      setRecoveringAgents((prev) => ({ ...prev, [name]: false }));
    }
  };



  // One list: the person's own templates, then the agents yourOS comes with.
  // The first one with a name wins, so nothing shows twice.
  const templateKey = (name: string) => name.toLowerCase().trim();
  const allTemplates: TemplateListItem[] = [];
  const addTemplates = (items: TemplateListItem[]) => {
    const seen = new Set(allTemplates.map((t) => templateKey(t.name)));
    for (const item of items) {
      if (seen.has(templateKey(item.name))) continue;
      seen.add(templateKey(item.name));
      allTemplates.push(item);
    }
  };
  // Templates the person made come first, so their own version of a name wins.
  addTemplates(customTemplates.filter((tpl) => tpl.source !== "marketplace").map((tpl) => ({
    name: tpl.name,
    description: tpl.description,
    icon: tpl.icon,
    source: "custom",
    group: "yours",
    testId: `template-card-${tpl.name}`,
    onUse: () => openCustomTemplate(tpl),
    onDelete: () => deleteCustomTemplate(tpl.name),
  })));
  addTemplates(userTemplates.map((tpl) => ({
    name: tpl.name,
    description: tpl.description,
    icon: tpl.icon,
    source: "custom",
    group: "yours",
    testId: `user-template-card-${tpl.id}`,
    onUse: () => handleUsePmTemplate(tpl),
    onDelete: () => handleDeletePmTemplate(tpl.id),
  })));
  const listed = pmTemplates.filter((tpl) => tpl.listed !== false);
  addTemplates((listed.length > 0 ? listed : lineupTemplates()).map((tpl) => ({
    name: tpl.name,
    description: tpl.description,
    icon: tpl.icon,
    source: tpl.source ?? "builtin",
    group: tpl.group ?? "other",
    testId: `pm-template-card-${tpl.id}`,
    onUse: () => handleUsePmTemplate(tpl),
  })));
  const favoriteNames = savedFavorites ?? [];
  const favoriteKeys = new Set(favoriteNames.map(templateKey));
  const toggleFavorite = (name: string) => {
    const key = templateKey(name);
    setFavorites(favoriteKeys.has(key)
      ? favoriteNames.filter((n) => templateKey(n) !== key)
      : [...favoriteNames, name]);
  };
    const templateGroups = [
    { id: "favorites", heading: "Favorites" },
    { id: "yours", heading: "Yours" },
    ...AGENT_GROUPS,
    { id: "other", heading: "More" },
  ].map((group) => ({
    ...group,
    items: allTemplates.filter((t) => (favoriteKeys.has(templateKey(t.name)) ? "favorites" : t.group) === group.id),
  })).filter((group) => group.items.length > 0);

  return (
    <>
      <PageShell title="Agents">
        <div data-tour="agents">
          <PageHeader
            title="Agents"
            badge={
              isReconnecting ? (
                <span
                  data-testid="agents-reconnecting-indicator"
                  role="status"
                  className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-0.5 text-xs font-medium text-amber-600 dark:text-amber-300"
                >
                  <span className="h-1.5 w-1.5 rounded-full bg-amber-500 dark:bg-[#FBBF24] motion-safe:animate-pulse motion-reduce:animate-none" aria-hidden="true" />
                  Reconnecting...
                </span>
              ) : undefined
            }
            primaryAction={
              !remoteSession.isRemote || remoteSession.permission === "control" ? (
                <Button
                  variant="primary"
                  size="md"
                  icon="add"
                  onClick={() => setShowNewForm(!showNewForm)}
                  data-testid="spawn-agent-btn"
                >
                  New Agent
                </Button>
              ) : undefined
            }
          />

          {spawnError && (
            <div className="mb-4" data-testid="agent-start-error">
              <ErrorBanner message={spawnError} action={{ label: "Dismiss", onClick: () => setSpawnError(null) }} />
            </div>
          )}

          <PageExplainer
            testId="agents-page-subtitle"
            description="Give one a job and carry on. It goes and gets what it needs, works in the background, and shows you the result here."
            chatHint="Add them here or tell an AI to in chat."
            className="mb-2.5 sm:mb-4"
          />

          <FilterTabs
            variant="underline"
            activeId={activeTab}
            onChange={(id) => {
              const next = new URLSearchParams(searchParams)
              next.set("tab", id.toLowerCase())
              setSearchParams(next)
            }}
            items={tabs.map((tab) => ({
              id: tab,
              label: tab,
              testId: `tab-${tab.toLowerCase()}`,
            }))}
            className="mb-3 sm:mb-5"
          />

          {agentFilterParam && (activeTab === "Active" || activeTab === "Recent") && (
            <div
              data-testid="agents-query-filter-banner"
              className="mb-4 flex items-center justify-between gap-2 rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2 text-xs text-slate-700 dark:text-slate-200"
            >
              <span>
                Showing agents matching <span className="font-mono font-semibold">{agentFilterParam}</span>
              </span>
              <button
                type="button"
                onClick={clearAgentFilter}
                data-testid="clear-agent-filter"
                className="text-blue-600 dark:text-blue-400 hover:underline font-medium"
              >
                Show all
              </button>
            </div>
          )}

        {/* New Agent Form */}
        {showNewForm && (
          <div className="bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-4 mb-6">
            <div className="flex gap-3 items-center mb-3">
              <input
                type="text"
                placeholder="Agent name (e.g. research-agent)"
                value={newAgentName}
                onChange={(e) => setNewAgentName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleSpawn(newAgentName, newAgentPrompt || undefined, undefined, undefined, newAgentTokenLimit ? parseInt(newAgentTokenLimit, 10) : null);
                }}
                className="flex-1 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-4 py-2 text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500"
              />
              <button
                onClick={() => handleSpawn(newAgentName, newAgentPrompt || undefined, undefined, undefined, newAgentTokenLimit ? parseInt(newAgentTokenLimit, 10) : null)}
                className="bg-blue-500 hover:bg-blue-600 text-white rounded-lg px-4 py-2 transition-colors"
              >
                Spawn
              </button>
              <button
                onClick={() => {
                  setShowNewForm(false);
                  setNewAgentName("");
                  setNewAgentPrompt("");
                  setNewAgentTokenLimit("");
                }}
                aria-label="Close new agent form"
                className="text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
              >
                <Icon name="close" size={20} />
              </button>
            </div>
            {/* Prompt field with placeholder highlighting */}
            <div className="relative">
              <textarea
                value={newAgentPrompt}
                onChange={(e) => setNewAgentPrompt(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); handleSpawn(newAgentName, newAgentPrompt || undefined, undefined, undefined, newAgentTokenLimit ? parseInt(newAgentTokenLimit, 10) : null); } }}
                rows={3}
                placeholder="What should this agent do? (Enter to spawn, Shift+Enter for newline)"
                className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-4 py-2 text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 text-sm resize-none"
              />
              {newAgentPrompt && /\[.+?\]/.test(newAgentPrompt) && (
                <p className="text-xs text-amber-600 dark:text-amber-400 mt-1">
                  Replace the <span className="font-mono">[placeholders]</span> above with your specific details before spawning.
                </p>
              )}
            </div>
            {/* Token budget limit */}
            <div className="flex items-center gap-3 mt-3">
              <label className="text-sm text-slate-600 dark:text-slate-400 whitespace-nowrap">Usage limit</label>
              <input
                type="number"
                min={0}
                step={10000}
                value={newAgentTokenLimit}
                onChange={(e) => setNewAgentTokenLimit(e.target.value)}
                placeholder="No limit"
                className="w-40 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-slate-900 dark:text-white text-sm placeholder-slate-500 focus:outline-none focus:border-blue-500"
              />
              <span className="text-xs text-slate-500">Leave empty for unlimited</span>
            </div>
          </div>
        )}


        <ActiveWorkflowRunsStrip
          runs={workflowRuns}
          isRemote={remoteSession.isRemote}
          remotePermission={remoteSession.permission}
          hostCopy={hostCopy}
          busyMap={workflowRunBusy}
          notices={workflowRunNotices}
          raiseDrafts={raiseDrafts}
          onOpenRaiseSummary={handleOpenRaiseSummary}
          onChangeRaiseField={handleChangeRaiseField}
          onCancelRaiseSummary={handleCancelRaiseSummary}
          onConfirmRaiseSummary={(run, draft) => void handleConfirmRaiseSummary(run, draft)}
          onPause={(runId) => void handlePauseWorkflowRun(runId)}
          onResume={(runId) => void handleResumeWorkflowRun(runId)}
          onStop={(runId) => void handleStopWorkflowRun(runId)}
          onApproveLimitRaise={(run) => void handleApprovePendingLimitRaise(run)}
          onApproveStage={(runId, stageId, stageName) =>
            void handleApproveWorkflowStage(runId, stageId, stageName)
          }
          onApproveFinal={(runId) => void handleApproveFinalResult(runId)}
        />

        {/* Tab content */}
        {activeTab === "Active" && (() => {
          const activeAgentNames = new Set(activeRows.map((a) => a.name));
          const terminalAgentNames = new Set(
            allAgents.filter((a) => isTerminalAgentStatus(a.status)).map((a) => a.name),
          );
          const activeLocks: LockSnapshot[] = [];
          const staleLocks: LockSnapshot[] = [];
          for (const lock of locks) {
            if (isLockStale(lock, activeAgentNames, terminalAgentNames)) {
              staleLocks.push(lock);
            } else {
              activeLocks.push(lock);
            }
          }

          const renderReservationCard = (lock: LockSnapshot, stale: boolean) => {
            const owner = (lock.holder || "").trim();
            const isTerminal = isTerminalSessionHolder(owner);
            const hasClickableOwner = Boolean(owner && owner !== "unknown" && !isTerminal);
            const title = formatLockTitle(lock.name);
            const detailsOpen = Boolean(expandedLockDetails[lock.name]);
            const subtitle = isTerminal
              ? "Reserved by a terminal session"
              : !owner || owner === "unknown"
                ? "Reserved by an unknown session"
                : null;

            return (
              <div
                key={lock.name}
                data-testid={stale ? `stale-lock-item-${lock.name}` : `active-lock-item-${lock.name}`}
                className={`rounded-lg border px-3 py-2.5 transition-colors ${
                  stale
                    ? "bg-slate-50/80 dark:bg-slate-900/50 border-slate-200 dark:border-slate-800"
                    : "bg-slate-50/80 dark:bg-slate-800/60 border-amber-500/30"
                }`}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <Icon
                        name="lock"
                        className={stale ? "text-slate-400 dark:text-slate-500" : "text-amber-600 dark:text-[#FBBF24]"}
                        size={14}
                      />
                      <span className="text-sm font-medium text-slate-900 dark:text-white truncate">
                        {title}
                      </span>
                    </div>
                    <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-400">
                      {subtitle ? (
                        subtitle
                      ) : hasClickableOwner ? (
                        <>
                          Reserved by{" "}
                          <button
                            type="button"
                            data-testid={`lock-owner-link-${owner}`}
                            onClick={() => navigate(`/agents?q=${encodeURIComponent(owner)}`)}
                            className="text-blue-600 dark:text-blue-400 hover:underline font-medium"
                          >
                            {owner}
                          </button>
                        </>
                      ) : (
                        `Reserved by ${owner}`
                      )}
                    </p>
                  </div>
                  <button
                    type="button"
                    aria-expanded={detailsOpen}
                    data-testid={`lock-details-toggle-${lock.name}`}
                    onClick={() =>
                      setExpandedLockDetails((prev) => ({
                        ...prev,
                        [lock.name]: !prev[lock.name],
                      }))
                    }
                    className="shrink-0 text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
                  >
                    {detailsOpen ? "Hide details" : "View details"}
                  </button>
                </div>

                {detailsOpen && (
                  <div
                    data-testid={`lock-details-panel-${lock.name}`}
                    className="mt-2 pt-2 border-t border-slate-200/80 dark:border-slate-700/70 flex flex-wrap items-center justify-between gap-2 text-xs"
                  >
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-slate-600 dark:text-slate-400">
                      {title !== lock.name && (
                        <span>
                          Item: <span className="font-mono text-slate-700 dark:text-slate-300">{lock.name}</span>
                        </span>
                      )}
                      {owner && (
                        <span>
                          Session: <span className="font-mono text-slate-700 dark:text-slate-300">{owner}</span>
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => handleReleaseLock(lock.name)}
                      disabled={releasingLock[lock.name]}
                      data-testid={`lock-release-${lock.name}`}
                      className="text-xs font-medium text-red-600 dark:text-[#F87171] hover:underline transition-colors disabled:opacity-50"
                      title="Unstick this"
                    >
                      {releasingLock[lock.name] ? "..." : "Release"}
                    </button>
                  </div>
                )}
              </div>
            );
          };

          const rawVisibleAgents = activeRows;
          const visibleAgents = agentFilterParam
            ? rawVisibleAgents.filter((a) =>
                a.name.toLowerCase().includes(agentFilterParam.toLowerCase()),
              )
            : rawVisibleAgents;
          const hasRunningAgents = visibleAgents.length > 0;

          return (
          <>
            {/* Coordination Locks: only genuinely active reservations appear here */}
            {activeLocks.length > 0 && (
              <div data-testid="locks-column" className="mb-4 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-4">
                <div className="flex items-center gap-2 mb-1">
                  <Icon name="lock" className="text-amber-600 dark:text-[#FBBF24]" size={18} />
                  <span className="text-sm font-semibold text-slate-900 dark:text-white">Agents working on shared items</span>
                  <span className="text-xs text-slate-500">({activeLocks.length})</span>
                </div>
                <p
                  data-testid="locks-coordination-note"
                  className="text-xs text-slate-500 dark:text-slate-400 mb-3"
                >
                  File locks are coordination claims between agents, not OS filesystem sandboxing.
                </p>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {activeLocks.map((lock) => renderReservationCard(lock, false))}
                </div>
              </div>
            )}

            <ConflictsStrip conflicts={coordinationConflicts} />
            <TodayDigestPanel digest={todayDigest} />

            {/* Active Sessions */}
            {(hasRunningAgents || agentFilterParam || !agentsLoaded) && (
              <>
                <h2 className="mb-4 text-lg font-semibold text-slate-900 dark:text-white">
                  Active Sessions
                </h2>
                <div className="mb-3 flex items-center justify-between gap-4">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-white">Background agents</h3>
                  {!agentFilterParam && activeRows.length > 0 && (
                    <button
                      data-testid="cancel-all-agents-btn"
                      onClick={handleCancelAll}
                      disabled={cancelAllPending}
                      className="shrink-0 flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed bg-red-500/10 dark:bg-red-900/30 border border-red-500/30 dark:border-red-700/50 text-red-600 dark:text-[#F87171] hover:bg-red-500/20 dark:hover:bg-red-900/50 hover:text-red-700 dark:hover:text-red-300"
                      title={`Cancel all ${activeRows.length} running agent${activeRows.length === 1 ? "" : "s"}`}
                    >
                      <Icon name="cancel" size={14} />
                      {cancelAllPending ? "Cancelling..." : `Cancel all (${activeRows.length})`}
                    </button>
                  )}
                </div>
              </>
            )}
            {cancelError && <p className="mb-3 text-sm text-red-600 dark:text-[#F87171]" role="alert">{cancelError}</p>}
            {!agentsLoaded ? (
              <div
                data-testid="active-agents-loading"
                className="bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl mb-8"
              >
                <LoadingState variant="spinner" message="Loading..." />
              </div>
            ) : (() => {
              if (agentFilterParam && !visibleAgents.length) {
                return <EmptyState icon="search_off" title="No active agents match this filter" action={{label: "Show all agents", onClick: clearAgentFilter}} />
              }
              // Nothing running: clean, centered, inviting empty state
              if (visibleAgents.length === 0) {
                return (
                  <div
                    data-testid="empty-state"
                    className="mb-8 flex flex-col items-center justify-center rounded-2xl border border-slate-200/80 dark:border-slate-800/80 bg-white/50 dark:bg-slate-900/40 px-6 py-16 text-center"
                  >
                    <div className="mb-4 rounded-full bg-slate-100 dark:bg-slate-800/90 p-4">
                      <Icon name="smart_toy" size={32} className="text-slate-600 dark:text-slate-300" />
                    </div>
                    <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                      No agents running
                    </h2>
                    <p className="mt-1.5 max-w-md text-sm text-slate-600 dark:text-slate-400">
                      Start a background agent to edit files, run tests, or finish a task while you work elsewhere.
                    </p>
                    {(!remoteSession.isRemote || remoteSession.permission === "control") && (
                      <div className="mt-6">
                        <Button
                          variant="primary"
                          size="md"
                          icon="add"
                          onClick={() => setShowNewForm(true)}
                        >
                          Start an agent
                        </Button>
                      </div>
                    )}
                    <div className="mt-4 flex flex-wrap items-center justify-center gap-x-4 gap-y-2 text-xs text-slate-600 dark:text-slate-400">
                      <button
                        type="button"
                        data-testid="empty-state-choose-template"
                        onClick={() => {
                          const next = new URLSearchParams(searchParams);
                          next.set("tab", "templates");
                          setSearchParams(next);
                        }}
                        className="hover:text-slate-900 dark:hover:text-white underline-offset-4 hover:underline transition-colors"
                      >
                        Choose a template
                      </button>
                      <span aria-hidden="true" className="text-slate-300 dark:text-slate-700">·</span>
                      <button
                        type="button"
                        data-testid="empty-state-browse-tasks"
                        onClick={() => navigate("/tasks")}
                        className="hover:text-slate-900 dark:hover:text-white underline-offset-4 hover:underline transition-colors"
                      >
                        Browse tasks
                      </button>
                    </div>
                  </div>
                );
              }

              return (
                <>
                      <div className="grid grid-cols-1 gap-6 mb-8" data-testid="background-agents-list">
                {groupLiveWorkers(visibleAgents, teams).map(({ team, workers }) => {
                  const cards = workers.map((agent) => {
                    const isActiveExpanded = !!activeExpandedMap[agent.name];
                    const agentNudges = nudgeHistory[agent.name] || [];
                    const agentReplies = nudgeReplies[agent.name] || [];
                    const isSending = nudgeSending[agent.name] || false;
                    const nudgeError = nudgeErrors[agent.name] || "";
                    const pendingGrants = grants.filter(
                      (g) => g.status === "pending" && g.agent === agent.name
                    );

                    return (
                  <Card
                    key={agent.name}
                    variant="default"
                    padding="md"
                  >
                    <div className={`flex flex-wrap items-center justify-between gap-3 min-w-0${isActiveExpanded ? " mb-3" : ""}`}>
                      <div className="flex items-center gap-x-3 gap-y-2 flex-wrap min-w-0 flex-1 basis-72">
                        <span
                          className="flex flex-col min-w-0 w-full sm:w-auto"
                          title={agentTitleParts(agent).secondary ? `${agentTitleParts(agent).primary} (${agent.name})` : agentTitleParts(agent).primary}
                        >
                          <span className="text-slate-900 dark:text-white font-semibold leading-tight line-clamp-2 break-words">{agentTitleParts(agent).primary}</span>
                          {agentTitleParts(agent).secondary && (
                            <span className="text-slate-600 dark:text-slate-400 text-xs leading-tight line-clamp-1">{agentTitleParts(agent).secondary}</span>
                          )}
                        </span>
                        <span className={`inline-flex items-center gap-1.5 text-xs font-bold px-2 py-0.5 rounded ${statusColor(agent.status)}`}>
                          {(agent.status === "running" || agent.status === "spawned" || agent.status === "starting") && (
                            <span
                              data-testid={`agent-live-dot-${agent.name}`}
                              className="h-1.5 w-1.5 rounded-full bg-cyan-500 dark:bg-[#22D3EE] motion-safe:animate-pulse motion-reduce:animate-none"
                              aria-hidden="true"
                            />
                          )}
                          {statusLabel(agent.status)}
                        </span>
                        <AgentStatusBadge badge={agent.badge} />
                        {(() => {
                          const mismatchNote = formatAgentAiMismatchNote(agent);
                          if (!mismatchNote) return null;
                          return (
                            <span
                              data-testid={`agent-ai-mismatch-${agent.name}`}
                              title={
                                agent.fallback_reason
                                  ? `${mismatchNote}: ${agent.fallback_reason}`
                                  : mismatchNote
                              }
                              className="inline-flex items-center gap-1 text-xs font-medium px-2 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/30"
                            >
                              {mismatchNote}
                            </span>
                          );
                        })()}
                        {pendingGrants.length > 0 && (
                          <span className="text-xs font-bold px-2 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-[#FBBF24]">
                            {pendingGrants.length} pending
                          </span>
                        )}
                        <RecoveryBadge
                          recoveryCount={agent.recovery_count ?? 0}
                          maxRecoveries={agent.max_recoveries ?? 3}
                        />
                        {/* ETA pill: shows ~Nm when Time primitive has history */}
                        <TimePill opKind="agent_spawn" />
                        {/* Context pressure indicator (needle 337) */}
                        {contextPressure[agent.name]?.available && contextPressure[agent.name]?.pressure_pct != null && (
                          <span
                            className={`text-xs font-bold px-2 py-0.5 rounded ${
                              (contextPressure[agent.name]?.pressure_pct ?? 0) >= 90
                                ? "bg-red-500/20 text-red-600 dark:text-red-400"
                                : (contextPressure[agent.name]?.pressure_pct ?? 0) >= 70
                                  ? "bg-amber-500/20 text-amber-600 dark:text-amber-400"
                                  : "bg-slate-200 dark:bg-slate-700/50 text-slate-600 dark:text-slate-400"
                            }`}
                            title="How much of the agent's memory is used"
                          >
                            Context: {contextPressure[agent.name]?.pressure_pct}%
                          </span>
                        )}
                        {/* Ghost vs alive indicator. Only shown for active
                            agents (running/spawned/abandoned). Ghost means
                            no recent heartbeat or no PID; badge is
                            actionable via a Dismiss button. */}
                        <AgentGhostBadge
                          agent={agent}
                          onDismiss={() => handleKill(agent.name)}
                          dismissing={killingAgents[agent.name] ?? false}
                        />
                        {/* One-line compact summary shown inline with the title
                            row when the card is collapsed. See
                            AgentCompactSummary for the format. */}
                        {!isActiveExpanded && (
                          <AgentCompactSummary
                            spawnedAt={agent.spawned_at || agent.timestamp}
                            budget={agent.budget}
                            model={agent.model}
                            costEstimate={agent.cost_estimate}
                            durationStats={durationStats}
                            transcriptBytes={agent.transcript_bytes}
                          />
                        )}
                        {/* current_step: shown prominently when collapsed so
                            the user can see what the agent is doing without
                            expanding. Truncated to 60 chars to fit the row. */}
                        {!isActiveExpanded && agent.current_step && (
                          <span
                            className="w-full text-xs text-slate-600 dark:text-slate-400 mt-0.5 truncate"
                            data-testid="agent-current-step"
                            title={agent.current_step}
                          >
                            {agent.current_step.length > 60
                              ? `${agent.current_step.slice(0, 60)}…`
                              : agent.current_step}
                          </span>
                        )}
                        {/* Session enrichment: label, activity, recent files, stuck */}
                        {(() => {
                          const enrich = sessionEnrichmentMap[agent.name];
                          if (!enrich) return null;
                          return (
                            <>
                              {enrich.label && (
                                <span
                                  className="w-full text-xs text-slate-500 dark:text-slate-500 mt-0.5"
                                  data-testid="session-label"
                                >
                                  {enrich.label}
                                </span>
                              )}
                              {enrich.activity && (
                                <span
                                  className="w-full text-xs text-slate-600 dark:text-slate-400 mt-0.5 truncate"
                                  data-testid="session-activity"
                                >
                                  {enrich.activity}
                                </span>
                              )}
                              {enrich.recent_files && enrich.recent_files.length > 0 && (
                                <div className="w-full flex flex-wrap gap-1 mt-0.5" data-testid="session-recent-files">
                                  {enrich.recent_files.slice(0, 3).map((f) => (
                                    <span
                                      key={f}
                                      className="text-[10px] font-mono px-1 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-500 truncate max-w-[120px]"
                                      title={f}
                                    >
                                      {pathBasename(f)}
                                    </span>
                                  ))}
                                </div>
                              )}
                              {enrich.stuck && (
                                <span
                                  data-testid="session-stuck-badge"
                                  className="text-[10px] font-medium px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-500"
                                >
                                  quiet
                                </span>
                              )}
                            </>
                          );
                        })()}
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        {!isActiveExpanded && (
                          <button
                            type="button"
                            data-testid={`handoff-agent-${agent.name}`}
                            title="Hand off this work to another AI"
                            onClick={() =>
                              setHandoffTarget({
                                agentName: agent.name,
                                taskId: resolveAgentTaskId(agent),
                                currentModel: agent.model,
                                stillRunning: true,
                              })
                            }
                            className="shrink-0 whitespace-nowrap text-xs px-2.5 py-1 rounded-md border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:border-blue-500 hover:text-blue-600 dark:hover:text-blue-400 transition-colors flex items-center gap-1"
                          >
                            <Icon name="swap_horiz" size={14} />
                            Continue with another AI
                          </button>
                        )}
                        <button
                          onClick={() => toggleActiveExpanded(agent.name)}
                          className="text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors flex items-center gap-1 text-sm shrink-0"
                          title={isActiveExpanded ? "Collapse session" : "Expand session"}
                          data-testid={`active-agent-toggle-${agent.name}`}
                        >
                          <Icon name={isActiveExpanded ? "expand_less" : "expand_more"} size={20} />
                          {isActiveExpanded ? "Collapse" : "Expand"}
                        </button>
                      </div>
                    </div>

                    {/* Everything below the title row only renders when the
                        card is expanded. Collapsed cards show just the title
                        row and the inline compact summary above. This keeps
                        the Active Sessions list scannable by default. */}
                    <div className="[&:not(:empty)]:mt-3 [&>aside]:max-h-80 [&>aside]:rounded-lg">
                      <LiveTaskPlan key={agent.plan_key || agent.name} kind="agent" owner={agent.plan_key || agent.name} live />
                    </div>
                    {isActiveExpanded && (
                      <>
                        {(agent.spawned_at || agent.timestamp) && (
                          <AgentStatusBar
                            spawnedAt={agent.spawned_at || agent.timestamp!}
                            budget={agent.budget}
                            model={agent.model}
                            transcriptBytes={agent.transcript_bytes}
                            transcriptLines={agent.transcript_lines}
                            durationStats={durationStats}
                          />
                        )}
                        <BudgetProgressBar
                          tokensUsed={agent.tokens_used ?? 0}
                          tokenLimit={agent.token_limit}
                          costEstimate={agent.cost_estimate}
                        />

                        {/* Inline pending permission requests for this agent */}
                        {pendingGrants.length > 0 && (
                          <div className="mt-3 space-y-2">
                            {pendingGrants.map((grant) => (
                              <div
                                key={grant.id}
                                className="bg-amber-500/10 border border-amber-500/30 rounded-lg p-3 flex items-start justify-between gap-3"
                              >
                                <div className="flex items-start gap-2 flex-1 min-w-0">
                                  <Icon name="lock_open" className="text-amber-600 dark:text-[#FBBF24] mt-0.5" size={18} />
                                  <div className="flex-1 min-w-0">
                                    <p className="text-sm text-slate-900 dark:text-white">
                                      Wants to {grant.type === "secret" ? "access a stored password" : grant.type === "file_access" ? "read a file" : grant.type === "tool" ? "use a tool" : grant.type === "budget" ? "increase its spending limit" : grant.type === "model_upgrade" ? "use a more powerful AI model" : grant.type}: <span className="font-mono text-amber-700 dark:text-[#FBBF24]">{grant.target}</span>
                                    </p>
                                    {grant.detail && (
                                      <p className="text-xs text-slate-600 dark:text-slate-400 mt-1 break-words">{grant.detail}</p>
                                    )}
                                  </div>
                                </div>
                                <div className="flex gap-1 shrink-0">
                                  <button
                                    onClick={() => handleApproveGrant(grant.id)}
                                    disabled={grantActioning[grant.id]}
                                    className="bg-green-600 hover:bg-green-700 disabled:bg-slate-200 dark:bg-slate-700 disabled:text-slate-500 text-white text-xs rounded px-2.5 py-1 transition-colors"
                                  >
                                    {grantActioning[grant.id] ? "..." : "Approve"}
                                  </button>
                                  <button
                                    onClick={() => handleDenyGrant(grant.id)}
                                    disabled={grantActioning[grant.id]}
                                    className="border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 text-xs rounded px-2.5 py-1 hover:border-red-500 hover:text-red-600 dark:hover:text-red-400 disabled:opacity-50 transition-colors"
                                  >
                                    Deny
                                  </button>
                                </div>
                              </div>
                            ))}
                          </div>
                        )}

                        {/* Real chat thread for this agent. Renders nudges as
                            right aligned user bubbles and replies as left
                            aligned assistant bubbles with markdown, using the
                            same look as the main ChatPanel. Replaces the old
                            custom monospace "You:" text lines. See needle 244. */}
                        <AgentChatThread
                          agentName={agent.name}
                          nudges={agentNudges.map((n) => ({
                            message: n.message,
                            timestamp: n.timestamp,
                            delivery: n.delivery,
                            delivery_message:
                              n.delivery_message ||
                              (n.stdin_delivered ? "Delivered to agent stdin" : undefined),
                          }))}
                          replies={agentReplies.map((r) => ({
                            message: r.message,
                            timestamp: r.timestamp,
                            kind: r.kind,
                          }))}
                          onSend={(message) => handleNudge(agent.name, message)}
                          onCorrect={(message) => handleCorrection(agent.name, message)}
                          isSending={isSending}
                          errorMessage={nudgeError || null}
                          agentRegisteredAt={agent.spawned_at || agent.timestamp}
                        />

                        {/* Extra details and memory live inside the expanded
                            card. They were previously gated behind a second
                            "expandedAgent" toggle, but that UX is gone now
                            that the whole detail view is collapsible. */}
                        <div className="mt-4 pt-4 border-t border-slate-200 dark:border-slate-800">
                          <div className="grid grid-cols-2 gap-4 text-xs mb-4">
                            <div>
                              <span className="text-slate-500">Source</span>
                              <p className="text-slate-900 dark:text-white mt-1">{formatAgentSource(agent.source)}</p>
                            </div>
                          </div>
                          <AgentMemorySection
                            agentName={agent.name}
                            memory={agentMemory[agent.name]}
                            clearing={memoryClearing[agent.name] || false}
                            onClear={() => handleClearMemory(agent.name)}
                          />
                          {(agentNotes[agent.name] ?? []).length > 0 && (
                            <div className="mt-2">
                              <span className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider">
                                Notes
                              </span>
                              <div className="mt-2 bg-white dark:bg-slate-950 rounded-lg p-3 text-xs space-y-2">
                                {(agentNotes[agent.name] ?? []).map((note, i) => (
                                  <div key={i} className="flex gap-2">
                                    <span className="text-slate-600 shrink-0 tabular-nums">
                                      {note.ts ? new Date(note.ts).toLocaleString() : ""}
                                    </span>
                                    <span className="text-slate-700 dark:text-slate-300">{note.content}</span>
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
                          {agentReviews[agent.name] && (
                            <div className="mt-2 flex items-center gap-2">
                              <span
                                data-testid={`agent-review-pill-${agent.name}`}
                                className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium border ${getReviewBadgeStyle(agentReviews[agent.name]!.state)}`}
                              >
                                {getReviewPillLabel(agentReviews[agent.name]!)}
                              </span>
                            </div>
                          )}
                          <ReceiptPanel
                            agentName={agent.name}
                            taskId={resolveAgentTaskId(agent)}
                            receipt={resolveAgentReceipt(agent)}
                            reviewRefreshKey={reviewRefreshKey}
                            onReviewStateChange={(rec) => handleAgentReviewChange(agent.name, rec)}
                            onReceiptVisibilityChange={(visible) => handleReceiptVisibilityChange(agent.name, visible)}
                            onActionComplete={() => {
                              fetchAgents();
                            }}
                          />
                          {!resolveAgentReceipt(agent) && !receiptVisibleMap[agent.name] && (
                            <div className="mt-3">
                              <ReviewGate
                                agentName={agent.name}
                                refreshKey={reviewRefreshKey}
                                onReviewStateChange={(rec) => handleAgentReviewChange(agent.name, rec)}
                                onOverrideRecorded={() => {
                                  fetchAgents();
                                }}
                              />
                            </div>
                          )}
                        </div>

                        <div className="flex items-center justify-between mt-4">
                          {(agent.transcript_bytes ?? 0) > 0 ? (
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => openTranscript(agent.name)}
                              className="text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300"
                            >
                              <Icon name="description" size={16} />
                              View Transcript
                            </Button>
                          ) : (
                            <span />
                          )}
                          <div className="flex flex-wrap items-center gap-2">
                            <button
                              type="button"
                              data-testid={`handoff-agent-${agent.name}`}
                              title="Hand off this work to another AI"
                              onClick={() =>
                                setHandoffTarget({
                                  agentName: agent.name,
                                  taskId: resolveAgentTaskId(agent),
                                  currentModel: agent.model,
                                  stillRunning: true,
                                })
                              }
                              className="shrink-0 whitespace-nowrap px-3 py-1.5 text-xs font-medium rounded-lg border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:border-blue-500 hover:text-blue-600 dark:hover:text-blue-400 transition-colors flex items-center gap-1"
                            >
                              <Icon name="swap_horiz" size={14} />
                              Continue with another AI
                            </button>
                            <Button
                              variant="secondary"
                              size="sm"
                              onClick={() => handleKill(agent.name)}
                              disabled={killingAgents[agent.name]}
                              className="hover:border-red-500 hover:text-red-600 dark:hover:text-red-400"
                            >
                              {killingAgents[agent.name] ? "Cancelling..." : "Cancel"}
                            </Button>
                          </div>
                        </div>
                      </>
                    )}
                  </Card>
                    );
                  })
                  if (!team) return cards
                  return (
                    <section key={team.id} aria-labelledby={`active-team-${team.id}`} className="grid min-w-0 gap-3">
                      <div className="flex items-center justify-between flex-wrap gap-2">
                        <h3 id={`active-team-${team.id}`} className="text-sm font-semibold break-words min-w-0">
                          {team.description || "Shared task"} · {team.parent_task_id} · {workers.length} active
                        </h3>
                        <button type="button" className="text-xs text-blue-700 dark:text-blue-300 hover:underline"
                          onClick={() => setSearchParams({ tab: "teams" })}>View teams</button>
                      </div>
                      {cards}
                    </section>
                  )
                })}
                      </div>
                </>
              );
            })()}
            <EventsColumn events={coordinationEvents} />
            {staleLocks.length > 0 && (
              <div
                data-testid="stale-locks-section"
                className="mt-4 rounded-xl border border-slate-200/80 dark:border-slate-800/80 bg-slate-50/60 dark:bg-slate-900/30 px-4 py-3"
              >
                <button
                  type="button"
                  data-testid="stale-locks-toggle"
                  aria-expanded={showStaleLocks}
                  onClick={() => setShowStaleLocks((prev) => !prev)}
                  className="flex w-full items-center justify-between gap-2 text-left text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 transition-colors"
                >
                  <span className="inline-flex items-center gap-1.5">
                    <Icon name="history_toggle_off" size={15} className="text-slate-400 dark:text-slate-500" />
                    <span>
                      {staleLocks.length} stale {staleLocks.length === 1 ? "reservation" : "reservations"}
                    </span>
                  </span>
                  <Icon name={showStaleLocks ? "expand_less" : "expand_more"} size={16} />
                </button>
                {showStaleLocks && (
                  <div className="mt-3 pt-3 border-t border-slate-200/80 dark:border-slate-800/80">
                    <p className="text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                      Stale file reservations
                    </p>
                    <p className="text-xs text-slate-500 dark:text-slate-400 mb-3">
                      Marked inactive by the server. Check before releasing.
                    </p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      {staleLocks.map((lock) => renderReservationCard(lock, true))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </>
          );
        })()}

        {activeTab === "Recent" && (() => {
          // Statuses the "Hiding cancelled" chip hides from the Recent
          // tab by default. ``failed`` and ``completed`` are intentionally
          // NOT here so genuine successes and failures are always
          // visible, even when the chip is set to hide cancellations.
          // The chip toggles cancellation-synonyms only.
          const inactiveStatuses = CANCELLED_SYNONYM_STATUSES as readonly string[];
          // Agents spawned by scripts/e2e_smoke.sh carry source="e2e-smoke"
          // (set by the fleet-spawn backend). These are automated smoke
          // tests we run on every release, so they should not clutter
          // Recent unless the user explicitly asks to see them.
          const isE2eSmoke = (a: AgentInfo) => a.source === "e2e-smoke";
          const activeNames = new Set(activeRows.map(a => a.name))
          const allRecent = allAgents
            .filter((a) => isTerminalAgentStatus(a.status) && !activeNames.has(a.name) && isUserSpawnedAgent(a))
            .sort((a, b) => {
              const ta = a.spawned_at || a.timestamp || "";
              const tb = b.spawned_at || b.timestamp || "";
              return tb.localeCompare(ta);
            });
          const afterCancelledFilter = showInactive
            ? allRecent
            : allRecent.filter((a) => !inactiveStatuses.includes(a.status));
          const recentAgents = showE2e
            ? afterCancelledFilter
            : afterCancelledFilter.filter((a) => !isE2eSmoke(a));
          const hiddenChatCount = recentAgents.filter(isChatAgent).length;
          const baseAfterChatFilter = showChat
            ? recentAgents
            : recentAgents.filter((a) => !isChatAgent(a));
          const afterChatFilter = agentFilterParam
            ? baseAfterChatFilter.filter((a) =>
                a.name.toLowerCase().includes(agentFilterParam.toLowerCase()),
              )
            : baseAfterChatFilter;
          const hiddenCount = allRecent.length - allRecent.filter((a) => !inactiveStatuses.includes(a.status)).length;
          const hiddenE2eCount = afterCancelledFilter.filter(isE2eSmoke).length;
          const canRecover = (a: AgentInfo) =>
            ["failed", "rate_limited", "terminated_stale", "abandoned", "cancelled", "stopped"].includes(a.status)
            && (a.recovery_count ?? 0) < (a.max_recoveries ?? 3);
          return (
            <>
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
                  Recent Agents
                </h2>
                <div className="flex items-center gap-2">
                  {(hiddenCount > 0 || showInactive) && (
                    <button
                      type="button"
                      onClick={toggleShowInactive}
                      data-testid="recent-cancelled-toggle"
                      className="inline-flex items-center gap-2 text-xs text-slate-700 dark:text-slate-300 bg-slate-100 dark:bg-slate-800/70 hover:bg-slate-200 dark:hover:bg-slate-700/70 border border-slate-200 dark:border-slate-700 rounded-full px-3 py-1 transition-colors"
                    >
                      {showInactive ? (
                        <>
                          <span>Showing cancelled</span>
                          <span className="text-slate-500">.</span>
                          <span className="text-sky-400">hide</span>
                        </>
                      ) : (
                        <>
                          <span>Hiding cancelled</span>
                          <span className="text-slate-500">.</span>
                          <span className="text-sky-400">show</span>
                        </>
                      )}
                    </button>
                  )}
                  {(hiddenE2eCount > 0 || showE2e) && (
                    <button
                      type="button"
                      onClick={toggleShowE2e}
                      data-testid="recent-e2e-toggle"
                      className="inline-flex items-center gap-2 text-xs text-slate-700 dark:text-slate-300 bg-slate-100 dark:bg-slate-800/70 hover:bg-slate-200 dark:hover:bg-slate-700/70 border border-slate-200 dark:border-slate-700 rounded-full px-3 py-1 transition-colors"
                    >
                      {showE2e ? (
                        <>
                          <span>Showing e2e tests</span>
                          <span className="text-slate-500">.</span>
                          <span className="text-sky-400">hide</span>
                        </>
                      ) : (
                        <>
                          <span>Hiding e2e tests</span>
                          <span className="text-slate-500">.</span>
                          <span className="text-sky-400">show</span>
                        </>
                      )}
                    </button>
                  )}
                  {(hiddenChatCount > 0 || showChat) && (
                    <ChatFilterChip showChat={showChat} hiddenCount={hiddenChatCount} onToggle={toggleShowChat} />
                  )}
                </div>
              </div>
              {!agentsLoaded ? (
                <div
                  data-testid="recent-agents-loading"
                  className="bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-8 text-center text-slate-600 dark:text-slate-400 mb-8"
                >
                  Loading...
                </div>
              ) : afterChatFilter.length === 0 ? (
                <div className="mb-8">
                  <EmptyState
                    icon="smart_toy"
                    title={agentFilterParam || allRecent.length ? "No recent agents match these filters" : "No agents have run yet"}
                    description={agentFilterParam || allRecent.length ? "Try clearing a filter to see more runs." : "Start an agent to see its results here."}
                  />
                </div>
              ) : (
                <VirtualList className="mb-8" items={afterChatFilter.slice(0, 20)} estimateSize={() => 56} overscan={5} renderItem={(agent) => {
                    const isRecentExpanded = expandedAgent === agent.name;
                    const isInactive = inactiveStatuses.includes(agent.status);
                    return (
                      <div
                        className={`bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl px-5 py-3${showInactive && isInactive ? " opacity-50" : ""}`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
                          <div className="flex flex-wrap sm:flex-nowrap items-center gap-x-3 gap-y-1.5 min-w-0 flex-1 basis-64">
                            <span
                              className="flex flex-col min-w-0 w-full sm:w-auto"
                              title={agentTitleParts(agent).secondary ? `${agentTitleParts(agent).primary} (${agent.name})` : agent.name}
                            >
                              <span className="text-slate-900 dark:text-white font-medium leading-tight line-clamp-2 break-words sm:line-clamp-1">{agentTitleParts(agent).primary}</span>
                              {agentTitleParts(agent).secondary && (
                                <span className="text-slate-600 dark:text-slate-400 text-xs leading-tight truncate">{agentTitleParts(agent).secondary}</span>
                              )}
                            </span>
                             <span
                              className={`text-xs font-bold px-2 py-0.5 rounded flex-shrink-0 ${statusColor(agent.status)}`}
                            >
                              {statusLabel(agent.status)}
                            </span>
                            <AgentStatusBadge badge={agent.badge} />
                            {(() => {
                              const mismatchNote = formatAgentAiMismatchNote(agent);
                              if (!mismatchNote) return null;
                              return (
                                <span
                                  data-testid={`agent-ai-mismatch-${agent.name}`}
                                  title={
                                    agent.fallback_reason
                                      ? `${mismatchNote}: ${agent.fallback_reason}`
                                      : mismatchNote
                                  }
                                  className="inline-flex items-center gap-1 text-xs font-medium px-2 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/30"
                                >
                                  {mismatchNote}
                                </span>
                              );
                            })()}
                            <RecoveryBadge
                              recoveryCount={agent.recovery_count ?? 0}
                              maxRecoveries={agent.max_recoveries ?? 3}
                            />
                          </div>
                          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                            {agent.model && (
                              <span className="text-slate-500 text-xs">{formatModelShort(agent.model)}</span>
                            )}
                            {isE2eSmoke(agent) && (
                              <span
                                data-testid="recent-e2e-pill"
                                className="text-[10px] uppercase tracking-wide font-semibold text-slate-600 dark:text-slate-400 bg-slate-100 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 rounded px-1.5 py-0.5"
                                title="Spawned by the end-to-end smoke test"
                              >
                                e2e
                              </span>
                            )}
                            {(agent.spawned_at || agent.timestamp) && (
                              <span className="text-slate-500 text-sm">
                                {new Date(agent.spawned_at || agent.timestamp!).toLocaleString()}
                              </span>
                            )}
                            {canRecover(agent) && (
                              <button
                                onClick={() => handleRecover(agent.name)}
                                disabled={recoveringAgents[agent.name]}
                                className="text-xs text-yellow-600 dark:text-yellow-400 hover:text-yellow-700 dark:hover:text-yellow-300 disabled:opacity-50 transition-colors flex items-center gap-1"
                              >
                                <Icon name="replay" size={14} />
                                {recoveringAgents[agent.name] ? "Recovering..." : "Recover"}
                              </button>
                            )}
                            <button
                              type="button"
                              data-testid={`handoff-agent-${agent.name}`}
                              title="Hand off this work to another AI"
                              onClick={() =>
                                setHandoffTarget({
                                  agentName: agent.name,
                                  taskId: resolveAgentTaskId(agent),
                                  currentModel: agent.model,
                                })
                              }
                              className="shrink-0 whitespace-nowrap text-xs text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors flex items-center gap-1"
                            >
                              <Icon name="swap_horiz" size={14} />
                              Continue with another AI
                            </button>
                            {agent.status === 'completed' && /^plan-\d+$/.test(agent.name) && (agent.transcript_bytes ?? 0) > 0 && (
                              <button
                                type="button"
                                data-testid={`open-plan-${agent.name}`}
                                onClick={() => navigate(`/chat?file=${encodeURIComponent(`transcripts/${agent.name}.md`)}`)}
                                className="shrink-0 whitespace-nowrap text-xs text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors flex items-center gap-1"
                              >
                                <Icon name="article" size={14} />
                                Open plan
                              </button>
                            )}
                            {(agent.transcript_bytes ?? 0) > 0 && (
                              <button
                                onClick={() => openTranscript(agent.name)}
                                className="text-xs text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors flex items-center gap-1"
                              >
                                <Icon name="description" size={14} />
                                Transcript
                              </button>
                            )}
                            <button
                              onClick={async () => {
                                try {
                                  await api.delete(`/agents/${agent.name}`);
                                } catch {
                                  // may fail if agent is still running
                                }
                                addDismissed(agent.name);
                                setAllAgents((prev) => prev.filter((a) => a.name !== agent.name));
                              }}
                              className="text-slate-600 hover:text-red-600 dark:hover:text-red-400 transition-colors text-xs flex items-center gap-1"
                              title="Remove from history"
                            >
                              <Icon name="close" size={14} />
                            </button>
                            <button
                              data-testid={`recent-agent-expand-${agent.name}`}
                              onClick={() => {
                                if (!isRecentExpanded) {
                                  fetchMemory(agent.name);
                                  fetchNotes(agent.name);
                                }
                                setExpandedAgent(isRecentExpanded ? null : agent.name);
                              }}
                              className="text-slate-500 hover:text-slate-700 dark:hover:text-slate-300 transition-colors text-xs flex items-center gap-1"
                            >
                              <Icon name={isRecentExpanded ? "expand_less" : "memory"} size={16} />
                              {isRecentExpanded ? "Hide" : "Memory"}
                            </button>
                          </div>
                        </div>
                        {agent.error && formatAgentErrorSummary(agent.error) && (
                          <div
                            data-testid={`recent-agent-error-${agent.name}`}
                            title={agent.error}
                            className="mt-2 flex items-start gap-1.5 rounded-lg bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-900/60 px-2.5 py-1.5 text-xs text-red-700 dark:text-red-300 leading-snug"
                          >
                            <Icon name="error_outline" size={14} className="shrink-0 mt-0.5 text-red-600 dark:text-red-400" />
                            <span className="break-words">{formatAgentErrorSummary(agent.error)}</span>
                          </div>
                        )}
                        {agent.actionable_doc && agent.status === 'completed' && (
                          <p className="mt-2 text-sm text-slate-600 dark:text-slate-400 leading-snug" data-testid="recent-actionable-doc">
                            {agent.actionable_doc}
                          </p>
                        )}
                        {agent.status === 'completed' && agent.artifacts && agent.artifacts.length > 0 && (
                          <div className="mt-2" data-testid="agent-artifacts-list">
                            <p className="text-xs font-semibold text-slate-500 dark:text-slate-400 uppercase tracking-wider mb-1">Files produced</p>
                            <div className="flex flex-col gap-1">
                              {agent.artifacts.map((artifactPath) => {
                                const fileName = pathBasename(artifactPath) || artifactPath;
                                return (
                                  <button
                                    key={artifactPath}
                                    onClick={() =>
                                      navigate(
                                        /docs[\\/]spec[\\/]/.test(artifactPath)
                                          ? '/specs?focus=' + encodeURIComponent(artifactPath)
                                          : '/projects',
                                      )
                                    }
                                    className="self-start text-xs text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 underline transition-colors text-left"
                                    title={artifactPath}
                                  >
                                    {fileName}
                                  </button>
                                );
                              })}
                            </div>
                          </div>
                        )}
                        {agent.status === 'completed' && (
                          <RecentAgentActions
                            agent={agent}
                            onRunAgain={(name, template) => {
                              const words = agent.prompt?.trim();
                              const picked = pmTemplates.find((t) => t.listed && isNamed(t, template));
                              // Only the start of a very long request is kept, so ask again
                              // instead of quietly running part of it.
                              if (picked && (!words || words.length >= SAVED_REQUEST_LIMIT)) {
                                handleUsePmTemplate(picked);
                                return;
                              }
                              handleSpawn(name, words, undefined, undefined, undefined, template);
                              navigate('/agents');
                            }}
                            onSaveGem={async (agentName) => {
                              try {
                                await api.post(`/agents/${encodeURIComponent(agentName)}/gem`, {});
                              } catch { /* best-effort */ }
                            }}
                          />
                        )}
                        {isRoadmapAgent(agent) && agent.status === 'completed' && agentRoadmaps[agent.name] && (
                          <div className="flex flex-col gap-2">
                            <RoadmapCards
                              quarters={agentRoadmaps[agent.name]}
                              onNavigateToChat={() => navigate('/')}
                            />
                            <button
                              onClick={() =>
                                navigate(
                                  roadmapFilePath && roadmapFilePath.includes('docs/spec/')
                                    ? '/specs?focus=' + encodeURIComponent(roadmapFilePath)
                                    : '/projects',
                                )
                              }
                              className="self-start text-xs text-blue-500 hover:text-blue-400 underline"
                            >
                              Open roadmap file
                            </button>
                          </div>
                        )}
                        {agent.status === 'completed' && getFollowOns(agent).length > 0 && (
                          <div className="mt-3 pt-3 border-t border-slate-200 dark:border-slate-800">
                            <p className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider mb-2">What's next</p>
                            <div className="flex flex-wrap gap-2">
                              {getFollowOns(agent).map((action) => (
                                <button
                                  key={action.label}
                                  data-testid="follow-on-action-btn"
                                  onClick={async () => {
                                    const isSlide = action.label.toLowerCase().includes('slide');
                                    if (isSlide) {
                                      setSlidePickerFor(`${agent.name}::${action.label}`);
                                      return;
                                    }
                                    let context = '';
                                    try {
                                      const data = await apiFetch(`/api/agents/${encodeURIComponent(agent.name)}/transcript`).then(r => r.json());
                                      if (!data.empty && data.content) context = data.content;
                                    } catch { /* proceed without transcript */ }
                                    const agentName = action.label.toLowerCase().replace(/\s+/g, '-').replace(/[^a-z0-9-]/g, '') + '-' + Date.now();
                                    const spawnPrompt = context ? `${action.prompt}\n\nContext from the previous agent:\n\n${context}` : action.prompt;
                                    handleSpawn(agentName, spawnPrompt, undefined, undefined, undefined, undefined, 'none');
                                    navigate('/agents');
                                  }}
                                  className="inline-flex items-center gap-1.5 text-xs bg-slate-100 dark:bg-slate-800 hover:bg-emerald-900/60 border border-slate-200 dark:border-slate-700 hover:border-emerald-700 text-slate-700 dark:text-slate-300 hover:text-emerald-300 rounded-full px-3 py-1 transition-colors"
                                >
                                  <span className="material-symbols-outlined text-[12px]">arrow_forward</span>
                                  {action.label}
                                </button>
                              ))}
                            </div>
                            {slidePickerFor?.startsWith(`${agent.name}::`) && (() => {
                              const actionLabel = slidePickerFor.substring(agent.name.length + 2);
                              const pickerAction = getFollowOns(agent).find(a => a.label === actionLabel);
                              if (!pickerAction) return null;
                              const pick = async (google: boolean) => {
                                let context = '';
                                try {
                                  const data = await apiFetch(`/api/agents/${encodeURIComponent(agent.name)}/transcript`).then(r => r.json());
                                  if (!data.empty && data.content) context = data.content;
                                } catch { /* proceed without transcript */ }
                                const agentName = pickerAction.label.toLowerCase().replace(/\s+/g, '-').replace(/[^a-z0-9-]/g, '') + '-' + Date.now();
                                const spawnPrompt = google
                                  ? `Using fcp-slides, create a slide deck presentation from the following content. Export it as a Google Slides presentation to Google Drive.\n\n${context || pickerAction.prompt}`
                                  : `Using fcp-slides, create a slide deck presentation from the following content. Save the .pptx file to ~/.youros/files/.\n\n${context || pickerAction.prompt}`;
                                setSlidePickerFor(null);
                                handleSpawn(agentName, spawnPrompt, undefined, undefined, undefined, undefined, 'none');
                                navigate('/agents');
                              };
                              return (
                                <div className="mt-2 flex items-center gap-2 flex-wrap">
                                  <span className="text-xs text-slate-500 dark:text-slate-400">Save as:</span>
                                  <button
                                    onClick={() => pick(false)}
                                    className="inline-flex items-center gap-1 text-xs bg-slate-100 dark:bg-slate-800 hover:bg-blue-900/60 border border-slate-200 dark:border-slate-700 hover:border-blue-600 text-slate-700 dark:text-slate-300 hover:text-blue-300 rounded-full px-3 py-1 transition-colors"
                                  >
                                    <span className="material-symbols-outlined text-[12px]">description</span>
                                    PowerPoint (.pptx)
                                  </button>
                                  <button
                                    onClick={() => pick(true)}
                                    className="inline-flex items-center gap-1 text-xs bg-slate-100 dark:bg-slate-800 hover:bg-emerald-900/60 border border-slate-200 dark:border-slate-700 hover:border-emerald-600 text-slate-700 dark:text-slate-300 hover:text-emerald-300 rounded-full px-3 py-1 transition-colors"
                                  >
                                    <span className="material-symbols-outlined text-[12px]">slideshow</span>
                                    Google Slides
                                  </button>
                                  <button
                                    onClick={() => setSlidePickerFor(null)}
                                    className="text-xs text-slate-400 hover:text-slate-300 transition-colors ml-1"
                                    aria-label="Cancel"
                                  >✕</button>
                                </div>
                              );
                            })()}
                          </div>
                        )}
                        {isRecentExpanded && <LiveTaskPlan key={agent.plan_key || agent.name} kind="agent" owner={agent.plan_key || agent.name} live={false} />}
                        {isRecentExpanded && (
                          <div className="mt-3 pt-3 border-t border-slate-200 dark:border-slate-800">
                            <AgentMemorySection
                              agentName={agent.name}
                              memory={agentMemory[agent.name]}
                              clearing={memoryClearing[agent.name] || false}
                              onClear={() => handleClearMemory(agent.name)}
                            />
                            {(agentNotes[agent.name] ?? []).length > 0 && (
                              <div className="mt-2">
                                <span className="text-xs font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wider">
                                  Notes
                                </span>
                                <div className="mt-2 bg-white dark:bg-slate-950 rounded-lg p-3 text-xs space-y-2">
                                  {(agentNotes[agent.name] ?? []).map((note, i) => (
                                    <div key={i} className="flex gap-2">
                                      <span className="text-slate-600 shrink-0 tabular-nums">
                                        {note.ts ? new Date(note.ts).toLocaleString() : ""}
                                      </span>
                                      <span className="text-slate-700 dark:text-slate-300">{note.content}</span>
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}
                            {agentReviews[agent.name] && (
                              <div className="mt-2 flex items-center gap-2">
                                <span
                                  data-testid={`agent-review-pill-${agent.name}`}
                                  className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium border ${getReviewBadgeStyle(agentReviews[agent.name]!.state)}`}
                                >
                                  {getReviewPillLabel(agentReviews[agent.name]!)}
                                </span>
                              </div>
                            )}
                            <ReceiptPanel
                              agentName={agent.name}
                              taskId={resolveAgentTaskId(agent)}
                              receipt={resolveAgentReceipt(agent)}
                              reviewRefreshKey={reviewRefreshKey}
                              onReviewStateChange={(rec) => handleAgentReviewChange(agent.name, rec)}
                              onReceiptVisibilityChange={(visible) => handleReceiptVisibilityChange(agent.name, visible)}
                              onActionComplete={() => {
                                fetchAgents();
                              }}
                            />
                            {!resolveAgentReceipt(agent) && !receiptVisibleMap[agent.name] && (
                              <div className="mt-3">
                                <ReviewGate
                                  agentName={agent.name}
                                  refreshKey={reviewRefreshKey}
                                  onReviewStateChange={(rec) => handleAgentReviewChange(agent.name, rec)}
                                  onOverrideRecorded={() => {
                                    fetchAgents();
                                  }}
                                />
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                }} />
              )}
            </>
          );
        })()}

        {activeTab === "Teams" && (
          <div className="mt-6" data-testid="teams-panel">
            <div className="flex items-center justify-between mb-4">
              <div className="flex items-center gap-2">
                <Icon name="group" className="text-blue-400" size={20} />
                <h2 className="text-lg font-semibold text-slate-900 dark:text-white">Agent Teams</h2>
                <span className="text-xs text-slate-500 ml-1">({teams.length})</span>
              </div>
              <button
                onClick={fetchTeams}
                className="text-xs text-slate-500 hover:text-slate-900 dark:hover:text-white transition-colors flex items-center gap-1"
                aria-label="Refresh teams"
              >
                <Icon name="refresh" size={16} />
                Refresh
              </button>
            </div>
            {teamsLoading && (
              <p className="text-sm text-slate-500 py-4">Loading teams...</p>
            )}
            {teamsFailed && <p role="alert">Couldn’t refresh teams. Use Refresh to try again.</p>}
            {!teamsLoading && !teamsFailed && teams.length === 0 && (
              <div className="text-center py-12 text-slate-500 text-sm" data-testid="teams-empty">
                <Icon name="group_off" size={32} className="mx-auto mb-2 opacity-40" />
                <p>No teams yet.</p>
                <p className="text-xs mt-1 text-slate-600">Teams are created when agents are grouped under a shared parent task.</p>
              </div>
            )}
            {!teamsLoading && teams.map((team) => (
              <div
                key={team.id}
                className="mb-4 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-4"
                data-testid={`team-card-${team.id}`}
              >
                <div className="flex items-start justify-between mb-2">
                  <div>
                    <span className="text-sm font-semibold text-slate-900 dark:text-white font-mono">Team {team.id}</span>
                    {team.description && (
                      <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">{team.description}</p>
                    )}
                  </div>
                  <span className="text-xs text-slate-600 dark:text-slate-400 bg-slate-100 dark:bg-slate-800 px-2 py-0.5 rounded">
                    parent: {team.parent_task_id}
                  </span>
                </div>
                <div className="flex flex-wrap gap-2 mt-3">
                  {team.members.map((m) => (
                    <div
                      key={m.agent_name}
                      className="flex items-center gap-1.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-2.5 py-1 text-xs"
                      data-testid={`team-member-${m.agent_name}`}
                    >
                      <Icon name="smart_toy" size={13} className="text-blue-600 dark:text-blue-400 shrink-0" />
                      <span className="text-slate-900 dark:text-white truncate max-w-[120px]">{m.agent_name}</span>
                      <span className="text-slate-600 dark:text-slate-400 text-[10px] bg-slate-200 dark:bg-slate-900 px-1.5 py-0.5 rounded">{m.role}</span>
                    </div>
                  ))}
                  {team.members.length === 0 && (
                    <p className="text-xs text-slate-600">No teammates yet</p>
                  )}
                </div>
                {team.task_ids.length > 0 && (
                  <div className="mt-2 flex items-center gap-1 text-xs text-slate-500">
                    <Icon name="checklist" size={13} />
                    <span>Shared tasks: {team.task_ids.join(", ")}</span>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {activeTab === "Templates" && <div className="mt-6">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-lg font-semibold text-slate-900 dark:text-white" data-testid="agent-templates-heading">
            Agent Templates
          </h2>
          <button
            onClick={() => {
              setEditorInitial(null);
              setEditorIsNew(true);
              setEditorBuiltInName(null);
              setEditorPromptTemplate(undefined);
              setEditorTemplateId(undefined);
              setEditorSource(undefined);
              setEditorAliases(undefined);
              setEditorUserInputs(undefined);
              setEditorDeclaredMcps(undefined);
              setEditorDeclaredSkills(undefined);
              setEditorOpen(true);
            }}
            className="text-sm text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors flex items-center gap-1"
          >
            <Icon name="add" size={18} />
            New template
          </button>
        </div>
        {/* Unified installed templates: agentfile builtins + persona built-ins + user custom */}
        <div className="mb-8 space-y-6" data-testid="templates-list">
          {templateGroups.map((group) => (
            <section key={group.id} data-testid={`templates-${group.id}`} aria-label={group.heading}>
              {templateGroups.length > 1 && (
                <h3 className="mb-3 text-sm font-medium text-slate-600 dark:text-slate-400">{group.heading}</h3>
              )}
              <div className={templateGridCols}>
                {group.items.map(({ onUse, group: _group, ...tpl }) => (
                  <TemplateCard
                    key={tpl.name}
                    {...tpl}
                    favorited={group.id === "favorites"}
                    onToggleFavorite={() => toggleFavorite(tpl.name)}
                    onAction={tpl.parseError == null ? onUse : undefined}
                  />
                ))}
              </div>
            </section>
          ))}
        </div>

        {/* Embedded Template Insights (renders directly under installed templates when run history exists) */}
        <AgentInsights embedded />

        {/* PM template editor modal */}
        {pmTemplateEditor.open && (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-lg p-6 shadow-xl">
              <h3 className="text-lg font-semibold text-slate-900 dark:text-white mb-4">
                {pmTemplateEditor.isNew ? "New Template" : "Edit Template"}
              </h3>
              <PMTemplateEditorForm
                initial={pmTemplateEditor.template}
                saving={pmTemplateSaving}
                onSave={handleSavePmTemplate}
                onCancel={() => setPmTemplateEditor({ open: false, template: null, isNew: false })}
              />
            </div>
          </div>
        )}

        {/* Fleets panel removed: fleet launching has been folded into the Plans page template grid. */}

        {/* MCP Servers */}
        <div className="mt-6 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-6" data-testid="mcp-servers-section">
          <div className="flex items-center gap-2 mb-5">
            <h2 className="text-lg font-semibold text-slate-900 dark:text-white" data-testid="mcp-servers-heading">MCP servers</h2>
            <span className="text-xs text-slate-500 bg-slate-100 dark:bg-slate-800 px-2 py-0.5 rounded-full">MCP</span>
            <div className="relative ml-1">
              <button
                type="button"
                aria-label="About MCP servers"
                aria-expanded={mcpHelpOpen}
                data-testid="mcp-servers-help-btn"
                onClick={() => setMcpHelpOpen((v) => !v)}
                className="inline-flex items-center justify-center rounded p-0.5 text-slate-500 hover:text-slate-700 dark:hover:text-slate-300 focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <Icon name="help_outline" size={18} />
              </button>
              {mcpHelpOpen && (
                <div
                  role="tooltip"
                  data-testid="mcp-servers-help-popover"
                  className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 w-72 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg p-3 text-xs text-slate-700 dark:text-slate-300 shadow-lg z-10"
                >
                  Connect external tool servers (like Stitch, Gmail, Calendar). The chat panel can use their tools the same way it uses built-in tools.
                </div>
              )}
            </div>
            <button
              onClick={() => setShowBrowse(true)}
              className="ml-auto flex items-center gap-1.5 px-3 py-1.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg text-sm text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:border-slate-600 transition-colors"
            >
              <Icon name="explore" size={16} />
              Browse
            </button>
          </div>

          {/* ostk-managed servers */}
          {ostkMcpServers.length > 0 && (
            <div className="mb-4">
              <p className="text-xs text-slate-500 mb-2 flex items-center gap-1.5">
                <Icon name="settings_suggest" size={14} />
                Managed automatically (configured in your profile)
              </p>
              <div className="space-y-2">
                {ostkMcpServers.map((server) => (
                  <div key={server.name} className="flex items-center gap-3 px-3 py-2.5 bg-slate-100 dark:bg-slate-800/50 rounded-lg border border-emerald-900/40">
                    <div className="w-2.5 h-2.5 rounded-full bg-emerald-400 flex-shrink-0" title="Managed automatically" />
                    <div className="flex-1 min-w-0">
                      <p className="text-sm text-slate-800 dark:text-slate-200 font-medium">{server.name}</p>
                      <p className="text-xs text-slate-500 truncate font-mono">{server.command}</p>
                    </div>
                    <span className="text-xs text-emerald-700 dark:text-emerald-400/70 flex-shrink-0">auto</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Manually added servers */}
          {mcpSaveError && (
            <div role="alert" className="mb-3 px-3 py-2 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-xs text-amber-800 dark:text-amber-200 flex items-center justify-between gap-2">
              <span>{mcpSaveError}</span>
              <button
                type="button"
                onClick={() => setMcpSaveError(null)}
                className="underline hover:no-underline flex-shrink-0"
              >
                Dismiss
              </button>
            </div>
          )}
          {mcpServers.length > 0 && (
            <div className="space-y-2 mb-4">
              {ostkMcpServers.length > 0 && (
                <p className="text-xs text-slate-500 mb-1 flex items-center gap-1.5">
                  <Icon name="tune" size={14} />
                  Added manually
                </p>
              )}
              {mcpServers.map((server, index) => (
                <div key={index} className="flex items-center gap-3 px-3 py-2.5 bg-slate-100 dark:bg-slate-800/50 rounded-lg border border-slate-200 dark:border-slate-700/50">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={Boolean(server.enabled)}
                    aria-label={`${server.enabled ? 'Disable' : 'Enable'} ${server.name}`}
                    onClick={() => handleToggleMcpServer(index)}
                    className={`w-8 h-5 rounded-full relative flex-shrink-0 transition-colors ${server.enabled ? 'accent-bg' : 'bg-slate-200 dark:bg-slate-700'}`}
                    title={server.enabled ? 'Disable' : 'Enable'}
                  >
                    <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${server.enabled ? 'left-3.5' : 'left-0.5'}`} />
                  </button>
                  <div className="flex-1 min-w-0">
                    <p className="text-sm text-slate-800 dark:text-slate-200 font-medium">{server.name}</p>
                    <p className="text-xs text-slate-500 truncate">{server.url}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleRemoveMcpServer(index)}
                    className="p-1 text-slate-600 hover:text-red-600 dark:hover:text-red-400 transition-colors flex-shrink-0"
                    title="Remove"
                    aria-label={`Remove ${server.name}`}
                  >
                    <Icon name="delete" size={16} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {/* Add new server */}
          <div className="space-y-2">
            <div className="flex flex-wrap gap-2">
              <input
                type="text"
                value={newMcpName}
                onChange={e => setNewMcpName(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && handleAddMcpServer()}
                placeholder="Server name (e.g. Stitch)"
                className="w-36 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors"
              />
              <input
                type="text"
                value={newMcpUrl}
                onChange={e => setNewMcpUrl(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && handleAddMcpServer()}
                placeholder="Paste your server URL after running setup"
                className="flex-1 min-w-[200px] bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors"
              />
              <input
                type="password"
                value={newMcpToken}
                onChange={e => setNewMcpToken(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && handleAddMcpServer()}
                placeholder="Auth token (optional)"
                className="w-44 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors"
              />
              <button
                onClick={handleAddMcpServer}
                disabled={!newMcpName.trim() || !newMcpUrl.trim()}
                className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed rounded-lg text-white text-sm font-medium transition-colors whitespace-nowrap"
              >
                Add
              </button>
            </div>
          </div>

          {/* Browse directory modal */}
          {showBrowse && (
            <div className="fixed inset-0 bg-black/60 z-50 flex items-center justify-center" onClick={() => { setShowBrowse(false); setBrowseSearch(''); setExpandedEntry(null); }}>
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-lg max-h-[80vh] flex flex-col shadow-2xl" onClick={e => e.stopPropagation()}>
                <div className="flex items-center justify-between px-5 pt-5 pb-3">
                  <h3 className="text-base font-semibold text-slate-900 dark:text-white">Server Directory</h3>
                  <button
                    onClick={() => { setShowBrowse(false); setBrowseSearch(''); setExpandedEntry(null); }}
                    aria-label="Close server directory"
                    className="p-1 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
                  >
                    <Icon name="close" size={20} />
                  </button>
                </div>
                <div className="px-5 pb-3">
                  <div className="relative">
                    <Icon name="search" size={18} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
                    <input
                      type="text"
                      value={browseSearch}
                      onChange={e => setBrowseSearch(e.target.value)}
                      placeholder="Search servers..."
                      autoFocus
                      className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg pl-9 pr-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors"
                    />
                  </div>
                </div>
                <div className="px-5 pb-3">
                  <p className="text-xs text-slate-500 leading-relaxed">
                    These tools run on your computer. Follow the setup instructions for each one, then paste the connection address here.
                  </p>
                </div>
                <div className="flex-1 overflow-y-auto px-5 pb-5 space-y-2">
                  {filteredDirectory.length === 0 && (
                    <p className="text-sm text-slate-500 text-center py-6">No servers match your search.</p>
                  )}
                  {filteredDirectory.map((entry) => {
                    const added = isServerAdded(entry.name);
                    const isExpanded = expandedEntry === entry.name;
                    return (
                      <div
                        key={entry.name}
                        className="bg-slate-100 dark:bg-slate-800/50 rounded-lg border border-slate-200 dark:border-slate-700/50 hover:border-slate-600 transition-colors"
                      >
                        <div
                          className="flex items-center gap-3 px-3 py-2.5 cursor-pointer"
                          onClick={() => setExpandedEntry(isExpanded ? null : entry.name)}
                        >
                          <div className="w-8 h-8 rounded-lg bg-slate-100/60 dark:bg-slate-700/60 flex items-center justify-center flex-shrink-0">
                            <Icon name={entry.icon} size={18} className="text-slate-700 dark:text-slate-300" />
                          </div>
                          <div className="flex-1 min-w-0">
                            <p className="text-sm text-slate-800 dark:text-slate-200 font-medium">{entry.name}</p>
                            <p className="text-xs text-slate-500">{entry.description}</p>
                          </div>
                          <Icon name={isExpanded ? 'expand_less' : 'expand_more'} size={20} className="text-slate-500 flex-shrink-0" />
                        </div>
                        {isExpanded && (
                          <div className="px-3 pb-3 space-y-2.5">
                            <div className="border-t border-slate-200 dark:border-slate-700/50 pt-2.5" />
                            <div>
                              <p className="text-xs text-slate-600 dark:text-slate-400 mb-1">Package</p>
                              <code className="text-xs text-blue-600 dark:text-blue-400 bg-blue-50 dark:bg-slate-900/80 px-2 py-1 rounded font-mono block break-all">{entry.npmPackage}</code>
                            </div>
                            <div>
                              <p className="text-xs text-slate-600 dark:text-slate-400 mb-1">Setup command</p>
                              <div className="flex items-center gap-2">
                                <code className="text-xs text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-slate-900/80 px-2 py-1 rounded font-mono flex-1 break-all">{entry.setupCommand}</code>
                                <button
                                  onClick={(e) => { e.stopPropagation(); void copyTextSafely(entry.setupCommand); }}
                                  className="p-1 text-slate-500 hover:text-slate-900 dark:hover:text-white transition-colors flex-shrink-0"
                                  title="Copy command"
                                  aria-label="Copy command"
                                >
                                  <Icon name="content_copy" size={14} />
                                </button>
                              </div>
                            </div>
                            {entry.requiresAuth && entry.authHint && (
                              <div className="flex items-start gap-2 text-xs text-amber-600 dark:text-amber-400/80 bg-amber-50 dark:bg-amber-900/20 px-2 py-1.5 rounded">
                                <Icon name="key" size={14} className="flex-shrink-0 mt-0.5" />
                                <span>{entry.authHint}</span>
                              </div>
                            )}
                            {added ? (
                              <span className="flex items-center gap-1 text-xs text-green-600 dark:text-green-400">
                                <Icon name="check_circle" size={16} />
                                Already added
                              </span>
                            ) : (
                              <button
                                onClick={(e) => { e.stopPropagation(); handleSelectDirectoryServer(entry); }}
                                className="w-full px-3 py-1.5 bg-blue-600 hover:bg-blue-500 rounded-md text-xs font-medium text-white transition-colors"
                              >
                                Add
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
        </div>

        </div>}

        {/* Template Editor Modal */}
        {editorOpen && (
          <TemplateEditorModal
            initial={editorInitial}
            isNew={editorIsNew}
            promptTemplate={editorPromptTemplate}
            templateId={editorTemplateId}
            source={editorSource}
            aliases={editorAliases}
            userInputs={editorUserInputs}
            declaredMcps={editorDeclaredMcps}
            declaredSkills={editorDeclaredSkills}
            workspaceMcps={mcpServers.filter((s) => s.enabled).map((s) => s.name)}
            onSpawn={(t, userMessage) => {
              // If the user typed a message, use it as the prompt. Otherwise
              // fall back to the template description so the agent has context.
              const prompt = userMessage.trim() || t.description;
              handleSpawn(
                agentSlug(t.name),
                prompt,
                t.model,
                t.budget,
                null,
                editorBuiltInName || undefined,
              );
              setEditorOpen(false);
            }}
            onSave={(t) => {
              addCustomTemplate(t);
              setEditorOpen(false);
            }}
            onCancel={() => setEditorOpen(false)}
            onDescriptionSaved={() => {
              // Refresh both persona-backed and user-created template lists so
              // the card under the modal picks up the new description. Custom
              // templates come from fetchUserTemplates, shipped ones from
              // fetchPersonaTemplates, so we run both to be safe.
              fetchPersonaTemplates();
              fetchUserTemplates();
            }}
          />
        )}
        </div>
      </PageShell>

      {/* Transcript viewer modal */}
      {transcriptModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={(e) => { if (e.target === e.currentTarget) setTranscriptModal(null); }}
        >
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-3xl max-h-[85vh] flex flex-col shadow-2xl">
            <div className="flex items-center justify-between px-6 py-4 border-b border-slate-200 dark:border-slate-800">
              <div className="flex items-center gap-2 min-w-0">
                <Icon name="description" className="text-blue-600 dark:text-blue-400" size={20} />
                <span className="text-slate-900 dark:text-white font-semibold truncate">{transcriptModal.name}</span>
                <span className="text-xs text-slate-500">transcript</span>
              </div>
              <button
                onClick={() => setTranscriptModal(null)}
                className="text-slate-500 hover:text-slate-900 dark:hover:text-white transition-colors"
                aria-label="Close transcript"
              >
                <Icon name="close" size={20} />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto px-6 py-4">
              {transcriptModal.loading ? (
                <div className="flex items-center gap-2 text-slate-600 dark:text-slate-400 text-sm" role="status" aria-label="Loading transcript">
                  <div className="w-4 h-4 border-2 border-slate-600 border-t-blue-400 rounded-full animate-spin motion-reduce:animate-none" />
                  Loading transcript...
                </div>
              ) : transcriptModal.error ? (
                <div className="space-y-3" data-testid="transcript-error">
                  <p className="text-slate-600 dark:text-slate-400 text-sm">{transcriptModal.error}</p>
                  {transcriptModal.retryable && (
                    <button
                      onClick={() => openTranscript(transcriptModal.name)}
                      className="px-3 py-1.5 text-xs bg-slate-200 dark:bg-slate-700 hover:bg-slate-300 dark:hover:bg-slate-600 text-slate-900 dark:text-white rounded-lg transition-colors"
                    >
                      Retry
                    </button>
                  )}
                </div>
              ) : (
                <TranscriptContent content={transcriptModal.content} />
              )}
            </div>
          </div>
        </div>
      )}
      <HandoffRuntimeModal
        isOpen={handoffTarget !== null}
        onClose={() => setHandoffTarget(null)}
        agentName={handoffTarget?.agentName}
        taskId={handoffTarget?.taskId}
        currentModel={handoffTarget?.currentModel}
        sourceStillRunning={handoffTarget?.stillRunning}
        onHandedOff={() => {
          fetchAgents();
        }}
      />
      <ConfirmModal {...confirmProps} />
    </>
  );
}
