import { privacyEpoch, subscribePrivacyEpoch } from '../lib/privacyEpoch'
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { NativeReply, PlanCard } from './NativeChatWork'
import { TodoListPanel } from './TodoListPanel'
import ProviderTag from './ProviderTag'
import { seedPreviewCache } from './ChatWorkspacePane'
import { api, ApiError } from '../lib/api'
import { isDemoMode } from '../lib/demoMode'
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
  type Provider,
} from '../lib/liveChats'

const POLL_MS = 5000
const NEAR_BOTTOM_PX = 120
const EMPTY: LiveChatPage = { messages: [], earlier: null }
const MAX_LIVE_CHAT_CACHE = 30
const PREFETCH_COOLDOWN_MS = 3000

interface CachedLiveChat {
  page: LiveChatPage
  fetchedAt: number
}

interface CachedArtifacts {
  artifacts: AntigravityArtifact[]
  fetchedAt: number
}

const liveChatPageCache = new Map<string, CachedLiveChat>()
const inFlightLiveChatLoads = new Map<string, Promise<LiveChatPage | null>>()
const artifactCache = new Map<string, CachedArtifacts>()
const inFlightArtifactLoads = new Map<string, Promise<AntigravityArtifact[]>>()

function liveChatCacheKey(source: LiveChat['source'], id: string): string {
  return `${source}:${id}`
}

function getCachedLiveChat(source: LiveChat['source'], id: string): CachedLiveChat | undefined {
  const key = liveChatCacheKey(source, id)
  const hit = liveChatPageCache.get(key)
  if (!hit) return undefined
  liveChatPageCache.delete(key)
  liveChatPageCache.set(key, hit)
  return hit
}

function putCachedLiveChat(source: LiveChat['source'], id: string, page: LiveChatPage): void {
  const key = liveChatCacheKey(source, id)
  liveChatPageCache.delete(key)
  liveChatPageCache.set(key, { page, fetchedAt: Date.now() })
  while (liveChatPageCache.size > MAX_LIVE_CHAT_CACHE) {
    const oldest = liveChatPageCache.keys().next().value
    if (oldest === undefined) break
    liveChatPageCache.delete(oldest)
  }
}

export function clearLiveChatCache(): void {
  liveChatPageCache.clear()
  inFlightLiveChatLoads.clear()
  artifactCache.clear()
  inFlightArtifactLoads.clear()
}
subscribePrivacyEpoch(clearLiveChatCache)

export async function fetchLiveChatMessages(
  source: LiveChat['source'],
  id: string,
  before?: number,
): Promise<LiveChatPage> {
  const basePath = `/sessions/chats/${source}/${encodeURIComponent(id)}`
  const path = before !== undefined ? `${basePath}?before=${before}` : basePath
  const data = await api.get<LiveChatPage>(path)
  return {
    ...data,
    messages: Array.isArray(data?.messages) ? data.messages : [],
    earlier: data?.earlier ?? null,
  }
}

export function prefetchLiveChat(
  source: LiveChat['source'],
  id: string,
): Promise<LiveChatPage | null> {
  if (!id || isDemoMode()) return Promise.resolve(null)
  const key = liveChatCacheKey(source, id)
  const cached = getCachedLiveChat(source, id)
  if (cached && Date.now() - cached.fetchedAt < PREFETCH_COOLDOWN_MS) {
    return Promise.resolve(cached.page)
  }
  const existing = inFlightLiveChatLoads.get(key)
  if (existing) return existing
  const epoch = privacyEpoch()
  const req = fetchLiveChatMessages(source, id)
    .then((latest) => {
      if (epoch !== privacyEpoch()) return null
      const current = getCachedLiveChat(source, id)?.page ?? EMPTY
      const merged = mergeNewest(current, latest)
      putCachedLiveChat(source, id, merged)
      return merged
    })
    .finally(() => {
      if (epoch === privacyEpoch()) inFlightLiveChatLoads.delete(key)
    })
  inFlightLiveChatLoads.set(key, req)
  return req.catch(() => null)
}

