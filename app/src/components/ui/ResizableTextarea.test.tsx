import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ResizableTextarea } from './ResizableTextarea'

function renderBox() {
  render(<ResizableTextarea aria-label="Notes" defaultValue="hello" minHeight={80} />)
  const box = screen.getByLabelText('Notes') as HTMLTextAreaElement
  Object.defineProperty(box, 'offsetHeight', { configurable: true, get: () => parseFloat(box.style.height) || 100 })
  return { box, handle: screen.getByRole('separator', { name: /resize/i }) }
}

describe('ResizableTextarea', () => {
  it('grows and shrinks as the bar is dragged, but never below its minimum', () => {
    const { box, handle } = renderBox()

    fireEvent.pointerDown(handle, { clientY: 100, pointerId: 1 })
    fireEvent.pointerMove(handle, { clientY: 260, pointerId: 1 })
    expect(box.style.height).toBe('260px')

    fireEvent.pointerMove(handle, { clientY: -500, pointerId: 1 })
    expect(box.style.height).toBe('80px')

    fireEvent.pointerUp(handle, { pointerId: 1 })
    fireEvent.pointerMove(handle, { clientY: 400, pointerId: 1 })
    expect(box.style.height).toBe('80px')
  })

  it('can be resized from the keyboard', () => {
    const { box, handle } = renderBox()
    fireEvent.keyDown(handle, { key: 'ArrowDown' })
    expect(box.style.height).toBe('124px')
    fireEvent.keyDown(handle, { key: 'ArrowUp' })
    expect(box.style.height).toBe('100px')
  })
})
