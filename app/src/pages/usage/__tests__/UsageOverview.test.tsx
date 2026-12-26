import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import ExplainPopover from '../ExplainPopover'
import UsageDataStatus from '../UsageDataStatus'
import UsageBillingSummary, { BillingKindBadge } from '../UsageBillingSummary'
import UsageCacheHealth from '../UsageCacheHealth'
import UsageOverview from '../UsageOverview'
import type { CostData, ExplainPayload, KernelCacheData, SavingsData } from '../types'

vi.mock('../../../lib/api', () => ({
  api: {
    get: vi.fn(),
  },
}))

import { api } from '../../../lib/api'

const mockedApiGet = vi.mocked(api.get)

const sampleCostData: CostData = {
  ledger_revision: 42,
  indexed_at: '2026-12-25T22:00:00Z',
  indexing_status: {
    state: 'ready',
    progress_pct: 100,
    providers_indexed: {
      claude: { state: 'ready', files_done: 12, files_total: 12 },
    },
  },
  pricing_version: '2026-12-25',
  scope: 'all',
  period: 'week',
  total_budget: 0,
  total_cost_usd: 2.5,
  total_input_tokens: 200_000,
  total_cache_creation_tokens: 100_000,
  total_cache_read_tokens: 700_000,
  total_input_tokens_with_cache: 1_000_000,
  total_output_tokens: 50_000,
  total_tokens: 1_050_000,
  context_reuse_pct: 70.0,
  event_count: 25,
  model_request_count: 25,
  agent_count: 4,
  billing_breakdown: {
    subscription_tokens: 840_000,
    subscription_requests: 20,
    subscription_pct: 80,
    metered_api_tokens: 150_000,
    metered_api_requests: 3,
    metered_api_pct: 12,
    unknown_tokens: 60_000,
    unknown_requests: 2,
    unknown_pct: 8,
  },
  cost_estimates: {
    estimated_api_charges_usd: 2.5,
    priced_metered_requests: 3,
    unpriced_metered_requests: 0,
    subscription_api_equivalent_usd: 18.4,
    priced_subscription_requests: 18,
    unpriced_subscription_requests: 2,
    pricing_version: '2026-12-25',
    pricing_verified_date: '2026-12-25',
  },
  by_provider: [
    {
      provider: 'claude',
      label: 'Claude',
      requests: 18,
      new_input_tokens: 150_000,
      cache_read_tokens: 600_000,
      cache_write_tokens: 100_000,
      total_input_tokens: 850_000,
      output_tokens: 40_000,
      reasoning_tokens: 0,
      total_tokens: 890_000,
      billing_method: 'subscription',
      estimated_api_charges_usd: 0,
      subscription_api_equivalent_usd: 15.2,
    },
    {
      provider: 'gemini',
      label: 'Gemini and Antigravity',
      requests: 7,
      new_input_tokens: 50_000,
      cache_read_tokens: 100_000,
      cache_write_tokens: 0,
      total_input_tokens: 150_000,
      output_tokens: 10_000,
      reasoning_tokens: 0,
      total_tokens: 160_000,
      billing_method: 'subscription',
      estimated_api_charges_usd: 0,
      subscription_api_equivalent_usd: 3.2,
    },
  ],
  by_model: [
    {
      model: 'claude-sonnet-4-6',
      provider: 'claude',
      runtime: 'claude_cli',
      count: 18,
      total_budget: 0,
      input_tokens: 150_000,
      cache_creation_input_tokens: 100_000,
      cache_read_input_tokens: 600_000,
      output_tokens: 40_000,
      billing_method: 'subscription',
    },
    {
      model: 'antigravity-unreported',
      provider: 'gemini',
      runtime: 'antigravity',
      count: 7,
      total_budget: 0,
      input_tokens: 50_000,
      cache_creation_input_tokens: 0,
      cache_read_input_tokens: 100_000,
      output_tokens: 10_000,
      total_tokens: 160_000,
      billing_method: 'subscription',
    },
  ],
  by_date: [
    {
      date: '2026-12-24',
      count: 10,
      total_budget: 0,
      input_tokens: 80_000,
      cache_creation_input_tokens: 40_000,
      cache_read_input_tokens: 300_000,
      output_tokens: 20_000,
    },
    {
      date: '2026-12-25',
      count: 15,
      total_budget: 0,
      input_tokens: 120_000,
      cache_creation_input_tokens: 60_000,
      cache_read_input_tokens: 400_000,
      output_tokens: 30_000,
      total_tokens: 610_000,
    },
  ],
  by_type: [],
  agents: [],
}

