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
import Transcripts from '../pages/Transcripts'
import MySetup from '../pages/MySetup'
import CostTracking from '../pages/CostTracking'
import TopBar from '../components/TopBar'
import { ChatPanel } from '../components/ChatPanel'
import { enterDemoMode, exitDemoMode, isDemoMode } from './demoMode'
import { handleDemoApiFetch } from './demoFixtures'
import { useAppStore } from '../stores/app'
import { useLocksStore } from '../stores/locksStore'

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

  it('renders DemoModeBanner as a fixed z-[70] overlay and exits Demo Mode cleanly on Pair your computer', () => {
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
      { name: 'Chat', path: '/chat', element: <ChatPanel fullPage /> },
      { name: 'Older chats', path: '/transcripts', element: <Transcripts /> },
      { name: 'MySetup', path: '/my-setup', element: <MySetup /> },
      { name: 'Usage', path: '/costs?tab=plans', element: <CostTracking /> },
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

  it('populates Recall transcripts, displays named Agents locks, connects all Settings providers, and keeps DemoModeBanner stacked cleanly above TopBar', async () => {
    enterDemoMode()

    // 1. Recall / Transcripts renders non-empty sample conversations with crisp titles and singular grammar
    const recallView = render(
      <MemoryRouter initialEntries={['/transcripts']}>
        <DemoModeBanner />
        <Transcripts />
      </MemoryRouter>,
    )
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(screen.getByText('KeyCraft 65 keyboard studio')).toBeInTheDocument()
    expect(screen.getByText('Colorway surcharge & plate reset fix')).toBeInTheDocument()
    expect(screen.getByText('Keycap legend WCAG contrast audit')).toBeInTheDocument()
    expect(screen.getByText('1 tool call')).toBeInTheDocument()
    expect(screen.queryByText('1 tool calls')).toBeNull()
    recallView.unmount()

    // 1b. Dashboard Recent Specs shows sample specs and never "No specs yet"
    useAppStore.setState({ dashboardWidgets: ['briefing', 'recent_specs'] } as never)
    const dashboardView = render(
      <MemoryRouter initialEntries={['/']}>
        <DemoModeBanner />
        <Dashboard />
      </MemoryRouter>,
    )
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(screen.getByText('KeyCraft 65 Custom Keyboard Studio')).toBeInTheDocument()
    expect(screen.getByText('Switch Sound & Plate Engraving Guide')).toBeInTheDocument()
    expect(screen.queryByText('No specs yet')).toBeNull()
    dashboardView.unmount()

    // 1c. Tasks footer shows strictly 3 Open and 1 Closed matching Demo Mode state
    const tasksView = render(
      <MemoryRouter initialEntries={['/tasks']}>
        <DemoModeBanner />
        <Tasks />
      </MemoryRouter>,
    )
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(screen.getByTestId('footer-open-count')).toHaveTextContent('3 Open')
    expect(screen.getByTestId('footer-closed-count')).toHaveTextContent('1 Closed')
    tasksView.unmount()

    // 2. Agents renders every locked item with a visible non-empty name
    const locksJson = await (await handleDemoApiFetch('/api/agents/locks')).json()
    useLocksStore.setState({ locks: locksJson.locks })
    const agentsView = render(
      <MemoryRouter initialEntries={['/agents']}>
        <DemoModeBanner />
        <Agents />
      </MemoryRouter>,
    )
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(screen.getByText('Agents working on shared items')).toBeInTheDocument()
    expect(screen.getByText('KeyboardPreview.tsx (keyboard preview)')).toBeInTheDocument()
    agentsView.unmount()
    useLocksStore.setState({ locks: [] })

    // 3. Settings reports connected Claude, Gemini, and Codex providers with zero "not found" or Terminal instructions
    const settingsView = render(
      <MemoryRouter initialEntries={['/settings']}>
        <DemoModeBanner />
        <Settings />
      </MemoryRouter>,
    )
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(screen.getByTestId('claude-auth-status-signed-in')).toHaveTextContent(
      'Claude subscription is ready',
    )
    expect(screen.queryByTestId('claude-login-instructions')).toBeNull()
    expect(document.body.textContent ?? '').not.toMatch(/not found on this (mac|computer)/i)
    expect(document.body.textContent ?? '').not.toMatch(/Open a terminal/i)

    // Switch to Gemini tab
    fireEvent.click(screen.getByTestId('provider-tab-gemini'))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 30))
    })
    expect(screen.getByTestId('gemini-plan-status')).toHaveTextContent('Your Google plan is ready')
    expect(document.body.textContent ?? '').not.toMatch(/Antigravity is not installed/i)

    // Switch to Codex tab
    fireEvent.click(screen.getByTestId('provider-tab-codex'))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(screen.getByTestId('chatgpt-plan-card')).toHaveTextContent('Connected as demo@example.com')
    expect(document.body.textContent ?? '').not.toMatch(/Codex is not installed/i)
    settingsView.unmount()

    // 4. DemoModeBanner sits at top-0 while TopBar sits immediately below at top-[calc(2rem+env(safe-area-inset-top,0px))]
    const barView = render(
      <MemoryRouter initialEntries={['/']}>
        <DemoModeBanner />
        <TopBar />
      </MemoryRouter>,
    )
    const banner = screen.getByTestId('demo-mode-banner')
    const header = document.querySelector('header')
    expect(banner.className).toContain('top-0')
    expect(banner.className).toContain('h-[calc(2rem+env(safe-area-inset-top,0px))]')
    expect(header?.className).toContain('top-[calc(2rem+env(safe-area-inset-top,0px))]')
    expect(header?.className).toContain('pt-0')
    barView.unmount()
  })
})
