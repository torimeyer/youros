import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import UsageHistory from '../UsageHistory'
import type { CostData, CostEntry, LocalSourcesSettings } from '../types'

function buildHistoryData(overrides?: Partial<CostData>): CostData {
  const entries: CostEntry[] = [
    {
      id: 'ev-1',
      name: 'usage-audit-subagent',
      agent_name: 'usage-audit-subagent',
      event: 'agent.spawned',
      provider: 'claude',
      runtime: 'claude_cli',
      origin: 'youros',
      model: 'claude-opus-4-7',
      budget: 0,
      input_tokens: 12_000,
      cache_creation_input_tokens: 48_000,
      cache_read_input_tokens: 440_000,
      output_tokens: 5_000,
      total_tokens: 505_000,
      breakdown_available: true,
      timestamp: '2026-12-25T17:30:00Z',
      billing_kind: 'plan',
      billing_method: 'subscription',
      pricing_status: 'priced',
      project_id: 'torios',
      project_label: 'torios',
      session_id: 'sess-claude-1',
      transcript_supported: true,
    },
    {
      id: 'ev-2',
      name: 'Codex Refactor Session',
      event: 'chat.completion',
      provider: 'codex',
      runtime: 'codex_cli',
      origin: 'external',
      model: 'gpt-5-codex',
      budget: 0,
      input_tokens: 0,
      output_tokens: 0,
      total_tokens: 82_000,
      breakdown_available: false,
      timestamp: '2026-12-25T17:15:00Z',
      billing_kind: 'plan',
      billing_method: 'subscription',
      pricing_status: 'priced',
      project_id: 'unattributed',
      project_label: 'Unattributed',
      session_id: 'codex-ext-99',
      transcript_supported: false,
    },
    {
      id: 'ev-3',
      name: 'yourOS Chat Session',
      event: 'chat.completion',
      provider: 'gemini',
      runtime: 'antigravity',
      origin: 'youros',
      model: 'antigravity-unreported',
      budget: 0,
      input_tokens: 4_000,
      cache_read_input_tokens: 21_000,
      output_tokens: 1_000,
      breakdown_available: true,
      timestamp: '2026-12-25T17:00:00Z',
      billing_kind: 'plan',
      billing_method: 'subscription',
      pricing_status: 'unpriced',
      project_id: 'sample-app',
      project_label: 'sample-app',
      session_id: 'sess-transcript-42',
      transcript_supported: true,
    },
  ]

  return {
    ledger_revision: 42,
    indexed_at: '2026-12-25T17:31:00Z',
    pricing_version: '2026-12-25',
    scope: 'all',
    period: 'week',
    total_budget: 0,
    total_input_tokens: 16_000,
    total_input_tokens_with_cache: 525_000,
    total_output_tokens: 6_000,
    total_cache_read_tokens: 461_000,
    total_cache_creation_tokens: 48_000,
    total_tokens: 613_000,
    event_count: 3,
    model_request_count: 3,
    agent_count: 1,
    by_model: [],
    by_date: [],
    by_type: [],
    by_project: [
      {
        project_id: 'torios',
        label: 'torios',
        repo_path: '/Users/alex/workspace/youros',
        requests: 12,
        agent_runs: 3,
        total_tokens: 505_000,
        total_input_tokens: 500_000,
        output_tokens: 5_000,
        estimated_api_charges_usd: 0,
      },
      {
        project_id: 'unattributed',
        label: 'Unattributed',
        repo_path: null,
        requests: 4,
        agent_runs: 0,
        total_tokens: 82_000,
        total_input_tokens: 82_000,
        output_tokens: 0,
        estimated_api_charges_usd: 0,
      },
    ],
    by_journey: [
      {
        journey_id: 'jrn-usage-v2',
        spec_id: 'spec-usage-ledger',
        label: 'Usage Ledger Overhaul',
        requests: 18,
        total_tokens: 2_400_000,
        window_start: '2026-12-25T15:00:00Z',
        window_end: '2026-12-25T17:30:00Z',
      },
    ],
    agents: entries,
    local_sources: {
      claude_history: true,
      codex_history: true,
      gemini_history: true,
    },
    ...overrides,
  }
}