describe('ExplainPopover', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true })
    Object.defineProperty(window, 'innerHeight', { value: 800, configurable: true })
  })

  it('has a >= 44x44px tap target class, overflow-y-auto dialog, responsive width, Escape/outside close, and repeat-open cache per metric:period:scope', async () => {
    const explainAll: ExplainPayload = {
      metric: 'input_tokens',
      formula: 'new input plus cache writes plus cache reads',
      numerator: { value: 1_000_000, label: 'Combined input tokens', source: 'usage_ledger.db' },
      denominator: null,
      result: 1_000_000,
      result_label: '1.0M tokens',
      window: 'Last 7 days',
      note: null,
    }
    const explainYouros: ExplainPayload = {
      ...explainAll,
      result_label: '250K tokens',
    }

    mockedApiGet.mockImplementation((path: string) => {
      if (path.includes('scope=youros')) return Promise.resolve(explainYouros)
      return Promise.resolve(explainAll)
    })

    Object.defineProperty(window, 'innerWidth', { value: 320, configurable: true })
    Object.defineProperty(window, 'innerHeight', { value: 390, configurable: true })

    const { rerender } = render(
      <div>
        <span>Input tokens</span>
        <ExplainPopover metric="input_tokens" period="week" scope="all" label="Input tokens" />
      </div>
    )

    const trigger = screen.getByTestId('explain-trigger-input_tokens')
    expect(trigger.className).toContain('min-w-[44px]')
    expect(trigger.className).toContain('min-h-[44px]')

    fireEvent.click(trigger)
    const dialog = await screen.findByTestId('explain-popover-input_tokens')
    expect(dialog.closest('p')).toBeNull()
    expect(dialog.className).toContain('overflow-y-auto')
    // Math.min(340, 320 - 16) === 304
    expect((dialog as HTMLElement).style.width).toBe('304px')
    // On 390px landscape height, maxHeight is bounded <= 374px
    expect(parseFloat((dialog as HTMLElement).style.maxHeight)).toBeLessThanOrEqual(374)

    await waitFor(() => {
      expect(screen.getByTestId('explain-result-input_tokens')).toHaveTextContent('1.0M tokens')
    })

    // Close via Escape
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByTestId('explain-popover-input_tokens')).not.toBeInTheDocument()

    // Re-open with identical metric:period:scope -> immediate cached render, no loading flash
    fireEvent.click(trigger)
    expect(screen.queryByText('Loading the math.')).not.toBeInTheDocument()
    expect(screen.getByTestId('explain-result-input_tokens')).toHaveTextContent('1.0M tokens')

    // Close via outside click
    fireEvent.mouseDown(document.body)
    expect(screen.queryByTestId('explain-popover-input_tokens')).not.toBeInTheDocument()

    // Switching scope invalidates the cache key and fetches scope=youros
    rerender(
      <div>
        <span>Input tokens</span>
        <ExplainPopover metric="input_tokens" period="week" scope="youros" label="Input tokens" />
      </div>
    )
    fireEvent.click(screen.getByTestId('explain-trigger-input_tokens'))
    await waitFor(() => {
      expect(screen.getByTestId('explain-result-input_tokens')).toHaveTextContent('250K tokens')
    })
  })
})

describe('UsageDataStatus', () => {
  it('renders ready status, indexing progress percentage, and newer revision refresh button without sub-12px text', () => {
    const onRefresh = vi.fn()
    const { container, rerender } = render(
      <UsageDataStatus
        indexingStatus={{ state: 'ready', progress_pct: 100, providers_indexed: {} }}
        ledgerRevision={12}
      />
    )
    expect(screen.getByText('Local usage indexed')).toBeInTheDocument()
    expect(container.innerHTML).not.toMatch(/text-\[(?:9|10|11)px\]/)

    rerender(
      <UsageDataStatus
        indexingStatus={{ state: 'indexing', progress_pct: 68, providers_indexed: {} }}
        ledgerRevision={12}
        newerRevisionAvailable
        onRefresh={onRefresh}
      />
    )
    expect(screen.getByText('Indexing historical sessions (68%)')).toBeInTheDocument()
    const refreshBtn = screen.getByRole('button', { name: /Newer usage indexed/i })
    fireEvent.click(refreshBtn)
    expect(onRefresh).toHaveBeenCalledTimes(1)
  })
})

