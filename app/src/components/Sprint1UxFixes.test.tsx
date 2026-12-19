import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// Mock api so no real network requests leave the test runner
vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
  ApiError: class MockApiError extends Error {
    response: { status: number; data: { detail?: string } }
    constructor(status: number, detail?: string) {
      super(detail || `HTTP ${status}`)
      this.response = { status, data: { detail } }
    }
  },
}))

vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: vi.fn().mockReturnValue(false),
  isSubscribed: vi.fn().mockResolvedValue(false),
  subscribe: vi.fn().mockResolvedValue(false),
  unsubscribe: vi.fn().mockResolvedValue(false),
}))

import { api } from '../lib/api'
import { useAppStore } from '../stores/app'
import OnboardingWizard from './OnboardingWizard'
import TopBar from './TopBar'
import { Layout } from './Layout'
import { ChatPanel } from './ChatPanel'
import { deriveRepoBasename } from './RepoSwitcher'
import GuidedTour from './GuidedTour'
import Dashboard from '../pages/Dashboard'
import Settings from '../pages/Settings'
import App from '../App'

function setViewportWidth(width: number) {
  Object.defineProperty(window, 'innerWidth', {
    writable: true,
    configurable: true,
    value: width,
  })
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('min-width: 1024px') ? width >= 1024 : true,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  })
}

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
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
    FakeWebSocket.instances.push(this)
  }
  send() {}
  close() { this.readyState = 3 }
}

describe('Sprint 1 UX fixes - OnboardingWizard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    window.history.replaceState({}, '', '/settings')
    setViewportWidth(1280)
    useAppStore.setState({
      hydrated: true,
      onboarded: false,
      enterpriseEnabled: false,
      osName: 'yourOS',
      darkMode: false,
      defaultChatModel: 'claude',
      instanceMode: 'personal',
      orgName: '',
      useOstkTerms: false,
    })
    vi.mocked(api.get).mockResolvedValue({})
    vi.mocked(api.post).mockResolvedValue({})
    vi.mocked(api.patch).mockResolvedValue({})
  })

  it('dismissWizard rewrites URL to "/" instead of "/dashboard"', () => {
    render(<OnboardingWizard />)
    fireEvent.click(screen.getByTestId('onboarding-close-btn'))
    fireEvent.click(screen.getByTestId('exit-confirm-btn'))
    expect(window.location.pathname).toBe('/')
    expect(useAppStore.getState().onboarded).toBe(true)
  })

  it('never shows "Connected via Gemini" under the Anthropic tab for Gemini-only users', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/providers/detect') {
        return Promise.resolve({ claude_code: false, anthropic_key: false, gemini_key: true })
      }
      return Promise.resolve({})
    })
    render(<OnboardingWizard />)
    await waitFor(() => expect(screen.getByTestId('already-connected-badge')).toHaveTextContent('Gemini'))

    // Explicitly switch to Anthropic tab
    fireEvent.click(screen.getByTestId('provider-Anthropic'))
    expect(screen.queryByTestId('anthropic-connected-status')).not.toBeInTheDocument()
    expect(screen.getByTestId('use-claude-subscription')).toBeInTheDocument()
  })

  it('uses scroll-safe flex-col outer layout, my-auto inner card, and solid/blurred privacy footer', () => {
    render(<OnboardingWizard />)
    const outer = screen.getByTestId('onboarding-wizard')
    expect(outer.className).toContain('flex-col')
    expect(outer.className).not.toContain('items-center')
    expect(outer.className).not.toContain('justify-center')

    const privacyLink = screen.getByTestId('onboarding-privacy-link')
    const privacyBar = privacyLink.closest('div')
    expect(privacyBar?.className).toContain('bg-slate-50/95')
    expect(privacyBar?.className).toContain('dark:bg-slate-950/95')
    expect(privacyBar?.className).toContain('backdrop-blur')
  })

  it('does not render Atlassian card or probe /atlassian/status when enterpriseEnabled is false', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/providers/detect') return Promise.resolve({})
      if (path === '/github/status') return Promise.resolve({ connected: false })
      return Promise.resolve({})
    })
    render(<OnboardingWizard />)
    await waitFor(() => expect(screen.getByTestId('onboarding-github-card')).toBeInTheDocument())
    expect(screen.queryByTestId('onboarding-atlassian-card')).not.toBeInTheDocument()
    const calls = vi.mocked(api.get).mock.calls.map(([url]) => url)
    expect(calls).not.toContain('/atlassian/status')
  })

  it('disables Get started while finishing to prevent double-submit', async () => {
    let resolveHook!: (v: unknown) => void
    vi.mocked(api.post).mockImplementation((path: string) => {
      if (path === '/onboarding/enable-myos-hooks') {
        return new Promise((res) => { resolveHook = res })
      }
      return Promise.resolve({})
    })

    render(<OnboardingWizard />)
    fireEvent.click(screen.getByTestId('next-button')) // Connect -> Tracking
    fireEvent.click(screen.getByTestId('tracking-option-everywhere'))
    fireEvent.click(screen.getByTestId('next-button')) // Tracking -> Personalize

    const finishBtn = screen.getByTestId('finish-button')
    fireEvent.click(finishBtn)
    fireEvent.click(finishBtn)

    expect(finishBtn).toBeDisabled()
    const hookCalls = vi.mocked(api.post).mock.calls.filter(([p]) => p === '/onboarding/enable-myos-hooks')
    expect(hookCalls).toHaveLength(1)

    await act(async () => { resolveHook({}) })
    expect(useAppStore.getState().onboarded).toBe(true)
  })

  it('awaits onboarding_step patch before Vertex AI OAuth redirect', async () => {
    let resolvePatch!: (v: unknown) => void
    vi.mocked(api.patch).mockImplementation((path: string) => {
      if (path === '/settings') return new Promise((res) => { resolvePatch = res })
      return Promise.resolve({})
    })
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/secrets/key-status') return Promise.resolve({ google_oauth_available: true })
      return Promise.resolve({})
    })
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)

    render(<OnboardingWizard />)
    fireEvent.click(screen.getByTestId('provider-Google Gemini'))
    const vertexBtn = await screen.findByTestId('vertex-oauth-connect')
    fireEvent.click(vertexBtn)

    // Redirect must NOT fire before patch settles
    expect(openSpy).not.toHaveBeenCalled()

    await act(async () => { resolvePatch({}) })
    await waitFor(() => {
      expect(openSpy).toHaveBeenCalledWith('/api/auth/google', '_self')
    })
    openSpy.mockRestore()
  })

  it('uses plain English for trust warning heading and fallback copy', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/providers/detect') {
        return Promise.resolve({
          claude_code: true,
          ostk_available: true,
          humanfile_valid: false,
          humanfile_warning: null,
        })
      }
      return Promise.resolve({})
    })
    render(<OnboardingWizard />)
    const warning = await screen.findByTestId('humanfile-trust-warning')
    expect(warning.textContent).not.toContain('HUMANFILE signature needs refresh')
    expect(warning.textContent).not.toContain('paused secret injection')
  })
})

