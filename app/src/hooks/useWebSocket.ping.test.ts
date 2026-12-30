import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useWebSocket, RECONNECT_MAX_ATTEMPTS } from './useWebSocket'
import { subscribeSharedSocket, _resetSharedSockets, _activeChannelCount } from '../lib/sharedSocket'
import { useLiveFeed } from './useLiveFeed'
import { useDashboardFeed } from './useDashboardFeed'
import { useNotificationsFeed } from './useNotificationsFeed'
import { useGrantsFeed } from './useGrantsFeed'
import { useLocksFeed } from './useLocksFeed'
import { useRunningAgentsFeed, isLiveFeedAgent } from './useRunningAgentsFeed'
import { useDashboardStore } from '../stores/dashboardStore'
import { useNotificationsStore } from '../stores/notificationsStore'
import { useGrantsStore } from '../stores/grantsStore'
import { useLocksStore } from '../stores/locksStore'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useNotificationStore } from '../stores/notifications'
import { api } from '../lib/api'

class FakeWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  static instances: FakeWebSocket[] = []
  static throwOnConstruct = false

  onopen: ((ev: unknown) => void) | null = null
  onclose: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  readyState = FakeWebSocket.CONNECTING
  closeCallCount = 0
  url: string

  constructor(url: string) {
    if (FakeWebSocket.throwOnConstruct) {
      throw new Error('WebSocket constructor blocked')
    }
    this.url = url
    FakeWebSocket.instances.push(this)
  }

  send() {}

  close() {
    this.closeCallCount += 1
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.({})
  }

  emit(msg: unknown) {
    this.onmessage?.({ data: JSON.stringify(msg) })
  }

  triggerOpen() {
    this.readyState = FakeWebSocket.OPEN
    this.onopen?.({})
  }

  triggerClose() {
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.({})
  }

  triggerError() {
    this.onerror?.({})
  }
}

function setTabHidden(hidden: boolean) {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  document.dispatchEvent(new Event('visibilitychange'))
}

describe('useWebSocket ping keepalives and unexpected onclose reconnect', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    FakeWebSocket.throwOnConstruct = false
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('ignores ping frames with zero re-renders and preserves lastMessage', () => {
    let renderCount = 0
    const { result } = renderHook(() => {
      renderCount += 1
      return useWebSocket('/ws/chat')
    })

    act(() => result.current.connect())
    const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]
    act(() => ws.triggerOpen())
    act(() => ws.emit({ type: 'token', data: 'hello' }))

    const rendersBeforePing = renderCount
    act(() => {
      ws.emit({ type: 'ping' })
      ws.emit({ type: 'ping' })
      ws.emit({ type: 'ping' })
    })

    expect(renderCount).toBe(rendersBeforePing)
    expect(result.current.lastMessage?.type).toBe('token')
    expect(result.current.lastMessage?.data).toBe('hello')
  })

  it('does not mark an active stream as ended when ping frames arrive mid-turn', () => {
    const { result } = renderHook(() => useWebSocket('/ws/chat'))

    act(() => result.current.connect())
    const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]
    act(() => ws.triggerOpen())
    act(() => result.current.send({ messages: [{ role: 'user', content: 'hi' }] }))
    act(() => ws.emit({ type: 'token', data: 'working...' }))
    act(() => ws.emit({ type: 'ping' }))
    act(() => ws.triggerClose())

    expect(result.current.lastMessage?.type).toBe('error')
    expect(String(result.current.lastMessage?.data || '')).toMatch(/connection dropped/i)
  })

  it('schedules exponential-backoff reconnect on unexpected onclose without disconnect()', () => {
    const { result } = renderHook(() => useWebSocket('/api/ws/agents/state', true))

    const ws1 = FakeWebSocket.instances[0]
    act(() => ws1.triggerOpen())
    expect(result.current.isConnected).toBe(true)

    // Unexpected close without prior onerror.
    act(() => ws1.triggerClose())
    expect(result.current.isConnected).toBe(false)
    expect(FakeWebSocket.instances).toHaveLength(1)

    // 1s backoff fires a reconnect.
    act(() => vi.advanceTimersByTime(999))
    expect(FakeWebSocket.instances).toHaveLength(1)
    act(() => vi.advanceTimersByTime(1))
    expect(FakeWebSocket.instances).toHaveLength(2)

    const ws2 = FakeWebSocket.instances[1]
    act(() => ws2.triggerOpen())
    expect(result.current.isConnected).toBe(true)
  })

  it('does not reconnect when disconnect() intentionally closes the socket', () => {
    const { result } = renderHook(() => useWebSocket('/api/ws/agents/state', true))
    const ws1 = FakeWebSocket.instances[0]
    act(() => ws1.triggerOpen())

    act(() => result.current.disconnect())
    act(() => vi.advanceTimersByTime(60_000))

    expect(FakeWebSocket.instances).toHaveLength(1)
  })

  it('does not double-schedule or overwrite error when onerror is followed by onclose', () => {
    const { result } = renderHook(() => useWebSocket('/api/ws/agents/state', true))

    for (let i = 0; i < RECONNECT_MAX_ATTEMPTS; i++) {
      const ws = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]
      act(() => {
        ws.triggerError()
        ws.triggerClose()
      })
      if (i < RECONNECT_MAX_ATTEMPTS - 1) {
        expect(result.current.lastMessage?.type).toBe('error')
        act(() => vi.runAllTimers())
      }
    }

    // Should have created exactly RECONNECT_MAX_ATTEMPTS sockets (1 initial + 9 retries).
    expect(FakeWebSocket.instances).toHaveLength(RECONNECT_MAX_ATTEMPTS)
    expect(String(result.current.lastMessage?.data || '')).toBe(
      'Connection paused. Tap Reconnect or reopen the app.',
    )

    act(() => vi.advanceTimersByTime(60_000))
    expect(FakeWebSocket.instances).toHaveLength(RECONNECT_MAX_ATTEMPTS)
  })
})

