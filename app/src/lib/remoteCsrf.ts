export const REMOTE_CSRF_STORAGE_KEY = 'youros_remote_csrf'
export const REMOTE_REVOKED_EVENT = 'youros:remote-revoked'

export interface RemoteSessionState {
  is_remote?: boolean
  authenticated: boolean
  enabled?: boolean
  connection_error?: boolean
  csrf_token?: string | null
  permission?: 'view' | 'interact' | 'control' | string | null
  device_id?: string | null
  label?: string | null
  expires_at?: string | null
}

const LOCAL_HOSTNAMES = new Set(['localhost', '127.0.0.1', '::1', '[::1]'])

export function isLikelyRemoteOrigin(): boolean {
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

export async function fetchRemoteSession(timeoutMs = 10000): Promise<RemoteSessionState | null> {
  const remoteErrorFallback = (): RemoteSessionState | null =>
    isLikelyRemoteOrigin()
      ? {
          is_remote: true,
          authenticated: false,
          enabled: true,
          connection_error: true,
        }
      : null

  if (typeof fetch !== 'function') {
    return null
  }
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null
  try {
    const res = await fetch('/api/remote-access/session', {
      method: 'GET',
      credentials: 'include',
      signal: controller?.signal,
    })
    if (!res.ok) {
      return remoteErrorFallback()
    }
    const data = (await res.json()) as RemoteSessionState
    if (!data || typeof data !== 'object') {
      return remoteErrorFallback()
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
