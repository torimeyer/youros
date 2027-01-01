import { useMemo } from 'react'
import Icon from '../../components/Icon'
import TimeFilter, { type TimePeriod } from '../../components/TimeFilter'
import { EmptyState, ErrorBanner, LoadingState } from '../../components/ui'
import ExplainPopover from './ExplainPopover'
import UsageBillingSummary, { BillingKindBadge, resolveBillingKind } from './UsageBillingSummary'
import UsageCacheHealth from './UsageCacheHealth'
import UsageDataStatus from './UsageDataStatus'
import {
  formatCountdownUntil,
  formatShortDate,
  formatTokenCount,
  formatUsd,
  getModelColor,
  getQuotaBarColor,
  getQuotaPercentTextColor,
  shortModelName,
} from './usageFormatters'
import type {
  CostData,
  DateBreakdown,
  IndexingStatus,
  KernelCacheData,
  ModelBreakdown,
  ProviderUsageStatus,
  QuotaWindowSnapshot,
  SavingsData,
  UsageProvidersResponse,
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
  plans?: UsageProvidersResponse | null
  plansLoading?: boolean
  plansFailed?: boolean
  onRetryPlans?: () => void
  onOpenPlansTab?: () => void
  nowMs?: number
}

const PLAN_AUTH_SOURCES = new Set([
  'subscription',
  'plan',
  'claude_cli',
  'gemini_cli',
  'codex_cli',
  'chatgpt_plan',
  'google_plan',
  'antigravity',
])

function isProviderConnected(provider: ProviderUsageStatus | undefined): provider is ProviderUsageStatus {
  if (!provider) return false
  if (provider.connection_state) {
    return provider.connection_state === 'ready'
  }
  return PLAN_AUTH_SOURCES.has((provider.auth_source || '').toLowerCase())
}

function formatPlanTierLabel(tier: string | null | undefined): string | null {
  const raw = (tier ?? '').trim()
  if (!raw) return null
  const lower = raw.toLowerCase()
  if (lower === 'max') return 'Max'
  if (lower === 'pro') return 'Pro'
  if (lower === 'plus') return 'Plus'
  if (lower === 'google_plan' || lower === 'google plan') return 'Google plan'
  return raw
}

interface OverviewProviderEntry {
  key: 'claude' | 'gemini' | 'codex'
  name: string
  icon: string
  iconBgClass: string
  provider: ProviderUsageStatus
}

