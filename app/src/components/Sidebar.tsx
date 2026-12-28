import { useState, useEffect, useCallback } from 'react'
import { NavLink, Link, useLocation } from 'react-router-dom'
import {
  DndContext,
  PointerSensor,
  useSensor,
  useSensors,
  closestCenter,
  type DragEndEvent,
} from '@dnd-kit/core'
import {
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
  arrayMove,
} from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import Icon from './Icon'
import WhatsNew from './WhatsNew'
import ConfirmModal from './ConfirmModal'
import RepoSwitcher from './RepoSwitcher'
import { useAppStore, TEAM_MODE_VISIBLE, DEFAULT_CORE_NAV_ORDER } from '../stores/app'
import AdminSection from './AdminSection'
import { api } from '../lib/api'
import { isDemoMode, useDemoMode } from '../lib/demoMode'
import { isNativeIos } from '../lib/serverOrigin'
import { onTasksChange, onSpecsChange } from '../lib/sidebarBus'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useNotificationStore } from '../stores/notifications'

// ------------- types -------------

interface NavItem {
  to: string
  icon: string
  label: string
  featureLabel: string | null
  badge?: boolean
  tasksBadge?: boolean
  specsBadge?: boolean
  enterpriseOnly?: boolean
  iconColor?: string
}

interface NavGroup {
  id: string
  label: string
  icon: string
  items: NavItem[]
  // When true, this group starts collapsed for a brand-new user (no saved
  // sidebar state) so the first screen isn't overwhelming (G4). Once the user
  // has any saved state, their own choices take over.
  defaultCollapsed?: boolean
}

// ------------- constants -------------

// localStorage key for per-group collapsed state.
// Value is a JSON object: { [groupId]: boolean }
const COLLAPSED_KEY = 'sidebar-group-collapsed'

export const TOP_LEVEL_ROUTES = new Set(['/', '/chat', '/specs', '/tasks', '/agents', '/portfolio'])
const CORE_NAV_ROUTE_SET = new Set<string>(DEFAULT_CORE_NAV_ORDER)

const NAV_GROUPS: NavGroup[] = [
  {
    id: 'integrations',
    label: 'Integrations',
    icon: 'hub',
    defaultCollapsed: true,
    items: [
      { to: '/projects', icon: 'folder', label: 'Projects', featureLabel: 'Projects', iconColor: 'text-blue-600 dark:text-blue-400' },
      { to: '/executive-summary', icon: 'insights', label: 'Executive Summary', featureLabel: 'Executive Summary', enterpriseOnly: true, iconColor: 'text-amber-600 dark:text-amber-400' },
      { to: '/slack', icon: 'chat', label: 'Slack', featureLabel: 'Slack', enterpriseOnly: true, iconColor: 'text-purple-600 dark:text-purple-400' },
      { to: '/jira', icon: 'bug_report', label: 'Jira', featureLabel: 'Jira', enterpriseOnly: true, iconColor: 'text-blue-700 dark:text-blue-400' },
      { to: '/confluence', icon: 'menu_book', label: 'Confluence', featureLabel: 'Confluence', enterpriseOnly: true, iconColor: 'text-cyan-600 dark:text-cyan-400' },
    ],
  },
]

// All items for route-based lookups (preserves featureLabel for feature filtering)
const ALL_NAV_ITEMS: NavItem[] = [
  { to: '/', icon: 'dashboard', label: 'Dashboard', featureLabel: null },
  { to: '/chat', icon: 'chat', label: 'Chat', featureLabel: 'ChatHistory', iconColor: 'text-amber-600 dark:text-amber-400' },
  { to: '/specs', icon: 'article', label: 'Plans', featureLabel: 'Specs', specsBadge: true, iconColor: 'text-violet-600 dark:text-violet-400' },
  { to: '/tasks', icon: 'checklist', label: 'Tasks', featureLabel: 'Tasks', tasksBadge: true, iconColor: 'text-emerald-600 dark:text-emerald-400' },
  { to: '/agents', icon: 'smart_toy', label: 'Agents', badge: true, featureLabel: 'Agents', iconColor: 'text-sky-600 dark:text-sky-400' },
  { to: '/portfolio', icon: 'donut_small', label: 'Portfolio', featureLabel: 'Portfolio', enterpriseOnly: true, iconColor: 'text-orange-600 dark:text-orange-400' },
  ...NAV_GROUPS.flatMap((g) => g.items),
]

// Usage sits at the bottom next to Settings, not inside a group
const USAGE_NAV_ITEM: NavItem = { to: '/costs', icon: 'payments', label: 'Usage', featureLabel: 'Cost Tracking' }
// Arcade sits in the bottom cluster alongside What's New / Usage / Settings
export const ARCADE_NAV_ITEM: NavItem = { to: '/break', icon: 'sports_esports', label: 'The Arcade', featureLabel: 'The Arcade', iconColor: 'text-rose-600 dark:text-rose-400' }
// Activity also lives in the bottom cluster. The constant gives it the same
// feature-switch treatment as Usage and The Arcade so the Settings switch
// and the hover x actually hide it (→2884).
export const ACTIVITY_NAV_ITEM: NavItem = { to: '/activity', icon: 'monitoring', label: 'Activity', featureLabel: 'Activity' }

// Every nav item a user can hide, used by the "Hidden items" restore row
// (→2886). Switches with no nav item of their own (Chat, Backlog,
// Automations) never appear here: restoring them from the sidebar would
// change nothing visible.
const HIDEABLE_NAV_ITEMS: NavItem[] = [
  ...ALL_NAV_ITEMS,
  USAGE_NAV_ITEM,
  ARCADE_NAV_ITEM,
  ACTIVITY_NAV_ITEM,
].filter((item) => item.featureLabel !== null)

// ------------- helpers -------------

function loadCollapsedState(): Record<string, boolean> {
  if (isDemoMode()) return {}
  try {
    return JSON.parse(localStorage.getItem(COLLAPSED_KEY) ?? '{}')
  } catch {
    return {}
  }
}

