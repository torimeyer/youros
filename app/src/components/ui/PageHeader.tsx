import React from 'react'
import Icon from '../Icon'

export interface BreadcrumbItem {
  label: string
  href?: string
}

export interface PageHeaderProps {
  title: string
  subtitle?: string
  primaryAction?: React.ReactNode
  secondaryActions?: React.ReactNode
  overflowMenu?: React.ReactNode
  breadcrumb?: BreadcrumbItem[]
  badge?: React.ReactNode
  icon?: string
  inlineContent?: React.ReactNode
  subtitleTestId?: string
  className?: string
}

export default function PageHeader({
  title,
  subtitle,
  primaryAction,
  secondaryActions,
  overflowMenu,
  breadcrumb,
  badge,
  icon,
  inlineContent,
  subtitleTestId,
  className = '',
}: PageHeaderProps) {
  return (
    <div data-testid="page-header" className={['mb-3 sm:mb-5', className].filter(Boolean).join(' ')}>
      {breadcrumb && breadcrumb.length > 0 && (
        <nav className="flex items-center gap-1 mb-1.5 text-sm text-slate-500">
          {breadcrumb.map((item, idx) => (
            <React.Fragment key={idx}>
              {idx > 0 && <span>/</span>}
              {item.href ? (
                <a href={item.href} className="hover:text-slate-700 dark:hover:text-slate-300 transition-colors">
                  {item.label}
                </a>
              ) : (
                <span>{item.label}</span>
              )}
            </React.Fragment>
          ))}
        </nav>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2.5 sm:gap-4">
        <div className="flex flex-col gap-1 min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            {icon && (
              <span aria-hidden="true" className="inline-flex shrink-0 text-slate-700 dark:text-slate-300">
                <Icon name={icon} size={22} />
              </span>
            )}
            <h1 className="text-xl sm:text-2xl font-bold text-slate-900 dark:text-white">{title}</h1>
            {badge}
            {inlineContent}
          </div>
          {subtitle && (
            <p
              data-testid={subtitleTestId}
              className="text-sm text-slate-600 dark:text-slate-400"
            >
              {subtitle}
            </p>
          )}
        </div>
        {(secondaryActions || primaryAction || overflowMenu) && (
          <div className="flex items-center gap-2 shrink-0">
            {secondaryActions}
            {primaryAction}
            {overflowMenu}
          </div>
        )}
      </div>
    </div>
  )
}
