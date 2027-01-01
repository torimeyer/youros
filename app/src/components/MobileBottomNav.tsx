import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { DEFAULT_MOBILE_NAV_PINS, useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useMobileKeyboardOpen } from '../hooks/useMobileKeyboardOpen'
import { apiFetch } from '../lib/remoteCsrf'
import { onApprovalFinished } from '../lib/approvals'
import { onSpecsChange } from '../lib/sidebarBus'
import type { ActiveWorkflowRun } from '../lib/agentUtils'

export interface MobileNavItem {
  id: string
  label: string
  icon: string
  path?: string
  action?: 'chat'
}

export interface MobileNavAttentionCounts {
  chat: number
  specs: number
  agents: number
}

interface PendingApprovalSummary {
  approval_id?: string
  status?: string
  chat_id?: string | null
  run_id?: string | null
  spec_id?: string | null
  spec_path?: string | null
}

const ZERO_ATTENTION: MobileNavAttentionCounts = {
  chat: 0,
  specs: 0,
  agents: 0,
}

const ATTENTION_POLL_MS = 10_000

export function computeMobileNavAttentionCounts(
  approvals: PendingApprovalSummary[],
  runs: ActiveWorkflowRun[],
): MobileNavAttentionCounts {
  let chat = 0
  let specs = 0
  let agents = 0

  for (const item of approvals) {
    if (!item || item.status === 'approved' || item.status === 'denied') continue
    if (item.spec_id || item.spec_path) {
      specs += 1
    } else if (item.run_id && !item.chat_id) {
      agents += 1
    } else {
      chat += 1
    }
  }

  for (const run of runs) {
    if (!run || !run.run_id) continue
    const hasSpec = Boolean(run.spec_title && run.spec_title.trim())
    const waitingReview =
      Boolean(run.pending_final_approval) || (hasSpec && run.status === 'waiting_for_approval')
    const waitingLimitOrAgentApproval =
      Boolean(run.pending_limit_raise) ||
      run.status === 'limit_reached' ||
      (!hasSpec && (run.status === 'waiting_for_approval' || Boolean(run.pending_final_approval)))

    if (waitingReview) {
      specs += 1
    }
    if (waitingLimitOrAgentApproval) {
      agents += 1
    }
  }

  return { chat, specs, agents }
}

export const ALL_MOBILE_NAV_ITEMS: MobileNavItem[] = [
  { id: 'chat', label: 'Chat', icon: 'chat', action: 'chat' },
  { id: 'specs', label: 'Plans', icon: 'article', path: '/specs' },
  { id: 'agents', label: 'Agents', icon: 'smart_toy', path: '/agents' },
  { id: 'tasks', label: 'Tasks', icon: 'task_alt', path: '/tasks' },
  { id: 'more', label: 'More', icon: 'apps', path: '/more' },
  { id: 'settings', label: 'Settings', icon: 'settings', path: '/settings' },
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
  const [attentionCounts, setAttentionCounts] = useState<MobileNavAttentionCounts>(ZERO_ATTENTION)
  const mountedRef = useRef(true)

  const refreshAttention = useCallback(async () => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
      return
    }
    if (typeof fetch !== 'function') {
      return
    }

    let approvals: PendingApprovalSummary[] = []
    let runs: ActiveWorkflowRun[] = []

    try {
      const res = await apiFetch('/api/chat/tool-approvals/pending', {
        method: 'GET',
        credentials: 'include',
      })
      if (res && res.ok) {
        const data = (await res.json().catch(() => ({}))) as {
          approvals?: PendingApprovalSummary[]
        }
        if (Array.isArray(data.approvals)) {
          approvals = data.approvals
        }
      }
    } catch {
      // Fail gracefully to 0 when endpoint is unmocked or unavailable.
    }

    try {
      const runsRes = await apiFetch('/api/workflows/active-runs', {
        method: 'GET',
        credentials: 'include',
      })
      if (runsRes && runsRes.ok) {
        const data = (await runsRes.json().catch(() => ({}))) as {
          runs?: ActiveWorkflowRun[]
        }
        if (Array.isArray(data.runs)) {
          runs = data.runs
        }
      }
    } catch {
      // Fail gracefully to 0 when endpoint returns 404 or network fails.
    }

    if (!mountedRef.current) return
    const next = computeMobileNavAttentionCounts(approvals, runs)
    setAttentionCounts((prev) =>
      prev.chat === next.chat && prev.specs === next.specs && prev.agents === next.agents
        ? prev
        : next,
    )
  }, [])

  useEffect(() => {
    mountedRef.current = true
    void refreshAttention()

    const intervalId = setInterval(() => {
      void refreshAttention()
    }, ATTENTION_POLL_MS)

    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        void refreshAttention()
      }
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibility)
    }
    const unsubApproval = onApprovalFinished(() => {
      void refreshAttention()
    })
    const unsubSpecs = onSpecsChange(() => {
      void refreshAttention()
    })

    return () => {
      mountedRef.current = false
      clearInterval(intervalId)
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleVisibility)
      }
      unsubApproval()
      unsubSpecs()
    }
  }, [refreshAttention])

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

  const getAttentionCount = (id: string): number => {
    if (id === 'chat') return attentionCounts.chat
    if (id === 'specs') return attentionCounts.specs
    if (id === 'agents') return attentionCounts.agents
    return 0
  }

  const itemClass = (active: boolean) =>
    `relative min-h-[44px] min-w-[44px] flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium transition-colors cursor-pointer ${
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
        className={`grid ${gridColsClass} min-h-[44px] h-14 max-w-lg mx-auto`}
      >
        {pins.map((item) => {
          const active = isActive(item)
          const attentionCount = getAttentionCount(item.id)
          const hasGreenAgentsBadge = item.id === 'agents' && runningCount > 0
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
                {hasGreenAgentsBadge && (
                  <span
                    data-testid="mobile-nav-agents-badge"
                    aria-label={`Working: ${runningCount}`}
                    className="absolute -top-1 -right-2.5 min-w-[16px] h-4 px-1 rounded-full bg-emerald-500 text-white text-[10px] font-bold leading-4 text-center"
                  >
                    {runningCount}
                  </span>
                )}
                {attentionCount > 0 && (
                  <span
                    data-testid={`mobile-nav-attention-${item.id}`}
                    aria-label={`Needs you: ${attentionCount}`}
                    title={`Needs you (${attentionCount})`}
                    className={`absolute -top-1 ${
                      hasGreenAgentsBadge ? '-left-2.5' : '-right-2.5'
                    } min-w-[16px] h-4 px-1 rounded-full bg-amber-500 text-slate-950 text-[10px] font-bold leading-4 text-center`}
                  >
                    {attentionCount}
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