function ProviderLimitCard({
  entry,
  nowMs,
}: {
  entry: OverviewProviderEntry
  nowMs: number
}) {
  const { key, name, icon, iconBgClass, provider } = entry
  const planTier = formatPlanTierLabel(provider.plan_tier)
  const nowSec = nowMs / 1000
  const windows = provider.quota_windows ?? []

  const activeCooldown = windows.find(
    (w) =>
      w.status === 'cooldown_rejected' &&
      !w.is_expired &&
      w.resets_at_epoch !== null &&
      w.resets_at_epoch > nowSec
  )

  const reportedWindows = windows.filter(
    (w): w is QuotaWindowSnapshot =>
      w.status === 'ok' || w.status === 'expired'
  )

  return (
    <div
      data-testid={`overview-plan-limit-${key}`}
      className="bg-slate-50/80 dark:bg-slate-800/50 border border-slate-200/80 dark:border-slate-700/60 rounded-lg p-4 flex flex-col gap-3"
    >
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className={`w-8 h-8 rounded-full ${iconBgClass} flex items-center justify-center shrink-0 shadow-sm`}
          >
            <Icon name={icon} size={16} className="text-white" />
          </div>
          <div className="flex items-center gap-1.5 flex-wrap min-w-0">
            <span className="text-sm font-semibold text-slate-900 dark:text-white">
              {name}
            </span>
            {planTier && (
              <span className="inline-flex items-center text-xs px-2 py-0.5 rounded-full font-medium bg-slate-200/80 dark:bg-slate-700/80 text-slate-800 dark:text-slate-200">
                {planTier}
              </span>
            )}
          </div>
        </div>
        <span className="inline-flex items-center gap-1.5 text-xs px-2 py-0.5 rounded-full font-medium bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border border-emerald-500/30">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" aria-hidden="true" />
          Connected
        </span>
      </div>

      {activeCooldown ? (
        <div className="space-y-1.5" data-testid={`overview-plan-cooldown-${key}`}>
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-slate-700 dark:text-slate-300">
              {activeCooldown.label || 'Plan limit'}
            </span>
            <span className={`text-xs font-semibold tabular-nums ${getQuotaPercentTextColor(100)}`}>
              100% used
            </span>
          </div>
          <div
            role="progressbar"
            aria-label={`${name} ${activeCooldown.label || 'plan limit'} usage`}
            aria-valuenow={100}
            aria-valuemin={0}
            aria-valuemax={100}
            className="w-full h-2.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden"
          >
            <div
              data-testid={`overview-plan-bar-${key}-cooldown`}
              className={`h-full rounded-full ${getQuotaBarColor(100)} transition-all duration-300`}
              style={{ width: '100%' }}
            />
          </div>
          <p className="text-xs text-slate-600 dark:text-slate-400">
            {formatCountdownUntil(activeCooldown.resets_at_epoch, nowMs)}
          </p>
        </div>
      ) : reportedWindows.length > 0 ? (
        <div className="space-y-3">
          {reportedWindows.map((w) => {
            const expired = Boolean(w.is_expired || w.status === 'expired')
            const hasPercent =
              !expired && w.used_percent !== null && w.used_percent !== undefined && Number.isFinite(w.used_percent)
            const clampedPct = hasPercent ? Math.min(100, Math.max(0, Math.round(w.used_percent!))) : null
            const hasReset =
              !expired &&
              w.resets_at_epoch !== null &&
              w.resets_at_epoch !== undefined &&
              Number.isFinite(w.resets_at_epoch) &&
              w.resets_at_epoch > 0

            return (
              <div
                key={w.window_key}
                data-testid={`overview-plan-window-${key}-${w.window_key}`}
                className="space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-slate-700 dark:text-slate-300">
                    {w.label}
                  </span>
                  {expired ? (
                    <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
                      Window reset
                    </span>
                  ) : clampedPct !== null ? (
                    <span className={`text-xs font-semibold tabular-nums ${getQuotaPercentTextColor(clampedPct)}`}>
                      {clampedPct}% used
                    </span>
                  ) : (
                    <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
                      Not reported
                    </span>
                  )}
                </div>

                {clampedPct !== null ? (
                  <div
                    role="progressbar"
                    aria-label={`${name} ${w.label} usage`}
                    aria-valuenow={clampedPct}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    className="w-full h-2.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden"
                  >
                    <div
                      data-testid={`overview-plan-bar-${key}-${w.window_key}`}
                      className={`h-full rounded-full ${getQuotaBarColor(clampedPct)} transition-all duration-300`}
                      style={{ width: `${clampedPct}%`, minWidth: clampedPct > 0 ? '4px' : '0' }}
                    />
                  </div>
                ) : (
                  <div
                    data-testid={`overview-plan-bar-${key}-${w.window_key}-unavailable`}
                    className="w-full h-2.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden"
                    aria-hidden="true"
                  />
                )}

                {expired ? (
                  <p className="text-xs text-slate-600 dark:text-slate-400">
                    Reset window passed. Waiting for next {name} turn.
                  </p>
                ) : hasReset ? (
                  <p className="text-xs text-slate-600 dark:text-slate-400">
                    {formatCountdownUntil(w.resets_at_epoch, nowMs)}
                  </p>
                ) : null}
              </div>
            )
          })}
        </div>
      ) : (
        <div
          data-testid={`overview-plan-limit-${key}-unavailable`}
          className="space-y-1.5"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-slate-700 dark:text-slate-300">
              Plan limit
            </span>
            <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
              Not reported
            </span>
          </div>
          <div
            data-testid={`overview-plan-bar-${key}-unavailable`}
            className="w-full h-2.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden"
            aria-hidden="true"
          />
          <p className="text-xs text-slate-600 dark:text-slate-400">
            Limit percentage and reset time are not reported by {name}.
          </p>
        </div>
      )}
    </div>
  )
}

