import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { BrowserRouter } from 'react-router-dom'
import TopBar from './TopBar'
import FocusDigestModal from './FocusDigestModal'
import { useNotificationStore } from '../stores/notifications'
import { useNotificationsStore } from '../stores/notificationsStore'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('../hooks/useNotificationsFeed', () => ({
  useNotificationsFeed: vi.fn(),
}))

vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: vi.fn().mockReturnValue(false),
  isSubscribed: vi.fn().mockResolvedValue(false),
  subscribe: vi.fn().mockResolvedValue(false),
  unsubscribe: vi.fn().mockResolvedValue(false),
}))

import { api } from '../lib/api'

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

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)
let fetchSpy: ReturnType<typeof vi.spyOn>

function mockFocusStatusResponse(status: Record<string, unknown>) {
  fetchSpy.mockResolvedValueOnce({
    ok: true,
    json: async () => status,
  } as Response)
}

function renderTopBar() {
  return render(
    <BrowserRouter>
      <TopBar />
    </BrowserRouter>,
  )
}

describe('Focus Timer in TopBar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useRealTimers()
    useNotificationStore.setState({
      notifications: [],
      toastIds: [],
      firedKeys: new Set<string>(),
      persistentToastIds: new Set<string>(),
    })
    useNotificationsStore.setState({
      notifications: [],
      wsConnected: false,
      snapshotReceived: false,
    })
    useAppStore.setState({
      osName: 'yourOS',
      chatOpen: false,
      chatWidth: 400,
    })
    fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: true,
      json: async () => ({
        active: false,
        suppressed_count: 0,
        pending_digest: false,
      }),
    } as Response)
    mockedApiGet.mockResolvedValue({})
    mockedApiPost.mockResolvedValue({})
  })

  afterEach(() => {
    fetchSpy?.mockRestore()
    vi.useRealTimers()
  })

  it('opens preset popover with 15m/30m/60m/90m and starts 30m focus countdown pill', async () => {
    mockedApiPost.mockResolvedValueOnce({
      active: true,
      duration_minutes: 30,
      remaining_seconds: 1800,
      suppressed_count: 0,
    })

    renderTopBar()

    const focusBtn = await screen.findByTestId('focus-timer-btn')
    fireEvent.click(focusBtn)

    const popover = screen.getByTestId('focus-timer-popover')
    expect(popover).toBeInTheDocument()
    expect(screen.getByTestId('focus-preset-15')).toHaveTextContent('15m')
    expect(screen.getByTestId('focus-preset-30')).toHaveTextContent('30m')
    expect(screen.getByTestId('focus-preset-60')).toHaveTextContent('60m')
    expect(screen.getByTestId('focus-preset-90')).toHaveTextContent('90m')
    expect(popover).toHaveTextContent(
      'Holds non-urgent alerts until time is up. Urgent approvals still come through.',
    )

    fireEvent.click(screen.getByTestId('focus-preset-30'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/focus/start', {
        duration_minutes: 30,
      })
    })

    const activePill = await screen.findByTestId('focus-timer-active-pill')
    expect(activePill).toBeInTheDocument()
    expect(activePill).toHaveTextContent('30:00')
    expect(activePill).toHaveTextContent('30m')
  })

  it('ends active focus early and opens FocusDigestModal with held alerts and completed work', async () => {
    mockFocusStatusResponse({
      active: true,
      duration_minutes: 30,
      remaining_seconds: 900,
      suppressed_count: 2,
      pending_digest: false,
    })
    mockedApiPost.mockResolvedValueOnce({
      ended: true,
      digest: {
        suppressed_count: 2,
        suppressed_items: [
          {
            id: 'n1',
            kind: 'notification',
            title: 'Sync completed',
            body: 'Calendar synced cleanly',
          },
          {
            id: 'n2',
            kind: 'reminder',
            title: 'Reminder: stretch',
            body: 'Take a 5 minute break',
          },
        ],
        completed_agents: [
          {
            name: 'agent-docs',
            status: 'completed',
            summary: 'Updated README install steps',
          },
        ],
        completed_tasks: [
          { id: 't1', title: 'Review quarterly metrics', status: 'done' },
        ],
        artifacts_created: [],
        summary: 'While you focused, 1 notification and 1 reminder were held.',
      },
      status: {
        active: false,
        remaining_seconds: 0,
        suppressed_count: 0,
        pending_digest: true,
      },
    })

    renderTopBar()

    const activePill = await screen.findByTestId('focus-timer-active-pill')
    expect(activePill).toHaveTextContent('15:00')

    fireEvent.click(activePill)
    const popover = screen.getByTestId('focus-timer-popover')
    expect(popover).toHaveTextContent('2')

    const endBtn = screen.getByTestId('focus-end-early-btn')
    expect(endBtn).toHaveTextContent(/End focus & view digest/i)
    fireEvent.click(endBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/focus/stop')
    })

    const modal = await screen.findByTestId('focus-digest-modal')
    expect(modal).toBeInTheDocument()
    expect(modal).toHaveTextContent('Focus session complete')
    expect(modal).toHaveTextContent('Sync completed')
    expect(modal).toHaveTextContent('Reminder: stretch')
    expect(modal).toHaveTextContent('agent-docs')
    expect(modal).toHaveTextContent('Updated README install steps')
    expect(modal).toHaveTextContent('Review quarterly metrics')
  })

  it('mounts with an already-active focus session from GET /focus/status and ticks down', async () => {
    vi.useFakeTimers()
    mockFocusStatusResponse({
      active: true,
      duration_minutes: 30,
      remaining_seconds: 1785,
      suppressed_count: 1,
      pending_digest: false,
    })

    renderTopBar()

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    const pill = screen.getByTestId('focus-timer-active-pill')
    expect(pill).toHaveTextContent('Focus 29:45')

    await act(async () => {
      vi.advanceTimersByTime(2000)
    })

    expect(screen.getByTestId('focus-timer-active-pill')).toHaveTextContent(
      'Focus 29:43',
    )
  })

  it('auto-fetches digest and opens FocusDigestModal when countdown reaches zero', async () => {
    vi.useFakeTimers()
    mockFocusStatusResponse({
      active: true,
      duration_minutes: 15,
      remaining_seconds: 2,
      suppressed_count: 1,
      pending_digest: false,
    })
    mockedApiGet.mockResolvedValueOnce({
      digest: {
        suppressed_items: [
          {
            id: 'n-held',
            kind: 'notification',
            title: 'Roadmap ready',
            body: 'New milestone drafted',
          },
        ],
        completed_agents: [],
        completed_tasks: [],
      },
      pending_digest: false,
    })

    renderTopBar()

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(screen.getByTestId('focus-timer-active-pill')).toHaveTextContent('00:02')

    await act(async () => {
      vi.advanceTimersByTime(2000)
    })
    await act(async () => {
      await Promise.resolve()
    })

    expect(mockedApiGet).toHaveBeenCalledWith('/focus/digest?mark_seen=true')
    expect(screen.getByTestId('focus-digest-modal')).toHaveTextContent('Roadmap ready')
  })

  it('suppresses non-urgent persistent toasts during active focus while allowing urgent alerts', async () => {
    mockFocusStatusResponse({
      active: true,
      duration_minutes: 30,
      remaining_seconds: 1200,
      suppressed_count: 0,
      pending_digest: false,
    })

    renderTopBar()

    await screen.findByTestId('focus-timer-active-pill')

    await act(async () => {
      useNotificationsStore.setState({
        notifications: [],
        wsConnected: true,
        snapshotReceived: true,
      })
    })

    await act(async () => {
      useNotificationsStore.setState({
        notifications: [
          {
            id: 'non-urgent-1',
            type: 'roadmap_ready',
            title: 'Roadmap updated',
            body: 'Details in files',
            read: false,
            created_at: new Date().toISOString(),
          },
          {
            id: 'urgent-1',
            type: 'approval_needed',
            title: 'Approval required',
            body: 'Agent needs confirmation',
            read: false,
            created_at: new Date().toISOString(),
          },
        ],
        wsConnected: true,
        snapshotReceived: true,
      })
    })

    const state = useNotificationStore.getState()
    expect(state.toastIds).not.toContain('non-urgent-1')
    expect(state.toastIds).toContain('urgent-1')
  })
})

describe('FocusDigestModal', () => {
  it('shows calm empty state when nothing was held and closes on Done or Escape', () => {
    const onClose = vi.fn()
    render(
      <FocusDigestModal
        open={true}
        digest={{
          duration_minutes: 30,
          suppressed_items: [],
          completed_agents: [],
          completed_tasks: [],
        }}
        onClose={onClose}
      />,
    )

    const modal = screen.getByTestId('focus-digest-modal')
    expect(modal).toBeInTheDocument()
    expect(modal).toHaveAttribute('role', 'dialog')
    expect(modal).toHaveTextContent('Focus session complete')
    expect(modal).toHaveTextContent('All quiet while you focused.')

    fireEvent.click(screen.getByTestId('focus-digest-close'))
    expect(onClose).toHaveBeenCalledTimes(1)

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(2)
  })
})
