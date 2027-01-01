import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useInRouterContext } from 'react-router-dom'
import Icon from './Icon'
import { prefetchAntigravityArtifacts, prefetchLiveChat } from './LiveChatView'
import { formatRelative } from '../lib/time'
import { quietLabel, type LiveChat } from '../lib/liveChats'
import type { ChatSessionItem } from './ChatSessionsBar'
import { SEARCHABLE, useWordsInChats } from '../hooks/useWordsInChats'
import { NO_FILTERS, PERIODS, daysNeeded, inPeriod, type ChatApp, type ChatFilters, type ChatPeriod } from '../lib/chatFilters'

export interface ChatListProps {
  tabs: ChatSessionItem[]
  activeTabId?: string | null
  externalChats?: LiveChat[]
  activeExternalChatKey?: string | null
  loadingExternal?: boolean
  externalUnavailable?: string[]
  onSelectTab: (id: string) => void
  onSelectExternalChat?: (chat: LiveChat) => void
  onNewChat: () => void
  onRenameTab: (id: string, newName: string) => void
  onStopTab?: (id: string) => void
  onArchiveTab: (id: string, archived: boolean) => void
  onDeleteTab: (id: string) => void
  onSearchOlderChats?: () => void
  /** Show the top header with title and New chat button. Defaults to true. */
  showHeader?: boolean
  /** Optional extra header action rendered next to New chat (e.g. Clear all history). */
  headerExtra?: ReactNode
  /** Asks for other apps' chats from further back than the last day. */
  onNeedDays?: (days: number) => void
  /** True while those older chats are on their way. */
  loadingOlder?: boolean
  /** Closes the list. The header then shows a small arrow for it. */
  onCollapse?: () => void
  /** Optional now timestamp for deterministic grouping in tests. */
  now?: Date
  className?: string
}

type DayBucket = 'today' | 'yesterday' | 'earlier'

type UnifiedChatEntry =
  | {
      kind: 'youros'
      id: string
      sortMs: number
      isWorking: boolean
      needsYou: boolean
      dayBucket: DayBucket
      tab: ChatSessionItem
    }
  | {
      kind: 'external'
      id: string
      sortMs: number
      isWorking: boolean
      needsYou: boolean
      dayBucket: DayBucket
      chat: LiveChat
    }

