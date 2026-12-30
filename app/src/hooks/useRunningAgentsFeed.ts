import { useCallback, useEffect, useRef, useState } from 'react'
import { useRunningAgentsStore, type RunningAgent, type TerminatedAgent } from '../stores/runningAgents'
import { isDismissed, onAgentsChange } from '../lib/sidebarBus'
import {
  isUserSpawnedAgent,
  isAgentActive,
  ACTIVE_HEARTBEAT_FRESHNESS_MS,
} from '../lib/agentUtils'
import { api } from '../lib/api'
import { apiFetch } from '../lib/remoteCsrf'
import { isDemoMode } from '../lib/demoMode'
import { privacyEpoch } from '../lib/privacyEpoch'
import { isNativeIos } from '../lib/serverOrigin'
import { onAppResume } from '../lib/nativeBridge'

function isDocumentHidden(): boolean {
  return typeof document !== 'undefined' && Boolean(document.hidden)
}

/**
 * Exclude dead/stale ghost rows (explicit null PID or heartbeat older than
 * ACTIVE_HEARTBEAT_FRESHNESS_MS) and align stalled-agent liveness with
 * isAgentActive so the sidebar agent badge matches the Agents page's Active
 * Sessions list, while still accepting minimal mock fixtures that omit
 * liveness metadata.
 */
