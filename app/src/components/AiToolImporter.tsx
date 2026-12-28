import { useEffect, useRef, useState, type ChangeEvent } from 'react'
import { api } from '../lib/api'
import Icon from './Icon'

export type ImportSourceId = 'claude' | 'antigravity' | 'codex'

export interface ImportSourceSummary {
  id: ImportSourceId
  name: string
  available: boolean
  path_hint?: string
  item_count: number
  summary?: string
}

export interface ImportPreviewItem {
  id: string
  kind: string
  title: string
  subtitle?: string
  destination: string
  size_bytes?: number
  updated_at?: string
}

interface SourcesResponse {
  sources?: ImportSourceSummary[]
}

interface PreviewResponse {
  source?: ImportSourceId
  available?: boolean
  items?: ImportPreviewItem[]
  skipped_secret_files?: number
}

interface ApplyResponse {
  ok?: boolean
  imported_count?: number
  redacted_secrets_count?: number
  imported?: Array<{ id?: string; title?: string; destination?: string }>
  message?: string
}

interface SourceMeta {
  id: ImportSourceId
  label: string
  buttonLabel: string
  icon: string
}

const SOURCE_ORDER: SourceMeta[] = [
  { id: 'claude', label: 'Claude', buttonLabel: 'Import from Claude', icon: 'auto_awesome' },
  { id: 'antigravity', label: 'Antigravity', buttonLabel: 'Import from Antigravity', icon: 'explore' },
  { id: 'codex', label: 'Codex', buttonLabel: 'Import from Codex', icon: 'terminal' },
]

const SOURCE_LABELS: Record<ImportSourceId, string> = {
  claude: 'Claude',
  antigravity: 'Antigravity',
  codex: 'Codex',
}

function defaultSourcesMap(): Record<ImportSourceId, ImportSourceSummary> {
  return {
    claude: { id: 'claude', name: 'Claude', available: false, item_count: 0 },
    antigravity: { id: 'antigravity', name: 'Antigravity', available: false, item_count: 0 },
    codex: { id: 'codex', name: 'Codex', available: false, item_count: 0 },
  }
}

function formatKindLabel(kind: string): string {
  const normalized = kind.trim().toLowerCase()
  if (normalized === 'plan' || normalized === 'plans') return 'Plan'
  if (normalized === 'memory' || normalized === 'memories') return 'Memory'
  if (normalized === 'instructions' || normalized === 'instruction') return 'Instructions'
  if (normalized === 'skill' || normalized === 'skills') return 'Guardrail / Skill'
  if (normalized === 'rule' || normalized === 'rules') return 'Rule'
  if (normalized === 'spec' || normalized === 'specs') return 'Spec'
  if (!normalized) return 'Note'
  return normalized.charAt(0).toUpperCase() + normalized.slice(1)
}

function formatDestinationLabel(destination: string): string {
  const normalized = destination.trim().toLowerCase()
  if (normalized === 'specs' || normalized === 'spec') return 'Specs'
  if (normalized === 'memory' || normalized === 'memories') return 'Memory'
  if (normalized === 'rules' || normalized === 'rule') return 'Chat rules'
  if (!normalized) return 'Specs'
  return normalized.charAt(0).toUpperCase() + normalized.slice(1)
}

function stripFileExtension(filename: string): string {
  return filename.replace(/\.[^/.]+$/, '').trim()
}

