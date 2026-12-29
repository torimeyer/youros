import { useEffect, useState } from 'react'
import { api } from '../lib/api'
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

/** Past conversations where something in them was said, not only their titles. */
export function useWordsInChats(query: string): WordHit[] {
  const words = query.trim()
  const epoch = usePrivacyEpoch()
  const [found, setFound] = useState<{ words: string; epoch: number; hits: WordHit[] }>({ words: '', epoch, hits: [] })

  useEffect(() => {
    if (words.length < MIN_LETTERS) return
    let current = true
    const timer = setTimeout(() => {
      api
        .get<{ hits?: WordHit[] }>(`/search/recall?limit=50&q=${encodeURIComponent(words)}`)
        .then((data) => {
          if (current) setFound({ words, epoch, hits: Array.isArray(data?.hits) ? data.hits : [] })
        })
        .catch(() => {
          // The titles still filter. A phone without full access may not read chats.
        })
    }, PAUSE_MS)
    return () => {
      current = false
      clearTimeout(timer)
    }
  }, [words, epoch])

  return words.length >= MIN_LETTERS && found.words === words && found.epoch === epoch ? found.hits : []
}
