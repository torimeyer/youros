import { useEffect, useState, useCallback, useRef, lazy, Suspense, memo } from 'react'
import { BrowserRouter, Routes, Route, Navigate, Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useNotificationStore } from './stores/notifications'
import { Layout } from './components/Layout'
import { ErrorBoundary } from './components/ErrorBoundary'
import { TEAM_MODE_VISIBLE, getDefaultLandingRoute, useAppStore } from './stores/app'
import { useRunningAgentsFeed } from './hooks/useRunningAgentsFeed'
import { useDashboardFeed } from './hooks/useDashboardFeed'
import { useNotificationsFeed } from './hooks/useNotificationsFeed'
import { useGrantsFeed } from './hooks/useGrantsFeed'
import { useLocksFeed } from './hooks/useLocksFeed'
import { useTaskFinishedSound } from './hooks/useTaskFinishedSound'
import { useUpgradeStatusFeed } from './hooks/useUpgradeStatus'
import {
  apiFetch,
  fetchRemoteSession,
  setRemoteCsrfToken,
  setRemoteSessionActive,
  clearRemoteCsrfToken,
  REMOTE_REVOKED_EVENT,
  type RemoteSessionState,
} from './lib/remoteCsrf'
import { clearAllRemoteClientState } from './lib/remoteSessionCleanup'
import { hydrateNativeAuth, isNativeIos } from './lib/serverOrigin'
import * as nativeBridge from './lib/nativeBridge'
import { registerNativeApnsPush, unregisterNativeApnsPush } from './lib/nativeBridge'
import { enterDemoMode, exitDemoMode, isDemoMode, subscribeDemoMode } from './lib/demoMode'
import { DemoModeBanner } from './components/DemoModeBanner'
import type { PairedSessionInfo } from './components/RemotePairingScreen'

const OnboardingWizard = lazy(() => import('./components/OnboardingWizard'))
const Dashboard = lazy(() => import('./pages/Dashboard'))
const Timeline = lazy(() => import('./pages/Timeline'))
const Agents = lazy(() => import('./pages/Agents'))
const Settings = lazy(() => import('./pages/Settings'))
const SettingsRules = lazy(() => import('./pages/SettingsRules'))
const Transcripts = lazy(() => import('./pages/Transcripts'))
const Activity = lazy(() => import('./pages/Activity'))
const CostTracking = lazy(() => import('./pages/CostTracking'))
const Backlog = lazy(() => import('./pages/Backlog'))
const Tasks = lazy(() => import('./pages/Tasks'))
const Specs = lazy(() => import('./pages/Specs'))
const ExecutiveSummary = lazy(() => import('./pages/ExecutiveSummary'))
const PortfolioPage = lazy(() => import('./pages/PortfolioPage'))
const SpecImport = lazy(() => import('./pages/SpecImport'))
const SpecFaq = lazy(() => import('./pages/SpecFaq'))
const DocsRedirect = lazy(() => import('./pages/DocsRedirect'))
const Slack = lazy(() => import('./pages/Slack'))
const Jira = lazy(() => import('./pages/Jira'))
const Confluence = lazy(() => import('./pages/Confluence'))
const Releases = lazy(() => import('./pages/Releases'))
const ShareView = lazy(() => import('./pages/ShareView'))
const AdminLayout = lazy(() => import('./components/AdminLayout'))
const AdminOverview = lazy(() => import('./pages/admin/Overview'))
const AdminMembers = lazy(() => import('./pages/admin/Members'))
const AdminPolicies = lazy(() => import('./pages/admin/Policies'))
const AdminAuditTrail = lazy(() => import('./pages/admin/AuditTrail'))
const AdminSecurity = lazy(() => import('./pages/admin/Security'))
const InviteAccept = lazy(() => import('./pages/InviteAccept'))
const PrivacyPolicy = lazy(() => import('./pages/PrivacyPolicy'))
const AboutYourOS = lazy(() => import('./pages/AboutYourOS'))
const RemotePairingScreen = lazy(() =>
  import('./components/RemotePairingScreen').then((m) => ({ default: m.RemotePairingScreen }))
)
const AgentfileEditor = lazy(() => import('./pages/AgentfileEditor'))
const MySetup = lazy(() => import('./pages/MySetup'))
const BreakRoom = lazy(() => import('./pages/BreakRoom'))
const Projects = lazy(() => import('./pages/Projects'))
const MorePage = lazy(() => import('./pages/MorePage'))
const QuickCaptureModal = lazy(() => import('./components/QuickCaptureModal'))

