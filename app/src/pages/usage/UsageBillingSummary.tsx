import Icon from '../../components/Icon'
import { formatTokenCount, formatUsd } from './usageFormatters'
import type {
  BillingKind,
  BillingMethod,
  BillingMethodBreakdown,
  CostData,
  CostEstimatesSummary,
} from './types'

const BILLING_KIND_META: Record<BillingKind, { label: string; badgeClass: string }> = {
  plan: {
    label: 'Included in plan',
    badgeClass: 'bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border border-emerald-500/30',
  },
  api: {
    label: 'API spend',
    badgeClass: 'bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-500/30',
  },
  estimate: {
    label: 'Estimated',
    badgeClass: 'bg-blue-500/15 text-blue-800 dark:text-blue-300 border border-blue-500/30',
  },
  unavailable: {
    label: 'Not available',
    badgeClass: 'bg-slate-500/15 text-slate-700 dark:text-slate-300 border border-slate-500/30',
  },
}

export function resolveBillingKind(
  billingMethod?: BillingMethod,
  billingKind?: BillingKind
): BillingKind | null {
  if (billingKind) return billingKind
  if (billingMethod === 'subscription') return 'plan'
  if (billingMethod === 'metered_api') return 'api'
  if (billingMethod === 'unknown') return 'unavailable'
  return null
}

export function BillingKindBadge({ kind }: { kind: BillingKind }) {
  const meta = BILLING_KIND_META[kind] ?? BILLING_KIND_META.unavailable
  return (
    <span
      data-testid={`billing-badge-${kind}`}
      className={`inline-flex items-center text-xs px-2 py-0.5 rounded-full font-medium ${meta.badgeClass}`}
    >
      {meta.label}
    </span>
  )
}

function formatSharePct(pct: number): string {
  const safe = Number.isFinite(pct) && pct >= 0 ? pct : 0
  if (Math.abs(Math.round(safe) - safe) < 0.05) {
    return `${Math.round(safe)}%`
  }
  return `${safe.toFixed(1)}%`
}

export interface UsageBillingSummaryProps {
  data: CostData
  className?: string
}

