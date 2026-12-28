import { isDemoMode } from './demoMode'
import { handleDemoApiFetch } from './demoFixtures'
import {
  getNativeBearerToken,
  getServerOrigin,
  getSessionAbortSignal,
  getSessionEpoch,
  isNativeIos,
  resolveApiUrl,
} from './serverOrigin'
import { clearAllRemoteClientState } from './remoteSessionCleanup'

export const REMOTE_CSRF_STORAGE_KEY = 'youros_remote_csrf'
export const REMOTE_REVOKED_EVENT = 'youros:remote-revoked'
export const IOS_APP_VERSION = '1.0.0'
export const IOS_PROTOCOL_VERSION = 1
export const MIN_MAC_PROTOCOL_VERSION = 1

const NON_MUTATING_METHODS = new Set(['GET', 'HEAD'])
const REMOTE_AUTH_ERROR_HEADER = 'X-YourOS-Remote-Auth-Error'
const REMOTE_REVOKED_CODES = new Set(['remote_session_invalid', 'remote_session_revoked'])
const REMOTE_AUTH_HEADER_VALUES = new Set(['invalid_session', 'revoked'])

// Integration and pairing routes can legitimately return HTTP 401 for upstream
// provider tokens (Calendar, Slack, Drive, Atlassian, ChatGPT) or an invalid
// pairing code. Those 401s must NEVER wipe a paired remote device session.
const NON_SESSION_401_PREFIXES = [
  '/api/remote-access/pair',
  '/api/calendar',
  '/api/google',
  '/api/drive',
  '/api/gmail',
  '/api/slack',
  '/api/atlassian',
  '/api/jira',
  '/api/confluence',
  '/api/chatgpt',
  '/api/github',
]

export interface ApiFetchInit extends RequestInit {
  skipAuth?: boolean
}

export const _revocationHandledResponses = new WeakSet<object>()

export function createAbortError(message = 'The operation was aborted.'): DOMException {
  if (typeof DOMException !== 'undefined') {
    return new DOMException(message, 'AbortError')
  }
  const err = new Error(message)
  err.name = 'AbortError'
  return err as unknown as DOMException
}

export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  return (err as { name?: unknown }).name === 'AbortError'
}

export function isNonSession401Path(path: string): boolean {
  const normalized = path.startsWith('/') ? path : `/${path}`
  const apiPath =
    normalized.startsWith('/api/') || normalized === '/api' ? normalized : `/api${normalized}`
  const pathname = apiPath.split(/[?#]/)[0].toLowerCase()
  return NON_SESSION_401_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  )
}

function combineAbortSignals(
  callerSignal?: AbortSignal | null,
  sessionSignal?: AbortSignal | null,
): { signal: AbortSignal; cleanup: () => void } {
  const controller = new AbortController()
  const onAbort = () => {
    if (!controller.signal.aborted) {
      controller.abort()
    }
  }

  if (callerSignal?.aborted || sessionSignal?.aborted) {
    controller.abort()
    return { signal: controller.signal, cleanup: () => {} }
  }

  callerSignal?.addEventListener('abort', onAbort, { once: true })
  sessionSignal?.addEventListener('abort', onAbort, { once: true })

  return {
    signal: controller.signal,
    cleanup: () => {
      callerSignal?.removeEventListener('abort', onAbort)
      sessionSignal?.removeEventListener('abort', onAbort)
    },
  }
}

export function buildFetchHeaders(
  method: string,
  body: BodyInit | null | undefined,
  customHeaders: HeadersInit | undefined,
  opts: { isNative: boolean; skipAuth?: boolean; defaultJsonContentType?: boolean },
): Record<string, string> | undefined {
  const upperMethod = method.toUpperCase()
  const needsCsrf = !NON_MUTATING_METHODS.has(upperMethod)
  const csrfToken = needsCsrf ? getRemoteCsrfToken() : null
  const bearerToken = opts.isNative && !opts.skipAuth ? getNativeBearerToken() : null
  const isFormData = typeof FormData !== 'undefined' && body instanceof FormData

  const merged: Record<string, string> = {}
  let hasContentType = false
  let hasCsrfHeader = false
  let hasAuthHeader = false

  if (customHeaders) {
    if (customHeaders instanceof Headers) {
      customHeaders.forEach((value, key) => {
        merged[key] = value
        const lower = key.toLowerCase()
        if (lower === 'content-type') hasContentType = true
        if (lower === 'x-youros-csrf') hasCsrfHeader = true
        if (lower === 'authorization') hasAuthHeader = true
      })
    } else if (Array.isArray(customHeaders)) {
      for (const [key, value] of customHeaders) {
        merged[key] = value
        const lower = key.toLowerCase()
        if (lower === 'content-type') hasContentType = true
        if (lower === 'x-youros-csrf') hasCsrfHeader = true
        if (lower === 'authorization') hasAuthHeader = true
      }
    } else {
      for (const [key, value] of Object.entries(customHeaders)) {
        merged[key] = value
        const lower = key.toLowerCase()
        if (lower === 'content-type') hasContentType = true
        if (lower === 'x-youros-csrf') hasCsrfHeader = true
        if (lower === 'authorization') hasAuthHeader = true
      }
    }
  }

  if (bearerToken && !hasAuthHeader) {
    merged['Authorization'] = `Bearer ${bearerToken}`
  }
  if (csrfToken && !hasCsrfHeader) {
    merged['X-YourOS-CSRF'] = csrfToken
  }
  if (opts.defaultJsonContentType && body && !isFormData && !hasContentType) {
    merged['Content-Type'] = 'application/json'
  }
  return Object.keys(merged).length > 0 ? merged : undefined
}

export function isWebRemoteAuthFallbackMessage(message: string): boolean {
  if (isRemoteSessionActive()) return true
  const msg = (message || '').toLowerCase()
  if (!msg) return true
  return (
    msg.includes('authentication required') ||
    msg.includes('revok') ||
    msg.includes('session expired') ||
    msg.includes('invalid session') ||
    msg.includes('remote') ||
    msg.includes('session') ||
    msg.includes('pair') ||
    msg.includes('unauth') ||
    msg.includes('expired') ||
    msg.includes('disabled') ||
    msg.includes('http 401')
  )
}

export function triggerRemoteSessionRevoked(message: string): void {
  clearRemoteCsrfToken()
  void clearAllRemoteClientState()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent(REMOTE_REVOKED_EVENT, {
        detail: { message },
      }),
    )
  }
}

