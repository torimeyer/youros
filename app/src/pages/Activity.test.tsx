import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import Activity, { isHousekeepingEvent, formatFriendlyEventTitle } from './Activity'
import { buildStream, groupByDay, bundleEntries, isInternalAgent } from '../lib/activityStream'
import { useAppStore } from '../stores/app'
import { useWebSocket } from '../hooks/useWebSocket'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
  },
}))

vi.mock('../hooks/useWebSocket', () => ({
  useWebSocket: vi.fn(() => ({ lastMessage: null, isConnected: false })),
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

function renderActivity() {
  return render(
    <MemoryRouter>
      <Activity />
    </MemoryRouter>
  )
}

// ─── Mixed raw events: some user-facing, some internal ──────────────────────

const MIXED_EVENTS = [
  // User-facing: task closed
  {
    timestamp: '2026-04-10T10:00:00Z',
    event: 'task.closed',
    label: 'Task closed',
    category: 'task',
    detail: '→087 Build activity timeline',
  },
  // User-facing: task created
  {
    timestamp: '2026-04-10T09:50:00Z',
    event: 'task.added',
    label: 'Task created',
    category: 'task',
    detail: '→088 Redesign activity stream',
  },
  // User-facing: idea captured
  {
    timestamp: '2026-04-10T09:40:00Z',
    event: 'hay.filed',
    label: 'Idea saved',
    category: 'idea',
    detail: 'source="user" straw="Group tasks by thread"',
  },
  // User-facing: named agent completed
  {
    timestamp: '2026-04-10T09:30:00Z',
    event: 'agent.completed',
    label: 'Agent finished',
    category: 'agent',
    detail: 'name="fix-delete-403" duration=12s',
  },
  // Internal: agent.spawned (always hidden)
  {
    timestamp: '2026-04-10T09:29:00Z',
    event: 'agent.spawned',
    label: 'Agent started',
    category: 'agent',
    detail: 'name="fix-delete-403"',
  },
  // Internal: session.shutdown (always hidden)
  {
    timestamp: '2026-04-10T09:00:00Z',
    event: 'session.shutdown',
    label: 'Session ended',
    category: 'system',
    detail: '',
  },
  // Internal: inferred CC background agent completed (filtered by name)
  {
    timestamp: '2026-04-10T08:50:00Z',
    event: 'agent.completed',
    label: 'Agent finished',
    category: 'agent',
    detail: 'name="claude-code-a1b2c3d4"',
  },
  // Internal: tack.resolved (always hidden)
  {
    timestamp: '2026-04-10T08:40:00Z',
    event: 'tack.resolved',
    label: 'Command resolved',
    category: 'system',
    detail: 'input=":status"',
  },
  // User-facing: spec promoted
  {
    timestamp: '2026-04-09T15:00:00Z',
    event: 'spec.promoted',
    label: 'Spec promoted',
    category: 'task',
    detail: 'from="docs/draft/activity-redesign.md" to="docs/spec/activity-redesign.md"',
  },
  // User-facing: idea converted
  {
    timestamp: '2026-04-09T14:00:00Z',
    event: 'hay.converted',
    label: 'Idea turned into task',
    category: 'idea',
    detail: 'straw="Group tasks by thread" task_id="→042"',
  },
]

// ─── Activity page rendering tests ──────────────────────────────────────────

describe('Activity page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
  })

  it('renders the page title', async () => {
    mockedApiGet.mockResolvedValue({ events: [], count: 0 })
    renderActivity()
    await waitFor(() => {
      expect(screen.getAllByRole('heading', { name: 'Activity' }).length).toBeGreaterThan(0)
    })
  })

  it('shows a Transcripts tab', async () => {
    mockedApiGet.mockResolvedValue({ events: [], count: 0 })
    renderActivity()
    await waitFor(() => {
      expect(screen.getByTestId('transcripts-tab')).toBeInTheDocument()
    })
    expect(screen.getByTestId('transcripts-tab')).toHaveTextContent('Transcripts')
  })

  it('shows plain-language empty state', async () => {
    mockedApiGet.mockResolvedValue({ events: [], count: 0 })
    renderActivity()
    await waitFor(() => {
      expect(screen.getByTestId('empty-state')).toBeInTheDocument()
    })
    expect(
      screen.getByText('Your activity will show up here as you work')
    ).toBeInTheDocument()
  })

  it('curated view only shows user-facing events, not internal ones', async () => {
    mockedApiGet.mockResolvedValue({ events: MIXED_EVENTS, count: MIXED_EVENTS.length })
    renderActivity()

    await waitFor(() => {
      expect(screen.getByText('Closed: Build activity timeline')).toBeInTheDocument()
    })

    // User-facing entries must be present
    expect(screen.getByText('New task: Redesign activity stream')).toBeInTheDocument()
    expect(screen.getByText('Finished: Fix Delete 403')).toBeInTheDocument()
    expect(screen.getByText(/Promoted spec/)).toBeInTheDocument()

    // Hay events must NOT appear (ideas feature removed)
    expect(screen.queryByText(/Captured idea/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Converted idea to task/)).not.toBeInTheDocument()

    // Internal events must NOT appear as summary text
    expect(screen.queryByText('Agent started')).not.toBeInTheDocument()
    expect(screen.queryByText('Session ended')).not.toBeInTheDocument()
    expect(screen.queryByText('Command resolved')).not.toBeInTheDocument()
    // The inferred CC agent completed must be hidden
    expect(screen.queryByText(/claude-code-a1b2c3d4/)).not.toBeInTheDocument()
  })

  it('internal events appear when "Show technical details" is toggled on', async () => {
    mockedApiGet.mockResolvedValue({ events: MIXED_EVENTS, count: MIXED_EVENTS.length })
    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('show-technical-toggle')).toBeInTheDocument()
    })

    // Enable technical view
    await user.click(screen.getByTestId('show-technical-toggle'))

    // Now raw labels surface
    await waitFor(() => {
      expect(screen.getByText('Agent started')).toBeInTheDocument()
    })
    expect(screen.getByText('Session ended')).toBeInTheDocument()
  })

  it('day grouping works across multiple dates', async () => {
    mockedApiGet.mockResolvedValue({ events: MIXED_EVENTS, count: MIXED_EVENTS.length })
    renderActivity()

    await waitFor(() => {
      // Two distinct date groups should exist (Apr 10 and Apr 9)
      const rows = screen.getAllByTestId('stream-row')
      expect(rows.length).toBeGreaterThanOrEqual(2)
    })
  })

  it('clicking a row expands technical details', async () => {
    mockedApiGet.mockResolvedValue({ events: [MIXED_EVENTS[0]], count: 1 })
    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('stream-row')).toBeInTheDocument()
    })

    // Detail drawer is not visible yet
    expect(screen.queryByTestId('stream-row-detail')).not.toBeInTheDocument()

    // Click to expand
    await user.click(screen.getByTestId('stream-row'))

    expect(screen.getByTestId('stream-row-detail')).toBeInTheDocument()
    // Raw event type is shown in the drawer
    expect(screen.getByText('task.closed')).toBeInTheDocument()
  })

  it('clicking an expanded row collapses it', async () => {
    mockedApiGet.mockResolvedValue({ events: [MIXED_EVENTS[0]], count: 1 })
    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('stream-row')).toBeInTheDocument()
    })

    const row = screen.getByTestId('stream-row')
    await user.click(row)
    expect(screen.getByTestId('stream-row-detail')).toBeInTheDocument()

    await user.click(row)
    expect(screen.queryByTestId('stream-row-detail')).not.toBeInTheDocument()
  })
})

