import { Link, useInRouterContext } from 'react-router-dom'
import type { ProviderModelLimits, QuotaWindowSnapshot } from '../pages/usage/types'
import { formatCountdownUntil } from '../pages/usage/usageFormatters'

export interface ChatUsagePillProps {
  provider: 'claude' | 'gemini' | 'codex'
  limits: ProviderModelLimits | null | undefined
  className?: string
  nowMs?: number
}

interface PillDisplay {
  text: string
  ariaLabel: string
  tone: 'neutral' | 'warn' | 'danger'
  title: string
}

const MISSING_MARK = '--'

export function formatHeaderUsagePill(
  limits: ProviderModelLimits | null | undefined,
  nowMs: number = Date.now()
): PillDisplay | null {
  if (!limits) return null
  const windows = limits.quota_windows ?? []
  const five = windows.find((w): w is QuotaWindowSnapshot => w.window_key === 'five_hour')
  const seven = windows.find((w): w is QuotaWindowSnapshot => w.window_key === 'seven_day')

  const fiveHit = five?.status === 'cooldown_rejected'
  const sevenHit = seven?.status === 'cooldown_rejected'
  const fiveOk = five?.status === 'ok' && five.used_percent != null
  const sevenOk = seven?.status === 'ok' && seven.used_percent != null

  if (fiveHit || sevenHit) {
    const parts: string[] = []
    const labelParts: string[] = []
    if (fiveHit && sevenHit) {
      parts.push('Limit hit')
      labelParts.push('5-hour and 7-day usage limits reached')
      const fiveReset = formatCountdownUntil(five?.resets_at_epoch ?? null, nowMs)
      const sevenReset = formatCountdownUntil(seven?.resets_at_epoch ?? null, nowMs)
      if (fiveReset) {
        parts.push(`5h ${fiveReset}`)
        labelParts.push(`5-hour ${fiveReset}`)
      }
      if (sevenReset) {
        parts.push(`7d ${sevenReset}`)
        labelParts.push(`7-day ${sevenReset}`)
      }
    } else if (fiveHit) {
      parts.push('5h limit hit')
      labelParts.push('5-hour usage limit reached')
      const reset = formatCountdownUntil(five?.resets_at_epoch ?? null, nowMs)
      if (reset) {
        parts.push(reset)
        labelParts.push(reset)
      }
      if (sevenOk) {
        const p = Math.round(seven!.used_percent!)
        parts.push(`7d ${p}%`)
        labelParts.push(`7-day usage ${p}% used`)
      } else {
        parts.push(`7d ${MISSING_MARK}`)
        labelParts.push('7-day usage unavailable')
      }
    } else {
      parts.push('7d limit hit')
      labelParts.push('7-day usage limit reached')
      const reset = formatCountdownUntil(seven?.resets_at_epoch ?? null, nowMs)
      if (reset) {
        parts.push(reset)
        labelParts.push(reset)
      }
      if (fiveOk) {
        const p = Math.round(five!.used_percent!)
        parts.push(`5h ${p}%`)
        labelParts.push(`5-hour usage ${p}% used`)
      } else {
        parts.push(`5h ${MISSING_MARK}`)
        labelParts.push('5-hour usage unavailable')
      }
    }
    return {
      text: parts.join(' · '),
      ariaLabel: `${labelParts.join(', ')}. Open Usage to see details.`,
      tone: 'danger',
      title: 'Usage limit reached. Open Usage to see details.',
    }
  }

  if (fiveOk || sevenOk) {
    const pcts: number[] = []
    const fivePct = fiveOk ? Math.round(five!.used_percent!) : null
    const sevenPct = sevenOk ? Math.round(seven!.used_percent!) : null
    if (fivePct !== null) pcts.push(fivePct)
    if (sevenPct !== null) pcts.push(sevenPct)
    const parts = [
      `5h ${fivePct !== null ? `${fivePct}%` : MISSING_MARK}`,
      `7d ${sevenPct !== null ? `${sevenPct}%` : MISSING_MARK}`,
    ]
    const labelParts = [
      fivePct !== null ? `5-hour usage ${fivePct}% used` : '5-hour usage unavailable',
      sevenPct !== null ? `7-day usage ${sevenPct}% used` : '7-day usage unavailable',
    ]
    const maxPct = Math.max(...pcts)
    const tone: PillDisplay['tone'] = maxPct >= 95 ? 'danger' : maxPct >= 80 ? 'warn' : 'neutral'
    return {
      text: parts.join(' · '),
      ariaLabel: `${labelParts.join(', ')}. Open Usage to see details.`,
      tone,
      title: 'Plan usage window. Open Usage to see details.',
    }
  }

  return null
}

const TONE_CLASSES: Record<PillDisplay['tone'], string> = {
  neutral:
    'border-slate-200 dark:border-slate-700 bg-slate-100/90 dark:bg-slate-800/80 text-slate-700 dark:text-slate-200 hover:bg-slate-200/80 dark:hover:bg-slate-700/80',
  warn:
    'border-amber-300 dark:border-amber-500/40 bg-amber-50 dark:bg-amber-500/15 text-amber-800 dark:text-amber-300 hover:bg-amber-100 dark:hover:bg-amber-500/25',
  danger:
    'border-red-300 dark:border-red-500/40 bg-red-50 dark:bg-red-500/15 text-red-700 dark:text-red-300 hover:bg-red-100 dark:hover:bg-red-500/25',
}

export default function ChatUsagePill({ provider, limits, className = '', nowMs }: ChatUsagePillProps) {
  const inRouter = useInRouterContext()
  const display = formatHeaderUsagePill(limits, nowMs)
  if (!display) return null

  const classes = `inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium tabular-nums shrink-0 transition-colors ${TONE_CLASSES[display.tone]} ${className}`

  if (inRouter) {
    return (
      <Link
        to="/costs?tab=plans"
        data-testid={`chat-usage-pill-${provider}`}
        aria-label={display.ariaLabel}
        title={display.title}
        className={classes}
      >
        {display.text}
      </Link>
    )
  }

  return (
    <span
      data-testid={`chat-usage-pill-${provider}`}
      aria-label={display.ariaLabel}
      title={display.title}
      className={classes}
    >
      {display.text}
    </span>
  )
}
