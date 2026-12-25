import { useState } from 'react'

/** Who receives a chat when each model answers. */
const COMPANY: Record<string, { label: string; company: string }> = {
  claude: { label: 'Claude', company: 'Anthropic' },
  gemini: { label: 'Gemini', company: 'Google' },
}

const SEEN_KEY = 'youros-switch-notice-seen'

function readSeen(): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(SEEN_KEY) ?? '[]')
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
}

/**
 * Says, once per model, that switching shares the chat with another company.
 * It informs and never blocks: the message can be sent either way.
 */
export function SwitchNotice({ going, answered }: Props) {
  const [seen, setSeen] = useState<string[]>(readSeen)
  const fresh = going.filter((m) => COMPANY[m] && !answered.includes(m) && !seen.includes(m))
  if (answered.length === 0 || fresh.length === 0) return null

  const dismiss = () => {
    const next = [...new Set([...seen, ...fresh])]
    setSeen(next)
    try {
      localStorage.setItem(SEEN_KEY, JSON.stringify(next))
    } catch {
      // Private browsing: the notice returns next time, which is fine.
    }
  }

  const names = fresh.map((m) => COMPANY[m].label).join(' and ')
  const companies = fresh.map((m) => COMPANY[m].company).join(' and ')
  return (
    <div
      role="status"
      data-testid="switch-notice"
      className="mb-2 flex items-start justify-between gap-3 rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2 text-xs text-slate-700 dark:text-slate-300"
    >
      <span>
        {names} will get this chat so far, so it can pick up where you left off. That sends it to {companies}.
      </span>
      <button type="button" onClick={dismiss} className="shrink-0 font-semibold text-blue-700 dark:text-blue-300 hover:underline">
        Got it
      </button>
    </div>
  )
}
