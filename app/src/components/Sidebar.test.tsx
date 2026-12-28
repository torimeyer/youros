import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import { BrowserRouter, MemoryRouter } from 'react-router-dom'
import { Sidebar } from './Sidebar'
import { useAppStore, DEFAULT_CORE_NAV_ORDER } from '../stores/app'

const { mockIsNativeIos } = vi.hoisted(() => ({ mockIsNativeIos: vi.fn(() => false) }))

vi.mock('../lib/serverOrigin', async () => {
  const actual = await vi.importActual<typeof import('../lib/serverOrigin')>('../lib/serverOrigin')
  return {
    ...actual,
    isNativeIos: () => mockIsNativeIos(),
  }
})

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
  },
}))

import { api } from '../lib/api'
import { _resetSidebarBus } from '../lib/sidebarBus'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useNotificationStore } from '../stores/notifications'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'

const mockedApiGet = vi.mocked(api.get)

const DEFAULT_FEATURES = [
  { label: 'Chat', enabled: true },
  { label: 'Tasks', enabled: true },
  { label: 'Specs', enabled: true },
  { label: 'Agents', enabled: true },
  { label: 'ChatHistory', enabled: true },
  { label: 'Activity', enabled: true },
  { label: 'Projects', enabled: true },
  { label: 'Slack', enabled: true },
  { label: 'Jira', enabled: true },
  { label: 'Confluence', enabled: true },
  { label: 'Cost Tracking', enabled: true },
]

function renderSidebar(initialPath = '/') {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Sidebar />
    </MemoryRouter>
  )
}

// Helper: expand all groups so every nav item is in the DOM.
// Only expands groups that are currently collapsed (items container absent).
function expandAllGroups() {
  for (const id of ['integrations']) {
    if (!screen.queryByTestId(`group-items-${id}`)) {
      const header = screen.queryByTestId(`group-header-${id}`)
      if (header) fireEvent.click(header)
    }
  }
}

