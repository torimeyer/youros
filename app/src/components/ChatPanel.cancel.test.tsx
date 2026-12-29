/**
 * Stop button scoping (Track C item 10).
 *
 * The Stop button must tell the server which tab to stop, and a late
 * "stopped" done frame from the old turn must not end the next turn early.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'

// Mirror the mocks from ChatPanel.test.tsx so history hydration and the
// websocket hook behave deterministically.
vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({ tabs: [], active_tab_id: '' }),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

// MemoryPill uses useNavigate which requires a Router context not present in unit tests.
vi.mock('./MemoryPill', () => ({
  default: () => null,
}))

// scrollIntoView is not implemented in jsdom.
Element.prototype.scrollIntoView = vi.fn()

const mockConnect = vi.fn()
const mockSend = vi.fn()
let mockLastMessage: Record<string, unknown> | null = null

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: mockConnect,
    send: mockSend,
    get lastMessage() {
      return mockLastMessage
    },
    isConnected: true,
  }),
}))

let uuidCounter = 0
vi.stubGlobal('crypto', {
  randomUUID: () => `test-uuid-${++uuidCounter}`,
})

describe('ChatPanel stop button scoping', () => {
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

  afterEach(() => {
    vi.useRealTimers()
  })

  function sendPrompt(text: string) {
    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: text } })
    fireEvent.keyDown(input, { key: 'Enter' })
  }

  it('sends the tab id with the cancel and ignores a late cancelled done for the next turn', () => {
    const { rerender } = render(<ChatPanel />)

    sendPrompt('first question')
    const firstSend = mockSend.mock.calls.find(c => c[0]?.messages)
    expect(firstSend).toBeTruthy()
    const tabId = firstSend![0].tab_id as string
    expect(tabId).toBeTruthy()

    mockLastMessage = { type: 'token', data: 'partial', tab_id: tabId }
    rerender(<ChatPanel />)

    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    const cancelCall = mockSend.mock.calls.find(c => c[0]?.type === 'cancel')
    expect(cancelCall).toBeTruthy()
    expect(cancelCall![0]).toEqual({ type: 'cancel', tab_id: tabId, assistant_message_id: firstSend![0].assistant_message_id })

    // Next turn starts before the server's cancel ack arrives.
    sendPrompt('second question')
    expect(screen.getByTestId('chat-stop-btn')).toBeInTheDocument()

    // Late ack for the stopped turn must not end the new turn.
    mockLastMessage = { type: 'cancelled', tab_id: tabId }
    rerender(<ChatPanel />)
    mockLastMessage = { type: 'done', cancelled: true, tab_id: tabId }
    rerender(<ChatPanel />)
    expect(screen.getByTestId('chat-stop-btn')).toBeInTheDocument()

    // The real done for the new turn still ends it.
    mockLastMessage = { type: 'token', data: 'new answer', tab_id: tabId }
    rerender(<ChatPanel />)
    mockLastMessage = { type: 'done', tab_id: tabId }
    rerender(<ChatPanel />)
    expect(screen.queryByTestId('chat-stop-btn')).not.toBeInTheDocument()
  })
})
