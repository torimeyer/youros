import { useState, useEffect, useCallback, useRef } from 'react'
import { api } from '../lib/api'

export interface ReviewRequirementResult {
  id: string
  text: string
  result: 'met' | 'not_met' | 'cannot_tell'
  evidence: string
}

export interface ReviewFinding {
  blocking: boolean
  file: string
  line: number | null
  message: string
}

export interface ReviewRound {
  head_sha: string
  merge_base_sha: string
  builder_agent: string
  reviewer_runtime: 'codex' | 'claude' | 'gemini'
  requirements_hash: string
  requirements: ReviewRequirementResult[]
  findings: ReviewFinding[]
  outcome: 'approved' | 'changes_needed' | 'needs_you'
  reason: string | null
  created_at?: string
}

export interface ReviewOverride {
  head_sha: string
  reason: string
  actor: string
  created_at?: string
}

export interface ReviewRecord {
  id: string
  repo_path: string
  branch_name: string
  task_id: string | null
  spec_path: string | null
  state: 'reviewing' | 'revising' | 'approved' | 'needs_you' | 'merged'
  reason: string | null
  revisions_used: number
  max_revisions: number
  reviewer_runtime: 'codex' | 'claude' | 'gemini' | null
  builder_runtime: string | null
  same_provider: boolean
  rounds: ReviewRound[]
  override: ReviewOverride | null
  updated_at?: string
}

export interface ReviewGateProps {
  agentName?: string
  refreshKey?: number
  onReviewStateChange?: (record: ReviewRecord | null) => void
  onOverrideRecorded?: (record: ReviewRecord) => void
}

const VALID_REVIEW_STATES = new Set([
  'reviewing',
  'revising',
  'approved',
  'needs_you',
  'merged',
])

const POLL_INTERVAL_MS = 4000

export function normalizeReviewRecord(raw: unknown): ReviewRecord | null {
  if (!raw || typeof raw !== 'object') return null
  const candidate = raw as Partial<ReviewRecord>
  if (typeof candidate.state !== 'string' || !VALID_REVIEW_STATES.has(candidate.state)) {
    return null
  }
  const reviewer =
    candidate.reviewer_runtime === 'codex' ||
    candidate.reviewer_runtime === 'claude' ||
    candidate.reviewer_runtime === 'gemini'
      ? candidate.reviewer_runtime
      : null
  const override =
    candidate.override &&
    typeof candidate.override === 'object' &&
    typeof candidate.override.reason === 'string'
      ? {
          head_sha: typeof candidate.override.head_sha === 'string' ? candidate.override.head_sha : '',
          reason: candidate.override.reason,
          actor: typeof candidate.override.actor === 'string' ? candidate.override.actor : 'user',
          created_at: candidate.override.created_at,
        }
      : null

  return {
    id: typeof candidate.id === 'string' ? candidate.id : '',
    repo_path: typeof candidate.repo_path === 'string' ? candidate.repo_path : '',
    branch_name: typeof candidate.branch_name === 'string' ? candidate.branch_name : '',
    task_id: typeof candidate.task_id === 'string' ? candidate.task_id : null,
    spec_path: typeof candidate.spec_path === 'string' ? candidate.spec_path : null,
    state: candidate.state,
    reason: typeof candidate.reason === 'string' ? candidate.reason : null,
    revisions_used: typeof candidate.revisions_used === 'number' ? candidate.revisions_used : 0,
    max_revisions: typeof candidate.max_revisions === 'number' ? candidate.max_revisions : 2,
    reviewer_runtime: reviewer,
    builder_runtime: typeof candidate.builder_runtime === 'string' ? candidate.builder_runtime : null,
    same_provider: Boolean(candidate.same_provider),
    rounds: Array.isArray(candidate.rounds) ? candidate.rounds : [],
    override,
    updated_at: typeof candidate.updated_at === 'string' ? candidate.updated_at : undefined,
  }
}

export function formatReviewerName(runtime: string | null | undefined): string {
  if (!runtime) return 'reviewer'
  const lower = runtime.trim().toLowerCase()
  if (lower === 'codex') return 'Codex'
  if (lower === 'claude') return 'Claude'
  if (lower === 'gemini') return 'Gemini'
  return lower.charAt(0).toUpperCase() + lower.slice(1)
}