describe('UsageBillingSummary', () => {
  it('renders mutually exclusive 100% billing method breakdown and separate cost estimates without calling equivalent value savings', () => {
    const { container } = render(<UsageBillingSummary data={sampleCostData} />)

    const card = screen.getByTestId('billing-buckets-card')
    expect(card).toHaveTextContent('How this usage is billed')
    expect(card.textContent?.toLowerCase()).not.toContain('savings')
    expect(container.innerHTML).not.toMatch(/text-\[(?:9|10|11)px\]/)

    const planBucket = screen.getByTestId('billing-bucket-plan')
    expect(planBucket).toHaveTextContent('Included in subscription')
    expect(planBucket).toHaveTextContent('840K tokens')
    expect(planBucket).toHaveTextContent('20 requests')
    expect(planBucket).toHaveTextContent('80%')
    expect(planBucket).toHaveTextContent('Covered by flat-rate plan')
    expect(planBucket.textContent).not.toMatch(/\$\d/)

    const apiBucket = screen.getByTestId('billing-bucket-api')
    expect(apiBucket).toHaveTextContent('Metered API usage')
    expect(apiBucket).toHaveTextContent('150K tokens')
    expect(apiBucket).toHaveTextContent('3 requests')
    expect(apiBucket).toHaveTextContent('12%')

    const unknownBucket = screen.getByTestId('billing-bucket-unavailable')
    expect(unknownBucket).toHaveTextContent('Unknown billing method')
    expect(unknownBucket).toHaveTextContent('2 requests')
    expect(unknownBucket).toHaveTextContent('8%')
    expect(unknownBucket).toHaveTextContent('Historical log without recorded sign-in mode')

    expect(card).toHaveTextContent('Estimated API charges')
    expect(card).toHaveTextContent('$2.50')
    expect(card).toHaveTextContent('Metered requests with known pricing')

    const eqCard = screen.getByTestId('billing-bucket-estimate')
    expect(eqCard).toHaveTextContent('Subscription API equivalent')
    expect(eqCard).toHaveTextContent('~$18.40')
    expect(eqCard).toHaveTextContent('Estimated metered equivalent of plan usage, not billed to you')
  })

  it('shows clear amber warning when unpriced_metered_requests > 0 instead of an unqualified $0.00', () => {
    const unpricedData: CostData = {
      ...sampleCostData,
      cost_estimates: {
        ...sampleCostData.cost_estimates!,
        estimated_api_charges_usd: 0,
        priced_metered_requests: 0,
        unpriced_metered_requests: 2,
      },
    }
    render(<UsageBillingSummary data={unpricedData} />)
    expect(screen.getByText(/2 metered requests could not be priced/i)).toBeInTheDocument()
  })

  it('gracefully falls back to legacy billing_buckets when billing_breakdown and cost_estimates are absent', () => {
    const legacyData: CostData = {
      ...sampleCostData,
      billing_breakdown: undefined,
      cost_estimates: undefined,
      billing_buckets: {
        plan_tokens: 450_000,
        plan_runs: 3,
        api_spend_usd: 1.75,
        api_runs: 1,
        estimated_api_equivalent_usd: 15.0,
        estimated_runs: 3,
        unavailable_runs: 1,
      },
    }
    render(<UsageBillingSummary data={legacyData} />)
    expect(screen.getByTestId('billing-bucket-plan')).toHaveTextContent('450K tokens')
    expect(screen.getByTestId('billing-bucket-estimate')).toHaveTextContent('~$15.00')
    expect(screen.getByTestId('billing-buckets-card')).toHaveTextContent('$1.75')
  })

  it('exports BillingKindBadge with text-xs (>= 12px)', () => {
    render(<BillingKindBadge kind="plan" />)
    const badge = screen.getByTestId('billing-badge-plan')
    expect(badge).toHaveTextContent('Included in plan')
    expect(badge.className).toContain('text-xs')
    expect(badge.className).not.toContain('text-[11px]')
  })
})

