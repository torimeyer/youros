import { useEffect } from 'react'
import { useGrantsStore, type GrantRequest } from '../stores/grantsStore'
import { subscribeSharedSocket } from '../lib/sharedSocket'
import { api } from '../lib/api'

const FALLBACK_POLL_MS = 5000
const FALLBACK_DELAY_MS = 3000

interface GrantsFrame {
  type: 'snapshot' | 'delta' | 'ping' | string
  grants?: GrantRequest[]
}

export function useGrantsFeed() {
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
        const data = await api.get<{ grants?: GrantRequest[] }>('/agents/grants?status=pending')
        if (!cancelled) {
          useGrantsStore.getState().setGrants(data.grants ?? [])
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

    const unsubscribe = subscribeSharedSocket('/api/ws/grants/state', {
      onOpen: () => {
        wsUp = true
        useGrantsStore.getState().setConnected(true)
        stopPolling()
      },
      onMessage: (msg) => {
        const frame = msg as GrantsFrame
        if ((frame.type === 'snapshot' || frame.type === 'delta') && Array.isArray(frame.grants)) {
          useGrantsStore.getState().setGrants(frame.grants)
        }
      },
      onClose: () => {
        wsUp = false
        useGrantsStore.getState().setConnected(false)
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
