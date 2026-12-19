import { useEffect } from 'react'
import { useLocksStore, type LockSnapshot } from '../stores/locksStore'
import { subscribeSharedSocket } from '../lib/sharedSocket'
import { api } from '../lib/api'

const FALLBACK_POLL_MS = 10_000
const FALLBACK_DELAY_MS = 3_000

interface LocksFrame {
  type: 'snapshot' | 'delta' | 'ping' | string
  locks?: LockSnapshot[]
}

export function useLocksFeed() {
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
        const data = await api.get<{ locks?: LockSnapshot[] }>('/agents/locks')
        if (!cancelled) {
          useLocksStore.getState().setLocks(data.locks ?? [])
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

    const unsubscribe = subscribeSharedSocket('/api/ws/locks/state', {
      onOpen: () => {
        wsUp = true
        useLocksStore.getState().setWsConnected(true)
        stopPolling()
      },
      onMessage: (msg) => {
        const frame = msg as LocksFrame
        if (
          (frame.type === 'snapshot' || frame.type === 'delta') &&
          Array.isArray(frame.locks)
        ) {
          useLocksStore.getState().setLocks(frame.locks)
        }
      },
      onClose: () => {
        wsUp = false
        useLocksStore.getState().setWsConnected(false)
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
