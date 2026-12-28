import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
}))

vi.mock('@capacitor/core', () => ({
  Capacitor: {
    isNativePlatform: () => capMock.isNativePlatform,
  },
  registerPlugin: (name: string) => {
    if (name === 'Keychain') {
      return {
        get: async ({ key }: { key: string }) => ({
          value: capMock.keychainStore.get(key) ?? null,
        }),
        set: async ({ key, value }: { key: string; value: string }) => {
          capMock.keychainStore.set(key, value)
        },
        delete: async ({ key }: { key: string }) => {
          capMock.keychainStore.delete(key)
        },
      }
    }
    return {}
  },
}))

vi.mock('../lib/api', () => ({
  api: {
    post: vi.fn(),
    delete: vi.fn(),
  },
}))

import { render, screen, waitFor } from '@testing-library/react'
import SharePopover from './SharePopover'
import { api } from '../lib/api'
import { resetNativeAuthForTests, saveNativePairing } from '../lib/serverOrigin'

describe('SharePopover', () => {
  const writeTextMock = vi.fn().mockResolvedValue(undefined)

  beforeEach(() => {
    resetNativeAuthForTests()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
    writeTextMock.mockClear()
    vi.mocked(api.post).mockReset()
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
      writable: true,
    })
  })

  afterEach(() => {
    resetNativeAuthForTests()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
    vi.restoreAllMocks()
  })

  it('resolves relative share URL against getServerOrigin on native iOS instead of capacitor://localhost', async () => {
    capMock.isNativePlatform = true
    await saveNativePairing('https://mac-a.tail123.ts.net', 'tok-share-1')

    vi.mocked(api.post).mockResolvedValueOnce({
      token: 'abc123',
      url: '/share/abc123',
      share: { expires_in_days: 7, expires_at: '2026-12-31T00:00:00Z' },
    })

    render(
      <SharePopover
        shareType="task_list"
        contentIds={['t1']}
        title="Sprint tasks"
        onClose={vi.fn()}
      />,
    )

    expect(await screen.findByText('https://mac-a.tail123.ts.net/share/abc123')).toBeInTheDocument()
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith('https://mac-a.tail123.ts.net/share/abc123')
    })
  })
})
