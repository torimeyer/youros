import { useEffect } from 'react'
import { useSessionsStore, type SessionRow, type LockRow, type EventRow } from '../stores/sessionsStore'
import { subscribeSharedSocket } from '../lib/sharedSocket'
import { api } from '../lib/api'

const FALLBACK_DELAY_MS = 3000
const FALLBACK_POLL_MS = 5000

interface SessionStateFrame {
  type: 'snapshot' | 'ping' | string
  sessions?: SessionRow[]
  locks?: LockRow[]
  events?: EventRow[]
}

export function useSessionsFeed() {
  useEffect(() => {
    let pollTimer: ReturnType<typeof setTimeout> | null = null
    let fallbackTimer: ReturnType<typeof setTimeout> | null = null
    let cancelled = false
    let wsUp = false

    const stopPolling = () => {
      if (fallbackTimer !== null) {
        clearTimeout(fallbackTimer)
        fallbackTimer = null
      }
      if (pollTimer !== null) {
        clearTimeout(pollTimer)
        pollTimer = null
      }
    }

    const tick = async () => {
      if (cancelled || wsUp || document.hidden) return
      try {
        const data = await api.get<{ sessions: SessionRow[]; locks: LockRow[]; events: EventRow[] }>(
          '/sessions/coordination',
        )
        if (!cancelled) {
          useSessionsStore
            .getState()
            .setSnapshot(data.sessions ?? [], data.locks ?? [], data.events ?? [])
        }
      } catch {
        // Network error during fallback: ignore and retry next interval.
      }
      if (!cancelled && !wsUp && !document.hidden) {
        pollTimer = setTimeout(tick, FALLBACK_POLL_MS)
      }
    }

    const scheduleFallback = () => {
      if (cancelled || wsUp || document.hidden || fallbackTimer !== null || pollTimer !== null) {
        return
      }
      fallbackTimer = setTimeout(() => {
        fallbackTimer = null
        if (cancelled || wsUp || document.hidden || pollTimer !== null) return
        void tick()
      }, FALLBACK_DELAY_MS)
    }

    const unsubscribe = subscribeSharedSocket('/api/ws/sessions/state', {
      onOpen: () => {
        wsUp = true
        useSessionsStore.getState().setConnected(true)
        stopPolling()
      },
      onMessage: (msg) => {
        const frame = msg as SessionStateFrame
        if (frame.type === 'snapshot' && Array.isArray(frame.sessions)) {
          useSessionsStore
            .getState()
            .setSnapshot(frame.sessions, frame.locks ?? [], frame.events ?? [])
        }
      },
      onClose: () => {
        wsUp = false
        useSessionsStore.getState().setConnected(false)
        scheduleFallback()
      },
    })

    scheduleFallback()

    const onVisibilityChange = () => {
      if (document.hidden) {
        stopPolling()
      } else if (!wsUp) {
        scheduleFallback()
      }
    }
    document.addEventListener('visibilitychange', onVisibilityChange)

    return () => {
      cancelled = true
      document.removeEventListener('visibilitychange', onVisibilityChange)
      stopPolling()
      unsubscribe()
    }
  }, [])
}
