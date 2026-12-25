import { useCallback, useEffect, useRef, useState } from 'react'
import { useRunningAgentsStore, type RunningAgent, type TerminatedAgent } from '../stores/runningAgents'
import { ACTIVE_HEARTBEAT_FRESHNESS_MS } from '../lib/agentUtils'
import { api } from '../lib/api'

const ACTIVE_STATUSES = new Set(['running', 'spawned', 'starting', 'stalled'])

/**
 * Exclude dead/stale ghost rows (explicit null PID or heartbeat older than
 * ACTIVE_HEARTBEAT_FRESHNESS_MS) so the sidebar agent badge matches the
 * Agents page's Active Sessions list, while still accepting minimal mock
 * fixtures that omit liveness metadata.
 */
export function isLiveFeedAgent(agent: RunningAgent, now: number = Date.now()): boolean {
  if (!ACTIVE_STATUSES.has(agent.status)) return false
  if (agent.last_heartbeat_at) {
    const age = now - Date.parse(agent.last_heartbeat_at)
    if (!Number.isNaN(age)) {
      return age <= ACTIVE_HEARTBEAT_FRESHNESS_MS
    }
  }
  if (agent.pid === null) return false
  return true
}
const FALLBACK_DELAY_MS = 3000
const FALLBACK_POLL_MS = 2000
// A burst of agent events (spawn wave, sweep) collapses into one refetch.
const REFETCH_COALESCE_MS = 200

// →2946: the Running Agents panel subscribes to the consolidated backend
// event stream (every domain publishes there) instead of the old
// agents-only WebSocket. Agent events carry type "agent.*".
export const EVENTS_STREAM_PATH = '/api/events'

interface BusEvent {
  type: string
  payload?: {
    name?: string
    status?: string
    terminal?: boolean
    feedback?: string
  }
}

export function useRunningAgentsFeed() {
  const setSnapshot = useRunningAgentsStore((s) => s.setSnapshot)
  const setConnected = useRunningAgentsStore((s) => s.setConnected)
  const setTerminatedAgent = useRunningAgentsStore((s) => s.setTerminatedAgent)
  const [isConnected, setIsConnected] = useState(false)
  const [pollFailed, setPollFailed] = useState(false)
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const fallbackTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const refetchTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const prevAgentsRef = useRef<RunningAgent[]>(useRunningAgentsStore.getState().agents)
  const reqSeqRef = useRef(0)
  const lastAppliedSeqRef = useRef(0)
  const mountedRef = useRef(true)

  // The stream carries event notifications, not agent lists; the list
  // itself comes from the REST endpoint on every agent event.
  const refetchSnapshot = useCallback(async () => {
    const seq = ++reqSeqRef.current
    try {
      const data = await api.get<{ agents?: RunningAgent[] } | RunningAgent[]>(
        '/agents?user_spawned_only=true',
      )
      if (!mountedRef.current || seq < lastAppliedSeqRef.current) return
      const list: RunningAgent[] | null = Array.isArray(data)
        ? data
        : data && typeof data === 'object' && Array.isArray((data as { agents?: unknown }).agents)
          ? (data as { agents: RunningAgent[] }).agents
          : null
      if (list === null) {
        setPollFailed(true)
        return
      }
      lastAppliedSeqRef.current = seq
      setPollFailed(false)
      const running = list.filter((a) => isLiveFeedAgent(a))
      // Skip setSnapshot when the agent list is identical. list.filter()
      // always returns a new array reference, which would cause storeAgents
      // to change every tick even when nothing is running (→1730).
      const prev = prevAgentsRef.current
      const changed =
        prev.length !== running.length ||
        running.some((a, i) => a.name !== prev[i]?.name || a.status !== prev[i]?.status)
      if (!changed) return
      prevAgentsRef.current = running
      setSnapshot(running.length, running)
    } catch {
      // Transient network or gateway error during backend restart: preserve
      // prevAgentsRef and the store snapshot (stale-while-reconnecting) until
      // a real 200 OK snapshot arrives (→3109).
      if (mountedRef.current && seq >= lastAppliedSeqRef.current) {
        setPollFailed(true)
      }
    }
  }, [setSnapshot])

  const scheduleRefetch = useCallback(() => {
    if (refetchTimerRef.current !== null) return
    refetchTimerRef.current = setTimeout(() => {
      refetchTimerRef.current = null
      void refetchSnapshot()
    }, REFETCH_COALESCE_MS)
  }, [refetchSnapshot])

  // Subscribe to the consolidated event stream (SSE).
  useEffect(() => {
    if (typeof EventSource === 'undefined') {
      // No SSE in this environment (jsdom, very old browsers): the REST
      // fallback below keeps the panel populated.
      return
    }
    const es = new EventSource(EVENTS_STREAM_PATH)
    es.onopen = () => {
      setIsConnected(true)
      // The stream sends no initial snapshot; fetch one so the panel is
      // fresh immediately on connect and reconnect.
      void refetchSnapshot()
    }
    es.onerror = () => {
      // EventSource reconnects on its own; flag the gap so the REST
      // fallback keeps the panel fresh meanwhile.
      setIsConnected(false)
    }
    es.onmessage = (event) => {
      let frame: BusEvent
      try {
        frame = JSON.parse(event.data) as BusEvent
      } catch {
        return // keepalives and malformed frames carry no agent state
      }
      if (!frame.type || !frame.type.startsWith('agent.')) return
      if (
        frame.type === 'agent.delta' &&
        frame.payload?.terminal === true &&
        frame.payload.feedback
      ) {
        setTerminatedAgent({
          name: frame.payload.name ?? '',
          status: frame.payload.status ?? '',
          feedback: frame.payload.feedback,
        } as TerminatedAgent)
      }
      scheduleRefetch()
    }
    return () => {
      es.close()
      if (refetchTimerRef.current !== null) {
        clearTimeout(refetchTimerRef.current)
        refetchTimerRef.current = null
      }
    }
  }, [refetchSnapshot, scheduleRefetch, setTerminatedAgent])

  // Mirror stream and snapshot health into the store; start/stop REST fallback
  // whenever the stream drops or snapshot polling fails.
  const isHealthy = isConnected && !pollFailed
  useEffect(() => {
    setConnected(isHealthy)

    if (isHealthy) {
      // Stream connected and latest snapshot succeeded: stop fallback polling
      if (fallbackTimerRef.current !== null) {
        clearTimeout(fallbackTimerRef.current)
        fallbackTimerRef.current = null
      }
      if (pollRef.current !== null) {
        clearInterval(pollRef.current)
        pollRef.current = null
      }
      return
    }

    // Stream down or snapshot poll failed: start fallback poll after FALLBACK_DELAY_MS
    if (pollRef.current === null && fallbackTimerRef.current === null) {
      fallbackTimerRef.current = setTimeout(() => {
        fallbackTimerRef.current = null
        if (pollRef.current !== null) return
        pollRef.current = setInterval(() => {
          void refetchSnapshot()
        }, FALLBACK_POLL_MS)
      }, FALLBACK_DELAY_MS)
    }

    return () => {
      if (fallbackTimerRef.current !== null) {
        clearTimeout(fallbackTimerRef.current)
        fallbackTimerRef.current = null
      }
    }
  }, [isHealthy, setConnected, refetchSnapshot])

  // Cleanup on unmount
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (pollRef.current !== null) clearInterval(pollRef.current)
      if (fallbackTimerRef.current !== null) clearTimeout(fallbackTimerRef.current)
      if (refetchTimerRef.current !== null) clearTimeout(refetchTimerRef.current)
    }
  }, [])
}
