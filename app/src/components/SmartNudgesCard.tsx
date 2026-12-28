import { useCallback, useEffect, useRef, useState } from 'react'
import { useInRouterContext, useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { Card } from './ui'
import { apiFetch, remoteCsrfHeaders } from '../lib/remoteCsrf'

function RouterRedirect({ to, onDone }: { to: string; onDone: () => void }) {
  const navigate = useNavigate()
  useEffect(() => {
    navigate(to)
    onDone()
  }, [navigate, onDone, to])
  return null
}

export interface SmartNudge {
  id: string
  title: string
  reason?: string
  action_label?: string
}

const MAX_VISIBLE_NUDGES = 3
const FEEDBACK_DURATION_MS = 4000

function normalizeNudges(payload: unknown): SmartNudge[] {
  const rawList = Array.isArray(payload)
    ? payload
    : payload && typeof payload === 'object' && Array.isArray((payload as { nudges?: unknown }).nudges)
      ? (payload as { nudges: unknown[] }).nudges
      : []

  const valid: SmartNudge[] = []
  for (const item of rawList) {
    if (!item || typeof item !== 'object') continue
    const candidate = item as Record<string, unknown>
    if (typeof candidate.id !== 'string' || typeof candidate.title !== 'string') continue
    const id = candidate.id.trim()
    const title = candidate.title.trim()
    if (!id || !title) continue
    valid.push({
      id,
      title,
      reason: typeof candidate.reason === 'string' ? candidate.reason.trim() : '',
      action_label: typeof candidate.action_label === 'string' ? candidate.action_label.trim() : undefined,
    })
    if (valid.length >= MAX_VISIBLE_NUDGES) break
  }
  return valid
}

export default function SmartNudgesCard() {
  const [nudges, setNudges] = useState<SmartNudge[]>([])
  const [collapsed, setCollapsed] = useState(false)
  const [feedback, setFeedback] = useState<string | null>(null)
  const [pendingRedirect, setPendingRedirect] = useState<string | null>(null)
  const inRouter = useInRouterContext()
  const clearPendingRedirect = useCallback(() => setPendingRedirect(null), [])
  const mountedRef = useRef(true)
  const feedbackTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    mountedRef.current = true
    let cancelled = false

    if (typeof fetch === 'function') {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
      Promise.resolve()
        .then(() => doFetch('/api/nudges', { credentials: 'same-origin' }))
        .then((res) => {
          if (!res || !res.ok) return null
          return res.json()
        })
        .then((payload) => {
          if (cancelled || !mountedRef.current || !payload) return
          const normalized = normalizeNudges(payload)
          if (normalized.length > 0) {
            setNudges(normalized)
          }
        })
        .catch(() => {
          // Fail silently when /api/nudges is unavailable or unmocked.
        })
    }

    return () => {
      cancelled = true
      mountedRef.current = false
      if (feedbackTimerRef.current) {
        clearTimeout(feedbackTimerRef.current)
        feedbackTimerRef.current = null
      }
    }
  }, [])

  const showFeedback = (message: string) => {
    if (feedbackTimerRef.current) {
      clearTimeout(feedbackTimerRef.current)
    }
    setFeedback(message)
    feedbackTimerRef.current = setTimeout(() => {
      if (mountedRef.current) {
        setFeedback(null)
      }
      feedbackTimerRef.current = null
    }, FEEDBACK_DURATION_MS)
  }

  const clearFeedback = () => {
    if (feedbackTimerRef.current) {
      clearTimeout(feedbackTimerRef.current)
      feedbackTimerRef.current = null
    }
    setFeedback(null)
  }

  const removeNudge = (id: string) => {
    setNudges((prev) => prev.filter((item) => item.id !== id))
  }

  const handleApply = (nudge: SmartNudge) => {
    removeNudge(nudge.id)
    showFeedback(`Applied: ${nudge.title}`)
    if (typeof fetch !== 'function') return
    const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
    Promise.resolve()
      .then(() =>
        doFetch(`/api/nudges/${encodeURIComponent(nudge.id)}/apply`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', ...remoteCsrfHeaders() },
          body: JSON.stringify({}),
        }),
      )
      .then((res) => (res && res.ok ? res.json().catch(() => null) : null))
      .then((body) => {
        if (!mountedRef.current || !body || typeof body !== 'object') return
        const record = body as { result?: unknown; message?: unknown; redirect_url?: unknown }
        const msg = typeof record.result === 'string' && record.result.trim().length > 0
          ? record.result
          : record.message
        if (typeof msg === 'string' && msg.trim().length > 0) {
          showFeedback(msg.trim())
        }
        if (typeof record.redirect_url === 'string' && record.redirect_url.startsWith('/')) {
          if (inRouter) {
            setPendingRedirect(record.redirect_url)
          } else if (typeof window !== 'undefined') {
            window.history.pushState({}, '', record.redirect_url)
            window.dispatchEvent(new PopStateEvent('popstate'))
          }
        }
      })
      .catch(() => {
        // Keep the calm confirmation even if response parsing fails.
      })
  }

  const handleSnooze = (nudge: SmartNudge) => {
    removeNudge(nudge.id)
    clearFeedback()
    if (typeof fetch !== 'function') return
    const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
    Promise.resolve()
      .then(() =>
        doFetch(`/api/nudges/${encodeURIComponent(nudge.id)}/snooze`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', ...remoteCsrfHeaders() },
          body: JSON.stringify({ hours: 24 }),
        }),
      )
      .catch(() => {
        // Ignore transient failures after optimistic removal.
      })
  }

  const handleDismiss = (nudge: SmartNudge) => {
    removeNudge(nudge.id)
    clearFeedback()
    if (typeof fetch !== 'function') return
    const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
    Promise.resolve()
      .then(() =>
        doFetch(`/api/nudges/${encodeURIComponent(nudge.id)}/dismiss`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json', ...remoteCsrfHeaders() },
          body: JSON.stringify({}),
        }),
      )
      .catch(() => {
        // Ignore transient failures after optimistic removal.
      })
  }

  const visibleNudges = nudges.slice(0, MAX_VISIBLE_NUDGES)

  if (visibleNudges.length === 0 && !feedback && !pendingRedirect) {
    return null
  }

  return (
    <div data-testid="smart-nudges-card" className="mb-6">
      {inRouter && pendingRedirect && (
        <RouterRedirect to={pendingRedirect} onDone={clearPendingRedirect} />
      )}
      <Card
        padding="sm"
        className="p-4 sm:p-5 bg-white/80 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800"
      >
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-7 h-7 rounded-full bg-indigo-500/15 flex items-center justify-center shrink-0">
              <Icon name="auto_awesome" size={16} className="text-indigo-600 dark:text-indigo-400" />
            </div>
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
              Smart suggestions
            </h2>
            {visibleNudges.length > 0 && (
              <span
                data-testid="smart-nudges-count"
                className="inline-flex items-center justify-center px-2 py-0.5 text-xs font-medium rounded-full bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border border-slate-200/80 dark:border-slate-700/80 shrink-0"
              >
                {visibleNudges.length}
              </span>
            )}
          </div>
          {visibleNudges.length > 0 && (
            <button
              type="button"
              data-testid="smart-nudges-toggle"
              aria-expanded={!collapsed}
              aria-label={collapsed ? 'Expand smart suggestions' : 'Collapse smart suggestions'}
              onClick={() => setCollapsed((prev) => !prev)}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors shrink-0"
            >
              <span>{collapsed ? 'Show' : 'Hide'}</span>
              <Icon name={collapsed ? 'expand_more' : 'expand_less'} size={16} />
            </button>
          )}
        </div>

        {feedback && (
          <div
            role="status"
            aria-live="polite"
            data-testid="smart-nudges-feedback"
            className="mt-3 flex items-center justify-between gap-2 rounded-lg bg-emerald-50 dark:bg-emerald-950/50 border border-emerald-200 dark:border-emerald-800/70 px-3 py-2 text-xs font-medium text-emerald-800 dark:text-emerald-200"
          >
            <div className="flex items-center gap-1.5 min-w-0">
              <Icon name="check_circle" size={15} className="text-emerald-600 dark:text-emerald-400 shrink-0" />
              <span className="truncate">{feedback}</span>
            </div>
            <button
              type="button"
              onClick={clearFeedback}
              aria-label="Dismiss confirmation"
              className="text-emerald-700 dark:text-emerald-300 hover:text-emerald-900 dark:hover:text-emerald-100 shrink-0"
            >
              <Icon name="close" size={14} />
            </button>
          </div>
        )}

        {!collapsed && visibleNudges.length > 0 && (
          <ul className="mt-3 space-y-2.5">
            {visibleNudges.map((nudge) => (
              <li
                key={nudge.id}
                data-testid={`smart-nudge-${nudge.id}`}
                className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg bg-slate-50/90 dark:bg-slate-800/60 border border-slate-200/80 dark:border-slate-700/80 px-3.5 py-3"
              >
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-slate-900 dark:text-slate-100 truncate">
                    {nudge.title}
                  </p>
                  {nudge.reason && (
                    <p
                      title={nudge.reason}
                      className="text-xs text-slate-600 dark:text-slate-300 truncate mt-0.5"
                    >
                      {nudge.reason}
                    </p>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <button
                    type="button"
                    data-testid={`smart-nudge-apply-${nudge.id}`}
                    onClick={() => handleApply(nudge)}
                    className="px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-700 text-white transition-colors"
                  >
                    {nudge.action_label || 'Apply'}
                  </button>
                  <button
                    type="button"
                    data-testid={`smart-nudge-snooze-${nudge.id}`}
                    onClick={() => handleSnooze(nudge)}
                    className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 border border-slate-300 dark:border-slate-600 transition-colors"
                  >
                    Snooze 24h
                  </button>
                  <button
                    type="button"
                    data-testid={`smart-nudge-dismiss-${nudge.id}`}
                    onClick={() => handleDismiss(nudge)}
                    className="px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-200/70 dark:hover:bg-slate-700/60 transition-colors"
                  >
                    Dismiss
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}
