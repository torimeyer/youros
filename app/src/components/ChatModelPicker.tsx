import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { announceClaudeChoice } from '../lib/claudeChoice'
import { apiFetch } from '../lib/remoteCsrf'
import { getSessionEpoch, isNativeIos } from '../lib/serverOrigin'
import { isDemoMode } from '../lib/demoMode'
import { formatCountdownUntil } from '../pages/usage/usageFormatters'
import type { ModelLimitSnapshot, ModelLimitsResponse } from '../pages/usage/types'

export type PickerProvider = 'claude' | 'gemini' | 'codex'
export type ClaudeTier = 'haiku' | 'sonnet' | 'opus'
export type ClaudePathway = 'auto' | 'claude_plan' | 'api_key'
export type GeminiPathway = 'auto' | 'antigravity' | 'gemini_cli' | 'api_key'

export interface ChatModelOption {
  id: string
  label: string
  tier?: string
  description?: string
}

export interface ProviderModelOptions {
  default: string
  models: ChatModelOption[]
}

export type ChatOptionsCatalog = Record<PickerProvider, ProviderModelOptions>

export const CLAUDE_PATHWAY_STORAGE_KEY = 'youros_claude_pathway'
export const GEMINI_PATHWAY_STORAGE_KEY = 'youros_gemini_pathway'

export function getModelStorageKey(provider: PickerProvider): string {
  return `youros_${provider}_model`
}

export function isPickerProvider(value: string): value is PickerProvider {
  return value === 'claude' || value === 'gemini' || value === 'codex'
}

export function isClaudePathway(value: unknown): value is ClaudePathway {
  return value === 'auto' || value === 'claude_plan' || value === 'api_key'
}

export function isGeminiPathway(value: unknown): value is GeminiPathway {
  return (
    value === 'auto' ||
    value === 'antigravity' ||
    value === 'gemini_cli' ||
    value === 'api_key'
  )
}

