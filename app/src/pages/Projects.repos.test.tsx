import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Projects from './Projects'
import { useAppStore } from '../stores/app'
import { ACTIVE_REPO_CHANGED_EVENT } from '../components/RepoSwitcher'
import { getProjectPrefs } from '../lib/projectPrefs'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    delete: vi.fn(),
  },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

import { api } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)
const mockedApiDelete = vi.mocked(api.delete)

const mockRepos = [
  {
    name: 'torios',
    path: '/Users/dev/torios',
    is_active: true,
    branch: 'main',
    ostk_initialized: true,
    ostk_socket_live: true,
  },
  {
    name: 'demo-web-app',
    path: '/Users/dev/demo-web-app',
    is_active: false,
    branch: 'feat/treehouse',
    ostk_initialized: false,
    ostk_socket_live: false,
  },
]

const mockWorkspaceFolders = [
  {
    name: 'observations',
    path: '/Users/dev/torios/observations',
    has_git: false,
    file_count: 14,
    last_modified: null,
    description: 'Notes and field observations',
    project_type: 'folder',
  },
]

function mockEndpoints(repos = mockRepos, activeRepoPath = '/Users/dev/torios') {
  mockedApiGet.mockImplementation((path: string) => {
    if (path === '/projects/repos') {
      return Promise.resolve({ repos, active_repo_path: activeRepoPath })
    }
    if (path === '/projects') {
      return Promise.resolve({ projects: mockWorkspaceFolders })
    }
    if (path === '/enterprise/lists') {
      return Promise.resolve({ job_roles: [], pillars: [] })
    }
    return Promise.resolve({})
  })
}

function renderProjects() {
  return render(
    <MemoryRouter>
      <Projects />
    </MemoryRouter>,
  )
}

