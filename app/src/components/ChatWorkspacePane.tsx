import { privacyEpoch, subscribePrivacyEpoch } from '../lib/privacyEpoch'
import { useEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react'
import Icon from './Icon'
import { api } from '../lib/api'
import { copyTextToClipboard } from '../lib/clipboard'
import { countMarkdownChecklist, renderMarkdown } from '../lib/markdown'
import { getServerOrigin } from '../lib/serverOrigin'

export type WorkspaceFileKind = 'markdown' | 'text' | 'image' | 'video' | 'pdf'

export interface WorkspaceFileTab {
  id: string
  path: string
  name: string
  kind: WorkspaceFileKind
}

export interface WorkspaceFilePreview {
  path?: string
  name?: string
  kind?: WorkspaceFileKind
  content?: string
  raw_url?: string
  rawUrl?: string
  mime_type?: string
  mimeType?: string
  size?: number
  truncated?: boolean
}

export interface ChatWorkspacePaneProps {
  open: boolean
  onClose: () => void
  width: number
  minWidth?: number
  maxWidth?: number
  onResizeWidth: (next: number) => void
  onResetWidth: () => void
  stepsNode: ReactNode | null
  hasSteps: boolean
  tabs: WorkspaceFileTab[]
  activeTabId: string
  onSelectTab: (tabId: string) => void
  onCloseTab: (tabId: string) => void
  /**
   * Phone full-screen reader (level 3 of the Chat drill-down). Hides the
   * resize handle and tab strip and shows a back caret with this label.
   */
  mobileReader?: { backLabel: string }
}

type PreviewCacheEntry =
  | { status: 'loading' }
  | { status: 'ready'; data: WorkspaceFilePreview }
  | { status: 'error'; message: string }

interface CachedPreviewRecord {
  data: WorkspaceFilePreview
  fetchedAt: number
}

const MAX_PREVIEW_CACHE = 40
const PREVIEW_FRESH_MS = 4000
const sharedPreviewCache = new Map<string, CachedPreviewRecord>()

function readSharedPreview(path: string): CachedPreviewRecord | undefined {
  const hit = sharedPreviewCache.get(path)
  if (!hit) return undefined
  // Refresh LRU order.
  sharedPreviewCache.delete(path)
  sharedPreviewCache.set(path, hit)
  return hit
}

export function seedPreviewCache(path: string, data: WorkspaceFilePreview): void {
  if (!path) return
  sharedPreviewCache.delete(path)
  sharedPreviewCache.set(path, { data, fetchedAt: Date.now() })
  while (sharedPreviewCache.size > MAX_PREVIEW_CACHE) {
    const oldest = sharedPreviewCache.keys().next().value
    if (oldest === undefined) break
    sharedPreviewCache.delete(oldest)
  }
}

export function clearPreviewCache(): void {
  sharedPreviewCache.clear()
}
subscribePrivacyEpoch(clearPreviewCache)

const EXTENSION_KIND_MAP: Record<string, WorkspaceFileKind> = {
  '.md': 'markdown',
  '.markdown': 'markdown',
  '.txt': 'text',
  '.png': 'image',
  '.jpg': 'image',
  '.jpeg': 'image',
  '.webp': 'image',
  '.gif': 'image',
  '.mp4': 'video',
  '.mov': 'video',
  '.webm': 'video',
  '.pdf': 'pdf',
}

const KEYBOARD_RESIZE_STEP = 16

export function parsePreviewableFilePath(
  href: string
): { path: string; name: string; kind: WorkspaceFileKind } | null {
  const trimmed = typeof href === 'string' ? href.trim() : ''
  if (!trimmed || trimmed.startsWith('#')) return null

  const withoutHash = trimmed.split('#')[0].trim()
  if (!withoutHash) return null

  let resolvedPath = withoutHash

  if (/^file:\/\//i.test(withoutHash)) {
    let stripped = withoutHash.replace(/^file:\/\//i, '')
    if (/^localhost\//i.test(stripped)) {
      stripped = stripped.slice('localhost'.length)
    }
    try {
      resolvedPath = decodeURIComponent(stripped)
    } catch {
      resolvedPath = stripped
    }
  } else if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(withoutHash)) {
    return null
  }

  if (!resolvedPath) return null

  const segments = resolvedPath.split(/[\\/]/)
  const name = segments[segments.length - 1] || ''
  const dotIndex = name.lastIndexOf('.')
  if (dotIndex <= 0) return null

  const ext = name.slice(dotIndex).toLowerCase()
  const kind = EXTENSION_KIND_MAP[ext]
  if (!kind) return null

  return {
    path: resolvedPath,
    name,
    kind,
  }
}

function iconNameForKind(kind: WorkspaceFileKind): string {
  switch (kind) {
    case 'image':
      return 'image'
    case 'video':
      return 'movie'
    case 'pdf':
      return 'picture_as_pdf'
    case 'markdown':
    case 'text':
    default:
      return 'description'
  }
}

function resolvePreviewRawUrl(tabPath: string, preview?: WorkspaceFilePreview): string {
  const candidate =
    preview?.raw_url || preview?.rawUrl || `/api/chat/preview/raw?path=${encodeURIComponent(tabPath)}`
  if (/^https?:\/\//i.test(candidate)) return candidate
  const origin = getServerOrigin()
  if (origin && candidate.startsWith('/')) {
    return `${origin.replace(/\/+$/, '')}${candidate}`
  }
  return candidate
}

function clampWidth(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value))
}

