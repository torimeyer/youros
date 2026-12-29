import { create } from 'zustand'
import { api } from '../lib/api'
import { subscribePrivacyEpoch } from '../lib/privacyEpoch'
import {
  isUserSpawnedAgent,
  isSystemMaintenanceAgent,
  TERMINAL_AGENT_STATUSES,
} from '../lib/agentUtils'

export type NotificationToggleCategory =
  | 'agent_complete'
  | 'agent_failed'
  | 'agent_needs_input'
  | 'approval_needed'

export type NotificationPreferences = Record<string, boolean>

const AGENT_STATUS_TO_TOGGLE: Record<string, NotificationToggleCategory> = {
  completed: 'agent_complete',
  succeeded: 'agent_complete',
  agent_complete: 'agent_complete',
  agent_completed: 'agent_complete',
  agent_done: 'agent_complete',
  failed: 'agent_failed',
  error: 'agent_failed',
  agent_failed: 'agent_failed',
  agent_error: 'agent_failed',
  needs_input: 'agent_needs_input',
  agent_needs_input: 'agent_needs_input',
  input_needed: 'agent_needs_input',
  waiting_for_input: 'agent_needs_input',
  agent_input: 'agent_needs_input',
  agent_question: 'agent_needs_input',
  agent_attention: 'agent_needs_input',
  approval_needed: 'approval_needed',
  approval_required: 'approval_needed',
}

// Persistent toast types mapped to the 4 canonical Settings switches.
// System/app types like 'error' (e.g. "Couldn't save"), 'info', 'roadmap_ready',
// 'spec_complete', 'sync', 'upgrade', 'reminder', and 'briefing' are intentionally
// excluded so turning off agent/approval alerts never hides system errors or
// non-switch notifications.
const PERSISTENT_TYPE_TO_TOGGLE: Record<string, NotificationToggleCategory> = {
  agent: 'agent_complete',
  agent_complete: 'agent_complete',
  agent_completed: 'agent_complete',
  agent_done: 'agent_complete',
  agent_failed: 'agent_failed',
  agent_error: 'agent_failed',
  agent_needs_input: 'agent_needs_input',
  needs_input: 'agent_needs_input',
  input_needed: 'agent_needs_input',
  waiting_for_input: 'agent_needs_input',
  agent_input: 'agent_needs_input',
  agent_question: 'agent_needs_input',
  agent_attention: 'agent_needs_input',
  approval_needed: 'approval_needed',
  approval_required: 'approval_needed',
}

// Newest first. Settings writes the Title Case label, so when it is there it
// decides. The others are from older versions, and nothing turns them back on.
const TOGGLE_CATEGORY_PREF_KEYS: Record<NotificationToggleCategory, readonly string[]> = {
  agent_complete: ['Agent Complete', 'agent_complete', 'notify_agent_complete'],
  agent_failed: ['Agent Failed', 'agent_failed', 'notify_agent_failed'],
  agent_needs_input: [
    'Agent Needs Input',
    'agent_needs_input',
    'needs_input',
    'notify_agent_needs_input',
    'notify_needs_input',
  ],
  approval_needed: ['Approval Needed', 'approval_needed', 'notify_approval_needed'],
}

function resolveToggleFromMap(
  raw: string,
  map: Record<string, NotificationToggleCategory>,
): NotificationToggleCategory | null {
  const normalized = (raw || '').trim().toLowerCase()
  if (!normalized) return null
  if (normalized.startsWith('approval:') || normalized.startsWith('tool_approval')) {
    return 'approval_needed'
  }
  return map[normalized] ?? null
}

function isToggleCategoryEnabled(
  category: NotificationToggleCategory | null,
  prefs?: NotificationPreferences | null,
): boolean {
  if (!category || !prefs) return true
  const keys = TOGGLE_CATEGORY_PREF_KEYS[category]
  const saved = keys.find((key) => typeof prefs[key] === 'boolean')
  return saved === undefined || prefs[saved]
}

export function isAgentStatusNotificationEnabled(
  status: string,
  prefs?: NotificationPreferences | null,
): boolean {
  return isToggleCategoryEnabled(
    resolveToggleFromMap(status, AGENT_STATUS_TO_TOGGLE),
    prefs,
  )
}