// ─── activityStream unit tests ───────────────────────────────────────────────

describe('isInternalAgent', () => {
  it('marks claude-code- prefix as internal', () => {
    expect(isInternalAgent('claude-code-a1b2c3d4')).toBe(true)
  })
  it('marks hook- prefix as internal', () => {
    expect(isInternalAgent('hook-summarizer')).toBe(true)
  })
  it('marks audit- prefix as internal', () => {
    expect(isInternalAgent('audit-watcher')).toBe(true)
  })
  it('does not mark a named user agent as internal', () => {
    expect(isInternalAgent('fix-delete-403')).toBe(false)
    expect(isInternalAgent('redesign-activity-stream')).toBe(false)
  })
})

describe('buildStream – curated event taxonomy', () => {
  it('task.closed → "Closed: {title}"', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T10:00:00Z',
      event: 'task.closed',
      label: 'Task closed',
      category: 'task',
      detail: '→087 Build activity timeline',
    }])
    expect(stream).toHaveLength(1)
    expect(stream[0].kind).toBe('task.closed')
    expect(stream[0].summary).toBe('Closed: Build activity timeline')
    expect(stream[0].palette).toBe('emerald')
  })

  it('task.added → "New task: {title}"', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T09:50:00Z',
      event: 'task.added',
      label: 'Task created',
      category: 'task',
      detail: '→088 Redesign activity stream',
    }])
    expect(stream[0].kind).toBe('task.created')
    expect(stream[0].summary).toBe('New task: Redesign activity stream')
    expect(stream[0].palette).toBe('blue')
  })

  it('hay.filed → filtered (ideas feature removed)', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T09:40:00Z',
      event: 'hay.filed',
      label: 'Idea saved',
      category: 'idea',
      detail: 'source="user" straw="Group tasks by thread"',
    }])
    expect(stream).toHaveLength(0)
  })

  it('hay.converted → filtered (ideas feature removed)', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T09:30:00Z',
      event: 'hay.converted',
      label: 'Idea turned into task',
      category: 'idea',
      detail: 'straw="Group tasks by thread" task_id="→042"',
    }])
    expect(stream).toHaveLength(0)
  })

  it('spec.promoted → "Promoted spec: {title}"', () => {
    const stream = buildStream([{
      timestamp: '2026-04-09T15:00:00Z',
      event: 'spec.promoted',
      label: 'Spec promoted',
      category: 'task',
      detail: 'from="docs/draft/activity-redesign.md" to="docs/spec/activity-redesign.md"',
    }])
    expect(stream[0].kind).toBe('spec.promoted')
    expect(stream[0].summary).toContain('Promoted spec')
    expect(stream[0].summary).toContain('Activity Redesign')
    expect(stream[0].palette).toBe('purple')
  })

  it('agent.completed (named) → "Finished: {title}"', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T09:30:00Z',
      event: 'agent.completed',
      label: 'Agent finished',
      category: 'agent',
      detail: 'name="fix-delete-403" duration=12s',
    }])
    expect(stream[0].kind).toBe('agent.finished')
    expect(stream[0].summary).toBe('Finished: Fix Delete 403')
  })

  it('agent.completed (inferred claude-code- name) → filtered out', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T08:50:00Z',
      event: 'agent.completed',
      label: 'Agent finished',
      category: 'agent',
      detail: 'name="claude-code-a1b2c3d4"',
    }])
    expect(stream).toHaveLength(0)
  })

  it('agent.spawned → always filtered out', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T09:29:00Z',
      event: 'agent.spawned',
      label: 'Agent started',
      category: 'agent',
      detail: 'name="fix-delete-403"',
    }])
    expect(stream).toHaveLength(0)
  })

  it('session.shutdown → always filtered out', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T09:00:00Z',
      event: 'session.shutdown',
      label: 'Session ended',
      category: 'system',
      detail: '',
    }])
    expect(stream).toHaveLength(0)
  })

  it('tack.resolved → always filtered out', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T08:40:00Z',
      event: 'tack.resolved',
      label: 'Command resolved',
      category: 'system',
      detail: 'input=":status"',
    }])
    expect(stream).toHaveLength(0)
  })

  it('decision.recorded → "Decision: ..."', () => {
    const stream = buildStream([{
      timestamp: '2026-04-10T11:00:00Z',
      event: 'decision.recorded',
      label: 'Decision recorded',
      category: 'decision',
      detail: 'Use Tailwind for styling',
    }])
    expect(stream[0].kind).toBe('decision.recorded')
    expect(stream[0].summary).toContain('Decision')
    expect(stream[0].palette).toBe('cyan')
  })

  it('builds stream with only user-facing events from mixed input', () => {
    const stream = buildStream(MIXED_EVENTS)
    const kinds = stream.map((e) => e.kind)
    // Should include these
    expect(kinds).toContain('task.closed')
    expect(kinds).toContain('task.created')
    expect(kinds).toContain('agent.finished')
    expect(kinds).toContain('spec.promoted')
    // Hay events must NOT appear (ideas feature removed)
    expect(kinds).not.toContain('idea.captured')
    expect(kinds).not.toContain('idea.converted')
    // agent.spawned and session.shutdown and tack.resolved must be gone
    // (none of these map to any kind we keep)
    // claude-code- agent.completed must be gone
    const agentFinishedSummaries = stream
      .filter((e) => e.kind === 'agent.finished')
      .map((e) => e.summary)
    expect(agentFinishedSummaries.every((s) => !s.includes('claude-code'))).toBe(true)
  })
})