export interface AntigravityArtifact {
  path: string
  name: string
  label: string
  kind: import('./ChatWorkspacePane').WorkspaceFileKind
  content?: string
  truncated?: boolean
}

function seedInlineArtifactPreviews(artifacts: AntigravityArtifact[]): void {
  for (const artifact of artifacts) {
    if (typeof artifact.content === 'string') {
      seedPreviewCache(artifact.path, {
        path: artifact.path,
        name: artifact.name,
        kind: artifact.kind,
        content: artifact.content,
        truncated: artifact.truncated,
      })
    }
  }
}

export async function fetchAntigravityArtifacts(
  sessionId: string,
): Promise<AntigravityArtifact[]> {
  if (!sessionId || isDemoMode()) return []
  const existing = inFlightArtifactLoads.get(sessionId)
  if (existing) return existing
  const epoch = privacyEpoch()
  const req = (async () => {
    try {
      const data = await api.get<{ artifacts?: AntigravityArtifact[] }>(
        `/chat/antigravity-artifacts?session_id=${encodeURIComponent(sessionId)}&include_content=true`,
      )
      if (epoch !== privacyEpoch()) return []
      const found = Array.isArray(data?.artifacts) ? data.artifacts : []
      seedInlineArtifactPreviews(found)
      artifactCache.delete(sessionId)
      artifactCache.set(sessionId, { artifacts: found, fetchedAt: Date.now() })
      while (artifactCache.size > MAX_LIVE_CHAT_CACHE) {
        const oldest = artifactCache.keys().next().value
        if (oldest === undefined) break
        artifactCache.delete(oldest)
      }
      return found
    } catch {
      return []
    } finally {
      if (epoch === privacyEpoch()) inFlightArtifactLoads.delete(sessionId)
    }
  })()
  inFlightArtifactLoads.set(sessionId, req)
  return req
}

export function prefetchAntigravityArtifacts(sessionId: string): Promise<AntigravityArtifact[]> {
  if (!sessionId || isDemoMode()) return Promise.resolve([])
  const cached = artifactCache.get(sessionId)
  if (cached && Date.now() - cached.fetchedAt < PREFETCH_COOLDOWN_MS) {
    return Promise.resolve(cached.artifacts)
  }
  return fetchAntigravityArtifacts(sessionId)
}

function clock(iso: string): string {
  const date = new Date(iso)
  return iso && !Number.isNaN(date.getTime())
    ? date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    : ''
}

interface StepBlockMeta {
  count: number
  items: string[]
  durationLabel: string
}

function formatDuration(ms: number): string {
  const totalSeconds = Math.floor(ms / 1000)
  if (totalSeconds < 1) return ''
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  if (hours > 0) return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`
  if (minutes > 0) return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`
  return `${seconds}s`
}

function summarizeStepItems(steps: string[]): string[] {
  const counts = new Map<string, number>()
  for (const step of steps) counts.set(step, (counts.get(step) ?? 0) + 1)
  return [...counts].map(([step, n]) => (n > 1 ? `${step} (${n} times)` : step))
}

function buildStepMeta(messages: LiveChatMessage[]): Map<string, StepBlockMeta> {
  const meta = new Map<string, StepBlockMeta>()
  let steps: string[] = []
  let stepsKey = ''
  let minMs: number | null = null
  let maxMs: number | null = null

  const flush = () => {
    if (steps.length) {
      const durationMs = minMs !== null && maxMs !== null ? maxMs - minMs : 0
      meta.set(`steps-${stepsKey}`, {
        count: steps.length,
        items: summarizeStepItems(steps),
        durationLabel: formatDuration(durationMs),
      })
    }
    steps = []
    stepsKey = ''
    minMs = null
    maxMs = null
  }

  for (const message of messages) {
    if (message.text) {
      flush()
    }
    if (message.steps.length) {
      if (!steps.length) stepsKey = message.key
      steps.push(...message.steps)
      const ts = message.timestamp ? Date.parse(message.timestamp) : Number.NaN
      if (!Number.isNaN(ts)) {
        minMs = minMs === null ? ts : Math.min(minMs, ts)
        maxMs = maxMs === null ? ts : Math.max(maxMs, ts)
      }
    }
  }
  flush()
  return meta
}