function AiPlanLimitsSection({
  plans,
  loading,
  failed,
  onRetry,
  onOpenPlansTab,
  nowMs,
}: {
  plans?: UsageProvidersResponse | null
  loading?: boolean
  failed?: boolean
  onRetry?: () => void
  onOpenPlansTab?: () => void
  nowMs: number
}) {
  if (plans === undefined && !loading && !failed) {
    return null
  }

  const connectedProviders: OverviewProviderEntry[] = []
  if (plans) {
    if (isProviderConnected(plans.claude)) {
      connectedProviders.push({
        key: 'claude',
        name: 'Claude',
        icon: 'auto_awesome',
        iconBgClass: 'bg-purple-600',
        provider: plans.claude,
      })
    }
    if (isProviderConnected(plans.codex)) {
      connectedProviders.push({
        key: 'codex',
        name: 'Codex',
        icon: 'terminal',
        iconBgClass: 'bg-emerald-600',
        provider: plans.codex,
      })
    }
    if (isProviderConnected(plans.gemini)) {
      connectedProviders.push({
        key: 'gemini',
        name: 'Gemini',
        icon: 'stars',
        iconBgClass: 'bg-blue-600',
        provider: plans.gemini,
      })
    }
  }

  return (
    <section
      data-testid="ai-plan-limits-card"
      className={cardClass}
    >
      <div className="flex flex-wrap items-start justify-between gap-3 mb-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
            AI Plan Limits
          </h2>
          <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
            Live subscription limits and reset times reported by your connected AI tools.
          </p>
        </div>
        {onOpenPlansTab && (
          <button
            type="button"
            data-testid="overview-open-plans-tab"
            onClick={onOpenPlansTab}
            className="inline-flex items-center gap-1 min-h-[44px] px-3 py-1.5 rounded-lg text-xs font-medium text-blue-700 dark:text-blue-400 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
          >
            <span>Plans and Quotas</span>
            <Icon name="chevron_right" size={16} />
          </button>
        )}
      </div>

      {loading && !plans ? (
        <div data-testid="ai-plan-limits-loading" className="text-sm text-slate-600 dark:text-slate-400 py-2">
          Loading AI plan limits...
        </div>
      ) : failed && !plans ? (
        <ErrorBanner
          testId="ai-plan-limits-error"
          message="Couldn't load AI plan limits"
          action={onRetry ? { label: 'Try again', onClick: onRetry } : undefined}
          actionAriaLabel="Retry loading AI plan limits"
        />
      ) : connectedProviders.length === 0 ? (
        <div
          data-testid="ai-plan-limits-empty"
          className="text-sm text-slate-600 dark:text-slate-400 py-1"
        >
          No connected AI plans detected yet. Connect Claude, Codex, or Gemini in Settings to track plan limits here.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {connectedProviders.map((entry) => (
            <ProviderLimitCard key={entry.key} entry={entry} nowMs={nowMs} />
          ))}
        </div>
      )}
    </section>
  )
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
  plans,
  plansLoading = false,
  plansFailed = false,
  onRetryPlans,
  onOpenPlansTab,
  nowMs = Date.now(),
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
      {/* AI Plan Limits right at the top of Overview */}
      <AiPlanLimitsSection
        plans={plans}
        loading={plansLoading}
        failed={plansFailed}
        onRetry={onRetryPlans}
        onOpenPlansTab={onOpenPlansTab}
        nowMs={nowMs}
      />

      {/* Top control bar: Time period + Usage scope + Ledger freshness status */}
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <TimeFilter value={period} onChange={onPeriodChange} includeAll />

          <div className="flex flex-wrap items-center gap-3">
            <div
              role="group"
              aria-label="Usage scope"
              className="inline-flex items-center gap-1"
            >
              <button
                type="button"
                data-testid="scope-filter-all"
                aria-pressed={scope === 'all'}
                onClick={() => onScopeChange?.('all')}
                className={`inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 text-sm font-medium rounded-lg border transition-colors whitespace-nowrap cursor-pointer ${
                  scope === 'all'
                    ? 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-300 dark:border-blue-500/40'
                    : 'bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                All local usage
              </button>
              <button
                type="button"
                data-testid="scope-filter-youros"
                aria-pressed={scope === 'youros'}
                onClick={() => onScopeChange?.('youros')}
                className={`inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 text-sm font-medium rounded-lg border transition-colors whitespace-nowrap cursor-pointer ${
                  scope === 'youros'
                    ? 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-300 dark:border-blue-500/40'
                    : 'bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 hover:text-slate-900 dark:hover:text-white'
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

        <p className="text-xs text-slate-500 dark:text-slate-400">
          {scope === 'all'
            ? 'Includes detected local provider sessions on this computer'
            : 'Only chats and agents started inside yourOS'}
        </p>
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
            <UsageBillingSummary data={data} allowPaidFallback={plans?.allow_paid_fallback} />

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
