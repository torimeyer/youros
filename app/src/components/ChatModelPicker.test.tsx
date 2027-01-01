import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  ChatModelPicker,
  resetChatOptionsCacheForTests,
  resetUsageCacheForTest,
  resolveModelDisplayLabel,
} from './ChatModelPicker'
import { api } from '../lib/api'
import * as serverOrigin from '../lib/serverOrigin'
import * as demoMode from '../lib/demoMode'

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
    resetUsageCacheForTest()
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 1280 })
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
    expect(trigger).toHaveTextContent('Auto')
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

    // Account section appears before Model section in DOM order
    const accountSection = screen.getByTestId('chat-account-options')
    const modelSection = screen.getByTestId('chat-model-options')
    expect(
      Boolean(accountSection.compareDocumentPosition(modelSection) & Node.DOCUMENT_POSITION_FOLLOWING),
    ).toBe(true)

    // Model options with plain descriptions and no uppercase tier tags
    expect(modelSection).toHaveTextContent('Opus 5.5')
    expect(modelSection).toHaveTextContent('Smartest, slower')
    expect(modelSection).toHaveTextContent('Sonnet 5.5')
    expect(modelSection).toHaveTextContent('Balanced')
    expect(modelSection).toHaveTextContent('Haiku 5.5')
    expect(modelSection).toHaveTextContent('Fastest')

    // Select Opus 5.5
    fireEvent.click(screen.getByTestId('chat-model-option-claude-opus-5-5'))
    expect(onSelectModel).toHaveBeenCalledWith('claude-opus-5-5', 'opus')
    expect(localStorage.getItem('youros_claude_model')).toBe('claude-opus-5-5')
    expect(api.patch).toHaveBeenCalledWith('/settings', { claude_model: 'claude-opus-5-5' })

    // Account options for Claude
    expect(accountSection).toHaveTextContent('Auto')
    expect(accountSection).toHaveTextContent('Claude plan')
    expect(accountSection).toHaveTextContent('API key')
    expect(screen.getByTestId('chat-account-explanation')).toHaveTextContent(
      'Uses your Claude plan. Asks before switching if it runs out.',
    )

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

  it('surfaces Gemini Neon grouped with effort chips when Antigravity models are returned', async () => {
    mockFetchOk({
      ...MOCK_CHAT_OPTIONS,
      gemini: {
        default: 'gemini-4-neon-high',
        models: [
          { id: 'gemini-4-neon-high', label: 'Gemini Neon (High)', tier: 'plan', accounts: ['antigravity'] },
          { id: 'gemini-4-neon-xhigh', label: 'Gemini Neon (XHigh)', tier: 'plan', accounts: ['antigravity'] },
          { id: 'gemini-4-neon-medium', label: 'Gemini Neon (Medium)', tier: 'plan', accounts: ['antigravity'] },
          { id: 'gemini-4-neon-low', label: 'Gemini Neon (Low)', tier: 'plan', accounts: ['antigravity'] },
          { id: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro', tier: 'pro', accounts: ['gemini_cli', 'api_key'] },
        ],
        pathways: [
          { id: 'auto', label: 'Auto', connected: true },
          { id: 'antigravity', label: 'Google plan', connected: true },
          { id: 'gemini_cli', label: 'Gemini CLI', connected: true },
          { id: 'api_key', label: 'API key', connected: false },
        ],
      },
    })
    const onSelectModel = vi.fn()

    render(
      <ChatModelPicker
        provider="gemini"
        selectedModelId=""
        onSelectModel={onSelectModel}
        claudePathway="auto"
        onSelectClaudePathway={vi.fn()}
        geminiPathway="antigravity"
        onSelectGeminiPathway={vi.fn()}
      />,
    )

    const trigger = screen.getByTestId('chat-model-picker-trigger')
    await waitFor(() => expect(trigger).toHaveTextContent('Gemini Neon·High·Google plan'))

    fireEvent.click(trigger)
    const neonGroup = await screen.findByTestId('chat-model-group-gemini-4-neon')
    expect(neonGroup).toHaveAttribute('aria-checked', 'true')
    expect(neonGroup).toHaveTextContent('Gemini Neon')
    // No invented capability claims for Neon
    expect(neonGroup).not.toHaveTextContent(/Smartest|Fastest|Balanced/i)
    // Gemini CLI model is filtered out on Google plan
    expect(screen.queryByTestId('chat-model-option-gemini-3.1-pro')).toBeNull()
    // Unconnected API key tab is hidden and "Connect another account" link is shown
    expect(screen.queryByTestId('gemini-pathway-api_key')).toBeNull()
    expect(screen.getByTestId('connect-another-account-link')).toHaveAttribute('href', '/settings')

    const neonHighChip = screen.getByTestId('chat-model-option-gemini-4-neon-high')
    expect(neonHighChip).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('chat-model-option-gemini-4-neon-xhigh')).toHaveTextContent('Extra high')
    fireEvent.click(screen.getByTestId('chat-model-option-gemini-4-neon-medium'))
    expect(onSelectModel).toHaveBeenCalledWith('gemini-4-neon-medium', 'plan')
    expect(api.patch).toHaveBeenCalledWith('/settings', { gemini_model: 'gemini-4-neon-medium' })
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
    expect(trigger).toHaveTextContent('Sonnet 5.6')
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
    expect(trigger.className).toContain('max-w-[240px]')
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
    expect(trigger).toHaveTextContent('Sonnet 5.6')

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
      expect(resolveModelDisplayLabel('Claude', 'claude-opus-5-6')).toBe('Opus 5.6')
      expect(resolveModelDisplayLabel('Claude', 'claude-sonnet-5-6')).toBe('Sonnet 5.6')
      expect(resolveModelDisplayLabel('Claude', 'claude-opus-5-5')).toBe('Opus 5.5')
      expect(resolveModelDisplayLabel('GEMINI', 'gemini-3.1-pro')).toBe('Gemini 3.1 Pro')
      expect(resolveModelDisplayLabel('Codex', 'gpt-6.3-astra')).toBe('GPT-6.3-Astra')
    })

    it('falls back to the provider default model label when modelId is empty or missing', () => {
      expect(resolveModelDisplayLabel('claude', '')).toBe('Sonnet 5.6')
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

  describe('per-model usage limits, mobile layout, and iOS 3.1.1 compliance', () => {
    it('fetches /usage/model-limits lazily on popover open, renders percentage/activity/cooldown hints, and caches for 30s keyed by demoMode + sessionEpoch', async () => {
      mockFetchOk()
      const nowSec = Math.floor(Date.now() / 1000)
      vi.mocked(api.get).mockResolvedValue({
        ledger_revision: 5,
        claude: {
          quota_windows: [],
          model_limits: [
            {
              model_id: 'claude-sonnet-5-5',
              display_name: 'Sonnet 5.5',
              provider: 'claude',
              last_used_epoch: nowSec - 60,
              five_hour: {
                requests: 4,
                tokens: 80_000,
                status: 'ok',
                used_percent: 38,
                resets_at_epoch: nowSec + 3600,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 60,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
              seven_day: {
                requests: 18,
                tokens: 450_000,
                status: 'ok',
                used_percent: 62,
                resets_at_epoch: nowSec + 3 * 86400,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 60,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
            },
            {
              model_id: 'claude-opus-5-5',
              display_name: 'Opus 5.5',
              provider: 'claude',
              last_used_epoch: nowSec - 120,
              five_hour: {
                requests: 2,
                tokens: 20_000,
                status: 'ok',
                used_percent: 96,
                resets_at_epoch: nowSec + 1800,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 120,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
              seven_day: {
                requests: 10,
                tokens: 120_000,
                status: 'ok',
                used_percent: 82,
                resets_at_epoch: nowSec + 3 * 86400,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 120,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
            },
            {
              model_id: 'claude-haiku-5-5',
              display_name: 'Haiku 5.5',
              provider: 'claude',
              last_used_epoch: nowSec - 300,
              five_hour: {
                requests: 0,
                tokens: 0,
                status: 'cooldown_rejected',
                used_percent: null,
                resets_at_epoch: nowSec + 1800,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 300,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
              seven_day: {
                requests: 0,
                tokens: 0,
                status: 'unavailable',
                used_percent: null,
                resets_at_epoch: null,
                resets_at_iso: null,
                observed_at_epoch: null,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
            },
          ],
        },
        gemini: {
          quota_windows: [],
          model_limits: [
            {
              model_id: 'gemini-3.1-pro',
              display_name: 'Gemini 3.1 Pro',
              provider: 'gemini',
              last_used_epoch: nowSec - 180,
              five_hour: {
                requests: 2,
                tokens: 15_000,
                status: 'unavailable',
                used_percent: null,
                resets_at_epoch: null,
                resets_at_iso: null,
                observed_at_epoch: null,
                observed_at_iso: null,
                is_expired: false,
                scope: 'activity_only',
              },
              seven_day: {
                requests: 5,
                tokens: 45_000,
                status: 'unavailable',
                used_percent: null,
                resets_at_epoch: null,
                resets_at_iso: null,
                observed_at_epoch: null,
                observed_at_iso: null,
                is_expired: false,
                scope: 'activity_only',
              },
            },
            {
              model_id: 'gemini-3.5-flash',
              display_name: 'Gemini 3.5 Flash',
              provider: 'gemini',
              last_used_epoch: null,
              five_hour: {
                requests: 0,
                tokens: 0,
                status: 'unavailable',
                used_percent: null,
                resets_at_epoch: null,
                resets_at_iso: null,
                observed_at_epoch: null,
                observed_at_iso: null,
                is_expired: false,
                scope: 'activity_only',
              },
              seven_day: {
                requests: 0,
                tokens: 0,
                status: 'unavailable',
                used_percent: null,
                resets_at_epoch: null,
                resets_at_iso: null,
                observed_at_epoch: null,
                observed_at_iso: null,
                is_expired: false,
                scope: 'activity_only',
              },
            },
          ],
        },
        codex: { quota_windows: [], model_limits: [] },
      })

      const { rerender } = render(
        <ChatModelPicker
          provider="claude"
          selectedModelId="claude-sonnet-5-5"
          onSelectModel={vi.fn()}
          claudePathway="auto"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )

      // Must NOT fetch on mount
      expect(api.get).not.toHaveBeenCalled()

      const trigger = screen.getByTestId('chat-model-picker-trigger')
      fireEvent.click(trigger)

      await waitFor(() => expect(api.get).toHaveBeenCalledWith('/usage/model-limits'))
      expect(api.get).toHaveBeenCalledTimes(1)

      const sonnetBtn = screen.getByTestId('chat-model-option-claude-sonnet-5-5')
      expect(sonnetBtn).toHaveTextContent('5h 38% · 7d 62% · 4 req')
      expect(sonnetBtn.className).toContain('min-h-[44px]')

      const opusBtn = screen.getByTestId('chat-model-option-claude-opus-5-5')
      expect(opusBtn).toHaveTextContent('5h 96% · 7d 82% · 2 req')
      expect(opusBtn.innerHTML).toContain('text-red-')

      const haikuBtn = screen.getByTestId('chat-model-option-claude-haiku-5-5')
      expect(haikuBtn).toHaveTextContent(/Cooldown/i)

      // Mobile landscape popover container classes
      const popover = screen.getByTestId('chat-model-picker-popover')
      expect(popover.className).toContain('max-h-[calc(100dvh-9rem)]')
      expect(popover.className).toContain('overflow-y-auto')
      expect(popover.className).toContain('max-w-[calc(100vw-1.5rem)]')

      // Close and reopen within 30s uses cache (still 1 call)
      fireEvent.click(trigger)
      fireEvent.click(trigger)
      expect(api.get).toHaveBeenCalledTimes(1)

      // Switch to Gemini: renders activity-only line for active model and omits for unused model
      rerender(
        <ChatModelPicker
          provider="gemini"
          selectedModelId="gemini-3.1-pro"
          onSelectModel={vi.fn()}
          claudePathway="auto"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )
      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await waitFor(() => {
        expect(screen.getByTestId('chat-model-option-gemini-3.1-pro')).toHaveTextContent(
          'Used 5 times this week',
        )
      })
      expect(screen.getByTestId('chat-model-option-gemini-3.5-flash')).not.toHaveTextContent('Used ')
      expect(api.get).toHaveBeenCalledTimes(1)

      // Changing demo mode busts the cache
      vi.spyOn(demoMode, 'isDemoMode').mockReturnValue(true)
      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2))
    })

    it('hides Codex Manage usage link on native iOS for App Store Guideline 3.1.1 compliance', async () => {
      mockFetchOk()
      vi.spyOn(serverOrigin, 'isNativeIos').mockReturnValue(true)
      render(
        <ChatModelPicker
          provider="codex"
          selectedModelId="gpt-6.3-astra"
          onSelectModel={vi.fn()}
          claudePathway="auto"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )
      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await screen.findByTestId('chat-model-option-gpt-5.3-codex')
      expect(screen.queryByRole('link', { name: 'Manage usage' })).not.toBeInTheDocument()
    })

    it('surfaces 5h or 7d cooldown prominently even when the other window is ok', async () => {
      mockFetchOk()
      const nowSec = Math.floor(Date.now() / 1000)
      vi.mocked(api.get).mockResolvedValueOnce({
        generated_at: '2026-12-28T20:00:00Z',
        claude: {
          quota_windows: [],
          model_limits: [
            {
              model_id: 'claude-sonnet-5-5',
              display_name: 'Sonnet 5.5',
              provider: 'claude',
              last_used_epoch: nowSec - 60,
              five_hour: {
                requests: 12,
                tokens: 90_000,
                status: 'cooldown_rejected',
                used_percent: null,
                resets_at_epoch: nowSec + 2700,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 30,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
              seven_day: {
                requests: 18,
                tokens: 140_000,
                status: 'ok',
                used_percent: 11,
                resets_at_epoch: nowSec + 400_000,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 30,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
            },
            {
              model_id: 'claude-opus-5-5',
              display_name: 'Opus 5.5',
              provider: 'claude',
              last_used_epoch: nowSec - 120,
              five_hour: {
                requests: 3,
                tokens: 20_000,
                status: 'ok',
                used_percent: 25,
                resets_at_epoch: nowSec + 3600,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 30,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
              seven_day: {
                requests: 40,
                tokens: 500_000,
                status: 'cooldown_rejected',
                used_percent: null,
                resets_at_epoch: nowSec + 7200,
                resets_at_iso: null,
                observed_at_epoch: nowSec - 30,
                observed_at_iso: null,
                is_expired: false,
                scope: 'provider_shared',
              },
            },
          ],
        },
        gemini: { quota_windows: [], model_limits: [] },
        codex: { quota_windows: [], model_limits: [] },
      })

      render(
        <ChatModelPicker
          provider="claude"
          selectedModelId="claude-sonnet-5-5"
          onSelectModel={vi.fn()}
          claudePathway="auto"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )

      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await waitFor(() => expect(api.get).toHaveBeenCalledWith('/usage/model-limits'))

      const sonnetBtn = screen.getByTestId('chat-model-option-claude-sonnet-5-5')
      expect(sonnetBtn).toHaveTextContent(/5h cooldown/i)
      expect(sonnetBtn).toHaveTextContent(/Resets in/i)
      expect(sonnetBtn).toHaveTextContent('7d 11%')
      expect(sonnetBtn.innerHTML).toMatch(/text-(red|amber)-/)

      const opusBtn = screen.getByTestId('chat-model-option-claude-opus-5-5')
      expect(opusBtn).toHaveTextContent(/7d cooldown/i)
      expect(opusBtn).toHaveTextContent('5h 25%')
      expect(opusBtn.innerHTML).toMatch(/text-(red|amber)-/)
    })

    it('shows Opus 5.5 and Sonnet 5.5 under Claude Google plan with effort memory and plain explanation', async () => {
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        claude: {
          default: 'claude-sonnet-5-6',
          models: [
            { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-opus-5-5-low', label: 'Opus 5.5 (Low)', tier: 'opus', accounts: ['google_plan'] },
            { id: 'claude-opus-5-5-medium', label: 'Opus 5.5 (Medium)', tier: 'opus', accounts: ['google_plan'] },
            { id: 'claude-opus-5-5-high', label: 'Opus 5.5 (High)', tier: 'opus', accounts: ['google_plan'] },
            { id: 'claude-sonnet-5-5-low', label: 'Sonnet 5.5 (Low)', tier: 'sonnet', accounts: ['google_plan'] },
            { id: 'claude-sonnet-5-5-high', label: 'Sonnet 5.5 (High)', tier: 'sonnet', accounts: ['google_plan'] },
          ],
          pathways: [
            { id: 'auto', label: 'Auto', connected: true },
            { id: 'claude_plan', label: 'Claude plan', connected: true },
            { id: 'google_plan', label: 'Google plan', connected: true },
            { id: 'api_key', label: 'API key', connected: false },
          ],
        },
      })

      const onSelectModel = vi.fn()
      const { rerender } = render(
        <ChatModelPicker
          provider="claude"
          selectedModelId="claude-opus-5-5-high"
          onSelectModel={onSelectModel}
          claudePathway="google_plan"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )

      const trigger = screen.getByTestId('chat-model-picker-trigger')
      await waitFor(() => expect(trigger).toHaveTextContent('Opus 5.5·High·Google plan'))

      fireEvent.click(trigger)
      expect(screen.getByTestId('chat-account-explanation')).toHaveTextContent(
        'Runs through Antigravity and uses your Google plan, not your Claude plan.',
      )
      expect(screen.queryByTestId('chat-model-option-claude-opus-5-6')).toBeNull()
      expect(screen.queryByTestId('claude-pathway-api_key')).toBeNull()

      // Choose Low effort for Opus 5.5
      fireEvent.click(screen.getByTestId('chat-model-option-claude-opus-5-5-low'))
      expect(onSelectModel).toHaveBeenCalledWith('claude-opus-5-5-low', 'opus')

      // Switch to Sonnet 5.5
      rerender(
        <ChatModelPicker
          provider="claude"
          selectedModelId="claude-opus-5-5-low"
          onSelectModel={onSelectModel}
          claudePathway="google_plan"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )
      fireEvent.click(screen.getByTestId('chat-model-group-claude-sonnet-5-5'))
      expect(onSelectModel).toHaveBeenLastCalledWith('claude-sonnet-5-5-high', 'sonnet')

      // Switch back to Opus 5.5: remembers Low effort!
      rerender(
        <ChatModelPicker
          provider="claude"
          selectedModelId="claude-sonnet-5-5-high"
          onSelectModel={onSelectModel}
          claudePathway="google_plan"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )
      fireEvent.click(screen.getByTestId('chat-model-group-claude-opus-5-5'))
      expect(onSelectModel).toHaveBeenLastCalledWith('claude-opus-5-5-low', 'opus')
    })

    it('renders as a bottom sheet with 44px tap targets on viewports narrower than 1024px', async () => {
      Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 390 })
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        gemini: {
          default: 'gemini-4-neon-high',
          models: [
            { id: 'gemini-4-neon-high', label: 'Gemini Neon (High)', tier: 'plan', accounts: ['antigravity'] },
            { id: 'gemini-4-neon-low', label: 'Gemini Neon (Low)', tier: 'plan', accounts: ['antigravity'] },
          ],
          pathways: [
            { id: 'auto', label: 'Auto', connected: true },
            { id: 'antigravity', label: 'Google plan', connected: true },
            { id: 'gemini_cli', label: 'Gemini CLI', connected: false },
            { id: 'api_key', label: 'API key', connected: false },
          ],
        },
      })

      render(
        <ChatModelPicker
          provider="gemini"
          selectedModelId="gemini-4-neon-high"
          onSelectModel={vi.fn()}
          claudePathway="auto"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
        />,
      )

      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      const sheet = await screen.findByTestId('chat-model-picker-popover')
      expect(sheet).toHaveAttribute('data-layout', 'bottom-sheet')
      expect(sheet.className).toContain('fixed')
      expect(sheet.className).toContain('bottom-0')
      expect(screen.getByTestId('chat-model-picker-backdrop')).toBeInTheDocument()
      expect(screen.getByTestId('gemini-pathway-auto').className).toContain('min-h-[44px]')
      expect(screen.getByTestId('chat-model-group-gemini-4-neon').className).toContain('min-h-[44px]')
      expect(screen.getByTestId('chat-model-option-gemini-4-neon-high').className).toContain('min-h-[44px]')
      expect(screen.getByTestId('connect-another-account-link').className).toContain('min-h-[44px]')
    })

    it('never persists model changes to localStorage or /settings when persistChoice is false', async () => {
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        claude: {
          default: 'claude-sonnet-5-6',
          models: [
            { id: 'claude-opus-5-5-low', label: 'Opus 5.5 (Low)', tier: 'opus', accounts: ['google_plan'] },
            { id: 'claude-opus-5-5-high', label: 'Opus 5.5 (High)', tier: 'opus', accounts: ['google_plan'] },
          ],
          pathways: [
            { id: 'auto', label: 'Auto', connected: true },
            { id: 'claude_plan', label: 'Claude plan', connected: true },
            { id: 'google_plan', label: 'Google plan', connected: true },
            { id: 'api_key', label: 'API key', connected: false },
          ],
        },
      })
      const onSelectModel = vi.fn()

      render(
        <ChatModelPicker
          provider="claude"
          selectedModelId="claude-opus-5-5-high"
          onSelectModel={onSelectModel}
          claudePathway="google_plan"
          onSelectClaudePathway={vi.fn()}
          geminiPathway="auto"
          onSelectGeminiPathway={vi.fn()}
          persistChoice={false}
        />,
      )

      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      const lowBtn = await screen.findByTestId('chat-model-option-claude-opus-5-5-low')
      fireEvent.click(lowBtn)

      expect(onSelectModel).toHaveBeenCalledWith('claude-opus-5-5-low', 'opus')
      expect(localStorage.getItem('youros_claude_model')).toBeNull()
      expect(api.patch).not.toHaveBeenCalled()
    })

    it('keeps Claude Auto aligned with server order (never shows Google plan models under Auto and explains accurately when Claude plan is disconnected)', async () => {
      // Case 1: Claude plan disconnected, Google plan connected, API key connected -> Auto uses API key, NOT Google plan.
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        claude: {
          default: 'claude-sonnet-5-6',
          models: [
            { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-opus-5-5-high', label: 'Opus 5.5 (High)', tier: 'opus', accounts: ['google_plan'] },
            { id: 'claude-sonnet-5-5-high', label: 'Sonnet 5.5 (High)', tier: 'sonnet', accounts: ['google_plan'] },
          ],
          pathways: [
            { id: 'auto', label: 'Auto', connected: true },
            { id: 'claude_plan', label: 'Claude plan', connected: false },
            { id: 'google_plan', label: 'Google plan', connected: true },
            { id: 'api_key', label: 'API key', connected: true },
          ],
        },
      })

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

      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await screen.findByTestId('chat-model-option-claude-sonnet-5-6')
      expect(screen.queryByTestId('chat-model-option-claude-opus-5-5-high')).toBeNull()
      expect(screen.queryByTestId('chat-model-group-claude-opus-5-5')).toBeNull()
      const explanation1 = screen.getByTestId('chat-account-explanation').textContent ?? ''
      expect(explanation1).toContain('Anthropic API key')
      expect(explanation1).not.toContain('Uses your Claude plan')
      expect(explanation1).not.toContain('\u2014')
      unmount()

      // Case 2: Only Google plan is connected (Claude plan + API key disconnected) -> Auto STILL never shows Google plan models.
      resetChatOptionsCacheForTests()
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        claude: {
          default: 'claude-sonnet-5-6',
          models: [
            { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-opus-5-5-high', label: 'Opus 5.5 (High)', tier: 'opus', accounts: ['google_plan'] },
          ],
          pathways: [
            { id: 'auto', label: 'Auto', connected: true },
            { id: 'claude_plan', label: 'Claude plan', connected: false },
            { id: 'google_plan', label: 'Google plan', connected: true },
            { id: 'api_key', label: 'API key', connected: false },
          ],
        },
      })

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

      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await screen.findByTestId('chat-model-option-claude-sonnet-5-6')
      expect(screen.queryByTestId('chat-model-option-claude-opus-5-5-high')).toBeNull()
      const explanation2 = screen.getByTestId('chat-account-explanation').textContent ?? ''
      expect(explanation2).not.toContain('Uses your Claude plan')
      expect(explanation2).toContain('Google plan')
      expect(explanation2).not.toContain('\u2014')
    })

    it('matches server no-surprise-billing rule for Claude Auto when Claude plan was seen and paid fallback is off', async () => {
      // Case 1: claude_plan disconnected, api_key connected, claude_plan_seen=true, auto_paid_fallback_allowed=false
      // Server stays on claude_plan and refuses to bill the API key, so Auto must warn instead of claiming API key.
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        claude: {
          default: 'claude-sonnet-5-6',
          claude_plan_seen: true,
          auto_paid_fallback_allowed: false,
          models: [
            { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-opus-5-5-high', label: 'Opus 5.5 (High)', tier: 'opus', accounts: ['google_plan'] },
          ],
          pathways: [
            { id: 'auto', label: 'Auto', connected: true },
            { id: 'claude_plan', label: 'Claude plan', connected: false },
            { id: 'google_plan', label: 'Google plan', connected: true },
            { id: 'api_key', label: 'API key', connected: true },
          ],
        },
      })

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

      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await screen.findByTestId('chat-model-option-claude-sonnet-5-6')
      expect(screen.queryByTestId('chat-model-option-claude-opus-5-5-high')).toBeNull()
      const warningEl = screen.getByTestId('chat-account-explanation')
      expect(warningEl).toHaveTextContent(
        'Claude plan is signed out. Sign in again, or pick Google plan or API key.',
      )
      expect(warningEl.textContent ?? '').not.toContain('Uses your Anthropic API key')
      expect(warningEl.textContent ?? '').not.toContain('\u2014')
      expect(warningEl.className).toContain('text-amber-700')
      unmount()

      // Case 2: Same disconnected Claude plan, but auto_paid_fallback_allowed=true -> server falls back to API key.
      resetChatOptionsCacheForTests()
      mockFetchOk({
        ...MOCK_CHAT_OPTIONS,
        claude: {
          default: 'claude-sonnet-5-6',
          claude_plan_seen: true,
          auto_paid_fallback_allowed: true,
          models: [
            { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
            { id: 'claude-opus-5-5-high', label: 'Opus 5.5 (High)', tier: 'opus', accounts: ['google_plan'] },
          ],
          pathways: [
            { id: 'auto', label: 'Auto', connected: true },
            { id: 'claude_plan', label: 'Claude plan', connected: false },
            { id: 'google_plan', label: 'Google plan', connected: true },
            { id: 'api_key', label: 'API key', connected: true },
          ],
        },
      })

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

      fireEvent.click(screen.getByTestId('chat-model-picker-trigger'))
      await screen.findByTestId('chat-model-option-claude-sonnet-5-6')
      const fallbackEl = screen.getByTestId('chat-account-explanation')
      expect(fallbackEl).toHaveTextContent(
        'Uses your Anthropic API key because your Claude plan is not connected.',
      )
      expect(fallbackEl.textContent ?? '').not.toContain('\u2014')
    })
  })
})
