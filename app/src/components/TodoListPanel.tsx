import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'

export interface Todo {
  subject: string
  status: 'pending' | 'in_progress' | 'completed'
  activeForm?: string
  group?: string
  minutes?: number
}

export interface TaskPlan {
  title?: string
  todos: Todo[]
}

export function TodoListPanel({ title, todos, initiallyOpen }: TaskPlan & { initiallyOpen?: boolean }) {
  // On a phone the full list hides the conversation, so it starts as one line.
  const [open, setOpen] = useState(
    () => initiallyOpen ?? !(typeof window !== 'undefined' && window.matchMedia?.('(max-width: 1023px)')?.matches),
  )
  const list = useRef<HTMLOListElement>(null)
  const current = todos.findIndex(t => t.status === 'in_progress')
  useEffect(() => {
    const box = list.current
    const row = box?.children[current] as HTMLElement | undefined
    if (box && row && (row.offsetTop < box.scrollTop || row.offsetTop + row.offsetHeight > box.scrollTop + box.clientHeight)) {
      box.scrollTop = Math.max(0, row.offsetTop - 40)
    }
  }, [current, open])
  if (!todos.length) return null
  const left = todos.filter(t => t.status !== 'completed')
  const done = todos.length - left.length
  const minutes = left.reduce((sum, t) => sum + (t.minutes ?? 2), 0)
  return (
    <aside data-testid="todo-list-panel" aria-label="Steps"
      className="task-plan flex min-h-0 min-w-0 flex-col overflow-hidden border-slate-200 bg-slate-50 text-slate-800 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-100">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
        className="shrink-0 w-full text-left px-4 py-3 hover:bg-slate-500/5">
        <span className="flex items-center gap-2 text-sm font-semibold">
          <span className="truncate flex-1">{title || 'Steps'}</span>
          <span aria-hidden>{open ? '▾' : '▸'}</span>
        </span>
        <span role="status" className="block text-xs mt-1 text-slate-600 dark:text-slate-300">
          {done} of {todos.length} steps done ({Math.round(100 * done / todos.length)}%), {left.length} left, ~{minutes}m remaining
        </span>
        {!open && current >= 0 && (
          <span data-testid="current-step" className="block truncate text-xs mt-1 text-slate-800 dark:text-slate-100">
            Now: {todos[current].activeForm || todos[current].subject}
          </span>
        )}
        <progress aria-label="Steps completed" value={done} max={todos.length} className="block w-full h-1 mt-2 accent-pink-500" />
      </button>
      {open && <ol ref={list} className="relative min-h-0 overflow-y-auto px-3 pb-3 text-sm">
        {todos.map((todo, i) => {
          const active = todo.status === 'in_progress'
          const complete = todo.status === 'completed'
          return <li key={i} data-testid={`todo-item-${todo.status}`} aria-current={active ? 'step' : undefined}>
            {todo.group && todo.group !== todos[i-1]?.group && <h4 className="px-1 pt-3 pb-1 font-semibold break-words">{todo.group}</h4>}
            <div className={`flex gap-2 p-1.5 rounded-lg ${active ? 'bg-pink-500/10 font-medium' : complete ? 'text-slate-500 dark:text-slate-400' : ''}`}>
              <span className={complete ? 'text-emerald-600 dark:text-emerald-400' : active ? 'text-pink-600 dark:text-pink-400' : 'text-slate-400'} aria-hidden>
                {complete ? '✓' : active ? '◔' : '▸'}
              </span>
              <span className="sr-only">{todo.status.replace('_', ' ')}</span>
              <span className="min-w-0 flex-1 break-words">{i + 1}. {active && todo.activeForm ? todo.activeForm : todo.subject}</span>
              <span className="text-xs leading-5 text-slate-500 dark:text-slate-400">~{todo.minutes ?? 2}m</span>
            </div>
          </li>
        })}
      </ol>}
    </aside>
  )
}

// Key this component by owner so neither stale fetches nor collapsed state
// can cross conversations. Rehydrate when a stream ends or a tab reopens.
export function LiveTaskPlan({kind, owner, live, frame}: {
  kind: 'chat' | 'agent'
  owner: string
  live: boolean
  frame?: TaskPlan
}) {
  const [plan, setPlan] = useState<TaskPlan>()
  const version = useRef(0)
  useEffect(() => {
    if (frame) {
      version.current++
      setPlan(frame)
    }
  }, [frame])
  useEffect(() => {
    let disposed = false
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      const request = ++version.current
      try {
        const data = await api.get<TaskPlan>(`/task-plan/${kind}?key=${encodeURIComponent(owner)}`)
        if (!disposed && version.current === request && Array.isArray(data?.todos) && data.todos.length) setPlan(data)
      } catch (error) {
        // An older backend has no plan endpoint. Keep receiving live frames.
        if ((error as {status?: number})?.status === 404) return
      }
      if (!disposed && live) timer = setTimeout(refresh, 3000)
    }
    void refresh()
    return () => {
      disposed = true
      clearTimeout(timer)
    }
  }, [owner, kind, live])
  return plan ? <TodoListPanel {...plan} /> : null
}
