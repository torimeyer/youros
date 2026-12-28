import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LiveChats from './LiveChats'
import { api, ApiError } from '../lib/api'
import { handleDemoApiFetch } from '../lib/demoFixtures'
import type { LiveChat } from '../lib/liveChats'

const chat = (over: Partial<LiveChat>): LiveChat => ({
  key: `${over.source ?? 'claude'}:chat-one`, source: 'claude', id: 'chat-one', provider: 'claude', app: 'Claude Code',
  title: 'A chat', project: 'app', last_active_at: '', age_seconds: 5, state: 'working', background: false, ...over,
})
const CHATS = [
  chat({ title: 'Fix the login page' }),
  chat({ source: 'codex', provider: 'codex', app: 'Codex', title: 'Review the plan', state: 'open', age_seconds: 240 }),
  chat({ source: 'antigravity', provider: 'gemini', app: 'Antigravity', title: 'Build the phone app', state: 'open', age_seconds: 600 }),
  chat({ source: 'gemini-cli', provider: 'gemini', app: 'Gemini CLI', title: 'Old question', state: 'earlier', age_seconds: 9000 }),
]
const message = (key: string, role: 'user' | 'assistant', text: string, steps: string[] = []) =>
  ({ key, role, text, steps, timestamp: '' })

let list: unknown
let pages: Record<string, unknown>

beforeEach(() => {
  list = { chats: CHATS, unavailable: [] }
  pages = {}
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path === '/sessions/chats') {
      if (list instanceof Error) throw list
      return list as never
    }
    const page = pages[path]
    if (!page) throw new ApiError(404, 'missing', new Headers())
    return page as never
  })
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('LiveChats', () => {
  it('shows Claude, Codex, and Gemini chats, with quiet ones tucked away', async () => {
    render(<LiveChats />)
    expect(within(await screen.findByTestId('live-chat-claude')).getByText('Working')).toBeInTheDocument()
    expect(within(screen.getByTestId('live-chat-codex')).getByText('Quiet for 4m')).toBeInTheDocument()
    expect(within(screen.getByTestId('live-chat-antigravity')).getByText('Gemini')).toBeInTheDocument()
    expect(screen.getByTestId('live-chats-count')).toHaveTextContent('1 Claude, 1 Codex, 1 Gemini')

    expect(screen.queryByText('Old question')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('live-chats-earlier-toggle'))
    expect(screen.getByText('Old question')).toBeInTheDocument()
  })

  it.each([
    ['live-chat-claude', '/sessions/chats/claude/chat-one', 'Claude'],
    ['live-chat-codex', '/sessions/chats/codex/chat-one', 'Codex'],
    ['live-chat-antigravity', '/sessions/chats/antigravity/chat-one', 'Gemini'],
  ])('opens %s and names the right AI', async (row, path, name) => {
    pages[path] = { messages: [message('1', 'user', 'Hello'), message('2', 'assistant', 'Hi', ['Ran a command'])], earlier: null }
    const onOpenChange = vi.fn()
    render(<LiveChats onOpenChange={onOpenChange} />)
    const button = await screen.findByTestId(row)
    button.focus()
    fireEvent.click(button)

    const panel = await screen.findByRole('dialog')
    expect(await within(panel).findByText('Hello')).toBeInTheDocument()
    expect(within(panel).getByText('You')).toBeInTheDocument()
    expect(within(panel).getAllByText(name)).toHaveLength(2)
    expect(within(panel).getByTestId('live-chat-steps')).toHaveTextContent('Ran a command')
    expect(onOpenChange).toHaveBeenLastCalledWith(true)

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(onOpenChange).toHaveBeenLastCalledWith(false)
    expect(button).toHaveFocus()
  })

  it('keeps an open chat up to date', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const path = '/sessions/chats/claude/chat-one'
    pages[path] = { messages: [message('1', 'user', 'Hello')], earlier: null }
    render(<LiveChats />)
    fireEvent.click(await screen.findByTestId('live-chat-claude'))
    await screen.findByText('Hello')
    pages[path] = { messages: [message('1', 'user', 'Hello'), message('2', 'assistant', 'Just in')], earlier: null }
    await act(async () => { await vi.advanceTimersByTimeAsync(5100) })
    expect(await screen.findByText('Just in')).toBeInTheDocument()
    expect(screen.getAllByText('Hello')).toHaveLength(1)
  })

  it('loads earlier messages above the ones on screen', async () => {
    pages['/sessions/chats/codex/chat-one'] = { messages: [message('9', 'user', 'Newer')], earlier: 400 }
    pages['/sessions/chats/codex/chat-one?before=400'] = { messages: [message('1', 'user', 'Older')], earlier: null }
    render(<LiveChats />)
    fireEvent.click(await screen.findByTestId('live-chat-codex'))
    fireEvent.click(await screen.findByRole('button', { name: 'Show earlier messages' }))
    const older = await screen.findByText('Older')
    expect(older.compareDocumentPosition(screen.getByText('Newer')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Show earlier messages' })).not.toBeInTheDocument()
  })

  it('forgets the chats when switching to another Mac', async () => {
    pages['/sessions/chats/claude/chat-one'] = { messages: [message('1', 'user', 'Private')], earlier: null }
    render(<LiveChats />)
    fireEvent.click(await screen.findByTestId('live-chat-claude'))
    await screen.findByText('Private')
    act(() => { window.dispatchEvent(new Event('youros-session-switch')) })
    expect(screen.queryByText('Private')).not.toBeInTheDocument()
    expect(screen.queryByText('Fix the login page')).not.toBeInTheDocument()
  })

  it('has a readable sample chat for each AI in Demo Mode', async () => {
    const { chats } = await (await handleDemoApiFetch('/sessions/chats')).json()
    expect(chats).toHaveLength(6)
    expect(Array.from(new Set(chats.map((c: LiveChat) => c.provider)))).toEqual(['claude', 'codex', 'gemini'])
    for (const c of chats as LiveChat[]) {
      const page = await (await handleDemoApiFetch(`/sessions/chats/${c.source}/${c.id}`)).json()
      expect(page.messages.length).toBeGreaterThanOrEqual(2)
    }
  })

  it('explains a chat that is gone', async () => {
    render(<LiveChats />)
    fireEvent.click(await screen.findByTestId('live-chat-codex'))
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be found')
  })

  it('leaves the section out on phones that may not read chats', async () => {
    list = new ApiError(403, 'Forbidden', new Headers())
    render(<LiveChats />)
    await waitFor(() => expect(screen.queryByTestId('live-chats')).not.toBeInTheDocument())
  })

  it('still shows the others when one app cannot be read', async () => {
    list = { chats: CHATS.slice(0, 1), unavailable: ['Antigravity'] }
    render(<LiveChats />)
    expect(await screen.findByText(/Could not read chats from Antigravity/)).toBeInTheDocument()
    expect(screen.getByTestId('live-chat-claude')).toBeInTheDocument()
  })
})
