import { useState, useEffect, useCallback, useRef } from 'react'
import { api, apiFetch } from '../lib/api'
import InlineDiff from './InlineDiff'

export interface ReviewHumanConfirmation {
  confirmed_by: string
  confirmed_at: string
  note: string
  head_sha: string
}

export interface ReviewRequirementResult {
  id: string
  text: string
  result: 'met' | 'not_met' | 'cannot_tell'
  evidence: string
  human_confirmation?: ReviewHumanConfirmation | null
}

export interface ReviewFinding {
  blocking: boolean
  file: string
  line: number | null
  message: string
}

export interface ReviewPreviewImage {
  filename: string
  viewport: string
  url?: string
  commit_sha: string
  captured_at?: string
  verified_commit?: boolean
  data_url?: string
}

export interface ReviewDiffHunk {
  header: string
  old_start: number
  new_start: number
  diff: string
}

export interface ReviewDiffFile {
  path: string
  hunks: ReviewDiffHunk[]
  truncated?: boolean
}

export interface ReviewDiffResponse {
  head_sha: string
  merge_base_sha: string
  blocked_secret_files?: string[]
  files: ReviewDiffFile[]
  truncated?: boolean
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
  previews?: ReviewPreviewImage[]
  preview_status?: string | null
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

function extractFileLocation(evidence: string): { file: string; line: number | null } | null {
  const trimmed = evidence.trim()
  if (!trimmed) return null
  const match = /([A-Za-z0-9_./-]+\.[A-Za-z0-9_-]+)(?::(\d+))?/.exec(trimmed)
  if (!match) return null
  const file = match[1]
  if (file.startsWith('http') || file.includes('://')) return null
  const line = match[2] ? Number.parseInt(match[2], 10) : null
  return { file, line: Number.isFinite(line) ? line : null }
}

interface DiffCacheEntry {
  loading: boolean
  data?: ReviewDiffResponse
  error?: string
}

export function ReviewGate({
  agentName,
  refreshKey = 0,
  onReviewStateChange,
  onOverrideRecorded,
}: ReviewGateProps) {
  const [record, setRecord] = useState<ReviewRecord | null>(null)
  const [busyAction, setBusyAction] = useState<'rerun' | 'override' | 'confirm' | null>(null)
  const [showOverrideForm, setShowOverrideForm] = useState(false)
  const [overrideReason, setOverrideReason] = useState('')
  const [errorText, setErrorText] = useState<string | null>(null)

  // Inline diff state
  const [expandedDiffKeys, setExpandedDiffKeys] = useState<Record<string, boolean>>({})
  const [diffCache, setDiffCache] = useState<Record<string, DiffCacheEntry>>({})
  const [allFilesOpen, setAllFilesOpen] = useState(false)
  const [allFilesState, setAllFilesState] = useState<DiffCacheEntry | null>(null)
  const [expandedAllFilePaths, setExpandedAllFilePaths] = useState<Record<string, boolean>>({})

  // Per-requirement confirmation state
  const [activeConfirmReqId, setActiveConfirmReqId] = useState<string | null>(null)
  const [confirmNote, setConfirmNote] = useState('')

  // Preview screenshot blob URLs (revoked on unmount or change)
  const [previewBlobUrls, setPreviewBlobUrls] = useState<Record<string, string>>({})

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
    setActiveConfirmReqId(null)
    setConfirmNote('')
    setExpandedDiffKeys({})
    setDiffCache({})
    setAllFilesOpen(false)
    setAllFilesState(null)
    setExpandedAllFilePaths({})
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

  const latestRound = record && record.rounds.length > 0 ? record.rounds[record.rounds.length - 1] : null
  const previews = latestRound?.previews ?? []
  const previewFetchKey = previews
    .filter((p) => !p.data_url)
    .map((p) => `${p.commit_sha.slice(0, 12)}/${p.filename}`)
    .join('|')

  useEffect(() => {
    if (!agentName || !previewFetchKey) {
      setPreviewBlobUrls({})
      return
    }
    const itemsToFetch = previews.filter((p) => !p.data_url)
    if (itemsToFetch.length === 0) {
      setPreviewBlobUrls({})
      return
    }

    let cancelled = false
    const createdUrls: string[] = []

    const loadPreviews = async () => {
      const nextMap: Record<string, string> = {}
      await Promise.all(
        itemsToFetch.map(async (p) => {
          const shaPrefix = p.commit_sha.slice(0, 12)
          const key = `${shaPrefix}/${p.filename}`
          try {
            const res = await apiFetch(
              `/api/agents/${encodeURIComponent(agentName)}/review/screenshots/${encodeURIComponent(shaPrefix)}/${encodeURIComponent(p.filename)}`,
            )
            if (!res.ok) return
            const blob = await res.blob()
            const objUrl = URL.createObjectURL(blob)
            if (cancelled) {
              URL.revokeObjectURL(objUrl)
              return
            }
            createdUrls.push(objUrl)
            nextMap[key] = objUrl
          } catch {
            // Skip unavailable preview silently
          }
        }),
      )
      if (!cancelled && mountedRef.current) {
        setPreviewBlobUrls(nextMap)
      }
    }

    void loadPreviews()

    return () => {
      cancelled = true
      for (const url of createdUrls) {
        URL.revokeObjectURL(url)
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentName, previewFetchKey])

  if (!agentName || !record) {
    return null
  }

  const rawState = record.state as string
  const canRerun =
    rawState === 'needs_you' || rawState === 'changes_needed' || rawState === 'approved'
  const canOverride =
    record.state !== 'approved' && record.state !== 'merged' && !record.override
  const hasNotMet = Boolean(latestRound?.requirements.some((r) => r.result === 'not_met'))
  const hasBlockingFinding = Boolean(latestRound?.findings.some((f) => f.blocking))
  const canConfirmCannotTell =
    record.state === 'needs_you' && Boolean(latestRound) && !hasNotMet && !hasBlockingFinding

  const fetchLocationDiff = async (cacheKey: string, file: string, line: number | null) => {
    if (diffCache[cacheKey]?.loading || diffCache[cacheKey]?.data) return
    setDiffCache((prev) => ({ ...prev, [cacheKey]: { loading: true } }))
    try {
      const query = new URLSearchParams({ file })
      if (line != null) query.set('line', String(line))
      const data = await api.get<ReviewDiffResponse>(
        `/agents/${encodeURIComponent(agentName)}/review/diff?${query.toString()}`,
      )
      if (!mountedRef.current) return
      setDiffCache((prev) => ({ ...prev, [cacheKey]: { loading: false, data } }))
    } catch (err) {
      if (!mountedRef.current) return
      setDiffCache((prev) => ({
        ...prev,
        [cacheKey]: { loading: false, error: extractErrorMessage(err, 'Could not load diff.') },
      }))
    }
  }

  const handleToggleLocationDiff = (
    toggleKey: string,
    file: string,
    line: number | null,
  ) => {
    const nextOpen = !expandedDiffKeys[toggleKey]
    setExpandedDiffKeys((prev) => ({ ...prev, [toggleKey]: nextOpen }))
    if (nextOpen) {
      const cacheKey = `${latestRound?.head_sha ?? ''}|${file}|${line ?? ''}`
      void fetchLocationDiff(cacheKey, file, line)
    }
  }

  const handleToggleAllFiles = async () => {
    const nextOpen = !allFilesOpen
    setAllFilesOpen(nextOpen)
    if (!nextOpen) return
    if (allFilesState?.loading || allFilesState?.data) return
    setAllFilesState({ loading: true })
    try {
      const data = await api.get<ReviewDiffResponse>(
        `/agents/${encodeURIComponent(agentName)}/review/diff`,
      )
      if (!mountedRef.current) return
      setAllFilesState({ loading: false, data })
    } catch (err) {
      if (!mountedRef.current) return
      setAllFilesState({
        loading: false,
        error: extractErrorMessage(err, 'Could not load changed files.'),
      })
    }
  }

  const handleConfirmRequirementSubmit = async (req: ReviewRequirementResult) => {
    if (!latestRound) return
    const trimmed = confirmNote.trim()
    if (!trimmed || busyAction) return
    setBusyAction('confirm')
    setErrorText(null)
    try {
      const res = await api.post<unknown>(
        `/agents/${encodeURIComponent(agentName)}/review/confirm-requirement`,
        {
          requirement_id: req.id,
          note: trimmed,
          head_sha: latestRound.head_sha,
          requirements_hash: latestRound.requirements_hash,
          round_index: record.rounds.length - 1,
          confirm: true,
        },
        {
          headers: { 'X-YourOS-Confirm': '1' },
        },
      )
      if (!mountedRef.current) return
      const normalized = normalizeReviewRecord(res)
      if (normalized) {
        applyRecord(normalized)
      } else {
        await fetchReview()
      }
      setActiveConfirmReqId(null)
      setConfirmNote('')
    } catch (err) {
      if (!mountedRef.current) return
      setErrorText(extractErrorMessage(err, 'Could not confirm this requirement.'))
    } finally {
      if (mountedRef.current) {
        setBusyAction(null)
      }
    }
  }

  const renderInlineDiffEntry = (cacheKey: string, targetFile: string) => {
    const entry = diffCache[cacheKey]
    return (
      <div
        data-testid="review-gate-inline-diff"
        className="mt-2 rounded-md border border-slate-200 dark:border-slate-700 overflow-hidden bg-white dark:bg-slate-900"
      >
        {!entry || entry.loading ? (
          <p className="px-3 py-2 text-[11px] text-slate-500">Loading diff...</p>
        ) : entry.error ? (
          <p className="px-3 py-2 text-[11px] text-rose-600 dark:text-rose-400">{entry.error}</p>
        ) : entry.data?.blocked_secret_files && entry.data.blocked_secret_files.length > 0 ? (
          <p
            data-testid="review-gate-diff-secret-warning"
            className="px-3 py-2 text-[11px] text-amber-800 dark:text-amber-300 bg-amber-50 dark:bg-amber-950/30"
          >
            Diff viewing was paused because a possible secret was found in:{' '}
            {entry.data.blocked_secret_files.join(', ')}.
          </p>
        ) : (() => {
            const matchedFile =
              entry.data?.files.find((f) => f.path === targetFile) ?? entry.data?.files[0]
            if (!matchedFile || matchedFile.hunks.length === 0) {
              return (
                <p className="px-3 py-2 text-[11px] text-slate-500">
                  No diff lines found for this file in the reviewed commit.
                </p>
              )
            }
            return (
              <div className="divide-y divide-slate-200 dark:divide-slate-800">
                {matchedFile.hunks.map((hunk, hIdx) => (
                  <InlineDiff key={`${matchedFile.path}-${hIdx}`} diff={hunk.diff} />
                ))}
                {(matchedFile.truncated || entry.data?.truncated) && (
                  <p className="px-3 py-1.5 text-[11px] text-slate-500">
                    Diff output was shortened to keep this card readable.
                  </p>
                )}
              </div>
            )
          })()}
      </div>
    )
  }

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
              const evidenceLoc = req.evidence ? extractFileLocation(req.evidence) : null
              const toggleKey = `req:${req.id}`
              const diffOpen = Boolean(expandedDiffKeys[toggleKey])
              const cacheKey = evidenceLoc
                ? `${latestRound.head_sha}|${evidenceLoc.file}|${evidenceLoc.line ?? ''}`
                : ''
              const showConfirmBtn =
                canConfirmCannotTell &&
                req.result === 'cannot_tell' &&
                !req.human_confirmation &&
                activeConfirmReqId !== req.id
              return (
                <li
                  key={req.id}
                  className="rounded border border-slate-200/80 dark:border-slate-800 bg-white/70 dark:bg-slate-900/50 px-2 py-1.5 space-y-1.5"
                >
                  <div className="flex flex-wrap items-start gap-2">
                    <span
                      className={`inline-flex items-center px-1.5 py-0.5 rounded-full font-medium border shrink-0 ${badge.className}`}
                    >
                      {badge.label}
                    </span>
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <p className="text-slate-800 dark:text-slate-200">{req.text}</p>
                      {req.evidence &&
                        (evidenceLoc ? (
                          <button
                            type="button"
                            data-testid={`review-gate-diff-toggle-req-${req.id}`}
                            aria-expanded={diffOpen}
                            onClick={() =>
                              handleToggleLocationDiff(toggleKey, evidenceLoc.file, evidenceLoc.line)
                            }
                            className="inline-flex items-center gap-1 min-h-[32px] py-0.5 font-mono text-[11px] text-blue-700 dark:text-blue-400 hover:underline break-all text-left"
                          >
                            <span>{req.evidence}</span>
                          </button>
                        ) : (
                          <p className="font-mono text-[11px] text-slate-500 dark:text-slate-400 break-all">
                            {req.evidence}
                          </p>
                        ))}
                      {req.human_confirmation && (
                        <div
                          data-testid={`review-gate-confirmed-req-${req.id}`}
                          className="mt-1 flex flex-wrap items-center gap-1.5"
                        >
                          <span className="inline-flex items-center px-1.5 py-0.5 rounded-full font-medium border bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30">
                            Confirmed by you
                          </span>
                          <span className="text-[11px] text-slate-600 dark:text-slate-300">
                            {req.human_confirmation.note}
                          </span>
                        </div>
                      )}
                    </div>
                    {showConfirmBtn && (
                      <button
                        type="button"
                        data-testid={`review-gate-confirm-req-${req.id}`}
                        disabled={busyAction !== null}
                        onClick={() => {
                          setActiveConfirmReqId(req.id)
                          setConfirmNote('')
                          setErrorText(null)
                        }}
                        className="px-2 py-1 rounded-md font-medium border border-emerald-500/40 bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-800 dark:text-emerald-300 disabled:opacity-40 transition-colors shrink-0"
                      >
                        Confirm check
                      </button>
                    )}
                  </div>

                  {activeConfirmReqId === req.id && canConfirmCannotTell && !req.human_confirmation && (
                    <div
                      data-testid={`review-gate-confirm-form-${req.id}`}
                      className="rounded-md border border-emerald-500/35 bg-white dark:bg-slate-900 p-2 space-y-2"
                    >
                      <label
                        htmlFor={`review-confirm-note-${agentName}-${req.id}`}
                        className="block font-medium text-slate-800 dark:text-slate-200"
                      >
                        How did you verify this requirement?
                      </label>
                      <input
                        id={`review-confirm-note-${agentName}-${req.id}`}
                        type="text"
                        data-testid={`review-gate-confirm-note-${req.id}`}
                        value={confirmNote}
                        onChange={(e) => setConfirmNote(e.target.value)}
                        placeholder="e.g. Checked desktop and mobile preview screenshots"
                        className="w-full rounded-md bg-slate-50 dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-2.5 py-1.5 text-base text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500"
                      />
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          data-testid={`review-gate-confirm-submit-${req.id}`}
                          disabled={busyAction !== null || !confirmNote.trim()}
                          onClick={() => void handleConfirmRequirementSubmit(req)}
                          className="px-2.5 py-1 rounded-md font-medium bg-emerald-600 hover:bg-emerald-500 !text-white disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                        >
                          {busyAction === 'confirm' ? 'Saving...' : 'Save confirmation'}
                        </button>
                        <button
                          type="button"
                          data-testid={`review-gate-confirm-cancel-${req.id}`}
                          disabled={busyAction !== null}
                          onClick={() => {
                            setActiveConfirmReqId(null)
                            setConfirmNote('')
                          }}
                          className="px-2.5 py-1 rounded-md font-medium border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  )}

                  {diffOpen && evidenceLoc && renderInlineDiffEntry(cacheKey, evidenceLoc.file)}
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
              const toggleKey = `finding:${idx}`
              const diffOpen = Boolean(expandedDiffKeys[toggleKey])
              const cacheKey = finding.file
                ? `${latestRound.head_sha}|${finding.file}|${finding.line ?? ''}`
                : ''
              return (
                <li
                  key={`${finding.file}-${finding.line ?? 'none'}-${idx}`}
                  className="rounded border border-slate-200/80 dark:border-slate-800 bg-white/70 dark:bg-slate-900/50 px-2 py-1.5 space-y-1.5"
                >
                  <div className="flex flex-wrap items-start gap-2">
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
                        <button
                          type="button"
                          data-testid={`review-gate-diff-toggle-finding-${idx}`}
                          aria-expanded={diffOpen}
                          onClick={() =>
                            handleToggleLocationDiff(toggleKey, finding.file, finding.line)
                          }
                          className="inline-flex items-center gap-1 min-h-[32px] py-0.5 font-mono text-[11px] text-blue-700 dark:text-blue-400 hover:underline break-all text-left"
                        >
                          <span>{location}</span>
                        </button>
                      )}
                      <p className="text-slate-800 dark:text-slate-200">{finding.message}</p>
                    </div>
                  </div>
                  {diffOpen && finding.file && renderInlineDiffEntry(cacheKey, finding.file)}
                </li>
              )
            })}
          </ul>
        </div>
      )}

      {/* Optional local preview screenshots */}
      {previews.length > 0 && (
        <div data-testid="review-gate-previews" className="space-y-1.5">
          <p className="font-semibold text-slate-600 dark:text-slate-400">Local preview screenshots</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {previews.map((p) => {
              const shaPrefix = p.commit_sha.slice(0, 12)
              const key = `${shaPrefix}/${p.filename}`
              const src = p.data_url || previewBlobUrls[key] || ''
              const provenance = p.verified_commit ? 'Reviewed commit' : 'Local preview server'
              return (
                <figure
                  key={key}
                  className="rounded-md border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-2 space-y-1.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1 text-[11px]">
                    <span className="font-medium text-slate-800 dark:text-slate-200">{p.viewport}</span>
                    <span
                      className={`inline-flex items-center px-1.5 py-0.5 rounded-full border ${
                        p.verified_commit
                          ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30'
                          : 'bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border-slate-300 dark:border-slate-700'
                      }`}
                    >
                      {provenance}
                    </span>
                  </div>
                  {src ? (
                    <img
                      src={src}
                      alt={`${p.viewport} preview screenshot`}
                      className="w-full h-auto max-h-48 object-contain rounded border border-slate-200 dark:border-slate-800 bg-slate-100 dark:bg-slate-950"
                    />
                  ) : (
                    <div className="h-24 rounded border border-dashed border-slate-300 dark:border-slate-700 flex items-center justify-center text-[11px] text-slate-500">
                      Loading preview...
                    </div>
                  )}
                </figure>
              )
            })}
          </div>
        </div>
      )}

      {/* Browse all changed files */}
      {latestRound && (
        <div className="space-y-1.5">
          <button
            type="button"
            data-testid="review-gate-all-files-btn"
            aria-expanded={allFilesOpen}
            onClick={() => void handleToggleAllFiles()}
            className="px-2.5 py-1 rounded-md font-medium border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:border-blue-500 text-slate-700 dark:text-slate-200 transition-colors"
          >
            {allFilesOpen ? 'Hide changed files' : 'Browse all changed files'}
          </button>

          {allFilesOpen && (
            <div
              data-testid="review-gate-all-files"
              className="rounded-md border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-2 space-y-1.5"
            >
              {allFilesState?.loading ? (
                <p className="text-[11px] text-slate-500">Loading changed files...</p>
              ) : allFilesState?.error ? (
                <p className="text-[11px] text-rose-600 dark:text-rose-400">{allFilesState.error}</p>
              ) : (
                <>
                  {allFilesState?.data?.blocked_secret_files &&
                    allFilesState.data.blocked_secret_files.length > 0 && (
                      <p
                        data-testid="review-gate-diff-secret-warning"
                        className="rounded border border-amber-500/40 bg-amber-50 dark:bg-amber-950/30 px-2.5 py-1.5 text-[11px] text-amber-800 dark:text-amber-300"
                      >
                        Diff viewing was paused because a possible secret was found in:{' '}
                        {allFilesState.data.blocked_secret_files.join(', ')}.
                      </p>
                    )}
                  {allFilesState?.data?.files && allFilesState.data.files.length > 0 ? (
                    <ul className="space-y-1.5">
                      {allFilesState.data.files.map((fileEntry) => {
                        const fileExpanded = Boolean(expandedAllFilePaths[fileEntry.path])
                        return (
                          <li
                            key={fileEntry.path}
                            className="rounded border border-slate-200 dark:border-slate-800 overflow-hidden"
                          >
                            <button
                              type="button"
                              aria-expanded={fileExpanded}
                              onClick={() =>
                                setExpandedAllFilePaths((prev) => ({
                                  ...prev,
                                  [fileEntry.path]: !prev[fileEntry.path],
                                }))
                              }
                              className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 text-left font-mono text-[11px] text-slate-800 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70"
                            >
                              <span className="break-all">{fileEntry.path}</span>
                              <span className="shrink-0 text-slate-500">
                                {fileExpanded ? 'Hide' : `${fileEntry.hunks.length} hunk${fileEntry.hunks.length === 1 ? '' : 's'}`}
                              </span>
                            </button>
                            {fileExpanded && (
                              <div
                                data-testid="review-gate-inline-diff"
                                className="border-t border-slate-200 dark:border-slate-800 divide-y divide-slate-200 dark:divide-slate-800"
                              >
                                {fileEntry.hunks.map((hunk, hIdx) => (
                                  <InlineDiff key={`${fileEntry.path}-${hIdx}`} diff={hunk.diff} />
                                ))}
                              </div>
                            )}
                          </li>
                        )
                      })}
                    </ul>
                  ) : (
                    <p className="text-[11px] text-slate-500">No changed files available for this commit.</p>
                  )}
                </>
              )}
            </div>
          )}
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
