import { useEffect, useRef, useState, type ReactNode } from 'react'
import Icon from './Icon'

export interface MobileChatMenuActions {
  onRename?: (nextName: string) => void
  onBranch?: () => void
  branchLabel?: string
  onArchive?: () => void
  onDelete?: () => void
  onClearHistory?: () => void
}

export interface MobileChatTopBarProps {
  title: string
  subtitle?: ReactNode
  filesCount: number
  drawerOpen: boolean
  onOpenChats: () => void
  onOpenFiles: () => void
  actions: MobileChatMenuActions
}

/**
 * Single phone top bar for Chat: chats caret on the left, the chat title and
 * project in the middle, and a files count plus "..." menu on the right.
 */
export function MobileChatTopBar({
  title,
  subtitle,
  filesCount,
  drawerOpen,
  onOpenChats,
  onOpenFiles,
  actions,
}: MobileChatTopBarProps) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [draftName, setDraftName] = useState(title)
  const menuRef = useRef<HTMLDivElement | null>(null)
  const renameRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (!renaming) setDraftName(title)
  }, [title, renaming])

  useEffect(() => {
    if (renaming) renameRef.current?.focus()
  }, [renaming])

  useEffect(() => {
    if (!menuOpen) return
    const onPointerDown = (event: MouseEvent | TouchEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) setMenuOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false)
    }
    window.addEventListener('mousedown', onPointerDown)
    window.addEventListener('touchstart', onPointerDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('mousedown', onPointerDown)
      window.removeEventListener('touchstart', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [menuOpen])

  const saveRename = () => {
    const trimmed = draftName.trim()
    if (trimmed && trimmed !== title) actions.onRename?.(trimmed)
    setRenaming(false)
  }

  const menuItems: Array<{ key: string; label: string; icon: string; danger?: boolean; run: () => void }> = []
  if (actions.onRename) menuItems.push({ key: 'rename', label: 'Rename', icon: 'edit', run: () => setRenaming(true) })
  if (actions.onBranch) menuItems.push({ key: 'branch', label: actions.branchLabel ?? 'Branch', icon: 'call_split', run: actions.onBranch })
  if (actions.onArchive) menuItems.push({ key: 'archive', label: 'Archive', icon: 'archive', run: actions.onArchive })
  if (actions.onDelete) menuItems.push({ key: 'delete', label: 'Delete this chat', icon: 'delete', danger: true, run: actions.onDelete })
  if (actions.onClearHistory) menuItems.push({ key: 'clear-history', label: 'Clear history', icon: 'delete_sweep', danger: true, run: actions.onClearHistory })

  return (
    <div data-testid="mobile-chat-top-bar" className="flex min-h-[56px] items-center gap-1 px-1.5 py-1">
      <button
        type="button"
        onClick={onOpenChats}
        aria-label="Open chats"
        aria-expanded={drawerOpen}
        data-testid="mobile-chat-open-drawer"
        className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
      >
        <Icon name="chevron_left" className="text-2xl" />
      </button>

      <div className="min-w-0 flex-1 text-center">
        {renaming ? (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              saveRename()
            }}
            className="flex items-center gap-1"
          >
            <input
              ref={renameRef}
              value={draftName}
              onChange={(event) => setDraftName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape') setRenaming(false)
              }}
              aria-label="Chat name"
              data-testid="mobile-chat-rename-input"
              className="min-h-[44px] min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-2 text-base text-slate-900 focus:border-blue-500 focus:outline-none dark:border-slate-600 dark:bg-slate-900 dark:text-white"
            />
            <button
              type="submit"
              data-testid="mobile-chat-rename-save"
              className="min-h-[44px] rounded-lg bg-blue-600 px-3 text-sm font-semibold text-white hover:bg-blue-500 cursor-pointer"
            >
              Save
            </button>
          </form>
        ) : (
          <>
            <h2 data-testid="mobile-chat-title" className="truncate text-base font-semibold text-slate-900 dark:text-white">
              {title}
            </h2>
            {subtitle ? (
              <p data-testid="mobile-chat-subtitle" className="truncate text-xs text-slate-600 dark:text-slate-400">
                {subtitle}
              </p>
            ) : null}
          </>
        )}
      </div>

      <div
        ref={menuRef}
        className="relative flex shrink-0 items-center rounded-full border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900"
      >
        <button
          type="button"
          onClick={onOpenFiles}
          aria-label={`Open files (${filesCount})`}
          data-testid="mobile-chat-files-pill"
          className="inline-flex h-11 min-w-11 items-center justify-center gap-1 rounded-l-full pl-3 pr-2 text-sm font-medium text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
        >
          <Icon name="description" className="text-lg" />
          <span className="tabular-nums">{filesCount}</span>
        </button>
        <span aria-hidden="true" className="h-5 w-px bg-slate-200 dark:bg-slate-700" />
        <button
          type="button"
          onClick={() => setMenuOpen((open) => !open)}
          aria-label="More chat actions"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          data-testid="mobile-chat-more-button"
          className="inline-flex h-11 w-11 items-center justify-center rounded-r-full text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
        >
          <Icon name="more_horiz" className="text-xl" />
        </button>
        {menuOpen && (
          <div
            role="menu"
            aria-label="Chat actions"
            data-testid="mobile-chat-menu"
            className="absolute right-0 top-full z-50 mt-1.5 min-w-[220px] rounded-xl border border-slate-200 bg-white py-1 shadow-xl dark:border-slate-700 dark:bg-slate-900"
          >
            {menuItems.map((item) => (
              <button
                key={item.key}
                type="button"
                role="menuitem"
                data-testid={`mobile-chat-menu-${item.key}`}
                onClick={() => {
                  setMenuOpen(false)
                  item.run()
                }}
                className={`flex min-h-[44px] w-full items-center gap-3 px-4 text-left text-sm font-medium transition-colors cursor-pointer hover:bg-slate-100 dark:hover:bg-slate-800 ${
                  item.danger ? 'text-red-600 dark:text-red-400' : 'text-slate-800 dark:text-slate-100'
                }`}
              >
                <Icon name={item.icon} className="text-lg" />
                <span>{item.label}</span>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

export default MobileChatTopBar
