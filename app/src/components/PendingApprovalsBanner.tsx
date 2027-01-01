import { useCallback, useEffect, useRef, useState } from 'react';
import {
  apiFetch,
  getRemoteCsrfToken,
  isLikelyRemoteOrigin,
  isRemoteSessionActive,
} from '../lib/remoteCsrf';
import { followApproval, stopApproved, useApprovalsShownInChat, type ApprovalAnswer } from '../lib/approvals';
import { formatLimitRaiseChange, type ActiveWorkflowRun } from '../lib/agentUtils';
import {
  normalizeHostPlatformLabel,
  useHostPlatformCopy,
  type KnownHostPlatform,
} from '../lib/hostPlatformCopy';

export interface PendingToolApproval {
  approval_id: string;
  tool: string;
  status: string;
  summary: string;
  full_action?: string | null;
  /** What it does, in plain words. Never shown without the real action. */
  purpose?: string | null;
  /** The project it will run in, whichever project is open by then. */
  folder?: string | null;
  chat_id?: string | null;
  run_id?: string | null;
  created?: number;
  expires_at?: number;
  decided_at?: number | null;
  has_continuation?: boolean;
  execution_result?: unknown;
  execution_error?: string | null;
}

export interface PendingApprovalsBannerProps {
  active?: boolean;
  pollIntervalMs?: number;
  csrfToken?: string | null;
  isRemote?: boolean;
  platformLabel?: string | null;
  onDecision?: (approvalId: string, decision: 'approved' | 'denied') => void;
}

interface ActionFeedback {
  approvalId: string;
  kind: 'success' | 'error';
  message: string;
}

function readStoredCsrfToken(explicitToken?: string | null): string | null {
  if (explicitToken) return explicitToken;
  return getRemoteCsrfToken();
}

function buildCsrfHeaders(csrfToken?: string | null, includeJson = false): Record<string, string> {
  const headers: Record<string, string> = {};
  if (includeJson) {
    headers['Content-Type'] = 'application/json';
  }
  const token = readStoredCsrfToken(csrfToken);
  if (token) {
    headers['X-YourOS-CSRF'] = token;
  }
  return headers;
}

/** How long a "Done" note stays before it goes away by itself. */
const DONE_NOTE_MS = 3000;

function approvalTitle(approval: PendingToolApproval): string {
  return approval.purpose?.trim() || approval.summary;
}

