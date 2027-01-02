import { useCallback, useEffect, useRef, useState } from 'react'
import Icon from './Icon'
import { api, ApiError } from '../lib/api'
import { useAppStore } from '../stores/app'
import { getHiddenProjectPaths } from '../lib/hiddenProjects'
import { getProjectDisplayName, getProjectPrefs, recordRecentProject } from '../lib/projectPrefs'
import { ACTIVE_REPO_CHANGED_EVENT, deriveRepoBasename, type DiscoveredRepo } from './RepoSwitcher'

interface ReposResponse {
  repos?: DiscoveredRepo[]
  active_repo_path?: string | null
}

interface ActiveRepoResponse {
  active_repo_path?: string | null
  ostk_initialized?: boolean
  ostk_socket_live?: boolean
}

export interface MobileProjectPillProps {
  /** Hide the pill entirely when this phone is not allowed to see the project list. */
  hideWhenForbidden?: boolean
  /** Compact padding and width for rendering inside the mobile top bar. */
  compact?: boolean
  className?: string
}

function isForbidden(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 401 || err.status === 403)
}

/**
 * Phone-sized project switcher: shows the open project and switches to another
 * one in a single tap from a bottom sheet. Phones paired with view-only or
 * chat-only access get a read-only label (or nothing, with hideWhenForbidden).
 */
