import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LiveChatView, { clearLiveChatCache } from './LiveChatView'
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
  timestamp = '2026-12-28T12:00:00Z',
): LiveChatMessage => ({
  key,
  role,
  text,
  steps,
  timestamp,
  ...(truncated ? { truncated: true } : {}),
})

describe('LiveChatView', () => {
  beforeEach(() => {
    clearLiveChatCache()
    Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('loads messages, renders compact read-only header badge, conversation layout, collapsed steps, and optional footer', async () => {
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

    expect(screen.queryByTestId('live-chat-readonly-banner')).toBeNull()
    const badge = screen.getByTestId('live-chat-readonly-badge')
    expect(badge).toHaveTextContent('Read-only')
    expect(badge).toHaveAttribute('title', expect.stringContaining('Live read-only view from Claude Code'))
    expect(screen.getByTestId('live-chat-scroll').className).toContain('bg-white')
    expect(screen.getByTestId('live-chat-scroll').className).toContain('dark:bg-[#0B0F18]')

    expect(await screen.findByText('How is the build?')).toBeInTheDocument()
    expect(screen.getByText('Looking good.')).toBeInTheDocument()

    const userMsg = screen.getByTestId('live-chat-user-message')
    expect(userMsg.className).toContain('ml-auto')
    expect(userMsg.className).toContain('bg-blue-500/10')

    const assistantMsg = screen.getByTestId('live-chat-assistant-message')
    expect(assistantMsg.className).not.toContain('border ')
    expect(assistantMsg.className).not.toContain('bg-slate-50')

    const stepsContainer = screen.getByTestId('live-chat-steps')
    const toggleBtn = screen.getByRole('button', { name: /2 actions/ })
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false')
    const details = screen.getByTestId('live-chat-steps-details')
    expect(details).not.toBeVisible()

    fireEvent.click(toggleBtn)
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'true')
    expect(details).toBeVisible()
    expect(stepsContainer).toHaveTextContent('Read a file')
    expect(stepsContainer).toHaveTextContent('Ran a command')

    fireEvent.click(toggleBtn)
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false')
    expect(details).not.toBeVisible()

    expect(screen.getByTestId('custom-footer')).toHaveTextContent('Continue here')
    expect(onMessagesChange).toHaveBeenLastCalledWith(
      expect.arrayContaining([
        expect.objectContaining({ key: 'm1' }),
        expect.objectContaining({ key: 'm2' }),
      ]),
    )
  })

  it('hides read-only badge when showReadOnlyBanner is false', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({ messages: [], earlier: null } as never)
    render(<LiveChatView chat={makeChat()} showReadOnlyBanner={false} />)
    expect(await screen.findByText('No messages to show yet.')).toBeInTheDocument()
    expect(screen.queryByTestId('live-chat-readonly-badge')).toBeNull()
  })

  it('formats singular action count and elapsed duration on consecutive step runs', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({
      messages: [
        msg('m1', 'assistant', 'Starting up.', ['Read a file'], false, '2026-12-28T12:00:00Z'),
        msg('m2', 'user', 'Next step', [], false, '2026-12-28T12:01:00Z'),
        msg('m3', 'assistant', '', ['Read a file', 'Ran a command'], false, '2026-12-28T12:02:00Z'),
        msg('m4', 'assistant', '', ['Edited a file'], false, '2026-12-28T12:04:14Z'),
      ],
      earlier: null,
    } as never)

    render(<LiveChatView chat={makeChat()} />)
    expect(await screen.findByText('Starting up.')).toBeInTheDocument()

    expect(screen.getByRole('button', { name: /1 action$/ })).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByRole('button', { name: /3 actions · 2m 14s/ })).toHaveAttribute(
      'aria-expanded',
      'false',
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
      if (path === '/chat/antigravity-artifacts?session_id=conv-12345678&include_content=true') {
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
    expect(getSpy).toHaveBeenCalledWith('/chat/antigravity-artifacts?session_id=conv-12345678&include_content=true')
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

  it('uses unified Cyan working-live dot with motion-reduce fallback in header when chat is working', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({ messages: [], earlier: null } as never)
    render(<LiveChatView chat={makeChat({ state: 'working' })} />)

    expect(await screen.findByText('No messages to show yet.')).toBeInTheDocument()
    const dot = screen.getByTestId('live-chat-working-dot')
    expect(dot.className).toContain('bg-cyan-500')
    expect(dot.className).toContain('dark:bg-[#22D3EE]')
    expect(dot.className).toContain('motion-reduce:animate-none')
  })
})
