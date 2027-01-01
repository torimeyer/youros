import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { api } from '../lib/api'
import { ChatPanel } from './ChatPanel'
import { clearLiveChatCache } from './LiveChatView'
import { clearPreviewCache } from './ChatWorkspacePane'
import { useAppStore } from '../stores/app'
import type { LiveChat } from '../lib/liveChats'

const { mockGet, mockUseLiveChats } = vi.hoisted(() => ({
  mockGet: vi.fn(),
  mockUseLiveChats: vi.fn(),
}))

vi.mock('../lib/api', () => ({
  api: {
    get: mockGet,
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
}))

vi.mock('../hooks/useLiveChats', () => ({
  useLiveChats: () => mockUseLiveChats(),
}))

vi.mock('./MemoryPill', () => ({
  default: () => null,
}))

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: vi.fn(),
    disconnect: vi.fn(),
    send: vi.fn(),
    lastMessage: null,
    isConnected: true,
  }),
}))

Element.prototype.scrollIntoView = vi.fn()

const AG_CHAT_A: LiveChat = {
  key: 'antigravity:conv-aaaa1111',
  source: 'antigravity',
  id: 'conv-aaaa1111',
  provider: 'gemini',
  title: 'Alpha Antigravity Chat',
  project: 'torios',
  state: 'quiet',
  age_seconds: 60,
}

const CLAUDE_CHAT_B: LiveChat = {
  key: 'claude:conv-bbbb2222',
  source: 'claude',
  id: 'conv-bbbb2222',
  provider: 'claude',
  title: 'Web player feedback from Reddit',
  project: 'claude',
  state: 'quiet',
  age_seconds: 120,
}

const AG_CHAT_C: LiveChat = {
  key: 'antigravity:conv-cccc3333',
  source: 'antigravity',
  id: 'conv-cccc3333',
  provider: 'gemini',
  title: 'Gamma Antigravity Chat',
  project: 'pepper-runway',
  state: 'quiet',
  age_seconds: 180,
}

describe('ChatPanel per-chat workspace task.md scoping', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearLiveChatCache()
    clearPreviewCache()
    localStorage.clear()
    Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true })
    mockUseLiveChats.mockReturnValue({
      chats: [AG_CHAT_A, CLAUDE_CHAT_B, AG_CHAT_C],
      unavailable: [],
      loading: false,
      forbidden: false,
      error: null,
      refresh: vi.fn(),
    })
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 420,
      isResizing: false,
      defaultChatModel: 'claude',
    })

    const taskAPath = '/Users/alice/.gemini/antigravity/brain/conv-aaaa1111/task.md'
    const taskCPath = '/Users/alice/.gemini/antigravity/brain/conv-cccc3333/task.md'

    mockGet.mockImplementation(async (path: string) => {
      if (path.includes('/chat/history')) {
        return { active_tab_id: 'tab-1', tabs: [{ id: 'tab-1', name: 'Chat 1', messages: [] }] }
      }
      if (path.includes('/models')) {
        return { providers: {} }
      }
      if (path === '/sessions/chats/antigravity/conv-aaaa1111') {
        return { messages: [{ key: 'a1', role: 'assistant', text: 'Alpha reply', steps: [], timestamp: '2026-12-31T10:00:00Z' }], earlier: null }
      }
      if (path === '/sessions/chats/claude/conv-bbbb2222') {
        return { can_reply: true, task_plan: { title: 'Review feedback', todos: [{ subject: 'Read comments', status: 'in_progress' }, {subject: 'Send report', status: 'pending'}] },
          changed_files: {count:1, additions:3, deletions:1, files:[{path:'report.md'}]}, messages: [{ key: 'b1', role: 'assistant', text: 'Reddit review reply', steps: [], timestamp: '2026-12-31T10:01:00Z' }], earlier: null }
      }
      if (path === '/sessions/chats/antigravity/conv-cccc3333') {
        return { messages: [{ key: 'c1', role: 'assistant', text: 'Gamma reply', steps: [], timestamp: '2026-12-31T10:02:00Z' }], earlier: null }
      }
      if (path === '/chat/antigravity-artifacts?session_id=conv-aaaa1111&include_content=true') {
        return {
          artifacts: [
            { path: taskAPath, name: 'task.md', label: 'Task', kind: 'markdown', content: '# Task Alpha\n\n- [x] Alpha step', truncated: false },
          ],
        }
      }
      if (path === '/chat/antigravity-artifacts?session_id=conv-cccc3333&include_content=true') {
        return {
          artifacts: [
            { path: taskCPath, name: 'task.md', label: 'Task', kind: 'markdown', content: '# Task Gamma\n\n- [ ] Gamma step', truncated: false },
          ],
        }
      }
      return {}
    })
  })

  it('swaps task.md per chat and never leaves a previous chat task.md open on another chat', async () => {
    render(<ChatPanel fullPage />)

    // 1. Open Antigravity Chat A -> its task.md renders immediately in the right workspace pane.
    fireEvent.click(await screen.findByTestId(`external-chat-${AG_CHAT_A.key}`))
    await screen.findByRole('heading', { name: 'Task Alpha' })

    // 2. Switch to Claude Code Chat B -> Alpha's task.md disappears cleanly.
    fireEvent.click(screen.getByTestId(`external-chat-${CLAUDE_CHAT_B.key}`))
    await screen.findByText('Reddit review reply')
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Task Alpha' })).toBeNull()
    })

    // 3. Switch to Antigravity Chat C -> Gamma's task.md renders, never Alpha's.
    fireEvent.click(screen.getByTestId(`external-chat-${AG_CHAT_C.key}`))
    await screen.findByRole('heading', { name: 'Task Gamma' })
    expect(screen.queryByRole('heading', { name: 'Task Alpha' })).toBeNull()
  })

  it('opens a live checklist from Files, replies in place and links back from a branch', async () => {
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
    render(<ChatPanel fullPage />)
    await screen.findByText('Chat 1', { selector: 'h2' })
    fireEvent.click(screen.getByTestId('mobile-chat-open-drawer'))
    fireEvent.click(await screen.findByTestId('external-chat-' + CLAUDE_CHAT_B.key))
    expect(screen.queryByTestId('mobile-chats-drawer')).toBeNull()
    await screen.findByText('Reddit review reply')
    expect(screen.getByTestId('task-checklist-card')).toHaveTextContent('Read comments')
    fireEvent.click(screen.getByTestId('mobile-chat-files-pill'))
    fireEvent.click(screen.getByTestId('mobile-files-task'))
    expect(await screen.findByText(/Send report/)).toBeVisible()
    fireEvent.click(screen.getByTestId('chat-workspace-close'))
    fireEvent.click(screen.getByTestId('mobile-chat-files-back'))
    fireEvent.change(screen.getByTestId('native-reply'), {target:{value:'Proceed'}})
    fireEvent.click(screen.getByTestId('native-send'))
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/sessions/chats/claude/conv-bbbb2222/reply', { message:'Proceed' }))
    fireEvent.click(screen.getByTestId('continue-here-button'))
    fireEvent.click(await screen.findByTestId('continued-from-breadcrumb'))
    expect(await screen.findByText('Reddit review reply')).toBeVisible()
  })
})
