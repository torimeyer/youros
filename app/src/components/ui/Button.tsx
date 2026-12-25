import React from 'react'
import Icon from '../Icon'

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'danger' | 'ghost'
  size?: 'sm' | 'md' | 'lg'
  loading?: boolean
  fullWidth?: boolean
  icon?: string
  children?: React.ReactNode
}

const variantClasses: Record<NonNullable<ButtonProps['variant']>, string> = {
  primary: 'bg-blue-600 hover:bg-blue-500 text-white',
  secondary: 'bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 border border-slate-200 dark:border-slate-700',
  danger: 'bg-red-600 hover:bg-red-500 text-white',
  ghost: 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800',
}

const sizeClasses: Record<NonNullable<ButtonProps['size']>, string> = {
  sm: 'px-3 py-1.5 text-sm rounded-lg',
  md: 'px-4 py-2 text-sm rounded-lg',
  lg: 'px-4 py-3 text-base rounded-xl',
}

const iconSizes: Record<NonNullable<ButtonProps['size']>, number> = {
  sm: 16,
  md: 18,
  lg: 20,
}

export default function Button({
  variant = 'primary',
  size = 'md',
  loading = false,
  fullWidth = false,
  icon,
  disabled,
  className = '',
  children,
  ...rest
}: ButtonProps) {
  const classes = [
    'inline-flex items-center justify-center gap-2 font-medium transition-colors',
    variantClasses[variant],
    sizeClasses[size],
    'disabled:opacity-50 disabled:cursor-not-allowed',
    fullWidth ? 'w-full' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <button data-testid="button" className={classes} disabled={disabled || loading} {...rest}>
      {loading && (
        <span aria-hidden="true" className="inline-flex shrink-0">
          <Icon name="progress_activity" size={16} className="animate-spin" />
        </span>
      )}
      {!loading && icon && (
        <span aria-hidden="true" className="inline-flex shrink-0">
          <Icon name={icon} size={iconSizes[size]} className="shrink-0" />
        </span>
      )}
      {children}
    </button>
  )
}
