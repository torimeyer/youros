import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import Icon from '../components/Icon'
import PageShell from '../components/PageShell'
import RepoSwitcher from '../components/RepoSwitcher'
import { PageHeader } from '../components/ui'
import { apiFetch, isLikelyRemoteOrigin, isRemoteSessionActive } from '../lib/remoteCsrf'
import { clearAllRemoteClientState } from '../lib/remoteSessionCleanup'
import { isNativeIos } from '../lib/serverOrigin'
import { unregisterNativeApnsPush } from '../lib/nativeBridge'
import { isDemoMode } from '../lib/demoMode'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'

interface MoreNavTile {
  id: string
  to: string
  icon: string
  label: string
  iconColor: string
}

const CORE_TILES: MoreNavTile[] = [
  { id: 'specs', to: '/specs', icon: 'article', label: 'Plans', iconColor: 'text-violet-600 dark:text-violet-400' },
  { id: 'chat', to: '/chat', icon: 'chat', label: 'Chat', iconColor: 'text-amber-600 dark:text-amber-400' },
  { id: 'agents', to: '/agents', icon: 'smart_toy', label: 'Agents', iconColor: 'text-sky-600 dark:text-sky-400' },
  { id: 'tasks', to: '/tasks', icon: 'task_alt', label: 'Tasks', iconColor: 'text-emerald-600 dark:text-emerald-400' },
  { id: 'activity', to: '/activity', icon: 'monitoring', label: 'Activity', iconColor: 'text-sky-600 dark:text-sky-400' },
  { id: 'projects', to: '/projects', icon: 'folder', label: 'Projects', iconColor: 'text-blue-600 dark:text-blue-400' },
  { id: 'usage', to: '/costs', icon: 'payments', label: 'Usage', iconColor: 'text-emerald-600 dark:text-emerald-400' },
  { id: 'memory', to: '/settings#memory', icon: 'psychology', label: 'Memory', iconColor: 'text-pink-600 dark:text-pink-400' },
  { id: 'settings', to: '/settings', icon: 'settings', label: 'Settings', iconColor: 'text-slate-600 dark:text-slate-300' },
  { id: 'releases', to: '/releases', icon: 'new_releases', label: "What's New", iconColor: 'text-indigo-600 dark:text-indigo-400' },
  { id: 'home', to: '/', icon: 'dashboard', label: 'Dashboard', iconColor: 'text-cyan-600 dark:text-cyan-400' },
]

const PHONE_ACCESS_TILE: MoreNavTile = {
  id: 'phone-access',
  to: '/settings#section-phone-access',
  icon: 'smartphone',
  label: 'Phone Access',
  iconColor: 'text-teal-600 dark:text-teal-400',
}

const DISCONNECT_OFFLINE_WARNING =
  'Disconnected on this device. Your Mac could not be reached, so revoke this device in yourOS Settings on your Mac when it wakes up.'
const DISCONNECT_LOGOUT_TIMEOUT_MS = 3000

