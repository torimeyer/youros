export type DesktopPlatform = 'macos' | 'windows' | 'linux' | 'unknown'

export type DesktopBridgeCommand =
  | 'pickWorkspaceFolder'
  | 'openExternalURL'
  | 'getShellCapabilities'
  | 'focusMainWindow'

export const ALLOWED_DESKTOP_COMMANDS: readonly DesktopBridgeCommand[] = Object.freeze([
  'pickWorkspaceFolder',
  'openExternalURL',
  'getShellCapabilities',
  'focusMainWindow',
])

const MAX_EXTERNAL_URL_LEN = 2048

export interface YourOSNativeBridge {
  isNativeMacApp?: boolean
  isDesktopApp?: boolean
  platform?: string
  voiceCaptureVerified?: boolean
  invoke?: (command: string, args?: Record<string, unknown>) => Promise<unknown>
}

export interface DesktopCapabilities {
  ok: boolean
  isDesktopApp: boolean
  platform: DesktopPlatform
  allowedCommands: string[]
}

export interface PickWorkspaceFolderOptions {
  createIfMissing?: boolean
}

export interface PickWorkspaceFolderResult {
  ok: boolean
  path?: string
  cancelled?: boolean
  error?: string
  createIfMissing?: boolean
}

declare global {
  interface Window {
    yourOSNative?: YourOSNativeBridge
  }
}

function getDesktopBridge(): (YourOSNativeBridge & {
  invoke: (command: string, args?: Record<string, unknown>) => Promise<unknown>
}) | null {
  if (typeof window === 'undefined') return null
  const bridge = window.yourOSNative
  if (!bridge || typeof bridge !== 'object') return null
  const isRecognizedShell = bridge.isNativeMacApp === true || bridge.isDesktopApp === true
  if (!isRecognizedShell) return null
  if (typeof bridge.invoke !== 'function') return null
  return bridge as YourOSNativeBridge & {
    invoke: (command: string, args?: Record<string, unknown>) => Promise<unknown>
  }
}

export function isDesktopShell(): boolean {
  return getDesktopBridge() !== null
}

export function getDesktopPlatform(): DesktopPlatform | null {
  const bridge = getDesktopBridge()
  if (!bridge) return null
  if (bridge.isNativeMacApp === true) return 'macos'
  const raw = typeof bridge.platform === 'string' ? bridge.platform.trim().toLowerCase() : ''
  if (raw === 'macos' || raw === 'darwin') return 'macos'
  if (raw === 'windows' || raw === 'win32') return 'windows'
  if (raw === 'linux') return 'linux'
  return 'unknown'
}

export function isVoiceCaptureSupported(): boolean {
  if (typeof window === 'undefined') return false
  const bridge = window.yourOSNative
  if (
    bridge &&
    typeof bridge === 'object' &&
    bridge.isDesktopApp === true &&
    bridge.isNativeMacApp !== true
  ) {
    const raw = typeof bridge.platform === 'string' ? bridge.platform.trim().toLowerCase() : ''
    if (raw === 'macos' || raw === 'darwin') {
      return true
    }
    return bridge.voiceCaptureVerified === true
  }
  return true
}

const ASCII_CONTROL_RE = /[\u0000-\u001f\u007f]/

export function isAllowedDesktopExternalUrl(url: string): boolean {
  if (typeof url !== 'string') return false
  if (ASCII_CONTROL_RE.test(url)) return false
  const trimmed = url.trim()
  if (!trimmed || trimmed.length > MAX_EXTERNAL_URL_LEN) return false

  let parsed: URL
  try {
    parsed = new URL(trimmed)
  } catch {
    return false
  }

  const protocol = parsed.protocol.toLowerCase()
  if (protocol === 'http:' || protocol === 'https:') {
    return parsed.hostname.length > 0
  }
  if (protocol === 'mailto:') {
    return parsed.pathname.trim().length > 0
  }
  return false
}

export async function getDesktopCapabilities(): Promise<DesktopCapabilities | null> {
  const bridge = getDesktopBridge()
  if (!bridge) return null
  try {
    const raw = await bridge.invoke('getShellCapabilities', {})
    if (!raw || typeof raw !== 'object') return null
    const record = raw as Record<string, unknown>
    const platformRaw =
      typeof record.platform === 'string' ? record.platform.trim().toLowerCase() : ''
    const platform: DesktopPlatform =
      platformRaw === 'macos' || platformRaw === 'darwin'
        ? 'macos'
        : platformRaw === 'windows' || platformRaw === 'win32'
          ? 'windows'
          : platformRaw === 'linux'
            ? 'linux'
            : (getDesktopPlatform() ?? 'unknown')
    const allowedCommands = Array.isArray(record.allowedCommands)
      ? record.allowedCommands.filter((item): item is string => typeof item === 'string')
      : [...ALLOWED_DESKTOP_COMMANDS]
    return {
      ok: record.ok !== false,
      isDesktopApp: record.isDesktopApp !== false,
      platform,
      allowedCommands,
    }
  } catch {
    return null
  }
}

export async function pickWorkspaceFolder(
  opts?: PickWorkspaceFolderOptions,
): Promise<PickWorkspaceFolderResult | null> {
  const bridge = getDesktopBridge()
  if (!bridge) return null
  const args: Record<string, unknown> =
    opts && typeof opts.createIfMissing === 'boolean'
      ? { createIfMissing: opts.createIfMissing }
      : {}
  try {
    const raw = await bridge.invoke('pickWorkspaceFolder', args)
    if (!raw || typeof raw !== 'object') return null
    const record = raw as Record<string, unknown>
    return {
      ok: record.ok === true,
      ...(typeof record.path === 'string' ? { path: record.path } : {}),
      ...(typeof record.cancelled === 'boolean' ? { cancelled: record.cancelled } : {}),
      ...(typeof record.error === 'string' ? { error: record.error } : {}),
      ...(typeof record.createIfMissing === 'boolean'
        ? { createIfMissing: record.createIfMissing }
        : {}),
    }
  } catch {
    return null
  }
}

export async function openDesktopExternalUrl(url: string): Promise<boolean> {
  if (typeof url !== 'string') return false
  const trimmed = url.trim()
  if (!isAllowedDesktopExternalUrl(trimmed)) return false

  const bridge = getDesktopBridge()
  if (!bridge) return false

  try {
    const invocation = bridge.invoke('openExternalURL', { url: trimmed })
    const result = await invocation
    if (result === false) return false
    if (result && typeof result === 'object' && 'ok' in result) {
      return (result as { ok?: unknown }).ok !== false
    }
    return true
  } catch {
    return false
  }
}

export async function focusDesktopWindow(): Promise<boolean> {
  const bridge = getDesktopBridge()
  if (!bridge) return false

  try {
    const invocation = bridge.invoke('focusMainWindow', {})
    const result = await invocation
    if (result === false) return false
    if (result && typeof result === 'object' && 'ok' in result) {
      return (result as { ok?: unknown }).ok !== false
    }
    return true
  } catch {
    return false
  }
}
