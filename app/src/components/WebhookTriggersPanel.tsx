import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'

export interface WebhookDelivery {
  delivery_id?: string
  event?: string
  conclusion?: string | null
  status?: string
  received_at?: string
  timestamp?: string
  task_id?: string | null
  summary?: string
}

export interface WebhookRule {
  id: string
  name: string
  source: 'github' | 'generic' | string
  enabled: boolean
  event_filter: string
  conclusion_filter?: string | null
  action: 'create_task' | 'create_task_and_spawn'
  title_template?: string
  repo_path?: string | null
  allowed_authors?: string[]
  max_per_hour?: number
  secret_preview?: string
  secret_masked?: string
  ingest_url?: string
  delivery_count?: number
  recent_deliveries?: WebhookDelivery[]
  created_at?: string
}

interface WebhookTestResult {
  ok?: boolean
  dry_run?: boolean
  matched?: boolean
  action?: string
  preview_title?: string
  message?: string
}

function normalizeWebhookList(raw: unknown): WebhookRule[] {
  if (Array.isArray(raw)) return raw as WebhookRule[]
  if (raw && typeof raw === 'object') {
    const obj = raw as { webhooks?: unknown; triggers?: unknown }
    if (Array.isArray(obj.webhooks)) return obj.webhooks as WebhookRule[]
    if (Array.isArray(obj.triggers)) return obj.triggers as WebhookRule[]
  }
  return []
}

function extractWebhookRecord(raw: unknown): { rule: WebhookRule | null; secret: string | null } {
  if (!raw || typeof raw !== 'object') return { rule: null, secret: null }
  const obj = raw as Record<string, unknown>
  const nested = (obj.webhook ?? obj.trigger) as Record<string, unknown> | undefined
  const secretRaw =
    obj.secret ?? obj.signing_secret ?? nested?.secret ?? nested?.signing_secret
  const secret = typeof secretRaw === 'string' && secretRaw.trim() ? secretRaw.trim() : null
  const candidate = (nested ?? obj) as Partial<WebhookRule>
  const rule =
    typeof candidate.id === 'string' && typeof candidate.name === 'string'
      ? (candidate as WebhookRule)
      : null
  return { rule, secret }
}

