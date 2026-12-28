import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Projects from './Projects'
import { useAppStore } from '../stores/app'
import { getProjectPrefs } from '../lib/projectPrefs'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
  },
}))

// jsdom does not provide window.matchMedia. Provide a minimal stub
// so components that use responsive breakpoints do not crash.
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

const mockProjectsResponse = {
  projects: [
    {
      name: 'torios',
      path: '/home/user/torios',
      has_git: true,
      file_count: 120,
      last_modified: new Date().toISOString(),
      description: 'Personal operating system',
      project_type: 'node',
    },
    {
      name: 'api-server',
      path: '/home/user/api-server',
      has_git: true,
      file_count: 45,
      last_modified: null,
      description: null,
      project_type: 'python',
    },
    {
      name: 'my-scripts',
      path: '/home/user/my-scripts',
      has_git: false,
      file_count: 3,
      last_modified: new Date(Date.now() - 86400000).toISOString(),
      description: 'Random utility scripts',
      project_type: 'folder',
    },
  ],
}

function renderProjects() {
  return render(
    <MemoryRouter>
      <Projects />
    </MemoryRouter>
  )
}

describe('Projects page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useAppStore.setState({ chatOpen: false, osName: 'yourOS', darkMode: true })
    mockedApiGet.mockResolvedValue(mockProjectsResponse)
  })

  it('renders the page title', async () => {
    renderProjects()
    expect(screen.getAllByRole('heading', { name: 'Projects' }).length).toBeGreaterThan(0)
  })

  it('renders subtitle text', async () => {
    renderProjects()
    expect(
      screen.getByText('Local folders on your computer that yourOS can read, chat about, and run agents in.')
    ).toBeInTheDocument()
  })

  it('fetches and renders project cards on mount', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('torios')).toBeInTheDocument()
    })
    expect(screen.getByText('api-server')).toBeInTheDocument()
    expect(screen.getByText('my-scripts')).toBeInTheDocument()
  })

  it('calls api.get with /projects on mount', async () => {
    renderProjects()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/projects')
    })
  })

  it('shows loading state before data arrives', () => {
    mockedApiGet.mockReturnValue(new Promise(() => {}))
    renderProjects()

    expect(screen.getByTestId('loading-state')).toBeInTheDocument()
  })

  it('shows project descriptions when available', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('Personal operating system')).toBeInTheDocument()
    })
    expect(screen.getByText('Random utility scripts')).toBeInTheDocument()
  })

  it('shows project type badges', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('Node.js')).toBeInTheDocument()
    })
    expect(screen.getByText('Python')).toBeInTheDocument()
    expect(screen.getByText('Folder')).toBeInTheDocument()
  })

  it('shows git badges for projects with git', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('torios')).toBeInTheDocument()
    })

    const gitBadges = screen.getAllByText('git')
    // torios and api-server have git, my-scripts does not
    expect(gitBadges.length).toBe(2)
  })

  it('shows file count for each project', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('120 items')).toBeInTheDocument()
    })
    expect(screen.getByText('45 items')).toBeInTheDocument()
    expect(screen.getByText('3 items')).toBeInTheDocument()
  })

  it('shows empty state when no projects', async () => {
    mockedApiGet.mockResolvedValue({ projects: [] })
    renderProjects()

    await waitFor(() => {
      expect(screen.getByTestId('empty-state')).toBeInTheDocument()
    })
    expect(screen.getByText('No projects yet')).toBeInTheDocument()
  })

  it('shows error banner on API failure', async () => {
    mockedApiGet.mockRejectedValue(new Error('Network error'))
    renderProjects()

    await waitFor(() => {
      expect(screen.getByTestId('error-banner')).toBeInTheDocument()
    })
    expect(
      screen.getByText('Could not load your projects. Check that yourOS is running and try again.')
    ).toBeInTheDocument()
  })

  it('empty state with icon renders when no projects', async () => {
    mockedApiGet.mockResolvedValue({ projects: [] })
    renderProjects()

    await waitFor(() => {
      expect(screen.getByTestId('empty-state')).toBeInTheDocument()
    })
    // The EmptyState description is present
    expect(screen.getByText('Add a folder to your workspace on this computer and it will appear here.')).toBeInTheDocument()
  })

  it('shows project count in footer', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('3 projects in workspace')).toBeInTheDocument()
    })
  })

  it('shows singular "project" for single project', async () => {
    mockedApiGet.mockResolvedValue({
      projects: [mockProjectsResponse.projects[0]],
    })
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('1 project in workspace')).toBeInTheDocument()
    })
  })

  it('has a Refresh button', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('Refresh')).toBeInTheDocument()
    })
  })

  it('Refresh button refetches data', async () => {
    renderProjects()

    await waitFor(() => {
      expect(mockedApiGet.mock.calls.length).toBeGreaterThanOrEqual(1)
    })
    const initialCalls = mockedApiGet.mock.calls.length

    fireEvent.click(screen.getByText('Refresh'))

    await waitFor(() => {
      expect(mockedApiGet.mock.calls.length).toBeGreaterThan(initialCalls)
    })
  })

  it('shows project paths', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('/home/user/torios')).toBeInTheDocument()
    })
    expect(screen.getByText('/home/user/api-server')).toBeInTheDocument()
    expect(screen.getByText('/home/user/my-scripts')).toBeInTheDocument()
  })

  it('clicking a folder card reveals quick actions and Ask in chat opens chat with a prefill', async () => {
    useAppStore.setState({ chatOpen: false, chatPrefill: null })
    renderProjects()

    await waitFor(() => {
      expect(screen.getByTestId('project-card-torios')).toBeInTheDocument()
    })

    expect(screen.queryByTestId('project-actions-torios')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('project-card-torios'))

    expect(screen.getByTestId('project-actions-torios')).toBeInTheDocument()
    expect(screen.getByText(/Folder on this computer:/i)).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('project-ask-chat-torios'))
    expect(useAppStore.getState().chatOpen).toBe(true)
    expect(useAppStore.getState().chatPrefill).toContain('/home/user/torios')
  })

  it('filters workspace folders with the search bar and supports clearing', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByText('torios')).toBeInTheDocument()
    })

    const searchInput = screen.getByTestId('projects-search-input')
    fireEvent.change(searchInput, { target: { value: 'utility' } })

    expect(screen.getByText('my-scripts')).toBeInTheDocument()
    expect(screen.queryByText('torios')).not.toBeInTheDocument()
    expect(screen.queryByText('api-server')).not.toBeInTheDocument()

    // Clearing restores all folders
    fireEvent.click(screen.getByTestId('projects-search-clear'))
    expect(screen.getByText('torios')).toBeInTheDocument()
    expect(screen.getByText('api-server')).toBeInTheDocument()

    // Non-matching search shows the filtered empty message
    fireEvent.change(searchInput, { target: { value: 'nonexistent-folder-xyz' } })
    expect(screen.getByTestId('projects-search-empty')).toBeInTheDocument()
  })

  it('supports Pin/Unpin and Rename display name / Reset name on workspace folder cards', async () => {
    renderProjects()

    await waitFor(() => {
      expect(screen.getByTestId('project-card-torios')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByTestId('project-card-torios'))

    // Pin the folder
    const pinBtn = screen.getByTestId('project-pin-torios')
    expect(pinBtn).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(pinBtn)
    expect(pinBtn).toHaveAttribute('aria-pressed', 'true')
    expect(getProjectPrefs().pinnedPaths).toEqual(['/home/user/torios'])

    // Rename display name
    fireEvent.click(screen.getByTestId('project-rename-torios'))
    const input = screen.getByTestId('project-rename-input-torios')
    fireEvent.change(input, { target: { value: 'Home Base' } })
    fireEvent.click(screen.getByTestId('project-rename-save-torios'))

    expect(screen.getByText('Home Base')).toBeInTheDocument()
    expect(screen.getByText('Folder: torios')).toBeInTheDocument()
    expect(getProjectPrefs().nicknames['/home/user/torios']).toBe('Home Base')

    // Search finds it by custom nickname
    const searchInput = screen.getByTestId('projects-search-input')
    fireEvent.change(searchInput, { target: { value: 'Home Base' } })
    expect(screen.getByText('Home Base')).toBeInTheDocument()
    expect(screen.queryByText('api-server')).not.toBeInTheDocument()
    fireEvent.change(searchInput, { target: { value: '' } })

    // Saving blank whitespace restores original folder name
    fireEvent.click(screen.getByTestId('project-rename-torios'))
    fireEvent.change(screen.getByTestId('project-rename-input-torios'), { target: { value: '   ' } })
    fireEvent.click(screen.getByTestId('project-rename-save-torios'))

    expect(screen.queryByText('Home Base')).not.toBeInTheDocument()
    expect(screen.getByText('torios')).toBeInTheDocument()
    expect(getProjectPrefs().nicknames['/home/user/torios']).toBeUndefined()
  })
})