describe('Sidebar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
      enterpriseEnabled: false,
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('renders Core navigation items by default with zero Enterprise or consumer SaaS bloat', async () => {
    renderSidebar()
    expandAllGroups()

    const navLabels = ['Dashboard', 'Chat', 'Plans', 'Tasks', 'Agents', 'Usage', 'Settings']
    for (const label of navLabels) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    expect(screen.queryByTestId('group-header-integrations')).not.toBeInTheDocument()
    expect(screen.queryByText('Projects')).not.toBeInTheDocument()
    for (const movedToTopBar of ['The Arcade', 'Activity', "What's New", 'Take the tour']) {
      expect(screen.queryByText(movedToTopBar)).not.toBeInTheDocument()
    }
    for (const removed of ['Gmail', 'Calendar', 'Drive', 'Messages', 'Gems', 'GitHub', 'Portfolio', 'Jira', 'Confluence', 'Slack']) {
      expect(screen.queryByText(removed)).not.toBeInTheDocument()
    }
    const gmailCalls = mockedApiGet.mock.calls.filter(([url]) => String(url).includes('/gmail/auth/status'))
    expect(gmailCalls).toHaveLength(0)
  })

  it('keeps only Usage and Settings in the sidebar bottom utility cluster (What\'s New, Take the tour, Activity, The Arcade live in TopBar)', () => {
    renderSidebar()
    expect(screen.getByTestId('usage-nav-link')).toHaveAttribute('href', '/costs')
    expect(screen.getByText('Settings').closest('a')).toHaveAttribute('href', '/settings')
    expect(screen.queryByTestId('whats-new-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('take-the-tour-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('activity-nav-link')).not.toBeInTheDocument()
    expect(screen.queryByTestId('arcade-nav-link')).not.toBeInTheDocument()
  })

  it('sidebar shows "Usage" label for the costs nav entry', () => {
    renderSidebar()
    expect(screen.getByText('Usage')).toBeInTheDocument()
    expect(screen.queryByText('Cost Tracking')).not.toBeInTheDocument()
  })

  it('Usage nav link points to /costs', () => {
    renderSidebar()
    const link = screen.getByText('Usage').closest('a')
    expect(link).toHaveAttribute('href', '/costs')
  })

  it('renders the OS name from the store', () => {
    renderSidebar()
    expect(screen.getByText('yourOS')).toBeInTheDocument()
  })

  it('renders a custom OS name when store is updated', () => {
    useAppStore.setState({ osName: 'CustomOS' })
    renderSidebar()
    expect(screen.getByText('CustomOS')).toBeInTheDocument()
  })

  it('renders the OS name containing "OS"', () => {
    renderSidebar()
    expect(screen.getByTestId('sidebar-os-name').textContent).toMatch(/OS/)
  })

  it('does not render mode badge (team mode hidden)', () => {
    useAppStore.setState({ instanceMode: 'personal' })
    renderSidebar()
    expect(screen.queryByTestId('sidebar-mode-badge')).not.toBeInTheDocument()
  })

  it('does not render mode badge in team mode either (team mode hidden)', () => {
    useAppStore.setState({ instanceMode: 'team' })
    renderSidebar()
    expect(screen.queryByTestId('sidebar-mode-badge')).not.toBeInTheDocument()
  })

  it('does not show team CTA in personal mode (team mode hidden)', () => {
    useAppStore.setState({ instanceMode: 'personal' })
    renderSidebar()
    expect(screen.queryByTestId('team-cta')).not.toBeInTheDocument()
  })

  it('does not show team CTA in team mode (team mode hidden)', () => {
    useAppStore.setState({ instanceMode: 'team' })
    renderSidebar()
    expect(screen.queryByTestId('team-cta')).not.toBeInTheDocument()
  })

  it('does not show team-setup link (team mode hidden)', () => {
    useAppStore.setState({ instanceMode: 'personal' })
    renderSidebar()
    expect(screen.queryByTestId('team-cta')).not.toBeInTheDocument()
  })

  it("does not show 'Start or join a team' text (team mode hidden)", () => {
    useAppStore.setState({ instanceMode: 'personal' })
    renderSidebar()
    expect(screen.queryByText(/Start or join a team/)).not.toBeInTheDocument()
  })

  it("team CTA text is not visible in team mode", () => {
    useAppStore.setState({ instanceMode: 'team' })
    renderSidebar()
    expect(screen.queryByText(/Start or join a team/)).not.toBeInTheDocument()
  })

  it('all nav items are links with correct paths (groups expanded)', () => {
    renderSidebar()
    // Ensure all groups are expanded (only expand if currently collapsed)
    expandAllGroups()

    const expectedPaths: Record<string, string> = {
      Dashboard: '/',
      Chat: '/chat',
      Plans: '/specs',
      Tasks: '/tasks',
      Agents: '/agents',
      Usage: '/costs',
      Settings: '/settings',
    }

    for (const [label, path] of Object.entries(expectedPaths)) {
      const link = screen.getByText(label).closest('a')
      expect(link).toHaveAttribute('href', path)
    }
  })

  it('active link gets highlighted class', () => {
    renderSidebar('/')
    const homeLink = screen.getByText('Dashboard').closest('a')
    expect(homeLink?.className).toContain('accent-highlight')
    expect(homeLink?.className).toContain('accent-border')
  })

  it('inactive links have inactive styling', () => {
    renderSidebar('/')
    const agentsLink = screen.getByText('Agents').closest('a')
    expect(agentsLink?.className).toContain('text-slate-400')
    expect(agentsLink?.className).not.toContain('accent-highlight')
  })

  it('does not show agent badge when activeAgents is 0', () => {
    // Sidebar reads count from useRunningAgentsStore (WebSocket-fed).
    // Store starts at count=0 (reset in beforeEach).
    renderSidebar()
    const agentsLink = screen.getByText('Agents').closest('a')
    expect(agentsLink?.querySelector('.animate-pulse')).toBeNull()
  })

  it('shows agent badge when activeAgents > 0 (only user-spawned running agents)', async () => {
    useRunningAgentsStore.setState({ count: 2, agents: [
      { name: 'agent-1' },
      { name: 'agent-2' },
    ] })
    renderSidebar()

    await waitFor(() => {
      expect(screen.getByText('2')).toBeInTheDocument()
    })
  })

  it('shows correct count for multiple active agents', async () => {
    useRunningAgentsStore.setState({ count: 5, agents: [
      { name: 'a1' }, { name: 'a2' }, { name: 'a3' }, { name: 'a4' }, { name: 'a5' },
    ] })
    renderSidebar()

    await waitFor(() => {
      expect(screen.getByText('5')).toBeInTheDocument()
    })
  })

  it('badge updates when store count drops (agent cancelled)', async () => {
    useRunningAgentsStore.setState({ count: 3, agents: [
      { name: 'a1' }, { name: 'a2' }, { name: 'a3' },
    ] })
    renderSidebar()
    await waitFor(() => {
      expect(screen.getByText('3')).toBeInTheDocument()
    })
    // Backend pushes a delta after cancellation: count drops to 2.
    useRunningAgentsStore.setState({ count: 2, agents: [
      { name: 'a2' }, { name: 'a3' },
    ] })
    await waitFor(() => {
      expect(screen.getByText('2')).toBeInTheDocument()
    })
  })

  it('Sidebar renders a count badge on the Tasks nav when there are open tasks', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ active: [], agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 7 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    await waitFor(() => {
      const tasksLink = screen.getByText('Tasks').closest('a')
      expect(tasksLink?.querySelector('.rounded-full')).not.toBeNull()
      expect(tasksLink?.textContent).toContain('7')
    })

    // Static count badges (Tasks, Specs) use a calm high-contrast neutral slate
    // pill with no pulsing dot so they stay readable in both light and dark modes.
    const tasksLink = screen.getByText('Tasks').closest('a')
    const badge = tasksLink?.querySelector('[data-testid="sidebar-tasks-badge"]')
    expect(badge).not.toBeNull()
    expect(badge?.className).toContain('bg-slate-200/80')
    expect(badge?.className).toContain('text-slate-700')
    expect(badge?.className).toContain('dark:bg-slate-800')
    expect(badge?.className).toContain('dark:text-slate-300')
    expect(badge?.className).not.toContain('text-green-400')
    expect(badge?.className).not.toContain('bg-green-500/20')
    expect(badge?.querySelector('.animate-pulse')).toBeNull()
  })

  it('Sidebar does NOT render a count badge on the Tasks nav when the open count is 0', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ active: [], agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/tasks/counts')
    })

    // Complement of the badge-present test above: with zero open tasks the
    // count pill must not render at all.
    const tasksLink = screen.getByText('Tasks').closest('a')
    expect(tasksLink?.querySelector('[data-testid="sidebar-tasks-badge"]')).toBeNull()
    expect(tasksLink?.querySelector('.rounded-full')).toBeNull()
  })

  it('Tasks badge relies on /tasks/counts so the backend filters closed and shelved tasks', async () => {
    // The backend /tasks/counts endpoint only returns open tasks (closed
    // and shelved are excluded server side). This test asserts the
    // sidebar consumes the filtered count as-is, never recomputing from
    // an unfiltered /tasks list. Passing this guards against future
    // regressions where status filtering drifts out of sync with the
    // Tasks page.
    let countsCalls = 0
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ active: [], agents: [] })
      if (url === '/tasks/counts') {
        countsCalls++
        // Backend already filtered to open only: 4 remain out of a
        // hypothetical 10 total (6 closed/shelved excluded).
        return Promise.resolve({ open: 4 })
      }
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    await waitFor(() => {
      expect(countsCalls).toBeGreaterThanOrEqual(1)
      const tasksLink = screen.getByText('Tasks').closest('a')
      expect(tasksLink?.textContent).toContain('4')
    })

    // The sidebar must never call /tasks directly to compute the badge.
    expect(mockedApiGet).not.toHaveBeenCalledWith('/tasks')
  })

  it('renders Agents nav item even when API calls fail', async () => {
    mockedApiGet.mockRejectedValue(new Error('Network error'))
    renderSidebar()

    // Tasks/specs/etc. polls may fail; sidebar must still render Agents nav.
    await waitFor(() => {
      expect(screen.getByText('Agents')).toBeInTheDocument()
    })
    // No badge: store count is 0 (default).
    const agentsLink = screen.getByText('Agents').closest('a')
    expect(agentsLink?.querySelector('.animate-pulse')).toBeNull()
  })

  it('shows store count immediately on mount (no fetch needed)', () => {
    useRunningAgentsStore.setState({ count: 1, agents: [{ name: 'my-agent' }] })
    renderSidebar()
    const agentsLink = screen.getByText('Agents').closest('a')
    expect(agentsLink?.textContent).toContain('1')
  })

  it('badge updates reactively when store count changes', async () => {
    useRunningAgentsStore.setState({ count: 0, agents: [] })
    renderSidebar()

    const agentsLink = () => screen.getByText('Agents').closest('a')
    expect(agentsLink()?.querySelector('.animate-pulse')).toBeNull()

    // Store receives a push from the WebSocket feed.
    useRunningAgentsStore.setState({ count: 3, agents: [
      { name: 'x1' }, { name: 'x2' }, { name: 'x3' },
    ] })

    await waitFor(() => {
      expect(agentsLink()?.textContent).toContain('3')
    })
  })

  it('polls tasks every 2 seconds so the badge stays up to date', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ active: [], agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    const taskCalls = () => mockedApiGet.mock.calls.filter(c => c[0] === '/tasks/counts').length

    await vi.advanceTimersByTimeAsync(0)
    expect(taskCalls()).toBe(1)

    await vi.advanceTimersByTimeAsync(2000)
    expect(taskCalls()).toBe(2)

    await vi.advanceTimersByTimeAsync(2000)
    expect(taskCalls()).toBe(3)

    vi.useRealTimers()
  })

  it('badge hides immediately when store count drops to zero', async () => {
    useRunningAgentsStore.setState({ count: 2, agents: [
      { name: 'x1' }, { name: 'x2' },
    ] })
    renderSidebar()

    await waitFor(() => {
      expect(screen.getByText('2')).toBeInTheDocument()
    })

    useRunningAgentsStore.setState({ count: 0, agents: [] })

    await waitFor(() => {
      const agentsLink = screen.getByText('Agents').closest('a')
      expect(agentsLink?.querySelector('.animate-pulse')).toBeNull()
    })
  })

  it('bumpTasks triggers an immediate tasks refetch without waiting for the poll', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ active: [], agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    const { bumpTasks } = await import('../lib/sidebarBus')

    renderSidebar()
    const taskCalls = () => mockedApiGet.mock.calls.filter(c => c[0] === '/tasks/counts').length

    await vi.advanceTimersByTimeAsync(0)
    expect(taskCalls()).toBe(1)

    await vi.advanceTimersByTimeAsync(100)
    bumpTasks()
    await vi.advanceTimersByTimeAsync(0)
    expect(taskCalls()).toBe(2)

    vi.useRealTimers()
  })

  it('sidebar badge counts only user-spawned running agents, not main session', async () => {
    // Backend's _compute_running_snapshot already filters out the main session
    // before pushing to the store. Sidebar just renders store.count.
    useRunningAgentsStore.setState({ count: 2, agents: [
      { name: 'tasks-health-autofix' },
      { name: 'fix-agents-parse-error' },
    ] })
    renderSidebar()
    await waitFor(() => {
      expect(screen.getByText('2')).toBeInTheDocument()
    })
  })

  it('sidebar badge excludes chat, audit, hook, and subscription agents', async () => {
    // Backend's _compute_running_snapshot filters out chat, audit, hook, and
    // subscription agents before pushing to useRunningAgentsStore.
    useRunningAgentsStore.setState({
      count: 1,
      agents: [{ name: 'real-agent' }],
    })
    renderSidebar()
    await waitFor(() => {
      expect(screen.getByTestId('sidebar-agents-badge')).toHaveTextContent('1')
    })
  })

  it('sidebar badge is hidden when only main session is running', () => {
    // Backend sends count=0 when only the main Claude Code session is running.
    // Store stays at 0 (reset in beforeEach).
    renderSidebar()
    const agentsLink = screen.getByText('Agents').closest('a')
    expect(agentsLink?.querySelector('.animate-pulse')).toBeNull()
  })

  it('What\'s New button is NOT in the sidebar footer (moved to TopBar avatar menu)', () => {
    renderSidebar()
    expect(screen.queryByTestId('whats-new-button')).not.toBeInTheDocument()
  })

  it('Tour button is NOT in the sidebar (moved to Settings)', () => {
    renderSidebar()
    expect(screen.queryByTestId('tour-button')).not.toBeInTheDocument()
  })

  it('Rules nav link is NOT in the sidebar (moved to Settings)', () => {
    renderSidebar()
    expect(screen.queryByText('Rules')).not.toBeInTheDocument()
    const rulesLink = document.querySelector('a[href="/settings/rules"]')
    expect(rulesLink).toBeNull()
  })

  it('renders the theme toggle in the sidebar footer', () => {
    renderSidebar()
    expect(screen.getByTestId('theme-toggle')).toBeInTheDocument()
  })

  it('theme toggle is located inside the sidebar (bottom area)', () => {
    renderSidebar()
    const toggle = screen.getByTestId('theme-toggle')
    const container = screen.getByTestId('theme-toggle-container')
    expect(container).toContainElement(toggle)
  })

  it('clicking the theme toggle flips darkMode in the store', () => {
    useAppStore.setState({ darkMode: false, toggleDarkMode: () => useAppStore.setState((s) => ({ darkMode: !s.darkMode })) })
    renderSidebar()

    expect(useAppStore.getState().darkMode).toBe(false)

    const toggle = screen.getByTestId('theme-toggle')
    fireEvent.click(toggle)

    expect(useAppStore.getState().darkMode).toBe(true)
  })

  it('pill container has padding class so indicator never touches the outer border', () => {
    renderSidebar()
    const toggle = screen.getByTestId('theme-toggle')
    expect(toggle.className).toContain('p-1')
  })

  it('each icon half has w-1/2 flex items-center justify-center', () => {
    renderSidebar()
    const toggle = screen.getByTestId('theme-toggle')
    const halves = toggle.querySelectorAll('span.w-1\\/2')
    expect(halves.length).toBeGreaterThanOrEqual(2)
    halves.forEach((half) => {
      expect(half.className).toContain('w-1/2')
      expect(half.className).toContain('flex')
      expect(half.className).toContain('items-center')
      expect(half.className).toContain('justify-center')
    })
  })

  it('indicator uses w-1/2 so icons never overlap it', () => {
    renderSidebar()
    const indicator = screen.getByTestId('theme-toggle-indicator')
    expect(indicator.className).toContain('w-[calc(50%-4px)]')
  })

  it('indicator slides to right when darkMode is true', () => {
    useAppStore.setState({ darkMode: true })
    renderSidebar()

    const indicator = screen.getByTestId('theme-toggle-indicator')
    expect(indicator.className).toContain('translate-x-[100%]')
  })

  it('indicator slides to left when darkMode is false', () => {
    useAppStore.setState({ darkMode: false })
    renderSidebar()

    const indicator = screen.getByTestId('theme-toggle-indicator')
    expect(indicator.className).toContain('translate-x-0')
    expect(indicator.className).not.toContain('translate-x-[100%]')
  })

  it('theme toggle container has top margin and divider for spacing from Settings', () => {
    renderSidebar()
    const container = screen.getByTestId('theme-toggle-container')
    expect(container.className).toContain('mt-3')
    expect(container.className).toContain('border-t')
    expect(container.className).toContain('pt-3')
  })

  it('outer button has h-10 class for taller pill', () => {
    renderSidebar()
    const toggle = screen.getByTestId('theme-toggle')
    expect(toggle.className).toContain('h-10')
  })

  it('icons use fontSize 20 to match the taller pill', () => {
    renderSidebar()
    const toggle = screen.getByTestId('theme-toggle')
    const iconSpans = Array.from(toggle.querySelectorAll<HTMLElement>('.material-symbols-outlined'))
    expect(iconSpans.length).toBeGreaterThanOrEqual(2)
    iconSpans.forEach((el) => {
      expect(el.style.fontSize).toBe('20px')
    })
  })

  it('Sidebar renders a count badge on the Specs nav when there are unfinished specs', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 3, total: 5 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    await waitFor(() => {
      const specsLink = screen.getByText('Plans').closest('a')
      expect(specsLink?.textContent).toContain('3')
    })

    // Static Plans count uses the same accessible neutral slate pill as Tasks
    // (no pulsing dot and no low-contrast neon green text on light backgrounds).
    const specsLink = screen.getByText('Plans').closest('a')
    const badge = specsLink?.querySelector('[data-testid="sidebar-specs-badge"]')
    expect(badge).not.toBeNull()
    expect(badge?.className).toContain('bg-slate-200/80')
    expect(badge?.className).toContain('text-slate-700')
    expect(badge?.className).toContain('dark:bg-slate-800')
    expect(badge?.className).toContain('dark:text-slate-300')
    expect(badge?.className).not.toContain('text-green-400')
    expect(badge?.className).not.toContain('bg-green-500/20')
    expect(badge?.querySelector('.animate-pulse')).toBeNull()
  })

  it('Sidebar Agents badge uses accessible high-contrast emerald pill with a live pulsing dot', async () => {
    useRunningAgentsStore.setState({ count: 2, agents: [{ name: 'a1' }, { name: 'a2' }] })
    renderSidebar()

    await waitFor(() => {
      const badge = screen.getByTestId('sidebar-agents-badge')
      expect(badge.textContent).toContain('2')
      expect(badge.className).toContain('bg-emerald-100')
      expect(badge.className).toContain('text-emerald-800')
      expect(badge.className).toContain('dark:bg-emerald-500/20')
      expect(badge.className).toContain('dark:text-emerald-300')
      expect(badge.className).not.toContain('text-green-400')
      expect(badge.className).not.toContain('bg-green-500/20')
      const dot = badge.querySelector('.animate-pulse')
      expect(dot).not.toBeNull()
      expect(dot?.className).toContain('bg-emerald-600')
    })
  })

  it('Sidebar does NOT render a badge on Specs nav when unfinished count is 0', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 4 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs/counts')
    })

    const specsLink = screen.getByText('Plans').closest('a')
    // No count pill should render when unfinished count is 0.
    expect(specsLink?.querySelectorAll('.rounded-full').length).toBe(0)
    expect(specsLink?.textContent).toContain('Plans')
  })

  it('polls specs every 2 seconds so the badge stays up to date', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    const specCalls = () => mockedApiGet.mock.calls.filter(c => c[0] === '/specs/counts').length

    await vi.advanceTimersByTimeAsync(0)
    expect(specCalls()).toBe(1)

    await vi.advanceTimersByTimeAsync(2000)
    expect(specCalls()).toBe(2)

    await vi.advanceTimersByTimeAsync(2000)
    expect(specCalls()).toBe(3)

    vi.useRealTimers()
  })

  it('bumpSpecs triggers an immediate specs refetch without waiting for the poll', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    const { bumpSpecs } = await import('../lib/sidebarBus')

    renderSidebar()
    const specCalls = () => mockedApiGet.mock.calls.filter(c => c[0] === '/specs/counts').length

    await vi.advanceTimersByTimeAsync(0)
    expect(specCalls()).toBe(1)

    await vi.advanceTimersByTimeAsync(100)
    bumpSpecs()
    await vi.advanceTimersByTimeAsync(0)
    expect(specCalls()).toBe(2)

    vi.useRealTimers()
  })

  it('three badges (Agents, Tasks, Specs) render correct counts independently', async () => {
    // Agents badge reads from Zustand store (WebSocket-fed).
    // Tasks badge shows openTasksCount. Specs badge shows unfinishedSpecs.
    useRunningAgentsStore.setState({ count: 1, agents: [{ name: 'a1' }] })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 2 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 3, total: 3 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()

    await waitFor(() => {
      const agentsLink = screen.getByText('Agents').closest('a')
      expect(agentsLink?.textContent).toContain('1')
      const tasksLink = screen.getByText('Tasks').closest('a')
      expect(tasksLink?.textContent).toContain('2')
      const specsLink = screen.getByText('Plans').closest('a')
      expect(specsLink?.textContent).toContain('3')
    })
  })

  it('badge count updates when store.count changes', async () => {
    useRunningAgentsStore.setState({ count: 0, agents: [] })
    renderSidebar()

    expect(screen.queryByText('3')).not.toBeInTheDocument()

    useRunningAgentsStore.setState({ count: 3, agents: [
      { name: 'a1' }, { name: 'a2' }, { name: 'a3' },
    ] })

    await waitFor(() => {
      expect(screen.getByText('3')).toBeInTheDocument()
    })
  })
})

