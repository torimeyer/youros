/** Shared number, token, currency, and date formatters for the Usage page. */

export function formatTokenCount(n: number | null | undefined): string {
  const val = Number(n ?? 0)
  if (!Number.isFinite(val) || val <= 0) return '0'
  if (val >= 1_000_000_000) return `${(val / 1_000_000_000).toFixed(1)}B`
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(1)}M`
  if (val >= 10_000) return `${Math.round(val / 1_000)}K`
  if (val >= 1_000) {
    const tenths = (val / 1_000).toFixed(1)
    return tenths.endsWith('.0') ? `${Math.round(val / 1_000)}K` : `${tenths}K`
  }
  return Math.round(val).toLocaleString('en-US')
}

export function formatUsd(amount: number | null | undefined, opts?: { approximate?: boolean }): string {
  const val = Number(amount ?? 0)
  const safe = Number.isFinite(val) && val >= 0 ? val : 0
  const prefix = opts?.approximate ? '~$' : '$'
  return `${prefix}${safe.toFixed(2)}`
}

export function formatShortDate(dateStr: string | null | undefined): string {
  const raw = (dateStr ?? '').trim()
  if (!raw || raw === 'unknown') return 'Unknown date'
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(raw)
  if (!match) return raw
  const d = new Date(`${raw}T00:00:00`)
  if (Number.isNaN(d.getTime())) return raw
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

export function formatDateTime(ts: string | null | undefined): string {
  const raw = (ts ?? '').trim()
  if (!raw) return 'Unknown time'
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw
  return d.toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

export function formatRelativeAge(epochSeconds: number | null | undefined, nowMs: number = Date.now()): string {
  if (epochSeconds === null || epochSeconds === undefined || !Number.isFinite(epochSeconds) || epochSeconds <= 0) {
    return 'Unknown time'
  }
  const diffSec = Math.max(0, Math.round(nowMs / 1000 - epochSeconds))
  if (diffSec < 60) return 'just now'
  const mins = Math.round(diffSec / 60)
  if (mins < 60) return `${mins}m ago`
  const hours = Math.round(mins / 60)
  if (hours < 48) return `${hours}h ago`
  const days = Math.round(hours / 24)
  return `${days}d ago`
}

export function formatCountdownUntil(epochSeconds: number | null | undefined, nowMs: number = Date.now()): string {
  if (epochSeconds === null || epochSeconds === undefined || !Number.isFinite(epochSeconds) || epochSeconds <= 0) {
    return 'Reset time unknown'
  }
  const diffSec = Math.round(epochSeconds - nowMs / 1000)
  if (diffSec <= 0) return 'Reset window passed'
  const totalMins = Math.ceil(diffSec / 60)
  if (totalMins < 60) return `Resets in ${totalMins}m`
  const hours = Math.floor(totalMins / 60)
  const mins = totalMins % 60
  if (hours < 24) {
    return mins > 0 ? `Resets in ${hours}h ${mins}m` : `Resets in ${hours}h`
  }
  const d = new Date(epochSeconds * 1000)
  if (Number.isNaN(d.getTime())) return 'Resets soon'
  return `Resets ${d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' })}`
}

export function getQuotaBarColor(usedPercent: number | null | undefined): string {
  if (usedPercent === null || usedPercent === undefined || !Number.isFinite(usedPercent)) {
    return 'bg-slate-400 dark:bg-slate-600'
  }
  const pct = Math.min(100, Math.max(0, Math.round(usedPercent)))
  if (pct >= 100) return 'bg-red-600 dark:bg-red-500'
  if (pct >= 90) return 'bg-orange-500 dark:bg-orange-400'
  if (pct >= 70) return 'bg-amber-500 dark:bg-amber-400'
  return 'bg-blue-600 dark:bg-blue-500'
}

export function getQuotaPercentTextColor(usedPercent: number | null | undefined): string {
  if (usedPercent === null || usedPercent === undefined || !Number.isFinite(usedPercent)) {
    return 'text-slate-600 dark:text-slate-400'
  }
  const pct = Math.min(100, Math.max(0, Math.round(usedPercent)))
  if (pct >= 100) return 'text-red-700 dark:text-red-400'
  if (pct >= 90) return 'text-orange-700 dark:text-orange-400'
  if (pct >= 70) return 'text-amber-700 dark:text-amber-400'
  return 'text-blue-700 dark:text-blue-400'
}

