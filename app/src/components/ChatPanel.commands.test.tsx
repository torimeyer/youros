/**
 * Slash commands act on the chat that is open, and messages removed by /clear
 * or Retry stay removed here and on every other device.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'
import * as serverOrigin from '../lib/serverOrigin'

const { mockGet, mockPut, mockPost, mockSend } = vi.hoisted(() => ({
  mockGet: vi.fn(),
  mockPut: vi.fn(),
  mockPost: vi.fn(),
  mockSend: vi.fn(),
}))

vi.mock('../lib/api', () => ({
  api: {
    get: mockGet,
    post: mockPost,
    put: mockPut,
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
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

type Msg = { id: string; role: string; content: string; [key: string]: unknown }
type Tab = { id: string; name: string; messages: Msg[]; deleted_message_ids?: Record<string, string>; [key: string]: unknown }
type Sent = { type?: string; tab_id: string; assistant_message_id: string; messages: (Msg & { images?: string[] })[]; replyToId?: string }

const sent = () => mockSend.mock.calls.map(([m]) => m as Sent)
const questions = () => sent().filter((m) => !m.type)
const user = (id: string, content: string, more = {}): Msg => ({ id, role: 'user', content, ...more })
const reply = (id: string, content: string, more = {}): Msg => ({ id, role: 'assistant', content, model: 'claude', ...more })

let saved: { active_tab_id: string; tabs: Tab[] }
const twoChats = () => ({
  active_tab_id: 'one',
  tabs: [
    { id: 'one', name: 'Chat one', messages: [user('q1', 'Question one'), reply('a1', 'Answer one')] },
    { id: 'two', name: 'Chat two', messages: [user('q2', 'Question two'), reply('a2', 'Answer two')] },
  ],
})

const lastSavedTab = (id: string) => {
  const body = mockPut.mock.calls.filter(([path]) => path === '/chat/history').at(-1)?.[1] as { tabs: Tab[] } | undefined
  return body?.tabs.find((t) => t.id === id)
}

function run(command: string) {
  const input = screen.getByTestId('chat-input')
  fireEvent.change(input, { target: { value: command } })
  fireEvent.keyDown(input, { key: 'Enter' })
}

function ask(text: string) {
  fireEvent.change(screen.getByTestId('chat-input'), { target: { value: text } })
  fireEvent.click(screen.getByTestId('chat-send-btn'))
}

function openChat(id: string) {
  fireEvent.click(screen.getByTestId('session-switcher-trigger'))
  fireEvent.click(screen.getByTestId(`tab-${id}`))
}

async function start() {
  const view = render(<ChatPanel />)
  await screen.findByText('Answer one')
  const frame = (f: Record<string, unknown>) => {
    last = f
    view.rerender(<ChatPanel />)
  }
  return { ...view, frame }
}

/** Closing and opening the panel fetches the saved chats again. */
async function syncAgain() {
  const before = mockGet.mock.calls.filter(([path]) => path === '/chat/history').length
  await act(async () => { useAppStore.setState({ chatOpen: false }) })
  await act(async () => { useAppStore.setState({ chatOpen: true }) })
  expect(mockGet.mock.calls.filter(([path]) => path === '/chat/history').length).toBeGreaterThan(before)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  last = null
  saved = twoChats()
  mockGet.mockImplementation((path: string) => Promise.resolve(path === '/chat/history' ? structuredClone(saved) : {}))
  mockPut.mockResolvedValue({})
  mockPost.mockResolvedValue({})
  useAppStore.setState({ chatOpen: true, chatWidth: 380, isResizing: false, defaultChatModel: 'claude' })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('slash commands act on the open chat', () => {
  it('/plan and /help answer in the chat that is open', async () => {
    await start()
    openChat('two')
    run('/plan')
    expect(screen.getByText(/Plan mode on/)).toBeInTheDocument()
    run('/help')
    expect(screen.getByText('Slash commands')).toBeInTheDocument()

    openChat('one')
    expect(screen.queryByText(/Plan mode on/)).toBeNull()
    expect(screen.queryByText('Slash commands')).toBeNull()
  })

  it('/clear empties the open chat and leaves the others alone', async () => {
    await start()
    openChat('two')
    run('/clear')
    expect(screen.queryByText('Question two')).toBeNull()
    expect(screen.queryByText('Answer two')).toBeNull()
    openChat('one')
    expect(screen.getByText('Answer one')).toBeInTheDocument()
  })

  it('a command result that arrives after switching lands in the chat that asked', async () => {
    let finish = (_: unknown) => {}
    mockPost.mockImplementation((path: string) =>
      path === '/skills/run' ? new Promise((resolve) => { finish = resolve }) : Promise.resolve({}))
    await start()
    openChat('two')
    run('/review')
    expect(mockPost).toHaveBeenCalledWith('/skills/run', { skill_id: 'review', args: {} })
    openChat('one')
    await act(async () => finish({ output: 'The review is ready.' }))
    expect(screen.queryByText('The review is ready.')).toBeNull()
    openChat('two')
    expect(screen.getByText('The review is ready.')).toBeInTheDocument()
  })
})

describe('cleared messages stay gone', () => {
  it('saves which messages were cleared, and an older saved copy does not bring them back', async () => {
    await start()
    run('/clear')
    await waitFor(() => expect(lastSavedTab('one')?.messages).toEqual([]), { timeout: 2000 })
    expect(Object.keys(lastSavedTab('one')!.deleted_message_ids ?? {}).sort()).toEqual(['a1', 'q1'])
    for (const at of Object.values(lastSavedTab('one')!.deleted_message_ids!)) {
      expect(Number.isNaN(Date.parse(at))).toBe(false)
    }
    expect(Object.keys(lastSavedTab('two')!.deleted_message_ids ?? {})).toEqual([])

    // The save has not reached the computer yet, and another device added something new.
    saved.tabs[0].messages.push(reply('a9', 'Written on the phone'))
    await syncAgain()
    expect(await screen.findByText('Written on the phone')).toBeInTheDocument()
    expect(screen.queryByText('Question one')).toBeNull()
    expect(screen.queryByText('Answer one')).toBeNull()
  })

  it('also clears the second saved copy of a reply that older versions left behind', async () => {
    saved.tabs[0].messages.push(reply('srv-old', 'Answer one', { server_saved: true }))
    await start()
    expect(screen.getAllByText('Answer one')).toHaveLength(1)
    run('/clear')
    await syncAgain()
    expect(screen.queryByText('Answer one')).toBeNull()
  })

  it('stays cleared when the saved chats arrive after /clear', async () => {
    localStorage.setItem('myos-chat-messages', JSON.stringify({ origin: 'local', tabId: 'one', messages: saved.tabs[0].messages }))
    let arrive = (_: unknown) => {}
    mockGet.mockImplementation((path: string) =>
      path === '/chat/history' ? new Promise((resolve) => { arrive = resolve }) : Promise.resolve({}))
    render(<ChatPanel />)
    expect(screen.getByText('Answer one')).toBeInTheDocument()
    run('/clear')
    await act(async () => arrive(structuredClone(saved)))
    expect(screen.queryByText('Question one')).toBeNull()
    expect(screen.queryByText('Answer one')).toBeNull()
  })

  it('stops a reply that is still being written, so it cannot refill the chat', async () => {
    const { frame } = await start()
    ask('Long one please')
    const { tab_id, assistant_message_id } = questions().at(-1)!
    frame({ type: 'token', tab_id, reply_id: assistant_message_id, data: 'Part 1. ' })
    run('/clear')
    expect(sent().at(-1)).toEqual({ type: 'cancel', tab_id, assistant_message_id })
    frame({ type: 'token', tab_id, reply_id: assistant_message_id, data: 'Part 2.' })
    expect(screen.queryByText(/Part 2/)).toBeNull()
    expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
  })

  it('drops messages another device cleared, on the next sync or save', async () => {
    await start()
    saved.tabs[0] = { ...saved.tabs[0], messages: [], deleted_message_ids: { q1: '2026-12-31T10:00:00Z', a1: '2026-12-31T10:00:00Z' } }
    await syncAgain()
    expect(screen.queryByText('Answer one')).toBeNull()

    openChat('two')
    expect(screen.getByText('Answer two')).toBeInTheDocument()
    saved.tabs[1] = { ...saved.tabs[1], messages: [], deleted_message_ids: { q2: '2026-12-31T10:00:00Z', a2: '2026-12-31T10:00:00Z' } }
    mockPut.mockImplementation(() => Promise.resolve({ ok: true, data: structuredClone(saved) }))
    run('/plan')
    await waitFor(() => expect(screen.queryByText('Answer two')).toBeNull(), { timeout: 2000 })
    expect(screen.getByText(/Plan mode/)).toBeInTheDocument()
  })
})

describe('Retry replaces the failed try', () => {
  const failLast = (frame: (f: Record<string, unknown>) => void) => {
    const { tab_id, assistant_message_id } = questions().at(-1)!
    frame({ type: 'error', tab_id, reply_id: assistant_message_id, data: 'Connection dropped. Please try again.' })
  }

  it('asks once, and the failed try does not come back', async () => {
    const { frame } = await start()
    ask('Did it work?')
    failLast(frame)
    const first = questions().at(-1)!
    const firstQuestionId = first.messages.at(-1)!.id

    fireEvent.click(screen.getByTestId('retry-last-turn'))
    const second = questions().at(-1)!
    expect(second).not.toBe(first)
    expect(second.messages.map((m) => m.content)).toEqual(['Question one', 'Answer one', 'Did it work?'])
    expect(screen.getAllByText('Did it work?')).toHaveLength(1)
    expect(screen.queryByText(/Connection dropped/)).toBeNull()

    await waitFor(() => {
      expect(Object.keys(lastSavedTab('one')?.deleted_message_ids ?? {}).sort())
        .toEqual([first.assistant_message_id, firstQuestionId].sort())
    }, { timeout: 2000 })
    frame({ type: 'token', tab_id: 'one', reply_id: second.assistant_message_id, data: 'It did.' })
    frame({ type: 'done', tab_id: 'one', reply_id: second.assistant_message_id })
    saved.tabs[0].messages.push(user(firstQuestionId, 'Did it work?'), reply(first.assistant_message_id, 'A late first answer', { server_saved: true }))
    await syncAgain()
    expect(screen.getByText('It did.')).toBeInTheDocument()
    expect(screen.getAllByText('Did it work?')).toHaveLength(1)
    expect(screen.queryByText('A late first answer')).toBeNull()
  })

  it.each(['What is this?', ''])('sends the original pictures again (text: "%s"), not the ones waiting in the box', async (text) => {
    const { frame } = await start()
    const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!
    const pick = async (name: string) => {
      await act(async () => {
        fireEvent.change(picker, { target: { files: [new File([name], `${name}.png`, { type: 'image/png' })] } })
      })
      await screen.findByTestId('pending-images-preview')
    }
    await pick('original')
    ask(text)
    const firstImages = questions().at(-1)!.messages.at(-1)!.images
    expect(firstImages).toHaveLength(1)
    failLast(frame)

    await pick('for-later')
    fireEvent.click(screen.getByTestId('retry-last-turn'))
    expect(questions()).toHaveLength(2)
    expect(questions().at(-1)!.messages.at(-1)!.images).toEqual(firstImages)
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
  })

  it('keeps answering the message the question was a reply to', async () => {
    saved.tabs[0].messages.push(
      user('q3', 'About that', { replyTo: 'a1', thread_id: 'a1' }),
      reply('a3', 'Connection dropped.', { isError: true, thread_id: 'a1' }),
    )
    render(<ChatPanel />)
    fireEvent.click(await screen.findByTestId('retry-last-turn'))
    expect(questions().at(-1)).toMatchObject({ replyToId: 'a1', thread_id: 'a1' })
  })

  it('sends a failed GIF again', async () => {
    saved.tabs[0].messages.push(
      user('q3', '', { gifUrl: 'https://example.com/cat.gif' }),
      reply('a3', 'Connection dropped.', { isError: true }),
    )
    render(<ChatPanel />)
    fireEvent.click(await screen.findByTestId('retry-last-turn'))
    expect(questions().at(-1)!.messages.map((m) => m.content)).toEqual(['Question one', 'Answer one', '[gif:https://example.com/cat.gif]'])
    expect(screen.queryByText('Connection dropped.')).toBeNull()
  })
})

it('edits, reorders and prioritises a waiting turn only after stop is confirmed', async () => {
  const { frame } = await start()
  ask('First')
  const first = questions().at(-1)!
  frame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Partial reply' })
  ask('Second')
  ask('Third')
  fireEvent.click(screen.getAllByRole('button', { name: 'Edit queued message' })[0])
  // Editing pulls the waiting message back into the main box, like Antigravity.
  expect(screen.getByTestId('chat-input')).toHaveValue('Second')
  expect(screen.queryByLabelText('Queued text')).toBeNull()
  expect(screen.queryByText('Save edit')).toBeNull()
  ask('Edited')
  fireEvent.click(screen.getByLabelText('Move up'))
  fireEvent.click(screen.getAllByText('Send now')[0])
  expect(sent().at(-1)?.type).toBe('cancel')
  expect(questions()).toHaveLength(1)
  frame({ type: 'done', tab_id: 'one', reply_id: first.assistant_message_id, cancelled: true })
  expect(questions()).toHaveLength(2)
  expect(questions()[1].messages.at(-1)?.content).toBe('Edited')
  expect(screen.getByText('Partial reply')).toBeVisible()
  fireEvent.click(screen.getByLabelText('Remove queued message'))
  expect(screen.queryByTestId('chat-queued-messages')).toBeNull()
})

it('shows missing usage, preserves partial text and holds the queue on a provider limit', async () => {
  mockGet.mockImplementation((path: string) => Promise.resolve(path === '/chat/history' ? structuredClone(saved)
    : path === '/usage/model-limits' ? { claude: { quota_windows: [
      { window_key: 'seven_day', used_percent: 57, status: 'ok' },
    ] } } : {}))
  const { frame } = await start()
  expect(await screen.findByText('5h -- · 7d 57%')).toBeInTheDocument()
  ask('First')
  const reply_id = questions().at(-1)!.assistant_message_id
  frame({ type: 'token', tab_id: 'one', reply_id, data: 'Partial reply' })
  ask('Second')
  frame({ type: 'error', category: 'usage_limit', tab_id: 'one', reply_id, data: "You've hit your 5-hour limit" })
  expect(screen.getByText(/Partial reply/)).toBeVisible()
  expect(screen.getByText('Choose another model')).toBeVisible()
  expect(questions()).toHaveLength(1)
  expect(screen.getByTestId('chat-queued-messages')).toHaveTextContent('Second')
})

it('ignores duplicate Send now clicks while waiting for stop confirmation', async () => {
  const { frame } = await start()
  ask('First')
  const first = questions().at(-1)!
  frame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Working...' })
  ask('Second')
  const sendNowBtn = screen.getByText('Send now')
  fireEvent.click(sendNowBtn)
  fireEvent.click(sendNowBtn)
  const cancels = sent().filter((m) => m.type === 'cancel')
  expect(cancels).toHaveLength(1)
  expect(questions()).toHaveLength(1)
  frame({ type: 'done', tab_id: 'one', reply_id: first.assistant_message_id, cancelled: true })
  expect(questions()).toHaveLength(2)
  expect(questions()[1].messages.at(-1)?.content).toBe('Second')
})

it('clears the Send now waiting flag when stop ends with an error so the queue is never stuck', async () => {
  const { frame } = await start()
  ask('First')
  const first = questions().at(-1)!
  frame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Working...' })
  ask('Second')
  fireEvent.click(screen.getByText('Send now'))
  expect(sent().filter((m) => m.type === 'cancel')).toHaveLength(1)
  expect(questions()).toHaveLength(1)
  frame({ type: 'error', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Cancel failed' })
  expect(questions()).toHaveLength(2)
  expect(questions()[1].messages.at(-1)?.content).toBe('Second')
})

it('pauses the queue on quota_exceeded and never silently sends queued messages on Choose another model', async () => {
  useAppStore.setState({ defaultChatModel: 'claude' })
  const { frame } = await start()
  ask('First')
  const reply_id = questions().at(-1)!.assistant_message_id
  frame({ type: 'token', tab_id: 'one', reply_id, data: 'Partial answer' })
  ask('Private follow-up')
  frame({
    type: 'error',
    category: 'quota_exceeded',
    tab_id: 'one',
    reply_id,
    data: 'Quota exceeded right now. Try again later or switch model.',
  })
  expect(screen.getByText(/Partial answer/)).toBeVisible()
  expect(screen.getByTestId('usage-limit-notice')).toBeVisible()
  expect(screen.getByTestId('chat-queued-messages')).toHaveTextContent('Private follow-up')
  expect(questions()).toHaveLength(1)

  fireEvent.click(screen.getByText('Choose another model'))
  expect(useAppStore.getState().defaultChatModel).toBe('claude')
  expect(questions()).toHaveLength(1)
  expect(screen.getByTestId('chat-queued-messages')).toHaveTextContent('Private follow-up')
  expect(screen.getByTestId('chat-model-picker-popover')).toBeVisible()

  // Explicitly choosing another provider still keeps the queue paused until Resume queue is clicked
  fireEvent.click(screen.getByTestId('chat-pill-gemini'))
  expect(useAppStore.getState().defaultChatModel).toBe('gemini')
  expect(questions()).toHaveLength(1)

  // Explicit resume sends the queued message to the chosen provider
  fireEvent.click(screen.getByTestId('resume-queued-messages'))
  expect(questions()).toHaveLength(2)
  expect(questions()[1].messages.at(-1)?.content).toBe('Private follow-up')
})

it('shows both reset times without em-dashes when both 5h and 7d limits are hit', async () => {
  const nowSec = Math.floor(Date.now() / 1000)
  mockGet.mockImplementation((path: string) => Promise.resolve(path === '/chat/history' ? structuredClone(saved)
    : path === '/usage/model-limits' ? { claude: { quota_windows: [
      { window_key: 'five_hour', status: 'cooldown_rejected', used_percent: null, resets_at_epoch: nowSec + 1800 },
      { window_key: 'seven_day', status: 'cooldown_rejected', used_percent: null, resets_at_epoch: nowSec + 172800 },
    ] } } : {}))
  await start()
  const pill = await screen.findByTestId('chat-usage-pill-claude')
  expect(pill.textContent).toContain('Limit hit')
  expect(pill.textContent).toContain('5h ')
  expect(pill.textContent).toContain('7d ')
  expect(pill.textContent).not.toContain('\u2014')
})

it('keeps assistant text outside the last roadmap step', async () => {
  saved.tabs[0].messages.push(reply('r', '- [/] 1. Verify (~2m)Here is my answer.'))
  render(<ChatPanel />)
  expect((await screen.findByText('Here is my answer.')).closest('li')).toBeNull()
})

it('rolls back streaming state and optimistic placeholder when send() throws', async () => {
  await start()
  mockSend.mockImplementationOnce(() => {
    throw new Error('Socket write failed')
  })

  ask('Will this fail?')

  expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
  expect(screen.getByTestId('chat-send-btn')).toBeInTheDocument()
  expect(screen.getByTestId('chat-input')).toHaveValue('Will this fail?')

  // Subsequent send works cleanly once the socket recovers
  ask('Second try')
  expect(questions()).toHaveLength(2)
  expect(questions().at(-1)?.messages.at(-1)?.content).toBe('Second try')
})

it('does not copy a queued message back into the composer when cancelling AI consent', async () => {
  vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
  localStorage.setItem('youros_ai_consent_anthropic', '1')
  useAppStore.setState({ defaultChatModel: 'claude', sideBySideEnabled: false })

  const { frame } = await start()
  ask('First turn')
  const first = questions().at(-1)!
  frame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Working...' })

  // Enqueue a follow-up while Claude is streaming (Anthropic already consented)
  ask('Queued follow-up')
  expect(screen.getByTestId('chat-queued-messages')).toHaveTextContent('Queued follow-up')
  expect(screen.getByTestId('chat-input')).toHaveValue('')

  // Switch provider to Gemini and clear Anthropic consent before the first turn finishes:
  // the queued message must stay bound to Claude (not silently redirected to Gemini),
  // prompt for Anthropic consent, and cancelling must keep it in the queue without duplicating it into the composer.
  fireEvent.click(screen.getByTestId('chat-pill-gemini'))
  localStorage.removeItem('youros_ai_consent_anthropic')
  frame({ type: 'done', tab_id: 'one', reply_id: first.assistant_message_id })

  expect(screen.getByTestId('ai-provider-consent-prompt')).toHaveTextContent('Anthropic')
  fireEvent.click(screen.getByTestId('ai-consent-cancel'))
  expect(screen.queryByTestId('ai-provider-consent-prompt')).toBeNull()
  expect(screen.getByTestId('chat-queued-messages')).toHaveTextContent('Queued follow-up')
  expect(screen.getByTestId('chat-input')).toHaveValue('')
})

it('disables provider switching while AI consent is open and sends only to the consented provider snapshot', async () => {
  vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
  useAppStore.setState({ defaultChatModel: 'claude', sideBySideEnabled: false })

  await start()
  ask('Hello Anthropic')

  const prompt = screen.getByTestId('ai-provider-consent-prompt')
  expect(prompt).toHaveTextContent('Anthropic')
  expect(screen.getByTestId('chat-pill-claude')).toBeDisabled()
  expect(screen.getByTestId('chat-pill-gemini')).toBeDisabled()
  expect(screen.getByTestId('chat-pill-all')).toBeDisabled()

  // Even if the store provider changes externally before Continue, the consented snapshot is enforced
  act(() => {
    useAppStore.setState({ defaultChatModel: 'gemini', sideBySideEnabled: true })
  })
  fireEvent.click(screen.getByTestId('ai-consent-continue'))

  expect(screen.queryByTestId('ai-provider-consent-prompt')).toBeNull()
  expect(localStorage.getItem('youros_ai_consent_anthropic')).toBe('1')
  expect(localStorage.getItem('youros_ai_consent_google')).toBeNull()
  expect(questions()).toHaveLength(1)
  expect(questions()[0]).toMatchObject({ model: '@claude', side_by_side: false })
})

it('keeps unsent pictures in each chat draft when switching chats', async () => {
  await start()
  const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')!
  await act(async () => {
    fireEvent.change(picker, { target: { files: [new File(['a'], 'draft.png', { type: 'image/png' })] } })
  })
  await screen.findByTestId('pending-images-preview')
  fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'look at this' } })

  openChat('two')
  expect(screen.queryByTestId('pending-images-preview')).toBeNull()
  expect(screen.getByTestId('chat-input')).toHaveValue('')

  openChat('one')
  expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
  expect(screen.getByTestId('chat-input')).toHaveValue('look at this')
})
