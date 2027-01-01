import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { getHostPlatformCopy } from '../lib/hostPlatformCopy'

export interface SecretProxyRule {
  id: string
  name: string
  secret_name: string
  allowed_hosts: string[]
  allowed_methods: string[]
  allowed_path_prefixes?: string[]
  inject_header: string
  inject_prefix: string
  enabled: boolean
  created_at?: string
}

const HTTP_METHOD_OPTIONS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'] as const

function normalizeRuleList(raw: unknown): SecretProxyRule[] {
  if (Array.isArray(raw)) return raw as SecretProxyRule[]
  if (raw && typeof raw === 'object') {
    const obj = raw as { rules?: unknown }
    if (Array.isArray(obj.rules)) return obj.rules as SecretProxyRule[]
  }
  return []
}

function normalizeSecretNames(raw: unknown): string[] {
  if (!raw || typeof raw !== 'object') return []
  const obj = raw as { secrets?: unknown; keys?: unknown }
  const names = new Set<string>()
  if (Array.isArray(obj.secrets)) {
    for (const item of obj.secrets) {
      if (typeof item === 'string' && item.trim()) {
        names.add(item.trim())
      } else if (item && typeof item === 'object' && typeof (item as { name?: unknown }).name === 'string') {
        const n = (item as { name: string }).name.trim()
        if (n) names.add(n)
      }
    }
  }
  if (Array.isArray(obj.keys)) {
    for (const item of obj.keys) {
      if (typeof item === 'string' && item.trim()) names.add(item.trim())
    }
  }
  return Array.from(names)
}

function extractRule(raw: unknown): SecretProxyRule | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const candidate = (obj.rule ?? obj) as Partial<SecretProxyRule>
  if (typeof candidate.id === 'string' && typeof candidate.name === 'string') {
    return candidate as SecretProxyRule
  }
  return null
}

