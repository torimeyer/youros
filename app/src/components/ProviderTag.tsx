import { PROVIDER_NAMES, type Provider } from '../lib/liveChats'

// Same colors chat uses for each AI.
const COLORS: Record<Provider, string> = {
  claude: 'bg-blue-500/15 border-blue-500/40 text-blue-800 dark:text-blue-300',
  codex: 'bg-amber-500/15 border-amber-500/40 text-amber-800 dark:text-amber-300',
  gemini: 'bg-emerald-500/15 border-emerald-500/40 text-emerald-800 dark:text-emerald-300',
}

/** Small colored name tag so you can tell the three AIs apart at a glance. */
export default function ProviderTag({ provider }: { provider: Provider }) {
  return (
    <span className={`shrink-0 w-[4.25rem] rounded-md border px-1.5 py-0.5 text-center text-xs font-semibold ${COLORS[provider]}`}>
      {PROVIDER_NAMES[provider]}
    </span>
  )
}
