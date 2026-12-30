import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from '../lib/api'
import { subscribeDemoMode } from '../lib/demoMode'
import type { LiveChat } from '../lib/liveChats'

const POLL_MS = 5000

export interface LiveChatsState {
  chats: LiveChat[]
  unavailable: string[]
  loading: boolean
  forbidden: boolean
  error: string | null
}

export interface UseLiveChatsOptions {
  enabled?: boolean
}

export interface UseLiveChatsResult extends LiveChatsState {
  refresh: () => Promise<void>
}

interface LiveChatsApiResponse {
  chats?: LiveChat[]
  unavailable?: string[]
}

const INITIAL_STATE: LiveChatsState = {
  chats: [],
  unavailable: [],
  loading: true,
  forbidden: false,
  error: null,
}

type Listener = (state: LiveChatsState) => void

// Module-level shared store so multiple mounted consumers share one poller.
let storeState: LiveChatsState = { ...INITIAL_STATE }
const listeners = new Set<Listener>()
let pollTimer: ReturnType<typeof setTimeout> | undefined
let inFlight: Promise<void> | null = null
let generation = 0
let windowListenersAttached = false

function emit() {
  for (const listener of listeners) {
    listener(storeState)
  }
}

function setStoreState(next: LiveChatsState) {
  storeState = next
  emit()
}

function clearTimer() {
  if (pollTimer !== undefined) {
    clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

function scheduleNextPoll() {
  clearTimer()
  if (listeners.size === 0 || storeState.forbidden) return
  pollTimer = setTimeout(() => {
    void fetchLiveChats()
  }, POLL_MS)
}

async function fetchLiveChats(): Promise<void> {
  if (listeners.size === 0 || storeState.forbidden) return

  if (typeof document !== 'undefined' && document.hidden) {
    scheduleNextPoll()
    return
  }

  if (inFlight) return inFlight

  const currentGen = generation
  const run = (async () => {
    try {
      const data = await api.get<LiveChatsApiResponse>('/sessions/chats')
      if (currentGen !== generation || listeners.size === 0) return
      setStoreState({
        chats: Array.isArray(data?.chats) ? data.chats : [],
        unavailable: Array.isArray(data?.unavailable) ? data.unavailable : [],
        loading: false,
        forbidden: false,
        error: null,
      })
      scheduleNextPoll()
    } catch (err) {
      if (currentGen !== generation || listeners.size === 0) return
      // A phone without full control may not read chats. Hide cleanly and stop polling.
      if (err instanceof ApiError && err.status === 403) {
        clearTimer()
        setStoreState({
          chats: [],
          unavailable: [],
          loading: false,
          forbidden: true,
          error: null,
        })
        return
      }
      setStoreState({
        ...storeState,
        loading: false,
        error: 'Could not refresh your chats. Trying again in a few seconds.',
      })
      scheduleNextPoll()
    }
  })()

  inFlight = run
  try {
    await run
  } finally {
    if (inFlight === run) {
      inFlight = null
    }
  }
}

function handleSessionSwitch() {
  generation += 1
  clearTimer()
  inFlight = null
  setStoreState({ ...INITIAL_STATE })
  scheduleNextPoll()
}

/** Real chats never stay on screen in Demo Mode, or demo chats after it. */
function handleDemoSwitch() {
  handleSessionSwitch()
  void fetchLiveChats()
}

let stopListeningForDemo = () => {}

function handleVisibilityChange() {
  if (typeof document === 'undefined') return
  if (document.hidden) {
    clearTimer()
  } else if (listeners.size > 0 && !storeState.forbidden) {
    clearTimer()
    void fetchLiveChats()
  }
}

function attachGlobalListeners() {
  if (windowListenersAttached || typeof window === 'undefined') return
  window.addEventListener('youros-session-switch', handleSessionSwitch)
  stopListeningForDemo = subscribeDemoMode(handleDemoSwitch)
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', handleVisibilityChange)
  }
  windowListenersAttached = true
}

function detachGlobalListeners() {
  if (!windowListenersAttached || typeof window === 'undefined') return
  window.removeEventListener('youros-session-switch', handleSessionSwitch)
  stopListeningForDemo()
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', handleVisibilityChange)
  }
  windowListenersAttached = false
}

function resetStoreWhenIdle() {
  generation += 1
  clearTimer()
  inFlight = null
  detachGlobalListeners()
  storeState = { ...INITIAL_STATE }
}

const DISABLED_STATE: LiveChatsState = {
  chats: [],
  unavailable: [],
  loading: false,
  forbidden: false,
  error: null,
}

/**
 * Shared live-chats hook backed by a single poller across all mounted consumers.
 * Clears immediately on `youros-session-switch`, hides on HTTP 403, and pauses
 * polling while the document is hidden.
 */
export function useLiveChats(options: UseLiveChatsOptions = {}): UseLiveChatsResult {
  const enabled = options.enabled ?? true
  const [state, setState] = useState<LiveChatsState>(() =>
    enabled ? storeState : DISABLED_STATE,
  )

  useEffect(() => {
    if (!enabled) {
      setState(DISABLED_STATE)
      return
    }

    const wasEmpty = listeners.size === 0
    listeners.add(setState)
    setState(storeState)
    attachGlobalListeners()

    if (wasEmpty) {
      void fetchLiveChats()
    }

    return () => {
      listeners.delete(setState)
      if (listeners.size === 0) {
        resetStoreWhenIdle()
      }
    }
  }, [enabled])

  const refresh = useCallback(async () => {
    if (!enabled) return
    clearTimer()
    await fetchLiveChats()
  }, [enabled])

  return {
    ...state,
    refresh,
  }
}
