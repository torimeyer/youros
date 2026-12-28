import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import Icon from './Icon'
import LiveChatView from './LiveChatView'
import ProviderTag from './ProviderTag'
import { PROVIDER_NAMES, quietLabel, type LiveChat } from '../lib/liveChats'

/** Read one Claude, Codex, or Gemini chat in a slide-over drawer. */
export default function LiveChatPanel({ chat, onClose }: { chat: LiveChat; onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)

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
      const items = panelRef.current.querySelectorAll<HTMLElement>(
        'button:not([disabled]), a[href], [tabindex="0"]',
      )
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
        <LiveChatView
          chat={chat}
          header={
            <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 dark:border-slate-800 px-4 py-2">
              <ProviderTag provider={chat.provider} />
              <div className="min-w-0 flex-1">
                <h2 className="truncate text-base font-semibold">{chat.title}</h2>
                <p className="truncate text-xs text-slate-600 dark:text-slate-400">
                  {[chat.app, chat.project, working ? 'Working' : quietLabel(chat.age_seconds)]
                    .filter(Boolean)
                    .join(' · ')}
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
          }
        />
      </div>
    </div>,
    document.body,
  )
}