export const FALLBACK_CHAT_OPTIONS: ChatOptionsCatalog = {
  claude: {
    default: 'claude-sonnet-5-6',
    models: [
      { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus' },
      { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet' },
      { id: 'claude-opus-5-5', label: 'Opus 5.5', tier: 'opus' },
      { id: 'claude-fable-5-2', label: 'Fable 5.2', tier: 'opus' },
      { id: 'claude-sonnet-5-5', label: 'Sonnet 5.5', tier: 'sonnet' },
      { id: 'claude-haiku-5-5', label: 'Haiku 5.5', tier: 'haiku' },
      { id: 'claude-opus-4-7', label: 'Opus 4.7', tier: 'opus' },
      { id: 'claude-opus-4-6', label: 'Opus 4.6', tier: 'opus' },
      { id: 'claude-sonnet-4-6', label: 'Sonnet 4.6', tier: 'sonnet' },
      { id: 'claude-haiku-4-5-20251001', label: 'Haiku 4.5', tier: 'haiku' },
    ],
  },
  gemini: {
    default: 'gemini-3.1-pro',
    models: [
      { id: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro', tier: 'pro' },
      { id: 'gemini-3.5-flash', label: 'Gemini 3.5 Flash', tier: 'flash' },
      { id: 'gemini-3.1-flash-lite', label: 'Gemini 3.1 Flash Lite', tier: 'flash-lite' },
      { id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro', tier: 'pro' },
      { id: 'gemini-2.5-flash', label: 'Gemini 2.5 Flash', tier: 'flash' },
    ],
  },
  codex: {
    default: 'gpt-6.3-astra',
    models: [
      { id: 'gpt-6.3-astra', label: 'GPT-6.3-Astra', tier: 'default' },
      { id: 'gpt-6.2-astra', label: 'GPT-6.2-Astra', tier: 'default' },
      { id: 'gpt-6.2-sol', label: 'GPT-6.2-Sol', tier: 'default' },
      { id: 'gpt-6.1-terra', label: 'GPT-6.1 Terra', tier: 'default' },
      { id: 'gpt-6.1-sol', label: 'GPT-6.1-Sol', tier: 'default' },
    ],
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
    label: 'Auto (Claude plan first)',
    shortLabel: 'Plan',
    tooltip: 'Automatic: uses your Claude plan first',
  },
  {
    value: 'claude_plan',
    label: 'Claude plan',
    shortLabel: 'Plan',
    tooltip: 'Use your Claude plan quota only',
  },
  {
    value: 'api_key',
    label: 'API key (paid)',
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
    tooltip: 'Automatic: uses your Google plan first, then Gemini CLI',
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
    parsed.push({ id, label, tier, description })
  }
  if (parsed.length === 0) return fallback

  const obj = raw as Record<string, unknown>
  const defaultId =
    (typeof obj.default === 'string' && obj.default.trim()) ||
    (typeof obj.default_model === 'string' && obj.default_model.trim()) ||
    parsed[0].id
  return { default: defaultId, models: parsed }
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

  if (limit.five_hour.requests > 0 || limit.seven_day.requests > 0) {
    return {
      text: `Last 5h: ${limit.five_hour.requests} req · 7d: ${limit.seven_day.requests} req`,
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

function loadChatOptionsOnce(): Promise<ChatOptionsCatalog> {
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
}: ChatModelPickerProps) {
  const [open, setOpen] = useState(false)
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
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target as Node)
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

  if (hidden || !isPickerProvider(provider)) {
    return null
  }

  const providerOptions = catalog[provider]
  const providerModelLimits = usageLimits?.[provider]?.model_limits ?? []
  const modelLimitsById = new Map(providerModelLimits.map((m) => [m.model_id, m]))
  const effectiveModelId = selectedModelId || providerOptions.default
  const matchedModel =
    providerOptions.models.find((m) => m.id === effectiveModelId) ??
    providerOptions.models[0]
  const activeModelLabel = matchedModel?.label ?? effectiveModelId

  const accountShortLabel =
    provider === 'claude'
      ? (CLAUDE_PATHWAYS.find((p) => p.value === claudePathway)?.shortLabel ?? 'Plan')
      : provider === 'gemini'
        ? (GEMINI_PATHWAYS.find((p) => p.value === geminiPathway)?.shortLabel ?? 'Auto')
        : 'ChatGPT plan'

  const handleModelClick = (option: ChatModelOption) => {
    if (!isDemoMode()) {
      try {
        localStorage.setItem(getModelStorageKey(provider), option.id)
      } catch {
        /* ignore */
      }
    }
    const settingsField = `${provider}_model`
    Promise.resolve(api.patch('/settings', { [settingsField]: option.id })).catch(
      () => {},
    )
    onSelectModel(option.id, option.tier)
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
  }

  return (
    <div ref={containerRef} className="relative inline-flex items-center min-w-0 max-w-full">
      {provider === 'codex' && (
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
        title={`Choose ${provider} model and account`}
        className={`inline-flex items-center gap-1 h-7 rounded-lg border px-2 py-1 text-xs font-medium transition-colors cursor-pointer max-w-[200px] min-w-0 ${TRIGGER_ACCENT[provider]}`}
      >
        <span className="truncate min-w-0">
          <span>{activeModelLabel}</span>
          <span className="mx-1 opacity-50" aria-hidden="true">
            ·
          </span>
          <span>{accountShortLabel}</span>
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

      {open && (
        <div
          role="dialog"
          aria-label="Model and account options"
          data-testid="chat-model-picker-popover"
          className={`absolute bottom-full ${align === 'right' ? 'right-0' : 'left-0'} mb-1.5 z-50 w-72 sm:w-80 max-w-[calc(100vw-1.5rem)] max-h-[calc(100dvh-9rem)] overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-lg p-2.5 text-xs text-slate-700 dark:text-slate-200`}
        >
          {/* Section 1: Model */}
          <div data-testid="chat-model-options">
            <div className="px-1.5 pb-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
              Model
            </div>
            <div
              role="radiogroup"
              aria-label="Model"
              className="max-h-72 overflow-y-auto space-y-0.5 pr-0.5"
            >
              {providerOptions.models.map((option) => {
                const isSelected = option.id === effectiveModelId
                const limitHint = formatModelLimitHint(modelLimitsById.get(option.id))
                return (
                  <button
                    key={option.id}
                    type="button"
                    role="radio"
                    aria-checked={isSelected}
                    data-testid={`chat-model-option-${option.id}`}
                    onClick={() => handleModelClick(option)}
                    className={`w-full min-h-[44px] flex items-center justify-between gap-2 rounded-lg border px-2 py-1.5 text-left transition-colors cursor-pointer ${
                      isSelected
                        ? ACTIVE_RADIO_ACCENT[provider]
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
                        <span className="font-medium truncate">{option.label}</span>
                        {limitHint && (
                          <span className={`text-xs truncate tabular-nums ${limitHint.toneClass}`}>
                            {limitHint.text}
                          </span>
                        )}
                      </span>
                    </span>
                    {option.tier && option.tier !== 'default' && (
                      <span className="text-[10px] uppercase tracking-wide opacity-70 shrink-0">
                        {option.tier}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          </div>

          <div className="my-2 border-t border-slate-200 dark:border-slate-800" />

          {/* Section 2: Account / Quota */}
          <div data-testid="chat-account-options">
            <div className="px-1.5 pb-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
              Account / Quota
            </div>

            {provider === 'claude' && (
              <div className="flex flex-col gap-1" data-testid="claude-pathway-switcher">
                {CLAUDE_PATHWAYS.map((item) => {
                  const active = claudePathway === item.value
                  return (
                    <button
                      key={item.value}
                      type="button"
                      data-testid={`claude-pathway-${item.value}`}
                      aria-pressed={active}
                      title={item.tooltip}
                      onClick={() => handleClaudePathwayClick(item.value)}
                      className={`w-full flex items-center justify-between rounded-lg border px-2 py-1.5 text-left font-medium transition-colors cursor-pointer ${
                        active
                          ? 'bg-blue-500/20 text-blue-700 dark:text-blue-300 border-blue-500/40'
                          : 'border-transparent text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                      }`}
                    >
                      <span>{item.label}</span>
                      {active && (
                        <span className="text-[10px] font-semibold uppercase">Active</span>
                      )}
                    </button>
                  )
                })}
              </div>
            )}

            {provider === 'gemini' && (
              <div className="flex flex-col gap-1" data-testid="gemini-pathway-switcher">
                {GEMINI_PATHWAYS.map((item) => {
                  const active = geminiPathway === item.value
                  return (
                    <button
                      key={item.value}
                      type="button"
                      data-testid={`gemini-pathway-${item.value}`}
                      aria-pressed={active}
                      title={item.tooltip}
                      onClick={() => handleGeminiPathwayClick(item.value)}
                      className={`w-full flex items-center justify-between rounded-lg border px-2 py-1.5 text-left font-medium transition-colors cursor-pointer ${
                        active
                          ? 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 border-emerald-500/40'
                          : 'border-transparent text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                      }`}
                    >
                      <span>{item.label}</span>
                      {active && (
                        <span className="text-[10px] font-semibold uppercase">Active</span>
                      )}
                    </button>
                  )
                })}
              </div>
            )}

            {provider === 'codex' && (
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
          </div>
        </div>
      )}
    </div>
  )
}
