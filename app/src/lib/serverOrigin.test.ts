import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

const mockState = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
  failKeychainSetOnKey: null as string | null,
  deviceCheckToken: 'dc-token-base64-abc' as string | null,
  appStateListeners: [] as Array<(state: { isActive: boolean }) => void>,
  pushRegistrationListener: null as ((token: { value: string }) => void) | null,
}))

vi.mock('@capacitor/core', () => ({
  Capacitor: {
    isNativePlatform: () => mockState.isNativePlatform,
  },
  registerPlugin: (name: string) => {
    if (name === 'Keychain') {
      return {
        get: async ({ key }: { key: string }) => ({
          value: mockState.keychainStore.get(key) ?? null,
        }),
        set: async ({ key, value }: { key: string; value: string }) => {
          if (mockState.failKeychainSetOnKey === key) {
            throw new Error(`Keychain write failed for ${key}`)
          }
          mockState.keychainStore.set(key, value)
        },
        delete: async ({ key }: { key: string }) => {
          mockState.keychainStore.delete(key)
        },
      }
    }
    if (name === 'DeviceCheck') {
      return {
        generateToken: async () => ({ token: mockState.deviceCheckToken }),
      }
    }
    return {
      scan: async () => ({ value: null, cancelled: true }),
    }
  },
}))

vi.mock('@capacitor/app', () => ({
  App: {
    addListener: async (_event: string, cb: (state: { isActive: boolean }) => void) => {
      mockState.appStateListeners.push(cb)
      return {
        remove: async () => {
          mockState.appStateListeners = mockState.appStateListeners.filter((fn) => fn !== cb)
        },
      }
    },
  },
}))

vi.mock('@capacitor/push-notifications', () => ({
  PushNotifications: {
    checkPermissions: async () => ({ receive: 'granted' }),
    requestPermissions: async () => ({ receive: 'granted' }),
    addListener: async (event: string, cb: (arg: { value: string }) => void) => {
      if (event === 'registration') {
        mockState.pushRegistrationListener = cb
      }
      return { remove: async () => {} }
    },
    register: async () => {
      if (mockState.pushRegistrationListener) {
        mockState.pushRegistrationListener({ value: 'apns-device-hex-token' })
      }
    },
  },
}))

import {
  isNativeIos,
  validateMacOrigin,
  parsePairingPayload,
  hydrateNativeAuth,
  getServerOrigin,
  getNativeBearerToken,
  isNativeAuthHydrated,
  saveNativePairing,
  clearNativePairing,
  resolveApiUrl,
  resolveWsUrl,
  getSessionEpoch,
  getSessionAbortSignal,
  bumpSessionEpoch,
  resetNativeAuthForTests,
} from './serverOrigin'
import {
  generateDeviceCheckToken,
  onAppResume,
  registerNativeApnsPush,
  unregisterNativeApnsPush,
} from './nativeBridge'

