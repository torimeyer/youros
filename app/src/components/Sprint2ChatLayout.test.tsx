import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { ChatPanel } from './ChatPanel'
import { Layout } from './Layout'
import TopBar from './TopBar'
import PrivacyPolicy from '../pages/PrivacyPolicy'
import { useAppStore } from '../stores/app'
import { api } from '../lib/api'

const mockWsSend = vi.fn()
const mockWsConnect = vi.fn()
const mockWsDisconnect = vi.fn()
let mockWsLastMessage: Record<string, unknown> | null = null

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: mockWsConnect,
    disconnect: mockWsDisconnect,
    send: mockWsSend,
    lastMessage: mockWsLastMessage,
    isConnected: true,
  }),
}))

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({ tabs: [], active_tab_id: '' }),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('./Sidebar', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./Sidebar')>()
  return {
    ...actual,
    Sidebar: () => <div data-testid="sidebar" />,
  }
})

vi.mock('./MemoryPill', () => ({
  default: () => <div data-testid="memory-pill" />,
}))

vi.mock('./SpecWizard', () => ({
  default: ({ onCancel }: { onCancel: () => void }) => (
    <div data-testid="spec-wizard-inner">
      <button type="button" onClick={onCancel}>Cancel Wizard</button>
    </div>
  ),
}))

vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: vi.fn().mockReturnValue(false),
  isSubscribed: vi.fn().mockResolvedValue(false),
  subscribe: vi.fn().mockResolvedValue(false),
  unsubscribe: vi.fn().mockResolvedValue(false),
}))

function installMatchMedia(matches = true) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches,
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

beforeEach(() => {
  vi.clearAllMocks()
  mockWsLastMessage = null
  localStorage.clear()
  sessionStorage.clear()
  Element.prototype.scrollIntoView = vi.fn()
  installMatchMedia(true)
  useAppStore.setState({
    chatOpen: true,
    chatWidth: 420,
    isResizing: false,
    darkMode: false,
    defaultChatModel: 'claude',
    sideBySideEnabled: false,
    commandPaletteOpen: false,
    osName: 'yourOS',
  })
})

