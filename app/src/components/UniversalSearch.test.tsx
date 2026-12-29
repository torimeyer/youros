import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { UniversalSearch } from './UniversalSearch'
import { useAppStore } from '../stores/app'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import {
  RECENT_OPENS_STORAGE_KEY,
  clearRecentOpens,
  loadRecentOpens,
  recordRecentOpen,
} from '../lib/recentOpens'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

vi.mock('../lib/api', () => ({
  api: { get: vi.fn() },
}))

const { mockIsNativeIos } = vi.hoisted(() => ({ mockIsNativeIos: vi.fn(() => false) }))

vi.mock('../lib/serverOrigin', async () => {
  const actual = await vi.importActual<typeof import('../lib/serverOrigin')>('../lib/serverOrigin')
  return {
    ...actual,
    isNativeIos: () => mockIsNativeIos(),
  }
})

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
    clearRecentOpens()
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
    expect(screen.getByTestId('nav-item-home')).toHaveTextContent('Dashboard')
    expect(screen.getByTestId('nav-item-tasks')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-specs')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-agents')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-projects')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-chat')).toBeInTheDocument()
    expect(screen.queryByTestId('nav-item-transcripts')).not.toBeInTheDocument()
    expect(screen.queryByTestId('nav-item-sessions')).not.toBeInTheDocument()
    expect(screen.getByTestId('nav-item-break')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-releases')).toHaveTextContent("What's New")
    expect(screen.getByTestId('nav-item-settings')).toBeInTheDocument()
    for (const dead of ['gmail', 'calendar', 'drive', 'imessage', 'files', 'github', 'workflows', 'slack', 'jira', 'confluence']) {
      expect(screen.queryByTestId(`nav-item-${dead}`)).not.toBeInTheDocument()
    }
  })

  it('finds "What\'s New" when searching for "releases" and navigates to /releases', () => {
    const onClose = vi.fn()
    renderSearch(true, onClose)
    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'releases' } })
    const item = screen.getByTestId('nav-item-releases')
    expect(item).toHaveTextContent("What's New")
    fireEvent.click(item)
    expect(mockNavigate).toHaveBeenCalledWith('/releases')
    expect(onClose).toHaveBeenCalled()
  })

  it('includes Enterprise nav items when enterpriseEnabled is true', () => {
    useAppStore.setState({ enterpriseEnabled: true })
    renderSearch()
    expect(screen.getByTestId('nav-item-slack')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-jira')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-confluence')).toBeInTheDocument()
    expect(screen.getByTestId('nav-item-portfolio')).toBeInTheDocument()
  })

  it('hides The Arcade from quick search navigation on native iOS', () => {
    mockIsNativeIos.mockReturnValue(true)
    try {
      renderSearch()
      expect(screen.queryByTestId('nav-item-break')).not.toBeInTheDocument()
      expect(screen.queryByText('The Arcade')).not.toBeInTheDocument()
    } finally {
      mockIsNativeIos.mockReturnValue(false)
    }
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
    // selectedIndex starts at 0 (Dashboard). ArrowDown → index 1 (Tasks).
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
    clearRecentOpens()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  const allEmptyExcept = (overrides: Record<string, unknown>) => (url: string) => {
    if ((url as string).includes('/search?q=')) return Promise.resolve(overrides['/search'] ?? { tasks: [], query: '' })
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
    clearRecentOpens()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('asks each source once when typing', async () => {
    mockedApiGet.mockImplementation((url: string) => {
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
      expect(mockedApiGet).toHaveBeenCalledWith('/search/recall?q=hello')
      expect(mockedApiGet).toHaveBeenCalledWith('/agents?user_spawned_only=true&summary=1')
      expect(mockedApiGet).toHaveBeenCalledWith('/specs')
      expect(mockedApiGet).toHaveBeenCalledWith('/docs/recent?limit=30')
    })
    expect(mockedApiGet).toHaveBeenCalledTimes(5)
  })

  it('shows task results with priority badge', async () => {
    mockedApiGet.mockImplementation((url: string) => {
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

  it('surfaces matching running agents when searching', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if ((url as string).includes('/agents')) {
        return Promise.resolve({ agents: [{ name: 'deploybot', status: 'running' }] })
      }
      if ((url as string).includes('/specs')) return Promise.resolve({ docs: [] })
      if ((url as string).includes('/docs/recent')) return Promise.resolve({ files: [] })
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
      if ((url as string).includes('/search/recall')) return Promise.reject(new Error('offline'))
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
      expect(screen.getByTestId('search-status')).toHaveTextContent("Some results couldn't load.")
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

describe('UniversalSearch speed and past conversations', () => {
  const conversation = {
    session_id: 'abc-123',
    title: 'Plan the winter festival',
    snippet: 'Snow should repeat every year',
    date: new Date(Date.now() - 2 * 86400000).toISOString(),
  }
  const never = () => new Promise<never>(() => {})
  const answer = (over: Record<string, () => Promise<unknown>>) => (url: string) => {
    const key = Object.keys(over).find((k) => url.startsWith(k))
    if (key) return over[key]()
    return Promise.resolve({})
  }
  const type = (value: string) => {
    fireEvent.change(screen.getByTestId('universal-search-input'), { target: { value } })
    vi.advanceTimersByTime(200)
  }

  beforeEach(() => {
    vi.clearAllMocks()
    clearRecentOpens()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false, enterpriseEnabled: false })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('shows tasks right away while slower sources are still loading', async () => {
    mockedApiGet.mockImplementation(
      answer({
        '/search?': () => Promise.resolve({ tasks: [{ id: '→7', priority: 'P1', title: 'Snow day' }] }),
        '/search/recall': never,
        '/specs': never,
        '/agents': never,
        '/docs': never,
      })
    )
    renderSearch()
    type('snow')
    expect(await screen.findByTestId('task-item-→7')).toBeInTheDocument()
    expect(screen.getByTestId('recall-loading')).toBeInTheDocument()
  })

  it('names, dates, and quotes a past conversation, and opens that one', async () => {
    mockedApiGet.mockImplementation(answer({ '/search/recall': () => Promise.resolve({ hits: [conversation] }) }))
    const { onClose } = renderSearch()
    type('snow')
    const row = await screen.findByTestId('recall-item-0')
    expect(row).toHaveTextContent('Plan the winter festival')
    expect(row).toHaveTextContent('Snow should repeat every year')
    expect(row).toHaveTextContent('2d ago')

    fireEvent.click(row)
    expect(mockNavigate).toHaveBeenCalledWith('/transcripts?session=abc-123')
    expect(onClose).toHaveBeenCalled()
  })

  it('opens the selected conversation with Enter', async () => {
    mockedApiGet.mockImplementation(answer({ '/search/recall': () => Promise.resolve({ hits: [conversation] }) }))
    renderSearch()
    type('zzzz-no-nav-match')
    await screen.findByTestId('recall-item-0')
    fireEvent.keyDown(screen.getByTestId('universal-search-input'), { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/transcripts?session=abc-123')
  })

  it('ignores a late answer to an earlier query', async () => {
    let finishFirst: (v: unknown) => void = () => {}
    mockedApiGet.mockImplementation(
      answer({
        '/search?q=old': () => new Promise((r) => { finishFirst = r }),
        '/search?q=new': () => Promise.resolve({ tasks: [{ id: '→2', priority: 'P1', title: 'Newer' }] }),
      })
    )
    renderSearch()
    type('old')
    type('new')
    await screen.findByTestId('task-item-→2')
    finishFirst({ tasks: [{ id: '→1', priority: 'P1', title: 'Older' }] })
    await vi.advanceTimersByTimeAsync(50)
    expect(screen.queryByTestId('task-item-→1')).not.toBeInTheDocument()
    expect(screen.getByTestId('task-item-→2')).toBeInTheDocument()
  })

  it('loads the short lists once, however much is typed', async () => {
    mockedApiGet.mockImplementation(answer({}))
    renderSearch()
    type('a')
    type('ab')
    type('abc')
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/search?q=abc'))
    expect(mockedApiGet.mock.calls.filter(([url]) => url === '/specs')).toHaveLength(1)
  })

  it('says it could not load instead of "No results" when search fails', async () => {
    mockedApiGet.mockImplementation(() => Promise.reject(new Error('offline')))
    renderSearch()
    type('zzzz-no-nav-match')
    expect(await screen.findByTestId('search-status')).toHaveTextContent("Search couldn't load")
  })

  it('says "No results" when nothing matches', async () => {
    mockedApiGet.mockImplementation(answer({}))
    renderSearch()
    type('zzzz-no-nav-match')
    expect(await screen.findByTestId('search-status')).toHaveTextContent('No results')
  })
})

describe('UniversalSearch recent opens (5a)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearRecentOpens()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false, enterpriseEnabled: false })
    mockedApiGet.mockResolvedValue({ tasks: [], query: '' })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('deduplicates by kind + id so opening the same item twice puts it first once, and clears on Clear recent', () => {
    const onClose = vi.fn()
    const { rerender } = render(
      <MemoryRouter>
        <UniversalSearch open={true} onClose={onClose} />
      </MemoryRouter>
    )

    // Open Agents, then Settings, then Agents again
    fireEvent.click(screen.getByTestId('nav-item-agents'))
    rerender(
      <MemoryRouter>
        <UniversalSearch open={false} onClose={onClose} />
      </MemoryRouter>
    )
    rerender(
      <MemoryRouter>
        <UniversalSearch open={true} onClose={onClose} />
      </MemoryRouter>
    )
    fireEvent.click(screen.getByTestId('nav-item-settings'))
    rerender(
      <MemoryRouter>
        <UniversalSearch open={false} onClose={onClose} />
      </MemoryRouter>
    )
    rerender(
      <MemoryRouter>
        <UniversalSearch open={true} onClose={onClose} />
      </MemoryRouter>
    )
    fireEvent.click(screen.getByTestId('nav-item-agents'))

    // Reopen on empty query and inspect Recent section order
    rerender(
      <MemoryRouter>
        <UniversalSearch open={false} onClose={onClose} />
      </MemoryRouter>
    )
    rerender(
      <MemoryRouter>
        <UniversalSearch open={true} onClose={onClose} />
      </MemoryRouter>
    )

    const recentSection = screen.getByTestId('section-recent')
    const recentButtons = recentSection.querySelectorAll('[data-us-item]')
    expect(recentButtons).toHaveLength(2)
    expect(recentButtons[0]).toHaveAttribute('data-testid', 'recent-item-page-agents')
    expect(recentButtons[1]).toHaveAttribute('data-testid', 'recent-item-page-settings')

    // Keyboard navigation spans Recent and Navigate seamlessly
    const input = screen.getByTestId('universal-search-input')
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenLastCalledWith('/agents')

    // ArrowDown twice moves from index 0 (Recent: Agents) -> 1 (Recent: Settings) -> 2 (Navigate: Dashboard)
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenLastCalledWith('/')

    // Clear recent removes section and clears storage
    fireEvent.click(screen.getByTestId('clear-recent-btn'))
    expect(screen.queryByTestId('section-recent')).not.toBeInTheDocument()
    expect(loadRecentOpens()).toHaveLength(0)
  })

  it('caps recent opens at 8 items and never stores conversation snippets', async () => {
    for (let i = 1; i <= 10; i++) {
      recordRecentOpen({
        id: `page-${i}`,
        kind: 'page',
        title: `Page ${i}`,
        to: `/page-${i}`,
      })
    }
    const stored = loadRecentOpens()
    expect(stored).toHaveLength(8)
    expect(stored[0].id).toBe('page-10')
    expect(stored[7].id).toBe('page-3')

    // Opening a conversation must not persist its message body snippet
    clearRecentOpens()
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/search/recall')) {
        return Promise.resolve({
          hits: [
            {
              session_id: 'sess-secret',
              title: 'Quarterly planning',
              snippet: 'PRIVATE_BODY_TEXT_DO_NOT_STORE',
              date: new Date().toISOString(),
            },
          ],
        })
      }
      return Promise.resolve({})
    })

    renderSearch()
    fireEvent.change(screen.getByTestId('universal-search-input'), { target: { value: 'quarterly' } })
    vi.advanceTimersByTime(200)

    const row = await screen.findByTestId('recall-item-0')
    fireEvent.click(row)

    const raw = window.localStorage.getItem('youros.recentOpens.v1') ?? ''
    expect(raw).not.toContain('PRIVATE_BODY_TEXT_DO_NOT_STORE')
    expect(loadRecentOpens()[0]).toMatchObject({
      id: 'sess-secret',
      kind: 'conversation',
      title: 'Quarterly planning',
      to: '/transcripts?session=sess-secret',
    })
  })
})

describe('UniversalSearch category filter chips and safe highlighting (5b)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearRecentOpens()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    useAppStore.setState({ chatOpen: false, enterpriseEnabled: false })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('selecting Tasks chip, typing a term, and pressing Enter activates the highlighted task while hiding other groups', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/search?q=')) {
        return Promise.resolve({
          tasks: [
            { id: '→101', priority: 'P1', title: 'Tasks cleanup checklist' },
          ],
        })
      }
      if (url.startsWith('/specs')) {
        return Promise.resolve({
          docs: [{ id: 'spec-1', title: 'Tasks spec', path: 'docs/tasks.md' }],
        })
      }
      if (url.startsWith('/search/recall')) {
        return Promise.resolve({
          hits: [
            {
              session_id: 's1',
              title: 'Tasks sync',
              snippet: 'Discussed tasks backlog',
              date: new Date().toISOString(),
            },
          ],
        })
      }
      return Promise.resolve({})
    })

    const { onClose } = renderSearch()

    // Select Tasks filter chip
    fireEvent.click(screen.getByTestId('filter-chip-tasks'))
    expect(screen.getByTestId('filter-chip-tasks')).toHaveAttribute('aria-pressed', 'true')

    const input = screen.getByTestId('universal-search-input')
    fireEvent.change(input, { target: { value: 'tasks' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => expect(screen.getByTestId('task-item-→101')).toBeInTheDocument())

    // Other sections are hidden while Tasks filter is active
    expect(screen.queryByTestId('section-navigate')).not.toBeInTheDocument()
    expect(screen.queryByTestId('section-specs')).not.toBeInTheDocument()
    expect(screen.queryByTestId('section-recall')).not.toBeInTheDocument()

    // First task is highlighted at index 0 and Enter opens it
    expect(screen.getByTestId('task-item-→101').className).toContain('bg-blue-500/20')
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/tasks?focus=%E2%86%92101')
    expect(onClose).toHaveBeenCalled()
  })

  it('shows empty state with Clear filters button when a filter yields zero matches and resets selection index on chip change', async () => {
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/search?q=')) return Promise.resolve({ tasks: [] })
      if (url.startsWith('/specs')) return Promise.resolve({ docs: [] })
      if (url.startsWith('/agents')) return Promise.resolve({ agents: [] })
      if (url.startsWith('/docs/recent')) return Promise.resolve({ files: [] })
      if (url.startsWith('/search/recall')) return Promise.resolve({ hits: [] })
      return Promise.resolve({})
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')

    // Move selection away from 0, then switch chip -> selection resets to 0
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.click(screen.getByTestId('filter-chip-pages'))
    expect(screen.getByTestId('nav-item-home').className).toContain('bg-blue-500/20')

    // Switch to Tasks with a query that returns 0 tasks
    fireEvent.click(screen.getByTestId('filter-chip-tasks'))
    fireEvent.change(input, { target: { value: 'dashboard' } })
    vi.advanceTimersByTime(200)

    await waitFor(() => expect(screen.getByTestId('clear-filters-btn')).toBeInTheDocument())
    expect(screen.getByTestId('search-status')).toHaveTextContent('No tasks results')

    // Clicking Clear filters restores All and shows the matching Dashboard page
    fireEvent.click(screen.getByTestId('clear-filters-btn'))
    expect(screen.getByTestId('filter-chip-all')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('nav-item-home')).toBeInTheDocument()
  })

  it('safely highlights regex metacharacters like C++ and renders literal HTML strings as plain text', async () => {
    const htmlPayload = '<img src=x onerror=alert(1)>'
    mockedApiGet.mockImplementation((url: string) => {
      if (url.startsWith('/search?q=')) {
        return Promise.resolve({
          tasks: [
            { id: '→201', priority: 'P1', title: 'Migrate C++ parser to C++20' },
          ],
        })
      }
      if (url.startsWith('/search/recall')) {
        return Promise.resolve({
          hits: [
            {
              session_id: 'xss-1',
              title: `Audit ${htmlPayload} escaping`,
              snippet: `Check literal ${htmlPayload} in preview`,
              date: new Date().toISOString(),
            },
          ],
        })
      }
      return Promise.resolve({})
    })

    renderSearch()
    const input = screen.getByTestId('universal-search-input')

    // Regex metacharacters: C++
    fireEvent.change(input, { target: { value: 'C++' } })
    vi.advanceTimersByTime(200)

    const taskRow = await screen.findByTestId('task-item-→201')
    const marks = taskRow.querySelectorAll('mark')
    expect(marks).toHaveLength(2)
    expect(marks[0].textContent).toBe('C++')
    expect(marks[1].textContent).toBe('C++')

    // Literal HTML string: must never inject real DOM elements
    fireEvent.change(input, { target: { value: htmlPayload } })
    vi.advanceTimersByTime(200)

    const recallRow = await screen.findByTestId('recall-item-0')
    expect(recallRow.querySelector('img')).toBeNull()
    const htmlMarks = recallRow.querySelectorAll('mark')
    expect(htmlMarks).toHaveLength(2)
    expect(htmlMarks[0].textContent).toBe(htmlPayload)
    expect(htmlMarks[1].textContent).toBe(htmlPayload)
  })
})

describe('UniversalSearch Demo Mode and project scoping', () => {
  beforeEach(() => {
    exitDemoMode()
    vi.clearAllMocks()
    clearRecentOpens()
    useAppStore.setState({ chatOpen: false, enterpriseEnabled: false, activeRepoPath: null })
    mockedApiGet.mockResolvedValue({ tasks: [], query: '' })
  })

  afterEach(() => {
    exitDemoMode()
  })

  it('scopes recent tasks by active project so task 42 in Project A never appears in Project B', () => {
    recordRecentOpen(
      { id: '42', kind: 'task', title: 'Project A task 42', to: '/tasks?focus=42', subtitle: '#42 · P1' },
      '/repos/project-a'
    )
    recordRecentOpen(
      { id: '42', kind: 'task', title: 'Project B task 42', to: '/tasks?focus=42', subtitle: '#42 · P0' },
      '/repos/project-b'
    )

    useAppStore.setState({ activeRepoPath: '/repos/project-a' })
    renderSearch(true)

    expect(screen.getByTestId('recent-item-task-42')).toHaveTextContent('Project A task 42')
    expect(screen.queryByText('Project B task 42')).not.toBeInTheDocument()

    // Switch active project to Project B -> Recent section reloads to Project B's task 42
    act(() => {
      useAppStore.setState({ activeRepoPath: '/repos/project-b' })
    })

    expect(screen.getByTestId('recent-item-task-42')).toHaveTextContent('Project B task 42')
    expect(screen.queryByText('Project A task 42')).not.toBeInTheDocument()
  })

  it('drops real recent opens when entering Demo Mode and keeps real localStorage untouched on Clear recent', () => {
    useAppStore.setState({ activeRepoPath: '/repos/private-project' })
    recordRecentOpen(
      { id: '99', kind: 'task', title: 'Confidential Q4 launch', to: '/tasks?focus=99' },
      '/repos/private-project'
    )
    const realRawBefore = window.localStorage.getItem(RECENT_OPENS_STORAGE_KEY)
    expect(realRawBefore).toContain('Confidential Q4 launch')

    const onClose = vi.fn()
    const { rerender } = render(
      <MemoryRouter>
        <UniversalSearch open={true} onClose={onClose} />
      </MemoryRouter>
    )

    expect(screen.getByText('Confidential Q4 launch')).toBeInTheDocument()

    // Enter Demo Mode -> real recent item immediately disappears
    act(() => {
      enterDemoMode()
    })
    expect(screen.queryByText('Confidential Q4 launch')).not.toBeInTheDocument()
    expect(screen.queryByTestId('section-recent')).not.toBeInTheDocument()

    // Record a demo recent open and clear it inside Demo Mode
    fireEvent.click(screen.getByTestId('nav-item-agents'))
    rerender(
      <MemoryRouter>
        <UniversalSearch open={false} onClose={onClose} />
      </MemoryRouter>
    )
    rerender(
      <MemoryRouter>
        <UniversalSearch open={true} onClose={onClose} />
      </MemoryRouter>
    )
    expect(screen.getByTestId('recent-item-page-agents')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('clear-recent-btn'))
    expect(screen.queryByTestId('section-recent')).not.toBeInTheDocument()

    // Exit Demo Mode -> real localStorage recent opens remain byte-for-byte intact
    act(() => {
      exitDemoMode()
    })
    expect(window.localStorage.getItem(RECENT_OPENS_STORAGE_KEY)).toBe(realRawBefore)
    expect(loadRecentOpens('/repos/private-project')[0]?.title).toBe('Confidential Q4 launch')
  })
})