function ProviderGlyph({ provider }: { provider: Provider }) {
  return (
    <span
      aria-hidden="true"
      className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-md border border-slate-200/80 bg-slate-100 text-slate-600 dark:border-slate-700/70 dark:bg-slate-800/90 dark:text-slate-400"
    >
      {provider === 'claude' ? (
        <svg viewBox="0 0 16 16" className="h-3 w-3" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round">
          <path d="M8 2.5v11M2.5 8h11M4.2 4.2l7.6 7.6M11.8 4.2l-7.6 7.6" />
        </svg>
      ) : provider === 'codex' ? (
        <svg viewBox="0 0 16 16" className="h-3 w-3" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3.5 5l3 3-3 3M8.5 11h4" />
        </svg>
      ) : (
        <svg viewBox="0 0 16 16" className="h-3 w-3" fill="currentColor">
          <path d="M8 1.5l1.7 4.8L14.5 8l-4.8 1.7L8 14.5l-1.7-4.8L1.5 8l4.8-1.7L8 1.5z" />
        </svg>
      )}
    </span>
  )
}

export interface LiveChatViewProps {
  chat: LiveChat
  onPage?: (page: LiveChatPage) => void
  onTask?: () => void
  onFiles?: () => void
  /** Optional custom header (e.g. modal drawer header with close button). */
  header?: ReactNode
  /** Optional content placed on the right side of the default header (e.g. usage limit pill). */
  headerRight?: ReactNode
  /** Render the default header when no custom header is passed. Defaults to true. */
  showHeader?: boolean
  /** Optional custom footer (e.g. "Continue here" bar). Omit for the default read-only footer. */
  footer?: ReactNode
  /** Notified once the chat has loaded, and whenever its messages change (used by "Continue here"). */
  onMessagesChange?: (messages: LiveChatMessage[]) => void
  /** Open a local file path (e.g. Antigravity task.md or implementation_plan.md) in the right Workspace pane. */
  onOpenFileInWorkspace?: (path: string) => boolean | void
  /** Notified whenever Antigravity artifacts are discovered for the current chat. */
  onArtifactsChange?: (artifacts: AntigravityArtifact[]) => void
}

/**
 * Read-only live reader for one Claude, Codex, or Gemini chat.
 * Shared by both the modal drawer (LiveChatPanel) and the main chat area.
 */
