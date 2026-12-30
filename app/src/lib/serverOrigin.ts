import { Capacitor } from '@capacitor/core'
import { keychainDelete, keychainGet, keychainSet } from './nativeBridge'

export const KEYCHAIN_PAIRING_KEY = 'youros_native_pairing_v1'
export const MAC_WAKE_INFO_STORAGE_PREFIX = 'youros_mac_wake_info:'
const LEGACY_KEYCHAIN_ORIGIN_KEY = 'youros_server_origin'
const LEGACY_KEYCHAIN_BEARER_TOKEN_KEY = 'youros_bearer_token'
const LEGACY_KEYCHAIN_SESSION_TOKEN_KEY = 'youros_session_token'

export interface MacWakeInfo {
  macAddress: string
  broadcastAddress?: string | null
  ipAddress?: string | null
}

export type MacOriginValidationResult =
  | { ok: true; origin: string; host: string; isTailscaleHost: boolean }
  | { ok: false; error: string }

export interface ParsedPairingPayload {
  origin: string
  code: string
  macName: string
  protocolVersion: number
}

let cachedOrigin: string | null = null
let cachedToken: string | null = null
let lastKeychainError: string | null = null
let hydrated = false
let sessionEpoch = 0
let sessionAbortController = new AbortController()

export function isNativeIos(): boolean {
  try {
    if (Capacitor.isNativePlatform()) return true
  } catch {
    // Ignore if Capacitor bridge is unavailable in web or test environments.
  }
  return typeof window !== 'undefined' && window.location?.protocol === 'capacitor:'
}

export function getSessionEpoch(): number {
  return sessionEpoch
}

export function getSessionAbortSignal(): AbortSignal {
  return sessionAbortController.signal
}

export function bumpSessionEpoch(): number {
  sessionAbortController.abort()
  sessionAbortController = new AbortController()
  sessionEpoch += 1
  return sessionEpoch
}

