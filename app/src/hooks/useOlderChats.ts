import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../lib/api'
import type { LiveChat } from '../lib/liveChats'

/**
 * Other apps' chats from further back than the last day, fetched once when a
 * filter asks for them. The everyday list keeps refreshing on its own, and its
 * copy of a chat always wins.
 */
export function useOlderChats(recent: LiveChat[]) {
  const [older, setOlder] = useState<LiveChat[]>([])
  const [loading, setLoading] = useState(false)
  const haveDays = useRef(1)
  const latest = useRef(0)

  const needDays = useCallback((days: number) => {
    const ask = ++latest.current
    if (days <= haveDays.current) {
      setLoading(false)
      return
    }
    setLoading(true)
    api
      .get<{ chats?: LiveChat[] }>(`/sessions/chats?days=${days}`)
      .then((data) => {
        if (ask !== latest.current) return
        setOlder(Array.isArray(data?.chats) ? data.chats : [])
        haveDays.current = days
      })
      .catch(() => {
        // The recent chats still show, and choosing the filter again retries.
      })
      .finally(() => {
        if (ask === latest.current) setLoading(false)
      })
  }, [])

  // Another computer has other chats.
  useEffect(() => {
    const forget = () => {
      latest.current += 1
      haveDays.current = 1
      setOlder([])
      setLoading(false)
    }
    window.addEventListener('youros-session-switch', forget)
    return () => window.removeEventListener('youros-session-switch', forget)
  }, [])

  const chats = useMemo(() => {
    if (older.length === 0) return recent
    const known = new Set(recent.map((chat) => chat.key))
    return [...recent, ...older.filter((chat) => !known.has(chat.key))]
  }, [recent, older])

  return { chats, needDays, loadingOlder: loading }
}
