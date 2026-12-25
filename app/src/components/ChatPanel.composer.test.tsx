import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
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

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: vi.fn(),
    send: vi.fn(),
    lastMessage: null,
    isConnected: true,
  }),
}))

Element.prototype.scrollIntoView = vi.fn()

describe('ChatPanel composer layout', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 360,
      isResizing: false,
      defaultChatModel: 'claude',
    })
  })

  it('stacks the full-width textarea above a separate bottom toolbar so narrow drawers never squish input', () => {
    render(<ChatPanel />)

    const composer = screen.getByTestId('chat-composer')
    const input = screen.getByTestId('chat-input')
    const toolbar = screen.getByTestId('chat-composer-toolbar')

    expect(composer).toContainElement(input)
    expect(composer).toContainElement(toolbar)

    // Input must span full width and NOT live inside the button toolbar
    expect(input.className).toContain('w-full')
    expect(toolbar).not.toContainElement(input)

    // Input container and toolbar should be stacked children of the composer card
    const inputWrapper = input.parentElement
    expect(inputWrapper).not.toBeNull()
    expect(inputWrapper?.className).toContain('w-full')
    expect(inputWrapper).not.toContainElement(toolbar)
    expect(composer.className).not.toMatch(/\bflex\b/)
  })

  it('keeps Send, Attach, and GIF buttons accessible inside the bottom toolbar', () => {
    render(<ChatPanel />)

    const toolbar = screen.getByTestId('chat-composer-toolbar')
    expect(within(toolbar).getByTestId('chat-send-btn')).toBeInTheDocument()
    expect(within(toolbar).getByTestId('attach-btn')).toBeInTheDocument()
    expect(within(toolbar).getByRole('button', { name: 'Search GIFs' })).toBeInTheDocument()
  })
})
