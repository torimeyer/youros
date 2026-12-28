import { useRef, useState, type KeyboardEvent, type PointerEvent, type TextareaHTMLAttributes } from 'react'

interface ResizableTextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  /** Smallest height in pixels the box can be dragged to. */
  minHeight?: number
}

const KEYBOARD_STEP = 24

/**
 * A text box with a full-width bar underneath to drag it taller or shorter.
 * The browser's own corner grip is a few pixels wide and hides behind the
 * scrollbar, so people do not find it.
 */
export function ResizableTextarea({ minHeight = 96, className = '', style, ...props }: ResizableTextareaProps) {
  const boxRef = useRef<HTMLTextAreaElement>(null)
  const drag = useRef<{ startY: number; startHeight: number } | null>(null)
  const [height, setHeight] = useState<number | null>(null)

  const resizeTo = (next: number) => setHeight(Math.max(minHeight, Math.round(next)))

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.currentTarget.setPointerCapture?.(e.pointerId)
    drag.current = { startY: e.clientY, startHeight: boxRef.current?.offsetHeight ?? minHeight }
  }
  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    if (drag.current) resizeTo(drag.current.startHeight + e.clientY - drag.current.startY)
  }
  const endDrag = () => {
    drag.current = null
  }
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
    e.preventDefault()
    const current = boxRef.current?.offsetHeight ?? minHeight
    resizeTo(current + (e.key === 'ArrowDown' ? KEYBOARD_STEP : -KEYBOARD_STEP))
  }

  return (
    <div>
      <textarea
        ref={boxRef}
        {...props}
        className={`block resize-none ${className}`}
        style={{ ...style, minHeight, ...(height === null ? {} : { height }) }}
      />
      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label="Drag to resize the text box"
        title="Drag to resize"
        tabIndex={0}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onKeyDown={onKeyDown}
        className="group flex h-4 cursor-ns-resize touch-none items-center justify-center rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
      >
        <span className="h-1 w-12 rounded-full bg-slate-300 transition-colors group-hover:bg-blue-500 dark:bg-slate-600 dark:group-hover:bg-blue-400" />
      </div>
    </div>
  )
}