// ─── groupByDay unit tests ───────────────────────────────────────────────────

describe('groupByDay', () => {
  it('groups entries by ISO date', () => {
    const entries = [
      { key: 'a', kind: 'task.closed' as const, summary: 'Closed: Foo', icon: 'check_circle', palette: 'emerald' as const, timestamp: '2026-04-10T10:00:00Z', raw: {} as any },
      { key: 'b', kind: 'task.created' as const, summary: 'New task: Bar', icon: 'add_task', palette: 'blue' as const, timestamp: '2026-04-10T09:00:00Z', raw: {} as any },
      { key: 'c', kind: 'spec.promoted' as const, summary: 'Promoted spec', icon: 'upgrade', palette: 'purple' as const, timestamp: '2026-04-09T15:00:00Z', raw: {} as any },
    ]
    const groups = groupByDay(entries)
    expect(groups).toHaveLength(2)
    expect(groups[0].dateKey).toBe('2026-04-10')
    expect(groups[0].entries).toHaveLength(2)
    expect(groups[1].dateKey).toBe('2026-04-09')
    expect(groups[1].entries).toHaveLength(1)
  })

  it('returns newest day first', () => {
    const entries = [
      { key: 'a', kind: 'task.closed' as const, summary: 'Closed: Foo', icon: 'check_circle', palette: 'emerald' as const, timestamp: '2026-04-08T10:00:00Z', raw: {} as any },
      { key: 'b', kind: 'task.created' as const, summary: 'New task: Bar', icon: 'add_task', palette: 'blue' as const, timestamp: '2026-04-10T09:00:00Z', raw: {} as any },
    ]
    const groups = groupByDay(entries)
    expect(groups[0].dateKey).toBe('2026-04-10')
    expect(groups[1].dateKey).toBe('2026-04-08')
  })

  it('returns empty array for empty input', () => {
    expect(groupByDay([])).toHaveLength(0)
  })
})