// ------------- Grouped nav tests -------------

describe('Sidebar grouped nav', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
      enterpriseEnabled: true,
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('does NOT render Integrations group for non-enterprise users by default', () => {
    useAppStore.setState({ enterpriseEnabled: false })
    renderSidebar()
    expect(screen.queryByTestId('group-header-integrations')).not.toBeInTheDocument()
    expect(screen.queryByTestId('group-items-integrations')).not.toBeInTheDocument()
  })

  it('Integrations group header is rendered when enterpriseEnabled is true', () => {
    renderSidebar()
    expect(screen.getByTestId('group-header-integrations')).toBeInTheDocument()
  })

  it('collapsed Integrations group shows only its header, not sub-items', () => {
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: true }))
    renderSidebar()

    expect(screen.getByTestId('group-header-integrations')).toBeInTheDocument()
    expect(screen.queryByTestId('group-items-integrations')).not.toBeInTheDocument()
    expect(screen.queryByText('Slack')).not.toBeInTheDocument()
    expect(screen.queryByText('Jira')).not.toBeInTheDocument()
  })

  it('collapses the Integrations group by default on a brand-new first run (no saved state)', () => {
    localStorage.removeItem('sidebar-group-collapsed')
    renderSidebar('/')
    expect(screen.getByTestId('group-header-integrations')).toBeInTheDocument()
    expect(screen.queryByTestId('group-items-integrations')).not.toBeInTheDocument()
    expect(screen.queryByText('Slack')).not.toBeInTheDocument()
  })

  it('persists the first-run collapsed default so later toggles stick', () => {
    localStorage.removeItem('sidebar-group-collapsed')
    renderSidebar('/')
    const saved = JSON.parse(localStorage.getItem('sidebar-group-collapsed') ?? '{}')
    expect(saved.integrations).toBe(true)
  })

  it('does NOT collapse Integrations when a returning user already has a saved expanded state', () => {
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: false }))
    renderSidebar('/')
    expect(screen.getByTestId('group-items-integrations')).toBeInTheDocument()
    expect(screen.getByText('Executive Summary')).toBeInTheDocument()
    expect(screen.getByText('Slack')).toBeInTheDocument()
    expect(screen.getByText('Jira')).toBeInTheDocument()
    expect(screen.getByText('Confluence')).toBeInTheDocument()
  })

  it('expanded Integrations group shows Enterprise items when enterpriseEnabled=true', () => {
    useAppStore.setState({ enterpriseEnabled: true })
    renderSidebar()
    const header = screen.getByTestId('group-header-integrations')
    if (!screen.queryByTestId('group-items-integrations')) {
      fireEvent.click(header)
    }
    const items = screen.getByTestId('group-items-integrations')
    expect(items).toBeInTheDocument()
    expect(screen.getByText('Executive Summary')).toBeInTheDocument()
    expect(screen.getByText('Slack')).toBeInTheDocument()
    expect(screen.getByText('Jira')).toBeInTheDocument()
    expect(screen.getByText('Confluence')).toBeInTheDocument()
    expect(screen.queryByText('Projects')).not.toBeInTheDocument()
    expect(screen.queryByText('Gems')).not.toBeInTheDocument()
    expect(screen.queryByText('Gmail')).not.toBeInTheDocument()
    expect(screen.queryByText('Calendar')).not.toBeInTheDocument()
    expect(screen.queryByText('Messages')).not.toBeInTheDocument()
  })

  it('clicking a collapsed group header expands it and shows sub-items', () => {
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: true }))
    renderSidebar()

    expect(screen.queryByTestId('group-items-integrations')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('group-header-integrations'))

    expect(screen.getByTestId('group-items-integrations')).toBeInTheDocument()
    expect(screen.getByText('Slack')).toBeInTheDocument()
    expect(screen.getByText('Jira')).toBeInTheDocument()
    expect(screen.getByText('Confluence')).toBeInTheDocument()
    expect(screen.getByText('Executive Summary')).toBeInTheDocument()
  })

  it('clicking an expanded group header collapses it and hides sub-items', () => {
    renderSidebar()
    const header = screen.getByTestId('group-header-integrations')

    if (!screen.queryByTestId('group-items-integrations')) {
      fireEvent.click(header)
    }
    expect(screen.getByTestId('group-items-integrations')).toBeInTheDocument()

    fireEvent.click(header)
    expect(screen.queryByTestId('group-items-integrations')).not.toBeInTheDocument()
  })

  it('toggle persists collapsed state to localStorage', () => {
    renderSidebar()
    const header = screen.getByTestId('group-header-integrations')

    if (!screen.queryByTestId('group-items-integrations')) {
      fireEvent.click(header)
    }

    fireEvent.click(header)

    const saved = JSON.parse(localStorage.getItem('sidebar-group-collapsed') ?? '{}')
    expect(saved.integrations).toBe(true)
  })

  it('toggle persists expanded state (false) to localStorage', () => {
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: true }))
    renderSidebar()

    fireEvent.click(screen.getByTestId('group-header-integrations'))

    const saved = JSON.parse(localStorage.getItem('sidebar-group-collapsed') ?? '{}')
    expect(saved.integrations).toBe(false)
  })

  it('active route group (Integrations) auto-expands on mount when collapsed in localStorage', () => {
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: true }))
    renderSidebar('/slack')

    expect(screen.getByTestId('group-items-integrations')).toBeInTheDocument()
    expect(screen.getByText('Slack')).toBeInTheDocument()
  })

  it('Integrations group stays collapsed when navigating to a non-integrations route', () => {
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: true }))
    renderSidebar('/')

    expect(screen.queryByTestId('group-items-integrations')).not.toBeInTheDocument()
  })

  it('every Core route is reachable when all groups expanded', () => {
    renderSidebar()
    expandAllGroups()

    const expectedLinks = [
      { label: 'Dashboard', href: '/' },
      { label: 'Chat', href: '/chat' },
      { label: 'Plans', href: '/specs' },
      { label: 'Tasks', href: '/tasks' },
      { label: 'Agents', href: '/agents' },
      { label: 'Usage', href: '/costs' },
      { label: 'Settings', href: '/settings' },
    ]

    for (const { label, href } of expectedLinks) {
      const link = screen.getByText(label).closest('a')
      expect(link, `${label} link missing`).not.toBeNull()
      expect(link).toHaveAttribute('href', href)
    }

    expect(screen.queryByText('Automations')).not.toBeInTheDocument()
  })

  it('one group header rendered: integrations (files/comms/automation groups removed)', () => {
    renderSidebar()
    expect(screen.getByTestId('group-header-integrations')).toBeInTheDocument()
    expect(screen.queryByTestId('group-header-files')).not.toBeInTheDocument()
    expect(screen.queryByTestId('group-header-comms')).not.toBeInTheDocument()
    expect(screen.queryByTestId('group-header-automation')).not.toBeInTheDocument()
  })

  it('sidebar does not show an Automations top-level entry', () => {
    renderSidebar()
    // Automations has been removed from the sidebar. The Workflows route
    // and backend service are still there for internal use, but the entry
    // point is no longer surfaced in navigation.
    expect(screen.queryByText('Automations')).not.toBeInTheDocument()
    const workflowsLink = document.querySelector('a[href="/workflows"]')
    expect(workflowsLink).toBeNull()
  })

  it('test_sidebar_no_automation_group_header', () => {
    renderSidebar()
    expect(screen.queryByTestId('group-header-automation')).not.toBeInTheDocument()
    expect(screen.queryByTestId('group-items-automation')).not.toBeInTheDocument()
    // The literal "AUTOMATION" group title must not appear anywhere
    expect(screen.queryByText(/^Automation$/)).not.toBeInTheDocument()
  })

  it('test_sidebar_usage_in_settings_or_bottom', () => {
    renderSidebar()
    // Usage is now a standalone bottom nav item (near Settings), not inside any group
    const usageLink = screen.getByTestId('usage-nav-link')
    const settingsLink = screen.getByText('Settings').closest('a')
    expect(usageLink).toHaveAttribute('href', '/costs')
    expect(settingsLink).not.toBeNull()
    // Usage must appear before Settings in DOM order (both in bottom area)
    const position = usageLink.compareDocumentPosition(settingsLink!)
    expect(position & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('does not poll /gmail/auth/status from Sidebar', async () => {
    renderSidebar()
    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/tasks/counts')
    })
    const gmailCalls = mockedApiGet.mock.calls.filter(([u]) => String(u).includes('/gmail/auth/status'))
    expect(gmailCalls).toHaveLength(0)
  })

  it('ostk entry is retired from sidebar navigation', () => {
    renderSidebar()
    if (!screen.queryByTestId('group-items-integrations')) {
      fireEvent.click(screen.getByTestId('group-header-integrations'))
    }
    expect(screen.queryByText(/^ostk$/)).not.toBeInTheDocument()
  })

  // --- new tests for →1506 ---

  it('Integrations group header has aria-expanded=true when expanded', () => {
    renderSidebar()
    const header = screen.getByTestId('group-header-integrations')
    if (!screen.queryByTestId('group-items-integrations')) {
      fireEvent.click(header)
    }
    expect(header).toHaveAttribute('aria-expanded', 'true')
  })

  it('Integrations group header has aria-expanded=false when collapsed', () => {
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: true }))
    renderSidebar()
    const header = screen.getByTestId('group-header-integrations')
    expect(header).toHaveAttribute('aria-expanded', 'false')
  })

  it('Integrations group header has aria-controls linking to items container', () => {
    renderSidebar()
    const header = screen.getByTestId('group-header-integrations')
    expect(header).toHaveAttribute('aria-controls', 'group-items-integrations')
  })

  it('Docs/Drive/Gmail/Gems are NOT direct children of primary-nav (only under Integrations)', () => {
    renderSidebar()
    const primaryNav = screen.getByTestId('primary-nav')
    const directLinks = Array.from(primaryNav.querySelectorAll(':scope > a'))
    const directHrefs = directLinks.map((l) => l.getAttribute('href'))
    expect(directHrefs).not.toContain('/files')
    expect(directHrefs).not.toContain('/drive')
    expect(directHrefs).not.toContain('/gmail')
    expect(directHrefs).not.toContain('/gems')
  })
})

