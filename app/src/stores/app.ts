import { create } from 'zustand'
import { api } from '../lib/api'
import { isDemoMode, subscribeDemoMode } from '../lib/demoMode'
import { fetchedSettingsValueIsStale } from '../lib/settingsWriteBarrier'
import { useNotificationStore } from './notifications'

export type AccentColor = 'blue' | 'pink' | 'purple' | 'cyan' | 'orange'

export const TEAM_MODE_VISIBLE = false

export const ENTERPRISE_DASHBOARD_WIDGETS = new Set([
  'jira',
  'confluence',
  'competitive_intel',
  'dependency_map_widget',
  'jira_due_soon',
  'jira_new_on_plate',
  'jira_stale_mine',
  'jira_activity_on_mine',
  'conf_edited_by_me',
  'conf_stale_docs_i_own',
])

// Default order and visibility for home dashboard widgets. Users can
// hide any of these and reorder them via the Customize modal.
export const DEFAULT_DASHBOARD_WIDGETS: string[] = [
  'briefing',
  'focus_first',
  'todays_focus',
  'quick_launch',
  'next_meeting',
  'recent_specs',
  'mission_control',
  'jira',
  'confluence',
  'competitive_intel',
  'dependency_map_widget',
  'jira_due_soon',
  'jira_new_on_plate',
  'jira_stale_mine',
  'jira_activity_on_mine',
  'conf_edited_by_me',
  'conf_stale_docs_i_own',
]

// Human readable labels for each dashboard widget id. Keep this in sync
// with DEFAULT_DASHBOARD_WIDGETS: every key here must appear in
// DEFAULT_DASHBOARD_WIDGETS and vice versa. The invariant test in
// app.test.ts enforces this. Used by the customize modal.
export const DASHBOARD_WIDGET_LABELS: Record<string, string> = {
  briefing: 'Briefing',
  focus_first: 'Focus on this first',
  todays_focus: "Today's Focus",
  quick_launch: 'Quick Launch',
  next_meeting: 'Next Event',
  recent_specs: 'Recent Plans',
  mission_control: 'Dashboard',
  jira: 'Jira Issues',
  confluence: 'Confluence Pages',
  competitive_intel: 'Competitor Signals',
  dependency_map_widget: 'Dependency Map',
  jira_due_soon: 'Jira: due soon',
  jira_new_on_plate: 'Jira: new on my plate',
  jira_stale_mine: 'Jira: stale on my plate',
  jira_activity_on_mine: 'Jira: activity on my issues',
  conf_edited_by_me: 'Confluence: pages I edited',
  conf_stale_docs_i_own: 'Confluence: my stale docs',
}

// Calm starter set shown to a brand-new user who has no saved dashboard yet
// (G4). Chat is always available via the Open Chat button, so the home screen
// starts with Briefing, Today's Focus, and Recent Plans rather than all cards
// at once. Every id must also exist in DEFAULT_DASHBOARD_WIDGETS; the rest
// stay one tap away in Customize. The invariant test in app.test.ts enforces
// the subset.
export const FIRST_RUN_DASHBOARD_WIDGETS: string[] = [
  'briefing',
  'todays_focus',
  'recent_specs',
]

// Per-widget width on the home dashboard grid. 'half' takes one of the
// two columns, 'full' spans both.
export type DashboardWidgetSize = 'half' | 'full'

// Width used when the user has never picked one for a widget.
export function widgetDefaultSize(id: string): DashboardWidgetSize {
  return id === 'next_meeting' ? 'full' : 'half'
}

export interface FeatureToggle {
  label: string
  enabled: boolean
}

// Default switch for every sidebar surface a user can hide. Each label here
// must match a featureLabel on a nav item in Sidebar.tsx (plus the few
// switches like Chat, Backlog, and Automations that gate non-nav surfaces).
// A nav item whose label is missing from this list could not be hidden at
// all: hideFeature mapped over the list and changed nothing (→2885).
export const DEFAULT_FEATURE_TOGGLES: FeatureToggle[] = [
  { label: 'Chat', enabled: true },
  { label: 'Backlog', enabled: true },
  { label: 'The Arcade', enabled: true },
  { label: 'Tasks', enabled: true },
  { label: 'Specs', enabled: true },
  { label: 'Agents', enabled: true },
  { label: 'ChatHistory', enabled: true },
  { label: 'Activity', enabled: true },
  { label: 'Projects', enabled: true },
  { label: 'Executive Summary', enabled: true },
  { label: 'Portfolio', enabled: true },
  { label: 'Slack', enabled: true },
  { label: 'Jira', enabled: true },
  { label: 'Confluence', enabled: true },
  { label: 'Automations', enabled: true },
  { label: 'Cost Tracking', enabled: true },
]

// Returns a copy of the list with the label's switch set to the given value.
// When the label has no entry yet (a nav item added before its default
// existed, or a key only the server knows), an entry is appended instead of
// silently doing nothing (→2885).
function withFeatureEnabled(
  features: FeatureToggle[],
  label: string,
  enabled: boolean,
): FeatureToggle[] {
  if (features.some((f) => f.label === label)) {
    return features.map((f) => (f.label === label ? { ...f, enabled } : f))
  }
  return [...features, { label, enabled }]
}

export interface CustomAgentTemplate {
  name: string
  description: string
  icon: string
  model: string
  budget: number
  source?: string
}

// Maps Settings provider names to chat model keys
export const PROVIDER_TO_MODEL: Record<string, string> = {
  'Anthropic': 'claude',
  'Google Gemini': 'gemini',
}

interface EnterpriseUser {
  authenticated: boolean
  email: string
  role: string
}

type InstanceMode = 'personal' | 'team'

type SidebarPosition = 'left' | 'right'
type FontSize = 'small' | 'medium' | 'large'
type IconStyle = 'filled' | 'outlined'
type CardStyle = 'glass' | 'solid'
type DashboardLayout = 'full' | 'focus'
type StatusDotStyle = 'dots' | 'badges'
type GreetingStyle = 'time' | 'quote' | 'none'

// A spec that the user just asked to create (via "Make spec" on a
// roadmap bullet) whose backend generation is still in flight. Lives
// in the store so the Specs page can render a skeleton row the instant
// the user navigates there, without waiting on the POST to return.
// Keyed by tempId in pendingSpecs so a single session can have several
// in flight at once.
interface PendingSpec {
  tempId: string
  title: string
  status: 'generating' | 'ready' | 'error'
  errorMsg?: string
  promotedPath?: string | null
}

