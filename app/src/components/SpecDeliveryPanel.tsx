import { useEffect, useMemo, useState } from "react";
import Icon from "./Icon";
import { api } from "../lib/api";
import { getServerOrigin } from "../lib/serverOrigin";
import { formatRelative } from "../lib/time";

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
  onUpdated?: () => void;
  onMessage?: (text: string, type?: "success" | "error") => void;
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

  // Also deduplicate by visible label + path cleanly, sorted alphabetically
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
  onUpdated,
  onMessage,
}: SpecDeliveryPanelProps) {
  const isDraftOrUnpromoted = !doc.spec_id || doc.status === "draft";
  const specId = doc.spec_id || "";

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
  const [loadingReceipts, setLoadingReceipts] = useState(false);
  const [progressUnavailable, setProgressUnavailable] = useState(false);

  const [copyingHandoff, setCopyingHandoff] = useState(false);
  const [copiedHandoff, setCopiedHandoff] = useState(false);
  const [handoffError, setHandoffError] = useState<string | null>(null);

  const [confirmingComplete, setConfirmingComplete] = useState(false);
  const [revokingTokens, setRevokingTokens] = useState(false);
  const [actionFeedback, setActionFeedback] = useState<{ ok: boolean; text: string } | null>(null);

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

  const loadDeliveryData = async (cancelledRef?: { current: boolean }) => {
    if (!specId || doc.status === "draft") return;
    setLoadingReceipts(true);
    try {
      const [receiptsRes, reposRes] = await Promise.all([
        api.get<SpecReceiptsResponse>(
          `/specs/by-id/${encodeURIComponent(specId)}/receipts`
        ),
        api.get<ProjectsReposResponse>("/projects/repos"),
      ]);
      if (cancelledRef?.current) return;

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
        setSelectedRepo(repoPath);
        setSavedLink((prev) => ({ ...prev, repo_path: repoPath }));
      }
      if (receiptsRes?.target_branch && !doc.target_branch) {
        const branch = receiptsRes.target_branch;
        setTargetBranch(branch);
        setSavedLink((prev) => ({ ...prev, target_branch: branch }));
      }

      const rawRepos = Array.isArray(reposRes?.repos) ? reposRes.repos : [];
      setRepos(deduplicateRepos(rawRepos, receiptsRes?.repo_path || doc.repo_path));
    } catch {
      // Non-fatal: keep existing state so the rest of the spec card stays usable.
    } finally {
      if (!cancelledRef?.current) {
        setLoadingReceipts(false);
      }
    }
  };

  useEffect(() => {
    if (isDraftOrUnpromoted) return;
    const cancelledRef = { current: false };
    loadDeliveryData(cancelledRef);
    return () => {
      cancelledRef.current = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [specId, isDraftOrUnpromoted]);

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

  const saveRepoLink = async () => {
    const link = {
      repo_path: selectedRepo.trim(),
      target_branch: targetBranch.trim() || "main",
    };
    await api.patch(`/specs/by-id/${encodeURIComponent(specId)}/repo`, link);
    setSavedLink(link);
  };

  const handleSaveRepo = async () => {
    if (!specId || !selectedRepo.trim() || savingRepo) return;
    setSavingRepo(true);
    setRepoFeedback(null);
    try {
      await saveRepoLink();
      setRepoFeedback({ ok: true, text: "Repository saved." });
      onMessage?.("Linked repository updated.", "success");
      onUpdated?.();
    } catch {
      setRepoFeedback({ ok: false, text: "Could not save repository link." });
      onMessage?.("Could not save repository link.", "error");
    } finally {
      setSavingRepo(false);
    }
  };

  const handleCopyAgentHandoff = async () => {
    if (!specId || copyingHandoff) return;
    setCopyingHandoff(true);
    setCopiedHandoff(false);
    setHandoffError(null);
    try {
      // The handoff names the linked repository, and reports from any other
      // one are refused, so a pending choice has to be saved first.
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
    } catch {
      setHandoffError("Could not mint or copy agent handoff.");
      onMessage?.("Could not copy agent handoff.", "error");
    } finally {
      setCopyingHandoff(false);
    }
  };

  const handleConfirmComplete = async () => {
    if (confirmingComplete) return;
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
      const msg =
        err instanceof Error && err.message.trim()
          ? err.message
          : "Could not mark spec complete.";
      setActionFeedback({ ok: false, text: msg });
      onMessage?.(msg, "error");
    } finally {
      setConfirmingComplete(false);
    }
  };

  const handleRevokeTokens = async () => {
    if (!specId || revokingTokens) return;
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
    } catch {
      setActionFeedback({ ok: false, text: "Could not revoke handoff tokens." });
      onMessage?.("Could not revoke handoff tokens.", "error");
    } finally {
      setRevokingTokens(false);
    }
  };

  const canConfirmComplete =
    (deliveryState === "ready_for_review" || deliveryState === "merged") &&
    doc.status !== "complete";

  const activeTokenCount = activeTokens.length;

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
          {!isDraftOrUnpromoted && doc.status !== "complete" && (
            <button
              type="button"
              data-testid="copy-agent-handoff-button"
              onClick={handleCopyAgentHandoff}
              disabled={copyingHandoff}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white dark:bg-blue-500 dark:hover:bg-blue-400 dark:text-slate-950 transition-colors disabled:opacity-50"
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
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-700 text-white dark:bg-emerald-500 dark:hover:bg-emerald-400 dark:text-slate-950 transition-colors disabled:opacity-50"
            >
              <Icon name="check_circle" size={14} />
              {confirmingComplete ? "Confirming..." : "Confirm Complete"}
            </button>
          )}

          {!isDraftOrUnpromoted && activeTokenCount > 0 && (
            <button
              type="button"
              data-testid="revoke-handoff-tokens-button"
              onClick={handleRevokeTokens}
              disabled={revokingTokens}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-rose-300 bg-rose-50 text-rose-800 hover:bg-rose-100 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300 dark:hover:bg-rose-500/25 transition-colors disabled:opacity-50"
            >
              <Icon name="key_off" size={14} />
              {revokingTokens
                ? "Revoking..."
                : `Revoke handoff tokens (${activeTokenCount})`}
            </button>
          )}
        </div>
      </div>

      {isDraftOrUnpromoted ? (
        <div
          className="flex items-center gap-2 px-3 py-2 rounded-lg bg-slate-100 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-400"
          data-testid="handoff-draft-note"
        >
          <Icon name="lock" size={14} className="text-slate-500 flex-shrink-0" />
          <span>Promote this draft first to get a Spec ID and copy an agent handoff.</span>
        </div>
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

          {/* Repo & Target Branch Picker */}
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
                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 pl-3 pr-8 py-1.5 text-xs text-slate-900 dark:text-slate-100 focus:outline-none focus:border-blue-500"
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
                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-2.5 py-1.5 text-xs font-mono text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:border-blue-500"
              />
            </div>

            <button
              type="button"
              data-testid="save-repo-link-button"
              onClick={handleSaveRepo}
              disabled={savingRepo || !selectedRepo.trim()}
              className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-900 hover:bg-slate-800 text-white dark:bg-slate-100 dark:hover:bg-white dark:text-slate-900 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
            >
              {savingRepo ? "Saving..." : "Save"}
            </button>
          </div>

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
                            isGitDetected
                              ? "bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30"
                              : "bg-blue-50 text-blue-800 border-blue-200 dark:bg-blue-500/15 dark:text-blue-300 dark:border-blue-500/30"
                          }`}
                        >
                          {isGitDetected ? "Git detected" : "Agent reported"}
                        </span>
                        {receipt.reported_at && (
                          <span className="ml-auto text-[11px] text-slate-500 dark:text-slate-400">
                            {formatRelative(receipt.reported_at)}
                          </span>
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
    </div>
  );
}