describe('Projects page managed repositories section', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useAppStore.setState({
      chatOpen: false,
      osName: 'yourOS',
      darkMode: true,
      activeRepoPath: '/Users/dev/torios',
    })
    mockEndpoints()
  })

  it('renders discovered repos from /projects/repos alongside workspace folders', async () => {
    renderProjects()

    const reposSection = await screen.findByTestId('managed-repos-section')
    expect(within(reposSection).getByText('Repositories')).toBeInTheDocument()
    expect(within(reposSection).getByText('torios')).toBeInTheDocument()
    expect(within(reposSection).getByText('/Users/dev/torios')).toBeInTheDocument()
    expect(within(reposSection).getByText('main')).toBeInTheDocument()
    expect(within(reposSection).getByText('Active')).toBeInTheDocument()
    expect(within(reposSection).getByTestId('repo-ostk-badge-torios')).toHaveTextContent('Tracking enabled')

    expect(within(reposSection).getByText('demo-web-app')).toBeInTheDocument()
    expect(within(reposSection).getByText('/Users/dev/demo-web-app')).toBeInTheDocument()
    expect(within(reposSection).getByText('feat/treehouse')).toBeInTheDocument()
    expect(within(reposSection).getByTestId('repo-ostk-badge-demo-web-app')).toHaveTextContent('Not tracked')

    // Workspace folders section stays visible underneath with a clear subheading
    expect(screen.getByText('Workspace folders')).toBeInTheDocument()
    expect(screen.getByText('observations')).toBeInTheDocument()
  })

  it('switches the active repo, updates app store, and dispatches ACTIVE_REPO_CHANGED_EVENT', async () => {
    mockedApiPost.mockResolvedValue({
      active_repo_path: '/Users/dev/demo-web-app',
      name: 'demo-web-app',
      ostk_initialized: false,
      ostk_socket_live: false,
    })

    const onRepoChanged = vi.fn()
    window.addEventListener(ACTIVE_REPO_CHANGED_EVENT, onRepoChanged)

    try {
      renderProjects()

      const switchBtn = await screen.findByTestId('switch-repo-demo-web-app')
      fireEvent.click(switchBtn)

      await waitFor(() => {
        expect(mockedApiPost).toHaveBeenCalledWith('/projects/active-repo', {
          path: '/Users/dev/demo-web-app',
        })
      })

      expect(useAppStore.getState().activeRepoPath).toBe('/Users/dev/demo-web-app')
      expect(onRepoChanged).toHaveBeenCalledTimes(1)
      const eventDetail = (onRepoChanged.mock.calls[0][0] as CustomEvent).detail
      expect(eventDetail).toMatchObject({
        path: '/Users/dev/demo-web-app',
        ostk_initialized: false,
        ostk_socket_live: false,
      })
    } finally {
      window.removeEventListener(ACTIVE_REPO_CHANGED_EVENT, onRepoChanged)
    }
  })

  it('initializes ostk on a repo without .ostk and refreshes repo status', async () => {
    let initialized = false
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/projects/repos') {
        return Promise.resolve({
          active_repo_path: '/Users/dev/torios',
          repos: mockRepos.map((r) =>
            r.name === 'demo-web-app' && initialized
              ? { ...r, ostk_initialized: true, ostk_socket_live: true }
              : r,
          ),
        })
      }
      if (path === '/projects') {
        return Promise.resolve({ projects: mockWorkspaceFolders })
      }
      if (path === '/enterprise/lists') {
        return Promise.resolve({ job_roles: [], pillars: [] })
      }
      return Promise.resolve({})
    })

    mockedApiPost.mockImplementation((path: string) => {
      if (path === '/projects/ostk-init') {
        initialized = true
        return Promise.resolve({
          initialized: true,
          path: '/Users/dev/demo-web-app',
          ostk_initialized: true,
          ostk_socket_live: true,
        })
      }
      return Promise.resolve({})
    })

    renderProjects()

    const initBtn = await screen.findByTestId('repo-init-ostk-demo-web-app')
    expect(initBtn).toHaveTextContent('Enable task & agent tracking')
    fireEvent.click(initBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/projects/ostk-init', {
        path: '/Users/dev/demo-web-app',
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('repo-ostk-badge-demo-web-app')).toHaveTextContent('Tracking enabled')
    })
    expect(screen.queryByTestId('repo-init-ostk-demo-web-app')).not.toBeInTheDocument()
  })

  it('refreshes both repos and workspace folders when clicking Refresh', async () => {
    renderProjects()

    await screen.findByTestId('managed-repos-section')
    const initialRepoCalls = mockedApiGet.mock.calls.filter(([p]) => p === '/projects/repos').length
    const initialProjectCalls = mockedApiGet.mock.calls.filter(([p]) => p === '/projects').length

    fireEvent.click(screen.getByText('Refresh'))

    await waitFor(() => {
      const nextRepoCalls = mockedApiGet.mock.calls.filter(([p]) => p === '/projects/repos').length
      const nextProjectCalls = mockedApiGet.mock.calls.filter(([p]) => p === '/projects').length
      expect(nextRepoCalls).toBeGreaterThan(initialRepoCalls)
      expect(nextProjectCalls).toBeGreaterThan(initialProjectCalls)
    })
  })

  it('switches cleanly between All, Repositories, and Folders pill tabs and filters both with search', async () => {
    renderProjects()

    await screen.findByTestId('managed-repos-section')

    // Default All tab shows both sections and total count
    expect(screen.getByTestId('projects-tab-all')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('managed-repos-section')).toBeInTheDocument()
    expect(screen.getByText('observations')).toBeInTheDocument()

    // Repositories tab hides workspace folders
    fireEvent.click(screen.getByTestId('projects-tab-repos'))
    expect(screen.getByTestId('projects-tab-repos')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('managed-repos-section')).toBeInTheDocument()
    expect(screen.queryByText('observations')).not.toBeInTheDocument()

    // Folders tab hides repositories section
    fireEvent.click(screen.getByTestId('projects-tab-folders'))
    expect(screen.getByTestId('projects-tab-folders')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByTestId('managed-repos-section')).not.toBeInTheDocument()
    expect(screen.getByText('observations')).toBeInTheDocument()

    // Back to All and filter by repo branch
    fireEvent.click(screen.getByTestId('projects-tab-all'))
    fireEvent.change(screen.getByTestId('projects-search-input'), { target: { value: 'treehouse' } })
    expect(screen.getByText('demo-web-app')).toBeInTheDocument()
    expect(screen.queryByText('torios')).not.toBeInTheDocument()
    expect(screen.queryByText('observations')).not.toBeInTheDocument()
  })

  it('hides a non-active repo locally without calling any delete endpoint and restores it with Show again', async () => {
    renderProjects()

    const reposSection = await screen.findByTestId('managed-repos-section')
    expect(within(reposSection).queryByTestId('hide-repo-torios')).not.toBeInTheDocument()

    const hideBtn = within(reposSection).getByTestId('hide-repo-demo-web-app')
    expect(hideBtn).toHaveAttribute('title', 'Hide from yourOS without deleting files')
    fireEvent.click(hideBtn)

    // Removed from main list immediately, with no delete or post API calls
    expect(within(reposSection).queryByText('demo-web-app')).not.toBeInTheDocument()
    expect(within(reposSection).getByText('torios')).toBeInTheDocument()
    expect(mockedApiDelete).not.toHaveBeenCalled()
    expect(mockedApiPost).not.toHaveBeenCalled()
    expect(localStorage.getItem('myos-hidden-projects')).toBe(
      JSON.stringify(['/Users/dev/demo-web-app']),
    )

    // Collapsible Hidden projects section appears at bottom
    const hiddenSection = screen.getByTestId('hidden-projects-section')
    const toggleBtn = within(hiddenSection).getByTestId('hidden-projects-toggle')
    expect(toggleBtn).toHaveTextContent('Hidden projects (1)')
    expect(within(hiddenSection).queryByTestId('unhide-repo-demo-web-app')).not.toBeInTheDocument()

    // Expand and restore via Show again
    fireEvent.click(toggleBtn)
    const unhideBtn = within(hiddenSection).getByTestId('unhide-repo-demo-web-app')
    expect(unhideBtn).toHaveTextContent('Show again')
    fireEvent.click(unhideBtn)

    expect(within(reposSection).getByText('demo-web-app')).toBeInTheDocument()
    expect(screen.queryByTestId('hidden-projects-section')).not.toBeInTheDocument()
    expect(localStorage.getItem('myos-hidden-projects')).toBe(JSON.stringify([]))
  })

  it('opens a repo folder in the native file manager via POST /projects/open-folder', async () => {
    mockedApiPost.mockResolvedValue({
      opened: true,
      path: '/Users/dev/demo-web-app',
    })

    renderProjects()

    const openBtn = await screen.findByTestId('open-folder-repo-demo-web-app')
    expect(openBtn).toHaveAttribute('title')
    fireEvent.click(openBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/projects/open-folder', {
        path: '/Users/dev/demo-web-app',
      })
    })
  })

  it('pins/unpins repos and renames/resets display names without calling any backend API', async () => {
    renderProjects()

    const reposSection = await screen.findByTestId('managed-repos-section')
    const pinBtn = within(reposSection).getByTestId('pin-repo-demo-web-app')
    expect(pinBtn).toHaveAttribute('aria-pressed', 'false')
    expect(pinBtn).toHaveTextContent('Pin')

    fireEvent.click(pinBtn)
    expect(pinBtn).toHaveAttribute('aria-pressed', 'true')
    expect(pinBtn).toHaveTextContent('Unpin')
    expect(getProjectPrefs().pinnedPaths).toEqual(['/Users/dev/demo-web-app'])

    // Rename display name
    fireEvent.click(within(reposSection).getByTestId('rename-repo-demo-web-app'))
    const input = within(reposSection).getByTestId('rename-input-repo-demo-web-app')
    fireEvent.change(input, { target: { value: 'Treehouse App' } })
    fireEvent.click(within(reposSection).getByTestId('rename-save-repo-demo-web-app'))

    expect(within(reposSection).getByText('Treehouse App')).toBeInTheDocument()
    expect(within(reposSection).getByText('Folder: demo-web-app')).toBeInTheDocument()
    expect(getProjectPrefs().nicknames['/Users/dev/demo-web-app']).toBe('Treehouse App')

    // Search matches both custom nickname and real folder name
    const searchInput = screen.getByTestId('projects-search-input')
    fireEvent.change(searchInput, { target: { value: 'Treehouse App' } })
    expect(within(reposSection).getByText('Treehouse App')).toBeInTheDocument()
    expect(within(reposSection).queryByText('torios')).not.toBeInTheDocument()

    fireEvent.change(searchInput, { target: { value: 'demo-web-app' } })
    expect(within(reposSection).getByText('Treehouse App')).toBeInTheDocument()
    fireEvent.change(searchInput, { target: { value: '' } })

    // Reset name restores original folder name
    fireEvent.click(within(reposSection).getByTestId('reset-name-repo-demo-web-app'))
    expect(within(reposSection).queryByText('Treehouse App')).not.toBeInTheDocument()
    expect(within(reposSection).getByText('demo-web-app')).toBeInTheDocument()
    expect(getProjectPrefs().nicknames['/Users/dev/demo-web-app']).toBeUndefined()

    // Unpin restores unpinned state
    fireEvent.click(within(reposSection).getByTestId('pin-repo-demo-web-app'))
    expect(getProjectPrefs().pinnedPaths).toEqual([])

    // No backend mutation calls were made for pin or rename
    expect(mockedApiPost).not.toHaveBeenCalled()
    expect(mockedApiDelete).not.toHaveBeenCalled()
  })

  it('keeps independent nicknames and pins for identically named repo folders', async () => {
    const duplicateRepos = [
      {
        name: 'app',
        path: '/Users/dev/work/app',
        is_active: true,
        branch: 'main',
        ostk_initialized: true,
        ostk_socket_live: false,
      },
      {
        name: 'app',
        path: '/Users/dev/personal/app',
        is_active: false,
        branch: 'feat/fun',
        ostk_initialized: false,
        ostk_socket_live: false,
      },
    ]
    useAppStore.setState({ activeRepoPath: '/Users/dev/work/app' })
    mockEndpoints(duplicateRepos, '/Users/dev/work/app')

    renderProjects()

    const reposSection = await screen.findByTestId('managed-repos-section')
    const renameButtons = within(reposSection).getAllByTestId('rename-repo-app')
    expect(renameButtons).toHaveLength(2)

    // Rename only the second folder (/Users/dev/personal/app)
    fireEvent.click(renameButtons[1])
    const input = within(reposSection).getByTestId('rename-input-repo-app')
    fireEvent.change(input, { target: { value: 'Personal App' } })
    fireEvent.click(within(reposSection).getByTestId('rename-save-repo-app'))

    // Pin only the first folder (/Users/dev/work/app)
    const pinButtons = within(reposSection).getAllByTestId('pin-repo-app')
    fireEvent.click(pinButtons[0])

    expect(getProjectPrefs().nicknames).toEqual({
      '/Users/dev/personal/app': 'Personal App',
    })
    expect(getProjectPrefs().pinnedPaths).toEqual(['/Users/dev/work/app'])
    expect(within(reposSection).getByText('Personal App')).toBeInTheDocument()
    expect(within(reposSection).getByText('app')).toBeInTheDocument()
  })

  it('records recent project only when switching succeeds from Projects page', async () => {
    mockedApiPost.mockRejectedValueOnce(new Error('Switch error'))
    renderProjects()

    const switchBtn = await screen.findByTestId('switch-repo-demo-web-app')
    fireEvent.click(switchBtn)

    await screen.findByTestId('repo-action-error')
    expect(getProjectPrefs().recentPaths).toEqual([])

    mockedApiPost.mockResolvedValueOnce({
      active_repo_path: '/Users/dev/demo-web-app',
      name: 'demo-web-app',
    })
    fireEvent.click(screen.getByTestId('switch-repo-demo-web-app'))

    await waitFor(() => {
      expect(getProjectPrefs().recentPaths).toEqual(['/Users/dev/demo-web-app'])
    })
  })
})
