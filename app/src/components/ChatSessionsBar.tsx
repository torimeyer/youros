import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import Icon from './Icon'
import { ChatList } from './ChatList'
import type { LiveChat } from '../lib/liveChats'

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
  externalChats?: LiveChat[]
  selectedExternalChatId?: string | null
  externalUnavailable?: string[]
  onSelectSession: (id: string) => void
  onSelectExternalChat?: (chat: LiveChat) => void
  onNewSession: () => void
  onRenameSession: (id: string, newName: string) => void
  onStopSession?: (id: string) => void
  onArchiveSession: (id: string, archived: boolean) => void
  onDeleteSession: (id: string) => void
  onDeleteActiveSession?: () => void
  canDeleteActiveSession?: boolean
  onSearchOlderChats?: () => void
  open?: boolean
  onOpenChange?: (open: boolean) => void
  hideBar?: boolean
  headerExtra?: ReactNode
  className?: string
}

function formatTriggerTitle(name: string | null | undefined): string {
  const trimmed = (name ?? '').trim()
  if (!trimmed || trimmed === 'New Chat' || trimmed === 'New chat') return 'Chats'
  return trimmed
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

function isBackgroundExternalChat(chat: LiveChat): boolean {
  const raw = chat as LiveChat & { kind?: string; isBackground?: boolean }
  return Boolean(raw.background || raw.isBackground || raw.kind === 'background')
}

export function ChatSessionsBar({
  sessions,
  activeSessionId,
  externalChats = [],
  selectedExternalChatId = null,
  externalUnavailable = [],
  onSelectSession,
  onSelectExternalChat,
  onNewSession,
  onRenameSession,
  onStopSession,
  onArchiveSession,
  onDeleteSession,
  onDeleteActiveSession,
  canDeleteActiveSession = false,
  onSearchOlderChats,
  open: controlledOpen,
  onOpenChange,
  hideBar = false,
  headerExtra,
  className = '',
}: ChatSessionsBarProps) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false)
  const open = controlledOpen !== undefined ? controlledOpen : uncontrolledOpen
  const setOpen = (next: boolean | ((prev: boolean) => boolean)) => {
    const resolved = typeof next === 'function' ? next(open) : next
    if (controlledOpen === undefined) {
      setUncontrolledOpen(resolved)
    }
    onOpenChange?.(resolved)
  }
  const containerRef = useRef<HTMLDivElement | null>(null)

  const activeSessions = useMemo(
    () => sessions.filter(session => !session.archived),
    [sessions],
  )

  const foregroundExternalCount = useMemo(
    () => externalChats.filter(chat => !isBackgroundExternalChat(chat)).length,
    [externalChats],
  )

  const totalChatCount = activeSessions.length + foregroundExternalCount

  const activeExternalChat = useMemo(() => {
    if (!selectedExternalChatId) return null
    return (
      externalChats.find(
        chat => chat.key === selectedExternalChatId || chat.id === selectedExternalChatId,
      ) ?? null
    )
  }, [externalChats, selectedExternalChatId])

  const activeSession = useMemo(() => {
    return (
      sessions.find(session => session.id === activeSessionId) ??
      activeSessions[0] ??
      sessions[0] ??
      null
    )
  }, [sessions, activeSessions, activeSessionId])

  function closeSheet() {
    setOpen(false)
  }

  useEffect(() => {
    if (!open) return

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        if (event.defaultPrevented) return
        closeSheet()
      }
    }

    function handlePointerDown(event: MouseEvent) {
      const targetEl = event.target as Element | null
      if (targetEl?.closest?.('[data-testid="chat-header-switcher"]')) {
        return
      }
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
  }, [open])

  function handleSelectTab(id: string) {
    onSelectSession(id)
    closeSheet()
  }

  function handleSelectExternal(chat: LiveChat) {
    onSelectExternalChat?.(chat)
    closeSheet()
  }

  const activeTitle = activeExternalChat
    ? activeExternalChat.title
    : formatTriggerTitle(activeSession?.name)
  const activeStatus: ChatSessionItem['status'] = activeExternalChat
    ? activeExternalChat.state === 'working'
      ? 'working'
      : 'idle'
    : activeSession?.status ?? 'idle'

  return (
    <div ref={containerRef} className={`relative ${className}`}>
      {!hideBar && (
        <div
          data-testid="tab-bar"
          className="flex items-center justify-between gap-1.5 border-b border-slate-200 dark:border-slate-800 bg-white/80 dark:bg-slate-950/60 px-2.5 py-1.5"
        >
          <button
            type="button"
            onClick={() => setOpen(prev => !prev)}
            data-testid="session-switcher-trigger"
            aria-expanded={open}
            aria-haspopup="dialog"
            aria-label="Switch chat"
            className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-2 py-1 text-left hover:bg-slate-100 dark:hover:bg-slate-800/80 transition-colors"
          >
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${getStatusDotClass(activeStatus)}`}
              aria-hidden="true"
            />
            <span className="min-w-0 flex-1 truncate text-xs sm:text-sm font-medium text-slate-900 dark:text-slate-100">
              {activeTitle}
            </span>
            {totalChatCount > 1 && (
              <span
                data-testid="session-count-badge"
                className="shrink-0 rounded-full bg-slate-200/80 dark:bg-slate-800 px-1.5 py-0.5 text-[11px] font-medium text-slate-600 dark:text-slate-300"
              >
                {totalChatCount}
              </span>
            )}
            <Icon
              name="expand_more"
              className={`shrink-0 text-base text-slate-500 dark:text-slate-400 transition-transform ${
                open ? 'rotate-180' : ''
              }`}
            />
          </button>

          <div className="flex shrink-0 items-center gap-1">
            {!activeExternalChat && canDeleteActiveSession && onDeleteActiveSession && (
              <button
                type="button"
                onClick={onDeleteActiveSession}
                data-testid="delete-active-chat-button"
                aria-label="Delete this chat"
                title="Delete this chat"
                className="inline-flex h-7 w-7 pointer-coarse:h-11 pointer-coarse:w-11 shrink-0 items-center justify-center rounded-lg text-slate-500 dark:text-slate-300 hover:bg-red-50 dark:hover:bg-red-950/40 hover:text-red-600 dark:hover:text-red-400 transition-colors cursor-pointer"
              >
                <Icon name="delete" className="text-sm" />
              </button>
            )}
            <button
              type="button"
              onClick={onNewSession}
              data-testid="new-tab-button"
              aria-label="New chat"
              title="New chat"
              className="inline-flex h-7 w-7 pointer-coarse:h-11 pointer-coarse:w-11 shrink-0 items-center justify-center rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
            >
              <Icon name="add" className="text-sm" />
            </button>
          </div>
        </div>
      )}

      {open && (
        <>
          <div
            className="fixed inset-0 z-40 bg-black/40 lg:hidden"
            onClick={closeSheet}
            aria-hidden="true"
          />

          <div
            role="dialog"
            aria-label="Chats"
            data-testid="chat-sessions-sheet"
            className="fixed inset-x-0 bottom-0 z-50 flex max-h-[80vh] flex-col rounded-t-2xl border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 shadow-2xl pb-[env(safe-area-inset-bottom,0px)] lg:absolute lg:inset-x-2 lg:top-full lg:bottom-auto lg:mt-1 lg:max-h-[440px] lg:rounded-xl lg:pb-0"
          >
            <div className="flex justify-center pt-2 lg:hidden" aria-hidden="true">
              <div className="h-1 w-10 rounded-full bg-slate-300 dark:bg-slate-700" />
            </div>

            <div className="flex items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 px-3.5 py-2.5">
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                Chats
              </h2>
              <div className="flex items-center gap-1">
                {headerExtra}
                <button
                  type="button"
                  onClick={() => {
                    onNewSession()
                    closeSheet()
                  }}
                  aria-label="New chat"
                  title="New chat"
                  className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950/40 transition-colors"
                >
                  <Icon name="add" className="text-base" />
                  <span>New</span>
                </button>
                <button
                  type="button"
                  onClick={closeSheet}
                  aria-label="Close chats"
                  title="Close"
                  className="rounded-lg p-1 text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white transition-colors"
                >
                  <Icon name="close" className="text-base" />
                </button>
              </div>
            </div>

            <ChatList
              tabs={sessions}
              activeTabId={activeSessionId}
              externalChats={externalChats}
              activeExternalChatKey={activeExternalChat?.key ?? null}
              externalUnavailable={externalUnavailable}
              onSelectTab={handleSelectTab}
              onSelectExternalChat={onSelectExternalChat ? handleSelectExternal : undefined}
              onNewChat={() => {
                onNewSession()
                closeSheet()
              }}
              onRenameTab={onRenameSession}
              onStopTab={onStopSession}
              onArchiveTab={onArchiveSession}
              onDeleteTab={onDeleteSession}
              onSearchOlderChats={
                onSearchOlderChats
                  ? () => {
                      onSearchOlderChats()
                      closeSheet()
                    }
                  : undefined
              }
              showHeader={false}
            />
          </div>
        </>
      )}
    </div>
  )
}
