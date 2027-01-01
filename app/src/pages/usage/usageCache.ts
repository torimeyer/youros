import type { CostData, UsageProvidersResponse, UsageScope } from './types'
import { isDemoMode } from '../../lib/demoMode'

/** Last totals per view, so the page paints before the first reply arrives. */
const PREFIX = 'myos_usage_v2_'
const OLD_PREFIXES = ['myos_cost_data_cache', 'myos_savings_data_cache']

// A long history is over 1 MB, and the browser allows about 5 MB for the whole app.
// The first page of rows is enough until the live reply replaces it.
const MAX_CACHED_ROWS = 100

function removeKeys(matches: (key: string) => boolean) {
  if (isDemoMode()) return
  try {
    const keys = Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i))
    for (const key of keys) {
      if (key && matches(key)) localStorage.removeItem(key)
    }
  } catch {
    // Storage can be turned off. The page works without it.
  }
}

export function loadCachedUsage(period: string, scope: UsageScope): CostData | null {
  if (isDemoMode()) return null
  try {
    const raw = localStorage.getItem(`${PREFIX}${period}_${scope}`)
    return raw ? (JSON.parse(raw) as CostData) : null
  } catch {
    return null
  }
}

export function saveCachedUsage(period: string, scope: UsageScope, data: CostData) {
  if (isDemoMode()) return
  try {
    // Rows arrive oldest first, so the newest are at the end.
    const trimmed: CostData = {
      ...data,
      agents: data.agents.slice(-MAX_CACHED_ROWS),
      indexing_status: undefined,
    }
    localStorage.setItem(`${PREFIX}${period}_${scope}`, JSON.stringify(trimmed))
  } catch {
    // Storage can be full or turned off. The page works without it.
  }
}

export function loadCachedPlans(): UsageProvidersResponse | null {
  if (isDemoMode()) return null
  try {
    const raw = localStorage.getItem(`${PREFIX}plans`)
    return raw ? (JSON.parse(raw) as UsageProvidersResponse) : null
  } catch {
    return null
  }
}

export function saveCachedPlans(data: UsageProvidersResponse) {
  if (isDemoMode()) return
  try {
    localStorage.setItem(`${PREFIX}plans`, JSON.stringify(data))
  } catch {
    // Storage can be full or turned off. The page works without it.
  }
}

export function clearUsageCache() {
  removeKeys((key) => key.startsWith(PREFIX))
}

/** The previous Usage page stored inflated totals under these names. */
export function removeOldUsageCaches() {
  removeKeys((key) => OLD_PREFIXES.some((prefix) => key.startsWith(prefix)))
}
