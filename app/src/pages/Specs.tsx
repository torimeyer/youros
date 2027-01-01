import { specPreviewLine } from "../lib/specPreview";
import { useState, useEffect, useRef } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import PageShell from "../components/PageShell";
import Icon from "../components/Icon";
import SpecTemplateDetailsModal, {
  type SpecTemplateDetailsValues,
} from "../components/SpecTemplateDetailsModal";
import { api, ApiError } from "../lib/api";
import { useHostPlatformCopy } from "../lib/hostPlatformCopy";
import ConfirmModal from "../components/ConfirmModal";
import { formatRelative } from "../lib/time";
import { reportError } from '../lib/reportError';
import {
  buildSpec,
  isStalePlanBuildError,
  previewBuildSpec,
  type BuildStagePreview,
} from "../lib/spawn";
import { NeedsClarityChip, type ReadinessCheck } from "../components/NeedsClarityChip";
import { SpecReview } from "../components/SpecReview";
import { ClaimSourceChip } from "../components/ClaimSourceChip";
import { SpawnAgentModal } from "../components/SpawnAgentModal";
import { onSpecsChange, bumpAgents, bumpTasks } from "../lib/sidebarBus";
import { useAppStore } from "../stores/app";
import { Button, EmptyState, ErrorBanner, PageHeader, PageExplainer, FilterTabs } from "../components/ui";
import { SpecDriveSync } from "../components/SpecDriveSync";
import SpecWizard from "../components/SpecWizard";
import ReceiptPanel from "../components/ReceiptPanel";
import { copyTextSafely, encodeDocUrlPath } from "../lib/platform";
import { normalizeReviewRecord, type ReviewRecord } from "../components/ReviewGate";
import SpecDeliveryPanel, { type SpecNextStep } from "../components/SpecDeliveryPanel";
import DamagedFilesNotice from "../components/DamagedFilesNotice";
import { downloadAuthenticatedExport } from "../components/ExportButton";
import { isDemoMode } from "../lib/demoMode";
import { privacyEpoch } from "../lib/privacyEpoch";
import { usePrivacyEpoch } from "../hooks/usePrivacyEpoch";
import { usePageRefresh } from "../hooks/usePullToRefresh";

// --- Data types ---

interface TaskSummary {
  total: number;
  open: number;
  closed: number;
}

interface AcceptanceCriterion {
  text: string;
  checked: boolean;
}

interface LinkedTask {
  id: string;
  title: string;
  status: "open" | "closed";
  assigned_agent?: string | null;
  agent_status?: string | null;
  review_state?: string | null;
}

const BUILDER_READY_FOR_RECEIPT_STATUSES = new Set([
  "completed",
  "done",
  "reviewing",
  "revising",
  "approved",
  "needs_you",
  "merged",
]);

interface Spec {
  path: string;
  filename: string;
  title: string;
  spec_id?: string;
  journey_id?: string;
  journey_complete?: string;
  status: "draft" | "ready" | "in-progress" | "complete";
  created_at: string;
  promoted_at: string;
  body: string;
  task_summary?: TaskSummary;
  acceptance_criteria?: AcceptanceCriterion[];
  task_ids?: string[];
  clear_to_build?: boolean;
  clear_to_build_checks?: ReadinessCheck[];
  needs_clarity?: boolean;
  effective_status?: string;
  stage?: "draft" | "ready" | "in_progress";
  husk?: boolean;
  husk_reason?: string;
  missing_files?: string[];
  open_linked_needles?: string[];
  updated_at_ms?: number;
  last_promote_attempt_ms?: number;
  last_promote_error?: string | null;
  is_promoted?: boolean;
  no_ac_needed?: boolean;
  // →2959: attached by GET /api/specs (→2955) when a spec marked done still
  // has unchecked boxes in its file. status_warning is a ready-to-show
  // plain-language sentence; ac_open_count is the number of open boxes.
  ac_open_count?: number;
  status_warning?: string;
  project_id?: string;
  repo_path?: string;
  target_branch?: string;
  spec_revision?: number;
  delivery_state?: string;
  receipt_count?: number;
  active_handoff_tokens_count?: number;
  type?: string;
  suggested_workflow_id?: string | null;
  workflow_id?: string | null;
  workflow?: PlanWorkflowTemplate | null;
  workflow_version?: number;
  workflow_run_mode?: "one_stage_at_a_time" | "until_done";
  allowed_files?: string[];
}

interface PlanWorkflowStage {
  id: string;
  name: string;
  role?: string;
  provider?: string;
  files?: string[];
  reviewer?: string;
  approvals?: string[];
  required_human_approval?: boolean;
}

interface PlanWorkflowTemplate {
  id: string;
  name: string;
  version?: number;
  stages: PlanWorkflowStage[];
  custom_instructions?: string;
}

interface PlanWorkflowTemplatesResponse {
  workflows?: PlanWorkflowTemplate[];
  templates?: PlanWorkflowTemplate[];
}

const BUILTIN_PLAN_WORKFLOWS: PlanWorkflowTemplate[] = [
  {
    id: "quick_change",
    name: "Quick change",
    version: 1,
    stages: [
      { id: "implement", name: "Implement", role: "implement", provider: "claude", reviewer: "Independent reviewer", approvals: [] },
      { id: "test", name: "Test", role: "verify", provider: "claude", reviewer: "None", approvals: [] },
      { id: "review", name: "Review", role: "review", provider: "codex", reviewer: "Codex", approvals: ["Final acceptance"], required_human_approval: true },
    ],
  },
  {
    id: "fix_a_bug",
    name: "Fix a bug",
    version: 1,
    stages: [
      { id: "reproduce", name: "Reproduce", role: "verify", provider: "claude", reviewer: "None", approvals: [] },
      { id: "diagnose", name: "Diagnose", role: "research", provider: "claude", reviewer: "None", approvals: [] },
      { id: "fix", name: "Fix", role: "implement", provider: "claude", reviewer: "Independent reviewer", approvals: [] },
      { id: "regression_test", name: "Regression test", role: "verify", provider: "claude", reviewer: "None", approvals: [] },
      { id: "review", name: "Review", role: "review", provider: "codex", reviewer: "Codex", approvals: ["Final acceptance"], required_human_approval: true },
    ],
  },
  {
    id: "feature_development",
    name: "Feature development",
    version: 1,
    stages: [
      { id: "research", name: "Research", role: "research", provider: "gemini", reviewer: "None", approvals: [] },
      { id: "plan", name: "Plan", role: "plan", provider: "claude", reviewer: "Human", approvals: ["Approve scope"], required_human_approval: true },
      { id: "implement", name: "Implement", role: "implement", provider: "claude", reviewer: "Codex", approvals: [] },
      { id: "verify", name: "Verify", role: "verify", provider: "claude", reviewer: "None", approvals: [] },
      { id: "review", name: "Review", role: "review", provider: "codex", reviewer: "Codex", approvals: ["Final acceptance"], required_human_approval: true },
    ],
  },
  {
    id: "research",
    name: "Research",
    version: 1,
    stages: [
      { id: "investigate", name: "Investigate", role: "research", provider: "gemini", reviewer: "None", approvals: [] },
      { id: "compare", name: "Compare", role: "research", provider: "claude", reviewer: "None", approvals: [] },
      { id: "validate", name: "Validate", role: "verify", provider: "codex", reviewer: "Codex", approvals: [] },
      { id: "recommend", name: "Recommend", role: "plan", provider: "claude", reviewer: "Human", approvals: ["Final acceptance"], required_human_approval: true },
    ],
  },
  {
    id: "release_readiness",
    name: "Release readiness",
    version: 1,
    stages: [
      { id: "audit", name: "Audit", role: "research", provider: "codex", reviewer: "Codex", approvals: [] },
      { id: "test", name: "Test", role: "verify", provider: "claude", reviewer: "None", approvals: [] },
      { id: "verify", name: "Verify", role: "verify", provider: "claude", reviewer: "None", approvals: [] },
      { id: "approve", name: "Approve", role: "approve", provider: "claude", reviewer: "Human", approvals: ["Human release approval"], required_human_approval: true },
    ],
  },
];

function formatProviderDisplayName(raw?: string | null): string {
  const norm = (raw || "").trim().toLowerCase();
  if (norm === "claude" || norm === "anthropic") return "Claude";
  if (norm === "codex" || norm === "openai") return "Codex";
  if (norm === "gemini" || norm === "google") return "Gemini";
  if (!norm || norm === "settings") return "Settings default";
  return raw!.trim();
}

function generateClientRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `build-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function findFlaggedReusePatterns(instructions: string): string[] {
  if (!instructions.trim()) return [];
  const flags: string[] = [];
  if (/(?:\/Users\/|\/home\/|\/private\/|\/var\/folders\/|~\/|[A-Za-z]:\\)/.test(instructions)) {
    flags.push("Folder path");
  }
  if (/https?:\/\/\S+/i.test(instructions)) {
    flags.push("Web or local address");
  }
  if (
    /\b(?:sk-[A-Za-z0-9_-]+|yos_[A-Za-z0-9_-]+|AIza[A-Za-z0-9_-]+|gh[pousr]_[A-Za-z0-9_]+|Bearer\s+\S+)\b/i.test(
      instructions
    )
  ) {
    flags.push("Possible key or token");
  }
  return flags;
}

function buildRunLimitsPayload(input: {
  maxStarts: number;
  maxRepairs: number;
  maxMinutes: number;
  usePaidKey: boolean;
  maxSpendUsd: number;
}): Record<string, unknown> {
  return {
    max_agent_starts: input.maxStarts,
    max_repair_rounds: input.maxRepairs,
    max_minutes: input.maxMinutes,
    billing_mode: input.usePaidKey ? "paid_key" : "subscription",
    allow_paid_key: input.usePaidKey,
    max_spend_usd: input.usePaidKey ? input.maxSpendUsd : 0,
    worktree_only: true,
    separate_human_approvals: [
      "plan_start",
      "sensitive_action",
      "final_result",
    ],
  };
}

function extractServerLimitsDigest(
  preview:
    | { limits_summary?: { summary_digest?: unknown; digest?: unknown } }
    | null
    | undefined
): string | null {
  const summary = preview?.limits_summary;
  if (!summary || typeof summary !== "object") return null;
  const candidate =
    typeof summary.summary_digest === "string"
      ? summary.summary_digest.trim()
      : typeof summary.digest === "string"
        ? summary.digest.trim()
        : "";
  return candidate.length > 0 ? candidate : null;
}

interface PlanCandidate {
  filename?: string;
  name?: string;
  path: string;
  title?: string;
  created_at?: string;
  modified_at?: string;
  updated_at?: string;
  already_tracked_spec_id?: string | null;
  spec_id?: string | null;
  existing_spec_id?: string | null;
  already_tracked?: boolean;
  body?: string;
  preview?: string;
  source?: string;
  plan_type?: string;
  kind?: string;
  category?: string;
  repo_name?: string | null;
  task_id?: string | null;
}

type PlanTypeFilter = "all" | "specs" | "task_plans" | "local_plans";
type PlanSortBy = "updated" | "created" | "alpha";
type DateGroupId = "today" | "yesterday" | "this_week" | "earlier";

const DATE_GROUP_ORDER: { id: DateGroupId; label: string }[] = [
  { id: "today", label: "Today" },
  { id: "yesterday", label: "Yesterday" },
  { id: "this_week", label: "This week" },
  { id: "earlier", label: "Earlier" },
];

export function cleanPreviewSnippet(raw: string): string {
  if (!raw) return "";
  return raw
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+\.\s+)+/, "")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/~~([^~]+)~~/g, "$1")
    .replace(/(^|\s)\*([^*\s][^*]*?)\*(?=\s|[.,;:!?]|$)/g, "$1$2")
    .replace(/[#`>]+/g, " ")
    .replace(/(?:~\/|\/|[a-zA-Z0-9_.-]+\/)[a-zA-Z0-9_./-]+\.[a-zA-Z0-9]{1,8}(?::\d+(?:-\d+)?)?/g, " ")
    .replace(/(?:~\/|\/(?:Users|home|var|tmp|etc|opt|workspace)\/)[^\s,.;:!?)]+/g, " ")
    .replace(/\s+/g, " ")
    .replace(/\s+([.,;:!?])/g, "$1")
    .trim();
}

function getDateGroupId(timestampMs: number, now: Date = new Date()): DateGroupId {
  if (!Number.isFinite(timestampMs) || timestampMs <= 0) return "earlier";
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const yesterdayStart = todayStart - 24 * 60 * 60 * 1000;
  const thisWeekStart = todayStart - 6 * 24 * 60 * 60 * 1000;
  if (timestampMs >= todayStart) return "today";
  if (timestampMs >= yesterdayStart) return "yesterday";
  if (timestampMs >= thisWeekStart) return "this_week";
  return "earlier";
}

function getPlanCategory(plan: PlanCandidate): "task_plan" | "local_plan" {
  const hint = (plan.plan_type || plan.kind || plan.category || plan.source || "").toLowerCase();
  if (hint.includes("task") || hint.includes("transcript")) return "task_plan";
  if (hint.includes("local") || hint.includes("repo") || hint.includes("home")) return "local_plan";
  const normalizedPath = (plan.path || "").replace(/\\/g, "/");
  if (
    normalizedPath.includes("transcripts/plan-") ||
    (normalizedPath.includes("/transcripts/") && (plan.filename || "").startsWith("plan-"))
  ) {
    return "task_plan";
  }
  return "local_plan";
}

function PlanTypeIcon({ kind }: { kind: "spec" | "task_plan" | "local_plan" }) {
  if (kind === "spec") {
    return (
      <span
        className="inline-flex items-center justify-center flex-shrink-0 text-pink-500 dark:text-[#F472B6]"
        title="Spec"
        aria-label="Spec"
        data-testid="plan-type-icon-spec"
      >
        <Icon name="fact_check" size={16} />
      </span>
    );
  }
  if (kind === "task_plan") {
    return (
      <span
        className="inline-flex items-center justify-center flex-shrink-0 text-purple-500 dark:text-[#A78BFA]"
        title="Task plan"
        aria-label="Task plan"
        data-testid="plan-type-icon-task_plan"
      >
        <Icon name="account_tree" size={16} />
      </span>
    );
  }
  return (
    <span
      className="inline-flex items-center justify-center flex-shrink-0 text-slate-400 dark:text-[#94A3B8]"
      title="Local plan"
      aria-label="Local plan"
      data-testid="plan-type-icon-local_plan"
    >
      <Icon name="description" size={16} />
    </span>
  );
}

interface SpecPlansResponse {
  plans?: PlanCandidate[];
  task_plans?: PlanCandidate[];
  total_plans?: number;
  total_local_plans?: number;
  total_task_plans?: number;
  truncated_count?: number;
}

function getRepoBasename(repoPath?: string): string {
  if (!repoPath) return "";
  const cleaned = repoPath.trim().replace(/\/+$/, "");
  if (!cleaned) return "";
  const parts = cleaned.split("/");
  return parts[parts.length - 1] || cleaned;
}

interface SpecsResponse {
  docs: Spec[];
}

interface SpecTemplate {
  id: string;
  name: string;
  description: string;
  icon: string;
  goal_markdown?: string;
  acceptance_criteria?: string[];
  tasks?: string[];
  produces_doc?: boolean;
}

interface SpecTemplatesResponse {
  templates: SpecTemplate[];
}

interface SpecClaim {
  agent: string;
  source: string;
  started_at: string;
  task_ids: string[];
}

interface SpecTasksResponse {
  tasks: LinkedTask[];
  claims?: SpecClaim[];
}


// Note: the response shape from /specs/{path}/build is now typed inside
// lib/spawn (BuildResult). Specs.tsx receives the BuildResult via
// buildSpec() rather than typing the raw response itself.

// →3107: canonical completed status synonyms across user and repo history.
const COMPLETED_STATUSES = new Set([
  "complete",
  "completed",
  "done",
  "shipped",
  "implemented",
  "closed",
  "archived",
]);

function isCompletedStatus(value?: string | null): boolean {
  if (!value) return false;
  return COMPLETED_STATUSES.has(value.trim().toLowerCase());
}

function getSpecSortTimeMs(doc: Spec): number {
  const promoted = doc.promoted_at ? Date.parse(doc.promoted_at) : NaN;
  if (Number.isFinite(promoted) && promoted > 0) return promoted;
  const created = doc.created_at ? Date.parse(doc.created_at) : NaN;
  if (Number.isFinite(created) && created > 0) return created;
  return doc.updated_at_ms ?? 0;
}

function getSpecUpdatedMs(doc: Spec): number {
  if (typeof doc.updated_at_ms === "number" && Number.isFinite(doc.updated_at_ms) && doc.updated_at_ms > 0) {
    return doc.updated_at_ms;
  }
  return getSpecSortTimeMs(doc);
}

function getSpecCreatedMs(doc: Spec): number {
  const created = doc.created_at ? Date.parse(doc.created_at) : NaN;
  if (Number.isFinite(created) && created > 0) return created;
  return getSpecUpdatedMs(doc);
}

function getPlanUpdatedMs(plan: PlanCandidate): number {
  const raw = plan.modified_at || plan.updated_at || plan.created_at || "";
  const parsed = raw ? Date.parse(raw) : NaN;
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
}

function getPlanCreatedMs(plan: PlanCandidate): number {
  const raw = plan.created_at || plan.modified_at || plan.updated_at || "";
  const parsed = raw ? Date.parse(raw) : NaN;
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
}

// Map legacy "spec" status to "ready" and all completed synonyms to "complete"
function normalizeStatus(status: string): Spec["status"] {
  if (isCompletedStatus(status)) return "complete";
  if (status === "spec") return "ready";
  // "building" is written to the spec frontmatter by build_spec() and by
  // spawn_agent when spec_id is set. compute_spec_status maps it to
  // "in-progress" when tasks exist, but normalizeStatus must also handle
  // it directly in case a future path returns "building" from the API. (→1420)
  if (status === "building" || status === "in_progress") return "in-progress";
  if (status === "draft" || status === "ready" || status === "in-progress") {
    return status;
  }
  return "draft";
}

// Single source of truth for backend-status to user-facing label.
// Backend uses: draft, spec (legacy), ready, in-progress, building, complete
// (plus completed/done/shipped/implemented/closed/archived synonyms).
// User-facing labels: Draft, Ready, Building, Done.
export function displayStatus(backendStatus: string): "Draft" | "Ready" | "Building" | "Done" {
  if (isCompletedStatus(backendStatus)) return "Done";
  if (backendStatus === "in-progress" || backendStatus === "in_progress" || backendStatus === "building") {
    return "Building";
  }
  if (backendStatus === "ready" || backendStatus === "spec") return "Ready";
  return "Draft";
}

// →2624: "complete" is no longer a tab. Done specs render behind the
// history button instead of a Done filter pill.
type StageFilter = "all" | "draft" | "ready" | "in_progress";

function getDocStage(doc: Spec): string {
  if (
    isCompletedStatus(doc.status) ||
    isCompletedStatus(doc.effective_status) ||
    isCompletedStatus(doc.stage)
  ) {
    return "complete";
  }
  if (doc.stage) return doc.stage;
  const s = doc.status;
  if (s === "in-progress") return "in_progress";
  if (s === "ready") return "ready";
  return "draft";
}

const STAGE_CHIP_STYLES: Record<string, { bg: string; text: string; label: string }> = {
  draft:       { bg: "bg-slate-500/20",  text: "text-slate-600 dark:text-slate-400",  label: "Draft" },
  ready:       { bg: "bg-blue-500/20",   text: "text-blue-600 dark:text-blue-400",   label: "Ready" },
  in_progress: { bg: "bg-purple-500/20", text: "text-purple-600 dark:text-purple-400", label: "In Progress" },
  complete:    { bg: "bg-green-500/20",  text: "text-green-600 dark:text-green-400",  label: "Done" },
};

function StageChip({ stage, title }: { stage: string; title?: string }) {
  const style = STAGE_CHIP_STYLES[stage] ?? STAGE_CHIP_STYLES.draft;
  return (
    <span
      className={`inline-flex items-center justify-center text-center px-2 py-1 min-h-[20px] rounded-full text-xs font-medium ${style.bg} ${style.text}`}
      data-testid="stage-chip"
      title={title}
    >
      {style.label}
    </span>
  );
}


// --- Simple markdown body renderer ---

