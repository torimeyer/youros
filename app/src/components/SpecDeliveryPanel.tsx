import { useEffect, useMemo, useRef, useState } from "react";
import Icon from "./Icon";
import { api } from "../lib/api";
import {
  normalizeHostPlatformLabel,
  useHostPlatformCopy,
  type KnownHostPlatform,
} from "../lib/hostPlatformCopy";
import { getServerOrigin } from "../lib/serverOrigin";
import { formatRelative } from "../lib/time";
import HandoffRuntimeModal, {
  inferOppositeTarget,
  type RuntimeKind,
  type SpecResumePreview,
} from "./HandoffRuntimeModal";

export interface SpecDeliveryCriterion {
  text: string;
  checked: boolean;
}

export interface SpecDeliveryDoc {
  path: string;
  title: string;
  spec_id?: string;
  status: "draft" | "ready" | "in-progress" | "complete";
  project_id?: string;
  repo_path?: string;
  target_branch?: string;
  spec_revision?: number;
  delivery_state?: string;
  receipt_count?: number;
  active_handoff_tokens_count?: number;
}

export interface SpecNextStep {
  row: number;
  kind: string;
  status_label: string;
  summary: string;
  actions: string[];
  active_owner?: string | null;
  first_unchecked?: { criterion_id?: string; text: string } | null;
  stale_items?: string[];
}

export interface SpecTaskCounts {
  total: number;
  completed: number;
  open: number;
  has_linked_tasks: boolean;
  label: string;
}

export interface SpecOutsideWork {
  uncommitted_changes?: {
    count: number;
    files: Array<{ path: string; status: string }>;
  };
  unlinked_commits?: Array<{
    sha: string;
    short_sha?: string;
    message: string;
    author?: string;
    timestamp?: string;
  }>;
  reported_tests?: Array<{ note: string; reported_at: string }>;
  needs_fresh_review?: boolean;
  latest_review_agent?: string | null;
}

export interface SpecDeliveryReport {
  title: string;
  spec_id: string;
  goal: string;
  status_label: string;
  generated_at: string;
  checks: Array<{ id: string; text: string; status: string; evidence?: string }>;
  findings: Array<{ summary: string; status: string }>;
  repairs: Array<{ agent?: string; summary: string }>;
  open_items: string[];
  markdown?: string;
}

interface RepoOption {
  name: string;
  path: string;
  canonical_repo_path?: string;
  branch?: string;
  target_branch?: string;
}

interface ProjectsReposResponse {
  repos?: RepoOption[];
  active_repo_path?: string;
}

interface RemoteSessionInfo {
  is_remote?: boolean;
  authenticated?: boolean;
  permission?: string;
  platform_label?: string | null;
}

interface CriterionReported {
  criterion_id?: string;
  exact_text?: string;
  text?: string;
  passed?: boolean;
  verified?: boolean;
  evidence?: string;
}

interface DeliveryReceipt {
  receipt_id: string;
  spec_id?: string;
  project_id?: string | null;
  repo_path?: string | null;
  branch?: string | null;
  commit_sha?: string;
  source?: string | null;
  session_id?: string | null;
  role?: string | null;
  reported_at?: string;
  summary?: string;
  test_results?:
    | string
    | {
        passed?: number;
        failed?: number;
        summary?: string;
        command?: string;
      }
    | Record<string, unknown>
    | null;
  evidence_source?: string;
  spec_revision?: string | number | null;
  criteria_reported?: CriterionReported[];
  delivery_event?: string;
}

interface ActiveHandoffToken {
  token_id: string;
  spec_id?: string;
  role?: string;
  session_id?: string | null;
  created_at?: string;
  expires_at?: string;
}

interface SpecReceiptsResponse {
  spec_id?: string;
  receipts?: DeliveryReceipt[];
  progress_unavailable?: boolean;
  delivery_state?: string;
  spec_revision?: number;
  active_tokens?: ActiveHandoffToken[];
  active_handoff_tokens?: ActiveHandoffToken[];
  repo_path?: string | null;
  target_branch?: string | null;
  project_id?: string | null;
  remote_permission?: string | null;
  next_step?: SpecNextStep | null;
  task_counts?: SpecTaskCounts | null;
  outside_work?: SpecOutsideWork | null;
  delivery_report?: SpecDeliveryReport | null;
}

interface HandoffTokenResponse {
  token: string;
  token_id?: string;
  spec_id?: string;
  role?: string;
  expires_at?: string;
  spec_revision?: number;
  repo_path?: string | null;
  target_branch?: string | null;
  criteria?: Array<{ criterion_id?: string; text: string; checked?: boolean }>;
}

export interface SpecDeliveryPanelProps {
  doc: SpecDeliveryDoc;
  criteria: SpecDeliveryCriterion[];
  remotePermission?: string | null;
  onUpdated?: () => void;
  onMessage?: (text: string, type?: "success" | "error") => void;
  onOpenAgent?: (agentName: string) => void;
  onNextStepChange?: (
    specPath: string,
    info: { nextStep: SpecNextStep | null; deliveryState?: string }
  ) => void;
}

function encodeDocPath(path: string): string {
  return path.split("/").map(encodeURIComponent).join("/");
}

function normalizeRepoPath(path: string): string {
  return path.trim().replace(/\/+$/, "");
}

function repoBasename(path: string): string {
  const cleaned = normalizeRepoPath(path);
  const parts = cleaned.split("/");
  return parts[parts.length - 1] || cleaned;
}

