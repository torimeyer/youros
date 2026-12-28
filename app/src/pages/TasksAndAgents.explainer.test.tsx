import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Tasks from './Tasks'
import Agents from './Agents'
import { _resetSidebarBus } from '../lib/sidebarBus'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/api')>()
  return {
    ...actual,
    api: {
      get: vi.fn(),
      post: vi.fn(),
      put: vi.fn(),
      patch: vi.fn(),
      delete: vi.fn(),
    },
  }
})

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

describe('Tasks page plain-English explainer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    _resetSidebarBus()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
    useRunningAgentsStore.setState({ agents: [], summaryNames: new Set() })
    mockedApiGet.mockImplementation(async (path: string) => {
      if (path === '/tasks' || path.startsWith('/tasks?')) return { tasks: [] }
      if (path === '/labels') return { labels: [] }
      return {}
    })
    mockedApiPost.mockResolvedValue({})
  })

  it('renders a concise Tasks intro with an accessible ? help toggle revealing the full cross-session explainer', async () => {
    render(
      <MemoryRouter>
        <Tasks />
      </MemoryRouter>
    )

    const explainer = await screen.findByTestId('tasks-explainer')
    expect(explainer).toBeInTheDocument()
    expect(explainer).toHaveTextContent(/Shared backlog saved across sessions and background agents/i)
    expect(explainer.textContent).not.toContain('\u2014')

    const helpToggle = screen.getByTestId('tasks-help-toggle')
    expect(helpToggle).toHaveAttribute('aria-label', 'How tasks work')
    expect(helpToggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('tasks-help-details')).not.toBeInTheDocument()

    fireEvent.click(helpToggle)

    expect(helpToggle).toHaveAttribute('aria-expanded', 'true')
    const details = screen.getByTestId('tasks-help-details')
    expect(details).toBeInTheDocument()
    expect(details).toHaveTextContent(/shared project backlog across Claude, Gemini, and Codex/i)
    expect(details).toHaveTextContent(/temporary checklists inside a single chat/i)
    expect(details).toHaveTextContent(/stay saved between sessions/i)
    expect(details).toHaveTextContent(/handed off to background agents/i)
    expect(details.textContent).not.toContain('\u2014')
  })
})

describe('Agents page plain-English explainer and empty state', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    _resetSidebarBus()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
    useRunningAgentsStore.setState({ agents: [], summaryNames: new Set() })
    mockedApiGet.mockImplementation(async (path: string) => {
      if (path === '/agents') return { daemon_running: true, status: 'ok', active: [], agents: [] }
      if (path === '/agents/templates') return { templates: [] }
      if (path.includes('/nudges')) return { agent: 'test', nudges: [], session_nudges: [] }
      return {}
    })
    mockedApiPost.mockResolvedValue({ ok: true })
  })

  it('renders the clean idle Agents state without duplicating the top Agents banner or empty Active Sessions heading', async () => {
    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>
    )

    expect(await screen.findByRole('heading', { name: 'No agents running' })).toBeInTheDocument()
    expect(screen.queryByText('Active Sessions')).not.toBeInTheDocument()
    expect(screen.queryByTestId('agents-explainer')).not.toBeInTheDocument()
  })

  it('renders the clean idle empty state with plain-English description, secondary shortcuts, and Start an agent CTA', async () => {
    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>
    )

    const emptyState = await screen.findByTestId('empty-state')
    expect(emptyState).toBeInTheDocument()
    expect(screen.queryByText(/Click a template below/i)).not.toBeInTheDocument()

    expect(emptyState).toHaveTextContent(/No agents running/i)
    expect(emptyState).toHaveTextContent(
      /Start a background agent to edit files, run tests, or finish a task while you work elsewhere/i
    )
    expect(emptyState.textContent).not.toContain('\u2014')
    expect(screen.getByTestId('empty-state-choose-template')).toBeInTheDocument()
    expect(screen.getByTestId('empty-state-browse-tasks')).toBeInTheDocument()

    const startBtn = screen.getByRole('button', { name: 'Start an agent' })
    expect(startBtn).toBeInTheDocument()

    fireEvent.click(startBtn)
    expect(screen.getByPlaceholderText(/Agent name/i)).toBeInTheDocument()
  })
})