function extractError(err: unknown, fallback: string): string {
  if (err && typeof err === 'object' && 'message' in err) {
    const msg = (err as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg
  }
  return fallback
}

const approvalActions: Record<string, string> = {
  'review.confirm': 'Confirm a review requirement',
  'review.override': 'Merge anyway',
  'review.disable': 'Turn off independent review',
  'trust.sign': 'Sign HUMANFILE',
  'proxy.create': 'Create a secret proxy rule',
  'proxy.edit': 'Edit a secret proxy rule',
  'proxy.delete': 'Delete a secret proxy rule',
  'review.policy': 'Change independent review settings',
  'settings.tools': 'Change tool servers',
  'settings.credentials': 'Change credentials in settings',
  'secret.save': 'Save or replace a secret',
  'secret.delete': 'Delete a secret',
  'webhook.create': 'Create a webhook',
  'webhook.edit': 'Edit a webhook',
  'webhook.delete': 'Delete a webhook',
}

type ExceptionStatus = {
  supported?: boolean
  action: string | null
  seconds: number
  platform_label?: string | null
  auth_method_label?: string | null
}

function ApprovalSettings() {
  const [action, setAction] = useState('')
  const [active, setActive] = useState<ExceptionStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const current = active?.action

  useEffect(() => {
    if (busy) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout>
    async function refresh() {
      try {
        const result = await api.get<ExceptionStatus>('/secrets/approval/status')
        if (!cancelled) setActive(result)
      } catch {
        if (!cancelled) setError('Could not check approval status. Revoke any outstanding exception to be safe.')
      }
      if (!cancelled) timer = setTimeout(refresh, current ? 1000 : 15000)
    }
    if (current) timer = setTimeout(refresh, 1000)
    else void refresh()
    return () => { cancelled = true; clearTimeout(timer) }
  }, [busy, current])

  async function change(grant: boolean) {
    setBusy(true)
    setError('')
    try {
      const result = await api.post<ExceptionStatus>(
        grant ? '/secrets/approval/grant' : '/secrets/approval/revoke',
        grant ? { action } : {},
        { headers: { 'X-YourOS-Confirm': '1' } },
      )
      setActive((prev) => ({
        ...prev,
        ...result,
        supported: result.supported ?? prev?.supported,
        platform_label: result.platform_label ?? prev?.platform_label,
        auth_method_label: result.auth_method_label ?? prev?.auth_method_label,
      }))
      setAction('')
    } catch (err) {
      setError(extractError(err, 'Could not change approval settings.'))
    } finally {
      setBusy(false)
    }
  }

  const hostCopy = getHostPlatformCopy(active?.platform_label, active?.auth_method_label)

  if (active?.supported === false) {
    return (
      <p role="status">
        Sensitive changes require {hostCopy.ownerVerification}. This host cannot approve changes to credentials, tool servers, review settings, webhooks or trust files.
      </p>
    )
  }

  return (
    <section className="bg-white dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-xl space-y-3.5">
      <h2 className="text-base font-semibold text-slate-900 dark:text-white">{hostCopy.approvalsHeading}</h2>
      <p className="text-xs text-slate-500 dark:text-slate-400">
        Sensitive changes require {hostCopy.authMethod}. You can approve one action in advance.
        Any local app or agent can use it on any matching target within five minutes. Only do this when you know what will run next.
      </p>
      {active?.action ? (
        <p role="status" aria-label="Approval exception" className="text-sm font-medium text-amber-700 dark:text-amber-300">
          {approvalActions[active.action]} allowed once. Expires in {Math.floor(active.seconds / 60)}:{String(active.seconds % 60).padStart(2, '0')}.
        </p>
      ) : (
        <select aria-label="Action to allow once" className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
          value={action} disabled={busy} onChange={event => setAction(event.target.value)}>
          <option value="">Choose an action</option>
          {Object.entries(approvalActions).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      )}
      <div className="flex gap-3">
        {!current && <button type="button" disabled={!action || busy} onClick={() => void change(true)}
          className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors">Allow once</button>}
        {(current || error) && <button type="button" disabled={busy} onClick={() => void change(false)}
          className="px-3.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 text-sm font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors">Revoke exception</button>}
      </div>
      {error && <p role="alert" className="text-xs text-rose-600 dark:text-rose-400">{error}</p>}
    </section>
  )
}

export default function SecretProxyPanel() {
  return <><ApprovalSettings /><ProxyRules /></>
}

function ProxyRules() {
  const [rules, setRules] = useState<SecretProxyRule[]>([])
  const [secretNames, setSecretNames] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [errorText, setErrorText] = useState<string | null>(null)

  // Form state
  const [name, setName] = useState('')
  const [secretName, setSecretName] = useState('')
  const [hostsText, setHostsText] = useState('')
  const [selectedMethods, setSelectedMethods] = useState<string[]>(['GET'])
  const [injectHeader, setInjectHeader] = useState('Authorization')
  const [injectPrefix, setInjectPrefix] = useState('Bearer ')

  const loadData = useCallback(async () => {
    try {
      const [rulesRes, secretsRes] = await Promise.all([
        api.get<unknown>('/secret-proxy/rules').catch(() => ({ rules: [] })),
        api.get<unknown>('/secrets').catch(() => ({ secrets: [] })),
      ])
      setRules(normalizeRuleList(rulesRes))
      const names = normalizeSecretNames(secretsRes)
      setSecretNames(names)
      setSecretName((prev) => prev || names[0] || '')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadData()
  }, [loadData])

  const toggleMethod = (method: string) => {
    setSelectedMethods((prev) => {
      if (prev.includes(method)) {
        return prev.length > 1 ? prev.filter((m) => m !== method) : prev
      }
      return [...prev, method]
    })
  }

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmedName = name.trim()
    const trimmedSecret = secretName.trim()
    const hosts = hostsText
      .split(',')
      .map((h) => h.trim().toLowerCase())
      .filter(Boolean)

    if (!trimmedName || !trimmedSecret || hosts.length === 0 || creating) return
    setCreating(true)
    setErrorText(null)
    try {
      const res = await api.post<unknown>(
        '/secret-proxy/rules',
        {
          name: trimmedName,
          secret_name: trimmedSecret,
          allowed_hosts: hosts,
          allowed_methods: selectedMethods,
          inject_header: injectHeader.trim() || 'Authorization',
          inject_prefix: injectPrefix,
          enabled: true,
          confirm: true,
        },
        { headers: { 'X-YourOS-Confirm': '1' } },
      )
      const created = extractRule(res)
      if (created) {
        setRules((prev) => [created, ...prev.filter((r) => r.id !== created.id)])
      } else {
        await loadData()
      }
      setName('')
      setHostsText('')
    } catch (err) {
      setErrorText(extractError(err, 'Could not save secret proxy rule.'))
    } finally {
      setCreating(false)
    }
  }

  const handleToggle = async (rule: SecretProxyRule) => {
    if (busyId) return
    setBusyId(rule.id)
    setErrorText(null)
    try {
      const res = await api.patch<unknown>(
        `/secret-proxy/rules/${encodeURIComponent(rule.id)}`,
        { enabled: !rule.enabled, confirm: true },
        { headers: { 'X-YourOS-Confirm': '1' } },
      )
      const updated = extractRule(res)
      setRules((prev) =>
        prev.map((item) =>
          item.id === rule.id ? (updated ?? { ...item, enabled: !item.enabled }) : item,
        ),
      )
    } catch (err) {
      setErrorText(extractError(err, 'Could not update secret proxy rule.'))
    } finally {
      setBusyId(null)
    }
  }

  const handleDelete = async (rule: SecretProxyRule) => {
    if (busyId) return
    setBusyId(rule.id)
    setErrorText(null)
    try {
      await api.delete(`/secret-proxy/rules/${encodeURIComponent(rule.id)}`, {
        headers: { 'X-YourOS-Confirm': '1' },
      })
      setRules((prev) => prev.filter((item) => item.id !== rule.id))
    } catch (err) {
      setErrorText(extractError(err, 'Could not delete secret proxy rule.'))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div
      id="section-secret-proxy"
      data-testid="secret-proxy-panel"
      className="bg-white dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-xl space-y-3.5"
    >
      <div>
        <h2 className="text-base font-semibold text-slate-900 dark:text-white">Scoped secret proxy</h2>
        <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
          Keep API tokens out of agent prompts, transcripts, and tool responses. Agents call an allowlisted HTTPS rule by name instead of seeing the raw key.
        </p>
      </div>

      <form onSubmit={(e) => void handleCreate(e)} className="space-y-2.5 pt-2 border-t border-slate-200 dark:border-slate-800">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <div>
            <label htmlFor="secret-proxy-name-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Rule name
            </label>
            <input
              id="secret-proxy-name-input"
              data-testid="secret-proxy-name-input"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. github-read"
              className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
            />
          </div>
          <div>
            <label htmlFor="secret-proxy-secret-select" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Keychain secret name
            </label>
            {secretNames.length > 0 ? (
              <select
                id="secret-proxy-secret-select"
                data-testid="secret-proxy-secret-select"
                value={secretName}
                onChange={(e) => setSecretName(e.target.value)}
                className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
              >
                {secretNames.map((sn) => (
                  <option key={sn} value={sn}>
                    {sn}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id="secret-proxy-secret-select"
                data-testid="secret-proxy-secret-select"
                type="text"
                value={secretName}
                onChange={(e) => setSecretName(e.target.value)}
                placeholder="e.g. GITHUB_TOKEN"
                className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
              />
            )}
          </div>
        </div>

        <div>
          <label htmlFor="secret-proxy-hosts-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
            Allowed HTTPS hosts (exact hostnames, comma-separated, no wildcards)
          </label>
          <input
            id="secret-proxy-hosts-input"
            data-testid="secret-proxy-hosts-input"
            type="text"
            value={hostsText}
            onChange={(e) => setHostsText(e.target.value)}
            placeholder="api.github.com"
            className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <div>
            <label htmlFor="secret-proxy-header-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Header name
            </label>
            <input
              id="secret-proxy-header-input"
              data-testid="secret-proxy-header-input"
              type="text"
              value={injectHeader}
              onChange={(e) => setInjectHeader(e.target.value)}
              placeholder="Authorization"
              className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
            />
          </div>
          <div>
            <label htmlFor="secret-proxy-prefix-input" className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">
              Header prefix
            </label>
            <input
              id="secret-proxy-prefix-input"
              data-testid="secret-proxy-prefix-input"
              type="text"
              value={injectPrefix}
              onChange={(e) => setInjectPrefix(e.target.value)}
              placeholder="Bearer "
              className="w-full rounded-lg bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-base text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
            />
          </div>
        </div>

        <div>
          <p className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-1">Allowed methods</p>
          <div className="flex flex-wrap gap-1.5">
            {HTTP_METHOD_OPTIONS.map((m) => {
              const active = selectedMethods.includes(m)
              return (
                <button
                  key={m}
                  type="button"
                  aria-pressed={active}
                  onClick={() => toggleMethod(m)}
                  className={`px-2.5 py-1 rounded-md text-xs font-medium border transition-colors ${
                    active
                      ? 'bg-blue-600 border-blue-600 text-white'
                      : 'bg-slate-100 dark:bg-slate-800 border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300'
                  }`}
                >
                  {m}
                </button>
              )
            })}
          </div>
        </div>

        <button
          type="submit"
          data-testid="secret-proxy-create-btn"
          disabled={creating || !name.trim() || !secretName.trim() || !hostsText.trim()}
          className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
        >
          {creating ? 'Saving...' : 'Add rule'}
        </button>
      </form>

      {errorText && (
        <p role="alert" data-testid="secret-proxy-error" className="text-xs text-rose-600 dark:text-rose-400">
          {errorText}
        </p>
      )}

      <div className="pt-2 border-t border-slate-200 dark:border-slate-800 space-y-2">
        {loading ? (
          <p className="text-xs text-slate-500">Loading secret proxy rules...</p>
        ) : rules.length === 0 ? (
          <p className="text-xs text-slate-500">No secret proxy rules configured yet.</p>
        ) : (
          <ul className="space-y-2">
            {rules.map((rule) => {
              const isBusy = busyId === rule.id
              return (
                <li
                  key={rule.id}
                  data-testid={`secret-proxy-rule-${rule.id}`}
                  className="rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50/70 dark:bg-slate-900/50 p-3 flex flex-wrap items-start justify-between gap-2"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium text-slate-900 dark:text-white">
                        {rule.name}
                      </span>
                      <span className="text-[11px] font-mono px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                        {rule.secret_name}
                      </span>
                    </div>
                    <p className="text-xs text-slate-600 dark:text-slate-400 font-mono break-all">
                      {rule.allowed_methods.join(', ')} https://{rule.allowed_hosts.join(', ')}
                    </p>
                    <p className="text-[11px] text-slate-500 dark:text-slate-400">
                      Injects {rule.inject_header} header (keychain value stays hidden)
                    </p>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      role="switch"
                      aria-checked={rule.enabled}
                      aria-label={`Toggle ${rule.name}`}
                      data-testid={`secret-proxy-toggle-${rule.id}`}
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
                      data-testid={`secret-proxy-delete-${rule.id}`}
                      disabled={isBusy}
                      onClick={() => void handleDelete(rule)}
                      className="px-2 py-1 rounded-md text-xs font-medium border border-rose-300 dark:border-rose-800/70 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-950/60 transition-colors"
                    >
                      Delete
                    </button>
                  </div>
                </li>
              )
            })}
          </ul>
        )}
      </div>
    </div>
  )
}
