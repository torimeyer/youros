import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'

const mockCopyTextToClipboard = vi.fn<(text: string) => Promise<boolean>>()

vi.mock('../lib/clipboard', () => ({
  copyTextToClipboard: (text: string) => mockCopyTextToClipboard(text),
}))

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({ tabs: [], active_tab_id: '' }),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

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

const mockMemoryPillProps: Array<{
  onOpenDrawer?: () => void
  refreshKey?: number
  isOpen?: boolean
}> = []

vi.mock('./MemoryPill', () => ({
  default: (props: {
    onOpenDrawer?: () => void
    refreshKey?: number
    isOpen?: boolean
  }) => {
    mockMemoryPillProps.push(props)
    return (
      <button
        type="button"
        data-testid="mock-memory-pill"
        data-refresh-key={String(props.refreshKey ?? 0)}
        data-open={String(Boolean(props.isOpen))}
        onClick={() => props.onOpenDrawer?.()}
      >
        Memory
      </button>
    )
  },
}))

const mockMemoryDrawerProps: Array<{
  open: boolean
  initialTab?: 'memory' | 'decisions'
  prefillDecision?: { key?: string; value?: string; reason?: string; sourceProvider?: string } | null
}> = []

vi.mock('./MemoryDrawer', () => ({
  default: (props: {
    open: boolean
    onClose: () => void
    onMutated?: () => void
    initialTab?: 'memory' | 'decisions'
    prefillDecision?: { key?: string; value?: string; reason?: string; sourceProvider?: string } | null
  }) => {
    mockMemoryDrawerProps.push({
      open: props.open,
      initialTab: props.initialTab,
      prefillDecision: props.prefillDecision,
    })
    return props.open ? (
      <div
        data-testid="mock-memory-drawer"
        data-initial-tab={props.initialTab ?? 'memory'}
        data-prefill-value={props.prefillDecision?.value ?? ''}
        data-prefill-provider={props.prefillDecision?.sourceProvider ?? ''}
      >
        <button type="button" data-testid="mock-memory-mutate" onClick={() => props.onMutated?.()}>
          Mutate
        </button>
        <button type="button" data-testid="mock-memory-close" onClick={props.onClose}>
          Close
        </button>
      </div>
    ) : null
  },
}))

Element.prototype.scrollIntoView = vi.fn()

let uuidCounter = 0
vi.stubGlobal('crypto', {
  randomUUID: () => `copy-uuid-${++uuidCounter}`,
})

