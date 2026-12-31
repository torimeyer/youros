import { useEffect, useState, useCallback, useRef } from 'react'
import { flushSync } from 'react-dom'
import { isDemoMode } from '../lib/demoMode'
import {
  getServerOrigin,
  getSessionEpoch,
  isNativeIos,
  resolveWsUrl,
} from '../lib/serverOrigin'
import { onAppResume } from '../lib/nativeBridge'
import { apiFetch } from '../lib/remoteCsrf'

export interface WSMessage {
  type: string
  data?: string | Record<string, unknown>
  provider?: string
  model_id?: string
  model_label?: string
  execution_providers?: string[]
  usage?: {
    input_tokens: number
    output_tokens: number
    cache_creation_input_tokens?: number
    cache_read_input_tokens?: number
  }
  return_code?: number
  tab_id?: string
}

type ManagedWebSocket = WebSocket & {
  _shouldCloseOnOpen?: boolean
  _intentionalClose?: boolean
}

// Reconnect backoff: starts at 1 s, doubles each attempt, caps at 16 s.
const RECONNECT_BASE_MS = 1000
const RECONNECT_CAP_MS = 16000
// After this many consecutive failed connects, stop retrying and surface
// a visible error so the user is not left staring at a frozen chat panel.
export const RECONNECT_MAX_ATTEMPTS = 10
// If an OPEN socket has seen no server traffic (including heartbeat/ping) for
// longer than this when the app wakes from iOS suspension, reconnect cleanly
// so a zombie TCP socket never swallows the next send.
const STALE_SOCKET_RESUME_MS = 10_000

export interface UseWebSocketOptions {
  /**
   * The server finishes and saves a reply even when this connection drops, so
   * a drop is news ('connection_lost', then 'connection_restored'), not an
   * error. Only giving up after every retry is an error.
   */
  repliesSurviveDrops?: boolean
}

