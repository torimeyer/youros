import { useSyncExternalStore } from 'react'
import { privacyEpoch, subscribePrivacyEpoch } from '../lib/privacyEpoch'

/**
 * For something that stays on screen through a switch: keep the epoch next to
 * what was loaded and compare, so even the first render after it is clean.
 */
export function usePrivacyEpoch(): number {
  return useSyncExternalStore(subscribePrivacyEpoch, privacyEpoch)
}