export default function LiveChatView({
  chat, onPage, onTask, onFiles,
  header,
  headerRight,
  showHeader = true,
  footer,
  onMessagesChange,
  onOpenFileInWorkspace,
  onArtifactsChange,
}: LiveChatViewProps) {
  const initialCached = getCachedLiveChat(chat.source, chat.id)
  const [page, setPage] = useState<LiveChatPage>(() => initialCached?.page ?? EMPTY)
  const [revision, setRevision] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const [loaded, setLoaded] = useState<boolean>(() => Boolean(initialCached))
  const [error, setError] = useState('')
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const antigravitySessionId =
    chat.source === 'antigravity'
      ? ((chat as LiveChat & { sessionId?: string }).sessionId ?? chat.id)
      : ''
  const [artifacts, setArtifacts] = useState<AntigravityArtifact[]>(() =>
    antigravitySessionId ? (artifactCache.get(antigravitySessionId)?.artifacts ?? []) : [],
  )
  const [expandedSteps, setExpandedSteps] = useState<Record<string, boolean>>({})
  const scrollRef = useRef<HTMLDivElement>(null)
  const stickToBottom = useRef(true)
  const heightBeforeEarlier = useRef<number | null>(null)
  const onMessagesChangeRef = useRef(onMessagesChange)
  onMessagesChangeRef.current = onMessagesChange
  const onOpenFileInWorkspaceRef = useRef(onOpenFileInWorkspace)
  onOpenFileInWorkspaceRef.current = onOpenFileInWorkspace
  const onArtifactsChangeRef = useRef(onArtifactsChange)
  onArtifactsChangeRef.current = onArtifactsChange

  useEffect(() => {
    const cached = getCachedLiveChat(chat.source, chat.id)
    setPage(cached?.page ?? EMPTY)
    setLoaded(Boolean(cached))
    setError('')
    setLoadingEarlier(false)
    setExpandedSteps({})
    stickToBottom.current = true
    heightBeforeEarlier.current = null
  }, [chat.source, chat.id])

  useEffect(() => {
    let cancelled = false
    if (chat.source !== 'antigravity' || !antigravitySessionId || isDemoMode()) {
      setArtifacts([])
      onArtifactsChangeRef.current?.([])
      return
    }

    const cachedArtifacts = artifactCache.get(antigravitySessionId)?.artifacts
    if (cachedArtifacts) {
      setArtifacts(cachedArtifacts)
      onArtifactsChangeRef.current?.(cachedArtifacts)
    } else {
      setArtifacts([])
      onArtifactsChangeRef.current?.([])
    }

    void fetchAntigravityArtifacts(antigravitySessionId).then((found) => {
      if (cancelled) return
      setArtifacts(found)
      if (onArtifactsChangeRef.current) {
        onArtifactsChangeRef.current(found)
      } else if (
        found.length > 0 &&
        onOpenFileInWorkspaceRef.current &&
        (typeof window === 'undefined' || window.innerWidth >= 1024)
      ) {
        for (let i = found.length - 1; i >= 0; i -= 1) {
          onOpenFileInWorkspaceRef.current(found[i].path)
        }
      }
    })

    return () => {
      cancelled = true
    }
  }, [chat.source, antigravitySessionId])

  // Before the messages are seen, or pressing Continue at once would start an empty chat.
  useLayoutEffect(() => {
    if (loaded) {
      onMessagesChangeRef.current?.(page.messages)
      onPage?.(page)
    }
  }, [loaded, page, onPage])

  useEffect(() => {
    const epoch = privacyEpoch()
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = async () => {
      if (!document.hidden) {
        try {
          const key = liveChatCacheKey(chat.source, chat.id)
          const pending = inFlightLiveChatLoads.get(key)
          const latest = pending ? await pending : await fetchLiveChatMessages(chat.source, chat.id)
          if (stopped || !latest || epoch !== privacyEpoch()) return
          setPage((shown) => {
            const merged = mergeNewest(shown, latest)
            putCachedLiveChat(chat.source, chat.id, merged)
            return merged
          })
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
  }, [chat.source, chat.id, revision])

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
      const epoch = privacyEpoch()
      const older = await fetchLiveChatMessages(chat.source, chat.id, page.earlier)
      if (epoch !== privacyEpoch()) return
      heightBeforeEarlier.current = scrollRef.current?.scrollHeight ?? null
      setPage((shown) => prependEarlier(shown, older))
    } catch {
      setError('Could not load earlier messages. Try again.')
    } finally {
      setLoadingEarlier(false)
    }
  }

  const blocks = useMemo(() => toBlocks(page.messages), [page.messages])
  const stepMeta = useMemo(() => buildStepMeta(page.messages), [page.messages])
  const name = PROVIDER_NAMES[chat.provider]
  const native = typeof page.can_reply === 'boolean' && !isDemoMode()
  const files = page.changed_files
  const working = (page.state ?? chat.state) === 'working'

  const toggleSteps = (key: string) => {
    setExpandedSteps((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  return (
    <div
      data-testid="live-chat-view"
      className="flex min-h-0 flex-1 flex-col bg-white dark:bg-[#0B0F18]"
    >
      {header !== undefined ? (
        header
      ) : showHeader ? (
        <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-[#0B0F18] px-4 py-2.5">
          <ProviderTag provider={chat.provider} />
          <div className="min-w-0 flex-1">
            <div className="flex min-w-0 items-center gap-2">
              <h2 className="truncate text-base font-semibold text-slate-900 dark:text-slate-100">
                {chat.title}
              </h2>
            </div>
            <p className="flex items-center gap-1.5 truncate text-xs text-slate-600 dark:text-slate-400">
              {working && (
                <span
                  data-testid="live-chat-working-dot"
                  className="h-1.5 w-1.5 shrink-0 rounded-full bg-cyan-500 dark:bg-[#22D3EE] motion-safe:animate-pulse motion-reduce:animate-none"
                  aria-hidden="true"
                />
              )}
              <span className="truncate">
                {[chat.app, chat.project, working ? 'Working' : quietLabel(chat.age_seconds)]
                  .filter(Boolean)
                  .join(' · ')}
              </span>
            </p>
          </div>
          {artifacts.length > 0 && onOpenFileInWorkspace && (
            <div
              data-testid="live-chat-antigravity-artifacts"
              className="flex shrink-0 items-center gap-1.5"
            >
              {artifacts.map((artifact) => (
                <button
                  key={artifact.path}
                  type="button"
                  data-testid={`antigravity-artifact-pill-${artifact.name}`}
                  onClick={() => onOpenFileInWorkspace(artifact.path)}
                  title={`Open ${artifact.name} in Workspace`}
                  className="inline-flex items-center gap-1 rounded-full border border-blue-200 bg-blue-50 px-2.5 py-0.5 text-xs font-medium text-blue-700 hover:bg-blue-100 dark:border-blue-500/30 dark:bg-blue-500/15 dark:text-blue-300 dark:hover:bg-blue-500/25 transition-colors cursor-pointer"
                >
                  <span>{artifact.label}</span>
                </button>
              ))}
            </div>
          )}
          {headerRight && <div className="shrink-0">{headerRight}</div>}
        </header>
      ) : null}

      <div
        ref={scrollRef}
        data-testid="live-chat-scroll"
        tabIndex={0}
        aria-label="Messages"
        onScroll={(event) => {
          const el = event.currentTarget
          stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX
        }}
        className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden bg-white dark:bg-[#0B0F18] px-5 py-5"
      >
        {!loaded && !error && (
          <p className="text-sm text-slate-600 dark:text-slate-400">Opening chat...</p>
        )}
        {page.earlier !== null && (
          <div className="mb-5 text-center">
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
        <div className="space-y-6">
          {blocks.map((block) => {
            if (block.kind === 'steps') {
              const meta = stepMeta.get(block.key)
              const count = meta?.count ?? 1
              const items = meta?.items ?? [block.text]
              const durationLabel = meta?.durationLabel ?? ''
              const isExpanded = Boolean(expandedSteps[block.key])
              const summaryLabel = `${count === 1 ? '1 action' : `${count} actions`}${
                durationLabel ? ` · ${durationLabel}` : ''
              }`

              return (
                <div key={block.key} data-testid="live-chat-steps" className="py-0.5">
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    onClick={() => toggleSteps(block.key)}
                    className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-700 dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-slate-200 transition-colors cursor-pointer"
                  >
                    <span
                      aria-hidden="true"
                      className={`inline-block text-slate-400 dark:text-slate-500 transition-transform ${
                        isExpanded ? 'rotate-90' : ''
                      }`}
                    >
                      ›
                    </span>
                    <span>{summaryLabel}</span>
                  </button>
                  <div
                    data-testid="live-chat-steps-details"
                    hidden={!isExpanded}
                    className="mt-1.5 ml-3 border-l-2 border-slate-200 dark:border-slate-800 pl-3 py-0.5 text-xs text-slate-600 dark:text-slate-400 [overflow-wrap:anywhere]"
                  >
                    {items.length > 1 ? (
                      <ul className="space-y-1">
                        {items.map((item, idx) => (
                          <li key={`${item}-${idx}`}>{item}</li>
                        ))}
                      </ul>
                    ) : (
                      <p>{block.text}</p>
                    )}
                  </div>
                </div>
              )
            }

            const ts = clock(block.message.timestamp)
            if (block.message.role === 'user') {
              return (
                <article
                  key={block.key}
                  data-testid="live-chat-user-message"
                  className="ml-auto max-w-[82%] rounded-2xl border border-blue-500/20 bg-blue-500/10 dark:bg-blue-500/15 px-4 py-2.5"
                >
                  <p className="mb-1 flex items-center justify-between gap-3 text-xs">
                    <span className="font-semibold text-blue-900 dark:text-blue-200">You</span>
                    {ts && <span className="font-normal text-slate-500 dark:text-slate-400">{ts}</span>}
                  </p>
                  <div className="chat-bubble-content text-sm leading-relaxed text-slate-900 dark:text-slate-100 [overflow-wrap:anywhere]">
                    {renderMarkdown(block.message.text)}
                  </div>
                  {block.message.truncated && (
                    <p className="mt-2 text-xs text-slate-600 dark:text-slate-400">
                      This message is very long. Open {chat.app} to read the rest.
                    </p>
                  )}
                </article>
              )
            }

            return (
              <article
                key={block.key}
                data-testid="live-chat-assistant-message"
                className="max-w-full py-0.5"
              >
                <p className="mb-1.5 flex items-center gap-2 text-xs">
                  <ProviderGlyph provider={chat.provider} />
                  <span className="font-semibold text-slate-800 dark:text-slate-200">{name}</span>
                  {ts && <span className="font-normal text-slate-500 dark:text-slate-400">{ts}</span>}
                </p>
                <div className="chat-bubble-content text-sm leading-relaxed text-slate-900 dark:text-slate-100 [overflow-wrap:anywhere]">
                  {renderMarkdown(block.message.text)}
                </div>
                {block.message.truncated && (
                  <p className="mt-2 text-xs text-slate-600 dark:text-slate-400">
                    This message is very long. Open {chat.app} to read the rest.
                  </p>
                )}
              </article>
            )
          })}
        </div>
        {page.task_plan?.todos.length ? <div className="mt-4">
          <PlanCard plan={page.task_plan} app={chat.app} onOpen={onTask ?? (() => setExpanded(!expanded))} />
          {expanded && <TodoListPanel {...page.task_plan} />}
        </div> : null}
        {files && files.count > 0 && <details className="mt-3 rounded-xl border p-3 text-sm dark:border-slate-700">
          <summary className="cursor-pointer">{files.count} {files.count === 1 ? 'file' : 'files'} changed (+{files.additions} -{files.deletions})</summary>
          {files.files.map(file => <p className="break-all" key={file.path}>{file.path}</p>)}
        </details>}
        {onFiles && artifacts.length > 0 && <button className="min-h-11 text-blue-600 dark:text-blue-400" onClick={onFiles}>View all {artifacts.length} files</button>}
        {page.background_tasks?.map((task, i) => <p key={i} className="mt-2 truncate rounded-full bg-blue-500/10 px-3 py-2 text-sm">Running · {task.summary}</p>)}
        {error && (
          <p role="alert" className="mt-4 text-sm text-amber-700 dark:text-amber-300">
            {error}
          </p>
        )}
      </div>

      {native && <NativeReply key={chat.key} chat={chat} page={page} refresh={() => setRevision(n => n + 1)} />}
      {footer !== undefined ? (
        footer
      ) : native ? null : (
        <footer className="shrink-0 border-t border-slate-200 dark:border-slate-800 bg-white dark:bg-[#0B0F18] px-4 py-2 text-xs text-slate-600 dark:text-slate-400">
          You can read this chat here. To reply, open {chat.app}.
        </footer>
      )}
    </div>
  )
}
