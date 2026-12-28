import { useState } from 'react'
import { Link } from 'react-router-dom'
import Icon from '../../components/Icon'
import { GeminiPlanStatus, type AntigravityStatus } from '../../components/GeminiPlanStatus'
import { LoadingState, ErrorBanner } from '../../components/ui'
import { isNativeIos } from '../../lib/serverOrigin'
import {
  formatTokenCount,
  formatShortDate,
  formatRelativeAge,
  formatCountdownUntil,
  shortModelName,
} from './usageFormatters'
import type {
  UsageProvidersResponse,
  ProviderUsageStatus,
  QuotaWindowSnapshot,
  ModelLimitSnapshot,
} from './types'

export interface PlansAndQuotasProps {
  data: UsageProvidersResponse | null
  loading: boolean
  error?: string | boolean | null
  onRetry?: () => void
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

type ConnectionState = NonNullable<ProviderUsageStatus['connection_state']>

const CONNECTION_META: Record<
  ConnectionState,
  { label: string; dotClass: string; badgeClass: string }
> = {
  ready: {
    label: 'Connected',
    dotClass: 'bg-emerald-500',
    badgeClass:
      'bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border border-emerald-500/30',
  },
  needs_sign_in: {
    label: 'Sign-in needed',
    dotClass: 'bg-amber-500',
    badgeClass:
      'bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-500/30',
  },
  plan_off: {
    label: 'Plan turned off',
    dotClass: 'bg-slate-500',
    badgeClass:
      'bg-slate-500/15 text-slate-700 dark:text-slate-300 border border-slate-500/30',
  },
  not_installed: {
    label: 'Not installed',
    dotClass: 'bg-slate-500',
    badgeClass:
      'bg-slate-500/15 text-slate-700 dark:text-slate-300 border border-slate-500/30',
  },
  too_old: {
    label: 'Update needed',
    dotClass: 'bg-amber-500',
    badgeClass:
      'bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-500/30',
  },
  unknown: {
    label: 'Status unknown',
    dotClass: 'bg-slate-500',
    badgeClass:
      'bg-slate-500/15 text-slate-700 dark:text-slate-300 border border-slate-500/30',
  },
}

function resolveConnectionState(provider: ProviderUsageStatus): ConnectionState {
  if (provider.connection_state && CONNECTION_META[provider.connection_state]) {
    return provider.connection_state
  }
  if (PLAN_AUTH_SOURCES.has((provider.auth_source || '').toLowerCase())) {
    return 'ready'
  }
  return 'unknown'
}

function formatPlanTier(tier: string | null | undefined): string | null {
  const raw = (tier ?? '').trim()
  if (!raw) return null
  const lower = raw.toLowerCase()
  if (lower === 'max') return 'Max'
  if (lower === 'pro') return 'Pro'
  if (lower === 'plus') return 'Plus'
  if (lower === 'google_plan' || lower === 'google plan') return 'Google plan'
  return raw
}

function isAntigravityStatus(
  state: ProviderUsageStatus['connection_state']
): state is AntigravityStatus {
  return (
    state === 'ready' ||
    state === 'needs_sign_in' ||
    state === 'not_installed' ||
    state === 'unknown'
  )
}

function isPlanIncluded(provider: ProviderUsageStatus): boolean {
  if (provider.billing_method === 'subscription') return true
  if (provider.billing_kind === 'plan') return true
  return PLAN_AUTH_SOURCES.has((provider.auth_source || '').toLowerCase())
}

const SESSION_TOKEN_LABELS: Record<'cache_read' | 'cache_create' | 'output' | 'billed', string> = {
  cache_read: 'Cache read',
  cache_create: 'Cache create',
  output: 'Output',
  billed: 'Total session context',
}

interface ProviderCardProps {
  providerKey: 'claude' | 'gemini' | 'codex'
  name: string
  icon: string
  solidColorClass: string
  provider: ProviderUsageStatus
  nowMs: number
}

function QuotaWindowsBars({
  activeWindows,
  providerLabel,
  solidColorClass,
  nowMs,
  testId,
}: {
  activeWindows: QuotaWindowSnapshot[]
  providerLabel: string
  solidColorClass: string
  nowMs: number
  testId: string
}) {
  const latestObservedEpoch = activeWindows.reduce((max, w) => {
    const obs = w.observed_at_epoch ?? 0
    return obs > max ? obs : max
  }, 0)

  return (
    <div className="space-y-3" data-testid={testId}>
      {activeWindows.map((w) => {
        const expired = Boolean(w.is_expired || w.status === 'expired')
        const clampedPct = Math.min(100, Math.max(0, Math.round(w.used_percent ?? 0)))
        const barColor =
          clampedPct >= 95
            ? 'bg-red-600'
            : clampedPct >= 80
              ? 'bg-amber-600'
              : solidColorClass

        return (
          <div
            key={w.window_key}
            className="bg-white/70 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700/70 rounded-lg p-3"
          >
            <div className="flex items-center justify-between gap-2 mb-1.5">
              <span className="text-xs font-semibold text-slate-800 dark:text-slate-200">
                {w.label}
              </span>
              {!expired && (
                <span className="text-xs font-semibold text-slate-800 dark:text-slate-200 tabular-nums">
                  {clampedPct}% used
                </span>
              )}
            </div>

            {expired ? (
              <p className="text-xs text-slate-600 dark:text-slate-400">
                Reset window passed; waiting for next {providerLabel} turn
              </p>
            ) : (
              <>
                <div
                  role="progressbar"
                  aria-label={`${w.label} quota usage`}
                  aria-valuenow={clampedPct}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  className="w-full h-2.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden mb-1.5"
                >
                  <div
                    className={`h-full rounded-full ${barColor} transition-all`}
                    style={{ width: `${clampedPct}%`, minWidth: clampedPct > 0 ? '4px' : '0' }}
                  />
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400">
                  {formatCountdownUntil(w.resets_at_epoch, nowMs)}
                </p>
              </>
            )}
          </div>
        )
      })}

      {latestObservedEpoch > 0 && (
        <p className="text-xs text-slate-500 dark:text-slate-400">
          Last reported by local runtime {formatRelativeAge(latestObservedEpoch, nowMs)}
        </p>
      )}
    </div>
  )
}

function ProviderQuotaSection({
  providerKey,
  provider,
  solidColorClass,
  nowMs,
}: {
  providerKey: 'claude' | 'gemini' | 'codex'
  provider: ProviderUsageStatus
  solidColorClass: string
  nowMs: number
}) {
  if (providerKey === 'codex') {
    const activeWindows = (provider.quota_windows ?? []).filter(
      (w): w is QuotaWindowSnapshot => w.status === 'ok' || w.status === 'expired'
    )

    if (activeWindows.length === 0) {
      return (
        <p className="text-xs text-slate-600 dark:text-slate-400">
          {provider.quota_note || 'No local quota snapshot reported yet. Run a Codex turn to record window status.'}
        </p>
      )
    }

    return (
      <QuotaWindowsBars
        activeWindows={activeWindows}
        providerLabel="Codex"
        solidColorClass={solidColorClass}
        nowMs={nowMs}
        testId="codex-quota-windows"
      />
    )
  }

  if (providerKey === 'claude') {
    const nowSec = nowMs / 1000
    const activeCooldown = (provider.quota_windows ?? []).find(
      (w) =>
        w.status === 'cooldown_rejected' &&
        !w.is_expired &&
        w.resets_at_epoch !== null &&
        w.resets_at_epoch > nowSec
    )

    if (activeCooldown) {
      return (
        <div
          data-testid="claude-cooldown-banner"
          className="p-3 rounded-lg bg-amber-500/15 border border-amber-500/30 text-amber-900 dark:text-amber-200 text-xs font-medium flex items-start gap-2"
        >
          <Icon name="schedule" size={16} className="text-amber-700 dark:text-amber-300 shrink-0 mt-0.5" />
          <span>
            Limit cooldown active: {formatCountdownUntil(activeCooldown.resets_at_epoch, nowMs)}
          </span>
        </div>
      )
    }

    const activeWindows = (provider.quota_windows ?? []).filter(
      (w): w is QuotaWindowSnapshot => w.status === 'ok' || w.status === 'expired'
    )

    if (activeWindows.length > 0) {
      return (
        <QuotaWindowsBars
          activeWindows={activeWindows}
          providerLabel="Claude"
          solidColorClass={solidColorClass}
          nowMs={nowMs}
          testId="claude-quota-windows"
        />
      )
    }

    return (
      <p className="text-xs text-slate-600 dark:text-slate-400">
        No active limit cooldown recorded. Remaining quota percentage is not reported locally.
      </p>
    )
  }

  return (
    <div className="space-y-2">
      {isAntigravityStatus(provider.connection_state) && (
        <GeminiPlanStatus status={provider.connection_state} />
      )}
      <p className="text-xs text-slate-600 dark:text-slate-400">
        Quota percentage is not reported by the local runtime.
      </p>
    </div>
  )
}

function formatRequestCount(requests: number): string {
  const safe = Number.isFinite(requests) && requests > 0 ? Math.round(requests) : 0
  return `${safe.toLocaleString('en-US')} ${safe === 1 ? 'request' : 'requests'}`
}

function ModelLimitsSection({
  providerKey,
  models,
}: {
  providerKey: 'claude' | 'gemini' | 'codex'
  models: ModelLimitSnapshot[]
}) {
  const [showAll, setShowAll] = useState(false)

  if (models.length === 0) return null

  const activeModels = models.filter(
    (m) => m.five_hour.requests > 0 || m.seven_day.requests > 0
  )
  const initialModels = activeModels.length > 0 ? activeModels : models.slice(0, 2)
  const hasHiddenModels = models.length > initialModels.length
  const visibleModels = showAll ? models : initialModels

  return (
    <div data-testid={`model-limits-${providerKey}`} className="space-y-2">
      <p className="text-xs font-semibold text-slate-700 dark:text-slate-300">
        Model activity
      </p>
      <div className="space-y-2">
        {visibleModels.map((m) => {
          const isShared =
            m.five_hour.scope === 'provider_shared' ||
            m.seven_day.scope === 'provider_shared'
          const label = m.display_name || shortModelName(m.model_id)

          return (
            <div
              key={m.model_id}
              className="bg-slate-100/80 dark:bg-slate-800/60 border border-slate-200/70 dark:border-slate-700/50 rounded-lg p-2.5 space-y-1.5"
            >
              <div className="flex items-center justify-between gap-2 min-w-0">
                <span className="text-xs font-semibold text-slate-900 dark:text-slate-100 truncate min-w-0">
                  {label}
                </span>
                <span className="text-xs text-slate-600 dark:text-slate-400 shrink-0">
                  {isShared ? 'Shared plan limit' : 'Local activity'}
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="min-w-0">
                  <p className="text-xs text-slate-600 dark:text-slate-400 truncate">
                    Last 5 hours
                  </p>
                  <p className="text-xs font-medium text-slate-800 dark:text-slate-200 tabular-nums truncate">
                    {formatRequestCount(m.five_hour.requests)} · {formatTokenCount(m.five_hour.tokens)}
                  </p>
                </div>
                <div className="min-w-0">
                  <p className="text-xs text-slate-600 dark:text-slate-400 truncate">
                    Last 7 days
                  </p>
                  <p className="text-xs font-medium text-slate-800 dark:text-slate-200 tabular-nums truncate">
                    {formatRequestCount(m.seven_day.requests)} · {formatTokenCount(m.seven_day.tokens)}
                  </p>
                </div>
              </div>
            </div>
          )
        })}
      </div>

      {hasHiddenModels && (
        <button
          type="button"
          aria-expanded={showAll}
          onClick={() => setShowAll((prev) => !prev)}
          className="inline-flex items-center justify-center min-h-[44px] w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white/60 dark:bg-slate-900/40 px-3 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
        >
          {showAll ? 'Show fewer models' : `Show all models (${models.length})`}
        </button>
      )}
    </div>
  )
}

function ProviderPlanCard({
  providerKey,
  name,
  icon,
  solidColorClass,
  provider,
  nowMs,
}: ProviderCardProps) {
  const connKey = resolveConnectionState(provider)
  const connMeta = CONNECTION_META[connKey]
  const planTier = formatPlanTier(provider.plan_tier)
  const includedInPlan = isPlanIncluded(provider)
  const requestsToday = provider.requests_today ?? provider.messages_today ?? 0
  const tokensToday = provider.tokens_today ?? 0

  const dailyRows = provider.recent_daily ?? []
  const dailyMetrics = dailyRows.map((d) => {
    const requests = d.requests ?? d.messages ?? 0
    const tokens = d.total_tokens ?? ((d.input_tokens || 0) + (d.output_tokens || 0))
    return { date: d.date, requests, tokens }
  })
  const maxDailyTokens = Math.max(...dailyMetrics.map((m) => m.tokens), 0)
  const maxDailyRequests = Math.max(...dailyMetrics.map((m) => m.requests), 1)
  const useTokenScale = maxDailyTokens > 0

  return (
    <div
      data-testid={`provider-card-${providerKey}`}
      className="bg-white/60 dark:bg-slate-900/50 rounded-xl p-5 border border-slate-200 dark:border-slate-800 flex flex-col justify-between gap-4"
    >
      <div className="space-y-4">
        {/* Header */}
        <div className="flex items-start justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-3 min-w-0 max-w-full">
            <div
              className={`w-10 h-10 rounded-full ${solidColorClass} flex items-center justify-center shrink-0 shadow-sm`}
            >
              <Icon name={icon} size={20} className="text-white" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <h3 className="font-semibold text-base text-slate-900 dark:text-white">{name}</h3>
                {planTier && (
                  <span className="inline-flex items-center text-xs px-2 py-0.5 rounded-full font-medium bg-slate-200/80 dark:bg-slate-800 text-slate-800 dark:text-slate-200 border border-slate-300/60 dark:border-slate-700">
                    {planTier}
                  </span>
                )}
              </div>
              {provider.account_label ? (
                <p className="text-xs text-slate-600 dark:text-slate-400 break-all">{provider.account_label}</p>
              ) : (
                <p className="text-xs text-slate-600 dark:text-slate-400 capitalize">
                  {(provider.auth_source || 'local').replace(/_/g, ' ')}
                </p>
              )}
            </div>
          </div>

          <div className="flex items-center gap-1.5 flex-wrap">
            <span
              className={`inline-flex items-center gap-1.5 text-xs px-2.5 py-0.5 rounded-full font-medium ${connMeta.badgeClass}`}
            >
              <span className={`w-1.5 h-1.5 rounded-full ${connMeta.dotClass}`} aria-hidden="true" />
              {connMeta.label}
            </span>
            {includedInPlan && (
              <span
                data-testid="billing-badge-plan"
                className="inline-flex items-center text-xs px-2.5 py-0.5 rounded-full font-medium bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border border-emerald-500/30"
              >
                Included in plan
              </span>
            )}
          </div>
        </div>

        {/* Today KPIs */}
        <div className="grid grid-cols-2 gap-3">
          <div className="bg-slate-100/80 dark:bg-slate-800/60 rounded-lg p-3 border border-slate-200/70 dark:border-slate-700/50">
            <p className="text-xs text-slate-600 dark:text-slate-400 mb-1">Requests today</p>
            <p className="text-xl font-bold text-slate-900 dark:text-white tabular-nums">
              {requestsToday.toLocaleString('en-US')}
            </p>
          </div>
          <div className="bg-slate-100/80 dark:bg-slate-800/60 rounded-lg p-3 border border-slate-200/70 dark:border-slate-700/50">
            <p className="text-xs text-slate-600 dark:text-slate-400 mb-1">Tokens today</p>
            <p className="text-xl font-bold text-slate-900 dark:text-white tabular-nums">
              {formatTokenCount(tokensToday)}
            </p>
          </div>
        </div>

        {/* Daily vertical bars */}
        {dailyMetrics.length > 0 && (
          <div>
            <p className="text-xs text-slate-600 dark:text-slate-400 mb-2">
              Daily activity ({dailyMetrics.length} days)
            </p>
            <div className="flex items-end gap-1.5" role="list" aria-label={`${name} daily usage`}>
              {dailyMetrics.map((d) => {
                const rawPct = useTokenScale
                  ? (d.tokens / maxDailyTokens) * 100
                  : (d.requests / maxDailyRequests) * 100
                const hasActivity = d.requests > 0 || d.tokens > 0
                const heightPct = hasActivity ? Math.max(rawPct, 12) : 0
                const shortDate = formatShortDate(d.date)
                const barLabel = `${shortDate}: ${d.requests.toLocaleString('en-US')} ${
                  d.requests === 1 ? 'request' : 'requests'
                }, ${formatTokenCount(d.tokens)} tokens`

                return (
                  <div
                    key={d.date}
                    role="listitem"
                    className="flex-1 min-w-0 flex flex-col items-center gap-1"
                  >
                    <div
                      className="w-full flex items-end justify-center bg-slate-100 dark:bg-slate-800/80 rounded-t"
                      style={{ height: '44px' }}
                    >
                      <div
                        role="img"
                        aria-label={barLabel}
                        title={barLabel}
                        className={`w-full rounded-t transition-all ${solidColorClass}`}
                        style={{
                          height: `${heightPct}%`,
                          minHeight: hasActivity ? '4px' : '0',
                        }}
                      />
                    </div>
                    <span className="sr-only text-xs">{barLabel}</span>
                    <span
                      aria-hidden="true"
                      className="text-xs text-slate-600 dark:text-slate-400 tabular-nums truncate max-w-full"
                    >
                      {d.date.length >= 10 ? d.date.slice(5) : shortDate}
                    </span>
                  </div>
                )
              })}
            </div>
          </div>
        )}

        {/* Quota status */}
        <ProviderQuotaSection
          providerKey={providerKey}
          provider={provider}
          solidColorClass={solidColorClass}
          nowMs={nowMs}
        />

        {/* Per-model activity limits */}
        {provider.model_limits && provider.model_limits.length > 0 && (
          <ModelLimitsSection
            providerKey={providerKey}
            models={provider.model_limits}
          />
        )}
      </div>

      {/* Footer actions */}
      <div className="pt-3 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between gap-3 flex-wrap">
        {provider.manage_url && !isNativeIos() ? (
          <a
            href={provider.manage_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 min-h-[44px] text-xs font-medium text-blue-700 dark:text-blue-400 hover:underline"
          >
            <span>Manage usage</span>
            <Icon name="open_in_new" size={14} />
          </a>
        ) : (
          <span className="text-xs text-slate-500 dark:text-slate-400">Local runtime</span>
        )}
        <Link
          to="/settings"
          className="inline-flex items-center gap-1 min-h-[44px] text-xs font-medium text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:underline"
        >
          <span>Settings</span>
          <Icon name="chevron_right" size={16} />
        </Link>
      </div>
    </div>
  )
}

export function PlansAndQuotas({
  data,
  loading,
  error,
  onRetry,
  nowMs = Date.now(),
}: PlansAndQuotasProps) {
  const errorMessage =
    typeof error === 'string' && error.trim()
      ? error
      : error
        ? "Couldn't load plan and quota status."
        : null

  if (loading && !data) {
    return (
      <div data-testid="subscription-panel">
        <LoadingState variant="spinner" message="Loading plans and quotas..." />
      </div>
    )
  }

  if (!data) {
    return (
      <div data-testid="subscription-panel">
        <ErrorBanner
          testId="plans-error"
          message={errorMessage ?? 'Plan and quota data is currently unavailable.'}
          action={onRetry ? { label: 'Try again', onClick: onRetry } : undefined}
          actionAriaLabel="Retry loading plans and quotas"
        />
      </div>
    )
  }

  const paidFallbackOn = data.allow_paid_fallback === true
  const sessionTokens = data.claude.session_tokens
  const sessionTokenKeys = (['cache_read', 'cache_create', 'output', 'billed'] as const).filter(
    (k) => (sessionTokens?.[k] ?? 0) > 0
  )

  return (
    <div data-testid="subscription-panel" className="space-y-6">
      {errorMessage && (
        <ErrorBanner
          testId="plans-error"
          message={errorMessage}
          action={onRetry ? { label: 'Try again', onClick: onRetry } : undefined}
          actionAriaLabel="Retry loading plans and quotas"
        />
      )}

      <div>
        <h2 className="text-lg font-semibold text-slate-900 dark:text-white mb-1">
          Plans and Quotas
        </h2>
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Local plan readiness, daily requests and tokens, and last-reported quota windows. Plan usage is covered by your flat-rate subscriptions and is never shown as dollar charges.
        </p>
      </div>

      {/* Billing guardrail banner */}
      <div
        data-testid="paid-fallback-banner"
        className={`rounded-xl p-4 border flex flex-col sm:flex-row sm:items-center justify-between gap-3 ${
          paidFallbackOn
            ? 'bg-amber-500/10 border-amber-500/30 text-amber-900 dark:text-amber-200'
            : 'bg-emerald-500/10 border-emerald-500/30 text-emerald-900 dark:text-emerald-200'
        }`}
      >
        <div className="flex items-start gap-3">
          <Icon
            name={paidFallbackOn ? 'info' : 'verified_user'}
            size={20}
            className={
              paidFallbackOn
                ? 'text-amber-700 dark:text-amber-400 shrink-0 mt-0.5'
                : 'text-emerald-700 dark:text-emerald-400 shrink-0 mt-0.5'
            }
          />
          <p className="text-sm">
            {paidFallbackOn
              ? 'Automatic paid API fallback is on in Settings.'
              : 'Automatic paid API fallback is off. Reaching plan limits will not switch automatically to metered API billing.'}
          </p>
        </div>
        <Link
          to="/settings"
          className={`inline-flex items-center justify-center min-h-[44px] px-3.5 py-2 rounded-lg text-xs font-semibold transition-colors shrink-0 ${
            paidFallbackOn
              ? 'bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-amber-900 dark:text-amber-200'
              : 'bg-emerald-500/15 hover:bg-emerald-500/25 border border-emerald-500/30 text-emerald-900 dark:text-emerald-200'
          }`}
        >
          Manage in Settings
        </Link>
      </div>

      {/* Provider cards. Columns follow the room left beside the chat panel, not the window. */}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,17rem),1fr))] gap-4">
        <ProviderPlanCard
          providerKey="claude"
          name="Claude"
          icon="auto_awesome"
          solidColorClass="bg-purple-600"
          provider={data.claude}
          nowMs={nowMs}
        />
        <ProviderPlanCard
          providerKey="gemini"
          name="Gemini"
          icon="stars"
          solidColorClass="bg-blue-600"
          provider={data.gemini}
          nowMs={nowMs}
        />
        {data.codex && (
          <ProviderPlanCard
            providerKey="codex"
            name="Codex"
            icon="terminal"
            solidColorClass="bg-emerald-600"
            provider={data.codex}
            nowMs={nowMs}
          />
        )}
      </div>

      {/* Claude active session token snapshot (only when at least one metric > 0) */}
      {sessionTokenKeys.length > 0 && (
        <div
          data-testid="claude-session-snapshot"
          className="bg-white/60 dark:bg-slate-900/50 border border-slate-200 dark:border-slate-800 p-5 rounded-xl"
        >
          <h3 className="text-sm font-semibold mb-3 text-slate-800 dark:text-slate-200">
            Current session: Claude token snapshot
          </h3>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-sm">
            {sessionTokenKeys.map((key) => {
              const val = sessionTokens?.[key] ?? 0
              return (
                <div
                  key={key}
                  className="bg-slate-100/80 dark:bg-slate-800/60 border border-slate-200/70 dark:border-slate-700/50 rounded-lg p-3"
                >
                  <p className="text-xs text-slate-600 dark:text-slate-400 mb-1">
                    {SESSION_TOKEN_LABELS[key]}
                  </p>
                  <p className="font-bold text-slate-900 dark:text-white tabular-nums">
                    {formatTokenCount(val)}
                  </p>
                </div>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

export default PlansAndQuotas
