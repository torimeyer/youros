import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../lib/api'
import type { LiveChat } from '../lib/liveChats'
import { privacyEpoch } from '../lib/privacyEpoch'
import { usePrivacyEpoch } from './usePrivacyEpoch'

/**
 * Other apps' chats from further back than the last day, fetched once when a
 * filter asks for them. The everyday list keeps refreshing on its own, and its
 * copy of a chat always wins.
 */
export function useOlderChats(recent: LiveChat[]) {
  const epoch = usePrivacyEpoch()
  const [older, setOlder] = useState<{ epoch: number; days: number; chats: LiveChat[] }>({ epoch, days: 1, chats: [] })
  const [loadingEpoch, setLoadingEpoch] = useState<number | null>(null)
  const latest = useRef(0)
  const have = useRef(older)
  have.current = older
  const inFlight = useRef<{ epoch: number; days: number } | null>(null)

  const wanted = useRef(1)

  /** False when those days are here already. */
  const needDays = useCallback((days: number): boolean => {
    wanted.current = days
    const asked = privacyEpoch()
    if (days <= (have.current.epoch === asked ? have.current.days : 1)) {
      inFlight.current = null
      setLoadingEpoch(null)
      return false
    }
    if (inFlight.current && inFlight.current.epoch === asked && days <= inFlight.current.days) {
      setLoadingEpoch(asked)
      return true
    }
    const ask = ++latest.current
    inFlight.current = { epoch: asked, days }
    setLoadingEpoch(asked)
    api
      .get<{ chats?: LiveChat[] }>(`/sessions/chats?days=${days}`)
      .then((data) => {
        if (ask !== latest.current) return
        setOlder({ epoch: asked, days, chats: Array.isArray(data?.chats) ? data.chats : [] })
      })
      .catch(() => {
        // The recent chats still show, and choosing the filter again retries.
      })
      .finally(() => {
        if (ask === latest.current) {
          inFlight.current = null
          setLoadingEpoch(null)
        }
      })
    return true
  }, [])

  // The chosen time still stands after a switch, so load it for the new place.
  useEffect(() => {
    if (wanted.current > 1 && have.current.epoch !== epoch) needDays(wanted.current)
  }, [epoch, needDays])

  const chats = useMemo(() => {
    if (older.epoch !== epoch || older.chats.length === 0) return recent
    const known = new Set(recent.map((chat) => chat.key))
    return [...recent, ...older.chats.filter((chat) => !known.has(chat.key))]
  }, [recent, older, epoch])

  return { chats, needDays, loadingOlder: loadingEpoch === epoch }
}
