import { useState, useEffect, useCallback, useMemo } from 'react'
import Icon from './Icon'
import { api } from '../lib/api'
import { TodayDigestPanel, type DigestData } from '../pages/TodayDigestPanel'
import TrustSignModal, { type TrustSignResult } from './TrustSignModal'
import { pathBasename } from '../lib/platform'

interface RawSeat {
  id?: string
  session_id?: string
  seat?: string
  pid?: number | string
  name?: string
  agent?: string
  agent_name?: string
  label?: string
  type?: string
  runtime?: string
  kind?: string
  external?: boolean
  provider?: string
  model?: string
  source?: string
  repo?: string
  project?: string
  project_slug?: string
  cwd?: string
  worktree?: string
  workspace?: string
  status?: string
  last_event_at?: string
  age_seconds?: number
  activity?: string
  current_step?: string
  task?: string
  activity_count?: number
  touched_files?: string[]
  files?: string[]
  recent_files?: string[]
  files_touched?: string[]
  stuck?: boolean
  stalled?: boolean
  quiet?: boolean
  is_stalled?: boolean
}

interface RawConflict {
  path?: string
  session_ids?: string[]
  seats?: string[]
  agents?: string[]
}

interface SessionsResponse {
  sessions?: RawSeat[]
  seats?: RawSeat[]
  conflicts?: RawConflict[]
  file_conflicts?: RawConflict[]
  digest?: DigestData | null
}

interface TrustStatusResponse {
  ostk_available?: boolean
  humanfile_valid?: boolean | null
  humanfile_warning?: string | null
  ostk_boot_ok?: boolean
  ostk_trust?: {
    ostk_available?: boolean
    humanfile_valid?: boolean | null
    humanfile_warning?: string | null
    ostk_boot_ok?: boolean
  }
}

interface OstkRosterSeat {
  seat: string
  pid: number | null
  health: string
  age: string
  session: string | null
  role: string | null
  serving: string | null
  lineage: string
  wake: string
  ctx_pct: string
  attested: string
  is_attested?: boolean
  verdict: string
  verdict_category: 'attested' | 'valid' | 'impostor' | 'unverifiable'
}

interface OstkRosterResponse {
  available: boolean
  seats: OstkRosterSeat[]
  counts: {
    total: number
    attested?: number
    valid: number
    impostor: number
    unverifiable: number
  }
}

function isValidOstkRoster(value: unknown): value is OstkRosterResponse {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<OstkRosterResponse>
  return (
    candidate.available === true &&
    Array.isArray(candidate.seats) &&
    Boolean(candidate.counts) &&
    typeof candidate.counts === 'object'
  )
}

interface DogfoodDailyBucket {
  date: string
  tracked_spawns: number
  untracked_terminal_sessions: number
  handoffs_count: number
  verified_merges: number
  supervised_ratio: number
}

interface DogfoodRepoTelemetry {
  name: string
  path: string
  tracked_spawns: number
  handoffs_count: number
  verified_merges: number
  untracked_terminal_sessions: number
  supervised_ratio: number
  by_runtime?: Record<string, number>
}

interface DogfoodTelemetryResponse {
  window_days: number
  freeze_target_days?: number
  computed_at?: string
  tracked_spawns: number
  handoffs_count: number
  verified_merges: number
  untracked_terminal_sessions: number
  supervised_ratio: number
  by_runtime?: {
    claude?: number
    gemini?: number
    [key: string]: number | undefined
  }
  by_repo?: Record<string, DogfoodRepoTelemetry>
  daily?: DogfoodDailyBucket[]
}

function isValidDogfoodTelemetry(value: unknown): value is DogfoodTelemetryResponse {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<DogfoodTelemetryResponse>
  return (
    typeof candidate.supervised_ratio === 'number' &&
    Number.isFinite(candidate.supervised_ratio) &&
    typeof candidate.tracked_spawns === 'number' &&
    Number.isFinite(candidate.tracked_spawns) &&
    typeof candidate.handoffs_count === 'number' &&
    Number.isFinite(candidate.handoffs_count) &&
    typeof candidate.verified_merges === 'number' &&
    Number.isFinite(candidate.verified_merges) &&
    typeof candidate.untracked_terminal_sessions === 'number' &&
    Number.isFinite(candidate.untracked_terminal_sessions)
  )
}

interface NormalizedSeat {
  key: string
  pid: number | null
  identifiers: string[]
  nudgeName: string
  displayName: string
  runtime: string
  kind: 'background' | 'interactive'
  external: boolean
  repoBasename: string | null
  status: string
  active: boolean
  quiet: boolean
  activity: string
  touchedFiles: string[]
  activityCount: number
}

