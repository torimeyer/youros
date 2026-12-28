import { useState, useEffect, useCallback, useMemo } from 'react';
import { formatRelative } from '../lib/time';
import Icon from '../components/Icon';
import PageShell from '../components/PageShell';
import {
  Button,
  EmptyState,
  ErrorBanner,
  FilterTabs,
  LoadingState,
  PageExplainer,
  PageHeader,
} from '../components/ui';
import { api } from '../lib/api';
import { reportError } from '../lib/reportError';
import { useAppStore } from '../stores/app';
import {
  ACTIVE_REPO_CHANGED_EVENT,
  type DiscoveredRepo,
} from '../components/RepoSwitcher';
import {
  getHiddenProjectPaths,
  hideProjectPath,
  unhideProjectPath,
  HIDDEN_PROJECTS_CHANGED_EVENT,
} from '../lib/hiddenProjects';
import {
  getProjectDisplayName,
  getProjectPrefs,
  isProjectPinned,
  PROJECT_PREFS_CHANGED_EVENT,
  recordRecentProject,
  setProjectNickname,
  toggleProjectPin,
  type ProjectPrefs,
} from '../lib/projectPrefs';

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

type ProjectsTab = 'all' | 'repos' | 'folders';

const typeConfig: Record<string, { icon: string; color: string; label: string }> = {
  node: { icon: 'javascript', color: 'bg-yellow-500/20 text-yellow-600 dark:text-yellow-400', label: 'Node.js' },
  python: { icon: 'code', color: 'bg-blue-500/20 text-blue-600 dark:text-blue-400', label: 'Python' },
  rust: { icon: 'memory', color: 'bg-orange-500/20 text-orange-600 dark:text-orange-400', label: 'Rust' },
  go: { icon: 'speed', color: 'bg-cyan-500/20 text-cyan-600 dark:text-cyan-400', label: 'Go' },
  folder: { icon: 'folder', color: 'bg-slate-500/20 text-slate-600 dark:text-slate-400', label: 'Folder' },
};

function getOpenFolderLabel(): string {
  if (typeof navigator === 'undefined') return 'Open in Files';
  const platform = `${navigator.platform ?? ''} ${navigator.userAgent ?? ''}`.toLowerCase();
  if (platform.includes('mac')) return 'Open in Finder';
  if (platform.includes('win')) return 'Open in Explorer';
  return 'Open in Files';
}

