import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../lib/api'
import { announceClaudeChoice } from '../lib/claudeChoice'
import { apiFetch } from '../lib/remoteCsrf'
import { getSessionEpoch, isNativeIos } from '../lib/serverOrigin'
import { isDemoMode } from '../lib/demoMode'
import { formatCountdownUntil } from '../pages/usage/usageFormatters'
import type { ModelLimitSnapshot, ModelLimitsResponse } from '../pages/usage/types'

export type PickerProvider = 'claude' | 'gemini' | 'codex'
export type ClaudeTier = 'haiku' | 'sonnet' | 'opus'
export type ClaudePathway = 'auto' | 'claude_plan' | 'google_plan' | 'api_key'
export type GeminiPathway = 'auto' | 'antigravity' | 'gemini_cli' | 'api_key'
export type EffortLevel = 'low' | 'medium' | 'high' | 'xhigh'

export interface ChatModelOption {
  id: string
  label: string
  tier?: string
  description?: string
  accounts?: string[]
}

export interface PathwayOption {
  id: string
  label: string
  connected?: boolean
}

export interface ProviderModelOptions {
  default: string
  models: ChatModelOption[]
  pathways?: PathwayOption[]
  auto_paid_fallback_allowed?: boolean
  claude_plan_seen?: boolean
}

export type ChatOptionsCatalog = Record<PickerProvider, ProviderModelOptions>

export const CLAUDE_PATHWAY_STORAGE_KEY = 'youros_claude_pathway'
export const GEMINI_PATHWAY_STORAGE_KEY = 'youros_gemini_pathway'
export const MODEL_EFFORT_STORAGE_KEY = 'youros_model_effort_by_family'

export const EFFORT_ORDER: readonly EffortLevel[] = ['low', 'medium', 'high', 'xhigh']

export const EFFORT_LABELS: Record<EffortLevel, string> = {
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra high',
}

const EFFORT_SUFFIX_RE = /-(xhigh|high|medium|low)$/i
const LABEL_EFFORT_SUFFIX_RE = /\s*\((xhigh|extra high|high|medium|low)\)\s*$/i

export function getModelStorageKey(provider: PickerProvider): string {
  return `youros_${provider}_model`
}

export function isPickerProvider(value: string): value is PickerProvider {
  return value === 'claude' || value === 'gemini' || value === 'codex'
}

export function isClaudePathway(value: unknown): value is ClaudePathway {
  return (
    value === 'auto' ||
    value === 'claude_plan' ||
    value === 'google_plan' ||
    value === 'api_key'
  )
}

export function isGeminiPathway(value: unknown): value is GeminiPathway {
  return (
    value === 'auto' ||
    value === 'antigravity' ||
    value === 'gemini_cli' ||
    value === 'api_key'
  )
}

export function parseEffortVariant(
  modelId: string,
  label?: string,
): { familyId: string; familyLabel: string; effort: EffortLevel } | null {
  const trimmed = (modelId || '').trim()
  const match = EFFORT_SUFFIX_RE.exec(trimmed)
  if (!match) return null
  const effort = match[1].toLowerCase() as EffortLevel
  const familyId = trimmed.slice(0, match.index)
  const rawLabel = (label || formatFallbackModelId(familyId)).trim()
  let familyLabel = rawLabel.replace(LABEL_EFFORT_SUFFIX_RE, '').trim()
  if (familyId.toLowerCase().startsWith('claude-') && /^claude\s+/i.test(familyLabel)) {
    familyLabel = familyLabel.replace(/^claude\s+/i, '').trim()
  }
  return {
    familyId,
    familyLabel: familyLabel || formatFallbackModelId(familyId),
    effort,
  }
}