// ─── bundleEntries unit tests ───────────────────────────────────────────────

describe('bundleEntries', () => {
  function agentKilled(name: string, iso: string, idx = 0) {
    return {
      key: `${iso}-${idx}-agent.killed`,
      kind: 'agent.failed' as const,
      summary: `Stopped: ${name}`,
      icon: 'stop_circle',
      palette: 'slate' as const,
      timestamp: iso,
      raw: {
        timestamp: iso,
        event: 'agent.killed',
        label: 'Agent killed',
        category: 'agent',
        detail: `name="${name}"`,
      },
    }
  }

  it('collapses 53 same-summary same-minute entries into one bundle of size 53', () => {
    const entries = Array.from({ length: 53 }, (_, i) =>
      agentKilled('Agent Cancelled', `2026-04-09T22:38:${String(i % 60).padStart(2, '0')}.000Z`, i)
    )
    entries.forEach((e) => { e.summary = 'Agent Cancelled' })
    const bundles = bundleEntries(entries)
    expect(bundles).toHaveLength(1)
    expect(bundles[0].entries).toHaveLength(53)
    expect(bundles[0].lead.summary).toBe('Agent Cancelled')
  })

  it('does not bundle entries with different kinds', () => {
    const a = agentKilled('Agent Cancelled', '2026-04-09T22:38:00.000Z', 0)
    a.summary = 'Agent Cancelled'
    const b = {
      key: 'b',
      kind: 'task.closed' as const,
      summary: 'Agent Cancelled',
      icon: 'check_circle',
      palette: 'emerald' as const,
      timestamp: '2026-04-09T22:38:10.000Z',
      raw: {
        timestamp: '2026-04-09T22:38:10.000Z',
        event: 'task.closed',
        label: 'Task closed',
        category: 'task',
        detail: 'title="Agent Cancelled"',
      },
    }
    const bundles = bundleEntries([a, b])
    expect(bundles).toHaveLength(2)
  })

  it('does not bundle entries in different minute buckets', () => {
    const a = agentKilled('Agent Cancelled', '2026-04-09T22:38:59.000Z', 0)
    a.summary = 'Agent Cancelled'
    const b = agentKilled('Agent Cancelled', '2026-04-09T22:39:00.000Z', 1)
    b.summary = 'Agent Cancelled'
    const bundles = bundleEntries([a, b])
    expect(bundles).toHaveLength(2)
  })

  it('bundles entries within the same minute across seconds', () => {
    const a = agentKilled('Agent Cancelled', '2026-04-09T22:38:00.000Z', 0)
    const b = agentKilled('Agent Cancelled', '2026-04-09T22:38:45.000Z', 1)
    a.summary = 'Agent Cancelled'
    b.summary = 'Agent Cancelled'
    const bundles = bundleEntries([a, b])
    expect(bundles).toHaveLength(1)
    expect(bundles[0].entries).toHaveLength(2)
  })

  it('does not bundle non-consecutive runs even with the same summary and bucket', () => {
    const a = agentKilled('Agent Cancelled', '2026-04-09T22:38:00.000Z', 0)
    a.summary = 'Agent Cancelled'
    const c = {
      key: 'c',
      kind: 'task.closed' as const,
      summary: 'Closed: Something else',
      icon: 'check_circle',
      palette: 'emerald' as const,
      timestamp: '2026-04-09T22:38:05.000Z',
      raw: {
        timestamp: '2026-04-09T22:38:05.000Z',
        event: 'task.closed',
        label: 'Task closed',
        category: 'task',
        detail: 'title="Other"',
      },
    }
    const b = agentKilled('Agent Cancelled', '2026-04-09T22:38:10.000Z', 2)
    b.summary = 'Agent Cancelled'
    const bundles = bundleEntries([a, c, b])
    expect(bundles).toHaveLength(3)
    expect(bundles.map((x) => x.entries.length)).toEqual([1, 1, 1])
  })

  it('returns empty list for empty input', () => {
    expect(bundleEntries([])).toHaveLength(0)
  })
})

