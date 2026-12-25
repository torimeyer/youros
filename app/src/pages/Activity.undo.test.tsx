import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import Activity from './Activity'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return {
    ...actual,
    api: {
      get: vi.fn(),
      post: vi.fn(),
      put: vi.fn(),
      patch: vi.fn(),
    },
  }
})

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: vi.fn(() => ({ lastMessage: null, isConnected: false })),
}))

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

import { api, ApiError } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)

function renderActivity() {
  return render(
    <MemoryRouter>
      <Activity />
    </MemoryRouter>,
  )
}

const SAMPLE_AGENT_EVENT = {
  timestamp: '2026-06-01T14:20:00Z',
  event: 'agent.completed',
  label: 'Agent finished',
  category: 'agent',
  detail: 'name="fix-login-bug" duration=18s',
  agent_name: 'fix-login-bug',
  commit_sha: 'a1b2c3d4e5f67890',
  repo_name: 'torios',
  undoable: true,
}

const NON_UNDOABLE_EVENT = {
  timestamp: '2026-06-01T13:00:00Z',
  event: 'task.closed',
  label: 'Task closed',
  category: 'task',
  detail: '→101 Clean up docs',
}

const SAMPLE_DIFF = [
  '--- a/app/src/auth.ts',
  '+++ b/app/src/auth.ts',
  '@@ -1,2 +1,2 @@',
  '-export const timeoutMs = 1000',
  '+export const timeoutMs = 5000',
].join('\n')

