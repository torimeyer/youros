import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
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
    addListener: vi.fn().mockResolvedValue({ remove: vi.fn().mockResolvedValue(undefined) }),
  },
}))

import {
  subscribeSharedSocket,
  closeAllSharedSockets,
  _activeChannelCount,
  _resetSharedSockets,
} from './sharedSocket'
import {
  bumpSessionEpoch,
  resetNativeAuthForTests,
  saveNativePairing,
} from './serverOrigin'
import { enterDemoMode, exitDemoMode } from './demoMode'

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  static OPEN = 1
  static CONNECTING = 0
  static CLOSING = 2
  static CLOSED = 3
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

  close() {
    this.closeCallCount += 1
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.({})
  }

  triggerOpen() {
    this.readyState = FakeWebSocket.OPEN
    this.onopen?.({})
  }
  triggerClose() {
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.({})
  }
  triggerMessage(obj: unknown) {
    this.onmessage?.({ data: JSON.stringify(obj) })
  }

  // Only sockets actually attached to a channel count as "live" for the
  // duplicate-socket assertion: a socket we deliberately closed is not.
  get isLive() {
    return this.readyState === FakeWebSocket.OPEN || this.readyState === FakeWebSocket.CONNECTING
  }
}

function liveCount() {
  return FakeWebSocket.instances.filter((w) => w.isLive).length
}

describe('sharedSocket — one socket per channel', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.useFakeTimers()
  })

  afterEach(() => {
    _resetSharedSockets()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('opens exactly one socket for the first subscriber', () => {
    subscribeSharedSocket('/api/ws/notifications', {})
    expect(FakeWebSocket.instances.length).toBe(1)
    expect(_activeChannelCount()).toBe(1)
  })

  it('shares a single socket across many subscribers on the same path', () => {
    const a = subscribeSharedSocket('/api/ws/notifications', {})
    const b = subscribeSharedSocket('/api/ws/notifications', {})
    const c = subscribeSharedSocket('/api/ws/notifications', {})
    // Three listeners, but still ONE socket and ONE channel.
    expect(FakeWebSocket.instances.length).toBe(1)
    expect(liveCount()).toBe(1)
    expect(_activeChannelCount()).toBe(1)
    a()
    b()
    c()
  })

  it('keeps the socket open until the LAST subscriber unsubscribes', () => {
    const a = subscribeSharedSocket('/api/ws/notifications', {})
    const b = subscribeSharedSocket('/api/ws/notifications', {})
    const ws = FakeWebSocket.instances[0]
    ws.triggerOpen()

    a() // first leaves — socket must stay open
    expect(ws.closeCallCount).toBe(0)
    expect(liveCount()).toBe(1)

    b() // last leaves — socket closes now
    expect(ws.closeCallCount).toBe(1)
    expect(liveCount()).toBe(0)
    expect(_activeChannelCount()).toBe(0)
  })

  it('opens separate sockets for separate channels', () => {
    subscribeSharedSocket('/api/ws/notifications', {})
    subscribeSharedSocket('/api/ws/dashboard/data', {})
    subscribeSharedSocket('/api/ws/calendar/events', {})
    expect(_activeChannelCount()).toBe(3)
    expect(liveCount()).toBe(3)
  })

  it('delivers messages to every subscriber on the channel', () => {
    const seenA: unknown[] = []
    const seenB: unknown[] = []
    subscribeSharedSocket('/api/ws/notifications', { onMessage: (d) => seenA.push(d) })
    subscribeSharedSocket('/api/ws/notifications', { onMessage: (d) => seenB.push(d) })
    const ws = FakeWebSocket.instances[0]
    ws.triggerOpen()
    ws.triggerMessage({ type: 'snapshot', notifications: [] })
    expect(seenA).toHaveLength(1)
    expect(seenB).toHaveLength(1)
  })

  it('reconnects after a drop without leaking a second live socket', () => {
    subscribeSharedSocket('/api/ws/dashboard/data', {})
    const ws1 = FakeWebSocket.instances[0]
    ws1.triggerOpen()
    ws1.triggerClose() // server drops the socket

    // Exactly one reconnect fires after the delay, producing one new socket.
    vi.advanceTimersByTime(5000)
    expect(FakeWebSocket.instances.length).toBe(2)
    expect(liveCount()).toBe(1) // old one is closed, only the new one is live
  })

  it('does not reconnect once the last subscriber has left', () => {
    const off = subscribeSharedSocket('/api/ws/dashboard/data', {})
    const ws = FakeWebSocket.instances[0]
    ws.triggerOpen()
    off() // teardown
    expect(_activeChannelCount()).toBe(0)

    // Even if timers run, no new socket should appear.
    vi.advanceTimersByTime(60_000)
    expect(FakeWebSocket.instances.length).toBe(1)
    expect(liveCount()).toBe(0)
  })

  it('survives a simulated React StrictMode double subscribe/unsubscribe with one socket', () => {
    // StrictMode dev double-invoke pattern: subscribe, unsubscribe, subscribe.
    const off1 = subscribeSharedSocket('/api/ws/calendar/events', {})
    off1()
    const off2 = subscribeSharedSocket('/api/ws/calendar/events', {})
    // After the dust settles there is one channel and one live socket.
    expect(_activeChannelCount()).toBe(1)
    expect(liveCount()).toBe(1)
    off2()
    expect(_activeChannelCount()).toBe(0)
    expect(liveCount()).toBe(0)
  })
})