export default function Projects() {
  const activeRepoPath = useAppStore((s) => s.activeRepoPath);
  const setActiveRepoPath = useAppStore((s) => s.setActiveRepoPath);
  const setChatOpen = useAppStore((s) => s.setChatOpen);
  const setChatPrefill = useAppStore((s) => s.setChatPrefill);
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled);
  const enterpriseRuntimeReady = useAppStore((s) => s.enterpriseRuntimeReady);

  const [projects, setProjects] = useState<Project[]>([]);
  const [repos, setRepos] = useState<DiscoveredRepo[]>([]);
  const [fetchedActivePath, setFetchedActivePath] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [switchingPath, setSwitchingPath] = useState<string | null>(null);
  const [initializingPath, setInitializingPath] = useState<string | null>(null);
  const [openingPath, setOpeningPath] = useState<string | null>(null);
  const [repoActionError, setRepoActionError] = useState<string | null>(null);
  const [selectedProjectPath, setSelectedProjectPath] = useState<string | null>(null);
  const [copiedProjectPath, setCopiedProjectPath] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [activeTab, setActiveTab] = useState<ProjectsTab>('all');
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
  const [hiddenPaths, setHiddenPaths] = useState<string[]>(() => getHiddenProjectPaths());
  const [hiddenSectionOpen, setHiddenSectionOpen] = useState(false);
  const [projectPrefs, setProjectPrefs] = useState<ProjectPrefs>(() => getProjectPrefs());
  const [editingNicknamePath, setEditingNicknamePath] = useState<string | null>(null);
  const [nicknameDraft, setNicknameDraft] = useState('');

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
    const onHiddenProjectsChanged = () => {
      setHiddenPaths(getHiddenProjectPaths());
    };
    const onProjectPrefsChanged = () => {
      setProjectPrefs(getProjectPrefs());
    };
    window.addEventListener(HIDDEN_PROJECTS_CHANGED_EVENT, onHiddenProjectsChanged);
    window.addEventListener(PROJECT_PREFS_CHANGED_EVENT, onProjectPrefsChanged);
    return () => {
      window.removeEventListener(HIDDEN_PROJECTS_CHANGED_EVENT, onHiddenProjectsChanged);
      window.removeEventListener(PROJECT_PREFS_CHANGED_EVENT, onProjectPrefsChanged);
    };
  }, []);

  useEffect(() => {
    if (!enterpriseEnabled || !enterpriseRuntimeReady) {
      setOrgPillars([]);
      setPillarFilter(null);
      return;
    }
    let cancelled = false;
    api
      .get<{ job_roles: string[]; pillars: string[] }>('/enterprise/lists')
      .then((res) => {
        if (!cancelled) setOrgPillars(res.pillars ?? []);
      })
      .catch(() => {
        if (!cancelled) setOrgPillars([]);
      });
    return () => {
      cancelled = true;
    };
  }, [enterpriseEnabled, enterpriseRuntimeReady]);

  const handleSwitchRepo = async (targetPath: string) => {
    setSwitchingPath(targetPath);
    setRepoActionError(null);
    try {
      const res = await api.post<ActiveRepoResponse>('/projects/active-repo', { path: targetPath });
      const resolved =
        res && typeof res.active_repo_path === 'string' && res.active_repo_path
          ? res.active_repo_path
          : targetPath;
      setProjectPrefs(recordRecentProject(resolved));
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
        err instanceof Error && err.message ? err.message : 'Failed to enable task & agent tracking';
      setRepoActionError(msg);
    } finally {
      setInitializingPath(null);
    }
  };

  const handleHideRepo = (path: string) => {
    setHiddenPaths(hideProjectPath(path));
  };

  const handleOpenFolder = async (targetPath: string) => {
    setOpeningPath(targetPath);
    setRepoActionError(null);
    try {
      await api.post('/projects/open-folder', { path: targetPath });
    } catch (err) {
      const msg =
        err instanceof Error && err.message
          ? err.message
          : 'Could not open folder in your file manager. Please try again.';
      setRepoActionError(msg);
    } finally {
      setOpeningPath(null);
    }
  };

  const openFolderLabel = getOpenFolderLabel();

  const handleUnhideRepo = (path: string) => {
    setHiddenPaths(unhideProjectPath(path));
  };

  const handleTogglePin = (path: string) => {
    setProjectPrefs(toggleProjectPin(path));
  };

  const handleStartRename = (path: string, fallbackName: string) => {
    setEditingNicknamePath(path);
    setNicknameDraft(getProjectDisplayName(path, fallbackName, projectPrefs.nicknames));
  };

  const handleSaveRename = (path: string) => {
    setProjectPrefs(setProjectNickname(path, nicknameDraft));
    setEditingNicknamePath(null);
    setNicknameDraft('');
  };

  const handleResetRename = (path: string) => {
    setProjectPrefs(setProjectNickname(path, ''));
    if (editingNicknamePath === path) {
      setEditingNicknamePath(null);
      setNicknameDraft('');
    }
  };

  const handleCancelRename = () => {
    setEditingNicknamePath(null);
    setNicknameDraft('');
  };

  const normalizedQuery = searchQuery.trim().toLowerCase();

  const { visibleRepos, hiddenRepos } = useMemo(() => {
    const hiddenSet = new Set(hiddenPaths);
    const visible: DiscoveredRepo[] = [];
    const hidden: DiscoveredRepo[] = [];
    for (const repo of repos) {
      const isActive = effectiveActivePath
        ? repo.path === effectiveActivePath
        : repo.is_active;
      if (!isActive && hiddenSet.has(repo.path)) {
        hidden.push(repo);
      } else {
        visible.push(repo);
      }
    }
    return { visibleRepos: visible, hiddenRepos: hidden };
  }, [repos, effectiveActivePath, hiddenPaths]);

  const filteredRepos = useMemo(() => {
    if (!normalizedQuery) return visibleRepos;
    return visibleRepos.filter((repo) => {
      const displayName = getProjectDisplayName(repo.path, repo.name, projectPrefs.nicknames);
      const displayMatch = displayName.toLowerCase().includes(normalizedQuery);
      const nameMatch = repo.name.toLowerCase().includes(normalizedQuery);
      const pathMatch = repo.path.toLowerCase().includes(normalizedQuery);
      const branchMatch = (repo.branch ?? '').toLowerCase().includes(normalizedQuery);
      return displayMatch || nameMatch || pathMatch || branchMatch;
    });
  }, [visibleRepos, normalizedQuery, projectPrefs.nicknames]);

  const visibleProjects = useMemo(() => {
    return projects.filter((p) => {
      if (pillarFilter && p.pillar !== pillarFilter) return false;
      if (!normalizedQuery) return true;
      const cfg = typeConfig[p.project_type] || typeConfig.folder;
      const displayName = getProjectDisplayName(p.path, p.name, projectPrefs.nicknames);
      return (
        displayName.toLowerCase().includes(normalizedQuery) ||
        p.name.toLowerCase().includes(normalizedQuery) ||
        p.path.toLowerCase().includes(normalizedQuery) ||
        (p.description ?? '').toLowerCase().includes(normalizedQuery) ||
        (p.pillar ?? '').toLowerCase().includes(normalizedQuery) ||
        cfg.label.toLowerCase().includes(normalizedQuery)
      );
    });
  }, [projects, pillarFilter, normalizedQuery, projectPrefs.nicknames]);

  const hasBothSections = repos.length > 0 && projects.length > 0;
  const showReposSection =
    repos.length > 0 &&
    (!hasBothSections || activeTab === 'all' || activeTab === 'repos');
  const showFoldersSection =
    projects.length > 0 &&
    (!hasBothSections || activeTab === 'all' || activeTab === 'folders');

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

  const hasAnyItems = projects.length > 0 || repos.length > 0;
  const visibleTotalInActiveView =
    (showReposSection ? filteredRepos.length : 0) +
    (showFoldersSection ? visibleProjects.length : 0);
  const isFilteredEmpty =
    !loading &&
    !error &&
    hasAnyItems &&
    visibleTotalInActiveView === 0 &&
    (Boolean(normalizedQuery) || Boolean(pillarFilter));

  return (
    <PageShell title="Projects">
      <PageHeader
        title="Projects"
        className="mb-4"
        secondaryActions={
          <div className="flex flex-wrap items-center gap-2">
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
            <Button variant="secondary" size="sm" icon="refresh" onClick={fetchProjects}>
              Refresh
            </Button>
          </div>
        }
      />

      <PageExplainer
        description="Local folders on your computer that yourOS can read, chat about, and run agents in."
        chatHint="Switch folders here or ask an AI to look at any folder in chat."
        className="mb-4"
      />

      {/* Search bar */}
      <div className="relative mb-4">
        <Icon
          name="search"
          size={18}
          className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400 dark:text-slate-500 pointer-events-none"
        />
        <input
          type="text"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          placeholder="Search folders..."
          aria-label="Search folders"
          data-testid="projects-search-input"
          className="w-full bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl pl-10 pr-9 py-2.5 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-blue-500/60 transition-colors"
        />
        {searchQuery && (
          <button
            type="button"
            onClick={() => setSearchQuery('')}
            aria-label="Clear search"
            data-testid="projects-search-clear"
            className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
          >
            <Icon name="close" size={16} />
          </button>
        )}
      </div>

      {/* Section filter pills when both Repositories and Workspace folders exist */}
      {hasBothSections && (
        <FilterTabs
          variant="pills"
          fullWidth
          ariaLabel="Filter project sections"
          activeId={activeTab}
          onChange={(id) => setActiveTab(id as ProjectsTab)}
          className="mb-5"
          items={[
            {
              id: 'all',
              label: 'All',
              count: filteredRepos.length + visibleProjects.length,
              testId: 'projects-tab-all',
            },
            {
              id: 'repos',
              label: 'Repositories',
              icon: 'commit',
              count: filteredRepos.length,
              testId: 'projects-tab-repos',
            },
            {
              id: 'folders',
              label: 'Folders',
              icon: 'folder',
              count: visibleProjects.length,
              testId: 'projects-tab-folders',
            },
          ]}
        />
      )}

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

      {/* Delete confirmation banner */}
      {deleteBanner && (
        <div
          data-testid="projects-delete-banner"
          className="mb-4 flex items-start justify-between gap-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-800 dark:text-emerald-200"
        >
          <div className="flex items-start gap-2 min-w-0">
            <Icon
              name="check_circle"
              size={18}
              className="shrink-0 mt-0.5 text-emerald-600 dark:text-emerald-400"
            />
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
            <Icon
              name="error"
              size={18}
              className="shrink-0 mt-0.5 text-red-600 dark:text-red-400"
            />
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

      {/* Managed git repositories (stacked single-column rows) */}
      {showReposSection && filteredRepos.length > 0 && (
        <section data-testid="managed-repos-section" className="mb-8">
          <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
            <div>
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                Repositories
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                Git folders on your computer that you can switch between or enable task & agent tracking on.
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

          <div className="space-y-2.5">
            {filteredRepos.map((repo) => {
              const isActive = effectiveActivePath
                ? repo.path === effectiveActivePath
                : repo.is_active;
              const isSwitching = switchingPath === repo.path;
              const isInitializing = initializingPath === repo.path;
              const isOpening = openingPath === repo.path;
              const displayName = getProjectDisplayName(
                repo.path,
                repo.name,
                projectPrefs.nicknames,
              );
              const hasNickname = displayName !== repo.name;
              const isPinned = isProjectPinned(repo.path, projectPrefs);
              const isEditingName = editingNicknamePath === repo.path;

              return (
                <div
                  key={repo.path}
                  data-repo-path={repo.path}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/50 px-4 py-3.5 hover:border-slate-300 dark:hover:border-slate-700 transition-colors"
                >
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                    <div className="flex items-start gap-3 min-w-0 flex-1">
                      <div
                        className={`w-9 h-9 rounded-lg flex items-center justify-center shrink-0 mt-0.5 ${
                          isActive
                            ? 'bg-blue-500/15 text-blue-600 dark:text-blue-400'
                            : 'bg-slate-500/15 text-slate-600 dark:text-slate-400'
                        }`}
                      >
                        <Icon name={isActive ? 'check_circle' : 'folder'} size={18} />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <h3 className="text-sm font-mono font-semibold text-slate-900 dark:text-white truncate">
                            {displayName}
                          </h3>
                          {isPinned && (
                            <Icon
                              name="star"
                              filled
                              size={14}
                              className="text-amber-500 dark:text-amber-400 shrink-0"
                            />
                          )}
                        </div>
                        {hasNickname && (
                          <p className="text-xs font-mono text-slate-500 dark:text-slate-400 mt-0.5">
                            Folder: {repo.name}
                          </p>
                        )}
                        <p
                          title={repo.path}
                          className="text-xs font-mono text-slate-500 dark:text-slate-400 break-all mt-0.5"
                        >
                          {repo.path}
                        </p>
                        <div className="flex flex-wrap items-center gap-2 text-xs mt-2">
                          {repo.branch && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full font-mono bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                              <Icon name="commit" size={13} />
                              {repo.branch}
                            </span>
                          )}

                          {repo.ostk_initialized === true && (
                            <span
                              data-testid={`repo-ostk-badge-${repo.name}`}
                              title={repo.ostk_socket_live ? 'Tracking live' : 'Tracking enabled'}
                              className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full font-mono font-medium bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30"
                            >
                              {repo.ostk_socket_live && (
                                <span
                                  aria-label="Tracking live"
                                  className="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0"
                                />
                              )}
                              <span>Tracking enabled</span>
                            </span>
                          )}

                          {repo.ostk_initialized === false && (
                            <span
                              data-testid={`repo-ostk-badge-${repo.name}`}
                              title="Task & agent tracking not enabled"
                              className="inline-flex items-center px-2 py-0.5 rounded-full font-mono bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400 border border-slate-200 dark:border-slate-700"
                            >
                              Not tracked
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 shrink-0 sm:pl-2">
                      {isActive && (
                        <span
                          data-testid={`repo-active-badge-${repo.name}`}
                          className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-medium bg-blue-500/15 text-blue-700 dark:text-blue-300 border border-blue-500/30 shrink-0"
                        >
                          Active
                        </span>
                      )}

                      {!isActive && (
                        <button
                          type="button"
                          data-testid={`switch-repo-${repo.name}`}
                          disabled={isSwitching}
                          onClick={() => {
                            void handleSwitchRepo(repo.path);
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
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
                          <span>{isInitializing ? 'Enabling...' : 'Enable task & agent tracking'}</span>
                        </button>
                      )}

                      <button
                        type="button"
                        data-testid={`pin-repo-${repo.name}`}
                        data-repo-path={repo.path}
                        aria-pressed={isPinned}
                        title={isPinned ? 'Unpin favorite' : 'Pin to favorites'}
                        onClick={() => handleTogglePin(repo.path)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border transition-colors cursor-pointer ${
                          isPinned
                            ? 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 hover:bg-amber-500/20'
                            : 'border-slate-200 dark:border-slate-700 bg-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                        }`}
                      >
                        <Icon name="star" filled={isPinned} size={14} />
                        <span>{isPinned ? 'Unpin' : 'Pin'}</span>
                      </button>

                      <button
                        type="button"
                        data-testid={`rename-repo-${repo.name}`}
                        data-repo-path={repo.path}
                        title="Change display name in yourOS (does not rename the folder on disk)"
                        onClick={() => handleStartRename(repo.path, repo.name)}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 transition-colors cursor-pointer"
                      >
                        <Icon name="edit" size={14} />
                        <span>Rename display name</span>
                      </button>

                      {hasNickname && !isEditingName && (
                        <button
                          type="button"
                          data-testid={`reset-name-repo-${repo.name}`}
                          data-repo-path={repo.path}
                          title="Restore original folder name"
                          onClick={() => handleResetRename(repo.path)}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 transition-colors cursor-pointer"
                        >
                          <Icon name="undo" size={14} />
                          <span>Reset name</span>
                        </button>
                      )}

                      <button
                        type="button"
                        data-testid={`open-folder-repo-${repo.name}`}
                        title={openFolderLabel}
                        disabled={isOpening}
                        onClick={() => {
                          void handleOpenFolder(repo.path);
                        }}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                      >
                        <Icon name="folder_open" size={14} />
                        <span>{openFolderLabel}</span>
                      </button>

                      {!isActive && (
                        <button
                          type="button"
                          data-testid={`hide-repo-${repo.name}`}
                          title="Hide from yourOS without deleting files"
                          onClick={() => handleHideRepo(repo.path)}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 transition-colors cursor-pointer"
                        >
                          <Icon name="visibility_off" size={14} />
                          <span>Hide</span>
                        </button>
                      )}
                    </div>
                  </div>

                  {isEditingName && (
                    <form
                      data-testid={`rename-form-repo-${repo.name}`}
                      onSubmit={(e) => {
                        e.preventDefault();
                        handleSaveRename(repo.path);
                      }}
                      className="mt-3 pt-3 border-t border-slate-200 dark:border-slate-800 space-y-2"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="text"
                          value={nicknameDraft}
                          onChange={(e) => setNicknameDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Escape') {
                              e.preventDefault();
                              handleCancelRename();
                            }
                          }}
                          placeholder={repo.name}
                          aria-label={`Display name for ${repo.name}`}
                          data-testid={`rename-input-repo-${repo.name}`}
                          autoFocus
                          className="flex-1 min-w-[180px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-1.5 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-blue-500/60"
                        />
                        <button
                          type="submit"
                          data-testid={`rename-save-repo-${repo.name}`}
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white transition-colors cursor-pointer"
                        >
                          Save
                        </button>
                        {hasNickname && (
                          <button
                            type="button"
                            data-testid={`rename-reset-repo-${repo.name}`}
                            onClick={() => handleResetRename(repo.path)}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
                          >
                            Reset name
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={handleCancelRename}
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400 transition-colors cursor-pointer"
                        >
                          Cancel
                        </button>
                      </div>
                      <p className="text-xs text-slate-500 dark:text-slate-400">
                        Display name only. Does not rename the folder on disk or change git branches.
                      </p>
                    </form>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Empty state when workspace has no projects or repositories */}
      {!loading && !error && !hasAnyItems && (
        <EmptyState
          icon="folder_open"
          title="No projects yet"
          description="Add a folder to your workspace on this computer and it will appear here."
        />
      )}

      {/* Filtered empty state when search or theme matches nothing */}
      {isFilteredEmpty && (
        <div
          data-testid="projects-search-empty"
          className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/50 px-6 py-10 text-center"
        >
          <Icon name="search_off" size={28} className="text-slate-400 mx-auto mb-2" />
          <p className="text-sm font-medium text-slate-700 dark:text-slate-300">
            No folders match your current search or filter.
          </p>
          <button
            type="button"
            onClick={() => {
              setSearchQuery('');
              setPillarFilter(null);
            }}
            className="mt-3 text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
          >
            Clear filters
          </button>
        </div>
      )}

      {/* Workspace folders header and bulk selection toggle */}
      {showFoldersSection && visibleProjects.length > 0 && (
        <section>
          <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
            {repos.length > 0 ? (
              <div>
                <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                  Workspace folders
                </h2>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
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

          {/* Bulk action bar */}
          {bulkMode && (
            <div
              data-testid="projects-bulk-bar"
              className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900/80 px-4 py-3"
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

          {/* Stacked expandable workspace folder rows */}
          <div className="space-y-2.5">
            {visibleProjects.map((project) => {
              const cfg = typeConfig[project.project_type] || typeConfig.folder;
              const isSelected = !bulkMode && selectedProjectPath === project.path;
              const isBulkChecked = bulkMode && bulkSelected.has(project.name);
              const isAlreadyActiveRepo = effectiveActivePath === project.path;
              const isSwitchingThis = switchingPath === project.path;
              const displayName = getProjectDisplayName(
                project.path,
                project.name,
                projectPrefs.nicknames,
              );
              const hasNickname = displayName !== project.name;
              const isPinned = isProjectPinned(project.path, projectPrefs);
              const isEditingName = editingNicknamePath === project.path;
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
                <div
                  key={project.path}
                  data-repo-path={project.path}
                  className={`rounded-xl border bg-white dark:bg-slate-900/50 transition-colors ${
                    isSelected || isBulkChecked
                      ? 'border-blue-500/50 ring-1 ring-blue-500/30'
                      : 'border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700'
                  }`}
                >
                  <div
                    role="button"
                    tabIndex={0}
                    data-testid={`project-card-${project.name}`}
                    aria-expanded={bulkMode ? undefined : isSelected}
                    onClick={handleCardActivate}
                    onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleCardActivate();
                      }
                    }}
                    className="px-4 py-3.5 cursor-pointer focus:outline-none"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-start gap-3 min-w-0 flex-1">
                        {bulkMode && (
                          <input
                            type="checkbox"
                            data-testid={`project-select-checkbox-${project.name}`}
                            aria-label={`Select ${project.name}`}
                            checked={isBulkChecked}
                            onClick={(e) => e.stopPropagation()}
                            onChange={() => handleToggleBulkSelect(project.name)}
                            className="mt-2.5 h-4 w-4 rounded border-slate-300 dark:border-slate-600 text-blue-600 focus:ring-blue-500 shrink-0 cursor-pointer"
                          />
                        )}
                        <div
                          className={`w-9 h-9 rounded-lg flex items-center justify-center shrink-0 mt-0.5 ${cfg.color}`}
                        >
                          <Icon name={cfg.icon} size={18} />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <h3 className="text-sm font-semibold text-slate-900 dark:text-white truncate">
                              {displayName}
                            </h3>
                            {isPinned && (
                              <Icon
                                name="star"
                                filled
                                size={14}
                                className="text-amber-500 dark:text-amber-400 shrink-0"
                              />
                            )}
                          </div>
                          {hasNickname && (
                            <p className="text-xs font-mono text-slate-500 dark:text-slate-400 mt-0.5">
                              Folder: {project.name}
                            </p>
                          )}
                          <p
                            title={project.path}
                            className="text-xs font-mono text-slate-500 dark:text-slate-400 break-all mt-0.5"
                          >
                            {project.path}
                          </p>
                          {project.description && (
                            <p className="text-xs text-slate-600 dark:text-slate-400 mt-1 line-clamp-2">
                              {project.description}
                            </p>
                          )}
                          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500 dark:text-slate-400 mt-2">
                            <span
                              className={`px-2 py-0.5 rounded-full font-medium ${cfg.color}`}
                            >
                              {cfg.label}
                            </span>

                            {project.pillar && (
                              <span
                                data-testid={`pillar-chip-${project.name}`}
                                className="px-2 py-0.5 rounded-full font-medium bg-teal-500/20 text-teal-600 dark:text-teal-400"
                              >
                                {project.pillar}
                              </span>
                            )}

                            <span className="inline-flex items-center gap-1">
                              <Icon name="description" size={13} />
                              {project.file_count} {project.file_count === 1 ? 'item' : 'items'}
                            </span>

                            {project.has_git && (
                              <span className="inline-flex items-center gap-1 text-green-600 dark:text-green-400">
                                <Icon name="commit" size={13} />
                                git
                              </span>
                            )}
                          </div>
                        </div>
                      </div>

                      <div className="flex items-center gap-2 shrink-0 pt-0.5">
                        {project.last_modified && (
                          <span className="text-xs text-slate-500 dark:text-slate-400 whitespace-nowrap">
                            {formatRelative(project.last_modified)}
                          </span>
                        )}
                        {!bulkMode && (
                          <>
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
                              className="p-1.5 rounded-md text-slate-400 hover:text-red-600 dark:hover:text-red-400 hover:bg-red-500/10 transition-colors cursor-pointer"
                            >
                              <Icon name="delete" size={16} />
                            </button>
                            <Icon
                              name={isSelected ? 'expand_less' : 'expand_more'}
                              size={18}
                              className="text-slate-400 shrink-0"
                            />
                          </>
                        )}
                      </div>
                    </div>
                  </div>

                  {/* Expanded quick actions panel */}
                  {isSelected && (
                    <div
                      data-testid={`project-actions-${project.name}`}
                      onClick={(e) => e.stopPropagation()}
                      className="px-4 pb-3.5 pt-3 border-t border-slate-200 dark:border-slate-800/80 bg-slate-50/70 dark:bg-slate-950/40 rounded-b-xl space-y-2.5"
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
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white transition-colors cursor-pointer"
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
                          data-testid={`project-pin-${project.name}`}
                          data-repo-path={project.path}
                          aria-pressed={isPinned}
                          onClick={(e) => {
                            e.stopPropagation();
                            handleTogglePin(project.path);
                          }}
                          className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors cursor-pointer ${
                            isPinned
                              ? 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 hover:bg-amber-500/20'
                              : 'border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-300'
                          }`}
                        >
                          <Icon name="star" filled={isPinned} size={14} />
                          <span>{isPinned ? 'Unpin' : 'Pin'}</span>
                        </button>
                        <button
                          type="button"
                          data-testid={`project-rename-${project.name}`}
                          data-repo-path={project.path}
                          onClick={(e) => {
                            e.stopPropagation();
                            handleStartRename(project.path, project.name);
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-300 transition-colors cursor-pointer"
                        >
                          <Icon name="edit" size={14} />
                          <span>Rename display name</span>
                        </button>
                        {hasNickname && !isEditingName && (
                          <button
                            type="button"
                            data-testid={`project-reset-name-${project.name}`}
                            data-repo-path={project.path}
                            onClick={(e) => {
                              e.stopPropagation();
                              handleResetRename(project.path);
                            }}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-300 transition-colors cursor-pointer"
                          >
                            <Icon name="undo" size={14} />
                            <span>Reset name</span>
                          </button>
                        )}
                        <button
                          type="button"
                          data-testid={`project-copy-path-${project.name}`}
                          onClick={handleCopyPath}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-300 transition-colors cursor-pointer"
                        >
                          <Icon
                            name={copiedProjectPath === project.path ? 'check' : 'content_copy'}
                            size={14}
                          />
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

                      {isEditingName && (
                        <form
                          data-testid={`project-rename-form-${project.name}`}
                          onSubmit={(e) => {
                            e.preventDefault();
                            handleSaveRename(project.path);
                          }}
                          className="pt-2.5 border-t border-slate-200 dark:border-slate-800 space-y-2"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <input
                              type="text"
                              value={nicknameDraft}
                              onChange={(e) => setNicknameDraft(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === 'Escape') {
                                  e.preventDefault();
                                  handleCancelRename();
                                }
                              }}
                              placeholder={project.name}
                              aria-label={`Display name for ${project.name}`}
                              data-testid={`project-rename-input-${project.name}`}
                              autoFocus
                              className="flex-1 min-w-[180px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-1.5 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-blue-500/60"
                            />
                            <button
                              type="submit"
                              data-testid={`project-rename-save-${project.name}`}
                              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white transition-colors cursor-pointer"
                            >
                              Save
                            </button>
                            {hasNickname && (
                              <button
                                type="button"
                                data-testid={`project-rename-reset-${project.name}`}
                                onClick={() => handleResetRename(project.path)}
                                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
                              >
                                Reset name
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={handleCancelRename}
                              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-transparent hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400 transition-colors cursor-pointer"
                            >
                              Cancel
                            </button>
                          </div>
                          <p className="text-xs text-slate-500 dark:text-slate-400">
                            Display name only. Does not rename the folder on disk or change git branches.
                          </p>
                        </form>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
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

      {/* Collapsible hidden projects section */}
      {hiddenRepos.length > 0 && (
        <section
          data-testid="hidden-projects-section"
          className="mt-8 rounded-xl border border-slate-200 dark:border-slate-800 bg-white/60 dark:bg-slate-900/40"
        >
          <button
            type="button"
            data-testid="hidden-projects-toggle"
            aria-expanded={hiddenSectionOpen}
            onClick={() => setHiddenSectionOpen((prev) => !prev)}
            className="flex items-center justify-between gap-2 w-full px-4 py-3 text-left text-sm font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 transition-colors cursor-pointer"
          >
            <span className="inline-flex items-center gap-2">
              <Icon name="visibility_off" size={16} />
              <span>Hidden projects ({hiddenRepos.length})</span>
            </span>
            <Icon name={hiddenSectionOpen ? 'expand_less' : 'expand_more'} size={18} />
          </button>

          {hiddenSectionOpen && (
            <div className="border-t border-slate-200 dark:border-slate-800 px-4 py-3 space-y-2">
              {hiddenRepos.map((repo) => {
                const hiddenDisplayName = getProjectDisplayName(
                  repo.path,
                  repo.name,
                  projectPrefs.nicknames,
                );
                const hiddenHasNickname = hiddenDisplayName !== repo.name;
                return (
                  <div
                    key={repo.path}
                    className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 rounded-lg border border-slate-200/80 dark:border-slate-800 bg-white dark:bg-slate-900/60 px-3.5 py-2.5"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="text-sm font-mono font-medium text-slate-700 dark:text-slate-300 truncate">
                        {hiddenDisplayName}
                      </div>
                      {hiddenHasNickname && (
                        <div className="text-xs font-mono text-slate-500 dark:text-slate-400 mt-0.5">
                          Folder: {repo.name}
                        </div>
                      )}
                      <div
                        title={repo.path}
                        className="text-xs font-mono text-slate-500 dark:text-slate-400 break-all mt-0.5"
                      >
                        {repo.path}
                      </div>
                    </div>
                    <button
                      type="button"
                      data-testid={`unhide-repo-${repo.name}`}
                      onClick={() => handleUnhideRepo(repo.path)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition-colors cursor-pointer shrink-0"
                    >
                      <Icon name="visibility" size={14} />
                      <span>Show again</span>
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </section>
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
