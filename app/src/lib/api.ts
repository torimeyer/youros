import { bumpAgents, bumpTasks, bumpSpecs, bumpCalendar } from './sidebarBus'
import { recordSettingsWriteStart, recordSettingsWriteSettled } from './settingsWriteBarrier'
import {
  apiFetch,
  buildFetchHeaders,
  createAbortError,
  getRemoteCsrfToken,
  isAbortError,
  isNonSession401Path,
  isRemoteSessionActive,
  isWebRemoteAuthFallbackMessage,
  triggerRemoteSessionRevoked,
  _revocationHandledResponses,
  type ApiFetchInit,
} from './remoteCsrf'
import {
  getSessionAbortSignal,
  getSessionEpoch,
  isNativeIos,
} from './serverOrigin'

export { apiFetch, type ApiFetchInit }

import { privacyEpoch } from './privacyEpoch'

const BASE = '/api'

function sleepWithAbort(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) {
    return Promise.reject(createAbortError('Session changed'))
  }
  return new Promise<void>((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer)
      reject(createAbortError('Session changed'))
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

// Hard upper bound on how long any API call can hang before the UI
// treats it as a failure. A stuck fetch (proxy timeout, dropped socket,
// buggy server) must never pin a button in its "sending" state forever.
const REQUEST_TIMEOUT_MS = 30000

// Default transient retry policy for idempotent GET requests in the browser
// so brief backend restarts (unmarked proxy 502/504, restarting 503, or
// connection resets) self-heal without flashing empty states (→3109).
export const DEFAULT_GET_RETRIES = 4
export const DEFAULT_GET_RETRY_DELAY_MS = 350
const RESTARTING_HEADER = 'X-YourOS-Restarting'

const GATEWAY_RETRY_STATUSES = new Set([502, 504])

function isRunningUnderVitest(): boolean {
  const proc = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process
  return Boolean(proc?.env?.VITEST)
}

// Pure helper resolving the default retry count for an HTTP verb.
// Returns DEFAULT_GET_RETRIES (4) for GET outside Vitest, and 0 for mutating
// verbs or inside Vitest so unit tests that mock fetch errors or fake timers
// stay deterministic unless they opt in explicitly.
export function resolveDefaultRetries(
  method: string,
  isVitestEnv: boolean = isRunningUnderVitest(),
): number {
  if (isVitestEnv) return 0
  return method.toUpperCase() === 'GET' ? DEFAULT_GET_RETRIES : 0
}

// Options for api.get (and other verbs). Pass retryOn502 > 0 to silently
// retry on 502/504, restarting 503, and network errors (e.g. during backend warmup).
// retryDelayMs controls the wait between attempts.
// timeoutMs overrides the global REQUEST_TIMEOUT_MS for a single call:
// useful for hydration paths where a fast fallback is preferable to a
// 30-second hang.
// retryOnTimeout opts into retrying ApiTimeoutError (off by default so a
// hung backend does not block a GET across multiple 30-second timeouts).
// headers adds custom request headers merged with the default Content-Type.
export interface RequestOptions {
  retryOn502?: number
  retryDelayMs?: number
  timeoutMs?: number
  retryOnTimeout?: boolean
  headers?: HeadersInit
}

// Custom error that preserves the parsed JSON detail and response headers
// from FastAPI responses so callers and retry logic can inspect things like
// err.response.data.detail.api_not_enabled or X-YourOS-Restarting.
export class ApiError extends Error {
  status: number
  readonly headers?: Headers
  response: { status: number; data: { detail?: unknown } }
  constructor(status: number, text: string, headers?: Headers) {
    let parsed: { detail?: unknown } = { detail: text }
    try {
      parsed = JSON.parse(text)
    } catch {
      // Not JSON, keep the raw text as the detail.
    }
    const message =
      typeof parsed.detail === 'string'
        ? parsed.detail
        : typeof parsed.detail === 'object' && parsed.detail && 'message' in parsed.detail
          ? String((parsed.detail as { message: unknown }).message)
          : text || `HTTP ${status}`
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.headers = headers
    this.response = { status, data: parsed }
  }
}

// Raised when a request exceeds REQUEST_TIMEOUT_MS. UI code can catch
// this specifically to tell the user the server did not respond in
// time, instead of showing a generic network error.
export class ApiTimeoutError extends Error {
  timeoutMs: number
  constructor(timeoutMs: number) {
    super(`Request timed out after ${timeoutMs} ms`)
    this.name = 'ApiTimeoutError'
    this.timeoutMs = timeoutMs
  }
}

// Notify the sidebar bus after a successful write (POST / PUT / PATCH /
// DELETE) that targeted an agent or task endpoint. This lets the Agents
// and Tasks badges refetch within milliseconds of the change instead of
// waiting for the next poll tick.
function notifySidebarOnWrite(method: string, path: string): void {
  if (method === 'GET') return
  // Normalize: strip a leading slash and take the first path segment.
  const seg = path.replace(/^\/+/, '').split(/[/?#]/)[0]
  if (seg === 'agents') {
    bumpAgents()
    return
  }
  if (seg === 'tasks') {
    bumpTasks()
    // Some task mutations also spawn an agent (e.g. POST /tasks/:id/commit
    // runs an agent). Bumping agents too is cheap and covers those cases.
    bumpAgents()
    return
  }
  if (seg === 'specs') {
    bumpSpecs()
    return
  }
  // Any write against a calendar endpoint (event create, delete, sync)
  // refreshes every mounted Calendar subscriber. Covers the chat-driven
  // create_calendar_event path too, because the backend tool handler
  // calls the same POST /calendar/events route... except it does not.
  // The tool bypasses the HTTP layer and writes directly via
  // services.calendar.create_event, so ChatPanel also bumps manually
  // when it sees a successful create_calendar_event tool_result.
  if (seg === 'calendar') {
    bumpCalendar()
  }
}

// Strip an accidental /api prefix from path: BASE already contains /api.
// Logs a warning in dev so callers can fix their paths at the source.
function normalizePath(path: string): string {
  if (path.startsWith('/api/') || path === '/api') {
    if (typeof import.meta !== 'undefined' && (import.meta as any).env?.DEV) {
      console.warn(`[api] Path "${path}" starts with /api which is already in BASE. Remove the /api prefix.`)
    }
    return path.slice(4)
  }
  return path
}

function isRestarting503(err: ApiError): boolean {
  if (err.status !== 503) return false
  if (!err.headers || typeof err.headers.get !== 'function') return false
  return err.headers.get(RESTARTING_HEADER)?.trim() === '1'
}

function isRetryableError(err: unknown, retryOnTimeout: boolean): boolean {
  if (err instanceof ApiError) {
    return GATEWAY_RETRY_STATUSES.has(err.status) || isRestarting503(err)
  }
  if (err instanceof TypeError) return true
  if (err instanceof ApiTimeoutError) return retryOnTimeout
  return false
}

function raceBodyReadWithAbort<T>(
  promise: Promise<T>,
  sessionSignal: AbortSignal,
  timeoutSignal: AbortSignal,
  epoch: number,
): Promise<T> {
  if (getSessionEpoch() !== epoch || sessionSignal.aborted) {
    return Promise.reject(createAbortError('Session changed'))
  }
  if (timeoutSignal.aborted) {
    return Promise.reject(createAbortError('The operation was aborted.'))
  }
  return new Promise<T>((resolve, reject) => {
    const cleanup = () => {
      sessionSignal.removeEventListener('abort', onSessionAbort)
      timeoutSignal.removeEventListener('abort', onTimeoutAbort)
    }
    const onSessionAbort = () => {
      cleanup()
      reject(createAbortError('Session changed'))
    }
    const onTimeoutAbort = () => {
      cleanup()
      reject(createAbortError('The operation was aborted.'))
    }
    sessionSignal.addEventListener('abort', onSessionAbort, { once: true })
    timeoutSignal.addEventListener('abort', onTimeoutAbort, { once: true })

    promise.then(
      (value) => {
        cleanup()
        if (getSessionEpoch() !== epoch) {
          reject(createAbortError('Session changed'))
          return
        }
        resolve(value)
      },
      (err) => {
        cleanup()
        if (getSessionEpoch() !== epoch) {
          reject(createAbortError('Session changed'))
          return
        }
        reject(err)
      },
    )
  })
}

async function requestOnce<T>(
  method: string,
  path: string,
  body?: unknown,
  timeoutMs = REQUEST_TIMEOUT_MS,
  customHeaders?: HeadersInit,
  epoch = getSessionEpoch(),
  sessionSignal = getSessionAbortSignal(),
): Promise<T> {
  const controller = new AbortController()
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs)
  const normalizedPath = normalizePath(path)
  const apiPath = `${BASE}${normalizedPath}`
  const serializedBody = body ? JSON.stringify(body) : undefined
  const mergedHeaders = buildFetchHeaders(method, serializedBody, customHeaders, {
    isNative: false,
    defaultJsonContentType: true,
  })

  let revokedByThisResponse = false
  try {
    const res = await apiFetch(apiPath, {
      method,
      headers: mergedHeaders,
      body: serializedBody,
      signal: controller.signal,
      credentials: 'include',
    })
    revokedByThisResponse = _revocationHandledResponses.has(res)
    if (!revokedByThisResponse && getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    if (!res.ok) {
      const text = revokedByThisResponse
        ? await res.text()
        : await raceBodyReadWithAbort(
            res.text(),
            sessionSignal,
            controller.signal,
            epoch,
          )
      if (!revokedByThisResponse && getSessionEpoch() !== epoch) {
        throw createAbortError('Session changed')
      }
      const apiErr = new ApiError(res.status, text, res.headers)
      if (
        res.status === 401 &&
        !isNativeIos() &&
        !revokedByThisResponse &&
        !isNonSession401Path(apiPath) &&
        (isRemoteSessionActive() || Boolean(getRemoteCsrfToken())) &&
        isWebRemoteAuthFallbackMessage(apiErr.message)
      ) {
        if (getSessionEpoch() !== epoch) {
          throw createAbortError('Session changed')
        }
        revokedByThisResponse = true
        triggerRemoteSessionRevoked(apiErr.message)
      }
      throw apiErr
    }
    if (res.status === 204) {
      if (getSessionEpoch() !== epoch) {
        throw createAbortError('Session changed')
      }
      notifySidebarOnWrite(method, normalizedPath)
      return undefined as T
    }
    const data = await raceBodyReadWithAbort<T>(
      res.json(),
      sessionSignal,
      controller.signal,
      epoch,
    )
    if (getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    notifySidebarOnWrite(method, normalizedPath)
    return data
  } catch (err) {
    // If the user switched Macs while this request or body read was in flight,
    // propagate an AbortError directly so callers discard it and request() never retries.
    // When this 401 response itself triggered session revocation, surface the ApiError.
    if (!revokedByThisResponse && getSessionEpoch() !== epoch) {
      throw isAbortError(err) ? err : createAbortError('Session changed')
    }
    // AbortController.abort() causes fetch to reject with a DOMException
    // whose name is "AbortError". Convert it to our own typed error so
    // the UI can detect timeouts specifically and surface plain language.
    if (isAbortError(err)) {
      throw new ApiTimeoutError(timeoutMs)
    }
    throw err
  } finally {
    clearTimeout(timeoutId)
  }
}

/** An answer that was asked for before Demo Mode or another computer never reaches the screen after it. */
async function request<T>(method: string, path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
  const asked = privacyEpoch()
  try {
    const answer = await requestWithRetries<T>(method, path, body, options)
    if (privacyEpoch() === asked) return answer
  } catch (err) {
    if (privacyEpoch() === asked) throw err
  }
  throw createAbortError('Session changed')
}

async function requestWithRetries<T>(method: string, path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
  const maxRetries =
    options.retryOn502 !== undefined ? options.retryOn502 : resolveDefaultRetries(method)
  const baseDelay =
    options.retryDelayMs !== undefined ? options.retryDelayMs : DEFAULT_GET_RETRY_DELAY_MS
  const timeoutMs = options.timeoutMs ?? REQUEST_TIMEOUT_MS
  const retryOnTimeout = Boolean(options.retryOnTimeout)
  const epoch = getSessionEpoch()
  const sessionSignal = getSessionAbortSignal()
  let lastErr: unknown
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    if (getSessionEpoch() !== epoch) {
      throw createAbortError('Session changed')
    }
    if (attempt > 0 && options.retryDelayMs !== 0) {
      const delay = attempt === 1 ? baseDelay : Math.min(baseDelay * attempt, 1200)
      await sleepWithAbort(delay, sessionSignal)
      if (getSessionEpoch() !== epoch) {
        throw createAbortError('Session changed')
      }
    }
    try {
      return await requestOnce<T>(
        method,
        path,
        body,
        timeoutMs,
        options.headers,
        epoch,
        sessionSignal,
      )
    } catch (err) {
      lastErr = err
      if (err instanceof ApiError && err.status === 401) {
        throw err
      }
      if (getSessionEpoch() !== epoch) {
        throw isAbortError(err) ? err : createAbortError('Session changed')
      }
      // Only retry transient failures: unmarked proxy 502/504, 503 with
      // X-YourOS-Restarting: 1, raw network errors, and opt-in timeouts.
      // Intentional HTTP errors (4xx, 500, permanent 503) and default GET
      // timeouts throw immediately on attempt 1 (→2777, →3109).
      if (!isRetryableError(err, retryOnTimeout) || attempt >= maxRetries) throw err
    }
  }
  throw lastErr
}

// Per-attempt timeout for settings saves; see patchWithSettingsBarrier.
const SETTINGS_SAVE_TIMEOUT_MS = 5000

// →2777: every PATCH /settings records its keys with the write barrier so
// a settings fetch that raced the save cannot overwrite the newer local
// value. Recording lives here, at the single chokepoint every caller
// (store setters, Settings handlers, wizard) already goes through.
function patchWithSettingsBarrier<T>(path: string, body: unknown, options?: RequestOptions): Promise<T> {
  const normalized = normalizePath(path)
  if (
    (normalized !== '/settings' && !normalized.startsWith('/settings?')) ||
    !body ||
    typeof body !== 'object'
  ) {
    return request<T>('PATCH', normalized, body, options)
  }
  const keys = Object.keys(body as Record<string, unknown>)
  recordSettingsWriteStart(keys)
  // Short per-attempt timeout: a hung save gives up after 5s and retries
  // on a fresh connection instead of eating the full default timeout
  // before anyone notices (→2777).
  // Never resend a request that may be waiting for a native approval.
  const sensitive = (value: unknown): boolean => Boolean(value && typeof value === 'object' &&
    Object.entries(value).some(([key, child]) =>
      /api[_-]?key|secret|token|password|credential|private[_-]?key|mcp_servers|review_gate_/i.test(key) || sensitive(child)))
  const needsApproval = sensitive(body)
  const req = request<T>('PATCH', normalized, body, needsApproval ? {
    ...options, retryOn502: 0, timeoutMs: REQUEST_TIMEOUT_MS, retryOnTimeout: false,
  } : {
    retryOn502: 2,
    retryDelayMs: 300,
    timeoutMs: SETTINGS_SAVE_TIMEOUT_MS,
    retryOnTimeout: true,
    ...options,
  })
  const settle = () => recordSettingsWriteSettled(keys)
  req.then(settle, settle)
  return req
}

export const api = {
  get: <T>(path: string, options?: RequestOptions) => request<T>('GET', path, undefined, options),
  post: <T>(path: string, body?: unknown, options?: RequestOptions) => request<T>('POST', path, body, options),
  put: <T>(path: string, body: unknown, options?: RequestOptions) => request<T>('PUT', path, body, options),
  patch: <T>(path: string, body: unknown, options?: RequestOptions) => patchWithSettingsBarrier<T>(path, body, options),
  delete: <T>(path: string, options?: RequestOptions) => request<T>('DELETE', path, undefined, options),
}