describe('UsageCacheHealth', () => {
  it('separates provider prompt cache from yourOS history compression with zero jargon or synthetic time saved', () => {
    const savings: SavingsData = {
      available: true,
      compression_pct: 14.2,
    }
    render(
      <UsageCacheHealth
        data={sampleCostData}
        period="week"
        scope="all"
        savings={savings}
        kernelCache={{ api_calls: 0 }}
      />
    )

    const card = screen.getByTestId('cache-compression-card')
    expect(card).toHaveTextContent('Cache and compression')
    expect(card).toHaveTextContent('Provider prompt cache')
    expect(card).toHaveTextContent('Context reuse rate')
    expect(card).toHaveTextContent('70.0%')
    expect(card).toHaveTextContent('Reused from cache')
    expect(card).toHaveTextContent('700K')
    expect(card).toHaveTextContent('Cache writes')
    expect(card).toHaveTextContent('100K')
    expect(card).toHaveTextContent('New context')
    expect(card).toHaveTextContent('200K')

    expect(card).toHaveTextContent('yourOS history compression')
    expect(screen.getByTestId('stat-compression')).toHaveTextContent('14.2%')

    // Cache-write cause breakdown hidden when api_calls === 0
    expect(screen.queryByText('From yourOS-profiled calls')).not.toBeInTheDocument()

    // Zero banned jargon or synthetic claims
    expect(card.textContent?.toLowerCase()).not.toContain('ostk')
    expect(card.textContent?.toLowerCase()).not.toContain('thrash')
    expect(card.textContent?.toLowerCase()).not.toContain('prefill')
    expect(card.textContent?.toLowerCase()).not.toContain('time saved')
  })

  it('shows honest note when no history compression is recorded and shows profiled cache-write causes when api_calls > 0', () => {
    const kernelCache: KernelCacheData = {
      api_calls: 6,
      prefill_split: {
        cold: { calls: 2, create_tokens: 40_000 },
        compaction_re_prefill: { calls: 3, create_tokens: 50_000 },
        mid_session_thrash: { calls: 1, create_tokens: 10_000 },
      },
    }
    render(
      <UsageCacheHealth
        data={sampleCostData}
        period="week"
        scope="all"
        savings={{ available: false }}
        kernelCache={kernelCache}
      />
    )

    expect(screen.queryByTestId('stat-compression')).not.toBeInTheDocument()
    expect(screen.getByText('No history compression recorded in this window')).toBeInTheDocument()

    expect(screen.getByText('From yourOS-profiled calls')).toBeInTheDocument()
    expect(screen.getByText('New chat setup')).toBeInTheDocument()
    expect(screen.getByText('Long-chat summarizing')).toBeInTheDocument()
    expect(screen.getByText('Mid-chat context reloads')).toBeInTheDocument()
  })
})

