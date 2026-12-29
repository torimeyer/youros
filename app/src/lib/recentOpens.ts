import { demoStorageGuard, isDemoMode, subscribeDemoMode } from './demoMode'

export type RecentOpenKind =
  | 'page'
  | 'agent'
  | 'template'
  | 'task'
  | 'plan'
  | 'file'
  | 'conversation'

export interface RecentOpenItem {
  id: string
  kind: RecentOpenKind
  title: string
  to: string
  subtitle?: string
  openedAt: number
  projectKey?: string
}

export type RecentOpenInput = Omit<RecentOpenItem, 'openedAt'> & {
  openedAt?: number
}

export const RECENT_OPENS_STORAGE_KEY = 'youros.recentOpens.v1'
const STORAGE_KEY = RECENT_OPENS_STORAGE_KEY
const MAX_RECENT_OPENS = 8
const MAX_PROJECT_BUCKETS = 50
const DEFAULT_PROJECT_KEY = '__default__'

const VALID_KINDS = new Set<RecentOpenKind>([
  'page',
  'agent',
  'template',
  'task',
  'plan',
  'file',
  'conversation',
])

type RecentOpenBuckets = Record<string, RecentOpenItem[]>

// Strictly in-memory Demo Mode store. Cleared on every Demo Mode transition
// and never reads from or writes to browser localStorage.
let demoRecentBuckets: RecentOpenBuckets = {}

subscribeDemoMode(() => {
  demoRecentBuckets = {}
})

export function normalizeProjectKey(projectKey?: string | null): string {
  if (typeof projectKey !== 'string') return DEFAULT_PROJECT_KEY
  const trimmed = projectKey.trim()
  if (!trimmed) return DEFAULT_PROJECT_KEY
  const withoutTrailing = trimmed.replace(/\/+$/, '')
  return withoutTrailing || trimmed
}

function sanitizeItem(raw: unknown, fallbackProjectKey?: string): RecentOpenItem | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const id = typeof obj.id === 'string' ? obj.id.trim() : ''
  const kind = typeof obj.kind === 'string' && VALID_KINDS.has(obj.kind as RecentOpenKind)
    ? (obj.kind as RecentOpenKind)
    : null
  const title = typeof obj.title === 'string' ? obj.title.trim() : ''
  const to = typeof obj.to === 'string' ? obj.to.trim() : ''
  if (!id || !kind || !title || !to) return null
  const subtitle = typeof obj.subtitle === 'string' && obj.subtitle.trim() ? obj.subtitle.trim() : undefined
  const openedAt = typeof obj.openedAt === 'number' && Number.isFinite(obj.openedAt)
    ? obj.openedAt
    : Date.now()
  const rawProjectKey = typeof obj.projectKey === 'string' ? obj.projectKey : fallbackProjectKey
  const normalizedProjectKey = rawProjectKey ? normalizeProjectKey(rawProjectKey) : DEFAULT_PROJECT_KEY
  return {
    id,
    kind,
    title,
    to,
    openedAt,
    ...(subtitle ? { subtitle } : {}),
    ...(normalizedProjectKey !== DEFAULT_PROJECT_KEY ? { projectKey: normalizedProjectKey } : {}),
  }
}

function sanitizeBucketList(rawList: unknown, bucketKey: string): RecentOpenItem[] {
  if (!Array.isArray(rawList)) return []
  const seen = new Set<string>()
  const items: RecentOpenItem[] = []
  for (const entry of rawList) {
    const clean = sanitizeItem(entry, bucketKey)
    if (!clean) continue
    const key = `${clean.kind}:${clean.id}`
    if (seen.has(key)) continue
    seen.add(key)
    items.push(clean)
    if (items.length >= MAX_RECENT_OPENS) break
  }
  return items
}

function readAllBuckets(): RecentOpenBuckets {
  if (isDemoMode()) {
    return demoRecentBuckets
  }
  try {
    const raw = demoStorageGuard.readLocalStorage(STORAGE_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (Array.isArray(parsed)) {
      // Backwards-compatible read of legacy flat array format.
      const buckets: RecentOpenBuckets = {}
      for (const entry of parsed) {
        const clean = sanitizeItem(entry)
        if (!clean) continue
        const scope = normalizeProjectKey(clean.projectKey)
        const list = buckets[scope] ?? []
        if (list.length >= MAX_RECENT_OPENS) continue
        if (list.some((existing) => existing.kind === clean.kind && existing.id === clean.id)) {
          continue
        }
        list.push(clean)
        buckets[scope] = list
      }
      return buckets
    }
    if (!parsed || typeof parsed !== 'object') return {}
    const buckets: RecentOpenBuckets = {}
    for (const [rawKey, rawList] of Object.entries(parsed as Record<string, unknown>)) {
      const scope = normalizeProjectKey(rawKey)
      const cleaned = sanitizeBucketList(rawList, scope)
      if (cleaned.length > 0) {
        buckets[scope] = cleaned
      }
    }
    return buckets
  } catch {
    return {}
  }
}

function writeAllBuckets(buckets: RecentOpenBuckets): void {
  if (isDemoMode()) {
    demoRecentBuckets = buckets
    return
  }
  const keys = Object.keys(buckets)
  if (keys.length === 0) {
    demoStorageGuard.removeLocalStorage(STORAGE_KEY)
    return
  }
  let toSave = buckets
  if (keys.length > MAX_PROJECT_BUCKETS) {
    const sortedKeys = keys.sort((a, b) => {
      const aTime = buckets[a]?.[0]?.openedAt ?? 0
      const bTime = buckets[b]?.[0]?.openedAt ?? 0
      return bTime - aTime
    })
    toSave = {}
    for (const k of sortedKeys.slice(0, MAX_PROJECT_BUCKETS)) {
      toSave[k] = buckets[k]
    }
  }
  demoStorageGuard.writeLocalStorage(STORAGE_KEY, JSON.stringify(toSave))
}

export function loadRecentOpens(projectKey?: string | null): RecentOpenItem[] {
  const scope = normalizeProjectKey(projectKey)
  const buckets = readAllBuckets()
  return [...(buckets[scope] ?? [])]
}

export const getRecentOpens = loadRecentOpens

export function recordRecentOpen(
  item: RecentOpenInput,
  projectKey?: string | null
): RecentOpenItem[] {
  const scope = normalizeProjectKey(projectKey ?? item.projectKey)
  const clean = sanitizeItem(
    {
      ...item,
      projectKey: scope === DEFAULT_PROJECT_KEY ? undefined : scope,
      openedAt: item.openedAt ?? Date.now(),
    },
    scope
  )
  if (!clean) return loadRecentOpens(scope)

  const buckets = readAllBuckets()
  const existing = buckets[scope] ?? []
  const deduped = existing.filter(
    (entry) => !(entry.kind === clean.kind && entry.id === clean.id)
  )
  const next = [clean, ...deduped].slice(0, MAX_RECENT_OPENS)
  writeAllBuckets({
    ...buckets,
    [scope]: next,
  })
  return next
}

export function clearRecentOpens(projectKey?: string | null): void {
  if (projectKey === undefined) {
    if (isDemoMode()) {
      demoRecentBuckets = {}
      return
    }
    demoStorageGuard.removeLocalStorage(STORAGE_KEY)
    return
  }

  const scope = normalizeProjectKey(projectKey)
  const buckets = readAllBuckets()
  if (!(scope in buckets)) return
  const next = { ...buckets }
  delete next[scope]
  writeAllBuckets(next)
}
