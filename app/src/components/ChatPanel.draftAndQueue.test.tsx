/**
 * Focused regressions for:
 * 1. Unsent draft pictures (and text/files) surviving chat switches and page navigation.
 * 2. Stop button placement in the working sidebar row and composer.
 * 3. Editing a queued message pulling it out of the queue without ever auto-sending.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'

const { mockGet, mockPut, mockPost, mockDelete, mockSend } = vi.hoisted(() => ({
  mockGet: vi.fn(),
  mockPut: vi.fn(),
  mockPost: vi.fn(),
  mockDelete: vi.fn(),
  mockSend: vi.fn(),
}))

vi.mock('../lib/api', () => ({
  api: {
    get: mockGet,
    post: mockPost,
    put: mockPut,
    patch: vi.fn().mockResolvedValue({}),
    delete: mockDelete,
  },
}))
vi.mock('./MemoryPill', () => ({ default: () => null }))
Element.prototype.scrollIntoView = vi.fn()

let lastWsMessage: Record<string, unknown> | null = null
vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: vi.fn(),
    disconnect: vi.fn(),
    send: mockSend,
    isConnected: true,
    get lastMessage() {
      return lastWsMessage
    },
  }),
}))

type Msg = { id: string; role: string; content: string; [key: string]: unknown }
type Tab = { id: string; name: string; messages: Msg[]; [key: string]: unknown }
type Sent = {
  type?: string
  tab_id: string
  assistant_message_id: string
  messages: (Msg & { images?: string[] })[]
}

const sentFrames = () => mockSend.mock.calls.map(([m]) => m as Sent)
const sentQuestions = () => sentFrames().filter((m) => !m.type)

const userMsg = (id: string, content: string): Msg => ({ id, role: 'user', content })
const replyMsg = (id: string, content: string): Msg => ({ id, role: 'assistant', content, model: 'claude' })

let savedHistory: { active_tab_id: string; tabs: Tab[] }

const twoChats = () => ({
  active_tab_id: 'one',
  tabs: [
    { id: 'one', name: 'Finish the Gemini and Claude plan', messages: [userMsg('q1', 'Question one'), replyMsg('a1', 'Answer one')] },
    { id: 'two', name: 'Chat two', messages: [userMsg('q2', 'Question two'), replyMsg('a2', 'Answer two')] },
  ],
})

async function attachImage(name = 'draft.png', bytes = 'png-bytes') {
  const picker = document.querySelector<HTMLInputElement>('input[type="file"][accept="image/*"]')
  expect(picker).not.toBeNull()
  await act(async () => {
    fireEvent.change(picker!, {
      target: { files: [new File([bytes], name, { type: 'image/png' })] },
    })
  })
  await screen.findByTestId('pending-images-preview')
}

function ask(text: string) {
  fireEvent.change(screen.getByTestId('chat-input'), { target: { value: text } })
  fireEvent.click(screen.getByTestId('chat-send-btn'))
}

function openChatInPanel(id: string) {
  fireEvent.click(screen.getByTestId('session-switcher-trigger'))
  fireEvent.click(screen.getByTestId(`tab-${id}`))
}

async function mountPanel(fullPage = false) {
  const view = render(<ChatPanel fullPage={fullPage} />)
  await screen.findByText('Answer one')
  const pushFrame = (frame: Record<string, unknown>) => {
    lastWsMessage = frame
    view.rerender(<ChatPanel fullPage={fullPage} />)
  }
  return { ...view, pushFrame }
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  lastWsMessage = null
  savedHistory = twoChats()
  mockGet.mockImplementation((path: string) => {
    if (path === '/chat/history') return Promise.resolve(structuredClone(savedHistory))
    return Promise.resolve({})
  })
  mockPut.mockResolvedValue({})
  mockPost.mockResolvedValue({})
  mockDelete.mockResolvedValue({})
  useAppStore.setState({
    chatOpen: true,
    chatWidth: 380,
    isResizing: false,
    defaultChatModel: 'claude',
    sideBySideEnabled: false,
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('Unsent draft pictures survive chat switches and page navigation', () => {
  it('keeps unsent draft pictures and text after navigating away from Chat and returning (unmount and remount)', async () => {
    const firstMount = await mountPanel(true)

    await attachImage('screenshot.png', 'screenshot-data')
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Unsent message with photo' } })

    // Simulate leaving /chat for /plans or /tasks (component unmounts).
    firstMount.unmount()

    // Return to /chat (fresh ChatPanel mount + server history hydration).
    await mountPanel(true)

    expect(await screen.findByTestId('pending-images-preview')).toBeInTheDocument()
    expect(screen.getByTestId('chat-input')).toHaveValue('Unsent message with photo')
  })

  it('keeps unsent draft pictures on Chat one when switching to Chat two, leaving Chat, returning, and switching back', async () => {
    const firstMount = await mountPanel(false)

    await attachImage('tab-one.png', 'tab-one-bytes')
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Draft for chat one' } })

    // Switch to Chat two before navigating away.
    openChatInPanel('two')
    expect(screen.queryByTestId('pending-images-preview')).toBeNull()
    expect(screen.getByTestId('chat-input')).toHaveValue('')

    // Leave Chat and come back.
    firstMount.unmount()
    await mountPanel(false)

    // Chat one was saved active_tab_id on server; its picture and text are back.
    expect(await screen.findByTestId('pending-images-preview')).toBeInTheDocument()
    expect(screen.getByTestId('chat-input')).toHaveValue('Draft for chat one')

    // Switch to Chat two and back to Chat one again to confirm persistence holds.
    openChatInPanel('two')
    expect(screen.queryByTestId('pending-images-preview')).toBeNull()
    openChatInPanel('one')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
    expect(screen.getByTestId('chat-input')).toHaveValue('Draft for chat one')
  })

  it('keeps unsent draft pictures when starting a new chat and returning to the original chat', async () => {
    await mountPanel(false)

    await attachImage('before-new-chat.png', 'before-new-chat')
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Keep this with photo' } })

    // Start a brand-new conversation.
    fireEvent.click(screen.getByTestId('new-tab-button'))

    expect(screen.queryByTestId('pending-images-preview')).toBeNull()
    expect(screen.getByTestId('chat-input')).toHaveValue('')

    // Switch back to Chat one: both text and picture must still be there.
    openChatInPanel('one')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
    expect(screen.getByTestId('chat-input')).toHaveValue('Keep this with photo')
  })

  it('does not resurrect a draft picture after the user removes it and navigates away', async () => {
    const firstMount = await mountPanel(true)

    await attachImage('remove-me.png', 'remove-me-bytes')
    fireEvent.click(screen.getByRole('button', { name: 'Remove image' }))
    expect(screen.queryByTestId('pending-images-preview')).toBeNull()

    firstMount.unmount()
    await mountPanel(true)
    expect(screen.queryByTestId('pending-images-preview')).toBeNull()
  })

  it('keeps unsent draft pictures when hiding fullPage chat for another route and returning', async () => {
    const view = await mountPanel(true)

    await attachImage('route-switch.png', 'route-bytes')
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Still drafting' } })

    // Simulate navigating from /chat to /plans in Layout (fullPage -> false, chatOpen -> false).
    await act(async () => {
      useAppStore.setState({ chatOpen: false })
      view.rerender(<ChatPanel fullPage={false} />)
    })
    expect(screen.queryByTestId('chat-input')).toBeNull()

    // Navigate back to /chat (fullPage -> true), which also triggers syncHistoryFromServer.
    await act(async () => {
      view.rerender(<ChatPanel fullPage={true} />)
    })

    expect(await screen.findByTestId('pending-images-preview')).toBeInTheDocument()
    expect(screen.getByTestId('chat-input')).toHaveValue('Still drafting')
  })

  it('restores remaining chat draft pictures when closing another active tab', async () => {
    await mountPanel(false)

    await attachImage('chat-one-pic.png', 'chat-one-pic')
    openChatInPanel('two')
    expect(screen.queryByTestId('pending-images-preview')).toBeNull()

    // Close Chat two so ChatPanel falls back to Chat one.
    fireEvent.click(screen.getByTestId('session-switcher-trigger'))
    const tabTwoRow = screen.getByTestId('tab-two')
    fireEvent.click(within(tabTwoRow).getByTestId('chat-row-menu-two'))
    fireEvent.click(screen.getByTestId('close-tab-two'))
    fireEvent.click(screen.getByTestId('confirm-delete-session-two'))

    await waitFor(() => {
      expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
    })
  })

  it('clears persisted draft pictures once the message is sent so remounting does not resurrect them', async () => {
    const firstMount = await mountPanel(true)

    await attachImage('sent-once.png', 'sent-once-bytes')
    ask('Send this photo')

    expect(screen.queryByTestId('pending-images-preview')).toBeNull()
    expect(screen.getByTestId('chat-input')).toHaveValue('')

    firstMount.unmount()
    await mountPanel(true)

    expect(screen.queryByTestId('pending-images-preview')).toBeNull()
    expect(screen.getByTestId('chat-input')).toHaveValue('')
  })
})

describe('Stop button placement', () => {
  it('centers and nudges the sidebar working Stop button slightly right without a desktop ghost menu gap', async () => {
    // Ensure desktop viewport so ChatList sidebar renders.
    const originalWidth = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true })
    try {
      await mountPanel(true)
      ask('Working turn')

      const stopBtn = await screen.findByTestId('stop-session-one')
      const wrapper = stopBtn.parentElement!
      expect(wrapper.className).toContain('-mr-1')
      expect(wrapper.className).toContain('self-center')
      expect(wrapper.className).not.toContain('gap-1')

      const menuBtn = screen.getByTestId('chat-row-menu-one')
      expect(menuBtn.className).toContain('md:ml-0')
    } finally {
      Object.defineProperty(window, 'innerWidth', { value: originalWidth, configurable: true })
    }
  })

  it('keeps the composer Stop button at least 44px on coarse/mobile layout while streaming', async () => {
    const originalWidth = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
    try {
      await mountPanel(true)
      ask('Mobile working turn')

      const stopBtn = await screen.findByTestId('chat-stop-btn')
      expect(stopBtn.className).toContain('pointer-coarse:h-11')
      expect(stopBtn.parentElement?.className).toContain('max-lg:[&_button]:h-11')
      expect(stopBtn.parentElement?.className).toContain('max-lg:[&_button]:w-11')
    } finally {
      Object.defineProperty(window, 'innerWidth', { value: originalWidth, configurable: true })
    }
  })
})

describe('Editing a queued message pulls it out of the queue and never auto-sends', () => {
  it('removes the queued message on Edit, restores text and images to composer, and never auto-sends when the running turn finishes', async () => {
    const { pushFrame } = await mountPanel(false)

    // Start an in-flight turn.
    ask('First turn')
    const first = sentQuestions()[0]
    pushFrame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Working on it...' })

    // Queue a follow-up message that includes a picture.
    await attachImage('queued-shot.png', 'queued-shot-bytes')
    ask('Queued follow up')

    expect(screen.getByTestId('chat-queued-messages')).toBeInTheDocument()
    expect(screen.getByText('Queued (1):')).toBeInTheDocument()
    expect(sentQuestions()).toHaveLength(1)

    // Click Edit (pencil) on the queued message.
    fireEvent.click(screen.getByRole('button', { name: 'Edit queued message' }))

    // Immediately out of the queue, back in the composer, and zero sends fired.
    expect(screen.queryByTestId('chat-queued-messages')).toBeNull()
    expect(screen.getByTestId('chat-input')).toHaveValue('Queued follow up')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
    expect(sentQuestions()).toHaveLength(1)

    // Now the running turn finishes while the user is still editing in the composer.
    pushFrame({ type: 'done', tab_id: 'one', reply_id: first.assistant_message_id })

    // Wait a tick to prove no auto-drain happens.
    await waitFor(() => {
      expect(screen.queryByTestId('chat-stop-btn')).toBeNull()
    })
    expect(sentQuestions()).toHaveLength(1)
    expect(screen.getByTestId('chat-input')).toHaveValue('Queued follow up')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()

    // Only when the user explicitly edits and presses Send does it send.
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Edited follow up' } })
    fireEvent.click(screen.getByTestId('chat-send-btn'))

    expect(sentQuestions()).toHaveLength(2)
    expect(sentQuestions()[1].messages.at(-1)?.content).toBe('Edited follow up')
    expect(sentQuestions()[1].messages.at(-1)?.images).toHaveLength(1)
  })

  it('keeps an edited queued message in the composer draft if the user switches chats or navigates away before sending', async () => {
    const firstMount = await mountPanel(false)

    ask('First turn')
    const first = sentQuestions()[0]
    firstMount.pushFrame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Working...' })

    await attachImage('edit-persist.png', 'edit-persist-bytes')
    ask('Pull me out to edit')

    fireEvent.click(screen.getByRole('button', { name: 'Edit queued message' }))
    expect(screen.queryByTestId('chat-queued-messages')).toBeNull()

    // Switch to Chat two and back without typing anything else in the composer.
    openChatInPanel('two')
    expect(screen.getByTestId('chat-input')).toHaveValue('')
    expect(screen.queryByTestId('pending-images-preview')).toBeNull()

    openChatInPanel('one')
    expect(screen.getByTestId('chat-input')).toHaveValue('Pull me out to edit')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()

    // Also survives leaving Chat and returning.
    firstMount.unmount()
    await mountPanel(false)
    expect(screen.getByTestId('chat-input')).toHaveValue('Pull me out to edit')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
  })

  it('does not prepend blank lines when pulling an image-only queued message into a composer that already has text', async () => {
    const { pushFrame } = await mountPanel(false)

    ask('First turn')
    const first = sentQuestions()[0]
    pushFrame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Working...' })

    // Queue an image-only message.
    await attachImage('only-pic.png', 'only-pic-bytes')
    fireEvent.click(screen.getByTestId('chat-send-btn'))
    expect(screen.getByText('Queued (1):')).toBeInTheDocument()

    // Start typing something new in the composer, then click Edit on the image-only queued item.
    fireEvent.change(screen.getByTestId('chat-input'), { target: { value: 'Caption for photo' } })
    fireEvent.click(screen.getByRole('button', { name: 'Edit queued message' }))

    expect(screen.queryByTestId('chat-queued-messages')).toBeNull()
    expect(screen.getByTestId('chat-input')).toHaveValue('Caption for photo')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()
  })

  it('only auto-sends remaining queued messages when one queued message is pulled out to edit', async () => {
    const { pushFrame } = await mountPanel(false)

    ask('First turn')
    const first = sentQuestions()[0]
    pushFrame({ type: 'token', tab_id: 'one', reply_id: first.assistant_message_id, data: 'Working...' })

    ask('Second waiting')
    ask('Third waiting')
    expect(screen.getByText('Queued (2):')).toBeInTheDocument()

    // Pull 'Second waiting' out to edit; 'Third waiting' stays queued.
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit queued message' })[0])
    expect(screen.getByText('Queued (1):')).toBeInTheDocument()
    expect(screen.getByTestId('chat-input')).toHaveValue('Second waiting')

    // First turn completes: only 'Third waiting' auto-sends, while 'Second waiting' stays in the composer.
    pushFrame({ type: 'done', tab_id: 'one', reply_id: first.assistant_message_id })

    await waitFor(() => {
      expect(sentQuestions()).toHaveLength(2)
    })
    expect(sentQuestions()[1].messages.at(-1)?.content).toBe('Third waiting')
    expect(screen.getByTestId('chat-input')).toHaveValue('Second waiting')
    expect(screen.queryByTestId('chat-queued-messages')).toBeNull()
  })
})

describe('Chat history saving and error recovery', () => {
  it('strips raw base64 msg.images before PUT /chat/history while keeping lightweight non-data URLs', async () => {
    const bigBase64A = `data:image/png;base64,${'A'.repeat(20000)}`
    const bigBase64B = `data:image/jpeg;base64,${'B'.repeat(20000)}`
    savedHistory = {
      active_tab_id: 'one',
      tabs: [
        {
          id: 'one',
          name: 'Chat with photos',
          messages: [
            {
              id: 'q1',
              role: 'user',
              content: 'Photo mixed',
              images: [bigBase64A, 'https://example.com/lightweight.png'],
            },
            {
              id: 'q2',
              role: 'user',
              content: 'Photo base64 only',
              images: [bigBase64B],
            },
            replyMsg('a1', 'Answer one'),
          ],
        },
      ],
    }

    await mountPanel(false)
    ask('Trigger history save')

    await waitFor(
      () => {
        const putCalls = mockPut.mock.calls.filter(([path]) => path === '/chat/history')
        expect(putCalls.length).toBeGreaterThan(0)
      },
      { timeout: 3000 },
    )

    const lastPutBody = mockPut.mock.calls
      .filter(([path]) => path === '/chat/history')
      .at(-1)?.[1] as { tabs: Tab[] }

    const serialized = JSON.stringify(lastPutBody)
    expect(serialized).not.toContain('data:image/')

    const savedMsgs = lastPutBody.tabs.find((t) => t.id === 'one')?.messages ?? []
    expect(savedMsgs.find((m) => m.id === 'q1')?.images).toEqual(['https://example.com/lightweight.png'])
    expect(savedMsgs.find((m) => m.id === 'q2')?.images).toBeUndefined()
  })

  it('clears the save warning banner once a later PUT /chat/history succeeds with saved tabs', async () => {
    let putAttempt = 0
    mockPut.mockImplementation((path: string, body: { tabs: Tab[]; active_tab_id: string }) => {
      if (path !== '/chat/history') return Promise.resolve({})
      putAttempt += 1
      if (putAttempt === 1) {
        return Promise.reject(new Error('413 Payload Too Large'))
      }
      return Promise.resolve({
        ok: true,
        data: {
          tabs: body.tabs.map((t) => ({ ...t, revision: (Number(t.revision ?? 0) || 0) + 1 })),
          active_tab_id: body.active_tab_id,
        },
      })
    })

    await mountPanel(false)

    // First save fails -> warning banner appears.
    ask('First message triggers failing save')
    expect(await screen.findByTestId('chat-history-save-error', {}, { timeout: 3000 })).toBeInTheDocument()

    // Second save succeeds with `{ data: { tabs: [...] } }` -> warning banner clears immediately.
    fireEvent.click(screen.getByTestId('new-tab-button'))

    await waitFor(
      () => {
        expect(putAttempt).toBeGreaterThanOrEqual(2)
        expect(screen.queryByTestId('chat-history-save-error')).toBeNull()
      },
      { timeout: 3000 },
    )
  })

  it('debounces sessionStorage draft mirroring while typing with attached pictures so base64 data is not re-serialized on every keystroke', async () => {
    const view = await mountPanel(false)
    await attachImage('large-draft.png', 'x'.repeat(2048))

    const ssSetSpy = vi.spyOn(Object.getPrototypeOf(window.sessionStorage), 'setItem')
    ssSetSpy.mockClear()

    const input = screen.getByTestId('chat-input')
    for (const partial of ['H', 'He', 'Hel', 'Hell', 'Hello', 'Hello world']) {
      fireEvent.change(input, { target: { value: partial } })
    }

    const draftWritesDuringTyping = ssSetSpy.mock.calls.filter(([k]) =>
      String(k).startsWith('myos-chat-drafts:'),
    )
    expect(draftWritesDuringTyping).toHaveLength(0)

    // In-memory draft is still instant when switching tabs immediately.
    openChatInPanel('two')
    expect(screen.getByTestId('chat-input')).toHaveValue('')
    openChatInPanel('one')
    expect(screen.getByTestId('chat-input')).toHaveValue('Hello world')
    expect(screen.getByTestId('pending-images-preview')).toBeInTheDocument()

    // Unmounting flushes the latest draft to sessionStorage once.
    view.unmount()
    const draftWritesAfterUnmount = ssSetSpy.mock.calls.filter(([k]) =>
      String(k).startsWith('myos-chat-drafts:'),
    )
    expect(draftWritesAfterUnmount.length).toBeGreaterThanOrEqual(1)
    expect(String(draftWritesAfterUnmount.at(-1)?.[1] ?? '')).toContain('Hello world')
  })
})