function getParentFolderName(filePath: string): string | null {
  const segments = filePath.split(/[\\/]/).filter(Boolean)
  if (segments.length < 2) return null
  return segments[segments.length - 2] ?? null
}

function formatPathBreadcrumbs(filePath: string): {
  prefix: string | null
  parents: string[]
  fileName: string
} {
  const segments = filePath.split(/[\\/]/).filter(Boolean)
  if (segments.length === 0) {
    return { prefix: null, parents: [], fileName: filePath }
  }
  if (segments.length === 1) {
    return { prefix: null, parents: [], fileName: segments[0] }
  }
  if (segments.length <= 3) {
    return {
      prefix: null,
      parents: segments.slice(0, -1),
      fileName: segments[segments.length - 1],
    }
  }
  return {
    prefix: '...',
    parents: [segments[segments.length - 2]],
    fileName: segments[segments.length - 1],
  }
}

export function ChatWorkspacePane({
  open,
  onClose,
  width,
  minWidth = 320,
  maxWidth = 640,
  onResizeWidth,
  onResetWidth,
  stepsNode,
  hasSteps,
  tabs,
  activeTabId,
  onSelectTab,
  onCloseTab,
  mobileReader,
}: ChatWorkspacePaneProps) {
  const [previews, setPreviews] = useState<Record<string, PreviewCacheEntry>>(() => {
    const initial: Record<string, PreviewCacheEntry> = {}
    for (const tab of tabs) {
      const cached = readSharedPreview(tab.path)
      if (cached) initial[tab.path] = { status: 'ready', data: cached.data }
    }
    return initial
  })
  const previewsRef = useRef<Record<string, PreviewCacheEntry>>(previews)
  previewsRef.current = previews

  const [retryNonce, setRetryNonce] = useState(0)
  const [copiedPath, setCopiedPath] = useState<string | null>(null)
  const [tabMenuOpen, setTabMenuOpen] = useState(false)
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)
  const dragCleanupRef = useRef<(() => void) | null>(null)
  const tabMenuRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current)
      if (dragCleanupRef.current) {
        dragCleanupRef.current()
        dragCleanupRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (!tabMenuOpen) return
    const handlePointerDown = (event: MouseEvent) => {
      if (tabMenuRef.current && !tabMenuRef.current.contains(event.target as Node)) {
        setTabMenuOpen(false)
      }
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setTabMenuOpen(false)
      }
    }
    window.addEventListener('mousedown', handlePointerDown)
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('mousedown', handlePointerDown)
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [tabMenuOpen])

  useEffect(() => {
    if (!open || tabs.length === 0) {
      setTabMenuOpen(false)
    }
  }, [open, tabs.length])

  const activeFileTab =
    activeTabId !== 'steps' ? tabs.find((tab) => tab.id === activeTabId) ?? null : null
  const activeFilePath = activeFileTab?.path ?? null

  useEffect(() => {
    if (!open || !activeFilePath) return
    const epoch = privacyEpoch()
    const existing = previewsRef.current[activeFilePath]
    const shared = readSharedPreview(activeFilePath)

    if (shared) {
      if (!existing || existing.status !== 'ready' || existing.data !== shared.data) {
        setPreviews((prev) => ({
          ...prev,
          [activeFilePath]: { status: 'ready', data: shared.data },
        }))
      }
      if (Date.now() - shared.fetchedAt < PREVIEW_FRESH_MS) {
        return
      }
    } else if (existing && (existing.status === 'ready' || existing.status === 'loading')) {
      return
    } else {
      setPreviews((prev) => ({
        ...prev,
        [activeFilePath]: { status: 'loading' },
      }))
    }

    void Promise.resolve(
      api.get<WorkspaceFilePreview>(`/chat/preview?path=${encodeURIComponent(activeFilePath)}`)
    ).then(
      (data) => {
        if (!mountedRef.current || epoch !== privacyEpoch()) return
        const resolvedData = data ?? {}
        seedPreviewCache(activeFilePath, resolvedData)
        setPreviews((prev) => ({
          ...prev,
          [activeFilePath]: { status: 'ready', data: resolvedData },
        }))
      },
      () => {
        if (!mountedRef.current || epoch !== privacyEpoch()) return
        // If we already have cached content on screen, keep it instead of flashing an error.
        if (shared) return
        setPreviews((prev) => ({
          ...prev,
          [activeFilePath]: { status: 'error', message: 'Could not open this file.' },
        }))
      }
    )
  }, [open, activeFilePath, retryNonce])

  const handleResizeMouseDown = (event: ReactMouseEvent<HTMLDivElement>) => {
    event.preventDefault()
    if (dragCleanupRef.current) {
      dragCleanupRef.current()
      dragCleanupRef.current = null
    }

    const startX = event.clientX
    const startWidth = width

    const onMouseMove = (moveEvent: MouseEvent) => {
      const delta = startX - moveEvent.clientX
      onResizeWidth(clampWidth(startWidth + delta, minWidth, maxWidth))
    }

    const cleanup = () => {
      window.removeEventListener('mousemove', onMouseMove)
      window.removeEventListener('mouseup', onMouseUp)
      dragCleanupRef.current = null
    }

    const onMouseUp = () => {
      cleanup()
    }

    dragCleanupRef.current = cleanup
    window.addEventListener('mousemove', onMouseMove)
    window.addEventListener('mouseup', onMouseUp)
  }

  const handleCopyPath = async (filePath: string) => {
    const copied = await copyTextToClipboard(filePath)
    if (!copied || !mountedRef.current) return
    setCopiedPath(filePath)
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current)
    copyTimerRef.current = setTimeout(() => {
      if (mountedRef.current) setCopiedPath(null)
    }, 1500)
  }

  const handleRetryPreview = (filePath: string) => {
    sharedPreviewCache.delete(filePath)
    setPreviews((prev) => {
      const next = { ...prev }
      delete next[filePath]
      return next
    })
    setRetryNonce((n) => n + 1)
  }

  if (!open) return null

  const sharedActive = activeFilePath ? readSharedPreview(activeFilePath) : undefined
  const activeEntry = activeFilePath
    ? previews[activeFilePath] ?? (sharedActive ? { status: 'ready' as const, data: sharedActive.data } : undefined)
    : undefined
  const activeKind: WorkspaceFileKind | null =
    activeFileTab ? activeEntry?.status === 'ready' && activeEntry.data.kind ? activeEntry.data.kind : activeFileTab.kind : null

  const tabNameCounts = new Map<string, number>()
  for (const tab of tabs) {
    tabNameCounts.set(tab.name, (tabNameCounts.get(tab.name) ?? 0) + 1)
  }

  const isStepsActive = activeTabId === 'steps' || !activeFileTab
  const markdownFullPath =
    activeFileTab && activeEntry?.status === 'ready'
      ? activeEntry.data.path || activeFileTab.path
      : activeFileTab?.path ?? ''
  const markdownBreadcrumbs = markdownFullPath ? formatPathBreadcrumbs(markdownFullPath) : null
  const checklistCounts =
    activeEntry?.status === 'ready' && activeKind === 'markdown'
      ? countMarkdownChecklist(activeEntry.data.content ?? '')
      : null

  return (
    <div
      className={mobileReader ? 'flex min-h-0 min-w-0 flex-1' : 'flex min-h-0 shrink-0'}
      data-testid="chat-workspace-pane-shell"
    >
      {!mobileReader && (
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize Steps & Files pane"
        aria-valuemin={minWidth}
        aria-valuemax={maxWidth}
        aria-valuenow={width}
        tabIndex={0}
        data-testid="chat-workspace-resize-handle"
        onMouseDown={handleResizeMouseDown}
        onDoubleClick={onResetWidth}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            e.preventDefault()
            const delta = e.key === 'ArrowLeft' ? KEYBOARD_RESIZE_STEP : -KEYBOARD_RESIZE_STEP
            onResizeWidth(clampWidth(width + delta, minWidth, maxWidth))
          }
        }}
        title="Drag to resize Steps & Files pane (double-click to reset)"
        className="w-1.5 shrink-0 cursor-col-resize bg-transparent hover:bg-blue-500/30 focus-visible:bg-blue-500/40 focus-visible:outline-none transition-colors"
      />
      )}
      <aside
        data-testid="chat-workspace-pane"
        aria-label="Steps & Files"
        style={mobileReader ? undefined : { width: `${width}px` }}
        className={`flex min-h-0 min-w-0 flex-col overflow-hidden bg-slate-100/75 text-slate-800 dark:bg-[#131A27] dark:text-slate-100 ${
          mobileReader ? 'w-full flex-1' : 'border-l border-slate-200 dark:border-slate-800'
        }`}
      >
        {mobileReader ? (
          <div className="flex min-h-[56px] shrink-0 items-center gap-1 border-b border-slate-200 bg-white px-1.5 pt-[env(safe-area-inset-top,0px)] dark:border-slate-800 dark:bg-[#0B0F18]">
            <button
              type="button"
              aria-label={mobileReader.backLabel}
              title={mobileReader.backLabel}
              data-testid="chat-workspace-close"
              onClick={onClose}
              className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
            >
              <Icon name="chevron_left" className="text-2xl" />
            </button>
            <h2
              data-testid="chat-workspace-reader-title"
              className="min-w-0 flex-1 truncate text-center text-base font-semibold text-slate-900 dark:text-white"
            >
              {activeFileTab ? activeFileTab.name : 'Task'}
            </h2>
            <span className="h-11 w-11 shrink-0" aria-hidden="true" />
          </div>
        ) : (
        <div className="relative flex shrink-0 items-end gap-1 border-b border-slate-200 bg-white/80 px-2 pt-1.5 dark:border-slate-800 dark:bg-slate-950/60">
          <div
            role="tablist"
            aria-label="Steps & Files tabs"
            className="flex min-w-0 flex-1 items-end gap-1 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          >
            <button
              type="button"
              role="tab"
              aria-selected={isStepsActive}
              data-testid="workspace-tab-steps"
              onClick={() => onSelectTab('steps')}
              className={`inline-flex shrink-0 items-center gap-1.5 rounded-t-md border-b-2 px-2.5 py-1.5 text-xs font-medium transition-colors ${
                isStepsActive
                  ? 'border-blue-600 bg-slate-200/60 text-slate-900 dark:border-[#60A5FA] dark:bg-slate-800/80 dark:text-slate-50'
                  : 'border-transparent text-slate-600 hover:bg-slate-200/40 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800/50 dark:hover:text-slate-100'
              }`}
            >
              <span>Steps</span>
              {hasSteps && (
                <span
                  data-testid="workspace-steps-dot"
                  aria-hidden="true"
                  className="h-1.5 w-1.5 rounded-full bg-pink-600 dark:bg-pink-400"
                />
              )}
            </button>

            {tabs.map((tab) => {
              const isSelected = activeFileTab?.id === tab.id
              const isDuplicateName = (tabNameCounts.get(tab.name) ?? 0) > 1
              const parentHint = isDuplicateName ? getParentFolderName(tab.path) : null
              return (
                <div
                  key={tab.id}
                  role="tab"
                  aria-selected={isSelected}
                  tabIndex={0}
                  data-testid={`workspace-tab-${tab.id}`}
                  onClick={() => onSelectTab(tab.id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      onSelectTab(tab.id)
                    }
                  }}
                  title={tab.path}
                  className={`group inline-flex max-w-[210px] shrink-0 cursor-pointer items-center gap-1.5 rounded-t-md border-b-2 px-2 py-1.5 text-xs font-medium transition-colors ${
                    isSelected
                      ? 'border-blue-600 bg-slate-200/60 text-slate-900 dark:border-[#60A5FA] dark:bg-slate-800/80 dark:text-slate-50'
                      : 'border-transparent text-slate-600 hover:bg-slate-200/40 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800/50 dark:hover:text-slate-100'
                  }`}
                >
                  <Icon
                    name={iconNameForKind(tab.kind)}
                    size={15}
                    className="shrink-0 text-slate-500 dark:text-slate-400"
                  />
                  <span className="truncate">{tab.name}</span>
                  {parentHint && (
                    <span
                      data-testid={`workspace-tab-parent-${tab.id}`}
                      className="max-w-[72px] shrink-0 truncate rounded bg-slate-200/80 px-1 text-[10px] font-normal text-slate-500 dark:bg-slate-800 dark:text-slate-400"
                    >
                      {parentHint}
                    </span>
                  )}
                  <button
                    type="button"
                    aria-label={`Close ${tab.name}`}
                    onClick={(e) => {
                      e.stopPropagation()
                      onCloseTab(tab.id)
                    }}
                    className="ml-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-slate-500 hover:bg-slate-300/70 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-700 dark:hover:text-slate-100"
                  >
                    ×
                  </button>
                </div>
              )
            })}
          </div>

          <div className="mb-1 flex shrink-0 items-center gap-0.5">
            {tabs.length > 0 && (
              <div ref={tabMenuRef} className="relative">
                <button
                  type="button"
                  aria-label="Open tabs menu"
                  aria-haspopup="menu"
                  aria-expanded={tabMenuOpen}
                  data-testid="workspace-tabs-menu-button"
                  onClick={() => setTabMenuOpen((prev) => !prev)}
                  title="Switch open tabs"
                  className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md px-1.5 text-[11px] font-medium text-slate-600 hover:bg-slate-200/70 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100"
                >
                  <span className="tabular-nums">{tabs.length + 1}</span>
                  <svg
                    viewBox="0 0 12 12"
                    aria-hidden="true"
                    className="h-3 w-3"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.75"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M3 4.5 6 7.5 9 4.5" />
                  </svg>
                </button>

                {tabMenuOpen && (
                  <div
                    role="menu"
                    aria-label="All open tabs"
                    data-testid="workspace-tabs-menu"
                    className="absolute right-0 top-full z-30 mt-1 w-64 max-h-72 overflow-y-auto rounded-lg border border-slate-200 bg-white py-1 shadow-lg dark:border-slate-700 dark:bg-[#182134]"
                  >
                    <button
                      type="button"
                      role="menuitem"
                      data-testid="workspace-tabs-menu-item-steps"
                      onClick={() => {
                        onSelectTab('steps')
                        setTabMenuOpen(false)
                      }}
                      className={`flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-xs transition-colors ${
                        isStepsActive
                          ? 'bg-blue-500/10 font-medium text-blue-700 dark:text-blue-200'
                          : 'text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800/80'
                      }`}
                    >
                      <span className="flex items-center gap-2 truncate">
                        <span>Steps</span>
                        {hasSteps && (
                          <span
                            aria-hidden="true"
                            className="h-1.5 w-1.5 rounded-full bg-pink-600 dark:bg-pink-400"
                          />
                        )}
                      </span>
                      {isStepsActive && (
                        <span className="text-[10px] font-semibold text-blue-600 dark:text-[#60A5FA]">
                          Active
                        </span>
                      )}
                    </button>

                    {tabs.map((tab) => {
                      const isSelected = activeFileTab?.id === tab.id
                      const parentFolder = getParentFolderName(tab.path)
                      return (
                        <button
                          key={tab.id}
                          type="button"
                          role="menuitem"
                          data-testid={`workspace-tabs-menu-item-${tab.id}`}
                          title={tab.path}
                          onClick={() => {
                            onSelectTab(tab.id)
                            setTabMenuOpen(false)
                          }}
                          className={`flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-xs transition-colors ${
                            isSelected
                              ? 'bg-blue-500/10 font-medium text-blue-700 dark:text-blue-200'
                              : 'text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800/80'
                          }`}
                        >
                          <span className="flex min-w-0 flex-1 items-center gap-1.5">
                            <Icon
                              name={iconNameForKind(tab.kind)}
                              size={14}
                              className="shrink-0 text-slate-500 dark:text-slate-400"
                            />
                            <span className="truncate">{tab.name}</span>
                            {parentFolder && (
                              <span className="max-w-[90px] shrink-0 truncate text-[10px] font-normal text-slate-500 dark:text-slate-400">
                                {parentFolder}
                              </span>
                            )}
                          </span>
                          {isSelected && (
                            <span className="shrink-0 text-[10px] font-semibold text-blue-600 dark:text-[#60A5FA]">
                              Active
                            </span>
                          )}
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
            )}

            <button
              type="button"
              aria-label="Close Steps & Files pane"
              data-testid="chat-workspace-close"
              onClick={onClose}
              className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-slate-600 hover:bg-slate-200/70 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-slate-100"
              title="Close Steps & Files pane"
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        </div>
        )}

        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {!activeFileTab ? (
            hasSteps && stepsNode ? (
              <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{stepsNode}</div>
            ) : (
              <div
                data-testid="workspace-empty-state"
                className="flex flex-1 flex-col items-center justify-center gap-4 p-6 text-center"
              >
                <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-200/70 text-slate-500 dark:bg-slate-800/80 dark:text-slate-400">
                  <Icon name="checklist" size={20} />
                </div>
                <div className="space-y-1">
                  <p className="text-sm font-medium text-slate-800 dark:text-slate-100">
                    No active steps yet
                  </p>
                  <p className="max-w-xs text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                    Multi-step checklists, plans, docs, images, and videos from this conversation
                    appear here automatically.
                  </p>
                </div>
                {tabs.length > 0 && (
                  <div className="w-full max-w-xs space-y-1.5 text-left">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
                      Files in this chat ({tabs.length})
                    </p>
                    <div className="divide-y divide-slate-200/70 rounded-lg border border-slate-200/80 bg-white/80 dark:divide-slate-800 dark:border-slate-800 dark:bg-slate-900/60">
                      {tabs.map((tab) => (
                        <button
                          key={tab.id}
                          type="button"
                          onClick={() => onSelectTab(tab.id)}
                          className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
                        >
                          <Icon name={iconNameForKind(tab.kind)} size={14} className="shrink-0 text-slate-400" />
                          <span className="min-w-0 flex-1 truncate font-medium">{tab.name}</span>
                          <Icon name="chevron_right" size={14} className="shrink-0 text-slate-400" />
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )
          ) : (
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
              {(!activeEntry || activeEntry.status === 'loading') && (
                <div className="flex flex-1 items-center justify-center p-6 text-sm text-slate-600 dark:text-slate-300">
                  Loading preview...
                </div>
              )}

              {activeEntry?.status === 'error' && (
                <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center">
                  <p className="text-sm text-slate-700 dark:text-slate-200">
                    {activeEntry.message}
                  </p>
                  <button
                    type="button"
                    onClick={() => handleRetryPreview(activeFileTab.path)}
                    className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:hover:bg-slate-700"
                  >
                    Try again
                  </button>
                </div>
              )}

              {activeEntry?.status === 'ready' && activeKind === 'markdown' && (
                <>
                  <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-200 bg-slate-100/70 px-3 py-2 dark:border-slate-800 dark:bg-slate-950/40">
                    <div
                      data-testid="workspace-path-breadcrumbs"
                      title={markdownFullPath}
                      className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden font-mono text-xs"
                    >
                      {markdownBreadcrumbs?.prefix && (
                        <>
                          <span className="shrink-0 text-slate-500 dark:text-slate-400">
                            {markdownBreadcrumbs.prefix}
                          </span>
                          <span
                            aria-hidden="true"
                            className="shrink-0 select-none text-slate-400 dark:text-slate-500"
                          >
                            /
                          </span>
                        </>
                      )}
                      {markdownBreadcrumbs?.parents.map((segment, idx) => (
                        <span key={`${segment}-${idx}`} className="flex min-w-0 items-center gap-1">
                          <span className="max-w-[120px] truncate text-slate-500 dark:text-slate-400">
                            {segment}
                          </span>
                          <span
                            aria-hidden="true"
                            className="shrink-0 select-none text-slate-400 dark:text-slate-500"
                          >
                            /
                          </span>
                        </span>
                      ))}
                      <span className="truncate font-medium text-slate-800 dark:text-slate-100">
                        {markdownBreadcrumbs?.fileName ?? activeFileTab.name}
                      </span>
                    </div>
                    <button
                      type="button"
                      aria-label="Copy file path"
                      onClick={() => void handleCopyPath(markdownFullPath)}
                      className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
                    >
                      {copiedPath === markdownFullPath ? 'Copied' : 'Copy path'}
                    </button>
                  </div>
                  {checklistCounts && checklistCounts.total > 0 && (
                    <div
                      data-testid="workspace-checklist-progress"
                      className="flex shrink-0 items-center gap-3 border-b border-slate-200/80 bg-white/60 px-3 py-1.5 dark:border-slate-800/80 dark:bg-slate-950/30"
                    >
                      <div
                        role="progressbar"
                        aria-label="Checklist progress"
                        aria-valuenow={checklistCounts.completed}
                        aria-valuemin={0}
                        aria-valuemax={checklistCounts.total}
                        className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800"
                      >
                        <div
                          className="h-full rounded-full bg-emerald-500 transition-all duration-200 dark:bg-emerald-400"
                          style={{
                            width: `${Math.round(
                              (checklistCounts.completed / checklistCounts.total) * 100
                            )}%`,
                          }}
                        />
                      </div>
                      <span className="shrink-0 text-[11px] font-medium tabular-nums text-slate-600 dark:text-slate-300">
                        {checklistCounts.completed} of {checklistCounts.total} complete
                      </span>
                    </div>
                  )}
                  <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3 text-sm leading-relaxed text-slate-800 dark:text-slate-100">
                    {renderMarkdown(activeEntry.data.content ?? '')}
                  </div>
                </>
              )}

              {activeEntry?.status === 'ready' && activeKind === 'text' && (
                <div className="min-h-0 flex-1 overflow-auto p-4">
                  <pre className="whitespace-pre-wrap break-words rounded-lg border border-slate-200 bg-white p-3 font-mono text-xs leading-relaxed text-slate-800 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-100">
                    {activeEntry.data.content ?? ''}
                  </pre>
                </div>
              )}

              {activeEntry?.status === 'ready' && activeKind === 'image' && (
                <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto p-4">
                  <img
                    src={resolvePreviewRawUrl(activeFileTab.path, activeEntry.data)}
                    alt={activeFileTab.name}
                    className="max-w-full max-h-[75vh] object-contain rounded-lg shadow-sm"
                  />
                </div>
              )}

              {activeEntry?.status === 'ready' && activeKind === 'video' && (
                <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto p-4">
                  <video
                    controls
                    playsInline
                    src={resolvePreviewRawUrl(activeFileTab.path, activeEntry.data)}
                    className="w-full max-h-[75vh] rounded-lg bg-black"
                  />
                </div>
              )}

              {activeEntry?.status === 'ready' && activeKind === 'pdf' && (
                <div className="min-h-0 flex-1 overflow-hidden p-3">
                  <iframe
                    title={activeFileTab.name}
                    src={resolvePreviewRawUrl(activeFileTab.path, activeEntry.data)}
                    className="w-full h-full min-h-[480px] rounded-lg border border-slate-200 dark:border-slate-700"
                  />
                </div>
              )}
            </div>
          )}
        </div>
      </aside>
    </div>
  )
}

export default ChatWorkspacePane
