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

import {
  IOS_APP_VERSION,
  IOS_PROTOCOL_VERSION,
  MIN_MAC_PROTOCOL_VERSION,
  clearRemoteCsrfToken,
  fetchMacCapabilities,
  fetchRemoteSession,
  isLikelyRemoteOrigin,
  isVersionOlder,
} from './remoteCsrf'
import { enterDemoMode, exitDemoMode } from './demoMode'
import { resetNativeAuthForTests, saveNativePairing } from './serverOrigin'

describe('remoteCsrf protocol negotiation and capabilities', () => {
  beforeEach(() => {
    exitDemoMode()
    resetNativeAuthForTests()
    clearRemoteCsrfToken()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
  })

  afterEach(() => {
    exitDemoMode()
    resetNativeAuthForTests()
    clearRemoteCsrfToken()
    capMock.isNativePlatform = false
    capMock.keychainStore.clear()
    vi.restoreAllMocks()
  })

  it('exports protocol and iOS app version constants', () => {
    expect(IOS_APP_VERSION).toBe('1.0.0')
    expect(IOS_PROTOCOL_VERSION).toBe(1)
    expect(MIN_MAC_PROTOCOL_VERSION).toBe(1)
  })

  it('compares semver strings accurately with isVersionOlder', () => {
    expect(isVersionOlder('1.0.0', '1.0.0')).toBe(false)
    expect(isVersionOlder('1.0.0', '1.0.1')).toBe(true)
    expect(isVersionOlder('1.0.0', '1.1.0')).toBe(true)
    expect(isVersionOlder('1.0.0', '2.0.0')).toBe(true)
    expect(isVersionOlder('1.2.0', '1.10.0')).toBe(true)
    expect(isVersionOlder('1.10.0', '1.2.0')).toBe(false)
    expect(isVersionOlder('1.0.1', '1.0.0')).toBe(false)
    expect(isVersionOlder('v1.0.0', 'v1.0.2')).toBe(true)
    expect(isVersionOlder('1.0.0', '')).toBe(false)
    expect(isVersionOlder('1.0.0', 'not-a-version')).toBe(false)
  })

  it('treats native iOS as a remote origin', () => {
    capMock.isNativePlatform = true
    expect(isLikelyRemoteOrigin()).toBe(true)
  })

  it('returns Demo Mac session immediately in Demo Mode with zero network calls', async () => {
    enterDemoMode()
    const fetchSpy = vi.fn()
    global.fetch = fetchSpy as unknown as typeof fetch

    const session = await fetchRemoteSession()
    expect(session).toMatchObject({
      remote: true,
      paired: true,
      authenticated: true,
      permission: 'control',
      label: 'Demo Mac',
      native_protocol_version: IOS_PROTOCOL_VERSION,
      incompatible: null,
    })
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('returns unconfigured immediately on native iOS when no server origin is saved', async () => {
    capMock.isNativePlatform = true
    const fetchSpy = vi.fn()
    global.fetch = fetchSpy as unknown as typeof fetch

    const session = await fetchRemoteSession()
    expect(session).toMatchObject({
      remote: true,
      is_remote: true,
      paired: false,
      authenticated: false,
      unconfigured: true,
    })
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('marks mac_outdated when backend omits native_protocol_version', async () => {
    capMock.isNativePlatform = true
    await saveNativePairing('https://old-mac.tail123.ts.net', 'tok-1')
    global.fetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ is_remote: true, authenticated: true, enabled: true, permission: 'control' }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    ) as unknown as typeof fetch

    const session = await fetchRemoteSession()
    expect(session?.incompatible).toBe('mac_outdated')
  })

  it('marks app_outdated when backend native_protocol_version is newer than IOS_PROTOCOL_VERSION', async () => {
    capMock.isNativePlatform = true
    await saveNativePairing('https://future-mac.tail123.ts.net', 'tok-2')
    global.fetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          is_remote: true,
          authenticated: true,
          enabled: true,
          native_protocol_version: IOS_PROTOCOL_VERSION + 1,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    ) as unknown as typeof fetch

    const session = await fetchRemoteSession()
    expect(session?.incompatible).toBe('app_outdated')
  })

  it('marks app_outdated in fetchRemoteSession when min_ios_version is newer than IOS_APP_VERSION', async () => {
    capMock.isNativePlatform = true
    await saveNativePairing('https://future-min-ios.tail123.ts.net', 'tok-3')
    global.fetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          is_remote: true,
          authenticated: true,
          enabled: true,
          native_protocol_version: IOS_PROTOCOL_VERSION,
          min_ios_version: '1.1.0',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    ) as unknown as typeof fetch

    const session = await fetchRemoteSession()
    expect(session?.incompatible).toBe('app_outdated')
  })

  it.each([
    ['no version', {}],
    ['a newer version', { native_protocol_version: IOS_PROTOCOL_VERSION + 1, min_ios_version: '9.0.0' }],
  ])('never asks for an update in the browser, where the Mac serves the matching screens (%s)', async (_name, versions) => {
    capMock.isNativePlatform = false
    global.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ is_remote: true, authenticated: false, enabled: true, ...versions }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ) as unknown as typeof fetch

    const session = await fetchRemoteSession()
    expect(session).toMatchObject({ is_remote: true, authenticated: false, incompatible: null })
  })

  it('fetchMacCapabilities distinguishes ok, unreachable, disabled, mac_outdated, and app_outdated', async () => {
    const fetchMock = vi.fn()
    global.fetch = fetchMock as unknown as typeof fetch

    // ok
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          remote_access_enabled: true,
          native_protocol_version: IOS_PROTOCOL_VERSION,
          min_ios_version: '1.0.0',
          mac_version: '0.1.0',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    const okRes = await fetchMacCapabilities('https://mac.tail123.ts.net/')
    expect(okRes).toEqual({
      status: 'ok',
      remote_access_enabled: true,
      native_protocol_version: 1,
      min_ios_version: '1.0.0',
      mac_version: '0.1.0',
    })
    expect(fetchMock).toHaveBeenCalledWith(
      'https://mac.tail123.ts.net/api/remote-access/capabilities',
      expect.objectContaining({
        method: 'GET',
        credentials: 'omit',
        redirect: 'error',
      }),
    )

    // unreachable (network failure)
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    expect((await fetchMacCapabilities('https://asleep.tail123.ts.net')).status).toBe('unreachable')

    // disabled (403)
    fetchMock.mockResolvedValueOnce(new Response('Forbidden', { status: 403 }))
    expect((await fetchMacCapabilities('https://off.tail123.ts.net')).status).toBe('disabled')

    // disabled (remote_access_enabled: false)
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ remote_access_enabled: false, native_protocol_version: 1 }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    expect((await fetchMacCapabilities('https://off2.tail123.ts.net')).status).toBe('disabled')

    // mac_outdated (404)
    fetchMock.mockResolvedValueOnce(new Response('Not Found', { status: 404 }))
    expect((await fetchMacCapabilities('https://legacy.tail123.ts.net')).status).toBe('mac_outdated')

    // mac_outdated (missing native_protocol_version)
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ remote_access_enabled: true }), { status: 200 }),
    )
    expect((await fetchMacCapabilities('https://legacy2.tail123.ts.net')).status).toBe('mac_outdated')

    // app_outdated (newer protocol)
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          remote_access_enabled: true,
          native_protocol_version: IOS_PROTOCOL_VERSION + 2,
        }),
        { status: 200 },
      ),
    )
    expect((await fetchMacCapabilities('https://newer.tail123.ts.net')).status).toBe('app_outdated')

    // app_outdated (newer min_ios_version on same protocol)
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          remote_access_enabled: true,
          native_protocol_version: IOS_PROTOCOL_VERSION,
          min_ios_version: '1.2.0',
        }),
        { status: 200 },
      ),
    )
    expect((await fetchMacCapabilities('https://newer-min-ios.tail123.ts.net')).status).toBe('app_outdated')
  })
})
