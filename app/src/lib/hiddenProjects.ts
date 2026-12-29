import { demoStorageGuard, isDemoMode } from './demoMode'
import { subscribePrivacyEpoch } from './privacyEpoch'

const STORAGE_KEY = 'myos-hidden-projects'

export const HIDDEN_PROJECTS_CHANGED_EVENT = 'youros-hidden-projects-changed'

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
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(HIDDEN_PROJECTS_CHANGED_EVENT))
})

function persistHiddenPaths(paths: string[]): void {
  save(JSON.stringify(paths))
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent(HIDDEN_PROJECTS_CHANGED_EVENT, {
        detail: { paths },
      }),
    )
  }
}

export function getHiddenProjectPaths(): string[] {
  const raw = load()
  if (!raw) return []
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const seen = new Set<string>()
    const result: string[] = []
    for (const item of parsed) {
      if (typeof item === 'string' && item.trim().length > 0 && !seen.has(item)) {
        seen.add(item)
        result.push(item)
      }
    }
    return result
  } catch {
    return []
  }
}

export function hideProjectPath(path: string): string[] {
  const current = getHiddenProjectPaths()
  if (!path || !path.trim()) return current
  if (current.includes(path)) return current
  const next = [...current, path]
  persistHiddenPaths(next)
  return next
}

export function unhideProjectPath(path: string): string[] {
  const current = getHiddenProjectPaths()
  if (!current.includes(path)) return current
  const next = current.filter((item) => item !== path)
  persistHiddenPaths(next)
  return next
}
