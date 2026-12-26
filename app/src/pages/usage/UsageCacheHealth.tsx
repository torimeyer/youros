import ExplainPopover from './ExplainPopover'
import { formatTokenCount } from './usageFormatters'
import type { CostData, KernelCacheData, SavingsData, UsageScope } from './types'

export interface UsageCacheHealthProps {
  data: CostData
  period: string
  scope?: UsageScope
  savings?: SavingsData | null
  kernelCache?: KernelCacheData | null
  className?: string
}

/**
 * Bottom "Cache and compression" section on Usage Overview.
 *
 * Keeps provider-native prompt caching strictly separate from yourOS
 * stored-history compression, uses plain English with zero prompt-internals
 * jargon, and wraps all ExplainPopover triggers inside <div> containers.
 */
export default function UsageCacheHealth({
  data,
  period,
  scope = 'all',
  savings,
  kernelCache,
  className = '',
}: UsageCacheHealthProps) {
  const cacheReadTokens = data.total_cache_read_tokens ?? 0
  const cacheWriteTokens = data.total_cache_creation_tokens ?? 0
  const totalInputWithCache =
    data.total_input_tokens_with_cache ??
    (data.total_input_tokens ?? 0) + cacheWriteTokens + cacheReadTokens
  const newContextTokens = Math.max(0, totalInputWithCache - cacheReadTokens - cacheWriteTokens)

  const contextReusePct =
    data.context_reuse_pct ??
    (totalInputWithCache > 0 ? (cacheReadTokens / totalInputWithCache) * 100 : 0)

  const compressionPct = savings?.compression_pct ?? 0
  const hasCompression = Boolean(savings?.available && compressionPct > 0)

  const hasProfiledWriteCauses =
    (kernelCache?.api_calls ?? 0) > 0 && kernelCache?.prefill_split != null
  const split = kernelCache?.prefill_split

  return (
    <section
      data-testid="cache-compression-card"
      className={[
        'bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-5 sm:p-6 rounded-xl transition-colors',
        className,
      ]
        .filter(Boolean)
        .join(' ')}
    >
      <div className="mb-4">
        <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
          Cache and compression
        </h2>
        <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
          Provider prompt cache reuse and yourOS conversation history compression are measured separately.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* Provider prompt cache */}
        <div
          data-testid="provider-prompt-cache-section"
          className="bg-slate-100/70 dark:bg-slate-800/50 border border-slate-200 dark:border-slate-700/60 rounded-lg p-4"
        >
          <div className="text-xs font-semibold uppercase tracking-wide text-slate-600 dark:text-slate-400 mb-2">
            Provider prompt cache
          </div>
          <div className="flex items-center text-sm text-slate-700 dark:text-slate-300 mb-1">
            <span>Context reuse rate</span>
            <ExplainPopover
              metric="context_reuse_pct"
              period={period}
              scope={scope}
              label="Context reuse rate"
            />
          </div>
          <div
            className={`text-3xl font-bold tabular-nums mb-4 ${
              contextReusePct >= 50
                ? 'text-emerald-700 dark:text-emerald-400'
                : 'text-slate-900 dark:text-white'
            }`}
          >
            {contextReusePct.toFixed(1)}%
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div className="bg-white/70 dark:bg-slate-900/60 rounded-lg p-2.5 border border-slate-200/80 dark:border-slate-800">
              <div className="text-xs text-slate-600 dark:text-slate-400">Reused from cache</div>
              <div className="text-sm font-semibold text-slate-900 dark:text-white tabular-nums mt-0.5">
                {formatTokenCount(cacheReadTokens)}
              </div>
            </div>
            <div className="bg-white/70 dark:bg-slate-900/60 rounded-lg p-2.5 border border-slate-200/80 dark:border-slate-800">
              <div className="text-xs text-slate-600 dark:text-slate-400">Cache writes</div>
              <div className="text-sm font-semibold text-slate-900 dark:text-white tabular-nums mt-0.5">
                {formatTokenCount(cacheWriteTokens)}
              </div>
            </div>
            <div className="bg-white/70 dark:bg-slate-900/60 rounded-lg p-2.5 border border-slate-200/80 dark:border-slate-800">
              <div className="text-xs text-slate-600 dark:text-slate-400">New context</div>
              <div className="text-sm font-semibold text-slate-900 dark:text-white tabular-nums mt-0.5">
                {formatTokenCount(newContextTokens)}
              </div>
            </div>
          </div>

          {hasProfiledWriteCauses && split && (
            <div
              data-testid="cache-write-causes"
              className="mt-4 pt-3 border-t border-slate-200 dark:border-slate-700/70"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                <span className="text-xs font-semibold text-slate-700 dark:text-slate-300">
                  Cache write causes
                </span>
                <span className="text-xs text-slate-600 dark:text-slate-400">
                  From yourOS-profiled calls
                </span>
              </div>
              <div className="space-y-1.5 text-xs">
                <div className="flex items-center justify-between gap-2 text-slate-700 dark:text-slate-300">
                  <span>New chat setup</span>
                  <span className="tabular-nums font-medium">
                    {formatTokenCount(split.cold?.create_tokens ?? 0)} tokens ({split.cold?.calls ?? 0}{' '}
                    {(split.cold?.calls ?? 0) === 1 ? 'call' : 'calls'})
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2 text-slate-700 dark:text-slate-300">
                  <span>Long-chat summarizing</span>
                  <span className="tabular-nums font-medium">
                    {formatTokenCount(split.compaction_re_prefill?.create_tokens ?? 0)} tokens (
                    {split.compaction_re_prefill?.calls ?? 0}{' '}
                    {(split.compaction_re_prefill?.calls ?? 0) === 1 ? 'call' : 'calls'})
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2 text-slate-700 dark:text-slate-300">
                  <span>Mid-chat context reloads</span>
                  <span className="tabular-nums font-medium">
                    {formatTokenCount(split.mid_session_thrash?.create_tokens ?? 0)} tokens (
                    {split.mid_session_thrash?.calls ?? 0}{' '}
                    {(split.mid_session_thrash?.calls ?? 0) === 1 ? 'call' : 'calls'})
                  </span>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* yourOS history compression */}
        <div
          data-testid="history-compression-section"
          className="bg-slate-100/70 dark:bg-slate-800/50 border border-slate-200 dark:border-slate-700/60 rounded-lg p-4 flex flex-col justify-between"
        >
          <div>
            <div className="text-xs font-semibold uppercase tracking-wide text-slate-600 dark:text-slate-400 mb-2">
              yourOS history compression
            </div>
            <div className="flex items-center text-sm text-slate-700 dark:text-slate-300 mb-1">
              <span>Context compression</span>
              <ExplainPopover
                metric="context_compression"
                period={period}
                scope={scope}
                label="Context compression"
              />
            </div>

            {hasCompression ? (
              <div data-testid="stat-compression" className="mt-1">
                <div className="text-3xl font-bold text-purple-700 dark:text-purple-400 tabular-nums">
                  {compressionPct.toFixed(1)}%
                </div>
                <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                  Stored conversation history compacted by yourOS
                </div>
              </div>
            ) : (
              <div className="text-sm text-slate-600 dark:text-slate-400 mt-2">
                No history compression recorded in this window
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  )
}