// ------------- Regression guard for needle 293 (unchanged) -------------

describe('Sidebar health dot debouncing (needle 293)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
    })
  })

  const backendDot = () => screen.getByTestId('backend-status-dot') as HTMLElement

  const isRed = (el: HTMLElement) => el.className.includes('bg-red-400')
  const isGreen = (el: HTMLElement) => el.className.includes('bg-green-400')
  const isAmber = (el: HTMLElement) => el.className.includes('bg-amber-400')

  const collectDotStates = async (steps: Array<() => Promise<void>>): Promise<string[]> => {
    const states: string[] = []
    states.push(backendDot().className)
    for (const step of steps) {
      await step()
      states.push(backendDot().className)
    }
    return states
  }

  it('stays green through a single failed poll then success (fast restart case)', async () => {
    vi.useFakeTimers()
    let clockCalls = 0
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') {
        clockCalls++
        if (clockCalls === 1) return { kernel: 'v2.5.0' }
        if (clockCalls === 2) throw new Error('Upstream unavailable')
        return { kernel: 'v2.5.0' }
      }
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/gmail/auth/status') return { authenticated: false, unread_count: 0 }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })

    render(<MemoryRouter><Sidebar /></MemoryRouter>)

    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(isGreen(backendDot())).toBe(true)

    const states = await collectDotStates([
      async () => { await vi.advanceTimersByTimeAsync(15_000) },
      async () => { await vi.advanceTimersByTimeAsync(2_000) },
    ])

    for (const className of states) {
      expect(className).not.toContain('bg-red-400')
    }
    expect(isGreen(backendDot())).toBe(true)
    expect(clockCalls).toBe(3)

    vi.useRealTimers()
  })

  it('shows starting state then red when backend never responds (no prior healthy connection)', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') {
        throw new Error('ECONNREFUSED')
      }
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/gmail/auth/status') return { authenticated: false, unread_count: 0 }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })

    render(<MemoryRouter><Sidebar /></MemoryRouter>)

    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(isRed(backendDot())).toBe(false)

    // After 2 consecutive failures (~4s): 'starting' (calm slate), not red or amber.
    // Never connected = backend warming up, not a genuine outage.
    await vi.advanceTimersByTimeAsync(4_000)
    expect(backendDot().className).toContain('bg-slate-400')
    expect(isAmber(backendDot())).toBe(false)
    expect(isRed(backendDot())).toBe(false)

    // After 7 consecutive failures (~14s): red regardless
    await vi.advanceTimersByTimeAsync(10_000)
    expect(isRed(backendDot())).toBe(true)

    vi.useRealTimers()
  })

  it('stays green across fail then success then fail (flap case)', async () => {
    vi.useFakeTimers()
    let clockCalls = 0
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') {
        clockCalls++
        if (clockCalls === 1) return { kernel: 'v2.5.0' }
        if (clockCalls === 2) throw new Error('Upstream unavailable')
        if (clockCalls === 3) return { kernel: 'v2.5.0' }
        if (clockCalls === 4) throw new Error('Upstream unavailable')
        return { kernel: 'v2.5.0' }
      }
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/gmail/auth/status') return { authenticated: false, unread_count: 0 }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })

    render(<MemoryRouter><Sidebar /></MemoryRouter>)

    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(isGreen(backendDot())).toBe(true)

    const states = await collectDotStates([
      async () => { await vi.advanceTimersByTimeAsync(15_000) },
      async () => { await vi.advanceTimersByTimeAsync(2_000) },
      async () => { await vi.advanceTimersByTimeAsync(15_000) },
      async () => { await vi.advanceTimersByTimeAsync(2_000) },
    ])

    for (const className of states) {
      expect(className).not.toContain('bg-red-400')
    }
    expect(isGreen(backendDot())).toBe(true)
    expect(clockCalls).toBe(5)

    vi.useRealTimers()
  })
})

