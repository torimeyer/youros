import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
  keychainDeleteSpy: vi.fn(),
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
          capMock.keychainDeleteSpy(key)
          capMock.keychainStore.delete(key)
        },
      }
    }
    return {}
  },
}))

import { clearAllRemoteClientState, clearRemoteSessionData } from './remoteSessionCleanup'
import {
  getNativeBearerToken,
  getServerOrigin,
  getSessionAbortSignal,
  getSessionEpoch,
  resetNativeAuthForTests,
  saveNativePairing,
} from './serverOrigin'
import { getRemoteCsrfToken, setRemoteCsrfToken } from './remoteCsrf'
import { _activeChannelCount, _resetSharedSockets, subscribeSharedSocket } from './sharedSocket'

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

  it('clearAllRemoteClientState bumps session epoch, closes shared sockets, wipes Keychain, and clears CSRF token', async () => {
    resetNativeAuthForTests()
    capMock.keychainStore.clear()
    capMock.keychainDeleteSpy.mockClear()
    capMock.isNativePlatform = true

    await saveNativePairing('https://mac-a.tail123.ts.net', 'tok-mac-a')
    setRemoteCsrfToken('csrf-mac-a')

    // Open a mock shared WebSocket (web mode path for synchronous open)
    capMock.isNativePlatform = false
    const closeSpy = vi.fn()
    class StubWs {
      static OPEN = 1
      static CONNECTING = 0
      readyState = 1
      onopen: (() => void) | null = null
      onclose: (() => void) | null = null
      onerror: (() => void) | null = null
      onmessage: (() => void) | null = null
      close() {
        closeSpy()
      }
    }
    vi.stubGlobal('WebSocket', StubWs)
    subscribeSharedSocket('/api/ws/notifications', {})
    expect(_activeChannelCount()).toBe(1)

    capMock.isNativePlatform = true
    const epochBefore = getSessionEpoch()
    const signalBefore = getSessionAbortSignal()
    expect(signalBefore.aborted).toBe(false)

    await clearAllRemoteClientState()

    expect(signalBefore.aborted).toBe(true)
    expect(getSessionEpoch()).toBeGreaterThan(epochBefore)
    expect(closeSpy).toHaveBeenCalledTimes(1)
    expect(_activeChannelCount()).toBe(0)
    expect(getRemoteCsrfToken()).toBeNull()
    expect(getServerOrigin()).toBeNull()
    expect(getNativeBearerToken()).toBeNull()
    expect(capMock.keychainDeleteSpy).toHaveBeenCalled()
    expect(capMock.keychainStore.size).toBe(0)

    capMock.isNativePlatform = false
    _resetSharedSockets()
    resetNativeAuthForTests()
    vi.unstubAllGlobals()
  })
})
