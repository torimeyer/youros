import { useState } from 'react'
import { Navigate } from 'react-router-dom'
import Icon from '../components/Icon'
import PageShell from '../components/PageShell'
import GameShell from '../components/breakroom/GameShell'
import HowToPlay from '../components/breakroom/HowToPlay'
import { GAMES, type GameDef } from '../components/breakroom/registry'
import { hasSeenHowTo, setNeverShowHowTo } from '../components/breakroom/storage'
import { isNativeIos } from '../lib/serverOrigin'

interface GameTheme {
  accentBar: string
  cornerGlow: string
  iconBadge: string
  cardHover: string
  playHover: string
}

const GAME_THEMES: Record<string, GameTheme> = {
  set: {
    accentBar: 'from-violet-500 to-fuchsia-500',
    cornerGlow: 'from-violet-500/12 via-violet-500/4 to-transparent dark:from-violet-400/15 dark:via-violet-400/5',
    iconBadge: 'bg-violet-50 text-violet-600 ring-violet-200/70 dark:bg-violet-500/15 dark:text-violet-300 dark:ring-violet-400/25',
    cardHover: 'hover:border-violet-300/80 hover:shadow-violet-500/10 dark:hover:border-violet-500/50',
    playHover: 'group-hover:text-violet-600 group-focus-visible:text-violet-600 dark:group-hover:text-violet-300 dark:group-focus-visible:text-violet-300',
  },
  solitaire: {
    accentBar: 'from-rose-500 to-pink-500',
    cornerGlow: 'from-rose-500/12 via-rose-500/4 to-transparent dark:from-rose-400/15 dark:via-rose-400/5',
    iconBadge: 'bg-rose-50 text-rose-600 ring-rose-200/70 dark:bg-rose-500/15 dark:text-rose-300 dark:ring-rose-400/25',
    cardHover: 'hover:border-rose-300/80 hover:shadow-rose-500/10 dark:hover:border-rose-500/50',
    playHover: 'group-hover:text-rose-600 group-focus-visible:text-rose-600 dark:group-hover:text-rose-300 dark:group-focus-visible:text-rose-300',
  },
  minesweeper: {
    accentBar: 'from-sky-500 to-blue-500',
    cornerGlow: 'from-sky-500/12 via-sky-500/4 to-transparent dark:from-sky-400/15 dark:via-sky-400/5',
    iconBadge: 'bg-sky-50 text-sky-600 ring-sky-200/70 dark:bg-sky-500/15 dark:text-sky-300 dark:ring-sky-400/25',
    cardHover: 'hover:border-sky-300/80 hover:shadow-sky-500/10 dark:hover:border-sky-500/50',
    playHover: 'group-hover:text-sky-600 group-focus-visible:text-sky-600 dark:group-hover:text-sky-300 dark:group-focus-visible:text-sky-300',
  },
  mastermind: {
    accentBar: 'from-amber-400 to-orange-500',
    cornerGlow: 'from-amber-500/14 via-amber-500/4 to-transparent dark:from-amber-400/15 dark:via-amber-400/5',
    iconBadge: 'bg-amber-50 text-amber-600 ring-amber-200/80 dark:bg-amber-500/15 dark:text-amber-300 dark:ring-amber-400/25',
    cardHover: 'hover:border-amber-300/80 hover:shadow-amber-500/10 dark:hover:border-amber-500/50',
    playHover: 'group-hover:text-amber-600 group-focus-visible:text-amber-600 dark:group-hover:text-amber-300 dark:group-focus-visible:text-amber-300',
  },
  guesswho: {
    accentBar: 'from-orange-500 to-rose-500',
    cornerGlow: 'from-orange-500/12 via-orange-500/4 to-transparent dark:from-orange-400/15 dark:via-orange-400/5',
    iconBadge: 'bg-orange-50 text-orange-600 ring-orange-200/70 dark:bg-orange-500/15 dark:text-orange-300 dark:ring-orange-400/25',
    cardHover: 'hover:border-orange-300/80 hover:shadow-orange-500/10 dark:hover:border-orange-500/50',
    playHover: 'group-hover:text-orange-600 group-focus-visible:text-orange-600 dark:group-hover:text-orange-300 dark:group-focus-visible:text-orange-300',
  },
  pong: {
    accentBar: 'from-indigo-500 to-cyan-500',
    cornerGlow: 'from-indigo-500/12 via-indigo-500/4 to-transparent dark:from-indigo-400/15 dark:via-indigo-400/5',
    iconBadge: 'bg-indigo-50 text-indigo-600 ring-indigo-200/70 dark:bg-indigo-500/15 dark:text-indigo-300 dark:ring-indigo-400/25',
    cardHover: 'hover:border-indigo-300/80 hover:shadow-indigo-500/10 dark:hover:border-indigo-500/50',
    playHover: 'group-hover:text-indigo-600 group-focus-visible:text-indigo-600 dark:group-hover:text-indigo-300 dark:group-focus-visible:text-indigo-300',
  },
  snake: {
    accentBar: 'from-emerald-500 to-teal-500',
    cornerGlow: 'from-emerald-500/12 via-emerald-500/4 to-transparent dark:from-emerald-400/15 dark:via-emerald-400/5',
    iconBadge: 'bg-emerald-50 text-emerald-600 ring-emerald-200/70 dark:bg-emerald-500/15 dark:text-emerald-300 dark:ring-emerald-400/25',
    cardHover: 'hover:border-emerald-300/80 hover:shadow-emerald-500/10 dark:hover:border-emerald-500/50',
    playHover: 'group-hover:text-emerald-600 group-focus-visible:text-emerald-600 dark:group-hover:text-emerald-300 dark:group-focus-visible:text-emerald-300',
  },
  frogger: {
    accentBar: 'from-teal-500 to-cyan-500',
    cornerGlow: 'from-teal-500/12 via-teal-500/4 to-transparent dark:from-teal-400/15 dark:via-teal-400/5',
    iconBadge: 'bg-teal-50 text-teal-600 ring-teal-200/70 dark:bg-teal-500/15 dark:text-teal-300 dark:ring-teal-400/25',
    cardHover: 'hover:border-teal-300/80 hover:shadow-teal-500/10 dark:hover:border-teal-500/50',
    playHover: 'group-hover:text-teal-600 group-focus-visible:text-teal-600 dark:group-hover:text-teal-300 dark:group-focus-visible:text-teal-300',
  },
}

