import { api, ApiError } from './api'

export interface ConflictItem {
  requested: string
  held_by_spawn: string
  held_path: string
}

export type BuildResult =
  | {
      status: 'ok'
      agents: string[]
      message: string
      has_unchecked_acs?: boolean
      journey_id?: string
      /** An earlier Build is still working. Nothing new was started. */
      already_building?: boolean
      /** yourOS cannot tell how the last Build ended. Ask before `startAgain`. */
      needs_check?: boolean
    }
  | { status: 'conflict'; conflicts: ConflictItem[] }

interface BuildResponse {
  agents: string[]
  message: string
  has_unchecked_acs?: boolean
  journey_id?: string
  already_building?: boolean
  needs_check?: boolean
}

export interface BuildCallbacks {
  onOptimisticStart?: () => void
  onSuccess?: (result: BuildResult) => void
  onError?: (err: Error) => void
}

export async function buildSpec(
  path: string,
  callbacks?: BuildCallbacks,
  model?: 'claude' | 'gemini',
  options: { startAgain?: boolean } = {}
): Promise<BuildResult> {
  callbacks?.onOptimisticStart?.()
  try {
    const encodedPath = encodeURIComponent(path)
    const preflightPaths = encodeURIComponent(`specs/${path}`)
    const preflight = await api.get<{ conflicts: ConflictItem[] }>(
      `/agents/spawn-preflight?paths=${preflightPaths}`
    )
    if (preflight.conflicts.length > 0) {
      return { status: 'conflict', conflicts: preflight.conflicts }
    }
    const params = new URLSearchParams()
    if (model) params.set('model', model)
    if (options.startAgain) params.set('start_again', 'true')
    const query = params.toString() ? `?${params}` : ''
    const res = await api.post<BuildResponse>(`/specs/${encodedPath}/build${query}`)
    const result: BuildResult = {
      status: 'ok',
      agents: res.agents || [],
      message: res.message || '',
      has_unchecked_acs: res.has_unchecked_acs,
      journey_id: res.journey_id,
      already_building: res.already_building,
      needs_check: res.needs_check,
    }
    callbacks?.onSuccess?.(result)
    return result
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      const data = err.response.data as Record<string, unknown>
      if (data.error === 'lock_conflict') {
        const conflicts = (data.conflicts || []) as ConflictItem[]
        return { status: 'conflict', conflicts }
      }
    }
    if (err instanceof Error) {
      callbacks?.onError?.(err)
    }
    throw err
  }
}
