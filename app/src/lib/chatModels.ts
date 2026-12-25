/** The AI choices shown in chat. The backend decides which ones exist and are ready. */
import { useEffect, useState } from 'react'
import { api } from './api'

export type ModelState =
  | 'ready' | 'needs_sign_in' | 'plan_off' | 'not_installed' | 'too_old' | 'unknown'

export interface ChatModel {
  key: string
  label: string
  company: string
  state: ModelState
}

/** Used until the backend answers, and if it can't. */
export const DEFAULT_CHAT_MODELS: ChatModel[] = [
  { key: 'claude', label: 'Claude', company: 'Anthropic', state: 'ready' },
  { key: 'gemini', label: 'Gemini', company: 'Google', state: 'ready' },
]

const COMPANIES: Record<string, { label: string; company: string }> = {
  claude: { label: 'Claude', company: 'Anthropic' },
  gemini: { label: 'Gemini', company: 'Google' },
  codex: { label: 'Codex', company: 'OpenAI' },
}

/** Name and company for any model that may appear in a saved chat. */
export function describeModel(key: string): { label: string; company: string } | undefined {
  return COMPANIES[key]
}

export const isChatModel = (key: string | null | undefined): key is string => !!key && key in COMPANIES

export function useChatModels(): ChatModel[] {
  const [models, setModels] = useState<ChatModel[]>(DEFAULT_CHAT_MODELS)
  useEffect(() => {
    let live = true
    const load = () => {
      Promise.resolve(api.get<{ models?: ChatModel[] }>('/chat/models'))
        .then((res) => {
          if (live && Array.isArray(res?.models) && res.models.length > 0) setModels(res.models)
        })
        .catch(() => {})
    }
    load()
    // Connecting happens in another browser tab, so look again on return.
    window.addEventListener('focus', load)
    return () => {
      live = false
      window.removeEventListener('focus', load)
    }
  }, [])
  return models
}

/** Models that All sends to. Codex joins only once it is connected. */
export function modelsForAll(models: ChatModel[]): string[] {
  return models.filter((m) => m.key !== 'codex' || m.state === 'ready').map((m) => m.key)
}
