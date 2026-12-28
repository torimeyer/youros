import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import CostTracking from './CostTracking'
import { shortModelName, getQuotaBarColor } from './usage/usageFormatters'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
  },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

import { api } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)

const mockHonestCostData = {
  total_budget: 0,
  total_cost_usd: 16.75,
  total_input_tokens: 250000,
  total_output_tokens: 80000,
  event_count: 4,
  agent_count: 1,
  billing_buckets: {
    plan_tokens: 450000,
    plan_runs: 3,
    api_spend_usd: 1.75,
    api_runs: 1,
    estimated_api_equivalent_usd: 15.0,
    estimated_runs: 1,
    unavailable_runs: 2,
  },
  by_model: [
    {
      model: 'codex-subscription',
      count: 2,
      total_budget: 0,
      input_tokens: 150000,
      output_tokens: 30000,
      billing_kind: 'plan',
    },
    {
      model: 'gpt-5-codex',
      count: 1,
      total_budget: 0,
      input_tokens: 50000,
      output_tokens: 10000,
      billing_kind: 'api',
    },
    {
      model: 'claude-sonnet-4-6',
      count: 1,
      total_budget: 0,
      input_tokens: 50000,
      output_tokens: 40000,
      billing_kind: 'estimate',
    },
    {
      model: 'custom-local-model',
      count: 1,
      total_budget: 0,
      input_tokens: 0,
      output_tokens: 0,
      billing_kind: 'unavailable',
    },
  ],
  by_date: [
    { date: '2026-06-01', count: 4, total_budget: 0, input_tokens: 250000, output_tokens: 80000 },
  ],
  by_type: [],
  agents: [
    {
      name: 'plan-session',
      event: 'chat.completion',
      model: 'codex-subscription',
      budget: 0,
      input_tokens: 150000,
      output_tokens: 30000,
      timestamp: '2026-06-01T10:00:00Z',
      message_count: 2,
      billing_kind: 'plan',
    },
    {
      name: 'api-session',
      event: 'chat.completion',
      model: 'gpt-5-codex',
      budget: 0,
      input_tokens: 50000,
      output_tokens: 10000,
      timestamp: '2026-06-01T10:15:00Z',
      message_count: 1,
      billing_kind: 'api',
    },
  ],
  period: 'week',
}

const mockThreeProviderUsage = {
  allow_paid_fallback: false,
  claude: {
    auth_source: 'subscription',
    billing_kind: 'plan',
    messages_today: 8,
    tokens_today: 9600,
    total_messages: 30,
    recent_daily: [
      { date: '2026-05-28', messages: 4, input_tokens: 20000, output_tokens: 4000 },
      { date: '2026-05-29', messages: 7, input_tokens: 30000, output_tokens: 6000 },
      { date: '2026-05-30', messages: 6, input_tokens: 25000, output_tokens: 5000 },
      { date: '2026-05-31', messages: 8, input_tokens: 15000, output_tokens: 3000 },
      { date: '2026-06-01', messages: 10, input_tokens: 10000, output_tokens: 2000 },
    ],
    session_tokens: {},
    quota_available: false,
    quota_note: 'Subscription quota not available without Anthropic account API auth.',
  },
  gemini: {
    auth_source: 'gemini_cli',
    billing_kind: 'plan',
    messages_today: 3,
    tokens_today: 4200,
    total_messages: 11,
    recent_daily: [
      { date: '2026-05-28', messages: 1, input_tokens: 2000, output_tokens: 500 },
      { date: '2026-05-29', messages: 2, input_tokens: 3000, output_tokens: 600 },
      { date: '2026-05-30', messages: 0, input_tokens: 0, output_tokens: 0 },
      { date: '2026-05-31', messages: 2, input_tokens: 3000, output_tokens: 600 },
      { date: '2026-06-01', messages: 3, input_tokens: 3200, output_tokens: 1000 },
    ],
    quota_available: false,
    quota_note: 'Gemini CLI has no native quota command. Usage sourced from local audit log.',
  },
  codex: {
    auth_source: 'codex_cli',
    billing_kind: 'plan',
    messages_today: 5,
    tokens_today: 12500,
    total_messages: 19,
    recent_daily: [
      { date: '2026-05-28', messages: 2, input_tokens: 4000, output_tokens: 1000 },
      { date: '2026-05-29', messages: 3, input_tokens: 5000, output_tokens: 1200 },
      { date: '2026-05-30', messages: 4, input_tokens: 6000, output_tokens: 1500 },
      { date: '2026-05-31', messages: 5, input_tokens: 8000, output_tokens: 2000 },
      { date: '2026-06-01', messages: 5, input_tokens: 10000, output_tokens: 2500 },
    ],
    quota_available: false,
    quota_note: 'Codex CLI has no native quota command. Usage comes from your local activity log.',
  },
}

