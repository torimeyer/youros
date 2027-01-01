import { PROVIDER_NAMES, type LiveChat, type LiveChatMessage, type Provider } from './liveChats'
import type { ModelLimitsResponse, ProviderModelLimits, QuotaWindowSnapshot } from '../pages/usage/types'

export const MAX_CONTINUED_MESSAGES = 18
export const MAX_CONTINUED_CHARS = 50_000
export const MAX_CHAT_TABS = 25
export const TRUNCATED_MESSAGE_NOTE = '[Earlier part of this message was trimmed]'

const ALL_PROVIDERS: Provider[] = ['claude', 'codex', 'gemini']

export interface ContinuedArtifact {
  path: string
  name: string
  label: string
  kind: import('../components/ChatWorkspacePane').WorkspaceFileKind
}

export interface ContinuedFromMeta {
  app: string
  id: string
  title: string
  sourcePath?: string
  artifacts?: ContinuedArtifact[]
}

export interface ContinuedChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  timestamp?: string
  model?: Provider
}

export interface ExistingTabSummary {
  id: string
  continued_from?: { id?: string | null } | null
}

export interface BuildContinuedChatDraftInput {
  chat: LiveChat & { sourcePath?: string; source_path?: string }
  messages: LiveChatMessage[]
  existingTabs: ExistingTabSummary[]
  modelLimits?: ModelLimitsResponse | null
  availableProviders?: Provider[] | null
  artifacts?: ContinuedArtifact[] | null
}

export type ContinuedChatDraft =
  | {
      kind: 'reopen'
      tabId: string
    }
  | {
      kind: 'prefill_draft'
      draftText: string
      provider: Provider
      recommendedProvider: Provider
      continued_from: ContinuedFromMeta
      limitWarning: string | null
      alternativeProviders: Provider[]
      willEvictOldest: boolean
    }
  | {
      kind: 'create'
      title: string
      provider: Provider
      recommendedProvider: Provider
      messages: ContinuedChatMessage[]
      continued_from: ContinuedFromMeta
      limitWarning: string | null
      alternativeProviders: Provider[]
      willEvictOldest: boolean
      trimmedCount: number
    }

let idCounter = 0

function makeUniqueMessageId(): string {
  idCounter += 1
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `cont-${crypto.randomUUID()}`
  }
  return `cont-${Date.now()}-${idCounter}-${Math.random().toString(36).slice(2, 8)}`
}

interface LimitEvaluation {
  atLimit: boolean
  fiveHourAtLimit: boolean
  weeklyAtLimit: boolean
}

function isWindowAtLimit(
  status: QuotaWindowSnapshot['status'] | undefined,
  usedPercent: number | null | undefined,
  isExpired: boolean | undefined,
): boolean {
  if (isExpired) return false
  if (status === 'cooldown_rejected') return true
  if (status === 'ok' && typeof usedPercent === 'number' && usedPercent >= 100) return true
  return false
}

function evaluateProviderLimits(
  providerLimits: ProviderModelLimits | undefined | null,
): LimitEvaluation {
  if (!providerLimits) {
    return { atLimit: false, fiveHourAtLimit: false, weeklyAtLimit: false }
  }

  let fiveHourAtLimit = false
  let weeklyAtLimit = false

  if (Array.isArray(providerLimits.quota_windows) && providerLimits.quota_windows.length > 0) {
    for (const win of providerLimits.quota_windows) {
      if (isWindowAtLimit(win.status, win.used_percent, win.is_expired)) {
        if (win.window_key === 'five_hour') fiveHourAtLimit = true
        if (win.window_key === 'seven_day') weeklyAtLimit = true
      }
    }
  }

  if (
    !fiveHourAtLimit &&
    !weeklyAtLimit &&
    Array.isArray(providerLimits.model_limits) &&
    providerLimits.model_limits.length > 0
  ) {
    for (const model of providerLimits.model_limits) {
      if (isWindowAtLimit(model.five_hour?.status, model.five_hour?.used_percent, model.five_hour?.is_expired)) {
        fiveHourAtLimit = true
      }
      if (isWindowAtLimit(model.seven_day?.status, model.seven_day?.used_percent, model.seven_day?.is_expired)) {
        weeklyAtLimit = true
      }
    }
  }

  return {
    atLimit: fiveHourAtLimit || weeklyAtLimit,
    fiveHourAtLimit,
    weeklyAtLimit,
  }
}

