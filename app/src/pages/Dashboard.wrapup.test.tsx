import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Dashboard from './Dashboard'
import Settings from './Settings'
import { useAppStore } from '../stores/app'

const mockNavigate = vi.fn()

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: vi.fn().mockReturnValue(false),
  isSubscribed: vi.fn().mockResolvedValue(false),
  subscribe: vi.fn().mockResolvedValue({ ok: false, reason: 'error' }),
  unsubscribe: vi.fn().mockResolvedValue(false),
}))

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

import { api } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)
const mockedApiPatch = vi.mocked(api.patch)

const baseDashboardData = {
  counts: { open: 3, closed: 5, p0: 1, p1: 2, p2: 0 },
  focus: [{ id: 't-1', title: 'Review roadmap draft', priority: 'P1' }],
  recent_tasks: [],
  hay_count: 0,
  ostk_status: 'running',
}

const sampleWrapupPayload = {
  show: true,
  dismissed: false,
  summary: 'You closed 2 tasks and completed 2 agent runs today.',
  closed_today: [
    { id: 'c-1', title: 'Ship briefing schedule controls' },
    { id: 'c-2', title: 'Fix calendar daylight offset' },
  ],
  carry_over_tasks: [
    { id: 'o-1', title: 'Finalize Q3 launch checklist', priority: 'P1' },
  ],
  agent_runs_today: [
    { id: 'a-1', name: 'Release verifier', status: 'completed' },
    { id: 'a-2', name: 'Docs updater', status: 'completed' },
  ],
  tomorrow_first_event: {
    title: 'Design sync',
    time: '9:30 AM',
  },
}

function renderDashboard() {
  return render(
    <MemoryRouter>
      <Dashboard />
    </MemoryRouter>,
  )
}

function renderSettings() {
  return render(
    <MemoryRouter>
      <Settings />
    </MemoryRouter>,
  )
}

