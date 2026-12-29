import { describe, expect, it } from 'vitest'
import { NO_FILTERS, daysNeeded, inPeriod, type ChatFilters } from './chatFilters'

const at = (month: number, day: number, hour = 12) => new Date(2026, month - 1, day, hour).getTime()
const NOW = at(12, 29)
const f = (over: Partial<ChatFilters>): ChatFilters => ({ ...NO_FILTERS, ...over })

describe('filtering chats by time', () => {
  it.each([
    ['24h', at(12, 28, 13), at(12, 28, 11)],
    ['7d', at(12, 23), at(12, 21)],
    ['30d', at(12, 1), at(11, 28)],
  ] as const)('%s keeps what is inside and leaves out what is not', (period, inside, outside) => {
    expect(inPeriod(inside, f({ period }), NOW)).toBe(true)
    expect(inPeriod(outside, f({ period }), NOW)).toBe(false)
  })

  it('counts both picked days in full', () => {
    const dates = f({ period: 'dates', from: '2026-12-10', to: '2026-12-12' })
    expect(inPeriod(at(12, 10, 0), dates, NOW)).toBe(true)
    expect(inPeriod(at(12, 12, 23), dates, NOW)).toBe(true)
    expect(inPeriod(at(12, 9, 23), dates, NOW)).toBe(false)
    expect(inPeriod(at(12, 13, 0), dates, NOW)).toBe(false)
  })

  it('works with only one date picked', () => {
    expect(inPeriod(at(1, 1), f({ period: 'dates', to: '2026-12-12' }), NOW)).toBe(true)
    expect(inPeriod(at(12, 28), f({ period: 'dates', from: '2026-12-12' }), NOW)).toBe(true)
  })

  it('asks for just enough older chats', () => {
    expect(daysNeeded(f({}), NOW)).toBe(1)
    expect(daysNeeded(f({ period: '7d' }), NOW)).toBe(7)
    expect(daysNeeded(f({ period: 'dates' }), NOW)).toBe(1)
    expect(daysNeeded(f({ period: 'dates', from: '2026-12-27' }), NOW)).toBe(3)
    expect(daysNeeded(f({ period: 'dates', to: '2026-12-27' }), NOW)).toBe(3650)
    expect(daysNeeded(f({ period: 'any' }), NOW)).toBe(3650)
  })
})