const MODEL_COLORS: Record<string, string> = {
  'claude-sonnet-4-5-20250929': 'bg-purple-500',
  'claude-opus-4-5-20250929': 'bg-pink-500',
  'claude-opus-4-6': 'bg-rose-500',
  'claude-opus-4-7': 'bg-rose-500',
  'claude-opus-5-5': 'bg-rose-500',
  'claude-opus-5-6': 'bg-rose-500',
  'claude-sonnet-4-6': 'bg-purple-500',
  'claude-sonnet-5-5': 'bg-purple-500',
  'claude-haiku-3-5-20241022': 'bg-cyan-500',
  'claude-haiku-4-5-20251001': 'bg-cyan-500',
  'claude-sonnet-4-20250514': 'bg-blue-500',
  'claude-opus-4-20250514': 'bg-rose-500',
}

export function getModelColor(model: string): string {
  if (MODEL_COLORS[model]) return MODEL_COLORS[model]
  const colors = ['bg-purple-500', 'bg-blue-500', 'bg-cyan-500', 'bg-pink-500', 'bg-orange-500', 'bg-green-500']
  let hash = 0
  for (let i = 0; i < model.length; i++) {
    hash = model.charCodeAt(i) + ((hash << 5) - hash)
  }
  return colors[Math.abs(hash) % colors.length]
}

export function getModelBadgeColor(model: string): string {
  const barColor = getModelColor(model)
  return (
    barColor.replace('-500', '-500/20') +
    ' ' +
    barColor.replace('bg-', 'text-').replace('-500', '-800 dark:' + barColor.replace('bg-', 'text-').replace('-500', '-300'))
  )
}

export function shortModelName(model: string): string {
  const trimmed = (model || '').trim().replace(/\[[^\]]*\]$/, '')
  if (!trimmed) return 'Unknown'
  const lower = trimmed.toLowerCase()

  if (lower === 'claude-code-subscription') return 'Claude Code (Plan)'
  if (lower === 'gemini-cli-subscription') return 'Gemini CLI (Plan)'
  if (lower === 'google-plan') return 'Google Plan'
  if (lower === 'antigravity' || lower === 'antigravity-unreported') return 'Antigravity (Plan)'
  if (lower.startsWith('antigravity-')) {
    const rest = trimmed
      .slice('antigravity-'.length)
      .split('-')
      .map((p) => p.charAt(0).toUpperCase() + p.slice(1))
      .join(' ')
    return `Antigravity ${rest} (Plan)`
  }
  if (lower === 'codex-subscription') return 'Codex (Plan)'
  if (lower === 'chatgpt-plan') return 'ChatGPT Plan'
  if (lower === 'codex-cli') return 'Codex CLI'
  if (lower === 'fable') return 'Fable'

  if (lower.startsWith('codex-')) {
    const rest = trimmed
      .split('-')
      .slice(1)
      .filter((p) => p.toLowerCase() !== 'latest')
    if (rest.length === 0) return 'Codex'
    return 'Codex ' + rest.map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(' ')
  }
  if (lower.startsWith('gpt-')) {
    const parts = trimmed.split('-')
    const version = parts[1] ?? ''
    const rest = parts
      .slice(2)
      .filter((p) => !(p.length === 8 && /^\d{8}$/.test(p)) && p.toLowerCase() !== 'latest')
    const suffix = rest.map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(' ')
    return suffix ? `GPT-${version} ${suffix}` : `GPT-${version}`
  }
  if (/^o[134](-|$)/.test(lower)) {
    const parts = trimmed.split('-')
    const base = parts[0].toLowerCase()
    const rest = parts
      .slice(1)
      .filter((p) => !(p.length === 8 && /^\d{8}$/.test(p)) && p.toLowerCase() !== 'latest')
    const suffix = rest.map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(' ')
    return suffix ? `${base} ${suffix}` : base
  }

  const parts = trimmed.split('-')
  if (parts.length >= 3 && parts[0].toLowerCase() === 'claude') {
    const family = parts[1].charAt(0).toUpperCase() + parts[1].slice(1)
    const versionParts: string[] = []
    for (let i = 2; i < parts.length; i++) {
      if (parts[i].length === 8 && /^\d{8}$/.test(parts[i])) break
      versionParts.push(parts[i])
    }
    const version = versionParts.join('.')
    return version ? `${family} ${version}` : family
  }
  if (parts[0].toLowerCase() === 'gemini') {
    return parts.map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(' ')
  }
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1)
}
