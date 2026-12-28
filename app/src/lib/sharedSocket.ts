import { reportError } from './reportError'
import { isDemoMode } from './demoMode'
import {
  getServerOrigin,
  getSessionEpoch,
  isNativeIos,
  resolveWsUrl,
} from './serverOrigin'
import { onAppResume } from './nativeBridge'
import { apiFetch } from './remoteCsrf'

/**
 * Shared, reference-counted WebSocket manager.
 *
 * The problem this solves: several React components and hooks want to
 * listen to the same backend channel (for example the notifications feed
 * and the task-finished chime both listen to /api/ws/notifications, and
 * the dashboard data feed is mounted both at the app shell and on the
 * dashboard page). Before this manager, each of those opened its own
 * socket, so a single channel could hold three or four connections at
 * once. React's development double-mount made it worse. Many duplicate
 * sockets plus their keepalive traffic were enough to saturate the
 * single-threaded backend and stop it answering new requests.
 *
 * The fix: there is exactly ONE socket per (origin, channelPath).
 * The first listener opens it, every later listener shares it, and it is
 * closed only when the last listener goes away. Reconnect timing lives
 * here too, so a reconnect can never leak a second live socket for the
 * same channel.
 */

type Listener = {
  onMessage?: (data: unknown) => void
  onOpen?: () => void
  onClose?: () => void
}

type Channel = {
  key: string
  path: string
  epoch: number
  ws: WebSocket | null
  listeners: Set<Listener>
  reconnectTimer: ReturnType<typeof setTimeout> | null
  needsReconnect: boolean
  // Single shared in-flight ticket fetch promise for this channel + epoch
  // so simultaneous subscribers never request duplicate WS tickets.
  pendingTicket: Promise<string | null> | null
  connectGen: number
  // True once the last listener has unsubscribed and the channel is being
  // torn down. Guards against a queued reconnect re-opening a dead channel.
  closing: boolean
}

const RECONNECT_MS = 5000

// Fallback constants guard against test WebSocket stubs that omit static OPEN/CONNECTING.
function wsOpenState(): number {
  return typeof WebSocket !== 'undefined' && typeof WebSocket.OPEN === 'number'
    ? WebSocket.OPEN
    : 1
}

function wsConnectingState(): number {
  return typeof WebSocket !== 'undefined' && typeof WebSocket.CONNECTING === 'number'
    ? WebSocket.CONNECTING
    : 0
}

function isDocumentHidden(): boolean {
  return typeof document !== 'undefined' && Boolean(document.hidden)
}

function buildChannelKey(path: string): string {
  return `${getServerOrigin() || 'web'}|${path}`
}

// One entry per "${origin}|${channelPath}". A channel exists only while it has at least
// one listener; it is deleted from the map when the final listener leaves.
const channels = new Map<string, Channel>()
let visibilityListenerAttached = false
let appResumeUnsubscribe: (() => void) | null = null

function resumeChannels() {
  for (const ch of channels.values()) {
    if (
      !ch.closing &&
      ch.listeners.size > 0 &&
      ch.ws === null &&
      ch.pendingTicket === null &&
      (ch.needsReconnect || ch.reconnectTimer !== null)
    ) {
      ch.needsReconnect = false
      openSocket(ch)
    }
  }
}

function onDocumentVisibilityChange() {
  if (isDocumentHidden()) {
    for (const ch of channels.values()) {
      if (ch.reconnectTimer !== null) {
        clearTimeout(ch.reconnectTimer)
        ch.reconnectTimer = null
        ch.needsReconnect = true
      }
    }
    return
  }

  for (const ch of channels.values()) {
    if (
      !ch.closing &&
      ch.listeners.size > 0 &&
      ch.ws === null &&
      ch.pendingTicket === null &&
      ch.needsReconnect
    ) {
      ch.needsReconnect = false
      openSocket(ch)
    }
  }
}

function ensureLifecycleListeners() {
  if (!visibilityListenerAttached && typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onDocumentVisibilityChange)
    visibilityListenerAttached = true
  }
  if (!appResumeUnsubscribe && isNativeIos()) {
    appResumeUnsubscribe = onAppResume(() => {
      resumeChannels()
    })
  }
}

function removeLifecycleListenersIfIdle() {
  if (channels.size > 0) return
  if (visibilityListenerAttached && typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', onDocumentVisibilityChange)
    visibilityListenerAttached = false
  }
  if (appResumeUnsubscribe) {
    appResumeUnsubscribe()
    appResumeUnsubscribe = null
  }
}

