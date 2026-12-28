import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import SmartNudgesCard from './SmartNudgesCard'

function jsonResponse(body: unknown, ok = true, status = 200): Response {
  return {
    ok,
    status,
    json: async () => body,
  } as unknown as Response
}

describe('SmartNudgesCard', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
  })

  it('hides completely when /api/nudges returns an empty list', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ nudges: [] }))
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { container } = render(<SmartNudgesCard />)

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/nudges',
        expect.objectContaining({ credentials: 'same-origin' }),
      )
    })
    expect(screen.queryByTestId('smart-nudges-card')).toBeNull()
    expect(container.firstChild).toBeNull()
  })

  it('hides completely when /api/nudges fails with a network error or server error', async () => {
    const rejectFetch = vi.fn().mockRejectedValue(new Error('offline'))
    globalThis.fetch = rejectFetch as unknown as typeof fetch

    const { container: c1, unmount } = render(<SmartNudgesCard />)

    await waitFor(() => {
      expect(rejectFetch).toHaveBeenCalledWith(
        '/api/nudges',
        expect.objectContaining({ credentials: 'same-origin' }),
      )
    })
    expect(screen.queryByTestId('smart-nudges-card')).toBeNull()
    expect(c1.firstChild).toBeNull()
    unmount()

    const errorFetch = vi.fn().mockResolvedValue(jsonResponse({ detail: 'error' }, false, 500))
    globalThis.fetch = errorFetch as unknown as typeof fetch

    const { container: c2 } = render(<SmartNudgesCard />)

    await waitFor(() => {
      expect(errorFetch).toHaveBeenCalledWith(
        '/api/nudges',
        expect.objectContaining({ credentials: 'same-origin' }),
      )
    })
    expect(screen.queryByTestId('smart-nudges-card')).toBeNull()
    expect(c2.firstChild).toBeNull()
  })

  it('renders at most 3 nudges and collapses and expands cleanly', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse({
        nudges: [
          {
            id: 'n1',
            title: 'Close stale review task',
            reason: 'No updates in 9 days and the linked PR merged.',
            action_label: 'Close task',
          },
          {
            id: 'n2',
            title: 'Prep notes for design sync',
            reason: 'Starts in 45 minutes with 3 open agenda items.',
          },
          {
            id: 'n3',
            title: 'Archive finished project folder',
            reason: 'All tasks in this project are complete.',
            action_label: 'Archive',
          },
          {
            id: 'n4',
            title: 'Fourth suggestion should stay hidden',
            reason: 'Only top three suggestions are displayed.',
            action_label: 'Run',
          },
        ],
      }),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    render(<SmartNudgesCard />)

    const card = await screen.findByTestId('smart-nudges-card')
    expect(within(card).getByText('Smart suggestions')).toBeInTheDocument()
    expect(within(card).getByTestId('smart-nudges-count')).toHaveTextContent('3')

    expect(screen.getByTestId('smart-nudge-n1')).toBeInTheDocument()
    expect(screen.getByTestId('smart-nudge-n2')).toBeInTheDocument()
    expect(screen.getByTestId('smart-nudge-n3')).toBeInTheDocument()
    expect(screen.queryByTestId('smart-nudge-n4')).toBeNull()

    expect(screen.getByText('Close stale review task')).toBeInTheDocument()
    expect(screen.getByText('No updates in 9 days and the linked PR merged.')).toBeInTheDocument()
    expect(screen.getByTestId('smart-nudge-apply-n1')).toHaveTextContent('Close task')
    expect(screen.getByTestId('smart-nudge-apply-n2')).toHaveTextContent('Apply')

    const toggleBtn = screen.getByTestId('smart-nudges-toggle')
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'true')

    fireEvent.click(toggleBtn)
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('smart-nudge-n1')).toBeNull()
    expect(screen.queryByTestId('smart-nudge-n2')).toBeNull()
    expect(screen.queryByTestId('smart-nudge-n3')).toBeNull()

    fireEvent.click(toggleBtn)
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('smart-nudge-n1')).toBeInTheDocument()
    expect(screen.getByTestId('smart-nudge-n2')).toBeInTheDocument()
    expect(screen.getByTestId('smart-nudge-n3')).toBeInTheDocument()
  })

  it('posts to apply, snooze, and dismiss endpoints and removes each nudge immediately', async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/nudges') {
        return Promise.resolve(
          jsonResponse({
            nudges: [
              {
                id: 'n1',
                title: 'Follow up with Alex',
                reason: 'Thread has waited 3 days for a reply.',
                action_label: 'Draft reply',
              },
              {
                id: 'n2',
                title: 'Move low priority backlog items',
                reason: 'Keeps today focused on urgent work.',
              },
              {
                id: 'n3',
                title: 'Clean up merged branches',
                reason: 'Four local branches are already merged.',
              },
            ],
          }),
        )
      }
      if (url === '/api/nudges/n1/apply') {
        return Promise.resolve(jsonResponse({ ok: true, message: 'Draft reply created.' }))
      }
      return Promise.resolve(jsonResponse({ ok: true }))
    })
    globalThis.fetch = fetchMock as unknown as typeof fetch

    render(<SmartNudgesCard />)

    await screen.findByTestId('smart-nudge-n1')

    // Apply nudge 1: removed immediately, POST /api/nudges/n1/apply, inline confirmation shown.
    fireEvent.click(screen.getByTestId('smart-nudge-apply-n1'))
    expect(screen.queryByTestId('smart-nudge-n1')).toBeNull()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/nudges/n1/apply',
        expect.objectContaining({
          method: 'POST',
          credentials: 'same-origin',
        }),
      )
    })
    await waitFor(() => {
      expect(screen.getByTestId('smart-nudges-feedback')).toHaveTextContent('Draft reply created.')
    })

    // Snooze 24h on nudge 2: removed immediately, POST /api/nudges/n2/snooze with { hours: 24 }.
    fireEvent.click(screen.getByTestId('smart-nudge-snooze-n2'))
    expect(screen.queryByTestId('smart-nudge-n2')).toBeNull()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/nudges/n2/snooze',
        expect.objectContaining({
          method: 'POST',
          credentials: 'same-origin',
          body: JSON.stringify({ hours: 24 }),
        }),
      )
    })

    // Dismiss nudge 3: removed immediately, POST /api/nudges/n3/dismiss, card hides once empty.
    fireEvent.click(screen.getByTestId('smart-nudge-dismiss-n3'))
    expect(screen.queryByTestId('smart-nudge-n3')).toBeNull()
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/nudges/n3/dismiss',
        expect.objectContaining({
          method: 'POST',
          credentials: 'same-origin',
        }),
      )
    })
    expect(screen.queryByTestId('smart-nudges-card')).toBeNull()
  })

  it('reads body.result confirmation text and navigates when redirect_url is returned', async () => {
    const pushStateSpy = vi.spyOn(window.history, 'pushState')
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/nudges') {
        return Promise.resolve(
          jsonResponse({
            nudges: [
              {
                id: 'pattern:abc123',
                title: 'Recurring blocker: sqlite lock',
                reason: 'Seen 3 times this week.',
                action_label: 'Track root cause',
              },
              {
                id: 'agent:tmpl-pr-99',
                title: 'Reuse PR Reviewer template',
                reason: '95% success rate across 4 runs.',
                action_label: 'Use template',
              },
            ],
          }),
        )
      }
      if (url === '/api/nudges/pattern%3Aabc123/apply') {
        return Promise.resolve(
          jsonResponse({
            ok: true,
            result: 'Created P1 root-cause task.',
          }),
        )
      }
      if (url === '/api/nudges/agent%3Atmpl-pr-99/apply') {
        return Promise.resolve(
          jsonResponse({
            ok: true,
            result: 'Opening agent template',
            redirect_url: '/agents?template=tmpl-pr-99',
          }),
        )
      }
      return Promise.resolve(jsonResponse({ ok: true }))
    })
    globalThis.fetch = fetchMock as unknown as typeof fetch

    render(<SmartNudgesCard />)

    await screen.findByTestId('smart-nudge-pattern:abc123')
    fireEvent.click(screen.getByTestId('smart-nudge-apply-pattern:abc123'))
    await waitFor(() => {
      expect(screen.getByTestId('smart-nudges-feedback')).toHaveTextContent(
        'Created P1 root-cause task.',
      )
    })

    fireEvent.click(screen.getByTestId('smart-nudge-apply-agent:tmpl-pr-99'))
    await waitFor(() => {
      expect(pushStateSpy).toHaveBeenCalledWith({}, '', '/agents?template=tmpl-pr-99')
    })
    pushStateSpy.mockRestore()
  })
})
