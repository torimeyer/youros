import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import CostTracking from './CostTracking'
import { useAppStore } from '../stores/app'
import type { CostData, UsageProvidersResponse } from './usage/types'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

// jsdom does not provide window.matchMedia.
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

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)

function costData(overrides: Partial<CostData> = {}): CostData {
  return {
    ledger_revision: 10,
    indexing_status: { state: 'ready', progress_pct: 100, providers_indexed: {} },
    period: 'week',
    scope: 'all',
    total_budget: 0,
    total_input_tokens: 20_000,
    total_input_tokens_with_cache: 900_000,
    total_output_tokens: 100_000,
    total_cache_read_tokens: 850_000,
    total_cache_creation_tokens: 30_000,
    event_count: 9,
    model_request_count: 7,
    agent_count: 2,
    by_provider: [],
    by_model: [
      {
        model: 'claude-opus-5-6',
        provider: 'claude',
        count: 9,
        requests: 7,
        total_budget: 0,
        input_tokens: 20_000,
        output_tokens: 100_000,
        total_tokens: 1_000_000,
        billing_kind: 'plan',
        billing_method: 'subscription',
      },
      {
        model: 'launch-only-model',
        count: 2,
        requests: 0,
        total_budget: 0,
        input_tokens: 0,
        output_tokens: 0,
        total_tokens: 0,
        billing_kind: 'unavailable',
      },
    ],
    by_date: [
      { date: '2026-12-24', count: 9, requests: 7, total_budget: 0, input_tokens: 0, output_tokens: 0, total_tokens: 1_000_000 },
    ],
    by_type: [],
    by_project: [],
    by_journey: [],
    agents: [
      {
        id: 'row-1',
        name: 'torios session',
        event: 'chat.completion',
        provider: 'claude',
        origin: 'external',
        model: 'claude-opus-5-6',
        budget: 0,
        input_tokens: 20_000,
        output_tokens: 100_000,
        total_tokens: 1_000_000,
        timestamp: '2026-12-24T18:00:00Z',
        message_count: 7,
      },
    ],
    local_sources: { claude_history: true, codex_history: true, gemini_history: true },
    ...overrides,
  }
}

function plansData(overrides: Partial<UsageProvidersResponse> = {}): UsageProvidersResponse {
  const provider = {
    auth_source: 'subscription',
    connection_state: 'ready' as const,
    billing_kind: 'plan' as const,
    messages_today: 3,
    tokens_today: 1200,
    total_messages: 9,
    recent_daily: [],
    quota_available: false,
    quota_note: '',
  }
  return {
    ledger_revision: 10,
    allow_paid_fallback: false,
    claude: provider,
    gemini: provider,
    codex: provider,
    ...overrides,
  }
}

type Route = (path: string) => unknown

/** Answer each path from `costs` or `plans`; everything else is empty. */
function serve(costs: Route = () => costData(), plans: Route = () => plansData()) {
  mockedGet.mockImplementation((async (path: string) => {
    if (path.startsWith('/costs?')) return costs(path)
    if (path.startsWith('/costs/savings')) return { available: true, compression_pct: 12.5 }
    if (path.startsWith('/costs/kernel-cache')) return {}
    if (path.startsWith('/usage')) return plans(path)
    return {}
  }) as never)
}

function callsTo(prefix: string): string[] {
  return mockedGet.mock.calls.map((c) => c[0]).filter((p) => p.startsWith(prefix))
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location">{location.pathname + location.search}</output>
}

function renderPage(url = '/costs') {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <CostTracking />
      <LocationProbe />
    </MemoryRouter>
  )
}

const tokensTile = () => screen.getByTestId('tokens-processed-tile')