function renderCostTracking() {
  return render(
    <MemoryRouter>
      <CostTracking />
    </MemoryRouter>
  )
}

describe('Usage page billing display', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useAppStore.setState({ chatOpen: false, osName: 'yourOS', darkMode: true })
    mockedApiGet.mockImplementation((path: string) => {
      if (path.startsWith('/costs/savings')) return Promise.resolve({ available: false })
      if (path.startsWith('/costs')) return Promise.resolve(mockHonestCostData)
      if (path === '/usage') return Promise.resolve(mockThreeProviderUsage)
      return Promise.resolve({})
    })
  })

  afterEach(() => {
    localStorage.clear()
  })

  it('separates billing methods from cost estimates and never shows plan use as dollars spent', async () => {
    renderCostTracking()

    await waitFor(() => {
      expect(screen.getByTestId('billing-buckets-card')).toBeInTheDocument()
    })

    const planTile = screen.getByTestId('billing-bucket-plan')
    const apiTile = screen.getByTestId('billing-bucket-api')
    const estimateTile = screen.getByTestId('billing-bucket-estimate')
    const unavailableTile = screen.getByTestId('billing-bucket-unavailable')

    expect(planTile).toHaveTextContent('Included in subscription')
    expect(planTile).toHaveTextContent('450K')
    // Plan usage must NEVER be presented as dollars spent
    expect(planTile.textContent).not.toMatch(/\$\d/)

    expect(apiTile).toHaveTextContent('Metered API usage')
    expect(screen.getByTestId('estimated-api-charges-card')).toHaveTextContent('$1.75')

    expect(estimateTile).toHaveTextContent('Subscription API equivalent')
    expect(estimateTile).toHaveTextContent('$15.00')
    expect(estimateTile).toHaveTextContent('not billed to you')

    expect(unavailableTile).toHaveTextContent('Unknown billing method')
    expect(unavailableTile).toHaveTextContent('2')
  })

  it('renders plain-English billing badges in the provider and model list', async () => {
    renderCostTracking()

    await waitFor(() => {
      expect(screen.getByText('Usage by provider and model')).toBeInTheDocument()
    })

    expect(screen.getAllByText('Included in plan').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('API spend').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('Estimated').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('Not available').length).toBeGreaterThanOrEqual(1)
  })

  it('renders Claude, Gemini, and Codex cards on Plans and Quotas with no dollar amounts', async () => {
    renderCostTracking()

    await waitFor(() => expect(screen.getByTestId('tab-plans')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('tab-plans'))

    await waitFor(() => {
      expect(screen.getByTestId('provider-card-claude')).toBeInTheDocument()
      expect(screen.getByTestId('provider-card-gemini')).toBeInTheDocument()
      expect(screen.getByTestId('provider-card-codex')).toBeInTheDocument()
    })

    const codexCard = screen.getByTestId('provider-card-codex')
    expect(codexCard).toHaveTextContent('5')
    expect(codexCard).toHaveTextContent('Included in plan')
    expect(codexCard.textContent).not.toMatch(/\$\d/)

    const claudeCard = screen.getByTestId('provider-card-claude')
    expect(claudeCard).toHaveTextContent('Included in plan')
    expect(claudeCard.textContent).not.toMatch(/\$\d/)

    const geminiCard = screen.getByTestId('provider-card-gemini')
    expect(geminiCard).toHaveTextContent('Included in plan')
    expect(geminiCard.textContent).not.toMatch(/\$\d/)
  })

  it('leads with estimated extra usage charges and tucks the hypothetical API equivalent inside the expandable breakdown', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path.startsWith('/costs/savings')) return Promise.resolve({ available: false })
      if (path.startsWith('/costs')) {
        return Promise.resolve({
          ...mockHonestCostData,
          billing_breakdown: {
            subscription_tokens: 950_000,
            subscription_requests: 20,
            subscription_pct: 100,
            metered_api_tokens: 0,
            metered_api_requests: 0,
            metered_api_pct: 0,
            unknown_tokens: 0,
            unknown_requests: 0,
            unknown_pct: 0,
          },
          cost_estimates: {
            estimated_api_charges_usd: 0,
            priced_metered_requests: 0,
            unpriced_metered_requests: 0,
            subscription_api_equivalent_usd: 581.85,
            priced_subscription_requests: 20,
            unpriced_subscription_requests: 0,
            pricing_version: '2026-06',
            pricing_verified_date: '2026-06-01',
          },
        })
      }
      if (path === '/usage') return Promise.resolve(mockThreeProviderUsage)
      return Promise.resolve({})
    })

    renderCostTracking()

    const headline = await screen.findByTestId('extra-usage-charges-summary')
    expect(headline).toHaveTextContent('Estimated extra usage charges')
    expect(screen.getByTestId('extra-usage-charges-amount')).toHaveTextContent('$0.00')
    await waitFor(() => {
      expect(screen.getByTestId('billing-calm-status')).toHaveTextContent('Automatic paid fallback is off.')
    })
    expect(screen.getByTestId('billing-calm-status')).toHaveTextContent(
      '100% of requests are covered by your flat-rate subscription.'
    )
    // Hypothetical $581.85 figure must NOT appear in the top-level summary headline
    expect(headline.textContent).not.toContain('581.85')

    // Detailed billing breakdown is collapsed by default
    const disclosure = screen.getByTestId('billing-details-disclosure') as HTMLDetailsElement
    expect(disclosure.open).toBe(false)
    expect(screen.getByTestId('billing-details-toggle')).toHaveTextContent(
      'View detailed billing breakdown'
    )

    // Expanding reveals the clearly labeled hypothetical comparison
    fireEvent.click(screen.getByTestId('billing-details-toggle'))
    const estimateTile = screen.getByTestId('billing-bucket-estimate')
    expect(estimateTile).toHaveTextContent('Hypothetical pay-as-you-go comparison')
    expect(estimateTile).toHaveTextContent('~$581.85')
    expect(estimateTile).toHaveTextContent('not billed to you')
  })

  it('maps quota usage percentages to the urgency color scale', () => {
    expect(getQuotaBarColor(0)).toContain('bg-blue-600')
    expect(getQuotaBarColor(69)).toContain('bg-blue-600')
    expect(getQuotaBarColor(70)).toContain('bg-amber-500')
    expect(getQuotaBarColor(89)).toContain('bg-amber-500')
    expect(getQuotaBarColor(90)).toContain('bg-orange-500')
    expect(getQuotaBarColor(99)).toContain('bg-orange-500')
    expect(getQuotaBarColor(100)).toContain('bg-red-600')
    expect(getQuotaBarColor(null)).toContain('bg-slate-400')
    expect(getQuotaBarColor(undefined)).toContain('bg-slate-400')
  })

  it('formats Codex and plan model names cleanly in plain English', () => {
    expect(shortModelName('gpt-5-codex')).toBe('GPT-5 Codex')
    expect(shortModelName('codex-subscription')).toBe('Codex (Plan)')
    expect(shortModelName('chatgpt-plan')).toBe('ChatGPT Plan')
    expect(shortModelName('codex-cli')).toBe('Codex CLI')
    expect(shortModelName('codex-mini-latest')).toBe('Codex Mini')
    expect(shortModelName('o3-mini')).toBe('o3 Mini')
    expect(shortModelName('o4-mini')).toBe('o4 Mini')
    expect(shortModelName('claude-code-subscription')).toBe('Claude Code (Plan)')
    expect(shortModelName('antigravity')).toBe('Antigravity (Plan)')
    expect(shortModelName('claude-sonnet-4-5-20250929')).toBe('Sonnet 4.5')
    expect(shortModelName('gemini-2.5-flash')).toBe('Gemini 2.5 Flash')
  })
})
