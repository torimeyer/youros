import React, { useRef } from 'react'
import Icon from '../Icon'

export interface FilterTabItem {
  id: string
  label: string
  shortLabel?: string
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
  semantics?: 'filter' | 'tabs'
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
  semantics = 'filter',
  fullWidth = false,
  trailing,
  ariaLabel,
  testId,
  className = '',
}: FilterTabsProps) {
  const trayRef = useRef<HTMLDivElement>(null)
  const isTabMode = semantics === 'tabs'
  const hasMatchingActive = items.some((item) => item.id === activeId)

  function handleTabKeyDown(e: React.KeyboardEvent<HTMLButtonElement>, index: number) {
    if (!isTabMode || items.length === 0) return
    let targetIdx: number | null = null
    if (e.key === 'ArrowRight') {
      targetIdx = (index + 1) % items.length
    } else if (e.key === 'ArrowLeft') {
      targetIdx = (index - 1 + items.length) % items.length
    } else if (e.key === 'Home') {
      targetIdx = 0
    } else if (e.key === 'End') {
      targetIdx = items.length - 1
    }
    if (targetIdx === null) return
    e.preventDefault()
    const targetItem = items[targetIdx]
    onChange(targetItem.id)
    const tabButtons = trayRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')
    tabButtons?.[targetIdx]?.focus()
  }

  function renderLabel(item: FilterTabItem) {
    if (!item.shortLabel) {
      return <span>{item.label}</span>
    }
    return (
      <>
        <span className="sm:hidden">{item.shortLabel}</span>
        <span className="hidden sm:inline">{item.label}</span>
      </>
    )
  }

  const containerRole = isTabMode ? 'tablist' : ariaLabel ? 'group' : undefined
  const containerAriaLabel = isTabMode ? ariaLabel || 'Sections' : ariaLabel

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
          ref={trayRef}
          role={containerRole}
          aria-label={containerAriaLabel}
          className={trayClasses}
        >
          {items.map((item, idx) => {
            const isActive = activeId === item.id
            const isTabStop = hasMatchingActive ? isActive : idx === 0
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
                role={isTabMode ? 'tab' : undefined}
                aria-selected={isTabMode ? isActive : undefined}
                aria-pressed={isTabMode ? undefined : isActive}
                aria-label={item.shortLabel ? item.label : undefined}
                tabIndex={isTabMode ? (isTabStop ? 0 : -1) : undefined}
                data-testid={item.testId}
                onClick={() => onChange(item.id)}
                onKeyDown={isTabMode ? (e) => handleTabKeyDown(e, idx) : undefined}
                className={[
                  'inline-flex items-center justify-center gap-1.5 px-3 py-1.5 text-sm rounded-lg transition-colors whitespace-nowrap',
                  isTabMode ? 'min-h-[44px]' : '',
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
                {renderLabel(item)}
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
        ref={trayRef}
        role={containerRole}
        aria-label={containerAriaLabel}
        className={['flex flex-nowrap items-center gap-0.5 sm:gap-1 -mb-px overflow-x-auto min-w-0 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden', fullWidth ? 'w-full' : '']
          .filter(Boolean)
          .join(' ')}
      >
        {items.map((item, idx) => {
          const isActive = activeId === item.id
          const isTabStop = hasMatchingActive ? isActive : idx === 0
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
              role={isTabMode ? 'tab' : undefined}
              aria-selected={isTabMode ? isActive : undefined}
              aria-pressed={isTabMode ? undefined : isActive}
              aria-label={item.shortLabel ? item.label : undefined}
              tabIndex={isTabMode ? (isTabStop ? 0 : -1) : undefined}
              data-testid={item.testId}
              onClick={() => onChange(item.id)}
              onKeyDown={isTabMode ? (e) => handleTabKeyDown(e, idx) : undefined}
              className={[
                'inline-flex items-center justify-center gap-1 sm:gap-1.5 px-2.5 sm:px-4 py-2.5 text-sm transition-colors border-b-2 whitespace-nowrap shrink-0',
                isTabMode ? 'min-h-[44px]' : '',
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
              {renderLabel(item)}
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
