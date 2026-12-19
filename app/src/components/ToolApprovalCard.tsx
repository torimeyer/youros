import { useState } from 'react'
import { api } from '../lib/api'

/** Marker the backend puts in the preview of a risky tool call. */
const APPROVAL_MARKER = /\[approval_required tool=([A-Za-z0-9_.-]+) approval_id=([A-Za-z0-9_-]+)\]/

export interface ApprovalRequest {
  tool: string
  approvalId: string
}

/** Returns the pending approval described by a tool result, or null. */
export function parseApprovalRequest(result: string | undefined): ApprovalRequest | null {
  if (typeof result !== 'string') return null
  const m = APPROVAL_MARKER.exec(result)
  return m ? { tool: m[1], approvalId: m[2] } : null
}

type Decision = 'pending' | 'working' | 'approved' | 'denied' | 'error'

interface Props {
  request: ApprovalRequest
  input: Record<string, unknown>
  /** Called after the server accepted the decision. Sends the follow-up chat message. */
  onDecided: (decision: 'approve' | 'deny', request: ApprovalRequest) => void
}

function field(input: Record<string, unknown>, key: string): string {
  const v = input[key]
  return typeof v === 'string' ? v : ''
}

export function ToolApprovalCard({ request, input, onDecided }: Props) {
  const [state, setState] = useState<Decision>('pending')
  const [error, setError] = useState('')

  const isEmail = request.tool === 'send_email'
  const title = isEmail ? 'Send this email?' : 'Run this command?'

  const decide = async (kind: 'approve' | 'deny') => {
    setState('working')
    setError('')
    try {
      await api.post(`/chat/tool-approvals/${encodeURIComponent(request.approvalId)}/${kind}`)
    } catch {
      setState('error')
      setError('This request has expired or was already used. Ask the assistant to try again.')
      return
    }
    setState(kind === 'approve' ? 'approved' : 'denied')
    onDecided(kind, request)
  }

  const busy = state === 'working'
  const decided = state === 'approved' || state === 'denied' || state === 'error'

  return (
    <div
      data-testid="tool-approval-card"
      role="group"
      aria-label={title}
      className="my-2 rounded-lg border border-amber-300 dark:border-amber-600/60 bg-amber-50 dark:bg-amber-900/20 p-3 text-sm"
    >
      <div className="font-medium text-amber-800 dark:text-amber-300 mb-2">{title}</div>
      {isEmail ? (
        <dl className="text-xs text-slate-700 dark:text-slate-200 space-y-1 mb-3">
          <div><dt className="inline font-medium">To: </dt><dd className="inline">{field(input, 'to')}</dd></div>
          <div><dt className="inline font-medium">Subject: </dt><dd className="inline">{field(input, 'subject')}</dd></div>
          <div>
            <dt className="font-medium">Message:</dt>
            <dd><pre className="whitespace-pre-wrap font-sans max-h-48 overflow-y-auto">{field(input, 'body')}</pre></dd>
          </div>
        </dl>
      ) : (
        <pre className="mb-3 whitespace-pre-wrap break-all font-mono text-xs text-slate-800 dark:text-slate-100 bg-white/70 dark:bg-slate-900/60 rounded p-2 max-h-48 overflow-y-auto">
          {field(input, 'command')}
        </pre>
      )}
      {!decided && (
        <div className="flex gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => decide('approve')}
            className="px-3 py-1 rounded-md bg-green-600 hover:bg-green-700 text-white text-xs font-medium disabled:opacity-50"
          >
            Approve
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => decide('deny')}
            className="px-3 py-1 rounded-md bg-slate-200 hover:bg-slate-300 dark:bg-slate-700 dark:hover:bg-slate-600 text-slate-800 dark:text-slate-100 text-xs font-medium disabled:opacity-50"
          >
            Deny
          </button>
        </div>
      )}
      {state === 'approved' && <div className="text-xs text-green-700 dark:text-green-400">Approved. Running it now.</div>}
      {state === 'denied' && <div className="text-xs text-slate-600 dark:text-slate-300">Denied. Nothing was run.</div>}
      {state === 'error' && <div role="alert" className="text-xs text-red-600 dark:text-red-400">{error}</div>}
    </div>
  )
}
