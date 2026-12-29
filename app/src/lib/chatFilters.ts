import type { LiveChat } from './liveChats'

export type ChatApp = 'all' | 'youros' | LiveChat['source']
export type ChatPeriod = 'recent' | '24h' | '7d' | '30d' | 'any' | 'dates'

export interface ChatFilters {
  app: ChatApp
  period: ChatPeriod
  /** Days as the date boxes give them, such as 2026-12-01. Used with 'dates'. */
  from: string
  to: string
}

export const NO_FILTERS: ChatFilters = { app: 'all', period: 'recent', from: '', to: '' }

export const PERIODS: { id: ChatPeriod; label: string }[] = [
  { id: 'recent', label: 'Recent' },
  { id: '24h', label: 'Last 24 hours' },
  { id: '7d', label: 'Last 7 days' },
  { id: '30d', label: 'Last 30 days' },
  { id: 'any', label: 'Any time' },
  { id: 'dates', label: 'Choose dates' },
]

const DAY = 86_400_000
const EVERYTHING = 3650
const LENGTH: Partial<Record<ChatPeriod, number>> = { '24h': DAY, '7d': 7 * DAY, '30d': 30 * DAY }

/** Local midnight at the start of a picked day, moved by whole days. */
function dayStart(day: string, plus = 0): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day)
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + plus).getTime() : null
}

export function inPeriod(ms: number, filters: ChatFilters, now: number): boolean {
  const length = LENGTH[filters.period]
  if (length) return now - ms <= length
  if (filters.period !== 'dates') return true
  const from = dayStart(filters.from)
  const end = dayStart(filters.to, 1) // the last day counts in full
  return (from === null || ms >= from) && (end === null || ms < end)
}

/** How far back to ask the computer for other apps' chats. One day is always loaded. */
export function daysNeeded(filters: ChatFilters, now: number): number {
  const length = LENGTH[filters.period]
  if (length) return length / DAY
  if (filters.period === 'recent') return 1
  const from = filters.period === 'dates' ? dayStart(filters.from) : null
  if (from === null) return filters.period === 'dates' && !filters.to ? 1 : EVERYTHING
  return Math.min(EVERYTHING, Math.max(1, Math.ceil((now - from) / DAY)))
}

/** The chosen time as two moments, for the computer to filter by. */
export function periodRange(filters: ChatFilters, now: number): { since?: string; until?: string } {
  const length = LENGTH[filters.period]
  if (length) return { since: new Date(now - length).toISOString() }
  if (filters.period !== 'dates') return {}
  const from = dayStart(filters.from)
  const end = dayStart(filters.to, 1)
  return {
    ...(from === null ? {} : { since: new Date(from).toISOString() }),
    ...(end === null ? {} : { until: new Date(end).toISOString() }),
  }
}
