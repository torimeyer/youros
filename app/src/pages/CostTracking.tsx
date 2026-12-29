import { demoStorageGuard } from '../lib/demoMode'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import PageShell from '../components/PageShell'
import type { TimePeriod } from '../components/TimeFilter'
import { api } from '../lib/api'
import { reportError } from '../lib/reportError'
import { PageHeader, PageExplainer, FilterTabs, Button } from '../components/ui'
import PlansAndQuotas from './usage/PlansAndQuotas'
import UsageHistory from './usage/UsageHistory'
import UsageOverview from './usage/UsageOverview'
import {
  clearUsageCache,
  loadCachedUsage,
  removeOldUsageCaches,
  saveCachedUsage,
} from './usage/usageCache'
import type {
  CostData,
  KernelCacheData,
  LocalSourcesSettings,
  SavingsData,
  UsageProvidersResponse,
  UsageScope,
  UsageTabId,
} from './usage/types'

const PERIOD_KEY = 'myos_cost_period'
const SCOPE_KEY = 'myos_usage_scope'
const INDEXING_POLL_MS = 2500
// Refresh reads new sessions before it answers, and the very first read can be long.
const REFRESH_TIMEOUT_MS = 120_000

const TABS = [
  { id: 'overview', label: 'Overview', testId: 'tab-overview' },
  { id: 'plans', label: 'Plans and Quotas', shortLabel: 'Plans', testId: 'tab-plans' },
  { id: 'history', label: 'History and Projects', shortLabel: 'History', testId: 'tab-history' },
]

/** Old links used ?tab=spending and ?tab=subscription. */
function resolveTab(raw: string | null): UsageTabId {
  if (raw === 'plans' || raw === 'subscription') return 'plans'
  if (raw === 'history') return 'history'
  return 'overview'
}

function readPeriod(): TimePeriod {
  const saved = demoStorageGuard.readLocalStorage(PERIOD_KEY)
  return saved === 'today' || saved === 'week' || saved === 'month' || saved === 'all' ? saved : 'week'
}

