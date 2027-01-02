import { useState, useEffect, useRef, useCallback } from 'react'
import { Link, useLocation } from 'react-router-dom'
import Icon from './Icon'
import FocusDigestModal from './FocusDigestModal'
import type { FocusDigestData } from './FocusDigestModal'
import { MobileProjectPill } from './MobileProjectPill'
import QuickCaptureModal from './QuickCaptureModal'
import UpdateAvailableButton from './UpdateAvailableButton'
import WhatsNew, { computeUnseenCount } from './WhatsNew'
import { ACTIVITY_NAV_ITEM, ARCADE_NAV_ITEM } from './Sidebar'
import { api } from '../lib/api'
import { apiFetch } from '../lib/remoteCsrf'
import { useAppStore } from '../stores/app'
import { useNotificationStore } from '../stores/notifications'
import { useNotificationsStore } from '../stores/notificationsStore'
import { isMacOs, modKeyPrefix } from '../lib/platform'
import { useDemoMode } from '../lib/demoMode'
import { isNativeIos } from '../lib/serverOrigin'

const modKey = modKeyPrefix()

const FOCUS_PRESETS = [15, 30, 60, 90] as const
const PROJECT_SCOPED_ROUTES = ['/specs', '/tasks', '/agents']

const URGENT_NOTIFICATION_TYPES = new Set<string>([
  'approval_needed',
  'approval_required',
  'agent_failed',
  'agent_needs_input',
  'error',
])

interface FocusStatus {
  active: boolean
  started_at?: string | null
  ends_at?: string | null
  duration_minutes?: number
  remaining_seconds?: number
  suppressed_count?: number
  pending_digest?: boolean
}

