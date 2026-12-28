import { exitDemoMode } from '../lib/demoMode'

export interface DemoModeBannerProps {
  onPairMac?: () => void
  className?: string
}

export function DemoModeBanner({ onPairMac, className = '' }: DemoModeBannerProps) {
  const handlePair = () => {
    exitDemoMode()
    onPairMac?.()
  }

  return (
    <div
      role="status"
      data-testid="demo-mode-banner"
      className={`fixed top-[calc(env(safe-area-inset-top,0px)+0.35rem)] left-1/2 -translate-x-1/2 z-[70] max-w-[calc(100vw-1rem)] shadow-lg rounded-full border border-amber-300 dark:border-amber-700/80 bg-amber-50/95 dark:bg-amber-950/95 backdrop-blur-md text-amber-900 dark:text-amber-100 ${className}`}
    >
      <div className="flex items-center justify-center gap-2 px-3 py-1 text-xs font-medium whitespace-nowrap">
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
          className="inline-flex min-h-[28px] items-center rounded-full bg-amber-600 px-2.5 py-0.5 text-xs font-semibold text-white transition-colors hover:bg-amber-700 dark:bg-amber-500 dark:text-slate-950 dark:hover:bg-amber-400 cursor-pointer"
        >
          Pair your Mac
        </button>
      </div>
    </div>
  )
}

export default DemoModeBanner