interface AppState {
  hydrated: boolean
  onboarded: boolean
  setOnboarded: (v: boolean) => void
  chatOpen: boolean
  toggleChat: () => void
  setChatOpen: (open: boolean) => void
  chatWidth: number
  setChatWidth: (w: number) => void
  // Transient width override used when the chat Steps pane is open on the right.
  // Never persisted to localStorage so the user's saved chatWidth stays intact.
  chatStepsWideOverride: number | null
  setChatStepsWideOverride: (w: number | null) => void
  isResizing: boolean
  setIsResizing: (v: boolean) => void
  sidebarWidth: number
  setSidebarWidth: (w: number) => void
  isSidebarResizing: boolean
  setIsSidebarResizing: (v: boolean) => void
  osName: string
  setOsName: (name: string) => void
  // Per-instance name. yourOS is the product. Every user picks what their
  // own copy is called. Default matches the product so a user who never
  // changes it still sees "yourOS" in the UI. Tori's copy is "toriOS".
  instanceName: string
  setInstanceName: (name: string) => void
  darkMode: boolean
  toggleDarkMode: () => void
  accentColor: AccentColor
  setAccentColor: (color: AccentColor) => void
  features: FeatureToggle[]
  setFeatures: (features: FeatureToggle[]) => void
  hideFeature: (label: string) => void
  showFeature: (label: string) => void
  isFeatureEnabled: (label: string) => boolean
  navOrder: string[]
  setNavOrder: (order: string[]) => void
  coreNavOrder: string[]
  setCoreNavOrder: (order: string[]) => void
  reorderCoreNav: (fromRoute: string, toRoute: string) => void
  mobileNavPins: string[]
  setMobileNavPins: (pins: string[]) => void
  defaultChatModel: string
  setDefaultChatModel: (model: string) => void
  sideBySideEnabled: boolean
  setSideBySideEnabled: (v: boolean) => void
  commandPaletteOpen: boolean
  setCommandPaletteOpen: (open: boolean) => void
  toggleCommandPalette: () => void
  showTour: boolean
  setShowTour: (show: boolean) => void
  tourComplete: boolean
  setTourComplete: (v: boolean) => void
  enterpriseEnabled: boolean
  enterpriseSaving: boolean
  enterpriseRuntimeReady: boolean
  setEnterpriseEnabled: (v: boolean) => Promise<void>
  activeRepoPath: string | null
  setActiveRepoPath: (path: string | null) => void
  loadSettings: () => Promise<void>
  whatsNewLastSeen: string
  setWhatsNewLastSeen: (v: string) => void
  agentsLastViewed: string
  setAgentsLastViewed: (v: string) => void
  customAgentTemplates: CustomAgentTemplate[]
  /** Names shown first on the Templates tab. Null until one is picked. */
  favoriteAgentTemplates: string[] | null
  setFavoriteAgentTemplates: (names: string[]) => void
  setCustomAgentTemplates: (templates: CustomAgentTemplate[]) => void
  dashboardWidgets: string[]
  setDashboardWidgets: (widgets: string[]) => void
  // Saved width overrides, keyed by widget id. Widgets missing from the
  // map use widgetDefaultSize. Kept separate from dashboardWidgets so a
  // hidden widget remembers its width when toggled back on.
  dashboardWidgetSizes: Record<string, DashboardWidgetSize>
  setDashboardWidgetSizes: (sizes: Record<string, DashboardWidgetSize>) => void
  gmailUnreadAtTop: boolean
  setGmailUnreadAtTop: (v: boolean) => void
  enterpriseUser: EnterpriseUser | null
  instanceMode: InstanceMode
  setInstanceMode: (mode: InstanceMode) => void
  orgName: string
  setOrgName: (name: string) => void
  teamAccentColor: string
  setTeamAccentColor: (color: string) => void
  displayOsName: () => string
  hydrateFromServer: () => Promise<void>
  // Appearance settings
  sidebarPosition: SidebarPosition
  setSidebarPosition: (v: SidebarPosition) => void
  compactMode: boolean
  setCompactMode: (v: boolean) => void
  fontSize: FontSize
  setFontSize: (v: FontSize) => void
  iconStyle: IconStyle
  setIconStyle: (v: IconStyle) => void
  cardStyle: CardStyle
  setCardStyle: (v: CardStyle) => void
  dashboardLayout: DashboardLayout
  setDashboardLayout: (v: DashboardLayout) => void
  statusDotStyle: StatusDotStyle
  setStatusDotStyle: (v: StatusDotStyle) => void
  greetingStyle: GreetingStyle
  setGreetingStyle: (v: GreetingStyle) => void
  showBudgetCaps: boolean
  setShowBudgetCaps: (v: boolean) => void
  // Cross-route chat prefill. Set by "What's Next" action buttons on
  // completed agent cards; cleared by ChatPanel after consuming.
  chatPrefill: string | null
  setChatPrefill: (v: string | null) => void
  // Optimistic pending-spec queue. FilePreviewPane pushes a row here
  // when the user clicks "Make spec" so the Specs page can render a
  // skeleton immediately instead of waiting on AC generation.
  pendingSpecs: Record<string, PendingSpec>
  addPendingSpec: (spec: PendingSpec) => void
  updatePendingSpec: (tempId: string, patch: Partial<PendingSpec>) => void
  removePendingSpec: (tempId: string) => void
}

// Keys used to cache user state in localStorage for fast first paint.
// These are a cache only. The server is the source of truth.
const LS_KEYS = {
  onboarded: 'myos-onboarded',
  darkMode: 'myos-dark-mode',
  accentColor: 'myos-accent-color',
  osName: 'myos-os-name',
  instanceName: 'myos-instance-name',
  defaultChatModel: 'myos-default-chat-model',
  sideBySideEnabled: 'myos-side-by-side-enabled',
  tourComplete: 'myos-tour-complete',
  enterpriseEnabled: 'myos-enterprise-enabled',
  activeRepoPath: 'myos-active-repo-path',
  whatsNewLastSeen: 'myos-whats-new-last-seen',
  agentsLastViewed: 'myos-agents-last-viewed',
  gmailUnreadAtTop: 'myos-gmail-unread-at-top',
  customAgentTemplates: 'myos-custom-templates',
  favoriteAgentTemplates: 'myos-favorite-templates',
  dashboardWidgets: 'myos-dashboard-widgets',
  dashboardWidgetSizes: 'myos-dashboard-widget-sizes',
  chatOpen: 'myos-chat-open',
  chatWidth: 'myos-chat-width',
  sidebarWidth: 'myos-sidebar-width',
  featureOrder: 'myos-feature-order',
  navOrder: 'myos-nav-order',
  coreNavOrder: 'myos-core-nav-order',
  mobileNavPins: 'myos-mobile-nav-pins',
  sidebarPosition: 'myos-sidebar-position',
  compactMode: 'myos-compact-mode',
  fontSize: 'myos-font-size',
  iconStyle: 'myos-icon-style',
  cardStyle: 'myos-card-style',
  dashboardLayout: 'myos-dashboard-layout',
  statusDotStyle: 'myos-status-dot-style',
  greetingStyle: 'myos-greeting-style',
  showBudgetCaps: 'myos-show-budget-caps',
  instanceMode: 'myos-instance-mode',
  orgName: 'myos-org-name',
  teamAccentColor: 'myos-team-accent-color',
} as const

// Short timeouts used during app hydration. A slow or unresponsive backend
// should not pin the loading screen for 30 s: fall back to localStorage
// values quickly and let the server catch up in the background.
export const HYDRATION_SETTINGS_TIMEOUT_MS = 5000
export const HYDRATION_ENTERPRISE_TIMEOUT_MS = 5000

// →2687: when the first settings fetch fails or times out, keep asking the
// server in the background with growing delays instead of giving up. Without
// this, a cold or busy backend that misses the 5s window leaves the wizard
// decision to localStorage alone, which says onboarded=false in a fresh
// browser profile, trapping an already set up user behind the welcome wizard
// until a lucky reload. After the last entry the delay stays at the cap.
export const HYDRATION_RETRY_DELAYS_MS = [2000, 4000, 8000, 16000, 30000]

let hydrationRetryTimer: ReturnType<typeof setTimeout> | null = null
let hydrationRetryAttempt = 0
let enterpriseToggleSeq = 0

function scheduleHydrationRetry(run: () => void): void {
  // One pending retry at a time. A second failed hydration call (e.g. React
  // StrictMode double-running the boot effect) must not stack timers.
  if (hydrationRetryTimer !== null) return
  const delay =
    HYDRATION_RETRY_DELAYS_MS[
      Math.min(hydrationRetryAttempt, HYDRATION_RETRY_DELAYS_MS.length - 1)
    ] ?? 30000
  hydrationRetryAttempt += 1
  hydrationRetryTimer = setTimeout(() => {
    hydrationRetryTimer = null
    run()
  }, delay)
}

// Clears any pending settings retry and resets the backoff. Called by the
// store when the server finally answers, and exported so tests can keep
// timers from leaking between cases.
export function cancelHydrationRetry(): void {
  if (hydrationRetryTimer !== null) {
    clearTimeout(hydrationRetryTimer)
    hydrationRetryTimer = null
  }
  hydrationRetryAttempt = 0
}

// Chat panel resize bounds.
// MIN keeps the chat usable (message list still readable, input still wide
// enough to type a sentence). MAX reserves room for the sidebar (224px)
// plus a sliver of main content so nothing gets hidden behind the chat.
const CHAT_WIDTH_MIN = 280
const CHAT_WIDTH_RESERVED_FOR_REST = 320

const SIDEBAR_WIDTH_DEFAULT = 224
const SIDEBAR_WIDTH_MIN = 200
const SIDEBAR_WIDTH_MAX = 400

function clampSidebarWidth(width: number): number {
  return Math.max(SIDEBAR_WIDTH_MIN, Math.min(SIDEBAR_WIDTH_MAX, Math.round(width)))
}

function clampChatWidth(width: number, viewportWidth: number): number {
  const ceiling = Math.max(CHAT_WIDTH_MIN, viewportWidth - CHAT_WIDTH_RESERVED_FOR_REST)
  return Math.max(CHAT_WIDTH_MIN, Math.min(ceiling, Math.round(width)))
}

