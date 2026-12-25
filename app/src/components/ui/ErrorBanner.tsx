import Button from './Button'

export interface ErrorBannerProps {
  message: string
  action?: {
    label: string
    onClick: () => void
  }
  testId?: string
  actionAriaLabel?: string
}

export default function ErrorBanner({
  message,
  action,
  testId = 'error-banner',
  actionAriaLabel,
}: ErrorBannerProps) {
  return (
    <div
      data-testid={testId}
      className="p-4 bg-red-50 dark:bg-red-500/10 border border-red-200 dark:border-red-500/30 rounded-xl text-red-700 dark:text-red-400 text-sm flex items-start justify-between gap-4"
    >
      <span>{message}</span>
      {action && (
        <Button
          variant="ghost"
          size="sm"
          onClick={action.onClick}
          aria-label={actionAriaLabel}
          className="text-red-700 dark:text-red-400 hover:text-red-800 dark:hover:text-red-300 hover:bg-red-100 dark:hover:bg-red-500/10 shrink-0"
        >
          {action.label}
        </Button>
      )}
    </div>
  )
}