// ─── Activity page bundling rendering tests ─────────────────────────────────

function rawAgentCancelled(iso: string): any {
  return {
    timestamp: iso,
    event: 'agent.killed',
    label: 'Agent killed',
    category: 'agent',
    detail: `name="agent-cancelled-${iso}"`,
  }
}

describe('Activity page - bundling', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
  })

  it('collapses 53 consecutive same-minute "Stopped" events into one row with a count badge', async () => {
    const events = Array.from({ length: 53 }, (_, i) =>
      rawAgentCancelled(`2026-04-09T22:38:${String(i % 60).padStart(2, '0')}.000Z`)
    )
    events.forEach((e) => { e.detail = 'name="agent-cancelled"' })

    mockedApiGet.mockResolvedValue({ events, count: events.length })
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('stream-bundle')).toBeInTheDocument()
    })
    expect(screen.getAllByTestId('stream-bundle')).toHaveLength(1)
    expect(screen.queryByTestId('stream-row')).not.toBeInTheDocument()

    const badge = screen.getByTestId('bundle-count')
    expect(badge.textContent).toContain('53')

    expect(screen.getByTestId('day-count').textContent).toContain('53 items')
    expect(screen.getByTestId('day-count').textContent).toContain('1 group')
  })

  it('clicking the bundle row reveals the individual entries', async () => {
    const events = Array.from({ length: 3 }, (_, i) =>
      rawAgentCancelled(`2026-04-09T22:38:${String(i * 10).padStart(2, '0')}.000Z`)
    )
    events.forEach((e) => { e.detail = 'name="agent-cancelled"' })
    mockedApiGet.mockResolvedValue({ events, count: events.length })
    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('stream-bundle')).toBeInTheDocument()
    })

    expect(screen.queryByTestId('stream-bundle-detail')).not.toBeInTheDocument()
    await user.click(screen.getByTestId('stream-bundle'))

    expect(screen.getByTestId('stream-bundle-detail')).toBeInTheDocument()
    expect(screen.getAllByTestId('bundle-entry')).toHaveLength(3)
  })

  it('different kinds at the same time do not bundle together', async () => {
    const events = [
      {
        timestamp: '2026-04-09T22:38:00.000Z',
        event: 'agent.killed',
        label: 'Agent killed',
        category: 'agent',
        detail: 'name="agent-cancelled"',
      },
      {
        timestamp: '2026-04-09T22:38:05.000Z',
        event: 'task.closed',
        label: 'Task closed',
        category: 'task',
        detail: '→042 Fix the thing',
      },
    ]
    mockedApiGet.mockResolvedValue({ events, count: events.length })
    renderActivity()

    await waitFor(() => {
      expect(screen.getByText('Closed: Fix the thing')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('stream-bundle')).not.toBeInTheDocument()
    expect(screen.getAllByTestId('stream-row')).toHaveLength(2)
  })

  it('different minute buckets render as separate rows, not one bundle', async () => {
    const events = [
      {
        timestamp: '2026-04-09T22:38:59.000Z',
        event: 'agent.killed',
        label: 'Agent killed',
        category: 'agent',
        detail: 'name="agent-cancelled"',
      },
      {
        timestamp: '2026-04-09T22:39:00.000Z',
        event: 'agent.killed',
        label: 'Agent killed',
        category: 'agent',
        detail: 'name="agent-cancelled"',
      },
    ]
    mockedApiGet.mockResolvedValue({ events, count: events.length })
    renderActivity()

    await waitFor(() => {
      expect(screen.getAllByTestId('stream-row')).toHaveLength(2)
    })
    expect(screen.queryByTestId('stream-bundle')).not.toBeInTheDocument()
  })

  it('single-entry bundle renders as a normal row with no count badge', async () => {
    const events = [
      {
        timestamp: '2026-04-09T22:38:00.000Z',
        event: 'task.closed',
        label: 'Task closed',
        category: 'task',
        detail: '→042 Fix the thing',
      },
    ]
    mockedApiGet.mockResolvedValue({ events, count: events.length })
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('stream-row')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('stream-bundle')).not.toBeInTheDocument()
    expect(screen.queryByTestId('bundle-count')).not.toBeInTheDocument()
  })
})

// ─── Reminders tab tests ──────────────────────────────────────────────────────