function DefaultHomeRoute() {
  const coreNavOrder = useAppStore((s) => s.coreNavOrder)
  const landingRoute = getDefaultLandingRoute(coreNavOrder)
  if (landingRoute !== '/') {
    return <Navigate to={landingRoute} replace />
  }
  return <Dashboard />
}

function CaptureDeepLink() {
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  return (
    <QuickCaptureModal
      open={true}
      initialText={searchParams.get('text') ?? ''}
      initialUrl={searchParams.get('url') ?? ''}
      initialAppName={searchParams.get('app') ?? ''}
      initialRepo={searchParams.get('repo') ?? ''}
      onClose={() => navigate('/')}
    />
  )
}

function RouteNotFound() {
  return (
    <div
      data-testid="route-not-found"
      className="flex flex-col items-center justify-center min-h-[60vh] px-6 text-center"
    >
      <p className="text-sm font-mono uppercase tracking-wider text-slate-500">404</p>
      <h1 className="mt-2 text-xl font-semibold text-slate-900 dark:text-slate-100">
        Page not found
      </h1>
      <p className="mt-2 text-sm text-slate-600 dark:text-slate-400 max-w-md">
        This page is unavailable or belongs to optional Work mode.
      </p>
      <Link
        to="/"
        className="mt-5 px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium transition-colors"
      >
        Back to Dashboard
      </Link>
    </div>
  )
}

const THREE_DAYS_MS = 3 * 24 * 60 * 60 * 1000
const SWITCH_MAC_LOGOUT_TIMEOUT_MS = 3000
const CHAT_CACHE_LEGACY_KEY = 'myos-chat-messages'
const CHAT_CACHE_PREFIX = 'myos-chat-messages:'
const PUSH_OPT_OUT_FALLBACK_KEY = 'youros_native_push_opted_out'

function clearCachedChatHistory(): void {
  if (typeof window === 'undefined' || !window.localStorage) return
  try {
    const keysToRemove: string[] = [CHAT_CACHE_LEGACY_KEY]
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const key = window.localStorage.key(i)
      if (key && key.startsWith(CHAT_CACHE_PREFIX)) {
        keysToRemove.push(key)
      }
    }
    for (const key of keysToRemove) {
      window.localStorage.removeItem(key)
    }
  } catch {
    // Ignore storage access errors in restricted contexts.
  }
}

async function isNativePushOptedOutSafe(): Promise<boolean> {
  const bridge = nativeBridge as unknown as {
    isNativePushOptedOut?: () => Promise<boolean> | boolean
  }
  if (typeof bridge.isNativePushOptedOut === 'function') {
    try {
      return Boolean(await bridge.isNativePushOptedOut())
    } catch {
      return false
    }
  }
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage.getItem(PUSH_OPT_OUT_FALLBACK_KEY) === '1'
    }
  } catch {
    // Ignore storage errors.
  }
  return false
}

async function withTimeout<T>(promise: Promise<T>, timeoutMs: number): Promise<T | undefined> {
  let timer: ReturnType<typeof setTimeout> | null = null
  try {
    return await Promise.race([
      promise,
      new Promise<undefined>((resolve) => {
        timer = setTimeout(() => resolve(undefined), timeoutMs)
      }),
    ])
  } finally {
    if (timer !== null) clearTimeout(timer)
  }
}

function getExpiringSoonDays(expiresAt: string | null | undefined): number | null {
  if (!expiresAt) return null
  const expiresMs = Date.parse(expiresAt)
  if (!Number.isFinite(expiresMs)) return null
  const remainingMs = expiresMs - Date.now()
  if (remainingMs <= 0 || remainingMs > THREE_DAYS_MS) return null
  return Math.max(1, Math.ceil(remainingMs / (24 * 60 * 60 * 1000)))
}

function NativeNavigateBridge({ navigateRef }: { navigateRef: { current: ((to: string) => void) | null } }) {
  const navigate = useNavigate()
  useEffect(() => {
    navigateRef.current = (to: string) => navigate(to)
    return () => {
      navigateRef.current = null
    }
  }, [navigate, navigateRef])
  return null
}

