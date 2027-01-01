import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import fs from 'node:fs'
import path from 'node:path'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
  ApiTimeoutError: class ApiTimeoutError extends Error {},
}))

vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: () => true,
  isSubscribed: () => Promise.resolve(false),
  subscribe: () => Promise.resolve({ ok: true }),
  unsubscribe: () => Promise.resolve(),
}))

if (!window.matchMedia) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: true,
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

import { api } from '../lib/api'
import { useAppStore, DEFAULT_DASHBOARD_WIDGETS, DEFAULT_FEATURE_TOGGLES } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { _resetSidebarBus } from '../lib/sidebarBus'
import Settings from './Settings'
import { Sidebar } from '../components/Sidebar'
import App from '../App'
import Dashboard from './Dashboard'
import Tasks from './Tasks'
import Agents from './Agents'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)

function setDocumentHidden(hidden: boolean) {
  Object.defineProperty(document, 'hidden', {
    configurable: true,
    get: () => hidden,
  })
}

describe('Sprint 2 Track B: Settings consolidation, visibility, labels, and selectors', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    setDocumentHidden(false)
    useAppStore.setState({
      hydrated: true,
      onboarded: true,
      darkMode: false,
      osName: 'yourOS',
      instanceName: 'yourOS',
      enterpriseEnabled: false,
      enterpriseSaving: false,
      enterpriseRuntimeReady: false,
      features: DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f })),
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/settings') return Promise.resolve({ provider: 'Anthropic' })
      if (url === '/settings/chat-backend-status') {
        return Promise.resolve({ claude_code_available: false, gemini_cli_available: false })
      }
      if (url === '/secrets/key-status') {
        return Promise.resolve({
          google_oauth_available: true,
          google_connected: true,
          anthropic: true,
          gemini: false,
          anthropic_source: 'keychain',
          gemini_source: 'none',
        })
      }
      if (url === '/gemini/status') {
        return Promise.resolve({ available: false, email: null, api_error: null })
      }
      if (url === '/github/status') return Promise.resolve({ connected: true })
      if (url === '/atlassian/status') return Promise.resolve({ connected: true, email: 'alex@acme.com' })
      if (url === '/memory') return Promise.resolve({ content: '- Prefers plain language' })
      if (url === '/memory/user/overflow-status') {
        return Promise.resolve({ overflowed: false, reason: '', kb: 1, lines: 1, total_kb: 1, hard_cap: false })
      }
      return Promise.resolve({})
    })
  })

  it('consolidates AI Accounts into a single card without misleading Always connected copy', async () => {
    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByTestId('ai-accounts-card')).toBeInTheDocument()
    })

    const aiAccountsHeadings = screen.getAllByRole('heading', { name: 'AI Accounts' })
    expect(aiAccountsHeadings).toHaveLength(1)
    expect(screen.queryByText(/Always connected/i)).not.toBeInTheDocument()
    expect(screen.getByTestId('ai-accounts-card')).toHaveTextContent(/Key available/i)
  })

  it('has a single unified AI Instructions h2 with no separate AI behavior or Memory h2', () => {
    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )

    fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))
    const aiInstructionsHeadings = screen.getAllByRole('heading', { name: 'AI Instructions' })
    expect(aiInstructionsHeadings).toHaveLength(1)
    expect(screen.queryByRole('heading', { name: 'AI behavior' })).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Memory' })).not.toBeInTheDocument()
  })

  it('shows the Memory editor inside Preferences (not unconditionally hidden)', async () => {
    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )

    fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))
    await waitFor(() => {
      expect(screen.getByTestId('memory-editor')).toHaveValue('- Prefers plain language')
    })

    const editor = screen.getByTestId('memory-editor')
    let node: HTMLElement | null = editor
    while (node) {
      expect(node.className).not.toContain('hidden')
      node = node.parentElement
    }
  })

  it('renders a Sidebar Features toggle list in Preferences that re-enables hidden sidebar pages', () => {
    useAppStore.setState({
      features: DEFAULT_FEATURE_TOGGLES.map((f) =>
        f.label === 'Tasks' ? { ...f, enabled: false } : { ...f }
      ),
    })

    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Appearance & Alerts' }))
    const section = screen.getByTestId('sidebar-features-section')
    expect(section).toBeInTheDocument()

    const tasksToggle = within(section).getByTestId('feature-toggle-tasks')
    expect(tasksToggle).toHaveAttribute('aria-checked', 'false')

    fireEvent.click(tasksToggle)
    const tasksFeature = useAppStore.getState().features.find((f) => f.label === 'Tasks')
    expect(tasksFeature?.enabled).toBe(true)
  })

  it('binds GitHub and Atlassian status dots to live connected state and passes darkMode to GithubSetupCard', async () => {
    useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true, darkMode: false })

    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByTestId('github-status-dot').className).toContain('bg-emerald-500')
      expect(screen.getByTestId('atlassian-status-dot').className).toContain('bg-emerald-500')
    })

    // Also verify disconnected state shows slate-500 and GithubSetupCard receives real darkMode=false
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/github/status') return Promise.resolve({ connected: false })
      if (url === '/atlassian/status') return Promise.resolve({ connected: false })
      return Promise.resolve({})
    })

    const { unmount } = render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )
    const githubDots = screen.getAllByTestId('github-status-dot')
    const atlassianDots = screen.getAllByTestId('atlassian-status-dot')
    await waitFor(() => {
      expect(githubDots[githubDots.length - 1].className).toContain('bg-slate-500')
      expect(atlassianDots[atlassianDots.length - 1].className).toContain('bg-slate-500')
    })

    const githubPills = screen.getAllByTestId('pill-github')
    fireEvent.click(githubPills[githubPills.length - 1])
    await waitFor(() => {
      expect(screen.getByTestId('github-connect-section')).toBeInTheDocument()
    })
    unmount()
  })

  it('adds dark:bg-slate-800/80 to connected banners and accessible labels to Settings switches and inputs', async () => {
    render(
      <MemoryRouter>
        <Settings />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText(/Key available/i)).toBeInTheDocument()
    })

    const keyBanner = screen.getByText(/Key available/i).closest('div')!
    expect(keyBanner.className).toContain('dark:bg-slate-800/80')

    // Switch to Gemini tab to check Connected with Google banner
    fireEvent.click(screen.getByTestId('provider-tab-gemini'))
    const googleBanner = screen.getByText('Connected with Google').closest('div')!
    expect(googleBanner.className).toContain('dark:bg-slate-800/80')

    // Every role="switch" in Settings must have a non-empty aria-label
    const switches = screen.getAllByRole('switch')
    expect(switches.length).toBeGreaterThan(0)
    for (const sw of switches) {
      expect(sw.getAttribute('aria-label')?.trim().length).toBeGreaterThan(0)
    }

    // Key text inputs and textareas should have accessible names
    expect(screen.getByTestId('files-dir-input')).toHaveAccessibleName()
    expect(screen.getByTestId('projects-dir-input')).toHaveAccessibleName()
    expect(screen.getByTestId('standing-instructions-textarea')).toHaveAccessibleName()
    expect(screen.getByTestId('memory-editor')).toHaveAccessibleName()
    expect(screen.getByTestId('adhd-interval-slider')).toHaveAccessibleName()
  })

  it('uses narrow Zustand selectors (no bare useAppStore()) in Settings.tsx and CostTracking.tsx', () => {
    const settingsSrc = fs.readFileSync(path.resolve(__dirname, 'Settings.tsx'), 'utf-8')
    const costSrc = fs.readFileSync(path.resolve(__dirname, 'CostTracking.tsx'), 'utf-8')
    expect(settingsSrc).not.toMatch(/useAppStore\(\s*\)/)
    expect(costSrc).not.toMatch(/useAppStore\(\s*\)/)
  })
})

