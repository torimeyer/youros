interface BrandMarkProps {
  /** 'bare' renders the 3 threads alone (ideal inside dark or light sidebars);
   *  'tile' wraps them in the rounded navy app-icon frame (ideal on entry/About screens). */
  variant?: 'bare' | 'tile'
  className?: string
}

export default function BrandMark({ variant = 'bare', className = 'w-6 h-6' }: BrandMarkProps) {
  if (variant === 'tile') {
    return (
      <svg
        viewBox="0 0 100 100"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        className={className}
        aria-hidden="true"
      >
        <rect x="6" y="6" width="88" height="88" rx="22" fill="#0e1320" stroke="#334155" strokeWidth="3" />
        <path d="M22 30H42C51 30 55 44 65 44H78" stroke="#ec4899" strokeWidth="8" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M22 50H78" stroke="#8b5cf6" strokeWidth="8" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M22 70H42C51 70 55 56 65 56H78" stroke="#3b82f6" strokeWidth="8" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    )
  }

  return (
    <svg
      viewBox="14 20 72 60"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      <path d="M22 30H42C51 30 55 44 65 44H78" stroke="#ec4899" strokeWidth="8.5" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M22 50H78" stroke="#8b5cf6" strokeWidth="8.5" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M22 70H42C51 70 55 56 65 56H78" stroke="#3b82f6" strokeWidth="8.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}
