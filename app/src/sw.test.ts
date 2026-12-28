/**
 * Regression & behavior tests for the service worker (sw.js) and registration.
 *
 * Covers:
 * 1. main.tsx only registers the SW in production (import.meta.env.PROD)
 * 2. sw.js uses network-first for navigation requests and cache-first for static assets
 * 3. sw.js NEVER caches /api/* responses (static assets only)
 * 4. sw.js shows audible push notifications unless payload explicitly sets silent: true,
 *    and supports generic lock-screen previews when genericPreview: true
 * 5. sw.js handles CLEAR_REMOTE_SESSION postMessage by clearing all caches
 */
import { describe, it, expect, vi } from 'vitest'
import { readFileSync } from 'fs'
import { resolve } from 'path'

const mainTsx = readFileSync(resolve(__dirname, 'main.tsx'), 'utf-8')
const swJs = readFileSync(resolve(__dirname, '../public/sw.js'), 'utf-8')

function loadSwInSandbox() {
  const listeners: Record<string, Array<(event: any) => void>> = {}
  const deletedCaches: string[] = []
  let existingCacheNames = ['myos-shell-v3', 'myos-data-v1']
  const showNotification = vi.fn().mockResolvedValue(undefined)
  const skipWaiting = vi.fn().mockResolvedValue(undefined)
  const claim = vi.fn().mockResolvedValue(undefined)

  const mockSelf: any = {
    location: { origin: 'https://app.youros.test' },
    addEventListener: (type: string, fn: (event: any) => void) => {
      if (!listeners[type]) listeners[type] = []
      listeners[type].push(fn)
    },
    skipWaiting,
    clients: {
      claim,
      matchAll: vi.fn().mockResolvedValue([]),
      openWindow: vi.fn().mockResolvedValue(undefined),
    },
    registration: {
      showNotification,
    },
  }

  const mockCaches: any = {
    keys: vi.fn(async () => [...existingCacheNames]),
    delete: vi.fn(async (name: string) => {
      deletedCaches.push(name)
      existingCacheNames = existingCacheNames.filter((n) => n !== name)
      return true
    }),
    open: vi.fn(async () => ({
      addAll: vi.fn().mockResolvedValue(undefined),
      put: vi.fn().mockResolvedValue(undefined),
    })),
    match: vi.fn().mockResolvedValue(undefined),
  }

  const runner = new Function('self', 'caches', swJs)
  runner(mockSelf, mockCaches)

  return {
    listeners,
    deletedCaches,
    showNotification,
    skipWaiting,
    claim,
    mockCaches,
  }
}

describe('service worker registration (main.tsx)', () => {
  it('only registers the service worker in production mode', () => {
    expect(mainTsx).toContain('import.meta.env.PROD')

    // There must NOT be an unconditional registration that only checks
    // for serviceWorker support without a production guard
    const lines = mainTsx.split(/\r?\n/)
    const regLine = lines.find((l) => l.includes('serviceWorker.register'))
    expect(regLine).toBeDefined()

    const prodIndex = mainTsx.indexOf('import.meta.env.PROD')
    const registerIndex = mainTsx.indexOf('serviceWorker.register')
    expect(prodIndex).toBeLessThan(registerIndex)
  })
})