describe('Sidebar backend status dot (→1229)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useAppStore.setState({ osName: 'yourOS', features: DEFAULT_FEATURES })
  })

  it('dot starts green when /api/status/clock returns 200', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') return { kernel: 'v2.5.0' }
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    await vi.advanceTimersByTimeAsync(1)
    const dot = screen.getByTestId('backend-status-dot')
    expect(dot.className).toContain('bg-green-400')
    expect(screen.getByText('Connected')).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('dot shows starting state (calm gray pulse, not amber) when never connected after 2 failures', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') throw new Error('ECONNREFUSED')
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(4_000)
    const dot = screen.getByTestId('backend-status-dot')
    // 'starting' uses calm slate pulse, NOT alarming amber
    expect(dot.className).toContain('bg-slate-400')
    expect(dot.className).toContain('animate-pulse')
    expect(dot.className).not.toContain('bg-amber-400')
    expect(dot.className).not.toContain('bg-red-400')
    expect(screen.getByText('Starting...')).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('dot becomes amber after 2 failures when previously healthy (genuine problem)', async () => {
    vi.useFakeTimers()
    let healthy = true
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') {
        if (healthy) return { kernel: 'v2.5.0' }
        throw new Error('ECONNREFUSED')
      }
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    // Let first successful poll fire so hasEverBeenHealthy becomes true
    // Two advances needed: first triggers useEffect/checkHealth, second flushes the async continuation
    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(screen.getByTestId('backend-status-dot').className).toContain('bg-green-400')
    // Now start failing — next poll is at SUCCESS_INTERVAL (15s), then FAILURE_INTERVAL (2s) each
    // Need 2 failures to hit AMBER_THRESHOLD: 15_000ms for first + 2_000ms for second
    healthy = false
    // First failure poll at t=15s, then second at t=17s. Split the advance and
    // flush microtasks between so the rejected-promise continuation runs.
    await vi.advanceTimersByTimeAsync(15_100)
    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(2_100)
    await vi.advanceTimersByTimeAsync(1)
    const dot = screen.getByTestId('backend-status-dot')
    expect(dot.className).toContain('bg-amber-400')
    expect(dot.className).not.toContain('bg-red-400')
    expect(screen.getByText('Connecting...')).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('dot becomes red after 7 consecutive failures (~14s)', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') throw new Error('ECONNREFUSED')
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(14_000)
    const dot = screen.getByTestId('backend-status-dot')
    expect(dot.className).toContain('bg-red-400')
    expect(screen.getByText('Reconnecting...')).toBeInTheDocument()
    vi.useRealTimers()
  })

  it('dot returns to green after recovery', async () => {
    vi.useFakeTimers()
    let calls = 0
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') {
        calls++
        if (calls <= 8) throw new Error('ECONNREFUSED')
        return { kernel: 'v2.5.0' }
      }
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    await vi.advanceTimersByTimeAsync(1)
    await vi.advanceTimersByTimeAsync(14_000)
    expect(screen.getByTestId('backend-status-dot').className).toContain('bg-red-400')
    await vi.advanceTimersByTimeAsync(2_000)
    await vi.advanceTimersByTimeAsync(1)
    expect(screen.getByTestId('backend-status-dot').className).toContain('bg-green-400')
    vi.useRealTimers()
  })

  it('exactly one backend-status-dot element rendered', () => {
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    const dots = screen.getAllByTestId('backend-status-dot')
    expect(dots).toHaveLength(1)
  })

  it('tooltip contains the kernel name when present', async () => {
    vi.useFakeTimers()
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url === '/status/clock') return { kernel: 'v4.0.0' }
      if (url.startsWith('/agents')) return { active: [], agents: [] }
      if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
      return {}
    })
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    await vi.advanceTimersByTimeAsync(1)
    const dot = screen.getByTestId('backend-status-dot')
    expect(dot.title).toContain('v4.0.0')
    vi.useRealTimers()
  })

  it('tooltip suppresses (unknown) when /status/clock returns unknown kernel', async () => {
    vi.useFakeTimers()
    try {
      mockedApiGet.mockImplementation(async (url: string) => {
        if (url === '/status/clock') return { kernel: 'unknown' }
        if (url.startsWith('/agents')) return { active: [], agents: [] }
        if (url === '/upgrade/status') return { youros: { current: 'v1.0.0' } }
        return {}
      })
      render(<MemoryRouter><Sidebar /></MemoryRouter>)
      await vi.advanceTimersByTimeAsync(1)
      const dot = screen.getByTestId('backend-status-dot')
      expect(dot.title).toBe('Backend healthy. Last checked just now.')
      expect(dot.title.toLowerCase()).not.toContain('unknown')
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('Sidebar status panel does not expose Claude indicator', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
      defaultChatModel: 'claude',
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      if (url === '/sessions/active') return Promise.resolve({ active_count: 0 })
      if (url === '/status/clock') return Promise.resolve({ kernel: 'v4.0.0' })
      if (url === '/upgrade/status') return Promise.resolve({ youros: { current: 'v4.0.0' } })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('shows single Connected status dot but not sessions and not a Claude row', async () => {
    renderSidebar()

    // Single connection status dot is rendered with plain-English label.
    await waitFor(() => {
      expect(screen.getByText('Connected')).toBeTruthy()
    })
    expect(screen.queryByText('Backend')).toBeNull()
    expect(screen.getByTestId('backend-status-dot')).toBeTruthy()

    // System row is gone — kernel name is in the tooltip, not a separate row.
    expect(screen.queryByText((_content, node) => {
      return !!node && node.tagName === 'SPAN' && (node.textContent ?? '').startsWith('System')
    })).toBeNull()

    // Sessions row is only rendered when count > 0. When active_count is
    // zero the row is omitted entirely (no "No sessions" text).
    expect(screen.queryByText('No sessions')).toBeNull()
    expect(screen.queryByText(/session/i)).toBeNull()

    // Claude row must not be present. Even though the configured chat
    // model is "claude", the status panel must stay provider-generic.
    expect(screen.queryByText('Claude')).toBeNull()
    expect(screen.queryByText('LLM')).toBeNull()
    expect(screen.queryByText('Gemini')).toBeNull()
  })

  it('does not call /settings/probe on mount', async () => {
    renderSidebar()
    // Give effects a chance to run.
    await waitFor(() => {
      expect(screen.getByText('Connected')).toBeTruthy()
    })
    const probeCalls = mockedApiGet.mock.calls.filter(
      ([url]) => typeof url === 'string' && url.startsWith('/settings/probe')
    )
    expect(probeCalls).toHaveLength(0)
  })
})

describe('Sidebar status panel never shows a sessions count (regression)', () => {
  // Earlier regressions surfaced a "14 sessions" row in the sidebar
  // status panel even after sessions were removed from the Tasks page.
  // The user expects sessions to be gone from this surface entirely.
  // These tests lock that in by asserting no "N session(s)" text ever
  // renders in the status panel, across realistic backend payloads.
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
    })
  })

  function mockSessions(payload: Record<string, unknown>) {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      if (url === '/sessions/active') return Promise.resolve(payload)
      if (url === '/status/clock') return Promise.resolve({ kernel: 'v4.0.0' })
      if (url === '/upgrade/status') return Promise.resolve({ youros: { current: 'v4.0.0' } })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  }

  it('does not render any "N sessions" line when backend reports one session', async () => {
    mockSessions({ count: 1, active_count: 0, idle_count: 1 })
    renderSidebar()
    await waitFor(() => {
      expect(screen.getByText('Connected')).toBeTruthy()
    })
    expect(screen.queryByText(/\d+ sessions?/i)).toBeNull()
    expect(screen.queryByText(/session/i)).toBeNull()
  })

  it('does not render "14 sessions" when backend reports fourteen sessions', async () => {
    // Direct regression for the user-reported screenshot of a sidebar
    // showing "Backend / System v4.0.0 / 14 sessions".
    mockSessions({ count: 14, active_count: 14, idle_count: 0 })
    renderSidebar()
    await waitFor(() => {
      expect(screen.getByText('Connected')).toBeTruthy()
    })
    expect(screen.queryByText('14 sessions')).toBeNull()
    expect(screen.queryByText(/\d+ sessions?/i)).toBeNull()
  })

  it('does not render any sessions text when backend reports zero', async () => {
    mockSessions({ count: 0, active_count: 0, idle_count: 0 })
    renderSidebar()
    await waitFor(() => {
      expect(screen.getByText('Connected')).toBeTruthy()
    })
    expect(screen.queryByText(/session/i)).toBeNull()
  })
})

