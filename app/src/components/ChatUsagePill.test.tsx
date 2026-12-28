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

  it('falls back to rolling 5h and 7d request counts for activity-only providers and links to /costs?tab=plans', () => {
    const limits: ProviderModelLimits = {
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

    render(
      <MemoryRouter>
        <ChatUsagePill provider="gemini" limits={limits} nowMs={NOW} />
      </MemoryRouter>
    )
    const link = screen.getByTestId('chat-usage-pill-gemini')
    expect(link).toHaveTextContent('5h 4 req · 7d 19 req')
    expect(link).toHaveAttribute('href', '/costs?tab=plans')
  })
})