describe('Sprint 1 UX fixes - Light mode contrast, reduced motion, and footer', () => {
  it('index.css excludes colored buttons from light-mode .text-white dark override and includes prefers-reduced-motion', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/index.css'), 'utf8')
    expect(css).not.toMatch(/\[data-theme="light"\]\s+\.text-white\s*\{/)
    expect(css).toContain(':not([class*="bg-blue-"])')
    expect(css).toContain(':not([class*="bg-red-"])')
    expect(css).toContain(':not([class*="bg-emerald-"])')
    expect(css).toContain('@media (prefers-reduced-motion: reduce)')
  })

  it('Layout sticky footer wrapper uses light-aware bg-white/95 dark:bg-slate-950/95', () => {
    setViewportWidth(1280)
    useAppStore.setState({ darkMode: false, chatOpen: false })
    render(
      <MemoryRouter>
        <Layout />
      </MemoryRouter>
    )
    const main = document.querySelector('main')
    const stickyFooter = main?.lastElementChild as HTMLElement
    expect(stickyFooter.className).toContain('bg-white/95')
    expect(stickyFooter.className).toContain('dark:bg-slate-950/95')
  })
})

describe('Sprint 1 UX fixes - Mobile chat default, TopBar geometry, ChatPanel docking and copy', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    Element.prototype.scrollIntoView = vi.fn()
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
    setViewportWidth(1280)
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 380,
      sidebarWidth: 280,
      sidebarPosition: 'left',
      useOstkTerms: false,
      osName: 'yourOS',
      darkMode: false,
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('app store defaults chatOpen to false on narrow (< 1024px) viewports', async () => {
    setViewportWidth(768)
    vi.resetModules()
    const mod = await import('../stores/app')
    expect(mod.useAppStore.getState().chatOpen).toBe(false)
    setViewportWidth(1280)
    vi.resetModules()
  })

  it('TopBar positions left/right dynamically from sidebarWidth, sidebarPosition, chatOpen, chatWidth', () => {
    setViewportWidth(1280)
    useAppStore.setState({
      sidebarWidth: 280,
      sidebarPosition: 'left',
      chatOpen: true,
      chatWidth: 360,
    })
    const { rerender } = render(
      <MemoryRouter>
        <TopBar />
      </MemoryRouter>
    )
    const header = document.querySelector('header') as HTMLElement
    expect(header.className).not.toContain('lg:left-56')
    expect(header.style.left).toBe('280px')
    expect(header.style.right).toBe('360px')

    act(() => {
      useAppStore.setState({ sidebarPosition: 'right' })
    })
    rerender(
      <MemoryRouter>
        <TopBar />
      </MemoryRouter>
    )
    expect(header.style.left).toBe('360px')
    expect(header.style.right).toBe('280px')
  })

  it('TopBar adds mobile left padding when < 1024px so menu button does not overlap search bar', () => {
    setViewportWidth(768)
    useAppStore.setState({ sidebarPosition: 'left', chatOpen: false })
    render(
      <MemoryRouter>
        <TopBar />
      </MemoryRouter>
    )
    const header = document.querySelector('header') as HTMLElement
    expect(header.style.left).toBe('0px')
    expect(header.style.right).toBe('0px')
    expect(header.className).toContain('pl-16')
  })

  it('ChatPanel docks on the left when sidebarPosition is right, has aria-label on close button, and says tasks by default', () => {
    useAppStore.setState({ chatOpen: true, sidebarPosition: 'right', useOstkTerms: false })
    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )

    const panel = document.querySelector('[data-tour="chat"]') as HTMLElement
    expect(panel.className).toContain('lg:left-0')
    expect(panel.className).toContain('lg:right-auto')
    expect(panel.className).toContain('lg:border-r')
    expect(panel.className).toContain('lg:border-l-0')

    expect(screen.getByRole('button', { name: 'Close chat' })).toBeInTheDocument()
    expect(screen.getByText('Break this into tasks')).toBeInTheDocument()
    expect(screen.queryByText('Break this into needles')).not.toBeInTheDocument()
  })

  it('ChatPanel uses "Break this into needles" when useOstkTerms is true', () => {
    useAppStore.setState({ chatOpen: true, sidebarPosition: 'left', useOstkTerms: true })
    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )
    expect(screen.getByText('Break this into needles')).toBeInTheDocument()
  })
})

