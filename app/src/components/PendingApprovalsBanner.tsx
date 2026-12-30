import { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetch, getRemoteCsrfToken } from '../lib/remoteCsrf';
import { followApproval, stopApproved, useApprovalsShownInChat, type ApprovalAnswer } from '../lib/approvals';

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
  onDecision,
}: PendingApprovalsBannerProps) {
  const [approvals, setApprovals] = useState<PendingToolApproval[]>([]);
  const [inFlight, setInFlight] = useState<Record<string, 'approve' | 'deny'>>({});
  const [feedback, setFeedback] = useState<ActionFeedback | null>(null);
  const [running, setRunning] = useState<{ id: string; title: string } | null>(null);
  const mountedRef = useRef(true);
  const shownInChat = useApprovalsShownInChat();
  const waiting = approvals.filter((a) => !shownInChat.has(a.approval_id));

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

    try {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch;
      const res = await doFetch('/api/chat/tool-approvals/pending', {
        method: 'GET',
        credentials: 'include',
      });
      if (!res.ok) return;
      const data = (await res.json()) as { approvals?: PendingToolApproval[] };
      if (!mountedRef.current) return;
      setApprovals(Array.isArray(data.approvals) ? data.approvals : []);
    } catch {
      // Transient polling errors are handled quietly until the next tick.
    }
  }, [active]);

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
        message: 'Could not reach your Mac to approve this action.',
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
        message: 'Could not reach your Mac to deny this action.',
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

  if (waiting.length === 0 && !feedback && !running) {
    return null;
  }

  return (
    <section
      data-testid="pending-approvals-banner"
      role="region"
      aria-label="Pending approvals"
      className={
        waiting.length > 0
          ? 'rounded-2xl border border-amber-400 dark:border-amber-500/80 bg-amber-50 dark:bg-slate-900 shadow-sm p-3 space-y-2'
          : ''
      }
    >
      {waiting.length > 0 && (
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-amber-950 dark:text-amber-200">
            {waiting.length === 1
              ? '1 action waiting for approval'
              : `${waiting.length} actions waiting for approval`}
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
            className="shrink-0 px-2 pointer-coarse:min-h-11 pointer-coarse:px-4 underline hover:no-underline cursor-pointer"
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
            className="shrink-0 underline hover:no-underline cursor-pointer"
          >
            Dismiss
          </button>
        </div>
      )}

      {waiting.length > 0 && (
        <ul className="space-y-2.5">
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
                    className="rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 px-3.5 py-2 pointer-coarse:min-h-11 text-xs font-semibold text-slate-800 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {busyState === 'deny' ? 'Denying...' : 'Deny'}
                  </button>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => void handleApprove(approval)}
                    className="rounded-lg bg-emerald-700 hover:bg-emerald-800 active:bg-emerald-900 px-3.5 py-2 pointer-coarse:min-h-11 text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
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