export default function AiToolImporter() {
  const [sources, setSources] = useState<Record<ImportSourceId, ImportSourceSummary>>(defaultSourcesMap)
  const [loadingSources, setLoadingSources] = useState(true)

  const [activeSource, setActiveSource] = useState<ImportSourceId | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [previewItems, setPreviewItems] = useState<ImportPreviewItem[]>([])
  const [skippedSecretFiles, setSkippedSecretFiles] = useState(0)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())

  const [customOpen, setCustomOpen] = useState(false)
  const [customTitle, setCustomTitle] = useState('')
  const [customContent, setCustomContent] = useState('')
  const [customDestination, setCustomDestination] = useState<'specs' | 'memory' | 'rules'>('specs')
  const [customFileError, setCustomFileError] = useState<string | null>(null)

  const [applying, setApplying] = useState(false)
  const [applyError, setApplyError] = useState<string | null>(null)
  const [resultBanner, setResultBanner] = useState<{
    importedCount: number
    redactedSecretsCount: number
  } | null>(null)

  const previewReqRef = useRef(0)

  useEffect(() => {
    let cancelled = false
    api
      .get<SourcesResponse>('/import/sources')
      .then((data) => {
        if (cancelled) return
        const next = defaultSourcesMap()
        if (data && Array.isArray(data.sources)) {
          for (const entry of data.sources) {
            if (entry && (entry.id === 'claude' || entry.id === 'antigravity' || entry.id === 'codex')) {
              next[entry.id] = {
                id: entry.id,
                name: entry.name || SOURCE_LABELS[entry.id],
                available: Boolean(entry.available),
                path_hint: entry.path_hint,
                item_count: typeof entry.item_count === 'number' ? entry.item_count : 0,
                summary: entry.summary,
              }
            }
          }
        }
        setSources(next)
      })
      .catch(() => {
        if (cancelled) return
        setSources(defaultSourcesMap())
      })
      .finally(() => {
        if (!cancelled) setLoadingSources(false)
      })

    return () => {
      cancelled = true
    }
  }, [])

  const resetCustomForm = () => {
    setCustomOpen(false)
    setCustomTitle('')
    setCustomContent('')
    setCustomDestination('specs')
    setCustomFileError(null)
  }

  const closePreview = () => {
    previewReqRef.current += 1
    setActiveSource(null)
    setPreviewLoading(false)
    setPreviewError(null)
    setPreviewItems([])
    setSkippedSecretFiles(0)
    setSelectedIds(new Set())
    setApplyError(null)
    resetCustomForm()
  }

  const handleOpenSource = async (sourceId: ImportSourceId) => {
    const reqId = previewReqRef.current + 1
    previewReqRef.current = reqId

    setActiveSource(sourceId)
    setPreviewLoading(true)
    setPreviewError(null)
    setPreviewItems([])
    setSkippedSecretFiles(0)
    setSelectedIds(new Set())
    setApplyError(null)
    resetCustomForm()

    try {
      const data = await api.get<PreviewResponse>(`/import/preview/${sourceId}`)
      if (previewReqRef.current !== reqId) return
      const items = Array.isArray(data?.items) ? data.items : []
      const skipped = typeof data?.skipped_secret_files === 'number' ? data.skipped_secret_files : 0
      setPreviewItems(items)
      setSkippedSecretFiles(skipped)
      setSelectedIds(new Set(items.map((item) => item.id)))
    } catch {
      if (previewReqRef.current !== reqId) return
      setPreviewError(
        `Could not scan local files for ${SOURCE_LABELS[sourceId]}. You can still paste or upload a file below.`
      )
    } finally {
      if (previewReqRef.current === reqId) {
        setPreviewLoading(false)
      }
    }
  }

  const toggleItem = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) {
        next.delete(id)
      } else {
        next.add(id)
      }
      return next
    })
  }

  const selectAll = () => {
    setSelectedIds(new Set(previewItems.map((item) => item.id)))
  }

  const clearAll = () => {
    setSelectedIds(new Set())
  }

  const handleCustomFileChange = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    setCustomFileError(null)
    try {
      const text =
        typeof file.text === 'function'
          ? await file.text()
          : await new Promise<string>((resolve, reject) => {
              const reader = new FileReader()
              reader.onload = () => resolve(String(reader.result ?? ''))
              reader.onerror = () => reject(new Error('Could not read file'))
              reader.readAsText(file)
            })
      setCustomContent(text)
      if (!customTitle.trim()) {
        setCustomTitle(stripFileExtension(file.name))
      }
    } catch {
      setCustomFileError('Could not read that file. Try a plain .md or .txt file.')
    }
  }

  const hasCustomUpload = customOpen && customContent.trim().length > 0
  const totalSelected = selectedIds.size + (hasCustomUpload ? 1 : 0)

  const handleApplyImport = async () => {
    if (!activeSource || totalSelected === 0) return
    setApplying(true)
    setApplyError(null)

    const orderedItemIds = previewItems
      .filter((item) => selectedIds.has(item.id))
      .map((item) => item.id)

    const payload: {
      source: ImportSourceId
      item_ids: string[]
      custom_upload?: {
        title: string
        content: string
        destination: 'specs' | 'memory' | 'rules'
      }
    } = {
      source: activeSource,
      item_ids: orderedItemIds,
    }

    if (hasCustomUpload) {
      payload.custom_upload = {
        title: customTitle.trim() || `Imported from ${SOURCE_LABELS[activeSource]}`,
        content: customContent,
        destination: customDestination,
      }
    }

    try {
      const res = await api.post<ApplyResponse>('/import/apply', payload)
      if (res && res.ok === false) {
        setApplyError(res.message || 'Could not complete the import. Please try again.')
        return
      }
      const importedCount =
        typeof res?.imported_count === 'number' ? res.imported_count : totalSelected
      const redactedSecretsCount =
        typeof res?.redacted_secrets_count === 'number' ? res.redacted_secrets_count : 0

      setResultBanner({ importedCount, redactedSecretsCount })
      closePreview()
    } catch {
      setApplyError('Could not complete the import. Check that yourOS is running and try again.')
    } finally {
      setApplying(false)
    }
  }

  return (
    <div className="space-y-4" data-testid="ai-tool-importer">
      <div>
        <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
          Import from your AI tools
        </h2>
        <p className="text-sm text-slate-600 dark:text-slate-400 mt-1">
          Bring in existing plans, project instructions, and memories from Claude, Antigravity, or Codex. Everything stays local and secret files are skipped automatically.
        </p>
      </div>

      {resultBanner && (
        <div
          data-testid="import-result-banner"
          role="status"
          className="rounded-lg border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-3.5 py-2.5 text-sm text-emerald-800 dark:text-emerald-200 flex items-start justify-between gap-3"
        >
          <div className="flex items-start gap-2 min-w-0">
            <Icon name="check_circle" size={18} className="text-emerald-600 dark:text-emerald-400 shrink-0 mt-0.5" />
            <p className="min-w-0">
              Imported {resultBanner.importedCount}{' '}
              {resultBanner.importedCount === 1 ? 'item' : 'items'} into yourOS.
              {resultBanner.redactedSecretsCount > 0 && (
                <span>
                  {' '}
                  {resultBanner.redactedSecretsCount}{' '}
                  {resultBanner.redactedSecretsCount === 1 ? 'secret was' : 'secrets were'} redacted automatically.
                </span>
              )}
            </p>
          </div>
          <button
            type="button"
            onClick={() => setResultBanner(null)}
            aria-label="Dismiss import confirmation"
            className="text-emerald-700 dark:text-emerald-300 hover:opacity-75 transition-opacity shrink-0"
          >
            <Icon name="close" size={16} />
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        {SOURCE_ORDER.map((meta) => {
          const info = sources[meta.id]
          const isSelected = activeSource === meta.id
          const hasItems = info.available && info.item_count > 0

          let statusText = 'Not found on this computer'
          if (loadingSources) {
            statusText = 'Checking...'
          } else if (info.available) {
            statusText = `${info.item_count} ${info.item_count === 1 ? 'item' : 'items'} found`
          }

          return (
            <button
              key={meta.id}
              type="button"
              data-testid={`import-source-${meta.id}`}
              onClick={() => void handleOpenSource(meta.id)}
              className={`flex items-start gap-3 p-3.5 rounded-lg border text-left transition-colors ${
                isSelected
                  ? 'accent-border accent-highlight'
                  : 'border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 hover:border-slate-300 dark:hover:border-slate-600'
              }`}
            >
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-white dark:bg-slate-900/70 border border-slate-200 dark:border-slate-700">
                <Icon
                  name={meta.icon}
                  size={18}
                  className={hasItems ? 'text-blue-600 dark:text-blue-400' : 'text-slate-500 dark:text-slate-400'}
                />
              </span>
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold text-slate-900 dark:text-white">
                  {meta.buttonLabel}
                </p>
                <div className="flex items-center gap-1.5 mt-0.5">
                  <span
                    className={`w-2 h-2 rounded-full shrink-0 ${
                      loadingSources
                        ? 'bg-slate-400 animate-pulse'
                        : hasItems
                        ? 'bg-emerald-500'
                        : 'bg-slate-400 dark:bg-slate-500'
                    }`}
                  />
                  <span className="text-xs text-slate-600 dark:text-slate-400 truncate">
                    {statusText}
                  </span>
                </div>
              </div>
            </button>
          )
        })}
      </div>

      {activeSource && (
        <div
          data-testid="import-preview-panel"
          className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50/80 dark:bg-slate-800/40 p-4 space-y-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                Review items from {SOURCE_LABELS[activeSource]}
              </h3>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Choose what you want to copy into yourOS. Original files are never modified.
              </p>
            </div>
            {previewItems.length > 0 && !previewLoading && (
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={selectAll}
                  className="text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline"
                >
                  Select all
                </button>
                <span className="text-slate-300 dark:text-slate-600 text-xs">/</span>
                <button
                  type="button"
                  onClick={clearAll}
                  className="text-xs font-medium text-slate-600 dark:text-slate-400 hover:underline"
                >
                  Clear
                </button>
              </div>
            )}
          </div>

          {previewLoading ? (
            <p className="text-sm text-slate-500 dark:text-slate-400 py-2">
              Scanning local folders...
            </p>
          ) : (
            <>
              {previewError && (
                <div
                  role="alert"
                  className="rounded-lg border border-amber-200 dark:border-amber-800/60 bg-amber-50 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-800 dark:text-amber-200"
                >
                  {previewError}
                </div>
              )}

              {skippedSecretFiles > 0 && (
                <div className="flex items-center gap-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900/50 px-3 py-2 text-xs text-slate-600 dark:text-slate-300">
                  <Icon name="verified_user" size={15} className="text-emerald-600 dark:text-emerald-400 shrink-0" />
                  <span>
                    Skipped {skippedSecretFiles}{' '}
                    {skippedSecretFiles === 1 ? 'credential file' : 'credential files'} automatically
                  </span>
                </div>
              )}

              {previewItems.length > 0 ? (
                <ul className="max-h-72 overflow-y-auto divide-y divide-slate-200 dark:divide-slate-700/70 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900/60">
                  {previewItems.map((item) => {
                    const checked = selectedIds.has(item.id)
                    const destLabel = formatDestinationLabel(item.destination)
                    const isMemoryDest = destLabel === 'Memory'
                    const isRulesDest = destLabel === 'Chat rules'
                    const destBadgeClass = isRulesDest
                      ? 'bg-amber-50 dark:bg-amber-900/40 text-amber-800 dark:text-amber-300 border border-amber-200 dark:border-amber-800/60'
                      : isMemoryDest
                      ? 'bg-purple-50 dark:bg-purple-900/40 text-purple-700 dark:text-purple-300 border border-purple-200 dark:border-purple-800/60'
                      : 'bg-blue-50 dark:bg-blue-900/40 text-blue-700 dark:text-blue-300 border border-blue-200 dark:border-blue-800/60'
                    return (
                      <li key={item.id}>
                        <label className="flex items-start gap-3 px-3 py-2.5 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleItem(item.id)}
                            className="mt-0.5 h-4 w-4 accent-blue-600 shrink-0"
                          />
                          <div className="min-w-0 flex-1">
                            <p className="text-sm font-medium text-slate-900 dark:text-white truncate">
                              {item.title}
                            </p>
                            {item.subtitle && (
                              <p className="text-xs text-slate-500 dark:text-slate-400 truncate mt-0.5">
                                {item.subtitle}
                              </p>
                            )}
                          </div>
                          <div className="flex items-center gap-1.5 shrink-0">
                            <span className="rounded-full px-2 py-0.5 text-[11px] font-medium bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border border-slate-200 dark:border-slate-700">
                              {formatKindLabel(item.kind)}
                            </span>
                            <span
                              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${destBadgeClass}`}
                            >
                              {destLabel}
                            </span>
                          </div>
                        </label>
                      </li>
                    )
                  })}
                </ul>
              ) : (
                !previewError && (
                  <p className="text-sm text-slate-600 dark:text-slate-400">
                    No local files were found for {SOURCE_LABELS[activeSource]} on this computer. You can paste or upload an export below.
                  </p>
                )
              )}
            </>
          )}

          {/* Optional collapsible custom paste/upload form for web exports */}
          <div className="pt-2 border-t border-slate-200 dark:border-slate-700/80">
            <button
              type="button"
              aria-expanded={customOpen}
              onClick={() => setCustomOpen((prev) => !prev)}
              className="w-full flex items-center justify-between gap-2 text-left text-xs font-medium text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white py-1 transition-colors"
            >
              <span className="flex items-center gap-1.5">
                <Icon name="upload_file" size={16} className="text-slate-500 dark:text-slate-400" />
                Paste or upload a file from another AI assistant
              </span>
              <Icon
                name={customOpen ? 'expand_less' : 'expand_more'}
                size={18}
                className="text-slate-500 dark:text-slate-400 shrink-0"
              />
            </button>

            {customOpen && (
              <div className="mt-3 space-y-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900/60 p-3">
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                  <label className="sm:col-span-2 flex flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-300">
                    <span>Title</span>
                    <input
                      type="text"
                      value={customTitle}
                      onChange={(e) => setCustomTitle(e.target.value)}
                      placeholder="e.g. Project instructions or export note"
                      data-testid="import-custom-title"
                      className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-3 py-1.5 text-sm font-normal text-slate-900 dark:text-white placeholder-slate-400 focus:outline-none focus:border-blue-500"
                    />
                  </label>

                  <label className="flex flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-300">
                    <span>Save to</span>
                    <select
                      value={customDestination}
                      onChange={(e) => {
                        const val = e.target.value
                        setCustomDestination(val === 'memory' ? 'memory' : val === 'rules' ? 'rules' : 'specs')
                      }}
                      data-testid="import-custom-destination"
                      className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-3 py-1.5 text-sm font-normal text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
                    >
                      <option value="specs">Specs</option>
                      <option value="memory">Memory</option>
                      <option value="rules">Chat rules &amp; guardrails</option>
                    </select>
                  </label>
                </div>

                <div className="flex flex-col gap-1">
                  <label className="text-xs font-medium text-slate-700 dark:text-slate-300">
                    Upload a .md or .txt file (optional)
                  </label>
                  <input
                    type="file"
                    accept=".md,.txt,text/markdown,text/plain"
                    onChange={(e) => void handleCustomFileChange(e)}
                    data-testid="import-custom-file"
                    className="block w-full text-xs text-slate-600 dark:text-slate-400 file:mr-3 file:rounded-md file:border file:border-slate-200 dark:file:border-slate-700 file:bg-slate-100 dark:file:bg-slate-800 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-slate-700 dark:file:text-slate-200 hover:file:bg-slate-200 dark:hover:file:bg-slate-700"
                  />
                  {customFileError && (
                    <p role="alert" className="text-xs text-red-600 dark:text-red-400">
                      {customFileError}
                    </p>
                  )}
                </div>

                <label className="flex flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-300">
                  <span>Content</span>
                  <textarea
                    rows={4}
                    value={customContent}
                    onChange={(e) => setCustomContent(e.target.value)}
                    placeholder="Paste your plan, instructions, or saved notes here..."
                    data-testid="import-custom-content"
                    className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-3 py-2 text-sm font-normal text-slate-900 dark:text-white placeholder-slate-400 focus:outline-none focus:border-blue-500"
                  />
                </label>
              </div>
            )}
          </div>

          {applyError && (
            <div
              role="alert"
              className="rounded-lg border border-red-200 dark:border-red-800/60 bg-red-50 dark:bg-red-950/30 px-3 py-2 text-xs text-red-700 dark:text-red-300"
            >
              {applyError}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={closePreview}
              disabled={applying}
              data-testid="import-cancel-btn"
              className="px-3 py-1.5 rounded-lg text-sm font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-200/70 dark:hover:bg-slate-700 transition-colors disabled:opacity-50"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => void handleApplyImport()}
              disabled={applying || totalSelected === 0}
              data-testid="import-apply-btn"
              className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
            >
              {applying ? 'Importing...' : `Import selected (${totalSelected})`}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