const AppFeeds = memo(function AppFeeds() {
  useRunningAgentsFeed()
  useDashboardFeed()
  useNotificationsFeed()
  // ->3191: the Agents page reads grantsStore and locksStore; these two
  // feeds are what fill them. Mounted once here so every page shares them.
  useGrantsFeed()
  useLocksFeed()
  useTaskFinishedSound()
  useUpgradeStatusFeed()
  return null
})

export default function App() {
  const hydrated = useAppStore((s) => s.hydrated)
  const onboarded = useAppStore((s) => s.onboarded)
  const darkMode = useAppStore((s) => s.darkMode)
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled)
  const hydrateFromServer = useAppStore((s) => s.hydrateFromServer)
  const instanceName = useAppStore((s) => s.instanceName)
  const bootBg = darkMode ? '#0b0d10' : '#f8fafc'
  const bootText = darkMode ? '#9ca3af' : '#475569'
  const [remoteSession, setRemoteSession] = useState<RemoteSessionState | null>(null)
  const [remoteRevokedMessage, setRemoteRevokedMessage] = useState<string | null>(null)
  const [keychainError, setKeychainError] = useState<string | null>(null)
  const [demoActive, setDemoActive] = useState<boolean>(() => isDemoMode())
  const [expiryNoticeDismissed, setExpiryNoticeDismissed] = useState(false)
  const autoOpenedMobileChatRef = useRef(false)
  const apnsRegisteredKeyRef = useRef<string | null>(null)
  const navigateRef = useRef<((to: string) => void) | null>(null)

  const maybeAutoOpenMobileChat = useCallback((allowPairPath = false) => {
    if (autoOpenedMobileChatRef.current) return
    if (typeof window === 'undefined' || window.innerWidth >= 1024) return
    const path = window.location.pathname
    if (path !== '/' && !(allowPairPath && path === '/pair')) return
    autoOpenedMobileChatRef.current = true
    useAppStore.getState().setChatOpen(true)
  }, [])

  const checkRemoteAndHydrate = useCallback(async () => {
    if (isNativeIos()) {
      setKeychainError(null)
      try {
        const authResult = (await hydrateNativeAuth()) as {
          origin: string | null
          token: string | null
          keychainError?: string
        } | null
        if (authResult?.keychainError) {
          setKeychainError(authResult.keychainError)
          return
        }
      } catch (err) {
        const msg = err instanceof Error && err.message ? err.message : 'Keychain read failed'
        setKeychainError(msg)
        return
      }
    }
    const session = await fetchRemoteSession()
    if (session?.is_remote) {
      setRemoteSession(session)
      if (
        session.unconfigured ||
        session.connection_error ||
        session.incompatible ||
        session.enabled === false ||
        !session.authenticated ||
        session.paired === false
      ) {
        if (
          !session.connection_error &&
          !session.incompatible &&
          session.enabled !== false &&
          (!session.authenticated || session.paired === false)
        ) {
          clearCachedChatHistory()
        }
        return
      }
      if (session.csrf_token) {
        setRemoteCsrfToken(session.csrf_token)
      }
      setRemoteSessionActive(true)
      if (
        session.is_remote === true &&
        session.authenticated === true &&
        session.permission !== 'view'
      ) {
        maybeAutoOpenMobileChat(false)
      }
    }
    hydrateFromServer()
  }, [hydrateFromServer, maybeAutoOpenMobileChat])

  // Check remote companion session first on boot (hydrating native Keychain
  // credentials first on iOS, fail-open for local Mac), then pull the latest
  // settings from the server so the server is the source of truth.
  useEffect(() => {
    void checkRemoteAndHydrate()
  }, [checkRemoteAndHydrate])

  // Subscribe to Demo Mode so entering or exiting Demo Mode re-renders cleanly.
  useEffect(() => {
    return subscribeDemoMode((active) => {
      setDemoActive(active)
      if (active) {
        setKeychainError(null)
        setRemoteRevokedMessage(null)
        hydrateFromServer()
      }
    })
  }, [hydrateFromServer])

  // Register APNs push notifications on native iOS when paired with interact or control permission,
  // unless the user explicitly turned iOS push notifications off.
  useEffect(() => {
    if (demoActive || !isNativeIos()) return
    if (!remoteSession?.is_remote || !remoteSession.authenticated) return
    const permission = remoteSession.permission
    if (permission !== 'interact' && permission !== 'control') return

    const regKey = `${remoteSession.device_id ?? 'native'}:${permission}`
    if (apnsRegisteredKeyRef.current === regKey) return

    let cancelled = false
    void (async () => {
      const optedOut = await isNativePushOptedOutSafe()
      if (cancelled || optedOut) return
      apnsRegisteredKeyRef.current = regKey

      await registerNativeApnsPush({
        registerWithMac: async (payload) => {
          const res = await apiFetch('/api/push/register-apns', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          })
          if (!res.ok) {
            throw new Error(`APNs registration failed (${res.status})`)
          }
        },
        onNotificationTap: (eventType) => {
          useAppStore.getState().setChatOpen(true)
          const target =
            eventType === 'agent_done' || eventType === 'agent_error' ? '/agents' : '/'
          if (navigateRef.current) {
            navigateRef.current(target)
          } else if (typeof window !== 'undefined') {
            window.history.pushState({}, '', target)
          }
        },
      })
    })()

    return () => {
      cancelled = true
    }
  }, [demoActive, remoteSession])

  const handleSwitchMac = useCallback(async () => {
    apnsRegisteredKeyRef.current = null
    if (isNativeIos()) {
      await withTimeout(
        unregisterNativeApnsPush(async (apnsToken) => {
          const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
          const timer = controller ? setTimeout(() => controller.abort(), SWITCH_MAC_LOGOUT_TIMEOUT_MS) : null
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
        }).catch(() => {}),
        SWITCH_MAC_LOGOUT_TIMEOUT_MS,
      )
    }
    const logoutController = typeof AbortController !== 'undefined' ? new AbortController() : null
    const logoutTimer = logoutController
      ? setTimeout(() => logoutController.abort(), SWITCH_MAC_LOGOUT_TIMEOUT_MS)
      : null
    try {
      await withTimeout(
        apiFetch('/api/remote-access/logout', {
          method: 'POST',
          signal: logoutController?.signal,
        }).catch(() => {}),
        SWITCH_MAC_LOGOUT_TIMEOUT_MS,
      )
    } finally {
      if (logoutTimer !== null) clearTimeout(logoutTimer)
    }
    clearCachedChatHistory()
    await clearAllRemoteClientState()
    window.dispatchEvent(new Event('youros-session-switch'))
    setKeychainError(null)
    setRemoteRevokedMessage(null)
    setExpiryNoticeDismissed(false)
    setRemoteSession({
      is_remote: true,
      remote: true,
      enabled: true,
      authenticated: false,
      paired: false,
      unconfigured: isNativeIos(),
    })
  }, [])

  const handleKeychainPairMac = useCallback(async () => {
    apnsRegisteredKeyRef.current = null
    clearCachedChatHistory()
    await clearAllRemoteClientState()
    window.dispatchEvent(new Event('youros-session-switch'))
    setKeychainError(null)
    setRemoteRevokedMessage(null)
    setExpiryNoticeDismissed(false)
    setRemoteSession({
      is_remote: true,
      remote: true,
      enabled: true,
      authenticated: false,
      paired: false,
      unconfigured: isNativeIos(),
    })
  }, [])

  const handleDemoPairMac = useCallback(() => {
    exitDemoMode()
    apnsRegisteredKeyRef.current = null
    clearCachedChatHistory()
    setKeychainError(null)
    setRemoteRevokedMessage(null)
    setExpiryNoticeDismissed(false)
    window.dispatchEvent(new Event('youros-session-switch'))
    setRemoteSession({
      is_remote: true,
      remote: true,
      enabled: true,
      authenticated: false,
      paired: false,
      unconfigured: isNativeIos(),
    })
  }, [])

  // If a paired phone is revoked mid-session, clear local cached data and
  // return immediately to the pairing screen without requiring an address bar.
  useEffect(() => {
    const handleRemoteRevoked = (event: Event) => {
      const detail = (event as CustomEvent<{ message?: string }>).detail
      apnsRegisteredKeyRef.current = null
      clearRemoteCsrfToken()
      clearCachedChatHistory()
      void clearAllRemoteClientState().then(() => {
        window.dispatchEvent(new Event('youros-session-switch'))
      })
      setRemoteRevokedMessage(
        detail?.message ||
          'This device was disconnected. Enter a new 6-digit pairing code from yourOS Settings on your computer.',
      )
      setRemoteSession({
        is_remote: true,
        remote: true,
        enabled: true,
        authenticated: false,
        paired: false,
        unconfigured: isNativeIos(),
      })
    }
    const handleSessionSwitch = (event: Event) => {
      const detail = (event as CustomEvent<{ reason?: string; warning?: string }>).detail
      if (detail?.reason === 'disconnect') {
        apnsRegisteredKeyRef.current = null
        clearCachedChatHistory()
        setKeychainError(null)
        setRemoteRevokedMessage(
          typeof detail.warning === 'string' && detail.warning.trim() ? detail.warning.trim() : null,
        )
        setExpiryNoticeDismissed(false)
        setRemoteSession({
          is_remote: true,
          remote: true,
          enabled: true,
          authenticated: false,
          paired: false,
          unconfigured: isNativeIos(),
        })
      }
    }
    window.addEventListener(REMOTE_REVOKED_EVENT, handleRemoteRevoked)
    window.addEventListener('youros-session-switch', handleSessionSwitch)
    return () => {
      window.removeEventListener(REMOTE_REVOKED_EVENT, handleRemoteRevoked)
      window.removeEventListener('youros-session-switch', handleSessionSwitch)
    }
  }, [])

  const handleRemotePaired = useCallback(
    (paired: PairedSessionInfo) => {
      clearCachedChatHistory()
      window.dispatchEvent(new CustomEvent('youros-session-switch', { detail: { reason: 'paired' } }))
      if (paired.csrf_token) {
        setRemoteCsrfToken(paired.csrf_token)
      }
      setRemoteSessionActive(true)
      setKeychainError(null)
      setRemoteRevokedMessage(null)
      setExpiryNoticeDismissed(false)
      setRemoteSession({
        is_remote: true,
        remote: true,
        enabled: true,
        authenticated: true,
        paired: true,
        csrf_token: paired.csrf_token,
        device_id: paired.device_id,
        label: paired.label,
        permission: paired.permission,
        expires_at: paired.expires_at ?? null,
        incompatible: null,
      })
      if (paired.permission !== 'view') {
        maybeAutoOpenMobileChat(true)
      }
      hydrateFromServer()
    },
    [hydrateFromServer, maybeAutoOpenMobileChat],
  )

  // OAuth callback cleanup: strip ?atlassian_connected=true and surface
  // any ?auth_error so the user knows when Atlassian OAuth failed.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const authError = params.get('auth_error')
    if (authError) {
      params.delete('auth_error')
      const next = params.toString()
      window.history.replaceState({}, '', window.location.pathname + (next ? `?${next}` : ''))
      useNotificationStore.getState().addPersistentToast({
        id: `atlassian-auth-error-${authError}`,
        type: 'error',
        title: 'Atlassian connection failed',
        body: `${authError.replace(/_/g, ' ')}. Try connecting again in Settings.`,
      })
    }
    if (params.get('atlassian_connected') === 'true') {
      params.delete('atlassian_connected')
      const next = params.toString()
      const url = window.location.pathname + (next ? `?${next}` : '')
      window.history.replaceState({}, '', url)
    }
  }, [])

  // Native iOS Keychain boot recovery: if iOS cannot read saved credentials on startup,
  // show an actionable recovery screen instead of stalling on Loading.
  if (!demoActive && keychainError) {
    return (
      <div
        data-testid="keychain-error-screen"
        className="min-h-screen bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100 flex items-center justify-center p-4"
      >
        <div className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-sm p-6 sm:p-8 space-y-4 text-center">
          <h1 className="text-xl font-semibold text-slate-900 dark:text-white">
            Could not read your saved computer connection
          </h1>
          <p className="text-sm text-slate-600 dark:text-slate-400">
            Unlock your device and try again, pair a computer again, or explore Demo Mode while offline.
          </p>
          <div className="flex flex-col gap-2 pt-1">
            <button
              type="button"
              onClick={() => void checkRemoteAndHydrate()}
              className="w-full min-h-[44px] rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
            >
              Try again
            </button>
            <button
              type="button"
              onClick={() => void handleKeychainPairMac()}
              className="w-full min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-100 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
            >
              Pair a computer
            </button>
            <button
              type="button"
              onClick={() => {
                setKeychainError(null)
                enterDemoMode()
              }}
              className="w-full min-h-[44px] rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
            >
              Try Demo Mode
            </button>
          </div>
        </div>
      </div>
    )
  }

  // Remote companion gate: when opened through the phone listener or native iOS,
  // never fall back to the desktop OnboardingWizard. Handle unconfigured,
  // connection error, protocol mismatch, disabled, and unpaired states right at `/`.
  if (!demoActive && remoteSession?.is_remote) {
    if (remoteSession.unconfigured === true) {
      return (
        <ErrorBoundary>
          <Suspense fallback={null}>
            <RemotePairingScreen
              initialError={remoteRevokedMessage}
              onPaired={handleRemotePaired}
            />
          </Suspense>
        </ErrorBoundary>
      )
    }

    if (remoteSession.connection_error) {
      return (
        <div
          data-testid="remote-connecting-screen"
          className="min-h-screen bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100 flex items-center justify-center p-4"
        >
          <div className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-sm p-6 sm:p-8 space-y-4 text-center">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-white">
              Connecting to your computer...
            </h1>
            <p className="text-sm text-slate-600 dark:text-slate-400">
              Your computer is taking longer than usual to respond. Check that Tailscale is connected and your computer is awake, then try again.
            </p>
            <div className="flex flex-col gap-2 pt-1">
              <button
                type="button"
                onClick={() => void checkRemoteAndHydrate()}
                className="w-full min-h-[44px] rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Try again
              </button>
              <button
                type="button"
                onClick={() => void handleSwitchMac()}
                className="w-full min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-100 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Switch computer
              </button>
              <button
                type="button"
                onClick={() => enterDemoMode()}
                className="w-full min-h-[44px] rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Try Demo Mode
              </button>
            </div>
          </div>
        </div>
      )
    }

    if (remoteSession.incompatible === 'mac_outdated' || remoteSession.incompatible === 'app_outdated') {
      const isMacOutdated = remoteSession.incompatible === 'mac_outdated'
      return (
        <div
          data-testid="remote-incompatible-screen"
          className="min-h-screen bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100 flex items-center justify-center p-4"
        >
          <div className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-sm p-6 sm:p-8 space-y-4 text-center">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-white">
              {isMacOutdated ? 'Update yourOS on your computer' : 'Update this app'}
            </h1>
            <p className="text-sm text-slate-600 dark:text-slate-400">
              {isMacOutdated
                ? 'Your computer is running an older version of yourOS that does not match this iOS app yet. Update yourOS on your computer, then try connecting again.'
                : 'Your computer is running a newer version of yourOS. Update this app from the App Store to stay connected.'}
            </p>
            <div className="flex flex-col gap-2 pt-1">
              <button
                type="button"
                onClick={() => void checkRemoteAndHydrate()}
                className="w-full min-h-[44px] rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Try again
              </button>
              <button
                type="button"
                onClick={() => void handleSwitchMac()}
                className="w-full min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-100 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Switch computer
              </button>
              <button
                type="button"
                onClick={() => enterDemoMode()}
                className="w-full min-h-[44px] rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Try Demo Mode
              </button>
            </div>
          </div>
        </div>
      )
    }

    if (remoteSession.enabled === false) {
      return (
        <div
          data-testid="remote-access-disabled-screen"
          className="min-h-screen bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100 flex items-center justify-center p-4"
        >
          <div className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-sm p-6 sm:p-8 space-y-4 text-center">
            <h1 className="text-xl font-semibold text-slate-900 dark:text-white">
              Phone access is turned off on your computer
            </h1>
            <p className="text-sm text-slate-600 dark:text-slate-400">
              Open yourOS Settings on your computer and turn on Phone &amp; iPad Access to reconnect from this device.
            </p>
            <div className="flex flex-col gap-2 pt-1">
              <button
                type="button"
                onClick={() => void checkRemoteAndHydrate()}
                className="w-full min-h-[44px] rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Check again
              </button>
              <button
                type="button"
                onClick={() => void handleSwitchMac()}
                className="w-full min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-100 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Switch computer
              </button>
              <button
                type="button"
                onClick={() => enterDemoMode()}
                className="w-full min-h-[44px] rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 text-sm font-medium px-4 py-2.5 transition-colors cursor-pointer"
              >
                Try Demo Mode
              </button>
            </div>
          </div>
        </div>
      )
    }

    if (!remoteSession.authenticated || remoteSession.paired === false) {
      return (
        <ErrorBoundary>
          <Suspense fallback={null}>
            <RemotePairingScreen
              initialError={remoteRevokedMessage}
              onPaired={handleRemotePaired}
            />
          </Suspense>
        </ErrorBoundary>
      )
    }
  }

  // Wait for hydration BEFORE deciding whether to show the wizard. The
  // server is the source of truth for onboarded; localStorage is just a
  // cache that can drift (especially after an admin reset). If we read
  // onboarded from localStorage here, a user whose server was reset
  // would still see the main UI because her LocalStorage still says
  // true. Blocking on hydration guarantees the wizard appears after
  // a reset without requiring a DevTools LocalStorage purge.
  //
  // Hydration always resolves quickly: hydrateFromServer sets
  // hydrated=true both on success AND on fetch error (see
  // stores/app.ts), so an unreachable backend falls through to
  // localStorage within the same tick instead of hanging here.
  //
  // →2687: a failed first fetch is not final. The store keeps retrying
  // in the background with growing delays and applies the server's
  // answer whenever it lands. Because this component subscribes to
  // onboarded, a late "onboarded=true" dismisses the wizard below and
  // mounts the real app without a reload.
  if (!hydrated) {
    // Render a minimal loading screen instead of a blank page so the user
    // sees something during the brief server hydration window after hard
    // reload. Uses inline styles to avoid any CSS load dependency.
    return (
      <div
        role="status"
        aria-live="polite"
        style={{
          position: 'fixed',
          inset: 0,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: bootBg,
          color: bootText,
          fontFamily:
            '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
          fontSize: 14,
          letterSpacing: 0.3,
        }}
      >
        Loading {instanceName}...
      </div>
    )
  }

  // Post-hydration: server truth now in the store. Show the wizard if
  // onboarded is still false after the fetch landed, while still letting
  // /privacy and /about render directly when clicked from the wizard.
  if (!onboarded) {
    // Wrapped so a wizard render crash shows a recoverable error card
    // instead of blanking the whole app (the wizard renders above the
    // route-level boundary, so without this a throw = white screen).
    return (
      <BrowserRouter key="pre-onboard">
        <ErrorBoundary>
          <Suspense fallback={null}>
            <Routes>
              <Route path="/pair" element={<RemotePairingScreen onPaired={() => { clearCachedChatHistory(); window.location.href = '/' }} />} />
              <Route path="/privacy" element={<PrivacyPolicy />} />
              <Route path="/about" element={<AboutYourOS />} />
              <Route path="*" element={<OnboardingWizard />} />
            </Routes>
          </Suspense>
        </ErrorBoundary>
      </BrowserRouter>
    )
  }

  const expiringSoonDays =
    !demoActive && remoteSession?.is_remote && remoteSession.authenticated
      ? getExpiringSoonDays(remoteSession.expires_at)
      : null

  return (
    <>
      {demoActive && <DemoModeBanner onPairMac={handleDemoPairMac} />}
      {expiringSoonDays !== null && !expiryNoticeDismissed && (
        <div
          role="status"
          data-testid="pairing-expiry-notice"
          className="fixed top-[calc(env(safe-area-inset-top,0px)+0.35rem)] left-1/2 -translate-x-1/2 z-[70] max-w-[calc(100vw-1.5rem)] shadow-lg rounded-full border border-amber-300 dark:border-amber-700/80 bg-amber-50/95 dark:bg-amber-950/95 backdrop-blur-md text-amber-900 dark:text-amber-100 px-3.5 py-1.5 text-xs flex items-center justify-center gap-2"
        >
          <span className="truncate">
            Your pairing expires in {expiringSoonDays === 1 ? '1 day' : `${expiringSoonDays} days`}. Generate a new pairing code on your computer soon to stay connected.
          </span>
          <button
            type="button"
            onClick={() => setExpiryNoticeDismissed(true)}
            aria-label="Dismiss pairing expiry notice"
            className="shrink-0 inline-flex h-6 w-6 items-center justify-center rounded-full font-semibold text-sm leading-none text-amber-900 dark:text-amber-100 hover:bg-amber-200/70 dark:hover:bg-amber-900/60 transition-colors cursor-pointer"
          >
            ×
          </button>
        </div>
      )}
      <AppFeeds />
      <BrowserRouter key="main-app">
        <NativeNavigateBridge navigateRef={navigateRef} />
        <Suspense fallback={
          <div
            style={{
              position: 'fixed', inset: 0,
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              background: bootBg, color: bootText,
              fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
              fontSize: 14,
            }}
          >
            Loading...
          </div>
        }>
        <Routes>
          <Route path="/pair" element={<RemotePairingScreen onPaired={() => { clearCachedChatHistory(); window.location.href = '/' }} />} />
          <Route path="/approvals/*" element={<Navigate to="/" replace />} />
          {TEAM_MODE_VISIBLE && enterpriseEnabled && (
            <>
              <Route path="share/:token" element={<ShareView />} />
              <Route path="invite/:token" element={<InviteAccept />} />
            </>
          )}
          <Route element={<Layout />}>
            <Route index element={<DefaultHomeRoute />} />
            <Route path="dashboard" element={<Dashboard />} />
            <Route path="chat" element={<div data-testid="chat-page-host" className="h-full" />} />
            <Route path="capture" element={<CaptureDeepLink />} />
          <Route path="tasks" element={<Tasks />} />
          <Route path="timeline" element={<Timeline />} />
          <Route path="activity" element={<Activity />} />
          <Route path="agents" element={<Agents />} />
          <Route path="agentfiles/:name/edit" element={<AgentfileEditor />} />
          <Route path="transcripts" element={<Transcripts />} />
          <Route path="backlog" element={<Backlog />} />
          <Route path="break" element={isNativeIos() ? <Navigate to="/" replace /> : <BreakRoom />} />
          <Route path="arcade" element={<Navigate to={isNativeIos() ? "/" : "/break"} replace />} />
          <Route path="specs" element={<Specs />} />
          <Route path="plans" element={<Specs />} />
          <Route path="specs/import" element={<SpecImport />} />
          <Route path="specs/faq" element={<SpecFaq />} />
          <Route path="projects" element={<Projects />} />
          <Route path="ostk" element={<Navigate to="/activity" replace />} />
          <Route path="sessions" element={<Navigate to="/agents" replace />} />
          {/* Backward compat: /docs redirects to /specs after the rename. */}
          <Route path="docs" element={<DocsRedirect />} />
          {/* /onboarding is not a real route: the wizard renders conditionally
              at the app root when onboarded=false. Redirect here so deep-links
              used in QA, support, and demos always land somewhere valid. */}
          <Route path="onboarding" element={<Navigate to="/" replace />} />
          <Route path="costs" element={<CostTracking />} />
          <Route path="usage" element={<Navigate to="/costs" replace />} />
          <Route path="releases" element={<Releases />} />
          <Route path="adoption" element={<Navigate to="/agents?tab=templates" replace />} />
          <Route path="settings" element={<Settings />} />
          <Route path="settings/rules" element={<SettingsRules />} />
          <Route path="privacy" element={<PrivacyPolicy />} />
          <Route path="about" element={<AboutYourOS />} />
          <Route path="my-setup" element={<MySetup />} />
          <Route path="more" element={<MorePage />} />
          {enterpriseEnabled && (
            <>
              <Route path="executive-summary" element={<ExecutiveSummary />} />
              <Route path="portfolio" element={<PortfolioPage />} />
              <Route path="slack" element={<Slack />} />
              <Route path="jira" element={<Jira />} />
              <Route path="jira/:key" element={<Jira />} />
              <Route path="confluence" element={<Confluence />} />
              <Route path="confluence/:pageId" element={<Confluence />} />
            </>
          )}
          {TEAM_MODE_VISIBLE && enterpriseEnabled && (
            <Route path="admin" element={<AdminLayout />}>
              <Route index element={<AdminOverview />} />
              <Route path="members" element={<AdminMembers />} />
              <Route path="policies" element={<AdminPolicies />} />
              <Route path="audit" element={<AdminAuditTrail />} />
              <Route path="security" element={<AdminSecurity />} />
            </Route>
          )}
          <Route path="*" element={<RouteNotFound />} />
        </Route>
        </Routes>
        </Suspense>
      </BrowserRouter>
    </>
  )
}
