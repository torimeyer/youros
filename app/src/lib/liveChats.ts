export type Provider = 'claude' | 'codex' | 'gemini'

export interface LiveChat {
  key: string
  source: 'claude' | 'codex' | 'antigravity' | 'gemini-cli'
  id: string
  provider: Provider
  app: string
  title: string
  project: string
  last_active_at: string
  age_seconds: number
  state: 'working' | 'open' | 'earlier'
  background: boolean
}

export interface LiveChatMessage {
  key: string
  role: 'user' | 'assistant'
  text: string
  truncated?: boolean
  steps: string[]
  timestamp: string
}

export interface LiveChatPage {
  task_plan?: import('../components/TodoListPanel').TaskPlan | null
  changed_files?: {count: number; additions: number; deletions: number; files: {path: string}[]}
  background_tasks?: {summary: string}[]
  cwd?: string
  state?: string
  can_reply?: boolean
  open_in_app?: boolean
  owned_by_process?: boolean
  replying?: boolean
  reply_error?: string
  linked_chat_id?: string
  antigravity_store?: string
  messages: LiveChatMessage[]
  earlier: number | null
}

export const PROVIDER_NAMES: Record<Provider, string> = { claude: 'Claude', codex: 'Codex', gemini: 'Gemini' }

export function quietLabel(ageSeconds: number): string {
  const minutes = Math.floor(ageSeconds / 60)
  if (minutes < 1) return 'Just now'
  return minutes < 60 ? `Quiet for ${minutes}m` : `Quiet for ${Math.floor(minutes / 60)}h`
}

/**
 * Add a fresh "newest messages" page to what is already on screen.
 * If so much arrived that the two no longer touch, start over from the new
 * page instead of showing a hidden gap.
 */
export function mergeNewest(shown: LiveChatPage, latest: LiveChatPage): LiveChatPage {
  if (shown.messages.length === 0) return latest
  const fresh = new Map(latest.messages.map((m) => [m.key, m]))
  if (latest.messages.length === 0) return { ...latest, messages: shown.messages, earlier: shown.earlier }
  if (!shown.messages.some((m) => fresh.has(m.key))) return latest
  const known = new Set(shown.messages.map((m) => m.key))
  return {
    ...latest,
    messages: [
      ...shown.messages.map((m) => fresh.get(m.key) ?? m),
      ...latest.messages.filter((m) => !known.has(m.key)),
    ],
    earlier: shown.earlier,
  }
}

export function prependEarlier(shown: LiveChatPage, older: LiveChatPage): LiveChatPage {
  const known = new Set(shown.messages.map((m) => m.key))
  return {
    ...shown,
    messages: [...older.messages.filter((m) => !known.has(m.key)), ...shown.messages],
    earlier: older.earlier,
  }
}

export type ChatBlock =
  | { kind: 'message'; key: string; message: LiveChatMessage }
  | { kind: 'steps'; key: string; text: string }

function stepSummary(steps: string[]): string {
  const counts = new Map<string, number>()
  for (const step of steps) counts.set(step, (counts.get(step) ?? 0) + 1)
  return [...counts].map(([step, n]) => (n > 1 ? `${step} (${n} times)` : step)).join(' · ')
}

/** Fold runs of steps between messages into one short line each. */
export function toBlocks(messages: LiveChatMessage[]): ChatBlock[] {
  const blocks: ChatBlock[] = []
  let steps: string[] = []
  let stepsKey = ''
  const flush = () => {
    if (steps.length) blocks.push({ kind: 'steps', key: `steps-${stepsKey}`, text: stepSummary(steps) })
    steps = []
  }
  for (const message of messages) {
    if (message.text) {
      flush()
      blocks.push({ kind: 'message', key: message.key, message })
    }
    if (message.steps.length) {
      if (!steps.length) stepsKey = message.key
      steps.push(...message.steps)
    }
  }
  flush()
  return blocks
}