describe('sharedSocket lifecycle, constructor recovery, and visibility pause', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    FakeWebSocket.throwOnConstruct = false
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.useFakeTimers()
  })

  afterEach(() => {
    Reflect.deleteProperty(document, 'hidden')
    _resetSharedSockets()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('invokes onOpen immediately when subscribing to an already-open channel', () => {
    const firstOnOpen = vi.fn()
    const off1 = subscribeSharedSocket('/api/ws/locks/state', { onOpen: firstOnOpen })
    const ws = FakeWebSocket.instances[0]
    expect(firstOnOpen).not.toHaveBeenCalled()

    ws.triggerOpen()
    expect(firstOnOpen).toHaveBeenCalledTimes(1)

    const lateOnOpen = vi.fn()
    const off2 = subscribeSharedSocket('/api/ws/locks/state', { onOpen: lateOnOpen })
    expect(lateOnOpen).toHaveBeenCalledTimes(1)
    expect(firstOnOpen).toHaveBeenCalledTimes(1)
    expect(FakeWebSocket.instances).toHaveLength(1)

    off1()
    off2()
  })

  it('waits for onopen when subscribing while the socket is still CONNECTING', () => {
    const firstOnOpen = vi.fn()
    const lateOnOpen = vi.fn()

    const off1 = subscribeSharedSocket('/api/ws/locks/state', { onOpen: firstOnOpen })
    const off2 = subscribeSharedSocket('/api/ws/locks/state', { onOpen: lateOnOpen })
    expect(firstOnOpen).not.toHaveBeenCalled()
    expect(lateOnOpen).not.toHaveBeenCalled()

    FakeWebSocket.instances[0].triggerOpen()
    expect(firstOnOpen).toHaveBeenCalledTimes(1)
    expect(lateOnOpen).toHaveBeenCalledTimes(1)

    off1()
    off2()
  })

  it('clears pending reconnectTimer when a new subscriber joins a disconnected channel', () => {
    const off1 = subscribeSharedSocket('/api/ws/grants/state', {})
    const ws1 = FakeWebSocket.instances[0]
    ws1.triggerOpen()
    ws1.triggerClose()
    expect(FakeWebSocket.instances).toHaveLength(1)

    // Before the 5s timer fires, a second subscriber arrives and immediately opens one socket.
    vi.advanceTimersByTime(2000)
    const off2 = subscribeSharedSocket('/api/ws/grants/state', {})
    expect(FakeWebSocket.instances).toHaveLength(2)

    // Advancing past the original 5s window must NOT spawn a third duplicate socket.
    vi.advanceTimersByTime(10_000)
    expect(FakeWebSocket.instances).toHaveLength(2)
    expect(_activeChannelCount()).toBe(1)

    off1()
    off2()
  })

  it('notifies onClose and schedules a reconnect when WebSocket constructor throws synchronously', () => {
    FakeWebSocket.throwOnConstruct = true
    const onClose = vi.fn()
    const onOpen = vi.fn()

    const off = subscribeSharedSocket('/api/ws/notifications', { onOpen, onClose })
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(FakeWebSocket.instances).toHaveLength(0)

    // Allow the next constructor attempt to succeed after the 5s reconnect delay.
    FakeWebSocket.throwOnConstruct = false
    vi.advanceTimersByTime(5000)
    expect(FakeWebSocket.instances).toHaveLength(1)
    FakeWebSocket.instances[0].triggerOpen()
    expect(onOpen).toHaveBeenCalledTimes(1)

    off()
  })

  it('pauses scheduled reconnects while document.hidden is true and resumes on visibilitychange', () => {
    const off = subscribeSharedSocket('/api/ws/dashboard/data', {})
    const ws1 = FakeWebSocket.instances[0]
    ws1.triggerOpen()

    setTabHidden(true)
    ws1.triggerClose()

    // While hidden, reconnect timers must not spin in the background.
    vi.advanceTimersByTime(30_000)
    expect(FakeWebSocket.instances).toHaveLength(1)

    // Becoming visible again reconnects promptly.
    setTabHidden(false)
    expect(FakeWebSocket.instances).toHaveLength(2)

    off()
  })
})

