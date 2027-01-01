import { useState, useEffect, useCallback } from 'react'
import { api } from '../lib/api'
import { useDemoMode } from '../lib/demoMode'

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

export function useUpgradeStatus() {
  const demoMode = useDemoMode()
  const [status, setStatus] = useState<UpgradeStatusResponse | null>(null)
  const [updating, setUpdating] = useState(false)
  const [updateResult, setUpdateResult] = useState<string | null>(null)
  const [updateError, setUpdateError] = useState<string | null>(null)

  const fetchStatus = useCallback(async () => {
    if (demoMode) {
      setStatus(null)
      return
    }
    try {
      const req = api.get<UpgradeStatusResponse>('/upgrade/status')
      if (!req || typeof (req as Promise<UpgradeStatusResponse>).then !== 'function') {
        return
      }
      const res = await req
      if (res && typeof res === 'object') {
        setStatus(res)
      }
    } catch {
      // Fail quietly so offline or startup races never block navigation.
    }
  }, [demoMode])

  useEffect(() => {
    if (demoMode) {
      setStatus(null)
      setUpdateResult(null)
      setUpdateError(null)
      return
    }
    let active = true
    const run = async () => {
      if (!active) return
      await fetchStatus()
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
  }, [demoMode, fetchStatus])

  const yourosBehind = !demoMode && Boolean(status?.youros?.behind)
  const ostkBehind = !demoMode && Boolean(status?.ostk?.behind)
  const commitsBehind = Number(status?.youros?.commits_behind ?? 0)
  const hasUpdate = yourosBehind || ostkBehind
  const target: 'myos' | 'ostk' | 'both' =
    yourosBehind && ostkBehind ? 'both' : yourosBehind ? 'myos' : 'ostk'

  const runUpdate = useCallback(async () => {
    if (updating || demoMode || !hasUpdate) return
    setUpdating(true)
    setUpdateError(null)
    setUpdateResult(null)
    try {
      const res = await api.post<UpgradeRunResponse>('/upgrade/run', { target })
      if (res?.success === false) {
        setUpdateError(res.message || 'Update failed. Please try again.')
      } else {
        setUpdateResult(
          res?.message || 'Updated successfully. Restart yourOS to apply the update.'
        )
        setStatus((prev) =>
          prev
            ? {
                youros: prev.youros
                  ? { ...prev.youros, behind: false, commits_behind: 0 }
                  : prev.youros,
                ostk: prev.ostk ? { ...prev.ostk, behind: false } : prev.ostk,
              }
            : prev
        )
        if (typeof window !== 'undefined') {
          window.dispatchEvent(new CustomEvent(UPGRADE_EVENT))
        }
      }
    } catch (err) {
      const msg = err instanceof Error && err.message ? err.message : 'Could not run update.'
      setUpdateError(msg)
    } finally {
      setUpdating(false)
    }
  }, [updating, demoMode, hasUpdate, target])

  const clearFeedback = useCallback(() => {
    setUpdateResult(null)
    setUpdateError(null)
  }, [])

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
    refresh: fetchStatus,
    clearFeedback,
  }
}