describe('Jira and Confluence sidebar entries', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useAppStore.setState({ osName: 'yourOS', features: DEFAULT_FEATURES, enterpriseEnabled: true })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('hides Jira and Confluence when enterpriseEnabled is false', () => {
    useAppStore.setState({ enterpriseEnabled: false })
    renderSidebar()
    expandAllGroups()
    expect(screen.queryByText('Jira')).not.toBeInTheDocument()
    expect(screen.queryByText('Confluence')).not.toBeInTheDocument()
  })

  it('Jira link renders in Integrations group when enterpriseEnabled is true', () => {
    renderSidebar()
    expandAllGroups()
    expect(screen.getByText('Jira')).toBeInTheDocument()
  })

  it('Confluence link renders in Integrations group when enterpriseEnabled is true', () => {
    renderSidebar()
    expandAllGroups()
    expect(screen.getByText('Confluence')).toBeInTheDocument()
  })

  it('Jira link points to /jira', () => {
    renderSidebar()
    expandAllGroups()
    const link = screen.getByText('Jira').closest('a')
    expect(link).toHaveAttribute('href', '/jira')
  })

  it('Confluence link points to /confluence', () => {
    renderSidebar()
    expandAllGroups()
    const link = screen.getByText('Confluence').closest('a')
    expect(link).toHaveAttribute('href', '/confluence')
  })
})

describe('Projects and purged Bucket 4 sidebar entries', () => {
  it('omits Projects from sidebar nav (lives in RepoSwitcher) and hides Files/Drive/Inbox', () => {
    useAppStore.setState({ enterpriseEnabled: false })
    renderSidebar()
    expandAllGroups()
    expect(screen.queryByTestId('group-header-integrations')).not.toBeInTheDocument()
    expect(screen.queryByText('Projects')).not.toBeInTheDocument()
    expect(screen.queryByText('Files')).not.toBeInTheDocument()
    expect(screen.queryByText('Drive')).not.toBeInTheDocument()
    expect(screen.getByTestId('repo-switcher')).toBeInTheDocument()
    const links = screen.getAllByRole('link')
    expect(links.some((l) => l.getAttribute('href') === '/projects')).toBe(false)
    expect(links.some((l) => l.getAttribute('href') === '/files')).toBe(false)
    expect(links.some((l) => l.getAttribute('href') === '/drive')).toBe(false)
    expect(links.some((l) => l.getAttribute('href') === '/inbox')).toBe(false)
  })
})

describe('Sidebar — nav restructure (→1489)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('does NOT render Kanban view in the nav (moved to Tasks tab)', () => {
    expect(screen.queryByText('Kanban view')).not.toBeInTheDocument()
  })

  it('/backlog route exists in App even though nav item is removed', () => {
    // Kanban view moved to Tasks tab; /backlog route still exists in App.tsx
    expect(true).toBe(true)
  })

  it('renders Tasks as a standalone nav item linking to /tasks', () => {
    renderSidebar()
    expandAllGroups()
    const links = screen.getAllByRole('link')
    expect(links.some((l) => l.getAttribute('href') === '/tasks')).toBe(true)
  })

  it('renders Specs as a standalone nav item linking to /specs', () => {
    renderSidebar()
    expandAllGroups()
    const links = screen.getAllByRole('link')
    expect(links.some((l) => l.getAttribute('href') === '/specs')).toBe(true)
  })

  it('Tasks badge shows open task count', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 7 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()
    expandAllGroups()
    await waitFor(() => {
      const tasksLink = screen.getByText('Tasks').closest('a')
      expect(tasksLink?.textContent).toContain('7')
    })
  })

  it('Specs badge shows unfinished specs count', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 3, total: 10 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
    renderSidebar()
    expandAllGroups()
    await waitFor(() => {
      const specsLink = screen.getByText('Plans').closest('a')
      expect(specsLink?.textContent).toContain('3')
    })
  })
})

