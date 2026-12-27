import { useLocation, useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useMobileKeyboardOpen } from '../hooks/useMobileKeyboardOpen'

export interface MobileNavItem {
  id: string
  label: string
  icon: string
  path?: string
  action?: 'chat'
}

export const ALL_MOBILE_NAV_ITEMS: MobileNavItem[] = [
  { id: 'chat', label: 'Chat', icon: 'chat', action: 'chat' },
  { id: 'agents', label: 'Agents', icon: 'smart_toy', path: '/agents' },
  { id: 'tasks', label: 'Tasks', icon: 'task_alt', path: '/tasks' },
  { id: 'settings', label: 'Settings', icon: 'settings', path: '/settings' },
  { id: 'more', label: 'More', icon: 'apps', path: '/more' },
  { id: 'specs', label: 'Specs', icon: 'article', path: '/specs' },
  { id: 'activity', label: 'Activity', icon: 'monitoring', path: '/activity' },
  { id: 'recall', label: 'Recall', icon: 'history', path: '/transcripts' },
  { id: 'projects', label: 'Projects', icon: 'folder', path: '/projects' },
  { id: 'usage', label: 'Usage', icon: 'payments', path: '/costs' },
  { id: 'memory', label: 'Memory', icon: 'psychology', path: '/settings#memory' },
  { id: 'home', label: 'Home', icon: 'dashboard', path: '/' },
]

export function MobileBottomNav() {
  const location = useLocation()
  const navigate = useNavigate()
  const chatOpen = useAppStore((s) => s.chatOpen)
  const setChatOpen = useAppStore((s) => s.setChatOpen)
  const runningCount = useRunningAgentsStore((s) => s.count)
  const keyboardOpen = useMobileKeyboardOpen()
  const mobileNavPins = useAppStore((s) => s.mobileNavPins)

  if (keyboardOpen) return null

  const goTo = (path: string) => {
    setChatOpen(false)
    navigate(path)
  }

  const isActive = (item: MobileNavItem): boolean => {
    if (item.action === 'chat') return chatOpen
    if (!item.path) return false
    const p = item.path.split('#')[0]
    if (p === '/') return !chatOpen && location.pathname === '/'
    return !chatOpen && location.pathname.startsWith(p)
  }

  const itemClass = (active: boolean) =>
    `relative flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium transition-colors cursor-pointer ${
      active
        ? 'text-blue-600 dark:text-blue-400'
        : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
    }`

  const byId = new Map(ALL_MOBILE_NAV_ITEMS.map((i) => [i.id, i]))
  const pins = mobileNavPins.map((id) => byId.get(id)).filter(Boolean) as MobileNavItem[]

  return (
    <nav
      aria-label="Mobile navigation"
      data-testid="mobile-bottom-nav"
      className="lg:hidden fixed bottom-0 left-0 right-0 z-40 border-t border-slate-200 dark:border-slate-800 bg-white/95 dark:bg-slate-950/95 backdrop-blur-md pb-[env(safe-area-inset-bottom,0px)]"
    >
      <div className={`grid grid-cols-${pins.length} h-14 max-w-lg mx-auto`}>
        {pins.map((item) => {
          const active = isActive(item)
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                if (item.action === 'chat') {
                  setChatOpen(true)
                } else if (item.path) {
                  goTo(item.path)
                }
              }}
              aria-pressed={item.action === 'chat' ? chatOpen : undefined}
              aria-current={item.action !== 'chat' && active ? 'page' : undefined}
              data-testid={`mobile-nav-${item.id}`}
              className={itemClass(active)}
            >
              <span className="relative inline-flex items-center justify-center">
                <Icon name={item.icon} size={22} />
                {item.id === 'agents' && runningCount > 0 && (
                  <span
                    data-testid="mobile-nav-agents-badge"
                    className="absolute -top-1 -right-2.5 min-w-[16px] h-4 px-1 rounded-full bg-emerald-500 text-white text-[10px] font-bold leading-4 text-center"
                  >
                    {runningCount}
                  </span>
                )}
              </span>
              <span>{item.label}</span>
            </button>
          )
        })}
      </div>
    </nav>
  )
}