describe('Usage page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useAppStore.setState({ chatOpen: false, osName: 'yourOS', darkMode: true })
    serve()
  })

  afterEach(() => {
    vi.useRealTimers()
    localStorage.clear()
  })

  describe('sections', () => {
    it('has three tabs and none of the retired ones', async () => {
      renderPage()
      const tabs = within(screen.getByRole('tablist', { name: 'Usage sections' })).getAllByRole('tab')
      expect(tabs.map((t) => t.getAttribute('aria-label') ?? t.textContent)).toEqual([
        'Overview',
        'Plans and Quotas',
        'History and Projects',
      ])
      await waitFor(() => expect(tokensTile()).toHaveTextContent('1.0M'))
      expect(screen.queryByText(/What's Working/i)).not.toBeInTheDocument()
      expect(screen.queryByText(/ostk savings/i)).not.toBeInTheDocument()
      expect(screen.queryByText(/Time saved/i)).not.toBeInTheDocument()
      expect(screen.queryByText(/Budget caps/i)).not.toBeInTheDocument()
      expect(callsTo('/adoption')).toEqual([])
    })

    it('puts the open tab in the address and keeps other parameters', async () => {
      renderPage('/costs?from=home')
      fireEvent.click(screen.getByTestId('tab-history'))
      expect(await screen.findByTestId('usage-by-project')).toBeInTheDocument()
      expect(screen.getByTestId('location')).toHaveTextContent('/costs?from=home&tab=history')
      expect(screen.getByRole('tabpanel', { name: 'History and Projects' })).toBeInTheDocument()
    })

    it.each([
      ['/costs?tab=subscription', 'tab-plans'],
      ['/costs?tab=plans', 'tab-plans'],
      ['/costs?tab=history', 'tab-history'],
      ['/costs?tab=spending', 'tab-overview'],
      ['/costs?tab=whats-working', 'tab-overview'],
      ['/costs?tab=nonsense', 'tab-overview'],
      ['/costs', 'tab-overview'],
    ])('%s opens %s', async (url, testId) => {
      renderPage(url)
      expect(screen.getByTestId(testId)).toHaveAttribute('aria-selected', 'true')
      await waitFor(() => expect(callsTo('/costs?').length).toBeGreaterThan(0))
    })
  })

  describe('totals', () => {
    it('shows requests, not agent launches, and leaves out models that did nothing', async () => {
      renderPage()
      await waitFor(() => expect(screen.getByTestId('model-requests-tile')).toHaveTextContent('7'))
      const card = screen.getByTestId('provider-model-card')
      expect(card).toHaveTextContent('7 requests')
      expect(card).not.toHaveTextContent('Launch-only-model')
      expect(screen.getByTestId('usage-over-time-card')).toHaveTextContent('(7 requests)')
    })

    it('counts sessions that report only a total and says so', async () => {
      serve(() =>
        costData({
          billing_breakdown: {
            subscription_tokens: 1_500_000,
            subscription_requests: 7,
            subscription_pct: 100,
            metered_api_tokens: 0,
            metered_api_requests: 0,
            metered_api_pct: 0,
            unknown_tokens: 0,
            unknown_requests: 0,
            unknown_pct: 0,
          },
        })
      )
      renderPage()
      await waitFor(() => expect(tokensTile()).toHaveTextContent('1.5M'))
      expect(screen.getByTestId('tokens-without-split')).toHaveTextContent('Total only: 500K')
    })
  })

  describe('time range and scope', () => {
    it('asks for the chosen range and scope and remembers both', async () => {
      renderPage()
      await waitFor(() => expect(callsTo('/costs?')).toEqual(['/costs?period=week&scope=all']))
      fireEvent.click(await screen.findByTestId('time-filter-all'))
      fireEvent.click(screen.getByTestId('scope-filter-youros'))
      await waitFor(() => expect(callsTo('/costs?').at(-1)).toBe('/costs?period=all&scope=youros'))
      expect(callsTo('/costs/savings').at(-1)).toBe('/costs/savings?period=all')
      expect(callsTo('/costs/kernel-cache').at(-1)).toBe('/costs/kernel-cache?period=all')
      expect(localStorage.getItem('myos_cost_period')).toBe('all')
      expect(localStorage.getItem('myos_usage_scope')).toBe('youros')
    })

    it('starts from the remembered range', async () => {
      localStorage.setItem('myos_cost_period', 'today')
      renderPage()
      await waitFor(() => expect(callsTo('/costs?')).toEqual(['/costs?period=today&scope=all']))
    })

    it('ignores a slow reply for a range that is no longer selected', async () => {
      let finishWeek: (d: CostData) => void = () => {}
      serve((path) =>
        path.includes('period=week')
          ? new Promise<CostData>((resolve) => {
              finishWeek = resolve
            })
          : costData({ total_input_tokens_with_cache: 5_000_000, total_output_tokens: 0 })
      )
      renderPage()
      fireEvent.click(screen.getByTestId('time-filter-today'))
      await waitFor(() => expect(tokensTile()).toHaveTextContent('5.0M'))
      await act(async () => finishWeek(costData()))
      expect(tokensTile()).toHaveTextContent('5.0M')
    })

    it('never shows one range under the label of another while loading', async () => {
      serve((path) => (path.includes('period=week') ? costData() : new Promise(() => {})))
      renderPage()
      await waitFor(() => expect(tokensTile()).toHaveTextContent('1.0M'))
      fireEvent.click(screen.getByTestId('time-filter-month'))
      expect(screen.getByTestId('cost-loading')).toBeInTheDocument()
      expect(screen.queryByTestId('tokens-processed-tile')).not.toBeInTheDocument()
    })
  })

  describe('saved copy', () => {
    it('paints the last totals for this view before the server answers', async () => {
      const first = renderPage()
      await waitFor(() => expect(tokensTile()).toHaveTextContent('1.0M'))
      first.unmount()
      serve(() => new Promise(() => {}))
      renderPage()
      expect(tokensTile()).toHaveTextContent('1.0M')
    })

    it('keeps only the newest rows, and removes totals saved by the old page', async () => {
      localStorage.setItem('myos_cost_data_cache_week', '{}')
      localStorage.setItem('myos_savings_data_cache_week', '{}')
      const row = costData().agents[0]
      serve(() => costData({ agents: Array.from({ length: 500 }, (_, i) => ({ ...row, id: `r${i}` })) }))
      renderPage()
      await waitFor(() => expect(localStorage.getItem('myos_usage_v2_week_all')).not.toBeNull())
      const saved = JSON.parse(localStorage.getItem('myos_usage_v2_week_all')!) as CostData
      expect(saved.agents).toHaveLength(100)
      expect(saved.agents.at(-1)?.id).toBe('r499')
      expect(localStorage.getItem('myos_cost_data_cache_week')).toBeNull()
      expect(localStorage.getItem('myos_savings_data_cache_week')).toBeNull()
    })
  })

  describe('loading and errors', () => {
    it('offers a retry when nothing could be loaded', async () => {
      serve(() => Promise.reject(new Error('down')))
      renderPage()
      expect(await screen.findByTestId('cost-error')).toBeInTheDocument()
      serve()
      fireEvent.click(screen.getByRole('button', { name: 'Retry loading usage data' }))
      await waitFor(() => expect(tokensTile()).toHaveTextContent('1.0M'))
      expect(screen.queryByTestId('cost-error')).not.toBeInTheDocument()
    })

    it('checks back while new sessions are being read, then stops', async () => {
      vi.useFakeTimers()
      let reads = 0
      serve(() => {
        reads += 1
        return reads === 1
          ? costData({ indexing_status: { state: 'indexing', progress_pct: 40, providers_indexed: {} } })
          : costData({ ledger_revision: 11, total_input_tokens_with_cache: 2_900_000 })
      })
      renderPage()
      await act(async () => vi.advanceTimersByTimeAsync(0))
      expect(screen.getByTestId('usage-data-status')).toHaveTextContent('40%')
      await act(async () => vi.advanceTimersByTimeAsync(2500))
      expect(screen.getByTestId('usage-data-status')).toHaveTextContent('Local usage indexed')
      expect(tokensTile()).toHaveTextContent('3.0M')
      await act(async () => vi.advanceTimersByTimeAsync(20_000))
      expect(reads).toBe(2)
    })
  })

  describe('AI Plan Limits on Overview', () => {
    it('surfaces connected AI plan limits, urgency colors, and reset times at the top of Overview', async () => {
      const futureTwoHours = Math.floor(Date.now() / 1000) + 7200
      const futureThreeDays = Math.floor(Date.now() / 1000) + 3 * 86400
      serve(
        () => costData(),
        () =>
          plansData({
            claude: {
              auth_source: 'subscription',
              connection_state: 'ready',
              plan_tier: 'max',
              billing_kind: 'plan',
              messages_today: 5,
              tokens_today: 4000,
              total_messages: 12,
              recent_daily: [],
              quota_available: true,
              quota_note: '',
              quota_windows: [
                {
                  window_key: 'five_hour',
                  label: '5-hour limit',
                  status: 'ok',
                  used_percent: 42,
                  resets_at_epoch: futureTwoHours,
                  resets_at_iso: null,
                  observed_at_epoch: Math.floor(Date.now() / 1000) - 60,
                  observed_at_iso: null,
                  is_expired: false,
                },
                {
                  window_key: 'seven_day',
                  label: 'Weekly limit',
                  status: 'ok',
                  used_percent: 78,
                  resets_at_epoch: futureThreeDays,
                  resets_at_iso: null,
                  observed_at_epoch: Math.floor(Date.now() / 1000) - 60,
                  observed_at_iso: null,
                  is_expired: false,
                },
              ],
            },
            codex: {
              auth_source: 'codex_cli',
              connection_state: 'ready',
              plan_tier: 'plus',
              billing_kind: 'plan',
              messages_today: 2,
              tokens_today: 1000,
              total_messages: 4,
              recent_daily: [],
              quota_available: true,
              quota_note: '',
              quota_windows: [
                {
                  window_key: 'five_hour',
                  label: '5-hour limit',
                  status: 'ok',
                  used_percent: 94,
                  resets_at_epoch: futureTwoHours,
                  resets_at_iso: null,
                  observed_at_epoch: Math.floor(Date.now() / 1000) - 60,
                  observed_at_iso: null,
                  is_expired: false,
                },
                {
                  window_key: 'seven_day',
                  label: 'Weekly limit',
                  status: 'ok',
                  used_percent: 100,
                  resets_at_epoch: futureThreeDays,
                  resets_at_iso: null,
                  observed_at_epoch: Math.floor(Date.now() / 1000) - 60,
                  observed_at_iso: null,
                  is_expired: false,
                },
              ],
            },
            gemini: {
              auth_source: 'gemini_cli',
              connection_state: 'ready',
              billing_kind: 'plan',
              messages_today: 1,
              tokens_today: 500,
              total_messages: 2,
              recent_daily: [],
              quota_available: false,
              quota_note: 'Not reported locally',
            },
          })
      )

      renderPage()

      const limitsCard = await screen.findByTestId('ai-plan-limits-card')
      const summaryCard = await screen.findByTestId('summary-card')

      // AI Plan Limits must appear BEFORE the usage summary KPI card in DOM order
      expect(
        limitsCard.compareDocumentPosition(summaryCard) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy()

      const claudeCard = await screen.findByTestId('overview-plan-limit-claude')
      expect(claudeCard).toHaveTextContent('Claude')
      expect(claudeCard).toHaveTextContent('Max')
      expect(claudeCard).toHaveTextContent('5-hour limit')
      expect(claudeCard).toHaveTextContent('42% used')
      expect(claudeCard).toHaveTextContent('Weekly limit')
      expect(claudeCard).toHaveTextContent('78% used')
      expect(claudeCard).toHaveTextContent(/Resets in/i)
      expect(screen.getByTestId('overview-plan-bar-claude-five_hour').className).toContain('bg-blue-600')
      expect(screen.getByTestId('overview-plan-bar-claude-seven_day').className).toContain('bg-amber-500')

      const codexCard = screen.getByTestId('overview-plan-limit-codex')
      expect(codexCard).toHaveTextContent('94% used')
      expect(codexCard).toHaveTextContent('100% used')
      expect(screen.getByTestId('overview-plan-bar-codex-five_hour').className).toContain('bg-orange-500')
      expect(screen.getByTestId('overview-plan-bar-codex-seven_day').className).toContain('bg-red-600')

      // Gemini has no reported quota windows -> clean unavailable state, never invents a fake percentage
      const geminiCard = screen.getByTestId('overview-plan-limit-gemini')
      expect(geminiCard).toHaveTextContent('Not reported')
      expect(geminiCard).not.toHaveTextContent(/% used/)
      expect(screen.getByTestId('overview-plan-bar-gemini-unavailable').className).toContain('bg-slate-200')
    })

    it('hides disconnected providers and lets the user jump to Plans and Quotas', async () => {
      serve(
        () => costData(),
        () =>
          plansData({
            gemini: {
              auth_source: 'none',
              connection_state: 'not_installed',
              billing_kind: 'unavailable',
              messages_today: 0,
              tokens_today: 0,
              total_messages: 0,
              recent_daily: [],
              quota_available: false,
              quota_note: '',
            },
          })
      )

      renderPage()
      await screen.findByTestId('overview-plan-limit-claude')
      expect(screen.queryByTestId('overview-plan-limit-gemini')).not.toBeInTheDocument()

      fireEvent.click(screen.getByTestId('overview-open-plans-tab'))
      expect(await screen.findByTestId('provider-card-claude')).toBeInTheDocument()
      expect(screen.getByTestId('tab-plans')).toHaveAttribute('aria-selected', 'true')
    })
  })

  describe('refresh', () => {
    it('reads new sessions, then updates every card on Overview including plan limits', async () => {
      renderPage()
      await waitFor(() => expect(tokensTile()).toHaveTextContent('1.0M'))
      await screen.findByTestId('overview-plan-limit-claude')
      mockedGet.mockClear()
      fireEvent.click(screen.getByTestId('usage-refresh'))
      await waitFor(() => expect(callsTo('/costs/savings')).toEqual(['/costs/savings?period=week&refresh=true']))
      expect(callsTo('/costs?')).toEqual(['/costs?period=week&scope=all&refresh=true'])
      expect(callsTo('/costs/kernel-cache')).toHaveLength(1)
      await waitFor(() => expect(callsTo('/usage')).toHaveLength(1))
    })

    it('also updates Plans and Quotas', async () => {
      renderPage('/costs?tab=plans')
      expect(await screen.findByTestId('provider-card-claude')).toBeInTheDocument()
      mockedGet.mockClear()
      fireEvent.click(screen.getByTestId('usage-refresh'))
      await waitFor(() => expect(callsTo('/usage')).toHaveLength(1))
      expect(callsTo('/costs?')).toEqual(['/costs?period=week&scope=all&refresh=true'])
    })
  })

  describe('local usage sources', () => {
    async function openSources() {
      renderPage('/costs?tab=history')
      fireEvent.click(await screen.findByTestId('local-sources-toggle'))
      await waitFor(() => expect(callsTo('/costs?')).toHaveLength(1))
    }

    it('saves a source switch and reloads the totals', async () => {
      mockedPost.mockResolvedValue({ claude_history: true, codex_history: false, gemini_history: true })
      await openSources()
      fireEvent.click(screen.getByTestId('toggle-source-codex'))
      await waitFor(() => expect(callsTo('/costs?')).toHaveLength(2))
      expect(mockedPost).toHaveBeenCalledWith('/costs/local-sources', { codex_history: false })
      expect(screen.getByTestId('toggle-source-codex')).not.toBeChecked()
    })

    it('puts the switch back when saving fails', async () => {
      mockedPost.mockRejectedValue(new Error('read-only'))
      await openSources()
      fireEvent.click(screen.getByTestId('toggle-source-codex'))
      await waitFor(() => expect(mockedPost).toHaveBeenCalled())
      await waitFor(() => expect(screen.getByTestId('toggle-source-codex')).toBeChecked())
    })

    it('clears imported usage only after confirming', async () => {
      mockedPost.mockResolvedValue({ cleared: true })
      await openSources()
      fireEvent.click(screen.getByTestId('clear-ledger-trigger'))
      expect(mockedPost).not.toHaveBeenCalled()
      expect(screen.getByTestId('local-sources-panel')).toHaveTextContent('read again on the next refresh')
      fireEvent.click(screen.getByTestId('clear-ledger-confirm'))
      await waitFor(() => expect(mockedPost).toHaveBeenCalledWith('/costs/clear-ledger', {}))
      await waitFor(() => expect(callsTo('/costs?')).toHaveLength(2))
    })
  })
})
