// The rules for the alert switches in Settings, shared by everything that shows or sets them.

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

/** What a switch in Settings is set to, given everything ever saved. Null when it was never saved. */
export function savedSwitch(label: string, saved: Record<string, unknown>): boolean | null {
  const keys = Object.values(TOGGLE_CATEGORY_PREF_KEYS).find((names) => names.includes(label)) ?? [label]
  const key = keys.find((name) => typeof saved[name] === 'boolean')
  return key === undefined ? null : (saved[key] as boolean)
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

/** True for alerts that one of the switches in Settings controls. */
export function hasNotificationSwitch(type: string): boolean {
  return resolveToggleFromMap(type, PERSISTENT_TYPE_TO_TOGGLE) !== null
}
