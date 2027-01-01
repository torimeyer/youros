/**
 * A phone that drops off mid-reply gets its reply back, and messages typed
 * while a reply is running wait their turn with their pictures.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'

const { mockGet, mockPut, mockDelete, mockSend } = vi.hoisted(() => ({
  mockGet: vi.fn(),
  mockPut: vi.fn().mockResolvedValue({}),
  mockDelete: vi.fn().mockResolvedValue({}),
  mockSend: vi.fn(),
}))

vi.mock('../lib/api', () => ({
  api: {
    get: mockGet,
    post: vi.fn().mockResolvedValue({}),
    put: mockPut,
    patch: vi.fn().mockResolvedValue({}),
    delete: mockDelete,
  },
}))
vi.mock('./MemoryPill', () => ({ default: () => null }))
Element.prototype.scrollIntoView = vi.fn()

let last: Record<string, unknown> | null = null
vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: vi.fn(), disconnect: vi.fn(), send: mockSend, isConnected: true,
    get lastMessage() { return last },
  }),
}))

type Sent = { tab_id: string; assistant_message_id: string; messages: { content: string; image?: string }[]; type?: string }
const sent = () => mockSend.mock.calls.map(([m]) => m as Sent)

function start() {
  const { rerender } = render(<ChatPanel />)
  const frame = (f: Record<string, unknown>) => {
    last = f
    rerender(<ChatPanel />)
  }
  const type = (text: string) => fireEvent.change(screen.getByTestId('chat-input'), { target: { value: text } })
  type('build it')
  fireEvent.click(screen.getByTestId('chat-send-btn'))
  frame({ type: 'token', data: 'Part 1. ' })
  return { frame, type, ask: sent()[0] }
}

describe('ChatPanel when the connection drops', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    last = null
    mockGet.mockResolvedValue({ tabs: [], active_tab_id: '' })
    mockPut.mockResolvedValue({})
    mockDelete.mockResolvedValue({})
    useAppStore.setState({ chatOpen: true, chatWidth: 380, isResizing: false, defaultChatModel: 'claude' })
  })

  it('says it is reconnecting, rejoins, and shows the whole reply', () => {
    const { frame, ask } = start()
    frame({ type: 'connection_lost' })
    expect(screen.getByTestId('chat-reconnecting')).toHaveTextContent('still working')
    expect(screen.queryByText(/Connection error/)).toBeNull()
    expect(screen.queryByTestId('retry-last-turn')).toBeNull()

    frame({ type: 'connection_restored' })
    expect(sent().at(-1)).toEqual({ type: 'rejoin', tab_id: ask.tab_id, assistant_message_id: ask.assistant_message_id })
    frame({ type: 'rejoin', tab_id: ask.tab_id, data: { running: true, live: true, message_id: ask.assistant_message_id, text: 'Part 1. Part 2. ' } })
    frame({ type: 'token', tab_id: ask.tab_id, data: 'Part 3.' })
    frame({ type: 'done', tab_id: ask.tab_id })
    expect(screen.getByText('Part 1. Part 2. Part 3.')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-reconnecting')).toBeNull()
  })

  it('shows the saved reply when it finished in the meantime', async () => {
    const { frame, ask } = start()
    mockGet.mockResolvedValue({ tabs: [{ id: ask.tab_id, name: 'x', messages: [
      { id: ask.assistant_message_id, role: 'assistant', content: 'The whole answer.', server_saved: true, model: 'claude' },
    ] }] })
    frame({ type: 'connection_lost' })
    frame({ type: 'connection_restored' })
    frame({ type: 'rejoin', tab_id: ask.tab_id, data: { running: false } })
    expect(await screen.findByText('The whole answer.')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
  })

  it('Stop names the reply that is really running after a reconnect or a plan', () => {
    const { frame, ask } = start()
    const stop = () => {
      fireEvent.click(screen.getByTestId('chat-stop-btn'))
      return sent().filter((m) => m.type === 'cancel').at(-1)!.assistant_message_id
    }
    // A group reply shows as several bubbles. Only the computer knows its name.
    frame({ type: 'connection_restored' })
    frame({ type: 'rejoin', tab_id: ask.tab_id, data: { running: true, live: false, message_id: 'the-group-reply' } })
    expect(stop()).toBe('the-group-reply')
    frame({ type: 'done', cancelled: true, tab_id: ask.tab_id })

    frame({ type: 'plan_banner', tab_id: ask.tab_id, data: { id: 'p1', plan: 'Do the work' } })
    fireEvent.click(screen.getByTestId('plan-banner-confirm'))
    const plan = sent().find((m) => m.type === 'plan_confirm')!
    expect(plan.assistant_message_id).toBeTruthy()
    frame({ type: 'token', tab_id: ask.tab_id, data: 'Working on it' })
    expect(stop()).toBe(plan.assistant_message_id)
  })

  it('approve a plan, lose the connection, reconnect, Stop: it stops the plan', () => {
    const { frame, ask } = start()
    frame({ type: 'plan_banner', tab_id: ask.tab_id, data: { id: 'p1', plan: 'Do the work' } })
    fireEvent.click(screen.getByTestId('plan-banner-confirm'))
    const plan = sent().find((m) => m.type === 'plan_confirm')!.assistant_message_id
    expect(plan).not.toBe(ask.assistant_message_id)
    // Dropped before its first word, when the last thing on screen is still the question's reply.
    frame({ type: 'connection_lost' })
    frame({ type: 'connection_restored' })
    expect(sent().at(-1)).toEqual({ type: 'rejoin', tab_id: ask.tab_id, assistant_message_id: plan })
    frame({ type: 'rejoin', tab_id: ask.tab_id, data: { running: true, live: true, message_id: plan, text: 'Working on it. ' } })
    frame({ type: 'token', tab_id: ask.tab_id, data: 'Half done.' })
    expect(screen.getByText('Working on it. Half done.')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    expect(sent().at(-1)).toEqual({ type: 'cancel', tab_id: ask.tab_id, assistant_message_id: plan })
  })

  it('shows a reply that is still running after a Stop that came too late, and can stop it', () => {
    const { frame, ask } = start()
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    frame({ type: 'cancelled', tab_id: ask.tab_id })
    frame({ type: 'done', cancelled: true, still_running: 'from-the-phone', tab_id: ask.tab_id, reply_id: ask.assistant_message_id })
    expect(sent().at(-1)).toEqual({ type: 'rejoin', tab_id: ask.tab_id, assistant_message_id: 'from-the-phone' })
    frame({ type: 'rejoin', tab_id: ask.tab_id, data: { running: true, live: true, message_id: 'from-the-phone', text: 'Asked on the phone' } })
    expect(screen.getByText('Asked on the phone')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    expect(sent().at(-1)).toMatchObject({ type: 'cancel', assistant_message_id: 'from-the-phone' })
  })

  it('a late answer to an old Stop never touches the question asked since', () => {
    const { frame, type, ask } = start()
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    type('something new')
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const next = sent().at(-1)!
    expect(next.messages.at(-1)!.content).toBe('something new')
    const old = { tab_id: ask.tab_id, reply_id: ask.assistant_message_id }
    frame({ type: 'done', ...old })
    frame({ type: 'cancelled', ...old })
    frame({ type: 'done', cancelled: true, still_running: 'other-device', ...old })
    expect(sent().at(-1)).toBe(next) // it did not go and join the other one
    frame({ type: 'token', tab_id: ask.tab_id, reply_id: next.assistant_message_id, data: 'Answer to the new one' })
    expect(screen.getByText('Answer to the new one')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    expect(sent().at(-1)).toMatchObject({ type: 'cancel', assistant_message_id: next.assistant_message_id })
  })

  it('Stop during an email or a commit says what happened, stays stopped, and sends what was waiting', async () => {
    const { frame, ask } = start()
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    const old = { tab_id: ask.tab_id, reply_id: ask.assistant_message_id }
    frame({ type: 'thinking', data: true, ...old })
    frame({ type: 'token', data: 'The email was sent before you stopped.', ...old })
    expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
    frame({ type: 'cancelled', ...old })
    frame({ type: 'done', cancelled: true, ...old })
    expect(screen.getByText('Part 1. The email was sent before you stopped.')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
  })

  it('a plan stays in the chat that asked for it, and is answered and stopped there', () => {
    const { frame, ask } = start()
    fireEvent.click(screen.getByTestId('new-tab-button'))
    // It arrives while another chat is open.
    frame({ type: 'plan_banner', tab_id: ask.tab_id, reply_id: ask.assistant_message_id, data: { id: 'p1', plan: 'Do the work' } })
    expect(screen.queryByTestId('plan-banner-confirm')).toBeNull()
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId(`tab-${ask.tab_id}`))
    fireEvent.click(screen.getByTestId('plan-banner-confirm'))
    const plan = sent().at(-1)!
    expect(plan).toMatchObject({ type: 'plan_confirm', id: 'p1', tab_id: ask.tab_id })
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    expect(sent().at(-1)).toEqual({ type: 'cancel', tab_id: ask.tab_id, assistant_message_id: plan.assistant_message_id })
  })

  it('shows a plan that was finished while this device was away', () => {
    const { frame, ask } = start()
    frame({ type: 'connection_lost' })
    frame({ type: 'connection_restored' })
    frame({ type: 'rejoin', tab_id: ask.tab_id, data: { running: false, plan: { id: 'p2', plan: 'The better plan' } } })
    expect(screen.getByText('The better plan')).toBeInTheDocument()
    expect(screen.queryByText(/didn't reach your computer/)).toBeNull()
    expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
  })

  it.each(['a new chat', 'the chat it opened with'])('saved chats that arrive late never take over %s', async (where) => {
    let arrive = (_: unknown) => {}
    const late = new Promise((resolve) => { arrive = resolve })
    mockGet.mockImplementation((path: string) => path === '/chat/history' ? late : Promise.resolve({}))
    render(<ChatPanel />)
    if (where === 'a new chat') fireEvent.click(screen.getByTestId('new-tab-button'))
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'private question' } })
    await act(async () => arrive({
      active_tab_id: 'alpha',
      tabs: [{ id: 'alpha', name: 'Alpha', messages: [{ id: 'm1', role: 'user', content: 'alpha message' }] }],
    }))
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    expect(screen.getByTestId('tab-alpha')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Close chats'))
    expect(screen.getByTestId('chat-input')).toHaveValue('private question')
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    expect(sent().at(-1)!.tab_id).not.toBe('alpha')
    expect(sent().at(-1)!.messages.map((m) => m.content)).toEqual(['private question'])
  })

  it('auto-resends a lost send once seamlessly, and offers Retry only if the auto-retry also fails', async () => {
    const { rerender } = render(<ChatPanel />)
    const frame = (f: Record<string, unknown>) => {
      last = f
      rerender(<ChatPanel />)
    }
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'hello?' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const firstSend = sent()[0]
    const { tab_id, assistant_message_id } = firstSend

    // First drop before the server ever received the message: auto-resends seamlessly once.
    frame({ type: 'connection_lost' })
    frame({ type: 'connection_restored' })
    frame({ type: 'rejoin', tab_id, data: { running: false } })

    await waitFor(() => {
      const userTurnSends = sent().filter((m) => !m.type && m.assistant_message_id === assistant_message_id)
      expect(userTurnSends).toHaveLength(2)
    })
    const autoRetrySend = sent().filter((m) => !m.type && m.assistant_message_id === assistant_message_id)[1]
    expect(autoRetrySend).toEqual(firstSend)
    expect(screen.queryByText(/didn't reach your computer/)).toBeNull()
    expect(screen.queryByTestId('retry-last-turn')).toBeNull()
    expect(screen.getByTestId('chat-stop-btn')).toBeInTheDocument()

    // Second drop where even the automatic retry never reached the server: fall back to Retry.
    frame({ type: 'connection_lost' })
    frame({ type: 'connection_restored' })
    frame({ type: 'rejoin', tab_id, data: { running: false } })

    expect(await screen.findByText(/didn't reach your computer/)).toBeInTheDocument()
    expect(screen.getByTestId('retry-last-turn')).toBeInTheDocument()
  })

  it('a late rejoin after Stop and a new question never overwrites the new reply or steals the next Stop', () => {
    const { frame, type, ask } = start()
    // Reconnect starts a rejoin for the first reply, then the user stops it and asks a new question.
    frame({ type: 'connection_lost' })
    frame({ type: 'connection_restored' })
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    type('second question')
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const second = sent().filter((m) => !m.type).at(-1)!
    expect(second.assistant_message_id).not.toBe(ask.assistant_message_id)

    // A late rejoin for the stopped first reply arrives (both running and finished variants).
    frame({
      type: 'rejoin',
      tab_id: ask.tab_id,
      reply_id: ask.assistant_message_id,
      data: { running: true, live: true, message_id: ask.assistant_message_id, text: 'Stale first reply' },
    })
    frame({
      type: 'rejoin',
      tab_id: ask.tab_id,
      reply_id: ask.assistant_message_id,
      data: { running: false },
    })

    // The new reply keeps streaming and pressing Stop still targets the second reply.
    frame({ type: 'token', tab_id: ask.tab_id, reply_id: second.assistant_message_id, data: 'Fresh second answer' })
    expect(screen.getByText('Fresh second answer')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    expect(sent().filter((m) => m.type === 'cancel').at(-1)).toEqual({
      type: 'cancel',
      tab_id: ask.tab_id,
      assistant_message_id: second.assistant_message_id,
    })
  })

  it('a group reply keeps each assistant in its own bubble while viewing another chat', () => {
    const { rerender } = render(<ChatPanel />)
    const frame = (f: Record<string, unknown>) => {
      last = f
      rerender(<ChatPanel />)
    }
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'ask both' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const ask = sent()[0]

    // Group reply opens two bubbles on tab 1, then user switches to a new chat.
    frame({ type: 'multi_ai_turn_start', tab_id: ask.tab_id, data: { model: 'claude', round: 1, message_id: `${ask.assistant_message_id}-claude` } })
    frame({ type: 'multi_ai_turn_start', tab_id: ask.tab_id, data: { model: 'gemini', round: 1, message_id: `${ask.assistant_message_id}-gemini` } })
    fireEvent.click(screen.getByTestId('new-tab-button'))

    // Tokens for both assistants arrive while tab 1 is in the background.
    frame({ type: 'token', tab_id: ask.tab_id, model: 'claude', data: 'FIRST' })
    frame({ type: 'token', tab_id: ask.tab_id, model: 'gemini', data: 'SECOND' })
    frame({ type: 'token', tab_id: ask.tab_id, model: 'claude', data: '-CLAUDE' })
    frame({ type: 'token', tab_id: ask.tab_id, model: 'gemini', data: '-GEMINI' })
    frame({ type: 'done', tab_id: ask.tab_id })

    // Switch back to tab 1 and verify each assistant kept its own bubble with zero mixing.
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId(`tab-${ask.tab_id}`))
    expect(screen.getByText('FIRST-CLAUDE')).toBeInTheDocument()
    expect(screen.getByText('SECOND-GEMINI')).toBeInTheDocument()
    expect(screen.queryByText(/FIRST.*SECOND/)).toBeNull()
  })

  it('renaming and archiving the opening chat before saved chats arrive preserves both', async () => {
    let arrive = (_: unknown) => {}
    const late = new Promise((resolve) => { arrive = resolve })
    mockGet.mockImplementation((path: string) => path === '/chat/history' ? late : Promise.resolve({}))
    render(<ChatPanel />)

    // Open the switcher to find the opening tab's id, rename it, and archive it before /chat/history resolves.
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    const menuBtn = document.querySelector<HTMLButtonElement>('[data-testid^="chat-row-menu-"]')!
    const openingId = menuBtn.getAttribute('data-testid')!.replace('chat-row-menu-', '')
    fireEvent.click(menuBtn)
    fireEvent.click(screen.getByTestId(`rename-session-${openingId}`))
    const renameInput = screen.getByTestId(`rename-input-${openingId}`)
    fireEvent.change(renameInput, { target: { value: 'Kept Title' } })
    fireEvent.keyDown(renameInput, { key: 'Enter' })

    fireEvent.click(screen.getByTestId(`chat-row-menu-${openingId}`))
    fireEvent.click(screen.getByTestId(`archive-session-${openingId}`))

    // Now /chat/history arrives late with another saved tab.
    await act(async () => arrive({
      active_tab_id: 'alpha',
      tabs: [{ id: 'alpha', name: 'Alpha', messages: [{ id: 'm1', role: 'user', content: 'alpha message' }] }],
    }))

    // The archived opening chat is still present with its renamed title and archived state.
    expect(screen.getByTestId('tab-alpha')).toBeInTheDocument()
    expect(screen.queryByTestId(`tab-${openingId}`)).toBeNull()
    const archivedToggle = screen.getByRole('button', { name: /archived/i })
    fireEvent.click(archivedToggle)
    expect(screen.getByTestId(`tab-${openingId}`)).toHaveTextContent('Kept Title')
  })

  it('closing the active chat clears a pending image so the next chat never sends it', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 'chat-a',
      tabs: [
        { id: 'chat-a', name: 'Chat A', messages: [{ id: 'a1', role: 'user', content: 'from A' }] },
        { id: 'chat-b', name: 'Chat B', messages: [{ id: 'b1', role: 'user', content: 'from B' }] },
      ],
    })
    render(<ChatPanel />)
    await screen.findByText('from A')

    // Attach a private image in Chat A, then close Chat A.
    const file = new File(['secret'], 'private.png', { type: 'image/png' })
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!
    await act(async () => {
      fireEvent.change(picker, { target: { files: [file] } })
    })
    await screen.findByAltText('Pasted')

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId('chat-row-menu-chat-a'))
    fireEvent.click(screen.getByTestId('close-tab-chat-a'))
    fireEvent.click(screen.getByTestId('confirm-delete-session-chat-a'))
    fireEvent.click(screen.getByLabelText('Close chats'))

    expect(screen.queryByAltText('Pasted')).toBeNull()
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'hello in B' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const msg = sent().at(-1)!
    expect(msg.tab_id).toBe('chat-b')
    expect(msg.messages.at(-1)!.content).toBe('hello in B')
    expect(msg.messages.at(-1)!.image).toBeUndefined()
  })

  it('archiving the last unarchived chat clears a pending image so the new chat never sends it', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 'only-chat',
      tabs: [
        { id: 'only-chat', name: 'Only Chat', messages: [{ id: 'm1', role: 'user', content: 'solo' }] },
      ],
    })
    render(<ChatPanel />)
    await screen.findByText('solo')

    const file = new File(['secret'], 'private.png', { type: 'image/png' })
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!
    await act(async () => {
      fireEvent.change(picker, { target: { files: [file] } })
    })
    await screen.findByAltText('Pasted')

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId('chat-row-menu-only-chat'))
    fireEvent.click(screen.getByTestId('archive-session-only-chat'))
    fireEvent.click(screen.getByLabelText('Close chats'))

    expect(screen.queryByAltText('Pasted')).toBeNull()
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'fresh chat msg' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const msg = sent().at(-1)!
    expect(msg.tab_id).not.toBe('only-chat')
    expect(msg.messages.at(-1)!.content).toBe('fresh chat msg')
    expect(msg.messages.at(-1)!.image).toBeUndefined()
  })

  it('reloading after sending in a new chat before history loads keeps its own tab ID instead of the old work chat ID', () => {
    // Seed local cache with an old work chat.
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify({
        origin: 'local',
        tabId: 'work-tab-1',
        messages: [{ id: 'w1', role: 'user', content: 'work notes' }],
      }),
    )
    // Keep /chat/history pending so history never hydrates before reload.
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? new Promise(() => {}) : Promise.resolve({}),
    )

    const { unmount } = render(<ChatPanel />)
    fireEvent.click(screen.getByTestId('new-tab-button'))
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'my private note' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const firstSend = sent().at(-1)!
    expect(firstSend.tab_id).not.toBe('work-tab-1')

    // Simulate reload before history arrives.
    unmount()
    mockSend.mockClear()
    render(<ChatPanel />)
    expect(screen.getAllByText('my private note').length).toBeGreaterThanOrEqual(1)
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'follow up' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const afterReload = sent().at(-1)!
    expect(afterReload.tab_id).toBe(firstSend.tab_id)
    expect(afterReload.tab_id).not.toBe('work-tab-1')
  })

  it('rescues a touched cached chat deleted on another device with a fresh ID, and preserves server renames when sending early', async () => {
    // Part 1: cached opening chat was deleted on another device (missing from /chat/history).
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify({
        origin: 'local',
        tabId: 'deleted-elsewhere',
        messages: [{ id: 'old-1', role: 'user', content: 'cached question' }],
      }),
    )
    let arrive = (_: unknown) => {}
    const late1 = new Promise((resolve) => { arrive = resolve })
    mockGet.mockImplementation((path: string) => path === '/chat/history' ? late1 : Promise.resolve({}))

    const first = render(<ChatPanel />)
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'unsent draft to rescue' } })
    await act(async () => arrive({
      active_tab_id: 'other-tab',
      tabs: [{ id: 'other-tab', name: 'Other', messages: [{ id: 'o1', role: 'user', content: 'other msg' }] }],
      deleted_tab_ids: { 'deleted-elsewhere': '2026-01-01T00:00:00.000Z' },
    }))
    // Sending now must use a brand new ID, never the deleted server tab ID, and keep cached + new messages.
    expect(screen.getByTestId('chat-input')).toHaveValue('unsent draft to rescue')
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const rescuedSend = sent().at(-1)!
    expect(rescuedSend.tab_id).not.toBe('deleted-elsewhere')
    expect(rescuedSend.tab_id).not.toBe('other-tab')
    expect(rescuedSend.messages.map((m) => m.content)).toEqual(['cached question', 'unsent draft to rescue'])
    first.unmount()

    // Part 2: cached opening chat WAS renamed on the server; sending early must preserve the server custom name.
    vi.clearAllMocks()
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify({
        origin: 'local',
        tabId: 'renamed-tab',
        messages: [{ id: 'r1', role: 'user', content: 'initial auto title' }],
      }),
    )
    let arrive2 = (_: unknown) => {}
    const late2 = new Promise((resolve) => { arrive2 = resolve })
    mockGet.mockImplementation((path: string) => path === '/chat/history' ? late2 : Promise.resolve({}))

    render(<ChatPanel />)
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'quick follow up' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    await act(async () => arrive2({
      active_tab_id: 'renamed-tab',
      tabs: [{
        id: 'renamed-tab',
        name: 'Custom Server Title',
        updatedAt: '2020-01-01T00:00:00.000Z',
        messages: [{ id: 'r1', role: 'user', content: 'initial auto title' }],
      }],
    }))
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    expect(screen.getByTestId('tab-renamed-tab')).toHaveTextContent('Custom Server Title')
  })

  it('stopping a 3-turn multi-AI conversation routes a late token without model to the 3rd bubble, not the 1st', () => {
    const { rerender } = render(<ChatPanel />)
    const frame = (f: Record<string, unknown>) => {
      last = f
      rerender(<ChatPanel />)
    }
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'debate this' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const ask = sent()[0]
    const replyId = ask.assistant_message_id

    // Turn 1 (reuses replyId), Turn 2 (replyId-2), Turn 3 (replyId-3).
    frame({ type: 'multi_ai_turn_start', tab_id: ask.tab_id, data: { model: 'claude', round: 1, message_id: replyId } })
    frame({ type: 'token', tab_id: ask.tab_id, reply_id: replyId, model: 'claude', data: 'Turn one.' })
    frame({ type: 'multi_ai_turn_end', tab_id: ask.tab_id, data: { model: 'claude', round: 1 } })

    frame({ type: 'multi_ai_turn_start', tab_id: ask.tab_id, data: { model: 'gemini', round: 2, message_id: `${replyId}-2` } })
    frame({ type: 'token', tab_id: ask.tab_id, reply_id: replyId, model: 'gemini', data: 'Turn two.' })
    frame({ type: 'multi_ai_turn_end', tab_id: ask.tab_id, data: { model: 'gemini', round: 2 } })

    frame({ type: 'multi_ai_turn_start', tab_id: ask.tab_id, data: { model: 'claude', round: 3, message_id: `${replyId}-3` } })
    frame({ type: 'token', tab_id: ask.tab_id, reply_id: replyId, model: 'claude', data: 'Turn three' })

    // User stops during turn 3, then a late token arrives without model or message_id.
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    frame({ type: 'token', tab_id: ask.tab_id, reply_id: replyId, data: ' tail.' })

    expect(screen.getByText('Turn one.')).toBeInTheDocument()
    expect(screen.getByText('Turn two.')).toBeInTheDocument()
    expect(screen.getByText('Turn three tail.')).toBeInTheDocument()
  })

  it('replaces a cached tab deleted on another device with a fresh ID even when server tabs are empty', async () => {
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify({
        origin: 'local',
        tabId: 'last-deleted-tab',
        messages: [{ id: 'old-1', role: 'user', content: 'old message' }],
      }),
    )
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history'
        ? Promise.resolve({
            tabs: [],
            active_tab_id: '',
            deleted_tab_ids: { 'last-deleted-tab': '2026-01-01T00:00:00.000Z' },
          })
        : Promise.resolve({}),
    )

    render(<ChatPanel />)
    await waitFor(() => expect(screen.queryByText('old message')).toBeNull())

    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'brand new message' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const msg = sent().at(-1)!
    expect(msg.tab_id).not.toBe('last-deleted-tab')
    expect(msg.messages.map((m) => m.content)).toEqual(['brand new message'])
  })

  it('rescues an open chat onto a fresh ID when deleted on another device before live sync', async () => {
    let historyResponse: Record<string, unknown> = {
      active_tab_id: 'open-tab',
      tabs: [
        { id: 'open-tab', name: 'Open Tab', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'earlier' }] },
        { id: 'other-tab', name: 'Other Tab', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm2', role: 'user', content: 'other' }] },
      ],
      deleted_tab_ids: {},
    }
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? Promise.resolve(historyResponse) : Promise.resolve({}),
    )

    render(<ChatPanel />)
    await screen.findByText('earlier')

    // User starts typing a draft while another device deletes open-tab.
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'draft after delete' } })
    historyResponse = {
      active_tab_id: 'other-tab',
      tabs: [
        { id: 'other-tab', name: 'Other Tab', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm2', role: 'user', content: 'other' }] },
      ],
      deleted_tab_ids: { 'open-tab': '2026-01-02T00:00:00.000Z' },
    }

    // Trigger syncHistoryFromServer by toggling panel visibility off -> on.
    act(() => { useAppStore.setState({ chatOpen: false }) })
    await act(async () => { useAppStore.setState({ chatOpen: true }) })

    expect(screen.getByTestId('chat-input')).toHaveValue('draft after delete')
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const msg = sent().at(-1)!
    expect(msg.tab_id).not.toBe('open-tab')
    expect(msg.tab_id).not.toBe('other-tab')
    expect(msg.messages.map((m) => m.content)).toEqual(['earlier', 'draft after delete'])
  })

  it('discards a slow-loading image whose FileReader finishes after switching to another chat', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 'chat-a',
      tabs: [
        { id: 'chat-a', name: 'Chat A', messages: [{ id: 'a1', role: 'user', content: 'from A' }] },
        { id: 'chat-b', name: 'Chat B', messages: [{ id: 'b1', role: 'user', content: 'from B' }] },
      ],
    })
    const pendingReaders: Array<{ result: string | null; onload: (() => void) | null }> = []
    const OriginalFileReader = globalThis.FileReader
    class SlowFileReader {
      result: string | null = null
      onload: (() => void) | null = null
      readAsDataURL() {
        pendingReaders.push(this)
      }
    }
    vi.stubGlobal('FileReader', SlowFileReader)
    try {
      render(<ChatPanel />)
      await screen.findByText('from A')

      // Start reading a private image in Chat A, but switch to Chat B before onload fires.
      const file = new File(['secret'], 'private.png', { type: 'image/png' })
      const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!
      fireEvent.change(picker, { target: { files: [file] } })
      expect(pendingReaders).toHaveLength(1)

      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      fireEvent.click(screen.getByTestId('tab-chat-b'))
      await screen.findByText('from B')

      // Now the slow FileReader from Chat A finally finishes.
      act(() => {
        pendingReaders[0].result = 'data:image/png;base64,SECRET'
        pendingReaders[0].onload?.()
      })

      expect(screen.queryByAltText('Pasted')).toBeNull()
      fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'clean message in B' } })
      fireEvent.click(screen.getByTestId('chat-send-btn'))
      const msg = sent().at(-1)!
      expect(msg.tab_id).toBe('chat-b')
      expect(msg.messages.at(-1)!.content).toBe('clean message in B')
      expect(msg.messages.at(-1)!.image).toBeUndefined()
    } finally {
      vi.stubGlobal('FileReader', OriginalFileReader)
    }
  })

  it('clearing history also clears any pending image attachment', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 'chat-a',
      tabs: [{ id: 'chat-a', name: 'Chat A', messages: [{ id: 'a1', role: 'user', content: 'from A' }] }],
    })
    render(<ChatPanel />)
    await screen.findByText('from A')

    const file = new File(['secret'], 'private.png', { type: 'image/png' })
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!
    await act(async () => {
      fireEvent.change(picker, { target: { files: [file] } })
    })
    await screen.findByAltText('Pasted')

    fireEvent.click(screen.getByTestId('chat-header-switcher'))
    fireEvent.click(screen.getByTestId('clear-history-button'))
    await waitFor(() => expect(screen.getByTestId('confirm-modal-confirm')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('confirm-modal-confirm'))

    await waitFor(() => expect(screen.queryByAltText('Pasted')).toBeNull())
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'fresh after clear' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const msg = sent().at(-1)!
    expect(msg.messages.at(-1)!.content).toBe('fresh after clear')
    expect(msg.messages.at(-1)!.image).toBeUndefined()
  })

  it('lets a newer rename from another device beat an older local rename', async () => {
    let historyResponse: Record<string, unknown> = {
      active_tab_id: 'sync-tab',
      tabs: [
        {
          id: 'sync-tab',
          name: 'Original',
          updatedAt: '2026-01-01T00:00:00.000Z',
          messages: [{ id: 's1', role: 'user', content: 'hello' }],
        },
      ],
    }
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? Promise.resolve(historyResponse) : Promise.resolve({}),
    )

    render(<ChatPanel />)
    await screen.findByText('hello')

    // Rename locally on Mac.
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId('chat-row-menu-sync-tab'))
    fireEvent.click(screen.getByTestId('rename-session-sync-tab'))
    const renameInput = screen.getByTestId('rename-input-sync-tab')
    fireEvent.change(renameInput, { target: { value: 'Mac Rename' } })
    fireEvent.keyDown(renameInput, { key: 'Enter' })
    expect(screen.getByTestId('tab-sync-tab')).toHaveTextContent('Mac Rename')

    // A newer rename arrives from the phone.
    historyResponse = {
      active_tab_id: 'sync-tab',
      tabs: [
        {
          id: 'sync-tab',
          name: 'Phone Newer Name',
          updatedAt: '2099-01-01T00:00:00.000Z',
          messages: [{ id: 's1', role: 'user', content: 'hello' }],
        },
      ],
    }
    act(() => { useAppStore.setState({ chatOpen: false }) })
    await act(async () => { useAppStore.setState({ chatOpen: true }) })

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    await waitFor(() => expect(screen.getByTestId('tab-sync-tab')).toHaveTextContent('Phone Newer Name'))
  })

  it('rescues a chat onto a fresh ID when PUT /chat/history returns it in deleted_tab_ids', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 'tab-a',
      tabs: [
        { id: 'tab-a', name: 'Tab A', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'old msg' }] },
        { id: 'tab-b', name: 'Tab B', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm2', role: 'user', content: 'other msg' }] },
      ],
      deleted_tab_ids: {},
    })
    render(<ChatPanel />)
    await screen.findByText('old msg')

    vi.useFakeTimers()
    try {
      mockPut.mockClear()
      mockPut
        .mockResolvedValueOnce({
          ok: true,
          data: {
            active_tab_id: 'tab-b',
            tabs: [{ id: 'tab-b', name: 'Tab B', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm2', role: 'user', content: 'other msg' }] }],
            deleted_tab_ids: { 'tab-a': '2026-01-02T00:00:00.000Z' },
          },
        })
        .mockImplementation((_path: string, body: { tabs: Array<{ id: string; revision?: number }> }) =>
          Promise.resolve({
            ok: true,
            data: { active_tab_id: body.tabs[0]?.id ?? '', tabs: body.tabs, deleted_tab_ids: { 'tab-a': '2026-01-02T00:00:00.000Z' } },
          }),
        )

      fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'important note' } })
      fireEvent.click(screen.getByTestId('chat-send-btn'))

      // First debounced PUT gets rejected by server tombstone for tab-a, triggering rescue onto a fresh ID.
      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      // Second debounced PUT persists the rescued tab under its fresh ID.
      await act(async () => { await vi.advanceTimersByTimeAsync(550) })

      expect(mockPut).toHaveBeenCalledTimes(2)
      const secondPayload = mockPut.mock.calls[1][1] as { tabs: Array<{ id: string; messages: Array<{ content: string }> }> }
      const rescued = secondPayload.tabs.find((t) => t.id !== 'tab-a' && t.id !== 'tab-b')
      expect(rescued).toBeDefined()
      expect(rescued!.messages.map((m) => m.content)).toContain('old msg')
      expect(rescued!.messages.map((m) => m.content)).toContain('important note')
      expect(screen.getByText('important note')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('syncs bumped revision from PUT /chat/history so a second rename sends the latest revision', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 'tab-rev',
      tabs: [
        { id: 'tab-rev', name: 'Start', revision: 1, updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'r1', role: 'user', content: 'hi' }] },
      ],
    })
    render(<ChatPanel />)
    await screen.findByText('hi')

    vi.useFakeTimers()
    try {
      mockPut.mockClear()
      mockPut
        .mockResolvedValueOnce({
          ok: true,
          data: {
            active_tab_id: 'tab-rev',
            tabs: [{ id: 'tab-rev', name: 'First Rename', revision: 2, updatedAt: '2026-01-01T00:00:01.000Z', messages: [{ id: 'r1', role: 'user', content: 'hi' }] }],
            deleted_tab_ids: {},
          },
        })
        .mockResolvedValueOnce({
          ok: true,
          data: {
            active_tab_id: 'tab-rev',
            tabs: [{ id: 'tab-rev', name: 'Second Rename', revision: 3, updatedAt: '2026-01-01T00:00:02.000Z', messages: [{ id: 'r1', role: 'user', content: 'hi' }] }],
            deleted_tab_ids: {},
          },
        })

      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      fireEvent.click(screen.getByTestId('chat-row-menu-tab-rev'))
      fireEvent.click(screen.getByTestId('rename-session-tab-rev'))
      fireEvent.change(screen.getByTestId('rename-input-tab-rev'), { target: { value: 'First Rename' } })
      fireEvent.keyDown(screen.getByTestId('rename-input-tab-rev'), { key: 'Enter' })

      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      // Updating local revision from the save response must not trigger a redundant PUT loop.
      await act(async () => { await vi.advanceTimersByTimeAsync(600) })
      expect(mockPut).toHaveBeenCalledTimes(1)
      const firstPayload = mockPut.mock.calls[0][1] as { tabs: Array<{ id: string; name: string; revision?: number }> }
      expect(firstPayload.tabs[0]).toMatchObject({ id: 'tab-rev', name: 'First Rename', revision: 1 })

      fireEvent.click(screen.getByTestId('chat-row-menu-tab-rev'))
      fireEvent.click(screen.getByTestId('rename-session-tab-rev'))
      fireEvent.change(screen.getByTestId('rename-input-tab-rev'), { target: { value: 'Second Rename' } })
      fireEvent.keyDown(screen.getByTestId('rename-input-tab-rev'), { key: 'Enter' })

      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      expect(mockPut).toHaveBeenCalledTimes(2)
      const secondPayload = mockPut.mock.calls[1][1] as { tabs: Array<{ id: string; name: string; revision?: number }> }
      expect(secondPayload.tabs[0]).toMatchObject({ id: 'tab-rev', name: 'Second Rename', revision: 2 })
    } finally {
      vi.useRealTimers()
    }
  })

  it('syncs phone rename and archive from PUT /chat/history so a stale Mac never overwrites them on the next save', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 't2',
      tabs: [
        { id: 't1', name: 'Original Name', archived: false, revision: 1, updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'first chat' }] },
        { id: 't2', name: 'Active Chat', archived: false, revision: 1, updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm2', role: 'user', content: 'second chat' }] },
      ],
      deleted_tab_ids: {},
    })
    render(<ChatPanel />)
    await screen.findByText('second chat')

    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-01-05T00:00:00.000Z'))
    try {
      mockPut.mockClear()
      mockPut
        .mockResolvedValueOnce({
          ok: true,
          data: {
            active_tab_id: 't2',
            tabs: [
              { id: 't1', name: 'Renamed on phone', archived: true, revision: 3, updatedAt: '2026-01-02T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'first chat' }] },
              { id: 't2', name: 'Active Chat', archived: false, revision: 2, updatedAt: '2026-01-02T00:00:00.000Z', messages: [{ id: 'm2', role: 'user', content: 'second chat' }] },
            ],
            deleted_tab_ids: {},
          },
        })
        .mockResolvedValueOnce({
          ok: true,
          data: {
            active_tab_id: 't2',
            tabs: [
              { id: 't1', name: 'Renamed on phone', archived: true, revision: 3, updatedAt: '2026-01-02T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'first chat' }] },
              { id: 't2', name: 'Active Chat', archived: false, revision: 3, updatedAt: '2026-01-02T00:00:05.000Z', messages: [{ id: 'm2', role: 'user', content: 'second chat' }] },
            ],
            deleted_tab_ids: {},
          },
        })

      // Trigger a save in t2 while Mac still has stale metadata for t1.
      fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'hello from mac' } })
      fireEvent.click(screen.getByTestId('chat-send-btn'))

      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      // Learning phone metadata from the PUT response must not trigger a redundant PUT loop.
      await act(async () => { await vi.advanceTimersByTimeAsync(600) })
      expect(mockPut).toHaveBeenCalledTimes(1)

      // Next save from Mac (e.g. renaming t2) must carry t1's synced phone name, archived flag, and revision.
      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      fireEvent.click(screen.getByTestId('chat-row-menu-t2'))
      fireEvent.click(screen.getByTestId('rename-session-t2'))
      fireEvent.change(screen.getByTestId('rename-input-t2'), { target: { value: 'Active Chat Renamed' } })
      fireEvent.keyDown(screen.getByTestId('rename-input-t2'), { key: 'Enter' })

      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      expect(mockPut).toHaveBeenCalledTimes(2)
      const secondPayload = mockPut.mock.calls[1][1] as {
        tabs: Array<{ id: string; name: string; archived?: boolean; revision?: number }>
      }
      const syncedT1 = secondPayload.tabs.find((t) => t.id === 't1')
      expect(syncedT1).toMatchObject({
        id: 't1',
        name: 'Renamed on phone',
        archived: true,
        revision: 3,
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('retries a mid-reply rename cleanly when PUT /chat/history refuses it due to a stale revision', async () => {
    mockGet.mockResolvedValue({
      active_tab_id: 't1',
      tabs: [
        { id: 't1', name: 'Old name', revision: 2, updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'hi' }] },
      ],
      deleted_tab_ids: {},
    })
    render(<ChatPanel />)
    await screen.findByText('hi')

    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-01-05T00:00:00.000Z'))
    try {
      mockPut.mockClear()
      mockPut
        .mockResolvedValueOnce({
          ok: true,
          data: {
            active_tab_id: 't1',
            // Server refused 'New name' because a finished reply bumped revision to 3.
            tabs: [{ id: 't1', name: 'Old name', revision: 3, updatedAt: '2026-01-01T00:00:05.000Z', messages: [{ id: 'm1', role: 'user', content: 'hi' }] }],
            deleted_tab_ids: {},
          },
        })
        .mockResolvedValueOnce({
          ok: true,
          data: {
            active_tab_id: 't1',
            // Retry with revision 3 is accepted.
            tabs: [{ id: 't1', name: 'New name', revision: 4, updatedAt: '2026-01-01T00:00:06.000Z', messages: [{ id: 'm1', role: 'user', content: 'hi' }] }],
            deleted_tab_ids: {},
          },
        })

      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      fireEvent.click(screen.getByTestId('chat-row-menu-t1'))
      fireEvent.click(screen.getByTestId('rename-session-t1'))
      fireEvent.change(screen.getByTestId('rename-input-t1'), { target: { value: 'New name' } })
      fireEvent.keyDown(screen.getByTestId('rename-input-t1'), { key: 'Enter' })

      // First PUT sends 'New name' with stale revision 2; server refuses and returns revision 3.
      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      expect(mockPut).toHaveBeenCalledTimes(1)
      const firstPayload = mockPut.mock.calls[0][1] as { tabs: Array<{ id: string; name: string; revision?: number }> }
      expect(firstPayload.tabs[0]).toMatchObject({ id: 't1', name: 'New name', revision: 2 })

      // Because the rename was not accepted and revision bumped, debounced save retries with revision 3.
      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      expect(mockPut).toHaveBeenCalledTimes(2)
      const secondPayload = mockPut.mock.calls[1][1] as { tabs: Array<{ id: string; name: string; revision?: number }> }
      expect(secondPayload.tabs[0]).toMatchObject({ id: 't1', name: 'New name', revision: 3 })

      // After acceptance, no further PUT loop occurs and UI keeps the new name.
      await act(async () => { await vi.advanceTimersByTimeAsync(600) })
      expect(mockPut).toHaveBeenCalledTimes(2)
      expect(screen.getByTestId('tab-t1')).toHaveTextContent('New name')
    } finally {
      vi.useRealTimers()
    }
  })

  it('preserves a pending local rename made mid-reply when reconnecting after the reply finishes', async () => {
    let historyResponse: Record<string, unknown> = {
      active_tab_id: 'mid-tab',
      tabs: [
        {
          id: 'mid-tab',
          name: 'Original Title',
          updatedAt: '2026-01-01T00:00:00.000Z',
          messages: [{ id: 'm1', role: 'user', content: 'start' }],
        },
      ],
    }
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? Promise.resolve(historyResponse) : Promise.resolve({}),
    )
    // Keep PUT pending so the local rename has not yet been accepted by the server.
    mockPut.mockImplementation(() => new Promise(() => {}))

    const { rerender } = render(<ChatPanel />)
    const frame = (f: Record<string, unknown>) => {
      last = f
      rerender(<ChatPanel />)
    }
    await screen.findByText('start')

    // Send a message, then rename the chat while the reply is in flight.
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'keep going' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const ask = sent().at(-1)!
    frame({ type: 'token', tab_id: 'mid-tab', data: 'Working...' })

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId('chat-row-menu-mid-tab'))
    fireEvent.click(screen.getByTestId('rename-session-mid-tab'))
    fireEvent.change(screen.getByTestId('rename-input-mid-tab'), { target: { value: 'Renamed Mid-Reply' } })
    fireEvent.keyDown(screen.getByTestId('rename-input-mid-tab'), { key: 'Enter' })
    fireEvent.click(screen.getByLabelText('Close chats'))

    // Reply finishes on the server with a newer updatedAt, without changing the server title.
    historyResponse = {
      active_tab_id: 'mid-tab',
      tabs: [
        {
          id: 'mid-tab',
          name: 'Original Title',
          updatedAt: '2099-01-01T00:00:00.000Z',
          messages: [
            { id: 'm1', role: 'user', content: 'start' },
            { id: ask.assistant_message_id, role: 'assistant', content: 'Finished reply text', server_saved: true, model: 'claude' },
          ],
        },
      ],
    }
    frame({ type: 'connection_lost' })
    frame({ type: 'connection_restored' })
    frame({ type: 'rejoin', tab_id: 'mid-tab', data: { running: false } })

    expect(await screen.findByText('Finished reply text')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    expect(screen.getByTestId('tab-mid-tab')).toHaveTextContent('Renamed Mid-Reply')
  })

  it('loads the target tab draft when switching away from a tab deleted on another device', async () => {
    let historyResponse: Record<string, unknown> = {
      active_tab_id: 'tab-1',
      tabs: [
        { id: 'tab-1', name: 'Tab 1', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'a1', role: 'user', content: 'one' }] },
        { id: 'tab-2', name: 'Tab 2', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'b1', role: 'user', content: 'two' }] },
      ],
      deleted_tab_ids: {},
    }
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? Promise.resolve(historyResponse) : Promise.resolve({}),
    )

    render(<ChatPanel />)
    await screen.findByText('one')

    // Write a draft in Tab 2, then return to Tab 1 without typing in Tab 1.
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId('tab-tab-2'))
    await screen.findByText('two')
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'draft in tab 2' } })

    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    fireEvent.click(screen.getByTestId('tab-tab-1'))
    await screen.findByText('one')
    expect(screen.getByTestId('chat-input')).toHaveValue('')

    // Another device deletes Tab 1; live sync switches to Tab 2 and loads its draft.
    historyResponse = {
      active_tab_id: 'tab-2',
      tabs: [
        { id: 'tab-2', name: 'Tab 2', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'b1', role: 'user', content: 'two' }] },
      ],
      deleted_tab_ids: { 'tab-1': '2026-01-02T00:00:00.000Z' },
    }
    act(() => { useAppStore.setState({ chatOpen: false }) })
    await act(async () => { useAppStore.setState({ chatOpen: true }) })

    expect(screen.getByTestId('chat-input')).toHaveValue('draft in tab 2')
  })

  it('reschedules an active group-reply rejoin timer onto the fresh tab ID when rescuing a deleted tab', async () => {
    let historyResponse: Record<string, unknown> = {
      active_tab_id: 'group-tab',
      tabs: [
        { id: 'group-tab', name: 'Group', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'g1', role: 'user', content: 'ask team' }] },
        { id: 'other-tab', name: 'Other', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'o1', role: 'user', content: 'other' }] },
      ],
      deleted_tab_ids: {},
    }
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? Promise.resolve(historyResponse) : Promise.resolve({}),
    )

    const { rerender } = render(<ChatPanel />)
    const frame = (f: Record<string, unknown>) => {
      last = f
      rerender(<ChatPanel />)
    }
    await screen.findByText('ask team')

    vi.useFakeTimers()
    try {
      fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'debate this' } })
      fireEvent.click(screen.getByTestId('chat-send-btn'))
      frame({ type: 'connection_lost' })
      frame({ type: 'connection_restored' })
      // Group reply (live: false) schedules a 3000ms rejoin timer on 'group-tab'.
      frame({ type: 'rejoin', tab_id: 'group-tab', data: { running: true, live: false, message_id: 'group-reply-1' } })

      // Another device deletes 'group-tab' while its rejoin timer is pending.
      historyResponse = {
        active_tab_id: 'other-tab',
        tabs: [
          { id: 'other-tab', name: 'Other', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'o1', role: 'user', content: 'other' }] },
        ],
        deleted_tab_ids: { 'group-tab': '2026-01-02T00:00:00.000Z' },
      }
      mockSend.mockClear()
      act(() => { useAppStore.setState({ chatOpen: false }) })
      await act(async () => { useAppStore.setState({ chatOpen: true }) })
      await act(async () => { await vi.advanceTimersByTimeAsync(3100) })

      const rejoinFrames = sent().filter((m) => m.type === 'rejoin')
      expect(rejoinFrames.length).toBeGreaterThanOrEqual(1)
      const rescheduled = rejoinFrames.at(-1)!
      expect(rescheduled.assistant_message_id).toBe('group-reply-1')
      expect(rescheduled.tab_id).not.toBe('group-tab')
      expect(rescheduled.tab_id).not.toBe('other-tab')
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels any streaming tabs over WebSocket when clearing history', async () => {
    const { ask } = start()
    fireEvent.click(screen.getByTestId('chat-header-switcher'))
    fireEvent.click(screen.getByTestId('clear-history-button'))
    await waitFor(() => expect(screen.getByTestId('confirm-modal-confirm')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('confirm-modal-confirm'))

    await waitFor(() =>
      expect(sent().some((m) => m.type === 'cancel' && m.tab_id === ask.tab_id && m.assistant_message_id === ask.assistant_message_id)).toBe(true),
    )
  })

  it('drops all cleared messages and keeps only the unsent draft in a fresh empty chat when another device clears history', async () => {
    let historyResponse: Record<string, unknown> = {
      active_tab_id: 'old-tab',
      tabs: [
        {
          id: 'old-tab',
          name: 'Old Chat',
          updatedAt: '2026-01-01T00:00:00.000Z',
          messages: [{ id: 'm1', role: 'user', content: 'Secret cleared message', timestamp: '2026-01-01T00:00:00.000Z' }],
        },
      ],
      deleted_tab_ids: {},
    }
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? Promise.resolve(historyResponse) : Promise.resolve({}),
    )

    render(<ChatPanel />)
    await screen.findByText('Secret cleared message')

    // User types an unsent draft in the old conversation before Mac clears all history.
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'my unsent draft' } })

    historyResponse = {
      active_tab_id: '',
      tabs: [],
      deleted_tab_ids: { 'old-tab': '2026-01-02T00:00:00.000Z' },
      cleared_at: '2026-01-02T00:00:00.000Z',
    }
    act(() => { useAppStore.setState({ chatOpen: false }) })
    await act(async () => { useAppStore.setState({ chatOpen: true }) })

    expect(screen.queryByText('Secret cleared message')).toBeNull()
    expect(screen.getByTestId('chat-input')).toHaveValue('my unsent draft')
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    expect(screen.queryByTestId('tab-old-tab')).toBeNull()
    expect(screen.queryByText('Old Chat')).toBeNull()
    fireEvent.click(screen.getByLabelText('Close chats'))

    // Sending the unsent draft uses a fresh tab ID with zero pre-clear messages.
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const outbound = sent().at(-1)!
    expect(outbound.tab_id).not.toBe('old-tab')
    expect(outbound.messages.map((m) => m.content)).toEqual(['my unsent draft'])
  })

  it('immediately notifies the server via rejoin with the fresh tab ID when rescuing a streaming tab', async () => {
    let historyResponse: Record<string, unknown> = {
      active_tab_id: 'stream-tab',
      tabs: [
        { id: 'stream-tab', name: 'Streaming', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 's1', role: 'user', content: 'start' }] },
        { id: 'other-tab', name: 'Other', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'o1', role: 'user', content: 'other' }] },
      ],
      deleted_tab_ids: {},
    }
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? Promise.resolve(historyResponse) : Promise.resolve({}),
    )

    const { rerender } = render(<ChatPanel />)
    const frame = (f: Record<string, unknown>) => {
      last = f
      rerender(<ChatPanel />)
    }
    await screen.findByText('start')

    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'keep working' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    const ask = sent().at(-1)!
    frame({ type: 'token', tab_id: 'stream-tab', data: 'Still streaming...' })

    // Another device deletes 'stream-tab' while still connected.
    historyResponse = {
      active_tab_id: 'other-tab',
      tabs: [
        { id: 'other-tab', name: 'Other', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'o1', role: 'user', content: 'other' }] },
      ],
      deleted_tab_ids: { 'stream-tab': '2026-01-02T00:00:00.000Z' },
    }
    mockSend.mockClear()
    act(() => { useAppStore.setState({ chatOpen: false }) })
    await act(async () => { useAppStore.setState({ chatOpen: true }) })

    const rejoinFrames = sent().filter((m) => m.type === 'rejoin')
    expect(rejoinFrames).toHaveLength(1)
    expect(rejoinFrames[0].assistant_message_id).toBe(ask.assistant_message_id)
    expect(rejoinFrames[0].tab_id).not.toBe('stream-tab')
    expect(rejoinFrames[0].tab_id).not.toBe('other-tab')
  })

  it('adopts a genuinely newer rename from another device instead of overwriting it on retry', async () => {
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history'
        ? Promise.resolve({
            active_tab_id: 't1',
            tabs: [{ id: 't1', name: 'Old', revision: 2, updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'hi' }] }],
            deleted_tab_ids: {},
          })
        : Promise.resolve({}),
    )

    render(<ChatPanel />)
    await screen.findByText('hi')

    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-01-05T00:00:00.000Z'))
    try {
      mockPut.mockClear()
      mockPut.mockResolvedValueOnce({
        ok: true,
        data: {
          active_tab_id: 't1',
          // Phone genuinely renamed the chat from 'Old' to 'PhoneName' and bumped revision to 3.
          tabs: [{ id: 't1', name: 'PhoneName', revision: 3, updatedAt: '2026-01-01T00:00:05.000Z', messages: [{ id: 'm1', role: 'user', content: 'hi' }] }],
          deleted_tab_ids: {},
        },
      })

      fireEvent.click(screen.getByTestId('session-switcher-trigger'))
      fireEvent.click(screen.getByTestId('chat-row-menu-t1'))
      fireEvent.click(screen.getByTestId('rename-session-t1'))
      fireEvent.change(screen.getByTestId('rename-input-t1'), { target: { value: 'MacName' } })
      fireEvent.keyDown(screen.getByTestId('rename-input-t1'), { key: 'Enter' })

      await act(async () => { await vi.advanceTimersByTimeAsync(550) })
      expect(mockPut).toHaveBeenCalledTimes(1)

      // Must NOT retry and overwrite PhoneName.
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      expect(mockPut).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('tab-t1')).toHaveTextContent('PhoneName')
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps local messages intact and shows an error when clearing history fails on the server', async () => {
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history'
        ? Promise.resolve({
            active_tab_id: 't1',
            tabs: [{ id: 't1', name: 'Keep Me', updatedAt: '2026-01-01T00:00:00.000Z', messages: [{ id: 'm1', role: 'user', content: 'Keep this message' }] }],
            deleted_tab_ids: {},
          })
        : Promise.resolve({}),
    )
    mockDelete.mockRejectedValueOnce(new Error('network down'))

    render(<ChatPanel />)
    await screen.findByText('Keep this message')

    fireEvent.click(screen.getByTestId('chat-header-switcher'))
    fireEvent.click(screen.getByTestId('clear-history-button'))
    await waitFor(() => expect(screen.getByTestId('confirm-modal-confirm')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('confirm-modal-confirm'))

    expect(await screen.findByTestId('clear-history-error')).toHaveTextContent(
      'Could not clear chat history. Check your connection and try again.',
    )
    expect(screen.getByText('Keep this message')).toBeInTheDocument()
  })

  it('drops legacy cached messages without a saved tabId when server history has cleared_at > 0 instead of resurrecting them', async () => {
    // Legacy bare-array cache format (no saved tabId).
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([
        { id: 'legacy-1', role: 'user', content: 'Old legacy secret', timestamp: '2026-01-01T00:00:00.000Z' },
      ]),
    )
    let arrive = (_: unknown) => {}
    const late = new Promise((resolve) => { arrive = resolve })
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? late : Promise.resolve({}),
    )

    render(<ChatPanel />)
    expect(screen.getAllByText('Old legacy secret').length).toBeGreaterThanOrEqual(1)

    vi.useFakeTimers()
    try {
      mockPut.mockClear()
      await act(async () => arrive({
        active_tab_id: '',
        tabs: [],
        deleted_tab_ids: { 'some-old-server-tab': '2026-01-02T00:00:00.000Z' },
        cleared_at: '2026-01-02T00:00:00.000Z',
      }))

      expect(screen.queryByText('Old legacy secret')).toBeNull()

      // Debounced save must never upload or resurrect the cleared legacy messages.
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      for (const [, body] of mockPut.mock.calls) {
        const payload = body as { tabs?: Array<{ messages?: Array<{ content?: string }> }> }
        const allContents = (payload.tabs ?? []).flatMap((t) => (t.messages ?? []).map((m) => m.content))
        expect(allContents).not.toContain('Old legacy secret')
      }
    } finally {
      vi.useRealTimers()
    }
  })

  it('strips pre-clear legacy cached messages while keeping a brand-new message sent before cleared server history loads', async () => {
    // Legacy bare-array cache format (no saved tabId).
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([
        { id: 'legacy-pre-clear-1', role: 'user', content: 'Old legacy secret', timestamp: '2026-01-01T00:00:00.000Z' },
      ]),
    )
    let arrive = (_: unknown) => {}
    const late = new Promise((resolve) => { arrive = resolve })
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? late : Promise.resolve({}),
    )

    render(<ChatPanel />)
    expect(screen.getAllByText('Old legacy secret').length).toBeGreaterThanOrEqual(1)

    // User sends a new message BEFORE server history resolves.
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Fresh question before history' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    expect(screen.getByText('Fresh question before history')).toBeInTheDocument()

    vi.useFakeTimers()
    try {
      mockPut.mockClear()
      await act(async () => arrive({
        active_tab_id: '',
        tabs: [],
        deleted_tab_ids: { 'some-old-server-tab': '2026-01-02T00:00:00.000Z' },
        cleared_at: '2026-01-02T00:00:00.000Z',
      }))

      // Pre-clear legacy message is stripped; only the brand-new message survives.
      expect(screen.queryByText('Old legacy secret')).toBeNull()
      expect(screen.getByText('Fresh question before history')).toBeInTheDocument()

      // Debounced save uploads only the new message and never resurrects the legacy message.
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      expect(mockPut).toHaveBeenCalled()
      for (const [, body] of mockPut.mock.calls) {
        const payload = body as { tabs?: Array<{ messages?: Array<{ content?: string }> }> }
        const allContents = (payload.tabs ?? []).flatMap((t) => (t.messages ?? []).map((m) => m.content))
        expect(allContents).not.toContain('Old legacy secret')
        expect(allContents).toContain('Fresh question before history')
      }
    } finally {
      vi.useRealTimers()
    }
  })

  it('omits unverified legacy bare-array cached messages from the initial WebSocket send before server history loads', () => {
    // Legacy bare-array cache format (no saved tabId).
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([
        { id: 'legacy-ws-1', role: 'user', content: 'Cleared legacy secret', timestamp: '2026-01-01T00:00:00.000Z' },
      ]),
    )
    // Keep /chat/history pending so history has not loaded when the user sends.
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? new Promise(() => {}) : Promise.resolve({}),
    )

    render(<ChatPanel />)
    expect(screen.getAllByText('Cleared legacy secret').length).toBeGreaterThanOrEqual(1)

    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Brand new prompt' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))

    expect(sent()).toHaveLength(1)
    const outgoingContents = sent()[0].messages.map((m) => m.content)
    expect(outgoingContents).toEqual(['Brand new prompt'])
    expect(outgoingContents).not.toContain('Cleared legacy secret')
  })

  it('omits unverified legacy cached messages even after closing and reopening before server history loads', () => {
    // Legacy bare-array cache format (no saved tabId).
    localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([
        { id: 'legacy-reopen-1', role: 'user', content: 'Cleared legacy secret', timestamp: '2026-01-01T00:00:00.000Z' },
      ]),
    )
    // Keep /chat/history pending across both mounts.
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? new Promise(() => {}) : Promise.resolve({}),
    )

    // First mount loads the legacy cache and re-saves it with a generated tabId.
    const first = render(<ChatPanel />)
    expect(screen.getAllByText('Cleared legacy secret').length).toBeGreaterThanOrEqual(1)
    const rewrittenCache = JSON.parse(localStorage.getItem('myos-chat-messages') || '{}') as {
      tabId?: string
      messages?: Array<{ content?: string }>
    }
    expect(rewrittenCache.tabId).toBeTruthy()
    expect(rewrittenCache.messages?.map((m) => m.content)).toContain('Cleared legacy secret')

    // Close and reopen BEFORE /chat/history resolves, then immediately send.
    first.unmount()
    mockSend.mockClear()
    render(<ChatPanel />)
    expect(screen.getAllByText('Cleared legacy secret').length).toBeGreaterThanOrEqual(1)

    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Fresh prompt after reopen' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))

    expect(sent()).toHaveLength(1)
    const outgoingContents = sent()[0].messages.map((m) => m.content)
    expect(outgoingContents).toEqual(['Fresh prompt after reopen'])
    expect(outgoingContents).not.toContain('Cleared legacy secret')
  })

  it('shows quiet reconnecting status in the chat header on connection_lost and clears it on connection_restored', () => {
    const { frame } = start()
    expect(screen.queryByTestId('chat-header-reconnecting')).toBeNull()

    frame({ type: 'connection_lost' })
    expect(screen.getByTestId('chat-header-reconnecting')).toHaveTextContent('Reconnecting...')

    frame({ type: 'connection_restored' })
    expect(screen.queryByTestId('chat-header-reconnecting')).toBeNull()
  })
})

describe('ChatPanel while a reply is running', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    last = null
    mockGet.mockResolvedValue({ tabs: [], active_tab_id: '' })
    mockPut.mockResolvedValue({})
    mockDelete.mockResolvedValue({})
    useAppStore.setState({ chatOpen: true, chatWidth: 380, isResizing: false, defaultChatModel: 'claude' })
  })

  it('keeps Stop and offers Send as soon as something is typed', () => {
    const { type } = start()
    expect(screen.getByTestId('chat-stop-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-send-btn')).toBeNull()
    type('one more thing')
    expect(screen.getByTestId('chat-stop-btn')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send next' })).toBeEnabled()
  })

  it('sends the waiting message with its picture when the reply finishes', async () => {
    const { frame, type } = start()
    const file = new File(['x'], 'shot.png', { type: 'image/png' })
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!
    await act(async () => {
      fireEvent.change(picker, { target: { files: [file] } })
    })
    await screen.findByAltText('Pasted')
    type('look at this')
    fireEvent.click(screen.getByRole('button', { name: 'Send next' }))
    expect(sent()).toHaveLength(1)
    expect(screen.getByTestId('chat-queued-messages')).toHaveTextContent('look at this')
    expect(screen.queryByAltText('Pasted')).toBeNull()

    frame({ type: 'done' })
    await waitFor(() => expect(sent()).toHaveLength(2))
    const next = sent()[1].messages.at(-1)!
    expect(next.content).toBe('look at this')
    expect(next.image).toMatch(/^data:image\/png/)
    expect(screen.queryByTestId('chat-queued-messages')).toBeNull()
  })

  it('still sends a waiting message after Stop', async () => {
    const { type } = start()
    type('do this instead')
    fireEvent.click(screen.getByRole('button', { name: 'Send next' }))
    fireEvent.click(screen.getByTestId('chat-stop-btn'))
    await waitFor(() => expect(sent().some((m) => m.messages?.at(-1)?.content === 'do this instead')).toBe(true))
  })

  it('rejoining a live multi-model broadcast hydrates all live columns and routes follow-up tokens', () => {
    useAppStore.setState({ sideBySideEnabled: true })
    const { frame, ask } = start('compare three')
    const baseId = ask.assistant_message_id

    frame({
      type: 'rejoin',
      tab_id: ask.tab_id,
      reply_id: baseId,
      data: {
        running: true,
        live: true,
        message_id: baseId,
        bubbles: [
          { id: baseId, model: 'claude', content: 'Claude partial ' },
          { id: `${baseId}-2`, model: 'gemini', content: 'Gemini partial ' },
          { id: `${baseId}-3`, model: 'codex', content: '' },
        ],
      },
    })

    expect(screen.getByTestId('broadcast-pair')).toBeInTheDocument()
    expect(screen.getByTestId(`bubble-${baseId}`)).toHaveTextContent('Claude partial')
    expect(screen.getByTestId(`bubble-${baseId}-2`)).toHaveTextContent('Gemini partial')
    expect(screen.getByTestId(`bubble-${baseId}-3`)).toBeInTheDocument()

    // Subsequent tokens continue streaming into each column cleanly.
    frame({ type: 'token', tab_id: ask.tab_id, model: 'claude', data: 'done.' })
    frame({ type: 'token', tab_id: ask.tab_id, model: 'codex', data: 'Codex joined.' })
    frame({ type: 'done', tab_id: ask.tab_id })

    expect(screen.getByTestId(`bubble-${baseId}`)).toHaveTextContent('Claude partial done.')
    expect(screen.getByTestId(`bubble-${baseId}-2`)).toHaveTextContent('Gemini partial')
    expect(screen.getByTestId(`bubble-${baseId}-3`)).toHaveTextContent('Codex joined.')
  })
})
