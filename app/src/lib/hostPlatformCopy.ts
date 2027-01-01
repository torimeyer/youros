import { useEffect, useState } from 'react'
import { api } from './api'
import { getDesktopPlatform } from './desktopBridge'
import { isLikelyRemoteOrigin, isRemoteSessionActive } from './remoteCsrf'

export type KnownHostPlatform = 'Mac' | 'Windows' | 'Linux'

export interface HostApprovalPlatformMetadata {
  platform_label?: string | null
  auth_method_label?: string | null
}

export interface HostPlatformCopy {
  platform: KnownHostPlatform | null
  /** Phrase for the host computer, e.g. "your Mac" or "this computer". */
  host: string
  /** Short label for buttons/badges, e.g. "Mac", "Windows", "Linux", or "this computer". */
  short: string
  /** Heading for approval settings, e.g. "Mac approvals" or "Owner approvals". */
  approvalsHeading: string
  /** Auth prompt description, e.g. "Touch ID or your Mac password". */
  authMethod: string
  /** Verification phrase for unsupported-host notices. */
  ownerVerification: string
}

export function normalizeHostPlatformLabel(raw?: string | null): KnownHostPlatform | null {
  if (typeof raw !== 'string') return null
  const normalized = raw.trim().toLowerCase()
  if (!normalized) return null
  if (normalized === 'mac' || normalized === 'macos' || normalized === 'darwin') {
    return 'Mac'
  }
  if (normalized === 'windows' || normalized === 'win32' || normalized === 'win') {
    return 'Windows'
  }
  if (normalized === 'linux') {
    return 'Linux'
  }
  return null
}

export function detectDesktopHostPlatform(): KnownHostPlatform | null {
  const desktop = getDesktopPlatform()
  if (desktop === 'macos') return 'Mac'
  if (desktop === 'windows') return 'Windows'
  if (desktop === 'linux') return 'Linux'
  return null
}

export function getHostPlatformCopy(
  platformLabel?: string | null,
  authMethodLabel?: string | null,
): HostPlatformCopy {
  const platform = normalizeHostPlatformLabel(platformLabel)
  const customAuth =
    typeof authMethodLabel === 'string' && authMethodLabel.trim().length > 0
      ? authMethodLabel.trim()
      : null

  if (platform === 'Mac') {
    return {
      platform: 'Mac',
      host: 'your Mac',
      short: 'Mac',
      approvalsHeading: 'Mac approvals',
      authMethod: customAuth ?? 'Touch ID or your Mac password',
      ownerVerification: 'macOS owner verification',
    }
  }

  if (platform === 'Windows') {
    return {
      platform: 'Windows',
      host: 'your Windows PC',
      short: 'Windows',
      approvalsHeading: 'Windows approvals',
      authMethod: customAuth ?? 'Windows Hello or your Windows password',
      ownerVerification: 'Windows owner verification',
    }
  }

  if (platform === 'Linux') {
    return {
      platform: 'Linux',
      host: 'your Linux computer',
      short: 'Linux',
      approvalsHeading: 'Linux approvals',
      authMethod: customAuth ?? 'your Linux account password',
      ownerVerification: 'Linux owner verification',
    }
  }

  return {
    platform: null,
    host: 'this computer',
    short: 'this computer',
    approvalsHeading: 'Owner approvals',
    authMethod: customAuth ?? 'owner verification on this computer',
    ownerVerification: 'owner verification on this computer',
  }
}

export interface UseHostPlatformCopyOptions {
  enabled?: boolean
  platformLabel?: string | null
  authMethodLabel?: string | null
  isRemote?: boolean
}

let cachedHostPlatform: {
  isRemote: boolean
  platform: KnownHostPlatform | null
  authMethod: string | null
} | null = null

let inFlightHostPlatform: {
  isRemote: boolean
  generation: number
  promise: Promise<{ platform: KnownHostPlatform | null; authMethod: string | null } | null>
} | null = null

let hostPlatformCacheGeneration = 0

export function resetHostPlatformCacheForTests(): void {
  hostPlatformCacheGeneration += 1
  cachedHostPlatform = null
  inFlightHostPlatform = null
}

function loadHostPlatformMetadata(
  isRemote: boolean,
): Promise<{ platform: KnownHostPlatform | null; authMethod: string | null } | null> {
  if (
    inFlightHostPlatform &&
    inFlightHostPlatform.isRemote === isRemote &&
    inFlightHostPlatform.generation === hostPlatformCacheGeneration
  ) {
    return inFlightHostPlatform.promise
  }

  const generation = hostPlatformCacheGeneration
  const endpoint = isRemote ? '/remote-access/session' : '/health'
  const promise = api
    .get<HostApprovalPlatformMetadata>(endpoint)
    .then((res) => {
      if (!res || typeof res !== 'object') return null
      const nextPlatform = normalizeHostPlatformLabel(res.platform_label)
      const nextAuth =
        typeof res.auth_method_label === 'string' && res.auth_method_label.trim().length > 0
          ? res.auth_method_label.trim()
          : null
      const resolvedPlatform = isRemote
        ? nextPlatform
        : (nextPlatform ?? detectDesktopHostPlatform())
      const resolved = { platform: resolvedPlatform, authMethod: nextAuth }
      if (generation === hostPlatformCacheGeneration) {
        cachedHostPlatform = { isRemote, ...resolved }
      }
      return resolved
    })
    .catch(() => null)
    .finally(() => {
      if (inFlightHostPlatform?.promise === promise) {
        inFlightHostPlatform = null
      }
    })

  inFlightHostPlatform = { isRemote, generation, promise }
  return promise
}

export function useHostPlatformCopy(options?: UseHostPlatformCopyOptions): HostPlatformCopy {
  const enabled = options?.enabled ?? true
  const explicitPlatform = options?.platformLabel
  const explicitAuth = options?.authMethodLabel
  const isRemote =
    options?.isRemote !== undefined
      ? options.isRemote
      : isRemoteSessionActive() || isLikelyRemoteOrigin()

  const [fetched, setFetched] = useState<HostApprovalPlatformMetadata>(() => {
    if (cachedHostPlatform && cachedHostPlatform.isRemote === isRemote) {
      return {
        platform_label: cachedHostPlatform.platform,
        auth_method_label: cachedHostPlatform.authMethod,
      }
    }
    return {
      platform_label: isRemote ? null : detectDesktopHostPlatform(),
      auth_method_label: null,
    }
  })

  useEffect(() => {
    if (!enabled || explicitPlatform !== undefined) return
    if (cachedHostPlatform && cachedHostPlatform.isRemote === isRemote) {
      setFetched({
        platform_label: cachedHostPlatform.platform,
        auth_method_label: cachedHostPlatform.authMethod,
      })
      return
    }
    let cancelled = false
    void loadHostPlatformMetadata(isRemote).then((resolved) => {
      if (cancelled || !resolved) return
      setFetched({
        platform_label: resolved.platform,
        auth_method_label: resolved.authMethod,
      })
    })
    return () => {
      cancelled = true
    }
  }, [enabled, explicitPlatform, isRemote])

  const effectivePlatform =
    explicitPlatform !== undefined ? explicitPlatform : fetched.platform_label
  const effectiveAuth =
    explicitAuth !== undefined ? explicitAuth : fetched.auth_method_label

  return getHostPlatformCopy(effectivePlatform, effectiveAuth)
}
