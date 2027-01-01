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
      {(isIndexing || !newerRevisionAvailable) && (
        <span
          className={`inline-flex items-center gap-1.5 text-xs font-medium ${
            isIndexing
              ? 'text-blue-700 dark:text-blue-300'
              : 'text-slate-500 dark:text-slate-400'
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
      )}

      {newerRevisionAvailable && (
        <button
          type="button"
          onClick={onRefresh}
          data-testid="usage-newer-revision-refresh"
          className="inline-flex items-center gap-1.5 min-h-[44px] px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-blue-700 dark:text-blue-300 border border-blue-500/40 transition-colors focus:outline-none focus:ring-2 focus:ring-blue-500 cursor-pointer"
        >
          <Icon name="refresh" size={14} />
          <span>Newer usage indexed</span>
        </button>
      )}
    </div>
  )
}
