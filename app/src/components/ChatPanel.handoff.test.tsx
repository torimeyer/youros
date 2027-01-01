/**
 * Tests for clear "All" mode copy and verifying the retired manual mid-chat
 * "Hand off" menu is no longer rendered in ChatPanel while direct model pill
 * switching remains smooth.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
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

describe('ChatPanel All mode clarity and model pill switching', () => {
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

  it('does not render the retired manual Hand off menu while model pill switching works smoothly', async () => {
    renderPanel({
      codexState: 'ready',
      messages: [
        { id: 'u1', role: 'user', content: 'Review my launch checklist' },
        { id: 'a1', role: 'assistant', model: 'claude', content: 'Here are the 3 launch risks I found.' },
      ],
    })

    await screen.findByTestId('chat-pill-codex')

    expect(screen.queryByTestId('chat-handoff-trigger')).toBeNull()
    expect(screen.queryByTestId('chat-handoff-menu')).toBeNull()
    expect(screen.getByTestId('chat-model-picker-trigger')).toBeInTheDocument()

    // Direct model pill switching updates the active model cleanly without a manual handoff popover.
    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    expect(useAppStore.getState().defaultChatModel).toBe('gemini')
    expect(useAppStore.getState().sideBySideEnabled).toBe(false)
    expect(screen.queryByTestId('chat-handoff-trigger')).toBeNull()

    fireEvent.click(screen.getByTestId('chat-pill-codex'))
    expect(useAppStore.getState().defaultChatModel).toBe('codex')
    expect(screen.queryByTestId('chat-handoff-trigger')).toBeNull()
  })
})
