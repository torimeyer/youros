/**
 * Tests for clear "All" mode copy and one-click cross-model handoff buttons
 * in ChatPanel (all 6 directions across Claude, Gemini, and Codex).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('./MemoryPill', () => ({ default: () => null }))

const mockConnect = vi.fn()
const mockSend = vi.fn()
let mockLastMessage: Record<string, unknown> | null = null

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connect: mockConnect,
    send: mockSend,
    get lastMessage() {
      return mockLastMessage
    },
    isConnected: true,
  }),
}))

Element.prototype.scrollIntoView = vi.fn()

let uuidCounter = 0
vi.stubGlobal('crypto', {
  randomUUID: () => `handoff-uuid-${++uuidCounter}`,
})

const buildModelsResponse = (codexState: string = 'ready') => ({
  models: [
    { key: 'claude', label: 'Claude', company: 'Anthropic', state: 'ready' },
    { key: 'gemini', label: 'Gemini', company: 'Google', state: 'ready' },
    { key: 'codex', label: 'Codex', company: 'OpenAI', state: codexState },
  ],
})

function renderPanel(options: { codexState?: string; messages?: object[] } = {}) {
  const { codexState = 'ready', messages = [] } = options
  vi.mocked(api.get).mockImplementation((path: string) =>
    Promise.resolve(
      path === '/chat/models'
        ? buildModelsResponse(codexState)
        : path.includes('history')
          ? { tabs: [{ id: 'tab-1', name: 'Chat', messages }], active_tab_id: 'tab-1' }
          : {},
    ),
  )
  return render(<ChatPanel />)
}

describe('ChatPanel All mode clarity and cross-model handoff', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    uuidCounter = 0
    mockLastMessage = null
    localStorage.clear()
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 480,
      isResizing: false,
      defaultChatModel: 'claude',
      sideBySideEnabled: false,
    })
  })

  it('shows inline All mode hint and updates input placeholder when All is clicked', async () => {
    renderPanel({ codexState: 'ready' })

    // Wait for 3-model list to hydrate
    await screen.findByTestId('chat-pill-codex')

    expect(screen.queryByTestId('chat-all-mode-hint')).toBeNull()
    const input = screen.getByTestId('chat-input')
    expect(input).toHaveAttribute('placeholder', 'Type / for commands, or just start chatting.')

    const allBtn = screen.getByTestId('chat-pill-all')
    expect(allBtn).toHaveTextContent('All')
    fireEvent.click(allBtn)

    const hint = screen.getByTestId('chat-all-mode-hint')
    expect(hint).toHaveTextContent('Asking Claude, Gemini, Codex side by side')
    expect(input).toHaveAttribute('placeholder', 'Ask Claude, Gemini, Codex side by side...')

    // Switching back to a single model hides the hint and restores placeholder
    fireEvent.click(screen.getByTestId('chat-pill-claude'))
    expect(screen.queryByTestId('chat-all-mode-hint')).toBeNull()
    expect(input).toHaveAttribute('placeholder', 'Type / for commands, or just start chatting.')
  })

  it('omits unready models from the All mode hint and placeholder', async () => {
    renderPanel({ codexState: 'needs_sign_in' })
    await screen.findByText('Connect Codex')

    fireEvent.click(screen.getByTestId('chat-pill-all'))

    expect(screen.getByTestId('chat-all-mode-hint')).toHaveTextContent('Asking Claude, Gemini side by side')
    expect(screen.getByTestId('chat-input')).toHaveAttribute('placeholder', 'Ask Claude, Gemini side by side...')
  })

  it('hides the handoff trigger when there are no completed non-error assistant messages', async () => {
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Hello' },
        { id: 'e1', role: 'assistant', model: 'claude', content: 'Connection failed.', isError: true },
      ],
    })
    await screen.findByTestId('chat-pill-codex')
    expect(screen.queryByTestId('chat-handoff-trigger')).toBeNull()
    expect(screen.queryByTestId('chat-handoff-bar')).toBeNull()
  })

  it('after a Claude reply, opens compact Hand off popover inside the composer toolbar with Gemini and Codex (not Claude) and closes on Escape or outside click', async () => {
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Review my launch checklist' },
        { id: 'a1', role: 'assistant', model: 'claude', content: 'Here are the 3 launch risks I found.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')
    const trigger = await screen.findByTestId('chat-handoff-trigger')
    expect(screen.queryByTestId('chat-handoff-bar')).toBeNull()
    const toolbar = screen.getByTestId('chat-composer-toolbar')
    expect(within(toolbar).getByTestId('chat-handoff-trigger')).toBeInTheDocument()
    expect(within(toolbar).getByTestId('chat-model-picker-trigger')).toBeInTheDocument()
    expect(trigger).toHaveAttribute('title', 'Send a summary of this chat to another AI')
    expect(screen.queryByTestId('chat-handoff-menu')).toBeNull()

    fireEvent.click(trigger)
    const menu = screen.getByTestId('chat-handoff-menu')
    expect(menu).toBeInTheDocument()
    expect(screen.getByTestId('chat-handoff-gemini')).toHaveTextContent('Hand off to Gemini')
    expect(screen.getByTestId('chat-handoff-codex')).toHaveTextContent('Hand off to Codex')
    expect(screen.queryByTestId('chat-handoff-claude')).toBeNull()
    expect(screen.getByTestId('chat-handoff-gemini')).toHaveAttribute(
      'title',
      'Switch to Gemini and send a summary of the conversation so far',
    )
    expect(trigger.textContent ?? '').not.toContain('\u2014')
    expect(menu.textContent ?? '').not.toContain('\u2014')

    // Closes on Escape
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('chat-handoff-menu')).toBeNull()

    // Re-open and close on outside click
    fireEvent.click(trigger)
    expect(screen.getByTestId('chat-handoff-menu')).toBeInTheDocument()
    fireEvent.mouseDown(screen.getByTestId('chat-input'))
    expect(screen.queryByTestId('chat-handoff-menu')).toBeNull()
  })

  it('after a Gemini reply, offers Hand off to Claude and Hand off to Codex (not Gemini)', async () => {
    useAppStore.setState({ defaultChatModel: 'gemini', sideBySideEnabled: false })
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Draft onboarding copy' },
        { id: 'a1', role: 'assistant', model: 'gemini', content: 'Here is a short welcome draft.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')
    const trigger = await screen.findByTestId('chat-handoff-trigger')
    fireEvent.click(trigger)
    expect(await screen.findByTestId('chat-handoff-claude')).toHaveTextContent('Hand off to Claude')
    expect(screen.getByTestId('chat-handoff-codex')).toHaveTextContent('Hand off to Codex')
    expect(screen.queryByTestId('chat-handoff-gemini')).toBeNull()
  })

  it('after a Codex reply, offers Hand off to Claude and Hand off to Gemini (not Codex)', async () => {
    useAppStore.setState({ defaultChatModel: 'codex', sideBySideEnabled: false })
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Check edge cases in parser' },
        { id: 'a1', role: 'assistant', model: 'codex', content: 'Empty input throws a TypeError.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')
    const trigger = await screen.findByTestId('chat-handoff-trigger')
    fireEvent.click(trigger)
    expect(await screen.findByTestId('chat-handoff-claude')).toHaveTextContent('Hand off to Claude')
    expect(screen.getByTestId('chat-handoff-gemini')).toHaveTextContent('Hand off to Gemini')
    expect(screen.queryByTestId('chat-handoff-codex')).toBeNull()
  })

  it('never lists the currently selected defaultChatModel as a handoff target even when another provider replied last', async () => {
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Review my launch checklist' },
        { id: 'a1', role: 'assistant', model: 'claude', content: 'Here are the 3 launch risks I found.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')

    // User switches to Codex before sending: Hand off menu must offer Claude and Gemini, never Codex
    fireEvent.click(screen.getByTestId('chat-pill-codex'))
    fireEvent.click(screen.getByTestId('chat-handoff-trigger'))
    expect(screen.queryByTestId('chat-handoff-codex')).toBeNull()
    expect(screen.getByTestId('chat-handoff-claude')).toHaveTextContent('Hand off to Claude')
    expect(screen.getByTestId('chat-handoff-gemini')).toHaveTextContent('Hand off to Gemini')

    // Switching to Gemini closes the menu and excludes Gemini on re-open
    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    expect(screen.queryByTestId('chat-handoff-menu')).toBeNull()
    fireEvent.click(screen.getByTestId('chat-handoff-trigger'))
    expect(screen.queryByTestId('chat-handoff-gemini')).toBeNull()
    expect(screen.getByTestId('chat-handoff-claude')).toHaveTextContent('Hand off to Claude')
    expect(screen.getByTestId('chat-handoff-codex')).toHaveTextContent('Hand off to Codex')
  })

  it('skips models that are not ready from the handoff menu', async () => {
    renderPanel({
      codexState: 'needs_sign_in',
      messages: [
        { id: 'u1', role: 'user', content: 'Plan the release' },
        { id: 'a1', role: 'assistant', model: 'claude', content: 'Start with smoke tests.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')
    const trigger = await screen.findByTestId('chat-handoff-trigger')
    fireEvent.click(trigger)
    expect(await screen.findByTestId('chat-handoff-gemini')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-handoff-codex')).toBeNull()
    expect(screen.queryByTestId('chat-handoff-claude')).toBeNull()
  })

  it('clicking Hand off to Gemini switches model to gemini and sends a summary to WS with gemini', async () => {
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Audit our onboarding flow for dropoffs' },
        { id: 'a1', role: 'assistant', model: 'claude', content: 'Step 2 asks for API keys too early.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')
    const trigger = await screen.findByTestId('chat-handoff-trigger')
    fireEvent.click(trigger)
    const geminiHandoffBtn = await screen.findByTestId('chat-handoff-gemini')
    fireEvent.click(geminiHandoffBtn)

    expect(useAppStore.getState().defaultChatModel).toBe('gemini')
    expect(useAppStore.getState().sideBySideEnabled).toBe(false)

    // Handoff trigger and menu hide while the new turn is streaming
    expect(screen.queryByTestId('chat-handoff-trigger')).toBeNull()
    expect(screen.queryByTestId('chat-handoff-menu')).toBeNull()

    await waitFor(() => expect(mockSend).toHaveBeenCalled())
    const sendCall = mockSend.mock.calls.find((c) => c[0]?.messages)
    expect(sendCall).toBeTruthy()

    const payload = sendCall![0] as {
      model: string
      side_by_side: boolean
      messages: Array<{ role: string; content: string }>
    }
    expect(payload.model.replace(/^@/, '')).toBe('gemini')
    expect(payload.side_by_side).toBe(false)

    const lastSent = payload.messages[payload.messages.length - 1]
    expect(lastSent.role).toBe('user')
    expect(lastSent.content).toContain('Claude')
    expect(lastSent.content).toContain('Gemini')
    expect(lastSent.content).toContain('Audit our onboarding flow for dropoffs')
    expect(lastSent.content).toContain('Step 2 asks for API keys too early.')
  })

  it('clicking Hand off to Codex while All mode is active exits All mode and targets codex only', async () => {
    useAppStore.setState({ sideBySideEnabled: true, defaultChatModel: 'claude' })
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Compare caching strategies' },
        { id: 'a1', role: 'assistant', model: 'gemini', content: 'LRU cache with 5 minute TTL fits well.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')
    const trigger = await screen.findByTestId('chat-handoff-trigger')
    fireEvent.click(trigger)
    const codexHandoffBtn = await screen.findByTestId('chat-handoff-codex')
    fireEvent.click(codexHandoffBtn)

    expect(useAppStore.getState().defaultChatModel).toBe('codex')
    expect(useAppStore.getState().sideBySideEnabled).toBe(false)

    await waitFor(() => expect(mockSend).toHaveBeenCalled())
    const sendCall = mockSend.mock.calls.find((c) => c[0]?.messages)
    expect(sendCall).toBeTruthy()
    const payload = sendCall![0] as { model: string; side_by_side: boolean }
    expect(payload.model.replace(/^@/, '')).toBe('codex')
    expect(payload.side_by_side).toBe(false)
  })
})
