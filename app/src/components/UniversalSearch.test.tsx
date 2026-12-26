import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { UniversalSearch } from './UniversalSearch'
import { useAppStore } from '../stores/app'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

vi.mock('../lib/api', () => ({
  api: { get: vi.fn() },
}))

import { api } from '../lib/api'
const mockedApiGet = vi.mocked(api.get)

function renderSearch(open = true, onClose = vi.fn()) {
  return {
    onClose,
    ...render(
      <MemoryRouter>
        <UniversalSearch open={open} onClose={onClose} />
      </MemoryRouter>
    ),
  }
}

describe('UniversalSearch', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: false, enterpriseEnabled: false })
    mockedApiGet.mockResolvedValue({ tasks: [], query: '' })
  })

  it('renders nothing when open is false', () => {
    renderSearch(false)
    expect(screen.queryByTestId('universal-search')).not.toBeInTheDocument()
  })

  it('renders a search input when open is true', () => {
    renderSearch(true)
    expect(screen.getByTestId('universal-search')).toBeInTheDocument()
    expect(screen.getByTestId('universal-search-input')).toBeInTheDocument()
  })

  it('surfaces matching agent templates (e.g. Roadmap) when searching', async () => {
    renderSearch(true)
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'roadmap' } })
    expect(await screen.findByTestId('template-item-roadmap')).toBeInTheDocument()
  })

  it('calls onClose when Escape is pressed', () => {
    const onClose = vi.fn()
    renderSearch(true, onClose)
    const input = screen.getByTestId('universal-search-input')
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('calls onClose when clicking the backdrop', () => {
    const onClose = vi.fn()
    renderSearch(true, onClose)
    fireEvent.click(screen.getByTestId('universal-search-backdrop'))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('does not call onClose when clicking inside the modal', () => {
    const onClose = vi.fn()
    renderSearch(true, onClose)
    fireEvent.click(screen.getByTestId('universal-search'))
    expect(onClose).not.toHaveBeenCalled()
  })

  it('renders Navigate and Actions section headers', () => {
    renderSearch()
    expect(screen.getByText('Navigate')).toBeInTheDocument()
    expect(screen.getByText('Actions')).toBeInTheDocument()
  })

  it('renders Core nav items and omits purged Bucket 4 and disabled Enterprise items', () => {
    renderSearch()
    expect(screen.getByTestId('nav-item-home')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-tasks')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-specs')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-agents')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-projects')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-transcripts')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-break')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-settings')).toBeInTheDocument()
    for (const dead of ['gmail', 'calendar', 'drive', 'imessage', 'files', 'github', 'workflows', 'slack', 'jira', 'confluence']) {
      expect(screen.queryByTestId(`nav-item-${dead}`)).not.toBeInTheDocument()
    }
  })

  it('includes Enterprise nav items when enterpriseEnabled is true', () => {
    useAppStore.setState({ enterpriseEnabled: true })
    renderSearch()
    expect(screen.getByTestId('nav-item-slack')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-jira')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-confluence')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-portfolio')).toBeInTheDocument()
  })

  it('renders action items with shortcuts', () => {
    renderSearch()
    expect(screen.getByTestId('action-item-toggle-chat')).toBeInTheDocument()
    expect(screen.getByTestId('action-item-new-task')).toBeInTheDocument()
  })

  it('navigates on nav item click', () => {
    const onClose = vi.fn()
    renderSearch(true, onClose)
    fireEvent.click(screen.getByTestId('nav-item-agents'))
    expect(mockNavigate).toHaveBeenCalledWith('/agents')
    expect(onClose).toHaveBeenCalled()
  })

  it('ArrowDown moves selection and Enter activates it', () => {
    const onClose = vi.fn()
    renderSearch(true, onClose)
    const input = screen.getByTestId('universal-search-input')
    // selectedIndex starts at 0 (Home). ArrowDown → index 1 (Tasks).
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/tasks')
  })

  it('ArrowUp wraps from first to last item', () => {
    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    // 23 nav + 2 actions = 25 total. ArrowUp from 0 → 24 (last action = new-task).
    fireEvent.keyDown(input, { key: 'ArrowUp' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/tasks?new=1')
  })

  it('first item is highlighted by default', () => {
    renderSearch()
    const first = screen.getByTestId('nav-item-home')
    expect(first.className).toContain('bg-blue-500/20')
  })
})

describe('UniversalSearch navigation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  const allEmptyExcept = (overrides: Record<string, unknown>) => (url: string) => {
    if ((url as string).includes('/search?q=')) return Promise.resolve(overrides['/search'] ?? { tasks: [], query: '' })
    if ((url as string).includes('/search/deep')) return Promise.resolve(overrides['/search/deep'] ?? [])
    if ((url as string).includes('/search/recall')) return Promise.resolve(overrides['/recall'] ?? [])
    if ((url as string).includes('/agents')) return Promise.resolve(overrides['/agents'] ?? { agents: [] })
    if ((url as string).includes('/specs')) return Promise.resolve(overrides['/specs'] ?? { docs: [] })
    if ((url as string).includes('/docs/recent')) return Promise.resolve(overrides['/docs'] ?? { files: [] })
    return Promise.resolve({ tasks: [], query: '' })
  }

  it('clicking a task/needle result navigates to /tasks?focus=<id>', async () => {
    mockedApiGet.mockImplementation(allEmptyExcept({
      '/search': { tasks: [{ id: '→042', priority: 'P1', title: 'activity feed' }], query: 'activity feed' },
    }))

    const onClose = vi.fn()
    renderSearch(true, onClose)
    fireEvent.change(screen.getByTestId('universal-search-input'), { target: { value: 'activity feed' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => expect(screen.getByTestId('task-item-→042')).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('task-item-→042'))
    expect(mockNavigate).toHaveBeenCalledWith('/tasks?focus=%E2%86%92042')
    expect(onClose).toHaveBeenCalled()
  })

  it('clicking a deep result with id navigates to /tasks?focus=<id>', async () => {
    mockedApiGet.mockImplementation(allEmptyExcept({
      '/search/deep': [{ id: 'task-99', title: 'activity feed task' }],
    }))

    const onClose = vi.fn()
    renderSearch(true, onClose)
    fireEvent.change(screen.getByTestId('universal-search-input'), { target: { value: 'activity' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => expect(screen.getByTestId('section-deep')).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('deep-item-0'))
    expect(mockNavigate).toHaveBeenCalledWith('/tasks?focus=task-99')
    expect(onClose).toHaveBeenCalled()
  })

  it('clicking a deep result with no id navigates to /tasks', async () => {
    mockedApiGet.mockImplementation(allEmptyExcept({
      '/search/deep': [{ title: 'some audit entry' }],
    }))

    const onClose = vi.fn()
    renderSearch(true, onClose)
    fireEvent.change(screen.getByTestId('universal-search-input'), { target: { value: 'audit' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => expect(screen.getByTestId('section-deep')).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('deep-item-0'))
    expect(mockNavigate).toHaveBeenCalledWith('/tasks')
    expect(onClose).toHaveBeenCalled()
  })

  it('clicking a spec result navigates to /specs?focus=<encodedPath>', async () => {
    mockedApiGet.mockImplementation(allEmptyExcept({
      '/specs': { docs: [{ id: 'spec-1', title: 'Onboarding redesign', path: 'docs/spec/onboarding.md' }] },
    }))

    const onClose = vi.fn()
    renderSearch(true, onClose)
    fireEvent.change(screen.getByTestId('universal-search-input'), { target: { value: 'onboarding redesign' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => expect(screen.getByTestId('section-specs')).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('spec-item-0'))
    expect(mockNavigate).toHaveBeenCalledWith('/specs?focus=docs%2Fspec%2Fonboarding.md')
    expect(onClose).toHaveBeenCalled()
  })

  it('keyboard Enter on a hovered task navigates to /tasks?focus=<id>', async () => {
    mockedApiGet.mockImplementation(allEmptyExcept({
      '/search': { tasks: [{ id: 'task-77', priority: 'P2', title: 'keyboard task' }], query: 'keyboard' },
    }))

    const onClose = vi.fn()
    renderSearch(true, onClose)
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'keyboard' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => expect(screen.getByTestId('task-item-task-77')).toBeInTheDocument())

    fireEvent.mouseEnter(screen.getByTestId('task-item-task-77'))
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/tasks?focus=task-77')
    expect(onClose).toHaveBeenCalled()
  })
})

describe('UniversalSearch search', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('fires all 6 endpoints when typing', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/search/deep')) return Promise.resolve([])
      if ((url as string).includes('/search/recall')) return Promise.resolve([])
      if ((url as string).includes('/agents')) return Promise.resolve({ agents: [] })
      if ((url as string).includes('/specs')) return Promise.resolve({ docs: [] })
      if ((url as string).includes('/docs/recent')) return Promise.resolve({ files: [] })
      return Promise.resolve({ tasks: [], query: '' })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'hello' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/search?q=hello')
      expect(mockedApiGet).toHaveBeenCalledWith('/search/deep?q=hello')
      expect(mockedApiGet).toHaveBeenCalledWith('/search/recall?q=hello')
      expect(mockedApiGet).toHaveBeenCalledWith('/agents?user_spawned_only=true&summary=1')
      expect(mockedApiGet).toHaveBeenCalledWith('/specs')
      expect(mockedApiGet).toHaveBeenCalledWith('/docs/recent?limit=30')
    })
    expect(mockedApiGet).toHaveBeenCalledTimes(6)
  })

  it('shows task results with priority badge', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/search/deep')) return Promise.resolve([])
      if ((url as string).includes('/search/recall')) return Promise.resolve([])
      return Promise.resolve({
        tasks: [{ id: '→042', priority: 'P1', title: 'Fix the search box' }],
        query: 'search',
      })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'search' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(screen.getByTestId('section-tasks')).toBeInTheDocument()
      expect(screen.getByTestId('task-item-→042').textContent).toContain('Fix the search box')
      expect(screen.getByText('P1')).toBeInTheDocument()
    })
  })

  it('shows the task number and marks closed tasks', async () => {
    mockedApiGet.mockImplementation((url: string) =>
      Promise.resolve(
        url.startsWith('/search?')
          ? { tasks: [{ id: '→3236', priority: 'P0', title: 'Review the coin payouts', status: 'closed' }], query: '3236' }
          : []
      )
    )
    renderSearch()
    fireEvent.change(screen.getByTestId('universal-search-input'), { target: { value: '3236' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      const row = screen.getByTestId('task-item-→3236').textContent
      expect(row).toContain('#3236')
      expect(row).toContain('Closed')
    })
  })

  it('does not call API when query is empty', async () => {
    renderSearch()
    // No typing → no API call
    vi.advanceTimersByTime(200)
    expect(mockedApiGet).not.toHaveBeenCalled()
  })

  it('hides task section when 0 results and query is non-empty', async () => {
    mockedApiGet.mockResolvedValue({ tasks: [], query: 'xyz' })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'xyz' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalled()
    })
    expect(screen.queryByTestId('section-tasks')).not.toBeInTheDocument()
  })

  it('shows deep results when /search/deep returns items', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/search/deep')) {
        return Promise.resolve([{ title: 'Task about auth' }])
      }
      if ((url as string).includes('/search/recall')) return Promise.resolve([])
      return Promise.resolve({ tasks: [], query: '' })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'auth' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(screen.getByTestId('section-deep')).toBeInTheDocument()
      expect(screen.getByTestId('deep-item-0').textContent).toContain('Task about auth')
    })
  })

  it('shows transcript results when /search/recall returns items', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/search/recall')) {
        return Promise.resolve([{ title: 'Transcript: deploy convo' }])
      }
      if ((url as string).includes('/search/deep')) return Promise.resolve([])
      return Promise.resolve({ tasks: [], query: '' })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'deploy' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(screen.getByTestId('section-transcripts')).toBeInTheDocument()
      expect(screen.getByTestId('transcript-item-0').textContent).toContain('Transcript: deploy convo')
    })
  })

  it('surfaces matching running agents when searching', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/agents')) {
        return Promise.resolve({ agents: [{ name: 'deploybot', status: 'running' }] })
      }
      if ((url as string).includes('/specs')) return Promise.resolve({ docs: [] })
      if ((url as string).includes('/docs/recent')) return Promise.resolve({ files: [] })
      if ((url as string).includes('/search/deep')) return Promise.resolve([])
      if ((url as string).includes('/search/recall')) return Promise.resolve([])
      return Promise.resolve({ tasks: [], query: '' })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'deploybot' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(screen.getByTestId('section-agents')).toBeInTheDocument()
      expect(screen.getByTestId('agent-item-deploybot')).toBeInTheDocument()
    })
  })

  it('surfaces matching specs when searching', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/specs')) {
        return Promise.resolve({ docs: [{ title: 'Onboarding redesign spec', path: 'docs/spec/onboard.md', status: 'ready' }] })
      }
      if ((url as string).includes('/agents')) return Promise.resolve({ agents: [] })
      if ((url as string).includes('/docs/recent')) return Promise.resolve({ files: [] })
      if ((url as string).includes('/search/deep')) return Promise.resolve([])
      if ((url as string).includes('/search/recall')) return Promise.resolve([])
      return Promise.resolve({ tasks: [], query: '' })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'onboarding redesign' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(screen.getByTestId('section-specs')).toBeInTheDocument()
      expect(screen.getByTestId('spec-item-0').textContent).toContain('Onboarding redesign spec')
    })
  })

  it('surfaces matching files & documents when searching', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/docs/recent')) {
        return Promise.resolve({ files: [{ name: 'roadmap-q3.md', path: 'docs/roadmap-q3.md', snippet: 'Q3 plan' }] })
      }
      if ((url as string).includes('/agents')) return Promise.resolve({ agents: [] })
      if ((url as string).includes('/specs')) return Promise.resolve({ docs: [] })
      if ((url as string).includes('/search/deep')) return Promise.resolve([])
      if ((url as string).includes('/search/recall')) return Promise.resolve([])
      return Promise.resolve({ tasks: [], query: '' })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'roadmap-q3' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(screen.getByTestId('section-files')).toBeInTheDocument()
      expect(screen.getByTestId('doc-item-0').textContent).toContain('roadmap-q3.md')
    })
    fireEvent.click(screen.getByTestId('doc-item-0'))
    expect(mockNavigate).toHaveBeenCalledWith('/projects')
  })

  it('one failed endpoint does not kill the others', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/search/deep')) return Promise.reject(new Error('pitchfork offline'))
      if ((url as string).includes('/search/recall')) return Promise.resolve([])
      return Promise.resolve({
        tasks: [{ id: '→001', priority: 'P0', title: 'Still visible' }],
        query: 'test',
      })
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'test' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(screen.getByTestId('section-tasks')).toBeInTheDocument()
      expect(screen.getByText('Still visible')).toBeInTheDocument()
      expect(screen.queryByTestId('section-deep')).not.toBeInTheDocument()
    })
  })

  it('encodes special characters in query', async () => {
    mockedApiGet.mockResolvedValue({ tasks: [], query: '' })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'auth flow' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/search?q=auth%20flow')
    })
  })
})

