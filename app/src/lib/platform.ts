// The browser can be on a different OS from the one the backend runs on, so
// paths from the API are parsed for both separator styles wherever they land.

export type ClientOs = 'macos' | 'windows' | 'linux' | 'other'

export function detectClientOs(
  platform: string = navigator.platform,
  userAgent: string = navigator.userAgent,
): ClientOs {
  const probe = `${platform} ${userAgent}`
  // Mac first: "Darwin" also contains "win".
  if (/mac/i.test(platform) || /mac os/i.test(userAgent)) return 'macos'
  if (/\bwin(dows|32|64)/i.test(probe)) return 'windows'
  if (/linux/i.test(probe)) return 'linux'
  return 'other'
}

export function isMacOs(platform?: string, userAgent?: string): boolean {
  return detectClientOs(platform, userAgent) === 'macos'
}

export function modKeyPrefix(os: ClientOs = detectClientOs()): string {
  return os === 'macos' ? '⌘' : 'Ctrl+'
}

export function formatShortcut(keys: string, os?: ClientOs): string {
  return `${modKeyPrefix(os)}${keys}`
}

export function toPosixPath(path: string): string {
  return path.replace(/\\/g, '/')
}

export function pathBasename(path: string): string {
  return toPosixPath(path).replace(/\/+$/, '').split('/').pop() ?? ''
}

// Encodes each segment so "/" stays a separator in the request URL.
export function encodeDocUrlPath(path: string): string {
  return toPosixPath(path).split('/').map(encodeURIComponent).join('/')
}

export function isOsPathLike(value: string): boolean {
  return /^(\/|\\\\|~[\\/]|\.[\\/]|[A-Za-z]:[\\/])/.test(value)
}

export function exampleHomePath(parts: string[], os: ClientOs = detectClientOs()): string {
  if (os === 'windows') return ['C:', 'Users', 'you', ...parts].join('\\')
  return ['', os === 'linux' ? 'home' : 'Users', 'you', ...parts].join('/')
}

export function exampleProjectsPlaceholder(os?: ClientOs): string {
  return exampleHomePath(['Projects'], os)
}

/**
 * Copy text to the clipboard without throwing in non-secure HTTP contexts
 * where navigator.clipboard may be undefined or reject.
 */
export async function copyTextSafely(text: string): Promise<boolean> {
  if (typeof navigator === 'undefined' || typeof navigator.clipboard?.writeText !== 'function') {
    return false
  }
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}
