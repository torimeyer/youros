import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Projects from './Projects'
import { useAppStore } from '../stores/app'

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

const mockProjects = [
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
]

function renderProjects() {
  return render(
    <MemoryRouter>
      <Projects />
    </MemoryRouter>,
  )
}

describe('Projects page safe delete and bulk delete', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: false, osName: 'yourOS', darkMode: true, activeRepoPath: null })
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/projects') {
        return Promise.resolve({ projects: mockProjects })
      }
      if (path === '/projects/repos') {
        return Promise.resolve({ repos: [], active_repo_path: null })
      }
      if (path === '/enterprise/lists') {
        return Promise.resolve({ job_roles: [], pillars: [] })
      }
      return Promise.resolve({})
    })
  })

  it('opens a confirmation modal on card delete, never deletes before confirm, then moves to Trash and shows banner', async () => {
    mockedApiDelete.mockResolvedValue({
      deleted: true,
      name: 'my-scripts',
      original_path: '/home/user/my-scripts',
      trash_path: '/Users/dev/.Trash/my-scripts',
    })

    renderProjects()

    const deleteBtn = await screen.findByTestId('project-delete-btn-my-scripts')
    fireEvent.click(deleteBtn)

    // Clicking the trash icon should not expand the card or delete immediately.
    expect(screen.queryByTestId('project-actions-my-scripts')).not.toBeInTheDocument()
    expect(mockedApiDelete).not.toHaveBeenCalled()

    const modal = screen.getByTestId('project-delete-modal')
    expect(modal).toHaveAttribute('role', 'dialog')
    expect(within(modal).getByText('Move "my-scripts" to Trash?')).toBeInTheDocument()
    expect(
      within(modal).getByText(
        'This moves the folder on your computer to your Trash so you can recover it anytime.',
      ),
    ).toBeInTheDocument()
    expect(within(modal).getByText('/home/user/my-scripts')).toBeInTheDocument()

    // Canceling closes modal without deleting.
    fireEvent.click(screen.getByTestId('project-delete-cancel-btn'))
    expect(screen.queryByTestId('project-delete-modal')).not.toBeInTheDocument()
    expect(mockedApiDelete).not.toHaveBeenCalled()

    // Re-open and confirm.
    fireEvent.click(screen.getByTestId('project-delete-btn-my-scripts'))
    fireEvent.click(screen.getByTestId('project-delete-confirm-btn'))

    await waitFor(() => {
      expect(mockedApiDelete).toHaveBeenCalledWith('/projects/my-scripts?confirm=true')
    })

    await waitFor(() => {
      expect(screen.queryByTestId('project-card-my-scripts')).not.toBeInTheDocument()
    })

    const banner = screen.getByTestId('projects-delete-banner')
    expect(banner).toHaveTextContent('my-scripts')
    expect(banner).toHaveTextContent('Trash')
  })

  it('allows deleting from the expanded quick-actions bar', async () => {
    mockedApiDelete.mockResolvedValue({
      deleted: true,
      name: 'api-server',
      original_path: '/home/user/api-server',
      trash_path: '/Users/dev/.Trash/api-server',
    })

    renderProjects()

    const card = await screen.findByTestId('project-card-api-server')
    fireEvent.click(card)

    const actions = screen.getByTestId('project-actions-api-server')
    const moveToTrashBtn = within(actions).getByRole('button', { name: /Move to Trash/i })
    fireEvent.click(moveToTrashBtn)

    expect(screen.getByTestId('project-delete-modal')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('project-delete-confirm-btn'))

    await waitFor(() => {
      expect(mockedApiDelete).toHaveBeenCalledWith('/projects/api-server?confirm=true')
    })

    await waitFor(() => {
      expect(screen.queryByTestId('project-card-api-server')).not.toBeInTheDocument()
    })
  })

  it('supports bulk selection and moves multiple folders to Trash with confirmation', async () => {
    mockedApiPost.mockResolvedValue({
      deleted: [
        {
          name: 'api-server',
          original_path: '/home/user/api-server',
          trash_path: '/Users/dev/.Trash/api-server',
        },
        {
          name: 'my-scripts',
          original_path: '/home/user/my-scripts',
          trash_path: '/Users/dev/.Trash/my-scripts',
        },
      ],
      failed: [],
      deleted_count: 2,
      failed_count: 0,
    })

    renderProjects()

    const toggleBtn = await screen.findByTestId('projects-bulk-select-toggle')
    fireEvent.click(toggleBtn)

    const bulkBar = screen.getByTestId('projects-bulk-bar')
    expect(bulkBar).toBeInTheDocument()
    expect(screen.getByTestId('projects-bulk-delete-btn')).toBeDisabled()

    // Select one via checkbox and one by clicking the card in bulk mode.
    fireEvent.click(screen.getByTestId('project-select-checkbox-api-server'))
    fireEvent.click(screen.getByTestId('project-card-my-scripts'))

    const bulkDeleteBtn = screen.getByTestId('projects-bulk-delete-btn')
    expect(bulkDeleteBtn).not.toBeDisabled()
    expect(bulkDeleteBtn).toHaveTextContent('Move selected to Trash (2)')

    fireEvent.click(bulkDeleteBtn)

    const modal = screen.getByTestId('project-delete-modal')
    expect(within(modal).getByText('Move 2 folders to Trash?')).toBeInTheDocument()
    expect(within(modal).getByText('api-server')).toBeInTheDocument()
    expect(within(modal).getByText('my-scripts')).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('project-delete-confirm-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/projects/bulk-delete', {
        names: ['api-server', 'my-scripts'],
        confirm: true,
      })
    })

    await waitFor(() => {
      expect(screen.queryByTestId('project-card-api-server')).not.toBeInTheDocument()
      expect(screen.queryByTestId('project-card-my-scripts')).not.toBeInTheDocument()
    })
    expect(screen.getByTestId('project-card-torios')).toBeInTheDocument()
    expect(screen.queryByTestId('projects-bulk-bar')).not.toBeInTheDocument()

    const banner = screen.getByTestId('projects-delete-banner')
    expect(banner).toHaveTextContent('2 folders')
    expect(banner).toHaveTextContent('Trash')
  })

  it('shows skipped folder reasons in the banner on partial bulk delete failure', async () => {
    mockedApiPost.mockResolvedValue({
      deleted: [
        {
          name: 'my-scripts',
          original_path: '/home/user/my-scripts',
          trash_path: '/Users/dev/.Trash/my-scripts',
        },
      ],
      failed: [
        {
          name: 'torios',
          reason: 'Cannot move the currently active repository to Trash. Switch to another folder first.',
        },
      ],
      deleted_count: 1,
      failed_count: 1,
    })

    renderProjects()

    fireEvent.click(await screen.findByTestId('projects-bulk-select-toggle'))
    fireEvent.click(screen.getByTestId('project-select-checkbox-torios'))
    fireEvent.click(screen.getByTestId('project-select-checkbox-my-scripts'))
    fireEvent.click(screen.getByTestId('projects-bulk-delete-btn'))
    fireEvent.click(screen.getByTestId('project-delete-confirm-btn'))

    await waitFor(() => {
      expect(screen.queryByTestId('project-card-my-scripts')).not.toBeInTheDocument()
    })
    expect(screen.getByTestId('project-card-torios')).toBeInTheDocument()

    const banner = screen.getByTestId('projects-delete-banner')
    expect(banner).toHaveTextContent('1 folder')
    expect(banner).toHaveTextContent('torios')
    expect(banner).toHaveTextContent('Cannot move the currently active repository to Trash.')
  })

  it('displays a clear error alert when backend rejects deletion', async () => {
    mockedApiDelete.mockRejectedValue(
      new Error('Cannot move the currently active repository to Trash. Switch to another folder first.'),
    )

    renderProjects()

    fireEvent.click(await screen.findByTestId('project-delete-btn-torios'))
    fireEvent.click(screen.getByTestId('project-delete-confirm-btn'))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(
      'Cannot move the currently active repository to Trash. Switch to another folder first.',
    )
    expect(screen.getByTestId('project-card-torios')).toBeInTheDocument()
  })
})