function raceWithSessionSignal<T>(
  promise: Promise<T>,
  signal: AbortSignal,
  epoch: number,
): Promise<T> {
  if (getSessionEpoch() !== epoch || signal.aborted) {
    return Promise.reject(createAbortError('Session changed'))
  }
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => {
      reject(createAbortError('Session changed'))
    }
    signal.addEventListener('abort', onAbort, { once: true })
    promise.then(
      (value) => {
        signal.removeEventListener('abort', onAbort)
        if (getSessionEpoch() !== epoch) {
          reject(createAbortError('Session changed'))
          return
        }
        resolve(value)
      },
      (err) => {
        signal.removeEventListener('abort', onAbort)
        if (getSessionEpoch() !== epoch) {
          reject(createAbortError('Session changed'))
          return
        }
        reject(err)
      },
    )
  })
}

async function inspectAndHandleRemoteRevocation(
  path: string,
  res: Response,
  epoch: number,
  signal: AbortSignal,
): Promise<boolean> {
  if (res.status !== 401) return false
  if (getSessionEpoch() !== epoch) {
    throw createAbortError('Session changed')
  }

  const headerVal =
    res.headers && typeof res.headers.get === 'function'
      ? (res.headers.get(REMOTE_AUTH_ERROR_HEADER) || '').trim().toLowerCase()
      : ''
  const hasExplicitHeader = REMOTE_AUTH_HEADER_VALUES.has(headerVal)

  let rawText: string | null = null
  let parsedBody: { code?: unknown; detail?: unknown } | null = null
  if (typeof res.clone === 'function') {
    try {
      const cloned = res.clone()
      if (typeof cloned.text === 'function') {
        rawText = await raceWithSessionSignal(cloned.text(), signal, epoch)
        if (rawText) {
          const parsed = JSON.parse(rawText)
          if (parsed && typeof parsed === 'object') {
            parsedBody = parsed as { code?: unknown; detail?: unknown }
          }
        }
      }
    } catch (err) {
      if (getSessionEpoch() !== epoch || isAbortError(err)) {
        throw createAbortError('Session changed')
      }
      // Non-JSON body or clone unavailable
    }
  }

  if (getSessionEpoch() !== epoch) {
    throw createAbortError('Session changed')
  }

  const code = typeof parsedBody?.code === 'string' ? parsedBody.code.trim().toLowerCase() : ''
  const hasExplicitCode = REMOTE_REVOKED_CODES.has(code)
  const detailMessage =
    typeof parsedBody?.detail === 'string' && parsedBody.detail.trim()
      ? parsedBody.detail.trim()
      : rawText && rawText.trim()
        ? rawText.trim()
        : 'Authentication required'

  if (hasExplicitHeader || hasExplicitCode) {
    if (getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    _revocationHandledResponses.add(res)
    triggerRemoteSessionRevoked(detailMessage)
    return true
  }

  // On native iOS, ONLY explicit machine-readable markers above may wipe Keychain.
  if (isNativeIos()) {
    return false
  }

  // Existing web cookie fallback, strictly excluding integration and pairing routes.
  if (
    !isNonSession401Path(path) &&
    (isRemoteSessionActive() || Boolean(getRemoteCsrfToken())) &&
    rawText !== null &&
    isWebRemoteAuthFallbackMessage(detailMessage)
  ) {
    if (getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    _revocationHandledResponses.add(res)
    triggerRemoteSessionRevoked(detailMessage)
    return true
  }

  return false
}

export async function apiFetch(path: string, init?: ApiFetchInit): Promise<Response> {
  if (isDemoMode()) {
    return handleDemoApiFetch(path, init)
  }

  const { skipAuth, ...restInit } = init ?? {}
  const method = (restInit.method ?? 'GET').toUpperCase()
  const isNative = isNativeIos()
  const epoch = getSessionEpoch()
  const sessionSignal = getSessionAbortSignal()
  const { signal, cleanup } = combineAbortSignals(restInit.signal, sessionSignal)
  const url = resolveApiUrl(path)
  const headers = buildFetchHeaders(method, restInit.body, restInit.headers, {
    isNative,
    skipAuth,
    defaultJsonContentType: false,
  })

  const fetchInit: RequestInit = {
    ...restInit,
    method,
    headers,
    signal,
    credentials: isNative ? 'omit' : (restInit.credentials ?? 'include'),
    ...(isNative ? { redirect: 'error' as const } : {}),
  }

  try {
    const res = await fetch(url, fetchInit)
    if (getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    let revokedByThisResponse = false
    if (res.status === 401) {
      revokedByThisResponse = await inspectAndHandleRemoteRevocation(path, res, epoch, signal)
    }
    if (!revokedByThisResponse && getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    return res
  } catch (err) {
    if (getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    throw err
  } finally {
    cleanup()
  }
}

export type ProtocolIncompatibility = 'mac_outdated' | 'app_outdated' | null

export interface RemoteSessionState {
  is_remote?: boolean
  remote?: boolean
  authenticated: boolean
  paired?: boolean
  enabled?: boolean
  connection_error?: boolean
  unconfigured?: boolean
  csrf_token?: string | null
  permission?: 'view' | 'interact' | 'control' | string | null
  device_id?: string | null
  label?: string | null
  expires_at?: string | null
  native_protocol_version?: number
  min_ios_version?: string
  mac_version?: string
  incompatible?: ProtocolIncompatibility
}

export type RemoteSessionInfo = RemoteSessionState

export type MacCapabilitiesStatus =
  | 'ok'
  | 'unreachable'
  | 'disabled'
  | 'mac_outdated'
  | 'app_outdated'

export interface MacCapabilitiesResult {
  status: MacCapabilitiesStatus
  remote_access_enabled?: boolean
  native_protocol_version?: number
  min_ios_version?: string
  mac_version?: string
}

const LOCAL_HOSTNAMES = new Set(['localhost', '127.0.0.1', '::1', '[::1]'])

export function isLikelyRemoteOrigin(): boolean {
  if (isNativeIos()) {
    return true
  }
  if (typeof window === 'undefined' || !window.location) {
    return false
  }
  const hostname = (window.location.hostname || '').toLowerCase()
  const port = String(window.location.port || '')
  if (port === '8010') {
    return true
  }
  if (!hostname || LOCAL_HOSTNAMES.has(hostname)) {
    return false
  }
  return true
}

export function remoteCsrfHeaders(): Record<string, string> {
  const token = getRemoteCsrfToken()
  return token ? { 'X-YourOS-CSRF': token } : {}
}

let inMemoryCsrfToken: string | null = null
let storageWriteSucceeded = false
let remoteSessionActive = false

export function setRemoteSessionActive(active: boolean): void {
  remoteSessionActive = active
}

export function isRemoteSessionActive(): boolean {
  return remoteSessionActive
}

export function setRemoteCsrfToken(token: string | null | undefined): void {
  const normalized = typeof token === 'string' && token.trim().length > 0 ? token.trim() : null
  inMemoryCsrfToken = normalized
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      if (normalized) {
        window.sessionStorage.setItem(REMOTE_CSRF_STORAGE_KEY, normalized)
      } else {
        window.sessionStorage.removeItem(REMOTE_CSRF_STORAGE_KEY)
      }
      storageWriteSucceeded = true
    }
  } catch {
    storageWriteSucceeded = false
  }
}

export function getRemoteCsrfToken(): string | null {
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      const stored = window.sessionStorage.getItem(REMOTE_CSRF_STORAGE_KEY)
      if (stored && stored.trim().length > 0) {
        inMemoryCsrfToken = stored.trim()
        storageWriteSucceeded = true
        return inMemoryCsrfToken
      }
      // If a previous write succeeded in sessionStorage and the key is now gone
      // (for example after sessionStorage.clear() or clearRemoteSessionData()),
      // treat the token as cleared instead of returning a stale in-memory value.
      if (storageWriteSucceeded) {
        inMemoryCsrfToken = null
        return null
      }
    }
  } catch {
    // Private browsing or restricted storage: fall back to in-memory cache.
  }
  return inMemoryCsrfToken
}

export function clearRemoteCsrfToken(): void {
  inMemoryCsrfToken = null
  remoteSessionActive = false
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      window.sessionStorage.removeItem(REMOTE_CSRF_STORAGE_KEY)
      storageWriteSucceeded = true
    }
  } catch {
    storageWriteSucceeded = false
  }
}

