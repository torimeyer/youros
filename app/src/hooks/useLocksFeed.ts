import { useLocksStore, type LockSnapshot } from '../stores/locksStore'
import { api } from '../lib/api'
import { useLiveFeed } from './useLiveFeed'

const FALLBACK_POLL_MS = 10_000
const FALLBACK_DELAY_MS = 3_000

interface LocksFrame {
  type: 'snapshot' | 'delta' | 'ping' | string
  locks?: LockSnapshot[]
}

export function useLocksFeed() {
  useLiveFeed<{ locks?: LockSnapshot[] }>({
    wsPath: '/api/ws/locks/state',
    pollMs: FALLBACK_POLL_MS,
    fallbackDelayMs: FALLBACK_DELAY_MS,
    pollOnMount: true,
    onConnectionChange: (connected) => {
      useLocksStore.getState().setWsConnected(connected)
    },
    onFrame: (msg) => {
      const frame = msg as LocksFrame
      if ((frame.type === 'snapshot' || frame.type === 'delta') && Array.isArray(frame.locks)) {
        useLocksStore.getState().setLocks(frame.locks)
        return true
      }
      return false
    },
    fetchFallback: () => api.get<{ locks?: LockSnapshot[] }>('/agents/locks'),
    onFallbackData: (data) => {
      useLocksStore.getState().setLocks(data.locks ?? [])
    },
  })
}
