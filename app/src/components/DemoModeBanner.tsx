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
      className={`w-full border-b border-amber-200 dark:border-amber-800/70 bg-amber-50/95 dark:bg-amber-950/90 text-amber-900 dark:text-amber-100 pl-[env(safe-area-inset-left,0px)] pr-[env(safe-area-inset-right,0px)] ${className}`}
    >
      <div className="mx-auto flex max-w-5xl items-center justify-center gap-2 px-3 py-1.5 text-xs font-medium">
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
