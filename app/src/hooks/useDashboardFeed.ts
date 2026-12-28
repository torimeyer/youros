import { useDashboardStore } from '../stores/dashboardStore'
import { useLiveFeed } from './useLiveFeed'
import { apiFetch } from '../lib/remoteCsrf'

const POLL_MS = 5000

interface DashboardSnapshotPayload {
  type?: string
  agents_count?: number
  tasks_count?: number
  last_sync_at?: string
}

export function useDashboardFeed() {
  useLiveFeed<DashboardSnapshotPayload>({
    wsPath: '/api/ws/dashboard/data',
    pollMs: POLL_MS,
    exponentialBackoff: true,
    errorLabel: 'Dashboard poll error',
    onConnectionChange: (connected) => {
      useDashboardStore.setState({ wsConnected: connected })
    },
    onFrame: (msg) => {
      const m = msg as DashboardSnapshotPayload
      if (m.type === 'snapshot' || m.type === 'delta') {
        useDashboardStore.setState({
          agentsCount: m.agents_count || 0,
          tasksCount: m.tasks_count || 0,
          lastSyncAt: m.last_sync_at ?? null,
        })
        return true
      }
      return false
    },
    fetchFallback: async (signal) => {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
      const res = await doFetch('/api/coordination/dashboard', { signal })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      return (await res.json()) as DashboardSnapshotPayload
    },
    onFallbackData: (data) => {
      useDashboardStore.setState({
        agentsCount: data.agents_count || 0,
        tasksCount: data.tasks_count || 0,
        lastSyncAt: data.last_sync_at ?? null,
      })
    },
  })
}