describe('sharedSocket native iOS tickets, origin isolation, and closeAllSharedSockets', () => {
  beforeEach(() => {
    exitDemoMode()
    resetNativeAuthForTests()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
  })

  afterEach(() => {
    _resetSharedSockets()
    exitDemoMode()
    resetNativeAuthForTests()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('deduplicates simultaneous subscribers on native iOS into 1 ws-ticket fetch and 1 socket', async () => {
    capMock.isNativePlatform = true
    await saveNativePairing('https://mac-a.tail123.ts.net', 'tok-a')

    let resolveTicket!: (res: Response) => void
    const fetchMock = vi.fn().mockImplementation(
      () =>
        new Promise<Response>((resolve) => {
          resolveTicket = resolve
        }),
    )
    global.fetch = fetchMock as unknown as typeof fetch

    const seenA: unknown[] = []
    const seenB: unknown[] = []
    const offA = subscribeSharedSocket('/api/ws/notifications', { onMessage: (d) => seenA.push(d) })
    const offB = subscribeSharedSocket('/api/ws/notifications', { onMessage: (d) => seenB.push(d) })

    // Only ONE ticket request should be fired while both subscribers attach.
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://mac-a.tail123.ts.net/api/remote-access/ws-ticket',
      expect.objectContaining({
        method: 'POST',
        credentials: 'omit',
        redirect: 'error',
        headers: expect.objectContaining({ Authorization: 'Bearer tok-a' }),
      }),
    )

    resolveTicket(
      new Response(JSON.stringify({ ticket: 'tkt-shared-1', expires_in: 30 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    await vi.waitFor(() => {
      expect(FakeWebSocket.instances).toHaveLength(1)
    })

    const ws = FakeWebSocket.instances[0]
    expect(ws.url).toBe('wss://mac-a.tail123.ts.net/api/ws/notifications?ticket=tkt-shared-1')
    ws.triggerOpen()
    ws.triggerMessage({ type: 'snapshot', notifications: [] })
    expect(seenA).toHaveLength(1)
    expect(seenB).toHaveLength(1)

    offA()
    offB()
  })

  it('closeAllSharedSockets closes live sockets, cancels reconnects, and discards in-flight Mac A tickets on Mac switch', async () => {
    vi.useFakeTimers()
    capMock.isNativePlatform = true
    await saveNativePairing('https://mac-a.tail123.ts.net', 'tok-a')

    let resolveMacATicket!: (res: Response) => void
    const fetchMock = vi.fn().mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveMacATicket = resolve
        }),
    )
    global.fetch = fetchMock as unknown as typeof fetch

    subscribeSharedSocket('/api/ws/dashboard/data', {})
    expect(fetchMock).toHaveBeenCalledTimes(1)

    // Switch Macs: closeAllSharedSockets + bumpSessionEpoch + save Mac B
    closeAllSharedSockets()
    bumpSessionEpoch()
    await saveNativePairing('https://mac-b.tail123.ts.net', 'tok-b')

    // Late resolution of Mac A's ticket MUST NOT open a socket!
    resolveMacATicket(
      new Response(JSON.stringify({ ticket: 'late-mac-a-ticket' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    await Promise.resolve()
    await Promise.resolve()
    expect(FakeWebSocket.instances).toHaveLength(0)

    // Now subscribing on Mac B opens a fresh channel keyed to Mac B
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ ticket: 'mac-b-ticket' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    const offB = subscribeSharedSocket('/api/ws/dashboard/data', {})
    await vi.waitFor(() => {
      expect(FakeWebSocket.instances).toHaveLength(1)
    })
    expect(FakeWebSocket.instances[0].url).toBe(
      'wss://mac-b.tail123.ts.net/api/ws/dashboard/data?ticket=mac-b-ticket',
    )
    offB()
  })

  it('does not open real WebSockets while Demo Mode is active', () => {
    enterDemoMode()
    const off = subscribeSharedSocket('/api/ws/notifications', {})
    expect(FakeWebSocket.instances).toHaveLength(0)
    expect(_activeChannelCount()).toBe(0)
    off()
  })
})