describe('Sprint 2 Track 2A: ChatPanel ergonomics, Stop button, contrast, and accessibility', () => {
  it('renders an auto-resizing textarea composer where Enter submits and Shift+Enter does not submit', () => {
    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )

    const composer = screen.getByTestId('chat-input')
    expect(composer.tagName).toBe('TEXTAREA')
    expect(composer.getAttribute('rows')).toBe('1')
    expect(composer.className).toContain('max-h-[160px]')
    expect(composer.className).toContain('overflow-y-auto')

    fireEvent.change(composer, { target: { value: 'line one' } })
    fireEvent.keyDown(composer, { key: 'Enter', shiftKey: true })
    expect(mockWsSend).not.toHaveBeenCalled()

    fireEvent.keyDown(composer, { key: 'Enter', shiftKey: false })
    expect(mockWsSend).toHaveBeenCalledTimes(1)
  })

  it('preserves slash-command popover Enter selection inside the textarea composer', () => {
    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )

    const composer = screen.getByTestId('chat-input')
    fireEvent.change(composer, { target: { value: '/spec' } })
    fireEvent.keyDown(composer, { key: 'Enter' })

    expect(mockWsSend).not.toHaveBeenCalled()
    expect(screen.getByTestId('spec-wizard-inner')).toBeInTheDocument()
  })

  it('shows Stop button while streaming, sends { type: "cancel", tab_id }, and exits streaming state', () => {
    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )

    const composer = screen.getByTestId('chat-input')
    fireEvent.change(composer, { target: { value: 'hello world' } })
    fireEvent.keyDown(composer, { key: 'Enter' })

    const stopBtn = screen.getByTestId('chat-stop-btn')
    expect(stopBtn).toBeInTheDocument()
    expect(stopBtn).toHaveAttribute('aria-label', 'Stop response')
    expect(stopBtn).not.toBeDisabled()

    fireEvent.click(stopBtn)

    // The cancel is scoped to the tab whose turn is streaming (Track C item 10).
    const sentTurn = mockWsSend.mock.calls.find(c => c[0]?.messages)?.[0]
    expect(sentTurn?.tab_id).toBeTruthy()
    expect(mockWsSend).toHaveBeenCalledWith({ type: 'cancel', tab_id: sentTurn.tab_id })
    expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
    expect(screen.getByRole('button', { name: 'Send message' })).toBeInTheDocument()
  })

  it('wraps the Row 1 model/provider pill bar and uses accessible light-mode emerald text contrast', () => {
    useAppStore.setState({ defaultChatModel: 'gemini', sideBySideEnabled: false })
    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )

    const geminiPill = screen.getByTestId('chat-pill-gemini')
    expect(geminiPill.parentElement?.className).toContain('flex-wrap')
    expect(geminiPill.className).toContain('text-emerald-700')
    expect(geminiPill.className).toContain('dark:text-emerald-300')

    const talkingToGemini = screen.getByText('gemini')
    expect(talkingToGemini.className).toContain('text-emerald-700')
    expect(talkingToGemini.className).toContain('dark:text-emerald-400')
  })

  it('uses valid sibling buttons for chat sessions, keeps delete buttons visible in the switcher, and labels action buttons', () => {
    Object.defineProperty(window, 'SpeechRecognition', {
      writable: true,
      configurable: true,
      value: vi.fn(),
    })

    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )

    // Add a second session and open the session switcher sheet
    fireEvent.click(screen.getByTestId('new-tab-button'))
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))

    const tabBar = screen.getByTestId('tab-bar')
    const sheet = screen.getByTestId('chat-sessions-sheet')
    // No nested [role="button"] inside any <button>
    expect(tabBar.querySelector('button [role="button"]')).toBeNull()
    expect(tabBar.querySelector('button button')).toBeNull()
    expect(sheet.querySelector('button [role="button"]')).toBeNull()
    expect(sheet.querySelector('button button')).toBeNull()

    const closeTabButtons = Array.from(sheet.querySelectorAll('[data-testid^="close-tab-"]'))
    expect(closeTabButtons).toHaveLength(2)
    closeTabButtons.forEach((btn) => {
      expect(btn.tagName).toBe('BUTTON')
      expect(btn.getAttribute('aria-label')).toMatch(/delete/i)
      // Delete buttons must be visible without hover (not opacity-0)
      expect(btn.className).not.toContain('opacity-0')
    })

    // Action buttons carry descriptive aria-labels
    expect(screen.getByRole('button', { name: /clear.*history/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Close chat' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /attach a file/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /voice input/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /send message/i })).toBeInTheDocument()

    delete (window as unknown as Record<string, unknown>).SpeechRecognition
  })

  it('makes the SpecWizard modal an accessible dialog with Escape and backdrop dismissal', () => {
    render(
      <MemoryRouter>
        <ChatPanel />
      </MemoryRouter>
    )

    const composer = screen.getByTestId('chat-input')
    fireEvent.change(composer, { target: { value: '/spec' } })
    fireEvent.keyDown(composer, { key: 'Enter' })

    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveAttribute('aria-modal', 'true')

    // Escape closes the modal
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()

    // Re-open and test backdrop click dismissal
    fireEvent.change(composer, { target: { value: '/spec' } })
    fireEvent.keyDown(composer, { key: 'Enter' })

    const dialogAgain = screen.getByRole('dialog')
    fireEvent.click(dialogAgain)
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})

describe('Sprint 2 Track 2A: Layout lazy ChatPanel, skip link, and synced Cmd+1..8 shortcuts', () => {
  it('renders a Skip to main content link targeting #main-content', () => {
    useAppStore.setState({ chatOpen: false })
    render(
      <MemoryRouter>
        <Layout />
      </MemoryRouter>
    )

    const skipLink = screen.getByRole('link', { name: 'Skip to main content' })
    expect(skipLink).toHaveAttribute('href', '#main-content')
    const main = document.getElementById('main-content')
    expect(main?.tagName).toBe('MAIN')
  })

  it('lazy-mounts ChatPanel only once chatOpen becomes true and keeps it mounted when toggled closed', async () => {
    const mockedGet = vi.mocked(api.get)
    useAppStore.setState({ chatOpen: false })
    render(
      <MemoryRouter>
        <Layout />
      </MemoryRouter>
    )

    // Not mounted initially when chat is closed (no /chat/history hydration call)
    expect(screen.queryByTestId('chat-input')).toBeNull()
    expect(mockedGet).not.toHaveBeenCalledWith('/chat/history')

    // Open chat -> lazy ChatPanel mounts and hydrates history
    await act(async () => {
      useAppStore.setState({ chatOpen: true })
    })
    await waitFor(() => {
      expect(screen.getByTestId('chat-input')).toBeInTheDocument()
    })
    expect(mockedGet).toHaveBeenCalledWith('/chat/history')

    // Create a second session, close chat, re-open chat -> session state is preserved
    fireEvent.click(screen.getByTestId('new-tab-button'))
    expect(screen.getByTestId('session-count-badge')).toHaveTextContent('2')

    await act(async () => {
      useAppStore.setState({ chatOpen: false })
    })
    expect(screen.queryByTestId('chat-input')).toBeNull()

    await act(async () => {
      useAppStore.setState({ chatOpen: true })
    })
    await waitFor(() => {
      expect(screen.getByTestId('chat-input')).toBeInTheDocument()
    })
    expect(screen.getByTestId('session-count-badge')).toHaveTextContent('2')
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    expect(screen.getAllByTestId(/^close-tab-/)).toHaveLength(2)
  })

  it('syncs Cmd+1..8 shortcuts with visible sidebar order', () => {
    useAppStore.setState({ chatOpen: false })
    render(
      <MemoryRouter>
        <Layout />
      </MemoryRouter>
    )

    const expectedRoutes = [
      '/',
      '/chat',
      '/specs',
      '/tasks',
      '/agents',
      '/activity',
      '/costs',
      '/settings',
    ]

    expectedRoutes.forEach((route, idx) => {
      mockNavigate.mockClear()
      fireEvent.keyDown(document, { key: String(idx + 1), metaKey: true })
      expect(mockNavigate).toHaveBeenCalledWith(route)
    })
  })
})

describe('Sprint 2 Track 2A: TopBar stability, accessibility, and mobile search', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders Quick capture instead of Add task and shows Open chat only while chat is closed', () => {
    useAppStore.setState({ chatOpen: false })
    render(
      <MemoryRouter>
        <TopBar />
      </MemoryRouter>
    )

    const quickCaptureBtn = screen.getByRole('button', { name: 'Quick capture' })
    expect(quickCaptureBtn).toHaveAttribute('aria-label', 'Quick capture')
    expect(screen.queryByTestId('topbar-add-task-btn')).toBeNull()
    expect(screen.queryByRole('button', { name: /add task/i })).toBeNull()

    const openChatBtn = screen.getByRole('button', { name: 'Toggle chat' })
    expect(openChatBtn).toBeInTheDocument()

    act(() => {
      useAppStore.setState({ chatOpen: true })
    })
    expect(screen.queryByRole('button', { name: 'Toggle chat' })).toBeNull()
    expect(screen.queryByTestId('topbar-toggle-chat-btn')).toBeNull()
  })

  it('renders a compact mobile search icon button that opens universal search', () => {
    useAppStore.setState({ commandPaletteOpen: false })
    render(
      <MemoryRouter>
        <TopBar />
      </MemoryRouter>
    )

    const mobileSearchBtn = screen.getByTestId('topbar-mobile-search-btn')
    expect(mobileSearchBtn).toHaveAttribute('aria-label', 'Search yourOS')
    expect(mobileSearchBtn.className).toContain('sm:hidden')
    fireEvent.click(mobileSearchBtn)
    expect(useAppStore.getState().commandPaletteOpen).toBe(true)
  })

  it('does not schedule an unused 60-second setInterval tick', () => {
    const intervalSpy = vi.spyOn(globalThis, 'setInterval')
    render(
      <MemoryRouter>
        <TopBar />
      </MemoryRouter>
    )

    const sixtySecCalls = intervalSpy.mock.calls.filter((call) => call[1] === 60_000)
    expect(sixtySecCalls).toHaveLength(0)
  })
})