async function fetchWsTicketForChannel(channel: Channel): Promise<string | null> {
  if (channel.pendingTicket) {
    return channel.pendingTicket
  }
  const requestPromise = (async (): Promise<string | null> => {
    const res = await apiFetch('/api/remote-access/ws-ticket', {
      method: 'POST',
    })
    if (!res.ok) {
      throw new Error(`WS ticket HTTP ${res.status}`)
    }
    const data = (await res.json()) as { ticket?: unknown }
    const ticket = typeof data?.ticket === 'string' ? data.ticket.trim() : ''
    if (!ticket) {
      throw new Error('Missing WS ticket')
    }
    return ticket
  })()

  channel.pendingTicket = requestPromise
  try {
    return await requestPromise
  } finally {
    if (channel.pendingTicket === requestPromise) {
      channel.pendingTicket = null
    }
  }
}

function scheduleReconnect(channel: Channel) {
  // Only schedule a reconnect if the channel is still wanted (has
  // listeners) and is not being torn down. Exactly one reconnect timer
  // can be pending per channel, so a reconnect can never spawn a second
  // socket.
  if (channel.closing || channel.listeners.size === 0) return
  if (channel.epoch !== getSessionEpoch() || channels.get(channel.key) !== channel) return
  ensureLifecycleListeners()
  if (isDocumentHidden()) {
    if (channel.reconnectTimer !== null) {
      clearTimeout(channel.reconnectTimer)
      channel.reconnectTimer = null
    }
    channel.needsReconnect = true
    return
  }
  channel.needsReconnect = false
  if (channel.reconnectTimer !== null) return
  channel.reconnectTimer = setTimeout(() => {
    channel.reconnectTimer = null
    if (isDocumentHidden()) {
      channel.needsReconnect = true
      return
    }
    openSocket(channel)
  }, RECONNECT_MS)
}

function attachSocket(channel: Channel, socketUrl: string) {
  if (
    channel.closing ||
    channel.epoch !== getSessionEpoch() ||
    channels.get(channel.key) !== channel
  ) {
    return
  }

  let ws: WebSocket
  try {
    ws = new WebSocket(socketUrl)
  } catch (e) {
    reportError(`Shared socket connect error (${channel.path})`, e)
    for (const l of Array.from(channel.listeners)) l.onClose?.()
    scheduleReconnect(channel)
    return
  }
  channel.ws = ws

  ws.onopen = () => {
    // A late-arriving open for a socket we already replaced or are tearing
    // down should not notify listeners.
    if (
      channel.ws !== ws ||
      channel.closing ||
      channel.epoch !== getSessionEpoch() ||
      channels.get(channel.key) !== channel
    ) {
      try {
        ws.close()
      } catch {
        // ignore
      }
      return
    }
    for (const l of channel.listeners) l.onOpen?.()
  }

  ws.onmessage = (event: MessageEvent) => {
    if (channel.ws !== ws || channel.epoch !== getSessionEpoch()) return
    let parsed: unknown
    try {
      parsed = JSON.parse(event.data)
    } catch {
      // Non-JSON frame. Each listener decides what to do with raw frames;
      // we simply do not forward unparseable data.
      return
    }
    for (const l of channel.listeners) l.onMessage?.(parsed)
  }

  ws.onerror = () => {
    if (channel.ws !== ws) return
    // onclose handles reconnect; nothing extra needed here.
  }

  ws.onclose = () => {
    if (channel.ws === ws) channel.ws = null
    // Tell listeners the channel went down so they can start their own
    // HTTP fallback if they have one.
    for (const l of channel.listeners) l.onClose?.()
    scheduleReconnect(channel)
  }
}

