import { useEffect } from 'react'
import { useDashboardStore } from '../stores/dashboardStore'
import { subscribeSharedSocket } from '../lib/sharedSocket'
import { reportError } from '../lib/reportError'

const POLL_MS = 5000

export function useDashboardFeed() {
  useEffect(() => {
    let pollTimer: ReturnType<typeof setTimeout> | null = null
    let controller: AbortController | null = null
    let cancelled = false
    let backoff = 0
    let wsUp = false

    const stopPolling = () => {
      if (pollTimer) {
        clearTimeout(pollTimer)
        pollTimer = null
      }
      if (controller) {
        controller.abort()
        controller = null
      }
    }

    const tick = async () => {
      if (cancelled) return
      controller = new AbortController()
      try {
        // /api/coordination/dashboard is the HTTP twin of the socket
        // snapshot (same builder on the backend), so the poll and the
        // socket fill the store from the same fields. /api/dashboard has
        // no agent count at all.
        const res = await fetch('/api/coordination/dashboard', { signal: controller.signal })
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const data = (await res.json()) as {
          agents_count?: number
          tasks_count?: number
          last_sync_at?: string
        }
        useDashboardStore.setState({
          agentsCount: data.agents_count || 0,
          tasksCount: data.tasks_count || 0,
          lastSyncAt: data.last_sync_at ?? null,
        })
        backoff = 0
      } catch (e: unknown) {
        if (e instanceof Error && e.name === 'AbortError') return
        reportError('Dashboard poll error', e)
        backoff = backoff === 0 ? 1000 : Math.min(backoff * 2, 60_000)
      }
      if (!cancelled && !document.hidden) {
        pollTimer = setTimeout(tick, backoff || POLL_MS)
      }
    }

    const startPolling = () => {
      if (pollTimer || cancelled || document.hidden) return
      tick()
    }

    // Share the single dashboard socket. This feed is mounted both at the
    // app shell and on the dashboard page; the shared manager makes both
    // mounts ride on ONE connection instead of opening a second.
    const unsubscribe = subscribeSharedSocket('/api/ws/dashboard/data', {
      onOpen: () => {
        wsUp = true
        useDashboardStore.setState({ wsConnected: true })
        stopPolling()
      },
      onMessage: (msg) => {
        const m = msg as {
          type?: string
          agents_count?: number
          tasks_count?: number
          last_sync_at?: string
        }
        if (m.type === 'snapshot') {
          useDashboardStore.setState({
            agentsCount: m.agents_count || 0,
            tasksCount: m.tasks_count || 0,
            lastSyncAt: m.last_sync_at,
          })
        }
      },
      onClose: () => {
        wsUp = false
        useDashboardStore.setState({ wsConnected: false })
        startPolling()
      },
    })

    // →2982: no polling while the tab is hidden. When the socket is up it
    // keeps the data fresh anyway; when it is down, resume the poll as soon
    // as the user comes back to the tab.
    const onVisibilityChange = () => {
      if (document.hidden) {
        stopPolling()
      } else if (!wsUp) {
        startPolling()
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
