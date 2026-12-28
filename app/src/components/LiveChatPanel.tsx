import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import Icon from './Icon'
import ProviderTag from './ProviderTag'
import { api, ApiError } from '../lib/api'
import { renderMarkdown } from '../lib/markdown'
import {
  mergeNewest, prependEarlier, PROVIDER_NAMES, quietLabel, toBlocks, type LiveChat, type LiveChatPage,
} from '../lib/liveChats'

const POLL_MS = 5000
const NEAR_BOTTOM_PX = 120
const EMPTY: LiveChatPage = { messages: [], earlier: null }

function clock(iso: string): string {
  const date = new Date(iso)
  return iso && !Number.isNaN(date.getTime())
    ? date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    : ''
}

/** Read one Claude, Codex, or Gemini chat. New messages appear while it is open. */
export default function LiveChatPanel({ chat, onClose }: { chat: LiveChat; onClose: () => void }) {
  const [page, setPage] = useState<LiveChatPage>(EMPTY)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const stickToBottom = useRef(true)
  const heightBeforeEarlier = useRef<number | null>(null)
  const path = `/sessions/chats/${chat.source}/${encodeURIComponent(chat.id)}`

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = async () => {
      if (!document.hidden) {
        try {
          const latest = await api.get<LiveChatPage>(path)
          if (stopped) return
          setPage((shown) => mergeNewest(shown, { messages: latest.messages ?? [], earlier: latest.earlier ?? null }))
          setLoaded(true)
          setError('')
        } catch (err) {
          if (stopped) return
          const gone = err instanceof ApiError && err.status === 404
          setError(gone
            ? 'This chat could not be found. It may have been deleted.'
            : 'Could not load this chat. Trying again in a few seconds.')
          if (gone) return
        }
      }
      if (!stopped) timer = setTimeout(() => void load(), POLL_MS)
    }
    void load()
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [path])

  // Take the keyboard while open, and give it back to the row that was clicked.
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    closeRef.current?.focus()
    return () => previous?.focus?.()
  }, [])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation()
        onClose()
        return
      }
      if (event.key !== 'Tab' || !panelRef.current) return
      const items = panelRef.current.querySelectorAll<HTMLElement>('button:not([disabled]), a[href], [tabindex="0"]')
      const first = items[0]
      const last = items[items.length - 1]
      if (event.shiftKey ? document.activeElement === first : document.activeElement === last) {
        event.preventDefault()
        ;(event.shiftKey ? last : first)?.focus()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose])

  useLayoutEffect(() => {
    const el = scrollRef.current
    if (!el) return
    if (heightBeforeEarlier.current !== null) {
      // Older messages went in above: keep the same words under the reader's eyes.
      el.scrollTop += el.scrollHeight - heightBeforeEarlier.current
      heightBeforeEarlier.current = null
    } else if (stickToBottom.current) {
      el.scrollTop = el.scrollHeight
    }
  }, [page])

  const showEarlier = async () => {
    if (page.earlier === null || loadingEarlier) return
    setLoadingEarlier(true)
    try {
      const older = await api.get<LiveChatPage>(`${path}?before=${page.earlier}`)
      heightBeforeEarlier.current = scrollRef.current?.scrollHeight ?? null
      setPage((shown) => prependEarlier(shown, { messages: older.messages ?? [], earlier: older.earlier ?? null }))
    } catch {
      setError('Could not load earlier messages. Try again.')
    } finally {
      setLoadingEarlier(false)
    }
  }

  const blocks = useMemo(() => toBlocks(page.messages), [page.messages])
  const name = PROVIDER_NAMES[chat.provider]
  const working = chat.state === 'working'

  return createPortal(
    <div className="fixed inset-0 z-[70] flex justify-end bg-slate-950/60" onClick={onClose}>
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={`${name} chat: ${chat.title}`}
        data-testid="live-chat-panel"
        onClick={(event) => event.stopPropagation()}
        className="flex h-dvh w-full max-w-2xl flex-col border-l border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-950 text-slate-900 dark:text-slate-100 shadow-2xl pt-[env(safe-area-inset-top,0px)] pb-[env(safe-area-inset-bottom,0px)] pr-[env(safe-area-inset-right,0px)]"
      >
        <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 dark:border-slate-800 px-4 py-2">
          <ProviderTag provider={chat.provider} />
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-base font-semibold">{chat.title}</h2>
            <p className="truncate text-xs text-slate-600 dark:text-slate-400">
              {[chat.app, chat.project, working ? 'Working' : quietLabel(chat.age_seconds)].filter(Boolean).join(' · ')}
            </p>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            aria-label="Close chat"
            className="inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-xl text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Icon name="close" size={20} />
          </button>
        </header>

        <div
          ref={scrollRef}
          data-testid="live-chat-scroll"
          tabIndex={0}
          aria-label="Messages"
          onScroll={(event) => {
            const el = event.currentTarget
            stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX
          }}
          className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden px-4 py-4"
        >
          {!loaded && !error && <p className="text-sm text-slate-600 dark:text-slate-400">Opening chat...</p>}
          {page.earlier !== null && (
            <div className="mb-4 text-center">
              <button
                type="button"
                onClick={() => void showEarlier()}
                disabled={loadingEarlier}
                className="min-h-[44px] rounded-lg px-4 text-sm font-medium text-blue-700 dark:text-blue-400 hover:underline disabled:opacity-60 cursor-pointer"
              >
                {loadingEarlier ? 'Loading...' : 'Show earlier messages'}
              </button>
            </div>
          )}
          {loaded && blocks.length === 0 && (
            <p className="text-sm text-slate-600 dark:text-slate-400">No messages to show yet.</p>
          )}
          <div className="flex flex-col gap-3">
            {blocks.map((block) => block.kind === 'steps' ? (
              <p key={block.key} data-testid="live-chat-steps" className="px-1 text-xs text-slate-600 dark:text-slate-400 [overflow-wrap:anywhere]">
                {block.text}
              </p>
            ) : (
              <article
                key={block.key}
                className={`max-w-full rounded-xl border px-4 py-3 ${
                  block.message.role === 'user'
                    ? 'border-blue-500/30 bg-blue-500/10'
                    : 'border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900'
                }`}
              >
                <p className="mb-1 flex items-center justify-between gap-3 text-xs font-semibold text-slate-700 dark:text-slate-300">
                  <span>{block.message.role === 'user' ? 'You' : name}</span>
                  <span className="font-normal text-slate-600 dark:text-slate-400">{clock(block.message.timestamp)}</span>
                </p>
                <div className="chat-bubble-content text-sm leading-relaxed [overflow-wrap:anywhere]">
                  {renderMarkdown(block.message.text)}
                </div>
                {block.message.truncated && (
                  <p className="mt-2 text-xs text-slate-600 dark:text-slate-400">
                    This message is very long. Open {chat.app} to read the rest.
                  </p>
                )}
              </article>
            ))}
          </div>
          {error && <p role="alert" className="mt-4 text-sm text-amber-700 dark:text-amber-300">{error}</p>}
        </div>

        <footer className="shrink-0 border-t border-slate-200 dark:border-slate-800 px-4 py-2 text-xs text-slate-600 dark:text-slate-400">
          You can read this chat here. To reply, open {chat.app}.
        </footer>
      </div>
    </div>,
    document.body,
  )
}