function openSocket(channel: Channel) {
  if (channel.closing || isDemoMode()) return
  if (channel.epoch !== getSessionEpoch() || channels.get(channel.key) !== channel) return
  // Never hold two live sockets for one channel. If one already exists in
  // a non-closed state, reuse it.
  if (
    channel.ws &&
    (channel.ws.readyState === wsOpenState() ||
      channel.ws.readyState === wsConnectingState())
  ) {
    return
  }
  // If a WS ticket fetch is already in flight for this channel, wait for it
  // instead of issuing a second ticket or opening a duplicate socket.
  if (channel.pendingTicket !== null) {
    return
  }

  if (channel.reconnectTimer !== null) {
    clearTimeout(channel.reconnectTimer)
    channel.reconnectTimer = null
  }
  channel.needsReconnect = false

  if (!isNativeIos()) {
    attachSocket(channel, resolveWsUrl(channel.path))
    return
  }

  if (!getServerOrigin()) {
    return
  }

  const gen = ++channel.connectGen
  const epoch = channel.epoch
  void fetchWsTicketForChannel(channel)
    .then((ticket) => {
      if (
        channel.closing ||
        channel.connectGen !== gen ||
        getSessionEpoch() !== epoch ||
        channels.get(channel.key) !== channel
      ) {
        return
      }
      attachSocket(channel, resolveWsUrl(channel.path, ticket))
    })
    .catch((e) => {
      if (
        channel.closing ||
        channel.connectGen !== gen ||
        getSessionEpoch() !== epoch ||
        channels.get(channel.key) !== channel
      ) {
        return
      }
      reportError(`Shared socket ticket error (${channel.path})`, e)
      for (const l of Array.from(channel.listeners)) l.onClose?.()
      scheduleReconnect(channel)
    })
}

function teardownChannel(channel: Channel) {
  channel.closing = true
  channel.needsReconnect = false
  channel.connectGen += 1
  channel.pendingTicket = null
  if (channel.reconnectTimer !== null) {
    clearTimeout(channel.reconnectTimer)
    channel.reconnectTimer = null
  }
  const ws = channel.ws
  channel.ws = null
  if (ws) {
    // Detach handlers so a close fired by our own close() call does not
    // notify listeners that are already gone or schedule a reconnect.
    ws.onopen = null
    ws.onmessage = null
    ws.onerror = null
    ws.onclose = null
    if (
      ws.readyState === undefined ||
      ws.readyState === wsOpenState() ||
      ws.readyState === wsConnectingState()
    ) {
      try {
        ws.close()
      } catch {
        // ignore
      }
    }
  }
  if (channels.get(channel.key) === channel) {
    channels.delete(channel.key)
  }
  removeLifecycleListenersIfIdle()
}

/**
 * Immediately close every shared WebSocket, cancel all reconnect timers,
 * and discard any pending ticket fetches (used on Mac switch or revocation).
 */
export function closeAllSharedSockets(): void {
  for (const ch of Array.from(channels.values())) {
    teardownChannel(ch)
  }
  channels.clear()
  removeLifecycleListenersIfIdle()
}

/**
 * Subscribe to a shared channel. Returns an unsubscribe function.
 *
 * The first subscriber to a (origin, path) opens the socket; later subscribers
 * share it. The socket closes when the last subscriber unsubscribes.
 */
export function subscribeSharedSocket(path: string, listener: Listener): () => void {
  if (isDemoMode()) {
    return () => {}
  }

  const key = buildChannelKey(path)
  const epoch = getSessionEpoch()
  let channel = channels.get(key)
  if (channel && channel.epoch !== epoch) {
    teardownChannel(channel)
    channel = undefined
  }

  if (!channel) {
    channel = {
      key,
      path,
      epoch,
      ws: null,
      listeners: new Set(),
      reconnectTimer: null,
      needsReconnect: false,
      pendingTicket: null,
      connectGen: 0,
      closing: false,
    }
    channels.set(key, channel)
    ensureLifecycleListeners()
    channel.listeners.add(listener)
    openSocket(channel)
  } else {
    channel.listeners.add(listener)
    // If a previous teardown was in flight for this exact object or a
    // reconnect timer was waiting, clear the timer and reopen immediately
    // so two sockets or duplicate timers can never race.
    channel.closing = false
    if (channel.reconnectTimer !== null) {
      clearTimeout(channel.reconnectTimer)
      channel.reconnectTimer = null
    }
    openSocket(channel)
    if (channel.ws?.readyState === wsOpenState()) {
      listener.onOpen?.()
    }
  }

  const subscribedChannel = channel
  let unsubscribed = false
  return () => {
    if (unsubscribed) return
    unsubscribed = true
    subscribedChannel.listeners.delete(listener)
    if (subscribedChannel.listeners.size === 0) {
      teardownChannel(subscribedChannel)
    }
  }
}

// Test-only: report how many live channels (one socket each) exist. Used
// by unit tests to assert there is exactly one socket per channel.
export function _activeChannelCount(): number {
  return channels.size
}

// Test-only: reset all channel state between tests.
export function _resetSharedSockets(): void {
  closeAllSharedSockets()
}
