import { useMemo } from 'react'
import Icon from '../../components/Icon'
import TimeFilter, { type TimePeriod } from '../../components/TimeFilter'
import { EmptyState, ErrorBanner, LoadingState } from '../../components/ui'
import ExplainPopover from './ExplainPopover'
import UsageBillingSummary, { BillingKindBadge, resolveBillingKind } from './UsageBillingSummary'
import UsageCacheHealth from './UsageCacheHealth'
import UsageDataStatus from './UsageDataStatus'
import {
  formatShortDate,
  formatTokenCount,
  formatUsd,
  getModelColor,
  shortModelName,
} from './usageFormatters'
import type {
  CostData,
  DateBreakdown,
  IndexingStatus,
  KernelCacheData,
  ModelBreakdown,
  SavingsData,
  UsageScope,
} from './types'

export interface UsageOverviewProps {
  data: CostData | null
  loading?: boolean
  fetchFailed?: boolean
  period: TimePeriod
  onPeriodChange: (period: TimePeriod) => void
  scope?: UsageScope
  onScopeChange?: (scope: UsageScope) => void
  onRetry?: () => void
  onRefresh?: () => void
  savings?: SavingsData | null
  kernelCache?: KernelCacheData | null
  indexingStatus?: IndexingStatus
  ledgerRevision?: number
  newerRevisionAvailable?: boolean
}

function getModelTotalTokens(m: ModelBreakdown): number {
  if (m.total_tokens !== undefined && m.total_tokens !== null) {
    return m.total_tokens
  }
  const input =
    m.total_input_tokens ??
    (m.input_tokens || 0) +
      (m.cache_creation_input_tokens || 0) +
      (m.cache_read_input_tokens || 0)
  return input + (m.output_tokens || 0) + (m.reasoning_tokens || 0)
}

function getDayTotalTokens(d: DateBreakdown): number {
  if (d.total_tokens !== undefined && d.total_tokens !== null) {
    return d.total_tokens
  }
  const input =
    d.total_input_tokens ??
    (d.input_tokens || 0) +
      (d.cache_creation_input_tokens || 0) +
      (d.cache_read_input_tokens || 0)
  return input + (d.output_tokens || 0)
}

const cardClass =
  'bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-5 sm:p-6 rounded-xl transition-colors'

