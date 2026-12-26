import { useState, useEffect, type FormEvent } from 'react';
import { api } from '../lib/api';
import Icon from './Icon';

interface CatalogCategory {
  id: string;
  label: string;
}

const DEFAULT_CATEGORIES: CatalogCategory[] = [
  { id: 'all', label: 'All' },
  { id: 'popular', label: 'Popular' },
  { id: 'coding', label: 'Coding & Web' },
  { id: 'cloud', label: 'Cloud & Data' },
  { id: 'productivity', label: 'Productivity & Design' },
];

interface CatalogEntry {
  name: string;
  slug?: string;
  description: string;
  icon: string;
  npm_package: string;
  category?: string;
  popular?: boolean;
  requires_auth: boolean;
  auth_hint?: string;
  auth_ready?: boolean;
  auth_ready_hint?: string;
  input_kind?: 'secret' | 'path' | 'url' | null;
  input_label?: string | null;
  input_placeholder?: string | null;
  default_value?: string | null;
  extra_input_label?: string | null;
  extra_input_placeholder?: string | null;
}

// One entry in the settings mcp_servers list. Entries are free-form dicts
// on the backend; allowed_in_chat is the only field this screen changes.
// Absent means not allowed, so chat stays locked until the user opts in.
interface McpServerEntry {
  name?: string;
  url?: string;
  allowed_in_chat?: boolean;
  [key: string]: unknown;
}

interface McpInstallerProps {
  onClose?: () => void;
}

function needsSetupInput(entry: CatalogEntry): boolean {
  if (entry.input_kind === 'path' || entry.input_kind === 'url') {
    return true;
  }
  if (entry.input_kind === 'secret') {
    return !entry.auth_ready;
  }
  if (entry.requires_auth && entry.auth_ready === false) {
    return true;
  }
  return false;
}

