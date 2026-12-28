import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ChatPanel } from '../ChatPanel'

// Mock useWebSocket
vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: vi.fn(),
    disconnect: vi.fn(),
    send: vi.fn(),
    lastMessage: null,
    isConnected: true,
  }),
}))

// MemoryPill uses useNavigate which requires a Router context.
// This test file does not wrap with a Router, so mock the component out.
vi.mock('../MemoryPill', () => ({
  default: () => null,
}))

// Mock markdown lib
vi.mock('../../lib/markdown', () => ({
  renderMarkdown: (text: string) => text,
  renderTextWithMarkdown: (text: string) => text,
}))

// Mock zustand store
vi.mock('../../stores/app', () => {
  const store = {
    chatOpen: true,
    toggleChat: vi.fn(),
    chatWidth: 500,
    setChatWidth: vi.fn(),
    chatStepsWideOverride: null,
    setChatStepsWideOverride: vi.fn(),
    isResizing: false,
    setIsResizing: vi.fn(),
    defaultChatModel: 'claude',
    setDefaultChatModel: vi.fn(),
    displayOsName: () => 'yourOS',
  }
  return {
    useAppStore: (selector?: (s: typeof store) => unknown) => selector ? selector(store) : store,
  }
})

beforeEach(() => {
  localStorage.clear()
  // jsdom doesn't implement scrollIntoView
  Element.prototype.scrollIntoView = vi.fn()
})

describe('ChatPanel tabs', () => {
  it('renders one session by default', () => {
    render(<ChatPanel />)
    const tabBar = screen.getByTestId('tab-bar')
    // Active untitled chat trigger shows "Chats" (no doubled "New chat") and "+" button is visible
    expect(within(tabBar).getByTestId('session-switcher-trigger')).toHaveTextContent('Chats')
    expect(within(tabBar).getByTestId('new-tab-button')).toBeInTheDocument()
    expect(within(tabBar).queryByTestId('session-count-badge')).toBeNull()
  })

  it('default session displays as "Chats" in the trigger', () => {
    render(<ChatPanel />)
    expect(screen.getByTestId('session-switcher-trigger')).toHaveTextContent('Chats')
  })

  it('creates a new session when the "+" button is clicked', async () => {
    const user = userEvent.setup()
    render(<ChatPanel />)
    const newTabBtn = screen.getByTestId('new-tab-button')
    await user.click(newTabBtn)

    // Session count badge shows 2, and opening the switcher shows 2 session rows
    expect(screen.getByTestId('session-count-badge')).toHaveTextContent('2')
    await user.click(screen.getByTestId('session-switcher-trigger'))
    const sheet = screen.getByTestId('chat-sessions-sheet')
    const rows = sheet.querySelectorAll('[data-testid^="tab-"]')
    expect(rows.length).toBe(2)
  })

  it('switches between sessions', async () => {
    const user = userEvent.setup()
    render(<ChatPanel />)

    // Create a second session
    const newTabBtn = screen.getByTestId('new-tab-button')
    await user.click(newTabBtn)

    await user.click(screen.getByTestId('session-switcher-trigger'))
    const sheet = screen.getByTestId('chat-sessions-sheet')
    const rows = Array.from(sheet.querySelectorAll('[data-testid^="tab-"]'))
    expect(rows.length).toBe(2)

    // Click the first session row to switch back
    await user.click(rows[0])
    expect(screen.queryByTestId('chat-sessions-sheet')).toBeNull()
  })

  it('does not show inline close buttons in the collapsed trigger bar', () => {
    render(<ChatPanel />)
    const tabBar = screen.getByTestId('tab-bar')
    const closeButtons = tabBar.querySelectorAll('[data-testid^="close-tab-"]')
    expect(closeButtons.length).toBe(0)
  })

  it('shows row action menus with delete buttons inside the switcher when multiple sessions exist', async () => {
    const user = userEvent.setup()
    render(<ChatPanel />)

    // Add a second session
    await user.click(screen.getByTestId('new-tab-button'))
    await user.click(screen.getByTestId('session-switcher-trigger'))

    const sheet = screen.getByTestId('chat-sessions-sheet')
    const menuButtons = sheet.querySelectorAll('[data-testid^="chat-row-menu-"]')
    expect(menuButtons.length).toBe(2)
    await user.click(menuButtons[0])
    expect(sheet.querySelectorAll('[data-testid^="close-tab-"]').length).toBe(1)
  })

  it('deletes a session when its delete button is clicked', async () => {
    const user = userEvent.setup()
    render(<ChatPanel />)

    // Add a second session
    await user.click(screen.getByTestId('new-tab-button'))
    await user.click(screen.getByTestId('session-switcher-trigger'))

    const sheet = screen.getByTestId('chat-sessions-sheet')
    let menuButtons = sheet.querySelectorAll('[data-testid^="chat-row-menu-"]')
    expect(menuButtons.length).toBe(2)

    // Delete the first (empty) session via its row menu
    await user.click(menuButtons[0])
    const deleteBtn = sheet.querySelector('[data-testid^="close-tab-"]') as HTMLElement
    await user.click(deleteBtn)

    // Only one session remains, so count badge disappears
    expect(screen.queryByTestId('session-count-badge')).toBeNull()
    menuButtons = sheet.querySelectorAll('[data-testid^="chat-row-menu-"]')
    expect(menuButtons.length).toBe(1)
  })

  it('cannot delete the last remaining session', async () => {
    const user = userEvent.setup()
    render(<ChatPanel />)
    await user.click(screen.getByTestId('session-switcher-trigger'))
    const sheet = screen.getByTestId('chat-sessions-sheet')
    const menuButtons = sheet.querySelectorAll('[data-testid^="chat-row-menu-"]')
    expect(menuButtons.length).toBe(1)

    await user.click(menuButtons[0])
    const deleteBtn = sheet.querySelector('[data-testid^="close-tab-"]') as HTMLElement
    await user.click(deleteBtn)
    expect(sheet.querySelectorAll('[data-testid^="tab-"]').length).toBe(1)
  })

  it('each session has independent messages', async () => {
    const user = userEvent.setup()
    render(<ChatPanel />)

    // Type a message in the first session input
    const input = screen.getByTestId('chat-input')
    await user.type(input, 'Hello from tab one')
    expect(input).toHaveValue('Hello from tab one')

    // Create a new session
    await user.click(screen.getByTestId('new-tab-button'))

    // The new session should show the empty state message and a fresh composer
    expect(screen.getByText(/Talking to/)).toBeInTheDocument()
    expect(screen.getByTestId('chat-input')).toHaveValue('')
  })

  it('active session is visually distinct inside the switcher', async () => {
    const user = userEvent.setup()
    render(<ChatPanel />)

    // Add a second session
    await user.click(screen.getByTestId('new-tab-button'))
    await user.click(screen.getByTestId('session-switcher-trigger'))

    const sheet = screen.getByTestId('chat-sessions-sheet')
    const rows = Array.from(sheet.querySelectorAll('[data-testid^="tab-"]'))
    expect(rows.length).toBe(2)
    // The second session (newly created) is active and highlighted with the blue left accent
    expect(rows[1].className).toContain('border-l-blue-600')
    expect(rows[0].className).not.toContain('border-l-blue-600')
  })
})
