import { useEffect, useCallback } from 'react'
import { create } from 'zustand'
import { api } from '../lib/api'
import { isDemoMode, useDemoMode } from '../lib/demoMode'

export interface UpgradeComponentStatus {
  current?: string
  latest?: string
  behind?: boolean
  commits_behind?: number
}

export interface UpgradeStatusResponse {
  youros?: UpgradeComponentStatus
  ostk?: UpgradeComponentStatus
}

export interface UpgradeRunResponse {
  success?: boolean
  message?: string
}

const POLL_INTERVAL_MS = 15 * 60 * 1000
const UPGRADE_EVENT = 'youros:upgrade-status-updated'

interface UpgradeStatusState {
  status: UpgradeStatusResponse | null
  updating: boolean
  updateResult: string | null
  updateError: string | null
  setStatus: (status: UpgradeStatusResponse | null) => void
  setUpdating: (updating: boolean) => void
  setUpdateResult: (result: string | null) => void
  setUpdateError: (error: string | null) => void
  clearFeedback: () => void
  reset: () => void
}

export const useUpgradeStatusStore = create<UpgradeStatusState>((set) => ({
  status: null,
  updating: false,
  updateResult: null,
  updateError: null,
  setStatus: (status) => set({ status }),
  setUpdating: (updating) => set({ updating }),
  setUpdateResult: (updateResult) => set({ updateResult }),
  setUpdateError: (updateError) => set({ updateError }),
  clearFeedback: () => set({ updateResult: null, updateError: null }),
  reset: () => set({ status: null, updating: false, updateResult: null, updateError: null }),
}))

export async function fetchUpgradeStatus(): Promise<void> {
  if (isDemoMode()) {
    useUpgradeStatusStore.getState().setStatus(null)
    return
  }
  try {
    const req = api.get<UpgradeStatusResponse>('/upgrade/status')
    if (!req || typeof (req as Promise<UpgradeStatusResponse>).then !== 'function') {
      return
    }
    const res = await req
    if (!isDemoMode() && res && typeof res === 'object') {
      useUpgradeStatusStore.getState().setStatus(res)
    }
  } catch {
    // Fail quietly so offline or startup races never block navigation.
  }
}

/**
 * Mounted once at the app root (AppFeeds) so TopBar and Sidebar share a single
 * /upgrade/status poll instead of issuing duplicate requests on every page mount.
 */
export function useUpgradeStatusFeed(): void {
  const demoMode = useDemoMode()

  useEffect(() => {
    if (demoMode) {
      useUpgradeStatusStore.getState().reset()
      return
    }
    let active = true
    const run = async () => {
      if (!active) return
      await fetchUpgradeStatus()
    }
    void run()

    const interval = setInterval(() => {
      if (typeof document === 'undefined' || !document.hidden) {
        void run()
      }
    }, POLL_INTERVAL_MS)

    const onUpdated = () => {
      void run()
    }
    if (typeof window !== 'undefined') {
      window.addEventListener(UPGRADE_EVENT, onUpdated)
    }

    return () => {
      active = false
      clearInterval(interval)
      if (typeof window !== 'undefined') {
        window.removeEventListener(UPGRADE_EVENT, onUpdated)
      }
    }
  }, [demoMode])
}

export function useUpgradeStatus() {
  const demoMode = useDemoMode()
  const status = useUpgradeStatusStore((s) => s.status)
  const updating = useUpgradeStatusStore((s) => s.updating)
  const updateResult = useUpgradeStatusStore((s) => s.updateResult)
  const updateError = useUpgradeStatusStore((s) => s.updateError)
  const clearFeedback = useUpgradeStatusStore((s) => s.clearFeedback)

  const yourosBehind = !demoMode && Boolean(status?.youros?.behind)
  const ostkBehind = !demoMode && Boolean(status?.ostk?.behind)
  const commitsBehind = Number(status?.youros?.commits_behind ?? 0)
  const hasUpdate = yourosBehind || ostkBehind
  const target: 'myos' | 'ostk' | 'both' =
    yourosBehind && ostkBehind ? 'both' : yourosBehind ? 'myos' : 'ostk'

  const runUpdate = useCallback(async () => {
    const store = useUpgradeStatusStore.getState()
    if (store.updating || demoMode || !hasUpdate) return
    store.setUpdating(true)
    store.setUpdateError(null)
    store.setUpdateResult(null)
    try {
      const res = await api.post<UpgradeRunResponse>('/upgrade/run', { target })
      if (res?.success === false) {
        useUpgradeStatusStore.getState().setUpdateError(
          res.message || 'Update failed. Please try again.'
        )
      } else {
        const current = useUpgradeStatusStore.getState()
        current.setUpdateResult(
          res?.message || 'Updated successfully. Restart yourOS to apply the update.'
        )
        const prev = current.status
        if (prev) {
          current.setStatus({
            youros: prev.youros
              ? { ...prev.youros, behind: false, commits_behind: 0 }
              : prev.youros,
            ostk: prev.ostk ? { ...prev.ostk, behind: false } : prev.ostk,
          })
        }
        if (typeof window !== 'undefined') {
          window.dispatchEvent(new CustomEvent(UPGRADE_EVENT))
        }
      }
    } catch (err) {
      const msg = err instanceof Error && err.message ? err.message : 'Could not run update.'
      useUpgradeStatusStore.getState().setUpdateError(msg)
    } finally {
      useUpgradeStatusStore.getState().setUpdating(false)
    }
  }, [demoMode, hasUpdate, target])

  return {
    status,
    yourosBehind,
    ostkBehind,
    commitsBehind,
    hasUpdate,
    target,
    updating,
    updateResult,
    updateError,
    runUpdate,
    refresh: fetchUpgradeStatus,
    clearFeedback,
  }
}