// Safe localStorage wrappers. Guard against non-browser environments (tests)
// and enforce complete localStorage isolation while Demo Mode is active.
function lsGet(key: string): string | null {
  if (isDemoMode()) return null
  try {
    if (typeof localStorage === 'undefined') return null
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function lsSet(key: string, value: string): void {
  if (isDemoMode()) return
  try {
    if (typeof localStorage === 'undefined') return
    localStorage.setItem(key, value)
  } catch {
    // ignore quota or access errors
  }
}

function lsRemove(key: string): void {
  if (isDemoMode()) return
  try {
    if (typeof localStorage === 'undefined') return
    localStorage.removeItem(key)
  } catch {
    // ignore storage access errors
  }
}

export function notifySettingsSaveError(): void {
  useNotificationStore.getState().addPersistentToast({
    id: `settings-save-error-${Date.now()}`,
    type: 'error',
    title: "Couldn't save",
    body: "Couldn't save your settings change. Check that the app is running and try again.",
  })
}

// Fire and forget server patch. We never want to throw from a setter.
function patchServer(body: Record<string, unknown>): void {
  api.patch('/settings', body)?.catch(() => {
    notifySettingsSaveError()
  })
}

// Translate between UI model key ("claude") and server model string ("@claude").
function modelKeyToServer(key: string): string {
  return key.startsWith('@') ? key : `@${key}`
}
function serverModelToKey(server: string): string {
  return server.startsWith('@') ? server.slice(1) : server
}

// Side chat panel starts closed by default so first login opens the Dashboard
// full-width and uncluttered. Users who open it keep their saved preference.
export function readInitialChatOpen(): boolean {
  return lsGet(LS_KEYS.chatOpen) === 'true'
}

// Read the persisted chat width. If nothing is stored, default to about
// a third of the current viewport so the chat feels right on first open.
// We still clamp to the live bounds so a stale localStorage value from an
// older device cannot leave the chat larger than today's viewport.
function readInitialChatWidth(): number {
  const viewport = typeof window !== 'undefined' ? window.innerWidth : 1200
  const raw = lsGet(LS_KEYS.chatWidth)
  if (raw) {
    const parsed = Number(raw)
    if (Number.isFinite(parsed) && parsed > 0) {
      return clampChatWidth(parsed, viewport)
    }
  }
  return clampChatWidth(Math.floor(viewport / 3), viewport)
}
function readInitialSidebarWidth(): number {
  const raw = lsGet(LS_KEYS.sidebarWidth)
  if (raw) {
    const parsed = Number(raw)
    if (Number.isFinite(parsed) && parsed > 0) {
      return clampSidebarWidth(parsed)
    }
  }
  return SIDEBAR_WIDTH_DEFAULT
}


const initialOnboarded = lsGet(LS_KEYS.onboarded) === 'true'
// Dark is the intentional product default when no preference is stored.
const initialDarkMode = lsGet(LS_KEYS.darkMode) !== 'false'
const initialAccentColor = (lsGet(LS_KEYS.accentColor) as AccentColor) || 'blue'
const initialOsName = lsGet(LS_KEYS.osName) || 'yourOS'
const initialInstanceName = lsGet(LS_KEYS.instanceName) || 'yourOS'
const initialDefaultChatModel = lsGet(LS_KEYS.defaultChatModel) || 'claude'
const initialSideBySideEnabled = lsGet(LS_KEYS.sideBySideEnabled) === 'true'
const initialTourComplete = lsGet(LS_KEYS.tourComplete) === 'true'
const initialEnterpriseEnabled = lsGet(LS_KEYS.enterpriseEnabled) === 'true'
const initialActiveRepoPath = lsGet(LS_KEYS.activeRepoPath) || null
const initialWhatsNewLastSeen = lsGet(LS_KEYS.whatsNewLastSeen) || ''
const initialAgentsLastViewed = lsGet(LS_KEYS.agentsLastViewed) || ''
const initialGmailUnreadAtTop = lsGet(LS_KEYS.gmailUnreadAtTop) !== 'false'
const initialSidebarPosition = (lsGet(LS_KEYS.sidebarPosition) as SidebarPosition) || 'left'
const initialCompactMode = lsGet(LS_KEYS.compactMode) === 'true'
const initialFontSize = (lsGet(LS_KEYS.fontSize) as FontSize) || 'medium'
const initialIconStyle = (lsGet(LS_KEYS.iconStyle) as IconStyle) || 'filled'
const initialCardStyle = (lsGet(LS_KEYS.cardStyle) as CardStyle) || 'glass'
const initialDashboardLayout = (lsGet(LS_KEYS.dashboardLayout) as DashboardLayout) || 'full'
const initialStatusDotStyle = (lsGet(LS_KEYS.statusDotStyle) as StatusDotStyle) || 'dots'
const initialGreetingStyle = (lsGet(LS_KEYS.greetingStyle) as GreetingStyle) || 'time'
const initialShowBudgetCaps = lsGet(LS_KEYS.showBudgetCaps) === 'true'
const initialInstanceMode = (lsGet(LS_KEYS.instanceMode) as InstanceMode) || 'personal'
const initialOrgName = lsGet(LS_KEYS.orgName) || ''
const initialTeamAccentColor = lsGet(LS_KEYS.teamAccentColor) || '#6366f1'

function readInitialFavoriteTemplates(): string[] | null {
  try {
    const parsed = JSON.parse(lsGet(LS_KEYS.favoriteAgentTemplates) ?? 'null')
    return Array.isArray(parsed) ? parsed.filter((n): n is string => typeof n === 'string') : null
  } catch {
    return null
  }
}

function readInitialCustomTemplates(): CustomAgentTemplate[] {
  const raw = lsGet(LS_KEYS.customAgentTemplates)
  if (!raw) return []
  try {
    const parsed = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return []
  }
}
const initialCustomAgentTemplates = readInitialCustomTemplates()

// One-shot migration: rename old widget ids and strip removed ones so
// saved localStorage state stays valid after widget changes.
// - "morning_briefing" -> "briefing" (time-of-day restriction removed)
// - "ostk_files" is removed entirely from the widget set
// - "blockers_widget" is removed entirely (→2924: its fetch flooded the
//   task list with duplicate [Blocker] tasks on every Dashboard mount)
function migrateBriefingWidgetId(ids: string[]): string[] {
  const out: string[] = []
  for (const id of ids) {
    if (id === 'ostk_files' || id === 'day_summary' || id === 'blockers_widget' || id === 'adventure') continue // removed widget, drop it
    const mapped = id === 'morning_briefing' ? 'briefing' : id
    if (!out.includes(mapped)) out.push(mapped)
  }
  return out
}

export function readInitialDashboardWidgets(): string[] {
  const raw = lsGet(LS_KEYS.dashboardWidgets)
  // Brand-new user, nothing saved yet: start calm (G4). Once they save any
  // dashboard (including via Customize), their own set is honored below.
  if (!raw) return [...FIRST_RUN_DASHBOARD_WIDGETS]
  try {
    const parsed = JSON.parse(raw)
    if (Array.isArray(parsed) && parsed.every((x) => typeof x === 'string')) {
      return migrateBriefingWidgetId(parsed as string[])
    }
    return [...DEFAULT_DASHBOARD_WIDGETS]
  } catch {
    return [...DEFAULT_DASHBOARD_WIDGETS]
  }
}
const initialDashboardWidgets = readInitialDashboardWidgets()

// Keep only well-formed entries: ids mapped to 'half' or 'full'. Anything
// else (junk values, arrays, primitives) is dropped so a bad saved blob
// can never distort the layout; unknown widgets simply fall back to
// their default width.
function sanitizeWidgetSizes(raw: unknown): Record<string, DashboardWidgetSize> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const out: Record<string, DashboardWidgetSize> = {}
  for (const [id, size] of Object.entries(raw as Record<string, unknown>)) {
    if (size === 'half' || size === 'full') out[id] = size
  }
  return out
}

export function readInitialDashboardWidgetSizes(): Record<string, DashboardWidgetSize> {
  const raw = lsGet(LS_KEYS.dashboardWidgetSizes)
  if (!raw) return {}
  try {
    return sanitizeWidgetSizes(JSON.parse(raw))
  } catch {
    return {}
  }
}
const initialDashboardWidgetSizes = readInitialDashboardWidgetSizes()

// One-time migration: rename legacy 'Recall' feature toggle/order entries to 'ChatHistory'.
function migrateFeatureOrderList(order: string[]): { next: string[]; changed: boolean } {
  let changed = false
  const next: string[] = []
  for (const label of order) {
    if (typeof label !== 'string') continue
    const mapped = label === 'Recall' ? 'ChatHistory' : label
    if (mapped !== label) changed = true
    if (!next.includes(mapped)) {
      next.push(mapped)
    } else {
      changed = true
    }
  }
  return { next, changed }
}

function migrateFeatureToggleList(features: FeatureToggle[]): FeatureToggle[] {
  const recallEntry = features.find((f) => f.label === 'Recall')
  if (!recallEntry) return features
  const hasChatHistory = features.some((f) => f.label === 'ChatHistory')
  const out: FeatureToggle[] = []
  for (const f of features) {
    if (f.label === 'Recall') {
      if (!hasChatHistory) {
        out.push({ label: 'ChatHistory', enabled: f.enabled })
      }
      continue
    }
    out.push(f)
  }
  return out
}

export function applyFeatureOrder(features: FeatureToggle[]): FeatureToggle[] {
  const normalized = migrateFeatureToggleList(features)
  const raw = lsGet(LS_KEYS.featureOrder)
  if (!raw) return normalized
  try {
    const order: string[] = JSON.parse(raw)
    if (!Array.isArray(order)) return normalized
    const { next: migratedOrder, changed } = migrateFeatureOrderList(order)
    if (changed) {
      lsSet(LS_KEYS.featureOrder, JSON.stringify(migratedOrder))
    }
    const byLabel = new Map(normalized.map((f) => [f.label, f]))
    const result: FeatureToggle[] = []
    for (const label of migratedOrder) {
      const f = byLabel.get(label)
      if (f) {
        result.push(f)
        byLabel.delete(label)
      }
    }
    // Append any new features not in the saved order
    for (const f of byLabel.values()) result.push(f)
    return result
  } catch {
    return normalized
  }
}

export const DEFAULT_MOBILE_NAV_PINS = ['chat', 'agents', 'tasks', 'settings', 'more']

function migrateMobileNavPins(pins: string[]): { next: string[]; changed: boolean } {
  let changed = false
  const next: string[] = []
  for (const id of pins) {
    const mapped = id === 'recall' ? 'chat' : id
    if (mapped !== id) changed = true
    if (!next.includes(mapped)) {
      next.push(mapped)
    } else {
      changed = true
    }
    if (next.length >= 5) break
  }
  if (next.length !== pins.length) changed = true
  return { next, changed }
}

export function readInitialMobileNavPins(): string[] {
  const raw = lsGet(LS_KEYS.mobileNavPins)
  if (!raw) return DEFAULT_MOBILE_NAV_PINS
  try {
    const parsed = JSON.parse(raw)
    if (Array.isArray(parsed) && parsed.every((x) => typeof x === 'string') && parsed.length >= 1) {
      const { next, changed } = migrateMobileNavPins(parsed)
      if (changed) {
        lsSet(LS_KEYS.mobileNavPins, JSON.stringify(next))
      }
      return next.length >= 1 ? next : DEFAULT_MOBILE_NAV_PINS
    }
    return DEFAULT_MOBILE_NAV_PINS
  } catch {
    return DEFAULT_MOBILE_NAV_PINS
  }
}
const initialMobileNavPins = readInitialMobileNavPins()

export const DEFAULT_CORE_NAV_ORDER = ['/', '/chat', '/specs', '/tasks', '/agents'] as const
const CORE_NAV_ROUTE_SET = new Set<string>(DEFAULT_CORE_NAV_ORDER)

export function sanitizeCoreNavOrder(order: unknown): string[] {
  const result: string[] = []
  if (Array.isArray(order)) {
    for (const entry of order) {
      if (typeof entry === 'string' && CORE_NAV_ROUTE_SET.has(entry) && !result.includes(entry)) {
        result.push(entry)
      }
    }
  }
  for (const route of DEFAULT_CORE_NAV_ORDER) {
    if (!result.includes(route)) {
      result.push(route)
    }
  }
  return result
}

export function getDefaultLandingRoute(order: string[]): string {
  const sanitized = sanitizeCoreNavOrder(order)
  return sanitized[0] || '/'
}

export function readInitialCoreNavOrder(): string[] {
  const raw = lsGet(LS_KEYS.coreNavOrder)
  if (!raw) return [...DEFAULT_CORE_NAV_ORDER]
  try {
    return sanitizeCoreNavOrder(JSON.parse(raw))
  } catch {
    return [...DEFAULT_CORE_NAV_ORDER]
  }
}
const initialCoreNavOrder = readInitialCoreNavOrder()

function readInitialNavOrder(): string[] {
  const raw = lsGet(LS_KEYS.navOrder)
  if (!raw) return []
  try {
    const parsed = JSON.parse(raw)
    if (Array.isArray(parsed) && parsed.every((x) => typeof x === 'string')) return parsed
    return []
  } catch {
    return []
  }
}
const initialNavOrder = readInitialNavOrder()

export const useAppStore = create<AppState>((set, get) => ({
  hydrated: false,
  onboarded: initialOnboarded,
  setOnboarded: (onboarded) => {
    lsSet(LS_KEYS.onboarded, String(onboarded))
    set({ onboarded })
    patchServer({ onboarded })
  },
  chatOpen: readInitialChatOpen(),
  toggleChat: () => {
    const next = !get().chatOpen
    lsSet(LS_KEYS.chatOpen, String(next))
    set({ chatOpen: next })
  },
  setChatOpen: (chatOpen) => {
    lsSet(LS_KEYS.chatOpen, String(chatOpen))
    set({ chatOpen })
  },
  chatWidth: readInitialChatWidth(),
  setChatWidth: (chatWidth) => {
    const viewport = typeof window !== 'undefined' ? window.innerWidth : 1200
    const clamped = clampChatWidth(chatWidth, viewport)
    lsSet(LS_KEYS.chatWidth, String(clamped))
    set({ chatWidth: clamped })
  },
  chatStepsWideOverride: null,
  setChatStepsWideOverride: (chatStepsWideOverride) => set({ chatStepsWideOverride }),
  isResizing: false,
  setIsResizing: (isResizing) => set({ isResizing }),
  sidebarWidth: readInitialSidebarWidth(),
  setSidebarWidth: (sidebarWidth) => {
    const clamped = clampSidebarWidth(sidebarWidth)
    lsSet(LS_KEYS.sidebarWidth, String(clamped))
    set({ sidebarWidth: clamped })
  },
  isSidebarResizing: false,
  setIsSidebarResizing: (isSidebarResizing) => set({ isSidebarResizing }),
  osName: initialOsName,
  setOsName: (osName) => {
    lsSet(LS_KEYS.osName, osName)
    set({ osName })
    patchServer({ os_name: osName })
  },
  instanceName: initialInstanceName,
  setInstanceName: (instanceName) => {
    lsSet(LS_KEYS.instanceName, instanceName)
    set({ instanceName })
    patchServer({ instance_name: instanceName })
  },
  darkMode: initialDarkMode,
  toggleDarkMode: () => {
    const next = !get().darkMode
    lsSet(LS_KEYS.darkMode, String(next))
    set({ darkMode: next })
    patchServer({ dark_mode: next })
  },
  accentColor: initialAccentColor,
  setAccentColor: (accentColor) => {
    lsSet(LS_KEYS.accentColor, accentColor)
    set({ accentColor })
    patchServer({ accent_color: accentColor })
  },
  features: applyFeatureOrder(DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f }))),
  setFeatures: (features) => {
    lsSet(LS_KEYS.featureOrder, JSON.stringify(features.map((f) => f.label)))
    set({ features })
  },
  // One-click hide from the sidebar x (→2883). Persists the full features
  // object, the same shape the Settings Features card saves. A label with
  // no entry yet is appended as switched off instead of being ignored (→2885).
  hideFeature: (label) => {
    const features = withFeatureEnabled(get().features, label, false)
    get().setFeatures(features)
    const featuresObj: Record<string, boolean> = {}
    features.forEach((f) => { featuresObj[f.label] = f.enabled })
    patchServer({ features: featuresObj })
  },
  // One-click restore from the sidebar's Hidden items row (→2886). Mirrors
  // hideFeature: switch the feature back on, append if missing, persist the
  // same full features object.
  showFeature: (label) => {
    const features = withFeatureEnabled(get().features, label, true)
    get().setFeatures(features)
    const featuresObj: Record<string, boolean> = {}
    features.forEach((f) => { featuresObj[f.label] = f.enabled })
    patchServer({ features: featuresObj })
  },
  navOrder: initialNavOrder,
  setNavOrder: (navOrder) => {
    lsSet(LS_KEYS.navOrder, JSON.stringify(navOrder))
    set({ navOrder })
  },
  coreNavOrder: initialCoreNavOrder,
  setCoreNavOrder: (order) => {
    const sanitized = sanitizeCoreNavOrder(order)
    lsSet(LS_KEYS.coreNavOrder, JSON.stringify(sanitized))
    set({ coreNavOrder: sanitized })
  },
  reorderCoreNav: (fromRoute, toRoute) => {
    if (fromRoute === toRoute) return
    const current = sanitizeCoreNavOrder(get().coreNavOrder)
    const fromIndex = current.indexOf(fromRoute)
    const toIndex = current.indexOf(toRoute)
    if (fromIndex === -1 || toIndex === -1) return
    const next = [...current]
    const [moved] = next.splice(fromIndex, 1)
    next.splice(toIndex, 0, moved)
    const sanitized = sanitizeCoreNavOrder(next)
    lsSet(LS_KEYS.coreNavOrder, JSON.stringify(sanitized))
    set({ coreNavOrder: sanitized })
  },
  mobileNavPins: initialMobileNavPins,
  setMobileNavPins: (mobileNavPins) => {
    lsSet(LS_KEYS.mobileNavPins, JSON.stringify(mobileNavPins))
    set({ mobileNavPins })
  },
  isFeatureEnabled: (label: string) => {
    const feature = get().features.find((f) => f.label === label)
    return feature ? feature.enabled : true
  },
  defaultChatModel: initialDefaultChatModel,
  setDefaultChatModel: (defaultChatModel) => {
    lsSet(LS_KEYS.defaultChatModel, defaultChatModel)
    set({ defaultChatModel })
    patchServer({ default_model: modelKeyToServer(defaultChatModel) })
  },
  sideBySideEnabled: initialSideBySideEnabled,
  setSideBySideEnabled: (sideBySideEnabled) => {
    lsSet(LS_KEYS.sideBySideEnabled, String(sideBySideEnabled))
    set({ sideBySideEnabled })
    patchServer({ side_by_side_enabled: sideBySideEnabled })
  },
  commandPaletteOpen: false,
  setCommandPaletteOpen: (commandPaletteOpen) => set({ commandPaletteOpen }),
  toggleCommandPalette: () => set((s) => ({ commandPaletteOpen: !s.commandPaletteOpen })),
  showTour: false,
  setShowTour: (showTour) => set({ showTour }),
  tourComplete: initialTourComplete,
  setTourComplete: (tourComplete) => {
    lsSet(LS_KEYS.tourComplete, String(tourComplete))
    set({ tourComplete })
    patchServer({ tour_complete: tourComplete })
  },
  enterpriseEnabled: initialEnterpriseEnabled,
  enterpriseSaving: false,
  enterpriseRuntimeReady: initialEnterpriseEnabled,
  setEnterpriseEnabled: async (enterpriseEnabled) => {
    const state = get()
    if (state.enterpriseSaving) return
    const previousEnabled = state.enterpriseEnabled
    const previousReady = state.enterpriseRuntimeReady
    const previousUser = state.enterpriseUser
    const seq = ++enterpriseToggleSeq

    lsSet(LS_KEYS.enterpriseEnabled, String(enterpriseEnabled))
    if (enterpriseEnabled) {
      set({
        enterpriseEnabled: true,
        enterpriseSaving: true,
        enterpriseRuntimeReady: false,
      })
    } else {
      set({
        enterpriseEnabled: false,
        enterpriseSaving: true,
        enterpriseRuntimeReady: false,
        enterpriseUser: null,
      })
    }

    try {
      await Promise.resolve(api.patch('/settings', { enterprise_enabled: enterpriseEnabled }))
      if (seq !== enterpriseToggleSeq) return
      set({
        enterpriseSaving: false,
        enterpriseRuntimeReady: enterpriseEnabled,
      })
    } catch {
      if (seq !== enterpriseToggleSeq) return
      lsSet(LS_KEYS.enterpriseEnabled, String(previousEnabled))
      set({
        enterpriseEnabled: previousEnabled,
        enterpriseSaving: false,
        enterpriseRuntimeReady: previousReady,
        enterpriseUser: enterpriseEnabled ? get().enterpriseUser : previousUser,
      })
      notifySettingsSaveError()
    }
  },
  activeRepoPath: initialActiveRepoPath,
  setActiveRepoPath: (activeRepoPath) => {
    if (activeRepoPath) {
      lsSet(LS_KEYS.activeRepoPath, activeRepoPath)
    } else {
      lsRemove(LS_KEYS.activeRepoPath)
    }
    set({ activeRepoPath })
  },
  loadSettings: async () => {
    await get().hydrateFromServer()
  },
  whatsNewLastSeen: initialWhatsNewLastSeen,
  setWhatsNewLastSeen: (whatsNewLastSeen) => {
    lsSet(LS_KEYS.whatsNewLastSeen, whatsNewLastSeen)
    set({ whatsNewLastSeen })
    patchServer({ whats_new_last_seen: whatsNewLastSeen })
  },
  agentsLastViewed: initialAgentsLastViewed,
  setAgentsLastViewed: (agentsLastViewed) => {
    lsSet(LS_KEYS.agentsLastViewed, agentsLastViewed)
    set({ agentsLastViewed })
    patchServer({ agents_last_viewed: agentsLastViewed })
  },
  favoriteAgentTemplates: readInitialFavoriteTemplates(),
  setFavoriteAgentTemplates: (favoriteAgentTemplates) => {
    lsSet(LS_KEYS.favoriteAgentTemplates, JSON.stringify(favoriteAgentTemplates))
    set({ favoriteAgentTemplates })
    patchServer({ favorite_agent_templates: favoriteAgentTemplates })
  },
  customAgentTemplates: initialCustomAgentTemplates,
  setCustomAgentTemplates: (customAgentTemplates) => {
    lsSet(LS_KEYS.customAgentTemplates, JSON.stringify(customAgentTemplates))
    set({ customAgentTemplates })
    patchServer({ custom_agent_templates: customAgentTemplates })
  },
  dashboardWidgets: initialDashboardWidgets,
  setDashboardWidgets: (dashboardWidgets) => {
    lsSet(LS_KEYS.dashboardWidgets, JSON.stringify(dashboardWidgets))
    set({ dashboardWidgets })
    patchServer({ dashboard_widgets: dashboardWidgets })
  },
  dashboardWidgetSizes: initialDashboardWidgetSizes,
  setDashboardWidgetSizes: (dashboardWidgetSizes) => {
    lsSet(LS_KEYS.dashboardWidgetSizes, JSON.stringify(dashboardWidgetSizes))
    set({ dashboardWidgetSizes })
    patchServer({ dashboard_widget_sizes: dashboardWidgetSizes })
  },
  gmailUnreadAtTop: initialGmailUnreadAtTop,
  setGmailUnreadAtTop: (v) => {
    lsSet(LS_KEYS.gmailUnreadAtTop, String(v))
    set({ gmailUnreadAtTop: v })
    patchServer({ gmail_unread_at_top: v })
  },
  // Appearance settings
  sidebarPosition: initialSidebarPosition,
  setSidebarPosition: (sidebarPosition) => {
    lsSet(LS_KEYS.sidebarPosition, sidebarPosition)
    set({ sidebarPosition })
    patchServer({ sidebar_position: sidebarPosition })
  },
  compactMode: initialCompactMode,
  setCompactMode: (compactMode) => {
    lsSet(LS_KEYS.compactMode, String(compactMode))
    set({ compactMode })
    patchServer({ compact_mode: compactMode })
  },
  fontSize: initialFontSize,
  setFontSize: (fontSize) => {
    lsSet(LS_KEYS.fontSize, fontSize)
    set({ fontSize })
    patchServer({ font_size: fontSize })
  },
  iconStyle: initialIconStyle,
  setIconStyle: (iconStyle) => {
    lsSet(LS_KEYS.iconStyle, iconStyle)
    set({ iconStyle })
    patchServer({ icon_style: iconStyle })
  },
  cardStyle: initialCardStyle,
  setCardStyle: (cardStyle) => {
    lsSet(LS_KEYS.cardStyle, cardStyle)
    set({ cardStyle })
    patchServer({ card_style: cardStyle })
  },
  dashboardLayout: initialDashboardLayout,
  setDashboardLayout: (dashboardLayout) => {
    lsSet(LS_KEYS.dashboardLayout, dashboardLayout)
    set({ dashboardLayout })
    patchServer({ dashboard_layout: dashboardLayout })
  },
  statusDotStyle: initialStatusDotStyle,
  setStatusDotStyle: (statusDotStyle) => {
    lsSet(LS_KEYS.statusDotStyle, statusDotStyle)
    set({ statusDotStyle })
    patchServer({ status_dot_style: statusDotStyle })
  },
  greetingStyle: initialGreetingStyle,
  setGreetingStyle: (greetingStyle) => {
    lsSet(LS_KEYS.greetingStyle, greetingStyle)
    set({ greetingStyle })
    patchServer({ greeting_style: greetingStyle })
  },
  showBudgetCaps: initialShowBudgetCaps,
  setShowBudgetCaps: (showBudgetCaps) => {
    lsSet(LS_KEYS.showBudgetCaps, String(showBudgetCaps))
    set({ showBudgetCaps })
    patchServer({ show_budget_caps: showBudgetCaps })
  },
  chatPrefill: null,
  setChatPrefill: (chatPrefill) => set({ chatPrefill }),
  // Optimistic pending-spec queue. Session-only, never persisted.
  pendingSpecs: {},
  addPendingSpec: (spec) => {
    set((s) => ({
      pendingSpecs: { ...s.pendingSpecs, [spec.tempId]: spec },
    }))
  },
  updatePendingSpec: (tempId, patch) => {
    set((s) => {
      const existing = s.pendingSpecs[tempId]
      if (!existing) return s
      return {
        pendingSpecs: {
          ...s.pendingSpecs,
          [tempId]: { ...existing, ...patch },
        },
      }
    })
  },
  removePendingSpec: (tempId) => {
    set((s) => {
      if (!s.pendingSpecs[tempId]) return s
      const next = { ...s.pendingSpecs }
      delete next[tempId]
      return { pendingSpecs: next }
    })
  },
  enterpriseUser: null,
  instanceMode: initialInstanceMode,
  setInstanceMode: (instanceMode) => {
    if (!TEAM_MODE_VISIBLE && instanceMode === 'team') return
    lsSet(LS_KEYS.instanceMode, instanceMode)
    set({ instanceMode })
    patchServer({ instance_mode: instanceMode })
  },
  orgName: initialOrgName,
  setOrgName: (orgName) => {
    lsSet(LS_KEYS.orgName, orgName)
    set({ orgName })
  },
  teamAccentColor: initialTeamAccentColor,
  setTeamAccentColor: (teamAccentColor) => {
    lsSet(LS_KEYS.teamAccentColor, teamAccentColor)
    set({ teamAccentColor })
  },
  displayOsName: () => {
    const s = get()
    if (s.instanceMode === 'team' && s.orgName) {
      return s.orgName + ' OS'
    }
    return s.osName
  },
  hydrateFromServer: async () => {
    // Calls scheduled by the retry timer (attempt > 0) land after the app
    // has already decided what to show from local values. Their answer may
    // raise onboarded (dismissing the wizard) but must never lower it, see
    // ignoreServerReset below.
    const isRetry = hydrationRetryAttempt > 0
    // →2777: snapshot before the request so a reply that raced a user edit
    // can be detected. On a busy backend this fetch (or a →2687 retry) can
    // resolve seconds after the user renamed their OS; applying the stale
    // reply reverts the input and the next blur/Enter save then writes the
    // reverted name to disk.
    const osNameAtFetchStart = get().osName
    // →2777: the moment this fetch left. The write barrier compares it
    // against settings saves still on the wire when the reply lands.
    const fetchStartedAt = Date.now()
    let server: Record<string, unknown> = {}
    try {
      server = await api.get<Record<string, unknown>>('/settings', { timeoutMs: HYDRATION_SETTINGS_TIMEOUT_MS })
    } catch (e) {
      console.error('settings hydration failed:', e)
      set({ hydrated: true })
      // →2687: fall back to localStorage for now, but keep asking the
      // server in the background. The moment a retry lands, the answer is
      // applied and App.tsx re-renders: a user the server knows is already
      // onboarded gets the wizard dismissed without touching reload.
      scheduleHydrationRetry(() => { void get().hydrateFromServer() })
      return
    }
    cancelHydrationRetry()

    // →2687: a background retry answer must never pull a locally onboarded
    // user back under the wizard. Between the failed first fetch and this
    // late answer the user may have finished the wizard (the PATCH that
    // records it can have died in the same outage), and yanking a working
    // session back into the wizard is the exact trap the retry exists to
    // remove. We also do not push the local value back: a genuine admin
    // reset still applies on the next full page load.
    const state = get()
    const ignoreServerReset = isRetry && state.onboarded && server.onboarded === false

    // Fresh-start sweep: when the server reports onboarded=false, any
    // localStorage flag carrying the ``myos-ephemeral-`` prefix is
    // treated as throwaway state from a prior session and removed.
    // Layout (and therefore ReleaseNotesWatcher) only mounts once the
    // user passes the wizard, so clearing inside the watcher misses
    // the window. Clearing here, in the hydration pass that runs
    // BEFORE the wizard ever mounts, guarantees a clean slate: the
    // release-notes modal can re-celebrate the same spec, the
    // side-by-side toggle returns to the Solo default, the All-pill
    // pulse dedup is cleared, and any future ephemeral flag added
    // with this prefix auto-clears on reset without needing another
    // edit here.
    if (
      !isDemoMode() &&
      server.onboarded === false &&
      !ignoreServerReset &&
      !fetchedSettingsValueIsStale('onboarded', fetchStartedAt)
    ) {
      try {
        for (const key of Object.keys(window.localStorage)) {
          if (key.startsWith('myos-ephemeral-')) {
            window.localStorage.removeItem(key)
          }
        }
      } catch {
        // ignore storage errors, the in-memory state will still be
        // reset below via the normal hydration updates
      }
    }

    // For each field we care about: if the server has a value, it wins.
    // If the server is silent (null or undefined), keep the current local
    // value and write it back to the server so future loads have it. This
    // is a one time migration from localStorage to server storage.
    const updates: Partial<AppState> = {}
    const backfill: Record<string, unknown> = {}

    const hasValue = (v: unknown) => v !== undefined && v !== null

    // onboarded
    if (hasValue(server.onboarded)) {
      if (!fetchedSettingsValueIsStale('onboarded', fetchStartedAt)) {
        const v = Boolean(server.onboarded)
        if (!ignoreServerReset) {
          updates.onboarded = v
          lsSet(LS_KEYS.onboarded, String(v))
        }
      }
    } else if (state.onboarded && !fetchedSettingsValueIsStale('onboarded', fetchStartedAt)) {
      backfill.onboarded = state.onboarded
    }

    // os_name. Only apply the server's value if the user has not renamed
    // their OS while this request was in flight; the newer local value
    // wins and the user's own save (already on the wire) will bring the
    // server up to date (→2777).
    if (hasValue(server.os_name)) {
      if (state.osName === osNameAtFetchStart && !fetchedSettingsValueIsStale('os_name', fetchStartedAt)) {
        const v = String(server.os_name)
        updates.osName = v
        lsSet(LS_KEYS.osName, v)
      }
    } else if (state.osName && state.osName !== 'yourOS' && !fetchedSettingsValueIsStale('os_name', fetchStartedAt)) {
      backfill.os_name = state.osName
    }

    // instance_name. The user-picked name for this specific install.
    // Defaults to the product name ("yourOS") so every surface reads
    // correctly for a user who has not renamed their copy.
    if (hasValue(server.instance_name)) {
      if (!fetchedSettingsValueIsStale('instance_name', fetchStartedAt)) {
        const v = String(server.instance_name)
        updates.instanceName = v
        lsSet(LS_KEYS.instanceName, v)
      }
    } else if (state.instanceName && state.instanceName !== 'yourOS' && !fetchedSettingsValueIsStale('instance_name', fetchStartedAt)) {
      backfill.instance_name = state.instanceName
    }

    // instance_mode
    if (hasValue(server.instance_mode)) {
      if (!fetchedSettingsValueIsStale('instance_mode', fetchStartedAt)) {
        let v = String(server.instance_mode) as InstanceMode
        // When team mode is hidden, ignore a stale 'team' value from the
        // server. The user may have set it in a previous session before
        // the flag was turned off, but surfacing team UI would be wrong.
        if (!TEAM_MODE_VISIBLE && v === 'team') v = 'personal'
        updates.instanceMode = v
        lsSet(LS_KEYS.instanceMode, v)
      }
    } else if (state.instanceMode !== 'personal' && !fetchedSettingsValueIsStale('instance_mode', fetchStartedAt)) {
      backfill.instance_mode = state.instanceMode
    }

    // dark_mode
    if (hasValue(server.dark_mode)) {
      if (!fetchedSettingsValueIsStale('dark_mode', fetchStartedAt)) {
        const v = Boolean(server.dark_mode)
        updates.darkMode = v
        lsSet(LS_KEYS.darkMode, String(v))
      }
    } else if (!fetchedSettingsValueIsStale('dark_mode', fetchStartedAt)) {
      backfill.dark_mode = state.darkMode
    }

    // accent_color
    if (hasValue(server.accent_color)) {
      if (!fetchedSettingsValueIsStale('accent_color', fetchStartedAt)) {
        const v = server.accent_color as AccentColor
        updates.accentColor = v
        lsSet(LS_KEYS.accentColor, v)
      }
    } else if (state.accentColor && state.accentColor !== 'blue' && !fetchedSettingsValueIsStale('accent_color', fetchStartedAt)) {
      backfill.accent_color = state.accentColor
    }

    // default_model (server uses "@claude" form, store uses "claude")
    if (hasValue(server.default_model)) {
      if (!fetchedSettingsValueIsStale('default_model', fetchStartedAt)) {
        const v = serverModelToKey(String(server.default_model))
        updates.defaultChatModel = v
        lsSet(LS_KEYS.defaultChatModel, v)
      }
    } else if (state.defaultChatModel && state.defaultChatModel !== 'claude' && !fetchedSettingsValueIsStale('default_model', fetchStartedAt)) {
      backfill.default_model = modelKeyToServer(state.defaultChatModel)
    }

    // side_by_side_enabled
    if (hasValue(server.side_by_side_enabled)) {
      if (!fetchedSettingsValueIsStale('side_by_side_enabled', fetchStartedAt)) {
        const v = Boolean(server.side_by_side_enabled)
        updates.sideBySideEnabled = v
        lsSet(LS_KEYS.sideBySideEnabled, String(v))
      }
    } else if (state.sideBySideEnabled && !fetchedSettingsValueIsStale('side_by_side_enabled', fetchStartedAt)) {
      backfill.side_by_side_enabled = state.sideBySideEnabled
    }

    // tour_complete
    if (hasValue(server.tour_complete)) {
      if (!fetchedSettingsValueIsStale('tour_complete', fetchStartedAt)) {
        const v = Boolean(server.tour_complete)
        updates.tourComplete = v
        lsSet(LS_KEYS.tourComplete, String(v))
      }
    } else if (state.tourComplete && !fetchedSettingsValueIsStale('tour_complete', fetchStartedAt)) {
      backfill.tour_complete = state.tourComplete
    }

    // Clean up retired power-user localStorage cache key if present.
    lsRemove('myos-power-user-mode')

    // enterprise_enabled
    if (hasValue(server.enterprise_enabled)) {
      if (!fetchedSettingsValueIsStale('enterprise_enabled', fetchStartedAt)) {
        const v = Boolean(server.enterprise_enabled)
        updates.enterpriseEnabled = v
        updates.enterpriseRuntimeReady = v
        lsSet(LS_KEYS.enterpriseEnabled, String(v))
      }
    } else if (state.enterpriseEnabled && !fetchedSettingsValueIsStale('enterprise_enabled', fetchStartedAt)) {
      backfill.enterprise_enabled = state.enterpriseEnabled
    }

    // active_repo_path
    if (!fetchedSettingsValueIsStale('active_repo_path', fetchStartedAt)) {
      const nextActiveRepo =
        typeof server.active_repo_path === 'string' && server.active_repo_path.length > 0
          ? server.active_repo_path
          : null
      updates.activeRepoPath = nextActiveRepo
      if (nextActiveRepo) {
        lsSet(LS_KEYS.activeRepoPath, nextActiveRepo)
      } else {
        lsRemove(LS_KEYS.activeRepoPath)
      }
    }

    // whats_new_last_seen
    if (hasValue(server.whats_new_last_seen)) {
      if (!fetchedSettingsValueIsStale('whats_new_last_seen', fetchStartedAt)) {
        const v = String(server.whats_new_last_seen)
        updates.whatsNewLastSeen = v
        lsSet(LS_KEYS.whatsNewLastSeen, v)
      }
    } else if (state.whatsNewLastSeen && !fetchedSettingsValueIsStale('whats_new_last_seen', fetchStartedAt)) {
      backfill.whats_new_last_seen = state.whatsNewLastSeen
    }

    // gmail_unread_at_top
    if (hasValue(server.gmail_unread_at_top)) {
      if (!fetchedSettingsValueIsStale('gmail_unread_at_top', fetchStartedAt)) {
        const v = Boolean(server.gmail_unread_at_top)
        updates.gmailUnreadAtTop = v
        lsSet(LS_KEYS.gmailUnreadAtTop, String(v))
      }
    } else if (!fetchedSettingsValueIsStale('gmail_unread_at_top', fetchStartedAt)) {
      backfill.gmail_unread_at_top = state.gmailUnreadAtTop
    }

    // agents_last_viewed
    if (hasValue(server.agents_last_viewed)) {
      if (!fetchedSettingsValueIsStale('agents_last_viewed', fetchStartedAt)) {
        const v = String(server.agents_last_viewed)
        updates.agentsLastViewed = v
        lsSet(LS_KEYS.agentsLastViewed, v)
      }
    } else if (state.agentsLastViewed && !fetchedSettingsValueIsStale('agents_last_viewed', fetchStartedAt)) {
      backfill.agents_last_viewed = state.agentsLastViewed
    }

    // favorite_agent_templates
    if (Array.isArray(server.favorite_agent_templates) && !fetchedSettingsValueIsStale('favorite_agent_templates', fetchStartedAt)) {
      const names = (server.favorite_agent_templates as unknown[]).filter((n): n is string => typeof n === 'string')
      updates.favoriteAgentTemplates = names
      lsSet(LS_KEYS.favoriteAgentTemplates, JSON.stringify(names))
    }

    // custom_agent_templates
    if (hasValue(server.custom_agent_templates) && Array.isArray(server.custom_agent_templates)) {
      if (!fetchedSettingsValueIsStale('custom_agent_templates', fetchStartedAt)) {
        const v = server.custom_agent_templates as CustomAgentTemplate[]
        updates.customAgentTemplates = v
        lsSet(LS_KEYS.customAgentTemplates, JSON.stringify(v))
      }
    } else if (
      state.customAgentTemplates &&
      state.customAgentTemplates.length > 0 &&
      !fetchedSettingsValueIsStale('custom_agent_templates', fetchStartedAt)
    ) {
      backfill.custom_agent_templates = state.customAgentTemplates
    }

    // dashboard_widgets
    if (
      hasValue(server.dashboard_widgets) &&
      Array.isArray(server.dashboard_widgets) &&
      (server.dashboard_widgets as unknown[]).every((x) => typeof x === 'string')
    ) {
      if (!fetchedSettingsValueIsStale('dashboard_widgets', fetchStartedAt)) {
        const v = migrateBriefingWidgetId(server.dashboard_widgets as string[])
        updates.dashboardWidgets = v
        lsSet(LS_KEYS.dashboardWidgets, JSON.stringify(v))
      }
    } else if (!fetchedSettingsValueIsStale('dashboard_widgets', fetchStartedAt)) {
      backfill.dashboard_widgets = state.dashboardWidgets
    }

    // dashboard_widget_sizes (→2921). Same pattern as dashboard_widgets:
    // the server wins when it has a value; otherwise the local map is
    // written back so future loads have it. Invalid entries are dropped.
    if (
      hasValue(server.dashboard_widget_sizes) &&
      typeof server.dashboard_widget_sizes === 'object' &&
      !Array.isArray(server.dashboard_widget_sizes)
    ) {
      if (!fetchedSettingsValueIsStale('dashboard_widget_sizes', fetchStartedAt)) {
        const v = sanitizeWidgetSizes(server.dashboard_widget_sizes)
        updates.dashboardWidgetSizes = v
        lsSet(LS_KEYS.dashboardWidgetSizes, JSON.stringify(v))
      }
    } else if (
      Object.keys(state.dashboardWidgetSizes).length > 0 &&
      !fetchedSettingsValueIsStale('dashboard_widget_sizes', fetchStartedAt)
    ) {
      backfill.dashboard_widget_sizes = state.dashboardWidgetSizes
    }

    // Appearance settings hydration
    const appearanceFields: Array<{
      serverKey: string
      storeKey: keyof AppState
      lsKey: string
      defaultVal: string | boolean
    }> = [
      { serverKey: 'sidebar_position', storeKey: 'sidebarPosition', lsKey: LS_KEYS.sidebarPosition, defaultVal: 'left' },
      { serverKey: 'compact_mode', storeKey: 'compactMode', lsKey: LS_KEYS.compactMode, defaultVal: false },
      { serverKey: 'font_size', storeKey: 'fontSize', lsKey: LS_KEYS.fontSize, defaultVal: 'medium' },
      { serverKey: 'icon_style', storeKey: 'iconStyle', lsKey: LS_KEYS.iconStyle, defaultVal: 'filled' },
      { serverKey: 'card_style', storeKey: 'cardStyle', lsKey: LS_KEYS.cardStyle, defaultVal: 'glass' },
      { serverKey: 'dashboard_layout', storeKey: 'dashboardLayout', lsKey: LS_KEYS.dashboardLayout, defaultVal: 'full' },
      { serverKey: 'status_dot_style', storeKey: 'statusDotStyle', lsKey: LS_KEYS.statusDotStyle, defaultVal: 'dots' },
      { serverKey: 'greeting_style', storeKey: 'greetingStyle', lsKey: LS_KEYS.greetingStyle, defaultVal: 'time' },
      { serverKey: 'show_budget_caps', storeKey: 'showBudgetCaps', lsKey: LS_KEYS.showBudgetCaps, defaultVal: false },
    ]
    for (const field of appearanceFields) {
      if (hasValue(server[field.serverKey])) {
        if (!fetchedSettingsValueIsStale(field.serverKey, fetchStartedAt)) {
          const v = typeof field.defaultVal === 'boolean'
            ? Boolean(server[field.serverKey])
            : String(server[field.serverKey])
          ;(updates as Record<string, unknown>)[field.storeKey] = v
          lsSet(field.lsKey, String(v))
        }
      } else if (!fetchedSettingsValueIsStale(field.serverKey, fetchStartedAt)) {
        const current = state[field.storeKey]
        if (current !== field.defaultVal) {
          backfill[field.serverKey] = current
        }
      }
    }

    // features (sidebar toggles). The server stores a flat object like
    // {Chat: true, Tasks: true, Automations: false}. Merge with the
    // client-side defaults so new features appear, but the enabled or
    // disabled state from the server wins. Server keys the client list
    // does not know are appended with the server's value instead of being
    // dropped: dropping them silently un-hid a saved hide on reload (→2885).
    if (hasValue(server.features) && typeof server.features === 'object') {
      if (!fetchedSettingsValueIsStale('features', fetchStartedAt)) {
        const rawServerFeatures = server.features as Record<string, boolean>
        // Migrate legacy 'Recall' toggle onto 'ChatHistory' and drop 'Recall'.
        const serverFeatures: Record<string, boolean> = { ...rawServerFeatures }
        if ('Recall' in serverFeatures) {
          if (!('ChatHistory' in serverFeatures)) {
            serverFeatures.ChatHistory = Boolean(serverFeatures.Recall)
          }
          delete serverFeatures.Recall
        }
        const merged = migrateFeatureToggleList(state.features).map((f) => {
          const serverVal = serverFeatures[f.label]
          return serverVal !== undefined ? { ...f, enabled: serverVal } : f
        })
        const knownLabels = new Set(merged.map((f) => f.label))
        for (const [label, enabled] of Object.entries(serverFeatures)) {
          if (!knownLabels.has(label)) {
            merged.push({ label, enabled: Boolean(enabled) })
          }
        }
        updates.features = applyFeatureOrder(merged)
      }
    } else if (!fetchedSettingsValueIsStale('features', fetchStartedAt)) {
      // Backfill: send client defaults to server so they persist.
      const featuresObj: Record<string, boolean> = {}
      state.features.forEach((f) => { featuresObj[f.label] = f.enabled })
      backfill.features = featuresObj
    }

    if (Object.keys(updates).length > 0) {
      set(updates)
    }
    if (Object.keys(backfill).length > 0) {
      patchServer(backfill)
    }
    set({ hydrated: true })

    // Skip Team/Org HTTP probes unless Team mode is visible and Work mode is
    // active so unmounted /api/enterprise endpoints never produce 404 noise.
    if (!TEAM_MODE_VISIBLE || !get().enterpriseEnabled) {
      set({ enterpriseUser: null })
      return
    }

    // Fetch enterprise user identity and org info
    try {
      const me = await api.get<{ authenticated: boolean; enterprise: boolean; email?: string; role?: string }>('/enterprise/me', { timeoutMs: HYDRATION_ENTERPRISE_TIMEOUT_MS })
      if (me.authenticated && me.email) {
        set({ enterpriseUser: { authenticated: true, email: me.email, role: me.role || 'member' } })
      } else {
        set({ enterpriseUser: null })
      }
      // If enterprise is active, fetch org name and auto-detect team mode
      if (me.enterprise) {
        try {
          const ent = await api.get<{ org?: { name?: string } }>('/enterprise', { timeoutMs: HYDRATION_ENTERPRISE_TIMEOUT_MS })
          if (ent.org?.name) {
            lsSet(LS_KEYS.orgName, ent.org.name)
            set({ orgName: ent.org.name })
          }
        } catch { /* org fetch is non-blocking */ }
        // Auto-migrate: if enterprise is active but instance mode was never set to team.
        // Only do this when team mode is visible: if the flag is off, enterprise
        // detection must not silently switch the user into team mode.
        const current = get()
        if (TEAM_MODE_VISIBLE && current.instanceMode === 'personal') {
          lsSet(LS_KEYS.instanceMode, 'team')
          set({ instanceMode: 'team' })
          patchServer({ instance_mode: 'team' })
        }
      }
    } catch (e) {
      console.error('enterprise user fetch failed:', e)
      set({ hydrated: true })
      set({ enterpriseUser: null })
    }
  },
}))

