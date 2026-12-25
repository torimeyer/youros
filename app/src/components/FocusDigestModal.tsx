import { useEffect, useRef } from 'react'
import Icon from './Icon'

export interface FocusSuppressedItem {
  id?: string
  kind?: string
  type?: string
  title?: string
  body?: string
  text?: string
  message?: string
  created_at?: string
}

export interface FocusCompletedAgent {
  name: string
  status?: string
  summary?: string
  completed_at?: string
}

export interface FocusCompletedTask {
  id?: string
  title: string
  status?: string
}

export interface FocusArtifactItem {
  name: string
  path?: string
  created_at?: string
}

export interface FocusDigestData {
  started_at?: string | null
  ended_at?: string | null
  ended_early?: boolean
  label?: string
  duration_minutes?: number
  actual_minutes?: number
  summary?: string
  suppressed_count?: number
  suppressed_items?: FocusSuppressedItem[]
  completed_agents?: FocusCompletedAgent[]
  completed_tasks?: FocusCompletedTask[]
  artifacts_created?: FocusArtifactItem[]
  activity?: {
    completed_agents?: FocusCompletedAgent[]
    completed_tasks?: FocusCompletedTask[]
  }
}

export interface FocusDigestModalProps {
  open: boolean
  digest: FocusDigestData | null
  onClose: () => void
}

function buildSummaryLine(
  digest: FocusDigestData | null,
  heldCount: number,
  completedCount: number,
): string {
  if (digest?.summary && digest.summary.trim().length > 0) {
    return digest.summary.trim()
  }
  const minutes = digest?.actual_minutes ?? digest?.duration_minutes
  const prefix =
    typeof minutes === 'number' && minutes > 0
      ? `${minutes} minute focus session finished.`
      : 'Your quiet focus session has wrapped up.'
  if (heldCount === 0 && completedCount === 0) {
    return `${prefix} Nothing interrupted your flow.`
  }
  const parts: string[] = []
  if (heldCount > 0) {
    parts.push(`${heldCount} ${heldCount === 1 ? 'alert held' : 'alerts held'}`)
  }
  if (completedCount > 0) {
    parts.push(
      `${completedCount} ${completedCount === 1 ? 'item completed' : 'items completed'}`,
    )
  }
  return `${prefix} ${parts.join(', ')}.`
}

