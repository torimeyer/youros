import { useState, useEffect, useCallback, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { api } from '../lib/api'
import { useAppStore } from '../stores/app'

export interface MemoryDrawerProps {
  open: boolean
  onClose: () => void
  onMutated?: () => void
}

export interface ParsedMemoryItem {
  text: string
  section: string
  lineIndex: number
  added: Date | null
}

interface RemovedMemoryItem {
  text: string
  section: string
}

const PROVENANCE_RE = /\s*<!--\s*added\s+([\w:.+-]+)\s*-->\s*$/

/**
 * Parse MEMORY.md content into structured bullet items preserving their
 * markdown section heading and exact 0-based line index.
 */
export function parseMemoryItems(content: string): ParsedMemoryItem[] {
  if (!content) return []
  const lines = content.split(/\r?\n/)
  const items: ParsedMemoryItem[] = []
  let currentSection = 'Facts'

  for (let i = 0; i < lines.length; i += 1) {
    const rawLine = lines[i]
    const trimmed = rawLine.trim()
    const headingMatch = trimmed.match(/^##\s+(.+)$/)
    if (headingMatch) {
      currentSection = headingMatch[1].trim() || 'Facts'
      continue
    }
    const leadTrimmed = rawLine.trimStart()
    if (!leadTrimmed.startsWith('- ')) {
      continue
    }
    const rawBullet = leadTrimmed.slice(2)
    const provenanceMatch = rawBullet.match(PROVENANCE_RE)
    let text = rawBullet.trim()
    let added: Date | null = null
    if (provenanceMatch) {
      text = rawBullet.slice(0, rawBullet.length - provenanceMatch[0].length).trim()
      const parsedDate = new Date(provenanceMatch[1])
      added = Number.isNaN(parsedDate.getTime()) ? null : parsedDate
    }
    if (text) {
      items.push({
        text,
        section: currentSection,
        lineIndex: i,
        added,
      })
    }
  }

  return items
}

export default function MemoryDrawer({ open, onClose, onMutated }: MemoryDrawerProps) {
  const navigate = useNavigate()
  const [items, setItems] = useState<ParsedMemoryItem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [newText, setNewText] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [removingLine, setRemovingLine] = useState<number | null>(null)
  const [lastRemoved, setLastRemoved] = useState<RemovedMemoryItem | null>(null)
  const [undoing, setUndoing] = useState(false)

  const loadMemories = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await api.get<{ content?: string }>('/memory')
      setItems(parseMemoryItems(data?.content ?? ''))
    } catch {
      setError('Could not load saved memories. Try again in a moment.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!open) return
    setLastRemoved(null)
    setError(null)
    void loadMemories()
  }, [open, loadMemories])

  useEffect(() => {
    if (!open) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [open, onClose])

  if (!open) return null

  const handleAdd = async (e: FormEvent) => {
    e.preventDefault()
    const trimmed = newText.trim()
    if (!trimmed || submitting) return
    setSubmitting(true)
    setError(null)
    try {
      await api.post('/memory/bullet', { section: 'Facts', text: trimmed })
      setNewText('')
      await loadMemories()
      onMutated?.()
    } catch {
      setError('Could not save that memory. Try again.')
    } finally {
      setSubmitting(false)
    }
  }

  const handleForget = async (item: ParsedMemoryItem) => {
    if (removingLine !== null) return
    setRemovingLine(item.lineIndex)
    setError(null)
    try {
      await api.post('/memory/user/remove-bullet', {
        bullet_text: item.text,
        line_index: item.lineIndex,
      })
      setLastRemoved({ text: item.text, section: item.section })
      await loadMemories()
      onMutated?.()
    } catch {
      setError('Could not forget that memory. Try again.')
    } finally {
      setRemovingLine(null)
    }
  }

  const handleUndo = async () => {
    if (!lastRemoved || undoing) return
    setUndoing(true)
    setError(null)
    try {
      await api.post('/memory/bullet', {
        section: lastRemoved.section,
        text: lastRemoved.text,
      })
      setLastRemoved(null)
      await loadMemories()
      onMutated?.()
    } catch {
      setError('Could not restore that memory. Try again.')
    } finally {
      setUndoing(false)
    }
  }

  const handleOpenSettings = () => {
    useAppStore.getState().setChatOpen(false)
    onClose()
    navigate('/settings#memory')
  }

  return (
    <div
      data-testid="memory-drawer-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose()
        }
      }}
      className="fixed inset-0 z-[70] bg-slate-950/50 backdrop-blur-[1px] flex items-end justify-center p-0 sm:p-4"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="What yourOS remembers"
        data-testid="memory-drawer"
        className="w-full max-w-xl rounded-t-2xl sm:rounded-2xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 shadow-2xl flex flex-col max-h-[70vh] [@media(max-height:500px)]:max-h-[82vh] overflow-hidden"
      >
        {/* Header */}
        <div className="flex items-center justify-between gap-3 px-4 py-3 border-b border-slate-200 dark:border-slate-800 shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <h2 className="text-base font-semibold text-slate-900 dark:text-white truncate">
              What yourOS remembers
            </h2>
            <span
              data-testid="memory-drawer-count"
              className="inline-flex items-center justify-center min-w-[24px] px-2 py-0.5 rounded-full text-xs font-semibold tabular-nums bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
            >
              {items.length}
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close memory drawer"
            data-testid="memory-drawer-close"
            className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center rounded-xl text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
          >
            <Icon name="close" size={20} />
          </button>
        </div>

        {/* Quick add form */}
        <form
          onSubmit={handleAdd}
          className="flex items-center gap-2 px-4 py-3 border-b border-slate-200 dark:border-slate-800 shrink-0"
        >
          <input
            type="text"
            value={newText}
            onChange={(e) => setNewText(e.target.value)}
            placeholder="Add something to remember..."
            aria-label="Add something to remember"
            data-testid="memory-add-input"
            className="flex-1 min-w-0 min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-[16px] lg:text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 transition-colors"
          />
          <button
            type="submit"
            disabled={submitting || !newText.trim()}
            data-testid="memory-add-submit"
            className="min-h-[44px] px-4 rounded-xl bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors cursor-pointer shrink-0"
          >
            {submitting ? 'Saving...' : 'Remember'}
          </button>
        </form>

        {/* Non-destructive Undo banner */}
        {lastRemoved && (
          <div
            role="status"
            data-testid="memory-undo-banner"
            className="flex items-center justify-between gap-3 px-4 py-2.5 bg-amber-50 dark:bg-amber-950/40 border-b border-amber-200 dark:border-amber-800/60 shrink-0"
          >
            <p className="text-xs text-amber-900 dark:text-amber-200 min-w-0 truncate">
              Forgot &ldquo;{lastRemoved.text}&rdquo;
            </p>
            <button
              type="button"
              disabled={undoing}
              onClick={() => void handleUndo()}
              data-testid="memory-undo-btn"
              className="min-h-[44px] px-3 rounded-lg bg-amber-600 hover:bg-amber-500 disabled:opacity-50 text-white text-xs font-semibold transition-colors cursor-pointer shrink-0"
            >
              {undoing ? 'Restoring...' : 'Undo'}
            </button>
          </div>
        )}

        {/* Error feedback */}
        {error && (
          <div
            role="alert"
            data-testid="memory-drawer-error"
            className="px-4 py-2 text-xs text-red-700 dark:text-red-300 bg-red-50 dark:bg-red-950/40 border-b border-red-200 dark:border-red-900 shrink-0"
          >
            {error}
          </div>
        )}

        {/* Scrollable bullet list */}
        <div className="flex-1 min-h-0 overflow-y-auto px-4 py-3">
          {loading && items.length === 0 ? (
            <p className="py-8 text-center text-sm text-slate-500 dark:text-slate-400">
              Loading memories...
            </p>
          ) : items.length === 0 ? (
            <div
              data-testid="memory-drawer-empty"
              className="py-8 text-center space-y-1"
            >
              <p className="text-sm font-medium text-slate-700 dark:text-slate-300">
                Nothing remembered yet
              </p>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Add a fact above and yourOS will remember it across chats.
              </p>
            </div>
          ) : (
            <ul className="space-y-2" data-testid="memory-drawer-list">
              {items.map((item, idx) => (
                <li
                  key={`${item.lineIndex}-${item.text}`}
                  data-testid={`memory-drawer-item-${idx}`}
                  className="flex items-start justify-between gap-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 px-3 py-2.5"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <p className="text-sm text-slate-900 dark:text-slate-100 break-words">
                      {item.text}
                    </p>
                    <span
                      data-testid={`memory-item-section-${idx}`}
                      className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
                    >
                      {item.section}
                    </span>
                  </div>
                  <button
                    type="button"
                    disabled={removingLine === item.lineIndex}
                    onClick={() => void handleForget(item)}
                    aria-label={`Forget ${item.text}`}
                    data-testid={`memory-forget-btn-${idx}`}
                    className="min-h-[44px] px-3 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-red-50 dark:hover:bg-red-950/40 hover:border-red-300 dark:hover:border-red-800 text-xs font-medium text-slate-700 dark:text-slate-200 hover:text-red-700 dark:hover:text-red-300 transition-colors cursor-pointer disabled:opacity-50 shrink-0"
                  >
                    {removingLine === item.lineIndex ? 'Forgetting...' : 'Forget'}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-slate-200 dark:border-slate-800 shrink-0">
          <button
            type="button"
            onClick={handleOpenSettings}
            data-testid="memory-open-settings-btn"
            className="w-full min-h-[44px] inline-flex items-center justify-center gap-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/70 hover:bg-slate-100 dark:hover:bg-slate-800 text-sm font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
          >
            <Icon name="settings" size={18} />
            <span>Open full memory settings</span>
          </button>
        </div>
      </div>
    </div>
  )
}