export function PendingApprovalsBanner({
  active = true,
  pollIntervalMs = 5000,
  csrfToken = null,
  isRemote: isRemoteProp,
  platformLabel: platformLabelProp,
  onDecision,
}: PendingApprovalsBannerProps) {
  const [approvals, setApprovals] = useState<PendingToolApproval[]>([]);
  const [limitRaiseRuns, setLimitRaiseRuns] = useState<ActiveWorkflowRun[]>([]);
  const [detectedRemote, setDetectedRemote] = useState(false);
  const [sessionPlatformLabel, setSessionPlatformLabel] = useState<KnownHostPlatform | undefined>(
    undefined,
  );
  const [inFlight, setInFlight] = useState<Record<string, 'approve' | 'deny'>>({});
  const [limitRaiseInFlight, setLimitRaiseInFlight] = useState<Record<string, boolean>>({});
  const [feedback, setFeedback] = useState<ActionFeedback | null>(null);
  const [running, setRunning] = useState<{ id: string; title: string } | null>(null);
  const mountedRef = useRef(true);
  const shownInChat = useApprovalsShownInChat();
  const waiting = approvals.filter((a) => !shownInChat.has(a.approval_id));
  const effectiveIsRemote =
    isRemoteProp ?? (detectedRemote || isRemoteSessionActive() || isLikelyRemoteOrigin());
  const hostCopy = useHostPlatformCopy({
    enabled: active && limitRaiseRuns.length > 0 && platformLabelProp === undefined,
    platformLabel: platformLabelProp !== undefined ? platformLabelProp : sessionPlatformLabel,
    isRemote: effectiveIsRemote,
  });
  const totalWaiting = waiting.length + limitRaiseRuns.length;

  useEffect(() => {
    if (feedback?.kind !== 'success') return;
    const timer = setTimeout(() => setFeedback(null), DONE_NOTE_MS);
    return () => clearTimeout(timer);
  }, [feedback]);

  const fetchPending = useCallback(async () => {
    if (!active) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
      return;
    }

    const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch;

    try {
      const res = await doFetch('/api/chat/tool-approvals/pending', {
        method: 'GET',
        credentials: 'include',
      });
      if (res && res.ok) {
        const data = (await res.json()) as { approvals?: PendingToolApproval[] };
        if (mountedRef.current) {
          setApprovals(Array.isArray(data.approvals) ? data.approvals : []);
        }
      }
    } catch {
      // Transient polling errors are handled quietly until the next tick.
    }

    try {
      const runsRes = await doFetch('/api/workflows/active-runs', {
        method: 'GET',
        credentials: 'include',
      });
      if (runsRes && runsRes.ok) {
        const runsData = (await runsRes.json().catch(() => ({}))) as {
          runs?: ActiveWorkflowRun[];
        };
        if (!mountedRef.current) return;
        const rawRuns = Array.isArray(runsData.runs) ? runsData.runs : [];
        const withRaises = rawRuns.filter((r) => Boolean(r && r.run_id && r.pending_limit_raise));
        setLimitRaiseRuns(withRaises);

        if (
          withRaises.length > 0 &&
          isRemoteProp === undefined &&
          !isRemoteSessionActive() &&
          !isLikelyRemoteOrigin()
        ) {
          try {
            const sessRes = await doFetch('/api/remote-access/session', {
              method: 'GET',
              credentials: 'include',
            });
            if (sessRes && sessRes.ok) {
              const sessData = (await sessRes.json().catch(() => null)) as {
                is_remote?: boolean;
                remote?: boolean;
                platform_label?: string | null;
              } | null;
              if (mountedRef.current && sessData) {
                const remoteFlag = sessData.is_remote ?? sessData.remote;
                if (typeof remoteFlag === 'boolean') {
                  setDetectedRemote(remoteFlag);
                }
                const sessionPlatform = normalizeHostPlatformLabel(sessData.platform_label);
                if (sessionPlatform) {
                  setSessionPlatformLabel(sessionPlatform);
                }
              }
            }
          } catch {
            // Default to local host when session endpoint is unavailable on localhost.
          }
        }
      }
    } catch {
      // Ignore 404 or transient errors on active-runs so tool approvals never break.
    }
  }, [active, isRemoteProp]);

  useEffect(() => {
    mountedRef.current = true;
    if (!active) return () => {
      mountedRef.current = false;
    };

    void fetchPending();

    let intervalId: ReturnType<typeof setInterval> | null = null;
    if (pollIntervalMs > 0) {
      intervalId = setInterval(() => {
        void fetchPending();
      }, pollIntervalMs);
    }

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        void fetchPending();
      }
    };

    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibilityChange);
    }

    return () => {
      mountedRef.current = false;
      if (intervalId !== null) {
        clearInterval(intervalId);
      }
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleVisibilityChange);
      }
    };
  }, [active, pollIntervalMs, fetchPending]);

  const handleApprove = async (approval: PendingToolApproval) => {
    const id = approval.approval_id;
    if (inFlight[id]) return;

    setInFlight((prev) => ({ ...prev, [id]: 'approve' }));
    setFeedback(null);

    try {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch;
      const res = await doFetch(`/api/chat/tool-approvals/${encodeURIComponent(id)}/approve`, {
        method: 'POST',
        credentials: 'include',
        headers: buildCsrfHeaders(csrfToken, true),
        body: JSON.stringify({ continue_execution: true }),
      });

      const body = (await res.json().catch(() => ({}))) as ApprovalAnswer & { detail?: unknown };

      if (!mountedRef.current) return;

      if (!res.ok) {
        const errMsg =
          typeof body.detail === 'string'
            ? body.detail
            : res.status === 403
              ? 'This device does not have permission to approve actions.'
              : 'Could not approve this action. Please try again.';
        setFeedback({ approvalId: id, kind: 'error', message: errMsg });
        return;
      }

      setApprovals((prev) => prev.filter((item) => item.approval_id !== id));
      onDecision?.(id, 'approved');

      const title = approvalTitle(approval);
      setRunning({ id, title });
      const outcome = await followApproval(id, body);
      if (!mountedRef.current) return;
      setRunning(null);
      setFeedback(
        outcome.succeeded
          ? { approvalId: id, kind: 'success', message: `Done: ${title}` }
          : { approvalId: id, kind: 'error', message: `That didn't work: ${title}. ${outcome.error}` },
      );
    } catch {
      if (!mountedRef.current) return;
      setFeedback({
        approvalId: id,
        kind: 'error',
        message: `Could not reach ${hostCopy.host} to approve this action.`,
      });
    } finally {
      if (mountedRef.current) {
        setInFlight((prev) => {
          const next = { ...prev };
          delete next[id];
          return next;
        });
      }
    }
  };

  const handleDeny = async (approval: PendingToolApproval) => {
    const id = approval.approval_id;
    if (inFlight[id]) return;

    setInFlight((prev) => ({ ...prev, [id]: 'deny' }));
    setFeedback(null);

    try {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch;
      const res = await doFetch(`/api/chat/tool-approvals/${encodeURIComponent(id)}/deny`, {
        method: 'POST',
        credentials: 'include',
        headers: buildCsrfHeaders(csrfToken, false),
      });

      const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
      if (!mountedRef.current) return;

      if (!res.ok) {
        const errMsg =
          typeof body.detail === 'string'
            ? body.detail
            : res.status === 403
              ? 'This device does not have permission to deny actions.'
              : 'Could not deny this action. Please try again.';
        setFeedback({ approvalId: id, kind: 'error', message: errMsg });
        return;
      }

      setApprovals((prev) => prev.filter((item) => item.approval_id !== id));
      onDecision?.(id, 'denied');
      setFeedback({
        approvalId: id,
        kind: 'success',
        message: 'Action denied.',
      });
    } catch {
      if (!mountedRef.current) return;
      setFeedback({
        approvalId: id,
        kind: 'error',
        message: `Could not reach ${hostCopy.host} to deny this action.`,
      });
    } finally {
      if (mountedRef.current) {
        setInFlight((prev) => {
          const next = { ...prev };
          delete next[id];
          return next;
        });
      }
    }
  };

  const handleApproveLimitRaise = async (run: ActiveWorkflowRun) => {
    const raise = run.pending_limit_raise;
    if (!raise || limitRaiseInFlight[run.run_id]) return;

    setLimitRaiseInFlight((prev) => ({ ...prev, [run.run_id]: true }));
    setFeedback(null);

    try {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch;
      const res = await doFetch(
        `/api/workflows/runs/${encodeURIComponent(run.run_id)}/approve-limit-raise`,
        {
          method: 'POST',
          credentials: 'include',
          headers: buildCsrfHeaders(csrfToken, true),
          body: JSON.stringify({
            request_id: raise.request_id,
            field: raise.field,
            new_value: raise.new_value,
          }),
        },
      );
      const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
      if (!mountedRef.current) return;

      if (!res.ok) {
        const errMsg =
          typeof body.detail === 'string'
            ? body.detail
            : res.status === 403
              ? `Limit raises can only be approved on ${hostCopy.host}.`
              : 'Could not approve this limit raise. Please try again.';
        setFeedback({ approvalId: raise.request_id, kind: 'error', message: errMsg });
        return;
      }

      setLimitRaiseRuns((prev) => prev.filter((item) => item.run_id !== run.run_id));
      onDecision?.(raise.request_id, 'approved');
      setFeedback({
        approvalId: raise.request_id,
        kind: 'success',
        message: `Approved limit raise for ${run.workflow_name}`,
      });
    } catch {
      if (!mountedRef.current) return;
      setFeedback({
        approvalId: raise.request_id,
        kind: 'error',
        message: `Could not reach ${hostCopy.host} to approve this limit raise.`,
      });
    } finally {
      if (mountedRef.current) {
        setLimitRaiseInFlight((prev) => {
          const next = { ...prev };
          delete next[run.run_id];
          return next;
        });
      }
    }
  };

  if (totalWaiting === 0 && !feedback && !running) {
    return null;
  }

  return (
    <section
      data-testid="pending-approvals-banner"
      role="region"
      aria-label="Pending approvals"
      className={
        totalWaiting > 0
          ? 'rounded-2xl border border-amber-400 dark:border-amber-500/80 bg-amber-50 dark:bg-slate-900 shadow-sm p-3 space-y-2'
          : ''
      }
    >
      {totalWaiting > 0 && (
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-amber-950 dark:text-amber-200">
            {totalWaiting === 1
              ? '1 action waiting for approval'
              : `${totalWaiting} actions waiting for approval`}
          </h2>
        </div>
      )}

      {running && (
        <div
          data-testid="approval-running"
          className="flex items-center justify-between gap-3 rounded-xl px-3 py-2 text-xs font-medium bg-slate-100 dark:bg-slate-800 text-slate-800 dark:text-slate-100 border border-slate-200 dark:border-slate-700 break-words"
        >
          <span role="status" className="min-w-0">Running: {running.title}</span>
          <button
            type="button"
            onClick={() => void stopApproved(running.id)}
            className="shrink-0 inline-flex items-center justify-center min-h-[44px] px-3 underline hover:no-underline cursor-pointer"
          >
            Stop
          </button>
        </div>
      )}

      {feedback && (
        <div
          role={feedback.kind === 'error' ? 'alert' : 'status'}
          data-testid="approval-feedback"
          className={`flex items-start justify-between gap-3 rounded-xl px-3 py-2 text-xs font-medium ${
            feedback.kind === 'error'
              ? 'bg-red-100 dark:bg-red-950/60 text-red-800 dark:text-red-200 border border-red-200 dark:border-red-900'
              : 'bg-emerald-100 dark:bg-emerald-950/60 text-emerald-900 dark:text-emerald-200 border border-emerald-200 dark:border-emerald-900'
          }`}
        >
          <span className="min-w-0 break-words line-clamp-4">{feedback.message}</span>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            aria-label="Dismiss message"
            className="shrink-0 inline-flex items-center justify-center min-h-[44px] px-2 underline hover:no-underline cursor-pointer"
          >
            Dismiss
          </button>
        </div>
      )}

      {totalWaiting > 0 && (
        <ul className="space-y-2.5">
          {limitRaiseRuns.map((run) => {
            const raise = run.pending_limit_raise;
            if (!raise) return null;
            const isBusy = Boolean(limitRaiseInFlight[run.run_id]);
            const extraCost = raise.likely_extra_cost?.trim() || 'unknown';
            const runHeading = run.spec_title
              ? `${run.spec_title} (${run.workflow_name})`
              : run.workflow_name;

            return (
              <li
                key={`limit-raise-${run.run_id}`}
                data-testid={`pending-limit-raise-${run.run_id}`}
                className="rounded-xl border border-amber-200 dark:border-slate-700 bg-white dark:bg-slate-950 p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="text-sm font-medium text-slate-900 dark:text-white break-words">
                    Raise limit for {runHeading}
                  </p>
                  <p className="text-xs text-slate-700 dark:text-slate-300 break-words">
                    {formatLimitRaiseChange(raise)}
                  </p>
                  <p className="text-xs text-slate-600 dark:text-slate-400 break-words">
                    Likely extra usage or cost: {extraCost}
                  </p>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  {effectiveIsRemote ? (
                    <span
                      data-testid={`waiting-mac-limit-raise-${run.run_id}`}
                      className="inline-flex items-center min-h-[44px] px-3 py-2 rounded-lg bg-amber-100 dark:bg-amber-950/60 border border-amber-300 dark:border-amber-800 text-xs font-medium text-amber-900 dark:text-amber-200"
                    >
                      Waiting for approval on {hostCopy.host}
                    </span>
                  ) : (
                    <button
                      type="button"
                      data-testid={`approve-limit-raise-banner-${run.run_id}`}
                      disabled={isBusy}
                      onClick={() => void handleApproveLimitRaise(run)}
                      className="inline-flex items-center justify-center min-h-[44px] rounded-lg bg-emerald-700 hover:bg-emerald-800 active:bg-emerald-900 px-3.5 py-2 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      {isBusy ? 'Approving...' : `Approve on ${hostCopy.short}`}
                    </button>
                  )}
                </div>
              </li>
            );
          })}

          {waiting.map((approval) => {
            const busyState = inFlight[approval.approval_id];
            const isBusy = Boolean(busyState);

            return (
              <li
                key={approval.approval_id}
                data-testid={`pending-approval-${approval.approval_id}`}
                className="rounded-xl border border-amber-200 dark:border-slate-700 bg-white dark:bg-slate-950 p-3 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3"
              >
                <div className="min-w-0 flex-1 space-y-1.5">
                  <p className="text-sm font-medium text-slate-900 dark:text-white break-words">
                    {approvalTitle(approval)}
                  </p>
                  {approval.full_action && (
                    <pre
                      data-testid="approval-full-action"
                      className="max-h-24 overflow-auto rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 px-3 py-2 text-xs font-mono text-slate-800 dark:text-slate-200 whitespace-pre-wrap break-all"
                    >
                      {approval.full_action}
                    </pre>
                  )}
                  {approval.folder && (
                    <p data-testid="approval-folder" className="text-xs text-slate-600 dark:text-slate-300 break-all">
                      In {approval.folder}
                    </p>
                  )}
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => void handleDeny(approval)}
                    className="inline-flex items-center justify-center min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 px-3.5 py-2 text-xs font-semibold text-slate-800 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {busyState === 'deny' ? 'Denying...' : 'Deny'}
                  </button>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => void handleApprove(approval)}
                    className="inline-flex items-center justify-center min-h-[44px] rounded-lg bg-emerald-700 hover:bg-emerald-800 active:bg-emerald-900 px-3.5 py-2 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {busyState === 'approve' ? 'Approving...' : 'Approve'}
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export default PendingApprovalsBanner;
