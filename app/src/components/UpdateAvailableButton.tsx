import { useState, useRef, useEffect } from 'react'
import Icon from './Icon'
import { useUpgradeStatus } from '../hooks/useUpgradeStatus'
import { openExternalUrl } from '../lib/nativeBridge'

const DEFAULT_RELEASES_URL = 'https://github.com/torimeyer/youros/releases'

function formatVersionLabel(raw?: string): string | null {
  if (!raw || raw === 'unknown') return null
  const clean = raw.trim().replace(/^v/, '')
  return clean ? `v${clean}` : null
}

interface UpdateAvailableButtonProps {
  variant: 'topbar' | 'sidebar'
}

export default function UpdateAvailableButton({ variant }: UpdateAvailableButtonProps) {
  const {
    status,
    yourosBehind,
    ostkBehind,
    commitsBehind,
    hasUpdate,
    updating,
    updateResult,
    updateError,
    runUpdate,
    clearFeedback,
  } = useUpgradeStatus()
  const [open, setOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const handleClickOutside = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [open])

  if (!hasUpdate && !updateResult) {
    return null
  }

  const isDesktopMode = status?.youros?.mode === 'desktop'
  const yourosLatest = formatVersionLabel(status?.youros?.latest)
  const yourosCurrent = formatVersionLabel(status?.youros?.current)
  const downloadUrl =
    status?.youros?.download_url || status?.youros?.release_url || DEFAULT_RELEASES_URL

  const yourosSummary = isDesktopMode
    ? yourosLatest && yourosCurrent
      ? `yourOS: ${yourosLatest} available (you have ${yourosCurrent})`
      : yourosLatest
        ? `yourOS: ${yourosLatest} available`
        : 'yourOS update ready'
    : commitsBehind > 0
      ? `yourOS: ${commitsBehind} new ${commitsBehind === 1 ? 'update' : 'updates'} ready`
      : 'yourOS update ready'

  const ostkLatest = formatVersionLabel(status?.ostk?.latest)
  const ostkSummary = ostkLatest ? `ostk: ${ostkLatest} available` : 'ostk update ready'

  const showDesktopDownload = isDesktopMode && yourosBehind
  const showRunUpdate = !updateResult && (isDesktopMode ? ostkBehind : yourosBehind || ostkBehind)
  const downloadLabel = showRunUpdate ? 'Download yourOS update' : 'Download update'
  const updateActionLabel = updating
    ? 'Updating...'
    : updateError
      ? 'Try again'
      : isDesktopMode || (!yourosBehind && ostkBehind)
        ? 'Update ostk'
        : 'Update now'

  const buttonTestId =
    variant === 'topbar' ? 'topbar-update-available-btn' : 'sidebar-update-available-btn'

  const popoverPosition =
    variant === 'topbar'
      ? 'fixed right-3 top-14 sm:absolute sm:right-0 sm:top-full sm:mt-2'
      : 'absolute left-0 bottom-full mb-2'

  return (
    <div ref={containerRef} className={variant === 'sidebar' ? 'relative w-full' : 'relative'}>
      {variant === 'topbar' ? (
        <button
          type="button"
          data-testid={buttonTestId}
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          aria-haspopup="dialog"
          aria-label="Update available"
          title="Update available"
          className="min-h-[36px] pointer-coarse:min-h-[44px] inline-flex items-center justify-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-full text-xs font-medium text-blue-700 dark:text-blue-200 bg-blue-50 dark:bg-blue-500/20 hover:bg-blue-100 dark:hover:bg-blue-500/30 border border-blue-200 dark:border-blue-500/40 transition-colors cursor-pointer"
        >
          <Icon name="upgrade" size={16} />
          <span className="sm:hidden">Update</span>
          <span className="hidden sm:inline">Update available</span>
        </button>
      ) : (
        <button
          type="button"
          data-testid={buttonTestId}
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          aria-haspopup="dialog"
          className="w-full pointer-coarse:min-h-[44px] flex items-center justify-between gap-2 px-3 py-2 rounded-lg text-xs font-medium text-blue-700 dark:text-blue-200 bg-blue-50 dark:bg-blue-500/15 hover:bg-blue-100 dark:hover:bg-blue-500/25 border border-blue-200 dark:border-blue-500/30 transition-colors cursor-pointer"
        >
          <span className="flex items-center gap-1.5 min-w-0 truncate">
            <Icon name="upgrade" size={16} className="shrink-0" />
            <span className="truncate">
              {updateResult && !hasUpdate
                ? updateResult.toLowerCase().includes('restart')
                  ? 'Restart to finish update'
                  : 'Update installed'
                : 'Update available'}
            </span>
          </span>
          <span className="w-2 h-2 rounded-full bg-blue-500 shrink-0" />
        </button>
      )}

      {open && (
        <div
          data-testid="update-available-popover"
          role="dialog"
          aria-label="Update available"
          className={`${popoverPosition} w-72 max-w-[calc(100vw-2rem)] rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-xl p-3.5 z-50`}
        >
          <div className="flex items-start justify-between gap-2 mb-2">
            <div className="flex items-center gap-2 min-w-0">
              <Icon name="upgrade" size={18} className="text-blue-600 dark:text-blue-400 shrink-0" />
              <h3 className="text-sm font-semibold text-slate-900 dark:text-white truncate">
                {updateResult && !hasUpdate ? 'Update installed' : 'Update available'}
              </h3>
            </div>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close update menu"
              className="inline-flex items-center justify-center pointer-coarse:min-w-[44px] pointer-coarse:min-h-[44px] text-slate-400 hover:text-slate-600 dark:hover:text-slate-200 transition-colors cursor-pointer"
            >
              <Icon name="close" size={16} />
            </button>
          </div>

          {hasUpdate && (
            <ul className="space-y-1 text-xs text-slate-600 dark:text-slate-300 mb-3">
              {yourosBehind && <li>{yourosSummary}</li>}
              {ostkBehind && <li>{ostkSummary}</li>}
            </ul>
          )}

          {updateResult && (
            <p
              data-testid="update-result-message"
              className="text-xs text-emerald-700 dark:text-emerald-300 bg-emerald-50 dark:bg-emerald-500/15 border border-emerald-200 dark:border-emerald-500/30 rounded-lg px-2.5 py-2 mb-3"
            >
              {updateResult}
            </p>
          )}

          {updateError && (
            <p
              data-testid="update-error-message"
              className="text-xs text-red-700 dark:text-red-300 bg-red-50 dark:bg-red-500/15 border border-red-200 dark:border-red-500/30 rounded-lg px-2.5 py-2 mb-3"
            >
              {updateError}
            </p>
          )}

          <div className="flex flex-col gap-2">
            {showDesktopDownload && (
              <button
                type="button"
                data-testid="download-update-btn"
                onClick={() => void openExternalUrl(downloadUrl)}
                className="w-full pointer-coarse:min-h-[44px] px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 hover:bg-blue-500 text-white transition-colors cursor-pointer"
              >
                {downloadLabel}
              </button>
            )}
            {showRunUpdate && (
              <button
                type="button"
                data-testid="update-now-btn"
                disabled={updating}
                onClick={() => void runUpdate()}
                className={`w-full pointer-coarse:min-h-[44px] px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50 ${
                  showDesktopDownload
                    ? 'bg-slate-100 dark:bg-slate-800 text-slate-800 dark:text-slate-100 hover:bg-slate-200 dark:hover:bg-slate-700 border border-slate-200 dark:border-slate-700'
                    : 'bg-blue-600 hover:bg-blue-500 text-white'
                }`}
              >
                {updateActionLabel}
              </button>
            )}
            {updateResult && !showRunUpdate && (
              <div className="flex justify-end">
                <button
                  type="button"
                  data-testid="update-dismiss-btn"
                  onClick={() => {
                    clearFeedback()
                    setOpen(false)
                  }}
                  className="pointer-coarse:min-h-[44px] px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer"
                >
                  Done
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