export default function McpInstaller({ onClose }: McpInstallerProps) {
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [categories, setCategories] = useState<CatalogCategory[]>(DEFAULT_CATEGORIES);
  const [selectedCategory, setSelectedCategory] = useState<string>('all');
  const [installed, setInstalled] = useState<Set<string>>(new Set());
  const [installing, setInstalling] = useState<string | null>(null);
  const [configuring, setConfiguring] = useState<string | null>(null);
  const [configValue, setConfigValue] = useState('');
  const [extraConfigValue, setExtraConfigValue] = useState('');
  const [toast, setToast] = useState<{ message: string; ok: boolean } | null>(null);
  const [search, setSearch] = useState('');
  const [mcpServers, setMcpServers] = useState<McpServerEntry[]>([]);

  useEffect(() => {
    api
      .get<{ catalog: CatalogEntry[]; categories?: CatalogCategory[] }>('/mcp/catalog')
      .then(data => {
        setCatalog(data.catalog ?? []);
        if (Array.isArray(data.categories) && data.categories.length > 0) {
          setCategories(data.categories);
        }
      })
      .catch(() => {});
    api
      .get<{ installed: string[] }>('/mcp/installed')
      .then(data => {
        setInstalled(new Set(data.installed ?? []));
      })
      .catch(() => {});
    api
      .get<{ mcp_servers?: McpServerEntry[] }>('/settings')
      .then(data => {
        setMcpServers(data.mcp_servers ?? []);
      })
      .catch(() => {});
  }, []);

  const showToast = (message: string, ok: boolean) => {
    setToast({ message, ok });
    setTimeout(() => setToast(null), 3500);
  };

  const closeConfig = () => {
    setConfiguring(null);
    setConfigValue('');
    setExtraConfigValue('');
  };

  const submitInstall = async (
    entry: CatalogEntry,
    value?: string,
    extraValue?: string
  ) => {
    setInstalling(entry.name);
    const payload: Record<string, string> = { name: entry.name };
    if (value !== undefined) {
      payload.config_value = value;
    }
    if (extraValue !== undefined && extraValue.trim()) {
      payload.extra_config_value = extraValue.trim();
    }
    try {
      const result = await api.post<{ ok: boolean; message: string }>('/mcp/install', payload);
      if (result.ok) {
        setInstalled(prev => new Set([...prev, entry.name]));
        if (configuring === entry.name) {
          closeConfig();
        }
        showToast(result.message, true);
      } else {
        showToast(result.message, false);
      }
    } catch {
      showToast('Something went wrong. Please try again.', false);
    } finally {
      setInstalling(null);
    }
  };

  const handleAddClick = (entry: CatalogEntry) => {
    if (needsSetupInput(entry)) {
      setConfiguring(entry.name);
      setConfigValue(entry.default_value ?? '');
      setExtraConfigValue('');
      return;
    }
    void submitInstall(entry);
  };

  const handleConfigSubmit = (e: FormEvent, entry: CatalogEntry) => {
    e.preventDefault();
    const trimmed = configValue.trim();
    if (entry.input_kind !== 'path' && !trimmed) {
      return;
    }
    void submitInstall(
      entry,
      trimmed,
      entry.extra_input_label ? extraConfigValue : undefined
    );
  };

  const isAllowedInChat = (name: string) =>
    mcpServers.some(s => s.name === name && s.allowed_in_chat === true);

  const handleToggleChat = async (name: string) => {
    const exists = mcpServers.some(s => s.name === name);
    const next = exists
      ? mcpServers.map(s =>
          s.name === name ? { ...s, allowed_in_chat: !(s.allowed_in_chat === true) } : s
        )
      : [...mcpServers, { name, allowed_in_chat: true }];
    const previous = mcpServers;
    setMcpServers(next);
    try {
      await api.patch('/settings', { mcp_servers: next });
    } catch {
      setMcpServers(previous);
      showToast('Could not save that change. Please try again.', false);
    }
  };

  const categoryLabels = categories.reduce<Record<string, string>>((acc, cat) => {
    if (cat.id !== 'all' && cat.id !== 'popular') {
      acc[cat.id] = cat.label;
    }
    return acc;
  }, {});

  const normalizedSearch = search.trim().toLowerCase();
  const filtered = catalog.filter(entry => {
    const matchesCategory =
      selectedCategory === 'all'
        ? true
        : selectedCategory === 'popular'
          ? entry.popular === true
          : entry.category === selectedCategory;

    if (!matchesCategory) {
      return false;
    }

    if (!normalizedSearch) {
      return true;
    }

    return (
      entry.name.toLowerCase().includes(normalizedSearch) ||
      entry.description.toLowerCase().includes(normalizedSearch)
    );
  });

  // Styled to sit inside the Settings card wrapper (Settings.tsx supplies the
  // card background and border), matching the Tailwind patterns used by the
  // other Settings cards in both light and dark mode.
  return (
    <div className="space-y-4" data-testid="mcp-installer">
      {toast && (
        <div
          className={`rounded-lg border px-3 py-2 text-sm ${
            toast.ok
              ? 'border-green-200 dark:border-green-800 bg-green-50 dark:bg-green-900/30 text-green-700 dark:text-green-300'
              : 'border-red-200 dark:border-red-800 bg-red-50 dark:bg-red-900/30 text-red-700 dark:text-red-300'
          }`}
          data-testid="mcp-installer-toast"
        >
          {toast.message}
        </div>
      )}

      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold text-slate-900 dark:text-white">Add tools</h2>
        {onClose && (
          <button
            className="p-1 rounded-lg text-slate-500 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            onClick={onClose}
            aria-label="Close"
          >
            <Icon name="close" size={20} />
          </button>
        )}
      </div>

      <div className="relative">
        <Icon
          name="search"
          size={18}
          className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500 pointer-events-none"
        />
        <input
          type="text"
          placeholder="Search tools..."
          value={search}
          onChange={e => setSearch(e.target.value)}
          className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg pl-9 pr-3 py-2 text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 transition-colors"
          data-testid="mcp-installer-search"
        />
      </div>

      <div
        className="flex flex-wrap items-center gap-1.5"
        role="tablist"
        aria-label="Tool categories"
        data-testid="mcp-category-tabs"
      >
        {categories.map(cat => {
          const active = selectedCategory === cat.id;
          return (
            <button
              key={cat.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setSelectedCategory(cat.id)}
              className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                active
                  ? 'bg-blue-600 text-white'
                  : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700 hover:border-blue-500 hover:text-slate-900 dark:hover:text-white'
              }`}
              data-testid={`mcp-category-tab-${cat.id}`}
            >
              {cat.label}
            </button>
          );
        })}
      </div>

      {installed.size > 0 && (
        <p className="text-xs text-slate-500 dark:text-slate-400" data-testid="mcp-allow-chat-warning">
          Allowing a tool in chat means chat can read from and act on that service.
        </p>
      )}

      {catalog.length > 0 && filtered.length === 0 ? (
        <p
          className="py-4 text-center text-xs text-slate-500 dark:text-slate-400"
          data-testid="mcp-empty-state"
        >
          No tools match your search in this category.
        </p>
      ) : (
        <ul className="divide-y divide-slate-200 dark:divide-slate-800" data-testid="mcp-installer-list">
        {filtered.map(entry => {
          const isInstalled = installed.has(entry.name);
          const isInstalling = installing === entry.name;
          const isConfiguring = configuring === entry.name;
          const primaryInputType =
            entry.input_kind === 'path' || entry.input_kind === 'url' ? 'text' : 'password';
          const primaryLabel =
            entry.input_label ||
            (entry.input_kind === 'path'
              ? 'Folder path'
              : entry.input_kind === 'url'
                ? 'Connection URL'
                : `${entry.name} key`);
          const canSubmit = entry.input_kind === 'path' || configValue.trim().length > 0;

          return (
            <li
              key={entry.name}
              className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0"
              data-testid={`mcp-entry-${entry.name}`}
            >
              <div className="flex items-start gap-3">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-slate-100 dark:bg-slate-800">
                  <Icon name={entry.icon} size={20} className="text-slate-600 dark:text-slate-400" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-sm font-semibold text-slate-900 dark:text-white">{entry.name}</span>
                    {entry.popular && (
                      <span
                        className="rounded-full border border-blue-200 dark:border-blue-800 bg-blue-50 dark:bg-blue-900/30 px-1.5 py-0.5 text-[10px] font-medium text-blue-700 dark:text-blue-300"
                        data-testid={`mcp-popular-badge-${entry.name}`}
                      >
                        Popular
                      </span>
                    )}
                    {entry.category && categoryLabels[entry.category] && (
                      <span
                        className="rounded-full bg-slate-100 dark:bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-500 dark:text-slate-400"
                        data-testid={`mcp-category-tag-${entry.name}`}
                      >
                        {categoryLabels[entry.category]}
                      </span>
                    )}
                  </div>
                  <span className="block text-xs text-slate-500 dark:text-slate-400">{entry.description}</span>
                  {entry.requires_auth && entry.auth_ready && (
                    <span
                      className="mt-0.5 block text-[11px] text-green-600 dark:text-green-400"
                      data-testid={`mcp-auth-ready-${entry.name}`}
                    >
                      {entry.auth_ready_hint || `Using your connected ${entry.name} account`}
                    </span>
                  )}
                  {entry.requires_auth && !entry.auth_ready && entry.auth_hint && (
                    <span className="mt-0.5 block text-[11px] text-amber-600 dark:text-amber-400">
                      {entry.auth_hint}
                    </span>
                  )}
                </div>
                <div className="flex shrink-0 flex-col items-end gap-1.5">
                  {isInstalled ? (
                    <>
                      <span
                        className="rounded-full border border-green-200 dark:border-green-800 bg-green-50 dark:bg-green-900/30 px-2 py-0.5 text-xs font-medium text-green-700 dark:text-green-400"
                        data-testid={`mcp-badge-${entry.name}`}
                      >
                        Installed
                      </span>
                      <label className="flex cursor-pointer items-center gap-1.5 text-xs text-slate-600 dark:text-slate-400">
                        <input
                          type="checkbox"
                          checked={isAllowedInChat(entry.name)}
                          onChange={() => handleToggleChat(entry.name)}
                          className="h-3.5 w-3.5 accent-blue-600"
                          data-testid={`mcp-allow-chat-${entry.name}`}
                        />
                        Allow in chat
                      </label>
                    </>
                  ) : (
                    <button
                      className="px-3 py-1.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg text-sm font-medium text-slate-900 dark:text-white hover:border-blue-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                      onClick={() => handleAddClick(entry)}
                      disabled={isInstalling}
                      data-testid={`mcp-install-btn-${entry.name}`}
                    >
                      {isInstalling ? 'Adding...' : 'Add'}
                    </button>
                  )}
                </div>
              </div>

              {isConfiguring && !isInstalled && (
                <form
                  onSubmit={e => handleConfigSubmit(e, entry)}
                  className="ml-12 flex flex-col gap-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/60 p-3"
                  data-testid={`mcp-config-form-${entry.name}`}
                >
                  <label className="flex flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-300">
                    <span>{primaryLabel}</span>
                    <input
                      type={primaryInputType}
                      placeholder={entry.input_placeholder ?? ''}
                      value={configValue}
                      onChange={e => setConfigValue(e.target.value)}
                      autoComplete="off"
                      className="w-full rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 px-2.5 py-1.5 text-sm font-normal text-slate-900 dark:text-white placeholder-slate-400 focus:outline-none focus:border-blue-500"
                      data-testid={`mcp-config-input-${entry.name}`}
                    />
                  </label>

                  {entry.extra_input_label && (
                    <label className="flex flex-col gap-1 text-xs font-medium text-slate-700 dark:text-slate-300">
                      <span>{entry.extra_input_label}</span>
                      <input
                        type="text"
                        placeholder={entry.extra_input_placeholder ?? ''}
                        value={extraConfigValue}
                        onChange={e => setExtraConfigValue(e.target.value)}
                        autoComplete="off"
                        className="w-full rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 px-2.5 py-1.5 text-sm font-normal text-slate-900 dark:text-white placeholder-slate-400 focus:outline-none focus:border-blue-500"
                        data-testid={`mcp-extra-input-${entry.name}`}
                      />
                    </label>
                  )}

                  <div className="flex items-center justify-end gap-2 pt-0.5">
                    <button
                      type="button"
                      onClick={closeConfig}
                      disabled={isInstalling}
                      className="px-2.5 py-1 rounded-md text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-200/70 dark:hover:bg-slate-700 transition-colors"
                      data-testid={`mcp-config-cancel-${entry.name}`}
                    >
                      Cancel
                    </button>
                    <button
                      type="submit"
                      disabled={isInstalling || !canSubmit}
                      className="px-3 py-1 rounded-md bg-blue-600 text-xs font-medium text-white hover:bg-blue-700 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                      data-testid={`mcp-config-submit-${entry.name}`}
                    >
                      {isInstalling ? 'Adding...' : 'Connect & Add'}
                    </button>
                  </div>
                </form>
              )}
            </li>
          );
        })}
        </ul>
      )}
    </div>
  );
}