describe('useLiveFeed and consolidated shared-socket feed hooks', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    FakeWebSocket.throwOnConstruct = false
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.useFakeTimers()
    useDashboardStore.setState({ agentsCount: 0, tasksCount: 0, wsConnected: false, lastSyncAt: null })
    useNotificationsStore.setState({ notifications: [], wsConnected: false, snapshotReceived: false })
    useGrantsStore.setState({ grants: [], connected: false })
    useLocksStore.setState({ locks: [], wsConnected: false })
  })

  afterEach(() => {
    Reflect.deleteProperty(document, 'hidden')
    _resetSharedSockets()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('discards stale in-flight HTTP fallback responses across connect -> WS snapshot -> disconnect', async () => {
    let resolveStaleHttp!: (val: string) => void
    let httpCallCount = 0
    const appliedValues: string[] = []
    const connectedStates: boolean[] = []

    const { unmount } = renderHook(() =>
      useLiveFeed<string>({
        wsPath: '/api/ws/test/live',
        pollMs: 5000,
        fallbackDelayMs: 1000,
        pollOnMount: true,
        onConnectionChange: (c) => connectedStates.push(c),
        onFrame: (frame) => {
          const f = frame as { type?: string; value?: string }
          if (f.type === 'snapshot' && typeof f.value === 'string') {
            appliedValues.push(f.value)
            return true
          }
          return false
        },
        fetchFallback: () => {
          httpCallCount += 1
          if (httpCallCount === 1) {
            return new Promise<string>((resolve) => {
              resolveStaleHttp = resolve
            })
          }
          return Promise.resolve('fresh-http-after-second-drop')
        },
        onFallbackData: (val) => {
          appliedValues.push(val)
        },
      }),
    )

    const ws1 = FakeWebSocket.instances[0]

    // 1. Socket does not open within 1000ms, so HTTP fallback request #1 starts in flight.
    await act(async () => {
      vi.advanceTimersByTime(1000)
    })
    expect(httpCallCount).toBe(1)

    // 2. While HTTP #1 is still in flight, WS opens, delivers a newer snapshot, and then drops!
    act(() => {
      ws1.triggerOpen()
      ws1.emit({ type: 'snapshot', value: 'newer-ws-snapshot' })
      ws1.triggerClose()
    })
    expect(appliedValues).toEqual(['newer-ws-snapshot'])
    expect(connectedStates).toEqual([true, false])

    // 3. Stale HTTP #1 resolves AFTER the socket closed (so wsUp is false).
    // The generation guard MUST discard it so it never overwrites 'newer-ws-snapshot'.
    await act(async () => {
      resolveStaleHttp('stale-http-before-ws')
      await Promise.resolve()
    })
    expect(appliedValues).toEqual(['newer-ws-snapshot'])

    // 4. The fresh fallback scheduled after the disconnect still runs and applies cleanly.
    await act(async () => {
      vi.advanceTimersByTime(1000)
    })
    expect(httpCallCount).toBe(2)
    expect(appliedValues).toEqual(['newer-ws-snapshot', 'fresh-http-after-second-drop'])

    unmount()
  })

  it('useNotificationsFeed sets notifications and snapshotReceived on snapshot, delta, and HTTP fallback', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => [{ id: 'n-http', type: 'info', title: 'From HTTP' }],
    })
    vi.stubGlobal('fetch', fetchMock)

    let renderCount = 0
    const { unmount } = renderHook(() => {
      renderCount += 1
      useNotificationsFeed()
    })

    const ws = FakeWebSocket.instances.find((w) => w.url.endsWith('/api/ws/notifications'))!
    expect(ws).toBeDefined()

    act(() => ws.triggerOpen())
    expect(useNotificationsStore.getState().wsConnected).toBe(true)

    const rendersBefore = renderCount
    act(() => {
      ws.emit({ type: 'ping' })
      ws.emit({ type: 'snapshot', notifications: [{ id: 'n-snap', type: 'info', title: 'Snap' }] })
    })
    expect(renderCount).toBe(rendersBefore)
    expect(useNotificationsStore.getState().snapshotReceived).toBe(true)
    expect(useNotificationsStore.getState().notifications.map((n) => n.id)).toEqual(['n-snap'])

    // Delta frame also updates notifications and keeps snapshotReceived true.
    useNotificationsStore.setState({ snapshotReceived: false })
    act(() => {
      ws.emit({ type: 'delta', notifications: [{ id: 'n-delta', type: 'info', title: 'Delta' }] })
    })
    expect(useNotificationsStore.getState().snapshotReceived).toBe(true)
    expect(useNotificationsStore.getState().notifications.map((n) => n.id)).toEqual(['n-delta'])

    // HTTP fallback on close also sets snapshotReceived true.
    useNotificationsStore.setState({ snapshotReceived: false })
    act(() => ws.triggerClose())
    await act(async () => {})
    expect(useNotificationsStore.getState().snapshotReceived).toBe(true)
    expect(useNotificationsStore.getState().notifications.map((n) => n.id)).toEqual(['n-http'])

    unmount()
  })

  it('useDashboardFeed updates counts from snapshot frames without re-rendering on ping', () => {
    let renders = 0
    const { unmount } = renderHook(() => {
      renders += 1
      useDashboardFeed()
    })
    const ws = FakeWebSocket.instances.find((w) => w.url.endsWith('/api/ws/dashboard/data'))!
    act(() => ws.triggerOpen())
    const before = renders
    act(() => {
      ws.emit({ type: 'ping' })
      ws.emit({ type: 'snapshot', agents_count: 3, tasks_count: 8, last_sync_at: '2026-12-25T00:00:00Z' })
    })
    expect(renders).toBe(before)
    expect(useDashboardStore.getState().agentsCount).toBe(3)
    expect(useDashboardStore.getState().tasksCount).toBe(8)
    unmount()
  })

  it('useGrantsFeed and useLocksFeed update stores with zero re-renders on ping and poll on close', async () => {
    const getSpy = vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.startsWith('/agents/grants')) {
        return {
          grants: [
            {
              id: 'g-http',
              agent: 'a1',
              type: 'fs',
              target: '/tmp',
              status: 'pending',
              requested_at: '2026-12-19T00:00:00Z',
            },
          ],
        }
      }
      if (path === '/agents/locks') {
        return { locks: [{ name: 'lock-http', holder: 'a1' }] }
      }
      return {}
    })

    let grantRenders = 0
    let lockRenders = 0
    const gHook = renderHook(() => {
      grantRenders += 1
      useGrantsFeed()
    })
    const lHook = renderHook(() => {
      lockRenders += 1
      useLocksFeed()
    })

    const grantsWs = FakeWebSocket.instances.find((w) => w.url.endsWith('/api/ws/grants/state'))!
    const locksWs = FakeWebSocket.instances.find((w) => w.url.endsWith('/api/ws/locks/state'))!

    act(() => {
      grantsWs.triggerOpen()
      locksWs.triggerOpen()
    })
    expect(useGrantsStore.getState().connected).toBe(true)
    expect(useLocksStore.getState().wsConnected).toBe(true)

    const grantRendersBefore = grantRenders
    const lockRendersBefore = lockRenders

    act(() => {
      grantsWs.emit({ type: 'ping' })
      locksWs.emit({ type: 'ping' })
      grantsWs.emit({
        type: 'delta',
        grants: [
          {
            id: 'g-ws',
            agent: 'a1',
            type: 'fs',
            target: '/tmp',
            status: 'pending',
            requested_at: '2026-12-19T00:00:00Z',
          },
        ],
      })
      locksWs.emit({ type: 'delta', locks: [{ name: 'lock-ws', holder: 'a1' }] })
    })

    expect(grantRenders).toBe(grantRendersBefore)
    expect(lockRenders).toBe(lockRendersBefore)
    expect(useGrantsStore.getState().grants.map((g) => g.id)).toEqual(['g-ws'])
    expect(useLocksStore.getState().locks.map((l) => l.name)).toEqual(['lock-ws'])

    // Dropping the sockets triggers HTTP fallback polling after FALLBACK_DELAY_MS (3s).
    act(() => {
      grantsWs.triggerClose()
      locksWs.triggerClose()
    })
    expect(useGrantsStore.getState().connected).toBe(false)
    expect(useLocksStore.getState().wsConnected).toBe(false)

    await act(async () => {
      vi.advanceTimersByTime(3000)
    })

    expect(getSpy).toHaveBeenCalledWith('/agents/grants?status=pending')
    expect(getSpy).toHaveBeenCalledWith('/agents/locks')
    expect(useGrantsStore.getState().grants.map((g) => g.id)).toEqual(['g-http'])
    expect(useLocksStore.getState().locks.map((l) => l.name)).toEqual(['lock-http'])

    gHook.unmount()
    lHook.unmount()
  })
})

