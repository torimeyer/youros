import { useGrantsStore, type GrantRequest } from '../stores/grantsStore'
import { api } from '../lib/api'
import { useLiveFeed } from './useLiveFeed'

const FALLBACK_POLL_MS = 5000
const FALLBACK_DELAY_MS = 3000

interface GrantsFrame {
  type: 'snapshot' | 'delta' | 'ping' | string
  grants?: GrantRequest[]
}

export function useGrantsFeed() {
  useLiveFeed<{ grants?: GrantRequest[] }>({
    wsPath: '/api/ws/grants/state',
    pollMs: FALLBACK_POLL_MS,
    fallbackDelayMs: FALLBACK_DELAY_MS,
    pollOnMount: true,
    onConnectionChange: (connected) => {
      useGrantsStore.getState().setConnected(connected)
    },
    onFrame: (msg) => {
      const frame = msg as GrantsFrame
      if ((frame.type === 'snapshot' || frame.type === 'delta') && Array.isArray(frame.grants)) {
        useGrantsStore.getState().setGrants(frame.grants)
        return true
      }
      return false
    },
    fetchFallback: () => api.get<{ grants?: GrantRequest[] }>('/agents/grants?status=pending'),
    onFallbackData: (data) => {
      useGrantsStore.getState().setGrants(data.grants ?? [])
    },
  })
}
