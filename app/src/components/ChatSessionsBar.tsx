import { useEffect, useMemo, useRef, useState } from 'react'
import Icon from './Icon'
import { formatRelative } from '../lib/time'

export interface ChatSessionItem {
  id: string
  name: string
  archived?: boolean
  messageCount: number
  lastUpdatedAt?: string
  provider?: string | null
  status: 'working' | 'waiting' | 'needs_approval' | 'idle'
  waitingForName?: string | null
}

export interface ChatSessionsBarProps {
  sessions: ChatSessionItem[]
  activeSessionId: string
  onSelectSession: (id: string) => void
  onNewSession: () => void
  onRenameSession: (id: string, newName: string) => void
  onStopSession?: (id: string) => void
  onArchiveSession: (id: string, archived: boolean) => void
  onDeleteSession: (id: string) => void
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

function getStatusDotClass(status: ChatSessionItem['status']): string {
  if (status === 'working') {
    return 'bg-emerald-500 animate-pulse'
  }
  if (status === 'waiting' || status === 'needs_approval') {
    return 'bg-amber-500'
  }
  return 'bg-slate-400 dark:bg-slate-500'
}

function getStatusText(session: ChatSessionItem): string {
  if (session.status === 'working') {
    return 'Working'
  }
  if (session.status === 'waiting') {
    return session.waitingForName
      ? `Waiting for ${formatDisplayTitle(session.waitingForName)}`
      : 'Waiting'
  }
  if (session.status === 'needs_approval') {
    return 'Needs approval'
  }
  const parts: string[] = []
  if (session.messageCount > 0) {
    parts.push(
      session.messageCount === 1
        ? '1 message'
        : `${session.messageCount} messages`,
    )
  } else {
    parts.push('No messages')
  }
  const relative = formatRelative(session.lastUpdatedAt)
  if (relative) {
    parts.push(relative)
  }
  return parts.join(' · ')
}

export function ChatSessionsBar({
  sessions,
  activeSessionId,
  onSelectSession,
  onNewSession,
  onRenameSession,
  onStopSession,
  onArchiveSession,
  onDeleteSession,
}: ChatSessionsBarProps) {
  const [open, setOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [showArchived, setShowArchived] = useState(false)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState('')
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)

  const containerRef = useRef<HTMLDivElement | null>(null)
  const renameInputRef = useRef<HTMLInputElement | null>(null)

  const activeSessions = useMemo(
    () => sessions.filter(session => !session.archived),
    [sessions],
  )

  const archivedSessions = useMemo(
    () => sessions.filter(session => Boolean(session.archived)),
    [sessions],
  )

  const activeSession = useMemo(() => {
    return (
      sessions.find(session => session.id === activeSessionId) ??
      activeSessions[0] ??
      sessions[0] ??
      null
    )
  }, [sessions, activeSessions, activeSessionId])

  const normalizedQuery = searchQuery.trim().toLowerCase()

  const filteredActiveSessions = useMemo(() => {
    if (!normalizedQuery) return activeSessions
    return activeSessions.filter(session => {
      const display = formatDisplayTitle(session.name).toLowerCase()
      return (
        display.includes(normalizedQuery) ||
        session.name.toLowerCase().includes(normalizedQuery)
      )
    })
  }, [activeSessions, normalizedQuery])

  const filteredArchivedSessions = useMemo(() => {
    if (!normalizedQuery) return archivedSessions
    return archivedSessions.filter(session => {
      const display = formatDisplayTitle(session.name).toLowerCase()
      return (
        display.includes(normalizedQuery) ||
        session.name.toLowerCase().includes(normalizedQuery)
      )
    })
  }, [archivedSessions, normalizedQuery])

  function closeSheet() {
    setOpen(false)
    setSearchQuery('')
    setRenamingId(null)
    setRenameDraft('')
    setConfirmDeleteId(null)
  }

  useEffect(() => {
    if (!open) return

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        if (renamingId !== null) {
          setRenamingId(null)
          setRenameDraft('')
          return
        }
        closeSheet()
      }
    }

    function handlePointerDown(event: MouseEvent) {
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target as Node)
      ) {
        closeSheet()
      }
    }

    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('mousedown', handlePointerDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('mousedown', handlePointerDown)
    }
  }, [open, renamingId])

  useEffect(() => {
    if (renamingId && renameInputRef.current) {
      renameInputRef.current.focus()
      renameInputRef.current.select()
    }
  }, [renamingId])

  function handleSelect(id: string) {
    if (renamingId === id) return
    onSelectSession(id)
    closeSheet()
  }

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
      onRenameSession(session.id, trimmed)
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
    onDeleteSession(session.id)
  }

  function handleConfirmDelete(id: string) {
    setConfirmDeleteId(null)
    onDeleteSession(id)
  }

  const activeTitle = formatDisplayTitle(activeSession?.name)
  const activeStatus = activeSession?.status ?? 'idle'

  function renderSessionRow(session: ChatSessionItem, isArchivedRow: boolean) {
    const isActive = session.id === activeSessionId
    const displayTitle = formatDisplayTitle(session.name)
    const providerLabel = formatProviderLabel(session.provider)
    const statusText = getStatusText(session)
    const isRenaming = renamingId === session.id
    const isConfirmingDelete = confirmDeleteId === session.id

    return (
      <div
        key={session.id}
        data-testid={`tab-${session.id}`}
        onClick={() => {
          if (!isArchivedRow && !isRenaming) {
            handleSelect(session.id)
          }
        }}
        className={`rounded-xl border px-3 py-2.5 transition-colors ${
          isActive
            ? 'border-blue-500/40 bg-blue-50/70 dark:bg-blue-950/30'
            : 'border-transparent hover:bg-slate-100/80 dark:hover:bg-slate-800/70'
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
                  onClick={event => event.stopPropagation()}
                >
                  <input
                    ref={renameInputRef}
                    type="text"
                    value={renameDraft}
                    onChange={event => setRenameDraft(event.target.value)}
                    onKeyDown={event => {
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
                    className="w-full min-w-0 rounded-lg border border-blue-500 bg-white dark:bg-slate-950 px-2 py-1 text-sm text-slate-900 dark:text-white focus:outline-none focus:ring-2 focus:ring-blue-500/40"
                  />
                  <button
                    type="button"
                    onClick={event => {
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
                    onClick={event => {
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
                  onClick={event => {
                    event.stopPropagation()
                    if (!isArchivedRow) {
                      handleSelect(session.id)
                    }
                  }}
                  className="flex w-full items-start gap-1.5 text-left"
                >
                  <span className="break-words text-sm font-medium leading-snug text-slate-900 dark:text-white">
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
                {providerLabel && (
                  <span className="rounded-md bg-slate-200/80 dark:bg-slate-800 px-1.5 py-0.5 text-[11px] font-medium text-slate-700 dark:text-slate-300">
                    {providerLabel}
                  </span>
                )}
                <span
                  className={
                    session.status === 'working'
                      ? 'font-medium text-emerald-600 dark:text-emerald-400'
                      : session.status === 'waiting' ||
                          session.status === 'needs_approval'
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
              onClick={event => event.stopPropagation()}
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
                  {!isArchivedRow &&
                    session.status === 'working' &&
                    onStopSession && (
                      <button
                        type="button"
                        onClick={() => onStopSession(session.id)}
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
                      title="Rename conversation"
                      className="rounded-lg p-1.5 text-slate-500 dark:text-slate-400 hover:bg-slate-200/80 dark:hover:bg-slate-700 hover:text-slate-900 dark:hover:text-white transition-colors"
                    >
                      <Icon name="edit" className="text-base" />
                    </button>
                  )}

                  {isArchivedRow ? (
                    <button
                      type="button"
                      onClick={() => onArchiveSession(session.id, false)}
                      data-testid={`restore-session-${session.id}`}
                      aria-label={`Restore ${displayTitle}`}
                      title="Restore conversation"
                      className="inline-flex items-center gap-1 rounded-lg bg-slate-200/80 dark:bg-slate-800 px-2 py-1 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-300/80 dark:hover:bg-slate-700 transition-colors"
                    >
                      <Icon name="unarchive" className="text-sm" />
                      <span>Restore</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => onArchiveSession(session.id, true)}
                      data-testid={`archive-session-${session.id}`}
                      aria-label={`Archive ${displayTitle}`}
                      title="Archive conversation"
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
                    title="Delete conversation"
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

  return (
    <div ref={containerRef} className="relative">
      <div
        data-testid="tab-bar"
        className="flex items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 bg-white/80 dark:bg-slate-950/60 px-2.5 py-1.5"
      >
        <button
          type="button"
          onClick={() => setOpen(prev => !prev)}
          data-testid="session-switcher-trigger"
          aria-expanded={open}
          aria-haspopup="dialog"
          aria-label="Switch chat session"
          className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-2 py-1 text-left hover:bg-slate-100 dark:hover:bg-slate-800/80 transition-colors"
        >
          <span
            className={`h-2 w-2 shrink-0 rounded-full ${getStatusDotClass(activeStatus)}`}
            aria-hidden="true"
          />
          <span className="min-w-0 flex-1 truncate text-xs sm:text-sm font-medium text-slate-900 dark:text-slate-100">
            {activeTitle}
          </span>
          {activeSessions.length > 1 && (
            <span
              data-testid="session-count-badge"
              className="shrink-0 rounded-full bg-slate-200/80 dark:bg-slate-800 px-1.5 py-0.5 text-[11px] font-medium text-slate-600 dark:text-slate-300"
            >
              {activeSessions.length}
            </span>
          )}
          <Icon
            name="expand_more"
            className={`shrink-0 text-base text-slate-500 dark:text-slate-400 transition-transform ${
              open ? 'rotate-180' : ''
            }`}
          />
        </button>

        <button
          type="button"
          onClick={onNewSession}
          data-testid="new-tab-button"
          aria-label="New conversation"
          title="New conversation"
          className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-2 py-1 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
        >
          <Icon name="add" className="text-sm" />
          <span className="hidden sm:inline">New chat</span>
        </button>
      </div>

      {open && (
        <>
          <div
            className="fixed inset-0 z-40 bg-black/40 lg:hidden"
            onClick={closeSheet}
            aria-hidden="true"
          />

          <div
            role="dialog"
            aria-label="Chat sessions"
            data-testid="chat-sessions-sheet"
            className="fixed inset-x-0 bottom-0 z-50 flex max-h-[80vh] flex-col rounded-t-2xl border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 shadow-2xl pb-[env(safe-area-inset-bottom,0px)] lg:absolute lg:inset-x-2 lg:top-full lg:bottom-auto lg:mt-1 lg:max-h-[440px] lg:rounded-xl lg:pb-0"
          >
            <div className="flex justify-center pt-2 lg:hidden" aria-hidden="true">
              <div className="h-1 w-10 rounded-full bg-slate-300 dark:bg-slate-700" />
            </div>

            <div className="flex items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 px-3.5 py-2.5">
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                Chat sessions
              </h2>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => {
                    onNewSession()
                    closeSheet()
                  }}
                  aria-label="New chat session"
                  title="New chat session"
                  className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950/40 transition-colors"
                >
                  <Icon name="add" className="text-base" />
                  <span>New</span>
                </button>
                <button
                  type="button"
                  onClick={closeSheet}
                  aria-label="Close chat sessions"
                  title="Close"
                  className="rounded-lg p-1 text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white transition-colors"
                >
                  <Icon name="close" className="text-base" />
                </button>
              </div>
            </div>

            <div className="border-b border-slate-200 dark:border-slate-800 px-3 py-2">
              <div className="relative flex items-center">
                <Icon
                  name="search"
                  className="pointer-events-none absolute left-2.5 text-base text-slate-400"
                />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={event => setSearchQuery(event.target.value)}
                  placeholder="Search conversations"
                  data-testid="chat-sessions-search"
                  aria-label="Search conversations"
                  className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 py-1.5 pl-8 pr-3 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
                />
              </div>
            </div>

            <div className="flex-1 overflow-y-auto p-2 space-y-1">
              {filteredActiveSessions.length > 0 ? (
                filteredActiveSessions.map(session =>
                  renderSessionRow(session, false),
                )
              ) : (
                <p className="px-3 py-6 text-center text-xs text-slate-500 dark:text-slate-400">
                  No matching conversations
                </p>
              )}

              {archivedSessions.length > 0 && (
                <div className="pt-2 mt-2 border-t border-slate-200 dark:border-slate-800">
                  <button
                    type="button"
                    onClick={() => setShowArchived(prev => !prev)}
                    data-testid="toggle-archived-sessions"
                    aria-expanded={showArchived}
                    className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-xs font-medium text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors"
                  >
                    <span>
                      View archived conversations ({archivedSessions.length})
                    </span>
                    <Icon
                      name="expand_more"
                      className={`text-base transition-transform ${
                        showArchived ? 'rotate-180' : ''
                      }`}
                    />
                  </button>

                  {showArchived && (
                    <div className="mt-1 space-y-1">
                      {filteredArchivedSessions.length > 0 ? (
                        filteredArchivedSessions.map(session =>
                          renderSessionRow(session, true),
                        )
                      ) : (
                        <p className="px-3 py-3 text-center text-xs text-slate-500 dark:text-slate-400">
                          No matching archived conversations
                        </p>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  )
}

export default ChatSessionsBar
