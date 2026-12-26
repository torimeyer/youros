import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import AgentInsights from './AgentInsights'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)

describe('AgentInsights', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('returns null when embedded and there are zero stats, recommendations, and adjustments', async () => {
    mockedGet.mockImplementation(async (path: string) => {
      if (path === '/agent-patterns/recommendations') return { recommendations: [] }
      if (path === '/agent-patterns/template-stats') return { stats: [] }
      if (path === '/agent-patterns/adjustments') return { adjustments: [] }
      if (path === '/agent-patterns/proven') return { proven: [] }
      return {}
    })

    const { container } = render(<AgentInsights embedded />)
    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/agent-patterns/template-stats')
    })
    expect(container.querySelector('[data-testid="agent-insights"]')).toBeNull()
    expect(screen.queryByText(/No agent data yet/i)).not.toBeInTheDocument()
  })

  it('renders built-in template stats, null duration as n/a, sample sizes, outcome breakdown, suggestions[].reason, and no Best model or NaNm', async () => {
    mockedGet.mockImplementation(async (path: string) => {
      if (path === '/agent-patterns/recommendations') {
        return {
          recommendations: [
            {
              type: 'high_success',
              severity: 'info',
              message: '"Builder" is one of your most reliable templates: 83% success across 12 runs.',
              related_template_id: 'builtin-builder',
            },
            {
              type: 'slow_template',
              severity: 'tip',
              message: 'The "Research" template typically takes about 6.5 minutes.',
              related_template_id: 'builtin-research',
            },
          ],
        }
      }
      if (path === '/agent-patterns/template-stats') {
        return {
          stats: [
            {
              template_id: 'builtin-builder',
              template_name: 'Builder',
              spawn_count: 12,
              completed_count: 10,
              failed_count: 1,
              abandoned_count: 1,
              success_rate: 0.833,
              median_duration_sec: 125,
            },
            {
              template_id: 'builtin-diagnose',
              template_name: 'Diagnose',
              spawn_count: 2,
              completed_count: 1,
              failed_count: 1,
              abandoned_count: 0,
              success_rate: 0.5,
              median_duration_sec: null,
            },
          ],
        }
      }
      if (path === '/agent-patterns/adjustments') {
        return {
          adjustments: [
            {
              template_id: 'builtin-review',
              template_name: 'Review',
              consecutive_failures: 3,
              suggestions: [
                {
                  type: 'review_prompt',
                  reason: '3 failures in a row. The prompt may need to be clearer or simpler.',
                },
                {
                  type: 'increase_budget',
                  value: 4.0,
                  reason: 'Recent runs used over 80% of the budget on average. Try $4.00.',
                },
              ],
            },
          ],
        }
      }
      if (path === '/agent-patterns/proven') {
        return {
          proven: [
            {
              template_id: 'builtin-builder',
              template_name: 'Builder',
              spawn_count: 12,
              success_rate: 0.833,
              promoted_at: '2026-12-25T10:00:00Z',
            },
          ],
        }
      }
      return {}
    })

    const { container } = render(<AgentInsights embedded />)

    const root = await screen.findByTestId('agent-insights')
    expect(root).toBeInTheDocument()

    // Built-in template names and sample sizes
    expect(screen.getAllByText('Builder').length).toBeGreaterThan(0)
    expect(screen.getByText('Diagnose')).toBeInTheDocument()
    expect(screen.getAllByText('12 runs').length).toBeGreaterThan(0)
    expect(screen.getByText('2 runs')).toBeInTheDocument()
    expect(screen.getByText('Small sample')).toBeInTheDocument()

    // Honest outcome labeling and breakdown
    expect(screen.getByText('Completed without error')).toBeInTheDocument()
    expect(screen.getAllByText(/1 failed/i).length).toBeGreaterThan(0)
    expect(screen.getByText(/1 cancelled\/interrupted/i)).toBeInTheDocument()

    // Formatted valid duration and null duration -> "n/a"
    expect(screen.getByText('2m 5s')).toBeInTheDocument()
    expect(screen.getByText('n/a')).toBeInTheDocument()

    // Suggestions array reasons rendered cleanly
    expect(screen.getByText('Review')).toBeInTheDocument()
    expect(
      screen.getByText('3 failures in a row. The prompt may need to be clearer or simpler.'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('Recent runs used over 80% of the budget on average. Try $4.00.'),
    ).toBeInTheDocument()

    // Proven badge matched by template_id / template_name
    expect(screen.getByText('proven')).toBeInTheDocument()

    // Never render misleading "Best model", "NaNm", or em-dashes
    expect(container.textContent).not.toContain('Best model')
    expect(container.textContent).not.toContain('NaNm')
    expect(container.textContent).not.toContain('NaN')
    expect(container.textContent).not.toContain('\u2014')
  })

  it('promotes a qualifying template using template_name', async () => {
    mockedGet.mockImplementation(async (path: string) => {
      if (path === '/agent-patterns/template-stats') {
        return {
          stats: [
            {
              template_id: 'builtin-research',
              template_name: 'Research',
              spawn_count: 4,
              completed_count: 4,
              failed_count: 0,
              abandoned_count: 0,
              success_rate: 1.0,
              median_duration_sec: 45,
            },
          ],
        }
      }
      return { recommendations: [], adjustments: [], proven: [] }
    })
    mockedPost.mockResolvedValue({ promoted: { template_name: 'Research' } })

    render(<AgentInsights />)

    const promoteBtn = await screen.findByRole('button', { name: 'Promote' })
    fireEvent.click(promoteBtn)

    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith('/agent-patterns/promote/Research', {})
    })
  })
})
