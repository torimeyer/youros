/**
 * Focused tests for:
 * 1. ClaudeLimitSwitchPrompt per-chat Google plan switch + automatic resend
 *    without mutating global localStorage or calling PATCH /settings.
 * 2. Removing the permanent MemoryPill from ChatPanel and showing a subtle
 *    one-line "Memory updated" inline note (with Undo, Manage, Dismiss) ONLY
 *    when a memory is actually saved on that turn.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ChatPanel } from './ChatPanel'
import {
  CLAUDE_PATHWAY_STORAGE_KEY,
  getModelStorageKey,
  resetChatOptionsCacheForTests,
} from './ChatModelPicker'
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

vi.mock('./MemoryDrawer', () => ({
  default: (props: { open: boolean; onClose: () => void }) =>
    props.open ? (
      <div data-testid="mock-memory-drawer">
        <button type="button" data-testid="mock-memory-close" onClick={props.onClose}>
          Close
        </button>
      </div>
    ) : null,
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
  randomUUID: () => `mem-switch-uuid-${++uuidCounter}`,
})

const CHAT_OPTIONS_WITH_GOOGLE_PLAN = {
  claude: {
    default: 'claude-sonnet-5-6',
    models: [
      {
        id: 'claude-sonnet-5-6',
        label: 'Sonnet 5.6',
        tier: 'sonnet',
        accounts: ['claude_plan', 'api_key'],
      },
      {
        id: 'claude-opus-5-6',
        label: 'Opus 5.6',
        tier: 'opus',
        accounts: ['claude_plan', 'api_key'],
      },
      {
        id: 'claude-sonnet-4-6-high',
        label: 'Sonnet 4.6 (High)',
        tier: 'sonnet',
        accounts: ['google_plan'],
      },
      {
        id: 'claude-sonnet-4-6-low',
        label: 'Sonnet 4.6 (Low)',
        tier: 'sonnet',
        accounts: ['google_plan'],
      },
      {
        id: 'claude-opus-4-6-thinking-high',
        label: 'Opus 4.6 (High)',
        tier: 'opus',
        accounts: ['google_plan'],
      },
    ],
    pathways: [
      { id: 'auto', label: 'Auto', connected: true },
      { id: 'claude_plan', label: 'Claude plan', connected: true },
      { id: 'google_plan', label: 'Google plan', connected: true },
      { id: 'api_key', label: 'API key', connected: false },
    ],
  },
  gemini: {
    default: 'gemini-3.1-pro',
    models: [{ id: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro', tier: 'pro' }],
  },
  codex: {
    default: 'gpt-6.3-astra',
    models: [{ id: 'gpt-6.3-astra', label: 'GPT-6.3-Astra', tier: 'default' }],
  },
}

function setupApiMock(messages: object[] = []) {
  vi.stubGlobal(
    'fetch',
    vi.fn((url: unknown) => {
      const target = String(url ?? '')
      if (target.includes('/api/models/chat-options')) {
        return Promise.resolve(
          new Response(JSON.stringify(CHAT_OPTIONS_WITH_GOOGLE_PLAN), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }
      return Promise.resolve(
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    }),
  )
  vi.mocked(api.get).mockImplementation((path: string) => {
    if (path === '/chat/models') {
      return Promise.resolve({
        models: [
          { key: 'claude', label: 'Claude', company: 'Anthropic', state: 'ready' },
          { key: 'gemini', label: 'Gemini', company: 'Google', state: 'ready' },
          { key: 'codex', label: 'Codex', company: 'OpenAI', state: 'ready' },
        ],
      })
    }
    if (path.includes('history')) {
      return Promise.resolve({
        tabs: [{ id: 'tab-1', name: 'Chat', messages }],
        active_tab_id: 'tab-1',
      })
    }
    return Promise.resolve({})
  })
}

describe('ChatPanel Claude limit Google plan switch and subtle memory note', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.stubGlobal('crypto', {
      randomUUID: () => `mem-switch-uuid-${++uuidCounter}`,
    })
  })

  beforeEach(() => {
    vi.clearAllMocks()
    resetChatOptionsCacheForTests()
    uuidCounter = 0
    mockLastMessage = null
    localStorage.clear()
    sessionStorage.clear()
    useAppStore.setState({
      chatOpen: true,
      chatWidth: 480,
      isResizing: false,
      defaultChatModel: 'claude',
      sideBySideEnabled: false,
    })
  })

  it('switches only the active chat to google_plan and resends the failed prompt without patching settings or writing localStorage', async () => {
    setupApiMock([
      { id: 'u1', role: 'user', content: 'Draft the weekly status update' },
      {
        id: 'a1',
        role: 'assistant',
        model: 'claude',
        model_id: 'claude-sonnet-5-6',
        content: '',
        isError: true,
        usageLimitNotice: "You've hit your 5-hour limit · resets 4:10pm",
      },
    ])

    render(<ChatPanel />)

    // Wait for the limit switch prompt inside usage-limit-notice to render once /chat/options hydrates.
    const switchBtn = await screen.findByTestId('claude-limit-switch-to-google')
    expect(screen.getByTestId('usage-limit-notice')).toContainElement(switchBtn)
    expect(screen.getByTestId('claude-limit-switch-prompt')).toHaveTextContent(
      'Your Claude plan is out until 4:10pm. Keep going with Sonnet 4.6 on your Google plan?',
    )

    // Before clicking, the model picker displays Auto.
    expect(screen.getByTestId('chat-model-picker-trigger')).toHaveTextContent('Auto')

    fireEvent.click(switchBtn)

    // 1. Model picker trigger immediately shows "... · Google plan" for this chat.
    await waitFor(() => {
      expect(screen.getByTestId('chat-model-picker-trigger')).toHaveTextContent('Google plan')
    })

    // 2. Failed user prompt is immediately resent over WS using google_plan + matched Antigravity model.
    await waitFor(() => expect(mockSend).toHaveBeenCalled())
    const sendPayload = mockSend.mock.calls.find((c) => c[0]?.messages)?.[0] as {
      model: string
      model_id?: string
      claude_pathway?: string
      claude_tier?: string
      side_by_side?: boolean
      messages: Array<{ role: string; content: string }>
    }
    expect(sendPayload).toBeTruthy()
    expect(sendPayload.model).toBe('@claude')
    expect(sendPayload.claude_pathway).toBe('google_plan')
    expect(sendPayload.model_id).toBe('claude-sonnet-4-6-high')
    expect(sendPayload.claude_tier).toBe('sonnet')
    expect(sendPayload.side_by_side).toBe(false)
    expect(sendPayload.messages[sendPayload.messages.length - 1]).toMatchObject({
      role: 'user',
      content: 'Draft the weekly status update',
    })

    // 3. Global settings and localStorage are untouched.
    expect(api.patch).not.toHaveBeenCalled()
    expect(localStorage.getItem(CLAUDE_PATHWAY_STORAGE_KEY)).toBeNull()
    expect(localStorage.getItem(getModelStorageKey('claude'))).toBeNull()

    // 4. Opening a brand-new chat tab still uses the global default (Auto), proving per-chat isolation.
    fireEvent.click(screen.getByTestId('new-tab-button'))
    expect(screen.getByTestId('chat-model-picker-trigger')).toHaveTextContent('Auto')
    expect(screen.getByTestId('chat-model-picker-trigger')).not.toHaveTextContent('Google plan')
  })

  it('keeps model and effort changes inside a Google-plan overridden tab scoped to that tab without leaking globally', async () => {
    setupApiMock([
      { id: 'u1', role: 'user', content: 'Draft the weekly status update' },
      {
        id: 'a1',
        role: 'assistant',
        model: 'claude',
        model_id: 'claude-sonnet-5-6',
        content: '',
        isError: true,
        usageLimitNotice: "You've hit your 5-hour limit · resets 4:10pm",
      },
    ])

    render(<ChatPanel />)

    // Switch only this chat to Google plan on the limit prompt.
    const switchBtn = await screen.findByTestId('claude-limit-switch-to-google')
    fireEvent.click(switchBtn)
    await waitFor(() => {
      expect(screen.getByTestId('chat-model-picker-trigger')).toHaveTextContent('Google plan')
    })

    // Open the model picker in this Google-plan tab and change effort to Low.
    fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
    const lowEffortChip = await screen.findByTestId('chat-model-option-claude-sonnet-4-6-low')
    fireEvent.click(lowEffortChip)

    // Active tab updates to Low effort on Google plan, while global settings and localStorage stay clean.
    expect(screen.getByTestId('chat-model-picker-trigger')).toHaveTextContent('Low')
    expect(screen.getByTestId('chat-model-picker-trigger')).toHaveTextContent('Google plan')
    expect(localStorage.getItem(getModelStorageKey('claude'))).toBeNull()
    expect(localStorage.getItem(CLAUDE_PATHWAY_STORAGE_KEY)).toBeNull()
    expect(api.patch).not.toHaveBeenCalled()

    // Opening a brand-new tab keeps global Sonnet 5.6 + Auto (zero leak of claude-sonnet-4-6-low).
    fireEvent.click(screen.getByTestId('new-tab-button'))
    const trigger = screen.getByTestId('chat-model-picker-trigger')
    expect(trigger).toHaveTextContent('Sonnet 5.6')
    expect(trigger).toHaveTextContent('Auto')
    expect(trigger).not.toHaveTextContent('Google plan')
  })

  it('dismisses the Claude limit switch prompt without switching or resending when Wait for Claude is clicked', async () => {
    setupApiMock([
      { id: 'u1', role: 'user', content: 'Review this spec' },
      {
        id: 'a1',
        role: 'assistant',
        model: 'claude',
        model_id: 'claude-sonnet-5-6',
        content: '',
        isError: true,
        usageLimitNotice: "You've hit your 5-hour limit · resets 4:10pm",
      },
    ])

    render(<ChatPanel />)

    const waitBtn = await screen.findByTestId('claude-limit-wait-for-claude')
    fireEvent.click(waitBtn)

    expect(screen.queryByTestId('claude-limit-switch-prompt')).toBeNull()
    expect(mockSend).not.toHaveBeenCalled()
    expect(api.patch).not.toHaveBeenCalled()
    expect(screen.getByTestId('chat-model-picker-trigger')).toHaveTextContent('Auto')
  })

  it('hides MemoryPill and shows the subtle Memory updated note only when a memory is saved, supporting Undo, Manage, and Dismiss', async () => {
    setupApiMock([])
    const { rerender } = render(<ChatPanel />)

    // Normal empty render: no permanent MemoryPill and no memory note.
    expect(screen.queryByTestId('memory-pill')).toBeNull()
    expect(screen.queryByTestId('chat-memory-updated-note')).toBeNull()

    // Normal turn without a memory_added event keeps the note hidden.
    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: 'Hi there' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    mockLastMessage = { type: 'token', data: 'Hello!' }
    rerender(<ChatPanel />)
    mockLastMessage = { type: 'done' }
    rerender(<ChatPanel />)
    expect(screen.queryByTestId('chat-memory-updated-note')).toBeNull()

    // When backend emits memory_added, the subtle one-line note appears.
    mockLastMessage = {
      type: 'memory_added',
      data: 'Never use em-dashes',
      section: 'Preferences',
    }
    rerender(<ChatPanel />)

    const note = screen.getByTestId('chat-memory-updated-note')
    expect(note).toHaveTextContent('Memory updated: Never use em-dashes')
    expect(note.textContent ?? '').not.toContain('\u2014')

    // Manage button opens MemoryDrawer cleanly.
    fireEvent.click(screen.getByTestId('chat-memory-manage-btn'))
    expect(screen.getByTestId('mock-memory-drawer')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('mock-memory-close'))
    expect(screen.queryByTestId('mock-memory-drawer')).toBeNull()

    // Undo button calls POST /memory/user/remove-bullet with bullet_text and hides the note.
    await act(async () => {
      fireEvent.click(screen.getByTestId('chat-memory-undo-btn'))
    })
    expect(api.post).toHaveBeenCalledWith('/memory/user/remove-bullet', {
      bullet_text: 'Never use em-dashes',
    })
    expect(screen.queryByTestId('chat-memory-updated-note')).toBeNull()

    // Sending a subsequent turn clears any un-dismissed note so normal turns stay quiet.
    mockLastMessage = { type: 'memory_added', data: 'Prefers concise summaries', section: 'Preferences' }
    rerender(<ChatPanel />)
    expect(screen.getByTestId('chat-memory-updated-note')).toHaveTextContent(
      'Memory updated: Prefers concise summaries',
    )
    fireEvent.change(input, { target: { value: 'Next question' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(screen.queryByTestId('chat-memory-updated-note')).toBeNull()
  })
})