export function isPersistentNotificationTypeEnabled(
  type: string,
  prefs?: NotificationPreferences | null,
): boolean {
  return isToggleCategoryEnabled(
    resolveToggleFromMap(type, PERSISTENT_TYPE_TO_TOGGLE),
    prefs,
  )
}

const IS_VITEST = Boolean((import.meta as { env?: { VITEST?: unknown } }).env?.VITEST)
const PREFS_REFRESH_TTL_MS = 15_000
let lastPrefsRefreshAt = 0
let inFlightPrefsRefresh: Promise<NotificationPreferences> | null = null

export interface AppNotification {
  id: string
  agentName: string
  prevStatus: string
  status: string
  timestamp: string
  read: boolean
  /** Human-readable body shown under the title in the toast. Set when
   *  the notification originates from a backend-persistent row so the
   *  toast can show "Open roadmap.md. Type 'create tasks' in chat to
   *  break it down." instead of the raw type string. Agent
   *  status-change toasts leave this undefined and fall back to the
   *  generic "Agent finished / failed / ..." message. */
  body?: string
  /** Optional in-app route opened when the user clicks the toast body. */
  action_url?: string | null
}

/**
 * Minimal agent shape needed to decide whether a status-change toast
 * should fire. Accepts any object with a name and optional source/model;
 * the store forwards it to ``isUserSpawnedAgent`` from agentUtils so the
 * filter stays in one place.
 */
export interface NotificationAgent {
  name: string
  source?: string
  model?: string
  description?: string
}

/**
 * Returns true when a status-change toast for this agent should be
 * suppressed. Chat sessions, audit-log entries, hook auto-files, and the
 * main interactive Claude Code session are NOT user-spawned agents and
 * must never fire "Agent finished" toasts. This also skips any agent
 * whose name starts with "chat-" as a belt-and-braces guard (chat-default
 * is the session Tori saw spamming her screen), and any background
 * maintenance agent (dupe-guard-*, stale-complete-*, reaper-*, etc.)
 * whose completions are never user-actionable.
 */
export function shouldSuppressAgentToast(agent: NotificationAgent): boolean {
  if (agent.name.startsWith('chat-')) return true
  if (isSystemMaintenanceAgent(agent.name)) return true
  if (!isUserSpawnedAgent(agent)) return true
  return false
}

/**
 * Shape of a persistent backend notification (the kind served by
 * ``GET /api/notifications``) at the minimum set of fields we need to
 * render a toast. Anything beyond id/type/title/body/action_url is
 * ignored by the toast layer.
 */
export interface PersistentToastInput {
  id: string
  type: string
  title: string
  body: string
  action_url?: string | null
}

interface NotificationStore {
  notifications: AppNotification[]
  toastIds: string[]
  /** Set of "{agentName}:{status}" keys that have already fired a toast
   *  in this session. Prevents a chatty backend that reports the same
   *  terminal transition more than once from spamming the toast stack.
   */
  firedKeys: Set<string>
  /** Set of persistent notification ids that have already been surfaced
   *  as a toast. Keeps the TopBar poll loop from re-firing the same row
   *  on every tick.
   */
  persistentToastIds: Set<string>
  /** Last persistent notification of type ``spec_complete`` seen by the
   *  store. Holds the notification id, spec path (when the backend
   *  provided one on the toast input, carried on the AppNotification
   *  ``body``/``agentName``), and a monotonic ``at`` timestamp used by
   *  the ChatPanel to drive its one-time "New" pulse on the All pill
   *  after a Build-it landing. ``null`` until the first spec_complete
   *  arrives in this session.
   *
   *  ``specPath`` is extracted from the notification's ``action_url``
   *  (``/specs?expand=docs/spec/foo.md``) so ReleaseNotesWatcher can
   *  share the same dedup key as the /api/specs polling path and avoid
   *  double-firing the modal. */
  lastFeatureLive: { id: string; title: string; body: string; at: number; action_url?: string | null; specPath?: string } | null
  /** Cached Settings notification switches (Title Case or snake_case keys).
   *  Missing keys default to enabled (true). */
  notificationPreferences: NotificationPreferences
  /** False until the saved switches are known. The first pop-up waits for them. */
  preferencesLoaded: boolean
  setNotificationPreferences: (prefs: NotificationPreferences | null | undefined) => void
  refreshNotificationPreferences: () => Promise<NotificationPreferences>
  addNotification: (
    agent: NotificationAgent,
    prevStatus: string,
    status: string,
    prefsOverride?: NotificationPreferences,
  ) => void
  /** Push a backend-persistent notification (e.g. ``roadmap_ready``,
   *  ``agent``) onto the toast stack. Dedupes on ``notif.id`` so the
   *  same row polled twice does not toast twice. */
  addPersistentToast: (
    notif: PersistentToastInput,
    prefsOverride?: NotificationPreferences,
  ) => void
  dismissToast: (id: string) => void
  markAllRead: () => void
  clearAll: () => void
}

