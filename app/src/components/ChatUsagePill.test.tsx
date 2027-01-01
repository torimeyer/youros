import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import ChatUsagePill, { formatHeaderUsagePill } from './ChatUsagePill'
import type { ProviderModelLimits } from '../pages/usage/types'

const NOW = 1_798_500_000_000

describe('ChatUsagePill', () => {
  it('formats 5h and 7d percentages with neutral, warn, and danger tones', () => {
    const okLimits: ProviderModelLimits = {
      quota_windows: [
        {
          window_key: 'five_hour',
          label: '5-hour window',
          status: 'ok',
          used_percent: 70,
          resets_at_epoch: Math.floor(NOW / 1000) + 3600,
          resets_at_iso: null,
          observed_at_epoch: null,
          observed_at_iso: null,
          is_expired: false,
        },
        {
          window_key: 'seven_day',
          label: '7-day window',
          status: 'ok',
          used_percent: 11,
          resets_at_epoch: Math.floor(NOW / 1000) + 86400,
          resets_at_iso: null,
          observed_at_epoch: null,
          observed_at_iso: null,
          is_expired: false,
        },
      ],
      model_limits: [],
    }
    expect(formatHeaderUsagePill(okLimits, NOW)).toMatchObject({
      text: '5h 70% · 7d 11%',
      tone: 'neutral',
    })

    okLimits.quota_windows[0].used_percent = 85
    expect(formatHeaderUsagePill(okLimits, NOW)?.tone).toBe('warn')

    okLimits.quota_windows[1].used_percent = 98
    expect(formatHeaderUsagePill(okLimits, NOW)?.tone).toBe('danger')
  })

  it('surfaces a 5h cooldown hit even when 7d is fine', () => {
    const limits: ProviderModelLimits = {
      quota_windows: [
        {
          window_key: 'five_hour',
          label: '5-hour window',
          status: 'cooldown_rejected',
          used_percent: null,
          resets_at_epoch: Math.floor(NOW / 1000) + 2700,
          resets_at_iso: null,
          observed_at_epoch: null,
          observed_at_iso: null,
          is_expired: false,
        },
        {
          window_key: 'seven_day',
          label: '7-day window',
          status: 'ok',
          used_percent: 14,
          resets_at_epoch: Math.floor(NOW / 1000) + 86400,
          resets_at_iso: null,
          observed_at_epoch: null,
          observed_at_iso: null,
          is_expired: false,
        },
      ],
      model_limits: [],
    }
    const pill = formatHeaderUsagePill(limits, NOW)
    expect(pill?.tone).toBe('danger')
    expect(pill?.text).toContain('5h limit hit')
    expect(pill?.text).toContain('7d 14%')
  })

  it('hides the pill when only raw request counts exist and links to /costs?tab=plans when percentages exist', () => {
    const activityOnly: ProviderModelLimits = {
      quota_windows: [],
      model_limits: [
        {
          model_id: 'gemini-3.1-pro',
          display_name: 'Gemini 3.1 Pro',
          provider: 'gemini',
          last_used_epoch: null,
          five_hour: {
            requests: 4,
            tokens: 12_000,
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
            requests: 19,
            tokens: 80_000,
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
    }

    const { rerender } = render(
      <MemoryRouter>
        <ChatUsagePill provider="gemini" limits={activityOnly} nowMs={NOW} />
      </MemoryRouter>
    )
    expect(screen.queryByTestId('chat-usage-pill-gemini')).not.toBeInTheDocument()

    const withQuota: ProviderModelLimits = {
      quota_windows: [
        {
          window_key: 'five_hour',
          label: '5-hour window',
          status: 'ok',
          used_percent: 42,
          resets_at_epoch: Math.floor(NOW / 1000) + 3600,
          resets_at_iso: null,
          observed_at_epoch: null,
          observed_at_iso: null,
          is_expired: false,
        },
      ],
      model_limits: [],
    }
    rerender(
      <MemoryRouter>
        <ChatUsagePill provider="codex" limits={withQuota} nowMs={NOW} />
      </MemoryRouter>
    )
    const link = screen.getByTestId('chat-usage-pill-codex')
    expect(link).toHaveTextContent('5h 42%')
    expect(link).toHaveAttribute('href', '/costs?tab=plans')
  })

  it('renders Codex 5-hour and 7-day readings like Claude, including danger tone and expired-window fallback', () => {
    const codexHighFiveHour: ProviderModelLimits = {
      quota_windows: [
        {
          window_key: 'five_hour',
          label: '5-hour window',
          status: 'ok',
          used_percent: 99,
          resets_at_epoch: Math.floor(NOW / 1000) + 3600,
          resets_at_iso: null,
          observed_at_epoch: Math.floor(NOW / 1000) - 30,
          observed_at_iso: null,
          is_expired: false,
        },
        {
          window_key: 'seven_day',
          label: '7-day window',
          status: 'ok',
          used_percent: 15,
          resets_at_epoch: Math.floor(NOW / 1000) + 86400 * 5,
          resets_at_iso: null,
          observed_at_epoch: Math.floor(NOW / 1000) - 30,
          observed_at_iso: null,
          is_expired: false,
        },
      ],
      model_limits: [],
    }
    expect(formatHeaderUsagePill(codexHighFiveHour, NOW)).toMatchObject({
      text: '5h 99% · 7d 15%',
      tone: 'danger',
    })

    const { rerender } = render(
      <MemoryRouter>
        <ChatUsagePill provider="codex" limits={codexHighFiveHour} nowMs={NOW} />
      </MemoryRouter>
    )
    const pill = screen.getByTestId('chat-usage-pill-codex')
    expect(pill).toHaveTextContent('5h 99% · 7d 15%')
    expect(pill).toHaveAttribute('href', '/costs?tab=plans')

    const codexFiveExpired: ProviderModelLimits = {
      quota_windows: [
        {
          window_key: 'five_hour',
          label: '5-hour window',
          status: 'expired',
          used_percent: 99,
          resets_at_epoch: Math.floor(NOW / 1000) - 120,
          resets_at_iso: null,
          observed_at_epoch: Math.floor(NOW / 1000) - 7200,
          observed_at_iso: null,
          is_expired: true,
        },
        {
          window_key: 'seven_day',
          label: '7-day window',
          status: 'ok',
          used_percent: 15,
          resets_at_epoch: Math.floor(NOW / 1000) + 86400 * 5,
          resets_at_iso: null,
          observed_at_epoch: Math.floor(NOW / 1000) - 7200,
          observed_at_iso: null,
          is_expired: false,
        },
      ],
      model_limits: [],
    }
    rerender(
      <MemoryRouter>
        <ChatUsagePill provider="codex" limits={codexFiveExpired} nowMs={NOW} />
      </MemoryRouter>
    )
    expect(screen.getByTestId('chat-usage-pill-codex')).toHaveTextContent('5h -- · 7d 15%')
  })
})
