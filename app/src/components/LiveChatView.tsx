import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import ProviderTag from './ProviderTag'
import { api, ApiError } from '../lib/api'
import { renderMarkdown } from '../lib/markdown'
import {
  mergeNewest,
  prependEarlier,
  PROVIDER_NAMES,
  quietLabel,
  toBlocks,
  type LiveChat,
  type LiveChatMessage,
  type LiveChatPage,
} from '../lib/liveChats'

const POLL_MS = 5000
const NEAR_BOTTOM_PX = 120
const EMPTY: LiveChatPage = { messages: [], earlier: null }

export async function fetchLiveChatMessages(
  source: LiveChat['source'],
  id: string,
  before?: number,
): Promise<LiveChatPage> {
  const basePath = `/sessions/chats/${source}/${encodeURIComponent(id)}`
  const path = before !== undefined ? `${basePath}?before=${before}` : basePath
  const data = await api.get<LiveChatPage>(path)
  return {
    messages: Array.isArray(data?.messages) ? data.messages : [],
    earlier: data?.earlier ?? null,
  }
}

function clock(iso: string): string {
  const date = new Date(iso)
  return iso && !Number.isNaN(date.getTime())
    ? date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    : ''
}

export interface LiveChatViewProps {
  chat: LiveChat
  /** Optional custom header (e.g. modal drawer header with close button). */
  header?: ReactNode
  /** Optional content placed on the right side of the default header (e.g. usage limit pill). */
  headerRight?: ReactNode
  /** Render the default header when no custom header is passed. Defaults to true. */
  showHeader?: boolean
  /** Render the "Read-only live view" banner above messages. Defaults to true. */
  showReadOnlyBanner?: boolean
  /** Optional custom footer (e.g. "Continue here" bar). Omit for the default read-only footer. */
  footer?: ReactNode
  /** Notified whenever the loaded messages change (used by "Continue here"). */
  onMessagesChange?: (messages: LiveChatMessage[]) => void
}

/**
 * Read-only live reader for one Claude, Codex, or Gemini chat.
 * Shared by both the modal drawer (LiveChatPanel) and the main chat area.
 */
export default function LiveChatView({
  chat,
  header,
  headerRight,
  showHeader = true,
  showReadOnlyBanner = true,
  footer,
  onMessagesChange,
}: LiveChatViewProps) {
  const [page, setPage] = useState<LiveChatPage>(EMPTY)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)
  const stickToBottom = useRef(true)
  const heightBeforeEarlier = useRef<number | null>(null)
  const onMessagesChangeRef = useRef(onMessagesChange)
  onMessagesChangeRef.current = onMessagesChange

  useEffect(() => {
    setPage(EMPTY)
    setLoaded(false)
    setError('')
    setLoadingEarlier(false)
    stickToBottom.current = true
    heightBeforeEarlier.current = null
  }, [chat.source, chat.id])

  useEffect(() => {
    onMessagesChangeRef.current?.(page.messages)
  }, [page.messages])

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = async () => {
      if (!document.hidden) {
        try {
          const latest = await fetchLiveChatMessages(chat.source, chat.id)
          if (stopped) return
          setPage((shown) => mergeNewest(shown, latest))
          setLoaded(true)
          setError('')
        } catch (err) {
          if (stopped) return
          const gone = err instanceof ApiError && err.status === 404
          setError(
            gone
              ? 'This chat could not be found. It may have been deleted.'
              : 'Could not load this chat. Trying again in a few seconds.',
          )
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
  }, [chat.source, chat.id])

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
      const older = await fetchLiveChatMessages(chat.source, chat.id, page.earlier)
      heightBeforeEarlier.current = scrollRef.current?.scrollHeight ?? null
      setPage((shown) => prependEarlier(shown, older))
    } catch {
      setError('Could not load earlier messages. Try again.')
    } finally {
      setLoadingEarlier(false)
    }
  }

  const blocks = useMemo(() => toBlocks(page.messages), [page.messages])
  const name = PROVIDER_NAMES[chat.provider]
  const working = chat.state === 'working'

  return (
    <div data-testid="live-chat-view" className="flex min-h-0 flex-1 flex-col">
      {header !== undefined ? (
        header
      ) : showHeader ? (
        <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 dark:border-slate-800 px-4 py-2.5">
          <ProviderTag provider={chat.provider} />
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-base font-semibold text-slate-900 dark:text-slate-100">
              {chat.title}
            </h2>
            <p className="truncate text-xs text-slate-600 dark:text-slate-400">
              {[chat.app, chat.project, working ? 'Working' : quietLabel(chat.age_seconds)]
                .filter(Boolean)
                .join(' · ')}
            </p>
          </div>
          {headerRight && <div className="shrink-0">{headerRight}</div>}
        </header>
      ) : null}

      {showReadOnlyBanner && (
        <div
          data-testid="live-chat-readonly-banner"
          className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 bg-slate-50/90 dark:bg-slate-900/70 px-4 py-1.5 text-xs text-slate-600 dark:text-slate-400"
        >
          <span>Read-only live view</span>
          {working && (
            <span className="inline-flex items-center gap-1.5 font-medium text-emerald-700 dark:text-emerald-400">
              <span className="h-2 w-2 rounded-full bg-emerald-500 motion-safe:animate-pulse" aria-hidden="true" />
              Updating live
            </span>
          )}
        </div>
      )}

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
        {!loaded && !error && (
          <p className="text-sm text-slate-600 dark:text-slate-400">Opening chat...</p>
        )}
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
          {blocks.map((block) =>
            block.kind === 'steps' ? (
              <p
                key={block.key}
                data-testid="live-chat-steps"
                className="px-1 text-xs text-slate-600 dark:text-slate-400 [overflow-wrap:anywhere]"
              >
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
                  <span className="font-normal text-slate-600 dark:text-slate-400">
                    {clock(block.message.timestamp)}
                  </span>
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
            ),
          )}
        </div>
        {error && (
          <p role="alert" className="mt-4 text-sm text-amber-700 dark:text-amber-300">
            {error}
          </p>
        )}
      </div>

      {footer !== undefined ? (
        footer
      ) : (
        <footer className="shrink-0 border-t border-slate-200 dark:border-slate-800 px-4 py-2 text-xs text-slate-600 dark:text-slate-400">
          You can read this chat here. To reply, open {chat.app}.
        </footer>
      )}
    </div>
  )
}
