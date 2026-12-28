import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import type { ModelState } from '../lib/chatModels'
import { isNativeIos } from '../lib/serverOrigin'
import { openExternalUrl } from '../lib/nativeBridge'

interface Status {
  state: ModelState
  email?: string
  waiting?: boolean
  problem?: string
}

const USAGE_PAGE = 'https://chatgpt.com/settings/usage'
const linkClass = 'underline text-blue-600 dark:text-blue-400'

/** Settings card for using a ChatGPT plan with Codex. */
export function ChatGptPlanCard({ className }: { className: string }) {
  const [status, setStatus] = useState<Status | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  const load = useCallback(() => {
    Promise.resolve(api.get<Status>('/chatgpt/status'))
      .then((res) => setStatus(res?.state ? res : null))
      .catch(() => setStatus(null))
  }, [])

  useEffect(() => {
    load()
    window.addEventListener('focus', load)
    return () => window.removeEventListener('focus', load)
  }, [load])

  // The sign-in finishes in the browser, so watch for it.
  const waiting = !!status?.waiting
  useEffect(() => {
    if (!waiting) return
    const timer = setInterval(load, 2000)
    return () => clearInterval(timer)
  }, [waiting, load])

  const connect = async () => {
    setBusy(true)
    setNote('')
    if (isNativeIos()) {
      try {
        const { url } = await api.post<{ url: string }>('/chatgpt/sign-in', {})
        await openExternalUrl(url)
      } catch {
        setNote("yourOS couldn't start the sign-in. Please try again.")
      } finally {
        setBusy(false)
        load()
      }
      return
    }
    // Open the tab during the click, or the browser blocks it as a pop-up.
    const tab = window.open('', '_blank')
    try {
      const { url } = await api.post<{ url: string }>('/chatgpt/sign-in', {})
      if (tab) {
        tab.opener = null
        tab.location.href = url
      } else {
        setNote('Your browser blocked the ChatGPT page. Allow pop-ups for yourOS, then try again.')
      }
    } catch {
      tab?.close()
      setNote("yourOS couldn't start the sign-in. Please try again.")
    } finally {
      setBusy(false)
      load()
    }
  }

  const disconnect = async () => {
    setBusy(true)
    try {
      const { confirmed } = await api.post<{ confirmed: boolean }>('/chatgpt/sign-out', {})
      setNote(confirmed ? '' : "You're signed out here, but ChatGPT didn't confirm. You can also remove yourOS in ChatGPT's settings.")
    } catch {
      setNote("yourOS couldn't sign out. Please try again.")
    } finally {
      setBusy(false)
      load()
    }
  }

  if (!status) return null
  const { state } = status
  return (
    <div className={className} data-testid="chatgpt-plan-card">
      <h2 className="text-lg font-semibold mb-1">Codex on your ChatGPT plan</h2>
      <p className="text-sm text-slate-600 dark:text-slate-400 mb-4">
        Chat with Codex using usage included in your ChatGPT plan. No API key needed.
      </p>
      {state === 'ready' && (
        <>
          <p className="flex items-center gap-2 text-sm font-medium mb-3">
            <span className="w-2 h-2 rounded-full bg-green-500" aria-hidden="true" />
            Connected{status.email ? ` as ${status.email}` : ''}
          </p>
          <div className="flex items-center gap-4 text-sm">
            <a
              href={USAGE_PAGE}
              target="_blank"
              rel="noreferrer"
              onClick={(e) => {
                if (isNativeIos()) {
                  e.preventDefault()
                  void openExternalUrl(USAGE_PAGE)
                }
              }}
              className={linkClass}
            >
              Manage usage
            </a>
            <button onClick={disconnect} disabled={busy} className={`${linkClass} disabled:opacity-50`}>Disconnect</button>
          </div>
        </>
      )}
      {(state === 'needs_sign_in' || state === 'plan_off') && (
        <>
          {state === 'plan_off' && (
            <p className="text-sm mb-3">You're signed in, but yourOS isn't allowed to use your plan yet.</p>
          )}
          <button
            onClick={connect}
            disabled={busy}
            className="px-4 py-2.5 rounded-lg bg-black text-white border border-slate-700 text-sm font-semibold disabled:opacity-50"
          >
            Continue with ChatGPT
          </button>
          {waiting && <p className="text-xs text-slate-500 dark:text-slate-400 mt-2">Finish signing in on the ChatGPT page.</p>}
        </>
      )}
      {(state === 'not_installed' || state === 'too_old') && (
        <p className="text-sm">
          {state === 'too_old' ? 'Your copy of Codex is too old for yourOS. ' : 'Codex is not installed. '}
          <a
            href="https://learn.chatgpt.com/docs/codex/cli"
            target="_blank"
            rel="noreferrer"
            onClick={(e) => {
              if (isNativeIos()) {
                e.preventDefault()
                void openExternalUrl('https://learn.chatgpt.com/docs/codex/cli')
              }
            }}
            className={linkClass}
          >
            {state === 'too_old' ? 'Update Codex' : 'Get Codex'}
          </a>
        </p>
      )}
      {(note || status.problem) && (
        <p role="alert" className="text-sm text-amber-700 dark:text-amber-400 mt-3">{note || status.problem}</p>
      )}
    </div>
  )
}