describe('Dashboard Morning Briefing reminders and Daily Wrap-Up', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    localStorage.setItem('myos-tour-complete', 'true')
    useAppStore.setState({
      chatOpen: false,
      osName: 'yourOS',
      darkMode: true,
      showTour: false,
      enterpriseEnabled: false,
      dashboardWidgets: ['briefing', 'todays_focus'],
    })
    mockedApiPost.mockResolvedValue({})
    mockedApiPatch.mockResolvedValue({})
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders reminders_today inside the Morning Briefing card when present', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 5, 10, 9, 0, 0))

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/dashboard') return Promise.resolve(baseDashboardData)
      if (path === '/dashboard/summary') return Promise.resolve({ bullets: [] })
      if (path === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (path === '/settings') {
        return Promise.resolve({
          briefing_enabled: true,
          briefing_morning_time: '08:30',
          briefing_wrapup_enabled: true,
          briefing_evening_time: '17:30',
        })
      }
      if (path === '/briefing') {
        return Promise.resolve({
          show: true,
          briefing: 'You have 2 meetings and 1 priority task today.',
          action_items: [],
          reminders_today: [
            { id: 'rem-1', text: 'Send notes to Alex', fire_at_local: '2:00 PM' },
            { id: 'rem-2', text: 'Pick up prescription', time: '5:15 PM' },
          ],
        })
      }
      return Promise.resolve({})
    })

    renderDashboard()

    const remindersBox = await screen.findByTestId('briefing-reminders-today')
    expect(within(remindersBox).getByText("Today's reminders")).toBeInTheDocument()
    expect(within(remindersBox).getByText('Send notes to Alex')).toBeInTheDocument()
    expect(within(remindersBox).getByText('2:00 PM')).toBeInTheDocument()
    expect(within(remindersBox).getByText('Pick up prescription')).toBeInTheDocument()
    expect(within(remindersBox).getByText('5:15 PM')).toBeInTheDocument()
  })

  it('clicking Daily Wrap-Up tab fetches /briefing/wrapup, starts collapsed by default, and toggles detail panels via stat tiles', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 5, 10, 10, 0, 0))

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/dashboard') return Promise.resolve(baseDashboardData)
      if (path === '/dashboard/summary') return Promise.resolve({ bullets: [] })
      if (path === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (path === '/settings') {
        return Promise.resolve({
          briefing_enabled: true,
          briefing_wrapup_enabled: true,
          briefing_evening_time: '17:30',
        })
      }
      if (path === '/briefing') {
        return Promise.resolve({
          show: true,
          briefing: 'Good morning summary.',
          action_items: [],
        })
      }
      if (path === '/briefing/wrapup') {
        return Promise.resolve(sampleWrapupPayload)
      }
      return Promise.resolve({})
    })

    renderDashboard()

    await screen.findByText('Good morning summary.')
    expect(screen.getByTestId('briefing-mode-tabs')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('briefing-tab-wrapup'))

    const panel = await screen.findByTestId('daily-wrapup-panel')
    expect(mockedApiGet).toHaveBeenCalledWith('/briefing/wrapup')
    expect(within(panel).getByText('You closed 2 tasks and completed 2 agent runs today.')).toBeInTheDocument()
    expect(within(panel).getByText(/Design sync/)).toBeInTheDocument()
    expect(within(panel).getByText(/9:30 AM/)).toBeInTheDocument()

    // All 4 stat tiles start collapsed by default with zero detail panels visible.
    const closedTile = within(panel).getByTestId('wrapup-stat-closed')
    const carryOverTile = within(panel).getByTestId('wrapup-stat-carryover')
    const agentsTile = within(panel).getByTestId('wrapup-stat-agents')
    const commitsTile = within(panel).getByTestId('wrapup-stat-commits')

    expect(closedTile).toHaveAttribute('aria-expanded', 'false')
    expect(carryOverTile).toHaveAttribute('aria-expanded', 'false')
    expect(agentsTile).toHaveAttribute('aria-expanded', 'false')
    expect(commitsTile).toHaveAttribute('aria-expanded', 'false')
    expect(within(panel).queryByTestId('wrapup-section-closed')).toBeNull()
    expect(within(panel).queryByTestId('wrapup-section-carryover')).toBeNull()
    expect(within(panel).queryByTestId('wrapup-section-agents')).toBeNull()
    expect(within(panel).queryByTestId('wrapup-section-commits')).toBeNull()

    // Click Closed tile to expand Closed today details.
    fireEvent.click(closedTile)
    expect(closedTile).toHaveAttribute('aria-expanded', 'true')
    expect(within(panel).getByText('Ship briefing schedule controls')).toBeInTheDocument()
    expect(within(panel).getByText('Fix calendar daylight offset')).toBeInTheDocument()

    // Click Carry over tile to switch to Carrying over details.
    fireEvent.click(carryOverTile)
    expect(closedTile).toHaveAttribute('aria-expanded', 'false')
    expect(carryOverTile).toHaveAttribute('aria-expanded', 'true')
    expect(within(panel).queryByTestId('wrapup-section-closed')).toBeNull()
    expect(within(panel).getByText('Finalize Q3 launch checklist')).toBeInTheDocument()

    // Click Agents tile to switch to Agents details.
    fireEvent.click(agentsTile)
    expect(carryOverTile).toHaveAttribute('aria-expanded', 'false')
    expect(agentsTile).toHaveAttribute('aria-expanded', 'true')
    expect(within(panel).getByText('Release verifier')).toBeInTheDocument()
    expect(within(panel).getByText('Docs updater')).toBeInTheDocument()

    // Clicking the already-selected tile collapses it back to null.
    fireEvent.click(agentsTile)
    expect(agentsTile).toHaveAttribute('aria-expanded', 'false')
    expect(within(panel).queryByTestId('wrapup-section-agents')).toBeNull()
  })

  it('clicking Dismiss on Daily Wrap-Up posts /briefing/wrapup/dismiss and marks it dismissed cleanly', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 5, 10, 10, 0, 0))

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/dashboard') return Promise.resolve(baseDashboardData)
      if (path === '/dashboard/summary') return Promise.resolve({ bullets: [] })
      if (path === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (path === '/settings') {
        return Promise.resolve({
          briefing_enabled: true,
          briefing_wrapup_enabled: true,
          briefing_evening_time: '17:30',
        })
      }
      if (path === '/briefing') {
        return Promise.resolve({
          show: true,
          briefing: 'Good morning summary.',
          action_items: [],
        })
      }
      if (path === '/briefing/wrapup') {
        return Promise.resolve(sampleWrapupPayload)
      }
      return Promise.resolve({})
    })

    renderDashboard()

    await screen.findByText('Good morning summary.')
    fireEvent.click(screen.getByTestId('briefing-tab-wrapup'))

    const panel = await screen.findByTestId('daily-wrapup-panel')
    const dismissBtn = within(panel).getByRole('button', { name: /dismiss/i })
    fireEvent.click(dismissBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/briefing/wrapup/dismiss', {})
    })
    expect(screen.queryByTestId('daily-wrapup-panel')).toBeNull()
    expect(screen.getByText(/daily wrap-up was dismissed/i)).toBeInTheDocument()
  })

  it('defaults to Daily Wrap-Up after evening time when enabled and not dismissed', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 5, 10, 18, 0, 0))

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/dashboard') return Promise.resolve(baseDashboardData)
      if (path === '/dashboard/summary') return Promise.resolve({ bullets: [] })
      if (path === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (path === '/settings') {
        return Promise.resolve({
          briefing_enabled: true,
          briefing_wrapup_enabled: true,
          briefing_evening_time: '17:30',
        })
      }
      if (path === '/briefing') {
        return Promise.resolve({
          show: true,
          briefing: 'Good morning summary.',
          action_items: [],
        })
      }
      if (path === '/briefing/wrapup') {
        return Promise.resolve(sampleWrapupPayload)
      }
      return Promise.resolve({})
    })

    renderDashboard()

    const panel = await screen.findByTestId('daily-wrapup-panel')
    expect(within(panel).getByText('You closed 2 tasks and completed 2 agent runs today.')).toBeInTheDocument()
    expect(screen.getByTestId('briefing-tab-wrapup')).toHaveAttribute('aria-pressed', 'true')
  })

  it('renders compact 4-stat bar including commits_today and omits empty detail sections', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 5, 10, 10, 0, 0))

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/dashboard') return Promise.resolve(baseDashboardData)
      if (path === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (path === '/settings') {
        return Promise.resolve({
          briefing_enabled: true,
          briefing_wrapup_enabled: true,
          briefing_evening_time: '17:30',
        })
      }
      if (path === '/briefing') {
        return Promise.resolve({
          show: true,
          briefing: 'Good morning summary.',
          action_items: [],
        })
      }
      if (path === '/briefing/wrapup') {
        return Promise.resolve({
          show: true,
          dismissed: false,
          summary: 'Busy coding day with 2 commits.',
          closed_today: [],
          carry_over_tasks: [],
          agent_runs_today: [],
          commits_today: [
            { sha: 'abcdef123456', message: 'Polish Home dashboard layout' },
            { sha: '1234567890ab', message: 'Add Agenda calendar default' },
          ],
        })
      }
      return Promise.resolve({})
    })

    renderDashboard()
    await screen.findByText('Good morning summary.')
    fireEvent.click(screen.getByTestId('briefing-tab-wrapup'))

    const panel = await screen.findByTestId('daily-wrapup-panel')
    const statsBar = within(panel).getByTestId('wrapup-stats-bar')
    expect(within(statsBar).getByTestId('wrapup-stat-closed')).toHaveTextContent('Closed')
    expect(within(statsBar).getByTestId('wrapup-stat-closed')).toHaveTextContent('0')
    expect(within(statsBar).getByTestId('wrapup-stat-carryover')).toHaveTextContent('Carry over')
    expect(within(statsBar).getByTestId('wrapup-stat-carryover')).toHaveTextContent('0')
    expect(within(statsBar).getByTestId('wrapup-stat-agents')).toHaveTextContent('Agents')
    expect(within(statsBar).getByTestId('wrapup-stat-agents')).toHaveTextContent('0')
    expect(within(statsBar).getByTestId('wrapup-stat-commits')).toHaveTextContent('Commits')
    expect(within(statsBar).getByTestId('wrapup-stat-commits')).toHaveTextContent('2')

    // All detail sections start collapsed by default.
    expect(within(panel).queryByTestId('wrapup-section-closed')).toBeNull()
    expect(within(panel).queryByTestId('wrapup-section-carryover')).toBeNull()
    expect(within(panel).queryByTestId('wrapup-section-agents')).toBeNull()
    expect(within(panel).queryByTestId('wrapup-section-commits')).toBeNull()

    // Clicking the Commits stat tile reveals short sha and commit messages.
    const commitsTile = within(statsBar).getByTestId('wrapup-stat-commits')
    fireEvent.click(commitsTile)
    expect(commitsTile).toHaveAttribute('aria-expanded', 'true')
    const commitsSection = within(panel).getByTestId('wrapup-section-commits')
    expect(within(commitsSection).getByText('abcdef1')).toBeInTheDocument()
    expect(within(commitsSection).getByText('Polish Home dashboard layout')).toBeInTheDocument()
    expect(within(commitsSection).getByText('Add Agenda calendar default')).toBeInTheDocument()

    // Clicking Commits again collapses it back.
    fireEvent.click(commitsTile)
    expect(commitsTile).toHaveAttribute('aria-expanded', 'false')
    expect(within(panel).queryByTestId('wrapup-section-commits')).toBeNull()
  })

  it('caps wrap-up lists at 5 items and toggles between View all (N) and Show fewer', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 5, 10, 10, 0, 0))

    const closedItems = Array.from({ length: 7 }, (_, i) => ({
      id: `closed-${i + 1}`,
      title: `Closed task ${i + 1}`,
    }))
    const commitItems = Array.from({ length: 6 }, (_, i) => ({
      sha: `a00000${i + 1}beef`,
      message: `Commit message ${i + 1}`,
    }))

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/dashboard') return Promise.resolve(baseDashboardData)
      if (path === '/dashboard/compounds') return Promise.resolve({ top: null, all: [] })
      if (path === '/settings') {
        return Promise.resolve({
          briefing_enabled: true,
          briefing_wrapup_enabled: true,
          briefing_evening_time: '17:30',
        })
      }
      if (path === '/briefing') {
        return Promise.resolve({
          show: true,
          briefing: 'Good morning summary.',
          action_items: [],
        })
      }
      if (path === '/briefing/wrapup') {
        return Promise.resolve({
          show: true,
          dismissed: false,
          summary: 'Big sprint day.',
          closed_today: closedItems,
          carry_over_tasks: [],
          agent_runs_today: [],
          commits_today: commitItems,
        })
      }
      return Promise.resolve({})
    })

    renderDashboard()
    await screen.findByText('Good morning summary.')
    fireEvent.click(screen.getByTestId('briefing-tab-wrapup'))

    const panel = await screen.findByTestId('daily-wrapup-panel')

    // Closed today capped at 5 after clicking Closed stat tile
    fireEvent.click(within(panel).getByTestId('wrapup-stat-closed'))
    const closedSection = within(panel).getByTestId('wrapup-section-closed')
    expect(within(closedSection).getByText('Closed task 1')).toBeInTheDocument()
    expect(within(closedSection).getByText('Closed task 5')).toBeInTheDocument()
    expect(within(closedSection).queryByText('Closed task 6')).toBeNull()
    expect(within(closedSection).queryByText('Closed task 7')).toBeNull()

    const expandClosed = within(closedSection).getByTestId('wrapup-expand-closed')
    expect(expandClosed).toHaveTextContent('View all (7)')
    fireEvent.click(expandClosed)
    expect(within(closedSection).getByText('Closed task 6')).toBeInTheDocument()
    expect(within(closedSection).getByText('Closed task 7')).toBeInTheDocument()
    expect(expandClosed).toHaveTextContent('Show fewer')

    fireEvent.click(expandClosed)
    expect(within(closedSection).queryByText('Closed task 6')).toBeNull()
    expect(expandClosed).toHaveTextContent('View all (7)')

    // Commits today capped at 5 after clicking Commits stat tile
    fireEvent.click(within(panel).getByTestId('wrapup-stat-commits'))
    const commitsSection = within(panel).getByTestId('wrapup-section-commits')
    expect(within(commitsSection).getByText('Commit message 5')).toBeInTheDocument()
    expect(within(commitsSection).queryByText('Commit message 6')).toBeNull()

    const expandCommits = within(commitsSection).getByTestId('wrapup-expand-commits')
    expect(expandCommits).toHaveTextContent('View all (6)')
    fireEvent.click(expandCommits)
    expect(within(commitsSection).getByText('Commit message 6')).toBeInTheDocument()
    expect(expandCommits).toHaveTextContent('Show fewer')
  })
})

