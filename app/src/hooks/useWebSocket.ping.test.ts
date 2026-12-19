import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useWebSocket, RECONNECT_MAX_ATTEMPTS } from './useWebSocket'
import { subscribeSharedSocket, _resetSharedSockets } from '../lib/sharedSocket'
import { useSessionsFeed } from './useSessionsFeed'
import { useGrantsFeed } from './useGrantsFeed'
import { useLocksFeed } from './useLocksFeed'
import { useSessionsStore } from '../stores/sessionsStore'
import { useGrantsStore } from '../stores/grantsStore'
import { useLocksStore } from '../stores/locksStore'
import { api } from '../lib/api'

class FakeWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  static instances: FakeWebSocket[] = []

  onopen: ((ev: unknown) => void) | null = null
  onclose: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  readyState = FakeWebSocket.CONNECTING
  closeCallCount = 0
  url: string

  constructor(url: string) {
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

describe('useWebSocket ping keepalives and unexpected onclose reconnect', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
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
    expect(String(result.current.lastMessage?.data || '')).toMatch(/refresh/i)

    act(() => vi.advanceTimersByTime(60_000))
    expect(FakeWebSocket.instances).toHaveLength(RECONNECT_MAX_ATTEMPTS)
  })
})

describe('sharedSocket late-subscriber onOpen', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
  })

  afterEach(() => {
    _resetSharedSockets()
    vi.restoreAllMocks()
  })

  it('invokes onOpen immediately when subscribing to an already-open channel', () => {
    const firstOnOpen = vi.fn()
    const off1 = subscribeSharedSocket('/api/ws/sessions/state', { onOpen: firstOnOpen })
    const ws = FakeWebSocket.instances[0]
    expect(firstOnOpen).not.toHaveBeenCalled()

    ws.triggerOpen()
    expect(firstOnOpen).toHaveBeenCalledTimes(1)

    const lateOnOpen = vi.fn()
    const off2 = subscribeSharedSocket('/api/ws/sessions/state', { onOpen: lateOnOpen })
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
})

describe('shared-socket feed hooks (sessions, grants, locks)', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.useFakeTimers()
    useSessionsStore.setState({ sessions: [], locks: [], events: [], connected: false, lastUpdatedAt: null })
    useGrantsStore.setState({ grants: [], connected: false })
    useLocksStore.setState({ locks: [], wsConnected: false })
  })

  afterEach(() => {
    _resetSharedSockets()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('useSessionsFeed shares one socket, ignores pings with zero re-renders, and notifies late subscribers', async () => {
    let renderCount = 0
    const { unmount } = renderHook(() => {
      renderCount += 1
      useSessionsFeed()
    })

    const ws = FakeWebSocket.instances.find((w) => w.url.endsWith('/api/ws/sessions/state'))!
    expect(ws).toBeDefined()

    act(() => ws.triggerOpen())
    expect(useSessionsStore.getState().connected).toBe(true)

    const rendersBeforeFrames = renderCount
    act(() => {
      ws.emit({ type: 'ping' })
      ws.emit({ type: 'ping' })
      ws.emit({
        type: 'snapshot',
        sessions: [
          {
            id: 's1',
            name: 's1',
            type: 'claude',
            started_at: null,
            last_active_at: '2026-12-19T00:00:00Z',
            status: 'active',
          },
        ],
        locks: [],
        events: [],
      })
    })

    expect(renderCount).toBe(rendersBeforeFrames)
    expect(useSessionsStore.getState().sessions.map((s) => s.id)).toEqual(['s1'])

    // Late subscriber sees open state immediately without opening a second socket.
    const lateOnOpen = vi.fn()
    const offLate = subscribeSharedSocket('/api/ws/sessions/state', { onOpen: lateOnOpen })
    expect(lateOnOpen).toHaveBeenCalledTimes(1)
    expect(FakeWebSocket.instances.filter((w) => w.url.endsWith('/api/ws/sessions/state'))).toHaveLength(1)

    offLate()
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
