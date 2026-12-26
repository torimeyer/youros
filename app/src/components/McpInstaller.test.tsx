import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import McpInstaller from './McpInstaller';

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
  },
}));

import { api } from '../lib/api';
const mockApi = api as {
  get: ReturnType<typeof vi.fn>;
  post: ReturnType<typeof vi.fn>;
  patch: ReturnType<typeof vi.fn>;
};

const CATALOG = [
  { name: 'GitHub', description: 'Access repos, issues, and pull requests', icon: 'code', npm_package: '@modelcontextprotocol/server-github', requires_auth: true, auth_hint: 'Needs a GitHub access key.' },
  { name: 'Slack', description: 'Send messages and read channels', icon: 'forum', npm_package: '@modelcontextprotocol/server-slack', requires_auth: true, auth_hint: 'Needs a Slack bot key.' },
  { name: 'Context7', description: 'Fetch live, up-to-date documentation for any code library', icon: 'menu_book', npm_package: '@upstash/context7-mcp', requires_auth: false },
];

beforeEach(() => {
  mockApi.get.mockImplementation((url: string) => {
    if (url === '/mcp/catalog') return Promise.resolve({ catalog: CATALOG });
    if (url === '/mcp/installed') return Promise.resolve({ installed: ['Slack'] });
    if (url === '/settings') return Promise.resolve({ mcp_servers: [] });
    return Promise.resolve({});
  });
  mockApi.post.mockResolvedValue({ ok: true, message: 'GitHub was added successfully.' });
});

describe('McpInstaller', () => {
  it('renders the list of catalog entries', async () => {
    render(<McpInstaller />);
    await waitFor(() => {
      expect(screen.getByTestId('mcp-entry-GitHub')).toBeDefined();
      expect(screen.getByTestId('mcp-entry-Slack')).toBeDefined();
      expect(screen.getByTestId('mcp-entry-Context7')).toBeDefined();
    });
  });

  it('shows "Installed" badge for already-installed entries', async () => {
    render(<McpInstaller />);
    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-Slack')).toBeDefined();
      expect(screen.getByTestId('mcp-badge-Slack').textContent).toBe('Installed');
    });
  });

  it('shows Add button for entries that are not installed', async () => {
    render(<McpInstaller />);
    await waitFor(() => {
      expect(screen.getByTestId('mcp-install-btn-GitHub')).toBeDefined();
      expect(screen.getByTestId('mcp-install-btn-Context7')).toBeDefined();
    });
  });

  it('does not show Add button for installed entries', async () => {
    render(<McpInstaller />);
    await waitFor(() => {
      expect(screen.queryByTestId('mcp-install-btn-Slack')).toBeNull();
    });
  });

  it('calls install endpoint and shows success toast', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-GitHub'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-GitHub'));

    expect(mockApi.post).toHaveBeenCalledWith('/mcp/install', { name: 'GitHub' });

    await waitFor(() => {
      expect(screen.getByTestId('mcp-installer-toast')).toBeDefined();
      expect(screen.getByTestId('mcp-installer-toast').textContent).toContain('successfully');
    });
  });

  it('shows "Installed" badge after successful install', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-GitHub'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-GitHub'));

    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-GitHub')).toBeDefined();
    });
  });

  it('shows error toast on install failure', async () => {
    mockApi.post.mockResolvedValue({ ok: false, message: 'Something went wrong. Please try again.' });

    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-GitHub'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-GitHub'));

    await waitFor(() => {
      const toast = screen.getByTestId('mcp-installer-toast');
      expect(toast.textContent).toContain('went wrong');
    });
  });

  it('filters entries by search text', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));

    fireEvent.change(screen.getByTestId('mcp-installer-search'), { target: { value: 'slack' } });

    expect(screen.queryByTestId('mcp-entry-GitHub')).toBeNull();
    expect(screen.getByTestId('mcp-entry-Slack')).toBeDefined();
  });

  it('calls onClose when close button is clicked', async () => {
    const onClose = vi.fn();
    render(<McpInstaller onClose={onClose} />);
    await waitFor(() => screen.getByTestId('mcp-installer'));

    fireEvent.click(screen.getByLabelText('Close'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('no longer uses the dead BEM class names (no stylesheet defines them)', async () => {
    const { container } = render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));
    expect(container.querySelector('[class*="mcp-installer"]')).toBeNull();
  });

  it('styles the rows with Tailwind classes, dark mode included', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));
    const row = screen.getByTestId('mcp-entry-GitHub');
    expect(row.className).toContain('flex');
    const search = screen.getByTestId('mcp-installer-search');
    expect(search.className).toContain('dark:');
  });
});

