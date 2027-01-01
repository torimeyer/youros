import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import {
  EDGE_SWIPE_MAX_START_X,
  EDGE_SWIPE_MIN_DELTA_X,
  EDGE_SWIPE_MAX_SLOPE,
  getPreviousMobileChatStep,
  useEdgeSwipe,
} from './useEdgeSwipe'

function EdgeSwipeHarness({
  onSwipeRight,
  enabled = true,
}: {
  onSwipeRight: () => void
  enabled?: boolean
}) {
  const handlers = useEdgeSwipe({ onSwipeRight, enabled })
  return (
    <div data-testid="swipe-surface" {...handlers}>
      <p data-testid="plain-content">Message text</p>
      <input data-testid="text-input" type="text" defaultValue="hello" />
      <input data-testid="range-slider" type="range" defaultValue="50" />
      <pre data-testid="code-block">
        <code>const x = 1</code>
      </pre>
      <div
        data-testid="horizontal-scroller"
        style={{ overflowX: 'auto' }}
      >
        Wide table
      </div>
    </div>
  )
}

describe('useEdgeSwipe', () => {
  it('exports the exact mobile edge-swipe gesture thresholds and step-back helper', () => {
    expect(EDGE_SWIPE_MAX_START_X).toBe(28)
    expect(EDGE_SWIPE_MIN_DELTA_X).toBe(56)
    expect(EDGE_SWIPE_MAX_SLOPE).toBe(0.6)

    expect(getPreviousMobileChatStep('task')).toBe('files')
    expect(getPreviousMobileChatStep('files')).toBe('chat')
    expect(getPreviousMobileChatStep('chat')).toBe('drawer')
  })

  it('triggers onSwipeRight for horizontal left-edge right-swipes (startX <= 28, deltaX >= 56, |deltaY| < |deltaX| * 0.6)', () => {
    const onSwipeRight = vi.fn()
    render(<EdgeSwipeHarness onSwipeRight={onSwipeRight} />)

    const content = screen.getByTestId('plain-content')
    fireEvent.touchStart(content, {
      touches: [{ clientX: 16, clientY: 220 }],
    })
    fireEvent.touchMove(content, {
      touches: [{ clientX: 84, clientY: 232 }],
    })
    fireEvent.touchEnd(content, {
      changedTouches: [{ clientX: 84, clientY: 232 }],
    })

    expect(onSwipeRight).toHaveBeenCalledTimes(1)
  })

  it('ignores non-edge starts, short swipes, and steep vertical swipes', () => {
    const onSwipeRight = vi.fn()
    render(<EdgeSwipeHarness onSwipeRight={onSwipeRight} />)
    const content = screen.getByTestId('plain-content')

    // Start too far from left edge (startX = 40 > 28)
    fireEvent.touchStart(content, { touches: [{ clientX: 40, clientY: 200 }] })
    fireEvent.touchEnd(content, { changedTouches: [{ clientX: 130, clientY: 205 }] })
    expect(onSwipeRight).not.toHaveBeenCalled()

    // Too short (deltaX = 50 < 56)
    fireEvent.touchStart(content, { touches: [{ clientX: 10, clientY: 200 }] })
    fireEvent.touchEnd(content, { changedTouches: [{ clientX: 60, clientY: 202 }] })
    expect(onSwipeRight).not.toHaveBeenCalled()

    // Too vertical (deltaX = 70, deltaY = 45 -> 45 >= 70 * 0.6 = 42)
    fireEvent.touchStart(content, { touches: [{ clientX: 10, clientY: 200 }] })
    fireEvent.touchEnd(content, { changedTouches: [{ clientX: 80, clientY: 245 }] })
    expect(onSwipeRight).not.toHaveBeenCalled()
  })

  it('ignores touches starting inside inputs, sliders, code blocks, and horizontal scrollers', () => {
    const onSwipeRight = vi.fn()
    render(<EdgeSwipeHarness onSwipeRight={onSwipeRight} />)

    const scroller = screen.getByTestId('horizontal-scroller')
    Object.defineProperty(scroller, 'scrollWidth', { value: 600, configurable: true })
    Object.defineProperty(scroller, 'clientWidth', { value: 300, configurable: true })

    for (const id of ['text-input', 'range-slider', 'code-block', 'horizontal-scroller']) {
      const target = screen.getByTestId(id)
      fireEvent.touchStart(target, { touches: [{ clientX: 12, clientY: 180 }] })
      fireEvent.touchMove(target, { touches: [{ clientX: 96, clientY: 182 }] })
      fireEvent.touchEnd(target, { changedTouches: [{ clientX: 96, clientY: 182 }] })
    }

    expect(onSwipeRight).not.toHaveBeenCalled()
  })
})
