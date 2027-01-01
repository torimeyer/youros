import { useEffect, useState } from 'react'
import {
  claudeTierFromModelId,
  getCachedChatOptions,
  loadChatOptionsOnce,
  parseEffortVariant,
  type ChatModelOption,
  type ChatOptionsCatalog,
  type ClaudePathway,
  type EffortLevel,
} from './ChatModelPicker'

const CLAUDE_LIMIT_RE = /you(?:'|\u2019)?ve\s+hit\s+your\b/i
const RESET_TIME_RE = /\bresets?\s+(?:at\s+)?([^\n.]+?)(?:\.|$)/i

export interface ParsedClaudeLimitNotice {
  isClaudeLimit: boolean
  resetTime: string | null
}

/** Detect Claude usage limit messages (such as "You've hit your 5-hour limit · resets 4:10pm")
 *  and extract the readable reset time when present. */
export function parseClaudeLimitNotice(
  notice: string | null | undefined,
): ParsedClaudeLimitNotice {
  if (!notice || typeof notice !== 'string') {
    return { isClaudeLimit: false, resetTime: null }
  }
  const trimmed = notice.trim()
  if (!trimmed || !CLAUDE_LIMIT_RE.test(trimmed)) {
    return { isClaudeLimit: false, resetTime: null }
  }
  const match = RESET_TIME_RE.exec(trimmed)
  const resetTime = match ? match[1].trim().replace(/[·,;]+$/, '').trim() : null
  return {
    isClaudeLimit: true,
    resetTime: resetTime || null,
  }
}

function isGooglePlanClaudeModel(option: ChatModelOption): boolean {
  if (Array.isArray(option.accounts) && option.accounts.length > 0) {
    return option.accounts.includes('google_plan')
  }
  return Boolean(parseEffortVariant(option.id, option.label)) && option.id.toLowerCase().startsWith('claude-')
}

export interface MatchedGooglePlanClaudeModel {
  model: ChatModelOption
  displayLabel: string
}

/** Find the best matching Claude model available on the user's Google plan (Antigravity).
 *  Matches Opus -> Opus and Sonnet -> Sonnet, or picks the closest available model clearly. */
export function findMatchingGooglePlanClaudeModel(
  currentModelId: string,
  claudeModels: ChatModelOption[],
  preferredEffort: EffortLevel = 'high',
): MatchedGooglePlanClaudeModel | null {
  const googleModels = claudeModels.filter(isGooglePlanClaudeModel)
  if (googleModels.length === 0) return null

  const desiredTier = claudeTierFromModelId(currentModelId)
  const tierCandidates =
    desiredTier === 'opus'
      ? googleModels.filter((m) => claudeTierFromModelId(m.id, m.tier) === 'opus')
      : desiredTier === 'sonnet'
        ? googleModels.filter((m) => claudeTierFromModelId(m.id, m.tier) === 'sonnet')
        : googleModels.filter((m) => claudeTierFromModelId(m.id, m.tier) === 'sonnet')

  const pool = tierCandidates.length > 0 ? tierCandidates : googleModels

  const effortPriority: EffortLevel[] = [
    preferredEffort,
    'high',
    'medium',
    'low',
    'xhigh',
  ]
  let chosen = pool[0]
  for (const effort of effortPriority) {
    const found = pool.find((m) => parseEffortVariant(m.id, m.label)?.effort === effort)
    if (found) {
      chosen = found
      break
    }
  }

  const parsed = parseEffortVariant(chosen.id, chosen.label)
  const displayLabel = parsed ? parsed.familyLabel : chosen.label
  return { model: chosen, displayLabel }
}

export interface ClaudeLimitSwitchPromptProps {
  notice: string | null | undefined
  claudePathway: ClaudePathway
  currentModelId: string
  claudeModels?: ChatModelOption[]
  googlePlanConnected?: boolean
  onSwitchToGooglePlan: (modelId: string, tier?: string) => void
  onWaitForClaude?: () => void
}

export function ClaudeLimitSwitchPrompt({
  notice,
  claudePathway,
  currentModelId,
  claudeModels,
  googlePlanConnected,
  onSwitchToGooglePlan,
  onWaitForClaude,
}: ClaudeLimitSwitchPromptProps) {
  const [dismissed, setDismissed] = useState(false)
  const [loadedCatalog, setLoadedCatalog] = useState<ChatOptionsCatalog | null>(
    () => getCachedChatOptions(),
  )

  const needsCatalog =
    claudeModels === undefined || googlePlanConnected === undefined

  useEffect(() => {
    setDismissed(false)
  }, [notice])

  useEffect(() => {
    if (!needsCatalog || loadedCatalog) return
    let active = true
    loadChatOptionsOnce().then((cat) => {
      if (active) setLoadedCatalog(cat)
    })
    return () => {
      active = false
    }
  }, [needsCatalog, loadedCatalog])

  if (dismissed || claudePathway !== 'auto') {
    return null
  }

  const parsedNotice = parseClaudeLimitNotice(notice)
  if (!parsedNotice.isClaudeLimit) {
    return null
  }

  const resolvedGoogleConnected =
    googlePlanConnected !== undefined
      ? googlePlanConnected
      : Boolean(
          loadedCatalog?.claude.pathways?.find((p) => p.id === 'google_plan')?.connected,
        )

  if (!resolvedGoogleConnected) {
    return null
  }

  const resolvedModels = claudeModels ?? loadedCatalog?.claude.models ?? []
  const match = findMatchingGooglePlanClaudeModel(currentModelId, resolvedModels)
  if (!match) {
    return null
  }

  const message = parsedNotice.resetTime
    ? `Your Claude plan is out until ${parsedNotice.resetTime}. Keep going with ${match.displayLabel} on your Google plan?`
    : `Your Claude plan is out for now. Keep going with ${match.displayLabel} on your Google plan?`

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="claude-limit-switch-prompt"
      className="mt-2 rounded-lg border border-blue-500/35 bg-blue-500/10 px-3 py-2.5 text-xs text-slate-800 dark:text-slate-100 space-y-2"
    >
      <p className="font-medium leading-snug">{message}</p>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="claude-limit-switch-to-google"
          onClick={() => onSwitchToGooglePlan(match.model.id, match.model.tier)}
          className="min-h-[44px] inline-flex items-center justify-center rounded-lg border border-blue-600/40 bg-blue-600 px-3 py-2 text-xs font-medium text-white hover:bg-blue-700 transition-colors cursor-pointer"
        >
          Switch to Google plan
        </button>
        <button
          type="button"
          data-testid="claude-limit-wait-for-claude"
          onClick={() => {
            setDismissed(true)
            onWaitForClaude?.()
          }}
          className="min-h-[44px] inline-flex items-center justify-center rounded-lg border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 px-3 py-2 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
        >
          Wait for Claude
        </button>
      </div>
    </div>
  )
}