describe('Settings briefing and daily wrap-up schedule controls', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      enterpriseEnabled: false,
      features: [
        { label: 'Chat', enabled: true },
        { label: 'Tasks', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Specs', enabled: true },
        { label: 'Recall', enabled: true },
        { label: 'Cost Tracking', enabled: true },
      ],
    })
    mockedApiPatch.mockResolvedValue({})
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/settings') {
        return Promise.resolve({
          briefing_enabled: true,
          briefing_morning_time: '08:30',
          briefing_wrapup_enabled: true,
          briefing_evening_time: '17:30',
        })
      }
      return Promise.resolve({})
    })
  })

  it('renders Morning briefing time, Daily wrap-up toggle, and Evening wrap-up time and persists updates via PATCH /settings', async () => {
    renderSettings()

    fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))

    const morningInput = screen.getByTestId('briefing-morning-time-input') as HTMLInputElement
    const wrapupToggle = screen.getByTestId('briefing-wrapup-toggle')
    const eveningInput = screen.getByTestId('briefing-evening-time-input') as HTMLInputElement

    await waitFor(() => {
      expect(morningInput.value).toBe('08:30')
      expect(wrapupToggle).toHaveAttribute('aria-checked', 'true')
      expect(eveningInput.value).toBe('17:30')
    })

    fireEvent.change(morningInput, { target: { value: '07:45' } })
    expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { briefing_morning_time: '07:45' })

    fireEvent.click(wrapupToggle)
    expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { briefing_wrapup_enabled: false })
    expect(wrapupToggle).toHaveAttribute('aria-checked', 'false')

    fireEvent.change(eveningInput, { target: { value: '18:15' } })
    expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { briefing_evening_time: '18:15' })
  })
})
