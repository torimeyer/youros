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
})