export function SpecBody({ body }: { body: string }) {
  // Render markdown body as simple formatted text.
  // Splits on headings and renders paragraphs, bold, inline code, lists, fenced code blocks, and GFM pipe tables.
  const lines = body.split("\n");
  const elements: React.ReactNode[] = [];
  let key = 0;
  let inCodeBlock = false;
  const codeLines: string[] = [];
  const tableLines: string[] = [];

  const flushCodeBlock = () => {
    elements.push(
      <pre
        key={key++}
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded p-3 my-2 overflow-x-auto font-mono text-xs text-slate-800 dark:text-slate-200 whitespace-pre"
      >
        <code>{codeLines.join("\n")}</code>
      </pre>
    );
    codeLines.length = 0;
  };

  const isSeparatorRow = (row: string) =>
    /^\|[\s:]*[-:]+[\s:]*(\|[\s:]*[-:]+[\s:]*)*\|?\s*$/.test(row);

  const parseTableCells = (row: string): string[] => {
    const inner = row.replace(/^\|/, "").replace(/\|$/, "");
    return inner.split("|").map((c) => c.trim());
  };

  const flushTable = () => {
    if (tableLines.length === 0) return;
    const sepIdx = tableLines.findIndex(isSeparatorRow);
    const headerLines = sepIdx > 0 ? tableLines.slice(0, sepIdx) : [];
    const bodyLines = sepIdx >= 0 ? tableLines.slice(sepIdx + 1) : tableLines;
    elements.push(
      <div key={key++} className="overflow-x-auto my-2">
        <table className="text-xs text-slate-300 border-collapse w-full">
          {headerLines.length > 0 && (
            <thead>
              {headerLines.map((row, ri) => (
                <tr key={ri} className="border-b border-slate-700">
                  {parseTableCells(row).map((cell, ci) => (
                    <th key={ci} className="px-2 py-1 text-left font-semibold text-slate-200">
                      {renderInline(cell)}
                    </th>
                  ))}
                </tr>
              ))}
            </thead>
          )}
          <tbody>
            {bodyLines.map((row, ri) => (
              <tr key={ri} className="border-b border-slate-800">
                {parseTableCells(row).map((cell, ci) => (
                  <td key={ci} className="px-2 py-1">
                    {renderInline(cell)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
    tableLines.length = 0;
  };

  for (const line of lines) {
    // Fenced code block boundary (``` with optional language tag)
    if (line.trimStart().startsWith("```")) {
      flushTable();
      if (!inCodeBlock) {
        inCodeBlock = true;
      } else {
        inCodeBlock = false;
        flushCodeBlock();
      }
      continue;
    }

    if (inCodeBlock) {
      // Preserve exact line content (no trimming) so ASCII art stays aligned
      codeLines.push(line);
      continue;
    }

    const trimmed = line.trimStart();

    // GFM pipe table rows
    if (trimmed.startsWith("|")) {
      tableLines.push(trimmed);
      continue;
    }

    flushTable();

    if (trimmed.startsWith("### ")) {
      elements.push(
        <h4 key={key++} className="text-xs font-semibold text-slate-800 dark:text-slate-200 mt-2 mb-0.5">
          {trimmed.slice(4)}
        </h4>
      );
    } else if (trimmed.startsWith("## ")) {
      elements.push(
        <h3 key={key++} className="text-sm font-semibold text-slate-900 dark:text-white mt-3 mb-1">
          {trimmed.slice(3)}
        </h3>
      );
    } else if (trimmed.startsWith("# ")) {
      elements.push(
        <h2 key={key++} className="text-base font-bold text-slate-900 dark:text-white mt-3 mb-1">
          {trimmed.slice(2)}
        </h2>
      );
    } else if (trimmed.startsWith("- [ ] ") || trimmed.startsWith("- [x] ")) {
      // skip acceptance criteria lines here, they are rendered in a dedicated section
      continue;
    } else if (trimmed.startsWith("- ")) {
      elements.push(
        <li key={key++} className="text-sm text-slate-700 dark:text-slate-300 ml-4 list-disc">
          {renderInline(trimmed.slice(2))}
        </li>
      );
    } else if (trimmed === "") {
      elements.push(<div key={key++} className="h-2" />);
    } else {
      elements.push(
        <p key={key++} className="text-sm text-slate-700 dark:text-slate-300">
          {renderInline(trimmed)}
        </p>
      );
    }
  }

  // Flush any trailing table or unclosed code block
  flushTable();
  if (inCodeBlock && codeLines.length > 0) {
    flushCodeBlock();
  }

  // break-words (overflow-wrap) is inherited, so setting it once on the root
  // covers every paragraph, list item, and inline code child (→2554).
  return <div className="space-y-0.5 break-words">{elements}</div>;
}

/** Render inline markdown: **bold**, `code` */
function renderInline(text: string): React.ReactNode {
  const parts = text.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g);
  return parts.map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={i} className="font-bold text-slate-900 dark:text-white">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code key={i} className="bg-slate-100 dark:bg-slate-800 px-1 py-0.5 rounded text-[11px] font-mono text-amber-700 dark:text-amber-300">
          {part.slice(1, -1)}
        </code>
      );
    }
    return part || null;
  });
}

// --- Acceptance criteria list (read-only status pills) ---
//
// Acceptance criteria render as colored status pills, not clickable
// checkboxes. A PM looking at a checkbox will try to click it, and
// flipping an AC by hand would drift from the real test outcome.
// Each pill shows a green filled circle when the criterion has been
// verified, or a hollow circle when it has not. A tooltip explains
// that the pill flips to green when Verify passes.

function AcceptanceCriteria({ criteria }: { criteria: AcceptanceCriterion[] }) {
  if (criteria.length === 0) {
    return (
      <div className="mt-6 text-xs text-slate-500 italic opacity-60" data-testid="no-criteria-message">
        No acceptance criteria yet.
      </div>
    );
  }
  return (
    <div className="mt-6" data-testid="acceptance-criteria">
      <h4 className="text-xs font-semibold text-slate-500 uppercase tracking-wider mb-3 flex items-center gap-1.5">
        Acceptance Criteria
        <span className="normal-case font-medium opacity-70">
          ({criteria.length} {criteria.length === 1 ? 'criterion' : 'criteria'})
        </span>
      </h4>
      <ul role="list" className="space-y-2">
        {criteria.map((c, i) => (
          <li key={i} className="flex items-start gap-2 text-sm">
            <span
              role="img"
              aria-label={c.checked ? "Done" : "Not done"}
              title="Acceptance criteria flip to green when Verify passes"
              data-testid="ac-status-pill"
              data-state={c.checked ? "done" : "not-done"}
              className={`mt-0.5 w-4 h-4 rounded-full flex-shrink-0 flex items-center justify-center ${
                c.checked
                  ? "bg-green-500 border border-green-500"
                  : "bg-transparent border border-slate-500"
              }`}
            />
            {/* min-w-0 lets this flex child shrink below the width of a long
                unbroken token so break-words can wrap it inside the card (→2554) */}
            <span className={`min-w-0 break-words ${c.checked ? "text-slate-500 line-through" : "text-slate-700 dark:text-slate-300"}`}>
              {c.text}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// --- Linked tasks list ---

function LinkedTasksList({
  tasks,
  building,
  onOpenAgent,
}: {
  tasks: LinkedTask[];
  building: boolean;
  onOpenAgent: (name: string) => void;
}) {
  if (tasks.length === 0) return null;
  const closedCount = tasks.filter((t) => t.status === "closed").length;
  return (
    <div className="mt-3" data-testid="linked-tasks">
      <div className="flex items-center justify-between mb-2">
        <h4 className="text-xs font-semibold text-slate-500 uppercase tracking-wider">
          Linked Tasks
        </h4>
        {building && (
          <span
            className="text-xs text-blue-700 dark:text-blue-300 font-medium"
            data-testid="build-progress-count"
          >
            🔨 {closedCount}/{tasks.length} built
          </span>
        )}
      </div>
      <ul className="space-y-1.5">
        {tasks.map((t) => {
          const isDone = t.status === "closed";
          const agent = t.assigned_agent || undefined;
          return (
            <li
              key={t.id}
              className="flex items-center gap-2 text-sm"
              data-testid="linked-task-row"
              data-task-status={t.status}
            >
              {isDone ? (
                <span
                  className="w-4 h-4 rounded-full bg-green-500/20 border border-green-500 flex items-center justify-center flex-shrink-0"
                  data-testid="task-done-check"
                >
                  <Icon name="check" className="text-green-600 dark:text-green-400" size={12} />
                </span>
              ) : building && agent ? (
                <span
                  className="w-4 h-4 flex items-center justify-center flex-shrink-0"
                  data-testid="task-building-spinner"
                >
                  <span className="block w-3 h-3 border-2 border-blue-400 border-t-transparent rounded-full animate-spin" />
                </span>
              ) : (
                <span
                  className={`w-2 h-2 rounded-full ml-1 flex-shrink-0 ${
                    isDone ? "bg-green-500" : "bg-blue-500"
                  }`}
                />
              )}
              <span className="text-slate-600 dark:text-slate-400 font-mono text-xs">{t.id}</span>
              <span
                className={
                  isDone ? "text-slate-500 line-through" : "text-slate-700 dark:text-slate-300"
                }
              >
                {t.title}
              </span>
              {building && !isDone && agent && (
                <span
                  className="text-xs text-blue-700 dark:text-blue-300"
                  data-testid="task-building-label"
                >
                  Building...
                </span>
              )}
              {agent && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenAgent(agent);
                  }}
                  className="ml-auto text-[11px] font-mono text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 hover:underline"
                  data-testid="task-agent-link"
                  title={`Open ${agent} in Agents tab`}
                >
                  {isDone ? `by: ${agent}` : agent}
                </button>
              )}
              {isDone && !agent && (
                <span className="text-xs text-green-500 ml-auto">Done</span>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// --- Main page ---

const SPECS_ONBOARDING_KEY = "specs-onboarding-dismissed";

const SPECS_CACHE_KEY = 'myos.specsCache.v1'

const CACHE_PLACE_KEY = 'myos.plansCachePlace.v1'

/** The open project, or null while yourOS does not know it yet. */
function openProjectName(): string | null {
  const { activeRepoPath, hydrated } = useAppStore.getState()
  return activeRepoPath ?? (hydrated ? 'the usual workspace' : null)
}

/** True only when the saved lists are known to belong to the open project. */
function cacheIsForThisProject(): boolean {
  try {
    const open = openProjectName()
    return open !== null && window.localStorage.getItem(CACHE_PLACE_KEY) === open
  } catch { return false }
}

/**
 * The two lists share one note of whose they are, so they always change
 * together. False means whose list this is is not known, so do not save it.
 */
function claimCacheForThisProject(): boolean {
  const open = openProjectName()
  if (open === null) return false
  if (!cacheIsForThisProject()) {
    window.localStorage.removeItem(SPECS_CACHE_KEY)
    window.localStorage.removeItem(PLANS_CACHE_KEY)
    window.localStorage.setItem(CACHE_PLACE_KEY, open)
  }
  return true
}

/** Where a list came from. An answer that arrives after a switch is dropped. */
function currentPlace(): string {
  return `${privacyEpoch()}|${useAppStore.getState().activeRepoPath ?? ''}`
}

function readSpecsCache(): Spec[] {
  if (isDemoMode() || !cacheIsForThisProject()) return []
  try {
    if (typeof window === 'undefined' || !window.localStorage) return []
    const raw = window.localStorage.getItem(SPECS_CACHE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    return Array.isArray(parsed) ? (parsed as Spec[]) : []
  } catch { return [] }
}

function writeSpecsCache(docs: Spec[]): void {
  if (isDemoMode()) return
  try {
    if (typeof window === 'undefined' || !window.localStorage) return
    if (!claimCacheForThisProject()) return
    window.localStorage.setItem(SPECS_CACHE_KEY, JSON.stringify(docs))
  } catch { /* quota errors are not fatal */ }
}

const PLANS_CACHE_KEY = 'myos.planListCache.v1'

/** The last plan list, so the page opens with it at once and then refreshes. */
function readPlansCache(): PlanCandidate[] {
  if (isDemoMode() || !cacheIsForThisProject()) return []
  try {
    const parsed = JSON.parse(window.localStorage.getItem(PLANS_CACHE_KEY) ?? '[]')
    return Array.isArray(parsed) ? (parsed as PlanCandidate[]) : []
  } catch { return [] }
}

function writePlansCache(plans: PlanCandidate[]): void {
  if (isDemoMode()) return
  try {
    // The full text of every plan is far too big to keep here.
    const list = plans.map(({ body, ...plan }) => ({ ...plan, preview: plan.preview || (body ? specPreviewLine(body) : undefined) }))
    if (!claimCacheForThisProject()) return
    window.localStorage.setItem(PLANS_CACHE_KEY, JSON.stringify(list))
  } catch { /* quota errors are not fatal */ }
}

/**
 * Another project, another computer, or Demo Mode gets a page of its own. Lists,
 * a plan being edited or imported, and a delete that can still be undone all
 * belong to where they came from.
 */
export default function Specs(props: { embedded?: boolean } = {}) {
  const epoch = usePrivacyEpoch();
  const project = useAppStore((s) => s.activeRepoPath);
  // Learning the project's name for the first time is not a switch.
  const [place, setPlace] = useState({ epoch, project, page: 0 });
  if (place.epoch !== epoch || place.project !== project) {
    const switched = place.epoch !== epoch || place.project !== null;
    setPlace({ epoch, project, page: place.page + (switched ? 1 : 0) });
  }
  return <PlansOfOnePlace key={place.page} {...props} />;
}

function PlansOfOnePlace({ embedded }: { embedded?: boolean }) {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const focusParam = searchParams.get("focus");
  const specRowRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const hasScrolledForFocusRef = useRef<string | null>(null);
  const [planTypeFilter, setPlanTypeFilter] = useState<PlanTypeFilter>("all");
  const [stageFilter, setStageFilter] = useState<StageFilter>("all");
  // →2624: done specs live behind the history button, not in the tabs.
  const [showHistory, setShowHistory] = useState(false);
  const [spawnAgentSpec, setSpawnAgentSpec] = useState<{ path: string; title: string; checks?: ReadinessCheck[] } | null>(null);
  const [docs, setDocs] = useState<Spec[]>(() => readSpecsCache());
  const [externalPlans, setExternalPlans] = useState<PlanCandidate[]>(readPlansCache);
  const [trackingPlanPath, setTrackingPlanPath] = useState<string | null>(null);
  // Pending specs that were optimistically navigated here from
  // FilePreviewPane's "Make spec" click. The skeleton rows render in the
  // "all" and "drafts" tabs so the user sees motion the instant they
  // arrive, without waiting for backend AC generation (3-12 seconds on
  // Haiku). The cleanup effect below removes a pending row once the real
  // spec appears in docs.
  const pendingSpecsMap = useAppStore((s) => s.pendingSpecs);
  const removePendingSpec = useAppStore((s) => s.removePendingSpec);
  // →2601: cross-route chat pre-fill, the same mechanism the What's Next
  // action buttons use (ChatPanel consumes chatPrefill into its input).
  const setChatPrefill = useAppStore((s) => s.setChatPrefill);
  const setChatOpen = useAppStore((s) => s.setChatOpen);

  // →2601: "Resume from end" on a completed spec pre-loads the last step's
  // output into chat. The journey feed's spec_journey_complete event names
  // the agent that ran the final step; its transcript tail is that output.
  const handleResumeFromEnd = async (doc: Spec) => {
    let prefill = `Resume from the end of "${doc.title}" (${doc.path}). The build is complete; pick up from the last step.`;
    try {
      if (doc.journey_id) {
        const res = await api.get<{ events: { event: string; label: string; detail: string; timestamp: string }[] }>(
          `/activity?last=200&journey_id=${encodeURIComponent(doc.journey_id)}`
        );
        const events = res.events || []; // newest first
        const last = events[0];
        const doneEvent = events.find((e) => e.event === "spec_journey_complete");
        const agentMatch = doneEvent ? /last_agent=([\w.-]+)/.exec(doneEvent.detail || "") : null;
        let output = "";
        if (agentMatch) {
          try {
            const tail = await api.get<{ lines: string[] }>(
              `/agents/${encodeURIComponent(agentMatch[1])}/transcript-tail?lines=40`
            );
            output = (tail.lines || []).join("\n").trim();
          } catch { /* transcript gone; the event summary below still works */ }
        }
        if (last) {
          prefill =
            `Resume from the end of "${doc.title}". Last step: ${last.label}` +
            (last.detail ? ` (${last.detail})` : "") +
            (output ? `\n\nLast step output:\n${output}` : "") +
            `\n\nContinue from here.`;
        }
      }
    } catch { /* keep the fallback message */ }
    setChatPrefill(prefill);
    setChatOpen(true);
  };
  const [message, setMessage] = useState("");
  const [messageType, setMessageType] = useState<"success" | "error">("success");
  const [decomposeToast, setDecomposeToast] = useState<{ count: number } | null>(null);
  // decomposeError UI stays for future use when build-time decompose failures
  // surface a dedicated banner. Wave 2 removed the setter since no user
  // action calls decompose directly anymore.
  const [decomposeError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [expandedPath, setExpandedPath] = useState<string | null>(null);
  const [linkedTasks, setLinkedTasks] = useState<Record<string, LinkedTask[]>>({});
  const [specAgentReviews, setSpecAgentReviews] = useState<Record<string, ReviewRecord | null>>({});
  const [claimsMap, setClaimsMap] = useState<Record<string, SpecClaim[]>>({});
  const [buildingSpec, setBuildingSpec] = useState<string | null>(null);
  // Set when yourOS cannot tell how the last Build of a plan ended.
  const [unclearBuild, setUnclearBuild] = useState<{ path: string; message: string } | null>(null);
  const [promotingPath, setPromotingPath] = useState<string | null>(null);
  const [promoteStatus, setPromoteStatus] = useState<Record<string, { tried: number, error: string | null, ok: boolean }>>({});
  const [buildResult, setBuildResult] = useState<
    Record<
      string,
      {
        agents: string[];
        message: string;
        has_unchecked_acs?: boolean;
        journey_id?: string;
        built_at?: string;
        requested_provider?: string;
        actual_provider?: string;
        provider_switch_reason?: string;
      }
    >
  >({});
  const pendingBuildRequestIdsRef = useRef<Record<string, string>>({});
  const [nextStepByPath, setNextStepByPath] = useState<Record<string, SpecNextStep | null>>({});
  const [remotePermission, setRemotePermission] = useState<string | null>(null);
  const hostCopy = useHostPlatformCopy();
  const isReadOnlyPhone =
    remotePermission === "view" || remotePermission === "interact";

  const [planWorkflows, setPlanWorkflows] = useState<PlanWorkflowTemplate[]>(BUILTIN_PLAN_WORKFLOWS);
  const [planWorkflowOverrides, setPlanWorkflowOverrides] = useState<
    Record<
      string,
      {
        workflowId?: string | null;
        customWorkflow?: PlanWorkflowTemplate | null;
        runMode?: "one_stage_at_a_time" | "until_done";
        dismissedSuggestion?: boolean;
      }
    >
  >({});
  const [expandedWorkflowPaths, setExpandedWorkflowPaths] = useState<Record<string, boolean>>({});
  const [changingWorkflowPath, setChangingWorkflowPath] = useState<string | null>(null);
  const [editingWorkflowPath, setEditingWorkflowPath] = useState<string | null>(null);
  type PlanLimitsSummary = {
    summary_digest?: string;
    digest?: string;
    max_starts?: number;
    max_repair_rounds_per_finding?: number;
    max_active_minutes?: number;
    billing_mode?: string;
    max_spend_usd?: number;
    can_bound_cost?: boolean;
    unattended_allowed?: boolean;
  };
  type PlanStagePreview = BuildStagePreview & {
    run_id?: string;
    approval_action?: "approve_stage" | "approve_final";
    waiting_for_approval?: boolean;
    pending_final_approval?: boolean;
    limits_summary?: PlanLimitsSummary;
  };
  const [stagePreviewModal, setStagePreviewModal] = useState<{
    specPath: string;
    specTitle: string;
    workflow: PlanWorkflowTemplate;
    preview: PlanStagePreview;
  } | null>(null);
  const [limitsSummaryModal, setLimitsSummaryModal] = useState<{
    specPath: string;
    specTitle: string;
    workflow: PlanWorkflowTemplate;
    maxStarts: number;
    maxRepairs: number;
    maxMinutes: number;
    usePaidKey: boolean;
    maxSpendUsd: number;
    serverDigest: string | null;
    loadingDigest: boolean;
    digestError: string | null;
    agreedDigest: string | null;
    everAgreed: boolean;
  } | null>(null);
  const limitsPreviewSeqRef = useRef(0);
  const [saveReuseModal, setSaveReuseModal] = useState<{
    specPath: string;
    workflow: PlanWorkflowTemplate;
    name: string;
    instructions: string;
    confirmedFlagged: boolean;
    saving: boolean;
  } | null>(null);
  const [journeyModal, setJourneyModal] = useState<{ specPath: string; journeyId: string; specTitle: string } | null>(null);
  const [templates, setTemplates] = useState<SpecTemplate[]>([]);
  const [templateLoading, setTemplateLoading] = useState<string | null>(null);
  // The template the user picked from the grid. Holding it in state
  // opens the details modal. Null means the modal is closed.
  const [selectedTemplate, setSelectedTemplate] = useState<SpecTemplate | null>(null);
  const [templateError, setTemplateError] = useState<string>("");
  const [undoDelete, setUndoDelete] = useState<{
    spec: Spec;
    timer: ReturnType<typeof setTimeout>;
  } | null>(null);
  // Spec paths the user has clicked delete on but whose 5s undo timer
  // has not yet fired. useUserActivity bumps the specs bus on every
  // keystroke/click/mouse move (throttled to 1/s), which triggers an
  // immediate fetchDocs. Without this guard, the next fetch hands back
  // the doc we just optimistically removed and the spec reappears for
  // the full ~5s window before the real DELETE finally removes it.
  const pendingDeleteSpecPathsRef = useRef<Set<string>>(new Set());
  const [showWizard, setShowWizard] = useState(false);
  const [renamingPath, setRenamingPath] = useState<string | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [editingPath, setEditingPath] = useState<string | null>(null);
  const [editBody, setEditBody] = useState("");
  const [editRevision, setEditRevision] = useState<number | undefined>(undefined);
  const [editSaving, setEditSaving] = useState(false);
  const [historyQuery, setHistoryQuery] = useState("");
  const [plansQuery, setPlansQuery] = useState("");
  const [sortBy, setSortBy] = useState<PlanSortBy>("updated");
  const [showImportMenu, setShowImportMenu] = useState(false);
  const importMenuRef = useRef<HTMLDivElement | null>(null);
  const [openOverflowKey, setOpenOverflowKey] = useState<string | null>(null);
  const [loadingDocs, setLoadingDocs] = useState(() => docs.length === 0);
  const [loadingInitialPlans, setLoadingInitialPlans] = useState(() => externalPlans.length === 0);
  const [planCountsMeta, setPlanCountsMeta] = useState<{
    total_plans?: number;
    total_local_plans?: number;
    total_task_plans?: number;
  }>({});
  const [showPlanImport, setShowPlanImport] = useState(false);
  const [planCandidates, setPlanCandidates] = useState<PlanCandidate[]>([]);
  const [loadingPlans, setLoadingPlans] = useState(false);
  const [importingPlanPath, setImportingPlanPath] = useState<string | null>(null);
  const [planImportError, setPlanImportError] = useState("");

  useEffect(() => {
    if (!showImportMenu && !openOverflowKey) return;
    const onDocClick = (e: MouseEvent) => {
      if (
        showImportMenu &&
        importMenuRef.current &&
        !importMenuRef.current.contains(e.target as Node)
      ) {
        setShowImportMenu(false);
      }
      if (openOverflowKey) {
        const target = e.target as HTMLElement | null;
        if (!target?.closest('[data-overflow-container="true"]')) {
          setOpenOverflowKey(null);
        }
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setShowImportMenu(false);
        setOpenOverflowKey(null);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [showImportMenu, openOverflowKey]);

  // Release-notes modal moved to a global watcher in Layout
  // (ReleaseNotesWatcher). Keeping the detection in this page meant
  // the modal only fired while /specs was mounted, so the user missed
  // the celebration when watching the agents or chat as
  // the transition fired. The Layout-level watcher runs everywhere.

  // FastAPI's {doc_path:path} converter expects literal slashes. Encoding
  // the whole path with encodeURIComponent turns "/" into "%2F" and the
  // server then tries to open a file literally named "foo%2Fbar.md".
  // Encode each segment so special characters are safe but slashes stay.
  const encodeDocPath = (path: string) =>
    encodeDocUrlPath(path);

  const handleSaveBody = async (doc: Spec) => {
    setEditSaving(true);
    try {
      const saved = await api.patch<{ spec_revision?: number }>(
        `/specs/${encodeDocPath(doc.path)}/body`,
        {
          body: editBody,
          ...(editRevision !== undefined ? { expected_revision: editRevision } : {}),
        }
      );
      setDocs((prev) =>
        prev.map((d) =>
          d.path === doc.path
            ? { ...d, body: editBody, spec_revision: saved?.spec_revision ?? d.spec_revision }
            : d
        )
      );
      setEditingPath(null);
      setMessage("Saved");
      setMessageType("success");
      setTimeout(() => setMessage(""), 2000);
    } catch (err) {
      const changedElsewhere = (err as { status?: number } | null)?.status === 409;
      setMessage(
        changedElsewhere
          ? "Not saved: this spec changed while you were editing. Copy your text, press Cancel, then Edit again to get the latest version."
          : "Save failed"
      );
      setMessageType("error");
      if (changedElsewhere) void fetchDocs();
    } finally {
      setEditSaving(false);
    }
  };

  const handleCopySpec = (doc: Spec) => {
    const criteria = getAcceptanceCriteria(doc);
    let text = `${doc.title}\n\n`;
    if (criteria.length > 0) {
      text += "Acceptance Criteria:\n";
      criteria.forEach((c) => {
        text += `- [${c.checked ? "x" : " "}] ${c.text}\n`;
      });
    } else {
      text += "No acceptance criteria yet.\n";
    }
    void copyTextSafely(text).then((copied) => {
      if (copied) {
        showMessage("Spec copied to clipboard!");
      } else {
        reportError("copy spec", new Error("Clipboard is unavailable on this page"));
      }
    });
  };

  // →2233: the review step lets the person tick the criteria they confirm
  // and leave the rest unchecked. Persists one checkbox flip to the spec
  // body, then mirrors the flip locally so pills, the progress strip, and
  // the done banner react immediately.
  const handleToggleCriterion = async (
    doc: Spec,
    criterion: AcceptanceCriterion,
    checked: boolean
  ) => {
    try {
      await api.patch(`/specs/${encodeDocPath(doc.path)}/criteria`, {
        text: criterion.text,
        checked,
      });
      const from = checked ? `- [ ] ${criterion.text}` : `- [x] ${criterion.text}`;
      const to = checked ? `- [x] ${criterion.text}` : `- [ ] ${criterion.text}`;
      setDocs((prev) =>
        prev.map((d) => {
          if (d.path !== doc.path) return d;
          const nextCriteria =
            d.acceptance_criteria && d.acceptance_criteria.length > 0
              ? d.acceptance_criteria.map((c) =>
                  c.text === criterion.text ? { ...c, checked } : c
                )
              : d.acceptance_criteria;
          const nextBody = d.body
            ? d.body
                .split("\n")
                .map((line) => (line.trim() === from ? line.replace(from, to) : line))
                .join("\n")
            : d.body;
          return { ...d, acceptance_criteria: nextCriteria, body: nextBody };
        })
      );
    } catch (e) {
      reportError("toggle criterion", e);
      showMessage("Could not save that check. Try again.", "error");
    }
  };

  const handleToggleNoAcNeeded = async (doc: Spec, val: boolean) => {
    try {
      const encodedPath = encodeDocUrlPath(doc.path);
      await api.patch(`/specs/${encodedPath}/no-ac-needed`, { no_ac_needed: val });
      setDocs((prev) =>
        prev.map((d) => (d.path === doc.path ? { ...d, no_ac_needed: val } : d))
      );
    } catch (e) {
      reportError("toggle no_ac_needed", e);
    }
  };

  const handleRename = async (doc: Spec) => {
    const trimmed = renameTitle.trim();
    setRenamingPath(null);
    if (!trimmed || trimmed === doc.title) return;
    try {
      await api.patch(`/specs/${encodeDocPath(doc.path)}/title`, { title: trimmed });
      setDocs((prev) =>
        prev.map((d) => (d.path === doc.path ? { ...d, title: trimmed } : d))
      );
    } catch (e) {
      reportError('Failed to rename spec', e);
    }
  };

  const deleteSpec = (spec: Spec) => {
    const place = currentPlace();
    // Commit any previous pending delete immediately so the new one
    // can take over the toast slot.
    if (undoDelete) {
      clearTimeout(undoDelete.timer);
      if (place === currentPlace()) api
        .delete(`/specs/${encodeDocPath(undoDelete.spec.path)}`)
        .catch(() => {});
      if (pendingDeleteSpecPathsRef.current.delete(undoDelete.spec.path)) {
        window.dispatchEvent(
          new CustomEvent("myos:pending-spec-delta", { detail: { delta: 1 } })
        );
      }
    }

    // Optimistically remove from the list.
    setDocs((prev) => prev.filter((d) => d.path !== spec.path));
    if (expandedPath === spec.path) setExpandedPath(null);
    pendingDeleteSpecPathsRef.current.add(spec.path);
    // Tell the Sidebar to subtract 1 from its cached spec count until
    // either the DELETE fires or the user hits Undo. Without this the
    // nav badge showed 1 while the Specs page already said 0 during
    // the 5 s undo window, creating a confusing split between two surfaces
    // that read the same fact.
    window.dispatchEvent(
      new CustomEvent("myos:pending-spec-delta", { detail: { delta: -1 } })
    );

    const timer = setTimeout(() => {
      if (place !== currentPlace()) {
        // The same path could be a different plan there. It was never deleted,
        // so it is back in its own list.
        pendingDeleteSpecPathsRef.current.delete(spec.path);
        window.dispatchEvent(new CustomEvent("myos:pending-spec-delta", { detail: { delta: 1 } }));
        return;
      }
      api
        .delete(`/specs/${encodeDocPath(spec.path)}`)
        .catch((e) => reportError('Failed to delete spec', e))
        .finally(() => {
          if (pendingDeleteSpecPathsRef.current.delete(spec.path)) {
            // Cancel the -1 now that the server has caught up. The
            // DELETE response bumps the specs bus, which triggers a
            // fresh /specs/counts fetch in the sidebar.
            window.dispatchEvent(
              new CustomEvent("myos:pending-spec-delta", { detail: { delta: 1 } })
            );
          }
        });
      setUndoDelete(null);
    }, 5000);
    setUndoDelete({ spec, timer });
  };

  const handleUndoDeleteSpec = () => {
    if (!undoDelete) return;
    clearTimeout(undoDelete.timer);
    if (pendingDeleteSpecPathsRef.current.delete(undoDelete.spec.path)) {
      window.dispatchEvent(
        new CustomEvent("myos:pending-spec-delta", { detail: { delta: 1 } })
      );
    }
    setDocs((prev) => [...prev, undoDelete.spec]);
    setUndoDelete(null);
  };

  const fetchDocs = async () => {
    const place = currentPlace();
    try {
      const data = await api.get<SpecsResponse>("/specs");
      if (place !== currentPlace()) return;
      const pending = pendingDeleteSpecPathsRef.current;
      const normalized = (data.docs || [])
        .filter((d) => pending.size === 0 || !pending.has(d.path))
        .map((d) => ({
          ...d,
          status: normalizeStatus(d.status),
        }));
      setDocs(normalized);
      writeSpecsCache(normalized);
    } catch {
      // API not available, keep empty state
    } finally {
      if (place === currentPlace()) setLoadingDocs(false);
    }
  };

  const fetchPlans = async () => {
    const place = currentPlace();
    try {
      const data = await api.get<SpecPlansResponse>("/specs/plans?include_all=true");
      if (place !== currentPlace()) return;
      const regularPlans = Array.isArray(data?.plans) ? data.plans : [];
      const taskPlans = Array.isArray(data?.task_plans)
        ? data.task_plans.map((p) => ({
            ...p,
            plan_type: p.plan_type || "task_plan",
          }))
        : [];
      setExternalPlans([...regularPlans, ...taskPlans]);
      writePlansCache([...regularPlans, ...taskPlans]);
      setPlanCountsMeta({
        total_plans: typeof data?.total_plans === "number" ? data.total_plans : undefined,
        total_local_plans:
          typeof data?.total_local_plans === "number" ? data.total_local_plans : undefined,
        total_task_plans:
          typeof data?.total_task_plans === "number" ? data.total_task_plans : undefined,
      });
    } catch {
      // Keep showing the last list rather than an empty page.
    } finally {
      if (place === currentPlace()) setLoadingInitialPlans(false);
    }
  };

  // Phone pull-to-refresh reloads both plan lists.
  usePageRefresh(() => Promise.all([fetchDocs(), fetchPlans()]));

  // An answer from before the project's name was known was dropped. Ask again.
  const openProject = useAppStore((s) => s.activeRepoPath);
  const askedFor = useRef(openProject);
  useEffect(() => {
    if (askedFor.current === openProject) return;
    askedFor.current = openProject;
    fetchDocs();
    fetchPlans();
  }, [openProject]);

  useEffect(() => {
    fetchDocs();
    fetchPlans();
    // Check for URL parameter to expand a specific spec. Read through the
    // router's search params (not window.location) so MemoryRouter-based
    // tests and in-app navigation both see the value (→2624).
    const expandParam = searchParams.get("expand") || searchParams.get("highlight");
    if (expandParam) {
      setExpandedPath(decodeURIComponent(expandParam));
    }
    // Refetch whenever any other surface (FilePreviewPane's "Make spec",
    // another tab, etc.) bumps the specs channel. This keeps the Plans
    // page in sync in real time without polling.
    const off = onSpecsChange(() => {
      fetchDocs();
      fetchPlans();
    });
    return off;
  }, []);

  useEffect(() => {
    if (!focusParam) return;
    const path = decodeURIComponent(focusParam);
    const el = specRowRefs.current[path];
    if (!el) return;
    // Guard: scroll at most once per focus target so real-time doc refreshes
    // (onSpecsChange -> fetchDocs -> setDocs) do not re-fire this effect and
    // fight the user's own scroll position. (→1664)
    if (hasScrolledForFocusRef.current === path) return;
    hasScrolledForFocusRef.current = path;
    setTimeout(() => {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      el.classList.add("ring-2", "ring-emerald-400");
      setTimeout(() => el.classList.remove("ring-2", "ring-emerald-400"), 1500);
    }, 60);
    // showHistory is a dep so the scroll fires once the history view
    // mounts the row of a done spec targeted by a link (→2624).
  }, [focusParam, docs, showHistory]);

  // →2624: a link can point straight at a done spec (?focus=, ?expand=,
  // ?highlight=). Done specs only render inside the history view, so
  // opening one from a link turns history on automatically; otherwise
  // the target row would never appear on screen.
  useEffect(() => {
    const targets = [
      focusParam ? decodeURIComponent(focusParam) : null,
      expandedPath,
    ].filter((t): t is string => !!t);
    if (targets.length === 0) return;
    const hit = docs.find(
      (d) => targets.includes(d.path) && getDocStage(d) === "complete"
    );
    if (hit) {
      setPlanTypeFilter("specs");
      setShowHistory(true);
    }
  }, [focusParam, expandedPath, docs]);

  useEffect(() => {
    api
      .get<SpecTemplatesResponse>("/specs/templates")
      .then((res) => setTemplates(res.templates || []))
      .catch(() => setTemplates([]));
    api
      .get<PlanWorkflowTemplatesResponse>("/workflows/plan-templates")
      .then((res) => {
        const list = Array.isArray(res?.workflows)
          ? res.workflows
          : Array.isArray(res?.templates)
            ? res.templates
            : [];
        if (list.length > 0) {
          const merged = new Map<string, PlanWorkflowTemplate>();
          for (const item of BUILTIN_PLAN_WORKFLOWS) merged.set(item.id, item);
          for (const item of list) {
            if (item && item.id) merged.set(item.id, item);
          }
          setPlanWorkflows(Array.from(merged.values()));
        }
      })
      .catch(() => {});
    api
      .get<{ is_remote?: boolean; permission?: string }>("/remote-access/session")
      .then((res) => {
        if (typeof res?.permission === "string" && res.permission.length > 0) {
          setRemotePermission(res.permission);
        }
      })
      .catch(() => {});
  }, []);

  // Clicking a template card no longer immediately calls the API. It
  // opens the details modal so the user can tweak the plan name and
  // add a short note before applying. Mirrors the agent-template flow
  // on the Agents page.
  const handleOpenTemplateDetails = (template: SpecTemplate) => {
    setTemplateError("");
    setSelectedTemplate(template);
  };

  const handleCloseTemplateDetails = () => {
    setSelectedTemplate(null);
    setTemplateError("");
  };

  // Called from the modal when the user clicks Create plan.
  const handleApplyTemplate = async (values: SpecTemplateDetailsValues) => {
    const template = selectedTemplate;
    if (!template) return;
    setTemplateLoading(template.id);
    setTemplateError("");
    try {
      const requestedKind = values.kind ?? "spec";
      const payload: {
        template_id: string;
        title: string;
        note: string;
        kind: "spec" | "draft";
        inputs?: Record<string, string>;
      } = {
        template_id: template.id,
        title: values.title,
        note: values.note,
        kind: requestedKind,
      };
      if (values.inputs !== undefined) {
        payload.inputs = values.inputs;
      }
      const res = await api.post<{
        result: string;
        status?: string;
        promoted_path?: string | null;
      }>("/specs/from-template", payload);
      await fetchDocs();
      // Open the new plan expanded so the user can see the pre-written
      // goal and acceptance criteria right away.
      const openPath = res.promoted_path || res.result;
      if (openPath) {
        setExpandedPath(openPath);
      }
      showMessage(
        requestedKind === "draft"
          ? `Draft created from "${template.name}".`
          : `Spec created from "${template.name}". Ready to build.`
      );
      setSelectedTemplate(null);
    } catch {
      setTemplateError(
        `Could not create spec from "${template.name}". Try again.`,
      );
    } finally {
      setTemplateLoading(null);
    }
  };

  const handleOpenPlanImport = async () => {
    setShowPlanImport(true);
    setPlanImportError("");
    setLoadingPlans(true);
    try {
      const res = await api.get<SpecPlansResponse>("/specs/plans");
      setPlanCandidates(Array.isArray(res?.plans) ? res.plans : []);
    } catch {
      setPlanCandidates([]);
      setPlanImportError("Could not load recent plans.");
    } finally {
      setLoadingPlans(false);
    }
  };

  const handleImportPlan = async (plan: PlanCandidate) => {
    if (importingPlanPath) return;
    setImportingPlanPath(plan.path);
    setPlanImportError("");
    try {
      const res = await api.post<{
        spec_id?: string;
        path?: string;
        result?: string;
      }>("/specs/from-plan", {
        plan_path: plan.path,
        ...(plan.title ? { title: plan.title } : {}),
      });
      await Promise.all([fetchDocs(), fetchPlans()]);
      const createdPath = res?.path || res?.result;
      if (createdPath) {
        setExpandedPath(createdPath);
      }
      setShowPlanImport(false);
      showMessage(
        res?.spec_id
          ? `Imported plan as tracked spec ${res.spec_id}.`
          : "Plan imported as a tracked spec."
      );
    } catch {
      setPlanImportError("Could not import that plan. Try again.");
    } finally {
      setImportingPlanPath(null);
    }
  };

  const handleTrackPlanAsSpec = async (plan: PlanCandidate) => {
    if (trackingPlanPath) return;
    setTrackingPlanPath(plan.path);
    try {
      const res = await api.post<{
        spec_id?: string;
        path?: string;
        result?: string;
      }>("/specs/from-plan", {
        plan_path: plan.path,
        ...(plan.title ? { title: plan.title } : {}),
      });
      await Promise.all([fetchDocs(), fetchPlans()]);
      showMessage(
        res?.spec_id
          ? `Tracked as spec ${res.spec_id}.`
          : "Plan tracked as a spec."
      );
    } catch {
      showMessage("Could not track that plan as a spec. Try again.", "error");
    } finally {
      setTrackingPlanPath(null);
    }
  };

  const showMessage = (text: string, type: "success" | "error" = "success") => {
    setMessage(text);
    setMessageType(type);
    setTimeout(() => setMessage(""), 4000);
  };


  const handlePromote = async (path: string) => {
    setPromotingPath(path);
    setPromoteStatus(prev => ({
      ...prev,
      [path]: { tried: Date.now(), error: null, ok: false }
    }));
    try {
      const res = await api.post<{ result: string }>("/specs/promote", { path });
      setPromoteStatus(prev => ({
        ...prev,
        [path]: { tried: Date.now(), error: null, ok: true }
      }));
      await fetchDocs();
      showMessage(`Promoted to spec: ${res.result}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Unknown error";
      const userMsg = msg.includes("checkbox")
        ? "This draft needs at least one checklist item (acceptance criteria) before it can be promoted."
        : `Could not promote draft: ${msg}`;
      
      setPromoteStatus(prev => ({
        ...prev,
        [path]: { tried: Date.now(), error: userMsg, ok: false }
      }));
      showMessage(userMsg, "error");
    } finally {
      setPromotingPath(null);
    }
  };

  const handleUnlock = async (path: string) => {
    setLoading(true);
    try {
      const encodedPath = encodeDocUrlPath(path);
      await api.post<{ result: string; path: string }>(`/specs/${encodedPath}/unlock`);
      await fetchDocs();
      showMessage("Spec reopened. You can now change the acceptance criteria.");
    } catch {
      showMessage("Could not reopen this spec. Try again.", "error");
    } finally {
      setLoading(false);
    }
  };

  const handleDeleteOldHusks = async () => {
    const sevenDaysAgo = new Date(Date.now() - 7 * 24 * 60 * 60 * 1000);
    const oldHusks = docs.filter(
      (d) => d.husk && d.created_at && new Date(d.created_at) < sevenDaysAgo
    );
    await Promise.allSettled(
      oldHusks.map((h) => api.delete(`/specs/${encodeDocPath(h.path)}`))
    );
    await fetchDocs();
    showMessage(`Deleted ${oldHusks.length} old ${oldHusks.length === 1 ? "empty draft" : "empty drafts"}.`);
  };

  // Wave 2: decompose is no longer user-facing. The /specs/{path}/build
  // endpoint auto-decomposes when the plan has no tasks yet, so there
  // is no standalone Break into Tasks button or handler anymore. The
  // decompose-success toast state remains so the auto-decompose path
  // inside Build could surface a count if we ever wire it through.

  const resolvePlanWorkflow = (doc?: Spec | null): PlanWorkflowTemplate | null => {
    if (!doc) return null;
    const override = planWorkflowOverrides[doc.path];
    if (override && override.workflowId === null) return null;
    if (override?.customWorkflow) return override.customWorkflow;
    const activeId = override?.workflowId ?? doc.workflow?.id ?? doc.workflow_id ?? null;
    if (doc.workflow && (!override?.workflowId || override.workflowId === doc.workflow.id)) {
      return doc.workflow;
    }
    if (!activeId) return null;
    return planWorkflows.find((w) => w.id === activeId) ?? null;
  };

  const resolvePlanRunMode = (doc?: Spec | null): "one_stage_at_a_time" | "until_done" => {
    if (!doc) return "one_stage_at_a_time";
    return (
      planWorkflowOverrides[doc.path]?.runMode ??
      doc.workflow_run_mode ??
      "one_stage_at_a_time"
    );
  };

  const handleSavePlanWorkflow = async (
    doc: Spec,
    nextWorkflowId: string | null,
    customWorkflow?: PlanWorkflowTemplate | null,
    nextRunMode?: "one_stage_at_a_time" | "until_done"
  ) => {
    if (isReadOnlyPhone) return;
    const runMode = nextRunMode ?? resolvePlanRunMode(doc);
    setPlanWorkflowOverrides((prev) => ({
      ...prev,
      [doc.path]: {
        workflowId: nextWorkflowId,
        customWorkflow: customWorkflow ?? null,
        runMode,
        dismissedSuggestion: nextWorkflowId === null,
      },
    }));
    const endpoint = doc.spec_id
      ? `/specs/by-id/${encodeURIComponent(doc.spec_id)}/workflow`
      : `/specs/${encodeDocPath(doc.path)}/workflow`;
    try {
      await api.patch(endpoint, {
        workflow_id: nextWorkflowId,
        run_mode: runMode,
        ...(customWorkflow ? { workflow: customWorkflow } : {}),
      });
    } catch {
      // Keep local workflow selection usable even on older servers.
    }
  };

  const handleDuplicatePlanWorkflow = async (doc: Spec, wf: PlanWorkflowTemplate) => {
    if (isReadOnlyPhone) return;
    const copyId = `${wf.id}_copy_${Date.now()}`;
    const copy: PlanWorkflowTemplate = {
      id: copyId,
      name: `${wf.name} (Copy)`,
      version: 1,
      custom_instructions: wf.custom_instructions,
      stages: wf.stages.map((s) => ({
        ...s,
        files: s.files ? [...s.files] : undefined,
        approvals: s.approvals ? [...s.approvals] : undefined,
      })),
    };
    setPlanWorkflows((prev) => [...prev, copy]);
    await handleSavePlanWorkflow(doc, copy.id, copy);
    showMessage(`Duplicated workflow as "${copy.name}".`);
  };

  const handleSaveWorkflowForReuse = async () => {
    if (!saveReuseModal || saveReuseModal.saving || isReadOnlyPhone) return;
    const flags = findFlaggedReusePatterns(saveReuseModal.instructions);
    if (flags.length > 0 && !saveReuseModal.confirmedFlagged) return;
    setSaveReuseModal((prev) => (prev ? { ...prev, saving: true } : null));
    try {
      // Copy ONLY stages, order, roles, and rules. Never copy project paths, keys, results, or past approvals.
      const cleanStages = saveReuseModal.workflow.stages.map((s) => ({
        id: s.id,
        name: s.name,
        ...(s.role ? { role: s.role } : {}),
        ...(s.provider ? { provider: s.provider } : {}),
        ...(s.reviewer ? { reviewer: s.reviewer } : {}),
        ...(Array.isArray(s.approvals) ? { approvals: [...s.approvals] } : {}),
        ...(s.required_human_approval ? { required_human_approval: true } : {}),
      }));
      const cleanName = saveReuseModal.name.trim() || `${saveReuseModal.workflow.name} (Saved)`;
      const payload: {
        name: string;
        stages: typeof cleanStages;
        custom_instructions?: string;
        require_project_details_each_run: boolean;
      } = {
        name: cleanName,
        stages: cleanStages,
        require_project_details_each_run: true,
      };
      if (saveReuseModal.instructions.trim()) {
        payload.custom_instructions = saveReuseModal.instructions.trim();
      }
      const res = await api.post<{ id?: string }>("/workflows/plan-templates", payload);
      const savedId = res?.id || `saved_${Date.now()}`;
      setPlanWorkflows((prev) => [
        ...prev,
        {
          id: savedId,
          name: cleanName,
          version: 1,
          stages: cleanStages,
          custom_instructions: payload.custom_instructions,
        },
      ]);
      setSaveReuseModal(null);
      showMessage(`Saved "${cleanName}" for reuse across projects.`);
    } catch {
      setSaveReuseModal((prev) => (prev ? { ...prev, saving: false } : null));
      showMessage("Could not save workflow for reuse. Try again.", "error");
    }
  };

  const getOrCreateBuildRequestId = (path: string): string => {
    const existing = pendingBuildRequestIdsRef.current[path];
    if (existing) return existing;
    const fresh = generateClientRequestId();
    pendingBuildRequestIdsRef.current[path] = fresh;
    return fresh;
  };

  const clearBuildRequestId = (path: string) => {
    delete pendingBuildRequestIdsRef.current[path];
  };

  const executeBuild = async (
    path: string,
    extra: {
      startAgain?: boolean;
      stageId?: string;
      runMode?: "one_stage_at_a_time" | "until_done";
      agreedLimitsDigest?: string;
      limits?: Record<string, unknown>;
      isStageApproval?: boolean;
    } = {}
  ) => {
    if (isReadOnlyPhone) return;
    setBuildingSpec(path);
    if (expandedPath !== path) {
      setExpandedPath(path);
    }
    setLinkedTasks((prev) => {
      if ((prev[path] || []).length > 0) return prev;
      return {
        ...prev,
        [path]: [
          {
            id: "starting",
            title: "Starting builder agents...",
            status: "open" as const,
            assigned_agent: null,
          },
        ],
      };
    });

    const doc = docs.find((d) => d.path === path);
    const shouldAttachRevisionAndId = Boolean(
      doc?.spec_revision !== undefined ||
        doc?.spec_id ||
        extra.stageId ||
        extra.runMode ||
        extra.agreedLimitsDigest ||
        extra.limits
    );
    const clientRequestId = shouldAttachRevisionAndId
      ? getOrCreateBuildRequestId(path)
      : undefined;

    try {
      const buildStartedAt = new Date().toISOString();
      const result = extra.isStageApproval
        ? await (async () => {
            const encodedPath = encodeURIComponent(path);
            const approveBody: Record<string, unknown> = {
              approve_stage: true,
              ...(doc?.spec_revision !== undefined ? { expected_revision: doc.spec_revision } : {}),
              ...(clientRequestId ? { request_id: clientRequestId } : {}),
              ...(extra.stageId ? { stage_id: extra.stageId } : {}),
              ...(extra.runMode ? { run_mode: extra.runMode } : {}),
            };
            const res = await api.post<{
              agents?: string[];
              message?: string;
              has_unchecked_acs?: boolean;
              journey_id?: string;
              already_building?: boolean;
              needs_check?: boolean;
              requested_provider?: string;
              actual_provider?: string;
              provider_switch_reason?: string;
            }>(`/specs/${encodedPath}/build`, approveBody);
            return {
              status: "ok" as const,
              agents: res.agents || [],
              message: res.message || "",
              has_unchecked_acs: res.has_unchecked_acs,
              journey_id: res.journey_id,
              already_building: res.already_building,
              needs_check: res.needs_check,
              ...(res.requested_provider !== undefined ? { requested_provider: res.requested_provider } : {}),
              ...(res.actual_provider !== undefined ? { actual_provider: res.actual_provider } : {}),
              ...(res.provider_switch_reason !== undefined
                ? { provider_switch_reason: res.provider_switch_reason }
                : {}),
            };
          })()
        : shouldAttachRevisionAndId
          ? await buildSpec(path, undefined, undefined, {
              startAgain: extra.startAgain,
              expectedRevision: doc?.spec_revision,
              clientRequestId,
              stageId: extra.stageId,
              runMode: extra.runMode,
              agreedLimitsDigest: extra.agreedLimitsDigest,
              limits: extra.limits,
            })
          : extra.startAgain
            ? await buildSpec(path, undefined, undefined, { startAgain: true })
            : await buildSpec(path);

      clearBuildRequestId(path);

      if (result.status === "ok" && (result.already_building || result.needs_check)) {
        setLinkedTasks((prev) => {
          const next = { ...prev };
          delete next[path];
          return next;
        });
        fetchLinkedTasks(path);
        if (result.needs_check) setUnclearBuild({ path, message: result.message });
        else showMessage(result.message);
        return;
      }
      if (result.status === "conflict") {
        const names = result.conflicts.map((c) => c.held_by_spawn).filter(Boolean);
        const who = names.length > 0 ? names.join(", ") : "another agent";
        showMessage(
          `Cannot build: ${who} is editing files this build needs. Wait for it to finish, then try again.`,
          "error"
        );
        setLinkedTasks((prev) => {
          const next = { ...prev };
          delete next[path];
          return next;
        });
        return;
      }
      await fetchDocs();
      const agents = result.agents;
      const journeyId = result.status === "ok" ? result.journey_id : undefined;
      setBuildResult((prev) => ({
        ...prev,
        [path]: {
          agents,
          message: result.message,
          has_unchecked_acs: result.has_unchecked_acs,
          journey_id: journeyId,
          built_at: buildStartedAt,
          requested_provider: result.requested_provider,
          actual_provider: result.actual_provider,
          provider_switch_reason: result.provider_switch_reason,
        },
      }));
      if (agents.length > 0) {
        showMessage(
          `Started ${agents.length} agent${agents.length === 1 ? "" : "s"}. Watch the Agents tab.`
        );
        bumpAgents();
        bumpTasks();
        setPlanTypeFilter("specs");
        setShowHistory(false);
        setStageFilter("in_progress");
        fetchLinkedTasks(path);
        setTimeout(() => {
          fetchLinkedTasks(path);
        }, 500);
      } else if (
        extra.isStageApproval ||
        /^Approved stage\b/i.test(result.message || "")
      ) {
        setLinkedTasks((prev) => {
          const next = { ...prev };
          delete next[path];
          return next;
        });
        showMessage(result.message || "Stage approved. Ready for the next stage.");
        bumpAgents();
        bumpTasks();
      } else {
        setLinkedTasks((prev) => {
          const next = { ...prev };
          delete next[path];
          return next;
        });
        showMessage(result.message || "No open tasks to build.", "error");
      }
    } catch (err) {
      setLinkedTasks((prev) => {
        const next = { ...prev };
        delete next[path];
        return next;
      });
      const errData =
        err instanceof ApiError
          ? (err.response.data as Record<string, unknown> | undefined)
          : undefined;
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        errData?.reason === "waiting_stage_approval_required"
      ) {
        clearBuildRequestId(path);
        showMessage(
          typeof errData.detail === "string"
            ? errData.detail
            : "Approve the waiting stage first before starting an unattended run.",
          "error"
        );
        return;
      }
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        (errData?.reason === "summary_mismatch" ||
          errData?.reason === "missing_agreed_summary")
      ) {
        clearBuildRequestId(path);
        showMessage(
          typeof errData.detail === "string"
            ? errData.detail
            : "The run limits changed since the summary was shown. Review and agree again.",
          "error"
        );
        return;
      }
      if (isStalePlanBuildError(err)) {
        clearBuildRequestId(path);
        await fetchDocs();
        showMessage(
          "This plan changed since you opened it. Showing the latest version.",
          "error"
        );
        return;
      }
      if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
        clearBuildRequestId(path);
      }
      const detail =
        err instanceof ApiError && (err.status === 503 || err.status === 409)
          ? err.response.data?.detail
          : null;
      showMessage(
        typeof detail === "string"
          ? detail
          : "Could not start build. The backend may not support this yet.",
        "error"
      );
    } finally {
      setBuildingSpec(null);
    }
  };

  const closeLimitsSummaryModal = () => {
    limitsPreviewSeqRef.current += 1;
    setLimitsSummaryModal(null);
  };

  const refreshLimitsSummaryDigest = async (nextState: {
    specPath: string;
    workflow: PlanWorkflowTemplate;
    maxStarts: number;
    maxRepairs: number;
    maxMinutes: number;
    usePaidKey: boolean;
    maxSpendUsd: number;
  }) => {
    const seq = ++limitsPreviewSeqRef.current;
    const paidKeyOk =
      !nextState.usePaidKey ||
      (Number.isFinite(nextState.maxSpendUsd) && nextState.maxSpendUsd > 0);
    if (!paidKeyOk) {
      setLimitsSummaryModal((prev) =>
        prev && prev.specPath === nextState.specPath
          ? {
              ...prev,
              serverDigest: null,
              agreedDigest: null,
              loadingDigest: false,
              digestError: null,
            }
          : prev
      );
      return;
    }
    const doc = docs.find((d) => d.path === nextState.specPath);
    try {
      const preview = (await previewBuildSpec(nextState.specPath, {
        preview: true,
        workflow_id: nextState.workflow.id,
        run_mode: "until_done",
        ...(doc?.spec_revision !== undefined
          ? { expected_revision: doc.spec_revision }
          : {}),
        limits: buildRunLimitsPayload(nextState),
      })) as PlanStagePreview;
      if (seq !== limitsPreviewSeqRef.current) return;
      const digest = extractServerLimitsDigest(preview);
      setLimitsSummaryModal((prev) => {
        if (!prev || prev.specPath !== nextState.specPath) return prev;
        if (!digest) {
          return {
            ...prev,
            serverDigest: null,
            agreedDigest: null,
            loadingDigest: false,
            digestError:
              "Could not confirm the updated run summary from the server. Try again.",
          };
        }
        return {
          ...prev,
          serverDigest: digest,
          loadingDigest: false,
          digestError: null,
        };
      });
    } catch (err) {
      if (seq !== limitsPreviewSeqRef.current) return;
      if (isStalePlanBuildError(err)) {
        void fetchDocs();
      }
      const detail =
        err instanceof ApiError && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not update the run summary. Try again.";
      setLimitsSummaryModal((prev) =>
        prev && prev.specPath === nextState.specPath
          ? {
              ...prev,
              serverDigest: null,
              agreedDigest: null,
              loadingDigest: false,
              digestError: detail,
            }
          : prev
      );
    }
  };

  const updateLimitsSummaryField = (
    patch: Partial<{
      maxStarts: number;
      maxRepairs: number;
      maxMinutes: number;
      usePaidKey: boolean;
      maxSpendUsd: number;
    }>
  ) => {
    if (!limitsSummaryModal) return;
    const nextLimits = {
      specPath: limitsSummaryModal.specPath,
      workflow: limitsSummaryModal.workflow,
      maxStarts: patch.maxStarts ?? limitsSummaryModal.maxStarts,
      maxRepairs: patch.maxRepairs ?? limitsSummaryModal.maxRepairs,
      maxMinutes: patch.maxMinutes ?? limitsSummaryModal.maxMinutes,
      usePaidKey: patch.usePaidKey ?? limitsSummaryModal.usePaidKey,
      maxSpendUsd: patch.maxSpendUsd ?? limitsSummaryModal.maxSpendUsd,
    };
    const nextPaidKeyValid =
      !nextLimits.usePaidKey ||
      (Number.isFinite(nextLimits.maxSpendUsd) && nextLimits.maxSpendUsd > 0);
    setLimitsSummaryModal((prev) =>
      prev
        ? {
            ...prev,
            ...patch,
            serverDigest: null,
            agreedDigest: null,
            loadingDigest: nextPaidKeyValid,
            digestError: null,
          }
        : null
    );
    void refreshLimitsSummaryDigest(nextLimits);
  };

  const handleBuild = async (path: string, startAgain = false) => {
    if (isReadOnlyPhone) return;
    const doc = docs.find((d) => d.path === path);
    const activeWorkflow = resolvePlanWorkflow(doc);
    if (!activeWorkflow || startAgain) {
      await executeBuild(path, { startAgain });
      return;
    }

    const runMode = resolvePlanRunMode(doc);
    if (runMode === "until_done") {
      const initialLimits = {
        maxStarts: 10,
        maxRepairs: 2,
        maxMinutes: 60,
        usePaidKey: false,
        maxSpendUsd: 0,
      };
      const seq = ++limitsPreviewSeqRef.current;
      setBuildingSpec(path);
      try {
        const preview = (await previewBuildSpec(path, {
          preview: true,
          workflow_id: activeWorkflow.id,
          run_mode: "until_done",
          ...(doc?.spec_revision !== undefined
            ? { expected_revision: doc.spec_revision }
            : {}),
          limits: buildRunLimitsPayload(initialLimits),
        })) as PlanStagePreview;
        if (seq !== limitsPreviewSeqRef.current) return;
        if (preview?.already_building) {
          showMessage(preview.message || "This workflow is already running.");
          return;
        }
        const serverDigest = extractServerLimitsDigest(preview);
        setLimitsSummaryModal({
          specPath: path,
          specTitle: doc?.title || path,
          workflow: activeWorkflow,
          ...initialLimits,
          serverDigest,
          loadingDigest: false,
          digestError: serverDigest
            ? null
            : "Could not load the server confirmation code for these limits. Try reopening this summary.",
          agreedDigest: null,
          everAgreed: false,
        });
      } catch (err) {
        if (seq !== limitsPreviewSeqRef.current) return;
        if (isStalePlanBuildError(err)) {
          await fetchDocs();
          showMessage(
            "This plan changed since you opened it. Showing the latest version.",
            "error"
          );
          return;
        }
        const detail =
          err instanceof ApiError && typeof err.response?.data?.detail === "string"
            ? err.response.data.detail
            : "Could not preview the run limits summary.";
        showMessage(detail, "error");
      } finally {
        setBuildingSpec(null);
      }
      return;
    }

    // One stage at a time: preview the next stage first before starting anything.
    setBuildingSpec(path);
    try {
      const preview = await previewBuildSpec(path, {
        workflow_id: activeWorkflow.id,
        ...(doc?.spec_revision !== undefined ? { expected_revision: doc.spec_revision } : {}),
      });
      if (preview?.already_building) {
        showMessage(preview.message || "This workflow stage is already running.");
        return;
      }
      const fallbackStage = activeWorkflow.stages[0];
      const normalizedPreview: BuildStagePreview =
        preview && preview.stage
          ? preview
          : {
              preview: true,
              stage: fallbackStage
                ? {
                    id: fallbackStage.id,
                    name: fallbackStage.name,
                    index: 1,
                    total: activeWorkflow.stages.length,
                    provider: fallbackStage.provider,
                    reviewer: fallbackStage.reviewer,
                    files:
                      fallbackStage.files && fallbackStage.files.length > 0
                        ? fallbackStage.files
                        : doc?.allowed_files || [],
                    approvals:
                      fallbackStage.approvals && fallbackStage.approvals.length > 0
                        ? fallbackStage.approvals
                        : ["Stops after this stage and waits for your approval"],
                    estimated_cost: null,
                  }
                : undefined,
            };
      setStagePreviewModal({
        specPath: path,
        specTitle: doc?.title || path,
        workflow: activeWorkflow,
        preview: normalizedPreview,
      });
    } catch (err) {
      const errData =
        err instanceof ApiError
          ? (err.response.data as Record<string, unknown> | undefined)
          : undefined;
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        errData?.reason === "waiting_stage_approval_required"
      ) {
        clearBuildRequestId(path);
        showMessage(
          typeof errData.detail === "string"
            ? errData.detail
            : "Approve the waiting stage first before starting an unattended run.",
          "error"
        );
        return;
      }
      if (isStalePlanBuildError(err)) {
        await fetchDocs();
        showMessage(
          "This plan changed since you opened it. Showing the latest version.",
          "error"
        );
        return;
      }
      showMessage("Could not preview the next workflow stage.", "error");
    } finally {
      setBuildingSpec(null);
    }
  };

  const linkedTasksRef = useRef<Record<string, LinkedTask[]>>({});
  linkedTasksRef.current = linkedTasks;
  const inFlightPathsRef = useRef<Set<string>>(new Set());
  const emptyPollCountRef = useRef<Record<string, number>>({});
  const pollTimersRef = useRef<Record<string, ReturnType<typeof setInterval>>>({});

  const stopPollTimer = (targetPath: string) => {
    if (pollTimersRef.current[targetPath]) {
      clearInterval(pollTimersRef.current[targetPath]);
      delete pollTimersRef.current[targetPath];
    }
    delete emptyPollCountRef.current[targetPath];
  };

  const fetchLinkedTasks = async (path: string): Promise<LinkedTask[] | null> => {
    if (inFlightPathsRef.current.has(path)) return null;
    inFlightPathsRef.current.add(path);
    try {
      const encodedPath = encodeURIComponent(path);
      const res = await api.get<SpecTasksResponse>(`/specs/${encodedPath}/tasks`);
      const nextTasks = res.tasks || [];
      linkedTasksRef.current = { ...linkedTasksRef.current, [path]: nextTasks };
      setLinkedTasks((prev) => ({ ...prev, [path]: nextTasks }));
      setClaimsMap((prev) => ({ ...prev, [path]: res.claims || [] }));
      return nextTasks;
    } catch {
      // Non-fatal: linked tasks are supplemental progress info.
      return linkedTasksRef.current[path] ?? [];
    } finally {
      inFlightPathsRef.current.delete(path);
    }
  };

  const runBuildPollTick = async (path: string) => {
    if (typeof document !== "undefined" && document.hidden) return;
    const tasks = await fetchLinkedTasks(path);
    if (tasks === null) return;
    fetchDocs();
    bumpTasks();
    bumpAgents();
    if (tasks.length === 0) {
      const count = (emptyPollCountRef.current[path] ?? 0) + 1;
      emptyPollCountRef.current[path] = count;
      if (count >= 15) {
        stopPollTimer(path);
      }
      return;
    }
    emptyPollCountRef.current[path] = 0;
    if (tasks.every((t) => t.status === "closed")) {
      stopPollTimer(path);
    }
  };

  // Live progress polling. One 2000ms timer per building spec path, driven via
  // refs so linkedTasks state updates never recreate timers or trigger a loop.
  useEffect(() => {
    const activePaths = Object.keys(buildResult).filter(
      (p) => (buildResult[p]?.agents?.length ?? 0) > 0
    );
    for (const path of activePaths) {
      if (pollTimersRef.current[path]) continue;
      const existing = linkedTasksRef.current[path] || [];
      if (existing.length > 0 && existing.every((t) => t.status === "closed")) {
        continue;
      }
      emptyPollCountRef.current[path] = 0;
      void fetchLinkedTasks(path);
      pollTimersRef.current[path] = setInterval(() => {
        void runBuildPollTick(path);
      }, 2000);
    }
    for (const path of Object.keys(pollTimersRef.current)) {
      if (!activePaths.includes(path)) {
        stopPollTimer(path);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [buildResult]);

  // Resume active build polls on tab visibility return and clean up all timers on unmount.
  useEffect(() => {
    const onVisibilityChange = () => {
      if (typeof document !== "undefined" && !document.hidden) {
        for (const path of Object.keys(pollTimersRef.current)) {
          void runBuildPollTick(path);
        }
      }
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      for (const path of Object.keys(pollTimersRef.current)) {
        clearInterval(pollTimersRef.current[path]);
        delete pollTimersRef.current[path];
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleToggleExpand = (path: string) => {
    if (expandedPath === path) {
      setExpandedPath(null);
    } else {
      setExpandedPath(path);
      // Fetch linked tasks when expanding
      if (!linkedTasks[path]) {
        fetchLinkedTasks(path);
      }
    }
  };

  // Probe review records for assigned builder agents on the currently expanded
  // in-progress spec so ReceiptPanel (and ReviewGate) can mount once a builder
  // finishes or enters independent review even before its task closes.
  useEffect(() => {
    if (!expandedPath) return;
    const tasksForExpanded = linkedTasks[expandedPath] || [];
    const agentNames = Array.from(
      new Set(
        tasksForExpanded
          .filter((t) => t.status === "open" && t.assigned_agent)
          .map((t) => t.assigned_agent as string)
      )
    );
    if (agentNames.length === 0) return;
    let cancelled = false;
    void Promise.all(
      agentNames.map(async (name) => {
        try {
          const res = await api.get<unknown>(`/agents/${encodeURIComponent(name)}/review`);
          const normalized = normalizeReviewRecord(res);
          if (!cancelled) {
            setSpecAgentReviews((prev) =>
              prev[name] === normalized ? prev : { ...prev, [name]: normalized }
            );
          }
        } catch {
          if (!cancelled) {
            setSpecAgentReviews((prev) =>
              prev[name] === null ? prev : { ...prev, [name]: null }
            );
          }
        }
      })
    );
    return () => {
      cancelled = true;
    };
  }, [expandedPath, linkedTasks]);

  // Parse acceptance criteria from body if backend does not provide them
  const getAcceptanceCriteria = (doc: Spec): AcceptanceCriterion[] => {
    if (doc.acceptance_criteria && doc.acceptance_criteria.length > 0) {
      return doc.acceptance_criteria;
    }
    // Fallback: parse from body markdown
    const criteria: AcceptanceCriterion[] = [];
    if (!doc.body) return criteria;
    const lines = doc.body.split("\n");
    for (const line of lines) {
      const trimmed = line.trim();
      if (trimmed.startsWith("- [x] ")) {
        criteria.push({ text: trimmed.slice(6), checked: true });
      } else if (trimmed.startsWith("- [ ] ")) {
        criteria.push({ text: trimmed.slice(6), checked: false });
      }
    }
    return criteria;
  };

  // Clean up pending skeleton rows once the real spec they stand in for
  // shows up in docs. Match on promotedPath when the backend returned one,
  // otherwise on title. This is the hand-off: the skeleton vanishes in the
  // same render tick the real row appears, so there is never a duplicate.
  useEffect(() => {
    for (const pending of Object.values(pendingSpecsMap)) {
      if (pending.status === "error") continue;
      const match = docs.find(
        (d) =>
          (pending.promotedPath && d.path === pending.promotedPath) ||
          (!pending.promotedPath && d.title === pending.title)
      );
      if (match) removePendingSpec(pending.tempId);
    }
  }, [docs, pendingSpecsMap, removePendingSpec]);

  const pendingList = Object.values(pendingSpecsMap);

  // Stage-based filtering. Done specs never show in the tabs: they live
  // behind the Completed specs button, and "All" adds up to Draft + Ready +
  // In Progress, the same set the sidebar badge counts (→2624, →2623).
  const notDoneDocs = docs.filter((d) => getDocStage(d) !== "complete");
  const doneDocs = docs
    .filter((d) => getDocStage(d) === "complete")
    .sort((a, b) => {
      const diff = getSpecSortTimeMs(b) - getSpecSortTimeMs(a);
      return diff !== 0 ? diff : a.title.localeCompare(b.title);
    });
  const normalizedHistoryQuery = historyQuery.trim().toLowerCase();
  const visibleDoneDocs = normalizedHistoryQuery
    ? doneDocs.filter((d) => {
        const haystacks = [
          d.title,
          d.spec_id,
          d.filename,
          d.path,
          d.body,
        ];
        return haystacks.some(
          (val) => val && val.toLowerCase().includes(normalizedHistoryQuery)
        );
      })
    : doneDocs;

  const showSpecStageFilters = planTypeFilter === "specs";
  const stageFiltered = !showSpecStageFilters
    ? notDoneDocs
    : showHistory
      ? visibleDoneDocs
      : stageFilter === "all"
        ? notDoneDocs
        : docs.filter((d) => getDocStage(d) === stageFilter);

  const stageCountByKey = (key: string) =>
    key === "all"
      ? notDoneDocs.length
      : docs.filter((d) => getDocStage(d) === key).length;

  const stagePills: { key: StageFilter; label: string }[] = [
    { key: "all",         label: "All" },
    { key: "draft",       label: "Draft" },
    { key: "ready",       label: "Ready" },
    { key: "in_progress", label: "In Progress" },
  ];

  const taskPlans = externalPlans.filter((p) => getPlanCategory(p) === "task_plan");
  const localPlans = externalPlans.filter((p) => getPlanCategory(p) === "local_plan");

  const showSpecsList = planTypeFilter === "all" || planTypeFilter === "specs";
  const showExternalPlans =
    planTypeFilter === "task_plans" ||
    planTypeFilter === "local_plans" ||
    planTypeFilter === "all";

  const visibleSpecs = showSpecsList ? stageFiltered : [];
  const visibleExternalPlans =
    planTypeFilter === "task_plans"
      ? taskPlans
      : planTypeFilter === "local_plans"
        ? localPlans
        : showExternalPlans
          ? externalPlans
          : [];

  const taskPlansTotal =
    typeof planCountsMeta.total_task_plans === "number"
      ? Math.max(taskPlans.length, planCountsMeta.total_task_plans)
      : taskPlans.length;
  const localPlansTotal =
    typeof planCountsMeta.total_local_plans === "number"
      ? Math.max(localPlans.length, planCountsMeta.total_local_plans)
      : typeof planCountsMeta.total_plans === "number"
        ? Math.max(localPlans.length, planCountsMeta.total_plans)
        : localPlans.length;
  const totalActivePlansCount = notDoneDocs.length + taskPlansTotal + localPlansTotal;

  const planTypeTabItems = [
    {
      id: "all",
      label: "All",
      count: !loadingDocs && !loadingInitialPlans ? totalActivePlansCount : undefined,
      testId: "plan-type-filter-all",
    },
    {
      id: "specs",
      label: "Specs",
      count: !loadingDocs ? notDoneDocs.length : undefined,
      testId: "plan-type-filter-specs",
    },
    {
      id: "task_plans",
      label: "Task plans",
      count: !loadingInitialPlans ? taskPlansTotal : undefined,
      testId: "plan-type-filter-task_plans",
    },
    {
      id: "local_plans",
      label: "Local plans",
      count: !loadingInitialPlans ? localPlansTotal : undefined,
      testId: "plan-type-filter-local_plans",
    },
  ];

  // Unified items for search, sort, and date grouping
  type UnifiedPlanItem =
    | { kind: "spec"; key: string; title: string; updatedMs: number; createdMs: number; doc: Spec }
    | { kind: "external"; key: string; title: string; updatedMs: number; createdMs: number; plan: PlanCandidate };

  const normalizedPlansQuery = !showHistory ? plansQuery.trim().toLowerCase() : "";

  const unifiedItems: UnifiedPlanItem[] = [
    ...visibleSpecs.map((doc): UnifiedPlanItem => ({
      kind: "spec",
      key: `spec:${doc.path}`,
      title: doc.title || doc.filename || doc.path,
      updatedMs: getSpecUpdatedMs(doc),
      createdMs: getSpecCreatedMs(doc),
      doc,
    })),
    ...visibleExternalPlans.map((plan): UnifiedPlanItem => ({
      kind: "external",
      key: `plan:${plan.path}`,
      title: plan.title || plan.filename || plan.name || getRepoBasename(plan.path),
      updatedMs: getPlanUpdatedMs(plan),
      createdMs: getPlanCreatedMs(plan),
      plan,
    })),
  ];

  const searchedUnifiedItems = normalizedPlansQuery
    ? unifiedItems.filter((item) => {
        if (item.kind === "spec") {
          const d = item.doc;
          return [d.title, d.spec_id, d.filename, d.path, getRepoBasename(d.repo_path), d.body].some(
            (val) => val && val.toLowerCase().includes(normalizedPlansQuery)
          );
        }
        const p = item.plan;
        return [item.title, p.filename, p.name, p.path, p.repo_name, p.preview, p.body].some(
          (val) => val && val.toLowerCase().includes(normalizedPlansQuery)
        );
      })
    : unifiedItems;

  const sortedUnifiedItems = [...searchedUnifiedItems].sort((a, b) => {
    if (sortBy === "alpha") {
      return a.title.localeCompare(b.title, undefined, { sensitivity: "base" });
    }
    const diff = sortBy === "created" ? b.createdMs - a.createdMs : b.updatedMs - a.updatedMs;
    if (diff !== 0) return diff;
    return a.title.localeCompare(b.title, undefined, { sensitivity: "base" });
  });

  const groupedUnifiedItems = (() => {
    const now = new Date();
    const buckets: Record<DateGroupId, UnifiedPlanItem[]> = {
      today: [],
      yesterday: [],
      this_week: [],
      earlier: [],
    };
    for (const item of sortedUnifiedItems) {
      const ts = sortBy === "created" ? item.createdMs : item.updatedMs;
      buckets[getDateGroupId(ts, now)].push(item);
    }
    return DATE_GROUP_ORDER
      .map((g) => ({ ...g, items: buckets[g.id] }))
      .filter((g) => g.items.length > 0);
  })();

  const isListLoading =
    loading ||
    // Show whichever half arrives first. Placeholders are only for an empty page.
    (planTypeFilter === "all" && (loadingDocs || loadingInitialPlans) && totalActivePlansCount === 0) ||
    (planTypeFilter === "specs" && loadingDocs) ||
    ((planTypeFilter === "task_plans" || planTypeFilter === "local_plans") && loadingInitialPlans);

  // Husks in the current stage-filtered view
  const visibleHusks = visibleSpecs.filter((d) => d.husk);

  const stageTabItems = stagePills.map((p) => {
    const count = stageCountByKey(p.key);
    return {
      id: p.key,
      label: p.label,
      count: count > 0 && p.key !== "all" ? count : undefined,
      testId: `stage-filter-${p.key}`,
    };
  });

  const showHistoryButton = (
    <button
      type="button"
      data-testid="show-history-button"
      aria-pressed={showHistory}
      onClick={() => setShowHistory((v) => !v)}
      title={
        showHistory
          ? "Go back to the specs you are still working on."
          : "See the specs you already finished."
      }
      className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition-colors border ${
        showHistory
          ? "bg-blue-600 border-blue-600 text-white"
          : "bg-slate-100/90 dark:bg-slate-900/70 border-slate-200 dark:border-slate-800 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
      }`}
    >
      Completed specs
      {doneDocs.length > 0 && (
        <span className="ml-0.5 text-xs opacity-80 tabular-nums">{doneDocs.length}</span>
      )}
    </button>
  );

  const pageBody = (
      <div data-tour="specs">
        <PageHeader
          title="Plans"
          badge={
            <span className="bg-blue-500 text-white text-xs rounded-full px-2 tabular-nums">
              {totalActivePlansCount}
            </span>
          }
          secondaryActions={
            <div className="relative" ref={importMenuRef}>
              <Button
                variant="secondary"
                size="md"
                data-testid="import-menu-button"
                aria-haspopup="menu"
                aria-expanded={showImportMenu}
                onClick={() => setShowImportMenu((v) => !v)}
              >
                <span className="inline-flex items-center gap-1">
                  Import
                  <Icon name="expand_more" size={16} />
                </span>
              </Button>
              {showImportMenu && (
                <div
                  role="menu"
                  aria-label="Import options"
                  data-testid="import-menu"
                  className="absolute right-0 mt-1.5 w-52 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-lg py-1 z-30"
                >
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="import-from-plan-button"
                    onClick={() => {
                      setShowImportMenu(false);
                      void handleOpenPlanImport();
                    }}
                    className="w-full flex items-center gap-2 px-3 py-2 text-left text-sm text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                  >
                    <Icon name="description" size={16} className="text-slate-400 dark:text-slate-500" />
                    Import from plan
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="import-spec-button"
                    onClick={() => {
                      setShowImportMenu(false);
                      navigate("/specs/import");
                    }}
                    className="w-full flex items-center gap-2 px-3 py-2 text-left text-sm text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                  >
                    <Icon name="upload_file" size={16} className="text-slate-400 dark:text-slate-500" />
                    Import spec file
                  </button>
                </div>
              )}
            </div>
          }
          primaryAction={
            <Button
              variant="primary"
              size="md"
              icon="add"
              onClick={() => setShowWizard(true)}
            >
              New Spec
            </Button>
          }
        />

        <DamagedFilesNotice />

        <PageExplainer
          testId="specs-onboarding"
          title="What are Plans?"
          description="Plans brings together formal Specs, Task plans generated with an agent, and Local plans from your project in one place."
          chatHint="Add them here or tell an AI to in chat."
          secondaryText="Specs are structured plans with acceptance criteria that you can promote, break into tasks, and build with agents."
          learnMoreLabel="Learn what a spec is (and isn't)"
          learnMoreTo="/specs/faq"
          dismissKey={SPECS_ONBOARDING_KEY}
          variant="card"
          className="mb-3 sm:mb-4"
        />

        {/* Plan-type filter tabs */}
        <FilterTabs
          variant="underline"
          semantics="tabs"
          ariaLabel="Plan types"
          testId="plan-type-filters"
          items={planTypeTabItems}
          activeId={planTypeFilter}
          onChange={(id) => {
            const next = id as PlanTypeFilter;
            setPlanTypeFilter(next);
            if (next !== "specs") {
              setShowHistory(false);
              setStageFilter("all");
            }
          }}
          className="mb-3"
        />

        {/* Toolbar: search + sort */}
        <div className="flex flex-wrap items-center gap-2.5 mb-3" data-testid="plans-toolbar">
          {showHistory && doneDocs.length > 0 ? (
            <div className="relative flex-1 min-w-[200px]">
              <Icon
                name="search"
                size={16}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400 dark:text-slate-500"
              />
              <input
                type="search"
                data-testid="history-search-input"
                value={historyQuery}
                onChange={(e) => setHistoryQuery(e.target.value)}
                placeholder="Search finished specs..."
                aria-label="Search finished specs"
                className="w-full pl-9 pr-3 py-1.5 rounded-lg text-sm bg-white dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800 text-slate-900 dark:text-white placeholder:text-slate-400 focus:outline-none focus:border-blue-500"
              />
            </div>
          ) : (
            <div className="relative flex-1 min-w-[200px]">
              <Icon
                name="search"
                size={16}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400 dark:text-slate-500"
              />
              <input
                type="search"
                data-testid="plans-search-input"
                value={plansQuery}
                onChange={(e) => setPlansQuery(e.target.value)}
                placeholder="Search plans..."
                aria-label="Search plans"
                className="w-full pl-9 pr-3 py-1.5 rounded-lg text-sm bg-white dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800 text-slate-900 dark:text-white placeholder:text-slate-400 focus:outline-none focus:border-blue-500"
              />
            </div>
          )}
          {showHistory && normalizedHistoryQuery && (
            <span className="text-xs text-slate-500 dark:text-slate-400 whitespace-nowrap tabular-nums">
              {visibleDoneDocs.length} of {doneDocs.length}
            </span>
          )}
          <label className="inline-flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400 shrink-0">
            <span className="sr-only">Sort plans</span>
            <select
              data-testid="plans-sort-select"
              aria-label="Sort plans"
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as PlanSortBy)}
              className="px-2.5 py-1.5 rounded-lg text-sm bg-white dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800 text-slate-700 dark:text-slate-200 focus:outline-none focus:border-blue-500 cursor-pointer"
            >
              <option value="updated">Last updated</option>
              <option value="created">Created</option>
              <option value="alpha">A to Z</option>
            </select>
          </label>
        </div>

        {/* Stage filter pills + Completed specs toggle (shown ONLY on Specs tab) */}
        {showSpecStageFilters && (
          <FilterTabs
            variant="pills"
            accent="blue"
            items={stageTabItems}
            activeId={showHistory ? "" : stageFilter}
            onChange={(id) => {
              setShowHistory(false);
              setStageFilter(id as StageFilter);
            }}
            trailing={showHistoryButton}
            className="mb-4"
          />
        )}

        {/* Bulk empty-draft delete: appears when 2+ empty drafts are visible */}
        {visibleHusks.length >= 2 && (
          <div className="flex items-center gap-3 mb-4 px-3 py-2 bg-slate-50/40 dark:bg-slate-800/40 border border-slate-200 dark:border-slate-700/50 rounded-lg w-fit">
            <span className="text-xs text-slate-600 dark:text-slate-400">
              {visibleHusks.length} empty drafts detected
            </span>
            <button
              type="button"
              data-testid="delete-all-husks-button"
              onClick={handleDeleteOldHusks}
              className="text-xs text-red-600 dark:text-red-400 hover:text-red-700 dark:hover:text-red-300 font-medium"
            >
              Delete empty drafts older than 7 days
            </button>
          </div>
        )}

        {showWizard && (
          <SpecWizard
            onComplete={(_path) => {
              setShowWizard(false);
              showMessage("Spec created from wizard!");
              fetchDocs();
            }}
            onCancel={() => setShowWizard(false)}
          />
        )}

        {/* Status message */}
        {message && (
          <div
            className={`text-sm rounded-lg px-4 py-2 mb-4 ${
              messageType === "success"
                ? "bg-green-500/20 text-green-600 dark:text-green-400"
                : "bg-red-500/20 text-red-600 dark:text-red-400"
            }`}
          >
            {message}
          </div>
        )}

        {/* Break into Tasks error banner */}
        {decomposeError && (
          <div className="mb-4" data-testid="decompose-error">
            <ErrorBanner message={decomposeError} />
          </div>
        )}

        {/* Pending skeleton rows (optimistic "Make spec" clicks). */}
        {pendingList.length > 0 && (
          <div className="divide-y divide-slate-200/70 dark:divide-slate-800/70 mb-3" data-testid="pending-specs-list">
            {pendingList.map((p) => (
              <div
                key={p.tempId}
                className="py-3 px-3 bg-slate-50/60 dark:bg-slate-900/40"
                data-testid="pending-spec-card"
                data-status={p.status}
              >
                <div className="flex items-center gap-3">
                  {p.status === "generating" && (
                    <span
                      className="block w-4 h-4 border-2 border-blue-400 border-t-transparent rounded-full animate-spin flex-shrink-0"
                      role="status"
                      aria-label="Generating"
                    />
                  )}
                  {p.status === "error" && (
                    <Icon name="error" className="text-red-600 dark:text-red-400" size={18} />
                  )}
                  <div className="flex-1 min-w-0">
                    <p className="text-slate-900 dark:text-white text-sm font-medium truncate">
                      {p.title}
                    </p>
                    {p.status === "generating" && (
                      <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
                        Generating acceptance criteria...
                      </p>
                    )}
                    {p.status === "error" && (
                      <p className="text-xs text-red-700 dark:text-red-300 mt-0.5">
                        {p.errorMsg || "Could not create the spec. Try again."}
                      </p>
                    )}
                  </div>
                  {p.status === "generating" && (
                    <span
                      className="px-2 py-0.5 rounded-full text-xs font-medium bg-slate-500/20 text-slate-700 dark:text-slate-300"
                      data-testid="pending-spec-status"
                    >
                      Generating...
                    </span>
                  )}
                  {p.status === "error" && (
                    <button
                      type="button"
                      onClick={() => removePendingSpec(p.tempId)}
                      className="text-xs text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 underline"
                      data-testid="dismiss-pending-spec"
                    >
                      Dismiss
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Spec & plan list */}
        {sortedUnifiedItems.length === 0 && pendingList.length === 0 ? (
          isListLoading ? (
            <div
              role="status"
              aria-label="Loading plans"
              data-testid="plans-loading-skeleton"
              className="divide-y divide-slate-200/70 dark:divide-slate-800/70"
            >
              {Array.from({ length: 6 }).map((_, idx) => (
                <div key={idx} className="py-3 px-3 flex items-center gap-3 animate-pulse">
                  <div className="w-4 h-4 rounded bg-slate-200 dark:bg-slate-800 flex-shrink-0" />
                  <div className="flex-1 min-w-0 space-y-1.5">
                    <div className="h-3.5 w-1/3 rounded bg-slate-200 dark:bg-slate-800" />
                    <div className="h-3 w-2/3 rounded bg-slate-100 dark:bg-slate-800/70" />
                  </div>
                  <div className="h-3 w-14 rounded bg-slate-200 dark:bg-slate-800 hidden sm:block" />
                </div>
              ))}
            </div>
          ) : (
            <EmptyState
              icon={normalizedPlansQuery ? "search" : "description"}
              title={
                normalizedPlansQuery
                  ? "No matching plans"
                  : planTypeFilter === "task_plans"
                    ? "No task plans yet"
                    : planTypeFilter === "local_plans"
                      ? "No local plans yet"
                      : showHistory && doneDocs.length > 0 && normalizedHistoryQuery
                        ? "No matching finished specs"
                        : showHistory
                          ? "No finished specs yet"
                          : "No specs yet"
              }
              description={
                normalizedPlansQuery
                  ? "Try a different search term."
                  : planTypeFilter === "task_plans"
                    ? 'Plans created with "Plan with an agent" will show up here.'
                    : planTypeFilter === "local_plans"
                      ? "Markdown plans in your project's plans/ folder or ~/.youros/plans/ will show up here."
                      : showHistory && doneDocs.length > 0 && normalizedHistoryQuery
                        ? "Try a different search term."
                        : showHistory
                          ? "Specs you finish will show up here."
                          : "Create a draft to start planning."
              }
            />
          )
        ) : sortedUnifiedItems.length === 0 ? null : (
          (() => {
            const renderUnifiedItem = (item: UnifiedPlanItem) => {
              if (item.kind === "spec") {
                const doc = item.doc;
                const isExpanded = expandedPath === doc.path;
                const criteria = getAcceptanceCriteria(doc);
                const tasks = linkedTasks[doc.path] || [];
                const hasTaskSummary = doc.task_summary && doc.task_summary.total > 0;
                const specPreview = doc.body ? cleanPreviewSnippet(specPreviewLine(doc.body)) : "";
                const isOverflowOpen = openOverflowKey === item.key;

                return (
                  <div
                    key={doc.path}
                    ref={(el) => { specRowRefs.current[doc.path] = el; }}
                    className="group transition-colors"
                  >
                    {/* Compact borderless row header */}
                    <div
                      className="py-2.5 px-3 cursor-pointer hover:bg-slate-50/90 dark:hover:bg-slate-800/40 transition-colors rounded-lg"
                      onClick={() => handleToggleExpand(doc.path)}
                      data-testid="spec-card"
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-start gap-2.5 min-w-0 flex-1">
                          <Icon
                            name={isExpanded ? "expand_more" : "chevron_right"}
                            className="text-slate-400 dark:text-slate-500 flex-shrink-0 mt-0.5"
                            size={18}
                          />
                          <div className="mt-0.5">
                            <PlanTypeIcon kind="spec" />
                          </div>
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                              {doc.spec_id && (
                                <span
                                  className="flex-shrink-0 font-mono text-[11px] font-medium text-slate-600 dark:text-slate-400 bg-slate-100 dark:bg-slate-800 px-1.5 py-0.5 rounded"
                                  data-testid="spec-id-badge"
                                >
                                  {doc.spec_id}
                                </span>
                              )}
                              {renamingPath === doc.path ? (
                                <input
                                  autoFocus
                                  data-testid="rename-spec-input"
                                  className="text-slate-900 dark:text-white text-sm font-medium bg-transparent border-b border-blue-400 focus:outline-none min-w-0 flex-1"
                                  value={renameTitle}
                                  onChange={(e) => setRenameTitle(e.target.value)}
                                  onBlur={(e) => { e.stopPropagation(); handleRename(doc); }}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); handleRename(doc); }
                                    if (e.key === "Escape") { e.stopPropagation(); setRenamingPath(null); }
                                  }}
                                  onClick={(e) => e.stopPropagation()}
                                />
                              ) : (
                                <p className="text-slate-900 dark:text-slate-100 text-sm font-medium leading-snug line-clamp-2">
                                  {doc.title}
                                </p>
                              )}
                              <StageChip
                                stage={getDocStage(doc)}
                                title={(() => {
                                  const active = (claimsMap[doc.path] ?? []).filter(c => c.source !== 'build');
                                  if (active.length === 0) return undefined;
                                  const header = active.length === 1 ? '1 active claim:' : `${active.length} active claims:`;
                                  const lines = active.map(c => `• ${c.agent} in ${c.source} · ${formatRelative(c.started_at)}`);
                                  return [header, ...lines].join('\n');
                                })()}
                              />
                              {(claimsMap[doc.path] ?? [])
                                .filter((c) => c.source !== "build")
                                .map((c, i) => (
                                  <ClaimSourceChip key={i} agent={c.agent} source={c.source} started_at={c.started_at} />
                                ))}
                              {doc.needs_clarity && (
                                <NeedsClarityChip
                                  mode="spec"
                                  checks={doc.clear_to_build_checks}
                                  specPath={doc.path}
                                  stage={getDocStage(doc)}
                                />
                              )}
                              {doc.husk && (
                                <span
                                  className="px-2 py-0.5 rounded-full text-xs font-medium bg-amber-500/20 text-amber-600 dark:text-amber-400"
                                  data-testid="husk-tag"
                                  title={doc.husk_reason ?? "empty or placeholder draft"}
                                >
                                  Empty draft
                                </span>
                              )}
                              {doc.repo_path && getRepoBasename(doc.repo_path) && (
                                <span
                                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-100 text-slate-700 border border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700 flex-shrink-0"
                                  data-testid="spec-repo-pill"
                                  title={doc.repo_path}
                                >
                                  <Icon name="folder" size={11} className="text-slate-500 dark:text-slate-400" />
                                  {getRepoBasename(doc.repo_path)}
                                </span>
                              )}
                              {(() => {
                                const liveNext = nextStepByPath[doc.path];
                                if (liveNext && liveNext.row <= 10 && liveNext.status_label) {
                                  return (
                                    <span
                                      className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-amber-50 text-amber-800 border border-amber-200 dark:bg-amber-500/15 dark:text-amber-300 dark:border-amber-500/30 flex-shrink-0"
                                      data-testid="spec-delivery-state-badge"
                                    >
                                      {liveNext.status_label}
                                    </span>
                                  );
                                }
                                if (
                                  (doc.delivery_state === "ready_for_review" ||
                                    doc.delivery_state === "merged") &&
                                  getDocStage(doc) !== "complete"
                                ) {
                                  return (
                                    <span
                                      className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-amber-50 text-amber-800 border border-amber-200 dark:bg-amber-500/15 dark:text-amber-300 dark:border-amber-500/30 flex-shrink-0"
                                      data-testid="spec-delivery-state-badge"
                                    >
                                      Ready for review
                                    </span>
                                  );
                                }
                                return null;
                              })()}
                            </div>

                            {doc.status_warning && (
                              <p
                                className="mt-1 w-fit px-2 py-0.5 rounded-full text-xs font-medium bg-amber-500/20 text-amber-600 dark:text-amber-400"
                                data-testid="spec-status-warning"
                                title="Informational only, nothing is blocked."
                              >
                                {doc.status_warning}
                              </p>
                            )}

                            {/* Collapsed preview */}
                            {!isExpanded && specPreview && (
                              <p className="text-slate-500 dark:text-slate-400 text-xs mt-0.5 line-clamp-1">
                                {specPreview}
                              </p>
                            )}
                          </div>
                        </div>

                        <div className="flex items-center gap-3 flex-shrink-0 pt-0.5">
                          {doc.no_ac_needed ? (
                            <span className="text-slate-500 text-[11px] font-medium hidden md:block">
                              No AC
                            </span>
                          ) : (criteria.length > 0 || hasTaskSummary) ? (
                            <div
                              className="hidden md:flex items-center gap-1.5 text-[11px] font-medium text-slate-500 dark:text-slate-400"
                              data-testid="spec-progress-strip"
                            >
                              {criteria.length > 0 &&
                                criteria.every((c) => c.checked) &&
                                !(nextStepByPath[doc.path] && nextStepByPath[doc.path]!.row <= 9) && (
                                <>
                                  <span
                                    className="text-emerald-600 dark:text-emerald-400"
                                    data-testid="ready-to-build-label"
                                  >
                                    Ready
                                  </span>
                                  <span>·</span>
                                </>
                              )}
                              {criteria.length > 0 && (
                                <span>✓ {criteria.filter((c) => c.checked).length}/{criteria.length} verified</span>
                              )}
                              {criteria.length > 0 && hasTaskSummary && <span>·</span>}
                              {hasTaskSummary && (
                                <span>🔨 {doc.task_summary!.closed}/{doc.task_summary!.total} built</span>
                              )}
                            </div>
                          ) : (
                            <span className="text-slate-400 dark:text-slate-500 text-[11px] font-medium hidden md:block">
                              No criteria yet
                            </span>
                          )}
                          {doc.created_at && (
                            <span className="text-slate-500 dark:text-slate-400 text-xs hidden sm:block tabular-nums">
                              {(() => {
                                const d = new Date(doc.created_at)
                                return isNaN(d.getTime()) ? '' : d.toLocaleDateString()
                              })()}
                            </span>
                          )}
                          <div className="relative" data-overflow-container="true">
                            <button
                              type="button"
                              aria-label="More actions"
                              aria-haspopup="menu"
                              aria-expanded={isOverflowOpen}
                              data-testid="spec-overflow-button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setOpenOverflowKey((prev) => (prev === item.key ? null : item.key));
                              }}
                              className="p-1 rounded-md text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-200/70 dark:hover:bg-slate-700/70 opacity-100 sm:opacity-60 sm:group-hover:opacity-100 focus:opacity-100 transition-opacity"
                            >
                              <Icon name="more_horiz" size={18} />
                            </button>
                            {isOverflowOpen && (
                              <div
                                role="menu"
                                data-testid="row-overflow-menu"
                                onClick={(e) => e.stopPropagation()}
                                className="absolute right-0 mt-1 w-44 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-lg py-1 z-30"
                              >
                                <button
                                  type="button"
                                  role="menuitem"
                                  aria-label="Review spec"
                                  data-testid="review-spec-button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setOpenOverflowKey(null);
                                    setSpawnAgentSpec({ path: doc.path, title: doc.title, checks: doc.clear_to_build_checks });
                                  }}
                                  className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                                >
                                  <Icon name="rate_review" size={15} className="text-slate-400" />
                                  Review spec
                                </button>
                                <button
                                  type="button"
                                  role="menuitem"
                                  aria-label="Copy spec"
                                  data-testid="copy-spec-button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setOpenOverflowKey(null);
                                    handleCopySpec(doc);
                                  }}
                                  className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                                >
                                  <Icon name="content_copy" size={15} className="text-slate-400" />
                                  Copy spec
                                </button>
                                <button
                                  type="button"
                                  role="menuitem"
                                  aria-label="Rename spec"
                                  data-testid="rename-spec-button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setOpenOverflowKey(null);
                                    setRenamingPath(doc.path);
                                    setRenameTitle(doc.title);
                                  }}
                                  className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                                >
                                  <Icon name="edit" size={15} className="text-slate-400" />
                                  Rename spec
                                </button>
                                <button
                                  type="button"
                                  role="menuitem"
                                  aria-label="Delete spec"
                                  data-testid="delete-spec-button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setOpenOverflowKey(null);
                                    deleteSpec(doc);
                                  }}
                                  className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/10 transition-colors"
                                >
                                  <Icon name="delete" size={15} />
                                  Delete spec
                                </button>
                              </div>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>

                  {/* Expanded detail view */}
                  {isExpanded && (
                    <div className="border-t border-slate-200 dark:border-slate-800 px-5 pb-5" data-testid="spec-detail">
                      {/* Spec body: read mode or inline editor */}
                      <div className="mt-4">
                        {editingPath === doc.path ? (
                          <div className="space-y-2">
                            <textarea
                              data-testid="spec-body-textarea"
                              className="w-full h-64 bg-slate-100 dark:bg-slate-800 border border-slate-600 rounded-lg p-3 text-sm text-slate-800 dark:text-slate-200 font-mono resize-y focus:outline-none focus:border-blue-500"
                              value={editBody}
                              onChange={(e) => setEditBody(e.target.value)}
                              onClick={(e) => e.stopPropagation()}
                            />
                            <div className="flex gap-2 items-center">
                              <button
                                type="button"
                                data-testid="save-spec-body-button"
                                onClick={(e) => { e.stopPropagation(); handleSaveBody(doc); }}
                                disabled={editSaving}
                                className="bg-blue-500 hover:bg-blue-600 text-white text-xs font-bold px-3 py-1.5 rounded-lg transition-colors disabled:opacity-50 flex items-center gap-1"
                              >
                                {editSaving ? "Saving..." : "Save"}
                              </button>
                              <button
                                type="button"
                                data-testid="cancel-spec-body-button"
                                onClick={(e) => { e.stopPropagation(); setEditingPath(null); }}
                                className="border border-slate-600 text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 text-xs font-medium px-3 py-1.5 rounded-lg transition-colors"
                              >
                                Cancel
                              </button>

                              <label className="flex items-center gap-2 ml-auto cursor-pointer select-none">
                                <input
                                  type="checkbox"
                                  data-testid="no-ac-needed-checkbox"
                                  checked={!!doc.no_ac_needed}
                                  onChange={(e) => handleToggleNoAcNeeded(doc, e.target.checked)}
                                  className="w-3.5 h-3.5 rounded border-slate-600 bg-slate-800 text-blue-500 focus:ring-blue-500"
                                />
                                <span className="text-xs text-slate-500">No acceptance criteria needed</span>
                              </label>
                            </div>
                          </div>
                        ) : (
                          <div>
                            {doc.body && <SpecBody body={doc.body} />}
                            <div className="flex items-center gap-4 mt-2">
                              <button
                                type="button"
                                data-testid="edit-spec-body-button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setEditBody(doc.body || "");
                                  setEditRevision(doc.spec_revision);
                                  setEditingPath(doc.path);
                                }}
                                className="flex items-center gap-1 text-xs text-slate-500 hover:text-slate-700 dark:hover:text-slate-300 transition-colors"
                              >
                                <Icon name="edit" size={14} />
                                Edit
                              </button>
                              {doc.updated_at_ms && (
                                <span className="text-[10px] text-slate-600 italic">
                                  edited {formatRelative(new Date(doc.updated_at_ms))}
                                </span>
                              )}
                            </div>
                          </div>
                        )}
                      </div>

                      {/* Spec review surface (phase 5): readiness, drift, inherited principles */}
                      <SpecReview specPath={doc.path} />

                      {/* Acceptance criteria */}
                      {criteria.length > 0 && (
                        <AcceptanceCriteria criteria={criteria} />
                      )}

                      {/* →2233: review step. The person ticks the criteria they
                          confirmed themselves and leaves the rest unchecked. This
                          lives apart from the read-only status pills above: the
                          pills report what Verify proved, these boxes record what
                          a human confirmed. */}
                      {doc.status === "complete" && criteria.length > 0 && (
                        <div className="mt-4" data-testid="criteria-review">
                          <h4 className="text-xs font-semibold text-slate-500 uppercase tracking-wider mb-1">
                            Review: confirm criteria
                          </h4>
                          <p className="text-xs text-slate-500 mb-2">
                            Tick what you have confirmed yourself, leave the rest unchecked. Unchecked items never block anything.
                          </p>
                          <ul className="space-y-1.5">
                            {criteria.map((c, i) => (
                              <li key={i}>
                                <label className="flex items-start gap-2 text-sm cursor-pointer select-none">
                                  <input
                                    type="checkbox"
                                    data-testid="criteria-review-checkbox"
                                    checked={c.checked}
                                    onChange={(e) => handleToggleCriterion(doc, c, e.target.checked)}
                                    onClick={(e) => e.stopPropagation()}
                                    className="mt-0.5 w-4 h-4 rounded border-slate-500 bg-transparent text-green-500 focus:ring-green-500 flex-shrink-0"
                                  />
                                  <span className={`min-w-0 break-words ${c.checked ? "text-slate-500" : "text-slate-700 dark:text-slate-300"}`}>
                                    {c.text}
                                  </span>
                                </label>
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {/* Linked tasks */}
                      {tasks.length > 0 && (
                        <LinkedTasksList
                          tasks={tasks}
                          building={!!buildResult[doc.path] && tasks.some((t) => t.status === "open")}
                          onOpenAgent={(name) => navigate(`/agents?agent=${encodeURIComponent(name)}`)}
                        />
                      )}

                      {/* Cryptographic receipt verification for linked spec tasks.
                          Shown once the spec is complete, a linked task has closed, or
                          a builder agent has finished or entered independent review,
                          avoiding premature Missing Proof alarms while agents are still
                          actively starting or building. */}
                      {(() => {
                        const hasClosedTask =
                          tasks.some((t) => t.status === "closed") ||
                          (tasks.length === 0 && (doc.task_summary?.closed ?? 0) > 0);
                        const hasOpenTasks =
                          tasks.some((t) => t.status === "open") ||
                          (doc.task_summary?.open ?? 0) > 0;
                        const builderReadyTask = tasks.find((t) => {
                          const agentStatus = (t.agent_status ?? "").trim().toLowerCase();
                          const reviewState = (t.review_state ?? "").trim().toLowerCase();
                          const hasReviewRecord = Boolean(
                            t.assigned_agent && specAgentReviews[t.assigned_agent]
                          );
                          return (
                            hasReviewRecord ||
                            BUILDER_READY_FOR_RECEIPT_STATUSES.has(agentStatus) ||
                            BUILDER_READY_FOR_RECEIPT_STATUSES.has(reviewState)
                          );
                        });
                        const hasCompletedOrReviewingBuilder = Boolean(builderReadyTask);
                        const receiptTask =
                          tasks.find((t) => t.status === "closed") ??
                          builderReadyTask ??
                          tasks[0];

                        if (
                          doc.status === "complete" ||
                          hasClosedTask ||
                          hasCompletedOrReviewingBuilder
                        ) {
                          return (
                            <ReceiptPanel
                              taskId={receiptTask?.id ?? doc.task_ids?.[0]}
                              agentName={receiptTask?.assigned_agent ?? undefined}
                            />
                          );
                        }

                        const liveNext = nextStepByPath[doc.path];
                        if (
                          (doc.status === "in-progress" || hasOpenTasks) &&
                          (!liveNext || liveNext.row === 3)
                        ) {
                          return (
                            <div
                              className="mt-3 flex items-center gap-2 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/60 px-3 py-2 text-xs text-slate-600 dark:text-slate-400"
                              data-testid="receipt-waiting-note"
                            >
                              <Icon name="schedule" size={14} className="text-slate-500 dark:text-slate-400 flex-shrink-0" />
                              <span>Waiting for first commit and test run from builder agents.</span>
                            </div>
                          );
                        }

                        return null;
                      })()}

                      {/* Cross-session delivery sync: unified card, repo link, handoff prompt, timeline */}
                      <SpecDeliveryPanel
                        doc={doc}
                        criteria={criteria}
                        remotePermission={remotePermission}
                        onUpdated={fetchDocs}
                        onMessage={showMessage}
                        onOpenAgent={(name) => navigate(`/agents?agent=${encodeURIComponent(name)}`)}
                        onNextStepChange={(specPath, info) => {
                          setNextStepByPath((prev) =>
                            prev[specPath] === info.nextStep
                              ? prev
                              : { ...prev, [specPath]: info.nextStep }
                          );
                        }}
                      />

                      {/* Reusable Workflow row & Engineering Plan Suggestion (2D, 2E, 3A) */}
                      {(() => {
                        const override = planWorkflowOverrides[doc.path];
                        const activeWorkflow = resolvePlanWorkflow(doc);
                        const runMode = resolvePlanRunMode(doc);
                        const showSuggestion =
                          !activeWorkflow &&
                          !override?.dismissedSuggestion &&
                          override?.workflowId !== null &&
                          (doc.type === "engineering" ||
                            doc.suggested_workflow_id === "feature_development");
                        const isWfExpanded = Boolean(expandedWorkflowPaths[doc.path]);
                        const isChanging = changingWorkflowPath === doc.path;
                        const isEditing = editingWorkflowPath === doc.path;

                        if (showSuggestion) {
                          return (
                            <div
                              data-testid="workflow-suggestion"
                              className="mt-3 rounded-xl border border-blue-200 dark:border-blue-500/30 bg-blue-50/70 dark:bg-blue-500/10 p-3 space-y-2 text-xs"
                              onClick={(e) => e.stopPropagation()}
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div>
                                  <p className="font-semibold text-slate-900 dark:text-slate-100">
                                    Suggested workflow: Feature development (5 stages)
                                  </p>
                                  <p className="text-slate-600 dark:text-slate-400">
                                    Nothing starts until you choose it and press Build.
                                  </p>
                                </div>
                                {!isReadOnlyPhone && (
                                  <div className="flex flex-wrap items-center gap-2">
                                    <button
                                      type="button"
                                      data-testid="accept-suggested-workflow-button"
                                      onClick={() => void handleSavePlanWorkflow(doc, "feature_development")}
                                      className="min-h-[44px] px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold transition-colors"
                                    >
                                      Use Feature development
                                    </button>
                                    <button
                                      type="button"
                                      data-testid="change-suggested-workflow-button"
                                      onClick={() => setChangingWorkflowPath(isChanging ? null : doc.path)}
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 font-medium transition-colors"
                                    >
                                      Change
                                    </button>
                                    <button
                                      type="button"
                                      data-testid="dismiss-suggested-workflow-button"
                                      onClick={() => void handleSavePlanWorkflow(doc, null)}
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white font-medium transition-colors"
                                    >
                                      Remove
                                    </button>
                                  </div>
                                )}
                              </div>
                              {isChanging && !isReadOnlyPhone && (
                                <div className="flex flex-wrap gap-2 pt-2 border-t border-blue-200/60 dark:border-blue-500/20">
                                  {planWorkflows.map((wf) => (
                                    <button
                                      key={wf.id}
                                      type="button"
                                      onClick={() => {
                                        setChangingWorkflowPath(null);
                                        void handleSavePlanWorkflow(doc, wf.id);
                                      }}
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 font-medium hover:border-blue-500"
                                    >
                                      {wf.name} ({wf.stages.length} stages)
                                    </button>
                                  ))}
                                </div>
                              )}
                            </div>
                          );
                        }

                        if (!activeWorkflow) return null;

                        return (
                          <div
                            data-testid="plan-workflow-row"
                            className="mt-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/60 p-3 space-y-3 text-xs"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <button
                                type="button"
                                data-testid="plan-workflow-toggle"
                                aria-expanded={isWfExpanded}
                                onClick={() =>
                                  setExpandedWorkflowPaths((prev) => ({
                                    ...prev,
                                    [doc.path]: !prev[doc.path],
                                  }))
                                }
                                className="min-h-[44px] inline-flex items-center gap-2 text-left font-medium text-slate-900 dark:text-slate-100"
                              >
                                <Icon
                                  name={isWfExpanded ? "expand_more" : "chevron_right"}
                                  size={16}
                                  className="text-slate-500"
                                />
                                <span className="font-semibold">Workflow:</span>
                                <span>{activeWorkflow.name}</span>
                                <span className="px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300 text-[11px]">
                                  {activeWorkflow.stages.length}{" "}
                                  {activeWorkflow.stages.length === 1 ? "stage" : "stages"}
                                </span>
                              </button>

                              {!isReadOnlyPhone && (
                                <label className="inline-flex items-center gap-1.5 text-slate-600 dark:text-slate-400">
                                  <span>Mode</span>
                                  <select
                                    data-testid="workflow-run-mode-select"
                                    value={runMode}
                                    onChange={(e) =>
                                      void handleSavePlanWorkflow(
                                        doc,
                                        activeWorkflow.id,
                                        activeWorkflow,
                                        e.target.value as "one_stage_at_a_time" | "until_done"
                                      )
                                    }
                                    className="min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-2.5 py-1 text-xs text-slate-900 dark:text-slate-100"
                                  >
                                    <option value="one_stage_at_a_time">One stage at a time</option>
                                    <option value="until_done">Run until done</option>
                                  </select>
                                </label>
                              )}
                            </div>

                            {isWfExpanded && (
                              <div
                                data-testid="plan-workflow-details"
                                className="space-y-3 pt-2 border-t border-slate-200 dark:border-slate-800"
                              >
                                <p className="text-[11px] text-slate-500 dark:text-slate-400">
                                  Each editing stage works in its own project copy. Changes outside the file list cannot be accepted or merged.
                                </p>

                                <ol className="space-y-2">
                                  {activeWorkflow.stages.map((stage, idx) => {
                                    const stageFiles =
                                      stage.files && stage.files.length > 0
                                        ? stage.files
                                        : doc.allowed_files && doc.allowed_files.length > 0
                                          ? doc.allowed_files
                                          : [];
                                    return (
                                      <li
                                        key={stage.id}
                                        data-testid={`workflow-stage-${stage.id}`}
                                        className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/80 p-2.5 space-y-1"
                                      >
                                        <div className="flex flex-wrap items-center justify-between gap-2">
                                          <span className="font-semibold text-slate-900 dark:text-slate-100">
                                            {idx + 1}. {stage.name}
                                          </span>
                                          {isEditing && !isReadOnlyPhone ? (
                                            <select
                                              aria-label={`AI for ${stage.name}`}
                                              data-testid={`workflow-stage-ai-${stage.id}`}
                                              value={stage.provider || "settings"}
                                              onChange={(e) => {
                                                const updated: PlanWorkflowTemplate = {
                                                  ...activeWorkflow,
                                                  version: (activeWorkflow.version || 1) + 1,
                                                  stages: activeWorkflow.stages.map((s) =>
                                                    s.id === stage.id
                                                      ? { ...s, provider: e.target.value }
                                                      : s
                                                  ),
                                                };
                                                void handleSavePlanWorkflow(
                                                  doc,
                                                  updated.id,
                                                  updated
                                                );
                                              }}
                                              className="min-h-[44px] rounded border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-2 py-1 text-xs"
                                            >
                                              <option value="settings">Settings default</option>
                                              <option value="claude">Claude</option>
                                              <option value="codex">Codex</option>
                                              <option value="gemini">Gemini</option>
                                            </select>
                                          ) : (
                                            <span className="text-[11px] px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                                              AI: {formatProviderDisplayName(stage.provider)}
                                            </span>
                                          )}
                                        </div>
                                        <div className="text-[11px] text-slate-600 dark:text-slate-400">
                                          <span>
                                            Files:{" "}
                                            <span className="font-mono">
                                              {stageFiles.length > 0
                                                ? stageFiles.join(", ")
                                                : "From approved plan"}
                                            </span>
                                          </span>
                                          {" · "}
                                          <span>Reviewer: {stage.reviewer || "None"}</span>
                                          {" · "}
                                          <span>
                                            Approvals:{" "}
                                            {stage.approvals && stage.approvals.length > 0
                                              ? stage.approvals.join(", ")
                                              : "None"}
                                          </span>
                                        </div>
                                      </li>
                                    );
                                  })}
                                </ol>

                                {isEditing && (
                                  <p
                                    data-testid="workflow-inline-editor"
                                    className="text-[11px] text-slate-600 dark:text-slate-400"
                                  >
                                    Edits save a new workflow version and affect future runs only. Required human approvals stay locked.
                                  </p>
                                )}

                                {isChanging && !isReadOnlyPhone && (
                                  <div
                                    data-testid="workflow-change-picker"
                                    className="flex flex-wrap gap-2 pt-1"
                                  >
                                    {planWorkflows.map((wf) => (
                                      <button
                                        key={wf.id}
                                        type="button"
                                        onClick={() => {
                                          setChangingWorkflowPath(null);
                                          void handleSavePlanWorkflow(doc, wf.id);
                                        }}
                                        className="min-h-[44px] px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 font-medium hover:border-blue-500"
                                      >
                                        {wf.name} ({wf.stages.length} stages)
                                      </button>
                                    ))}
                                  </div>
                                )}

                                {!isReadOnlyPhone && (
                                  <div className="flex flex-wrap items-center gap-2 pt-1">
                                    <button
                                      type="button"
                                      data-testid="workflow-change-button"
                                      onClick={() =>
                                        setChangingWorkflowPath(isChanging ? null : doc.path)
                                      }
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 font-medium"
                                    >
                                      Change
                                    </button>
                                    <button
                                      type="button"
                                      data-testid="workflow-duplicate-button"
                                      onClick={() =>
                                        void handleDuplicatePlanWorkflow(doc, activeWorkflow)
                                      }
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 font-medium"
                                    >
                                      Duplicate
                                    </button>
                                    <button
                                      type="button"
                                      data-testid="workflow-edit-button"
                                      onClick={() =>
                                        setEditingWorkflowPath(isEditing ? null : doc.path)
                                      }
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 font-medium"
                                    >
                                      {isEditing ? "Done editing" : "Edit"}
                                    </button>
                                    <button
                                      type="button"
                                      data-testid="workflow-remove-button"
                                      onClick={() => void handleSavePlanWorkflow(doc, null)}
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg border border-rose-300 dark:border-rose-500/40 bg-rose-50 dark:bg-rose-500/10 text-rose-800 dark:text-rose-300 font-medium"
                                    >
                                      Remove
                                    </button>
                                    <button
                                      type="button"
                                      data-testid="workflow-save-reuse-button"
                                      onClick={() =>
                                        setSaveReuseModal({
                                          specPath: doc.path,
                                          workflow: activeWorkflow,
                                          name: `${activeWorkflow.name} (Reusable)`,
                                          instructions: activeWorkflow.custom_instructions || "",
                                          confirmedFlagged: false,
                                          saving: false,
                                        })
                                      }
                                      className="min-h-[44px] px-3 py-1.5 rounded-lg bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900 font-semibold"
                                    >
                                      Save workflow for reuse
                                    </button>
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })()}

                      {/* Path */}
                      <div className="flex items-center gap-2 text-xs text-slate-600 mt-4">
                        <Icon name="folder" className="text-sm" />
                        <span className="font-mono">{doc.path}</span>
                      </div>

                      {/* Journey ID (→2516) */}
                      {doc.journey_id && (
                        <div className="flex items-center gap-2 text-xs text-slate-500 mt-1" data-testid="journey-id-row">
                          <Icon name="route" className="text-sm" />
                          <span className="text-slate-400">Journey</span>
                          <span className="font-mono text-slate-300 bg-slate-800/60 px-1.5 py-0.5 rounded" data-testid="journey-id-value">
                            {doc.journey_id}
                          </span>
                        </div>
                      )}

                      {/* Draft step guidance + action buttons (promoted specs use unified SpecDeliveryPanel card) */}
                      <div className="mt-4 space-y-3">
                        {doc.status === "draft" && ((doc.acceptance_criteria?.length ?? 0) > 0 || criteria.length > 0) && (
                          <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-green-500/10 border border-green-500/20">
                            <Icon name="arrow_forward" size={16} className="text-green-600 dark:text-green-400" />
                            <p className="text-xs text-green-700 dark:text-green-300">
                              <span className="font-bold">Next step:</span> {(doc.acceptance_criteria?.length ?? 0) > 0 ? doc.acceptance_criteria!.length : criteria.length} acceptance criteria defined. Promote this draft to lock it in as a spec.
                            </p>
                          </div>
                        )}
                        {doc.status === "draft" && (doc.acceptance_criteria?.length ?? 0) === 0 && criteria.length === 0 && (
                          <div
                            className="flex items-center gap-2 px-3 py-2 rounded-lg bg-slate-50/40 dark:bg-slate-800/40 border border-slate-200 dark:border-slate-700/50"
                            data-testid="no-criteria-indicator"
                          >
                            <Icon name="edit_note" size={14} className="text-slate-600 dark:text-slate-400 flex-shrink-0" />
                            <p className="text-xs text-slate-600 dark:text-slate-400">
                              No acceptance criteria yet. Add checklist items (<code className="text-slate-700 dark:text-slate-300">- [ ] ...</code>) to this draft to unlock promoting.
                            </p>
                          </div>
                        )}

                        {(() => {
                          const parsedAc = getAcceptanceCriteria(doc);
                          const hasAc = (doc.acceptance_criteria?.length ?? 0) > 0 || parsedAc.length > 0;
                          const canBuild = hasAc || doc.no_ac_needed;
                          const totalTasks = doc.task_summary?.total ?? 0;
                          const openTasks = doc.task_summary?.open ?? 0;
                          const allClosed = totalTasks > 0 && openTasks === 0;
                          const pStat = promoteStatus[doc.path];

                          return (
                            <div className="flex flex-col gap-3">
                              <div className="flex flex-wrap gap-2">
                                {!isReadOnlyPhone && doc.status === "draft" && (
                                  <button
                                    onClick={(e) => { e.stopPropagation(); handlePromote(doc.path); }}
                                    disabled={loading || promotingPath === doc.path || !canBuild}
                                    className="min-h-[44px] bg-green-500/20 text-green-600 dark:text-green-400 text-xs font-bold px-3 py-1.5 rounded-lg hover:bg-green-500/30 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
                                    data-testid="promote-button"
                                    title={canBuild ? "Promote this draft to a spec." : "Waiting for acceptance criteria. This button unlocks once at least one checklist item appears."}
                                  >
                                    {promotingPath === doc.path ? (
                                      <span className="block w-3 h-3 border-2 border-green-500 border-t-transparent rounded-full animate-spin" />
                                    ) : (
                                      <Icon name="verified" size={16} />
                                    )}
                                    {promotingPath === doc.path ? "Promoting..." : "Promote to Spec"}
                                  </button>
                                )}
                                {!isReadOnlyPhone && (doc.status === "ready" || doc.status === "spec" as string) && (
                                  <button
                                    onClick={(e) => { e.stopPropagation(); handleBuild(doc.path); }}
                                    disabled={loading || buildingSpec === doc.path || !canBuild}
                                    className="min-h-[44px] bg-blue-500 hover:bg-blue-600 text-white text-xs font-bold px-4 py-1.5 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
                                    data-testid="build-button"
                                    title="Turns this spec into tasks and starts a builder agent for each one."
                                  >
                                    <Icon name="rocket_launch" size={16} />
                                    {buildingSpec === doc.path ? "Building..." : "Build it"}
                                  </button>
                                )}
                                {!isReadOnlyPhone && doc.status === "in-progress" && (
                                  <button
                                    onClick={(e) => { e.stopPropagation(); handleBuild(doc.path); }}
                                    disabled={loading || buildingSpec === doc.path || allClosed || !canBuild}
                                    className="min-h-[44px] bg-blue-500 hover:bg-blue-600 text-white text-xs font-bold px-4 py-1.5 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
                                    data-testid="build-button"
                                    title={allClosed ? "Every task is already closed. The spec is done." : "Turns this spec into tasks and starts a builder agent for each one."}
                                  >
                                    <Icon name="rocket_launch" size={16} />
                                    {buildingSpec === doc.path ? "Building..." : "Build it"}
                                  </button>
                                )}
                                {!isReadOnlyPhone && (doc.status === "ready" || doc.status === "spec" as string) && (
                                  <button
                                    onClick={(e) => { e.stopPropagation(); handleUnlock(doc.path); }}
                                    disabled={loading}
                                    className="min-h-[44px] border border-slate-600 text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 text-xs font-medium px-3 py-1.5 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
                                    data-testid="unlock-spec-button"
                                    title="Reopen this spec so you can change the acceptance criteria."
                                  >
                                    <Icon name="lock_open" size={16} />
                                    Unlock and edit
                                  </button>
                                )}
                                {doc.status === "complete" && (
                                  <button
                                    onClick={(e) => { e.stopPropagation(); handleResumeFromEnd(doc); }}
                                    className="min-h-[44px] bg-violet-500/20 text-violet-600 dark:text-violet-400 text-xs font-bold px-3 py-1.5 rounded-lg hover:bg-violet-500/30 transition-colors flex items-center gap-1.5"
                                    data-testid="resume-from-end-button"
                                    title="Open chat pre-filled with the final step's output so you can continue from where the build finished."
                                  >
                                    <Icon name="play_arrow" size={16} />
                                    Resume from end
                                  </button>
                                )}
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    const fallbackName = `${doc.spec_id || doc.filename || "spec"}.yaml`;
                                    void downloadAuthenticatedExport(
                                      `/api/specs/${doc.path}/export?format=speckit`,
                                      fallbackName
                                    ).catch((err) => {
                                      reportError("Failed to export spec YAML", err);
                                    });
                                  }}
                                  className="min-h-[44px] border border-slate-600 text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 text-xs font-medium px-3 py-1.5 rounded-lg transition-colors flex items-center gap-1.5"
                                  data-testid="export-spec-button"
                                  title="Download this spec as a YAML file you can share or reimport."
                                >
                                  <Icon name="download" size={16} />
                                  Export YAML
                                </button>
                              </div>

                              {pStat && (
                                <div className="flex items-center gap-3 px-3 py-2 rounded-lg bg-slate-800/50 border border-slate-700/50" data-testid="promote-status-feedback">
                                  {pStat.ok ? (
                                    <>
                                      <Icon name="check_circle" size={14} className="text-green-500" />
                                      <span className="text-[11px] text-green-500 font-medium">Promoted</span>
                                    </>
                                  ) : pStat.error ? (
                                    <>
                                      <Icon name="error" size={14} className="text-red-500" />
                                      <div className="flex-1 min-w-0">
                                        <p className="text-[11px] text-red-500 font-medium">Failed: {pStat.error}</p>
                                        <p className="text-[10px] text-slate-500 mt-0.5">Last tried: {formatRelative(new Date(pStat.tried))}</p>
                                      </div>
                                      <button
                                        onClick={(e) => { e.stopPropagation(); handlePromote(doc.path); }}
                                        className="text-[11px] font-bold text-blue-500 hover:underline"
                                      >
                                        Retry
                                      </button>
                                    </>
                                  ) : null}
                                </div>
                              )}
                            </div>
                          );
                        })()}
                        <SpecDriveSync specPath={doc.path} />

                        {buildResult[doc.path] && buildResult[doc.path].agents.length > 0 && (
                          <div
                            className="mt-3 rounded-lg border border-blue-500/30 bg-blue-500/10 p-3 text-xs text-slate-800 dark:text-slate-200"
                            data-testid="build-result"
                          >
                            {/* →2549: build confirmation card */}
                            <div className="mb-1 font-semibold text-blue-700 dark:text-blue-300">
                              Build started: {doc.title}
                            </div>
                            <div className="text-slate-500 dark:text-slate-400 mb-2">
                              {buildResult[doc.path].built_at && (
                                <span>{new Date(buildResult[doc.path].built_at!).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })} · </span>
                              )}
                              {buildResult[doc.path].agents.length} agent{buildResult[doc.path].agents.length === 1 ? "" : "s"} spawned
                            </div>
                            {buildResult[doc.path].requested_provider &&
                              buildResult[doc.path].actual_provider &&
                              buildResult[doc.path].requested_provider!.toLowerCase() !==
                                buildResult[doc.path].actual_provider!.toLowerCase() && (
                                <div
                                  data-testid="build-provider-mismatch"
                                  className="mb-2 rounded-md border border-amber-400/40 bg-amber-500/10 px-2.5 py-1.5 text-xs text-amber-800 dark:text-amber-200"
                                >
                                  Working on{" "}
                                  <span className="font-semibold">
                                    {formatProviderDisplayName(buildResult[doc.path].actual_provider)}
                                  </span>{" "}
                                  instead of{" "}
                                  <span className="font-semibold">
                                    {formatProviderDisplayName(buildResult[doc.path].requested_provider)}
                                  </span>
                                  {buildResult[doc.path].provider_switch_reason
                                    ? `: ${buildResult[doc.path].provider_switch_reason}.`
                                    : "."}
                                </div>
                              )}
                            <div className="mb-2 flex flex-wrap gap-1.5">
                              {buildResult[doc.path].agents.map((name) => (
                                <span
                                  key={name}
                                  className="rounded bg-slate-100 dark:bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-700 dark:text-slate-300"
                                  data-testid="build-agent-name"
                                >
                                  {name}
                                </span>
                              ))}
                            </div>
                            <div className="flex items-center gap-3">
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  navigate("/agents");
                                }}
                                className="font-semibold text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300"
                                data-testid="build-agents-link"
                              >
                                Watch in the Agents tab →
                              </button>
                              {/* →2550: View Journey button */}
                              {buildResult[doc.path].journey_id && (
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setJourneyModal({
                                      specPath: doc.path,
                                      journeyId: buildResult[doc.path].journey_id!,
                                      specTitle: doc.title,
                                    });
                                  }}
                                  className="flex items-center gap-1 font-semibold text-violet-600 dark:text-violet-400 hover:text-violet-700 dark:hover:text-violet-300"
                                  data-testid="view-journey-button"
                                >
                                  <Icon name="route" size={12} />
                                  View Journey
                                </button>
                              )}
                            </div>
                          </div>
                        )}
                        {buildResult[doc.path] &&
                          buildResult[doc.path].agents.length === 0 &&
                          buildResult[doc.path].has_unchecked_acs === false && (
                            <div
                              className="mt-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50/40 dark:bg-slate-800/40 p-3 text-xs text-slate-700 dark:text-slate-300"
                              data-testid="build-no-acs-info"
                            >
                              This spec has no unchecked acceptance criteria. Add at least one and click Build.
                            </div>
                          )}
                      </div>
                    </div>
                  )}
                </div>
              );
              }

              const plan = item.plan;
              const category = getPlanCategory(plan);
              const isTaskPlan = category === "task_plan";
              const isExpanded = expandedPath === plan.path;
              const trackedId =
                plan.already_tracked_spec_id ||
                plan.existing_spec_id ||
                plan.spec_id ||
                null;
              const isTracked = Boolean(trackedId || plan.already_tracked);
              const displayName = item.title;
              const rawPreview = plan.preview || (plan.body ? specPreviewLine(plan.body) : "");
              const previewText = cleanPreviewSnippet(rawPreview);
              const dateRaw = plan.modified_at || plan.updated_at || plan.created_at;
              const isTracking = trackingPlanPath === plan.path;
              const isOverflowOpen = openOverflowKey === item.key;

              return (
                <div
                  key={plan.path}
                  className="group transition-colors"
                  data-testid="plan-card"
                  data-plan-type={category}
                >
                  <div
                    className="py-2.5 px-3 cursor-pointer hover:bg-slate-50/90 dark:hover:bg-slate-800/40 transition-colors rounded-lg"
                    onClick={() =>
                      setExpandedPath((prev) => (prev === plan.path ? null : plan.path))
                    }
                    data-testid="plan-card-header"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-start gap-2.5 min-w-0 flex-1">
                        <Icon
                          name={isExpanded ? "expand_more" : "chevron_right"}
                          className="text-slate-400 dark:text-slate-500 flex-shrink-0 mt-0.5"
                          size={18}
                        />
                        <div className="mt-0.5">
                          <PlanTypeIcon kind={category} />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                            <button
                              type="button"
                              data-testid="plan-title-button"
                              onClick={(e) => {
                                e.stopPropagation();
                                navigate(`/chat?file=${encodeURIComponent(plan.path)}`);
                              }}
                              className="text-left text-slate-900 dark:text-slate-100 hover:text-blue-600 dark:hover:text-blue-400 text-sm font-medium leading-snug line-clamp-2 transition-colors cursor-pointer"
                            >
                              {displayName}
                            </button>
                            {isTracked && (
                              <span
                                className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-100 text-slate-700 border border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700 flex-shrink-0"
                                data-testid="plan-tracked-badge"
                              >
                                {trackedId ? `Tracked (${trackedId})` : "Tracked"}
                              </span>
                            )}
                            {plan.repo_name && (
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-100 text-slate-700 border border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700 flex-shrink-0">
                                <Icon name="folder" size={11} className="text-slate-500 dark:text-slate-400" />
                                {plan.repo_name}
                              </span>
                            )}
                          </div>

                          {!isExpanded && previewText && (
                            <p className="text-slate-500 dark:text-slate-400 text-xs mt-0.5 line-clamp-1">
                              {previewText}
                            </p>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-2 flex-shrink-0 pt-0.5">
                        {dateRaw && (
                          <span className="text-slate-500 dark:text-slate-400 text-xs hidden sm:block tabular-nums">
                            {(() => {
                              const d = new Date(dateRaw);
                              return isNaN(d.getTime()) ? "" : d.toLocaleDateString();
                            })()}
                          </span>
                        )}
                        <div className="relative" data-overflow-container="true">
                          <button
                            type="button"
                            aria-label="More actions"
                            aria-haspopup="menu"
                            aria-expanded={isOverflowOpen}
                            data-testid="plan-overflow-button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setOpenOverflowKey((prev) => (prev === item.key ? null : item.key));
                            }}
                            className="p-1 rounded-md text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-200/70 dark:hover:bg-slate-700/70 opacity-100 sm:opacity-60 sm:group-hover:opacity-100 focus:opacity-100 transition-opacity"
                          >
                            <Icon name="more_horiz" size={18} />
                          </button>
                          {isOverflowOpen && (
                            <div
                              role="menu"
                              data-testid="row-overflow-menu"
                              onClick={(e) => e.stopPropagation()}
                              className="absolute right-0 mt-1 w-48 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-lg py-1 z-30"
                            >
                              <button
                                type="button"
                                role="menuitem"
                                data-testid="open-plan-workspace-button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setOpenOverflowKey(null);
                                  navigate(`/chat?file=${encodeURIComponent(plan.path)}`);
                                }}
                                className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
                              >
                                <Icon name="open_in_new" size={15} className="text-slate-400" />
                                Open in Workspace
                              </button>
                              {!isTaskPlan && !isTracked && (
                                <button
                                  type="button"
                                  role="menuitem"
                                  data-testid="track-plan-as-spec-button"
                                  disabled={trackingPlanPath !== null}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setOpenOverflowKey(null);
                                    void handleTrackPlanAsSpec(plan);
                                  }}
                                  className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs font-medium text-blue-600 dark:text-blue-400 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors disabled:opacity-50 cursor-pointer"
                                >
                                  <Icon name="fact_check" size={15} />
                                  {isTracking ? "Tracking..." : "Track as Spec"}
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>

                  {isExpanded && (
                    <div
                      className="border-t border-slate-200/70 dark:border-slate-800/70 px-5 pb-4 pt-3 bg-slate-50/40 dark:bg-slate-900/30"
                      data-testid="plan-detail"
                    >
                      <div>
                        {plan.body ? (
                          <SpecBody body={plan.body} />
                        ) : (
                          <p className="text-sm text-slate-500 dark:text-slate-400">
                            Open in Workspace to view and edit the full plan.
                          </p>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2 mt-4">
                        <div className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400 min-w-0">
                          <Icon name="folder" className="text-sm flex-shrink-0" />
                          <span className="font-mono break-all">{plan.path}</span>
                        </div>
                        <div className="flex items-center gap-2 flex-shrink-0">
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              navigate(`/chat?file=${encodeURIComponent(plan.path)}`);
                            }}
                            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors cursor-pointer"
                          >
                            <Icon name="open_in_new" size={13} />
                            Open in Workspace
                          </button>
                          {!isTaskPlan && !isTracked && (
                            <button
                              type="button"
                              disabled={trackingPlanPath !== null}
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleTrackPlanAsSpec(plan);
                              }}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white dark:bg-blue-500 dark:hover:bg-blue-400 dark:text-slate-950 transition-colors disabled:opacity-50 cursor-pointer"
                            >
                              {isTracking ? "Tracking..." : "Track as Spec"}
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              );
            };

            if (sortBy === "alpha") {
              return (
                <div
                  className="divide-y divide-slate-200/70 dark:divide-slate-800/70"
                  data-testid="plans-flat-list"
                >
                  {sortedUnifiedItems.map(renderUnifiedItem)}
                </div>
              );
            }

            return (
              <div className="space-y-4" data-testid="plans-grouped-list">
                {groupedUnifiedItems.map((group) => (
                  <section key={group.id} data-testid={`plan-date-group-${group.id}`}>
                    <h3 className="px-3 pb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                      {group.label}
                    </h3>
                    <div className="divide-y divide-slate-200/70 dark:divide-slate-800/70">
                      {group.items.map(renderUnifiedItem)}
                    </div>
                  </section>
                ))}
              </div>
            );
          })()
        )}

        {/* Start from a template grid.
            Rendered after the spec list so the user sees their own plans
            first and only scrolls past them when they want to start a
            new one from scratch. */}
        {templates.length > 0 && (
          <div className="mt-8 mb-6" data-testid="plan-templates">
            <h2 className="text-sm font-semibold text-slate-700 dark:text-slate-300 mb-3">
              Start from a template
            </h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
              {templates.map((t) => {
                const loading = templateLoading === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => handleOpenTemplateDetails(t)}
                    disabled={loading}
                    data-testid={`plan-template-${t.id}`}
                    className="flex items-start gap-3 text-left bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-4 hover:border-blue-500 hover:bg-slate-50/40 dark:hover:bg-slate-800/40 transition-colors disabled:opacity-60 disabled:cursor-wait"
                  >
                    <Icon
                      name={t.icon || "description"}
                      className="text-2xl text-blue-600 dark:text-blue-400 mt-0.5 shrink-0"
                    />
                    <div className="flex-1 min-w-0">
                      <p className="text-slate-900 dark:text-white text-sm font-medium">{t.name}</p>
                      <p className="text-slate-600 dark:text-slate-400 text-xs mt-0.5 line-clamp-2">
                        {t.description}
                      </p>
                      {loading && (
                        <p className="text-xs text-blue-700 dark:text-blue-300 mt-2">Creating spec...</p>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
  );

  return (
    <>
      {spawnAgentSpec && (
        <SpawnAgentModal
          path={spawnAgentSpec.path}
          title={spawnAgentSpec.title}
          checks={spawnAgentSpec.checks}
          onClose={() => setSpawnAgentSpec(null)}
          onSpawned={() => { setSpawnAgentSpec(null); fetchDocs(); }}
        />
      )}
      {embedded ? pageBody : <PageShell title="Plans">{pageBody}</PageShell>}

      {undoDelete && (
        <div
          className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 flex items-center gap-3 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-sm text-slate-800 dark:text-slate-200 px-4 py-3 rounded-xl shadow-lg"
          data-testid="undo-delete-spec-toast"
        >
          <span>Spec deleted.</span>
          <button
            onClick={handleUndoDeleteSpec}
            className="font-medium text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300"
            data-testid="undo-delete-spec-button"
          >
            Undo
          </button>
        </div>
      )}

      {decomposeToast && (
        <div
          className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 flex items-center gap-3 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-sm text-slate-800 dark:text-slate-200 px-4 py-3 rounded-xl shadow-lg"
          data-testid="decompose-success-toast"
        >
          <Icon name="check_circle" className="text-green-600 dark:text-green-400" size={18} />
          <span>
            Created {decomposeToast.count} {decomposeToast.count === 1 ? "task" : "tasks"}.
          </span>
          <button
            onClick={() => { setDecomposeToast(null); navigate("/tasks"); }}
            className="font-medium text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300"
            data-testid="decompose-view-tasks-link"
          >
            View them →
          </button>
        </div>
      )}

      <SpecTemplateDetailsModal
        open={selectedTemplate !== null}
        template={selectedTemplate}
        submitting={
          selectedTemplate !== null && templateLoading === selectedTemplate.id
        }
        error={templateError}
        onClose={handleCloseTemplateDetails}
        onSubmit={handleApplyTemplate}
      />

      {/* Import from plan modal */}
      {showPlanImport && (
        <div
          role="dialog"
          aria-label="Import from plan"
          data-testid="import-from-plan-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={() => setShowPlanImport(false)}
        >
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-lg max-h-[80vh] flex flex-col shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200 dark:border-slate-800">
              <div className="flex items-center gap-2">
                <Icon name="description" size={18} className="text-blue-600 dark:text-blue-400" />
                <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                  Import from plan
                </h2>
              </div>
              <button
                type="button"
                aria-label="Close"
                onClick={() => setShowPlanImport(false)}
                className="text-slate-500 hover:text-slate-900 dark:hover:text-white transition-colors"
              >
                <Icon name="close" size={20} />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-5 space-y-2.5">
              <p className="text-xs text-slate-600 dark:text-slate-400 mb-2">
                Turn a recent plan file from your plans folder into a tracked spec with a Spec ID.
              </p>

              {planImportError && (
                <p className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/30 rounded-lg px-3 py-2">
                  {planImportError}
                </p>
              )}

              {loadingPlans ? (
                <p className="text-sm text-slate-500 dark:text-slate-400 py-6 text-center">
                  Loading recent plans...
                </p>
              ) : planCandidates.length === 0 ? (
                <p className="text-sm text-slate-500 dark:text-slate-400 py-6 text-center">
                  No plan files found yet.
                </p>
              ) : (
                planCandidates.map((plan) => {
                  const trackedId =
                    plan.already_tracked_spec_id ||
                    plan.existing_spec_id ||
                    plan.spec_id ||
                    null;
                  const isTracked = Boolean(trackedId || plan.already_tracked);
                  const displayName =
                    plan.title ||
                    plan.filename ||
                    plan.name ||
                    getRepoBasename(plan.path);
                  const isImporting = importingPlanPath === plan.path;

                  return (
                    <div
                      key={plan.path}
                      data-testid="import-plan-row"
                      className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-800/40 px-3.5 py-2.5"
                    >
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-slate-900 dark:text-white truncate">
                          {displayName}
                        </p>
                        <p className="text-[11px] font-mono text-slate-500 dark:text-slate-400 truncate">
                          {plan.filename || plan.name || plan.path}
                        </p>
                      </div>

                      {isTracked ? (
                        <span className="flex-shrink-0 inline-flex items-center px-2.5 py-1 rounded-full text-xs font-medium bg-emerald-50 text-emerald-800 border border-emerald-200 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30">
                          {trackedId ? `Already tracked (${trackedId})` : "Already tracked"}
                        </span>
                      ) : (
                        <button
                          type="button"
                          data-testid="import-plan-submit"
                          disabled={importingPlanPath !== null}
                          onClick={() => handleImportPlan(plan)}
                          className="flex-shrink-0 px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white dark:bg-blue-500 dark:hover:bg-blue-400 dark:text-slate-950 transition-colors disabled:opacity-50"
                        >
                          {isImporting ? "Importing..." : "Import"}
                        </button>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      )}

      <ConfirmModal
        open={unclearBuild !== null}
        title="Start this build again?"
        message={unclearBuild?.message ?? ""}
        confirmLabel="Start again"
        onConfirm={() => {
          const path = unclearBuild?.path;
          setUnclearBuild(null);
          if (path) handleBuild(path, true);
        }}
        onCancel={() => setUnclearBuild(null)}
      />

      {/* Next Stage Preview Modal for One Stage at a Time workflows (2D) */}
      {stagePreviewModal && (() => {
        const previewData = stagePreviewModal.preview;
        const stageName = previewData.stage?.name || "Stage 1";
        const stageIndex = previewData.stage?.index;
        const stageTotal = previewData.stage?.total;
        const isFinalApproval =
          previewData.approval_action === "approve_final" ||
          Boolean(previewData.pending_final_approval);
        const isStageApproval =
          !isFinalApproval && previewData.approval_action === "approve_stage";

        return (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Preview next stage"
          data-testid="workflow-stage-preview-modal"
          onClick={() => setStagePreviewModal(null)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
        >
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-md max-h-[85vh] overflow-y-auto p-5 shadow-2xl space-y-4 text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                  {isFinalApproval
                    ? "Final approval required"
                    : isStageApproval
                      ? `Approve stage: ${stageName}`
                      : `Next stage: ${stageName}`}
                </h2>
                <p className="text-slate-500 dark:text-slate-400 mt-0.5">
                  {stagePreviewModal.workflow.name} · One stage at a time
                  {stageIndex && stageTotal ? ` · Stage ${stageIndex} of ${stageTotal}` : ""}
                </p>
              </div>
              <button
                type="button"
                aria-label="Close"
                onClick={() => setStagePreviewModal(null)}
                className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center text-slate-500 hover:text-slate-900 dark:hover:text-white"
              >
                <Icon name="close" size={18} />
              </button>
            </div>

            {isFinalApproval && (
              <div className="rounded-lg border border-amber-400/40 bg-amber-500/10 px-3 py-2 text-amber-800 dark:text-amber-200">
                Final result approval requires {hostCopy.host} on the Agents tab.
              </div>
            )}

            {isStageApproval && (
              <div className="rounded-lg border border-blue-400/40 bg-blue-500/10 px-3 py-2 text-blue-900 dark:text-blue-200">
                {previewData.message ||
                  `Stage '${stageName}' finished and is waiting for your approval before the next stage can start.`}
              </div>
            )}

            {Array.isArray(previewData.stale_items) &&
              previewData.stale_items.length > 0 && (
                <div className="rounded-lg border border-amber-400/40 bg-amber-500/10 px-3 py-2 text-amber-800 dark:text-amber-200">
                  The plan changed since the last stage. Check again:{" "}
                  {previewData.stale_items.join(", ")}
                </div>
              )}

            <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-800/40 p-3 space-y-2 text-slate-700 dark:text-slate-300">
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium">AI</span>
                <span>{formatProviderDisplayName(previewData.stage?.provider)}</span>
              </div>
              <div>
                <span className="font-medium">Files this stage may touch:</span>{" "}
                <span className="font-mono">
                  {previewData.stage?.files &&
                  previewData.stage.files.length > 0
                    ? previewData.stage.files.join(", ")
                    : "Read-only stage (no code edits)"}
                </span>
              </div>
              <div>
                <span className="font-medium">Approvals:</span>{" "}
                {previewData.stage?.approvals &&
                previewData.stage.approvals.length > 0
                  ? previewData.stage.approvals.join(", ")
                  : "Stops after this stage and waits for your yes before the next stage."}
              </div>
              <div
                className="flex items-center justify-between gap-2 pt-1 border-t border-slate-200 dark:border-slate-700"
                data-testid="stage-preview-cost"
              >
                <span className="font-medium">Estimated cost</span>
                <span>
                  {previewData.stage?.estimated_cost !== null &&
                  previewData.stage?.estimated_cost !== undefined &&
                  String(previewData.stage.estimated_cost).trim() !== ""
                    ? String(previewData.stage.estimated_cost)
                    : "Cost unknown"}
                </span>
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setStagePreviewModal(null)}
                className="min-h-[44px] px-3.5 py-2 rounded-lg text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
              >
                Cancel
              </button>
              {!isFinalApproval && (
                <button
                  type="button"
                  data-testid="confirm-start-stage-button"
                  onClick={() => {
                    const targetPath = stagePreviewModal.specPath;
                    const stageId = previewData.stage?.id;
                    setStagePreviewModal(null);
                    void executeBuild(targetPath, {
                      stageId,
                      runMode: "one_stage_at_a_time",
                      isStageApproval,
                    });
                  }}
                  className="min-h-[44px] px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold transition-colors"
                >
                  {isStageApproval ? `Approve ${stageName}` : "Start this stage"}
                </button>
              )}
            </div>
          </div>
        </div>
        );
      })()}

      {/* Before You Start Limits Summary Modal for Run Until Done (3B) */}
      {limitsSummaryModal &&
        (() => {
          const serverDigest = limitsSummaryModal.serverDigest;
          const paidKeyValid =
            !limitsSummaryModal.usePaidKey ||
            (Number.isFinite(limitsSummaryModal.maxSpendUsd) &&
              limitsSummaryModal.maxSpendUsd > 0);
          const isAgreed =
            Boolean(serverDigest) &&
            !limitsSummaryModal.loadingDigest &&
            limitsSummaryModal.agreedDigest === serverDigest;
          const agreementOutdated =
            limitsSummaryModal.everAgreed && !isAgreed;
          const canAgree =
            Boolean(serverDigest) &&
            !limitsSummaryModal.loadingDigest &&
            paidKeyValid;
          const canStart = isAgreed && canAgree;

          return (
            <div
              role="dialog"
              aria-modal="true"
              aria-label="Before you start"
              data-testid="run-until-done-summary-modal"
              onClick={closeLimitsSummaryModal}
              className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
            >
              <div
                className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-lg max-h-[88vh] overflow-y-auto p-5 shadow-2xl space-y-4 text-xs"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                      Before you start
                    </h2>
                    <p className="text-slate-600 dark:text-slate-400 mt-0.5">
                      Nothing starts until you agree. Limits stay fixed unless a person raises them.
                    </p>
                  </div>
                  <button
                    type="button"
                    aria-label="Close"
                    onClick={closeLimitsSummaryModal}
                    className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center text-slate-500 hover:text-slate-900 dark:hover:text-white"
                  >
                    <Icon name="close" size={18} />
                  </button>
                </div>

                <div className="rounded-lg border border-slate-200 dark:border-slate-800 divide-y divide-slate-200 dark:divide-slate-800">
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      What finished means
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      {limitsSummaryModal.workflow.name} checks pass
                    </span>
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      Which AI does each step
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      {limitsSummaryModal.workflow.stages
                        .map((s) => `${s.name}: ${formatProviderDisplayName(s.provider)}`)
                        .join(", ")}
                    </span>
                  </div>
                  <div className="flex items-center justify-between gap-3 p-2.5">
                    <label
                      htmlFor="limit-max-starts-input"
                      className="font-medium text-slate-700 dark:text-slate-300"
                    >
                      Most agent starts (retries, reviews, handoffs): {limitsSummaryModal.maxStarts}
                    </label>
                    <input
                      id="limit-max-starts-input"
                      data-testid="limit-max-starts-input"
                      type="number"
                      min={1}
                      max={100}
                      value={limitsSummaryModal.maxStarts}
                      onChange={(e) => {
                        const val = Math.max(1, Number(e.target.value) || 1);
                        updateLimitsSummaryField({ maxStarts: val });
                      }}
                      className="w-20 min-h-[44px] rounded border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-2 py-1 text-right font-semibold text-slate-900 dark:text-white"
                    />
                  </div>
                  <div className="flex items-center justify-between gap-3 p-2.5">
                    <label
                      htmlFor="limit-max-repairs-input"
                      className="font-medium text-slate-700 dark:text-slate-300"
                    >
                      Most repair rounds per finding: {limitsSummaryModal.maxRepairs}
                    </label>
                    <input
                      id="limit-max-repairs-input"
                      data-testid="limit-max-repairs-input"
                      type="number"
                      min={0}
                      max={10}
                      value={limitsSummaryModal.maxRepairs}
                      onChange={(e) => {
                        const val = Math.max(0, Number(e.target.value) || 0);
                        updateLimitsSummaryField({ maxRepairs: val });
                      }}
                      className="w-20 min-h-[44px] rounded border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-2 py-1 text-right font-semibold text-slate-900 dark:text-white"
                    />
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      Longest running time
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      {limitsSummaryModal.maxMinutes} minutes hard stop (active agents ended, changes kept)
                    </span>
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      How it is paid for
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      Your subscription. Pauses when usage runs out
                    </span>
                  </div>
                  <div className="p-2.5 space-y-2">
                    <div className="flex items-start justify-between gap-3">
                      <span className="font-medium text-slate-700 dark:text-slate-300">
                        Most it can spend
                      </span>
                      <span className="text-right font-semibold text-slate-900 dark:text-slate-100">
                        {limitsSummaryModal.usePaidKey
                          ? `$${limitsSummaryModal.maxSpendUsd} maximum`
                          : "$0 (paid keys off unless you approve a dollar maximum)"}
                      </span>
                    </div>
                    <label className="flex items-center gap-2 cursor-pointer select-none text-slate-600 dark:text-slate-400">
                      <input
                        type="checkbox"
                        data-testid="limit-allow-paid-key-checkbox"
                        checked={limitsSummaryModal.usePaidKey}
                        onChange={(e) =>
                          updateLimitsSummaryField({
                            usePaidKey: e.target.checked,
                            maxSpendUsd: e.target.checked
                              ? Math.max(5, limitsSummaryModal.maxSpendUsd)
                              : 0,
                          })
                        }
                      />
                      <span>Allow a paid API key with a strict dollar maximum</span>
                    </label>
                    {limitsSummaryModal.usePaidKey && (
                      <div className="flex items-center justify-between gap-2">
                        <span>Dollar maximum (USD)</span>
                        <input
                          type="number"
                          min={1}
                          data-testid="limit-max-spend-input"
                          value={limitsSummaryModal.maxSpendUsd}
                          onChange={(e) =>
                            updateLimitsSummaryField({
                              maxSpendUsd: Math.max(0, Number(e.target.value) || 0),
                            })
                          }
                          className="w-24 min-h-[44px] rounded border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-2 py-1 text-right"
                        />
                      </div>
                    )}
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      What it may do
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      Edit its own copy of the project. Never merge, deploy, or publish
                    </span>
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      Where a person must approve
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      The plan before work starts, any sensitive action, and the final result. One never counts as another
                    </span>
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      When it asks for help
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      Limit reached, AI unavailable, unclear result, or repairs used up
                    </span>
                  </div>
                  <div className="flex items-start justify-between gap-3 p-2.5">
                    <span className="font-medium text-slate-700 dark:text-slate-300">
                      What Stop does
                    </span>
                    <span className="text-right text-slate-900 dark:text-slate-100">
                      Ends active agents, starts nothing new, keeps every change
                    </span>
                  </div>
                </div>

                {agreementOutdated && (
                  <div
                    data-testid="limits-changed-notice"
                    className="rounded-lg border border-amber-400/40 bg-amber-500/10 px-3 py-2 text-amber-800 dark:text-amber-200"
                  >
                    Something changed since you agreed. Review the updated summary and agree again.
                  </div>
                )}

                {limitsSummaryModal.loadingDigest && (
                  <div
                    data-testid="limits-digest-loading"
                    className="text-slate-600 dark:text-slate-400"
                  >
                    Updating run summary...
                  </div>
                )}

                {limitsSummaryModal.digestError && (
                  <div
                    data-testid="limits-digest-error"
                    className="rounded-lg border border-red-400/40 bg-red-500/10 px-3 py-2 text-red-700 dark:text-red-300"
                  >
                    {limitsSummaryModal.digestError}
                  </div>
                )}

                <label className="flex items-start gap-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50/70 dark:bg-slate-800/40 p-3 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    data-testid="agree-limits-checkbox"
                    disabled={!canAgree}
                    checked={isAgreed}
                    onChange={(e) =>
                      setLimitsSummaryModal((prev) =>
                        prev
                          ? {
                              ...prev,
                              agreedDigest:
                                e.target.checked && serverDigest ? serverDigest : null,
                              everAgreed:
                                prev.everAgreed ||
                                (e.target.checked && Boolean(serverDigest)),
                            }
                          : null
                      )
                    }
                    className="mt-0.5 rounded"
                  />
                  <span className="font-medium text-slate-800 dark:text-slate-200">
                    I agree to these limits for this run
                  </span>
                </label>

                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={closeLimitsSummaryModal}
                    className="min-h-[44px] px-3.5 py-2 rounded-lg text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    data-testid="confirm-run-until-done-button"
                    disabled={!canStart}
                    onClick={() => {
                      if (!serverDigest || !canStart) return;
                      const targetPath = limitsSummaryModal.specPath;
                      const limitsPayload = buildRunLimitsPayload(limitsSummaryModal);
                      closeLimitsSummaryModal();
                      void executeBuild(targetPath, {
                        runMode: "until_done",
                        agreedLimitsDigest: serverDigest,
                        limits: limitsPayload,
                      });
                    }}
                    className="min-h-[44px] px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold transition-colors disabled:opacity-50"
                  >
                    Agree and start run
                  </button>
                </div>
              </div>
            </div>
          );
        })()}

      {/* Save Workflow for Reuse Modal (2E) */}
      {saveReuseModal &&
        (() => {
          const flags = findFlaggedReusePatterns(saveReuseModal.instructions);
          const blockedByFlags = flags.length > 0 && !saveReuseModal.confirmedFlagged;
          return (
            <div
              role="dialog"
              aria-modal="true"
              aria-label="Save workflow for reuse"
              data-testid="save-workflow-reuse-modal"
              onClick={() => setSaveReuseModal(null)}
              className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
            >
              <div
                className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-md p-5 shadow-2xl space-y-4 text-xs"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                      Save workflow for reuse
                    </h2>
                    <p className="text-slate-600 dark:text-slate-400 mt-0.5">
                      Copies only stages, order, roles, and rules. Project folders, test commands, and target branches are asked fresh on each project.
                    </p>
                  </div>
                  <button
                    type="button"
                    aria-label="Close"
                    onClick={() => setSaveReuseModal(null)}
                    className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center text-slate-500 hover:text-slate-900 dark:hover:text-white"
                  >
                    <Icon name="close" size={18} />
                  </button>
                </div>

                <div>
                  <label
                    htmlFor="workflow-reuse-name-input"
                    className="block font-medium text-slate-700 dark:text-slate-300 mb-1"
                  >
                    Workflow name
                  </label>
                  <input
                    id="workflow-reuse-name-input"
                    data-testid="workflow-reuse-name-input"
                    type="text"
                    value={saveReuseModal.name}
                    onChange={(e) =>
                      setSaveReuseModal((prev) =>
                        prev ? { ...prev, name: e.target.value } : null
                      )
                    }
                    className="w-full min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-3 py-2 text-slate-900 dark:text-white"
                  />
                </div>

                <div>
                  <label
                    htmlFor="workflow-reuse-instructions-input"
                    className="block font-medium text-slate-700 dark:text-slate-300 mb-1"
                  >
                    Reusable instructions (optional)
                  </label>
                  <textarea
                    id="workflow-reuse-instructions-input"
                    data-testid="workflow-reuse-instructions-input"
                    rows={3}
                    value={saveReuseModal.instructions}
                    onChange={(e) =>
                      setSaveReuseModal((prev) =>
                        prev
                          ? {
                              ...prev,
                              instructions: e.target.value,
                              confirmedFlagged: false,
                            }
                          : null
                      )
                    }
                    placeholder="Project-neutral rules, for example: run unit tests before independent review"
                    className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-3 py-2 text-slate-900 dark:text-white resize-none"
                  />
                </div>

                {flags.length > 0 && (
                  <div
                    data-testid="workflow-reuse-flagged-warning"
                    className="rounded-lg border border-amber-400/40 bg-amber-500/10 p-3 space-y-2 text-amber-800 dark:text-amber-200"
                  >
                    <p className="font-medium">
                      Check these details before saving ({flags.join(", ")} detected). Remove project-specific paths or keys so this workflow is safe to reuse anywhere.
                    </p>
                    <label className="flex items-start gap-2 cursor-pointer select-none">
                      <input
                        type="checkbox"
                        data-testid="workflow-reuse-confirm-flagged"
                        checked={saveReuseModal.confirmedFlagged}
                        onChange={(e) =>
                          setSaveReuseModal((prev) =>
                            prev ? { ...prev, confirmedFlagged: e.target.checked } : null
                          )
                        }
                        className="mt-0.5 rounded"
                      />
                      <span>I reviewed the flagged text and confirmed it contains no private paths or keys</span>
                    </label>
                  </div>
                )}

                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setSaveReuseModal(null)}
                    className="min-h-[44px] px-3.5 py-2 rounded-lg text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    data-testid="confirm-save-workflow-reuse-button"
                    disabled={
                      saveReuseModal.saving ||
                      !saveReuseModal.name.trim() ||
                      blockedByFlags
                    }
                    onClick={() => void handleSaveWorkflowForReuse()}
                    className="min-h-[44px] px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold transition-colors disabled:opacity-50"
                  >
                    {saveReuseModal.saving ? "Saving..." : "Save workflow"}
                  </button>
                </div>
              </div>
            </div>
          );
        })()}

      {/* →2550: Journey Timeline modal */}
      {journeyModal && (
        <JourneyTimelineModal
          specTitle={journeyModal.specTitle}
          journeyId={journeyModal.journeyId}
          specPath={journeyModal.specPath}
          onClose={() => setJourneyModal(null)}
          onRerun={() => {
            setJourneyModal(null);
            handleBuild(journeyModal.specPath);
          }}
        />
      )}

    </>
  );
}


// ─── Journey Timeline Modal (→2550) ──────────────────────────────────────────

interface JourneyEvent {
  timestamp: string;
  event: string;
  label: string;
  detail: string;
  journey_id?: string;
}

interface JourneyTimelineModalProps {
  specTitle: string;
  journeyId: string;
  specPath: string;
  onClose: () => void;
  onRerun: () => void;
}

function JourneyTimelineModal({ specTitle, journeyId, specPath, onClose, onRerun }: JourneyTimelineModalProps) {
  const [events, setEvents] = useState<JourneyEvent[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const load = async () => {
      try {
        const res = await api.get<{ events: JourneyEvent[] }>(
          `/activity?last=200&journey_id=${encodeURIComponent(journeyId)}`
        );
        setEvents(res.events || []);
      } catch {
        setEvents([]);
      } finally {
        setLoading(false);
      }
    };
    load();
  }, [journeyId]);

  const STEP_ICONS: Record<string, string> = {
    "spec_build_started": "build",
    "spec_built_start": "build",
    "spec_journey_started": "route",
    "spec_journey_complete": "flag",
    "agent.spawned": "smart_toy",
    "agent.completed": "check_circle",
    "agent.failed": "error",
    "task.added": "add_task",
    "task.closed": "task_alt",
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm"
      data-testid="journey-timeline-modal"
      onClick={onClose}
    >
      <div
        className="relative bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl w-full max-w-lg mx-4 max-h-[80vh] flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between p-5 border-b border-slate-800">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <Icon name="route" size={18} className="text-violet-400" />
              <span className="text-sm font-semibold text-white">Journey</span>
              <span className="font-mono text-xs text-slate-400 bg-slate-800 px-1.5 py-0.5 rounded" data-testid="journey-modal-id">
                {journeyId}
              </span>
            </div>
            <p className="text-slate-300 text-sm font-medium">{specTitle}</p>
          </div>
          <button
            onClick={onClose}
            className="text-slate-500 hover:text-slate-300 transition-colors"
            data-testid="journey-modal-close"
          >
            <Icon name="close" size={20} />
          </button>
        </div>

        {/* Timeline body */}
        <div className="flex-1 overflow-y-auto p-5">
          {loading ? (
            <div className="text-slate-500 text-sm text-center py-8">Loading journey…</div>
          ) : events.length === 0 ? (
            <div className="text-slate-500 text-sm text-center py-8">
              No events recorded yet for this journey. They appear here as agents run.
            </div>
          ) : (
            <ol className="relative border-l border-slate-700 space-y-4 ml-3">
              {[...events].reverse().map((ev, i) => (
                <li key={i} className="ml-6" data-testid="journey-event-row">
                  <div className="absolute -left-3 w-6 h-6 rounded-full bg-slate-800 border border-slate-600 flex items-center justify-center">
                    <Icon name={STEP_ICONS[ev.event] || "fiber_manual_record"} size={12} className="text-violet-400" />
                  </div>
                  <div>
                    <p className="text-xs font-semibold text-slate-200">{ev.label}</p>
                    {ev.detail && (
                      <p className="text-xs text-slate-400 mt-0.5 font-mono truncate">{ev.detail}</p>
                    )}
                    <p className="text-[10px] text-slate-500 mt-0.5">
                      {new Date(ev.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}
                    </p>
                  </div>
                </li>
              ))}
            </ol>
          )}
        </div>

        {/* Footer: re-run button (→2551) */}
        <div className="flex items-center justify-between px-5 py-4 border-t border-slate-800">
          <p className="text-[11px] text-slate-500 font-mono">{specPath}</p>
          <button
            onClick={onRerun}
            className="flex items-center gap-1.5 bg-violet-600 hover:bg-violet-700 text-white text-xs font-semibold px-3 py-1.5 rounded-lg transition-colors"
            data-testid="journey-rerun-button"
          >
            <Icon name="replay" size={14} />
            Re-run build
          </button>
        </div>
      </div>
    </div>
  );
}