function buildDemoWorkspaceStoreState(): Partial<AppState> {
  return {
    hydrated: true,
    onboarded: true,
    chatOpen: false,
    osName: 'yourOS',
    instanceName: 'Demo Workspace',
    defaultChatModel: 'claude',
    sideBySideEnabled: false,
    tourComplete: true,
    showTour: false,
    commandPaletteOpen: false,
    enterpriseEnabled: false,
    enterpriseSaving: false,
    enterpriseRuntimeReady: false,
    enterpriseUser: null,
    activeRepoPath: null,
    whatsNewLastSeen: '',
    agentsLastViewed: '',
    customAgentTemplates: [],
    favoriteAgentTemplates: null,
    dashboardWidgets: [...FIRST_RUN_DASHBOARD_WIDGETS],
    dashboardWidgetSizes: {},
    navOrder: [],
    coreNavOrder: [...DEFAULT_CORE_NAV_ORDER],
    mobileNavPins: [...DEFAULT_MOBILE_NAV_PINS],
    features: DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f })),
    instanceMode: 'personal',
    orgName: '',
    chatPrefill: null,
    chatStepsWideOverride: null,
    pendingSpecs: {},
  }
}

function buildRestoredStoreStateFromStorage(): Partial<AppState> {
  return {
    hydrated: false,
    onboarded: lsGet(LS_KEYS.onboarded) === 'true',
    chatOpen: readInitialChatOpen(),
    darkMode: lsGet(LS_KEYS.darkMode) !== 'false',
    accentColor: (lsGet(LS_KEYS.accentColor) as AccentColor) || 'blue',
    osName: lsGet(LS_KEYS.osName) || 'yourOS',
    instanceName: lsGet(LS_KEYS.instanceName) || 'yourOS',
    defaultChatModel: lsGet(LS_KEYS.defaultChatModel) || 'claude',
    sideBySideEnabled: lsGet(LS_KEYS.sideBySideEnabled) === 'true',
    tourComplete: lsGet(LS_KEYS.tourComplete) === 'true',
    showTour: false,
    commandPaletteOpen: false,
    enterpriseEnabled: lsGet(LS_KEYS.enterpriseEnabled) === 'true',
    enterpriseSaving: false,
    enterpriseRuntimeReady: lsGet(LS_KEYS.enterpriseEnabled) === 'true',
    enterpriseUser: null,
    activeRepoPath: lsGet(LS_KEYS.activeRepoPath) || null,
    whatsNewLastSeen: lsGet(LS_KEYS.whatsNewLastSeen) || '',
    agentsLastViewed: lsGet(LS_KEYS.agentsLastViewed) || '',
    customAgentTemplates: readInitialCustomTemplates(),
    favoriteAgentTemplates: readInitialFavoriteTemplates(),
    dashboardWidgets: readInitialDashboardWidgets(),
    dashboardWidgetSizes: readInitialDashboardWidgetSizes(),
    navOrder: readInitialNavOrder(),
    coreNavOrder: readInitialCoreNavOrder(),
    mobileNavPins: readInitialMobileNavPins(),
    features: applyFeatureOrder(DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f }))),
    gmailUnreadAtTop: lsGet(LS_KEYS.gmailUnreadAtTop) !== 'false',
    sidebarPosition: (lsGet(LS_KEYS.sidebarPosition) as SidebarPosition) || 'left',
    compactMode: lsGet(LS_KEYS.compactMode) === 'true',
    fontSize: (lsGet(LS_KEYS.fontSize) as FontSize) || 'medium',
    iconStyle: (lsGet(LS_KEYS.iconStyle) as IconStyle) || 'filled',
    cardStyle: (lsGet(LS_KEYS.cardStyle) as CardStyle) || 'glass',
    dashboardLayout: (lsGet(LS_KEYS.dashboardLayout) as DashboardLayout) || 'full',
    statusDotStyle: (lsGet(LS_KEYS.statusDotStyle) as StatusDotStyle) || 'dots',
    greetingStyle: (lsGet(LS_KEYS.greetingStyle) as GreetingStyle) || 'time',
    showBudgetCaps: lsGet(LS_KEYS.showBudgetCaps) === 'true',
    instanceMode: (lsGet(LS_KEYS.instanceMode) as InstanceMode) || 'personal',
    orgName: lsGet(LS_KEYS.orgName) || '',
    teamAccentColor: lsGet(LS_KEYS.teamAccentColor) || '#6366f1',
    chatPrefill: null,
    chatStepsWideOverride: null,
    pendingSpecs: {},
  }
}