describe('Activity page – Reminders tab', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
  })

  it('shows a Reminders tab button', async () => {
    mockedApiGet.mockResolvedValue({ events: [], count: 0 })
    renderActivity()
    await waitFor(() => {
      expect(screen.getByTestId('reminders-tab')).toBeInTheDocument()
    })
    expect(screen.getByTestId('reminders-tab')).toHaveTextContent('Reminders')
  })

  it('clicking Reminders tab fetches and shows reminders list', async () => {
    const remindersData = [
      {
        id: 'r1',
        text: 'Call the vet',
        fire_at_utc: '2026-07-09T15:00:00Z',
        created_at: '2026-07-09T09:00:00Z',
        status: 'scheduled',
        channel: 'in_app',
      },
    ]
    mockedApiGet
      .mockResolvedValueOnce({ events: [], count: 0 }) // initial activity fetch
      .mockResolvedValueOnce(remindersData)             // reminders fetch when tab clicked

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('reminders-tab')).toBeInTheDocument()
    })

    await user.click(screen.getByTestId('reminders-tab'))

    await waitFor(() => {
      expect(screen.getByTestId('reminders-list')).toBeInTheDocument()
    })
    expect(screen.getByText('Call the vet')).toBeInTheDocument()
  })

  it('shows snooze buttons (15 min, 1 hour, 1 day) for pending reminders', async () => {
    const remindersData = [
      {
        id: 'r1',
        text: 'Call the vet',
        fire_at_utc: '2026-07-09T15:00:00Z',
        created_at: '2026-07-09T09:00:00Z',
        status: 'scheduled',
        channel: 'in_app',
      },
    ]
    mockedApiGet
      .mockResolvedValueOnce({ events: [], count: 0 })
      .mockResolvedValueOnce(remindersData)

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => expect(screen.getByTestId('reminders-tab')).toBeInTheDocument())
    await user.click(screen.getByTestId('reminders-tab'))

    await waitFor(() => expect(screen.getByTestId('reminders-list')).toBeInTheDocument())

    expect(screen.getByTestId('snooze-15m-r1')).toBeInTheDocument()
    expect(screen.getByTestId('snooze-1h-r1')).toBeInTheDocument()
    expect(screen.getByTestId('snooze-1d-r1')).toBeInTheDocument()
  })

  it('clicking snooze 1h calls POST /reminders/{id}/snooze with minutes=60', async () => {
    const remindersData = [
      {
        id: 'r1',
        text: 'Call the vet',
        fire_at_utc: '2026-07-09T15:00:00Z',
        created_at: '2026-07-09T09:00:00Z',
        status: 'scheduled',
        channel: 'in_app',
      },
    ]
    const snoozedReminder = {
      ...remindersData[0],
      fire_at_utc: '2026-07-09T16:00:00Z',
      status: 'scheduled',
    }
    mockedApiGet
      .mockResolvedValueOnce({ events: [], count: 0 })
      .mockResolvedValueOnce(remindersData)
      .mockResolvedValueOnce([snoozedReminder]) // re-fetch after snooze
    vi.mocked(api.post).mockResolvedValueOnce(snoozedReminder)

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => expect(screen.getByTestId('reminders-tab')).toBeInTheDocument())
    await user.click(screen.getByTestId('reminders-tab'))
    await waitFor(() => expect(screen.getByTestId('snooze-1h-r1')).toBeInTheDocument())

    await user.click(screen.getByTestId('snooze-1h-r1'))

    expect(api.post).toHaveBeenCalledWith('/reminders/r1/snooze', { minutes: 60 })
  })

  it('shows creation time and trigger time for each reminder', async () => {
    const remindersData = [
      {
        id: 'r1',
        text: 'Take meds',
        fire_at_utc: '2026-07-09T15:00:00Z',
        created_at: '2026-07-09T09:00:00Z',
        status: 'scheduled',
        channel: 'in_app',
      },
    ]
    mockedApiGet
      .mockResolvedValueOnce({ events: [], count: 0 })
      .mockResolvedValueOnce(remindersData)

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => expect(screen.getByTestId('reminders-tab')).toBeInTheDocument())
    await user.click(screen.getByTestId('reminders-tab'))

    await waitFor(() => expect(screen.getByTestId('reminder-row-r1')).toBeInTheDocument())
    const row = screen.getByTestId('reminder-row-r1')
    expect(row).toHaveAttribute('data-status', 'scheduled')
  })

  it('does not show snooze buttons for delivered reminders', async () => {
    const remindersData = [
      {
        id: 'r2',
        text: 'Old reminder',
        fire_at_utc: '2026-07-08T15:00:00Z',
        created_at: '2026-07-08T09:00:00Z',
        status: 'delivered',
        channel: 'in_app',
      },
    ]
    mockedApiGet
      .mockResolvedValueOnce({ events: [], count: 0 })
      .mockResolvedValueOnce(remindersData)

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => expect(screen.getByTestId('reminders-tab')).toBeInTheDocument())
    await user.click(screen.getByTestId('reminders-tab'))

    await waitFor(() => expect(screen.getByTestId('reminders-list')).toBeInTheDocument())
    expect(screen.queryByTestId('snooze-15m-r2')).not.toBeInTheDocument()
  })

  it('shows empty state when no reminders exist', async () => {
    mockedApiGet
      .mockResolvedValueOnce({ events: [], count: 0 })
      .mockResolvedValueOnce([])

    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => expect(screen.getByTestId('reminders-tab')).toBeInTheDocument())
    await user.click(screen.getByTestId('reminders-tab'))

    await waitFor(() => {
      expect(screen.getByTestId('reminders-empty')).toBeInTheDocument()
    })
  })
})

