import { useEffect } from 'react'
import { exitDemoMode } from '../lib/demoMode'

export interface DemoModeBannerProps {
  onPairMac?: () => void
  className?: string
}

export function DemoModeBanner({ onPairMac, className = '' }: DemoModeBannerProps) {
  useEffect(() => {
    if (typeof document === 'undefined') return
    document.documentElement.style.setProperty('--demo-banner-offset', '2rem')
    return () => {
      document.documentElement.style.removeProperty('--demo-banner-offset')
    }
  }, [])

  const handlePair = () => {
    exitDemoMode()
    onPairMac?.()
  }

  return (
    <div
      role="status"
      data-testid="demo-mode-banner"
      className={`fixed top-0 left-0 right-0 z-[70] h-[calc(2rem+env(safe-area-inset-top,0px))] pt-[env(safe-area-inset-top,0px)] bg-amber-50/95 dark:bg-amber-950/95 backdrop-blur-md border-b border-amber-200 dark:border-amber-800/70 text-amber-900 dark:text-amber-100 ${className}`}
    >
      <div className="flex h-8 items-center justify-center gap-2 px-3 text-xs font-medium whitespace-nowrap">
        <span className="inline-flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className="inline-block h-2 w-2 rounded-full bg-amber-500 dark:bg-amber-400"
          />
          <span>Demo Mode</span>
        </span>
        <span aria-hidden="true" className="text-amber-500/80 dark:text-amber-400/70">
          ·
        </span>
        <button
          type="button"
          data-testid="demo-mode-pair-button"
          onClick={handlePair}
          className="inline-flex min-h-[24px] items-center rounded-full bg-amber-600 px-2.5 py-0.5 text-xs font-semibold text-white transition-colors hover:bg-amber-700 dark:bg-amber-500 dark:text-slate-950 dark:hover:bg-amber-400 cursor-pointer"
        >
          Pair your computer
        </button>
      </div>
    </div>
  )
}

export default DemoModeBanner