describe('McpInstaller allow in chat', () => {
  const settingsWith = (servers: unknown[]) => {
    mockApi.get.mockImplementation((url: string) => {
      if (url === '/mcp/catalog') return Promise.resolve({ catalog: CATALOG });
      if (url === '/mcp/installed') return Promise.resolve({ installed: ['Slack'] });
      if (url === '/settings') return Promise.resolve({ mcp_servers: servers });
      return Promise.resolve({});
    });
  };

  it('shows an Allow in chat toggle for installed servers only', async () => {
    settingsWith([]);
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-allow-chat-Slack'));
    expect(screen.queryByTestId('mcp-allow-chat-GitHub')).toBeNull();
    expect(screen.queryByTestId('mcp-allow-chat-Context7')).toBeNull();
  });

  it('toggle is off by default', async () => {
    settingsWith([]);
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-allow-chat-Slack'));
    const box = screen.getByTestId('mcp-allow-chat-Slack') as HTMLInputElement;
    expect(box.checked).toBe(false);
  });

  it('shows the plain-language warning sentence', async () => {
    settingsWith([]);
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-allow-chat-warning'));
    expect(screen.getByTestId('mcp-allow-chat-warning').textContent).toContain(
      'chat can read from and act on'
    );
  });

  it('reflects an already-approved server from settings', async () => {
    settingsWith([{ name: 'Slack', allowed_in_chat: true }]);
    render(<McpInstaller />);
    await waitFor(() => {
      const box = screen.getByTestId('mcp-allow-chat-Slack') as HTMLInputElement;
      expect(box.checked).toBe(true);
    });
  });

  it('turning the toggle on saves allowed_in_chat true for that server', async () => {
    settingsWith([{ name: 'GitHub', url: 'https://gh.example/mcp' }]);
    mockApi.patch.mockResolvedValue({ result: 'updated' });
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-allow-chat-Slack'));

    fireEvent.click(screen.getByTestId('mcp-allow-chat-Slack'));

    await waitFor(() => {
      expect(mockApi.patch).toHaveBeenCalledWith('/settings', {
        mcp_servers: [
          { name: 'GitHub', url: 'https://gh.example/mcp' },
          { name: 'Slack', allowed_in_chat: true },
        ],
      });
    });
  });

  it('turning the toggle off saves allowed_in_chat false, keeping the entry', async () => {
    settingsWith([{ name: 'Slack', allowed_in_chat: true }]);
    mockApi.patch.mockResolvedValue({ result: 'updated' });
    render(<McpInstaller />);
    await waitFor(() => {
      expect((screen.getByTestId('mcp-allow-chat-Slack') as HTMLInputElement).checked).toBe(true);
    });

    fireEvent.click(screen.getByTestId('mcp-allow-chat-Slack'));

    await waitFor(() => {
      expect(mockApi.patch).toHaveBeenCalledWith('/settings', {
        mcp_servers: [{ name: 'Slack', allowed_in_chat: false }],
      });
    });
  });
});

