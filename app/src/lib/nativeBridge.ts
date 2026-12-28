import { Capacitor, registerPlugin, type PluginListenerHandle } from '@capacitor/core'
import { App } from '@capacitor/app'
import { Browser } from '@capacitor/browser'
import { Haptics, ImpactStyle } from '@capacitor/haptics'
import { Keyboard } from '@capacitor/keyboard'
import { PushNotifications } from '@capacitor/push-notifications'

export interface KeychainPlugin {
  get(options: { key: string }): Promise<{ value: string | null }>
  set(options: { key: string; value: string }): Promise<void>
  delete(options: { key: string }): Promise<void>
}

export interface QrScannerPlugin {
  scan(): Promise<{ value: string | null; cancelled?: boolean }>
}

export interface DeviceCheckPlugin {
  generateToken(): Promise<{ token: string | null }>
}

export const Keychain = registerPlugin<KeychainPlugin>('Keychain')
export const QrScanner = registerPlugin<QrScannerPlugin>('QrScanner')
export const DeviceCheck = registerPlugin<DeviceCheckPlugin>('DeviceCheck')

export const APNS_TOKEN_KEYCHAIN_KEY = 'youros_apns_token'
const DEFAULT_PUSH_RELAY_URL = 'https://push.getyouros.com'
const COMPANION_BUNDLE_ID = 'com.getyouros.companion'
const APNS_REGISTRATION_TIMEOUT_MS = 15000

function isNativePlatform(): boolean {
  try {
    if (Capacitor.isNativePlatform()) return true
  } catch {
    // Ignore when Capacitor bridge is unavailable in web or test runtimes.
  }
  return typeof window !== 'undefined' && window.location?.protocol === 'capacitor:'
}

function isIpadDevice(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  if (/iPad/i.test(ua)) return true
  const platform = navigator.platform || ''
  return platform === 'MacIntel' && (navigator.maxTouchPoints ?? 0) > 1
}

export async function keychainGet(key: string): Promise<string | null> {
  if (!isNativePlatform()) return null
  const result = await Keychain.get({ key })
  return typeof result?.value === 'string' ? result.value : null
}

export async function keychainSet(key: string, value: string): Promise<void> {
  if (!isNativePlatform()) return
  await Keychain.set({ key, value })
}

export async function keychainDelete(key: string): Promise<void> {
  if (!isNativePlatform()) return
  await Keychain.delete({ key })
}

export async function scanQrCode(): Promise<string | null> {
  if (!isNativePlatform()) return null
  try {
    const result = await QrScanner.scan()
    if (!result || result.cancelled || typeof result.value !== 'string') {
      return null
    }
    return result.value
  } catch {
    return null
  }
}

export async function generateDeviceCheckToken(): Promise<string | null> {
  if (!isNativePlatform()) return null
  try {
    const result = await DeviceCheck.generateToken()
    const token = typeof result?.token === 'string' ? result.token.trim() : ''
    return token.length > 0 ? token : null
  } catch {
    return null
  }
}

export async function openExternalUrl(url: string): Promise<void> {
  const trimmed = url.trim()
  if (!trimmed) return

  let protocol = ''
  try {
    protocol = new URL(trimmed).protocol.toLowerCase()
  } catch {
    return
  }

  if (protocol === 'mailto:' || protocol === 'tel:') {
    if (typeof window !== 'undefined') {
      window.location.href = trimmed
    }
    return
  }

  if (protocol !== 'http:' && protocol !== 'https:') {
    return
  }

  if (isNativePlatform()) {
    await Browser.open({ url: trimmed })
    return
  }

  if (typeof window !== 'undefined') {
    window.open(trimmed, '_blank', 'noopener,noreferrer')
  }
}

export async function triggerHaptic(style: 'light' | 'medium' | 'heavy' = 'light'): Promise<void> {
  if (!isNativePlatform()) return
  const impactStyle =
    style === 'heavy'
      ? ImpactStyle.Heavy
      : style === 'medium'
        ? ImpactStyle.Medium
        : ImpactStyle.Light
  try {
    await Haptics.impact({ style: impactStyle })
  } catch {
    // Ignore when haptics are unavailable on simulator or hardware.
  }
}

export function initNativeKeyboard(onHeightChange: (height: number) => void): () => void {
  if (!isNativePlatform() || typeof document === 'undefined' || typeof window === 'undefined') {
    return () => {}
  }

  let disposed = false
  const handles: PluginListenerHandle[] = []

  const applyHeight = (rawHeight: number) => {
    if (disposed) return
    const nextHeight = Number.isFinite(rawHeight) && rawHeight > 0 ? Math.round(rawHeight) : 0
    if (nextHeight > 0) {
      document.documentElement.style.setProperty('--keyboard-height', `${nextHeight}px`)
    } else {
      document.documentElement.style.removeProperty('--keyboard-height')
    }
    onHeightChange(nextHeight)
  }

  const registerHandle = (promise: Promise<PluginListenerHandle>) => {
    promise
      .then((handle) => {
        if (disposed) {
          void handle.remove().catch(() => {})
        } else {
          handles.push(handle)
        }
      })
      .catch(() => {})
  }

  if (!isIpadDevice()) {
    try {
      void Keyboard.setAccessoryBarVisible({ isVisible: false }).catch(() => {})
    } catch {
      // Skip gracefully on unsupported platforms.
    }
  }

  registerHandle(
    Keyboard.addListener('keyboardWillShow', (info) => {
      applyHeight(info?.keyboardHeight ?? 0)
    }),
  )
  registerHandle(
    Keyboard.addListener('keyboardDidShow', (info) => {
      applyHeight(info?.keyboardHeight ?? 0)
    }),
  )
  registerHandle(
    Keyboard.addListener('keyboardWillHide', () => {
      applyHeight(0)
    }),
  )
  registerHandle(
    Keyboard.addListener('keyboardDidHide', () => {
      applyHeight(0)
    }),
  )

  const handleOrientationChange = () => {
    applyHeight(0)
  }
  window.addEventListener('orientationchange', handleOrientationChange)

  return () => {
    disposed = true
    window.removeEventListener('orientationchange', handleOrientationChange)
    document.documentElement.style.removeProperty('--keyboard-height')
    for (const handle of handles) {
      void handle.remove().catch(() => {})
    }
    handles.length = 0
  }
}