const FALLBACK_THEMES = Object.values(GAME_THEMES)

function getGameTheme(id: string, index: number): GameTheme {
  return GAME_THEMES[id] ?? FALLBACK_THEMES[index % FALLBACK_THEMES.length]
}

function ArcadeGameCard({
  game,
  theme,
  onPlay,
}: {
  game: GameDef
  theme: GameTheme
  onPlay: (id: string) => void
}) {
  const categoryLabel = game.lane === 'logic' ? 'Logic' : 'Arcade'

  return (
    <button
      type="button"
      data-testid={`game-tile-${game.id}`}
      onClick={() => onPlay(game.id)}
      className={`group relative flex flex-col overflow-hidden rounded-2xl border border-slate-200/90 bg-white p-5 text-left shadow-sm transition-all duration-200 hover:-translate-y-0.5 hover:shadow-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-400 focus-visible:ring-offset-2 dark:border-slate-800 dark:bg-slate-900/90 dark:focus-visible:ring-slate-500 dark:focus-visible:ring-offset-slate-950 ${theme.cardHover}`}
    >
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute inset-x-0 top-0 h-1 bg-gradient-to-r opacity-85 transition-opacity duration-200 group-hover:opacity-100 ${theme.accentBar}`}
      />
      <span
        aria-hidden="true"
        className={`pointer-events-none absolute -right-10 -top-10 h-32 w-32 rounded-full bg-gradient-to-bl opacity-75 blur-2xl transition-opacity duration-200 group-hover:opacity-100 ${theme.cornerGlow}`}
      />

      <div className="relative flex w-full items-start justify-between gap-3">
        <span
          aria-hidden="true"
          className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-xl ring-1 transition-transform duration-200 group-hover:scale-105 ${theme.iconBadge}`}
        >
          <Icon name={game.icon} className="text-2xl" />
        </span>
        <span className="rounded-full bg-slate-100/90 px-2.5 py-1 text-[11px] font-medium tracking-wide text-slate-600 ring-1 ring-slate-200/70 dark:bg-slate-800/90 dark:text-slate-300 dark:ring-slate-700/70">
          {categoryLabel}
        </span>
      </div>

      <div className="relative mt-4 flex flex-1 flex-col">
        <span className="text-base font-semibold tracking-tight text-slate-900 dark:text-white">
          {game.name}
        </span>
        <span className="mt-1.5 text-sm leading-relaxed text-slate-600 dark:text-slate-300/90">
          {game.blurb}
        </span>

        <span
          className={`mt-auto flex items-center gap-1 pt-5 text-xs font-semibold text-slate-500 transition-colors dark:text-slate-400 ${theme.playHover}`}
        >
          <span>Play</span>
          <Icon
            name="arrow_forward"
            className="text-base transition-transform duration-200 group-hover:translate-x-0.5"
          />
        </span>
      </div>
    </button>
  )
}

export default function BreakRoom() {
  const [activeId, setActiveId] = useState<string | null>(null)
  const [restartKey, setRestartKey] = useState(0)
  // The how-to-play splash overlays the (already mounted) game. Game loops
  // pause themselves while it is open via storage.isOverlayOpen(), so the
  // game never advances behind the instructions. Restarting (the key flip)
  // never re-opens it.
  const [showHowTo, setShowHowTo] = useState(false)

  if (isNativeIos()) {
    return <Navigate to="/" replace />
  }

  const active = GAMES.find((g) => g.id === activeId) ?? null
  const Active = active?.component

  function openGame(id: string) {
    setActiveId(id)
    setShowHowTo(!hasSeenHowTo(id))
  }

  return (
    <PageShell title="The Arcade">
      <div className="mx-auto max-w-6xl">
        {!active || !Active ? (
          <>
            <div className="mb-6 flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm text-slate-600 dark:text-slate-300">
                Step away for a minute. Pick something to play.
              </p>
              <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-600 dark:bg-slate-800/80 dark:text-slate-300">
                {GAMES.length} {GAMES.length === 1 ? 'game' : 'games'}
              </span>
            </div>
            <div
              data-testid="breakroom-grid"
              className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3"
            >
              {GAMES.map((g, index) => (
                <ArcadeGameCard
                  key={g.id}
                  game={g}
                  theme={getGameTheme(g.id, index)}
                  onPlay={openGame}
                />
              ))}
            </div>
          </>
        ) : (
          <GameShell
            gameId={active.id}
            title={active.name}
            icon={active.icon}
            onExit={() => setActiveId(null)}
            onRestart={() => setRestartKey((k) => k + 1)}
            onHelp={() => setShowHowTo(true)}
          >
            <Active key={restartKey} />
            {showHowTo && (
              <HowToPlay
                title={active.name}
                steps={active.howTo}
                onPlay={() => setShowHowTo(false)}
                onNeverShow={() => setNeverShowHowTo(active.id)}
              />
            )}
          </GameShell>
        )}
      </div>
    </PageShell>
  )
}
