/** How Claude is paid for, as the chat picker and as Settings each name it. */
export type ClaudePathway = 'auto' | 'claude_plan' | 'google_plan' | 'api_key'
export type ClaudePreference = 'auto' | 'claude_code' | 'anthropic_api'

export interface ClaudeChoice {
  pathway: ClaudePathway
  preference: ClaudePreference
}

const CHANGED = 'youros:claude-choice'

/** Settings covers all of yourOS. The server saves the same pair. */
export function choiceFromSettings(preference: ClaudePreference): ClaudeChoice {
  const pathway = { auto: 'auto', claude_code: 'claude_plan', anthropic_api: 'api_key' } as const
  return { preference, pathway: pathway[preference] }
}

/** "API key" in the chat picker covers chats only, so background work stays on Auto. */
export function choiceFromPicker(pathway: ClaudePathway, before: ClaudePreference): ClaudeChoice {
  if (pathway === 'claude_plan') return { pathway, preference: 'claude_code' }
  if (pathway === 'api_key' && before === 'anthropic_api') return { pathway, preference: before }
  return { pathway, preference: 'auto' }
}

/** Tell the other screen at once, so the two never show different answers. */
export function announceClaudeChoice(choice: Partial<ClaudeChoice>): void {
  window.dispatchEvent(new CustomEvent(CHANGED, { detail: choice }))
}

export function onClaudeChoice(listener: (choice: Partial<ClaudeChoice>) => void): () => void {
  const handle = (e: Event) => listener((e as CustomEvent<Partial<ClaudeChoice>>).detail)
  window.addEventListener(CHANGED, handle)
  return () => window.removeEventListener(CHANGED, handle)
}