function parseSemverTuple(version: string): [number, number, number] | null {
  if (typeof version !== 'string') return null
  const core = version.trim().replace(/^[vV]/, '').split(/[-+]/)[0]
  if (!core) return null
  const parts = core.split('.')
  if (parts.length === 0 || parts.length > 3) return null
  const nums: number[] = []
  for (const part of parts) {
    if (!/^\d+$/.test(part)) return null
    nums.push(Number.parseInt(part, 10))
  }
  return [nums[0] ?? 0, nums[1] ?? 0, nums[2] ?? 0]
}

export function isVersionOlder(current: string, minimum: string): boolean {
  const cur = parseSemverTuple(current)
  const min = parseSemverTuple(minimum)
  if (!cur || !min) return false
  for (let i = 0; i < 3; i += 1) {
    if (cur[i] !== min[i]) {
      return cur[i] < min[i]
    }
  }
  return false
}

function evaluateProtocolCompatibility(
  nativeProtocolVersion: unknown,
  minIosVersion?: unknown,
): ProtocolIncompatibility {
  if (
    typeof nativeProtocolVersion !== 'number' ||
    !Number.isFinite(nativeProtocolVersion) ||
    nativeProtocolVersion < MIN_MAC_PROTOCOL_VERSION
  ) {
    return 'mac_outdated'
  }
  if (nativeProtocolVersion > IOS_PROTOCOL_VERSION) {
    return 'app_outdated'
  }
  if (
    typeof minIosVersion === 'string' &&
    minIosVersion.trim().length > 0 &&
    isVersionOlder(IOS_APP_VERSION, minIosVersion)
  ) {
    return 'app_outdated'
  }
  return null
}

