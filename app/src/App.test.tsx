import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import { api } from './lib/api'
import { useAppStore } from './stores/app'
import { useGrantsStore } from './stores/grantsStore'
import { useLocksStore } from './stores/locksStore'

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
    useAppStore.setState({ hydrated: true, onboarded: true, enterpriseEnabled: false } as never)
  })

  afterEach(() => {
    window.history.pushState({}, '', '/')
  })

  it('does not poll /calendar/events unconditionally on boot (root useCalendarFeed removed)', async () => {
    window.history.pushState({}, '', '/')
    render(<App />)
    expect(await screen.findByTestId('page-dashboard')).toBeInTheDocument()
    const getCalls = vi.mocked(api.get).mock.calls.map((c) => c[0])
    expect(getCalls.some((u) => String(u).includes('/calendar/events'))).toBe(false)
  })

  it('renders Core routes (/specs, /tasks, /agents, /transcripts, /break, /projects)', async () => {
    for (const [path, testId] of [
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
    useAppStore.setState({ hydrated: true, onboarded: true, enterpriseEnabled: false } as never)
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