export const FALLBACK_CHAT_OPTIONS: ChatOptionsCatalog = {
  claude: {
    default: 'claude-sonnet-5-6',
    models: [
      { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-opus-5-5', label: 'Opus 5.5', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-fable-5-2', label: 'Fable 5.2', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-sonnet-5-5', label: 'Sonnet 5.5', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-haiku-5-5', label: 'Haiku 5.5', tier: 'haiku', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-opus-4-7', label: 'Opus 4.7', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-opus-4-6', label: 'Opus 4.6', tier: 'opus', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-sonnet-4-6', label: 'Sonnet 4.6', tier: 'sonnet', accounts: ['claude_plan', 'api_key'] },
      { id: 'claude-haiku-4-5-20251001', label: 'Haiku 4.5', tier: 'haiku', accounts: ['claude_plan', 'api_key'] },
    ],
    pathways: [
      { id: 'auto', label: 'Auto', connected: true },
      { id: 'claude_plan', label: 'Claude plan', connected: true },
      { id: 'google_plan', label: 'Google plan', connected: false },
      { id: 'api_key', label: 'API key', connected: true },
    ],
  },
  gemini: {
    default: 'gemini-3.1-pro',
    models: [
      { id: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro', tier: 'pro', accounts: ['gemini_cli', 'api_key'] },
      { id: 'gemini-3.5-flash', label: 'Gemini 3.5 Flash', tier: 'flash', accounts: ['gemini_cli', 'api_key'] },
      { id: 'gemini-3.1-flash-lite', label: 'Gemini 3.1 Flash Lite', tier: 'flash-lite', accounts: ['gemini_cli', 'api_key'] },
      { id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro', tier: 'pro', accounts: ['gemini_cli', 'api_key'] },
      { id: 'gemini-2.5-flash', label: 'Gemini 2.5 Flash', tier: 'flash', accounts: ['gemini_cli', 'api_key'] },
    ],
    pathways: [
      { id: 'auto', label: 'Auto', connected: true },
      { id: 'antigravity', label: 'Google plan', connected: true },
      { id: 'gemini_cli', label: 'Gemini CLI', connected: true },
      { id: 'api_key', label: 'API key', connected: true },
    ],
  },
  codex: {
    default: 'gpt-6.3-astra',
    models: [
      { id: 'gpt-6.3-astra', label: 'GPT-6.3-Astra', tier: 'default', accounts: ['chatgpt_plan'] },
      { id: 'gpt-6.2-astra', label: 'GPT-6.2-Astra', tier: 'default', accounts: ['chatgpt_plan'] },
      { id: 'gpt-6.2-sol', label: 'GPT-6.2-Sol', tier: 'default', accounts: ['chatgpt_plan'] },
      { id: 'gpt-6.1-terra', label: 'GPT-6.1 Terra', tier: 'default', accounts: ['chatgpt_plan'] },
      { id: 'gpt-6.1-sol', label: 'GPT-6.1-Sol', tier: 'default', accounts: ['chatgpt_plan'] },
    ],
    pathways: [{ id: 'chatgpt_plan', label: 'ChatGPT plan', connected: true }],
  },
}

const CLAUDE_PATHWAYS: Array<{
  value: ClaudePathway
  label: string
  shortLabel: string
  tooltip: string
}> = [
  {
    value: 'auto',
    label: 'Auto',
    shortLabel: 'Auto',
    tooltip: 'Uses your Claude plan. Asks before switching if it runs out.',
  },
  {
    value: 'claude_plan',
    label: 'Claude plan',
    shortLabel: 'Claude plan',
    tooltip: 'Use your Claude plan quota only',
  },
  {
    value: 'google_plan',
    label: 'Google plan',
    shortLabel: 'Google plan',
    tooltip: 'Runs through Antigravity and uses your Google plan, not your Claude plan',
  },
  {
    value: 'api_key',
    label: 'API key',
    shortLabel: 'API key',
    tooltip: 'Use your Anthropic API key (may incur API charges)',
  },
]

const GEMINI_PATHWAYS: Array<{
  value: GeminiPathway
  label: string
  shortLabel: string
  tooltip: string
}> = [
  {
    value: 'auto',
    label: 'Auto',
    shortLabel: 'Auto',
    tooltip: 'Uses your Google plan, then Gemini CLI if it runs out.',
  },
  {
    value: 'antigravity',
    label: 'Google plan',
    shortLabel: 'Google plan',
    tooltip: 'Use your Google plan quota (Antigravity)',
  },
  {
    value: 'gemini_cli',
    label: 'Gemini CLI',
    shortLabel: 'Gemini CLI',
    tooltip: 'Use your Gemini CLI quota',
  },
  {
    value: 'api_key',
    label: 'API key',
    shortLabel: 'API key',
    tooltip: 'Use your Gemini API key (may incur API charges)',
  },
]

const CLAUDE_AUTO_ORDER: readonly string[] = ['claude_plan', 'api_key']
const GEMINI_AUTO_ORDER: readonly string[] = ['antigravity', 'gemini_cli', 'api_key']

export function claudeTierFromModelId(
  modelId: string,
  tierHint?: string,
): ClaudeTier {
  if (tierHint === 'haiku' || tierHint === 'sonnet' || tierHint === 'opus') {
    return tierHint
  }
  const lower = (modelId || '').toLowerCase()
  if (lower.includes('haiku')) return 'haiku'
  if (lower.includes('opus') || lower.includes('fable')) return 'opus'
  return 'sonnet'
}

function plainModelDescription(
  provider: PickerProvider,
  option: ChatModelOption,
): string | null {
  if (option.description && option.description.trim()) {
    return option.description.trim()
  }
  const lowerId = option.id.toLowerCase()
  const tier = (option.tier || '').toLowerCase()

  if (provider === 'claude') {
    const resolvedTier = claudeTierFromModelId(option.id, tier)
    if (resolvedTier === 'opus') return 'Smartest, slower'
    if (resolvedTier === 'sonnet') return 'Balanced'
    if (resolvedTier === 'haiku') return 'Fastest'
    return null
  }

  if (provider === 'gemini') {
    // Do not invent capability claims for Antigravity Gemini families (Neon/Carbon/Helium/Hydrogen).
    if (
      tier === 'plan' ||
      lowerId.startsWith('gemini-4-neon') ||
      lowerId.startsWith('gemini-4-carbon') ||
      lowerId.startsWith('gemini-helium') ||
      lowerId.startsWith('gemini-4-hydrogen')
    ) {
      return null
    }
    if (tier === 'flash-lite' || lowerId.includes('flash-lite')) {
      return 'Fastest, for quick questions'
    }
    if (tier === 'flash' || lowerId.includes('-flash')) {
      return 'Fast, good for most things'
    }
    if (tier === 'pro' || lowerId.includes('-pro')) {
      return 'Smartest, slower'
    }
  }

  return null
}

function parseProviderBlock(
  raw: unknown,
  fallback: ProviderModelOptions,
): ProviderModelOptions {
  if (!raw || typeof raw !== 'object') return fallback
  const rawModels = Array.isArray(raw)
    ? raw
    : Array.isArray((raw as { models?: unknown }).models)
      ? (raw as { models: unknown[] }).models
      : null
  if (!rawModels || rawModels.length === 0) return fallback

  const parsed: ChatModelOption[] = []
  for (const item of rawModels) {
    if (!item || typeof item !== 'object') continue
    const rec = item as Record<string, unknown>
    const id = typeof rec.id === 'string' ? rec.id.trim() : ''
    if (!id) continue
    const label =
      (typeof rec.label === 'string' && rec.label.trim()) ||
      (typeof rec.name === 'string' && rec.name.trim()) ||
      id
    const tier = typeof rec.tier === 'string' ? rec.tier : undefined
    const description =
      typeof rec.description === 'string' ? rec.description : undefined
    const accounts = Array.isArray(rec.accounts)
      ? rec.accounts.filter((a): a is string => typeof a === 'string' && a.trim().length > 0)
      : undefined
    parsed.push({ id, label, tier, description, accounts })
  }
  if (parsed.length === 0) return fallback

  const obj = raw as Record<string, unknown>
  const defaultId =
    (typeof obj.default === 'string' && obj.default.trim()) ||
    (typeof obj.default_model === 'string' && obj.default_model.trim()) ||
    parsed[0].id

  let pathways: PathwayOption[] | undefined = undefined
  if (Array.isArray(obj.pathways)) {
    const parsedPathways: PathwayOption[] = []
    for (const p of obj.pathways) {
      if (!p || typeof p !== 'object') continue
      const pRec = p as Record<string, unknown>
      const id = typeof pRec.id === 'string' ? pRec.id.trim() : ''
      if (!id) continue
      const label =
        (typeof pRec.label === 'string' && pRec.label.trim()) || id
      const connected =
        typeof pRec.connected === 'boolean' ? pRec.connected : undefined
      parsedPathways.push({ id, label, connected })
    }
    if (parsedPathways.length > 0) {
      pathways = parsedPathways
    }
  }

  const autoPaidFallbackAllowed =
    typeof obj.auto_paid_fallback_allowed === 'boolean'
      ? obj.auto_paid_fallback_allowed
      : undefined
  const claudePlanSeen =
    typeof obj.claude_plan_seen === 'boolean' ? obj.claude_plan_seen : undefined

  return {
    default: defaultId,
    models: parsed,
    pathways,
    auto_paid_fallback_allowed: autoPaidFallbackAllowed,
    claude_plan_seen: claudePlanSeen,
  }
}

function parseChatOptionsResponse(data: unknown): ChatOptionsCatalog {
  if (!data || typeof data !== 'object') return FALLBACK_CHAT_OPTIONS
  const root = data as Record<string, unknown>
  const container =
    root.providers && typeof root.providers === 'object'
      ? (root.providers as Record<string, unknown>)
      : root
  return {
    claude: parseProviderBlock(container.claude, FALLBACK_CHAT_OPTIONS.claude),
    gemini: parseProviderBlock(container.gemini, FALLBACK_CHAT_OPTIONS.gemini),
    codex: parseProviderBlock(container.codex, FALLBACK_CHAT_OPTIONS.codex),
  }
}

let cachedCatalog: ChatOptionsCatalog | null = null
let inFlightCatalog: Promise<ChatOptionsCatalog> | null = null

export function getCachedChatOptions(): ChatOptionsCatalog | null {
  return cachedCatalog
}

export function resetChatOptionsCacheForTests(): void {
  cachedCatalog = null
  inFlightCatalog = null
}

const USAGE_CACHE_TTL_MS = 30_000

let cachedUsageLimits: {
  key: string
  fetchedAt: number
  data: ModelLimitsResponse
} | null = null
let inFlightUsageLimits: {
  key: string
  promise: Promise<ModelLimitsResponse | null>
} | null = null

export function resetUsageCacheForTest(): void {
  cachedUsageLimits = null
  inFlightUsageLimits = null
}

function getUsageCacheKey(): string {
  return `${isDemoMode() ? 'demo' : 'live'}:${getSessionEpoch()}`
}

function loadModelLimitsCached(): Promise<ModelLimitsResponse | null> {
  const key = getUsageCacheKey()
  if (
    cachedUsageLimits &&
    cachedUsageLimits.key === key &&
    Date.now() - cachedUsageLimits.fetchedAt < USAGE_CACHE_TTL_MS
  ) {
    return Promise.resolve(cachedUsageLimits.data)
  }
  if (inFlightUsageLimits && inFlightUsageLimits.key === key) {
    return inFlightUsageLimits.promise
  }

  const promise = Promise.resolve(api.get<ModelLimitsResponse>('/usage/model-limits'))
    .then((res) => {
      if (res && typeof res === 'object') {
        cachedUsageLimits = { key, fetchedAt: Date.now(), data: res }
        return res
      }
      return null
    })
    .catch(() => null)
    .finally(() => {
      if (inFlightUsageLimits?.key === key) {
        inFlightUsageLimits = null
      }
    })

  inFlightUsageLimits = { key, promise }
  return promise
}

function formatModelLimitHint(
  limit: ModelLimitSnapshot | undefined,
): { text: string; toneClass: string } | null {
  if (!limit) return null
  const fiveOk = limit.five_hour.status === 'ok' && limit.five_hour.used_percent != null
  const sevenOk = limit.seven_day.status === 'ok' && limit.seven_day.used_percent != null
  const fiveCooldown = limit.five_hour.status === 'cooldown_rejected'
  const sevenCooldown = limit.seven_day.status === 'cooldown_rejected'

  if (fiveCooldown || sevenCooldown) {
    const parts: string[] = []
    if (fiveCooldown && sevenCooldown) {
      const resetEpoch = limit.five_hour.resets_at_epoch ?? limit.seven_day.resets_at_epoch
      parts.push('Cooldown')
      if (resetEpoch) parts.push(formatCountdownUntil(resetEpoch))
    } else if (fiveCooldown) {
      parts.push('5h cooldown')
      if (limit.five_hour.resets_at_epoch) {
        parts.push(formatCountdownUntil(limit.five_hour.resets_at_epoch))
      }
      if (sevenOk) {
        parts.push(`7d ${Math.round(limit.seven_day.used_percent!)}%`)
      }
    } else {
      parts.push('7d cooldown')
      if (limit.seven_day.resets_at_epoch) {
        parts.push(formatCountdownUntil(limit.seven_day.resets_at_epoch))
      }
      if (fiveOk) {
        parts.push(`5h ${Math.round(limit.five_hour.used_percent!)}%`)
      }
    }
    return { text: parts.join(' · '), toneClass: 'text-red-600 dark:text-red-400' }
  }

  if (fiveOk || sevenOk) {
    const parts: string[] = []
    if (fiveOk) parts.push(`5h ${Math.round(limit.five_hour.used_percent!)}%`)
    if (sevenOk) parts.push(`7d ${Math.round(limit.seven_day.used_percent!)}%`)
    if (limit.five_hour.requests > 0) parts.push(`${limit.five_hour.requests} req`)
    const maxPct = Math.max(
      fiveOk ? limit.five_hour.used_percent! : 0,
      sevenOk ? limit.seven_day.used_percent! : 0,
    )
    const toneClass =
      maxPct >= 95
        ? 'text-red-600 dark:text-red-400'
        : maxPct >= 80
          ? 'text-amber-600 dark:text-amber-400'
          : 'text-slate-500 dark:text-slate-400'
    return { text: parts.join(' · '), toneClass }
  }

  if (limit.seven_day.requests > 0) {
    const count = limit.seven_day.requests
    return {
      text: `Used ${count} ${count === 1 ? 'time' : 'times'} this week`,
      toneClass: 'text-slate-500 dark:text-slate-400',
    }
  }

  if (limit.five_hour.requests > 0) {
    const count = limit.five_hour.requests
    return {
      text: `Used ${count} ${count === 1 ? 'time' : 'times'} recently`,
      toneClass: 'text-slate-500 dark:text-slate-400',
    }
  }

  return null
}

function formatFallbackModelId(modelId: string): string {
  const trimmed = modelId.trim()
  if (!trimmed) return ''
  const lower = trimmed.toLowerCase()
  if (lower.startsWith('gpt-')) {
    return trimmed
      .split('-')
      .map((part, idx) => {
        if (idx === 0) return 'GPT'
        if (/^\d/.test(part)) return part
        return part.charAt(0).toUpperCase() + part.slice(1)
      })
      .join('-')
  }
  if (lower.startsWith('gemini-')) {
    return trimmed
      .split('-')
      .map((part) => (/^\d/.test(part) ? part : part.charAt(0).toUpperCase() + part.slice(1)))
      .join(' ')
  }
  if (lower.startsWith('claude-')) {
    const parts = trimmed.slice('claude-'.length).split('-').filter(Boolean)
    const formatted: string[] = []
    for (let i = 0; i < parts.length; i++) {
      const part = parts[i]
      if (/^\d{8}$/.test(part)) continue
      if (/^\d+$/.test(part) && i + 1 < parts.length && /^\d+$/.test(parts[i + 1])) {
        formatted.push(`${part}.${parts[i + 1]}`)
        i++
      } else if (/^\d/.test(part)) {
        formatted.push(part)
      } else {
        formatted.push(part.charAt(0).toUpperCase() + part.slice(1))
      }
    }
    if (formatted.length > 0) return formatted.join(' ')
  }
  return trimmed
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((part) => (/^\d/.test(part) ? part : part.charAt(0).toUpperCase() + part.slice(1)))
    .join(' ')
}

/** Resolve a readable display label for a provider + model ID.
 *  Checks live cachedCatalog first, then FALLBACK_CHAT_OPTIONS, then formats
 *  unknown newly released model IDs cleanly. When modelId is empty or missing,
 *  falls back to the provider's default model label. */
export function resolveModelDisplayLabel(
  provider: string,
  modelId?: string | null,
): string | null {
  const normalized = (provider || '').trim().toLowerCase()
  if (!isPickerProvider(normalized)) return null

  const liveBlock = cachedCatalog?.[normalized]
  const fallbackBlock = FALLBACK_CHAT_OPTIONS[normalized]
  const requestedId = (modelId ?? '').trim()

  if (!requestedId) {
    const defaultId = (liveBlock?.default || fallbackBlock?.default || '').trim()
    if (!defaultId) return null
    const defaultMatch =
      liveBlock?.models.find((m) => m.id === defaultId) ??
      fallbackBlock?.models.find((m) => m.id === defaultId)
    return defaultMatch?.label ?? formatFallbackModelId(defaultId)
  }

  const liveMatch = liveBlock?.models.find((m) => m.id === requestedId)
  if (liveMatch?.label) return liveMatch.label

  const fallbackMatch = fallbackBlock?.models.find((m) => m.id === requestedId)
  if (fallbackMatch?.label) return fallbackMatch.label

  return formatFallbackModelId(requestedId)
}

export function loadChatOptionsOnce(): Promise<ChatOptionsCatalog> {
  if (cachedCatalog) return Promise.resolve(cachedCatalog)
  if (inFlightCatalog) return inFlightCatalog
  if (typeof fetch !== 'function') {
    cachedCatalog = FALLBACK_CHAT_OPTIONS
    return Promise.resolve(FALLBACK_CHAT_OPTIONS)
  }

  // Only a real answer from the backend is cached. A failed or non-ok
  // response (for example while the engine is still starting) shows the
  // fallback list for now and the next mount or picker open tries again.
  const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
  inFlightCatalog = Promise.resolve()
    .then(() => doFetch('/api/models/chat-options'))
    .then(async (res) => {
      if (!res || !res.ok) return null
      const json = await res.json()
      return parseChatOptionsResponse(json)
    })
    .catch(() => null)
    .then((catalog) => {
      inFlightCatalog = null
      if (catalog) {
        cachedCatalog = catalog
        return catalog
      }
      return FALLBACK_CHAT_OPTIONS
    })

  return inFlightCatalog
}

function readEffortMemory(): Record<string, EffortLevel> {
  if (isDemoMode()) return {}
  try {
    const raw = localStorage.getItem(MODEL_EFFORT_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return {}
    const clean: Record<string, EffortLevel> = {}
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof v === 'string' && (EFFORT_ORDER as readonly string[]).includes(v)) {
        clean[k] = v as EffortLevel
      }
    }
    return clean
  } catch {
    return {}
  }
}

function writeEffortMemory(map: Record<string, EffortLevel>): void {
  if (isDemoMode()) return
  try {
    localStorage.setItem(MODEL_EFFORT_STORAGE_KEY, JSON.stringify(map))
  } catch {
    /* ignore */
  }
}

interface EffortVariantEntry {
  effort: EffortLevel
  option: ChatModelOption
}

interface ModelGroupRow {
  familyId: string
  label: string
  primaryOption: ChatModelOption
  variants: EffortVariantEntry[]
}

function groupModelsWithEffort(models: ChatModelOption[]): ModelGroupRow[] {
  const groups: ModelGroupRow[] = []
  const byFamily = new Map<string, ModelGroupRow>()

  for (const option of models) {
    const parsed = parseEffortVariant(option.id, option.label)
    if (!parsed) {
      groups.push({
        familyId: option.id,
        label: option.label,
        primaryOption: option,
        variants: [],
      })
      continue
    }

    const existing = byFamily.get(parsed.familyId)
    if (existing) {
      if (!existing.variants.some((v) => v.effort === parsed.effort)) {
        existing.variants.push({ effort: parsed.effort, option })
      }
    } else {
      const row: ModelGroupRow = {
        familyId: parsed.familyId,
        label: parsed.familyLabel,
        primaryOption: option,
        variants: [{ effort: parsed.effort, option }],
      }
      byFamily.set(parsed.familyId, row)
      groups.push(row)
    }
  }

  for (const row of groups) {
    if (row.variants.length > 1) {
      row.variants.sort(
        (a, b) => EFFORT_ORDER.indexOf(a.effort) - EFFORT_ORDER.indexOf(b.effort),
      )
      const preferred =
        row.variants.find((v) => v.effort === 'high') ??
        row.variants.find((v) => v.effort === 'medium') ??
        row.variants[0]
      row.primaryOption = preferred.option
    }
  }

  return groups
}

function choosePreferredVariant(
  row: ModelGroupRow,
  effortByFamily: Record<string, EffortLevel>,
): ChatModelOption {
  if (row.variants.length === 0) return row.primaryOption
  const remembered = effortByFamily[row.familyId]
  if (remembered) {
    const match = row.variants.find((v) => v.effort === remembered)
    if (match) return match.option
  }
  return (
    row.variants.find((v) => v.effort === 'high')?.option ??
    row.variants.find((v) => v.effort === 'medium')?.option ??
    row.variants[0].option
  )
}

function isPathwayConnected(
  pathways: PathwayOption[] | undefined,
  id: string,
): boolean {
  if (!pathways || pathways.length === 0) return true
  const found = pathways.find((p) => p.id === id)
  if (!found || typeof found.connected !== 'boolean') return true
  return found.connected
}

function isClaudeAutoLockedToSignedOutPlan(
  provider: PickerProvider,
  pathways: PathwayOption[] | undefined,
  options?: Pick<ProviderModelOptions, 'auto_paid_fallback_allowed' | 'claude_plan_seen'>,
): boolean {
  return (
    provider === 'claude' &&
    !isPathwayConnected(pathways, 'claude_plan') &&
    options?.claude_plan_seen === true &&
    options?.auto_paid_fallback_allowed !== true
  )
}

function resolveEffectiveAccount(
  provider: PickerProvider,
  pathway: string,
  pathways: PathwayOption[] | undefined,
  options?: Pick<ProviderModelOptions, 'auto_paid_fallback_allowed' | 'claude_plan_seen'>,
): string {
  if (provider === 'codex') return 'chatgpt_plan'
  if (pathway !== 'auto') return pathway
  if (isClaudeAutoLockedToSignedOutPlan(provider, pathways, options)) {
    return 'claude_plan'
  }
  const order = provider === 'claude' ? CLAUDE_AUTO_ORDER : GEMINI_AUTO_ORDER
  const firstConnected = order.find((acct) => isPathwayConnected(pathways, acct))
  return firstConnected ?? order[0]
}

function filterModelsForAccount(
  models: ChatModelOption[],
  account: string,
): ChatModelOption[] {
  const matched = models.filter(
    (m) => !m.accounts || m.accounts.length === 0 || m.accounts.includes(account),
  )
  return matched.length > 0 ? matched : models
}

function findMatchingModelInAccount(
  provider: PickerProvider,
  currentModelId: string,
  accountModels: ChatModelOption[],
  effortByFamily: Record<string, EffortLevel>,
): ChatModelOption | null {
  if (accountModels.length === 0) return null
  const exact = accountModels.find((m) => m.id === currentModelId)
  if (exact) return exact

  const grouped = groupModelsWithEffort(accountModels)
  if (provider === 'claude') {
    const desiredTier = claudeTierFromModelId(currentModelId)
    const tierMatch = grouped.find(
      (g) => claudeTierFromModelId(g.primaryOption.id, g.primaryOption.tier) === desiredTier,
    )
    if (tierMatch) return choosePreferredVariant(tierMatch, effortByFamily)
  }
  return choosePreferredVariant(grouped[0], effortByFamily)
}

function getAutoExplanation(
  provider: PickerProvider,
  pathways: PathwayOption[] | undefined,
  options?: Pick<ProviderModelOptions, 'auto_paid_fallback_allowed' | 'claude_plan_seen'>,
): string | null {
  if (provider === 'claude') {
    const claudePlanOk = isPathwayConnected(pathways, 'claude_plan')
    const apiKeyOk = isPathwayConnected(pathways, 'api_key')
    const googlePlanOk = isPathwayConnected(pathways, 'google_plan')
    if (claudePlanOk) {
      return 'Uses your Claude plan. Asks before switching if it runs out.'
    }
    if (isClaudeAutoLockedToSignedOutPlan(provider, pathways, options)) {
      return 'Claude plan is signed out. Sign in again, or pick Google plan or API key.'
    }
    if (apiKeyOk) {
      return 'Uses your Anthropic API key because your Claude plan is not connected.'
    }
    if (googlePlanOk) {
      return 'Your Claude plan is not connected. Pick Google plan above, or connect Claude in Settings.'
    }
    return 'Connect your Claude plan or Anthropic API key in Settings.'
  }
  if (provider === 'gemini') {
    const agOk = isPathwayConnected(pathways, 'antigravity')
    const cliOk = isPathwayConnected(pathways, 'gemini_cli')
    const apiOk = isPathwayConnected(pathways, 'api_key')
    if (agOk && cliOk) {
      return 'Uses your Google plan, then Gemini CLI if it runs out.'
    }
    if (agOk) return 'Uses your Google plan.'
    if (cliOk) return 'Uses your Gemini CLI.'
    if (apiOk) return 'Uses your Gemini API key.'
    return 'Uses your Google plan, then Gemini CLI if it runs out.'
  }
  return null
}

function checkIsMobileViewport(): boolean {
  return typeof window !== 'undefined' && window.innerWidth < 1024
}

interface ChatModelPickerProps {
  provider: string
  hidden?: boolean
  selectedModelId: string
  onSelectModel: (modelId: string, tier?: string) => void
  claudePathway: ClaudePathway
  onSelectClaudePathway: (pathway: ClaudePathway) => void
  geminiPathway: GeminiPathway
  onSelectGeminiPathway: (pathway: GeminiPathway) => void
  align?: 'left' | 'right'
  persistChoice?: boolean
}

const TRIGGER_ACCENT: Record<PickerProvider, string> = {
  claude:
    'border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300 hover:bg-blue-500/15',
  gemini:
    'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/15',
  codex:
    'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300 hover:bg-amber-500/15',
}

const ACTIVE_RADIO_ACCENT: Record<PickerProvider, string> = {
  claude:
    'bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-500/35',
  gemini:
    'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/35',
  codex:
    'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/35',
}

const ACTIVE_CHIP_ACCENT: Record<PickerProvider, string> = {
  claude:
    'bg-blue-500/20 text-blue-700 dark:text-blue-200 border-blue-500/45',
  gemini:
    'bg-emerald-500/20 text-emerald-700 dark:text-emerald-200 border-emerald-500/45',
  codex:
    'bg-amber-500/20 text-amber-700 dark:text-amber-200 border-amber-500/45',
}

export function ChatModelPicker({
  provider,
  hidden = false,
  selectedModelId,
  onSelectModel,
  claudePathway,
  onSelectClaudePathway,
  geminiPathway,
  onSelectGeminiPathway,
  align = 'left',
  persistChoice = true,
}: ChatModelPickerProps) {
  const [open, setOpen] = useState(false)
  const [isMobile, setIsMobile] = useState<boolean>(checkIsMobileViewport)
  const [effortByFamily, setEffortByFamily] = useState<Record<string, EffortLevel>>(readEffortMemory)
  const [catalog, setCatalog] = useState<ChatOptionsCatalog>(
    () => cachedCatalog ?? FALLBACK_CHAT_OPTIONS,
  )
  const [usageLimits, setUsageLimits] = useState<ModelLimitsResponse | null>(() => {
    const key = getUsageCacheKey()
    if (
      cachedUsageLimits &&
      cachedUsageLimits.key === key &&
      Date.now() - cachedUsageLimits.fetchedAt < USAGE_CACHE_TTL_MS
    ) {
      return cachedUsageLimits.data
    }
    return null
  })
  const containerRef = useRef<HTMLDivElement>(null)
  const mobileSheetRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const handleResize = () => setIsMobile(checkIsMobileViewport())
    window.addEventListener('resize', handleResize)
    return () => window.removeEventListener('resize', handleResize)
  }, [])

  useEffect(() => {
    if (hidden) return
    let active = true
    loadChatOptionsOnce().then((loaded) => {
      if (active) setCatalog(loaded)
    })
    return () => {
      active = false
    }
  }, [hidden])

  // Retry the model list when the picker opens if no real answer is cached yet.
  useEffect(() => {
    if (!open || hidden || cachedCatalog) return
    let active = true
    loadChatOptionsOnce().then((loaded) => {
      if (active) setCatalog(loaded)
    })
    return () => {
      active = false
    }
  }, [open, hidden])

  // Lazily fetch per-model usage limits only when the popover opens.
  useEffect(() => {
    if (!open || hidden) return
    let active = true
    loadModelLimitsCached().then((loaded) => {
      if (active && loaded) setUsageLimits(loaded)
    })
    return () => {
      active = false
    }
  }, [open, hidden])

  // Close popover when switching providers or entering All mode.
  useEffect(() => {
    setOpen(false)
  }, [provider, hidden])

  // Close popover on Escape or outside click.
  useEffect(() => {
    if (!open) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false)
      }
    }
    const handleMouseDown = (event: MouseEvent) => {
      const target = event.target as Node
      if (
        containerRef.current &&
        !containerRef.current.contains(target) &&
        !(mobileSheetRef.current && mobileSheetRef.current.contains(target))
      ) {
        setOpen(false)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('mousedown', handleMouseDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('mousedown', handleMouseDown)
    }
  }, [open])

  const pickerProvider = isPickerProvider(provider) ? provider : null
  const providerOptions = pickerProvider ? catalog[pickerProvider] : null
  const activePathway =
    pickerProvider === 'claude'
      ? claudePathway
      : pickerProvider === 'gemini'
        ? geminiPathway
        : 'chatgpt_plan'

  const effectiveAccount = pickerProvider
    ? resolveEffectiveAccount(
        pickerProvider,
        activePathway,
        providerOptions?.pathways,
        providerOptions ?? undefined,
      )
    : ''

  const visibleModels = useMemo(() => {
    if (!providerOptions) return []
    return filterModelsForAccount(providerOptions.models, effectiveAccount)
  }, [providerOptions, effectiveAccount])

  const groupedModels = useMemo(
    () => groupModelsWithEffort(visibleModels),
    [visibleModels],
  )

  if (hidden || !pickerProvider || !providerOptions) {
    return null
  }

  const providerModelLimits = usageLimits?.[pickerProvider]?.model_limits ?? []
  const modelLimitsById = new Map(providerModelLimits.map((m) => [m.model_id, m]))

  const rawDefaultId = providerOptions.default
  const defaultInVisible = visibleModels.find((m) => m.id === rawDefaultId)?.id
  const effectiveModelId = selectedModelId || defaultInVisible || visibleModels[0]?.id || rawDefaultId
  const matchedModel =
    visibleModels.find((m) => m.id === effectiveModelId) ??
    providerOptions.models.find((m) => m.id === effectiveModelId) ??
    visibleModels[0] ??
    providerOptions.models[0]

  const parsedActiveEffort = matchedModel
    ? parseEffortVariant(matchedModel.id, matchedModel.label)
    : parseEffortVariant(effectiveModelId)

  const accountShortLabel =
    pickerProvider === 'claude'
      ? (CLAUDE_PATHWAYS.find((p) => p.value === claudePathway)?.shortLabel ?? 'Auto')
      : pickerProvider === 'gemini'
        ? (GEMINI_PATHWAYS.find((p) => p.value === geminiPathway)?.shortLabel ?? 'Auto')
        : 'ChatGPT plan'

  const triggerParts: string[] = parsedActiveEffort
    ? [parsedActiveEffort.familyLabel, EFFORT_LABELS[parsedActiveEffort.effort], accountShortLabel]
    : [matchedModel?.label ?? effectiveModelId, accountShortLabel]

  const visibleClaudePathways = CLAUDE_PATHWAYS.filter((item) =>
    isPathwayConnected(providerOptions.pathways, item.value),
  )
  const visibleGeminiPathways = GEMINI_PATHWAYS.filter((item) =>
    isPathwayConnected(providerOptions.pathways, item.value),
  )

  const hasUnconnectedAccount =
    pickerProvider === 'claude'
      ? CLAUDE_PATHWAYS.some(
          (item) =>
            item.value !== 'auto' && !isPathwayConnected(providerOptions.pathways, item.value),
        )
      : pickerProvider === 'gemini'
        ? GEMINI_PATHWAYS.some(
            (item) =>
              item.value !== 'auto' && !isPathwayConnected(providerOptions.pathways, item.value),
          )
        : false

  const isClaudePlanSignedOutAuto =
    activePathway === 'auto' &&
    isClaudeAutoLockedToSignedOutPlan(
      pickerProvider,
      providerOptions.pathways,
      providerOptions,
    )

  const accountNote =
    activePathway === 'auto'
      ? getAutoExplanation(pickerProvider, providerOptions.pathways, providerOptions)
      : pickerProvider === 'claude' && claudePathway === 'google_plan'
        ? 'Runs through Antigravity and uses your Google plan, not your Claude plan.'
        : null

  const recordEffortForOption = (option: ChatModelOption) => {
    const parsed = parseEffortVariant(option.id, option.label)
    if (!parsed) return
    setEffortByFamily((prev) => {
      if (prev[parsed.familyId] === parsed.effort) return prev
      const next = { ...prev, [parsed.familyId]: parsed.effort }
      writeEffortMemory(next)
      return next
    })
  }

  const handleModelClick = (option: ChatModelOption, persistOverride?: boolean) => {
    const shouldPersist = persistOverride ?? persistChoice
    recordEffortForOption(option)
    if (shouldPersist) {
      if (!isDemoMode()) {
        try {
          localStorage.setItem(getModelStorageKey(pickerProvider), option.id)
        } catch {
          /* ignore */
        }
      }
      const settingsField = `${pickerProvider}_model`
      Promise.resolve(api.patch('/settings', { [settingsField]: option.id })).catch(
        () => {},
      )
    }
    onSelectModel(option.id, option.tier)
  }

  const maybeSyncModelForAccount = (newPathway: string, forcePersist = false) => {
    const nextAccount = resolveEffectiveAccount(
      pickerProvider,
      newPathway,
      providerOptions.pathways,
      providerOptions,
    )
    const nextModels = filterModelsForAccount(providerOptions.models, nextAccount)
    if (nextModels.some((m) => m.id === effectiveModelId)) return
    const nextOption = findMatchingModelInAccount(
      pickerProvider,
      effectiveModelId,
      nextModels,
      effortByFamily,
    )
    if (nextOption && nextOption.id !== effectiveModelId) {
      handleModelClick(nextOption, forcePersist ? true : undefined)
    }
  }

  const handleClaudePathwayClick = (pathway: ClaudePathway) => {
    if (!isDemoMode()) {
      try {
        localStorage.setItem(CLAUDE_PATHWAY_STORAGE_KEY, pathway)
      } catch {
        /* ignore */
      }
    }
    Promise.resolve(api.patch('/settings', { claude_pathway: pathway })).catch(
      () => {},
    )
    onSelectClaudePathway(pathway)
    announceClaudeChoice({ pathway })
    maybeSyncModelForAccount(pathway, true)
  }

  const handleGeminiPathwayClick = (pathway: GeminiPathway) => {
    if (!isDemoMode()) {
      try {
        localStorage.setItem(GEMINI_PATHWAY_STORAGE_KEY, pathway)
      } catch {
        /* ignore */
      }
    }
    Promise.resolve(api.patch('/settings', { gemini_pathway: pathway })).catch(
      () => {},
    )
    onSelectGeminiPathway(pathway)
    maybeSyncModelForAccount(pathway)
  }

  const lookupGroupLimit = (group: ModelGroupRow): ModelLimitSnapshot | undefined => {
    if (group.variants.length > 0) {
      const activeVariant = group.variants.find((v) => v.option.id === effectiveModelId)
      if (activeVariant) {
        const direct = modelLimitsById.get(activeVariant.option.id)
        if (direct) return direct
      }
      for (const variant of group.variants) {
        const found = modelLimitsById.get(variant.option.id)
        if (found) return found
      }
      return undefined
    }
    return modelLimitsById.get(group.primaryOption.id)
  }

  const renderPickerContent = () => (
    <>
      {isMobile && (
        <div className="mb-2">
          <div className="mx-auto mb-2 h-1 w-10 rounded-full bg-slate-300 dark:bg-slate-600" aria-hidden="true" />
          <div className="flex items-center justify-between gap-2 px-1">
            <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Model and account
            </span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close model picker"
              className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center rounded-lg text-slate-500 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800 cursor-pointer"
            >
              Done
            </button>
          </div>
        </div>
      )}

      {/* Section 1: Account tabs first at top */}
      <div data-testid="chat-account-options">
        <div className="px-1.5 pb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
          Account
        </div>

        {pickerProvider === 'claude' && (
          <div
            className="flex flex-wrap gap-1"
            data-testid="claude-pathway-switcher"
          >
            {visibleClaudePathways.map((item) => {
              const active = claudePathway === item.value
              return (
                <button
                  key={item.value}
                  type="button"
                  data-testid={`claude-pathway-${item.value}`}
                  aria-pressed={active}
                  title={item.tooltip}
                  onClick={() => handleClaudePathwayClick(item.value)}
                  className={`${isMobile ? 'min-h-[44px] px-3 text-sm' : 'min-h-[32px] px-2.5 text-xs'} inline-flex items-center justify-center rounded-lg border font-medium transition-colors cursor-pointer ${
                    active
                      ? 'bg-blue-500/20 text-blue-700 dark:text-blue-300 border-blue-500/40'
                      : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                  }`}
                >
                  {item.label}
                </button>
              )
            })}
          </div>
        )}

        {pickerProvider === 'gemini' && (
          <div
            className="flex flex-wrap gap-1"
            data-testid="gemini-pathway-switcher"
          >
            {visibleGeminiPathways.map((item) => {
              const active = geminiPathway === item.value
              return (
                <button
                  key={item.value}
                  type="button"
                  data-testid={`gemini-pathway-${item.value}`}
                  aria-pressed={active}
                  title={item.tooltip}
                  onClick={() => handleGeminiPathwayClick(item.value)}
                  className={`${isMobile ? 'min-h-[44px] px-3 text-sm' : 'min-h-[32px] px-2.5 text-xs'} inline-flex items-center justify-center rounded-lg border font-medium transition-colors cursor-pointer ${
                    active
                      ? 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 border-emerald-500/40'
                      : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                  }`}
                >
                  {item.label}
                </button>
              )
            })}
          </div>
        )}

        {pickerProvider === 'codex' && (
          <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-amber-800 dark:text-amber-300">
            <span className="font-medium">ChatGPT plan</span>
            {!isNativeIos() && (
              <a
                href="https://chatgpt.com/settings/usage"
                target="_blank"
                rel="noreferrer"
                className="underline hover:opacity-80 shrink-0"
              >
                Manage usage
              </a>
            )}
          </div>
        )}

        {accountNote && (
          <p
            data-testid="chat-account-explanation"
            className={`mt-1.5 px-1.5 text-[11px] leading-snug ${
              isClaudePlanSignedOutAuto
                ? 'text-amber-700 dark:text-amber-300'
                : 'text-slate-500 dark:text-slate-400'
            }`}
          >
            {accountNote}
          </p>
        )}

        {hasUnconnectedAccount && (
          <div className="mt-1 px-1.5">
            <a
              href="/settings"
              data-testid="connect-another-account-link"
              className={`${isMobile ? 'min-h-[44px] inline-flex items-center text-xs' : 'text-[11px]'} text-blue-600 dark:text-blue-400 hover:underline`}
            >
              Connect another account
            </a>
          </div>
        )}
      </div>

      <div className="my-2 border-t border-slate-200 dark:border-slate-800" />

      {/* Section 2: Model list filtered to chosen account */}
      <div data-testid="chat-model-options">
        <div className="px-1.5 pb-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
          Model
        </div>
        <div
          role="radiogroup"
          aria-label="Model"
          className={`${isMobile ? '' : 'max-h-72 overflow-y-auto pr-0.5'} space-y-1`}
        >
          {groupedModels.map((group) => {
            const hasMultipleEfforts = group.variants.length > 1
            const activeVariant = hasMultipleEfforts
              ? group.variants.find((v) => v.option.id === effectiveModelId)
              : undefined
            const isSelected = hasMultipleEfforts
              ? Boolean(activeVariant)
              : group.primaryOption.id === effectiveModelId
            const displayOption = activeVariant?.option ?? group.primaryOption
            const description = plainModelDescription(pickerProvider, displayOption)
            const limitHint = formatModelLimitHint(lookupGroupLimit(group))

            return (
              <div key={group.familyId} className="space-y-1">
                <button
                  type="button"
                  role="radio"
                  aria-checked={isSelected}
                  data-testid={
                    hasMultipleEfforts
                      ? `chat-model-group-${group.familyId}`
                      : `chat-model-option-${group.primaryOption.id}`
                  }
                  onClick={() => {
                    if (hasMultipleEfforts) {
                      if (!isSelected) {
                        handleModelClick(choosePreferredVariant(group, effortByFamily))
                      }
                    } else {
                      handleModelClick(group.primaryOption)
                    }
                  }}
                  className={`w-full min-h-[44px] flex items-center justify-between gap-2 rounded-lg border px-2 py-1.5 text-left transition-colors cursor-pointer ${
                    isSelected
                      ? ACTIVE_RADIO_ACCENT[pickerProvider]
                      : 'border-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200'
                  }`}
                >
                  <span className="flex items-start gap-2 min-w-0">
                    <span
                      aria-hidden="true"
                      className={`inline-block w-2 h-2 rounded-full shrink-0 mt-1.5 ${
                        isSelected
                          ? 'bg-current'
                          : 'border border-slate-400 dark:border-slate-500'
                      }`}
                    />
                    <span className="flex flex-col min-w-0">
                      <span className="font-medium truncate">{group.label}</span>
                      {description && (
                        <span className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                          {description}
                        </span>
                      )}
                      {limitHint && (
                        <span className={`text-[11px] truncate tabular-nums ${limitHint.toneClass}`}>
                          {limitHint.text}
                        </span>
                      )}
                    </span>
                  </span>
                </button>

                {hasMultipleEfforts && isSelected && (
                  <div
                    role="radiogroup"
                    aria-label={`${group.label} effort`}
                    data-testid={`chat-model-effort-row-${group.familyId}`}
                    className="flex flex-wrap items-center gap-1 pl-5 pb-1"
                  >
                    {group.variants.map((variant) => {
                      const variantSelected = variant.option.id === effectiveModelId
                      return (
                        <button
                          key={variant.option.id}
                          type="button"
                          role="radio"
                          aria-checked={variantSelected}
                          data-testid={`chat-model-option-${variant.option.id}`}
                          data-effort={variant.effort}
                          onClick={() => handleModelClick(variant.option)}
                          className={`${isMobile ? 'min-h-[44px] px-3 text-xs' : 'min-h-[28px] px-2 text-[11px]'} inline-flex items-center justify-center rounded-md border font-medium transition-colors cursor-pointer ${
                            variantSelected
                              ? ACTIVE_CHIP_ACCENT[pickerProvider]
                              : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                          }`}
                        >
                          {EFFORT_LABELS[variant.effort]}
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>
    </>
  )

  return (
    <div ref={containerRef} className="relative inline-flex items-center min-w-0 max-w-full">
      {pickerProvider === 'codex' && (
        <span className="sr-only" data-testid="chatgpt-plan-in-use">
          Using ChatGPT plan
        </span>
      )}
      <button
        type="button"
        data-testid="chat-model-picker-trigger"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((prev) => !prev)}
        title={`Choose ${pickerProvider} model and account`}
        className={`inline-flex items-center gap-1 h-7 rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer max-w-[240px] min-w-0 ${TRIGGER_ACCENT[pickerProvider]}`}
      >
        <span className="truncate min-w-0">
          {triggerParts.map((part, idx) => (
            <span key={`${part}-${idx}`}>
              {idx > 0 && (
                <span className="mx-1 opacity-50" aria-hidden="true">
                  ·
                </span>
              )}
              <span>{part}</span>
            </span>
          ))}
        </span>
        <svg
          aria-hidden="true"
          viewBox="0 0 12 12"
          className={`w-3 h-3 shrink-0 transition-transform ${open ? 'rotate-180' : ''}`}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.75"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M3 4.5 6 7.5 9 4.5" />
        </svg>
      </button>

      {open &&
        isMobile &&
        (() => {
          const mobileSheet = (
            <>
              <div
                data-testid="chat-model-picker-backdrop"
                className="fixed inset-0 z-50 bg-slate-950/40"
                onClick={() => setOpen(false)}
              />
              <div
                ref={mobileSheetRef}
                role="dialog"
                aria-modal="true"
                aria-label="Model and account options"
                data-testid="chat-model-picker-popover"
                data-layout="bottom-sheet"
                className="fixed inset-x-0 bottom-0 z-[60] w-full max-h-[82dvh] overflow-y-auto rounded-t-2xl border-t border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-2xl p-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] text-xs text-slate-700 dark:text-slate-200"
              >
                {renderPickerContent()}
              </div>
            </>
          )
          return typeof document !== 'undefined'
            ? createPortal(mobileSheet, document.body)
            : mobileSheet
        })()}

      {open && !isMobile && (
        <div
          role="dialog"
          aria-label="Model and account options"
          data-testid="chat-model-picker-popover"
          data-layout="popover"
          className={`absolute bottom-full ${align === 'right' ? 'right-0' : 'left-0'} mb-1.5 z-50 w-72 sm:w-80 max-w-[calc(100vw-1.5rem)] max-h-[calc(100dvh-9rem)] overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-lg p-2.5 text-xs text-slate-700 dark:text-slate-200`}
        >
          {renderPickerContent()}
        </div>
      )}
    </div>
  )
}