describe('UsageHistory', () => {
  let clickedHrefs: string[] = []
  let originalCreateElement: typeof document.createElement
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    clickedHrefs = []
    originalCreateElement = document.createElement.bind(document)
    vi.spyOn(document, 'createElement').mockImplementation(((tag: string) => {
      const el = originalCreateElement(tag) as HTMLAnchorElement
      if (tag === 'a') {
        el.click = () => {
          clickedHrefs.push(el.href)
        }
      }
      return el
    }) as typeof document.createElement)
    Object.defineProperty(URL, 'createObjectURL', {
      value: vi.fn(() => 'blob:usage-export'),
      configurable: true,
      writable: true,
    })
    Object.defineProperty(URL, 'revokeObjectURL', {
      value: vi.fn(),
      configurable: true,
      writable: true,
    })
    fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers(),
      blob: async () => new Blob(['csv-data'], { type: 'text/csv' }),
    })
    global.fetch = fetchMock as unknown as typeof fetch
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  function renderHistory(props?: Partial<React.ComponentProps<typeof UsageHistory>>) {
    const defaultSources: LocalSourcesSettings = {
      claude_history: true,
      codex_history: true,
      gemini_history: true,
    }
    return render(
      <MemoryRouter>
        <UsageHistory
          data={buildHistoryData()}
          period="week"
          onPeriodChange={vi.fn()}
          scope="all"
          onScopeChange={vi.fn()}
          localSources={defaultSources}
          onToggleLocalSource={vi.fn()}
          onClearLedger={vi.fn()}
          clearingLedger={false}
          {...props}
        />
      </MemoryRouter>
    )
  }

  it('renders Usage by project including explicit Unattributed rows and Usage by spec build', () => {
    renderHistory()
    const projectSection = screen.getByTestId('usage-by-project')
    expect(projectSection).toHaveTextContent('Usage by project')
    expect(projectSection).toHaveTextContent('torios')
    expect(projectSection).toHaveTextContent('Unattributed')
    expect(projectSection).toHaveTextContent('505K')

    const journeySection = screen.getByTestId('usage-by-journey')
    expect(journeySection).toHaveTextContent('Usage by spec build')
    expect(journeySection).toHaveTextContent('Usage Ledger Overhaul')
    expect(journeySection).toHaveTextContent('2.4M')
  })

  it('enforces iOS Safari zoom-safe 16px and 44px classes on every select and input and exports scoped query params', async () => {
    renderHistory({ period: 'month', scope: 'youros' })

    const providerSelect = screen.getByTestId('filter-provider')
    const typeSelect = screen.getByTestId('filter-type')
    const projectSelect = screen.getByTestId('filter-project')
    const searchInput = screen.getByTestId('filter-search')

    for (const control of [providerSelect, typeSelect, projectSelect, searchInput]) {
      expect(control.className).toContain('text-[16px]')
      expect(control.className).toContain('sm:text-sm')
      expect(control.className).toContain('min-h-[44px]')
    }

    fireEvent.change(providerSelect, { target: { value: 'claude' } })
    fireEvent.change(typeSelect, { target: { value: 'agents' } })
    fireEvent.change(projectSelect, { target: { value: 'torios' } })
    fireEvent.change(searchInput, { target: { value: 'subagent' } })

    expect(screen.getByTestId('history-filtered-tokens')).toHaveTextContent('505K tokens')
    expect(screen.getByTestId('history-filtered-tokens')).toHaveAttribute(
      'title',
      '505,000 filtered tokens'
    )

    fireEvent.click(screen.getByTestId('export-button'))
    fireEvent.click(screen.getByTestId('export-option-csv'))

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1)
      expect(clickedHrefs).toHaveLength(1)
    })
    const exportUrl = new URL(String(fetchMock.mock.calls[0][0]), 'http://localhost')
    expect(exportUrl.pathname).toBe('/api/export/usage')
    expect(exportUrl.searchParams.get('format')).toBe('csv')
    expect(exportUrl.searchParams.get('period')).toBe('month')
    expect(exportUrl.searchParams.get('scope')).toBe('youros')
    expect(exportUrl.searchParams.get('provider')).toBe('claude')
    expect(exportUrl.searchParams.get('type')).toBe('agents')
    expect(exportUrl.searchParams.get('project')).toBe('torios')
    expect(exportUrl.searchParams.get('search')).toBe('subagent')
    expect(exportUrl.searchParams.get('as_of_revision')).toBe('42')
  })

  it('renders Local usage sources privacy panel with source switches, plain-English privacy note, and two-step clear confirmation', () => {
    const onToggleLocalSource = vi.fn()
    const onClearLedger = vi.fn()
    renderHistory({ onToggleLocalSource, onClearLedger })

    fireEvent.click(screen.getByTestId('local-sources-toggle'))
    const panel = screen.getByTestId('local-sources-panel')
    expect(panel).toHaveTextContent(
      'Indexed locally on your computer. Conversation text and credentials are never copied into the usage ledger.'
    )
    expect(panel).toHaveTextContent('Claude Code history')
    expect(panel).toHaveTextContent('Codex history')
    expect(panel).toHaveTextContent('Gemini and Antigravity history')

    fireEvent.click(screen.getByTestId('toggle-source-codex'))
    expect(onToggleLocalSource).toHaveBeenCalledWith('codex_history', false)

    // Clear imported usage data requires confirmation step
    fireEvent.click(screen.getByTestId('clear-ledger-trigger'))
    expect(onClearLedger).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('clear-ledger-confirm'))
    expect(onClearLedger).toHaveBeenCalledTimes(1)
  })

  it('computes cache-inclusive row tokens, renders Total only badge when breakdown is unavailable, and verifies deep links', () => {
    renderHistory()

    const desktopTable = screen.getByTestId('history-desktop-table')
    expect(desktopTable.getAttribute('style') ?? '').not.toContain('500px')

    // Cache-inclusive fallback on ev-3: 4,000 + 21,000 + 1,000 = 26,000 -> 26K
    expect(within(desktopTable).getByText('26K')).toBeInTheDocument()
    expect(within(desktopTable).getByText('505K')).toBeInTheDocument()
    expect(within(desktopTable).getByText('82K')).toBeInTheDocument()
    expect(within(desktopTable).getByText('Total only')).toBeInTheDocument()

    // Verified deep-links:
    // 1. Agent row links to /agents?tab=recent&agent=usage-audit-subagent
    const agentLink = within(desktopTable).getByRole('link', { name: 'usage-audit-subagent' })
    expect(agentLink).toHaveAttribute('href', '/agents?tab=recent&agent=usage-audit-subagent')

    // 2. Supported transcript row links to /transcripts?session=sess-transcript-42
    const transcriptLink = within(desktopTable).getByRole('link', { name: 'yourOS Chat Session' })
    expect(transcriptLink).toHaveAttribute('href', '/transcripts?session=sess-transcript-42')

    // 3. External unsupported session renders plain text (no broken link)
    expect(within(desktopTable).queryByRole('link', { name: 'Codex Refactor Session' })).not.toBeInTheDocument()
    expect(within(desktopTable).getByText('Codex Refactor Session')).toBeInTheDocument()

    // Responsive mobile stacked cards container also present
    expect(screen.getByTestId('history-mobile-cards')).toBeInTheDocument()
  })

  it('paginates 50 rows per page with a Show more button and no nested 500px scroll container', () => {
    const manyEntries: CostEntry[] = Array.from({ length: 65 }, (_, idx) => ({
      id: `row-${idx}`,
      name: `Session Row ${idx + 1}`,
      event: 'chat.completion',
      provider: 'claude',
      model: 'claude-sonnet-4-6',
      budget: 0,
      input_tokens: 1_000,
      output_tokens: 500,
      total_tokens: 1_500,
      breakdown_available: true,
      timestamp: new Date(Date.UTC(2026, 11, 25, 12, 0, 65 - idx)).toISOString(),
    }))

    renderHistory({ data: buildHistoryData({ agents: manyEntries, event_count: 65 }) })

    const desktopTable = screen.getByTestId('history-desktop-table')
    expect(within(desktopTable).getByText('Session Row 1')).toBeInTheDocument()
    expect(within(desktopTable).getByText('Session Row 50')).toBeInTheDocument()
    expect(within(desktopTable).queryByText('Session Row 51')).not.toBeInTheDocument()

    const showMoreBtn = screen.getByTestId('history-show-more')
    fireEvent.click(showMoreBtn)

    expect(within(desktopTable).getByText('Session Row 51')).toBeInTheDocument()
    expect(within(desktopTable).getByText('Session Row 65')).toBeInTheDocument()
    expect(screen.queryByTestId('history-show-more')).not.toBeInTheDocument()
  })
})
