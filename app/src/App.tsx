import { useEffect, lazy, Suspense, memo } from 'react'
import { BrowserRouter, Routes, Route, Navigate, Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useNotificationStore } from './stores/notifications'
import { Layout } from './components/Layout'
import { ErrorBoundary } from './components/ErrorBoundary'
import { TEAM_MODE_VISIBLE, useAppStore } from './stores/app'
import { useRunningAgentsFeed } from './hooks/useRunningAgentsFeed'
import { useDashboardFeed } from './hooks/useDashboardFeed'
import { useNotificationsFeed } from './hooks/useNotificationsFeed'
import { useGrantsFeed } from './hooks/useGrantsFeed'
import { useLocksFeed } from './hooks/useLocksFeed'
import { useTaskFinishedSound } from './hooks/useTaskFinishedSound'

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
const Sessions = lazy(() => import('./pages/Sessions'))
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
const QuickCaptureModal = lazy(() => import('./components/QuickCaptureModal'))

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
        Back to Mission Control
      </Link>
    </div>
  )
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

  // Pull the latest settings from the server once at app boot so the
  // server is the source of truth. localStorage is only used for the
  // very first paint to avoid a flash of wrong state.
  useEffect(() => {
    hydrateFromServer()
  }, [hydrateFromServer])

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
              <Route path="/pair" element={<RemotePairingScreen onPaired={() => { window.location.href = '/' }} />} />
              <Route path="/privacy" element={<PrivacyPolicy />} />
              <Route path="/about" element={<AboutYourOS />} />
              <Route path="*" element={<OnboardingWizard />} />
            </Routes>
          </Suspense>
        </ErrorBoundary>
      </BrowserRouter>
    )
  }

  return (
    <>
      <AppFeeds />
      <BrowserRouter key="main-app">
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
          <Route path="/pair" element={<RemotePairingScreen onPaired={() => { window.location.href = '/' }} />} />
          {TEAM_MODE_VISIBLE && enterpriseEnabled && (
            <>
              <Route path="share/:token" element={<ShareView />} />
              <Route path="invite/:token" element={<InviteAccept />} />
            </>
          )}
          <Route element={<Layout />}>
            <Route index element={<Dashboard />} />
            <Route path="dashboard" element={<Navigate to="/" replace />} />
            <Route path="capture" element={<CaptureDeepLink />} />
          <Route path="tasks" element={<Tasks />} />
          <Route path="timeline" element={<Timeline />} />
          <Route path="activity" element={<Activity />} />
          <Route path="agents" element={<Agents />} />
          <Route path="agentfiles/:name/edit" element={<AgentfileEditor />} />
          <Route path="transcripts" element={<Transcripts />} />
          <Route path="backlog" element={<Backlog />} />
          <Route path="break" element={<BreakRoom />} />
          <Route path="specs" element={<Specs />} />
          <Route path="specs/import" element={<SpecImport />} />
          <Route path="specs/faq" element={<SpecFaq />} />
          <Route path="projects" element={<Projects />} />
          <Route path="ostk" element={<Navigate to="/activity" replace />} />
          <Route path="sessions" element={<Sessions />} />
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
