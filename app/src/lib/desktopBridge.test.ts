import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  browserOpen: vi.fn().mockResolvedValue(undefined),
}))

vi.mock('@capacitor/core', () => ({
  Capacitor: {
    isNativePlatform: () => capMock.isNativePlatform,
  },
  registerPlugin: () => ({}),
}))

vi.mock('@capacitor/browser', () => ({
  Browser: {
    open: (opts: { url: string }) => capMock.browserOpen(opts),
  },
}))

import {
  ALLOWED_DESKTOP_COMMANDS,
  focusDesktopWindow,
  getDesktopCapabilities,
  getDesktopPlatform,
  isAllowedDesktopExternalUrl,
  isDesktopShell,
  isVoiceCaptureSupported,
  openDesktopExternalUrl,
  pickWorkspaceFolder,
  type YourOSNativeBridge,
} from './desktopBridge'
import { openExternalUrl } from './nativeBridge'

interface BridgeGateVectors {
  allowed_commands: string[]
  disallowed_commands: string[]
  allowed_external_url_schemes: string[]
  external_urls: {
    allowed: string[]
    blocked: string[]
  }
}

const currentDir = path.dirname(fileURLToPath(import.meta.url))
const vectorsPath = path.resolve(
  currentDir,
  '../../../tests/desktop_contracts/bridge_gate_vectors.json',
)
const bridgeVectors: BridgeGateVectors = JSON.parse(fs.readFileSync(vectorsPath, 'utf-8'))

function setNativeBridge(value: YourOSNativeBridge | undefined): void {
  if (value === undefined) {
    delete window.yourOSNative
  } else {
    window.yourOSNative = value
  }
}

