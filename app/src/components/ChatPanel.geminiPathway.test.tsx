/**
 * Tests for the compact ChatModelPicker Gemini pathway controls, WS model_id/pathway
 * forwarding, and SwitchNotice Start fresh behavior inside ChatPanel.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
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
  randomUUID: () => `gemini-pathway-uuid-${++uuidCounter}`,
})

const MODELS_RESPONSE = {
  models: [
    { key: 'claude', label: 'Claude', company: 'Anthropic', state: 'ready' },
    { key: 'gemini', label: 'Gemini', company: 'Google', state: 'ready' },
    { key: 'codex', label: 'Codex', company: 'OpenAI', state: 'ready' },
  ],
}

function renderPanel(
  settingsPayload: Record<string, unknown> = {},
  messages: Array<Record<string, unknown>> = [],
) {
  vi.mocked(api.get).mockImplementation((path: string) => {
    if (path === '/chat/models') return Promise.resolve(MODELS_RESPONSE)
    if (path.includes('history')) {
      return Promise.resolve({
        tabs: [{ id: 'tab-1', name: 'Chat', messages }],
        active_tab_id: 'tab-1',
      })
    }
    if (path === '/settings') return Promise.resolve(settingsPayload)
    return Promise.resolve({})
  })
  return render(<ChatPanel />)
}

describe('ChatPanel compact model & Gemini pathway picker', () => {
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

  it('hides the picker in All mode, shows Claude options on Claude, and shows all 4 Gemini pathway buttons inside the popover on Gemini', async () => {
    renderPanel()
    await screen.findByTestId('chat-pill-gemini')

    // On Claude: compact trigger visible, Gemini pathways not shown
    fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
    expect(screen.queryByTestId('gemini-pathway-auto')).toBeNull()
    expect(screen.getByTestId('claude-pathway-auto')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })

    // Hidden on All mode
    fireEvent.click(screen.getByTestId('chat-pill-all'))
    expect(screen.queryByTestId('chat-model-picker-trigger')).toBeNull()
    expect(screen.queryByTestId('gemini-pathway-auto')).toBeNull()

    // Shown on Gemini with all 4 pathway buttons inside the popover
    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    const trigger = screen.getByTestId('chat-model-picker-trigger')
    expect(trigger).toBeInTheDocument()
    fireEvent.click(trigger)

    expect(screen.getByTestId('gemini-pathway-auto')).toHaveTextContent('Auto')
    expect(screen.getByTestId('gemini-pathway-antigravity')).toHaveTextContent('Google plan')
    expect(screen.getByTestId('gemini-pathway-gemini_cli')).toHaveTextContent('Gemini CLI')
    expect(screen.getByTestId('gemini-pathway-api_key')).toHaveTextContent('API key')

    // Defaults to Auto
    expect(screen.getByTestId('gemini-pathway-auto')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('gemini-pathway-gemini_cli')).toHaveAttribute('aria-pressed', 'false')
  })

  it('updates active styling, aria-pressed, localStorage, and PATCH /settings when clicking Gemini CLI', async () => {
    renderPanel()
    await screen.findByTestId('chat-pill-gemini')

    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
    const cliBtn = screen.getByTestId('gemini-pathway-gemini_cli')
    const autoBtn = screen.getByTestId('gemini-pathway-auto')

    fireEvent.click(cliBtn)

    expect(cliBtn).toHaveAttribute('aria-pressed', 'true')
    expect(cliBtn.className).toContain('bg-emerald-500/20')
    expect(autoBtn).toHaveAttribute('aria-pressed', 'false')
    expect(localStorage.getItem('youros_gemini_pathway')).toBe('gemini_cli')
    expect(api.patch).toHaveBeenCalledWith('/settings', { gemini_pathway: 'gemini_cli' })
  })

  it('includes model_id, claude_pathway, and gemini_pathway in the WebSocket payload when sending a message', async () => {
    renderPanel()
    await screen.findByTestId('chat-pill-gemini')

    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
    fireEvent.click(screen.getByTestId('chat-model-option-gemini-3.5-flash'))
    fireEvent.click(screen.getByTestId('gemini-pathway-gemini_cli'))

    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: 'Summarize my roadmap' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(() => expect(mockSend).toHaveBeenCalled())
    const sendCall = mockSend.mock.calls.find((c) => c[0]?.messages)
    expect(sendCall).toBeTruthy()

    const payload = sendCall![0] as {
      model: string
      model_id?: string
      claude_pathway?: string
      gemini_pathway?: string
    }
    expect(payload.model).toBe('@gemini')
    expect(payload.model_id).toBe('gemini-3.5-flash')
    expect(payload.gemini_pathway).toBe('gemini_cli')
    expect(payload.claude_pathway).toBe('auto')
  })

  it('restores persisted youros_gemini_pathway from localStorage across remounts', async () => {
    localStorage.setItem('youros_gemini_pathway', 'antigravity')
    useAppStore.setState({ defaultChatModel: 'gemini', sideBySideEnabled: false })

    const { unmount } = renderPanel()
    const trigger1 = await screen.findByTestId('chat-model-picker-trigger')
    fireEvent.click(trigger1)

    expect(screen.getByTestId('gemini-pathway-antigravity')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('gemini-pathway-auto')).toHaveAttribute('aria-pressed', 'false')

    // Switch to api_key, unmount, and remount to confirm persistence
    fireEvent.click(screen.getByTestId('gemini-pathway-api_key'))
    expect(localStorage.getItem('youros_gemini_pathway')).toBe('api_key')
    unmount()

    renderPanel()
    const trigger2 = await screen.findByTestId('chat-model-picker-trigger')
    fireEvent.click(trigger2)

    expect(screen.getByTestId('gemini-pathway-api_key')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('gemini-pathway-antigravity')).toHaveAttribute('aria-pressed', 'false')
  })

  it('shows a clear API charges warning tooltip on API key and uses zero em-dashes', async () => {
    useAppStore.setState({ defaultChatModel: 'gemini', sideBySideEnabled: false })
    renderPanel()
    const trigger = await screen.findByTestId('chat-model-picker-trigger')
    fireEvent.click(trigger)

    const apiKeyBtn = screen.getByTestId('gemini-pathway-api_key')
    const apiKeyTitle = apiKeyBtn.getAttribute('title') ?? ''
    expect(apiKeyTitle.toLowerCase()).toContain('api charges')

    const testIds = [
      'gemini-pathway-auto',
      'gemini-pathway-antigravity',
      'gemini-pathway-gemini_cli',
      'gemini-pathway-api_key',
    ]
    for (const id of testIds) {
      const btn = screen.getByTestId(id)
      const title = btn.getAttribute('title') ?? ''
      expect(title.length).toBeGreaterThan(0)
      expect(title).not.toContain('\u2014')
      expect(btn.textContent ?? '').not.toContain('\u2014')
    }
  })

  it('clicking Start fresh in SwitchNotice opens a fresh empty tab on the selected provider with zero earlier messages sent', async () => {
    renderPanel({}, [
      { id: 'u1', role: 'user', content: 'Secret project draft' },
      { id: 'a1', role: 'assistant', model: 'claude', content: 'Got it, keeping it private.' },
    ])
    await screen.findByText('Secret project draft')

    // Switch to Gemini: SwitchNotice appears with Start fresh
    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    const notice = await screen.findByTestId('switch-notice')
    expect(notice).toHaveTextContent(
      'Gemini will include earlier messages from this chat so it has the full context.',
    )

    fireEvent.click(screen.getByTestId('switch-notice-start-fresh'))

    // New empty tab is active on Gemini, and SwitchNotice disappears
    expect(useAppStore.getState().defaultChatModel).toBe('gemini')
    expect(screen.queryByTestId('switch-notice')).toBeNull()
    expect(screen.queryByText('Secret project draft')).toBeNull()

    // Sending a message now sends ONLY the brand-new message, zero earlier messages
    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: 'Fresh question for Gemini' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(() => expect(mockSend).toHaveBeenCalled())
    const sendCall = mockSend.mock.calls.find((c) => c[0]?.messages)
    const payload = sendCall![0] as {
      model: string
      messages: Array<{ role: string; content: string }>
    }
    expect(payload.model).toBe('@gemini')
    expect(payload.messages).toHaveLength(1)
    expect(payload.messages[0].content).toBe('Fresh question for Gemini')
  })
})