describe('McpInstaller inline setup and auto-detected credentials', () => {
  const FULL_CATALOG = [
    {
      name: 'GitHub',
      slug: 'github',
      description: 'Access repos, issues, and pull requests',
      icon: 'code',
      npm_package: '@modelcontextprotocol/server-github',
      requires_auth: true,
      auth_hint: 'Needs a GitHub access key.',
      auth_ready: true,
      auth_ready_hint: 'Using your connected GitHub account',
      input_kind: 'secret',
      input_label: 'GitHub personal access token',
      input_placeholder: 'ghp_...',
    },
    {
      name: 'Brave Search',
      slug: 'brave-search',
      description: 'Search the web using Brave',
      icon: 'travel_explore',
      npm_package: '@modelcontextprotocol/server-brave-search',
      requires_auth: true,
      auth_hint: 'Needs a Brave Search API key.',
      auth_ready: false,
      input_kind: 'secret',
      input_label: 'Brave Search API key',
      input_placeholder: 'BSA...',
    },
    {
      name: 'Postgres',
      slug: 'postgres',
      description: 'Query and manage your databases',
      icon: 'database',
      npm_package: '@modelcontextprotocol/server-postgres',
      requires_auth: false,
      auth_ready: false,
      input_kind: 'url',
      input_label: 'Postgres connection URL',
      input_placeholder: 'postgresql://user:pass@localhost:5432/mydb',
    },
    {
      name: 'Org Docs',
      slug: 'org-docs',
      description: 'Access internal documentation folder',
      icon: 'folder_open',
      npm_package: '@org/mcp-server-docs',
      requires_auth: false,
      auth_ready: false,
      input_kind: 'path',
      input_label: 'Folder path',
      input_placeholder: '/Users/you/Documents',
      default_value: '/Users/demo',
    },
    {
      name: 'Jira',
      slug: 'jira',
      description: 'Search, create, and update Jira issues and projects',
      icon: 'bug_report',
      npm_package: 'mcp-server-jira',
      requires_auth: true,
      auth_hint: 'Needs a Jira API token and your Atlassian account email.',
      auth_ready: false,
      input_kind: 'secret',
      input_label: 'Jira API token',
      input_placeholder: 'ATATT...',
      extra_input_label: 'Atlassian account email',
      extra_input_placeholder: 'you@company.com',
    },
    {
      name: 'Context7',
      slug: 'context7',
      description: 'Fetch live, up-to-date documentation for any code library',
      icon: 'menu_book',
      npm_package: '@upstash/context7-mcp',
      requires_auth: false,
      auth_ready: false,
      input_kind: null,
    },
  ];

  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.get.mockImplementation((url: string) => {
      if (url === '/mcp/catalog') return Promise.resolve({ catalog: FULL_CATALOG });
      if (url === '/mcp/installed') return Promise.resolve({ installed: [] });
      if (url === '/settings') return Promise.resolve({ mcp_servers: [] });
      return Promise.resolve({});
    });
    mockApi.post.mockResolvedValue({ ok: true, message: 'Added successfully.' });
  });

  it('shows green connected hint and installs auth_ready tool in one click', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-auth-ready-GitHub'));

    expect(screen.getByTestId('mcp-auth-ready-GitHub').textContent).toBe(
      'Using your connected GitHub account'
    );
    expect(screen.queryByText('Needs a GitHub access key.')).toBeNull();

    fireEvent.click(screen.getByTestId('mcp-install-btn-GitHub'));

    expect(mockApi.post).toHaveBeenCalledWith('/mcp/install', { name: 'GitHub' });
    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-GitHub')).toBeDefined();
    });
  });

  it('opens inline password input for secret tool when not auth_ready and submits config_value', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-Brave Search'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-Brave Search'));

    expect(mockApi.post).not.toHaveBeenCalled();
    const input = screen.getByTestId('mcp-config-input-Brave Search') as HTMLInputElement;
    expect(input.type).toBe('password');

    fireEvent.change(input, { target: { value: 'BSA_live_123' } });
    fireEvent.click(screen.getByTestId('mcp-config-submit-Brave Search'));

    expect(mockApi.post).toHaveBeenCalledWith('/mcp/install', {
      name: 'Brave Search',
      config_value: 'BSA_live_123',
    });
    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-Brave Search')).toBeDefined();
    });
  });

  it('closes inline input row on Cancel without posting', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-Brave Search'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-Brave Search'));
    expect(screen.getByTestId('mcp-config-form-Brave Search')).toBeDefined();

    fireEvent.click(screen.getByTestId('mcp-config-cancel-Brave Search'));
    expect(screen.queryByTestId('mcp-config-form-Brave Search')).toBeNull();
    expect(mockApi.post).not.toHaveBeenCalled();
  });

  it('opens inline text URL input for Postgres and submits connection URL', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-Postgres'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-Postgres'));
    const input = screen.getByTestId('mcp-config-input-Postgres') as HTMLInputElement;
    expect(input.type).toBe('text');

    fireEvent.change(input, { target: { value: 'postgresql://u:p@localhost:5432/app' } });
    fireEvent.click(screen.getByTestId('mcp-config-submit-Postgres'));

    expect(mockApi.post).toHaveBeenCalledWith('/mcp/install', {
      name: 'Postgres',
      config_value: 'postgresql://u:p@localhost:5432/app',
    });
    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-Postgres')).toBeDefined();
    });
  });

  it('pre-fills default folder path for path-based org tools and submits it', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-Org Docs'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-Org Docs'));
    const input = screen.getByTestId('mcp-config-input-Org Docs') as HTMLInputElement;
    expect(input.type).toBe('text');
    expect(input.value).toBe('/Users/demo');

    fireEvent.click(screen.getByTestId('mcp-config-submit-Org Docs'));

    expect(mockApi.post).toHaveBeenCalledWith('/mcp/install', {
      name: 'Org Docs',
      config_value: '/Users/demo',
    });
    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-Org Docs')).toBeDefined();
    });
  });

  it('supports optional extra input field for Jira email', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-Jira'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-Jira'));
    fireEvent.change(screen.getByTestId('mcp-config-input-Jira'), {
      target: { value: 'jira_tok_1' },
    });
    fireEvent.change(screen.getByTestId('mcp-extra-input-Jira'), {
      target: { value: 'user@company.com' },
    });
    fireEvent.click(screen.getByTestId('mcp-config-submit-Jira'));

    expect(mockApi.post).toHaveBeenCalledWith('/mcp/install', {
      name: 'Jira',
      config_value: 'jira_tok_1',
      extra_config_value: 'user@company.com',
    });
    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-Jira')).toBeDefined();
    });
  });

  it('installs zero-config tool immediately in one click', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-install-btn-Context7'));

    fireEvent.click(screen.getByTestId('mcp-install-btn-Context7'));

    expect(mockApi.post).toHaveBeenCalledWith('/mcp/install', { name: 'Context7' });
    await waitFor(() => {
      expect(screen.getByTestId('mcp-badge-Context7')).toBeDefined();
    });
  });
});

