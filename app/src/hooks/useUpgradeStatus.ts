import { useEffect, useCallback } from 'react'
import { create } from 'zustand'
import { api } from '../lib/api'
import { isDemoMode, useDemoMode } from '../lib/demoMode'

export type UpgradeInstallMode = 'git' | 'desktop' | 'managed' | 'unknown'
export type UpgradeCheckStatus = 'success' | 'error' | 'unknown'

export interface UpgradeComponentStatus {
  current?: string
  latest?: string
  behind?: boolean
  commits_behind?: number
  mode?: UpgradeInstallMode
  release_url?: string
  download_url?: string | null
  checked_at?: string
  check_status?: UpgradeCheckStatus
  error?: string | null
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

let inFlightFetch: Promise<void> | null = null
let inFlightForce = false

interface UpgradeStatusState {
  status: UpgradeStatusResponse | null
  checking: boolean
  updating: boolean
  updateResult: string | null
  updateError: string | null
  setStatus: (status: UpgradeStatusResponse | null) => void
  setChecking: (checking: boolean) => void
  setUpdating: (updating: boolean) => void
  setUpdateResult: (result: string | null) => void
  setUpdateError: (error: string | null) => void
  clearFeedback: () => void
  reset: () => void
}

export const useUpgradeStatusStore = create<UpgradeStatusState>((set) => ({
  status: null,
  checking: false,
  updating: false,
  updateResult: null,
  updateError: null,
  setStatus: (status) => set({ status }),
  setChecking: (checking) => set({ checking }),
  setUpdating: (updating) => set({ updating }),
  setUpdateResult: (updateResult) => set({ updateResult }),
  setUpdateError: (updateError) => set({ updateError }),
  clearFeedback: () => set({ updateResult: null, updateError: null }),
  reset: () => {
    inFlightFetch = null
    inFlightForce = false
    set({ status: null, checking: false, updating: false, updateResult: null, updateError: null })
  },
}))

export async function fetchUpgradeStatus(force = false): Promise<void> {
  if (isDemoMode()) {
    useUpgradeStatusStore.getState().setChecking(false)
    useUpgradeStatusStore.getState().setStatus(null)
    return
  }

  if (inFlightFetch && (!force || inFlightForce)) {
    return inFlightFetch
  }

  const runFetch = (async () => {
    const store = useUpgradeStatusStore.getState()
    store.setChecking(true)
    try {
      const path = force ? '/upgrade/status?force=true' : '/upgrade/status'
      const req = api.get<UpgradeStatusResponse>(path)
      if (!req || typeof (req as Promise<UpgradeStatusResponse>).then !== 'function') {
        return
      }
      const res = await req
      if (!isDemoMode() && res && typeof res === 'object') {
        useUpgradeStatusStore.getState().setStatus(res)
      }
    } catch (err) {
      if (force && !isDemoMode()) {
        const prev = useUpgradeStatusStore.getState().status
        const message =
          err instanceof Error && err.message
            ? err.message
            : 'Could not reach the update service.'
        useUpgradeStatusStore.getState().setStatus({
          ...prev,
          youros: {
            ...(prev?.youros ?? {}),
            check_status: 'error',
            error: message,
          },
        })
      }
      // For background polls, fail quietly and keep the last known good status.
    } finally {
      useUpgradeStatusStore.getState().setChecking(false)
    }
  })()

  inFlightFetch = runFetch
  inFlightForce = force
  try {
    await runFetch
  } finally {
    if (inFlightFetch === runFetch) {
      inFlightFetch = null
      inFlightForce = false
    }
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
  const checking = useUpgradeStatusStore((s) => s.checking)
  const updating = useUpgradeStatusStore((s) => s.updating)
  const updateResult = useUpgradeStatusStore((s) => s.updateResult)
  const updateError = useUpgradeStatusStore((s) => s.updateError)
  const clearFeedback = useUpgradeStatusStore((s) => s.clearFeedback)

  const yourosBehind = !demoMode && Boolean(status?.youros?.behind)
  const ostkBehind = !demoMode && Boolean(status?.ostk?.behind)
  const isDesktopMode = status?.youros?.mode === 'desktop'
  const commitsBehind = Number(status?.youros?.commits_behind ?? 0)
  const hasUpdate = yourosBehind || ostkBehind
  const target: 'myos' | 'ostk' | 'both' = isDesktopMode
    ? 'ostk'
    : yourosBehind && ostkBehind
      ? 'both'
      : yourosBehind
        ? 'myos'
        : 'ostk'

  const checkNow = useCallback(async () => {
    if (isDemoMode()) return
    await fetchUpgradeStatus(true)
  }, [])

  const runUpdate = useCallback(async () => {
    const store = useUpgradeStatusStore.getState()
    if (store.updating || demoMode) return
    if (isDesktopMode && !ostkBehind) return
    if (!isDesktopMode && !hasUpdate) return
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
          res?.message ||
            (isDesktopMode
              ? 'ostk updated successfully.'
              : 'Updated successfully. Restart yourOS to apply the update.')
        )
        const prev = current.status
        if (prev) {
          if (isDesktopMode) {
            current.setStatus({
              ...prev,
              ostk: prev.ostk ? { ...prev.ostk, behind: false } : prev.ostk,
            })
          } else {
            current.setStatus({
              youros: prev.youros
                ? { ...prev.youros, behind: false, commits_behind: 0 }
                : prev.youros,
              ostk: prev.ostk ? { ...prev.ostk, behind: false } : prev.ostk,
            })
          }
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
  }, [demoMode, hasUpdate, isDesktopMode, ostkBehind, target])

  return {
    status,
    yourosBehind,
    ostkBehind,
    isDesktopMode,
    commitsBehind,
    hasUpdate,
    target,
    checking,
    updating,
    updateResult,
    updateError,
    checkNow,
    runUpdate,
    refresh: fetchUpgradeStatus,
    clearFeedback,
  }
}