describe('Sprint 2 Track B: Font size CSS, Sidebar dark pill & polling, App light boot', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    setDocumentHidden(false)
    useAppStore.setState({
      hydrated: true,
      onboarded: true,
      darkMode: false,
      osName: 'yourOS',
      instanceName: 'yourOS',
      features: DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f })),
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    setDocumentHidden(false)
  })

  it('scales root html font-size for data-font-size small/medium/large in index.css', () => {
    const css = fs.readFileSync(path.resolve(__dirname, '../index.css'), 'utf-8')
    expect(css).toMatch(/html\[data-font-size="small"\]\s*\{\s*font-size:\s*13px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="medium"\]\s*\{\s*font-size:\s*14px;\s*\}/)
    expect(css).toMatch(/html\[data-font-size="large"\]\s*\{\s*font-size:\s*16px;\s*\}/)
    expect(css).not.toMatch(/\[data-font-size="small"\]\s+body/)
  })

  it('adds dark:bg-slate-800 to the sidebar theme toggle track and removes dead /sessions/active polling', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/tasks/counts') return Promise.resolve({ open: 2 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 1 })
      if (url === '/status/clock') return Promise.resolve({ kernel: 'v4.0.0' })
      if (url === '/upgrade/status') return Promise.resolve({ youros: { current: 'v4.0.0' } })
      return Promise.resolve({})
    })

    render(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>
    )

    const themeToggle = screen.getByTestId('theme-toggle')
    expect(themeToggle.className.split(/\s+/)).toContain('dark:bg-slate-800')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(11_000)
    })

    const sessionCalls = mockedApiGet.mock.calls.filter(([u]) => u === '/sessions/active')
    expect(sessionCalls).toHaveLength(0)

    // Hide document and verify /tasks/counts and /specs/counts stop firing on interval ticks
    const taskCallsBefore = mockedApiGet.mock.calls.filter(([u]) => u === '/tasks/counts').length
    const specCallsBefore = mockedApiGet.mock.calls.filter(([u]) => u === '/specs/counts').length

    setDocumentHidden(true)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6_000)
    })

    const taskCallsAfter = mockedApiGet.mock.calls.filter(([u]) => u === '/tasks/counts').length
    const specCallsAfter = mockedApiGet.mock.calls.filter(([u]) => u === '/specs/counts').length
    expect(taskCallsAfter).toBe(taskCallsBefore)
    expect(specCallsAfter).toBe(specCallsBefore)
  })

  it('uses light background on App boot screen when darkMode is false and dark when darkMode is true', () => {
    const hydrateSpy = vi.fn().mockResolvedValue(undefined)
    useAppStore.setState({
      hydrated: false,
      onboarded: true,
      darkMode: false,
      instanceName: 'yourOS',
      hydrateFromServer: hydrateSpy,
    })

    const { rerender } = render(<App />)
    const status = screen.getByRole('status')
    expect(status.style.background).toMatch(/(#f8fafc|rgb\(248,\s*250,\s*252\))/i)

    act(() => {
      useAppStore.setState({ darkMode: true })
    })
    rerender(<App />)
    const darkStatus = screen.getByRole('status')
    expect(darkStatus.style.background).toMatch(/(#0b0d10|rgb\(11,\s*13,\s*16\))/i)
  })
})

describe('Sprint 2 Track B: Dashboard polling, floating chat button, and briefing cleanup', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    setDocumentHidden(false)
    useAppStore.setState({
      chatOpen: false,
      osName: 'yourOS',
      darkMode: false,
      showTour: false,
      dashboardWidgets: [...DEFAULT_DASHBOARD_WIDGETS],
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/dashboard') {
        return Promise.resolve({
          counts: { open: 1, closed: 0, p0: 0, p1: 1, p2: 0 },
          focus: [],
          recent_tasks: [],
          hay_count: 0,
          ostk_status: 'ok',
        })
      }
      if (url === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (url === '/dashboard/summary') return Promise.resolve({ bullets: ['One thing'] })
      if (url === '/briefing') return Promise.resolve({ show: false, briefing: null })
      return Promise.resolve({})
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    setDocumentHidden(false)
  })

  it('never polls /dashboard/diff and gates /dashboard/summary on todays_focus widget and visible tab', async () => {
    useAppStore.setState({
      dashboardWidgets: ['briefing', 'quick_launch'],
    })

    render(
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/dashboard')
    })

    expect(mockedApiGet).not.toHaveBeenCalledWith('/dashboard/diff')
    expect(mockedApiGet).not.toHaveBeenCalledWith('/dashboard/summary')
  })

  it('hides floating Open chat button when chatOpen is true and labels it when visible', () => {
    useAppStore.setState({ chatOpen: false })
    const { rerender } = render(
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    )

    expect(screen.getByRole('button', { name: 'Open chat' })).toBeInTheDocument()

    act(() => {
      useAppStore.setState({ chatOpen: true })
    })
    rerender(
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    )

    expect(screen.queryByRole('button', { name: 'Open chat' })).not.toBeInTheDocument()
  })

  it('cleans up handleShowBriefing polling timer on unmount', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/dashboard') {
        return Promise.resolve({
          counts: { open: 0, closed: 0, p0: 0, p1: 0, p2: 0 },
          focus: [],
          recent_tasks: [],
          hay_count: 0,
          ostk_status: 'ok',
        })
      }
      if (url === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (url === '/dashboard/summary') return Promise.resolve({ bullets: [] })
      if (url === '/briefing') {
        // First mount call returns dismissed; subsequent calls return generating
        const briefingCalls = mockedApiGet.mock.calls.filter(([u]) => u === '/briefing').length
        if (briefingCalls <= 1) return Promise.resolve({ show: false, briefing: null })
        return Promise.resolve({ show: true, briefing: null })
      }
      return Promise.resolve({})
    })
    mockedApiPost.mockResolvedValue({})

    const { unmount } = render(
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    )

    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })

    const showBtn = screen.getByRole('button', { name: /show briefing/i })
    await act(async () => {
      fireEvent.click(showBtn)
      await Promise.resolve()
    })

    const callsAtUnmount = mockedApiGet.mock.calls.filter(([u]) => u === '/briefing').length
    unmount()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })

    const callsAfterUnmount = mockedApiGet.mock.calls.filter(([u]) => u === '/briefing').length
    expect(callsAfterUnmount).toBe(callsAtUnmount)
  })

  it('caps handleShowBriefing retries at 30 attempts so it never polls forever', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/dashboard') {
        return Promise.resolve({
          counts: { open: 0, closed: 0, p0: 0, p1: 0, p2: 0 },
          focus: [],
          recent_tasks: [],
          hay_count: 0,
          ostk_status: 'ok',
        })
      }
      if (url === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (url === '/dashboard/summary') return Promise.resolve({ bullets: [] })
      if (url === '/briefing') {
        const briefingCalls = mockedApiGet.mock.calls.filter(([u]) => u === '/briefing').length
        if (briefingCalls <= 1) return Promise.resolve({ show: false, briefing: null })
        return Promise.resolve({ show: true, briefing: null })
      }
      return Promise.resolve({})
    })
    mockedApiPost.mockResolvedValue({})

    render(
      <MemoryRouter>
        <Dashboard />
      </MemoryRouter>
    )

    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })

    const showBtn = screen.getByRole('button', { name: /show briefing/i })
    await act(async () => {
      fireEvent.click(showBtn)
      await Promise.resolve()
    })

    // Advance well past 30 * 2s (e.g. 90 seconds)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000)
    })

    const callsAt90s = mockedApiGet.mock.calls.filter(([u]) => u === '/briefing').length
    // 1 initial mount call + up to 30 retry polls
    expect(callsAt90s).toBeLessThanOrEqual(31)

    // Advancing another 30 seconds should not add any more /briefing calls
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    const callsAt120s = mockedApiGet.mock.calls.filter(([u]) => u === '/briefing').length
    expect(callsAt120s).toBe(callsAt90s)
  })
})