export default function UsageOverview({
  data,
  loading = false,
  fetchFailed = false,
  period,
  onPeriodChange,
  scope = 'all',
  onScopeChange,
  onRetry,
  onRefresh,
  savings,
  kernelCache,
  indexingStatus,
  ledgerRevision,
  newerRevisionAvailable = false,
}: UsageOverviewProps) {
  const effectiveInputTokens = useMemo(() => {
    if (!data) return 0
    return (
      data.total_input_tokens_with_cache ??
      (data.total_input_tokens ?? 0) +
        (data.total_cache_creation_tokens ?? 0) +
        (data.total_cache_read_tokens ?? 0)
    )
  }, [data])

  const outputTokens = data?.total_output_tokens ?? 0
  // Some sessions report one total with no input and output split. Billing covers every
  // token, so its sum is the full total.
  const billedTokens = data?.billing_breakdown
    ? data.billing_breakdown.subscription_tokens +
      data.billing_breakdown.metered_api_tokens +
      data.billing_breakdown.unknown_tokens
    : undefined
  const totalTokens = data?.total_tokens ?? billedTokens ?? effectiveInputTokens + outputTokens
  const modelRequests = data?.model_request_count ?? data?.event_count ?? 0

  const trackedDays = useMemo(
    () => (data?.by_date ?? []).filter((d) => getDayTotalTokens(d) > 0 || (d.requests ?? d.count ?? 0) > 0),
    [data]
  )

  const maxDayTokens = useMemo(
    () => trackedDays.reduce((max, d) => Math.max(max, getDayTotalTokens(d)), 0) || 1,
    [trackedDays]
  )

  const modelTotalSum = useMemo(
    () => (data?.by_model ?? []).reduce((sum, m) => sum + getModelTotalTokens(m), 0),
    [data]
  )

  // Launching an agent leaves an entry with no request and no tokens of its own.
  // It counts under Agent runs, so it has nothing to show in these lists.
  const usedModels = useMemo(
    () => (data?.by_model ?? []).filter((m) => getModelTotalTokens(m) > 0 || (m.requests ?? m.count) > 0),
    [data]
  )
  const usedProviders = (data?.by_provider ?? []).filter((p) => p.total_tokens > 0 || p.requests > 0)
  const tokensWithoutSplit = Math.max(0, totalTokens - effectiveInputTokens - outputTokens)

  const unpricedMetered = data?.cost_estimates?.unpriced_metered_requests ?? 0
  const pricedMetered =
    data?.cost_estimates?.priced_metered_requests ?? data?.billing_buckets?.api_runs ?? 0
  const meteredRequests =
    data?.billing_breakdown !== undefined
      ? data.billing_breakdown.metered_api_requests
      : data?.cost_estimates !== undefined
        ? pricedMetered + unpricedMetered
        : data?.billing_buckets?.api_runs ?? 0
  const estimatedApiChargesUsd =
    data?.cost_estimates !== undefined
      ? data.cost_estimates.estimated_api_charges_usd
      : data?.billing_buckets?.api_spend_usd ?? 0

  const retryAction = onRetry ?? onRefresh
  const isEmpty = !data || (modelRequests === 0 && totalTokens === 0)

  return (
    <div className="space-y-6">
      {/* Top control bar: Time period + Usage scope + Ledger freshness status */}
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <TimeFilter value={period} onChange={onPeriodChange} includeAll />

          <div className="flex flex-wrap items-center gap-3">
            <div
              role="group"
              aria-label="Usage scope"
              className="inline-flex items-center gap-1 bg-slate-100/90 dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800 rounded-xl p-1"
            >
              <button
                type="button"
                data-testid="scope-filter-all"
                aria-pressed={scope === 'all'}
                onClick={() => onScopeChange?.('all')}
                className={`inline-flex items-center justify-center min-h-[44px] px-3 py-1.5 text-sm rounded-lg transition-colors whitespace-nowrap ${
                  scope === 'all'
                    ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-medium'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                All local usage
              </button>
              <button
                type="button"
                data-testid="scope-filter-youros"
                aria-pressed={scope === 'youros'}
                onClick={() => onScopeChange?.('youros')}
                className={`inline-flex items-center justify-center min-h-[44px] px-3 py-1.5 text-sm rounded-lg transition-colors whitespace-nowrap ${
                  scope === 'youros'
                    ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-medium'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                yourOS only
              </button>
            </div>

            <UsageDataStatus
              indexingStatus={indexingStatus ?? data?.indexing_status}
              ledgerRevision={ledgerRevision ?? data?.ledger_revision}
              newerRevisionAvailable={newerRevisionAvailable}
              onRefresh={onRefresh ?? onRetry}
            />
          </div>
        </div>

        <div className="text-xs text-slate-600 dark:text-slate-400">
          {scope === 'all'
            ? 'Includes detected local provider sessions on this computer'
            : 'Only chats and agents started inside yourOS'}
        </div>
      </div>

      {/* Non-blocking or standalone error banner: never hidden behind cached data */}
      {fetchFailed && (
        <ErrorBanner
          testId="cost-error"
          message="Couldn't load usage data"
          action={retryAction ? { label: 'Try again', onClick: retryAction } : undefined}
          actionAriaLabel="Retry loading usage data"
        />
      )}

      {loading && !data ? (
        <div data-testid="cost-loading">
          <LoadingState variant="spinner" message="Loading usage data..." />
        </div>
      ) : !data && fetchFailed ? null : isEmpty ? (
        <div className={cardClass}>
          <EmptyState
            icon="insights"
            title="No usage recorded in this window"
            description="Chats and agent runs in this time range will appear here."
          />
        </div>
      ) : (
        data && (
          <div className="space-y-6">
            {/* Top 4 KPI Tiles */}
            <section data-testid="summary-card" className={cardClass}>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
                {/* 1. Estimated API charges */}
                <div data-testid="estimated-charges-tile">
                  <div className="text-sm text-slate-600 dark:text-slate-400 mb-1.5">
                    Estimated API charges
                  </div>
                  <div className="text-3xl font-bold text-slate-900 dark:text-white tabular-nums">
                    {formatUsd(estimatedApiChargesUsd)}
                  </div>
                  {unpricedMetered > 0 ? (
                    <div className="mt-1.5 flex items-center gap-1 text-xs font-medium text-amber-700 dark:text-amber-400">
                      <Icon name="warning" size={14} className="shrink-0" />
                      <span>
                        {unpricedMetered.toLocaleString('en-US')} metered{' '}
                        {unpricedMetered === 1 ? 'request' : 'requests'} could not be priced
                      </span>
                    </div>
                  ) : meteredRequests === 0 ? (
                    <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                      No metered usage detected
                    </div>
                  ) : (
                    <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                      Across {meteredRequests.toLocaleString('en-US')} metered{' '}
                      {meteredRequests === 1 ? 'request' : 'requests'}
                    </div>
                  )}
                </div>

                {/* 2. Tokens processed */}
                <div data-testid="tokens-processed-tile">
                  <div className="text-sm text-slate-600 dark:text-slate-400 mb-1.5">
                    Tokens processed
                  </div>
                  <div className="text-3xl font-bold text-blue-600 dark:text-blue-400 tabular-nums">
                    {formatTokenCount(totalTokens)}
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-x-6 gap-y-5 text-xs text-slate-600 dark:text-slate-400">
                    <div data-testid="input-tokens-tile" className="inline-flex items-center">
                      <span>Input: {formatTokenCount(effectiveInputTokens)}</span>
                      <ExplainPopover
                        metric="input_tokens"
                        period={period}
                        scope={scope}
                        label="Input tokens used"
                      />
                    </div>
                    <div data-testid="output-tokens-tile" className="inline-flex items-center">
                      <span>Output: {formatTokenCount(outputTokens)}</span>
                      <ExplainPopover
                        metric="output_tokens"
                        period={period}
                        scope={scope}
                        label="Output tokens used"
                      />
                    </div>
                    {tokensWithoutSplit > 0 && (
                      <div data-testid="tokens-without-split">
                        Total only: {formatTokenCount(tokensWithoutSplit)} (no input and output split reported)
                      </div>
                    )}
                  </div>
                </div>

                {/* 3. Model requests */}
                <div data-testid="model-requests-tile">
                  <div className="text-sm text-slate-600 dark:text-slate-400 mb-1.5">
                    Model requests
                  </div>
                  <div className="text-3xl font-bold text-cyan-700 dark:text-cyan-400 tabular-nums">
                    {modelRequests.toLocaleString('en-US')}
                  </div>
                  <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                    Completed model turns
                  </div>
                </div>

                {/* 4. Agent runs */}
                <div data-testid="agent-runs-tile">
                  <div className="flex items-center text-sm text-slate-600 dark:text-slate-400 mb-1.5">
                    <span>Agent runs</span>
                    <ExplainPopover
                      metric="agents_spawned"
                      period={period}
                      scope={scope}
                      label="Agent runs"
                    />
                  </div>
                  <div className="text-3xl font-bold text-purple-700 dark:text-purple-400 tabular-nums">
                    {(data.agent_count ?? 0).toLocaleString('en-US')}
                  </div>
                  <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                    Excludes chat sessions
                  </div>
                </div>
              </div>
            </section>

            {/* Billing Summary */}
            <UsageBillingSummary data={data} />

            {/* Two-column: Usage by provider and model + Usage over time */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              {/* Usage by provider and model */}
              <section data-testid="provider-model-card" className={cardClass}>
                <h2 className="text-lg font-semibold text-slate-900 dark:text-white mb-4">
                  Usage by provider and model
                </h2>

                {usedProviders.length > 0 && (
                  <div
                    data-testid="provider-summary-pills"
                    className="flex flex-wrap gap-2 mb-4 pb-4 border-b border-slate-200 dark:border-slate-800"
                  >
                    {usedProviders.map((p) => (
                      <div
                        key={p.provider}
                        data-testid={`provider-pill-${p.provider}`}
                        className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 text-xs"
                      >
                        <span className="font-semibold text-slate-900 dark:text-white">
                          {p.label}
                        </span>
                        <span className="text-slate-600 dark:text-slate-300 tabular-nums">
                          {formatTokenCount(p.total_tokens)} tokens
                        </span>
                        <span className="text-slate-600 dark:text-slate-400 tabular-nums">
                          ({p.requests.toLocaleString('en-US')}{' '}
                          {p.requests === 1 ? 'request' : 'requests'})
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {usedModels.length === 0 ? (
                  <div className="text-sm text-slate-600 dark:text-slate-400">
                    No model usage recorded in this window.
                  </div>
                ) : (
                  <div className="space-y-4">
                    {usedModels.map((m, idx) => {
                      const mTokens = getModelTotalTokens(m)
                      const mRequests = m.requests ?? m.count
                      const rawPct = modelTotalSum > 0 ? (mTokens / modelTotalSum) * 100 : 0
                      const pctLabel =
                        rawPct > 0 && rawPct < 1 ? rawPct.toFixed(1) : Math.round(rawPct).toString()
                      const badgeKind = resolveBillingKind(m.billing_method, m.billing_kind)

                      return (
                        <div key={`${m.provider ?? ''}:${m.runtime ?? ''}:${m.model}:${idx}`}>
                          <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                            <div className="flex flex-wrap items-center gap-2 min-w-0">
                              <span className="text-sm font-medium text-slate-900 dark:text-white">
                                {shortModelName(m.model)}
                              </span>
                              {badgeKind && <BillingKindBadge kind={badgeKind} />}
                            </div>
                            <span className="text-xs sm:text-sm text-slate-700 dark:text-slate-300 tabular-nums shrink-0">
                              {formatTokenCount(mTokens)} tokens ({pctLabel}%)
                            </span>
                          </div>
                          <div className="w-full h-2.5 bg-slate-100 dark:bg-slate-800 rounded-full overflow-hidden">
                            <div
                              className={`h-full rounded-full ${getModelColor(m.model)} transition-all duration-300`}
                              style={{
                                width: `${Math.min(100, rawPct)}%`,
                                minWidth: mTokens > 0 ? '4px' : '0',
                              }}
                            />
                          </div>
                          <div className="text-xs text-slate-600 dark:text-slate-400 mt-1 tabular-nums">
                            {mRequests.toLocaleString('en-US')} {mRequests === 1 ? 'request' : 'requests'}
                          </div>
                        </div>
                      )
                    })}
                  </div>
                )}
              </section>

              {/* Usage over time */}
              <section data-testid="usage-over-time-card" className={cardClass}>
                <h2 className="text-lg font-semibold text-slate-900 dark:text-white mb-4">
                  Usage over time
                </h2>
                {trackedDays.length === 0 ? (
                  <div className="text-sm text-slate-600 dark:text-slate-400">
                    No daily activity recorded in this window.
                  </div>
                ) : (
                  <div className="space-y-3.5">
                    {trackedDays.map((day) => {
                      const dayTokens = getDayTotalTokens(day)
                      const dayRequests = day.requests ?? day.count
                      const widthPct =
                        maxDayTokens > 0 ? Math.min(100, (dayTokens / maxDayTokens) * 100) : 0
                      return (
                        <div key={day.date}>
                          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 mb-1.5">
                            <span className="text-xs font-medium text-slate-800 dark:text-slate-200">
                              {formatShortDate(day.date)}
                            </span>
                            <span className="text-xs text-slate-700 dark:text-slate-300 tabular-nums">
                              {formatTokenCount(dayTokens)} tokens ({dayRequests.toLocaleString('en-US')}{' '}
                              {dayRequests === 1 ? 'request' : 'requests'})
                            </span>
                          </div>
                          <div className="w-full h-2.5 bg-slate-100 dark:bg-slate-800 rounded-full overflow-hidden">
                            <div
                              className="h-full bg-blue-600 dark:bg-blue-500 rounded-full transition-all duration-300"
                              style={{
                                width: `${widthPct}%`,
                                minWidth: dayTokens > 0 ? '4px' : '0',
                              }}
                            />
                          </div>
                        </div>
                      )
                    })}
                  </div>
                )}
              </section>
            </div>

            {/* Bottom Cache and compression */}
            <UsageCacheHealth
              data={data}
              period={period}
              scope={scope}
              savings={savings}
              kernelCache={kernelCache}
            />
          </div>
        )
      )}
    </div>
  )
}
