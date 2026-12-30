/**
 * TemplateCard: one agent template. Every template can be used right away and
 * starred to keep it at the top. Ones the person made can also be deleted.
 */

import { useState } from 'react'
import Icon from './Icon'

export interface TemplateCapabilities {
  writes_to: string
  cannot_touch: string
  budget: string
  time_limit: string
  sandbox: string
}

export interface TemplateCardProps {
  name: string
  description: string
  icon: string
  aliases?: string[]
  source?: 'builtin' | 'marketplace' | 'custom' | string
  /** Shown first, with a filled star. */
  favorited?: boolean
  onToggleFavorite?: () => void
  onAction?: () => void
  actionLabel?: string
  /** Only for templates the person made. Asks once more before deleting. */
  onDelete?: () => void
  capabilities?: TemplateCapabilities | null
  parseError?: string | null
  testId?: string
}

export default function TemplateCard({
  name,
  description,
  icon,
  aliases = [],
  source = 'builtin',
  favorited = false,
  onToggleFavorite,
  onAction,
  actionLabel = 'Use',
  onDelete,
  capabilities,
  parseError,
  testId,
}: TemplateCardProps) {
  const [capHover, setCapHover] = useState(false)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const cardId = testId ?? `template-card-${name}`

  const accentColor =
    source === 'builtin'
      ? 'text-blue-600 dark:text-blue-400'
      : source === 'custom'
        ? 'text-purple-600 dark:text-purple-400'
        : 'text-slate-600 dark:text-slate-400'

  const hasParseError = parseError != null
  const showBadge = source === 'custom'

  return (
    <div
      className={`bg-white/40 dark:bg-slate-900/40 border rounded-xl p-5 flex flex-col gap-2 hover:border-slate-200 dark:hover:border-slate-700 transition-colors ${favorited ? 'border-amber-500/40' : 'border-slate-200 dark:border-slate-800'}`}
      data-testid={cardId}
    >
      {/* Top row: icon, body, action */}
      <div className="flex items-start gap-3">
        {/* Icon */}
        <div className="shrink-0 w-12 h-12 rounded-lg bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 flex items-center justify-center">
          <Icon name={icon} className={accentColor} size={24} />
        </div>

        {/* Body */}
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-1.5 flex-wrap">
            <p className="text-slate-900 dark:text-white font-semibold text-lg truncate" title={name}>{name}</p>
            {aliases.map((a) => (
              <span
                key={a}
                className="text-[10px] px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-700 text-slate-600 dark:text-slate-400 font-mono"
                data-testid={`alias-chip-${a}`}
              >
                alias: {a}
              </span>
            ))}
            {showBadge && (
              <span className="text-[11px] px-1.5 py-0.5 rounded bg-purple-100 text-purple-700 dark:bg-purple-500/20 dark:text-purple-300">
                yours
              </span>
            )}
          </div>
          <div className="flex items-center gap-1 mt-0.5">
            <p
              className="text-slate-600 dark:text-slate-400 text-xs line-clamp-2 flex-1 min-w-0"
              title={description}
            >
              {description}
            </p>
            {/* Capabilities info icon: only shown when capabilities are present and no parse error */}
            {!hasParseError && capabilities && source !== 'builtin' && (
              <div className="relative shrink-0">
                <button
                  type="button"
                  className="text-slate-600 hover:text-slate-600 dark:hover:text-slate-400 transition-colors focus:outline-none"
                  aria-label={`Capabilities for ${name}`}
                  data-testid={`template-caps-info-${name}`}
                  onMouseEnter={() => setCapHover(true)}
                  onMouseLeave={() => setCapHover(false)}
                  onFocus={() => setCapHover(true)}
                  onBlur={() => setCapHover(false)}
                >
                  <Icon name="info" size={13} />
                </button>
                {capHover && (
                  <div
                    className="absolute right-0 bottom-full mb-1 z-10 w-52 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg p-2 shadow-lg pointer-events-none"
                    data-testid={`template-capabilities-${name}`}
                  >
                    <p className="text-[10px] text-slate-600 dark:text-slate-400 space-y-0.5">
                      <span className="block" title={`Writes to: ${capabilities.writes_to}`}>✎ {capabilities.writes_to}</span>
                      <span className="block" title={`Budget: ${capabilities.budget}`}>⌛ {capabilities.budget}</span>
                      <span className="block" title={`Time limit: ${capabilities.time_limit}`}>🕒 {capabilities.time_limit}</span>
                      <span className="block" title={`Sandbox: ${capabilities.sandbox}`}>🔒 {capabilities.sandbox}</span>
                    </p>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Action */}
        <div className="shrink-0 flex flex-col gap-1 items-end">
          {onAction && !hasParseError && (
            <button
              onClick={onAction}
              className="bg-pink-500 hover:bg-pink-600 text-white rounded-lg px-4 py-2 text-sm transition-colors"
              data-testid={`${cardId}-action`}
            >
              {actionLabel}
            </button>
          )}
          <div className="flex items-center gap-1">
            {onDelete && (
              <button
                type="button"
                onClick={() => (confirmingDelete ? onDelete() : setConfirmingDelete(true))}
                onBlur={() => setConfirmingDelete(false)}
                className={`inline-flex h-8 pointer-coarse:h-11 items-center justify-center rounded-lg px-2 text-xs font-medium transition-colors cursor-pointer ${
                  confirmingDelete
                    ? 'bg-red-600 text-white hover:bg-red-700'
                    : 'text-slate-500 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-red-600 dark:hover:text-red-400'
                }`}
                aria-label={confirmingDelete ? `Really delete ${name}` : `Delete ${name}`}
                title={confirmingDelete ? 'Press again to delete it for good' : 'Delete this template'}
                data-testid={`${cardId}-delete`}
              >
                {confirmingDelete ? 'Delete?' : <Icon name="delete" size={18} />}
              </button>
            )}
            {onToggleFavorite && (
              <button
                type="button"
                onClick={onToggleFavorite}
                aria-pressed={favorited}
                aria-label={favorited ? `Remove ${name} from favorites` : `Add ${name} to favorites`}
                title={favorited ? 'Remove from favorites' : 'Add to favorites'}
                data-testid={`${cardId}-star`}
                className={`inline-flex h-8 w-8 pointer-coarse:h-11 pointer-coarse:w-11 items-center justify-center rounded-lg transition-colors cursor-pointer hover:bg-slate-100 dark:hover:bg-slate-800 ${
                  favorited ? 'text-amber-500 dark:text-amber-400' : 'text-slate-400 dark:text-slate-500 hover:text-amber-500'
                }`}
              >
                <Icon name="star" size={20} className={favorited ? 'filled' : ''} />
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Parse error panel (replaces capabilities) */}
      {hasParseError && (
        <div
          className="pt-2 border-t border-slate-200 dark:border-slate-700/50"
          data-testid={`template-capabilities-error-${name}`}
        >
          <p className="text-xs text-amber-600 dark:text-amber-400">
            Could not read capabilities for this template. Fix the .agent file.
          </p>
          <button
            type="button"
            disabled
            data-testid={`template-spawn-${name}`}
            className="w-full mt-2 py-1.5 bg-slate-100 dark:bg-slate-800 text-slate-500 rounded-lg text-xs cursor-not-allowed"
          >
            Spawn
          </button>
        </div>
      )}
    </div>
  )
}
