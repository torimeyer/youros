import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Timeline from './Timeline'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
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

function renderTimeline() {
  return render(
    <MemoryRouter>
      <Timeline />
    </MemoryRouter>
  )
}

describe('Timeline page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
  })

  it('groups tasks by goal, not by raw tags', async () => {
    mockedApiGet.mockResolvedValue({
      tasks: [
        { id: '1', title: 'Scaffold project', priority: 'P0', status: 'open', created_at: '2026-04-10T00:00:00Z', tags: ['phase-1', 'foundation'], goal: 'Foundation' },
        { id: '2', title: 'Build chat panel', priority: 'P0', status: 'open', created_at: '2026-04-12T00:00:00Z', tags: ['phase-2', 'chat'], goal: 'Chat' },
        { id: '3', title: 'Connect chat to ostk', priority: 'P0', status: 'open', created_at: '2026-04-13T00:00:00Z', tags: ['phase-2', 'chat'], goal: 'Chat' },
      ],
    })

    renderTimeline()

    await waitFor(() => {
      expect(screen.getByText('Foundation')).toBeInTheDocument()
    })
    expect(screen.getByText('Chat')).toBeInTheDocument()

    // Phase tags should NOT appear as group names
    expect(screen.queryByText('phase-1')).not.toBeInTheDocument()
    expect(screen.queryByText('phase-2')).not.toBeInTheDocument()
  })

  it('shows "Untagged" for tasks with no goal', async () => {
    mockedApiGet.mockResolvedValue({
      tasks: [
        { id: '1', title: 'Orphan task', priority: 'P1', status: 'open', created_at: '2026-04-10T00:00:00Z', tags: [], goal: null },
      ],
    })

    renderTimeline()

    await waitFor(() => {
      expect(screen.getByText('Untagged')).toBeInTheDocument()
    })
    // Task row renders as "{id} {title}" in one element
    expect(screen.getByText(/Orphan task/)).toBeInTheDocument()
  })

  it('displays goal groups with their task counts', async () => {
    mockedApiGet.mockResolvedValue({
      tasks: [
        { id: '1', title: 'Task A', priority: 'P0', status: 'open', created_at: '2026-04-10T00:00:00Z', tags: ['chat'], goal: 'Chat' },
        { id: '2', title: 'Task B', priority: 'P1', status: 'open', created_at: '2026-04-11T00:00:00Z', tags: ['chat'], goal: 'Chat' },
        { id: '3', title: 'Task C', priority: 'P1', status: 'open', created_at: '2026-04-12T00:00:00Z', tags: ['agents'], goal: 'Agents' },
      ],
    })

    renderTimeline()

    await waitFor(() => {
      expect(screen.getByText('Chat')).toBeInTheDocument()
    })
    expect(screen.getByText('Agents')).toBeInTheDocument()

    // The gantt bar label shows "N tasks" or "N task"
    expect(screen.getByText('2 tasks')).toBeInTheDocument()
    expect(screen.getByText('1 task')).toBeInTheDocument()
  })

  it('shows empty message when no tasks match', async () => {
    mockedApiGet.mockResolvedValue({ tasks: [] })

    renderTimeline()

    await waitFor(() => {
      expect(screen.getByText(/No tasks to display/)).toBeInTheDocument()
    })
    // EmptyState primitive renders with data-testid
    expect(screen.getByTestId('empty-state')).toBeInTheDocument()
  })

  it('navigates between months with Previous month and Next month buttons', async () => {
    mockedApiGet.mockResolvedValue({ tasks: [] })
    renderTimeline()

    const now = new Date()
    const currentMonthLabel = new Date(now.getFullYear(), now.getMonth(), 1).toLocaleDateString('en-US', {
      month: 'long',
      year: 'numeric',
    })
    const prevMonthLabel = new Date(now.getFullYear(), now.getMonth() - 1, 1).toLocaleDateString('en-US', {
      month: 'long',
      year: 'numeric',
    })
    const nextMonthLabel = new Date(now.getFullYear(), now.getMonth() + 1, 1).toLocaleDateString('en-US', {
      month: 'long',
      year: 'numeric',
    })

    await waitFor(() => {
      expect(screen.getByText(currentMonthLabel)).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Previous month' }))
    expect(screen.getByText(prevMonthLabel)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Next month' }))
    expect(screen.getByText(currentMonthLabel)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Next month' }))
    expect(screen.getByText(nextMonthLabel)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Today' }))
    expect(screen.getByText(currentMonthLabel)).toBeInTheDocument()
  })

  it('PageHeader renders the page title', async () => {
    mockedApiGet.mockResolvedValue({ tasks: [] })

    renderTimeline()

    await waitFor(() => {
      expect(screen.getByTestId('page-header')).toBeInTheDocument()
    })
    expect(screen.getByTestId('page-header')).toHaveTextContent('Timeline')
  })

  it('renders the export button in the toolbar', async () => {
    mockedApiGet.mockResolvedValue({
      tasks: [
        { id: '1', title: 'Task A', priority: 'P0', status: 'open', created_at: '2026-04-10T00:00:00Z', tags: ['chat'], goal: 'Chat' },
      ],
    })

    renderTimeline()

    await waitFor(() => {
      expect(screen.getByTestId('export-button')).toBeInTheDocument()
    })
  })

  it('uses human-friendly goal names from the API', async () => {
    mockedApiGet.mockResolvedValue({
      tasks: [
        { id: '1', title: 'Fix images', priority: 'P1', status: 'open', created_at: '2026-04-05T00:00:00Z', tags: ['lego-app'], goal: 'Lego App' },
        { id: '2', title: 'Build bridge', priority: 'P0', status: 'open', created_at: '2026-04-06T00:00:00Z', tags: ['phase-2', 'ostk'], goal: 'ostk Bridge' },
      ],
    })

    renderTimeline()

    await waitFor(() => {
      expect(screen.getByText('Lego App')).toBeInTheDocument()
    })
    expect(screen.getByText('ostk Bridge')).toBeInTheDocument()

    // Raw tag names should not be used as headings
    expect(screen.queryByText('lego-app')).not.toBeInTheDocument()
  })
})
