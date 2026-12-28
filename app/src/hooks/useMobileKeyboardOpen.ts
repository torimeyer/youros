import { useEffect, useState } from 'react'
import { initNativeKeyboard } from '../lib/nativeBridge'
import { isNativeIos } from '../lib/serverOrigin'

const LG_BREAKPOINT = 1024
const KEYBOARD_HEIGHT_DROP_PX = 150

type NativeHeightListener = (height: number) => void
const nativeHeightListeners = new Set<NativeHeightListener>()
let nativeKeyboardHeight = 0
let nativeKeyboardCleanup: (() => void) | null = null

function subscribeNativeKeyboard(listener: NativeHeightListener): () => void {
  if (nativeHeightListeners.size === 0) {
    nativeKeyboardCleanup = initNativeKeyboard((height) => {
      nativeKeyboardHeight = height > 0 ? height : 0
      for (const cb of nativeHeightListeners) {
        cb(nativeKeyboardHeight)
      }
    })
  }
  nativeHeightListeners.add(listener)
  listener(nativeKeyboardHeight)

  return () => {
    nativeHeightListeners.delete(listener)
    if (nativeHeightListeners.size === 0) {
      nativeKeyboardCleanup?.()
      nativeKeyboardCleanup = null
      nativeKeyboardHeight = 0
      if (typeof document !== 'undefined') {
        document.documentElement.style.removeProperty('--keyboard-height')
      }
    }
  }
}

function isMobileKeyboardCurrentlyOpen(): boolean {
  if (typeof window === 'undefined') return false
  if (isNativeIos()) {
    return nativeKeyboardHeight > 0
  }
  if (window.innerWidth >= LG_BREAKPOINT) return false
  const vv = window.visualViewport
  if (!vv) return false
  return window.innerHeight - vv.height > KEYBOARD_HEIGHT_DROP_PX
}

/**
 * Returns true when a virtual keyboard appears to be open.
 * On native iOS (both iPhone and iPad), subscribes to Capacitor Keyboard
 * events via initNativeKeyboard and sets --keyboard-height on :root.
 * On web, checks visualViewport shrinkage on viewports narrower than 1024px.
 */
export function useMobileKeyboardOpen(): boolean {
  const [open, setOpen] = useState<boolean>(isMobileKeyboardCurrentlyOpen)

  useEffect(() => {
    if (typeof window === 'undefined') return

    if (isNativeIos()) {
      return subscribeNativeKeyboard((height) => {
        setOpen(height > 0)
      })
    }

    const vv = window.visualViewport
    const update = () => setOpen(isMobileKeyboardCurrentlyOpen())
    update()

    window.addEventListener('resize', update)
    window.addEventListener('orientationchange', update)
    vv?.addEventListener('resize', update)
    return () => {
      window.removeEventListener('resize', update)
      window.removeEventListener('orientationchange', update)
      vv?.removeEventListener('resize', update)
    }
  }, [])

  return open
}