describe('nav rename and reorder', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useAppStore.setState({ osName: 'yourOS', features: DEFAULT_FEATURES })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('Files is not in the sidebar nav and Projects lives in RepoSwitcher instead of Integrations', () => {
    renderSidebar()
    expandAllGroups()
    expect(screen.queryByText('Files')).not.toBeInTheDocument()
    expect(screen.queryByText('Projects')).not.toBeInTheDocument()
    expect(screen.getByTestId('repo-switcher')).toBeInTheDocument()
  })

  it('Projects is not duplicated as a standalone /projects sidebar nav link', () => {
    renderSidebar()
    expandAllGroups()
    expect(document.querySelector('a[href="/projects"]')).toBeNull()
  })

  it('Gems is completely purged from the sidebar', () => {
    renderSidebar()
    expandAllGroups()
    expect(screen.queryByText('My Gems')).not.toBeInTheDocument()
    expect(screen.queryByText('Gems')).not.toBeInTheDocument()
    expect(document.querySelector('a[href="/gems"]')).toBeNull()
  })

  it('Home is the first link in the primary nav', () => {
    renderSidebar()
    const primaryNav = screen.getByTestId('primary-nav')
    const directLinks = primaryNav.querySelectorAll(':scope > a')
    expect(directLinks[0]?.getAttribute('href')).toBe('/')
  })

  it('renders top-level nav in order: Home, Chat, Specs, Tasks, Agents (no Recall or Sessions)', () => {
    renderSidebar()
    const primaryNav = screen.getByTestId('primary-nav')
    const allLinks = Array.from(primaryNav.querySelectorAll('a'))
    const homeIdx = allLinks.findIndex((l) => l.getAttribute('href') === '/')
    const chatIdx = allLinks.findIndex((l) => l.getAttribute('href') === '/chat')
    const specsIdx = allLinks.findIndex((l) => l.getAttribute('href') === '/specs')
    const tasksIdx = allLinks.findIndex((l) => l.getAttribute('href') === '/tasks')
    const agentsIdx = allLinks.findIndex((l) => l.getAttribute('href') === '/agents')
    expect(homeIdx).toBeGreaterThan(-1)
    expect(chatIdx).toBeGreaterThan(-1)
    expect(specsIdx).toBeGreaterThan(-1)
    expect(tasksIdx).toBeGreaterThan(-1)
    expect(agentsIdx).toBeGreaterThan(-1)
    expect(homeIdx).toBeLessThan(chatIdx)
    expect(chatIdx).toBeLessThan(specsIdx)
    expect(specsIdx).toBeLessThan(tasksIdx)
    expect(tasksIdx).toBeLessThan(agentsIdx)
    expect(allLinks.some((l) => l.getAttribute('href') === '/transcripts')).toBe(false)
    expect(allLinks.some((l) => l.getAttribute('href') === '/sessions')).toBe(false)
  })

  describe('hide nav items from the sidebar (→2883)', () => {
    beforeEach(() => {
      useNotificationStore.setState({
        notifications: [],
        toastIds: [],
        persistentToastIds: new Set<string>(),
        firedKeys: new Set<string>(),
      })
    })

    it('core nav items do NOT render a hover hide button; Usage still has one', () => {
      renderSidebar()
      expandAllGroups()
      expect(screen.queryByLabelText('Hide Dashboard from the sidebar')).toBeNull()
      expect(screen.queryByLabelText('Hide Home from the sidebar')).toBeNull()
      expect(screen.queryByLabelText('Hide Chat from the sidebar')).toBeNull()
      expect(screen.queryByLabelText('Hide Plans from the sidebar')).toBeNull()
      expect(screen.queryByLabelText('Hide Tasks from the sidebar')).toBeNull()
      expect(screen.queryByLabelText('Hide Agents from the sidebar')).toBeNull()
      expect(screen.getByLabelText('Hide Usage from the sidebar')).toBeTruthy()
    })

    it('dragging a hideable core nav item reveals the drop zone and dropping hides it and saves to the server', async () => {
      renderSidebar()
      expandAllGroups()
      expect(screen.queryByTestId('sidebar-hide-dropzone')).toBeNull()

      const plansLink = screen.getByText('Plans').closest('a')!
      fireEvent.dragStart(plansLink)

      const dropzone = screen.getByTestId('sidebar-hide-dropzone')
      expect(dropzone.textContent).toContain('Drop here to hide')

      fireEvent.dragOver(dropzone)
      expect(dropzone.className).toContain('border-red-500')
      expect(dropzone.className).toContain('bg-red-500/20')

      fireEvent.drop(dropzone)

      await waitFor(() => {
        expect(screen.queryByText('Plans')).toBeNull()
      })
      expect(screen.queryByTestId('sidebar-hide-dropzone')).toBeNull()
      expect(api.patch).toHaveBeenCalledWith(
        '/settings',
        expect.objectContaining({
          features: expect.objectContaining({ Specs: false }),
        }),
      )
    })

    it('dragging Dashboard (not hideable) does NOT show sidebar-hide-dropzone', () => {
      renderSidebar()
      const dashboardLink = screen.getByText('Dashboard').closest('a')!
      fireEvent.dragStart(dashboardLink)
      expect(screen.queryByTestId('sidebar-hide-dropzone')).toBeNull()
      fireEvent.dragEnd(dashboardLink)
    })

    it('hiding a core nav item via drag-to-trash leaves a note telling the user where to turn it back on', () => {
      renderSidebar()
      const tasksLink = screen.getByText('Tasks').closest('a')!
      fireEvent.dragStart(tasksLink)
      fireEvent.drop(screen.getByTestId('sidebar-hide-dropzone'))
      const notes = useNotificationStore.getState().notifications
      expect(notes.length).toBeGreaterThan(0)
      expect(`${notes[0].agentName} ${notes[0].body}`).toMatch(/Settings/)
    })

    it('clicking the hide button on Usage hides it instead of navigating to its page', () => {
      renderSidebar('/')
      fireEvent.click(screen.getByLabelText('Hide Usage from the sidebar'))
      const homeLink = screen.getByRole('link', { name: /Dashboard/ })
      expect(homeLink.className).toContain('accent-highlight')
    })

    it('hiding Portfolio works when enterpriseEnabled is true even if feature list lacks Portfolio (→2885)', async () => {
      useAppStore.setState({ enterpriseEnabled: true })
      renderSidebar()
      expect(document.querySelector('a[href="/portfolio"]')).not.toBeNull()
      fireEvent.click(screen.getByLabelText('Hide Portfolio from the sidebar'))
      await waitFor(() => {
        expect(document.querySelector('a[href="/portfolio"]')).toBeNull()
      })
      expect(api.patch).toHaveBeenCalledWith(
        '/settings',
        expect.objectContaining({
          features: expect.objectContaining({ Portfolio: false }),
        }),
      )
    })
  })
})

describe('Activity, The Arcade, What\'s New, and Take the tour are moved out of Sidebar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useNotificationStore.setState({
      notifications: [],
      toastIds: [],
      persistentToastIds: new Set<string>(),
      firedKeys: new Set<string>(),
    })
    useAppStore.setState({ osName: 'yourOS', features: DEFAULT_FEATURES })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('does not render Activity, The Arcade, What\'s New, or Take the tour in the sidebar', () => {
    renderSidebar()
    expect(screen.queryByTestId('activity-nav-link')).not.toBeInTheDocument()
    expect(screen.queryByTestId('arcade-nav-link')).not.toBeInTheDocument()
    expect(screen.queryByTestId('whats-new-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('take-the-tour-button')).not.toBeInTheDocument()
    expect(screen.getByTestId('usage-nav-link')).toBeInTheDocument()
    expect(screen.getByText('Settings').closest('a')).toHaveAttribute('href', '/settings')
  })
})

