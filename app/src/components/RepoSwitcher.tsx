import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useInRouterContext, useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { api } from '../lib/api'
import { useAppStore } from '../stores/app'
import { pathBasename } from '../lib/platform'
import {
  getHiddenProjectPaths,
  HIDDEN_PROJECTS_CHANGED_EVENT,
} from '../lib/hiddenProjects'
import {
  clearRecentProjects,
  getProjectDisplayName,
  getProjectPrefs,
  isProjectPinned,
  normalizeProjectPath,
  PROJECT_PREFS_CHANGED_EVENT,
  recordRecentProject,
  toggleProjectPin,
  type ProjectPrefs,
} from '../lib/projectPrefs'

export const ACTIVE_REPO_CHANGED_EVENT = 'myos:active-repo-changed'

export interface DiscoveredRepo {
  name: string
  path: string
  is_active: boolean
  branch: string | null
  ostk_initialized?: boolean
  ostk_socket_live?: boolean
}

interface ReposResponse {
  repos?: DiscoveredRepo[]
  active_repo_path?: string | null
}

interface ActiveRepoResponse {
  active_repo_path?: string | null
  name?: string
  ostk_initialized?: boolean
  ostk_socket_live?: boolean
}

interface OstkInitResponse {
  initialized?: boolean
  path?: string
  ostk_initialized?: boolean
  ostk_socket_live?: boolean
  output?: string
}

export function deriveRepoBasename(repoPath: string | null | undefined): string {
  if (!repoPath) return 'workspace'
  return pathBasename(repoPath) || 'workspace'
}

interface RepoSwitcherProps {
  compact?: boolean
  onNavigate?: () => void
}

interface RepoSwitcherInnerProps extends RepoSwitcherProps {
  navigate?: (to: string) => void
}