export function scrubPrivateText(input?: string | null): string {
  if (!input) return "";
  return input
    .replace(/Bearer\s+[A-Za-z0-9._~+/-]+=*/gi, "[redacted-token]")
    .replace(/\byos_[A-Za-z0-9_-]+/g, "[redacted-token]")
    .replace(/\bsk-[A-Za-z0-9_-]+/g, "[redacted-key]")
    .replace(/\bAIza[A-Za-z0-9_-]+/g, "[redacted-key]")
    .replace(/\bgh[pousr]_[A-Za-z0-9_]+/g, "[redacted-key]")
    .replace(/\/Users\/[^\s"'`),;]+/g, "[local-path]")
    .replace(/\/home\/[^\s"'`),;]+/g, "[local-path]")
    .replace(/\/private\/[^\s"'`),;]+/g, "[local-path]")
    .replace(/\/var\/folders\/[^\s"'`),;]+/g, "[local-path]")
    .replace(/~\/[^\s"'`),;]+/g, "[local-path]");
}

function normalizeCheckStatusLabel(raw?: string): string {
  const norm = (raw || "").trim().toLowerCase();
  if (norm === "verified" || norm === "passed" || norm === "complete") {
    return "Verified";
  }
  if (norm === "stale" || norm === "out_of_date" || norm === "out-of-date") {
    return "Out of date";
  }
  if (norm === "unverified" || norm === "reported") {
    return "Unverified";
  }
  if (norm === "failed" || norm === "rejected") {
    return "Failed";
  }
  return "Pending";
}

export function buildSafeDeliveryReportMarkdown(params: {
  report: SpecDeliveryReport | null;
  doc: SpecDeliveryDoc;
  criteria: SpecDeliveryCriterion[];
  nextStep: SpecNextStep | null;
}): string {
  const { report, doc, criteria, nextStep } = params;
  const safeTitle = scrubPrivateText(report?.title || doc.title || "Plan");
  const safeSpecId = scrubPrivateText(report?.spec_id || doc.spec_id || "");
  const safeGoal = scrubPrivateText(report?.goal || doc.title || "");
  const safeStatus = scrubPrivateText(
    report?.status_label || nextStep?.status_label || doc.status
  );
  const safeGeneratedAt = scrubPrivateText(
    report?.generated_at || new Date().toISOString()
  );

  const checks =
    Array.isArray(report?.checks) && report!.checks.length > 0
      ? report!.checks.map((c) => ({
          id: scrubPrivateText(c.id),
          text: scrubPrivateText(c.text),
          statusLabel: normalizeCheckStatusLabel(c.status),
          evidence: scrubPrivateText(c.evidence || ""),
        }))
      : criteria.map((c, idx) => ({
          id: `ac_${idx + 1}`,
          text: scrubPrivateText(c.text),
          statusLabel: c.checked ? "Verified" : "Pending",
          evidence: "",
        }));

  const findings = Array.isArray(report?.findings) ? report!.findings : [];
  const repairs = Array.isArray(report?.repairs) ? report!.repairs : [];
  const openItems = Array.isArray(report?.open_items) ? report!.open_items : [];

  const lines: string[] = [
    `# Delivery Report: ${safeTitle}${safeSpecId ? ` (${safeSpecId})` : ""}`,
    "",
    `Status: ${safeStatus}`,
    `Generated: ${safeGeneratedAt}`,
    safeGoal ? `Goal: ${safeGoal}` : "",
    "",
    "## Checks",
    ...(checks.length > 0
      ? checks.map(
          (c) =>
            `- [${c.statusLabel}] ${c.id ? `${c.id}: ` : ""}${c.text}${
              c.evidence ? ` (Evidence: ${c.evidence})` : ""
            }`
        )
      : ["- No checks recorded."]),
    "",
    "## Findings",
    ...(findings.length > 0
      ? findings.map(
          (f) =>
            `- [${scrubPrivateText(f.status || "open")}] ${scrubPrivateText(f.summary)}`
        )
      : ["- None."]),
    "",
    "## Repairs",
    ...(repairs.length > 0
      ? repairs.map(
          (r) =>
            `- ${r.agent ? `${scrubPrivateText(r.agent)}: ` : ""}${scrubPrivateText(
              r.summary
            )}`
        )
      : ["- None."]),
    "",
    "## Open Items",
    ...(openItems.length > 0
      ? openItems.map((item) => `- ${scrubPrivateText(item)}`)
      : ["- None."]),
  ];

  return lines.filter((line, idx, arr) => !(line === "" && arr[idx - 1] === "")).join("\n");
}

function deduplicateRepos(repos: RepoOption[], currentRepoPath?: string): RepoOption[] {
  const byCanonical = new Map<string, RepoOption>();
  for (const repo of repos) {
    if (!repo || !repo.path) continue;
    const canonical = normalizeRepoPath(repo.canonical_repo_path || repo.path);
    if (!canonical) continue;
    const isCanonicalEntry = normalizeRepoPath(repo.path) === canonical;
    const existing = byCanonical.get(canonical);
    if (!existing || isCanonicalEntry) {
      byCanonical.set(canonical, {
        ...repo,
        path: canonical,
        name: (isCanonicalEntry && repo.name) || repoBasename(canonical),
      });
    }
  }

  if (currentRepoPath && currentRepoPath.trim()) {
    const normalizedCurrent = normalizeRepoPath(currentRepoPath);
    if (!byCanonical.has(normalizedCurrent)) {
      byCanonical.set(normalizedCurrent, {
        name: repoBasename(normalizedCurrent),
        path: normalizedCurrent,
        target_branch: "main",
      });
    }
  }

  return Array.from(byCanonical.values()).sort((a, b) =>
    a.name.localeCompare(b.name)
  );
}

function formatTestResults(testResults: DeliveryReceipt["test_results"]): string {
  if (!testResults) return "";
  if (typeof testResults === "string") return testResults;
  if (typeof testResults === "object") {
    const obj = testResults as Record<string, unknown>;
    if (typeof obj.summary === "string" && obj.summary.trim()) {
      return obj.summary.trim();
    }
    const parts: string[] = [];
    if (typeof obj.passed === "number") parts.push(`${obj.passed} passed`);
    if (typeof obj.failed === "number") parts.push(`${obj.failed} failed`);
    if (typeof obj.command === "string" && obj.command.trim()) {
      parts.push(`(${obj.command.trim()})`);
    }
    if (parts.length > 0) return parts.join(", ");
    try {
      return JSON.stringify(obj);
    } catch {
      return "";
    }
  }
  return String(testResults);
}

function inferRuntimeFromSource(source?: string | null): RuntimeKind | null {
  const lower = (source || "").toLowerCase();
  if (!lower) return null;
  if (lower.includes("claude") || lower.includes("sonnet") || lower.includes("opus")) {
    return "claude";
  }
  if (lower.includes("codex") || lower.includes("gpt") || lower.includes("astra")) {
    return "codex";
  }
  if (lower.includes("gemini") || lower.includes("flash")) {
    return "gemini";
  }
  return null;
}

function buildAgentHandoffPrompt(params: {
  specId: string;
  title: string;
  specPath: string;
  repoPath: string;
  targetBranch: string;
  specRevision: number;
  criteria: SpecDeliveryCriterion[];
  token: string;
  origin: string;
}): string {
  const {
    specId,
    title,
    specPath,
    repoPath,
    targetBranch,
    specRevision,
    criteria,
    token,
    origin,
  } = params;

  const reportUrl = `${origin}/api/specs/by-id/${encodeURIComponent(specId)}/report`;
  const criteriaLines =
    criteria.length > 0
      ? criteria
          .map(
            (c, idx) =>
              `- ac_${idx + 1} [${c.checked ? "x" : " "}]: ${c.text}`
          )
          .join("\n")
      : "- (No acceptance criteria listed yet)";

  const examplePayload = JSON.stringify(
    {
      receipt_id: "<unique-id-for-this-report>",
      status: "ready-for-review",
      source: "<your-agent-name>",
      role: "implement",
      commit_sha: "<full-40-char-commit-sha>",
      branch: "<your-worktree-branch>",
      repo_path: repoPath || "<canonical-repo-path>",
      summary: "Concise summary of verified changes",
      test_results: "Exact test command and pass/fail counts",
      expected_revision: specRevision,
      criteria_results:
        criteria.length > 0
          ? [{ criterion_id: "ac_1", passed: true, evidence: "Exact test or check output" }]
          : [],
    },
    null,
    2
  );

  return [
    `# yourOS Spec Handoff: ${specId} (${title})`,
    "",
    `Spec ID: ${specId}`,
    `Title: ${title}`,
    `Spec file path: ${specPath}`,
    `Canonical repository: ${repoPath || "(not linked yet)"}`,
    `Target branch: ${targetBranch || "main"}`,
    `Spec revision: ${specRevision}`,
    "",
    "## Acceptance Criteria",
    criteriaLines,
    "",
    "## Safety Constraints",
    `- Work inside an isolated git worktree off ${targetBranch || "main"}.`,
    "- Preserve existing functionality and run all relevant tests before finishing.",
    `- Include ${specId} in commit messages, and put "Closes ${specId}" on the final commit.`,
    "- Report only acceptance criteria you actually verified with concrete evidence.",
    "- Never merge, push, deploy, or restart the live app unless explicitly authorized.",
    "",
    "## Report Back to yourOS",
    `Endpoint: POST ${reportUrl}`,
    `Header: Authorization: Bearer ${token}`,
    "Header: Content-Type: application/json",
    "",
    "Example request:",
    `curl -sS -X POST "${reportUrl}" \\`,
    `  -H "Authorization: Bearer ${token}" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '${examplePayload}'`,
    "",
    "Each response returns the new spec_revision. Send it as expected_revision in your next report.",
    "A 409 with current_revision means the spec changed: re-read the criteria in that response, then send the report again with expected_revision set to current_revision.",
    "If you never got a response, send the same report again with the same receipt_id. It is only counted once.",
    "",
    "## Offline Fallback",
    "If yourOS is unreachable, finish your work normally and include the full commit SHA plus the retryable report command above in your final response.",
  ].join("\n");
}

export default function SpecDeliveryPanel({
  doc,
  criteria,
  remotePermission = null,
  onUpdated,
  onMessage,
  onOpenAgent,
  onNextStepChange,
}: SpecDeliveryPanelProps) {
  const isDraft = doc.status === "draft";
  const hasSpecId = Boolean(doc.spec_id);
  const isDraftOrUnpromoted = !hasSpecId || isDraft;
  const specId = doc.spec_id || "";
  const planKey = `${specId}|${doc.path}`;

  const requestSeqRef = useRef(0);

  const [loadedPlanKey, setLoadedPlanKey] = useState<string>(planKey);
  const [repos, setRepos] = useState<RepoOption[]>([]);
  const [selectedRepo, setSelectedRepo] = useState<string>(
    doc.repo_path ? normalizeRepoPath(doc.repo_path) : ""
  );
  const [targetBranch, setTargetBranch] = useState<string>(
    doc.target_branch || "main"
  );
  const [savedLink, setSavedLink] = useState({
    repo_path: doc.repo_path ? normalizeRepoPath(doc.repo_path) : "",
    target_branch: doc.target_branch || "main",
  });
  const [savingRepo, setSavingRepo] = useState(false);
  const [repoFeedback, setRepoFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const [receipts, setReceipts] = useState<DeliveryReceipt[]>([]);
  const [activeTokens, setActiveTokens] = useState<ActiveHandoffToken[]>([]);
  const [deliveryState, setDeliveryState] = useState<string>(
    doc.delivery_state || "unstarted"
  );
  const [specRevision, setSpecRevision] = useState<number>(
    doc.spec_revision ?? 1
  );
  const [nextStep, setNextStep] = useState<SpecNextStep | null>(null);
  const [taskCounts, setTaskCounts] = useState<SpecTaskCounts | null>(null);
  const [outsideWork, setOutsideWork] = useState<SpecOutsideWork | null>(null);
  const [deliveryReport, setDeliveryReport] = useState<SpecDeliveryReport | null>(null);
  const [detectedRemotePermission, setDetectedRemotePermission] = useState<string | null>(null);
  const [actionForbidden, setActionForbidden] = useState(false);

  const [loadingReceipts, setLoadingReceipts] = useState(false);
  const [progressUnavailable, setProgressUnavailable] = useState(false);

  const [copyingHandoff, setCopyingHandoff] = useState(false);
  const [copiedHandoff, setCopiedHandoff] = useState(false);
  const [handoffError, setHandoffError] = useState<string | null>(null);

  const [confirmingComplete, setConfirmingComplete] = useState(false);
  const [revokingTokens, setRevokingTokens] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const [busyCommitSha, setBusyCommitSha] = useState<string | null>(null);
  const [reportingTests, setReportingTests] = useState(false);
  const [showReportDrawer, setShowReportDrawer] = useState(false);
  const [probingResume, setProbingResume] = useState(false);
  const [resumeModalState, setResumeModalState] = useState<{
    open: boolean;
    mode: "resume" | "choose_ai";
    preview: SpecResumePreview | null;
  }>({ open: false, mode: "resume", preview: null });

  // Immediately clear stale state when switching plans so old advice never lingers.
  if (loadedPlanKey !== planKey) {
    setLoadedPlanKey(planKey);
    setReceipts([]);
    setActiveTokens([]);
    setDeliveryState(doc.delivery_state || "unstarted");
    setSpecRevision(doc.spec_revision ?? 1);
    setNextStep(null);
    setTaskCounts(null);
    setOutsideWork(null);
    setDeliveryReport(null);
    setProgressUnavailable(false);
    setHandoffError(null);
    setActionFeedback(null);
    setRepoFeedback(null);
    setShowReportDrawer(false);
    setResumeModalState({ open: false, mode: "resume", preview: null });
  }

  useEffect(() => {
    const repoPath = doc.repo_path ? normalizeRepoPath(doc.repo_path) : "";
    setSelectedRepo(repoPath);
    setSavedLink((prev) => ({ ...prev, repo_path: repoPath }));
  }, [doc.repo_path]);

  useEffect(() => {
    const branch = doc.target_branch || "main";
    setTargetBranch(branch);
    setSavedLink((prev) => ({ ...prev, target_branch: branch }));
  }, [doc.target_branch]);

  useEffect(() => {
    if (doc.delivery_state) {
      setDeliveryState(doc.delivery_state);
    }
  }, [doc.delivery_state]);

  const [detectedPlatformLabel, setDetectedPlatformLabel] = useState<
    KnownHostPlatform | undefined
  >(undefined);
  const effectivePermission = remotePermission ?? detectedRemotePermission;
  const isReadOnlyPhone =
    actionForbidden ||
    effectivePermission === "view" ||
    effectivePermission === "interact";
  const hostCopy = useHostPlatformCopy({
    enabled: isReadOnlyPhone && detectedPlatformLabel === undefined,
    platformLabel: detectedPlatformLabel,
    isRemote: isReadOnlyPhone ? true : undefined,
  });

  const loadDeliveryData = async () => {
    if (!specId || doc.status === "draft") return;
    const seq = ++requestSeqRef.current;
    setLoadingReceipts(true);
    try {
      const [receiptsSettled, reposSettled, sessionSettled] = await Promise.allSettled([
        api.get<SpecReceiptsResponse>(
          `/specs/by-id/${encodeURIComponent(specId)}/receipts`
        ),
        api.get<ProjectsReposResponse>("/projects/repos"),
        api.get<RemoteSessionInfo>("/remote-access/session"),
      ]);

      if (seq !== requestSeqRef.current) return;

      let resolvedRepoPath = doc.repo_path;

      if (receiptsSettled.status === "fulfilled") {
        const receiptsRes = receiptsSettled.value;
        const list = Array.isArray(receiptsRes?.receipts) ? receiptsRes.receipts : [];
        setReceipts(list);
        setProgressUnavailable(receiptsRes?.progress_unavailable === true);

        const tokens = Array.isArray(receiptsRes?.active_tokens)
          ? receiptsRes.active_tokens
          : Array.isArray(receiptsRes?.active_handoff_tokens)
            ? receiptsRes.active_handoff_tokens
            : [];
        setActiveTokens(tokens);

        if (typeof receiptsRes?.delivery_state === "string" && receiptsRes.delivery_state) {
          setDeliveryState(receiptsRes.delivery_state);
        }
        if (typeof receiptsRes?.spec_revision === "number") {
          setSpecRevision(receiptsRes.spec_revision);
        }
        if (receiptsRes?.repo_path && !doc.repo_path) {
          const repoPath = normalizeRepoPath(receiptsRes.repo_path);
          resolvedRepoPath = repoPath;
          setSelectedRepo(repoPath);
          setSavedLink((prev) => ({ ...prev, repo_path: repoPath }));
        } else if (receiptsRes?.repo_path) {
          resolvedRepoPath = receiptsRes.repo_path;
        }
        if (receiptsRes?.target_branch && !doc.target_branch) {
          const branch = receiptsRes.target_branch;
          setTargetBranch(branch);
          setSavedLink((prev) => ({ ...prev, target_branch: branch }));
        }

        const incomingNextStep = receiptsRes?.next_step ?? null;
        setNextStep(incomingNextStep);
        setTaskCounts(receiptsRes?.task_counts ?? null);
        setOutsideWork(receiptsRes?.outside_work ?? null);
        setDeliveryReport(receiptsRes?.delivery_report ?? null);

        if (typeof receiptsRes?.remote_permission === "string") {
          setDetectedRemotePermission(receiptsRes.remote_permission);
        }

        onNextStepChange?.(doc.path, {
          nextStep: incomingNextStep,
          deliveryState: receiptsRes?.delivery_state,
        });
      }

      if (sessionSettled.status === "fulfilled" && sessionSettled.value) {
        const perm = sessionSettled.value.permission;
        if (typeof perm === "string" && perm.length > 0) {
          setDetectedRemotePermission(perm);
        }
        const sessionPlatform = normalizeHostPlatformLabel(sessionSettled.value.platform_label);
        if (sessionPlatform) {
          setDetectedPlatformLabel(sessionPlatform);
        }
      }

      if (reposSettled.status === "fulfilled") {
        const rawRepos = Array.isArray(reposSettled.value?.repos)
          ? reposSettled.value.repos
          : [];
        setRepos(deduplicateRepos(rawRepos, resolvedRepoPath));
      } else {
        const status = (reposSettled.reason as { status?: number } | null)?.status;
        if (status === 403) {
          setActionForbidden(true);
        }
        setRepos(deduplicateRepos([], resolvedRepoPath));
      }
    } finally {
      if (seq === requestSeqRef.current) {
        setLoadingReceipts(false);
      }
    }
  };

  useEffect(() => {
    if (isDraftOrUnpromoted) return;
    void loadDeliveryData();
    return () => {
      requestSeqRef.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [specId, doc.path, isDraftOrUnpromoted]);

  const chronologicalReceipts = useMemo(() => {
    return [...receipts].sort((a, b) => {
      const ta = a.reported_at ? Date.parse(a.reported_at) : NaN;
      const tb = b.reported_at ? Date.parse(b.reported_at) : NaN;
      if (Number.isFinite(ta) && Number.isFinite(tb)) {
        return ta - tb;
      }
      return 0;
    });
  }, [receipts]);

  const latestImplementReceipt = useMemo(() => {
    for (let i = chronologicalReceipts.length - 1; i >= 0; i -= 1) {
      const r = chronologicalReceipts[i];
      if (!r.role || r.role === "implement") return r;
    }
    return chronologicalReceipts[chronologicalReceipts.length - 1] ?? null;
  }, [chronologicalReceipts]);

  const previousRuntime = useMemo(
    () => inferRuntimeFromSource(latestImplementReceipt?.source),
    [latestImplementReceipt]
  );

  const checkForbiddenError = (err: unknown): boolean => {
    if ((err as { status?: number } | null)?.status === 403) {
      setActionForbidden(true);
      return true;
    }
    return false;
  };

  const saveRepoLink = async () => {
    const link = {
      repo_path: selectedRepo.trim(),
      target_branch: targetBranch.trim() || "main",
    };
    await api.patch(`/specs/by-id/${encodeURIComponent(specId)}/repo`, link);
    setSavedLink(link);
  };

  const handleSaveRepo = async () => {
    if (!specId || !selectedRepo.trim() || savingRepo || isReadOnlyPhone) return;
    setSavingRepo(true);
    setRepoFeedback(null);
    try {
      await saveRepoLink();
      setRepoFeedback({ ok: true, text: "Repository saved." });
      onMessage?.("Linked repository updated.", "success");
      onUpdated?.();
    } catch (err) {
      if (!checkForbiddenError(err)) {
        setRepoFeedback({ ok: false, text: "Could not save repository link." });
        onMessage?.("Could not save repository link.", "error");
      }
    } finally {
      setSavingRepo(false);
    }
  };

  const handleCopyAgentHandoff = async () => {
    if (!specId || copyingHandoff || isReadOnlyPhone) return;
    setCopyingHandoff(true);
    setCopiedHandoff(false);
    setHandoffError(null);
    try {
      const hasPendingLink =
        selectedRepo.trim() !== "" &&
        (selectedRepo.trim() !== savedLink.repo_path ||
          (targetBranch.trim() || "main") !== savedLink.target_branch);
      if (hasPendingLink) {
        await saveRepoLink();
        onUpdated?.();
      }
      const res = await api.post<HandoffTokenResponse>(
        `/specs/by-id/${encodeURIComponent(specId)}/handoff-token`,
        { role: "implement" }
      );
      const token = res?.token;
      if (!token) {
        throw new Error("Missing handoff token");
      }
      const liveCriteria: SpecDeliveryCriterion[] =
        Array.isArray(res.criteria) && res.criteria.length > 0
          ? res.criteria.map((c) => ({ text: c.text, checked: Boolean(c.checked) }))
          : criteria;
      const promptText = buildAgentHandoffPrompt({
        specId,
        title: doc.title,
        specPath: doc.path,
        repoPath: selectedRepo || res.repo_path || doc.repo_path || "",
        targetBranch:
          targetBranch.trim() || res.target_branch || doc.target_branch || "main",
        specRevision:
          typeof res.spec_revision === "number" ? res.spec_revision : specRevision,
        criteria: liveCriteria,
        token,
        origin: getServerOrigin() || window.location.origin,
      });
      await navigator.clipboard.writeText(promptText);
      setCopiedHandoff(true);
      onMessage?.("Copied agent handoff to clipboard.", "success");
      await loadDeliveryData();
      setTimeout(() => setCopiedHandoff(false), 3000);
    } catch (err) {
      if (!checkForbiddenError(err)) {
        setHandoffError("Could not mint or copy agent handoff.");
        onMessage?.("Could not copy agent handoff.", "error");
      }
    } finally {
      setCopyingHandoff(false);
    }
  };

  const handleConfirmComplete = async () => {
    if (confirmingComplete || isReadOnlyPhone) return;
    setConfirmingComplete(true);
    setActionFeedback(null);
    try {
      await api.post(`/specs/${encodeDocPath(doc.path)}/complete`, {
        archive: false,
      });
      setDeliveryState("complete");
      setActionFeedback({ ok: true, text: "Spec confirmed complete." });
      onMessage?.("Spec marked complete.", "success");
      onUpdated?.();
    } catch (err) {
      if (!checkForbiddenError(err)) {
        const msg =
          err instanceof Error && err.message.trim()
            ? err.message
            : "Could not mark spec complete.";
        setActionFeedback({ ok: false, text: msg });
        onMessage?.(msg, "error");
      }
    } finally {
      setConfirmingComplete(false);
    }
  };

  const handleRevokeTokens = async () => {
    if (!specId || revokingTokens || isReadOnlyPhone) return;
    setRevokingTokens(true);
    setActionFeedback(null);
    try {
      await api.delete(
        `/specs/by-id/${encodeURIComponent(specId)}/handoff-tokens`
      );
      setActiveTokens([]);
      setActionFeedback({ ok: true, text: "Handoff tokens revoked." });
      onMessage?.("Handoff tokens revoked.", "success");
      onUpdated?.();
    } catch (err) {
      if (!checkForbiddenError(err)) {
        setActionFeedback({ ok: false, text: "Could not revoke handoff tokens." });
        onMessage?.("Could not revoke handoff tokens.", "error");
      }
    } finally {
      setRevokingTokens(false);
    }
  };

  const handleLinkCommit = async (commitSha: string) => {
    if (!specId || busyCommitSha || isReadOnlyPhone) return;
    setBusyCommitSha(commitSha);
    try {
      await api.post(`/specs/by-id/${encodeURIComponent(specId)}/commits/link`, {
        commit_sha: commitSha,
      });
      setActionFeedback({
        ok: true,
        text: "Commit linked to this plan (marked linked, not verified).",
      });
      await loadDeliveryData();
      onUpdated?.();
    } catch (err) {
      if (!checkForbiddenError(err)) {
        setActionFeedback({ ok: false, text: "Could not link commit." });
      }
    } finally {
      setBusyCommitSha(null);
    }
  };

  const handleUnlinkCommit = async (commitSha: string) => {
    if (!specId || busyCommitSha || isReadOnlyPhone) return;
    setBusyCommitSha(commitSha);
    try {
      await api.post(`/specs/by-id/${encodeURIComponent(specId)}/commits/unlink`, {
        commit_sha: commitSha,
      });
      setActionFeedback({ ok: true, text: "Commit unlinked from this plan." });
      await loadDeliveryData();
      onUpdated?.();
    } catch (err) {
      if (!checkForbiddenError(err)) {
        setActionFeedback({ ok: false, text: "Could not unlink commit." });
      }
    } finally {
      setBusyCommitSha(null);
    }
  };

  const handleReportTests = async () => {
    if (!specId || reportingTests || isReadOnlyPhone) return;
    setReportingTests(true);
    try {
      await api.post(`/specs/by-id/${encodeURIComponent(specId)}/reported-tests`, {
        note: "I ran the tests",
      });
      setOutsideWork((prev) => ({
        ...prev,
        reported_tests: [
          ...(prev?.reported_tests ?? []),
          { note: "I ran the tests", reported_at: new Date().toISOString() },
        ],
      }));
      setActionFeedback({
        ok: true,
        text: "Noted as reported, not verified. Run checks to verify.",
      });
      await loadDeliveryData();
    } catch (err) {
      if (!checkForbiddenError(err)) {
        setActionFeedback({ ok: false, text: "Could not save reported test note." });
      }
    } finally {
      setReportingTests(false);
    }
  };

  const handleOpenResume = async (mode: "resume" | "choose_ai") => {
    if (!specId || probingResume || isReadOnlyPhone) return;
    setProbingResume(true);
    const probeTarget: RuntimeKind =
      mode === "resume"
        ? previousRuntime || "claude"
        : inferOppositeTarget(previousRuntime || "claude").runtime;
    try {
      const preview = await api.get<SpecResumePreview>(
        `/specs/by-id/${encodeURIComponent(specId)}/resume-preview?target_runtime=${encodeURIComponent(probeTarget)}`
      );
      if (preview?.already_running && preview.active_agent) {
        onOpenAgent?.(preview.active_agent);
        onMessage?.(
          `${preview.active_agent} is already working on this plan.`,
          "success"
        );
        return;
      }
      setResumeModalState({
        open: true,
        mode,
        preview: preview && Object.keys(preview).length > 0 ? preview : null,
      });
    } catch (err) {
      if (!checkForbiddenError(err)) {
        setResumeModalState({ open: true, mode, preview: null });
      }
    } finally {
      setProbingResume(false);
    }
  };

  const safeReportMarkdown = useMemo(
    () =>
      buildSafeDeliveryReportMarkdown({
        report: deliveryReport,
        doc,
        criteria,
        nextStep,
      }),
    [deliveryReport, doc, criteria, nextStep]
  );

  const handleSaveLocalReport = () => {
    const blob = new Blob([safeReportMarkdown], {
      type: "text/markdown;charset=utf-8",
    });
    if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${specId || "plan"}-delivery-report.md`;
      document.body.appendChild(anchor);
      if (typeof navigator === "undefined" || !/jsdom/i.test(navigator.userAgent)) {
        anchor.click();
      }
      document.body.removeChild(anchor);
      if (typeof URL.revokeObjectURL === "function") {
        URL.revokeObjectURL(url);
      }
    }
    setActionFeedback({ ok: true, text: "Saved local copy of delivery report." });
  };

  const canConfirmComplete =
    !isReadOnlyPhone &&
    (deliveryState === "ready_for_review" || deliveryState === "merged") &&
    doc.status !== "complete";

  const activeTokenCount = activeTokens.length;
  const uncheckedCriteria = criteria.filter((c) => !c.checked);
  const projectLabel = repoBasename(selectedRepo || doc.repo_path || "");
  const latestTestsSummary = latestImplementReceipt
    ? formatTestResults(latestImplementReceipt.test_results)
    : "";
  const openFindingsCount = Array.isArray(deliveryReport?.findings)
    ? deliveryReport!.findings.filter((f) => f.status !== "resolved").length
    : 0;

  const hasOutsideWork = Boolean(
    (outsideWork?.uncommitted_changes && outsideWork.uncommitted_changes.count > 0) ||
      (outsideWork?.unlinked_commits && outsideWork.unlinked_commits.length > 0) ||
      (outsideWork?.reported_tests && outsideWork.reported_tests.length > 0) ||
      outsideWork?.needs_fresh_review ||
      (!isDraftOrUnpromoted && !isReadOnlyPhone && doc.status !== "complete" && outsideWork)
  );

  const showCompleteFallbackState =
    doc.status === "complete" && (!nextStep || nextStep.row === 11);

  return (
    <div
      className="mt-4 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/60 p-4 space-y-4"
      data-testid="spec-delivery-panel"
      onClick={(e) => e.stopPropagation()}
    >
      {/* Header row + primary handoff / review actions */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Icon name="sync_alt" size={16} className="text-slate-600 dark:text-slate-400" />
          <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-700 dark:text-slate-300">
            Delivery &amp; Cross-Session Sync
          </h4>
          {specId && (
            <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-slate-200/80 text-slate-700 dark:bg-slate-800 dark:text-slate-300">
              rev {specRevision}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!isDraftOrUnpromoted && !isReadOnlyPhone && doc.status !== "complete" && (
            <button
              type="button"
              data-testid="copy-agent-handoff-button"
              onClick={handleCopyAgentHandoff}
              disabled={copyingHandoff}
              className="min-h-[44px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white dark:bg-blue-500 dark:hover:bg-blue-400 dark:text-slate-950 transition-colors disabled:opacity-50"
            >
              <Icon name={copiedHandoff ? "check" : "content_copy"} size={14} />
              {copyingHandoff
                ? "Minting handoff..."
                : copiedHandoff
                  ? "Copied handoff"
                  : "Copy agent handoff"}
            </button>
          )}

          {canConfirmComplete && (
            <button
              type="button"
              data-testid="confirm-complete-button"
              onClick={handleConfirmComplete}
              disabled={confirmingComplete}
              className="min-h-[44px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-700 text-white dark:bg-emerald-500 dark:hover:bg-emerald-400 dark:text-slate-950 transition-colors disabled:opacity-50"
            >
              <Icon name="check_circle" size={14} />
              {confirmingComplete ? "Confirming..." : "Confirm Complete"}
            </button>
          )}

          {!isDraftOrUnpromoted && !isReadOnlyPhone && activeTokenCount > 0 && (
            <button
              type="button"
              data-testid="revoke-handoff-tokens-button"
              onClick={handleRevokeTokens}
              disabled={revokingTokens}
              className="min-h-[44px] inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-rose-300 bg-rose-50 text-rose-800 hover:bg-rose-100 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300 dark:hover:bg-rose-500/25 transition-colors disabled:opacity-50"
            >
              <Icon name="key_off" size={14} />
              {revokingTokens
                ? "Revoking..."
                : `Revoke handoff tokens (${activeTokenCount})`}
            </button>
          )}
        </div>
      </div>

      {/* Unified Progress & Next Step Card for all promoted specs */}
      {!isDraft && (
        <div
          data-testid="spec-next-step-card"
          className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/80 p-3.5 space-y-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-400">
                {projectLabel ? `Plan status · ${projectLabel}` : "Plan status"}
              </p>
            </div>
            {(nextStep?.status_label || doc.status) && (
              <span
                data-testid="next-step-status-label"
                className="px-2.5 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-800 border border-slate-200 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-700"
              >
                {nextStep?.status_label ||
                  (doc.status === "complete"
                    ? "Done"
                    : doc.status === "in-progress"
                      ? "In progress"
                      : "Ready")}
              </span>
            )}
          </div>

          {(nextStep || taskCounts) && (
            <div
              data-testid="delivery-summary-rows"
              className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-xs text-slate-600 dark:text-slate-400 border-t border-b border-slate-100 dark:border-slate-800 py-2"
            >
              <div className="flex items-center justify-between">
                <span>Plan</span>
                <span className="font-medium text-slate-800 dark:text-slate-200">
                  Plan approved
                </span>
              </div>
              {taskCounts && (
                <div
                  className="flex items-center justify-between"
                  data-testid="spec-task-counts"
                >
                  <span>Linked tasks</span>
                  <span className="font-medium text-slate-800 dark:text-slate-200">
                    {taskCounts.total === 0
                      ? "No linked tasks"
                      : taskCounts.label || `${taskCounts.completed} of ${taskCounts.total}`}
                  </span>
                </div>
              )}
              <div className="flex items-center justify-between">
                <span>Implementation</span>
                <span className="font-medium text-slate-800 dark:text-slate-200">
                  {latestImplementReceipt?.source
                    ? `${latestImplementReceipt.source} (Complete)`
                    : doc.status === "in-progress"
                      ? "In progress"
                      : "Pending"}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span>Automated tests</span>
                <span className="font-medium text-slate-800 dark:text-slate-200">
                  {latestTestsSummary || "Pending"}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span>Independent review</span>
                <span className="font-medium text-slate-800 dark:text-slate-200">
                  {openFindingsCount > 0
                    ? `${openFindingsCount} ${openFindingsCount === 1 ? "finding" : "findings"}`
                    : deliveryReport?.findings && deliveryReport.findings.length > 0
                      ? "Passed"
                      : "Pending"}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span>Final acceptance</span>
                <span className="font-medium text-slate-800 dark:text-slate-200">
                  {doc.status === "complete" && (!nextStep || nextStep.row === 11)
                    ? "Accepted"
                    : "Pending"}
                </span>
              </div>
            </div>
          )}

          {showCompleteFallbackState ? (
            uncheckedCriteria.length === 0 ? (
              <div
                className="flex items-center gap-2 px-3 py-2 rounded-lg bg-green-500/10 border border-green-500/20"
                data-testid="spec-fully-done"
              >
                <Icon
                  name="check_circle"
                  size={16}
                  className="text-green-600 dark:text-green-400"
                />
                <p className="text-xs text-green-700 dark:text-green-300">
                  <span className="font-bold">Done.</span> Every task closed and the feature is live.
                </p>
              </div>
            ) : (
              <div
                className="flex items-start gap-2 px-3 py-2 rounded-lg bg-amber-500/10 border border-amber-500/20"
                data-testid="done-unchecked-info"
              >
                <Icon
                  name="info"
                  size={16}
                  className="text-amber-600 dark:text-amber-400 flex-shrink-0 mt-0.5"
                />
                <div className="min-w-0">
                  <p className="text-xs text-amber-700 dark:text-amber-300">
                    <span className="font-bold">
                      Done, with {uncheckedCriteria.length} unconfirmed{" "}
                      {uncheckedCriteria.length === 1 ? "criterion" : "criteria"}.
                    </span>{" "}
                    These were never checked off. Nothing is blocked, this is just so you know:
                  </p>
                  <ul className="mt-1 space-y-0.5">
                    {uncheckedCriteria.map((c, i) => (
                      <li
                        key={i}
                        className="text-xs text-amber-700 dark:text-amber-300 min-w-0 break-words"
                      >
                        • {c.text}
                      </li>
                    ))}
                  </ul>
                </div>
              </div>
            )
          ) : nextStep ? (
            <div className="space-y-1.5">
              <p
                data-testid="spec-next-step-summary"
                className="text-xs font-medium text-slate-800 dark:text-slate-200"
              >
                <span className="font-bold">Next:</span> {nextStep.summary}
              </p>
              {nextStep.first_unchecked && (
                <p className="text-xs text-slate-600 dark:text-slate-400">
                  First unchecked:{" "}
                  {nextStep.first_unchecked.criterion_id
                    ? `${nextStep.first_unchecked.criterion_id}: `
                    : ""}
                  {nextStep.first_unchecked.text}
                </p>
              )}
              {Array.isArray(nextStep.stale_items) && nextStep.stale_items.length > 0 && (
                <p className="text-xs text-amber-700 dark:text-amber-300">
                  Needs recheck: {nextStep.stale_items.join(", ")}
                </p>
              )}
            </div>
          ) : doc.status === "ready" ? (
            <p
              data-testid="spec-next-step-summary"
              className="text-xs text-slate-700 dark:text-slate-300"
            >
              <span className="font-bold">Next:</span> Click &quot;Build it&quot; below to start work on this plan.
            </p>
          ) : (
            <p
              data-testid="spec-next-step-summary"
              className="text-xs text-slate-700 dark:text-slate-300"
            >
              <span className="font-bold">Next:</span> Agents are working. Progress updates here as tasks and checks finish.
            </p>
          )}

          {hasSpecId && (
            <div className="flex flex-wrap items-center gap-2 pt-1" data-testid="next-step-actions">
              {isReadOnlyPhone ? (
                <span
                  data-testid="continue-on-mac-notice"
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-xs font-medium text-slate-700 dark:text-slate-300"
                >
                  <Icon name="laptop_mac" size={14} />
                  Continue on {hostCopy.short}
                </span>
              ) : nextStep?.active_owner ? (
                <button
                  type="button"
                  data-testid="open-active-owner-button"
                  onClick={() => onOpenAgent?.(nextStep.active_owner!)}
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white transition-colors"
                >
                  <Icon name="open_in_new" size={14} />
                  Open {nextStep.active_owner}
                </button>
              ) : (
                (doc.status !== "complete" || Boolean(nextStep && nextStep.row <= 9)) && (
                  <>
                    <button
                      type="button"
                      data-testid="resume-work-button"
                      disabled={probingResume}
                      onClick={() => void handleOpenResume("resume")}
                      className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white transition-colors disabled:opacity-50"
                    >
                      <Icon name="play_arrow" size={15} />
                      Resume work
                    </button>
                    <button
                      type="button"
                      data-testid="choose-ai-button"
                      disabled={probingResume}
                      onClick={() => void handleOpenResume("choose_ai")}
                      className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-medium border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors disabled:opacity-50"
                    >
                      <Icon name="swap_horiz" size={15} />
                      Choose AI
                    </button>
                  </>
                )
              )}

              <button
                type="button"
                data-testid="view-evidence-button"
                onClick={() => setShowReportDrawer(true)}
                className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-medium border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors"
              >
                <Icon name="assignment" size={15} />
                View evidence
              </button>
            </div>
          )}
        </div>
      )}

      {isDraftOrUnpromoted ? (
        doc.status !== "complete" && (
          <div
            className="flex items-center gap-2 px-3 py-2 rounded-lg bg-slate-100 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-400"
            data-testid="handoff-draft-note"
          >
            <Icon name="lock" size={14} className="text-slate-500 flex-shrink-0" />
            <span>Promote this draft first to get a Spec ID and copy an agent handoff.</span>
          </div>
        )
      ) : (
        <>
          {handoffError && (
            <p className="text-xs text-rose-700 dark:text-rose-300">{handoffError}</p>
          )}

          {actionFeedback && (
            <p
              className={`text-xs font-medium ${
                actionFeedback.ok
                  ? "text-emerald-700 dark:text-emerald-300"
                  : "text-rose-700 dark:text-rose-300"
              }`}
            >
              {actionFeedback.text}
            </p>
          )}

          {/* Outside Work Section (1D): Found -> Linked -> Verified */}
          {hasOutsideWork && (
            <div
              data-testid="outside-work-section"
              className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-3 space-y-2.5 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h5 className="text-[11px] font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-400">
                  Work Outside yourOS
                </h5>
                {!isReadOnlyPhone && doc.status !== "complete" && (
                  <button
                    type="button"
                    data-testid="report-tests-button"
                    disabled={reportingTests}
                    onClick={() => void handleReportTests()}
                    className="min-h-[44px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors disabled:opacity-50"
                  >
                    <Icon name="terminal" size={14} />
                    {reportingTests ? "Saving..." : "I ran the tests"}
                  </button>
                )}
              </div>

              {outsideWork?.needs_fresh_review && (
                <div
                  data-testid="fresh-review-banner"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300/60 dark:border-amber-500/30 bg-amber-50 dark:bg-amber-500/10 px-3 py-2 text-amber-900 dark:text-amber-200"
                >
                  <span>A newer commit followed the last review finding.</span>
                  {!isReadOnlyPhone && (
                    <button
                      type="button"
                      data-testid="request-fresh-review-button"
                      onClick={() => void handleOpenResume("choose_ai")}
                      className="min-h-[44px] px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-xs font-semibold transition-colors"
                    >
                      Review again
                    </button>
                  )}
                </div>
              )}

              {outsideWork?.uncommitted_changes &&
                outsideWork.uncommitted_changes.count > 0 && (
                  <div className="space-y-1">
                    <div className="flex items-center gap-2 font-medium text-slate-800 dark:text-slate-200">
                      <span>
                        {outsideWork.uncommitted_changes.count} uncommitted{" "}
                        {outsideWork.uncommitted_changes.count === 1 ? "file" : "files"}
                      </span>
                      <span className="px-2 py-0.5 rounded-full text-[10px] border border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300">
                        Found, not verified
                      </span>
                    </div>
                    {Array.isArray(outsideWork.uncommitted_changes.files) &&
                      outsideWork.uncommitted_changes.files.length > 0 && (
                        <p className="font-mono text-[11px] text-slate-600 dark:text-slate-400">
                          {outsideWork.uncommitted_changes.files
                            .map((f) => scrubPrivateText(f.path))
                            .join(", ")}
                        </p>
                      )}
                  </div>
                )}

              {outsideWork?.unlinked_commits && outsideWork.unlinked_commits.length > 0 && (
                <div className="space-y-1.5" data-testid="unlinked-commits-list">
                  <p className="font-medium text-slate-700 dark:text-slate-300">
                    Found, not linked
                  </p>
                  {outsideWork.unlinked_commits.map((commit) => {
                    const shortSha = commit.short_sha || commit.sha.slice(0, 7);
                    return (
                      <div
                        key={commit.sha}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-200 dark:border-slate-700 px-2.5 py-1.5"
                      >
                        <div className="min-w-0 flex items-center gap-2">
                          <span className="font-mono font-medium px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800">
                            {shortSha}
                          </span>
                          <span className="truncate text-slate-800 dark:text-slate-200">
                            {commit.message}
                          </span>
                        </div>
                        {!isReadOnlyPhone && (
                          <button
                            type="button"
                            data-testid={`link-commit-${shortSha}`}
                            disabled={busyCommitSha === commit.sha}
                            onClick={() => void handleLinkCommit(commit.sha)}
                            className="min-h-[44px] px-3 py-1.5 rounded-lg bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900 text-xs font-semibold transition-colors disabled:opacity-50"
                          >
                            Link
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}

              {outsideWork?.reported_tests && outsideWork.reported_tests.length > 0 && (
                <div className="space-y-1">
                  {outsideWork.reported_tests.map((rt, idx) => (
                    <div
                      key={idx}
                      data-testid="reported-test-note"
                      className="flex flex-wrap items-center gap-2 text-slate-700 dark:text-slate-300"
                    >
                      <span>{rt.note}</span>
                      <span className="px-2 py-0.5 rounded-full text-[10px] border border-slate-300 bg-slate-100 text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        Reported, not verified
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Repo & Target Branch Picker (read-only on restricted phones) */}
          {!isReadOnlyPhone && (
            <div className="flex flex-wrap items-end gap-2 pt-1">
              <div className="flex-1 min-w-[200px]">
                <label
                  htmlFor={`spec-repo-${specId}`}
                  className="block text-[11px] font-medium text-slate-600 dark:text-slate-400 mb-1"
                >
                  Linked repository
                </label>
                <select
                  id={`spec-repo-${specId}`}
                  data-testid="spec-repo-select"
                  value={selectedRepo}
                  onChange={(e) => {
                    const nextPath = e.target.value;
                    setSelectedRepo(nextPath);
                    const matched = repos.find((r) => r.path === nextPath);
                    if (matched?.target_branch) {
                      setTargetBranch(matched.target_branch);
                    }
                  }}
                  className="w-full min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 pl-3 pr-8 py-1.5 text-xs text-slate-900 dark:text-slate-100 focus:outline-none focus:border-blue-500"
                >
                  <option value="">Select a repository...</option>
                  {repos.map((repo) => (
                    <option key={repo.path} value={repo.path}>
                      {repo.name} ({repo.path})
                    </option>
                  ))}
                </select>
              </div>

              <div className="w-36">
                <label
                  htmlFor={`spec-branch-${specId}`}
                  className="block text-[11px] font-medium text-slate-600 dark:text-slate-400 mb-1"
                >
                  Target branch
                </label>
                <input
                  id={`spec-branch-${specId}`}
                  type="text"
                  data-testid="spec-target-branch-input"
                  value={targetBranch}
                  onChange={(e) => setTargetBranch(e.target.value)}
                  placeholder="main"
                  className="w-full min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-2.5 py-1.5 text-xs font-mono text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:border-blue-500"
                />
              </div>

              <button
                type="button"
                data-testid="save-repo-link-button"
                onClick={handleSaveRepo}
                disabled={savingRepo || !selectedRepo.trim()}
                className="min-h-[44px] px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-slate-900 hover:bg-slate-800 text-white dark:bg-slate-100 dark:hover:bg-white dark:text-slate-900 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
              >
                {savingRepo ? "Saving..." : "Save"}
              </button>
            </div>
          )}

          {repoFeedback && (
            <p
              className={`text-xs ${
                repoFeedback.ok
                  ? "text-emerald-700 dark:text-emerald-300"
                  : "text-rose-700 dark:text-rose-300"
              }`}
            >
              {repoFeedback.text}
            </p>
          )}

          {/* Delivery Activity Timeline */}
          <div className="pt-2 border-t border-slate-200 dark:border-slate-800">
            <h5 className="text-[11px] font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-400 mb-2">
              Delivery Activity
            </h5>

            {progressUnavailable && (
              <p className="mb-2 text-xs font-medium text-amber-800 dark:text-amber-300">
                Some progress for this plan could not be read
              </p>
            )}

            {loadingReceipts && chronologicalReceipts.length === 0 ? (
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Loading delivery activity...
              </p>
            ) : chronologicalReceipts.length === 0 ? (
              !progressUnavailable && (
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  No delivery activity recorded yet.
                </p>
              )
            ) : (
              <ol className="space-y-2.5" data-testid="delivery-activity-timeline">
                {chronologicalReceipts.map((receipt) => {
                  const shortSha = receipt.commit_sha
                    ? receipt.commit_sha.slice(0, 7)
                    : "";
                  const isGitDetected = receipt.evidence_source === "git_detected";
                  const isHumanLinked =
                    receipt.evidence_source === "human_linked" ||
                    receipt.evidence_source === "manual_link" ||
                    receipt.delivery_event === "commit_linked";
                  const testResultText = formatTestResults(receipt.test_results);
                  const reportedCriteria = Array.isArray(receipt.criteria_reported)
                    ? receipt.criteria_reported
                    : [];

                  return (
                    <li
                      key={receipt.receipt_id}
                      data-testid="delivery-receipt-item"
                      className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/80 p-3 space-y-1.5 text-xs"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        {shortSha && (
                          <span
                            data-testid="receipt-short-sha"
                            title={receipt.commit_sha}
                            className="font-mono font-medium px-1.5 py-0.5 rounded bg-slate-200/80 text-slate-800 dark:bg-slate-800 dark:text-slate-200"
                          >
                            {shortSha}
                          </span>
                        )}
                        {receipt.branch && (
                          <span
                            data-testid="receipt-branch"
                            className="font-mono px-2 py-0.5 rounded-full bg-violet-50 text-violet-800 border border-violet-200 dark:bg-violet-500/15 dark:text-violet-300 dark:border-violet-500/30"
                          >
                            {receipt.branch}
                          </span>
                        )}
                        {(receipt.source || receipt.role) && (
                          <span
                            data-testid="receipt-source"
                            className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 border border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700"
                          >
                            {[receipt.source, receipt.role].filter(Boolean).join(" / ")}
                          </span>
                        )}
                        <span
                          data-testid="receipt-evidence-source"
                          className={`px-2 py-0.5 rounded-full font-medium border ${
                            isHumanLinked
                              ? "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-500/15 dark:text-amber-300 dark:border-amber-500/30"
                              : isGitDetected
                                ? "bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30"
                                : "bg-blue-50 text-blue-800 border-blue-200 dark:bg-blue-500/15 dark:text-blue-300 dark:border-blue-500/30"
                          }`}
                        >
                          {isHumanLinked
                            ? "Linked, not verified"
                            : isGitDetected
                              ? "Git detected"
                              : "Agent reported"}
                        </span>
                        {receipt.reported_at && (
                          <span className="ml-auto text-[11px] text-slate-500 dark:text-slate-400">
                            {formatRelative(receipt.reported_at)}
                          </span>
                        )}
                        {isHumanLinked && receipt.commit_sha && !isReadOnlyPhone && (
                          <button
                            type="button"
                            data-testid={`unlink-commit-${shortSha}`}
                            disabled={busyCommitSha === receipt.commit_sha}
                            onClick={() => void handleUnlinkCommit(receipt.commit_sha!)}
                            className="min-h-[44px] px-2.5 py-1 rounded-lg border border-slate-300 dark:border-slate-700 text-[11px] font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors disabled:opacity-50"
                          >
                            Unlink
                          </button>
                        )}
                      </div>

                      {receipt.summary && (
                        <p className="text-slate-800 dark:text-slate-200">
                          {receipt.summary}
                        </p>
                      )}

                      {testResultText && (
                        <p className="font-mono text-[11px] text-slate-600 dark:text-slate-400 bg-slate-100 dark:bg-slate-950/60 border border-slate-200 dark:border-slate-800 rounded px-2 py-1">
                          {testResultText}
                        </p>
                      )}

                      {reportedCriteria.length > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-0.5">
                          {reportedCriteria.map((cr, idx) => {
                            const passed =
                              cr.passed !== false && cr.verified !== false;
                            const label =
                              cr.criterion_id || cr.exact_text || cr.text || `ac_${idx + 1}`;
                            return (
                              <span
                                key={`${receipt.receipt_id}-cr-${idx}`}
                                data-testid="receipt-criterion-chip"
                                title={cr.evidence || undefined}
                                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium border ${
                                  passed
                                    ? "bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30"
                                    : "bg-rose-50 text-rose-800 border-rose-200 dark:bg-rose-500/15 dark:text-rose-300 dark:border-rose-500/30"
                                }`}
                              >
                                <Icon
                                  name={passed ? "check" : "close"}
                                  size={12}
                                />
                                <span>{label}</span>
                                {cr.evidence && (
                                  <span className="opacity-80 max-w-[200px] truncate">
                                    : {cr.evidence}
                                  </span>
                                )}
                              </span>
                            );
                          })}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ol>
            )}
          </div>
        </>
      )}

      {/* Resume work & Choose AI modal (1C) */}
      <HandoffRuntimeModal
        isOpen={resumeModalState.open}
        onClose={() => setResumeModalState({ open: false, mode: "resume", preview: null })}
        specId={specId || undefined}
        specTitle={doc.title}
        resumeMode={resumeModalState.mode}
        initialPreview={resumeModalState.preview}
        previousRuntime={previousRuntime}
        onOpenRunningAgent={onOpenAgent}
        onHandedOff={() => {
          onMessage?.("Started agent in the plan's working folder.", "success");
          void loadDeliveryData();
          onUpdated?.();
        }}
      />

      {/* Private Delivery Report Drawer / Modal (1F) */}
      {showReportDrawer && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Delivery report"
          data-testid="delivery-report-drawer"
          onClick={() => setShowReportDrawer(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
        >
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-lg max-h-[85vh] overflow-y-auto p-5 shadow-2xl space-y-4 text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3 border-b border-slate-200 dark:border-slate-800 pb-3">
              <div>
                <h3 className="text-base font-semibold text-slate-900 dark:text-white">
                  {scrubPrivateText(deliveryReport?.title || doc.title)}
                </h3>
                <p className="text-slate-500 dark:text-slate-400 mt-0.5">
                  {scrubPrivateText(
                    deliveryReport?.status_label || nextStep?.status_label || doc.status
                  )}
                </p>
              </div>
              <button
                type="button"
                aria-label="Close report"
                onClick={() => setShowReportDrawer(false)}
                className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center text-slate-500 hover:text-slate-900 dark:hover:text-white"
              >
                <Icon name="close" size={18} />
              </button>
            </div>

            <div>
              <h4 className="font-semibold uppercase tracking-wider text-slate-500 mb-1">
                Goal
              </h4>
              <p className="text-slate-800 dark:text-slate-200">
                {scrubPrivateText(deliveryReport?.goal || doc.title)}
              </p>
            </div>

            <div>
              <h4 className="font-semibold uppercase tracking-wider text-slate-500 mb-1.5">
                Checks &amp; Evidence
              </h4>
              <ul className="space-y-1.5">
                {(Array.isArray(deliveryReport?.checks) && deliveryReport!.checks.length > 0
                  ? deliveryReport!.checks
                  : criteria.map((c, idx) => ({
                      id: `ac_${idx + 1}`,
                      text: c.text,
                      status: c.checked ? "verified" : "pending",
                      evidence: "",
                    }))
                ).map((chk, idx) => {
                  const statusLabel = normalizeCheckStatusLabel(chk.status);
                  const isWarn =
                    statusLabel === "Unverified" ||
                    statusLabel === "Out of date" ||
                    statusLabel === "Failed";
                  return (
                    <li
                      key={`${chk.id}-${idx}`}
                      className="rounded-lg border border-slate-200 dark:border-slate-800 p-2.5 space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-slate-900 dark:text-slate-100">
                          {scrubPrivateText(chk.id)}: {scrubPrivateText(chk.text)}
                        </span>
                        <span
                          className={`px-2 py-0.5 rounded-full text-[10px] font-semibold border ${
                            isWarn
                              ? "bg-amber-50 text-amber-800 border-amber-300 dark:bg-amber-500/15 dark:text-amber-300 dark:border-amber-500/30"
                              : statusLabel === "Verified"
                                ? "bg-emerald-50 text-emerald-800 border-emerald-300 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30"
                                : "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700"
                          }`}
                        >
                          {statusLabel}
                        </span>
                      </div>
                      {chk.evidence && (
                        <p className="text-slate-600 dark:text-slate-400 font-mono text-[11px]">
                          {scrubPrivateText(chk.evidence)}
                        </p>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>

            {Array.isArray(deliveryReport?.findings) && deliveryReport!.findings.length > 0 && (
              <div>
                <h4 className="font-semibold uppercase tracking-wider text-slate-500 mb-1">
                  Findings
                </h4>
                <ul className="space-y-1 text-slate-800 dark:text-slate-200">
                  {deliveryReport!.findings.map((f, idx) => (
                    <li key={idx}>
                      • [{scrubPrivateText(f.status)}] {scrubPrivateText(f.summary)}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {Array.isArray(deliveryReport?.repairs) && deliveryReport!.repairs.length > 0 && (
              <div>
                <h4 className="font-semibold uppercase tracking-wider text-slate-500 mb-1">
                  Repairs
                </h4>
                <ul className="space-y-1 text-slate-800 dark:text-slate-200">
                  {deliveryReport!.repairs.map((r, idx) => (
                    <li key={idx}>
                      • {r.agent ? `${scrubPrivateText(r.agent)}: ` : ""}
                      {scrubPrivateText(r.summary)}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {Array.isArray(deliveryReport?.open_items) &&
              deliveryReport!.open_items.length > 0 && (
                <div>
                  <h4 className="font-semibold uppercase tracking-wider text-slate-500 mb-1">
                    Open Items
                  </h4>
                  <ul className="space-y-1 text-slate-800 dark:text-slate-200">
                    {deliveryReport!.open_items.map((item, idx) => (
                      <li key={idx}>• {scrubPrivateText(item)}</li>
                    ))}
                  </ul>
                </div>
              )}

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-slate-200 dark:border-slate-800">
              <button
                type="button"
                onClick={() => setShowReportDrawer(false)}
                className="min-h-[44px] px-3.5 py-2 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
              >
                Close
              </button>
              <button
                type="button"
                data-testid="save-delivery-report-button"
                onClick={handleSaveLocalReport}
                className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-slate-900 hover:bg-slate-800 text-white dark:bg-slate-100 dark:text-slate-900 transition-colors"
              >
                <Icon name="download" size={14} />
                Save local copy
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
