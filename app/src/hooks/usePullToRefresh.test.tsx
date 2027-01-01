import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import {
  PULL_TO_REFRESH_THRESHOLD_PX,
  blurActiveInputOnScrollUp,
  usePullToRefresh,
} from './usePullToRefresh'

function PullHarness({
  onRefresh,
  dismissKeyboardOnScrollUp = true,
}: {
  onRefresh: () => Promise<void> | void
  dismissKeyboardOnScrollUp?: boolean
}) {
  const { pullDistance, refreshing, handlers } = usePullToRefresh({
    onRefresh,
    dismissKeyboardOnScrollUp,
  })

  return (
    <div>
      <div data-testid="pull-distance">{pullDistance}</div>
      <div data-testid="refreshing">{String(refreshing)}</div>
      <textarea data-testid="composer-input" defaultValue="Draft reply" />
      <div
        data-testid="scroll-container"
        style={{ height: 300, overflowY: 'auto' }}
        {...handlers}
      >
        <div data-testid="list-body">Items</div>
      </div>
    </div>
  )
}

describe('usePullToRefresh', () => {
  it('pulls from top (scrollTop <= 0) and refreshes when downward pull reaches >= 64px', async () => {
    expect(PULL_TO_REFRESH_THRESHOLD_PX).toBe(64)

    let resolveRefresh: (() => void) | null = null
    const onRefresh = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveRefresh = resolve
        }),
    )

    render(<PullHarness onRefresh={onRefresh} />)
    const container = screen.getByTestId('scroll-container')
    Object.defineProperty(container, 'scrollTop', { value: 0, writable: true, configurable: true })

    // Short pull (< 64px) resets without refreshing
    fireEvent.touchStart(container, { touches: [{ clientX: 180, clientY: 100 }] })
    fireEvent.touchMove(container, { touches: [{ clientX: 180, clientY: 150 }] })
    expect(Number(screen.getByTestId('pull-distance').textContent)).toBe(50)
    fireEvent.touchEnd(container, { changedTouches: [{ clientX: 180, clientY: 150 }] })
    expect(onRefresh).not.toHaveBeenCalled()
    expect(screen.getByTestId('pull-distance')).toHaveTextContent('0')

    // Full pull (>= 64px) triggers onRefresh and tracks refreshing state
    fireEvent.touchStart(container, { touches: [{ clientX: 180, clientY: 100 }] })
    fireEvent.touchMove(container, { touches: [{ clientX: 180, clientY: 172 }] })
    expect(Number(screen.getByTestId('pull-distance').textContent)).toBeGreaterThanOrEqual(64)
    fireEvent.touchEnd(container, { changedTouches: [{ clientX: 180, clientY: 172 }] })

    expect(onRefresh).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('refreshing')).toHaveTextContent('true')

    await act(async () => {
      resolveRefresh?.()
    })
    await waitFor(() => {
      expect(screen.getByTestId('refreshing')).toHaveTextContent('false')
    })
  })

  it('does not trigger pull-to-refresh when scrollTop > 0', () => {
    const onRefresh = vi.fn()
    render(<PullHarness onRefresh={onRefresh} />)
    const container = screen.getByTestId('scroll-container')
    Object.defineProperty(container, 'scrollTop', { value: 120, writable: true, configurable: true })

    fireEvent.touchStart(container, { touches: [{ clientX: 180, clientY: 100 }] })
    fireEvent.touchMove(container, { touches: [{ clientX: 180, clientY: 200 }] })
    fireEvent.touchEnd(container, { changedTouches: [{ clientX: 180, clientY: 200 }] })

    expect(onRefresh).not.toHaveBeenCalled()
    expect(screen.getByTestId('pull-distance')).toHaveTextContent('0')
  })

  it('blurs the focused input smoothly on upward message scroll to dismiss the iOS keyboard', () => {
    const onRefresh = vi.fn()
    render(<PullHarness onRefresh={onRefresh} dismissKeyboardOnScrollUp />)

    const composer = screen.getByTestId('composer-input') as HTMLTextAreaElement
    const container = screen.getByTestId('scroll-container')
    const blurSpy = vi.spyOn(composer, 'blur')

    composer.focus()
    expect(document.activeElement).toBe(composer)

    Object.defineProperty(container, 'scrollTop', { value: 300, writable: true, configurable: true })
    fireEvent.scroll(container)
    expect(blurSpy).not.toHaveBeenCalled()

    // Scroll upward toward earlier messages (scrollTop drops from 300 -> 260)
    Object.defineProperty(container, 'scrollTop', { value: 260, writable: true, configurable: true })
    fireEvent.scroll(container)
    expect(blurSpy).toHaveBeenCalledTimes(1)

    // Direct helper also returns true when blurring an active input and false when nothing editable is focused
    composer.focus()
    expect(blurActiveInputOnScrollUp()).toBe(true)
    composer.blur()
    expect(blurActiveInputOnScrollUp()).toBe(false)
  })
})