export async function fetchRemoteSession(timeoutMs = 10000): Promise<RemoteSessionState | null> {
  if (isDemoMode()) {
    return {
      is_remote: true,
      remote: true,
      authenticated: true,
      paired: true,
      enabled: true,
      permission: 'control',
      label: 'Demo Mac',
      native_protocol_version: IOS_PROTOCOL_VERSION,
      incompatible: null,
    }
  }

  if (isNativeIos() && !getServerOrigin()) {
    return {
      is_remote: true,
      remote: true,
      authenticated: false,
      paired: false,
      enabled: true,
      unconfigured: true,
    }
  }

  const remoteErrorFallback = (): RemoteSessionState | null =>
    isLikelyRemoteOrigin()
      ? {
          is_remote: true,
          remote: true,
          authenticated: false,
          paired: false,
          enabled: true,
          connection_error: true,
        }
      : null

  if (typeof fetch !== 'function') {
    return null
  }
  const epoch = getSessionEpoch()
  const sessionSignal = getSessionAbortSignal()
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null
  try {
    const res = await apiFetch('/api/remote-access/session', {
      method: 'GET',
      signal: controller?.signal,
      skipAuth: false,
    })
    if (!res.ok) {
      return remoteErrorFallback()
    }
    const raw = (await raceWithSessionSignal(
      res.json() as Promise<RemoteSessionState>,
      sessionSignal,
      epoch,
    ))
    if (getSessionEpoch() !== epoch) {
      return remoteErrorFallback()
    }
    if (!raw || typeof raw !== 'object') {
      return remoteErrorFallback()
    }
    const isRemote = isNativeIos() || Boolean(raw.is_remote ?? raw.remote)
    const isAuthenticated = Boolean(raw.authenticated ?? raw.paired)
    const incompatible: ProtocolIncompatibility = isRemote
      ? evaluateProtocolCompatibility(raw.native_protocol_version, raw.min_ios_version)
      : (typeof raw.native_protocol_version === 'number' &&
            raw.native_protocol_version > IOS_PROTOCOL_VERSION) ||
          (typeof raw.min_ios_version === 'string' &&
            raw.min_ios_version.trim().length > 0 &&
            isVersionOlder(IOS_APP_VERSION, raw.min_ios_version))
        ? 'app_outdated'
        : null

    const data: RemoteSessionState = {
      ...raw,
      is_remote: isRemote,
      remote: isRemote,
      authenticated: isAuthenticated,
      paired: isAuthenticated,
      incompatible,
    }

    if (typeof data.csrf_token === 'string' && data.csrf_token.trim().length > 0) {
      setRemoteCsrfToken(data.csrf_token)
    } else if (data.is_remote && !data.authenticated) {
      clearRemoteCsrfToken()
    }
    if (data.is_remote) {
      setRemoteSessionActive(Boolean(data.authenticated))
    }
    return data
  } catch {
    return remoteErrorFallback()
  } finally {
    if (timer !== null) {
      clearTimeout(timer)
    }
  }
}

