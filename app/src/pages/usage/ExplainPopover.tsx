import { useEffect, useRef, useState, type CSSProperties } from 'react'
import Icon from '../../components/Icon'
import { api } from '../../lib/api'
import type { ExplainPayload, UsageScope } from './types'

function formatExplainValue(v: unknown): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'number') return v.toLocaleString('en-US')
  if (typeof v === 'string') return v
  if (typeof v === 'object') {
    return Object.entries(v as Record<string, unknown>)
      .map(
        ([k, val]) =>
          `${k.replace(/_/g, ' ')}: ${typeof val === 'number' ? val.toLocaleString('en-US') : String(val)}`
      )
      .join(', ')
  }
  return String(v)
}

export interface ExplainPopoverProps {
  metric: string
  period: string
  scope?: UsageScope | string
  label: string
}

/**
 * Accessible explanation dialog for Usage metrics.
 *
 * Uses a <div> wrapper (never expects a <p> parent) so <div role="dialog">
 * produces zero React DOM nesting warnings, guarantees a >= 44x44px hit area
 * on its trigger button, and bounds dialog width/height with overflow-y-auto
 * so landscape 844x390 and narrow < 356px phones scroll cleanly.
 */
export function ExplainPopover({ metric, period, scope, label }: ExplainPopoverProps) {
  const [open, setOpen] = useState(false)
  const [payload, setPayload] = useState<ExplainPayload | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [position, setPosition] = useState<'above' | 'below' | 'viewport'>('above')
  const triggerRef = useRef<HTMLButtonElement>(null)
  const popoverRef = useRef<HTMLDivElement>(null)
  const fetchKeyRef = useRef<string | null>(null)
  const requestIdRef = useRef(0)

  const resolvedScope = scope ?? 'all'

  useEffect(() => {
    if (!open) return
    const key = `${metric}:${period}:${resolvedScope}`
    const myRequestId = ++requestIdRef.current
    if (fetchKeyRef.current !== key) {
      setPayload(null)
      setLoading(true)
      setError(null)
    }
    fetchKeyRef.current = key

    const query = scope
      ? `/costs/explain/${encodeURIComponent(metric)}?period=${encodeURIComponent(period)}&scope=${encodeURIComponent(String(scope))}`
      : `/costs/explain/${encodeURIComponent(metric)}?period=${encodeURIComponent(period)}`

    api
      .get<ExplainPayload>(query)
      .then((res) => {
        if (requestIdRef.current !== myRequestId) return
        setPayload(res)
        setLoading(false)
      })
      .catch((e: unknown) => {
        if (requestIdRef.current !== myRequestId) return
        setError(e instanceof Error ? e.message : 'Could not load explanation')
        setLoading(false)
      })
  }, [open, metric, period, scope, resolvedScope])

  useEffect(() => {
    if (!open || !triggerRef.current) return
    const rect = triggerRef.current.getBoundingClientRect()
    const vh = window.innerHeight || 800
    const spaceAbove = rect.top
    const spaceBelow = vh - rect.bottom
    const EXPLAIN_POPOVER_HEIGHT = 420

    if (spaceAbove >= EXPLAIN_POPOVER_HEIGHT) {
      setPosition('above')
    } else if (spaceBelow >= EXPLAIN_POPOVER_HEIGHT) {
      setPosition('below')
    } else if (spaceBelow >= 240 || spaceAbove >= 240) {
      setPosition(spaceBelow >= spaceAbove ? 'below' : 'above')
    } else {
      // Short landscape viewport (e.g. 844x390 where neither side has 240px):
      // pin within the viewport [8, vh - 8] so maxHeight (~374px) scrolls cleanly.
      setPosition('viewport')
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        setOpen(false)
        triggerRef.current?.focus()
      }
    }
    function onMouseDown(e: MouseEvent) {
      const t = e.target as Node
      if (
        popoverRef.current &&
        !popoverRef.current.contains(t) &&
        triggerRef.current &&
        !triggerRef.current.contains(t)
      ) {
        setOpen(false)
      }
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onMouseDown)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('mousedown', onMouseDown)
    }
  }, [open])

  const popoverStyle: CSSProperties = triggerRef.current
    ? (() => {
        const r = triggerRef.current.getBoundingClientRect()
        const vw = window.innerWidth > 16 ? window.innerWidth : 356
        const vh = window.innerHeight > 32 ? window.innerHeight : 800
        const width = Math.min(340, vw - 16)
        const left = Math.max(8, Math.min(vw - width - 8, r.left + r.width / 2 - width / 2))

        if (position === 'viewport') {
          return {
            top: 8,
            left,
            width,
            maxHeight: Math.max(120, vh - 16),
          }
        }
        if (position === 'above') {
          const bottom = Math.max(8, Math.min(vh - r.top + 8, vh - 128))
          return {
            bottom,
            left,
            width,
            maxHeight: Math.max(120, vh - bottom - 8),
          }
        }
        const top = Math.max(8, Math.min(r.bottom + 8, vh - 128))
        return {
          top,
          left,
          width,
          maxHeight: Math.max(120, vh - top - 8),
        }
      })()
    : {
        width: Math.min(340, (typeof window !== 'undefined' && window.innerWidth > 16 ? window.innerWidth : 356) - 16),
      }

  return (
    <div className="relative inline-flex items-center ml-1">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label={`Show how ${label} is calculated`}
        className="min-w-[44px] min-h-[44px] -m-2.5 inline-flex items-center justify-center cursor-help rounded-full hover:bg-slate-200/60 dark:hover:bg-slate-800/70 focus:outline-none focus:ring-2 focus:ring-blue-500"
        data-testid={`explain-trigger-${metric}`}
      >
        <Icon
          name="help_outline"
          size={15}
          className="text-slate-500 hover:text-slate-700 dark:text-slate-400 dark:hover:text-slate-200 transition-colors"
        />
      </button>
      {open && (
        <div
          ref={popoverRef}
          role="dialog"
          aria-label={`How ${label} is calculated`}
          className="fixed z-[9999] overflow-y-auto px-4 py-3 text-sm text-slate-800 dark:text-slate-200 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-xl shadow-xl"
          style={popoverStyle}
          data-testid={`explain-popover-${metric}`}
        >
          <div className="flex items-start justify-between mb-2 gap-2">
            <div className="font-semibold text-slate-900 dark:text-white">{label}</div>
            <button
              type="button"
              onClick={() => {
                setOpen(false)
                triggerRef.current?.focus()
              }}
              aria-label="Close"
              className="min-w-[44px] min-h-[44px] -my-2.5 -mr-2.5 inline-flex items-center justify-center text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500"
            >
              <Icon name="close" size={16} />
            </button>
          </div>
          {loading && <div className="text-xs text-slate-600 dark:text-slate-400">Loading the math.</div>}
          {error && <div className="text-xs text-red-700 dark:text-red-300">{error}</div>}
          {payload && (
            <div className="space-y-2">
              <div>
                <div className="text-xs text-slate-600 dark:text-slate-400 uppercase tracking-wide">Formula</div>
                <div className="text-xs text-slate-800 dark:text-slate-200 leading-relaxed">{payload.formula}</div>
              </div>
              <div>
                <div className="text-xs text-slate-600 dark:text-slate-400 uppercase tracking-wide">Result</div>
                <div
                  className="text-lg font-bold text-blue-700 dark:text-blue-300"
                  data-testid={`explain-result-${metric}`}
                >
                  {payload.result_label}
                </div>
              </div>
              <div>
                <div className="text-xs text-slate-600 dark:text-slate-400 uppercase tracking-wide">
                  {payload.denominator ? 'Numerator' : 'Count'}
                </div>
                <div className="text-xs text-slate-800 dark:text-slate-200">
                  <span className="font-medium">{formatExplainValue(payload.numerator.value)}</span>
                  <span className="text-slate-600 dark:text-slate-400"> ({payload.numerator.label})</span>
                </div>
                <div className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">Source: {payload.numerator.source}</div>
              </div>
              {payload.denominator && (
                <div>
                  <div className="text-xs text-slate-600 dark:text-slate-400 uppercase tracking-wide">Denominator</div>
                  <div className="text-xs text-slate-800 dark:text-slate-200">
                    <span className="font-medium">{formatExplainValue(payload.denominator.value)}</span>
                    <span className="text-slate-600 dark:text-slate-400"> ({payload.denominator.label})</span>
                  </div>
                  <div className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">Source: {payload.denominator.source}</div>
                </div>
              )}
              <div>
                <div className="text-xs text-slate-600 dark:text-slate-400 uppercase tracking-wide">Window</div>
                <div className="text-xs text-slate-800 dark:text-slate-200">{payload.window}</div>
              </div>
              {payload.note && (
                <div className="pt-2 border-t border-slate-200 dark:border-slate-700">
                  <div className="text-xs text-slate-600 dark:text-slate-400 italic leading-relaxed">
                    {payload.note}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/** Accessible hover/focus info tooltip with >= 44x44px tap area. */
export function InfoTooltip({ text }: { text: string }) {
  const [visible, setVisible] = useState(false)
  const [position, setPosition] = useState<'above' | 'below'>('above')
  const triggerRef = useRef<HTMLButtonElement>(null)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  function show() {
    if (triggerRef.current) {
      const rect = triggerRef.current.getBoundingClientRect()
      const spaceAbove = rect.top
      const spaceBelow = (window.innerHeight || 800) - rect.bottom
      const INFO_TOOLTIP_HEIGHT = 80
      if (spaceAbove >= INFO_TOOLTIP_HEIGHT) {
        setPosition('above')
      } else if (spaceBelow >= INFO_TOOLTIP_HEIGHT) {
        setPosition('below')
      } else {
        setPosition(spaceBelow > spaceAbove ? 'below' : 'above')
      }
    }
    timerRef.current = setTimeout(() => setVisible(true), 150)
  }

  function hide() {
    if (timerRef.current) clearTimeout(timerRef.current)
    setVisible(false)
  }

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current)
    }
  }, [])

  const tooltipStyle: CSSProperties = triggerRef.current
    ? (() => {
        const r = triggerRef.current.getBoundingClientRect()
        const vw = window.innerWidth > 16 ? window.innerWidth : 356
        const vh = window.innerHeight > 32 ? window.innerHeight : 800
        const width = Math.min(224, vw - 16)
        const left = Math.max(8, Math.min(vw - width - 8, r.left + r.width / 2 - width / 2))
        if (position === 'above') {
          const bottom = Math.min(vh - r.top + 8, vh - 8)
          return { bottom, left, width }
        }
        const top = Math.max(8, r.bottom + 8)
        return { top, left, width }
      })()
    : {}

  return (
    <div className="relative inline-flex items-center ml-1">
      <button
        ref={triggerRef}
        type="button"
        className="min-w-[44px] min-h-[44px] -m-2.5 inline-flex items-center justify-center cursor-help rounded-full hover:bg-slate-200/60 dark:hover:bg-slate-800/70 focus:outline-none focus:ring-2 focus:ring-blue-500"
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
        aria-label={text}
      >
        <Icon
          name="help_outline"
          size={15}
          className="text-slate-500 hover:text-slate-700 dark:text-slate-400 dark:hover:text-slate-200 transition-colors"
        />
      </button>
      {visible && (
        <div
          role="tooltip"
          style={tooltipStyle}
          className="fixed z-[9999] px-3 py-2 text-xs leading-relaxed text-slate-800 dark:text-slate-200 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg shadow-lg pointer-events-none"
        >
          {text}
        </div>
      )}
    </div>
  )
}

export default ExplainPopover
