import { api, ApiError } from './api'

export interface ConflictItem {
  requested: string
  held_by_spawn: string
  held_path: string
}

export interface BuildSpecOptions {
  startAgain?: boolean
  expectedRevision?: number
  clientRequestId?: string
  stageId?: string
  runMode?: 'one_stage_at_a_time' | 'until_done'
  agreedLimitsDigest?: string
  limits?: Record<string, unknown>
}

export interface BuildStagePreview {
  preview?: boolean
  already_building?: boolean
  needs_check?: boolean
  stale_items?: string[]
  message?: string
  stage?: {
    id: string
    name: string
    index?: number
    total?: number
    provider?: string
    reviewer?: string
    files?: string[]
    approvals?: string[]
    estimated_cost?: string | number | null
  }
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
      requested_provider?: string
      actual_provider?: string
      provider_switch_reason?: string
    }
  | { status: 'conflict'; conflicts: ConflictItem[] }

interface BuildResponse {
  agents: string[]
  message: string
  has_unchecked_acs?: boolean
  journey_id?: string
  already_building?: boolean
  needs_check?: boolean
  requested_provider?: string
  actual_provider?: string
  provider_switch_reason?: string
}

export interface BuildCallbacks {
  onOptimisticStart?: () => void
  onSuccess?: (result: BuildResult) => void
  onError?: (err: Error) => void
}

export function isStalePlanBuildError(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 409) return false
  const data = (err.response?.data ?? {}) as Record<string, unknown>
  return data.error !== 'lock_conflict'
}

export async function previewBuildSpec(
  path: string,
  payload?: Record<string, unknown>
): Promise<BuildStagePreview> {
  const encodedPath = encodeURIComponent(path)
  if (payload && Object.keys(payload).length > 0) {
    return api.post<BuildStagePreview>(`/specs/${encodedPath}/build?preview=true`, payload)
  }
  return api.post<BuildStagePreview>(`/specs/${encodedPath}/build?preview=true`, {})
}

export async function buildSpec(
  path: string,
  callbacks?: BuildCallbacks,
  model?: 'claude' | 'gemini' | 'codex',
  options: BuildSpecOptions = {}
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

    const body: Record<string, unknown> = {}
    if (options.expectedRevision !== undefined) {
      body.expected_revision = options.expectedRevision
    }
    if (options.clientRequestId) {
      body.request_id = options.clientRequestId
    }
    if (options.stageId) {
      body.stage_id = options.stageId
    }
    if (options.runMode) {
      body.run_mode = options.runMode
    }
    if (options.agreedLimitsDigest) {
      body.agreed_summary_digest = options.agreedLimitsDigest
    }
    if (options.limits) {
      body.limits = options.limits
    }

    const url = `/specs/${encodedPath}/build${query}`
    const res =
      Object.keys(body).length > 0
        ? await api.post<BuildResponse>(url, body)
        : await api.post<BuildResponse>(url)

    const result: BuildResult = {
      status: 'ok',
      agents: res.agents || [],
      message: res.message || '',
      has_unchecked_acs: res.has_unchecked_acs,
      journey_id: res.journey_id,
      already_building: res.already_building,
      needs_check: res.needs_check,
      ...(res.requested_provider !== undefined ? { requested_provider: res.requested_provider } : {}),
      ...(res.actual_provider !== undefined ? { actual_provider: res.actual_provider } : {}),
      ...(res.provider_switch_reason !== undefined
        ? { provider_switch_reason: res.provider_switch_reason }
        : {}),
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