export async function fetchMacCapabilities(
  origin: string,
  timeoutMs = 8000,
): Promise<MacCapabilitiesResult> {
  const normalizedOrigin = typeof origin === 'string' ? origin.trim().replace(/\/+$/, '') : ''
  if (!normalizedOrigin || typeof fetch !== 'function') {
    return { status: 'unreachable' }
  }

  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null
  try {
    const res = await fetch(`${normalizedOrigin}/api/remote-access/capabilities`, {
      method: 'GET',
      credentials: 'omit',
      redirect: 'error',
      signal: controller?.signal,
    })

    if (res.status === 403) {
      return { status: 'disabled', remote_access_enabled: false }
    }
    if (res.status === 404) {
      return { status: 'mac_outdated' }
    }
    if (!res.ok) {
      return { status: 'unreachable' }
    }

    let raw: Record<string, unknown> | null = null
    try {
      const parsed = await res.json()
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        raw = parsed as Record<string, unknown>
      }
    } catch {
      raw = null
    }

    if (!raw) {
      return { status: 'mac_outdated' }
    }

    const remoteAccessEnabled =
      typeof raw.remote_access_enabled === 'boolean' ? raw.remote_access_enabled : true
    const nativeProtocolVersion =
      typeof raw.native_protocol_version === 'number' && Number.isFinite(raw.native_protocol_version)
        ? raw.native_protocol_version
        : undefined
    const minIosVersion =
      typeof raw.min_ios_version === 'string' ? raw.min_ios_version : undefined
    const macVersion =
      typeof raw.mac_version === 'string' ? raw.mac_version : undefined

    if (!remoteAccessEnabled) {
      return {
        status: 'disabled',
        remote_access_enabled: false,
        native_protocol_version: nativeProtocolVersion,
        min_ios_version: minIosVersion,
        mac_version: macVersion,
      }
    }

    const incompatibility = evaluateProtocolCompatibility(nativeProtocolVersion, minIosVersion)
    if (incompatibility) {
      return {
        status: incompatibility,
        remote_access_enabled: true,
        native_protocol_version: nativeProtocolVersion,
        min_ios_version: minIosVersion,
        mac_version: macVersion,
      }
    }

    return {
      status: 'ok',
      remote_access_enabled: true,
      native_protocol_version: nativeProtocolVersion,
      min_ios_version: minIosVersion,
      mac_version: macVersion,
    }
  } catch {
    return { status: 'unreachable' }
  } finally {
    if (timer !== null) {
      clearTimeout(timer)
    }
  }
}
