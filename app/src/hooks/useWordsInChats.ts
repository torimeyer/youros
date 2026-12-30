import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { NO_FILTERS, periodRange, type ChatApp, type ChatFilters } from '../lib/chatFilters'
import { usePrivacyEpoch } from './usePrivacyEpoch'

export interface WordHit {
  session_id: string
  title: string
  snippet: string
  date: string
  /** Where it was written: "youros" or "claude". */
  app?: string
}

const MIN_LETTERS = 3
const PAUSE_MS = 350
export const SEARCHABLE: ReadonlySet<ChatApp> = new Set<ChatApp>(['all', 'youros', 'claude'])

/**
 * Past conversations where something in them was said, not only their titles.
 * The computer applies the filters, so old matches are not crowded out by new ones.
 */
export function useWordsInChats(query: string, filters: ChatFilters = NO_FILTERS): WordHit[] {
  const words = query.trim()
  const epoch = usePrivacyEpoch()
  // Only yourOS and Claude Code keep their chats where their words can be searched.
  const searchable = words.length >= MIN_LETTERS && SEARCHABLE.has(filters.app)
  const asked = JSON.stringify([epoch, words, filters])
  const [found, setFound] = useState<{ asked: string; hits: WordHit[] }>({ asked: '', hits: [] })

  useEffect(() => {
    if (!searchable) return
    let current = true
    const timer = setTimeout(() => {
      const params = new URLSearchParams({
        limit: '50',
        ...(filters.app === 'all' ? {} : { app: filters.app }),
        ...periodRange(filters, Date.now()),
        q: words,
      })
      api
        .get<{ hits?: WordHit[] }>(`/search/recall?${params}`)
        .then((data) => {
          if (current) setFound({ asked, hits: Array.isArray(data?.hits) ? data.hits : [] })
        })
        .catch(() => {
          // The titles still filter. A phone without full access may not read chats.
        })
    }, PAUSE_MS)
    return () => {
      current = false
      clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- asked holds the words and every filter
  }, [asked, searchable])

  return searchable && found.asked === asked ? found.hits : []
}
