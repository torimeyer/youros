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

import {
  api,
  apiFetch,
  ApiError,
  ApiTimeoutError,
  DEFAULT_GET_RETRIES,
  DEFAULT_GET_RETRY_DELAY_MS,
  resolveDefaultRetries,
} from './api'
import { fetchedSettingsValueIsStale, resetSettingsWriteBarrier } from './settingsWriteBarrier'
import {
  bumpSessionEpoch,
  getNativeBearerToken,
  getServerOrigin,
  resetNativeAuthForTests,
  saveNativePairing,
} from './serverOrigin'
import {
  clearRemoteCsrfToken,
  REMOTE_REVOKED_EVENT,
  setRemoteCsrfToken,
  setRemoteSessionActive,
} from './remoteCsrf'
import { enterDemoMode, exitDemoMode } from './demoMode'

describe('api client', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  function mockFetch(body: unknown, ok = true, status = 200) {
    const fn = vi.fn().mockResolvedValue({
      ok,
      status,
      json: () => Promise.resolve(body),
      text: () => Promise.resolve(typeof body === 'string' ? body : JSON.stringify(body)),
    })
    global.fetch = fn
    return fn
  }

  describe('api.get', () => {
    it('calls fetch with correct URL and GET method', async () => {
      const fetchMock = mockFetch({ data: 'hello' })
      await api.get('/tasks')

      expect(fetchMock).toHaveBeenCalledWith(
        '/api/tasks',
        expect.objectContaining({
          method: 'GET',
          headers: undefined,
          body: undefined,
        }),
      )
    })

    it('returns parsed JSON response', async () => {
      mockFetch({ tasks: [{ id: '1', title: 'Test' }] })
      const result = await api.get<{ tasks: { id: string; title: string }[] }>('/tasks')

      expect(result).toEqual({ tasks: [{ id: '1', title: 'Test' }] })
    })

    it('does not send Content-Type header for GET requests', async () => {
      const fetchMock = mockFetch({})
      await api.get('/tasks')

      const callArgs = fetchMock.mock.calls[0][1]
      expect(callArgs.headers).toBeUndefined()
    })

    it('forwards custom headers on GET requests', async () => {
      const fetchMock = mockFetch({ ok: true })
      await api.get('/tasks', { headers: { 'X-YourOS-Confirm': '1' } })

      expect(fetchMock).toHaveBeenCalledWith(
        '/api/tasks',
        expect.objectContaining({
          method: 'GET',
          headers: { 'X-YourOS-Confirm': '1' },
        }),
      )
    })
  })

  describe('custom headers and ApiError headers', () => {
    it('merges custom headers with default Content-Type when sending a JSON body', async () => {
      const fetchMock = mockFetch({ ok: true })
      await api.post(
        '/secrets/trust-sign',
        { confirm: true },
        { headers: { 'X-YourOS-Confirm': '1' } },
      )

      expect(fetchMock).toHaveBeenCalledWith(
        '/api/secrets/trust-sign',
        expect.objectContaining({
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-YourOS-Confirm': '1',
          },
          body: JSON.stringify({ confirm: true }),
        }),
      )
    })

    it('accepts a Headers instance in RequestOptions.headers', async () => {
      const fetchMock = mockFetch({ ok: true })
      const headers = new Headers({ 'X-Custom-Trace': 'abc123' })
      await api.post('/tasks', { title: 'Test' }, { headers })

      const callHeaders = fetchMock.mock.calls[0][1].headers as Record<string, string>
      expect(callHeaders['Content-Type']).toBe('application/json')
      expect(callHeaders['x-custom-trace']).toBe('abc123')
    })

    it('preserves response headers on ApiError', async () => {
      const responseHeaders = new Headers({
        'X-YourOS-Restarting': '1',
        'Retry-After': '2',
      })
      global.fetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 503,
        headers: responseHeaders,
        text: () => Promise.resolve('Restarting'),
      }) as unknown as typeof fetch

      try {
        await api.get('/agents', { retryOn502: 0 })
        expect.fail('Expected ApiError to be thrown')
      } catch (err) {
        expect(err).toBeInstanceOf(ApiError)
        const apiErr = err as ApiError
        expect(apiErr.status).toBe(503)
        expect(apiErr.headers).toBe(responseHeaders)
        expect(apiErr.headers?.get('X-YourOS-Restarting')).toBe('1')
        expect(apiErr.headers?.get('Retry-After')).toBe('2')
      }
    })
  })

  describe('api.post', () => {
    it('sends body as JSON with correct Content-Type header', async () => {
      const fetchMock = mockFetch({ ok: true })
      const payload = { title: 'New task', priority: 'P1' }
      await api.post('/tasks', payload)

      expect(fetchMock).toHaveBeenCalledWith(
        '/api/tasks',
        expect.objectContaining({
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        }),
      )
    })

    it('sends POST without body when no body provided', async () => {
      const fetchMock = mockFetch({ ok: true })
      await api.post('/tasks/1/close')

      expect(fetchMock).toHaveBeenCalledWith(
        '/api/tasks/1/close',
        expect.objectContaining({
          method: 'POST',
          headers: undefined,
          body: undefined,
        }),
      )
    })

    it('returns parsed JSON response', async () => {
      mockFetch({ id: '42', title: 'Created' })
      const result = await api.post<{ id: string; title: string }>('/tasks', { title: 'Created' })

      expect(result).toEqual({ id: '42', title: 'Created' })
    })
  })

  describe('api.put', () => {
    it('sends body with PUT method', async () => {
      const fetchMock = mockFetch({ updated: true })
      const payload = { title: 'Updated task' }
      await api.put('/tasks/1', payload)

      expect(fetchMock).toHaveBeenCalledWith(
        '/api/tasks/1',
        expect.objectContaining({
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        }),
      )
    })
  })

  describe('api.patch', () => {
    it('sends body with PATCH method', async () => {
      const fetchMock = mockFetch({ patched: true })
      const payload = { status: 'closed' }
      await api.patch('/tasks/1', payload)

      expect(fetchMock).toHaveBeenCalledWith(
        '/api/tasks/1',
        expect.objectContaining({
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        }),
      )
    })
  })

  describe('sidebar bus notifications', () => {
    it('POST /agents/spawn bumps the agents bus so the sidebar refetches', async () => {
      mockFetch({ ok: true })
      const bus = await import('./sidebarBus')
      const listener = vi.fn()
      const off = bus.onAgentsChange(listener)
      try {
        await api.post('/agents/spawn', { name: 'x' })
        expect(listener).toHaveBeenCalledTimes(1)
      } finally {
        off()
      }
    })

    it('POST /tasks bumps the tasks bus so the sidebar refetches', async () => {
      mockFetch({ ok: true })
      const bus = await import('./sidebarBus')
      const listener = vi.fn()
      const off = bus.onTasksChange(listener)
      try {
        await api.post('/tasks', { title: 'hi' })
        expect(listener).toHaveBeenCalledTimes(1)
      } finally {
        off()
      }
    })

    it('GET /agents does NOT bump the bus (reads are not writes)', async () => {
      mockFetch({ active: [], agents: [] })
      const bus = await import('./sidebarBus')
      const listener = vi.fn()
      const off = bus.onAgentsChange(listener)
      try {
        await api.get('/agents')
        expect(listener).not.toHaveBeenCalled()
      } finally {
        off()
      }
    })

    it('unrelated endpoints do not bump either bus', async () => {
      mockFetch({ ok: true })
      const bus = await import('./sidebarBus')
      const aListener = vi.fn()
      const tListener = vi.fn()
      const offA = bus.onAgentsChange(aListener)
      const offT = bus.onTasksChange(tListener)
      try {
        await api.post('/settings', { theme: 'dark' })
        expect(aListener).not.toHaveBeenCalled()
        expect(tListener).not.toHaveBeenCalled()
      } finally {
        offA()
        offT()
      }
    })
  })

  describe('error handling', () => {
    it('throws on non-ok response', async () => {
      mockFetch('Not Found', false, 404)

      await expect(api.get('/nonexistent')).rejects.toThrow('Not Found')
    })

    it('throws with error text from response body', async () => {
      mockFetch('Internal Server Error', false, 500)

      await expect(api.post('/tasks', { title: 'fail' })).rejects.toThrow('Internal Server Error')
    })

    it('throws on 401 unauthorized', async () => {
      mockFetch('Unauthorized', false, 401)

      await expect(api.get('/secret')).rejects.toThrow('Unauthorized')
    })
  })

  describe('retryOn502 behavior', () => {
    it('retries once on 502 and returns the second response', async () => {
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        if (calls === 1) {
          return Promise.resolve({
            ok: false,
            status: 502,
            text: () => Promise.resolve('Bad Gateway'),
          })
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ ok: true }),
        })
      }) as unknown as typeof fetch

      const result = await api.get('/status/clock', { retryOn502: 1, retryDelayMs: 0 })
      expect(result).toEqual({ ok: true })
      expect(calls).toBe(2)
    })

    it('throws after exhausting all retries on persistent 502', async () => {
      global.fetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 502,
        text: () => Promise.resolve('Bad Gateway'),
      }) as unknown as typeof fetch

      await expect(api.get('/status/clock', { retryOn502: 2, retryDelayMs: 0 })).rejects.toThrow()
    })

    it('retries on network error (TypeError) and succeeds on retry', async () => {
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        if (calls === 1) return Promise.reject(new TypeError('Failed to fetch'))
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ up: true }),
        })
      }) as unknown as typeof fetch

      const result = await api.get('/status/clock', { retryOn502: 1, retryDelayMs: 0 })
      expect(result).toEqual({ up: true })
      expect(calls).toBe(2)
    })

    it('does NOT retry GET timeouts by default even when retryOn502 > 0 (→3109)', async () => {
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        return Promise.reject(new DOMException('The operation was aborted', 'AbortError'))
      }) as unknown as typeof fetch

      await expect(api.get('/status/clock', { retryOn502: 4, retryDelayMs: 0 })).rejects.toBeInstanceOf(
        ApiTimeoutError,
      )
      expect(calls).toBe(1)
    })

    it('retries when an attempt times out if retryOnTimeout is true (→2777, →3109)', async () => {
      // Callers that explicitly opt into retryOnTimeout still retry timed-out attempts.
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        if (calls === 1) return Promise.reject(new DOMException('The operation was aborted', 'AbortError'))
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ saved: true }),
        })
      }) as unknown as typeof fetch

      const result = await api.get('/status/clock', {
        retryOn502: 1,
        retryDelayMs: 0,
        retryOnTimeout: true,
      })
      expect(result).toEqual({ saved: true })
      expect(calls).toBe(2)
    })

    it.each([{ review_gate_enabled: false }, { review_gate_reviewer: 'gemini' }, { nested: { token: 'demo' } }])('does not repeat a sensitive settings approval on timeout %o', async (body) => {
      global.fetch = vi.fn().mockRejectedValue(new DOMException('Timed out', 'AbortError'))
      await expect(api.patch('/settings', body)).rejects.toBeInstanceOf(ApiTimeoutError)
      expect(global.fetch).toHaveBeenCalledTimes(1)
    })

    it('settings PATCH retries a timed-out save by default (→2777)', async () => {
      // The proven →2777 failure: the save hangs, aborts at the timeout,
      // and was previously lost with zero retries. A settings PATCH with
      // no explicit options must retry on its own.
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        if (calls === 1) return Promise.reject(new DOMException('The operation was aborted', 'AbortError'))
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ result: 'updated' }),
        })
      }) as unknown as typeof fetch

      const result = await api.patch('/settings', { os_name: 'timeout-retry-test' })
      expect(result).toEqual({ result: 'updated' })
      expect(calls).toBe(2)
    })

    it('does NOT retry on 401: intentional auth failures throw immediately', async () => {
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        return Promise.resolve({
          ok: false,
          status: 401,
          text: () => Promise.resolve('Unauthorized'),
        })
      }) as unknown as typeof fetch

      await expect(api.get('/secret', { retryOn502: 2, retryDelayMs: 0 })).rejects.toThrow('Unauthorized')
      expect(calls).toBe(1)
    })

    it('does NOT retry on 404: resource not found throws immediately', async () => {
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        return Promise.resolve({
          ok: false,
          status: 404,
          text: () => Promise.resolve('Not Found'),
        })
      }) as unknown as typeof fetch

      await expect(api.get('/missing', { retryOn502: 1, retryDelayMs: 0 })).rejects.toThrow('Not Found')
      expect(calls).toBe(1)
    })

    it('exports DEFAULT_GET_RETRIES = 4 and DEFAULT_GET_RETRY_DELAY_MS = 350 (→3109)', () => {
      expect(DEFAULT_GET_RETRIES).toBe(4)
      expect(DEFAULT_GET_RETRY_DELAY_MS).toBe(350)
    })

    it('resolveDefaultRetries returns 4 for GET outside Vitest, 0 for mutating verbs, and 0 inside Vitest (→3109)', () => {
      expect(resolveDefaultRetries('GET', false)).toBe(4)
      expect(resolveDefaultRetries('POST', false)).toBe(0)
      expect(resolveDefaultRetries('PUT', false)).toBe(0)
      expect(resolveDefaultRetries('PATCH', false)).toBe(0)
      expect(resolveDefaultRetries('DELETE', false)).toBe(0)
      expect(resolveDefaultRetries('GET', true)).toBe(0)
      // Inside the Vitest runner, default detection returns 0 so unit tests stay deterministic
      expect(resolveDefaultRetries('GET')).toBe(0)
    })

    it('applies default GET retries when VITEST is unset and respects explicit { retryOn502: 0 } opt-out (→3109)', async () => {
      const prevVitest = process.env.VITEST
      delete process.env.VITEST
      try {
        // 1. Default GET retries unmarked 502, restarting 503, and TypeError and recovers
        let getCalls = 0
        global.fetch = vi.fn().mockImplementation(() => {
          getCalls++
          if (getCalls === 1) {
            return Promise.resolve({
              ok: false,
              status: 502,
              text: () => Promise.resolve('Bad Gateway'),
            })
          }
          if (getCalls === 2) {
            return Promise.resolve({
              ok: false,
              status: 503,
              headers: new Headers({ 'X-YourOS-Restarting': '1' }),
              text: () => Promise.resolve('Service Unavailable'),
            })
          }
          if (getCalls === 3) {
            return Promise.reject(new TypeError('Failed to fetch'))
          }
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ agents: ['alive'] }),
          })
        }) as unknown as typeof fetch

        const recovered = await api.get('/agents', { retryDelayMs: 0 })
        expect(recovered).toEqual({ agents: ['alive'] })
        expect(getCalls).toBe(4)

        // 1b. Default GET does NOT retry timeouts in browser mode
        let timeoutCalls = 0
        global.fetch = vi.fn().mockImplementation(() => {
          timeoutCalls++
          return Promise.reject(new DOMException('The operation was aborted', 'AbortError'))
        }) as unknown as typeof fetch

        await expect(api.get('/slow', { retryDelayMs: 0 })).rejects.toBeInstanceOf(ApiTimeoutError)
        expect(timeoutCalls).toBe(1)

        // 1c. Default GET does NOT retry permanent 503 without X-YourOS-Restarting: 1
        let permanent503Calls = 0
        global.fetch = vi.fn().mockImplementation(() => {
          permanent503Calls++
          return Promise.resolve({
            ok: false,
            status: 503,
            headers: new Headers(),
            text: () => Promise.resolve('Contacts are only available on macOS'),
          })
        }) as unknown as typeof fetch

        await expect(api.get('/contacts', { retryDelayMs: 0 })).rejects.toThrow(
          'Contacts are only available on macOS',
        )
        expect(permanent503Calls).toBe(1)

        // 2. Explicit { retryOn502: 0 } opts out of default retries even in browser mode
        let optOutCalls = 0
        global.fetch = vi.fn().mockImplementation(() => {
          optOutCalls++
          return Promise.resolve({
            ok: false,
            status: 502,
            text: () => Promise.resolve('Bad Gateway'),
          })
        }) as unknown as typeof fetch

        await expect(api.get('/agents', { retryOn502: 0, retryDelayMs: 0 })).rejects.toThrow('Bad Gateway')
        expect(optOutCalls).toBe(1)

        // 3. POST does not retry by default in browser mode
        let postCalls = 0
        global.fetch = vi.fn().mockImplementation(() => {
          postCalls++
          return Promise.resolve({
            ok: false,
            status: 503,
            text: () => Promise.resolve('Service Unavailable'),
          })
        }) as unknown as typeof fetch

        await expect(api.post('/tasks', { title: 'no-retry' }, { retryDelayMs: 0 })).rejects.toThrow('Service Unavailable')
        expect(postCalls).toBe(1)
      } finally {
        if (prevVitest === undefined) {
          delete process.env.VITEST
        } else {
          process.env.VITEST = prevVitest
        }
      }
    })

    it('does NOT retry 503 without X-YourOS-Restarting: 1 header (→3109)', async () => {
      let unmarkedCalls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        unmarkedCalls++
        return Promise.resolve({
          ok: false,
          status: 503,
          headers: new Headers(),
          text: () => Promise.resolve('Contacts are only available on macOS'),
        })
      }) as unknown as typeof fetch

      await expect(api.get('/contacts', { retryOn502: 4, retryDelayMs: 0 })).rejects.toThrow(
        'Contacts are only available on macOS',
      )
      expect(unmarkedCalls).toBe(1)

      let wrongHeaderCalls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        wrongHeaderCalls++
        return Promise.resolve({
          ok: false,
          status: 503,
          headers: new Headers({ 'X-YourOS-Restarting': '0' }),
          text: () => Promise.resolve('Service Unavailable'),
        })
      }) as unknown as typeof fetch

      await expect(api.get('/contacts', { retryOn502: 4, retryDelayMs: 0 })).rejects.toThrow(
        'Service Unavailable',
      )
      expect(wrongHeaderCalls).toBe(1)
    })

    it('retries 503 with X-YourOS-Restarting: 1 and 504 responses and recovers just like 502 (→3109)', async () => {
      let calls503 = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls503++
        if (calls503 <= 2) {
          return Promise.resolve({
            ok: false,
            status: 503,
            headers: new Headers({ 'X-YourOS-Restarting': '1' }),
            text: () => Promise.resolve('Service Unavailable'),
          })
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ status: 'up-after-503' }),
        })
      }) as unknown as typeof fetch

      const res503 = await api.get('/tasks', { retryOn502: 4, retryDelayMs: 0 })
      expect(res503).toEqual({ status: 'up-after-503' })
      expect(calls503).toBe(3)

      let calls504 = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls504++
        if (calls504 === 1) {
          return Promise.resolve({
            ok: false,
            status: 504,
            text: () => Promise.resolve('Gateway Timeout'),
          })
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ status: 'up-after-504' }),
        })
      }) as unknown as typeof fetch

      const res504 = await api.get('/tasks', { retryOn502: 4, retryDelayMs: 0 })
      expect(res504).toEqual({ status: 'up-after-504' })
      expect(calls504).toBe(2)
    })

    it('never retries 500 or 4xx (400, 401, 403, 404, 409, 422) even when retryOn502: 4 is passed (→3109)', async () => {
      for (const status of [400, 401, 403, 404, 409, 422, 500]) {
        let calls = 0
        global.fetch = vi.fn().mockImplementation(() => {
          calls++
          return Promise.resolve({
            ok: false,
            status,
            text: () => Promise.resolve(`HTTP ${status}`),
          })
        }) as unknown as typeof fetch

        await expect(api.get('/non-retryable', { retryOn502: 4, retryDelayMs: 0 })).rejects.toThrow(`HTTP ${status}`)
        expect(calls).toBe(1)
      }
    })

    it('uses gentle progressive delay (350, 700, 1050, 1200ms) when retryDelayMs is not 0 (→3109)', async () => {
      vi.useFakeTimers()
      try {
        let calls = 0
        global.fetch = vi.fn().mockImplementation(() => {
          calls++
          if (calls <= 4) {
            return Promise.resolve({
              ok: false,
              status: 503,
              headers: new Headers({ 'X-YourOS-Restarting': '1' }),
              text: () => Promise.resolve('Restarting'),
            })
          }
          return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ ready: true }),
          })
        }) as unknown as typeof fetch

        const pending = api.get('/agents', { retryOn502: 4 })
        await vi.advanceTimersByTimeAsync(0)
        expect(calls).toBe(1)

        // Retry 1 waits 350ms
        await vi.advanceTimersByTimeAsync(349)
        expect(calls).toBe(1)
        await vi.advanceTimersByTimeAsync(1)
        expect(calls).toBe(2)

        // Retry 2 waits 700ms
        await vi.advanceTimersByTimeAsync(699)
        expect(calls).toBe(2)
        await vi.advanceTimersByTimeAsync(1)
        expect(calls).toBe(3)

        // Retry 3 waits 1050ms
        await vi.advanceTimersByTimeAsync(1049)
        expect(calls).toBe(3)
        await vi.advanceTimersByTimeAsync(1)
        expect(calls).toBe(4)

        // Retry 4 caps at 1200ms (Math.min(350 * 4, 1200))
        await vi.advanceTimersByTimeAsync(1199)
        expect(calls).toBe(4)
        await vi.advanceTimersByTimeAsync(1)
        expect(calls).toBe(5)

        await expect(pending).resolves.toEqual({ ready: true })
      } finally {
        vi.useRealTimers()
      }
    })
  })

  describe('abort and timeout behavior', () => {
    afterEach(() => {
      vi.useRealTimers()
    })

    it('passes an AbortSignal to fetch so hung requests can be cancelled', async () => {
      const fetchMock = mockFetch({ ok: true })
      await api.get('/tasks')

      const callArgs = fetchMock.mock.calls[0][1]
      expect(callArgs.signal).toBeDefined()
      expect(typeof callArgs.signal.aborted).toBe('boolean')
    })

    it('converts an AbortError from a timeout into ApiTimeoutError', async () => {
      // Simulate a fetch that rejects with an AbortError the way
      // fetch() does when AbortController.abort() fires.
      const abortError = new DOMException('The operation was aborted.', 'AbortError')
      global.fetch = vi.fn().mockRejectedValue(abortError) as unknown as typeof fetch

      await expect(api.get('/slow')).rejects.toBeInstanceOf(ApiTimeoutError)
    })

    it('still surfaces non-abort fetch errors unchanged', async () => {
      const networkError = new TypeError('Failed to fetch')
      global.fetch = vi.fn().mockRejectedValue(networkError) as unknown as typeof fetch

      await expect(api.get('/broken')).rejects.toBe(networkError)
    })
  })

  describe('settings write barrier (→2777)', () => {
    beforeEach(() => {
      resetSettingsWriteBarrier()
    })

    it('a PATCH /settings marks its keys stale for fetches that started before it settled', async () => {
      mockFetch({ ok: true })
      const started = Date.now()
      await api.patch('/settings', { os_name: 'newOS' })

      expect(fetchedSettingsValueIsStale('os_name', started)).toBe(true)
      expect(fetchedSettingsValueIsStale('os_name', Date.now() + 10_000)).toBe(false)
    })

    it('keys stay stale while the PATCH is still in flight', async () => {
      let resolveFetch: (v: unknown) => void = () => {}
      global.fetch = vi.fn().mockImplementation(
        () => new Promise((r) => { resolveFetch = r })
      ) as unknown as typeof fetch

      const req = api.patch('/settings', { os_name: 'newOS' })
      expect(fetchedSettingsValueIsStale('os_name', Date.now() + 10_000)).toBe(true)

      resolveFetch({
        ok: true,
        status: 200,
        json: () => Promise.resolve({}),
        text: () => Promise.resolve('{}'),
      })
      await req
    })

    it('a failed PATCH still marks the key, the save may have landed server-side', async () => {
      mockFetch('boom', false, 500)
      const started = Date.now()
      await expect(api.patch('/settings', { os_name: 'newOS' })).rejects.toBeInstanceOf(ApiError)

      expect(fetchedSettingsValueIsStale('os_name', started)).toBe(true)
      expect(fetchedSettingsValueIsStale('os_name', Date.now() + 10_000)).toBe(false)
    })

    it('PATCHes to other endpoints do not touch the barrier', async () => {
      mockFetch({ ok: true })
      await api.patch('/tasks/1', { title: 'x' })

      expect(fetchedSettingsValueIsStale('title', 0)).toBe(false)
    })

    it('settings PATCHes retry on 502 and settle fires once when retry succeeds (→2777)', async () => {
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        if (calls === 1) {
          return Promise.resolve({
            ok: false,
            status: 502,
            text: () => Promise.resolve('Bad Gateway'),
          })
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ ok: true }),
          text: () => Promise.resolve('{"ok":true}'),
        })
      }) as unknown as typeof fetch

      const started = Date.now()
      await api.patch('/settings', { os_name: 'retryOS' })

      // Two fetch calls: first 502, then 200
      expect(calls).toBe(2)
      // Barrier was settled: stale for fetches that started before the patch, clean for later ones
      expect(fetchedSettingsValueIsStale('os_name', started)).toBe(true)
      expect(fetchedSettingsValueIsStale('os_name', Date.now() + 10_000)).toBe(false)
    })

    it('normalizes /api/settings and /settings?... before applying the write barrier and 5s retry policy', async () => {
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls++
        if (calls === 1) {
          return Promise.reject(new DOMException('The operation was aborted', 'AbortError'))
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({ ok: true }),
          text: () => Promise.resolve('{"ok":true}'),
        })
      }) as unknown as typeof fetch

      const started = Date.now()
      await api.patch('/api/settings', { os_name: 'prefixedOS' })
      expect(calls).toBe(2)
      expect(fetchedSettingsValueIsStale('os_name', started)).toBe(true)

      mockFetch({ ok: true })
      const queryStarted = Date.now()
      await api.patch('/settings?source=wizard', { onboarded: true })
      expect(fetchedSettingsValueIsStale('onboarded', queryStarted)).toBe(true)
    })
  })

  describe('apiFetch native iOS, Demo Mode, 401 revocation, and Mac-switch isolation', () => {
    beforeEach(() => {
      exitDemoMode()
      resetNativeAuthForTests()
      clearRemoteCsrfToken()
      setRemoteSessionActive(false)
      capMock.isNativePlatform = false
      capMock.keychainStore.clear()
      capMock.keychainDeleteSpy.mockClear()
    })

    afterEach(() => {
      exitDemoMode()
      resetNativeAuthForTests()
      clearRemoteCsrfToken()
      setRemoteSessionActive(false)
      capMock.isNativePlatform = false
      capMock.keychainStore.clear()
      vi.restoreAllMocks()
    })

    async function enableNativePairing(
      origin = 'https://mac-a.tail123.ts.net',
      token = 'secret-bearer-token',
    ) {
      capMock.isNativePlatform = true
      await saveNativePairing(origin, token)
    }

    it('uses credentials omit, redirect error, and Bearer header on native iOS', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'tok-ios-1')
      setRemoteCsrfToken('csrf-ios-1')
      const fetchMock = mockFetch({ ok: true })

      await apiFetch('/api/tasks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'From iOS' }),
      })

      expect(fetchMock).toHaveBeenCalledWith(
        'https://mac-a.tail123.ts.net/api/tasks',
        expect.objectContaining({
          method: 'POST',
          credentials: 'omit',
          redirect: 'error',
          headers: expect.objectContaining({
            Authorization: 'Bearer tok-ios-1',
            'X-YourOS-CSRF': 'csrf-ios-1',
            'Content-Type': 'application/json',
          }),
        }),
      )
    })

    it('omits Bearer header on native iOS when skipAuth is true', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'tok-ios-1')
      const fetchMock = mockFetch({ authenticated: true })

      await apiFetch('/api/remote-access/pair', {
        method: 'POST',
        skipAuth: true,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: '123456', client_type: 'native' }),
      })

      const callInit = fetchMock.mock.calls[0][1] as RequestInit
      expect(callInit.credentials).toBe('omit')
      expect(callInit.redirect).toBe('error')
      expect((callInit.headers as Record<string, string>)['Authorization']).toBeUndefined()
    })

    it('preserves FormData body without forcing Content-Type, preserves X-YourOS-Confirm, Blob, and AbortSignal', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'tok-ios-2')
      let capturedSignal: AbortSignal | undefined
      const fetchMock = vi.fn().mockImplementation((_url: string, init: RequestInit) => {
        capturedSignal = init.signal as AbortSignal
        return Promise.resolve(
          new Response('export,csv\n1,2', { status: 200, headers: { 'Content-Type': 'text/csv' } }),
        )
      })
      global.fetch = fetchMock as unknown as typeof fetch

      const form = new FormData()
      form.append('file', new Blob(['hello'], { type: 'text/plain' }), 'notes.txt')
      const callerController = new AbortController()

      const res = await apiFetch('/api/agents/templates/t1/upload', {
        method: 'POST',
        headers: { 'X-YourOS-Confirm': '1' },
        body: form,
        signal: callerController.signal,
      })

      const [, callInit] = fetchMock.mock.calls[0]
      expect(callInit.body).toBe(form)
      expect((callInit.headers as Record<string, string>)['Content-Type']).toBeUndefined()
      expect((callInit.headers as Record<string, string>)['X-YourOS-Confirm']).toBe('1')
      expect((callInit.headers as Record<string, string>)['Authorization']).toBe('Bearer tok-ios-2')
      expect(capturedSignal).toBeDefined()
      expect(capturedSignal?.aborted).toBe(false)
      const blob = await res.blob()
      expect(blob.size).toBeGreaterThan(0)
      expect(blob.type).toContain('text/csv')
    })

    it('delegates directly to Demo Mode fixtures with zero real network calls', async () => {
      enterDemoMode()
      const fetchSpy = vi.fn()
      global.fetch = fetchSpy as unknown as typeof fetch

      const res = await apiFetch('/api/tasks')
      expect(res.ok).toBe(true)
      const data = await res.json()
      expect(Array.isArray(data.tasks)).toBe(true)
      expect(fetchSpy).not.toHaveBeenCalled()
    })

    it('preserves active Keychain session on Calendar 401, Slack 401, and invalid pairing code 401', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'live-token')
      const revokedListener = vi.fn()
      window.addEventListener(REMOTE_REVOKED_EVENT, revokedListener)

      try {
        const cases = [
          { path: '/api/calendar/events', detail: 'Google Calendar token expired' },
          { path: '/api/slack/channels', detail: 'Slack unauthorized' },
          { path: '/api/remote-access/pair', detail: 'Invalid pairing code' },
        ]
        for (const c of cases) {
          global.fetch = vi.fn().mockResolvedValue(
            new Response(JSON.stringify({ detail: c.detail }), {
              status: 401,
              headers: { 'Content-Type': 'application/json' },
            }),
          ) as unknown as typeof fetch

          const res = await apiFetch(c.path)
          expect(res.status).toBe(401)
          expect(getNativeBearerToken()).toBe('live-token')
          expect(getServerOrigin()).toBe('https://mac-a.tail123.ts.net')
          expect(revokedListener).not.toHaveBeenCalled()
        }
      } finally {
        window.removeEventListener(REMOTE_REVOKED_EVENT, revokedListener)
      }
    })

    it('wipes Keychain and dispatches REMOTE_REVOKED_EVENT on X-YourOS-Remote-Auth-Error header 401', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'revoked-token')
      const revokedListener = vi.fn()
      window.addEventListener(REMOTE_REVOKED_EVENT, revokedListener)

      try {
        global.fetch = vi.fn().mockResolvedValue(
          new Response(JSON.stringify({ detail: 'Authentication required' }), {
            status: 401,
            headers: {
              'Content-Type': 'application/json',
              'X-YourOS-Remote-Auth-Error': 'invalid_session',
            },
          }),
        ) as unknown as typeof fetch

        await expect(api.get('/tasks')).rejects.toBeInstanceOf(ApiError)
        await vi.waitFor(() => {
          expect(getNativeBearerToken()).toBeNull()
          expect(getServerOrigin()).toBeNull()
        })
        expect(capMock.keychainDeleteSpy).toHaveBeenCalled()
        expect(capMock.keychainStore.size).toBe(0)
        expect(revokedListener).toHaveBeenCalledTimes(1)
      } finally {
        window.removeEventListener(REMOTE_REVOKED_EVENT, revokedListener)
      }
    })

    it('wipes Keychain and dispatches REMOTE_REVOKED_EVENT on JSON code remote_session_invalid 401', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'revoked-token-2')
      const revokedListener = vi.fn()
      window.addEventListener(REMOTE_REVOKED_EVENT, revokedListener)

      try {
        global.fetch = vi.fn().mockResolvedValue(
          new Response(
            JSON.stringify({ detail: 'Session revoked', code: 'remote_session_invalid' }),
            {
              status: 401,
              headers: { 'Content-Type': 'application/json' },
            },
          ),
        ) as unknown as typeof fetch

        const res = await apiFetch('/api/tasks')
        expect(res.status).toBe(401)
        // Caller can still read body because apiFetch inspected res.clone()
        expect(await res.json()).toEqual({
          detail: 'Session revoked',
          code: 'remote_session_invalid',
        })
        await vi.waitFor(() => {
          expect(getNativeBearerToken()).toBeNull()
        })
        expect(revokedListener).toHaveBeenCalledTimes(1)
      } finally {
        window.removeEventListener(REMOTE_REVOKED_EVENT, revokedListener)
      }
    })

    it('rejects a delayed Mac A response after switching to Mac B (bumpSessionEpoch)', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'tok-mac-a')
      let resolveMacA!: (res: Response) => void
      let macASignal: AbortSignal | undefined

      global.fetch = vi.fn().mockImplementation((_url: string, init: RequestInit) => {
        macASignal = init.signal as AbortSignal
        return new Promise<Response>((resolve) => {
          resolveMacA = resolve
        })
      }) as unknown as typeof fetch

      const macARequest = apiFetch('/api/tasks')
      expect(macASignal?.aborted).toBe(false)

      // Switch to Mac B: session epoch increments and Mac A signal aborts.
      bumpSessionEpoch()
      expect(macASignal?.aborted).toBe(true)

      // Even if Mac A's mock promise resolves late anyway, apiFetch MUST reject it.
      resolveMacA(
        new Response(JSON.stringify({ tasks: [{ id: 'stale-mac-a' }] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )

      await expect(macARequest).rejects.toMatchObject({ name: 'AbortError' })
    })

    it('cancels queued api.get retries immediately when switching Macs', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'tok-mac-a')
      let calls = 0
      global.fetch = vi.fn().mockImplementation(() => {
        calls += 1
        return Promise.resolve(
          new Response('Bad Gateway', { status: 502 }),
        )
      }) as unknown as typeof fetch

      const req = api.get('/tasks', { retryOn502: 3, retryDelayMs: 500 })
      // Wait for first attempt to settle into retry sleep
      await new Promise((r) => setTimeout(r, 20))
      expect(calls).toBe(1)

      // Switch to Mac B while waiting to retry
      bumpSessionEpoch()

      await expect(req).rejects.toMatchObject({ name: 'AbortError' })
      expect(calls).toBe(1)
    })

    it('aborts and discards a delayed Mac A JSON body when switching to Mac B mid-body-read', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'tok-mac-a')
      let resolveJson!: (val: unknown) => void
      global.fetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        headers: new Headers({ 'Content-Type': 'application/json' }),
        json: () =>
          new Promise((resolve) => {
            resolveJson = resolve
          }),
        text: () => Promise.resolve('{}'),
      }) as unknown as typeof fetch

      const bus = await import('./sidebarBus')
      const tasksListener = vi.fn()
      const off = bus.onTasksChange(tasksListener)
      try {
        const req = api.post('/tasks', { title: 'From Mac A' })
        // Let fetch resolve so requestOnce is now awaiting res.json()
        await new Promise((r) => setTimeout(r, 10))

        // Switch to Mac B while response body is still streaming
        await saveNativePairing('https://mac-b.tail123.ts.net', 'tok-mac-b')

        // Delayed Mac A body finally resolves; must be discarded!
        resolveJson({ id: 'mac-a-task', title: 'From Mac A' })

        await expect(req).rejects.toMatchObject({ name: 'AbortError' })
        expect(tasksListener).not.toHaveBeenCalled()
        expect(getServerOrigin()).toBe('https://mac-b.tail123.ts.net')
        expect(getNativeBearerToken()).toBe('tok-mac-b')
      } finally {
        off()
      }
    })

    it('never revokes Mac B when a delayed Mac A 401 response body resolves after switching Macs', async () => {
      await enableNativePairing('https://mac-a.tail123.ts.net', 'tok-mac-a')
      const revokedListener = vi.fn()
      window.addEventListener(REMOTE_REVOKED_EVENT, revokedListener)

      let resolveCloneText!: (text: string) => void
      global.fetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        headers: new Headers({
          'Content-Type': 'application/json',
          'X-YourOS-Remote-Auth-Error': 'revoked',
        }),
        clone: () => ({
          text: () =>
            new Promise<string>((resolve) => {
              resolveCloneText = resolve
            }),
        }),
        text: () => Promise.resolve(JSON.stringify({ detail: 'Session revoked', code: 'remote_session_revoked' })),
      }) as unknown as typeof fetch

      try {
        const req = api.get('/tasks')
        // Let fetch resolve so inspectAndHandleRemoteRevocation is now awaiting cloned.text()
        await new Promise((r) => setTimeout(r, 10))

        // Switch to Mac B before Mac A's 401 body finishes reading
        await saveNativePairing('https://mac-b.tail123.ts.net', 'tok-mac-b')

        // Now Mac A's delayed 401 body resolves
        resolveCloneText(JSON.stringify({ detail: 'Session revoked', code: 'remote_session_revoked' }))

        await expect(req).rejects.toMatchObject({ name: 'AbortError' })
        expect(revokedListener).not.toHaveBeenCalled()
        expect(getServerOrigin()).toBe('https://mac-b.tail123.ts.net')
        expect(getNativeBearerToken()).toBe('tok-mac-b')
      } finally {
        window.removeEventListener(REMOTE_REVOKED_EVENT, revokedListener)
      }
    })
  })
})
