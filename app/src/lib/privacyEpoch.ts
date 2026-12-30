import { subscribeDemoMode } from './demoMode'

let epoch = 0
const listeners = new Set<() => void>()

function switched() {
  epoch += 1
  for (const listener of [...listeners]) listener()
}

subscribeDemoMode(switched)
if (typeof window !== 'undefined') window.addEventListener('youros-session-switch', switched)

/**
 * Changes when Demo Mode turns on or off, and when another computer is chosen.
 * What was loaded in one epoch must never show in another:
 * - lib/api drops an answer that arrives after a switch,
 * - Layout starts the open page again.
 */
export function privacyEpoch(): number {
  return epoch
}

export function subscribePrivacyEpoch(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
