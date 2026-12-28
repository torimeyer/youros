import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LiveChatView from './LiveChatView'
import { api, ApiError } from '../lib/api'
import type { LiveChat, LiveChatMessage } from '../lib/liveChats'

const makeChat = (over: Partial<LiveChat> = {}): LiveChat => ({
  key: 'claude:chat-1',
  source: 'claude',
  id: 'chat-1',
  provider: 'claude',
  app: 'Claude Code',
  title: 'Ship the chat list',
  project: 'torios',
  last_active_at: '2026-12-28T12:00:00Z',
  age_seconds: 15,
  state: 'working',
  background: false,
  ...over,
})

const msg = (
  key: string,
  role: 'user' | 'assistant',
  text: string,
  steps: string[] = [],
  truncated = false,
): LiveChatMessage => ({
  key,
  role,
  text,
  steps,
  timestamp: '2026-12-28T12:00:00Z',
  ...(truncated ? { truncated: true } : {}),
})

describe('LiveChatView', () => {
  beforeEach(() => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('loads messages, renders read-only banner, steps, and optional footer', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({
      messages: [
        msg('m1', 'user', 'How is the build?'),
        msg('m2', 'assistant', 'Looking good.', ['Read a file', 'Ran a command']),
      ],
      earlier: null,
    } as never)

    const onMessagesChange = vi.fn()
    render(
      <LiveChatView
        chat={makeChat()}
        onMessagesChange={onMessagesChange}
        footer={<div data-testid="custom-footer">Continue here</div>}
      />,
    )

    expect(screen.getByTestId('live-chat-readonly-banner')).toHaveTextContent('Read-only live view')
    expect(await screen.findByText('How is the build?')).toBeInTheDocument()
    expect(screen.getByText('Looking good.')).toBeInTheDocument()
    expect(screen.getByTestId('live-chat-steps')).toHaveTextContent('Read a file · Ran a command')
    expect(screen.getByTestId('custom-footer')).toHaveTextContent('Continue here')
    expect(onMessagesChange).toHaveBeenLastCalledWith(
      expect.arrayContaining([
        expect.objectContaining({ key: 'm1' }),
        expect.objectContaining({ key: 'm2' }),
      ]),
    )
  })

  it('shows empty state when chat has no messages', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({ messages: [], earlier: null } as never)
    render(<LiveChatView chat={makeChat()} />)
    expect(await screen.findByText('No messages to show yet.')).toBeInTheDocument()
  })

  it('shows 404 error message and stops polling when chat is gone', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const getSpy = vi
      .spyOn(api, 'get')
      .mockRejectedValue(new ApiError(404, 'Not found', new Headers()))

    render(<LiveChatView chat={makeChat()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be found')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(11000)
    })
    expect(getSpy).toHaveBeenCalledTimes(1)
  })

  it('loads earlier messages when clicking Show earlier messages', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('before=50')) {
        return { messages: [msg('m0', 'user', 'Earlier note')], earlier: null } as never
      }
      return { messages: [msg('m1', 'user', 'Latest note')], earlier: 50 } as never
    })

    render(<LiveChatView chat={makeChat()} />)
    expect(await screen.findByText('Latest note')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show earlier messages' }))
    expect(await screen.findByText('Earlier note')).toBeInTheDocument()
  })

  it('fetches Antigravity task and plan artifacts, renders header pills, and opens them in Workspace', async () => {
    const taskPath = '/tmp/antigravity/brain/conv-12345678/task.md'
    const planPath = '/tmp/antigravity/brain/conv-12345678/implementation_plan.md'

    const getSpy = vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/chat/antigravity-artifacts?session_id=conv-12345678') {
        return {
          artifacts: [
            { path: taskPath, name: 'task.md', label: 'Task', kind: 'markdown' },
            { path: planPath, name: 'implementation_plan.md', label: 'Plan', kind: 'markdown' },
          ],
        } as never
      }
      return {
        messages: [msg('m1', 'assistant', 'Working through the plan.')],
        earlier: null,
      } as never
    })

    const onOpenFileInWorkspace = vi.fn()
    render(
      <LiveChatView
        chat={makeChat({
          key: 'antigravity:conv-12345678',
          source: 'antigravity',
          id: 'conv-12345678',
          provider: 'gemini',
          app: 'Antigravity',
        })}
        onOpenFileInWorkspace={onOpenFileInWorkspace}
      />,
    )

    expect(await screen.findByText('Working through the plan.')).toBeInTheDocument()
    const taskPill = await screen.findByTestId('antigravity-artifact-pill-task.md')
    const planPill = screen.getByTestId('antigravity-artifact-pill-implementation_plan.md')
    expect(taskPill).toHaveTextContent('Task')
    expect(planPill).toHaveTextContent('Plan')
    expect(getSpy).toHaveBeenCalledWith('/chat/antigravity-artifacts?session_id=conv-12345678')
    expect(onOpenFileInWorkspace).toHaveBeenCalledWith(planPath)
    expect(onOpenFileInWorkspace).toHaveBeenCalledWith(taskPath)

    onOpenFileInWorkspace.mockClear()
    fireEvent.click(planPill)
    expect(onOpenFileInWorkspace).toHaveBeenCalledWith(planPath)
  })

  it('degrades gracefully if antigravity-artifacts fails', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.startsWith('/chat/antigravity-artifacts')) {
        throw new Error('offline')
      }
      return {
        messages: [msg('m1', 'assistant', 'Still readable.')],
        earlier: null,
      } as never
    })

    render(
      <LiveChatView
        chat={makeChat({
          key: 'antigravity:conv-offline-1',
          source: 'antigravity',
          id: 'conv-offline-1',
          provider: 'gemini',
          app: 'Antigravity',
        })}
        onOpenFileInWorkspace={vi.fn()}
      />,
    )

    expect(await screen.findByText('Still readable.')).toBeInTheDocument()
    expect(screen.queryByTestId('live-chat-antigravity-artifacts')).toBeNull()
  })
})