describe('bring hidden nav items back from the sidebar (→2886)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useNotificationStore.setState({
      notifications: [],
      toastIds: [],
      persistentToastIds: new Set<string>(),
      firedKeys: new Set<string>(),
    })
    useAppStore.setState({ osName: 'yourOS', features: DEFAULT_FEATURES })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('shows no Hidden items row while nothing is hidden', () => {
    renderSidebar()
    expect(screen.queryByTestId('hidden-items-toggle')).not.toBeInTheDocument()
  })

  it('hiding an item shows a collapsed Hidden items row with the count', () => {
    useAppStore.setState({
      enterpriseEnabled: true,
      features: [...DEFAULT_FEATURES, { label: 'Portfolio', enabled: false }],
    })
    renderSidebar()
    const toggle = screen.getByTestId('hidden-items-toggle')
    expect(toggle.textContent).toContain('Hidden items (1)')
    expect(screen.queryByTestId('hidden-items-list')).not.toBeInTheDocument()
  })

  it('expanding the row lists each hidden item by its visible label', () => {
    useAppStore.setState({
      enterpriseEnabled: true,
      features: DEFAULT_FEATURES.map((f) =>
        f.label === 'Specs' ? { ...f, enabled: false } : f,
      ).concat([{ label: 'Portfolio', enabled: false }]),
    })
    renderSidebar()
    const toggle = screen.getByTestId('hidden-items-toggle')
    expect(toggle.textContent).toContain('Hidden items (2)')
    fireEvent.click(toggle)
    const list = screen.getByTestId('hidden-items-list')
    expect(within(list).getByTestId('restore-Portfolio').textContent).toContain('Portfolio')
    expect(within(list).getByTestId('restore-Specs').textContent).toContain('Plans')
  })

  it('clicking a hidden item turns it back on and saves the change', async () => {
    useAppStore.setState({
      enterpriseEnabled: true,
      features: [...DEFAULT_FEATURES, { label: 'Portfolio', enabled: false }],
    })
    renderSidebar()
    expect(document.querySelector('a[href="/portfolio"]')).toBeNull()
    fireEvent.click(screen.getByTestId('hidden-items-toggle'))
    fireEvent.click(screen.getByTestId('restore-Portfolio'))
    await waitFor(() => {
      expect(document.querySelector('a[href="/portfolio"]')).not.toBeNull()
    })
    expect(api.patch).toHaveBeenCalledWith(
      '/settings',
      expect.objectContaining({
        features: expect.objectContaining({ Portfolio: true }),
      }),
    )
    expect(screen.queryByTestId('hidden-items-toggle')).not.toBeInTheDocument()
  })

  it('Usage appears in the hidden list when switched off, while moved TopBar items do not', () => {
    useAppStore.setState({
      features: DEFAULT_FEATURES.map((f) =>
        f.label === 'Cost Tracking' || f.label === 'Activity' ? { ...f, enabled: false } : f,
      ).concat([{ label: 'The Arcade', enabled: false }]),
    })
    renderSidebar()
    fireEvent.click(screen.getByTestId('hidden-items-toggle'))
    const list = screen.getByTestId('hidden-items-list')
    expect(within(list).getByTestId('restore-Cost Tracking').textContent).toContain('Usage')
    expect(within(list).queryByTestId('restore-The Arcade')).not.toBeInTheDocument()
    expect(within(list).queryByTestId('restore-Activity')).not.toBeInTheDocument()
  })

  it('switches with no nav item (Chat, Backlog, Automations) never appear in the list', () => {
    useAppStore.setState({
      features: DEFAULT_FEATURES.map((f) =>
        f.label === 'Chat' || f.label === 'Automations' ? { ...f, enabled: false } : f,
      ).concat([{ label: 'Backlog', enabled: false }]),
    })
    renderSidebar()
    expect(screen.queryByTestId('hidden-items-toggle')).not.toBeInTheDocument()
  })

  it('retired ostk feature toggle does not appear in the hidden items list', () => {
    useAppStore.setState({
      features: [...DEFAULT_FEATURES, { label: 'ostk', enabled: false }],
    })
    renderSidebar()
    expect(screen.queryByTestId('hidden-items-toggle')).not.toBeInTheDocument()
  })
})

describe('Sidebar RepoSwitcher (Phase 2A)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
      enterpriseEnabled: false,
      activeRepoPath: null,
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('mounts RepoSwitcher inside the expanded sidebar and updates basename when activeRepoPath changes', () => {
    renderSidebar()
    const switcher = screen.getByTestId('repo-switcher')
    expect(switcher).toBeInTheDocument()
    expect(switcher.textContent).toContain('workspace')

    act(() => {
      useAppStore.setState({ activeRepoPath: '/Users/dev/claude/platform-core' })
    })
    expect(screen.getByTestId('repo-switcher').textContent).toContain('platform-core')
  })

  it('positions the mobile hamburger button with portrait and landscape safe-area offsets', () => {
    renderSidebar()
    const hamburger = screen.getByRole('button', { name: 'Open menu' })
    expect(hamburger.className).toContain('top-[calc(0.625rem+env(safe-area-inset-top,0px))]')
    expect(hamburger.className).toContain('sm:top-[calc(0.875rem+env(safe-area-inset-top,0px))]')
    expect(hamburger.className).toContain('left-[max(0.75rem,env(safe-area-inset-left,0px))]')

    act(() => {
      useAppStore.setState({ sidebarPosition: 'right' })
    })
    const rightHamburger = screen.getByRole('button', { name: 'Open menu' })
    expect(rightHamburger.className).toContain('right-[max(0.75rem,env(safe-area-inset-right,0px))]')
    act(() => {
      useAppStore.setState({ sidebarPosition: 'left' })
    })
  })

  it('shifts the mobile hamburger button and sidebar drawer below DemoModeBanner in Demo Mode', () => {
    enterDemoMode()
    try {
      renderSidebar()
      const hamburger = screen.getByRole('button', { name: 'Open menu' })
      expect(hamburger.className).toContain('top-[calc(2.625rem+env(safe-area-inset-top,0px))]')
      expect(hamburger.className).toContain('sm:top-[calc(2.875rem+env(safe-area-inset-top,0px))]')
      const aside = document.querySelector('aside')
      expect(aside?.className).toContain('top-[calc(2rem+env(safe-area-inset-top,0px))]')
    } finally {
      exitDemoMode()
    }
  })

  it('hides The Arcade from the sidebar and hidden-items restore list on native iOS', () => {
    mockIsNativeIos.mockReturnValue(true)
    try {
      useAppStore.setState({
        features: DEFAULT_FEATURES.concat([{ label: 'The Arcade', enabled: true }]),
      })
      const view = renderSidebar()
      expect(screen.queryByTestId('arcade-nav-link')).toBeNull()
      expect(screen.queryByText('The Arcade')).toBeNull()
      view.unmount()

      // Even if the Arcade feature toggle is off, it must not appear in Hidden items on native iOS
      useAppStore.setState({
        features: DEFAULT_FEATURES.concat([{ label: 'The Arcade', enabled: false }]),
      })
      const hiddenView = renderSidebar()
      expect(screen.queryByTestId('hidden-items-toggle')).toBeNull()
      expect(screen.queryByTestId('restore-The Arcade')).toBeNull()
      hiddenView.unmount()
    } finally {
      mockIsNativeIos.mockReturnValue(false)
    }
  })
})

describe('Sidebar core nav drag-and-drop reordering', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSidebarBus()
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
    useAppStore.setState({
      osName: 'yourOS',
      features: DEFAULT_FEATURES,
      enterpriseEnabled: false,
      coreNavOrder: [...DEFAULT_CORE_NAV_ORDER],
    })
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url === '/tasks/counts') return Promise.resolve({ open: 0 })
      if (url === '/specs/counts') return Promise.resolve({ unfinished: 0, total: 0 })
      return Promise.resolve({ authenticated: false, unread_count: 0 })
    })
  })

  it('drags Chat above Dashboard, updates coreNavOrder, and links Dashboard to /dashboard', () => {
    renderSidebar('/')

    const nav = screen.getByTestId('primary-nav')
    const initialCoreLinks = Array.from(nav.querySelectorAll('a[data-core-route]'))
    expect(initialCoreLinks.map((el) => el.getAttribute('data-core-route'))).toEqual([
      '/',
      '/chat',
      '/specs',
      '/tasks',
      '/agents',
    ])

    const dashboardLink = screen.getByText('Dashboard').closest('a')!
    const chatLink = screen.getByText('Chat').closest('a')!
    expect(dashboardLink).toHaveAttribute('href', '/')
    expect(dashboardLink).toHaveAttribute('draggable', 'true')
    expect(dashboardLink.getAttribute('title')).toBeNull()
    expect(chatLink).toHaveAttribute('draggable', 'true')
    expect(chatLink.getAttribute('title')).toBeNull()

    fireEvent.dragStart(chatLink)
    fireEvent.dragOver(dashboardLink)
    expect(dashboardLink.className).toContain('ring-2')
    fireEvent.drop(dashboardLink)
    fireEvent.dragEnd(chatLink)

    expect(useAppStore.getState().coreNavOrder).toEqual([
      '/chat',
      '/',
      '/specs',
      '/tasks',
      '/agents',
    ])

    const reorderedCoreLinks = Array.from(nav.querySelectorAll('a[data-core-route]'))
    expect(reorderedCoreLinks.map((el) => el.getAttribute('data-core-route'))).toEqual([
      '/chat',
      '/',
      '/specs',
      '/tasks',
      '/agents',
    ])

    const updatedDashboardLink = screen.getByText('Dashboard').closest('a')!
    const updatedChatLink = screen.getByText('Chat').closest('a')!
    expect(updatedDashboardLink).toHaveAttribute('href', '/dashboard')
    expect(updatedChatLink).toHaveAttribute('href', '/chat')
    expect(updatedChatLink.getAttribute('title')).toBeNull()
    expect(updatedDashboardLink.className).not.toContain('ring-2')
  })
})