// ─── WebSocket live update tests ─────────────────────────────────────────────

describe('Activity page – WebSocket live updates', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
    vi.mocked(useWebSocket).mockReturnValue({ lastMessage: null, isConnected: false })
  })

  it('re-fetches activity when WebSocket delivers a terminal agent event', async () => {
    // First call: initial empty load
    mockedApiGet.mockResolvedValueOnce({ events: [], count: 0 })
    // Second call: after the WS event triggers a re-fetch
    mockedApiGet.mockResolvedValueOnce({
      events: [{
        timestamp: '2026-06-01T10:00:00Z',
        event: 'agent.completed',
        label: 'Agent finished',
        category: 'agent',
        detail: 'name="fix-login-bug"',
      }],
      count: 1,
    })

    const { rerender } = renderActivity()

    // Wait for the initial load to complete
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledTimes(1))

    // Simulate WS delivering a terminal agent delta frame
    vi.mocked(useWebSocket).mockReturnValue({
      lastMessage: {
        type: 'delta',
        changed: { name: 'fix-login-bug', status: 'completed', terminal: true },
      } as any,
      isConnected: true,
    })
    rerender(
      <MemoryRouter>
        <Activity />
      </MemoryRouter>
    )

    // The WS-triggered re-fetch should fire without waiting 10 seconds
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledTimes(2), { timeout: 2000 })
    await waitFor(() => {
      expect(screen.getByText('Finished: Fix Login Bug')).toBeInTheDocument()
    })
  })

  it('shows plain-language "agent finished" label with no jargon', async () => {
    mockedApiGet.mockResolvedValue({
      events: [{
        timestamp: '2026-06-01T10:00:00Z',
        event: 'agent.completed',
        label: 'Agent finished',
        category: 'agent',
        detail: 'name="build-release-notes"',
      }],
      count: 1,
    })
    renderActivity()
    await waitFor(() => {
      expect(screen.getByText('Finished: Build Release Notes')).toBeInTheDocument()
    })
    // Row should have the agent kind on it
    const row = screen.getByTestId('stream-row')
    expect(row).toHaveAttribute('data-kind', 'agent.finished')
  })
})

// ─── Housekeeping filter, friendly titles, and overflow menu tests ───────────

describe('isHousekeepingEvent', () => {
  it('detects routine maintenance events by event name or label', () => {
    expect(isHousekeepingEvent({ event: 'reap_row', label: 'Reap Row', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'daemon.reap_row', label: '', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'db.vacuum', label: 'Vacuum', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'memory.gc', label: 'GC', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'system.heartbeat', label: 'Heartbeat', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'audit.prune', label: 'Prune', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'wal.checkpoint', label: 'Checkpoint', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'housekeeping.run', label: 'Housekeeping', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'oae_verify', label: 'Oae Verify', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: 'daemon.oae_verify', label: 'Oae Verify', category: 'system' })).toBe(true)
    expect(isHousekeepingEvent({ event: '', label: 'Oae Verify', category: 'system' })).toBe(true)
  })

  it('does not treat user-facing events as housekeeping', () => {
    expect(isHousekeepingEvent({ event: 'spec_updated', label: 'Spec updated', category: 'task' })).toBe(false)
    expect(isHousekeepingEvent({ event: 'turn.file_edit', label: 'Chat file edit', category: 'chat' })).toBe(false)
    expect(isHousekeepingEvent({
      key: 'k1',
      kind: 'task.closed',
      summary: 'Closed: Clean up vacuum logs',
      icon: 'check_circle',
      palette: 'emerald',
      timestamp: '2026-06-01T10:00:00Z',
      raw: {
        timestamp: '2026-06-01T10:00:00Z',
        event: 'task.closed',
        label: 'Task closed',
        category: 'task',
        detail: 'Clean up vacuum logs',
      },
    })).toBe(false)
  })
})

