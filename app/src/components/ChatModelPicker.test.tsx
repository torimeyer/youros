import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  ChatModelPicker,
  resetChatOptionsCacheForTests,
  resolveModelDisplayLabel,
} from './ChatModelPicker'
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

const MOCK_CHAT_OPTIONS = {
  claude: {
    default: 'claude-sonnet-5-5',
    models: [
      { id: 'claude-opus-5-5', label: 'Opus 5.5', tier: 'opus' },
      { id: 'claude-sonnet-5-5', label: 'Sonnet 5.5', tier: 'sonnet' },
      { id: 'claude-haiku-5-5', label: 'Haiku 5.5', tier: 'haiku' },
    ],
  },
  gemini: {
    default: 'gemini-3.1-pro',
    models: [
      { id: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro', tier: 'pro' },
      { id: 'gemini-3.5-flash', label: 'Gemini 3.5 Flash', tier: 'flash' },
    ],
  },
  codex: {
    default: 'gpt-6.3-astra',
    models: [
      { id: 'gpt-6.3-astra', label: 'GPT-6.3-Astra', tier: 'flagship' },
      { id: 'gpt-5.3-codex', label: 'GPT-5.3-Codex', tier: 'codex' },
    ],
  },
}

function mockFetchOk(payload: unknown = MOCK_CHAT_OPTIONS) {
  return vi.spyOn(globalThis, 'fetch').mockResolvedValue({
    ok: true,
    json: async () => payload,
  } as Response)
}

describe('ChatModelPicker', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    resetChatOptionsCacheForTests()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('is hidden when sideBySideEnabled (All mode) is active', () => {
    mockFetchOk()
    const { container } = render(
      <ChatModelPicker
        provider="claude"
        hidden={true}
        selectedModelId="claude-sonnet-5-5"
        onSelectModel={vi.fn()}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="auto"
        onSelectGeminiPathway={vi.fn()}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('renders one compact trigger pill for Claude, opens popover with fetched models and account options, and closes on Escape or outside click', async () => {
    const fetchSpy = mockFetchOk()
    const onSelectModel = vi.fn()
    const onSelectClaudePathway = vi.fn()

    render(
      <div>
        <div data-testid="outside-area">Outside</div>
        <ChatModelPicker
          provider="claude"
          selectedModelId="claude-sonnet-5-5"
          onSelectModel={onSelectModel}
          claudePathway="auto"
          onSelectClaudePathway={onSelectClaudePathway}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />
      </div>,
    )

    const trigger = screen.getByTestId('chat-model-picker-trigger')
    expect(trigger).toHaveTextContent('Sonnet 5.5')
    expect(trigger).toHaveTextContent('Plan')
    expect(screen.queryByTestId('chat-model-picker-popover')).toBeNull()

    await waitFor(() =>
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/models/chat-options',
        expect.objectContaining({ method: 'GET' }),
      ),
    )
    expect(api.get).not.toHaveBeenCalled()

    fireEvent.click(trigger)
    const popover = screen.getByTestId('chat-model-picker-popover')
    expect(popover).toBeInTheDocument()

    // Model options
    const modelSection = screen.getByTestId('chat-model-options')
    expect(modelSection).toHaveTextContent('Opus 5.5')
    expect(modelSection).toHaveTextContent('Sonnet 5.5')
    expect(modelSection).toHaveTextContent('Haiku 5.5')

    // Select Opus 5.5
    fireEvent.click(screen.getByTestId('chat-model-option-claude-opus-5-5'))
    expect(onSelectModel).toHaveBeenCalledWith('claude-opus-5-5', 'opus')
    expect(localStorage.getItem('youros_claude_model')).toBe('claude-opus-5-5')
    expect(api.patch).toHaveBeenCalledWith('/settings', { claude_model: 'claude-opus-5-5' })

    // Account options for Claude
    const accountSection = screen.getByTestId('chat-account-options')
    expect(accountSection).toHaveTextContent('Auto (Claude plan first)')
    expect(accountSection).toHaveTextContent('Claude plan')
    expect(accountSection).toHaveTextContent('API key (paid)')

    const apiKeyBtn = screen.getByTestId('claude-pathway-api_key')
    expect((apiKeyBtn.getAttribute('title') ?? '').toLowerCase()).toContain('api charges')

    fireEvent.click(apiKeyBtn)
    expect(onSelectClaudePathway).toHaveBeenCalledWith('api_key')
    expect(localStorage.getItem('youros_claude_pathway')).toBe('api_key')
    expect(api.patch).toHaveBeenCalledWith('/settings', { claude_pathway: 'api_key' })

    // Closes on Escape
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('chat-model-picker-popover')).toBeNull()

    // Re-open and close on outside click
    fireEvent.click(trigger)
    expect(screen.getByTestId('chat-model-picker-popover')).toBeInTheDocument()
    fireEvent.mouseDown(screen.getByTestId('outside-area'))
    expect(screen.queryByTestId('chat-model-picker-popover')).toBeNull()
  })

  it('shows Gemini models and all 4 pathway buttons with API charge warning', async () => {
    mockFetchOk()
    const onSelectModel = vi.fn()
    const onSelectGeminiPathway = vi.fn()

    render(
      <ChatModelPicker
        provider="gemini"
        selectedModelId="gemini-3.1-pro"
        onSelectModel={onSelectModel}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="antigravity"
        onSelectGeminiPathway={onSelectGeminiPathway}
      />,
    )

    const trigger = screen.getByTestId('chat-model-picker-trigger')
    expect(trigger).toHaveTextContent('Gemini 3.1 Pro')
    expect(trigger).toHaveTextContent('Google plan')

    fireEvent.click(trigger)
    await screen.findByTestId('chat-model-option-gemini-3.5-flash')

    fireEvent.click(screen.getByTestId('chat-model-option-gemini-3.5-flash'))
    expect(onSelectModel).toHaveBeenCalledWith('gemini-3.5-flash', 'flash')
    expect(localStorage.getItem('youros_gemini_model')).toBe('gemini-3.5-flash')
    expect(api.patch).toHaveBeenCalledWith('/settings', { gemini_model: 'gemini-3.5-flash' })

    expect(screen.getByTestId('gemini-pathway-auto')).toHaveTextContent('Auto')
    expect(screen.getByTestId('gemini-pathway-antigravity')).toHaveTextContent('Google plan')
    expect(screen.getByTestId('gemini-pathway-gemini_cli')).toHaveTextContent('Gemini CLI')
    expect(screen.getByTestId('gemini-pathway-api_key')).toHaveTextContent('API key')
    expect(
      (screen.getByTestId('gemini-pathway-api_key').getAttribute('title') ?? '').toLowerCase(),
    ).toContain('api charges')

    fireEvent.click(screen.getByTestId('gemini-pathway-gemini_cli'))
    expect(onSelectGeminiPathway).toHaveBeenCalledWith('gemini_cli')
    expect(localStorage.getItem('youros_gemini_pathway')).toBe('gemini_cli')
    expect(api.patch).toHaveBeenCalledWith('/settings', { gemini_pathway: 'gemini_cli' })
  })

  it('shows Codex models, ChatGPT plan label, and Manage usage link', async () => {
    mockFetchOk()
    const onSelectModel = vi.fn()

    render(
      <ChatModelPicker
        provider="codex"
        selectedModelId="gpt-6.3-astra"
        onSelectModel={onSelectModel}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="auto"
        onSelectGeminiPathway={vi.fn()}
      />,
    )

    const trigger = screen.getByTestId('chat-model-picker-trigger')
    expect(trigger).toHaveTextContent('GPT-6.3-Astra')
    expect(trigger).toHaveTextContent('ChatGPT plan')

    fireEvent.click(trigger)
    await screen.findByTestId('chat-model-option-gpt-5.3-codex')

    const accountSection = screen.getByTestId('chat-account-options')
    expect(accountSection).toHaveTextContent('ChatGPT plan')
    const link = screen.getByRole('link', { name: 'Manage usage' })
    expect(link).toHaveAttribute('href', 'https://chatgpt.com/settings/usage')

    fireEvent.click(screen.getByTestId('chat-model-option-gpt-5.3-codex'))
    expect(onSelectModel).toHaveBeenCalledWith('gpt-5.3-codex', 'codex')
    expect(localStorage.getItem('youros_codex_model')).toBe('gpt-5.3-codex')
    expect(api.patch).toHaveBeenCalledWith('/settings', { codex_model: 'gpt-5.3-codex' })
  })

  it('uses built-in fallback models cleanly when fetch fails and emits zero em-dashes', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline'))

    render(
      <ChatModelPicker
        provider="claude"
        selectedModelId=""
        onSelectModel={vi.fn()}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="auto"
        onSelectGeminiPathway={vi.fn()}
      />,
    )

    const trigger = screen.getByTestId('chat-model-picker-trigger')
    expect(trigger).toHaveTextContent('Sonnet 5.5')
    fireEvent.click(trigger)

    const popover = screen.getByTestId('chat-model-picker-popover')
    expect(popover).toHaveTextContent('Opus 5.5')
    expect(popover).toHaveTextContent('Sonnet 5.5')
    expect(popover).toHaveTextContent('Haiku 5.5')
    expect(popover.textContent ?? '').not.toContain('\u2014')
    expect(trigger.textContent ?? '').not.toContain('\u2014')
  })

  it('right-aligns the upward popover and keeps trigger bounded when align="right" is passed', async () => {
    const fetchSpy = mockFetchOk()
    render(
      <ChatModelPicker
        provider="claude"
        selectedModelId="claude-sonnet-5-5"
        onSelectModel={vi.fn()}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="auto"
        onSelectGeminiPathway={vi.fn()}
        align="right"
      />,
    )

    await waitFor(() =>
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/models/chat-options',
        expect.objectContaining({ method: 'GET' }),
      ),
    )

    const trigger = screen.getByTestId('chat-model-picker-trigger')
    expect(trigger.className).toContain('max-w-[200px]')
    fireEvent.click(trigger)

    const popover = screen.getByTestId('chat-model-picker-popover')
    expect(popover.className).toContain('right-0')
    expect(popover.className).not.toContain('left-0')
  })

  it('does not cache fallback options permanently when initial fetch fails, retrying on open and remount', async () => {
    const customCatalog = {
      ...MOCK_CHAT_OPTIONS,
      claude: {
        default: 'claude-custom-live',
        models: [
          { id: 'claude-custom-live', label: 'Claude Custom Live', tier: 'opus' },
          ...MOCK_CHAT_OPTIONS.claude.models,
        ],
      },
    }

    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockRejectedValueOnce(new Error('backend still starting'))
      .mockResolvedValue({
        ok: true,
        json: async () => customCatalog,
      } as Response)

    const { unmount } = render(
      <ChatModelPicker
        provider="claude"
        selectedModelId=""
        onSelectModel={vi.fn()}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="auto"
        onSelectGeminiPathway={vi.fn()}
      />,
    )

    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1))
    const trigger = screen.getByTestId('chat-model-picker-trigger')
    // Uses fallback on initial failed load.
    expect(trigger).toHaveTextContent('Sonnet 5.5')

    // Opening the picker after the backend finishes starting retries /api/models/chat-options.
    fireEvent.click(trigger)
    await screen.findByTestId('chat-model-option-claude-custom-live')
    expect(fetchSpy).toHaveBeenCalledTimes(2)
    expect(trigger).toHaveTextContent('Claude Custom Live')

    // Once a real response succeeds, subsequent opens reuse cachedCatalog without extra fetches.
    fireEvent.click(trigger)
    fireEvent.click(trigger)
    expect(fetchSpy).toHaveBeenCalledTimes(2)
    unmount()

    // Also verify HTTP 503 non-ok response does not poison cachedCatalog across remounts.
    resetChatOptionsCacheForTests()
    fetchSpy.mockReset()
    fetchSpy
      .mockResolvedValueOnce({
        ok: false,
        status: 503,
        json: async () => ({}),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        json: async () => MOCK_CHAT_OPTIONS,
      } as Response)

    const firstMount = render(
      <ChatModelPicker
        provider="codex"
        selectedModelId=""
        onSelectModel={vi.fn()}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="auto"
        onSelectGeminiPathway={vi.fn()}
      />,
    )
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1))
    firstMount.unmount()

    render(
      <ChatModelPicker
        provider="codex"
        selectedModelId=""
        onSelectModel={vi.fn()}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="auto"
        onSelectGeminiPathway={vi.fn()}
      />,
    )
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2))
    fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
    expect(await screen.findByTestId('chat-model-option-gpt-5.3-codex')).toBeInTheDocument()
  })

  describe('resolveModelDisplayLabel', () => {
    it('normalizes provider casing and resolves known fallback models', () => {
      expect(resolveModelDisplayLabel('Claude', 'claude-opus-5-5')).toBe('Opus 5.5')
      expect(resolveModelDisplayLabel('GEMINI', 'gemini-3.1-pro')).toBe('Gemini 3.1 Pro')
      expect(resolveModelDisplayLabel('Codex', 'gpt-6.3-astra')).toBe('GPT-6.3-Astra')
    })

    it('falls back to the provider default model label when modelId is empty or missing', () => {
      expect(resolveModelDisplayLabel('claude', '')).toBe('Sonnet 5.5')
      expect(resolveModelDisplayLabel('gemini', null)).toBe('Gemini 3.1 Pro')
      expect(resolveModelDisplayLabel('codex')).toBe('GPT-6.3-Astra')
    })

    it('prefers live cached catalog labels over fallback options', async () => {
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        codex: {
          default: 'gpt-7.0-nova',
          models: [
            { id: 'gpt-7.0-nova', label: 'GPT-7.0 Nova Preview', tier: 'flagship' },
          ],
        },
      })

      render(
        <ChatModelPicker
          provider="codex"
          selectedModelId=""
          onSelectModel={vi.fn()}
          claudePathway="auto"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )

      await waitFor(() => {
        expect(resolveModelDisplayLabel('codex', 'gpt-7.0-nova')).toBe('GPT-7.0 Nova Preview')
      })
      expect(resolveModelDisplayLabel('CODEX', '')).toBe('GPT-7.0 Nova Preview')
    })

    it('formats newly released unknown model IDs cleanly and returns null for unknown providers', () => {
      expect(resolveModelDisplayLabel('codex', 'gpt-6.4-aurora')).toBe('GPT-6.4-Aurora')
      expect(resolveModelDisplayLabel('gemini', 'gemini-4.0-ultra')).toBe('Gemini 4.0 Ultra')
      expect(resolveModelDisplayLabel('claude', 'claude-sonnet-6-0')).toBe('Sonnet 6.0')
      expect(resolveModelDisplayLabel('myos', 'anything')).toBeNull()
      expect(resolveModelDisplayLabel('', 'gpt-6.3-astra')).toBeNull()
    })
  })
})
