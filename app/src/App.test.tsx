import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent, waitFor } from '@testing-library/react'
import { api } from './lib/api'
import { useAppStore, DEFAULT_CORE_NAV_ORDER } from './stores/app'
import { useGrantsStore } from './stores/grantsStore'
import { useLocksStore } from './stores/locksStore'
import { enterDemoMode, exitDemoMode } from './lib/demoMode'

const mockIsNativeIos = vi.hoisted(() => vi.fn(() => false))
const mockHydrateNativeAuth = vi.hoisted(() =>
  vi.fn(async () => ({ origin: null as string | null, token: null as string | null })),
)
const mockFetchRemoteSession = vi.hoisted(() => vi.fn())
const mockApiFetch = vi.hoisted(() => vi.fn())
const mockRegisterNativeApnsPush = vi.hoisted(() =>
  vi.fn(async () => ({ ok: true })),
)
const mockUnregisterNativeApnsPush = vi.hoisted(() => vi.fn(async () => {}))
const mockIsNativePushOptedOut = vi.hoisted(() => vi.fn(async () => false))
const mockClearAllRemoteClientState = vi.hoisted(() => vi.fn(async () => {}))

vi.mock('./lib/serverOrigin', async () => {
  const actual = await vi.importActual<typeof import('./lib/serverOrigin')>('./lib/serverOrigin')
  return {
    ...actual,
    isNativeIos: () => mockIsNativeIos(),
    hydrateNativeAuth: () => mockHydrateNativeAuth(),
  }
})

vi.mock('./lib/remoteCsrf', async () => {
  const actual = await vi.importActual<typeof import('./lib/remoteCsrf')>('./lib/remoteCsrf')
  return {
    ...actual,
    fetchRemoteSession: (...args: unknown[]) =>
      mockFetchRemoteSession.getMockImplementation()
        ? mockFetchRemoteSession(...args)
        : actual.fetchRemoteSession(...(args as [number?])),
    apiFetch: (...args: unknown[]) =>
      mockApiFetch.getMockImplementation()
        ? mockApiFetch(...args)
        : actual.apiFetch(...(args as [string, RequestInit?])),
  }
})

vi.mock('./lib/nativeBridge', async () => {
  const actual = await vi.importActual<typeof import('./lib/nativeBridge')>('./lib/nativeBridge')
  return {
    ...actual,
    registerNativeApnsPush: (opts: Parameters<typeof actual.registerNativeApnsPush>[0]) =>
      mockRegisterNativeApnsPush(opts),
    unregisterNativeApnsPush: (fn: Parameters<typeof actual.unregisterNativeApnsPush>[0]) =>
      mockUnregisterNativeApnsPush(fn),
    isNativePushOptedOut: () => mockIsNativePushOptedOut(),
  }
})

vi.mock('./lib/remoteSessionCleanup', async () => {
  const actual = await vi.importActual<typeof import('./lib/remoteSessionCleanup')>(
    './lib/remoteSessionCleanup',
  )
  return {
    ...actual,
    clearAllRemoteClientState: () => mockClearAllRemoteClientState(),
    clearRemoteSessionData: () => mockClearAllRemoteClientState(),
  }
})

