/** Chat buttons and group replies with three models. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import { useAppStore } from '../stores/app'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(), post: vi.fn().mockResolvedValue({}), put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}), delete: vi.fn().mockResolvedValue({}),
  },
}))
vi.mock('./MemoryPill', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: () => ({ connect: vi.fn(), send: vi.fn(), lastMessage: null, isConnected: true }),
}))
Element.prototype.scrollIntoView = vi.fn()

const models = (codex: string) => ({
  models: [
    { key: 'claude', label: 'Claude', company: 'Anthropic', state: 'ready' },
    { key: 'gemini', label: 'Gemini', company: 'Google', state: 'ready' },
    { key: 'codex', label: 'Codex', company: 'OpenAI', state: codex },
  ],
})
const says = (id: string, model: string) => ({ id, role: 'assistant', model, content: `from ${model}` })

function open(codex: string, messages: object[] = []) {
  vi.mocked(api.get).mockImplementation((path: string) =>
    Promise.resolve(
      path === '/chat/models' ? models(codex)
        : path.includes('history') ? { tabs: [{ id: 't', name: 'T', messages }], active_tab_id: 't' }
          : {},
    ))
  render(<ChatPanel />)
}

describe('ChatPanel with three models', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useAppStore.setState({ chatOpen: true, chatWidth: 480, defaultChatModel: 'claude' })
  })

  it('offers Codex once connected and says whose plan is in use', async () => {
    open('ready')
    fireEvent.click(await screen.findByTestId('chat-pill-codex'))
    expect(useAppStore.getState().defaultChatModel).toBe('codex')
    expect(screen.getByTestId('chatgpt-plan-in-use')).toHaveTextContent('Using ChatGPT plan')
    expect(screen.getByTestId('chat-pill-all')).toHaveAttribute('title', 'Send to Claude and Gemini and Codex side by side')
  })

  it('points to Settings when Codex needs a sign-in, and leaves it out of All', async () => {
    open('needs_sign_in')
    const pill = await screen.findByText('Connect Codex')
    expect(pill).toHaveAttribute('href', '/settings')
    expect(screen.getByTestId('chat-pill-all')).toHaveAttribute('title', 'Send to Claude and Gemini side by side')
  })

  it('stays out of the way when Codex is not installed', async () => {
    open('not_installed')
    await waitFor(() => expect(api.get).toHaveBeenCalledWith('/chat/models'))
    expect(screen.queryByText(/Codex/)).toBeNull()
  })

  it('groups three answers in button order, and keeps separate questions apart', async () => {
    open('ready', [
      { id: 'q1', role: 'user', content: 'one' }, says('a', 'codex'), says('b', 'gemini'), says('c', 'claude'),
      { id: 'q2', role: 'user', content: 'two' }, says('d', 'claude'),
    ])
    const group = await screen.findByTestId('broadcast-pair')
    expect(within(group).getAllByText(/^from /).map((e) => e.textContent)).toEqual(['from claude', 'from gemini', 'from codex'])
    expect(screen.getAllByText(/^from /)).toHaveLength(4)
  })

  it('applies Codex amber styling and keeps historical bubble model labels immutable when the picker changes', async () => {
    open('ready', [
      { id: 'u1', role: 'user', content: 'first ask' },
      {
        id: 'm-claude',
        role: 'assistant',
        model: 'claude',
        model_id: 'claude-opus-5-5',
        model_label: 'Opus 5.5',
        content: 'from opus',
      },
      { id: 'u2', role: 'user', content: 'second ask' },
      {
        id: 'm-codex',
        role: 'assistant',
        model: 'Codex',
        modelId: 'gpt-6.3-astra',
        modelLabel: 'GPT-6.3-Astra',
        executionProviders: ['Codex'],
        content: 'from codex',
      },
    ])

    const claudeLabel = await screen.findByTestId('msg-model-label-m-claude')
    expect(claudeLabel).toHaveTextContent('Opus 5.5')

    const codexLabel = screen.getByTestId('msg-model-label-m-codex')
    expect(codexLabel).toHaveTextContent('GPT-6.3-Astra')

    // Legacy camelCase executionProviders normalized and rendered.
    const codexBubble = screen.getByTestId('bubble-m-codex')
    expect(within(codexBubble).getByTestId('execution-provider-badge')).toHaveTextContent('Actions: Codex')
    // AI replies sit directly on the canvas with a neutral provider icon instead of an amber card box.
    expect(within(codexBubble).getByTestId('msg-provider-icon-m-codex')).toBeInTheDocument()
    expect(codexBubble.innerHTML).not.toContain('bg-amber-500/10')
    expect(codexBubble.innerHTML).not.toContain('border-amber-500/30')

    // Switching the live model picker to Haiku 5.5 must NOT rewrite the older Opus 5.5 bubble.
    fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
    fireEvent.click(await screen.findByTestId('chat-model-option-claude-haiku-5-5'))
    expect(screen.getByTestId('msg-model-label-m-claude')).toHaveTextContent('Opus 5.5')
  })
})
