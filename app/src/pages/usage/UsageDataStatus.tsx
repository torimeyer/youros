import Icon from '../../components/Icon'
import type { IndexingStatus } from './types'

export interface UsageDataStatusProps {
  indexingStatus?: IndexingStatus
  ledgerRevision?: number
  newerRevisionAvailable?: boolean
  onRefresh?: () => void
}

/**
 * Compact status indicator showing local usage ledger indexing state and
 * an optional refresh button when background indexing advances the revision.
 * Uses text-xs (>= 12px) throughout for full readability compliance.
 */
export default function UsageDataStatus({
  indexingStatus,
  ledgerRevision,
  newerRevisionAvailable = false,
  onRefresh,
}: UsageDataStatusProps) {
  const isIndexing = indexingStatus?.state === 'indexing'
  const pct = Math.max(0, Math.min(100, Math.round(indexingStatus?.progress_pct ?? 0)))

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="usage-data-status"
      data-ledger-revision={ledgerRevision}
      className="inline-flex flex-wrap items-center gap-2"
    >
      <span
        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${
          isIndexing
            ? 'bg-blue-500/10 text-blue-700 dark:text-blue-300 border-blue-500/30'
            : 'bg-slate-100 dark:bg-slate-800/80 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700'
        }`}
      >
        <Icon
          name={isIndexing ? 'sync' : 'check_circle'}
          size={14}
          className={isIndexing ? 'animate-spin text-blue-600 dark:text-blue-400' : 'text-emerald-600 dark:text-emerald-400'}
        />
        <span>
          {isIndexing ? `Indexing historical sessions (${pct}%)` : 'Local usage indexed'}
        </span>
      </span>

      {newerRevisionAvailable && (
        <button
          type="button"
          onClick={onRefresh}
          data-testid="usage-newer-revision-refresh"
          className="inline-flex items-center gap-1.5 min-h-[44px] px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-700 text-white transition-colors focus:outline-none focus:ring-2 focus:ring-blue-500"
        >
          <Icon name="refresh" size={14} />
          <span>Newer usage indexed</span>
        </button>
      )}
    </div>
  )
}