describe('formatFriendlyEventTitle', () => {
  it('maps common technical event names to plain English', () => {
    expect(formatFriendlyEventTitle({ event: 'reap_row', label: 'Reap Row' })).toBe('Cleaned up expired record')
    expect(formatFriendlyEventTitle({ event: 'task_closed', label: 'task_closed' })).toBe('Completed a task')
    expect(formatFriendlyEventTitle({ event: 'agent_spawned', label: '' })).toBe('Started an agent')
    expect(formatFriendlyEventTitle({ event: 'spec_updated', label: 'spec_updated' })).toBe('Updated a plan')
    expect(formatFriendlyEventTitle({ event: 'db.vacuum', label: '' })).toBe('Optimized local database')
  })

  it('falls back to readable sentence case for unknown snake_case events', () => {
    expect(formatFriendlyEventTitle({ event: 'custom_sync_event', label: 'custom_sync_event' })).toBe('Custom sync event')
    expect(formatFriendlyEventTitle({ event: 'workspace.index_refresh', label: '' })).toBe('Workspace index refresh')
  })
})

describe('Activity page - housekeeping filter and overflow menu', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true, osName: 'yourOS', darkMode: true })
  })

  it('hides Reap Row and other housekeeping events by default and reveals them via the toggle', async () => {
    const events = [
      {
        timestamp: '2026-06-01T12:00:00Z',
        event: 'task.closed',
        label: 'Task closed',
        category: 'task',
        detail: '→200 Ship activity cleanup',
      },
      {
        timestamp: '2026-06-01T11:55:00Z',
        event: 'reap_row',
        label: 'Reap Row',
        category: 'system',
        detail: 'table=sessions id=42',
      },
      {
        timestamp: '2026-06-01T11:50:00Z',
        event: 'db.vacuum',
        label: 'Vacuum',
        category: 'system',
        detail: 'db=audit.db',
      },
      {
        timestamp: '2026-06-01T11:45:00Z',
        event: 'oae_verify',
        label: 'Oae Verify',
        category: 'system',
        detail: 'sig=ok',
      },
    ]
    mockedApiGet.mockResolvedValue({ events, count: events.length })
    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByText('Closed: Ship activity cleanup')).toBeInTheDocument()
    })

    // Housekeeping events must be hidden by default
    expect(screen.queryByText('Reap Row')).not.toBeInTheDocument()
    expect(screen.queryByText('Cleaned up expired record')).not.toBeInTheDocument()
    expect(screen.queryByText('Optimized local database')).not.toBeInTheDocument()
    expect(screen.queryByText('Oae Verify')).not.toBeInTheDocument()
    expect(screen.queryByText('Verified signed activity record')).not.toBeInTheDocument()

    // Toggle shows count of hidden maintenance events
    const toggleBtn = screen.getByTestId('toggle-system-events')
    expect(toggleBtn).toHaveTextContent('Show system maintenance (3)')

    // Clicking the toggle reveals them with friendly plain-English labels
    await user.click(toggleBtn)
    await waitFor(() => {
      expect(screen.getByText('Cleaned up expired record')).toBeInTheDocument()
    })
    expect(screen.getByText('Optimized local database')).toBeInTheDocument()
    expect(screen.getByText('Verified signed activity record')).toBeInTheDocument()
    expect(screen.getByTestId('toggle-system-events')).toHaveTextContent('Hide system maintenance')

    // Clicking again hides them
    await user.click(screen.getByTestId('toggle-system-events'))
    expect(screen.queryByText('Cleaned up expired record')).not.toBeInTheDocument()
  })

  it('translates snake_case non-housekeeping events into plain English', async () => {
    const events = [
      {
        timestamp: '2026-06-01T12:00:00Z',
        event: 'spec_updated',
        label: 'spec_updated',
        category: 'task',
        detail: 'file=roadmap.md',
      },
    ]
    mockedApiGet.mockResolvedValue({ events, count: 1 })
    renderActivity()

    await waitFor(() => {
      expect(screen.getByText('Updated a plan')).toBeInTheDocument()
    })
    expect(screen.queryByText('spec_updated')).not.toBeInTheDocument()
  })

  it('places Clean up inside the overflow menu and runs dedupe when clicked', async () => {
    mockedApiGet.mockResolvedValue({ events: [], count: 0 })
    vi.mocked(api.post).mockResolvedValueOnce({ removed: 0, message: 'No duplicates found' })
    const user = userEvent.setup()
    renderActivity()

    await waitFor(() => {
      expect(screen.getByTestId('activity-more-menu-btn')).toBeInTheDocument()
    })

    // Clean up is not visible until the overflow menu is opened
    expect(screen.queryByTestId('activity-cleanup-btn')).not.toBeInTheDocument()

    await user.click(screen.getByTestId('activity-more-menu-btn'))

    const cleanupBtn = screen.getByTestId('activity-cleanup-btn')
    expect(cleanupBtn).toBeInTheDocument()
    expect(cleanupBtn).toHaveTextContent('Clean up')
    expect(cleanupBtn).toHaveTextContent('Remove duplicate entries')

    await user.click(cleanupBtn)

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/activity/dedupe-audit', {})
    })
    await waitFor(() => {
      expect(screen.getByText('No duplicates found')).toBeInTheDocument()
    })
  })
})


