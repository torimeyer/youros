import { demoStorageGuard } from '../../lib/demoMode'
import React, { useState } from 'react'
import { Link } from 'react-router-dom'

export interface PageExplainerProps {
  title?: string
  description: React.ReactNode
  chatHint?: string
  secondaryText?: React.ReactNode
  learnMoreLabel?: string
  learnMoreTo?: string
  dismissKey?: string
  variant?: 'subtle' | 'card'
  testId?: string
  className?: string
}

function readDismissed(key?: string): boolean {
  if (!key) return false
  try {
    return demoStorageGuard.readLocalStorage(key) === '1'
  } catch {
    return false
  }
}

export default function PageExplainer({
  title,
  description,
  chatHint,
  secondaryText,
  learnMoreLabel = 'Learn more',
  learnMoreTo,
  dismissKey,
  variant = 'subtle',
  testId,
  className = '',
}: PageExplainerProps) {
  const [dismissed, setDismissed] = useState<boolean>(() => readDismissed(dismissKey))

  if (dismissed) {
    return null
  }

  const handleDismiss = () => {
    setDismissed(true)
    if (dismissKey) {
      try {
        demoStorageGuard.writeLocalStorage(dismissKey, '1')
      } catch {
        // Ignore storage write failures in restricted environments.
      }
    }
  }

  const variantClasses =
    variant === 'card'
      ? 'p-3 sm:p-4 shadow-sm'
      : 'px-3 py-2 sm:px-4 sm:py-3'

  const containerClasses = [
    'relative rounded-xl bg-slate-100 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 text-xs sm:text-sm text-slate-600 dark:text-slate-400',
    variantClasses,
    className,
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <div data-testid={testId} className={containerClasses}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          {title && (
            <h2 className="text-sm font-semibold text-slate-900 dark:text-white mb-1">
              {title}
            </h2>
          )}
          <div className="leading-relaxed">{description}</div>
          {chatHint && (
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              {chatHint}
            </p>
          )}
          {secondaryText && (
            <p className="mt-1.5 text-xs text-slate-500 dark:text-slate-400">
              {secondaryText}
            </p>
          )}
          {learnMoreTo && (
            <Link
              to={learnMoreTo}
              className="inline-flex items-center gap-1 mt-2 text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline"
            >
              {learnMoreLabel}
            </Link>
          )}
        </div>
        {dismissKey && (
          <button
            type="button"
            onClick={handleDismiss}
            aria-label="Dismiss"
            className="shrink-0 inline-flex items-center justify-center w-6 h-6 rounded-md text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors"
          >
            <span aria-hidden="true" className="text-base leading-none">&times;</span>
          </button>
        )}
      </div>
    </div>
  )
}