interface NormalizedConflict {
  path: string
  seats: string[]
}

function extractBasename(rawPath: string | undefined): string | null {
  if (!rawPath) return null
  return pathBasename(rawPath.trim()) || null
}

function detectRuntimeBadge(seat: RawSeat): string {
  const probe = [
    seat.runtime,
    seat.provider,
    seat.model,
    seat.source,
    seat.type,
    seat.id,
    seat.session_id,
    seat.name,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()

  if (probe.includes('gemini')) return 'Gemini'
  if (probe.includes('claude') || probe.includes('anthropic')) return 'Claude'
  if (seat.runtime && seat.runtime.trim()) {
    const clean = seat.runtime.trim()
    return clean.charAt(0).toUpperCase() + clean.slice(1)
  }
  return 'ostk'
}

function resolveNudgeTarget(seat: RawSeat): string {
  if (seat.agent_name && seat.agent_name.trim()) return seat.agent_name.trim()
  if (seat.agent && seat.agent.trim()) return seat.agent.trim()
  const rawName = (seat.name || '').trim()
  const rawId = (seat.id || seat.session_id || '').trim()
  if (rawName && !rawName.includes(' ')) return rawName
  if (rawId) return rawId
  return rawName || 'operator'
}

function normalizeSeats(payload: SessionsResponse | RawSeat[] | null): NormalizedSeat[] {
  const list: RawSeat[] = Array.isArray(payload)
    ? payload
    : Array.isArray(payload?.sessions)
      ? payload.sessions
      : Array.isArray(payload?.seats)
        ? payload.seats
        : []

  return list.map((s, idx) => {
    const nudgeName = resolveNudgeTarget(s)
    const displayName = (s.label || s.name || s.id || s.session_id || `seat-${idx + 1}`).trim()
    const status = (s.status || 'active').toLowerCase()
    const active = status === 'active' || status === 'running' || status === 'stalled' || status === 'quiet'
    const quiet = Boolean(
      s.stuck ||
        s.stalled ||
        s.quiet ||
        s.is_stalled ||
        status === 'stalled' ||
        status === 'quiet',
    )
    const fileCandidates = [
      ...(Array.isArray(s.touched_files) ? s.touched_files : []),
      ...(Array.isArray(s.files) ? s.files : []),
      ...(Array.isArray(s.recent_files) ? s.recent_files : []),
      ...(Array.isArray(s.files_touched) ? s.files_touched : []),
    ]
    const seen = new Set<string>()
    const touchedFiles: string[] = []
    for (const f of fileCandidates) {
      if (typeof f === 'string' && f.trim() && !seen.has(f.trim())) {
        seen.add(f.trim())
        touchedFiles.push(f.trim())
      }
    }

    const parsedPid =
      typeof s.pid === 'number' && Number.isFinite(s.pid)
        ? s.pid
        : typeof s.pid === 'string' && /^\d+$/.test(s.pid.trim())
          ? Number.parseInt(s.pid.trim(), 10)
          : null
    const rawIds = [s.seat, s.id, s.session_id, s.name, s.agent_name, s.agent, s.label]
    const identifiers = Array.from(
      new Set(
        rawIds
          .filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
          .map((v) => v.trim().toLowerCase()),
      ),
    )

    const rawKind = (s.kind || '').trim().toLowerCase()
    const normalizedKind: 'background' | 'interactive' =
      rawKind === 'background' || rawKind === 'bg' ? 'background' : 'interactive'
    const repoSource =
      s.repo || s.project || s.worktree || s.workspace || s.cwd || s.project_slug
    return {
      key: (s.id || s.session_id || nudgeName || `seat-${idx}`).trim(),
      pid: parsedPid,
      identifiers,
      nudgeName,
      displayName,
      runtime: detectRuntimeBadge(s),
      kind: normalizedKind,
      external: Boolean(s.external),
      repoBasename: extractBasename(repoSource),
      status,
      active,
      quiet,
      activity: (s.activity || s.current_step || s.task || '').trim(),
      touchedFiles,
      activityCount: typeof s.activity_count === 'number' ? s.activity_count : Math.max(1, touchedFiles.length),
    }
  })
}

function matchRosterSeat(
  seat: NormalizedSeat,
  rosterSeats: OstkRosterSeat[],
): OstkRosterSeat | null {
  if (seat.pid !== null) {
    const byPid = rosterSeats.find((r) => r.pid !== null && r.pid === seat.pid)
    if (byPid) return byPid
  }
  if (seat.identifiers.length > 0) {
    const idSet = new Set(seat.identifiers)
    const byIdent = rosterSeats.find((r) => {
      const rSeat = (r.seat || '').trim().toLowerCase()
      const rSession = (r.session || '').trim().toLowerCase()
      const rServing = (r.serving || '').trim().toLowerCase()
      if (rSeat && idSet.has(rSeat)) return true
      if (rSession && idSet.has(rSession)) return true
      if (rServing && idSet.has(rServing)) return true
      const stemMatch = rSeat.match(/^(.+)-p\d+$/)
      if (stemMatch && idSet.has(stemMatch[1])) return true
      return false
    })
    if (byIdent) return byIdent
  }
  return null
}

function computeConflicts(
  payload: SessionsResponse | RawSeat[] | null,
  seats: NormalizedSeat[],
): NormalizedConflict[] {
  const byPath = new Map<string, Set<string>>()

  if (payload && !Array.isArray(payload)) {
    const explicit = [
      ...(Array.isArray(payload.conflicts) ? payload.conflicts : []),
      ...(Array.isArray(payload.file_conflicts) ? payload.file_conflicts : []),
    ]
    for (const c of explicit) {
      const p = (c.path || '').trim()
      if (!p) continue
      const holders = c.seats || c.agents || c.session_ids || []
      if (!Array.isArray(holders) || holders.length < 2) continue
      const set = byPath.get(p) ?? new Set<string>()
      for (const h of holders) {
        if (typeof h === 'string' && h.trim()) set.add(h.trim())
      }
      byPath.set(p, set)
    }
  }

  for (const seat of seats) {
    if (!seat.active) continue
    for (const filePath of seat.touchedFiles) {
      const set = byPath.get(filePath) ?? new Set<string>()
      set.add(seat.nudgeName)
      byPath.set(filePath, set)
    }
  }

  const out: NormalizedConflict[] = []
  for (const [path, holders] of byPath.entries()) {
    if (holders.size >= 2) {
      out.push({ path, seats: Array.from(holders) })
    }
  }
  return out
}

export default function MissionControlFleetStrip() {
  const [sessionsPayload, setSessionsPayload] = useState<SessionsResponse | RawSeat[] | null>(null)
  const [trustStatus, setTrustStatus] = useState<TrustStatusResponse | null>(null)
  const [rosterData, setRosterData] = useState<OstkRosterResponse | null>(null)
  const [trustModalOpen, setTrustModalOpen] = useState(false)
  const [trustSignFeedback, setTrustSignFeedback] = useState<{
    message: string
    manualCommand: string
  } | null>(null)
  const [dogfoodTelemetry, setDogfoodTelemetry] = useState<DogfoodTelemetryResponse | null>(null)
  const [dogfoodOpen, setDogfoodOpen] = useState(false)
  const [digestData, setDigestData] = useState<DigestData | null>(null)
  const [digestOpen, setDigestOpen] = useState(false)
  const [lockedPaths, setLockedPaths] = useState<Record<string, boolean>>({})
  const [lockErrors, setLockErrors] = useState<Record<string, string>>({})
  const [nudgedSeats, setNudgedSeats] = useState<Record<string, boolean>>({})
  const [nudgeErrors, setNudgeErrors] = useState<Record<string, string>>({})

  const loadFleet = useCallback(async () => {
    const [primarySessions, keyStatus, dogfood, roster] = await Promise.all([
      Promise.resolve(api.get<SessionsResponse | RawSeat[]>('/sessions')).catch(() => null),
      Promise.resolve(api.get<TrustStatusResponse>('/secrets/key-status')).catch(() => null),
      Promise.resolve(
        api.get<DogfoodTelemetryResponse>('/dashboard/dogfood-telemetry?days=14'),
      ).catch(() => null),
      Promise.resolve(api.get<OstkRosterResponse>('/secrets/roster')).catch(() => null),
    ])

    let resolvedSessions = primarySessions
    if (resolvedSessions === null) {
      resolvedSessions = await Promise.resolve(
        api.get<SessionsResponse>('/sessions/coordination'),
      ).catch(() => null)
    }

    if (resolvedSessions !== null) {
      setSessionsPayload(resolvedSessions)
      if (!Array.isArray(resolvedSessions) && resolvedSessions.digest) {
        setDigestData(resolvedSessions.digest)
      }
    }
    if (keyStatus !== null) {
      setTrustStatus(keyStatus)
    }
    if (isValidDogfoodTelemetry(dogfood)) {
      setDogfoodTelemetry(dogfood)
    }
    if (isValidOstkRoster(roster)) {
      setRosterData(roster)
    } else {
      setRosterData(null)
    }
  }, [])

  useEffect(() => {
    loadFleet()
    const timer = setInterval(() => {
      if (!document.hidden) loadFleet()
    }, 15000)
    return () => clearInterval(timer)
  }, [loadFleet])

  const seats = useMemo(() => normalizeSeats(sessionsPayload), [sessionsPayload])
  const activeSeats = useMemo(() => seats.filter((s) => s.active), [seats])
  const conflicts = useMemo(
    () => computeConflicts(sessionsPayload, seats),
    [sessionsPayload, seats],
  )

  const ostkUnavailable = useMemo(() => {
    if (!trustStatus) return false
    const nested = trustStatus.ostk_trust
    return trustStatus.ostk_available === false || nested?.ostk_available === false
  }, [trustStatus])

  const humanfileInvalid = useMemo(() => {
    if (!trustStatus || ostkUnavailable) return false
    const nested = trustStatus.ostk_trust
    return trustStatus.humanfile_valid === false || nested?.humanfile_valid === false
  }, [trustStatus, ostkUnavailable])

  const trustInvalid = useMemo(() => {
    if (!trustStatus || ostkUnavailable) return false
    const nested = trustStatus.ostk_trust
    if (trustStatus.humanfile_valid === false || nested?.humanfile_valid === false) return true
    if (trustStatus.ostk_boot_ok === false || nested?.ostk_boot_ok === false) return true
    return false
  }, [trustStatus, ostkUnavailable])

  const handleTrustSigned = async (resp: TrustSignResult) => {
    setTrustSignFeedback(null)
    const refreshed = await Promise.resolve(
      api.get<TrustStatusResponse>('/secrets/key-status'),
    ).catch(() => null)
    if (refreshed !== null) {
      setTrustStatus(refreshed)
    } else if (resp?.trust) {
      setTrustStatus((prev) => ({ ...(prev ?? {}), ...resp.trust }))
    }
  }

  const rosterSummary = useMemo(() => {
    if (!rosterData || !rosterData.available || rosterData.seats.length === 0) return null
    const hasExplicitAttestedCount = typeof rosterData.counts?.attested === 'number'
    const attested = hasExplicitAttestedCount
      ? (rosterData.counts.attested as number)
      : rosterData.seats.filter(
          (r) =>
            r.is_attested === true ||
            r.verdict_category === 'attested' ||
            (r.verdict || '').toUpperCase().includes('VALID[ATTESTED]'),
        ).length
    const consistencyValid = hasExplicitAttestedCount
      ? (typeof rosterData.counts?.valid === 'number' ? rosterData.counts.valid : 0)
      : rosterData.seats.filter(
          (r) =>
            r.verdict_category === 'valid' &&
            r.is_attested !== true &&
            !(r.verdict || '').toUpperCase().includes('VALID[ATTESTED]'),
        ).length
    const impostor = typeof rosterData.counts?.impostor === 'number' ? rosterData.counts.impostor : 0
    const activeCount = rosterData.seats.filter(
      (r) => (r.health || '').toLowerCase() === 'active',
    ).length
    return {
      attested,
      consistencyValid,
      activeCount,
      impostor,
      total: rosterData.counts?.total ?? rosterData.seats.length,
    }
  }, [rosterData])

  const trustTooltip =
    trustStatus?.humanfile_warning ||
    trustStatus?.ostk_trust?.humanfile_warning ||
    (trustInvalid
      ? 'Run ostk trust sign --humanfile to restore verified secret injection.'
      : 'HUMANFILE signature and ostk substrate verified.')

  const handleToggleDigest = async () => {
    const next = !digestOpen
    setDigestOpen(next)
    if (next && !digestData) {
      const fetched = await Promise.resolve(api.get<DigestData>('/sessions/digest')).catch(
        () => null,
      )
      if (fetched) setDigestData(fetched)
    }
  }

  const effectiveDigest = useMemo<DigestData | null>(() => {
    if (
      digestData &&
      Array.isArray(digestData.sessions) &&
      Array.isArray(digestData.closed_tasks_today) &&
      (digestData.sessions.length > 0 || digestData.closed_tasks_today.length > 0)
    ) {
      return digestData
    }
    if (seats.length === 0) return null
    return {
      sessions: seats.map((s) => ({
        session_id: s.key,
        label: s.displayName,
        activity_count: s.activityCount,
        files_touched: s.touchedFiles,
        recent_activity: s.activity,
      })),
      closed_tasks_today: [],
      generated_at: new Date().toISOString(),
    }
  }, [digestData, seats])

  // →3191: only mark the path locked when the backend says it took the
  // lock. A failure shows its reason under the conflict row.
  const handleAcquireLock = async (path: string) => {
    setLockErrors((prev) => {
      const next = { ...prev }
      delete next[path]
      return next
    })
    try {
      await api.post('/agents/locks', { name: path })
      setLockedPaths((prev) => ({ ...prev, [path]: true }))
    } catch (err) {
      const reason = err instanceof Error && err.message ? err.message : 'unknown error'
      setLockErrors((prev) => ({ ...prev, [path]: reason }))
    }
  }

  const handleNudgeAgent = async (conflict: NormalizedConflict) => {
    const targetSeat = conflict.seats[0]
    if (!targetSeat) return
    const key = `${conflict.path}:${targetSeat}`
    setNudgeErrors((prev) => {
      const next = { ...prev }
      delete next[key]
      return next
    })
    const peers = conflict.seats.slice(1).join(', ')
    const message = peers
      ? `File conflict detected on ${conflict.path} with ${peers}. Coordinate or yield lock.`
      : `File conflict detected on ${conflict.path}. Coordinate or yield lock.`
    try {
      await api.post(`/agents/${encodeURIComponent(targetSeat)}/nudge`, { message })
      setNudgedSeats((prev) => ({ ...prev, [key]: true }))
    } catch (err) {
      const reason = err instanceof Error && err.message ? err.message : 'unknown error'
      setNudgeErrors((prev) => ({ ...prev, [key]: reason }))
    }
  }

  const dogfoodWindowDays =
    typeof dogfoodTelemetry?.window_days === 'number' && dogfoodTelemetry.window_days > 0
      ? dogfoodTelemetry.window_days
      : 14
  const supervisedPct = dogfoodTelemetry
    ? Math.round(dogfoodTelemetry.supervised_ratio * 100)
    : 0
  const dogfoodRepos = useMemo(() => {
    if (!dogfoodTelemetry?.by_repo || typeof dogfoodTelemetry.by_repo !== 'object') return []
    return Object.entries(dogfoodTelemetry.by_repo)
  }, [dogfoodTelemetry])

  const hasSecondaryMetrics = Boolean(rosterSummary || dogfoodTelemetry)
  const hasBodyContent = Boolean(
    hasSecondaryMetrics ||
      (trustSignFeedback && humanfileInvalid) ||
      conflicts.length > 0 ||
      seats.length > 0 ||
      digestOpen,
  )

  return (
    <section
      data-testid="mission-control-strip"
      className="mb-6 rounded-2xl border border-slate-200/90 dark:border-slate-800 bg-white/80 dark:bg-slate-900/70 p-4 shadow-sm"
    >
      <div
        data-testid="mission-control-header"
        className={`flex flex-wrap items-center justify-between gap-3 ${
          hasBodyContent ? 'pb-3 border-b border-slate-200/80 dark:border-slate-800' : ''
        }`}
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <div className="flex items-center gap-1.5 mr-0.5">
            <Icon name="radar" className="text-blue-600 dark:text-blue-400" size={18} />
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-800 dark:text-slate-100">
              Dashboard
            </span>
          </div>
          <span
            data-testid="mission-control-active-seats-pill"
            className="inline-flex items-center gap-1.5 rounded-full bg-slate-100 dark:bg-slate-800 px-2.5 py-0.5 text-xs font-medium text-slate-700 dark:text-slate-300"
          >
            <span
              className={`inline-block h-2 w-2 rounded-full ${
                activeSeats.length > 0
                  ? 'bg-emerald-500 dark:bg-emerald-400'
                  : 'bg-slate-400 dark:bg-slate-500'
              }`}
            />
            {activeSeats.length} active {activeSeats.length === 1 ? 'seat' : 'seats'}
          </span>
          {!ostkUnavailable && (
            <span
              data-testid="mission-control-trust-pill"
              title={trustTooltip}
              className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-medium ${
                trustInvalid
                  ? 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300'
                  : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
              }`}
            >
              <Icon name={trustInvalid ? 'warning' : 'verified_user'} size={13} />
              {trustInvalid ? 'HUMANFILE signature needs ostk trust sign' : 'ostk verified'}
            </span>
          )}
          {humanfileInvalid && (
            <button
              type="button"
              onClick={() => setTrustModalOpen(true)}
              data-testid="mission-control-resign-btn"
              style={{ backgroundColor: 'var(--color-accent)' }}
              className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs font-medium text-white hover:opacity-90 transition-opacity"
            >
              <Icon name="key" size={12} />
              Re-sign HUMANFILE
            </button>
          )}
          {rosterSummary && rosterSummary.impostor > 0 && (
            <span
              data-testid="mission-control-impostor-badge"
              className="inline-flex items-center gap-1 rounded-full border border-rose-500/50 bg-rose-500/15 px-2.5 py-0.5 text-xs font-bold uppercase tracking-wide text-rose-700 dark:text-rose-300"
            >
              <Icon name="gpp_bad" size={13} />
              IMPOSTOR SEAT DETECTED
            </span>
          )}
        </div>

        <button
          type="button"
          data-testid="toggle-today-digest"
          aria-expanded={digestOpen}
          onClick={handleToggleDigest}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors"
        >
          <Icon name="history" size={14} />
          Today across sessions
        </button>
      </div>

      {hasSecondaryMetrics && (
        <div
          data-testid="mission-control-metrics-bar"
          className="mt-3 flex flex-wrap items-center gap-2"
        >
          {rosterSummary && (
            <span
              data-testid="mission-control-roster-pill"
              title={`ostk roster: ${rosterSummary.total} total, ${rosterSummary.attested} attested, ${rosterSummary.consistencyValid} consistency-checked, ${rosterSummary.impostor} impostor`}
              className="inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-200/80 dark:border-slate-700/70 bg-slate-50/80 dark:bg-slate-800/50 px-2.5 py-1 text-xs font-medium text-slate-700 dark:text-slate-300"
            >
              <Icon
                name={rosterSummary.attested > 0 ? 'verified' : 'shield'}
                size={13}
                className={rosterSummary.attested > 0 ? 'text-emerald-500' : 'text-sky-500'}
              />
              {rosterSummary.attested > 0 ? (
                <>
                  <span>Seats: {rosterSummary.attested} attested</span>
                  {rosterSummary.consistencyValid > 0 && (
                    <>
                      <span aria-hidden="true" className="opacity-50">
                        ·
                      </span>
                      <span>{rosterSummary.consistencyValid} consistency-checked</span>
                    </>
                  )}
                </>
              ) : rosterSummary.consistencyValid > 0 ? (
                <span>Seats: {rosterSummary.consistencyValid} consistency-checked (unattested)</span>
              ) : (
                <span>Seats: 0 attested</span>
              )}
              <span aria-hidden="true" className="opacity-50">
                ·
              </span>
              <span>{rosterSummary.activeCount} active</span>
            </span>
          )}
          {dogfoodTelemetry && (
            <button
              type="button"
              data-testid="mission-control-dogfood-pill"
              aria-expanded={dogfoodOpen}
              onClick={() => setDogfoodOpen((prev) => !prev)}
              title={`${dogfoodWindowDays}d Fleet Supervision: tracked fleet spawns vs untracked raw terminal sessions`}
              className="inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-200/80 dark:border-slate-700/70 bg-slate-50/80 dark:bg-slate-800/50 px-2.5 py-1 text-xs text-slate-600 dark:text-slate-300 hover:bg-slate-100/90 dark:hover:bg-slate-800 hover:border-slate-300 dark:hover:border-slate-600 transition-colors"
            >
              <Icon
                name="monitoring"
                size={13}
                className="text-blue-600 dark:text-blue-400 shrink-0"
              />
              <span className="font-semibold text-slate-800 dark:text-slate-100">
                {dogfoodWindowDays}d Fleet Supervision:
              </span>
              <span className="font-medium text-blue-700 dark:text-blue-300">
                {supervisedPct}% supervised
              </span>
              <span aria-hidden="true" className="opacity-50">
                ·
              </span>
              <span>{dogfoodTelemetry.tracked_spawns} spawned</span>
              <span aria-hidden="true" className="opacity-50">
                ·
              </span>
              <span>{dogfoodTelemetry.handoffs_count} handoffs</span>
              <span aria-hidden="true" className="opacity-50">
                ·
              </span>
              <span>{dogfoodTelemetry.verified_merges} merges</span>
              <span aria-hidden="true" className="opacity-50">
                ·
              </span>
              <span>{dogfoodTelemetry.untracked_terminal_sessions} raw terminal sessions</span>
              <Icon
                name={dogfoodOpen ? 'expand_less' : 'expand_more'}
                size={14}
                className="text-slate-400 dark:text-slate-500 ml-0.5"
              />
            </button>
          )}
        </div>
      )}

      {trustSignFeedback && humanfileInvalid && (
        <div
          data-testid="mission-control-trust-sign-feedback"
          style={{
            backgroundColor: 'var(--color-surface, var(--theme-surface))',
            borderColor: 'var(--color-border, var(--theme-border))',
          }}
          className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs"
        >
          <span className="text-amber-700 dark:text-amber-300">{trustSignFeedback.message}</span>
          <code className="rounded bg-amber-500/10 px-2 py-0.5 font-mono text-[11px] text-amber-700 dark:text-amber-200">
            {trustSignFeedback.manualCommand}
          </code>
        </div>
      )}

      {dogfoodTelemetry && dogfoodOpen && (
        <div
          data-testid="mission-control-dogfood-drawer"
          className="mt-3 rounded-xl border border-slate-200/80 dark:border-slate-700/70 bg-slate-50/70 dark:bg-slate-800/40 px-3.5 py-3 text-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 text-slate-700 dark:text-slate-300">
            <span className="font-semibold">
              {dogfoodWindowDays}-day fleet vs raw terminal breakdown
            </span>
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-600 dark:text-slate-400">
              <span>Claude: {dogfoodTelemetry.by_runtime?.claude ?? 0}</span>
              <span aria-hidden="true">·</span>
              <span>Gemini: {dogfoodTelemetry.by_runtime?.gemini ?? 0}</span>
            </div>
          </div>
          {dogfoodRepos.length > 0 && (
            <div className="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-2">
              {dogfoodRepos.map(([repoKey, repoStats]) => (
                <div
                  key={repoKey}
                  className="flex flex-wrap items-center justify-between gap-1.5 rounded-lg border border-slate-200/80 dark:border-slate-700/70 bg-white/90 dark:bg-slate-900/70 px-3 py-2"
                >
                  <span className="font-mono font-medium text-slate-800 dark:text-slate-200">
                    {repoStats.name || repoKey}
                  </span>
                  <span className="text-[11px] text-slate-600 dark:text-slate-400">
                    {Math.round((repoStats.supervised_ratio ?? 0) * 100)}% supervised ·{' '}
                    {repoStats.tracked_spawns ?? 0} spawned · {repoStats.handoffs_count ?? 0}{' '}
                    handoffs · {repoStats.verified_merges ?? 0} merges ·{' '}
                    {repoStats.untracked_terminal_sessions ?? 0} raw
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {conflicts.length > 0 && (
        <div
          data-testid="mission-control-conflict-banner"
          className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5"
        >
          <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-amber-500 dark:text-amber-400 mb-1.5">
            <Icon name="warning" size={15} />
            Active file conflict detected
          </div>
          <div className="space-y-2">
            {conflicts.map((conflict) => {
              const targetSeat = conflict.seats[0] || ''
              const isLocked = Boolean(lockedPaths[conflict.path])
              const lockError = lockErrors[conflict.path]
              const nudgeKey = `${conflict.path}:${targetSeat}`
              const isNudged = Boolean(nudgedSeats[nudgeKey])
              const nudgeError = nudgeErrors[nudgeKey]
              return (
                <div key={conflict.path}>
                <div
                  className="flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                    <span className="font-mono font-medium text-amber-600 dark:text-amber-300">
                      {conflict.path}
                    </span>
                    <span className="text-slate-500">touched by</span>
                    <span className="font-medium text-slate-800 dark:text-slate-200">
                      {conflict.seats.join(' and ')}
                    </span>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <button
                      type="button"
                      onClick={() => handleAcquireLock(conflict.path)}
                      className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/20 px-2.5 py-1 text-xs font-medium text-amber-700 dark:text-amber-200 hover:bg-amber-500/30 transition-colors"
                    >
                      <Icon name="lock" size={13} />
                      {isLocked ? 'Lock Acquired' : 'Acquire Lock'}
                    </button>
                    <button
                      type="button"
                      onClick={() => handleNudgeAgent(conflict)}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700 transition-colors"
                    >
                      <Icon name="notifications_active" size={13} />
                      {isNudged ? 'Nudged' : 'Nudge Agent'}
                    </button>
                  </div>
                </div>
                {lockError && (
                  <p
                    role="alert"
                    data-testid={`lock-error-${conflict.path}`}
                    className="mt-1 text-xs text-rose-600 dark:text-rose-400"
                  >
                    Could not lock {conflict.path}: {lockError}
                  </p>
                )}
                {nudgeError && (
                  <p
                    role="alert"
                    data-testid={`nudge-error-${nudgeKey}`}
                    className="mt-1 text-xs text-rose-600 dark:text-rose-400"
                  >
                    Could not nudge {targetSeat}: {nudgeError}
                  </p>
                )}
                </div>
              )
            })}
          </div>
        </div>
      )}

      {seats.length > 0 && (
        <div className="mt-3.5 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {seats.map((seat) => {
            const matchedRoster = rosterData ? matchRosterSeat(seat, rosterData.seats) : null
            const verdictBadgeCls =
              matchedRoster?.verdict_category === 'impostor'
                ? 'border border-rose-500/40 bg-rose-500/15 text-rose-700 dark:text-rose-300 font-semibold'
                : matchedRoster?.verdict_category === 'attested'
                  ? 'border border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 font-semibold'
                  : matchedRoster?.verdict_category === 'valid'
                    ? 'border border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300 font-medium'
                    : 'border border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300 font-medium'
            const hasMetaBadges = Boolean(
              seat.kind === 'background' ||
                seat.external ||
                matchedRoster ||
                seat.repoBasename ||
                seat.quiet,
            )
            return (
              <div
                key={seat.key}
                data-testid={`mission-control-seat-${seat.key}`}
                className={`rounded-xl border p-3 text-xs transition-colors ${
                  matchedRoster?.verdict_category === 'impostor'
                    ? 'border-rose-500/50 bg-rose-500/5 hover:border-rose-500/70'
                    : 'border-slate-200/80 dark:border-slate-700/70 bg-slate-50/70 dark:bg-slate-800/40 hover:border-slate-300 dark:hover:border-slate-600 hover:bg-slate-50 dark:hover:bg-slate-800/60'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 min-w-0">
                    <span
                      className={`inline-block h-2 w-2 rounded-full shrink-0 ${
                        seat.active
                          ? 'bg-emerald-500 dark:bg-emerald-400'
                          : 'bg-slate-400 dark:bg-slate-500'
                      }`}
                    />
                    <span
                      title={seat.displayName}
                      className="font-medium text-slate-800 dark:text-slate-100 truncate"
                    >
                      {seat.displayName}
                    </span>
                  </div>
                  <span
                    className={`shrink-0 rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${
                      seat.runtime === 'Gemini'
                        ? 'bg-cyan-500/15 text-cyan-700 dark:text-cyan-300'
                        : 'bg-purple-500/15 text-purple-700 dark:text-purple-300'
                    }`}
                  >
                    {seat.runtime}
                  </span>
                </div>

                {hasMetaBadges && (
                  <div className="mt-2 flex flex-wrap items-center gap-1.5">
                    {seat.kind === 'background' ? (
                      <span
                        data-testid="seat-bg-badge"
                        title="Background runtime session (claude --bg)"
                        style={{
                          borderColor: 'var(--color-accent)',
                        }}
                        className="rounded-md border bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-700 dark:text-indigo-300"
                      >
                        bg
                      </span>
                    ) : (
                      seat.external && (
                        <span
                          data-testid="seat-terminal-badge"
                          title="Standalone external terminal session"
                          className="rounded-md border border-slate-200 dark:border-slate-700 bg-white/80 dark:bg-slate-900/60 px-1.5 py-0.5 font-mono text-[10px] font-medium text-slate-600 dark:text-slate-300"
                        >
                          terminal
                        </span>
                      )
                    )}
                    {matchedRoster && (
                      <span
                        data-testid="seat-verdict-badge"
                        className={`rounded-md px-1.5 py-0.5 font-mono text-[10px] ${verdictBadgeCls}`}
                      >
                        {matchedRoster.verdict}
                      </span>
                    )}
                    {seat.repoBasename && (
                      <span
                        data-testid="seat-repo-badge"
                        className="rounded-md border border-slate-200/80 dark:border-slate-700/70 bg-white/80 dark:bg-slate-900/60 px-1.5 py-0.5 font-mono text-[10px] text-slate-600 dark:text-slate-400"
                      >
                        {seat.repoBasename}
                      </span>
                    )}
                    {seat.quiet && (
                      <span
                        data-testid="seat-quiet-badge"
                        className="rounded-md border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300"
                      >
                        quiet
                      </span>
                    )}
                  </div>
                )}

                {seat.activity && (
                  <div className="mt-2 truncate text-slate-600 dark:text-slate-400 leading-relaxed">
                    {seat.activity}
                  </div>
                )}

                {seat.touchedFiles.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {seat.touchedFiles.slice(0, 3).map((file) => (
                      <span
                        key={file}
                        title={file}
                        className="rounded-md border border-slate-200/70 dark:border-slate-700/60 bg-white/80 dark:bg-slate-900/60 px-1.5 py-0.5 font-mono text-[10px] text-slate-600 dark:text-slate-400 truncate max-w-[160px]"
                      >
                        {pathBasename(file) || file}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {digestOpen && (
        <div className="mt-3">
          {effectiveDigest ? (
            <TodayDigestPanel digest={effectiveDigest} />
          ) : (
            <div
              data-testid="today-digest-empty"
              className="rounded-lg border border-blue-500/20 bg-blue-500/5 px-4 py-2.5 text-xs text-slate-500"
            >
              No cross-session activity recorded yet today.
            </div>
          )}
        </div>
      )}
      <TrustSignModal
        open={trustModalOpen}
        onClose={() => setTrustModalOpen(false)}
        warning={trustStatus?.humanfile_warning || trustStatus?.ostk_trust?.humanfile_warning || null}
        onSigned={handleTrustSigned}
        onFailed={(failure) => setTrustSignFeedback(failure)}
      />
    </section>
  )
}
