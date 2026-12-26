import { useEffect, useRef } from 'react'
import { subscribeSharedSocket } from '../lib/sharedSocket'
import { reportError } from '../lib/reportError'

export interface LiveFeedOptions<THttp> {
  /** Shared WebSocket path (for example '/api/ws/notifications'). */
  wsPath: string
  /** Poll interval in milliseconds while WebSocket fallback is active. */
  pollMs: number
  /** Delay before the first fallback poll fires after mount or disconnect (default 0). */
  fallbackDelayMs?: number
  /** Start the fallback timer immediately on mount before WebSocket opens (default false). */
  pollOnMount?: boolean
  /** Double retry delay from 1s up to 60s when fallback polls fail (default false). */
  exponentialBackoff?: boolean
  /** Label passed to reportError on fallback errors (omit to silence errors). */
  errorLabel?: string
  /** Update store connection state when the shared WebSocket opens or closes. */
  onConnectionChange: (connected: boolean) => void
  /**
   * Handle a parsed WebSocket message.
   * Return true when the frame carried live state (such as snapshot or delta)
   * so the transport generation counter advances and invalidates any older
   * in-flight HTTP fallback request; return false for keepalive pings.
   */
  onFrame: (frame: unknown) => boolean
  /** Fetch one HTTP fallback snapshot using the provided AbortSignal. */
  fetchFallback: (signal: AbortSignal) => Promise<THttp>
  /** Apply a successful HTTP fallback payload to the store. */
  onFallbackData: (data: THttp) => void
}

function isDocumentHidden(): boolean {
  return typeof document !== 'undefined' && Boolean(document.hidden)
}

/**
 * Shared WebSocket subscription with visibility-aware HTTP fallback polling
 * and a monotonic transport generation guard so an in-flight fallback HTTP
 * request that started before a WebSocket snapshot arrived can never overwrite
 * newer WebSocket state even if the socket later drops before HTTP completes.
 */
export function useLiveFeed<THttp>(options: LiveFeedOptions<THttp>): void {
  const optionsRef = useRef(options)
  optionsRef.current = options
  const wsPath = options.wsPath

  useEffect(() => {
    let fallbackTimer: ReturnType<typeof setTimeout> | null = null
    let pollTimer: ReturnType<typeof setTimeout> | null = null
    let controller: AbortController | null = null
    let cancelled = false
    let wsUp = false
    let backoff = 0
    let transportGen = 0

    const stopPolling = () => {
      if (fallbackTimer !== null) {
        clearTimeout(fallbackTimer)
        fallbackTimer = null
      }
      if (pollTimer !== null) {
        clearTimeout(pollTimer)
        pollTimer = null
      }
      if (controller !== null) {
        controller.abort()
        controller = null
      }
    }

    const tick = async () => {
      pollTimer = null
      if (cancelled || wsUp || isDocumentHidden()) return
      const tickGen = transportGen
      const currentController = new AbortController()
      controller = currentController
      try {
        const data = await optionsRef.current.fetchFallback(currentController.signal)
        if (controller === currentController) controller = null
        if (cancelled || wsUp || tickGen !== transportGen) return
        optionsRef.current.onFallbackData(data)
        backoff = 0
      } catch (e: unknown) {
        if (controller === currentController) controller = null
        if (e instanceof Error && e.name === 'AbortError') return
        if (cancelled || tickGen !== transportGen) return
        if (optionsRef.current.errorLabel) {
          reportError(optionsRef.current.errorLabel, e)
        }
        if (optionsRef.current.exponentialBackoff) {
          backoff = backoff === 0 ? 1000 : Math.min(backoff * 2, 60_000)
        }
      }
      if (
        !cancelled &&
        !wsUp &&
        !isDocumentHidden() &&
        tickGen === transportGen &&
        pollTimer === null &&
        fallbackTimer === null
      ) {
        const nextDelay =
          optionsRef.current.exponentialBackoff && backoff > 0
            ? backoff
            : optionsRef.current.pollMs
        pollTimer = setTimeout(() => {
          pollTimer = null
          void tick()
        }, nextDelay)
      }
    }

    const scheduleFallback = () => {
      if (cancelled || wsUp || isDocumentHidden()) return
      if (fallbackTimer !== null || pollTimer !== null || controller !== null) return
      const delayMs = optionsRef.current.fallbackDelayMs ?? 0
      if (delayMs > 0) {
        const scheduledGen = transportGen
        fallbackTimer = setTimeout(() => {
          fallbackTimer = null
          if (
            cancelled ||
            wsUp ||
            isDocumentHidden() ||
            pollTimer !== null ||
            scheduledGen !== transportGen
          ) {
            return
          }
          void tick()
        }, delayMs)
      } else {
        void tick()
      }
    }

    const unsubscribe = subscribeSharedSocket(wsPath, {
      onOpen: () => {
        transportGen += 1
        wsUp = true
        backoff = 0
        optionsRef.current.onConnectionChange(true)
        stopPolling()
      },
      onMessage: (msg) => {
        if (optionsRef.current.onFrame(msg)) {
          transportGen += 1
        }
      },
      onClose: () => {
        transportGen += 1
        wsUp = false
        optionsRef.current.onConnectionChange(false)
        scheduleFallback()
      },
    })

    if (optionsRef.current.pollOnMount) {
      scheduleFallback()
    }

    const onVisibilityChange = () => {
      if (isDocumentHidden()) {
        stopPolling()
      } else if (!wsUp) {
        scheduleFallback()
      }
    }
    document.addEventListener('visibilitychange', onVisibilityChange)

    return () => {
      cancelled = true
      transportGen += 1
      document.removeEventListener('visibilitychange', onVisibilityChange)
      stopPolling()
      unsubscribe()
    }
  }, [wsPath])
}