function saveCollapsedState(state: Record<string, boolean>) {
  if (isDemoMode()) return
  try {
    localStorage.setItem(COLLAPSED_KEY, JSON.stringify(state))
  } catch {
    // ignore storage errors
  }
}

/** Returns the group id that contains the given pathname, or null. */
function groupForPath(pathname: string): string | null {
  for (const group of NAV_GROUPS) {
    if (group.items.some((item) => item.to === pathname)) return group.id
  }
  return null
}

// ------------- HideItemButton -------------

// Small x that appears when hovering a nav item. Hides the item using the
// same feature switch the Settings Features card flips (→2883).
function HideItemButton({ item, onHide, className = '' }: {
  item: NavItem
  onHide: (item: NavItem) => void
  className?: string
}) {
  if (!item.featureLabel) return null
  return (
    <button
      type="button"
      aria-label={`Hide ${item.label} from the sidebar`}
      title={`Hide ${item.label} from the sidebar. Turn it back on in Settings.`}
      onClick={(e) => {
        e.preventDefault()
        e.stopPropagation()
        onHide(item)
      }}
      className={`opacity-0 group-hover:opacity-100 focus-visible:opacity-100 text-slate-500 hover:text-red-400 transition-opacity duration-150 shrink-0 flex items-center ${className}`}
    >
      <Icon name="close" className="text-sm" />
    </button>
  )
}

// ------------- SortableNavItem -------------

// Shared accessible badge styles across light and dark modes.
// Static counts (Specs, Tasks, rolled-up counts) stay calm neutral slate
// with no pulsing dot; live running Agents use crisp emerald with a live dot.
const STATIC_COUNT_BADGE_CLASS =
  'inline-flex items-center justify-center min-w-[20px] px-1.5 py-0.5 rounded-full text-[11px] font-semibold tabular-nums bg-slate-200/80 text-slate-700 dark:bg-slate-800 dark:text-slate-300'
const LIVE_AGENTS_BADGE_CLASS =
  'inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[11px] font-semibold tabular-nums bg-emerald-100 text-emerald-800 border border-emerald-200 dark:bg-emerald-500/20 dark:text-emerald-300 dark:border-emerald-500/30'
const LIVE_AGENTS_DOT_CLASS =
  'w-1.5 h-1.5 rounded-full bg-emerald-600 dark:bg-emerald-400 animate-pulse'

function SortableNavItem({ item, linkClass, activeAgents, openTasksCount, unfinishedSpecs, onNavigate, iconFilled, onHide }: {
  item: NavItem
  linkClass: (isActive: boolean) => string
  activeAgents: number
  openTasksCount: number
  unfinishedSpecs: number
  onNavigate?: () => void
  iconFilled: 'filled' | 'outlined'
  onHide: (item: NavItem) => void
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: item.to })
  const style: React.CSSProperties = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.4 : 1,
  }
  return (
    <div ref={setNodeRef} style={style} className="flex items-center">
      <button
        type="button"
        aria-label={`Drag ${item.label} to reorder`}
        {...attributes}
        {...listeners}
        className="text-slate-700 hover:text-slate-500 cursor-grab active:cursor-grabbing touch-none px-0.5 shrink-0"
        tabIndex={-1}
      >
        <Icon name="drag_indicator" className="text-xs" />
      </button>
      <NavLink
        to={item.to}
        end={item.to === '/'}
        onClick={onNavigate}
        className={({ isActive }) => linkClass(isActive)}
      >
        {({ isActive }) => (
          <>
            <Icon name={item.icon} filled={iconFilled === 'filled' ? true : isActive} className={`text-xl ${!isActive && item.iconColor ? item.iconColor : ''}`} />
            <span className="text-sm font-medium">{item.label}</span>
            <span className="ml-auto flex items-center gap-1.5">
              {item.badge && activeAgents > 0 && (
                <span data-testid="sidebar-agents-badge" className={LIVE_AGENTS_BADGE_CLASS}>
                  <span className={LIVE_AGENTS_DOT_CLASS} />
                  {activeAgents}
                </span>
              )}
              {item.tasksBadge && openTasksCount > 0 && (
                <span data-testid="sidebar-tasks-badge" className={STATIC_COUNT_BADGE_CLASS}>
                  {openTasksCount}
                </span>
              )}
              {item.specsBadge && unfinishedSpecs > 0 && (
                <span data-testid="sidebar-specs-badge" className={STATIC_COUNT_BADGE_CLASS}>
                  {unfinishedSpecs}
                </span>
              )}
              <HideItemButton item={item} onHide={onHide} />
            </span>
          </>
        )}
      </NavLink>
    </div>
  )
}

// ------------- SidebarGroup -------------

interface SidebarGroupProps {
  group: NavGroup
  visibleItems: NavItem[]
  collapsed: boolean
  onToggle: () => void
  linkClass: (isActive: boolean) => string
  activeAgents: number
  openTasksCount: number
  unfinishedSpecs: number
  onNavigate?: () => void
  iconFilled: 'filled' | 'outlined'
  setNavOrder: (order: string[]) => void
  onHide: (item: NavItem) => void
}

