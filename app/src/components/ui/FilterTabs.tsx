import React from 'react'
import Icon from '../Icon'

export interface FilterTabItem {
  id: string
  label: string
  count?: number
  icon?: string
  testId?: string
}

export interface FilterTabsProps {
  items: FilterTabItem[]
  activeId: string
  onChange: (id: string) => void
  variant?: 'underline' | 'pills'
  accent?: 'default' | 'blue'
  fullWidth?: boolean
  trailing?: React.ReactNode
  ariaLabel?: string
  testId?: string
  className?: string
}

export default function FilterTabs({
  items,
  activeId,
  onChange,
  variant = 'underline',
  accent = 'default',
  fullWidth = false,
  trailing,
  ariaLabel,
  testId,
  className = '',
}: FilterTabsProps) {
  if (variant === 'pills') {
    const trayClasses = [
      'inline-flex items-center gap-1 bg-slate-100/90 dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800 rounded-xl p-1',
      fullWidth ? 'w-full flex' : '',
    ]
      .filter(Boolean)
      .join(' ')

    return (
      <div
        data-testid={testId}
        className={['flex flex-wrap items-center justify-between gap-3', className].filter(Boolean).join(' ')}
      >
        <div
          role={ariaLabel ? 'group' : undefined}
          aria-label={ariaLabel}
          className={trayClasses}
        >
          {items.map((item) => {
            const isActive = activeId === item.id
            const activeClasses =
              accent === 'blue'
                ? 'bg-blue-600 text-white shadow-sm font-medium'
                : 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-medium'
            const inactiveClasses =
              'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
            const countClasses =
              isActive && accent === 'blue'
                ? 'bg-blue-500/40 text-white'
                : 'bg-slate-200/80 dark:bg-slate-700/80 text-slate-700 dark:text-slate-300'

            return (
              <button
                key={item.id}
                type="button"
                aria-pressed={isActive}
                data-testid={item.testId}
                onClick={() => onChange(item.id)}
                className={[
                  'inline-flex items-center justify-center gap-1.5 px-3 py-1.5 text-sm rounded-lg transition-colors whitespace-nowrap',
                  fullWidth ? 'flex-1' : '',
                  isActive ? activeClasses : inactiveClasses,
                ]
                  .filter(Boolean)
                  .join(' ')}
              >
                {item.icon && (
                  <span aria-hidden="true" className="inline-flex shrink-0">
                    <Icon name={item.icon} size={16} />
                  </span>
                )}
                <span>{item.label}</span>
                {item.count !== undefined && (
                  <span className={`px-1.5 py-0.5 text-xs rounded-full tabular-nums ${countClasses}`}>
                    {item.count}
                  </span>
                )}
              </button>
            )
          })}
        </div>
        {trailing && (
          <div className="flex items-center gap-2 shrink-0">{trailing}</div>
        )}
      </div>
    )
  }

  return (
    <div
      data-testid={testId}
      className={['flex items-center justify-between gap-4 border-b border-slate-200 dark:border-slate-800', className]
        .filter(Boolean)
        .join(' ')}
    >
      <div
        role={ariaLabel ? 'group' : undefined}
        aria-label={ariaLabel}
        className={['flex items-center gap-1 overflow-x-auto', fullWidth ? 'w-full' : '']
          .filter(Boolean)
          .join(' ')}
      >
        {items.map((item) => {
          const isActive = activeId === item.id
          const stateClasses = isActive
            ? 'border-blue-500 text-blue-600 dark:text-blue-400 font-medium'
            : 'border-transparent text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:border-slate-300 dark:hover:border-slate-600'
          const countClasses = isActive
            ? 'bg-blue-100 dark:bg-blue-900/50 text-blue-700 dark:text-blue-300'
            : 'bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400'

          return (
            <button
              key={item.id}
              type="button"
              aria-pressed={isActive}
              data-testid={item.testId}
              onClick={() => onChange(item.id)}
              className={[
                'inline-flex items-center justify-center gap-1.5 px-4 py-2.5 text-sm transition-colors border-b-2 -mb-px whitespace-nowrap',
                fullWidth ? 'flex-1' : '',
                stateClasses,
              ]
                .filter(Boolean)
                .join(' ')}
            >
              {item.icon && (
                <span aria-hidden="true" className="inline-flex shrink-0">
                  <Icon name={item.icon} size={16} />
                </span>
              )}
              <span>{item.label}</span>
              {item.count !== undefined && (
                <span className={`px-1.5 py-0.5 text-xs rounded-full tabular-nums ${countClasses}`}>
                  {item.count}
                </span>
              )}
            </button>
          )
        })}
      </div>
      {trailing && (
        <div className="flex items-center gap-2 shrink-0 pb-1">{trailing}</div>
      )}
    </div>
  )
}
