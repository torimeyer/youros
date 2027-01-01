import Icon from './Icon'

export type ChecklistStepStatus = 'pending' | 'in_progress' | 'completed'

export interface ChecklistStep {
  text: string
  status: ChecklistStepStatus
}

export interface TaskChecklistCardProps {
  title: string
  steps: ChecklistStep[]
  /** Optional app name shown as a small badge (for example "Antigravity"). */
  app?: string
  /** True while the AI is still working through the list. */
  live?: boolean
  onOpen?: () => void
  testId?: string
  className?: string
}

export function checklistProgress(steps: ChecklistStep[]): { done: number; total: number; current: ChecklistStep | null } {
  const done = steps.filter((step) => step.status === 'completed').length
  const current =
    steps.find((step) => step.status === 'in_progress') ?? steps.find((step) => step.status !== 'completed') ?? null
  return { done, total: steps.length, current }
}

export function stepsLabel(done: number, total: number): string {
  return `${done} of ${total} ${total === 1 ? 'step' : 'steps'}`
}

/**
 * Tappable Task checklist card: title, "X of Y steps", a progress bar, and the
 * step the AI is on right now. Tapping opens the full checklist.
 */
export function TaskChecklistCard({ title, steps, app, live = false, onOpen, testId = 'task-checklist-card', className = '' }: TaskChecklistCardProps) {
  const { done, total, current } = checklistProgress(steps)
  const pct = total > 0 ? Math.round((done / total) * 100) : 0
  const body = (
    <>
      <div className="flex items-center gap-2">
        <Icon name="checklist" className="text-lg text-blue-600 dark:text-blue-400" />
        <span className="min-w-0 flex-1 truncate text-sm font-semibold text-slate-900 dark:text-white">{title}</span>
        {app && (
          <span
            data-testid={`${testId}-app`}
            className="shrink-0 rounded-full border border-slate-200 bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
          >
            {app}
          </span>
        )}
        {onOpen && <Icon name="chevron_right" className="text-lg text-slate-400" />}
      </div>
      <div className="mt-2 flex items-center gap-2">
        <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800" aria-hidden="true">
          <div className="h-full rounded-full bg-blue-500" style={{ width: `${pct}%` }} />
        </div>
        <span data-testid={`${testId}-progress`} className="shrink-0 text-xs tabular-nums text-slate-600 dark:text-slate-400">
          {stepsLabel(done, total)}
        </span>
      </div>
      {current && (
        <p className="mt-1.5 flex items-center gap-1.5 truncate text-xs text-slate-600 dark:text-slate-400">
          {live && current.status === 'in_progress' && (
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-cyan-500 motion-safe:animate-pulse" aria-hidden="true" />
          )}
          <span className="truncate">{live && current.status === 'in_progress' ? `Now: ${current.text}` : `Next: ${current.text}`}</span>
        </p>
      )}
      {!current && total > 0 && (
        <p className="mt-1.5 text-xs text-emerald-700 dark:text-emerald-400">All steps done</p>
      )}
    </>
  )
  const shell = `block w-full rounded-xl border border-slate-200 bg-white px-3.5 py-3 text-left dark:border-slate-700 dark:bg-slate-900 ${className}`
  if (!onOpen) {
    return (
      <div data-testid={testId} className={shell}>
        {body}
      </div>
    )
  }
  return (
    <button
      type="button"
      data-testid={testId}
      onClick={onOpen}
      aria-label={`Open task list: ${title}, ${stepsLabel(done, total)}`}
      className={`${shell} min-h-[44px] hover:bg-slate-50 dark:hover:bg-slate-800/70 transition-colors cursor-pointer`}
    >
      {body}
    </button>
  )
}

export default TaskChecklistCard
