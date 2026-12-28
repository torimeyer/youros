import { useCallback, useEffect, useMemo, useState } from 'react'
import Icon from './Icon'
import LiveChatPanel from './LiveChatPanel'
import ProviderTag from './ProviderTag'
import { api, ApiError } from '../lib/api'
import { PROVIDER_NAMES, quietLabel, type LiveChat, type Provider } from '../lib/liveChats'

const POLL_MS = 5000
const PROVIDERS: Provider[] = ['claude', 'codex', 'gemini']

function countByProvider(chats: LiveChat[]): string {
  return PROVIDERS.map((p) => [p, chats.filter((c) => c.provider === p).length] as const)
    .filter(([, n]) => n > 0)
    .map(([p, n]) => `${n} ${PROVIDER_NAMES[p]}`)
    .join(', ')
}

function ChatRow({ chat, onOpen }: { chat: LiveChat; onOpen: (chat: LiveChat) => void }) {
  const working = chat.state === 'working'
  const details = [chat.app, chat.project, chat.background ? 'started by another tool' : ''].filter(Boolean)
  return (
    <li>
      <button
        type="button"
        data-testid={`live-chat-${chat.source}`}
        onClick={() => onOpen(chat)}
        className="w-full min-h-[56px] flex items-center gap-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/60 px-3 py-2 text-left hover:border-blue-500/60 focus-visible:outline-2 focus-visible:outline-blue-500 transition-colors cursor-pointer"
      >
        <ProviderTag provider={chat.provider} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium text-slate-900 dark:text-white">{chat.title}</span>
          <span className="block truncate text-xs text-slate-600 dark:text-slate-400">{details.join(' · ')}</span>
        </span>
        <span
          className={`shrink-0 inline-flex items-center gap-1.5 text-xs ${
            working ? 'font-medium text-emerald-700 dark:text-emerald-400' : 'text-slate-600 dark:text-slate-400'
          }`}
        >
          {working && <span className="h-2 w-2 rounded-full bg-emerald-500 motion-safe:animate-pulse" aria-hidden="true" />}
          {working ? 'Working' : quietLabel(chat.age_seconds)}
        </span>
        <Icon name="chevron_right" size={18} className="shrink-0 text-slate-500" />
      </button>
    </li>
  )
}

/**
 * Today's chats from Claude Code, Codex, and Gemini. Click one to read it.
 * `onOpenChange` lets a page know a chat is open, so it can hold off on
 * switching tabs underneath it.
 */
export default function LiveChats({ onOpenChange }: { onOpenChange?: (open: boolean) => void }) {
  const [chats, setChats] = useState<LiveChat[] | null>(null)
  const [unavailable, setUnavailable] = useState<string[]>([])
  const [failed, setFailed] = useState(false)
  const [hidden, setHidden] = useState(false)
  const [showEarlier, setShowEarlier] = useState(false)
  const [selected, setSelected] = useState<LiveChat | null>(null)

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = async () => {
      if (!document.hidden) {
        try {
          const data = await api.get<{ chats?: LiveChat[]; unavailable?: string[] }>('/sessions/chats')
          if (stopped) return
          setChats(Array.isArray(data?.chats) ? data.chats : [])
          setUnavailable(Array.isArray(data?.unavailable) ? data.unavailable : [])
          setFailed(false)
        } catch (err) {
          if (stopped) return
          // A phone without full control may not read chats. Leave the section out.
          if (err instanceof ApiError && err.status === 403) {
            setHidden(true)
            return
          }
          setFailed(true)
        }
      }
      if (!stopped) timer = setTimeout(() => void load(), POLL_MS)
    }
    void load()
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [])

  // Pairing with another Mac, or leaving Demo Mode: never keep the old chats on screen.
  useEffect(() => {
    const forget = () => {
      setChats(null)
      setSelected(null)
      onOpenChange?.(false)
    }
    window.addEventListener('youros-session-switch', forget)
    return () => window.removeEventListener('youros-session-switch', forget)
  }, [onOpenChange])

  const openChat = useCallback((chat: LiveChat) => {
    setSelected(chat)
    onOpenChange?.(true)
  }, [onOpenChange])

  const closeChat = useCallback(() => {
    setSelected(null)
    onOpenChange?.(false)
  }, [onOpenChange])

  const now = useMemo(() => (chats ?? []).filter((c) => c.state !== 'earlier'), [chats])
  const earlier = useMemo(() => (chats ?? []).filter((c) => c.state === 'earlier'), [chats])
  // Keep the open chat's title and status fresh as the list updates.
  const current = selected && (chats?.find((c) => c.key === selected.key) ?? selected)

  if (hidden) return null

  return (
    <section data-testid="live-chats" aria-label="Chats in your AI apps" className="mb-8">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="text-sm font-semibold text-slate-900 dark:text-white">In your AI apps</h3>
        {now.length > 0 && (
          <p data-testid="live-chats-count" className="text-xs text-slate-600 dark:text-slate-400">{countByProvider(now)}</p>
        )}
      </div>

      {chats === null && !failed && <p className="text-sm text-slate-600 dark:text-slate-400">Looking for your chats...</p>}
      {failed && (
        <p role="status" className="mb-2 text-sm text-amber-700 dark:text-amber-300">
          Could not refresh your chats. Trying again in a few seconds.
        </p>
      )}
      {unavailable.length > 0 && (
        <p className="mb-2 text-sm text-amber-700 dark:text-amber-300">
          Could not read chats from {unavailable.join(' and ')}. The others still show.
        </p>
      )}
      {chats !== null && now.length === 0 && (
        <p className="text-sm text-slate-600 dark:text-slate-400">
          No Claude, Codex, or Gemini chats in the last 30 minutes.
        </p>
      )}
      {now.length > 0 && (
        <ul className="flex flex-col gap-2">
          {now.map((chat) => <ChatRow key={chat.key} chat={chat} onOpen={openChat} />)}
        </ul>
      )}

      {earlier.length > 0 && (
        <div className="mt-2">
          <button
            type="button"
            data-testid="live-chats-earlier-toggle"
            aria-expanded={showEarlier}
            onClick={() => setShowEarlier((v) => !v)}
            className="min-h-[44px] inline-flex items-center gap-1 text-sm text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white cursor-pointer"
          >
            <Icon name={showEarlier ? 'expand_less' : 'expand_more'} size={18} />
            Earlier today: {countByProvider(earlier)}
          </button>
          {showEarlier && (
            <ul className="mt-1 flex flex-col gap-2">
              {earlier.map((chat) => <ChatRow key={chat.key} chat={chat} onOpen={openChat} />)}
            </ul>
          )}
        </div>
      )}

      {current && <LiveChatPanel key={current.key} chat={current} onClose={closeChat} />}
    </section>
  )
}