function hasExplicitScheme(input: string): boolean {
  if (input.includes('://')) return true
  // Detect non-slash schemes like javascript:, file:, mailto:, http:host,
  // while allowing bare host:port such as mac.tail123.ts.net:8443.
  return /^[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d+(?:\/|\?|#|$))/.test(input)
}

function isIpv4Literal(hostname: string): boolean {
  return /^\d{1,3}(\.\d{1,3}){3}$/.test(hostname)
}

function isIpv6Literal(hostname: string): boolean {
  return hostname.includes(':') || hostname.startsWith('[') || hostname.endsWith(']')
}

function isValidDnsHostname(hostname: string): boolean {
  return /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$/.test(hostname)
}

export function validateMacOrigin(input: string): MacOriginValidationResult {
  const trimmed = typeof input === 'string' ? input.trim() : ''
  if (!trimmed) {
    return {
      ok: false,
      error: 'Enter your Mac HTTPS address (for example, mac.tail123.ts.net).',
    }
  }

  if (/\s/.test(trimmed)) {
    return {
      ok: false,
      error: 'Address cannot contain spaces. Enter a valid HTTPS Tailscale address.',
    }
  }

  // Reject bare IPv6 literals before adding a scheme so they never misparse.
  if (trimmed.startsWith('[') || (trimmed.split(':').length > 2 && !trimmed.includes('://'))) {
    return {
      ok: false,
      error: 'IP addresses are not supported. Use your HTTPS Tailscale hostname instead.',
    }
  }

  const candidate = hasExplicitScheme(trimmed) ? trimmed : `https://${trimmed}`

  let parsed: URL
  try {
    parsed = new URL(candidate)
  } catch {
    return {
      ok: false,
      error: 'That does not look like a valid HTTPS address. Enter your Tailscale hostname.',
    }
  }

  if (parsed.protocol !== 'https:') {
    return {
      ok: false,
      error: 'HTTPS is required. Enter your Tailscale HTTPS address (https://...).',
    }
  }

  if (parsed.username || parsed.password) {
    return {
      ok: false,
      error: 'Do not include a username or password in the address.',
    }
  }

  if ((parsed.pathname && parsed.pathname !== '/') || parsed.search || parsed.hash) {
    return {
      ok: false,
      error: 'Enter only your Mac host address without a path, query, or fragment.',
    }
  }

  const rawHostname = parsed.hostname.toLowerCase()
  const normalizedHostname = rawHostname.replace(/\.+$/, '')

  if (!normalizedHostname) {
    return {
      ok: false,
      error: 'Enter a valid HTTPS hostname (for example, mac.tail123.ts.net).',
    }
  }

  if (isIpv4Literal(normalizedHostname) || isIpv6Literal(rawHostname)) {
    return {
      ok: false,
      error: 'IP addresses are not supported. Use your HTTPS Tailscale hostname instead.',
    }
  }

  if (normalizedHostname === 'localhost' || normalizedHostname.endsWith('.localhost')) {
    return {
      ok: false,
      error: 'localhost cannot be reached from your iPhone. Use your Tailscale HTTPS hostname.',
    }
  }

  if (normalizedHostname === 'local' || normalizedHostname.endsWith('.local')) {
    return {
      ok: false,
      error: '.local addresses are not supported. Use your Tailscale HTTPS hostname instead.',
    }
  }

  if (!isValidDnsHostname(normalizedHostname)) {
    return {
      ok: false,
      error: 'Enter a full HTTPS hostname (for example, mac.tail123.ts.net).',
    }
  }

  const portSuffix = parsed.port ? `:${parsed.port}` : ''
  const host = `${normalizedHostname}${portSuffix}`
  const origin = `https://${host}`
  const isTailscaleHost = normalizedHostname.endsWith('.ts.net')

  return { ok: true, origin, host, isTailscaleHost }
}

export function parsePairingPayload(raw: string): ParsedPairingPayload | null {
  const trimmed = typeof raw === 'string' ? raw.trim() : ''
  if (!trimmed) return null

  // Reject any external URL scheme such as youros://pair.
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(trimmed)) {
    return null
  }

  let parsed: unknown
  try {
    parsed = JSON.parse(trimmed)
  } catch {
    return null
  }

  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return null
  }

  const record = parsed as Record<string, unknown>
  if (record.type !== 'youros-pair') return null

  const protocolVersion = record.v
  if (typeof protocolVersion !== 'number' || !Number.isInteger(protocolVersion) || protocolVersion !== 1) {
    return null
  }

  if (typeof record.origin !== 'string') return null
  const validated = validateMacOrigin(record.origin)
  if (!validated.ok) return null

  const code = typeof record.code === 'string' ? record.code.trim() : ''
  if (!/^\d{6}$/.test(code)) return null

  const macName = typeof record.mac === 'string' ? record.mac.trim() : ''

  return {
    origin: validated.origin,
    code,
    macName,
    protocolVersion,
  }
}

function parseAtomicPairingRecord(
  raw: string,
): { origin: string; token: string } | null {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return null
  }
  const record = parsed as Record<string, unknown>
  if (typeof record.origin !== 'string' || typeof record.token !== 'string') {
    return null
  }
  const validated = validateMacOrigin(record.origin)
  const trimmedToken = record.token.trim()
  if (!validated.ok || !trimmedToken) {
    return null
  }
  return { origin: validated.origin, token: trimmedToken }
}

