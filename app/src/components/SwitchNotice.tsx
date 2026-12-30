import { demoStorageGuard } from '../lib/demoMode'
import { useState } from 'react'
import { describeModel } from '../lib/chatModels'

const SEEN_KEY = 'youros-switch-notice-seen'

function readSeen(): string[] {
  try {
    const value = JSON.parse(demoStorageGuard.readLocalStorage(SEEN_KEY) ?? '[]')
    return Array.isArray(value) ? value : []
  } catch {
    return []
  }
}

interface Props {
  /** Models the next message will go to. */
  going: string[]
  /** Models that have already answered in this chat. */
  answered: string[]
  /** Optional handler to open a fresh empty chat tab on the currently selected provider. */
  onStartFresh?: () => void
}

/**
 * Informs the user, once per provider, that continuing in this tab includes earlier
 * messages for context, with options to keep context or start a fresh empty tab.
 */
export function SwitchNotice({ going, answered, onStartFresh }: Props) {
  const [seen, setSeen] = useState<string[]>(readSeen)
  const fresh = going.filter((m) => describeModel(m) && !answered.includes(m) && !seen.includes(m))
  if (answered.length === 0 || fresh.length === 0) return null

  const keepContext = () => {
    const next = [...new Set([...seen, ...fresh])]
    setSeen(next)
    try {
      demoStorageGuard.writeLocalStorage(SEEN_KEY, JSON.stringify(next))
    } catch {
      // Private browsing: the notice returns next time, which is fine.
    }
  }

  const names = fresh.map((m) => describeModel(m)!.label).join(' and ')
  const message =
    fresh.length === 1
      ? `${names} will include earlier messages from this chat so it has the full context.`
      : `${names} will include earlier messages from this chat so they have the full context.`

  return (
    <div
      role="status"
      data-testid="switch-notice"
      className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2 text-xs text-slate-700 dark:text-slate-300"
    >
      <span className="min-w-0 flex-1">{message}</span>
      <div className="flex items-center gap-2 shrink-0">
        {onStartFresh && (
          <button
            type="button"
            data-testid="switch-notice-start-fresh"
            onClick={onStartFresh}
            className="rounded-md border border-slate-300 dark:border-slate-600 bg-white/80 dark:bg-slate-800/80 px-2 py-0.5 font-medium text-slate-700 dark:text-slate-200 hover:bg-white dark:hover:bg-slate-700 transition-colors cursor-pointer"
          >
            Start fresh
          </button>
        )}
        <button
          type="button"
          data-testid="switch-notice-keep-context"
          onClick={keepContext}
          className="rounded-md bg-blue-600/15 dark:bg-blue-500/20 px-2 py-0.5 font-semibold text-blue-700 dark:text-blue-300 hover:bg-blue-600/25 dark:hover:bg-blue-500/30 transition-colors cursor-pointer"
        >
          Keep context
        </button>
      </div>
    </div>
  )
}
