import { useEffect, useState } from 'react'
import Icon from './Icon'
import { apiFetch, remoteCsrfHeaders } from '../lib/remoteCsrf'

export interface TrustSignResult {
  signed: boolean
  humanfile_valid?: boolean
  trust?: {
    ostk_available?: boolean
    humanfile_valid?: boolean
    humanfile_warning?: string | null
  }
  message?: string
  manual_command?: string
  requires_tty?: boolean
}

interface TrustPreviewResponse {
  exists: boolean
  path: string | null
  content: string
  diff: string
  has_diff: boolean
  diff_source?: string
  trust?: {
    ostk_available?: boolean
    humanfile_valid?: boolean
    humanfile_warning?: string | null
  }
  manual_command?: string
}

export interface TrustSignModalProps {
  open: boolean
  onClose: () => void
  onSigned?: (result: TrustSignResult) => void
  onFailed?: (failure: { message: string; manualCommand: string }) => void
  warning?: string | null
}

const DEFAULT_MANUAL_COMMAND = 'ostk trust sign --humanfile'

export default function TrustSignModal({
  open,
  onClose,
  onSigned,
  onFailed,
  warning,
}: TrustSignModalProps) {
  const [preview, setPreview] = useState<TrustPreviewResponse | null>(null)
  const [loadingPreview, setLoadingPreview] = useState(false)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [showFullFile, setShowFullFile] = useState(false)
  const [signing, setSigning] = useState(false)
  const [signError, setSignError] = useState<{ message: string; manualCommand: string } | null>(null)

  useEffect(() => {
    if (!open) return
    let cancelled = false
    setLoadingPreview(true)
    setPreviewError(null)
    setSignError(null)
    setShowFullFile(false)

    const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
    doFetch('/api/secrets/trust-preview', { method: 'GET' })
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`)
        }
        return (await res.json()) as TrustPreviewResponse
      })
      .then((data) => {
        if (cancelled) return
        setPreview(data)
      })
      .catch(() => {
        if (cancelled) return
        setPreview(null)
        setPreviewError(
          'Could not load the HUMANFILE diff preview. Inspect HUMANFILE in your terminal before signing if you are unsure what changed.',
        )
      })
      .finally(() => {
        if (!cancelled) setLoadingPreview(false)
      })

    return () => {
      cancelled = true
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !signing) {
        onClose()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, signing, onClose])

  if (!open) return null

  const activeWarning = warning || preview?.trust?.humanfile_warning || null

  const handleConfirmSign = async () => {
    setSigning(true)
    setSignError(null)
    try {
      const doFetch = typeof apiFetch === 'function' ? apiFetch : fetch
      const res = await doFetch('/api/secrets/trust-sign', {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-YourOS-Confirm': '1',
          ...remoteCsrfHeaders(),
        },
        body: JSON.stringify({ confirm: true }),
      })

      let data: (TrustSignResult & { detail?: string }) | null = null
      try {
        data = (await res.json()) as TrustSignResult & { detail?: string }
      } catch {
        data = null
      }

      if (res.ok && data?.signed) {
        onSigned?.(data)
        onClose()
        return
      }

      const failure = {
        message:
          data?.message ||
          data?.detail ||
          'Could not sign HUMANFILE automatically. Enter your passphrase in a terminal.',
        manualCommand: data?.manual_command || preview?.manual_command || DEFAULT_MANUAL_COMMAND,
      }
      setSignError(failure)
      onFailed?.(failure)
    } catch {
      const failure = {
        message: 'Could not reach the backend to sign HUMANFILE. Run the command below in your terminal.',
        manualCommand: preview?.manual_command || DEFAULT_MANUAL_COMMAND,
      }
      setSignError(failure)
      onFailed?.(failure)
    } finally {
      setSigning(false)
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="trust-sign-modal-title"
      data-testid="trust-sign-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget && !signing) onClose()
      }}
    >
      <div
        className="w-full max-w-2xl rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-2xl overflow-hidden text-left"
      >
        <div className="flex items-start justify-between gap-3 border-b border-slate-200 dark:border-slate-800 px-5 py-4">
          <div className="flex items-start gap-2.5">
            <Icon name="verified_user" size={20} className="text-amber-500 shrink-0 mt-0.5" />
            <div>
              <h3
                id="trust-sign-modal-title"
                className="text-sm font-semibold text-slate-900 dark:text-slate-100"
              >
                Review and re-sign HUMANFILE
              </h3>
              <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-400">
                Signing tells ostk that you approve these HUMANFILE rules and re-enables verified secret injection.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={signing}
            onClick={onClose}
            aria-label="Close trust sign dialog"
            className="rounded-md p-1 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-50"
          >
            <Icon name="close" size={18} />
          </button>
        </div>

        <div className="px-5 py-4 space-y-3 max-h-[65vh] overflow-y-auto">
          {activeWarning && (
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
              {activeWarning}
            </div>
          )}

          <div data-testid="trust-sign-preview">
            {loadingPreview ? (
              <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 px-3 py-6 text-center text-xs text-slate-500">
                Loading HUMANFILE changes...
              </div>
            ) : previewError ? (
              <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-700 dark:text-amber-300">
                {previewError}
              </div>
            ) : preview && preview.exists ? (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-medium text-slate-700 dark:text-slate-300">
                    {preview.has_diff && !showFullFile
                      ? 'Changes since last commit'
                      : 'Current HUMANFILE contents'}
                    {preview.path ? (
                      <span className="ml-1.5 font-mono text-[11px] text-slate-500 dark:text-slate-400">
                        ({preview.path})
                      </span>
                    ) : null}
                  </span>
                  {preview.has_diff && preview.content ? (
                    <button
                      type="button"
                      onClick={() => setShowFullFile((prev) => !prev)}
                      className="text-[11px] font-medium text-blue-600 dark:text-blue-400 hover:underline"
                    >
                      {showFullFile ? 'Show diff only' : 'Show full file'}
                    </button>
                  ) : null}
                </div>

                {preview.has_diff && !showFullFile ? (
                  <pre
                    data-testid="trust-sign-diff"
                    className="max-h-64 overflow-auto rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-950 text-slate-100 p-3 font-mono text-[11px] leading-relaxed whitespace-pre-wrap"
                  >
                    {preview.diff}
                  </pre>
                ) : (
                  <div className="space-y-1.5">
                    {!preview.has_diff && (
                      <p className="text-[11px] text-slate-500 dark:text-slate-400">
                        No uncommitted git diff was found, so the full current HUMANFILE is shown below for review.
                      </p>
                    )}
                    <pre
                      data-testid="trust-sign-content"
                      className="max-h-64 overflow-auto rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-950 text-slate-100 p-3 font-mono text-[11px] leading-relaxed whitespace-pre-wrap"
                    >
                      {preview.content}
                    </pre>
                  </div>
                )}
              </div>
            ) : (
              <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 px-3 py-3 text-xs text-slate-600 dark:text-slate-400">
                No local HUMANFILE was found to preview. Confirming will run{' '}
                <code className="font-mono">{DEFAULT_MANUAL_COMMAND}</code> in the active repository.
              </div>
            )}
          </div>

          {signError && (
            <div
              data-testid="trust-sign-modal-error"
              className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs space-y-1.5"
            >
              <p className="text-amber-700 dark:text-amber-300">{signError.message}</p>
              <code className="block rounded bg-slate-950/80 px-2.5 py-1.5 font-mono text-[11px] text-amber-200">
                {signError.manualCommand}
              </code>
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-slate-200 dark:border-slate-800 px-5 py-3.5 bg-slate-50/70 dark:bg-slate-950/40">
          <button
            type="button"
            disabled={signing}
            onClick={onClose}
            data-testid="trust-sign-cancel"
            className="rounded-lg border border-slate-300 dark:border-slate-700 px-3.5 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-50 transition-colors"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={signing}
            onClick={handleConfirmSign}
            data-testid="trust-sign-confirm"
            style={{ backgroundColor: 'var(--color-accent)' }}
            className="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-medium text-white hover:opacity-90 disabled:opacity-60 transition-opacity"
          >
            <Icon name="key" size={14} />
            {signing ? 'Signing...' : 'Confirm and sign HUMANFILE'}
          </button>
        </div>
      </div>
    </div>
  )
}