// Keep in-memory workspace state strictly isolated when entering or exiting Demo Mode.
subscribeDemoMode((active) => {
  cancelHydrationRetry()
  if (active) {
    useAppStore.setState(buildDemoWorkspaceStoreState())
  } else {
    useAppStore.setState(buildRestoredStoreStateFromStorage())
  }
})

// Clear in-memory per-Mac workspace, repo, and session state when switching Macs.
if (typeof window !== 'undefined') {
  window.addEventListener('youros-session-switch', () => {
    cancelHydrationRetry()
    // The other computer's plans, saved so the Plans page opens at once.
    for (const key of ['myos.specsCache.v1', 'myos.planListCache.v1', 'myos.plansCachePlace.v1']) lsRemove(key)
    useAppStore.setState({
      hydrated: false,
      osName: 'yourOS',
      instanceName: 'yourOS',
      activeRepoPath: null,
      orgName: '',
      instanceMode: 'personal',
      enterpriseEnabled: false,
      enterpriseSaving: false,
      enterpriseRuntimeReady: false,
      enterpriseUser: null,
      whatsNewLastSeen: '',
      agentsLastViewed: '',
      customAgentTemplates: [],
      favoriteAgentTemplates: null,
      chatPrefill: null,
      pendingSpecs: {},
      commandPaletteOpen: false,
      showTour: false,
    })
  })
}