describe('service worker fetch strategy (sw.js)', () => {
  it('uses network-first for navigation requests', () => {
    expect(swJs).toContain("event.request.mode === 'navigate'")

    const navigateSection = swJs.substring(
      swJs.indexOf("event.request.mode === 'navigate'")
    )
    const nextRespondWith = navigateSection
      .split(/\r?\n/)
      .find((l) => l.includes('respondWith'))
    expect(nextRespondWith).toContain('networkFirstThenCache')
  })

  it('uses cache-first only for static assets, not navigation', () => {
    const navigateIdx = swJs.indexOf("event.request.mode === 'navigate'")
    const afterNavigate = swJs.substring(navigateIdx, navigateIdx + 200)
    expect(afterNavigate).not.toContain('cacheFirstThenNetwork')
  })

  it('bumped the shell cache version to invalidate stale caches', () => {
    expect(swJs).toMatch(/SHELL_CACHE\s*=\s*'myos-shell-v[2-9]/)
  })

  it('never caches /api/* responses and removes legacy DATA_CACHE', () => {
    expect(swJs).not.toContain('DATA_CACHE')
    expect(swJs).not.toContain('CACHEABLE_API_PATHS')
    expect(swJs).toContain("'X-YourOS-Cached'")
    expect(swJs).not.toContain("'X-MyOS-Cached'")
    expect(swJs).not.toContain('myOS')
    expect(swJs).toContain('yourOS')

    const { listeners } = loadSwInSandbox()
    const respondWith = vi.fn()
    const apiFetchEvent = {
      request: {
        url: 'https://app.youros.test/api/tasks',
        method: 'GET',
        mode: 'cors',
        headers: new Headers(),
      },
      respondWith,
    }

    listeners.fetch[0](apiFetchEvent)
    expect(respondWith).not.toHaveBeenCalled()
  })

  it('intercepts same-origin static assets and navigation requests', () => {
    const { listeners } = loadSwInSandbox()
    const respondWith = vi.fn()

    listeners.fetch[0]({
      request: {
        url: 'https://app.youros.test/assets/index-abc123.js',
        method: 'GET',
        mode: 'no-cors',
        headers: new Headers(),
      },
      respondWith,
    })

    expect(respondWith).toHaveBeenCalledTimes(1)
  })
})

describe('service worker push notifications (sw.js)', () => {
  it('does not force silent: true on actionable push notifications', async () => {
    const { listeners, showNotification } = loadSwInSandbox()
    const waitUntilPromises: Promise<unknown>[] = []

    listeners.push[0]({
      data: {
        json: () => ({
          title: 'Task Ready',
          body: 'Build finished cleanly',
          url: '/tasks',
          tag: 'task-1',
        }),
      },
      waitUntil: (p: Promise<unknown>) => waitUntilPromises.push(p),
    })

    await Promise.all(waitUntilPromises)

    expect(showNotification).toHaveBeenCalledWith(
      'Task Ready',
      expect.objectContaining({
        body: 'Build finished cleanly',
        silent: false,
        tag: 'task-1',
        data: { url: '/tasks' },
      })
    )
  })

  it('honors silent: true only when explicitly requested in payload', async () => {
    const { listeners, showNotification } = loadSwInSandbox()
    const waitUntilPromises: Promise<unknown>[] = []

    listeners.push[0]({
      data: {
        json: () => ({
          title: 'Background Sync',
          body: 'Quiet update',
          silent: true,
        }),
      },
      waitUntil: (p: Promise<unknown>) => waitUntilPromises.push(p),
    })

    await Promise.all(waitUntilPromises)

    expect(showNotification).toHaveBeenCalledWith(
      'Background Sync',
      expect.objectContaining({
        body: 'Quiet update',
        silent: true,
      })
    )
  })

  it('uses generic lock-screen preview body when genericPreview: true', async () => {
    const { listeners, showNotification } = loadSwInSandbox()
    const waitUntilPromises: Promise<unknown>[] = []

    listeners.push[0]({
      data: {
        json: () => ({
          title: 'yourOS',
          body: 'Sensitive private message content',
          genericPreview: true,
        }),
      },
      waitUntil: (p: Promise<unknown>) => waitUntilPromises.push(p),
    })

    await Promise.all(waitUntilPromises)

    expect(showNotification).toHaveBeenCalledWith(
      'yourOS',
      expect.objectContaining({
        body: 'You have a new update in yourOS',
        silent: false,
      })
    )
  })
})

describe('service worker session cleanup message (sw.js)', () => {
  it('clears all caches on CLEAR_REMOTE_SESSION postMessage', async () => {
    const { listeners, deletedCaches } = loadSwInSandbox()
    const waitUntilPromises: Promise<unknown>[] = []
    const portPostMessage = vi.fn()

    listeners.message[0]({
      data: { type: 'CLEAR_REMOTE_SESSION' },
      ports: [{ postMessage: portPostMessage }],
      waitUntil: (p: Promise<unknown>) => waitUntilPromises.push(p),
    })

    await Promise.all(waitUntilPromises)

    expect(deletedCaches).toEqual(['myos-shell-v3', 'myos-data-v1'])
    expect(portPostMessage).toHaveBeenCalledWith({ ok: true })
  })
})