describe('Sprint 2 Track B: Tasks row delete separation & Agents last-finished bug', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    sessionStorage.clear()
    _resetSidebarBus()
    setDocumentHidden(false)
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
  })

  it('keeps Delete separated inside the row overflow menu after a divider and wraps long task titles', async () => {
    const longTitle = 'A very long task title with a continuous segment superlongidentifierwithoutanyspaces1234567890'
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/tasks') {
        return Promise.resolve({
          tasks: [
            {
              id: 't-sep-1',
              title: longTitle,
              priority: 'P1',
              status: 'open',
              created_at: new Date().toISOString(),
              label_ids: [],
            },
          ],
        })
      }
      if (url === '/labels') return Promise.resolve({ labels: [] })
      return Promise.resolve({})
    })

    render(
      <MemoryRouter>
        <Tasks />
      </MemoryRouter>
    )

    const row = await screen.findByTestId('task-row-t-sep-1')
    const titleEl = within(row).getByTestId('task-title-t-sep-1')
    expect(titleEl).toHaveAttribute('title', longTitle)
    expect(titleEl.className).toContain('break-words')

    // Delete is not exposed directly on the resting task row
    expect(within(row).queryByTestId('delete-task-btn-t-sep-1')).not.toBeInTheDocument()

    // Open the (...) row overflow menu and verify Delete sits after a divider below AI/action buttons
    fireEvent.click(within(row).getByTestId('task-actions-btn-t-sep-1'))
    const menu = within(row).getByTestId('task-actions-menu-t-sep-1')
    const autoLabelBtn = within(menu).getByTestId('auto-label-btn-t-sep-1')
    const deleteBtn = within(menu).getByTestId('delete-task-btn-t-sep-1')
    const deleteDivider = deleteBtn.previousElementSibling as HTMLElement | null

    expect(deleteDivider).not.toBeNull()
    expect(deleteDivider!.className).toContain('border-t')
    expect(
      autoLabelBtn.compareDocumentPosition(deleteDivider!) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
    expect(
      deleteDivider!.compareDocumentPosition(deleteBtn) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
  })

  it('removes the last running agent from Active immediately when _storeAgents empties to []', async () => {
    const recentHeartbeat = new Date().toISOString()
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/agents') {
        return Promise.resolve({
          daemon_running: true,
          status: 'ok',
          active: ['solo-worker'],
          agents: [
            {
              name: 'solo-worker',
              status: 'running',
              source: 'claude-code',
              spawned_at: new Date(Date.now() - 60_000).toISOString(),
              last_heartbeat_at: recentHeartbeat,
            },
          ],
        })
      }
      if (url === '/agents/templates') return Promise.resolve({ templates: [] })
      if (url.includes('/persona-templates')) return Promise.resolve({ templates: [] })
      if (url.includes('/user-templates')) return Promise.resolve({ templates: [] })
      if (url.includes('/pm-templates')) return Promise.resolve({ templates: [] })
      if (url.includes('/duration-stats')) return Promise.resolve({ median_seconds: 60, p75_seconds: 90, sample_count: 1, window_days: 7 })
      if (url.includes('/context-pressure')) return Promise.resolve({ pressure: 0.2 })
      return Promise.resolve({})
    })

    useRunningAgentsStore.setState({
      count: 1,
      agents: [{ name: 'solo-worker', status: 'running' }],
      connected: true,
      lastUpdatedAt: new Date().toISOString(),
    })

    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByTestId('background-agents-list')).toBeInTheDocument()
    })

    // Now the last running agent finishes and the WS store empties to []
    await act(async () => {
      useRunningAgentsStore.setState({
        count: 0,
        agents: [],
        connected: true,
        lastUpdatedAt: new Date().toISOString(),
      })
    })

    await waitFor(() => {
      expect(screen.queryByTestId('background-agents-list')).not.toBeInTheDocument()
      expect(screen.getByText('No agents running')).toBeInTheDocument()
    })
  })

  it('does not tear down and refire context-pressure polling on unrelated allAgents updates', async () => {
    const recentHeartbeat = new Date().toISOString()
    let pressureCalls = 0
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/agents') {
        return Promise.resolve({
          daemon_running: true,
          status: 'ok',
          active: ['steady-worker'],
          agents: [
            {
              name: 'steady-worker',
              status: 'running',
              source: 'claude-code',
              spawned_at: new Date(Date.now() - 60_000).toISOString(),
              last_heartbeat_at: recentHeartbeat,
            },
          ],
        })
      }
      if (url === '/agents/steady-worker/context-pressure') {
        pressureCalls += 1
        return Promise.resolve({ pressure: 0.25 })
      }
      if (url === '/agents/templates') return Promise.resolve({ templates: [] })
      if (url.includes('/persona-templates')) return Promise.resolve({ templates: [] })
      if (url.includes('/user-templates')) return Promise.resolve({ templates: [] })
      if (url.includes('/pm-templates')) return Promise.resolve({ templates: [] })
      if (url.includes('/duration-stats')) return Promise.resolve({ median_seconds: 60, p75_seconds: 90, sample_count: 1, window_days: 7 })
      return Promise.resolve({})
    })

    useRunningAgentsStore.setState({
      count: 1,
      agents: [{ name: 'steady-worker', status: 'running' }],
      connected: true,
      lastUpdatedAt: new Date().toISOString(),
    })

    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(pressureCalls).toBe(1)
    })

    // Trigger an unrelated agents refresh (same running agent name, different object reference / extra completed row)
    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/agents') {
        return Promise.resolve({
          daemon_running: true,
          status: 'ok',
          active: ['steady-worker'],
          agents: [
            {
              name: 'steady-worker',
              status: 'running',
              source: 'claude-code',
              transcript_lines: 42,
              spawned_at: new Date(Date.now() - 60_000).toISOString(),
              last_heartbeat_at: new Date().toISOString(),
            },
            {
              name: 'finished-other',
              status: 'completed',
              source: 'claude-code',
            },
          ],
        })
      }
      if (url === '/agents/steady-worker/context-pressure') {
        pressureCalls += 1
        return Promise.resolve({ pressure: 0.25 })
      }
      return Promise.resolve({})
    })

    // Dispatch sidebar bus event to force fetchAgents() without changing the running agent names
    const { bumpAgents } = await import('../lib/sidebarBus')
    await act(async () => {
      bumpAgents()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(pressureCalls).toBe(1)
  })
})
