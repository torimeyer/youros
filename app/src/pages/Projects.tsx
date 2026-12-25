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

interface DeleteProjectResponse {
  deleted: boolean;
  name: string;
  original_path: string;
  trash_path: string;
}

interface BulkDeleteProjectsResponse {
  deleted: Array<{
    name: string;
    original_path: string;
    trash_path: string;
  }>;
  failed: Array<{
    name: string;
    reason: string;
  }>;
  deleted_count: number;
  failed_count: number;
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
  // Safe Move-to-Trash and bulk delete state.
  const [bulkMode, setBulkMode] = useState(false);
  const [bulkSelected, setBulkSelected] = useState<Set<string>>(() => new Set());
  const [deleteModalTargets, setDeleteModalTargets] = useState<Project[] | null>(null);
  const [deleteModalMode, setDeleteModalMode] = useState<'single' | 'bulk'>('single');
  const [deleting, setDeleting] = useState(false);
  const [deleteBanner, setDeleteBanner] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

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

  const selectedBulkProjects = visibleProjects.filter((p) => bulkSelected.has(p.name));

  useEffect(() => {
    if (!deleteModalTargets) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !deleting) {
        setDeleteModalTargets(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [deleteModalTargets, deleting]);

  const handleToggleBulkMode = () => {
    setDeleteError(null);
    if (bulkMode) {
      setBulkMode(false);
      setBulkSelected(new Set());
    } else {
      setSelectedProjectPath(null);
      setBulkMode(true);
      setBulkSelected(new Set());
    }
  };

  const handleToggleBulkSelect = (name: string) => {
    setBulkSelected((prev) => {
      const next = new Set(prev);
      if (next.has(name)) {
        next.delete(name);
      } else {
        next.add(name);
      }
      return next;
    });
  };

  const handleSelectAllBulk = () => {
    setBulkSelected(new Set(visibleProjects.map((p) => p.name)));
  };

  const handleClearBulk = () => {
    setBulkSelected(new Set());
  };

  const openSingleDeleteModal = (project: Project) => {
    setDeleteError(null);
    setDeleteModalMode('single');
    setDeleteModalTargets([project]);
  };

  const openBulkDeleteModal = () => {
    if (selectedBulkProjects.length === 0) return;
    setDeleteError(null);
    setDeleteModalMode('bulk');
    setDeleteModalTargets(selectedBulkProjects);
  };

  const closeDeleteModal = () => {
    if (deleting) return;
    setDeleteModalTargets(null);
  };

  const handleConfirmDelete = async () => {
    if (!deleteModalTargets || deleteModalTargets.length === 0) return;
    setDeleting(true);
    setDeleteBanner(null);
    setDeleteError(null);

    try {
      if (deleteModalMode === 'single' && deleteModalTargets.length === 1) {
        const target = deleteModalTargets[0];
        await api.delete<DeleteProjectResponse>(
          `/projects/${encodeURIComponent(target.name)}?confirm=true`,
        );
        setProjects((prev) => prev.filter((p) => p.name !== target.name));
        setSelectedProjectPath((prev) => (prev === target.path ? null : prev));
        setBulkSelected((prev) => {
          if (!prev.has(target.name)) return prev;
          const next = new Set(prev);
          next.delete(target.name);
          return next;
        });
        setDeleteModalTargets(null);
        setDeleteBanner(`Moved "${target.name}" to Trash. You can recover it from Trash anytime.`);
      } else {
        const names = deleteModalTargets.map((p) => p.name);
        const res = await api.post<BulkDeleteProjectsResponse>('/projects/bulk-delete', {
          names,
          confirm: true,
        });
        const deletedList = Array.isArray(res?.deleted) ? res.deleted : [];
        const failedList = Array.isArray(res?.failed) ? res.failed : [];
        const deletedNames = new Set(deletedList.map((item) => item.name));

        if (deletedNames.size > 0) {
          const deletedPaths = new Set(
            deleteModalTargets
              .filter((p) => deletedNames.has(p.name))
              .map((p) => p.path),
          );
          setProjects((prev) => prev.filter((p) => !deletedNames.has(p.name)));
          setSelectedProjectPath((prev) => (prev && deletedPaths.has(prev) ? null : prev));
        }

        setBulkMode(false);
        setBulkSelected(new Set());
        setDeleteModalTargets(null);

        if (deletedNames.size > 0) {
          const movedLabel =
            deletedNames.size === 1 ? '1 folder' : `${deletedNames.size} folders`;
          if (failedList.length > 0) {
            const skippedSummary = failedList
              .map((item) => `${item.name} (${item.reason})`)
              .join('; ');
            setDeleteBanner(
              `Moved ${movedLabel} to Trash. Skipped ${failedList.length}: ${skippedSummary}`,
            );
          } else {
            setDeleteBanner(
              `Moved ${movedLabel} to Trash. You can recover them from Trash anytime.`,
            );
          }
        } else if (failedList.length > 0) {
          const failedSummary = failedList
            .map((item) => `${item.name}: ${item.reason}`)
            .join('; ');
          setDeleteError(`Could not move selected folders to Trash: ${failedSummary}`);
        }
      }
    } catch (err) {
      const msg =
        err instanceof Error && err.message
          ? err.message
          : 'Could not move folder to Trash. Please try again.';
      setDeleteError(msg);
      setDeleteModalTargets(null);
    } finally {
      setDeleting(false);
    }
  };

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

        {/* Delete confirmation banner */}
        {deleteBanner && (
          <div
            data-testid="projects-delete-banner"
            className="mb-4 flex items-start justify-between gap-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-800 dark:text-emerald-200"
          >
            <div className="flex items-start gap-2 min-w-0">
              <Icon name="check_circle" size={18} className="shrink-0 mt-0.5 text-emerald-600 dark:text-emerald-400" />
              <span>{deleteBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setDeleteBanner(null)}
              aria-label="Dismiss notification"
              className="text-emerald-700 dark:text-emerald-300 hover:opacity-80 shrink-0 cursor-pointer"
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        )}

        {/* Delete error banner */}
        {deleteError && (
          <div
            role="alert"
            data-testid="projects-delete-error"
            className="mb-4 flex items-start justify-between gap-3 rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-3 text-sm text-red-700 dark:text-red-300"
          >
            <div className="flex items-start gap-2 min-w-0">
              <Icon name="error" size={18} className="shrink-0 mt-0.5 text-red-600 dark:text-red-400" />
              <span>{deleteError}</span>
            </div>
            <button
              type="button"
              onClick={() => setDeleteError(null)}
              aria-label="Dismiss error"
              className="text-red-700 dark:text-red-300 hover:opacity-80 shrink-0 cursor-pointer"
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        )}

        {/* Workspace folders header and bulk selection toggle */}
        {visibleProjects.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            {repos.length > 0 ? (
              <div>
                <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
                  Workspace folders
                </h2>
                <p className="text-sm text-slate-600 dark:text-slate-400">
                  Folders inside your active workspace on this computer. Click any folder for quick actions.
                </p>
              </div>
            ) : (
              <div />
            )}
            <button
              type="button"
              data-testid="projects-bulk-select-toggle"
              onClick={handleToggleBulkMode}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors cursor-pointer ${
                bulkMode
                  ? 'border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300'
                  : 'border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-300'
              }`}
            >
              <Icon name={bulkMode ? 'check' : 'checklist'} size={15} />
              <span>{bulkMode ? 'Done selecting' : 'Select multiple'}</span>
            </button>
          </div>
        )}

        {/* Bulk action bar */}
        {bulkMode && visibleProjects.length > 0 && (
          <div
            data-testid="projects-bulk-bar"
            className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900/80 px-4 py-3"
          >
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <span className="font-medium text-slate-800 dark:text-slate-200">
                {selectedBulkProjects.length} selected
              </span>
              <button
                type="button"
                onClick={handleSelectAllBulk}
                className="text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
              >
                Select all
              </button>
              <button
                type="button"
                onClick={handleClearBulk}
                className="text-xs font-medium text-slate-600 dark:text-slate-400 hover:underline cursor-pointer"
              >
                Clear
              </button>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                data-testid="projects-bulk-delete-btn"
                disabled={selectedBulkProjects.length === 0}
                onClick={openBulkDeleteModal}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-red-600 hover:bg-red-700 text-white transition-colors cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
              >
                <Icon name="delete" size={15} />
                <span>Move selected to Trash ({selectedBulkProjects.length})</span>
              </button>
              <button
                type="button"
                onClick={handleToggleBulkMode}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 transition-colors cursor-pointer"
              >
                Done
              </button>
            </div>
          </div>
        )}

        {/* Project cards */}
        {visibleProjects.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            {visibleProjects.map((project) => {
              const cfg = typeConfig[project.project_type] || typeConfig.folder;
              const isSelected = !bulkMode && selectedProjectPath === project.path;
              const isBulkChecked = bulkMode && bulkSelected.has(project.name);
              const isAlreadyActiveRepo = effectiveActivePath === project.path;
              const isSwitchingThis = switchingPath === project.path;
              const handleCardActivate = () => {
                if (bulkMode) {
                  handleToggleBulkSelect(project.name);
                  return;
                }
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
                  onClick={handleCardActivate}
                  className={`cursor-pointer text-left transition-all ${
                    isSelected || isBulkChecked
                      ? 'ring-2 ring-blue-500/50 border-blue-500/40'
                      : ''
                  }`}
                >
                  <div
                    role="button"
                    tabIndex={0}
                    data-testid={`project-card-${project.name}`}
                    aria-expanded={bulkMode ? undefined : isSelected}
                    onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleCardActivate();
                      }
                    }}
                    className="focus:outline-none"
                  >
                  {/* Top row: optional bulk checkbox + icon + name + actions */}
                  <div className="flex items-start gap-4 mb-4">
                    {bulkMode && (
                      <input
                        type="checkbox"
                        data-testid={`project-select-checkbox-${project.name}`}
                        aria-label={`Select ${project.name}`}
                        checked={isBulkChecked}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => handleToggleBulkSelect(project.name)}
                        className="mt-3.5 h-4 w-4 rounded border-slate-300 dark:border-slate-600 text-blue-600 focus:ring-blue-500 shrink-0 cursor-pointer"
                      />
                    )}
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
                    {!bulkMode && (
                      <div className="flex items-center gap-1 shrink-0 mt-0.5">
                        <button
                          type="button"
                          data-testid={`project-delete-btn-${project.name}`}
                          aria-label={`Move ${project.name} to Trash`}
                          title="Move folder to Trash"
                          onClick={(e) => {
                            e.stopPropagation();
                            openSingleDeleteModal(project);
                          }}
                          onKeyDown={(e) => e.stopPropagation()}
                          className="p-1 rounded-md text-slate-400 hover:text-red-600 dark:hover:text-red-400 hover:bg-red-500/10 transition-colors cursor-pointer"
                        >
                          <Icon name="delete" size={16} />
                        </button>
                        <Icon
                          name={isSelected ? 'expand_less' : 'expand_more'}
                          size={18}
                          className="text-slate-400 shrink-0"
                        />
                      </div>
                    )}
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
                        <button
                          type="button"
                          data-testid={`project-actions-delete-${project.name}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            openSingleDeleteModal(project);
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-red-500/30 bg-red-500/10 hover:bg-red-500/20 text-red-700 dark:text-red-300 transition-colors cursor-pointer"
                        >
                          <Icon name="delete" size={14} />
                          <span>Move to Trash</span>
                        </button>
                      </div>
                    </div>
                  )}
                </Card>
              );
            })}
          </div>
        )}

        {/* Confirmation modal for moving project folder(s) to Trash */}
        {deleteModalTargets && deleteModalTargets.length > 0 && (
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 backdrop-blur-xs p-4"
            onClick={closeDeleteModal}
          >
            <div
              role="dialog"
              aria-modal="true"
              aria-labelledby="project-delete-modal-title"
              data-testid="project-delete-modal"
              onClick={(e) => e.stopPropagation()}
              className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-6 shadow-xl"
            >
              <div className="flex items-start gap-3 mb-3">
                <div className="w-10 h-10 rounded-xl bg-red-500/15 text-red-600 dark:text-red-400 flex items-center justify-center shrink-0">
                  <Icon name="delete" size={20} />
                </div>
                <div className="min-w-0 flex-1">
                  <h2
                    id="project-delete-modal-title"
                    className="text-lg font-semibold text-slate-900 dark:text-white"
                  >
                    {deleteModalMode === 'single' || deleteModalTargets.length === 1
                      ? `Move "${deleteModalTargets[0].name}" to Trash?`
                      : `Move ${deleteModalTargets.length} folders to Trash?`}
                  </h2>
                  <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">
                    This moves the folder on your computer to your Trash so you can recover it anytime.
                  </p>
                </div>
              </div>

              <div className="mt-4 mb-6 max-h-48 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 p-3 space-y-2">
                {deleteModalTargets.map((target) => (
                  <div key={target.name} className="text-xs">
                    <div className="font-semibold text-slate-800 dark:text-slate-200">
                      {target.name}
                    </div>
                    <div className="font-mono text-slate-500 dark:text-slate-400 break-all">
                      {target.path}
                    </div>
                  </div>
                ))}
              </div>

              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  data-testid="project-delete-cancel-btn"
                  disabled={deleting}
                  onClick={closeDeleteModal}
                  className="px-4 py-2 rounded-lg text-sm font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition-colors cursor-pointer disabled:opacity-50"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  data-testid="project-delete-confirm-btn"
                  disabled={deleting}
                  onClick={() => {
                    void handleConfirmDelete();
                  }}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-sm font-medium bg-red-600 hover:bg-red-700 text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <Icon name="delete" size={16} />
                  <span>{deleting ? 'Moving...' : 'Move to Trash'}</span>
                </button>
              </div>
            </div>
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
