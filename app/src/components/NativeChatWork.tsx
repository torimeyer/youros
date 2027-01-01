import { useEffect, useState } from 'react'
import { api, ApiError } from '../lib/api'
import type { LiveChat, LiveChatPage } from '../lib/liveChats'
import TaskChecklistCard from './TaskChecklistCard'
import type { TaskPlan } from './TodoListPanel'
import Icon from './Icon'

export function PlanCard({ plan, app, onOpen, testId }: {
  plan: TaskPlan
  app?: string
  onOpen?: () => void
  testId?: string
}) {
  return <TaskChecklistCard title={plan.title || 'Task'} app={app} testId={testId}
    steps={plan.todos.map(todo => ({ text: todo.subject, status: todo.status }))}
    live={plan.todos.some(todo => todo.status === 'in_progress')} onOpen={onOpen} />
}

interface NativeTask {
  key: string
  source: string
  app_label: string
  session_id: string
  task_plan?: TaskPlan
}

export function NativeTasks({ onOpen }: { onOpen: (url: string) => void }) {
  const [rows, setRows] = useState<NativeTask[]>([])
  useEffect(() => {
    let disposed = false
    let timer: ReturnType<typeof setTimeout>
    async function refresh() {
      if (!document.hidden) {
        try {
          const data = await api.get<{native_tasks?: NativeTask[]}>('/sessions/chats?include_tasks=true')
          if (!disposed) setRows((data.native_tasks ?? []).filter(row => row.task_plan?.todos.length))
        } catch (err) {
          if (disposed) return
          setRows([])
          if (err instanceof ApiError && err.status === 403) return
        }
      }
      if (!disposed) timer = setTimeout(refresh, 10000)
    }
    void refresh()
    return () => { disposed = true; clearTimeout(timer) }
  }, [])
  if (!rows.length) return null
  return <section aria-label="AI checklists" className="mb-4">
    <h2 className="mb-2 text-base font-semibold">AI checklists</h2>
    <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
      {rows.map(row => <PlanCard key={row.key} plan={row.task_plan!} app={row.app_label}
        onOpen={() => onOpen(row.source === 'youros'
          ? '/chat?tab=' + encodeURIComponent(row.session_id)
          : '/chat?live=' + encodeURIComponent(row.key))} />)}
    </div>
  </section>
}

export function NativeReply({ chat, page, refresh }: {chat: LiveChat; page: LiveChatPage; refresh: () => void}) {
  const [draft, setDraft] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [submitted, setSubmitted] = useState<LiveChatPage>()
  const busy = page.replying || submitted === page
  const locked = (page.state ?? chat.state) === 'working' || page.open_in_app || page.owned_by_process
  const linked = page.antigravity_store === 'antigravity'
  async function send() {
    if (pending || (!busy && (!draft.trim() || locked || !page.can_reply))) return
    setPending(true)
    setError('')
    try {
      const path = '/sessions/chats/' + chat.source + '/' + encodeURIComponent(chat.id)
      if (busy) await api.post(path + '/stop')
      else {
        await api.post(path + '/reply', { message: draft.trim() })
        setDraft('')
        setSubmitted(page)
      }
      refresh()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not reach this chat. Check the conversation before trying again.')
    } finally {
      setPending(false)
    }
  }
  return <div className="shrink-0 px-3 py-1 text-sm text-slate-700 dark:text-slate-200">
    {error || page.reply_error ? <p role="alert">{error || page.reply_error}</p> : null}
    {locked && !busy ? <p role="status">{page.open_in_app ? 'Open in' : 'Working in'} {chat.app}. Reply when the chat is free.</p>
      : busy || page.can_reply ? <>
        {linked && <p>{page.linked_chat_id ? 'Replies go to the linked Antigravity CLI chat.' : 'Replying starts a linked Antigravity CLI chat. The desktop chat stays unchanged.'}</p>}
        <form onSubmit={event => { event.preventDefault(); void send() }}
          className="flex items-center rounded-3xl border border-slate-300 px-1 dark:border-slate-600">
          <input data-testid="native-reply" aria-label="Reply" value={draft} disabled={busy || pending}
            onChange={event => setDraft(event.target.value)} placeholder={busy ? 'Working…' : 'Reply in ' + chat.app}
            className="h-11 min-w-0 flex-1 bg-transparent px-3 text-base" />
          <button type="submit" data-testid="native-send" aria-label={busy ? 'Stop reply' : 'Send reply'}
            disabled={pending || (!busy && !draft.trim())}
            className="flex h-11 w-11 items-center justify-center rounded-full bg-blue-600 text-white disabled:opacity-50">
            <Icon name={busy ? 'stop' : 'arrow_upward'} />
          </button>
        </form>
      </> : <p>Reply in {chat.app}.</p>}
  </div>
}