export default function MorePage() {
  const darkMode = useAppStore((s) => s.darkMode)
  const toggleDarkMode = useAppStore((s) => s.toggleDarkMode)
  const wsConnected = useRunningAgentsStore((s) => s.connected)

  const [browserOnline, setBrowserOnline] = useState(() =>
    typeof navigator === 'undefined' ? true : navigator.onLine !== false,
  )
  const [backendReachable, setBackendReachable] = useState<boolean | null>(null)
  const [pendingApprovals, setPendingApprovals] = useState(0)
  const [disconnecting, setDisconnecting] = useState(false)
  const [disconnectWarning, setDisconnectWarning] = useState<string | null>(null)

  const nativeIos = isNativeIos()
  const isRemote = isRemoteSessionActive() || isLikelyRemoteOrigin() || nativeIos
  const showDisconnectCard = isRemote && !isDemoMode()
  const tiles = isRemote ? CORE_TILES : [...CORE_TILES, PHONE_ACCESS_TILE]

  const handleDisconnectDevice = async () => {
    if (disconnecting) return
    setDisconnecting(true)
    setDisconnectWarning(null)
    let logoutConfirmed = false
    try {
      if (isNativeIos()) {
        await unregisterNativeApnsPush(async (apnsToken) => {
          const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
          const timer = controller ? setTimeout(() => controller.abort(), DISCONNECT_LOGOUT_TIMEOUT_MS) : null
          try {
            await apiFetch('/api/push/unregister-apns', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ apns_token: apnsToken }),
              signal: controller?.signal,
            })
          } finally {
            if (timer !== null) clearTimeout(timer)
          }
        }).catch(() => {})
      }
      const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
      const timer = controller ? setTimeout(() => controller.abort(), DISCONNECT_LOGOUT_TIMEOUT_MS) : null
      try {
        const res = await apiFetch('/api/remote-access/logout', {
          method: 'POST',
          signal: controller?.signal,
        })
        logoutConfirmed = Boolean(res?.ok)
      } catch {
        logoutConfirmed = false
      } finally {
        if (timer !== null) clearTimeout(timer)
      }
      await clearAllRemoteClientState()
      const warning = logoutConfirmed ? undefined : DISCONNECT_OFFLINE_WARNING
      if (warning) {
        setDisconnectWarning(warning)
      }
      window.dispatchEvent(
        new CustomEvent('youros-session-switch', {
          detail: warning ? { reason: 'disconnect', warning } : { reason: 'disconnect' },
        }),
      )
    } finally {
      setDisconnecting(false)
    }
  }

  useEffect(() => {
    const onOnline = () => setBrowserOnline(true)
    const onOffline = () => setBrowserOnline(false)
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    if (typeof fetch !== 'function') return () => { cancelled = true }

    apiFetch('/api/health', { method: 'GET' })
      .then((res) => {
        if (!cancelled) setBackendReachable(res.ok)
      })
      .catch(() => {
        if (!cancelled) setBackendReachable(false)
      })

    apiFetch('/api/chat/tool-approvals/pending', { method: 'GET' })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { approvals?: unknown[] } | null) => {
        if (!cancelled && data && Array.isArray(data.approvals)) {
          setPendingApprovals(data.approvals.length)
        }
      })
      .catch(() => {
        // Keep count at 0 quietly if approvals endpoint is unavailable.
      })

    return () => {
      cancelled = true
    }
  }, [])

  const isConnected = browserOnline && (wsConnected || backendReachable !== false)
  const statusLabel = !browserOnline
    ? 'Offline'
    : isConnected
      ? 'Connected'
      : 'Reconnecting'

  return (
    <PageShell title="More" data-testid="more-page">
      <PageHeader title="More" />

      <div className="space-y-4">
        {/* Section 1: Workspace & Status card */}
        <section
          aria-label="Workspace and status"
          data-testid="more-workspace-card"
          className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-sm p-4 space-y-3"
        >
          <div className="flex items-center justify-between gap-3">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Workspace &amp; Status
            </h2>
            <span
              data-testid="more-connection-status"
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${
                isConnected
                  ? 'bg-emerald-50 dark:bg-emerald-950/40 border-emerald-200 dark:border-emerald-800/60 text-emerald-700 dark:text-emerald-300'
                  : 'bg-amber-50 dark:bg-amber-950/40 border-amber-200 dark:border-amber-800/60 text-amber-800 dark:text-amber-300'
              }`}
            >
              <span
                aria-hidden="true"
                className={`w-2 h-2 rounded-full ${
                  isConnected ? 'bg-emerald-500' : 'bg-amber-500 animate-pulse'
                }`}
              />
              <span>{statusLabel}</span>
            </span>
          </div>

          <RepoSwitcher />

          <button
            type="button"
            onClick={toggleDarkMode}
            data-testid="more-theme-toggle"
            className="w-full min-h-[44px] flex items-center justify-between gap-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/70 hover:bg-slate-100 dark:hover:bg-slate-800 px-3.5 py-2.5 text-sm font-medium text-slate-800 dark:text-slate-100 transition-colors cursor-pointer"
          >
            <span className="inline-flex items-center gap-2.5">
              <Icon
                name={darkMode ? 'light_mode' : 'dark_mode'}
                size={20}
                className="text-amber-500 dark:text-amber-400"
              />
              <span>{darkMode ? 'Switch to light mode' : 'Switch to dark mode'}</span>
            </span>
            <span className="text-xs text-slate-500 dark:text-slate-400">
              {darkMode ? 'Dark' : 'Light'}
            </span>
          </button>
        </section>

        {/* Section 2: Today at a glance card */}
        <section aria-label="Today at a glance" data-testid="more-today-card">
          <Link
            to="/"
            data-testid="more-today-link"
            className="min-h-[56px] flex items-center justify-between gap-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-blue-400 dark:hover:border-blue-500/70 shadow-sm px-4 py-3.5 transition-colors"
          >
            <div className="flex items-center gap-3 min-w-0">
              <span className="w-10 h-10 rounded-xl bg-blue-50 dark:bg-blue-950/60 text-blue-600 dark:text-blue-400 flex items-center justify-center shrink-0">
                <Icon name="wb_sunny" size={22} />
              </span>
              <div className="min-w-0">
                <p className="text-sm font-semibold text-slate-900 dark:text-white truncate">
                  Today&apos;s Briefing and Wrap-Up
                </p>
                <p className="text-xs text-slate-500 dark:text-slate-400 truncate">
                  Open Dashboard
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {pendingApprovals > 0 && (
                <span
                  data-testid="more-pending-approvals-badge"
                  className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-semibold bg-amber-100 dark:bg-amber-900/60 text-amber-900 dark:text-amber-200 border border-amber-300 dark:border-amber-700"
                >
                  {pendingApprovals === 1
                    ? '1 pending approval'
                    : `${pendingApprovals} pending approvals`}
                </span>
              )}
              <Icon
                name="chevron_right"
                size={20}
                className="text-slate-400 dark:text-slate-500"
              />
            </div>
          </Link>
        </section>

        {/* Section 3: 2-column navigation grid */}
        <section aria-label="All pages" data-testid="more-nav-grid">
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
            {tiles.map((tile) => (
              <Link
                key={tile.id}
                to={tile.to}
                data-testid={`more-tile-${tile.id}`}
                className="min-h-[56px] flex items-center gap-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-blue-400 dark:hover:border-blue-500/70 shadow-sm px-3.5 py-3 transition-colors"
              >
                <Icon name={tile.icon} size={22} className={`shrink-0 ${tile.iconColor}`} />
                <span className="text-sm font-medium text-slate-900 dark:text-slate-100 truncate">
                  {tile.label}
                </span>
              </Link>
            ))}
          </div>
        </section>

        {showDisconnectCard && (
          <section
            aria-label="This device"
            data-testid="more-disconnect-card"
            className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-sm p-4 space-y-3"
          >
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
              <div className="min-w-0">
                <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                  This device
                </h2>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                  Disconnect this device from your Mac. Your Mac data stays untouched.
                </p>
              </div>
              <button
                type="button"
                data-testid="more-disconnect-button"
                disabled={disconnecting}
                onClick={() => void handleDisconnectDevice()}
                className="shrink-0 min-h-[44px] inline-flex items-center justify-center gap-1.5 rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 hover:bg-red-100 dark:hover:bg-red-950/70 px-4 py-2 text-sm font-medium text-red-700 dark:text-red-300 transition-colors cursor-pointer disabled:opacity-50"
              >
                <Icon name="logout" size={18} />
                <span>{disconnecting ? 'Disconnecting...' : 'Disconnect this device'}</span>
              </button>
            </div>
            {disconnectWarning && (
              <p
                role="alert"
                data-testid="more-disconnect-warning"
                className="text-xs text-amber-700 dark:text-amber-400"
              >
                {disconnectWarning}
              </p>
            )}
          </section>
        )}
      </div>
    </PageShell>
  )
}
