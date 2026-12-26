import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import PlansAndQuotas from '../PlansAndQuotas'
import type { UsageProvidersResponse } from '../types'

const FIXED_NOW_MS = new Date('2026-12-25T18:00:00Z').getTime()
const FIXED_NOW_SEC = Math.floor(FIXED_NOW_MS / 1000)

function buildProvidersData(overrides?: Partial<UsageProvidersResponse>): UsageProvidersResponse {
  return {
    ledger_revision: 17,
    indexed_at: '2026-12-25T17:59:00Z',
    allow_paid_fallback: false,
    codex_enabled: true,
    claude: {
      auth_source: 'subscription',
      connection_state: 'ready',
      plan_tier: 'Max',
      billing_kind: 'plan',
      billing_method: 'subscription',
      messages_today: 42,
      requests_today: 42,
      tokens_today: 18_400_000,
      total_messages: 310,
      total_requests: 310,
      recent_daily: [
        { date: '2026-12-21', messages: 10, requests: 10, input_tokens: 1_200_000, output_tokens: 50_000, total_tokens: 1_250_000 },
        { date: '2026-12-22', messages: 15, requests: 15, input_tokens: 2_300_000, output_tokens: 100_000, total_tokens: 2_400_000 },
        { date: '2026-12-23', messages: 0, requests: 0, input_tokens: 0, output_tokens: 0, total_tokens: 0 },
        { date: '2026-12-24', messages: 20, requests: 20, input_tokens: 4_100_000, output_tokens: 200_000, total_tokens: 4_300_000 },
        { date: '2026-12-25', messages: 42, requests: 42, input_tokens: 18_000_000, output_tokens: 400_000, total_tokens: 18_400_000 },
      ],
      session_tokens: {
        cache_read: 267_000,
        cache_create: 45_000,
        output: 3_500,
        billed: 393_500,
      },
      quota_available: false,
      quota_note: 'Remaining quota percentage is not reported locally.',
      quota_windows: [],
      manage_url: 'https://claude.ai/settings/usage',
    },
    gemini: {
      auth_source: 'antigravity',
      connection_state: 'ready',
      plan_tier: 'Google plan',
      billing_kind: 'plan',
      billing_method: 'subscription',
      messages_today: 14,
      requests_today: 14,
      tokens_today: 3_200_000,
      total_messages: 95,
      total_requests: 95,
      recent_daily: [
        { date: '2026-12-21', messages: 5, requests: 5, input_tokens: 500_000, output_tokens: 20_000, total_tokens: 520_000 },
        { date: '2026-12-25', messages: 14, requests: 14, input_tokens: 3_100_000, output_tokens: 100_000, total_tokens: 3_200_000 },
      ],
      quota_available: false,
      quota_note: 'Quota percentage is not reported by the local runtime.',
      quota_windows: [],
      manage_url: null,
    },
    codex: {
      auth_source: 'codex_cli',
      connection_state: 'ready',
      plan_tier: 'Plus',
      billing_kind: 'plan',
      billing_method: 'subscription',
      messages_today: 9,
      requests_today: 9,
      tokens_today: 950_000,
      total_messages: 64,
      total_requests: 64,
      recent_daily: [
        { date: '2026-12-24', messages: 6, requests: 6, input_tokens: 500_000, output_tokens: 30_000, total_tokens: 530_000 },
        { date: '2026-12-25', messages: 9, requests: 9, input_tokens: 900_000, output_tokens: 50_000, total_tokens: 950_000 },
      ],
      quota_available: true,
      quota_note: '',
      quota_windows: [
        {
          window_key: 'five_hour',
          label: '5-hour window',
          status: 'ok',
          used_percent: 38,
          resets_at_epoch: FIXED_NOW_SEC + 7200,
          resets_at_iso: '2026-12-25T20:00:00Z',
          observed_at_epoch: FIXED_NOW_SEC - 300,
          observed_at_iso: '2026-12-25T17:55:00Z',
          is_expired: false,
        },
        {
          window_key: 'seven_day',
          label: '7-day window',
          status: 'ok',
          used_percent: 62,
          resets_at_epoch: FIXED_NOW_SEC + 3 * 86400,
          resets_at_iso: '2026-12-28T18:00:00Z',
          observed_at_epoch: FIXED_NOW_SEC - 300,
          observed_at_iso: '2026-12-25T17:55:00Z',
          is_expired: false,
        },
      ],
      manage_url: 'https://chatgpt.com/settings/usage',
    },
    ...overrides,
  }
}