function SidebarGroup({
  group,
  visibleItems,
  collapsed,
  onToggle,
  linkClass,
  activeAgents,
  openTasksCount,
  unfinishedSpecs,
  onNavigate,
  iconFilled,
  setNavOrder,
  onHide,
}: SidebarGroupProps) {
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }))

  const rolledAgents = collapsed && group.items.some((i) => i.badge) && activeAgents > 0 ? activeAgents : 0

  const rolledSpecs = collapsed && group.items.some((i) => i.specsBadge) && unfinishedSpecs > 0 ? unfinishedSpecs : 0

  function handleDragEnd(event: DragEndEvent) {
    const { active, over } = event
    if (!over || active.id === over.id) return
    const oldIndex = visibleItems.findIndex((item) => item.to === active.id)
    const newIndex = visibleItems.findIndex((item) => item.to === over.id)
    if (oldIndex === -1 || newIndex === -1) return
    const reordered = arrayMove(visibleItems, oldIndex, newIndex)
    setNavOrder(reordered.map((i) => i.featureLabel).filter(Boolean) as string[])
  }

  return (
    <div data-testid={`group-${group.id}`}>
      {/* Group header */}
      <button
        type="button"
        data-testid={`group-header-${group.id}`}
        onClick={onToggle}
        aria-expanded={!collapsed}
        aria-controls={`group-items-${group.id}`}
        className="flex items-center gap-3 w-full px-4 py-1.5 rounded-lg text-slate-500 hover:text-slate-300 hover:bg-slate-800/30 transition-colors duration-150 cursor-pointer select-none"
      >
        <Icon name={group.icon} className="text-base" />
        <span className="text-xs font-semibold uppercase tracking-wider flex-1 text-left">{group.label}</span>
        {(rolledAgents > 0) && (
          <span className={LIVE_AGENTS_BADGE_CLASS}>
            <span className={LIVE_AGENTS_DOT_CLASS} />
            {rolledAgents}
          </span>
        )}
        {(rolledSpecs > 0) && (
          <span className={STATIC_COUNT_BADGE_CLASS}>
            {rolledSpecs}
          </span>
        )}
        <Icon
          name="chevron_right"
          className={`text-base transition-transform duration-200 ${collapsed ? '' : 'rotate-90'}`}
        />
      </button>

      {/* Group items */}
      {!collapsed && (
        <div id={`group-items-${group.id}`} data-testid={`group-items-${group.id}`} className="ml-2">
          <DndContext
            sensors={sensors}
            collisionDetection={closestCenter}
            onDragEnd={handleDragEnd}
          >
            <SortableContext
              items={visibleItems.map((item) => item.to)}
              strategy={verticalListSortingStrategy}
            >
              {visibleItems.map((item) => (
                <SortableNavItem
                  key={item.to}
                  item={item}
                  linkClass={linkClass}
                  activeAgents={activeAgents}
                  openTasksCount={openTasksCount}
                  unfinishedSpecs={unfinishedSpecs}
                  onNavigate={onNavigate}
                  iconFilled={iconFilled}
                  onHide={onHide}
                />
              ))}
            </SortableContext>
          </DndContext>
        </div>
      )}
    </div>
  )
}

// ------------- Sidebar -------------

