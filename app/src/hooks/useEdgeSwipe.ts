import { useCallback, useMemo, useRef } from 'react'
import type { TouchEvent as ReactTouchEvent } from 'react'

/** A swipe only counts when the finger lands this close (px) to the left edge. */
export const EDGE_SWIPE_MAX_START_X = 28
/** The finger must travel at least this far (px) to the right. */
export const EDGE_SWIPE_MIN_DELTA_X = 56
/** Vertical drift must stay under this share of the horizontal travel. */
export const EDGE_SWIPE_MAX_SLOPE = 0.6

export type MobileChatStep = 'drawer' | 'chat' | 'files' | 'task'

/** One step back through the phone chat layers: task, then files, then chat, then the chat list. */
export function getPreviousMobileChatStep(step: MobileChatStep): MobileChatStep {
  switch (step) {
    case 'task':
      return 'files'
    case 'files':
      return 'chat'
    case 'chat':
    case 'drawer':
    default:
      return 'drawer'
  }
}

export interface UseEdgeSwipeOptions {
  onSwipeRight: () => void
  enabled?: boolean
}

export interface EdgeSwipeHandlers {
  onTouchStart: (e: ReactTouchEvent<HTMLElement>) => void
  onTouchMove: (e: ReactTouchEvent<HTMLElement>) => void
  onTouchEnd: (e: ReactTouchEvent<HTMLElement>) => void
  onTouchCancel: () => void
}

const EDITABLE_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT'])

function scrollsSideways(el: HTMLElement): boolean {
  if (el.scrollWidth <= el.clientWidth) return false
  const view = el.ownerDocument?.defaultView
  if (!view) return false
  const overflowX = view.getComputedStyle(el).overflowX
  return overflowX === 'auto' || overflowX === 'scroll'
}

/**
 * True when a touch starts somewhere that owns its own sideways gestures:
 * text fields, sliders, code blocks, or anything that scrolls sideways.
 */
export function isEdgeSwipeBlockedTarget(
  target: EventTarget | null,
  boundary: Element | null,
): boolean {
  let node = target instanceof Element ? target : null
  while (node) {
    if (node instanceof HTMLElement) {
      if (EDITABLE_TAGS.has(node.tagName) || node.isContentEditable) return true
      if (node.tagName === 'PRE' || node.tagName === 'CODE') return true
      if (node.getAttribute('role') === 'slider') return true
      if (node.dataset.noEdgeSwipe === 'true') return true
      if (scrollsSideways(node)) return true
    }
    if (node === boundary) break
    node = node.parentElement
  }
  return false
}

/**
 * Left-edge swipe to the right (the iPhone "go back" gesture). Spread the
 * returned handlers on the surface that should listen.
 */
export function useEdgeSwipe({ onSwipeRight, enabled = true }: UseEdgeSwipeOptions): EdgeSwipeHandlers {
  const startRef = useRef<{ x: number; y: number } | null>(null)
  const onSwipeRightRef = useRef(onSwipeRight)
  onSwipeRightRef.current = onSwipeRight

  const onTouchStart = useCallback(
    (e: ReactTouchEvent<HTMLElement>) => {
      startRef.current = null
      if (!enabled || e.touches.length !== 1) return
      const touch = e.touches[0]
      if (touch.clientX > EDGE_SWIPE_MAX_START_X) return
      if (isEdgeSwipeBlockedTarget(e.target, e.currentTarget)) return
      startRef.current = { x: touch.clientX, y: touch.clientY }
    },
    [enabled],
  )

  const onTouchMove = useCallback((e: ReactTouchEvent<HTMLElement>) => {
    const start = startRef.current
    if (!start || e.touches.length !== 1) return
    const touch = e.touches[0]
    const dx = touch.clientX - start.x
    const dy = touch.clientY - start.y
    // Once the finger heads left or clearly vertical, this is not a back swipe.
    if (dx < 0 || (Math.abs(dy) > 24 && Math.abs(dy) >= Math.abs(dx))) {
      startRef.current = null
    }
  }, [])

  const onTouchEnd = useCallback(
    (e: ReactTouchEvent<HTMLElement>) => {
      const start = startRef.current
      startRef.current = null
      if (!enabled || !start) return
      const touch = e.changedTouches[0]
      if (!touch) return
      const dx = touch.clientX - start.x
      const dy = touch.clientY - start.y
      if (dx < EDGE_SWIPE_MIN_DELTA_X) return
      if (Math.abs(dy) >= Math.abs(dx) * EDGE_SWIPE_MAX_SLOPE) return
      onSwipeRightRef.current()
    },
    [enabled],
  )

  const onTouchCancel = useCallback(() => {
    startRef.current = null
  }, [])

  return useMemo(
    () => ({ onTouchStart, onTouchMove, onTouchEnd, onTouchCancel }),
    [onTouchStart, onTouchMove, onTouchEnd, onTouchCancel],
  )
}
