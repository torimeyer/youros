import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
  appStateListeners: [] as Array<(state: { isActive: boolean }) => void>,
}))

vi.mock('@capacitor/core', () => ({
  Capacitor: {
    isNativePlatform: () => capMock.isNativePlatform,
  },
  registerPlugin: (name: string) => {
    if (name === 'Keychain') {
      return {
        get: async ({ key }: { key: string }) => ({
          value: capMock.keychainStore.get(key) ?? null,
        }),
        set: async ({ key, value }: { key: string; value: string }) => {
          capMock.keychainStore.set(key, value)
        },
        delete: async ({ key }: { key: string }) => {
          capMock.keychainStore.delete(key)
        },
      }
    }
    return {}
  },
}))

vi.mock('@capacitor/app', () => ({
  App: {
    addListener: async (
      eventName: string,
      cb: (state: { isActive: boolean }) => void,
    ) => {
      if (eventName === 'appStateChange') {
        capMock.appStateListeners.push(cb)
      }
      return {
        remove: async () => {
          const idx = capMock.appStateListeners.indexOf(cb)
          if (idx >= 0) capMock.appStateListeners.splice(idx, 1)
        },
      }
    },
  },
}))

import { render, renderHook, act, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/api')>()
  return {
    ...actual,
    api: {
      get: vi.fn().mockResolvedValue([]),
      post: vi.fn().mockResolvedValue({}),
      put: vi.fn().mockResolvedValue({}),
      patch: vi.fn().mockResolvedValue({}),
      delete: vi.fn().mockResolvedValue({}),
    },
  }
})

import { api } from '../lib/api'
import { useRunningAgentsFeed, EVENTS_STREAM_PATH, NATIVE_POLL_MS } from './useRunningAgentsFeed'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import { resetNativeAuthForTests, saveNativePairing } from '../lib/serverOrigin'
import Agents from '../pages/Agents'