export function useWebSocket(path: string, autoConnect = false, options: UseWebSocketOptions = {}) {
  const repliesSurviveDrops = options.repliesSurviveDrops === true
  // True from a drop until the next successful connect.
  const droppedRef = useRef(false)
  const [isConnected, setIsConnected] = useState(false)
  const [lastMessage, setLastMessage] = useState<WSMessage | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const pathRef = useRef(path)
  const gotMessageRef = useRef(false)
  const hadErrorRef = useRef(false)
  // Tracks whether the server already sent a proper done/error for the
  // current turn. If the socket closes before that, we treat the close as
  // an unexpected drop and surface an error instead of a silent done.
  const streamEndedRef = useRef(true)
  // Tracks whether a server-sent done or error was already received for
  // the current turn. Used by onclose to avoid emitting a SECOND done
  // event that can trigger the grace-window timer again and produce a
  // flash of "Done." or a stale confirmedDoneIds entry.
  const serverDoneReceivedRef = useRef(false)
  // Queue of payloads the caller tried to send before the socket finished
  // opening. Flushed in order from the onopen handler so nothing is ever
  // silently dropped on the very first send after connect().
  const pendingSendsRef = useRef<string[]>([])
  // Reconnect state: consecutive failure count and the current backoff timer.
  const reconnectAttemptsRef = useRef(0)
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  // Tracks whether a native WS ticket fetch is in flight for the current session epoch
  // so rapid sends or duplicate connect() calls never waste tickets or race two sockets.
  const ticketInFlightRef = useRef<{ epoch: number; promise: Promise<string> } | null>(null)
  const isConnectingRef = useRef(false)
  const connectGenRef = useRef(0)
  const wantsConnectionRef = useRef(false)
  const lastServerActivityAtRef = useRef<number>(0)
  pathRef.current = path

  // Clear any pending reconnect timer.
  const clearReconnectTimer = useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      clearTimeout(reconnectTimerRef.current)
      reconnectTimerRef.current = null
    }
  }, [])

  const connect = useCallback(() => {
    if (isDemoMode()) {
      return
    }
    wantsConnectionRef.current = true
    const currentEpoch = getSessionEpoch()

    // Deduplicate concurrent native ticket fetches within the same session epoch.
    if (
      isNativeIos() &&
      isConnectingRef.current &&
      ticketInFlightRef.current &&
      ticketInFlightRef.current.epoch === currentEpoch
    ) {
      return
    }

    // Close existing connection if any. Never call close() on a socket
    // that is still in CONNECTING state: the browser logs
    // "WebSocket is closed before the connection is established"
    // which clutters the dev console and can mask real errors. Instead
    // mark the stale socket with _shouldCloseOnOpen so its onopen
    // handler closes it cleanly after the handshake finishes. This is
    // the exact path React 19's StrictMode dev double-effect hits.
    if (wsRef.current) {
      const prev = wsRef.current as ManagedWebSocket
      prev._intentionalClose = true
      if (prev.readyState === WebSocket.OPEN) {
        prev.close()
      } else if (prev.readyState === WebSocket.CONNECTING) {
        prev._shouldCloseOnOpen = true
      }
      wsRef.current = null
    }
    clearReconnectTimer()

    const sayDropped = () => {
      if (droppedRef.current) return
      droppedRef.current = true
      flushSync(() => {
        setLastMessage({ type: 'connection_lost' })
      })
    }

    const scheduleReconnect = (emitTransientError: boolean) => {
      if (reconnectTimerRef.current !== null) return
      // Count this as a failed connect/drop attempt.
      reconnectAttemptsRef.current += 1
      if (reconnectAttemptsRef.current >= RECONNECT_MAX_ATTEMPTS) {
        // Cap reached: stop retrying and surface a visible error.
        flushSync(() => {
          setLastMessage({
            type: 'error',
            data: 'Connection paused. Tap Reconnect or reopen the app.',
          })
        })
        return
      }
      // Exponential backoff: 1 s, 2 s, 4 s, 8 s, 16 s (capped).
      const delay = Math.min(
        RECONNECT_BASE_MS * Math.pow(2, reconnectAttemptsRef.current - 1),
        RECONNECT_CAP_MS,
      )
      reconnectTimerRef.current = setTimeout(() => {
        reconnectTimerRef.current = null
        connect()
      }, delay)
      if (repliesSurviveDrops) {
        sayDropped()
      } else if (emitTransientError) {
        flushSync(() => {
          setLastMessage({ type: 'error', data: 'Connection error. Please try again.' })
        })
      }
    }

    const openSocketWithUrl = (socketUrl: string, epoch: number) => {
      gotMessageRef.current = false
      hadErrorRef.current = false
      streamEndedRef.current = true
      serverDoneReceivedRef.current = false

      const ws = new WebSocket(socketUrl) as ManagedWebSocket
      ws.onopen = () => {
        isConnectingRef.current = false
        if (ws._shouldCloseOnOpen || getSessionEpoch() !== epoch || !wantsConnectionRef.current) {
          ws._intentionalClose = true
          ws.close()
          return
        }
        // Successful connect: reset the failure counter and mark fresh activity.
        reconnectAttemptsRef.current = 0
        lastServerActivityAtRef.current = Date.now()
        setIsConnected(true)
        // Flush any sends that were queued while the socket was still
        // connecting BEFORE emitting connection_restored so a queued chat turn
        // always hits the wire ahead of any rejoin frame triggered by reconnect.
        if (pendingSendsRef.current.length > 0) {
          const queued = pendingSendsRef.current
          pendingSendsRef.current = []
          for (const payload of queued) {
            streamEndedRef.current = false
            serverDoneReceivedRef.current = false
            ws.send(payload)
          }
        }
        if (droppedRef.current) {
          droppedRef.current = false
          flushSync(() => {
            setLastMessage({ type: 'connection_restored' })
          })
        }
      }
      ws.onclose = () => {
        isConnectingRef.current = false
        setIsConnected(false)
        if (wsRef.current === ws) {
          wsRef.current = null
        }
        if (ws._intentionalClose || getSessionEpoch() !== epoch) {
          return
        }
        // Three cases:
        // 1. Server already sent done/error or onerror already handled it ->
        //    close is handled. Do NOT emit a second done (it re-triggers the
        //    grace-window timer and can flash "Done." or leave stale
        //    confirmedDoneIds entries, or clobber an onerror message).
        // 2. Stream was in progress (tokens started, no done yet) -> socket
        //    dropped mid-turn. Surface an error so the bubble never stays blank.
        // 3. No messages at all and stream never started -> idle close after a
        //    connect-only cycle (chat panel opened then closed). Harmless done
        //    so any leftover streaming state gets cleared.
        if (serverDoneReceivedRef.current || hadErrorRef.current) {
          // Case 1: server handled the turn or onerror already surfaced an error.
        } else if (!streamEndedRef.current) {
          // Case 2: mid-stream drop.
          streamEndedRef.current = true
          if (repliesSurviveDrops) {
            sayDropped()
          } else {
            flushSync(() => {
              setLastMessage({
                type: 'error',
                data: 'Connection dropped before the response finished. Please try again.',
              })
            })
          }
        } else if (!repliesSurviveDrops) {
          // Case 3: idle close, no server events received at all.
          flushSync(() => {
            setLastMessage({ type: 'done' })
          })
        }
        // Unexpected close (not initiated by disconnect()): schedule reconnect
        // just like onerror, avoiding double-scheduling if onerror ran first.
        if (!hadErrorRef.current && reconnectTimerRef.current === null) {
          scheduleReconnect(false)
        }
      }
      ws.onerror = () => {
        isConnectingRef.current = false
        if (ws._intentionalClose || getSessionEpoch() !== epoch) return
        hadErrorRef.current = true
        streamEndedRef.current = true
        scheduleReconnect(true)
      }
      ws.onmessage = (event) => {
        if (getSessionEpoch() !== epoch) return
        lastServerActivityAtRef.current = Date.now()
        let parsed: WSMessage
        try {
          parsed = JSON.parse(event.data) as WSMessage
        } catch {
          gotMessageRef.current = true
          // The WS proxy (or the backend) sent a non-JSON frame.  This can
          // happen when the vite proxy forwards an HTTP-level error as plain
          // text instead of closing the socket cleanly.  Treat it as an
          // error so the chat panel shows a user-visible message instead of
          // crashing the handleMessage callback with an unhandled exception.
          streamEndedRef.current = true
          flushSync(() => {
            setLastMessage({ type: 'error', data: 'Unexpected response from server. Please try again.' })
          })
          return
        }
        // Heartbeat and ping keepalive frames exist only to keep the socket warm
        // during long silent phases (extended thinking, tool-use planning, or
        // idle state streams). They carry no user-facing content, must never
        // update lastMessage (or flushSync/setLastMessage would re-render the
        // consumer once per beat), and must not flip streamEndedRef either way
        // since they convey nothing about turn state.
        if (parsed.type === 'heartbeat' || parsed.type === 'ping') {
          return
        }
        gotMessageRef.current = true
        // Mark the stream as in-progress on any event that signals active
        // work so a mid-turn socket close becomes an error instead of a
        // silent done. tool_use and tool_result are included because a
        // turn that consists solely of tool calls (no text tokens) must
        // still surface a connection drop as an error.
        if (
          parsed.type === 'token' ||
          parsed.type === 'thinking' ||
          parsed.type === 'tool_use' ||
          parsed.type === 'tool_use_delta' ||
          parsed.type === 'mcp_tool_use' ||
          parsed.type === 'tool_result' ||
          parsed.type === 'mcp_tool_result' ||
          parsed.type === 'execution_provider'
        ) {
          streamEndedRef.current = false
        } else if (parsed.type === 'done' || parsed.type === 'error') {
          streamEndedRef.current = true
          serverDoneReceivedRef.current = true
        }
        // CRITICAL: flushSync forces React to commit this state update
        // synchronously instead of batching it with other onmessage events
        // that may arrive in quick succession. Without this, multi-AI chat
        // bursts (turn_start, token, turn_end, repeat) get coalesced into
        // a single re-render with only the LAST event surviving, so the
        // consumer effect drops every intermediate event and crams 6 turns
        // into one bubble. flushSync makes the consumer effect run once
        // per message, in order, the way the streaming protocol requires.
        flushSync(() => {
          setLastMessage(parsed)
        })
      }
      wsRef.current = ws
    }

    if (!isNativeIos()) {
      openSocketWithUrl(resolveWsUrl(pathRef.current), currentEpoch)
      return
    }

    if (!getServerOrigin()) {
      return
    }

    const gen = ++connectGenRef.current
    isConnectingRef.current = true
    const ticketPromise = (async (): Promise<string> => {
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

    ticketInFlightRef.current = { epoch: currentEpoch, promise: ticketPromise }
    void ticketPromise
      .then((ticket) => {
        if (ticketInFlightRef.current?.promise === ticketPromise) {
          ticketInFlightRef.current = null
        }
        if (
          connectGenRef.current !== gen ||
          getSessionEpoch() !== currentEpoch ||
          !wantsConnectionRef.current ||
          isDemoMode()
        ) {
          isConnectingRef.current = false
          return
        }
        openSocketWithUrl(resolveWsUrl(pathRef.current, ticket), currentEpoch)
      })
      .catch(() => {
        if (ticketInFlightRef.current?.promise === ticketPromise) {
          ticketInFlightRef.current = null
        }
        isConnectingRef.current = false
        if (
          connectGenRef.current !== gen ||
          getSessionEpoch() !== currentEpoch ||
          !wantsConnectionRef.current ||
          isDemoMode()
        ) {
          return
        }
        hadErrorRef.current = true
        streamEndedRef.current = true
        scheduleReconnect(true)
      })
  }, [clearReconnectTimer, repliesSurviveDrops])

  const disconnect = useCallback(() => {
    wantsConnectionRef.current = false
    connectGenRef.current += 1
    isConnectingRef.current = false
    ticketInFlightRef.current = null
    clearReconnectTimer()
    reconnectAttemptsRef.current = 0
    const ws = wsRef.current as ManagedWebSocket | null
    if (ws) {
      ws._intentionalClose = true
      // Same rule as connect(): do not call close() on a CONNECTING
      // socket. Mark it so onopen closes cleanly instead. This kills
      // the "closed before established" warning that React 19
      // StrictMode's double-effect used to fire on every mount.
      if (ws.readyState === WebSocket.OPEN) {
        ws.close()
      } else if (ws.readyState === WebSocket.CONNECTING) {
        ws._shouldCloseOnOpen = true
      }
    }
    wsRef.current = null
  }, [clearReconnectTimer])

  const send = useCallback((data: unknown) => {
    if (isDemoMode()) {
      return
    }
    const payload = JSON.stringify(data)
    const ws = wsRef.current
    if (ws?.readyState === WebSocket.OPEN) {
      // Mark the stream as in progress so a mid-turn close becomes an error
      // instead of a silent done. The server will flip this back to true
      // when it sends a real done or error event.
      streamEndedRef.current = false
      serverDoneReceivedRef.current = false
      ws.send(payload)
      return
    }
    if (ws?.readyState === WebSocket.CONNECTING || isConnectingRef.current) {
      // Socket is still handshaking (or fetching a native WS ticket). Queue
      // the payload so onopen flushes it as soon as the connection is live.
      pendingSendsRef.current.push(payload)
      return
    }
    // No socket yet. Open one and queue the payload so it is sent on open.
    pendingSendsRef.current.push(payload)
    if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
      connect()
    }
  }, [connect])

  useEffect(() => {
    if (autoConnect) connect()
    return () => disconnect()
  }, [autoConnect, connect, disconnect])

  // On native iOS, automatically reset reconnect backoff and reconnect when
  // returning to the foreground so a paused or stale connection recovers cleanly.
  useEffect(() => {
    return onAppResume(() => {
      if (isDemoMode() || !wantsConnectionRef.current) return
      const ws = wsRef.current
      if (ws?.readyState === WebSocket.CONNECTING || isConnectingRef.current) {
        return
      }
      if (ws?.readyState === WebSocket.OPEN) {
        if (Date.now() - lastServerActivityAtRef.current <= STALE_SOCKET_RESUME_MS) {
          return
        }
        // Socket has seen no server traffic for > 10 s across suspension;
        // reconnect cleanly and notify consumers so any in-flight reply rejoins.
        if (repliesSurviveDrops) {
          droppedRef.current = true
        }
      }
      reconnectAttemptsRef.current = 0
      clearReconnectTimer()
      connect()
    })
  }, [clearReconnectTimer, connect, repliesSurviveDrops])

  const reconnect = useCallback(() => {
    if (isDemoMode()) return
    reconnectAttemptsRef.current = 0
    clearReconnectTimer()
    connect()
  }, [clearReconnectTimer, connect])

  // Automatically try again when the browser or phone comes back online after
  // reconnect retries were paused.
  useEffect(() => {
    if (typeof window === 'undefined') return
    const handleOnline = () => {
      if (isDemoMode() || !wantsConnectionRef.current) return
      const ws = wsRef.current
      if (ws?.readyState === WebSocket.OPEN || ws?.readyState === WebSocket.CONNECTING || isConnectingRef.current) {
        return
      }
      reconnect()
    }
    window.addEventListener('online', handleOnline)
    return () => window.removeEventListener('online', handleOnline)
  }, [reconnect])

  return { connect, reconnect, disconnect, send, lastMessage, isConnected }
}
