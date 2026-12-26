import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { clearRemoteSessionData } from './remoteSessionCleanup'

describe('clearRemoteSessionData', () => {
  const originalCaches = globalThis.caches
  const originalServiceWorkerDescriptor = Object.getOwnPropertyDescriptor(
    navigator,
    'serviceWorker'
  )

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
  })

  afterEach(() => {
    if (originalCaches === undefined) {
      delete (globalThis as any).caches
    } else {
      Object.defineProperty(globalThis, 'caches', {
        value: originalCaches,
        configurable: true,
        writable: true,
      })
    }

    if (originalServiceWorkerDescriptor) {
      Object.defineProperty(
        navigator,
        'serviceWorker',
        originalServiceWorkerDescriptor
      )
    } else {
      delete (navigator as any).serviceWorker
    }

    vi.restoreAllMocks()
  })

  it('clears localStorage, sessionStorage, Cache Storage, and notifies the active SW controller', async () => {
    localStorage.setItem('youros_chat_messages', JSON.stringify([{ text: 'secret' }]))
    localStorage.setItem('youros_theme', 'dark')
    sessionStorage.setItem('remote_token', 'abc123')

    const deleted: string[] = []
    Object.defineProperty(globalThis, 'caches', {
      value: {
        keys: vi.fn().mockResolvedValue(['myos-shell-v3', 'legacy-cache']),
        delete: vi.fn(async (name: string) => {
          deleted.push(name)
          return true
        }),
      },
      configurable: true,
      writable: true,
    })

    const postMessage = vi.fn()
    Object.defineProperty(navigator, 'serviceWorker', {
      value: {
        controller: { postMessage },
        getRegistration: vi.fn(),
      },
      configurable: true,
    })

    await clearRemoteSessionData()

    expect(localStorage.length).toBe(0)
    expect(sessionStorage.length).toBe(0)
    expect(deleted).toEqual(['myos-shell-v3', 'legacy-cache'])
    expect(postMessage).toHaveBeenCalledWith({ type: 'CLEAR_REMOTE_SESSION' })
  })

  it('falls back to registration.active when serviceWorker.controller is null', async () => {
    const activePostMessage = vi.fn()
    Object.defineProperty(navigator, 'serviceWorker', {
      value: {
        controller: null,
        getRegistration: vi.fn().mockResolvedValue({
          active: { postMessage: activePostMessage },
        }),
      },
      configurable: true,
    })

    Object.defineProperty(globalThis, 'caches', {
      value: {
        keys: vi.fn().mockResolvedValue([]),
        delete: vi.fn(),
      },
      configurable: true,
      writable: true,
    })

    await clearRemoteSessionData()

    expect(activePostMessage).toHaveBeenCalledWith({
      type: 'CLEAR_REMOTE_SESSION',
    })
  })

  it('resolves cleanly when caches and serviceWorker are unavailable', async () => {
    localStorage.setItem('cached_key', 'value')
    sessionStorage.setItem('session_key', 'value')

    delete (globalThis as any).caches
    Object.defineProperty(navigator, 'serviceWorker', {
      value: undefined,
      configurable: true,
    })

    await expect(clearRemoteSessionData()).resolves.toBeUndefined()
    expect(localStorage.length).toBe(0)
    expect(sessionStorage.length).toBe(0)
  })
})
