import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useInRouterContext } from 'react-router-dom'
import Icon from './Icon'
import { formatRelative } from '../lib/time'
import { quietLabel, type LiveChat } from '../lib/liveChats'
import type { ChatSessionItem } from './ChatSessionsBar'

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
  /** Optional now timestamp for deterministic grouping in tests. */
  now?: Date
  className?: string
}

type UnifiedChatEntry =
  | {
      kind: 'youros'
      id: string
      sortMs: number
      isWorking: boolean
      isToday: boolean
      tab: ChatSessionItem
    }
  | {
      kind: 'external'
      id: string
      sortMs: number
      isWorking: boolean
      isToday: boolean
      chat: LiveChat
    }

function formatDisplayTitle(name: string | null | undefined): string {
  const trimmed = (name ?? '').trim()
  if (!trimmed || trimmed === 'New Chat') return 'New chat'
  return trimmed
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

function isSameCalendarDay(ms: number, now: Date): boolean {
  const d = new Date(ms)
  if (Number.isNaN(d.getTime())) return false
  return (
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  )
}

function parseTabSortMs(tab: ChatSessionItem, nowMs: number): { ms: number; isToday: boolean } {
  if (!tab.lastUpdatedAt) {
    return { ms: nowMs, isToday: true }
  }
  const parsed = Date.parse(tab.lastUpdatedAt)
  if (Number.isNaN(parsed)) {
    return { ms: nowMs, isToday: true }
  }
  return { ms: parsed, isToday: isSameCalendarDay(parsed, new Date(nowMs)) }
}

function parseExternalSortMs(chat: LiveChat, nowMs: number): { ms: number; isToday: boolean } {
  if (chat.last_active_at) {
    const parsed = Date.parse(chat.last_active_at)
    if (!Number.isNaN(parsed)) {
      return { ms: parsed, isToday: isSameCalendarDay(parsed, new Date(nowMs)) }
    }
  }
  const fallbackMs = nowMs - Math.max(0, chat.age_seconds) * 1000
  return { ms: fallbackMs, isToday: isSameCalendarDay(fallbackMs, new Date(nowMs)) }
}

function getStatusDotClass(status: ChatSessionItem['status']): string {
  if (status === 'working') {
    return 'bg-emerald-500 animate-pulse'
  }
  if (status === 'waiting' || status === 'needs_approval') {
    return 'bg-amber-500'
  }
  return 'bg-slate-400 dark:bg-slate-500'
}

function getTabStatusText(session: ChatSessionItem): string {
  if (session.status === 'working') return 'Working'
  if (session.status === 'waiting') {
    return session.waitingForName
      ? `Waiting for ${formatDisplayTitle(session.waitingForName)}`
      : 'Waiting'
  }
  if (session.status === 'needs_approval') return 'Needs approval'
  const parts: string[] = []
  if (session.messageCount > 0) {
    parts.push(session.messageCount === 1 ? '1 message' : `${session.messageCount} messages`)
  } else {
    parts.push('No messages')
  }
  const relative = formatRelative(session.lastUpdatedAt)
  if (relative) parts.push(relative)
  return parts.join(' · ')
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
 * Antigravity, Gemini CLI), grouped into Working now, Today, and Older.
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
  now,
  className = '',
}: ChatListProps) {
  const [searchQuery, setSearchQuery] = useState('')
  const [showBackground, setShowBackground] = useState(false)
  const [showArchived, setShowArchived] = useState(false)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState('')
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const renameInputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (renamingId && renameInputRef.current) {
      renameInputRef.current.focus()
      renameInputRef.current.select()
    }
  }, [renamingId])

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

  const matchesTabQuery = (tab: ChatSessionItem) => {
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
    if (!normalizedQuery) return true
    const appLabel = formatExternalAppLabel(chat).toLowerCase()
    return (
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
      const { ms, isToday } = parseTabSortMs(tab, nowMs)
      const isWorking =
        tab.status === 'working' || tab.status === 'waiting' || tab.status === 'needs_approval'
      items.push({
        kind: 'youros',
        id: `youros:${tab.id}`,
        sortMs: ms,
        isWorking,
        isToday,
        tab,
      })
    }

    for (const chat of foregroundExternal) {
      if (!matchesExternalQuery(chat)) continue
      const { ms, isToday } = parseExternalSortMs(chat, nowMs)
      items.push({
        kind: 'external',
        id: `ext:${chat.key}`,
        sortMs: ms,
        isWorking: chat.state === 'working',
        isToday,
        chat,
      })
    }

    items.sort((a, b) => b.sortMs - a.sortMs)
    return items
  }, [activeTabs, foregroundExternal, normalizedQuery, nowMs])

  const grouped = useMemo(() => {
    const workingNow: UnifiedChatEntry[] = []
    const today: UnifiedChatEntry[] = []
    const older: UnifiedChatEntry[] = []
    for (const entry of unifiedEntries) {
      if (entry.isWorking) {
        workingNow.push(entry)
      } else if (entry.isToday) {
        today.push(entry)
      } else {
        older.push(entry)
      }
    }
    return { workingNow, today, older }
  }, [unifiedEntries])

  const filteredBackground = useMemo(() => {
    return backgroundExternal
      .filter(matchesExternalQuery)
      .sort((a, b) => parseExternalSortMs(b, nowMs).ms - parseExternalSortMs(a, nowMs).ms)
  }, [backgroundExternal, normalizedQuery, nowMs])

  const filteredArchivedTabs = useMemo(() => {
    return archivedTabs.filter(matchesTabQuery)
  }, [archivedTabs, normalizedQuery])

  function handleStartRename(session: ChatSessionItem) {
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
    const isRenaming = renamingId === session.id
    const isConfirmingDelete = confirmDeleteId === session.id

    return (
      <div
        key={`youros-${session.id}`}
        data-testid={`tab-${session.id}`}
        onClick={() => {
          if (!isArchivedRow && !isRenaming) {
            onSelectTab(session.id)
          }
        }}
        className={`rounded-xl border px-3 py-2.5 transition-colors ${
          isActive
            ? 'border-blue-500/50 bg-blue-50/90 shadow-xs dark:border-blue-500/40 dark:bg-blue-950/35'
            : 'border-slate-200/80 bg-white shadow-[0_1px_2px_rgba(15,23,42,0.03)] hover:border-slate-300 hover:bg-slate-50 dark:border-slate-800/80 dark:bg-slate-900/40 dark:hover:border-slate-700 dark:hover:bg-slate-800/70'
        } ${isArchivedRow ? 'opacity-85' : 'cursor-pointer'}`}
      >
        <div className="flex items-start justify-between gap-2">
          <div className="flex min-w-0 flex-1 items-start gap-2.5">
            <span
              className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${getStatusDotClass(session.status)}`}
              aria-hidden="true"
            />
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
                <button
                  type="button"
                  onClick={(event) => {
                    event.stopPropagation()
                    if (!isArchivedRow) {
                      onSelectTab(session.id)
                    }
                  }}
                  className="flex w-full items-start gap-1.5 text-left"
                >
                  <span className="min-w-0 break-words [overflow-wrap:anywhere] text-sm font-medium leading-snug text-slate-900 dark:text-white">
                    {displayTitle}
                  </span>
                  {isActive && !isArchivedRow && (
                    <Icon
                      name="check"
                      className="mt-0.5 shrink-0 text-base text-blue-600 dark:text-blue-400"
                    />
                  )}
                </button>
              )}

              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
                <span className="rounded-md border border-blue-200/90 bg-blue-100/90 px-1.5 py-0.5 text-[11px] font-medium text-blue-800 dark:border-blue-500/30 dark:bg-blue-500/15 dark:text-blue-300">
                  yourOS
                </span>
                {providerLabel && (
                  <span className="rounded-md bg-slate-200/80 dark:bg-slate-800 px-1.5 py-0.5 text-[11px] font-medium text-slate-700 dark:text-slate-300">
                    {providerLabel}
                  </span>
                )}
                <span
                  className={
                    session.status === 'working'
                      ? 'font-medium text-emerald-600 dark:text-emerald-400'
                      : session.status === 'waiting' || session.status === 'needs_approval'
                        ? 'font-medium text-amber-600 dark:text-amber-400'
                        : ''
                  }
                >
                  {statusText}
                </span>
              </div>
            </div>
          </div>

          {!isRenaming && (
            <div
              className="flex shrink-0 items-center gap-1"
              onClick={(event) => event.stopPropagation()}
            >
              {isConfirmingDelete ? (
                <div className="flex items-center gap-1 rounded-lg border border-red-500/30 bg-red-500/10 px-2 py-1">
                  <span className="text-xs font-medium text-red-700 dark:text-red-300">
                    Delete?
                  </span>
                  <button
                    type="button"
                    onClick={() => handleConfirmDelete(session.id)}
                    data-testid={`confirm-delete-session-${session.id}`}
                    className="rounded bg-red-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-red-500 transition-colors"
                  >
                    Confirm
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmDeleteId(null)}
                    data-testid={`cancel-delete-session-${session.id}`}
                    className="rounded px-1.5 py-0.5 text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors"
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <>
                  {!isArchivedRow && session.status === 'working' && onStopTab && (
                    <button
                      type="button"
                      onClick={() => onStopTab(session.id)}
                      data-testid={`stop-session-${session.id}`}
                      aria-label={`Stop ${displayTitle}`}
                      title="Stop response"
                      className="inline-flex items-center gap-1 rounded-lg bg-red-500/10 px-2 py-1 text-xs font-medium text-red-600 dark:text-red-400 hover:bg-red-500/20 transition-colors"
                    >
                      <Icon name="stop" className="text-sm" />
                      <span>Stop</span>
                    </button>
                  )}

                  {!isArchivedRow && (
                    <button
                      type="button"
                      onClick={() => handleStartRename(session)}
                      data-testid={`rename-session-${session.id}`}
                      aria-label={`Rename ${displayTitle}`}
                      title="Rename chat"
                      className="rounded-lg p-1.5 text-slate-500 dark:text-slate-400 hover:bg-slate-200/80 dark:hover:bg-slate-700 hover:text-slate-900 dark:hover:text-white transition-colors"
                    >
                      <Icon name="edit" className="text-base" />
                    </button>
                  )}

                  {isArchivedRow ? (
                    <button
                      type="button"
                      onClick={() => onArchiveTab(session.id, false)}
                      data-testid={`restore-session-${session.id}`}
                      aria-label={`Restore ${displayTitle}`}
                      title="Restore chat"
                      className="inline-flex items-center gap-1 rounded-lg bg-slate-200/80 dark:bg-slate-800 px-2 py-1 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-300/80 dark:hover:bg-slate-700 transition-colors"
                    >
                      <Icon name="unarchive" className="text-sm" />
                      <span>Restore</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => onArchiveTab(session.id, true)}
                      data-testid={`archive-session-${session.id}`}
                      aria-label={`Archive ${displayTitle}`}
                      title="Archive chat"
                      className="rounded-lg p-1.5 text-slate-500 dark:text-slate-400 hover:bg-slate-200/80 dark:hover:bg-slate-700 hover:text-slate-900 dark:hover:text-white transition-colors"
                    >
                      <Icon name="archive" className="text-base" />
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() => handleDeleteClick(session)}
                    data-testid={`close-tab-${session.id}`}
                    aria-label={`Delete ${displayTitle}`}
                    title="Delete chat"
                    className="rounded-lg p-1.5 text-slate-500 dark:text-slate-400 hover:bg-red-500/10 hover:text-red-600 dark:hover:text-red-400 transition-colors"
                  >
                    <Icon name="delete" className="text-base" />
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </div>
    )
  }

function externalAppBadgeClass(chat: LiveChat): string {
  if (chat.provider === 'claude') {
    return 'border border-purple-200/90 bg-purple-100/90 text-purple-800 dark:border-purple-500/30 dark:bg-purple-500/15 dark:text-purple-300'
  }
  if (chat.provider === 'codex') {
    return 'border border-amber-200/90 bg-amber-100/90 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300'
  }
  if (chat.provider === 'gemini') {
    return 'border border-sky-200/90 bg-sky-100/90 text-sky-800 dark:border-sky-500/30 dark:bg-sky-500/15 dark:text-sky-300'
  }
  return 'border border-slate-200 bg-slate-100 text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300'
}

function renderExternalRow(chat: LiveChat) {
    const isActive = activeExternalChatKey === chat.key
    const working = chat.state === 'working'
    const appLabel = formatExternalAppLabel(chat)
    const statusLabel = working ? 'Working' : quietLabel(chat.age_seconds)

    return (
      <button
        key={`ext-${chat.key}`}
        type="button"
        data-testid={`external-chat-${chat.key}`}
        onClick={() => onSelectExternalChat?.(chat)}
        className={`w-full rounded-xl border px-3 py-2.5 text-left transition-colors cursor-pointer ${
          isActive
            ? 'border-blue-500/50 bg-blue-50/90 shadow-xs dark:border-blue-500/40 dark:bg-blue-950/35'
            : 'border-slate-200/80 bg-white shadow-[0_1px_2px_rgba(15,23,42,0.03)] hover:border-slate-300 hover:bg-slate-50 dark:border-slate-800/80 dark:bg-slate-900/40 dark:hover:border-slate-700 dark:hover:bg-slate-800/70'
        }`}
      >
        <div className="flex items-start gap-2.5">
          <span
            className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${
              working ? 'bg-emerald-500 motion-safe:animate-pulse' : 'bg-slate-400 dark:bg-slate-500'
            }`}
            aria-hidden="true"
          />
          <div className="min-w-0 flex-1">
            <div className="flex items-start gap-1.5 min-w-0">
              <span className="min-w-0 break-words [overflow-wrap:anywhere] text-sm font-medium leading-snug text-slate-900 dark:text-white">
                {chat.title}
              </span>
              {isActive && (
                <Icon
                  name="check"
                  className="mt-0.5 shrink-0 text-base text-blue-600 dark:text-blue-400"
                />
              )}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
              <span className={`rounded-md px-1.5 py-0.5 text-[11px] font-medium ${externalAppBadgeClass(chat)}`}>
                {appLabel}
              </span>
              {chat.project && <span className="truncate max-w-[120px]">{chat.project}</span>}
              <span
                className={
                  working ? 'font-medium text-emerald-600 dark:text-emerald-400' : ''
                }
              >
                {statusLabel}
              </span>
            </div>
          </div>
        </div>
      </button>
    )
  }

  function renderGroup(label: string, testId: string, entries: UnifiedChatEntry[]) {
    if (entries.length === 0) return null
    return (
      <section data-testid={testId} aria-label={label} className="space-y-1">
        <h3 className="px-2 pt-2 pb-0.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
          {label}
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
    grouped.workingNow.length > 0 || grouped.today.length > 0 || grouped.older.length > 0
  const backgroundExpanded = showBackground || (Boolean(normalizedQuery) && filteredBackground.length > 0)

  return (
    <div data-testid="chat-list" className={`flex min-h-0 flex-1 flex-col ${className}`}>
      {showHeader && (
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 px-3 py-2">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white">Chats</h2>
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
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-2 space-y-2">
        {externalUnavailable.length > 0 && (
          <p className="px-2 text-xs text-amber-700 dark:text-amber-300">
            Could not read chats from {externalUnavailable.join(' and ')}. The others still show.
          </p>
        )}

        {hasAnyVisibleMain ? (
          <>
            {renderGroup('Working now', 'chat-group-working', grouped.workingNow)}
            {renderGroup('Today', 'chat-group-today', grouped.today)}
            {renderGroup('Older', 'chat-group-older', grouped.older)}
          </>
        ) : (
          <p className="px-3 py-6 text-center text-xs text-slate-500 dark:text-slate-400">
            No matching chats
          </p>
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