vi.mock('./lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('./pages/Dashboard', () => ({ default: () => <div data-testid="page-dashboard" /> }))
vi.mock('./pages/Tasks', () => ({ default: () => <div data-testid="page-tasks" /> }))
vi.mock('./pages/Timeline', () => ({ default: () => <div /> }))
vi.mock('./pages/Agents', () => ({ default: () => <div data-testid="page-agents" /> }))
vi.mock('./pages/Settings', () => ({ default: () => <div /> }))
vi.mock('./pages/Transcripts', () => ({ default: () => <div data-testid="page-transcripts" /> }))
vi.mock('./pages/Activity', () => ({ default: () => <div data-testid="page-activity" /> }))
vi.mock('./pages/CostTracking', () => ({ default: () => <div /> }))
vi.mock('./pages/Specs', () => ({ default: () => <div data-testid="page-specs" /> }))
vi.mock('./pages/BreakRoom', () => ({ default: () => <div data-testid="page-break" /> }))
vi.mock('./pages/Projects', () => ({ default: () => <div data-testid="page-projects" /> }))
vi.mock('./pages/DocsRedirect', () => ({ default: () => <div /> }))
vi.mock('./pages/Slack', () => ({ default: () => <div data-testid="page-slack" /> }))
vi.mock('./pages/Jira', () => ({ default: () => <div data-testid="page-jira" /> }))
vi.mock('./pages/Confluence', () => ({ default: () => <div data-testid="page-confluence" /> }))
vi.mock('./pages/PortfolioPage', () => ({ default: () => <div data-testid="page-portfolio" /> }))
vi.mock('./pages/ExecutiveSummary', () => ({ default: () => <div data-testid="page-exec-summary" /> }))
vi.mock('./pages/Releases', () => ({ default: () => <div /> }))
vi.mock('./pages/ShareView', () => ({ default: () => <div data-testid="page-share" /> }))
vi.mock('./pages/InviteAccept', () => ({ default: () => <div data-testid="page-invite" /> }))
vi.mock('./pages/PrivacyPolicy', () => ({ default: () => <div /> }))
vi.mock('./pages/AboutYourOS', () => ({ default: () => <div /> }))
vi.mock('./pages/admin/Overview', () => ({ default: () => <div data-testid="page-admin-overview" /> }))
vi.mock('./pages/admin/Members', () => ({ default: () => <div /> }))
vi.mock('./pages/admin/Policies', () => ({ default: () => <div /> }))
vi.mock('./pages/admin/AuditTrail', () => ({ default: () => <div /> }))
vi.mock('./pages/admin/Security', () => ({ default: () => <div /> }))
vi.mock('./components/OnboardingWizard', () => ({ default: () => <div data-testid="onboarding" /> }))
vi.mock('./components/Layout', async () => {
  const { Outlet } = await import('react-router-dom')
  const { Footer } = await import('./components/Footer')
  return { Layout: () => <><Outlet /><Footer /></> }
})
vi.mock('./components/AdminLayout', async () => {
  const { Outlet } = await import('react-router-dom')
  return { default: () => <Outlet /> }
})

import App from './App'

describe('App routing', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({
      hydrated: true,
      onboarded: true,
      enterpriseEnabled: false,
      coreNavOrder: [...DEFAULT_CORE_NAV_ORDER],
    } as never)
  })

  afterEach(() => {
    window.history.pushState({}, '', '/')
    useAppStore.setState({ coreNavOrder: [...DEFAULT_CORE_NAV_ORDER] })
  })

  it('does not poll /calendar/events unconditionally on boot (root useCalendarFeed removed)', async () => {
    window.history.pushState({}, '', '/')
    render(<App />)
    expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()
    const getCalls = vi.mocked(api.get).mock.calls.map((c) => c[0])
    expect(getCalls.some((u) => String(u).includes('/calendar/events'))).toBe(false)
  })

  it('renders Core routes (/chat, /specs, /tasks, /agents, /transcripts, /break, /projects)', async () => {
    for (const [path, testId] of [
      ['/chat', 'chat-page-host'],
      ['/specs', 'page-specs'],
      ['/tasks', 'page-tasks'],
      ['/agents', 'page-agents'],
      ['/transcripts', 'page-transcripts'],
      ['/break', 'page-break'],
      ['/projects', 'page-projects'],
    ] as const) {
      window.history.pushState({}, '', path)
      const { unmount } = render(<App />)
      expect(await screen.findByTestId(testId)).toBeInTheDocument()
      unmount()
    }
  })

  it('redirects retired /sessions route cleanly to /agents', async () => {
    window.history.pushState({}, '', '/sessions')
    render(<App />)
    expect(await screen.findByTestId('page-agents')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/agents')
  })

  it('redirects retired /ostk route cleanly to /activity', async () => {
    window.history.pushState({}, '', '/ostk')
    render(<App />)
    expect(await screen.findByTestId('page-activity')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/activity')
  })

  it('renders 404 route-not-found with Work mode copy when enterpriseEnabled is false', async () => {
    for (const blockedPath of [
      '/admin',
      '/portfolio',
      '/executive-summary',
      '/jira',
      '/confluence',
      '/slack',
      '/gmail',
      '/calendar',
      '/drive',
      '/files',
      '/gems',
      '/workflows',
      '/github',
    ]) {
      window.history.pushState({}, '', blockedPath)
      const { unmount } = render(<App />)
      const notFound = await screen.findByTestId('route-not-found')
      expect(notFound).toBeInTheDocument()
      expect(notFound).toHaveTextContent('This page is unavailable or belongs to optional Work mode.')
      expect(notFound).not.toHaveTextContent('Enterprise and Work Extension')
      expect(screen.queryByTestId('page-admin-overview')).not.toBeInTheDocument()
      unmount()
    }
  })

  it('mounts Work mode routes (/portfolio, /executive-summary, /jira, /confluence, /slack) when enterpriseEnabled is true while keeping Team-only routes (/admin, /share/:token, /invite/:token) 404', async () => {
    useAppStore.setState({ enterpriseEnabled: true } as never)

    for (const [workPath, testId] of [
      ['/portfolio', 'page-portfolio'],
      ['/executive-summary', 'page-exec-summary'],
      ['/jira', 'page-jira'],
      ['/confluence', 'page-confluence'],
      ['/slack', 'page-slack'],
    ] as const) {
      window.history.pushState({}, '', workPath)
      const view = render(<App />)
      expect(await screen.findByTestId(testId)).toBeInTheDocument()
      view.unmount()
    }

    for (const teamOnlyPath of ['/admin', '/share/abc123', '/invite/abc123']) {
      window.history.pushState({}, '', teamOnlyPath)
      const view = render(<App />)
      expect(await screen.findByTestId('route-not-found')).toBeInTheDocument()
      expect(screen.queryByTestId('page-admin-overview')).not.toBeInTheDocument()
      expect(screen.queryByTestId('page-share')).not.toBeInTheDocument()
      expect(screen.queryByTestId('page-invite')).not.toBeInTheDocument()
      view.unmount()
    }
  })

  it('Footer is visible on an authenticated route', async () => {
    window.history.pushState({}, '', '/')
    render(<App />)
    expect(await screen.findByTestId('footer')).toBeInTheDocument()
  })

  it('Footer is not visible on onboarding (OnboardingWizard pre-auth screen)', () => {
    useAppStore.setState({ hydrated: true, onboarded: false })
    render(<App />)
    expect(screen.queryByTestId('footer')).not.toBeInTheDocument()
  })

  it('swaps the wizard for the app the moment onboarded flips to true', () => {
    useAppStore.setState({ hydrated: true, onboarded: false })
    render(<App />)
    expect(screen.getByTestId('onboarding')).toBeInTheDocument()

    act(() => { useAppStore.setState({ onboarded: true }) })

    expect(screen.queryByTestId('onboarding')).not.toBeInTheDocument()
    expect(screen.getByTestId('page-dashboard')).toBeInTheDocument()
  })

  it('strips ?atlassian_connected=true from the URL on mount', async () => {
    window.history.pushState({}, '', '/?atlassian_connected=true')
    render(<App />)
    await Promise.resolve()
    expect(window.location.search).toBe('')
  })

  it('preserves other query params when stripping ?atlassian_connected', async () => {
    window.history.pushState({}, '', '/?keep=this&atlassian_connected=true')
    render(<App />)
    await Promise.resolve()
    expect(window.location.search).toBe('?keep=this')
  })

  it('strips ?auth_error from the URL on mount', async () => {
    window.history.pushState({}, '', '/?auth_error=invalid_state')
    render(<App />)
    await Promise.resolve()
    expect(window.location.search).toBe('')
  })

  it('preserves other query params when stripping ?auth_error', async () => {
    window.history.pushState({}, '', '/?keep=this&auth_error=token_exchange_failed')
    render(<App />)
    await Promise.resolve()
    expect(window.location.search).toBe('?keep=this')
  })

  it('redirects / to the top coreNavOrder route when non-Dashboard is first, while /dashboard still opens Dashboard', async () => {
    useAppStore.setState({ coreNavOrder: ['/chat', '/', '/specs', '/tasks', '/agents'] } as never)

    window.history.pushState({}, '', '/')
    const firstRender = render(<App />)
    expect(await screen.findByTestId('chat-page-host')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/chat')
    firstRender.unmount()

    window.history.pushState({}, '', '/dashboard')
    render(<App />)
    expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/dashboard')
  })
})

// →3191: the Agents page reads grantsStore and locksStore, but the feeds
// that fill them were never mounted, so both stayed empty forever. The app
// shell now starts each feed exactly once.
class FakeSocket {
  static instances: FakeSocket[] = []
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  readyState = 0
  url: string
  onopen: ((ev: unknown) => void) | null = null
  onclose: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  constructor(url: string) {
    this.url = url
    FakeSocket.instances.push(this)
  }
  send() {}
  close() { this.readyState = 3 }
  open() { this.readyState = 1; this.onopen?.({}) }
  emit(payload: unknown) { this.onmessage?.({ data: JSON.stringify(payload) }) }
}

describe('App live grants and locks feeds (→3191)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    FakeSocket.instances = []
    vi.stubGlobal('WebSocket', FakeSocket)
    useAppStore.setState({
      hydrated: true,
      onboarded: true,
      enterpriseEnabled: false,
      coreNavOrder: [...DEFAULT_CORE_NAV_ORDER],
    } as never)
    useGrantsStore.setState({ grants: [], connected: false })
    useLocksStore.setState({ locks: [], wsConnected: false })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    window.history.pushState({}, '', '/')
  })

  const socketsFor = (path: string) => FakeSocket.instances.filter((s) => s.url.endsWith(path))

  it('opens one grants feed and one locks feed and fills both stores', async () => {
    render(<App />)
    await screen.findByTestId('page-dashboard')

    const grants = socketsFor('/api/ws/grants/state')
    const locks = socketsFor('/api/ws/locks/state')
    expect(grants).toHaveLength(1)
    expect(locks).toHaveLength(1)

    act(() => {
      grants[0].open()
      locks[0].open()
    })
    expect(useGrantsStore.getState().connected).toBe(true)
    expect(useLocksStore.getState().wsConnected).toBe(true)

    act(() => {
      grants[0].emit({
        type: 'snapshot',
        grants: [{ id: 'g1', agent: 'agent-1', type: 'fs', target: '/tmp', status: 'pending', requested_at: '2026-12-06T00:00:00Z' }],
      })
      locks[0].emit({ type: 'snapshot', locks: [{ name: 'app/src/x.ts', holder: 'agent-1' }] })
    })

    expect(useGrantsStore.getState().grants.map((g) => g.id)).toEqual(['g1'])
    expect(useLocksStore.getState().locks.map((l) => l.name)).toEqual(['app/src/x.ts'])
  })
})

