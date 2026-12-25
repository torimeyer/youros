import { useState, useEffect, useCallback } from 'react';
import { formatRelative } from '../lib/time';
import Icon from '../components/Icon';
import PageShell from '../components/PageShell';
import { Card, EmptyState, ErrorBanner, LoadingState } from '../components/ui';
import { api } from '../lib/api';
import { reportError } from '../lib/reportError';
import { useAppStore } from '../stores/app';
import {
  ACTIVE_REPO_CHANGED_EVENT,
  type DiscoveredRepo,
} from '../components/RepoSwitcher';

interface Project {
  name: string;
  path: string;
  has_git: boolean;
  file_count: number;
  last_modified: string | null;
  description: string | null;
  project_type: string;
  // Strategic theme this project belongs to, or null when untagged.
  pillar?: string | null;
}

interface ProjectsResponse {
  projects: Project[];
}

interface ReposResponse {
  repos?: DiscoveredRepo[];
  active_repo_path?: string | null;
}

interface ActiveRepoResponse {
  active_repo_path?: string | null;
  name?: string;
  ostk_initialized?: boolean;
  ostk_socket_live?: boolean;
}

interface OstkInitResponse {
  initialized?: boolean;
  path?: string;
  ostk_initialized?: boolean;
  ostk_socket_live?: boolean;
  output?: string;
}

const typeConfig: Record<string, { icon: string; color: string; label: string }> = {
  node: { icon: 'javascript', color: 'bg-yellow-500/20 text-yellow-600 dark:text-yellow-400', label: 'Node.js' },
  python: { icon: 'code', color: 'bg-blue-500/20 text-blue-600 dark:text-blue-400', label: 'Python' },
  rust: { icon: 'memory', color: 'bg-orange-500/20 text-orange-600 dark:text-orange-400', label: 'Rust' },
  go: { icon: 'speed', color: 'bg-cyan-500/20 text-cyan-600 dark:text-cyan-400', label: 'Go' },
  folder: { icon: 'folder', color: 'bg-slate-500/20 text-slate-600 dark:text-slate-400', label: 'Folder' },
};