export function onAppResume(cb: () => void): () => void {
  if (!isNativePlatform()) {
    return () => {}
  }

  let disposed = false
  let stateHandle: PluginListenerHandle | null = null

  App.addListener('appStateChange', (state) => {
    if (!disposed && state?.isActive) {
      cb()
    }
  })
    .then((handle) => {
      if (disposed) {
        void handle.remove().catch(() => {})
      } else {
        stateHandle = handle
      }
    })
    .catch(() => {})

  return () => {
    disposed = true
    if (stateHandle) {
      void stateHandle.remove().catch(() => {})
      stateHandle = null
    }
  }
}

export interface RegisterApnsPushOptions {
  relayUrl?: string
  environment?: 'sandbox' | 'production'
  registerWithMac: (payload: {
    apns_token: string
    relay_token: string
    environment: 'sandbox' | 'production'
  }) => Promise<void>
  onNotificationTap?: (eventType: string) => void
}

let actionPerformedHandle: PluginListenerHandle | null = null

export async function registerNativeApnsPush(
  opts: RegisterApnsPushOptions,
): Promise<{ ok: boolean; reason?: string }> {
  if (!isNativePlatform()) {
    return { ok: false, reason: 'not_native_ios' }
  }

  try {
    let permission = await PushNotifications.checkPermissions()
    if (permission.receive !== 'granted') {
      permission = await PushNotifications.requestPermissions()
    }
    if (permission.receive !== 'granted') {
      return { ok: false, reason: 'permission_denied' }
    }

    if (opts.onNotificationTap) {
      if (actionPerformedHandle) {
        await actionPerformedHandle.remove().catch(() => {})
        actionPerformedHandle = null
      }
      const onTap = opts.onNotificationTap
      actionPerformedHandle = await PushNotifications.addListener(
        'pushNotificationActionPerformed',
        (action) => {
          const data = action?.notification?.data as Record<string, unknown> | undefined
          const rawEventType = data?.event_type ?? data?.type ?? ''
          const eventType = typeof rawEventType === 'string' ? rawEventType : ''
          onTap(eventType)
        },
      )
    }

    const apnsToken = await new Promise<string>((resolve, reject) => {
      let settled = false
      let regHandle: PluginListenerHandle | null = null
      let errHandle: PluginListenerHandle | null = null

      const cleanup = () => {
        clearTimeout(timer)
        if (regHandle) void regHandle.remove().catch(() => {})
        if (errHandle) void errHandle.remove().catch(() => {})
      }

      const timer = setTimeout(() => {
        if (settled) return
        settled = true
        cleanup()
        reject(new Error('apns_registration_timeout'))
      }, APNS_REGISTRATION_TIMEOUT_MS)

      Promise.all([
        PushNotifications.addListener('registration', (token) => {
          if (settled) return
          settled = true
          cleanup()
          if (token?.value) {
            resolve(token.value)
          } else {
            reject(new Error('empty_apns_token'))
          }
        }),
        PushNotifications.addListener('registrationError', (err) => {
          if (settled) return
          settled = true
          cleanup()
          reject(new Error(typeof err?.error === 'string' ? err.error : 'apns_registration_error'))
        }),
      ])
        .then(([rHandle, eHandle]) => {
          regHandle = rHandle
          errHandle = eHandle
          if (settled) {
            cleanup()
            return
          }
          return PushNotifications.register()
        })
        .catch((err) => {
          if (settled) return
          settled = true
          cleanup()
          reject(err)
        })
    })

    const deviceToken = await generateDeviceCheckToken()
    const environment: 'sandbox' | 'production' = opts.environment ?? 'production'
    const relayBase = (opts.relayUrl ?? DEFAULT_PUSH_RELAY_URL).replace(/\/+$/, '')
    const relayRes = await fetch(`${relayBase}/v1/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        apns_token: apnsToken,
        device_token: deviceToken,
        bundle_id: COMPANION_BUNDLE_ID,
        environment,
      }),
    })

    if (!relayRes.ok) {
      return { ok: false, reason: 'relay_registration_failed' }
    }

    const relayJson = (await relayRes.json()) as { relay_token?: unknown }
    const relayToken =
      typeof relayJson?.relay_token === 'string' ? relayJson.relay_token.trim() : ''
    if (!relayToken) {
      return { ok: false, reason: 'missing_relay_token' }
    }

    await keychainSet(APNS_TOKEN_KEYCHAIN_KEY, apnsToken)
    await opts.registerWithMac({
      apns_token: apnsToken,
      relay_token: relayToken,
      environment,
    })

    return { ok: true }
  } catch (err) {
    const reason = err instanceof Error && err.message ? err.message : 'push_registration_failed'
    return { ok: false, reason }
  }
}

export async function unregisterNativeApnsPush(
  unregisterWithMac: (apnsToken: string) => Promise<void>,
): Promise<void> {
  const token = await keychainGet(APNS_TOKEN_KEYCHAIN_KEY)
  if (!token) return
  try {
    await unregisterWithMac(token)
  } finally {
    await keychainDelete(APNS_TOKEN_KEYCHAIN_KEY)
  }
}
