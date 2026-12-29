import { useSyncExternalStore } from 'react'
import { subscribeDemoMode } from '../lib/demoMode'

let epoch = 0
const listeners = new Set<() => void>()

function switched() {
  epoch += 1
  for (const listener of [...listeners]) listener()
}

subscribeDemoMode(switched)
if (typeof window !== 'undefined') window.addEventListener('youros-session-switch', switched)

/** Changes when Demo Mode turns on or off, and when another computer is chosen. */
export function privacyEpoch(): number {
  return epoch
}

/**
 * What was loaded in one epoch must never show in another, so keep the epoch
 * next to it and compare. That also covers an answer that arrives late, and
 * the very first render after the switch.
 */
export function usePrivacyEpoch(): number {
  return useSyncExternalStore((listener) => {
    listeners.add(listener)
    return () => listeners.delete(listener)
  }, privacyEpoch)
}
