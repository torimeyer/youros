import { useMemo, useState, type ReactNode } from 'react'
import Icon from './Icon'
import type { WorkspaceFileKind, WorkspaceFileTab } from './ChatWorkspacePane'

export type MobileFilesFilter = 'all' | 'documents' | 'media'

export interface MobileChatFilesProps {
  files: WorkspaceFileTab[]
  /** Pinned live Task card shown above the file list (optional). */
  taskCard?: ReactNode
  onBack: () => void
  onOpenFile: (tabId: string) => void
}

const MEDIA_KINDS: WorkspaceFileKind[] = ['image', 'video']

export function isMediaKind(kind: WorkspaceFileKind): boolean {
  return MEDIA_KINDS.includes(kind)
}

function iconFor(kind: WorkspaceFileKind): string {
  if (kind === 'image') return 'image'
  if (kind === 'video') return 'movie'
  if (kind === 'pdf') return 'picture_as_pdf'
  return 'description'
}

function folderOf(path: string): string {
  const parts = path.split(/[\\/]/).filter(Boolean)
  return parts.length > 1 ? parts[parts.length - 2] : ''
}

const FILTERS: Array<{ id: MobileFilesFilter; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'documents', label: 'Documents' },
  { id: 'media', label: 'Media' },
]

/**
 * Phone "Files" screen (level 2 of the Chat drill-down): All, Documents, and
 * Media tabs, a pinned live Task card on top, and a filter box at the bottom.
 */
export function MobileChatFiles({ files, taskCard, onBack, onOpenFile }: MobileChatFilesProps) {
  const [filter, setFilter] = useState<MobileFilesFilter>('all')
  const [query, setQuery] = useState('')

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return files.filter((file) => {
      if (filter === 'media' && !isMediaKind(file.kind)) return false
      if (filter === 'documents' && isMediaKind(file.kind)) return false
      if (needle && !file.name.toLowerCase().includes(needle) && !file.path.toLowerCase().includes(needle)) return false
      return true
    })
  }, [files, filter, query])

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Files"
      data-testid="mobile-chat-files"
      className="fixed inset-0 z-50 flex flex-col bg-white dark:bg-[#0B0F18] pt-[env(safe-area-inset-top,0px)]"
    >
      <div className="flex min-h-[56px] shrink-0 items-center gap-1 border-b border-slate-200 px-1.5 dark:border-slate-800">
        <button
          type="button"
          onClick={onBack}
          aria-label="Back to chat"
          data-testid="mobile-chat-files-back"
          className="inline-flex h-11 w-11 items-center justify-center rounded-full text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
        >
          <Icon name="chevron_left" className="text-2xl" />
        </button>
        <h2 className="flex-1 text-center text-base font-semibold text-slate-900 dark:text-white">Files</h2>
        <span className="h-11 w-11" aria-hidden="true" />
      </div>

      <div role="tablist" aria-label="File types" className="flex shrink-0 gap-1 px-3 pt-3">
        {FILTERS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={filter === item.id}
            data-testid={`mobile-chat-files-filter-${item.id}`}
            onClick={() => setFilter(item.id)}
            className={`min-h-[44px] flex-1 rounded-full px-3 text-sm font-medium transition-colors cursor-pointer ${
              filter === item.id
                ? 'bg-slate-900 text-white dark:bg-white dark:text-slate-900'
                : 'bg-slate-100 text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700'
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-3 py-3">
        {taskCard ? <div data-testid="mobile-chat-files-task">{taskCard}</div> : null}
        {shown.length === 0 ? (
          <p data-testid="mobile-chat-files-empty" className="py-8 text-center text-sm text-slate-600 dark:text-slate-400">
            {files.length === 0 ? 'No files in this chat yet.' : 'No files match.'}
          </p>
        ) : (
          <ul className="divide-y divide-slate-200 overflow-hidden rounded-xl border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
            {shown.map((file) => (
              <li key={file.id}>
                <button
                  type="button"
                  data-testid={`mobile-chat-file-${file.id}`}
                  onClick={() => onOpenFile(file.id)}
                  className="flex min-h-[56px] w-full items-center gap-3 px-3 py-2 text-left hover:bg-slate-50 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
                >
                  <Icon name={iconFor(file.kind)} className="text-xl text-slate-500 dark:text-slate-400" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-slate-900 dark:text-white">{file.name}</span>
                    {folderOf(file.path) && (
                      <span className="block truncate text-xs text-slate-500 dark:text-slate-400">{folderOf(file.path)}</span>
                    )}
                  </span>
                  <Icon name="chevron_right" className="text-lg text-slate-400" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="shrink-0 border-t border-slate-200 px-3 pt-2 pb-[calc(0.5rem+env(safe-area-inset-bottom,0px))] dark:border-slate-800">
        <label className="relative flex items-center">
          <Icon name="filter_list" className="pointer-events-none absolute left-3 text-base text-slate-400" />
          <input
            type="text"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Filter files"
            aria-label="Filter files"
            data-testid="mobile-chat-files-search"
            className="min-h-[44px] w-full rounded-full border border-slate-200 bg-slate-50 pl-9 pr-3 text-base text-slate-900 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-white"
          />
        </label>
      </div>
    </div>
  )
}

export default MobileChatFiles
