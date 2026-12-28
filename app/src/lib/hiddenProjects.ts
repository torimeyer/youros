import { demoStorageGuard } from './demoMode'

const STORAGE_KEY = 'myos-hidden-projects'

export const HIDDEN_PROJECTS_CHANGED_EVENT = 'youros-hidden-projects-changed'

function persistHiddenPaths(paths: string[]): void {
  demoStorageGuard.writeLocalStorage(STORAGE_KEY, JSON.stringify(paths))
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent(HIDDEN_PROJECTS_CHANGED_EVENT, {
        detail: { paths },
      }),
    )
  }
}

export function getHiddenProjectPaths(): string[] {
  const raw = demoStorageGuard.readLocalStorage(STORAGE_KEY)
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
