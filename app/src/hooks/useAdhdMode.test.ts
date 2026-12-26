import { act, renderHook } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { api } from '../lib/api'
import { useAdhdMode } from './useAdhdMode'

vi.mock('../lib/api', () => ({ api: { get: vi.fn() } }))

it('keeps agent check-ins after five minutes away without requesting a welcome popup', async () => {
  vi.useFakeTimers()
  const visibility = vi.spyOn(document, 'visibilityState', 'get')
  const checkIn = { running_count: 4, agents: [], timestamp: new Date().toISOString() }
  vi.mocked(api.get).mockImplementation(async path =>
    path === '/adhd/config' ? { enabled: true, check_in_seconds: 30, focus_mode: true } : checkIn)
  const { result, unmount } = renderHook(useAdhdMode)
  try {
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(result.current.isFocusMode).toBe(true)
    visibility.mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await act(async () => { await vi.advanceTimersByTimeAsync(301_000) })
    visibility.mockReturnValue('visible')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(api.get).not.toHaveBeenCalledWith('/adhd/context-rebuild')
    expect(result.current.checkIn).toEqual(checkIn)
    expect(vi.mocked(api.get).mock.calls.filter(([path]) => path === '/adhd/check-in').length).toBeGreaterThan(1)
  } finally {
    unmount()
    visibility.mockRestore()
    vi.useRealTimers()
  }
})