export default function Projects() {
  const activeRepoPath = useAppStore((s) => s.activeRepoPath);
  const setActiveRepoPath = useAppStore((s) => s.setActiveRepoPath);
  const setChatOpen = useAppStore((s) => s.setChatOpen);
  const setChatPrefill = useAppStore((s) => s.setChatPrefill);

  const [projects, setProjects] = useState<Project[]>([]);
  const [repos, setRepos] = useState<DiscoveredRepo[]>([]);
  const [fetchedActivePath, setFetchedActivePath] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [switchingPath, setSwitchingPath] = useState<string | null>(null);
  const [initializingPath, setInitializingPath] = useState<string | null>(null);
  const [repoActionError, setRepoActionError] = useState<string | null>(null);
  const [selectedProjectPath, setSelectedProjectPath] = useState<string | null>(null);
  const [copiedProjectPath, setCopiedProjectPath] = useState<string | null>(null);
  // Org theme list (spec S009 Track 0.2). Empty keeps the theme filter
  // hidden so untagged installs behave exactly as before.
  const [orgPillars, setOrgPillars] = useState<string[]>([]);
  const [pillarFilter, setPillarFilter] = useState<string | null>(null);

  const effectiveActivePath = activeRepoPath ?? fetchedActivePath;

  const fetchRepos = useCallback(async () => {
    try {
      const res = await api.get<ReposResponse>('/projects/repos');
      if (res && Array.isArray(res.repos)) {
        setRepos(res.repos);
      }
      if (res && typeof res.active_repo_path === 'string' && res.active_repo_path) {
        setFetchedActivePath(res.active_repo_path);
      }
    } catch {
      // Silent fallback when /projects/repos is unavailable or unmocked.
    }
  }, []);

  const fetchProjects = useCallback(async () => {
    setLoading(true);
    setError(null);
    setRepoActionError(null);
    try {
      const [projectsResult] = await Promise.all([
        api.get<ProjectsResponse>('/projects').then(
          (res) => ({ ok: true as const, res }),
          (err) => ({ ok: false as const, err }),
        ),
        fetchRepos(),
      ]);

      if (projectsResult.ok) {
        setProjects(Array.isArray(projectsResult.res?.projects) ? projectsResult.res.projects : []);
      } else {
        reportError('Failed to fetch projects', projectsResult.err);
        setError('Could not load your projects. Check that yourOS is running and try again.');
      }
    } finally {
      setLoading(false);
    }
  }, [fetchRepos]);

  useEffect(() => {
    fetchProjects();
  }, [fetchProjects]);

  useEffect(() => {
    const onActiveRepoChanged = (event: Event) => {
      const detail = (event as CustomEvent<{ path?: string }>).detail;
      if (detail?.path) {
        setFetchedActivePath(detail.path);
      }
      void fetchRepos();
    };
    window.addEventListener(ACTIVE_REPO_CHANGED_EVENT, onActiveRepoChanged);
    return () => {
      window.removeEventListener(ACTIVE_REPO_CHANGED_EVENT, onActiveRepoChanged);
    };
  }, [fetchRepos]);

  useEffect(() => {
    api
      .get<{ job_roles: string[]; pillars: string[] }>('/enterprise/lists')
      .then((res) => setOrgPillars(res.pillars ?? []))
      .catch(() => {
        /* silent: no themes configured */
      });
  }, []);

  const handleSwitchRepo = async (targetPath: string) => {
    setSwitchingPath(targetPath);
    setRepoActionError(null);
    try {
      const res = await api.post<ActiveRepoResponse>('/projects/active-repo', { path: targetPath });
      const resolved =
        res && typeof res.active_repo_path === 'string' && res.active_repo_path
          ? res.active_repo_path
          : targetPath;
      setActiveRepoPath(resolved);
      setFetchedActivePath(resolved);
      setRepos((prev) =>
        prev.map((item) => ({
          ...item,
          is_active: item.path === resolved,
        })),
      );
      if (typeof window !== 'undefined') {
        window.dispatchEvent(
          new CustomEvent(ACTIVE_REPO_CHANGED_EVENT, {
            detail: {
              path: resolved,
              ostk_initialized: res?.ostk_initialized,
              ostk_socket_live: res?.ostk_socket_live,
            },
          }),
        );
      }
    } catch (err) {
      const msg =
        err instanceof Error && err.message
          ? err.message
          : 'Could not switch the active repository. Please try again.';
      setRepoActionError(msg);
    } finally {
      setSwitchingPath(null);
    }
  };

  const handleInitOstk = async (repo: DiscoveredRepo) => {
    setInitializingPath(repo.path);
    setRepoActionError(null);
    const isActiveTarget = effectiveActivePath
      ? repo.path === effectiveActivePath
      : repo.is_active;

    try {
      const res = await api.post<OstkInitResponse>('/projects/ostk-init', {
        path: repo.path,
      });
      const nextInitialized = res?.ostk_initialized ?? true;
      const nextSocketLive = Boolean(res?.ostk_socket_live);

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
      );

      await fetchRepos();

      if (isActiveTarget) {
        let resolvedActive = res?.path || repo.path;
        try {
          const activeRes = await api.get<ActiveRepoResponse>('/projects/active-repo');
          if (
            activeRes &&
            typeof activeRes.active_repo_path === 'string' &&
            activeRes.active_repo_path
          ) {
            resolvedActive = activeRes.active_repo_path;
            setFetchedActivePath(resolvedActive);
          }
        } catch {
          // Non-fatal if active-repo refresh fails after successful ostk init.
        }
        setActiveRepoPath(resolvedActive);
        if (typeof window !== 'undefined') {
          window.dispatchEvent(
            new CustomEvent(ACTIVE_REPO_CHANGED_EVENT, {
              detail: {
                path: resolvedActive,
                ostk_initialized: nextInitialized,
                ostk_socket_live: nextSocketLive,
              },
            }),
          );
        }
      }
    } catch (err) {
      const msg =
        err instanceof Error && err.message ? err.message : 'Failed to initialize ostk';
      setRepoActionError(msg);
    } finally {
      setInitializingPath(null);
    }
  };

  const visibleProjects = pillarFilter
    ? projects.filter((p) => p.pillar === pillarFilter)
    : projects;

  return (
    <PageShell title="Projects">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 mb-6 sm:mb-8">
          <div>
            <h1 className="text-2xl sm:text-3xl font-bold mb-1">Projects</h1>
            <p className="text-slate-600 dark:text-slate-400">
              Local folders on your computer that yourOS can read, chat about, and run agents in.
            </p>
          </div>
          <div className="flex items-center gap-3">
            {orgPillars.length > 0 && (
              <div data-testid="pillar-filter" className="flex items-center gap-2">
                <label
                  htmlFor="pillar-filter-select"
                  className="text-xs text-slate-500 dark:text-slate-400"
                >
                  Theme
                </label>
                <select
                  id="pillar-filter-select"
                  data-testid="pillar-filter-select"
                  value={pillarFilter ?? ''}
                  onChange={(e) => setPillarFilter(e.target.value || null)}
                  className="bg-white/60 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-lg px-2 py-1.5 text-sm text-slate-700 dark:text-slate-300 focus:outline-none focus:border-slate-600"
                >
                  <option value="">All themes</option>
                  {orgPillars.map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <button
              onClick={fetchProjects}
              className="flex items-center gap-2 px-4 py-2 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 rounded-lg text-sm text-slate-700 dark:text-slate-300 transition-colors"
            >
              <Icon name="refresh" size={16} />
              Refresh
            </button>
          </div>
        </div>

        {/* Loading state */}
        {loading && projects.length === 0 && repos.length === 0 && (
          <LoadingState variant="spinner" message="Loading projects..." />
        )}

        {/* Error state */}
        {error && (
          <div className="mb-6">
            <ErrorBanner
              message={error}
              action={{ label: 'Try again', onClick: fetchProjects }}
            />
          </div>
        )}

        {/* Managed git repositories (matches the sidebar RepoSwitcher dropdown) */}
        {repos.length > 0 && (
          <section data-testid="managed-repos-section" className="mb-8">
            <div className="flex flex-wrap items-baseline justify-between gap-2 mb-4">
              <div>
                <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
                  Repositories
                </h2>
                <p className="text-sm text-slate-600 dark:text-slate-400">
                  Git folders on your computer that you can switch between or initialize with ostk.
                </p>
              </div>
            </div>

            {repoActionError && (
              <div
                role="alert"
                data-testid="repo-action-error"
                className="mb-4 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-700 dark:text-amber-300"
              >
                {repoActionError}
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {repos.map((repo) => {
                const isActive = effectiveActivePath
                  ? repo.path === effectiveActivePath
                  : repo.is_active;
                const isSwitching = switchingPath === repo.path;
                const isInitializing = initializingPath === repo.path;

                return (
                  <Card key={repo.path} padding="lg">
                    <div className="flex items-start justify-between gap-3 mb-3">
                      <div className="flex items-start gap-3 min-w-0 flex-1">
                        <div
                          className={`w-10 h-10 rounded-xl flex items-center justify-center shrink-0 ${
                            isActive
                              ? 'bg-blue-500/15 text-blue-600 dark:text-blue-400'
                              : 'bg-slate-500/15 text-slate-600 dark:text-slate-400'
                          }`}
                        >
                          <Icon name={isActive ? 'check_circle' : 'folder'} size={20} />
                        </div>
                        <div className="min-w-0 flex-1">
                          <h3 className="text-base font-mono font-semibold truncate text-slate-900 dark:text-white">
                            {repo.name}
                          </h3>
                          <p
                            title={repo.path}
                            className="text-xs text-slate-500 dark:text-slate-400 truncate"
                          >
                            {repo.path}
                          </p>
                        </div>
                      </div>

                      {isActive && (
                        <span
                          data-testid={`repo-active-badge-${repo.name}`}
                          className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-blue-500/15 text-blue-700 dark:text-blue-300 border border-blue-500/30 shrink-0"
                        >
                          Active
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-2 text-xs mb-4">
                      {repo.branch && (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full font-mono bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                          <Icon name="commit" size={13} />
                          {repo.branch}
                        </span>
                      )}

                      {repo.ostk_initialized === true && (
                        <span
                          data-testid={`repo-ostk-badge-${repo.name}`}
                          title={repo.ostk_socket_live ? 'ostk live' : 'ostk initialized'}
                          className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full font-mono font-medium bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30"
                        >
                          {repo.ostk_socket_live && (
                            <span
                              aria-label="ostk live"
                              className="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0"
                            />
                          )}
                          <span>ostk</span>
                        </span>
                      )}

                      {repo.ostk_initialized === false && (
                        <span
                          data-testid={`repo-ostk-badge-${repo.name}`}
                          title="ostk not initialized"
                          className="inline-flex items-center px-2 py-0.5 rounded-full font-mono bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400 border border-slate-200 dark:border-slate-700"
                        >
                          no .ostk
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {!isActive && (
                        <button
                          type="button"
                          data-testid={`switch-repo-${repo.name}`}
                          disabled={isSwitching}
                          onClick={() => {
                            void handleSwitchRepo(repo.path);
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-500 hover:bg-blue-600 text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                        >
                          <Icon name="swap_horiz" size={15} />
                          <span>{isSwitching ? 'Switching...' : 'Switch'}</span>
                        </button>
                      )}

                      {repo.ostk_initialized === false && (
                        <button
                          type="button"
                          data-testid={`repo-init-ostk-${repo.name}`}
                          disabled={isInitializing}
                          onClick={() => {
                            void handleInitOstk(repo);
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                        >
                          <Icon name="bolt" size={15} />
                          <span>{isInitializing ? 'Initializing...' : 'Initialize ostk'}</span>
                        </button>
                      )}
                    </div>
                  </Card>
                );
              })}
            </div>
          </section>
        )}

        {/* Empty state */}
        {!loading && !error && projects.length === 0 && repos.length === 0 && (
          <EmptyState
            icon="folder_open"
            title="No projects yet"
            description="Add a folder to your workspace on this computer and it will appear here."
          />
        )}

        {/* Workspace folders subheading (shown when Repositories section is also present) */}
        {repos.length > 0 && visibleProjects.length > 0 && (
          <div className="mb-4">
            <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
              Workspace folders
            </h2>
            <p className="text-sm text-slate-600 dark:text-slate-400">
              Folders inside your active workspace on this computer. Click any folder for quick actions.
            </p>
          </div>
        )}

        {/* Project cards */}
        {visibleProjects.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            {visibleProjects.map((project) => {
              const cfg = typeConfig[project.project_type] || typeConfig.folder;
              const isSelected = selectedProjectPath === project.path;
              const isAlreadyActiveRepo = effectiveActivePath === project.path;
              const isSwitchingThis = switchingPath === project.path;
              const handleToggleSelect = () => {
                setSelectedProjectPath((prev) => (prev === project.path ? null : project.path));
              };
              const handleCopyPath = (e: React.MouseEvent) => {
                e.stopPropagation();
                if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
                  void navigator.clipboard.writeText(project.path).catch(() => {});
                }
                setCopiedProjectPath(project.path);
                window.setTimeout(() => {
                  setCopiedProjectPath((curr) => (curr === project.path ? null : curr));
                }, 1800);
              };
              const handleAskInChat = (e: React.MouseEvent) => {
                e.stopPropagation();
                setChatPrefill(`Let's look at the ${project.name} folder (${project.path}). `);
                setChatOpen(true);
              };
              return (
                <Card
                  key={project.name}
                  hover
                  padding="lg"
                  onClick={handleToggleSelect}
                  className={`cursor-pointer text-left transition-all ${
                    isSelected ? 'ring-2 ring-blue-500/50 border-blue-500/40' : ''
                  }`}
                >
                  <div
                    role="button"
                    tabIndex={0}
                    data-testid={`project-card-${project.name}`}
                    aria-expanded={isSelected}
                    onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleToggleSelect();
                      }
                    }}
                    className="focus:outline-none"
                  >
                  {/* Top row: icon + name */}
                  <div className="flex items-start gap-4 mb-4">
                    <div
                      className={`w-12 h-12 rounded-xl flex items-center justify-center shrink-0 ${cfg.color}`}
                    >
                      <Icon name={cfg.icon} size={24} />
                    </div>
                    <div className="min-w-0 flex-1">
                      <h3 className="text-lg font-semibold truncate">{project.name}</h3>
                      <p title={project.path} className="text-sm text-slate-500 truncate">
                        {project.path}
                      </p>
                    </div>
                    <Icon
                      name={isSelected ? 'expand_less' : 'expand_more'}
                      size={18}
                      className="text-slate-400 shrink-0 mt-1"
                    />
                  </div>

                  {/* Description */}
                  {project.description && (
                    <p className="text-sm text-slate-600 dark:text-slate-400 mb-4 line-clamp-2">
                      {project.description}
                    </p>
                  )}

                  {/* Metadata row */}
                  <div className="flex items-center gap-4 text-xs text-slate-500">
                    {/* Type badge */}
                    <span
                      className={`px-2 py-0.5 rounded-full font-medium ${cfg.color}`}
                    >
                      {cfg.label}
                    </span>

                    {/* Theme chip, only when the project is tagged */}
                    {project.pillar && (
                      <span
                        data-testid={`pillar-chip-${project.name}`}
                        className="px-2 py-0.5 rounded-full font-medium bg-teal-500/20 text-teal-600 dark:text-teal-400"
                      >
                        {project.pillar}
                      </span>
                    )}

                    {/* File count */}
                    <span className="flex items-center gap-1">
                      <Icon name="description" size={14} />
                      {project.file_count} {project.file_count === 1 ? 'item' : 'items'}
                    </span>

                    {/* Git badge */}
                    {project.has_git && (
                      <span className="flex items-center gap-1 text-green-600 dark:text-green-400">
                        <Icon name="commit" size={14} />
                        git
                      </span>
                    )}

                    {/* Last modified */}
                    {project.last_modified && (
                      <span className="ml-auto">{formatRelative(project.last_modified)}</span>
                    )}
                  </div>
                  </div>

                  {/* Expanded quick actions when clicked */}
                  {isSelected && (
                    <div
                      data-testid={`project-actions-${project.name}`}
                      onClick={(e) => e.stopPropagation()}
                      className="mt-4 pt-3 border-t border-slate-200 dark:border-slate-700/80 space-y-2.5"
                    >
                      <p className="text-xs text-slate-500 dark:text-slate-400 break-all">
                        <span className="font-medium text-slate-700 dark:text-slate-300">
                          Folder on this computer:{' '}
                        </span>
                        <span className="font-mono">{project.path}</span>
                      </p>
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          data-testid={`project-ask-chat-${project.name}`}
                          onClick={handleAskInChat}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-500 hover:bg-blue-600 text-white transition-colors cursor-pointer"
                        >
                          <Icon name="chat" size={14} />
                          <span>Ask in chat</span>
                        </button>
                        {project.has_git && !isAlreadyActiveRepo && (
                          <button
                            type="button"
                            data-testid={`project-switch-${project.name}`}
                            disabled={isSwitchingThis}
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleSwitchRepo(project.path);
                            }}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50"
                          >
                            <Icon name="swap_horiz" size={14} />
                            <span>{isSwitchingThis ? 'Switching...' : 'Use as active folder'}</span>
                          </button>
                        )}
                        <button
                          type="button"
                          data-testid={`project-copy-path-${project.name}`}
                          onClick={handleCopyPath}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-300 transition-colors cursor-pointer"
                        >
                          <Icon name={copiedProjectPath === project.path ? 'check' : 'content_copy'} size={14} />
                          <span>{copiedProjectPath === project.path ? 'Copied!' : 'Copy path'}</span>
                        </button>
                      </div>
                    </div>
                  )}
                </Card>
              );
            })}
          </div>
        )}

        {/* Summary footer */}
        {projects.length > 0 && (
          <div className="mt-8 text-sm text-slate-500 text-center">
            {projects.length} {projects.length === 1 ? 'project' : 'projects'} in workspace
          </div>
        )}
    </PageShell>
  );
}