describe('useRunningAgentsFeed stalled heartbeat parity, visibility pause, and rate_limited toast dedup', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    useRunningAgentsStore.setState({
      count: 0,
      agents: [],
      connected: false,
      lastUpdatedAt: null,
      lastTerminatedAgent: null,
    })
    useNotificationStore.getState().clearAll()
  })

  afterEach(() => {
    Reflect.deleteProperty(document, 'hidden')
    delete (globalThis as { EventSource?: unknown }).EventSource
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('isLiveFeedAgent requires a fresh heartbeat within 120s for stalled agents even when pid is non-null', () => {
    const now = Date.now()
    const fresh = new Date(now - 30_000).toISOString()
    const stale = new Date(now - 180_000).toISOString()

    expect(
      isLiveFeedAgent({ name: 'stalled-no-hb', status: 'stalled', pid: 4242, last_heartbeat_at: null }, now),
    ).toBe(false)
    expect(
      isLiveFeedAgent({ name: 'stalled-stale-hb', status: 'stalled', pid: 4242, last_heartbeat_at: stale }, now),
    ).toBe(false)
    expect(
      isLiveFeedAgent({ name: 'stalled-fresh-hb', status: 'stalled', pid: 4242, last_heartbeat_at: fresh }, now),
    ).toBe(true)
  })

  it('useRunningAgentsFeed skips 2s fallback and 30s reconciliation polls while document.hidden is true', async () => {
    const getSpy = vi.spyOn(api, 'get').mockResolvedValue([])
    delete (globalThis as { EventSource?: unknown }).EventSource

    setTabHidden(true)
    const { unmount } = renderHook(() => useRunningAgentsFeed())

    await act(async () => {
      vi.advanceTimersByTime(15_000)
    })
    expect(getSpy).not.toHaveBeenCalled()

    // Becoming visible triggers reconciliation and resumes fallback polling.
    act(() => setTabHidden(false))
    await act(async () => {
      vi.advanceTimersByTime(5500)
    })
    expect(getSpy).toHaveBeenCalledWith('/agents?user_spawned_only=true')

    unmount()
  })

  it('useNotificationStore cross-path toast dedup includes rate_limited terminal status', () => {
    useNotificationStore.setState({ preferencesLoaded: true })
    const store = useNotificationStore.getState()
    store.addNotification({ name: 'quota-worker', source: 'claude-code' }, 'running', 'rate_limited')
    store.addPersistentToast({
      id: 'persist-rl-1',
      type: 'agent',
      title: 'Agent done: quota-worker',
      body: 'Rate limited',
      action_url: '/agents',
    })
    expect(useNotificationStore.getState().notifications).toHaveLength(1)
  })
})