function renderPanel(props: React.ComponentProps<typeof PlansAndQuotas>) {
  return render(
    <MemoryRouter>
      <PlansAndQuotas nowMs={FIXED_NOW_MS} {...props} />
    </MemoryRouter>
  )
}

describe('PlansAndQuotas', () => {
  it('renders LoadingState when loading with no cached data', () => {
    renderPanel({ data: null, loading: true })
    expect(screen.getByTestId('subscription-panel')).toBeInTheDocument()
    expect(screen.getByTestId('loading-state')).toBeInTheDocument()
  })

  it('renders ErrorBanner with working retry callback when loading fails', () => {
    const onRetry = vi.fn()
    renderPanel({ data: null, loading: false, error: 'Failed to load local quota snapshots', onRetry })
    const banner = screen.getByTestId('plans-error')
    expect(banner).toHaveTextContent('Failed to load local quota snapshots')
    fireEvent.click(within(banner).getByRole('button', { name: /retry|try again/i }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('renders green guardrail banner when allow_paid_fallback is false and amber banner when true', () => {
    const { unmount } = renderPanel({
      data: buildProvidersData({ allow_paid_fallback: false }),
      loading: false,
    })
    const offBanner = screen.getByTestId('paid-fallback-banner')
    expect(offBanner).toHaveTextContent(
      'Automatic paid API fallback is off. Reaching plan limits will not switch automatically to metered API billing.'
    )
    const settingsLink = within(offBanner).getByRole('link', { name: /Manage in Settings/i })
    expect(settingsLink).toHaveAttribute('href', '/settings')
    unmount()

    renderPanel({
      data: buildProvidersData({ allow_paid_fallback: true }),
      loading: false,
    })
    const onBanner = screen.getByTestId('paid-fallback-banner')
    expect(onBanner).toHaveTextContent('Automatic paid API fallback is on in Settings.')
    expect(within(onBanner).getByRole('link')).toHaveAttribute('href', '/settings')
  })

  it('renders solid accessible icon circles, solid daily bars, minimum text-xs labels, screen-reader bar labels, and zero dollar amounts', () => {
    renderPanel({ data: buildProvidersData(), loading: false })

    const claudeCard = screen.getByTestId('provider-card-claude')
    const geminiCard = screen.getByTestId('provider-card-gemini')
    const codexCard = screen.getByTestId('provider-card-codex')

    // Never show dollar amounts on plan usage
    expect(claudeCard.textContent).not.toMatch(/\$\d/)
    expect(geminiCard.textContent).not.toMatch(/\$\d/)
    expect(codexCard.textContent).not.toMatch(/\$\d/)

    // Honest KPI labels
    expect(within(claudeCard).getByText('Requests today')).toBeInTheDocument()
    expect(within(claudeCard).getByText('Tokens today')).toBeInTheDocument()
    expect(within(claudeCard).getByText('18.4M')).toBeInTheDocument()
    expect(within(claudeCard).getByText('Included in plan')).toBeInTheDocument()
    expect(within(claudeCard).getByText('Connected')).toBeInTheDocument()
    expect(within(claudeCard).getByText('Max')).toBeInTheDocument()

    // Solid color classes (no /20 pale wash on icon circle or bars)
    expect(claudeCard.innerHTML).toContain('bg-purple-600')
    expect(geminiCard.innerHTML).toContain('bg-blue-600')
    expect(codexCard.innerHTML).toContain('bg-emerald-600')
    expect(claudeCard.innerHTML).not.toContain('text-[9px]')
    expect(claudeCard.innerHTML).not.toContain('text-[10px]')

    // Accessible aria-label on daily bars with formatted date + requests + tokens
    expect(
      within(claudeCard).getByLabelText(/Dec 25: 42 requests, 18\.4M tokens/i)
    ).toBeInTheDocument()
  })

  it('displays Codex 5-hour and 7-day progress bars, reset countdown, freshness age, and expired-window fallback instead of 0% used', () => {
    const base = buildProvidersData()
    const { unmount } = renderPanel({ data: base, loading: false })

    const codexCard = screen.getByTestId('provider-card-codex')
    expect(codexCard).toHaveTextContent('38% used')
    expect(codexCard).toHaveTextContent('62% used')
    expect(codexCard).toHaveTextContent('Resets in 2h')
    expect(codexCard).toHaveTextContent('Last reported by local runtime 5m ago')
    expect(within(codexCard).getByRole('link', { name: /Manage usage/i })).toHaveAttribute(
      'href',
      'https://chatgpt.com/settings/usage'
    )
    unmount()

    // Expired window must NOT claim 0% used
    const expiredData = buildProvidersData({
      codex: {
        ...base.codex!,
        quota_windows: [
          {
            window_key: 'five_hour',
            label: '5-hour window',
            status: 'expired',
            used_percent: 0,
            resets_at_epoch: FIXED_NOW_SEC - 600,
            resets_at_iso: '2026-12-25T17:50:00Z',
            observed_at_epoch: FIXED_NOW_SEC - 18_000,
            observed_at_iso: '2026-12-25T13:00:00Z',
            is_expired: true,
          },
        ],
      },
    })
    renderPanel({ data: expiredData, loading: false })
    const expiredCodexCard = screen.getByTestId('provider-card-codex')
    expect(expiredCodexCard).toHaveTextContent('Reset window passed; waiting for next Codex turn')
    expect(expiredCodexCard).not.toHaveTextContent('0% used')
  })

  it('never renders a fake percentage bar for Claude, displays active cooldown countdown when present, and renames billed to Total session context', () => {
    const base = buildProvidersData()
    const { unmount } = renderPanel({ data: base, loading: false })

    const claudeCard = screen.getByTestId('provider-card-claude')
    expect(within(claudeCard).queryByRole('progressbar')).not.toBeInTheDocument()
    expect(claudeCard).toHaveTextContent(
      'No active limit cooldown recorded. Remaining quota percentage is not reported locally.'
    )

    // Session snapshot rendered with Total session context (never raw "billed")
    expect(screen.getByText('Current session: Claude token snapshot')).toBeInTheDocument()
    expect(screen.getByText('Total session context')).toBeInTheDocument()
    expect(screen.queryByText(/^billed$/i)).not.toBeInTheDocument()
    unmount()

    // Active cooldown banner + zeroed session tokens hidden
    const cooldownData = buildProvidersData({
      claude: {
        ...base.claude,
        session_tokens: { cache_read: 0, cache_create: 0, output: 0, billed: 0 },
        quota_windows: [
          {
            window_key: 'five_hour',
            label: '5-hour window',
            status: 'cooldown_rejected',
            used_percent: null,
            resets_at_epoch: FIXED_NOW_SEC + 2700,
            resets_at_iso: '2026-12-25T18:45:00Z',
            observed_at_epoch: FIXED_NOW_SEC - 120,
            observed_at_iso: '2026-12-25T17:58:00Z',
            is_expired: false,
          },
        ],
      },
    })
    renderPanel({ data: cooldownData, loading: false })
    expect(screen.getByTestId('provider-card-claude')).toHaveTextContent('Limit cooldown active: Resets in 45m')
    expect(screen.queryByText('Current session: Claude token snapshot')).not.toBeInTheDocument()
  })

  it('reuses GeminiPlanStatus on Gemini card and states that quota percentage is not reported locally', () => {
    renderPanel({ data: buildProvidersData(), loading: false })
    const geminiCard = screen.getByTestId('provider-card-gemini')
    expect(within(geminiCard).getByTestId('gemini-plan-status')).toHaveTextContent('Your Google plan is ready')
    expect(geminiCard).toHaveTextContent('Quota percentage is not reported by the local runtime.')
  })
})