describe('App native iOS boot, compatibility, Demo Mode, expiry notice, and APNs push', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    exitDemoMode()
    mockIsNativeIos.mockReturnValue(false)
    mockHydrateNativeAuth.mockResolvedValue({ origin: null, token: null })
    mockFetchRemoteSession.mockReset()
    mockApiFetch.mockReset()
    mockRegisterNativeApnsPush.mockResolvedValue({ ok: true })
    mockUnregisterNativeApnsPush.mockResolvedValue(undefined)
    mockIsNativePushOptedOut.mockResolvedValue(false)
    mockClearAllRemoteClientState.mockResolvedValue(undefined)
    localStorage.clear()
    useAppStore.setState({
      hydrated: true,
      onboarded: true,
      enterpriseEnabled: false,
      chatOpen: false,
      coreNavOrder: [...DEFAULT_CORE_NAV_ORDER],
    } as never)
  })

  afterEach(() => {
    exitDemoMode()
    mockFetchRemoteSession.mockReset()
    mockApiFetch.mockReset()
    window.history.pushState({}, '', '/')
  })

  it('calls hydrateNativeAuth() BEFORE fetchRemoteSession() on native iOS boot and routes straight to RemotePairingScreen when unconfigured', async () => {
    mockIsNativeIos.mockReturnValue(true)
    const callOrder: string[] = []
    mockHydrateNativeAuth.mockImplementation(async () => {
      callOrder.push('hydrateNativeAuth')
      return { origin: null, token: null }
    })
    mockFetchRemoteSession.mockImplementation(async () => {
      callOrder.push('fetchRemoteSession')
      return {
        is_remote: true,
        remote: true,
        authenticated: false,
        paired: false,
        enabled: true,
        unconfigured: true,
      }
    })

    render(<App />)

    expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()
    expect(screen.queryByTestId('remote-connecting-screen')).not.toBeInTheDocument()
    expect(callOrder).toEqual(['hydrateNativeAuth', 'fetchRemoteSession'])
  })

  it('shows Switch computer and Try Demo Mode buttons on connection_error screen and dispatches youros-session-switch on Switch computer', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: false,
      paired: false,
      enabled: true,
      connection_error: true,
    })

    const switchListener = vi.fn()
    window.addEventListener('youros-session-switch', switchListener)

    try {
      render(<App />)

      expect(await screen.findByTestId('remote-connecting-screen')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Switch computer' })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Try Demo Mode' })).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Switch computer' }))

      expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()
      expect(mockClearAllRemoteClientState).toHaveBeenCalledTimes(1)
      expect(switchListener).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener('youros-session-switch', switchListener)
    }
  })

  it('shows plain-English incompatibility screens for mac_outdated and app_outdated', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      incompatible: 'mac_outdated',
    })

    const { unmount } = render(<App />)
    const macScreen = await screen.findByTestId('remote-incompatible-screen')
    expect(macScreen).toHaveTextContent('Update yourOS on your computer')
    expect(screen.getByRole('button', { name: 'Switch computer' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try Demo Mode' })).toBeInTheDocument()
    unmount()

    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      incompatible: 'app_outdated',
    })

    render(<App />)
    const appScreen = await screen.findByTestId('remote-incompatible-screen')
    expect(appScreen).toHaveTextContent('Update this app')
    expect(appScreen).toHaveTextContent(/App Store/i)
  })

  it('shows a gentle dismissible pairing expiry notice when expires_at is within 3 days', async () => {
    const twoDaysFromNow = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString()
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      permission: 'control',
      device_id: 'dev-expiring',
      expires_at: twoDaysFromNow,
      incompatible: null,
    })

    render(<App />)

    const notice = await screen.findByTestId('pairing-expiry-notice')
    expect(notice).toHaveTextContent(/expires/i)

    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByTestId('pairing-expiry-notice')).not.toBeInTheDocument()
  })

  it('mounts DemoModeBanner when entering Demo Mode and returns to Pairing on Pair your computer', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockFetchRemoteSession.mockImplementation(async () => ({
      is_remote: true,
      remote: true,
      authenticated: false,
      paired: false,
      enabled: true,
      unconfigured: true,
    }))

    const switchListener = vi.fn()
    window.addEventListener('youros-session-switch', switchListener)

    try {
      render(<App />)
      expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()

      act(() => {
        enterDemoMode()
      })

      expect(await screen.findByTestId('demo-mode-banner')).toBeInTheDocument()
      expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()

      fireEvent.click(screen.getByTestId('demo-mode-pair-button'))

      expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()
      expect(screen.queryByTestId('demo-mode-banner')).not.toBeInTheDocument()
      expect(switchListener).toHaveBeenCalled()
    } finally {
      window.removeEventListener('youros-session-switch', switchListener)
    }
  })

  it('registers native APNs push when paired as control or interact on native iOS, and opens chat on notification tap', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockApiFetch.mockResolvedValue(new Response(JSON.stringify({ result: 'ok' }), { status: 200 }))
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      permission: 'interact',
      device_id: 'dev-ios-push',
      incompatible: null,
    })

    render(<App />)
    expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()

    await waitFor(() => {
      expect(mockRegisterNativeApnsPush).toHaveBeenCalledTimes(1)
    })

    const opts = mockRegisterNativeApnsPush.mock.calls[0][0] as {
      registerWithMac: (payload: { apns_token: string; relay_token: string; environment: 'sandbox' | 'production' }) => Promise<void>
      onNotificationTap?: (eventType: string) => void
    }

    await opts.registerWithMac({
      apns_token: 'abc123',
      relay_token: 'relay-xyz',
      environment: 'production',
    })
    expect(mockApiFetch).toHaveBeenCalledWith(
      '/api/push/register-apns',
      expect.objectContaining({
        method: 'POST',
      }),
    )

    act(() => {
      opts.onNotificationTap?.('approval_needed')
    })
    expect(useAppStore.getState().chatOpen).toBe(true)
  })

  it('does not register native APNs push when paired as view-only on native iOS', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      permission: 'view',
      device_id: 'dev-ios-view',
      incompatible: null,
    })

    render(<App />)
    expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()
    await Promise.resolve()
    expect(mockRegisterNativeApnsPush).not.toHaveBeenCalled()
  })

  it('renders DemoModeBanner and pairing-expiry-notice as fixed z-[70] overlays above TopBar and ChatPanel', async () => {
    const twoDaysFromNow = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString()
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      permission: 'control',
      device_id: 'dev-overlay',
      expires_at: twoDaysFromNow,
      incompatible: null,
    })

    const { unmount } = render(<App />)
    const expiryBanner = await screen.findByTestId('pairing-expiry-notice')
    expect(expiryBanner.className).toContain('fixed')
    expect(expiryBanner.className).toContain('z-[70]')
    expect(screen.getByRole('button', { name: /dismiss/i })).toHaveTextContent('×')
    unmount()

    act(() => {
      enterDemoMode()
    })
    render(<App />)
    const demoBanner = await screen.findByTestId('demo-mode-banner')
    expect(demoBanner.className).toContain('fixed')
    expect(demoBanner.className).toContain('z-[70]')
    expect(screen.getByTestId('demo-mode-pair-button')).toBeInTheDocument()
  })

  it('shows Keychain recovery screen when hydrateNativeAuth throws or returns keychainError instead of stalling on Loading', async () => {
    mockIsNativeIos.mockReturnValue(true)
    useAppStore.setState({ hydrated: false, onboarded: false } as never)
    mockHydrateNativeAuth.mockRejectedValueOnce(new Error('errSecInteractionNotAllowed'))

    const { unmount } = render(<App />)
    const screenEl = await screen.findByTestId('keychain-error-screen')
    expect(screenEl).toHaveTextContent('Could not read your saved computer connection')
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pair a computer' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try Demo Mode' })).toBeInTheDocument()

    // Clicking Pair a computer recovers cleanly to RemotePairingScreen
    fireEvent.click(screen.getByRole('button', { name: 'Pair a computer' }))
    expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()
    unmount()

    // Also handles keychainError field returned from hydrateNativeAuth()
    mockHydrateNativeAuth.mockResolvedValueOnce({
      origin: null,
      token: null,
      keychainError: 'Keychain locked',
    } as never)
    render(<App />)
    expect(await screen.findByTestId('keychain-error-screen')).toHaveTextContent(
      'Could not read your saved computer connection',
    )
  })

  it('does NOT auto-open mobile ChatPanel when booting with view-only permission', async () => {
    const prevWidth = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 390 })
    try {
      mockIsNativeIos.mockReturnValue(true)
      mockFetchRemoteSession.mockResolvedValue({
        is_remote: true,
        remote: true,
        authenticated: true,
        paired: true,
        enabled: true,
        permission: 'view',
        device_id: 'dev-view-mobile',
        incompatible: null,
      })

      render(<App />)
      expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()
      expect(useAppStore.getState().chatOpen).toBe(false)
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: prevWidth })
    }
  })

  it('calls POST /api/remote-access/logout, unregisters APNs, and clears per-host chat caches on Switch computer', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockApiFetch.mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }))
    localStorage.setItem('myos-chat-messages', JSON.stringify([{ id: '1', role: 'user', content: 'old' }]))
    localStorage.setItem(
      'myos-chat-messages:https://mac-a.tail1234.ts.net',
      JSON.stringify({ origin: 'https://mac-a.tail1234.ts.net', messages: [{ id: '2', role: 'user', content: 'mac A secret' }] }),
    )
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: false,
      paired: false,
      enabled: true,
      connection_error: true,
    })

    render(<App />)
    expect(await screen.findByTestId('remote-connecting-screen')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Switch computer' }))

    expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()
    expect(mockUnregisterNativeApnsPush).toHaveBeenCalledTimes(1)
    expect(mockApiFetch).toHaveBeenCalledWith(
      '/api/remote-access/logout',
      expect.objectContaining({ method: 'POST' }),
    )
    expect(localStorage.getItem('myos-chat-messages')).toBeNull()
    expect(localStorage.getItem('myos-chat-messages:https://mac-a.tail1234.ts.net')).toBeNull()
    expect(mockClearAllRemoteClientState).toHaveBeenCalledTimes(1)
  })

  it('skips auto-registering APNs push on boot when isNativePushOptedOut() is true', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockIsNativePushOptedOut.mockResolvedValue(true)
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      permission: 'control',
      device_id: 'dev-opted-out',
      incompatible: null,
    })

    render(<App />)
    expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()
    await waitFor(() => {
      expect(mockIsNativePushOptedOut).toHaveBeenCalled()
    })
    expect(mockRegisterNativeApnsPush).not.toHaveBeenCalled()
  })

  it('clears cached per-Mac chat history when expired session returns to Pairing or leaving Demo Mode', async () => {
    mockIsNativeIos.mockReturnValue(true)
    localStorage.setItem(
      'myos-chat-messages:https://mac-a.tail1234.ts.net',
      JSON.stringify({ origin: 'https://mac-a.tail1234.ts.net', messages: [{ id: '1', role: 'user', content: 'Mac A' }] }),
    )
    mockFetchRemoteSession.mockResolvedValue({
      is_remote: true,
      remote: true,
      authenticated: false,
      paired: false,
      enabled: true,
    })

    const { unmount } = render(<App />)
    expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()
    expect(localStorage.getItem('myos-chat-messages:https://mac-a.tail1234.ts.net')).toBeNull()
    unmount()

    // Leaving Demo Mode for Pairing also clears any stale chat cache
    localStorage.setItem(
      'myos-chat-messages:https://mac-b.tail5678.ts.net',
      JSON.stringify({ origin: 'https://mac-b.tail5678.ts.net', messages: [{ id: '2', role: 'user', content: 'Mac B' }] }),
    )
    act(() => {
      enterDemoMode()
    })
    render(<App />)
    expect(await screen.findByTestId('demo-mode-banner')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('demo-mode-pair-button'))
    expect(await screen.findByTestId('remote-pairing-screen')).toBeInTheDocument()
    expect(localStorage.getItem('myos-chat-messages:https://mac-b.tail5678.ts.net')).toBeNull()
  })

  it('redirects /break and /arcade back to / when running on native iOS', async () => {
    mockIsNativeIos.mockReturnValue(true)
    enterDemoMode()
    try {
      for (const path of ['/break', '/arcade']) {
        window.history.pushState({}, '', path)
        const { unmount } = render(<App />)
        expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()
        expect(screen.queryByTestId('page-break')).not.toBeInTheDocument()
        expect(window.location.pathname).toBe('/')
        unmount()
      }
    } finally {
      exitDemoMode()
      mockIsNativeIos.mockReturnValue(false)
    }
  })
})