export default function UsageBillingSummary({ data, className = '' }: UsageBillingSummaryProps) {
  const hasNewBreakdown = Boolean(data.billing_breakdown || data.cost_estimates)
  const legacyBuckets = data.billing_buckets

  if (!hasNewBreakdown && !legacyBuckets) {
    return null
  }

  const isLegacyFallback = !data.billing_breakdown && Boolean(legacyBuckets)

  const breakdown: BillingMethodBreakdown = data.billing_breakdown ?? (() => {
    const subReqs = legacyBuckets?.plan_runs ?? 0
    const apiReqs = legacyBuckets?.api_runs ?? 0
    const unkReqs = legacyBuckets?.unavailable_runs ?? 0
    const totalReqs = subReqs + apiReqs + unkReqs
    const subPct = totalReqs > 0 ? (subReqs / totalReqs) * 100 : 0
    const apiPct = totalReqs > 0 ? (apiReqs / totalReqs) * 100 : 0
    const unkPct = totalReqs > 0 ? Math.max(0, 100 - subPct - apiPct) : 0
    return {
      subscription_tokens: legacyBuckets?.plan_tokens ?? 0,
      subscription_requests: subReqs,
      subscription_pct: subPct,
      metered_api_tokens: 0,
      metered_api_requests: apiReqs,
      metered_api_pct: apiPct,
      unknown_tokens: 0,
      unknown_requests: unkReqs,
      unknown_pct: unkPct,
    }
  })()

  const costEstimates: CostEstimatesSummary = data.cost_estimates ?? {
    estimated_api_charges_usd: legacyBuckets?.api_spend_usd ?? 0,
    priced_metered_requests: legacyBuckets?.api_runs ?? 0,
    unpriced_metered_requests: 0,
    subscription_api_equivalent_usd: legacyBuckets?.estimated_api_equivalent_usd ?? 0,
    priced_subscription_requests: legacyBuckets?.estimated_runs ?? 0,
    unpriced_subscription_requests: 0,
    pricing_version: data.pricing_version ?? '',
    pricing_verified_date: '',
  }

  const unpricedMetered = costEstimates.unpriced_metered_requests ?? 0

  return (
    <section
      data-testid="billing-buckets-card"
      className={[
        'bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-5 sm:p-6 rounded-xl transition-colors',
        className,
      ]
        .filter(Boolean)
        .join(' ')}
    >
      <div className="mb-4">
        <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
          How this usage is billed
        </h2>
        <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
          Every request belongs to one billing method below. Dollar estimates are calculated separately from known provider token rates.
        </p>
      </div>

      {/* Mutually exclusive billing method breakdown summing to 100% */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 mb-4">
        {/* Included in subscription */}
        <div
          data-testid="billing-bucket-plan"
          className="bg-slate-100/70 dark:bg-slate-800/50 border border-slate-200 dark:border-slate-700/60 rounded-lg p-4"
        >
          <div className="flex items-center justify-between gap-2 mb-2">
            <span className="text-xs font-semibold text-emerald-800 dark:text-emerald-300">
              Included in subscription
            </span>
            <span className="text-xs font-semibold tabular-nums px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-800 dark:text-emerald-300">
              {formatSharePct(breakdown.subscription_pct)}
            </span>
          </div>
          <div className="text-2xl font-bold text-emerald-700 dark:text-emerald-400 tabular-nums">
            {formatTokenCount(breakdown.subscription_tokens)} tokens
          </div>
          <div className="w-full h-1.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden my-2">
            <div
              className="h-full bg-emerald-500 rounded-full"
              style={{ width: `${Math.min(100, Math.max(0, breakdown.subscription_pct))}%` }}
            />
          </div>
          <div className="text-xs text-slate-600 dark:text-slate-400">
            {breakdown.subscription_requests.toLocaleString('en-US')}{' '}
            {breakdown.subscription_requests === 1 ? 'request' : 'requests'} · Covered by flat-rate plan
          </div>
        </div>

        {/* Metered API usage */}
        <div
          data-testid="billing-bucket-api"
          className="bg-slate-100/70 dark:bg-slate-800/50 border border-slate-200 dark:border-slate-700/60 rounded-lg p-4"
        >
          <div className="flex items-center justify-between gap-2 mb-2">
            <span className="text-xs font-semibold text-amber-800 dark:text-amber-300">
              Metered API usage
            </span>
            <span className="text-xs font-semibold tabular-nums px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-800 dark:text-amber-300">
              {formatSharePct(breakdown.metered_api_pct)}
            </span>
          </div>
          <div className="text-2xl font-bold text-amber-700 dark:text-amber-400 tabular-nums">
            {isLegacyFallback
              ? `${breakdown.metered_api_requests.toLocaleString('en-US')} ${breakdown.metered_api_requests === 1 ? 'request' : 'requests'}`
              : `${formatTokenCount(breakdown.metered_api_tokens)} tokens`}
          </div>
          <div className="w-full h-1.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden my-2">
            <div
              className="h-full bg-amber-500 rounded-full"
              style={{ width: `${Math.min(100, Math.max(0, breakdown.metered_api_pct))}%` }}
            />
          </div>
          <div className="text-xs text-slate-600 dark:text-slate-400">
            {isLegacyFallback
              ? 'Billed per token via API key'
              : `${breakdown.metered_api_requests.toLocaleString('en-US')} ${breakdown.metered_api_requests === 1 ? 'request' : 'requests'} · Billed per token via API key`}
          </div>
        </div>

        {/* Unknown billing method */}
        <div
          data-testid="billing-bucket-unavailable"
          className="bg-slate-100/70 dark:bg-slate-800/50 border border-slate-200 dark:border-slate-700/60 rounded-lg p-4"
        >
          <div className="flex items-center justify-between gap-2 mb-2">
            <span className="text-xs font-semibold text-slate-700 dark:text-slate-300">
              Unknown billing method
            </span>
            <span className="text-xs font-semibold tabular-nums px-2 py-0.5 rounded-full bg-slate-500/15 text-slate-700 dark:text-slate-300">
              {formatSharePct(breakdown.unknown_pct)}
            </span>
          </div>
          <div className="text-2xl font-bold text-slate-700 dark:text-slate-200 tabular-nums">
            {breakdown.unknown_requests.toLocaleString('en-US')}{' '}
            {breakdown.unknown_requests === 1 ? 'request' : 'requests'}
          </div>
          <div className="w-full h-1.5 bg-slate-200 dark:bg-slate-700 rounded-full overflow-hidden my-2">
            <div
              className="h-full bg-slate-500 rounded-full"
              style={{ width: `${Math.min(100, Math.max(0, breakdown.unknown_pct))}%` }}
            />
          </div>
          <div className="text-xs text-slate-600 dark:text-slate-400">
            Historical log without recorded sign-in mode
          </div>
        </div>
      </div>

      {/* Orthogonal cost estimation row */}
      <div
        data-testid="cost-estimates-row"
        className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-4 border-t border-slate-200 dark:border-slate-800"
      >
        <div
          data-testid="estimated-api-charges-card"
          className="bg-white/60 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-lg p-4"
        >
          <div className="text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
            Estimated API charges
          </div>
          <div className="flex flex-wrap items-baseline gap-2">
            <span className="text-2xl font-bold text-slate-900 dark:text-white tabular-nums">
              {formatUsd(costEstimates.estimated_api_charges_usd)}
            </span>
            {unpricedMetered > 0 && (
              <span className="text-xs font-medium px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-500/30">
                Incomplete pricing
              </span>
            )}
          </div>
          {unpricedMetered > 0 ? (
            <div
              data-testid="unpriced-metered-warning"
              className="mt-1.5 flex items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400"
            >
              <Icon name="warning" size={14} className="shrink-0" />
              <span>
                {unpricedMetered.toLocaleString('en-US')} metered{' '}
                {unpricedMetered === 1 ? 'request' : 'requests'} could not be priced
              </span>
            </div>
          ) : (
            <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
              Metered requests with known pricing
            </div>
          )}
        </div>

        <div
          data-testid="billing-bucket-estimate"
          className="bg-white/60 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-lg p-4"
        >
          <div className="text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
            Subscription API equivalent
          </div>
          <div className="text-2xl font-bold text-blue-700 dark:text-blue-400 tabular-nums">
            {formatUsd(costEstimates.subscription_api_equivalent_usd, { approximate: true })}
          </div>
          <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
            Estimated metered equivalent of plan usage, not billed to you
          </div>
        </div>
      </div>
    </section>
  )
}
