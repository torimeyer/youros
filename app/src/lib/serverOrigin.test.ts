import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

const mockState = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
  failKeychainGetOnKey: null as string | null,
  failKeychainSetOnKey: null as string | null,
  failKeychainDeleteOnKey: null as string | null,
  deviceCheckToken: 'dc-token-base64-abc' as string | null,
  deviceCheckEnvironment: 'production' as 'sandbox' | 'production',
  qrScanHandler: null as (() => Promise<{ value: string | null; cancelled?: boolean }>) | null,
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
        get: async ({ key }: { key: string }) => {
          if (mockState.failKeychainGetOnKey === key || mockState.failKeychainGetOnKey === '*') {
            throw new Error(`Keychain read failed for ${key}`)
          }
          return {
            value: mockState.keychainStore.get(key) ?? null,
          }
        },
        set: async ({ key, value }: { key: string; value: string }) => {
          if (mockState.failKeychainSetOnKey === key || mockState.failKeychainSetOnKey === '*') {
            throw new Error(`Keychain write failed for ${key}`)
          }
          mockState.keychainStore.set(key, value)
        },
        delete: async ({ key }: { key: string }) => {
          if (mockState.failKeychainDeleteOnKey === key || mockState.failKeychainDeleteOnKey === '*') {
            throw new Error(`Keychain delete failed for ${key}`)
          }
          mockState.keychainStore.delete(key)
        },
      }
    }
    if (name === 'DeviceCheck') {
      return {
        generateToken: async () => ({ token: mockState.deviceCheckToken }),
        getEnvironment: async () => ({ environment: mockState.deviceCheckEnvironment }),
      }
    }
    return {
      scan: async () => {
        if (mockState.qrScanHandler) {
          return mockState.qrScanHandler()
        }
        return { value: null, cancelled: true }
      },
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
  KEYCHAIN_PAIRING_KEY,
  isNativeIos,
  validateMacOrigin,
  parsePairingPayload,
  hydrateNativeAuth,
  getServerOrigin,
  getNativeBearerToken,
  getNativeKeychainError,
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
  APNS_OPT_OUT_KEYCHAIN_KEY,
  APNS_TOKEN_KEYCHAIN_KEY,
  generateDeviceCheckToken,
  getNativeApnsEnvironment,
  isNativePushOptedOut,
  onAppResume,
  registerNativeApnsPush,
  scanQrCode,
  setNativePushOptedOut,
  unregisterNativeApnsPush,
} from './nativeBridge'

