import { useNotificationsStore, type Notification } from '../stores/notificationsStore'
import { useLiveFeed } from './useLiveFeed'
import { apiFetch } from '../lib/remoteCsrf'

const POLL_MS = 5000

interface NotificationsFrame {
  type?: string
  notifications?: Notification[]
}

function applyNotifications(list: Notification[]) {
  const store = useNotificationsStore.getState()
  store.setNotifications(list)
  store.setSnapshotReceived(true)
}

export function useNotificationsFeed() {
  useLiveFeed<unknown>({
    wsPath: '/api/ws/notifications',
    pollMs: POLL_MS,
    exponentialBackoff: true,
    errorLabel: 'Notifications poll error',
    onConnectionChange: (connected) => {
      useNotificationsStore.getState().setWsConnected(connected)
    },
    onFrame: (msg) => {
      const m = msg as NotificationsFrame
      if (m.type === 'snapshot' || m.type === 'delta') {
        applyNotifications(Array.isArray(m.notifications) ? m.notifications : [])
        return true
      }
      return false
    },
    fetchFallback: async (signal) => {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
      const res = await doFetch('/api/notifications', { signal })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      return (await res.json()) as unknown
    },
    onFallbackData: (data) => {
      applyNotifications(Array.isArray(data) ? (data as Notification[]) : [])
    },
  })
}
