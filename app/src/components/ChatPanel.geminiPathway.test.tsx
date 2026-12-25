/**
 * Tests for the in-chat Gemini pathway switcher in ChatPanel.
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

function renderPanel(settingsPayload: Record<string, unknown> = {}) {
  vi.mocked(api.get).mockImplementation((path: string) => {
    if (path === '/chat/models') return Promise.resolve(MODELS_RESPONSE)
    if (path.includes('history')) {
      return Promise.resolve({
        tabs: [{ id: 'tab-1', name: 'Chat', messages: [] }],
        active_tab_id: 'tab-1',
      })
    }
    if (path === '/settings') return Promise.resolve(settingsPayload)
    return Promise.resolve({})
  })
  return render(<ChatPanel />)
}

describe('ChatPanel Gemini pathway switcher', () => {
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

  it('is hidden when Claude or All mode is active, and shows all 4 pathway pills when Gemini is active', async () => {
    renderPanel()
    await screen.findByTestId('chat-pill-gemini')

    // Hidden on Claude
    expect(screen.queryByTestId('gemini-pathway-switcher')).toBeNull()

    // Hidden on All mode
    fireEvent.click(screen.getByTestId('chat-pill-all'))
    expect(screen.queryByTestId('gemini-pathway-switcher')).toBeNull()

    // Shown on Gemini with all 4 pills
    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    const switcher = screen.getByTestId('gemini-pathway-switcher')
    expect(switcher).toBeInTheDocument()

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
    const cliBtn = screen.getByTestId('gemini-pathway-gemini_cli')
    const autoBtn = screen.getByTestId('gemini-pathway-auto')

    fireEvent.click(cliBtn)

    expect(cliBtn).toHaveAttribute('aria-pressed', 'true')
    expect(cliBtn.className).toContain('bg-emerald-500/20')
    expect(autoBtn).toHaveAttribute('aria-pressed', 'false')
    expect(localStorage.getItem('youros_gemini_pathway')).toBe('gemini_cli')
    expect(api.patch).toHaveBeenCalledWith('/settings', { gemini_pathway: 'gemini_cli' })
  })

  it('includes gemini_pathway in the WebSocket payload when sending a message with Gemini CLI active', async () => {
    renderPanel()
    await screen.findByTestId('chat-pill-gemini')

    fireEvent.click(screen.getByTestId('chat-pill-gemini'))
    fireEvent.click(screen.getByTestId('gemini-pathway-gemini_cli'))

    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: 'Summarize my roadmap' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(() => expect(mockSend).toHaveBeenCalled())
    const sendCall = mockSend.mock.calls.find((c) => c[0]?.messages)
    expect(sendCall).toBeTruthy()

    const payload = sendCall![0] as { model: string; gemini_pathway?: string }
    expect(payload.model).toBe('@gemini')
    expect(payload.gemini_pathway).toBe('gemini_cli')
  })

  it('restores persisted youros_gemini_pathway from localStorage across remounts', async () => {
    localStorage.setItem('youros_gemini_pathway', 'antigravity')
    useAppStore.setState({ defaultChatModel: 'gemini', sideBySideEnabled: false })

    const { unmount } = renderPanel()
    await screen.findByTestId('gemini-pathway-switcher')

    expect(screen.getByTestId('gemini-pathway-antigravity')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('gemini-pathway-auto')).toHaveAttribute('aria-pressed', 'false')

    // Switch to api_key, unmount, and remount to confirm persistence
    fireEvent.click(screen.getByTestId('gemini-pathway-api_key'))
    expect(localStorage.getItem('youros_gemini_pathway')).toBe('api_key')
    unmount()

    renderPanel()
    await screen.findByTestId('gemini-pathway-switcher')

    expect(screen.getByTestId('gemini-pathway-api_key')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('gemini-pathway-antigravity')).toHaveAttribute('aria-pressed', 'false')
  })

  it('shows a clear API charges warning tooltip on API key and uses zero em-dashes', async () => {
    useAppStore.setState({ defaultChatModel: 'gemini', sideBySideEnabled: false })
    renderPanel()
    await screen.findByTestId('gemini-pathway-switcher')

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
})