export function getReviewStatusLabel(record: ReviewRecord): string {
  switch (record.state) {
    case 'reviewing':
      return record.reviewer_runtime
        ? `Being reviewed by ${formatReviewerName(record.reviewer_runtime)}`
        : 'Being reviewed'
    case 'revising':
      return 'Changes needed. Sending back to builder'
    case 'approved':
      return 'Approved'
    case 'needs_you':
      return 'Needs you'
    case 'merged':
      return 'Merged'
    default:
      return record.state
  }
}

export function getReviewPillLabel(record: ReviewRecord): string {
  switch (record.state) {
    case 'reviewing':
      return record.reviewer_runtime
        ? `Being reviewed by ${formatReviewerName(record.reviewer_runtime)}`
        : 'Being reviewed'
    case 'revising':
      return 'Changes needed'
    case 'approved':
      return 'Approved'
    case 'needs_you':
      return 'Needs you'
    case 'merged':
      return 'Merged'
    default:
      return record.state
  }
}

export function getReviewBadgeStyle(state: ReviewRecord['state']): string {
  switch (state) {
    case 'reviewing':
      return 'bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-500/30'
    case 'revising':
      return 'bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30'
    case 'approved':
    case 'merged':
      return 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30'
    case 'needs_you':
      return 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30'
    default:
      return 'bg-slate-500/15 text-slate-700 dark:text-slate-300 border-slate-500/30'
  }
}

export function isReviewMergeBlocked(record: ReviewRecord | null): boolean {
  if (!record) return false
  return record.state !== 'approved' && record.state !== 'merged' && !record.override
}

function formatRequirementLabel(result: ReviewRequirementResult['result']): {
  label: string
  className: string
} {
  if (result === 'met') {
    return {
      label: 'Met',
      className: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30',
    }
  }
  if (result === 'not_met') {
    return {
      label: 'Not met',
      className: 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30',
    }
  }
  return {
    label: 'Could not tell',
    className: 'bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30',
  }
}

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err && typeof err === 'object' && 'message' in err) {
    const msg = (err as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) {
      return msg
    }
  }
  return fallback
}

