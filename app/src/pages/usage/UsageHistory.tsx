import { useState, useMemo, useEffect } from 'react'
import { Link } from 'react-router-dom'
import Icon from '../../components/Icon'
import ExportButton, { type ExportFormat } from '../../components/ExportButton'
import TimeFilter, { type TimePeriod } from '../../components/TimeFilter'
import { LoadingState, ErrorBanner, EmptyState } from '../../components/ui'
import {
  formatTokenCount,
  formatUsd,
  formatDateTime,
  shortModelName,
  getModelBadgeColor,
} from './usageFormatters'
import type {
  CostData,
  CostEntry,
  LocalSourcesSettings,
  UsageProviderKey,
  UsageScope,
  BillingMethod,
  BillingKind,
} from './types'

export interface UsageHistoryProps {
  data: CostData | null
  loading?: boolean
  error?: string | boolean | null
  onRetry?: () => void
  period: TimePeriod
  onPeriodChange: (period: TimePeriod) => void
  scope: UsageScope
  onScopeChange: (scope: UsageScope) => void
  localSources?: LocalSourcesSettings
  onToggleLocalSource?: (source: keyof LocalSourcesSettings, enabled: boolean) => void
  onClearLedger?: () => void | Promise<void>
  clearingLedger?: boolean
}

const PAGE_SIZE = 50

const CONTROL_CLASS =
  'text-[16px] sm:text-sm min-h-[44px] px-3 py-2 rounded-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-blue-500'

function inferEntryProvider(entry: CostEntry): UsageProviderKey {
  if (entry.provider) return entry.provider
  const runtime = (entry.runtime ?? '').toLowerCase()
  if (runtime === 'antigravity' || runtime === 'gemini_cli') return 'gemini'
  if (runtime === 'codex_cli') return 'codex'
  if (runtime === 'claude_cli') return 'claude'

  const model = (entry.model ?? '').toLowerCase()
  if (model.startsWith('antigravity') || model.startsWith('gemini') || model === 'google-plan') {
    return 'gemini'
  }
  if (
    model.startsWith('codex') ||
    model.startsWith('gpt-') ||
    /^o[134](-|$)/.test(model) ||
    model === 'chatgpt-plan'
  ) {
    return 'codex'
  }
  if (model.startsWith('claude')) return 'claude'
  return 'other'
}

function computeEntryTotalTokens(entry: CostEntry): number {
  return (
    entry.total_tokens ??
    (entry.input_tokens || 0) +
      (entry.cache_creation_input_tokens || 0) +
      (entry.cache_read_input_tokens || 0) +
      (entry.output_tokens || 0)
  )
}

function resolveEntryHref(entry: CostEntry): string | null {
  // Only agents started in yourOS have a row on the Agents page to open.
  if (entry.event === 'agent.spawned') {
    const targetAgent = entry.agent_name || entry.name
    if (targetAgent) {
      return `/agents?tab=recent&agent=${encodeURIComponent(targetAgent)}`
    }
  }
  if (entry.transcript_supported && entry.session_id) {
    return `/transcripts?session=${encodeURIComponent(entry.session_id)}`
  }
  return null
}

function renderBillingBadge(billingMethod?: BillingMethod, billingKind?: BillingKind) {
  if (billingMethod === 'subscription' || billingKind === 'plan') {
    return (
      <span className="inline-flex items-center text-xs px-2 py-0.5 rounded-full font-medium bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border border-emerald-500/30">
        Included in plan
      </span>
    )
  }
  if (billingMethod === 'metered_api' || billingKind === 'api') {
    return (
      <span className="inline-flex items-center text-xs px-2 py-0.5 rounded-full font-medium bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-500/30">
        Metered API
      </span>
    )
  }
  if (billingKind === 'estimate') {
    return (
      <span className="inline-flex items-center text-xs px-2 py-0.5 rounded-full font-medium bg-blue-500/15 text-blue-800 dark:text-blue-300 border border-blue-500/30">
        Estimated
      </span>
    )
  }
  return null
}

