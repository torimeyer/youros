import { useSyncExternalStore } from 'react'
import { resetDemoFixtures } from './demoFixtures'

type DemoModeListener = (active: boolean) => void

// Strictly in-memory Demo Mode state. Never reads or writes localStorage or sessionStorage.
let demoModeActive = false
const listeners = new Set<DemoModeListener>()

function notify(): void {
  for (const listener of listeners) {
    listener(demoModeActive)
  }
}

export function isDemoMode(): boolean {
  return demoModeActive
}

export function resetDemoState(): void {
  resetDemoFixtures()
}

export function enterDemoMode(): void {
  resetDemoState()
  if (demoModeActive) return
  demoModeActive = true
  notify()
}

export function exitDemoMode(): void {
  resetDemoState()
  if (!demoModeActive) return
  demoModeActive = false
  notify()
}

export function subscribeDemoMode(listener: DemoModeListener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function useDemoMode(): boolean {
  return useSyncExternalStore(
    (onStoreChange) => subscribeDemoMode(() => onStoreChange()),
    isDemoMode,
    () => false,
  )
}

export const demoStorageGuard = {
  isBlocked: (): boolean => demoModeActive,
  readLocalStorage: (key: string): string | null => {
    if (demoModeActive || typeof window === 'undefined') return null
    try {
      return window.localStorage.getItem(key)
    } catch {
      return null
    }
  },
  writeLocalStorage: (key: string, value: string): boolean => {
    if (demoModeActive || typeof window === 'undefined') return false
    try {
      window.localStorage.setItem(key, value)
      return true
    } catch {
      return false
    }
  },
  removeLocalStorage: (key: string): boolean => {
    if (demoModeActive || typeof window === 'undefined') return false
    try {
      window.localStorage.removeItem(key)
      return true
    } catch {
      return false
    }
  },
}