describe('ChatPanel full-response Copy button and MemoryDrawer wiring', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    uuidCounter = 0
    mockLastMessage = null
    mockMemoryPillProps.length = 0
    mockMemoryDrawerProps.length = 0
    mockCopyTextToClipboard.mockResolvedValue(true)
    localStorage.clear()
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 420,
      isResizing: false,
      defaultChatModel: 'claude',
      sideBySideEnabled: false,
    })
    useRunningAgentsStore.setState({
      count: 0,
      agents: [],
      connected: false,
      lastUpdatedAt: null,
      lastTerminatedAgent: null,
    })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('copies the full raw markdown of a collapsed >300-char assistant response and shows Copied feedback for 2s', async () => {
    vi.useFakeTimers()
    const longMarkdown =
      '## Full Summary\n\n' +
      'This paragraph is intentionally very long so CollapsibleText collapses it at 300 characters. '.repeat(6) +
      '\n\n**Final conclusion at the very end.**'
    expect(longMarkdown.length).toBeGreaterThan(300)

    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([
        { id: 'u1', role: 'user', content: 'Summarize everything' },
        {
          id: 'a1',
          role: 'assistant',
          content: longMarkdown,
          model: 'claude',
          model_id: 'claude-opus-5-5',
          model_label: 'Opus 5.5',
        },
      ]),
    )

    render(<ChatPanel />)

    // Verify the bubble is collapsed at 300 chars.
    expect(screen.getByRole('button', { name: 'Show more' })).toBeInTheDocument()

    const copyBtn = screen.getByTestId('copy-message-a1')
    expect(copyBtn).toBeInTheDocument()
    expect(copyBtn).toHaveAttribute('aria-label', 'Copy full response')
    expect(copyBtn).toHaveTextContent('Copy')
    expect(copyBtn.className).toContain('min-h-[44px]')
    expect(copyBtn.className).toContain('min-w-[44px]')
    expect(copyBtn.className).toContain('lg:min-h-7')

    await act(async () => {
      fireEvent.click(copyBtn)
    })

    expect(mockCopyTextToClipboard).toHaveBeenCalledTimes(1)
    expect(mockCopyTextToClipboard).toHaveBeenCalledWith(longMarkdown)
    expect(copyBtn).toHaveTextContent('Copied')
    const liveStatus = screen.getByRole('status')
    expect(liveStatus).toHaveAttribute('aria-live', 'polite')
    expect(liveStatus).toHaveTextContent('Copied full response')

    // After 2 seconds, resets back to Copy.
    act(() => {
      vi.advanceTimersByTime(2000)
    })
    expect(copyBtn).toHaveTextContent('Copy')
  })

  it('hides the Copy button while the assistant bubble is streaming and shows it after done', () => {
    const { rerender } = render(<ChatPanel />)

    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: 'hello' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    // Token arrives while stream is still open.
    mockLastMessage = { type: 'token', data: 'Working on it...' }
    rerender(<ChatPanel />)

    expect(screen.getByText('Working on it...')).toBeInTheDocument()
    expect(document.querySelector('[data-testid^="copy-message-"]')).toBeNull()

    // Stream completes -> Copy button appears.
    mockLastMessage = { type: 'done' }
    rerender(<ChatPanel />)

    const copyBtn = document.querySelector('[data-testid^="copy-message-"]')
    expect(copyBtn).not.toBeNull()
    expect(copyBtn?.textContent).toContain('Copy')
  })

  it('does not render a permanent MemoryPill and opens MemoryDrawer from the inline memory updated note', () => {
    const { rerender } = render(<ChatPanel />)

    expect(screen.queryByTestId('mock-memory-pill')).toBeNull()
    expect(screen.queryByTestId('chat-memory-updated-note')).toBeNull()
    expect(screen.queryByTestId('mock-memory-drawer')).toBeNull()

    // WS memory_added reveals the subtle one-line note with a Manage button.
    mockLastMessage = { type: 'memory_added', data: 'Prefer dark mode' }
    rerender(<ChatPanel />)

    const note = screen.getByTestId('chat-memory-updated-note')
    expect(note).toHaveTextContent('Memory updated: Prefer dark mode')

    // Clicking Manage opens MemoryDrawer.
    fireEvent.click(screen.getByTestId('chat-memory-manage-btn'))
    expect(screen.getByTestId('mock-memory-drawer')).toBeInTheDocument()

    // Closing drawer hides it.
    fireEvent.click(screen.getByTestId('mock-memory-close'))
    expect(screen.queryByTestId('mock-memory-drawer')).toBeNull()

    // Dismissing hides the note cleanly.
    fireEvent.click(screen.getByTestId('chat-memory-dismiss-btn'))
    expect(screen.queryByTestId('chat-memory-updated-note')).toBeNull()
  })

  it('renders a Decide button next to Copy with touch sizing and opens MemoryDrawer on Decisions tab prefilled', () => {
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([
        { id: 'u1', role: 'user', content: 'Which auth approach should we use?' },
        {
          id: 'a1',
          role: 'assistant',
          content: '## Recommendation\n\nUse passkeys with session cookies for mobile sign-in. We can revisit OAuth later if needed.',
          model: 'codex',
          model_id: 'codex',
          model_label: 'Codex',
        },
      ]),
    )

    render(<ChatPanel />)

    const copyBtn = screen.getByTestId('copy-message-a1')
    expect(copyBtn.className).toContain('min-h-[44px]')
    expect(copyBtn.className).toContain('min-w-[44px]')
    expect(copyBtn.className).toContain('lg:min-h-7')
    expect(copyBtn.className).toContain('pointer-coarse:min-h-[44px]')
    expect(copyBtn.className).toContain('pointer-coarse:min-w-[44px]')

    const decideBtn = screen.getByTestId('save-decision-a1')
    expect(decideBtn).toBeInTheDocument()
    expect(decideBtn).toHaveTextContent('Decide')
    expect(decideBtn.className).toContain('min-h-[44px]')
    expect(decideBtn.className).toContain('min-w-[44px]')
    expect(decideBtn.className).toContain('lg:min-h-7')
    expect(decideBtn.className).toContain('pointer-coarse:min-h-[44px]')
    expect(decideBtn.className).toContain('pointer-coarse:min-w-[44px]')

    fireEvent.click(decideBtn)

    const drawer = screen.getByTestId('mock-memory-drawer')
    expect(drawer).toBeInTheDocument()
    expect(drawer).toHaveAttribute('data-initial-tab', 'decisions')
    expect(drawer).toHaveAttribute('data-prefill-provider', 'codex')
    expect(drawer.getAttribute('data-prefill-value')).toContain('Use passkeys with session cookies for mobile sign-in.')
  })

  it('preserves underscores inside technical identifiers when drafting a Decide prefill', () => {
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([
        { id: 'u2', role: 'user', content: 'How should we key the database?' },
        {
          id: 'a2',
          role: 'assistant',
          content: 'Set `DATABASE_URL` and index `user_id` for _fast_ lookups. Extra details follow.',
          model: 'claude',
          model_id: 'claude-sonnet',
          model_label: 'Sonnet',
        },
      ]),
    )

    render(<ChatPanel />)
    fireEvent.click(screen.getByTestId('save-decision-a2'))

    const drawer = screen.getByTestId('mock-memory-drawer')
    expect(drawer).toHaveAttribute('data-initial-tab', 'decisions')
    expect(drawer.getAttribute('data-prefill-value')).toBe(
      'Set DATABASE_URL and index user_id for fast lookups.',
    )
  })
})