export function UsageHistory({
  data,
  loading = false,
  error = null,
  onRetry,
  period,
  onPeriodChange,
  scope,
  onScopeChange,
  localSources,
  onToggleLocalSource,
  onClearLedger,
  clearingLedger = false,
}: UsageHistoryProps) {
  const [providerFilter, setProviderFilter] = useState<string>('all')
  const [typeFilter, setTypeFilter] = useState<'all' | 'agents' | 'chat'>('all')
  const [projectFilter, setProjectFilter] = useState<string>('all')
  const [searchQuery, setSearchQuery] = useState<string>('')
  const [visibleCount, setVisibleCount] = useState<number>(PAGE_SIZE)
  const [sourcesOpen, setSourcesOpen] = useState<boolean>(false)
  const [confirmingClear, setConfirmingClear] = useState<boolean>(false)

  useEffect(() => {
    setVisibleCount(PAGE_SIZE)
  }, [period, scope, providerFilter, typeFilter, projectFilter, searchQuery])

  const effectiveSources: LocalSourcesSettings = localSources ??
    data?.local_sources ?? {
      claude_history: true,
      codex_history: true,
      gemini_history: true,
    }

  const projectOptions = useMemo(() => {
    const map = new Map<string, string>()
    for (const p of data?.by_project ?? []) {
      const id = p.project_id || 'unattributed'
      const label = p.label || (id === 'unattributed' ? 'Unattributed' : id)
      map.set(id, label)
    }
    for (const entry of data?.agents ?? []) {
      const id = entry.project_id || 'unattributed'
      if (!map.has(id)) {
        map.set(id, entry.project_label || (id === 'unattributed' ? 'Unattributed' : id))
      }
    }
    return Array.from(map.entries()).map(([id, label]) => ({ id, label }))
  }, [data?.by_project, data?.agents])

  const sortedEntries = useMemo(() => {
    const raw = data?.agents ?? []
    return raw
      .map((entry, index) => ({ entry, index }))
      .sort((a, b) => {
        const ta = Date.parse(a.entry.timestamp || '')
        const tb = Date.parse(b.entry.timestamp || '')
        if (Number.isFinite(ta) && Number.isFinite(tb) && ta !== tb) {
          return tb - ta
        }
        return b.index - a.index
      })
      .map((item) => item.entry)
  }, [data?.agents])

  const filteredEntries = useMemo(() => {
    const needle = searchQuery.trim().toLowerCase()
    return sortedEntries.filter((entry) => {
      if (scope === 'youros' && entry.origin === 'external') {
        return false
      }
      if (providerFilter !== 'all' && inferEntryProvider(entry) !== providerFilter) {
        return false
      }
      const isAgent = entry.event === 'agent.spawned' || Boolean(entry.agent_name)
      if (typeFilter === 'agents' && !isAgent) return false
      if (typeFilter === 'chat' && isAgent) return false

      if (projectFilter !== 'all') {
        const rowProject = entry.project_id || 'unattributed'
        if (rowProject !== projectFilter) return false
      }

      if (needle) {
        const haystack = [
          entry.name,
          entry.agent_name ?? '',
          entry.model,
          shortModelName(entry.model),
          entry.project_label ?? '',
          entry.project_id ?? '',
          entry.runtime ?? '',
          inferEntryProvider(entry),
        ]
          .join(' ')
          .toLowerCase()
        if (!haystack.includes(needle)) return false
      }
      return true
    })
  }, [sortedEntries, scope, providerFilter, typeFilter, projectFilter, searchQuery])

  const visibleEntries = useMemo(
    () => filteredEntries.slice(0, visibleCount),
    [filteredEntries, visibleCount]
  )

  const filteredTotalTokens = useMemo(
    () => filteredEntries.reduce((sum, entry) => sum + computeEntryTotalTokens(entry), 0),
    [filteredEntries]
  )

  const buildScopedExportUrl = (format: ExportFormat): string => {
    const params = new URLSearchParams()
    params.set('format', format)
    params.set('period', String(period))
    params.set('scope', scope)
    params.set('provider', providerFilter)
    params.set('type', typeFilter)
    params.set('project', projectFilter)
    params.set('search', searchQuery.trim())
    if (typeof data?.ledger_revision === 'number') {
      params.set('as_of_revision', String(data.ledger_revision))
    }
    return `/api/export/usage?${params.toString()}`
  }

  const errorMessage =
    typeof error === 'string' && error.trim()
      ? error
      : error
        ? "Couldn't load usage history."
        : null

  if (loading && !data) {
    return (
      <div data-testid="usage-history-panel">
        <LoadingState variant="spinner" message="Loading usage history..." />
      </div>
    )
  }

  if (!data && errorMessage) {
    return (
      <div data-testid="usage-history-panel">
        <ErrorBanner
          testId="history-error"
          message={errorMessage}
          action={onRetry ? { label: 'Try again', onClick: onRetry } : undefined}
          actionAriaLabel="Retry loading usage history"
        />
      </div>
    )
  }

  const projects = data?.by_project ?? []
  const journeys = data?.by_journey ?? []
  const maxProjectTokens = Math.max(...projects.map((p) => p.total_tokens || 0), 1)

  const cardClass =
    'bg-white/60 dark:bg-slate-900/50 border border-slate-200 dark:border-slate-800 p-5 sm:p-6 rounded-xl'

  return (
    <div data-testid="usage-history-panel" className="space-y-6">
      {errorMessage && (
        <ErrorBanner
          testId="history-error"
          message={errorMessage}
          action={onRetry ? { label: 'Try again', onClick: onRetry } : undefined}
          actionAriaLabel="Retry loading usage history"
        />
      )}

      {/* Section 1: Usage by project and Usage by spec build */}
      <div
        className={`grid grid-cols-1 ${journeys.length > 0 ? 'lg:grid-cols-2' : ''} gap-4`}
      >
        <section
          data-testid="usage-by-project"
          aria-labelledby="usage-by-project-heading"
          className={cardClass}
        >
          <div className="mb-4">
            <h2
              id="usage-by-project-heading"
              className="text-lg font-semibold text-slate-900 dark:text-white"
            >
              Usage by project
            </h2>
            <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
              Grouped by repository path. Sessions outside a matched workspace stay under Unattributed.
            </p>
          </div>

          {projects.length === 0 ? (
            <p className="text-sm text-slate-600 dark:text-slate-400">
              No project activity recorded in this time window.
            </p>
          ) : (
            <div className="space-y-3">
              {projects.map((proj) => {
                const isUnattributed =
                  proj.project_id === 'unattributed' ||
                  proj.label.toLowerCase() === 'unattributed'
                const displayLabel =
                  proj.label || (isUnattributed ? 'Unattributed' : proj.project_id)
                const widthPct = Math.min(
                  100,
                  Math.round(((proj.total_tokens || 0) / maxProjectTokens) * 100)
                )

                return (
                  <div
                    key={proj.project_id}
                    className="bg-slate-100/70 dark:bg-slate-800/50 border border-slate-200/70 dark:border-slate-700/60 rounded-lg p-3.5"
                  >
                    <div className="flex items-start justify-between gap-2 mb-1.5 flex-wrap">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <Icon
                            name={isUnattributed ? 'help_outline' : 'folder'}
                            size={16}
                            className={
                              isUnattributed
                                ? 'text-slate-500 shrink-0'
                                : 'text-blue-600 dark:text-blue-400 shrink-0'
                            }
                          />
                          <span className="text-sm font-semibold text-slate-900 dark:text-white truncate">
                            {displayLabel}
                          </span>
                        </div>
                        {proj.repo_path && (
                          <p className="text-xs text-slate-600 dark:text-slate-400 truncate mt-0.5">
                            {proj.repo_path}
                          </p>
                        )}
                      </div>
                      <div className="text-right shrink-0">
                        <p className="text-sm font-bold text-slate-900 dark:text-white tabular-nums">
                          {formatTokenCount(proj.total_tokens)} tokens
                        </p>
                        <p className="text-xs text-slate-600 dark:text-slate-400 tabular-nums">
                          {proj.requests.toLocaleString('en-US')}{' '}
                          {proj.requests === 1 ? 'request' : 'requests'}
                          {proj.agent_runs > 0
                            ? `, ${proj.agent_runs} agent ${proj.agent_runs === 1 ? 'run' : 'runs'}`
                            : ''}
                          {proj.estimated_api_charges_usd > 0
                            ? `, ${formatUsd(proj.estimated_api_charges_usd)} API`
                            : ''}
                        </p>
                      </div>
                    </div>
                    <div className="w-full h-2 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden">
                      <div
                        className={`h-full rounded-full ${
                          isUnattributed ? 'bg-slate-500' : 'bg-blue-600'
                        }`}
                        style={{
                          width: `${widthPct}%`,
                          minWidth: proj.total_tokens > 0 ? '4px' : '0',
                        }}
                      />
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>

        {journeys.length > 0 && (
          <section
            data-testid="usage-by-journey"
            aria-labelledby="usage-by-journey-heading"
            className={cardClass}
          >
            <div className="mb-4">
              <h2
                id="usage-by-journey-heading"
                className="text-lg font-semibold text-slate-900 dark:text-white"
              >
                Usage by spec build
              </h2>
              <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
                Activity linked to tracked spec builds and traced sessions.
              </p>
            </div>

            <div className="space-y-3">
              {journeys.map((journey) => (
                <div
                  key={journey.journey_id}
                  className="bg-slate-100/70 dark:bg-slate-800/50 border border-slate-200/70 dark:border-slate-700/60 rounded-lg p-3.5"
                >
                  <div className="flex items-start justify-between gap-2 flex-wrap">
                    <div className="min-w-0">
                      <p className="text-sm font-semibold text-slate-900 dark:text-white">
                        {journey.label || journey.journey_id}
                      </p>
                      {journey.spec_id && (
                        <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
                          Spec: {journey.spec_id}
                        </p>
                      )}
                      <p className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                        {formatDateTime(journey.window_start)} to {formatDateTime(journey.window_end)}
                      </p>
                    </div>
                    <div className="text-right shrink-0">
                      <p className="text-sm font-bold text-slate-900 dark:text-white tabular-nums">
                        {formatTokenCount(journey.total_tokens)} tokens
                      </p>
                      <p className="text-xs text-slate-600 dark:text-slate-400 tabular-nums">
                        {journey.requests.toLocaleString('en-US')}{' '}
                        {journey.requests === 1 ? 'request' : 'requests'}
                      </p>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}
      </div>

      {/* Section 2: Filter and export toolbar + Local usage sources privacy panel */}
      <section aria-label="Filter and export" className={`${cardClass} space-y-4`}>
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <TimeFilter value={period} onChange={onPeriodChange} includeAll />

            <div
              data-testid="history-scope-switch"
              role="group"
              aria-label="Usage scope"
              className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 p-0.5"
            >
              <button
                type="button"
                data-testid="scope-all"
                aria-pressed={scope === 'all'}
                onClick={() => onScopeChange('all')}
                className={`min-h-[44px] px-3 py-1.5 rounded-md text-xs sm:text-sm font-medium transition-colors ${
                  scope === 'all'
                    ? 'bg-white dark:bg-slate-900 text-slate-900 dark:text-white shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                All local usage
              </button>
              <button
                type="button"
                data-testid="scope-youros"
                aria-pressed={scope === 'youros'}
                onClick={() => onScopeChange('youros')}
                className={`min-h-[44px] px-3 py-1.5 rounded-md text-xs sm:text-sm font-medium transition-colors ${
                  scope === 'youros'
                    ? 'bg-white dark:bg-slate-900 text-slate-900 dark:text-white shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                yourOS only
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid="local-sources-toggle"
              aria-expanded={sourcesOpen}
              onClick={() => setSourcesOpen((v) => !v)}
              className="inline-flex items-center justify-center gap-2 px-3.5 py-2 min-h-[44px] rounded-lg text-sm font-medium bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors"
            >
              <Icon name="lock" size={16} className="text-slate-600 dark:text-slate-400" />
              <span>Local usage sources</span>
              <Icon
                name={sourcesOpen ? 'expand_less' : 'expand_more'}
                size={16}
                className="text-slate-500"
              />
            </button>

            <ExportButton
              variant="button"
              contentLabel="usage-report"
              buildUrl={buildScopedExportUrl}
            />
          </div>
        </div>

        {/* Filter inputs: every select and input uses text-[16px] sm:text-sm min-h-[44px] */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-slate-600 dark:text-slate-400">Provider</span>
            <select
              data-testid="filter-provider"
              aria-label="Filter by provider"
              value={providerFilter}
              onChange={(e) => setProviderFilter(e.target.value)}
              className={CONTROL_CLASS}
            >
              <option value="all">All providers</option>
              <option value="claude">Claude</option>
              <option value="codex">Codex</option>
              <option value="gemini">Gemini and Antigravity</option>
              <option value="other">Other</option>
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-slate-600 dark:text-slate-400">Type</span>
            <select
              data-testid="filter-type"
              aria-label="Filter by type"
              value={typeFilter}
              onChange={(e) => setTypeFilter(e.target.value as 'all' | 'agents' | 'chat')}
              className={CONTROL_CLASS}
            >
              <option value="all">All</option>
              <option value="agents">Agents</option>
              <option value="chat">Chat</option>
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-slate-600 dark:text-slate-400">Project</span>
            <select
              data-testid="filter-project"
              aria-label="Filter by project"
              value={projectFilter}
              onChange={(e) => setProjectFilter(e.target.value)}
              className={CONTROL_CLASS}
            >
              <option value="all">All projects</option>
              {projectOptions.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-xs font-medium text-slate-600 dark:text-slate-400">Search</span>
            <input
              data-testid="filter-search"
              type="search"
              aria-label="Search usage history"
              placeholder="Search name, model, or project..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className={CONTROL_CLASS}
            />
          </label>
        </div>

        {/* Collapsible Local usage sources privacy panel */}
        {sourcesOpen && (
          <div
            data-testid="local-sources-panel"
            className="pt-4 border-t border-slate-200 dark:border-slate-800 space-y-4"
          >
            <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                  Local usage sources
                </h3>
                <p className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                  Indexed locally on your computer. Conversation text and credentials are never copied into the usage ledger.
                </p>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              {(
                [
                  {
                    key: 'claude_history',
                    testId: 'toggle-source-claude',
                    label: 'Claude Code history',
                  },
                  {
                    key: 'codex_history',
                    testId: 'toggle-source-codex',
                    label: 'Codex history',
                  },
                  {
                    key: 'gemini_history',
                    testId: 'toggle-source-gemini',
                    label: 'Gemini and Antigravity history',
                  },
                ] as const
              ).map((item) => (
                <label
                  key={item.key}
                  className="flex items-center gap-3 min-h-[44px] px-3.5 py-2 rounded-lg bg-slate-100/80 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  <input
                    data-testid={item.testId}
                    type="checkbox"
                    checked={Boolean(effectiveSources[item.key])}
                    onChange={(e) => onToggleLocalSource?.(item.key, e.target.checked)}
                    className="w-4 h-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                  />
                  <span className="text-sm font-medium text-slate-800 dark:text-slate-200">
                    {item.label}
                  </span>
                </label>
              ))}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
              {!confirmingClear ? (
                <button
                  type="button"
                  data-testid="clear-ledger-trigger"
                  disabled={clearingLedger}
                  onClick={() => setConfirmingClear(true)}
                  className="inline-flex items-center gap-2 px-3.5 py-2 min-h-[44px] rounded-lg text-xs font-semibold text-red-700 dark:text-red-300 bg-red-500/10 hover:bg-red-500/20 border border-red-500/30 transition-colors disabled:opacity-50"
                >
                  <Icon name="delete_sweep" size={16} />
                  <span>{clearingLedger ? 'Clearing...' : 'Clear imported usage data'}</span>
                </button>
              ) : (
                <div className="flex flex-wrap items-center gap-2 bg-red-500/10 border border-red-500/30 rounded-lg p-2.5">
                  <span className="text-xs text-red-900 dark:text-red-200">
                    Clear imported usage data? Your original session files stay untouched. Sources that are still turned on are read again on the next refresh.
                  </span>
                  <button
                    type="button"
                    data-testid="clear-ledger-confirm"
                    disabled={clearingLedger}
                    onClick={() => {
                      setConfirmingClear(false)
                      onClearLedger?.()
                    }}
                    className="inline-flex items-center justify-center px-3 py-1.5 min-h-[44px] rounded-lg text-xs font-semibold bg-red-600 text-white hover:bg-red-700 transition-colors disabled:opacity-50"
                  >
                    Confirm clear
                  </button>
                  <button
                    type="button"
                    data-testid="clear-ledger-cancel"
                    onClick={() => setConfirmingClear(false)}
                    className="inline-flex items-center justify-center px-3 py-1.5 min-h-[44px] rounded-lg text-xs font-medium bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 border border-slate-300 dark:border-slate-600 hover:bg-slate-50 dark:hover:bg-slate-700 transition-colors"
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
          </div>
        )}
      </section>

      {/* Section 3: Paginated Usage History (no nested vertical scroll trap) */}
      <section aria-labelledby="usage-history-heading" className={cardClass}>
        <div className="flex items-center justify-between gap-2 mb-4 flex-wrap">
          <h2
            id="usage-history-heading"
            className="text-lg font-semibold text-slate-900 dark:text-white"
          >
            Usage History
          </h2>
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600 dark:text-slate-400 tabular-nums">
            <span>
              Showing {visibleEntries.length.toLocaleString('en-US')} of{' '}
              {filteredEntries.length.toLocaleString('en-US')}{' '}
              {filteredEntries.length === 1 ? 'entry' : 'entries'}
            </span>
            <span
              data-testid="history-filtered-tokens"
              title={`${filteredTotalTokens.toLocaleString('en-US')} filtered tokens`}
              className="font-medium text-slate-700 dark:text-slate-300"
            >
              ({formatTokenCount(filteredTotalTokens)} tokens)
            </span>
          </div>
        </div>

        {filteredEntries.length === 0 ? (
          <EmptyState
            icon="history"
            title="No matching usage entries"
            description="Adjust your filters or run an agent or chat session to record usage."
          />
        ) : (
          <>
            {/* Mobile stacked cards (< 640px) */}
            <div data-testid="history-mobile-cards" className="sm:hidden space-y-3">
              {visibleEntries.map((entry, idx) => {
                const isAgent = entry.event === 'agent.spawned' || Boolean(entry.agent_name)
                const totalTokens = computeEntryTotalTokens(entry)
                const href = resolveEntryHref(entry)
                const projectLabel =
                  entry.project_label ||
                  (entry.project_id === 'unattributed' || !entry.project_id
                    ? 'Unattributed'
                    : entry.project_id)

                return (
                  <div
                    key={entry.id ?? `${entry.name}-${entry.timestamp}-${idx}`}
                    className="rounded-lg border border-slate-200 dark:border-slate-700/70 bg-slate-100/70 dark:bg-slate-800/50 p-3.5 space-y-2"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <Icon
                          name={isAgent ? 'smart_toy' : 'chat'}
                          size={16}
                          className={
                            isAgent
                              ? 'text-purple-600 dark:text-purple-400 shrink-0'
                              : 'text-blue-600 dark:text-blue-400 shrink-0'
                          }
                        />
                        {href ? (
                          <Link
                            to={href}
                            className="text-sm font-semibold text-blue-700 dark:text-blue-400 hover:underline truncate"
                          >
                            {entry.name}
                          </Link>
                        ) : (
                          <span className="text-sm font-semibold text-slate-900 dark:text-white truncate">
                            {entry.name}
                          </span>
                        )}
                      </div>
                      <span className="text-sm font-bold font-mono text-slate-900 dark:text-white shrink-0 tabular-nums">
                        {totalTokens > 0 ? formatTokenCount(totalTokens) : '0'}
                      </span>
                    </div>

                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span
                        className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                          isAgent
                            ? 'bg-purple-500/20 text-purple-700 dark:text-purple-300'
                            : 'bg-blue-500/20 text-blue-700 dark:text-blue-300'
                        }`}
                      >
                        {isAgent ? 'Agent' : 'Chat'}
                      </span>
                      <span
                        className={`text-xs px-2 py-0.5 rounded-full font-medium ${getModelBadgeColor(
                          entry.model
                        )}`}
                      >
                        {shortModelName(entry.model)}
                      </span>
                      {renderBillingBadge(entry.billing_method, entry.billing_kind)}
                      {entry.breakdown_available === false && (
                        <span
                          data-testid="total-only-badge"
                          className="text-xs px-2 py-0.5 rounded-full font-medium bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-300"
                        >
                          Total only
                        </span>
                      )}
                    </div>

                    <div className="flex items-center justify-between gap-2 text-xs text-slate-600 dark:text-slate-400">
                      <span className="truncate">{projectLabel}</span>
                      <span className="shrink-0">{formatDateTime(entry.timestamp)}</span>
                    </div>
                  </div>
                )
              })}
            </div>

            {/* Desktop table (>= 640px, no nested vertical scroll trap) */}
            <div data-testid="history-desktop-table" className="hidden sm:block overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-slate-200 dark:border-slate-800">
                    <th className="text-left py-2.5 px-3 text-slate-600 dark:text-slate-400 font-medium">
                      Name
                    </th>
                    <th className="text-left py-2.5 px-3 text-slate-600 dark:text-slate-400 font-medium">
                      Type
                    </th>
                    <th className="text-left py-2.5 px-3 text-slate-600 dark:text-slate-400 font-medium">
                      Project
                    </th>
                    <th className="text-left py-2.5 px-3 text-slate-600 dark:text-slate-400 font-medium">
                      Model
                    </th>
                    <th className="text-right py-2.5 px-3 text-slate-600 dark:text-slate-400 font-medium">
                      Tokens
                    </th>
                    <th className="text-right py-2.5 px-3 text-slate-600 dark:text-slate-400 font-medium">
                      When
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {visibleEntries.map((entry, idx) => {
                    const isAgent = entry.event === 'agent.spawned' || Boolean(entry.agent_name)
                    const totalTokens = computeEntryTotalTokens(entry)
                    const href = resolveEntryHref(entry)
                    const projectLabel =
                      entry.project_label ||
                      (entry.project_id === 'unattributed' || !entry.project_id
                        ? 'Unattributed'
                        : entry.project_id)

                    return (
                      <tr
                        key={entry.id ?? `${entry.name}-${entry.timestamp}-${idx}`}
                        className="border-b border-slate-200 dark:border-slate-800/50 hover:bg-slate-100/70 dark:hover:bg-slate-800/30 transition-colors"
                      >
                        <td className="py-2.5 px-3">
                          <div className="flex items-center gap-2">
                            <Icon
                              name={isAgent ? 'smart_toy' : 'chat'}
                              size={16}
                              className={
                                isAgent
                                  ? 'text-purple-600 dark:text-purple-400 shrink-0'
                                  : 'text-blue-600 dark:text-blue-400 shrink-0'
                              }
                            />
                            {href ? (
                              <Link
                                to={href}
                                className="font-medium text-blue-700 dark:text-blue-400 hover:underline"
                              >
                                {entry.name}
                              </Link>
                            ) : (
                              <span className="font-medium text-slate-900 dark:text-white">
                                {entry.name}
                              </span>
                            )}
                            {!isAgent && (entry.message_count ?? 0) > 1 && (
                              <span className="text-xs text-slate-600 dark:text-slate-400 whitespace-nowrap">
                                ({entry.message_count} messages)
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="py-2.5 px-3">
                          <span
                            className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                              isAgent
                                ? 'bg-purple-500/20 text-purple-700 dark:text-purple-300'
                                : 'bg-blue-500/20 text-blue-700 dark:text-blue-300'
                            }`}
                          >
                            {isAgent ? 'Agent' : 'Chat'}
                          </span>
                        </td>
                        <td className="py-2.5 px-3 text-xs text-slate-700 dark:text-slate-300">
                          {projectLabel}
                        </td>
                        <td className="py-2.5 px-3">
                          <div className="flex items-center gap-1.5 flex-wrap">
                            <span
                              className={`text-xs px-2 py-0.5 rounded-full font-medium ${getModelBadgeColor(
                                entry.model
                              )}`}
                            >
                              {shortModelName(entry.model)}
                            </span>
                            {renderBillingBadge(entry.billing_method, entry.billing_kind)}
                          </div>
                        </td>
                        <td className="py-2.5 px-3 text-right">
                          <div className="inline-flex items-center justify-end gap-1.5">
                            <span className="font-mono text-slate-800 dark:text-slate-200 tabular-nums">
                              {totalTokens > 0 ? formatTokenCount(totalTokens) : '0'}
                            </span>
                            {entry.breakdown_available === false && (
                              <span
                                data-testid="total-only-badge"
                                className="text-xs px-2 py-0.5 rounded-full font-medium bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-300"
                              >
                                Total only
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="py-2.5 px-3 text-right text-xs text-slate-600 dark:text-slate-400 whitespace-nowrap">
                          {formatDateTime(entry.timestamp)}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>

            {filteredEntries.length > visibleCount && (
              <div className="mt-4 flex justify-center">
                <button
                  type="button"
                  data-testid="history-show-more"
                  onClick={() => setVisibleCount((c) => c + PAGE_SIZE)}
                  className="inline-flex items-center justify-center gap-2 px-4 py-2 min-h-[44px] rounded-lg text-sm font-medium bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors"
                >
                  Show more
                </button>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  )
}

export default UsageHistory
