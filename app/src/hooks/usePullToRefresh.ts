import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { TouchEvent as ReactTouchEvent, UIEvent as ReactUIEvent } from 'react'

/** How far (px) the list must be pulled down before letting go refreshes it. */
export const PULL_TO_REFRESH_THRESHOLD_PX = 64
/** The pull indicator stops growing past this distance (px). */
export const PULL_TO_REFRESH_MAX_PX = 128

/** Fired on window when the phone shell asks the open page to reload its data. */
export const PAGE_REFRESH_EVENT = 'myos:page-refresh'

interface PageRefreshDetail {
  waitFor: (work: Promise<unknown>) => void
}

function isEditable(el: Element | null): el is HTMLElement {
  if (!(el instanceof HTMLElement)) return false
  return el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable
}

/**
 * Hides the iPhone keyboard when someone scrolls back up through messages by
 * taking focus off the text box. Returns true when something was blurred.
 */
export function blurActiveInputOnScrollUp(): boolean {
  if (typeof document === 'undefined') return false
  const active = document.activeElement
  if (!isEditable(active)) return false
  active.blur()
  return true
}

/**
 * Asks whichever page is open to reload. Pages opt in with usePageRefresh.
 * Resolves after every page that answered has finished (errors are ignored
 * here; each page shows its own).
 */
export async function requestPageRefresh(): Promise<void> {
  if (typeof window === 'undefined') return
  const pending: Promise<unknown>[] = []
  const detail: PageRefreshDetail = { waitFor: (work) => pending.push(work) }
  window.dispatchEvent(new CustomEvent<PageRefreshDetail>(PAGE_REFRESH_EVENT, { detail }))
  await Promise.allSettled(pending)
}

/** Lets a page reload its data when the phone shell's pull-to-refresh fires. */
export function usePageRefresh(reload: () => Promise<unknown> | unknown): void {
  const reloadRef = useRef(reload)
  reloadRef.current = reload
  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<PageRefreshDetail>).detail
      const result = Promise.resolve().then(() => reloadRef.current())
      detail?.waitFor(result)
    }
    window.addEventListener(PAGE_REFRESH_EVENT, handler)
    return () => window.removeEventListener(PAGE_REFRESH_EVENT, handler)
  }, [])
}

export interface UsePullToRefreshOptions {
  onRefresh: () => Promise<void> | void
  enabled?: boolean
  /** Blur the focused text box when the list scrolls upward. */
  dismissKeyboardOnScrollUp?: boolean
}

export interface PullToRefreshHandlers {
  onTouchStart: (e: ReactTouchEvent<HTMLElement>) => void
  onTouchMove: (e: ReactTouchEvent<HTMLElement>) => void
  onTouchEnd: () => void
  onTouchCancel: () => void
  onScroll: (e: ReactUIEvent<HTMLElement>) => void
}

function isAtTop(el: HTMLElement): boolean {
  if (el.scrollTop > 0) return false
  if (typeof window === 'undefined') return true
  const pageScroll = window.scrollY || document.documentElement?.scrollTop || 0
  return pageScroll <= 0
}

export function usePullToRefresh({
  onRefresh,
  enabled = true,
  dismissKeyboardOnScrollUp = false,
}: UsePullToRefreshOptions): {
  pullDistance: number
  refreshing: boolean
  handlers: PullToRefreshHandlers
} {
  const [pullDistance, setPullDistance] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  const startYRef = useRef<number | null>(null)
  const distanceRef = useRef(0)
  const refreshingRef = useRef(false)
  const lastScrollTopRef = useRef<number | null>(null)
  const mountedRef = useRef(true)
  const onRefreshRef = useRef(onRefresh)
  onRefreshRef.current = onRefresh

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const reset = useCallback(() => {
    startYRef.current = null
    distanceRef.current = 0
    setPullDistance(0)
  }, [])

  const onTouchStart = useCallback(
    (e: ReactTouchEvent<HTMLElement>) => {
      startYRef.current = null
      if (!enabled || refreshingRef.current || e.touches.length !== 1) return
      if (!isAtTop(e.currentTarget)) return
      startYRef.current = e.touches[0].clientY
    },
    [enabled],
  )

  const onTouchMove = useCallback((e: ReactTouchEvent<HTMLElement>) => {
    const startY = startYRef.current
    if (startY === null || e.touches.length !== 1) return
    if (!isAtTop(e.currentTarget)) {
      startYRef.current = null
      distanceRef.current = 0
      setPullDistance(0)
      return
    }
    const next = Math.min(Math.max(e.touches[0].clientY - startY, 0), PULL_TO_REFRESH_MAX_PX)
    if (next !== distanceRef.current) {
      distanceRef.current = next
      setPullDistance(next)
    }
  }, [])

  const onTouchEnd = useCallback(() => {
    const pulled = distanceRef.current
    reset()
    if (pulled < PULL_TO_REFRESH_THRESHOLD_PX || refreshingRef.current) return
    refreshingRef.current = true
    setRefreshing(true)
    let work: Promise<void>
    try {
      work = Promise.resolve(onRefreshRef.current())
    } catch (err) {
      work = Promise.reject(err)
    }
    work
      .catch(() => {
        // The page that refreshed shows its own error; the pull just ends.
      })
      .finally(() => {
        refreshingRef.current = false
        if (mountedRef.current) setRefreshing(false)
      })
  }, [reset])

  const onScroll = useCallback(
    (e: ReactUIEvent<HTMLElement>) => {
      const top = e.currentTarget.scrollTop
      const last = lastScrollTopRef.current
      lastScrollTopRef.current = top
      if (!dismissKeyboardOnScrollUp || last === null) return
      if (top < last) blurActiveInputOnScrollUp()
    },
    [dismissKeyboardOnScrollUp],
  )

  const handlers = useMemo(
    () => ({ onTouchStart, onTouchMove, onTouchEnd, onTouchCancel: reset, onScroll }),
    [onTouchStart, onTouchMove, onTouchEnd, reset, onScroll],
  )

  return { pullDistance, refreshing, handlers }
}
