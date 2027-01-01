import { useEffect, useRef, type ReactNode } from 'react'
import { useInRouterContext, useNavigate } from 'react-router-dom'
import Icon from './Icon'

export interface MobileChatsDrawerProps {
  open: boolean
  onClose: () => void
  onNewChat: () => void
  /** The chat list itself (ChatList rendered with showHeader={false}). */
  children: ReactNode
}

const thumbButtonClass =
  'inline-flex min-h-[48px] flex-1 flex-col items-center justify-center gap-0.5 rounded-xl text-xs font-medium text-slate-700 hover:bg-slate-200/70 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer'

function DrawerSettingsButton({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      data-testid="mobile-chats-drawer-settings"
      onClick={() => {
        onClose()
        navigate('/settings')
      }}
      className={thumbButtonClass}
    >
      <Icon name="settings" className="text-xl" />
      <span>Settings</span>
    </button>
  )
}

/**
 * Phone Chats drawer: slides in from the left at 90% width, leaves a dimmed
 * strip of the chat peeking on the right (tap it to close), and keeps New,
 * Search, and Settings in the bottom thumb zone.
 */
export function MobileChatsDrawer({ open, onClose, onNewChat, children }: MobileChatsDrawerProps) {
  const inRouter = useInRouterContext()
  const panelRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, onClose])

  if (!open) return null

  const focusSearch = () => {
    const input = panelRef.current?.querySelector<HTMLInputElement>('[data-testid="chat-list-search"]')
    input?.focus()
    input?.select()
  }

  return (
    <div data-testid="mobile-chats-drawer" className="fixed inset-0 z-[60] flex">
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="Chats"
        data-testid="mobile-chats-drawer-panel"
        className="flex h-full w-[90%] flex-col bg-slate-50 shadow-2xl dark:bg-[#101522] pt-[env(safe-area-inset-top,0px)] pl-[env(safe-area-inset-left,0px)]"
      >
        <div className="flex min-h-[52px] shrink-0 items-center justify-between border-b border-slate-200 px-3 dark:border-slate-800">
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">Chats</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close chats"
            data-testid="mobile-chats-drawer-close"
            className="inline-flex h-11 w-11 items-center justify-center rounded-full text-slate-600 hover:bg-slate-200/70 dark:text-slate-300 dark:hover:bg-slate-800 transition-colors cursor-pointer"
          >
            <Icon name="close" className="text-xl" />
          </button>
        </div>
        <div className="flex min-h-0 flex-1 flex-col">{children}</div>
        <div
          data-testid="mobile-chats-drawer-thumb-bar"
          className="flex shrink-0 items-stretch gap-1 border-t border-slate-200 px-2 pt-1.5 pb-[calc(0.375rem+env(safe-area-inset-bottom,0px))] dark:border-slate-800"
        >
          <button
            type="button"
            data-testid="mobile-chats-drawer-new"
            onClick={() => {
              onNewChat()
              onClose()
            }}
            className={thumbButtonClass}
          >
            <Icon name="add" className="text-xl" />
            <span>New</span>
          </button>
          <button type="button" data-testid="mobile-chats-drawer-search" onClick={focusSearch} className={thumbButtonClass}>
            <Icon name="search" className="text-xl" />
            <span>Search</span>
          </button>
          {inRouter && <DrawerSettingsButton onClose={onClose} />}
        </div>
      </div>
      <button
        type="button"
        aria-label="Close chats"
        data-testid="mobile-chats-drawer-peek"
        onClick={onClose}
        className="h-full flex-1 bg-slate-950/50 cursor-pointer"
      />
    </div>
  )
}

export default MobileChatsDrawer