function extractError(err: unknown, fallback: string): string {
  if (err && typeof err === 'object' && 'message' in err) {
    const msg = (err as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg
  }
  return fallback
}

export default function WebhookTriggersPanel() {
  const [rules, setRules] = useState<WebhookRule[]>([])
  const [loading, setLoading] = useState(true)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [errorText, setErrorText] = useState<string | null>(null)
  const [createdSecret, setCreatedSecret] = useState<{ name: string; secret: string; ingestUrl?: string } | null>(null)
  const [copiedSecret, setCopiedSecret] = useState(false)
  const [testResults, setTestResults] = useState<Record<string, WebhookTestResult>>({})

  // Create form state
  const [name, setName] = useState('')
  const [source, setSource] = useState<'github' | 'generic'>('github')
  const [eventFilter, setEventFilter] = useState('workflow_run')
  const [conclusionFilter, setConclusionFilter] = useState('failure')
  const [action, setAction] = useState<'create_task' | 'create_task_and_spawn'>('create_task')
  const [allowedAuthorsText, setAllowedAuthorsText] = useState('')

  const loadWebhooks = useCallback(async () => {
    try {
      const res = await api.get<unknown>('/webhooks')
      setRules(normalizeWebhookList(res))
    } catch {
      // Leave empty if endpoint is not yet available
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadWebhooks()
  }, [loadWebhooks])

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmedName = name.trim()
    if (!trimmedName || creating) return
    setCreating(true)
    setErrorText(null)
    setCopiedSecret(false)

    const allowedAuthors = allowedAuthorsText
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)

    try {
      const res = await api.post<unknown>(
        '/webhooks',
        {
          name: trimmedName,
          source,
          event_filter: eventFilter.trim() || '*',
          conclusion_filter: conclusionFilter.trim() || null,
          action,
          allowed_authors: action === 'create_task_and_spawn' ? allowedAuthors : [],
          enabled: true,
          confirm: true,
        },
        { headers: { 'X-YourOS-Confirm': '1' } },
      )
      const { rule, secret } = extractWebhookRecord(res)
      if (rule) {
        setRules((prev) => [rule, ...prev.filter((r) => r.id !== rule.id)])
      } else {
        await loadWebhooks()
      }
      if (secret) {
        setCreatedSecret({
          name: rule?.name ?? trimmedName,
          secret,
          ingestUrl: rule?.ingest_url,
        })
      }
      setName('')
      setAllowedAuthorsText('')
    } catch (err) {
      setErrorText(extractError(err, 'Could not create webhook trigger.'))
    } finally {
      setCreating(false)
    }
  }

  const handleToggle = async (rule: WebhookRule) => {
    if (busyId) return
    setBusyId(rule.id)
    setErrorText(null)
    try {
      const updated = await api.patch<unknown>(
        `/webhooks/${encodeURIComponent(rule.id)}`,
        { enabled: !rule.enabled, confirm: true },
        { headers: { 'X-YourOS-Confirm': '1' } },
      )
      const { rule: nextRule } = extractWebhookRecord(updated)
      setRules((prev) =>
        prev.map((item) =>
          item.id === rule.id ? (nextRule ?? { ...item, enabled: !item.enabled }) : item,
        ),
      )
    } catch (err) {
      setErrorText(extractError(err, 'Could not update webhook trigger.'))
    } finally {
      setBusyId(null)
    }
  }

  const handleTest = async (rule: WebhookRule) => {
    if (busyId) return
    setBusyId(rule.id)
    setErrorText(null)
    try {
      const res = await api.post<WebhookTestResult>(
        `/webhooks/${encodeURIComponent(rule.id)}/test`,
        {},
      )
      setTestResults((prev) => ({
        ...prev,
        [rule.id]: res && typeof res === 'object' ? res : { ok: true, dry_run: true },
      }))
    } catch (err) {
      setErrorText(extractError(err, 'Could not run dry-run test.'))
    } finally {
      setBusyId(null)
    }
  }

  const handleDelete = async (rule: WebhookRule) => {
    if (busyId) return
    setBusyId(rule.id)
    setErrorText(null)
    try {
      await api.delete(`/webhooks/${encodeURIComponent(rule.id)}`, {
        headers: { 'X-YourOS-Confirm': '1' },
      })
      setRules((prev) => prev.filter((item) => item.id !== rule.id))
    } catch (err) {
      setErrorText(extractError(err, 'Could not delete webhook trigger.'))
    } finally {
      setBusyId(null)
    }
  }

  const handleCopySecret = async () => {
    if (!createdSecret) return
    try {
      await navigator.clipboard?.writeText(createdSecret.secret)
      setCopiedSecret(true)
      setTimeout(() => setCopiedSecret(false), 2500)
    } catch {
      // Clipboard may be unavailable in some browsers
    }
  }

  return (
    <div
      id="section-webhooks"
      data-testid="webhook-triggers-panel"
      className="bg-white dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-xl space-y-3.5"
    >
      <div>
        <h2 className="text-base font-semibold text-slate-900 dark:text-white">Webhook triggers</h2>
        <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
          Turn signed GitHub or local events into tasks automatically. Every incoming delivery is verified with its signing secret before anything runs.
        </p>
        <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
          Webhooks accept deliveries sent on your local Mac, over Tailscale, or through a tunnel you configure. yourOS does not expose your Mac to the public internet on its own.
        </p>
      </div>

      {/* One-time signing secret banner */}
      {createdSecret && (
        <div
          data-testid="webhook-created-secret"
          className="rounded-lg border border-amber-500/40 bg-amber-50 dark:bg-amber-950/30 p-3 space-y-2"
        >
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs font-semibold text-amber-900 dark:text-amber-200">
              Signing secret for {createdSecret.name} (shown once)
            </p>
            <button
              type="button"
              onClick={() => setCreatedSecret(null)}
              className="text-xs text-amber-800 dark:text-amber-300 hover:underline"
            >
              Dismiss
            </button>
          </div>
          <p className="text-xs text-amber-800 dark:text-amber-300">
            Copy this signing secret now. It will not be shown again.
          </p>
          <div className="flex items-center gap-2">
            <code className="flex-1 min-w-0 break-all rounded bg-white dark:bg-slate-900 border border-amber-300 dark:border-amber-800 px-2.5 py-1.5 font-mono text-xs text-slate-900 dark:text-slate-100">
              {createdSecret.secret}
            </code>
            <button
              type="button"
              onClick={() => void handleCopySecret()}
              className="px-2.5 py-1.5 rounded-md bg-amber-600 hover:bg-amber-500 text-white text-xs font-medium shrink-0"
            >
              {copiedSecret ? 'Copied' : 'Copy'}
            </button>
          </div>
        </div>
      )}

      {/* Create form */}
      <form onSubmit={(e) => void handleCreate(e)} className="space-y-2.5 pt-2 border-t border-slate-200 dark:border-slate-800">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <div>
            <label htmlFor="webhook-name-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Trigger name
            </label>
            <input
              id="webhook-name-input"
              data-testid="webhook-name-input"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. GitHub CI failures"
              className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
            />
          </div>
          <div>
            <label htmlFor="webhook-source-select" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Source
            </label>
            <select
              id="webhook-source-select"
              data-testid="webhook-source-select"
              value={source}
              onChange={(e) => setSource(e.target.value as 'github' | 'generic')}
              className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
            >
              <option value="github">GitHub</option>
              <option value="generic">Generic signed JSON</option>
            </select>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <div>
            <label htmlFor="webhook-event-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Event filter
            </label>
            <input
              id="webhook-event-input"
              data-testid="webhook-event-input"
              type="text"
              value={eventFilter}
              onChange={(e) => setEventFilter(e.target.value)}
              placeholder="workflow_run"
              className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
            />
          </div>
          <div>
            <label htmlFor="webhook-conclusion-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Conclusion filter (optional)
            </label>
            <input
              id="webhook-conclusion-input"
              data-testid="webhook-conclusion-input"
              type="text"
              value={conclusionFilter}
              onChange={(e) => setConclusionFilter(e.target.value)}
              placeholder="failure"
              className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
            />
          </div>
        </div>

        <div>
          <label htmlFor="webhook-action-select" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
            Action when matched
          </label>
          <select
            id="webhook-action-select"
            data-testid="webhook-action-select"
            value={action}
            onChange={(e) => setAction(e.target.value as 'create_task' | 'create_task_and_spawn')}
            className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
          >
            <option value="create_task">Create task (default)</option>
            <option value="create_task_and_spawn">Create task and start builder</option>
          </select>
          {action === 'create_task_and_spawn' && (
            <div className="mt-2 space-y-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 p-2.5">
              <p className="text-xs text-slate-600 dark:text-slate-300">
                Starting a builder automatically requires Independent review before merge to be turned on and at least one allowed author below. Otherwise events safely fall back to creating a task only.
              </p>
              <div>
                <label htmlFor="webhook-authors-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
                  Allowed authors (comma-separated usernames)
                </label>
                <input
                  id="webhook-authors-input"
                  data-testid="webhook-authors-input"
                  type="text"
                  value={allowedAuthorsText}
                  onChange={(e) => setAllowedAuthorsText(e.target.value)}
                  placeholder="octocat, teammate"
                  className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
                />
              </div>
            </div>
          )}
        </div>

        <button
          type="submit"
          data-testid="webhook-create-btn"
          disabled={creating || !name.trim()}
          className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
        >
          {creating ? 'Creating...' : 'Create trigger'}
        </button>
      </form>

      {errorText && (
        <p role="alert" data-testid="webhook-error" className="text-xs text-rose-600 dark:text-rose-400">
          {errorText}
        </p>
      )}

      {/* Existing rules */}
      <div className="pt-2 border-t border-slate-200 dark:border-slate-800 space-y-2">
        {loading ? (
          <p className="text-xs text-slate-500">Loading webhook triggers...</p>
        ) : rules.length === 0 ? (
          <p className="text-xs text-slate-500">No webhook triggers yet.</p>
        ) : (
          <ul className="space-y-2">
            {rules.map((rule) => {
              const testRes = testResults[rule.id]
              const isBusy = busyId === rule.id
              return (
                <li
                  key={rule.id}
                  data-testid={`webhook-rule-${rule.id}`}
                  className="rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50/70 dark:bg-slate-900/50 p-3 space-y-2"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-medium text-slate-900 dark:text-white">
                          {rule.name}
                        </span>
                        <span className="text-[11px] px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                          {rule.source}
                        </span>
                        <span className="text-[11px] px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-700 dark:text-blue-300">
                          {rule.action === 'create_task_and_spawn' ? 'Create task and start builder' : 'Create task'}
                        </span>
                      </div>
                      <p className="text-xs text-slate-600 dark:text-slate-400 mt-1 font-mono break-all">
                        Event: {rule.event_filter}
                        {rule.conclusion_filter ? ` (conclusion: ${rule.conclusion_filter})` : ''}
                      </p>
                      <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                        Endpoint: /api/webhooks/ingest/{rule.id}
                        {typeof rule.delivery_count === 'number' ? ` | ${rule.delivery_count} deliveries` : ''}
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        role="switch"
                        aria-checked={rule.enabled}
                        aria-label={`Toggle ${rule.name}`}
                        data-testid={`webhook-toggle-${rule.id}`}
                        disabled={isBusy}
                        onClick={() => void handleToggle(rule)}
                        className={`relative w-10 h-5 rounded-full transition-colors ${
                          rule.enabled ? 'bg-blue-500' : 'bg-slate-300 dark:bg-slate-700'
                        }`}
                      >
                        <span
                          className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full shadow-sm transition-transform ${
                            rule.enabled ? 'translate-x-5' : ''
                          }`}
                        />
                      </button>
                      <button
                        type="button"
                        data-testid={`webhook-test-${rule.id}`}
                        disabled={isBusy}
                        onClick={() => void handleTest(rule)}
                        className="px-2 py-1 rounded-md text-xs font-medium border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:border-blue-500 transition-colors"
                      >
                        Test
                      </button>
                      <button
                        type="button"
                        data-testid={`webhook-delete-${rule.id}`}
                        disabled={isBusy}
                        onClick={() => void handleDelete(rule)}
                        className="px-2 py-1 rounded-md text-xs font-medium border border-rose-300 dark:border-rose-800/70 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-950/60 transition-colors"
                      >
                        Delete
                      </button>
                    </div>
                  </div>

                  {testRes && (
                    <div
                      data-testid={`webhook-test-result-${rule.id}`}
                      className="rounded-md border border-emerald-500/30 bg-emerald-50 dark:bg-emerald-950/20 px-2.5 py-1.5 text-xs text-emerald-800 dark:text-emerald-300"
                    >
                      Dry-run preview: {testRes.preview_title || testRes.message || 'Matched rule cleanly. No task or agent was started.'}
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </div>
    </div>
  )
}