export function ReviewGate({
  agentName,
  refreshKey = 0,
  onReviewStateChange,
  onOverrideRecorded,
}: ReviewGateProps) {
  const [record, setRecord] = useState<ReviewRecord | null>(null)
  const [busyAction, setBusyAction] = useState<'rerun' | 'override' | null>(null)
  const [showOverrideForm, setShowOverrideForm] = useState(false)
  const [overrideReason, setOverrideReason] = useState('')
  const [errorText, setErrorText] = useState<string | null>(null)

  const onReviewStateChangeRef = useRef(onReviewStateChange)
  onReviewStateChangeRef.current = onReviewStateChange
  const mountedRef = useRef(true)
  const rerunFollowupTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (rerunFollowupTimerRef.current !== null) {
        clearTimeout(rerunFollowupTimerRef.current)
        rerunFollowupTimerRef.current = null
      }
    }
  }, [])

  const applyRecord = useCallback((next: ReviewRecord | null) => {
    setRecord(next)
    onReviewStateChangeRef.current?.(next)
  }, [])

  const fetchReview = useCallback(async () => {
    if (!agentName) {
      applyRecord(null)
      return
    }
    try {
      const res = await api.get<unknown>(`/agents/${encodeURIComponent(agentName)}/review`)
      if (!mountedRef.current) return
      applyRecord(normalizeReviewRecord(res))
    } catch {
      if (!mountedRef.current) return
      applyRecord(null)
    }
  }, [agentName, applyRecord])

  useEffect(() => {
    setShowOverrideForm(false)
    setOverrideReason('')
    setErrorText(null)
    void fetchReview()
  }, [fetchReview, refreshKey])

  const shouldPoll = Boolean(
    agentName && record && (record.state === 'reviewing' || record.state === 'revising'),
  )

  useEffect(() => {
    if (!shouldPoll) return
    const timer = setInterval(() => {
      void fetchReview()
    }, POLL_INTERVAL_MS)
    return () => {
      clearInterval(timer)
    }
  }, [shouldPoll, fetchReview])

  if (!agentName || !record) {
    return null
  }

  const latestRound = record.rounds.length > 0 ? record.rounds[record.rounds.length - 1] : null
  const rawState = record.state as string
  const canRerun =
    rawState === 'needs_you' || rawState === 'changes_needed' || rawState === 'approved'
  const canOverride =
    record.state !== 'approved' && record.state !== 'merged' && !record.override

  const handleRerunReview = async () => {
    if (busyAction) return
    setBusyAction('rerun')
    setErrorText(null)
    try {
      const res = await api.post<unknown>(`/agents/${encodeURIComponent(agentName)}/review`, {})
      if (!mountedRef.current) return
      const normalized = normalizeReviewRecord(res)
      if (normalized) {
        applyRecord(normalized)
        if (normalized.state !== 'reviewing' && normalized.state !== 'revising') {
          if (rerunFollowupTimerRef.current !== null) {
            clearTimeout(rerunFollowupTimerRef.current)
          }
          rerunFollowupTimerRef.current = setTimeout(() => {
            rerunFollowupTimerRef.current = null
            void fetchReview()
          }, 500)
        }
      } else {
        await fetchReview()
      }
    } catch (err) {
      if (!mountedRef.current) return
      setErrorText(extractErrorMessage(err, 'Could not start review again.'))
    } finally {
      if (mountedRef.current) {
        setBusyAction(null)
      }
    }
  }

  const handleOverrideSubmit = async () => {
    const trimmed = overrideReason.trim()
    if (!trimmed || busyAction) return
    setBusyAction('override')
    setErrorText(null)
    try {
      const res = await api.post<unknown>(
        `/agents/${encodeURIComponent(agentName)}/review/override`,
        { reason: trimmed },
      )
      if (!mountedRef.current) return
      const normalized = normalizeReviewRecord(res)
      if (normalized) {
        applyRecord(normalized)
        onOverrideRecorded?.(normalized)
      } else {
        await fetchReview()
      }
      setShowOverrideForm(false)
      setOverrideReason('')
    } catch (err) {
      if (!mountedRef.current) return
      setErrorText(extractErrorMessage(err, 'Could not record override.'))
    } finally {
      if (mountedRef.current) {
        setBusyAction(null)
      }
    }
  }

  return (
    <div
      data-testid="review-gate"
      className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-950/50 p-3 text-xs text-slate-700 dark:text-slate-300 space-y-2.5"
      onClick={(e) => e.stopPropagation()}
    >
      {/* Status header */}
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold uppercase tracking-wide text-slate-600 dark:text-slate-400">
          Independent Review
        </span>
        <span
          data-testid="review-gate-status"
          className={`inline-flex items-center px-2 py-0.5 rounded-full font-semibold border ${getReviewBadgeStyle(record.state)}`}
        >
          {getReviewStatusLabel(record)}
        </span>
        {record.same_provider && (
          <span
            data-testid="review-gate-same-provider"
            className="inline-flex items-center px-2 py-0.5 rounded-full font-medium bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border border-slate-300 dark:border-slate-700"
          >
            Same AI, fresh session
          </span>
        )}
      </div>

      {/* Plain-language reason when review needs user input */}
      {record.state === 'needs_you' && record.reason && (
        <p
          data-testid="review-gate-reason"
          className="text-rose-700 dark:text-rose-300"
        >
          {record.reason}
        </p>
      )}

      {/* Recorded override banner */}
      {record.override && (
        <div
          data-testid="review-gate-override"
          className="rounded-md border border-amber-500/35 bg-amber-500/10 px-2.5 py-2 space-y-0.5 text-amber-900 dark:text-amber-200"
        >
          <p className="font-semibold">Override recorded</p>
          <p>{record.override.reason}</p>
          <p className="text-[11px] opacity-80">Recorded by {record.override.actor}</p>
        </div>
      )}

      {/* Latest round requirements */}
      {latestRound && latestRound.requirements.length > 0 && (
        <div className="space-y-1">
          <p className="font-semibold text-slate-600 dark:text-slate-400">Requirements</p>
          <ul data-testid="review-gate-requirements" className="space-y-1.5">
            {latestRound.requirements.map((req) => {
              const badge = formatRequirementLabel(req.result)
              return (
                <li
                  key={req.id}
                  className="flex flex-wrap items-start gap-2 rounded border border-slate-200/80 dark:border-slate-800 bg-white/70 dark:bg-slate-900/50 px-2 py-1.5"
                >
                  <span
                    className={`inline-flex items-center px-1.5 py-0.5 rounded-full font-medium border shrink-0 ${badge.className}`}
                  >
                    {badge.label}
                  </span>
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <p className="text-slate-800 dark:text-slate-200">{req.text}</p>
                    {req.evidence && (
                      <p className="font-mono text-[11px] text-slate-500 dark:text-slate-400 break-all">
                        {req.evidence}
                      </p>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        </div>
      )}

      {/* Latest round findings */}
      {latestRound && latestRound.findings.length > 0 && (
        <div className="space-y-1">
          <p className="font-semibold text-slate-600 dark:text-slate-400">Findings</p>
          <ul data-testid="review-gate-findings" className="space-y-1.5">
            {latestRound.findings.map((finding, idx) => {
              const location = finding.line != null ? `${finding.file}:${finding.line}` : finding.file
              return (
                <li
                  key={`${finding.file}-${finding.line ?? 'none'}-${idx}`}
                  className="flex flex-wrap items-start gap-2 rounded border border-slate-200/80 dark:border-slate-800 bg-white/70 dark:bg-slate-900/50 px-2 py-1.5"
                >
                  <span
                    className={`inline-flex items-center px-1.5 py-0.5 rounded-full font-medium border shrink-0 ${
                      finding.blocking
                        ? 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30'
                        : 'bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border-slate-300 dark:border-slate-700'
                    }`}
                  >
                    {finding.blocking ? 'Blocking' : 'Note'}
                  </span>
                  <div className="min-w-0 flex-1 space-y-0.5">
                    {location && (
                      <p className="font-mono text-[11px] text-slate-600 dark:text-slate-400 break-all">
                        {location}
                      </p>
                    )}
                    <p className="text-slate-800 dark:text-slate-200">{finding.message}</p>
                  </div>
                </li>
              )
            })}
          </ul>
        </div>
      )}

      {/* Review actions */}
      {(canRerun || canOverride) && (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          {canRerun && (
            <button
              type="button"
              data-testid="review-gate-rerun-btn"
              disabled={busyAction !== null}
              onClick={handleRerunReview}
              className="px-2.5 py-1 rounded-md font-medium border border-blue-500/40 bg-blue-500/15 hover:bg-blue-500/25 text-blue-800 dark:text-blue-300 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              {busyAction === 'rerun' ? 'Starting review...' : 'Run review again'}
            </button>
          )}
          {canOverride && !showOverrideForm && (
            <button
              type="button"
              data-testid="review-gate-merge-anyway-btn"
              disabled={busyAction !== null}
              onClick={() => {
                setShowOverrideForm(true)
                setErrorText(null)
              }}
              className="px-2.5 py-1 rounded-md font-medium border border-amber-500/40 bg-amber-500/15 hover:bg-amber-500/25 text-amber-800 dark:text-amber-300 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              Merge anyway
            </button>
          )}
        </div>
      )}

      {/* Inline override reason form */}
      {canOverride && showOverrideForm && (
        <div
          data-testid="review-gate-override-form"
          className="rounded-md border border-amber-500/35 bg-white dark:bg-slate-900 p-2.5 space-y-2"
        >
          <label
            htmlFor={`review-override-${agentName}`}
            className="block font-medium text-slate-800 dark:text-slate-200"
          >
            Why are you merging without review approval?
          </label>
          <textarea
            id={`review-override-${agentName}`}
            data-testid="review-gate-override-reason"
            value={overrideReason}
            onChange={(e) => setOverrideReason(e.target.value)}
            rows={2}
            placeholder="Explain why this change is safe to merge now"
            className="w-full rounded-md bg-slate-50 dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-2.5 py-1.5 text-base text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500"
          />
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid="review-gate-override-submit"
              disabled={busyAction !== null || !overrideReason.trim()}
              onClick={handleOverrideSubmit}
              className="px-2.5 py-1 rounded-md font-medium bg-amber-600 hover:bg-amber-500 !text-white disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              {busyAction === 'override' ? 'Saving...' : 'Record override'}
            </button>
            <button
              type="button"
              data-testid="review-gate-override-cancel"
              disabled={busyAction !== null}
              onClick={() => {
                setShowOverrideForm(false)
                setOverrideReason('')
                setErrorText(null)
              }}
              className="px-2.5 py-1 rounded-md font-medium border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {errorText && (
        <p data-testid="review-gate-error" role="alert" className="text-rose-600 dark:text-rose-400">
          {errorText}
        </p>
      )}
    </div>
  )
}

export default ReviewGate