describe('Activity page: timeline diffs and safe one-click undo', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
    fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: true,
      json: async () => ({ turns: [] }),
    } as Response)
  })

  afterEach(() => {
    fetchSpy.mockRestore()
  })

  it('shows View changes and Undo on eligible agent rows and fetches last-change diff on click', async () => {
    mockedApiGet.mockImplementation(async (path: string) => {
      if (path.startsWith('/activity')) {
        return { events: [SAMPLE_AGENT_EVENT, NON_UNDOABLE_EVENT], count: 2 }
      }
      if (path === '/agents/fix-login-bug/last-change') {
        return {
          commit_sha: 'a1b2c3d4e5f67890',
          message: 'Fix login timeout handling',
          files_changed: ['app/src/auth.ts'],
          diff: SAMPLE_DIFF,
        }
      }
      return {}
    })

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByText('Finished: Fix Login Bug')).toBeInTheDocument()
    })

    const viewBtn = screen.getByTestId('activity-view-changes-fix-login-bug')
    const undoBtn = screen.getByTestId('activity-undo-btn-fix-login-bug')
    expect(viewBtn).toBeInTheDocument()
    expect(undoBtn).toBeInTheDocument()

    // Non-undoable rows must not get View changes or Undo actions
    expect(screen.queryAllByRole('button', { name: /view changes/i })).toHaveLength(1)
    expect(screen.queryAllByRole('button', { name: /^undo$/i })).toHaveLength(1)

    await user.click(viewBtn)

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/agents/fix-login-bug/last-change')
    })

    await waitFor(() => {
      expect(screen.getByTestId('inline-diff')).toBeInTheDocument()
    })
    expect(screen.getByText('+export const timeoutMs = 5000')).toBeInTheDocument()
    expect(screen.getByText('app/src/auth.ts')).toBeInTheDocument()
  })

  it('opens confirmation modal before mutating and marks agent row Undone after confirm', async () => {
    mockedApiGet.mockResolvedValue({
      events: [SAMPLE_AGENT_EVENT],
      count: 1,
    })
    mockedApiPost.mockResolvedValue({
      reverted: 'a1b2c3d4e5f67890',
      revert_commit: 'ff00ee1122334455',
      message: "Change by agent 'fix-login-bug' has been undone.",
    })

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('activity-undo-btn-fix-login-bug')).toBeInTheDocument()
    })

    await user.click(screen.getByTestId('activity-undo-btn-fix-login-bug'))

    // Must open confirmation modal and NOT mutate before explicit confirmation
    const modal = screen.getByTestId('activity-undo-confirm-modal')
    expect(modal).toBeInTheDocument()
    expect(modal).toHaveTextContent('Finished: Fix Login Bug')
    expect(modal).toHaveTextContent('a1b2c3d')
    expect(mockedApiPost).not.toHaveBeenCalled()

    await user.click(screen.getByTestId('activity-undo-confirm-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/agents/fix-login-bug/undo',
        expect.objectContaining({ confirm: true }),
      )
    })

    await waitFor(() => {
      expect(screen.getByTestId('activity-undone-badge-fix-login-bug')).toBeInTheDocument()
    })
    expect(screen.getByTestId('activity-undone-badge-fix-login-bug')).toHaveTextContent('Undone')
    expect(screen.queryByTestId('activity-undo-confirm-modal')).not.toBeInTheDocument()
    expect(screen.getByTestId('activity-undo-banner')).toHaveTextContent(/undone/i)
  })

  it('displays the plain-English 409 error cleanly inside the modal when undo is rejected', async () => {
    const dirtyTreeMessage =
      'Cannot undo right now because the repository has uncommitted changes. Save or stash them first.'

    mockedApiGet.mockResolvedValue({
      events: [SAMPLE_AGENT_EVENT],
      count: 1,
    })
    mockedApiPost.mockRejectedValue(
      new ApiError(409, JSON.stringify({ detail: dirtyTreeMessage })),
    )

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('activity-undo-btn-fix-login-bug')).toBeInTheDocument()
    })

    await user.click(screen.getByTestId('activity-undo-btn-fix-login-bug'))
    expect(screen.getByTestId('activity-undo-confirm-modal')).toBeInTheDocument()

    await user.click(screen.getByTestId('activity-undo-confirm-btn'))

    await waitFor(() => {
      expect(screen.getByTestId('activity-undo-error')).toBeInTheDocument()
    })
    expect(screen.getByTestId('activity-undo-error')).toHaveTextContent(dirtyTreeMessage)
    // Modal stays open so the user reads the error, and the row is not marked undone
    expect(screen.getByTestId('activity-undo-confirm-modal')).toBeInTheDocument()
    expect(screen.queryByTestId('activity-undone-badge-fix-login-bug')).not.toBeInTheDocument()
  })

  it('renders undoable chat-edit turns from /turn_audit/recent and posts /turn_audit/undo on confirm', async () => {
    mockedApiGet.mockResolvedValue({ events: [], count: 0 })
    fetchSpy.mockResolvedValue({
      ok: true,
      json: async () => ({
        turns: [
          {
            turn_id: 'turn-42',
            timestamp: '2026-06-01T15:10:00Z',
            summary: 'Updated README intro from chat',
            files_changed: ['README.md'],
            diff_preview: [
              '--- a/README.md',
              '+++ b/README.md',
              '@@ -1 +1 @@',
              '-Old intro',
              '+New intro',
            ].join('\n'),
            undoable: true,
          },
        ],
      }),
    } as Response)
    mockedApiPost.mockResolvedValue({ ok: true, turn_id: 'turn-42' })

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByText('Updated README intro from chat')).toBeInTheDocument()
    })

    // View changes renders the chat-edit diff inline without extra fetch
    await user.click(screen.getByTestId('activity-view-changes-turn-42'))
    await waitFor(() => {
      expect(screen.getByTestId('inline-diff')).toBeInTheDocument()
    })
    expect(screen.getByText('+New intro')).toBeInTheDocument()
    expect(screen.getByText('README.md')).toBeInTheDocument()

    // Undo opens confirmation modal with file info, then posts /turn_audit/undo
    await user.click(screen.getByTestId('activity-undo-btn-turn-42'))
    const modal = screen.getByTestId('activity-undo-confirm-modal')
    expect(modal).toBeInTheDocument()
    expect(modal).toHaveTextContent('README.md')
    expect(mockedApiPost).not.toHaveBeenCalled()

    await user.click(screen.getByTestId('activity-undo-confirm-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/turn_audit/undo', {
        turn_id: 'turn-42',
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('activity-undone-badge-turn-42')).toBeInTheDocument()
    })
    expect(screen.getByTestId('activity-undone-badge-turn-42')).toHaveTextContent('Undone')
  })
})