function maybeSchedulePrefsRefresh(refresh: () => Promise<NotificationPreferences>): void {
  if (IS_VITEST || typeof window === 'undefined') return
  const now = Date.now()
  if (now - lastPrefsRefreshAt < PREFS_REFRESH_TTL_MS) return
  void refresh()
}

export const useNotificationStore = create<NotificationStore>((set, get) => ({
  notifications: [],
  toastIds: [],
  firedKeys: new Set<string>(),
  persistentToastIds: new Set<string>(),
  lastFeatureLive: null,
  notificationPreferences: {},
  preferencesLoaded: false,

  setNotificationPreferences: (prefs) =>
    set({ notificationPreferences: prefs ? { ...prefs } : {}, preferencesLoaded: true }),

  refreshNotificationPreferences: async () => {
    if (inFlightPrefsRefresh) return inFlightPrefsRefresh
    lastPrefsRefreshAt = Date.now()
    inFlightPrefsRefresh = (async () => {
      try {
        const settings = await api.get<{
          notifications?: Record<string, boolean>
          notify_agent_complete?: boolean
          notify_agent_failed?: boolean
          notify_agent_needs_input?: boolean
          notify_needs_input?: boolean
          notify_approval_needed?: boolean
        }>('/settings')
        const nextPrefs: NotificationPreferences = { ...(settings.notifications || {}) }
        if (typeof settings.notify_agent_complete === 'boolean') {
          nextPrefs.notify_agent_complete = settings.notify_agent_complete
        }
        if (typeof settings.notify_agent_failed === 'boolean') {
          nextPrefs.notify_agent_failed = settings.notify_agent_failed
        }
        if (typeof settings.notify_agent_needs_input === 'boolean') {
          nextPrefs.notify_agent_needs_input = settings.notify_agent_needs_input
        }
        if (typeof settings.notify_needs_input === 'boolean') {
          nextPrefs.notify_needs_input = settings.notify_needs_input
        }
        if (typeof settings.notify_approval_needed === 'boolean') {
          nextPrefs.notify_approval_needed = settings.notify_approval_needed
        }
        set({ notificationPreferences: nextPrefs, preferencesLoaded: true })
        return nextPrefs
      } catch {
        return get().notificationPreferences
      } finally {
        inFlightPrefsRefresh = null
      }
    })()
    return inFlightPrefsRefresh
  },

  addNotification: (agent, prevStatus, status, prefsOverride) => {
    if (!prefsOverride && !get().preferencesLoaded) {
      // Shown once the switches are known, or with none when they cannot be read.
      void get().refreshNotificationPreferences().then((prefs) => get().addNotification(agent, prevStatus, status, prefs))
      return
    }
    maybeSchedulePrefsRefresh(get().refreshNotificationPreferences)

    // Bug 1: never fire "Agent finished" toasts for chat sessions, audit
    // rows, hook auto-files, or subscription chat rows. They are not
    // user-spawned agents. See feedback_chat_not_agent.md.
    if (shouldSuppressAgentToast(agent)) return

    // Respect the 4 Settings notification switches for in-app pop-up toasts.
    const activePrefs = prefsOverride ?? get().notificationPreferences
    if (!isAgentStatusNotificationEnabled(status, activePrefs)) return

    // Bug 2: never fire the same terminal toast twice for the same agent.
    // The backend can briefly flap a status or re-send the same row, and
    // we do not want the toast stack to pile up.
    const dedupeKey = `${agent.name}:${status}`
    if (get().firedKeys.has(dedupeKey)) return

    const id = `${Date.now()}-${Math.random().toString(36).slice(2)}`
    const notification: AppNotification = {
      id,
      agentName: agent.name,
      prevStatus,
      status,
      timestamp: new Date().toISOString(),
      read: false,
    }
    set((s) => {
      const firedKeys = new Set(s.firedKeys)
      firedKeys.add(dedupeKey)
      return {
        notifications: [notification, ...s.notifications].slice(0, 50),
        toastIds: [...s.toastIds, id],
        firedKeys,
      }
    })
    // Auto-dismiss toast after 5s
    setTimeout(() => {
      set((s) => ({ toastIds: s.toastIds.filter((t) => t !== id) }))
    }, 5000)
  },

  addPersistentToast: (notif, prefsOverride) => {
    if (!prefsOverride && !get().preferencesLoaded) {
      void get().refreshNotificationPreferences().then((prefs) => get().addPersistentToast(notif, prefs))
      return
    }
    maybeSchedulePrefsRefresh(get().refreshNotificationPreferences)

    // Respect the 4 Settings notification switches for in-app pop-up toasts.
    // System errors (type: 'error') and non-switch types (roadmap_ready,
    // spec_complete, sync, upgrade, info) are unaffected. Mandatory in-app
    // approval cards in chat are rendered directly from pending approvals and
    // remain visible even when approval_needed pop-up toasts are switched off.
    const activePrefs = prefsOverride ?? get().notificationPreferences
    if (!isPersistentNotificationTypeEnabled(notif.type, activePrefs)) return

    // Dedupe on the backend-assigned id so the TopBar poll can call this
    // repeatedly without stacking duplicate toasts. The id is stable
    // across polls for a given notification row.
    if (get().persistentToastIds.has(notif.id)) return

    // Gate for roadmap_ready: the backend can fire a new notification row
    // on every file-watch update of roadmap.md. Content dedup only helps
    // when the body is identical; if the body varies, the user would see
    // a toast per update. Fire at most one roadmap_ready toast per session.
    if (notif.type === 'roadmap_ready') {
      const typeGateKey = 'type-gate:roadmap_ready'
      if (get().persistentToastIds.has(typeGateKey)) {
        set((s) => {
          const persistentToastIds = new Set(s.persistentToastIds)
          persistentToastIds.add(notif.id)
          return { persistentToastIds }
        })
        return
      }
    }

    // Second line of defence: if the BACKEND produced several rows with
    // different ids but identical (type + title + body) content in quick
    // succession (e.g. an agent completion code path fires the same
    // notification from multiple save hooks), collapse them to a single
    // toast. Without this, the user sees "Roadmap ready" three times in
    // a row. The content key is recorded in ``persistentToastIds`` so a
    // later, legitimately-new notification with different content still
    // toasts on its own.
    const contentKey = `content:${notif.type}|${notif.title}|${notif.body}`
    if (get().persistentToastIds.has(contentKey)) {
      // Still record the id so we do not reconsider it on the next poll.
      set((s) => {
        const persistentToastIds = new Set(s.persistentToastIds)
        persistentToastIds.add(notif.id)
        return { persistentToastIds }
      })
      return
    }

    // Cross-path dedup: the backend creates an "agent"-type persistent
    // notification for every agent completion AND the Agents page fires
    // addNotification on the same running→terminal transition. Both use
    // firedKeys (keyed by "{agentName}:{status}") but they don't share
    // that check across paths, so the user was seeing two toasts for one
    // event. This block bridges the two paths:
    //   - If addNotification already fired (firedKeys has the key): record
    //     the persistent id and exit so no duplicate toast appears.
    //   - If we're firing first: pre-register all terminal statuses in
    //     firedKeys so the later addNotification call skips the duplicate.
    if (notif.type === 'agent') {
      const agentDonePrefix = 'Agent done: '
      const agentNameFromTitle = notif.title.startsWith(agentDonePrefix)
        ? notif.title.slice(agentDonePrefix.length)
        : null
      if (agentNameFromTitle) {
        const terminalStatuses = Array.from(TERMINAL_AGENT_STATUSES)
        const alreadyFired = terminalStatuses.some(
          (st) => get().firedKeys.has(`${agentNameFromTitle}:${st}`)
        )
        if (alreadyFired) {
          // addNotification got here first: skip and record the id.
          set((s) => {
            const persistentToastIds = new Set(s.persistentToastIds)
            persistentToastIds.add(notif.id)
            persistentToastIds.add(contentKey)
            return { persistentToastIds }
          })
          return
        }
        // We're firing first: pre-register so addNotification skips it.
        set((s) => {
          const firedKeys = new Set(s.firedKeys)
          terminalStatuses.forEach((st) => firedKeys.add(`${agentNameFromTitle}:${st}`))
          return { firedKeys }
        })
      }
    }

    // Reuse the AppNotification shape so the existing NotificationToasts
    // renderer (which reads from notifications + toastIds) picks it up
    // without a second render path. agentName holds the human-readable
    // title; body holds the human-readable message so the toast renders
    // "Open roadmap.md. Type 'create tasks' ..." instead of the raw
    // type string; status holds the notification type which drives icon
    // choice in NotificationToast (unknown types fall through to the
    // info icon).
    const toastEntry: AppNotification = {
      id: notif.id,
      agentName: notif.title || notif.body || notif.type,
      prevStatus: '',
      status: notif.type,
      timestamp: new Date().toISOString(),
      read: false,
      body: notif.body || undefined,
      action_url: notif.action_url ?? null,
    }
    set((s) => {
      const persistentToastIds = new Set(s.persistentToastIds)
      persistentToastIds.add(notif.id)
      persistentToastIds.add(contentKey)
      // Arm the per-session gate so subsequent roadmap_ready rows (fired by
      // file-watch events with varying content) are silenced.
      if (notif.type === 'roadmap_ready') {
        persistentToastIds.add('type-gate:roadmap_ready')
      }
      const nextState: Partial<NotificationStore> = {
        notifications: [toastEntry, ...s.notifications].slice(0, 50),
        toastIds: [...s.toastIds, notif.id],
        persistentToastIds,
      }
      // Stamp lastFeatureLive the moment a spec_complete row lands so
      // ChatPanel can pulse the All pill and ReleaseNotesWatcher can
      // open the modal even when /api/specs is empty (which happens
      // whenever the spec file has been cleaned up after the build).
      if (notif.type === 'spec_complete') {
        // Extract the spec path from action_url so ReleaseNotesWatcher
        // can use the same dedup key as the /api/specs polling path and
        // avoid double-firing the modal when both paths fire for the
        // same completion (spec polling fires at ~2s, notification at
        // ~10s; different keys meant both opened the modal).
        let specPath: string | undefined
        try {
          if (notif.action_url) {
            const url = new URL(notif.action_url, 'https://x')
            const expand = url.searchParams.get('expand')
            if (expand) specPath = expand
          }
        } catch {
          // malformed url: specPath stays undefined, fallback dedup key is used
        }
        nextState.lastFeatureLive = {
          id: notif.id,
          title: notif.title || 'Your feature is live',
          body: notif.body || '',
          at: Date.now(),
          action_url: notif.action_url,
          specPath,
        }
      }
      return nextState as NotificationStore
    })
    // Auto-dismiss after 5s to match the existing agent-finished toast.
    setTimeout(() => {
      set((s) => ({ toastIds: s.toastIds.filter((t) => t !== notif.id) }))
    }, 5000)
  },

  dismissToast: (id) =>
    set((s) => ({ toastIds: s.toastIds.filter((t) => t !== id) })),

  markAllRead: () =>
    set((s) => ({
      notifications: s.notifications.map((n) => ({ ...n, read: true })),
    })),

  clearAll: () =>
    set({
      notifications: [],
      toastIds: [],
      firedKeys: new Set<string>(),
      persistentToastIds: new Set<string>(),
      lastFeatureLive: null,
    }),
}))

// Another computer, or Demo Mode, has its own switches.
subscribePrivacyEpoch(() => {
  useNotificationStore.setState({ notificationPreferences: {}, preferencesLoaded: false })
  lastPrefsRefreshAt = 0
  inFlightPrefsRefresh = null
})