export async function hydrateNativeAuth(): Promise<{
  origin: string | null
  token: string | null
  keychainError?: string
}> {
  if (!isNativeIos()) {
    cachedOrigin = null
    cachedToken = null
    lastKeychainError = null
    hydrated = true
    return { origin: null, token: null }
  }

  try {
    const rawAtomic = await keychainGet(KEYCHAIN_PAIRING_KEY)
    if (rawAtomic) {
      const atomicRecord = parseAtomicPairingRecord(rawAtomic)
      cachedOrigin = atomicRecord ? atomicRecord.origin : null
      cachedToken = atomicRecord ? atomicRecord.token : null
      lastKeychainError = null
      hydrated = true
      return { origin: cachedOrigin, token: cachedToken }
    }

    // Legacy migration fallback: read separate origin and token keys if present.
    const [rawOrigin, rawBearerToken, rawSessionToken] = await Promise.all([
      keychainGet(LEGACY_KEYCHAIN_ORIGIN_KEY),
      keychainGet(LEGACY_KEYCHAIN_BEARER_TOKEN_KEY),
      keychainGet(LEGACY_KEYCHAIN_SESSION_TOKEN_KEY),
    ])

    let validOrigin: string | null = null
    if (rawOrigin) {
      const validated = validateMacOrigin(rawOrigin)
      if (validated.ok) {
        validOrigin = validated.origin
      }
    }

    const rawToken = rawBearerToken || rawSessionToken
    const validToken =
      typeof rawToken === 'string' && rawToken.trim().length > 0 ? rawToken.trim() : null

    if (validOrigin && validToken) {
      cachedOrigin = validOrigin
      cachedToken = validToken
      // Best-effort upgrade to the single atomic Keychain record.
      await keychainSet(
        KEYCHAIN_PAIRING_KEY,
        JSON.stringify({ origin: validOrigin, token: validToken }),
      )
        .then(() =>
          Promise.allSettled([
            keychainDelete(LEGACY_KEYCHAIN_ORIGIN_KEY),
            keychainDelete(LEGACY_KEYCHAIN_BEARER_TOKEN_KEY),
            keychainDelete(LEGACY_KEYCHAIN_SESSION_TOKEN_KEY),
          ]),
        )
        .catch(() => {})
    } else {
      cachedOrigin = null
      cachedToken = null
    }

    lastKeychainError = null
    hydrated = true
    return { origin: cachedOrigin, token: cachedToken }
  } catch (err) {
    const message =
      err instanceof Error && err.message
        ? err.message
        : 'Unable to read saved credentials from Keychain.'
    cachedOrigin = null
    cachedToken = null
    lastKeychainError = message
    hydrated = true
    return { origin: null, token: null, keychainError: message }
  }
}

export function getServerOrigin(): string | null {
  return cachedOrigin
}

export function getNativeBearerToken(): string | null {
  return cachedToken
}

export function getNativeKeychainError(): string | null {
  return lastKeychainError
}

export function isNativeAuthHydrated(): boolean {
  return hydrated
}

export async function saveNativePairing(origin: string, token: string): Promise<void> {
  const validated = validateMacOrigin(origin)
  if (!validated.ok) {
    throw new Error(validated.error)
  }

  const trimmedToken = typeof token === 'string' ? token.trim() : ''
  if (!trimmedToken) {
    throw new Error('Pairing token is required.')
  }

  const atomicPayload = JSON.stringify({
    origin: validated.origin,
    token: trimmedToken,
  })
  await keychainSet(KEYCHAIN_PAIRING_KEY, atomicPayload)

  // Clean up any legacy split keys after the atomic write succeeds.
  await Promise.allSettled([
    keychainDelete(LEGACY_KEYCHAIN_ORIGIN_KEY),
    keychainDelete(LEGACY_KEYCHAIN_BEARER_TOKEN_KEY),
    keychainDelete(LEGACY_KEYCHAIN_SESSION_TOKEN_KEY),
  ])

  cachedOrigin = validated.origin
  cachedToken = trimmedToken
  lastKeychainError = null
  hydrated = true
  bumpSessionEpoch()
}

export async function clearNativePairing(): Promise<void> {
  const previousOrigin = cachedOrigin
  const results = await Promise.allSettled([
    keychainDelete(KEYCHAIN_PAIRING_KEY),
    keychainDelete(LEGACY_KEYCHAIN_ORIGIN_KEY),
    keychainDelete(LEGACY_KEYCHAIN_BEARER_TOKEN_KEY),
    keychainDelete(LEGACY_KEYCHAIN_SESSION_TOKEN_KEY),
  ])
  cachedOrigin = null
  cachedToken = null
  clearMacWakeInfo(previousOrigin)
  clearMacWakeInfo()
  bumpSessionEpoch()

  const failures = results.filter(
    (r): r is PromiseRejectedResult => r.status === 'rejected',
  )
  if (failures.length > 0) {
    const firstReason = failures[0].reason
    const message =
      firstReason instanceof Error && firstReason.message
        ? firstReason.message
        : String(firstReason || 'Unable to clear saved credentials from Keychain.')
    lastKeychainError = message
    throw firstReason instanceof Error ? firstReason : new Error(message)
  }
  lastKeychainError = null
}