export function isLiveFeedAgent(agent: RunningAgent, now: number = Date.now()): boolean {
  if (agent.name === 'daemon' || isDismissed(agent.name) || !isUserSpawnedAgent(agent)) return false
  const hasLivenessMetadata =
    agent.last_heartbeat_at !== undefined || agent.pid !== undefined
  if (!hasLivenessMetadata && agent.status === 'stalled') {
    return true
  }
  if (
    !isAgentActive(
      { status: agent.status, last_heartbeat_at: agent.last_heartbeat_at ?? undefined },
      now,
    )
  ) {
    return false
  }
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
export const NATIVE_POLL_MS = 10_000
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
  const reqSeqRef = useRef(0)
  const lastAppliedSeqRef = useRef(0)
  const mountedRef = useRef(true)

  // The stream carries event notifications, not agent lists; the list
  // itself comes from the REST endpoint on every agent event.
  const refetchSnapshot = useCallback(async () => {
    const seq = ++reqSeqRef.current
    const asked = privacyEpoch()
    const useDirectApiFetch = isNativeIos() || isDemoMode()
    try {
      let data: { agents?: RunningAgent[] } | RunningAgent[]
      if (useDirectApiFetch) {
        const res = await apiFetch('/api/agents?user_spawned_only=true')
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`)
        }
        data = (await res.json()) as { agents?: RunningAgent[] } | RunningAgent[]
      } else {
        data = await api.get<{ agents?: RunningAgent[] } | RunningAgent[]>(
          '/agents?user_spawned_only=true',
        )
      }
      if (!mountedRef.current || seq < lastAppliedSeqRef.current || asked !== privacyEpoch()) return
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
      if (useDirectApiFetch) {
        setIsConnected(true)
      }
      // Compare with the actual store (which also receives optimistic spawns).
      // Its setter preserves references on identical snapshots.
      const now = Date.now()
      const running = [...new Map(list.filter(a => isLiveFeedAgent(a, now)).map(a => [a.name, a])).values()]
      setSnapshot(running.length, running)
    } catch {
      // Transient network or gateway error during backend restart: preserve
      // the store snapshot (stale-while-reconnecting) until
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

  // Subscribe to the consolidated event stream (SSE) on web, or use 10s
  // polling via apiFetch on native iOS and local fixtures in Demo Mode.
  useEffect(() => {
    if (isDemoMode()) {
      void refetchSnapshot()
      return () => {
        if (refetchTimerRef.current !== null) {
          clearTimeout(refetchTimerRef.current)
          refetchTimerRef.current = null
        }
      }
    }

    if (isNativeIos()) {
      void refetchSnapshot()
      const timer = setInterval(() => {
        if (isDocumentHidden()) return
        void refetchSnapshot()
      }, NATIVE_POLL_MS)
      const offResume = onAppResume(() => {
        void refetchSnapshot()
      })
      return () => {
        clearInterval(timer)
        offResume()
        if (refetchTimerRef.current !== null) {
          clearTimeout(refetchTimerRef.current)
          refetchTimerRef.current = null
        }
      }
    }

    if (typeof EventSource === 'undefined') {
      // No SSE in this environment (jsdom, very old browsers): the REST
      // fallback below keeps the panel populated.
      return
    }
    let es: EventSource | null = null

    const closeStream = () => {
      if (es !== null) {
        es.close()
        es = null
      }
      setIsConnected(false)
    }

    const openStream = () => {
      if (es !== null) return
      const next = new EventSource(EVENTS_STREAM_PATH)
      es = next
      next.onopen = () => {
        setIsConnected(true)
        // The stream sends no initial snapshot; fetch one so the panel is
        // fresh immediately on connect and reconnect.
        void refetchSnapshot()
      }
      next.onerror = () => {
        // EventSource reconnects on its own; flag the gap so the REST
        // fallback keeps the panel fresh meanwhile.
        setIsConnected(false)
      }
      next.onmessage = (event) => {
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
    }

    // Full-page navigations place prior documents in Chromium's Back-Forward
    // Cache without running React unmount cleanups. Close the HTTP/1.1 SSE
    // socket on pagehide so cached pages never starve Chrome's 6-connection
    // per-origin pool, and reopen if restored from BFCache.
    const onPageHide = () => {
      closeStream()
    }
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) {
        openStream()
      }
    }

    openStream()
    window.addEventListener('pagehide', onPageHide)
    window.addEventListener('pageshow', onPageShow)

    return () => {
      window.removeEventListener('pagehide', onPageHide)
      window.removeEventListener('pageshow', onPageShow)
      closeStream()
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

    const stopFallbackPolling = () => {
      if (fallbackTimerRef.current !== null) {
        clearTimeout(fallbackTimerRef.current)
        fallbackTimerRef.current = null
      }
      if (pollRef.current !== null) {
        clearInterval(pollRef.current)
        pollRef.current = null
      }
    }

    const startFallbackPolling = () => {
      if (isHealthy || isDocumentHidden()) return
      if (pollRef.current === null && fallbackTimerRef.current === null) {
        fallbackTimerRef.current = setTimeout(() => {
          fallbackTimerRef.current = null
          if (pollRef.current !== null || isDocumentHidden()) return
          pollRef.current = setInterval(() => {
            if (isDocumentHidden()) return
            void refetchSnapshot()
          }, FALLBACK_POLL_MS)
        }, FALLBACK_DELAY_MS)
      }
    }

    if (isHealthy || isNativeIos() || isDemoMode()) {
      // Stream connected (or native iOS / Demo Mode manages its own fetch cadence): stop fallback polling
      stopFallbackPolling()
      return
    }

    // Stream down or snapshot poll failed: start fallback poll after FALLBACK_DELAY_MS
    startFallbackPolling()

    const onVisibilityChange = () => {
      if (isDocumentHidden()) {
        stopFallbackPolling()
      } else {
        startFallbackPolling()
      }
    }
    document.addEventListener('visibilitychange', onVisibilityChange)

    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange)
      if (fallbackTimerRef.current !== null) {
        clearTimeout(fallbackTimerRef.current)
        fallbackTimerRef.current = null
      }
    }
  }, [isHealthy, setConnected, refetchSnapshot])

  // Heartbeats can expire without a terminal event. Reconcile while the
  // stream is quiet, after local mutations, and on return from sleep or hidden tab.
  useEffect(() => {
    const unsubscribe = onAgentsChange(scheduleRefetch)
    const timer = isHealthy
      ? setInterval(() => {
          if (isDocumentHidden()) return
          void refetchSnapshot()
        }, 30_000)
      : null
    const onVisibilityChange = () => {
      if (!isDocumentHidden()) {
        scheduleRefetch()
      }
    }
    window.addEventListener('focus', scheduleRefetch)
    document.addEventListener('visibilitychange', onVisibilityChange)
    return () => {
      unsubscribe()
      if (timer !== null) clearInterval(timer)
      window.removeEventListener('focus', scheduleRefetch)
      document.removeEventListener('visibilitychange', onVisibilityChange)
      if (refetchTimerRef.current !== null) clearTimeout(refetchTimerRef.current)
      refetchTimerRef.current = null
    }
  }, [isHealthy, refetchSnapshot, scheduleRefetch])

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