describe('Theme (pillar) chips and filter', () => {
  const pillarProjects = {
    projects: [
      { ...mockProjectsResponse.projects[0], pillar: 'Growth' },
      { ...mockProjectsResponse.projects[1], pillar: null },
    ],
  }

  function mockWithPillars(pillars: string[]) {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/projects') return Promise.resolve(pillarProjects)
      if (path === '/enterprise/lists') return Promise.resolve({ job_roles: [], pillars })
      return Promise.resolve({})
    })
  }

  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({
      chatOpen: false,
      osName: 'yourOS',
      darkMode: true,
      enterpriseEnabled: true,
      enterpriseRuntimeReady: true,
    })
    mockWithPillars(['Growth', 'Trust'])
  })

  it('does not fetch /enterprise/lists in Personal mode when enterpriseEnabled is false', async () => {
    useAppStore.setState({ enterpriseEnabled: false, enterpriseRuntimeReady: false })
    renderProjects()
    await waitFor(() => {
      expect(screen.getByText('torios')).toBeInTheDocument()
    })
    expect(mockedApiGet.mock.calls.some(([u]) => u === '/enterprise/lists')).toBe(false)
    expect(screen.queryByTestId('pillar-filter')).not.toBeInTheDocument()
  })

  it('renders a theme chip on projects that have a pillar', async () => {
    renderProjects()
    await waitFor(() => {
      expect(screen.getByText('torios')).toBeInTheDocument()
    })
    expect(screen.getByTestId('pillar-chip-torios')).toHaveTextContent('Growth')
    expect(screen.queryByTestId('pillar-chip-api-server')).not.toBeInTheDocument()
  })

  it('hides the theme filter when the org pillars list is empty', async () => {
    mockWithPillars([])
    renderProjects()
    await waitFor(() => {
      expect(screen.getByText('torios')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('pillar-filter')).not.toBeInTheDocument()
  })

  it('filtering by a theme hides projects that are not tagged with it', async () => {
    renderProjects()
    await waitFor(() => {
      expect(screen.getByTestId('pillar-filter')).toBeInTheDocument()
    })
    fireEvent.change(screen.getByTestId('pillar-filter-select'), { target: { value: 'Growth' } })
    await waitFor(() => {
      expect(screen.queryByText('api-server')).not.toBeInTheDocument()
    })
    expect(screen.getByText('torios')).toBeInTheDocument()
  })
})
