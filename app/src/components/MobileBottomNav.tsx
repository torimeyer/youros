import { useLocation, useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { DEFAULT_MOBILE_NAV_PINS, useAppStore } from '../stores/app'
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
  { id: 'specs', label: 'Plans', icon: 'article', path: '/specs' },
  { id: 'activity', label: 'Activity', icon: 'monitoring', path: '/activity' },
  { id: 'projects', label: 'Projects', icon: 'folder', path: '/projects' },
  { id: 'usage', label: 'Usage', icon: 'payments', path: '/costs' },
  { id: 'memory', label: 'Memory', icon: 'psychology', path: '/settings#memory' },
  { id: 'home', label: 'Dashboard', icon: 'dashboard', path: '/' },
]

const MAX_MOBILE_NAV_PINS = 5

const GRID_COLS_CLASS: Record<number, string> = {
  1: 'grid-cols-1',
  2: 'grid-cols-2',
  3: 'grid-cols-3',
  4: 'grid-cols-4',
  5: 'grid-cols-5',
}

const MOBILE_NAV_BY_ID = new Map(ALL_MOBILE_NAV_ITEMS.map((item) => [item.id, item]))

function resolveValidPins(rawPins: unknown): MobileNavItem[] {
  const result: MobileNavItem[] = []
  const seen = new Set<string>()
  if (Array.isArray(rawPins)) {
    for (const rawId of rawPins) {
      if (typeof rawId !== 'string') continue
      const id = rawId === 'recall' ? 'chat' : rawId
      if (seen.has(id)) continue
      const item = MOBILE_NAV_BY_ID.get(id)
      if (!item) continue
      seen.add(id)
      result.push(item)
      if (result.length >= MAX_MOBILE_NAV_PINS) break
    }
  }
  if (result.length > 0) return result

  // Fall back to default pins when stored pins are empty or invalid.
  for (const id of DEFAULT_MOBILE_NAV_PINS) {
    if (seen.has(id)) continue
    const item = MOBILE_NAV_BY_ID.get(id)
    if (!item) continue
    seen.add(id)
    result.push(item)
    if (result.length >= MAX_MOBILE_NAV_PINS) break
  }
  return result
}

export function MobileBottomNav() {
  const location = useLocation()
  const navigate = useNavigate()
  const chatOpen = useAppStore((s) => s.chatOpen)
  const setChatOpen = useAppStore((s) => s.setChatOpen)
  const runningCount = useRunningAgentsStore((s) => s.count)
  const keyboardOpen = useMobileKeyboardOpen()
  const mobileNavPins = useAppStore((s) => s.mobileNavPins)

  if (keyboardOpen) return null

  const pins = resolveValidPins(mobileNavPins)
  if (pins.length === 0) return null
  const gridColsClass = GRID_COLS_CLASS[pins.length] ?? 'grid-cols-5'

  const goTo = (path: string) => {
    setChatOpen(false)
    navigate(path)
  }

  const isActive = (item: MobileNavItem): boolean => {
    if (item.action === 'chat') return chatOpen || location.pathname === '/chat'
    if (!item.path) return false
    const p = item.path.split('#')[0]
    if (p === '/') return !chatOpen && location.pathname === '/'
    return !chatOpen && location.pathname.startsWith(p)
  }

  const itemClass = (active: boolean) =>
    `relative flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium transition-colors cursor-pointer ${
      active
        ? 'text-blue-600 dark:text-blue-400'
        : 'text-slate-500 dark:text-slate-300 hover:text-slate-800 dark:hover:text-white'
    }`

  return (
    <nav
      aria-label="Mobile navigation"
      data-testid="mobile-bottom-nav"
      className="lg:hidden fixed bottom-0 left-0 right-0 z-40 border-t border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 after:content-[''] after:absolute after:inset-x-0 after:top-full after:h-dvh after:bg-inherit after:pointer-events-none pb-[env(safe-area-inset-bottom,0px)] pl-[env(safe-area-inset-left,0px)] pr-[env(safe-area-inset-right,0px)]"
    >
      <div
        data-testid="mobile-bottom-nav-grid"
        className={`grid ${gridColsClass} h-14 max-w-lg mx-auto`}
      >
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
              aria-pressed={item.action === 'chat' ? active : undefined}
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
