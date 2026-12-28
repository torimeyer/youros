import { useEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react'
import Icon from './Icon'
import { api } from '../lib/api'
import { copyTextToClipboard } from '../lib/clipboard'
import { renderMarkdown } from '../lib/markdown'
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
}

type PreviewCacheEntry =
  | { status: 'loading' }
  | { status: 'ready'; data: WorkspaceFilePreview }
  | { status: 'error'; message: string }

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
}: ChatWorkspacePaneProps) {
  const [previews, setPreviews] = useState<Record<string, PreviewCacheEntry>>({})
  const previewsRef = useRef<Record<string, PreviewCacheEntry>>(previews)
  previewsRef.current = previews

  const [retryNonce, setRetryNonce] = useState(0)
  const [copiedPath, setCopiedPath] = useState<string | null>(null)
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)
  const dragCleanupRef = useRef<(() => void) | null>(null)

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

  const activeFileTab =
    activeTabId !== 'steps' ? tabs.find((tab) => tab.id === activeTabId) ?? null : null
  const activeFilePath = activeFileTab?.path ?? null

  useEffect(() => {
    if (!open || !activeFilePath) return
    const existing = previewsRef.current[activeFilePath]
    if (existing && (existing.status === 'ready' || existing.status === 'loading')) {
      return
    }

    setPreviews((prev) => ({
      ...prev,
      [activeFilePath]: { status: 'loading' },
    }))

    void Promise.resolve(
      api.get<WorkspaceFilePreview>(`/chat/preview?path=${encodeURIComponent(activeFilePath)}`)
    ).then(
      (data) => {
        if (!mountedRef.current) return
        setPreviews((prev) => ({
          ...prev,
          [activeFilePath]: { status: 'ready', data: data ?? {} },
        }))
      },
      () => {
        if (!mountedRef.current) return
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
    setPreviews((prev) => {
      const next = { ...prev }
      delete next[filePath]
      return next
    })
    setRetryNonce((n) => n + 1)
  }

  if (!open) return null

  const activeEntry = activeFilePath ? previews[activeFilePath] : undefined
  const activeKind: WorkspaceFileKind | null =
    activeFileTab ? activeEntry?.status === 'ready' && activeEntry.data.kind ? activeEntry.data.kind : activeFileTab.kind : null

  return (
    <div className="flex min-h-0 shrink-0" data-testid="chat-workspace-pane-shell">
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
      <aside
        data-testid="chat-workspace-pane"
        aria-label="Steps & Files"
        style={{ width: `${width}px` }}
        className="flex min-h-0 min-w-0 flex-col overflow-hidden border-l border-slate-200 bg-slate-50 text-slate-800 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-100"
      >
        <div className="flex shrink-0 items-center gap-1 border-b border-slate-200 bg-white/80 px-2 py-1.5 dark:border-slate-800 dark:bg-slate-950/70">
          <div
            role="tablist"
            aria-label="Steps & Files tabs"
            className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto"
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeTabId === 'steps' || !activeFileTab}
              data-testid="workspace-tab-steps"
              onClick={() => onSelectTab('steps')}
              className={`inline-flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                activeTabId === 'steps' || !activeFileTab
                  ? 'bg-slate-200/80 text-slate-900 dark:bg-slate-800 dark:text-slate-50'
                  : 'text-slate-600 hover:bg-slate-200/50 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800/60 dark:hover:text-slate-100'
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
                  className={`group inline-flex max-w-[180px] shrink-0 cursor-pointer items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium transition-colors ${
                    isSelected
                      ? 'bg-slate-200/80 text-slate-900 dark:bg-slate-800 dark:text-slate-50'
                      : 'text-slate-600 hover:bg-slate-200/50 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800/60 dark:hover:text-slate-100'
                  }`}
                >
                  <Icon
                    name={iconNameForKind(tab.kind)}
                    size={15}
                    className="shrink-0 text-slate-500 dark:text-slate-400"
                  />
                  <span className="truncate">{tab.name}</span>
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

        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          {!activeFileTab ? (
            stepsNode ? (
              <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{stepsNode}</div>
            ) : (
              <div className="flex flex-1 items-center justify-center p-6 text-center">
                <p className="max-w-xs text-sm leading-relaxed text-slate-600 dark:text-slate-300">
                  No steps for this chat yet. Multi-step checklists and any plans, docs, images, or
                  videos you click in chat will open here.
                </p>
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
                    <span
                      className="min-w-0 flex-1 truncate font-mono text-xs text-slate-700 dark:text-slate-300"
                      title={activeEntry.data.path || activeFileTab.path}
                    >
                      {activeEntry.data.path || activeFileTab.path}
                    </span>
                    <button
                      type="button"
                      aria-label="Copy file path"
                      onClick={() => void handleCopyPath(activeEntry.data.path || activeFileTab.path)}
                      className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
                    >
                      {copiedPath === (activeEntry.data.path || activeFileTab.path)
                        ? 'Copied'
                        : 'Copy path'}
                    </button>
                  </div>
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
