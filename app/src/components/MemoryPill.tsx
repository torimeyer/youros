import { useState, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../lib/api'
import { useAppStore } from '../stores/app'

interface MemoryCountResponse {
  bullet_count: number
  file_exists: boolean
}

export interface MemoryPillProps {
  onOpenDrawer?: () => void
  refreshKey?: number
  isOpen?: boolean
}

export default function MemoryPill({
  onOpenDrawer,
  refreshKey = 0,
  isOpen = false,
}: MemoryPillProps = {}) {
  const navigate = useNavigate()
  const [count, setCount] = useState<number | null>(null)

  useEffect(() => {
    let cancelled = false
    api.get<MemoryCountResponse>('/memory/count')
      .then((d) => {
        if (!cancelled) setCount(d.bullet_count)
      })
      .catch(() => {
        if (!cancelled) setCount(null)
      })
    return () => {
      cancelled = true
    }
  }, [refreshKey])

  if (count === null || count === 0) return null

  const handleClick = () => {
    if (onOpenDrawer) {
      onOpenDrawer()
      return
    }
    useAppStore.getState().setChatOpen(false)
    navigate('/settings#memory')
  }

  return (
    <button
      type="button"
      onClick={handleClick}
      aria-expanded={isOpen}
      aria-label={`What yourOS remembers: ${count} items`}
      title="Things I remember about you. Click to edit."
      data-testid="memory-pill"
      className="shrink-0 inline-flex items-center gap-1 min-h-[44px] lg:min-h-0 px-2.5 py-1 rounded-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-xs text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700 hover:text-slate-900 dark:hover:text-white hover:border-slate-400 dark:hover:border-slate-500 transition-colors cursor-pointer"
    >
      🧠 {count} remembered
    </button>
  )
}
