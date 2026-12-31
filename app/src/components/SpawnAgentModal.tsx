import { useState } from 'react'
import { buildSpec } from '../lib/spawn'
import type { ReadinessCheck } from './NeedsClarityChip'

type Model = 'claude' | 'gemini'

interface SpawnAgentModalProps {
  path: string
  title: string
  checks?: ReadinessCheck[]
  onClose: () => void
  onSpawned?: (agents: string[]) => void
}

export function SpawnAgentModal({ path, title, checks, onClose, onSpawned }: SpawnAgentModalProps) {
  const [model, setModel] = useState<Model>('claude')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSpawn() {
    setLoading(true)
    setError(null)
    try {
      const result = await buildSpec(path, undefined, model)
      if (result.status === 'ok' && (result.needs_check || result.already_building)) {
        setError(result.message)
        setLoading(false)
      } else if (result.status === 'ok') {
        onSpawned?.(result.agents)
        onClose()
      } else if (result.status === 'conflict') {
        setError('Lock conflict: another agent is already working on this spec.')
        setLoading(false)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Spawn failed')
      setLoading(false)
    }
  }

  const confirmLabel = loading ? 'Spawning…' : `Spawn ${model === 'claude' ? 'Claude' : 'Gemini'} agent`

  return (
    <div
      data-testid="spawn-agent-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60"
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl p-6 max-w-md w-full mx-4 shadow-xl">
        <h2 className="text-slate-900 dark:text-white text-lg font-semibold mb-1">Spawn agent</h2>
        <p className="text-slate-600 dark:text-slate-400 text-sm mb-4">{title}</p>

        <div className="flex gap-4 mb-4">
          <label className="flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300 cursor-pointer">
            <input
              type="radio"
              name="spawn-model"
              value="claude"
              checked={model === 'claude'}
              onChange={() => setModel('claude')}
              className="accent-violet-500"
            />
            Claude
          </label>
          <label className="flex items-center gap-2 text-sm text-slate-700 dark:text-slate-300 cursor-pointer">
            <input
              type="radio"
              name="spawn-model"
              value="gemini"
              checked={model === 'gemini'}
              onChange={() => setModel('gemini')}
              className="accent-violet-500"
            />
            Gemini
          </label>
        </div>

        {checks && checks.filter((c) => c.passed).length > 0 && (
          <div className="mb-4 space-y-1">
            {checks
              .filter((c) => c.passed)
              .slice(0, 3)
              .map((c) => (
                <div key={c.name} className="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-400">
                  <span className="text-green-600 dark:text-green-400">✓</span>
                  {c.detail}
                </div>
              ))}
          </div>
        )}

        {error && <p className="text-red-600 dark:text-red-400 text-sm mb-3">{error}</p>}

        <div className="flex gap-3 justify-end">
          <button
            data-testid="cancel-spawn-btn"
            onClick={onClose}
            className="px-4 py-2 text-sm text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white rounded-lg border border-slate-200 dark:border-slate-700 hover:border-slate-500 transition-colors"
          >
            Cancel
          </button>
          <button
            data-testid="spawn-agent-btn"
            onClick={handleSpawn}
            disabled={loading}
            className="px-4 py-2 text-sm bg-violet-600 hover:bg-violet-500 text-white rounded-lg disabled:opacity-50 transition-colors"
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}
