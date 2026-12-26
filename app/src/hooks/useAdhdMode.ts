import { useState, useEffect, useRef, useCallback } from 'react'
import { api } from '../lib/api'

export interface AdhdConfig {
  enabled: boolean
  check_in_seconds: number
  focus_mode: boolean
}

interface CheckInData {
  running_count: number
  agents: Array<{
    name: string
    task: string
    current_step: string
  }>
  timestamp: string
}

const DEFAULTS: AdhdConfig = {
  enabled: false,
  check_in_seconds: 30,
  focus_mode: false,
}

export function useAdhdMode() {
  const [config, setConfig] = useState<AdhdConfig>(DEFAULTS)
  const [checkIn, setCheckIn] = useState<CheckInData | null>(null)
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null)

  useEffect(() => {
    api.get<AdhdConfig>('/adhd/config').then(setConfig).catch(() => {})
  }, [])

  const updateConfig = useCallback(async (patch: Partial<AdhdConfig>) => {
    try {
      const updated = await api.patch<AdhdConfig>('/adhd/config', patch)
      setConfig(updated)
    } catch {
      // keep local state
    }
  }, [])

  const fetchCheckIn = useCallback(async () => {
    try {
      const data = await api.get<CheckInData>('/adhd/check-in')
      setCheckIn(data)
    } catch {
      // silent
    }
  }, [])

  useEffect(() => {
    if (!config.enabled) {
      if (intervalRef.current) {
        clearInterval(intervalRef.current)
        intervalRef.current = null
      }
      return
    }

    fetchCheckIn()
    intervalRef.current = setInterval(fetchCheckIn, config.check_in_seconds * 1000)

    return () => {
      if (intervalRef.current) {
        clearInterval(intervalRef.current)
        intervalRef.current = null
      }
    }
  }, [config.enabled, config.check_in_seconds, fetchCheckIn])

  return {
    config,
    updateConfig,
    checkIn,
    isAdhdMode: config.enabled,
    isFocusMode: config.enabled && config.focus_mode,
  }
}
