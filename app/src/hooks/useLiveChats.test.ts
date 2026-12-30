import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLiveChats } from './useLiveChats'
import { api, ApiError } from '../lib/api'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import type { LiveChat } from '../lib/liveChats'

const makeChat = (over: Partial<LiveChat> = {}): LiveChat => ({
  key: `${over.source ?? 'claude'}:${over.id ?? 'c1'}`,
  source: 'claude',
  id: 'c1',
  provider: 'claude',
  app: 'Claude Code',
  title: 'Fix login page',
  project: 'torios',
  last_active_at: '2026-12-28T12:00:00Z',
  age_seconds: 10,
  state: 'working',
  background: false,
  ...over,
})

describe('useLiveChats', () => {
  beforeEach(() => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  })

  it('loads chats and shares one poller across multiple mounted consumers', async () => {
    const getSpy = vi.spyOn(api, 'get').mockResolvedValue({
      chats: [makeChat()],
      unavailable: ['Antigravity'],
    } as never)

    const first = renderHook(() => useLiveChats())
    const second = renderHook(() => useLiveChats())

    await waitFor(() => expect(first.result.current.loading).toBe(false))
    expect(first.result.current.chats).toHaveLength(1)
    expect(first.result.current.unavailable).toEqual(['Antigravity'])
    expect(second.result.current.chats).toHaveLength(1)
    expect(getSpy).toHaveBeenCalledTimes(1)
    expect(getSpy).toHaveBeenCalledWith('/sessions/chats')
  })

  it('clears chats immediately on youros-session-switch', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({
      chats: [makeChat({ title: 'Private chat' })],
      unavailable: [],
    } as never)

    const { result } = renderHook(() => useLiveChats())
    await waitFor(() => expect(result.current.chats).toHaveLength(1))

    act(() => {
      window.dispatchEvent(new Event('youros-session-switch'))
    })

    expect(result.current.chats).toEqual([])
    expect(result.current.loading).toBe(true)
    expect(result.current.error).toBeNull()
  })

  it('swaps real chats for demo ones at once, and back', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({ chats: [makeChat({ title: 'Private chat' })] } as never)
    const { result } = renderHook(() => useLiveChats())
    await waitFor(() => expect(result.current.chats).toHaveLength(1))
    get.mockResolvedValue({ chats: [makeChat({ title: 'Demo chat' })] } as never)
    act(() => enterDemoMode())
    expect(result.current.chats).toEqual([])
    await waitFor(() => expect(result.current.chats.map((c) => c.title)).toEqual(['Demo chat']))
    act(() => exitDemoMode())
    expect(result.current.chats).toEqual([])
  })

  it('sets forbidden and stops polling on HTTP 403', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const getSpy = vi
      .spyOn(api, 'get')
      .mockRejectedValue(new ApiError(403, 'Forbidden', new Headers()))

    const { result } = renderHook(() => useLiveChats())
    await waitFor(() => expect(result.current.forbidden).toBe(true))
    expect(result.current.loading).toBe(false)
    expect(result.current.chats).toEqual([])
    expect(result.current.error).toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(11000)
    })
    expect(getSpy).toHaveBeenCalledTimes(1)
  })

  it('pauses polling while document is hidden and resumes on visibilitychange', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const getSpy = vi.spyOn(api, 'get').mockResolvedValue({
      chats: [makeChat()],
      unavailable: [],
    } as never)

    const { result } = renderHook(() => useLiveChats())
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(getSpy).toHaveBeenCalledTimes(1)

    // Hide the document and advance past poll interval: no new fetch should fire.
    Object.defineProperty(document, 'hidden', { configurable: true, value: true })
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(11000)
    })
    expect(getSpy).toHaveBeenCalledTimes(1)

    // Become visible again: resumes immediately.
    Object.defineProperty(document, 'hidden', { configurable: true, value: false })
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      await Promise.resolve()
    })
    await waitFor(() => expect(getSpy).toHaveBeenCalledTimes(2))
  })

  it('does not fetch when enabled is false and supports manual refresh', async () => {
    const getSpy = vi.spyOn(api, 'get').mockResolvedValue({
      chats: [makeChat()],
      unavailable: [],
    } as never)

    const disabled = renderHook(() => useLiveChats({ enabled: false }))
    expect(disabled.result.current.loading).toBe(false)
    expect(disabled.result.current.chats).toEqual([])
    expect(getSpy).not.toHaveBeenCalled()

    const active = renderHook(() => useLiveChats({ enabled: true }))
    await waitFor(() => expect(active.result.current.loading).toBe(false))
    expect(getSpy).toHaveBeenCalledTimes(1)

    await act(async () => {
      await active.result.current.refresh()
    })
    expect(getSpy).toHaveBeenCalledTimes(2)
  })
})
