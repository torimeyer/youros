import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import { useWordsInChats } from './useWordsInChats'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('../lib/api', () => ({ api: { get } }))

const hit = (title: string) => ({ session_id: title, title, snippet: '', date: '' })

describe('useWordsInChats', () => {
  afterEach(() => exitDemoMode())

  it.each([
    ['Demo Mode turns on', () => enterDemoMode()],
    ['another computer is chosen', () => { window.dispatchEvent(new Event('youros-session-switch')) }],
  ])('drops private results at once when %s, also a late answer', async (_what, change) => {
    let answerLate: (value: unknown) => void = () => {}
    get.mockReset()
    get.mockResolvedValueOnce({ hits: [hit('private')] })
      .mockImplementationOnce(() => new Promise((resolve) => { answerLate = resolve }))
      .mockResolvedValue({ hits: [hit('new place')] })
    const seen: string[][] = []
    const { result, rerender } = renderHook(({ q }) => {
      const hits = useWordsInChats(q)
      seen.push(hits.map((h) => h.title))
      return hits
    }, { initialProps: { q: 'kite' } })
    await waitFor(() => expect(result.current).toHaveLength(1))
    rerender({ q: 'kites' })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
    const before = seen.length
    act(change)
    await act(async () => answerLate({ hits: [hit('private and late')] }))
    await waitFor(() => expect(result.current.map((h) => h.title)).toEqual(['new place']))
    expect(seen.slice(before).flat().filter((t) => t.startsWith('private'))).toEqual([])
  })
})