describe('UniversalSearch ostk recall-search hits (→3094)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false, enterpriseEnabled: false })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  const mockWithRecall = (recallHits: Array<Record<string, unknown>>) => (url: string) => {
    if (url.includes('/search?q=')) {
      return Promise.resolve({ tasks: [], recall: recallHits, query: 'spawn' })
    }
    if (url.includes('/search/deep')) return Promise.resolve([])
    if (url.includes('/search/recall')) return Promise.resolve({ hits: [] })
    if (url.includes('/agents')) return Promise.resolve({ agents: [] })
    if (url.includes('/specs')) return Promise.resolve({ docs: [] })
    if (url.includes('/docs/recent')) return Promise.resolve({ files: [] })
    return Promise.resolve({ tasks: [], query: '' })
  }

  it('renders decision, transcript, code, and work recall hits with scope badges and snippets', async () => {
    mockedApiGet.mockImplementation(
      mockWithRecall([
        {
          id: 'dec-1',
          scope: 'decision',
          title: 'Sign HUMANFILE with Ed25519',
          snippet: 'ostk trust sign verifies operator identity',
          path: '.ostk/decisions.jsonl',
          line: 14,
          source: 'ostk_recall',
        },
        {
          id: 'tool:abc123',
          scope: 'transcript',
          title: 'Spawn worktree isolation transcript',
          snippet: 'Shared git worktree keeps storage zero-copy',
          path: null,
          line: null,
          source: 'ostk_recall',
        },
        {
          id: 'path:app/src/lib/spawn.ts',
          scope: 'code',
          title: 'spawn.ts',
          snippet: 'export async function buildSpec',
          path: 'app/src/lib/spawn.ts',
          line: 42,
          source: 'ostk_recall',
        },
        {
          id: '→3094',
          scope: 'work',
          title: '→3094 Unified Mission Control',
          snippet: 'Consolidate fleet seats and conflicts onto Home',
          path: null,
          line: null,
          source: 'ostk_recall',
        },
      ]),
    )

    renderSearch(true)
    fireEvent.change(screen.getByTestId('universal-search-input'), {
      target: { value: 'spawn' },
    })
    vi.advanceTimersByTime(200)

    const recallSection = await screen.findByTestId('section-recall')
    expect(recallSection).toBeInTheDocument()
    expect(recallSection.textContent).toContain('Recall')
    expect(recallSection.textContent).toContain('decision')
    expect(recallSection.textContent).toContain('Sign HUMANFILE with Ed25519')
    expect(recallSection.textContent).toContain('ostk trust sign verifies operator identity')
    expect(recallSection.textContent).toContain('transcript')
    expect(recallSection.textContent).toContain('Spawn worktree isolation transcript')
    expect(recallSection.textContent).toContain('code')
    expect(recallSection.textContent).toContain('app/src/lib/spawn.ts:42')
    expect(recallSection.textContent).toContain('work')
  })

  it('navigates recall hits to /activity (with technical=1&q=...), /transcripts, /projects, and /tasks based on scope', async () => {
    const cases = [
      { scope: 'decision', expectedPath: '/activity?technical=1&q=Hit%20for%20decision' },
      { scope: 'transcript', expectedPath: '/transcripts' },
      { scope: 'code', expectedPath: '/projects' },
      { scope: 'work', expectedPath: '/tasks' },
    ]

    for (const c of cases) {
      mockNavigate.mockClear()
      mockedApiGet.mockImplementation(
        mockWithRecall([
          {
            id: `hit-${c.scope}`,
            scope: c.scope,
            title: `Hit for ${c.scope}`,
            snippet: 'matching snippet',
            path: c.scope === 'code' ? 'api/routers/search.py' : null,
            line: null,
            source: 'ostk_recall',
          },
        ]),
      )

      const onClose = vi.fn()
      const { unmount } = renderSearch(true, onClose)
      fireEvent.change(screen.getByTestId('universal-search-input'), {
        target: { value: 'spawn' },
      })
      vi.advanceTimersByTime(200)

      // eslint-disable-next-line no-await-in-loop
      const item = await screen.findByTestId('recall-item-0')
      fireEvent.click(item)

      expect(mockNavigate).toHaveBeenCalledWith(c.expectedPath)
      expect(onClose).toHaveBeenCalledTimes(1)
      unmount()
    }
  })

  it('deep-links decision recall hits via keyboard Enter to /activity?technical=1&q=...', async () => {
    mockNavigate.mockClear()
    mockedApiGet.mockImplementation(
      mockWithRecall([
        {
          id: 'dec-42',
          scope: 'decision',
          title: 'Sign HUMANFILE with Ed25519',
          snippet: 'operator identity check',
          path: null,
          line: null,
          source: 'ostk_recall',
        },
      ]),
    )

    const onClose = vi.fn()
    renderSearch(true, onClose)
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'zzzz-no-nav-match' } })
    vi.advanceTimersByTime(200)

    await screen.findByTestId('recall-item-0')
    fireEvent.keyDown(input, { key: 'Enter' })

    expect(mockNavigate).toHaveBeenCalledWith(
      '/activity?technical=1&q=Sign%20HUMANFILE%20with%20Ed25519',
    )
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
