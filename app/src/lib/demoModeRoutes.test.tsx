import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { ErrorBoundary } from '../components/ErrorBoundary'
import { DemoModeBanner } from '../components/DemoModeBanner'
import Dashboard from '../pages/Dashboard'
import Tasks from '../pages/Tasks'
import Agents from '../pages/Agents'
import Specs from '../pages/Specs'
import Backlog from '../pages/Backlog'
import Settings from '../pages/Settings'
import MorePage from '../pages/MorePage'
import { enterDemoMode, exitDemoMode, isDemoMode } from './demoMode'
import { useAppStore } from '../stores/app'

const SEEDED_LOCAL_STORAGE: Record<string, string> = {
  'myos-chat-messages': JSON.stringify([
    { id: 'priv-1', role: 'user', content: 'PRIVATE_CHAT_SECRET_ALPHA' },
  ]),
  'myos-chat-messages:https://private-mac.tail9999.ts.net': JSON.stringify({
    origin: 'https://private-mac.tail9999.ts.net',
    messages: [{ id: 'priv-2', role: 'user', content: 'PRIVATE_MAC_SECRET_BETA' }],
  }),
  'myos-os-name': 'PRIVATE_OS_NAME_GAMMA',
  'myos-accent-color': 'pink',
  'myos-dark-mode': 'false',
  'myos-default-chat-model': 'gemini',
  'myos-active-repo': '/workspace/private/SECRET_REPO_DELTA',
  youros_private_note: 'PRIVATE_STORAGE_TOKEN_EPSILON',
}

const PRIVATE_STRINGS = [
  'PRIVATE_CHAT_SECRET_ALPHA',
  'PRIVATE_MAC_SECRET_BETA',
  'PRIVATE_OS_NAME_GAMMA',
  'SECRET_REPO_DELTA',
  'PRIVATE_STORAGE_TOKEN_EPSILON',
]

function snapshotLocalStorage(): Record<string, string> {
  const snap: Record<string, string> = {}
  for (let i = 0; i < localStorage.length; i += 1) {
    const key = localStorage.key(i)
    if (key !== null) {
      snap[key] = localStorage.getItem(key) ?? ''
    }
  }
  return snap
}

class NoopResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

class NoopIntersectionObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

class NoopWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  readyState = 3
  onopen: (() => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  onmessage: (() => void) | null = null
  send() {}
  close() {}
}

describe('Demo Mode route smoke test', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    vi.clearAllMocks()
    exitDemoMode()
    localStorage.clear()
    sessionStorage.clear()

    if (!window.matchMedia) {
      Object.defineProperty(window, 'matchMedia', {
        writable: true,
        value: vi.fn().mockImplementation((query: string) => ({
          matches: false,
          media: query,
          onchange: null,
          addListener: vi.fn(),
          removeListener: vi.fn(),
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          dispatchEvent: vi.fn(),
        })),
      })
    }
    if (typeof globalThis.ResizeObserver === 'undefined') {
      vi.stubGlobal('ResizeObserver', NoopResizeObserver)
    }
    if (typeof globalThis.IntersectionObserver === 'undefined') {
      vi.stubGlobal('IntersectionObserver', NoopIntersectionObserver)
    }
    vi.stubGlobal('WebSocket', NoopWebSocket)

    // Seed private user data in localStorage before entering Demo Mode.
    for (const [key, value] of Object.entries(SEEDED_LOCAL_STORAGE)) {
      localStorage.setItem(key, value)
    }

    // Reset in-memory store to neutral Demo defaults (never reading private secrets).
    useAppStore.setState({
      hydrated: true,
      onboarded: true,
      osName: 'yourOS',
      instanceName: 'yourOS',
      accentColor: 'blue',
      darkMode: true,
      defaultChatModel: 'claude',
      activeRepoPath: null,
      enterpriseEnabled: false,
      chatOpen: false,
    } as never)

    // Fail-safe fetch stub for any non-apiFetch call so tests never hit a real socket.
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ) as unknown as typeof fetch
  })

  afterEach(() => {
    exitDemoMode()
    vi.unstubAllGlobals()
    globalThis.fetch = originalFetch
  })

  it('renders DemoModeBanner as a fixed z-[70] overlay and exits Demo Mode cleanly on Pair your Mac', () => {
    enterDemoMode()
    expect(isDemoMode()).toBe(true)

    const onPairMac = vi.fn()
    render(<DemoModeBanner onPairMac={onPairMac} />)

    const banner = screen.getByTestId('demo-mode-banner')
    expect(banner.className).toContain('fixed')
    expect(banner.className).toContain('z-[70]')

    const pairButton = screen.getByTestId('demo-mode-pair-button')
    expect(pairButton).toBeVisible()
    fireEvent.click(pairButton)

    expect(isDemoMode()).toBe(false)
    expect(onPairMac).toHaveBeenCalledTimes(1)
  })

  it('renders Dashboard, Tasks, Agents, Specs, Backlog, Settings, and MorePage in Demo Mode with zero error boundaries and zero private localStorage leaks or overwrites', async () => {
    const beforeStorage = snapshotLocalStorage()
    enterDemoMode()

    const routes: Array<{ name: string; path: string; element: JSX.Element }> = [
      { name: 'Dashboard', path: '/', element: <Dashboard /> },
      { name: 'Tasks', path: '/tasks', element: <Tasks /> },
      { name: 'Agents', path: '/agents', element: <Agents /> },
      { name: 'Specs', path: '/specs', element: <Specs /> },
      { name: 'Backlog', path: '/backlog', element: <Backlog /> },
      { name: 'Settings', path: '/settings', element: <Settings /> },
      { name: 'MorePage', path: '/more', element: <MorePage /> },
    ]

    for (const route of routes) {
      const { unmount } = render(
        <MemoryRouter initialEntries={[route.path]}>
          <DemoModeBanner />
          <ErrorBoundary>{route.element}</ErrorBoundary>
        </MemoryRouter>,
      )

      // Allow async Demo Mode fixture fetches and state updates to settle.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 40))
      })

      expect(
        screen.queryByText(/Something went wrong/i),
        `Route ${route.name} hit an ErrorBoundary in Demo Mode`,
      ).toBeNull()

      const banner = screen.getByTestId('demo-mode-banner')
      expect(banner.className).toContain('fixed')
      expect(banner.className).toContain('z-[70]')
      expect(screen.getByTestId('demo-mode-pair-button')).toBeInTheDocument()

      const bodyText = document.body.textContent ?? ''
      for (const secret of PRIVATE_STRINGS) {
        expect(
          bodyText,
          `Route ${route.name} leaked private string ${secret} in Demo Mode`,
        ).not.toContain(secret)
      }

      unmount()
    }

    // Seeded localStorage keys must remain 100% untouched after browsing every Demo Mode route.
    const afterStorage = snapshotLocalStorage()
    expect(afterStorage).toEqual(beforeStorage)
  })
})