if (typeof window !== 'undefined' && !window.matchMedia) {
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

// →2946: the Running Agents panel subscribes to the consolidated event
// stream at GET /api/events (SSE) instead of the old agents-only WebSocket.

// A tiny in-memory EventSource that lets tests drive the server side.
class FakeEventSource {
  static instances: FakeEventSource[] = []

  onopen: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  readyState = 0
  closeCallCount = 0
  url: string

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  close() {
    this.closeCallCount += 1
    this.readyState = 2
  }

  // Test helpers.
  serverOpen() {
    this.readyState = 1
    this.onopen?.({})
  }

  serverEvent(frame: unknown) {
    this.onmessage?.({ data: JSON.stringify(frame) })
  }

  serverError() {
    this.onerror?.({})
  }
}

const mockedGet = vi.mocked(api.get)

function resetStore() {
  useRunningAgentsStore.setState({
    count: 0,
    agents: [],
    connected: false,
    lastUpdatedAt: null,
    lastTerminatedAgent: null,
  })
}

describe('useRunningAgentsFeed (consolidated event stream)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    FakeEventSource.instances = []
    ;(globalThis as { EventSource?: unknown }).EventSource = FakeEventSource
    mockedGet.mockReset()
    mockedGet.mockResolvedValue([])
    resetStore()
  })

  afterEach(() => {
    vi.useRealTimers()
    delete (globalThis as { EventSource?: unknown }).EventSource
  })

  it('records the first empty snapshot and removes optimistic entries on the next empty response', async () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]
    await act(async () => { es.serverOpen() })
    expect(useRunningAgentsStore.getState().lastUpdatedAt).toBeTruthy()
    await act(async () => {
      useRunningAgentsStore.getState().setSnapshot(1, [{name: 'fast', status: 'running'}])
      es.serverEvent({type: 'agent.delta'})
      await vi.advanceTimersByTimeAsync(250)
    })
    expect(useRunningAgentsStore.getState().count).toBe(0)
    unmount()
  })

  it('expires a silent heartbeat even on a connected stream', async () => {
    mockedGet.mockResolvedValue([{name: 'quiet', status: 'running', last_heartbeat_at: new Date().toISOString()}])
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    await act(async () => { FakeEventSource.instances[0].serverOpen() })
    expect(useRunningAgentsStore.getState().count).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(151_000) })
    expect(useRunningAgentsStore.getState().count).toBe(0)
    unmount()
  })

  it('opens the consolidated stream at /api/events', () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    expect(FakeEventSource.instances).toHaveLength(1)
    expect(FakeEventSource.instances[0].url).toBe(EVENTS_STREAM_PATH)
    expect(EVENTS_STREAM_PATH).toBe('/api/events')
    unmount()
  })

  it('fetches a snapshot when the stream opens and stores active agents', async () => {
    mockedGet.mockResolvedValue([
      { name: 'runner', status: 'running' },
      { name: 'finished', status: 'completed' },
    ])
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })

    expect(mockedGet).toHaveBeenCalledWith('/agents?user_spawned_only=true')
    const state = useRunningAgentsStore.getState()
    expect(state.connected).toBe(true)
    expect(state.count).toBe(1)
    expect(state.agents).toEqual([{ name: 'runner', status: 'running' }])
    unmount()
  })

  it('refetches the snapshot when an agent event arrives', async () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })
    const callsAfterOpen = mockedGet.mock.calls.length

    mockedGet.mockResolvedValue([{ name: 'fresh', status: 'running' }])
    await act(async () => {
      es.serverEvent({ type: 'agent.delta', payload: { name: 'fresh', status: 'running' } })
      await vi.advanceTimersByTimeAsync(500)
    })

    expect(mockedGet.mock.calls.length).toBeGreaterThan(callsAfterOpen)
    expect(useRunningAgentsStore.getState().agents).toEqual([
      { name: 'fresh', status: 'running' },
    ])
    unmount()
  })

  it('coalesces a burst of agent events into one refetch', async () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })
    const callsAfterOpen = mockedGet.mock.calls.length

    await act(async () => {
      es.serverEvent({ type: 'agent.delta', payload: { name: 'a', status: 'running' } })
      es.serverEvent({ type: 'agent.sweep', payload: {} })
      es.serverEvent({ type: 'agent.delta', payload: { name: 'b', status: 'running' } })
      await vi.advanceTimersByTimeAsync(500)
    })

    expect(mockedGet.mock.calls.length).toBe(callsAfterOpen + 1)
    unmount()
  })

  it('stores terminated-agent feedback from a terminal delta', async () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
      es.serverEvent({
        type: 'agent.delta',
        payload: {
          name: 'doomed',
          status: 'failed',
          terminal: true,
          feedback: 'The agent stopped before finishing.',
        },
      })
      await vi.advanceTimersByTimeAsync(500)
    })

    expect(useRunningAgentsStore.getState().lastTerminatedAgent).toEqual({
      name: 'doomed',
      status: 'failed',
      feedback: 'The agent stopped before finishing.',
    })
    unmount()
  })

  it('ignores events from other domains on the shared stream', async () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })
    const callsAfterOpen = mockedGet.mock.calls.length

    await act(async () => {
      es.serverEvent({ type: 'dashboard.snapshot', payload: { agents_count: 5 } })
      es.serverEvent({ type: 'task.created', payload: { task_id: '→1' } })
      await vi.advanceTimersByTimeAsync(500)
    })

    expect(mockedGet.mock.calls.length).toBe(callsAfterOpen)
    unmount()
  })

  it('flags the connection down on stream errors', async () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(useRunningAgentsStore.getState().connected).toBe(true)

    await act(async () => {
      es.serverError()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(useRunningAgentsStore.getState().connected).toBe(false)
    unmount()
  })

  it('closes the stream on unmount', () => {
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]
    unmount()
    expect(es.closeCallCount).toBeGreaterThan(0)
  })

  it('does not throw when EventSource is unavailable (jsdom/App tests)', () => {
    delete (globalThis as { EventSource?: unknown }).EventSource
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    expect(useRunningAgentsStore.getState().connected).toBe(false)
    unmount()
  })

  it('retains stalled agents alongside running, spawned, and starting in setSnapshot (→3109)', async () => {
    mockedGet.mockResolvedValue([
      { name: 'runner', status: 'running' },
      { name: 'stalled-worker', status: 'stalled' },
      { name: 'spawning', status: 'spawned' },
      { name: 'starting-up', status: 'starting' },
      { name: 'finished', status: 'completed' },
    ])
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })

    const state = useRunningAgentsStore.getState()
    expect(state.count).toBe(4)
    expect(state.agents).toEqual([
      { name: 'runner', status: 'running' },
      { name: 'stalled-worker', status: 'stalled' },
      { name: 'spawning', status: 'spawned' },
      { name: 'starting-up', status: 'starting' },
    ])
    unmount()
  })

  it('preserves the prior snapshot across SSE disconnect and transient 502/TypeError poll failures until recovery (→3109)', async () => {
    mockedGet.mockResolvedValueOnce([
      { name: 'runner', status: 'running' },
      { name: 'stalled-worker', status: 'stalled' },
    ])
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })

    expect(useRunningAgentsStore.getState().count).toBe(2)
    expect(useRunningAgentsStore.getState().agents).toEqual([
      { name: 'runner', status: 'running' },
      { name: 'stalled-worker', status: 'stalled' },
    ])

    // Queue transient restart failures followed by a malformed empty object, then a real 200 recovery
    mockedGet
      .mockRejectedValueOnce(Object.assign(new Error('Bad Gateway'), { status: 502 }))
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({} as unknown as never[])
      .mockResolvedValueOnce([{ name: 'runner', status: 'stalled' }])
      .mockResolvedValueOnce([{ name: 'runner', status: 'completed' }])

    // 1. SSE disconnects during backend restart: existing snapshot stays painted
    await act(async () => {
      es.serverError()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(useRunningAgentsStore.getState().connected).toBe(false)
    expect(useRunningAgentsStore.getState().count).toBe(2)
    expect(useRunningAgentsStore.getState().agents).toEqual([
      { name: 'runner', status: 'running' },
      { name: 'stalled-worker', status: 'stalled' },
    ])

    // 2. Fallback poll starts after 3000ms + 2000ms tick -> 502 failure must NOT clear snapshot
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(useRunningAgentsStore.getState().count).toBe(2)
    expect(useRunningAgentsStore.getState().agents).toEqual([
      { name: 'runner', status: 'running' },
      { name: 'stalled-worker', status: 'stalled' },
    ])

    // 3. Next fallback poll tick (2000ms) -> TypeError failure must NOT clear snapshot
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(useRunningAgentsStore.getState().count).toBe(2)
    expect(useRunningAgentsStore.getState().agents).toEqual([
      { name: 'runner', status: 'running' },
      { name: 'stalled-worker', status: 'stalled' },
    ])

    // 4. Next fallback poll tick (2000ms) -> malformed {} response must NOT clear snapshot
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(useRunningAgentsStore.getState().count).toBe(2)

    // 5. Next fallback poll tick (2000ms) -> backend recovers with runner now stalled
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(useRunningAgentsStore.getState().count).toBe(1)
    expect(useRunningAgentsStore.getState().agents).toEqual([
      { name: 'runner', status: 'stalled' },
    ])

    // 6. Next fallback poll tick (2000ms) -> real 200 OK with no active agents clears snapshot
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(useRunningAgentsStore.getState().count).toBe(0)
    expect(useRunningAgentsStore.getState().agents).toEqual([])

    unmount()
  })

  it('marks connected false when snapshot polling fails even if SSE stayed open, preserves rows, and recovers (→3109)', async () => {
    mockedGet.mockResolvedValueOnce([{ name: 'runner', status: 'running' }])
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(useRunningAgentsStore.getState().connected).toBe(true)
    expect(useRunningAgentsStore.getState().agents).toEqual([{ name: 'runner', status: 'running' }])

    // An event triggers a snapshot fetch that fails with a transient 502
    mockedGet
      .mockRejectedValueOnce(Object.assign(new Error('Bad Gateway'), { status: 502 }))
      .mockResolvedValueOnce([{ name: 'runner', status: 'running' }])

    await act(async () => {
      es.serverEvent({ type: 'agent.delta', payload: { name: 'runner', status: 'running' } })
      await vi.advanceTimersByTimeAsync(300)
    })

    // Store must flag connected=false while keeping the cached snapshot intact
    expect(useRunningAgentsStore.getState().connected).toBe(false)
    expect(useRunningAgentsStore.getState().agents).toEqual([{ name: 'runner', status: 'running' }])

    // Fallback polling kicks in and restores connected=true once 200 OK returns
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(useRunningAgentsStore.getState().connected).toBe(true)
    expect(useRunningAgentsStore.getState().agents).toEqual([{ name: 'runner', status: 'running' }])

    unmount()
  })

  it('excludes stale ghost agents (null pid or stale heartbeat) so sidebar count matches Agents page', async () => {
    const now = Date.now()
    const freshHeartbeat = new Date(now - 20_000).toISOString()
    const staleHeartbeat = new Date(now - 5 * 60_000).toISOString()
    const monthsOldHeartbeat = '2026-06-07T23:18:47.155700+00:00'

    mockedGet.mockResolvedValue({
      agents: [
        // Stale stalled ghosts (matches real backend rows that Agents.tsx hides)
        { name: 'ancient-stalled-1', status: 'stalled', pid: null, last_heartbeat_at: monthsOldHeartbeat },
        { name: 'ancient-stalled-2', status: 'stalled', pid: null, last_heartbeat_at: null },
        { name: 'stale-running', status: 'running', pid: 4242, last_heartbeat_at: staleHeartbeat },
        // Genuinely live agents that should still be counted
        { name: 'live-pid-worker', status: 'running', pid: 9001, last_heartbeat_at: freshHeartbeat },
        { name: 'live-http-worker', status: 'running', pid: null, last_heartbeat_at: freshHeartbeat },
        { name: 'live-stalled-retry', status: 'stalled', pid: null, last_heartbeat_at: freshHeartbeat },
      ],
    })

    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })

    const state = useRunningAgentsStore.getState()
    expect(state.count).toBe(3)
    expect(state.agents.map((a) => a.name)).toEqual([
      'live-pid-worker',
      'live-http-worker',
      'live-stalled-retry',
    ])
    unmount()
  })

  it('reports count 0 when backend only returns months-old stalled ghosts', async () => {
    mockedGet.mockResolvedValue({
      agents: [
        { name: 'pr-e2efix', status: 'stalled', pid: null, last_heartbeat_at: '2026-10-19T16:16:18Z' },
        { name: 'pr-wallpaper2', status: 'stalled', pid: null, last_heartbeat_at: '2026-11-04T04:42:56Z' },
      ],
    })

    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const es = FakeEventSource.instances[0]

    await act(async () => {
      es.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })

    const state = useRunningAgentsStore.getState()
    expect(state.count).toBe(0)
    expect(state.agents).toEqual([])
    unmount()
  })

  it('closes EventSource on pagehide so BFCache navigations free HTTP/1.1 sockets and reconnects on persisted pageshow', async () => {
    mockedGet.mockResolvedValue({ agents: [] })
    const { unmount } = renderHook(() => useRunningAgentsFeed())
    const first = FakeEventSource.instances[0]

    await act(async () => {
      first.serverOpen()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(first.closeCallCount).toBe(0)

    act(() => {
      window.dispatchEvent(new Event('pagehide'))
    })
    expect(first.closeCallCount).toBe(1)
    expect(first.readyState).toBe(2)

    await act(async () => {
      const showEvt = new Event('pageshow') as PageTransitionEvent
      Object.defineProperty(showEvt, 'persisted', { value: true })
      window.dispatchEvent(showEvt)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(FakeEventSource.instances).toHaveLength(2)
    expect(FakeEventSource.instances[1].closeCallCount).toBe(0)
    unmount()
  })
})

describe('Agents page reconnecting indicator (→3109)', () => {
  const MOCK_HEARTBEAT = new Date(Date.now() - 30_000).toISOString()

  beforeEach(() => {
    vi.useRealTimers()
    window.localStorage.clear()
    window.sessionStorage.clear()
    mockedGet.mockReset()
    resetStore()
  })

  it('shows Reconnecting... when feed is disconnected while cached rows are present, and hides it when reconnected', async () => {
    mockedGet.mockImplementation(async (path: string) => {
      if (path === '/agents') {
        return {
          daemon_running: true,
          status: 'ok',
          active: ['cached-worker'],
          agents: [
            {
              name: 'cached-worker',
              status: 'running',
              source: 'claude-code',
              last_heartbeat_at: MOCK_HEARTBEAT,
            },
          ],
        }
      }
      if (path === '/agents/templates') return { templates: [] }
      if (path.includes('/persona-templates')) return { templates: [] }
      if (path.includes('/user-templates')) return { templates: [] }
      if (path.includes('/pm-templates')) return { templates: [] }
      if (path.includes('/duration-stats')) return { median_seconds: 60, p75_seconds: 90, sample_count: 5, window_days: 7 }
      return {}
    })

    useRunningAgentsStore.setState({
      count: 1,
      agents: [{ name: 'cached-worker', status: 'running' }],
      connected: false,
      lastUpdatedAt: new Date().toISOString(),
      lastTerminatedAgent: null,
    })

    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>,
    )

    await waitFor(() => {
      const indicator = screen.getByTestId('agents-reconnecting-indicator')
      expect(indicator).toBeInTheDocument()
      expect(indicator.textContent).toContain('Reconnecting...')
    })

    await act(async () => {
      useRunningAgentsStore.setState({ connected: true })
    })

    await waitFor(() => {
      expect(screen.queryByTestId('agents-reconnecting-indicator')).not.toBeInTheDocument()
    })
  })

  it('shows Reconnecting... when /agents polling fails while cached rows are present', async () => {
    window.localStorage.setItem(
      'myos.agentsCache.v1',
      JSON.stringify([
        {
          name: 'stale-worker',
          status: 'running',
          source: 'claude-code',
          last_heartbeat_at: MOCK_HEARTBEAT,
        },
      ]),
    )

    mockedGet.mockImplementation(async (path: string) => {
      if (path === '/agents') {
        throw new TypeError('Failed to fetch')
      }
      if (path === '/agents/templates') return { templates: [] }
      if (path.includes('/persona-templates')) return { templates: [] }
      if (path.includes('/user-templates')) return { templates: [] }
      if (path.includes('/pm-templates')) return { templates: [] }
      if (path.includes('/duration-stats')) return { median_seconds: 60, p75_seconds: 90, sample_count: 5, window_days: 7 }
      return {}
    })

    useRunningAgentsStore.setState({
      count: 1,
      agents: [{ name: 'stale-worker', status: 'running' }],
      connected: true,
      lastUpdatedAt: new Date().toISOString(),
      lastTerminatedAgent: null,
    })

    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>,
    )

    await waitFor(() => {
      const indicator = screen.getByTestId('agents-reconnecting-indicator')
      expect(indicator).toBeInTheDocument()
      expect(indicator.textContent).toContain('Reconnecting...')
    })
  })
})

