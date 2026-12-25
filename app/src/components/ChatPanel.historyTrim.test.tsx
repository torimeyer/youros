/**
 * History trimmed notice in ChatPanel.
 *
 * When older messages are left out to keep the chat within size limits,
 * the active tab shows a dismissible plain-English notice and ignores
 * frames belonging to other tabs.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({ tabs: [], active_tab_id: '' }),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('./MemoryPill', () => ({
  default: () => null,
}))

Element.prototype.scrollIntoView = vi.fn()

const mockConnect = vi.fn()
const mockDisconnect = vi.fn()
const mockSend = vi.fn()
let mockLastMessage: Record<string, unknown> | null = null

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: mockConnect,
    disconnect: mockDisconnect,
    send: mockSend,
    get lastMessage() {
      return mockLastMessage
    },
    isConnected: true,
  }),
}))

let uuidCounter = 0
vi.stubGlobal('crypto', {
  randomUUID: () => `trim-uuid-${++uuidCounter}`,
})

describe('ChatPanel history trimmed notice', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    uuidCounter = 0
    mockLastMessage = null
    localStorage.clear()
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 380,
      isResizing: false,
      defaultChatModel: 'claude',
    })
  })

  function sendPrompt(text: string) {
    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: text } })
    fireEvent.keyDown(input, { key: 'Enter' })
  }

  it('renders plain-English notice on history_trimmed for active tab and dismisses cleanly', () => {
    const { rerender } = render(<ChatPanel />)

    sendPrompt('hello there')
    const firstSend = mockSend.mock.calls.find(c => c[0]?.messages)
    expect(firstSend).toBeTruthy()
    const tabId = firstSend![0].tab_id as string

    mockLastMessage = {
      type: 'history_trimmed',
      tab_id: tabId,
      omitted_count: 4,
      reason: 'size',
      message: 'Left out 4 older messages to keep this chat within size limits.',
    }
    rerender(<ChatPanel />)

    const notice = screen.getByTestId('history-trimmed-notice')
    expect(notice).toBeInTheDocument()
    expect(notice).toHaveAttribute('role', 'status')
    expect(notice.textContent).toContain('Left out 4 older messages to keep this chat within size limits.')

    const dismissBtn = screen.getByRole('button', { name: 'Dismiss notice' })
    fireEvent.click(dismissBtn)
    expect(screen.queryByTestId('history-trimmed-notice')).not.toBeInTheDocument()
  })

  it('ignores history_trimmed frames for other tabs', () => {
    const { rerender } = render(<ChatPanel />)

    sendPrompt('check tab scoping')
    const firstSend = mockSend.mock.calls.find(c => c[0]?.messages)
    const activeTabId = firstSend![0].tab_id as string

    mockLastMessage = {
      type: 'history_trimmed',
      tab_id: `${activeTabId}-other`,
      omitted_count: 7,
      reason: 'count',
      message: 'Left out 7 older messages to keep this chat within size limits.',
    }
    rerender(<ChatPanel />)

    expect(screen.queryByTestId('history-trimmed-notice')).not.toBeInTheDocument()
  })

  it('hides the notice when switching to a new tab that has none', () => {
    const { rerender } = render(<ChatPanel />)

    sendPrompt('long thread')
    const firstSend = mockSend.mock.calls.find(c => c[0]?.messages)
    const tabId = firstSend![0].tab_id as string

    mockLastMessage = {
      type: 'history_trimmed',
      tab_id: tabId,
      omitted_count: 1,
      reason: 'size',
      message: 'Left out 1 older message to keep this chat within size limits.',
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('history-trimmed-notice')).toBeInTheDocument()

    // Start a new chat tab; the new tab has no trim notice.
    fireEvent.click(screen.getByTestId('new-tab-button'))
    expect(screen.queryByTestId('history-trimmed-notice')).not.toBeInTheDocument()
  })
})
