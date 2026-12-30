import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { LiveChat } from '../lib/liveChats'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import { useOlderChats } from './useOlderChats'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('../lib/api', () => ({ api: { get } }))

const chat = (id: string, title = id) => ({ key: `claude:${id}`, id, title }) as LiveChat
const recent = [chat('today', 'Newest title')]

describe('useOlderChats', () => {
  beforeEach(() => get.mockReset())

  it('fetches once for a longer time, and the fresh copy of a chat wins', async () => {
    get.mockResolvedValue({ chats: [chat('today', 'Old title'), chat('last-week')] })
    const { result } = renderHook(() => useOlderChats(recent))
    act(() => result.current.needDays(1))
    expect(get).not.toHaveBeenCalled()
    act(() => result.current.needDays(7))
    expect(result.current.loadingOlder).toBe(true)
    await waitFor(() => expect(result.current.loadingOlder).toBe(false))
    expect(get).toHaveBeenCalledWith('/sessions/chats?days=7')
    expect(result.current.chats.map((c) => c.title)).toEqual(['Newest title', 'last-week'])
    act(() => result.current.needDays(7))
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('keeps the recent chats when it fails, and can try again', async () => {
    get.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ chats: [chat('old')] })
    const { result } = renderHook(() => useOlderChats(recent))
    act(() => result.current.needDays(30))
    await waitFor(() => expect(result.current.loadingOlder).toBe(false))
    expect(result.current.chats).toEqual(recent)
    act(() => result.current.needDays(30))
    await waitFor(() => expect(result.current.chats).toHaveLength(2))
  })

  it("forgets another computer's chats", async () => {
    get.mockResolvedValue({ chats: [chat('old')] })
    const { result } = renderHook(() => useOlderChats(recent))
    act(() => result.current.needDays(30))
    await waitFor(() => expect(result.current.chats).toHaveLength(2))
    act(() => { window.dispatchEvent(new Event('youros-session-switch')) })
    expect(result.current.chats).toEqual(recent)
  })

  it.each([
    ['Demo Mode turns on', () => enterDemoMode()],
    ['Demo Mode turns off', () => exitDemoMode()],
    ['another computer is chosen', () => { window.dispatchEvent(new Event('youros-session-switch')) }],
  ])('never shows chats from before when %s, even ones that arrive late', async (what, change) => {
    if (what.endsWith('off')) enterDemoMode()
    let answerLate: (value: unknown) => void = () => {}
    get.mockResolvedValueOnce({ chats: [chat('private')] })
      .mockImplementationOnce(() => new Promise((resolve) => { answerLate = resolve }))
      .mockResolvedValue({ chats: [chat('new place')] })
    const seen: string[][] = []
    const { result } = renderHook(() => {
      const older = useOlderChats(recent)
      seen.push(older.chats.map((c) => c.id))
      return older
    })
    act(() => result.current.needDays(7))
    await waitFor(() => expect(result.current.chats).toHaveLength(2))
    act(() => result.current.needDays(30))
    const before = seen.length
    act(change)
    await act(async () => answerLate({ chats: [chat('private and late')] }))
    await waitFor(() => expect(result.current.chats.map((c) => c.id)).toEqual(['today', 'new place']))
    expect(seen.slice(before).flat().filter((id) => id.startsWith('private'))).toEqual([])
    exitDemoMode()
  })
})