describe('useRunningAgentsFeed native iOS 10s polling and Demo Mode', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    exitDemoMode()
    resetNativeAuthForTests()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
    capMock.appStateListeners.length = 0
    FakeEventSource.instances = []
    ;(globalThis as { EventSource?: unknown }).EventSource = FakeEventSource
    resetStore()
  })

  afterEach(() => {
    vi.useRealTimers()
    exitDemoMode()
    resetNativeAuthForTests()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
    capMock.appStateListeners.length = 0
    delete (globalThis as { EventSource?: unknown }).EventSource
    vi.restoreAllMocks()
  })

  it('skips EventSource on native iOS, fetches immediately, polls every 10s via apiFetch, and refetches onAppResume', async () => {
    capMock.isNativePlatform = true
    await saveNativePairing('https://mac-a.tail123.ts.net', 'tok-agents-1')

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ agents: [{ name: 'ios-worker', status: 'running' }] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    global.fetch = fetchMock as unknown as typeof fetch

    const { unmount } = renderHook(() => useRunningAgentsFeed())

    // Wait for initial mount fetch
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })

    // Zero EventSource instances on native iOS!
    expect(FakeEventSource.instances).toHaveLength(0)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://mac-a.tail123.ts.net/api/agents?user_spawned_only=true',
      expect.objectContaining({
        credentials: 'omit',
        redirect: 'error',
        headers: expect.objectContaining({ Authorization: 'Bearer tok-agents-1' }),
      }),
    )
    expect(useRunningAgentsStore.getState().count).toBe(1)
    expect(useRunningAgentsStore.getState().connected).toBe(true)

    // Advances 10s -> second poll
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          agents: [
            { name: 'ios-worker', status: 'running' },
            { name: 'ios-worker-2', status: 'running' },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(NATIVE_POLL_MS)
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(useRunningAgentsStore.getState().count).toBe(2)

    // App resumes from background -> immediate refetch
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ agents: [{ name: 'ios-worker-2', status: 'running' }] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    await act(async () => {
      for (const listener of capMock.appStateListeners) {
        listener({ isActive: true })
      }
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(useRunningAgentsStore.getState().count).toBe(1)

    unmount()
  })

  it('skips EventSource in Demo Mode and returns demo agents with zero network calls', async () => {
    enterDemoMode()
    const fetchMock = vi.fn()
    global.fetch = fetchMock as unknown as typeof fetch

    const { unmount } = renderHook(() => useRunningAgentsFeed())
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })

    expect(FakeEventSource.instances).toHaveLength(0)
    expect(fetchMock).not.toHaveBeenCalled()
    expect(useRunningAgentsStore.getState().connected).toBe(true)
    expect(useRunningAgentsStore.getState().count).toBeGreaterThanOrEqual(1)

    unmount()
  })
})