export default function CostTracking() {
  const [searchParams, setSearchParams] = useSearchParams()
  const activeTab = resolveTab(searchParams.get('tab'))

  const [period, setPeriod] = useState<TimePeriod>(readPeriod)
  const [scope, setScope] = useState<UsageScope>(() =>
    demoStorageGuard.readLocalStorage(SCOPE_KEY) === 'youros' ? 'youros' : 'all'
  )
  const viewKey = `${period}:${scope}`

  // Each result is stored with the view it belongs to, so numbers for one time
  // range can never appear under another one's label.
  const [costs, setCosts] = useState<{ key: string; data: CostData } | null>(null)
  const [savings, setSavings] = useState<{ key: string; data: SavingsData } | null>(null)
  const [kernelCache, setKernelCache] = useState<{ key: string; data: KernelCacheData } | null>(null)
  const [failedKey, setFailedKey] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)

  const [plans, setPlans] = useState<UsageProvidersResponse | null>(null)
  const [plansLoading, setPlansLoading] = useState(false)
  const [plansFailed, setPlansFailed] = useState(false)

  const [sourcesDraft, setSourcesDraft] = useState<LocalSourcesSettings | null>(null)
  const [clearingLedger, setClearingLedger] = useState(false)

  const costsRequest = useRef(0)
  const plansRequest = useRef(0)
  const cacheHealthRequest = useRef(0)

  const [cached, setCached] = useState<{ key: string; data: CostData | null }>(() => ({
    key: viewKey,
    data: loadCachedUsage(period, scope),
  }))
  if (cached.key !== viewKey) {
    setCached({ key: viewKey, data: loadCachedUsage(period, scope) })
  }
  const data = costs?.key === viewKey ? costs.data : cached.key === viewKey ? cached.data : null
  const fetchFailed = failedKey === viewKey

  const fetchCosts = useCallback(
    async (opts: { readNow?: boolean; quiet?: boolean } = {}) => {
      const id = ++costsRequest.current
      const key = `${period}:${scope}`
      if (!opts.quiet) setRefreshing(true)
      try {
        const path = `/costs?period=${period}&scope=${scope}`
        const res = opts.readNow
          ? await api.get<CostData>(`${path}&refresh=true`, { timeoutMs: REFRESH_TIMEOUT_MS })
          : await api.get<CostData>(path)
        if (costsRequest.current !== id) return
        setCosts({ key, data: res })
        saveCachedUsage(period, scope, res)
        setFailedKey(null)
      } catch (e) {
        if (costsRequest.current !== id) return
        reportError('Failed to fetch usage data', e)
        setFailedKey(key)
      } finally {
        if (costsRequest.current === id) setRefreshing(false)
      }
    },
    [period, scope]
  )

  const fetchCacheHealth = useCallback(
    async (readNow = false) => {
      const id = ++cacheHealthRequest.current
      await Promise.all([
        api
          .get<SavingsData>(`/costs/savings?period=${period}${readNow ? '&refresh=true' : ''}`)
          .then((res) => {
            if (cacheHealthRequest.current !== id) return
            setSavings({ key: period, data: res })
          })
          .catch((e) => {
            if (cacheHealthRequest.current !== id) return
            reportError('Failed to fetch history compression', e)
          }),
        api
          .get<KernelCacheData>(`/costs/kernel-cache?period=${period}`)
          .then((res) => {
            if (cacheHealthRequest.current !== id) return
            setKernelCache({ key: period, data: res })
          })
          .catch((e) => {
            if (cacheHealthRequest.current !== id) return
            reportError('Failed to fetch cache details', e)
          }),
      ])
    },
    [period]
  )

  const fetchPlans = useCallback(async (readNow = false) => {
    const id = ++plansRequest.current
    setPlansLoading(true)
    try {
      const res = readNow
        ? await api.get<UsageProvidersResponse>('/usage?refresh=true', { timeoutMs: REFRESH_TIMEOUT_MS })
        : await api.get<UsageProvidersResponse>('/usage')
      if (plansRequest.current !== id) return
      setPlans(res)
      setPlansFailed(false)
    } catch (e) {
      if (plansRequest.current !== id) return
      reportError('Failed to fetch plan status', e)
      setPlansFailed(true)
    } finally {
      if (plansRequest.current === id) setPlansLoading(false)
    }
  }, [])

  useEffect(() => {
    removeOldUsageCaches()
  }, [])

  useEffect(() => {
    void fetchCosts()
  }, [fetchCosts])

  useEffect(() => {
    if (activeTab === 'overview') void fetchCacheHealth()
  }, [activeTab, fetchCacheHealth])

  useEffect(() => {
    if (activeTab === 'overview' || activeTab === 'plans') void fetchPlans()
  }, [activeTab, fetchPlans])

  // Read the plans again when indexing has found something they do not include yet.
  const costsRevision = costs?.data.ledger_revision
  const plansRevision = plans?.ledger_revision
  const plansAreBehind =
    costsRevision !== undefined && plansRevision !== undefined && costsRevision > plansRevision
  useEffect(() => {
    if ((activeTab === 'overview' || activeTab === 'plans') && plansAreBehind) void fetchPlans()
  }, [activeTab, fetchPlans, plansAreBehind, costsRevision])

  // While new sessions are being read, check back until the totals are final.
  const indexing = costs?.key === viewKey && costs.data.indexing_status?.state === 'indexing'
  useEffect(() => {
    if (!indexing) return
    const timer = setTimeout(() => void fetchCosts({ quiet: true }), INDEXING_POLL_MS)
    return () => clearTimeout(timer)
  }, [indexing, costs, fetchCosts])

  const refreshAll = useCallback(() => {
    // The costs call reads new sessions first; the others then see the same totals.
    void (async () => {
      await fetchCosts({ readNow: true })
      if (activeTab === 'overview') await fetchCacheHealth(true)
      if (activeTab === 'overview' || activeTab === 'plans') await fetchPlans()
    })()
  }, [activeTab, fetchCacheHealth, fetchCosts, fetchPlans])

  function changeTab(id: string) {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.set('tab', id)
        return next
      },
      { replace: true }
    )
  }

  function changePeriod(next: TimePeriod) {
    demoStorageGuard.writeLocalStorage(PERIOD_KEY, next)
    setPeriod(next)
  }

  function changeScope(next: UsageScope) {
    demoStorageGuard.writeLocalStorage(SCOPE_KEY, next)
    setScope(next)
  }

  async function toggleSource(source: keyof LocalSourcesSettings, enabled: boolean) {
    const current = sourcesDraft ?? data?.local_sources
    if (current) setSourcesDraft({ ...current, [source]: enabled })
    try {
      const saved = await api.post<LocalSourcesSettings>('/costs/local-sources', { [source]: enabled })
      setSourcesDraft(saved)
      clearUsageCache()
      await fetchCosts()
    } catch (e) {
      setSourcesDraft(current ?? null)
      reportError('Failed to save usage sources', e)
    }
  }

  async function clearLedger() {
    setClearingLedger(true)
    try {
      await api.post('/costs/clear-ledger', {})
      clearUsageCache()
      await fetchCosts()
    } catch (e) {
      reportError('Failed to clear imported usage', e)
    } finally {
      setClearingLedger(false)
    }
  }

  const newerRevisionAvailable =
    !indexing &&
    plans?.ledger_revision !== undefined &&
    data?.ledger_revision !== undefined &&
    plans.ledger_revision > data.ledger_revision

  return (
    <PageShell title="Usage">
      <PageHeader
        title="Usage"
        secondaryActions={
          <Button
            variant="secondary"
            size="sm"
            icon="refresh"
            loading={refreshing}
            onClick={refreshAll}
            data-testid="usage-refresh"
          >
            {refreshing ? 'Updating...' : 'Refresh'}
          </Button>
        }
      />
      <PageExplainer
        description="Tokens, requests, and plan limits across your AI tools, read from this computer"
        className="mb-6"
      />
      <FilterTabs
        variant="underline"
        semantics="tabs"
        ariaLabel="Usage sections"
        className="mb-6 sm:mb-8"
        activeId={activeTab}
        onChange={changeTab}
        items={TABS}
      />

      <div role="tabpanel" aria-label={TABS.find((t) => t.id === activeTab)?.label}>
        {activeTab === 'overview' && (
          <UsageOverview
            data={data}
            loading={!data && !fetchFailed}
            fetchFailed={fetchFailed}
            period={period}
            onPeriodChange={changePeriod}
            scope={scope}
            onScopeChange={changeScope}
            onRetry={() => void fetchCosts()}
            onRefresh={refreshAll}
            savings={savings?.key === period ? savings.data : null}
            kernelCache={kernelCache?.key === period ? kernelCache.data : null}
            newerRevisionAvailable={newerRevisionAvailable}
            plans={plans}
            plansLoading={plansLoading || (!plans && !plansFailed)}
            plansFailed={plansFailed}
            onRetryPlans={() => void fetchPlans()}
            onOpenPlansTab={() => changeTab('plans')}
          />
        )}
        {activeTab === 'plans' && (
          <PlansAndQuotas
            data={plans}
            loading={plansLoading || (!plans && !plansFailed)}
            error={plansFailed}
            onRetry={() => void fetchPlans()}
          />
        )}
        {activeTab === 'history' && (
          <UsageHistory
            data={data}
            loading={!data && !fetchFailed}
            error={fetchFailed}
            onRetry={() => void fetchCosts()}
            period={period}
            onPeriodChange={changePeriod}
            scope={scope}
            onScopeChange={changeScope}
            localSources={sourcesDraft ?? data?.local_sources}
            onToggleLocalSource={(source, enabled) => void toggleSource(source, enabled)}
            onClearLedger={clearLedger}
            clearingLedger={clearingLedger}
          />
        )}
      </div>
    </PageShell>
  )
}