describe('Sprint 2 Track 2A: PrivacyPolicy without react-markdown', () => {
  it('does not import react-markdown and renders all semantic structures from PRIVACY.md', () => {
    const sourcePath = resolve(process.cwd(), 'src/pages/PrivacyPolicy.tsx')
    const source = readFileSync(sourcePath, 'utf8')
    expect(source).not.toContain('react-markdown')

    const { container } = render(
      <MemoryRouter>
        <PrivacyPolicy />
      </MemoryRouter>
    )

    const content = screen.getByTestId('privacy-content')
    expect(within(content).getByRole('heading', { level: 1 })).toHaveTextContent(/Privacy/i)
    expect(content.querySelectorAll('h2').length).toBeGreaterThanOrEqual(4)
    expect(content.querySelectorAll('h3').length).toBeGreaterThanOrEqual(5)
    expect(content.querySelector('table')).toBeTruthy()
    expect(content.querySelector('pre')).toBeTruthy()
    expect(content.querySelectorAll('ul').length).toBeGreaterThanOrEqual(2)
    expect(content.querySelector('strong')).toBeTruthy()
    expect(content.querySelector('code')).toBeTruthy()
    expect(content.querySelector('em')).toBeTruthy()
    expect(content.querySelector('hr')).toBeTruthy()
    expect(container.textContent).toContain('There is no telemetry.')
  })
})
