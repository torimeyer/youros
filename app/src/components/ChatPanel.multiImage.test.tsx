import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor, within } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'

const { mockSend, mockGet, mockPut } = vi.hoisted(() => ({
  mockSend: vi.fn(),
  mockGet: vi.fn(),
  mockPut: vi.fn(),
}))

vi.mock('../lib/api', () => ({
  api: {
    get: mockGet,
    post: vi.fn().mockResolvedValue({}),
    put: mockPut,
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
    disconnect: vi.fn(),
    send: mockSend,
    lastMessage: null,
    isConnected: true,
  }),
}))

Element.prototype.scrollIntoView = vi.fn()

function sentPayloads() {
  return mockSend.mock.calls.map(([payload]) => payload as Record<string, any>)
}

describe('ChatPanel multiple pictures', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mockGet.mockImplementation((url: string) => {
      if (url.includes('/chat/history')) {
        return Promise.resolve({
          active_tab_id: 'tab-1',
          tabs: [
            {
              id: 'tab-1',
              name: 'Chat 1',
              messages: [{ id: 'm0', role: 'assistant', content: 'Ready for pictures' }],
            },
          ],
        })
      }
      if (url.includes('/models')) {
        return Promise.resolve({ providers: {} })
      }
      return Promise.resolve({})
    })
    mockPut.mockResolvedValue({})
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 420,
      isResizing: false,
      defaultChatModel: 'claude',
    })
  })

  it('enables multi-file selection on the hidden image file input', () => {
    render(<ChatPanel />)
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')
    expect(picker).not.toBeNull()
    expect(picker!.multiple).toBe(true)
  })

  it('selects multiple pictures at once, appends more, removes one individually, and sends all remaining over WebSocket', async () => {
    render(<ChatPanel />)
    await screen.findByText('Ready for pictures')
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!

    const file1 = new File(['png-one'], 'one.png', { type: 'image/png' })
    const file2 = new File(['jpg-two'], 'two.jpg', { type: 'image/jpeg' })
    await act(async () => {
      fireEvent.change(picker, { target: { files: [file1, file2] } })
    })

    const preview = await screen.findByTestId('pending-images-preview')
    await waitFor(() => {
      expect(within(preview).getAllByRole('img')).toHaveLength(2)
    })

    // Picking another picture appends rather than replacing.
    const file3 = new File(['webp-three'], 'three.webp', { type: 'image/webp' })
    await act(async () => {
      fireEvent.change(picker, { target: { files: [file3] } })
    })
    await waitFor(() => {
      expect(within(preview).getAllByRole('img')).toHaveLength(3)
    })

    // Remove the middle picture; first and third stay.
    fireEvent.click(within(preview).getByRole('button', { name: 'Remove image 2' }))
    expect(within(preview).getAllByRole('img')).toHaveLength(2)

    // Send with text.
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Compare these two' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))

    // Pending preview clears.
    expect(screen.queryByTestId('pending-images-preview')).toBeNull()

    // Sent WebSocket payload carries both data URLs in `images`.
    const lastSent = sentPayloads().find((p) => Array.isArray(p.messages))
    expect(lastSent).toBeDefined()
    const userMsg = lastSent!.messages.at(-1)
    expect(userMsg.content).toBe('Compare these two')
    expect(Array.isArray(userMsg.images)).toBe(true)
    expect(userMsg.images).toHaveLength(2)
    expect(userMsg.images[0]).toMatch(/^data:image\/png;base64,/)
    expect(userMsg.images[1]).toMatch(/^data:image\/webp;base64,/)

    // User bubble renders both images in the grid.
    const grid = await screen.findByTestId('message-image-grid')
    expect(within(grid).getAllByRole('img')).toHaveLength(2)
  })

  it('appends multiple pasted images from the clipboard', async () => {
    render(<ChatPanel />)
    await screen.findByText('Ready for pictures')
    const input = screen.getByTestId('chat-input')

    const imgA = new File(['a-bytes'], 'a.png', { type: 'image/png' })
    const imgB = new File(['b-bytes'], 'b.png', { type: 'image/png' })
    const clipboardData = {
      items: [
        { type: 'image/png', getAsFile: () => imgA },
        { type: 'image/png', getAsFile: () => imgB },
      ],
    }

    await act(async () => {
      fireEvent.paste(input, { clipboardData })
    })

    const preview = await screen.findByTestId('pending-images-preview')
    await waitFor(() => {
      expect(within(preview).getAllByRole('img')).toHaveLength(2)
    })
  })

  it('allows sending multiple pictures with no text and preserves single-image compatibility', async () => {
    render(<ChatPanel />)
    await screen.findByText('Ready for pictures')
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!

    const file1 = new File(['only-one'], 'solo.png', { type: 'image/png' })
    await act(async () => {
      fireEvent.change(picker, { target: { files: [file1] } })
    })

    // Single pending image still exposes alt="Pasted" for existing tests.
    await screen.findByAltText('Pasted')

    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const lastSent = sentPayloads().find((p) => Array.isArray(p.messages))
    expect(lastSent).toBeDefined()
    const userMsg = lastSent!.messages.at(-1)
    expect(userMsg.image).toMatch(/^data:image\/png;base64,/)
    expect(userMsg.images).toEqual([userMsg.image])
  })
})
