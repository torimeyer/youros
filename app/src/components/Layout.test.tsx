import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { Layout } from './Layout'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { setRemoteSessionActive } from '../lib/remoteCsrf'
import { clearMacWakeInfo, getMacWakeInfo } from '../lib/serverOrigin'
import { PAGE_REFRESH_EVENT } from '../hooks/usePullToRefresh'

const mockNavigate = vi.fn()

// Mock child components to isolate Layout behavior
vi.mock('./Sidebar', () => ({
  Sidebar: () => <div data-testid="sidebar" />,
}))

vi.mock('./ChatPanel', () => ({
  ChatPanel: ({ fullPage }: { fullPage?: boolean }) => (
    <div data-testid="chat-panel" data-full-page={String(Boolean(fullPage))} />
  ),
}))

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

// Mock matchMedia for tests (Layout uses it for responsive breakpoints)
beforeEach(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: true,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  })
})

function renderLayout(initialEntry = '/') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Layout />
    </MemoryRouter>
  )
}

describe('Layout', () => {
  beforeEach(() => {
    mockNavigate.mockClear()
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 380,
      chatStepsWideOverride: null,
      isResizing: false,
      darkMode: true,
      accentColor: 'blue',
    })
  })

  afterEach(() => {
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.style.removeProperty('--color-accent')
  })

  describe('footer positioning', () => {
    it('main has flex flex-col classes for sticky-footer layout', () => {
      renderLayout()
      const main = document.querySelector('main')
      expect(main?.className).toContain('flex')
      expect(main?.className).toContain('flex-col')
    })

    it('outlet is wrapped in flex-1 container so content expands before footer', () => {
      renderLayout()
      const main = document.querySelector('main')
      const flexChild = main?.querySelector('.flex-1')
      expect(flexChild).toBeTruthy()
    })

    it('footer is wrapped in sticky bottom-0 wrapper for viewport pinning', () => {
      renderLayout()
      const main = document.querySelector('main')
      const stickyWrapper = main?.lastElementChild
      expect(stickyWrapper?.className).toContain('sticky')
      expect(stickyWrapper?.className).toContain('bottom-0')
      expect(stickyWrapper?.className).toContain('bg-slate-950/95')
      expect(stickyWrapper?.className).toContain('backdrop-blur')
    })

    it('footer is inside the sticky wrapper so it pins to viewport bottom', () => {
      renderLayout()
      const main = document.querySelector('main')
      const stickyWrapper = main?.lastElementChild
      const footer = stickyWrapper?.querySelector('[data-testid="footer"]')
      expect(footer).toBeTruthy()
    })

    it('footer is the last child of main so it always appears at the bottom', () => {
      renderLayout()
      const main = document.querySelector('main')
      const lastChild = main?.lastElementChild
      expect(lastChild?.className).toContain('sticky')
    })

    it('main retains min-h-dvh so the flex column spans the full viewport height', () => {
      renderLayout()
      const main = document.querySelector('main')
      expect(main?.className).toContain('min-h-dvh')
    })
  })

  it('applies margin transition when not resizing', () => {
    renderLayout()
    const main = document.querySelector('main')
    expect(main?.className).toContain('transition-[margin]')
    expect(main?.className).toContain('duration-200')
  })

  it('removes margin transition while resizing to prevent lag', () => {
    useAppStore.setState({ isResizing: true })
    renderLayout()
    const main = document.querySelector('main')
    expect(main?.className).not.toContain('transition-[margin]')
    expect(main?.className).not.toContain('duration-200')
  })

  it('re-applies margin transition after resize ends', () => {
    useAppStore.setState({ isResizing: true })
    const { unmount } = renderLayout()
    const mainDuringResize = document.querySelector('main')
    expect(mainDuringResize?.className).not.toContain('transition-[margin]')

    unmount()

    useAppStore.setState({ isResizing: false })
    renderLayout()
    const mainAfterResize = document.querySelector('main')
    expect(mainAfterResize?.className).toContain('transition-[margin]')
  })

  it('sets marginRight to chatWidth when chat is open', () => {
    useAppStore.setState({ chatOpen: true, chatWidth: 500 })
    renderLayout()
    const main = document.querySelector('main')
    expect(main?.style.marginRight).toBe('500px')
  })

  it('does not set marginRight when chat is closed', () => {
    useAppStore.setState({ chatOpen: false })
    renderLayout()
    const main = document.querySelector('main')
    expect(main?.style.marginRight).toBe('')
  })

  describe('chat resize layout reactivity', () => {
    // These tests lock in the contract: no matter how wide Tori drags the
    // chat panel, the main content area reacts and the page itself never
    // needs a horizontal scrollbar.
    it('main content shrinks when chat grows so sidebar, main, chat all fit the viewport', () => {
      // Set a wide chat width that still leaves room for the sidebar plus
      // some main content. 224 (sidebar) + 256 (main floor) + 800 (chat)
      // = 1280, which matches jsdom's default 1024 after clamping. We use
      // the current window.innerWidth from jsdom.
      const viewport = window.innerWidth
      const chatWidth = Math.max(300, viewport - 320 - 100)
      useAppStore.setState({ chatOpen: true, chatWidth })
      renderLayout()
      const main = document.querySelector('main') as HTMLElement
      // Left margin = SIDEBAR_WIDTH_DEFAULT (224px) reservation on the left.
      // Right margin = chatWidth reservation on the right.
      // The push-aside layout uses inline style.marginLeft/marginRight
      // (Layout.tsx line ~194) instead of Tailwind ml-* classes so the
      // values can be driven by the resizable sidebar store.
      // Left + right reservations must never exceed the viewport.
      const sidebarWidth = 224
      expect(sidebarWidth + chatWidth).toBeLessThanOrEqual(viewport)
      expect(main.style.marginRight).toBe(`${chatWidth}px`)
      expect(main.style.marginLeft).toBe(`${sidebarWidth}px`)
    })

    it('main content has min-w-0 and overflow-x-hidden so narrow grids do not overflow the page', () => {
      useAppStore.setState({ chatOpen: true, chatWidth: 500 })
      renderLayout()
      const main = document.querySelector('main') as HTMLElement
      expect(main.className).toContain('min-w-0')
      expect(main.className).toContain('overflow-x-hidden')
    })

    it('renders without horizontal page scrollbar at multiple chat widths', () => {
      for (const chatWidth of [380, 600, 800]) {
        useAppStore.setState({ chatOpen: true, chatWidth })
        const { unmount } = renderLayout()
        // In jsdom the body width equals the viewport width. The "never
        // scroll horizontally" contract is enforced at the CSS level by
        // html, body { overflow-x: hidden } and by min-w-0 on main. Here
        // we at least assert the main element sets the correct margin
        // and the chat width reservation never exceeds the viewport.
        const main = document.querySelector('main') as HTMLElement
        expect(main.style.marginRight).toBe(`${chatWidth}px`)
        const sidebarReserve = 224
        expect(sidebarReserve + chatWidth).toBeLessThanOrEqual(window.innerWidth)
        unmount()
      }
    })
  })

  it('renders data-theme="dark" when darkMode is true', () => {
    renderLayout()
    const wrapper = document.querySelector('[data-theme]')
    expect(wrapper?.getAttribute('data-theme')).toBe('dark')
  })

  it('renders data-theme="light" when darkMode is false', () => {
    useAppStore.setState({ darkMode: false })
    renderLayout()
    const wrapper = document.querySelector('[data-theme]')
    expect(wrapper?.getAttribute('data-theme')).toBe('light')
  })

  it('applies dark theme to document element via useEffect', () => {
    renderLayout()
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })

  it('applies light theme to document element via useEffect', () => {
    useAppStore.setState({ darkMode: false })
    renderLayout()
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
  })

  it('sets --color-accent CSS variable for blue', () => {
    renderLayout()
    expect(document.documentElement.style.getPropertyValue('--color-accent')).toBe('#3b82f6')
  })

  it('sets --color-accent CSS variable for pink', () => {
    useAppStore.setState({ accentColor: 'pink' })
    renderLayout()
    expect(document.documentElement.style.getPropertyValue('--color-accent')).toBe('#ec4899')
  })

  describe('keyboard shortcuts', () => {
    function pressKey(key: string, opts: Partial<KeyboardEventInit> = {}) {
      fireEvent.keyDown(document, { key, metaKey: true, ...opts })
    }

    it('Cmd+K toggles command palette', () => {
      renderLayout()
      expect(useAppStore.getState().commandPaletteOpen).toBe(false)
      pressKey('k')
      expect(useAppStore.getState().commandPaletteOpen).toBe(true)
      pressKey('k')
      expect(useAppStore.getState().commandPaletteOpen).toBe(false)
    })

    it('Cmd+L toggles chat panel', () => {
      useAppStore.setState({ chatOpen: false })
      renderLayout()
      pressKey('l')
      expect(useAppStore.getState().chatOpen).toBe(true)
      pressKey('l')
      expect(useAppStore.getState().chatOpen).toBe(false)
    })

    it('Cmd+N navigates to /tasks?new=1', () => {
      renderLayout()
      pressKey('n')
      expect(mockNavigate).toHaveBeenCalledWith('/tasks?new=1')
    })

    it('Cmd+1 navigates to Home', () => {
      renderLayout()
      pressKey('1')
      expect(mockNavigate).toHaveBeenCalledWith('/')
    })

    it('Cmd+2 navigates to Chat', () => {
      renderLayout()
      pressKey('2')
      expect(mockNavigate).toHaveBeenCalledWith('/chat')
    })

    it('Cmd+3 navigates to Specs', () => {
      renderLayout()
      pressKey('3')
      expect(mockNavigate).toHaveBeenCalledWith('/specs')
    })

    it('Cmd+4 navigates to Tasks', () => {
      renderLayout()
      pressKey('4')
      expect(mockNavigate).toHaveBeenCalledWith('/tasks')
    })

    it('Cmd+5 navigates to Agents', () => {
      renderLayout()
      pressKey('5')
      expect(mockNavigate).toHaveBeenCalledWith('/agents')
    })

    it('Cmd+8 navigates to Settings', () => {
      renderLayout()
      pressKey('8')
      expect(mockNavigate).toHaveBeenCalledWith('/settings')
    })

    it('does not fire shortcuts when typing in an input', () => {
      renderLayout()
      const input = document.createElement('input')
      document.body.appendChild(input)
      fireEvent.keyDown(input, { key: 'l', metaKey: true })
      // Chat should remain in its initial state (open)
      expect(useAppStore.getState().chatOpen).toBe(true)
      document.body.removeChild(input)
    })

    it('does not fire shortcuts when typing in a textarea', () => {
      renderLayout()
      const textarea = document.createElement('textarea')
      document.body.appendChild(textarea)
      fireEvent.keyDown(textarea, { key: 'n', metaKey: true })
      expect(mockNavigate).not.toHaveBeenCalled()
      document.body.removeChild(textarea)
    })

    it('does not fire without Cmd/Ctrl modifier', () => {
      renderLayout()
      fireEvent.keyDown(document, { key: 'l' })
      // Chat should stay open (no toggle)
      expect(useAppStore.getState().chatOpen).toBe(true)
    })

    it('Ctrl+L also works (for non-Mac users)', () => {
      useAppStore.setState({ chatOpen: false })
      renderLayout()
      fireEvent.keyDown(document, { key: 'l', ctrlKey: true })
      expect(useAppStore.getState().chatOpen).toBe(true)
    })
  })

  describe('guided tour opt-in', () => {
    it('does not auto-start tour when tourComplete is false', async () => {
      vi.useFakeTimers()
      useAppStore.setState({ tourComplete: false, showTour: false })
      renderLayout()
      await act(async () => { vi.advanceTimersByTime(1200) })
      expect(useAppStore.getState().showTour).toBe(false)
      vi.useRealTimers()
    })

    it('tour stays hidden when showTour is false', () => {
      useAppStore.setState({ showTour: false })
      renderLayout()
      expect(document.querySelector('.z-\\[9999\\]')).toBeNull()
    })
  })

  describe('mobile safe-area clearance', () => {
    it('main clears the bottom nav plus home indicator and landscape side safe areas', () => {
      renderLayout()
      const main = document.querySelector('main')
      expect(main?.className).toContain('pb-[calc(4rem+env(safe-area-inset-bottom,0px))]')
      expect(main?.className).toContain('lg:pb-0')
      expect(main?.className).toContain('pl-[env(safe-area-inset-left,0px)]')
      expect(main?.className).toContain('pr-[env(safe-area-inset-right,0px)]')
    })

    it('clears the fixed TopBar on non-chat pages when layout-banners is non-empty without double-spacing when empty', () => {
      useAppStore.setState({ chatOpen: false })
      renderLayout('/tasks')
      const banners = document.querySelector('[data-testid="layout-banners"]')
      expect(banners?.className).toContain('empty:hidden')
      expect(banners?.className).toContain('pt-[calc(4.25rem+env(safe-area-inset-top,0px))]')
      expect(banners?.className).toContain('sm:pt-[calc(4.75rem+env(safe-area-inset-top,0px))]')
    })
  })

  describe('phone shell: project pill, pull to refresh, and back swipe', () => {
    const width = window.innerWidth
    const setPhoneWidth = () => {
      Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
      ;(window.matchMedia as unknown as ReturnType<typeof vi.fn>).mockImplementation((query: string) => ({
        matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn(),
      }))
    }
    afterEach(() => {
      Object.defineProperty(window, 'innerWidth', { value: width, configurable: true })
    })

    it('shows the project pill above project pages on a phone so it clears the top bar', () => {
      setPhoneWidth()
      useAppStore.setState({ chatOpen: false })
      renderLayout('/tasks')
      const banners = document.querySelector('[data-testid="layout-banners"]') as HTMLElement
      const pill = document.querySelector('[data-testid="mobile-project-pill"]') as HTMLElement
      expect(pill).not.toBeNull()
      expect(banners.contains(pill)).toBe(true)
      expect(banners.className).toContain('pt-[calc(4.25rem+env(safe-area-inset-top,0px))]')
      expect(pill.className).toContain('min-h-[44px]')
    })

    it('leaves the pill off pages that do not depend on the project, and off desktop widths', () => {
      setPhoneWidth()
      useAppStore.setState({ chatOpen: false })
      const { unmount } = renderLayout('/settings')
      expect(document.querySelector('[data-testid="mobile-project-pill"]')).toBeNull()
      unmount()

      // Desktop: width 1024 with a matching media query keeps the old layout.
      Object.defineProperty(window, 'innerWidth', { value: 1024, configurable: true })
      renderLayout('/tasks')
      expect(document.querySelector('[data-testid="mobile-project-pill"]')).toBeNull()
    })

    it('pulling down from the top of a phone page asks the page to reload', async () => {
      setPhoneWidth()
      useAppStore.setState({ chatOpen: false })
      const reloads: Event[] = []
      const onReload = (e: Event) => reloads.push(e)
      window.addEventListener(PAGE_REFRESH_EVENT, onReload)
      try {
        renderLayout('/tasks')
        const main = document.querySelector('main') as HTMLElement
        fireEvent.touchStart(main, { touches: [{ clientX: 180, clientY: 100 }] })
        fireEvent.touchMove(main, { touches: [{ clientX: 180, clientY: 180 }] })
        expect(document.querySelector('[data-testid="pull-to-refresh-indicator"]')).toHaveTextContent(
          'Let go to refresh',
        )
        await act(async () => {
          fireEvent.touchEnd(main, { changedTouches: [{ clientX: 180, clientY: 180 }] })
        })
        expect(reloads).toHaveLength(1)
      } finally {
        window.removeEventListener(PAGE_REFRESH_EVENT, onReload)
      }
    })

    it('a left-edge swipe to the right goes back one screen on a phone', () => {
      setPhoneWidth()
      useAppStore.setState({ chatOpen: false })
      const originalState = window.history.state
      window.history.replaceState({ idx: 1 }, '')
      try {
        renderLayout('/tasks')
        const main = document.querySelector('main') as HTMLElement
        fireEvent.touchStart(main, { touches: [{ clientX: 10, clientY: 300 }] })
        fireEvent.touchMove(main, { touches: [{ clientX: 90, clientY: 305 }] })
        fireEvent.touchEnd(main, { changedTouches: [{ clientX: 90, clientY: 305 }] })
        expect(mockNavigate).toHaveBeenCalledWith(-1)
      } finally {
        window.history.replaceState(originalState, '')
      }
    })

    it('turns the phone gestures off while the chat covers the page', () => {
      setPhoneWidth()
      useAppStore.setState({ chatOpen: true })
      const reloads: Event[] = []
      const onReload = (e: Event) => reloads.push(e)
      window.addEventListener(PAGE_REFRESH_EVENT, onReload)
      try {
        renderLayout('/tasks')
        expect(document.querySelector('[data-testid="mobile-project-pill"]')).toBeNull()
        const main = document.querySelector('main') as HTMLElement
        fireEvent.touchStart(main, { touches: [{ clientX: 180, clientY: 100 }] })
        fireEvent.touchMove(main, { touches: [{ clientX: 180, clientY: 200 }] })
        fireEvent.touchEnd(main, { changedTouches: [{ clientX: 180, clientY: 200 }] })
        expect(reloads).toHaveLength(0)
      } finally {
        window.removeEventListener(PAGE_REFRESH_EVENT, onReload)
      }
    })
  })

  describe('unified /chat route and transient Steps width override', () => {
    it('uses chatStepsWideOverride for main marginRight without changing persisted chatWidth', () => {
      useAppStore.setState({
        chatOpen: true,
        chatWidth: 420,
        chatStepsWideOverride: 768,
      })
      renderLayout('/')
      const main = document.querySelector('main') as HTMLElement
      expect(main.style.marginRight).toBe('768px')
      expect(useAppStore.getState().chatWidth).toBe(420)
    })

    it('mounts ChatPanel in fullPage mode on /chat even when chatOpen is false and omits side-panel marginRight', async () => {
      useAppStore.setState({
        chatOpen: false,
        chatWidth: 420,
        chatStepsWideOverride: null,
      })
      const { findByTestId } = renderLayout('/chat')
      const panel = await findByTestId('chat-panel')
      expect(panel.getAttribute('data-full-page')).toBe('true')
      const main = document.querySelector('main') as HTMLElement
      expect(main.style.marginRight).toBe('')
    })
  })

  describe('on a phone, with the chat covering the page', () => {
    const width = window.innerWidth
    const scrollTo = vi.fn()
    beforeEach(() => {
      Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
      window.scrollTo = scrollTo as unknown as typeof window.scrollTo
      scrollTo.mockClear()
      ;(window.matchMedia as unknown as ReturnType<typeof vi.fn>).mockImplementation((query: string) => ({
        matches: false, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn(),
      }))
    })
    afterEach(() => {
      Object.defineProperty(window, 'innerWidth', { value: width, configurable: true })
    })

    it('the page behind takes no room and cannot scroll', () => {
      renderLayout('/settings')
      const main = document.querySelector('main') as HTMLElement
      expect(main.className).toContain('h-dvh overflow-hidden')
      expect(main.lastElementChild?.className).toBe('hidden')
      expect(scrollTo).toHaveBeenCalledWith(0, 0)
    })

    it('closing the chat brings the page back', () => {
      renderLayout('/settings')
      act(() => useAppStore.setState({ chatOpen: false }))
      const main = document.querySelector('main') as HTMLElement
      expect(main.className).toContain('min-h-dvh')
      expect(main.dataset.behindChat).toBeUndefined()
    })
  })

  describe('Mac availability polling stability', () => {
    const originalFetch = globalThis.fetch

    beforeEach(() => {
      vi.useFakeTimers()
      setRemoteSessionActive(true)
      useRunningAgentsStore.setState({ connected: false })
      clearMacWakeInfo()
    })

    afterEach(() => {
      vi.useRealTimers()
      setRemoteSessionActive(false)
      useRunningAgentsStore.setState({ connected: false })
      clearMacWakeInfo()
      globalThis.fetch = originalFetch
    })

    it('does not flash reconnecting on background 5s polls and requires 2 consecutive failures for mac_asleep', async () => {
      let resolveFirst: ((value: Response) => void) | null = null
      let sessionCallCount = 0
      const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/api/remote-access/session')) {
          sessionCallCount += 1
          if (sessionCallCount === 1) {
            return new Promise<Response>((resolve) => {
              resolveFirst = resolve
            })
          }
          return Promise.reject(new Error('network blip'))
        }
        return Promise.resolve(new Response('{}', { status: 200 }))
      })
      globalThis.fetch = fetchMock as unknown as typeof fetch

      const { queryByTestId } = renderLayout('/')

      // First 5s poll starts in flight: banner must stay hidden (no reconnecting flash).
      await act(async () => {
        vi.advanceTimersByTime(5000)
      })
      expect(queryByTestId('mac-availability-banner')).toBeNull()

      // Resolve first poll with wake_mac info.
      await act(async () => {
        resolveFirst?.(
          new Response(
            JSON.stringify({
              authenticated: true,
              is_remote: true,
              wake_mac: 'aa:bb:cc:dd:ee:ff',
              wake_broadcast: '192.168.1.255',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        )
        await Promise.resolve()
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')).toBeNull()
      expect(getMacWakeInfo(window.location.origin)).toEqual({
        macAddress: 'aa:bb:cc:dd:ee:ff',
        broadcastAddress: '192.168.1.255',
      })

      // First failed poll: stays online (1 failure is not enough).
      await act(async () => {
        vi.advanceTimersByTime(5000)
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')).toBeNull()

      // Second consecutive failed poll: transitions to mac_asleep.
      await act(async () => {
        vi.advanceTimersByTime(5000)
        await Promise.resolve()
      })
      const banner = queryByTestId('mac-availability-banner')
      expect(banner?.getAttribute('data-status')).toBe('mac_asleep')
    })

    it('treats Mac as awake when live agents WebSocket is connected even if HTTP poll fails', async () => {
      useRunningAgentsStore.setState({ connected: true })
      const fetchMock = vi.fn().mockRejectedValue(new Error('transient timeout'))
      globalThis.fetch = fetchMock as unknown as typeof fetch

      const { queryByTestId } = renderLayout('/')

      await act(async () => {
        vi.advanceTimersByTime(5000)
        await Promise.resolve()
      })
      await act(async () => {
        vi.advanceTimersByTime(5000)
        await Promise.resolve()
      })

      expect(queryByTestId('mac-availability-banner')).toBeNull()
    })

    it('refreshes availability on visibilitychange and clears mac_asleep', async () => {
      let shouldFail = true
      const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/api/remote-access/session')) {
          if (shouldFail) {
            return Promise.reject(new Error('asleep'))
          }
          return Promise.resolve(
            new Response(
              JSON.stringify({ authenticated: true, is_remote: true }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            ),
          )
        }
        return Promise.resolve(new Response('{}', { status: 200 }))
      })
      globalThis.fetch = fetchMock as unknown as typeof fetch

      const { queryByTestId } = renderLayout('/')

      // Trigger 2 failed polls -> mac_asleep
      await act(async () => {
        vi.advanceTimersByTime(5000)
        await Promise.resolve()
      })
      await act(async () => {
        vi.advanceTimersByTime(5000)
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')?.getAttribute('data-status')).toBe('mac_asleep')

      // Mac wakes up and user returns to the app.
      shouldFail = false
      Object.defineProperty(document, 'visibilityState', {
        value: 'visible',
        configurable: true,
      })
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
        await Promise.resolve()
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')).toBeNull()
    })

    it('gives iPhone lock-screen wakeup a 1500ms grace period before flashing Reconnecting, while surfacing confirmed offline after grace or on manual retry', async () => {
      let mode: 'fast_ok' | 'slow_hang' | 'offline' = 'fast_ok'
      let resolveSlow: ((value: Response) => void) | null = null

      const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.includes('/api/remote-access/session')) {
          if (mode === 'fast_ok') {
            return new Promise<Response>((resolve) => {
              setTimeout(() => {
                resolve(
                  new Response(JSON.stringify({ authenticated: true, is_remote: true }), {
                    status: 200,
                    headers: { 'Content-Type': 'application/json' },
                  }),
                )
              }, 200)
            })
          }
          if (mode === 'slow_hang') {
            return new Promise<Response>((resolve) => {
              resolveSlow = resolve
            })
          }
          return Promise.reject(new Error('unreachable'))
        }
        return Promise.resolve(new Response('{}', { status: 200 }))
      })
      globalThis.fetch = fetchMock as unknown as typeof fetch

      const { queryByTestId, getByRole } = renderLayout('/')

      // 1. Fast 200ms wakeup check: never flashes any banner.
      Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
        vi.advanceTimersByTime(200)
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')).toBeNull()

      // 2. Slow wakeup check (> 1500ms): stays quiet at 1400ms, shows reconnecting at 1500ms, then mac_asleep when unreachable.
      mode = 'slow_hang'
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
        vi.advanceTimersByTime(1400)
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')).toBeNull()

      await act(async () => {
        vi.advanceTimersByTime(100)
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')?.getAttribute('data-status')).toBe(
        'reconnecting',
      )

      await act(async () => {
        resolveSlow?.(new Response('', { status: 500 }))
        await Promise.resolve()
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')?.getAttribute('data-status')).toBe(
        'mac_asleep',
      )

      // 3. Explicit manual retry on Check again shows reconnecting immediately with zero grace delay.
      mode = 'slow_hang'
      await act(async () => {
        fireEvent.click(getByRole('button', { name: 'Check again' }))
        await Promise.resolve()
      })
      expect(queryByTestId('mac-availability-banner')?.getAttribute('data-status')).toBe(
        'reconnecting',
      )
    })
  })
})