export function MobileProjectPill({ hideWhenForbidden = false, compact = false, className = '' }: MobileProjectPillProps) {
  const activeRepoPath = useAppStore((s) => s.activeRepoPath)
  const setActiveRepoPath = useAppStore((s) => s.setActiveRepoPath)

  const [repos, setRepos] = useState<DiscoveredRepo[]>([])
  const [fetchedActivePath, setFetchedActivePath] = useState<string | null>(null)
  const [forbidden, setForbidden] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [open, setOpen] = useState(false)
  const [switchingPath, setSwitchingPath] = useState<string | null>(null)
  const [switchError, setSwitchError] = useState<string | null>(null)
  const mountedRef = useRef(true)

  const effectivePath = activeRepoPath ?? fetchedActivePath
  const label = getProjectDisplayName(
    effectivePath,
    deriveRepoBasename(effectivePath),
    getProjectPrefs().nicknames,
  )

  const fetchRepos = useCallback(async () => {
    try {
      const res = await api.get<ReposResponse>('/projects/repos')
      if (!mountedRef.current) return
      setForbidden(false)
      setLoadFailed(false)
      if (res && Array.isArray(res.repos)) setRepos(res.repos)
      if (res && typeof res.active_repo_path === 'string' && res.active_repo_path) {
        setFetchedActivePath(res.active_repo_path)
      }
    } catch (err) {
      if (!mountedRef.current) return
      if (isForbidden(err)) {
        setForbidden(true)
        setOpen(false)
      } else {
        setLoadFailed(true)
      }
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    void fetchRepos()
    return () => {
      mountedRef.current = false
    }
  }, [fetchRepos])

  const handleOpen = () => {
    if (forbidden) return
    setSwitchError(null)
    setOpen(true)
    void fetchRepos()
  }

  const handleSelect = async (targetPath: string) => {
    if (targetPath === effectivePath) {
      setOpen(false)
      return
    }
    setSwitchingPath(targetPath)
    setSwitchError(null)
    try {
      const res = await api.post<ActiveRepoResponse>('/projects/active-repo', { path: targetPath })
      const resolved =
        res && typeof res.active_repo_path === 'string' && res.active_repo_path
          ? res.active_repo_path
          : targetPath
      recordRecentProject(resolved)
      setActiveRepoPath(resolved)
      setFetchedActivePath(resolved)
      window.dispatchEvent(
        new CustomEvent(ACTIVE_REPO_CHANGED_EVENT, {
          detail: {
            path: resolved,
            ostk_initialized: res?.ostk_initialized,
            ostk_socket_live: res?.ostk_socket_live,
          },
        }),
      )
      if (mountedRef.current) setOpen(false)
    } catch (err) {
      if (!mountedRef.current) return
      if (isForbidden(err)) {
        setForbidden(true)
        setOpen(false)
      } else {
        setSwitchError('Could not switch projects. Try again.')
      }
    } finally {
      if (mountedRef.current) setSwitchingPath(null)
    }
  }

  if (forbidden && hideWhenForbidden) return null

  const hidden = new Set(getHiddenProjectPaths())
  const visibleRepos = repos.filter((repo) => repo.path === effectivePath || repo.is_active || !hidden.has(repo.path))

  return (
    <>
      <button
        type="button"
        data-testid="mobile-project-pill"
        data-readonly={forbidden ? 'true' : undefined}
        aria-haspopup={forbidden ? undefined : 'dialog'}
        aria-expanded={forbidden ? undefined : open}
        aria-label={forbidden ? `Project: ${label}` : `Project: ${label}. Tap to switch.`}
        onClick={handleOpen}
        className={`min-h-[44px] inline-flex items-center rounded-full border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 font-semibold text-slate-800 dark:text-slate-100 ${
          compact ? 'gap-1.5 px-3 text-xs sm:text-sm max-w-[148px] sm:max-w-[200px]' : 'gap-2 px-4 text-sm max-w-full'
        } ${
          forbidden ? 'cursor-default' : 'hover:bg-slate-50 dark:hover:bg-slate-800 cursor-pointer'
        } ${className}`}
      >
        <Icon name="folder" size={compact ? 16 : 18} className="shrink-0 text-slate-500 dark:text-slate-400" />
        <span className="truncate">{label}</span>
        {!forbidden && <Icon name="expand_more" size={compact ? 16 : 18} className="shrink-0 text-slate-500 dark:text-slate-400" />}
      </button>

      {open && !forbidden && (
        <div className="fixed inset-0 z-[70] flex flex-col justify-end">
          <button
            type="button"
            aria-label="Close project list"
            className="absolute inset-0 bg-black/50"
            onClick={() => setOpen(false)}
          />
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Switch project"
            data-testid="mobile-project-sheet"
            className="relative max-h-[70dvh] overflow-y-auto rounded-t-2xl bg-white dark:bg-slate-900 border-t border-slate-200 dark:border-slate-700 px-4 pt-3 pb-[calc(1rem+env(safe-area-inset-bottom,0px))]"
          >
            <div className="flex items-center justify-between mb-2">
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">Switch project</h2>
              <button
                type="button"
                aria-label="Close"
                onClick={() => setOpen(false)}
                className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center rounded-full text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <Icon name="close" size={20} />
              </button>
            </div>
            {switchError && (
              <p role="alert" className="mb-2 text-sm text-red-600 dark:text-red-400">
                {switchError}
              </p>
            )}
            {visibleRepos.length === 0 ? (
              <p className="py-3 text-sm text-slate-600 dark:text-slate-300">
                {loadFailed ? 'Could not load your projects. Check that your Mac is on.' : 'Loading projects...'}
              </p>
            ) : (
              <ul className="space-y-1">
                {visibleRepos.map((repo) => {
                  const selected = effectivePath ? repo.path === effectivePath : repo.is_active
                  const name = getProjectDisplayName(repo.path, repo.name, getProjectPrefs().nicknames)
                  return (
                    <li key={repo.path}>
                      <button
                        type="button"
                        data-testid={`mobile-project-option-${repo.name}`}
                        aria-current={selected ? 'true' : undefined}
                        disabled={switchingPath !== null}
                        onClick={() => void handleSelect(repo.path)}
                        className={`min-h-[44px] w-full flex items-center gap-3 px-3 rounded-xl text-left text-base ${
                          selected
                            ? 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 font-semibold'
                            : 'text-slate-800 dark:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800'
                        }`}
                      >
                        <span className="flex-1 truncate">{name}</span>
                        {switchingPath === repo.path && (
                          <span className="text-sm text-slate-500 dark:text-slate-400">Switching...</span>
                        )}
                        {selected && switchingPath !== repo.path && <Icon name="check" size={18} />}
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        </div>
      )}
    </>
  )
}

export default MobileProjectPill
