import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'

const mockApiPost = vi.fn()
const mockApiGet = vi.fn()

vi.mock('../lib/api', () => ({
  api: {
    get: (...args: unknown[]) => mockApiGet(...args),
    post: (...args: unknown[]) => mockApiPost(...args),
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

vi.mock('./MemoryDrawer', () => ({
  default: (props: {
    open: boolean
    onClose: () => void
    initialTab?: 'memory' | 'decisions'
  }) =>
    props.open ? (
      <div
        data-testid="mock-memory-drawer"
        data-initial-tab={props.initialTab ?? 'memory'}
      >
        <button type="button" data-testid="mock-memory-close" onClick={props.onClose}>
          Close
        </button>
      </div>
    ) : null,
}))

Element.prototype.scrollIntoView = vi.fn()

let uuidCounter = 0
vi.stubGlobal('crypto', {
  randomUUID: () => `decision-uuid-${++uuidCounter}`,
})

describe('ChatPanel automatic decision detection bar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    uuidCounter = 0
    mockLastMessage = null
    mockApiGet.mockResolvedValue({ tabs: [], active_tab_id: '' })
    mockApiPost.mockResolvedValue({ ok: true })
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

  it('shows Saved decision bar on decision_saved, supports Undo, Manage (Decisions tab), and Dismiss', async () => {
    const { rerender } = render(<ChatPanel />)

    mockLastMessage = {
      type: 'decision_saved',
      data: {
        decision: {
          id: 'dec-10',
          key: 'Database',
          normalized_key: 'database',
          value: 'SQLite',
        },
        superseded_previous: false,
        previous_entry: null,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    const bar = screen.getByTestId('chat-decision-updated-note')
    expect(bar).toHaveTextContent('Saved decision: Database')

    // Manage opens MemoryDrawer on Decisions tab.
    fireEvent.click(screen.getByTestId('chat-decision-manage-btn'))
    expect(screen.getByTestId('mock-memory-drawer')).toHaveAttribute('data-initial-tab', 'decisions')
    fireEvent.click(screen.getByTestId('mock-memory-close'))

    // Undo posts to /decisions/undo with exact concurrency guards and clears bar.
    fireEvent.click(screen.getByTestId('chat-decision-undo-btn'))
    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/decisions/undo', {
        key: 'Database',
        expected_current_id: 'dec-10',
        previous_entry: null,
        expected_repo_root: '/tmp/project-a',
      })
    })
    await waitFor(() => {
      expect(screen.queryByTestId('chat-decision-updated-note')).toBeNull()
    })

    // Superseded decision shows Updated decision and Dismiss clears it.
    mockLastMessage = {
      type: 'decision_saved',
      data: {
        decision: {
          id: 'dec-11',
          key: 'Database',
          normalized_key: 'database',
          value: 'PostgreSQL',
        },
        superseded_previous: true,
        previous_entry: {
          id: 'dec-10',
          key: 'Database',
          value: 'SQLite',
          pinned: true,
          visibility: 'private',
          status: 'active',
        },
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)
    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Updated decision: Database')

    fireEvent.click(screen.getByTestId('chat-decision-dismiss-btn'))
    expect(screen.queryByTestId('chat-decision-updated-note')).toBeNull()
  })

  it('shows Retired decision bar on decision_retired and restores via /decisions/undo', async () => {
    const { rerender } = render(<ChatPanel />)

    const prevEntry = {
      id: 'dec-20',
      key: 'Legacy cache',
      value: 'Redis cluster',
      pinned: false,
      visibility: 'private',
      status: 'active',
    }

    mockLastMessage = {
      type: 'decision_retired',
      data: {
        key: 'Legacy cache',
        normalized_key: 'legacy-cache',
        retired_id: 'dec-21',
        previous_entry: prevEntry,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Retired decision: Legacy cache')

    fireEvent.click(screen.getByTestId('chat-decision-undo-btn'))
    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/decisions/undo', {
        key: 'Legacy cache',
        expected_current_id: 'dec-21',
        previous_entry: prevEntry,
        expected_repo_root: '/tmp/project-a',
      })
    })
    await waitFor(() => {
      expect(screen.queryByTestId('chat-decision-updated-note')).toBeNull()
    })
  })

  it('handles ambiguous save with 1 match (Replace and Keep both) and transitions to saved bar with Undo', async () => {
    mockApiPost.mockResolvedValueOnce({
      ok: true,
      result: 'Updated',
      decision: {
        id: 'dec-31',
        key: 'Database',
        normalized_key: 'database',
        value: 'SQLite',
      },
      superseded_previous: true,
      previous_entry: {
        id: 'dec-30',
        key: 'Database',
        value: 'PostgreSQL',
        status: 'active',
      },
    })

    const { rerender } = render(<ChatPanel />)
    mockLastMessage = {
      type: 'decision_ambiguous',
      data: {
        action: 'save',
        candidate: { key: 'Primary storage', value: 'SQLite', reason: 'Simpler local dev' },
        matches: [{ id: 'dec-30', key: 'Database', normalized_key: 'database', value: 'PostgreSQL' }],
        match_count: 1,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Replace "Database" with "SQLite"?')
    expect(screen.getByTestId('chat-decision-replace-btn')).toBeInTheDocument()
    expect(screen.getByTestId('chat-decision-keep-both-btn')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('chat-decision-replace-btn'))
    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/decisions', {
        key: 'Database',
        value: 'SQLite',
        reason: 'Simpler local dev',
        expected_current_id: 'dec-30',
        expected_repo_root: '/tmp/project-a',
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Updated decision: Database')
    })
    expect(screen.getByTestId('chat-decision-undo-btn')).toBeInTheDocument()
  })

  it('hides Keep both when exact_key_match is true on a 1-match save while showing Replace and Dismiss', () => {
    const { rerender } = render(<ChatPanel />)

    mockLastMessage = {
      type: 'decision_ambiguous',
      data: {
        action: 'save',
        candidate: { key: 'Database', value: 'SQLite' },
        matches: [{ id: 'dec-30', key: 'Database', normalized_key: 'database', value: 'PostgreSQL' }],
        match_count: 1,
        exact_key_match: true,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Replace "Database" with "SQLite"?')
    expect(screen.getByTestId('chat-decision-replace-btn')).toBeInTheDocument()
    expect(screen.getByTestId('chat-decision-dismiss-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-decision-keep-both-btn')).toBeNull()
  })

  it('handles ambiguous save with 2+ matches and hides Keep both when candidate key is empty', async () => {
    const { rerender } = render(<ChatPanel />)

    // With non-empty candidate.key -> Manage + Keep both + Dismiss.
    mockLastMessage = {
      type: 'decision_ambiguous',
      data: {
        action: 'save',
        candidate: { key: 'Storage engine', value: 'SQLite' },
        matches: [
          { id: 'dec-1', key: 'Database', normalized_key: 'database', value: 'PostgreSQL' },
          { id: 'dec-2', key: 'Session store', normalized_key: 'session-store', value: 'Redis' },
        ],
        match_count: 2,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Matches 2 decisions')
    expect(screen.getByTestId('chat-decision-manage-btn')).toBeInTheDocument()
    expect(screen.getByTestId('chat-decision-keep-both-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-decision-replace-btn')).toBeNull()

    // Clicking Keep both posts private decision.
    mockApiPost.mockResolvedValueOnce({
      ok: true,
      result: 'Saved',
      decision: { id: 'dec-40', key: 'Storage engine', normalized_key: 'storage-engine', value: 'SQLite' },
      superseded_previous: false,
      previous_entry: null,
    })
    fireEvent.click(screen.getByTestId('chat-decision-keep-both-btn'))
    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/decisions', {
        key: 'Storage engine',
        value: 'SQLite',
        visibility: 'private',
        expect_absent: true,
        expected_repo_root: '/tmp/project-a',
      })
    })

    // With empty candidate.key -> Keep both MUST be hidden.
    mockLastMessage = {
      type: 'decision_ambiguous',
      data: {
        action: 'save',
        candidate: { key: '   ', value: 'SQLite' },
        matches: [
          { id: 'dec-1', key: 'Database', normalized_key: 'database', value: 'PostgreSQL' },
          { id: 'dec-2', key: 'Session store', normalized_key: 'session-store', value: 'Redis' },
        ],
        match_count: 2,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Matches 2 decisions')
    expect(screen.getByTestId('chat-decision-manage-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-decision-keep-both-btn')).toBeNull()
  })

  it('handles ambiguous retire for 1 match and 2+ matches', async () => {
    mockApiPost.mockResolvedValueOnce({
      ok: true,
      retired_key: 'database',
      retired_id: 'dec-51',
      previous_entry: { id: 'dec-50', key: 'Database', value: 'PostgreSQL', status: 'active' },
      active_count: 0,
      history_count: 1,
    })

    const { rerender } = render(<ChatPanel />)
    mockLastMessage = {
      type: 'decision_ambiguous',
      data: {
        action: 'retire',
        candidate: { key: 'db', value: '' },
        matches: [{ id: 'dec-50', key: 'Database', normalized_key: 'database', value: 'PostgreSQL' }],
        match_count: 1,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Retire "Database"?')
    expect(screen.getByTestId('chat-decision-retire-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-decision-replace-btn')).toBeNull()
    expect(screen.queryByTestId('chat-decision-keep-both-btn')).toBeNull()

    fireEvent.click(screen.getByTestId('chat-decision-retire-btn'))
    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/decisions/retire', {
        key: 'Database',
        expected_current_id: 'dec-50',
        expected_repo_root: '/tmp/project-a',
      })
    })
    await waitFor(() => {
      expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Retired decision: Database')
    })

    // 2+ matches on retire -> Manage + Dismiss only.
    mockLastMessage = {
      type: 'decision_ambiguous',
      data: {
        action: 'retire',
        candidate: { key: 'auth', value: '' },
        matches: [
          { id: 'dec-60', key: 'Auth flow', normalized_key: 'auth-flow', value: 'Passkeys' },
          { id: 'dec-61', key: 'OAuth client', normalized_key: 'oauth-client', value: 'GitHub' },
          { id: 'dec-62', key: 'Session TTL', normalized_key: 'session-ttl', value: '7d' },
        ],
        match_count: 3,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    expect(screen.getByTestId('chat-decision-updated-note')).toHaveTextContent('Matches 3 decisions')
    expect(screen.getByTestId('chat-decision-manage-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-decision-retire-btn')).toBeNull()
    expect(screen.queryByTestId('chat-decision-keep-both-btn')).toBeNull()
  })

  it('keeps the bar visible and shows accurate conflict vs non-409 error messages on Undo failure', async () => {
    mockApiPost
      .mockRejectedValueOnce(new Error('409 Conflict: decision changed'))
      .mockRejectedValueOnce(new Error('Network offline'))

    const { rerender } = render(<ChatPanel />)
    mockLastMessage = {
      type: 'decision_saved',
      data: {
        decision: { id: 'dec-70', key: 'Database', normalized_key: 'database', value: 'SQLite' },
        superseded_previous: false,
        previous_entry: null,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)

    // 409 conflict reports decision changed.
    fireEvent.click(screen.getByTestId('chat-decision-undo-btn'))
    const err = await screen.findByTestId('chat-decision-error')
    expect(err).toHaveTextContent('Could not undo: decision changed')
    expect(screen.getByTestId('chat-decision-updated-note')).toBeInTheDocument()

    // Non-409 network/500 failure reports plain error without blaming another tab.
    fireEvent.click(screen.getByTestId('chat-decision-undo-btn'))
    await waitFor(() => {
      expect(screen.getByTestId('chat-decision-error')).toHaveTextContent('Could not undo decision')
    })
    expect(screen.getByTestId('chat-decision-error').textContent).not.toContain('decision changed')
  })

  it('ignores stale reply decision frames and clears the bar on next user send', () => {
    const { rerender } = render(<ChatPanel />)

    // Start a turn so replyIdByTabRef tracks the active reply id.
    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: 'Hello' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    // A stale reply_id frame must be ignored.
    mockLastMessage = {
      type: 'decision_saved',
      reply_id: 'stale-reply-999',
      data: {
        decision: { id: 'dec-stale', key: 'Stale topic', normalized_key: 'stale-topic', value: 'Nope' },
        superseded_previous: false,
        previous_entry: null,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)
    expect(screen.queryByTestId('chat-decision-updated-note')).toBeNull()

    // Complete turn and show a valid decision bar.
    mockLastMessage = { type: 'done' }
    rerender(<ChatPanel />)

    mockLastMessage = {
      type: 'decision_saved',
      data: {
        decision: { id: 'dec-80', key: 'Database', normalized_key: 'database', value: 'SQLite' },
        superseded_previous: false,
        previous_entry: null,
        repo_root: '/tmp/project-a',
      },
    }
    rerender(<ChatPanel />)
    expect(screen.getByTestId('chat-decision-updated-note')).toBeInTheDocument()

    // Sending the next user message clears the bar.
    fireEvent.change(input, { target: { value: 'Next question' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(screen.queryByTestId('chat-decision-updated-note')).toBeNull()
  })
})