function normalizeWakeOriginKey(origin: string): string | null {
  if (typeof origin !== 'string') return null
  const trimmed = origin.trim().replace(/\/+$/, '').toLowerCase()
  return trimmed ? `${MAC_WAKE_INFO_STORAGE_PREFIX}${trimmed}` : null
}

function isValidMacAddress(value: string): boolean {
  return /^([0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(value)
}

export function saveMacWakeInfo(origin: string, info: MacWakeInfo): void {
  const key = normalizeWakeOriginKey(origin)
  if (!key) return
  const macAddress = typeof info?.macAddress === 'string' ? info.macAddress.trim().toLowerCase() : ''
  if (!isValidMacAddress(macAddress)) return
  const rawBroadcast =
    typeof info?.broadcastAddress === 'string' ? info.broadcastAddress.trim() : ''
  const broadcastAddress = isIpv4Literal(rawBroadcast) ? rawBroadcast : null
  const rawIp = typeof info?.ipAddress === 'string' ? info.ipAddress.trim() : ''
  const ipAddress = isIpv4Literal(rawIp) ? rawIp : null
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(
        key,
        JSON.stringify({
          macAddress,
          broadcastAddress,
          ...(ipAddress ? { ipAddress } : {}),
        }),
      )
    }
  } catch {
    // Ignore storage errors in private or restricted contexts.
  }
}

export function getMacWakeInfo(origin: string): MacWakeInfo | null {
  const key = normalizeWakeOriginKey(origin)
  if (!key) return null
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    const raw = window.localStorage.getItem(key)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Record<string, unknown> | null
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    const macAddress =
      typeof parsed.macAddress === 'string' ? parsed.macAddress.trim().toLowerCase() : ''
    if (!isValidMacAddress(macAddress)) return null
    const rawBroadcast =
      typeof parsed.broadcastAddress === 'string' ? parsed.broadcastAddress.trim() : ''
    const broadcastAddress = isIpv4Literal(rawBroadcast) ? rawBroadcast : null
    const rawIp = typeof parsed.ipAddress === 'string' ? parsed.ipAddress.trim() : ''
    const ipAddress = isIpv4Literal(rawIp) ? rawIp : null
    return ipAddress
      ? { macAddress, broadcastAddress, ipAddress }
      : { macAddress, broadcastAddress }
  } catch {
    return null
  }
}

export function clearMacWakeInfo(origin?: string | null): void {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return
    if (origin) {
      const key = normalizeWakeOriginKey(origin)
      if (key) {
        window.localStorage.removeItem(key)
      }
      return
    }
    const keysToRemove: string[] = []
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const k = window.localStorage.key(i)
      if (k && k.startsWith(MAC_WAKE_INFO_STORAGE_PREFIX)) {
        keysToRemove.push(k)
      }
    }
    for (const k of keysToRemove) {
      window.localStorage.removeItem(k)
    }
  } catch {
    // Ignore storage errors in private or restricted contexts.
  }
}

export function resetNativeAuthForTests(): void {
  cachedOrigin = null
  cachedToken = null
  lastKeychainError = null
  hydrated = false
  sessionEpoch = 0
  sessionAbortController = new AbortController()
}

export function resolveApiUrl(path: string): string {
  if (isNativeIos() && cachedOrigin) {
    const normalized = path.startsWith('/') ? path : `/${path}`
    return `${cachedOrigin}${normalized}`
  }
  return path
}

export function resolveWsUrl(path: string, ticket?: string | null): string {
  const normalized = path.startsWith('/') ? path : `/${path}`
  const trimmedTicket = typeof ticket === 'string' ? ticket.trim() : ''
  const pathWithTicket = trimmedTicket
    ? `${normalized}${normalized.includes('?') ? '&' : '?'}ticket=${encodeURIComponent(trimmedTicket)}`
    : normalized

  if (isNativeIos() && cachedOrigin) {
    const host = new URL(cachedOrigin).host
    return `wss://${host}${pathWithTicket}`
  }

  const protocol =
    typeof window !== 'undefined' && window.location?.protocol === 'https:' ? 'wss:' : 'ws:'
  const host = typeof window !== 'undefined' ? (window.location?.host ?? '') : ''
  return `${protocol}//${host}${pathWithTicket}`
}