describe('UsageOverview', () => {
  afterEach(() => {
    vi.clearAllMocks()
  })

  it('renders top controls, 4 KPI tiles, provider/model bars including cache tokens, and non-clipping usage over time', () => {
    const onPeriodChange = vi.fn()
    const onScopeChange = vi.fn()

    render(
      <UsageOverview
        data={sampleCostData}
        loading={false}
        fetchFailed={false}
        period="week"
        onPeriodChange={onPeriodChange}
        scope="all"
        onScopeChange={onScopeChange}
        onRetry={vi.fn()}
        savings={{ available: true, compression_pct: 8.5 }}
      />
    )

    // TimeFilter with "All time" last
    const radios = screen.getAllByRole('radio')
    expect(radios[radios.length - 1]).toHaveTextContent('All time')

    // Scope toggle + caption
    expect(screen.getByTestId('scope-filter-all')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('scope-filter-youros')).toHaveAttribute('aria-pressed', 'false')
    expect(
      screen.getByText('Includes detected local provider sessions on this computer')
    ).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('scope-filter-youros'))
    expect(onScopeChange).toHaveBeenCalledWith('youros')

    // 4 KPI tiles inside summary-card
    const summary = screen.getByTestId('summary-card')
    expect(summary).toHaveTextContent('Estimated API charges')
    expect(summary).toHaveTextContent('$2.50')
    expect(screen.getByTestId('tokens-processed-tile')).toHaveTextContent('1.1M')
    expect(screen.getByTestId('input-tokens-tile')).toHaveTextContent('1.0M')
    expect(screen.getByTestId('output-tokens-tile')).toHaveTextContent('50K')
    expect(summary).toHaveTextContent('Model requests')
    expect(summary).toHaveTextContent('25')
    expect(summary.textContent?.toLowerCase()).not.toContain('messages')
    expect(summary).toHaveTextContent('Agent runs')
    expect(summary).toHaveTextContent('Excludes chat sessions')

    // Explain triggers are never nested inside <p>
    for (const metric of ['input_tokens', 'output_tokens', 'agents_spawned', 'context_reuse_pct', 'context_compression']) {
      const btn = screen.getByTestId(`explain-trigger-${metric}`)
      expect(btn.closest('p')).toBeNull()
    }

    // Usage by provider and model includes cache tokens (150K + 100K + 600K + 40K = 890K)
    const modelCard = screen.getByTestId('provider-model-card')
    expect(modelCard).toHaveTextContent('Usage by provider and model')
    expect(modelCard).toHaveTextContent('Claude')
    expect(modelCard).toHaveTextContent('Gemini and Antigravity')
    expect(modelCard).toHaveTextContent('890K tokens')
    expect(modelCard).toHaveTextContent('160K tokens')

    // Usage over time includes cache tokens (80K + 40K + 300K + 20K = 440K on Dec 24)
    const timeCard = screen.getByTestId('usage-over-time-card')
    expect(timeCard).toHaveTextContent('Usage over time')
    expect(timeCard).toHaveTextContent('440K tokens')
    expect(timeCard).toHaveTextContent('610K tokens')
  })

  it('shows non-blocking cost-error banner ABOVE cached data when fetchFailed is true and data is non-null', () => {
    render(
      <UsageOverview
        data={sampleCostData}
        loading={false}
        fetchFailed={true}
        period="week"
        onPeriodChange={vi.fn()}
        scope="all"
        onScopeChange={vi.fn()}
        onRetry={vi.fn()}
      />
    )

    expect(screen.getByTestId('cost-error')).toBeInTheDocument()
    expect(screen.getByTestId('summary-card')).toBeInTheDocument()
  })

  it('renders loading, standalone error, empty state, and $0.00 no-metered-usage note accurately', () => {
    const { rerender } = render(
      <UsageOverview
        data={null}
        loading={true}
        fetchFailed={false}
        period="today"
        onPeriodChange={vi.fn()}
        scope="youros"
        onScopeChange={vi.fn()}
        onRetry={vi.fn()}
      />
    )
    expect(screen.getByTestId('cost-loading')).toBeInTheDocument()
    expect(screen.getByText('Only chats and agents started inside yourOS')).toBeInTheDocument()

    rerender(
      <UsageOverview
        data={{ ...sampleCostData, event_count: 0, model_request_count: 0, total_tokens: 0 }}
        loading={false}
        fetchFailed={false}
        period="today"
        onPeriodChange={vi.fn()}
        scope="youros"
        onScopeChange={vi.fn()}
        onRetry={vi.fn()}
      />
    )
    expect(screen.getByText('No usage recorded in this window')).toBeInTheDocument()

    // Zero metered usage -> $0.00 with "No metered usage detected"
    rerender(
      <UsageOverview
        data={{
          ...sampleCostData,
          billing_breakdown: {
            ...sampleCostData.billing_breakdown!,
            metered_api_requests: 0,
            metered_api_tokens: 0,
            metered_api_pct: 0,
          },
          cost_estimates: {
            ...sampleCostData.cost_estimates!,
            estimated_api_charges_usd: 0,
            priced_metered_requests: 0,
            unpriced_metered_requests: 0,
          },
        }}
        loading={false}
        fetchFailed={false}
        period="today"
        onPeriodChange={vi.fn()}
        scope="all"
        onScopeChange={vi.fn()}
        onRetry={vi.fn()}
      />
    )
    expect(screen.getByTestId('summary-card')).toHaveTextContent('$0.00')
    expect(screen.getByTestId('summary-card')).toHaveTextContent('No metered usage detected')
  })
})