describe('Sprint 1 UX fixes - Plain language copy (no hardcoded torios / needles)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setViewportWidth(1280)
  })

  it('RepoSwitcher fallback basename is "workspace", not "torios"', () => {
    expect(deriveRepoBasename(null)).toBe('workspace')
    expect(deriveRepoBasename('')).toBe('workspace')
    expect(deriveRepoBasename('/')).toBe('workspace')
  })

  it('Settings uses displayOsName instead of hardcoded "torios"', async () => {
    useAppStore.setState({
      osName: 'AtlasOS',
      instanceMode: 'personal',
      orgName: '',
      enterpriseEnabled: false,
      darkMode: false,
      displayOsName: () => 'AtlasOS',
    })
    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )
    expect(screen.getByText('How AtlasOS works')).toBeInTheDocument()
    expect(screen.getByText('AtlasOS saves documents, exports, and attachments here.')).toBeInTheDocument()
    expect(screen.getByText('AtlasOS looks here for your project docs and recent files.')).toBeInTheDocument()
    expect(screen.queryByText(/How torios works/i)).not.toBeInTheDocument()
  })

  it('Dashboard Focus on this first uses "task"/"tasks" by default and "needle"/"needles" when useOstkTerms is true', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/dashboard') {
        return Promise.resolve({
          counts: { open: 1, closed: 0, p0: 0, p1: 1, p2: 0 },
          focus: [],
          recent_tasks: [],
          hay_count: 0,
          ostk_status: 'ok',
        })
      }
      if (path === '/dashboard/compounds') {
        return Promise.resolve({
          top: { id: 't-1', title: 'Ship Sprint 1', blocks_count: 3 },
          all: [{ id: 't-1', title: 'Ship Sprint 1', blocks_count: 3 }],
        })
      }
      if (path === '/dashboard/summary') return Promise.resolve({ bullets: [] })
      if (path === '/dashboard/diff') return Promise.resolve({ files_changed: [], needles_filed: [], audit_events: [], audit_total: 0 })
      if (path === '/briefing') return Promise.resolve({ show: false, briefing: null })
      return Promise.resolve({})
    })

    useAppStore.setState({
      chatOpen: false,
      useOstkTerms: false,
      dashboardWidgets: ['focus_first'],
      enterpriseEnabled: false,
    })

    const { unmount } = render(
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    )
    const card = await screen.findByTestId('widget-focus-first')
    await waitFor(() => {
      expect(card.textContent).toContain('Finishing this unblocks 3 other tasks.')
    })
    unmount()

    useAppStore.setState({ useOstkTerms: true })
    render(
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    )
    const cardOstk = await screen.findByTestId('widget-focus-first')
    await waitFor(() => {
      expect(cardOstk.textContent).toContain('Finishing this unblocks 3 other needles.')
    })
  })

  it('GuidedTour uses "Tasks" / "tasks" by default and "Needles" / "needles" when useOstkTerms is true', () => {
    useAppStore.setState({ useOstkTerms: false })
    const { unmount } = render(
      <MemoryRouter>
        <GuidedTour onComplete={vi.fn()} />
      </MemoryRouter>
    )
    // Step 1 -> Step 2 (Tasks)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.getByRole('heading', { name: 'Tasks' })).toBeInTheDocument()
    expect(screen.getByText(/Add tasks, set priorities/i)).toBeInTheDocument()

    // Step 2 -> 3 -> 4 -> 5 (Agents)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.getByText(/work on tasks for you/i)).toBeInTheDocument()

    // Step 5 -> 6 (Search)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.getByText(/across all your tasks/i)).toBeInTheDocument()
    unmount()

    useAppStore.setState({ useOstkTerms: true })
    render(
      <MemoryRouter>
        <GuidedTour onComplete={vi.fn()} />
      </MemoryRouter>
    )
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.getByRole('heading', { name: 'Needles' })).toBeInTheDocument()
    expect(screen.getByText(/Add needles, set priorities/i)).toBeInTheDocument()
  })
})

