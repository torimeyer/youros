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
}

export type RecentOpenInput = Omit<RecentOpenItem, 'openedAt'> & {
  openedAt?: number
}

const STORAGE_KEY = 'youros.recentOpens.v1'
const MAX_RECENT_OPENS = 8

const VALID_KINDS = new Set<RecentOpenKind>([
  'page',
  'agent',
  'template',
  'task',
  'plan',
  'file',
  'conversation',
])

function sanitizeItem(raw: unknown): RecentOpenItem | null {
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
  return subtitle
    ? { id, kind, title, to, subtitle, openedAt }
    : { id, kind, title, to, openedAt }
}

export function loadRecentOpens(): RecentOpenItem[] {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const seen = new Set<string>()
    const items: RecentOpenItem[] = []
    for (const entry of parsed) {
      const clean = sanitizeItem(entry)
      if (!clean) continue
      const key = `${clean.kind}:${clean.id}`
      if (seen.has(key)) continue
      seen.add(key)
      items.push(clean)
      if (items.length >= MAX_RECENT_OPENS) break
    }
    return items
  } catch {
    return []
  }
}

export function recordRecentOpen(item: RecentOpenInput): RecentOpenItem[] {
  const clean = sanitizeItem({
    ...item,
    openedAt: item.openedAt ?? Date.now(),
  })
  if (!clean) return loadRecentOpens()

  const existing = loadRecentOpens()
  const deduped = existing.filter(
    (entry) => !(entry.kind === clean.kind && entry.id === clean.id)
  )
  const next = [clean, ...deduped].slice(0, MAX_RECENT_OPENS)
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
  } catch {
    // Ignore storage quota or private browsing errors
  }
  return next
}

export function clearRecentOpens(): void {
  try {
    window.localStorage.removeItem(STORAGE_KEY)
  } catch {
    // Ignore storage errors
  }
}