function resolveProviderAdvice(
  targetProvider: Provider,
  modelLimits: ModelLimitsResponse | null | undefined,
  availableProviders: Provider[] | null | undefined,
): {
  recommendedProvider: Provider
  limitWarning: string | null
  alternativeProviders: Provider[]
} {
  const hasAvailabilityList = Array.isArray(availableProviders)
  const isConnected = !hasAvailabilityList || availableProviders.includes(targetProvider)
  const targetLimits = evaluateProviderLimits(modelLimits?.[targetProvider])

  if (isConnected && !targetLimits.atLimit) {
    return {
      recommendedProvider: targetProvider,
      limitWarning: null,
      alternativeProviders: [],
    }
  }

  const alternativeProviders = ALL_PROVIDERS.filter((candidate) => {
    if (candidate === targetProvider) return false
    if (hasAvailabilityList && !availableProviders.includes(candidate)) return false
    return !evaluateProviderLimits(modelLimits?.[candidate]).atLimit
  })

  const providerName = PROVIDER_NAMES[targetProvider]
  let limitWarning: string
  if (!isConnected) {
    limitWarning = `${providerName} is not connected in yourOS.`
  } else if (targetLimits.fiveHourAtLimit && targetLimits.weeklyAtLimit) {
    limitWarning = `${providerName} is at its 5-hour and weekly limits.`
  } else if (targetLimits.fiveHourAtLimit) {
    limitWarning = `${providerName} is at its 5-hour limit.`
  } else {
    limitWarning = `${providerName} is at its weekly limit.`
  }

  return {
    recommendedProvider: alternativeProviders[0] ?? targetProvider,
    limitWarning,
    alternativeProviders,
  }
}

function formatMessageText(msg: LiveChatMessage): string {
  const trimmed = msg.text.trim()
  if (msg.truncated) {
    return `${TRUNCATED_MESSAGE_NOTE}\n\n${trimmed}`
  }
  return trimmed
}

/**
 * Build the payload for continuing an external AI chat inside yourOS.
 * Pure helper with no side effects so it can be verified directly in tests.
 */
export function buildContinuedChatDraft({
  chat,
  messages,
  existingTabs,
  modelLimits = null,
  availableProviders = null,
  artifacts = null,
}: BuildContinuedChatDraftInput): ContinuedChatDraft {
  const existing = existingTabs.find(
    (tab) => Boolean(tab.continued_from?.id) && tab.continued_from?.id === chat.id,
  )
  if (existing) {
    return {
      kind: 'reopen',
      tabId: existing.id,
    }
  }

  const sourcePath = chat.sourcePath ?? chat.source_path
  const continued_from: ContinuedFromMeta = {
    app: chat.app,
    id: chat.id,
    title: chat.title,
    ...(sourcePath ? { sourcePath } : {}),
    ...(artifacts && artifacts.length > 0 ? { artifacts } : {}),
  }

  const advice = resolveProviderAdvice(chat.provider, modelLimits, availableProviders)
  const willEvictOldest = existingTabs.length >= MAX_CHAT_TABS

  const nonEmpty = messages.filter((msg) => Boolean(msg.text && msg.text.trim()))
  const hasAssistantReply = nonEmpty.some((msg) => msg.role === 'assistant')

  if (!hasAssistantReply) {
    const lastUser = [...nonEmpty].reverse().find((msg) => msg.role === 'user')
    return {
      kind: 'prefill_draft',
      draftText: lastUser ? formatMessageText(lastUser) : '',
      provider: chat.provider,
      recommendedProvider: advice.recommendedProvider,
      continued_from,
      limitWarning: advice.limitWarning,
      alternativeProviders: advice.alternativeProviders,
      willEvictOldest,
    }
  }

  // Keep newest messages up to MAX_CONTINUED_MESSAGES and MAX_CONTINUED_CHARS.
  const selectedReversed: Array<{ source: LiveChatMessage; content: string }> = []
  let totalChars = 0

  for (let i = nonEmpty.length - 1; i >= 0; i -= 1) {
    if (selectedReversed.length >= MAX_CONTINUED_MESSAGES) break
    const source = nonEmpty[i]
    let content = formatMessageText(source)

    if (selectedReversed.length === 0 && content.length > MAX_CONTINUED_CHARS) {
      // Never return an empty list if a single newest message exceeds the cap.
      content = content.slice(content.length - MAX_CONTINUED_CHARS)
      selectedReversed.push({ source, content })
      totalChars += content.length
      break
    }

    if (totalChars + content.length > MAX_CONTINUED_CHARS) {
      break
    }

    selectedReversed.push({ source, content })
    totalChars += content.length
  }

  selectedReversed.reverse()

  const continuedMessages: ContinuedChatMessage[] = selectedReversed.map(({ source, content }) => ({
    id: makeUniqueMessageId(),
    role: source.role,
    content,
    ...(source.timestamp ? { timestamp: source.timestamp } : {}),
    ...(source.role === 'assistant' ? { model: chat.provider } : {}),
  }))

  return {
    kind: 'create',
    title: chat.title.trim() || `${chat.app} chat`,
    provider: chat.provider,
    recommendedProvider: advice.recommendedProvider,
    messages: continuedMessages,
    continued_from,
    limitWarning: advice.limitWarning,
    alternativeProviders: advice.alternativeProviders,
    willEvictOldest,
    trimmedCount: Math.max(0, nonEmpty.length - continuedMessages.length),
  }
}