describe('serverOrigin', () => {
  beforeEach(() => {
    mockState.isNativePlatform = false
    mockState.keychainStore.clear()
    mockState.failKeychainSetOnKey = null
    mockState.deviceCheckToken = 'dc-token-base64-abc'
    mockState.appStateListeners = []
    mockState.pushRegistrationListener = null
    resetNativeAuthForTests()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('isNativeIos', () => {
    it('returns false on standard web browser', () => {
      mockState.isNativePlatform = false
      expect(isNativeIos()).toBe(false)
    })

    it('returns true when Capacitor reports native platform', () => {
      mockState.isNativePlatform = true
      expect(isNativeIos()).toBe(true)
    })
  })

  describe('validateMacOrigin', () => {
    it('accepts valid Tailscale HTTPS URLs and flags isTailscaleHost true', () => {
      expect(validateMacOrigin('https://my-mac.tail12345.ts.net')).toEqual({
        ok: true,
        origin: 'https://my-mac.tail12345.ts.net',
        host: 'my-mac.tail12345.ts.net',
        isTailscaleHost: true,
      })
      expect(validateMacOrigin('  https://MY-MAC.tail12345.ts.net/  ')).toEqual({
        ok: true,
        origin: 'https://my-mac.tail12345.ts.net',
        host: 'my-mac.tail12345.ts.net',
        isTailscaleHost: true,
      })
    })

    it('flags non-Tailscale HTTPS domains with isTailscaleHost false', () => {
      expect(validateMacOrigin('https://youros.example.com')).toEqual({
        ok: true,
        origin: 'https://youros.example.com',
        host: 'youros.example.com',
        isTailscaleHost: false,
      })
      expect(validateMacOrigin('youros.example.com:8443')).toEqual({
        ok: true,
        origin: 'https://youros.example.com:8443',
        host: 'youros.example.com:8443',
        isTailscaleHost: false,
      })
    })

    it('prepends https:// when user enters a bare Tailscale hostname', () => {
      expect(validateMacOrigin('mac-studio.tail123.ts.net')).toEqual({
        ok: true,
        origin: 'https://mac-studio.tail123.ts.net',
        host: 'mac-studio.tail123.ts.net',
        isTailscaleHost: true,
      })
      expect(validateMacOrigin('mac-studio.tail123.ts.net:8443')).toEqual({
        ok: true,
        origin: 'https://mac-studio.tail123.ts.net:8443',
        host: 'mac-studio.tail123.ts.net:8443',
        isTailscaleHost: true,
      })
      expect(validateMacOrigin('https://mac-studio.tail123.ts.net:443')).toEqual({
        ok: true,
        origin: 'https://mac-studio.tail123.ts.net',
        host: 'mac-studio.tail123.ts.net',
        isTailscaleHost: true,
      })
    })

    it('rejects non-HTTPS schemes with a plain-English explanation', () => {
      for (const bad of [
        'http://mac.tail123.ts.net',
        'javascript:alert(1)',
        'file:///etc/passwd',
        'ws://mac.tail123.ts.net',
        'ftp://mac.tail123.ts.net',
      ]) {
        const res = validateMacOrigin(bad)
        expect(res.ok).toBe(false)
        if (!res.ok) {
          expect(res.error.toLowerCase()).toContain('https')
        }
      }
    })

    it('rejects IP literals, localhost, .local, credentials, paths, queries, hashes, and empty input', () => {
      const invalidCases = [
        '',
        '   ',
        'https://127.0.0.1',
        'https://100.64.0.1',
        '192.168.1.50',
        'https://[::1]',
        'https://[fd7a:115c:a1e0::1]',
        'https://localhost',
        'https://localhost:8000',
        'https://sub.localhost',
        'https://my-mac.local',
        'https://my-mac.local.',
        'https://user:pass@mac.tail123.ts.net',
        'https://token@mac.tail123.ts.net',
        'https://mac.tail123.ts.net/tasks',
        'https://mac.tail123.ts.net?tab=1',
        'https://mac.tail123.ts.net#section',
        'https://mac.tail123.ts.net extra',
        'singlelabel',
      ]
      for (const bad of invalidCases) {
        expect(validateMacOrigin(bad).ok, `expected "${bad}" to be rejected`).toBe(false)
      }
    })
  })

  describe('parsePairingPayload', () => {
    it('parses a valid in-app scanned QR JSON pairing payload', () => {
      const raw = JSON.stringify({
        v: 1,
        type: 'youros-pair',
        origin: 'https://studio.tail99.ts.net',
        code: '482910',
        mac: 'Studio Mac',
      })
      expect(parsePairingPayload(raw)).toEqual({
        origin: 'https://studio.tail99.ts.net',
        code: '482910',
        macName: 'Studio Mac',
        protocolVersion: 1,
      })
    })

    it('rejects external youros:// URLs and malformed or invalid payloads', () => {
      expect(
        parsePairingPayload(
          'youros://pair?origin=https%3A%2F%2Fstudio.tail99.ts.net&code=482910&mac=Studio',
        ),
      ).toBeNull()
      expect(parsePairingPayload('https://studio.tail99.ts.net?code=123456')).toBeNull()
      expect(parsePairingPayload('not json')).toBeNull()
      expect(parsePairingPayload('[]')).toBeNull()
      expect(
        parsePairingPayload(
          JSON.stringify({
            v: 2,
            type: 'youros-pair',
            origin: 'https://studio.tail99.ts.net',
            code: '482910',
          }),
        ),
      ).toBeNull()
      expect(
        parsePairingPayload(
          JSON.stringify({
            v: 1,
            type: 'other-type',
            origin: 'https://studio.tail99.ts.net',
            code: '482910',
          }),
        ),
      ).toBeNull()
      expect(
        parsePairingPayload(
          JSON.stringify({
            v: 1,
            type: 'youros-pair',
            origin: 'http://studio.tail99.ts.net',
            code: '482910',
          }),
        ),
      ).toBeNull()
      expect(
        parsePairingPayload(
          JSON.stringify({
            v: 1,
            type: 'youros-pair',
            origin: 'https://studio.tail99.ts.net/api',
            code: '482910',
          }),
        ),
      ).toBeNull()
      expect(
        parsePairingPayload(
          JSON.stringify({
            v: 1,
            type: 'youros-pair',
            origin: 'https://studio.tail99.ts.net',
            code: '12345',
          }),
        ),
      ).toBeNull()
      expect(
        parsePairingPayload(
          JSON.stringify({
            v: 1,
            type: 'youros-pair',
            origin: 'https://studio.tail99.ts.net',
            code: 'abcdef',
          }),
        ),
      ).toBeNull()
    })
  })

  describe('Keychain lifecycle, atomic session epoch, and URL resolution', () => {
    it('hydrates null state on web and keeps relative API URLs and window WS host', async () => {
      mockState.isNativePlatform = false
      const auth = await hydrateNativeAuth()
      expect(auth).toEqual({ origin: null, token: null })
      expect(isNativeAuthHydrated()).toBe(true)
      expect(getServerOrigin()).toBeNull()
      expect(getNativeBearerToken()).toBeNull()

      expect(resolveApiUrl('/api/tasks')).toBe('/api/tasks')
      expect(resolveWsUrl('/ws/chat')).toBe(`ws://${window.location.host}/ws/chat`)
      expect(resolveWsUrl('/ws/chat', 'abc 123')).toBe(
        `ws://${window.location.host}/ws/chat?ticket=abc%20123`,
      )
    })

    it('bumps session epoch and aborts previous AbortSignal on saveNativePairing and clearNativePairing', async () => {
      mockState.isNativePlatform = true

      expect(getSessionEpoch()).toBe(0)
      const signal0 = getSessionAbortSignal()
      expect(signal0.aborted).toBe(false)

      await saveNativePairing('studio-a.tail123.ts.net', 'tok_a')
      expect(signal0.aborted).toBe(true)
      expect(getSessionEpoch()).toBe(1)

      const signal1 = getSessionAbortSignal()
      expect(signal1.aborted).toBe(false)

      // Switching from Mac A to Mac B aborts Mac A's signal and advances epoch
      await saveNativePairing('studio-b.tail123.ts.net', 'tok_b')
      expect(signal1.aborted).toBe(true)
      expect(getSessionEpoch()).toBe(2)
      expect(getServerOrigin()).toBe('https://studio-b.tail123.ts.net')
      expect(getNativeBearerToken()).toBe('tok_b')

      const signal2 = getSessionAbortSignal()
      expect(signal2.aborted).toBe(false)

      // Clearing pairing aborts active signal and advances epoch again
      await clearNativePairing()
      expect(signal2.aborted).toBe(true)
      expect(getSessionEpoch()).toBe(3)
      expect(getServerOrigin()).toBeNull()
      expect(getNativeBearerToken()).toBeNull()
      expect(mockState.keychainStore.size).toBe(0)

      // Manual bumpSessionEpoch also aborts and increments
      const signal3 = getSessionAbortSignal()
      expect(bumpSessionEpoch()).toBe(4)
      expect(signal3.aborted).toBe(true)
      expect(getSessionAbortSignal().aborted).toBe(false)
    })

    it('saves, hydrates, and resolves API and WS URLs on native iOS', async () => {
      mockState.isNativePlatform = true

      await saveNativePairing('studio.tail123.ts.net', 'tok_secret_123')
      expect(getServerOrigin()).toBe('https://studio.tail123.ts.net')
      expect(getNativeBearerToken()).toBe('tok_secret_123')
      expect(isNativeAuthHydrated()).toBe(true)

      expect(resolveApiUrl('/api/tasks')).toBe('https://studio.tail123.ts.net/api/tasks')
      expect(resolveApiUrl('api/tasks')).toBe('https://studio.tail123.ts.net/api/tasks')
      expect(resolveWsUrl('/ws/chat')).toBe('wss://studio.tail123.ts.net/ws/chat')
      expect(resolveWsUrl('/ws/chat', 'ticket-xyz')).toBe(
        'wss://studio.tail123.ts.net/ws/chat?ticket=ticket-xyz',
      )
      expect(resolveWsUrl('/ws/chat?tab=1', 'ticket-xyz')).toBe(
        'wss://studio.tail123.ts.net/ws/chat?tab=1&ticket=ticket-xyz',
      )

      // Reset memory cache and re-hydrate from Keychain
      resetNativeAuthForTests()
      expect(isNativeAuthHydrated()).toBe(false)
      expect(getServerOrigin()).toBeNull()

      const rehydrated = await hydrateNativeAuth()
      expect(rehydrated).toEqual({
        origin: 'https://studio.tail123.ts.net',
        token: 'tok_secret_123',
      })
      expect(isNativeAuthHydrated()).toBe(true)
      expect(getServerOrigin()).toBe('https://studio.tail123.ts.net')
      expect(getNativeBearerToken()).toBe('tok_secret_123')
    })

    it('throws cleanly without bumping epoch if Keychain write fails', async () => {
      mockState.isNativePlatform = true
      mockState.failKeychainSetOnKey = 'youros_bearer_token'
      const epochBefore = getSessionEpoch()
      const signalBefore = getSessionAbortSignal()

      await expect(saveNativePairing('https://studio.tail123.ts.net', 'tok_fail')).rejects.toThrow(
        /Keychain write failed/,
      )
      expect(getServerOrigin()).toBeNull()
      expect(getNativeBearerToken()).toBeNull()
      expect(getSessionEpoch()).toBe(epochBefore)
      expect(signalBefore.aborted).toBe(false)
      expect(mockState.keychainStore.has('youros_server_origin')).toBe(false)
    })

    it('rejects invalid origin in saveNativePairing before touching Keychain', async () => {
      mockState.isNativePlatform = true
      await expect(saveNativePairing('http://127.0.0.1:8000', 'tok')).rejects.toThrow(/https/i)
      expect(mockState.keychainStore.size).toBe(0)
    })
  })

  describe('nativeBridge DeviceCheck, APNs relay, and app resume', () => {
    it('generates a DeviceCheck token on native iOS and includes it in push relay registration', async () => {
      mockState.isNativePlatform = true
      expect(await generateDeviceCheckToken()).toBe('dc-token-base64-abc')

      const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
        new Response(JSON.stringify({ relay_token: 'signed-relay-jwt' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      const registerWithMac = vi.fn().mockResolvedValue(undefined)

      const result = await registerNativeApnsPush({
        relayUrl: 'https://push.getyouros.com',
        environment: 'production',
        registerWithMac,
      })

      expect(result).toEqual({ ok: true })
      expect(fetchSpy).toHaveBeenCalledTimes(1)
      const [url, init] = fetchSpy.mock.calls[0]
      expect(url).toBe('https://push.getyouros.com/v1/register')
      expect(JSON.parse(String(init?.body))).toEqual({
        apns_token: 'apns-device-hex-token',
        device_token: 'dc-token-base64-abc',
        bundle_id: 'com.getyouros.companion',
        environment: 'production',
      })
      expect(registerWithMac).toHaveBeenCalledWith({
        apns_token: 'apns-device-hex-token',
        relay_token: 'signed-relay-jwt',
        environment: 'production',
      })
      expect(mockState.keychainStore.get('youros_apns_token')).toBe('apns-device-hex-token')

      const unregisterWithMac = vi.fn().mockResolvedValue(undefined)
      await unregisterNativeApnsPush(unregisterWithMac)
      expect(unregisterWithMac).toHaveBeenCalledWith('apns-device-hex-token')
      expect(mockState.keychainStore.has('youros_apns_token')).toBe(false)
    })

    it('invokes onAppResume only when appStateChange becomes active and unsubscribes cleanly', async () => {
      mockState.isNativePlatform = true
      const onResume = vi.fn()
      const unsubscribe = onAppResume(onResume)

      // Wait for async App.addListener registration
      await Promise.resolve()
      expect(mockState.appStateListeners).toHaveLength(1)

      mockState.appStateListeners[0]({ isActive: false })
      expect(onResume).not.toHaveBeenCalled()

      mockState.appStateListeners[0]({ isActive: true })
      expect(onResume).toHaveBeenCalledTimes(1)

      unsubscribe()
      await Promise.resolve()
      expect(mockState.appStateListeners).toHaveLength(0)
    })
  })
})
