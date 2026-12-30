import { demoStorageGuard, isDemoMode } from './demoMode'
import { subscribePrivacyEpoch } from './privacyEpoch'

const STORAGE_KEY = 'myos-project-prefs'

export const PROJECT_PREFS_CHANGED_EVENT = 'youros-project-prefs-changed'

// Demo Mode keeps its own choices, in memory only, so they work there and never
// mix with the real ones.
let demoSaved: string | null = null

const load = () => (isDemoMode() ? demoSaved : demoStorageGuard.readLocalStorage(STORAGE_KEY))

function save(value: string): void {
  if (isDemoMode()) demoSaved = value
  else demoStorageGuard.writeLocalStorage(STORAGE_KEY, value)
}

subscribePrivacyEpoch(() => {
  demoSaved = null
  // Anything on screen reads its own set again.
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(PROJECT_PREFS_CHANGED_EVENT))
})
export const MAX_RECENT_PROJECTS = 5

export interface ProjectPrefs {
  pinnedPaths: string[]
  nicknames: Record<string, string>
  recentPaths: string[]
}

const EMPTY_PREFS: ProjectPrefs = {
  pinnedPaths: [],
  nicknames: {},
  recentPaths: [],
}

export function normalizeProjectPath(path: string | null | undefined): string {
  if (!path) return ''
  const trimmed = path.trim()
  if (trimmed.length > 1) {
    return trimmed.replace(/\/+$/, '')
  }
  return trimmed
}

function sanitizePathList(raw: unknown, maxLength?: number): string[] {
  if (!Array.isArray(raw)) return []
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of raw) {
    if (typeof item !== 'string') continue
    const key = normalizeProjectPath(item)
    if (!key || seen.has(key)) continue
    seen.add(key)
    result.push(key)
    if (maxLength !== undefined && result.length >= maxLength) break
  }
  return result
}

function sanitizeNicknames(raw: unknown): Record<string, string> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const result: Record<string, string> = {}
  for (const [rawKey, rawVal] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof rawVal !== 'string') continue
    const key = normalizeProjectPath(rawKey)
    const val = rawVal.trim()
    if (key && val) {
      result[key] = val
    }
  }
  return result
}

function persistProjectPrefs(prefs: ProjectPrefs): void {
  save(JSON.stringify(prefs))
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent(PROJECT_PREFS_CHANGED_EVENT, {
        detail: prefs,
      }),
    )
  }
}

export function getProjectPrefs(): ProjectPrefs {
  const raw = load()
  if (!raw) {
    return { pinnedPaths: [], nicknames: {}, recentPaths: [] }
  }
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ...EMPTY_PREFS, pinnedPaths: [], nicknames: {}, recentPaths: [] }
    }
    const obj = parsed as Record<string, unknown>
    return {
      pinnedPaths: sanitizePathList(obj.pinnedPaths),
      nicknames: sanitizeNicknames(obj.nicknames),
      recentPaths: sanitizePathList(obj.recentPaths, MAX_RECENT_PROJECTS),
    }
  } catch {
    return { pinnedPaths: [], nicknames: {}, recentPaths: [] }
  }
}

export function isProjectPinned(path: string | null | undefined, prefs?: ProjectPrefs): boolean {
  const key = normalizeProjectPath(path)
  if (!key) return false
  const list = prefs ? prefs.pinnedPaths : getProjectPrefs().pinnedPaths
  return list.includes(key)
}

export function toggleProjectPin(path: string): ProjectPrefs {
  const current = getProjectPrefs()
  const key = normalizeProjectPath(path)
  if (!key) return current

  const exists = current.pinnedPaths.includes(key)
  const nextPinned = exists
    ? current.pinnedPaths.filter((item) => item !== key)
    : [...current.pinnedPaths, key]

  const next: ProjectPrefs = {
    ...current,
    pinnedPaths: nextPinned,
  }
  persistProjectPrefs(next)
  return next
}

export function getProjectDisplayName(
  path: string | null | undefined,
  fallbackName: string,
  nicknames?: Record<string, string>,
): string {
  const key = normalizeProjectPath(path)
  if (!key) return fallbackName
  const map = nicknames ?? getProjectPrefs().nicknames
  const custom = map[key]
  return custom && custom.trim().length > 0 ? custom : fallbackName
}

export function setProjectNickname(path: string, nickname: string): ProjectPrefs {
  const current = getProjectPrefs()
  const key = normalizeProjectPath(path)
  if (!key) return current

  const trimmed = nickname.trim()
  const nextNicknames: Record<string, string> = { ...current.nicknames }
  if (trimmed.length === 0) {
    delete nextNicknames[key]
  } else {
    nextNicknames[key] = trimmed
  }

  const next: ProjectPrefs = {
    ...current,
    nicknames: nextNicknames,
  }
  persistProjectPrefs(next)
  return next
}

export function recordRecentProject(path: string): ProjectPrefs {
  const current = getProjectPrefs()
  const key = normalizeProjectPath(path)
  if (!key) return current

  const nextRecent = [key, ...current.recentPaths.filter((item) => item !== key)].slice(
    0,
    MAX_RECENT_PROJECTS,
  )

  const next: ProjectPrefs = {
    ...current,
    recentPaths: nextRecent,
  }
  persistProjectPrefs(next)
  return next
}

export function clearRecentProjects(): ProjectPrefs {
  const current = getProjectPrefs()
  if (current.recentPaths.length === 0) return current

  const next: ProjectPrefs = {
    ...current,
    recentPaths: [],
  }
  persistProjectPrefs(next)
  return next
}