describe('desktopBridge and nativeBridge external URL routing', () => {
  let openSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    capMock.isNativePlatform = false
    capMock.browserOpen.mockClear()
    setNativeBridge(undefined)
    openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
  })

  afterEach(() => {
    setNativeBridge(undefined)
    openSpy.mockRestore()
  })

  it('matches the shared bridge_gate_vectors.json command allowlist', () => {
    expect([...ALLOWED_DESKTOP_COMMANDS]).toEqual(bridgeVectors.allowed_commands)
    for (const badCmd of bridgeVectors.disallowed_commands) {
      expect(ALLOWED_DESKTOP_COMMANDS).not.toContain(badCmd)
    }
  })

  it('accepts every allowed URL and rejects every blocked URL from bridge_gate_vectors.json', async () => {
    const invoke = vi.fn().mockResolvedValue({ ok: true })
    setNativeBridge({ isDesktopApp: true, platform: 'windows', invoke })

    for (const allowedUrl of bridgeVectors.external_urls.allowed) {
      expect(isAllowedDesktopExternalUrl(allowedUrl)).toBe(true)
      const ok = await openDesktopExternalUrl(allowedUrl)
      expect(ok).toBe(true)
    }
    expect(invoke).toHaveBeenCalledTimes(bridgeVectors.external_urls.allowed.length)

    invoke.mockClear()

    for (const blockedUrl of bridgeVectors.external_urls.blocked) {
      expect(isAllowedDesktopExternalUrl(blockedUrl)).toBe(false)
      const ok = await openDesktopExternalUrl(blockedUrl)
      expect(ok).toBe(false)
    }
    expect(invoke).not.toHaveBeenCalled()
  })

  it('supports Mac shell (isNativeMacApp: true) with invoke present', async () => {
    const invoke = vi.fn().mockImplementation(async (command: string) => {
      if (command === 'getShellCapabilities') {
        return {
          ok: true,
          isDesktopApp: true,
          platform: 'macos',
          allowedCommands: [...ALLOWED_DESKTOP_COMMANDS],
        }
      }
      if (command === 'pickWorkspaceFolder') {
        return { ok: true, path: '/Users/example/workspace' }
      }
      return { ok: true }
    })

    setNativeBridge({ isNativeMacApp: true, invoke })

    expect(isDesktopShell()).toBe(true)
    expect(getDesktopPlatform()).toBe('macos')

    const caps = await getDesktopCapabilities()
    expect(caps?.platform).toBe('macos')
    expect(caps?.allowedCommands).toEqual(bridgeVectors.allowed_commands)

    const picked = await pickWorkspaceFolder({ createIfMissing: true })
    expect(picked).toEqual({ ok: true, path: '/Users/example/workspace' })
    expect(invoke).toHaveBeenCalledWith('pickWorkspaceFolder', { createIfMissing: true })

    expect(await focusDesktopWindow()).toBe(true)
    expect(invoke).toHaveBeenCalledWith('focusMainWindow', {})

    await openExternalUrl('https://getyouros.com/docs')
    expect(invoke).toHaveBeenCalledWith('openExternalURL', { url: 'https://getyouros.com/docs' })
    expect(openSpy).not.toHaveBeenCalled()
  })

  it('falls back to window.open when Mac shell sets isNativeMacApp: true without invoke', async () => {
    setNativeBridge({ isNativeMacApp: true })

    expect(isDesktopShell()).toBe(false)
    expect(getDesktopPlatform()).toBeNull()
    expect(await getDesktopCapabilities()).toBeNull()
    expect(await pickWorkspaceFolder()).toBeNull()
    expect(await focusDesktopWindow()).toBe(false)
    expect(await openDesktopExternalUrl('https://getyouros.com/docs')).toBe(false)

    await openExternalUrl('https://getyouros.com/docs')
    expect(openSpy).toHaveBeenCalledTimes(1)
    expect(openSpy).toHaveBeenCalledWith(
      'https://getyouros.com/docs',
      '_blank',
      'noopener,noreferrer',
    )
  })

  it('supports Windows and Linux shells (isDesktopApp: true) with invoke present', async () => {
    const winInvoke = vi.fn().mockResolvedValue({ ok: true })
    setNativeBridge({ isDesktopApp: true, platform: 'windows', invoke: winInvoke })

    expect(isDesktopShell()).toBe(true)
    expect(getDesktopPlatform()).toBe('windows')

    await openExternalUrl('https://getyouros.com/windows')
    expect(winInvoke).toHaveBeenCalledWith('openExternalURL', {
      url: 'https://getyouros.com/windows',
    })
    expect(openSpy).not.toHaveBeenCalled()

    const linuxInvoke = vi.fn().mockResolvedValue({ ok: true })
    setNativeBridge({ isDesktopApp: true, platform: 'linux', invoke: linuxInvoke })

    expect(isDesktopShell()).toBe(true)
    expect(getDesktopPlatform()).toBe('linux')

    await openExternalUrl('https://getyouros.com/linux')
    expect(linuxInvoke).toHaveBeenCalledWith('openExternalURL', {
      url: 'https://getyouros.com/linux',
    })
    expect(openSpy).not.toHaveBeenCalled()
  })

  it('falls back to window.open when desktop invoke rejects', async () => {
    const invoke = vi.fn().mockRejectedValue(new Error('bridge rejected'))
    setNativeBridge({ isDesktopApp: true, platform: 'windows', invoke })

    await openExternalUrl('https://getyouros.com/fallback')
    expect(invoke).toHaveBeenCalledWith('openExternalURL', {
      url: 'https://getyouros.com/fallback',
    })
    expect(openSpy).toHaveBeenCalledTimes(1)
    expect(openSpy).toHaveBeenCalledWith(
      'https://getyouros.com/fallback',
      '_blank',
      'noopener,noreferrer',
    )
  })

  it('uses browser window.open fallback when no desktop shell or Capacitor runtime is active', async () => {
    expect(isDesktopShell()).toBe(false)
    expect(getDesktopPlatform()).toBeNull()

    await openExternalUrl('https://getyouros.com/web')
    expect(openSpy).toHaveBeenCalledTimes(1)
    expect(openSpy).toHaveBeenCalledWith(
      'https://getyouros.com/web',
      '_blank',
      'noopener,noreferrer',
    )
    expect(capMock.browserOpen).not.toHaveBeenCalled()
  })

  it('keeps Capacitor iOS Browser.open priority even if a desktop bridge is absent', async () => {
    capMock.isNativePlatform = true
    await openExternalUrl('https://getyouros.com/ios')
    expect(capMock.browserOpen).toHaveBeenCalledTimes(1)
    expect(capMock.browserOpen).toHaveBeenCalledWith({ url: 'https://getyouros.com/ios' })
    expect(openSpy).not.toHaveBeenCalled()
  })

  it('blocks unsafe URL schemes across desktop and browser paths in openExternalUrl', async () => {
    const invoke = vi.fn().mockResolvedValue({ ok: true })
    setNativeBridge({ isDesktopApp: true, platform: 'windows', invoke })

    for (const unsafe of [
      'javascript:alert(1)',
      'file:///etc/passwd',
      'ms-msdt:/id PCWDiagnostic',
      'cmd:/c calc.exe',
    ]) {
      await openExternalUrl(unsafe)
    }
    expect(invoke).not.toHaveBeenCalled()
    expect(openSpy).not.toHaveBeenCalled()
  })

  it('gates browser voice capture on Windows and Linux desktop shells while preserving browser and macOS support', () => {
    // Normal browser: defers to SpeechRecognition / webkitSpeechRecognition
    expect(isVoiceCaptureSupported()).toBe(true)

    // Native macOS app and macOS desktop shell: preserved
    setNativeBridge({ isNativeMacApp: true, invoke: vi.fn() })
    expect(isVoiceCaptureSupported()).toBe(true)

    setNativeBridge({ isDesktopApp: true, platform: 'macos', invoke: vi.fn() })
    expect(isVoiceCaptureSupported()).toBe(true)

    // Windows and Linux desktop shells: gated off unless explicitly verified
    setNativeBridge({ isDesktopApp: true, platform: 'windows', invoke: vi.fn() })
    expect(isVoiceCaptureSupported()).toBe(false)

    setNativeBridge({ isDesktopApp: true, platform: 'win32', invoke: vi.fn() })
    expect(isVoiceCaptureSupported()).toBe(false)

    setNativeBridge({ isDesktopApp: true, platform: 'linux', invoke: vi.fn() })
    expect(isVoiceCaptureSupported()).toBe(false)

    // Missing or unknown platform on a non-Mac desktop shell fails closed
    setNativeBridge({ isDesktopApp: true, invoke: vi.fn() })
    expect(isVoiceCaptureSupported()).toBe(false)

    setNativeBridge({ isDesktopApp: true, platform: 'unknown', invoke: vi.fn() })
    expect(isVoiceCaptureSupported()).toBe(false)

    // Explicit opt-in / verification unlocks voice capture
    setNativeBridge({
      isDesktopApp: true,
      platform: 'windows',
      voiceCaptureVerified: true,
      invoke: vi.fn(),
    })
    expect(isVoiceCaptureSupported()).toBe(true)

    setNativeBridge({
      isDesktopApp: true,
      platform: 'linux',
      voiceCaptureVerified: true,
      invoke: vi.fn(),
    })
    expect(isVoiceCaptureSupported()).toBe(true)

    setNativeBridge({
      isDesktopApp: true,
      voiceCaptureVerified: true,
      invoke: vi.fn(),
    })
    expect(isVoiceCaptureSupported()).toBe(true)

    setNativeBridge({
      isDesktopApp: true,
      platform: 'unknown',
      voiceCaptureVerified: true,
      invoke: vi.fn(),
    })
    expect(isVoiceCaptureSupported()).toBe(true)
  })
})