export function Sidebar() {
  const displayOsName = useAppStore((s) => s.displayOsName())
  const instanceMode = useAppStore((s) => s.instanceMode)
  const features = useAppStore((s) => s.features)
  const navOrder = useAppStore((s) => s.navOrder)
  const setNavOrder = useAppStore((s) => s.setNavOrder)
  const coreNavOrder = useAppStore((s) => s.coreNavOrder)
  const reorderCoreNav = useAppStore((s) => s.reorderCoreNav)
  const [draggingCoreRoute, setDraggingCoreRoute] = useState<string | null>(null)
  const [dragOverCoreRoute, setDragOverCoreRoute] = useState<string | null>(null)
  const hideFeature = useAppStore((s) => s.hideFeature)
  const showFeature = useAppStore((s) => s.showFeature)
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled)
  const enterpriseUser = useAppStore((s) => s.enterpriseUser)
  const sidebarPosition = useAppStore((s) => s.sidebarPosition)
  const iconStyle = useAppStore((s) => s.iconStyle)
  const statusDotStyle = useAppStore((s) => s.statusDotStyle)
  const sidebarWidth = useAppStore((s) => s.sidebarWidth)
  const setSidebarWidth = useAppStore((s) => s.setSidebarWidth)
  const isSidebarResizing = useAppStore((s) => s.isSidebarResizing)
  const setIsSidebarResizing = useAppStore((s) => s.setIsSidebarResizing)
  const darkMode = useAppStore((s) => s.darkMode)
  const toggleDarkMode = useAppStore((s) => s.toggleDarkMode)
  const setShowTour = useAppStore((s) => s.setShowTour)
  const demoMode = useDemoMode()
  const [mobileOpen, setMobileOpen] = useState(false)
  // Restore row for hidden nav items (→2886). Starts collapsed.
  const [hiddenItemsOpen, setHiddenItemsOpen] = useState(false)
  const location = useLocation()

  const handleSidebarMouseDown = useCallback(() => {
    setIsSidebarResizing(true)
  }, [setIsSidebarResizing])

  // Hide a nav item from its hover x and leave a note about where to turn
  // it back on (→2883).
  const handleHide = useCallback((item: NavItem) => {
    if (!item.featureLabel) return
    hideFeature(item.featureLabel)
    useNotificationStore.getState().addPersistentToast({
      id: `nav-hidden-${item.featureLabel}-${Date.now()}`,
      type: 'nav_item_hidden',
      title: `${item.label} is now hidden`,
      body: 'Turn it back on any time in Settings, under Preferences, in the Features list.',
      action_url: '/settings',
    })
  }, [hideFeature])

  const activeAgents = useRunningAgentsStore((s) => s.count)
  const [openTasksCount, setOpenTasksCount] = useState(0)
  const [unfinishedSpecs, setUnfinishedSpecs] = useState(0)
  const [version, setVersion] = useState('')
  const [healthState, setHealthState] = useState<'healthy' | 'checking' | 'down' | 'starting' | null>(null)
  const [lastHealthyAt, setLastHealthyAt] = useState<number | null>(null)
  const [ostkKernel, setOstkKernel] = useState('')

  // Collapsed state per group. Initialized from localStorage; active group
  // is forced open if it would otherwise be collapsed.
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>(() => {
    const saved = loadCollapsedState()
    // First run (no saved state at all): start groups marked defaultCollapsed
    // tidied away so a brand-new user isn't overwhelmed (G4).
    let hadSaved = false
    if (!isDemoMode()) {
      try { hadSaved = localStorage.getItem(COLLAPSED_KEY) != null } catch { hadSaved = false }
    }
    if (!hadSaved) {
      for (const g of NAV_GROUPS) if (g.defaultCollapsed) saved[g.id] = true
    }
    const activeGroup = groupForPath(location.pathname)
    if (activeGroup && saved[activeGroup]) {
      // Ensure active group starts expanded
      return { ...saved, [activeGroup]: false }
    }
    return saved
  })

  // Persist the first-run collapsed default once so it survives reloads and
  // the user's own toggles take over from here (G4).
  useEffect(() => {
    if (isDemoMode()) return
    try {
      if (localStorage.getItem(COLLAPSED_KEY) == null) saveCollapsedState(collapsed)
    } catch { /* ignore */ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // When the route changes, auto-expand the group that owns the new route
  useEffect(() => {
    const activeGroup = groupForPath(location.pathname)
    if (activeGroup) {
      setCollapsed((prev) => {
        if (prev[activeGroup] === false) return prev
        const next = { ...prev, [activeGroup]: false }
        saveCollapsedState(next)
        return next
      })
    }
  }, [location.pathname])

  function toggleGroup(groupId: string) {
    setCollapsed((prev) => {
      const next = { ...prev, [groupId]: !prev[groupId] }
      saveCollapsedState(next)
      return next
    })
  }

  useEffect(() => {
    if (!isSidebarResizing) return

    let pendingWidth: number | null = null
    let rafId: number | null = null

    const flush = () => {
      rafId = null
      if (pendingWidth !== null) {
        setSidebarWidth(pendingWidth)
        pendingWidth = null
      }
    }

    const handleMouseMove = (e: MouseEvent) => {
      pendingWidth = sidebarPosition === 'right'
        ? window.innerWidth - e.clientX
        : e.clientX
      if (rafId === null) {
        rafId = typeof requestAnimationFrame !== 'undefined'
          ? requestAnimationFrame(flush)
          : (setTimeout(flush, 16) as unknown as number)
      }
    }

    const handleMouseUp = () => {
      if (pendingWidth !== null) {
        setSidebarWidth(pendingWidth)
        pendingWidth = null
      }
      setIsSidebarResizing(false)
    }

    document.addEventListener('mousemove', handleMouseMove)
    document.addEventListener('mouseup', handleMouseUp)
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'

    return () => {
      document.removeEventListener('mousemove', handleMouseMove)
      document.removeEventListener('mouseup', handleMouseUp)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
      if (rafId !== null) {
        if (typeof cancelAnimationFrame !== 'undefined') {
          cancelAnimationFrame(rafId)
        } else {
          clearTimeout(rafId)
        }
      }
    }
  }, [isSidebarResizing, setSidebarWidth, setIsSidebarResizing, sidebarPosition])


  useEffect(() => {
    const fetchTaskCounts = async () => {
      try {
        const res = await api.get<{ open: number }>('/tasks/counts')
        setOpenTasksCount(res.open ?? 0)
      } catch {
        // ignore
      }
    }
    fetchTaskCounts()
    // Poll every 2 seconds while visible as a safety net. Any write to /tasks/* in this
    // tab also triggers an immediate refetch via the sidebar bus.
    const interval = setInterval(() => {
      if (!document.hidden) fetchTaskCounts()
    }, 2000)
    const unsubscribe = onTasksChange(() => { fetchTaskCounts() })
    return () => {
      clearInterval(interval)
      unsubscribe()
    }
  }, [])



  // Optimistic offset applied while the Specs page has a delete in its
  // 5 s undo window. The Specs page dispatches ``myos:pending-spec-delta``
  // with delta=-1 when the user clicks delete (before the real DELETE
  // fires at t=5s) and delta=+1 when the DELETE settles or the user
  // hits Undo. Without this offset the Specs page showed 0 while the
  // sidebar badge showed 1 for the full 5 s window.
  const [pendingSpecDelta, setPendingSpecDelta] = useState(0)
  const [showSwitchPersonalConfirm, setShowSwitchPersonalConfirm] = useState(false)
  useEffect(() => {
    const handler = (e: Event) => {
      const ce = e as CustomEvent<{ delta: number }>
      const d = ce.detail?.delta ?? 0
      if (d === 0) return
      setPendingSpecDelta((prev) => prev + d)
    }
    window.addEventListener('myos:pending-spec-delta', handler)
    return () => window.removeEventListener('myos:pending-spec-delta', handler)
  }, [])

  useEffect(() => {
    const fetchSpecCounts = async () => {
      try {
        // Backend-filtered count of specs that have not reached the
        // terminal "complete" state (covers draft + ready + in-progress).
        // Same shape pattern as /tasks/counts so the badge stays in sync
        // with the Specs page default view without the frontend having
        // to know the spec lifecycle vocabulary.
        const res = await api.get<{ unfinished: number }>('/specs/counts')
        setUnfinishedSpecs(res.unfinished ?? 0)
      } catch {
        // ignore
      }
    }
    fetchSpecCounts()
    // Poll every 2 seconds while visible to match the Agents and Tasks badges so all
    // three refresh on the same cadence. Any write to /specs/* in this
    // tab also bumps the bus for immediate refresh.
    const interval = setInterval(() => {
      if (!document.hidden) fetchSpecCounts()
    }, 2000)
    const unsubscribe = onSpecsChange(() => { fetchSpecCounts() })
    return () => {
      clearInterval(interval)
      unsubscribe()
    }
  }, [])

  useEffect(() => {
    api.get<{ youros: { current: string } }>('/upgrade/status')
      .then((res) => setVersion(res.youros?.current ?? ''))
      .catch(() => {})
  }, [])

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null
    let cancelled = false
    let consecutiveFailures = 0
    let hasEverBeenHealthy = false
    const SUCCESS_INTERVAL = 15_000
    const FAILURE_INTERVAL = 2_000
    const AMBER_THRESHOLD = 2
    const RED_THRESHOLD = 7

    const scheduleNext = (delayMs: number) => {
      if (cancelled) return
      timer = setTimeout(() => {
        void checkHealth()
      }, delayMs)
    }

    const checkHealth = async () => {
      try {
        const res = await api.get<{ kernel: string }>('/status/clock', { retryOn502: 2, retryDelayMs: 300 })
        if (cancelled) return
        consecutiveFailures = 0
        hasEverBeenHealthy = true
        setHealthState('healthy')
        setLastHealthyAt(Date.now())
        const rawKernel = (res.kernel || '').trim()
        const k = rawKernel.toLowerCase() === 'unknown' ? '' : rawKernel
        setOstkKernel(k)
        scheduleNext(SUCCESS_INTERVAL)
      } catch {
        if (cancelled) return
        consecutiveFailures += 1
        if (consecutiveFailures >= RED_THRESHOLD) {
          setHealthState('down')
        } else if (consecutiveFailures >= AMBER_THRESHOLD) {
          // 'starting' = never connected yet (backend warming up after restart).
          // 'checking' = was healthy before, now failing (genuine problem).
          setHealthState(hasEverBeenHealthy ? 'checking' : 'starting')
        }
        scheduleNext(FAILURE_INTERVAL)
      }
    }
    void checkHealth()
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [])

  const dotTooltip = (() => {
    if (healthState === null) return 'Connecting...'
    if (healthState === 'healthy') {
      return `Backend healthy${ostkKernel ? ` (${ostkKernel})` : ''}. Last checked just now.`
    }
    if (healthState === 'starting') {
      return 'Backend starting up...'
    }
    if (healthState === 'checking') {
      return `Backend slow to respond. Checking...${ostkKernel ? ` (${ostkKernel})` : ''}`
    }
    const t = lastHealthyAt ? new Date(lastHealthyAt).toLocaleTimeString() : 'unknown'
    return `Backend not responding. Last healthy at ${t}. Reconnecting… this recovers automatically.`
  })()

  // Build feature-filtered view of all nav items
  // Nav order is stored separately from feature toggles so all draggable
  // items persist their position even if they have no feature-toggle entry.
  const navOrderMap = new Map(navOrder.map((label, i) => [label, i]))

  function isEnabled(item: NavItem): boolean {
    if (!item.featureLabel) return true
    const feature = features.find((f) => f.label === item.featureLabel)
    return feature ? feature.enabled : true
  }

  function sortedItems(items: NavItem[]): NavItem[] {
    return items
      .filter(isEnabled)
      .filter((item) => {
        if (item.enterpriseOnly && !enterpriseEnabled) return false
        return true
      })
      .sort((a, b) => {
        if (!a.featureLabel) return -1
        if (!b.featureLabel) return 1
        return (navOrderMap.get(a.featureLabel) ?? 999) - (navOrderMap.get(b.featureLabel) ?? 999)
      })
  }

  // Top-level Core items (Dashboard, Chat, Plans, Tasks, Agents) ordered by
  // coreNavOrder (top item is the default landing screen), plus Portfolio when
  // enterprise is enabled.
  const coreOrder = [...coreNavOrder, '/portfolio']
  const topLevelItems = ALL_NAV_ITEMS.filter(
    (i) => TOP_LEVEL_ROUTES.has(i.to) && isEnabled(i) && (!i.enterpriseOnly || enterpriseEnabled),
  ).sort((a, b) => {
    const ai = coreOrder.indexOf(a.to)
    const bi = coreOrder.indexOf(b.to)
    return (ai === -1 ? 999 : ai) - (bi === -1 ? 999 : bi)
  })

  const nativeIos = isNativeIos()
  const usageEnabled = isEnabled(USAGE_NAV_ITEM)
  const arcadeEnabled = !nativeIos && isEnabled(ARCADE_NAV_ITEM)
  const activityEnabled = isEnabled(ACTIVITY_NAV_ITEM)

  // Nav items the user has hidden, for the "Hidden items" restore row
  // (→2886).
  const hiddenNavItems = HIDEABLE_NAV_ITEMS.filter((item) => {
    if (nativeIos && item.to === ARCADE_NAV_ITEM.to) return false
    if (item.enterpriseOnly && !enterpriseEnabled) return false
    return !isEnabled(item)
  })

  const linkClass = (isActive: boolean) =>
    `group flex items-center gap-3 w-full px-4 py-2.5 rounded-lg transition-colors duration-200 cursor-pointer active:scale-[0.98] ${
      isActive
        ? 'accent-highlight border-r-2 accent-border'
        : 'text-slate-400 hover:text-slate-100 hover:bg-slate-800/50'
    }`

  const utilLinkClass = (isActive: boolean) =>
    `group flex items-center gap-3 w-full px-4 py-1.5 rounded-lg transition-colors duration-200 cursor-pointer ${
      isActive
        ? 'text-slate-200 bg-slate-800/40'
        : 'text-slate-500 hover:text-slate-300 hover:bg-slate-800/30'
    }`

  return (
    <>
      {/* Mobile hamburger button, vertically centered inside the safe-area-aware TopBar */}
      <button
        onClick={() => setMobileOpen(true)}
        className={`lg:hidden fixed ${
          demoMode
            ? 'top-[calc(2.625rem+env(safe-area-inset-top,0px))] sm:top-[calc(2.875rem+env(safe-area-inset-top,0px))]'
            : 'top-[calc(0.625rem+env(safe-area-inset-top,0px))] sm:top-[calc(0.875rem+env(safe-area-inset-top,0px))]'
        } z-50 h-9 w-9 flex items-center justify-center bg-slate-100 hover:bg-slate-200 dark:bg-slate-900 dark:hover:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors ${sidebarPosition === 'right' ? 'right-[max(0.75rem,env(safe-area-inset-right,0px))] sm:right-[max(1rem,env(safe-area-inset-right,0px))]' : 'left-[max(0.75rem,env(safe-area-inset-left,0px))] sm:left-[max(1rem,env(safe-area-inset-left,0px))]'}`}
        aria-label="Open menu"
      >
        <Icon name="menu" className="text-lg" />
      </button>

      {/* Mobile overlay */}
      {mobileOpen && (
        <div
          className="lg:hidden fixed inset-0 bg-black/50 z-40"
          onClick={() => setMobileOpen(false)}
        />
      )}

    <aside data-tour="sidebar" style={{ width: sidebarWidth }} className={`${
      demoMode
        ? 'h-[calc(100dvh-2rem-env(safe-area-inset-top,0px))] fixed top-[calc(2rem+env(safe-area-inset-top,0px))] pt-6'
        : 'h-dvh fixed top-0 pt-[calc(1.5rem+env(safe-area-inset-top,0px))]'
    } ${sidebarPosition === 'right' ? 'right-0 border-l' : 'left-0 border-r'} border-slate-800 bg-slate-950 shadow-2xl flex flex-col pb-[calc(1.5rem+env(safe-area-inset-bottom,0px))] z-50 transition-transform duration-200 ${mobileOpen ? 'translate-x-0' : sidebarPosition === 'right' ? 'translate-x-full' : '-translate-x-full'} lg:translate-x-0`}>
      {/* Resize handle (hidden on mobile) */}
      <div
        onMouseDown={handleSidebarMouseDown}
        className={`hidden lg:block absolute top-0 bottom-0 w-1.5 cursor-col-resize hover:bg-blue-500/30 transition-colors z-10 ${sidebarPosition === 'right' ? 'left-0' : 'right-0'}`}
      />
      <div className="px-5 mb-8">
        <span data-testid="sidebar-os-name" className="text-xl font-black tracking-tight accent-text">{displayOsName}</span>
        {TEAM_MODE_VISIBLE && (
          <span
            data-testid="sidebar-mode-badge"
            className={`ml-2 text-[9px] font-bold px-1.5 py-0.5 rounded-full align-middle ${
              instanceMode === 'team'
                ? 'bg-indigo-500/20 text-indigo-400'
                : 'bg-slate-200 text-slate-700 dark:bg-slate-700/60 dark:text-slate-400'
            }`}
          >
            {instanceMode === 'team' ? 'Team' : 'Personal'}
          </span>
        )}
        {version && (
          <span className="block text-xs text-slate-500 font-mono mt-0.5">{version}</span>
        )}
        {displayOsName === 'yourOS' && (
          <span data-testid="sidebar-tagline" className="block text-xs italic text-slate-600 mt-0.5">an operating system for how you operate. this is your os.</span>
        )}
        {TEAM_MODE_VISIBLE && instanceMode === 'personal' && (
          <Link
            data-testid="team-cta"
            to="/settings"
            className="block mt-2 text-[11px] text-slate-400 hover:text-indigo-400 transition-colors"
          >
            Start or join a team →
          </Link>
        )}
        <div className="mt-3">
          <RepoSwitcher compact={sidebarWidth < 180} onNavigate={() => setMobileOpen(false)} />
        </div>
      </div>

      <nav className="flex flex-col gap-0.5 px-3 flex-1 overflow-y-auto" data-testid="primary-nav">
        {/* Top-level items: Dashboard, Chat, Plans, Tasks, Agents (draggable to set default landing screen) */}
        {topLevelItems.map((item) => {
          const isCoreItem = CORE_NAV_ROUTE_SET.has(item.to)
          const isDefaultLanding = isCoreItem && coreNavOrder[0] === item.to
          const targetTo = item.to === '/' && coreNavOrder[0] !== '/' ? '/dashboard' : item.to
          const isDraggingThis = isCoreItem && draggingCoreRoute === item.to
          const isDragOverThis = isCoreItem && dragOverCoreRoute === item.to && draggingCoreRoute !== item.to
          return (
            <NavLink
              key={item.to}
              to={targetTo}
              end={targetTo === '/' || targetTo === '/dashboard'}
              data-core-route={isCoreItem ? item.to : undefined}
              draggable={isCoreItem}
              title={
                isCoreItem
                  ? isDefaultLanding
                    ? `${item.label} (Default home screen, drag any item to the top to change)`
                    : `Drag to reorder ${item.label}`
                  : undefined
              }
              onDragStart={
                isCoreItem
                  ? (e) => {
                      setDraggingCoreRoute(item.to)
                      try {
                        e.dataTransfer.effectAllowed = 'move'
                        e.dataTransfer.setData('text/plain', item.to)
                      } catch {
                        // ignore in environments without dataTransfer
                      }
                    }
                  : undefined
              }
              onDragOver={
                isCoreItem
                  ? (e) => {
                      e.preventDefault()
                      try {
                        e.dataTransfer.dropEffect = 'move'
                      } catch {
                        // ignore
                      }
                      if (dragOverCoreRoute !== item.to) setDragOverCoreRoute(item.to)
                    }
                  : undefined
              }
              onDragLeave={
                isCoreItem
                  ? () => {
                      if (dragOverCoreRoute === item.to) setDragOverCoreRoute(null)
                    }
                  : undefined
              }
              onDrop={
                isCoreItem
                  ? (e) => {
                      e.preventDefault()
                      let fromRoute = draggingCoreRoute
                      if (!fromRoute) {
                        try {
                          fromRoute = e.dataTransfer.getData('text/plain') || null
                        } catch {
                          fromRoute = null
                        }
                      }
                      if (fromRoute && fromRoute !== item.to) {
                        reorderCoreNav(fromRoute, item.to)
                      }
                      setDraggingCoreRoute(null)
                      setDragOverCoreRoute(null)
                    }
                  : undefined
              }
              onDragEnd={
                isCoreItem
                  ? () => {
                      setDraggingCoreRoute(null)
                      setDragOverCoreRoute(null)
                    }
                  : undefined
              }
              onClick={() => setMobileOpen(false)}
              className={({ isActive }) =>
                `${linkClass(isActive)}${isDraggingThis ? ' opacity-50' : ''}${isDragOverThis ? ' ring-2 ring-blue-500/70 bg-blue-500/10' : ''}`
              }
            >
              {({ isActive }) => (
                <>
                  {isCoreItem && (
                    <span
                      aria-hidden="true"
                      data-testid={`core-nav-grip-${item.to === '/' ? 'dashboard' : item.to.slice(1)}`}
                      className="opacity-0 group-hover:opacity-60 transition-opacity duration-150 -ml-2 -mr-1 text-slate-500 cursor-grab active:cursor-grabbing shrink-0 flex items-center"
                    >
                      <Icon name="drag_indicator" className="text-sm" />
                    </span>
                  )}
                  <Icon name={item.icon} filled={iconStyle === 'filled' ? true : isActive} className={`text-xl ${!isActive && item.iconColor ? item.iconColor : ''}`} />
                  <span className="text-sm font-medium">{item.label}</span>
                  <span className="ml-auto flex items-center gap-1.5">
                    {item.badge && activeAgents > 0 && (
                      <span data-testid="sidebar-agents-badge" className={LIVE_AGENTS_BADGE_CLASS}>
                        <span className={LIVE_AGENTS_DOT_CLASS} />
                        {activeAgents}
                      </span>
                    )}
                    {item.tasksBadge && openTasksCount > 0 && (
                      <span data-testid="sidebar-tasks-badge" className={STATIC_COUNT_BADGE_CLASS}>
                        {openTasksCount}
                      </span>
                    )}
                    {item.specsBadge && Math.max(0, unfinishedSpecs + pendingSpecDelta) > 0 && (
                      <span data-testid="sidebar-specs-badge" className={STATIC_COUNT_BADGE_CLASS}>
                        {Math.max(0, unfinishedSpecs + pendingSpecDelta)}
                      </span>
                    )}
                    <HideItemButton item={item} onHide={handleHide} />
                  </span>
                </>
              )}
            </NavLink>
          )
        })}

        {/* Divider */}
        <div className="my-1.5 border-t border-slate-800/60" />

        {/* Collapsible groups */}
        {NAV_GROUPS.map((group) => {
          const visibleItems = sortedItems(group.items)
          if (visibleItems.length === 0) return null
          return (
            <SidebarGroup
              key={group.id}
              group={group}
              visibleItems={visibleItems}
              collapsed={!!collapsed[group.id]}
              onToggle={() => toggleGroup(group.id)}
              linkClass={linkClass}
              activeAgents={activeAgents}
              openTasksCount={openTasksCount}
              unfinishedSpecs={Math.max(0, unfinishedSpecs + pendingSpecDelta)}
              onNavigate={() => setMobileOpen(false)}
              iconFilled={iconStyle}
              setNavOrder={setNavOrder}
              onHide={handleHide}
            />
          )
        })}

        {/* Hidden items restore row (→2886): every nav item hidden via the
            hover x or the Settings switches can be brought back from here. */}
        {hiddenNavItems.length > 0 && (
          <div className="mt-1.5 pt-1.5 border-t border-slate-800/60">
            <button
              type="button"
              data-testid="hidden-items-toggle"
              onClick={() => setHiddenItemsOpen((v) => !v)}
              aria-expanded={hiddenItemsOpen}
              className="flex items-center gap-3 w-full px-4 py-1.5 rounded-lg text-slate-500 hover:text-slate-300 hover:bg-slate-800/30 transition-colors duration-150 cursor-pointer select-none"
            >
              <Icon name="visibility_off" className="text-base" />
              <span className="text-xs font-semibold uppercase tracking-wider flex-1 text-left">Hidden items ({hiddenNavItems.length})</span>
              <Icon
                name="chevron_right"
                className={`text-base transition-transform duration-200 ${hiddenItemsOpen ? 'rotate-90' : ''}`}
              />
            </button>
            {hiddenItemsOpen && (
              <div data-testid="hidden-items-list" className="ml-2">
                {hiddenNavItems.map((item) => (
                  <button
                    key={item.featureLabel}
                    type="button"
                    data-testid={`restore-${item.featureLabel}`}
                    title={`Show ${item.label} in the sidebar again`}
                    onClick={() => showFeature(item.featureLabel!)}
                    className="flex items-center gap-3 w-full px-4 py-2 rounded-lg text-slate-500 hover:text-slate-200 hover:bg-slate-800/50 transition-colors duration-150 cursor-pointer"
                  >
                    <Icon name={item.icon} className={`text-xl ${item.iconColor ?? ''}`} />
                    <span className="text-sm font-medium">{item.label}</span>
                    <Icon name="add" className="ml-auto text-sm" />
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </nav>

      <div className="px-3 pt-3 mt-1 border-t border-slate-800/60 flex flex-col gap-0.5">
        <WhatsNew />
        {/* Take the tour (→2971): plain action next to What's New. It does
            not navigate, it just opens the walkthrough overlay that Layout
            renders globally via showTour. */}
        <button
          type="button"
          data-testid="take-the-tour-button"
          title="Take the tour"
          onClick={() => {
            setMobileOpen(false)
            setShowTour(true)
          }}
          className={utilLinkClass(false)}
        >
          <Icon name="tour" className="text-lg" />
          <span className="text-sm font-medium">Take the tour</span>
        </button>
        {TEAM_MODE_VISIBLE && instanceMode === 'team' && enterpriseUser?.role === 'admin' && (
          <AdminSection
            linkClass={linkClass}
            iconStyle={iconStyle}
            onNavigate={() => setMobileOpen(false)}
          />
        )}
        {TEAM_MODE_VISIBLE && instanceMode === 'team' && enterpriseUser && enterpriseUser.role !== 'admin' && (
          <NavLink
            to="/admin"
            onClick={() => setMobileOpen(false)}
            className={({ isActive }) => linkClass(isActive)}
          >
            {({ isActive }) => (
              <>
                <Icon name="groups" filled={iconStyle === 'filled' ? true : isActive} className="text-xl" />
                <span className="text-sm font-medium">Team</span>
                <span className="ml-1.5 text-[10px] font-medium px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400">Beta</span>
              </>
            )}
          </NavLink>
        )}
        {TEAM_MODE_VISIBLE && instanceMode === 'team' && (
          <button
            data-testid="switch-to-personal-mode"
            onClick={() => setShowSwitchPersonalConfirm(true)}
            className="group flex items-center gap-3 w-full px-4 py-2.5 rounded-lg transition-colors duration-200 cursor-pointer text-slate-500 hover:text-slate-300 hover:bg-slate-800/30"
          >
            <Icon name="person" filled={false} className="text-xl" />
            <span className="text-sm font-medium">Switch to personal</span>
          </button>
        )}
        {activityEnabled && (
          <NavLink
            data-testid="activity-nav-link"
            to={ACTIVITY_NAV_ITEM.to}
            onClick={() => setMobileOpen(false)}
            className={({ isActive }) => utilLinkClass(isActive)}
          >
            {({ isActive }) => (
              <>
                <Icon name={ACTIVITY_NAV_ITEM.icon} filled={iconStyle === 'filled' ? true : isActive} className="text-lg" />
                <span className="text-sm font-medium">{ACTIVITY_NAV_ITEM.label}</span>
                <HideItemButton item={ACTIVITY_NAV_ITEM} onHide={handleHide} className="ml-auto" />
              </>
            )}
          </NavLink>
        )}
        {arcadeEnabled && (
          <NavLink
            data-testid="arcade-nav-link"
            to={ARCADE_NAV_ITEM.to}
            onClick={() => setMobileOpen(false)}
            className={({ isActive }) => utilLinkClass(isActive)}
          >
            {({ isActive }) => (
              <>
                <Icon name={ARCADE_NAV_ITEM.icon} filled={iconStyle === 'filled' ? true : isActive} className="text-lg" />
                <span className="text-sm font-medium">{ARCADE_NAV_ITEM.label}</span>
                <HideItemButton item={ARCADE_NAV_ITEM} onHide={handleHide} className="ml-auto" />
              </>
            )}
          </NavLink>
        )}
        {usageEnabled && (
          <NavLink
            data-testid="usage-nav-link"
            to={USAGE_NAV_ITEM.to}
            onClick={() => setMobileOpen(false)}
            className={({ isActive }) => utilLinkClass(isActive)}
          >
            {({ isActive }) => (
              <>
                <Icon name={USAGE_NAV_ITEM.icon} filled={iconStyle === 'filled' ? true : isActive} className="text-lg" />
                <span className="text-sm font-medium">{USAGE_NAV_ITEM.label}</span>
                <HideItemButton item={USAGE_NAV_ITEM} onHide={handleHide} className="ml-auto" />
              </>
            )}
          </NavLink>
        )}
        <NavLink
          to="/settings"
          onClick={() => setMobileOpen(false)}
          className={({ isActive }) => utilLinkClass(isActive)}
        >
          {({ isActive }) => (
            <>
              <Icon name="settings" filled={iconStyle === 'filled' ? true : isActive} className="text-lg" />
              <span className="text-sm font-medium">Settings</span>
            </>
          )}
        </NavLink>
      </div>

      {/* Theme toggle */}
      <div className="px-4 pt-3 pb-2 mt-3 border-t border-slate-300 dark:border-slate-800" data-testid="theme-toggle-container">
        <button
          data-testid="theme-toggle"
          aria-label={darkMode ? 'Switch to light mode' : 'Switch to dark mode'}
          onClick={toggleDarkMode}
          className="relative flex items-center w-full h-10 rounded-full bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors duration-200 cursor-pointer border border-slate-300 dark:border-slate-700 p-1"
        >
          {/* Sun icon (light) */}
          <span className={`w-1/2 flex items-center justify-center z-10 transition-colors duration-200 ${!darkMode ? 'text-amber-500' : 'text-slate-500 hover:text-slate-400'}`}>
            <Icon name="light_mode" size={20} />
          </span>
          {/* Moon icon (dark) */}
          <span className={`w-1/2 flex items-center justify-center z-10 transition-colors duration-200 ${darkMode ? 'text-blue-400' : 'text-slate-400 hover:text-slate-500'}`}>
            <Icon name="dark_mode" size={20} />
          </span>
          {/* Sliding indicator */}
          <span
            data-testid="theme-toggle-indicator"
            className={`absolute top-1 bottom-1 left-1 w-[calc(50%-4px)] rounded-full bg-white border border-slate-300 shadow-sm dark:bg-slate-600 dark:border-transparent dark:shadow-none transition-transform duration-200 ${darkMode ? 'translate-x-[100%]' : 'translate-x-0'}`}
          />
        </button>
      </div>

      {/* Backend status indicator */}
      <div className="px-5 pt-3 pb-2 border-t border-slate-800/50 flex flex-col gap-1.5">
        {statusDotStyle === 'badges' ? (
          <span
            data-testid="backend-status-dot"
            title={dotTooltip}
            className={`inline-block text-xs font-medium px-2 py-0.5 rounded-full w-fit ${
              healthState === null
                ? 'bg-slate-200 text-slate-700 dark:bg-slate-700 dark:text-slate-300'
                : healthState === 'healthy'
                ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300'
                : healthState === 'starting'
                ? 'bg-slate-200 text-slate-700 dark:bg-slate-700 dark:text-slate-300 animate-pulse'
                : healthState === 'checking'
                ? 'bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-300'
                : 'bg-red-100 text-red-700 dark:bg-red-500/20 dark:text-red-300'
            }`}
          >
            Backend {healthState === null ? '' : healthState === 'healthy' ? 'up' : healthState === 'starting' ? 'starting up' : healthState === 'checking' ? 'checking' : 'down'}
          </span>
        ) : (
          <div className="flex items-center gap-2">
            <span
              data-testid="backend-status-dot"
              title={dotTooltip}
              className={`w-1.5 h-1.5 rounded-full ${
                healthState === null
                  ? 'bg-slate-600'
                  : healthState === 'healthy'
                  ? 'bg-green-400'
                  : healthState === 'starting'
                  ? 'bg-slate-400 animate-pulse'
                  : healthState === 'checking'
                  ? 'bg-amber-400'
                  : 'bg-red-400'
              }`}
            />
            <span className="text-xs text-slate-500">Backend</span>
          </div>
        )}
      </div>
    </aside>
    <ConfirmModal
      open={showSwitchPersonalConfirm}
      title="Switch to personal mode?"
      message="Your team data stays saved."
      confirmLabel="Switch"
      onConfirm={() => {
        setShowSwitchPersonalConfirm(false)
        useAppStore.getState().setInstanceMode('personal')
      }}
      onCancel={() => setShowSwitchPersonalConfirm(false)}
    />
    </>
  )
}
