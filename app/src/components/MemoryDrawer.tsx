import { useState, useEffect, useCallback, useMemo, useRef, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { api } from '../lib/api'
import { useAppStore } from '../stores/app'

export interface DecisionRecord {
  id: string
  key: string
  normalized_key: string
  value: string
  reason?: string
  status: 'active' | 'superseded' | 'retired'
  pinned?: boolean
  revision?: number
  source_provider?: string
  timestamp?: string
  superseded_at?: string
  superseded_by?: string
}

export interface DecisionsLedgerResponse {
  active: DecisionRecord[]
  superseded: DecisionRecord[]
  retired: DecisionRecord[]
  active_count: number
  superseded_count: number
  retired_count: number
  history_count: number
  mirror_path: string
}

export interface DecisionPrefill {
  key?: string
  value?: string
  reason?: string
  sourceProvider?: string
}

export interface MemoryDrawerProps {
  open: boolean
  onClose: () => void
  onMutated?: () => void
  initialTab?: 'memory' | 'decisions'
  prefillDecision?: DecisionPrefill | null
  onDecisionsChanged?: () => void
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

export function normalizeDecisionKey(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

function formatDecisionDate(iso?: string): string | null {
  if (!iso) return null
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return null
  return new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(parsed)
}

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

export default function MemoryDrawer({
  open,
  onClose,
  onMutated,
  initialTab = 'memory',
  prefillDecision = null,
  onDecisionsChanged,
}: MemoryDrawerProps) {
  const navigate = useNavigate()
  const [activeTab, setActiveTab] = useState<'memory' | 'decisions'>(initialTab)

  // Memory tab state
  const [items, setItems] = useState<ParsedMemoryItem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [newText, setNewText] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [removingLine, setRemovingLine] = useState<number | null>(null)
  const [lastRemoved, setLastRemoved] = useState<RemovedMemoryItem | null>(null)
  const [undoing, setUndoing] = useState(false)

  // Decisions tab state
  const [ledger, setLedger] = useState<DecisionsLedgerResponse | null>(null)
  const [decisionsLoading, setDecisionsLoading] = useState(false)
  const [decisionError, setDecisionError] = useState<string | null>(null)
  const [showDecisionForm, setShowDecisionForm] = useState(false)
  const [decisionKey, setDecisionKey] = useState('')
  const [decisionValue, setDecisionValue] = useState('')
  const [decisionReason, setDecisionReason] = useState('')
  const [decisionSourceProvider, setDecisionSourceProvider] = useState<string | undefined>(undefined)
  const [decisionSubmitting, setDecisionSubmitting] = useState(false)
  const [busyDecisionKey, setBusyDecisionKey] = useState<string | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const decisionsScrollRef = useRef<HTMLDivElement | null>(null)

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

  const loadDecisions = useCallback(async () => {
    setDecisionsLoading(true)
    setDecisionError(null)
    try {
      const data = await api.get<DecisionsLedgerResponse>('/decisions/ledger')
      if (data && Array.isArray(data.active)) {
        setLedger(data)
      } else {
        setLedger({
          active: [],
          superseded: [],
          retired: [],
          active_count: 0,
          superseded_count: 0,
          retired_count: 0,
          history_count: 0,
          mirror_path: '.ostk/DECISIONS.md',
        })
      }
    } catch {
      setDecisionError('Could not load project decisions. Try again in a moment.')
    } finally {
      setDecisionsLoading(false)
    }
  }, [])

  // Sync tab and prefill when the drawer opens.
  useEffect(() => {
    if (!open) return
    setActiveTab(initialTab)
    setLastRemoved(null)
    setError(null)
    setDecisionError(null)
    setHistoryOpen(false)
    if (prefillDecision) {
      setShowDecisionForm(true)
      setDecisionKey(prefillDecision.key ?? '')
      setDecisionValue(prefillDecision.value ?? '')
      setDecisionReason(prefillDecision.reason ?? '')
      setDecisionSourceProvider(prefillDecision.sourceProvider)
    } else {
      setShowDecisionForm(false)
      setDecisionKey('')
      setDecisionValue('')
      setDecisionReason('')
      setDecisionSourceProvider(undefined)
    }
  }, [open, initialTab, prefillDecision])

  // Lazy-fetch only the active tab's data so Memory tests never trigger extra requests.
  useEffect(() => {
    if (!open) return
    if (activeTab === 'memory') {
      void loadMemories()
    } else {
      void loadDecisions()
    }
  }, [open, activeTab, loadMemories, loadDecisions])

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

  const activeDecisions = ledger?.active ?? []
  const historyDecisions = useMemo(() => {
    if (!ledger) return []
    return [...(ledger.superseded ?? []), ...(ledger.retired ?? [])]
  }, [ledger])
  const historyCount = ledger?.history_count ?? historyDecisions.length

  const matchingActiveDecision = useMemo(() => {
    const norm = normalizeDecisionKey(decisionKey)
    if (!norm) return null
    return activeDecisions.find((d) => d.normalized_key === norm) ?? null
  }, [decisionKey, activeDecisions])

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

  const handleSaveDecision = async (e: FormEvent) => {
    e.preventDefault()
    const keyTrimmed = decisionKey.trim()
    const valueTrimmed = decisionValue.trim()
    const reasonTrimmed = decisionReason.trim()
    if (!normalizeDecisionKey(keyTrimmed) || !valueTrimmed || decisionSubmitting) return
    setDecisionSubmitting(true)
    setDecisionError(null)
    try {
      const payload: Record<string, unknown> = {
        key: keyTrimmed,
        value: valueTrimmed,
      }
      if (reasonTrimmed) {
        payload.reason = reasonTrimmed
      }
      if (decisionSourceProvider) {
        payload.source_provider = decisionSourceProvider
      }
      await api.post('/decisions', payload)
      setDecisionKey('')
      setDecisionValue('')
      setDecisionReason('')
      setDecisionSourceProvider(undefined)
      setShowDecisionForm(false)
      await loadDecisions()
      onDecisionsChanged?.()
    } catch {
      setDecisionError('Could not save that decision. Try again.')
    } finally {
      setDecisionSubmitting(false)
    }
  }

  const handleTogglePin = async (dec: DecisionRecord) => {
    if (busyDecisionKey !== null) return
    setBusyDecisionKey(dec.normalized_key)
    setDecisionError(null)
    try {
      await api.post('/decisions/pin', {
        key: dec.key,
        pinned: !dec.pinned,
      })
      await loadDecisions()
      onDecisionsChanged?.()
    } catch {
      setDecisionError('Could not update pin state. Try again.')
    } finally {
      setBusyDecisionKey(null)
    }
  }

  const handleRetireDecision = async (dec: DecisionRecord) => {
    if (busyDecisionKey !== null) return
    setBusyDecisionKey(dec.normalized_key)
    setDecisionError(null)
    try {
      await api.post('/decisions/retire', {
        key: dec.key,
      })
      await loadDecisions()
      onDecisionsChanged?.()
    } catch {
      setDecisionError('Could not retire that decision. Try again.')
    } finally {
      setBusyDecisionKey(null)
    }
  }

  const handleStartUpdateDecision = (dec: DecisionRecord) => {
    setDecisionKey(dec.key)
    setDecisionValue(dec.value)
    setDecisionReason(dec.reason ?? '')
    setDecisionSourceProvider(undefined)
    setShowDecisionForm(true)
    decisionsScrollRef.current?.scrollTo?.({ top: 0, behavior: 'smooth' })
  }

  const handleOpenSettings = () => {
    useAppStore.getState().setChatOpen(false)
    onClose()
    navigate(activeTab === 'decisions' ? '/settings#decisions' : '/settings#memory')
  }

  const headerCount = activeTab === 'memory' ? items.length : (ledger?.active_count ?? activeDecisions.length)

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
        aria-label={activeTab === 'decisions' ? 'Project decisions' : 'What yourOS remembers'}
        data-testid="memory-drawer"
        className="w-full max-w-xl rounded-t-2xl sm:rounded-2xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 shadow-2xl flex flex-col max-h-[70vh] [@media(max-height:500px)]:max-h-[82vh] overflow-hidden"
      >
        {/* Header (keeps exact single-row 69px height with 2-tab segmented toggle) */}
        <div className="flex items-center justify-between gap-2 px-4 py-3 border-b border-slate-200 dark:border-slate-800 shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <div
              role="tablist"
              aria-label="Memory and Decisions"
              className="inline-flex items-center rounded-xl bg-slate-100 dark:bg-slate-800 px-1 py-0"
            >
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'memory'}
                data-testid="memory-drawer-tab-memory"
                onClick={() => setActiveTab('memory')}
                className={`min-h-[36px] pointer-coarse:min-h-[44px] px-3 rounded-lg text-xs font-semibold transition-colors cursor-pointer ${
                  activeTab === 'memory'
                    ? 'bg-white dark:bg-slate-900 text-slate-900 dark:text-white shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                Memory
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'decisions'}
                data-testid="memory-drawer-tab-decisions"
                onClick={() => setActiveTab('decisions')}
                className={`min-h-[36px] pointer-coarse:min-h-[44px] px-3 rounded-lg text-xs font-semibold transition-colors cursor-pointer ${
                  activeTab === 'decisions'
                    ? 'bg-white dark:bg-slate-900 text-slate-900 dark:text-white shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                Decisions
              </button>
            </div>
            <span
              data-testid="memory-drawer-count"
              className="inline-flex items-center justify-center min-w-[24px] px-2 py-0.5 rounded-full text-xs font-semibold tabular-nums bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
            >
              {headerCount}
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

        {activeTab === 'memory' ? (
          <>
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
          </>
        ) : (
          <>
            {decisionError && (
              <div
                role="alert"
                data-testid="decisions-drawer-error"
                className="px-4 py-2 text-xs text-red-700 dark:text-red-300 bg-red-50 dark:bg-red-950/40 border-b border-red-200 dark:border-red-900 shrink-0"
              >
                {decisionError}
              </div>
            )}

            {/* Scrollable body containing collapsible Add/Update form, active cards, and History accordion */}
            <div ref={decisionsScrollRef} className="flex-1 min-h-0 overflow-y-auto px-4 py-3 space-y-3">
              {!showDecisionForm ? (
                <button
                  type="button"
                  data-testid="decisions-add-toggle"
                  onClick={() => setShowDecisionForm(true)}
                  className="w-full min-h-[44px] inline-flex items-center justify-center gap-1.5 rounded-xl border border-dashed border-slate-300 dark:border-slate-700 bg-slate-50/70 dark:bg-slate-950/50 hover:bg-slate-100 dark:hover:bg-slate-800/80 text-sm font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
                >
                  <Icon name="add" size={18} />
                  <span>Add decision</span>
                </button>
              ) : (
                <form
                  onSubmit={handleSaveDecision}
                  data-testid="decision-form"
                  className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50/80 dark:bg-slate-950/70 p-3 space-y-2.5"
                >
                  <div>
                    <label
                      htmlFor="decision-key-input"
                      className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1"
                    >
                      Topic key
                    </label>
                    <input
                      id="decision-key-input"
                      type="text"
                      value={decisionKey}
                      onChange={(e) => setDecisionKey(e.target.value)}
                      placeholder="e.g. Auth flow, Pricing tier"
                      data-testid="decision-key-input"
                      className="w-full min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2 text-[16px] lg:text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 transition-colors"
                    />
                    {matchingActiveDecision && (
                      <p
                        data-testid="decision-supersede-hint"
                        className="mt-1.5 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800/70 px-2.5 py-1.5 text-xs text-amber-900 dark:text-amber-200"
                      >
                        Supersedes current: {matchingActiveDecision.value}
                      </p>
                    )}
                  </div>

                  <div>
                    <label
                      htmlFor="decision-value-input"
                      className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1"
                    >
                      Decision
                    </label>
                    <input
                      id="decision-value-input"
                      type="text"
                      value={decisionValue}
                      onChange={(e) => setDecisionValue(e.target.value)}
                      placeholder="What did we decide?"
                      data-testid="decision-value-input"
                      className="w-full min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2 text-[16px] lg:text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 transition-colors"
                    />
                  </div>

                  <div>
                    <label
                      htmlFor="decision-reason-input"
                      className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1"
                    >
                      Reason (optional)
                    </label>
                    <input
                      id="decision-reason-input"
                      type="text"
                      value={decisionReason}
                      onChange={(e) => setDecisionReason(e.target.value)}
                      placeholder="Why this choice?"
                      data-testid="decision-reason-input"
                      className="w-full min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2 text-[16px] lg:text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 transition-colors"
                    />
                  </div>

                  <div className="flex items-center justify-end gap-2 pt-1">
                    <button
                      type="button"
                      data-testid="decision-cancel-btn"
                      onClick={() => {
                        setShowDecisionForm(false)
                        setDecisionKey('')
                        setDecisionValue('')
                        setDecisionReason('')
                        setDecisionSourceProvider(undefined)
                      }}
                      className="min-h-[44px] px-3 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
                    >
                      Cancel
                    </button>
                    <button
                      type="submit"
                      data-testid="decision-save-btn"
                      disabled={
                        decisionSubmitting ||
                        !normalizeDecisionKey(decisionKey) ||
                        !decisionValue.trim()
                      }
                      className="min-h-[44px] px-4 rounded-xl bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed text-white text-xs font-semibold transition-colors cursor-pointer"
                    >
                      {decisionSubmitting
                        ? 'Saving...'
                        : matchingActiveDecision
                          ? 'Update decision'
                          : 'Save decision'}
                    </button>
                  </div>
                </form>
              )}

              {decisionsLoading && activeDecisions.length === 0 ? (
                <p className="py-8 text-center text-sm text-slate-500 dark:text-slate-400">
                  Loading decisions...
                </p>
              ) : activeDecisions.length === 0 ? (
                <div
                  data-testid="decisions-drawer-empty"
                  className="py-6 text-center space-y-1"
                >
                  <p className="text-sm font-medium text-slate-700 dark:text-slate-300">
                    No active project decisions yet
                  </p>
                  <p className="text-xs text-slate-500 dark:text-slate-400">
                    Save key project choices here so Claude, Codex, and Gemini always follow the newest one.
                  </p>
                </div>
              ) : (
                <ul className="space-y-2" data-testid="decisions-active-list">
                  {activeDecisions.map((dec) => {
                    const formattedDate = formatDecisionDate(dec.timestamp)
                    const isBusy = busyDecisionKey === dec.normalized_key
                    return (
                      <li
                        key={dec.id}
                        data-testid={`decision-card-${dec.normalized_key}`}
                        className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 px-3 py-2.5 space-y-2"
                      >
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold bg-blue-100 dark:bg-blue-950/70 text-blue-800 dark:text-blue-200">
                            {dec.key}
                          </span>
                          {dec.pinned && (
                            <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-amber-100 dark:bg-amber-950/70 text-amber-800 dark:text-amber-200">
                              <Icon name="push_pin" size={12} />
                              Pinned
                            </span>
                          )}
                          {dec.source_provider && (
                            <span className="inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                              {dec.source_provider}
                            </span>
                          )}
                          {formattedDate && (
                            <span className="text-[11px] text-slate-500 dark:text-slate-400">
                              {formattedDate}
                            </span>
                          )}
                        </div>

                        <p className="text-sm text-slate-900 dark:text-slate-100 break-words">
                          {dec.value}
                        </p>
                        {dec.reason && (
                          <p className="text-xs text-slate-600 dark:text-slate-400 break-words">
                            {dec.reason}
                          </p>
                        )}

                        <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleTogglePin(dec)}
                            data-testid={`decision-pin-btn-${dec.normalized_key}`}
                            className="min-h-[32px] pointer-coarse:min-h-[44px] px-2.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50"
                          >
                            {dec.pinned ? 'Unpin' : 'Pin'}
                          </button>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleStartUpdateDecision(dec)}
                            data-testid={`decision-update-btn-${dec.normalized_key}`}
                            className="min-h-[32px] pointer-coarse:min-h-[44px] px-2.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50"
                          >
                            Update
                          </button>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleRetireDecision(dec)}
                            data-testid={`decision-retire-btn-${dec.normalized_key}`}
                            className="min-h-[32px] pointer-coarse:min-h-[44px] px-2.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-red-50 dark:hover:bg-red-950/40 hover:border-red-300 dark:hover:border-red-800 text-xs font-medium text-slate-700 dark:text-slate-200 hover:text-red-700 dark:hover:text-red-300 transition-colors cursor-pointer disabled:opacity-50"
                          >
                            Retire
                          </button>
                        </div>
                      </li>
                    )
                  })}
                </ul>
              )}

              {/* Collapsible History accordion */}
              {historyCount > 0 && (
                <div className="pt-1 border-t border-slate-200 dark:border-slate-800">
                  <button
                    type="button"
                    data-testid="decisions-history-toggle"
                    aria-expanded={historyOpen}
                    onClick={() => setHistoryOpen((prev) => !prev)}
                    className="w-full min-h-[44px] flex items-center justify-between px-2 rounded-xl text-xs font-semibold text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
                  >
                    <span>History ({historyCount})</span>
                    <Icon name={historyOpen ? 'expand_more' : 'chevron_right'} size={18} />
                  </button>

                  {historyOpen && (
                    <ul className="mt-2 space-y-2" data-testid="decisions-history-list">
                      {historyDecisions.map((dec) => {
                        const dateStr = formatDecisionDate(dec.superseded_at ?? dec.timestamp)
                        return (
                          <li
                            key={dec.id}
                            className="rounded-xl border border-slate-200/80 dark:border-slate-800/80 bg-slate-50/40 dark:bg-slate-950/40 px-3 py-2 space-y-1 opacity-80"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
                                {dec.key}
                              </span>
                              <span className="inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-slate-200/70 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
                                {dec.status === 'retired' ? 'Retired' : 'Superseded'}
                              </span>
                              {dateStr && (
                                <span className="text-[11px] text-slate-500 dark:text-slate-400">
                                  {dateStr}
                                </span>
                              )}
                            </div>
                            {dec.value.trim() && (
                              <p className="text-xs text-slate-600 dark:text-slate-400 line-through break-words">
                                {dec.value}
                              </p>
                            )}
                          </li>
                        )
                      })}
                    </ul>
                  )}
                </div>
              )}
            </div>
          </>
        )}

        {/* Footer */}
        <div className="px-4 py-3 border-t border-slate-200 dark:border-slate-800 shrink-0">
          <button
            type="button"
            onClick={handleOpenSettings}
            data-testid="memory-open-settings-btn"
            className="w-full min-h-[44px] inline-flex items-center justify-center gap-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/70 hover:bg-slate-100 dark:hover:bg-slate-800 text-sm font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
          >
            <Icon name="settings" size={18} />
            <span>
              {activeTab === 'decisions' ? 'Open decision settings' : 'Open full memory settings'}
            </span>
          </button>
        </div>
      </div>
    </div>
  )
}