export function formatDisplayTitle(name: string | null | undefined): string {
  const cleaned = (name ?? '')
    .replace(
      /<(command-message|command-name|local-command-stdout|ide_opened_file|system-reminder)(?:\s+[^>]*)?>[\s\S]*?<\/\1>/gi,
      ' ',
    )
    .replace(/\[Pasted text #\d+[^\]]*\]/gi, ' ')
    .replace(/<\/?[A-Za-z][A-Za-z0-9_:-]*(?:\s+[^>]*)?>/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^(?:(?:#+|>)\s*|[-*]+\s+)+/, '')
    .trim()
  if (!cleaned || cleaned === 'New Chat' || cleaned === 'New chat') return 'New chat'
  return cleaned
}

function tabNeedsUser(tab: ChatSessionItem): boolean {
  const extended = tab as ChatSessionItem & {
    needsApproval?: boolean
    pendingApproval?: boolean
    needsInput?: boolean
  }
  const status = tab.status as string
  return (
    status === 'needs_approval' ||
    status === 'needs_input' ||
    status === 'pending_approval' ||
    Boolean(extended.needsApproval) ||
    Boolean(extended.pendingApproval) ||
    Boolean(extended.needsInput)
  )
}

function formatProviderLabel(provider: string | null | undefined): string | null {
  const trimmed = (provider ?? '').trim()
  if (!trimmed) return null
  const lower = trimmed.toLowerCase()
  if (lower === 'claude') return 'Claude'
  if (lower === 'gemini') return 'Gemini'
  if (lower === 'codex') return 'Codex'
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1)
}

function formatExternalAppLabel(chat: LiveChat): string {
  if (chat.app && chat.app.trim()) return chat.app.trim()
  switch (chat.source) {
    case 'claude':
      return 'Claude Code'
    case 'codex':
      return 'Codex'
    case 'antigravity':
      return 'Antigravity'
    case 'gemini-cli':
      return 'Gemini CLI'
    default:
      return 'AI app'
  }
}

function isBackgroundExternalChat(chat: LiveChat): boolean {
  const raw = chat as LiveChat & { kind?: string; isBackground?: boolean }
  return Boolean(raw.background || raw.isBackground || raw.kind === 'background')
}

function isSameCalendarDay(ms: number, target: Date): boolean {
  const d = new Date(ms)
  if (Number.isNaN(d.getTime())) return false
  return (
    d.getFullYear() === target.getFullYear() &&
    d.getMonth() === target.getMonth() &&
    d.getDate() === target.getDate()
  )
}

function getDayBucket(ms: number, now: Date): DayBucket {
  if (isSameCalendarDay(ms, now)) return 'today'
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
  if (isSameCalendarDay(ms, yesterday)) return 'yesterday'
  return 'earlier'
}

function parseTabSortMs(tab: ChatSessionItem, nowMs: number): { ms: number; dayBucket: DayBucket } {
  const nowDate = new Date(nowMs)
  if (!tab.lastUpdatedAt) {
    return { ms: nowMs, dayBucket: 'today' }
  }
  const parsed = Date.parse(tab.lastUpdatedAt)
  if (Number.isNaN(parsed)) {
    return { ms: nowMs, dayBucket: 'today' }
  }
  return { ms: parsed, dayBucket: getDayBucket(parsed, nowDate) }
}

function parseExternalSortMs(chat: LiveChat, nowMs: number): { ms: number; dayBucket: DayBucket } {
  const nowDate = new Date(nowMs)
  if (chat.last_active_at) {
    const parsed = Date.parse(chat.last_active_at)
    if (!Number.isNaN(parsed)) {
      return { ms: parsed, dayBucket: getDayBucket(parsed, nowDate) }
    }
  }
  const fallbackMs = nowMs - Math.max(0, chat.age_seconds) * 1000
  return { ms: fallbackMs, dayBucket: getDayBucket(fallbackMs, nowDate) }
}

function filterClass(isSet: boolean): string {
  return `w-full min-w-0 min-h-[44px] lg:min-h-[32px] rounded-lg border px-2 py-1 text-base lg:text-xs font-medium focus:outline-none focus:ring-2 focus:ring-blue-500/30 ${
    isSet
      ? 'border-blue-300 dark:border-blue-500/50 bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300'
      : 'border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-300'
  }`
}

function getStatusDotClass(tab: ChatSessionItem): string | null {
  if (tab.status === 'working') {
    return 'bg-cyan-500 dark:bg-[#22D3EE] motion-safe:animate-pulse motion-reduce:animate-none'
  }
  if (tabNeedsUser(tab)) {
    return 'bg-amber-500 dark:bg-[#FBBF24]'
  }
  return null
}

function getTabMessageCountLabel(session: ChatSessionItem): string {
  if (session.messageCount === 1) return '1 message'
  if (session.messageCount > 1) return `${session.messageCount} messages`
  return 'No messages'
}

function getTabStatusText(session: ChatSessionItem): string {
  if (session.status === 'working') return 'Working'
  if (session.status === 'waiting') {
    return session.waitingForName
      ? `Waiting for ${formatDisplayTitle(session.waitingForName)}`
      : 'Waiting'
  }
  if (session.status === 'needs_approval') return 'Needs approval'
  return formatRelative(session.lastUpdatedAt)
}

function OlderChatsLink({ onSearchOlderChats }: { onSearchOlderChats?: () => void }) {
  const inRouter = useInRouterContext()
  const linkClass =
    'flex min-h-[44px] w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800/80 hover:text-slate-900 dark:hover:text-white transition-colors'

  if (onSearchOlderChats) {
    return (
      <button
        type="button"
        onClick={onSearchOlderChats}
        data-testid="search-older-chats-link"
        className={linkClass}
      >
        <span className="inline-flex items-center gap-2">
          <Icon name="history" className="text-base text-slate-500 dark:text-slate-400" />
          <span>Search older chats</span>
        </span>
        <Icon name="chevron_right" className="text-base text-slate-400" />
      </button>
    )
  }

  if (inRouter) {
    return (
      <Link to="/transcripts" data-testid="search-older-chats-link" className={linkClass}>
        <span className="inline-flex items-center gap-2">
          <Icon name="history" className="text-base text-slate-500 dark:text-slate-400" />
          <span>Search older chats</span>
        </span>
        <Icon name="chevron_right" className="text-base text-slate-400" />
      </Link>
    )
  }

  return (
    <a href="/transcripts" data-testid="search-older-chats-link" className={linkClass}>
      <span className="inline-flex items-center gap-2">
        <Icon name="history" className="text-base text-slate-500 dark:text-slate-400" />
        <span>Search older chats</span>
      </span>
      <Icon name="chevron_right" className="text-base text-slate-400" />
    </a>
  )
}

/**
 * Unified list of yourOS chats and outside AI app chats (Claude Code, Codex,
 * Antigravity, Gemini CLI), grouped into Working now, Needs you, Today,
 * Yesterday, and Earlier.
 */
export function ChatList({
  tabs,
  activeTabId = null,
  externalChats = [],
  activeExternalChatKey = null,
  externalUnavailable = [],
  onSelectTab,
  onSelectExternalChat,
  onNewChat,
  onRenameTab,
  onStopTab,
  onArchiveTab,
  onDeleteTab,
  onSearchOlderChats,
  showHeader = true,
  headerExtra,
  onCollapse,
  onNeedDays,
  loadingOlder = false,
  now,
  className = '',
}: ChatListProps) {
  const [searchQuery, setSearchQuery] = useState('')
  const [filters, setFilters] = useState<ChatFilters>(NO_FILTERS)
  const wordHits = useWordsInChats(searchQuery, filters)
  const inRouter = useInRouterContext()
  const [showBackground, setShowBackground] = useState(false)
  const [showArchived, setShowArchived] = useState(false)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState('')
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const [openMenuId, setOpenMenuId] = useState<string | null>(null)
  const renameInputRef = useRef<HTMLInputElement | null>(null)
  const menuContainerRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (renamingId && renameInputRef.current) {
      renameInputRef.current.focus()
      renameInputRef.current.select()
    }
  }, [renamingId])

  useEffect(() => {
    if (!openMenuId) return

    function handlePointerDown(event: MouseEvent) {
      if (
        menuContainerRef.current &&
        !menuContainerRef.current.contains(event.target as Node)
      ) {
        setOpenMenuId(null)
      }
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        setOpenMenuId(null)
      }
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [openMenuId])

  const activeTabs = useMemo(() => tabs.filter((tab) => !tab.archived), [tabs])
  const archivedTabs = useMemo(() => tabs.filter((tab) => Boolean(tab.archived)), [tabs])
  const normalizedQuery = searchQuery.trim().toLowerCase()
  const nowMs = now ? now.getTime() : Date.now()

  const { foregroundExternal, backgroundExternal } = useMemo(() => {
    const fg: LiveChat[] = []
    const bg: LiveChat[] = []
    for (const chat of externalChats) {
      if (isBackgroundExternalChat(chat)) {
        bg.push(chat)
      } else {
        fg.push(chat)
      }
    }
    return { foregroundExternal: fg, backgroundExternal: bg }
  }, [externalChats])

  const changeFilters = (change: Partial<ChatFilters>) => {
    const next = { ...filters, ...change }
    setFilters(next)
    onNeedDays?.(daysNeeded(next, now ? now.getTime() : Date.now()))
  }
  const isFiltered = filters.app !== 'all' || filters.period !== 'recent'
  const hasGeminiCli = externalChats.some((chat) => chat.source === 'gemini-cli')
  const apps: { id: ChatApp; label: string }[] = [
    { id: 'all', label: 'All apps' },
    { id: 'youros', label: 'yourOS' },
    { id: 'claude', label: 'Claude Code' },
    { id: 'codex', label: 'Codex' },
    { id: 'antigravity', label: 'Antigravity' },
    ...(hasGeminiCli ? [{ id: 'gemini-cli' as const, label: 'Gemini CLI' }] : []),
  ]

  const matchesTabQuery = (tab: ChatSessionItem) => {
    if (filters.app !== 'all' && filters.app !== 'youros') return false
    if (!inPeriod(parseTabSortMs(tab, nowMs).ms, filters, nowMs)) return false
    if (!normalizedQuery) return true
    const display = formatDisplayTitle(tab.name).toLowerCase()
    const provider = (formatProviderLabel(tab.provider) ?? '').toLowerCase()
    return (
      display.includes(normalizedQuery) ||
      tab.name.toLowerCase().includes(normalizedQuery) ||
      provider.includes(normalizedQuery) ||
      'youros'.includes(normalizedQuery)
    )
  }

  const matchesExternalQuery = (chat: LiveChat) => {
    if (filters.app !== 'all' && filters.app !== chat.source) return false
    if (!inPeriod(parseExternalSortMs(chat, nowMs).ms, filters, nowMs)) return false
    if (!normalizedQuery) return true
    const appLabel = formatExternalAppLabel(chat).toLowerCase()
    const display = formatDisplayTitle(chat.title).toLowerCase()
    return (
      display.includes(normalizedQuery) ||
      chat.title.toLowerCase().includes(normalizedQuery) ||
      appLabel.includes(normalizedQuery) ||
      chat.project.toLowerCase().includes(normalizedQuery) ||
      chat.provider.toLowerCase().includes(normalizedQuery)
    )
  }

  const unifiedEntries = useMemo<UnifiedChatEntry[]>(() => {
    const items: UnifiedChatEntry[] = []

    for (const tab of activeTabs) {
      if (!matchesTabQuery(tab)) continue
      const { ms, dayBucket } = parseTabSortMs(tab, nowMs)
      const needsYou = tabNeedsUser(tab)
      const isWorking = !needsYou && (tab.status === 'working' || tab.status === 'waiting')
      items.push({
        kind: 'youros',
        id: `youros:${tab.id}`,
        sortMs: ms,
        isWorking,
        needsYou,
        dayBucket,
        tab,
      })
    }

    for (const chat of foregroundExternal) {
      if (!matchesExternalQuery(chat)) continue
      const { ms, dayBucket } = parseExternalSortMs(chat, nowMs)
      items.push({
        kind: 'external',
        id: `ext:${chat.key}`,
        sortMs: ms,
        isWorking: chat.state === 'working',
        needsYou: false,
        dayBucket,
        chat,
      })
    }

    items.sort((a, b) => b.sortMs - a.sortMs)
    return items
  }, [activeTabs, foregroundExternal, normalizedQuery, filters, nowMs])

  const grouped = useMemo(() => {
    const workingNow: UnifiedChatEntry[] = []
    const needsYou: UnifiedChatEntry[] = []
    const today: UnifiedChatEntry[] = []
    const yesterday: UnifiedChatEntry[] = []
    const earlier: UnifiedChatEntry[] = []
    for (const entry of unifiedEntries) {
      if (entry.isWorking) {
        workingNow.push(entry)
      } else if (entry.needsYou) {
        needsYou.push(entry)
      } else if (entry.dayBucket === 'today') {
        today.push(entry)
      } else if (entry.dayBucket === 'yesterday') {
        yesterday.push(entry)
      } else {
        earlier.push(entry)
      }
    }
    return { workingNow, needsYou, today, yesterday, earlier }
  }, [unifiedEntries])

  const filteredBackground = useMemo(() => {
    return backgroundExternal
      .filter(matchesExternalQuery)
      .sort((a, b) => parseExternalSortMs(b, nowMs).ms - parseExternalSortMs(a, nowMs).ms)
  }, [backgroundExternal, normalizedQuery, filters, nowMs])

  const filteredArchivedTabs = useMemo(() => {
    return archivedTabs.filter(matchesTabQuery)
  }, [archivedTabs, normalizedQuery, filters, nowMs])

  function handleStartRename(session: ChatSessionItem) {
    setOpenMenuId(null)
    setConfirmDeleteId(null)
    setRenamingId(session.id)
    setRenameDraft(formatDisplayTitle(session.name))
  }

  function handleCommitRename(session: ChatSessionItem) {
    const trimmed = renameDraft.trim()
    const currentDisplay = formatDisplayTitle(session.name)
    setRenamingId(null)
    setRenameDraft('')
    if (trimmed && trimmed !== currentDisplay && trimmed !== session.name) {
      onRenameTab(session.id, trimmed)
    }
  }

  function handleCancelRename() {
    setRenamingId(null)
    setRenameDraft('')
  }

  function handleDeleteClick(session: ChatSessionItem) {
    setOpenMenuId(null)
    setRenamingId(null)
    if (session.messageCount > 0) {
      setConfirmDeleteId(session.id)
      return
    }
    setConfirmDeleteId(null)
    onDeleteTab(session.id)
  }

  function handleConfirmDelete(id: string) {
    setConfirmDeleteId(null)
    onDeleteTab(id)
  }

  function renderYourosRow(session: ChatSessionItem, isArchivedRow: boolean) {
    const isActive = !activeExternalChatKey && session.id === activeTabId
    const displayTitle = formatDisplayTitle(session.name)
    const providerLabel = formatProviderLabel(session.provider)
    const statusText = getTabStatusText(session)
    const messageCountLabel = getTabMessageCountLabel(session)
    const statusDotClass = getStatusDotClass(session)
    const needsUser = tabNeedsUser(session)
    const isRenaming = renamingId === session.id
    const isConfirmingDelete = confirmDeleteId === session.id
    const isMenuOpen = openMenuId === session.id

    return (
      <div
        key={`youros-${session.id}`}
        data-testid={`tab-${session.id}`}
        title={`${displayTitle} (${messageCountLabel})`}
        onClick={() => {
          if (!isArchivedRow && !isRenaming) {
            setOpenMenuId(null)
            onSelectTab(session.id)
          }
        }}
        className={`group relative rounded-lg border-l-2 px-2.5 py-2 transition-colors ${
          isMenuOpen ? 'z-20' : ''
        } ${
          isActive
            ? 'border-l-blue-600 bg-blue-500/10 dark:border-l-[#60A5FA] dark:bg-blue-500/15'
            : 'border-l-transparent bg-transparent hover:bg-slate-200/50 dark:hover:bg-white/[0.04]'
        } ${isArchivedRow ? 'opacity-85' : 'cursor-pointer'}`}
      >
        <div className="flex flex-col gap-1.5">
          <div className="flex min-w-0 items-start gap-2">
            {statusDotClass && (
              <span
                className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${statusDotClass}`}
                aria-hidden="true"
              />
            )}
            <div className="min-w-0 flex-1">
              {isRenaming ? (
                <div
                  className="flex items-center gap-1.5"
                  onClick={(event) => event.stopPropagation()}
                >
                  <input
                    ref={renameInputRef}
                    type="text"
                    value={renameDraft}
                    onChange={(event) => setRenameDraft(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter') {
                        event.preventDefault()
                        event.stopPropagation()
                        handleCommitRename(session)
                      } else if (event.key === 'Escape') {
                        event.preventDefault()
                        event.stopPropagation()
                        handleCancelRename()
                      }
                    }}
                    data-testid={`rename-input-${session.id}`}
                    aria-label={`Rename ${displayTitle}`}
                    className="w-full min-w-0 rounded-lg border border-blue-500 bg-white dark:bg-slate-950 px-2 py-1 text-base lg:text-sm text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-blue-500/40"
                  />
                  <button
                    type="button"
                    onClick={(event) => {
                      event.stopPropagation()
                      handleCommitRename(session)
                    }}
                    aria-label="Save name"
                    className="rounded-lg bg-blue-600 px-2 py-1 text-xs font-medium text-white hover:bg-blue-500 transition-colors"
                  >
                    Save
                  </button>
                  <button
                    type="button"
                    onClick={(event) => {
                      event.stopPropagation()
                      handleCancelRename()
                    }}
                    aria-label="Cancel rename"
                    className="rounded-lg px-2 py-1 text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors"
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <div className="flex items-start justify-between gap-1.5">
                  <button
                    type="button"
                    onClick={(event) => {
                      event.stopPropagation()
                      if (!isArchivedRow) {
                        setOpenMenuId(null)
                        onSelectTab(session.id)
                      }
                    }}
                    className="min-w-0 flex-1 text-left"
                  >
                    <span className="block break-words text-sm font-medium leading-snug text-slate-900 dark:text-white">
                      {displayTitle}
                    </span>
                  </button>

                  {!isConfirmingDelete && (
                    <div
                      ref={isMenuOpen ? menuContainerRef : null}
                      className="relative -mr-1 flex shrink-0 items-center self-center"
                      onClick={(event) => event.stopPropagation()}
                    >
                      {!isArchivedRow && session.status === 'working' && onStopTab && (
                        <button
                          type="button"
                          onClick={() => onStopTab(session.id)}
                          data-testid={`stop-session-${session.id}`}
                          aria-label={`Stop ${displayTitle}`}
                          title="Stop response"
                          className="inline-flex items-center justify-center rounded-md bg-red-500/10 p-1 text-red-600 dark:text-red-400 hover:bg-red-500/20 transition-colors cursor-pointer"
                        >
                          <Icon name="stop" className="text-xs" />
                        </button>
                      )}

                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation()
                          setOpenMenuId((prev) => (prev === session.id ? null : session.id))
                        }}
                        data-testid={`chat-row-menu-${session.id}`}
                        aria-label="Chat actions"
                        aria-haspopup="menu"
                        aria-expanded={isMenuOpen}
                        title="Chat actions"
                        className={`inline-flex h-6 items-center justify-center rounded-md text-slate-500 dark:text-slate-400 hover:bg-slate-200/80 dark:hover:bg-slate-700/80 hover:text-slate-900 dark:hover:text-white transition-all cursor-pointer ${
                          isMenuOpen
                            ? 'ml-1 w-6 opacity-100 bg-slate-200/80 dark:bg-slate-700/80 text-slate-900 dark:text-white'
                            : 'ml-1 w-6 opacity-100 md:ml-0 md:w-0 md:overflow-hidden md:opacity-0 md:group-hover:ml-1 md:group-focus-within:ml-1 md:group-hover:w-6 md:group-hover:opacity-100 md:group-focus-within:w-6 md:group-focus-within:opacity-100'
                        }`}
                      >
                        <Icon name="more_horiz" className="text-base" />
                      </button>

                      {isMenuOpen && (
                        <div
                          role="menu"
                          aria-label={`Actions for ${displayTitle}`}
                          data-testid={`chat-row-menu-popover-${session.id}`}
                          className="absolute right-0 top-full mt-1 z-30 min-w-[144px] rounded-xl border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#171E2E] p-1 shadow-lg shadow-slate-900/10 dark:shadow-black/40"
                        >
                          {!isArchivedRow && (
                            <button
                              type="button"
                              role="menuitem"
                              onClick={(event) => {
                                event.stopPropagation()
                                setOpenMenuId(null)
                                handleStartRename(session)
                              }}
                              data-testid={`rename-session-${session.id}`}
                              aria-label={`Rename ${displayTitle}`}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer"
                            >
                              <Icon name="edit" className="text-sm text-slate-400" />
                              <span>Rename</span>
                            </button>
                          )}

                          {isArchivedRow ? (
                            <button
                              type="button"
                              role="menuitem"
                              onClick={(event) => {
                                event.stopPropagation()
                                setOpenMenuId(null)
                                onArchiveTab(session.id, false)
                              }}
                              data-testid={`restore-session-${session.id}`}
                              aria-label={`Restore ${displayTitle}`}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer"
                            >
                              <Icon name="unarchive" className="text-sm text-slate-400" />
                              <span>Restore</span>
                            </button>
                          ) : (
                            <button
                              type="button"
                              role="menuitem"
                              onClick={(event) => {
                                event.stopPropagation()
                                setOpenMenuId(null)
                                onArchiveTab(session.id, true)
                              }}
                              data-testid={`archive-session-${session.id}`}
                              aria-label={`Archive ${displayTitle}`}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer"
                            >
                              <Icon name="archive" className="text-sm text-slate-400" />
                              <span>Archive</span>
                            </button>
                          )}

                          <div className="my-1 border-t border-slate-100 dark:border-slate-800" />

                          <button
                            type="button"
                            role="menuitem"
                            onClick={(event) => {
                              event.stopPropagation()
                              setOpenMenuId(null)
                              handleDeleteClick(session)
                            }}
                            data-testid={`close-tab-${session.id}`}
                            aria-label={`Delete ${displayTitle}`}
                            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs font-medium text-red-600 dark:text-red-400 hover:bg-red-500/10 transition-colors cursor-pointer"
                          >
                            <Icon name="delete" className="text-sm" />
                            <span>Delete</span>
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}

              <div
                data-testid={`chat-row-meta-${session.id}`}
                className="mt-0.5 flex flex-wrap items-center text-[11px] text-slate-500 dark:text-slate-400"
              >
                <span className="font-medium text-slate-600 dark:text-slate-400">yourOS</span>
                {providerLabel && (
                  <>
                    <span className="mx-1 text-slate-300 dark:text-slate-600 select-none"> · </span>
                    <span className="font-medium text-slate-500 dark:text-slate-400">
                      {providerLabel}
                    </span>
                  </>
                )}
                {statusText && (
                  <>
                    <span className="mx-1 text-slate-300 dark:text-slate-600 select-none"> · </span>
                    <span
                      className={
                        session.status === 'working'
                          ? 'font-medium text-cyan-600 dark:text-[#22D3EE]'
                          : needsUser
                            ? 'font-medium text-amber-600 dark:text-[#FBBF24]'
                            : ''
                      }
                    >
                      {statusText}
                    </span>
                  </>
                )}
              </div>
            </div>
          </div>

          {!isRenaming && isConfirmingDelete && (
            <div
              className="flex items-center justify-end gap-1 rounded-lg border border-red-500/30 bg-red-500/10 px-2 py-1"
              onClick={(event) => event.stopPropagation()}
            >
              <span className="mr-auto text-xs font-medium text-red-700 dark:text-red-300">
                Delete?
              </span>
              <button
                type="button"
                onClick={() => handleConfirmDelete(session.id)}
                data-testid={`confirm-delete-session-${session.id}`}
                className="rounded bg-red-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-red-500 transition-colors cursor-pointer"
              >
                Confirm
              </button>
              <button
                type="button"
                onClick={() => setConfirmDeleteId(null)}
                data-testid={`cancel-delete-session-${session.id}`}
                className="rounded px-1.5 py-0.5 text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer"
              >
                Cancel
              </button>
            </div>
          )}
        </div>
      </div>
    )
  }

  function renderExternalRow(chat: LiveChat) {
    const isActive = activeExternalChatKey === chat.key
    const working = chat.state === 'working'
    const appLabel = formatExternalAppLabel(chat)
    const displayTitle = formatDisplayTitle(chat.title)
    const statusLabel = working ? 'Working' : quietLabel(chat.age_seconds)

    const warmChat = () => {
      void prefetchLiveChat(chat.source, chat.id)
      if (chat.source === 'antigravity') {
        const sid = (chat as LiveChat & { sessionId?: string }).sessionId ?? chat.id
        if (sid) void prefetchAntigravityArtifacts(sid)
      }
    }

    return (
      <button
        key={`ext-${chat.key}`}
        type="button"
        data-testid={`external-chat-${chat.key}`}
        onMouseEnter={warmChat}
        onPointerDown={warmChat}
        onClick={() => onSelectExternalChat?.(chat)}
        className={`w-full rounded-lg border-l-2 px-2.5 py-2 text-left transition-colors cursor-pointer ${
          isActive
            ? 'border-l-blue-600 bg-blue-500/10 dark:border-l-[#60A5FA] dark:bg-blue-500/15'
            : 'border-l-transparent bg-transparent hover:bg-slate-200/50 dark:hover:bg-white/[0.04]'
        }`}
      >
        <div className="flex items-start gap-2">
          {working && (
            <span
              className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-cyan-500 dark:bg-[#22D3EE] motion-safe:animate-pulse motion-reduce:animate-none"
              aria-hidden="true"
            />
          )}
          <div className="min-w-0 flex-1">
            <div className="flex items-start gap-1.5 min-w-0">
              <span className="min-w-0 break-words [overflow-wrap:anywhere] text-sm font-medium leading-snug text-slate-900 dark:text-white">
                {displayTitle}
              </span>
            </div>
            <div className="mt-0.5 flex flex-wrap items-center text-[11px] text-slate-500 dark:text-slate-400">
              <span className="font-medium text-slate-600 dark:text-slate-400">{appLabel}</span>
              {chat.project && (
                <>
                  <span className="mx-1 text-slate-300 dark:text-slate-600 select-none"> · </span>
                  <span className="truncate max-w-[120px]">{chat.project}</span>
                </>
              )}
              {statusLabel && (
                <>
                  <span className="mx-1 text-slate-300 dark:text-slate-600 select-none"> · </span>
                  <span
                    className={
                      working ? 'font-medium text-cyan-600 dark:text-[#22D3EE]' : ''
                    }
                  >
                    {statusLabel}
                  </span>
                </>
              )}
            </div>
          </div>
        </div>
      </button>
    )
  }

  function renderGroup(
    label: string,
    testId: string,
    entries: UnifiedChatEntry[],
    options?: { dotClass?: string; showCount?: boolean },
  ) {
    if (entries.length === 0) return null
    const headingText = options?.showCount ? `${label} · ${entries.length}` : label
    return (
      <section data-testid={testId} aria-label={label} className="space-y-0.5">
        <h3 className="flex items-center gap-1.5 px-2.5 pt-2 pb-0.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
          {options?.dotClass && (
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${options.dotClass}`}
              aria-hidden="true"
            />
          )}
          <span>{headingText}</span>
        </h3>
        {entries.map((entry) =>
          entry.kind === 'youros'
            ? renderYourosRow(entry.tab, false)
            : renderExternalRow(entry.chat),
        )}
      </section>
    )
  }

  const hasAnyVisibleMain =
    grouped.workingNow.length > 0 ||
    grouped.needsYou.length > 0 ||
    grouped.today.length > 0 ||
    grouped.yesterday.length > 0 ||
    grouped.earlier.length > 0
  const backgroundExpanded = showBackground || (Boolean(normalizedQuery) && filteredBackground.length > 0)

  return (
    <div
      data-testid="chat-list"
      className={`flex min-h-0 flex-1 flex-col bg-slate-50/90 dark:bg-[#101522] ${className}`}
    >
      {showHeader && (
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 px-3 py-2">
          <h2 className="mr-auto text-sm font-semibold text-slate-900 dark:text-white">Chats</h2>
          {headerExtra}
          {onCollapse && (
            <button
              type="button"
              onClick={onCollapse}
              data-testid="chat-list-close"
              aria-label="Hide chats"
              title="Hide chats"
              className="order-last inline-flex min-h-[44px] min-w-[44px] lg:min-h-[32px] lg:min-w-[28px] items-center justify-center rounded-lg text-slate-600 hover:bg-slate-200/70 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-white transition-colors cursor-pointer"
            >
              <Icon name="chevron_left" className="text-xl" />
            </button>
          )}
          <button
            type="button"
            onClick={onNewChat}
            data-testid="chat-list-new-button"
            aria-label="New chat"
            title="New chat"
            className="inline-flex min-h-[44px] min-w-[44px] lg:min-h-[32px] lg:min-w-[32px] items-center justify-center rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
          >
            <Icon name="add" className="text-base" />
          </button>
        </div>
      )}

      <div className="shrink-0 border-b border-slate-200 dark:border-slate-800 px-3 py-2">
        <div className="relative flex items-center">
          <Icon
            name="search"
            className="pointer-events-none absolute left-2.5 text-base text-slate-400"
          />
          <input
            type="text"
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
            placeholder="Search chats"
            data-testid="chat-list-search"
            aria-label="Search chats"
            className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 py-1.5 pl-8 pr-3 text-base lg:text-sm text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
          />
        </div>
        <div className="mt-2 grid grid-cols-2 gap-2">
          <select
            aria-label="Which app"
            data-testid="chat-filter-app"
            value={filters.app}
            onChange={(e) => changeFilters({ app: e.target.value as ChatApp })}
            className={filterClass(filters.app !== 'all')}
          >
            {apps.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
          </select>
          <select
            aria-label="When"
            data-testid="chat-filter-period"
            value={filters.period}
            onChange={(e) => changeFilters({ period: e.target.value as ChatPeriod })}
            className={filterClass(filters.period !== 'recent')}
          >
            {PERIODS.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
          </select>
          {filters.period === 'dates' && (['from', 'to'] as const).map((end) => (
            <label key={end} className="min-w-0 text-xs text-slate-600 dark:text-slate-400">
              {end === 'from' ? 'From' : 'To'}
              <input
                type="date"
                data-testid={`chat-filter-${end}`}
                value={filters[end]}
                min={end === 'to' ? filters.from || undefined : undefined}
                max={end === 'from' ? filters.to || undefined : undefined}
                onChange={(e) => changeFilters({ [end]: e.target.value })}
                className={`mt-0.5 ${filterClass(Boolean(filters[end]))}`}
              />
            </label>
          ))}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-2 space-y-2">
        {externalUnavailable.length > 0 && (
          <p className="px-2 text-xs text-amber-700 dark:text-amber-300">
            Could not read chats from {externalUnavailable.join(' and ')}. The others still show.
          </p>
        )}

        {loadingOlder && (
          <p role="status" className="px-2 text-xs text-slate-500 dark:text-slate-400">Finding older chats...</p>
        )}

        {hasAnyVisibleMain ? (
          <>
            {renderGroup('Working now', 'chat-group-working', grouped.workingNow, {
              dotClass: 'bg-cyan-500 dark:bg-[#22D3EE] motion-reduce:animate-none',
              showCount: true,
            })}
            {renderGroup('Needs you', 'chat-group-needs-you', grouped.needsYou, {
              dotClass: 'bg-amber-500 dark:bg-[#FBBF24]',
              showCount: true,
            })}
            {renderGroup('Today', 'chat-group-today', grouped.today)}
            {renderGroup('Yesterday', 'chat-group-yesterday', grouped.yesterday)}
            {renderGroup('Earlier', 'chat-group-earlier', grouped.earlier)}
          </>
        ) : (
          <div className="px-3 py-6 text-center text-xs text-slate-500 dark:text-slate-400">
            <p>No matching chats</p>
            {isFiltered && (
              <button
                type="button"
                onClick={() => changeFilters(NO_FILTERS)}
                className="mt-1 min-h-[44px] lg:min-h-0 px-2 font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
              >
                Clear filters
              </button>
            )}
          </div>
        )}

        {normalizedQuery.length >= 3 && !SEARCHABLE.has(filters.app) && (
          <p className="px-2.5 py-1 text-xs text-slate-500 dark:text-slate-400">
            For this app, search covers chat titles only.
          </p>
        )}

        {inRouter && wordHits.length > 0 && (
          <section data-testid="chat-words-found" aria-label="Said in a chat" className="space-y-0.5">
            <h3 className="px-2.5 pt-2 pb-0.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
              Said in a chat
            </h3>
            {wordHits.map((hit) => (
              <Link
                key={hit.session_id}
                to={`/transcripts?session=${encodeURIComponent(hit.session_id)}`}
                className="block rounded-lg px-2.5 py-2 hover:bg-slate-200/50 dark:hover:bg-white/[0.04] transition-colors"
              >
                <span className="block truncate text-sm text-slate-900 dark:text-white">{formatDisplayTitle(hit.title)}</span>
                <span className="mt-0.5 block text-xs text-slate-600 dark:text-slate-400 line-clamp-2">{hit.snippet}</span>
              </Link>
            ))}
          </section>
        )}

        {backgroundExternal.length > 0 && (
          <div className="pt-2 border-t border-slate-200 dark:border-slate-800">
            <button
              type="button"
              onClick={() => setShowBackground((prev) => !prev)}
              data-testid="toggle-background-chats"
              aria-expanded={backgroundExpanded}
              className="flex min-h-[44px] lg:min-h-[36px] w-full items-center justify-between rounded-lg px-3 py-2 text-xs font-medium text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
            >
              <span>Background chats ({filteredBackground.length})</span>
              <Icon
                name="expand_more"
                className={`text-base transition-transform ${
                  backgroundExpanded ? 'rotate-180' : ''
                }`}
              />
            </button>
            {backgroundExpanded && (
              <div className="mt-1 space-y-1">
                {filteredBackground.length > 0 ? (
                  filteredBackground.map((chat) => renderExternalRow(chat))
                ) : (
                  <p className="px-3 py-2 text-center text-xs text-slate-500 dark:text-slate-400">
                    No matching background chats
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {archivedTabs.length > 0 && (
          <div className="pt-2 border-t border-slate-200 dark:border-slate-800">
            <button
              type="button"
              onClick={() => setShowArchived((prev) => !prev)}
              data-testid="toggle-archived-sessions"
              aria-expanded={showArchived}
              className="flex min-h-[44px] lg:min-h-[36px] w-full items-center justify-between rounded-lg px-3 py-2 text-xs font-medium text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
            >
              <span>View archived chats ({archivedTabs.length})</span>
              <Icon
                name="expand_more"
                className={`text-base transition-transform ${showArchived ? 'rotate-180' : ''}`}
              />
            </button>

            {showArchived && (
              <div className="mt-1 space-y-1">
                {filteredArchivedTabs.length > 0 ? (
                  filteredArchivedTabs.map((session) => renderYourosRow(session, true))
                ) : (
                  <p className="px-3 py-3 text-center text-xs text-slate-500 dark:text-slate-400">
                    No matching archived chats
                  </p>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="shrink-0 border-t border-slate-200 dark:border-slate-800 p-2">
        <OlderChatsLink onSearchOlderChats={onSearchOlderChats} />
      </div>
    </div>
  )
}

export default ChatList