function RepoSwitcherInner({ compact = false, onNavigate, navigate }: RepoSwitcherInnerProps) {
  const activeRepoPath = useAppStore((s) => s.activeRepoPath)
  const setActiveRepoPath = useAppStore((s) => s.setActiveRepoPath)

  const [open, setOpen] = useState(false)
  const [repos, setRepos] = useState<DiscoveredRepo[]>([])
  const [hiddenPaths, setHiddenPaths] = useState<string[]>(() => getHiddenProjectPaths())
  const [projectPrefs, setProjectPrefs] = useState<ProjectPrefs>(() => getProjectPrefs())
  const [searchQuery, setSearchQuery] = useState('')
  const [fetchedActivePath, setFetchedActivePath] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [switchingPath, setSwitchingPath] = useState<string | null>(null)
  const [initializingPath, setInitializingPath] = useState<string | null>(null)
  const [initError, setInitError] = useState<string | null>(null)
  const containerRef = useRef<HTMLDivElement | null>(null)

  const effectivePath = activeRepoPath ?? fetchedActivePath
  const activeLabel = getProjectDisplayName(
    effectivePath,
    deriveRepoBasename(effectivePath),
    projectPrefs.nicknames,
  )
  const activeRepoEntry = repos.find((repo) =>
    effectivePath ? repo.path === effectivePath : repo.is_active,
  )
  const visibleRepos = useMemo(() => {
    const hiddenPathSet = new Set(hiddenPaths)
    return repos.filter((repo) => {
      const isActive = effectivePath ? repo.path === effectivePath : repo.is_active
      if (repo.is_active || isActive) return true
      return !hiddenPathSet.has(repo.path)
    })
  }, [repos, effectivePath, hiddenPaths])

  const normalizedQuery = searchQuery.trim().toLowerCase()

  const filteredRepos = useMemo(() => {
    if (!normalizedQuery) return visibleRepos
    return visibleRepos.filter((repo) => {
      const displayName = getProjectDisplayName(repo.path, repo.name, projectPrefs.nicknames)
      return (
        displayName.toLowerCase().includes(normalizedQuery) ||
        repo.name.toLowerCase().includes(normalizedQuery)
      )
    })
  }, [visibleRepos, normalizedQuery, projectPrefs.nicknames])

  const sections = useMemo(() => {
    const seen = new Set<string>()
    const current: DiscoveredRepo[] = []
    const favorites: DiscoveredRepo[] = []
    const recent: DiscoveredRepo[] = []
    const all: DiscoveredRepo[] = []

    const byNormalizedPath = new Map<string, DiscoveredRepo>()
    for (const repo of filteredRepos) {
      byNormalizedPath.set(normalizeProjectPath(repo.path), repo)
    }

    for (const repo of filteredRepos) {
      const isSelected = effectivePath ? repo.path === effectivePath : repo.is_active
      if (isSelected) {
        const key = normalizeProjectPath(repo.path)
        if (!seen.has(key)) {
          seen.add(key)
          current.push(repo)
        }
      }
    }

    for (const repo of filteredRepos) {
      const key = normalizeProjectPath(repo.path)
      if (!seen.has(key) && isProjectPinned(repo.path, projectPrefs)) {
        seen.add(key)
        favorites.push(repo)
      }
    }

    for (const recentPath of projectPrefs.recentPaths) {
      const key = normalizeProjectPath(recentPath)
      if (seen.has(key)) continue
      const match = byNormalizedPath.get(key)
      if (match) {
        seen.add(key)
        recent.push(match)
      }
    }

    for (const repo of filteredRepos) {
      const key = normalizeProjectPath(repo.path)
      if (!seen.has(key)) {
        seen.add(key)
        all.push(repo)
      }
    }

    return { current, favorites, recent, all }
  }, [filteredRepos, effectivePath, projectPrefs])

  useEffect(() => {
    const syncHidden = () => {
      setHiddenPaths(getHiddenProjectPaths())
    }
    const syncPrefs = () => {
      setProjectPrefs(getProjectPrefs())
    }
    window.addEventListener(HIDDEN_PROJECTS_CHANGED_EVENT, syncHidden)
    window.addEventListener(PROJECT_PREFS_CHANGED_EVENT, syncPrefs)
    return () => {
      window.removeEventListener(HIDDEN_PROJECTS_CHANGED_EVENT, syncHidden)
      window.removeEventListener(PROJECT_PREFS_CHANGED_EVENT, syncPrefs)
    }
  }, [])

  const fetchRepos = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api.get<ReposResponse>('/projects/repos')
      if (res && Array.isArray(res.repos)) {
        setRepos(res.repos)
      }
      if (res && typeof res.active_repo_path === 'string' && res.active_repo_path) {
        setFetchedActivePath(res.active_repo_path)
      }
    } catch {
      // Silent fallback so unmocked or offline states never disrupt Sidebar rendering.
    } finally {
      setLoading(false)
    }
  }, [])

  const handleToggle = () => {
    const next = !open
    setOpen(next)
    if (next) {
      setInitError(null)
      setSearchQuery('')
      setHiddenPaths(getHiddenProjectPaths())
      setProjectPrefs(getProjectPrefs())
      void fetchRepos()
    }
  }

  const handleSelectRepo = async (targetPath: string) => {
    setSwitchingPath(targetPath)
    setInitError(null)
    try {
      const res = await api.post<ActiveRepoResponse>('/projects/active-repo', { path: targetPath })
      const resolved =
        res && typeof res.active_repo_path === 'string' && res.active_repo_path
          ? res.active_repo_path
          : targetPath
      setProjectPrefs(recordRecentProject(resolved))
      setActiveRepoPath(resolved)
      setFetchedActivePath(resolved)
      if (typeof window !== 'undefined') {
        window.dispatchEvent(
          new CustomEvent(ACTIVE_REPO_CHANGED_EVENT, {
            detail: {
              path: resolved,
              ostk_initialized: res?.ostk_initialized,
              ostk_socket_live: res?.ostk_socket_live,
            },
          }),
        )
      }
      setOpen(false)
    } catch {
      // Keep menu open if selection fails so the user can retry.
    } finally {
      setSwitchingPath(null)
    }
  }

  const handleTogglePin = (repoPath: string) => {
    setProjectPrefs(toggleProjectPin(repoPath))
  }

  const handleClearRecent = () => {
    setProjectPrefs(clearRecentProjects())
  }

  const handleInitOstk = async (repo: DiscoveredRepo) => {
    setInitializingPath(repo.path)
    setInitError(null)
    const isActiveTarget = effectivePath ? repo.path === effectivePath : repo.is_active

    try {
      const res = await api.post<OstkInitResponse>('/projects/ostk-init', {
        path: repo.path,
      })
      const nextInitialized = res?.ostk_initialized ?? true
      const nextSocketLive = Boolean(res?.ostk_socket_live)

      setRepos((prev) =>
        prev.map((item) =>
          item.path === repo.path
            ? {
                ...item,
                ostk_initialized: nextInitialized,
                ostk_socket_live: nextSocketLive,
              }
            : item,
        ),
      )

      await fetchRepos()

      if (isActiveTarget) {
        let resolvedActive = res?.path || repo.path
        try {
          const activeRes = await api.get<ActiveRepoResponse>('/projects/active-repo')
          if (
            activeRes &&
            typeof activeRes.active_repo_path === 'string' &&
            activeRes.active_repo_path
          ) {
            resolvedActive = activeRes.active_repo_path
            setFetchedActivePath(resolvedActive)
          }
        } catch {
          // Non-fatal if active-repo refresh fails after successful ostk init.
        }
        setActiveRepoPath(resolvedActive)
        if (typeof window !== 'undefined') {
          window.dispatchEvent(
            new CustomEvent(ACTIVE_REPO_CHANGED_EVENT, {
              detail: {
                path: resolvedActive,
                ostk_initialized: nextInitialized,
                ostk_socket_live: nextSocketLive,
              },
            }),
          )
        }
      }
    } catch (err) {
      const msg =
        err instanceof Error && err.message ? err.message : 'Failed to enable tracking'
      setInitError(msg)
    } finally {
      setInitializingPath(null)
    }
  }

  const handleManageRepos = () => {
    setOpen(false)
    onNavigate?.()
    navigate?.('/projects')
  }

  useEffect(() => {
    if (!open) return
    const onMouseDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        data-testid="repo-switcher"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`Active repository: ${activeLabel}`}
        title={effectivePath || activeLabel}
        onClick={handleToggle}
        className={`flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-800 hover:bg-slate-700 hover:border-slate-400 text-slate-200 transition-colors cursor-pointer ${
          compact ? 'p-1.5 justify-center w-9 h-9' : 'w-full px-2.5 py-1.5 text-left'
        }`}
      >
        <Icon name="folder" className="text-sm accent-text shrink-0" />
        {!compact && (
          <>
            <span className="text-sm font-mono font-medium truncate flex-1">{activeLabel}</span>
            <Icon
              name="expand_more"
              className={`text-sm text-slate-500 transition-transform duration-150 shrink-0 ${
                open ? 'rotate-180' : ''
              }`}
            />
          </>
        )}
      </button>

      {open && (
        <div
          role="listbox"
          aria-label="Discovered git repositories"
          className="absolute left-0 mt-1.5 w-[296px] max-w-[calc(100vw-2rem)] rounded-xl border border-slate-700 bg-slate-800 shadow-2xl z-50 overflow-hidden"
        >
          {activeRepoEntry?.ostk_initialized === false && (
            <div
              data-testid="ostk-uninitialized-banner"
              className="border-b border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-400"
            >
              <span className="font-mono font-medium text-slate-200">
                {getProjectDisplayName(
                  activeRepoEntry.path,
                  activeRepoEntry.name,
                  projectPrefs.nicknames,
                )}
              </span>{' '}
              does not have tracking enabled yet.
            </div>
          )}

          {initError && (
            <div
              role="alert"
              data-testid="ostk-init-error"
              className="border-b border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-amber-400 break-words"
            >
              {initError}
            </div>
          )}

          {visibleRepos.length > 1 && (
            <div className="border-b border-slate-700 p-2">
              <div className="relative">
                <Icon
                  name="search"
                  className="text-sm text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
                />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Find a project..."
                  aria-label="Find a project"
                  data-testid="repo-switcher-search"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 pl-8 pr-7 py-1.5 text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-slate-400"
                />
                {searchQuery && (
                  <button
                    type="button"
                    aria-label="Clear project search"
                    onClick={() => setSearchQuery('')}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 p-0.5 rounded text-slate-500 hover:text-white cursor-pointer"
                  >
                    <Icon name="close" className="text-xs" />
                  </button>
                )}
              </div>
            </div>
          )}

          <div className="max-h-72 overflow-y-auto py-1">
            {loading && visibleRepos.length === 0 ? (
              <div className="px-3 py-2 text-xs text-slate-500">Scanning repositories...</div>
            ) : visibleRepos.length === 0 ? (
              <div className="px-3 py-2 text-xs text-slate-500">No repositories found</div>
            ) : filteredRepos.length === 0 ? (
              <div
                data-testid="repo-switcher-search-empty"
                className="px-3 py-2 text-xs text-slate-500"
              >
                No matching projects
              </div>
            ) : (
              (
                [
                  { id: 'current', label: 'Current', items: sections.current },
                  { id: 'favorites', label: 'Favorites', items: sections.favorites },
                  { id: 'recent', label: 'Recent', items: sections.recent },
                  { id: 'all', label: 'All projects', items: sections.all },
                ] as const
              )
                .filter((section) => section.items.length > 0)
                .map((section, sectionIdx) => (
                  <div
                    key={section.id}
                    data-testid={`repo-section-${section.id}`}
                    className={sectionIdx > 0 ? 'mt-1 pt-1 border-t border-slate-700' : ''}
                  >
                    <div className="flex items-center justify-between px-3 py-1 text-[11px] font-medium uppercase tracking-wide text-slate-500">
                      <span>{section.label}</span>
                      {section.id === 'recent' && (
                        <button
                          type="button"
                          data-testid="clear-recent-projects"
                          onClick={handleClearRecent}
                          className="text-[11px] normal-case tracking-normal font-normal text-slate-400 hover:text-white transition-colors cursor-pointer"
                        >
                          Clear
                        </button>
                      )}
                    </div>
                    {section.items.map((repo) => {
                      const isSelected = effectivePath
                        ? repo.path === effectivePath
                        : repo.is_active
                      const isInitializing = initializingPath === repo.path
                      const displayName = getProjectDisplayName(
                        repo.path,
                        repo.name,
                        projectPrefs.nicknames,
                      )
                      const hasNickname = displayName !== repo.name
                      const isPinned = isProjectPinned(repo.path, projectPrefs)

                      return (
                        <div key={repo.path} data-repo-path={repo.path}>
                          <div className="flex items-center">
                            <button
                              type="button"
                              role="option"
                              aria-selected={isSelected}
                              disabled={switchingPath === repo.path}
                              onClick={() => {
                                void handleSelectRepo(repo.path)
                              }}
                              className={`flex items-center gap-2 flex-1 min-w-0 px-3 py-2 text-left text-sm transition-colors cursor-pointer ${
                                isSelected
                                  ? 'accent-highlight'
                                  : 'text-slate-300 hover:text-white hover:bg-slate-700'
                              }`}
                            >
                              <Icon
                                name={isSelected ? 'check' : 'folder'}
                                className={`text-sm shrink-0 ${
                                  isSelected ? 'accent-text' : 'text-slate-500'
                                }`}
                              />
                              <div className="min-w-0 flex-1">
                                <div className="font-mono font-medium truncate">{displayName}</div>
                                {hasNickname && (
                                  <div className="text-[11px] font-mono text-slate-500 truncate">
                                    {repo.name}
                                  </div>
                                )}
                                {repo.branch && (
                                  <div className="text-xs font-mono text-slate-500 truncate">
                                    {repo.branch}
                                  </div>
                                )}
                              </div>
                              {repo.ostk_initialized === true && (
                                <span
                                  data-testid={`ostk-badge-${repo.name}`}
                                  title={
                                    repo.ostk_socket_live ? 'Tracking live' : 'Tracking enabled'
                                  }
                                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border accent-border accent-highlight text-xs font-medium shrink-0"
                                >
                                  {repo.ostk_socket_live && (
                                    <span
                                      data-testid={`ostk-live-dot-${repo.name}`}
                                      aria-label="Tracking live"
                                      className="w-1.5 h-1.5 rounded-full accent-bg shrink-0"
                                    />
                                  )}
                                  <span>Tracking on</span>
                                </span>
                              )}
                              {repo.ostk_initialized === false && (
                                <span
                                  data-testid={`ostk-badge-${repo.name}`}
                                  title="Task & agent tracking not enabled"
                                  className="inline-flex items-center px-1.5 py-0.5 rounded border border-slate-700 bg-slate-900 text-slate-500 text-xs shrink-0"
                                >
                                  Tracking off
                                </span>
                              )}
                            </button>

                            <button
                              type="button"
                              data-testid={`pin-repo-${repo.name}`}
                              data-repo-path={repo.path}
                              aria-label={isPinned ? `Unpin ${displayName}` : `Pin ${displayName}`}
                              aria-pressed={isPinned}
                              title={isPinned ? 'Unpin favorite' : 'Pin to favorites'}
                              onClick={() => handleTogglePin(repo.path)}
                              className={`p-2 shrink-0 transition-colors cursor-pointer hover:bg-slate-700 ${
                                isPinned ? 'accent-text' : 'text-slate-500 hover:text-white'
                              }`}
                            >
                              <Icon name="star" filled={isPinned} className="text-sm" />
                            </button>
                          </div>

                          {repo.ostk_initialized === false && (
                            <div className="pl-8 pr-3 pb-2 -mt-0.5">
                              <button
                                type="button"
                                data-testid={`init-ostk-${repo.name}`}
                                disabled={isInitializing}
                                onClick={() => {
                                  void handleInitOstk(repo)
                                }}
                                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 hover:bg-slate-700 hover:text-white hover:border-slate-400 text-slate-200 px-2 py-0.5 text-xs font-medium transition-colors cursor-pointer disabled:bg-slate-700 disabled:text-slate-500 disabled:border-slate-700 disabled:cursor-not-allowed"
                              >
                                <Icon name="bolt" className="text-xs accent-text shrink-0" />
                                <span>{isInitializing ? 'Enabling...' : 'Enable tracking'}</span>
                              </button>
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </div>
                ))
            )}
          </div>

          <div className="border-t border-slate-700 p-1">
            <button
              type="button"
              data-testid="manage-projects-link"
              onClick={handleManageRepos}
              className="flex items-center gap-2 w-full px-2.5 py-1.5 rounded-lg text-sm font-medium text-slate-400 hover:text-white hover:bg-slate-700 transition-colors cursor-pointer"
            >
              <Icon name="settings" className="text-sm text-slate-500" />
              <span>Manage projects...</span>
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

function RepoSwitcherWithRouter(props: RepoSwitcherProps) {
  const navigate = useNavigate()
  return <RepoSwitcherInner {...props} navigate={navigate} />
}

export default function RepoSwitcher(props: RepoSwitcherProps) {
  const inRouter = useInRouterContext()
  return inRouter ? <RepoSwitcherWithRouter {...props} /> : <RepoSwitcherInner {...props} />
}
