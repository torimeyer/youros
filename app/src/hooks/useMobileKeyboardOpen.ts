import { useEffect, useState } from 'react'

const LG_BREAKPOINT = 1024
const KEYBOARD_HEIGHT_DROP_PX = 150

function isMobileKeyboardCurrentlyOpen(): boolean {
  if (typeof window === 'undefined') return false
  if (window.innerWidth >= LG_BREAKPOINT) return false
  const vv = window.visualViewport
  if (!vv) return false
  return window.innerHeight - vv.height > KEYBOARD_HEIGHT_DROP_PX
}

/**
 * Returns true when a mobile virtual keyboard appears to be open
 * (visualViewport shrinks significantly on viewports narrower than 1024px).
 * Safely returns false on desktop and in environments without visualViewport.
 */
export function useMobileKeyboardOpen(): boolean {
  const [open, setOpen] = useState<boolean>(isMobileKeyboardCurrentlyOpen)

  useEffect(() => {
    if (typeof window === 'undefined') return
    const vv = window.visualViewport
    const update = () => setOpen(isMobileKeyboardCurrentlyOpen())
    update()

    window.addEventListener('resize', update)
    vv?.addEventListener('resize', update)
    return () => {
      window.removeEventListener('resize', update)
      vv?.removeEventListener('resize', update)
    }
  }, [])

  return open
}