describe('serverOrigin', () => {
  beforeEach(() => {
    mockState.isNativePlatform = false
    mockState.keychainStore.clear()
    mockState.failKeychainGetOnKey = null
    mockState.failKeychainSetOnKey = null
    mockState.failKeychainDeleteOnKey = null
    mockState.deviceCheckToken = 'dc-token-base64-abc'
    mockState.deviceCheckEnvironment = 'production'
    mockState.qrScanHandler = null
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

    it('stores pairing atomically under youros_native_pairing_v1 and migrates legacy keys cleanly', async () => {
      mockState.isNativePlatform = true

      await saveNativePairing('studio.tail123.ts.net', 'tok_atomic_1')
      expect(mockState.keychainStore.has(KEYCHAIN_PAIRING_KEY)).toBe(true)
      expect(JSON.parse(mockState.keychainStore.get(KEYCHAIN_PAIRING_KEY)!)).toEqual({
        origin: 'https://studio.tail123.ts.net',
        token: 'tok_atomic_1',
      })
      expect(mockState.keychainStore.has('youros_server_origin')).toBe(false)
      expect(mockState.keychainStore.has('youros_bearer_token')).toBe(false)
      expect(mockState.keychainStore.has('youros_session_token')).toBe(false)

      // Legacy migration from youros_server_origin + youros_session_token
      mockState.keychainStore.clear()
      resetNativeAuthForTests()
      mockState.keychainStore.set('youros_server_origin', 'https://legacy-mac.tail123.ts.net')
      mockState.keychainStore.set('youros_session_token', 'tok_legacy_session')

      const migrated = await hydrateNativeAuth()
      expect(migrated).toEqual({
        origin: 'https://legacy-mac.tail123.ts.net',
        token: 'tok_legacy_session',
      })
      expect(getNativeKeychainError()).toBeNull()
      expect(JSON.parse(mockState.keychainStore.get(KEYCHAIN_PAIRING_KEY)!)).toEqual({
        origin: 'https://legacy-mac.tail123.ts.net',
        token: 'tok_legacy_session',
      })
      expect(mockState.keychainStore.has('youros_server_origin')).toBe(false)
      expect(mockState.keychainStore.has('youros_session_token')).toBe(false)
    })

    it('catches Keychain read errors in hydrateNativeAuth without throwing and reports keychainError', async () => {
      mockState.isNativePlatform = true
      mockState.failKeychainGetOnKey = KEYCHAIN_PAIRING_KEY

      const result = await hydrateNativeAuth()
      expect(result).toEqual({
        origin: null,
        token: null,
        keychainError: `Keychain read failed for ${KEYCHAIN_PAIRING_KEY}`,
      })
      expect(isNativeAuthHydrated()).toBe(true)
      expect(getServerOrigin()).toBeNull()
      expect(getNativeBearerToken()).toBeNull()
      expect(getNativeKeychainError()).toBe(`Keychain read failed for ${KEYCHAIN_PAIRING_KEY}`)
    })

    it('propagates Keychain delete errors in clearNativePairing while still clearing memory and bumping epoch', async () => {
      mockState.isNativePlatform = true
      await saveNativePairing('studio.tail123.ts.net', 'tok_clear_fail')
      const epochBefore = getSessionEpoch()
      const signalBefore = getSessionAbortSignal()
      mockState.failKeychainDeleteOnKey = KEYCHAIN_PAIRING_KEY

      await expect(clearNativePairing()).rejects.toThrow(/Keychain delete failed/)
      expect(getServerOrigin()).toBeNull()
      expect(getNativeBearerToken()).toBeNull()
      expect(getSessionEpoch()).toBe(epochBefore + 1)
      expect(signalBefore.aborted).toBe(true)
      expect(getNativeKeychainError()).toContain('Keychain delete failed')
    })

    it('throws cleanly without bumping epoch if Keychain write fails', async () => {
      mockState.isNativePlatform = true
      mockState.failKeychainSetOnKey = KEYCHAIN_PAIRING_KEY
      const epochBefore = getSessionEpoch()
      const signalBefore = getSessionAbortSignal()

      await expect(saveNativePairing('https://studio.tail123.ts.net', 'tok_fail')).rejects.toThrow(
        /Keychain write failed/,
      )
      expect(getServerOrigin()).toBeNull()
      expect(getNativeBearerToken()).toBeNull()
      expect(getSessionEpoch()).toBe(epochBefore)
      expect(signalBefore.aborted).toBe(false)
      expect(mockState.keychainStore.has(KEYCHAIN_PAIRING_KEY)).toBe(false)
    })

    it('rejects invalid origin in saveNativePairing before touching Keychain', async () => {
      mockState.isNativePlatform = true
      await expect(saveNativePairing('http://127.0.0.1:8000', 'tok')).rejects.toThrow(/https/i)
      expect(mockState.keychainStore.size).toBe(0)
    })
  })

  describe('nativeBridge DeviceCheck, APNs relay, QR camera errors, and app resume', () => {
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
      expect(mockState.keychainStore.get(APNS_TOKEN_KEYCHAIN_KEY)).toBe('apns-device-hex-token')

      const unregisterWithMac = vi.fn().mockResolvedValue(undefined)
      const unregRes = await unregisterNativeApnsPush(unregisterWithMac)
      expect(unregRes).toEqual({ ok: true, remoteUnregistered: true })
      expect(unregisterWithMac).toHaveBeenCalledWith('apns-device-hex-token')
      expect(mockState.keychainStore.has(APNS_TOKEN_KEYCHAIN_KEY)).toBe(false)
    })

    it('auto-detects APNs environment via DeviceCheck.getEnvironment and falls back to production on web', async () => {
      mockState.isNativePlatform = false
      expect(await getNativeApnsEnvironment()).toBe('production')

      mockState.isNativePlatform = true
      mockState.deviceCheckEnvironment = 'sandbox'
      expect(await getNativeApnsEnvironment()).toBe('sandbox')

      const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
        new Response(JSON.stringify({ relay_token: 'sandbox-relay-jwt' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      const registerWithMac = vi.fn().mockResolvedValue(undefined)

      const result = await registerNativeApnsPush({
        relayUrl: 'https://push.getyouros.com',
        registerWithMac,
      })
      expect(result).toEqual({ ok: true })
      expect(JSON.parse(String(fetchSpy.mock.calls[0][1]?.body)).environment).toBe('sandbox')
      expect(registerWithMac).toHaveBeenCalledWith(
        expect.objectContaining({ environment: 'sandbox' }),
      )
    })

    it('does not persist apns token in Keychain if registerWithMac throws or returns failure', async () => {
      mockState.isNativePlatform = true

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
        new Response(JSON.stringify({ relay_token: 'jwt-1' }), { status: 200 }),
      )
      const failThrow = await registerNativeApnsPush({
        registerWithMac: async () => {
          throw new Error('Mac unreachable')
        },
      })
      expect(failThrow).toEqual({ ok: false, reason: 'Mac unreachable' })
      expect(mockState.keychainStore.has(APNS_TOKEN_KEYCHAIN_KEY)).toBe(false)

      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
        new Response(JSON.stringify({ relay_token: 'jwt-2' }), { status: 200 }),
      )
      const failObj = await registerNativeApnsPush({
        registerWithMac: async () => ({ ok: false, reason: 'mac_rejected' }),
      })
      expect(failObj).toEqual({ ok: false, reason: 'mac_rejected' })
      expect(mockState.keychainStore.has(APNS_TOKEN_KEYCHAIN_KEY)).toBe(false)
    })

    it('keeps local apns token when unregisterWithMac fails or times out unless forceClearLocal is true', async () => {
      mockState.isNativePlatform = true
      mockState.keychainStore.set(APNS_TOKEN_KEYCHAIN_KEY, 'tok-keep-me')

      // Failure without forceClearLocal keeps the Keychain token
      const failed = await unregisterNativeApnsPush(async () => {
        throw new Error('Network down')
      })
      expect(failed).toEqual({ ok: false, remoteUnregistered: false })
      expect(mockState.keychainStore.get(APNS_TOKEN_KEYCHAIN_KEY)).toBe('tok-keep-me')

      // Timeout without forceClearLocal keeps the Keychain token
      const timedOut = await unregisterNativeApnsPush(
        () => new Promise<void>(() => {}),
        { timeoutMs: 25 },
      )
      expect(timedOut).toEqual({ ok: false, remoteUnregistered: false })
      expect(mockState.keychainStore.get(APNS_TOKEN_KEYCHAIN_KEY)).toBe('tok-keep-me')

      // forceClearLocal: true deletes local token even when remote times out
      const forced = await unregisterNativeApnsPush(
        () => new Promise<void>(() => {}),
        { timeoutMs: 25, forceClearLocal: true },
      )
      expect(forced).toEqual({ ok: true, remoteUnregistered: false })
      expect(mockState.keychainStore.has(APNS_TOKEN_KEYCHAIN_KEY)).toBe(false)
    })

    it('persists native push opt-out preference in Keychain', async () => {
      mockState.isNativePlatform = true
      expect(await isNativePushOptedOut()).toBe(false)

      await setNativePushOptedOut(true)
      expect(mockState.keychainStore.get(APNS_OPT_OUT_KEYCHAIN_KEY)).toBe('1')
      expect(await isNativePushOptedOut()).toBe(true)

      await setNativePushOptedOut(false)
      expect(mockState.keychainStore.has(APNS_OPT_OUT_KEYCHAIN_KEY)).toBe(false)
      expect(await isNativePushOptedOut()).toBe(false)
    })

    it('returns null from scanQrCode on user cancel and throws typed errors for camera denied or unavailable', async () => {
      mockState.isNativePlatform = true

      mockState.qrScanHandler = async () => {
        throw Object.assign(new Error('QR scan cancelled.'), { code: 'CANCELLED' })
      }
      expect(await scanQrCode()).toBeNull()

      mockState.qrScanHandler = async () => {
        throw Object.assign(new Error('Camera permission is denied.'), { code: 'PERMISSION_DENIED' })
      }
      await expect(scanQrCode()).rejects.toMatchObject({
        code: 'CAMERA_DENIED',
        message: 'Camera permission is denied.',
      })

      mockState.qrScanHandler = async () => {
        throw Object.assign(new Error('Camera is unavailable on this device.'), { code: 'UNAVAILABLE' })
      }
      await expect(scanQrCode()).rejects.toMatchObject({
        code: 'CAMERA_UNAVAILABLE',
        message: 'Camera is unavailable on this device.',
      })

      mockState.qrScanHandler = async () => ({ value: '{"v":1,"type":"youros-pair"}' })
      expect(await scanQrCode()).toBe('{"v":1,"type":"youros-pair"}')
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
