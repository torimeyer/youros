import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import MissionControlFleetStrip from './MissionControlFleetStrip'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn().mockResolvedValue({ ok: true }),
  },
}))

const mockedApiGet = vi.mocked(api.get)

function renderStrip() {
  return render(
    <MemoryRouter>
      <MissionControlFleetStrip />
    </MemoryRouter>,
  )
}

describe('MissionControlFleetStrip visual polish (Track L-F)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('separates header actions from the secondary metrics bar and uses calm rounded-lg surfaces for metrics', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/sessions') {
        return Promise.resolve({
          sessions: [
            {
              id: 'claude-code-6a951026-2',
              name: 'claude-code-6a951026-2',
              label: 'claude-code-6a951026-2',
              runtime: 'claude',
              external: true,
              pid: 4120,
              repo: '/Users/alex/projects/torios',
              status: 'active',
              activity: 'Polishing mission control header',
              touched_files: ['app/src/components/MissionControlFleetStrip.tsx'],
            },
          ],
          conflicts: [],
        })
      }
      if (path === '/secrets/key-status') {
        return Promise.resolve({
          ostk_available: true,
          humanfile_valid: false,
          humanfile_warning: 'HUMANFILE changed locally.',
        })
      }
      if (path === '/secrets/roster') {
        return Promise.resolve({
          available: true,
          seats: [
            {
              seat: 'claude-code-6a951026-2',
              pid: 4120,
              health: 'active',
              age: '2m',
              session: 'claude-code-6a951026-2',
              role: 'builder',
              serving: null,
              lineage: 'root->claude',
              wake: 'live',
              ctx_pct: '12%',
              attested: '2m',
              is_attested: true,
              verdict: 'VALID[attested]',
              verdict_category: 'attested',
            },
          ],
          counts: { total: 1, attested: 1, valid: 0, impostor: 0, unverifiable: 0 },
        })
      }
      if (path === '/dashboard/dogfood-telemetry?days=14') {
        return Promise.resolve({
          window_days: 14,
          tracked_spawns: 12,
          handoffs_count: 5,
          verified_merges: 8,
          untracked_terminal_sessions: 2,
          supervised_ratio: 0.857,
          by_runtime: { claude: 9, gemini: 3 },
          by_repo: {},
        })
      }
      return Promise.resolve(null)
    })

    renderStrip()

    const header = await screen.findByTestId('mission-control-header')
    const metricsBar = await screen.findByTestId('mission-control-metrics-bar')

    // Header owns the title, primary active count, trust status, resign button, and right-aligned digest toggle.
    expect(header.className).toContain('border-b')
    expect(within(header).getByText('Dashboard')).toBeInTheDocument()
    expect(within(header).getByText(/1 active seat/i)).toBeInTheDocument()
    expect(within(header).getByTestId('mission-control-trust-pill')).toBeInTheDocument()
    expect(within(header).getByTestId('mission-control-resign-btn')).toBeInTheDocument()
    expect(within(header).getByTestId('toggle-today-digest')).toBeInTheDocument()

    // Roster and 14d Fleet Supervision live on the calm secondary metrics bar, not crammed into the header.
    expect(within(header).queryByTestId('mission-control-roster-pill')).toBeNull()
    expect(within(header).queryByTestId('mission-control-dogfood-pill')).toBeNull()

    const rosterSummary = within(metricsBar).getByTestId('mission-control-roster-pill')
    const dogfoodSummary = within(metricsBar).getByTestId('mission-control-dogfood-pill')

    expect(rosterSummary.className).toContain('rounded-lg')
    expect(rosterSummary.className).not.toContain('rounded-full')
    expect(dogfoodSummary.className).toContain('rounded-lg')
    expect(dogfoodSummary.className).not.toContain('rounded-full')

    // Session card uses roomier executive card styling and renders all metadata cleanly.
    const seatCard = screen.getByTestId('mission-control-seat-claude-code-6a951026-2')
    expect(seatCard.className).toContain('p-3')
    expect(seatCard.className).toContain('rounded-xl')
    expect(seatCard.className).toContain('bg-slate-50/70')
    expect(seatCard.className).toContain('dark:bg-slate-800/40')
    expect(within(seatCard).getByText('claude-code-6a951026-2')).toBeInTheDocument()
    expect(within(seatCard).getByText('Claude')).toBeInTheDocument()
    expect(within(seatCard).getByTestId('seat-terminal-badge')).toHaveTextContent('terminal')
    expect(within(seatCard).getByTestId('seat-verdict-badge')).toHaveTextContent('VALID[attested]')
    expect(within(seatCard).getByTestId('seat-repo-badge')).toHaveTextContent('torios')

    // Dogfood drawer still expands and collapses from the secondary bar.
    fireEvent.click(dogfoodSummary)
    expect(await screen.findByTestId('mission-control-dogfood-drawer')).toBeInTheDocument()
    fireEvent.click(dogfoodSummary)
    expect(screen.queryByTestId('mission-control-dogfood-drawer')).toBeNull()
  })

  it('keeps IMPOSTOR SEAT DETECTED alert prominent in the header row when an impostor is present', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/sessions') return Promise.resolve({ sessions: [] })
      if (path === '/secrets/key-status') {
        return Promise.resolve({ ostk_available: true, humanfile_valid: true })
      }
      if (path === '/secrets/roster') {
        return Promise.resolve({
          available: true,
          seats: [
            {
              seat: 'rogue-seat',
              pid: 9999,
              health: 'active',
              age: '10s',
              session: 'rogue',
              role: null,
              serving: null,
              lineage: 'unknown',
              wake: 'poll?',
              ctx_pct: '0%',
              attested: '-',
              is_attested: false,
              verdict: 'IMPOSTOR[mismatch]',
              verdict_category: 'impostor',
            },
          ],
          counts: { total: 1, attested: 0, valid: 0, impostor: 1, unverifiable: 0 },
        })
      }
      return Promise.resolve(null)
    })

    renderStrip()

    const header = await screen.findByTestId('mission-control-header')
    const badge = await within(header).findByTestId('mission-control-impostor-badge')
    expect(badge).toHaveTextContent('IMPOSTOR SEAT DETECTED')
  })

  it('omits the secondary metrics bar cleanly when neither roster nor telemetry data is returned', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/sessions') return Promise.resolve({ sessions: [] })
      if (path === '/secrets/key-status') {
        return Promise.resolve({ ostk_available: true, humanfile_valid: true })
      }
      return Promise.resolve(null)
    })

    renderStrip()

    const header = await screen.findByTestId('mission-control-header')
    expect(within(header).getByTestId('mission-control-trust-pill')).toHaveTextContent('ostk verified')
    expect(screen.queryByTestId('mission-control-metrics-bar')).toBeNull()
  })

  it('does not show a HUMANFILE warning or resign button when ostk is not installed', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/sessions') return Promise.resolve({ sessions: [] })
      if (path === '/secrets/key-status') {
        return Promise.resolve({
          ostk_available: false,
          humanfile_valid: null,
          humanfile_warning: null,
        })
      }
      return Promise.resolve(null)
    })

    renderStrip()

    const header = await screen.findByTestId('mission-control-header')
    await within(header).findByTestId('mission-control-active-seats-pill')
    expect(screen.queryByTestId('mission-control-trust-pill')).toBeNull()
    expect(screen.queryByTestId('mission-control-resign-btn')).toBeNull()
    expect(screen.queryByText(/HUMANFILE signature needs ostk trust sign/i)).toBeNull()
  })
})
