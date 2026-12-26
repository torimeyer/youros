import { useLocation, useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useMobileKeyboardOpen } from '../hooks/useMobileKeyboardOpen'

export function MobileBottomNav() {
  const location = useLocation()
  const navigate = useNavigate()
  const chatOpen = useAppStore((s) => s.chatOpen)
  const setChatOpen = useAppStore((s) => s.setChatOpen)
  const runningCount = useRunningAgentsStore((s) => s.count)
  const keyboardOpen = useMobileKeyboardOpen()

  if (keyboardOpen) return null

  const goTo = (path: string) => {
    setChatOpen(false)
    navigate(path)
  }

  const isHome = !chatOpen && location.pathname === '/'
  const isAgents = !chatOpen && location.pathname.startsWith('/agents')
  const isTasks = !chatOpen && location.pathname.startsWith('/tasks')

  const itemClass = (active: boolean) =>
    `relative flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium transition-colors cursor-pointer ${
      active
        ? 'text-blue-600 dark:text-blue-400'
        : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
    }`

  return (
    <nav
      aria-label="Mobile navigation"
      data-testid="mobile-bottom-nav"
      className="lg:hidden fixed bottom-0 left-0 right-0 z-40 border-t border-slate-200 dark:border-slate-800 bg-white/95 dark:bg-slate-950/95 backdrop-blur-md pb-[env(safe-area-inset-bottom,0px)]"
    >
      <div className="grid grid-cols-4 h-14 max-w-lg mx-auto">
        <button
          type="button"
          onClick={() => setChatOpen(true)}
          aria-pressed={chatOpen}
          data-testid="mobile-nav-chat"
          className={itemClass(chatOpen)}
        >
          <Icon name="chat" size={22} />
          <span>Chat</span>
        </button>

        <button
          type="button"
          onClick={() => goTo('/agents')}
          aria-current={isAgents ? 'page' : undefined}
          data-testid="mobile-nav-agents"
          className={itemClass(isAgents)}
        >
          <span className="relative inline-flex items-center justify-center">
            <Icon name="smart_toy" size={22} />
            {runningCount > 0 && (
              <span
                data-testid="mobile-nav-agents-badge"
                className="absolute -top-1 -right-2.5 min-w-[16px] h-4 px-1 rounded-full bg-emerald-500 text-white text-[10px] font-bold leading-4 text-center"
              >
                {runningCount}
              </span>
            )}
          </span>
          <span>Agents</span>
        </button>

        <button
          type="button"
          onClick={() => goTo('/tasks')}
          aria-current={isTasks ? 'page' : undefined}
          data-testid="mobile-nav-tasks"
          className={itemClass(isTasks)}
        >
          <Icon name="task_alt" size={22} />
          <span>Tasks</span>
        </button>

        <button
          type="button"
          onClick={() => goTo('/')}
          aria-current={isHome ? 'page' : undefined}
          data-testid="mobile-nav-home"
          className={itemClass(isHome)}
        >
          <Icon name="home" size={22} />
          <span>Home</span>
        </button>
      </div>
    </nav>
  )
}
