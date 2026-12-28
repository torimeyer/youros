import { isNativeIos } from '../lib/serverOrigin'

/** Shows whether Gemini can use the person's Google plan, and what to do if not. */
export type AntigravityStatus = 'ready' | 'needs_sign_in' | 'not_installed' | 'unknown'

const COPY: Record<AntigravityStatus, { dot: string; title: string; help: string }> = {
  ready: {
    dot: 'bg-green-500',
    title: 'Your Google plan is ready',
    help: 'Gemini answers through Antigravity, using the plan you already have. No API key needed.',
  },
  needs_sign_in: {
    dot: 'bg-amber-500',
    title: 'Sign in to Antigravity',
    help: 'Open a terminal, run agy, and sign in with Google. Then click Recheck.',
  },
  not_installed: {
    dot: 'bg-slate-500',
    title: 'Antigravity is not installed',
    help: 'Install it to use Gemini with your Google plan. You can also paste an API key below.',
  },
  unknown: {
    dot: 'bg-amber-500',
    title: "Couldn't check your Google sign-in",
    help: 'Click Recheck in a moment.',
  },
}

export function GeminiPlanStatus({ status }: { status: AntigravityStatus | null }) {
  const copy = status ? COPY[status] ?? COPY.unknown : null
  return (
    <div className="mb-4" data-testid="gemini-plan-status" role="status">
      <div className="flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-slate-200">
        <span className={`w-2 h-2 rounded-full ${copy ? copy.dot : 'bg-slate-500'}`} aria-hidden="true" />
        {copy ? copy.title : 'Checking your Google plan...'}
      </div>
      {copy && (
        <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
          {copy.help}
          {status === 'not_installed' && !isNativeIos() && (
            <>
              {' '}
              <a
                href="https://antigravity.google/download"
                target="_blank"
                rel="noreferrer"
                className="underline text-blue-600 dark:text-blue-400"
              >
                Get Antigravity
              </a>
            </>
          )}
        </p>
      )}
    </div>
  )
}