describe('McpInstaller category filter tabs', () => {
  const CATEGORIES = [
    { id: 'all', label: 'All' },
    { id: 'popular', label: 'Popular' },
    { id: 'coding', label: 'Coding & Web' },
    { id: 'cloud', label: 'Cloud & Data' },
    { id: 'productivity', label: 'Productivity & Design' },
  ];

  const CATEGORIZED_CATALOG = [
    {
      name: 'GitHub',
      slug: 'github',
      description: 'Access repos, issues, and pull requests',
      icon: 'code',
      npm_package: '@modelcontextprotocol/server-github',
      category: 'coding',
      popular: true,
      requires_auth: true,
      auth_ready: true,
      input_kind: 'secret',
    },
    {
      name: 'Context7',
      slug: 'context7',
      description: 'Fetch live, up-to-date documentation for any code library',
      icon: 'menu_book',
      npm_package: '@upstash/context7-mcp',
      category: 'coding',
      popular: true,
      requires_auth: false,
      auth_ready: false,
      input_kind: null,
    },
    {
      name: 'Playwright',
      slug: 'playwright',
      description: 'Control a real browser to inspect, test, and navigate web pages',
      icon: 'web',
      npm_package: '@playwright/mcp',
      category: 'coding',
      popular: true,
      requires_auth: false,
      auth_ready: false,
      input_kind: null,
    },
    {
      name: 'Supabase',
      slug: 'supabase',
      description: 'Query tables, run SQL, and manage Supabase projects',
      icon: 'storage',
      npm_package: '@supabase/mcp-server-supabase',
      category: 'cloud',
      popular: true,
      requires_auth: true,
      auth_ready: false,
      input_kind: 'secret',
    },
    {
      name: 'Postgres',
      slug: 'postgres',
      description: 'Query and manage your databases',
      icon: 'database',
      npm_package: '@modelcontextprotocol/server-postgres',
      category: 'cloud',
      popular: false,
      requires_auth: false,
      auth_ready: false,
      input_kind: 'url',
    },
    {
      name: 'Cloudflare',
      slug: 'cloudflare',
      description: 'Manage Workers, KV, R2, and DNS in Cloudflare',
      icon: 'cloud',
      npm_package: '@cloudflare/mcp-server-cloudflare',
      category: 'cloud',
      popular: false,
      requires_auth: true,
      auth_ready: false,
      input_kind: 'secret',
    },
    {
      name: 'Notion',
      slug: 'notion',
      description: 'Read and write pages, databases, and blocks in Notion',
      icon: 'article',
      npm_package: '@notionhq/mcp',
      category: 'productivity',
      popular: true,
      requires_auth: true,
      auth_ready: false,
      input_kind: 'secret',
    },
    {
      name: 'Linear',
      slug: 'linear',
      description: 'Manage issues, projects, and teams in Linear',
      icon: 'track_changes',
      npm_package: '@linear/mcp-server',
      category: 'productivity',
      popular: true,
      requires_auth: true,
      auth_ready: false,
      input_kind: 'secret',
    },
    {
      name: 'Slack',
      slug: 'slack',
      description: 'Send messages and read channels',
      icon: 'forum',
      npm_package: '@modelcontextprotocol/server-slack',
      category: 'productivity',
      popular: false,
      requires_auth: true,
      auth_ready: false,
      input_kind: 'secret',
    },
  ];

  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.get.mockImplementation((url: string) => {
      if (url === '/mcp/catalog') {
        return Promise.resolve({ catalog: CATEGORIZED_CATALOG, categories: CATEGORIES });
      }
      if (url === '/mcp/installed') return Promise.resolve({ installed: [] });
      if (url === '/settings') return Promise.resolve({ mcp_servers: [] });
      return Promise.resolve({});
    });
  });

  it('renders 5 category filter tabs with All active by default and no Local & Memory tab', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));

    const tabs = screen.getByTestId('mcp-category-tabs');
    expect(tabs).toBeDefined();
    expect(screen.getByTestId('mcp-category-tab-all').getAttribute('aria-selected')).toBe('true');
    expect(screen.getByTestId('mcp-category-tab-popular').textContent).toBe('Popular');
    expect(screen.getByTestId('mcp-category-tab-coding').textContent).toBe('Coding & Web');
    expect(screen.getByTestId('mcp-category-tab-cloud').textContent).toBe('Cloud & Data');
    expect(screen.getByTestId('mcp-category-tab-productivity').textContent).toBe('Productivity & Design');
    expect(screen.queryByTestId('mcp-category-tab-local')).toBeNull();
    expect(screen.queryByText('Local & Memory')).toBeNull();

    expect(screen.getByTestId('mcp-entry-Supabase')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Notion')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Linear')).toBeDefined();
    expect(screen.queryByTestId('mcp-entry-Filesystem')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Memory')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Sequential Thinking')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Google Calendar')).toBeNull();
  });

  it('filters to the 6 popular tools when Popular tab is clicked and shows Popular badge', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));

    fireEvent.click(screen.getByTestId('mcp-category-tab-popular'));

    expect(screen.getByTestId('mcp-category-tab-popular').getAttribute('aria-selected')).toBe('true');
    expect(screen.getByTestId('mcp-entry-GitHub')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Context7')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Playwright')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Notion')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Supabase')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Linear')).toBeDefined();
    expect(screen.getByTestId('mcp-popular-badge-Context7').textContent).toBe('Popular');
    expect(screen.getByTestId('mcp-popular-badge-Supabase').textContent).toBe('Popular');
    expect(screen.getByTestId('mcp-popular-badge-Notion').textContent).toBe('Popular');
    expect(screen.getByTestId('mcp-popular-badge-Linear').textContent).toBe('Popular');

    expect(screen.queryByTestId('mcp-entry-Postgres')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Cloudflare')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Slack')).toBeNull();
  });

  it('filters to Cloud & Data tools when Cloud & Data tab is clicked', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));

    fireEvent.click(screen.getByTestId('mcp-category-tab-cloud'));

    expect(screen.getByTestId('mcp-entry-Supabase')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Postgres')).toBeDefined();
    expect(screen.getByTestId('mcp-entry-Cloudflare')).toBeDefined();

    expect(screen.queryByTestId('mcp-entry-GitHub')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Context7')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Slack')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Notion')).toBeNull();
  });

  it('combines search text and selected category tab', async () => {
    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));

    fireEvent.click(screen.getByTestId('mcp-category-tab-cloud'));
    fireEvent.change(screen.getByTestId('mcp-installer-search'), { target: { value: 'cloud' } });

    expect(screen.getByTestId('mcp-entry-Cloudflare')).toBeDefined();
    expect(screen.queryByTestId('mcp-entry-Supabase')).toBeNull();
    expect(screen.queryByTestId('mcp-entry-Postgres')).toBeNull();

    fireEvent.change(screen.getByTestId('mcp-installer-search'), { target: { value: 'github' } });
    expect(screen.queryByTestId('mcp-entry-GitHub')).toBeNull();
    expect(screen.getByTestId('mcp-empty-state')).toBeDefined();

    fireEvent.click(screen.getByTestId('mcp-category-tab-all'));
    expect(screen.getByTestId('mcp-entry-GitHub')).toBeDefined();
  });

  it('falls back cleanly to 5 default category tabs without Local & Memory when API omits categories', async () => {
    mockApi.get.mockImplementation((url: string) => {
      if (url === '/mcp/catalog') return Promise.resolve({ catalog: CATEGORIZED_CATALOG });
      if (url === '/mcp/installed') return Promise.resolve({ installed: [] });
      if (url === '/settings') return Promise.resolve({ mcp_servers: [] });
      return Promise.resolve({});
    });

    render(<McpInstaller />);
    await waitFor(() => screen.getByTestId('mcp-entry-GitHub'));

    expect(screen.getByTestId('mcp-category-tabs')).toBeDefined();
    expect(screen.getByTestId('mcp-category-tab-all')).toBeDefined();
    expect(screen.getByTestId('mcp-category-tab-popular')).toBeDefined();
    expect(screen.getByTestId('mcp-category-tab-coding')).toBeDefined();
    expect(screen.getByTestId('mcp-category-tab-cloud')).toBeDefined();
    expect(screen.getByTestId('mcp-category-tab-productivity')).toBeDefined();
    expect(screen.queryByTestId('mcp-category-tab-local')).toBeNull();
    expect(screen.queryByText('Local & Memory')).toBeNull();

    fireEvent.click(screen.getByTestId('mcp-category-tab-cloud'));
    expect(screen.getByTestId('mcp-entry-Supabase')).toBeDefined();
    expect(screen.queryByTestId('mcp-entry-GitHub')).toBeNull();
  });

  it('catches rejected mount fetches cleanly without unhandled promise rejections', async () => {
    mockApi.get.mockRejectedValue(new Error('offline'));
    render(<McpInstaller />);
    await waitFor(() => {
      expect(mockApi.get).toHaveBeenCalledWith('/mcp/catalog');
      expect(mockApi.get).toHaveBeenCalledWith('/mcp/installed');
      expect(mockApi.get).toHaveBeenCalledWith('/settings');
    });
    expect(screen.getByTestId('mcp-installer')).toBeDefined();
  });
});