describe('Sprint 1 UX fixes - App routing and AppFeeds gating', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
    setViewportWidth(1280)
    window.history.pushState({}, '', '/')
    useAppStore.setState({
      hydrated: true,
      onboarded: false,
      enterpriseEnabled: false,
      osName: 'yourOS',
      darkMode: false,
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    window.history.pushState({}, '', '/')
  })

  it('allows /privacy to render even when onboarded is false', async () => {
    window.history.pushState({}, '', '/privacy')
    render(<App />)
    expect(await screen.findByTestId('privacy-content')).toBeInTheDocument()
    expect(screen.queryByTestId('onboarding-wizard')).not.toBeInTheDocument()
  })

  it('allows /about to render even when onboarded is false', async () => {
    window.history.pushState({}, '', '/about')
    render(<App />)
    expect(await screen.findByTestId('about-hero')).toBeInTheDocument()
    expect(screen.queryByTestId('onboarding-wizard')).not.toBeInTheDocument()
  })

  it('does not mount root WebSocket feeds while onboarded is false', async () => {
    window.history.pushState({}, '', '/')
    render(<App />)
    await screen.findByTestId('onboarding-wizard')
    expect(FakeWebSocket.instances).toHaveLength(0)
  })

  it('redirects /dashboard to "/" when onboarded is true', async () => {
    useAppStore.setState({ hydrated: true, onboarded: true, chatOpen: false, dashboardWidgets: ['todays_focus'] })
    window.history.pushState({}, '', '/dashboard')
    render(<App />)
    await waitFor(() => {
      expect(window.location.pathname).toBe('/')
    })
    expect(screen.queryByTestId('route-not-found')).not.toBeInTheDocument()
  })
})
