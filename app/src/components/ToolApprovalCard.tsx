import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { followApproval, showApprovalInChat, stopApproved, type ApprovalAnswer } from '../lib/approvals'

/** Marker the backend puts in the preview of a risky tool call. */
const APPROVAL_MARKER = /\[approval_required tool=([A-Za-z0-9_.-]+) approval_id=([A-Za-z0-9_-]+)\]/

export interface ApprovalRequest {
  tool: string
  approvalId: string
  /** The project it will run in, whichever project is open by then. */
  folder?: string
}

/** Returns the pending approval described by a tool result, or null. */
export function parseApprovalRequest(result: string | undefined): ApprovalRequest | null {
  if (typeof result !== 'string') return null
  const m = APPROVAL_MARKER.exec(result)
  if (!m) return null
  // Only read past the marker: the command itself is quoted before it.
  const folder = /^\s*Project folder: (.+)$/m.exec(result.slice(m.index + m[0].length).split('\n').slice(0, 2).join('\n'))
  return { tool: m[1], approvalId: m[2], ...(folder ? { folder: folder[1] } : {}) }
}

type Decision = 'pending' | 'working' | 'running' | 'approved' | 'failed' | 'denied' | 'error'

interface Props {
  request: ApprovalRequest
  input: Record<string, unknown>
  /** Called after the server accepted the decision. */
  onDecided: (decision: 'approve' | 'deny', request: ApprovalRequest) => void
}

function field(input: Record<string, unknown>, key: string): string {
  const v = input[key]
  return typeof v === 'string' ? v : ''
}

function getApprovalTitle(tool: string): string {
  switch (tool) {
    case 'send_email':
      return 'Send this email?'
    case 'delete_emails':
      return 'Delete these emails?'
    case 'write_file':
    case 'edit_file':
      return 'Save changes to this file?'
    case 'git_commit':
      return 'Create this git commit?'
    case 'chat_monitor':
    case 'run_command':
    default:
      return 'Run this command?'
  }
}

