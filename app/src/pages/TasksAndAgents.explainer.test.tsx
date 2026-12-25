import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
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

  it('renders a plain-English explainer distinguishing shared cross-session tasks from temporary chat checklists', async () => {
    render(
      <MemoryRouter>
        <Tasks />
      </MemoryRouter>
    )

    const explainer = await screen.findByTestId('tasks-explainer')
    expect(explainer).toBeInTheDocument()
    expect(explainer).toHaveTextContent(/shared project backlog across Claude, Gemini, and Codex/i)
    expect(explainer).toHaveTextContent(/temporary checklists inside a single chat/i)
    expect(explainer).toHaveTextContent(/stay saved between sessions/i)
    expect(explainer).toHaveTextContent(/handed off to background agents/i)
    expect(explainer.textContent).not.toContain('\u2014')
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

  it('renders the plain-English subtitle under Active Sessions', async () => {
    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>
    )

    const explainer = await screen.findByTestId('agents-explainer')
    expect(explainer).toBeInTheDocument()
    expect(explainer).toHaveTextContent(/Background workers that finish tasks on their own/i)
    expect(explainer).toHaveTextContent(/separate copy of your project/i)
    expect(explainer.textContent).not.toContain('\u2014')
  })

  it('replaces broken template copy with a 3-point When to use an agent guide and Start an agent CTA', async () => {
    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByTestId('empty-state')).toBeInTheDocument()
    })

    expect(screen.queryByText(/Click a template below/i)).not.toBeInTheDocument()

    const guide = screen.getByTestId('agents-when-to-use')
    expect(guide).toBeInTheDocument()
    expect(guide).toHaveTextContent(/When to use an agent/i)
    expect(guide).toHaveTextContent(/Use Chat/i)
    expect(guide).toHaveTextContent(/brainstorm, ask questions, or talk through a plan together/i)
    expect(guide).toHaveTextContent(/Start an Agent/i)
    expect(guide).toHaveTextContent(/handled in the background/i)
    expect(guide).toHaveTextContent(/Run several at once/i)
    expect(guide).toHaveTextContent(/without their file edits colliding/i)
    expect(guide.textContent).not.toContain('\u2014')

    const startBtn = screen.getByRole('button', { name: 'Start an agent' })
    expect(startBtn).toBeInTheDocument()

    fireEvent.click(startBtn)
    expect(screen.getByPlaceholderText(/Agent name/i)).toBeInTheDocument()
  })
})