function formatCountdown(totalSeconds: number): string {
  const clamped = Math.max(0, Math.floor(totalSeconds))
  const mins = Math.floor(clamped / 60)
  const secs = clamped % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

function formatCompactMinutes(totalSeconds: number): string {
  const mins = Math.max(1, Math.ceil(Math.max(0, totalSeconds) / 60))
  return `${mins}m`
}

function computeRemainingSeconds(status: FocusStatus): number {
  if (
    typeof status.remaining_seconds === 'number' &&
    Number.isFinite(status.remaining_seconds)
  ) {
    return Math.max(0, Math.ceil(status.remaining_seconds))
  }
  if (status.ends_at) {
    const endMs = Date.parse(status.ends_at)
    if (!Number.isNaN(endMs)) {
      return Math.max(0, Math.ceil((endMs - Date.now()) / 1000))
    }
  }
  if (
    typeof status.duration_minutes === 'number' &&
    Number.isFinite(status.duration_minutes)
  ) {
    return Math.max(0, Math.round(status.duration_minutes * 60))
  }
  return 0
}

function extractDigestFromResponse(payload: unknown): FocusDigestData | null {
  if (!payload || typeof payload !== 'object') return null
  const record = payload as Record<string, unknown>
  if (record.digest && typeof record.digest === 'object') {
    return record.digest as FocusDigestData
  }
  if (
    'suppressed_items' in record ||
    'completed_agents' in record ||
    'completed_tasks' in record ||
    'activity' in record ||
    'summary' in record
  ) {
    return record as FocusDigestData
  }
  return null
}

// Persistent notifications whose type should pop a toast as soon as the
// TopBar poll discovers them. Anything outside this set still lands in
// the bell drawer but does not interrupt the user. Kept broad enough to
// cover the common demo flows (roadmap generation, agent finished,
// sync-status, task overdue, spec/feature completion) without toasting
// chatter. spec_complete is included because a Build-it landing is one
// of the loudest wins in the app and the user must never miss it: without
// this row, the backend wrote "Your feature is live" to the drawer but
// no toast popped, making the landing feel silent.
const TOAST_WORTHY_PERSISTENT_TYPES = new Set<string>([
  'roadmap_ready',
  'agent',
  'sync',
  'task_overdue',
  'upgrade',
  'spec_complete',
])

export default function TopBar() {
  const location = useLocation()
  const toggleChat = useAppStore((s) => s.toggleChat)
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen)
  const displayOsName = useAppStore((s) => s.displayOsName())
  const chatOpen = useAppStore((s) => s.chatOpen)
  const chatWidth = useAppStore((s) => s.chatWidth)
  const sidebarWidth = useAppStore((s) => s.sidebarWidth)
  const sidebarPosition = useAppStore((s) => s.sidebarPosition)
  const isResizing = useAppStore((s) => s.isResizing)
  const isSidebarResizing = useAppStore((s) => s.isSidebarResizing)
  const tourComplete = useAppStore((s) => s.tourComplete)
  const setShowTour = useAppStore((s) => s.setShowTour)
  const features = useAppStore((s) => s.features)
  const whatsNewLastSeen = useAppStore((s) => s.whatsNewLastSeen)
  const demoMode = useDemoMode()
  const [isDesktop, setIsDesktop] = useState(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1024 : true
  )
  const showMobileProjectPill =
    !isDesktop && PROJECT_SCOPED_ROUTES.some((route) => location.pathname.startsWith(route))
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    const mql = window.matchMedia('(min-width: 1024px)')
    if (!mql || typeof mql.addEventListener !== 'function') return
    const handler = (e: MediaQueryListEvent) => setIsDesktop(e.matches)
    mql.addEventListener('change', handler)
    return () => mql.removeEventListener('change', handler)
  }, [])
  const [isOffline, setIsOffline] = useState(!navigator.onLine)
  const [focusActive, setFocusActive] = useState(false)
  const [secondsLeft, setSecondsLeft] = useState(0)
  const [suppressedCount, setSuppressedCount] = useState(0)
  const [focusPopoverOpen, setFocusPopoverOpen] = useState(false)
  const [focusBusy, setFocusBusy] = useState(false)
  const [digestOpen, setDigestOpen] = useState(false)
  const [digestData, setDigestData] = useState<FocusDigestData | null>(null)
  const [quickCaptureOpen, setQuickCaptureOpen] = useState(false)
  const [avatarMenuOpen, setAvatarMenuOpen] = useState(false)
  const focusContainerRef = useRef<HTMLDivElement>(null)
  const avatarMenuRef = useRef<HTMLDivElement>(null)
  const digestFetchedForSessionRef = useRef(false)

  const isFeatureEnabled = (label: string | null) => {
    if (!label) return true
    const feature = features.find((f) => f.label === label)
    return feature ? feature.enabled : true
  }
  const whatsNewUnseenCount = computeUnseenCount(whatsNewLastSeen)
  const activityEnabled = isFeatureEnabled(ACTIVITY_NAV_ITEM.featureLabel)
  const arcadeEnabled = !isNativeIos() && isFeatureEnabled(ARCADE_NAV_ITEM.featureLabel)

  const openDigestFromApi = useCallback(async () => {
    try {
      const res = await api.get<unknown>('/focus/digest?mark_seen=true')
      setDigestData(extractDigestFromResponse(res) ?? {})
      setDigestOpen(true)
    } catch {
      // Silent fallback if focus digest endpoint is unavailable
    }
  }, [])

  // Fetch current Focus Timer state on mount (silent if endpoint unavailable)
  useEffect(() => {
    let cancelled = false
    async function loadFocusStatus() {
      try {
        const res = await apiFetch('/api/focus/status', { credentials: 'same-origin' })
        if (!res || !res.ok) return
        const status = (await res.json()) as FocusStatus
        if (cancelled || !status || typeof status !== 'object') return
        if (status.active) {
          const remaining = computeRemainingSeconds(status)
          setSuppressedCount(status.suppressed_count ?? 0)
          if (remaining > 0) {
            digestFetchedForSessionRef.current = false
            setSecondsLeft(remaining)
            setFocusActive(true)
          } else {
            setFocusActive(false)
            setSecondsLeft(0)
            await openDigestFromApi()
          }
        } else {
          setFocusActive(false)
          setSecondsLeft(0)
          setSuppressedCount(status.suppressed_count ?? 0)
          if (status.pending_digest) {
            await openDigestFromApi()
          }
        }
      } catch {
        // Silent fallback when focus endpoint is unavailable or unmocked
      }
    }
    void loadFocusStatus()
    return () => {
      cancelled = true
    }
  }, [openDigestFromApi])

  // Single-integer 1-second countdown while focus timer is active
  useEffect(() => {
    if (!focusActive) return
    const timerId = window.setInterval(() => {
      setSecondsLeft((prev) => (prev > 0 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timerId)
  }, [focusActive])

  // Automatically fetch digest and open modal when countdown hits zero
  useEffect(() => {
    if (!focusActive || secondsLeft > 0) return
    if (digestFetchedForSessionRef.current) return
    digestFetchedForSessionRef.current = true
    setFocusActive(false)
    setFocusPopoverOpen(false)
    void openDigestFromApi()
  }, [focusActive, secondsLeft, openDigestFromApi])

  // Dismiss focus popover on outside click or Escape
  useEffect(() => {
    if (!focusPopoverOpen) return
    const handleMouseDown = (e: MouseEvent) => {
      if (
        focusContainerRef.current &&
        !focusContainerRef.current.contains(e.target as Node)
      ) {
        setFocusPopoverOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setFocusPopoverOpen(false)
      }
    }
    document.addEventListener('mousedown', handleMouseDown)
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleMouseDown)
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [focusPopoverOpen])

  // Dismiss avatar menu on outside click or Escape
  useEffect(() => {
    if (!avatarMenuOpen) return
    const handleMouseDown = (e: MouseEvent) => {
      if (
        avatarMenuRef.current &&
        !avatarMenuRef.current.contains(e.target as Node)
      ) {
        setAvatarMenuOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setAvatarMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', handleMouseDown)
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleMouseDown)
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [avatarMenuOpen])

  const handleStartFocus = async (durationMinutes: number) => {
    if (focusBusy) return
    setFocusBusy(true)
    try {
      const res = await api.post<FocusStatus>('/focus/start', {
        duration_minutes: durationMinutes,
      })
      const remaining =
        res && typeof res === 'object'
          ? computeRemainingSeconds(res) || durationMinutes * 60
          : durationMinutes * 60
      digestFetchedForSessionRef.current = false
      setSecondsLeft(remaining)
      setSuppressedCount(
        res && typeof res === 'object' ? (res.suppressed_count ?? 0) : 0,
      )
      setFocusActive(true)
      setFocusPopoverOpen(false)
    } catch {
      // Keep UI calm if request fails
    } finally {
      setFocusBusy(false)
    }
  }

  const handleEndFocus = async () => {
    if (focusBusy) return
    setFocusBusy(true)
    try {
      digestFetchedForSessionRef.current = true
      const res = await api.post<unknown>('/focus/stop')
      setFocusActive(false)
      setSecondsLeft(0)
      setFocusPopoverOpen(false)
      const inlineDigest = extractDigestFromResponse(res)
      if (inlineDigest) {
        setDigestData(inlineDigest)
        setDigestOpen(true)
        // Clear pending_digest on the backend so a page reload does not reopen the same digest
        void Promise.resolve(api.get('/focus/digest?mark_seen=true')).catch(() => {})
      } else {
        await openDigestFromApi()
      }
    } catch {
      setFocusActive(false)
      setSecondsLeft(0)
      setFocusPopoverOpen(false)
    } finally {
      setFocusBusy(false)
    }
  }

  const addPersistentToast = useNotificationStore((s) => s.addPersistentToast)
  const wsNotifications = useNotificationsStore((s) => s.notifications)
  // True once the first WS snapshot (or first REST poll) has been
  // delivered. We gate seenNotifIdsRef seeding on this flag so we never
  // seed from the empty list that exists before the WS connects, which
  // would cause every notification in the real first snapshot to look
  // "new" and fire a stale toast (→1342).
  const snapshotReceived = useNotificationsStore((s) => s.snapshotReceived)

  // Track WS notification ids seen so far and fire toasts only for new
  // arrivals. Seeded on the first snapshot so existing notifications don't
  // spam toasts when the page loads or the WS reconnects.
  // IMPORTANT: we must wait until snapshotReceived is true before seeding.
  // On first render wsNotifications is [] (WS not connected yet). Seeding
  // from that empty list means every notification in the real first
  // snapshot looks "new" and fires a stale toast (→1342 root cause).
  const seenNotifIdsRef = useRef<Set<string> | null>(null)

  useEffect(() => {
    // Do not seed until the first real snapshot has arrived.
    if (!snapshotReceived) return
    if (seenNotifIdsRef.current === null) {
      seenNotifIdsRef.current = new Set(wsNotifications.map((n) => n.id))
      return
    }
    const seen = seenNotifIdsRef.current
    let newlyHeld = 0
    for (const n of wsNotifications) {
      if (seen.has(n.id)) continue
      seen.add(n.id)
      if (n.read) continue
      const isUrgent =
        Boolean(n.metadata?.urgent) ||
        URGENT_NOTIFICATION_TYPES.has((n.type || '').toLowerCase())
      if (focusActive) {
        if (isUrgent) {
          addPersistentToast({
            id: n.id,
            type: n.type,
            title: n.title ?? '',
            body: n.body ?? '',
            action_url: n.action_url ?? null,
          })
        } else if (TOAST_WORTHY_PERSISTENT_TYPES.has(n.type)) {
          newlyHeld += 1
        }
      } else if (TOAST_WORTHY_PERSISTENT_TYPES.has(n.type)) {
        addPersistentToast({
          id: n.id,
          type: n.type,
          title: n.title ?? '',
          body: n.body ?? '',
          action_url: n.action_url ?? null,
        })
      }
    }
    if (newlyHeld > 0) {
      setSuppressedCount((prev) => prev + newlyHeld)
    }
  }, [wsNotifications, addPersistentToast, snapshotReceived, focusActive])

  // Track online/offline state
  useEffect(() => {
    const goOnline = () => setIsOffline(false)
    const goOffline = () => setIsOffline(true)
    window.addEventListener('online', goOnline)
    window.addEventListener('offline', goOffline)
    return () => {
      window.removeEventListener('online', goOnline)
      window.removeEventListener('offline', goOffline)
    }
  }, [])

  // Global keyboard shortcut (Cmd+Shift+K / Ctrl+Shift+K) to open Quick Capture
  useEffect(() => {
    const handleQuickCaptureShortcut = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const tag = target?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || target?.isContentEditable) {
        return
      }
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setQuickCaptureOpen(true)
      }
    }
    window.addEventListener('keydown', handleQuickCaptureShortcut)
    return () => window.removeEventListener('keydown', handleQuickCaptureShortcut)
  }, [])

  return (
    <>
    {/* Flow spacer: same height as the fixed header so page content never
        slides underneath it. Pages must NOT add their own top padding for
        the TopBar offset. This spacer is the single source of truth. */}
    <div
      className={`${
        demoMode
          ? 'h-14 sm:h-16'
          : 'h-[calc(3.5rem+env(safe-area-inset-top,0px))] sm:h-[calc(4rem+env(safe-area-inset-top,0px))]'
      } shrink-0`}
      aria-hidden="true"
      data-testid="topbar-spacer"
    />
    <header
      className={`fixed ${
        demoMode
          ? 'top-[calc(2rem+env(safe-area-inset-top,0px))] h-14 sm:h-16 pt-0'
          : 'top-0 h-[calc(3.5rem+env(safe-area-inset-top,0px))] sm:h-[calc(4rem+env(safe-area-inset-top,0px))] pt-[env(safe-area-inset-top,0px)]'
      } bg-white dark:bg-slate-950/80 backdrop-blur-md border-b border-slate-200 dark:border-slate-800/50 flex items-center justify-between z-40 ${
        sidebarPosition === 'right'
          ? 'pl-[max(1rem,env(safe-area-inset-left,0px))] sm:pl-[max(2rem,env(safe-area-inset-left,0px))] pr-[max(4rem,calc(1rem+env(safe-area-inset-right,0px)))] lg:pr-8'
          : 'pl-[max(0.75rem,env(safe-area-inset-left,0px))] lg:pl-8 pr-[max(0.75rem,env(safe-area-inset-right,0px))] sm:pr-[max(2rem,env(safe-area-inset-right,0px))]'
      } ${isResizing || isSidebarResizing ? '' : 'transition-[left,right] duration-200'}`}
      style={{
        left: isDesktop
          ? (sidebarPosition === 'right' ? (chatOpen ? chatWidth : 0) : sidebarWidth)
          : 0,
        right: isDesktop
          ? (sidebarPosition === 'right' ? sidebarWidth : (chatOpen ? chatWidth : 0))
          : 0,
      }}
    >
      {showMobileProjectPill && (
        <div data-testid="mobile-project-pill-row" className="flex items-center min-w-0 mr-2 lg:hidden">
          <MobileProjectPill compact />
        </div>
      )}
      <div data-tour="search" className="flex-1 max-w-md mx-2 sm:mx-8 hidden sm:block">
        <button
          type="button"
          onClick={() => setCommandPaletteOpen(true)}
          data-testid="topbar-search-btn"
          className="w-full relative group flex items-center bg-white dark:bg-slate-900 rounded-lg pl-10 pr-4 py-2 text-sm text-slate-500 hover:text-slate-600 dark:hover:text-slate-400 transition-all cursor-pointer border border-slate-200 dark:border-slate-700/80 hover:border-slate-300 dark:hover:border-slate-600"
        >
          <Icon name="search" className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500 group-hover:text-blue-500" />
          <span>Search {displayOsName}</span>
          <kbd className="ml-auto text-xs font-mono text-slate-600 bg-slate-100 dark:bg-slate-800 rounded px-1.5 py-0.5 border border-slate-200 dark:border-slate-700">
            {`${modKey}K`}
          </kbd>
        </button>
      </div>

      <div className="flex items-center gap-2 sm:gap-4 ml-auto sm:ml-0">
        <button
          type="button"
          onClick={() => setCommandPaletteOpen(true)}
          className="sm:hidden p-2.5 text-slate-600 dark:text-slate-400 hover:text-blue-600 dark:hover:text-blue-400 transition-all"
          aria-label={`Search ${displayOsName}`}
          title={`Search ${displayOsName} (${modKey}K)`}
          data-testid="topbar-mobile-search-btn"
        >
          <Icon name="search" />
        </button>
        {!tourComplete && (
          <button
            type="button"
            onClick={() => setShowTour(true)}
            className="flex items-center gap-1.5 px-2 py-1 text-slate-600 dark:text-slate-400 hover:text-blue-600 dark:hover:text-blue-400 transition-all text-xs"
            aria-label="Start tour"
            title="Start tour"
            data-testid="start-tour-btn"
          >
            <Icon name="play_circle" size={16} />
            <span className="hidden sm:inline">Start tour</span>
          </button>
        )}
        <div ref={focusContainerRef} className="relative">
          {focusActive ? (
            <button
              type="button"
              data-testid="focus-timer-active-pill"
              onClick={() => setFocusPopoverOpen((v) => !v)}
              aria-label={`Focus timer active, ${formatCountdown(secondsLeft)} remaining`}
              aria-expanded={focusPopoverOpen}
              aria-haspopup="dialog"
              title="Focus timer active"
              className="min-h-[36px] inline-flex items-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-full text-xs font-medium bg-indigo-50 dark:bg-indigo-950/70 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800/70 hover:bg-indigo-100 dark:hover:bg-indigo-900/70 transition-colors cursor-pointer tabular-nums"
            >
              <Icon name="do_not_disturb_on" size={16} />
              <span className="hidden sm:inline">
                Focus {formatCountdown(secondsLeft)}
              </span>
              <span className="sm:hidden">
                {formatCompactMinutes(secondsLeft)}
              </span>
            </button>
          ) : (
            <button
              type="button"
              data-testid="focus-timer-btn"
              onClick={() => setFocusPopoverOpen((v) => !v)}
              aria-label="Focus timer"
              aria-expanded={focusPopoverOpen}
              aria-haspopup="dialog"
              title="Start a quiet focus timer"
              className="min-h-[36px] inline-flex items-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-full text-xs font-medium text-slate-600 dark:text-slate-300 bg-slate-100/80 dark:bg-slate-800/80 hover:bg-slate-200/80 dark:hover:bg-slate-700/80 border border-slate-200/80 dark:border-slate-700/80 transition-colors cursor-pointer"
            >
              <Icon name="do_not_disturb_on" size={16} />
              <span className="hidden sm:inline">Focus</span>
            </button>
          )}

          {focusPopoverOpen && (
            <div
              data-testid="focus-timer-popover"
              role="dialog"
              aria-label={focusActive ? 'Active focus timer' : 'Start focus timer'}
              className="absolute right-0 mt-2 w-72 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-xl p-4 z-50"
            >
              {focusActive ? (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold uppercase tracking-wider text-indigo-600 dark:text-indigo-400">
                      Focus active
                    </span>
                    <span className="text-sm font-semibold text-slate-900 dark:text-white tabular-nums">
                      {formatCountdown(secondsLeft)} left
                    </span>
                  </div>
                  <p className="text-xs text-slate-600 dark:text-slate-400">
                    {suppressedCount === 0
                      ? '0 alerts held so far.'
                      : `${suppressedCount} ${suppressedCount === 1 ? 'alert' : 'alerts'} held for your digest.`}
                  </p>
                  <button
                    type="button"
                    data-testid="focus-end-early-btn"
                    disabled={focusBusy}
                    onClick={() => void handleEndFocus()}
                    className="w-full min-h-[38px] px-3 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-60 text-white text-xs font-medium transition-colors cursor-pointer"
                  >
                    End focus &amp; view digest
                  </button>
                </div>
              ) : (
                <div className="space-y-3">
                  <div className="text-sm font-semibold text-slate-900 dark:text-white">
                    Start focus session
                  </div>
                  <div className="grid grid-cols-4 gap-1.5">
                    {FOCUS_PRESETS.map((minutes) => (
                      <button
                        key={minutes}
                        type="button"
                        data-testid={`focus-preset-${minutes}`}
                        disabled={focusBusy}
                        onClick={() => void handleStartFocus(minutes)}
                        className="min-h-[36px] rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 hover:bg-indigo-50 dark:hover:bg-indigo-950/60 hover:border-indigo-300 dark:hover:border-indigo-700 text-xs font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-60"
                      >
                        {minutes}m
                      </button>
                    ))}
                  </div>
                  <p className="text-xs text-slate-500 dark:text-slate-400 leading-relaxed">
                    Holds non-urgent alerts until time is up. Urgent approvals still come through.
                  </p>
                </div>
              )}
            </div>
          )}
        </div>
        <UpdateAvailableButton variant="topbar" />
        <button
          type="button"
          data-testid="quick-capture-btn"
          onClick={() => setQuickCaptureOpen(true)}
          aria-label="Quick capture"
          title={`Quick capture (${isMacOs() ? 'Cmd+' : 'Ctrl+'}Shift+K)`}
          className="min-h-[36px] min-w-[36px] inline-flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-full text-xs font-medium text-slate-600 dark:text-slate-300 bg-slate-100/80 dark:bg-slate-800/80 hover:bg-blue-50 dark:hover:bg-blue-950/60 hover:text-blue-600 dark:hover:text-blue-400 border border-slate-200/80 dark:border-slate-700/80 transition-colors cursor-pointer"
        >
          <Icon name="add" size={16} />
          <span className="hidden sm:inline">Add</span>
        </button>
        {!chatOpen && (
          <button
            type="button"
            onClick={toggleChat}
            className="min-h-[36px] inline-flex items-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-full text-xs font-medium text-slate-600 dark:text-slate-300 bg-slate-100/80 dark:bg-slate-800/80 hover:bg-blue-50 dark:hover:bg-blue-950/60 hover:text-blue-600 dark:hover:text-blue-400 border border-slate-200/80 dark:border-slate-700/80 transition-colors cursor-pointer"
            aria-label="Toggle chat"
            title={`Open Chat (${modKey}L)`}
            data-testid="topbar-toggle-chat-btn"
          >
            <Icon name="chat" size={16} />
            <span className="hidden sm:inline">Chat</span>
          </button>
        )}
        {isOffline && (
          <div className="flex items-center gap-1.5 px-2 py-1 rounded-md bg-amber-900/50 border border-amber-700/50">
            <span className="w-2 h-2 rounded-full bg-amber-400 animate-pulse" />
            <span className="text-xs text-amber-700 dark:text-amber-300">Offline</span>
          </div>
        )}
        <div ref={avatarMenuRef} className="relative">
          <button
            type="button"
            data-testid="topbar-avatar-menu-btn"
            onClick={() => setAvatarMenuOpen((v) => !v)}
            aria-label="Account and extras menu"
            aria-expanded={avatarMenuOpen}
            aria-haspopup="menu"
            title="Account and extras"
            className="relative w-8 h-8 rounded-full flex items-center justify-center text-white text-xs font-bold bg-gradient-to-br from-pink-500 to-purple-600 cursor-pointer hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-pink-400 transition-opacity"
          >
            {displayOsName.charAt(0).toUpperCase()}
            {whatsNewUnseenCount > 0 && (
              <span
                data-testid="topbar-avatar-unread-dot"
                aria-label={`${whatsNewUnseenCount} unread updates`}
                className="absolute -top-0.5 -right-0.5 h-2.5 w-2.5 rounded-full bg-blue-500 ring-2 ring-white dark:ring-slate-950"
              />
            )}
          </button>

          {avatarMenuOpen && (
            <div
              data-testid="topbar-avatar-menu"
              role="menu"
              aria-label="Account and extras"
              className="absolute right-0 mt-2 w-56 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-xl p-1.5 z-50 flex flex-col gap-0.5"
            >
              <WhatsNew
                role="menuitem"
                onNavigate={() => setAvatarMenuOpen(false)}
              />
              <button
                type="button"
                role="menuitem"
                data-testid="take-the-tour-button"
                title="Take the tour"
                onClick={() => {
                  setAvatarMenuOpen(false)
                  setShowTour(true)
                }}
                className="group flex items-center gap-3 w-full px-3 py-2 rounded-lg transition-colors duration-150 cursor-pointer text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <Icon name="tour" className="text-lg text-slate-500 dark:text-slate-400" />
                <span className="text-sm font-medium">Take the tour</span>
              </button>
              {activityEnabled && (
                <Link
                  role="menuitem"
                  data-testid="activity-nav-link"
                  to={ACTIVITY_NAV_ITEM.to}
                  onClick={() => setAvatarMenuOpen(false)}
                  className="group flex items-center gap-3 w-full px-3 py-2 rounded-lg transition-colors duration-150 cursor-pointer text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
                >
                  <Icon name={ACTIVITY_NAV_ITEM.icon} className="text-lg text-slate-500 dark:text-slate-400" />
                  <span className="text-sm font-medium">{ACTIVITY_NAV_ITEM.label}</span>
                </Link>
              )}
              {arcadeEnabled && (
                <Link
                  role="menuitem"
                  data-testid="arcade-nav-link"
                  to={ARCADE_NAV_ITEM.to}
                  onClick={() => setAvatarMenuOpen(false)}
                  className="group flex items-center gap-3 w-full px-3 py-2 rounded-lg transition-colors duration-150 cursor-pointer text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
                >
                  <Icon name={ARCADE_NAV_ITEM.icon} className={`text-lg ${ARCADE_NAV_ITEM.iconColor ?? 'text-slate-500 dark:text-slate-400'}`} />
                  <span className="text-sm font-medium">{ARCADE_NAV_ITEM.label}</span>
                </Link>
              )}
            </div>
          )}
        </div>
      </div>
    </header>
    <FocusDigestModal
      open={digestOpen}
      digest={digestData}
      onClose={() => setDigestOpen(false)}
    />
    <QuickCaptureModal
      open={quickCaptureOpen}
      onClose={() => setQuickCaptureOpen(false)}
    />
    </>
  )
}