export function ToolApprovalCard({ request, input, onDecided }: Props) {
  const [state, setState] = useState<Decision>('pending')
  const [error, setError] = useState('')

  const purpose = field(input, 'purpose').trim()
  const title = purpose ? `${purpose}?` : getApprovalTitle(request.tool)

  useEffect(() => showApprovalInChat(request.approvalId), [request.approvalId])

  const decide = async (kind: 'approve' | 'deny') => {
    setState('working')
    setError('')
    const url = `/chat/tool-approvals/${encodeURIComponent(request.approvalId)}/${kind}`
    let answer: ApprovalAnswer
    try {
      // The computer runs it, once. The chat then carries on by itself.
      answer = kind === 'approve'
        ? ((await api.post(url, { continue_execution: true })) as ApprovalAnswer)
        : ((await api.post(url)) as ApprovalAnswer)
    } catch {
      setState('error')
      setError('This request has expired or was already used. Ask the assistant to try again.')
      return
    }
    if (kind === 'deny') {
      setState('denied')
      onDecided(kind, request)
      return
    }
    setState('running')
    onDecided(kind, request)
    const outcome = await followApproval(request.approvalId, answer ?? {})
    setError(outcome.error ?? '')
    setState(outcome.succeeded ? 'approved' : 'failed')
  }

  const busy = state === 'working'
  const decided = state !== 'pending' && state !== 'working'

  const renderDetails = () => {
    if (request.tool === 'send_email') {
      return (
        <dl className="text-xs text-slate-700 dark:text-slate-200 space-y-1 mb-3">
          <div><dt className="inline font-medium">To: </dt><dd className="inline">{field(input, 'to')}</dd></div>
          <div><dt className="inline font-medium">Subject: </dt><dd className="inline">{field(input, 'subject')}</dd></div>
          <div>
            <dt className="font-medium">Message:</dt>
            <dd><pre className="whitespace-pre-wrap font-sans max-h-48 overflow-y-auto">{field(input, 'body')}</pre></dd>
          </div>
        </dl>
      )
    }

    if (request.tool === 'delete_emails') {
      const query = field(input, 'query')
      const rawIds = Array.isArray(input.message_ids)
        ? input.message_ids
        : Array.isArray(input.ids)
          ? input.ids
          : []
      const ids = rawIds.map((v) => String(v)).filter(Boolean)
      const explicitCount =
        typeof input.count === 'number'
          ? input.count
          : typeof input.max_results === 'number'
            ? input.max_results
            : ids.length
      const permanent = input.permanent === true

      return (
        <div className="text-xs text-slate-700 dark:text-slate-200 space-y-1 mb-3">
          <dl className="space-y-1">
            {query && (
              <div><dt className="inline font-medium">Query: </dt><dd className="inline font-mono">{query}</dd></div>
            )}
            {ids.length > 0 && (
              <div><dt className="inline font-medium">IDs: </dt><dd className="inline font-mono break-all">{ids.join(', ')}</dd></div>
            )}
            {explicitCount > 0 && (
              <div><dt className="inline font-medium">Count: </dt><dd className="inline">{explicitCount}</dd></div>
            )}
            {!query && ids.length === 0 && explicitCount === 0 && (
              <div><dt className="inline font-medium">Target: </dt><dd className="inline font-mono break-all">{JSON.stringify(input)}</dd></div>
            )}
          </dl>
          {permanent && (
            <div className="mt-1.5 rounded border border-red-300 dark:border-red-700 bg-red-50 dark:bg-red-950/40 px-2 py-1 font-medium text-red-700 dark:text-red-300">
              Permanent deletion: these emails will be deleted permanently and cannot be recovered from Trash.
            </div>
          )}
        </div>
      )
    }

    if (request.tool === 'write_file' || request.tool === 'edit_file') {
      return (
        <dl className="text-xs text-slate-700 dark:text-slate-200 space-y-1 mb-3">
          <div>
            <dt className="inline font-medium">File: </dt>
            <dd className="inline font-mono break-all bg-white/70 dark:bg-slate-900/60 rounded px-1.5 py-0.5">
              {field(input, 'path') || JSON.stringify(input)}
            </dd>
          </div>
        </dl>
      )
    }

    if (request.tool === 'git_commit') {
      return (
        <dl className="text-xs text-slate-700 dark:text-slate-200 space-y-1 mb-3">
          <div>
            <dt className="font-medium mb-1">Commit message:</dt>
            <dd>
              <pre className="whitespace-pre-wrap break-words font-mono text-xs text-slate-800 dark:text-slate-100 bg-white/70 dark:bg-slate-900/60 rounded p-2 max-h-48 overflow-y-auto">
                {field(input, 'message') || JSON.stringify(input)}
              </pre>
            </dd>
          </div>
        </dl>
      )
    }

    return (
      <pre className="mb-3 whitespace-pre-wrap break-all font-mono text-xs text-slate-800 dark:text-slate-100 bg-white/70 dark:bg-slate-900/60 rounded p-2 max-h-48 overflow-y-auto">
        {field(input, 'command') || JSON.stringify(input)}
      </pre>
    )
  }

  return (
    <div
      data-testid="tool-approval-card"
      role="group"
      aria-label={title}
      className="my-2 rounded-lg border border-amber-300 dark:border-amber-600/60 bg-amber-50 dark:bg-amber-900/20 p-3 text-sm"
    >
      <div className="font-medium text-amber-800 dark:text-amber-300 mb-2">{title}</div>
      {renderDetails()}
      {request.folder && (
        <p data-testid="approval-folder" className="mb-3 text-xs text-slate-600 dark:text-slate-300 break-all">In {request.folder}</p>
      )}
      {!decided && (
        <div className="flex gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => decide('approve')}
            className="px-3 py-1 pointer-coarse:min-h-11 pointer-coarse:px-5 rounded-md bg-green-700 hover:bg-green-800 text-white text-xs font-medium disabled:opacity-50"
          >
            Approve
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => decide('deny')}
            className="px-3 py-1 pointer-coarse:min-h-11 pointer-coarse:px-5 rounded-md bg-slate-200 hover:bg-slate-300 dark:bg-slate-700 dark:hover:bg-slate-600 text-slate-800 dark:text-slate-100 text-xs font-medium disabled:opacity-50"
          >
            Deny
          </button>
        </div>
      )}
      {state === 'running' && <div className="flex items-center justify-between gap-3 text-xs text-slate-600 dark:text-slate-300">
          <span role="status">Approved. Running it now.</span>
          <button
            type="button"
            onClick={() => void stopApproved(request.approvalId)}
            className="px-3 py-1 pointer-coarse:min-h-11 pointer-coarse:px-5 rounded-md bg-slate-200 hover:bg-slate-300 dark:bg-slate-700 dark:hover:bg-slate-600 text-slate-800 dark:text-slate-100 text-xs font-medium"
          >
            Stop
          </button>
        </div>}
      {state === 'approved' && <div role="status" className="text-xs text-green-700 dark:text-green-400">Done.</div>}
      {state === 'failed' && (
        <div role="alert" className="text-xs text-red-700 dark:text-red-300 break-words">That didn't work. {error}</div>
      )}
      {state === 'denied' && <div className="text-xs text-slate-600 dark:text-slate-300">Denied. Nothing was run.</div>}
      {state === 'error' && <div role="alert" className="text-xs text-red-600 dark:text-red-400">{error}</div>}
    </div>
  )
}