export default function FocusDigestModal({
  open,
  digest,
  onClose,
}: FocusDigestModalProps) {
  const closeRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!open) return
    const timer = window.setTimeout(() => closeRef.current?.focus(), 0)
    return () => window.clearTimeout(timer)
  }, [open])

  useEffect(() => {
    if (!open) return
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [open, onClose])

  if (!open) return null

  const suppressedItems = digest?.suppressed_items ?? []
  const completedAgents =
    digest?.completed_agents ?? digest?.activity?.completed_agents ?? []
  const completedTasks =
    digest?.completed_tasks ?? digest?.activity?.completed_tasks ?? []
  const artifactsCreated = digest?.artifacts_created ?? []
  const totalCompleted =
    completedAgents.length + completedTasks.length + artifactsCreated.length
  const isEmpty = suppressedItems.length === 0 && totalCompleted === 0
  const summaryLine = buildSummaryLine(
    digest,
    suppressedItems.length,
    totalCompleted,
  )

  const handleBackdropClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.target === e.currentTarget) {
      onClose()
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="focus-digest-title"
      data-testid="focus-digest-modal"
      onClick={handleBackdropClick}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
    >
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-lg max-h-[85vh] flex flex-col shadow-2xl overflow-hidden">
        <div className="px-6 pt-6 pb-4 border-b border-slate-100 dark:border-slate-800">
          <div className="flex items-center gap-2.5">
            <span className="w-8 h-8 rounded-full bg-indigo-50 dark:bg-indigo-950/70 text-indigo-600 dark:text-indigo-400 flex items-center justify-center shrink-0">
              <Icon name="check_circle" size={18} />
            </span>
            <h2
              id="focus-digest-title"
              className="text-slate-900 dark:text-white font-semibold text-base"
            >
              Focus session complete
            </h2>
          </div>
          <p className="text-slate-600 dark:text-slate-400 text-sm mt-2">
            {summaryLine}
          </p>
        </div>

        <div className="px-6 py-4 overflow-y-auto space-y-5">
          {isEmpty ? (
            <div className="py-6 text-center rounded-xl bg-slate-50 dark:bg-slate-800/50 border border-slate-100 dark:border-slate-800">
              <Icon
                name="notifications_paused"
                size={24}
                className="text-slate-400 dark:text-slate-500 mb-2"
              />
              <p className="text-sm font-medium text-slate-700 dark:text-slate-300">
                All quiet while you focused.
              </p>
            </div>
          ) : (
            <>
              {suppressedItems.length > 0 && (
                <section aria-label="Held alerts and reminders">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-2">
                    Held alerts &amp; reminders
                  </h3>
                  <ul className="space-y-2">
                    {suppressedItems.map((item, idx) => {
                      const headline =
                        item.title ||
                        item.text ||
                        item.message ||
                        item.type ||
                        'Held notification'
                      const detail = item.body || (item.title ? item.message : undefined)
                      return (
                        <li
                          key={item.id ?? `held-${idx}`}
                          className="rounded-lg bg-slate-50 dark:bg-slate-800/60 border border-slate-200/70 dark:border-slate-700/60 px-3.5 py-2.5"
                        >
                          <div className="text-sm font-medium text-slate-900 dark:text-slate-100">
                            {headline}
                          </div>
                          {detail && (
                            <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
                              {detail}
                            </p>
                          )}
                        </li>
                      )
                    })}
                  </ul>
                </section>
              )}

              {totalCompleted > 0 && (
                <section aria-label="Completed while you focused">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-2">
                    Completed while you focused
                  </h3>
                  <ul className="space-y-2">
                    {completedAgents.map((agent, idx) => (
                      <li
                        key={`agent-${agent.name}-${idx}`}
                        className="rounded-lg bg-emerald-50/60 dark:bg-emerald-950/30 border border-emerald-200/60 dark:border-emerald-800/50 px-3.5 py-2.5"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-sm font-medium text-slate-900 dark:text-slate-100">
                            {agent.name}
                          </span>
                          {agent.status && (
                            <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-emerald-100 dark:bg-emerald-900/60 text-emerald-700 dark:text-emerald-300">
                              {agent.status}
                            </span>
                          )}
                        </div>
                        {agent.summary && (
                          <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
                            {agent.summary}
                          </p>
                        )}
                      </li>
                    ))}
                    {completedTasks.map((task, idx) => (
                      <li
                        key={task.id ?? `task-${idx}`}
                        className="rounded-lg bg-slate-50 dark:bg-slate-800/60 border border-slate-200/70 dark:border-slate-700/60 px-3.5 py-2.5 flex items-center justify-between gap-2"
                      >
                        <span className="text-sm font-medium text-slate-900 dark:text-slate-100">
                          {task.title}
                        </span>
                        {task.status && (
                          <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-700 text-slate-700 dark:text-slate-300">
                            {task.status}
                          </span>
                        )}
                      </li>
                    ))}
                    {artifactsCreated.map((artifact, idx) => (
                      <li
                        key={artifact.path ?? `artifact-${artifact.name}-${idx}`}
                        className="rounded-lg bg-slate-50 dark:bg-slate-800/60 border border-slate-200/70 dark:border-slate-700/60 px-3.5 py-2.5 flex items-center justify-between gap-2"
                      >
                        <span className="text-sm font-medium text-slate-900 dark:text-slate-100">
                          {artifact.name}
                        </span>
                        <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-700 text-slate-700 dark:text-slate-300">
                          file
                        </span>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </>
          )}
        </div>

        <div className="px-6 py-4 border-t border-slate-100 dark:border-slate-800 flex items-center justify-end">
          <button
            ref={closeRef}
            type="button"
            data-testid="focus-digest-close"
            onClick={onClose}
            className="min-h-[40px] px-5 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-medium transition-colors cursor-pointer"
          >
            Done
          </button>
        </div>
      </div>
    </div>
  )
}
